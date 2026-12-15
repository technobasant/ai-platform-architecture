"""End-to-end guard behaviour with the model and Trino replaced by fakes. No server needed."""

import hashlib
import json
import logging

import pytest
from fastapi.testclient import TestClient
from sql_guard.app import create_app
from sql_guard.clients import Completion, ModelError, TrinoError, TrinoResult, TrinoTimeout
from sql_guard.config import Config
from sqlgen.common import DATA, load_ddl, render_ddl
from sqlgen.prompt import RULES, SYSTEM, SYSTEM_RULES, few_shot_rules, zero_shot
from sqlgen.shots import pick_shots


class FakeLlm:
    """replies: successive replies by call number (the last one repeats); error: raised on every call, or on calls
    from number error_from (0-based) on."""

    def __init__(
        self,
        reply="```sql\nSELECT COUNT(*) FROM orders\n```",
        error=None,
        healthy=True,
        replies=None,
        error_from=0,
    ):
        self.reply, self.error, self._healthy, self.calls = reply, error, healthy, []
        self.replies, self.error_from = replies, error_from

    async def complete(self, messages):
        self.calls.append(messages)
        if self.error and len(self.calls) > self.error_from:
            raise self.error
        reply = self.replies[min(len(self.calls), len(self.replies)) - 1] if self.replies else self.reply
        return Completion(reply, 17, 400, "stop")

    async def healthy(self):
        return self._healthy


class FakeTrino:
    """fail_on=(sql prefix, exception): matching statements raise it; with fail_times only the first n matches do."""

    def __init__(self, fail_on=None, reachable=True, rows=None, fail_times=None):
        self.fail_on, self._reachable, self.rows, self.sent = fail_on, reachable, rows, []
        self.fail_times, self.failed = fail_times, 0

    async def run(self, sql, catalog, schema, timeout_s, max_rows=None):
        self.sent.append((sql, catalog, schema, timeout_s, max_rows))
        if (
            self.fail_on
            and sql.startswith(self.fail_on[0])
            and (self.fail_times is None or self.failed < self.fail_times)
        ):
            self.failed += 1
            raise self.fail_on[1]
        if sql.startswith("EXPLAIN"):
            return TrinoResult(["Query Plan"], ["varchar"], [["plan"]])
        rows = self.rows if self.rows is not None else [[1500]]
        return TrinoResult(["_col0"], ["bigint"], rows)

    async def reachable(self):
        return self._reachable


def client(llm=None, trino=None, shots=None, **cfg):
    app = create_app(
        Config(**cfg), llm=llm or FakeLlm(), trino=trino or FakeTrino(), ddl=load_ddl(), shots=shots
    )
    return TestClient(app), app


def ask(c, q="How many orders are there?", schema="tpch", **kw):
    return c.post("/v1/query", json={"question": q, "schema": schema, **kw})


def metric(c, line_prefix):
    for line in c.get("/metrics").text.splitlines():
        if line.startswith(line_prefix):
            return float(line.rsplit(" ", 1)[1])
    raise AssertionError(line_prefix)


def test_happy_path_and_response_shape():
    llm, trino = FakeLlm(), FakeTrino()
    c, _ = client(llm, trino)
    r = ask(c)
    j = r.json()
    assert r.status_code == 200 and j["outcome"] == "ok" and j["retried"] is False
    assert j["rows"] == [[1500]] and j["row_count"] == 1 and j["truncated"] is False
    assert j["sql"] == "SELECT COUNT(*) FROM orders LIMIT 1000"
    assert set(j["timings_ms"]) == {"retrieve", "generate", "validate", "explain", "execute", "total"}
    assert j["tokens"] == {"prompt": 400, "completion": 17} and j["columns"] == [
        {"name": "_col0", "type": "bigint"}
    ]
    assert "orders" in j["tables"] and len(j["tables"]) == 5
    assert (
        trino.sent[0][0].startswith("EXPLAIN ")
        and trino.sent[1][0] == "SELECT COUNT(*) FROM orders LIMIT 1000"
    )
    assert trino.sent[1][1:3] == ("tpch", "tiny")
    prompt = llm.calls[0]
    assert prompt[0]["role"] == "system" and "CREATE TABLE orders" in prompt[1]["content"]


