"""대화 담당 LLM + 서버 도구 흐름(설계 docs/agent-tool-orchestration-plan.md §2~§8, PR 2).

한 사용자 턴: load_session → agent ⇄ tools → reply → commit.
- 대화 상태(EstimateSession·대기 질문·목표)는 LangGraph 체크포인터에 thread별로 저장한다. 턴 전체가 노드 하나라
  턴 중 예외가 나면 체크포인트가 쓰이지 않아 직전 확정 상태가 그대로 남는다(작업 사본 방식, §8).
- LLM은 행동(JSON)만 고른다. 수치 계산·입력 검증은 estimate/tools.py가 한다.
- source="answer"는 load_session이 현재 대기 질문(question_id·version·revision)에 대한 답임을 확인했을 때만 쓴다.
  LLM이 부르는 set_conditions는 항상 source="text"라 근거 대조를 거친다.
- LLM을 쓸 수 없으면(꺼짐·첫 호출 실패·예산 소진) 같은 도구를 규칙 정책으로 부른다. 기존 그래프로 넘기지 않는다.
"""

from __future__ import annotations

import contextvars
import copy
import json
import os
import re
import time
from decimal import Decimal
import unicodedata
from functools import cache
from pathlib import Path
from typing import Callable, TypedDict

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph

from backend.agent.estimate import aggregate, reply_check, scope, tools
from backend.agent.estimate.state import COMMON_FIELDS, SETTLED, PlanError, new_session, question_version
from backend.agent.rules.specs import load_specs
from backend.agent.nodes.fill import _common_fields, extract_inputs
from backend.agent.nodes.retrieve import get_search
from backend.agent.nodes.route import _rule_route
from backend.agent.tools.calc.format import approx, rounded
from backend.agent.tools.llm import client
from backend.agent.tools.source import citation
from backend.shared import answer_trace

PROMPTS = Path(__file__).resolve().parents[1] / "tools/llm/prompts"
# 턴 예산(§6): agent·reply·도구 내부 LLM의 요청 시도(재시도 포함)를 모두 합친 수, 도구 실행 수, 시간.
MAX_LLM_ATTEMPTS, MAX_TOOL_CALLS, TURN_SECONDS = 6, 4, 25
TOOLS = ("find_work", "set_conditions", "compute_labor", "estimate_cost", "explain_basis", "search_standard")
_EVIDENCED = {"type": "object", "properties": {"value": {"type": "string"}, "unit": {"type": "string"},
                                               "evidence": {"type": "string"}}, "required": ["value", "evidence"]}
# 구조화 출력은 속성 없는 object를 빈 {}로 채우므로 인자 모양을 모두 적는다. 조건 값은 목록으로 받는다.
ACTION_SCHEMA = {
    "type": "object",
    "properties": {"action": {"type": "string", "enum": ["call_tool", "reply"]},
                   "tool": {"type": "string", "enum": list(TOOLS)},
                   "args": {"type": "object", "properties": {
                       "values": {"type": "array", "items": {"type": "object", "properties": {
                           "field": {"type": "string"}, "value": {"type": "string"}, "evidence": {"type": "string"}},
                           "required": ["field", "value", "evidence"]}},
                       "quantity": _EVIDENCED, "work": {"type": "string"}, "query": {"type": "string"}}},
                   "reason": {"type": "string"}},
    "required": ["action", "reason"],
}
_TRUE, _FALSE = {"true", "예", "사용", "yes"}, {"false", "아니오", "미사용", "no"}
REPLY_SCHEMA = {
    "type": "object",
    "properties": {"text": {"type": "string"}},
    "required": ["text"],
}
PRICE_LABELS = {"ready_mix_price": "레미콘 단가"}
LABELS = {"quantity": "물량", "work": "공종", **PRICE_LABELS}
TOTAL_LABELS = {"contract_amount": "도급액", "total_cost": "총원가", "net_cost": "순공사원가", "materials": "재료비",
                "labor": "노무비", "expenses": "경비", "management": "일반관리비", "profit": "이윤", "vat": "부가가치세"}
_BASIS_WORDS = re.compile(r"근거|출처|어디서|왜|기준")
# 조회·설명 질문과 변경 요청을 나눈다. 숫자·단위가 있다는 이유만으로 조건을 바꾸지 않는다.
# '1세제곱미터당 몇 명'의 1㎥는 단위당 기준이지 물량이 아니다.
_CHANGE_WORDS = re.compile(r"바꿔|바꾸|바꿀|변경|수정|고쳐|(?:으)?로\s*해|계산해|다시\s*계산|늘려|줄여|추가|빼\s*줘|적용해"
                           r"|(?:이|으)?면\s*(?:얼마|어때|어떻게)")
# 확정된 견적이 있을 때 새 공종을 말했는지 판단한다(특정 표현 목록이 아니라 지금 공종의 낱말과 비교).
_JOSA = ("에서", "으로", "이야", "이요", "하고", "로", "은", "는", "이", "가", "을", "를", "도", "의", "에", "만", "야", "요",
         "과", "와", "랑")
_GENERIC_PREFIX = ("비용", "계산", "얼마", "견적", "공사비", "금액", "알려", "보여", "같은", "조건", "이대로", "그대로", "다시",
                   "지금", "현재", "원가", "도급", "부가세", "포함", "기준", "품셈", "인원", "뽑아", "부탁", "그러면", "어떻게")
_GENERIC = {"해", "해줘", "해주세요", "줘", "좀", "몇", "명", "총", "품", "그럼", "이제", "하면", "할래", "나와", "돼", "이거", "이걸",
            "그거", "이걸로", "그걸로", "전체", "내줘", "주세요", "드나", "드나요", "들어", "드는", "그", "이", "저", "것", "거"}
SCOPE_CURRENT, SCOPE_NEW = "지금 견적으로 계산", "새 견적 시작"
_LOOKUP_WORDS = re.compile(r"몇|얼마|무엇|뭐|어떻게|어디|왜|알려|궁금|\?")


def _lookup_only(message: str) -> bool:
    """조회·설명만 묻는 문장(변경 표현 없음)."""
    return bool(_LOOKUP_WORDS.search(message)) and not _CHANGE_WORDS.search(message)


def _answers_pending(state: DialogueState, message: str) -> bool:
    """대기 중인 서버 질문(붐 길이·물량 등)의 값을 문장으로 답했는지. 그런 답은 조회 질문이 아니다."""
    session, pending = state.get("session"), {question["field"] for question in state.get("pending") or []}
    if not session:
        return False
    changes = _rule_changes(session, message)
    spec = tools._spec(tools._item(session))
    quantity_field = tools._quantity_field(spec, tools._item(session)) if spec else None
    quantity_name = (quantity_field or {}).get("name")
    return bool((pending | {field["name"] for field in (spec or {}).get("inputs", []) if "default" in field})
                & set(changes.get("values") or {})) or (
        "quantity" in changes and (bool(pending & {"quantity", quantity_name})
            # 단위당 답변에서 생략한 물량도 나중에 같은 단위로 말하면 조건 답으로 받는다.
            or (state.get("goal") == "labor" and quantity_field
                and quantity_name not in tools._item(session).get("conditions", {})
                and tools.unit_key(changes["quantity"].get("unit")) == tools.unit_key(quantity_field.get("unit")))))


def _is_lookup(state: DialogueState, message: str) -> bool:
    return _lookup_only(message) and not _answers_pending(state, message)


def _words(text: str) -> list[str]:
    words = []
    for word in re.findall(r"[가-힣A-Za-z]+", unicodedata.normalize("NFKC", text or "")):
        for josa in _JOSA:
            if word.endswith(josa) and len(word) > len(josa) + 1:
                word = word[: -len(josa)]
                break
        words.append(word)
    return words


def _generic(word: str) -> bool:
    return word in _GENERIC or word.startswith(_GENERIC_PREFIX)


@cache
def _work_words() -> frozenset[str]:
    """품셈 전체 공종 제목의 낱말. 지금 공종에 없는 이 낱말이 나오면 다른 공종을 말한 것으로 본다."""
    index = get_search()[0]
    chunks = getattr(index, "chunks", None) or getattr(getattr(index, "bm25", None), "chunks", None) or []
    titles = {chunk.get("section") or "" for chunk in chunks} | {spec.get("section", "") for spec in load_specs().values()}
    return frozenset(word for title in titles for word in _words(title) if len(word) >= 2 and not _generic(word))


def _current_vocabulary(session: dict) -> tuple[str, str]:
    """지금 공종의 낱말: (절 제목, 입력·공통 공사 조건의 선택지·동의어). 질문 문장은 넣지 않는다(설치 같은 일반 낱말이 섞임)."""
    item = tools._item(session)
    spec = tools._spec(item) or {}
    title = " ".join([str((item.get("selection") or {}).get("section") or ""), str(spec.get("section", ""))])
    # 지금 견적의 품 항목(콘크리트공·콘크리트펌프차 등)도 지금 공종의 낱말이다.
    values = [str(line.get("name") or "") for line in (item.get("computed_result") or {}).get("unit_lines") or []]
    for field in [*spec.get("inputs", []), *_common_fields()]:
        allowed = field.get("allowed_values") if isinstance(field.get("allowed_values"), list) else []
        values += [*map(str, allowed), *map(str, (field.get("labels") or {}).values()),
                   *[str(word) for words in (field.get("synonyms") or {}).values() for word in words]]
    return title, " ".join(values)


