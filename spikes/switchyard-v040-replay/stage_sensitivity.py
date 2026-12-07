#!/usr/bin/env python3
"""Offline: which tier does Stage pick, per case, at several thresholds?

RESEARCH ONLY. No model call, no spend. For every case,
asks Stage v0.4.0 (efficient_first, no classifier) for the tier of attempt 1
and of the correction after one rejected draft, and compares the split with the
simple rule's. Writes results/stage_sensitivity.json.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import harness  # noqa: E402

THRESHOLDS = (0.5, 0.45, 0.0)
REJECTION = ("(draft)", "- figure '99' is not in this turn's tool results or the conversation")


def rule_tiers(case):
    failed = any(c.get("is_error") for c in case.get("tool_calls") or [])
    return ("capable" if failed else "efficient", "capable")


def main() -> int:
    cases = [json.loads(l) for l in (HERE / "cases.jsonl").read_text().splitlines() if l.strip()]
    sy = harness.switchyard()
    report = {"switchyard_version": sy["pkg"].__version__, "n_cases": len(cases), "thresholds": {}}
    for threshold in THRESHOLDS:
        rows, same_as_rule = {}, 0
        for case in cases:
            router = sy["algorithms"].stage_router(picker="efficient_first", confidence_threshold=threshold,
                                                   tool_semantics={"observe": harness.DATA_TOOLS_OBSERVE})
            session = f"sens-{threshold}-{case['id']}"
            m1, i1 = harness.stage_pick(router, case, harness.conversation(case), session)
            m2, i2 = harness.stage_pick(router, case, harness.conversation(case, [REJECTION]), session)
            tiers = (harness.tier_of(m1), harness.tier_of(m2))
            same_as_rule += int(tiers == rule_tiers(case))
            rows[case["id"]] = {"attempt1": tiers[0], "attempt1_source": i1["evidence"].get("source"),
                                "after_rejection": tiers[1], "after_rejection_source": i2["evidence"].get("source")}
        report["thresholds"][str(threshold)] = {
            "attempt1_capable": sorted(k for k, v in rows.items() if v["attempt1"] == "capable"),
            "after_rejection_capable": sum(1 for v in rows.values() if v["after_rejection"] == "capable"),
            "cases_routed_exactly_like_the_rule": same_as_rule,
            "per_case": rows,
        }
        print(threshold, "attempt-1 capable:", report["thresholds"][str(threshold)]["attempt1_capable"],
              "| capable after rejection:", report["thresholds"][str(threshold)]["after_rejection_capable"],
              "| identical to rule:", same_as_rule, "/", len(cases))
    out = HERE / "results" / "stage_sensitivity.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
