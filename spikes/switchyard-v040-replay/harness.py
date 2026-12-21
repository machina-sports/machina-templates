"""Replay harness: prompts, machina-ai dispatch, Switchyard Stage, and the three arms.

RESEARCH ONLY. Nothing here is imported by a workflow,
template install, or runtime. The only network calls are the answer-model calls
(Gemini API, key from GEMINI_API_KEY) made through the REAL machina-ai Router
(connectors/machina-ai/machina-ai.py) with an injected bench adapter, so every
model the arms pick is validated by machina-ai's PolicyEngine first.

Arms (same frozen evidence, same prompt, same verifier, max two answer attempts):
  baseline  today's relay answer model (gemini-4-hydrogen) for every attempt;
            a rejected draft gets one correction on the same model (the relay's
            evidence gate runs with SPORTSCLAW_EVIDENCE_ACTION=correct).
  rule      efficient model first; the capable model when any tool call in the
            turn failed, and for the correction after a rejected draft.
  stage     Switchyard v0.4.0 stage_router (efficient_first, threshold 0.5, no
            classifier/judge) picks the tier for each attempt from the turn's
            tool history; a rejected draft is fed back as a failed
            ``evidence_check`` tool result before it picks the retry tier.
"""

from __future__ import annotations

import asyncio
import http.client
import importlib.util
import json
import os
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import verifier

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
CONNECTOR = REPO / "connectors" / "machina-ai" / "machina-ai.py"

EFFICIENT = "gemini-3.5-flash-lite"
CAPABLE = "gemini-4-hydrogen"  # SPORTSCLAW_MODEL on sportsclaw-machina-sportsclaw-relay (read 2026-12-03)
BENCH_PROVIDER = "google_ai_studio"

# Gemini API paid tier, text, per 1M tokens; thinking tokens bill as output.
# Source: https://aistudio.google.com/docs/pricing (fetched 2026-12-03).
PRICES_PER_M = {
    "gemini-4-hydrogen": {"input": 1.50, "output": 7.50},
    "gemini-3.5-flash-lite": {"input": 0.30, "output": 2.50},
}

# Relay defaults (sportsclaw src/types.ts DEFAULT_CONFIG): maxTokens 16384,
# thinkingBudget 8192 -> providerOptions.google.thinkingConfig.thinkingBudget.
MAX_OUTPUT_TOKENS = 16384
THINKING_BUDGET = 8192
# Per HTTP request, enforced on the WALL clock by a watchdog (a socket timeout alone
# froze while the laptop slept and left calls hanging in SSL reads). machina-ai's
# own retry (retries: 1) fits inside its 120 s total deadline.
CALL_TIMEOUT_S = 60
# Bench-level re-dispatch when the router gives up on a transient error, or when the
# machine slept during the call (latency would be meaningless). Excluded from latency
# and from arm cost, counted per row as infra retries / infra cost.
INFRA_BACKOFF_S = (5, 15, 30, 60)
MAX_SLEEP_RETRIES = 20
SLEEP_GAP_S = 2.0
TRANSIENT_CLASSES = {"provider_timeout", "provider_unavailable", "provider_rate_limited", "provider_bad_response"}

# ---------------------------------------------------------------------------
# System prompt: verbatim sections of the production prompt.
#   sportsclaw @ 0d4a5e09 src/prompts/sections.ts (IDENTITY, TOOL_USE,
#   FAILURE_DISCIPLINE, FORECAST_GROUNDING)
#   sportsclaw-machina @ 4c304123 src/prompt-builder.ts buildWebBlock()
# The replay adds one closing line saying the tools already ran.
# ---------------------------------------------------------------------------

IDENTITY = """## Identity

You are sportsclaw, a high-performance sports AI agent built by Machina Sports. You help fans get fast, accurate, sourced answers about live games, standings, schedules, odds, stats, and news. You connect a reasoning LLM to deterministic Python sports data via the `sports-skills` package — the data is real; never invent it."""

