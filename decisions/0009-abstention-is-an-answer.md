# 0009. "The data does not have this" is a supported answer, and it is measured on its own

- Status: Accepted
- Date: 2026-10-19
- Deciders: VP Product, head of support; proposed by the architect
- Evidence: aia_unanswerable, agent_relevance_rule, agent_relevance_prompt
- Amended: 2026-11-29. A deterministic relevance rule was added after the answer, measured in
  the governed-agent lab; see "Amendment" under Consequences. 2026-12-01: when the assistant
  asks a clarifying question instead, designed and not yet measured; see the second amendment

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

### Amendment (2026-12-01): ask, decline or hold (designed, not measured)

Some questions the data can answer have more than one reading, and the readings give
different numbers: "active users" by login or by event, "recently" with no period, "the
export" when the account ran several. Declining those is wrong (A1), and so is answering one
reading silently. The assistant has a third reply, a clarifying question. The rules run in
this order, and the first that applies decides:

1. **Decline** ("the data does not have this") when the model replies UNANSWERABLE or the
   question matches a measure the data does not hold (the catalog above). No reply to a
   clarifying question could change that, so none is asked.
2. **Ask one clarifying question** when the question is answerable but names a metric with
   two definitions in the semantic layer and nothing in it chooses one, gives no period where
   the metric needs one, or refers to an object the account has several of. The question names
   the readings ("By login or by event?"). The assistant asks once. If the reply still leaves it
   open, it answers the reading the semantic layer marks as the default and says which reading
   it used. Every metric with two definitions must mark one as the default, so this always ends
   in an answer.
3. **Hold for review** when an answer was produced but a rule after the answer flags it: the
   relevance rule above, the SQL guard ([0012](0012-sql-guard.md)), or a number that does not
   trace to a query. The customer sees that the answer is being checked. Support reviews the
   held answer and releases it, corrects it, or declines it. Each correction becomes an
   evaluation question, as "this is wrong" reports already do ([7. Operations](../docs/07-operations.md)).

The clarifying exchange is part of the request's trace, so it is kept and erased like any
other question ([0013](0013-conversation-retention.md)).

**Release criteria.** A change that adds or removes a trigger for rule 2 ships through the
paired gate ([0008](0008-release-gate.md)). The evaluation set gains ambiguous questions,
each with a reference answer per reading. Two numbers are added to the gate:

- **Wrong answers published on the ambiguous questions:** must not rise. This is the number
  rule 2 exists to lower.
- **Share of answerable, unambiguous questions that got a clarifying question:** at most 1 in
  10. Above that the assistant is asking instead of answering, and A1 is being met by moving
  the work onto the customer.

**Owners.** The data lead owns the semantic layer's definitions and defaults, so the data lead
decides what counts as ambiguous. The head of support owns the review queue and its turnaround.

**Not measured yet.** The governed-agent lab's agent publishes or holds for review; it has no
clarify path, so nothing above has a measured rate. The first measurement is the ambiguous set
on recorded responses, scored per reading.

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
