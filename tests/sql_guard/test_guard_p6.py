"""Pipeline p6 (3 retrieved examples + repair turns), the model_info metric and the new config fields."""

import json
import logging
import re

import pytest
from eval import pipeline as ev
from eval.run_baseline import load as eval_load
from fastapi.testclient import TestClient
from sql_guard.app import create_app
from sql_guard.config import Config
from sql_guard.p6 import P6Prompts
from sqlgen.common import DATA, load_ddl, render_ddl
from sqlgen.prompt import NO_SQL_REPAIR, repair_messages
from sqlgen.shots import load_pool
from test_app import FakeLlm, FakeTrino, ask, metric

GOOD = "```sql\nSELECT COUNT(*) FROM orders\n```"
BAD_COL = ("COLUMN_NOT_FOUND", "line 1:8: Column 'o_totl' cannot be resolved")


@pytest.fixture(scope="module")
def pool():
    return load_pool("data/v3/train.jsonl")


@pytest.fixture(scope="module")
def small_pool(pool):
    return pool[::25]


def p6_client(small_pool, llm=None, trino=None, **cfg):
    cfg.setdefault("pipeline", "p6")
    app = create_app(
        Config(**cfg), llm=llm or FakeLlm(), trino=trino or FakeTrino(), ddl=load_ddl(), retrieval=small_pool
    )
    return TestClient(app), app


def explain_fails(times=None):
    from sql_guard.clients import TrinoError

    return FakeTrino(fail_on=("EXPLAIN", TrinoError(*BAD_COL)), fail_times=times)


def test_new_config_fields_from_env(monkeypatch):
    d = Config()
    assert (d.pipeline, d.backend, d.max_repairs, d.rate_per_min, d.tokens_file, d.effort) == (
        "single",
        "llama",
        3,
        0.0,
        "",
        "high",
    )
    assert d.retrieval_file == "data/v3/train.jsonl" and d.llm_max_tokens == 512
    for k, v in {
        "PIPELINE": "p6",
        "BACKEND": "anthropic",
        "MAX_REPAIRS": "2",
        "RETRIEVAL_FILE": "/x.jsonl",
        "EFFORT": "medium",
        "MODEL_SHA256": "ab" * 32,
        "TOKENS_FILE": "/t",
        "RATE_PER_MIN": "30",
        "CONTEXT_TOKENS": "4096",
        "MODEL_NAME": "claude-haiku-5-5",
    }.items():
        monkeypatch.setenv("SQLGUARD_" + k, v)
    c = Config.from_env()
    assert (c.pipeline, c.backend, c.max_repairs, c.retrieval_file, c.effort) == (
        "p6",
        "anthropic",
        2,
        "/x.jsonl",
        "medium",
    )
    assert (c.model_sha256, c.tokens_file, c.rate_per_min, c.context_tokens) == ("ab" * 32, "/t", 30.0, 4096)
    assert c.llm_max_tokens == 16000  # hosted default: thinking tokens count against max_tokens
    monkeypatch.setenv("SQLGUARD_LLM_MAX_TOKENS", "1024")
    assert Config.from_env().llm_max_tokens == 1024


def test_invalid_backend_and_pipeline_fail_at_startup():
    with pytest.raises(ValueError, match="SQLGUARD_PIPELINE"):
        create_app(Config(pipeline="p7"), llm=FakeLlm(), trino=FakeTrino(), ddl=load_ddl())
    with pytest.raises(ValueError, match="SQLGUARD_BACKEND"):
        create_app(Config(backend="openai"), llm=FakeLlm(), trino=FakeTrino(), ddl=load_ddl())
    with pytest.raises(
        ValueError, match="SQLGUARD_MODEL_NAME"
    ):  # the llama default name is not a hosted model
        create_app(Config(backend="anthropic"), trino=FakeTrino(), ddl=load_ddl())


