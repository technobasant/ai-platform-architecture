# Service level objectives

> Links to `github.com/technobasant/lakehouse-sql-slm` point at the study repository (the research code, data and recorded study results); every other link points inside this repository.

Scope: the SQL guard as deployed by [`service/sql-guard/deploy/compose.yaml`](../../service/sql-guard/deploy/compose.yaml). The study has no production traffic, so every target below is a
proposal. The only thresholds that are implemented are the ones in [`service/sql-guard/deploy/prometheus/alerts.yml`](../../service/sql-guard/deploy/prometheus/alerts.yml); each SLO names the alert
that backs it. Figures carry their source file.

**The measured pipelines do not meet the valid-SQL objective.** On 900 blind questions the valid-SQL share is 72.3% for the
incumbent setup A (651/900) and 88.8% for P6 (799/900), against a bar of 98%. Only the hosted Anthropic Claude Haiku 5.5
setups reach it, at 100.0% (900/900) ([`results/main_table.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/results/main_table.md)). The local pipelines also do not meet the p95 latency
objective (section 2).

## 1. Objectives at a glance

| SLO | SLI (metric) | target | window | backing alert (`alerts.yml`) |
|---|---|---|---|---|
| Availability | share of requests not ending as `internal_error`, `model_error` or `timeout` (`sqlguard_requests_total`) | 99.0%, proposed | 30 days | `SqlGuardDown`, `SqlGuardScrapeMissing`, `SqlGuardServerErrors`, `SqlGuardModelErrors` |
| Latency | p95 of `sqlguard_request_seconds` | at most 10 s | 10-minute windows | `SqlGuardLatencyP95AboveSlo` |
| Valid SQL | `sqlguard_canary_valid_ratio` | at least 0.98, the study's bar | per canary run | `SqlGuardCanaryValidLow` |
| Correct answers | `sqlguard_canary_correct_ratio` | at least 0.5, the alert threshold | per canary run | `SqlGuardCanaryCorrectLow` |
| Freshness of the evidence | `sqlguard_canary_last_run_timestamp_seconds` | a run within 900 s | continuous | `SqlGuardCanaryStale` |

The 99.0% and the choice of windows are design choices that were not measured. The 10 s, 0.98 and 0.5 values are the
thresholds already in `alerts.yml`; 0.98 is the study's preregistered bar ([`STUDY.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/STUDY.md) section 3).

## 2. SLIs and arithmetic

### Availability

- Good request: any outcome except `internal_error`, `model_error` and `timeout`. `ok`, `rejected:<reason>` and `trino_error`
  count as good, because the service answered correctly (HTTP 200 or 422, [`service/sql-guard/sql_guard/app.py`](../../service/sql-guard/sql_guard/app.py)). They count as bad for the
  valid-SQL SLO.
- PromQL: `1 - sum(increase(sqlguard_requests_total{outcome=~"internal_error|model_error|timeout"}[30d])) / sum(increase(sqlguard_requests_total[30d]))`.
- Error budget at 99.0%: 1% of requests. As full-outage time: 30 days is 43,200 minutes, 1% is 432 minutes, 7.2 hours.
- Burn rate. `SqlGuardServerErrors` fires at more than 5% bad requests over 10 minutes, held for 10 minutes. 5% against a 1%
  budget is a burn rate of 5, which empties a 30-day budget in 6 days. Burns between 1% and 5% raise no alert; there is no
  multi-window burn-rate alert in `alerts.yml`.
- `SqlGuardDown` and `SqlGuardScrapeMissing` cover a dead or unscraped guard (`up{job="sql-guard"}`), where the request
  counters stop moving and the ratio would be undefined.
- Measured: no long-running traffic. Load tests of 40 questions each: base model arm C on the v2 test, 38 of 40 `ok` at
  concurrency 1 ([`results/sql-guard/base_armc_v2/loadtest_summary.md`](../../results/sql-guard/base_armc_v2/loadtest_summary.md)); on fresh5, P6 29 to 30 of 40 `ok` and the incumbent 30
  of 40 ([`results/sql-guard/v6_p6/`](../../results/sql-guard/v6_p6/), [`results/sql-guard/base_fresh5/`](../../results/sql-guard/base_fresh5/)). With 4,096 context tokens per llama-server slot, 4 of 40 v2 test
  requests failed as `model_error` ([`service/sql-guard/deploy/compose.yaml`](../../service/sql-guard/deploy/compose.yaml) header); that is the main known source of this error class.
- The shipped Prometheus keeps 2 days of data ([`service/sql-guard/deploy/compose.yaml`](../../service/sql-guard/deploy/compose.yaml)), so a 30-day SLI cannot be evaluated by it. A 30-day
  objective needs longer retention or recording rules shipped to long-term storage.

