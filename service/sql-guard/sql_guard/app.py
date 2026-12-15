"""sql-guard: question -> table retrieval -> model -> validation -> EXPLAIN -> execution on Trino.

uvicorn sql_guard.app:app --host 0.0.0.0 --port 8098
"""

import hashlib
import json
import logging
import re
import sys
import time
import uuid
from contextlib import contextmanager
from typing import Literal

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, ConfigDict, Field
from sqlgen.common import CATALOG, TOKENIZER_PATH, count_tokens, extract_sql, load_ddl, render_ddl
from sqlgen.prompt import few_shot_rules, retry_messages, zero_shot
from sqlgen.retrieval import Retriever
from sqlgen.shots import N_SHOTS, load_pool, pick_shots
from sqlgen.validate import Rejected, resolve_max_rows, validate

from .auth import Access, AuthError, load_tokens
from .clients import AnthropicClient, LlamaClient, ModelError, TrinoClient, TrinoError, TrinoTimeout
from .config import BACKENDS, PIPELINES, PROMPT_MODES, Config
from .metrics import Metrics
from .p6 import P6Prompts

log = logging.getLogger("sqlguard")
if not log.handlers:
    _h = logging.StreamHandler(sys.stdout)
    _h.setFormatter(logging.Formatter("%(message)s"))
    log.addHandler(_h)
    log.setLevel(logging.INFO)
    log.propagate = False

startup_log = logging.getLogger(
    "sqlguard_startup"
)  # separate from the JSON request log: its lines are plain text
if not startup_log.handlers:
    _s = logging.StreamHandler(sys.stdout)
    _s.setFormatter(logging.Formatter("%(levelname)s sqlguard: %(message)s"))
    startup_log.addHandler(_s)
    startup_log.setLevel(logging.INFO)
    startup_log.propagate = False

HTTP_STATUS = {
    "ok": 200,
    "rejected": 422,
    "trino_error": 422,
    "model_error": 502,
    "timeout": 504,
    "internal_error": 500,
}


class QueryRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    question: str = Field(min_length=1)
    schema_name: Literal["tpch", "tpcds"] = Field(alias="schema")
    max_rows: int | None = Field(default=None, ge=1)


class _Stop(Exception):
    """Ends the pipeline with an outcome; carries the client-facing error."""

    def __init__(self, outcome, etype, message):
        super().__init__(message)
        self.outcome, self.etype, self.message = outcome, etype, message


def _clean_error_name(name):
    return name if re.fullmatch(r"[A-Z0-9_]{1,40}", name or "") else "OTHER"


def _shot_pool(cfg, ddl, shots):
    """The few-shot pool for prompt_mode few_rules: injected `shots`, else cfg.shots_file. Fails at startup, not on a request."""
    try:
        count_tokens("warm-up")  # the token cap on the shots needs the tokenizer (SLM_TOKENIZER)
    except Exception as e:
        raise RuntimeError(
            f"prompt_mode few_rules needs the tokenizer at {TOKENIZER_PATH} (set SLM_TOKENIZER): {e}"
        ) from e
    if shots is None:
        try:
            shots = load_pool(cfg.shots_file)
        except OSError as e:
            raise RuntimeError(
                f"cannot read the few-shot file {cfg.shots_file!r} (SQLGUARD_SHOTS_FILE): {e}"
            ) from e
    for schema in ddl:
        n = len({x["template_id"] for x in shots if x["schema"] == schema})
        if n < N_SHOTS:
            raise ValueError(
                f"few-shot pool has {n} templates for schema {schema!r}; need at least {N_SHOTS}"
            )
    return shots


def _make_llm(cfg):
    if cfg.backend == "anthropic":
        if cfg.model_name == Config().model_name:
            raise ValueError(
                "SQLGUARD_MODEL_NAME must name the hosted model with SQLGUARD_BACKEND=anthropic (the studied one is claude-haiku-5-5)"
            )
        return AnthropicClient(cfg.model_name, cfg.llm_timeout_s, cfg.llm_max_tokens, cfg.effort)
    return LlamaClient(cfg.model_url, cfg.model_name, cfg.llm_timeout_s, cfg.llm_max_tokens)


