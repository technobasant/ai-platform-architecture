# Architecture

> Links to `github.com/technobasant/lakehouse-sql-slm` point at the study repository (the research code, data and recorded study results); every other link points inside this repository.

Scope: the SQL guard service and the model lifecycle behind it, as built for the feasibility study in [`STUDY.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/STUDY.md).
Verdict of that study, repeated because it frames every design choice below: no local 4B setup met the preregistered
98% valid-SQL bar; the hosted reference, Claude Haiku 5.5, did. Under [decision 0017](../../decisions/0017-sql-generator-model.md)
the service runs unattended only with the hosted generator, and with the local 4B only as a drafting aid for a reader of SQL ([`STUDY.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/STUDY.md) section 8,
[`results/main_table.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/results/main_table.md)).

Every figure carries its source file. Anything marked "not measured" is a design choice or an expectation, not a result.

## 1. System context

| actor or system | role | interface |
|---|---|---|
| Caller (analyst tool or application) | sends a natural-language question, receives SQL, rows and an outcome | `POST /v1/query`; optional bearer token ([`service/sql-guard/sql_guard/auth.py`](../../service/sql-guard/sql_guard/auth.py)) |
| SQL guard (this repository) | retrieves tables, builds the prompt, calls the model, validates, checks with `EXPLAIN`, executes | FastAPI app, port 8098 ([`service/sql-guard/sql_guard/app.py`](../../service/sql-guard/sql_guard/app.py), [`service/sql-guard/deploy/compose.yaml`](../../service/sql-guard/deploy/compose.yaml)) |
| Model backend | proposes one SQL statement per call | local llama-server (OpenAI-compatible, port 8097) or the hosted Anthropic API ([`service/sql-guard/sql_guard/clients.py`](../../service/sql-guard/sql_guard/clients.py)) |
| Trino 484 | catalog, planner and executor; enforces read-only access for the user `sql_guard` | REST, port 8095 ([`service/sql-guard/deploy/trino/etc/rules.json`](../../service/sql-guard/deploy/trino/etc/rules.json)) |
| Operator | watches metrics and alerts, follows the runbook | Prometheus, Grafana, [`docs/sql-guard/runbook.md`](runbook.md) |
| Canary | asks a fixed sample of gold questions through the guard and exports valid and correct ratios | [`service/sql-guard/sql_guard/canary.py`](../../service/sql-guard/sql_guard/canary.py), metrics port 9099 |
| Trainer (offline) | produces the fine-tuned weights; not part of the request path | Kaggle kernels under [`kaggle/`](https://github.com/technobasant/lakehouse-sql-slm/tree/main/kaggle/) |

Trust boundaries: the question, the table DDL and Trino error text are untrusted input to the model; the model output is
untrusted input to Trino. Controls therefore sit in the guard and in Trino, not in the prompt ([`docs/sql-guard/threat-model.md`](threat-model.md);
[`decisions/0017-sql-generator-model.md`](../../decisions/0017-sql-generator-model.md), decision 4).

## 2. Container view

Request path, from [`service/sql-guard/sql_guard/app.py`](../../service/sql-guard/sql_guard/app.py) and [`service/sql-guard/sql_guard/p6.py`](../../service/sql-guard/sql_guard/p6.py):

```mermaid
flowchart LR
  C["Caller<br/>POST /v1/query"] --> A["Auth and rate limit<br/>(optional, auth.py)"]
  A --> L["Length check<br/>max_question_chars"]
  L --> R["Retrieve tables<br/>BM25 over names and columns, top_k"]
  R --> P{"Pipeline"}
  P -->|single| PS["Prompt: table DDL, zero or few_rules<br/>at most 1 fix-and-retry"]
  P -->|p6| P6["Prompt: table DDL + 3 retrieved examples<br/>up to 3 repair turns"]
  PS --> G["Generate<br/>llama-server or Anthropic API"]
  P6 --> G
  G --> V["Validate<br/>sqlglot allow-list, read-only, LIMIT injected"]
  V -->|rejected| RJ["422 rejected:reason"]
  V --> E["Trino EXPLAIN<br/>10 s timeout"]
  E -->|error or no SQL| RP["Repair turn<br/>model sees its reply + error"]
  RP --> G
  E -->|ok| X["Execute<br/>30 s timeout, rows capped"]
  X --> O["Response + metrics + JSON log line"]
  RJ --> O
```

Components and what each owns:

| component | file | responsibility |
|---|---|---|
| App and stages | [`service/sql-guard/sql_guard/app.py`](../../service/sql-guard/sql_guard/app.py) | stage order, HTTP status map, request log, `/healthz`, `/readyz`, `/metrics` |
| Config | [`service/sql-guard/sql_guard/config.py`](../../service/sql-guard/sql_guard/config.py) | every limit and switch, read from `SQLGUARD_*` environment variables |
| Auth | [`service/sql-guard/sql_guard/auth.py`](../../service/sql-guard/sql_guard/auth.py) | bearer tokens (stored as sha256 hashes), token bucket per principal; off unless a tokens file is set |
| Retrieval | [`sqlgen/retrieval.py`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/sqlgen/retrieval.py), [`data/schema_ddl.json`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/data/schema_ddl.json) | BM25 over table names and columns; the DDL of the top-k tables goes into the prompt |
| P6 pipeline | [`service/sql-guard/sql_guard/p6.py`](../../service/sql-guard/sql_guard/p6.py) | 3 retrieved examples from [`data/v3/train.jsonl`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/data/v3/train.jsonl), repair turns, context-fit check |
| Model clients | [`service/sql-guard/sql_guard/clients.py`](../../service/sql-guard/sql_guard/clients.py) | `llama` backend (temperature 0, seed 0, thinking off) and `anthropic` backend (`effort` setting) |
| Validator | [`sqlgen/validate.py`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/sqlgen/validate.py) | one `SELECT` or set operation; DDL, DML, session, privilege and `INTO` nodes rejected; system catalogs and unknown tables rejected; `LIMIT` injected or lowered |
| Trino client | [`service/sql-guard/sql_guard/clients.py`](../../service/sql-guard/sql_guard/clients.py), user in [`service/sql-guard/sql_guard/config.py`](../../service/sql-guard/sql_guard/config.py) | async REST client; sends `X-Trino-User: sql_guard`, `X-Trino-Source: sql-guard` and a `query_max_run_time` session property; one fixed identity, no per-caller impersonation |
| Metrics | [`service/sql-guard/sql_guard/metrics.py`](../../service/sql-guard/sql_guard/metrics.py) | per-app Prometheus registry (names in [`docs/sql-guard/slo.md`](slo.md)) |
| Canary | [`service/sql-guard/sql_guard/canary.py`](../../service/sql-guard/sql_guard/canary.py) | seeded sample of gold questions, one at a time, exported as gauges |

Limits, all defaults in [`service/sql-guard/sql_guard/config.py`](../../service/sql-guard/sql_guard/config.py): question 1,000 characters, `EXPLAIN` 10 s, execution 30 s, model call 90 s
(includes queueing inside llama-server), rows 1,000 by default and 10,000 at most, 3 repair turns for P6.

Status map in [`service/sql-guard/sql_guard/app.py`](../../service/sql-guard/sql_guard/app.py): `ok` 200; `rejected` and `trino_error` 422; `model_error` 502; `timeout` 504;
`internal_error` 500. `/readyz` returns 503 when the model or Trino is unhealthy.

Only the Trino `EXPLAIN` step feeds database text back to the model: repair turns follow an `EXPLAIN` failure or a reply
with no SQL ([`service/sql-guard/sql_guard/app.py`](../../service/sql-guard/sql_guard/app.py) lines 160 to 196 and 229 to 269). Result rows go to the caller only.

## 3. Data and model lifecycle

```mermaid
flowchart LR
  T["Templates + Trino tpch/tpcds tiny<br/>generated questions, gold SQL, gold result hash"] --> D["Train and blind sets<br/>data/"]
  D --> K["LoRA training on Kaggle T4<br/>kaggle/train_v6/"]
  K --> M["Merge adapter into 16-bit model"]
  M --> Q["GGUF Q4_K_M<br/>llama.cpp, in the kernel"]
  Q --> S["sha256 recorded<br/>metrics.json, run_info.json"]
  S --> V["Serve: llama-server<br/>SQLGUARD_MODEL_SHA256"]
  D --> B["Blind-set evaluation<br/>gate written before the run"]
  S --> B
  B -->|bar met| V
  B -->|bar not met| X["Challenger only<br/>no unattended use"]
```

1. Data. Questions, gold SQL and gold result hashes are generated from templates over Trino `tpch` and `tpcds` `tiny`;
   train and test splits in [`data/train.jsonl`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/data/train.jsonl) and [`data/test.jsonl`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/data/test.jsonl) (the first fine-tune used 3,000 generated rows, [`STUDY.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/STUDY.md) section 6.1). Each blind set has 300 records from 12 templates
   not present in training (`fresh` to `fresh5`, [`STUDY.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/STUDY.md) section 5). `fresh5` was audited by a second reviewer
   ([`data/fresh5/audit.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/data/fresh5/audit.md)).
