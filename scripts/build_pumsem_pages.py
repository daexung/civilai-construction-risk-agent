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
     [("건축", "5-3-1", "벽 석고판 설치(나사고정)"), ("건축", "5-3-2", "석고판 설치(접착제 붙임)")]),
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
            "notes": [n for n in notes if n],
            "related": [{"division": d, "no": n, "title": t} for d, n, t in related],
        })
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
