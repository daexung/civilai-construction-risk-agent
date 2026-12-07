"""2026년 건설기계 경비산출표(회전된 쪽)를 열 단위로 읽어 기계별 손료·연료·운전원을 만든다.

각 기계는 한 열이며 행(필드)은 y 위치로 구분한다: 조장 53, 조수 99, 조종원 144, 잡재료(%) 187, 주연료 232,
시간당 손료 278, 건설기계가격 340, 규격 558, 분류번호 603. 값은 같은 열(x)에서 읽는다.
"""
from __future__ import annotations

import re
from pathlib import Path

import pymupdf

ROOT = Path(__file__).resolve().parents[1]
PDF = ROOT / "data/raw/equipment_rates/2026_machine_cost_table.pdf"
BANDS = {"foreman": 53, "assistant": 99, "operator": 144, "misc": 187, "fuel": 232,
         "depr": 278, "price": 340, "spec": 558, "code": 603}
CODE = re.compile(r"^\d{4}-\d{4}$")


def _field(y0: float) -> str | None:
    return next((name for name, y in BANDS.items() if abs(y0 - y) <= 6), None)


def parse_pages(pages: range) -> dict[str, dict]:
    machines: dict[str, dict] = {}
    with pymupdf.open(PDF) as doc:
        for number in pages:
            page = doc[number - 1]
            words = page.get_text("words")
            for code_word in (w for w in words if CODE.match(w[4]) and _field(w[1]) == "code"):
                cells: dict[str, list[str]] = {}
                for w in words:
                    field = _field(w[1])
                    if field and abs(w[0] - code_word[0]) < 4:
                        cells.setdefault(field, []).append(w[4])
                one = lambda key: cells[key][0] if len(cells.get(key, [])) == 1 else None
                machines[code_word[4]] = {"pdf_page": number, "spec": one("spec"),
                                          "price": one("price"), "depr": one("depr"), "fuel": one("fuel"),
                                          "misc": one("misc"), "operator": one("operator"),
                                          "assistant": one("assistant"), "foreman": one("foreman")}
    return machines


if __name__ == "__main__":
    found = parse_pages(range(4, 12))
    bad = {c: m for c, m in found.items() if None in (m["spec"], m["price"], m["depr"], m["operator"])}
    print(len(found), "machines;", len(bad), "incomplete")
    for code in ("0201-0070", "0201-0080", "0301-0057", "0302-0057", "0302-0095"):
        print(code, found.get(code))
    import collections
    print(collections.Counter(c[:4] for c in found))


# 견적에 연결한 기종만 JSON에 싣는다(필드 대조가 끝난 열). 접두 4자리 → (기종명, 절 번호)
REGISTERED = {
    "0101": "불도저(무한궤도)", "0102": "불도저(타이어)",
    "0201": "굴착기(무한궤도)", "0301": "로더(무한궤도)", "0302": "로더(타이어)",
    "0406": "스크레이퍼(자주식)",
}


def merge_into_rates() -> int:
    import json
    from decimal import Decimal, ROUND_DOWN
    path = ROOT / "data/rates/equipment_rates.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    count = 0
    for code, m in parse_pages(range(4, 12)).items():
        name = REGISTERED.get(code[:4])
        if not name:
            continue
        assert None not in (m["spec"], m["price"], m["depr"], m["fuel"], m["misc"], m["operator"]), (code, m)
        dash = lambda v: None if v == "-" else int(v)
        data["machines"][code] = {
            "name": name, "section_no": code[:4], "spec": m["spec"],
            "price_thousand_won": int(m["price"].replace(",", "")),
            "hourly_depreciation": int(m["depr"].replace(",", "")), "fuel_type": "경유",
            "fuel_l_per_hr": m["fuel"], "misc_pct_of_fuel": int(m["misc"]),
            "operator_per_day": int(m["operator"]), "assistant_per_day": dash(m["assistant"]),
            "foreman_per_day": dash(m["foreman"]), "pdf_page": m["pdf_page"]}
        count += 1
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return count


FAMILIES = ROOT / "data/rates/equipment_families.json"
SPEC_BAND = (430, 600)


