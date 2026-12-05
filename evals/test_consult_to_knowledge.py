"""v3 루프 결과 → 채팅 화면 형식 변환."""
from backend.agent.v3 import consult as c


class FakeEngine:
    versions = {"release_id": "r", "chunk_set_id": "cs"}

    def source_of(self, cid, role, picked):
        texts = {q["text"] for q in picked.get(cid, [])}
        return {"id": cid, "lines": [{"n": 1, "text": "D13mm이하", "selected": "D13mm이하" in texts},
                                     {"n": 2, "text": "기타", "selected": False}]}


def out(status, **kw):
    return {"status": status, "text": "D16은 못 써요.", "ask": "", "values": [],
            "cites": [{"chunk_id": "t1", "line": 1, "text": "D13mm이하"}], **kw}


def test_answered_shows_answer_and_marks_cited_line():
    k = c.to_knowledge(out("answered"), FakeEngine())
    assert (k["status"], k["answer_status"], k["answer"]) == ("supported", "confirmed", "D16은 못 써요.")
    assert [ln["cited"] for ln in k["sources"][0]["lines"]] == [True, False]
    assert k["versions"]["policy"] == "v3-loop"


def test_other_states():
    assert c.to_knowledge(out("out_of_scope"), FakeEngine())["sources"] == []
    k = c.to_knowledge(out("incomplete"), FakeEngine())
    assert k["answer_status"] == "source_check_needed" and k["sources"] and "원문" in k["answer"]
    k = c.to_knowledge(out("need_condition", ask="벽 두께가 어떻게 되나요?"), FakeEngine())
    assert k["answer_status"] == "condition_unconfirmed" and k["confirmations"][0]["text"].startswith("벽 두께")
