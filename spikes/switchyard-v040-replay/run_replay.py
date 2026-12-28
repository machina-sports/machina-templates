#!/usr/bin/env python3
"""Run the three arms over the frozen replay set.

RESEARCH ONLY. Real answer-model calls (Gemini API via
GEMINI_API_KEY, routed through the real machina-ai Router); everything else is
frozen. A hard spend cap stops the run before a call that could cross it.

Usage (from the repo root, in a disposable venv with nemo-switchyard==0.4.0):
  python spikes/switchyard-v040-replay/run_replay.py --estimate
  python spikes/switchyard-v040-replay/run_replay.py --repeats 2 --cap 12
  # after an interruption: run only the (repeat, case, arm) jobs without a clean row
  python spikes/switchyard-v040-replay/run_replay.py --repeats 2 --cap 12 --resume results/raw_<id>.jsonl
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime as dt
import hashlib
import json
import os
import random
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import harness  # noqa: E402
import verifier  # noqa: E402

ARMS = ("baseline", "rule", "stage")


def load_cases(path: Path, only=None):
    cases = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    if only:
        cases = [c for c in cases if c["id"] in only or c["family"] in only]
    return cases


def completed_jobs(paths) -> set:
    """(repeat, case_id, arm) with a clean row: answered (right or wrong), not skipped,
    no router/transport error left after the bench retries."""
    done = set()
    for path in paths or []:
        raw = Path(path).read_bytes()
        if str(path).endswith(".gz"):
            import gzip
            raw = gzip.decompress(raw)
        for line in raw.decode().splitlines():
            row = json.loads(line)
            if row.get("type") in ("header", "footer") or row.get("skipped") or row.get("error"):
                continue
            done.add((row.get("repeat", 0), row["case_id"], row["arm"]))
    return done


def estimate(cases, repeats: int) -> dict:
    """Upper-bound spend from prompt size, assuming every case needs a correction
    on the capable model and ~2k output (incl. thinking) per call."""
    total = 0.0
    rows = {}
    for arm in ARMS:
        cost = 0.0
        for case in cases:
            body = harness.gemini_body(harness.system_prompt(case), harness.conversation(case))
            tokens_in = len(json.dumps(body, ensure_ascii=False)) / 3.0
            first = harness.CAPABLE if arm == "baseline" else harness.EFFICIENT
            for model in (first, harness.CAPABLE):
                price = harness.PRICES_PER_M[model]
                cost += (tokens_in * 1.15 * price["input"] + 2000 * price["output"]) / 1e6
        rows[arm] = round(cost * repeats, 4)
        total += cost * repeats
    return {"per_arm_upper_bound_usd": rows, "total_upper_bound_usd": round(total, 4)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", default=str(HERE / "cases.jsonl"))
    parser.add_argument("--only", nargs="*")
    parser.add_argument("--arms", default=",".join(ARMS))
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--cap", type=float, default=12.0, help="hard USD stop for this run")
    parser.add_argument("--seed", type=int, default=20261203)
    parser.add_argument("--out", default=None)
    parser.add_argument("--estimate", action="store_true")
    parser.add_argument("--resume", nargs="*", default=[], help="raw files whose clean rows are kept; only the other jobs run")
    args = parser.parse_args()

    cases_path = Path(args.cases)
    cases = load_cases(cases_path, args.only)
    arms = [a for a in args.arms.split(",") if a]
    if args.estimate:
        print(json.dumps({"cases": len(cases), "repeats": args.repeats, **estimate(cases, args.repeats)}, indent=2))
        return 0
    if not os.getenv("GEMINI_API_KEY"):
        raise SystemExit("GEMINI_API_KEY not set: no live arm can run")

    run_id = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = Path(args.out) if args.out else HERE / "results" / f"raw_{run_id}.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    import switchyard

    header = {
        "type": "header",
        "run_id": run_id,
        "started_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "cases_file": cases_path.name,
        "cases_sha256": hashlib.sha256(cases_path.read_bytes()).hexdigest(),
        "n_cases": len(cases),
        "repeats": args.repeats,
        "arms": arms,
        "efficient_model": harness.EFFICIENT,
        "capable_model": harness.CAPABLE,
        "prices_per_m": harness.PRICES_PER_M,
        "thinking_budget": harness.THINKING_BUDGET,
        "max_output_tokens": harness.MAX_OUTPUT_TOKENS,
        "switchyard_version": getattr(switchyard, "__version__", None),
        "stage_config": {"picker": "efficient_first", "confidence_threshold": 0.5, "classifier": None,
                         "tool_semantics.observe": harness.DATA_TOOLS_OBSERVE},
        "verifier_version": verifier.VERIFIER_VERSION,
        "verifier_sha256": hashlib.sha256((HERE / "verifier.py").read_bytes()).hexdigest(),
        "harness_sha256": hashlib.sha256((HERE / "harness.py").read_bytes()).hexdigest(),
        "machina_ai_sha256": hashlib.sha256(harness.CONNECTOR.read_bytes()).hexdigest(),
        "concurrency": args.concurrency,
        "seed": args.seed,
        "cap_usd": args.cap,
        "call_timeout_s": harness.CALL_TIMEOUT_S,
        "infra_backoff_s": list(harness.INFRA_BACKOFF_S),
        "resumes": [Path(p).name for p in args.resume],
    }
    jobs = [(r, case, arm) for r in range(args.repeats) for case in cases for arm in arms]
    random.Random(args.seed).shuffle(jobs)  # interleave arms so provider-latency drift hits all arms alike
    already = completed_jobs(args.resume)
    jobs = [job for job in jobs if (job[0], job[1]["id"], job[2]) not in already]
    header["jobs_planned"] = args.repeats * len(cases) * len(arms)
    header["jobs_in_this_file"] = len(jobs)
    if already:
        print(f"resume: {len(already)} jobs already have a clean row; running {len(jobs)}", flush=True)
    ledger = harness.Ledger(args.cap)
    lock = threading.Lock()
    stopped = threading.Event()
    done = 0

    with out.open("w") as handle:
        handle.write(json.dumps(header) + "\n")

        def work(job):
            nonlocal done
            repeat, case, arm = job
            if stopped.is_set():
                return
            try:
                row = harness.run_arm(arm, case, ledger)
            except harness.SpendCapExceeded as error:
                stopped.set()
                row = {"arm": arm, "case_id": case["id"], "family": case["family"], "skipped": str(error)}
            except Exception as error:  # recorded, never silently dropped
                row = {"arm": arm, "case_id": case["id"], "family": case["family"], "error": f"{type(error).__name__}: {error}",
                       "correct": False, "cost_usd": 0.0}
            row["repeat"] = repeat
            row["finished_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
            with lock:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
                handle.flush()
                done += 1
                status = "SKIP" if row.get("skipped") else ("ok" if row.get("correct") else "x ")
                print(f"[{done:3d}/{len(jobs)}] {status} {arm:8s} r{repeat} {case['id']:32s} "
                      f"{row.get('served_model', '-'):22s} t={row.get('time_to_answer_s', 0):6.2f}s "
                      f"${row.get('cost_usd', 0):.5f} spent=${ledger.spent:.4f}"
                      + (f" infra_retries={row['infra_retries']}" if row.get("infra_retries") else "")
                      + (f" ERROR={row['error'][:60]}" if row.get("error") else ""), flush=True)

        with cf.ThreadPoolExecutor(max_workers=args.concurrency) as pool:
            list(pool.map(work, jobs))
        handle.write(json.dumps({"type": "footer", "finished_at": dt.datetime.now(dt.timezone.utc).isoformat(),
                                 "spent_usd": round(ledger.spent, 6), "model_calls": ledger.calls,
                                 "stopped_by_cap": stopped.is_set()}) + "\n")
    print(f"wrote {out} spent=${ledger.spent:.4f} calls={ledger.calls} stopped_by_cap={stopped.is_set()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
