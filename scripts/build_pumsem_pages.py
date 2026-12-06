"""공개 품셈 페이지 자료를 만든다: 원문 조각에서 제목·주석·쪽을 꺼내고 표는 PDF 이미지로 자른다.

표 숫자는 원문 이미지와 사람이 대조한 TABLES만 글자로 싣는다(파싱 표는 칸 병합이 불확실).
실행: .venv/Scripts/python.exe scripts/build_pumsem_pages.py
"""
from __future__ import annotations

import json
import re

from backend.paths import ROOT
from backend.render_sources import render_source

CHUNKS = ROOT / "data/processed/chunks.all.jsonl"
PAGE_MAP = ROOT / "data/processed/page_map.json"
OUT_JSON = ROOT / "frontend/src/pumsem/pages.json"
OUT_IMG = ROOT / "frontend/public/pumsem"

# (부문, 절 번호, 짧은 설명, 함께 보면 좋은 절)
SECTIONS = [
    ("건축", "5-2-3", "천장 경량철골틀에 석고판을 나사로 고정하는 작업의 하루 인력과 시공량",
     [("건축", "5-3-1", "벽 석고판 설치(나사고정)"), ("건축", "5-3-2", "석고판 설치(접착제 붙임)"),
      ("건축", "8-2-4", "경량천장철골틀 설치")]),
]

# 원문 이미지와 대조해 옮긴 표. 행 = [구분, 단위, 수량, *시공량]
TABLES = {
    ("건축", "5-2-3"): {
        "head": ["구분", "단위", "수량", "바탕용(1겹)", "바탕용(2겹)", "치장용"],
        "group": "시공량(㎡)",
        "rows": [["내장공", "인", "2", "45", "35", "25"], ["보통인부", "인", "1", "45", "35", "25"]],
        "merged_from": 3,
    },
}


# 주소는 영문: /pumsem/arch-5-2-3 (한글 주소는 공유 시 %EA..로 깨지고 Vercel 폴더 일치도 불확실)
DIVISION_CODES = {"공통": "common", "토목": "civil", "건축": "arch", "기계설비": "mech", "유지관리": "maint"}


# 주석 풀이: 사용자가 확인한 문장만, 주석 순서대로. 빈 문자열은 그 주석에 풀이를 달지 않음.
EXPLAIN = {
    ("건축", "5-2-3"): [
        "천장에 석고판을 나사로 붙일 때 쓰는 기준이에요. 벽에 붙이면 건축 5-3-1, 접착제로 붙이면 5-3-2를 씁니다. 벽(5-3-1)은 하루 시공량이 다르니 섞어 쓰지 마세요.",
        "",
        "현장에서 석고판을 자르는 일까지 이 인력에 들어 있어서, 절단 인력은 따로 넣지 않아요. 석고판을 붙일 천장틀(경량철골) 설치는 이 품에 없고 건축 8-2-4로 따로 계산합니다.",
        "드릴 같은 공구·소형 장비 비용은 따로 뽑지 않고 인건비(인원 × 노임단가)의 1%로 더해요. 예: 100㎡ 바탕용 1겹이면 (내장공 4.44인 × 내장공 노임 + 보통인부 2.22인 × 보통인부 노임) × 1%."
    ],
}


def slug(division: str, no: str) -> str:
    return f"{DIVISION_CODES[division]}-{no}"


def main() -> None:
    chunks = [json.loads(line) for line in CHUNKS.read_text(encoding="utf-8").splitlines()]
    pages = json.loads(PAGE_MAP.read_text(encoding="utf-8"))["pages"]
    OUT_IMG.mkdir(parents=True, exist_ok=True)
    out = []
    for division, no, summary, related in SECTIONS:
        mine = [c for c in chunks if c.get("division") == division and c.get("section_no") == no]
        table = next(c for c in mine if c["kind"] == "table")
        heading = table["section"]
        title = re.sub(r"\('.*$", "", heading.split(" ", 1)[1]).strip()
        history = re.search(r"\(('.*)\)$", heading)
        notes = [line.split("|", 1)[1].strip() for c in mine if c["kind"] == "text"
                 for line in c["text"].splitlines()[1:] if line.startswith("설명 |")]
        notes = re.split(r"\s*(?=[①②③④⑤⑥⑦⑧⑨])", " ".join(notes).replace("[주]", "").strip())
        pdf_page = table["source"]["page"]
        page = pages[str(pdf_page)]
        image = render_source(table["chunk_id"], output_dir=OUT_IMG)
        out.append({
            "slug": slug(division, no), "division": division, "no": no, "title": title,
            "history": history.group(1) if history else None, "summary": summary,
            "basis": table.get("basis"), "chapter": page["chapter"],
            "printed_page": page["printed_page"], "pdf_page": pdf_page,
            "image": f"/pumsem/{image.name}", "table": TABLES.get((division, no)),
            "notes": [n for n in notes if n], "explain": EXPLAIN.get((division, no)),
            "related": [{"division": d, "no": n, "title": t} for d, n, t in related],
        })
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