def _cost_target(session: dict, message: str) -> str:
    """확정된 견적이 있을 때 요청이 어느 견적을 가리키는지: 'current' | 'new' | 'ambiguous'.

    공종을 말하지 않은 요청('비용 계산해줘')은 지금 견적이다. 지금 공종에 없는 공종 낱말만 있으면 새 견적,
    지금 공종 제목의 낱말과 다른 공종 낱말이 섞여 있으면 모호하다(상태를 바꾸지 않고 확인 질문).
    """
    title, values = _current_vocabulary(session)
    words = [word for word in _words(message) if not _generic(word)]
    other = [word for word in words if word not in title and word not in values and word in _work_words()]
    if not other:
        return "current"
    return "ambiguous" if any(word in title for word in words) else "new"


def _confirm_scope(state: DialogueState, message: str) -> dict:
    """모호한 요청: 지금 견적을 그대로 두고 어느 견적인지 묻는다. 고른 답은 run_turn이 처리한다."""
    section = (tools._item(state["session"]).get("selection") or {}).get("section") or "지금 공종"
    question = {"field": "scope", "question_id": "scope", "version": 1, "stage": "scope",
                "choices": [SCOPE_CURRENT, SCOPE_NEW], "labels": None, "decision_table": None, "reason": None,
                "ask": f"지금 견적({section})으로 계산할까요, 새 공종으로 견적을 시작할까요?", "request_text": message}
    return {"status": "needs_input", "data": {}, "missing": [question], "rejected": {}, "confirm_scope": True}


def _confirmed(session: dict | None) -> bool:
    return bool(session and (tools._item(session).get("selection") or {}).get("confirmed"))


def _about_current(session: dict, message: str) -> bool:
    """지금 견적의 품 항목(콘크리트공 등)을 묻는지."""
    lines = (tools._item(session).get("computed_result") or {}).get("unit_lines") or []
    return any(line["name"] in message for line in lines)


class DialogueState(TypedDict, total=False):
    request: dict
    session: dict | None       # EstimateSession(항목 하나)
    pending: list              # 현재 대기 질문(ref 포함)
    free_card_answers: int     # 성공해 저장된 무료 카드 답 턴 수
    pending_revision: int      # 질문을 새로 낼 때마다 오른다. 같은 필드의 예전 질문 답을 거른다
    goal: str | None           # "labor" | "cost"
    route: str | None
    turn: dict                 # 마지막 턴의 답변·출처·예산 기록
    scope_analysis: dict | None
    scope_source: str | None
    scope_stage: str | None
    scope_receipt: dict | None
    scope_owner_choices: dict
    unified_estimate: bool
    target_choices: dict
    target_message: str | None
    aggregate_parent: bool
    notices: list[str]
    quick_last: dict | None    # 빠른 질문 탭의 직전 질문·답(이어 묻기용)
    clarify_message: str | None  # v2 라우터가 되물은 원래 질문(버튼 답과 합쳐 다시 판단)


def new_dialogue() -> DialogueState:
    return {"session": None, "pending": [], "pending_revision": 0, "free_card_answers": 0,
            "goal": None, "route": None, "turn": {}, "scope_analysis": None,
            "scope_source": None, "scope_stage": None, "scope_receipt": None,
            "scope_owner_choices": {}, "unified_estimate": False,
            "target_choices": {}, "target_message": None, "aggregate_parent": False, "notices": [],
            "quick_last": None, "clarify_message": None}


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


class Budget:
    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self.clock, self.started, self.attempts, self.tool_calls = clock, clock(), 0, 0
        self.exhausted: str | None = None

    def remaining_ms(self) -> int:
        return int((TURN_SECONDS - (self.clock() - self.started)) * 1000)

    def llm_ok(self) -> bool:
        if self.attempts >= MAX_LLM_ATTEMPTS:
            self.exhausted = "LLM 시도 상한"
        elif self.remaining_ms() <= 500:
            self.exhausted = "시간 상한"
        return self.exhausted is None

    def record(self) -> dict:
        return {"llm_attempts": self.attempts, "tool_calls": self.tool_calls, "exhausted": self.exhausted,
                "elapsed_ms": round((self.clock() - self.started) * 1000)}


def _call_llm(budget: Budget, generate, prompt: dict, system: str, schema: dict) -> dict:
    """예산 안에서 한 번 부른다. 시도 수는 성공·실패 모두 예산에서 뺀다."""
    if not budget.llm_ok():
        raise client.LLMUnavailable(budget.exhausted)
    attempts = min(2, MAX_LLM_ATTEMPTS - budget.attempts)
    try:
        result = generate(json.dumps(prompt, ensure_ascii=False, default=str), system, response_schema=schema,
                          timeout_ms=max(1, budget.remaining_ms()), max_attempts=attempts,
                          retry_delays=[0.3] * (attempts - 1))
    except client.LLMUnavailable as exc:
        budget.attempts += max(1, exc.attempts)
        raise
    budget.attempts += getattr(result, "attempts", 1)
    data = json.loads(result.text if hasattr(result, "text") else result)
    if not isinstance(data, dict):
        raise ValueError("JSON 객체가 아닙니다")
    return data


# ---- load_session: 화면 답 검증 ----

def _label(state: DialogueState, name: str) -> str:
    """안내 문구의 조건 이름. 명세 질문('펌프차 붐 길이는? (…)')에서 이름만 뗀다. 없으면 필드명."""
    if name in LABELS or not state.get("session"):
        return LABELS.get(name, name)
    spec = tools._spec(tools._item(state["session"])) or {}
    field = next((f for f in spec.get("inputs", []) if f["name"] == name), None)
    return re.sub(r"\s*(?:은|는)?\?.*$", "", field["ask"]) if field else name


def _ref(question: dict, revision: int) -> str:
    return f"{question['question_id']}@{question['version']}@{revision}"


def _apply_answers(state: DialogueState, answers: dict, refs: dict, log: list, notices: list) -> None:
    current = {question["field"]: question for question in state["pending"]}
    session = state["session"]
    for name, value in answers.items():
        question = current.get(name)
        if question is None or refs.get(name) != question["ref"]:
            notices.append(f"{name}: 지금 확인하는 질문의 답이 아니라 반영하지 않았어요.")
            continue
        if name == "scope":
            if value in (SCOPE_CURRENT, SCOPE_NEW):
                state["scope_choice"] = (value, question.get("request_text") or "")
            else:
                notices.append("선택지에 없는 값이라 반영하지 않았어요.")
            continue
        if name == "work":
            outcome = tools.set_conditions(session, "", work=str(value), source="answer")
        elif isinstance(question.get("choices"), list) and value not in question["choices"] and not (
                question.get("labels") and value in question["labels"].values()):
            notices.append(f"{name}: 선택지에 없는 값이라 반영하지 않았어요.")
            continue
        else:
            outcome = tools.set_conditions(session, "", values={name: {"value": value}}, source="answer")
        log.append({"tool": "answers", "result": outcome})
        notices.extend(f"{_label(state, field)}: {reason}" for field, reason in outcome["rejected"].items())


# ---- tools: 도구 실행(LLM·규칙 공통) ----

def _run_tool_impl(state: DialogueState, name: str, args: dict, message: str, budget: Budget) -> dict:
    budget.tool_calls += 1
    session = state["session"]
    if name == "find_work":
        if not message:
            return {"status": "error", "data": {"reason": "새 견적은 질문 문장이 필요합니다"}}
        if _confirmed(session) and not state.get("scope_new"):
            target = _cost_target(session, message)
            if target == "ambiguous":
                return _confirm_scope(state, message)
            if target == "current":  # 새 공종을 말하지 않았다: 지금 견적을 초기화하지 않는다
                return {"status": "rejected", "missing": [], "rejected": {}, "data": {
                    "reason": "지금 견적이 있어 새 견적을 시작하지 않았어요. 지금 견적으로 계산하려면 estimate_cost를 부르세요."}}
        state["session"] = session = tools.new_estimate(message, state["request"].get("basis_date"))
        state["free_card_answers"] = 0
        # 계산 목표는 사용자 요청으로 정한다. 비용 요청이면 LLM이 compute_labor를 골라도 비용 목표를 유지한다.
        state["goal"] = ((state.get("goal") or "cost") if state.get("aggregate_parent")
                         else "cost" if _route(message, None) == "estimate" else "labor")
        state["fresh_session"] = True  # 첫 문장의 물량·조건은 변경이 아니라 시작 값이다
        result = tools.find_work(session)
        # 원래 요청의 물량은 LLM이 set_conditions를 생략해도 서버가 보존한다(서버 파서로 읽은 값·단위·근거).
        # 공종이 정해지면 명세 단위와 다시 대조한다. 물량이 여러 개면 고르지 않고 명세의 물량 질문으로 묻는다.
        quantity = _request_quantity(session, message)
        if quantity:
            kept = tools.set_conditions(session, message, quantity=quantity, source="text")
            result = {**result, "data": {**(result.get("data") or {}), "request_quantity": quantity,
                                         "request_quantity_rejected": kept["rejected"].get("quantity")}}
        return result
    if name == "search_standard":
        query = args.get("query") if isinstance(args.get("query"), str) and args["query"].strip() else message
        return tools.search_standard(query)
    if session is None:
        return {"status": "error", "data": {"reason": "견적을 먼저 시작해야 합니다(find_work)"}}
    if name == "set_conditions":
        edit_target = ("current" if state.get("aggregate_item_edit") else _cost_target(session, message))
        if not state.get("fresh_session") and not args.get("work") and _confirmed(session) \
                and not _answers_pending(state, message) and edit_target != "current":
            # 다른 공종(또는 모호한) 요청의 물량·조건을 지금 견적에 넣지 않는다(LLM이 불러도 같다).
            # 후보 공종으로 바꾸는 요청(args.work)은 set_conditions가 후보인지 검증한다.
            return {"status": "rejected", "missing": [], "rejected": {}, "data": {
                "reason": "다른 공종 요청이라 지금 견적의 조건을 바꾸지 않았어요. 새 견적은 find_work로 시작하세요."}}
        if not state.get("fresh_session") and _is_lookup(state, message):
            # 이번 턴에 시작한 견적이 아니면 조회 질문으로 저장된 조건을 바꾸지 않는다(LLM이 불러도 같다).
            return tools._result("ok", tools._item(session), {"applied": {}, "reason": "조회 질문이라 조건을 바꾸지 않았어요"})
        values, quantity, work = _values_arg(session, args.get("values")), args.get("quantity"), args.get("work") or None
        if values is False or (quantity is not None and not isinstance(quantity, dict)) \
                or (work is not None and not isinstance(work, str)):
            return {"status": "error", "data": {"reason": "set_conditions 인자 형식 오류"}}
        if isinstance(quantity, dict) and not str(quantity.get("value") or "").strip():
            quantity = None
        if isinstance(quantity, dict) and not quantity.get("unit"):
            # 단위를 빠뜨리면 사용자 문장의 근거 구절을 서버 파서로 읽어 같은 값의 단위를 쓴다.
            units = {unit for value, unit in tools._quantities(str(quantity.get("evidence") or ""))
                     if value == tools._fraction(quantity.get("value"))}
            if len(units) == 1:
                quantity = {**quantity, "unit": units.pop()}
        return tools.set_conditions(session, message, values=values or None, quantity=quantity, work=work, source="text")
    if name == "compute_labor":
        state["goal"] = state["goal"] or "labor"
        return tools.compute_labor(session, allow_per_unit=state["goal"] == "labor")
    if name == "estimate_cost":
        state["goal"] = "cost"
        if state.get("aggregate_parent"):
            return tools.price_item_for_aggregate(session)
        return tools.estimate_cost(session)
    if name == "explain_basis":
        return tools.explain_basis(session)
    if name == "confirm_scope":
        return _confirm_scope(state, message)
    return {"status": "error", "data": {"reason": f"알 수 없는 도구: {name}"}}