def test_max_rows_default_clamp_and_truncated_flag():
    c, _ = client(trino=FakeTrino(rows=[[i] for i in range(25)]))
    j = ask(c, max_rows=25).json()
    assert j["max_rows"] == 25 and j["truncated"] is True and j["sql"].endswith("LIMIT 25")
    assert ask(c, max_rows=10**9).json()["max_rows"] == 10000


@pytest.mark.parametrize(
    "reply,reason",
    [
        ("```sql\nDELETE FROM orders\n```", "not_select"),
        ("```sql\nSELECT 1; DROP TABLE orders\n```", "multiple_statements"),
        ("```sql\nSELECT * FROM system.runtime.queries\n```", "system_access"),
        ("```sql\nSELECT * FROM store_sales\n```", "unknown_table"),
        ("I do not know.", "no_sql"),
    ],
)
def test_rejections_never_reach_trino(reply, reason):
    trino = FakeTrino()
    c, _ = client(FakeLlm(reply), trino)
    r = ask(c)
    j = r.json()
    assert (
        r.status_code == 422 and j["outcome"] == f"rejected:{reason}" and j["rejection"]["reason"] == reason
    )
    assert trino.sent == [] and j["rows"] == []
    assert metric(c, f'sqlguard_requests_total{{outcome="rejected:{reason}"}}') == 1.0


def test_model_error():
    c, _ = client(FakeLlm(error=ModelError("model server unreachable (ConnectError)")))
    r = ask(c)
    assert r.status_code == 502 and r.json()["outcome"] == "model_error"
    assert metric(c, 'sqlguard_requests_total{outcome="model_error"}') == 1.0


def test_trino_error_from_explain_skips_execution():
    """Default config retries once, so the EXPLAIN is sent twice; neither statement is ever executed."""
    trino = FakeTrino(
        fail_on=("EXPLAIN", TrinoError("COLUMN_NOT_FOUND", "line 1:8: Column 'x' cannot be resolved"))
    )
    c, _ = client(trino=trino)
    r = ask(c)
    j = r.json()
    assert r.status_code == 422 and j["outcome"] == "trino_error" and j["error"]["type"] == "COLUMN_NOT_FOUND"
    assert (
        len(trino.sent) == 2
        and all(x[0].startswith("EXPLAIN ") for x in trino.sent)
        and "execute" not in j["timings_ms"]
    )
    assert metric(c, 'sqlguard_trino_errors_total{error="COLUMN_NOT_FOUND"}') == 1.0


def test_access_denied_by_trino_is_reported_not_swallowed():
    c, _ = client(
        trino=FakeTrino(fail_on=("EXPLAIN", TrinoError("PERMISSION_DENIED", "Access Denied: Cannot select")))
    )
    assert ask(c).json()["error"]["type"] == "PERMISSION_DENIED"


def test_timeout():
    c, _ = client(trino=FakeTrino(fail_on=("SELECT", TrinoTimeout(30))))
    r = ask(c)
    assert r.status_code == 504 and r.json()["outcome"] == "timeout"
    assert metric(c, 'sqlguard_requests_total{outcome="timeout"}') == 1.0


def test_unexpected_exception_returns_no_stack_trace():
    class Boom(FakeLlm):
        async def complete(self, messages):
            raise RuntimeError("secret internal detail /srv/app/x.py line 3")

    c, _ = client(Boom())
    r = ask(c)
    assert r.status_code == 500 and "secret" not in r.text and "Traceback" not in r.text
    assert r.json()["outcome"] == "internal_error"


@pytest.mark.parametrize(
    "body",
    [
        {"question": "", "schema": "tpch"},
        {"question": "x", "schema": "other"},
        {"schema": "tpch"},
        {"question": "x", "schema": "tpch", "max_rows": 0},
        {"question": "x", "schema": "tpch", "extra": 1},
    ],
)
def test_bad_requests_are_422_with_outcome(body):
    c, _ = client()
    r = c.post("/v1/query", json=body)
    assert r.status_code == 422 and r.json()["outcome"] == "rejected:bad_request"


def test_question_too_long():
    c, _ = client(max_question_chars=20)
    r = ask(c, "x" * 21)
    assert r.status_code == 422 and r.json()["outcome"] == "rejected:bad_request"