def create_app(cfg=None, llm=None, trino=None, ddl=None, pinned=None, shots=None, retrieval=None):
    """`shots` and `retrieval` inject the few-shot pool (few_rules) and the p6 retrieval rows; the files are read otherwise."""
    cfg = cfg or Config.from_env()
    if cfg.prompt_mode not in PROMPT_MODES:
        raise ValueError(
            f"invalid prompt_mode {cfg.prompt_mode!r} (SQLGUARD_PROMPT_MODE): use one of {', '.join(PROMPT_MODES)}"
        )
    if cfg.backend not in BACKENDS:
        raise ValueError(
            f"invalid backend {cfg.backend!r} (SQLGUARD_BACKEND): use one of {', '.join(BACKENDS)}"
        )
    if cfg.pipeline not in PIPELINES:
        raise ValueError(
            f"invalid pipeline {cfg.pipeline!r} (SQLGUARD_PIPELINE): use one of {', '.join(PIPELINES)}"
        )
    ddl = ddl or load_ddl()
    few_rules = cfg.prompt_mode == "few_rules" and cfg.pipeline == "single"  # p6 builds its own prompt
    shot_pool = _shot_pool(cfg, ddl, shots) if few_rules else None  # zero mode never reads the shots file
    p6 = P6Prompts(ddl, cfg.retrieval_file, train=retrieval) if cfg.pipeline == "p6" else None
    prompt_label = (
        "retrieved3" if p6 else cfg.prompt_mode
    )  # what the request log and sqlguard_model_info report
    ctx_limit = (
        cfg.context_tokens if cfg.backend == "llama" else 0
    )  # the context check is for the local server
    retriever = Retriever(ddl, pinned)
    m = Metrics()
    m.set_model_info(cfg.backend, cfg.model_name, cfg.model_sha256, cfg.pipeline, prompt_label)
    llm = llm or _make_llm(cfg)
    trino = trino or TrinoClient(cfg.trino_url, cfg.trino_user)
    access = Access(load_tokens(cfg.tokens_file) if cfg.tokens_file else None, cfg.rate_per_min)
    if not access.auth_enabled:
        startup_log.warning(
            "authentication is off (SQLGUARD_TOKENS_FILE is not set): every caller of /v1/query is accepted"
        )
    app = FastAPI(title="sql-guard", version="0.1.0", docs_url=None, redoc_url=None)
    app.state.metrics, app.state.cfg = m, cfg

    @contextmanager
    def stage(name, timings):
        t0 = time.perf_counter()
        try:
            yield
        finally:
            dt = time.perf_counter() - t0
            timings[name] = round(
                timings.get(name, 0.0) + dt * 1000, 2
            )  # a stage that runs twice (retry) adds up
            m.stage.labels(name).observe(dt)

    async def pipeline(req, out, timings):
        question = req.question.strip()
        if not question:
            raise Rejected("empty", "empty question")
        if len(question) > cfg.max_question_chars:
            raise _Stop(
                "rejected:bad_request",
                "question_too_long",
                f"question exceeds {cfg.max_question_chars} characters",
            )
        schema = req.schema_name
        max_rows = resolve_max_rows(req.max_rows, cfg.default_max_rows, cfg.hard_max_rows)
        out["max_rows"] = max_rows

        async def explain(sql):
            with stage("explain", timings):
                await trino.run("EXPLAIN " + sql, CATALOG[schema], cfg.trino_schema, cfg.explain_timeout_s)

        with stage("retrieve", timings):
            tables = retriever.select(schema, question, cfg.top_k)
            rec = {"ddl": render_ddl(ddl, schema, tables), "question": question}
            if p6:
                msgs, rec, _ = p6.first_turn(schema, question, rec["ddl"])
            elif few_rules:
                seed_key = hashlib.sha256(
                    f"{schema}\n{question}".encode()
                ).hexdigest()  # same question, same shots
                msgs = few_shot_rules(rec, pick_shots(seed_key, schema, shot_pool, ddl, rec), ddl)
            else:
                msgs = zero_shot(rec)
        out["tables"] = tables

        async def p6_loop():
            """Generate, validate, EXPLAIN. When EXPLAIN fails, or the reply holds no SQL, append P6's repair turn and
            call the model again, at most cfg.max_repairs times. Every candidate goes through validate() before EXPLAIN;
            a Rejected candidate is final. When the repairs run out (or the next turn would not fit the context) the last
            failure propagates as it would for a first reply. Returns the Validated statement that passed EXPLAIN."""
            turns, repairs, outcome = msgs, 0, "failed"
            out["repairs_used"] = 0
            try:
                while True:
                    with stage("generate" if repairs == 0 else "retry_generate", timings):
                        try:
                            comp = await llm.complete(turns)
                        except ModelError as e:
                            raise _Stop("model_error", "model_error", str(e)) from e
                        sql = extract_sql(comp.text)
                    m.completion_tokens.observe(comp.completion_tokens)
                    m.prompt_tokens.observe(comp.prompt_tokens)
                    out["completion_tokens"] = out.get("completion_tokens", 0) + comp.completion_tokens
                    out["prompt_tokens"] = comp.prompt_tokens  # last call
                    out["sql"] = sql
                    failure, trigger = None, "no_sql"
                    if sql:
                        with stage("validate", timings):
                            v = validate(sql, ddl[schema].keys(), CATALOG[schema], max_rows, cfg.trino_schema)
                        out["sql"], out["limited"] = v.sql, v.limited
                        try:
                            await explain(v.sql)
                        except TrinoTimeout:
                            raise
                        except TrinoError as e:
                            failure, trigger = e, "explain"
                        else:
                            if repairs:
                                outcome = "fixed"
                            return v
                    nxt = None
                    if repairs < cfg.max_repairs:
                        nxt = (
                            p6.repair_after_explain(turns, comp.text, failure.name, failure.message, rec)
                            if failure
                            else p6.repair_no_sql(turns, comp.text)
                        )
                        if not p6.fits(nxt, cfg.llm_max_tokens, ctx_limit):
                            nxt = None
                    if nxt is None:
                        if failure:
                            raise failure
                        raise Rejected("no_sql", "the model reply contained no SQL")
                    turns, repairs = nxt, repairs + 1
                    out["repairs_used"], out["retried"] = repairs, True
                    m.repair_turns.labels(trigger).inc()
            finally:
                if repairs:
                    m.retries.labels(outcome).inc()

        if not p6:
            with stage("generate", timings):
                try:
                    comp = await llm.complete(msgs)
                except ModelError as e:
                    raise _Stop("model_error", "model_error", str(e)) from e
                sql = extract_sql(comp.text)
            m.completion_tokens.observe(comp.completion_tokens)
            m.prompt_tokens.observe(comp.prompt_tokens)
            out["completion_tokens"], out["prompt_tokens"] = comp.completion_tokens, comp.prompt_tokens
            if not sql:
                raise Rejected("no_sql", "the model reply contained no SQL")
            out["sql"] = sql

            with stage("validate", timings):
                v = validate(sql, ddl[schema].keys(), CATALOG[schema], max_rows, cfg.trino_schema)
            out["sql"], out["limited"] = v.sql, v.limited

        async def retry_after_explain_error(err):
            """One fix-and-retry: the model sees its own reply and Trino's error; the new SQL is validated and explained
            again. Anything that goes wrong here (Rejected, _Stop, Trino error) propagates as it would for a first reply."""
            out["retried"] = True
            out["repairs_used"] = 1
            outcome = "failed"
            try:
                with stage("retry_generate", timings):
                    try:
                        comp2 = await llm.complete(retry_messages(msgs, comp.text, err.name, err.message))
                    except ModelError as e:
                        raise _Stop("model_error", "model_error", str(e)) from e
                    sql2 = extract_sql(comp2.text)
                m.completion_tokens.observe(comp2.completion_tokens)
                m.prompt_tokens.observe(comp2.prompt_tokens)
                out["completion_tokens"] += comp2.completion_tokens
                out["prompt_tokens"] = comp2.prompt_tokens  # last call, as in eval/run_baseline.py --retry
                out["sql"] = sql2  # None when the reply has no SQL, as for a first reply
                if not sql2:
                    raise Rejected("no_sql", "the model reply contained no SQL")
                with stage("validate", timings):
                    v2 = validate(sql2, ddl[schema].keys(), CATALOG[schema], max_rows, cfg.trino_schema)
                out["sql"], out["limited"] = v2.sql, v2.limited
                await explain(v2.sql)
                outcome = "fixed"
                return v2
            finally:
                m.retries.labels(outcome).inc()

        try:
            if p6:
                v = await p6_loop()
            else:
                try:
                    await explain(v.sql)
                except TrinoTimeout:
                    raise
                except TrinoError as e:
                    if cfg.retry_on_explain_error < 1:
                        raise
                    v = await retry_after_explain_error(e)
            with stage("execute", timings):
                res = await trino.run(
                    v.sql, CATALOG[schema], cfg.trino_schema, cfg.exec_timeout_s, max_rows=max_rows
                )
        except TrinoTimeout as e:
            raise _Stop("timeout", "TIMEOUT", "query exceeded the time limit") from e
        except TrinoError as e:
            m.trino_errors.labels(_clean_error_name(e.name)).inc()
            raise _Stop("trino_error", e.name, e.message) from e
        out["columns"] = [{"name": n, "type": t} for n, t in zip(res.names, res.types, strict=False)]
        out["rows"] = res.rows
        out["row_count"] = len(res.rows)
        out["truncated"] = bool(res.cut or (v.limited and len(res.rows) >= max_rows))

    def refuse(e, principal):
        m.rejections.labels(e.reason).inc()
        log.info(
            json.dumps(
                {
                    "outcome": f"rejected:{e.reason}",
                    "principal": principal,
                    "model": cfg.model_name,
                    "model_sha256": cfg.model_sha256 or None,
                    "pipeline": cfg.pipeline,
                }
            )
        )
        headers = {"WWW-Authenticate": "Bearer"} if e.status == 401 else {"Retry-After": str(e.retry_after)}
        return JSONResponse(
            {
                "outcome": f"rejected:{e.reason}",
                "rejection": {"reason": e.reason, "detail": e.message},
                "error": None,
            },
            status_code=e.status,
            headers=headers,
        )

    @app.middleware("http")
    async def admit(request: Request, call_next):
        """Identity and rate limit for POST /v1/query only; /healthz, /readyz and /metrics stay open."""
        if request.method != "POST" or request.url.path != "/v1/query":
            return await call_next(request)
        who = None
        try:
            who = access.principal(request.headers.get("authorization"))
            access.check_rate(who)
        except AuthError as e:
            return refuse(e, who)
        request.state.principal = who
        return await call_next(request)

    @app.post("/v1/query")
    async def query(req: QueryRequest, request: Request):
        rid = uuid.uuid4().hex[:12]
        t0 = time.perf_counter()
        m.inflight.inc()
        timings, out = {}, {}
        outcome, error, rejection = "ok", None, None
        try:
            await pipeline(req, out, timings)
        except Rejected as e:
            outcome, rejection = f"rejected:{e.reason}", {"reason": e.reason, "detail": e.detail}
        except _Stop as e:
            outcome, error = e.outcome, {"type": e.etype, "message": e.message}
            if outcome.startswith("rejected:"):
                rejection = {"reason": outcome.split(":", 1)[1], "detail": e.message}
        except Exception:
            log.exception("unhandled error in request %s", rid)
            outcome, error = "internal_error", {"type": "internal_error", "message": "internal error"}
        finally:
            m.inflight.dec()
        total = time.perf_counter() - t0
        m.total.observe(total)
        m.requests.labels(outcome).inc()
        family = outcome.split(":", 1)[0]
        body = {
            "request_id": rid,
            "outcome": outcome,
            "schema": req.schema_name,
            "sql": out.get("sql"),
            "columns": out.get("columns", []),
            "rows": out.get("rows", []),
            "row_count": out.get("row_count", 0),
            "truncated": out.get("truncated", False),
            "max_rows": out.get("max_rows"),
            "tables": out.get("tables", []),
            "timings_ms": {**timings, "total": round(total * 1000, 2)},
            "rejection": rejection,
            "error": error,
            "tokens": {"prompt": out.get("prompt_tokens"), "completion": out.get("completion_tokens")},
            "retried": out.get("retried", False),
            "repairs_used": out.get("repairs_used", 0),
        }
        log.info(
            json.dumps(
                {
                    "id": rid,
                    "outcome": outcome,
                    "schema": req.schema_name,
                    "prompt_mode": prompt_label,
                    "principal": getattr(request.state, "principal", None),
                    "model": cfg.model_name,
                    "model_sha256": cfg.model_sha256 or None,
                    "pipeline": cfg.pipeline,
                    "repairs_used": out.get("repairs_used", 0),
                    "q_len": len(req.question),
                    "tables": out.get("tables"),
                    "sql": out.get("sql"),
                    "rows": out.get("row_count"),
                    "ms": body["timings_ms"],
                    "error": (error or {}).get("type"),
                }
            )
        )
        return JSONResponse(body, status_code=HTTP_STATUS[family])

    @app.exception_handler(RequestValidationError)
    async def bad_request(request: Request, exc: RequestValidationError):
        m.requests.labels("rejected:bad_request").inc()
        problems = [
            {"field": ".".join(str(p) for p in e["loc"][1:]), "message": e["msg"]} for e in exc.errors()
        ]
        return JSONResponse(
            {
                "outcome": "rejected:bad_request",
                "rejection": {"reason": "bad_request", "detail": problems},
                "error": None,
            },
            status_code=422,
        )

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception):
        log.exception("unhandled error on %s", request.url.path)
        return JSONResponse(
            {"outcome": "internal_error", "error": {"type": "internal_error", "message": "internal error"}},
            status_code=500,
        )

    @app.get("/healthz")
    async def healthz():
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz():
        model_ok, trino_ok = await llm.healthy(), await trino.reachable()
        ok = model_ok and trino_ok
        return JSONResponse(
            {"status": "ready" if ok else "not_ready", "model": model_ok, "trino": trino_ok},
            status_code=200 if ok else 503,
        )

    @app.get("/metrics")
    async def metrics():
        return Response(generate_latest(m.registry), media_type=CONTENT_TYPE_LATEST)

    return app


app = create_app()
