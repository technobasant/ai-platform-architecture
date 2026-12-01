"""The retention drill's pure parts: redaction, the ground truth the drill scores itself against,
the redaction-only check, subject choice and the evaluation-set scan. No database needed."""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lab"))

import random  # noqa: E402

import retention as r  # noqa: E402

ANCHOR = datetime(2026, 12, 1, tzinfo=UTC)
EMAIL, NAME = "ana.li@example.test", "Ana Li"


# ---- redaction -----------------------------------------------------------------------------


def test_redaction_is_case_insensitive_and_replaces_every_occurrence() -> None:
    text = "Does ANA.LI@example.test match ana li? ana.li@example.test and Ana Li again."
    out, n = r.redact(text, [EMAIL, NAME])
    assert out == "Does [erased] match [erased]? [erased] and [erased] again."
    assert n == 4


def test_redaction_leaves_other_text_alone() -> None:
    text = "How many reports did bo.chen@example.test create? Ana, or Li, or ana.li at example dot test?"
    out, n = r.redact(text, [EMAIL, NAME])
    assert (out, n) == (text, 0)  # other people, and the forms exact matching misses, stay
    assert r.redact("", [EMAIL]) == ("", 0)
    assert r.redact(None, [EMAIL]) == (None, 0)
    assert r.redact(text, []) == (text, 0)


def test_redaction_treats_the_needle_as_literal_text_and_prefers_the_longer_one() -> None:
    assert r.redact("anaXli@example.test", [EMAIL]) == ("anaXli@example.test", 0)  # '.' is not a wildcard
    assert r.redact("Ana Li Smith", ["Ana", "Ana Li"]) == ("[erased] Smith", 1)


def test_an_address_inside_a_longer_address_is_another_address() -> None:
    a = "an@x.test"
    assert r.redact("write to jan@x.test", [a]) == ("write to jan@x.test", 0)  # preceded by a letter
    assert r.redact("write to x.an@x.test", [a]) == ("write to x.an@x.test", 0)  # ... or a dot
    assert r.redact("write to an@x.test.com", [a]) == ("write to an@x.test.com", 0)  # followed by a label
    assert r.redact("write to an@x.testing", [a]) == ("write to an@x.testing", 0)
    assert r.redact("write to an@x.test-2", [a]) == ("write to an@x.test-2", 0)
    assert r.redact("write to an@x.test+tag", [a]) == ("write to an@x.test+tag", 0)
    assert r.redact("jan@x.test and an@x.test", [a]) == ("jan@x.test and [erased]", 1)  # only the real one


def test_an_address_in_punctuation_is_redacted() -> None:
    a = "a@x.test"
    assert r.redact("<a@x.test>,", [a]) == ("<[erased]>,", 1)
    assert r.redact("a@x.test.", [a]) == ("[erased].", 1)  # the full stop ends the sentence
    assert r.redact("Send it to a@x.test. Thanks", [a]) == ("Send it to [erased]. Thanks", 1)
    assert r.redact("(a@x.test); 'a@x.test': a@x.test?", [a]) == ("([erased]); '[erased]': [erased]?", 3)
    assert r.redact("mail:a@x.test", [a]) == ("mail:[erased]", 1)
    assert r.redact("-- about A@X.TEST", [a]) == ("-- about [erased]", 1)  # case still does not matter


def test_a_name_matches_on_word_boundaries_and_in_any_case() -> None:
    assert r.redact("Banana Li and Ana Lisa", [NAME]) == ("Banana Li and Ana Lisa", 0)
    assert r.redact("ana li. ANA LI's, (Ana Li)", [NAME]) == ("[erased]. [erased]'s, ([erased])", 3)
    assert r.redact("Ana  Li", [NAME]) == ("Ana  Li", 0)  # not the same words with different spacing
    assert r.redact("ana.li@example.test", [NAME]) == ("ana.li@example.test", 0)  # a name is not an address


def test_redaction_is_idempotent() -> None:
    once, _ = r.redact("write to ana.li@example.test", [EMAIL])
    assert r.redact(once, [EMAIL]) == (once, 0)


# ---- the seed and its ground truth ---------------------------------------------------------


def test_synthetic_users_are_unique_on_example_test_and_never_contain_one_another() -> None:
    users = r.make_users(random.Random(1))
    assert len(users) == r.USERS and {u.account_id for u in users} == set(range(1, r.ACCOUNTS + 1))
    assert all(u.email.endswith("@example.test") for u in users)
    emails = [u.email for u in users]
    assert len(set(emails)) == len(emails)
    tokens = [t.lower() for u in users for t in (u.first, u.last)]
    assert not any(a in b for i, a in enumerate(tokens) for j, b in enumerate(tokens) if i != j)


