"""Table-retrieval quality on the benchmark: how often does the top-k contain every table the gold query uses?

  python -m sql_guard.retrieval_eval [--split test|train] [--k 3 5 7] [--out results/sql-guard/retrieval_eval.json]

recall@k  = share of records whose `tables_used` are all inside the retrieved set.
Prompt tokens are message-content tokens of the arm A zero-shot prompt (sqlgen.prompt.zero_shot) built from the
retrieved tables, counted with the Qwen3.5-4B tokenizer (SLM_TOKENIZER). The benchmark's own prompt (needed tables plus
2-3 distractors) is reported next to it for comparison.
"""

import argparse
import json
import statistics
from pathlib import Path

from sqlgen.common import DATA, load_ddl, render_ddl
from sqlgen.prompt import message_tokens, zero_shot
from sqlgen.retrieval import Retriever


def build_prompt(ddl, schema, tables, question):
    return zero_shot({"ddl": render_ddl(ddl, schema, tables), "question": question})


def pct(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))]


def evaluate(records, ddl, ks, with_tokens=True, pinned=None):
    ret = Retriever(ddl, pinned)
    out = {}
    for k in ks:
        rows = []
        for r in records:
            sel = ret.select(r["schema"], r["question"], k)
            ok = set(r["tables_used"]) <= set(sel)
            toks = message_tokens(build_prompt(ddl, r["schema"], sel, r["question"])) if with_tokens else None
            rows.append((r["schema"], r["difficulty"], ok, toks, len(r["tables_used"])))
        rec = {"k": k, "n": len(rows), "recall": sum(x[2] for x in rows) / len(rows)}
        for key, idx in (("by_schema", 0), ("by_difficulty", 1)):
            rec[key] = {
                g: round(sum(x[2] for x in rows if x[idx] == g) / sum(1 for x in rows if x[idx] == g), 4)
                for g in sorted({x[idx] for x in rows})
            }
        rec["by_tables_needed"] = {
            str(g): round(sum(x[2] for x in rows if x[4] == g) / sum(1 for x in rows if x[4] == g), 4)
            for g in sorted({x[4] for x in rows})
        }
        if with_tokens:
            tk = [x[3] for x in rows]
            rec["prompt_tokens"] = {
                "mean": round(statistics.mean(tk), 1),
                "p50": pct(tk, 50),
                "p95": pct(tk, 95),
                "max": max(tk),
            }
        out[k] = rec
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", default="test", choices=["test", "train"])
    ap.add_argument("--k", type=int, nargs="+", default=[3, 5, 7])
    ap.add_argument(
        "--pin",
        nargs="*",
        default=[],
        metavar="SCHEMA:TABLE",
        help="tables always included, e.g. tpcds:date_dim",
    )
    ap.add_argument("--out")
    a = ap.parse_args()
    recs = [json.loads(line) for line in open(DATA / f"{a.split}.jsonl")]
    ddl = load_ddl()
    pinned = {}
    for p in a.pin:
        sc, t = p.split(":")
        pinned.setdefault(sc, []).append(t)
    res = evaluate(recs, ddl, a.k, pinned=pinned)
    bench = [r["prompt_tokens_est"] for r in recs]
    summary = {
        "split": a.split,
        "records": len(recs),
        "pinned": pinned,
        "benchmark_prompt_tokens": {
            "mean": round(statistics.mean(bench), 1),
            "p50": pct(bench, 50),
            "p95": pct(bench, 95),
            "max": max(bench),
        },
        "tables_needed": {
            str(n): sum(1 for r in recs if len(r["tables_used"]) == n)
            for n in sorted({len(r["tables_used"]) for r in recs})
        },
        "results": [res[k] for k in a.k],
    }
    print(
        f"split={a.split} pinned={pinned or None} records={len(recs)}  benchmark prompt tokens mean {summary['benchmark_prompt_tokens']['mean']}"
        f" p95 {summary['benchmark_prompt_tokens']['p95']} max {summary['benchmark_prompt_tokens']['max']}"
    )
    print(
        f"{'k':>2} {'recall':>7} {'tpch':>6} {'tpcds':>6} {'easy':>6} {'medium':>6} {'hard':>6}   prompt tokens mean/p95/max"
    )
    for k in a.k:
        r = res[k]
        pt = r["prompt_tokens"]
        print(
            f"{k:>2} {r['recall']:>7.3f} {r['by_schema'].get('tpch', 0):>6.3f} {r['by_schema'].get('tpcds', 0):>6.3f} "
            f"{r['by_difficulty'].get('easy', 0):>6.3f} {r['by_difficulty'].get('medium', 0):>6.3f} "
            f"{r['by_difficulty'].get('hard', 0):>6.3f}   {pt['mean']}/{pt['p95']}/{pt['max']}"
        )
    if a.out:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(json.dumps(summary, indent=1) + "\n")


if __name__ == "__main__":
    main()