def test_health_ready_metrics():
    c, _ = client()
    assert c.get("/healthz").json() == {"status": "ok"}
    assert c.get("/readyz").status_code == 200
    c2, _ = client(FakeLlm(healthy=False))
    assert c2.get("/readyz").status_code == 503 and c2.get("/readyz").json()["model"] is False
    c3, _ = client(trino=FakeTrino(reachable=False))
    j = c3.get("/readyz").json()
    assert c3.get("/readyz").status_code == 503 and j["trino"] is False and j["model"] is True
    ask(c)
    text = c.get("/metrics").text
    for name in (
        "sqlguard_requests_total",
        "sqlguard_stage_seconds_bucket",
        "sqlguard_completion_tokens_bucket",
        "sqlguard_request_seconds_bucket",
    ):
        assert name in text
    for stage in ("retrieve", "generate", "validate", "explain", "execute"):
        assert f'sqlguard_stage_seconds_count{{stage="{stage}"}} 1.0' in text
    assert metric(c, 'sqlguard_requests_total{outcome="ok"}') == 1.0
    assert metric(c, "sqlguard_completion_tokens_sum") == 17.0


# ---------- fix-and-retry after Trino rejects EXPLAIN ----------
BAD_COLUMN = TrinoError("COLUMN_NOT_FOUND", "line 1:8: Column 'x' cannot be resolved")
BAD_SQL = "```sql\nSELECT x FROM orders\n```"
GOOD_SQL = "```sql\nSELECT COUNT(*) FROM orders\n```"


def retries(c, outcome):
    return metric(c, f'sqlguard_retries_total{{outcome="{outcome}"}}')


def test_explain_error_is_fixed_by_one_retry():
    llm = FakeLlm(replies=[BAD_SQL, GOOD_SQL])
    trino = FakeTrino(fail_on=("EXPLAIN", BAD_COLUMN), fail_times=1)
    c, _ = client(llm, trino)
    r = ask(c)
    j = r.json()
    assert r.status_code == 200 and j["outcome"] == "ok" and j["retried"] is True
    assert j["sql"] == "SELECT COUNT(*) FROM orders LIMIT 1000" and j["rows"] == [[1500]]
    assert [x[0] for x in trino.sent] == [
        "EXPLAIN SELECT x FROM orders LIMIT 1000",
        "EXPLAIN SELECT COUNT(*) FROM orders LIMIT 1000",
        "SELECT COUNT(*) FROM orders LIMIT 1000",
    ]
    assert len(llm.calls) == 2
    first, second = llm.calls
    assert second[: len(first)] == first and len(second) == len(first) + 2
    assert second[-2] == {"role": "assistant", "content": BAD_SQL}
    assert second[-1]["role"] == "user" and "COLUMN_NOT_FOUND" in second[-1]["content"]
    assert "Column 'x' cannot be resolved" in second[-1]["content"]
    assert retries(c, "fixed") == 1.0 and retries(c, "failed") == 0.0
    assert {"retry_generate", "explain", "execute"} <= set(j["timings_ms"])
    # both model calls are in the token metrics; the body sums completions and reports the last prompt
    assert (
        metric(c, "sqlguard_completion_tokens_count") == 2.0
        and metric(c, "sqlguard_completion_tokens_sum") == 34.0
    )
    assert metric(c, "sqlguard_prompt_tokens_count") == 2.0
    assert j["tokens"] == {"prompt": 400, "completion": 34}
    assert metric(c, 'sqlguard_requests_total{outcome="ok"}') == 1.0
    assert (
        "sqlguard_trino_errors_total{" not in c.get("/metrics").text
    )  # the repaired error did not reach the client


def test_explain_error_twice_ends_as_trino_error_without_retrying_again():
    llm = FakeLlm(replies=[BAD_SQL, BAD_SQL])
    trino = FakeTrino(fail_on=("EXPLAIN", BAD_COLUMN))
    c, _ = client(llm, trino)
    r = ask(c)
    j = r.json()
    assert r.status_code == 422 and j["outcome"] == "trino_error" and j["retried"] is True
    assert j["error"] == {"type": "COLUMN_NOT_FOUND", "message": BAD_COLUMN.message}
    assert len(llm.calls) == 2 and len(trino.sent) == 2 and "execute" not in j["timings_ms"]
    assert retries(c, "failed") == 1.0 and retries(c, "fixed") == 0.0
    assert metric(c, 'sqlguard_trino_errors_total{error="COLUMN_NOT_FOUND"}') == 1.0
    assert metric(c, 'sqlguard_requests_total{outcome="trino_error"}') == 1.0