def test_single_pipeline_is_unchanged_and_reports_repairs_used():
    app = create_app(Config(), llm=FakeLlm(), trino=explain_fails(1), ddl=load_ddl())
    c = TestClient(app)
    j = ask(c).json()
    assert j["outcome"] == "ok" and j["retried"] is True and j["repairs_used"] == 1
    assert set(j["timings_ms"]) == {
        "retrieve",
        "generate",
        "validate",
        "explain",
        "execute",
        "retry_generate",
        "total",
    }
    assert (
        ask(TestClient(create_app(Config(), llm=FakeLlm(), trino=FakeTrino(), ddl=load_ddl()))).json()[
            "repairs_used"
        ]
        == 0
    )


def test_p6_first_turn_is_the_evaluation_first_turn(pool):
    """Same functions, same pool: the guard's first turn equals eval.pipeline.first_turn_messages for the same record."""
    ddl = load_ddl()
    prompts = P6Prompts(ddl, "data/v3/train.jsonl")
    assert prompts.train == eval_load("v3/train")  # the file P6 retrieved from
    eval_index = ev.build_index(eval_load("v3/train"))
    gold = [json.loads(ln) for ln in open(DATA / "fresh5" / "test.jsonl")][::60][:5]
    assert len(gold) == 5
    for rec in gold:
        as_guard = {**rec, "id": None, "template_id": None}  # nothing in the pool is the question
        want, want_ids = ev.first_turn_messages(as_guard, 3, eval_load("v3/train"), eval_index, ddl)
        got, got_rec, got_ids = prompts.first_turn(rec["schema"], rec["question"], rec["ddl"])
        assert got == want and got_ids == want_ids and got_rec["ddl"] == rec["ddl"]
        assert [m["role"] for m in got] == ["system"] + ["user", "assistant"] * 3 + [
            "user"
        ]  # 3 retrieved examples
        assert len(set(got_ids)) == 3


def test_p6_repair_turns_are_the_evaluation_repair_turns(small_pool):
    ddl = load_ddl()
    prompts = P6Prompts(ddl, "x", train=small_pool)
    rec = prompts.record("tpch", "q", render_ddl(ddl, "tpch", ["orders"]))
    msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
    hint = ev.hint_names(BAD_COL[0], BAD_COL[1], rec, ddl)
    assert prompts.repair_after_explain(msgs, "reply", *BAD_COL, rec) == repair_messages(
        msgs, "reply", *BAD_COL, hint
    )
    assert prompts.repair_no_sql(msgs, "reply")[-1]["content"] == NO_SQL_REPAIR
    assert prompts.fits(msgs, 512, 0) and not prompts.fits(msgs, 512, 100)


def test_p6_sends_retrieved_examples_to_the_model(small_pool):
    llm = FakeLlm()
    c, _ = p6_client(small_pool, llm)
    j = ask(c).json()
    assert j["outcome"] == "ok" and j["repairs_used"] == 0 and j["retried"] is False
    msgs = llm.calls[0]
    assert len(msgs) == 8 and "orders" in msgs[-1]["content"] and "How many orders" in msgs[-1]["content"]


def test_p6_repairs_until_explain_passes(small_pool):
    llm = FakeLlm(
        replies=[
            "```sql\nSELECT COUNT(*) FROM orders\n```",
            "```sql\nSELECT COUNT(1) FROM orders\n```",
            "```sql\nSELECT COUNT(2) FROM orders\n```",
        ]
    )
    trino = explain_fails(2)
    c, _ = p6_client(small_pool, llm, trino)
    j = ask(c).json()
    assert j["outcome"] == "ok" and j["repairs_used"] == 2 and j["retried"] is True and len(llm.calls) == 3
    assert llm.calls[1][-2] == {
        "role": "assistant",
        "content": llm.replies[0],
    }  # the model sees its own reply
    assert "COLUMN_NOT_FOUND" in llm.calls[1][-1]["content"] and len(llm.calls[2]) == len(llm.calls[1]) + 2
    assert sum(1 for s in trino.sent if s[0].startswith("EXPLAIN")) == 3 and trino.sent[-1][0].startswith(
        "SELECT COUNT(2)"
    )
    assert metric(c, 'sqlguard_repair_turns_total{trigger="explain"}') == 2
    assert (
        metric(c, 'sqlguard_retries_total{outcome="fixed"}') == 1
        and metric(c, 'sqlguard_retries_total{outcome="failed"}') == 0
    )
    assert (
        'sqlguard_trino_errors_total{error="COLUMN_NOT_FOUND"}' not in c.get("/metrics").text
    )  # only a final error counts
    assert j["tokens"]["completion"] == 3 * 17


