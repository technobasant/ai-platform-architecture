"""canary.py scored against a stubbed guard."""

import asyncio
import json

import httpx
from sql_guard import canary
from sqlgen.common import result_hash

TYPES = ["bigint", "varchar"]
ROWS = [[2, "b"], [1, "a"]]


def rec(i, ordered=False):
    return {
        "id": f"r{i}",
        "schema": "tpch",
        "template_id": f"t{i}",
        "difficulty": "easy",
        "tables_used": ["orders"],
        "question": f"question {i}",
        "gold_ordered": ordered,
        "gold_result_hash": result_hash(TYPES, ROWS, ordered),
    }


def guard(behaviour):
    """behaviour: question -> 'right' | 'wrong' | 'rejected' | 'down'"""

    def handler(request):
        what = behaviour[json.loads(request.content)["question"]]
        if what == "down":
            return httpx.Response(503, json={"outcome": "model_error"})
        if what == "rejected":
            return httpx.Response(
                422,
                json={
                    "outcome": "rejected:not_select",
                    "tables": ["orders"],
                    "rejection": {"reason": "not_select"},
                },
            )
        rows = ROWS if what == "right" else [[9, "z"]]
        return httpx.Response(
            200,
            json={
                "outcome": "ok",
                "columns": [{"name": "a", "type": "bigint"}, {"name": "b", "type": "varchar"}],
                "rows": rows,
                "tables": ["orders"],
                "timings_ms": {},
                "tokens": {},
                "sql": "SELECT 1",
            },
        )

    return handler


def run(behaviour, recs):
    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(guard(behaviour))) as c:
            return await canary.run_once(c, "http://guard", recs)

    return asyncio.run(go())


def test_scores_correct_and_valid_ratios():
    recs = [rec(i) for i in range(4)]
    s = run(
        {"question 0": "right", "question 1": "wrong", "question 2": "rejected", "question 3": "down"}, recs
    )
    assert s["n"] == 4 and s["correct_ratio"] == 0.25 and s["valid_ratio"] == 0.5
    assert s["outcomes"]["ok"] == 2 and [w["id"] for w in s["wrong"]] == ["r1", "r2", "r3"]
    allright = run({f"question {i}": "right" for i in range(4)}, recs)
    assert allright["correct_ratio"] == 1.0 and allright["valid_ratio"] == 1.0 and allright["wrong"] == []


def test_metrics_are_set_from_a_run():
    m = canary.CanaryMetrics()
    m.record({"n": 20, "valid_ratio": 0.95, "correct_ratio": 0.6, "duration_s": 12.5})
    g = m.registry.get_sample_value
    assert g("sqlguard_canary_correct_ratio") == 0.6 and g("sqlguard_canary_valid_ratio") == 0.95
    assert g("sqlguard_canary_run_duration_seconds") == 12.5 and g("sqlguard_canary_questions") == 20
    assert g("sqlguard_canary_last_run_timestamp_seconds") > 1.7e9 and g("sqlguard_canary_runs_total") == 1


def test_sample_is_fixed_by_the_seed(tmp_path):
    p = tmp_path / "gold.jsonl"
    p.write_text("\n".join(json.dumps(rec(i)) for i in range(50)))
    a, b = canary.load_gold(str(p), 20, 0), canary.load_gold(str(p), 20, 0)
    assert [r["id"] for r in a] == [r["id"] for r in b] and len(a) == 20 and len({r["id"] for r in a}) == 20
    assert [r["id"] for r in canary.load_gold(str(p), 20, 1)] != [r["id"] for r in a]


def test_default_gold_file_has_what_the_canary_needs():
    recs = canary.load_gold(canary.DEFAULT_GOLD, 20, 0)
    assert len(recs) == 20 and all(r["gold_result_hash"] for r in recs)


def test_once_prints_a_json_summary_and_sends_the_token(tmp_path, monkeypatch, capsys):
    p = tmp_path / "gold.jsonl"
    p.write_text("\n".join(json.dumps(rec(i)) for i in range(3)))
    seen = []

    def handler(request):
        seen.append(request.headers.get("authorization"))
        return guard({f"question {i}": "right" for i in range(3)})(request)

    monkeypatch.setenv("SQLGUARD_CANARY_TOKEN", "tok")
    real = canary._client
    monkeypatch.setattr(
        canary,
        "_client",
        lambda t: httpx.AsyncClient(transport=httpx.MockTransport(handler), headers=real(t).headers),
    )
    assert canary.main(["--once", "--gold", str(p), "--n", "3", "--url", "http://guard"]) == 0
    j = json.loads(capsys.readouterr().out)
    assert j["n"] == 3 and j["correct_ratio"] == 1.0 and j["valid_ratio"] == 1.0 and j["seed"] == 0
    assert set(seen) == {"Bearer tok"} and "tok" not in json.dumps(j)
