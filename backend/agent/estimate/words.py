"""문장 읽기: 조회 질문인지, 지금 견적 이야기인지, 범위 확인이 필요한지, 문장 속 물량·변경 값."""

from __future__ import annotations

import re
import unicodedata
from functools import cache
from backend.agent.estimate import tools
from backend.agent.rules.specs import load_specs
from backend.agent.nodes.fill import _common_fields
from backend.agent.nodes.fill import extract_inputs
from backend.agent.nodes.retrieve import get_search
from backend.agent.estimate.turn_base import DialogueState
from backend.agent.estimate.turn_base import SCOPE_CURRENT
from backend.agent.estimate.turn_base import SCOPE_NEW
from backend.agent.estimate.turn_base import _FALSE
from backend.agent.estimate.turn_base import _TRUE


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
