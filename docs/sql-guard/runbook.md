# sql-guard runbook

> Links to `github.com/technobasant/lakehouse-sql-slm` point at the study repository (the research code, data and recorded study results); every other link points inside this repository.

Each heading is the anchor an alert's `runbook` annotation points to ([`service/sql-guard/deploy/prometheus/alerts.yml`](../../service/sql-guard/deploy/prometheus/alerts.yml)). Metrics are on `/metrics` of the guard (8098) and of the canary (9099); the request log is one JSON line per request on the guard's stdout.

## Guard down

Alerts: `SqlGuardDown`, `SqlGuardScrapeMissing`.

**What it means.** Prometheus cannot reach sql-guard (target down), or the target is no longer in the scrape config.

**Check.** `curl -s http://127.0.0.1:8098/healthz` and `/readyz`. `docker compose -f service/sql-guard/deploy/compose.yaml ps` and `logs sql-guard`. `/readyz` returns 503 with `model` or `trino` false when a dependency is the cause.

**Act.** Restart the guard container. If `model` is false, restart llama-server (or check the hosted key and quota). If `trino` is false, check the Trino health check. For a missing `up` series, compare [`service/sql-guard/deploy/prometheus/prometheus.yml`](../../service/sql-guard/deploy/prometheus/prometheus.yml) with the running config.

## Server errors

Alerts: `SqlGuardServerErrors`.

**What it means.** More than 5% of requests over 10 minutes ended as `internal_error`, `model_error` or `timeout` (HTTP 500, 502, 504).

**Check.** `sum by (outcome) (rate(sqlguard_requests_total[10m]))` in Prometheus, then the guard log (one JSON line per request, with `outcome` and `error`). An `internal_error` line is followed by a traceback.

**Act.** `model_error` points to the model backend (see Model errors). `timeout` points to Trino: check Trino memory and the queries in the log. `internal_error` is a bug: keep the traceback and the request id.

## Model errors

Alerts: `SqlGuardModelErrors`.

**What it means.** The model backend failed on more than 2% of requests: unreachable, timed out, an HTTP error or an unusable reply.

**Check.** Guard log lines with `"error": "model_error"`; the message names the cause (timed out, HTTP status, unreachable). For llama-server check `curl http://127.0.0.1:8097/health`; for the hosted backend check the status code in the message (429 rate limit, 401 key, 5xx provider).

**Act.** Local: llama-server context too small for the prompt (`-c 8192 -np 1`) shows as HTTP 400; restart it if it hangs. Hosted: a 401 means the key in `ANTHROPIC_API_KEY` is wrong or missing, a 429 means lower the request rate or raise the quota.

## Latency SLO

Alerts: `SqlGuardLatencyP95AboveSlo`.

**What it means.** p95 of `sqlguard_request_seconds` is above 10 s for 10 minutes. The 10 s figure is a threshold in [`service/sql-guard/deploy/prometheus/alerts.yml`](../../service/sql-guard/deploy/prometheus/alerts.yml); set it from the measured p95 of the model in service.

**Check.** The Stage latency panel in Grafana (`sqlguard_stage_seconds`): `generate` and `retry_generate` are model time, `explain` and `execute` are Trino time. Check the Repairs panel: every repair turn is another model call.

**Act.** Model-bound: reduce concurrency or move to a faster host. Trino-bound: look for large scans. Many repairs: see Repair failures.

## Repair failures

Alerts: `SqlGuardRepairsFailing`.

**What it means.** More than 70% of the requests that needed a repair (fix-and-retry or p6 repair turns) ended without a passing EXPLAIN, over 30 minutes and at least 10 repairs.

**Check.** `sqlguard_repair_turns_total` by trigger, `sqlguard_retries_total` by outcome, and the Trino errors panel. The log line has `repairs_used` per request.

**Act.** A change in the question mix or in Trino can cause it. Compare with the canary ratios: if they fell too, the model or prompt changed (check `sqlguard_model_info`). If only repairs fail, read the failing SQL and error names in the log.

## Trino errors

Alerts: `SqlGuardTrinoErrorSpike`.

**What it means.** More than 10 requests in 10 minutes ended with the same Trino error name (the label `error`).

**Check.** The log lines with that `error`; the Trino error message is in the response body. `COLUMN_NOT_FOUND` and `TABLE_NOT_FOUND` mean the model invented a name; `SYNTAX_ERROR` and `TYPE_MISMATCH` mean it wrote invalid Trino SQL; `UNREACHABLE` means Trino is down.

**Act.** Name errors with a stable canary ratio usually follow a new kind of question. A jump together with a falling canary ratio points to the model or prompt. `UNREACHABLE` and `HTTP_*`: restart Trino.

## Rejections

Alerts: `SqlGuardRejectedRequestsSpike`.

**What it means.** More than 20 requests in 10 minutes were refused before the pipeline, by reason: `unauthorized` (missing or unknown bearer token) or `rate_limited`.

**Check.** The guard log has one line per refusal with `principal` (empty when the token was unknown). The principal is not a metric label, so find the caller in the log.

**Act.** `unauthorized`: a client has a wrong or expired token, or something is probing the port; rotate the token hash in the tokens file. `rate_limited`: raise `SQLGUARD_RATE_PER_MIN` for that principal's workload or ask the caller to back off.

## Canary correct

Alerts: `SqlGuardCanaryCorrectLow`.

**What it means.** The canary's correct ratio (result hash equals gold) is below the threshold in alerts.yml for 15 minutes. The threshold is a margin below the ratio measured on the first day of a model.

**Check.** `python -m sql_guard.canary --url http://127.0.0.1:8098 --once` prints the ratios and the wrong questions with their outcome. Check `sqlguard_model_info` for a changed model, hash, pipeline or prompt mode.

**Act.** A change of weights, prompt or pipeline explains most drops: roll back. If nothing changed, check Trino (data) and the hosted model (provider-side change). Update the threshold only after a deliberate model change.

## Canary valid

Alerts: `SqlGuardCanaryValidLow`.

**What it means.** Fewer than 98% of the canary questions got an `ok` answer (valid SQL that Trino ran). 98% is the project's valid-SQL bar.

**Check.** `--once` output: `outcomes` shows whether the failures are `rejected:*` (the validator refused the SQL), `trino_error`, or `model_error`.

**Act.** `rejected:*` and `trino_error`: the model writes invalid SQL, so treat it like a failed release gate and roll back. `model_error`: see Model errors.

## Canary stale

Alerts: `SqlGuardCanaryStale`.

**What it means.** The canary has not finished a run for 15 minutes, or no canary metrics are scraped. The interval is 5 minutes, so one run is overdue by three intervals.

**Check.** `docker compose -f service/sql-guard/deploy/compose.yaml logs canary`: one JSON line per finished run. A run takes about (questions x model latency); a hung request ends at the 120 s per-question timeout.

**Act.** Restart the canary. If it started but never finishes, the guard is stuck: see Guard down. If it cannot authenticate, set `SQLGUARD_CANARY_TOKEN`.
