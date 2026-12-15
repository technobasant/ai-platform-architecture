import asyncio

import httpx
from sql_guard import loadtest
from sqlgen.common import result_hash


def test_percentiles():
    xs = list(range(1, 101))
    assert loadtest.pct(xs, 50) == 50.5 and loadtest.pct(xs, 100) == 100 and loadtest.pct([7], 99) == 7
    assert loadtest.pct([], 50) is None


def test_sample_is_deterministic_and_cycles():
    recs = [{"id": i} for i in range(10)]
    a, _ = loadtest.sample(recs, 4, 0)
    assert a == loadtest.sample(recs, 4, 0)[0] and len({r["id"] for r in a}) == 4
    assert len(loadtest.sample(recs, 25, 0)[0]) == 25


def test_one_scores_against_gold_hash():
    cols, rows = [{"name": "n", "type": "bigint"}, {"name": "s", "type": "varchar"}], [[2, "b"], [1, "a"]]
    gold = result_hash(["bigint", "varchar"], rows, False)
    rec = {
        "id": "x",
        "schema": "tpch",
        "difficulty": "easy",
        "question": "q",
        "tables_used": ["orders"],
        "gold_ordered": False,
        "gold_result_hash": gold,
    }

    def handler(request):
        body = {
            "outcome": "ok",
            "columns": cols,
            "rows": rows[::-1],
            "timings_ms": {"generate": 5.0, "total": 9.0},
            "tables": ["orders", "nation"],
            "tokens": {"prompt": 10, "completion": 4},
            "sql": "SELECT 1",
            "row_count": 2,
            "truncated": False,
        }
        return httpx.Response(200, json=body)

    async def go(rec):
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            return await loadtest.one(c, "http://guard", rec, 10000)

    row = asyncio.run(go(rec))
    assert row["correct"] is True and row["retrieval_hit"] is True and row["outcome"] == "ok"
    ordered = dict(rec, gold_ordered=True, gold_result_hash=result_hash(["bigint", "varchar"], rows, True))
    # the guard returns the rows reversed, which no longer matches an ordered gold
    assert asyncio.run(go(ordered))["correct"] is False
    s = loadtest.summarize_level("t", 1, [row], 2.0, {})
    assert s["exec_accuracy"] == 1.0 and s["throughput_rps"] == 0.5
