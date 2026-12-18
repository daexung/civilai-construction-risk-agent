"""도구 실행(LLM·규칙 공통)과 규칙 정책: 카드 답 반영, 도구 호출·기록, LLM 없이 고를 도구 순서."""

from __future__ import annotations

import re
from decimal import Decimal
from backend.agent.estimate import tools
from backend.agent.nodes.fill import _common_fields
from backend.shared import answer_trace
from backend.agent.estimate.turn_base import Budget
from backend.agent.estimate.turn_base import DialogueState
from backend.agent.estimate.turn_base import MAX_TOOL_CALLS
from backend.agent.estimate.turn_base import SCOPE_CURRENT
from backend.agent.estimate.turn_base import SCOPE_NEW
from backend.agent.estimate.turn_base import _label
from backend.agent.estimate.turn_base import _route
from backend.agent.estimate.words import _BASIS_WORDS
from backend.agent.estimate.words import _about_current
from backend.agent.estimate.words import _answers_pending
from backend.agent.estimate.words import _confirm_scope
from backend.agent.estimate.words import _confirmed
from backend.agent.estimate.words import _cost_target
from backend.agent.estimate.words import _is_lookup
from backend.agent.estimate.words import _request_quantity
from backend.agent.estimate.words import _rule_changes
from backend.agent.estimate.words import _rule_quantity
from backend.agent.estimate.words import _values_arg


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
