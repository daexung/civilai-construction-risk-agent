"""Reader.q는 같은 질의를 DB에 한 번만 보내고, 호출부가 결과를 고쳐도 기억한 값은 그대로다."""
from backend.knowledge import evidence as ev


class FakeConn:
    def __init__(self):
        self.calls = 0

    def execute(self, sql, args):
        self.calls += 1
        rows = [({'k': 1},)]
        return type('Cur', (), {'fetchall': lambda self: rows})()


def test_same_query_hits_db_once_and_stays_unchanged():
    reader = ev.Reader.__new__(ev.Reader)
    reader.c, reader._memo = FakeConn(), {}
    first = reader.q('select data from t where id=%s', 1)
    first[0][0]['k'] = 99
    assert reader.q('select data from t where id=%s', 1) == [({'k': 1},)]
    reader.q('select data from t where id=%s', 2)
    assert reader.c.calls == 2
