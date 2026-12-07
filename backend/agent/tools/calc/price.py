"""일위대가표의 노무비와 명세에 적힌 노무비 요율 비용을 계산한다."""

from __future__ import annotations

import json
import re
from datetime import date, datetime
from decimal import Decimal, ROUND_DOWN
from functools import lru_cache
from pathlib import Path

from backend.agent.tools.calc import machines, technician
from backend.agent.tools.source.citation import resolve_cites


from backend.paths import ROOT


def _decimal(text: object) -> Decimal:
    """'0.5'뿐 아니라 총량 줄의 정확한 분수('1/3')도 읽는다."""
    try:
        return Decimal(str(text))
    except Exception:
        from fractions import Fraction
        value = Fraction(str(text))
        return Decimal(value.numerator) / Decimal(value.denominator)
RATES = ROOT / "data/rates/labor_rates.json"
AMOUNTS = ROOT / "backend/agent/rules/common/1-2-2_amount_units.json"
EQUIPMENT_RATES = ROOT / "data/rates/equipment_rates.json"
MATERIAL_ALLOWANCES = ROOT / "data/rates/material_allowance.json"


@lru_cache(maxsize=1)
def _versions() -> list[dict]:
    return json.loads(RATES.read_text(encoding="utf-8"))["versions"]