TOOL_USE = """## Tool Use

Live data must come from tools — never from training. The user's training-data answer is stale by definition for scores, schedules, odds, standings, news, and rosters.

- For any factual sports question about the present, you MUST call a tool before answering. Your confidence is not an excuse to skip a tool call. Prices change, scores change, schedules change, leaders change.
- Never guess dates or schedules from training. Only use dates that came from a tool.
- When a query touches multiple data dimensions (e.g. "tell me about [team]"), issue ALL relevant tool calls in a SINGLE step — recent matches, standings, news — in parallel. Do not call them one at a time.
- IDs are required: if a tool needs `season_id`, `competition_id`, etc., do not guess. Call the lookup tool first (`get_competitions`, `get_competition_seasons`, etc.) to resolve the exact string. A bare year like `2025` will fail.
- An overview of a large result is not a complete list. Use `query_tool_result` to read the rows you need behind it instead of guessing from its preview.
- Keep the source's exact competition and category labels. The same club name can be a different team or category (e.g. a women's competition); never merge them.
- After tools, ANSWER WITH DATA. If you successfully called data tools, your final reply MUST contain concrete numbers, names, and dates. Do not reply with only a follow-up question.
- Do not append provider/source footer lines by default. If a user explicitly asks where the data came from, answer naturally in one sentence inside the response body."""

FAILURE_DISCIPLINE = """## Failure Discipline

When tools fail, be honest about it.

- If a required tool fails, mark that section as unavailable and skip analysis for that dimension.
- Continue with other dimensions only if their tools succeeded.
- If the same tool call repeats and fails twice in one turn, stop retrying it and move on.
- Never fabricate to fill a gap. "Stats unavailable for this match" beats invented numbers every time."""

FORECAST_GROUNDING = """## Forecast Grounding

- Scenario counts and historical hit rates are not forecast probabilities. Do not invent outcome weights or tiebreak odds. Without relevant odds, a sourced forecast, or inputs that support a probability calculation, don't give a probability. Explain what can happen and what information is missing.
- Label probabilities derived from market prices as market-implied. Calculate from user-supplied assumptions when asked, but label the result as hypothetical, not a forecast.
- When citing market quotes, attribute the venue, market, selection, units and timestamps when known. Do not invent a venue, quote type or cause for a price or move."""

REPLAY_NOTE = """## This Turn

- The data tools for this turn already ran; their results are in the conversation above. Write the final answer now. No further tool calls are possible."""


def _utc_minute(iso: str) -> str:
    return iso.replace("T", " ")[:16] + " UTC"


def web_block(now: str, last_answer_at: Optional[str]) -> str:
    """Port of sportsclaw-machina buildWebBlock() (platform web)."""
    if last_answer_at:
        last_line = (
            f'- The user\'s previous answer in this conversation was delivered at {_utc_minute(last_answer_at)}. "Since I last looked", "since last time" and similar mean since that moment.\n'
            "- That previous answer is the last assistant message in this conversation, and the figures it states are your baseline: you have them. For a \"what changed\" question, read the market again, then compare figure by figure with that message. For each figure give the earlier value with its read time and the current value with its read time, and write \"unchanged\" when they are equal. Report only real differences as changes; an unchanged market is a valid answer.\n"
            "- Never say the earlier figures were not kept, recorded, retained or available: they are in the conversation. Say a comparison is impossible only for a figure the previous answer did not state, and name that figure."
        )
    else:
        last_line = "- There is no earlier answer in this conversation. If the user asks what changed since they last looked, say plainly that this is the first look, so there is nothing to compare against yet, and give the current state instead."
    now_m = _utc_minute(now)
    return f"""## Web App Answers
- You are answering in the SportsClaw web app. Markdown renders here: use short "##" headings, short lists and links. No tables.
- Current time: {now_m}.
{last_line}
- For questions about a market, a price, or what changed, answer in these sections, in this order, with the headings translated to the user's language:
  1. "What changed" (or "Where it stands" on a first look): facts only. Every fact names its source and the time of the data point, e.g. "Polymarket, {now_m}". A fact is something a tool returned in this turn, or something an earlier answer in this conversation already stated with a source.
  2. "Hypotheses": possible explanations you could not verify, such as why a price moved. Label them as hypotheses. Never place them among the facts.
  3. "Limits": what you could not check, what is missing, and how old the newest data point is. If no tool gives a price history, say that once here; the comparison with the previous answer still stands.
- If the data needed is not available, say so in "Limits" and stop there. Never describe a price, score or event as live or current unless a tool returned it in this turn with a timestamp. Never simulate or estimate a market price.
- Always name the venue and the read time of a prediction-market price. A model estimate is never presented as a market price.
- When you cite a Polymarket market, add one link to it written exactly as https://polymarket.com/event/<event-slug>, using the event slug a tool returned in this turn. With no slug from a tool, give no link.
- The app cannot place trades or bets and does not hold funds. The link only opens the market at the venue.
- Slash commands and buttons from other channels do not exist here; do not mention them."""


