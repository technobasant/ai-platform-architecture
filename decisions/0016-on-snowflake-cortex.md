# 0016. On Snowflake: Llama 3.3 70B through Cortex inside the EU, Cortex Analyst for staff, accuracy measured before launch

- Status: Proposed
- Date: 2026-12-01
- Deciders: CTO, data lead, CFO, security lead; proposed by the architect
- Evidence: aia_cortex_cost_per_answer, aia_semantic_llama

## Context

The data platform chose Snowflake
([data-platform-architecture 0005](https://github.com/technobasant/data-platform-architecture/blob/main/decisions/0005-databricks-or-snowflake.md)).
Three decisions here were made on Databricks: the staff assistant
([0004](0004-own-service-genie-for-staff.md)), the model
([0005](0005-model-choice.md)) and the cost per answer ([0014](0014-cost-per-answer.md)).
Most of the design does not depend on the platform and stands: isolation is enforced in the
database, not the prompt ([0002](0002-isolation-in-the-database.md),
[0011](0011-identity-on-the-platform.md), [0012](0012-sql-guard.md)); the semantic layer
([0003](0003-semantic-layer.md)); the gate ([0008](0008-release-gate.md)); one gateway
([0010](0010-one-gateway.md)). The model writes SQL; it never sees another account's rows.

What changes is the model's host. On Snowflake Cortex, as published on 2026-12-01:

- gpt-oss-120b, the primary in 0005, is not offered.
- Llama 3.3 70B, 0005's fallback and 70 of 70 with the semantic layer on Databricks, is
  generally available, but not served natively in AWS EU (Ireland) or (Frankfurt). Inside
  the EU it is reached only through cross-region inference set to `AWS_EU`, which may process
  a request in any of six EU regions; Snowflake documents that no customer data is persisted
  in the processing region.
- Claude Sonnet 5 is available the same way.
- Cortex Analyst, Snowflake's counterpart to Genie, runs natively in both EU regions over a
  semantic view; row access and masking policies on the underlying tables apply to it.

Nothing was measured on Cortex: the proof-of-concept account is a trial, and Snowflake
disables AI features on trial accounts until a card is added. The figures below are list
prices applied to tokens measured on Databricks' serving of the same open weights; another
provider's serving can answer differently, which is why accuracy is a condition below.

## Decision drivers

- A1: 9 in 10 correct; A2: 19 in 20 declined; A5: within 10 s, 95 times in 100; A6: under
  $0.01 an answer and $1,500 a month.
- Data protection: processing inside the EU, under the platform's agreement.
- One contract and one security review, not two.
- A second model for when the first is unavailable.

## Options

| On Snowflake | Accuracy here | Per answer, list price | Launch / month 36 | Note |
|---|---|---:|---:|---|
| **Llama 3.3 70B, Cortex REST API, `AWS_EU`** | not measured; 70 of 70 and 19 of 20 on Databricks | $0.00087 | $52 / $521 | |
| Llama 3.3 70B through SQL (`AI_COMPLETE`) | not measured | $0.00104 | $62 / $625 | 0.432 credits per million tokens instead of 0.36, and the query keeps a warehouse awake |
| Claude Sonnet 5, Cortex REST API, `AWS_EU` | not measured | $0.00458 at gpt-oss-120b's tokens | $275 / $2,751 | |
| gpt-oss-120b on Databricks' serving, kept beside Snowflake | 70 of 70, 20 of 20 | $0.00032 | $19 / $189 | a second vendor contract, data processing agreement and security review for one feature |
| Llama 3.1 70B or Mistral Large 2 on Cortex | | | | legacy since 2026-08-12; an account that has not used them cannot start |

Every option here is far under A6's ceilings. Prices are from Snowflake's Service Consumption
Table effective 2026-11-20 (AI Credits at $2.20 with regional routing), in
[`cost/prices.yml`](../cost/prices.yml); per-month figures in [3. Options](../docs/03-options.md#cost).

## Decision

On Snowflake, the customer assistant's model is Llama 3.3 70B through the Cortex REST API with
cross-region inference set to `AWS_EU`, called by the gateway; Claude Sonnet 5 on the same
terms is the gateway's fallback. The query the model writes still runs on the stage-2 usage
store as the customer's own identity, unchanged. Staff use Cortex Analyst over a semantic view
in place of Genie, at 67 credits per 1,000 messages ($0.26 a message at Enterprise's $3.90 a
credit in the EU) plus the warehouse that runs its SQL.

**This becomes Accepted** when, on the company's paid EU account, before the month-9 pilot:

- Llama 3.3 70B on Cortex answers at least 70 of 70 and declines at least 19 of 20 with the
  semantic layer, with p95 under 10 s;
- the fallback is measured on the same set and passes the gate in [0008](0008-release-gate.md);
- the isolation and escape suites pass in the stage-2 store's dialect, as 0011 requires;
- Cortex Analyst is scored on the 70 answerable questions with the row access policies on;
- the security lead accepts processing in any of the six EU regions `AWS_EU` covers.

If any of these fails, the assistant keeps gpt-oss-120b on Databricks' serving as in 0005,
and the second contract is the cost of that. Until then 0004, 0005 and 0014 stand.

## Consequences

- The cost per answer nearly triples ($0.00032 to $0.00087) and stays far inside A6: about
  $52 a month at launch and $521 at month 36, against a $1,500 ceiling.
- Regional routing costs 10% more per AI Credit than global routing ($2.20 against $2.00);
  global routing would take requests out of the EU and is not an option.
- The residency wording for inference changes from "the company's EU region" to "inside the
  EU". The data at rest stays in the company's region.
- The REST API gives no per-request usage, so the gateway's own token log is the cost record
  ([0006](0006-record-every-response.md)). Snowflake does not document whether REST calls
  keep a warehouse awake; that is measured on the paid account.
- Resource monitors cap warehouses, not Cortex; the gateway's monthly limit in 0014 is the
  cap.
- Sample values stored in a semantic view are not masked, so no personal column carries
  sample values in the view Cortex Analyst uses.

## Revisit when

An open model of gpt-oss-120b's accuracy is served natively in the company's EU region on
Cortex; any measurement above fails; or Snowflake's AI Credit prices change.

## Evidence

<!-- evidence:start -->
- **$0.00087** per answer on Llama 3.3 70B through Snowflake Cortex's REST API with EU routing, at list price, from tokens measured on the same model on Databricks' serving; accuracy on Cortex not measured. Mean 1,044 input and 52 output tokens over the 90 questions with the semantic layer; 0.36 AI Credits per million tokens (Service Consumption Table 6(c), effective 2026-11-20) at $2.20 an AI Credit with regional routing (Table 2(b)). Source: [ai-platform-architecture/results/cost.json](https://github.com/technobasant/ai-platform-architecture/blob/main/results/cost.json)
- **55 → 70 of 70** customers' questions answered correctly by Llama 3.3 70B, from the table definitions alone and with the semantic layer. 70 answerable questions (24 templates, each asked for different accounts) with reference answers computed by SQL on a reproducible generated usage mart; the model writes one PostgreSQL query, run as the customer's own role, with the prompt's today (2026-10-01) pinned for CURRENT_DATE and now(); the reference value must be in the first row, numbers to one decimal. Source: [ai-platform-architecture/results/assistant.json](https://github.com/technobasant/ai-platform-architecture/blob/main/results/assistant.json)
<!-- evidence:end -->