### Latency

- PromQL: `histogram_quantile(0.95, sum by (le) (rate(sqlguard_request_seconds_bucket[10m])))`. The histogram covers the whole
  request, including repair turns; its top buckets are 30 s and 60 s ([`service/sql-guard/sql_guard/metrics.py`](../../service/sql-guard/sql_guard/metrics.py)).
- Proposed budget: 1% of 10-minute windows, 432 minutes per 30 days (design choice, not measured).
- Measured, local: P6 median and p95 8.3 s / 23.1 s on the Apple-silicon Metal host (fresh3) and 5.7 to 5.8 s / 18.5 to
  18.9 s on Kaggle 2 x T4; A 10.9 s / 25.1 s on the same Metal host ([`STUDY.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/STUDY.md) sections 7.3 and 7.4; [`release/MODEL_CARD.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/release/MODEL_CARD.md) for the p95 of A). Base model arm C, one slot: p95
  16,812 ms at concurrency 1, 60,890 ms at 4 and 123,663 ms at 8 ([`results/sql-guard/base_armc_v2/loadtest_summary.md`](../../results/sql-guard/base_armc_v2/loadtest_summary.md)).
  Behind the guard on fresh5 (40 questions): P6 p50 11.8 s, p95 31.2 s at concurrency 1, and p95 76.4 s at 4 with four
  slots ([`results/sql-guard/v6_p6/loadtest_summary.md`](../../results/sql-guard/v6_p6/loadtest_summary.md)). Neither local pipeline meets 10 s at p95.
- Measured, hosted: median 6.5 s, p95 9.3 to 9.6 s ([`STUDY.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/STUDY.md) section 7.3), inside the objective by a narrow margin.

### Valid SQL

- SLI: `sqlguard_canary_valid_ratio`, the share of canary questions the guard answered `ok`.
- The canary asks 20 questions per run (`--n 20`, [`service/sql-guard/deploy/compose.yaml`](../../service/sql-guard/deploy/compose.yaml)), so the ratio moves in steps of 0.05 and 0.98 means
  20 of 20. One failure gives 0.95 and trips the alert after `for: 15m`, about three consecutive 300 s runs. This follows
  from the arithmetic, not from a measurement.
- Aggregate budget at 98%: 2% of the 172,800 canary questions in 30 days (20 per run, one run every 300 s), that is 3,456
  invalid answers. The alert is stricter than that budget, because it fires on a single invalid answer persisting.
- The sample is fixed (`--seed 0`, "keep it fixed so runs are comparable", [`service/sql-guard/sql_guard/canary.py`](../../service/sql-guard/sql_guard/canary.py)) and [`data/fresh5/test.jsonl`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/data/fresh5/test.jsonl) is
  no longer blind. The ratio therefore detects a change in the stack (model, prompt, Trino, guard); it does not estimate a
  rate. If the generator's true valid rate is the pooled 88.8%, the chance that a fixed random sample of 20 is all valid is
  0.888^20, about 0.093; at 72.3% it is about 0.0015; at 95.7% (backtracking, post-hoc) about 0.415. Expect
  `SqlGuardCanaryValidLow` to fire, and stay firing, for A and P6. Hosted setups were 100.0% valid ([`results/main_table.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/results/main_table.md)).
- Valid is not correct. A query can pass the guard, `EXPLAIN` and execution and still return the wrong rows.

### Correct answers

- SLI: `sqlguard_canary_correct_ratio`, the share of canary questions with `ok` and a result hash equal to gold.
- Measured on 900 blind questions: A 28.4%, P6 61.6%, hosted 88.7% and 89.2% ([`results/main_table.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/results/main_table.md)). Against a 0.5 target
  A fails and P6 and the hosted setups pass.
- Same caveat as above: with a fixed sample of 20 the ratio is a regression detector. If the true rate is 61.6%, the chance
  that a given sample scores 9 or fewer correct (below 0.5) is about 0.099; at 28.4% it is about 0.966 (binomial arithmetic
  on the pooled rates).

### Freshness of the canary

- `SqlGuardCanaryStale` fires when `time() - max(sqlguard_canary_last_run_timestamp_seconds) > 900`, or the metric is absent,
  for 10 minutes. The canary interval is 300 s start to start.
- At the measured median of 8.2 s per question (base model, one slot, [`results/sql-guard/base_armc_v2/loadtest_summary.md`](../../results/sql-guard/base_armc_v2/loadtest_summary.md)), 20
  questions take about 165 s, over half of the interval, and the canary competes with users for the single slot
  (`-np 1`, [`service/sql-guard/deploy/compose.yaml`](../../service/sql-guard/deploy/compose.yaml)). Arithmetic, not a measurement of the canary itself.
- With a hosted backend each run is billed: 172,800 questions in 30 days at $1.10 per 1,000 is about $190
  ([`results/hosted_haiku/HOSTED_COMPARISON.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/results/hosted_haiku/HOSTED_COMPARISON.md), plain list price; cache effects excluded).

