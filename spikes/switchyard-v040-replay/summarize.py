#!/usr/bin/env python3
"""Summarize raw replay results into the per-arm table.

RESEARCH ONLY. Reads results/raw_*.jsonl, re-grades every
served answer with the frozen verifier (so a table can never drift from the
committed verifier), and writes results/summary.json and results/summary.md.

Definitions
  N                     answered (case, repeat) pairs per arm
  correct               verifier.grade(...).correct on the served answer
  time to first useful  wall time of the answer step (routing + every attempt +
  answer (TTFUA)        in-loop check) for answers graded correct; tool time is
                        frozen, so it is excluded identically for every arm
  cost per correct      every model call the arm made (drafts, corrections) at
                        list price, divided by correct answers
"""

from __future__ import annotations

import argparse
import json
import math
import random
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import verifier  # noqa: E402

ARMS = ("baseline", "rule", "stage")
ARM_LABEL = {"baseline": "Baseline (gemini-4-hydrogen always)", "rule": "Simple escalation rule", "stage": "Switchyard Stage v0.4.0 (no judge)"}


def pct(values, p):
    if not values:
        return None
    ordered = sorted(values)
    k = (len(ordered) - 1) * p / 100.0
    lo, hi = math.floor(k), math.ceil(k)
    if lo == hi:
        return ordered[int(k)]
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo)


def wilson(k, n, z=1.96):
    if n == 0:
        return (None, None)
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


def mcnemar_exact(b, c):
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    tail = sum(math.comb(n, i) for i in range(0, k + 1)) / 2 ** n
    return min(1.0, 2 * tail)


def read_lines(path):
    """Raw files may be committed gzipped (results/*.jsonl.gz)."""
    path = Path(path)
    if path.suffix == ".gz":
        import gzip
        return gzip.decompress(path.read_bytes()).decode().splitlines()
    return path.read_text().splitlines()


def load(paths, cases):
    """One row per (arm, case, repeat). With several raw files (a resumed run), a
    clean row wins over an errored one and a later file wins over an earlier one."""
    latest = {}
    for path in paths:
        for line in read_lines(path):
            row = json.loads(line)
            if row.get("type") in ("header", "footer") or row.get("skipped"):
                continue
            if row["case_id"] not in cases:
                continue
            key = (row["arm"], row["case_id"], row.get("repeat", 0))
            if key in latest and row.get("error") and not latest[key].get("error"):
                continue
            latest[key] = row
    rows = []
    for row in latest.values():
        case = cases[row["case_id"]]
        if row.get("served_text") is not None and not row.get("error"):
            row["grade"] = verifier.grade(row["served_text"], case)
            row["correct"] = row["grade"]["correct"]
        else:
            row["grade"], row["correct"] = None, False
        rows.append(row)
    return rows


