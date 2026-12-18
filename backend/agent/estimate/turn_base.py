"""대화 한 턴의 공통 바탕: 상태 모양, 턴 예산, LLM 호출, 입구 판단 보관, 대기 질문 갱신."""

from __future__ import annotations

import contextvars
import json
import re
import time
from pathlib import Path
from typing import Callable
from typing import TypedDict
from backend.agent.estimate import tools
from backend.agent.nodes.fill import _common_fields
from backend.agent.nodes.route import _rule_route
from backend.agent.tools.llm import client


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
SCOPE_CURRENT, SCOPE_NEW = "지금 견적으로 계산", "새 견적 시작"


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


def new_dialogue() -> DialogueState:
    return {"session": None, "pending": [], "pending_revision": 0, "free_card_answers": 0,
            "goal": None, "route": None, "turn": {}, "scope_analysis": None,
            "scope_source": None, "scope_stage": None, "scope_receipt": None,
            "scope_owner_choices": {}, "unified_estimate": False,
            "target_choices": {}, "target_message": None, "aggregate_parent": False, "notices": [],
            "quick_last": None}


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


# ---- 한 턴 ----

# ---- 입구 판단 ----
# 한 턴에 AI 판단은 한 번만 한다. 입구(v3)가 정한 그 턴의 갈래(qa·estimate)와 답을 여기 두고, 낱말 규칙 대신 쓴다.
_ENTRY_LABEL: contextvars.ContextVar[tuple[str, str, dict | None] | None] = contextvars.ContextVar("entry_label", default=None)


def _route(message: str, previous_route: str | None = None) -> str:
    """이 턴 메시지에 대한 입구 판단이 있으면 그것을, 없으면 낱말 규칙 결과를 돌려준다."""
    cached = _ENTRY_LABEL.get()
    if cached and cached[0] == message:
        return cached[1]
    return _rule_route(message, previous_route)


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
