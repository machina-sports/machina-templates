#!/usr/bin/env python3
"""Offline fit check: can Switchyard suggest the answer model while machina-ai
keeps owning destinations, credentials and fallbacks?

RESEARCH ONLY. No network, no spend: the real machina-ai
Router runs with a fake adapter that only records what it was asked to call.

Writes results/fit_check.json.
"""

from __future__ import annotations

import json
import os
import statistics
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import harness  # noqa: E402

MAI = harness.MAI


class RecordingAdapter:
    capabilities = {"chat"}

    def __init__(self):
        self.calls = []

    def invoke_chat(self, route, request):
        self.calls.append({"provider": route.provider, "model": route.model})
        return MAI.AdapterResult(MAI._chat_data("ok"), usage={"total_tokens": 1})


class Runtime:
    def __init__(self, overlay, adapter):
        self.overlay, self._adapter = overlay, adapter

    def config(self, key=None):
        return self.overlay

    def adapter(self, provider):
        return self._adapter

    def trusted_headers(self):
        return {}

    def record_task_event(self, *a, **k):
        return None

    def record_circuit_event(self, *a, **k):
        return None


def dispatch(overlay, provider, model, env_key=True):
    adapter = RecordingAdapter()
    saved = {k: os.environ.pop(k, None) for k in ("GEMINI_API_KEY", "TEMP_CONTEXT_VARIABLE_GOOGLE_AI_API_KEY")}
    if env_key:
        os.environ["TEMP_CONTEXT_VARIABLE_GOOGLE_AI_API_KEY"] = "fit-check-placeholder"
    try:
        result = MAI.Router(Runtime(overlay, adapter)).dispatch("invoke_chat", {
            "provider": provider, "model": model, "messages": [{"role": "user", "content": "ping"}]})
    finally:
        os.environ.pop("TEMP_CONTEXT_VARIABLE_GOOGLE_AI_API_KEY", None)
        for k, v in saved.items():
            if v is not None:
                os.environ[k] = v
    meta = result.get("metadata") or {}
    return {
        "provider": provider,
        "model": model,
        "status": result.get("status"),
        "error_class": meta.get("error_class"),
        "message": result.get("message"),
        "decision_method": meta.get("decision_method"),
        "fallback_attempts": meta.get("fallback_attempts"),
        "provider_called": adapter.calls,
    }


def main() -> int:
    overlay = harness.ROUTER_OVERLAY
    with_fallback = json.loads(json.dumps(overlay))
    with_fallback["runtime"]["fallbacks"] = {"chat": {harness.BENCH_PROVIDER: [{"provider": "vertex_ai", "model": "gemini-3.5-flash-lite"}]}}
    checks = {
        "repo_default_vertex_today_model": dispatch({}, "vertex_ai", harness.CAPABLE),
        "repo_default_ai_studio": dispatch({}, harness.BENCH_PROVIDER, harness.CAPABLE),
        "overlay_efficient_suggestion": dispatch(overlay, harness.BENCH_PROVIDER, harness.EFFICIENT),
        "overlay_capable_suggestion": dispatch(overlay, harness.BENCH_PROVIDER, harness.CAPABLE),
        "overlay_out_of_policy_suggestion": dispatch(overlay, harness.BENCH_PROVIDER, "gemini-4-neon"),
        "overlay_missing_credential": dispatch(overlay, harness.BENCH_PROVIDER, harness.EFFICIENT, env_key=False),
    }
    # Fallback ownership: a configured operator fallback is planned by machina-ai;
    # Stage returns a single target and has no say in it.
    router = MAI.Router(Runtime(with_fallback, RecordingAdapter()))
    request = router.normalizer.normalize("invoke_chat", {"provider": harness.BENCH_PROVIDER, "model": harness.EFFICIENT, "messages": []})
    os.environ["TEMP_CONTEXT_VARIABLE_GOOGLE_AI_API_KEY"] = "fit-check-placeholder"
    try:
        primary = router.policy.route(request)
        fallbacks = router.policy.fallback_candidates(primary, request)
        timings = []
        for _ in range(500):
            t0 = time.perf_counter()
            router.policy.route(router.normalizer.normalize("invoke_chat", {"provider": harness.BENCH_PROVIDER, "model": harness.CAPABLE, "messages": []}))
            timings.append((time.perf_counter() - t0) * 1e6)
    finally:
        os.environ.pop("TEMP_CONTEXT_VARIABLE_GOOGLE_AI_API_KEY", None)
    checks["operator_fallback_plan"] = {"primary": {"provider": primary.provider, "model": primary.model},
                                        "fallbacks": [spec for spec, _ in fallbacks]}
    timings.sort()
    checks["policy_gate_overhead_us"] = {"p50": round(statistics.median(timings), 1), "p95": round(timings[int(0.95 * len(timings))], 1), "n": len(timings)}
    out = HERE / "results" / "fit_check.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(checks, indent=1) + "\n")
    print(json.dumps(checks, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