@lru_cache(maxsize=1)
def _amount_rules() -> dict:
    return json.loads(AMOUNTS.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def _equipment_rates() -> dict:
    return json.loads(EQUIPMENT_RATES.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def _material_allowances() -> dict:
    return json.loads(MATERIAL_ALLOWANCES.read_text(encoding="utf-8"))


def _ready_mix_allowance(structure: str | None) -> dict | None:
    return next((rule for rule in _material_allowances()["rules"]
                 if rule["material"] == "레디믹스트 콘크리트 타설(현장플랜트 포함)"
                 and rule["structure"] == structure), None)


def select_rate_version(basis_date: str | date | None = None) -> dict | None:
    """기준일을 포함하는 공표 적용 기간을 선택한다. 없는 기간은 보간하지 않는다."""
    day = date.today() if basis_date is None else date.fromisoformat(basis_date) if isinstance(basis_date, str) else basis_date
    return next((version for version in _versions()
                 if date.fromisoformat(version["effective_from"]) <= day
                 and (version["effective_to"] is None or day <= date.fromisoformat(version["effective_to"]))), None)


def select_equipment_version(basis_date: str | date | None = None) -> dict | None:
    """연도별 경비산출표의 적용 기간을 확인한다. 다른 연도로 보간하지 않는다."""
    day = date.today() if basis_date is None else date.fromisoformat(basis_date) if isinstance(basis_date, str) else basis_date
    version = _equipment_rates()
    return (version if date.fromisoformat(version["effective_from"]) <= day
            <= date.fromisoformat(version["effective_to"]) else None)


def _truncate(value: Decimal, quantum: str) -> Decimal:
    unit = Decimal(quantum)
    return (value / unit).to_integral_value(rounding=ROUND_DOWN) * unit


def _money(value: Decimal | None, places: int) -> str | None:
    return format(value, f".{places}f") if value is not None else None


def _exact(value: Decimal) -> str:
    return format(value.normalize(), "f")


def _line_quantity(line: dict, inputs: dict | None = None,
                   primary_quantity_input: str | None = None) -> Decimal:
    """Scale a rate by its explicitly declared quantity input, if it is a separate total."""
    quantity = _decimal(line["applied"])
    secondary_input = line.get("quantity_input")
    if secondary_input and secondary_input != primary_quantity_input:
        if inputs is None or secondary_input not in inputs:
            raise ValueError(f"additional rate quantity input missing: {secondary_input}")
        quantity *= _decimal(inputs[secondary_input])
    else:
        quantity *= _decimal(line.get("quantity_factor", "1"))
    return quantity


def _reference_amounts(unit_prices: dict, total: str | None, volume: str | None) -> dict | None:
    """Calculate whole-won quantity references from displayed unit amounts."""
    if volume is None:
        return None
    quantity = Decimal(str(volume))
    if quantity <= 0:
        return None

    def multiply(amount: str | None) -> str | None:
        if amount is None:
            return None
        return _money(_truncate(Decimal(amount) * quantity, "1"), 0)

    return {
        "volume": _exact(quantity),
        "subtotals": {category: multiply(amount) for category, amount in unit_prices.items()},
        "total": multiply(total),
    }


def _rule_citation(item: str, value: str) -> dict:
    rule = _amount_rules()
    return {
        "code": "2026 건설공사 표준품셈", "division": "공통부문",
        "section_no": "1-2-2", "section_title": "수량의 단위표준", "section": "1-2-2 수량의 단위표준",
        "subsection": "2. 금액의 단위표준", "item": item, "row": item,
        "column": None, "value": value, "pdf_page": 62, "printed_page": 6,
        "quote": None, "internal_id": "PDF62-1-2-2",
        "label": f"{rule['source']}\n{item}: {value}원 미만버림",
    }


def _wage_citation(version: dict, code: str, entry: dict) -> dict:
    page = entry.get("pdf_page")
    label = (f"{version['publisher']} 「{version['title']}」(시중노임단가), "
             f"{version['effective_from']} 적용\n{code} {entry['name']}: {int(entry['daily']):,}원/일")
    if page:
        label += f" (PDF {page}쪽)"
    else:
        label += f" ({version['source_tag']} 보존 CSV)"
    return {"code": version["title"], "division": None, "section_no": code,
            "section_title": entry["name"], "section": entry["name"], "subsection": None,
            "item": "노임단가", "row": entry["name"], "column": code,
            "value": entry["daily"], "pdf_page": page, "printed_page": None,
            "quote": None, "internal_id": f"{version['id']}:{code}", "label": label}


def _version_info(version: dict | None) -> dict | None:
    if version is None:
        return None
    return {key: version[key] for key in ("id", "title", "publisher", "effective_from", "effective_to",
                                          "source_file", "unit")}


def _equipment_version_info(version: dict | None) -> dict | None:
    if version is None:
        return None
    return {"version": version["version"], "title": f"{version['version']}년도 건설기계 경비산출표",
            **{key: version[key] for key in ("publisher", "published", "effective_from",
                                               "effective_to", "source_file", "effective_period_basis")}}


def _machine_citation(code: str, entry: dict, item: str, value: str) -> dict:
    return {"code": "2026년도 건설기계 경비산출표", "division": "건설기계",
            "section_no": entry.get("section_no", "4504"), "section_title": entry["name"],
            "section": f"{entry.get('section_no', '4504')} {entry['name']}",
            "subsection": entry["spec"], "item": item, "row": code, "column": item,
            "value": value, "pdf_page": entry["pdf_page"], "printed_page": entry["pdf_page"],
            "quote": None, "internal_id": code,
            "label": f"대한건설협회 「2026년도 건설기계 경비산출표」 {code} {entry['spec']} (PDF {entry['pdf_page']}쪽)\n{item}: {value}"}


def _standard_citation(section_no: str, title: str, page: int, quote: str) -> dict:
    return {"code": "2026 건설공사 표준품셈", "division": "공통부문",
            "section_no": section_no, "section_title": title, "section": f"{section_no} {title}",
            "subsection": None, "item": "본문", "row": None, "column": None,
            "value": None, "pdf_page": page, "printed_page": page - 56,
            "quote": quote, "internal_id": f"PDF{page}-{section_no}",
            "label": f"2026 건설공사 표준품셈 공통부문 {section_no} {title} (인쇄 {page - 56}쪽)"}


def _operator_hours_citation() -> dict:
    return {"code": "2026년 하반기 적용 건설업 임금실태조사", "division": None,
            "section_no": None, "section_title": "이용상의 주의사항", "section": "이용상의 주의사항",
            "subsection": "7. 이용상의 주의사항", "item": "1일 8시간 기준",
            "row": None, "column": None, "value": "8시간", "pdf_page": 4,
            "printed_page": 3, "quote": "다. 본조사임금은1일8시간기준(단, 잠수부는6시간기준)금액임.",
            "internal_id": "2026H2:PDF4:8시간",
            "label": "대한건설협회 「2026년 하반기 적용 건설업 임금실태조사」 7. 이용상의 주의사항 (PDF 4쪽)\n건설기계운전사 일당의 시간당 환산: 1일 8시간"}


def _machine_rows(spec: dict, line: dict, version: dict | None,
                  equipment_version: dict | None, inputs: dict) -> list[dict]:
    setting = spec["quantity_model"]["params"]["equipment"]
    label = setting.get("label", "펌프차")
    field = next(field for field in spec["inputs"] if field["name"] == setting["machine_code_input"])
    size = inputs.get(setting["machine_code_input"])
    codes = field["machine_codes"]
    if setting.get("machine_type_input"):  # 기종(예: 무한궤도식/타이어식)별로 규격→기계 코드가 다르다
        codes = codes.get(inputs.get(setting["machine_type_input"]), {})
    code = codes.get(size)
    if not code:
        return []
    base = {"kind": "equipment_component", "machine_code": code,
            "machine_spec": size, "unit": line["unit"],
            "quantity": _exact(_line_quantity(line, inputs,
                                                 spec["quantity_model"]["params"].get("quantity_input"))),
            "rate_code": None,
            "amount_exact": None, "amount": None, "reason": None}
    if equipment_version is None:
        reason = "기준일에 적용 가능한 건설기계 경비산출표 없음"
        return [{**base, "category": category, "name": name, "unit_price": None,
                 "reason": reason, "citations": list(line.get("citations", []))}
                for category, name in (("경비", f"{label} 기계손료"),
                                       ("노무비", f"{label} 운전원"),
                                       ("재료비", f"{label} 연료·잡재료비"))]
    machine = equipment_version["machines"][code]
    base["machine_spec"] = machine["spec"]
    quantity = _line_quantity(line, inputs,
                              spec["quantity_model"]["params"].get("quantity_input"))
    amount_rule = _rule_citation("일위대가표의 금액란", "0.1")
    standard = _standard_citation("8-1-6", "기계경비 적산요령", 223,
        "3. 운전경비 : 기계를 사용하는데 필요한 다음 각호 경비의 합계액으로 한다.")
    hourly = Decimal(machine["hourly_depreciation"])
    exact = quantity * hourly
    depreciation = {**base, "category": "경비", "name": f"{label} 기계손료",
                    "unit_price": _exact(hourly), "amount_exact": _exact(exact),
                    "amount": _money(_truncate(exact, "0.1"), 1),
                    "citations": list(line.get("citations", [])) + [
                        _machine_citation(code, machine, "시간당 손료", str(machine["hourly_depreciation"])),
                        _standard_citation("8-1-5", "기계경비 용어와 정의", 223,
                            "손료계수의 합계를 곱한 값을 말한다. (원미만의 값은 절사한다.)"),
                        amount_rule]}
    wage = version["rates"].get(setting["operator_rate_code"]) if version else None
    operator = {**base, "category": "노무비", "name": f"{label} 운전원",
                "rate_code": setting["operator_rate_code"], "unit_price": None,
                "reason": None, "citations": list(line.get("citations", [])) + [
                    _machine_citation(code, machine, "조종원", str(machine["operator_per_day"])),
                    standard,
                    _operator_hours_citation()]}
    if wage and wage["daily"] is not None and wage["name"] == "건설기계운전사":
        hourly_wage = Decimal(machine["operator_per_day"]) * Decimal(wage["daily"]) / Decimal(8)
        exact = quantity * hourly_wage
        operator.update(unit_price=_exact(hourly_wage), amount_exact=_exact(exact),
                        amount=_money(_truncate(exact, "0.1"), 1),
                        citations=operator["citations"] + [
                            _wage_citation(version, setting["operator_rate_code"], wage), amount_rule])
    else:
        operator["reason"] = "적용 가능한 건설기계운전사 공표 노임단가 없음"
    fuel_amount = quantity * Decimal(machine["fuel_l_per_hr"])
    fuel = {**base, "category": "재료비", "name": f"{label} 연료·잡재료비",
            "unit_price": None, "fuel_l_per_hr": machine["fuel_l_per_hr"],
            "fuel_l_per_unit": _exact(fuel_amount),
            "misc_pct_of_fuel": machine["misc_pct_of_fuel"],
            "reason": "유류 가격 미입력 — 품셈 8-1-7: 해당 지역 가격",
            "citations": list(line.get("citations", [])) + [
                _machine_citation(code, machine, "주연료", machine["fuel_l_per_hr"] + "ℓ/hr"),
                _standard_citation("8-1-7", "손료보정 등", 224,
                    "5. 유류가격은 해당지역의 가격으로 한다.")]}
    price_name = setting.get("fuel_price_input")
    price = inputs.get(price_name) if price_name else None
    if price not in (None, "", "모름"):
        # 품셈 8-4 운전경비: 주연료비 + 잡재료비(주연료비 × 잡재료율). 연료 단가는 사용자가 준 현장 단가다.
        fuel_price = Decimal(str(price))
        if fuel_price <= 0:
            raise ValueError(f"{price_name}는 양의 숫자여야 합니다")
        hourly_fuel = Decimal(machine["fuel_l_per_hr"]) * fuel_price * (
            Decimal(1) + Decimal(machine["misc_pct_of_fuel"]) / Decimal(100))
        exact = quantity * hourly_fuel
        input_time = datetime.now().astimezone().isoformat(timespec="seconds")
        fuel.update(unit_price=_exact(hourly_fuel), amount_exact=_exact(exact),
                    amount=_money(_truncate(exact, "0.1"), 1), reason=None,
                    citations=fuel["citations"] + [{
                        "code": "사용자 입력", "division": None, "section_no": None,
                        "section_title": "유류 단가", "section": "사용자 입력", "subsection": None,
                        "item": "사용자 입력 단가", "row": None, "column": None,
                        "value": f"{_money(fuel_price, 0)}원/ℓ", "pdf_page": None, "printed_page": None,
                        "quote": f"사용자 입력 단가 {price}원/ℓ, 입력 시각 {input_time}",
                        "internal_id": f"USER:{price_name}:{input_time}",
                        "label": f"사용자 입력 유류 단가 {_money(fuel_price, 0)}원/ℓ · 입력 시각 {input_time}"}, amount_rule])
    return [depreciation, operator, fuel]


def _operator_rule_citation(trade: str) -> dict:
    rule = machines.operator_rule()
    return {"code": "2026 건설공사 표준품셈", "division": "공통부문", "section_no": rule["section_no"],
            "section_title": "운반 및 수송", "section": f"{rule['section_no']} 운반 및 수송",
            "subsection": "5. 운전사의 구분", "item": trade, "row": None, "column": None, "value": trade,
            "pdf_page": rule["pdf_page"], "printed_page": rule["pdf_page"] - 56, "quote": rule["quote"],
            "internal_id": f"PDF{rule['pdf_page']}-{rule['section_no']}-운전사구분",
            "label": f"2026 건설공사 표준품셈 공통부문 {rule['section_no']} 5. 운전사의 구분 "
                     f"(인쇄 {rule['pdf_page'] - 56}쪽)\n{trade}"}


def _catalog_machine_rows(line: dict, quantity: Decimal, rate_version: dict | None, names_to_codes: dict,
                          equipment_version: dict | None, inputs: dict, *,
                          operator_in_crew: bool) -> tuple[list[dict], str | None]:
    """명세에 기계 설정이 없는 장비 줄(시간 단위)을 경비산출표의 기계로 값 매긴다.

    기계손료 = 시간 × 시간당 손료, 운전원 = 시간 × 조종원(인/일) × 운전사 노임 ÷ 8시간,
    연료·잡재료 = 시간 × 주연료(ℓ/hr) × 연료 단가 × (1 + 잡재료율). 같은 표의 직종에 운전사가 있으면
    운전원은 이미 노무비에 있으므로 다시 넣지 않는다."""
    amount_rule = _rule_citation("일위대가표의 금액란", "0.1")
    parts = machines.components(line["name"])
    if not any(part["candidates"] for part in parts):
        return [], f"경비산출표에서 찾지 못한 장비: {line['name']}"
    if equipment_version is None:
        return [], "기준일에 적용 가능한 건설기계 경비산출표 없음"
    rows, missing = [], []
    day_hours = machines.hours_per_unit(line)
    unit = line["unit"]
    day_citations = []
    if day_hours != 1:
        # 대·일 수량은 1일 8시간으로 운전시간을 낸다(품셈 8-1-6 2. 기계손료의 1일 8시간, 임금 1일 8시간 기준).
        quantity = quantity * day_hours
        unit = "hr/" + unit.split("/", 1)[1] if "/" in unit else "hr"
        day_citations = [_standard_citation("8-1-6", "기계경비 적산요령", 223,
            "2. 기계손료 : … 관리비에 대하여는 1일 8시간을 초과할 경우라도 8시간으로 계산하여야 한다."),
            _operator_hours_citation()]
    for part in parts:
        if not part["candidates"]:
            missing.append(f"경비산출표에서 찾지 못한 장비: {part['label']}")
            continue
        code = machines.chosen(line["name"], part, inputs)
        if code is None:
            missing.append(f"장비 규격 미선택: {part['label']}")
            continue
        machine = equipment_version["machines"][code]
        label = machines.machine_label(code)
        base = {"kind": "equipment_component", "machine_code": code, "machine_spec": machine["spec"],
                "unit": unit, "quantity": _exact(quantity), "rate_code": None,
                "amount_exact": None, "amount": None, "reason": None}
        if day_hours != 1:
            base["hours_formula"] = f"{_exact(quantity / day_hours)}{line['unit'].split('/', 1)[0]} × {day_hours}hr"
        hourly = Decimal(machine["hourly_depreciation"])
        exact = quantity * hourly
        rows.append({**base, "category": "경비", "name": f"{label} 기계손료", "unit_price": _exact(hourly),
                     "amount_exact": _exact(exact), "amount": _money(_truncate(exact, "0.1"), 1),
                     "citations": list(line.get("citations", [])) + day_citations + [
                         _machine_citation(code, machine, "시간당 손료", str(machine["hourly_depreciation"])),
                         _standard_citation("8-1-5", "기계경비 용어와 정의", 223,
                             "손료계수의 합계를 곱한 값을 말한다. (원미만의 값은 절사한다.)"),
                         amount_rule]})
        if machine.get("operator_per_day") and not operator_in_crew:
            trade = machines.operator_trade(code)
            wage_code = names_to_codes.get(trade) if trade else None
            wage = rate_version["rates"].get(wage_code) if rate_version and wage_code else None
            operator = {**base, "category": "노무비", "name": f"{label} 운전원", "rate_code": wage_code,
                        "unit_price": None, "citations": list(line.get("citations", [])) + [
                            _machine_citation(code, machine, "조종원", str(machine["operator_per_day"])),
                            _standard_citation("8-1-6", "기계경비 적산요령", 223,
                                "3. 운전경비 : 기계를 사용하는데 필요한 다음 각호 경비의 합계액으로 한다."),
                            _operator_hours_citation()]}
            if trade is None:
                operator["reason"] = "품셈 8-1-3 운전사 구분에 없는 기종이라 운전원 노임 미산정"
            elif not wage or wage.get("daily") is None or wage["name"] != trade:
                operator["reason"] = f"적용 가능한 {trade} 공표 노임단가 없음"
            else:
                hourly_wage = Decimal(machine["operator_per_day"]) * Decimal(wage["daily"]) / Decimal(8)
                exact = quantity * hourly_wage
                operator.update(unit_price=_exact(hourly_wage), amount_exact=_exact(exact),
                                amount=_money(_truncate(exact, "0.1"), 1),
                                citations=operator["citations"] + [
                                    _operator_rule_citation(trade),
                                    _wage_citation(rate_version, wage_code, wage), amount_rule])
            rows.append(operator)
        if machine.get("fuel_l_per_hr"):
            fuel_type = machine.get("fuel_type") or "경유"
            price_name = machines.FUEL_FIELDS[fuel_type]
            liters = quantity * Decimal(machine["fuel_l_per_hr"])
            fuel = {**base, "category": "재료비", "name": f"{label} 연료·잡재료비", "unit_price": None,
                    "fuel_type": fuel_type, "fuel_l_per_hr": machine["fuel_l_per_hr"],
                    "fuel_l_per_unit": _exact(liters), "misc_pct_of_fuel": machine["misc_pct_of_fuel"],
                    "reason": f"{fuel_type} 단가 미입력 — 품셈 8-1-7: 해당 지역 가격",
                    "citations": list(line.get("citations", [])) + [
                        _machine_citation(code, machine, "주연료", f"{fuel_type} {machine['fuel_l_per_hr']}ℓ/hr"),
                        _standard_citation("8-1-7", "손료보정 등", 224, "5. 유류가격은 해당지역의 가격으로 한다.")]}
            price = inputs.get(price_name)
            if price not in (None, "", machines.UNKNOWN):
                fuel_price = Decimal(str(price))
                if fuel_price <= 0:
                    raise ValueError(f"{price_name}는 양의 숫자여야 합니다")
                hourly_fuel = Decimal(machine["fuel_l_per_hr"]) * fuel_price * (
                    Decimal(1) + Decimal(machine["misc_pct_of_fuel"] or 0) / Decimal(100))
                exact = quantity * hourly_fuel
                fuel.update(unit_price=_exact(hourly_fuel), amount_exact=_exact(exact),
                            amount=_money(_truncate(exact, "0.1"), 1), reason=None,
                            citations=fuel["citations"] + [{
                                "code": "사용자 입력", "division": None, "section_no": None,
                                "section_title": "유류 단가", "section": "사용자 입력", "subsection": None,
                                "item": "사용자 입력 단가", "row": None, "column": None,
                                "value": f"{_money(fuel_price, 0)}원/ℓ", "pdf_page": None, "printed_page": None,
                                "quote": f"사용자 입력 {fuel_type} 단가 {price}원/ℓ",
                                "internal_id": f"USER:{price_name}",
                                "label": f"사용자 입력 {fuel_type} 단가 {_money(fuel_price, 0)}원/ℓ"},
                                amount_rule])
            rows.append(fuel)
    return rows, "; ".join(missing) or None


_SOURCE_ROW_LABEL = re.compile(r"^원문행\s*\d+\s*/\s*")
_PERSON_UNIT = re.compile(r"\(인\)$")


def _trade_name(name: str, wage_names: set[str] | dict) -> str:
    """원문 표에서 옮긴 직종 칸의 표기(띄어쓰기·줄바꿈, 끝의 '(인)' 단위, '원문행 N /' 꼬리표,
    '작업/직종' 꼴)를 노임단가 표의 직종 이름과 맞춘다. 맞는 이름이 없으면 원래 이름을 돌려준다."""
    if name in wage_names:
        return name
    text = _PERSON_UNIT.sub("", re.sub(r"\s+", "", _SOURCE_ROW_LABEL.sub("", name)))
    if text in wage_names:
        return text
    last = text.rsplit("/", 1)[-1]
    return last if "/" in text and last in wage_names else name


def price_unit(spec: dict, unit_lines: list[dict], rate_version: dict | None,
               inputs: dict | None = None, basis_date: str | date | None = None) -> dict:
    """applied 품량으로만 금액을 산출하며, 없는 단가/기계경비는 null로 남긴다."""
    amount_rule = _rule_citation("일위대가표의 금액란", "0.1")
    total_rule = _rule_citation("일위대가표의 계금", "1")
    codes = spec["quantity_model"]["params"].get("crew", {}).get("rate_codes", {})
    names_to_codes = ({rate["name"]: code for code, rate in rate_version["rates"].items()}
                      if rate_version else {})
    rows = []
    unpriced = []
    priced_labor = []
    secondary_labor = []
    secondary_category_values = {"재료비": [], "노무비": [], "경비": []}
    equipment_lines = []
    equipment_version = select_equipment_version(basis_date)
    labor_missing = False
    inputs = inputs or {}
    primary_quantity_input = spec["quantity_model"]["params"].get("quantity_input")
    for line in unit_lines:
        if line["kind"] in ("lookup", "reference"):
            # 조회·참조 값은 금액이 아니다. 단가·합산에서 빼고 이유를 남긴다.
            if not any(other["kind"] == "equipment" for other in unit_lines):
                unpriced.append({"name": line["name"], "reason": "조회 값(금액 산정 대상 아님)", "category": None,
                                 "reference_only": True,
                                 "citations": list(line.get("citations", []))})
            continue  # 장비시간을 함께 내는 식의 중간값(Q·cm)은 빠진 비용이 아니므로 미산정에 올리지 않는다
        secondary_total = bool(line.get("quantity_input")
                               and line.get("quantity_input") != primary_quantity_input)
        line_quantity = _line_quantity(line, inputs, primary_quantity_input)
        if line_quantity == 0:
            continue
        trade = _trade_name(line["name"], names_to_codes) if line["kind"] == "labor" else line["name"]
        code = codes.get(line["name"]) or names_to_codes.get(trade)
        if code and rate_version and line["kind"] == "labor" \
                and (rate_version["rates"].get(code) or {}).get("name") != trade and trade in names_to_codes:
            code = names_to_codes[trade]  # 명세 번호가 다른 직종을 가리키면 이름이 맞는 번호를 쓴다
        category = {"labor": "노무비", "equipment": "경비", "material": "재료비"}[line["kind"]]
        row = {"kind": line["kind"], "category": category,
               "name": line["name"], "unit": (line["unit"].split("/", 1)[0]
                                                if secondary_total else line["unit"]),
               "quantity": _exact(line_quantity),
               "rate_code": code if line["kind"] == "labor" else None,
               "unit_price": None, "amount_exact": None, "amount": None,
               "citations": list(line.get("citations", [])), "reason": None}
        if line.get("quantity_input"):
            row["quantity_input"] = line["quantity_input"]
            row["quantity_basis"] = ("separate_total_input" if secondary_total else "primary_basis")
        if line["kind"] == "material":
            row["reason"] = "재료 단가 자료 없음(사용자 입력 기능 예정)"
        elif line["kind"] == "equipment":
            setting = spec["quantity_model"]["params"].get("equipment")
            if line["name"] == "콘크리트펌프차" or (
                    isinstance(setting, dict) and setting.get("line_name") == line["name"]):
                machine_line = dict(line)
                machine_line["applied"] = _exact(line_quantity)
                machine_line.pop("quantity_input", None)
                machine_rows = _machine_rows(spec, machine_line, rate_version, equipment_version, inputs)
                if secondary_total:
                    for equipment_row in machine_rows:
                        equipment_row["quantity_basis"] = "separate_total_input"
                        equipment_row["quantity_input"] = line["quantity_input"]
                equipment_lines.extend(machine_rows)
                if not equipment_lines:
                    row["reason"] = "장비 규격 미입력으로 기계경비 미산정"
            elif machines.priced_line(line, spec):
                rows_for_line, reason = _catalog_machine_rows(
                    line, line_quantity, rate_version, names_to_codes, equipment_version, inputs,
                    operator_in_crew=any(other["kind"] == "labor" and "운전" in other["name"]
                                         for other in unit_lines))
                if secondary_total:
                    for equipment_row in rows_for_line:
                        equipment_row["quantity_basis"] = "separate_total_input"
                        equipment_row["quantity_input"] = line["quantity_input"]
                equipment_lines.extend(rows_for_line)
                row["reason"] = reason
            else:
                unit = str(line.get("unit", "")).split("/", 1)[0]
                row["reason"] = (f"장비 수량 단위({unit})를 운전시간으로 바꿀 근거가 없어 기계경비 미산정"
                                 if unit not in machines.HOUR_UNITS
                                 else f"기계경비 단가 자료 없음: {line['name']}")
        elif rate_version is None:
            row["reason"] = "적용 가능한 노임단가 없음"
            labor_missing = True
        else:
            code = row["rate_code"]
            wage = rate_version["rates"].get(code) if code else None
            tech = (technician.technician_rate(spec, trade, basis_date)
                    if not wage or wage["daily"] is None or wage["name"] != trade else None)
            if (not wage or wage["daily"] is None or wage["name"] != trade) and tech is None:
                row["reason"] = (f"노임 직종 대응 없음: {line['name']}" if code is None
                                 else "해당 직종의 공표 노임단가 없음")
                labor_missing = True
            else:
                daily = tech["daily"] if tech else wage["daily"]
                citation = tech["citation"] if tech else _wage_citation(rate_version, code, wage)
                if tech:
                    row.update(rate_code=tech["code"], rate_name=tech["name"], rate_source=tech["source"],
                               rate_period={"effective_from": tech["effective_from"],
                                            "effective_to": tech["effective_to"]})
                exact = line_quantity * Decimal(daily)
                applied = _truncate(exact, "0.1")
                row.update(unit_price=daily, amount_exact=_exact(exact),
                           amount=_money(applied, 1),
                           citations=row["citations"] + [citation, amount_rule])
                if secondary_total:
                    secondary_labor.append(applied)
                    secondary_category_values["노무비"].append(applied)
                else:
                    priced_labor.append(applied)
        rows.append(row)
        if row["reason"]:
            unpriced.append({"name": row["name"], "reason": row["reason"],
                             "category": row["category"], "citations": row["citations"]})

    labor_subtotal = sum(priced_labor, Decimal("0")) if priced_labor else None
    costs = []
    category_values = {"재료비": [], "노무비": priced_labor, "경비": []}
    for component in equipment_lines:
        if component["amount"] is None:
            unpriced.append({"name": component["name"], "reason": component["reason"],
                             "category": component["category"], "citations": component["citations"]})
        else:
            target = (secondary_category_values if component.get("quantity_basis") == "separate_total_input"
                      else category_values)
            target[component["category"]].append(Decimal(component["amount"]))
    for rule in spec.get("cost_rules", []):
        # A source rate that depends on a declared site fact (e.g. precision cutting) carries `when`.
        if rule.get("when") and not all((inputs or {}).get(name) == expected
                                        for name, expected in rule["when"].items()):
            continue
        if rule["base"] != "labor_subtotal":
            raise ValueError(f"지원하지 않는 요율 기준: {rule['base']}")
        citations = resolve_cites(rule["cite"])
        cost = {"kind": "rate_cost", "category": rule["category"], "name": rule["name"],
                "base": rule["base"], "rate": rule["rate"], "amount_exact": None,
                "amount": None, "reason": None, "citations": citations}
        if labor_missing or labor_subtotal is None:
            cost["reason"] = "노무비 소계 미완성으로 요율 비용 미산정"
            unpriced.append({"name": cost["name"], "reason": cost["reason"],
                             "category": cost["category"], "citations": citations})
        else:
            exact = labor_subtotal * Decimal(rule["rate"])
            applied = _truncate(exact, "0.1")
            cost.update(amount_exact=_exact(exact), amount=_money(applied, 1),
                        citations=citations + [amount_rule])
            category_values[rule["category"]].append(applied)
            if secondary_labor:
                secondary_exact = sum(secondary_labor, Decimal("0")) * Decimal(rule["rate"])
                secondary_applied = _truncate(secondary_exact, "0.1")
                secondary_category_values[rule["category"]].append(secondary_applied)
                cost["secondary_amount_exact"] = _exact(secondary_exact)
                cost["secondary_amount"] = _money(secondary_applied, 1)
        costs.append(cost)

    for item in spec["not_calculated"]:
        when = item.get("when", {})
        if when and not all((inputs or {}).get(name) == expected
                            for name, expected in when.items()):
            continue
        unpriced.append({"name": item["item"], "reason": "이번 계산 범위에서 미산정",
                         "category": None, "citations": resolve_cites(item.get("cite"))})

    supply_lines = []
    excluded = []
    unpriced_supply = []
    for rule in spec.get("supply_rules", []):
        value = inputs.get(rule["input"])
        citations = resolve_cites(rule.get("cite"))
        outcome = rule["when"].get(value)
        if outcome is None:
            status, reason = "미산정", f"{rule['input']} 미입력"
        else:
            status, reason = outcome["status"], outcome["reason"]
        line = {"kind": "supply_component", "category": rule.get("category"),
                "name": rule["item"], "status": status, "unit_price": None,
                "amount": None, "amount_exact": None, "reason": reason,
                "citations": citations}
        if value == "사급":
            price = inputs.get("ready_mix_price")
            if price not in (None, "", "모름"):
                allowance = _ready_mix_allowance(inputs.get("structure"))
                try:
                    unit_price = Decimal(str(price))
                except Exception as exc:
                    raise ValueError("ready_mix_price는 양의 숫자여야 합니다") from exc
                if unit_price <= 0:
                    raise ValueError("ready_mix_price는 양의 숫자여야 합니다")
                if allowance is None:
                    status = "미산정"
                    reason = "구조물 종류에 맞는 레미콘 할증률 미확인"
                    unpriced_supply.append({"name": rule["item"], "reason": reason,
                                            "category": rule.get("category"), "citations": citations})
                else:
                    source = allowance["source"]
                    allowance_citations = resolve_cites({"page_source": source})
                    input_time = datetime.now().astimezone().isoformat(timespec="seconds")
                    input_citation = {
                        "code": "사용자 입력", "division": None, "section_no": None,
                        "section_title": "거래처 견적", "section": "사용자 입력",
                        "subsection": None, "item": "사용자 입력 단가",
                        "row": None, "column": None,
                        "value": f"{_money(unit_price, 0)}원/㎥ (부가세 제외)",
                        "pdf_page": None, "printed_page": None,
                        "quote": f"사용자 입력 단가 {price}원/㎥, 입력 시각 {input_time}",
                        "internal_id": f"USER:ready_mix_price:{input_time}",
                        "label": f"사용자 입력 단가 {_money(unit_price, 0)}원/㎥ (부가세 제외) · 입력 시각 {input_time}",
                    }
                    exact = Decimal("1") + Decimal(allowance["allowance"])
                    quantity = exact
                    amount_exact = unit_price * quantity
                    amount = _truncate(amount_exact, "0.1")
                    citations = allowance_citations + [input_citation, amount_rule]
                    status, reason = "산정", None
                    line.update(name="레미콘(사급)", status=status, spec="(사급)",
                                quantity=_exact(quantity), unit="㎥", unit_price=_exact(unit_price),
                                allowance=allowance["allowance"],
                                amount_exact=_exact(amount_exact), amount=_money(amount, 1),
                                reason=reason, citations=citations)
                    category_values[rule["category"]].append(amount)
            else:
                status = "미산정"
                reason = "사급 레미콘 단가 미입력"
                line.update(status=status, reason=reason)
                unpriced_supply.append({"name": rule["item"], "reason": reason,
                                        "category": rule.get("category"), "citations": citations})
        else:
            line.update(status=status, reason=reason)
            entry = {"name": rule["item"], "reason": reason, "category": rule.get("category"),
                     "citations": citations}
            (excluded if status == "제외" else unpriced_supply).append(entry)
        supply_lines.append(line)
    unpriced.extend(unpriced_supply)

    subtotals = {category: _money(sum(values, Decimal("0")) if values else None, 1)
                 for category, values in category_values.items()}
    unit_prices = {category: (_money(_truncate(sum(values, Decimal("0")), "1"), 0)
                              if values else None)
                   for category, values in category_values.items()}
    has_amount = any(category_values.values())
    unit_total = (str(sum(int(value) for value in unit_prices.values() if value is not None))
                  if has_amount else None)
    total_exact = sum((value for values in category_values.values() for value in values), Decimal("0"))
    # 비용 분류가 없는 미산정 공사도 부분 견적이다. 명시적인 조회·참조 값만 제외한다.
    partial = bool(any(not entry.get("reference_only", False) for entry in unpriced) or excluded)
    reference_amounts = _reference_amounts(unit_prices, unit_total,
                                            (inputs or {}).get(spec["quantity_model"]["params"].get("quantity_input"), "1"))
    secondary_totals = {category: sum(values, Decimal("0"))
                        for category, values in secondary_category_values.items() if values}
    if reference_amounts and secondary_totals:
        for category, amount in secondary_totals.items():
            current = Decimal(reference_amounts["subtotals"].get(category) or "0")
            reference_amounts["subtotals"][category] = _money(_truncate(current + amount, "1"), 0)
        total = Decimal(reference_amounts["total"] or "0") + sum(secondary_totals.values(), Decimal("0"))
        reference_amounts["total"] = _money(_truncate(total, "1"), 0)
    return {"status": "PARTIAL" if partial else "OK", "partial": partial,
            "rate_version": _version_info(rate_version),
            "equipment_rate_version": _equipment_version_info(equipment_version),
            "lines": rows, "equipment_lines": equipment_lines,
            "cost_lines": costs, "supply_lines": supply_lines,
            "labor_subtotal": _money(labor_subtotal, 1), "subtotals": subtotals,
            "secondary_totals": {category: _money(value, 1)
                                 for category, value in secondary_totals.items()},
            "unit_prices": unit_prices,
            "total_exact": _money(total_exact, 1) if has_amount else None,
            "total": unit_total,
            "reference_amounts": reference_amounts,
            "total_citations": [total_rule] if has_amount else [],
            "unpriced": unpriced, "excluded": excluded,
            "rounding_policy": {"source": _amount_rules()["source"],
                                "line": "0.1원 미만버림", "total": "1원 미만버림",
                                "small_amount_exception": _amount_rules()["small_amount_exception"]}}
