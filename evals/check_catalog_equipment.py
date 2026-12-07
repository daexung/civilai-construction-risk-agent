"""명세에 기계 설정이 없는 장비 줄(크레인, 굴착기 0.4㎥ …)을 「2026년도 건설기계 경비산출표」로 값 매기는지 검사한다.

- 경비산출표 원문(PDF) 칸과 저장 자료 대조(규격·가격·손료·연료·잡재료·조종원, '〃' 연료 표시)
- 장비 이름 → 기종·규격 후보, 결합 장비(굴착기+부착용집게), 표에 없는 장비(트럭)
- 가격 단계 질문(규격 선택·연료 단가)과 품 조건 분리
- 기계손료·운전원(품셈 8-1-3 운전사 구분)·연료 금액
"""
from __future__ import annotations

import json
import os
import sys
from decimal import Decimal
from pathlib import Path

os.environ.setdefault("AGENT_OFFLINE", "1")
os.environ.setdefault("AGENT_LLM", "off")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.agent.rules.conditions import price_fields  # noqa: E402
from backend.agent.tools.calc import machines  # noqa: E402
from backend.agent.tools.calc.daily_crew import adjusted_daily_crew  # noqa: E402
from backend.agent.tools.calc.price import price_unit, select_rate_version  # noqa: E402
from pipeline.equipment_rates_general import parse_all  # noqa: E402


def spec(key: str) -> dict:
    data = json.loads((ROOT / f"data/drafts/specs/{key}.json").read_text(encoding="utf-8"))
    return data.get("draft", data)


def by_name(rows: list[dict], name: str) -> dict:
    return next(row for row in rows if row["name"] == name)


