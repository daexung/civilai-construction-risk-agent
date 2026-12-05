"""v3 루프 결과 → 채팅 화면 형식 변환."""
from backend.agent.v3 import consult as c


class FakeEngine:
    versions = {"release_id": "r", "chunk_set_id": "cs"}

    def source_of(self, cid, role, picked):
        texts = {q["text"] for q in picked.get(cid, [])}
        return {"id": cid, "lines": [{"n": 1, "text": "D13mm이하", "selected": "D13mm이하" in texts},
                                     {"n": 2, "text": "기타", "selected": False}]}


def out(status, **kw):
    return {"status": status, "headline": "못 써요.", "verdict": "no", "text": "D16은 못 써요.", "ask": "",
            "values": [{"value": "13", "source": "C1.1", "chunk_id": "t1", "line": 1}],
            "cites": [{"chunk_id": "t1", "line": 1, "text": "D13mm이하"}], **kw}


def test_answered_shows_answer_and_marks_cited_line():
    k = c.to_knowledge(out("answered"), FakeEngine())
    assert (k["status"], k["answer_status"], k["answer"]) == ("supported", "confirmed", "D16은 못 써요.")
    assert [ln["cited"] for ln in k["sources"][0]["lines"]] == [True, False]
    assert k["versions"]["policy"] == "v3-loop"
    assert (k["headline"], k["verdict"], k["sources"][0]["role"]) == ("못 써요.", "no", "basis")
    assert [ln["values"] for ln in k["sources"][0]["lines"]] == [["13"], []]   # 쓴 숫자가 어느 줄의 것인지


def test_alternative_source_is_marked_and_listed_last():
    o = out("answered", alternatives=["t1"])
    o["cites"].append({"chunk_id": "t0", "line": 1, "text": "D13mm이하"})
    k = c.to_knowledge(o, FakeEngine())
    assert [(s["id"], s["role"]) for s in k["sources"]] == [("t0", "basis"), ("t1", "alternative")]


def test_other_states():
    assert c.to_knowledge(out("out_of_scope"), FakeEngine())["sources"] == []
    k = c.to_knowledge(out("incomplete"), FakeEngine())
    assert k["answer_status"] == "source_check_needed" and k["sources"] and "원문" in k["answer"]
    assert (k["headline"], k["verdict"]) == ("", "none")   # 검사 못 넘은 답의 결론은 보이지 않는다
    k = c.to_knowledge(out("need_condition", ask="벽 두께가 어떻게 되나요?"), FakeEngine())
    assert k["answer_status"] == "condition_unconfirmed" and k["confirmations"][0]["text"].startswith("벽 두께")