def test_retry_disabled_by_config_makes_no_second_model_call():
    llm = FakeLlm(replies=[BAD_SQL, GOOD_SQL])
    trino = FakeTrino(fail_on=("EXPLAIN", BAD_COLUMN))
    c, _ = client(llm, trino, retry_on_explain_error=0)
    j = ask(c).json()
    assert (
        j["outcome"] == "trino_error" and j["error"]["type"] == "COLUMN_NOT_FOUND" and j["retried"] is False
    )
    assert len(llm.calls) == 1 and len(trino.sent) == 1 and "retry_generate" not in j["timings_ms"]
    assert retries(c, "fixed") == 0.0 and retries(c, "failed") == 0.0
    assert metric(c, 'sqlguard_trino_errors_total{error="COLUMN_NOT_FOUND"}') == 1.0


def test_explain_timeout_is_not_retried():
    llm = FakeLlm(replies=[BAD_SQL, GOOD_SQL])
    c, _ = client(llm, FakeTrino(fail_on=("EXPLAIN", TrinoTimeout(10))))
    r = ask(c)
    j = r.json()
    assert r.status_code == 504 and j["outcome"] == "timeout" and j["retried"] is False
    assert len(llm.calls) == 1 and retries(c, "fixed") == 0.0 and retries(c, "failed") == 0.0


@pytest.mark.parametrize(
    "retry_reply",
    [
        "```sql\nDROP TABLE orders\n```",
        "```sql\nDELETE FROM orders\n```",
        "```sql\nSELECT * FROM system.runtime.queries\n```",
        "I cannot fix it.",
    ],
)
def test_unsafe_retry_reply_is_rejected_like_an_unsafe_first_reply(retry_reply):
    trino = FakeTrino(fail_on=("EXPLAIN", BAD_COLUMN))
    c, _ = client(FakeLlm(replies=[BAD_SQL, retry_reply]), trino)
    r = ask(c)
    j = r.json()
    c_first, _ = client(FakeLlm(retry_reply), FakeTrino())
    r_first = ask(c_first)
    j_first = r_first.json()
    assert r.status_code == r_first.status_code == 422
    assert j["outcome"] == j_first["outcome"] and j["outcome"].startswith("rejected:")
    assert j["rejection"] == j_first["rejection"] and j["sql"] == j_first["sql"]
    assert len(trino.sent) == 1  # the unsafe retry never reaches Trino
    assert j["retried"] is True and retries(c, "failed") == 1.0 and retries(c, "fixed") == 0.0


def test_model_error_during_retry_is_a_model_error():
    llm = FakeLlm(replies=[BAD_SQL], error=ModelError("model request timed out"), error_from=1)
    c, _ = client(llm, FakeTrino(fail_on=("EXPLAIN", BAD_COLUMN)))
    r = ask(c)
    assert r.status_code == 502 and r.json()["outcome"] == "model_error" and r.json()["retried"] is True
    assert retries(c, "failed") == 1.0


def test_retry_series_exist_before_any_retry():
    c, _ = client()
    assert retries(c, "fixed") == 0.0 and retries(c, "failed") == 0.0
    assert 'sqlguard_stage_seconds_count{stage="retry_generate"} 0.0' in c.get("/metrics").text


def test_retry_config_from_env(monkeypatch):
    assert Config.from_env().retry_on_explain_error == 1
    monkeypatch.setenv("SQLGUARD_RETRY_ON_EXPLAIN_ERROR", "0")
    assert Config.from_env().retry_on_explain_error == 0


# ---------- prompt_mode: zero (default) and few_rules (arm C of the offline eval) ----------
def shot_pool(templates=6, per_template=2):
    """A small pool shaped like data/v2/train.jsonl; every question is unique and says its schema and template."""
    ddl, pool = load_ddl(), []
    for schema in ("tpch", "tpcds"):
        table = next(iter(ddl[schema]))
        for t in range(templates):
            for i in range(per_template):
                pool.append(
                    {
                        "id": f"{schema}_t{t}_{i}",
                        "schema": schema,
                        "template_id": f"{schema}_t{t}",
                        "tables_used": [table],
                        "question": f"[{schema} t{t} v{i}] how many rows are in {table}?",
                        "gold_sql": f"SELECT COUNT(*) FROM {table} -- t{t}v{i}",
                    }
                )
    return pool