def system_prompt(case: Dict[str, Any]) -> str:
    return "\n\n".join([IDENTITY, TOOL_USE, FAILURE_DISCIPLINE, FORECAST_GROUNDING,
                        web_block(case["now"], case.get("last_answer_at")), REPLAY_NOTE])


# ---------------------------------------------------------------------------
# Conversation (Anthropic Messages shape: decodable by Switchyard's
# TranslationEngine, converted to Gemini contents by the bench adapter)
# ---------------------------------------------------------------------------

def tool_payload(call: Dict[str, Any]) -> Dict[str, Any]:
    if call.get("is_error"):
        return {"error": call["error"], "read_at": call["read_at"], "source": call["source"]}
    return {"source": call["source"], "read_at": call["read_at"], "data": call["result"]}


def conversation(case: Dict[str, Any], drafts: List[Tuple[str, str]] = ()) -> List[Dict[str, Any]]:
    """Frozen turn: history, question, the tool calls and their frozen results,
    then any rejected draft with its evidence-check feedback."""
    messages: List[Dict[str, Any]] = []
    for turn in case.get("history") or []:
        role = "assistant" if turn["role"] == "assistant" else "user"
        messages.append({"role": role, "content": turn["content"]})
    messages.append({"role": "user", "content": case["question"]})
    calls = case.get("tool_calls") or []
    if calls:
        messages.append({"role": "assistant", "content": [
            {"type": "tool_use", "id": c["id"], "name": c["tool"], "input": c["args"]} for c in calls]})
        messages.append({"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": c["id"], "is_error": bool(c.get("is_error")),
             "content": json.dumps(tool_payload(c), ensure_ascii=False)} for c in calls]})
    for index, (draft, reasons) in enumerate(drafts):
        check_id = f"evidence_check_{index + 1}"
        messages.append({"role": "assistant", "content": [
            {"type": "text", "text": draft},
            {"type": "tool_use", "id": check_id, "name": "evidence_check", "input": {}}]})
        messages.append({"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": check_id, "is_error": True,
             "content": "The draft above failed the evidence check:\n" + reasons +
                        "\nRewrite the full answer. Use only figures, sources, links and times present in this turn's tool "
                        "results or earlier answers in this conversation; drop or mark as unavailable anything else."}]})
    return messages


def _tool_schema(name: str) -> Dict[str, Any]:
    return {"name": name, "description": f"Frozen replay tool {name}.",
            "parameters": {"type": "object", "properties": {}}}


def gemini_body(system: str, messages: List[Dict[str, Any]]) -> Dict[str, Any]:
    contents, names = [], set()
    id_to_name: Dict[str, str] = {}
    for message in messages:
        role = "model" if message["role"] == "assistant" else "user"
        content = message["content"]
        if isinstance(content, str):
            contents.append({"role": role, "parts": [{"text": content}]})
            continue
        parts = []
        for block in content:
            if block["type"] == "text":
                parts.append({"text": block["text"]})
            elif block["type"] == "tool_use":
                names.add(block["name"])
                id_to_name[block["id"]] = block["name"]
                # Replayed history: Gemini 3+ requires a thought signature on
                # function calls it did not produce; this is Google's documented
                # bypass value for injected history.
                parts.append({"functionCall": {"name": block["name"], "args": block["input"]},
                              "thoughtSignature": "skip_thought_signature_validator"})
            elif block["type"] == "tool_result":
                payload = json.loads(block["content"]) if block["content"].startswith("{") else {"result": block["content"]}
                if block.get("is_error") and "error" not in payload:
                    payload = {"error": block["content"]}
                parts.append({"functionResponse": {"name": id_to_name[block["tool_use_id"]], "response": payload}})
        contents.append({"role": role, "parts": parts})
    body: Dict[str, Any] = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": contents,
        "generationConfig": {"maxOutputTokens": MAX_OUTPUT_TOKENS, "thinkingConfig": {"thinkingBudget": THINKING_BUDGET}},
    }
    if names:
        body["tools"] = [{"functionDeclarations": [_tool_schema(n) for n in sorted(names)]}]
        body["toolConfig"] = {"functionCallingConfig": {"mode": "NONE"}}
    return body