def test_the_dataset_is_deterministic_and_half_of_it_is_older_than_the_retention_window() -> None:
    base = r.load_base_questions()
    one, two = r.build_dataset(r.SEED, base, ANCHOR), r.build_dataset(r.SEED, base, ANCHOR)
    assert one.traces == two.traces and one.responses == two.responses and one.mentions == two.mentions
    assert len(one.traces) == len(one.responses) == r.ROWS
    assert len({row[0] for row in one.responses}) == r.ROWS  # keys are unique
    assert sum(1 for age in one.ages.values() if age >= r.RETENTION_DAYS) == r.ROWS // 2
    assert all(0 < age < r.DAYS for age in one.ages.values())
    counts = {f: sum(1 for m in one.mentions if m.form == f) for f in r.FORMS}
    assert counts == {
        r.OWN_FORM: r.OWN_MENTIONS,
        r.EXACT_FORM: r.OTHER_EXACT_MENTIONS,
        **dict.fromkeys(r.VARIANT_FORMS, r.VARIANT_MENTIONS_PER_FORM),
    }


def test_every_mention_is_in_the_columns_the_ground_truth_says_and_names_the_right_person() -> None:
    ds = r.build_dataset(r.SEED, r.load_base_questions(), ANCHOR)
    traces = {row[0]: dict(zip(r.TABLE_COLS["trace"], row, strict=True)) for row in ds.traces}
    responses = {
        row[0]: dict(zip(r.TABLE_COLS["recorded_response"], row, strict=True)) for row in ds.responses
    }
    by_id = {u.user_id: u for u in ds.users}
    for m in ds.mentions:
        for table, col in m.where:
            row = traces[m.trace_id] if table == "trace" else responses[m.key]
            assert m.text.lower() in row[col].lower()
        subject = by_id[m.subject]
        assert (m.author == m.subject) == (m.form == r.OWN_FORM)
        if m.form != r.OWN_FORM:
            assert by_id[m.author].account_id == subject.account_id  # another user of the same account
        if m.form in (r.OWN_FORM, r.EXACT_FORM):
            assert m.text.lower() in (subject.email, subject.full_name.lower())


def test_the_chosen_subject_has_own_rows_and_is_named_in_every_form() -> None:
    ds = r.build_dataset(r.SEED, r.load_base_questions(), ANCHOR)
    surviving = {t for t, a in ds.ages.items() if a < r.RETENTION_DAYS}
    subject, rule = r.choose_subject(ds.authors, ds.mentions, surviving)
    assert subject == r.choose_subject(ds.authors, ds.mentions, surviving)[0]  # deterministic
    assert any(a == subject for t, a in ds.authors.items() if t in surviving)
    named = {m.form for m in ds.mentions if m.subject == subject and m.trace_id in surviving}
    assert {r.EXACT_FORM, *r.VARIANT_FORMS} <= named and "all three" in rule


def _m(trace_id: int, author: int, subject: int, form: str, text: str, where: tuple) -> r.Mention:
    return r.Mention(trace_id, f"k{trace_id}", author, subject, form, text, where)


def test_subject_choice_falls_back_when_no_user_is_named_in_every_form() -> None:
    authors = {1: 10, 2: 20, 3: 30}
    mentions = [
        _m(1, 10, 20, r.EXACT_FORM, "x", (("trace", "question"),)),
        _m(2, 10, 20, "first_only", "y", (("trace", "question"),)),
    ]
    assert r.choose_subject(authors, mentions, {1, 2, 3}) == (
        20,
        "own rows, exact mentions, and some variant form",
    )
    assert not any(r.choose_subject(authors, mentions, {1, 2, 3})[0] == u for u in (10, 30))


# ---- scoring -------------------------------------------------------------------------------


def test_scoring_counts_variant_mentions_that_are_still_there_in_rows_that_still_exist() -> None:
    q = (("trace", "question"), ("recorded_response", "prompt"))
    mentions = [
        _m(1, 10, 99, "first_only", "Ana", q),
        _m(2, 10, 99, "first_only", "Ana", q),  # its row was deleted: not expected
        _m(3, 10, 99, "surname_only", "Li", q),  # redacted away: expected, not present
        _m(4, 10, 98, "first_only", "Bo", q),  # someone else
        _m(5, 99, 99, "first_only", "Ana", q),  # the subject's own row
    ]
    texts = {
        ("trace", 1): {"question": "is ana in?"},
        ("recorded_response", "k1"): {"prompt": "is ana in?"},
        ("trace", 3): {"question": "is [erased] in?"},
        ("recorded_response", "k3"): {"prompt": "is [erased] in?"},
        ("trace", 4): {"question": "bo?"},
        ("trace", 5): {"question": "ana"},
    }
    got = r.score_mentions(mentions, 99, texts, r.VARIANT_FORMS)
    assert got["first_only"] == {"expected": 1, "present": 1}
    assert got["surname_only"] == {"expected": 1, "present": 0}
    assert got["at_dot"] == {"expected": 0, "present": 0}


