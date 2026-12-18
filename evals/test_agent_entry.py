"""AGENT_LOOP 입구: 새 질문은 에이전트가 먼저 읽고, 견적이면 기존 흐름에 넘기고, 진행 중인 견적은 건드리지 않는다."""
import pytest

from backend.agent.estimate import dialogue as d
from backend.agent.v3 import consult
from backend.knowledge import runtime


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("AGENT_LOOP", "on")
    monkeypatch.delenv("ROUTER_V2", raising=False)
    monkeypatch.setattr(runtime, "enabled", lambda: True)
    env.asked, env.seen = [], []

    env.answer = "흐름"

    def fake_ask(message, **kw):
        env.asked.append((message, kw.get("allow_estimate", True)))
        return {"status": env.status if kw.get("allow_estimate", True) else "answered", "calls": 1}

    def fake_inner(state, request, generate=None, clock=None):
        route = d._route(request.get("message", ""), None)
        env.seen.append(route)
        answer = env.answer if route == "estimate" else "상담 답"
        return {**(state or d.new_dialogue()), "turn": {"answer": answer, "trace": []}}

    monkeypatch.setattr(consult, "ask", fake_ask)
    monkeypatch.setattr(d, "_run_turn", fake_inner)
    return env


def test_agent_decides_instead_of_keywords(env):
    env.status = "answered"
    out = d.run_turn(None, {"message": "앵커볼트 D16 설치 기준 알려줘"})  # 낱말 규칙은 out_of_scope
    assert env.asked == [("앵커볼트 D16 설치 기준 알려줘", True)] and env.seen == ["qa"]
    assert out["turn"]["trace"][0] == {"tool": "agent_entry", "label": "qa", "calls": 1}


def test_estimate_is_handed_to_estimate_flow(env):
    env.status = "estimate"
    d.run_turn(None, {"message": "자동문 3개소 설치하면 얼마야"})
    assert env.seen == ["estimate"]
    assert d._V2_LABEL.get() is None  # 턴이 끝나면 판단을 지운다


def test_estimate_without_work_falls_back_to_consult(env):
    env.status, env.answer = "estimate", d.NO_WORK_ANSWER  # 견적 흐름이 작업을 못 찾아 안내 문구로 끝난 경우
    out = d.run_turn(None, {"message": "날씨와 공사비의 상관관계가 있나요?"})
    assert env.asked == [("날씨와 공사비의 상관관계가 있나요?", True), ("날씨와 공사비의 상관관계가 있나요?", False)]
    assert env.seen == ["estimate", "qa"] and out["turn"]["answer"] == "상담 답"
    assert [t["label"] for t in out["turn"]["trace"][:2]] == ["estimate", "qa"]


def test_started_estimate_does_not_fall_back(env):
    env.status = "estimate"
    d.run_turn(None, {"message": "자동문 3개소 설치하면 얼마야"})
    assert len(env.asked) == 1 and env.seen == ["estimate"]


def test_in_progress_estimate_and_cards_skip_agent(env):
    env.status = "answered"
    d.run_turn({**d.new_dialogue(), "session": {"x": 1}}, {"message": "높이 6m로 바꿔줘"})
    d.run_turn(None, {"answers": {"a": "1"}})
    d.run_turn(None, {"message": "q", "mode": "quick"})
    assert env.asked == []


def test_switch_off_keeps_old_entrance(env, monkeypatch):
    monkeypatch.setenv("AGENT_LOOP", "off")
    d.run_turn(None, {"message": "앵커볼트 D16 설치 기준 알려줘"})
    assert env.asked == []


def test_work_log_counts_real_tool_use():
    steps = [{"call": 1, "actions": [{"tool": "search"}, {"tool": "read_section"}]},
             {"call": 2, "actions": [{"tool": "calc"}]},
             {"call": 3, "answer": "answered", "errors": ["줄 없음"]},
             {"call": 4, "answer": "answered", "errors": []}]
    assert consult.work_log({"status": "answered", "steps": steps, "errors": []}) == {
        "searches": 2, "reads": 1, "calcs": 1, "rewrites": 1, "passed": True}
    assert consult.work_log({"status": "incomplete", "steps": [], "errors": ["x"]})["passed"] is False


def test_check_skips_estimate_handoff():
    assert consult.check({"status": "estimate", "text": "자동문 설치 견적", "cites": [], "values": []}, "q", {}, {}) == []
