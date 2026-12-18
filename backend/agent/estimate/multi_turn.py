"""여러 작업 견적: 범위 카드 질문·결정, 작업별로 같은 한 턴 흐름을 돌려 합치기."""

from __future__ import annotations

import copy
import re
from backend.agent.estimate import aggregate
from backend.agent.estimate import tools
from backend.agent.estimate.state import SETTLED
from backend.agent.estimate.state import PlanError
from backend.agent.estimate.state import question_version
from backend.agent.rules.specs import load_specs
from backend.agent.nodes.fill import extract_inputs
from backend.agent.estimate.turn_base import Budget
from backend.agent.estimate.turn_base import DialogueState
from backend.agent.estimate.turn_base import MAX_TOOL_CALLS
from backend.agent.estimate.turn_base import _ref
from backend.agent.estimate.turn_base import _route
from backend.agent.estimate.turn_base import new_dialogue
from backend.agent.estimate.words import _CHANGE_WORDS
from backend.agent.estimate.words import _answers_pending
from backend.agent.estimate.words import _generic
from backend.agent.estimate.words import _rule_quantity
from backend.agent.estimate.words import _words
from backend.agent.estimate import dialogue


def _run_multi_turn(working: DialogueState, request: dict, generate, clock, budget: Budget) -> DialogueState:
    """Resume item views under one persisted session and one request budget."""
    message = (request.get("message") or "").strip()
    if message and re.search(r"새\s*견적|새로\s*(?:견적|계산)", message):
        fresh = new_dialogue()
        return dialogue.run_turn(fresh, {"message": message, "basis_date": request.get("basis_date"),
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
            qa_result = dialogue.run_turn(qa, {"message": message, "_multi_item_id": "qa",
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
        result = dialogue.run_turn(substate, local_request, generate=generate, clock=clock)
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
