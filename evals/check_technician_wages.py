"""건설업 임금실태조사에 없는 기술자·측량 직종 노임(data/rates/technician_rates.json)을 검사한다.

- 측량기술자 노임 공표문(PDF) 숫자와 저장 자료가 순서대로 같은지
- 직종 이름 → 노임 칸: 측량 9장 품의 ○급기술자는 측량 기술계, 그 밖은 엔지니어링 '건설'/'기계·설비'
- 측량○급기술자, ○급기능사(분야), 대응 근거가 없는 직종(측량사)은 미산정 유지
- 적용일(2026-01-01) 이전 기준일은 쓰지 않음
- 견적 대화 끝까지: 공통 2-11-8의 중급기술자가 엔지니어링 노임으로 값이 매겨지는지
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

os.environ.setdefault("AGENT_OFFLINE", "1")
os.environ.setdefault("AGENT_LLM", "off")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.agent.tools.calc.technician import technician_rate  # noqa: E402

SURVEY_PDF = ROOT / "data/raw/labor_rates/2026_surveyor_wage_kasm.pdf"


def spec(key: str) -> dict:
    data = json.loads((ROOT / f"data/drafts/specs/{key}.json").read_text(encoding="utf-8"))
    return data.get("draft", data)


def daily(spec_obj: dict, trade: str, basis: str = "2026-12-01") -> int | None:
    found = technician_rate(spec_obj, trade, basis)
    return None if found is None else int(found["daily"])


def main() -> int:
    checks = []
    catalogs = json.loads((ROOT / "data/rates/technician_rates.json").read_text(encoding="utf-8"))["catalogs"]

    # T1 측량기술자 노임 공표문 숫자 = 저장 자료(표 순서대로)
    import pdfplumber
    with pdfplumber.open(SURVEY_PDF) as pdf:
        text = pdf.pages[0].extract_text() or ""
    pdf_numbers = [int(n.replace(",", "")) for n in re.findall(r"\d{3},\d{3}", text)]
    saved = [int(value) for group in catalogs["surveyor"]["rates"].values() for value in group.values()]
    checks.append(("T1 측량 노임 20칸 원문 일치", pdf_numbers == saved and len(saved) == 20))

    # T2 엔지니어링 노임 8등급 × 7부문
    eng = catalogs["engineering"]
    checks.append(("T2 엔지니어링 노임 56칸", sum(len(row) for row in eng["rates"].values()) == 56
                   and int(eng["rates"]["중급기술자"]["건설"]) == 295138
                   and int(eng["rates"]["중급기술자"]["기계·설비"]) == 300463
                   and int(eng["rates"]["기술사"]["원자력"]) == 584019))

    survey = spec("토목/9-3-2")
    civil = spec("토목/8-2-2") if (ROOT / "data/drafts/specs/토목/8-2-2.json").exists() else {"division": "토목", "section_no": "8-2-2"}
    mech = {"division": "기계설비", "section_no": "13-1-1"}
    common = spec("공통/2-11-8")

    checks.append(("T3 측량 9장 중급기술자 → 측량 기술계 중급", daily(survey, "중급기술자") == 251596))
    checks.append(("T4 측량 9장 기술사 → 측량 기술사", daily(survey, "기술사") == 442679))
    checks.append(("T5 측량 9장 숙련기술자는 엔지니어링 건설", daily(survey, "중급숙련기술자") == 250087))
    checks.append(("T6 토목 8장 중급기술자 → 엔지니어링 건설", daily(civil, "중급기술자") == 295138))
    checks.append(("T7 공통 중급기술자 → 엔지니어링 건설", daily(common, "중급기술자") == 295138))
    checks.append(("T8 기계설비 고급기술자 → 엔지니어링 기계·설비", daily(mech, "고급기술자") == 335379))
    checks.append(("T9 측량중급기술자 → 측량 기술계", daily(civil, "측량중급기술자") == 251596))
    checks.append(("T10 초급기능사(측량)", daily(survey, "초급기능사(측량)") == 200786))
    checks.append(("T11 중급기능사(지도제작)", daily(survey, "중급기능사(지도제작)") == 242957))
    checks.append(("T12 근거 없는 직종(측량사·기계기사)은 미대응",
                   daily(mech, "측량사") is None and daily(mech, "기계기사") is None))
    checks.append(("T13 적용일 전 기준일은 미적용", daily(common, "중급기술자", "2025-12-31") is None))
    cite = technician_rate(common, "중급기술자", "2026-12-01")["citation"]["label"]
    checks.append(("T14 근거 문구(협회·문서번호·적용일)",
                   "한국엔지니어링협회" in cite and "1515호" in cite and "2026-01-01 적용" in cite))

    # T15 견적 대화 끝까지
    from backend.agent.estimate import dialogue
    state = dialogue.run_turn(dialogue.new_dialogue(),
                              {"message": "공통 품셈 2-11-8 지능형 CCTV 설치 및 해체 기준으로 견적 내줘. 물량: 10개"})
    for _ in range(12):
        pending = state.get("pending") or []
        if not pending:
            break
        answers, refs = {}, {}
        for question in pending:
            choices = question.get("choices") or []
            answers[question["field"]] = ("계산에 포함" if "계산에 포함" in choices
                                          else choices[0] if choices else "10")
            refs[question["field"]] = question["ref"]
        state = dialogue.run_turn(state, {"answers": answers, "refs": refs})
    items = list(state["session"]["items"].values())
    lines = (items[0].get("priced_result") or {}).get("lines", []) if items else []
    tech = next((line for line in lines if line["name"] == "중급기술자"), None)
    checks.append(("T15 대화 견적에서 중급기술자 산정",
                   tech is not None and str(tech.get("unit_price")) == "295138" and tech.get("amount") is not None
                   and tech.get("rate_source", "").startswith("2025 엔지니어링")))

    failed = [name for name, ok in checks if not ok]
    for name, ok in checks:
        print(("PASS " if ok else "FAIL ") + name)
    print(f"{len(checks) - len(failed)}/{len(checks)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
