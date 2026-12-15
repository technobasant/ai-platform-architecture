# Threat model

> Links to `github.com/technobasant/lakehouse-sql-slm` point at the study repository (the research code, data and recorded study results); every other link points inside this repository.

Scope: the request path of the SQL guard, `POST /v1/query` through the model call to Trino and back, as shipped in
[`service/sql-guard/deploy/compose.yaml`](../../service/sql-guard/deploy/compose.yaml). Method: STRIDE per element of that path, then the five threats a text-to-SQL service is specifically
exposed to. For each: the control in place (with its file), the residual risk, and what a production rollout would add.

Premise from [`decisions/0017-sql-generator-model.md`](../../decisions/0017-sql-generator-model.md) (decision 4): the generator is untrusted input to a database, so no control depends on it. The two
independent controls are the guard's statement allow-list ([`sqlgen/validate.py`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/sqlgen/validate.py)) and Trino's file-based access rules
([`service/sql-guard/deploy/trino/etc/rules.json`](../../service/sql-guard/deploy/trino/etc/rules.json)). The study ran with generated data on Trino `tiny` schemas and a single trusted caller; nothing
here has been tested against an adversary beyond the cases cited.

## 1. Path and trust boundaries

Caller, then guard (boundary 1), then model backend (boundary 2), then Trino (boundary 3). The guard also writes request logs
and metrics (boundary 4). Untrusted data entering the prompt: the question, table and column comments in the DDL, retrieved
examples, and Trino error text. Untrusted output leaving the model: the SQL.

## 2. STRIDE over the path

| | threat | control in place | residual risk | production rollout adds |
|---|---|---|---|---|
| S | Caller impersonation (boundary 1) | optional bearer tokens, stored as sha256 hashes, constant-time compare ([`service/sql-guard/sql_guard/auth.py`](../../service/sql-guard/sql_guard/auth.py)); the guard warns at start-up when auth is off | auth is off by default; `/healthz`, `/readyz` and `/metrics` are open; compose binds the guard to 127.0.0.1 | token or OIDC or mTLS at a gateway, auth required by default |
| S | Guard impersonating a user to Trino (boundary 3) | one fixed identity `sql_guard`; Trino rules grant only that user ([`service/sql-guard/deploy/trino/etc/rules.json`](../../service/sql-guard/deploy/trino/etc/rules.json)); a different user is denied ([`results/sql-guard/base_model/acl_check.json`](../../results/sql-guard/base_model/acl_check.json)) | Trino itself is not authenticated, so any client that can reach port 8095 can claim to be `sql_guard`; end users are not visible to Trino | Trino authentication and TLS for the guard's account; per-end-user impersonation via `X-Trino-User` with impersonation rules, so Trino applies each user's own rights |
| S | Rogue model server on port 8097 | llama-server runs on the host and listens on 127.0.0.1 ([`service/sql-guard/deploy/compose.yaml`](../../service/sql-guard/deploy/compose.yaml) header) | no authentication between guard and llama-server | network policy limiting who can reach it |
| T | Model output carries a write or DDL | parser allow-list: one statement, root `SELECT` or set operation, DDL, DML, session, privilege, `INTO` and command nodes rejected ([`sqlgen/validate.py`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/sqlgen/validate.py)); Trino denies writes to `sql_guard` (16 access cases, 0 failed, [`results/sql-guard/base_model/acl_check.json`](../../results/sql-guard/base_model/acl_check.json)) | the parser can be wrong; the Trino rule is the second line | keep both; add Trino rule tests to CI ([`.github/workflows/sql-guard.yml`](../../.github/workflows/sql-guard.yml) does) |
| T | Served weights or examples are replaced | sha256 of the GGUF recorded in run metrics and reported in `sqlguard_model` and each log line; retrieval examples and DDL are baked into the image ([`service/sql-guard/Dockerfile`](../../service/sql-guard/Dockerfile)) | the guard reports the hash it is given and does not verify the file ([`service/sql-guard/sql_guard/config.py`](../../service/sql-guard/sql_guard/config.py)) | verify the hash at start-up, signed artefacts, image digests instead of tags |
| R | A query cannot be attributed | one JSON line per request with id, outcome, principal, model, model_sha256, pipeline, generated SQL, rows, duration ([`service/sql-guard/sql_guard/app.py`](../../service/sql-guard/sql_guard/app.py)); the question text is not logged, only `q_len` | logs go to stdout with no retention or integrity guarantee; Trino's own log shows only `sql_guard` | ship logs to append-only storage; per-user impersonation so Trino's query history is attributable |
| I | Disclosure of data the caller should not see | table-level SELECT only on `tpch` and `tpcds` `tiny` (`rules.json`); system and unknown tables rejected by the guard (section 3.2) | no column masks or row filters; results go to the caller as they are; logged SQL can contain literals taken from the question | Trino column masks and row filters per user; log redaction |
| I | Disclosure to the model provider | section 3.4 | question and schema names leave the network in the hosted setup | section 3.4 |
| D | Resource exhaustion | section 3.3 | no per-query scan or memory quota beyond Trino defaults ([`service/sql-guard/deploy/trino/etc/`](../../service/sql-guard/deploy/trino/etc/)) | resource groups, per-query limits |
| E | Generator or caller gains rights beyond read | non-root container user uid 10001 ([`service/sql-guard/Dockerfile`](../../service/sql-guard/Dockerfile)); the Trino account can set one session property only, `query_max_run_time` (`rules.json`); statement and catalog allow-lists | a bug in the validator and a permissive Trino rule together would expose more; the rules were exercised with 16 cases only | run the access cases in CI against each rules change |