def _trace_tool_value(value, *, depth=0):
    """Retain useful tool facts while excluding free text and model/user explanations."""
    if depth > 6:
        return {"_omitted": "max_depth"}
    allowed = {"status", "id", "internal_id", "chunk_id", "table_id", "section", "section_no", "page",
               "pdf_page", "printed_page", "row", "column", "field", "name", "kind", "value", "unit",
               "score", "rank", "quantity", "selection", "candidates", "missing", "rejected", "data",
               "applied", "source", "rule_id", "rate_version", "rate", "unit_price", "amount", "total", "revision",
               "formula", "result", "division", "confirmed", "method", "fallback", "reason_code", "selected_conditions",
               "daily_volume", "daily_volume_m3", "work_days", "unit_basis", "per_unit_only", "review_status",
               "lines", "unit_lines", "person_days", "equipment_days", "equipment_units", "sections", "chunk_ids",
               "truncated", "decision", "spec_id", "section", "statement", "priced", "candidates", "reason",
               "has_spec", "search_info", "warnings", "queries", "api_calls"}
    if isinstance(value, dict):
        out = {}
        for key, child in value.items():
            if key not in allowed:
                continue
            if key == "value" and isinstance(child, str):
                if re.fullmatch(r"[+-]?(?:\d+(?:[.,]\d+)?|\d+/\d+)", child.strip()):
                    out[key] = child
            elif key == "rejected" and isinstance(child, dict):
                out[key] = {name: "rejected" for name in child}
            elif key == "missing" and isinstance(child, list):
                out[key] = [{k: item[k] for k in ("field", "stage", "question_id", "version") if k in item}
                            for item in child if isinstance(item, dict)]
            elif key == "sections" and isinstance(child, list):
                out[key] = [{"section": item.get("section"), "truncated": item.get("truncated"),
                             "chunk_ids": item.get("chunk_ids", [])} for item in child[:20] if isinstance(item, dict)]
            elif key == "candidates" and isinstance(child, list):
                out[key] = [{"rank": rank, **_trace_tool_value(item, depth=depth + 1)}
                            for rank, item in enumerate(child[:30], 1) if isinstance(item, dict)]
            else:
                out[key] = _trace_tool_value(child, depth=depth + 1)
        return out
    if isinstance(value, list):
        return [_trace_tool_value(child, depth=depth + 1) for child in value[:50]]
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return None


def _trace_tool_args(args):
    kept = {}
    numeric = re.compile(r"^[+-]?(?:\d+(?:[.,]\d+)?|\d+/\d+)$")
    for key, value in (args or {}).items():
        if key == "quantity" and isinstance(value, dict):
            if isinstance(value.get("value"), (int, float)) or isinstance(value.get("value"), str) and numeric.fullmatch(value["value"].strip()):
                kept[key] = {k: value[k] for k in ("value", "unit") if k in value and (k == "value" or isinstance(value[k], str))}
        elif key == "values" and isinstance(value, list):
            kept[key] = [{"field": item.get("field"), **({"value": item["value"]} if isinstance(item.get("value"), (int, float))
                         or isinstance(item.get("value"), str) and numeric.fullmatch(item["value"].strip()) else {})}
                         for item in value if isinstance(item, dict) and item.get("field")]
        elif key == "values" and isinstance(value, dict):
            kept[key] = {name: {"value": data.get("value")} for name, data in value.items()
                         if isinstance(data, dict) and isinstance(data.get("value"), (int, float))}
    return kept


def _trace_selected_conditions(state):
    session = state.get("session")
    if not session:
        return {}
    item = tools._item(session)
    spec = tools._spec(item) or {}
    fields = {field["name"]: field for field in [*spec.get("inputs", []), *_common_fields()]}
    selected = {}
    sources = [item.get("conditions") or {},
               {name: entry.get("value") for name, entry in (session.get("common_conditions") or {}).items()}]
    numeric = re.compile(r"^[+-]?(?:\d+(?:[.,]\d+)?|\d+/\d+)$")
    for values in sources:
        for name, value in values.items():
            field = fields.get(name, {})
            allowed = field.get("allowed_values")
            allowed = allowed if isinstance(allowed, list) else []
            if value in allowed or isinstance(value, (int, float)) or isinstance(value, str) and numeric.fullmatch(value.strip()):
                selected[name] = value
    return selected


def _run_tool(state: DialogueState, name: str, args: dict, message: str, budget: Budget) -> dict:
    if budget.tool_calls >= MAX_TOOL_CALLS or budget.remaining_ms() <= 0:
        budget.exhausted = budget.exhausted or "공유 도구/시간 예산 소진"
        return {"status": "needs_input", "data": {"reason": budget.exhausted}, "missing": [], "rejected": {}}
    before = {"tool": name, "args": _trace_tool_args(args)}
    session = state.get("session")
    if session and len(session.get("item_order") or []) > 1:
        before["item_id"] = session.get("active_item_id")
    elif session and state.get("aggregate_parent"):
        before["item_id"] = tools._item(session).get("item_id")
    with answer_trace.step(name, "tool", before) as trace_step:
        try:
            result = _run_tool_impl(state, name, args, message, budget)
        except BaseException:
            raise
        safe_output = _trace_tool_value(result)
        selected = _trace_selected_conditions(state)
        if selected:
            safe_output["selected_conditions"] = selected
        answer_trace.set_output(trace_step, safe_output)
        if trace_step and result.get("status") in ("rejected", "blocked", "needs_input"):
            trace_step["status"] = "rejected"
        return result


def _values_arg(session: dict, raw) -> dict | None | bool:
    """LLM의 조건 목록 [{field, value, evidence}]을 도구 인자 {field: {value, evidence}}로. 형식이 틀리면 False.

    구조화 출력은 값을 문자열로 주므로, 명세상 참/거짓 조건은 여기서 bool로 바꾼다(근거 대조는 도구가 한다).
    """
    if raw is None or isinstance(raw, dict):
        return raw
    if not isinstance(raw, list) or not all(isinstance(entry, dict) and isinstance(entry.get("field"), str) for entry in raw):
        return False
    spec = tools._spec(tools._item(session))
    kinds = {field["name"]: field["type"] for field in spec["inputs"]} if spec else {}
    values = {}
    for entry in raw:
        value = entry.get("value")
        if kinds.get(entry["field"]) == "boolean" and isinstance(value, str):
            value = True if value.strip().lower() in _TRUE else False if value.strip().lower() in _FALSE else value
        values[entry["field"]] = {"value": value, "evidence": entry.get("evidence")}
    return values


