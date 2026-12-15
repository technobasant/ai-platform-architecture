"""Canary: a fixed, seeded sample of gold questions sent to the live guard on a schedule, scored by result hash.

  python -m sql_guard.canary --url http://127.0.0.1:8098 --interval 300          # long-running, metrics on :9099
  python -m sql_guard.canary --url http://127.0.0.1:8098 --once                  # one run, JSON summary on stdout

The questions are the first N of a seeded shuffle of the gold file, so every run sends the same ones; a change in the
ratios then comes from the model, the prompt or Trino, not from the sample. Scoring is loadtest.py's: a question
counts as correct when the guard answered `ok` and the result hash equals the gold hash. A question counts as valid when
the guard answered `ok` (the SQL passed validation and Trino ran it). A guard that cannot be reached scores 0 on both.

Metrics (own registry, port 9099 by default): sqlguard_canary_correct_ratio, sqlguard_canary_valid_ratio,
sqlguard_canary_last_run_timestamp_seconds, sqlguard_canary_run_duration_seconds, sqlguard_canary_questions,
sqlguard_canary_runs_total. If the guard requires a bearer token, put it in SQLGUARD_CANARY_TOKEN (never logged).
"""

import argparse
import asyncio
import json
import os
import sys
import time
from collections import Counter

import httpx
from prometheus_client import CollectorRegistry, Gauge, start_http_server
from prometheus_client import Counter as PromCounter
from sqlgen.common import DATA

from sql_guard.loadtest import one, sample

DEFAULT_GOLD = "fresh5/test"  # a split under data/, as in loadtest.py --split
FIELDS = (
    "id",
    "schema",
    "template_id",
    "difficulty",
    "tables_used",
    "question",
    "gold_result_hash",
    "gold_ordered",
)


class CanaryMetrics:
    def __init__(self):
        self.registry = CollectorRegistry()
        self.correct = Gauge(
            "sqlguard_canary_correct_ratio",
            "Share of canary questions whose result matched the gold result",
            registry=self.registry,
        )
        self.valid = Gauge(
            "sqlguard_canary_valid_ratio",
            "Share of canary questions the guard answered ok (valid SQL that ran)",
            registry=self.registry,
        )
        self.last_run = Gauge(
            "sqlguard_canary_last_run_timestamp_seconds",
            "Unix time the last canary run finished",
            registry=self.registry,
        )
        self.duration = Gauge(
            "sqlguard_canary_run_duration_seconds", "Wall time of the last canary run", registry=self.registry
        )
        self.questions = Gauge(
            "sqlguard_canary_questions", "Questions in one canary run", registry=self.registry
        )
        self.runs = PromCounter("sqlguard_canary_runs_total", "Canary runs finished", registry=self.registry)

    def record(self, summary):
        self.correct.set(summary["correct_ratio"])
        self.valid.set(summary["valid_ratio"])
        self.duration.set(summary["duration_s"])
        self.questions.set(summary["n"])
        self.last_run.set(time.time())
        self.runs.inc()


def load_gold(split, n, seed, data_dir=DATA):
    """The N questions of a run: a seeded sample of data/<split>.jsonl (a path ending in .jsonl is read as given)."""
    path = split if str(split).endswith(".jsonl") else data_dir / f"{split}.jsonl"
    with open(path) as f:
        recs = [json.loads(line) for line in f if line.strip()]
    missing = [k for k in FIELDS if recs and k not in recs[0]]
    if missing:
        raise ValueError(f"{path}: gold records lack {', '.join(missing)}")
    return sample(recs, n, seed)[0]


def summarize(rows, duration_s):
    n = len(rows)
    return {
        "n": n,
        "valid_ratio": sum(1 for r in rows if r.get("outcome") == "ok") / n if n else 0.0,
        "correct_ratio": sum(1 for r in rows if r.get("correct")) / n if n else 0.0,
        "outcomes": dict(Counter(r.get("outcome") for r in rows)),
        "wrong": [
            {"id": r["id"], "outcome": r.get("outcome"), "error": r.get("error")}
            for r in rows
            if not r.get("correct")
        ],
        "duration_s": round(duration_s, 3),
    }


async def run_once(client, url, recs, max_rows=1000):
    """One pass over the sample, one question at a time (the canary must not load the guard)."""
    t0 = time.perf_counter()
    rows = [await one(client, url, rec, max_rows) for rec in recs]
    return summarize(rows, time.perf_counter() - t0)


def _client(timeout_s):
    token = os.environ.get("SQLGUARD_CANARY_TOKEN")
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return httpx.AsyncClient(timeout=timeout_s, headers=headers)


async def serve_forever(a, recs):
    metrics = CanaryMetrics()
    start_http_server(a.port, addr=a.bind, registry=metrics.registry)
    print(
        json.dumps(
            {
                "event": "canary_started",
                "url": a.url,
                "n": len(recs),
                "interval_s": a.interval,
                "port": a.port,
            }
        ),
        flush=True,
    )
    async with _client(a.timeout) as client:
        while True:
            started = time.monotonic()
            summary = await run_once(client, a.url, recs)
            metrics.record(summary)
            print(
                json.dumps(
                    {k: summary[k] for k in ("n", "valid_ratio", "correct_ratio", "duration_s", "outcomes")}
                ),
                flush=True,
            )
            await asyncio.sleep(max(0.0, a.interval - (time.monotonic() - started)))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--url", default="http://127.0.0.1:8098", help="base URL of the guard")
    ap.add_argument(
        "--gold", default=DEFAULT_GOLD, help="split under data/ (or a .jsonl path) with gold_result_hash"
    )
    ap.add_argument("--n", type=int, default=20, help="questions per run")
    ap.add_argument(
        "--seed", type=int, default=0, help="seed of the sample; keep it fixed so runs are comparable"
    )
    ap.add_argument(
        "--interval",
        type=float,
        default=300.0,
        help="seconds from the start of one run to the start of the next",
    )
    ap.add_argument("--timeout", type=float, default=120.0, help="seconds per question")
    ap.add_argument("--port", type=int, default=9099, help="port of the metrics endpoint")
    ap.add_argument("--bind", default="127.0.0.1", help="address of the metrics endpoint")
    ap.add_argument("--once", action="store_true", help="run once, print a JSON summary, exit")
    a = ap.parse_args(argv)
    recs = load_gold(a.gold, a.n, a.seed)
    if a.once:

        async def go():
            async with _client(a.timeout) as client:
                return await run_once(client, a.url, recs)

        print(json.dumps({"url": a.url, "gold": a.gold, "seed": a.seed, **asyncio.run(go())}, indent=2))
        return 0
    try:
        asyncio.run(serve_forever(a, recs))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
