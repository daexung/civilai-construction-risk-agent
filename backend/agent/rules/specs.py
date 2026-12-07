"""계산 명세를 읽고 절 번호별로 찾는다."""

import json
from functools import cache
from pathlib import Path

from backend.agent.tools.calc.per_unit import clean_label
from backend.agent.rules.scope import enabled_divisions
from backend.agent.rules.misfiled import misfiled_ids


SPECS_DIR = Path(__file__).resolve().parent / "specs"
from backend.paths import ROOT
REQUIRED = {"id", "division", "section_no", "title", "inputs", "tables", "quantity_model"}


@cache
def load_specs() -> dict[str, dict]:
    specs = {}
    for path in sorted(SPECS_DIR.rglob("*.json")):
        spec = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(spec, dict):
            raise ValueError(f"{path.name}: 명세는 JSON 객체여야 합니다")
        missing = REQUIRED - spec.keys()
        if missing:
            raise ValueError(f"{path.name}: 필수 키 누락: {', '.join(sorted(missing))}")
        if spec["id"] in specs:
            raise ValueError(f"{path.name}: 중복 명세 id: {spec['id']}")
        specs[spec["id"]] = spec
    divisions = set(enabled_divisions())
    executable = set(json.loads((ROOT / "data/drafts/executable.json").read_text(encoding="utf-8"))["executable"])
    excluded = misfiled_ids()
    reviewed = {(spec["division"], spec["section_no"]) for spec in specs.values()}
    for path in sorted((ROOT / "data/drafts/specs").rglob("*.json")):
        package = json.loads(path.read_text(encoding="utf-8"))
        if package["calc_type"] not in ("daily_crew", "per_unit", "formula", "lookup_only"):
            continue
        spec = package["draft"]
        section = (spec["division"], spec["section_no"])
        if spec["id"] in excluded or spec["id"] not in executable or section in reviewed:
            continue
        if section[0] not in divisions:
            continue
        spec["review"] = "AI 초안 · 검토 전"
        spec["origin"] = "draft"
        for field in spec["inputs"]:
            if field["type"] == "enum":
                given = field.get("labels") or {}  # 명세가 보여 줄 이름을 정해 두었으면 그 이름을 쓴다
                field["labels"] = {value: given.get(value) or clean_label(value) for value in field["allowed_values"]}
        specs[spec["id"]] = spec
        reviewed.add(section)
    # Reviewed generated modules may declare reusable runtime policy fields.
    # Candidate files are intentionally outside this path and never affect sessions.
    module_dir = ROOT / "data" / "calculation_modules" / "approved"
    if module_dir.is_dir():
        for module_path in sorted(module_dir.glob("*.json")):
            module = json.loads(module_path.read_text(encoding="utf-8"))
            if module.get("review_status") != "approved_for_runtime":
                continue
            for spec in specs.values():
                section = {"division": spec["division"], "section_no": spec["section_no"]}
                if section not in module.get("sections", []):
                    continue
                known = {field["name"] for field in spec["inputs"]}
                spec["inputs"].extend(field for field in module.get("inputs", [])
                                      if field.get("name") not in known)
    return specs


@cache
def specs_by_section() -> dict[tuple[str, str], list[dict]]:
    sections: dict[tuple[str, str], list[dict]] = {}
    for spec in load_specs().values():
        sections.setdefault((spec["division"], spec["section_no"]), []).append(spec)
    return sections