def few_client(llm=None, trino=None, pool=None, **cfg):
    return client(llm, trino, shots=pool or shot_pool(), prompt_mode="few_rules", **cfg)


def shots_in(prompt, pool):
    """The pool records whose example turns sit between the system prompt and the final user message."""
    by_q = {x["question"]: x for x in pool}
    found = []
    for user, assistant in zip(prompt[1:-1:2], prompt[2:-1:2], strict=False):
        (rec,) = [x for q, x in by_q.items() if f"Question: {q}" in user["content"]]
        assert assistant == {"role": "assistant", "content": f"```sql\n{rec['gold_sql']}\n```"}
        found.append(rec)
    return found


def test_zero_mode_is_the_default_and_sends_the_zero_shot_prompt():
    assert Config().prompt_mode == "zero" and Config.from_env().prompt_mode == "zero"
    llm = FakeLlm()
    c, _ = client(llm)
    j = ask(c).json()
    prompt = llm.calls[0]
    assert [m["role"] for m in prompt] == ["system", "user"] and prompt[0]["content"] == SYSTEM
    assert prompt == zero_shot(
        {"ddl": render_ddl(load_ddl(), "tpch", j["tables"]), "question": "How many orders are there?"}
    )


def test_zero_mode_never_touches_the_shots_file():
    llm = FakeLlm()
    c, _ = client(llm, shots_file="/no/such/file.jsonl")
    assert ask(c).json()["outcome"] == "ok" and len(llm.calls[0]) == 2


def test_few_rules_prompt_is_system_rules_three_shot_pairs_and_the_question():
    pool, llm = shot_pool(), FakeLlm()
    c, _ = few_client(llm, pool=pool)
    j = ask(c, "How many orders are there?").json()
    assert j["outcome"] == "ok"
    prompt = llm.calls[0]
    assert [m["role"] for m in prompt] == ["system"] + ["user", "assistant"] * 3 + ["user"]
    assert prompt[0]["content"] == SYSTEM_RULES and prompt[0]["content"].endswith(RULES)
    last = prompt[-1]["content"]
    assert last.endswith("Question: How many orders are there?") and "CREATE TABLE orders" in last
    shots = shots_in(prompt, pool)
    assert len(shots) == 3 and all(x["schema"] == "tpch" for x in shots)
    assert len({x["template_id"] for x in shots}) == 3


def test_few_rules_shots_follow_the_request_schema():
    pool, llm = shot_pool(), FakeLlm("```sql\nSELECT COUNT(*) FROM customer\n```")
    c, _ = few_client(llm, pool=pool)
    assert ask(c, "How many customers?", schema="tpcds").json()["outcome"] == "ok"
    shots = shots_in(llm.calls[0], pool)
    assert len(shots) == 3 and all(x["schema"] == "tpcds" for x in shots)
    assert len({x["template_id"] for x in shots}) == 3


def test_few_rules_same_question_same_shots_and_other_questions_vary():
    pool, llm = shot_pool(), FakeLlm()
    c, _ = few_client(llm, pool=pool)
    questions = [f"How many orders are there? ({i})" for i in range(12)]
    for q in questions + questions[:1]:
        ask(c, q)
    assert llm.calls[0] == llm.calls[-1]
    assert len({tuple(x["id"] for x in shots_in(p, pool)) for p in llm.calls}) > 1
    llm2 = FakeLlm()
    c2, _ = few_client(llm2, pool=pool)  # a second app instance picks the same shots
    ask(c2, questions[0])
    assert llm2.calls[0] == llm.calls[0]


def test_few_rules_prompt_is_exactly_the_offline_arm_c_prompt():
    pool, llm = shot_pool(), FakeLlm()
    c, _ = few_client(llm, pool=pool)
    q, ddl = "How many orders are there?", load_ddl()
    j = ask(c, f"  {q}  ").json()  # surrounding blanks are stripped before the key is made
    rec = {"ddl": render_ddl(ddl, "tpch", j["tables"]), "question": q}
    seed_key = hashlib.sha256(f"tpch\n{q}".encode()).hexdigest()
    assert llm.calls[0] == few_shot_rules(rec, pick_shots(seed_key, "tpch", pool, ddl, rec), ddl)


