# sql-guard

An HTTP service that answers a natural-language question about a Trino lakehouse with the rows of a checked SQL query. The
request path is: retrieve the tables the question needs, ask the model for SQL, validate the SQL (single read-only
`SELECT`, allowed catalogs, row limit), `EXPLAIN` it on Trino, and run it as a read-only Trino user. A statement that fails
`EXPLAIN` gets one fix-and-retry (pipeline `single`) or up to three repair turns with retrieved examples (pipeline `p6`).

The service came out of a study of fine-tuning a 4B open model for Trino text-to-SQL,
[lakehouse-sql-slm](https://github.com/technobasant/lakehouse-sql-slm). That repository keeps the research code: the
generated data, training, the evaluation harness (`eval/`) and the shared helpers (`sqlgen/`). This directory holds what
serves the model and operates it. The design reasoning is in [docs/sql-guard/](../../docs/sql-guard/) and the load,
smoke and canary results in [results/sql-guard/](../../results/sql-guard/).

## Layout

| path | what it holds |
|---|---|
| `sql_guard/` | The service: `app.py` (FastAPI, `/v1/query`, `/healthz`, `/readyz`, `/metrics`), `auth.py`, `clients.py` (llama-server, Anthropic API and Trino REST clients), `config.py`, `metrics.py`, `p6.py` (prompts of pipeline p6) |
| `sql_guard/smoke.py`, `loadtest.py`, `canary.py`, `retrieval_eval.py` | Smoke check, closed-loop load test, scheduled canary and the table-retrieval quality check; run with `python -m sql_guard.<name>` |
| `Dockerfile`, `requirements.txt` | The image and its pinned runtime dependencies |
| `deploy/` | `compose.yaml` (Trino with file-based access control, the guard, Prometheus, Grafana, the canary), Trino rules, Prometheus alert rules, the Grafana dashboard, `check_acl.py` |
| `Makefile` | `serve-up`, `serve-down`, `smoke`, `loadtest`, `canary-once`, `rules-check`, `compose-check`, `acl-check`, `test` |
| `STUDY_COMMIT` | The commit of the study repository this service is built and tested against |

## Dependency on the study repository

The guard imports `sqlgen` (prompts, the SQL validator, table retrieval, shot selection) and `eval` (the evaluation's own
pipeline, so pipeline p6 builds the prompts that were measured) from the study, and reads its data files
(`data/schema_ddl.json`, `data/v2/train.jsonl`, `data/v3/train.jsonl`). It does not copy them. The commit it is pinned to is
in `STUDY_COMMIT`.

- Tests and local runs: check out the study at that commit and point `STUDY_DIR` at it. `conftest.py` puts `STUDY_DIR` and
  `service/sql-guard` on `sys.path`.
- Image: `docker build --build-context study=<study checkout> -f service/sql-guard/Dockerfile -t sql-guard .` from the
  repository root. Add `--build-arg HOSTED=1` to include the Anthropic SDK for the hosted backend.
- Compose: `export STUDY_DIR=<study checkout>` first; `deploy/compose.yaml` passes it as the `study` build context.

## Run the tests

```
git clone https://github.com/technobasant/lakehouse-sql-slm ../lakehouse-sql-slm
git -C ../lakehouse-sql-slm checkout "$(cat service/sql-guard/STUDY_COMMIT)"
STUDY_DIR=$PWD/../lakehouse-sql-slm uv run --group guard pytest -q tests/sql_guard
```

Without `STUDY_DIR` the tests in `tests/sql_guard/` are skipped with the reason printed, and the rest of the repository's
tests run unchanged. The tests use stub clients for the model and for Trino; they need no network, no model server and no
Docker.

## The stack

`make -C service/sql-guard serve-up` (with `STUDY_DIR` set) starts, all on `127.0.0.1`:

| service | port | notes |
|---|---|---|
| Trino 484 with file-based access control | 8095 | user `sql_guard` may only `SELECT` from `tpch.tiny` and `tpcds.tiny`; rules in `deploy/trino/etc/rules.json`, checked by `deploy/check_acl.py` |
| sql-guard | 8098 | the API; calls the model server at `SQLGUARD_MODEL_URL` |
| Prometheus | 9095 | scrapes the guard and the canary, loads `deploy/prometheus/alerts.yml` |
| Grafana | 3095 | dashboard provisioned from `deploy/grafana/` |
| canary | 9099 | sends 20 fixed gold questions every 5 minutes and exposes the correct and valid ratios |

The model server (`llama-server`, OpenAI-compatible) is not part of the compose file: it must already listen on port 8097,
or set `SQLGUARD_BACKEND=anthropic` to use the hosted backend. The runbook for each alert is
[docs/sql-guard/runbook.md](../../docs/sql-guard/runbook.md).

## Configuration

All settings are environment variables read by `sql_guard/config.py`; the defaults are the values the recorded runs used.

| variable | default | meaning |
|---|---|---|
| `SQLGUARD_BACKEND` | `llama` | `llama` (llama-server) or `anthropic` (hosted; needs `ANTHROPIC_API_KEY` and an image built with `HOSTED=1`) |
| `SQLGUARD_MODEL_URL`, `SQLGUARD_MODEL_NAME`, `SQLGUARD_MODEL_SHA256` | `http://127.0.0.1:8097`, `qwen3.5-4b`, empty | model server, the name sent to it, and the digest of the served weights reported in `sqlguard_model_info` |
| `SQLGUARD_EFFORT`, `SQLGUARD_LLM_MAX_TOKENS` | `high`, 512 (16000 hosted) | hosted reasoning effort and the output token cap |
| `SQLGUARD_PIPELINE` | `single` | `single` (one prompt, at most one fix-and-retry) or `p6` (three retrieved examples and repair turns) |
| `SQLGUARD_PROMPT_MODE` | `zero` | `zero` (zero-shot) or `few_rules` (three shots plus the Trino rules; needs `SLM_TOKENIZER`) |
| `SQLGUARD_SHOTS_FILE`, `SQLGUARD_RETRIEVAL_FILE` | `data/v2/train.jsonl`, `data/v3/train.jsonl` | example pools, relative to the study checkout (`/app` in the image) unless absolute |
| `SQLGUARD_MAX_REPAIRS`, `SQLGUARD_CONTEXT_TOKENS`, `SQLGUARD_RETRY_ON_EXPLAIN_ERROR` | 3, 8192, 1 | repair turns of p6, the context budget that stops repairing, and the retries of `single` |
| `SQLGUARD_TRINO_URL`, `SQLGUARD_TRINO_USER`, `SQLGUARD_TRINO_SCHEMA` | `http://127.0.0.1:8095`, `sql_guard`, `tiny` | Trino endpoint, user and schema |
| `SQLGUARD_TOP_K` | 5 | tables put in the prompt |
| `SQLGUARD_DEFAULT_MAX_ROWS`, `SQLGUARD_HARD_MAX_ROWS`, `SQLGUARD_MAX_QUESTION_CHARS` | 1000, 10000, 1000 | row limits and the question length cap |
| `SQLGUARD_LLM_TIMEOUT_S`, `SQLGUARD_EXPLAIN_TIMEOUT_S`, `SQLGUARD_EXEC_TIMEOUT_S` | 90, 10, 30 | timeouts in seconds |
| `SQLGUARD_TOKENS_FILE`, `SQLGUARD_RATE_PER_MIN` | empty (auth off), 0 (off) | bearer-token authentication (`<principal> <sha256 of the token>` per line) and the per-principal rate limit |

The canary reads its bearer token from `SQLGUARD_CANARY_TOKEN` when authentication is on.