def _rule_actions(state: DialogueState, message: str, answered: bool) -> list[tuple[str, dict]]:
    """LLM 없이 쓰는 결정적 정책. 같은 도구를 같은 검증으로 부른다."""
    session = state["session"]
    finish = [("estimate_cost", {})] if state["goal"] == "cost" else [("compute_labor", {})]
    if answered and not message:
        return finish if session else []
    route = _route(message, state.get("route"))
    state["route"] = route
    if state.get("aggregate_parent") and session and not _confirmed(session) \
            and not tools._item(session).get("hits") and message:
        # A multi-item view already has a session, so the usual change parser
        # must not treat its initial quantity as an edit before finding the work.
        return _start_actions(state, message, "qa" if state.get("goal") == "labor" else "estimate")
    # '32m야'처럼 대기 질문에 값만 답한 문장은 라우터가 범위 밖으로 봐도 답으로 반영한다.
    # '높이를 6m로 정정해줘'처럼 이미 선택된 명세의 칸에 대한 명시적이고 검증된 값 변경도 같게
    # 취급한다(조회·보존절·다른 공종 요청은 _rule_changes가 grounded 검사로 걸러내 비어 있다).
    if route == "out_of_scope" and not _answers_pending(state, message):
        early_changes = (_rule_changes(session, message)
                         if session and _confirmed(session) and not _is_lookup(state, message) else {})
        if not early_changes:
            return []  # 진행 중인 견적을 범위 밖 질문으로 바꾸지 않는다
    # 어느 견적인지 먼저 정한다. 새 공종 문장의 물량·조건('자동문 3개소')을 지금 견적에 반영하지 않기 위해서다.
    # The parent multi-item runner has already selected this child as the edit
    # target. Sibling names in a preservation clause must not reopen the
    # current-vs-new-work decision inside that selected item.
    target = ("current" if state.get("aggregate_item_edit") else
              _cost_target(session, message) if _confirmed(session) and not _answers_pending(state, message) else "current")
    if route == "estimate" and target == "new":  # 새 세션을 만든 뒤 새 문장의 물량을 반영한다
        return _start_actions(state, message, route)
    if route == "estimate" and target == "ambiguous":  # 확인 전에는 물량·조건을 포함해 지금 상태를 바꾸지 않는다
        return [("confirm_scope", {})]
    computed = bool(session and tools._item(session).get("computed_result"))
    if computed and _BASIS_WORDS.search(message) and not tools._quantities(message):
        return [("explain_basis", {})]
    if computed and _is_lookup(state, message) and _about_current(session, message):
        return [("compute_labor", {})]  # 지금 견적의 품을 다시 보여준다(조건·물량·원가계산서 그대로)
    # 다른 공종(또는 모호한) 문장의 물량·조건은 지금 견적에 넣지 않는다.
    changes = _rule_changes(session, message) if session and target == "current" and not _is_lookup(state, message) else {}
    if session and changes:
        if route == "estimate":
            state["goal"] = "cost"
        return [("set_conditions", changes),
                ("estimate_cost", {}) if state["goal"] == "cost" else ("compute_labor", {})]
    if _confirmed(session) and route == "estimate":  # 새 공종을 말하지 않은 비용 요청: 지금 견적으로 계산
        state["goal"] = "cost"
        return [("estimate_cost", {})]
    if session and route == "qa" and not tools._quantities(message):
        return [("search_standard", {"query": message})]
    return _start_actions(state, message, route)


def _start_actions(state: DialogueState, message: str, route: str) -> list[tuple[str, dict]]:
    """새 견적 시작: 공종 찾기 → 같은 문장의 물량 → 품 또는 비용."""
    state["goal"] = "cost" if route == "estimate" else "labor"
    actions = [("find_work", {})]
    quantity = _rule_quantity(message)
    if quantity:
        actions.append(("set_conditions", {"quantity": quantity}))
    return actions + [("estimate_cost", {}) if state["goal"] == "cost" else ("compute_labor", {})]


def _request_quantity(session: dict, message: str, incoming: dict | None = None) -> dict | None:
    """새 견적 요청의 물량. 공종이 이미 정해졌으면 명세 물량 단위와 같은 물량이 하나일 때만(32m·15cm 같은 조건 값 제외),
    아니면 문장 속 물량이 하나일 때만 고른다. 여럿이면 고르지 않는다(명세의 물량 질문으로 묻는다)."""
    spec = tools._spec(tools._item(session))
    item = tools._item(session)
    field = (tools._quantity_field(spec, values=tools._selector_values(item, spec, incoming)) if spec else None)
    if not field:
        return _rule_quantity(message)
    if field.get("unit_by") and not field.get("unit"):
        return None  # 작업 종류를 알기 전에는 물량 단위를 정할 수 없다
    text = unicodedata.normalize("NFKC", message).casefold()
    found = [match for match in tools._QUANTITY.finditer(text) if not text[match.end():].lstrip().startswith("당")
             and tools.unit_key(match.group(2)) == tools.unit_key(field.get("unit"))]
    if len(found) != 1:
        return None
    return {"value": found[0].group(1).replace(",", ""), "unit": found[0].group(2), "evidence": found[0].group(0)}


def _rule_quantity(message: str, per_unit: bool = True) -> dict | None:
    """문장 속 물량이 하나면 그 물량. per_unit=False면 '1㎥당'처럼 단위당 기준은 물량으로 보지 않는다."""
    text = unicodedata.normalize("NFKC", message).casefold()
    found = [match for match in tools._QUANTITY.finditer(text)
             if per_unit or not text[match.end():].lstrip().startswith("당")]
    if len(found) != 1:
        return None
    return {"value": found[0].group(1).replace(",", ""), "unit": found[0].group(2), "evidence": found[0].group(0)}


def _rule_changes(session: dict, message: str) -> dict:
    """사용자 문장에서 서버 파서로 읽은 물량·조건 변경. 근거는 문장 그대로다."""
    changes: dict = {}
    # Parse quantity against this selected work's quantity unit. A follow-up
    # may mention a sibling quantity solely to preserve it (for example, paint
    # 120㎡ while keeping shutter quantity at 2개).
    spec = tools._spec(tools._item(session))
    values = extract_inputs(message, spec)[0] if spec else {}
    # 같은 문장이 작업 종류와 물량을 함께 바꾸면, 새 작업 종류의 단위로 물량을 읽는다.
    quantity = _request_quantity(session, message, {name: {"value": value} for name, value in values.items()})
    if quantity:
        changes["quantity"] = quantity
    quantity_name = (tools._quantity_field(spec) or {}).get("name") if spec else None
    values.update(tools._extract_common_inputs(message))
    found = {name: {"value": value, "evidence": message} for name, value in values.items() if name != quantity_name}
    if found:
        changes["values"] = found
    return changes


# ---- reply: 문장 작성과 대응 검증 ----

def _facts(state: DialogueState, log: list) -> tuple[list[dict], list[str]]:
    facts, literals = [], []
    last = {entry["tool"]: entry["result"] for entry in log}
    labor = (last.get("estimate_cost") or last.get("compute_labor") or {}).get("data") or {}
    if labor.get("unit_lines"):
        unit = (labor.get("unit_basis") or {}).get("per", "")[1:] or "단위"
        if labor.get("quantity"):
            facts.append({"id": "quantity", "item": "물량", "value": labor["quantity"], "unit": unit, "kind": "total",
                          "item_optional": True})
        for key, item, suffix, kind in (("daily_volume_m3", "일당 시공량", f"{unit}/일", "per_unit"),
                                        ("work_days", "작업일수", "일", "total")):
            if labor.get(key):
                facts.append({"id": key, "item": item, "value": labor[key], "unit": suffix, "kind": kind})
        if labor.get("work_days"):
            # 작업일수는 '약 2.31일'로 보여 준다. 검증은 정확값과 이 반올림 결과(소수 둘째 자리)만 허용한다.
            facts[-1].update(shown=approx(labor["work_days"]), rounded=str(rounded(labor["work_days"])))
        for index, line in enumerate(labor["unit_lines"]):
            value = line.get("applied", line.get("exact"))
            if value is None:
                continue
            facts.append({"id": f"line{index}", "item": line["name"], "value": value, "unit": line.get("unit") or "",
                          "kind": "lookup" if line.get("kind") == "lookup" else "per_unit"})
        literals += [labor.get("section") or "", *map(str, (labor.get("conditions") or {}).values())]
    cost = (last.get("estimate_cost") or {}).get("data") or {}
    for name, value in (cost.get("price_conditions") or {}).items():
        if reply_check._value(str(value)) is not None:  # 사용자가 준 가격 조건(레미콘 단가 등)
            facts.append({"id": name, "item": PRICE_LABELS.get(name, name), "value": str(value), "unit": "원",
                          "kind": "per_unit", "item_optional": True})
    statement = cost.get("statement") or {}
    for key, value in (statement.get("totals") or {}).items():
        if key in TOTAL_LABELS and value is not None:
            facts.append({"id": key, "item": TOTAL_LABELS[key], "value": str(value), "unit": "원", "kind": "total"})
    for question in state["pending"]:
        literals += [question["ask"], *map(str, question.get("choices") or [])]
    return facts, literals


# 도구를 하나도 안 쓰고 끝난 턴의 안내. 입구가 견적으로 넘겼는데 이 문구가 나오면 견적할 작업을 못 찾은 것이다.
NO_WORK_ANSWER = "공사비·품셈과 관련된 질문을 해 주세요."


