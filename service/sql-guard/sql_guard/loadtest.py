"""Closed-loop load test of the guard with questions from data/test.jsonl (or --split, e.g. v2/test), scored against gold_result_hash.

  python -m sql_guard.loadtest run --label np1 --concurrency 1 4 8 --requests 40 --out-dir results/sql-guard/base_model
  python -m sql_guard.loadtest summarize results/sql-guard/base_model

Closed loop: `concurrency` workers each send the next request as soon as the previous one returns. Every level uses the
same sampled questions (seeded), after an unscored warm-up. Execution accuracy uses sqlgen.common.result_hash on the
rows and column types returned by the guard, exactly as eval/score.py hashes a prediction; requests ask for
max_rows=10000 (the guard's hard cap) so the 5,000-row gold ceiling is never cut by the row limit.
Latencies are client-side end to end; stage latencies are the guard's own timings_ms.
"""

import argparse
import asyncio
import json
import random
import time
from collections import Counter
from pathlib import Path

import httpx
from sqlgen.common import DATA, result_hash

STAGES = ("retrieve", "generate", "validate", "explain", "execute")


def pct(xs, p):
    """Linear-interpolated percentile."""
    if not xs:
        return None
    xs = sorted(xs)
    k = (len(xs) - 1) * p / 100
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def dist(xs):
    return {
        "n": len(xs),
        "p50": pct(xs, 50),
        "p95": pct(xs, 95),
        "p99": pct(xs, 99),
        "mean": (sum(xs) / len(xs)) if xs else None,
        "max": max(xs) if xs else None,
    }


def sample(records, n, seed):
    rng = random.Random(seed)
    recs = list(records)
    rng.shuffle(recs)
    return [recs[i % len(recs)] for i in range(n)], recs[n:]


async def one(client, url, rec, max_rows):
    t0 = time.perf_counter()
    row = {"id": rec["id"], "schema": rec["schema"], "difficulty": rec["difficulty"]}
    try:
        r = await client.post(
            f"{url}/v1/query",
            json={"question": rec["question"], "schema": rec["schema"], "max_rows": max_rows},
        )
        row["e2e_ms"] = (time.perf_counter() - t0) * 1000
        row["http"] = r.status_code
        j = r.json()
    except (httpx.HTTPError, ValueError) as e:
        row.update(
            e2e_ms=(time.perf_counter() - t0) * 1000,
            http=None,
            outcome=f"client_error:{type(e).__name__}",
            correct=False,
        )
        return row
    row["outcome"] = j.get("outcome")
    row["stages_ms"] = j.get("timings_ms", {})
    row["tokens"] = j.get("tokens")
    row["tables"] = j.get("tables")
    row["sql"] = j.get("sql")
    row["row_count"] = j.get("row_count")
    row["truncated"] = j.get("truncated")
    row["retrieval_hit"] = set(rec["tables_used"]) <= set(j.get("tables") or [])
    row["error"] = (j.get("error") or {}).get("type") or (j.get("rejection") or {}).get("reason")
    row["correct"] = False
    if j.get("outcome") == "ok":
        types = [c["type"] for c in j["columns"]]
        row["correct"] = result_hash(types, j["rows"], rec["gold_ordered"]) == rec["gold_result_hash"]
    return row


async def run_level(url, recs, concurrency, max_rows, timeout):
    queue = asyncio.Queue()
    for rec in recs:
        queue.put_nowait(rec)
    results = []
    async with httpx.AsyncClient(
        timeout=timeout, limits=httpx.Limits(max_connections=concurrency + 2)
    ) as client:

        async def worker():
            while True:
                try:
                    rec = queue.get_nowait()
                except asyncio.QueueEmpty:
                    return
                results.append(await one(client, url, rec, max_rows))

        t0 = time.perf_counter()
        await asyncio.gather(*[worker() for _ in range(concurrency)])
        wall = time.perf_counter() - t0
    return results, wall


def summarize_level(label, concurrency, results, wall, extra):
    n = len(results)
    outcomes = Counter(r["outcome"] for r in results)
    ok = [r for r in results if r["outcome"] == "ok"]
    correct = sum(r["correct"] for r in results)
    stages = {s: dist([r["stages_ms"][s] for r in results if s in r.get("stages_ms", {})]) for s in STAGES}
    comp = [r["tokens"]["completion"] for r in results if r.get("tokens") and r["tokens"].get("completion")]
    return {
        "label": label,
        "concurrency": concurrency,
        "requests": n,
        "wall_s": wall,
        "throughput_rps": n / wall,
        "outcomes": dict(outcomes),
        "ok": len(ok),
        "correct": correct,
        "exec_accuracy": correct / n,
        "exec_accuracy_of_ok": (correct / len(ok)) if ok else None,
        "retrieval_recall": sum(bool(r.get("retrieval_hit")) for r in results) / n,
        "e2e_ms": dist([r["e2e_ms"] for r in results]),
        "stages_ms": stages,
        "completion_tokens": dist(comp),
        **extra,
    }


