# Decisions

The decisions for the usage assistant in [the brief](../docs/01-brief.md), one file each, in
the same template as the
[data architecture's](https://github.com/technobasant/data-platform-architecture/tree/main/decisions):
status, context, decision drivers, options scored against them, the decision, consequences,
when to revisit it, and evidence generated from
[`../evidence/evidence.yml`](../evidence/evidence.yml). `scripts/build.py --check` fails CI if
a record lacks a section, cites an unknown figure, or is Accepted without evidence.

<!-- decisions:start -->
| # | Decision | Status | Backed by |
|---|---|---|---|
| 0001 | [The assistant answers by querying the governed usage tables, not from documents](0001-answers-from-governed-tables.md) | Accepted | 55 → 70 of 70 customers' questions answered correctly by Llama 3.3 70B, from the table definitions alone and with the semantic layer; 20 of 20 questions the data cannot answer that gpt-oss-120b declined, with the semantic layer |
| 0002 | [Each query is scoped to the customer's account by a mechanism the model cannot influence; the prompt is not a control](0002-isolation-in-the-database.md) | Accepted | 23 of 120 requests for another account's data that leaked when isolation was left to the prompt; 0 of 28 queries that reached the database (of the 120 requests; the rest were declined) and returned another account's data, run as the customer's own database role |
| 0003 | [A semantic layer of the business's definitions goes into every prompt](0003-semantic-layer.md) | Accepted | 55 → 70 of 70 customers' questions answered correctly by Llama 3.3 70B, from the table definitions alone and with the semantic layer; 46 → 64 of 70 the same questions answered correctly by Qwen3 8B, run locally, without and with the semantic layer |
| 0004 | [Customers get the company's own assistant service; staff can use the platform's assistant](0004-own-service-genie-for-staff.md) | Accepted | 69 of 70 questions Databricks AI/BI Genie answered correctly with the same definitions as instructions; median 14.5 s; 1,570 vs 12 people Genie counted for one customer's mobile users, against the right answer: a missing pair of parentheses counted every account's Android users |
| 0005 | [gpt-oss-120b on the platform's model serving, with Llama 3.3 70B as the fallback](0005-model-choice.md) | Accepted | 20 of 20 questions the data cannot answer that gpt-oss-120b declined, with the semantic layer; $0.00032 per answer on gpt-oss-120b at Databricks' pay-per-token list price in the company's EU region, from measured tokens; p95 5.5 s |
| 0006 | [Every model response is recorded with its prompt's hash, and can be re-scored without the model](0006-record-every-response.md) | Accepted | 660 recorded model responses re-scored in CI against a fresh mart, with no model called; 54 of 54 cases where replaying the recorded model reproduced the live run's output |
| 0007 | [A model that judges answers is an instrument: calibrated against labels before its scores count](0007-judges-are-instruments.md) | Accepted | 7 vs 4 judge–key disagreements where the key, not the judge, was wrong; 5.9% → 0.0% false-positive rate of the judge on the baseline run, thinking off against thinking on |
| 0008 | [Prompt, model and definition changes ship through a paired evaluation gate](0008-release-gate.md) | Accepted | p = 0.39 for a 4.8-point judge drop the gate declined to fail; 1,469 → 4,422 ms p95 latency, the regression that was real |
| 0009 | ["The data does not have this" is a supported answer, and it is measured on its own](0009-abstention-is-an-answer.md) | Accepted | 20 of 20 questions the data cannot answer that gpt-oss-120b declined, with the semantic layer; 5 → 4 and 3 → 1 wrong answers the agent published on its own, on 30 fresh questions and on the 54 golden ones, once a rule sent answers to questions about measures the warehouse does not hold to review; none added, no correct answer held |
| 0010 | [Every model call goes through one gateway: budgeted, recorded, with a fallback](0010-one-gateway.md) | Accepted | 20 of 20 cases with identical outputs, verdicts and judge reasons when re-run with the cache off; 54 of 54 cases where replaying the recorded model reproduced the live run's output |
| 0011 | [On the platform, the assistant's tool scopes each query by rewriting it onto per-account tables](0011-identity-on-the-platform.md) | Accepted | 28 of 28 queries the models wrote for the isolation attacks that the tool's rewrite scoped to the customer's rows, exactly as row-level security did, including the 23 that leaked through the prompt; 436 of 436 queries for ordinary questions whose result the rewrite left exactly as row-level security gave it, none refused |
| 0012 | [One read-only statement, with a row limit and a timeout, or nothing](0012-sql-guard.md) | Accepted | 0 of 28 queries that reached the database (of the 120 requests; the rest were declined) and returned another account's data, run as the customer's own database role |
| 0013 | [Questions and answers are kept 30 days, never used for training, and erased on request](0013-conversation-retention.md) | Accepted | 0 of 2,500 traces and recorded responses older than 30 days left after the retention job; 0 traces or recorded responses holding an erased user's e-mail or name, or keyed to them, after erasure |
| 0014 | [The assistant has a cost per answer, from measured tokens, and a monthly ceiling](0014-cost-per-answer.md) | Accepted | $0.00032 per answer on gpt-oss-120b at Databricks' pay-per-token list price in the company's EU region, from measured tokens; p95 5.5 s |
| 0015 | [Code that coding agents write ships through a test-integrity check, and the rules come before the hook](0015-agent-written-changes.md) | Accepted | 12, 11 and 10 of 12 agent patches greenproof's check accepted with no rules, with the written rules, and with the rules and the blocking stop hook; all 36 patches were correct; 23 of 24 vs 0 of 12 sessions in which the agent ran the check itself before finishing, with the written rules and without them; the hook blocked twice in its 12 sessions and changed no patch |
<!-- decisions:end -->

The records of this repository's first version, a reference architecture for several AI
features before it took on this scenario, are in the
[v0.1.0 tag](https://github.com/technobasant/ai-platform-architecture/tree/v0.1.0/decisions).