def test_few_rules_retry_keeps_the_few_shot_prompt_and_appends_the_error_turn():
    pool, llm = shot_pool(), FakeLlm(replies=[BAD_SQL, GOOD_SQL])
    c, _ = few_client(llm, FakeTrino(fail_on=("EXPLAIN", BAD_COLUMN), fail_times=1), pool=pool)
    j = ask(c).json()
    assert j["outcome"] == "ok" and j["retried"] is True
    first, second = llm.calls
    assert len(first) == 8 and second[:8] == first and len(second) == 10
    assert (
        second[-2] == {"role": "assistant", "content": BAD_SQL}
        and "COLUMN_NOT_FOUND" in second[-1]["content"]
    )


def test_few_rules_rejections_and_trino_errors_behave_as_in_zero_mode():
    trino = FakeTrino()
    c, _ = few_client(FakeLlm("```sql\nDELETE FROM orders\n```"), trino, pool=shot_pool())
    r = ask(c)
    assert r.status_code == 422 and r.json()["outcome"] == "rejected:not_select" and trino.sent == []
    c2, _ = few_client(
        trino=FakeTrino(fail_on=("EXPLAIN", TrinoError("PERMISSION_DENIED", "Access Denied"))),
        pool=shot_pool(),
    )
    assert ask(c2).json()["error"]["type"] == "PERMISSION_DENIED"


@pytest.mark.parametrize("mode", ["few", "few_shot_rules", "ZERO", "", "zero_rules"])
def test_invalid_prompt_mode_fails_at_create_app(mode):
    with pytest.raises(ValueError, match=r"invalid prompt_mode .*SQLGUARD_PROMPT_MODE.*zero, few_rules"):
        create_app(Config(prompt_mode=mode), llm=FakeLlm(), trino=FakeTrino(), ddl=load_ddl())


def test_few_rules_pool_must_cover_three_templates_per_schema():
    with pytest.raises(ValueError, match="need at least 3"):
        few_client(pool=shot_pool(templates=2))
    with pytest.raises(ValueError, match="need at least 3"):
        few_client(pool=[x for x in shot_pool() if x["schema"] == "tpch"])


def test_few_rules_missing_shots_file_fails_at_create_app_with_the_variable_name():
    with pytest.raises(RuntimeError, match="SQLGUARD_SHOTS_FILE"):
        create_app(
            Config(prompt_mode="few_rules", shots_file="/no/such/file.jsonl"),
            llm=FakeLlm(),
            trino=FakeTrino(),
            ddl=load_ddl(),
        )


def test_few_rules_loads_the_default_shots_file_from_the_repo_root():
    cfg = Config(prompt_mode="few_rules")
    assert cfg.shots_file == "data/v2/train.jsonl"
    llm = FakeLlm()
    app = create_app(cfg, llm=llm, trino=FakeTrino(), ddl=load_ddl())
    assert ask(TestClient(app)).json()["outcome"] == "ok"
    train_questions = {
        json.loads(ln)["question"] for ln in (DATA / "v2" / "train.jsonl").read_text().splitlines()
    }
    shots = llm.calls[0][1:-1:2]
    assert len(shots) == 3
    assert all(m["content"].split("\n\nQuestion: ", 1)[1] in train_questions for m in shots)


def test_prompt_mode_and_shots_file_from_env(monkeypatch):
    monkeypatch.setenv("SQLGUARD_PROMPT_MODE", "few_rules")
    monkeypatch.setenv("SQLGUARD_SHOTS_FILE", "/tmp/shots.jsonl")
    cfg = Config.from_env()
    assert cfg.prompt_mode == "few_rules" and cfg.shots_file == "/tmp/shots.jsonl"


def test_log_line_names_the_prompt_mode():
    seen = []

    class Grab(logging.Handler):
        def emit(self, record):
            seen.append(json.loads(record.getMessage()))

    h = Grab()
    logging.getLogger("sqlguard").addHandler(h)
    try:
        ask(client()[0])
        ask(few_client()[0])
    finally:
        logging.getLogger("sqlguard").removeHandler(h)
    assert [x["prompt_mode"] for x in seen] == ["zero", "few_rules"]