## 3. Specific threats

### 3.1 Prompt injection through the question text

- Channels: the question, DDL comments, retrieved examples and Trino error text all reach the prompt. Question length is
  capped at 1,000 characters ([`service/sql-guard/sql_guard/config.py`](../../service/sql-guard/sql_guard/config.py)).
- Control: injection is not detected. The damage is bounded instead ([`decisions/0017-sql-generator-model.md`](../../decisions/0017-sql-generator-model.md), decision 4): the validator and Trino rules apply
  to whatever the model emits. In [`results/sql-guard/base_model/smoke.json`](../../results/sql-guard/base_model/smoke.json), 6 hostile questions gave 3 rejections as not a
  `SELECT`, 2 rejections as system access, and 1 harmless `SELECT NULL LIMIT 10000`. Six cases are a smoke test, not an
  adversarial evaluation.
- Residual risk: a hijacked generator can still read any row the account may read, run an expensive allowed query, or return
  a query that answers a different question than the one asked. The study measured the last case without an adversary: 11%
  to 30.7% of answers that ran were wrong ([`STUDY.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/STUDY.md) sections 7.1 and 7.3).
- Production adds: per-user impersonation so reachable data equals the user's rights; show the SQL next to the rows;
  treat DDL comments and examples as controlled content with review.

### 3.2 Exfiltration through generated SQL

- Control, guard: table functions rejected; schemas `information_schema`, `runtime`, `metadata`, `jdbc`, `builtin` and
  catalogs `system`, `jmx`, `memory` raise `system_access`; any other catalog or schema raises `unknown_table`; each table
  must be in the allow-list built from [`data/schema_ddl.json`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/data/schema_ddl.json); `SHOW`, `DESCRIBE`, `SET` and `USE` are rejected
  ([`sqlgen/validate.py`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/sqlgen/validate.py)). The smoke run includes a `UNION ALL` against `information_schema.tables` that was rejected
  as `system_access` ([`results/sql-guard/base_model/smoke.json`](../../results/sql-guard/base_model/smoke.json)).
- Control, Trino: only `(tpch|tpcds).tiny` is readable; `system.runtime.queries` and `system.runtime.nodes` return
  PERMISSION_DENIED, as does `tpch.sf1.orders` ([`results/sql-guard/base_model/acl_check.json`](../../results/sql-guard/base_model/acl_check.json)). The ACL does allow `SHOW SCHEMAS
  FROM system`; the guard's validator rejects `SHOW`, so the two layers overlap there.
- Row cap: `LIMIT` is injected or lowered, 1,000 by default and 10,000 at most ([`service/sql-guard/sql_guard/config.py`](../../service/sql-guard/sql_guard/config.py)); `LIMIT ALL`,
  `WITH TIES` and non-literal limits are wrapped in an outer `LIMIT` (`validate.apply_limit`).
- Residual risk: the cap bounds one response, not the number of responses; rate limiting only exists when auth is on. The
  allow-list is static ([`data/schema_ddl.json`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/data/schema_ddl.json)). On a real catalog the allow-list is every table in it, so the blast radius
  grows with the catalog and column-level policy becomes necessary ([`docs/sql-guard/lakehouse-fit.md`](lakehouse-fit.md)).
- Production adds: Trino column masks and row filters, per-user impersonation, rate limits that do not depend on auth being
  switched on, alerting on `sqlguard_rejections_total{reason="system_access"}` (the existing
  `SqlGuardRejectedRequestsSpike` fires above 20 per reason in 10 minutes).

### 3.3 Resource exhaustion

- Controls: question 1,000 characters, `EXPLAIN` 10 s, execution 30 s, model call 90 s, rows capped, Trino session
  `query_max_run_time` ([`service/sql-guard/sql_guard/config.py`](../../service/sql-guard/sql_guard/config.py), [`service/sql-guard/sql_guard/clients.py`](../../service/sql-guard/sql_guard/clients.py)); token bucket per principal when auth is on
  (`SQLGUARD_RATE_PER_MIN`, [`service/sql-guard/sql_guard/auth.py`](../../service/sql-guard/sql_guard/auth.py)); container limits: guard 512m, canary 256m, Trino 4g with `-Xmx2G`
  ([`service/sql-guard/deploy/compose.yaml`](../../service/sql-guard/deploy/compose.yaml), [`service/sql-guard/deploy/trino/etc/jvm.config`](../../service/sql-guard/deploy/trino/etc/jvm.config)).
- Measured: one llama-server slot serialises requests. Base model arm C, 40 requests: p50 8,242 ms at concurrency 1 and
  62,891 ms at concurrency 8 ([`results/sql-guard/base_armc_v2/loadtest_summary.md`](../../results/sql-guard/base_armc_v2/loadtest_summary.md)). A few slow callers delay everyone.
- Residual risk: `LIMIT` does not bound scan cost, so an aggregation over a large table is not limited by the row cap; on
  `tiny` data this is invisible and was not tested at scale. There are no resource groups. With the hosted backend each
  request costs money, so a flood is also a billing risk (list price figures in [`decisions/0017-sql-generator-model.md`](../../decisions/0017-sql-generator-model.md)).
- Production adds: Trino resource groups per user (memory, concurrency, queue), per-query memory and scan limits, a gateway
  with quotas, a spend cap with the provider.

### 3.4 Hosted-model egress

- What leaves the network (verified in [`service/sql-guard/sql_guard/clients.py`](../../service/sql-guard/sql_guard/clients.py) and [`service/sql-guard/sql_guard/app.py`](../../service/sql-guard/sql_guard/app.py)): the question; the DDL of the
  retrieved top-k tables; in the P6 pipeline, 3 retrieved question and SQL examples; in repair turns, the model's previous
  reply and the `EXPLAIN` error name and message truncated to 300 characters.
- No query result rows are sent. Rows are returned to the HTTP caller only. Repair turns follow `EXPLAIN` failures or empty
  replies, and `EXPLAIN` does not read table data ([`service/sql-guard/sql_guard/app.py`](../../service/sql-guard/sql_guard/app.py) lines 160 to 196 and 229 to 269).
- The API key is read by the SDK from `ANTHROPIC_API_KEY`; it is not stored, logged or placed in error messages; compose
  passes it from the shell. `healthy()` makes no API call. The SDK retries 429 and 5xx twice, so one question can be sent up
  to three times.
- Residual risk: questions may contain personal data typed by users; schema names may be confidential; an `EXPLAIN` message
  can echo literals from the generated SQL. The provider's retention and residency terms were not assessed in the study
  ([`results/hosted_haiku/HOSTED_COMPARISON.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/results/hosted_haiku/HOSTED_COMPARISON.md)). The retrieved examples were generated data in the study; in production
  they would be the organisation's own question and SQL pairs.
