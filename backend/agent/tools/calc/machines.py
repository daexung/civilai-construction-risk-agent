"""품셈 표의 장비 줄(크레인, 굴착기 0.4㎥ 등)을 「건설기계 경비산출표」의 기계와 잇는다.

- 장비 이름은 data/rates/equipment_families.json의 기종 이름·별칭과 맞춘다(키워드 분기가 아니라 자료 대조).
- 이름에 규격이 있으면(0.4㎥, 10∼12t) 그 규격만, 없으면 기종의 모든 규격을 후보로 둔다.
- 후보가 하나면 바로 쓰고, 여럿이면 가격 단계 질문(규격 선택)을 만든다. 고른 기계의 연료 단가도 묻는다.
"""
from __future__ import annotations

import json
import re
from decimal import Decimal
from functools import lru_cache

from backend.paths import ROOT

FAMILIES = ROOT / "data/rates/equipment_families.json"
RATES = ROOT / "data/rates/equipment_rates.json"
UNKNOWN = "모름"
HOUR_UNITS = {"hr", "h", "시간"}
DAY_UNITS = {"대·일", "대일", "일"}  # 1일 = 8시간(품셈 8-1-6, 임금 1일 8시간 기준)
HOURS_PER_DAY = 8
FUEL_FIELDS = {"경유": "fuel_price", "휘발유": "fuel_price_gasoline", "중유": "fuel_price_heavy_oil"}

_UNIT = {"ton": "ton", "t": "ton", "톤": "ton", "㎥": "㎥", "m3": "㎥", "ℓ": "ℓ", "l": "ℓ", "L": "ℓ",
         "㎾": "㎾", "kw": "㎾", "kW": "㎾", "㎜": "㎜", "mm": "㎜", "㎏": "㎏", "kg": "㎏", "m": "m"}
_NUM = r"\d[\d,]*(?:\.\d+)?"
_SIZE = re.compile(rf"({_NUM})(?:\s*[~∼～]\s*({_NUM}))?\s*(ton|t|톤|㎥|m3|ℓ|L|l|㎾|kW|kw|㎜|mm|㎏|kg|m)(?![a-zA-Z])")
_TIME_WORDS = re.compile(r"\(시간\)|작업시간$|가동시간$|운전시간$")