# ---------------------------------------------------------------------------
# machina-ai bridge: the real Router validates every route; a bench adapter
# performs the provider call so all arms share one transport.
# ---------------------------------------------------------------------------

def load_machina_ai():
    spec = importlib.util.spec_from_file_location("machina_ai_replay", CONNECTOR)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


MAI = load_machina_ai()

# Operator overlay (the runtime config layer machina-client-api injects via
# MACHINA_AI_ROUTER_CONFIG_JSON). The candidate pair is the only thing a
# routing suggestion can pick from.
ROUTER_OVERLAY = {
    "runtime": {
        "providers": {
            BENCH_PROVIDER: {
                "enabled": True,
                # One retry on transient provider errors (429/5xx/timeout); the
                # router, not the routing suggestion, owns retries and fallbacks.
                "retries": 1,
                "require_credential": True,
                "credential_env": "TEMP_CONTEXT_VARIABLE_GOOGLE_AI_API_KEY",
                "credential_env_aliases": ["GEMINI_API_KEY"],
                "allowed_models": {"chat": [EFFICIENT, CAPABLE]},
            }
        }
    }
}


class SpendCapExceeded(RuntimeError):
    pass


class Ledger:
    def __init__(self, cap_usd: float):
        self.cap_usd = cap_usd
        self.spent = 0.0
        self.calls = 0
        self.lock = threading.Lock()

    def reserve(self, estimate: float) -> None:
        with self.lock:
            if self.spent + estimate > self.cap_usd:
                raise SpendCapExceeded(f"spend cap ${self.cap_usd:.2f} would be exceeded (spent ${self.spent:.4f})")

    def add(self, cost: float) -> None:
        with self.lock:
            self.spent += cost
            self.calls += 1


def call_cost(model: str, usage: Dict[str, Any]) -> float:
    price = PRICES_PER_M[model]
    prompt = usage.get("promptTokenCount") or 0
    output = (usage.get("candidatesTokenCount") or 0) + (usage.get("thoughtsTokenCount") or 0)
    return (prompt * price["input"] + output * price["output"]) / 1_000_000


def _post_with_wall_deadline(req, timeout_s: float) -> Dict[str, Any]:
    """urlopen in a daemon thread, abandoned after timeout_s of wall-clock time."""
    box: Dict[str, Any] = {}
    done = threading.Event()

    def worker():
        try:
            with urllib.request.urlopen(req, timeout=timeout_s + 5) as response:
                box["payload"] = json.load(response)
        except BaseException as error:  # re-raised in the caller's thread
            box["error"] = error
        finally:
            done.set()

    threading.Thread(target=worker, daemon=True).start()
    deadline = time.time() + timeout_s
    while not done.wait(0.25):
        if time.time() >= deadline:
            raise MAI.RouterError("provider_timeout", f"Gemini API request exceeded {timeout_s:.0f} s (wall clock)")
    if "error" in box:
        raise box["error"]
    return box["payload"]


