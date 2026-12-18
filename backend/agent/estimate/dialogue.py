"""대화 담당 LLM + 서버 도구 흐름(설계 docs/agent-tool-orchestration-plan.md §2~§8, PR 2).

한 사용자 턴: load_session → agent ⇄ tools → reply → commit.
- 대화 상태(EstimateSession·대기 질문·목표)는 LangGraph 체크포인터에 thread별로 저장한다. 턴 전체가 노드 하나라
  턴 중 예외가 나면 체크포인트가 쓰이지 않아 직전 확정 상태가 그대로 남는다(작업 사본 방식, §8).
- LLM은 행동(JSON)만 고른다. 수치 계산·입력 검증은 estimate/tools.py가 한다.
- source="answer"는 load_session이 현재 대기 질문(question_id·version·revision)에 대한 답임을 확인했을 때만 쓴다.
  LLM이 부르는 set_conditions는 항상 source="text"라 근거 대조를 거친다.
- LLM을 쓸 수 없으면(꺼짐·첫 호출 실패·예산 소진) 같은 도구를 규칙 정책으로 부른다. 기존 그래프로 넘기지 않는다.

파일 지도(질문 하나가 지나가는 순서):
- dialogue.py   입구 run_turn → _agent_entry(v3가 상담/견적 판단) → _run_turn(한 턴 본체), 체크포인터 그래프
- turn_base.py  공통 바탕: 상태 모양, 턴 예산, LLM 호출, 입구 판단 보관(_ENTRY_LABEL·_route), 대기 질문 갱신
- words.py      문장 읽기: 조회 질문인지·지금 견적 이야기인지, 문장 속 물량·변경 값
- turn_tools.py 도구 실행과 규칙 정책(LLM 없이 고를 도구 순서)
- turn_reply.py 답 문장: 사실 뽑기, 템플릿, LLM 문장 숫자 대조
- multi_turn.py 여러 작업 견적: 범위 카드, 작업별로 run_turn을 돌려 합치기
"""

from __future__ import annotations

import copy
import json
import os
import re
import time
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END
from langgraph.graph import START
from langgraph.graph import StateGraph
from backend.agent.estimate import scope
from backend.agent.estimate import tools
from backend.agent.estimate.state import COMMON_FIELDS
from backend.agent.estimate.state import PlanError
from backend.agent.estimate.state import new_session
from backend.agent.estimate.state import question_version
from backend.agent.tools.llm import client
from backend.shared import answer_trace
from backend.agent.estimate.turn_base import ACTION_SCHEMA
from backend.agent.estimate.turn_base import Budget
from backend.agent.estimate.turn_base import DialogueState
from backend.agent.estimate.turn_base import MAX_TOOL_CALLS
from backend.agent.estimate.turn_base import PROMPTS
from backend.agent.estimate.turn_base import SCOPE_NEW
from backend.agent.estimate.turn_base import TOOLS
from backend.agent.estimate.turn_base import _ENTRY_LABEL
from backend.agent.estimate.turn_base import _call_llm
from backend.agent.estimate.turn_base import _inputs_key
from backend.agent.estimate.turn_base import _label
from backend.agent.estimate.turn_base import _ref
from backend.agent.estimate.turn_base import _route
from backend.agent.estimate.turn_base import _stops
from backend.agent.estimate.turn_base import _summary
from backend.agent.estimate.turn_base import _update_pending
from backend.agent.estimate.turn_base import new_dialogue
from backend.agent.estimate.words import _confirmed
from backend.agent.estimate.turn_tools import _apply_answers
from backend.agent.estimate.turn_tools import _rule_actions
from backend.agent.estimate.turn_tools import _run_tool
from backend.agent.estimate.turn_tools import _start_actions
from backend.agent.estimate.turn_tools import _trace_tool_value
from backend.agent.estimate.turn_reply import NO_WORK_ANSWER
from backend.agent.estimate.turn_reply import _compact
from backend.agent.estimate.turn_reply import _reply
from backend.agent.estimate.multi_turn import _run_multi_turn
from backend.agent.estimate.multi_turn import _scope_decisions
from backend.agent.estimate.multi_turn import _scope_questions


FOLLOWUP_SCHEMA = {"type": "object", "properties": {"question": {"type": "string"}}, "required": ["question"]}
_NUM = re.compile(r"\d+(?:[.,]\d+)?")