def _template(state: DialogueState, log: list, facts: list[dict], notices: list) -> str:
    by_id = {fact["id"]: fact for fact in facts}
    parts = list(notices)
    last = log[-1]["result"] if log else None
    answer = None
    if "contract_amount" in by_id:
        answer = f"도급액(부가세 포함) {reply_check.display(by_id['contract_amount']['value'])}원으로 계산했어요."
    elif any(key.startswith("line") and fact.get("kind") == "lookup" for key, fact in by_id.items()):
        lines = ", ".join(f"{fact['item']} {reply_check.display(fact['value'])}{fact['unit']}" for key, fact in by_id.items()
                          if key.startswith("line") and fact.get("kind") == "lookup")
        answer = f"원문 조회값: {lines}"
    elif any(key.startswith("line") for key in by_id):
        lines = ", ".join(f"{fact['item']} {reply_check.display(fact['value'])}{fact['unit']}" for key, fact in by_id.items()
                          if key.startswith("line"))
        answer = f"1단위당 품: {lines}"
    elif last and last.get("status") == "ok" and "citations" in last.get("data", {}):
        answer = f"계산에 쓴 품셈 원문 근거 {len(last['data']['citations'])}건을 확인했어요. 견적 조건은 그대로예요."
    elif last and last.get("status") == "ok" and "sections" in last.get("data", {}):
        answer = "관련 품셈 원문: " + ", ".join(section["section"] for section in last["data"]["sections"][:3])
    elif last and last.get("data", {}).get("reason"):
        answer = str(last["data"]["reason"])
    elif not log:
        answer = NO_WORK_ANSWER
    if state["pending"]:
        # 조회만 한 턴(대기 질문 유지)이면 물은 내용을 먼저 답하고 대기 질문을 다시 안내한다.
        if state.get("pending_kept") and answer:
            parts.append(answer)
        stage = state["pending"][0].get("stage")
        parts.append({"work": "먼저 공종을 골라 주세요.",
                      "price": "비용을 계산하려면 아래 가격 질문에 답해 주세요.",
                      "scope": "지금 견적은 그대로예요. 어느 견적으로 계산할지 골라 주세요."}.get(
            stage, "품을 계산하려면 아래 질문에 답해 주세요."))
    elif answer:
        parts.append(answer)
    return "\n".join(part for part in parts if part)


def _reply(state: DialogueState, log: list, notices: list, message: str, budget: Budget, generate, use_llm: bool) -> dict:
    knowledge = next((e['result'].get('data', {}).get('knowledge') for e in reversed(log)
                      if e['tool']=='search_standard' and e['result'].get('data', {}).get('knowledge')), None)
    if knowledge:
        # Do not ask the dialogue model to rewrite verified evidence or upgrade its state.
        return {'text': knowledge['answer'], 'source': 'knowledge-v1', 'rejected': None, 'knowledge': knowledge}
    facts, literals = _facts(state, log)
    quantity_hint = ("총 인원·작업일수가 필요하면 물량을 알려 주세요."
                     if not state["pending"] and any(entry["result"].get("data", {}).get("per_unit_only") for entry in log)
                     else "")
    assumptions = tools._item(state["session"]).get("assumptions", "") if state.get("session") else ""
    template = _template(state, log, facts, notices)
    if assumptions:
        template += "\n" + assumptions
    if quantity_hint:
        template += "\n" + quantity_hint
    if not use_llm or not log:
        return {"text": template, "source": "template", "rejected": None}
    # 사용자에게 보일 값은 기존 표시 규칙(끝나는 소수 그대로, 순환소수 괄호 표기)으로 준다. 검증은 정확값으로 한다.
    shown = [{**fact, "value": fact.get("shown") or reply_check.display(fact["value"])} for fact in facts]
    prompt = {"user_message": message, "notices": notices, "facts": shown, "quantity_hint": quantity_hint,
              "assumptions": assumptions,
              "pending_questions": [question["ask"] for question in state["pending"][:1]],
              "tool_results": [{"tool": entry["tool"], "status": entry["result"]["status"],
                                "data": _compact(entry["result"].get("data", {}))} for entry in log]}
    try:
        data = _call_llm(budget, generate, prompt, (PROMPTS / "reply.md").read_text(encoding="utf-8"), REPLY_SCHEMA)
    except Exception as exc:  # noqa: BLE001 - 문장 작성 실패는 도구 결과를 버리지 않고 템플릿으로 답한다
        return {"text": template, "source": "template", "rejected": f"{type(exc).__name__}: {exc}"}
    session = state.get("session")
    item = tools._item(session) if session else {}
    spec = tools._spec(item) if session else None
    refused = {name: value for e in log if e["tool"] in ("set_conditions", "answers")
               for name, value in ((e["result"].get("data") or {}).get("refused") or {}).items()}
    # 서버 문자열: 기준 문서명('2026 건설공사 표준품셈'), 공종 이름, 지금 조건 값(기존 32m 유지 등), 거부한 조건의 선택지.
    literals += [citation.CODE, str((item.get("selection") or {}).get("section") or ""),
                 str((item.get("selection") or {}).get("section_no") or ""),
                 *_citation_names([entry["result"].get("data") for entry in log]),
                 *[str(c.get(key, "")) for c in item.get("candidates") or [] for key in ("section", "section_no")],
                 *map(str, (item.get("conditions") or {}).values()),
                 *[str(v) for f in (spec or {}).get("inputs", []) if f["name"] in refused
                   and isinstance(f.get("allowed_values"), list) for v in f["allowed_values"]]]
    # 근거 설명 턴에는 원문 인용 속 숫자(할증률·조항 번호 등)를 그대로 옮길 수 있다.
    quoted = [c.get("quote") or "" for e in log if e["tool"] == "explain_basis"
              for c in (e["result"].get("data") or {}).get("citations", [])]
    problem = reply_check.verify(data.get("text"), facts, literals, quoted=quoted, refused=list(refused.values()))
    if problem:
        return {"text": template, "source": "template", "rejected": problem, "rejected_text": data.get("text")}
    text = "\n".join([*notices, data["text"]])
    if assumptions and assumptions not in text:
        text += "\n" + assumptions
    if quantity_hint and quantity_hint not in text:
        text += "\n" + quantity_hint
    return {"text": text, "source": "llm", "rejected": None}


def _citation_names(value) -> list[str]:
    """도구 결과 속 인용(code가 있는 dict)의 절 제목·소제목. 숫자가 들어 있지만 계산값이 아닌 서버 문자열이다.
    인용의 값·쪽수·원문(quote)은 넣지 않는다."""
    if isinstance(value, dict):
        own = [value[key] for key in ("section", "subsection") if "code" in value and isinstance(value.get(key), str)]
        return own + [name for child in value.values() for name in _citation_names(child)]
    if isinstance(value, list):
        return [name for child in value for name in _citation_names(child)]
    return []


def _compact(data: dict) -> dict:
    """LLM에 줄 도구 결과. 원문 인용·계산 근거 같은 큰 필드는 줄인다."""
    keep = {}
    for key, value in data.items():
        if key in ("statement",):
            keep[key] = {"totals": (value or {}).get("totals"), "status": (value or {}).get("status")}
        elif key in ("priced", "provenance"):
            continue
        elif key == "citations":
            keep[key] = [{"section": c.get("section") or c.get("title"), "quote": (c.get("quote") or "")[:200]}
                         for c in value[:6]]
        elif key == "sections":
            keep[key] = [{"section": s["section"], "text": s["text"][:1500]} for s in value[:3]]
        else:
            keep[key] = value
    return keep


# ---- 한 턴 ----

# ---- v2 라우터 연결 (ROUTER_V2=on, 기본 꺼짐) ----
# 한 턴에 AI 판단은 한 번만 한다. 그 턴의 메시지에 대한 판단을 여기 두고, 예전 규칙 대신 쓴다.
_V2_LABEL: contextvars.ContextVar[tuple[str, str, dict | None] | None] = contextvars.ContextVar("router_v2_label", default=None)
CLARIFY_FIELD = "router_clarify"


def _route(message: str, previous_route: str | None = None) -> str:
    """이 턴 메시지에 대한 v2 판단이 있으면 그것을, 없으면 예전 규칙 결과를 돌려준다."""
    cached = _V2_LABEL.get()
    if cached and cached[0] == message:
        return cached[1]
    return _rule_route(message, previous_route)


def _v2_is_calc(r: dict) -> bool:
    """돈은 묻지 않았지만 물량으로 품을 계산해야 하는 질문(설계 11절 정할 것 ①). 라우터 값만 본다."""
    return r["kind"] == "qa" and r.get("wants") == "calculate" and bool(r.get("quantity")) and r.get("target") is not None


def _v2_qa_requests(message: str) -> list[dict]:
    """이번 턴 v2 라우터의 상담 요청(계산 질문 제외). 없으면 빈 목록(예전 상담 검색을 쓴다)."""
    cached = _V2_LABEL.get()
    if not cached or cached[0] != message or not cached[2]:
        return []
    return [r for r in cached[2].get("requests") or [] if r["kind"] == "qa" and not _v2_is_calc(r)]


def _v2_plan(message: str) -> dict | None:
    """이번 턴 v2 라우터가 뽑은 새 견적 요청을 그대로 견적 계획으로 옮긴다(낱말 규칙으로 다시 쪼개지 않는다).
    근거 구절이 문장에 있는지는 라우터가 이미 확인했다."""
    cached = _V2_LABEL.get()
    if not cached or cached[0] != message or not cached[2]:
        return None
    requests = [r for r in cached[2].get("requests") or []
                if (r["kind"] == "estimate" and r["estimate_mode"] == "new") or _v2_is_calc(r)]
    if not requests or any(r.get("target") is None for r in requests):
        return None
    items = []
    for number, req in enumerate(requests, 1):
        quantity, conditions = req.get("quantity"), req.get("conditions") or []
        spans = [{"kind": "work", "value": req["target"]["user_text"], "text": req["target"]["evidence"]}]
        if quantity:
            spans.append({"kind": "quantity", "value": quantity["value"], "text": quantity["evidence"]})
        spans += [{"kind": "condition", "value": c["text"], "text": c["evidence"]} for c in conditions]
        item = {"item_id": f"i{number}", "request_text": " ".join(dict.fromkeys(span["text"] for span in spans)),
                "source_spans": spans, "router_request": req}
        if quantity and quantity.get("unit"):
            item["quantity"] = {"value": quantity["value"].replace(",", ""), "unit": quantity["unit"]}
        items.append(item)
    # 돈을 묻는 요청이 하나도 없으면 품까지만 계산한다
    goal = "cost" if any(r["kind"] == "estimate" for r in requests) else "labor"
    return {"original_request": message, "items": items, "goal": goal}


