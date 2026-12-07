"""건설업 임금실태조사에 없는 기술자·측량 직종의 노임(data/rates/technician_rates.json).

품셈 공통 1-2-5: 직종은 「건설업 임금실태 조사 보고서」와 「엔지니어링업체 임금실태조사」의 직종해설에 따른다.
- 토목 9장(측량) 품의 기술자 등급, '측량○급기술자', '○급기능사(분야)'는 한국공간정보산업협회 측량기술자 노임
  (품셈 9-5-4 [주]③: 측량기술자의 기술등급은 공간정보 관계법령의 자격기준).
- 그 밖의 기술사·○급기술자·○급숙련기술자는 한국엔지니어링협회 엔지니어링 노임의 기술부문 칸
  (기계설비 부문 품은 '기계·설비', 그 외는 '건설').
"""
from __future__ import annotations

import json
import re
from datetime import date
from functools import lru_cache

from backend.paths import ROOT

RATES = ROOT / "data/rates/technician_rates.json"
_GRADES = ("특급", "고급", "중급", "초급")
_ENGINEERING = ("기술사", *(f"{grade}기술자" for grade in _GRADES),
                *(f"{grade}숙련기술자" for grade in ("고급", "중급", "초급")))
_SURVEY_TECH = re.compile(r"^측량(특급|고급|중급|초급)기술자$")
_SKILLED = re.compile(r"^(고급|중급|초급)기능사\((측량|지도제작|도화|항공사진)\)$")


@lru_cache(maxsize=1)
def _catalogs() -> dict:
    return json.loads(RATES.read_text(encoding="utf-8"))["catalogs"]


def _surveying(spec: dict) -> bool:
    return spec.get("division") == "토목" and str(spec.get("section_no", "")).startswith("9-")


def _entry(catalog_id: str, group: str, key: str, display: str) -> dict:
    catalog = _catalogs()[catalog_id]
    daily = catalog["rates"][group][key] if catalog_id == "surveyor" else catalog["rates"][key][group]
    code = f"{'ENG' if catalog_id == 'engineering' else 'SURV'}:{group}:{key}"
    page = catalog.get("pdf_page")
    where = f" (PDF {page}쪽)" if page else ""
    label = (f"{catalog['publisher']} 「{catalog['title']}」 {catalog['document']}, "
             f"{catalog['effective_from']} 적용{where}\n{display}: {int(daily):,}원/일")
    return {"code": code, "name": display, "daily": daily,
            "source": f"{catalog['title']}({catalog['publisher']})",
            "effective_from": catalog["effective_from"], "effective_to": catalog["effective_to"],
            "citation": {"code": catalog["title"], "division": None, "section_no": code,
                         "section_title": display, "section": display, "subsection": None,
                         "item": "노임단가", "row": key, "column": group, "value": daily,
                         "pdf_page": page, "printed_page": None, "quote": None,
                         "internal_id": f"{catalog_id}:{group}:{key}", "label": label}}


def technician_rate(spec: dict, trade: str, basis_date: str | date | None) -> dict | None:
    """직종 이름에 맞는 기술자·측량 노임. 기준일에 적용되지 않거나 대응 칸이 없으면 None."""
    name = re.sub(r"\s+", "", trade or "")
    day = (date.today() if basis_date is None
           else date.fromisoformat(basis_date) if isinstance(basis_date, str) else basis_date)

    def active(catalog_id: str) -> bool:
        catalog = _catalogs()[catalog_id]
        return (date.fromisoformat(catalog["effective_from"]) <= day
                and (catalog["effective_to"] is None or day <= date.fromisoformat(catalog["effective_to"])))

    if match := _SURVEY_TECH.match(name):
        return _entry("surveyor", "기술계", match.group(1), name) if active("surveyor") else None
    if match := _SKILLED.match(name):
        return _entry("surveyor", match.group(2), match.group(1), name) if active("surveyor") else None
    if name in _ENGINEERING:
        if _surveying(spec) and "숙련" not in name:
            key = "기술사" if name == "기술사" else name[:2]
            return _entry("surveyor", "기술계", key, f"{name}(측량)") if active("surveyor") else None
        column = "기계·설비" if spec.get("division") == "기계설비" else "건설"
        return _entry("engineering", column, name, f"{name}(엔지니어링 {column})") if active("engineering") else None
    return None