def _standalone(last: dict | None, message: str, generate) -> str:
    """빠른 질문의 이어 묻기("그럼 양단이면?")를 앞 질문을 살린 독립 질문으로 다시 쓴다.
    모델이 실패하거나 앞 질문·새 메시지에 없는 숫자를 만들면 두 문장을 이어 붙인다."""
    if not last:
        return message
    fallback = f"{last['question']} {message}"
    try:
        result = generate(json.dumps({"previous_question": last["question"], "previous_answer": last["answer"][:600],
                                      "message": message}, ensure_ascii=False),
                          (PROMPTS / "quick_followup.md").read_text(encoding="utf-8"),
                          response_schema=FOLLOWUP_SCHEMA, timeout_ms=15000, max_attempts=1)  # 모델 서비스 최소 10초
        question = (json.loads(result.text).get("question") or "").strip()
    except Exception:  # noqa: BLE001 - 다시 쓰기 실패는 이어 붙이기로 대신한다
        return fallback
    allowed = set(_NUM.findall(last["question"] + " " + message))
    if not question or not set(_NUM.findall(question)) <= allowed:
        return fallback
    return question


def _run_quick_turn(working: DialogueState, message: str, budget: Budget, generate) -> DialogueState:
    """빠른 질문 탭: 견적 상태를 건드리지 않고 항상 품셈 지식 검색으로 답한다."""
    query = _standalone(working.get("quick_last"), message, generate or client.generate)
    result = tools.search_standard(query)
    knowledge = result["data"]["knowledge"]
    working["route"] = "qa"
    working["quick_last"] = {"question": query, "answer": knowledge.get("answer") or ""}
    working["turn"] = {"knowledge": knowledge, "answer": knowledge.get("answer") or "", "answer_source": "knowledge-v1",
                       "tools": ["search_standard"],
                       "trace": [{"tool": "search_standard", "args": {"query": query}, "status": result["status"],
                                  "rejected": None, "reason": None}],
                       "llm_info": budget.record(), "last_status": result["status"]}
    working.pop("request", None)
    return working


def _template_turn(state: DialogueState, answer: str, trace: list, pending: list | None = None) -> DialogueState:
    working = copy.deepcopy(state)
    for key, value in new_dialogue().items():
        working.setdefault(key, value)
    if pending is not None:
        working["pending"] = pending
    working["turn"] = {"answer": answer, "answer_source": "template", "tools": [], "trace": trace,
                       "llm_info": {}, "last_status": "needs_input"}
    return working


def _agent_entry(state: DialogueState, request: dict, generate, clock) -> DialogueState | None:
    """AGENT_LOOP=on 입구: 새 질문은 낱말 규칙 대신 v3 에이전트가 먼저 읽는다.
    에이전트가 견적(estimate)으로 넘기면 기존 견적 흐름을, 아니면 그 답을 그대로 쓴다.
    진행 중인 견적(세션·범위 카드)의 말은 아직 견적 흐름이 바로 받는다(다음 단계에서 에이전트로)."""
    message = (request.get("message") or "").strip()
    if (os.environ.get("AGENT_LOOP") != "on" or _ENTRY_LABEL.get() is not None or not message
            or request.get("answers") or request.get("restart") or request.get("_multi_item_id")
            or request.get("mode") == "quick" or request.get("conditions") is not None
            or (state or {}).get("session") or (state or {}).get("scope_analysis")):
        return None
    from backend.knowledge import runtime as knowledge
    if not knowledge.enabled():
        return None
    from backend.agent.v3 import consult
    loop = consult.ask(message)
    label = "estimate" if loop["status"] == "estimate" else "qa"
    token = _ENTRY_LABEL.set((message, label, {"v3_loop": loop}))
    try:
        result = _run_turn(state, request, generate, clock)
    finally:
        _ENTRY_LABEL.reset(token)
    entry = [{"tool": "agent_entry", "label": label, "calls": loop["calls"]}]
    turn = result.get("turn") or {}
    if label == "estimate" and turn.get("answer") == NO_WORK_ANSWER and not result.get("session") and not result.get("pending"):
        # 견적으로 넘겼지만 견적할 작업을 못 찾았다(예: "날씨와 공사비의 상관관계"). 안내 문구 대신 상담으로 다시 답한다.
        loop = consult.ask(message, allow_estimate=False)
        token = _ENTRY_LABEL.set((message, "qa", {"v3_loop": loop}))
        try:
            result = _run_turn(state, request, generate, clock)
        finally:
            _ENTRY_LABEL.reset(token)
        entry.append({"tool": "agent_entry", "label": "qa", "calls": loop["calls"], "reason": "estimate_without_work"})
    turn = result.get("turn")
    if isinstance(turn, dict):
        turn["trace"] = [*entry, *(turn.get("trace") or [])]
    return result


