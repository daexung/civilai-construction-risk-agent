"""v3 상담 도구 루프: 계산·답 검사·루프 흐름(모델·DB 없이)."""
import threading
from fractions import Fraction

import pytest

from backend.agent.v3 import consult as c


def test_calc_is_exact_and_rejects_code():
    assert c.calc("1,000/75*0.3") == Fraction(4)
    assert c.show(c.calc("10/3")) == "3.33333"
    with pytest.raises(ValueError):
        c.calc("__import__('os')")


LINES = {"C1.1": "앵커 D13mm이하 | 보통인부 0.05 인", "C1.2": "기초앵커 설치 기준"}


def ans(**kw):
    return {"status": "answered", "text": "D16은 범위 밖이에요.", "cites": ["C1.1"], "values": [], **kw}


def test_check_passes_numbers_from_question_cites_and_calcs():
    assert c.check(ans(), "D16 앵커 써도 되나요?", LINES, {}) == []
    a = ans(text="보통인부 0.05인, 총 2인이에요.", values=[{"value": "0.05", "source": "C1.1"}, {"value": "2", "source": "K1"}])
    assert c.check(a, "질문", LINES, {"K1": Fraction(2)}) == []


def test_check_allows_rounding_section_numbers_and_question_values():
    a = ans(text="4-3-2 기준으로 D16이면 약 1.34인이에요.", cites=["C1.1", "K1"],
            values=[{"value": "1.34", "source": "K1"}, {"value": "D16", "source": "질문"}])
    assert c.check(a, "D16 앵커?", LINES, {"K1": Fraction(134228, 100000)}, ("건축부문 4-3-2 기초앵커",)) == []
    assert c.check(ans(text="약 1.4인"), "q", LINES, {"K1": Fraction(134228, 100000)})   # 반올림이 틀림


def test_check_catches_made_up_numbers_and_bad_cites():
    assert any("없는 숫자" in e for e in c.check(ans(text="0.07인이에요."), "q", LINES, {}))
    assert any("없는 숫자" in e for e in c.check(ans(headline="0.07인이에요."), "q", LINES, {}))  # 결론 줄도 검사
    assert any("C1.1에 없어요" in e for e in c.check(ans(values=[{"value": "0.07", "source": "C1.1"}]), "q", LINES, {}))
    assert any("보여 준 적 없는" in e for e in c.check(ans(cites=["C9.1"]), "q", LINES, {}))
    assert any("보여 준 적 없는" in e for e in c.check(ans(cites=["C9"]), "q", LINES, {}))
    assert c.check(ans(cites=["C1"]), "D16?", LINES, {}) == []   # 후보 번호만 적으면 그 후보의 모든 줄
    assert any("근거 줄" in e for e in c.check(ans(cites=[]), "q", LINES, {}))
    assert c.check(ans(status="not_found", cites=[], text="찾지 못했어요."), "q", LINES, {}) == []


class FakeEngine:
    """검색하면 조각 하나를 돌려주는 가짜 지식 엔진."""
    def __init__(self):
        store = type("S", (), {})()
        store.chunk = {"t1": {"kind": "table", "section_id": "s", "status": "ok"}}
        store.lines = lambda cid: [{"n": 1, "text": LINES["C1.1"]}]
        store.frame = lambda cid: []
        self.vs = type("V", (), {"store": store, "sel": type("Sel", (), {"sec": {"s": {"number": "4-3-2", "title": "기초앵커"}}})()})()
        self.rt = type("R", (), {"search": lambda self, q, mode: {"fused": [{"chunk_id": "t1"}]}})()
        self.lock = threading.RLock()


def test_loop_retries_after_check_then_answers():
    replies = iter([
        {"actions": [{"tool": "calc", "arg": "2*3"}]},
        {"actions": [], "answer": ans(text="7인이에요.")},               # 검사에 걸림(없는 숫자)
        {"actions": [], "answer": ans(text="6인이에요.", values=[{"value": "6", "source": "K1"}])},
    ])
    prompts = []
    out = c.ask("앵커 몇 인?", FakeEngine(), call=lambda p, s: prompts.append(p) or next(replies))
    assert out["status"] == "answered" and out["calls"] == 3 and out["calcs"] == {"K1": "6"}
    assert "C1.1" in prompts[0] and "고칠 점" in prompts[2]
    assert out["cites"][0]["chunk_id"] == "t1"


def test_loop_stops_at_budget_as_incomplete():
    out = c.ask("q", FakeEngine(), call=lambda p, s: {"actions": [], "answer": ans(text="9인")})
    assert out["status"] == "incomplete" and out["calls"] == c.MAX_CALLS and out["errors"]