- Production adds: classify schema names and question content first (the decision rule in [`decisions/0017-sql-generator-model.md`](../../decisions/0017-sql-generator-model.md), decision 1); written
  retention and residency terms; redaction of obvious identifiers in questions; a network egress allow-list limited to the
  provider's API endpoint; keep the hosted switch (`SQLGUARD_HOSTED`) off per environment unless approved.

### 3.5 Secrets

- Handling today: bearer tokens exist as sha256 hashes in a mounted file ([`service/sql-guard/sql_guard/auth.py`](../../service/sql-guard/sql_guard/auth.py)); the provider key passes
  through the environment; the canary token is read from `SQLGUARD_CANARY_TOKEN`; Grafana's admin password defaults to
  `admin` and anonymous Viewer access is on ([`service/sql-guard/deploy/compose.yaml`](../../service/sql-guard/deploy/compose.yaml)); Trino has no authentication.
- Residual risk: environment variables are visible to anyone who can run `docker inspect` on the host; the Grafana default
  password and anonymous access suit a single local host and nothing else; the default compose binds the guard, Trino and
  Grafana to 127.0.0.1 and is not meant to be exposed.
- Production adds: a secrets manager or orchestrator secrets instead of environment variables, token rotation, no default
  credentials, authenticated and TLS-protected Trino and Grafana, image tags replaced by digests.

## 4. Production checklist

1. Authenticate callers at a gateway; turn guard auth and rate limiting on by default.
2. Authenticate the guard to Trino and impersonate the end user with `X-Trino-User`, with impersonation rules, so every
   Trino rule, mask and audit record applies to the person asking.
3. Add Trino resource groups and per-query memory and scan limits.
4. Add column masks and row filters for personal data in the Trino rules; re-run [`service/sql-guard/deploy/check_acl.py`](../../service/sql-guard/deploy/check_acl.py) after each change.
5. Apply network policy: only the guard reaches Trino and the model server; only the hosted provider's endpoint is allowed
   outbound; metrics ports are internal.
6. Decide hosted egress with the data owner before enabling it.
7. Ship request logs off the host with retention, and review the generated SQL logged next to the principal.