def run_turn(state: DialogueState, request: dict, generate=None, clock=time.monotonic) -> DialogueState:
    """턴 입구. AGENT_LOOP=on이면 에이전트가 갈래를 한 번 정하고, 나머지는 기존 흐름(_run_turn)을 쓴다."""
    entered = _agent_entry(state, request, generate, clock)
    if entered is not None:
        return entered
    return _run_turn(state, request, generate, clock)


def _run_turn(state: DialogueState, request: dict, generate=None, clock=time.monotonic) -> DialogueState:
    """request: {message, answers, refs, conditions, restart, basis_date}. 예외가 나면 호출자는 저장하지 않는다."""
    working: DialogueState = new_dialogue() if request.get("restart") else copy.deepcopy(state or new_dialogue())
    for key, value in new_dialogue().items():
        working.setdefault(key, value)
    working["request"] = request
    budget, log, notices = request.get("_shared_budget") or Budget(clock), [], []
    quick_message = (request.get("message") or "").strip()
    if request.get("mode") == "quick" and quick_message:
        from backend.knowledge import runtime as knowledge
        if knowledge.enabled():
            return _run_quick_turn(working, quick_message, budget, generate)
    if working.get("scope_analysis") and request.get("answers"):
        analysis = working["scope_analysis"]
        current = {q["field"]: q for q in working.get("pending") or [] if q.get("scope") == "intent"}
        answers, refs = request.get("answers") or {}, request.get("refs") or {}
        valid = {name: value for name, value in answers.items()
                 if name in current and refs.get(name) == current[name].get("ref")}
        if len(valid) != len(current):
            working["turn"] = {"answer": "범위 카드의 최신 선택을 모두 보내 주세요.", "answer_source": "template",
                               "tools": [], "trace": [], "llm_info": budget.record(), "last_status": "needs_input"}
            working.pop("request", None)
            return working
        assignments = {}
        try:
            if working.get("scope_stage") == "owners":
                choices = working.get("scope_owner_choices") or {}
                for name, choice in valid.items():
                    identifier = name.split("::", 1)[1]
                    if choice not in choices.get(identifier, {}):
                        raise ValueError("항목 연결 선택이 현재 작업 목록과 다릅니다")
                    assignments[identifier] = choices[identifier][choice]
                receipt = working["scope_receipt"]
                resolved = scope.confirmed_result(working["scope_source"], analysis, receipt,
                                                  condition_owners=assignments)
            else:
                decisions = _scope_decisions(analysis, valid)
                receipt = scope.confirm_analysis(working["scope_source"], analysis, decisions)["confirmation"]
                resolved = scope.confirmed_result(working["scope_source"], analysis, receipt)
        except ValueError as exc:
            working["turn"] = {"answer": f"작업 범위를 확인하지 못했어요. 원래 문장으로 다시 요청해 주세요. ({exc})",
                               "answer_source": "template", "tools": [], "trace": [],
                               "llm_info": budget.record(), "last_status": "needs_input"}
            working["pending"] = []
            working["scope_analysis"], working["scope_source"] = None, None
            working["scope_stage"], working["scope_receipt"] = None, None
            working["scope_owner_choices"] = {}
            working.pop("request", None)
            return working
        plan = (resolved.get("calculation") or {}).get("plan")
        if not plan:
            unassigned = [*resolved.get("unassigned_conditions", []), *resolved.get("unassigned_backgrounds", [])]
            if unassigned and working.get("scope_stage") != "owners":
                questions, owner_choices = [], {}
                for entry in unassigned:
                    qid = f"scope_owner::{entry['id']}"
                    choices = {f"{idx}. {owner.get('label') or owner['work']}": owner["id"]
                               for idx, owner in enumerate(entry.get("owners", []), 1)}
                    owner_choices[entry["id"]] = choices
                    version = question_version(analysis["analysis_hash"], entry["id"], choices)
                    questions.append({"field": qid, "question_id": qid, "version": version,
                                      "scope": "intent", "item_id": None, "stage": "scope",
                                      "kind": "choice", "required": True,
                                      "ask": f"‘{entry['text']}’은(는) 어느 작업에 연결할까요?",
                                      "choices": list(choices),
                                      "ref": _ref({"question_id": qid, "version": version},
                                                  working.get("pending_revision", 0) + 1)})
                working["scope_stage"], working["scope_receipt"] = "owners", receipt
                working["scope_owner_choices"] = owner_choices
                working["pending"] = questions
                working["turn"] = {"answer": "조건과 바탕면의 작업 소속을 확인해 주세요.",
                                   "answer_source": "template", "tools": [], "trace": [],
                                   "llm_info": budget.record(), "last_status": "needs_input"}
                working.pop("request", None)
                return working
            working["pending"] = []
            working["turn"] = {"answer": (resolved.get("calculation") or {}).get("reason") or "포함할 작업을 선택해 주세요.",
                               "answer_source": "template", "tools": [], "trace": [],
                               "llm_info": budget.record(), "last_status": "needs_input"}
            working["scope_analysis"], working["scope_source"] = None, None
            working["scope_stage"], working["scope_receipt"] = None, None
            working["scope_owner_choices"] = {}
            working.pop("request", None)
            return working
        try:
            working["session"] = new_session({**plan, "basis_date": request.get("basis_date")})
        except PlanError as exc:
            working["pending"] = []
            working["scope_analysis"], working["scope_source"] = None, None
            working["scope_stage"], working["scope_receipt"] = None, None
            working["scope_owner_choices"] = {}
            working["turn"] = {"answer": str(exc), "answer_source": "template", "tools": [], "trace": [],
                               "llm_info": budget.record(), "last_status": "needs_input"}
            working.pop("request", None)
            return working
        working["scope_analysis"], working["scope_source"] = None, None
        working["scope_stage"], working["scope_receipt"] = None, None
        working["scope_owner_choices"] = {}
        working["goal"], working["route"], working["unified_estimate"] = "cost", "estimate", True
        return _run_multi_turn(working, {**request, "_multi_start": True}, generate, clock, budget)
    # A clearly enumerated multi-work request is confirmed once, then each item
    # is driven through this same single-item tool policy using a view of the
    # shared EstimateSession. The persisted session still owns all item IDs.
    if not request.get("_multi_item_id"):
        session = working.get("session")
        if session and working.get("unified_estimate"):
            return _run_multi_turn(working, request, generate, clock, budget)
        message_for_scope = (request.get("message") or "").strip()
        explicit_new = bool(re.search(r"새\s*견적|새로\s*(?:견적|계산)", message_for_scope))
        if message_for_scope and request.get("answers") is None and not request.get("restart") \
                and (not session or explicit_new) \
                and _route(message_for_scope, working.get("route")) == "estimate":
            analysis = scope.analyze_request(message_for_scope)
            questions = _scope_questions(analysis, working.get("pending_revision", 0) + 1)
            if len(questions) == 1 and questions[0]["choices"] == ["계산에 포함", "작업에서 제외"]:
                # 물을 작업이 하나뿐이고 포함/제외만 고르는 질문이면 답은 늘 '계산에 포함'이다. 카드를 띄우지 않고 같은 턴에서 그 답으로 진행한다
                # (이용 횟수도 한 번만 쓴다). 둘 이상일 때만 작업별로 묻는다.
                only = questions[0]
                working["scope_analysis"], working["scope_source"] = analysis, message_for_scope
                working["pending"] = questions
                working["route"] = "estimate"
                return _run_turn(working, {**{k: v for k, v in request.items() if k != "message"},
                                           "answers": {only["field"]: "계산에 포함"},
                                           "refs": {only["field"]: only["ref"]}, "_shared_budget": budget},
                                 generate, clock)
            if questions:
                working["scope_analysis"], working["scope_source"] = analysis, message_for_scope
                working["pending"] = questions
                working["route"] = "estimate"
                working["turn"] = {"answer": "작업별 범위를 확인해 주세요. 선택을 확정하면 같은 대화에서 순서대로 계산합니다.",
                                   "answer_source": "template", "tools": [], "trace": [],
                                   "llm_info": budget.record(), "last_status": "needs_input"}
                working.pop("request", None)
                return working
            if analysis.get("work_items"):
                # A one-item request uses this same scope/session/runner path; no legacy single-estimate fork.
                decisions = _scope_decisions(analysis, {})
                receipt = scope.confirm_analysis(message_for_scope, analysis, decisions)["confirmation"]
                resolved = scope.confirmed_result(message_for_scope, analysis, receipt)
                plan = (resolved.get("calculation") or {}).get("plan")
                if plan:
                    try:
                        working["session"] = new_session({**plan, "basis_date": request.get("basis_date")})
                    except PlanError as exc:
                        working["route"] = "estimate"
                        working["turn"] = {"answer": str(exc), "answer_source": "template", "tools": [],
                                           "trace": [], "llm_info": budget.record(), "last_status": "needs_input"}
                        working.pop("request", None)
                        return working
                    working["goal"], working["route"], working["unified_estimate"] = plan.get("goal", "cost"), "estimate", True
                    return _run_multi_turn(working, {**request, "_multi_start": True}, generate, clock, budget)
    before = _inputs_key(working)
    message = (request.get("message") or "").strip()
    generate = generate or client.generate
    use_llm = os.environ.get("AGENT_LLM", "off") == "on" or generate is not client.generate

    answers = request.get("answers") or {}
    if answers and not message:
        use_llm = False  # 카드 답은 같은 도구의 규칙 경로와 템플릿만 쓴다.
    if answers and working["session"]:
        _apply_answers(working, answers, request.get("refs") or {}, log, notices)
    choice = working.pop("scope_choice", None)
    if choice:
        value, text = choice
        if value == SCOPE_NEW:  # 사용자가 고른 경우에만 새 견적을 시작한다
            working["scope_new"] = True
            actions = _start_actions(working, text, _route(text, working.get("route")))
        else:
            working["goal"] = "cost"
            actions = [("estimate_cost", {})]
        for name, args in actions:
            result = _run_tool(working, name, args, text, budget)
            log.append({"tool": name, "args": args, "result": result})
            if _stops(name, result):
                break
        use_llm = False
    elif request.get("conditions") is not None and working["session"]:
        values = {name: {"value": value} for name, value in request["conditions"].items() if name in COMMON_FIELDS}
        log.append({"tool": "answers", "result": tools.set_conditions(working["session"], "", values=values,
                                                                       source="answer")})
        log.append({"tool": "estimate_cost", "result": _run_tool(working, "estimate_cost", {}, "", budget)})
        use_llm = False
    elif message or answers:
        from backend.knowledge import runtime as knowledge
        # 견적 항목(aggregate_parent)은 이미 견적으로 정해졌다. 항목 문장("방수 200㎡")을 다시 판단해 상담 검색으로 새지 않게 한다.
        knowledge_qa = (knowledge.enabled() and message and not answers and not _confirmed(working['session'])
                        and not working.get('aggregate_parent')
                        and _route(message, working.get('route')) == 'qa')
        policy = "llm" if use_llm else "rule"
        if knowledge_qa:
            working['route'] = 'qa'
            if os.environ.get("AGENT_LOOP") == "on":  # v3 도구 루프
                from backend.agent.v3 import consult
                cached = _ENTRY_LABEL.get()  # 입구에서 에이전트가 이미 답했으면 다시 부르지 않는다
                loop = (cached[2]["v3_loop"] if cached and cached[0] == message and "v3_loop" in (cached[2] or {})
                        else consult.ask(message))
                result = {"status": "ok", "data": {"knowledge": consult.to_knowledge(loop), "sections": [],
                                                   "v3_loop": {k: loop[k] for k in ("status", "calls", "steps", "errors")}},
                          "missing": [], "rejected": {}, "revision": None}
            else:
                result = _run_tool(working, 'search_standard', {'query': message}, message, budget)
            log.append({'tool':'search_standard','args':{'query':message},'result':result})
            policy = 'verified'
        elif use_llm:
            policy = _agent_loop(working, message, bool(answers), log, budget, generate)
        if policy == "rule":
            for name, args in _rule_actions(working, message, bool(answers)):
                if budget.tool_calls >= MAX_TOOL_CALLS:
                    break
                result = _run_tool(working, name, args, message, budget)
                log.append({"tool": name, "args": args, "result": result})
                if _stops(name, result):
                    break
        use_llm = use_llm and policy == "llm"
        # 입력을 바꾸거나(카드 답·조건·새 견적) 새 견적을 시작했는데 계산으로 끝나지 않았으면(LLM이 바로 답한 경우)
        # 목표에 맞는 계산을 한다. 그래야 남은 질문이 나오고, 바뀐 입력으로 결과가 최신이 된다.
        changed = _inputs_key(working) != before or any(entry["tool"] == "answers" for entry in log)
        last = log[-1] if log else None
        if budget.tool_calls < MAX_TOOL_CALLS and budget.remaining_ms() > 0 and working["session"] and changed and last and last["tool"] not in ("compute_labor", "estimate_cost")                 and last["result"]["status"] in ("ok", "needs_input") and not last["result"].get("confirm_scope"):
            finish = "estimate_cost" if working["goal"] == "cost" else "compute_labor"
            log.append({"tool": finish, "args": {}, "result": _run_tool(working, finish, {}, message, budget)})
        # 비용 목표인데 이번 턴이 품 계산에서 끝났으면(LLM이 compute_labor만 고른 경우 등) 비용 계산까지 잇는다.
        # 가격 조건이 없으면 estimate_cost가 질문을 낸다. 이미 최신 견적이면(조회 턴) 다시 계산하지 않는다.
        labor = [entry for entry in log if entry["tool"] == "compute_labor"]
        if budget.tool_calls < MAX_TOOL_CALLS and budget.remaining_ms() > 0 and working["goal"] == "cost" and working["session"] and labor and labor[-1]["result"]["status"] == "ok"                 and not any(entry["tool"] == "estimate_cost" for entry in log)                 and tools.current_estimate(working["session"]) is None:
            log.append({"tool": "estimate_cost", "args": {}, "result": _run_tool(working, "estimate_cost", {}, message, budget)})
    # 반영하지 못한 값은 답변 첫머리에 알린다(이전 결과를 새 결과처럼 보이지 않게).
    notices += [f"반영하지 못했어요 - {_label(working, name)}: {reason}" for entry in log if entry["tool"] == "set_conditions"
                for name, reason in (entry["result"].get("rejected") or {}).items()]
    refresh = bool(answers) or request.get("conditions") is not None or _inputs_key(working) != before
    previous = working["pending"]
    _update_pending(working, log, refresh)
    working["pending_kept"] = bool(previous) and working["pending"] is previous  # 조회 턴: 답한 뒤 같은 질문을 다시 안내
    reply = _reply(working, log, notices, message, budget, generate, use_llm)
    trace = [{"tool": e["tool"], "args": e.get("args"), "status": e["result"].get("status"),
              "rejected": e["result"].get("rejected") or None,
              "reason": (e["result"].get("data") or {}).get("reason")} for e in log]
    working["turn"] = {"knowledge": reply.get("knowledge"), "answer": reply["text"], "answer_source": reply["source"], "tools": [e["tool"] for e in log],
                       "trace": [*working.pop("agent_errors", []), *trace],
                       "llm_info": {**budget.record(), "rejected": reply["rejected"],
                                    "rejected_text": reply.get("rejected_text")},
                       "last_status": log[-1]["result"]["status"] if log else None}
    if request.get("free_card_answer") and not working.get("fresh_session"):
        working["free_card_answers"] += 1
    working.pop("request", None)
    working.pop("fresh_session", None)
    working.pop("pending_kept", None)
    working.pop("scope_new", None)
    return working


