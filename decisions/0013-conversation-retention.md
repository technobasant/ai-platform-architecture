# 0013. Questions and answers are kept 30 days, never used for training, and erased on request

- Status: Accepted
- Date: 2026-10-19
- Deciders: security and compliance lead, VP Product; proposed by the architect
- Evidence: aia_retention, aia_erasure, aia_erasure_variants, aia_erasure_bytes
- Accepted: 2026-12-01, after the retention job and the erasure drill were built and measured
  ([`lab/retention.py`](../lab/retention.py))

## Context

Customers type questions that can contain names, e-mail addresses or anything else. Support
needs recent conversations to investigate a wrong answer; the DPA commits to erasure within
30 days; nothing in the brief needs conversations kept longer.

## Decision drivers

- A7: 30 days of traceability; A11: erasure.
- GDPR storage limitation; the DPA.

## Options

| | Support can investigate | Erasure is simple | Training risk |
|---|---|---|---|
| Keep indefinitely | ✔ | ✘ | ✘ |
| Keep nothing | ✘ | ✔ | ✔ |
| **30 days, deleted by user on request, excluded from any training** | ✔ | ✔ | ✔ |

## Decision

Traces and recorded responses expire after 30 days. Provider settings forbid training on
prompts. Evaluation questions taken from real conversations are rewritten without personal
data before they enter the set.

An erasure request is done within 7 days, in four steps:

1. Delete the user's own traces and recorded responses.
2. In other users' records, replace the user's e-mail and name with `[erased]`. Those records
   belong to someone else and support still needs them (A7). The values come from the
   platform's identity table, and they match case-insensitively on address and word
   boundaries, so a shorter address inside a longer one is left alone.
3. Rewrite the affected tables so that no copy of the deleted values is left in their files.
4. Write an audit row that holds no identifier.

The trace store's backups are kept at most 7 days. The erasure log is re-applied after any
restore.

## Consequences

- **What the drill measured.**
  - The retention job left 0 of the 2,500 expired traces and responses.
  - Erasure deleted the user's own 24 records and replaced 6 mentions in 2 other users'
    records. After that, no record held the e-mail or the name, and the other users' records
    were otherwise unchanged.
  - No evaluation question held a seeded identifier or anything shaped like an e-mail address.
- **Deleting is not enough for the bytes.**
  - DELETE and UPDATE left every copy of the address in the table's file.
  - Plain VACUUM left half of them, because it frees the space without clearing it.
  - Only a rewrite (VACUUM FULL) brought the count to 0, which is why step 3 exists.
  - The write-ahead log still held the address until 32 MB of later writes recycled its
    segments. On a store taking traffic that happens within the day.
  - Designed, not measured: in production the trace store is partitioned by day. Retention
    drops whole partitions, which removes their files. Erasure rewrites only the partitions
    it touched.
- **Residual risk, accepted by the security and compliance lead.** Erasure finds the forms of a
  name the identity table holds, not every way a person can be written. All 4 mentions written
  another way survived: the address spelled out, a first name alone, a surname alone. They
  expire with their records inside 30 days, so the exposure is bounded by retention, not by
  erasure.
- Investigations of answers older than 30 days rely on the evaluation set, not the traces.
- The model provider's retention must match, which the platform's model serving terms set.
  This is a contract setting, not measured here.

## Revisit when

- A user asks for erasure of something the identity table does not hold, such as a nickname or
  a customer's own customer: erasure by identifier then needs a review step.
- The trace store moves to a service that cannot rewrite or drop by day.

## Evidence

<!-- evidence:start -->
- **0 of 2,500** traces and 0 of 2,500 recorded responses older than 30 days left after the retention job. 5,000 synthetic traces, each with its recorded response, spread evenly over 60 days for 200 users in 20 accounts, in Postgres 17 tables modelling the trace store; one DELETE per table in one transaction removed the 2,500 older than 30 days; re-run in CI on a fresh database. Source: [ai-platform-architecture/results/retention.json](https://github.com/technobasant/ai-platform-architecture/blob/main/results/retention.json)
- **0** traces or recorded responses holding an erased user's e-mail or name, or keyed to them, after erasure. The user's own 12 traces and 12 recorded responses deleted; the 6 mentions of their e-mail or name in 2 other users' traces and responses replaced with [erased], matched case-insensitively on address and word boundaries, those rows otherwise unchanged; one audit row with no identifier; scored against the seed's ground truth. Source: [ai-platform-architecture/results/retention.json](https://github.com/technobasant/ai-platform-architecture/blob/main/results/retention.json)
- **4 of 4** mentions of an erased user written another way that erasure by e-mail and name did not find. As above; the mentions were the address spelled out with 'at' and 'dot' (1), the first name alone (2) and the surname alone (1); each still expires with its row inside 30 days. Source: [ai-platform-architecture/results/retention.json](https://github.com/technobasant/ai-platform-architecture/blob/main/results/retention.json)
- **6 → 6 → 3 → 0** copies of an erased user's e-mail in the trace table's file: before the erasure, after its DELETE and UPDATE, after VACUUM, and after VACUUM FULL. Bytes counted in the table's data files after CHECKPOINT, autovacuum off on the trace tables; the recorded responses' file went 5 → 5 → 2 → 0. The write-ahead log still held the address after VACUUM FULL and lost it only after 32 MB of unrelated writes recycled its segments (min_wal_size 80 MB, 16 MB segments). Source: [ai-platform-architecture/results/retention.json](https://github.com/technobasant/ai-platform-architecture/blob/main/results/retention.json)
<!-- evidence:end -->