## 3. Do the measured setups meet the objectives

| objective | A (base 4B, arm C) | P6 (v6 fine-tune) | hosted Haiku 5.5 (HC, HP) |
|---|---|---|---|
| Availability 99.0% | not measured | not measured | not measured |
| p95 at most 10 s | no: 25.1 s on Metal, 18.5 to 21.0 s on Kaggle ([`release/MODEL_CARD.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/release/MODEL_CARD.md), [`REPORT.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/REPORT.md)) | no: 23.1 s and 18.5 to 18.9 s | yes: 9.3 to 9.6 s |
| Valid SQL at least 0.98 | no: 72.3% | no: 88.8% | yes: 100.0% |
| Correct at least 0.5 | no: 28.4% | yes: 61.6% | yes: 88.7% and 89.2% |

Sources: [`results/main_table.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/results/main_table.md), [`STUDY.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/STUDY.md) section 7.3, [`release/MODEL_CARD.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/release/MODEL_CARD.md), [`REPORT.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/REPORT.md), [`results/hosted_haiku/HOSTED_COMPARISON.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/results/hosted_haiku/HOSTED_COMPARISON.md). Hosted figures come from an
offline run of the evaluation harness, not from the deployed guard.

## 4. Alert reference

Every alert has a `for:` clause and a runbook anchor in [`docs/sql-guard/runbook.md`](runbook.md).

| alert | condition | for | severity | runbook anchor |
|---|---|---|---|---|
| `SqlGuardDown` | `up{job="sql-guard"} == 0` | 2m | critical | `guard-down` |
| `SqlGuardScrapeMissing` | `absent(up{job="sql-guard"})` | 5m | critical | `guard-down` |
| `SqlGuardServerErrors` | internal_error, model_error and timeout above 5% of requests, 10m rate | 10m | critical | `server-errors` |
| `SqlGuardModelErrors` | model_error above 2% of requests, 10m rate | 10m | warning | `model-errors` |
| `SqlGuardLatencyP95AboveSlo` | p95 of `sqlguard_request_seconds` above 10 s, 10m | 10m | warning | `latency-slo` |
| `SqlGuardRepairsFailing` | failed share of `sqlguard_retries_total` above 0.7 over 30m, at least 10 repairs | 30m | warning | `repair-failures` |
| `SqlGuardTrinoErrorSpike` | increase of `sqlguard_trino_errors_total` above 10 per error name, 10m | 5m | warning | `trino-errors` |
| `SqlGuardRejectedRequestsSpike` | increase of `sqlguard_rejections_total` above 20 per reason, 10m | 5m | warning | `rejections` |
| `SqlGuardCanaryCorrectLow` | `sqlguard_canary_correct_ratio < 0.5` | 15m | warning | `canary-correct` |
| `SqlGuardCanaryValidLow` | `sqlguard_canary_valid_ratio < 0.98` | 15m | critical | `canary-valid` |
| `SqlGuardCanaryStale` | last canary run older than 900 s, or metric absent | 10m | warning | `canary-stale` |

Other series the guard exports, none of them an SLI today ([`service/sql-guard/sql_guard/metrics.py`](../../service/sql-guard/sql_guard/metrics.py)): `sqlguard_stage_seconds{stage}` with
stages `retrieve`, `generate`, `validate`, `explain`, `execute`, `retry_generate`; `sqlguard_prompt_tokens`;
`sqlguard_completion_tokens`; `sqlguard_repair_turns_total{trigger}`; `sqlguard_inflight_requests`; `sqlguard_model`
(backend, model, model_sha256, pipeline, prompt_mode); and the canary series `sqlguard_canary_questions`,
`sqlguard_canary_run_duration_seconds` and `sqlguard_canary_runs_total`.

## 5. Proposed error-budget policy (not implemented)

- Budget left above half: normal change flow.
- Budget below half, or a critical alert fired twice in a window: changes limited to fixes for the failing objective.
- Budget exhausted: freeze model, prompt and Trino changes until the objective recovers; record the cause in
  [`docs/sql-guard/runbook.md`](runbook.md).

For options A and P6 of [`decisions/0017-sql-generator-model.md`](../../decisions/0017-sql-generator-model.md) the valid-SQL objective cannot be met on the measured evidence, so a
budget policy would be permanently exhausted. Treat their valid and correct ratios as quality measurements with a warning,
not as a paging objective, and keep the drafting-aid framing in the product.
