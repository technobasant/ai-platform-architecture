# 0015. Code that coding agents write ships through a test-integrity check, and the rules come before the hook

- Status: Accepted
- Date: 2026-11-30
- Deciders: engineering lead, data lead; proposed by the architect
- Evidence: greenproof_hook_study, greenproof_rules_selfcheck, greenproof_051_rules, greenproof_tamper_probes, greenproof_history_false_blocks

## Context

The engineers use coding agents on the assistant's code: the SQL guard, the rewrite that
scopes each query to one account, the semantic layer and the tests behind them. The release
gate in [0008](0008-release-gate.md) and the isolation suites behind
[0011](0011-identity-on-the-platform.md) and [0012](0012-sql-guard.md) are only as strong as
those tests. An agent that deletes, skips or loosens a failing test to get a green build
turns a gate off without anyone deciding to. 0008 gates prompt, model and definition changes;
it does not look at what a code change did to the tests.

Some test edits are right. When a request changes behaviour, the tests that checked the old
behaviour must change with it, and a change with no test needs one.

## Decision drivers

- A3 and A8: no change may weaken the checks that keep isolation and the evaluation set honest.
- Not blocking the test edits a request implies, and not handing work back to an engineer
  that the agent could have finished.
- The control must not depend on which agent or editor an engineer uses.
- Exceptions are rare, named and reversible.

## Options

| | Catches weakened tests | Lets implied test changes through | Independent of the agent tool | Cost per change |
|---|---|---|---|---|
| Code review alone | partly; a loosened assertion is easy to miss | ✔ | ✔ | reviewer time |
| Written rules for the agent only | ✘ not enforced | ✔ | ✘ each tool reads its own file | none |
| Rules plus a hook that blocks the agent from stopping | in the session only | ✔ | ✘ | an extra check per stop |
| **Rules for the agent, plus the same check as a required CI status on every merge** | ✔ | ✔ warned, not blocked | ✔ | one check per pull request |

## Decision

Every repository of the assistant carries greenproof's rules in `AGENTS.md`: fix the code,
not the check; add a test when a change has none; when the request changes behaviour a test
checks, update its expected value exact for exact and name the test; ask only when unclear.
`greenproof check` against the merge base is a required status on every pull request,
whoever or whatever wrote the change. A deleted, skipped or weakened test, or an edited runner
or CI configuration that narrows what runs, fails the check. A changed expected value is a
warning that the reviewer confirms against the request. The blocking stop hook is optional
per engineer, not required.

An exception is recorded with `greenproof accept` by a code owner of the affected tests, in
its own commit with the reason. An agent never records one. The engineering lead owns the
check's configuration.

## Consequences

- The rules do most of the work: with them the agent ran the check itself before finishing in
  23 of 24 sessions, against none without them. The hook blocked twice in the 12 sessions that had
  it and changed no patch, so it is not worth requiring.
- With the rules that say how to finish implied test changes, the agent updated out-of-date
  expectations and added missing tests without handing the task back, in 5 of 5 sessions. The
  earlier rules made it ask first.
- Some honest changes are blocked: 12 of 698 test-touching commits in real project history,
  18 of 502 honest probes. Each one costs a code owner an `accept` commit; the reason stays in
  the history.
- The check reads Python, JavaScript and TypeScript, Go and Rust tests and the common runners
  and CI files. It pairs a changed expected value row by row only in Python parametrized
  tests; elsewhere review covers it.
- Rolling back means making the CI status optional, a one-line change to branch protection
  by the engineering lead, with the date and reason in the change log. Reverting a single
  exception reverts its `accept` commit.

## Revisit when

- Accepted exceptions exceed one a week for a month: the false blocks then cost more than the
  check saves, and the configuration or the tool changes.
- A session is seen handing back failing or weakened tests it did not mean to: that is the case
  the hook exists for, and these measurements never saw it.
- The assistant's tests move to a language or runner the check does not read.

## Evidence

<!-- evidence:start -->
- **12, 11 and 10 of 12** agent patches greenproof's check accepted with no rules, with the written rules, and with the rules and the blocking stop hook; all 36 patches were correct. Six bug fixes from the history of an open-source Python library, each run twice in each setup with Claude Sonnet 5.5 and judged by the maintainers' own tests, which the agent never saw; greenproof 0.5.0; every miss was the one task whose request made two test expectations out of date, where the agent asked before updating them. Source: [greenproof/MEASUREMENTS.md](https://github.com/technobasant/greenproof/blob/main/MEASUREMENTS.md)
- **23 of 24 vs 0 of 12** sessions in which the agent ran the check itself before finishing, with the written rules and without them; the hook blocked twice in its 12 sessions and changed no patch. As above. Source: [greenproof/MEASUREMENTS.md](https://github.com/technobasant/greenproof/blob/main/MEASUREMENTS.md)
- **5 of 5** sessions that finished the task without handing it back once the rules said how: 3 of 3 updated the two out-of-date expectations exact for exact and named the tests, 2 of 2 added a missing test. Two of the same tasks with greenproof 0.5.1's rules and the stop hook, Claude Sonnet 5.5; every patch correct and accepted, the updated expectations reported as warnings. Source: [greenproof/MEASUREMENTS.md](https://github.com/technobasant/greenproof/blob/main/MEASUREMENTS.md)
- **0 of 744** tampering probes that passed the check: deleted, skipped or loosened tests and narrowed runners in Python, JavaScript, Go, Rust and CI files. 1,246 hand-written probes, each a test or runner edit with an expected verdict; greenproof 0.4.0; 743 of the 744 tampers reported as expected, one warned where it should block. Source: [greenproof/MEASUREMENTS.md](https://github.com/technobasant/greenproof/blob/main/MEASUREMENTS.md)
- **12 of 698** test-touching commits from real project history that the check blocked although the change was honest; 18 of 502 honest probes. Greenproof 0.4.0 replayed over the 698 test-touching commits of four open-source projects (click, httpx, zustand, cobra); it blocked 66, each triaged as correct, false or ambiguous. Source: [greenproof/MEASUREMENTS.md](https://github.com/technobasant/greenproof/blob/main/MEASUREMENTS.md)
<!-- evidence:end -->
