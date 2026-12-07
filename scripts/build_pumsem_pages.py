"""공개 품셈 페이지 자료를 만든다.

내용(표·주석·계산 예시)은 scripts/pumsem_content.py에 사람이 원문 이미지와 대조해 적는다.
이 스크립트는 거기에 제목·제정 연혁·원문 쪽·장을 붙이고, 원문 표 이미지를 PDF에서 잘라 낸다.
실행(저장소 루트): PYTHONPATH=. python scripts/build_pumsem_pages.py
필요: data/raw/standard_estimation/*.pdf, data/processed/page_map.json (없으면 pipeline/page_map.py 실행)
"""
from __future__ import annotations

import json
import re
import sys

import pymupdf

from backend.paths import ROOT
from backend.render_sources import PDF, SCALE

sys.path.insert(0, str(ROOT / "scripts"))
from pumsem_content import PAGES  # noqa: E402

CHUNKS = ROOT / "data/processed/chunks.all.jsonl"
PAGE_MAP = ROOT / "data/processed/page_map.json"
OUT_JSON = ROOT / "frontend/src/pumsem/pages.json"
OUT_IMG = ROOT / "frontend/public/pumsem"

# 주소는 영문: /pumsem/arch-5-2-3 (한글 주소는 공유 시 %EA..로 깨지고 Vercel 폴더 일치도 불확실)
DIVISION_CODES = {"공통": "common", "토목": "civil", "건축": "arch", "기계설비": "mech", "유지관리": "maint"}


def slug(division: str, no: str) -> str:
    return f"{DIVISION_CODES[division]}-{no}"


def crop_table(document: pymupdf.Document, chunk: dict) -> str:
    """원문 표만 잘라 낸다. 위아래 여백을 좁게 둬 표 밖 글줄((일당)·[주])이 반쯤 걸리지 않게 한다."""
    box = pymupdf.Rect(chunk["source"]["bbox"])
    page = document[chunk["source"]["page"] - 1]
    rect = pymupdf.Rect(box.x0 - 6, box.y0 - 2, box.x1 + 6, box.y1 + 2) & page.rect
    name = f"{chunk['chunk_id']}.png"
    page.get_pixmap(matrix=pymupdf.Matrix(SCALE, SCALE), clip=rect, alpha=False).save(OUT_IMG / name)
    return f"/pumsem/{name}"


def main() -> None:
    chunks = [json.loads(line) for line in CHUNKS.read_text(encoding="utf-8").splitlines()]
    by_id = {c["chunk_id"]: c for c in chunks}
    page_map = json.loads(PAGE_MAP.read_text(encoding="utf-8"))["pages"]
    OUT_IMG.mkdir(parents=True, exist_ok=True)
    out = []
    document = pymupdf.open(PDF)
    for spec in PAGES:
        division, no = spec["division"], spec["no"]
        heading = next(c["section"] for c in chunks if c.get("division") == division and c.get("section_no") == no)
        title = re.sub(r"\(['‘].*$", "", heading.split(" ", 1)[1]).strip()
        history = re.search(r"\((['‘].*)\)$", heading)
        blocks = []
        for block in spec["blocks"]:
            block = dict(block)
            if "image" in block:
                chunk = by_id[block["image"]]
                assert (chunk["division"], chunk["section_no"]) == (division, no), block["image"]
                block["image"] = crop_table(document, chunk)
                block["printed_page"] = page_map[str(chunk["source"]["page"])]["printed_page"]
            blocks.append(block)
        first_pdf_page = min(c["source"]["page"] for c in chunks
                             if c.get("division") == division and c.get("section_no") == no)
        page = page_map[str(first_pdf_page)]
        out.append({
            "slug": slug(division, no), "division": division, "no": no, "title": spec.get("title", title),
            "source_title": title,
            "history": history.group(1).replace("‘", "'") if history else None, "summary": spec["summary"],
            "chapter": page["chapter"], "printed_page": page["printed_page"], "pdf_page": first_pdf_page,
            "blocks": blocks, "example": spec.get("example"),
            "related": [{"division": d, "no": n, "title": t} for d, n, t in spec["related"]],
        })
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    for item in out:
        print(item["slug"], item["title"], item["printed_page"], [b.get("image") for b in item["blocks"]])


if __name__ == "__main__":
    main()
