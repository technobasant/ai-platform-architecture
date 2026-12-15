# 0017. SQL over the lakehouse: a hosted small model behind the guard for unattended use, the fine-tuned 4B only where the SQL is read

- Status: Accepted
- Date: 2026-12-15
- Deciders: data lead, security lead; proposed by the architect
- Evidence: slm_local_best, slm_hosted, slm_silent_wrong, slm_hosted_cost, aia_sqlguard_served

## Context

Staff ask questions of the Trino lakehouse in plain language. A generator turns each question
into one Trino statement; a guard in front of Trino ([`service/sql-guard/`](../service/sql-guard/))
parses it, accepts one read-only `SELECT` on allow-listed tables, adds a row limit, checks it
with `EXPLAIN` and runs it as a read-only Trino user. The guard and the identity do not depend
on the generator; this decision is about the generator only.

The question was whether a 4-billion-parameter open model, fine-tuned on free GPUs and run on
the company's own hardware, could be that generator with no person reading the SQL. It was
answered by a preregistered study,
[lakehouse-sql-slm](https://github.com/technobasant/lakehouse-sql-slm) (paper:
[`STUDY.md`](https://github.com/technobasant/lakehouse-sql-slm/blob/main/STUDY.md)). Its bar,
fixed before any run: 98% of answers valid SQL on a blind set, at least 10 points more correct
answers than the best prompt-only setup, and no difficulty tier more than 2 points worse. Eight
rounds produced six trained models; none reached the bar, and two ceiling checks showed further
training could not. Pooled over 900 blind questions (three sets, 36 templates, 95% intervals
resampling whole templates):

| generator | correct | valid SQL | wrong, of the answers that ran |
|---|---:|---:|---:|
| A: base Qwen3.5-4B, 3 examples, 5 Trino rules, 1 retry | 28.4% [20.9, 36.4] | 72.3% | 60.7% |
| P6: v6 fine-tune, 3 retrieved examples, up to 3 repairs | 61.6% [52.0, 71.0] | 88.8% | 30.7% |
| HC: Claude Haiku 5.5, the A prompt, 1 retry | 88.7% [82.8, 93.6] | 100.0% | 11.3% |
| HP: Claude Haiku 5.5, the P6 pipeline | 89.2% [83.2, 94.3] | 100.0% | 10.8% |

The hosted model ran with reasoning at effort high; every local arm ran with reasoning off.
That is a difference of setup, not of protocol: prompts, validator, Trino and scorer were the
same.

The study scored answers with an evaluation runner that shows the model every table. Behind
the guard, which shows only the 5 tables its retriever ranks highest, P6 lost more: on the same
40 blind questions it answered 17 correctly and 29 validly, against 19 and 36 in the runner
(A: 7 correct behind the guard). Retrieval missed a needed table on 15 of the 40, and 5 of the
7 lost answers are among them. One 24 GB machine served about one user: 0.07 requests a second
on one model slot and 0.12 on four, with the median at 4 concurrent users at 25 to 34 s. The
canary measured 80% valid and 45% correct; both of its alerts would fire
([`results/sql-guard/`](../results/sql-guard/), [operating notes](../docs/sql-guard/)).

## Decision drivers

- No person reads the SQL in self-service: valid SQL at or above 98%, and a silent-wrong rate
  a reader of the answer can live with.
- What leaves the network. A hosted generator receives the question, the DDL of the candidate
  tables, retrieved examples, and in repair turns its own earlier reply plus Trino's error name
  and message cut to 300 characters; never result rows.
- p95 latency under 10 s ([`docs/sql-guard/slo.md`](../docs/sql-guard/slo.md)) at more than a
  handful of concurrent users.
- Operating load: model files, a GPU server and retraining when schemas drift, against an API
  dependency with version pinning, rate limits and a price.

## Options

| | Valid SQL (bar 98%) | Correct | Leaves the network | p95, one user | Per 1,000 questions |
|---|---:|---:|---|---:|---:|
| A: base 4B, prompt only | 72.3% | 28.4% | nothing | 25.1 s | hardware |
| P6: fine-tuned 4B | 88.8% | 61.6% | nothing | 23.1 s | hardware |
| **HC: Claude Haiku 5.5** | **100.0%** | **88.7%** | question, table DDL, error text | 9.3 s | $1.10 |
| Human-written or certified queries only | not measured | not measured | nothing | n/a | analyst time |

Local p95 figures are from one Apple-silicon machine on the fresh3 blind set; hosted latency is
the provider's, over six parallel streams. Hosted cost is Anthropic's list price with no prompt
cache, at effort high; $0.87 at effort low, which scored the same on the set it was measured on.
At 10,000 questions a day that is about $11 a day. Hosted median latency was 6.5 s. Trino-checked
backtracking lifted P6 to 95.7% valid (861 of 900) but failed the rule written before it ran
(17, 7 and 15 invalid per 300 against at most 6), so it is not an option.

## Decision

1. **Self-service with no SQL reader:** Claude Haiku 5.5 behind the guard, at effort high, the
   model version pinned, and only once the security lead has classified the schema names and
   question text as allowed to leave and accepted the provider's retention and residency terms, which the study did not assess.
   Answers that feed a decision show the SQL or come from certified queries: about 1 in 9 of
   the hosted model's answers that run is wrong, and nothing in the result says so.
2. **Analyst drafting aid, SQL shown and checked:** P6 locally. 89% of its drafts run and 62%
   are right; the analyst catches the rest. This is also the option for estates where schema
   names may not leave.
3. **The 4B model is not used unattended,** fine-tuned or not. A is not used at all: P6 beats it
   on every measure that was taken.
4. **The guard stays in front of every generator.** Its controls (one read-only statement, the
   allow-list, the read-only Trino identity, the row and time limits) do not depend on the
   model and are not relaxed for a better one.

## Consequences

- A hosted dependency enters the query path: availability, rate limits, price changes and model
  retirement. When the provider fails or times out, the guard answers HTTP 502 `model_error` (tested with a stubbed client); there is no automatic fallback
  to the local model, because the local model does not meet the bar the fallback would serve.
- A front end that hides the SQL turns the silent-wrong share into a user-facing risk: 11% of
  the hosted model's answers that run, 30.7% of P6's.
- The critical canary alert (`SqlGuardCanaryValidLow`, valid below 98%) describes a target the
  local generator does not meet. The shipped rules in `service/sql-guard/deploy/prometheus/alerts.yml`
  fit the hosted generator; a drafting-aid deployment of P6 sets that rule to warning, so it
  does not page every night.
- Running the canary against the hosted model is billed: 20 questions every 5 minutes is about
  $190 a month at $1.10 per 1,000.
- The drafting aid needs a GPU server with continuous batching before it serves more than one
  or two analysts at a time; the test machine queued at four.
- The guard's retriever, not the model, becomes the next limit on a real catalog: it missed a
  needed table on 15 of 40 questions over 32 tables. Recall is measured on the real catalog
  before a pilot ([`docs/sql-guard/lakehouse-fit.md`](../docs/sql-guard/lakehouse-fit.md)).
- Every figure here is from the tpch and tpcds `tiny` schemas and the public UniQL Trino set;
  none is from a production catalog. On UniQL the hosted model also led (55.5% correct, 99.3%
  valid, against 47.7% and 94.3% for the best local model); BIRD dev, its source, has been
  public since 2023, so the hosted model may have seen it.

## Revisit when

A local pipeline reaches 98% valid SQL on a fresh blind set under a gate written before the
run; the study's preregistered replication (a second training seed, a reasoning-on local arm)
changes the ranking; the provider's price, model, rate limits or terms change; the schema names and questions of the
target estate are classified differently for egress; the hosted generator's canary valid ratio
stays below 98% for more than a day; or a pilot on the real catalog
measures retrieval recall, valid SQL or silent-wrong rates materially different from the above.

## Evidence

<!-- evidence:start -->
- **61.6% correct, 88.8% valid** blind Trino questions answered by the best local pipeline, a fine-tuned Qwen3.5-4B with three retrieved examples and up to three repair turns, against a 98% valid-SQL bar fixed before the runs; the prompt-only base model scored 28.4% and 72.3%. 900 questions from three blind generated sets (36 templates) on Trino 484 over the tpch and tpcds tiny schemas; correct means the result set equals the gold result set; 95% intervals resampling whole templates, 52.0 to 71.0% and 82.4 to 94.1%; eight preregistered rounds, none met the bar. Source: [lakehouse-sql-slm/results/main_table.md](https://github.com/technobasant/lakehouse-sql-slm/blob/main/results/main_table.md)
- **88.7% correct, 900 of 900 valid** the same questions answered by Claude Haiku 5.5 with the base model's prompt, validator and scorer. As above; reasoning at effort high, where every local arm ran with it off; 89.2% correct and 900 of 900 valid with the fine-tuned pipeline's prompt. Source: [lakehouse-sql-slm/results/main_table.md](https://github.com/technobasant/lakehouse-sql-slm/blob/main/results/main_table.md)
- **30.7% and 11.3%** answers that ran on Trino and returned a wrong result, for the fine-tuned pipeline and for Claude Haiku 5.5; 60.7% for the prompt-only base model. As above: 245 of 799, 102 of 900 and 395 of 651 answers Trino ran. Source: [lakehouse-sql-slm/results/main_table.md](https://github.com/technobasant/lakehouse-sql-slm/blob/main/results/main_table.md)
- **$1.10** per 1,000 questions for Claude Haiku 5.5 at effort high, at Anthropic's list price with no prompt cache; $0.87 at effort low. Mean 4,678 prompt and 1,261 output tokens per call over the 900 questions, priced as published on 2026-12-14; the cost with each call's actual cache reads and writes ranged from $0.53 to $1.57 per 1,000 across runs, so budgets use the uncached figure. Source: [lakehouse-sql-slm/results/hosted_haiku/HOSTED_COMPARISON.md](https://github.com/technobasant/lakehouse-sql-slm/blob/main/results/hosted_haiku/HOSTED_COMPARISON.md)
- **17 of 40** blind questions the fine-tuned pipeline answered correctly behind the guard (29 valid), against 19 (36 valid) in the study's runner and 7 for the prompt-only base model; 0.07 requests a second on one slot, 0.12 on four. The 40 questions sampled with seed 0 from the fifth blind set, through the guard with top-5 table retrieval, llama.cpp on one Apple M5 with 24 GB, concurrency 1, 4 and 8 after 3 warm-up requests; retrieval missed a needed table on 15 of the 40. Source: [ai-platform-architecture/results/sql-guard/v6_p6/loadtest_summary.md](https://github.com/technobasant/ai-platform-architecture/blob/main/results/sql-guard/v6_p6/loadtest_summary.md)
<!-- evidence:end -->
