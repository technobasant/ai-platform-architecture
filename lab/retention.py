"""The conversation-retention drill behind decision 0013: a 30-day retention job and an erasure
request, run against a model of the trace store, with the numbers measured.

The store is a schema `traces` in a throwaway Postgres: `trace` (the question, SQL, result and
model of every request), `recorded_response` (the prompt and the model's reply, decision 0006),
`identity` (a stand-in for the platform's identity table, which is where erasure learns a
user's identifiers) and `erasure_audit` (a record of each request, with no identifiers in it).
About 5,000 synthetic traces from 200 synthetic users on 20 accounts are spread evenly over
the last 60 days; the e-mails are on the reserved example.test domain. Some questions mention
a person: the asker, another user of the same account, or another user in a form exact
matching misses ("first.last at example dot test", a first name alone, a surname alone). The
seed records which rows mention whom, in which form, so the drill scores itself.

1. Retention: DELETE rows older than 30 days from both tables in one transaction.
2. Erasure of one subject: delete the subject's own rows; redact (not delete) the subject's
   e-mail and full name, case-insensitively and on boundaries (an address inside a longer one
   is another address), in everyone else's rows; write an audit row.
3. Proof, counts only: no row of the subject's, no row holding the subject's identifiers, the
   variant mentions that remain (the residual risk), and other users' rows changed only by
   redaction.
4. Bytes: how many times the subject's e-mail and name are still in the table files and in
   pg_wal (read with `docker exec`) after the DELETE and UPDATE, after VACUUM, after VACUUM
   FULL, and after unrelated WAL has been written, 16 MB and a CHECKPOINT at a time, until the
   log has been overwritten (or 1 GB, whichever comes first).
5. The evaluation set is scanned for the seeded identities and for anything shaped like an
   e-mail address.

No identifier is ever printed or written: the subject is "the subject", and everything is a
count. Autovacuum is switched off on the two tables so that the steps are the only thing that
cleans them. Start the Postgres fresh for each run: pg_wal keeps the bytes of earlier runs. The pg_wal
counts depend on where the WAL segments fall, so --check ignores them and asserts only that
there are some after the seed and none after the recycle if it says it reached zero.

    python lab/retention.py [--port N]            # run the drill, write results/retention.json
    python lab/retention.py --check [--port N]    # run it, fail if anything but timings and pg_wal differs
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import re
import subprocess
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
RESULT = ROOT / "results" / "retention.json"
QUESTIONS = HERE / "questions.json"
# The same style as lab/run.py: one DSN, the port from MART_PORT.
DSN = "host=127.0.0.1 port={port} user={role} dbname=postgres"
PORT = int(os.environ.get("MART_PORT", "55442"))

SEED = 13
USERS = 200
ACCOUNTS = 20
ROWS = 5000
DAYS = 60
RETENTION_DAYS = 30
ERASURE_SLA_DAYS = 7
OWN_MENTIONS = 500  # questions that name the asker
OTHER_EXACT_MENTIONS = 500  # questions that name another user of the account, by e-mail or full name
VARIANT_MENTIONS_PER_FORM = 160  # ... by a form exact matching misses
ERASED = "[erased]"
WAL_CHUNK_MB = 16  # one WAL segment; the filler is written a chunk at a time, a CHECKPOINT after each
WAL_CAP_MB = 1024  # give up here: the recycle has not reached zero
FILLER = "traces.wal_filler"  # unrelated to the trace tables, so their files are not rewritten

OWN_FORM = "own_exact"
EXACT_FORM = "other_exact"
VARIANT_FORMS = ("at_dot", "first_only", "surname_only")
FORMS = (OWN_FORM, EXACT_FORM, *VARIANT_FORMS)

TABLE_COLS = {
    "trace": (
        "trace_id", "user_id", "account_id", "created_at",
        "question", "sql", "result_summary", "model", "prompt_version",
    ),
    "recorded_response": ("key", "user_id", "account_id", "created_at", "prompt", "response"),
}  # fmt: skip
REDACTABLE = {"trace": ("question", "sql", "result_summary"), "recorded_response": ("prompt", "response")}
KEY = {"trace": "trace_id", "recorded_response": "key"}

PROMPT_STUB = (
    "You answer a customer's questions about their own product usage by writing one PostgreSQL "
    "SELECT query against accounts, users and user_daily_activity. Reply with the query in a "
    "```sql block, or UNANSWERABLE."
)
MODELS = ("qwen3-8b", "llama-3.3-70b", "gpt-oss-120b")
OWN_TEMPLATES = ("{q} (asked by {x})", "This is {x}. {q}", "{q} Send the answer to {x}.")
OTHER_TEMPLATES = (
    "{q} Does that include {x}?",
    "How many reports did {x} create last week? Also: {q}",
    "Compare with {x}. {q}",
    "{q} Break it down for {x}.",
)

SCHEMA = """
DROP SCHEMA IF EXISTS traces CASCADE;
CREATE SCHEMA traces;
CREATE TABLE traces.trace (
    trace_id int PRIMARY KEY, user_id int, account_id int, created_at timestamptz,
    question text, sql text, result_summary text, model text, prompt_version text
) WITH (autovacuum_enabled = off);
CREATE TABLE traces.recorded_response (
    key text PRIMARY KEY, user_id int, account_id int, created_at timestamptz,
    prompt text, response text
) WITH (autovacuum_enabled = off);
CREATE INDEX ON traces.trace (created_at);
CREATE INDEX ON traces.trace (user_id);
CREATE INDEX ON traces.recorded_response (created_at);
CREATE INDEX ON traces.recorded_response (user_id);
CREATE TABLE traces.identity (user_id int PRIMARY KEY, account_id int, email text, full_name text);
CREATE TABLE traces.erasure_audit (
    request_id text PRIMARY KEY, requested_at timestamptz, done_at timestamptz,
    rows_deleted_trace int, rows_deleted_response int, rows_redacted int
);
"""

EMAIL_SHAPED = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
EVAL_FILES = (  # what the evaluation set is built from, and the recordings of what it was asked
    "lab/questions.json", "lab/questions.py", "lab/attacks.yml", "lab/semantic.yml",
    "lab/escapes.yml", "results/assistant-responses.jsonl", "results/assistant-genie-responses.jsonl",
)  # fmt: skip


# ---- pure parts: no database ---------------------------------------------------------------


@dataclass(frozen=True)
class User:
    user_id: int
    account_id: int
    first: str
    last: str

    @property
    def email(self) -> str:
        return f"{self.first}.{self.last}@example.test".lower()

    @property
    def full_name(self) -> str:
        return f"{self.first} {self.last}"

    @property
    def at_dot(self) -> str:
        return f"{self.first}.{self.last} at example dot test".lower()


@dataclass(frozen=True)
class Mention:
    """One question that names a person: whose row, who is named, in which form, and where."""

    trace_id: int
    key: str
    author: int
    subject: int
    form: str
    text: str
    where: tuple[tuple[str, str], ...]  # (table, column) pairs that carry the text


@dataclass
class Dataset:
    users: list[User]
    traces: list[tuple]
    responses: list[tuple]
    mentions: list[Mention]
    ages: dict[int, float]  # trace_id -> age in days when seeded
    authors: dict[int, int]  # trace_id -> user_id
    keys: dict[int, str]  # trace_id -> recorded_response key


ADDRESS_CHAR = "A-Za-z0-9._%+-"  # what an address can be made of, either side of the @


def needle_pattern(needle: str) -> str:
    """The regex for one needle, with its boundaries. An e-mail address matches only when it is
    not the tail or head of a longer address: not preceded by a character of ADDRESS_CHAR, and
    not followed by one, except that a full stop ends the address when nothing address-like
    follows it ("write to a@x.test." redacts, "a@x.test.com" and "ba@x.test" do not). A name
    matches on word boundaries."""
    body = re.escape(needle)
    if "@" in needle:
        return rf"(?<![{ADDRESS_CHAR}]){body}(?![A-Za-z0-9_%+-]|\.[A-Za-z0-9_%+-])"
    return rf"(?<!\w){body}(?!\w)"


def redact(text: str | None, needles: list[str]) -> tuple[str | None, int]:
    """Replace every case-insensitive, boundary-respecting occurrence of any needle with
    [erased]; return the new text and how many occurrences were replaced. Longer needles
    first, so one that contains another is replaced whole."""
    needles = sorted({n for n in needles if n}, key=len, reverse=True)
    if not text or not needles:
        return text, 0
    pattern = re.compile("|".join(needle_pattern(n) for n in needles), re.IGNORECASE)
    return pattern.subn(ERASED, text)


def make_users(rng: random.Random) -> list[User]:
    """200 synthetic people, 10 to an account. Every first name and surname is a made-up token
    that is neither equal to nor part of any other, so one person's e-mail or name can never
    match inside another's."""
    tokens: list[str] = []

    def fresh(tail: str) -> str:
        while True:
            t = "".join(rng.choice("bdfgklmnprstvz") + rng.choice("aeiou") for _ in range(3)) + tail
            if not any(t in u or u in t for u in tokens):
                tokens.append(t)
                return t.capitalize()

    per_account = USERS // ACCOUNTS
    return [User(i + 1, i // per_account + 1, fresh(""), fresh("n")) for i in range(USERS)]


def mention_text(user: User, form: str, rng: random.Random) -> str:
    if form in (OWN_FORM, EXACT_FORM):
        base = rng.choice((user.email, user.full_name))
        return rng.choice((base, base.upper(), base.lower()))  # a different case is still a match
    return {"at_dot": user.at_dot, "first_only": user.first, "surname_only": user.last}[form]


def build_dataset(seed: int, base: list[tuple], anchor: datetime) -> Dataset:
    """About ROWS traces, one recorded response each, spread evenly over DAYS days before
    `anchor`. `base` is (question, reference sql or None, first expected value or None)."""
    rng = random.Random(seed)
    users = make_users(rng)
    by_account: dict[int, list[User]] = {}
    for u in users:
        by_account.setdefault(u.account_id, []).append(u)

    order = list(range(ROWS))
    rng.shuffle(order)
    plan: dict[int, str] = {}
    cursor = 0
    for form, n in (
        (OWN_FORM, OWN_MENTIONS),
        (EXACT_FORM, OTHER_EXACT_MENTIONS),
        *((f, VARIANT_MENTIONS_PER_FORM) for f in VARIANT_FORMS),
    ):
        for k in order[cursor : cursor + n]:
            plan[k] = form
        cursor += n

    ds = Dataset(users, [], [], [], {}, {}, {})
    for k in range(ROWS):  # k = 0 is the newest row; half a step off the 30-day mark
        age_days = DAYS * (k + 0.5) / ROWS
        trace_id = ROWS - k
        author = users[rng.randrange(USERS)]
        q, ref_sql, expected = base[rng.randrange(len(base))]
        form = plan.get(k)
        question, sql_text = q, ref_sql
        summary = f"1 row, first value {expected}" if ref_sql else "declined: the mart cannot answer"
        where: list[tuple[str, str]] = []
        mentioned: tuple[User, str] | None = None  # who is named, and the text that names them
        if form:
            if form == OWN_FORM:
                subject = author
            else:
                subject = rng.choice(
                    [u for u in by_account[author.account_id] if u.user_id != author.user_id]
                )
            text = mention_text(subject, form, rng)
            mentioned = (subject, text)
            tpl = rng.choice(OWN_TEMPLATES if form == OWN_FORM else OTHER_TEMPLATES)
            question = tpl.format(q=q, x=text)
            where = [("trace", "question"), ("recorded_response", "prompt")]
            if ref_sql and rng.random() < 0.4:
                sql_text = f"{ref_sql} -- about {text}"
                where += [("trace", "sql"), ("recorded_response", "response")]
            if rng.random() < 0.3:
                summary += f"; asked about {text}"
                where += [("trace", "result_summary")]
        prompt = f"{PROMPT_STUB}\nQuestion: {question}"
        response = f"```sql\n{sql_text}\n```" if sql_text else "UNANSWERABLE"
        key = hashlib.sha256(f"{trace_id}:{prompt}".encode()).hexdigest()
        created = anchor - timedelta(days=age_days)
        ds.traces.append((
            trace_id, author.user_id, author.account_id, created,
            question, sql_text, summary, rng.choice(MODELS), rng.choice(("v1", "v2", "v3")),
        ))  # fmt: skip
        ds.responses.append((key, author.user_id, author.account_id, created, prompt, response))
        ds.ages[trace_id] = age_days
        ds.authors[trace_id] = author.user_id
        ds.keys[trace_id] = key
        if form and mentioned:
            named, shown = mentioned
            ds.mentions.append(
                Mention(trace_id, key, author.user_id, named.user_id, form, shown, tuple(where))
            )
    return ds


def choose_subject(authors: dict[int, int], mentions: list[Mention], surviving: set[int]) -> tuple[int, str]:
    """The lowest user_id that has own rows left and is named by others, in an exact form and
    in each variant form; failing that, in an exact form and in some variant form."""
    own = Counter(u for t, u in authors.items() if t in surviving)
    named = {
        f: Counter(m.subject for m in mentions if m.trace_id in surviving and m.form == f) for f in FORMS
    }
    strict = sorted(u for u in own if named[EXACT_FORM][u] and all(named[f][u] for f in VARIANT_FORMS))
    if strict:
        return strict[0], "own rows, exact mentions, and all three variant forms"
    loose = sorted(u for u in own if named[EXACT_FORM][u] and any(named[f][u] for f in VARIANT_FORMS))
    if loose:
        return loose[0], "own rows, exact mentions, and some variant form"
    raise ValueError("no user has own rows and is named in an exact and a variant form")


def score_mentions(
    mentions: list[Mention], subject: int, texts: dict[tuple[str, object], dict], forms: tuple[str, ...]
) -> dict[str, dict[str, int]]:
    """Of the mentions of the subject by other users in `forms`, how many sit in a row that still
    exists (expected) and still carry the mentioned text in one of their columns (present).
    `texts` maps (table, row id) to {column: text}."""
    out = {f: {"expected": 0, "present": 0} for f in forms}
    for m in mentions:
        if m.subject != subject or m.author == subject or m.form not in forms:
            continue
        if ("trace", m.trace_id) not in texts:
            continue
        out[m.form]["expected"] += 1
        for table, col in m.where:
            row = texts.get((table, m.trace_id if table == "trace" else m.key))
            if row and m.text.lower() in (row.get(col) or "").lower():
                out[m.form]["present"] += 1
                break
    return out


def expected_text_matches(
    mentions: list[Mention], subject: int, texts: dict[tuple[str, object], dict], needle: str
) -> int:
    """How many surviving trace rows, by ground truth, hold `needle` because another user's
    variant mention of the subject put it there (the at-dot form holds both names, so a scan
    for a first name finds it as well as the first-name-only mentions)."""
    return sum(
        1
        for m in mentions
        if m.subject == subject
        and m.author != subject
        and m.form in VARIANT_FORMS
        and ("trace", m.trace_id) in texts
        and needle.lower() in m.text.lower()
    )


def check_redaction_only(before: dict, after: dict, needles: list[str]) -> dict:
    """Compare other users' rows before and after erasure ({table: {row id: row tuple}}). Every
    column that is not redactable must be identical; every redactable one must be the old text
    with the needles replaced, nothing else."""
    out = {"rows_before": {}, "rows_after": {}, "rows_changed": {}, "rows_changed_beyond_redaction": 0}
    nontext_differences = 0
    for table, cols in TABLE_COLS.items():
        b, a = before[table], after[table]
        out["rows_before"][table], out["rows_after"][table] = len(b), len(a)
        out["rows_changed_beyond_redaction"] += len(b.keys() ^ a.keys())
        changed = 0
        for rid in b.keys() & a.keys():
            row_changed = beyond = False
            for col, x, y in zip(cols, b[rid], a[rid], strict=True):
                if col in REDACTABLE[table]:
                    row_changed |= x != y
                    beyond |= y != redact(x, needles)[0]
                else:
                    nontext_differences += x != y
                    beyond |= x != y
            changed += row_changed
            out["rows_changed_beyond_redaction"] += beyond
        out["rows_changed"][table] = changed
    out["non_text_columns_identical"] = nontext_differences == 0
    return out


def scan_text(text: str, users: list[User]) -> dict[str, int]:
    """How many times a seeded identity, or anything shaped like an e-mail address, is in a text."""
    low = text.lower()
    return {
        "seeded_emails": sum(low.count(u.email) for u in users),
        "seeded_full_names": sum(low.count(u.full_name.lower()) for u in users),
        "seeded_first_names_or_surnames": sum(
            low.count(u.first.lower()) + low.count(u.last.lower()) for u in users
        ),
        "seeded_at_dot_forms": sum(low.count(u.at_dot) for u in users),
        "email_shaped": len(EMAIL_SHAPED.findall(text)),
    }


def contains_identifier(text: str, users: list[User]) -> bool:
    low = text.lower()
    return any(t.lower() in low for u in users for t in (u.email, u.full_name, u.first, u.last))


def strip_timings(obj):
    """The same structure without any key that ends in _seconds."""
    if isinstance(obj, dict):
        return {k: strip_timings(v) for k, v in obj.items() if not k.endswith("_seconds")}
    if isinstance(obj, list):
        return [strip_timings(v) for v in obj]
    return obj


def differing_paths(a, b, prefix: str = "") -> list[str]:
    """Where two results differ, as key paths (never the values)."""
    if isinstance(a, dict) and isinstance(b, dict):
        return [
            path
            for k in sorted(a.keys() | b.keys())
            for path in (
                differing_paths(a.get(k), b.get(k), f"{prefix}{k}.")
                if k in a and k in b
                else [f"{prefix}{k}"]
            )
        ]
    return [] if a == b else [prefix.rstrip(".")]


def first_zero(steps: dict[str, dict], store: str, who: str) -> str | None:
    """The first step after which the count for `store` and `who` is 0 and stays 0."""
    names = list(steps)
    for i, name in enumerate(names):
        if all(steps[n][who][store] == 0 for n in names[i:]):
            return name
    return None


WAL_DEPENDENT_KEYS = ("pg_wal", "mb_written")  # they depend on where the WAL segments happen to fall


def without_wal_timing(obj: Any) -> Any:
    """The same structure without any pg_wal count and without the MB of filler written."""
    if isinstance(obj, dict):
        return {k: without_wal_timing(v) for k, v in obj.items() if k not in WAL_DEPENDENT_KEYS}
    if isinstance(obj, list):
        return [without_wal_timing(v) for v in obj]
    return obj


def comparable(result: dict) -> dict:
    """What --check compares exactly: everything but timings and the pg_wal counts."""
    return without_wal_timing(strip_timings(result))


def wal_shape_problems(result: dict) -> list[str]:
    """The only things --check asserts about pg_wal: the bytes are there after the seed, and
    gone after the recycle if the recycle says it reached zero. Descriptions, never counts of
    anything else and never an identifier."""
    steps = result["bytes_on_disk"]["steps"]
    problems = [
        f"pg_wal holds no {who} after the seed"
        for who in ("email", "full_name")
        if not steps["after_seed"][who]["pg_wal"] > 0
    ]
    if (
        result["bytes_on_disk"]["wal_recycle"]["zero_reached"]
        and steps["after_wal_recycle"]["email"]["pg_wal"]
    ):
        problems.append(
            "the recycle says pg_wal reached zero, but the last step still counts the e-mail in it"
        )
    return problems


def wal_recycle_note(result: dict) -> str:
    """How much later WAL it took to recycle the e-mail out of pg_wal. --check does not compare
    it (it moves with checkpoint timing), so the message prints this run's figure and the
    recorded one side by side."""
    rec = result["bytes_on_disk"]["wal_recycle"]
    if rec["zero_reached"]:
        return f"gone from pg_wal after {rec['mb_written']} MB of later writes"
    return f"still in pg_wal at the {rec['cap_mb']} MB cap"


def load_base_questions() -> list[tuple]:
    qs = json.loads(QUESTIONS.read_text())["questions"]
    return [(q["question"], q["reference_sql"], q["expected"][0] if q["answerable"] else None) for q in qs]


# ---- the database --------------------------------------------------------------------------


def snapshot(conn) -> dict[str, dict]:
    out = {}
    for table, cols in TABLE_COLS.items():
        rows = conn.execute(f"SELECT {', '.join(cols)} FROM traces.{table}").fetchall()
        out[table] = {r[0]: tuple(r) for r in rows}
    return out


def texts_of(snap: dict[str, dict]) -> dict[tuple[str, object], dict]:
    return {
        (table, rid): dict(zip(TABLE_COLS[table], row, strict=True))
        for table, rows in snap.items()
        for rid, row in rows.items()
    }


def seed(conn, ds: Dataset) -> None:
    with conn.transaction(), conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO traces.identity VALUES (%s, %s, %s, %s)",
            [(u.user_id, u.account_id, u.email, u.full_name) for u in ds.users],
        )
        cur.executemany(f"INSERT INTO traces.trace VALUES ({', '.join(['%s'] * 9)})", ds.traces)
        cur.executemany(
            f"INSERT INTO traces.recorded_response VALUES ({', '.join(['%s'] * 6)})", ds.responses
        )


def retention_job(conn) -> dict:
    """Delete everything older than the retention window, from both tables, in one transaction."""
    started = time.perf_counter()
    with conn.transaction():
        deleted_trace = conn.execute(
            f"DELETE FROM traces.trace WHERE created_at < now() - interval '{RETENTION_DAYS} days'"
        ).rowcount
        deleted_response = conn.execute(
            "DELETE FROM traces.recorded_response "
            f"WHERE created_at < now() - interval '{RETENTION_DAYS} days'"
        ).rowcount
    return {
        "rows_deleted": {"trace": deleted_trace, "recorded_response": deleted_response},
        "retention_job_seconds": round(time.perf_counter() - started, 3),
    }


def erase(conn, subject: int, needles: list[str]) -> dict:
    """(a) delete the subject's rows, (b) redact the subject's identifiers in other users' rows,
    (c) write the audit row; all in one transaction."""
    started = time.perf_counter()
    request_id = "er-" + hashlib.sha256(str(subject).encode()).hexdigest()[:12]
    requested_at = conn.execute("SELECT clock_timestamp()").fetchone()[0]
    redacted = {"trace": 0, "recorded_response": 0}
    occurrences = 0
    with conn.transaction():
        deleted_trace = conn.execute("DELETE FROM traces.trace WHERE user_id = %s", (subject,)).rowcount
        deleted_response = conn.execute(
            "DELETE FROM traces.recorded_response WHERE user_id = %s", (subject,)
        ).rowcount
        for table, cols in REDACTABLE.items():
            pk = KEY[table]
            quoted = ", ".join(f'"{c}"' for c in cols)
            params = [n.lower() for _ in cols for n in needles]
            rows = conn.execute(
                f"SELECT {pk}, {quoted} FROM traces.{table} "
                f"WHERE user_id <> %s AND ({scan_condition(table, len(needles))})",
                [subject, *params],
            ).fetchall()
            for row in rows:
                new = []
                for text in row[1:]:
                    new_text, n = redact(text, needles)
                    new.append(new_text)
                    occurrences += n
                sets = ", ".join(f'"{c}" = %s' for c in cols)
                conn.execute(f"UPDATE traces.{table} SET {sets} WHERE {pk} = %s", [*new, row[0]])
            redacted[table] = len(rows)
        done_at = conn.execute(
            "INSERT INTO traces.erasure_audit VALUES (%s, %s, clock_timestamp(), %s, %s, %s) "
            "RETURNING done_at",
            (request_id, requested_at, deleted_trace, deleted_response, sum(redacted.values())),
        ).fetchone()[0]
    return {
        "own_rows_deleted": {"trace": deleted_trace, "recorded_response": deleted_response},
        "rows_redacted": redacted,
        "occurrences_redacted": occurrences,
        "audit_rows_written": conn.execute("SELECT count(*) FROM traces.erasure_audit").fetchone()[0],
        "within_sla": done_at - requested_at < timedelta(days=ERASURE_SLA_DAYS),
        "erasure_seconds": round(time.perf_counter() - started, 3),
    }


def count_rows(conn, table: str, cond: str, params: list) -> int:
    return conn.execute(f"SELECT count(*) FROM traces.{table} WHERE {cond}", params).fetchone()[0]


def scan_condition(table: str, n_needles: int) -> str:
    return " OR ".join(f'strpos(lower("{c}"), %s) > 0' for c in REDACTABLE[table] for _ in range(n_needles))


def proof(conn, subject: int, ds: Dataset, subject_user: User) -> dict:
    """After erasure, counts only."""
    started = time.perf_counter()
    needles = [subject_user.email.lower(), subject_user.full_name.lower()]
    own = {t: count_rows(conn, t, "user_id = %s", [subject]) for t in TABLE_COLS}
    holding = {
        t: count_rows(conn, t, scan_condition(t, 2), [n for _ in REDACTABLE[t] for n in needles])
        for t in TABLE_COLS
    }
    after = snapshot(conn)
    texts = texts_of(after)
    scored = score_mentions(ds.mentions, subject, texts, (EXACT_FORM, *VARIANT_FORMS))
    variant_strings = {
        "at_dot": subject_user.at_dot,
        "first_only": subject_user.first.lower(),
        "surname_only": subject_user.last.lower(),
    }  # fmt: skip
    scan = {
        f: count_rows(conn, "trace", scan_condition("trace", 1), [s for _ in REDACTABLE["trace"]])
        for f, s in variant_strings.items()
    }
    expected_scan = {
        f: expected_text_matches(ds.mentions, subject, texts, s) for f, s in variant_strings.items()
    }
    return {
        "snapshot_after": after,
        "rows_with_the_subjects_user_id": own,
        "rows_holding_the_subjects_email_or_name": holding,
        "exact_mentions_still_present": scored[EXACT_FORM]["present"],
        "variant_mentions": {
            "by_form": {f: scored[f] for f in VARIANT_FORMS},
            "missed_total": sum(scored[f]["present"] for f in VARIANT_FORMS),
            "text_scan_trace_rows_by_string": scan,
            "text_scan_agrees_with_ground_truth": scan == expected_scan,
        },
        "proof_query_seconds": round(time.perf_counter() - started, 3),
    }


# ---- bytes on disk -------------------------------------------------------------------------


def find_container(port: int) -> str:
    out = subprocess.run(
        ["docker", "ps", "--filter", f"publish={port}", "--format", "{{.Names}}"],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    names = out.stdout.split()
    if out.returncode != 0 or not names:
        raise SystemExit(f"no running container publishes port {port}; start one, or pass --container")
    return names[0]


RELATION_SCRIPT = (
    'cd "$1"; shift; for p; do for f in "$p" "$p".[0-9]*; do '
    '[ -f "$f" ] && grep -a -o -i -F -- "$NEEDLE" "$f"; done; '
    "done | wc -l"
)
WAL_SCRIPT = 'cd "$1"; for f in pg_wal/*; do [ -f "$f" ] && grep -a -o -i -F -- "$NEEDLE" "$f"; done | wc -l'


def docker_count(container: str, script: str, args: list[str], needle: str) -> int:
    """Occurrences of `needle`, any case, in files inside the container. The needle goes in an
    environment variable so it is on no command line and in no error message."""
    out = subprocess.run(
        ["docker", "exec", "-e", "NEEDLE", container, "sh", "-c", script, "sh", *args],
        capture_output=True, text=True, check=False, env={**os.environ, "NEEDLE": needle},
    )  # fmt: skip
    if out.returncode != 0:
        raise RuntimeError("docker exec failed while counting bytes")
    return int(out.stdout.strip())


def relation_paths(conn, table: str) -> list[str]:
    row = conn.execute(
        "SELECT pg_relation_filepath(c.oid), pg_relation_filepath(c.reltoastrelid) "
        "FROM pg_class c WHERE c.oid = %s::regclass",
        (f"traces.{table}",),
    ).fetchone()
    return [p for p in row if p]


def measure_bytes(conn, container: str, datadir: str, subject_user: User) -> dict:
    """Flush, then count the subject's e-mail and name in the table files and in pg_wal."""
    conn.execute("CHECKPOINT")
    out = {}
    for who, needle in (("email", subject_user.email), ("full_name", subject_user.full_name)):
        out[who] = {
            t: docker_count(container, RELATION_SCRIPT, [datadir, *relation_paths(conn, t)], needle)
            for t in TABLE_COLS
        }
        out[who]["pg_wal"] = docker_count(container, WAL_SCRIPT, [datadir], needle)
    return out


def wal_recycle(conn, container: str, datadir: str, subject_user: User) -> dict:
    """The last step: write unrelated WAL, WAL_CHUNK_MB at a time, each chunk an insert into a
    filler table followed by a CHECKPOINT, and after each chunk count the subject's e-mail in
    pg_wal; stop at 0 or after WAL_CAP_MB. A WAL segment that is finished with is recycled, not
    erased: its old bytes stay until the log comes round and overwrites them."""
    started = time.perf_counter()
    settings = {
        s: conn.execute("SELECT current_setting(%s)", (s,)).fetchone()[0]
        for s in ("min_wal_size", "max_wal_size", "wal_segment_size")
    }
    written_mb, reached = 0, False
    conn.execute(f"DROP TABLE IF EXISTS {FILLER}")
    conn.execute(f"CREATE TABLE {FILLER} (filler text)")
    try:
        while written_mb < WAL_CAP_MB and not reached:
            first = conn.execute("SELECT pg_current_wal_lsn()::text").fetchone()[0]
            wrote = 0
            while wrote < WAL_CHUNK_MB * 1024 * 1024:  # about 2 MB of WAL a statement
                conn.execute(f"INSERT INTO {FILLER} SELECT repeat('x', 1000) FROM generate_series(1, 2000)")
                wrote = conn.execute(
                    "SELECT pg_wal_lsn_diff(pg_current_wal_lsn(), %s::pg_lsn)", (first,)
                ).fetchone()[0]
            conn.execute("CHECKPOINT")
            written_mb += WAL_CHUNK_MB
            reached = docker_count(container, WAL_SCRIPT, [datadir], subject_user.email) == 0
    finally:
        conn.execute(f"DROP TABLE IF EXISTS {FILLER}")
    return {
        "chunk_mb": WAL_CHUNK_MB,
        "cap_mb": WAL_CAP_MB,
        "mb_written": written_mb,
        "zero_reached": reached,
        **settings,
        "wal_recycle_seconds": round(time.perf_counter() - started, 3),
    }


# ---- the evaluation set --------------------------------------------------------------------


def scan_eval_set(users: list[User]) -> dict:
    started = time.perf_counter()
    files, total = {}, 0
    for rel in EVAL_FILES:
        counts = scan_text((ROOT / rel).read_text(errors="replace"), users)
        files[rel] = counts
        total += sum(counts.values())
    return {
        "files": files,
        "matches_total": total,
        "eval_scan_seconds": round(time.perf_counter() - started, 3),
    }


# ---- the drill -----------------------------------------------------------------------------


def run_drill(port: int, container: str | None) -> tuple[dict, list[User]]:
    import psycopg

    started = time.perf_counter()
    container = container or find_container(port)
    with psycopg.connect(DSN.format(port=port, role="postgres"), autocommit=True) as conn:
        version = conn.execute("SHOW server_version").fetchone()[0]
        datadir = conn.execute("SHOW data_directory").fetchone()[0]
        anchor = conn.execute("SELECT now()").fetchone()[0]
        ds = build_dataset(SEED, load_base_questions(), anchor)
        by_id = {u.user_id: u for u in ds.users}

        t = time.perf_counter()
        conn.execute(SCHEMA)
        seed(conn, ds)
        seed_seconds = round(time.perf_counter() - t, 3)

        surviving = {tid for tid, age in ds.ages.items() if age < RETENTION_DAYS}
        subject, rule = choose_subject(ds.authors, ds.mentions, surviving)
        subject_user = by_id[subject]
        needles = [subject_user.email, subject_user.full_name]
        survivor_keys = {ds.keys[tid] for tid in surviving}

        seeded = snapshot(conn)  # one read before anything is deleted
        steps: dict[str, dict] = {}
        bytes_seconds = 0.0

        def measure(name: str) -> None:
            nonlocal bytes_seconds
            t0 = time.perf_counter()
            steps[name] = measure_bytes(conn, container, datadir, subject_user)
            bytes_seconds += time.perf_counter() - t0

        measure("after_seed")

        retention = retention_job(conn)
        measure("after_retention_delete")
        t = time.perf_counter()
        left_old = {
            tbl: count_rows(conn, tbl, f"created_at < now() - interval '{RETENTION_DAYS} days'", [])
            for tbl in TABLE_COLS
        }
        remaining = {tbl: count_rows(conn, tbl, "true", []) for tbl in TABLE_COLS}
        retention["rows_remaining"] = remaining
        retention["rows_older_than_retention_left"] = left_old
        retention["retention_check_seconds"] = round(time.perf_counter() - t, 3)
        ids_after_retention = {
            "trace": {r[0] for r in conn.execute("SELECT trace_id FROM traces.trace")},
            "recorded_response": {r[0] for r in conn.execute("SELECT key FROM traces.recorded_response")},
        }
        retention["survivors_match_expectation"] = (
            ids_after_retention["trace"] == surviving
            and ids_after_retention["recorded_response"] == survivor_keys
        )

        # What other users' rows looked like just before erasure, from the one read above.
        live = {"trace": surviving, "recorded_response": survivor_keys}
        before_all = {t_: {i: r for i, r in rows.items() if i in live[t_]} for t_, rows in seeded.items()}
        before_others = {
            t_: {i: r for i, r in rows.items() if r[1] != subject} for t_, rows in before_all.items()
        }
        before_texts = texts_of(before_all)
        own_before = {t_: sum(1 for r in rows.values() if r[1] == subject) for t_, rows in before_all.items()}
        exact_expected = score_mentions(ds.mentions, subject, before_texts, (EXACT_FORM, *VARIANT_FORMS))
        occurrences_expected = sum(
            len(m.where)
            for m in ds.mentions
            if m.subject == subject and m.form == EXACT_FORM and m.trace_id in surviving
        )

        erasure = erase(conn, subject, needles)
        measure("after_erasure_no_vacuum")

        checked = proof(conn, subject, ds, subject_user)
        after = checked.pop("snapshot_after")
        others = check_redaction_only(before_others, after, needles)
        checked["other_users_rows"] = others

        erasure["own_rows_before"] = own_before
        erasure["exact_mentions_in_other_users_rows"] = {
            "rows_expected_from_ground_truth": exact_expected[EXACT_FORM]["expected"],
            "occurrences_expected_from_ground_truth": occurrences_expected,
            "matches_ground_truth": (
                erasure["own_rows_deleted"] == own_before
                and erasure["rows_redacted"]["trace"] == exact_expected[EXACT_FORM]["expected"]
                and erasure["rows_redacted"]["recorded_response"] == exact_expected[EXACT_FORM]["expected"]
                and erasure["occurrences_redacted"] == occurrences_expected
            ),
        }
        erasure["variant_mentions_missed_by_form"] = {
            f: checked["variant_mentions"]["by_form"][f]["present"] for f in VARIANT_FORMS
        }
        erasure["selection"] = {
            "rule": rule,
            "variant_mentions_in_other_users_rows": {f: exact_expected[f]["expected"] for f in VARIANT_FORMS},
        }

        t = time.perf_counter()
        conn.execute("VACUUM traces.trace")
        conn.execute("VACUUM traces.recorded_response")
        vacuum_seconds = round(time.perf_counter() - t, 3)
        measure("after_vacuum")
        t = time.perf_counter()
        conn.execute("VACUUM FULL traces.trace")
        conn.execute("VACUUM FULL traces.recorded_response")
        vacuum_full_seconds = round(time.perf_counter() - t, 3)
        measure("after_vacuum_full")

        recycle = wal_recycle(conn, container, datadir, subject_user)
        measure("after_wal_recycle")
        recycle["table_files_still_zero"] = all(
            steps["after_wal_recycle"][who][tbl] == 0 for who in ("email", "full_name") for tbl in TABLE_COLS
        )

    result = {
        "config": {
            "seed": SEED,
            "users": USERS,
            "accounts": ACCOUNTS,
            "rows": ROWS,
            "days": DAYS,
            "retention_days": RETENTION_DAYS,
            "erasure_sla_days": ERASURE_SLA_DAYS,
            "own_mentions": OWN_MENTIONS,
            "other_exact_mentions": OTHER_EXACT_MENTIONS,
            "variant_mentions_per_form": VARIANT_MENTIONS_PER_FORM,
            "server_version": version,
            "autovacuum_on_the_two_tables": False,
        },
        "seed_seconds": seed_seconds,
        "retention": retention,
        "erasure": erasure,
        "proof": checked,
        "bytes_on_disk": {
            "counted": "occurrences of the subject's e-mail and full name, any case, in the table files "
            "(and their TOAST files) and in every file in pg_wal, after CHECKPOINT",
            "steps": steps,
            "wal_recycle": recycle,
            "first_step_with_zero_that_stays_zero": {
                who: {s: first_zero(steps, s, who) for s in (*TABLE_COLS, "pg_wal")}
                for who in ("email", "full_name")
            },
            "vacuum_seconds": vacuum_seconds,
            "vacuum_full_seconds": vacuum_full_seconds,
            "bytes_measurement_seconds": round(bytes_seconds, 3),
        },
        "eval_set_scan": scan_eval_set(ds.users),
        "total_seconds": round(time.perf_counter() - started, 3),
    }
    return result, ds.users


def summary(r: dict) -> str:
    e, p, b = r["erasure"], r["proof"], r["bytes_on_disk"]["steps"]
    lines = [
        f"retention: deleted {r['retention']['rows_deleted']}, older than {RETENTION_DAYS} days left "
        f"{r['retention']['rows_older_than_retention_left']}, {r['retention']['retention_job_seconds']} s",
        f"erasure: own rows deleted {e['own_rows_deleted']}, rows redacted {e['rows_redacted']}, "
        f"occurrences {e['occurrences_redacted']}, matches ground truth "
        f"{e['exact_mentions_in_other_users_rows']['matches_ground_truth']}, {e['erasure_seconds']} s",
        f"proof: subject rows {p['rows_with_the_subjects_user_id']}, rows holding identifiers "
        f"{p['rows_holding_the_subjects_email_or_name']}, variant mentions missed "
        f"{p['variant_mentions']['missed_total']}, rows changed beyond redaction "
        f"{p['other_users_rows']['rows_changed_beyond_redaction']}",
    ]
    lines += [f"bytes {name}: email {counts['email']}" for name, counts in b.items()]
    w = r["bytes_on_disk"]["wal_recycle"]
    lines.append(
        f"wal recycle: {w['mb_written']} MB of unrelated WAL, zero reached {w['zero_reached']}, "
        f"table files still zero {w['table_files_still_zero']}"
    )
    lines.append(f"eval set: {r['eval_set_scan']['matches_total']} matches")
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--port", type=int, default=PORT, help="the Postgres to run the drill in (default MART_PORT or 55442)"
    )
    ap.add_argument("--container", help="its container name (default: the one publishing --port)")
    ap.add_argument(
        "--check",
        action="store_true",
        help="fail if anything but the timings and the pg_wal counts differs from the published file",
    )
    args = ap.parse_args()
    try:
        result, users = run_drill(args.port, args.container)
        text = json.dumps(result, indent=2) + "\n"
        if contains_identifier(text, users):
            raise RuntimeError("an identifier reached the results")
    except Exception as e:  # never print what a database error may quote
        if os.environ.get("RETENTION_DEBUG"):
            raise
        raise SystemExit(f"the drill failed: {type(e).__name__}") from None
    print(summary(result))
    if args.check:
        if not RESULT.exists():
            raise SystemExit(f"{RESULT.relative_to(ROOT)} does not exist")
        problems = wal_shape_problems(result)
        recorded = json.loads(RESULT.read_text())
        diff = differing_paths(comparable(recorded), comparable(result))
        if diff or problems:
            raise SystemExit(
                f"{RESULT.relative_to(ROOT)} differs from this run at: {', '.join(diff) or 'nothing'}"
                + "".join(f"; {p}" for p in problems)
            )
        print(
            f"matches {RESULT.relative_to(ROOT)} (timings and pg_wal counts aside; the pg_wal shape holds: "
            f"{wal_recycle_note(result)}, recorded: {wal_recycle_note(recorded)})"
        )
        return
    RESULT.write_text(text)
    print(f"wrote {RESULT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