def _agent_loop(state: DialogueState, message: str, answered: bool, log: list, budget: Budget, generate) -> str:
    """LLM이 고른 행동을 실행한다. 상태를 바꾸기 전에 실패하면 'rule'을 돌려 규칙 정책으로 처리한다."""
    system = (PROMPTS / "agent.md").read_text(encoding="utf-8")
    started = len(log)
    while budget.tool_calls < MAX_TOOL_CALLS:
        prompt = {"user_message": message, "answered_questions": answered, "session": _summary(state),
                  "tool_results": [{"tool": e["tool"], "status": e["result"]["status"],
                                    "data": _compact(e["result"].get("data", {})),
                                    "missing": [q["ask"] for q in e["result"].get("missing", [])]} for e in log]}
        try:
            action = _call_llm(budget, generate, prompt, system, ACTION_SCHEMA)
            if action.get("action") not in ("call_tool", "reply") or (
                    action["action"] == "call_tool" and action.get("tool") not in TOOLS):
                raise ValueError(f"행동 형식 오류: {action}")
        except Exception as exc:  # noqa: BLE001
            state.setdefault("agent_errors", []).append({"agent_error": f"{type(exc).__name__}: {str(exc)[:200]}"})
            return "rule" if len(log) == started else "llm"
        if action["action"] == "reply":
            return "llm"
        args = action.get("args") if isinstance(action.get("args"), dict) else {}
        if any(e["tool"] == action["tool"] and e.get("args") == args and e["result"]["status"] == "ok"
               for e in log[started:]):
            return "llm"  # 같은 도구를 같은 인자로 다시 부르면 결과가 같다. 반복하지 않고 답한다
        result = _run_tool(state, action["tool"], args, message, budget)
        log.append({"tool": action["tool"], "args": args, "result": result})
        if _stops(action["tool"], result):
            return "llm"
    return "llm"