2. Training. LoRA at 16-bit, rank 16, 30.5M of 4.57B parameters trainable, one free Kaggle T4, 3.7 to 7.8 h per round
   ([`STUDY.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/STUDY.md) section 4.3). Steps and expected artefacts: [`kaggle/train_v6/README.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/kaggle/train_v6/README.md).
3. Merge and export. Unsloth merges the adapter into the 16-bit model, llama.cpp builds the f16 GGUF and quantises it to
   Q4_K_M inside the training kernel; the v4 export was 2,815,884,448 bytes ([`kaggle/train_v6/README.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/kaggle/train_v6/README.md) section 4).
4. Identity. The sha256 of the file is written to the run metrics and checked before every evaluation ([`STUDY.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/STUDY.md)
   section 4.3). At serve time it is passed in `SQLGUARD_MODEL_SHA256` and appears in `sqlguard_model` and in every request
   log line. The v6 file is `25ac582d8bfa2b8fff9acb9e1619cfb70caf9f64f2a2a75988a8d64031bfb81e`
   ([`release/MODEL_CARD.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/release/MODEL_CARD.md)). The guard does not verify the hash itself; it reports what the operator passes in.
5. Evaluation. Gates were preregistered in `PLAN_V*.md` before each run: at least +10 points execution accuracy over the
   best prompt-only setup, no difficulty tier more than 2 points below baseline, valid SQL at least 98% ([`STUDY.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/STUDY.md)
   section 3). Rounds v1 to v8 produced six trained models; none passed ([`STUDY.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/STUDY.md) sections 6.1 and 8).
6. Release. Weights are Apache-2.0 and the model card calls v6 the challenger, not the production model
   ([`release/MODEL_CARD.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/release/MODEL_CARD.md)).

## 4. Deployment view

Single host, Docker Compose project `slm-serve` ([`service/sql-guard/deploy/compose.yaml`](../../service/sql-guard/deploy/compose.yaml)); the model server runs natively because Docker on
macOS has no Metal access.

| service | image | port (host) | memory limit | notes |
|---|---|---|---|---|
| trino | `trinodb/trino:484` | 127.0.0.1:8095 | 4g | JVM `-Xms1G -Xmx2G` ([`service/sql-guard/deploy/trino/etc/jvm.config`](../../service/sql-guard/deploy/trino/etc/jvm.config)); file-based access control |
| sql-guard | built from [`service/sql-guard/Dockerfile`](../../service/sql-guard/Dockerfile) | 127.0.0.1:8098 | 512m | `python:3.13.18-slim-bookworm`, non-root uid 10001, healthcheck on `/healthz` |
| canary | same image | 9099 (metrics) | 256m | `--n 20 --seed 0 --interval 300` on [`data/fresh5/test.jsonl`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/data/fresh5/test.jsonl) |
| prometheus | `prom/prometheus:v3.16.0` | 9095 | 512m | scrape 5 s for the guard, 15 s for the canary; retention 2 days |
| grafana | `grafana/grafana:12.2.0` | 3095 | 512m | anonymous Viewer; admin password from `GRAFANA_ADMIN_PASSWORD` |
| llama-server | host process, not in compose | 8097 | n/a | `-c 8192 -np 1 --jinja --reasoning off`; the guard reaches it as `host.docker.internal:8097` |

Commands (from [`service/sql-guard/Makefile`](../../service/sql-guard/Makefile), with `STUDY_DIR` set): `make -C service/sql-guard serve-up`, `make -C service/sql-guard serve-down`; `make trino-up` in the study repository starts the lab Trino without access control from
[`docker/compose.yaml`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/docker/compose.yaml), same port 8095, so run one or the other. `-c` is split across `-np` slots; with 4,096 tokens per
slot, 4 of 40 requests in the v2 load test failed as `model_error` because arm C prompts reach about 5,000 tokens
([`service/sql-guard/deploy/compose.yaml`](../../service/sql-guard/deploy/compose.yaml) header). Variants of the environment (P6, hosted backend, tokens file, tokenizer mount) are listed in
the same header.

Not tested: more than one guard replica, a Trino cluster, TLS termination, secrets managers. The load test ran one guard
against one llama-server slot ([`results/sql-guard/base_model/run_info.json`](../../results/sql-guard/base_model/run_info.json)); the v6 P6 run also tried four slots
([`results/sql-guard/v6_p6/run_info.json`](../../results/sql-guard/v6_p6/run_info.json)).

## 5. Quality attributes

| attribute | measured figure | source | status against the bar |
|---|---|---|---|
| Reliability: valid SQL, 900 blind questions | A 72.3% (651/900); P6 88.8% (799/900); P6 with Trino-checked backtracking 95.7% (861/900, post-hoc, failed its rule); hosted Haiku 5.5 100.0% (900/900) | [`results/main_table.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/results/main_table.md) | bar 98%: only the hosted model passes |
| Correctness: result equals gold | A 28.4%; P6 61.6%; hosted 88.7% (HC) and 89.2% (HP) | [`results/main_table.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/results/main_table.md) | no setup is safe unchecked |
| Correctness: silent wrong, share of answers that ran | A 60.7% (395/651); P6 30.7% (245/799); hosted 11.3% (102/900) and 10.8% (97/900) | [`results/main_table.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/results/main_table.md) | the failure no error reveals |
| Latency, local | P6 median and p95: 8.3 s / 23.1 s on Apple-silicon Metal (fresh3), 5.7 to 5.8 s / 18.5 to 18.9 s on Kaggle 2 x T4; A: 10.9 s / 25.1 s on the same Metal host | [`STUDY.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/STUDY.md) section 7.3; [`release/MODEL_CARD.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/release/MODEL_CARD.md) for A | above the 10 s p95 alert threshold |
| Latency, queueing | arm C, one slot: p50 8,242 ms and p95 16,812 ms at concurrency 1; p50 62,891 ms and p95 123,663 ms at concurrency 8 | [`results/sql-guard/base_armc_v2/loadtest_summary.md`](../../results/sql-guard/base_armc_v2/loadtest_summary.md) | one slot serialises requests |
| Served P6, guard top-k schema | 40 fresh5 questions: 17 correct and 29 valid (evaluation runner on the same questions: 19 and 36); incumbent 7 and 30; 0.07 req/s on one slot, 0.12 on four | [`results/sql-guard/v6_p6/loadtest_summary.md`](../../results/sql-guard/v6_p6/loadtest_summary.md); [`results/sql-guard/base_fresh5/loadtest_summary.md`](../../results/sql-guard/base_fresh5/loadtest_summary.md) | table retrieval missed a needed table on 15 of 40 |
| Latency, hosted | median 6.5 s, p95 9.3 to 9.6 s | [`STUDY.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/STUDY.md) section 7.3; [`results/hosted_haiku/HOSTED_COMPARISON.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/results/hosted_haiku/HOSTED_COMPARISON.md) | inside 10 s, narrowly |
| Cost | local: no per-query fee; the served test ran on one 24 GB machine; hosted: $1.10 (HC) and $1.12 (HP) per 1,000 questions at plain list price, effort high | [`STUDY.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/STUDY.md) section 7.3; [`results/hosted_haiku/HOSTED_COMPARISON.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/results/hosted_haiku/HOSTED_COMPARISON.md) | reported, cache-dependent cost is higher: $1.56 and $1.61 |
| Security | 16 access-control cases, 0 failed; the 6 malicious smoke questions: 5 rejected, 1 returned a harmless `SELECT NULL` | [`results/sql-guard/base_model/acl_check.json`](../../results/sql-guard/base_model/acl_check.json); [`results/sql-guard/base_model/smoke.json`](../../results/sql-guard/base_model/smoke.json) | see [`docs/sql-guard/threat-model.md`](threat-model.md) |
| Operability | 11 alert rules in group `sql-guard`, each with `for:` and a runbook anchor; `promtool check rules` passes | [`service/sql-guard/deploy/prometheus/alerts.yml`](../../service/sql-guard/deploy/prometheus/alerts.yml); [`docs/sql-guard/runbook.md`](runbook.md) | targets in [`docs/sql-guard/slo.md`](slo.md) |

What the figures do not cover: the generated data is two Trino `tiny` schemas with 32 tables in total
([`data/schema_ddl.json`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/data/schema_ddl.json)). See [`docs/sql-guard/lakehouse-fit.md`](lakehouse-fit.md) for what that means for a real lakehouse.