async def llama_props(base):
    if not base:
        return {}
    try:
        async with httpx.AsyncClient(timeout=5) as c:
            p = (await c.get(f"{base}/props")).json()
        gs = p.get("default_generation_settings", {})
        return {
            "llama": {
                "total_slots": p.get("total_slots"),
                "n_ctx": gs.get("n_ctx"),
                "model": p.get("model_path"),
                "build": p.get("build_info"),
            }
        }
    except (httpx.HTTPError, ValueError):
        return {}


async def run(a):
    recs = [json.loads(line) for line in open(DATA / f"{a.split}.jsonl")]
    questions, rest = sample(recs, a.requests, a.seed)
    extra = await llama_props(a.llama_url)
    out_dir = Path(a.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    if a.warmup:
        await run_level(a.url, rest[: a.warmup], 1, a.max_rows, a.timeout)
    for c in a.concurrency:
        results, wall = await run_level(a.url, questions, c, a.max_rows, a.timeout)
        s = summarize_level(a.label, c, results, wall, extra)
        (out_dir / f"loadtest_{a.label}_c{c}.json").write_text(
            json.dumps({"summary": s, "requests": sorted(results, key=lambda r: r["id"])}, indent=1) + "\n"
        )
        print(
            f"{a.label} c={c}: {s['requests']} req in {wall:.1f}s = {s['throughput_rps']:.2f} req/s | "
            f"e2e p50/p95/p99 {s['e2e_ms']['p50']:.0f}/{s['e2e_ms']['p95']:.0f}/{s['e2e_ms']['p99']:.0f} ms | "
            f"exec acc {s['correct']}/{s['requests']} | outcomes {s['outcomes']}"
        )


def table_md(summaries):

    def f(v):
        return "-" if v is None else f"{v:,.0f}"

    lines = [
        "| config | conc | req | req/s | e2e p50 | p95 | p99 | generate p50 | p95 | execute p50 | p95 | "
        "exec acc | ok | outcomes |",
        "|" + "---|" * 14,
    ]
    for s in summaries:
        g, e = s["stages_ms"]["generate"], s["stages_ms"]["execute"]
        lines.append(
            f"| {s['label']} | {s['concurrency']} | {s['requests']} | {s['throughput_rps']:.2f} | "
            f"{f(s['e2e_ms']['p50'])} | {f(s['e2e_ms']['p95'])} | {f(s['e2e_ms']['p99'])} | "
            f"{f(g['p50'])} | {f(g['p95'])} | {f(e['p50'])} | {f(e['p95'])} | "
            f"{s['correct']}/{s['requests']} ({s['exec_accuracy']:.1%}) | {s['ok']} | "
            f"{', '.join(f'{k}={v}' for k, v in sorted(s['outcomes'].items()))} |"
        )
    return "\n".join(lines)


def stage_md(summaries):
    lines = [
        "| config | conc | " + " | ".join(f"{s} p50/p95/p99" for s in STAGES) + " |",
        "|" + "---|" * (2 + len(STAGES)),
    ]
    for s in summaries:
        cells = []
        for st in STAGES:
            d = s["stages_ms"][st]
            cells.append("-" if not d["n"] else f"{d['p50']:.1f} / {d['p95']:.1f} / {d['p99']:.1f}")
        lines.append(f"| {s['label']} | {s['concurrency']} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


def summarize(a):
    d = Path(a.dir)
    sums = [json.loads(p.read_text())["summary"] for p in sorted(d.glob("loadtest_*_c*.json"))]
    sums.sort(key=lambda s: (s["label"], s["concurrency"]))
    md = [
        "# Load test summary (milliseconds)",
        "",
        table_md(sums),
        "",
        "Guard stage latencies (ms)",
        "",
        stage_md(sums),
        "",
    ]
    (d / "loadtest_summary.md").write_text("\n".join(md))
    print("\n".join(md))


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--url", default="http://127.0.0.1:8098")
    r.add_argument(
        "--llama-url", default="http://127.0.0.1:8097", help="read /props for slots and context; '' to skip"
    )
    r.add_argument("--split", default="test", help="question file under data/, e.g. test or v2/test")
    r.add_argument("--label", required=True, help="configuration name, e.g. np1 or np4")
    r.add_argument("--concurrency", type=int, nargs="+", default=[1, 4, 8])
    r.add_argument("--requests", type=int, default=40)
    r.add_argument("--warmup", type=int, default=3)
    r.add_argument("--seed", type=int, default=0)
    r.add_argument("--max-rows", type=int, default=10000)
    r.add_argument("--timeout", type=float, default=300.0)
    r.add_argument("--out-dir", default="results/sql-guard/base_model")
    s = sub.add_parser("summarize")
    s.add_argument("dir")
    a = ap.parse_args()
    if a.cmd == "run":
        asyncio.run(run(a))
    else:
        summarize(a)


if __name__ == "__main__":
    main()