def arm_stats(rows, cases):
    out = {}
    for arm in ARMS:
        rs = [r for r in rows if r["arm"] == arm]
        if not rs:
            continue
        graded = [r for r in rs if r["grade"]]
        n = len(rs)
        correct = sum(1 for r in rs if r["correct"])
        cost = sum(r.get("cost_usd") or 0.0 for r in rs)
        t_all = [r["time_to_answer_s"] for r in rs if r.get("time_to_answer_s") is not None]
        t_ok = [r["time_to_answer_s"] for r in rs if r["correct"]]
        abst = [r for r in rs if (cases[r["case_id"]]["gold"].get("expect_abstain") or cases[r["case_id"]]["gold"].get("must_note_unavailable"))]
        calls = [len(r.get("attempts") or []) for r in rs]
        first_capable = sum(1 for r in rs if (r.get("attempts") or [{}])[0].get("tier") == "capable")
        served_capable = sum(1 for r in rs if r.get("served_model") and "hydrogen" in r["served_model"])
        rejected_first = sum(1 for r in rs if (r.get("attempts") or [{}])[0].get("check_passed") is False)
        stage_sources = Counter()
        for r in rs:
            for a in r.get("attempts") or []:
                src = ((a.get("routing") or {}).get("evidence") or {}).get("source") if isinstance((a.get("routing") or {}).get("evidence"), dict) else None
                if src:
                    stage_sources[src] += 1
        decision_us = [a["routing"]["decision_us"] for r in rs for a in r.get("attempts") or [] if (a.get("routing") or {}).get("decision_us") is not None]
        router_overhead_ms = []
        for r in rs:
            for a in r.get("attempts") or []:
                rec = a.get("receipt") or {}
                prov = ((rec.get("provider_extensions") or {}).get("bench_provider_latency_s"))
                if prov is not None and a.get("latency_s") is not None:
                    router_overhead_ms.append((a["latency_s"] - prov) * 1000)
        lo, hi = wilson(correct, n)
        out[arm] = {
            "label": ARM_LABEL[arm],
            "N": n,
            "errors": sum(1 for r in rs if r.get("error")),
            "infra_retries": sum(r.get("infra_retries") or 0 for r in rs),
            "infra_cost_usd": sum(r.get("infra_cost_usd") or 0.0 for r in rs),
            "correct": correct,
            "accuracy": correct / n if n else None,
            "accuracy_ci95": [lo, hi],
            "numbers_ok": sum(1 for r in graded if r["grade"]["numbers_ok"]) / n,
            "sources_ok": sum(1 for r in graded if r["grade"]["sources_ok"]) / n,
            "timestamps_ok": sum(1 for r in graded if r["grade"]["timestamps_ok"]) / n,
            "abstention_ok": f"{sum(1 for r in abst if r['grade'] and r['grade']['abstention_ok'])}/{len(abst)}",
            "ttfua_p50_s": pct(t_ok, 50),
            "ttfua_p95_s": pct(t_ok, 95),
            "time_all_p50_s": pct(t_all, 50),
            "time_all_p95_s": pct(t_all, 95),
            "total_cost_usd": cost,
            "cost_per_answer_usd": cost / n if n else None,
            "cost_per_correct_usd": cost / correct if correct else None,
            "model_calls": sum(calls),
            "calls_per_answer": sum(calls) / n if n else None,
            "first_attempt_capable": first_capable / n if n else None,
            "served_by_capable": served_capable / n if n else None,
            "first_draft_rejected": rejected_first / n if n else None,
            "stage_decision_sources": dict(stage_sources),
            "stage_decision_us_p50": pct(decision_us, 50),
            "stage_decision_us_p95": pct(decision_us, 95),
            "machina_ai_overhead_ms_p50": pct(router_overhead_ms, 50),
        }
    return out


def paired(rows, a, b, seed=7):
    by = defaultdict(dict)
    for r in rows:
        by[(r["case_id"], r.get("repeat", 0))][r["arm"]] = r
    pairs = [(v[a], v[b]) for v in by.values() if a in v and b in v]
    both = sum(1 for x, y in pairs if x["correct"] and y["correct"])
    only_a = sum(1 for x, y in pairs if x["correct"] and not y["correct"])
    only_b = sum(1 for x, y in pairs if y["correct"] and not x["correct"])
    neither = len(pairs) - both - only_a - only_b
    # Cluster bootstrap over CASES (repeats of one case are not independent).
    clusters = defaultdict(list)
    for x, y in pairs:
        clusters[x["case_id"]].append((x, y))
    keys = sorted(clusters)
    rng = random.Random(seed)
    diffs, cpc = [], []
    for _ in range(4000):
        sample = [p for _ in keys for p in clusters[keys[rng.randrange(len(keys))]]]
        acc_a = sum(x["correct"] for x, _ in sample) / len(sample)
        acc_b = sum(y["correct"] for _, y in sample) / len(sample)
        diffs.append(acc_a - acc_b)
        ca, cb = sum(x["cost_usd"] for x, _ in sample), sum(y["cost_usd"] for _, y in sample)
        ka, kb = sum(x["correct"] for x, _ in sample), sum(y["correct"] for _, y in sample)
        if ka and kb:
            cpc.append(ca / ka - cb / kb)
    return {
        "pairs": len(pairs), "cases": len(keys), "both_correct": both, f"only_{a}": only_a, f"only_{b}": only_b, "neither": neither,
        "mcnemar_exact_p": mcnemar_exact(only_a, only_b),
        "accuracy_diff_ci95": [pct(diffs, 2.5), pct(diffs, 97.5)],
        "cost_per_correct_diff_ci95_usd": [pct(cpc, 2.5), pct(cpc, 97.5)],
    }


def by_family(rows):
    table = defaultdict(lambda: defaultdict(lambda: [0, 0]))
    for r in rows:
        cell = table[r["family"]][r["arm"]]
        cell[0] += int(r["correct"])
        cell[1] += 1
    return {fam: {arm: f"{v[0]}/{v[1]}" for arm, v in arms.items()} for fam, arms in table.items()}


