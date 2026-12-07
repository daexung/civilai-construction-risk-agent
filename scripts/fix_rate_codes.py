"""계산 명세의 crew.rate_codes(직종 → 노임 직종번호)를 노임단가 표와 맞춘다.

AI 초안 명세에 다른 직종 번호가 들어간 경우가 있다(예: 내장공 → 1014 보링공).
계산기는 번호가 가리키는 직종 이름이 다르면 그 직종을 '미산정'으로 남기므로, 견적이 조용히 싸게 나온다.
여기서는 직종 이름으로 올바른 번호를 찾아 바꾼다. 노임단가 표에 없는 직종은 빈 값으로 둔다(이름으로 찾다가 없으면 미산정).
파일의 rate_codes 블록 글자만 바꾸고 나머지는 그대로 둔다.

실행: python scripts/fix_rate_codes.py [--check]
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RATES = ROOT / "data/rates/labor_rates.json"
SPEC_DIRS = [ROOT / "data/drafts/specs", ROOT / "backend/agent/rules/specs"]
BLOCK = re.compile(r'"rate_codes":\s*\{[^{}]*\}')
PAIR = re.compile(r'("(?P<name>[^"]+)":\s*)(?P<code>"[^"]*"|null)')


def name_to_code() -> dict[str, str]:
    versions = json.loads(RATES.read_text(encoding="utf-8"))["versions"]
    mapping: dict[str, str] = {}
    for version in versions:
        for code, rate in version["rates"].items():
            if mapping.setdefault(rate["name"], code) != code:
                raise SystemExit(f"직종 번호가 판마다 다름: {rate['name']}")
    return mapping


def fix_text(text: str, codes: dict[str, str]) -> tuple[str, list[tuple[str, str, str]]]:
    changes = []

    def fix_pair(match: re.Match) -> str:
        name, old = match["name"], json.loads(match["code"]) or ""
        new = codes.get(name, "")
        if old == new or (old == "" and new == ""):
            return match.group(0)
        if old == "" and new:  # 빈 번호는 계산기가 이름으로 찾는다. 바꿀 필요 없음.
            return match.group(0)
        changes.append((name, old, new))
        return f'{match.group(1)}"{new}"'

    fixed = BLOCK.sub(lambda block: PAIR.sub(fix_pair, block.group(0)), text)
    return fixed, changes


def main(argv: list[str]) -> int:
    codes = name_to_code()
    total = 0
    for base in SPEC_DIRS:
        for path in sorted(base.rglob("*.json")):
            text = path.read_text(encoding="utf-8")
            fixed, changes = fix_text(text, codes)
            if not changes:
                continue
            json.loads(fixed)  # 깨지지 않았는지
            total += len(changes)
            print(path.relative_to(ROOT), ", ".join(f"{n}: {o} → {n2 or '(빈 값)'}" for n, o, n2 in changes))
            if "--check" not in argv:
                path.write_text(fixed, encoding="utf-8")
    print(f"바꾼 번호 {total}개" + (" (확인만)" if "--check" in argv else ""))
    return 1 if total and "--check" in argv else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