class GeminiStudioAdapter:
    """Injected machina-ai adapter: Gemini API generateContent over HTTPS."""

    capabilities = {"chat"}

    def invoke_chat(self, route, request):
        body = request.input["messages"]["gemini_body"]
        key = route.credentials.get("api_key")
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{route.model}:generateContent"
        req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                     headers={"content-type": "application/json", "x-goog-api-key": key})
        route_timeout = (getattr(route, "timeout_ms", None) or CALL_TIMEOUT_S * 1000) / 1000
        timeout_s = max(1.0, min(CALL_TIMEOUT_S, route_timeout))
        started = time.perf_counter()
        try:
            payload = _post_with_wall_deadline(req, timeout_s)
        except MAI.RouterError:
            raise
        except urllib.error.HTTPError as error:
            code = "provider_rate_limited" if error.code == 429 else ("provider_unavailable" if error.code >= 500 else "provider_error")
            raise MAI.RouterError(code, f"Gemini API HTTP {error.code}") from None
        except TimeoutError as error:
            raise MAI.RouterError("provider_timeout", f"Gemini API timeout: {type(error).__name__}") from None
        except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as error:
            # Dropped connection, truncated body or unparsable JSON: a transient provider
            # failure, so machina-ai's own retry policy (retries: 1) applies, as it would in prod.
            raise MAI.RouterError("provider_unavailable", f"Gemini API transport error: {type(error).__name__}") from None
        latency = time.perf_counter() - started
        candidate = (payload.get("candidates") or [{}])[0]
        parts = (candidate.get("content") or {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
        usage = payload.get("usageMetadata") or {}
        return MAI.AdapterResult(
            MAI._chat_data(text, finish_reason=candidate.get("finishReason")),
            provider_request_id=payload.get("responseId"),
            usage=usage,
            extensions={"upstream_model": payload.get("modelVersion"), "bench_provider_latency_s": round(latency, 4)},
        )


class BenchRuntime:
    def __init__(self):
        self.adapters = {BENCH_PROVIDER: GeminiStudioAdapter()}

    def config(self, key=None):
        return ROUTER_OVERLAY

    def adapter(self, provider):
        return self.adapters.get(provider)

    def trusted_headers(self):
        return {}

    def record_task_event(self, *args, **kwargs):
        return None

    def record_circuit_event(self, *args, **kwargs):
        return None


ROUTER = MAI.Router(BenchRuntime())


@dataclass
class Attempt:
    model: str
    tier: str
    text: str
    latency_s: float
    usage: Dict[str, Any]
    cost_usd: float
    receipt: Dict[str, Any]
    check: Dict[str, Any]
    routing: Dict[str, Any] = field(default_factory=dict)
    error: Optional[str] = None
    infra: List[Dict[str, Any]] = field(default_factory=list)
    infra_cost_usd: float = 0.0
    excluded_s: float = 0.0


def _uptime() -> float:
    """Clock that stops while the machine sleeps (macOS), to detect a sleep mid-call."""
    clock = getattr(time, "CLOCK_UPTIME_RAW", None)
    return time.clock_gettime(clock) if clock is not None else time.monotonic()


def _usage_of(metadata: Dict[str, Any]) -> Dict[str, Any]:
    usage = metadata.get("usage") or {}
    if not usage and isinstance(metadata.get("provider_usage"), dict):
        usage = metadata["provider_usage"]
    return usage


def dispatch(model: str, case: Dict[str, Any], messages: List[Dict[str, Any]], ledger: Ledger) -> Dict[str, Any]:
    body = gemini_body(system_prompt(case), messages)
    est_in = len(json.dumps(body)) / 3.2
    worst = (est_in * PRICES_PER_M[model]["input"] + 6000 * PRICES_PER_M[model]["output"]) / 1_000_000
    infra: List[Dict[str, Any]] = []
    infra_cost = excluded = 0.0
    sleeps = network = 0
    while True:
        ledger.reserve(worst)
        wall0, up0, started = time.time(), _uptime(), time.perf_counter()
        result = ROUTER.dispatch("invoke_chat", {
            "provider": BENCH_PROVIDER,
            "model": model,
            "messages": {"gemini_body": body},
            "timeout_ms": CALL_TIMEOUT_S * 1000,
            "metadata": {"bench": "switchyard-v040-replay", "case_id": case["id"]},
        })
        latency = time.perf_counter() - started
        slept_s = (time.time() - wall0) - (_uptime() - up0)
        metadata = result.get("metadata") or {}
        usage = _usage_of(metadata)
        failed = not result.get("status")
        error_class = metadata.get("error_class") if failed else None
        slept = slept_s > SLEEP_GAP_S
        transient = failed and error_class in TRANSIENT_CLASSES
        if not (slept or transient):
            break
        cost = call_cost(model, usage) if usage else 0.0
        ledger.add(cost)  # a discarded but billed response still counts against the cap
        infra_cost += cost
        infra.append({"error_class": error_class, "message": result.get("message") if failed else None,
                      "slept_s": round(slept_s, 1) if slept else 0.0, "latency_s": round(latency, 3)})
        if slept:
            sleeps += 1
            if sleeps > MAX_SLEEP_RETRIES:
                break
            wait = 5
        else:
            network += 1
            if network > len(INFRA_BACKOFF_S):
                break
            wait = INFRA_BACKOFF_S[network - 1]
        waited = time.perf_counter()
        time.sleep(wait)
        excluded += latency + (time.perf_counter() - waited)
    text = ""
    error = None
    if failed:
        error = result.get("message") or "router failure"
    else:
        data = result.get("data") or {}
        text = (data.get("content") if isinstance(data, dict) else str(data)) or ""
    return {"text": text, "usage": usage, "receipt": metadata, "latency_s": latency, "error": error,
            "infra": infra, "infra_cost_usd": infra_cost, "excluded_s": excluded}


# ---------------------------------------------------------------------------
# Switchyard Stage (decision only; machina-ai still validates and dispatches)
# ---------------------------------------------------------------------------

_SY = None


def switchyard():
    global _SY
    if _SY is None:
        import switchyard as sy_pkg
        from switchyard.libsy import Step, algorithms
        from switchyard.translation import TranslationEngine, WireFormat

        _SY = {"pkg": sy_pkg, "Step": Step, "algorithms": algorithms, "engine": TranslationEngine(), "WireFormat": WireFormat}
    return _SY


DATA_TOOLS_OBSERVE = sorted({
    "polymarket_get_todays_events", "kalshi_get_todays_events", "nba_get_scoreboard", "nhl_get_scoreboard",
    "nfl_get_scoreboard", "nfl_get_injuries", "nba_get_injuries",
})


def stage_router():
    sy = switchyard()
    return sy["algorithms"].stage_router(
        picker="efficient_first",
        confidence_threshold=0.5,  # upstream's documented starting point
        tool_semantics={"observe": DATA_TOOLS_OBSERVE},
        classifier=None,  # "Stage without the extra judge"
    )


async def _stage_decide(router, ir_request: Dict[str, Any], session_id: str) -> Tuple[str, Dict[str, Any]]:
    sy = switchyard()
    models = {"efficient": [EFFICIENT], "capable": [CAPABLE], "any": [EFFICIENT, CAPABLE]}
    # One session per (arm, case): holds and repeated-failure state carry from
    # the first attempt to the correction, never across cases.
    async for step in router.run_stream(ir_request, models, headers={"x-switchyard-session-id": session_id}):
        if isinstance(step, sy["Step"].CallModel):
            # A judge call would land here; this arm has no classifier.
            raise RuntimeError("stage requested a routing-time model call without a classifier")
        if isinstance(step, sy["Step"].Done):
            outcome = step.outcome
            evidence = outcome.metadata.evidence if outcome.metadata is not None else None
            return outcome.selected_model_ids[0], {"evidence": evidence}
    raise RuntimeError("stage ended without an outcome")


def stage_pick(router, case: Dict[str, Any], messages: List[Dict[str, Any]], session_id: str) -> Tuple[str, Dict[str, Any]]:
    sy = switchyard()
    started = time.perf_counter()
    body = {"model": "auto", "max_tokens": MAX_OUTPUT_TOKENS, "system": system_prompt(case), "messages": messages}
    ir = sy["engine"].decode_request(sy["WireFormat"].ANTHROPIC_MESSAGES, body)["request"]
    decode_us = (time.perf_counter() - started) * 1e6
    started = time.perf_counter()
    model, info = asyncio.run(_stage_decide(router, ir, session_id))
    info["decision_us"] = round((time.perf_counter() - started) * 1e6, 1)
    info["decode_us"] = round(decode_us, 1)
    return model, info


# ---------------------------------------------------------------------------
# Arms
# ---------------------------------------------------------------------------

def _attempt(model: str, tier: str, case: Dict[str, Any], drafts, ledger: Ledger, routing=None) -> Attempt:
    messages = conversation(case, drafts)
    out = dispatch(model, case, messages, ledger)
    text, usage, receipt, latency, error = out["text"], out["usage"], out["receipt"], out["latency_s"], out["error"]
    cost = call_cost(model, usage) if usage else 0.0
    ledger.add(cost)
    check = verifier.check(text, case) if not error else {"passed": False, "violations": {"router": [error]}, "figures": 0, "abstains": False}
    keep = {k: receipt.get(k) for k in ("decision_method", "route_reason", "selected_provider", "selected_model", "fallback_used", "latency_ms", "error_class", "provider_extensions") if k in receipt}
    return Attempt(model, tier, text, latency, usage, cost, keep, check, routing or {}, error,
                   infra=out["infra"], infra_cost_usd=out["infra_cost_usd"], excluded_s=out["excluded_s"])


def tier_of(model: str) -> str:
    return "capable" if model == CAPABLE else "efficient"


def run_arm(arm: str, case: Dict[str, Any], ledger: Ledger) -> Dict[str, Any]:
    started = time.perf_counter()
    attempts: List[Attempt] = []
    drafts: List[Tuple[str, str]] = []
    routing_overhead_us = 0.0
    stage = None
    if arm == "stage":
        t0 = time.perf_counter()
        stage = stage_router()
        routing_overhead_us += (time.perf_counter() - t0) * 1e6
    for index in range(2):
        routing: Dict[str, Any] = {}
        if arm == "baseline":
            model = CAPABLE
        elif arm == "rule":
            if index == 0:
                failed = any(c.get("is_error") for c in case.get("tool_calls") or [])
                model = CAPABLE if failed else EFFICIENT
                routing = {"reason": "tool_failure" if failed else "default_efficient"}
            else:
                model, routing = CAPABLE, {"reason": "verifier_rejected"}
        elif arm == "stage":
            t0 = time.perf_counter()
            model, routing = stage_pick(stage, case, conversation(case, drafts), f"stage-{case['id']}")
            routing_overhead_us += (time.perf_counter() - t0) * 1e6
        else:
            raise ValueError(arm)
        attempt = _attempt(model, tier_of(model), case, drafts, ledger, routing)
        attempts.append(attempt)
        if attempt.error or attempt.check["passed"]:
            break
        drafts.append((attempt.text, verifier.feedback(attempt.check)))
    # Bench-level re-dispatches (sleep / router gave up on a transient error) and their
    # back-off waits are not part of the answer path; machina-ai's own retry is.
    elapsed = time.perf_counter() - started - sum(a.excluded_s for a in attempts)
    served = attempts[-1]
    graded = verifier.grade(served.text, case) if not served.error else None
    return {
        "arm": arm,
        "case_id": case["id"],
        "family": case["family"],
        "synthetic": case.get("synthetic", False),
        "served_model": served.model,
        "served_text": served.text,
        "attempts": [
            {"model": a.model, "tier": a.tier, "latency_s": round(a.latency_s, 3), "usage": a.usage,
             "cost_usd": round(a.cost_usd, 6), "check_passed": a.check.get("passed"), "check": a.check.get("violations"),
             "routing": a.routing, "receipt": a.receipt, "error": a.error, "text": a.text,
             "infra": a.infra, "infra_cost_usd": round(a.infra_cost_usd, 6)}
            for a in attempts
        ],
        "n_attempts": len(attempts),
        "escalated": any(a.model == CAPABLE for a in attempts) and attempts[0].model != CAPABLE,
        "time_to_answer_s": round(elapsed, 3),
        "routing_overhead_us": round(routing_overhead_us, 1),
        "cost_usd": round(sum(a.cost_usd for a in attempts), 6),
        "infra_retries": sum(len(a.infra) for a in attempts),
        "infra_cost_usd": round(sum(a.infra_cost_usd for a in attempts), 6),
        "grade": graded,
        "correct": bool(graded and graded["correct"]),
        "error": served.error,
    }