def _spec_text(words: list, x: float) -> str:
    """규격 칸 낱말을 이어 붙인다. 줄이 넘어가 앞뒤가 바뀐 꼴('8ton 5~', '96㎾) 60㎥/hr(')은 바로잡고,
    닫히지 않은 괄호 꼬리('10ton(버킷용량')는 뗀다."""
    parts = [w[4] for w in sorted((w for w in words if SPEC_BAND[0] < w[1] < SPEC_BAND[1]
                                     and abs(w[0] - x) < 6), key=lambda w: w[1])]
    if len(parts) == 2 and parts[0].startswith("(") and parts[0].endswith(")"):
        parts = parts[1:]  # '(일반용) 3.6m': 기종 구분이 규격 칸으로 넘어온 것
    if len(parts) == 2 and (parts[1][-1] in "(~×," or parts[0].endswith(")")):
        parts = [parts[1], parts[0]]
    text = "".join(parts) if len(parts) == 2 and parts[0][-1] in "(~×" else " ".join(parts)
    text = text.rstrip(",")
    if text.count("(") > text.count(")"):
        text = text[:text.rfind("(")]
    return text.strip()


def parse_all(pages: range = range(4, 30)) -> dict[str, dict]:
    machines: dict[str, dict] = {}
    with pymupdf.open(PDF) as doc:
        for number in pages:
            words = doc[number - 1].get_text("words")
            for code_word in (w for w in words if CODE.match(w[4]) and _field(w[1]) == "code"):
                cells: dict[str, list[str]] = {}
                for w in words:
                    field = _field(w[1])
                    if field and field not in ("spec", "code") and abs(w[0] - code_word[0]) < 5:
                        cells.setdefault(field, []).append(w[4])
                one = lambda key: cells[key][0] if len(cells.get(key, [])) == 1 else None
                # 주연료 칸 아래의 '〃'는 윗줄과 같은 연료(예: 휘발유)라는 표시다.
                ditto = any(w[4] == "〃" and 245 < w[1] < 280 and abs(w[0] - code_word[0]) < 5 for w in words)
                machines[code_word[4]] = {"pdf_page": number, "spec": _spec_text(words, code_word[0]),
                                          "fuel_ditto": ditto,
                                          "price": one("price"), "depr": one("depr"), "fuel": one("fuel"),
                                          "misc": one("misc"), "operator": one("operator"),
                                          "assistant": one("assistant"), "foreman": one("foreman")}
    return machines


def _fuel(text: str) -> tuple[str | None, str | None]:
    """주연료 칸: 숫자만 있으면 경유(일러두기), '휘발유1.3'은 휘발유, '-'는 연료 없음(전기·부착기구)."""
    if text in (None, "-"):
        return None, None
    match = re.fullmatch(r"(휘발유|중유)?(\d+(?:\.\d+)?)", text)
    if not match:
        return None, None
    return match.group(1) or "경유", match.group(2)


def merge_families() -> int:
    """equipment_families.json에 올린 기종의 모든 규격을 경비산출표에서 읽어 equipment_rates.json에 싣는다.
    이미 실린 기계(필드 대조를 마친 열)는 바꾸지 않는다."""
    import json
    path = ROOT / "data/rates/equipment_rates.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    families = json.loads(FAMILIES.read_text(encoding="utf-8"))["families"]
    count = 0
    previous_fuel = {}
    for code, m in parse_all().items():
        fuel_type, fuel = _fuel(m["fuel"])
        if m["fuel_ditto"] and fuel:
            fuel_type = previous_fuel[code[:4]]
        previous_fuel[code[:4]] = fuel_type
        family = families.get(code[:4])
        if not family or code in data["machines"]:
            continue
        assert m["spec"] and m["price"] and m["depr"], (code, m)
        dash = lambda v: None if v in (None, "-") else int(v)
        data["machines"][code] = {
            "name": family["name"], "section_no": code[:4], "spec": m["spec"],
            "price_thousand_won": int(m["price"].replace(",", "")),
            "hourly_depreciation": int(m["depr"].replace(",", "")), "fuel_type": fuel_type,
            "fuel_l_per_hr": fuel, "misc_pct_of_fuel": dash(m["misc"]),
            "operator_per_day": dash(m["operator"]), "assistant_per_day": dash(m["assistant"]),
            "foreman_per_day": dash(m["foreman"]), "pdf_page": m["pdf_page"]}
        count += 1
    data["machines"] = dict(sorted(data["machines"].items()))
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return count