# ---- 저장: LangGraph 체크포인터 ----

def build_dialogue_graph(checkpointer=None, generate=None):
    def turn(state: DialogueState) -> DialogueState:
        request = state.get("request") or {}
        input_summary = {"has_message": bool(request.get("message")), "answer_fields": sorted((request.get("answers") or {}).keys()),
                         "condition_fields": sorted((request.get("conditions") or {}).keys()),
                         "restart": bool(request.get("restart"))}
        with answer_trace.step("turn", "node", input_summary) as trace_step:
            result = run_turn(state, request, generate=generate)
            session = result.get("session")
            item = tools._item(session) if session else {}
            selection = item.get("selection") or {}
            candidates = item.get("candidates") or []
            quantity = item.get("quantity") or {}
            output = {"route": result.get("route"), "goal": result.get("goal"),
                      "search_info": {k: item.get("search_info", {}).get(k) for k in
                                     ("method", "api_calls", "fallback_reason") if k in item.get("search_info", {})},
                      "selection": {k: selection[k] for k in
                                    ("id", "spec_id", "section", "section_no", "confirmed", "source", "reason") if k in selection},
                      "candidates": [{"rank": rank, **{k: candidate[k] for k in
                                      ("id", "spec_id", "division", "section", "section_no", "score", "has_spec") if k in candidate}}
                                     for rank, candidate in enumerate(candidates[:30], 1) if isinstance(candidate, dict)],
                      "quantity": {k: quantity[k] for k in ("value", "unit", "source") if k in quantity},
                      "computed_result": _trace_tool_value({k: (item.get("computed_result") or {})[k]
                                          for k in ("daily_volume", "work_days", "unit_basis", "per_unit_only", "review_status", "lines", "unit_lines")
                                          if k in (item.get("computed_result") or {})})}
            if session and len(session.get("item_order") or []) > 1:
                output["items"] = [{
                    "item_id": item_id,
                    "status": session["items"][item_id].get("status"),
                    "input_revision": session["items"][item_id].get("input_revision"),
                    "result_revision": session["items"][item_id].get("result_revision"),
                    "spec_id": session["items"][item_id].get("selected_spec_id"),
                    "search_info": {key: session["items"][item_id].get("search_info", {}).get(key)
                                    for key in ("method", "api_calls")
                                    if key in (session["items"][item_id].get("search_info") or {})},
                    "quantity": {key: (session["items"][item_id].get("quantity") or {})[key]
                                 for key in ("value", "unit")
                                 if key in (session["items"][item_id].get("quantity") or {})},
                } for item_id in session["item_order"]]
            answer_trace.set_output(trace_step, output)
            return result

    graph = StateGraph(DialogueState)
    graph.add_node("turn", turn)
    graph.add_edge(START, "turn")
    graph.add_edge("turn", END)
    return graph.compile(checkpointer=checkpointer if checkpointer is not None else MemorySaver())


def config(thread_id: str) -> dict:
    return {"configurable": {"thread_id": f"dlg:{thread_id}"}}


def load(graph, thread_id: str) -> DialogueState | None:
    values = graph.get_state(config(thread_id)).values
    return values or None