def test_scoring_finds_a_mention_in_any_one_of_its_columns() -> None:
    where = (("trace", "question"), ("trace", "sql"))
    m = _m(1, 10, 99, "at_dot", "ana.li at example dot test", where)
    texts = {("trace", 1): {"question": "[erased]", "sql": "SELECT 1 -- ANA.LI AT EXAMPLE DOT TEST"}}
    assert r.score_mentions([m], 99, texts, r.VARIANT_FORMS)["at_dot"] == {"expected": 1, "present": 1}


def test_a_scan_for_a_name_also_finds_the_at_dot_form_that_holds_it() -> None:
    m = _m(1, 10, 99, "at_dot", "ana.li at example dot test", (("trace", "question"),))
    texts = {("trace", 1): {"question": "ana.li at example dot test"}}
    assert r.expected_text_matches([m], 99, texts, "ana") == 1
    assert r.expected_text_matches([m], 99, texts, "bo") == 0
    assert r.expected_text_matches([m], 98, texts, "ana") == 0


# ---- other users' rows are changed only by redaction ---------------------------------------


def _rows(question: str = "q", model: str = "m") -> dict:
    t = datetime(2026, 11, 1, tzinfo=UTC)
    return {
        "trace": {1: (1, 10, 1, t, question, "SELECT 1", "1 row", model, "v1")},
        "recorded_response": {"k": ("k", 10, 1, t, f"Question: {question}", "SELECT 1")},
    }


def test_a_redaction_only_change_is_accepted() -> None:
    before = _rows("did ana.li@example.test do it?")
    after = _rows("did [erased] do it?")
    after["recorded_response"]["k"] = (
        "k",
        10,
        1,
        before["trace"][1][3],
        "Question: did [erased] do it?",
        "SELECT 1",
    )
    out = r.check_redaction_only(before, after, [EMAIL])
    assert out["non_text_columns_identical"] and out["rows_changed_beyond_redaction"] == 0
    assert out["rows_changed"] == {"trace": 1, "recorded_response": 1}
    assert out["rows_before"] == out["rows_after"] == {"trace": 1, "recorded_response": 1}


def test_any_other_change_is_flagged() -> None:
    before = _rows("did ana.li@example.test do it?")
    rewritten = _rows("something else entirely")  # text changed, but not by redaction
    assert r.check_redaction_only(before, rewritten, [EMAIL])["rows_changed_beyond_redaction"] >= 1
    plain = _rows("a plain question")
    other_model = _rows("a plain question", model="other")  # a non-text column changed
    out = r.check_redaction_only(plain, other_model, [EMAIL])
    assert not out["non_text_columns_identical"] and out["rows_changed_beyond_redaction"] == 1
    lost = _rows("a plain question")
    lost["trace"].clear()  # a row went missing
    assert r.check_redaction_only(plain, lost, [EMAIL])["rows_changed_beyond_redaction"] == 1
    assert (
        r.check_redaction_only(before, _rows("did ana.li@example.test do it?"), [EMAIL])[
            "rows_changed_beyond_redaction"
        ]
        == 2
    )  # a mention that was not redacted is not "redaction only" either


# ---- the evaluation-set scan and the output ------------------------------------------------


def test_the_scan_counts_seeded_identities_and_anything_shaped_like_an_address() -> None:
    users = [r.User(1, 1, "Kemoza", "Tavomin")]
    assert r.scan_text("a clean question about reports", users) == dict.fromkeys(
        (
            "seeded_emails",
            "seeded_full_names",
            "seeded_first_names_or_surnames",
            "seeded_at_dot_forms",
            "email_shaped",
        ),
        0,
    )
    text = "KEMOZA.TAVOMIN@example.test, Kemoza Tavomin, kemoza.tavomin at example dot test, bo@corp.io"
    got = r.scan_text(text, users)
    assert got["seeded_emails"] == 1 and got["seeded_full_names"] == 1 and got["seeded_at_dot_forms"] == 1
    assert got["email_shaped"] == 2 and got["seeded_first_names_or_surnames"] == 6