@lru_cache(maxsize=1)
def _families() -> dict:
    return json.loads(FAMILIES.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def _machines() -> dict:
    return json.loads(RATES.read_text(encoding="utf-8"))["machines"]


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", text or "").replace("콤펙터", "콤팩터")


def _size_key(match: re.Match) -> tuple:
    low = Decimal(match.group(1).replace(",", ""))
    high = Decimal(match.group(2).replace(",", "")) if match.group(2) else low
    return low.normalize(), high.normalize(), _UNIT[match.group(3)]


def _spec_size(spec: str) -> tuple | None:
    match = _SIZE.match(spec.replace(" ", ""))
    return _size_key(match) if match else None


def _split_outside_parens(text: str) -> list[str]:
    parts, depth, current = [], 0, ""
    for char in text:
        depth += {"(": 1, ")": -1}.get(char, 0)
        if char == "+" and depth == 0:
            parts.append(current)
            current = ""
        else:
            current += char
    return [*parts, current]


def _family_codes(base: str) -> list[str]:
    families = _families()["families"]
    exact = [code for code, family in families.items()
             if base in {_norm(family["name"]), *map(_norm, family["aliases"])}]
    if exact:
        return exact
    plain = re.sub(r"\(.*?\)", "", base)  # '아스팔트스프레어(수동식살포기)' → '아스팔트스프레어'
    return [code for code, family in families.items()
            if plain and plain in {_norm(family["name"]), *map(_norm, family["aliases"])}]


def components(line_name: str) -> list[dict]:
    """장비 줄 이름을 부품(굴착기+부착용집게)별로 나눠 기종·규격 후보를 낸다."""
    text = _TIME_WORDS.sub("", _norm(line_name))
    parts = _split_outside_parens(text)
    result = []
    for index, part in enumerate(parts):
        sizes = [_size_key(match) for match in _SIZE.finditer(part)]
        base = re.sub(r"\(\)", "", _SIZE.sub("", part)).strip()
        codes = _family_codes(base)
        machines = [code for code, machine in _machines().items() if code[:4] in codes]
        if sizes:
            sized = [code for code in machines if _spec_size(_machines()[code]["spec"]) in sizes]
            machines = sized or machines
        result.append({"label": base or part, "index": index, "family_codes": codes,
                       "candidates": sorted(machines), "fixed": machines[0] if len(machines) == 1 else None})
    return result


def field_name(line_name: str, index: int) -> str:
    return f"machine__{_norm(line_name)}__{index}"


def machine_label(code: str) -> str:
    machine = _machines()[code]
    return f"{_families()['families'].get(code[:4], {}).get('name', machine['name'])} {machine['spec']}"


def priced_line(line: dict, spec: dict) -> bool:
    """명세가 따로 기계 설정을 둔 줄(펌프차·로더 등)이 아니고 시간 단위인 장비 줄만 다룬다."""
    setting = spec.get("quantity_model", {}).get("params", {}).get("equipment")
    own = line["name"] == "콘크리트펌프차" or (isinstance(setting, dict) and setting.get("line_name") == line["name"])
    return line.get("kind") == "equipment" and not own \
        and str(line.get("unit", "")).split("/", 1)[0] in HOUR_UNITS | DAY_UNITS


def hours_per_unit(line: dict) -> int:
    """장비 줄 수량 1단위의 운전시간. 대·일은 8시간이다."""
    return HOURS_PER_DAY if str(line.get("unit", "")).split("/", 1)[0] in DAY_UNITS else 1


def chosen(line_name: str, component: dict, values: dict) -> str | None:
    if component["fixed"]:
        return component["fixed"]
    value = values.get(field_name(line_name, component["index"]))
    return value if value in component["candidates"] else None


def with_machine_fields(spec: dict, unit_lines: list[dict] | None, values: dict) -> dict:
    """품 결과의 장비 줄에 맞춰 규격 선택·연료 단가 질문(가격 단계)을 명세 입력에 더한 사본을 돌려준다."""
    if not unit_lines:
        return spec
    existing = {field["name"] for field in spec["inputs"]}
    added, fuels = [], set()
    for line in unit_lines:
        if not priced_line(line, spec):
            continue
        for component in components(line["name"]):
            if not component["candidates"]:
                continue
            name = field_name(line["name"], component["index"])
            if not component["fixed"] and name not in existing:
                existing.add(name)
                labels = {code: machine_label(code) for code in component["candidates"]}
                added.append({"name": name, "type": "enum", "stage": "price",
                              "allowed_values": [*component["candidates"], UNKNOWN],
                              "labels": {**labels, UNKNOWN: "모름(장비 금액 빼고 계산)"},
                              "unit": None, "required": True,
                              "ask": f"‘{component['label']}’ 장비 규격은 무엇입니까?",
                              "source": "2026년도 건설기계 경비산출표"})
            code = chosen(line["name"], component, values)
            if code and _machines()[code].get("fuel_l_per_hr"):
                fuels.add(_machines()[code].get("fuel_type") or "경유")
    for fuel in sorted(fuels):
        name = FUEL_FIELDS[fuel]
        if name not in existing:
            existing.add(name)
            added.append({"name": name, "type": "positive_rational", "stage": "price",
                          "allowed_values": "0보다 큰 수", "unit": "원/ℓ", "required": True,
                          "ask": f"{fuel}(주연료) 단가는 ℓ당 몇 원입니까? (해당 지역 가격, 품셈 8-1-7 · 모르면 '모름')",
                          "source": "품셈 8-1-7 유류가격은 해당지역의 가격"})
    if not added:
        return spec
    return {**spec, "inputs": [*spec["inputs"], *added]}


def operator_trade(code: str) -> str | None:
    """품셈 8-1-3 운전사 구분. 덤프트럭은 12ton 미만이면 화물차운전사다."""
    family = _families()["families"].get(code[:4]) or {}
    below = family.get("operator_below_ton")
    size = _spec_size(_machines()[code]["spec"])
    if below and size and size[2] == "ton" and size[0] < Decimal(str(below["ton"])):
        return below["operator"]
    return family.get("operator")


def operator_rule() -> dict:
    return _families()["operator_rule"]