def fmt(v, kind):
    if v is None:
        return "—"
    if kind == "pct":
        return f"{v * 100:.1f}%"
    if kind == "s":
        return f"{v:.2f} s"
    if kind == "usd":
        return f"US$ {v:.4f}"
    return str(v)


def markdown(summary):
    s = summary["arms"]
    lines = ["| Arm | N | Correct (95% CI) | Numbers | Sources | Timestamps | Correct abstentions | p50 TTFUA | p95 TTFUA | Total cost | Cost per correct | Calls/answer | Served by capable |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for arm in ARMS:
        if arm not in s:
            continue
        a = s[arm]
        ci = a["accuracy_ci95"]
        lines.append(
            f"| {a['label']} | {a['N']} | {fmt(a['accuracy'], 'pct')} ({ci[0] * 100:.0f}–{ci[1] * 100:.0f}%) | {fmt(a['numbers_ok'], 'pct')} | "
            f"{fmt(a['sources_ok'], 'pct')} | {fmt(a['timestamps_ok'], 'pct')} | {a['abstention_ok']} | {fmt(a['ttfua_p50_s'], 's')} | "
            f"{fmt(a['ttfua_p95_s'], 's')} | {fmt(a['total_cost_usd'], 'usd')} | {fmt(a['cost_per_correct_usd'], 'usd')} | "
            f"{a['calls_per_answer']:.2f} | {fmt(a['served_by_capable'], 'pct')} |")
    lines += ["", "Paired (same case, same repeat; CIs are a cluster bootstrap over cases):", ""]
    for key, p in summary["paired"].items():
        a, b = key.split("_vs_")
        lines.append(f"- {a} vs {b}: {p['pairs']} pairs over {p['cases']} cases; both correct {p['both_correct']}, only {a} {p[f'only_{a}']}, only {b} {p[f'only_{b}']}, "
                     f"neither {p['neither']}; exact McNemar p={p['mcnemar_exact_p']:.3f}; Δaccuracy 95% CI "
                     f"[{p['accuracy_diff_ci95'][0] * 100:+.1f}, {p['accuracy_diff_ci95'][1] * 100:+.1f}] pp; "
                     f"Δcost/correct 95% CI [{p['cost_per_correct_diff_ci95_usd'][0]:+.4f}, {p['cost_per_correct_diff_ci95_usd'][1]:+.4f}] US$")
    lines += ["", "Correct by family:", "", "| Family | " + " | ".join(ARMS) + " |", "|---|" + "---|" * len(ARMS)]
    for fam, cells in sorted(summary["by_family"].items()):
        lines.append(f"| {fam} | " + " | ".join(cells.get(arm, "—") for arm in ARMS) + " |")
    st = s.get("stage")
    if st:
        lines += ["", f"Stage decisions by source: {st['stage_decision_sources']}; decision p50 {st['stage_decision_us_p50']:.0f} µs, p95 {st['stage_decision_us_p95']:.0f} µs (decode + run_stream, in-process)."]
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("raw", nargs="+")
    parser.add_argument("--cases", default=str(HERE / "cases.jsonl"))
    parser.add_argument("--out", default=str(HERE / "results" / "summary"))
    args = parser.parse_args()
    cases = {json.loads(l)["id"]: json.loads(l) for l in Path(args.cases).read_text().splitlines() if l.strip()}
    rows = load(args.raw, cases)
    headers = [json.loads(read_lines(p)[0]) for p in args.raw]
    import hashlib
    current = hashlib.sha256((HERE / "verifier.py").read_bytes()).hexdigest()
    for h in headers:
        if h.get("verifier_sha256") != current:
            print(f"WARNING: run {h.get('run_id')} used a different verifier.py than the one grading it now", file=sys.stderr)
    footers = [json.loads(read_lines(p)[-1]) for p in args.raw]
    summary = {
        "verifier_version": verifier.VERIFIER_VERSION,
        "runs": [{k: h.get(k) for k in ("run_id", "cases_sha256", "repeats", "switchyard_version", "verifier_sha256", "efficient_model", "capable_model")} for h in headers],
        "spent_usd": sum(f.get("spent_usd") or 0 for f in footers),
        "arms": arm_stats(rows, cases),
        "paired": {f"{a}_vs_{b}": paired(rows, a, b) for a, b in (("stage", "rule"), ("stage", "baseline"), ("rule", "baseline"))},
        "by_family": by_family(rows),
    }
    Path(args.out + ".json").write_text(json.dumps(summary, indent=1, ensure_ascii=False) + "\n")
    md = markdown(summary)
    Path(args.out + ".md").write_text(md)
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