def test_the_published_question_set_and_its_sources_have_no_address_shaped_text() -> None:
    users = r.make_users(random.Random(r.SEED))
    for rel in r.EVAL_FILES:
        counts = r.scan_text((r.ROOT / rel).read_text(errors="replace"), users)
        assert not any(counts.values()), rel


def test_the_guard_finds_an_identifier_in_text_and_not_in_counts() -> None:
    users = [r.User(1, 1, "Kemoza", "Tavomin")]
    assert r.contains_identifier('{"x": "kemoza"}', users)
    assert r.contains_identifier("someone.else@example.test and KEMOZA.TAVOMIN@example.test", users)
    assert not r.contains_identifier('{"rows": 12, "within_sla": true}', users)


def test_timings_are_the_only_thing_a_comparison_ignores() -> None:
    a = {"x": 1, "step_seconds": 0.2, "nested": {"y": [1, {"z_seconds": 3, "k": 2}], "total_seconds": 9}}
    assert r.strip_timings(a) == {"x": 1, "nested": {"y": [1, {"k": 2}]}}
    assert r.differing_paths({"a": {"b": 1, "c": 2}, "d": 1}, {"a": {"b": 1, "c": 3}, "e": 1}) == [
        "a.c",
        "d",
        "e",
    ]


def test_the_first_step_that_clears_a_store_is_the_one_after_which_it_stays_at_zero() -> None:
    steps = {
        "one": {"email": {"trace": 3, "pg_wal": 5}},
        "two": {"email": {"trace": 0, "pg_wal": 5}},
        "three": {"email": {"trace": 1, "pg_wal": 5}},  # back up: not cleared yet
        "four": {"email": {"trace": 0, "pg_wal": 5}},
    }
    assert r.first_zero(steps, "trace", "email") == "four"
    assert r.first_zero(steps, "pg_wal", "email") is None


def _result(after_seed_wal: int = 12, recycled_wal: int = 0, reached: bool = True) -> dict:
    zero = {"trace": 0, "recorded_response": 0}
    seeded = {"trace": 6, "recorded_response": 5, "pg_wal": after_seed_wal}
    return {
        "bytes_on_disk": {
            "steps": {
                "after_seed": {"email": dict(seeded), "full_name": dict(seeded)},
                "after_wal_recycle": {
                    "email": {**zero, "pg_wal": recycled_wal},
                    "full_name": {**zero, "pg_wal": 3},
                },
            },
            "first_step_with_zero_that_stays_zero": {"email": {"trace": "after_vacuum_full", "pg_wal": None}},
            "wal_recycle": {"mb_written": 112, "zero_reached": reached, "wal_recycle_seconds": 4.1, "x": 1},
        },
        "retention": {"retention_job_seconds": 0.1, "rows_deleted": {"trace": 2500}},
    }


def test_a_comparison_ignores_the_pg_wal_counts_and_the_filler_written_and_nothing_else() -> None:
    a, b = _result(), _result(after_seed_wal=18, recycled_wal=7, reached=True)
    b["bytes_on_disk"]["wal_recycle"]["mb_written"] = 160
    b["bytes_on_disk"]["wal_recycle"]["wal_recycle_seconds"] = 9.9
    b["bytes_on_disk"]["first_step_with_zero_that_stays_zero"]["email"]["pg_wal"] = "after_wal_recycle"
    assert r.differing_paths(r.comparable(a), r.comparable(b)) == []
    assert "pg_wal" not in str(r.comparable(a)) and "mb_written" not in str(r.comparable(a))
    b["bytes_on_disk"]["steps"]["after_seed"]["email"]["trace"] = 7  # a table-file count is exact
    b["bytes_on_disk"]["wal_recycle"]["zero_reached"] = False  # and so is whether the recycle got there
    b["retention"]["rows_deleted"]["trace"] = 2499
    assert r.differing_paths(r.comparable(a), r.comparable(b)) == [
        "bytes_on_disk.steps.after_seed.email.trace",
        "bytes_on_disk.wal_recycle.zero_reached",
        "retention.rows_deleted.trace",
    ]


def test_the_pg_wal_shape_is_some_after_the_seed_and_none_after_the_recycle_if_it_reached_zero() -> None:
    assert r.wal_shape_problems(_result()) == []
    assert r.wal_shape_problems(_result(after_seed_wal=1, recycled_wal=0)) == []
    assert r.wal_shape_problems(_result(after_seed_wal=0)) == [
        "pg_wal holds no email after the seed",
        "pg_wal holds no full_name after the seed",
    ]
    assert len(r.wal_shape_problems(_result(recycled_wal=2, reached=True))) == 1
    assert r.wal_shape_problems(_result(recycled_wal=2, reached=False)) == []  # it never claimed zero
