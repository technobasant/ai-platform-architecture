"""Bearer-token identity and the per-principal rate limit."""

import hashlib
import json
import logging

import pytest
from fastapi.testclient import TestClient
from sql_guard.app import create_app
from sql_guard.auth import ANONYMOUS, Access, AuthError, load_tokens
from sql_guard.config import Config
from sqlgen.common import load_ddl
from test_app import FakeLlm, FakeTrino, ask, metric


def sha(t):
    return hashlib.sha256(t.encode()).hexdigest()


@pytest.fixture
def tokens_file(tmp_path):
    p = tmp_path / "tokens.txt"
    p.write_text(f"# principals\nalice {sha('tok-a')}\n\nbob {sha('tok-b').upper()}\n")
    return str(p)


def make(**cfg):
    return TestClient(create_app(Config(**cfg), llm=FakeLlm(), trino=FakeTrino(), ddl=load_ddl()))


def bearer(t):
    return {"Authorization": f"Bearer {t}"}


def test_load_tokens_and_malformed_files(tmp_path, tokens_file):
    assert load_tokens(tokens_file) == {sha("tok-a"): "alice", sha("tok-b"): "bob"}
    for text in (
        "alice\n",
        "alice nothex\n",
        f"a b {sha('x')}\n",
        f"alice {sha('x')}\nbob {sha('x')}\n",
        "# only a comment\n",
    ):
        p = tmp_path / "bad.txt"
        p.write_text(text)
        with pytest.raises(ValueError):
            load_tokens(str(p))
    with pytest.raises(ValueError, match="bad.txt:1"):
        p = tmp_path / "bad.txt"
        p.write_text("alice nothex\n")
        load_tokens(str(p))


def test_auth_off_accepts_everyone_and_warns_at_startup():
    seen = []

    class Grab(logging.Handler):
        def emit(self, record):
            seen.append((record.levelname, record.getMessage()))

    h = Grab()
    logging.getLogger("sqlguard_startup").addHandler(h)
    try:
        c = make()
    finally:
        logging.getLogger("sqlguard_startup").removeHandler(h)
    assert any(level == "WARNING" and "authentication is off" in msg for level, msg in seen)
    assert ask(c).status_code == 200 and ask(c).status_code == 200


def test_auth_on_requires_a_known_bearer_token(tokens_file):
    c = make(tokens_file=tokens_file)
    assert c.post("/v1/query", json={"question": "q", "schema": "tpch"}).status_code == 401
    r = c.post("/v1/query", json={"question": "q", "schema": "tpch"}, headers=bearer("nope"))
    assert (
        r.status_code == 401
        and r.json()["outcome"] == "rejected:unauthorized"
        and r.headers["www-authenticate"] == "Bearer"
    )
    assert (
        c.post(
            "/v1/query", json={"question": "q", "schema": "tpch"}, headers={"Authorization": "Basic abc"}
        ).status_code
        == 401
    )
    for t in ("tok-a", "tok-b"):
        assert (
            c.post(
                "/v1/query", json={"question": "How many orders?", "schema": "tpch"}, headers=bearer(t)
            ).status_code
            == 200
        )
    assert metric(c, 'sqlguard_rejections_total{reason="unauthorized"}') == 3
    # an unauthenticated caller learns nothing from field validation either
    assert c.post("/v1/query", json={"bad": 1}).status_code == 401


def test_probes_and_metrics_stay_open(tokens_file):
    c = make(tokens_file=tokens_file)
    assert (
        c.get("/healthz").status_code == 200
        and c.get("/readyz").status_code == 200
        and c.get("/metrics").status_code == 200
    )


def test_principal_in_log_but_never_a_metric_label(tokens_file):
    seen = []

    class Grab(logging.Handler):
        def emit(self, record):
            seen.append(json.loads(record.getMessage()))

    h = Grab()
    logging.getLogger("sqlguard").addHandler(h)
    try:
        c = make(tokens_file=tokens_file)
        c.post("/v1/query", json={"question": "How many orders?", "schema": "tpch"}, headers=bearer("tok-a"))
        c.post("/v1/query", json={"question": "q", "schema": "tpch"}, headers=bearer("bad"))
    finally:
        logging.getLogger("sqlguard").removeHandler(h)
    assert (
        seen[0]["principal"] == "alice"
        and seen[1]["outcome"] == "rejected:unauthorized"
        and seen[1]["principal"] is None
    )
    assert "alice" not in c.get("/metrics").text and "tok-a" not in json.dumps(seen)


def test_rate_limit_per_principal_over_http(tokens_file):
    c = make(tokens_file=tokens_file, rate_per_min=2)
    body = {"question": "How many orders?", "schema": "tpch"}
    codes = [c.post("/v1/query", json=body, headers=bearer("tok-a")).status_code for _ in range(3)]
    assert codes == [200, 200, 429]
    r = c.post("/v1/query", json=body, headers=bearer("tok-a"))
    assert (
        r.status_code == 429
        and int(r.headers["retry-after"]) >= 1
        and r.json()["outcome"] == "rejected:rate_limited"
    )
    assert (
        c.post("/v1/query", json=body, headers=bearer("tok-b")).status_code == 200
    )  # bob has his own bucket
    assert metric(c, 'sqlguard_rejections_total{reason="rate_limited"}') == 2


def test_rate_limit_is_off_by_default_and_shared_without_auth():
    c = make()
    assert all(ask(c).status_code == 200 for _ in range(5))
    c2 = make(rate_per_min=1)
    assert [ask(c2).status_code for _ in range(2)] == [200, 429]


def test_token_bucket_refills_over_time():
    now = [0.0]
    a = Access(None, rate_per_min=60, clock=lambda: now[0])  # 1 request per second, burst 60
    for _ in range(60):
        a.check_rate(ANONYMOUS)
    with pytest.raises(AuthError) as e:
        a.check_rate(ANONYMOUS)
    assert e.value.status == 429 and e.value.retry_after == 1
    now[0] += 1.0
    a.check_rate(ANONYMOUS)
    with pytest.raises(AuthError):
        a.check_rate(ANONYMOUS)
    now[0] += 0.5
    with pytest.raises(AuthError):
        a.check_rate(ANONYMOUS)