def main() -> int:
    checks = []
    saved = json.loads((ROOT / "data/rates/equipment_rates.json").read_text(encoding="utf-8"))["machines"]
    families = json.loads((ROOT / "data/rates/equipment_families.json").read_text(encoding="utf-8"))["families"]
    parsed = parse_all()

    # --- 자료: PDF 칸과 저장값 ---
    page10 = {"2105-0010": ("10ton", 91593, 23795, "10.3", 20, 1),
              "2106-0005": ("5ton", 140857, 36594, "5.1", 20, 1),
              "2104-0300": ("300ton", 3808346, 632566, "24.0", 63, 1)}
    checks.append(("K1 경비산출표 10쪽 칸 그대로(트럭탑재형크레인·고소작업차·크레인)", all(
        (saved[code]["spec"], saved[code]["price_thousand_won"], saved[code]["hourly_depreciation"],
         saved[code]["fuel_l_per_hr"], saved[code]["misc_pct_of_fuel"], saved[code]["operator_per_day"]) == values
        and saved[code]["pdf_page"] == 10 for code, values in page10.items())))
    checks.append(("K2 주연료 '〃'는 윗줄 연료(콘크리트 믹서 전 규격 휘발유), 숫자만은 경유", all(
        saved[f"4205-00{size}"]["fuel_type"] == "휘발유" for size in ("10", "17", "20", "30", "40", "45"))
        and saved["0201-0040"]["fuel_type"] == "경유"))
    registered = {code for code in parsed if code[:4] in families}
    checks.append(("K3 등록 기종의 모든 규격이 실림(누락·추가 없음)",
                   registered <= saved.keys()
                   and {code for code in saved if code[:4] in families} == registered))
    checks.append(("K4 저장 손료·가격·연료가 원문 칸과 같음", all(
        saved[code]["hourly_depreciation"] == int(parsed[code]["depr"].replace(",", ""))
        and saved[code]["price_thousand_won"] == int(parsed[code]["price"].replace(",", ""))
        and (saved[code]["fuel_l_per_hr"] or "-") in parsed[code]["fuel"] for code in registered)))
    checks.append(("K5 규격 칸 줄바꿈 정리('5~8ton', '60㎥/hr(96㎾)', '3.6m', '10ton(버킷용량 0.29㎥)')",
                   (saved["1206-0008"]["spec"], saved["4108-0060"]["spec"], saved["0502-0036"]["spec"],
                    saved["2101-0010"]["spec"]) == ("5~8ton", "60㎥/hr(96㎾)", "3.6m", "10ton(버킷용량 0.29㎥)")))

    # --- 이름 → 기종·규격 ---
    def resolve(name):
        return [(part["family_codes"], part["fixed"], len(part["candidates"])) for part in machines.components(name)]
    checks.append(("K6 규격이 이름에 있으면 그 규격(굴착기 0.4㎥, 머캐덤롤러 10∼12t, 살수차 16,000ℓ, 32ton 불도저)",
                   resolve("굴착기 0.4㎥")[0][1] == "0201-0040"
                   and resolve("머캐덤롤러 10∼12t")[0][1] == "1106-0012"
                   and resolve("살수차 16,000ℓ")[0][1] == "7204-0160"
                   and resolve("32ton 불도저")[0][1] == "0101-0032"
                   and resolve("아스팔트디스트리뷰터 3,800L")[0][1] == "3302-0038"))
    checks.append(("K7 규격이 없으면 기종의 모든 규격이 후보(크레인 = 무한궤도 15 + 타이어 19)",
                   resolve("크레인") == [(["2101", "2104"], None, 34)]
                   and resolve("크레인 50ton") == [(["2101", "2104"], None, 2)]))
    checks.append(("K8 결합 장비는 부품별(굴착기+부착용집게, 로더(타이어)+소형노면파쇄기 0.95㎥)",
                   [codes for codes, _, _ in resolve("굴착기+부착용집게")] == [["0201", "0211"], ["7206"]]
                   and resolve("로더(타이어)+소형노면파쇄기 0.95㎥") == [(["0302"], None, 9), (["5702"], "5702-0095", 1)]))
    checks.append(("K9 표에 없는 장비·시간 표기(트럭, 양중장비 / '공기압축기 (시간)', '습지불도저 작업시간')",
                   resolve("트럭") == [([], None, 0)] and resolve("양중장비") == [([], None, 0)]
                   and resolve("공기압축기\n(시간)")[0][0] == ["5205"]
                   and resolve("습지불도저 작업시간")[0][0] == ["0121"]))

    # --- 가격 단계 질문 ---
    tree = spec("토목/1-9-4")
    inputs = {"volume": "800", "installation_method": "기계식", "net_type": "포켓식", "foundation_drilling": True}
    labor = adjusted_daily_crew(tree, inputs)
    asked = machines.with_machine_fields(tree, labor["unit_lines"], {})
    added = {field["name"]: field for field in asked["inputs"] if field.get("stage") == "price"}
    crane = added.get("machine__크레인__0", {})
    checks.append(("K10 규격 선택 질문: 경비산출표 이름 표시, '모름' 포함, 가격 단계",
                   set(added) == {"machine__크레인__0", "machine__공기압축기__0", "machine__소형브레이커__0"}
                   and crane.get("labels", {}).get("2104-0025") == "크레인(타이어) 25ton"
                   and crane["allowed_values"][-1] == "모름"
                   and set(added) <= price_fields(asked)
                   and not set(added) & {f["name"] for f in tree["inputs"]}))
    chosen = {"machine__크레인__0": "2104-0025", "machine__공기압축기__0": "5205-0035",
              "machine__소형브레이커__0": "5210-0010"}
    asked = machines.with_machine_fields(tree, labor["unit_lines"], chosen)
    checks.append(("K11 고른 기계의 연료만 묻는다(경유 → fuel_price, 연료 없는 소형브레이커는 묻지 않음)",
                   [f["name"] for f in asked["inputs"] if f.get("stage") == "price" and "fuel" in f["name"]]
                   == ["fuel_price"]))

    # --- 금액 ---
    rates = select_rate_version("2026-10-01")
    priced = price_unit(asked, labor["unit_lines"], rates, {**inputs, **chosen, "fuel_price": "1500"}, "2026-10-01")
    rows = priced["equipment_lines"]
    compressor = next(line for line in labor["unit_lines"] if line["name"] == "공기압축기")
    hours = Decimal(compressor["applied"])
    machine = saved["5205-0035"]
    wage = Decimal(next(r for r in rates["rates"].values() if r["name"] == "건설기계운전사")["daily"])
    depreciation = by_name(rows, "공기압축기(이동식) 3.5㎥/min 기계손료")
    operator = by_name(rows, "공기압축기(이동식) 3.5㎥/min 운전원")
    fuel = by_name(rows, "공기압축기(이동식) 3.5㎥/min 연료·잡재료비")
    checks.append(("K12 기계손료 = 시간 × 시간당 손료", Decimal(depreciation["amount_exact"])
                   == hours * machine["hourly_depreciation"] and depreciation["category"] == "경비"))
    checks.append(("K13 운전원 = 시간 × 조종원 1인 × 건설기계운전사 노임 ÷ 8 (품셈 8-1-3 근거)",
                   Decimal(operator["amount_exact"]) == hours * wage / 8
                   and any(c.get("section_no") == "8-1-3" for c in operator["citations"])))
    checks.append(("K14 연료 = 시간 × 6.2ℓ × 1,500원 × (1+잡재료 %)", Decimal(fuel["amount_exact"])
                   == hours * Decimal("6.2") * 1500 * (1 + Decimal(machine["misc_pct_of_fuel"]) / 100)))
    breaker = [row for row in rows if row["machine_code"] == "5210-0010"]
    checks.append(("K15 조종원·연료가 '-'인 기계(소형브레이커)는 손료만",
                   [row["category"] for row in breaker] == ["경비"]))
    checks.append(("K16 고른 장비는 미산정 목록에 없음",
                   not any(u["name"] in ("크레인", "공기압축기", "소형브레이커") for u in priced["unpriced"])))
    unknown = price_unit(asked, labor["unit_lines"], rates, {**inputs, **chosen, "machine__크레인__0": "모름",
                                                              "fuel_price": "모름"}, "2026-10-01")
    checks.append(("K17 '모름'은 금액 빼고 사유(규격 미선택·연료 단가 미입력)",
                   any(u["reason"] == "장비 규격 미선택: 크레인" for u in unknown["unpriced"])
                   and any(u["reason"].startswith("경유 단가 미입력") for u in unknown["unpriced"])))

    # --- 운전사 구분 ---
    checks.append(("K18 덤프트럭 12ton 미만은 화물차운전사, 이상은 건설기계운전사; 살수차는 화물차운전사",
                   machines.operator_trade("0602-0105") == "화물차운전사"
                   and machines.operator_trade("0602-0150") == "건설기계운전사"
                   and machines.operator_trade("7204-0160") == "화물차운전사"
                   and machines.operator_trade("1730-0015") == "일반기계운전사"))
    lines = [{"kind": "labor", "name": "건설기계운전사", "unit": "인/㎡", "applied": "0.1", "citations": []},
             {"kind": "equipment", "name": "굴착기 0.4㎥", "unit": "hr/㎡", "applied": "2", "citations": []}]
    crew = price_unit({"quantity_model": {"params": {}}, "inputs": [], "cost_rules": [], "not_calculated": []}, lines, rates, {},
                      "2026-10-01")
    checks.append(("K19 같은 표에 운전사가 있으면 장비 운전원을 다시 넣지 않음",
                   [row["category"] for row in crew["equipment_lines"]] == ["경비", "재료비"]))
    truck = price_unit({"quantity_model": {"params": {}}, "inputs": [], "cost_rules": [], "not_calculated": []},
                       [{"kind": "equipment", "name": "트럭", "unit": "hr/㎡", "applied": "1", "citations": []}],
                       rates, {}, "2026-10-01")
    checks.append(("K20 경비산출표에 없는 장비는 사유와 함께 미산정",
                   any(u["reason"] == "경비산출표에서 찾지 못한 장비: 트럭" for u in truck["unpriced"])))

    day = price_unit({"quantity_model": {"params": {}}, "inputs": [], "cost_rules": [], "not_calculated": []},
                     [{"kind": "equipment", "name": "32ton 불도저", "unit": "대·일", "applied": "1/2",
                       "citations": []}], rates, {}, "2026-10-01")
    dozer = by_name(day["equipment_lines"], "불도저(무한궤도) 32ton 기계손료")
    checks.append(("K21 대·일 수량은 1일 8시간으로 운전시간(0.5대·일 → 4hr)",
                   dozer["quantity"] == "4" and dozer["unit"] == "hr"
                   and Decimal(dozer["amount_exact"]) == 4 * saved["0101-0032"]["hourly_depreciation"]))
    track = spec("토목/4-4-2")
    from backend.agent.tools.calc.per_unit import per_unit
    lines = per_unit(track, {"quantity": "10", "end_type": "일단"})["unit_lines"]
    checks.append(("K22 표의 크레인(hr)은 장비 줄: 토목 4-4-2, 공통 2-9-6",
                   by_name(lines, "크레인")["kind"] == "equipment"
                   and by_name(per_unit(spec("공통/2-9-6"), {"quantity": "10"})["unit_lines"], "크레인")["kind"]
                   == "equipment"))

    for name, passed in checks:
        print(f"{'PASS' if passed else 'FAIL'} {name}")
    print(f"통과 {sum(passed for _, passed in checks)} / 전체 {len(checks)}")
    return 0 if all(passed for _, passed in checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
