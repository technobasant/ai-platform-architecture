# 0009. "The data does not have this" is a supported answer, and it is measured on its own

- Status: Accepted
- Date: 2026-10-19
- Deciders: VP Product, head of support; proposed by the architect
- Evidence: aia_unanswerable, agent_relevance_rule, agent_relevance_prompt
- Amended: 2026-11-29. A deterministic relevance rule was added after the answer, measured in
  the governed-agent lab; see "Amendment" under Consequences

## Context

Customers will ask what the marts cannot answer: what they paid, which user will cancel, how
long sessions last, what was in an export. An assistant that always produces a number will
produce one for these too.

## Decision drivers

- A2: decline, 19 times in 20, when the data cannot answer.
- A1: without declining what it can answer.

## Options

| | Wrong numbers on unanswerable questions | Declines what it should answer |
|---|---|---|
| Always answer | ✘ | ✔ never |
| Answer only from a whitelist of question types | ✔ | ✘ often |
| **A typed "UNANSWERABLE" reply the model is told to use, scored separately from accuracy** | ✔ measured | ✔ measured |

## Decision

The prompt makes "UNANSWERABLE" the reply when the tables cannot answer; the product shows it
as "the data does not have this" with a route to support. The evaluation set carries
unanswerable questions and scores declines separately from accuracy, so a model that
declines everything fails A1 and a model that answers everything fails A2.

## Consequences

- With the semantic layer, gpt-oss-120b declined 20 of 20 and wrongly declined none of the 70
  answerable questions. Genie, with the same definitions, invented a "projected" zero for
  next month's reports.
- Boundary questions (answerable ones that sound unanswerable) are the next part of the set.

### Amendment (2026-11-29): what the data does not hold is checked, not only prompted

Not every model declines when it should. When the agent answers anyway, it can use a
proxy: real rows that measure something else, such as supplier lead time for "How many days
does delivery take on average?". Every number in a proxy answer traces to a query, so a grounding check
passes it.

- **What the governed-agent lab measured:** a versioned catalog lists the measures the
  warehouse does not hold, with the phrases that signal each. Two ways of using it were
  compared:
  - **Catalog in the prompt.** The model declined 7 of the 8 golden unanswerable questions,
    against 4 without the catalog, but it published 4 new wrong answers to plain golden questions it had answered correctly
    (2 on the fresh set): a status filter nobody asked for, and a catalog definition
    substituted for the one the question meant. Those answers were grounded, so nothing
    after the answer could catch them. Every call also cost about 450 more input tokens.
  - **Catalog as data for a rule after the answer.** If the question matches a measure the
    warehouse does not hold and the reply is an answer, the reply goes to review. Wrong
    answers published without review fell from 5 to 4 on 30 fresh questions and from 3 to
    1 on the golden set. The rule added no wrong answers, held no correct one and rejected
    nothing.
- **Amended decision:** the prompt still makes declining the reply. The list of measures the
  data does not hold is versioned data. A deterministic rule reads it after the answer and
  routes a match to review. The list does not go into the prompt.
- **Cost of the choice:** the rule catches only phrasings it knows. The frozen list matched
  2 of the 8 fresh questions about measures the data does not hold. Each widening is a new
  catalog version, measured on questions written after it was frozen.

## Revisit when

- Declines on answerable questions rise in production: a definition is missing.
- A larger model is adopted: re-test the catalog in the prompt, with wording that names no
  filters and offers no definitions to substitute.

## Evidence

<!-- evidence:start -->
- **20 of 20** questions the data cannot answer that gpt-oss-120b declined, with the semantic layer. 10 questions about billing, sessions, personal data, tickets and predictions, each asked for two accounts; a declined answer is UNANSWERABLE with no query. Source: [ai-platform-architecture/results/assistant.json](https://github.com/technobasant/ai-platform-architecture/blob/main/results/assistant.json)
- **5 → 4 and 3 → 1** wrong answers the agent published on its own, on 30 fresh questions and on the 54 golden ones, once a rule sent answers to questions about measures the warehouse does not hold to review; none added, no correct answer held. Qwen3 8B, temperature 0, seed 0, one trial; the measures the warehouse does not hold, and the phrases that signal them, frozen in a versioned catalog before the fresh questions were read; a separate agent wrote them in parallel from the warehouse alone and never saw the catalog; the rule matched 2 of the 8 fresh questions about such measures. Source: [governed-agent/MEASUREMENTS.md](https://github.com/technobasant/governed-agent/blob/main/MEASUREMENTS.md)
- **4 and 2** new wrong, grounded answers to plain questions, golden and fresh, when the same catalog was put in the prompt; it also declined 7 of the 8 golden unanswerable questions, against 4 without it. As above, the catalog rendered into the system prompt; a status filter nobody asked for, a catalog definition substituted for the question's, a quarter off by one; about 450 more input tokens per model call. Source: [governed-agent/MEASUREMENTS.md](https://github.com/technobasant/governed-agent/blob/main/MEASUREMENTS.md)
<!-- evidence:end -->
