from collector.buffer import Buffer


def test_buffer_persists_and_acks(tmp_path):
    p = str(tmp_path / "b.db")
    b = Buffer(p)
    b.put_many("logs", [{"n": i} for i in range(5)])
    b.put("metrics", {"m": 1})
    assert b.depth() == 6
    rows = b.peek(3)
    assert [r[2]["n"] for r in rows] == [0, 1, 2]
    b.ack([r[0] for r in rows])
    b.close()
    b2 = Buffer(p)  # survives restart
    assert b2.depth() == 3
    assert [r[1] for r in b2.peek(10)] == ["logs", "logs", "metrics"]


def test_buffer_overflow_drops_oldest_logs(tmp_path):
    b = Buffer(str(tmp_path / "b.db"), max_rows=10)
    b.put("metrics", {"keep": True})
    b.put_many("logs", [{"n": i} for i in range(15)])
    assert b.depth() == 10 and b.dropped == 6
    rows = b.peek(100)
    assert rows[0][1] == "metrics" and rows[1][2]["n"] == 6