def test_p6_stops_at_max_repairs(small_pool):
    llm = FakeLlm()
    c, _ = p6_client(small_pool, llm, explain_fails(), max_repairs=2)
    j = ask(c).json()
    assert (
        j["outcome"] == "trino_error" and j["error"]["type"] == "COLUMN_NOT_FOUND" and j["repairs_used"] == 2
    )
    assert len(llm.calls) == 3
    assert metric(c, 'sqlguard_retries_total{outcome="failed"}') == 1
    assert metric(c, 'sqlguard_trino_errors_total{error="COLUMN_NOT_FOUND"}') == 1
    llm0 = FakeLlm()
    c0, _ = p6_client(small_pool, llm0, explain_fails(), max_repairs=0)
    assert ask(c0).json()["outcome"] == "trino_error" and len(llm0.calls) == 1


def test_p6_validates_every_candidate_before_explain(small_pool):
    llm = FakeLlm(replies=[GOOD, "```sql\nDELETE FROM orders\n```"])
    trino = explain_fails(1)
    c, _ = p6_client(small_pool, llm, trino)
    j = ask(c).json()
    assert j["outcome"].startswith("rejected:") and j["repairs_used"] == 1 and len(llm.calls) == 2
    assert len(trino.sent) == 1 and trino.sent[0][0].startswith(
        "EXPLAIN"
    )  # the rejected repair never reached Trino
    assert metric(c, 'sqlguard_retries_total{outcome="failed"}') == 1


def test_p6_asks_again_when_the_reply_has_no_sql(small_pool):
    llm = FakeLlm(replies=["I cannot answer that.", GOOD])
    c, _ = p6_client(small_pool, llm)
    j = ask(c).json()
    assert j["outcome"] == "ok" and j["repairs_used"] == 1 and llm.calls[1][-1]["content"] == NO_SQL_REPAIR
    assert metric(c, 'sqlguard_repair_turns_total{trigger="no_sql"}') == 1
    c2, _ = p6_client(small_pool, FakeLlm(reply="no sql here"), max_repairs=1)
    assert ask(c2).json()["outcome"] == "rejected:no_sql"


def test_p6_does_not_repair_when_the_next_turn_would_not_fit(small_pool):
    llm = FakeLlm()
    c, _ = p6_client(small_pool, llm, explain_fails(), context_tokens=1)
    j = ask(c).json()
    assert j["outcome"] == "trino_error" and j["repairs_used"] == 0 and len(llm.calls) == 1


def test_model_info_metric_and_log_fields(small_pool):
    seen = []

    class Grab(logging.Handler):
        def emit(self, record):
            seen.append(json.loads(record.getMessage()))

    h = Grab()
    logging.getLogger("sqlguard").addHandler(h)
    try:
        c, _ = p6_client(small_pool, model_name="qwen3.5-4b-v6", model_sha256="ab" * 32)
        ask(c)
    finally:
        logging.getLogger("sqlguard").removeHandler(h)
    line = next(ln for ln in c.get("/metrics").text.splitlines() if ln.startswith("sqlguard_model_info{"))
    for part in (
        'backend="llama"',
        'model="qwen3.5-4b-v6"',
        f'model_sha256="{"ab" * 32}"',
        'pipeline="p6"',
        'prompt_mode="retrieved3"',
    ):
        assert part in line
    assert line.endswith(" 1.0")
    assert (
        seen[0]["model"] == "qwen3.5-4b-v6"
        and seen[0]["model_sha256"] == "ab" * 32
        and seen[0]["pipeline"] == "p6"
    )
    assert seen[0]["repairs_used"] == 0 and seen[0]["principal"] == "anonymous"
    plain = TestClient(create_app(Config(), llm=FakeLlm(), trino=FakeTrino(), ddl=load_ddl()))
    assert re.search(
        r'model_sha256="unset".*pipeline="single".*prompt_mode="zero"',
        plain.get("/metrics").text.split("sqlguard_model_info{")[1],
    )
