"""답 문장 만들기: 도구 결과에서 사실 뽑기, 템플릿 답, LLM 문장과 숫자 대조."""

from __future__ import annotations

from backend.agent.estimate import reply_check
from backend.agent.estimate import tools
from backend.agent.tools.calc.format import approx
from backend.agent.tools.calc.format import rounded
from backend.agent.tools.source import citation
from backend.agent.estimate.turn_base import Budget
from backend.agent.estimate.turn_base import DialogueState
from backend.agent.estimate.turn_base import PRICE_LABELS
from backend.agent.estimate.turn_base import PROMPTS
from backend.agent.estimate.turn_base import REPLY_SCHEMA
from backend.agent.estimate.turn_base import TOTAL_LABELS
from backend.agent.estimate.turn_base import _call_llm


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