def _v2_previous(state: DialogueState) -> dict | None:
    route = state.get("route")
    if route not in ("estimate", "qa"):
        return None
    return {"kind": "estimate_result" if route == "estimate" else "qa_answer",
            "last_answer_summary": str((state.get("turn") or {}).get("answer") or "")[:300]}


def _v2_label(res: dict) -> str:
    if res["status"] != "ok":
        return "failed"
    out = res["output"]
    if out["route"] != "work":
        return out["route"]
    return "estimate" if any(r["kind"] == "estimate" or _v2_is_calc(r) for r in out["requests"]) else "qa"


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
    if (os.environ.get("AGENT_LOOP") != "on" or _V2_LABEL.get() is not None or not message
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
    token = _V2_LABEL.set((message, label, {"v3_loop": loop}))
    try:
        result = _run_turn(state, request, generate, clock)
    finally:
        _V2_LABEL.reset(token)
    entry = [{"tool": "agent_entry", "label": label, "calls": loop["calls"]}]
    turn = result.get("turn") or {}
    if label == "estimate" and turn.get("answer") == NO_WORK_ANSWER and not result.get("session") and not result.get("pending"):
        # 견적으로 넘겼지만 견적할 작업을 못 찾았다(예: "날씨와 공사비의 상관관계"). 안내 문구 대신 상담으로 다시 답한다.
        loop = consult.ask(message, allow_estimate=False)
        token = _V2_LABEL.set((message, "qa", {"v3_loop": loop}))
        try:
            result = _run_turn(state, request, generate, clock)
        finally:
            _V2_LABEL.reset(token)
        entry.append({"tool": "agent_entry", "label": "qa", "calls": loop["calls"], "reason": "estimate_without_work"})
    turn = result.get("turn")
    if isinstance(turn, dict):
        turn["trace"] = [*entry, *(turn.get("trace") or [])]
    return result


def run_turn(state: DialogueState, request: dict, generate=None, clock=time.monotonic) -> DialogueState:
    """턴 입구. AGENT_LOOP=on이면 에이전트가, ROUTER_V2=on이면 v2 라우터가 갈래를 한 번 정하고, 나머지는 기존 흐름(_run_turn)을 쓴다."""
    entered = _agent_entry(state, request, generate, clock)
    if entered is not None:
        return entered
    if (os.environ.get("ROUTER_V2") != "on" or _V2_LABEL.get() is not None or request.get("restart")
            or request.get("_multi_item_id") or request.get("mode") == "quick"):
        return _run_turn(state, request, generate, clock)
    state = state or new_dialogue()
    answers = request.get("answers") or {}
    message = (request.get("message") or "").strip()
    if CLARIFY_FIELD in answers:  # 되묻기 버튼 답: 원래 질문 + 고른 값으로 다시 판단한다
        question = next((q for q in state.get("pending") or [] if q.get("field") == CLARIFY_FIELD), None)
        if not question or (request.get("refs") or {}).get(CLARIFY_FIELD) != question.get("ref")                 or answers[CLARIFY_FIELD] not in (question.get("choices") or []):
            return _template_turn(state, "선택 카드가 오래되었어요. 질문을 다시 보내 주세요.", [])
        # 고른 값은 갈래 판단에만 쓰고, 이후 흐름(범위·검색)에는 사용자의 원래 질문만 넘긴다.
        message = state.get("clarify_message") or ""
        routing_message = f"{message} (원하는 것: {answers[CLARIFY_FIELD]})"
        state = {**state, "pending": [], "clarify_message": None}
        request = {key: value for key, value in request.items() if key not in ("answers", "refs")}
        request["message"] = message
    elif not message or answers:
        return _run_turn(state, request, generate, clock)
    else:
        routing_message = message
    from backend.agent.v2 import router as v2router
    res = v2router.route_turn(routing_message, _v2_previous(state))
    label = _v2_label(res)
    trace = [{"tool": "router_v2", "status": res["status"], "label": label,
              "calls_used": res.get("calls_used"), "errors": res.get("errors") or []}]
    if label == "failed":
        return _template_turn(state, "잠시 후 다시 시도해 주세요.", trace)
    if label == "clarify":
        clarify = res["output"].get("clarify") or {}
        ask, options = clarify.get("ask") or "어떤 결과를 원하시는지 알려 주세요.", clarify.get("options") or []
        revision = (state.get("pending_revision") or 0) + 1
        pending = []
        if options:
            version = question_version(message, CLARIFY_FIELD, options)
            pending = [{"field": CLARIFY_FIELD, "question_id": CLARIFY_FIELD, "version": version,
                        "scope": "clarify", "item_id": None, "stage": "clarify", "kind": "choice",
                        "required": True, "ask": "원하는 답을 골라 주세요", "choices": list(options),
                        "ref": _ref({"question_id": CLARIFY_FIELD, "version": version}, revision)}]
        working = _template_turn(state, ask, trace, pending)
        working["pending_revision"], working["clarify_message"] = revision, message
        return working
    token = _V2_LABEL.set((message, label, res.get("output")))
    try:
        result = _run_turn(state, request, generate, clock)
    finally:
        _V2_LABEL.reset(token)
    turn = result.get("turn")
    if isinstance(turn, dict):
        turn["trace"] = [*trace, *(turn.get("trace") or [])]
    return result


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
            v2_plan = _v2_plan(message_for_scope)
            analysis = {} if v2_plan else scope.analyze_request(message_for_scope)
            questions = [] if v2_plan else _scope_questions(analysis, working.get("pending_revision", 0) + 1)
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
            if v2_plan or analysis.get("work_items"):
                # A one-item request uses this same scope/session/runner path; no legacy single-estimate fork.
                plan = v2_plan
                if not plan:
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
            v2_qa = None if os.environ.get("AGENT_LOOP") == "on" else _v2_qa_requests(message)
            if os.environ.get("AGENT_LOOP") == "on":  # v3 도구 루프 시험판(기본 꺼짐). 라우터 v2 호출을 건너뛴다
                from backend.agent.v3 import consult
                cached = _V2_LABEL.get()  # 입구에서 에이전트가 이미 답했으면 다시 부르지 않는다
                loop = (cached[2]["v3_loop"] if cached and cached[0] == message and "v3_loop" in (cached[2] or {})
                        else consult.ask(message))
                result = {"status": "ok", "data": {"knowledge": consult.to_knowledge(loop), "sections": [],
                                                   "v3_loop": {k: loop[k] for k in ("status", "calls", "steps", "errors")}},
                          "missing": [], "rejected": {}, "revision": None}
            elif v2_qa:
                from backend.agent.v2 import qa as v2qa
                out = v2qa.ask(message, v2_qa)
                result = {"status": "ok", "data": {"knowledge": out["knowledge"], "sections": [], "v2_qa": out["trace"]},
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


def _stops(tool: str, result: dict) -> bool:
    """이번 턴을 멈출 결과. 공종 미확정(find_work의 needs_input) 뒤에는 같은 문장의 물량·조건을 마저 반영한다."""
    if result.get("data", {}).get("knowledge") or result["status"] in ("not_found", "blocked", "error") or result.get("confirm_scope"):
        return True
    return result["status"] == "needs_input" and tool != "find_work"


def _summary(state: DialogueState) -> dict:
    session = state["session"]
    if not session:
        return {"estimate": None}
    item = tools._item(session)
    spec = tools._spec(item)
    fields = {field["name"]: field["allowed_values"] if isinstance(field["allowed_values"], list) else field["type"]
              for field in (spec["inputs"] if spec else [])}
    fields.update({field["name"]: field["allowed_values"] for field in _common_fields()})
    return {"goal": state["goal"], "work": (item.get("selection") or {}).get("section"),
            "work_confirmed": bool((item.get("selection") or {}).get("confirmed")),
            "work_candidates": [c["section"] for c in item.get("candidates") or []], "fields": fields,
            "quantity": item.get("quantity"), "conditions": item.get("conditions"),
            "common": {name: entry["value"] for name, entry in session["common_conditions"].items()},
            "has_labor_result": bool(item.get("computed_result")),
            "has_current_estimate": tools.current_estimate(session) is not None,
            "pending_questions": [{"field": q["field"], "ask": q["ask"]} for q in state["pending"]]}


def _inputs_key(state: DialogueState):
    """견적 입력의 식별값. 이 값이 그대로면 이번 턴은 조건·물량·공종을 바꾸지 않은 것이다."""
    session = state.get("session")
    if not session:
        return None
    item = tools._item(session)
    return session["estimate_id"], session["revision"], item["input_revision"], item.get("selection")


def _update_pending(state: DialogueState, log: list, refresh: bool = True) -> None:
    """마지막 도구 결과로 대기 질문을 정한다. 새로 낼 때마다 revision을 올려 예전 질문의 답을 거른다.

    refresh=False(입력 변경·카드 답이 없는 턴)면 대기 질문과 ref를 그대로 둔다(단위당 인원·근거·원문 검색 등 조회).
    단, 계산 도구가 다른 필수 질문을 돌려주면(품 → 비용으로 목표가 바뀌어 관급/사급이 필요해진 경우) 새로 낸다.
    같은 질문을 다시 보여줄 때는 ref를 바꾸지 않는다. 조건·공종이 실제로 바뀌면(refresh=True) 질문을 다시 정해
    예전 ref의 답은 계속 거부한다.
    """
    if not refresh:
        calc = [entry["result"] for entry in log
                if entry["tool"] in ("compute_labor", "estimate_cost") or entry["result"].get("confirm_scope")]
        if not calc or calc[-1]["status"] != "needs_input":
            return
        asked = lambda questions: [(q["field"], q["question_id"], q["version"]) for q in questions]  # noqa: E731
        if asked(calc[-1]["missing"]) != asked(state["pending"]):
            state["pending_revision"] += 1
            state["pending"] = [{**question, "ref": _ref(question, state["pending_revision"])}
                                for question in calc[-1]["missing"]]
        return
    results = [entry["result"] for entry in log if entry["tool"] != "answers"]
    if not results and not log:
        return
    last = results[-1] if results else None
    if last and last["status"] == "needs_input":
        state["pending_revision"] += 1
        state["pending"] = [{**question, "ref": _ref(question, state["pending_revision"])} for question in last["missing"]]
    elif last or log:
        state["pending"] = []


def _run_multi_turn(working: DialogueState, request: dict, generate, clock, budget: Budget) -> DialogueState:
    """Resume item views under one persisted session and one request budget."""
    message = (request.get("message") or "").strip()
    if message and re.search(r"새\s*견적|새로\s*(?:견적|계산)", message):
        fresh = new_dialogue()
        return run_turn(fresh, {"message": message, "basis_date": request.get("basis_date"),
                                "_shared_budget": budget}, generate=generate, clock=clock)
    session = copy.deepcopy(working["session"])
    answers, refs = request.get("answers") or {}, request.get("refs") or {}
    current_refs = {q["field"]: q.get("ref") for q in working.get("pending") or []}
    stale_fields = [name for name in answers if name not in current_refs or refs.get(name) != current_refs.get(name)]
    target_item_id = None
    target_message = message
    pending_answer_items, value_items = [], []
    if message and not request.get("_multi_start"):
        for item_id in session["item_order"]:
            view = copy.deepcopy(session)
            view["items"] = {item_id: copy.deepcopy(session["items"][item_id])}
            view["item_order"] = [item_id]
            view["active_item_id"] = item_id
            child = new_dialogue()
            child.update(session=view, goal=working.get("goal"), route="estimate",
                         pending=[{**question, "field": question["field"].split("::", 1)[1]}
                                  for question in working.get("pending") or []
                                  if question.get("item_id") == item_id and "::" in question["field"]])
            if _answers_pending(child, message):
                pending_answer_items.append(item_id)
            spec = tools._spec(session["items"][item_id])
            if spec and extract_inputs(message, spec)[0]:
                value_items.append(item_id)  # 이 문장의 조건 값(수직고 10m 등)을 읽을 수 있는 작업
    ambiguous_pending_answer = len(pending_answer_items) > 1
    if answers.get("target_item") is not None:
        choices = working.get("target_choices") or {}
        question = next((q for q in working.get("pending") or [] if q.get("field") == "target_item"), None)
        selected = answers["target_item"]
        if not question or refs.get("target_item") != question.get("ref") or selected not in choices:
            working["turn"] = {"answer": "항목 선택 카드가 오래되었어요. 바뀔 항목을 다시 골라 주세요.",
                               "answer_source": "template", "tools": [], "trace": [],
                               "llm_info": budget.record(), "last_status": "needs_input"}
            working.pop("request", None)
            return working
        target_item_id = choices[selected]
        target_message = working.get("target_message") or ""
        working["target_choices"], working["target_message"] = {}, None
    elif message and not request.get("_multi_start"):
        route = _route(message, working.get("route"))
        is_edit = bool(_CHANGE_WORDS.search(message) or _rule_quantity(message, per_unit=False))
        if route == "qa" and not is_edit and not pending_answer_items:
            qa = new_dialogue()
            qa["route"] = "qa"
            qa_result = run_turn(qa, {"message": message, "_multi_item_id": "qa",
                                      "_shared_budget": budget}, generate=generate, clock=clock)
            working["turn"] = qa_result.get("turn", {})
            working["route"] = "qa"
            working.pop("request", None)
            return working
        tokens = {word for word in _words(message) if len(word) >= 2 and not _generic(word)}
        explicit = [item_id for item_id in session["item_order"] if item_id in message]
        scored = []
        for item_id in session["item_order"]:
            item = session["items"][item_id]
            selection = item.get("selection") or {}
            vocabulary = _words(item.get("request_text", "") + " " + str(selection.get("section") or ""))
            score = len(tokens.intersection(vocabulary))
            if score:
                scored.append((score, item_id))
        scored.sort(reverse=True)
        if len(explicit) == 1:
            target_item_id = explicit[0]
        elif len(session["item_order"]) == 1 and is_edit:
            # Preserve the established single-estimate edit flow: with only
            # one item, its target is unambiguous and needs no target card.
            target_item_id = session["item_order"][0]
        elif scored and (len(scored) == 1 or scored[0][0] > scored[1][0]):
            target_item_id = scored[0][1]
        elif len(pending_answer_items) == 1:
            target_item_id = pending_answer_items[0]
        elif len(value_items) == 1:
            target_item_id = value_items[0]
        elif ambiguous_pending_answer or is_edit or route == "estimate":
            choices = {f"{i + 1}. {session['items'][item_id].get('request_text', item_id)}": item_id
                       for i, item_id in enumerate(session["item_order"])}
            qid = "target_item"
            version = question_version(session["estimate_id"], message,
                                       [(item_id, session["items"][item_id]["input_revision"])
                                        for item_id in session["item_order"]])
            question = {"field": qid, "question_id": qid, "version": version, "scope": "intent",
                        "item_id": None, "stage": "scope", "kind": "choice", "required": True,
                        "ask": "어느 작업의 조건이나 물량을 바꿀까요?", "choices": list(choices),
                        "ref": _ref({"question_id": qid, "version": version}, working.get("pending_revision", 0) + 1)}
            working["target_choices"], working["target_message"] = choices, message
            working["pending"] = [question]
            working["pending_revision"] = working.get("pending_revision", 0) + 1
            working["turn"] = {"answer": "합계는 유지하고 바꿀 작업을 골라 주세요.", "answer_source": "template",
                               "tools": [], "trace": [], "llm_info": budget.record(), "last_status": "needs_input"}
            working.pop("request", None)
            return working
    pending_by_item: dict[str, list[dict]] = {item_id: [] for item_id in session["item_order"]}
    common_questions = []
    for question in working.get("pending") or []:
        if question.get("scope") == "common":
            common_questions.append(question)
            continue
        item_id = question.get("item_id")
        if item_id in pending_by_item:
            pending_by_item[item_id].append(question)

    # Shared workbook conditions are answered once and invalidate only the combined statement.
    for question in common_questions:
        key = question["field"]
        if key in answers and refs.get(key) == question.get("ref"):
            try:
                tools.set_common(session, key, answers[key])
                session["pending_questions"].pop(question.get("question_id"), None)
            except PlanError as exc:
                working.setdefault("notices", []).append(str(exc))

    processed = []
    trace_rows = []
    new_pending = []
    should_process_all = bool(request.get("_multi_start"))
    continue_requested = any(name.endswith("::continue") and refs.get(name) for name in answers)
    for item_id in session["item_order"]:
        item = session["items"][item_id]
        item_questions = pending_by_item.get(item_id, [])
        supplied = {}
        supplied_refs = {}
        is_continue = False
        for question in item_questions:
            composite = question["field"]
            if composite in answers and refs.get(composite) == question.get("ref"):
                if composite.endswith("::continue"):
                    is_continue = True
                else:
                    raw_field = composite.split("::", 1)[1]
                    supplied[raw_field] = answers[composite]
                    supplied_refs[raw_field] = question["ref"].split("::", 1)[-1]
        first_run = should_process_all and not item.get("hits") and not item.get("candidates")
        targeted_edit = target_item_id == item_id and bool(target_message)
        if item_questions and not supplied and not is_continue and not first_run and not targeted_edit:
            new_pending.extend(item_questions)
            continue
        if item.get("status") in ("PRICED", "UNSUPPORTED", "NOT_FOUND", "BLOCKED", "ERROR") \
                and not supplied and not first_run and target_item_id != item_id:
            continue
        if not first_run and not supplied and not is_continue and not targeted_edit:
            # A tool budget stop is resumable only by an explicit Continue card.
            if item.get("status") == "NEEDS_WORK" and budget.tool_calls >= MAX_TOOL_CALLS:
                version = str(item.get("input_revision", 0))
                qid = f"{item_id}:continue"
                new_pending.append({"field": f"{item_id}::continue", "question_id": qid,
                                   "version": version, "scope": "item", "item_id": item_id,
                                   "ask": f"{item_id} 작업의 검색·계산을 계속할까요?", "choices": ["계속 진행"],
                                   "ref": f"{item_id}::{qid}@{version}@{working.get('pending_revision', 0) + 1}"})
            continue
        if budget.tool_calls >= MAX_TOOL_CALLS or budget.remaining_ms() <= 0:
            if item.get("status") == "NEEDS_WORK":
                qid = f"{item_id}:continue"
                version = str(item.get("input_revision", 0))
                new_pending.append({"field": f"{item_id}::continue", "question_id": qid,
                                   "version": version, "scope": "item", "item_id": item_id,
                                   "ask": f"{item_id} 작업의 검색·계산을 계속할까요?", "choices": ["계속 진행"],
                                   "ref": f"{item_id}::{qid}@{version}@{working.get('pending_revision', 0) + 1}"})
            continue

        view = copy.deepcopy(session)
        view["items"] = {item_id: copy.deepcopy(item)}
        view["item_order"] = [item_id]
        substate = new_dialogue()
        view["active_item_id"] = item_id
        substate.update(session=view, goal=working.get("goal") or "cost", route="estimate",
                        aggregate_parent=True,
                        aggregate_item_edit=target_item_id == item_id and bool(target_message),
                        # Child turn refs share the persisted conversation's
                        # monotonic revision. Resetting to new_dialogue()'s 0
                        # would let an old card ref survive an item edit.
                        pending_revision=working.get("pending_revision", 0))
        substate["pending"] = [{**q, "field": q["field"].split("::", 1)[1],
                                "ref": q["ref"].split("::", 1)[-1]} for q in item_questions
                               if not q["field"].endswith("::continue")]
        local_request = {"message": (target_message if targeted_edit else item.get("request_text", ""))
                         if (first_run or is_continue or targeted_edit) else None,
                         "answers": supplied or None, "refs": supplied_refs or None,
                         "basis_date": request.get("basis_date"), "_multi_item_id": item_id,
                         "_shared_budget": budget}
        if supplied and not first_run and not targeted_edit:
            local_request["message"] = None
        result = run_turn(substate, local_request, generate=generate, clock=clock)
        returned_session = result.get("session")
        if returned_session and returned_session.get("item_order"):
            returned_item = returned_session["items"][returned_session["item_order"][0]]
            # Keep the source-stable outer ID even though legacy tools use a one-item view.
            returned_item["item_id"] = item_id
            session["items"][item_id] = returned_item
            for q in result.get("pending") or []:
                qid = q.get("question_id", q["field"])
                raw_ref = q.get("ref", "")
                composite = f"{item_id}::{qid}"
                new_pending.append({**q, "field": f"{item_id}::{q['field']}", "question_id": composite,
                                    "item_id": item_id, "scope": "item", "ref": f"{item_id}::{raw_ref}"})
        processed.extend((result.get("turn") or {}).get("tools", []))
        trace_rows.extend({**entry, "item_id": item_id} for entry in
                          ((result.get("turn") or {}).get("trace") or []))

    # Items left after a budget boundary stay in the checkpoint and expose a charged Continue action.
    for item_id in session["item_order"]:
        item = session["items"][item_id]
        if item.get("status") not in SETTLED and not pending_by_item.get(item_id) \
                and not any(q.get("item_id") == item_id for q in new_pending):
            qid = f"{item_id}:continue"
            version = str(item.get("input_revision", 0))
            new_pending.append({"field": f"{item_id}::continue", "question_id": qid,
                               "version": version, "scope": "item", "item_id": item_id,
                               "ask": f"{_item_label(item, session)}의 검색·계산을 이어서 진행할까요?",
                               "choices": ["계속 진행"], "ref": f"{item_id}::{qid}@{version}@{working.get('pending_revision', 0) + 1}"})
    session["active_item_id"] = session["item_order"][0] if session["item_order"] else None
    session = aggregate.aggregate(session)
    if session.get("aggregate_result", {}).get("status") == "NEEDS_COMMON":
        for q in session.get("pending_questions", {}).values():
            new_pending.append({**q, "field": q["field"], "scope": "common",
                                "ref": f"{q['question_id']}@{q['version']}@{working.get('pending_revision', 0) + 1}"})
    if session.get("statement"):
        session["statement_key"] = tools._statement_key(session)
    working["session"] = session
    working["pending_revision"] = working.get("pending_revision", 0) + 1
    # Deduplicate same-item questions and keep their refs stable until answered.
    working["pending"] = list({q["field"]: q for q in new_pending}.values())
    aggregate_status = session.get("aggregate_result", {}).get("status")
    if not working["pending"] and aggregate_status in ("NO_RESULT", "RATE_VERSION_CONFLICT"):
        # 더 물을 것이 없고 산정도 못했으면, 상태별 차단 사유(message)가 대신 나타나야 한다.
        # 고정 진행 문구를 answer로 내보내면 화면이 그 문구를 항상 우선해 사유를 가린다.
        answer_text = ""
    else:
        # 실제로 남은 것만 말한다: 답할 카드, 이어서 할 작업, 아니면 계산 완료.
        has_continue = any(q["field"].endswith("::continue") for q in working["pending"])
        has_question = any(not q["field"].endswith("::continue") for q in working["pending"])
        if has_question and has_continue:
            answer_text = "아래 질문에 답해 주시고, 남은 작업은 '계속 진행'을 눌러 주세요."
        elif has_question:
            answer_text = "계산하려면 아래 내용을 확인해 주세요."
        elif has_continue:
            answer_text = "남은 작업은 '계속 진행'을 누르면 이어서 계산해요."
        else:
            answer_text = "계산을 마쳤어요. 금액과 빠진 항목을 확인해 주세요."
        if stale_fields:
            answer_text = "오래되었거나 다른 작업의 질문 답은 반영하지 않았어요. " + answer_text
    working["turn"] = {"answer": answer_text,
                       "answer_source": "template", "tools": processed, "trace": trace_rows,
                       "llm_info": budget.record(), "last_status": "needs_input" if working["pending"] else
                       session.get("aggregate_result", {}).get("status")}
    if request.get("free_card_answer"):
        working["free_card_answers"] = working.get("free_card_answers", 0) + 1
    working.pop("request", None)
    return working


def _scope_decisions(analysis: dict, answers: dict) -> list[dict]:
    decisions = []
    for span in analysis["scope_spans"]:
        classification = span["classification"]
        work_ids = span.get("work_ids") or []
        if (work_ids and classification == "requested") or classification == "unconfirmed":
            choice = answers.get(f"scope::{span['span_id']}")
            action = {"계산에 포함": "include_work", "작업에서 제외": "exclude_work",
                      "조건으로 반영": "keep_condition", "바탕면으로 반영": "keep_background"}.get(
                          choice, "exclude_work")
            decision = {"span_id": span["span_id"], "action": action}
            if action == "include_work" and classification == "unconfirmed":
                task = next((row for row in analysis["work_items"] if row["segment_id"] == span["span_id"]), None)
                decision["work"] = (task or {}).get("work") or span["text"]
            decisions.append(decision)
        else:
            action = {"requested": "include_work", "background": "keep_background",
                      "condition": "keep_condition", "excluded": "keep_excluded",
                      "unconfirmed": "exclude_work"}[classification]
            decisions.append({"span_id": span["span_id"], "action": action})
    return decisions


def _item_label(item: dict, session: dict | None = None) -> str:
    """카드에 보일 작업 이름. 공종을 이미 골랐으면 그 품셈 이름을 쓴다.
    아직 못 골랐고 작업 문장이 요청 문장 전체이면 문장을 되풀이하지 않는다."""
    spec = load_specs().get(item.get("selected_spec_id") or "") if item.get("selected_spec_id") else None
    if spec:
        return f"{spec['division']} {spec['section_no']} {spec['title']}"
    text = (item.get("request_text") or "").strip()
    if not text or text == ((session or {}).get("original_request") or "").strip():
        return "요청하신 작업"
    return text


def _scope_ask(span: dict, whole: bool) -> str:
    """범위 카드 질문. 분류한 작업은 작업 이름으로 묻고, 분류하지 못한 구절은 작업 이름처럼 부르지 않는다.
    분류하지 못한 구절이 요청 문장 전체이면 문장을 되풀이하지 않는다."""
    if span["classification"] == "requested":
        return f"‘{span['text']}’ 작업을 이번 견적에 포함할까요?"
    if whole:
        return "보내 주신 요청을 이번 견적으로 계산할까요?"
    return f"요청 중 ‘{span['text']}’ 부분을 이번 견적에 포함할까요?"


def _scope_questions(analysis: dict, revision: int) -> list[dict]:
    questions = []
    source = analysis.get("source_text") or ""
    for span in analysis["scope_spans"]:
        if not ((span.get("work_ids") and span["classification"] == "requested")
                or span["classification"] == "unconfirmed"):
            continue
        qid = f"scope::{span['span_id']}"
        version = question_version(analysis["analysis_hash"], span["span_id"])
        # 분류하지 못한 구절이 문장 전체면 조건·바탕면 선택지는 뜻이 없다.
        whole = span["classification"] == "unconfirmed" and span.get("start") == 0 \
            and span.get("end") == len(source.strip())
        questions.append({"field": qid, "question_id": qid, "version": version, "scope": "intent",
                          "item_id": None, "stage": "scope", "kind": "choice", "required": True,
                          "ask": _scope_ask(span, whole),
                          "choices": (["계산에 포함", "작업에서 제외"] if span["classification"] == "requested" or whole
                                      else ["계산에 포함", "작업에서 제외", "조건으로 반영", "바탕면으로 반영"]),
                          "ref": _ref({"question_id": qid, "version": version}, revision)})
    return questions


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
