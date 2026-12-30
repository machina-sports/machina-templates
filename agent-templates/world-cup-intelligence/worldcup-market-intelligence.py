"""World Cup market-intelligence connector utilities.

This connector intentionally performs only read-only normalization/filtering. It
accepts payloads returned by the shared `sports-skills` connector and converts
Kalshi/Polymarket market records into a stable shape for API/MCP/x402 exposure.
"""

from __future__ import annotations

import copy
import difflib
import hashlib
import itertools
import json
import math
import re
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib import request as urllib_request


WORLD_CUP_TERMS = (
    "world cup",
    "fifa",
    "2026 world cup",
    "fifa world cup",
    # Kalshi World Cup series tickers (e.g. KXWCGAME-26JUN27CODUZB-UZB,
    # KXMENWORLDCUP-...). Game titles like "Congo DR vs Uzbekistan Winner?"
    # carry no World Cup wording — the ticker in the haystack is the signal.
    "kxwc",
    "worldcup",
    # Polymarket World Cup game event slugs (e.g. fifwc-mex-ecu-2026-06-30-mex).
    # Game-market titles ("Will Mexico win on 2026-06-30?") carry no World Cup
    # wording — the slug prefix is the signal.
    "fifwc",
)


# -- Competition registry (OG Edge, fatia 4) ----------------------------------
#
# "Catalogs and weights are per competition; generalise the venue connectors and
# the forecast model per sport; the rest of the layer does not change." Every
# competition-specific anchor the layer needs lives here: the api-football
# league/season, the URN code and competition URN minted on events, the venue
# relevance terms and search query, the Kalshi sport key, the forecast model,
# whether the competition has knockout ties (Reg-Time markets vs full result),
# and the belief-catalog prior overrides. Workflows resolve a `competition`
# slug through `resolve_competition` and stop hard-coding the World Cup; the
# World Cup stays the default so every existing call keeps its behaviour.
# Market terms for the non-World-Cup entries are seed values to be tuned
# against live venue payloads (per-fixture team queries do the heavy lifting).

DEFAULT_COMPETITION = "world-cup-2026"
_GENERIC_QUERY_TOKENS = {"fifa", "world", "cup", "2026"}
COMPETITIONS: dict[str, dict[str, Any]] = {
    "world-cup-2026": {
        "slug": "world-cup-2026", "name": "FIFA World Cup 2026", "sport": "soccer", "code": "wor",
        "urn": "urn:machina:sport:soccer:competition:fifa-world-cup-2026:wor",
        "api_football": {"league": "1", "season": "2026"}, "sportradar_season": "sr:season:101177",
        "model": "dixon-coles", "knockout": True,
        "market_terms": WORLD_CUP_TERMS, "generic_tokens": _GENERIC_QUERY_TOKENS,
        "search_query": "FIFA World Cup", "kalshi_sport": "worldcup",
        # knockout ties: Reg-Time markets resolve on 90 minutes while the tie is decided later,
        # so "how does this market resolve" is a live question more often than in a league
        "move_priors": {"news_or_injury": 0.31, "resolution_ambiguity": 0.12},
    },
    "brasileirao-2026": {
        "slug": "brasileirao-2026", "name": "Brasileirão Série A 2026", "sport": "soccer", "code": "bra",
        "urn": "urn:machina:sport:soccer:competition:brasileirao-serie-a-2026:bra",
        "api_football": {"league": "71", "season": "2026"}, "sportradar_season": None,
        "model": "dixon-coles", "knockout": False,
        "market_terms": ("brasileir", "serie a", "série a", "campeonato brasileiro", "kxbrasileirao", "brazil serie a"),
        "generic_tokens": {"brasileirão", "brasileirao", "série", "serie", "a", "2026", "campeonato", "brasileiro"},
        "search_query": "Brasileirão Série A", "kalshi_sport": "soccer",
        "move_priors": None,
    },
    "premier-league-2026": {
        "slug": "premier-league-2026", "name": "Premier League 2026/27", "sport": "soccer", "code": "eng",
        "urn": "urn:machina:sport:soccer:competition:premier-league-2026:eng",
        "api_football": {"league": "39", "season": "2026"}, "sportradar_season": None,
        "model": "dixon-coles", "knockout": False,
        "market_terms": ("premier league", "epl", "kxepl"),
        "generic_tokens": {"premier", "league", "epl", "2026"},
        "search_query": "Premier League", "kalshi_sport": "soccer",
        "move_priors": None,
    },
    "champions-league-2026": {
        "slug": "champions-league-2026", "name": "UEFA Champions League 2026/27", "sport": "soccer", "code": "uefa",
        "urn": "urn:machina:sport:soccer:competition:uefa-champions-league-2026:uefa",
        "api_football": {"league": "2", "season": "2026"}, "sportradar_season": None,
        "model": "dixon-coles", "knockout": True,
        "market_terms": ("champions league", "ucl", "kxucl", "uefa"),
        "generic_tokens": {"champions", "league", "uefa", "ucl", "2026"},
        "search_query": "Champions League", "kalshi_sport": "soccer",
        "move_priors": {"news_or_injury": 0.31, "resolution_ambiguity": 0.12},
    },
}


def competition_profile(key: Any) -> dict[str, Any]:
    """Registry entry for a slug, an api-football league id, a competition URN or a URN code.

    Unknown or empty keys resolve to the World Cup so every pre-registry call keeps its
    behaviour; the returned dict carries `resolved: False` in that case."""
    text = str(key or "").strip().lower()
    for profile in COMPETITIONS.values():
        if text and text in (profile["slug"], profile["urn"].lower(), profile["api_football"]["league"], profile["code"]):
            return dict(profile, resolved=True)
    fallback = dict(COMPETITIONS[DEFAULT_COMPETITION], resolved=not text)
    return fallback


def resolve_competition(request_data: dict[str, Any]) -> dict[str, Any]:
    """Resolve a competition slug/league/URN into the anchors the workflows need.

    Params: competition (slug | api-football league id | competition URN | URN code; default
    world-cup-2026), optional overrides league / season / sr_season_id / query, list (True ->
    every registry entry). Returns league, season, sr_season_id, competition_slug,
    competition_name, competition_urn, competition_code, sport, model, knockout, search_query,
    kalshi_sport, market_terms, move_priors -- explicit overrides win over the registry."""
    params = _params(request_data)
    if params.get("list"):
        rows = [{k: v for k, v in p.items() if k not in ("market_terms", "generic_tokens")}
                | {"market_terms": list(p["market_terms"]), "default": p["slug"] == DEFAULT_COMPETITION}
                for p in COMPETITIONS.values()]
        return {"status": True, "data": {"competitions": rows, "count": len(rows), "default": DEFAULT_COMPETITION}}
    profile = competition_profile(params.get("competition"))
    league = _text(params.get("league")) or profile["api_football"]["league"]
    season = _text(params.get("season")) or profile["api_football"]["season"]
    data = {
        "competition_slug": profile["slug"],
        "competition_name": profile["name"],
        "competition_urn": profile["urn"],
        "competition_code": profile["code"],
        "sport": profile["sport"],
        "model": profile["model"],
        "knockout": profile["knockout"],
        "league": league,
        "season": season,
        "sr_season_id": _text(params.get("sr_season_id")) or profile.get("sportradar_season") or "",
        "search_query": _text(params.get("query")) or profile["search_query"],
        "kalshi_sport": profile["kalshi_sport"],
        "market_terms": list(profile["market_terms"]),
        "move_priors": profile.get("move_priors"),
        "resolved": profile.get("resolved", True),
        "warnings": [] if profile.get("resolved", True) else
                    [f"unknown competition {params.get('competition')!r}; using {DEFAULT_COMPETITION}"],
    }
    return {"status": True, "data": data}


def _params(request_data: dict[str, Any]) -> dict[str, Any]:
    return dict(request_data.get("params") or {})


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _unwrap(payload: Any) -> Any:
    """Unwrap connector envelopes and pydantic-ish objects."""
    if hasattr(payload, "model_dump"):
        payload = payload.model_dump()
    elif hasattr(payload, "dict"):
        payload = payload.dict()
    if isinstance(payload, dict) and "data" in payload and set(payload.keys()) & {"status", "message"}:
        return payload.get("data") or {}
    return payload or {}


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    if isinstance(value, dict):
        # Common Sports Skills shape: {markets: [...]}.
        if isinstance(value.get("markets"), list):
            return value["markets"]
        if isinstance(value.get("events"), list):
            return value["events"]
    return []


def _text(value: Any) -> str:
    return str(value or "").strip()


def _lower(value: Any) -> str:
    return _text(value).lower()


def _first(record: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        value = record.get(key)
        if value not in (None, "", [], {}):
            return value
    return None


def _to_float(value: Any) -> float:
    """Coerce provider volume/liquidity values to float; non-numeric becomes 0.0."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _normalize_status(source: str, record: dict[str, Any]) -> str:
    raw = _lower(_first(record, "status", "state", "market_status"))
    if raw in {"active", "open", "live", "trading"}:
        return "open"
    if raw in {"closed", "settled", "resolved", "finalized"}:
        return "closed"
    if source == "polymarket":
        if record.get("closed") is True:
            return "closed"
        if record.get("active") is True:
            return "open"
    return raw or "unknown"


def _normalize_probability(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return None
    # Kalshi often returns cents; Polymarket usually returns 0..1.
    if numeric > 1:
        numeric = numeric / 100.0
    if numeric < 0 or numeric > 1:
        return None
    return round(numeric, 6)


def _normalize_outcome(source: str, outcome: Any) -> dict[str, Any] | None:
    if isinstance(outcome, str):
        return {"name": outcome, "price": None, "token_id": None, "source_outcome_id": outcome}
    if not isinstance(outcome, dict):
        return None
    name = _first(outcome, "name", "outcome", "title", "side", "label")
    price = _normalize_probability(_first(outcome, "price", "probability", "last_price", "yes_price"))
    token_id = _first(outcome, "clob_token_id", "token_id", "token", "ticker", "id")
    return {
        "name": _text(name) or "unknown",
        "price": price,
        "token_id": _text(token_id) or None,
        "source_outcome_id": _text(_first(outcome, "id", "ticker", "token_id", "clob_token_id")) or None,
    }


def _kalshi_outcomes(record: dict[str, Any]) -> list[dict[str, Any]]:
    outcomes = _as_list(record.get("outcomes"))
    normalized = [_normalize_outcome("kalshi", outcome) for outcome in outcomes]
    normalized = [outcome for outcome in normalized if outcome]
    if normalized:
        return normalized

    yes_price = _normalize_probability(
        _first(
            record,
            "yes_price",
            "yes_ask",
            "yes_bid",
            "last_price",
            "price",
            # Kalshi's current trade API returns dollar-string fields.
            "last_price_dollars",
            "yes_ask_dollars",
            "yes_bid_dollars",
        )
    )
    no_price = _normalize_probability(
        _first(record, "no_price", "no_ask", "no_bid", "no_ask_dollars", "no_bid_dollars")
    )
    if no_price is None and yes_price is not None:
        no_price = round(1 - yes_price, 6)
    # Kalshi binary markets name the YES strike via yes_sub_title (e.g.
    # "Uzbekistan" for "Congo DR vs Uzbekistan Winner?"). The thinner search
    # payload drops yes_sub_title but carries the same label in `subtitle`; the
    # tie leg has no team label, so fall back to the ticker suffix (...-TIE).
    yes_name = _text(record.get("yes_sub_title")) or _text(record.get("subtitle"))
    if not yes_name:
        ticker = _lower(_first(record, "ticker", "market_ticker", "market_id", "id"))
        yes_name = "Tie" if ticker.endswith("-tie") else "Yes"
    results = []
    if yes_price is not None:
        results.append({"name": yes_name, "price": yes_price, "token_id": None, "source_outcome_id": "yes"})
    if no_price is not None:
        results.append({"name": "No", "price": no_price, "token_id": None, "source_outcome_id": "no"})
    return results


def _polymarket_outcomes(record: dict[str, Any]) -> list[dict[str, Any]]:
    normalized = []
    outcomes = _as_list(record.get("outcomes"))
    raw_token_ids = record.get("clob_token_ids")
    token_ids: list[Any] = raw_token_ids if isinstance(raw_token_ids, list) else []
    for index, outcome in enumerate(outcomes):
        item = _normalize_outcome("polymarket", outcome)
        if item and not item.get("token_id") and index < len(token_ids):
            item["token_id"] = _text(token_ids[index])
        if item:
            normalized.append(item)
    return normalized


def _binary_price_quality(outcomes: list[dict[str, Any]]) -> str:
    """Flag binary markets whose two sides don't sum to ~1.0 as 'unreliable'.

    Thin/stale Kalshi outright series (e.g. KXMENWORLDCUP-26-*) return crossed or
    placeholder quotes that normalize to e.g. Yes 1.0 / No 0.98 (sum 1.98) — an
    impossible book. Real binaries sum within a small overround of 1.0.
    """
    priced = [o for o in outcomes if isinstance(o, dict) and o.get("price") is not None]
    if len(priced) == 2:
        total = _to_float(priced[0].get("price")) + _to_float(priced[1].get("price"))
        if abs(total - 1.0) > 0.12:
            return "unreliable"
    return "ok"


def _advance_round(record: dict[str, Any]) -> str | None:
    """Tag tournament 'reach round X' markets so cross-source pairing can bucket
    them by round. Polymarket carries these as per-nation binaries under events
    like world-cup-nation-to-reach-round-of-16 (sportsMarketType is null), so we
    detect from the slug/title rather than a market-type field.
    """
    text = _lower(_first(record, "slug", "ticker", "market_ticker")) + " " + _lower(
        _first(record, "title", "question")
    )
    # Advance markets are always phrased "... reach the <round>" / slugged
    # "...-to-reach-...". Gate on that so a knockout-game moneyline that merely
    # mentions a round ("Will Argentina win the final?") is NOT mis-tagged as an
    # advance market and stays a moneyline.
    if "reach" not in text:
        return None
    if "round of 16" in text or "round-of-16" in text:
        return "advance_r16"
    if "quarterfinal" in text or "quarter-final" in text or "quarter final" in text:
        return "advance_qf"
    if "semifinal" in text or "semi-final" in text or "semi final" in text:
        return "advance_sf"
    if "reach the final" in text or "reach-the-final" in text or "to-reach-final" in text or "nation-to-reach-final" in text:
        return "advance_final"
    return None


def _normalize_record(source: str, record: dict[str, Any], fetched_at: str) -> dict[str, Any] | None:
    if not isinstance(record, dict):
        return None
    source_market_id = _first(
        record,
        "market_id",
        "id",
        "ticker",
        "market_ticker",
        "condition_id",
        "slug",
    )
    title = _first(record, "title", "question", "name", "subtitle", "event_title")
    if not source_market_id and not title:
        return None

    source_event_id = _first(record, "event_id", "event_ticker", "game_id", "series_ticker")
    outcomes = _polymarket_outcomes(record) if source == "polymarket" else _kalshi_outcomes(record)
    status = _normalize_status(source, record)
    if source_market_id:
        cache_key = _text(source_market_id)
    else:
        # Title fallback: include the event id so same-title markets don't collide.
        cache_key = _text(title).lower().replace(" ", "-")[:80]
        if source_event_id:
            cache_key = f"{cache_key}:{_text(source_event_id)}"
    cache_id = f"{source}:{cache_key}"

    # Spread fallback: many Kalshi list payloads omit a `spread` field but carry
    # yes_bid/yes_ask (cents or dollar strings) — derive it.
    spread = _first(record, "spread", "bid_ask_spread")
    if spread is None:
        yes_ask = _normalize_probability(_first(record, "yes_ask", "yes_ask_dollars"))
        yes_bid = _normalize_probability(_first(record, "yes_bid", "yes_bid_dollars"))
        if yes_ask is not None and yes_bid is not None:
            spread = round(abs(yes_ask - yes_bid), 6)

    price_quality = _binary_price_quality(outcomes)
    # Placeholder books (e.g. just-listed Polymarket player props at 0.50/0.50
    # with a ~0.96 spread and zero volume) sum to 1.0 and pass the binary
    # check, but the quote is meaningless — flag them so movers/edges/signals
    # never treat the midpoint as a price.
    if price_quality == "ok" and spread is not None and _to_float(spread) >= 0.3:
        price_quality = "unreliable"
    notes = [
        "Read-only market intelligence. Verify provider resolution rules, fees, liquidity, and freshness before acting."
    ]
    if price_quality == "unreliable":
        notes.append(
            "Quoted prices look unreliable (the two sides don't sum to ~1.0, or the bid/ask spread is too wide "
            "to imply a real price) -- likely a thin, stale, or just-listed book. Treat the price as indicative only."
        )

    return {
        # `metadata` is the document-store bulk-update upsert key (the engine
        # filters on {metadata, name}), so re-syncs overwrite the same cache
        # row instead of collapsing all items into one document.
        "metadata": {"cache_id": cache_id},
        "id": cache_id,
        "cache_id": cache_id,
        "source": source,
        "source_market_id": _text(source_market_id) or None,
        "source_event_id": _text(source_event_id) or None,
        "title": _text(title),
        "description": _text(_first(record, "description", "rules", "subtitle")) or None,
        "slug": _text(_first(record, "slug", "ticker", "market_ticker")) or None,
        "status": status,
        # Advance-round tag (advance_r16 / _qf / _sf / _final) takes precedence
        # so cross-source pairing can group per-nation 'reach round X' binaries;
        # otherwise the provider's own market type (e.g. moneyline) carries.
        "market_type": _advance_round(record)
        or _text(_first(record, "sports_market_type", "type", "category", "market_type"))
        or None,
        "outcomes": outcomes,
        "price_quality": price_quality,
        "volume": _first(record, "volume", "volume_24h", "dollar_volume", "volume_fp"),
        "liquidity": _first(record, "liquidity", "open_interest", "liquidity_dollars", "open_interest_fp"),
        "spread": spread,
        "start_time": _first(record, "start_date", "start_time", "open_time"),
        "end_time": _first(record, "end_date", "close_time", "expiration_time", "expected_expiration_time"),
        "updated_at": _first(record, "updated_at", "last_update_time", "last_updated") or fetched_at,
        "fetched_at": fetched_at,
        "resolution_risk_notes": notes,
        "source_payload_keys": sorted(record.keys()),
    }


def _extract_source_records(source: str, payloads: list[Any]) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for payload in payloads:
        data = _unwrap(payload)
        if isinstance(data, list):
            # A list is either bare records OR foreach-accumulated payload
            # wrappers ({'markets': [...]} per iteration) — recurse on wrappers.
            for item in data:
                if not isinstance(item, dict):
                    continue
                if any(k in item for k in ("markets", "events", "kalshi", "polymarket")):
                    records.extend(_extract_source_records(source, [item]))
                else:
                    records.append(item)
            continue
        if not isinstance(data, dict):
            continue
        # Cross-source Sports Skills market orchestrator shape.
        if source == "polymarket":
            records.extend([item for item in _as_list(data.get("polymarket")) if isinstance(item, dict)])
        if source == "kalshi":
            records.extend([item for item in _as_list(data.get("kalshi")) if isinstance(item, dict)])
        # Direct module shapes.
        records.extend([item for item in _as_list(data.get("markets")) if isinstance(item, dict)])
        records.extend([item for item in _as_list(data.get("events")) if isinstance(item, dict)])
    return records


def _market_matches(market: dict[str, Any], *, query: str, team: str, source: str, status: str,
                    terms: Any = None, generic_tokens: Any = None) -> bool:
    terms = tuple(terms) if terms else WORLD_CUP_TERMS
    generic = set(generic_tokens) if generic_tokens else _GENERIC_QUERY_TOKENS
    if source and source != "all" and market.get("source") != source:
        return False
    if status and status != "all" and market.get("status") not in {status, "unknown"}:
        return False

    haystack = " ".join(
        _lower(v)
        for v in (
            market.get("title"),
            market.get("description"),
            market.get("slug"),
            market.get("source_event_id"),
            market.get("market_type"),
        )
    )
    if team and _lower(team) not in haystack:
        return False
    # Relevance gate: keep only markets of the competition in play (the World Cup
    # terms by default) so broad sports payloads don't pollute results.
    if not any(term in haystack for term in terms):
        return False
    if query:
        normalized_query = _lower(query)
        # Generic competition words don't discriminate between markets; only
        # specific tokens (teams, players, "group h") narrow the results.
        query_tokens = [
            token
            for token in normalized_query.split()
            if len(token) > 2 and token not in generic
        ]
        if query_tokens and normalized_query not in haystack:
            if not any(token in haystack for token in query_tokens):
                return False
    return True


def _filter_markets(markets: list[dict[str, Any]], params: dict[str, Any]) -> list[dict[str, Any]]:
    query = _text(params.get("query"))
    team = _text(params.get("team"))
    source = _lower(params.get("source") or "all")
    status = _lower(params.get("status") or "open")
    try:
        limit = int(params.get("limit") or 50)
    except (TypeError, ValueError):
        limit = 50
    # 500, not 250: the full tournament book (104 games x 3 legs + outrights +
    # props) exceeds 250, and the volume-desc sort below silently drops the
    # thin tail (draw legs of near-term games) at lower caps.
    limit = max(1, min(limit, 500))

    profile = competition_profile(params.get("competition"))
    filtered = [
        market
        for market in markets
        if _market_matches(market, query=query, team=team, source=source, status=status,
                           terms=profile["market_terms"], generic_tokens=profile["generic_tokens"])
    ]
    for market in filtered:
        market.setdefault("competition", profile["slug"])
    # Prefer the most liquid / highest-volume candidates when providers return broad sports payloads.
    filtered.sort(key=lambda market: max(_to_float(market.get("volume")), _to_float(market.get("liquidity"))), reverse=True)
    return filtered[:limit]


def normalize_market_sources(request_data: dict[str, Any]) -> dict[str, Any]:
    """Normalize Sports Skills/Kalshi/Polymarket market payloads.

    Params accepted:
      - sports_skills_markets, polymarket_markets, kalshi_markets
      - query, team, source, status, limit
    """
    params = _params(request_data)
    fetched_at = _now_iso()

    poly_records = _extract_source_records(
        "polymarket",
        [params.get("sports_skills_markets"), params.get("polymarket_markets")],
    )
    kalshi_records = _extract_source_records(
        "kalshi",
        [params.get("sports_skills_markets"), params.get("kalshi_markets")],
    )

    normalized: list[dict[str, Any]] = []
    for source, records in (("polymarket", poly_records), ("kalshi", kalshi_records)):
        for record in records:
            market = _normalize_record(source, record, fetched_at)
            if market:
                normalized.append(market)

    deduped: dict[str, dict[str, Any]] = {}
    for market in normalized:
        deduped[market["cache_id"]] = market
    markets = _filter_markets(list(deduped.values()), params)

    warnings = []
    comp_name = competition_profile(params.get("competition"))["name"]
    if not markets:
        warnings.append(
            f"No matching {comp_name} markets found after source normalization/filtering. Try force_live=true, source=all, or a broader query."
        )
    if kalshi_records and not any(m.get("source") == "kalshi" for m in markets):
        warnings.append(f"Kalshi returned records, but none matched the {comp_name}/status/source filters.")
    if poly_records and not any(m.get("source") == "polymarket" for m in markets):
        warnings.append(f"Polymarket returned records, but none matched the {comp_name}/status/source filters.")
    # Asymmetric ingestion is the common failure mode: each fetch task runs
    # under continue_on_error, so one venue can silently come back empty and
    # leave a single-venue cache. Cross-source pairing needs both venues, so
    # surface the gap rather than letting it look like a clean sync.
    if kalshi_records and not poly_records:
        warnings.append("Polymarket returned no records this sync (fetch may have failed); "
                        "cache will be Kalshi-only and cross-source pairing is unavailable.")
    if poly_records and not kalshi_records:
        warnings.append("Kalshi returned no records this sync (fetch may have failed); "
                        "cache will be Polymarket-only and cross-source pairing is unavailable.")

    return {
        "status": True,
        "data": {
            "markets": markets,
            "normalized_markets": markets,
            "count": len(markets),
            "sources": {
                "polymarket_records_seen": len(poly_records),
                "kalshi_records_seen": len(kalshi_records),
            },
            "warnings": warnings,
        },
    }


STALE_CACHE_SECONDS = 900  # 15 min — market prices move; warn consumers about cache age.


def _cache_age_warning(markets: list[dict[str, Any]]) -> str | None:
    """Return a staleness warning when the oldest served market is past the TTL."""
    oldest: datetime | None = None
    for market in markets:
        raw = _text(market.get("fetched_at"))
        if not raw:
            continue
        try:
            fetched = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            continue
        if oldest is None or fetched < oldest:
            oldest = fetched
    if oldest is None:
        return "Cached markets have no fetched_at timestamp; freshness unknown. Use force_live=true for current prices."
    age = (datetime.now(timezone.utc) - oldest).total_seconds()
    if age > STALE_CACHE_SECONDS:
        return (
            f"Cached market data is up to {int(age // 60)} minutes old. "
            "Prices may have moved; use force_live=true for current prices."
        )
    return None


def filter_cached_markets(request_data: dict[str, Any]) -> dict[str, Any]:
    """Filter normalized markets already read from same-pod document storage."""
    params = _params(request_data)
    cached_markets = [item for item in _as_list(params.get("cached_markets")) if isinstance(item, dict)]
    markets = _filter_markets(cached_markets, params)
    warnings = [] if markets else ["No cached markets matched the request filters."]
    age_warning = _cache_age_warning(markets) if markets else None
    if age_warning:
        warnings.append(age_warning)
    return {
        "status": True,
        "data": {
            "markets": markets,
            "count": len(markets),
            "warnings": warnings,
        },
    }


# ── Market state (PR 3): market_id → current state + depth + history ─────────


def _book_side(levels: Any, *, descending: bool) -> list[dict[str, Any]]:
    """Normalize order-book levels into [{price, size}], best level first.

    Accepts Polymarket dicts ({price, size}) or Kalshi dollar-string pairs
    ([["0.1600", "42.55"], ...]). Sorting is done here because provider
    ordering is unreliable (Polymarket CLOB returns bids ascending, so naive
    first-element 'best bid' reads the WORST level).
    """
    normalized = []
    for level in _as_list(levels) if not isinstance(levels, dict) else []:
        if isinstance(level, dict):
            price, size = level.get("price"), level.get("size")
        elif isinstance(level, (list, tuple)) and len(level) >= 2:
            price, size = level[0], level[1]
        else:
            continue
        price_f, size_f = _to_float(price), _to_float(size)
        if 0 <= price_f <= 1:
            normalized.append({"price": round(price_f, 6), "size": round(size_f, 4)})
    normalized.sort(key=lambda lvl: lvl["price"], reverse=descending)
    return normalized


def _book_outcome(name: str, token_id: Any, bids: Any, asks: Any) -> dict[str, Any]:
    bid_levels = _book_side(bids, descending=True)
    ask_levels = _book_side(asks, descending=False)
    best_bid = bid_levels[0]["price"] if bid_levels else None
    best_ask = ask_levels[0]["price"] if ask_levels else None
    spread = round(best_ask - best_bid, 6) if best_bid is not None and best_ask is not None else None
    return {
        "name": name,
        "token_id": _text(token_id) or None,
        "bids": bid_levels,
        "asks": ask_levels,
        "best_bid": best_bid,
        "best_ask": best_ask,
        "spread": spread,
    }


def _kalshi_state_book(kalshi_book: Any, market: dict[str, Any]) -> list[dict[str, Any]]:
    """Kalshi orderbook_fp → per-outcome book.

    Kalshi exposes yes/no BID levels only; the ask side of YES is implied by
    the NO bids (ask_yes = 1 - bid_no) and vice versa.
    """
    book = _unwrap(kalshi_book)
    levels = book.get("orderbook") if isinstance(book, dict) else {}
    if not isinstance(levels, dict):
        return []
    yes_bids = _as_list(levels.get("yes_dollars") or levels.get("yes"))
    no_bids = _as_list(levels.get("no_dollars") or levels.get("no"))

    def _implied(side: list[Any]) -> list[list[float]]:
        out = []
        for level in side:
            if isinstance(level, (list, tuple)) and len(level) >= 2:
                price = _to_float(level[0])
                if price > 1:  # legacy integer cents
                    price = price / 100.0
                out.append([round(1 - price, 6), _to_float(level[1])])
        return out

    yes_name = "Yes"
    outcomes = market.get("outcomes") if isinstance(market, dict) else None
    if outcomes and isinstance(outcomes[0], dict):
        yes_name = outcomes[0].get("name") or "Yes"
    return [
        _book_outcome(yes_name, None, yes_bids, _implied(no_bids)),
        _book_outcome("No", None, no_bids, _implied(yes_bids)),
    ]


def _kalshi_state_history(kalshi_candles: Any) -> list[dict[str, Any]]:
    data = _unwrap(kalshi_candles)
    candles = _as_list(data.get("candlesticks")) if isinstance(data, dict) else []
    history = []
    for candle in candles:
        if not isinstance(candle, dict):
            continue
        price = candle.get("price") if isinstance(candle.get("price"), dict) else {}
        close = _first(price, "close_dollars", "close")
        if close is None:
            continue
        close_f = _to_float(close)
        if close_f > 1:  # legacy integer cents
            close_f = close_f / 100.0
        history.append(
            {
                "ts": candle.get("end_period_ts"),
                "price": round(close_f, 6),
                "volume": _to_float(_first(candle, "volume_fp", "volume")),
            }
        )
    return history


def _poly_state_book(poly_books: Any, market: dict[str, Any]) -> list[dict[str, Any]]:
    token_names = {}
    for outcome in market.get("outcomes", []) if isinstance(market, dict) else []:
        if isinstance(outcome, dict) and outcome.get("token_id"):
            token_names[_text(outcome["token_id"])] = outcome.get("name") or "unknown"
    outcomes = []
    for raw in _as_list(poly_books) if not isinstance(poly_books, dict) else [poly_books]:
        book = _unwrap(raw)
        if not isinstance(book, dict):
            continue
        token_id = _text(book.get("token_id") or book.get("asset_id"))
        outcomes.append(
            _book_outcome(token_names.get(token_id, "unknown"), token_id, book.get("bids"), book.get("asks"))
        )
    return outcomes


def _poly_state_history(poly_history: Any) -> list[dict[str, Any]]:
    data = _unwrap(poly_history)
    points = _as_list(data.get("history")) if isinstance(data, dict) else _as_list(data)
    return [
        {"ts": point.get("t"), "price": round(_to_float(point.get("p")), 6), "volume": None}
        for point in points
        if isinstance(point, dict) and point.get("t") is not None
    ]


def normalize_market_state(request_data: dict[str, Any]) -> dict[str, Any]:
    """Unify per-venue market state into one shape.

    Params accepted:
      - market_id: cache id ("kalshi:<ticker>" | "polymarket:<id>")
      - cached: the cached WorldCupMarket record (may be {})
      - kalshi_market, kalshi_book, kalshi_candles, kalshi_trades
      - poly_details, poly_books, poly_history, poly_last_trade
    """
    params = _params(request_data)
    market_id = _text(params.get("market_id"))
    cached = params.get("cached") if isinstance(params.get("cached"), dict) else {}
    source = market_id.split(":", 1)[0] if ":" in market_id else _text(cached.get("source"))
    fetched_at = _now_iso()
    warnings: list[str] = []

    # Refresh the market snapshot from the live record when available.
    market = cached
    if source == "kalshi":
        live = _unwrap(params.get("kalshi_market"))
        if isinstance(live, dict) and live:
            market = _normalize_record("kalshi", live, fetched_at) or cached
        book = _kalshi_state_book(params.get("kalshi_book"), market)
        history = _kalshi_state_history(params.get("kalshi_candles"))
        trades_data = _unwrap(params.get("kalshi_trades"))
        trades = _as_list(trades_data.get("trades")) if isinstance(trades_data, dict) else []
        last_trade = None
    elif source == "polymarket":
        live = _unwrap(params.get("poly_details"))
        if isinstance(live, dict) and live:
            market = _normalize_record("polymarket", live, fetched_at) or cached
        if not (isinstance(market, dict) and market.get("outcomes")) and cached.get("outcomes"):
            market = cached
        book = _poly_state_book(params.get("poly_books"), market)
        history = _poly_state_history(params.get("poly_history"))
        trades = []
        last = _unwrap(params.get("poly_last_trade"))
        last_trade = last if isinstance(last, dict) and last.get("price") is not None else None
    else:
        return {
            "status": False,
            "data": {},
            "message": f"market_id must be prefixed with a known source (kalshi:|polymarket:), got: {market_id!r}",
        }

    # The live re-normalization can't know entity links (they are attached by
    # link_market_entities during the sync) — carry them forward from the
    # cached record so a state refresh never unlinks the market from its
    # fixture (get-signal line-shops by value.event_urn).
    if isinstance(market, dict) and market and market is not cached:
        for key in ("event_urn", "related_team_urns", "competition_urn"):
            if market.get(key) in (None, [], "") and cached.get(key) not in (None, [], ""):
                market[key] = cached[key]

    if not market:
        warnings.append("Market not found in cache and no live record returned.")
    if isinstance(market, dict) and market.get("price_quality") == "unreliable":
        warnings.append("Quoted prices look unreliable (the two sides don't sum to ~1.0) -- thin/stale book; treat as indicative only.")
    if not book:
        warnings.append("No order-book depth available for this market.")
    if not history:
        warnings.append("No price history available for the requested window.")

    return {
        "status": True,
        "data": {
            "market_id": market_id,
            "source": source,
            "market": market or {},
            "book": {"outcomes": book},
            "history": history,
            "last_trade": last_trade,
            "trades": trades[:100],
            "fetched_at": fetched_at,
            "warnings": warnings,
        },
    }


# -- Edge detection + price-move (PR 5) --------------------------------------


def _yes_price(market):
    """Best YES-style probability for a normalized market (first outcome)."""
    outcomes = market.get("outcomes") if isinstance(market, dict) else None
    if outcomes and isinstance(outcomes[0], dict):
        price = outcomes[0].get("price")
        if price is not None:
            return _to_float(price)
    return None


def _outcome_price(market, name_contains):
    """Price of the first outcome whose name contains a substring (lowercased)."""
    for outcome in market.get("outcomes", []) if isinstance(market, dict) else []:
        if isinstance(outcome, dict) and name_contains in _lower(outcome.get("name")):
            price = outcome.get("price")
            return _to_float(price) if price is not None else None
    return None


def detect_market_edges(request_data):
    """Find informational market dislocations from cached markets + match pairs.

    Two detector families, both arithmetic over normalized 0-1 prices:

      1. within_venue_book_sum: a multi-outcome event (Kalshi home/away/tie)
         whose YES prices sum away from 1.0 is mispriced against itself.
         sum < 1 => buying every NO is a fee-blind lock; > 1 the reverse.
         edge_bps = |sum - 1| * 10000.

      2. cross_venue_draw: when match_markets pairs a game across venues, the
         draw/tie outcome is the cleanest line both venues price. Compare the
         Kalshi tie price (joined from cache by ticker) to the Polymarket draw
         price. edge_bps = |delta| * 10000.

      3. model_vs_market (optional): when `forecasts` (worldcup:model-forecast
         docs) are supplied, compare each event's model-implied 1X2 probability
         to the market price for that outcome. gap_bps = |model_prob - price| *
         10000. Informational ONLY — a gap is not a value/bet signal.

    Params:
      - cached_markets: normalized WorldCupMarket[] (worldcup:market-cache)
      - matches: match_markets output (optional; enables cross-venue)
      - forecasts: worldcup:model-forecast docs (optional; enables model_vs_market)
      - min_edge_bps: minimum edge to report (default 50)
      - limit: max candidates (default 50)
    """
    params = _params(request_data)
    # Drop markets with unreliable quotes (thin/stale books) so they can't throw
    # fake within-venue/cross-venue/model edges.
    cached = [m for m in _as_list(params.get("cached_markets"))
              if isinstance(m, dict) and m.get("price_quality") != "unreliable"]
    try:
        min_edge_bps = int(params.get("min_edge_bps") or 50)
    except (TypeError, ValueError):
        min_edge_bps = 50
    try:
        limit = max(1, min(int(params.get("limit") or 50), 250))
    except (TypeError, ValueError):
        limit = 50

    by_cache_id = {m.get("cache_id"): m for m in cached if m.get("cache_id")}
    candidates = []

    # 1. Within-venue book-sum dislocations, grouped by source event.
    groups = {}
    for market in cached:
        event_id = market.get("source_event_id")
        if event_id and _is_match_result(market):
            groups.setdefault((market.get("source"), event_id), []).append(market)
    for (source, event_id), legs in groups.items():
        # Dedup repeated cache_ids — overlapping sync generations can leave
        # two docs for one outcome, which would double-count a leg.
        seen_ids = set()
        unique_legs = []
        for leg in legs:
            cid = leg.get("cache_id")
            if cid in seen_ids:
                continue
            seen_ids.add(cid)
            unique_legs.append(leg)
        priced = [(leg, _yes_price(leg)) for leg in unique_legs]
        priced = [(leg, p) for leg, p in priced if p is not None]
        if len(priced) < 2:
            continue
        # A YES leg priced at exactly 0.0 has no bid (unpriced/illiquid), not
        # a real ~0 probability — it deflates the sum into a fake underround.
        if any(p == 0.0 for _, p in priced):
            continue
        # Book-sum == 1.0 only holds for SINGLE-WINNER mutually-exclusive
        # events (one match: home/away/tie). "Top 2 advance" group markets
        # sum to ~2.0 and outright-winner fields are independent binaries —
        # both would throw false edges. A draw/tie leg is the structural
        # signal of a single-winner match market, so gate on it.
        names = [_lower((leg.get("outcomes") or [{}])[0].get("name")) for leg, _ in priced]
        names += [_lower(leg.get("title")) for leg, _ in priced]
        has_draw = any("draw" in n or "tie" in n for n in names)
        if not has_draw:
            continue
        book_sum = round(sum(p for _, p in priced), 6)
        edge_bps = round(abs(book_sum - 1.0) * 10000)
        if edge_bps < min_edge_bps:
            continue
        candidates.append({
            "candidate_type": "within_venue_book_sum",
            "source": source,
            "event_id": event_id,
            "book_sum": book_sum,
            "edge_bps": edge_bps,
            "direction": "buy_all_no" if book_sum < 1 else "buy_all_yes",
            "legs": [
                {"cache_id": leg.get("cache_id"), "title": leg.get("title"),
                 "outcome": (leg.get("outcomes") or [{}])[0].get("name"), "yes_price": p}
                for leg, p in priced
            ],
            "caveats": [
                "Fee-, liquidity-, and resolution-rule-blind. Verify book depth and settlement terms before acting.",
                "A sum near 1.0 within the bid/ask spread is normal, not an edge.",
            ],
        })

    # 2. Cross-venue draw line, from match pairs.
    for match in _as_list(params.get("matches")):
        if not isinstance(match, dict):
            continue
        kalshi = match.get("kalshi") or {}
        poly = match.get("polymarket") or {}
        tie_ticker = next(
            (t for t in _as_list(kalshi.get("market_tickers")) if str(t).upper().endswith("-TIE")),
            None,
        )
        k_tie = _yes_price(by_cache_id.get("kalshi:" + _text(tie_ticker), {})) if tie_ticker else None
        p_draw = None
        for pm in _as_list(poly.get("markets")):
            if isinstance(pm, dict) and "draw" in _lower(pm.get("question")):
                p_draw = _outcome_price(pm, "yes")
                break
        # Exactly 0.0 means the venue has no bid on the tie (unpriced), not a
        # genuine ~0 draw probability — can't form a real cross-venue edge.
        if k_tie is None or p_draw is None or k_tie == 0.0 or p_draw == 0.0:
            continue
        delta = round(k_tie - p_draw, 6)
        edge_bps = round(abs(delta) * 10000)
        if edge_bps < min_edge_bps:
            continue
        candidates.append({
            "candidate_type": "cross_venue_draw",
            "title": match.get("title"),
            "match_method": match.get("match_method"),
            "kalshi_tie_price": k_tie,
            "polymarket_draw_price": p_draw,
            "delta": delta,
            "edge_bps": edge_bps,
            "cheaper_venue": "kalshi" if k_tie < p_draw else "polymarket",
            "caveats": [
                "Draw lines may differ in resolution rules (90-min vs incl. extra time). Verify both before acting.",
                "Fee- and liquidity-blind; cross-venue execution carries transfer/settlement risk.",
            ],
        })

    # 2b. Cross-venue full 3-way moneyline + advance lines, paired on the
    # canonical event_urn / advance round already stamped on each market — no
    # dependency on match_markets. Generalizes the draw-only detector above to
    # every outcome; both may fire on the draw line, callers dedupe by edge_bps.
    for row in pair_cross_source({"params": {"markets": cached, "min_edge_bps": min_edge_bps}})["data"]["pairs"]:
        if row.get("edge_bps") is None:
            continue
        candidates.append({
            "candidate_type": "cross_venue_moneyline",
            "group_key": row.get("group_key"),
            "kind": row.get("kind"),
            "outcome": row.get("outcome"),
            "team_urn": row.get("team_urn"),
            "kalshi_price": row.get("kalshi_yes"),
            "polymarket_price": row.get("poly_yes"),
            "kalshi_fair": row.get("kalshi_fair"),
            "polymarket_fair": row.get("poly_fair"),
            "edge_bps": abs(row["edge_bps"]),
            "cheaper_venue": row.get("cheaper_venue"),
            "caveats": [
                "Fair prices are de-vigged within each venue; compare net of fees, liquidity, and resolution rules.",
                "Draw/advance lines may differ in resolution rules (90-min vs incl. extra time) across venues.",
            ],
        })

    # 3. Model-vs-market gaps (only when forecasts are supplied). Appended to the
    # same list; when `forecasts` is absent this block is a no-op and the two
    # legacy detectors above are byte-identical.
    forecasts = _as_list(params.get("forecasts"))
    if forecasts:
        candidates.extend(_model_vs_market_candidates(cached, forecasts, min_edge_bps))

    candidates.sort(key=lambda c: c["edge_bps"], reverse=True)
    candidates = candidates[:limit]

    warnings = []
    if not cached:
        warnings.append("No cached markets supplied -- run worldcup-sync-market-sources first.")
    if not params.get("matches"):
        warnings.append("No match_markets pairs supplied -- legacy cross_venue_draw skipped; "
                        "cross_venue_moneyline still runs via canonical event_urn pairing.")
    if not candidates:
        warnings.append("No dislocations >= " + str(min_edge_bps) + " bps found. Markets look efficiently priced.")

    return {
        "status": True,
        "data": {
            "edge_candidates": candidates,
            "count": len(candidates),
            "min_edge_bps": min_edge_bps,
            "warnings": warnings,
        },
    }


def detect_price_move(request_data):
    """Detect the largest price move in a normalized history window.

    Params:
      - history: normalized points [{ts|timestamp, price|p}] (0-1 prices)
      - window_hours: only consider points within the last N hours (optional)
      - min_move_bps: threshold to flag a move (default 200 = 2 cents)
    """
    params = _params(request_data)
    raw = _as_list(params.get("history"))
    try:
        min_move_bps = int(params.get("min_move_bps") or 200)
    except (TypeError, ValueError):
        min_move_bps = 200

    points = []
    for point in raw:
        if not isinstance(point, dict):
            continue
        ts = point.get("ts", point.get("timestamp"))
        price = point.get("price", point.get("p"))
        if ts is None or price is None:
            continue
        points.append({"ts": int(_to_float(ts)), "price": round(_to_float(price), 6)})
    points.sort(key=lambda pt: pt["ts"])

    window_hours = params.get("window_hours")
    if window_hours and points:
        try:
            cutoff = points[-1]["ts"] - int(window_hours) * 3600
            points = [pt for pt in points if pt["ts"] >= cutoff] or points
        except (TypeError, ValueError):
            pass

    if len(points) < 2:
        return {"status": True, "data": {
            "moved": False, "net_move_bps": 0, "swing_bps": 0, "points": len(points),
            "warnings": ["Not enough history points to detect a move."],
        }}

    start, end = points[0], points[-1]
    net_bps = round((end["price"] - start["price"]) * 10000)
    lo = min(points, key=lambda pt: pt["price"])
    hi = max(points, key=lambda pt: pt["price"])
    swing_bps = round((hi["price"] - lo["price"]) * 10000)

    return {
        "status": True,
        "data": {
            "moved": abs(net_bps) >= min_move_bps or swing_bps >= min_move_bps,
            "net_move_bps": net_bps,
            "swing_bps": swing_bps,
            "direction": "up" if net_bps > 0 else ("down" if net_bps < 0 else "flat"),
            "from_price": start["price"],
            "to_price": end["price"],
            "low": {"price": lo["price"], "ts": lo["ts"]},
            "high": {"price": hi["price"], "ts": hi["ts"]},
            "from_ts": start["ts"],
            "to_ts": end["ts"],
            "points": len(points),
            "min_move_bps": min_move_bps,
            "warnings": [],
        },
    }


# -- Explain market move: belief over causes (OG Edge, fatia 2) -------------
#
# The Context Graph investigator with another catalog. The hypothesis is the
# CAUSE of a detected price move; the cheap evidence already in venue data
# (volume, book, bookmaker line, sibling markets, dispute flags) updates a
# prior over five causes, and the one expensive evidence -- the grounded web
# search -- only runs when the value of information justifies it. Code
# decides, the LLM narrates. Same inputs -> same belief (replayable).

MOVE_BELIEF_VERSION = "belief v0"
MOVE_UNDECIDED_BELOW = 0.5        # top cause below this -> undecided
MOVE_NEWS_SEARCH_FLOOR = 0.25     # news_or_injury still >= this -> the web search is worth its cost
MOVE_VOLUME_SPIKE_RATIO = 3.0     # leg hourly volume vs baseline median
MOVE_VOLUME_THIN_RATIO = 0.5
MOVE_THIN_LIQUIDITY_USD = 2000.0  # fallback when the venue history carries no volume
MOVE_SINGLE_FILL_SHARE = 0.6      # one trade >= this share of the leg's contracts
MOVE_SINGLE_FILL_MAX_TRADES = 3
MOVE_WIDE_SPREAD = 0.05
MOVE_DEEP_BOOK_CONTRACTS = 1000.0
MOVE_NEWS_KEYWORDS = (
    "injur", "ruled out", "doubtful", "fitness", "lineup", "line-up", "starting xi", "suspend",
    "red card", "banned", "weather", "storm", "postpon", "illness", "withdraw", "sacked", "visa",
)
MOVE_BELIEF_CAVEAT = (
    "belief v0: causes are a prior-weighted reading of cheap venue signals; likelihoods are "
    "operator judgment pending calibration against resolved moves. Decision support, not betting advice."
)

MOVE_HYPOTHESES = [
    {"cause": "news_or_injury", "prior": 0.35,
     "label": "New information about the event: injury, lineup, weather, suspension",
     "implication": "The new price tends to be the fair one; an edge against it is suspect.",
     "next_check": "run the grounded web search over the move window"},
    {"cause": "liquidity_whale", "prior": 0.25,
     "label": "A large order in a thin book moved the price without new information",
     "implication": "Reversion is likely; the edge is real but ephemeral.",
     "next_check": "does the price revert within 2h?"},
    {"cause": "bookmaker_catchup", "prior": 0.20,
     "label": "The venue is catching up to a line the bookmaker moved earlier",
     "implication": "No new information at the venue; look at the bookmaker.",
     "next_check": "compare against the bookmaker line history"},
    {"cause": "correlated_market", "prior": 0.12,
     "label": "A sibling market moved: champion, group, handicap",
     "implication": "The cause lives in the sibling; check consistency between them.",
     "next_check": "compare-market-sources on the sibling market"},
    {"cause": "resolution_ambiguity", "prior": 0.08,
     "label": "Dispute about how the market resolves",
     "implication": "Contract risk, not football risk. Abstain.",
     "next_check": "read the market's resolution thread"},
]
MOVE_CAUSES = tuple(h["cause"] for h in MOVE_HYPOTHESES)
MOVE_STANCE = {
    "news_or_injury": "price_likely_fair",
    "liquidity_whale": "reversion_likely",
    "bookmaker_catchup": "follow_bookmaker",
    "correlated_market": "check_sibling",
    "resolution_ambiguity": "abstain_contract_risk",
}

# P(evidence | cause) -- operator judgment for belief v0 (design note "Bayes no
# OG Edge", table 4). Columns follow MOVE_CAUSES: news, whale, catchup,
# correlated, ambiguity. Rows marked "design" are the note's; the complements
# (the observation that did NOT fire) are ours and deliberately mild.
_MOVE_LIKELIHOOD_ROWS = {
    "volume=spike":          (0.80, 0.30, 0.50, 0.50, 0.40),  # design
    "volume=thin":           (0.20, 0.90, 0.50, 0.50, 0.60),  # design
    "volume=normal":         (0.70, 0.50, 0.80, 0.80, 0.70),
    "orderbook=single_fill": (0.25, 0.90, 0.30, 0.30, 0.30),  # design
    "orderbook=many_fills":  (0.70, 0.30, 0.70, 0.60, 0.50),
    "orderbook=wide_spread": (0.50, 0.80, 0.50, 0.50, 0.70),
    "orderbook=deep":        (0.80, 0.30, 0.80, 0.80, 0.70),
    "bookmaker=moved_first": (0.60, 0.10, 0.95, 0.40, 0.10),  # design
    "bookmaker=moved_after": (0.85, 0.30, 0.10, 0.50, 0.30),
    "bookmaker=flat":        (0.50, 0.80, 0.05, 0.60, 0.70),
    "sibling=moved":         (0.50, 0.15, 0.40, 0.95, 0.20),  # design
    "sibling=flat":          (0.70, 0.80, 0.70, 0.10, 0.80),
    "dispute=open":          (0.10, 0.10, 0.10, 0.10, 0.95),  # design
    "dispute=none":          (0.95, 0.95, 0.95, 0.95, 0.20),
    "news=found":            (0.90, 0.20, 0.40, 0.30, 0.20),  # design ("web")
    "news=not_found":        (0.40, 0.90, 0.80, 0.80, 0.90),
}
MOVE_LIKELIHOOD = {label: dict(zip(MOVE_CAUSES, row, strict=True)) for label, row in _MOVE_LIKELIHOOD_ROWS.items()}
_DISPUTE_KEYS = ("status", "resolution_status", "uma_resolution_status", "resolution",
                 "dispute", "disputed", "dispute_status", "flagged")


def _ts_epoch(value: Any) -> int | None:
    """Epoch seconds from an int/float (s or ms), a numeric string, or an ISO-8601 string."""
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value / 1000.0) if value > 1e11 else int(value)
    text = _text(value).strip()
    try:
        number = float(text)
        return int(number / 1000.0) if number > 1e11 else int(number)
    except ValueError:
        pass
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return int(parsed.timestamp())


def _median(values: list[float]) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    mid = len(ordered) // 2
    return ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) / 2.0


def _move_window(move: dict[str, Any], window_hours: Any) -> tuple[int, int, int]:
    """(window_start, to_ts, leg_start) -- the analysed window and the start of the price leg ending at to_price."""
    to_ts = _ts_epoch(move.get("to_ts")) or 0
    from_ts = _ts_epoch(move.get("from_ts")) or to_ts
    try:
        hours = float(window_hours) if window_hours not in (None, "") else 0.0
    except (TypeError, ValueError):
        hours = 0.0
    window_start = min(from_ts, int(to_ts - hours * 3600)) if hours > 0 else from_ts
    extreme = move.get("low") if move.get("direction") == "up" else move.get("high")
    leg_start = _ts_epoch((extreme or {}).get("ts")) if isinstance(extreme, dict) else None
    leg_start = leg_start if leg_start is not None else from_ts
    return window_start, to_ts, max(min(leg_start, to_ts), window_start)


def _snapshot_series(snapshots: Any) -> dict[str, dict[str, Any]]:
    """Group worldcup:market-snapshot rows by cache_id -> {source, title, points[(ts, price)]}. Dedupes by snapshot id."""
    series: dict[str, dict[str, Any]] = {}
    seen: set[str] = set()
    for row in _as_list(snapshots):
        if not isinstance(row, dict):
            continue
        meta = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
        sid = _text(row.get("id") or meta.get("snapshot_id")) or f"{row.get('cache_id')}:{row.get('ts')}"
        if sid in seen:
            continue
        seen.add(sid)
        cid = _text(row.get("cache_id"))
        ts = _ts_epoch(row.get("ts"))
        price = row.get("primary_price")
        if not cid or ts is None or price is None:
            continue
        entry = series.setdefault(cid, {"source": _lower(row.get("source")), "title": _text(row.get("title")), "points": []})
        entry["points"].append((ts, _to_float(price)))
    for entry in series.values():
        entry["points"].sort()
    return series


def _series_move(points: list[tuple[int, float]], window_start: int, to_ts: int, threshold: float) -> dict[str, Any] | None:
    """Did a snapshot series leave its window baseline by >= threshold? None when it has < 2 points in the window."""
    inside = [(ts, p) for ts, p in points if window_start <= ts <= to_ts]
    if len(inside) < 2:
        return None
    base = inside[0][1]
    lo = min(p for _, p in inside)
    hi = max(p for _, p in inside)
    swing_bps = round((hi - lo) * 10000)
    for ts, p in inside[1:]:
        if abs(p - base) >= threshold:
            return {"moved": True, "first_change_ts": ts, "delta_bps": round((p - base) * 10000), "swing_bps": swing_bps}
    return {"moved": False, "first_change_ts": None, "delta_bps": round((inside[-1][1] - base) * 10000), "swing_bps": swing_bps}


def _observe_volume(history: Any, cached: dict[str, Any], window_start: int, to_ts: int, leg_start: int) -> tuple[str | None, str]:
    baseline: list[float] = []
    inside: list[float] = []
    leg: list[float] = []
    for point in _as_list(history):
        if not isinstance(point, dict):
            continue
        ts = _ts_epoch(point.get("ts", point.get("timestamp")))
        volume = point.get("volume")
        if ts is None or volume is None:
            continue
        value = _to_float(volume)
        if ts < window_start:
            baseline.append(value)
        elif ts < leg_start:
            inside.append(value)
        elif ts <= to_ts:
            leg.append(value)
    reference = baseline or inside
    if leg and reference:
        leg_mean = sum(leg) / len(leg)
        ref_median = _median(reference)
        note = f"leg {leg_mean:.0f}/h vs baseline {ref_median:.0f}/h"
        if ref_median <= 0:
            return ("volume=spike" if leg_mean > 0 else "volume=thin"), note
        if leg_mean >= MOVE_VOLUME_SPIKE_RATIO * ref_median:
            return "volume=spike", note
        if leg_mean <= MOVE_VOLUME_THIN_RATIO * ref_median:
            return "volume=thin", note
        return "volume=normal", note
    liquidity = _first(cached, "liquidity", "volume") if isinstance(cached, dict) else None
    if liquidity is not None:
        amount = _to_float(liquidity)
        if amount < MOVE_THIN_LIQUIDITY_USD:
            return "volume=thin", f"venue history carries no volume; market liquidity {amount:.0f} < {MOVE_THIN_LIQUIDITY_USD:.0f}"
        return None, f"venue history carries no per-hour volume (liquidity {amount:.0f} is not thin)"
    return None, "no volume in the venue history and no liquidity on the cached market"


def _observe_orderbook(market_state: Any, leg_start: int, to_ts: int) -> tuple[str | None, str]:
    state = market_state if isinstance(market_state, dict) else {}
    sizes: list[float] = []
    for trade in _as_list(state.get("trades")):
        if not isinstance(trade, dict):
            continue
        ts = _ts_epoch(_first(trade, "created_time", "ts", "timestamp", "time"))
        raw_size = _first(trade, "count", "size", "amount", "quantity", "contracts")
        size = _to_float(raw_size) if raw_size is not None else 0.0
        if ts is None or size <= 0 or not (leg_start <= ts <= to_ts + 60):
            continue
        sizes.append(size)
    if sizes:
        total = sum(sizes)
        biggest = max(sizes)
        share = biggest / total if total else 0.0
        note = f"{len(sizes)} trade(s) in the leg, largest {biggest:.0f} of {total:.0f} contracts ({share:.0%})"
        if len(sizes) <= MOVE_SINGLE_FILL_MAX_TRADES or share >= MOVE_SINGLE_FILL_SHARE:
            return "orderbook=single_fill", note
        return "orderbook=many_fills", note
    book = state.get("book")
    outcomes = book.get("outcomes") if isinstance(book, dict) else book
    primary = next((o for o in _as_list(outcomes) if isinstance(o, dict)), None)
    if primary is None:
        return None, "no order book or trades supplied (market_state)"
    spread = primary.get("spread")
    depth = 0.0
    for side in ("bids", "asks"):
        for level in _as_list(primary.get(side))[:3]:
            if isinstance(level, dict):
                raw = _first(level, "size", "quantity", "amount")
                depth += _to_float(raw) if raw is not None else 0.0
    if spread is not None and _to_float(spread) >= MOVE_WIDE_SPREAD:
        return "orderbook=wide_spread", f"best bid/ask spread {_to_float(spread):.3f}"
    if depth >= MOVE_DEEP_BOOK_CONTRACTS:
        return "orderbook=deep", f"top-3 depth {depth:.0f} contracts, spread {spread}"
    return None, f"book neither wide nor deep (spread {spread}, top-3 depth {depth:.0f}) and no trades in the leg"


def _observe_bookmaker(series: dict[str, dict[str, Any]], cache_id: str, threshold: float,
                       window_start: int, to_ts: int, leg_start: int) -> tuple[str | None, str]:
    hits: list[tuple[int, str, int]] = []
    flat: list[str] = []
    for cid, entry in series.items():
        if cid == cache_id or entry["source"] not in BOOKMAKER_SOURCES:
            continue
        moved = _series_move(entry["points"], window_start, to_ts, threshold)
        if moved is None:
            continue
        if moved["moved"]:
            hits.append((moved["first_change_ts"], cid, moved["delta_bps"]))
        else:
            flat.append(cid)
    if hits:
        hits.sort()
        ts, cid, bps = hits[0]
        lead_min = (leg_start - ts) / 60.0
        if ts <= leg_start:
            return "bookmaker=moved_first", f"{cid} moved {bps:+d} bps {lead_min:.0f} min before the venue leg"
        return "bookmaker=moved_after", f"{cid} moved {bps:+d} bps {-lead_min:.0f} min after the venue leg started"
    if flat:
        return "bookmaker=flat", f"{len(flat)} bookmaker line(s) on this event stayed within {int(threshold * 10000)} bps"
    return None, "no bookmaker line for this event in the snapshot store"


def _observe_sibling(series: dict[str, dict[str, Any]], cache_id: str, threshold: float,
                     window_start: int, to_ts: int) -> tuple[str | None, str]:
    moved: list[tuple[str, int]] = []
    flat: list[str] = []
    for cid, entry in series.items():
        if cid == cache_id or entry["source"] in BOOKMAKER_SOURCES:
            continue
        result = _series_move(entry["points"], window_start, to_ts, threshold)
        if result is None:
            continue
        if result["moved"] or result["swing_bps"] >= threshold * 10000:
            moved.append((cid, result["delta_bps"]))
        else:
            flat.append(cid)
    if moved:
        moved.sort(key=lambda item: -abs(item[1]))
        cid, bps = moved[0]
        more = f" (+{len(moved) - 1} more)" if len(moved) > 1 else ""
        return "sibling=moved", f"{cid} moved {bps:+d} bps in the window{more}"
    if flat:
        return "sibling=flat", f"{len(flat)} sibling market(s) stayed within {int(threshold * 10000)} bps"
    return None, "no sibling market snapshots for this event/teams in the window"


def _observe_dispute(cached: Any, market_state: Any) -> tuple[str | None, str]:
    records = [cached]
    if isinstance(market_state, dict):
        records.append(market_state.get("market"))
    seen_status = False
    for record in records:
        if not isinstance(record, dict):
            continue
        for key in _DISPUTE_KEYS:
            value = record.get(key)
            if value is None or value == "":
                continue
            if value is True and key in ("dispute", "disputed", "flagged"):
                return "dispute=open", f"{key}=true on the market record"
            text = _lower(json.dumps(value, default=str)) if isinstance(value, (dict, list)) else _lower(value)
            if not text:
                continue
            seen_status = True
            if "disput" in text or "challeng" in text:
                return "dispute=open", f"{key}={_text(value)[:60]}"
    if seen_status:
        return "dispute=none", "no dispute flag on the market record"
    return None, "market record carries no status/resolution fields"


def _observe_news(research: Any, research_sources: Any, research_ran: bool) -> tuple[str | None, str]:
    text = _text(research).strip()
    sources = [s for s in _as_list(research_sources) if s]
    if not research_ran and not text and not sources:
        return None, "web search not run (value-of-information gate)"
    low = text.lower()
    hits = sorted({kw for kw in MOVE_NEWS_KEYWORDS if kw in low})
    if hits and (sources or len(low) >= 80):
        return "news=found", f"grounded search mentions {', '.join(hits[:4])} ({len(sources)} source(s))"
    return "news=not_found", f"grounded search returned nothing event-specific ({len(sources)} source(s))"


def _move_priors(profile: dict[str, Any] | None) -> tuple[dict[str, float], str]:
    """Catalog priors for a competition: the registry's `move_priors` overrides, renormalised to 1."""
    priors = {h["cause"]: float(h["prior"]) for h in MOVE_HYPOTHESES}
    overrides = (profile or {}).get("move_priors") if isinstance(profile, dict) else None
    if not isinstance(overrides, dict) or not overrides:
        return priors, "default"
    for cause, value in overrides.items():
        if cause in priors:
            try:
                priors[cause] = max(0.0, float(value))
            except (TypeError, ValueError):
                continue
    total = sum(priors.values()) or 1.0
    return {cause: round(value / total, 4) for cause, value in priors.items()}, "competition"


def _move_update(evidence: list[tuple[str, str]], priors: dict[str, float] | None = None) -> list[dict[str, Any]]:
    """posterior ∝ prior · Π P(evidence | cause); hypotheses sorted by posterior."""
    weights = dict(priors) if priors else {h["cause"]: float(h["prior"]) for h in MOVE_HYPOTHESES}
    for label, _note in evidence:
        row = MOVE_LIKELIHOOD.get(label)
        if not row:
            continue
        for cause in weights:
            weights[cause] *= row[cause]
    total = sum(weights.values()) or 1.0
    base = dict(priors) if priors else {h["cause"]: float(h["prior"]) for h in MOVE_HYPOTHESES}
    ranked = [{
        "cause": h["cause"], "p": round(weights[h["cause"]] / total, 3), "prior": base[h["cause"]],
        "label": h["label"], "implication": h["implication"], "next_check": h["next_check"],
    } for h in MOVE_HYPOTHESES]
    ranked.sort(key=lambda item: -item["p"])
    return ranked


def _move_summary(ranked: list[dict[str, Any]], evidence: list[tuple[str, str]], undecided: bool, confidence: str) -> str:
    """One deterministic sentence -- the fallback when the narrating prompt is skipped or unavailable."""
    top, runner = ranked[0], ranked[1]
    pct = int(round(top["p"] * 100))
    labels = [label for label, _ in evidence]
    because = ("on " + ", ".join(labels)) if labels else "on priors alone (no cheap evidence was observable)"
    head = ("Undecided: leading cause %s (%s%%, %s confidence) %s." if undecided
            else "Most likely %s (%s%%, %s confidence) %s.") % (top["cause"], pct, confidence, because)
    return f"{head} Runner-up {runner['cause']} ({int(round(runner['p'] * 100))}%). Next: {top['next_check']}"


def explain_move_belief(request_data: dict[str, Any]) -> dict[str, Any]:
    """Belief over the causes of a detected price move (OG Edge, fatia 2).

    Params:
      - market_id: cache id of the moved market ("kalshi:<ticker>" | "polymarket:<id>")
      - cached: the cached WorldCupMarket record (status/liquidity/event_urn)
      - move: detect_price_move output (moved, direction, from/to ts, low/high)
      - history: venue price points [{ts, price, volume?}] over the full lookback
      - snapshots: worldcup:market-snapshot rows for the same event/teams in the window
      - market_state: normalize_market_state output (book, trades) -- optional
      - min_move_bps, window_hours: the move detector's thresholds
      - research, research_sources, research_ran: the grounded web search, when it ran

    Cheap evidence updates the prior over MOVE_HYPOTHESES; `needs_web_search`
    is the value-of-information gate (top cause < 0.5 or news_or_injury >= 0.25
    and the search has not run). Recomputed from scratch on every call, so the
    post-search call simply re-reads everything plus the research.
    """
    params = _params(request_data)
    move = params.get("move") if isinstance(params.get("move"), dict) else {}
    cached = params.get("cached") if isinstance(params.get("cached"), dict) else {}
    market_id = _text(params.get("market_id")) or _text(cached.get("cache_id") or cached.get("id"))
    try:
        min_move_bps = int(params.get("min_move_bps") or move.get("min_move_bps") or 200)
    except (TypeError, ValueError):
        min_move_bps = 200
    window_hours = params.get("window_hours")
    research_ran = bool(params.get("research_ran")) or bool(_text(params.get("research")).strip())
    profile = competition_profile(params.get("competition") or cached.get("competition") or cached.get("competition_urn"))
    priors, priors_source = _move_priors(profile)

    belief: dict[str, Any] = {
        "version": MOVE_BELIEF_VERSION,
        "market_id": market_id,
        "competition": profile["slug"],
        "priors_source": priors_source,
        "window_hours": window_hours,
        "move": {key: move.get(key) for key in ("net_move_bps", "swing_bps", "direction", "from_price", "to_price")},
        "applicable": bool(move.get("moved")),
        "hypotheses": [],
        "evidence": [],
        "evidence_detail": [],
        "unobserved": [],
        "web_search_run": research_ran,
        "warnings": [],
        "caveat": MOVE_BELIEF_CAVEAT,
    }
    if not move.get("moved"):
        belief["warnings"].append("No move above the threshold to explain; belief not computed.")
        belief.update({
            "top": None, "confidence": None, "undecided": True, "stance": "no_move",
            "needs_web_search": False, "web_search_reason": "no move to explain", "entropy_bits": None,
            "summary": "No move above the threshold; nothing to explain.",
        })
        return {"status": True, "data": belief}

    window_start, to_ts, leg_start = _move_window(move, window_hours)
    threshold = min_move_bps / 10000.0
    series = _snapshot_series(params.get("snapshots"))
    observations = [
        ("volume", _observe_volume(params.get("history"), cached, window_start, to_ts, leg_start)),
        ("orderbook", _observe_orderbook(params.get("market_state"), leg_start, to_ts)),
        ("bookmaker", _observe_bookmaker(series, market_id, threshold, window_start, to_ts, leg_start)),
        ("sibling", _observe_sibling(series, market_id, threshold, window_start, to_ts)),
        ("dispute", _observe_dispute(cached, params.get("market_state"))),
        ("news", _observe_news(params.get("research"), params.get("research_sources"), research_ran)),
    ]
    evidence: list[tuple[str, str]] = []
    for signal, (label, note) in observations:
        if label:
            evidence.append((label, note))
            belief["evidence_detail"].append({"label": label, "note": note, "likelihood": MOVE_LIKELIHOOD[label]})
        else:
            belief["unobserved"].append({"signal": signal, "reason": note})

    ranked = _move_update(evidence, priors)
    top = ranked[0]
    p_news = next(h["p"] for h in ranked if h["cause"] == "news_or_injury")
    undecided = top["p"] < MOVE_UNDECIDED_BELOW
    confidence = "high" if top["p"] >= 0.7 else ("medium" if not undecided else "low")
    news_observed = any(label.startswith("news=") for label, _ in evidence)
    needs_web_search = (not news_observed) and (undecided or p_news >= MOVE_NEWS_SEARCH_FLOOR)
    if news_observed:
        reason = "web search already run"
    elif undecided:
        reason = f"top cause {top['cause']} at {top['p']:.0%} is below {MOVE_UNDECIDED_BELOW:.0%}"
    elif needs_web_search:
        reason = f"news_or_injury still at {p_news:.0%} (>= {MOVE_NEWS_SEARCH_FLOOR:.0%})"
    else:
        reason = f"cheap evidence settled it: {top['cause']} at {top['p']:.0%}, news_or_injury at {p_news:.0%}"
    belief.update({
        "hypotheses": ranked,
        "evidence": [label for label, _ in evidence],
        "entropy_bits": _entropy_bits([h["p"] for h in ranked]),
        "top": {"cause": top["cause"], "p": top["p"]},
        "confidence": confidence,
        "undecided": undecided,
        "stance": "insufficient_evidence" if undecided else MOVE_STANCE[top["cause"]],
        "needs_web_search": needs_web_search,
        "web_search_reason": reason,
        "summary": _move_summary(ranked, evidence, undecided, confidence),
    })
    return {"status": True, "data": belief}


# -- Standings + squads ------------------------------------------------------


def _std_rows_af(af: Any) -> list[dict[str, Any]]:
    """Group tables from an api-football /standings response."""
    data = _unwrap(af)
    response = data.get("response", []) if isinstance(data, dict) else []
    groups: list[dict[str, Any]] = []
    for entry in response if isinstance(response, list) else []:
        league = entry.get("league", {}) if isinstance(entry, dict) else {}
        for table in league.get("standings", []) or []:
            if not isinstance(table, list):
                continue
            group_name = ""
            rows: list[dict[str, Any]] = []
            for r in table:
                if not isinstance(r, dict):
                    continue
                group_name = group_name or _text(r.get("group"))
                team = r.get("team", {}) if isinstance(r.get("team"), dict) else {}
                allst = r.get("all", {}) if isinstance(r.get("all"), dict) else {}
                goals = allst.get("goals", {}) if isinstance(allst.get("goals"), dict) else {}
                rows.append({
                    "rank": r.get("rank"),
                    "team_id": team.get("id"),
                    "team": _text(team.get("name")),
                    "crest": _text(team.get("logo")) or None,
                    "played": allst.get("played"),
                    "win": allst.get("win"),
                    "draw": allst.get("draw"),
                    "lose": allst.get("lose"),
                    "goals_for": goals.get("for"),
                    "goals_against": goals.get("against"),
                    "goal_diff": r.get("goalsDiff"),
                    "points": r.get("points"),
                })
            if rows:
                groups.append({"group": group_name, "table": rows})
    return groups


def _std_rows_ss(ss: Any) -> list[dict[str, Any]]:
    """Group tables from a sports-skills get_season_standings response."""
    data = _unwrap(ss)
    standings = data.get("standings", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
    groups: list[dict[str, Any]] = []
    for grp in standings if isinstance(standings, list) else []:
        if not isinstance(grp, dict):
            continue
        rows: list[dict[str, Any]] = []
        for e in grp.get("entries", []) or []:
            if not isinstance(e, dict):
                continue
            team = e.get("team", {}) if isinstance(e.get("team"), dict) else {}
            rows.append({
                "rank": _first(e, "position", "rank"),
                "team_id": team.get("id"),
                "team": _text(team.get("name")),
                "crest": _text(team.get("crest")) or None,
                "played": e.get("played"),
                "win": _first(e, "won", "win"),
                "draw": _first(e, "drawn", "draw"),
                "lose": _first(e, "lost", "lose"),
                "goals_for": _first(e, "goals_for"),
                "goals_against": _first(e, "goals_against"),
                "goal_diff": _first(e, "goal_difference", "goal_diff"),
                "points": e.get("points"),
            })
        if rows:
            groups.append({"group": _text(grp.get("name")), "table": rows})
    return groups


def normalize_standings(request_data: dict[str, Any]) -> dict[str, Any]:
    """Merge api-football and sports-skills standings into stable group tables.

    Params:
      - af: raw api-football /standings response
      - ss: raw sports-skills get_season_standings response
      - league_id, season: passthrough labels for the envelope
    """
    params = _params(request_data)
    warnings: list[str] = []
    groups = _std_rows_af(params.get("af"))
    source = "api-football"
    if not groups:
        groups = _std_rows_ss(params.get("ss"))
        source = "sports-skills" if groups else "none"
    elif params.get("ss") not in (None, "", {}, []):
        # Backfill missing crests from sports-skills by team name.
        crest_by_team = {
            _lower(row.get("team")): row.get("crest")
            for grp in _std_rows_ss(params.get("ss"))
            for row in grp.get("table", [])
            if row.get("crest")
        }
        for grp in groups:
            for row in grp["table"]:
                if not row.get("crest"):
                    row["crest"] = crest_by_team.get(_lower(row.get("team")))

    if not groups:
        warnings.append("No standings available from api-football or sports-skills.")
    for grp in groups:
        grp["table"].sort(key=lambda r: (r.get("rank") is None, r.get("rank") or 0))

    # api-football returns the WC "Ranking of third-placed teams" as an extra
    # standings table; it's not a 13th group. Split it out so group_count is the
    # real number of groups (12) and the ranking is its own field.
    third_place = next((g for g in groups if "third" in _lower(g.get("group"))), None)
    if third_place is None:
        # Some API-Football responses label the third-place ranking "Group Stage".
        # Recognize it by exact membership in the other groups' rank-3 teams,
        # never by position, table size alone, or a hard-coded group count.
        for candidate in groups:
            if _lower(candidate.get("group")) != "group stage":
                continue
            candidate_ids = [_text(row.get("team_id")) for row in candidate["table"]]
            other_thirds = {
                _text(row.get("team_id")) for group in groups if group is not candidate
                for row in group["table"] if _text(row.get("rank")) == "3" and row.get("team_id") is not None
            }
            if (len(candidate_ids) > 1 and all(candidate_ids)
                    and len(set(candidate_ids)) == len(candidate_ids)
                    and set(candidate_ids) == other_thirds):
                third_place = candidate
                break
    real_groups = [g for g in groups if "third" not in _lower(g.get("group")) and g is not third_place]

    return {
        "status": True,
        "data": {
            "source": source,
            "season": params.get("season"),
            "league_id": _text(params.get("league_id")) or None,
            "group_count": len(real_groups),
            "groups": real_groups,
            "third_place_ranking": (third_place or {}).get("table", []),
            "warnings": warnings,
        },
    }


def _squad_team_af(af: Any) -> dict[str, Any]:
    data = _unwrap(af)
    response = data.get("response", []) if isinstance(data, dict) else data
    if response and isinstance(response[0], dict):
        team = response[0].get("team", {})
        return team if isinstance(team, dict) else {}
    return {}


def _squad_players_af(af: Any) -> list[dict[str, Any]]:
    data = _unwrap(af)
    response = data.get("response", []) if isinstance(data, dict) else data
    players: list[dict[str, Any]] = []
    for entry in response if isinstance(response, list) else []:
        if not isinstance(entry, dict):
            continue
        for p in entry.get("players", []) or []:
            if not isinstance(p, dict):
                continue
            players.append({
                "id": p.get("id"),
                "name": _text(p.get("name")),
                "number": p.get("number"),
                "position": _text(p.get("position")),
                "age": p.get("age"),
                "photo": _text(p.get("photo")) or None,
            })
    return players


def _squad_team_ss(ss: Any) -> dict[str, Any]:
    data = _unwrap(ss)
    team = data.get("team") if isinstance(data, dict) else None
    return team if isinstance(team, dict) else {}


def _squad_players_ss(ss: Any) -> list[dict[str, Any]]:
    """Roster from a sports-skills get_team_profile response (full pool)."""
    data = _unwrap(ss)
    roster = data.get("players") if isinstance(data, dict) else None
    players: list[dict[str, Any]] = []
    for p in roster if isinstance(roster, list) else []:
        if not isinstance(p, dict):
            continue
        players.append({
            "id": _first(p, "id", "espn_athlete_id"),
            "name": _text(_first(p, "name", "full_name", "display_name")),
            "number": _first(p, "shirt_number", "number", "jersey"),
            "position": _text(_first(p, "position", "pos")),
            "age": _first(p, "age"),
            "photo": _text(_first(p, "photo", "headshot")) or None,
        })
    return players


def normalize_squads(request_data: dict[str, Any]) -> dict[str, Any]:
    """Merge api-football and sports-skills squads.

    Params per side ("home"/"away"):
      - {side}_af: raw api-football /players/squads response
      - {side}_ss: raw sports-skills get_team_profile response
      - {side}_team_id, {side}_team: resolved labels (optional; backfilled)
    """
    params = _params(request_data)
    teams: list[dict[str, Any]] = []
    warnings: list[str] = []
    for side in ("home", "away"):
        af = params.get(f"{side}_af")
        ss = params.get(f"{side}_ss")
        if af in (None, "", {}, []) and ss in (None, "", {}, []):
            continue
        players = _squad_players_af(af)
        source = "api-football" if players else "none"
        if not players:
            players = _squad_players_ss(ss)
            source = "sports-skills" if players else "none"
        team_id = params.get(f"{side}_team_id")
        team_name = _text(params.get(f"{side}_team"))
        if not team_id or not team_name:
            ident = _squad_team_af(af) or _squad_team_ss(ss)
            team_id = team_id or ident.get("id")
            team_name = team_name or _text(ident.get("name"))
        if not players:
            warnings.append(f"No squad returned for {team_name or team_id or side}.")
        teams.append({
            "side": side,
            "team_id": team_id,
            "team": team_name,
            "source": source,
            "count": len(players),
            "players": players,
        })
    if not teams:
        warnings.append("No squad payloads provided.")
    return {"status": True, "data": {"teams": teams, "warnings": warnings}}


def _document_value(document: Any) -> tuple[dict[str, Any], str | None]:
    """Return a document value and its original source timestamp."""
    if not isinstance(document, dict):
        return {}, None
    value = document.get("value") if isinstance(document.get("value"), dict) else document
    timestamp = _text(document.get("date")) or _text(value.get("source_timestamp")) or None
    return value, timestamp


def _has_entity_type(value: dict[str, Any], entity_type: str) -> bool:
    types = value.get("@type") or []
    if isinstance(types, str):
        types = [types]
    return entity_type in types


def build_archived_tournament_squads(request_data: dict[str, Any]) -> dict[str, Any]:
    """Join persisted World Cup player identities to both fixture team identities."""
    params = _params(request_data)
    team_documents = _as_list(params.get("team_documents"))
    player_documents = _as_list(params.get("player_documents"))
    teams_by_urn: dict[str, tuple[dict[str, Any], str | None]] = {}
    teams_by_name: dict[str, tuple[dict[str, Any], str | None]] = {}
    for document in team_documents:
        value, timestamp = _document_value(document)
        if (
            not value
            or value.get("machina_competition_slug") != "world-cup-2026"
            or not _has_entity_type(value, "sport:Team")
        ):
            continue
        urn = _text(_first(value, "@id", "_id", "id"))
        if urn:
            teams_by_urn[urn] = (value, timestamp)
        name = _slugify(value.get("name"))
        if name:
            teams_by_name[name] = (value, timestamp)

    players_by_team: dict[str, list[dict[str, Any]]] = {}
    for document in player_documents:
        value, timestamp = _document_value(document)
        if (
            not value
            or value.get("machina_competition_slug") != "world-cup-2026"
            or not _has_entity_type(value, "sport:Player")
        ):
            continue
        team = value.get("team") if isinstance(value.get("team"), dict) else {}
        team_urn = _text(team.get("@id"))
        if not team_urn:
            continue
        players_by_team.setdefault(team_urn, []).append({
            "player_urn": _text(_first(value, "@id", "_id", "id")) or None,
            "name": _text(value.get("name")) or None,
            "birth_date": _text(value.get("birth_date")) or None,
            "nationality": _text(value.get("nationality")) or None,
            "position": _text(
                value.get("tournament_position")
                or value.get("provider_position")
                or value.get("position")
            ) or None,
            "provider_ids": dict(value.get("provider_ids") or {}),
            "source_timestamp": timestamp,
        })

    teams: list[dict[str, Any]] = []
    warnings: list[str] = []
    for side in ("home", "away"):
        requested_urn = _text(params.get(f"{side}_team_urn"))
        requested_name = _text(params.get(f"{side}_team"))
        identity_and_time = teams_by_urn.get(requested_urn)
        if identity_and_time is None and requested_name:
            identity_and_time = teams_by_name.get(_slugify(requested_name))
        identity, team_timestamp = identity_and_time or ({}, None)
        team_urn = _text(_first(identity, "@id", "_id", "id")) or requested_urn
        team_name = _text(identity.get("name")) or requested_name
        players = sorted(players_by_team.get(team_urn, []), key=lambda player: (_text(player.get("name")), _text(player.get("player_urn"))))
        if not team_urn and not team_name:
            warnings.append(f"No {side} team identity was resolved.")
            continue
        if not identity:
            warnings.append(f"No persisted tournament team identity matched {team_name or team_urn}.")
        if not players:
            warnings.append(
                f"No persisted World Cup 2026 player identities matched {team_name or team_urn}; "
                "this archive does not prove an empty registered squad."
            )
        teams.append({
            "side": side,
            "team_urn": team_urn or None,
            "team": team_name or None,
            "team_identity": {
                "team_urn": team_urn or None,
                "name": team_name or None,
                "provider_ids": dict(identity.get("provider_ids") or {}),
                "source_timestamp": team_timestamp,
            },
            "count": len(players),
            "players": players,
            "source": "worldcup:identity-crosswalk",
        })

    return {
        "status": True,
        "data": {
            "snapshot_type": "archived_tournament_identity_snapshot",
            "evidence_status": "partial",
            "competition": "FIFA World Cup 2026",
            "teams": teams,
            "warnings": warnings + [
                "Persisted tournament identities are evidence of the archived player pool, "
                "not proof of a complete official FIFA squad registration."
            ],
        },
    }


def _injuries_items(af: Any) -> list[dict[str, Any]]:
    """Injury rows from an api-football /injuries response (body or list)."""
    data = _unwrap(af)
    if isinstance(data, dict):
        resp = data.get("response")
        return resp if isinstance(resp, list) else []
    return data if isinstance(data, list) else []


def normalize_injuries(request_data: dict[str, Any]) -> dict[str, Any]:
    """Per-team injuries/suspensions, filtered to one fixture and its teams.

    api-football /injuries returns rows of the shape
    {player:{id,name,photo,type,reason}, team:{id,name}, fixture:{id,date,timestamp}}.
    The fixture filter protects archived results from a league-wide response where
    the same player can have a different reason on a later fixture.

    Params:
      - af: api-football /injuries response (fixture-scoped; body or list)
      - fixture_id: resolved API-Football fixture id
      - home_team_id, away_team_id, home_team, away_team
    """
    params = _params(request_data)
    items = _injuries_items(params.get("af"))
    fixture_id = _text(params.get("fixture_id"))
    fixture_filter_warning = None
    if fixture_id:
        unfiltered_count = len(items)
        items = [
            item for item in items
            if isinstance(item, dict)
            and _text((item.get("fixture") or {}).get("id")) == fixture_id
        ]
        if unfiltered_count and not items:
            fixture_filter_warning = (
                f"Provider returned {unfiltered_count} injury rows, but none matched fixture {fixture_id}; "
                "coverage is unavailable rather than verified empty."
            )
    teams: list[dict[str, Any]] = []
    warnings: list[str] = [fixture_filter_warning] if fixture_filter_warning else []
    for side in ("home", "away"):
        tid = params.get(f"{side}_team_id")
        tname = _text(params.get(f"{side}_team"))
        if tid in (None, "") and not tname:
            continue
        by_player: dict[Any, dict[str, Any]] = {}
        for it in items:
            if not isinstance(it, dict):
                continue
            team = it.get("team", {}) if isinstance(it.get("team"), dict) else {}
            team_id_matches = tid not in (None, "") and str(team.get("id")) == str(tid)
            team_name_matches = bool(tname) and _slugify(team.get("name")) == _slugify(tname)
            if not (team_id_matches or team_name_matches):
                continue
            player = it.get("player", {}) if isinstance(it.get("player"), dict) else {}
            fixture = it.get("fixture", {}) if isinstance(it.get("fixture"), dict) else {}
            entry = {
                "name": _text(player.get("name")),
                "player_id": player.get("id"),
                "photo": _text(player.get("photo")) or None,
                "type": _text(player.get("type")),
                "reason": _text(player.get("reason")),
                "fixture_id": fixture.get("id"),
                "fixture_date": _text(fixture.get("date")) or None,
            }
            key = player.get("id") if player.get("id") is not None else _lower(entry["name"])
            ts = _to_float(fixture.get("timestamp"))
            prev = by_player.get(key)
            if prev is None or ts >= prev["_ts"]:
                entry["_ts"] = ts
                by_player[key] = entry
        missing = [{k: v for k, v in e.items() if k != "_ts"} for e in by_player.values()]
        teams.append({
            "side": side,
            "team_id": tid,
            "team": tname,
            "source": "api-football",
            "count": len(missing),
            "missing": missing,
        })
    if not teams:
        warnings.append("No team identifiers provided; cannot resolve injuries.")
    elif not any(t["count"] for t in teams):
        warnings.append(
            "No injuries/suspensions were present in the fixture-scoped archived provider response; "
            "this does not prove complete historical absence coverage."
        )
    return {"status": True, "data": {"source": "api-football", "teams": teams, "warnings": warnings}}


def normalize_schedule(request_data: dict[str, Any]) -> dict[str, Any]:
    """Shape cached worldcup:event docs into a fixture-list (schedule) view.

    Serves our own normalized/IPTC-derived event data from the same-pod cache —
    not a raw upstream proxy. Filters by date range (YYYY-MM-DD, inclusive),
    team-name substring, opponent-name substring, and status.

    Params:
      - events: list of worldcup:event doc values
      - date_from, date_to, team, opponent, status, limit, offset
      - event: free-text fixture label ("Brazil vs Morocco"); parsed into
        team/opponent when those are not supplied
    `team` + `opponent` together pin a single fixture (both names must appear
    among the competitors), which is how callers resolve "X vs Y" to an event_urn.
    """
    params = _params(request_data)
    events = _as_list(params.get("events"))
    team = _lower(params.get("team"))
    opponent = _lower(params.get("opponent"))
    event_text = _lower(params.get("event"))
    if event_text and not (team or opponent):
        for sep in (" vs. ", " vs ", " v ", " x ", " - ", " – ", " — "):
            if sep in event_text:
                team, opponent = (s.strip() for s in event_text.split(sep, 1))
                break
        else:
            team = event_text.strip()
    status = _lower(params.get("status"))
    date_from = _text(params.get("date_from"))[:10]
    date_to = _text(params.get("date_to"))[:10]
    try:
        limit = max(1, min(int(params.get("limit") or 104), 500))
    except (TypeError, ValueError):
        limit = 104
    try:
        offset = max(0, int(params.get("offset") or 0))
    except (TypeError, ValueError):
        offset = 0

    out: list[dict[str, Any]] = []
    for ev in events:
        if not isinstance(ev, dict):
            continue
        start = _text(_first(ev, "start_date", "schema:startDate"))
        start_day = start[:10]
        st = _lower(_first(ev, "status", "sport:status"))
        competitors = ev.get("teams") or ev.get("sport:competitors") or []
        names = [_text(t.get("name")) for t in competitors if isinstance(t, dict)]

        if status and status != st:
            continue
        if team and not any(team in _lower(n) for n in names):
            continue
        if opponent and not any(opponent in _lower(n) for n in names):
            continue
        if date_from and start_day and start_day < date_from:
            continue
        if date_to and start_day and start_day > date_to:
            continue

        venue = ev.get("venue") if isinstance(ev.get("venue"), dict) else (
            ev.get("sport:venue") if isinstance(ev.get("sport:venue"), dict) else {})
        competition = ev.get("sport:competition") if isinstance(ev.get("sport:competition"), dict) else {}
        # Score: prefer the live_score block, then a plain score object; keep only
        # the home/away/elapsed fields that are actually present (null otherwise).
        score_src = ev.get("live_score") if isinstance(ev.get("live_score"), dict) else (
            ev.get("score") if isinstance(ev.get("score"), dict) else None)
        score: dict[str, Any] | None = None
        if score_src is not None:
            score = {k: score_src[k] for k in ("home", "away", "elapsed") if score_src.get(k) is not None}
            score = score or None
        # Round/stage: accept the top-level round/stage/competition_stage or the
        # IPTC sport:round (string or {name|label} dict); resolve one label and
        # expose it as both round and stage (null when the doc predates this).
        round_raw = _first(ev, "round", "stage", "competition_stage", "sport:round")
        if isinstance(round_raw, dict):
            round_raw = _first(round_raw, "name", "label")
        round_label = _text(round_raw) or None
        out.append({
            "event_urn": _first(ev, "_id", "id", "event_urn"),
            "name": _text(ev.get("name")),
            "start_date": start,
            "status": st,
            "competition": _text(ev.get("competition")) or _text(competition.get("name")) or "World Cup",
            "score": score,
            "round": round_label,
            "stage": round_label,
            "teams": [
                {
                    "team_urn": _text(t.get("@id")) or None,
                    "name": _text(t.get("name")),
                    "qualifier": _text(t.get("sport:qualifier")),
                    "crest": _text(_first(t, "schema:logo", "crest")) or None,
                }
                for t in competitors if isinstance(t, dict)
            ],
            "venue": _text(venue.get("name")) or None,
            "fixture_id": (ev.get("provider_ids") or {}).get("api_football"),
        })

    out.sort(key=lambda e: (e.get("start_date") or "", e.get("event_urn") or ""))
    total_count = len(out)
    out = out[offset:offset + limit]
    warnings = [] if out else ["No events matched the schedule filters."]
    return {"status": True, "data": {
        "events": out,
        "count": len(out),
        "total_count": total_count,
        "offset": offset,
        "limit": limit,
        "has_more": offset + len(out) < total_count,
        "truncated": offset + len(out) < total_count,
        "warnings": warnings,
    }}


def resolve_archived_fixture(request_data: dict[str, Any]) -> dict[str, Any]:
    """Resolve one archived fixture without silently selecting an ambiguous match."""
    params = _params(request_data)
    events = []
    source_timestamps: dict[tuple[str, str], str | None] = {}
    for document in _as_list(params.get("events")):
        value, timestamp = _document_value(document)
        if value:
            events.append(value)
            ids = value.get("provider_ids") if isinstance(value.get("provider_ids"), dict) else {}
            source_timestamps[
                (_text(_first(value, "_id", "@id", "id", "event_urn")), _text(ids.get("api_football")))
            ] = timestamp

    event_urn = _text(params.get("event_urn"))
    provider_event_id = _text(params.get("provider_event_id") or params.get("fixture_id"))
    event_text = _text(params.get("event"))
    team = _text(params.get("team"))
    opponent = _text(params.get("opponent"))
    date = _text(params.get("date"))[:10]
    supplied = any((event_urn, provider_event_id, event_text, team, opponent, date))
    if not supplied:
        return {"status": True, "data": {
            "event": {}, "event_urn": "", "provider_event_id": "", "resolved_fixture": {},
            "candidates": [], "sources": [],
            "warnings": ["No fixture identifier supplied; pass event_urn, provider_event_id, event, or team/opponent/date."],
        }}

    event_teams = []
    if event_text:
        lowered = _lower(event_text)
        for separator in (" vs. ", " vs ", " v ", " x ", " - ", " – ", " — "):
            if separator in lowered:
                event_teams = [part.strip() for part in lowered.split(separator, 1)]
                break
        else:
            event_teams = [event_text]

    matches: list[dict[str, Any]] = []
    for value in events:
        candidate_urn = _text(_first(value, "_id", "@id", "id", "event_urn"))
        ids = value.get("provider_ids") if isinstance(value.get("provider_ids"), dict) else {}
        candidate_provider_id = _text(ids.get("api_football"))
        if event_urn and candidate_urn != event_urn:
            continue
        if provider_event_id and candidate_provider_id != provider_event_id:
            continue
        competitors = value.get("sport:competitors") or value.get("teams") or []
        names = {_canonical_team_slug(item.get("name")) for item in competitors if isinstance(item, dict)}
        # A player team is an additional constraint, not a replacement for the
        # fixture pair supplied in event text.
        if event_teams and not all(_canonical_team_slug(name) in names for name in event_teams):
            continue
        if team and _canonical_team_slug(team) not in names:
            continue
        if opponent and _canonical_team_slug(opponent) not in names:
            continue
        start = _text(_first(value, "schema:startDate", "start_date"))
        if date and start[:10] != date:
            continue
        matches.append(value)

    shaped = normalize_schedule({"params": {"events": matches, "limit": 25}})["data"]["events"]
    if len(matches) == 1:
        resolved = matches[0]
        resolved_urn = _text(_first(resolved, "_id", "@id", "id", "event_urn"))
        ids = resolved.get("provider_ids") if isinstance(resolved.get("provider_ids"), dict) else {}
        source_timestamp = source_timestamps.get((resolved_urn, _text(ids.get("api_football"))))
        sources = [{
            "source": "worldcup:event",
            "event_urn": resolved_urn,
            "provider_ids": dict(ids),
            "start_date": _text(_first(resolved, "schema:startDate", "start_date")) or None,
            "source_timestamp": source_timestamp,
        }]
        return {"status": True, "data": {
            "event": resolved,
            "event_urn": resolved_urn,
            "provider_event_id": _text(ids.get("api_football")),
            "resolved_fixture": shaped[0] if shaped else {},
            "candidates": shaped,
            "sources": sources,
            "snapshot_as_of": source_timestamp,
            "warnings": [],
        }}

    if len(matches) > 1:
        warning = "Fixture input is ambiguous; add opponent/date or use one candidate event_urn."
    else:
        warning = "No archived World Cup 2026 fixture matched the supplied identifiers."
    return {"status": True, "data": {
        "event": {}, "event_urn": "", "provider_event_id": "", "resolved_fixture": {},
        "candidates": shaped, "sources": [], "snapshot_as_of": None, "warnings": [warning],
    }}


def resolve_player(request_data: dict[str, Any]) -> dict[str, Any]:
    """Resolve a player name (+ optional team) to identity-crosswalk candidates.

    Matching is slug-based (accent/case-insensitive): every token of the query
    must appear in the player's slugified display name. Exact slug matches rank
    first, then shorter names (fewer extra characters).

    Params:
      - players: worldcup:identity-crosswalk doc values (player docs)
      - player: player-name text (required)
      - team: optional team-name/nationality substring filter
      - limit: max candidates (default 5)
    """
    params = _params(request_data)
    requested_urn = _text(params.get("player_urn"))
    query = _slugify(params.get("player"))
    team = _lower(params.get("team"))
    try:
        limit = max(1, min(int(params.get("limit") or 5), 25))
    except (TypeError, ValueError):
        limit = 5
    if not query and not requested_urn:
        return {"status": True, "data": {"player": {}, "candidates": [],
                                         "warnings": ["No player name supplied."]}}

    tokens = [t for t in query.split("-") if t]
    ranked: list[tuple] = []
    for doc in _as_list(params.get("players")):
        if not isinstance(doc, dict):
            continue
        types = doc.get("@type") or []
        if types and "sport:Player" not in types:
            continue
        document_urn = _text(_first(doc, "_id", "@id", "id"))
        if requested_urn and document_urn != requested_urn:
            continue
        name_slug = _slugify(doc.get("name"))
        if not name_slug:
            continue
        team_doc = doc.get("team") if isinstance(doc.get("team"), dict) else {}
        if team and _canonical_team_slug(team) not in {
            _canonical_team_slug(team_doc.get("name")),
            _canonical_team_slug(doc.get("nationality")),
        }:
            continue
        if not requested_urn and not all(t in name_slug for t in tokens):
            continue
        ranked.append((name_slug != query, len(name_slug) - len(query), {
            "player_urn": document_urn,
            "name": _text(doc.get("name")),
            "team": _text(team_doc.get("name")) or None,
            "team_urn": _text(team_doc.get("@id")) or None,
            "position": _text(doc.get("position")) or None,
            "nationality": _text(doc.get("nationality")) or None,
            "provider_ids": dict(doc.get("provider_ids") or {}),
        }))

    ranked.sort(key=lambda r: (r[0], r[1], r[2]["name"]))
    candidates = [r[2] for r in ranked[:limit]]
    exact_candidates = [candidate for rank_exact, _, candidate in ranked if not rank_exact]
    selected = exact_candidates[0] if len(exact_candidates) == 1 else (
        candidates[0] if len(candidates) == 1 else {}
    )
    if len(candidates) > 1 and not selected:
        warnings = ["Player input is ambiguous; add a team or use one candidate player_urn."]
    else:
        warnings = [] if candidates else [
        f"No crosswalk player matched '{_text(params.get('player'))}'"
        + (f" for team '{_text(params.get('team'))}'" if team else "")
        + " -- check spelling or run worldcup-sync-player-crosswalk."]
    return {"status": True, "data": {"player": selected,
                                      "candidates": candidates, "warnings": warnings}}


def build_tournament_player_overview(request_data: dict[str, Any]) -> dict[str, Any]:
    """Expose only persisted World Cup squad identity facts for a spotlight."""
    params = _params(request_data)
    player = params.get("player") if isinstance(params.get("player"), dict) else {}
    team = player.get("team") if isinstance(player.get("team"), dict) else {}
    position = _text(
        player.get("provider_position")
        or player.get("tournament_position")
        or player.get("squad_position")
        or player.get("position")
    ) or None
    official = params.get("official_fifa_performance") if isinstance(params.get("official_fifa_performance"), dict) else {}
    official_available = official.get("status") == "available" and official.get("source") == "fifa.com"
    source_snapshot = official.get("source_snapshot") if isinstance(official.get("source_snapshot"), dict) else {}
    performance_context = {
        "status": "available" if official_available else "not_published",
        "source": "fifa.com",
        "scores": dict(official.get("scores") or {}) if official_available else {},
        "classification": dict(official.get("classification") or {}) if official_available else {},
        "source_snapshot": {
            key: source_snapshot.get(key)
            for key in ("url", "messageTimeUtc", "sha256")
            if source_snapshot.get(key) not in (None, "")
        },
    }
    sources = ([{
        "source": "fifa.com",
        "url": source_snapshot.get("url"),
        "messageTimeUtc": source_snapshot.get("messageTimeUtc"),
        "sha256": source_snapshot.get("sha256"),
    }] if official_available else [])
    overview = {
        "player_urn": _text(_first(player, "_id", "@id", "id")) or None,
        "name": _text(player.get("name")) or None,
        "team": {"@id": _text(team.get("@id")) or None, "name": _text(team.get("name")) or None},
        "position": position,
        "nationality": _text(player.get("nationality")) or None,
        "birth_date": _text(player.get("birth_date")) or None,
        "provider_ids": dict(player.get("provider_ids") or {}),
        "competition": "FIFA World Cup 2026",
        "scope": "tournament_squad",
        "performance_context": performance_context,
        "sources": sources,
    } if player else {}
    warnings = [] if overview else ["No persisted World Cup tournament player record supplied."]
    return {"status": True, "data": {"player_overview": overview, "warnings": warnings}}


FIFA_POWER_SCORE_KEYS = ["attacking", "creativity", "defending", "in_possession", "defending_goal"]
OUTFIELD_POWER_CATEGORIES = ["attacking", "creativity", "defending"]
GOALKEEPER_POWER_CATEGORIES = ["in_possession", "defending_goal"]
FIFA_POWER_MIN_MINUTES = 20
FIFA_FINAL_POWER_RANKING_URL = "https://fdh-api.fifa.com/v1/powerranking/season/285023.json"
FIFA_PLAYER_DETAIL_URL = "https://api.fifa.com/api/v3/players/{player_id}"
FIFA_FINAL_COMPETITION_ID = 285023
FIFA_FINAL_MATCH_COUNT = 104
FIFA_FINAL_OUTFIELD_COUNT = 202
FIFA_FINAL_GOALKEEPER_COUNT = 28
FIFA_FINAL_SHA256 = "5192eeb55a3b9a957f1f3951a0c757b00da608a3bcb10a13641627fb14dc0735"
FIFA_HTTP_USER_AGENT = "MachinaSports-WorldCupIntelligence/1.0"

_FIFA_OUTFIELD_FIELDS = {
    "teamId", "teamName", "teamFlag", "playerId", "playerName", "playerPicture",
    "attackingRank", "attackingScore", "attackingRankChange", "attackingRankWithinTeam",
    "defensiveRank", "defensiveScore", "defensiveRankChange", "defensiveRankWithinTeam",
    "creativityRank", "creativityScore", "creativityRankChange", "creativityRankWithinTeam",
}
_FIFA_GOALKEEPER_FIELDS = {
    "teamId", "teamName", "teamFlag", "playerId", "playerName", "playerPicture",
    "inPossessionRank", "inPossessionScore", "inPossessionRankChange",
    "defendingTheGoalRank", "defendingTheGoalScore", "defendingTheGoalRankChange",
}
_FIFA_CATEGORY_FIELDS = {
    "outfield": (
        ("attacking", "attackingRank", "attackingScore", "attackingRankChange", "attackingRankWithinTeam"),
        ("creativity", "creativityRank", "creativityScore", "creativityRankChange", "creativityRankWithinTeam"),
        ("defending", "defensiveRank", "defensiveScore", "defensiveRankChange", "defensiveRankWithinTeam"),
    ),
    "goalkeeper": (
        ("in_possession", "inPossessionRank", "inPossessionScore", "inPossessionRankChange", None),
        ("defending_goal", "defendingTheGoalRank", "defendingTheGoalScore", "defendingTheGoalRankChange", None),
    ),
}


class _UnresolvedFifaIdentityError(ValueError):
    """Raised only when complete matching finds no canonical player."""


def _clean_percent(value: Any) -> float:
    if isinstance(value, str) and value.strip().endswith("%"):
        return _to_float(value.strip().rstrip("%")) / 100
    numeric = _to_float(value)
    return numeric / 100 if numeric > 1 else numeric


def _stat_section(stat: dict[str, Any], name: str) -> dict[str, Any]:
    section = stat.get(name)
    return section if isinstance(section, dict) else {}


def _is_goalkeeper_position(position: Any) -> bool:
    p = _lower(position).replace(".", "")
    return p in {"g", "gk", "goalkeeper", "keeper", "portero", "guardameta"}


def _score(value: float, maximum: float) -> float:
    if maximum <= 0:
        return 0.0
    return round(max(0.0, min(10.0, (value / maximum) * 10)), 2)


def _empty_scores() -> dict[str, float | None]:
    return {key: None for key in FIFA_POWER_SCORE_KEYS}


def classify_fifa_power_categories(request_data: dict[str, Any]) -> dict[str, Any]:
    """Return FIFA public Power Ranking category set for a position.

    This mirrors FIFA's public taxonomy only: outfield players have attacking,
    creativity, defending; goalkeepers have in-possession and defending-goal.
    """
    params = _params(request_data)
    position = params.get("position") or params.get("player", {}).get("position")
    is_goalkeeper = bool(params.get("is_goalkeeper")) or _is_goalkeeper_position(position)
    categories = GOALKEEPER_POWER_CATEGORIES if is_goalkeeper else OUTFIELD_POWER_CATEGORIES
    return {
        "status": True,
        "data": {
            "is_goalkeeper": is_goalkeeper,
            "categories": categories,
            "score_scale": {"min": 0, "max": 10},
            "minimum_minutes": FIFA_POWER_MIN_MINUTES,
        },
    }


def _fetch_fifa_json(
    url: str,
    timeout: float,
    attempts: int = 3,
    backoff_seconds: float = 0.25,
) -> tuple[Any, bytes]:
    bounded_timeout = max(1.0, min(float(timeout), 30.0))
    bounded_attempts = max(1, min(int(attempts), 5))
    bounded_backoff = max(0.0, min(float(backoff_seconds), 2.0))
    last_error: Exception | None = None
    for attempt in range(bounded_attempts):
        try:
            http_request = urllib_request.Request(url, headers={"User-Agent": FIFA_HTTP_USER_AGENT})
            with urllib_request.urlopen(http_request, timeout=bounded_timeout) as response:
                raw = response.read()
            return json.loads(raw), raw
        except Exception as exc:
            last_error = exc
            if attempt + 1 < bounded_attempts and bounded_backoff:
                time.sleep(min(bounded_backoff * (2 ** attempt), 2.0))
    raise RuntimeError(f"FIFA JSON fetch failed after {bounded_attempts} attempts: {url}") from last_error


def _localized_description(value: Any, locale: str = "en-GB") -> str:
    rows = value if isinstance(value, list) else []
    for row in rows:
        if isinstance(row, dict) and _text(row.get("locale") or row.get("Locale")) == locale:
            return _text(row.get("description") or row.get("Description"))
    for row in rows:
        if isinstance(row, dict):
            description = _text(row.get("description") or row.get("Description"))
            if description:
                return description
    return ""


def _fifa_team_iso(row: dict[str, Any]) -> str:
    flag_code = _text(row.get("teamFlag")).rstrip("/").rsplit("/", 1)[-1]
    for value in (flag_code, _localized_description(row.get("teamName"))):
        ascii_value = unicodedata.normalize("NFKD", _text(value)).encode("ascii", "ignore").decode("ascii")
        cleaned = re.sub(r"\s+", " ", re.sub(r"[^A-Z ]", " ", ascii_value.upper())).strip()
        mapped = _ISO3_MAP.get(cleaned) or _ISO3_MAP.get(cleaned.replace(" ", ""))
        if mapped:
            return mapped
    return "unk"


def _crosswalk_team_iso(player: dict[str, Any]) -> str:
    team = player.get("team") if isinstance(player.get("team"), dict) else {}
    team_urn = _text(team.get("@id") or team.get("id"))
    urn_iso = team_urn.rsplit(":", 1)[-1] if team_urn else ""
    # Tournament team binding is authoritative for this competition. Nationality
    # can differ from the represented team and must not override the team URN.
    for value in (urn_iso, team.get("name"), player.get("nationality")):
        iso = _to_iso3(value)
        if iso != "unk":
            return iso
    return "unk"


def _identity_names(player: dict[str, Any]) -> set[str]:
    names = {_slugify(player.get("name"))}
    aliases = player.get("aliases") or player.get("alias") or []
    if isinstance(aliases, str):
        aliases = [aliases]
    for alias in aliases if isinstance(aliases, list) else []:
        value = alias.get("name") or alias.get("description") if isinstance(alias, dict) else alias
        if _text(value):
            names.add(_slugify(value))
    return {name for name in names if name and name != "unknown"}


def _source_names(row: dict[str, Any], detail: dict[str, Any]) -> set[str]:
    values = [_localized_description(row.get("playerName"))]
    values.extend(
        _localized_description(detail.get(key))
        for key in ("Name", "Alias")
    )
    return {_slugify(value) for value in values if _text(value)}


def _unique_identity_match(
    candidates: list[dict[str, Any]], source_names: set[str], method: str,
) -> tuple[dict[str, Any] | None, str | None]:
    exact = [candidate for candidate in candidates if _identity_names(candidate) & source_names]
    if len(exact) == 1:
        return exact[0], method
    if len(exact) > 1:
        raise ValueError(f"ambiguous FIFA identity ({method}) for {sorted(source_names)}")

    if method == "birth_date_country_name":
        source_tokens = {_name_tokens(name) for name in source_names}
        token_matches = [
            candidate for candidate in candidates
            if source_tokens & {_name_tokens(name) for name in _identity_names(candidate)}
        ]
        if len(token_matches) == 1:
            return token_matches[0], f"{method}_surname_initial"
        if len(token_matches) > 1:
            raise ValueError(f"ambiguous FIFA identity ({method}_surname_initial) for {sorted(source_names)}")

    contained = [
        candidate for candidate in candidates
        if any(
            source_name in identity_name or identity_name in source_name
            for source_name in source_names
            for identity_name in _identity_names(candidate)
        )
    ]
    if len(contained) == 1:
        return contained[0], f"{method}_containment"
    if len(contained) > 1:
        raise ValueError(f"ambiguous FIFA identity ({method}_containment) for {sorted(source_names)}")
    return None, None


def _source_surname_tokens(source_names: set[str]) -> set[str]:
    """Return bounded surname tokens from FIFA display names.

    FIFA commonly publishes a short display name while the canonical squad
    crosswalk stores the player's full legal name (for example Raul Jimenez vs
    Raul Alonso Jimenez Rodriguez). Matching remains team-scoped and requires
    the FIFA first token and last token to both occur in exactly one candidate.
    """
    pairs = set()
    for name in source_names:
        tokens = tuple(token for token in name.split("-") if token)
        if len(tokens) >= 2:
            pairs.add((tokens[0], tokens[-1]))
    return pairs


def _resolve_fifa_player_identity(
    row: dict[str, Any],
    players: list[dict[str, Any]],
    detail: dict[str, Any] | None = None,
    reserved_urns: set[str] | None = None,
) -> tuple[dict[str, Any], str]:
    fifa_id = _text(row.get("playerId"))
    detail = detail if isinstance(detail, dict) else {}
    player_docs = [
        player for player in players
        if isinstance(player, dict)
        and "sport:Player" in (player.get("@type") if isinstance(player.get("@type"), list) else [])
        and player.get("machina_competition_slug") == "world-cup-2026"
        and _text(player.get("_id") or player.get("@id") or player.get("id")) not in (reserved_urns or set())
    ]

    id_matches = []
    for player in player_docs:
        provider_ids = player.get("provider_ids") if isinstance(player.get("provider_ids"), dict) else {}
        if fifa_id and fifa_id in {
            _text(provider_ids.get("fifa")),
            _text(provider_ids.get("fifa_player_id")),
            _text(provider_ids.get("fifa_id")),
        }:
            id_matches.append(player)
    if len(id_matches) == 1:
        return id_matches[0], "fifa_id"
    if len(id_matches) > 1:
        raise ValueError(f"ambiguous exact FIFA playerId {fifa_id}")

    team_iso = _fifa_team_iso(row)
    team_candidates = [player for player in player_docs if _crosswalk_team_iso(player) == team_iso]
    source_names = _source_names(row, detail)
    birth_date = _parse_birth_date(detail.get("BirthDate"))
    # The leaderboard row's represented World Cup team is authoritative. The
    # player-detail country can describe nationality rather than tournament team.
    detail_iso = team_iso if team_iso != "unk" else _to_iso3(detail.get("IdCountry"))
    if birth_date != "00000000" and detail_iso != "unk":
        dob_candidates = [
            player for player in player_docs
            if _parse_birth_date(player.get("birth_date")) == birth_date
            and _crosswalk_team_iso(player) == detail_iso
        ]
        if len(dob_candidates) == 1:
            return dob_candidates[0], "birth_date_team_unique"
        match, method = _unique_identity_match(dob_candidates, source_names, "birth_date_country_name")
        if match:
            return match, method or "birth_date_country_name"

    match, method = _unique_identity_match(team_candidates, source_names, "name_team")
    if match:
        return match, method or "name_team"
    source_pairs = _source_surname_tokens(source_names)
    expanded = [
        player for player in team_candidates
        if any(
            first in {token for identity_name in _identity_names(player) for token in identity_name.split("-") if token}
            and last in {token for identity_name in _identity_names(player) for token in identity_name.split("-") if token}
            for first, last in source_pairs
        )
    ]
    if len(expanded) == 1:
        return expanded[0], "name_team_first_surname"
    if len(expanded) > 1:
        raise ValueError(f"ambiguous FIFA identity (name_team_first_surname) for {sorted(source_names)}")
    fuzzy = []
    for player in team_candidates:
        score = max(
            (
                difflib.SequenceMatcher(None, source_name, identity_name).ratio()
                for source_name in source_names
                for identity_name in _identity_names(player)
            ),
            default=0.0,
        )
        if score >= 0.92:
            fuzzy.append((score, player))
    fuzzy.sort(key=lambda item: item[0], reverse=True)
    if len(fuzzy) == 1 or (len(fuzzy) > 1 and fuzzy[0][0] - fuzzy[1][0] >= 0.08):
        return fuzzy[0][1], "name_team_high_confidence_fuzzy"
    if fuzzy:
        raise ValueError(f"ambiguous FIFA identity (name_team_high_confidence_fuzzy) for {sorted(source_names)}")
    raise _UnresolvedFifaIdentityError(
        f"unresolved FIFA identity playerId={fifa_id} name={_localized_description(row.get('playerName'))!r} "
        f"team_iso={team_iso}"
    )


def _resolve_fifa_player_identity_without_detail(
    row: dict[str, Any], players: list[dict[str, Any]], reserved_urns: set[str] | None = None,
) -> tuple[dict[str, Any], str] | None:
    """Resolve only identities that are provably unique without a detail call."""
    player_docs = [
        player for player in players
        if isinstance(player, dict)
        and "sport:Player" in (player.get("@type") if isinstance(player.get("@type"), list) else [])
        and player.get("machina_competition_slug") == "world-cup-2026"
        and _identity_urn(player) not in (reserved_urns or set())
    ]
    resolved_by_id = _resolve_fifa_player_identity_by_id(row, player_docs)
    if resolved_by_id:
        return resolved_by_id

    source_names = _source_names(row, {})
    team_iso = _fifa_team_iso(row)
    if team_iso == "unk":
        return None
    exact_name_team = [
        player for player in player_docs
        if _crosswalk_team_iso(player) == team_iso and _identity_names(player) & source_names
    ]
    if len(exact_name_team) == 1:
        return exact_name_team[0], "name_team"
    return None


def _resolve_fifa_player_identity_by_id(
    row: dict[str, Any], players: list[dict[str, Any]],
) -> tuple[dict[str, Any], str] | None:
    fifa_id = _text(row.get("playerId"))
    id_matches = []
    for player in players:
        if (
            not isinstance(player, dict)
            or "sport:Player" not in (player.get("@type") if isinstance(player.get("@type"), list) else [])
            or player.get("machina_competition_slug") != "world-cup-2026"
        ):
            continue
        if fifa_id and fifa_id in _identity_fifa_ids(player):
            id_matches.append(player)
    if len(id_matches) == 1:
        return id_matches[0], "fifa_id"
    if len(id_matches) > 1:
        raise ValueError(f"ambiguous exact FIFA playerId {fifa_id}")
    return None


def _identity_fifa_ids(player: dict[str, Any]) -> set[str]:
    provider_ids = player.get("provider_ids") if isinstance(player.get("provider_ids"), dict) else {}
    return {
        value for value in (
            _text(provider_ids.get("fifa")),
            _text(provider_ids.get("fifa_player_id")),
            _text(provider_ids.get("fifa_id")),
        ) if value
    }


def _resolve_fifa_exact_name_team_identity(
    row: dict[str, Any], players: list[dict[str, Any]],
) -> tuple[dict[str, Any], str] | None:
    source_names = _source_names(row, {})
    team_iso = _fifa_team_iso(row)
    if team_iso == "unk":
        return None
    exact_name_team = [
        player for player in players
        if isinstance(player, dict)
        and "sport:Player" in (player.get("@type") if isinstance(player.get("@type"), list) else [])
        and player.get("machina_competition_slug") == "world-cup-2026"
        and _crosswalk_team_iso(player) == team_iso
        and _identity_names(player) & source_names
    ]
    return (exact_name_team[0], "name_team") if len(exact_name_team) == 1 else None


def _identity_urn(player: dict[str, Any]) -> str:
    return _text(player.get("_id") or player.get("@id") or player.get("id"))


def _mint_fifa_player_identity(
    row: dict[str, Any],
    detail: dict[str, Any],
    players: list[dict[str, Any]],
    source_snapshot: dict[str, Any],
) -> dict[str, Any]:
    """Mint an identity only from a complete, internally consistent FIFA detail."""
    fifa_id = _text(row.get("playerId"))
    detail_id = _text(detail.get("IdPlayer"))
    source_name = _localized_description(row.get("playerName"))
    detail_names = _source_names({}, detail)
    source_slug = _slugify(source_name)
    raw_birth_date = _text(detail.get("BirthDate"))
    birth_date = _parse_birth_date(raw_birth_date)
    try:
        complete_birth_date = bool(re.match(r"^\d{4}-\d{2}-\d{2}(?:T|$)", raw_birth_date))
        datetime.strptime(raw_birth_date[:10], "%Y-%m-%d")
    except ValueError:
        complete_birth_date = False
    team_iso = _fifa_team_iso(row)
    if (
        not fifa_id
        or detail_id != fifa_id
        or not source_name
        or source_slug not in detail_names
        or not complete_birth_date
        or team_iso == "unk"
    ):
        raise ValueError(f"incomplete FIFA player detail for playerId={fifa_id}")

    team_urns: set[str] = set()
    for player in players:
        team = player.get("team") if isinstance(player, dict) and isinstance(player.get("team"), dict) else {}
        team_urn = _text(team.get("@id") or team.get("id"))
        if team_urn and _crosswalk_team_iso(player) == team_iso:
            team_urns.add(team_urn)
    if len(team_urns) != 1:
        raise ValueError(f"ambiguous or missing canonical team for FIFA playerId={fifa_id}")
    team_urn = next(iter(team_urns))
    team_name = _localized_description(row.get("teamName"))
    urn = f"urn:machina:sport:soccer:player:{source_slug}:{birth_date}:{team_iso}"
    existing_urns = {_identity_urn(player) for player in players if isinstance(player, dict)}
    if urn in existing_urns:
        raise ValueError(f"ambiguous FIFA identity: minted URN already exists for playerId={fifa_id}")

    return {
        "metadata": {"entity_urn": urn},
        "@context": {
            "sport": "https://www.sportschema.org/ontologies/sport#",
            "schema": "https://schema.org/",
            "machina": "https://schema.machina.gg/sports#",
        },
        "@id": urn,
        "id": urn,
        "_id": urn,
        "@type": ["sport:IdentityCrosswalk", "sport:Player"],
        "name": source_name,
        "birth_date": f"{birth_date[:4]}-{birth_date[4:6]}-{birth_date[6:]}",
        "nationality": _to_iso3(detail.get("IdCountry")),
        "team": {"@id": team_urn, "name": team_name},
        "provider_ids": {"fifa": fifa_id},
        "machina_competition_slug": "world-cup-2026",
        "mapping_status": {
            "verified_ids_only": True,
            "notes": ["Minted from complete official FIFA player detail after safe tournament crosswalk resolution."],
        },
        "source_evidence": [{
            "provider": "fifa",
            "id": fifa_id,
            "detail_url": FIFA_PLAYER_DETAIL_URL.format(player_id=fifa_id),
            "leaderboard_url": source_snapshot["url"],
            "leaderboard_sha256": source_snapshot["sha256"],
            "leaderboard_message_time": source_snapshot["messageTimeUtc"],
        }],
    }


def _validate_fifa_category(row: dict[str, Any], category_fields: tuple[Any, ...]) -> dict[str, Any]:
    category, rank_key, score_key, change_key, within_key = category_fields
    rank = row.get(rank_key)
    score = row.get(score_key)
    if not isinstance(rank, int) or isinstance(rank, bool) or rank <= 0:
        raise ValueError(f"invalid positive rank {rank_key}={rank!r} for playerId={row.get('playerId')}")
    if not isinstance(score, (int, float)) or isinstance(score, bool) or not 0 <= float(score) <= 10:
        raise ValueError(f"invalid score {score_key}={score!r} for playerId={row.get('playerId')}")
    rank_change = row.get(change_key)
    if rank_change is not None and (not isinstance(rank_change, int) or isinstance(rank_change, bool)):
        raise ValueError(f"invalid rank change {change_key} for playerId={row.get('playerId')}")
    normalized = {
        "category": category,
        "rank": rank,
        "score": score,
        "rank_change": rank_change,
    }
    if within_key:
        within = row.get(within_key)
        if not isinstance(within, int) or isinstance(within, bool) or within <= 0:
            raise ValueError(f"invalid positive team rank {within_key} for playerId={row.get('playerId')}")
        normalized["rank_within_team"] = within
    return normalized


def import_final_fifa_player_power_rankings(request_data: dict[str, Any]) -> dict[str, Any]:
    """Parse FIFA's exact final leaderboard and emit an atomic document set.

    Live responses are hashed from their unmodified response bytes before the
    payload is accepted. Competition gates, exact row schemas, source counts,
    FIFA player IDs, canonical player URNs, and all score/rank values are
    validated fail-closed; no partial document set is returned on drift,
    ambiguous identity, or required detail-fetch failure. ``source_payload`` is
    a deterministic test seam and is hashed from canonical compact JSON.
    """
    params = _params(request_data)
    source_url = _text(params.get("source_url")) or FIFA_FINAL_POWER_RANKING_URL
    timeout = _to_float(params.get("timeout_seconds")) or 10.0
    fetch_attempts = int(_to_float(params.get("fetch_attempts")) or 3)
    retry_backoff = (
        _to_float(params.get("retry_backoff_seconds"))
        if "retry_backoff_seconds" in params
        else 0.25
    )
    source_payload = params.get("source_payload")
    if isinstance(source_payload, dict):
        payload = source_payload
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    else:
        payload, raw = _fetch_fifa_json(source_url, timeout, fetch_attempts, retry_backoff)
    if not isinstance(payload, dict):
        raise ValueError("FIFA Power Ranking source must be a JSON object")

    gates = {
        "competitionId": FIFA_FINAL_COMPETITION_ID,
        "nMatches": FIFA_FINAL_MATCH_COUNT,
        "competitionStage": "Final",
    }
    for key, expected in gates.items():
        if payload.get(key) != expected:
            raise ValueError(f"FIFA final snapshot drift: expected {key}={expected!r}, got {payload.get(key)!r}")
    message_time = _text(payload.get("messageTimeUtc"))
    if not message_time:
        raise ValueError("FIFA final snapshot missing messageTimeUtc")
    outfield = payload.get("outfieldPlayers")
    goalkeepers = payload.get("goalkeepers")
    if not isinstance(outfield, list) or len(outfield) != FIFA_FINAL_OUTFIELD_COUNT:
        raise ValueError(f"FIFA final snapshot must contain {FIFA_FINAL_OUTFIELD_COUNT} outfield players")
    if not isinstance(goalkeepers, list) or len(goalkeepers) != FIFA_FINAL_GOALKEEPER_COUNT:
        raise ValueError(f"FIFA final snapshot must contain {FIFA_FINAL_GOALKEEPER_COUNT} goalkeepers")

    rows = [("outfield", row) for row in outfield] + [("goalkeeper", row) for row in goalkeepers]
    player_ids = [_text(row.get("playerId")) for _, row in rows if isinstance(row, dict)]
    if len(player_ids) != FIFA_FINAL_OUTFIELD_COUNT + FIFA_FINAL_GOALKEEPER_COUNT or any(not value for value in player_ids):
        raise ValueError("FIFA final snapshot contains a row without playerId")
    if len(set(player_ids)) != len(player_ids):
        raise ValueError("FIFA final snapshot contains duplicate playerId values")

    digest = hashlib.sha256(raw).hexdigest()
    expected_digest = _text(params.get("expected_sha256")) or FIFA_FINAL_SHA256
    if digest != expected_digest:
        raise ValueError(f"FIFA final snapshot sha256 drift: expected {expected_digest}, got {digest}")

    validated_categories: dict[str, list[dict[str, Any]]] = {}
    for player_type, row in rows:
        expected_fields = _FIFA_OUTFIELD_FIELDS if player_type == "outfield" else _FIFA_GOALKEEPER_FIELDS
        if not isinstance(row, dict) or set(row) != expected_fields:
            missing = sorted(expected_fields - set(row if isinstance(row, dict) else {}))
            extra = sorted(set(row if isinstance(row, dict) else {}) - expected_fields)
            raise ValueError(f"FIFA {player_type} schema drift: missing={missing}, extra={extra}")
        fifa_id = _text(row["playerId"])
        validated_categories[fifa_id] = [
            _validate_fifa_category(row, fields)
            for fields in _FIFA_CATEGORY_FIELDS[player_type]
        ]

    players = [_unwrap(item) for item in _as_list(params.get("players") or params.get("identity_crosswalk"))]
    supplied_details = dict(params.get("player_details")) if isinstance(params.get("player_details"), dict) else {}
    no_detail_resolutions: dict[str, tuple[dict[str, Any], str]] = {}
    exact_name_resolutions: dict[str, tuple[dict[str, Any], str]] = {}
    reserved_urns: dict[str, str] = {}

    # Reserve every exact FIFA leaderboard name+team match before considering
    # any detail-based candidate. This prevents a missing player from consuming
    # an existing identity that belongs to another ranked row.
    for _, row in rows:
        fifa_id = _text(row["playerId"])
        resolved = _resolve_fifa_exact_name_team_identity(row, players)
        if resolved:
            persisted_fifa_ids = _identity_fifa_ids(resolved[0])
            if persisted_fifa_ids and persisted_fifa_ids != {fifa_id}:
                raise ValueError(
                    f"conflicting exact FIFA name+team identity for playerId={fifa_id}: "
                    f"persisted FIFA ids={sorted(persisted_fifa_ids)}"
                )
            exact_name_resolutions[fifa_id] = resolved
            urn = _identity_urn(resolved[0])
            if urn in reserved_urns and reserved_urns[urn] != fifa_id:
                raise ValueError(
                    f"FIFA final snapshot produces duplicate canonical player_urn values: {[urn]}"
                )
            reserved_urns[urn] = fifa_id

    missing_detail_ids = []
    for _, row in rows:
        fifa_id = _text(row["playerId"])
        resolved_by_id = _resolve_fifa_player_identity_by_id(row, players)
        if resolved_by_id:
            urn = _identity_urn(resolved_by_id[0])
            if urn in reserved_urns and reserved_urns[urn] != fifa_id:
                raise ValueError(
                    f"conflicting exact FIFA playerId {fifa_id}: canonical URN is reserved for "
                    f"playerId={reserved_urns[urn]}"
                )
            no_detail_resolutions[fifa_id] = resolved_by_id
            reserved_urns[urn] = fifa_id
            continue
        reserved_for_other_rows = set(reserved_urns)
        exact_resolution = exact_name_resolutions.get(fifa_id)
        if exact_resolution:
            reserved_for_other_rows.discard(_identity_urn(exact_resolution[0]))
        resolved = _resolve_fifa_player_identity_without_detail(row, players, reserved_for_other_rows)
        if resolved:
            no_detail_resolutions[fifa_id] = resolved
            urn = _identity_urn(resolved[0])
            if urn in reserved_urns and reserved_urns[urn] != fifa_id:
                raise ValueError(
                    f"FIFA final snapshot produces duplicate canonical player_urn values: {[urn]}"
                )
            reserved_urns[urn] = fifa_id
        elif fifa_id not in supplied_details and row["playerId"] not in supplied_details:
            missing_detail_ids.append(fifa_id)

    workers = max(1, min(int(_to_float(params.get("detail_workers")) or 8), 16))
    if missing_detail_ids:
        def fetch_detail(player_id: str) -> tuple[str, Any, bool]:
            try:
                detail, _ = _fetch_fifa_json(
                    FIFA_PLAYER_DETAIL_URL.format(player_id=player_id),
                    timeout,
                    fetch_attempts,
                    retry_backoff,
                )
                return player_id, detail, False
            except Exception:
                return player_id, None, True

        failed_detail_ids = []
        with ThreadPoolExecutor(max_workers=workers) as executor:
            for player_id, detail, failed in executor.map(fetch_detail, missing_detail_ids):
                if failed:
                    failed_detail_ids.append(player_id)
                else:
                    supplied_details[player_id] = detail
        if failed_detail_ids:
            ordered_ids = sorted(
                failed_detail_ids,
                key=lambda value: (not value.isdigit(), int(value) if value.isdigit() else value),
            )
            raise RuntimeError(f"FIFA player detail fetch failed for playerIds={','.join(ordered_ids)}")

    fetched_at = _text(params.get("fetched_at")) or _now_iso()
    counts = {
        "outfield_players": len(outfield),
        "goalkeepers": len(goalkeepers),
        "published_players": len(rows),
    }
    source_snapshot = {
        "url": source_url,
        "messageTimeUtc": message_time,
        "fetched_at": fetched_at,
        "sha256": digest,
        "competitionId": payload["competitionId"],
        "nMatches": payload["nMatches"],
        "competitionStage": payload["competitionStage"],
        "counts": counts,
    }

    records: list[dict[str, Any]] = []
    identity_documents: list[dict[str, Any]] = []
    resolution_counts: dict[str, int] = {}
    detail_fetch_count = 0
    for player_type, row in rows:
        fifa_id = _text(row["playerId"])
        categories = validated_categories[fifa_id]
        detail = supplied_details.get(fifa_id) or supplied_details.get(row["playerId"]) or {}
        if fifa_id in missing_detail_ids:
            detail_fetch_count += 1
        resolved = no_detail_resolutions.get(fifa_id)
        if resolved:
            identity, resolution_method = resolved
        else:
            try:
                identity, resolution_method = _resolve_fifa_player_identity(
                    row, players, detail, set(reserved_urns),
                )
            except _UnresolvedFifaIdentityError:
                identity = _mint_fifa_player_identity(row, detail, players, source_snapshot)
                identity_documents.append(identity)
                resolution_method = "fifa_official_detail_mint"
        persisted_fifa_ids = _identity_fifa_ids(identity)
        if persisted_fifa_ids and persisted_fifa_ids != {fifa_id}:
            raise ValueError(
                f"conflicting resolved FIFA identity for playerId={fifa_id}: "
                f"persisted FIFA ids={sorted(persisted_fifa_ids)}"
            )
        resolution_counts[resolution_method] = resolution_counts.get(resolution_method, 0) + 1

        canonical_name = _text(identity.get("name"))
        player_urn = _text(identity.get("_id") or identity.get("@id") or identity.get("id"))
        source_name = _localized_description(row["playerName"])
        document_id = f"world-cup-2026:player-power-ranking:{fifa_id}"
        scores = {category["category"]: category["score"] for category in categories}
        records.append({
            "_id": document_id,
            "record_type": "player_power_ranking",
            "metadata": {
                "canonical_name": _slugify(canonical_name),
                "competition": "world-cup-2026",
                "player_urn": player_urn,
                "fifa_player_id": fifa_id,
            },
            "player_urn": player_urn,
            "canonical_name": canonical_name,
            "source_player_name": source_name,
            "team": {
                "fifa_team_id": _text(row["teamId"]),
                "name": _localized_description(row["teamName"]),
                "iso3": _fifa_team_iso(row),
            },
            "competition": "FIFA World Cup 2026",
            "player_type": player_type,
            "status": "available",
            "source": "fifa.com",
            "source_snapshot": source_snapshot,
            "identity_resolution": {"method": resolution_method, "fifa_player_id": fifa_id},
            "classification": {
                "match_rank": None,
                "tournament_rank": None,
                "category_rankings": categories,
            },
            "scores": scores,
        })

    document_ids = [record["_id"] for record in records]
    if len(set(document_ids)) != len(document_ids):
        raise ValueError("FIFA final snapshot produces duplicate FIFA-ID document ids")
    player_urns = [record["player_urn"] for record in records]
    if any(not player_urn for player_urn in player_urns):
        raise ValueError("FIFA final snapshot produced an empty canonical player_urn")
    if len(set(player_urns)) != len(player_urns):
        duplicate_urns = sorted({player_urn for player_urn in player_urns if player_urns.count(player_urn) > 1})
        raise ValueError(f"FIFA final snapshot produces duplicate canonical player_urn values: {duplicate_urns}")
    identity_urns = [_identity_urn(identity) for identity in identity_documents]
    if any(not identity_urn for identity_urn in identity_urns) or len(set(identity_urns)) != len(identity_urns):
        raise ValueError("FIFA final snapshot produces duplicate or empty minted identity URNs")
    if len(records) != FIFA_FINAL_OUTFIELD_COUNT + FIFA_FINAL_GOALKEEPER_COUNT:
        raise ValueError("FIFA final snapshot did not produce exactly 230 published records")

    manifest = {
        "_id": "world-cup-2026:player-power-ranking:manifest",
        "metadata": {
            "competition": "world-cup-2026",
            "record_type": "snapshot_manifest",
            "snapshot_id": f"fifa:{FIFA_FINAL_COMPETITION_ID}:final",
        },
        "record_type": "snapshot_manifest",
        "status": "complete",
        "competition": "FIFA World Cup 2026",
        "source": "fifa.com",
        "source_snapshot": source_snapshot,
        "source_accounting": {
            "source_rows": len(rows),
            "published_rows": len(records),
            "resolved_identities": len(records),
            "minted_identities": len(identity_documents),
            "unresolved_identities": 0,
            "ambiguous_identities": 0,
            "detail_fetches": detail_fetch_count,
            "resolution_methods": resolution_counts,
        },
    }
    return {
        "status": True,
        "data": {
            "records": records,
            "manifest": manifest,
            "documents": records + [manifest],
            "identity_documents": identity_documents,
            "published_count": len(records),
            "source_accounting": manifest["source_accounting"],
        },
    }


def apply_power_ranking_eligibility(request_data: dict[str, Any]) -> dict[str, Any]:
    """Apply FIFA's public 20-minute minimum eligibility rule."""
    params = _params(request_data)
    min_minutes = int(params.get("min_minutes") or FIFA_POWER_MIN_MINUTES)
    raw_minutes = params.get("minutes_played")
    if raw_minutes in (None, ""):
        raw_minutes = params.get("minutes")
    if raw_minutes in (None, ""):
        return {
            "status": True,
            "data": {
                "minutes_played": None,
                "minimum_minutes": min_minutes,
                "eligible_for_power_ranking": None,
                "minutes_evidence": False,
                "warnings": ["Player minutes evidence is unavailable; eligibility cannot be determined."],
            },
        }
    minutes = int(_to_float(raw_minutes))
    eligible = minutes >= min_minutes
    warnings = [] if eligible else [
        f"Player minutes ({minutes}) below FIFA minimum ({min_minutes}) for Power Ranking score eligibility."
    ]
    return {
        "status": True,
        "data": {
            "minutes_played": minutes,
            "minimum_minutes": min_minutes,
            "eligible_for_power_ranking": eligible,
            "minutes_evidence": True,
            "warnings": warnings,
        },
    }


def normalize_player_match_stats(request_data: dict[str, Any]) -> dict[str, Any]:
    """Normalize provider player-match statistics into a stable API shape.

    Accepts API-Football-style player entries, optionally wrapped in response
    arrays. The output is deliberately provider-backed and does not infer FIFA
    official scores.
    """
    params = _params(request_data)
    requested_player_id = _text(params.get("player_id"))
    requested_team_id = _text(params.get("team_id"))
    event_urn = _text(params.get("event_urn") or params.get("fixture_id")) or None
    team = params.get("team") if isinstance(params.get("team"), dict) else {}
    team_id = _text(params.get("team_id") or team.get("id")) or None
    team_name = _text(params.get("team_name") or team.get("name")) or None

    raw_players = params.get("players")
    if raw_players is None:
        payload = _unwrap(params.get("player_stats") or params.get("api_football_player_stats"))
        raw_players = []
        if isinstance(payload, dict):
            response = payload.get("response", [])
            for entry in response if isinstance(response, list) else []:
                if isinstance(entry, dict):
                    entry_team = entry.get("team") if isinstance(entry.get("team"), dict) else {}
                    for player in entry.get("players", []) or []:
                        if isinstance(player, dict):
                            clone = dict(player)
                            clone.setdefault("team", entry_team)
                            raw_players.append(clone)

    players: list[dict[str, Any]] = []
    for raw in _as_list(raw_players):
        if not isinstance(raw, dict):
            continue
        player_info = raw.get("player") if isinstance(raw.get("player"), dict) else raw
        stat = {}
        stats = raw.get("statistics")
        if isinstance(stats, list) and stats:
            stat = stats[0] if isinstance(stats[0], dict) else {}
        elif isinstance(raw.get("stats"), dict):
            stat = raw.get("stats", {})

        raw_team = raw.get("team") if isinstance(raw.get("team"), dict) else team
        games = _stat_section(stat, "games")
        goals = _stat_section(stat, "goals")
        shots = _stat_section(stat, "shots")
        passes = _stat_section(stat, "passes")
        tackles = _stat_section(stat, "tackles")
        duels = _stat_section(stat, "duels")
        cards = _stat_section(stat, "cards")

        position = _text(games.get("position") or raw.get("position") or player_info.get("position"))
        raw_minutes = games.get("minutes")
        if raw_minutes in (None, ""):
            raw_minutes = raw.get("minutes")
        minutes = int(_to_float(raw_minutes)) if raw_minutes not in (None, "") else None
        is_goalkeeper = _is_goalkeeper_position(position)
        player = {
            "player_id": _text(player_info.get("id") or raw.get("player_id")),
            "name": _text(player_info.get("name") or raw.get("name")),
            "team_id": _text(raw_team.get("id") or team_id) or None,
            "team_name": _text(raw_team.get("name") or team_name) or None,
            "event_urn": event_urn,
            "position": position,
            "is_goalkeeper": is_goalkeeper,
            "minutes_played": minutes,
            "eligible_for_power_ranking": minutes >= FIFA_POWER_MIN_MINUTES if minutes is not None else None,
            "minutes_evidence": minutes is not None,
            "source_quality": "provider",
            "stats": {
                "rating": _to_float(games.get("rating")),
                "goals": int(_to_float(goals.get("total"))),
                "assists": int(_to_float(goals.get("assists"))),
                "saves": int(_to_float(goals.get("saves"))),
                "shots_total": int(_to_float(shots.get("total"))),
                "shots_on": int(_to_float(shots.get("on"))),
                "passes_total": int(_to_float(passes.get("total"))),
                "key_passes": int(_to_float(passes.get("key"))),
                "pass_accuracy": _clean_percent(passes.get("accuracy")),
                "tackles": int(_to_float(tackles.get("total"))),
                "interceptions": int(_to_float(tackles.get("interceptions"))),
                "duels_total": int(_to_float(duels.get("total"))),
                "duels_won": int(_to_float(duels.get("won"))),
                "yellow_cards": int(_to_float(cards.get("yellow"))),
                "red_cards": int(_to_float(cards.get("red"))),
            },
        }
        if requested_player_id and player["player_id"] != requested_player_id:
            continue
        if requested_team_id and _text(player.get("team_id")) != requested_team_id:
            continue
        if minutes is None:
            player["warnings"] = ["Player minutes evidence is unavailable; eligibility cannot be determined."]
        elif player["eligible_for_power_ranking"]:
            player["warnings"] = []
        else:
            player["warnings"] = [
                f"Player minutes ({minutes}) below FIFA minimum ({FIFA_POWER_MIN_MINUTES}) for Power Ranking score eligibility."
            ]
        players.append(player)

    warnings = [] if players else ["No provider player match statistics supplied."]
    return {"status": True, "data": {"players": players, "count": len(players), "warnings": warnings}}


def score_provisional_player_performance(request_data: dict[str, Any]) -> dict[str, Any]:
    """Create a source-labeled Machina provisional 0-10 performance signal.

    These scores are not FIFA/Aramco rankings. They are transparent, provider-
    backed estimates with drivers, confidence, and warnings.
    """
    params = _params(request_data)
    player = params.get("player") if isinstance(params.get("player"), dict) else params
    stats = player.get("stats") if isinstance(player.get("stats"), dict) else {}
    minutes = player.get("minutes_played")
    eligibility = apply_power_ranking_eligibility({"params": {"minutes_played": minutes}})["data"]
    scores = _empty_scores()
    warnings = list(player.get("warnings") or []) + list(eligibility.get("warnings") or [])
    drivers: list[dict[str, Any]] = []

    if not eligibility["eligible_for_power_ranking"]:
        signal = {
            "status": "unavailable",
            "source_quality": player.get("source_quality") or "unavailable",
            "confidence": 0.0,
            "scores_0_10": scores,
            "drivers": drivers,
            "warnings": warnings,
            "disclaimer": "Machina provisional signal only; not an official FIFA Power Ranking.",
        }
        return {"status": True, "data": {"machina_provisional_performance_signal": signal}}

    source_quality = player.get("source_quality") or "provider"
    rating = stats.get("rating") or 0
    completeness = 0.35
    if rating:
        completeness += 0.15
    if stats:
        completeness += 0.25
    if minutes is not None and minutes >= 60:
        completeness += 0.15
    confidence = round(max(0.2, min(0.9, completeness)), 2)

    if player.get("is_goalkeeper"):
        defending_goal_raw = (
            _to_float(stats.get("saves")) * 1.4
            + (1 if int(_to_float(stats.get("goals"))) == 0 else 0)
            + _to_float(rating) * 0.6
        )
        in_possession_raw = _clean_percent(stats.get("pass_accuracy")) * 6 + _to_float(stats.get("passes_total")) / 25
        scores["defending_goal"] = _score(defending_goal_raw, 10)
        scores["in_possession"] = _score(in_possession_raw, 8)
        drivers.extend([
            {"category": "defending_goal", "signal": "saves/rating", "direction": "positive", "weight": round(defending_goal_raw, 2), "source": source_quality},
            {"category": "in_possession", "signal": "distribution volume/accuracy", "direction": "positive", "weight": round(in_possession_raw, 2), "source": source_quality},
        ])
    else:
        attacking_raw = (
            _to_float(stats.get("goals")) * 3.0
            + _to_float(stats.get("assists")) * 1.8
            + _to_float(stats.get("shots_on")) * 0.7
            + _to_float(stats.get("shots_total")) * 0.25
            + _to_float(rating) * 0.35
        )
        creativity_raw = (
            _to_float(stats.get("assists")) * 2.0
            + _to_float(stats.get("key_passes")) * 0.9
            + _clean_percent(stats.get("pass_accuracy")) * 2
            + _to_float(rating) * 0.3
        )
        defending_raw = (
            _to_float(stats.get("tackles")) * 0.8
            + _to_float(stats.get("interceptions")) * 0.9
            + _to_float(stats.get("duels_won")) * 0.35
            - _to_float(stats.get("yellow_cards")) * 0.5
            - _to_float(stats.get("red_cards")) * 2.0
            + _to_float(rating) * 0.25
        )
        scores["attacking"] = _score(attacking_raw, 10)
        scores["creativity"] = _score(creativity_raw, 9)
        scores["defending"] = _score(defending_raw, 9)
        drivers.extend([
            {"category": "attacking", "signal": "goals/assists/shots/rating", "direction": "positive", "weight": round(attacking_raw, 2), "source": source_quality},
            {"category": "creativity", "signal": "assists/key passes/pass accuracy", "direction": "positive", "weight": round(creativity_raw, 2), "source": source_quality},
            {"category": "defending", "signal": "tackles/interceptions/duels/cards", "direction": "positive", "weight": round(defending_raw, 2), "source": source_quality},
        ])

    signal = {
        "status": "available" if drivers else "partial",
        "source_quality": source_quality,
        "confidence": confidence,
        "scores_0_10": scores,
        "drivers": drivers,
        "warnings": warnings,
        "disclaimer": "Machina provisional signal only; not an official FIFA Power Ranking.",
    }
    return {"status": True, "data": {"machina_provisional_performance_signal": signal}}


def merge_official_and_provisional_performance(request_data: dict[str, Any]) -> dict[str, Any]:
    """Merge official FIFA fields and Machina provisional signal without conflating them."""
    params = _params(request_data)
    event = params.get("event") if isinstance(params.get("event"), dict) else {}
    player = params.get("player") if isinstance(params.get("player"), dict) else {}
    provisional = params.get("provisional_signal") or params.get("machina_provisional_performance_signal") or {}
    official = params.get("official_fifa_power_ranking") if isinstance(params.get("official_fifa_power_ranking"), dict) else {}

    official_scores = _empty_scores()
    for key, value in (official.get("scores") or {}).items():
        if key in official_scores:
            official_scores[key] = value

    official_context = {
        "status": official.get("status") or "pending",
        "expected_available_at": official.get("expected_available_at"),
        "source": official.get("source") or "fifa.com",
        "source_snapshot": official.get("source_snapshot") or {},
        "player_type": official.get("player_type"),
        "scores": official_scores,
        "classification": official.get("classification") or {
            "match_rank": None,
            "tournament_rank": None,
            "category_rankings": [],
        },
    }
    fallback_path = params.get("fallback_path")
    if not fallback_path:
        quality = provisional.get("source_quality") or player.get("source_quality") or "unavailable"
        fallback_path = [] if quality == "unavailable" else [quality]

    player_context = {
        "player_id": player.get("player_id"),
        "name": player.get("name"),
        "team_id": player.get("team_id"),
        "team_name": player.get("team_name"),
        "position": player.get("position"),
        "is_goalkeeper": bool(player.get("is_goalkeeper")),
        "minutes_played": player.get("minutes_played"),
        "eligible_for_power_ranking": player.get("eligible_for_power_ranking"),
        "minutes_evidence": bool(player.get("minutes_evidence", player.get("minutes_played") is not None)),
    } if player else {}

    context = {
        "event": event,
        "player": player_context,
        "official_fifa_power_ranking": official_context,
        "machina_provisional_performance_signal": provisional or {
            "status": "unavailable",
            "source_quality": "unavailable",
            "confidence": 0.0,
            "scores_0_10": _empty_scores(),
            "drivers": [],
            "warnings": ["No provisional signal supplied."],
        },
        "context_and_evidence": {
            "fallback_path": fallback_path,
            "citations": params.get("citations") or [],
            "missing_info_flags": params.get("missing_info_flags") or [],
            "freshness": params.get("freshness") or {},
        },
    }
    return {"status": True, "data": {"player_performance_context": context}}


def select_official_player_power_ranking(request_data: dict[str, Any]) -> dict[str, Any]:
    """Prefer an explicit override, otherwise select a persisted final FIFA record."""
    params = _params(request_data)
    override = params.get("override")
    if isinstance(override, dict) and override:
        return {"status": True, "data": {"official_fifa_power_ranking": override}}

    player_urn = _text(params.get("player_urn"))
    identity_resolved = bool(params.get("identity_resolved") or player_urn)
    player_name = _text(params.get("player_name"))
    player_name_slug = _slugify(player_name) if player_name else ""
    records = [record for record in (_unwrap(raw) for raw in _as_list(params.get("records"))) if isinstance(record, dict)]
    manifest = params.get("snapshot_manifest") if isinstance(params.get("snapshot_manifest"), dict) else {}
    source_accounting = manifest.get("source_accounting") if isinstance(manifest.get("source_accounting"), dict) else {}
    manifest_snapshot = manifest.get("source_snapshot") if isinstance(manifest.get("source_snapshot"), dict) else {}
    manifest_hash = _text(manifest_snapshot.get("sha256"))
    published_records = [
        record for record in records
        if record.get("record_type") == "player_power_ranking" and record.get("status") == "available"
    ]
    final_snapshot = (
        manifest.get("status") == "complete"
        and int(_to_float(source_accounting.get("published_rows"))) == (
            FIFA_FINAL_OUTFIELD_COUNT + FIFA_FINAL_GOALKEEPER_COUNT
        )
        and len(published_records) == FIFA_FINAL_OUTFIELD_COUNT + FIFA_FINAL_GOALKEEPER_COUNT
        and bool(manifest_hash)
        and all(_text((record.get("source_snapshot") or {}).get("sha256")) == manifest_hash for record in published_records)
    )
    matches: list[dict[str, Any]] = []
    for record in published_records if final_snapshot else []:
        if record.get("status") != "available":
            continue
        metadata = record.get("metadata") if isinstance(record.get("metadata"), dict) else {}
        record_urn = _text(record.get("player_urn") or metadata.get("player_urn"))
        record_name = _text(record.get("canonical_name") or record.get("player_name") or record.get("name"))
        record_name_slug = _slugify(record_name) if record_name else ""
        if (player_urn and record_urn == player_urn) or (
            identity_resolved and not player_urn and player_name_slug and record_name_slug == player_name_slug
        ):
            matches.append(record)

    official = sorted(
        matches,
        key=lambda item: (
            _text(item.get("player_urn") or ((item.get("metadata") or {}).get("player_urn") if isinstance(item.get("metadata"), dict) else "")) != player_urn,
            _text(item.get("_id") or item.get("id")),
        ),
    )[0] if matches else None
    if official is None:
        tournament_player = bool(params.get("tournament_player"))
        trusted_minutes = (
            params.get("trusted_minutes_evidence")
            if isinstance(params.get("trusted_minutes_evidence"), dict)
            else {}
        )
        minutes_evidence = trusted_minutes.get("trusted") is True
        minutes_evidence_scope = _text(trusted_minutes.get("scope"))
        minutes = trusted_minutes.get("minutes_played")
        if not final_snapshot:
            final_status = "pending"
        elif not identity_resolved:
            final_status = "unmatched"
        elif (
            minutes_evidence
            and minutes_evidence_scope == "tournament"
            and minutes is not None
            and int(_to_float(minutes)) < FIFA_POWER_MIN_MINUTES
        ):
            final_status = "not_eligible"
        elif tournament_player:
            final_status = "not_ranked"
        else:
            final_status = "unmatched"
        official = {
            "status": final_status,
            "source": "fifa.com",
            "source_snapshot": manifest.get("source_snapshot") or {},
            "scores": _empty_scores(),
            "classification": {"match_rank": None, "tournament_rank": None, "category_rankings": []},
        }
    return {"status": True, "data": {"official_fifa_power_ranking": official}}


def normalize_identity_crosswalk(request_data: dict[str, Any]) -> dict[str, Any]:
    """Normalize identity crosswalk rows into document-store values."""
    params = _params(request_data)
    items = _as_list(params.get("items"))
    normalized_items: list[dict[str, Any]] = []
    warnings: list[str] = []

    for item in items:
        if not isinstance(item, dict):
            continue

        entity_type = _clean_text(item.get("type") or item.get("entity_type") or "team").lower()
        sport = _slugify(item.get("sport") or "soccer")
        name = _clean_text(item.get("name") or item.get("title"))
        provider_ids = dict(item.get("provider_ids") or {})
        disambiguator = _clean_text(item.get("disambiguator")) or _stable_disambiguator(provider_ids)

        if entity_type == "team":
            name_clean = re.sub(r"\b(FC|CF|SC|CD|Football Club)\b", "", name, flags=re.IGNORECASE).strip()
            urn = f"urn:machina:sport:{sport}:team:{_canonical_team_slug(name_clean)}:{_to_iso3(item.get('country') or item.get('nationality'))}"
        elif entity_type == "player":
            urn = (
                f"urn:machina:sport:{sport}:player:{_slugify(name)}:"
                f"{_parse_birth_date(item.get('birth_date') or item.get('date_of_birth'))}:"
                f"{_to_iso3(item.get('country') or item.get('nationality'))}"
            )
        elif entity_type == "event":
            date_part = _event_date(item.get("date") or item.get("start_time") or item.get("year") or "2026")
            urn = (
                f"urn:machina:sport:{sport}:event:"
                f"{_canonical_team_slug(item.get('home_team'))}-vs-{_canonical_team_slug(item.get('away_team'))}:"
                f"{date_part}:wor"
            )
        elif entity_type == "competition":
            scope = _to_iso3(item.get("scope") or item.get("country") or "world")
            if scope == "wor" or _clean_text(item.get("scope")).lower() in {"world", "global"}:
                scope = "wor"
            urn = f"urn:machina:sport:{sport}:competition:{_slugify(name)}:{scope}"
        else:
            urn = _clean_text(item.get("urn") or item.get("@id"))
            if not urn:
                warnings.append(f"skipped item with unknown entity type and no urn: {entity_type}")
                continue

        # True same-name/DOB/country collisions can opt into a deterministic suffix.
        if item.get("force_disambiguator") and disambiguator and not urn.endswith(f":{disambiguator}"):
            urn = f"{urn}:{disambiguator}"

        metadata_key = "event_urn" if entity_type == "event" else "entity_urn"
        doc: dict[str, Any] = {
            "metadata": {metadata_key: urn},
            "@context": {
                "sport": "https://www.sportschema.org/ontologies/sport#",
                "schema": "https://schema.org/",
                "machina": "https://schema.machina.gg/sports#",
            },
            "@id": urn,
            "@type": ["sport:IdentityCrosswalk", f"sport:{entity_type.title()}"],
            "id": urn,
            "_id": urn,
            "name": name,
            "provider_ids": provider_ids,
            "machina_competition_slug": item.get("machina_competition_slug", "world-cup-2026"),
            "mapping_status": {
                "verified_ids_only": True,
                "notes": item.get("mapping_notes", []),
            },
        }
        for key in (
            "aliases", "birth_date", "nationality", "country", "source_evidence",
            "teams", "sport:competitors", "competition_urn", "start_time",
        ):
            if key in item and item[key] not in (None, "", [], {}):
                doc[key] = item[key]
        if entity_type == "competition" and "scope" not in doc:
            doc["scope"] = item.get("scope", "global")
        normalized_items.append(doc)

    return {
        "status": True,
        "data": {
            "normalized_items": normalized_items,
            "count": len(normalized_items),
            "warnings": warnings,
        },
    }


# -- Identity helpers --------------------------------------------------------

# Country name + ISO-3166 alpha-3 + common FIFA/IOC code variants -> canonical
# lowercase ISO-3166 alpha-3 (FIFA codes used for the UK home nations, which
# have no ISO alpha-3). Covers all 48 men's World Cup 2026 nations.
_ISO3_MAP = {
    # Argentina
    "ARG": "arg", "ARGENTINA": "arg",
    # Australia
    "AUS": "aus", "AUSTRALIA": "aus",
    # Austria
    "AUT": "aut", "AUSTRIA": "aut",
    # Belgium
    "BEL": "bel", "BELGIUM": "bel",
    # Bosnia & Herzegovina
    "BIH": "bih", "BOSNIA HERZEGOVINA": "bih", "BOSNIA AND HERZEGOVINA": "bih",
    # Brazil
    "BRA": "bra", "BRAZIL": "bra", "BRASIL": "bra",
    # Canada
    "CAN": "can", "CANADA": "can",
    # Cape Verde
    "CPV": "cpv", "CAPE VERDE": "cpv", "CAPE VERDE ISLANDS": "cpv", "CABO VERDE": "cpv",
    # Colombia
    "COL": "col", "COLOMBIA": "col",
    # Congo DR
    "COD": "cod", "CONGO DR": "cod", "DR CONGO": "cod", "DEMOCRATIC REPUBLIC OF THE CONGO": "cod",
    # Croatia
    "HRV": "hrv", "CRO": "hrv", "CROATIA": "hrv",
    # Curaçao
    "CUW": "cuw", "CURACAO": "cuw",
    # Czech Republic
    "CZE": "cze", "CZECH REPUBLIC": "cze", "CZECHIA": "cze",
    # Côte d'Ivoire
    "CIV": "civ", "COTE D IVOIRE": "civ", "IVORY COAST": "civ",
    # Ecuador
    "ECU": "ecu", "ECUADOR": "ecu",
    # Egypt
    "EGY": "egy", "EGYPT": "egy",
    # England (FIFA code; no ISO alpha-3)
    "ENG": "eng", "ENGLAND": "eng",
    # France
    "FRA": "fra", "FRANCE": "fra",
    # Germany
    "DEU": "deu", "GER": "deu", "GERMANY": "deu",
    # Ghana
    "GHA": "gha", "GHANA": "gha",
    # Haiti
    "HTI": "hti", "HAI": "hti", "HAITI": "hti",
    # Iran
    "IRN": "irn", "IR IRAN": "irn", "IRAN": "irn",
    # Iraq
    "IRQ": "irq", "IRAQ": "irq",
    # Japan
    "JPN": "jpn", "JAPAN": "jpn",
    # Jordan
    "JOR": "jor", "JORDAN": "jor",
    # Morocco
    "MAR": "mar", "MOROCCO": "mar",
    # Mexico
    "MEX": "mex", "MEXICO": "mex",
    # Netherlands
    "NLD": "nld", "NED": "nld", "NETHERLANDS": "nld",
    # New Zealand
    "NZL": "nzl", "NEW ZEALAND": "nzl",
    # Norway
    "NOR": "nor", "NORWAY": "nor",
    # Panama
    "PAN": "pan", "PANAMA": "pan",
    # Paraguay
    "PRY": "pry", "PAR": "pry", "PARAGUAY": "pry",
    # Portugal
    "PRT": "prt", "POR": "prt", "PORTUGAL": "prt",
    # Qatar
    "QAT": "qat", "QATAR": "qat",
    # Saudi Arabia
    "SAU": "sau", "KSA": "sau", "SAUDI ARABIA": "sau",
    # Scotland (FIFA code; no ISO alpha-3)
    "SCO": "sco", "SCOTLAND": "sco",
    # Senegal
    "SEN": "sen", "SENEGAL": "sen",
    # South Africa
    "ZAF": "zaf", "RSA": "zaf", "SOUTH AFRICA": "zaf",
    # South Korea
    "KOR": "kor", "KOREA REPUBLIC": "kor", "SOUTH KOREA": "kor",
    # Spain
    "ESP": "esp", "SPAIN": "esp",
    # Sweden
    "SWE": "swe", "SWEDEN": "swe",
    # Switzerland
    "CHE": "che", "SUI": "che", "SWITZERLAND": "che",
    # Tunisia
    "TUN": "tun", "TUNISIA": "tun",
    # Türkiye
    "TUR": "tur", "TURKIYE": "tur", "TURKEY": "tur",
    # Uruguay
    "URY": "ury", "URU": "ury", "URUGUAY": "ury",
    # USA
    "USA": "usa", "UNITED STATES": "usa", "UNITED STATES OF AMERICA": "usa",
    # Uzbekistan
    "UZB": "uzb", "UZBEKISTAN": "uzb",
    # Algeria
    "DZA": "dza", "ALG": "dza", "ALGERIA": "dza",
    # Non-WC but kept for cross-provider robustness
    "ITA": "ita", "ITALY": "ita", "SRB": "srb", "SERBIA": "srb", "WAL": "wal", "WALES": "wal",
}

_TEAM_SLUG_ALIASES = {
    "czech-republic": "czechia",
    "korea": "south-korea", "korea-republic": "south-korea",
    "turkey": "turkiye",
    "cote-d-ivoire": "ivory-coast", "cote-divoire": "ivory-coast",
    "cape-verde-islands": "cabo-verde", "cape-verde": "cabo-verde",
    "iran": "ir-iran",
    "dr-congo": "congo-dr", "drc": "congo-dr", "democratic-republic-of-congo": "congo-dr",
    "united-states": "usa", "united-states-of-america": "usa",
    "bosnia": "bosnia-herzegovina", "bosnia-and-herzegovina": "bosnia-herzegovina",
}

# Backwards-compatible alias for normalize_identity_crosswalk's body.
iso_mapping = _ISO3_MAP


def _clean_text(value: Any) -> str:
    return str(value or "").strip()


def _to_iso3(country: Any) -> str:
    # Strip accents first (NFKD) so cross-provider spellings converge:
    # "Côte d'Ivoire" -> "COTE D IVOIRE", "Türkiye" -> "TURKIYE".
    ascii_src = unicodedata.normalize("NFKD", _clean_text(country)).encode("ascii", "ignore").decode("ascii")
    cleaned = re.sub(r"[^A-Z ]", " ", ascii_src.upper())
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if cleaned in _ISO3_MAP:
        return _ISO3_MAP[cleaned]
    compact = cleaned.replace(" ", "")
    if compact in _ISO3_MAP:
        return _ISO3_MAP[compact]
    fallback = re.sub(r"[^A-Z]", "", cleaned)[:3].lower()
    return fallback if len(fallback) == 3 else "unk"


def _slugify(name: Any) -> str:
    normalized = unicodedata.normalize("NFKD", _clean_text(name))
    ascii_str = normalized.encode("ascii", "ignore").decode("ascii").lower()
    # Remove suffixes from the stable slug; keep suffix/alias metadata in input.
    ascii_str = re.sub(r"\b(jr|junior|sr|senior|neto|filho|ii|iii|iv|v)\b\.?", "", ascii_str)
    ascii_str = re.sub(r"[^a-z0-9\s-]", " ", ascii_str)
    slug = re.sub(r"[\s-]+", "-", ascii_str).strip("-")
    return slug or "unknown"


def _canonical_team_slug(name: Any) -> str:
    slug = _slugify(name)
    return _TEAM_SLUG_ALIASES.get(slug, slug)


def _canonical_team_urn(urn: Any, name: Any = None) -> str:
    value = _text(urn)
    parts = value.split(":")
    if len(parts) >= 3 and parts[-3] == "team":
        parts[-2] = _TEAM_SLUG_ALIASES.get(parts[-2], parts[-2])
        return ":".join(parts)
    return _machina_team_urn(name) if name else value


def _canonical_event_urn(urn: Any) -> str:
    value = _text(urn)
    if ":event:" not in value or "-vs-" not in value:
        return value
    for alias, canonical in _TEAM_SLUG_ALIASES.items():
        value = value.replace(f":event:{alias}-vs-", f":event:{canonical}-vs-")
        value = value.replace(f"-vs-{alias}:", f"-vs-{canonical}:")
    return value


_ARCHIVE_REPAIR_MODES = {
    "crosswalks",
    "forecasts",
    "markets",
    "historical",
    "editorial",
    "master",
}
_ARCHIVE_EVENT_PROVIDERS = ("api_football", "sportradar", "opta", "entain")
_ARCHIVE_TEAM_PROVIDERS = ("api_football", "espn", "sportradar", "opta", "entain")
_ARCHIVE_PLAYER_PROVIDERS = ("api_football", "espn", "sportradar", "opta")


def _archive_value(document: Any) -> dict[str, Any]:
    if not isinstance(document, dict):
        return {}
    value = document.get("value")
    return value if isinstance(value, dict) else document


def _archive_name(document: Any) -> str:
    return _text(document.get("name")) if isinstance(document, dict) else ""


def _archive_identifier(document: Any) -> str:
    value = _archive_value(document)
    metadata = value.get("metadata") if isinstance(value.get("metadata"), dict) else {}
    wrapper_metadata = document.get("metadata") if isinstance(document, dict) and isinstance(document.get("metadata"), dict) else {}
    return _text(
        _first(value, "_id", "@id", "id", "cache_id", "event_urn", "subject_urn", "player_urn", "fixture_id")
        or _first(metadata, "cache_id", "event_urn", "entity_urn", "subject_urn")
        or _first(wrapper_metadata, "cache_id", "event_urn", "entity_urn", "subject_urn")
        or (document.get("document_id") if isinstance(document, dict) else None)
    )


def _archive_timestamp(document: Any) -> str | None:
    value = _archive_value(document)
    model = value.get("model") if isinstance(value.get("model"), dict) else {}
    candidates = (
        value.get("snapshot_as_of"), value.get("fetched_at"), value.get("generated_at"),
        value.get("computed_at"), model.get("computed_at"), value.get("updated_at"),
        document.get("updated") if isinstance(document, dict) else None,
        document.get("created") if isinstance(document, dict) else None,
    )
    return next((_text(item) for item in candidates if _text(item)), None)


def _archive_ref(document: Any, join: str | None = None) -> dict[str, Any]:
    ref = {
        "collection": _archive_name(document),
        "evidence_id": _archive_identifier(document),
        "snapshot_as_of": _archive_timestamp(document),
    }
    document_id = _text(document.get("document_id")) if isinstance(document, dict) else ""
    if document_id:
        ref["document_id"] = document_id
    if join:
        ref["join"] = join
    return ref


def _archive_event_keys(value: dict[str, Any]) -> set[str]:
    keys: set[str] = set()
    for candidate in (
        _first(value, "_id", "@id", "event_urn"),
        (value.get("metadata") or {}).get("event_urn") if isinstance(value.get("metadata"), dict) else None,
        value.get("subject_urn"),
    ):
        canonical = _canonical_event_urn(candidate)
        if canonical:
            keys.add(canonical)
            if canonical.isdigit():
                keys.add(f"api-football:{canonical}")
    provider_ids = value.get("provider_ids") if isinstance(value.get("provider_ids"), dict) else {}
    fixture_id = _text(provider_ids.get("api_football") or value.get("fixture_id"))
    if fixture_id:
        keys.add(f"api-football:{fixture_id}")
    return keys


def _archive_event_pair(value: dict[str, Any]) -> tuple[str, ...]:
    competitors = value.get("sport:competitors")
    if not isinstance(competitors, list):
        return ()
    team_urns = sorted({
        _canonical_team_urn(item.get("@id"), item.get("name"))
        for item in competitors
        if isinstance(item, dict) and _canonical_team_urn(item.get("@id"), item.get("name"))
    })
    return tuple(team_urns) if len(team_urns) == 2 else ()


def _archive_parse_time(value: Any) -> datetime | None:
    text = _text(value)
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _archive_bounded_int(value: Any, default: int, minimum: int, maximum: int) -> tuple[int, bool]:
    try:
        numeric = float(value)
    except (OverflowError, TypeError, ValueError):
        return default, False
    if not math.isfinite(numeric):
        return default, False
    return max(minimum, min(int(numeric), maximum)), True


def _archive_probabilities_valid(probabilities: Any) -> bool:
    if not isinstance(probabilities, dict):
        return False
    try:
        values = [float(probabilities[key]) for key in ("home_win", "draw", "away_win")]
    except (KeyError, TypeError, ValueError):
        return False
    return all(math.isfinite(value) and 0.0 <= value <= 1.0 for value in values) and abs(sum(values) - 1.0) <= 0.02


def _archive_market_outcomes_valid(outcomes: Any) -> bool:
    if not isinstance(outcomes, list) or not outcomes:
        return False
    for outcome in outcomes:
        if not isinstance(outcome, dict) or not _text(outcome.get("name")):
            return False
        try:
            price = float(outcome.get("price"))
        except (OverflowError, TypeError, ValueError):
            return False
        if not math.isfinite(price) or not 0.0 <= price <= 1.0:
            return False
    return True


def _archive_record_state(collection: str, records: list[dict[str, Any]]) -> str:
    if not records:
        return "missing"
    values = [_archive_value(record) for record in records]
    if collection == "worldcup:injuries":
        if any(value.get("coverage_complete") is True for value in values):
            return "complete"
        teams = [team for value in values for team in _as_list(value.get("teams")) if isinstance(team, dict)]
        return "partial" if any(_as_list(team.get("missing")) for team in teams) else "empty_unverified"
    if collection == "worldcup:squads":
        scoped = [
            value for value in values
            if value.get("historical_evidence") is True
            or _text(value.get("scope")) in {"world-cup-2026", "world-cup-2026-tournament"}
        ]
        if not scoped:
            return "unverified_temporal_scope"
        teams = [team for value in scoped for team in _as_list(value.get("teams")) if isinstance(team, dict)]
        populated_sides = {
            _text(team.get("side"))
            for team in teams
            if _text(team.get("side")) in {"home", "away"} and _as_list(team.get("players"))
        }
        return "complete" if populated_sides == {"home", "away"} else "partial"
    if collection == "worldcup:player-performance-context":
        populated = [value for value in values if any(isinstance(player, dict) for player in _as_list(value.get("players")))]
        if not populated:
            return "empty_unverified"
        return "complete" if any(value.get("coverage_complete") is True for value in populated) else "partial"
    return "present"


def plan_archive_repair(request_data: dict[str, Any]) -> dict[str, Any]:
    """Assess stored World Cup archive coverage without fetching or mutating data.

    The result is a deterministic repair plan over bounded evidence. It never
    generates forecasts, calls providers, or treats an empty response as proof
    that a provider cannot supply historical data.
    """
    params = _params(request_data)
    mode = _text(params.get("mode") or "master").lower()
    if mode not in _ARCHIVE_REPAIR_MODES:
        return {"status": False, "data": {"assessment_status": "blocked", "warnings": [f"unsupported archive repair mode: {mode}"]}}

    max_evidence, max_evidence_valid = _archive_bounded_int(params.get("max_evidence", 5000), 5000, 1, 5000)
    batch_size, batch_size_valid = _archive_bounded_int(params.get("batch_size", 20), 20, 1, 100)
    offset, offset_valid = _archive_bounded_int(params.get("offset", 0), 0, 0, 5000)
    expected_fixture_count, expected_count_valid = _archive_bounded_int(params.get("expected_fixture_count", 104), 104, 0, 5000)
    invalid_inputs = [
        name for name, valid in (
            ("max_evidence", max_evidence_valid),
            ("batch_size", batch_size_valid),
            ("offset", offset_valid),
            ("expected_fixture_count", expected_count_valid),
        ) if not valid
    ]
    expected_event_urns = sorted({_canonical_event_urn(item) for item in _as_list(params.get("expected_event_urns")) if _canonical_event_urn(item)})
    expected_player_urns = sorted({_text(item) for item in _as_list(params.get("expected_player_urns")) if _text(item)})

    raw_evidence = [item for item in _as_list(params.get("evidence")) if isinstance(item, dict)]
    ordered = sorted(raw_evidence, key=lambda item: (
        _archive_name(item), _archive_identifier(item),
        _text(item.get("document_id")),
        json.dumps(_archive_value(item), sort_keys=True, separators=(",", ":"), default=str),
    ))
    evidence = ordered[:max_evidence]
    truncated = len(ordered) > max_evidence or bool(params.get("search_limit_reached"))
    by_collection: dict[str, list[dict[str, Any]]] = {}
    for document in evidence:
        by_collection.setdefault(_archive_name(document), []).append(document)

    event_entries: list[tuple[dict[str, Any], set[str]]] = []
    rejected_events: list[dict[str, Any]] = []
    invalid_events: list[dict[str, Any]] = []
    for document in by_collection.get("worldcup:event", []):
        value = _archive_value(document)
        slug = _text(value.get("machina_competition_slug"))
        competition = value.get("sport:competition") if isinstance(value.get("sport:competition"), dict) else {}
        competition_id = _text(competition.get("@id"))
        if slug and slug != DEFAULT_COMPETITION:
            rejected_events.append(_archive_ref(document))
            continue
        if not slug and (not competition_id or "fifa-world-cup-2026" not in competition_id):
            rejected_events.append(_archive_ref(document))
            continue
        keys = _archive_event_keys(value)
        identity_keys = {key for key in keys if key.startswith("urn:") or key.startswith("api-football:")}
        if not identity_keys:
            invalid_events.append(_archive_ref(document))
            continue
        event_entries.append((document, identity_keys))

    parents = list(range(len(event_entries)))

    def root(index: int) -> int:
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    key_owners: dict[str, int] = {}
    for index, (_, keys) in enumerate(event_entries):
        for key in keys:
            if key in key_owners:
                left, right = root(index), root(key_owners[key])
                if left != right:
                    parents[left] = right
            else:
                key_owners[key] = index

    event_groups: dict[int, list[dict[str, Any]]] = {}
    for index, (document, _) in enumerate(event_entries):
        event_groups.setdefault(root(index), []).append(document)

    selected_events: list[tuple[str, dict[str, Any], list[dict[str, Any]]]] = []
    for documents in event_groups.values():
        all_keys = {key for document in documents for key in _archive_event_keys(_archive_value(document))}
        event_urns = sorted(key for key in all_keys if key.startswith("urn:"))
        fixture_ids = sorted(key for key in all_keys if key.startswith("api-football:"))
        fixture_key = event_urns[0] if len(event_urns) == 1 else (fixture_ids[0] if len(fixture_ids) == 1 else sorted(all_keys)[0])
        ranked = sorted(documents, key=lambda document: (
            -len(json.dumps(_archive_value(document), sort_keys=True, default=str)),
            json.dumps(_archive_value(document), sort_keys=True, separators=(",", ":"), default=str),
        ))
        selected_events.append((fixture_key, _archive_value(ranked[0]), documents))
    selected_events.sort(key=lambda item: item[0])

    total_fixtures = len(selected_events)
    batch_events = selected_events[offset:offset + batch_size]
    next_offset = offset + len(batch_events) if offset + len(batch_events) < total_fixtures else None
    warnings: list[str] = []
    missing_work: list[dict[str, Any]] = []

    def add_missing(kind: str, entity_id: str, capability: str, reason: str, *, blocked: bool = True) -> None:
        missing_work.append({
            "kind": kind,
            "entity_id": entity_id,
            "capability": capability,
            "reason": reason,
            "repair_supported": False,
            "blocked": blocked,
        })

    if invalid_inputs:
        add_missing("request", DEFAULT_COMPETITION, "valid_bounded_inputs", "Invalid numeric inputs used safe defaults: " + ", ".join(invalid_inputs))

    if truncated:
        warnings.append("Evidence reached a configured bound; absence beyond the bound is unknown.")
    if rejected_events:
        warnings.append("Some event documents were excluded because they were outside the World Cup 2026 scope.")
    for invalid_event in invalid_events:
        add_missing("event", invalid_event.get("evidence_id") or invalid_event.get("document_id") or "unknown", "stable_event_identity", "In-scope event evidence lacks a stable event URN and API-Football fixture id.")
    if total_fixtures != expected_fixture_count:
        add_missing(
            "fixture_archive",
            DEFAULT_COMPETITION,
            "event_documents",
            f"Observed {total_fixtures} stable fixtures; expected {expected_fixture_count}. Missing fixture ids are unknown without a source-backed expected id manifest.",
        )
    observed_event_urns = {
        key
        for _, _, documents in selected_events
        for document in documents
        for key in _archive_event_keys(_archive_value(document))
        if key.startswith("urn:")
    }
    for event_urn in expected_event_urns:
        if event_urn not in observed_event_urns:
            add_missing("fixture_archive", event_urn, "event_document", "Expected event id has no stored worldcup:event evidence.")

    record_indexes: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for collection, documents in by_collection.items():
        index: dict[str, list[dict[str, Any]]] = {}
        for document in documents:
            for key in _archive_event_keys(_archive_value(document)):
                index.setdefault(key, []).append(document)
        record_indexes[collection] = index

    event_team_urns = {team_urn for _, event, _ in selected_events for team_urn in _archive_event_pair(event)}
    identities = [
        document for document in by_collection.get("worldcup:identity-crosswalk", [])
        if _text(_archive_value(document).get("machina_competition_slug")) == DEFAULT_COMPETITION
        or _canonical_team_urn(_archive_identifier(document), _archive_value(document).get("name")) in event_team_urns
    ]
    identity_groups: dict[str, list[dict[str, Any]]] = {}
    for document in identities:
        identifier = _archive_identifier(document)
        if ":team:" in identifier:
            identifier = _canonical_team_urn(identifier, _archive_value(document).get("name"))
        identity_groups.setdefault(identifier, []).append(document)
    players = [document for document in identities if ":player:" in _archive_identifier(document)]
    fixture_rows: list[dict[str, Any]] = []
    event_pair_counts: dict[tuple[str, ...], int] = {}
    for _, event, _ in selected_events:
        pair = _archive_event_pair(event)
        if pair:
            event_pair_counts[pair] = event_pair_counts.get(pair, 0) + 1

    for fixture_index, (fixture_key, event, event_documents) in enumerate(selected_events):
        event_values = [_archive_value(document) for document in event_documents]
        provider_evidence = {
            provider: sorted({_text((value.get("provider_ids") or {}).get(provider)) for value in event_values if isinstance(value.get("provider_ids"), dict) and _text((value.get("provider_ids") or {}).get(provider))})
            for provider in _ARCHIVE_EVENT_PROVIDERS
        }
        provider_ids = {
            provider: values[0]
            for provider, values in provider_evidence.items()
            if len(values) == 1
        }
        start_times = sorted({_text(_first(value, "schema:startDate", "start_date", "start_time")) for value in event_values if _text(_first(value, "schema:startDate", "start_date", "start_time"))})
        statuses = sorted({_text(_first(value, "sport:status", "status")) for value in event_values if _text(_first(value, "sport:status", "status"))})
        event_urn_evidence = sorted({key for value in event_values for key in _archive_event_keys(value) if key.startswith("urn:")})
        event_pair_evidence = sorted({_archive_event_pair(value) for value in event_values if _archive_event_pair(value)})
        event_conflicts = [f"provider_ids.{provider}" for provider, values in provider_evidence.items() if len(values) > 1]
        if len(event_urn_evidence) > 1:
            event_conflicts.append("event_urn")
        if len(event_pair_evidence) > 1:
            event_conflicts.append("competitors")
        if len(start_times) > 1:
            event_conflicts.append("start_time")
        if len(statuses) > 1:
            event_conflicts.append("status")
        if event_conflicts:
            add_missing("event", fixture_key, "consistent_event_evidence", "Conflicting duplicate event evidence: " + ", ".join(event_conflicts))
        join_keys = {fixture_key, *(_archive_event_keys(event))}
        for api_football_id in provider_evidence.get("api_football", []):
            join_keys.add(f"api-football:{api_football_id}")
        event_urn = next((key for key in sorted(join_keys) if key.startswith("urn:")), "")
        row: dict[str, Any] = {
            "fixture_key": fixture_key,
            "event_urn": event_urn or None,
            "provider_ids": dict(sorted(provider_ids.items())),
            "provider_id_evidence": provider_evidence,
            "start_time": start_times[0] if len(start_times) == 1 else None,
            "status": statuses[0] if len(statuses) == 1 else None,
            "event_conflicts": event_conflicts,
            "event_evidence": [_archive_ref(document, "event_identity") for document in event_documents],
        }
        if len(event_pair_evidence) != 1:
            add_missing("event", fixture_key, "fixture_competitors", "Event evidence does not establish exactly one home/away competitor pair.")
        if _text(row["status"]) not in {"FT", "AET", "PEN"}:
            add_missing("event", fixture_key, "final_result_status", "Completed-tournament fixture lacks one unambiguous final status (FT/AET/PEN).")

        if mode in {"crosswalks", "master"}:
            event_missing = [provider for provider in _ARCHIVE_EVENT_PROVIDERS if not _text(provider_ids.get(provider))]
            team_rows = []
            for team_urn in _archive_event_pair(event):
                team_documents = identity_groups.get(team_urn, [])
                team_provider_evidence = {
                    provider: sorted({_text((_archive_value(document).get("provider_ids") or {}).get(provider)) for document in team_documents if isinstance(_archive_value(document).get("provider_ids"), dict) and _text((_archive_value(document).get("provider_ids") or {}).get(provider))})
                    for provider in _ARCHIVE_TEAM_PROVIDERS
                }
                missing = [provider for provider, values in team_provider_evidence.items() if not values]
                conflicts = [provider for provider, values in team_provider_evidence.items() if len(values) > 1]
                team_rows.append({
                    "team_urn": team_urn,
                    "evidence": [_archive_ref(document, "competitor_urn") for document in team_documents],
                    "provider_id_evidence": team_provider_evidence,
                    "missing_provider_ids": missing,
                    "conflicting_provider_ids": conflicts,
                })
                if not team_documents:
                    add_missing("crosswalk", team_urn, "team_identity", "Fixture competitor has no stored identity crosswalk.")
                else:
                    if missing:
                        add_missing("crosswalk", team_urn, "team_provider_ids", "Missing stored provider ids: " + ", ".join(missing))
                    if conflicts:
                        add_missing("crosswalk", team_urn, "consistent_team_provider_ids", "Conflicting stored provider ids: " + ", ".join(conflicts))
            if event_missing:
                add_missing("crosswalk", fixture_key, "event_provider_ids", "Missing stored provider ids: " + ", ".join(event_missing))
            row["crosswalks"] = {"event_missing_provider_ids": event_missing, "teams": team_rows}

        if mode in {"forecasts", "master"}:
            forecasts: list[dict[str, Any]] = []
            for key in join_keys:
                forecasts.extend(record_indexes.get("worldcup:model-forecast", {}).get(key, []))
            forecasts = sorted({id(item): item for item in forecasts}.values(), key=_archive_identifier)
            forecast_states = []
            kickoff = _archive_parse_time(row["start_time"])
            for document in forecasts:
                value = _archive_value(document)
                model = value.get("model") if isinstance(value.get("model"), dict) else {}
                computed_at = _text(value.get("computed_at") or model.get("computed_at")) or None
                computed = _archive_parse_time(computed_at)
                probabilities = value.get("probabilities") if isinstance(value.get("probabilities"), dict) else {}
                if computed and kickoff and computed >= kickoff:
                    state = "unsafe_post_kickoff"
                elif not computed or not kickoff:
                    state = "partial_unverified_model_time"
                elif not _archive_probabilities_valid(probabilities):
                    state = "partial_missing_probabilities"
                else:
                    state = "historical_model"
                forecast_states.append({"state": state, "computed_at": computed_at, "evidence": _archive_ref(document, "event_or_fixture_id")})
            if not forecasts:
                add_missing("forecast", fixture_key, "prematch_forecast", "No stored forecast exists. Post-match forecast regeneration is prohibited.")
            else:
                unsafe_states = sorted({item["state"] for item in forecast_states if item["state"] != "historical_model"})
                if unsafe_states:
                    add_missing("forecast", fixture_key, "prematch_forecast", "Stored forecast is not verified prematch evidence (" + ", ".join(unsafe_states) + "); preserve it for review and never overwrite it.")
                if len(forecast_states) > 1:
                    add_missing("forecast", fixture_key, "unique_prematch_forecast", "Multiple stored forecasts join to this fixture; preserve all records and resolve the duplicate evidence before claiming coverage.")
            row["forecasts"] = {"state": forecast_states[0]["state"] if len(forecast_states) == 1 else ("missing" if not forecast_states else "multiple"), "records": forecast_states}

        if mode in {"markets", "master"}:
            markets: list[tuple[dict[str, Any], str]] = []
            for key in join_keys:
                for document in record_indexes.get("worldcup:market-cache", {}).get(key, []):
                    competition_urn = _text(_archive_value(document).get("competition_urn"))
                    if competition_urn and competition_urn != COMPETITIONS[DEFAULT_COMPETITION]["urn"]:
                        continue
                    markets.append((document, "event_or_fixture_id"))
            if not markets:
                event_pair = _archive_event_pair(event)
                if event_pair and event_pair_counts.get(event_pair) == 1:
                    for document in by_collection.get("worldcup:market-cache", []):
                        market_value = _archive_value(document)
                        competition_urn = _text(market_value.get("competition_urn"))
                        if competition_urn != COMPETITIONS[DEFAULT_COMPETITION]["urn"]:
                            continue
                        related = tuple(sorted({_canonical_team_urn(item) for item in _as_list(market_value.get("related_team_urns")) if _canonical_team_urn(item)}))
                        if related == event_pair:
                            markets.append((document, "related_team_urns"))
            unique_markets = {(id(document), join): (document, join) for document, join in markets}
            market_refs = [_archive_ref(document, join) for document, join in sorted(unique_markets.values(), key=lambda item: _archive_identifier(item[0]))]
            partial = [ref["evidence_id"] for (document, _), ref in zip(sorted(unique_markets.values(), key=lambda item: _archive_identifier(item[0])), market_refs) if not _archive_market_outcomes_valid(_archive_value(document).get("outcomes"))]
            if not market_refs:
                add_missing("market", fixture_key, "fixture_market_evidence", "No stored market cache record joins to this fixture; provider availability is unknown.")
            elif partial:
                add_missing("market", fixture_key, "market_outcomes", "Joined market records lack stored outcomes: " + ", ".join(partial))
            row["markets"] = {"state": "missing" if not market_refs else ("partial" if partial else "present"), "records": market_refs, "records_without_outcomes": partial}

        if mode in {"historical", "master"}:
            historical = {}
            for collection, capability in (
                ("worldcup:injuries", "fixture_injuries"),
                ("worldcup:squads", "historical_squads"),
                ("worldcup:player-performance-context", "player_performance"),
            ):
                records: list[dict[str, Any]] = []
                for key in join_keys:
                    records.extend(record_indexes.get(collection, {}).get(key, []))
                records = sorted({id(item): item for item in records}.values(), key=_archive_identifier)
                state = _archive_record_state(collection, records)
                historical[collection] = {"state": state, "records": [_archive_ref(item, "event_or_fixture_id") for item in records]}
                if state != "complete":
                    reason = {
                        "missing": "No stored fixture-scoped archive response exists; this does not establish provider unavailability.",
                        "empty_unverified": "Stored response is empty without explicit complete-coverage evidence.",
                        "partial": "Stored response contains only partial coverage evidence.",
                        "unverified_temporal_scope": "Stored squad response lacks explicit World Cup 2026 historical scope and may represent a current roster.",
                    }.get(state, "Stored evidence is incomplete.")
                    add_missing("historical", fixture_key, capability, reason)
            row["historical"] = historical

        if mode in {"editorial", "master"}:
            recaps: list[dict[str, Any]] = []
            for key in join_keys:
                recaps.extend(record_indexes.get("worldcup:skill-match-recap", {}).get(key, []))
            recaps = sorted({id(item): item for item in recaps}.values(), key=_archive_identifier)
            valid_recaps = [item for item in recaps if isinstance(_archive_value(item).get("body"), dict) and _archive_value(item).get("body")]
            if not valid_recaps:
                add_missing("editorial", fixture_key, "evergreen_match_recap", "Final fixture has no stored non-empty recap; no content was generated by this assessment.")
            recap_state = "present" if valid_recaps else ("empty_unverified" if recaps else "missing")
            row["editorial"] = {"recap_state": recap_state, "recaps": [_archive_ref(item, "subject_urn") for item in recaps]}

        if offset <= fixture_index < offset + batch_size:
            fixture_rows.append(row)

    entity_coverage: dict[str, Any] = {}
    if mode in {"crosswalks", "master"}:
        player_rows = []
        player_groups: dict[str, list[dict[str, Any]]] = {}
        for document in players:
            player_groups.setdefault(_archive_identifier(document), []).append(document)
        for player_id, documents in sorted(player_groups.items()):
            provider_evidence = {
                provider: sorted({_text((_archive_value(document).get("provider_ids") or {}).get(provider)) for document in documents if isinstance(_archive_value(document).get("provider_ids"), dict) and _text((_archive_value(document).get("provider_ids") or {}).get(provider))})
                for provider in _ARCHIVE_PLAYER_PROVIDERS
            }
            missing = [provider for provider, values in provider_evidence.items() if not values]
            conflicts = [provider for provider, values in provider_evidence.items() if len(values) > 1]
            player_rows.append({
                "player_urn": player_id,
                "provider_id_evidence": provider_evidence,
                "missing_provider_ids": missing,
                "conflicting_provider_ids": conflicts,
                "evidence": [_archive_ref(document) for document in documents],
            })
            if missing:
                add_missing("crosswalk", player_id, "player_provider_ids", "Missing stored provider ids: " + ", ".join(missing))
            if conflicts:
                add_missing("crosswalk", player_id, "consistent_player_provider_ids", "Conflicting stored provider ids: " + ", ".join(conflicts))
        stored_player_urns = {item["player_urn"] for item in player_rows}
        if expected_player_urns:
            for player_urn in expected_player_urns:
                if player_urn not in stored_player_urns:
                    add_missing("crosswalk", player_urn, "player_identity", "Expected player id has no stored identity crosswalk.")
            player_population_status = "assessed"
        else:
            add_missing("crosswalk", DEFAULT_COMPETITION, "player_crosswalk_population", "Player population completeness cannot be established without a source-backed expected_player_urns manifest.")
            player_population_status = "not_assessed"
        entity_coverage = {
            "players": player_rows,
            "player_count": len(player_rows),
            "identity_count": len(identities),
            "player_population_status": player_population_status,
        }

    if mode in {"editorial", "master"}:
        target_players = sorted({_text(item) for item in _as_list(params.get("target_player_urns")) if _text(item)})
        spotlight_docs = by_collection.get("worldcup:skill-player-spotlight", [])
        spotlight_subjects = {
            _text(_archive_value(document).get("subject_urn")): document
            for document in spotlight_docs
            if _text(_archive_value(document).get("subject_urn"))
            and _text(_archive_value(document).get("scope")) == "world-cup-2026-tournament"
            and isinstance(_archive_value(document).get("body"), dict)
            and _archive_value(document).get("body")
        }
        if not target_players:
            warnings.append("Player spotlight coverage was not scored because no source-backed target_player_urns set was supplied.")
            add_missing("editorial", DEFAULT_COMPETITION, "spotlight_target_manifest", "Player spotlight completeness cannot be established without a source-backed target_player_urns manifest.")
        spotlight_rows = []
        for player_urn in target_players:
            document = spotlight_subjects.get(player_urn)
            spotlight_rows.append({"player_urn": player_urn, "state": "present" if document else "missing", "evidence": _archive_ref(document, "subject_urn") if document else None})
            if not document:
                add_missing("editorial", player_urn, "archived_player_spotlight", "Approved spotlight target has no stored tournament-scoped card.")
        entity_coverage["spotlights"] = spotlight_rows
        entity_coverage["spotlight_target_status"] = "assessed" if target_players else "not_assessed"

    missing_work = list({json.dumps(item, sort_keys=True): item for item in missing_work}.values())
    missing_work.sort(key=lambda item: (item["kind"], item["entity_id"], item["capability"], item["reason"]))
    if not selected_events:
        assessment_status = "unavailable"
    elif truncated or missing_work:
        assessment_status = "blocked" if any(item["blocked"] for item in missing_work) else "partial"
    else:
        assessment_status = "complete"

    data = {
        "mode": mode,
        "competition": DEFAULT_COMPETITION,
        "assessment_status": assessment_status,
        "dry_run": True,
        "mutation_capability": "disabled",
        "outcomes": {"provider_calls": 0, "forecast_computations": 0, "documents_created": 0, "documents_updated": 0},
        "evidence": {
            "received": len(raw_evidence),
            "examined": len(evidence),
            "max_evidence": max_evidence,
            "truncated": truncated,
            "counts_by_collection": {name: len(items) for name, items in sorted(by_collection.items())},
            "rejected_events": rejected_events,
            "invalid_events": invalid_events,
        },
        "fixtures": fixture_rows,
        "batch": {"offset": offset, "size": batch_size, "returned": len(batch_events), "total": total_fixtures, "next_offset": next_offset},
        "expected_fixture_count": expected_fixture_count,
        "entity_coverage": entity_coverage,
        "missing_work": missing_work,
        "warnings": warnings,
        "forecast_policy": "Preserve stored forecasts exactly. Never compute, regenerate, or overwrite a forecast after kickoff or from final results.",
    }
    if mode == "master":
        data["stages"] = [
            {"name": "crosswalks", "action": "assess_only"},
            {"name": "forecasts", "action": "assess_only"},
            {"name": "markets", "action": "assess_only"},
            {"name": "historical", "action": "assess_only"},
            {"name": "editorial", "action": "assess_only"},
        ]

    # The assessment above remains global. Only returned detail is compacted so
    # large archives cannot overflow connector-response storage.
    source_bytes = len(json.dumps(data, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8"))
    compact_report = source_bytes > 24_000
    if compact_report:
        data["warnings"].append(
            "Report details were deterministically truncated; global counts, assessment_status, observed coverage, and pagination remain complete. See array_metadata."
        )

    def compact_details(source: Any, *, aggressive: bool = False) -> tuple[Any, dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
        array_metadata: dict[str, dict[str, Any]] = {}
        mapping_metadata: dict[str, dict[str, Any]] = {}

        def array_limit(path: str) -> int | None:
            if not compact_report:
                return None
            limits = {
                "fixtures": 1 if aggressive else 2,
                "entity_coverage.players": 2 if aggressive else 4,
                "entity_coverage.spotlights": 4 if aggressive else 8,
                "missing_work": 6 if aggressive else 12,
                "evidence.rejected_events": 4 if aggressive else 8,
                "evidence.invalid_events": 4 if aggressive else 8,
                "warnings": 8 if aggressive else 12,
            }
            return limits.get(path, 2 if aggressive else 4)

        def item_limit(path: str) -> int | None:
            if not compact_report:
                return None
            if path == "fixtures":
                return 3_500 if aggressive else 5_000
            if path == "entity_coverage.players":
                return 1_250 if aggressive else 2_000
            if path == "missing_work":
                return 768 if aggressive else 1_024
            return 1_024 if aggressive else 1_536

        def visit(value: Any, path: str) -> Any:
            if isinstance(value, list):
                limit = array_limit(path)
                max_item_bytes = item_limit(path)
                returned = []
                consumed = 0
                omitted = 0
                for index, item in enumerate(value):
                    if limit is not None and len(returned) >= limit:
                        break
                    consumed = index + 1
                    candidate = visit(item, f"{path}[{len(returned)}]")
                    if max_item_bytes is not None:
                        candidate_bytes = len(json.dumps(candidate, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8"))
                        if candidate_bytes > max_item_bytes:
                            omitted += 1
                            continue
                    returned.append(candidate)
                array_metadata[path] = {
                    "total": len(value),
                    "returned": len(returned),
                    "truncated": len(returned) < len(value),
                }
                if path == "fixtures":
                    array_metadata[path]["consumed"] = consumed
                    array_metadata[path]["oversized_omitted"] = omitted
                return returned
            if isinstance(value, dict):
                if path == "evidence.counts_by_collection" and compact_report:
                    items = [
                        (key, item)
                        for key, item in sorted(value.items())
                        if len(str(key).encode("utf-8")) <= 256
                    ]
                    limit = 10 if aggressive else 20
                    returned = dict(items[:limit])
                    mapping_metadata[path] = {
                        "total": len(value),
                        "returned": len(returned),
                        "truncated": len(returned) < len(value),
                    }
                    return returned
                return {key: visit(item, f"{path}.{key}" if path else key) for key, item in value.items()}
            return value

        return visit(source, ""), array_metadata, mapping_metadata

    report_source = data
    data, array_metadata, mapping_metadata = compact_details(report_source)
    data["array_metadata"] = array_metadata
    if mapping_metadata:
        data["mapping_metadata"] = mapping_metadata
    data["report_compaction"] = {
        "applied": compact_report,
        "source_bytes": source_bytes,
        "target_bytes": 40_000,
    }

    report_bytes = len(json.dumps(data, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8"))
    if compact_report and report_bytes >= 40_000:
        data, array_metadata, mapping_metadata = compact_details(report_source, aggressive=True)
        data["array_metadata"] = array_metadata
        if mapping_metadata:
            data["mapping_metadata"] = mapping_metadata
        data["report_compaction"] = {
            "applied": True,
            "source_bytes": source_bytes,
            "target_bytes": 40_000,
        }
    # A compacted fixture page must advance only past examined rows, not the
    # original requested page. Otherwise the next cursor silently skips fixtures.
    fixture_page = data["array_metadata"]["fixtures"]
    data["batch"]["returned"] = len(data["fixtures"])
    next_offset = data["batch"]["offset"] + fixture_page["consumed"]
    data["batch"]["next_offset"] = next_offset if next_offset < data["batch"]["total"] else None
    if fixture_page["oversized_omitted"]:
        data["warnings"].append("Oversized fixture details were omitted explicitly; inspect array_metadata.fixtures.oversized_omitted and the source records.")
    return {"status": True, "data": data}


def _parse_birth_date(value: Any) -> str:
    raw = _clean_text(value)
    match = re.search(r"(\d{4})[-/.]?(\d{2})[-/.]?(\d{2})", raw)
    if match:
        return "".join(match.groups())
    year = re.search(r"\b(19\d{2}|20\d{2})\b", raw)
    return f"{year.group(1)}0000" if year else "00000000"


def _event_date(value: Any) -> str:
    raw = _clean_text(value)
    # No \b anchors: API-Football dates are full ISO ("2026-06-11T19:00:00+00:00"),
    # where the digits abut a "T" (no word boundary) — \b would drop the day/month.
    match = re.search(r"(\d{4})[-/.]?(\d{2})[-/.]?(\d{2})", raw)
    if match:
        return "".join(match.groups())
    year = re.search(r"(19\d{2}|20\d{2})", raw)
    return f"{year.group(1)}0000" if year else "00000000"


def _stable_disambiguator(provider_ids: dict[str, Any]) -> str:
    verified = [(k, str(v)) for k, v in sorted((provider_ids or {}).items()) if v not in (None, "", [], {})]
    if not verified:
        return ""
    seed = "|".join(f"{k}:{v}" for k, v in verified[:2])
    return hashlib.sha1(seed.encode()).hexdigest()[:8]


def _machina_team_urn(name: Any) -> str:
    return f"urn:machina:sport:soccer:team:{_canonical_team_slug(name)}:{_to_iso3(name)}"


def mint_event_identity(request_data: dict[str, Any]) -> dict[str, Any]:
    """Build IPTC World Cup event docs with machina URNs from API-Football fixtures."""
    params = _params(request_data)
    fixtures = _as_list(params.get("fixtures"))
    profile = competition_profile(params.get("competition_slug") or params.get("competition"))
    comp_slug = profile["slug"]
    events: list[dict[str, Any]] = []
    warnings: list[str] = []

    # Carry forward provider ids not produced by ingest (sportradar, opta, entain,
    # espn — added by the event crosswalk) from existing event docs, keyed by the
    # api-football fixture id, so a force-update re-ingest preserves them.
    event_alias = {"sportradar_event_id": "sportradar", "entain_event_id": "entain",
                   "opta_event_id": "opta", "espn_event_id": "espn"}
    event_providers = {"sportradar", "opta", "entain", "espn"}
    carry: dict[str, dict[str, str]] = {}
    for ev in _as_list(params.get("existing_events")):
        d = _unwrap(ev)
        pids = d.get("provider_ids") if isinstance(d, dict) else None
        if not isinstance(pids, dict):
            continue
        fid = _text(pids.get("api_football") or pids.get("api_football_fixture_id"))
        if not fid:
            continue
        keep = {}
        for k, v in pids.items():
            nk = event_alias.get(k, k)
            if nk in event_providers and _text(v):
                keep[nk] = _text(v)
        if keep:
            carry[fid] = keep

    for f in fixtures:
        if not isinstance(f, dict):
            continue
        fixture = f.get("fixture", {}) if isinstance(f.get("fixture"), dict) else {}
        teams = f.get("teams", {}) if isinstance(f.get("teams"), dict) else {}
        home = teams.get("home", {}) if isinstance(teams.get("home"), dict) else {}
        away = teams.get("away", {}) if isinstance(teams.get("away"), dict) else {}
        venue = fixture.get("venue", {}) if isinstance(fixture.get("venue"), dict) else {}

        fixture_id = _text(fixture.get("id"))
        home_name = _text(home.get("name"))
        away_name = _text(away.get("name"))
        if not fixture_id or not home_name or not away_name:
            warnings.append("skipped fixture missing id/home/away")
            continue

        date_iso = _text(fixture.get("date"))
        event_urn = (
            f"urn:machina:sport:{profile['sport']}:event:"
            f"{_canonical_team_slug(home_name)}-vs-{_canonical_team_slug(away_name)}:{_event_date(date_iso)}:{profile['code']}"
        )
        # Canonical competition URN from the registry — must match the competition
        # crosswalk doc and the market cache (api-football's league name would mint
        # a different, dangling slug).
        comp_name = profile["name"]
        comp_urn = profile["urn"]

        venue_name = _text(venue.get("name"))
        venue_block: dict[str, Any] = {
            "@type": "sport:Venue",
            "name": venue_name or None,
            "schema:addressLocality": _text(venue.get("city")) or None,
        }
        if venue_name:
            venue_block["@id"] = (
                f"urn:machina:sport:soccer:venue:{_slugify(venue_name)}:"
                f"{_to_iso3(venue.get('city') or venue.get('country') or '')}"
            )

        doc = {
            "metadata": {"event_urn": event_urn},
            "@context": {
                "sport": "https://www.sportschema.org/ontologies/sport#",
                "schema": "https://schema.org/",
                "machina": "https://schema.machina.gg/sports#",
            },
            "@id": event_urn,
            "id": event_urn,
            "_id": event_urn,
            "@type": ["sport:Event", "schema:SportsEvent"],
            "name": f"{home_name} vs {away_name} - {comp_name}",
            "schema:startDate": date_iso or None,
            "sport:status": _text((fixture.get("status") or {}).get("short")) or None,
            "sport:competition": {"@id": comp_urn, "@type": "sport:Competition", "name": comp_name},
            "sport:venue": venue_block,
            "sport:competitors": [
                {"@type": "sport:Team", "@id": _machina_team_urn(home_name), "name": home_name,
                 "sport:qualifier": "home", "schema:logo": _text(home.get("logo")) or None},
                {"@type": "sport:Team", "@id": _machina_team_urn(away_name), "name": away_name,
                 "sport:qualifier": "away", "schema:logo": _text(away.get("logo")) or None},
            ],
            # provider_ids holds ONLY each provider's id for THIS object (the event):
            # api_football = the fixture id. Team/league/venue ids are resolved
            # relationally (competitors -> team crosswalk, competition).
            "provider_ids": {
                "api_football": fixture_id,
            },
            "machina_competition_slug": comp_slug,
        }
        # Capture the SCORE from the fixture goals. api-football's get-fixtures
        # returns goals for in-play AND finished fixtures; without this the daily
        # ingest wrote sport:status=FT but NO live_score, so finished matches
        # looked score-less downstream (only the live=all refresh ever set a
        # score, so a match never seen in-play stayed scoreless — and its
        # scoreless ingest doc competed with the live-captured one). Only set
        # when both goals are present (unplayed NS fixtures have null goals).
        goals = f.get("goals") if isinstance(f.get("goals"), dict) else {}
        gh, ga = goals.get("home"), goals.get("away")
        if gh is not None and ga is not None:
            doc["live_score"] = {
                "home": gh,
                "away": ga,
                "elapsed": (fixture.get("status") or {}).get("elapsed"),
            }
        # API-Football tags knockout fixtures via league.round (e.g. "Semi-finals",
        # "Final"). Carry it into the canonical doc as top-level round/stage so the
        # schedule view can read it back — but never add null keys for group games
        # where the round label is absent.
        league = f.get("league") if isinstance(f.get("league"), dict) else {}
        round_name = _text(league.get("round"))
        if round_name:
            doc["round"] = round_name
            doc["stage"] = round_name
        for k, v in carry.get(fixture_id, {}).items():
            doc["provider_ids"].setdefault(k, v)
        events.append(doc)

    if not events:
        warnings.append("No fixtures supplied.")
    return {
        "status": True,
        "data": {"sport_schema_events": events, "events": events, "count": len(events), "warnings": warnings},
    }


_CROSSWALK_PROVIDERS = ["api_football", "espn", "transfermarkt", "sportradar", "opta", "entain"]
_CANONICAL_CROSSWALK_PROVIDERS = {"api_football", "espn"}


def merge_provider_entities(request_data: dict[str, Any]) -> dict[str, Any]:
    """Merge per-provider national-team lists ({provider}_teams) into crosswalk items, joined by iso3."""
    params = _params(request_data)
    canon: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    summary: dict[str, int] = {}

    for provider in _CROSSWALK_PROVIDERS:
        teams = _as_list(params.get(f"{provider}_teams"))
        count = 0
        for t in teams:
            if not isinstance(t, dict):
                continue
            name = _text(t.get("name"))
            tid = _text(t.get("id"))
            if not name or not tid:
                continue
            iso = _to_iso3(name)
            key = iso if iso != "unk" else _slugify(name)
            if key not in canon:
                if provider not in _CANONICAL_CROSSWALK_PROVIDERS:
                    continue
                canon[key] = {"name": name, "provider_ids": {}}
                order.append(key)
            if provider == "api_football":
                canon[key]["name"] = name
            canon[key]["provider_ids"][provider] = tid
            count += 1
        if teams:
            summary[provider] = count

    items = [
        {"type": "team", "name": canon[k]["name"], "country": canon[k]["name"],
         "provider_ids": canon[k]["provider_ids"]}
        for k in order
    ]
    warnings = [] if items else ["No provider team lists supplied."]
    return {
        "status": True,
        "data": {"items": items, "count": len(items), "provider_summary": summary, "warnings": warnings},
    }


def _name_tokens(name: Any) -> tuple[str, str]:
    """(lastname_slug, first_initial) from a free-form player name."""
    toks = [t for t in _slugify(name).split("-") if t]
    if not toks:
        return ("", "")
    return (toks[-1], toks[0][:1])


def _is_full_name(name: Any) -> bool:
    """True if name reads as a full name, not an initial form like 'N. de la Cruz'."""
    parts = _text(name).split()
    return len(parts) >= 2 and "." not in parts[0] and len(parts[0]) > 1


def _team_maps(teams: list[Any]) -> dict[str, dict]:
    """provider key -> {provider_id: teaminfo} from team-crosswalk docs."""
    maps: dict[str, dict] = {"api_football": {}, "opta": {}, "espn": {}, "sportradar": {}}
    for t in teams:
        if not isinstance(t, dict):
            continue
        pids = t.get("provider_ids") or {}
        info = {
            "urn": _canonical_team_urn(_first(t, "_id", "@id", "id"), t.get("name")),
            "name": _text(t.get("name")),
            "iso3": _to_iso3(t.get("country") or t.get("name")),
        }
        for prov in maps:
            if pids.get(prov):
                maps[prov][_text(pids[prov])] = info
    return maps


def _flatten_foreach(raw: Any) -> list[Any]:
    """Normalize a foreach output (single dict, list, or list-of-lists) to a flat list."""
    if isinstance(raw, dict):
        return [raw]
    out: list[Any] = []
    for r in raw or []:
        out.extend(r) if isinstance(r, list) else out.append(r)
    return out


def build_player_crosswalk(request_data: dict[str, Any]) -> dict[str, Any]:
    """Build WC squad-player crosswalk docs (api-football is the source; other providers add ids).

    Params:
      - teams: team-crosswalk docs (for team-id -> team URN/iso3 maps)
      - af_squads: list of api-football /players/squads responses (canonical player set)
      - af_players: list of api-football /players responses (birth date + nationality, joined by id)
      - opta_squads: opta squads response (opta ids by team + lastname + first-initial)
      - espn_rosters: list of sports-skills get_team_profile responses (espn ids, same match)
      - existing_players: existing crosswalk player docs; provider ids not produced here
        (entain, transfermarkt) are carried forward by api-football id across re-syncs
    """
    params = _params(request_data)
    maps = _team_maps(_as_list(params.get("teams")))
    by_af, by_opta, by_espn = maps["api_football"], maps["opta"], maps["espn"]
    by_sr = maps["sportradar"]
    canon: dict[tuple, dict[str, Any]] = {}
    order: list[tuple] = []
    summary = {"api_football": 0, "opta": 0, "espn": 0, "sportradar": 0,
               "with_dob": 0, "excluded_no_dob": 0}

    # Canonical set + team link from api-football squads.
    for resp in _flatten_foreach(params.get("af_squads")):
        data = _unwrap(resp)
        for entry in (data.get("response", []) if isinstance(data, dict) else []):
            if not isinstance(entry, dict):
                continue
            tinfo = by_af.get(_text((entry.get("team") or {}).get("id")))
            if not tinfo:
                continue
            for p in entry.get("players", []) or []:
                if not isinstance(p, dict):
                    continue
                name, pid = _text(p.get("name")), _text(p.get("id"))
                if not name or not pid:
                    continue
                last, fi = _name_tokens(name)
                key = (tinfo["iso3"], last, fi)
                if key not in canon:
                    canon[key] = {"name": name, "team": tinfo,
                                  "position": _text(p.get("position")), "provider_ids": {}}
                    order.append(key)
                canon[key]["provider_ids"]["api_football"] = pid
                summary["api_football"] += 1

    # Birth date + nationality + full name from api-football /players, joined by id.
    dob_by_id: dict[str, dict[str, Any]] = {}
    for resp in _flatten_foreach(params.get("af_players")):
        data = _unwrap(resp)
        for entry in (data.get("response", []) if isinstance(data, dict) else []):
            player = entry.get("player") if isinstance(entry, dict) else None
            if not isinstance(player, dict) or not player.get("id"):
                continue
            first, last = _text(player.get("firstname")), _text(player.get("lastname"))
            dob_by_id[_text(player["id"])] = {
                "dob": _text((player.get("birth") or {}).get("date")),
                "nationality": _text(player.get("nationality")),
                "name": _text(player.get("name")),
                "full": (first + " " + last).strip(),
            }

    # Opta ids by team + lastname + first-initial.
    opta = _unwrap(params.get("opta_squads"))
    for sq in (opta.get("squad", []) if isinstance(opta, dict) else []):
        if not isinstance(sq, dict):
            continue
        tinfo = by_opta.get(_text(sq.get("contestantId")))
        if not tinfo:
            continue
        for person in sq.get("person", []) or []:
            if not isinstance(person, dict) or _lower(person.get("type")) not in ("player", ""):
                continue
            key = (tinfo["iso3"], _slugify(person.get("lastName")), _slugify(person.get("firstName"))[:1])
            if key in canon and _text(person.get("id")):
                canon[key]["provider_ids"]["opta"] = _text(person.get("id"))
                summary["opta"] += 1

    # ESPN ids (sports-skills get_team_profile), same name match.
    for resp in _flatten_foreach(params.get("espn_rosters")):
        data = _unwrap(resp)
        tinfo = by_espn.get(_text((data.get("team") or {}).get("id"))) if isinstance(data, dict) else None
        if not tinfo:
            continue
        for p in data.get("players", []) or []:
            if not isinstance(p, dict):
                continue
            last, fi = _name_tokens(_first(p, "name", "full_name", "display_name"))
            key = (tinfo["iso3"], last, fi)
            if key in canon and _text(p.get("id")):
                canon[key]["provider_ids"]["espn"] = _text(p.get("id"))
                summary["espn"] += 1

    # Sportradar ids (competitor profile squads). Names are "Lastname, Firstname".
    for resp in _flatten_foreach(params.get("sportradar_rosters")):
        data = _unwrap(resp)
        tinfo = by_sr.get(_text((data.get("competitor") or {}).get("id"))) if isinstance(data, dict) else None
        if not tinfo:
            continue
        for p in data.get("players", []) or []:
            if not isinstance(p, dict):
                continue
            nm = _text(p.get("name"))
            if "," in nm:
                last_raw, first_raw = nm.split(",", 1)
                last, fi = _slugify(last_raw), _slugify(first_raw)[:1]
            else:
                last, fi = _name_tokens(nm)
            key = (tinfo["iso3"], last, fi)
            if key in canon and _text(p.get("id")):
                canon[key]["provider_ids"]["sportradar"] = _text(p.get("id"))
                summary["sportradar"] += 1

    # Carry forward provider ids this build does not itself produce (e.g. entain,
    # transfermarkt) from existing crosswalk docs, joined by api-football id, so a
    # force-update re-sync preserves them instead of dropping them.
    produced = {"api_football", "opta", "espn", "sportradar"}
    key_alias = {"api_football_player_id": "api_football",
                 "entain_player_id": "entain",
                 "transfermarkt_player_id": "transfermarkt"}
    carry: dict[str, dict[str, str]] = {}
    for doc in _flatten_foreach(params.get("existing_players")):
        d = _unwrap(doc)
        pids = d.get("provider_ids") if isinstance(d, dict) else None
        if not isinstance(pids, dict):
            continue
        af = _text(pids.get("api_football") or pids.get("api_football_player_id"))
        if not af:
            continue
        for k, v in pids.items():
            nk = key_alias.get(k, k)
            if nk not in produced and _text(v):
                carry.setdefault(af, {})[nk] = _text(v)

    items: list[dict[str, Any]] = []
    for k in order:
        c = canon[k]
        af_id = c["provider_ids"].get("api_football", "")
        for nk, v in carry.get(af_id, {}).items():
            c["provider_ids"].setdefault(nk, v)
        meta = dob_by_id.get(c["provider_ids"].get("api_football", ""), {})
        dob8 = _parse_birth_date(meta.get("dob"))
        # A player URN's disambiguator is the birth date — without one the URN is
        # ambiguous, so skip the player rather than mint a 00000000 placeholder.
        if dob8 == "00000000":
            summary["excluded_no_dob"] += 1
            continue
        summary["with_dob"] += 1
        # Pick the fullest available name: a non-abbreviated squad/profile name,
        # else firstname+lastname (profiles abbreviates the `name` field).
        display_name = next(
            (n for n in (c["name"], meta.get("name")) if _is_full_name(n)),
            meta.get("full") or meta.get("name") or c["name"],
        )
        urn = f"urn:machina:sport:soccer:player:{_slugify(display_name)}:{dob8}:{c['team']['iso3']}"
        items.append({
            "metadata": {"entity_urn": urn},
            "@context": {
                "sport": "https://www.sportschema.org/ontologies/sport#",
                "schema": "https://schema.org/",
                "machina": "https://schema.machina.gg/sports#",
            },
            "@id": urn,
            "id": urn,
            "_id": urn,
            "@type": ["sport:IdentityCrosswalk", "sport:Player"],
            "name": display_name,
            "position": c["position"] or None,
            "tournament_position": c["position"] or None,
            "position_source": "api-football-tournament-squad" if c["position"] else None,
            "birth_date": meta.get("dob") or None,
            "nationality": meta.get("nationality") or None,
            "team": {"@id": c["team"]["urn"], "name": c["team"]["name"]},
            "provider_ids": c["provider_ids"],
            "machina_competition_slug": "world-cup-2026",
            "mapping_status": {"verified_ids_only": True},
        })

    warnings = [] if items else ["No api-football squad players supplied."]
    return {
        "status": True,
        "data": {"normalized_items": items, "count": len(items),
                 "provider_summary": summary, "warnings": warnings},
    }


def build_event_crosswalk(request_data: dict[str, Any]) -> dict[str, Any]:
    """Attach sportradar + entain event ids to canonical WC event docs (matched by team pair).

    Params:
      - events: canonical worldcup:event values (each has sport:competitors[].@id team URNs)
      - teams: team-crosswalk docs (for sportradar/entain/opta provider-id -> team URN maps)
      - sportradar_schedule: sportradar /seasons/{id}/schedules.json response(s)
      - entain_fixtures: bwin fixtures response(s)
      - opta_schedule: opta tournamentschedule response(s) (matchDate[].match[])
    """
    params = _params(request_data)
    by_sr: dict[str, str] = {}
    by_entain: dict[str, str] = {}
    by_opta: dict[str, str] = {}
    for t in _as_list(params.get("teams")):
        if not isinstance(t, dict):
            continue
        pids = t.get("provider_ids") or {}
        urn = _text(_first(t, "_id", "@id", "id"))
        if pids.get("sportradar"):
            by_sr[_text(pids["sportradar"])] = urn
        if pids.get("entain"):
            by_entain[_text(pids["entain"])] = urn
        if pids.get("opta"):
            by_opta[_text(pids["opta"])] = urn

    by_pair: dict[frozenset, dict[str, Any]] = {}
    out: list[dict[str, Any]] = []
    for ev in _as_list(params.get("events")):
        if not isinstance(ev, dict):
            continue
        # Overwrite (not setdefault): the doc-store upsert keys on (metadata, name),
        # so every writer MUST emit the SAME metadata or a stray/empty metadata on
        # the loaded value forks a duplicate event doc under a different key.
        ev["metadata"] = {"event_urn": _text(_first(ev, "_id", "@id", "id"))}
        out.append(ev)
        urns = [_text(c.get("@id")) for c in (ev.get("sport:competitors") or [])
                if isinstance(c, dict) and c.get("@id")]
        if len(urns) == 2:
            by_pair[frozenset(urns)] = ev

    summary = {"events": len(out), "sportradar": 0, "entain": 0, "opta": 0}

    for resp in _flatten_foreach(params.get("opta_schedule")):
        data = _unwrap(resp)
        for md in (data.get("matchDate", []) if isinstance(data, dict) else []):
            for m in (md.get("match", []) if isinstance(md, dict) else []):
                if not isinstance(m, dict):
                    continue
                mid = _text(m.get("id"))
                urns = [by_opta.get(_text(m.get("homeContestantId"))),
                        by_opta.get(_text(m.get("awayContestantId")))]
                urns = [u for u in urns if u]
                if not mid or len(urns) != 2:
                    continue
                ev = by_pair.get(frozenset(urns))
                if ev is not None and "opta" not in (ev.get("provider_ids") or {}):
                    ev.setdefault("provider_ids", {})["opta"] = mid
                    summary["opta"] += 1

    for resp in _flatten_foreach(params.get("sportradar_schedule")):
        data = _unwrap(resp)
        for item in (data.get("schedules", []) if isinstance(data, dict) else []):
            se = item.get("sport_event", {}) if isinstance(item, dict) else {}
            sid = _text(se.get("id"))
            urns = [by_sr.get(_text(c.get("id"))) for c in (se.get("competitors") or [])]
            urns = [u for u in urns if u]
            if not sid or len(urns) != 2:
                continue
            ev = by_pair.get(frozenset(urns))
            if ev is not None and "sportradar" not in (ev.get("provider_ids") or {}):
                ev.setdefault("provider_ids", {})["sportradar"] = sid
                summary["sportradar"] += 1

    for resp in _flatten_foreach(params.get("entain_fixtures")):
        data = _unwrap(resp)
        for fx in (data.get("items", []) if isinstance(data, dict) else []):
            if not isinstance(fx, dict):
                continue
            fid = fx.get("id")
            eid = _text(fid.get("entityId") if isinstance(fid, dict) else fid)
            urns = [by_entain.get(_text(p.get("id"))) for p in (fx.get("participants") or [])]
            urns = [u for u in urns if u]
            if not eid or len(urns) != 2:
                continue
            ev = by_pair.get(frozenset(urns))
            if ev is not None and "entain" not in (ev.get("provider_ids") or {}):
                ev.setdefault("provider_ids", {})["entain"] = eid
                summary["entain"] += 1

    return {
        "status": True,
        "data": {"normalized_items": out, "count": len(out), "provider_summary": summary},
    }


WC_COMPETITION_URN = "urn:machina:sport:soccer:competition:fifa-world-cup-2026:wor"

# Market team-name variants -> canonical team name slug (as used in team URNs).
_MARKET_TEAM_ALIASES = {
    "czech-republic": "czechia",
    "korea": "south-korea", "korea-republic": "south-korea",
    "turkey": "turkiye",
    "cote-d-ivoire": "ivory-coast", "cote-divoire": "ivory-coast",
    "dr-congo": "congo-dr", "drc": "congo-dr", "democratic-republic-of-congo": "congo-dr",
    "united-states": "usa", "united-states-of-america": "usa",
    "bosnia": "bosnia-herzegovina", "bosnia-and-herzegovina": "bosnia-herzegovina",
    "cape-verde": "cape-verde-islands",
}


def _market_team_index(teams: list[Any]) -> list[tuple]:
    """(match_slug, team_urn) pairs, longest-first, including name aliases."""
    canon_to_urn: dict[str, str] = {}
    index: list[tuple] = []
    for t in teams:
        if not isinstance(t, dict):
            continue
        urn = _canonical_team_urn(_first(t, "_id", "@id", "id"), t.get("name"))
        name_slug = _canonical_team_slug(t.get("name"))
        if not urn or not name_slug:
            continue
        canon_to_urn[name_slug] = urn
        index.append((name_slug, urn))
    for alias, canon in _MARKET_TEAM_ALIASES.items():
        if canon in canon_to_urn:
            index.append((alias, canon_to_urn[canon]))
    index.sort(key=lambda x: len(x[0]), reverse=True)
    return index


def _fuzzy_slug_in_text(slug: str, text_slug: str, threshold: float = 0.88) -> bool:
    """True if `slug` closely matches an n-gram window of the dashed text.

    Conservative (default 0.88) so near-but-distinct nations do NOT cross-match
    (iran/iraq=0.75, niger/nigeria=0.83) while real typos do (england/ngland=0.92).
    """
    words = [w for w in slug.split("-") if w]
    tokens = [t for t in text_slug.split("-") if t]
    n = len(words)
    if n == 0 or len(tokens) < n:
        return False
    best = 0.0
    for i in range(len(tokens) - n + 1):
        window = "-".join(tokens[i:i + n])
        ratio = difflib.SequenceMatcher(None, slug, window).ratio()
        if ratio > best:
            best = ratio
    return best >= threshold


def _match_team_urns(text_slug: str, index: list[tuple]) -> list[str]:
    found: list[str] = []
    # Primary: exact, word-boundary substring match (unchanged).
    for slug, urn in index:
        if slug and urn not in found and re.search(r"(^|-)" + re.escape(slug) + r"($|-)", text_slug):
            found.append(urn)
    # Fallback: only to fill a likely 2-team market the exact pass missed (e.g. a
    # minor spelling variant not in the alias map). Adds at most up to 2 total,
    # never removes, so existing exact matches are untouched.
    if len(found) < 2:
        for slug, urn in index:
            if urn in found:
                continue
            if _fuzzy_slug_in_text(slug, text_slug):
                found.append(urn)
                if len(found) >= 2:
                    break
    return found


def link_market_entities(request_data: dict[str, Any]) -> dict[str, Any]:
    """Attach competition_urn + related_team_urns + event_urn to normalized markets.

    Params:
      - markets: normalized market records (from normalize_market_sources)
      - teams: team-crosswalk docs (name -> URN, with aliases)
      - events: worldcup:event docs (team-pair -> event_urn)
    All markets here have already passed the World Cup relevance gate, so the
    competition is always the canonical WC competition.
    """
    params = _params(request_data)
    index = _market_team_index(_as_list(params.get("teams")))
    # iso3 -> urn, to resolve Polymarket game slugs (fifwc-<a>-<b>-<date>) whose
    # titles name only one team (the other is an abbreviated iso3 code).
    iso3_to_urn: dict[str, str] = {}
    for t in _as_list(params.get("teams")):
        if isinstance(t, dict):
            urn = _text(_first(t, "_id", "@id", "id"))
            if urn:
                iso3_to_urn[urn.split(":")[-1]] = urn
    by_pair: dict[frozenset, str] = {}
    for ev in _as_list(params.get("events")):
        if not isinstance(ev, dict):
            continue
        urns = [_canonical_team_urn(c.get("@id"), c.get("name")) for c in (ev.get("sport:competitors") or [])
                if isinstance(c, dict) and c.get("@id")]
        if len(urns) == 2:
            by_pair[frozenset(urns)] = _canonical_event_urn(_first(ev, "_id", "@id", "id"))

    markets = _as_list(params.get("markets"))
    summary = {"markets": len(markets), "with_team": 0, "with_event": 0}
    for m in markets:
        if not isinstance(m, dict):
            continue
        text = " ".join([
            _text(m.get("title")), _text(m.get("slug")),
            " ".join(_text(o.get("name")) for o in (m.get("outcomes") or []) if isinstance(o, dict)),
        ])
        related = _match_team_urns(_slugify(text), index)
        # Polymarket game legs name only one team; recover the pair from the
        # fifwc-<a>-<b>-<date> slug's two iso3 codes so event_urn resolves.
        if len(related) < 2:
            slug_match = re.match(r"fifwc-([a-z]{3})-([a-z]{3})-\d", _lower(m.get("slug")))
            if slug_match:
                pair = [iso3_to_urn.get(slug_match.group(1)), iso3_to_urn.get(slug_match.group(2))]
                pair = [u for u in pair if u]
                if len(pair) == 2:
                    related = pair
        m["competition_urn"] = WC_COMPETITION_URN
        m["related_team_urns"] = related
        m["event_urn"] = by_pair.get(frozenset(related)) if len(related) == 2 else None
        if related:
            summary["with_team"] += 1
        if m["event_urn"]:
            summary["with_event"] += 1
    return {
        "status": True,
        "data": {"normalized_markets": markets, "count": len(markets), "provider_summary": summary},
    }


def build_market_snapshots(request_data: dict[str, Any]) -> dict[str, Any]:
    """Build append-only price snapshots from linked markets (one per market per hour).

    Snapshot id = "{cache_id}:{YYYY-MM-DDTHH}" so the 30-min market sync writes at
    most one row per market per hour (last write in the hour wins) — a bounded
    hourly price/volume time series for movement detection.
    """
    params = _params(request_data)
    snapshots: list[dict[str, Any]] = []
    for m in _as_list(params.get("markets")):
        if not isinstance(m, dict):
            continue
        # Never snapshot an unreliable quote — a degenerate baseline (e.g. a thin
        # outright series stuck at 1.0) would otherwise produce a fake mover later.
        if m.get("price_quality") == "unreliable":
            continue
        cid = _text(m.get("cache_id") or m.get("id"))
        if not cid:
            continue
        ts = _text(m.get("fetched_at")) or _now_iso()
        hour = ts[:13]  # "2026-06-06T15"
        snap_id = f"{cid}:{hour}"
        outs = [{"name": _text(o.get("name")), "price": o.get("price")}
                for o in (m.get("outcomes") or []) if isinstance(o, dict)]
        primary = outs[0] if outs else {}
        snapshots.append({
            "metadata": {"snapshot_id": snap_id},
            "_id": snap_id, "id": snap_id,
            "cache_id": cid,
            "source": _text(m.get("source")),
            "title": _text(m.get("title")),
            "ts": ts,
            "hour": hour,
            "primary_name": primary.get("name"),
            "primary_price": primary.get("price"),
            "outcomes": outs,
            "volume": m.get("volume"),
            "liquidity": m.get("liquidity"),
            "event_urn": m.get("event_urn"),
            "competition_urn": m.get("competition_urn"),
            "related_team_urns": m.get("related_team_urns") or [],
        })
    return {"status": True, "data": {"snapshots": snapshots, "count": len(snapshots)}}


def compute_market_movers(request_data: dict[str, Any]) -> dict[str, Any]:
    """Rank markets by price movement vs the earliest snapshot in the window.

    Params:
      - markets: current market-cache records
      - snapshots: market-snapshot rows already filtered to the lookback window
      - limit: max movers to return
    Baseline = oldest snapshot per cache_id in the supplied window; delta =
    current primary-outcome price - baseline price.
    """
    params = _params(request_data)
    try:
        limit = int(params.get("limit") or 20)
    except (TypeError, ValueError):
        limit = 20

    baseline: dict[str, dict[str, Any]] = {}
    for s in _as_list(params.get("snapshots")):
        if not isinstance(s, dict):
            continue
        cid = _text(s.get("cache_id"))
        ts = _text(s.get("ts"))
        if not cid or s.get("primary_price") is None:
            continue
        cur = baseline.get(cid)
        if cur is None or (ts and ts < cur["ts"]):
            baseline[cid] = {"ts": ts, "price": _to_float(s.get("primary_price"))}

    movers: list[dict[str, Any]] = []
    for m in _as_list(params.get("markets")):
        if not isinstance(m, dict):
            continue
        # Skip thin/stale books with unreliable quotes (e.g. degenerate outright
        # series) so they don't surface as fake movers.
        if m.get("price_quality") == "unreliable":
            continue
        cid = _text(m.get("cache_id") or m.get("id"))
        outs = m.get("outcomes") or []
        base = baseline.get(cid)
        if not cid or not outs or not base:
            continue
        price_now = _to_float((outs[0] or {}).get("price"))
        delta = round(price_now - base["price"], 4)
        movers.append({
            "cache_id": cid,
            "title": _text(m.get("title")),
            "source": _text(m.get("source")),
            "outcome": _text((outs[0] or {}).get("name")),
            "price_now": price_now,
            "price_then": base["price"],
            "delta": delta,
            "abs_delta": abs(delta),
            "since": base["ts"],
            "volume": m.get("volume"),
            "event_urn": m.get("event_urn"),
            "related_team_urns": m.get("related_team_urns") or [],
        })

    movers.sort(key=lambda x: x["abs_delta"], reverse=True)
    movers = movers[:limit]
    return {"status": True, "data": {"movers": movers, "count": len(movers)}}


def _team_slug_from_urn(urn: Any) -> str:
    """Team slug segment of a canonical team URN (…:team:<slug>:<iso3>)."""
    parts = _text(urn).split(":")
    return parts[-2] if len(parts) >= 2 else ""


def _market_subject(market: dict[str, Any]) -> str:
    """Discriminating subject of a market: a team name, or 'draw'.

    Kalshi game legs carry the team in the first outcome name ("Reg Time:
    Mexico" / "Tie"); Polymarket legs carry it in the question ("Will Mexico
    win …" / "… end in a draw?"). Both reduce to the subject the YES side bets.
    """
    name0 = _lower((market.get("outcomes") or [{}])[0].get("name")).replace("reg time:", "").strip()
    if name0 and name0 not in ("yes", "no"):
        return name0
    title = _lower(market.get("title"))
    if "draw" in title or "tie" in title:
        return "draw"
    m = re.search(r"will\s+(.+?)\s+(?:win|reach|advance)", title)
    if m:
        return m.group(1).strip()
    slug = _lower(market.get("slug"))
    return slug.rsplit("-", 1)[-1] if slug else ""


def _pair_bucket(market: dict[str, Any]) -> str | None:
    """Canonical pairing bucket: a related team URN, 'DRAW', or None (unpairable).

    Buckets come from related_team_urns (already alias-resolved by
    link_market_entities), so this only has to pick WHICH related team the
    market's YES refers to — by the discriminating subject text.
    """
    subject = _market_subject(market)
    if "draw" in subject or "tie" in subject:
        return "DRAW"
    related = [u for u in (market.get("related_team_urns") or []) if u]
    if not related:
        return None
    if len(related) == 1:
        return related[0]
    subj_slug = _slugify(subject)
    subj_slug = _MARKET_TEAM_ALIASES.get(subj_slug, subj_slug)
    best, best_ratio = None, 0.0
    # Longest team slug first so a team whose slug is a prefix of another in the
    # same fixture (guinea / guinea-bissau, congo / congo-dr) can't shadow the
    # more specific match in the `team_slug in subj_slug` substring branch.
    for urn in sorted(related, key=lambda u: len(_team_slug_from_urn(u)), reverse=True):
        team_slug = _team_slug_from_urn(urn)
        # iso3 is the trailing URN segment (…:team:mexico:mex). Cached Kalshi
        # game legs name the YES side "Yes", so the only discriminator is the
        # ticker suffix (…-MEX) the slug carries — match it against the iso3.
        iso3 = _text(urn).split(":")[-1]
        if not team_slug:
            continue
        if subj_slug in (team_slug, iso3) or team_slug in subj_slug:
            return urn
        ratio = difflib.SequenceMatcher(None, team_slug, subj_slug).ratio()
        if ratio > best_ratio:
            best_ratio, best = ratio, urn
    return best if best_ratio >= 0.85 else None


def _is_match_result(market: dict[str, Any]) -> bool:
    """True for win/draw/win markets. Spreads, totals, halves and progress lines are linked to
    the same event and can name a team as the outcome, but price something else."""
    market_type = _lower(market.get("market_type"))
    if market_type.startswith("advance"):
        return False
    source = _lower(market.get("source"))
    if source == "polymarket":
        return market_type in ("", "moneyline")
    if source == "kalshi":
        # Kalshi's own type is only "binary"; the ticker series says what the market is about.
        ticker = _text(_first(market, "source_market_id", "slug", "cache_id")).upper().split(":")[-1]
        return not ticker.startswith("KX") or ticker.split("-")[0].endswith("GAME")
    return True


def _match_result_outcomes(market: dict[str, Any]) -> list[dict[str, Any]]:
    """Outcomes of a win/draw/win market, a bare "Yes" renamed to the side it backs. Empty for other markets."""
    if not _is_match_result(market):
        return []
    outcomes = [o for o in _as_list(market.get("outcomes")) if isinstance(o, dict)]
    if not any(_lower(o.get("name")) == "yes" for o in outcomes):
        return outcomes
    side = _pair_bucket(market)
    if side is None:
        return outcomes
    name = "Draw" if side == "DRAW" else _team_slug_from_urn(side)
    return [{**o, "name": name} if _lower(o.get("name")) == "yes" else o for o in outcomes]


def pair_cross_source(request_data: dict[str, Any]) -> dict[str, Any]:
    """Pair normalized markets across Kalshi/Polymarket and report cross-source edges.

    Pairs on the canonical event_urn (games) or market_type round (advance
    markets) already stamped by link_market_entities — no dependency on
    sports-skills match_markets. Game groups (mutually exclusive home/away/draw)
    are de-vigged so each source's YES prices sum to 1.0 before comparison;
    advance markets are independent binaries and are NOT de-vigged (fair == raw).
    Unreliable quotes are dropped so thin/stale books can't throw fake edges.
    edge_bps = (poly_fair - kalshi_fair) * 10000, computed from the displayed
    (4dp) fair probabilities. Read-only / informational — not betting advice.

    Params:
      - markets: linked WorldCupMarket[] (carry event_urn / related_team_urns)
      - min_edge_bps: floor for reporting a row that HAS an edge (default 0)
      - limit: max pairs (default 100)
    """
    params = _params(request_data)
    try:
        min_edge_bps = int(params.get("min_edge_bps") or 0)
    except (TypeError, ValueError):
        min_edge_bps = 0
    try:
        limit = max(1, min(int(params.get("limit") or 100), 500))
    except (TypeError, ValueError):
        limit = 100

    markets = [m for m in _as_list(params.get("markets"))
               if isinstance(m, dict) and m.get("price_quality") != "unreliable"]

    # group_key -> {"kind", "by_source": {source: {bucket: yes_price}}}
    groups: dict[tuple, dict[str, Any]] = {}
    for m in markets:
        bucket = _pair_bucket(m)
        if bucket is None:
            continue
        event_urn = _text(m.get("event_urn"))
        mtype = _lower(m.get("market_type"))
        if event_urn and _is_match_result(m):
            group_key, kind = ("game", event_urn), "game"
        elif mtype.startswith("advance"):
            group_key, kind = ("advance", mtype), "advance"
        else:
            continue  # outright futures / props — no cross-source counterpart
        price = _yes_price(m)
        if price is None:
            continue
        g = groups.setdefault(group_key, {"kind": kind, "by_source": {}})
        g["by_source"].setdefault(_text(m.get("source")), {})[bucket] = price

    pairs: list[dict[str, Any]] = []
    for group_key, g in groups.items():
        kind = g["kind"]
        by_source = g["by_source"]
        # De-vig only mutually-exclusive game books; advance binaries stay raw.
        fair_by_source: dict[str, dict[str, float]] = {}
        for source, buckets in by_source.items():
            if kind == "game":
                total = sum(buckets.values())
                # De-vig ONLY a complete mutually-exclusive book. An incomplete
                # book — a leg never ingested, dropped as unreliable, or a
                # partial continue_on_error fetch — sums well below 1.0; dividing
                # the survivors by that short total inflates them past their true
                # probability and manufactures a large false cross-source edge.
                # A complete 2-/3-way book sums to ~1.0 plus a small overround,
                # so gate on a sane band; outside it, fair is unknown (None) and
                # no edge is emitted for that source's legs.
                if 0.90 <= total <= 1.20:
                    fair_by_source[source] = {b: p / total for b, p in buckets.items()}
                else:
                    fair_by_source[source] = {b: None for b in buckets}
            else:
                fair_by_source[source] = dict(buckets)
        for bucket in sorted({b for buckets in by_source.values() for b in buckets}):
            k_yes = by_source.get("kalshi", {}).get(bucket)
            p_yes = by_source.get("polymarket", {}).get(bucket)
            k_fair = fair_by_source.get("kalshi", {}).get(bucket)
            p_fair = fair_by_source.get("polymarket", {}).get(bucket)
            k_fair = round(k_fair, 4) if k_fair is not None else None
            p_fair = round(p_fair, 4) if p_fair is not None else None
            row = {
                "group_key": group_key[1],
                "kind": kind,
                "outcome": "DRAW" if bucket == "DRAW" else _team_slug_from_urn(bucket),
                "team_urn": None if bucket == "DRAW" else bucket,
                "kalshi_yes": round(k_yes, 6) if k_yes is not None else None,
                "poly_yes": round(p_yes, 6) if p_yes is not None else None,
                "kalshi_fair": k_fair,
                "poly_fair": p_fair,
            }
            if k_fair is not None and p_fair is not None:
                row["edge_bps"] = round((p_fair - k_fair) * 10000)
                row["cheaper_venue"] = "kalshi" if k_fair < p_fair else "polymarket"
            pairs.append(row)

    if min_edge_bps > 0:
        pairs = [r for r in pairs if "edge_bps" not in r or abs(r["edge_bps"]) >= min_edge_bps]
    pairs.sort(key=lambda r: abs(r.get("edge_bps", 0)), reverse=True)
    pairs = pairs[:limit]

    warnings = []
    if not markets:
        warnings.append("No reliable markets supplied -- run worldcup-sync-market-sources first.")
    elif not any("edge_bps" in r for r in pairs):
        warnings.append(
            "No cross-source pairs found -- both Kalshi and Polymarket must cover the same fixture/outcome."
        )

    return {"status": True, "data": {"pairs": pairs, "count": len(pairs), "warnings": warnings}}


def _stable_suffix(snaps_for_cid: list[Any], band: float) -> list[tuple]:
    """Longest run of snapshots ending at the latest one whose prices stay within
    `band`. Detects when a market has *just* settled even if it moved earlier in
    the window. Returns [(ts, price), ...] oldest->newest for the run (len 0/1 =
    insufficient history; len < 2 after a real series = actively moving)."""
    prices = [(_text(s.get("ts")), _to_float(s.get("primary_price")))
              for s in sorted(_as_list(snaps_for_cid), key=lambda s: _text(s.get("ts")))
              if isinstance(s, dict) and s.get("primary_price") is not None]
    if len(prices) < 2:
        return prices
    run = [prices[-1]]
    for point in reversed(prices[:-1]):
        candidate = [point] + run
        vals = [p for _, p in candidate]
        if max(vals) - min(vals) <= band:
            run = candidate
        else:
            break
    return run


def compute_market_stability(request_data: dict[str, Any]) -> dict[str, Any]:
    """Flag markets whose cross-source quote has settled into a stable state — the
    explainable inverse of the price_quality 'unreliable' flag. Stateless: derived
    each call from market-cache records + windowed market-snapshot rows. Read-only.

    A market is gated on: price_quality == 'ok' (reliability), spread within
    `spread_bps` when a spread is quoted (gross-spread books are already flagged
    unreliable), volume/liquidity >= `min_volume`, and a stable price suffix in
    the snapshot window (no movement beyond `movement_bps` across the latest run).
    Confidence tiers: provisional (insufficient history) < stable (one venue) <
    corroborated (both venues agree within `agreement_bps`, via pair_cross_source).
    Each result carries stable_since (start of the stable run) and explainable
    drivers. Sorted most-recently-stabilized first; provisional last.

    Params: markets, snapshots, spread_bps (200), movement_bps (150),
    agreement_bps (150), min_volume (1000), team, query, limit (50).
    """
    params = _params(request_data)

    def _int(key, default):
        try:
            return int(params.get(key) or default)
        except (TypeError, ValueError):
            return default

    spread_band = _int("spread_bps", 200) / 10000.0
    movement_band = _int("movement_bps", 150) / 10000.0
    agreement_bps = _int("agreement_bps", 150)
    min_volume = _to_float(params.get("min_volume")) if params.get("min_volume") is not None else 1000.0
    limit = max(1, min(_int("limit", 50), 500))
    team = _lower(params.get("team"))
    query = _lower(params.get("query"))

    markets = [m for m in _as_list(params.get("markets"))
               if isinstance(m, dict) and m.get("price_quality") != "unreliable"]
    if team or query:
        def _match(m):
            hay = " ".join(_lower(v) for v in (m.get("title"), m.get("slug"), m.get("market_type"),
                                               " ".join(m.get("related_team_urns") or [])))
            return (not team or team in hay) and (not query or query in hay)
        markets = [m for m in markets if _match(m)]

    # Cross-venue agreement map: (group_key, outcome) -> abs(edge_bps). pair_cross_source
    # only emits an edge when both venues priced a complete book, so presence in this
    # map already means corroboration is possible.
    agree: dict[tuple, int] = {}
    for row in pair_cross_source({"params": {"markets": markets}})["data"]["pairs"]:
        if row.get("edge_bps") is not None:
            agree[(_text(row.get("group_key")), _text(row.get("outcome")))] = abs(row["edge_bps"])

    # Snapshots grouped by cache_id.
    snaps_by_cid: dict[str, list] = {}
    for s in _as_list(params.get("snapshots")):
        if isinstance(s, dict):
            snaps_by_cid.setdefault(_text(s.get("cache_id")), []).append(s)

    results = []
    for m in markets:
        cid = _text(m.get("cache_id") or m.get("id"))
        outs = m.get("outcomes") or []
        if not cid or not outs:
            continue
        price_now = (outs[0] or {}).get("price")
        if price_now is None:
            continue
        volume = _to_float(m.get("volume"))
        if volume < min_volume:
            continue
        spread = m.get("spread")
        spread_known = spread is not None
        if spread_known and _to_float(spread) > spread_band:
            continue

        drivers = ["reliable"]
        if spread_known:
            drivers.append("spread_tight")
        drivers.append("volume_present")

        run = _stable_suffix(snaps_by_cid.get(cid, []), movement_band)
        if len(run) < 1:
            # No usable history at all -> provisional.
            confidence, stable_since = "provisional", None
            drivers.append("insufficient_history")
        elif len(run) == 1:
            # Only one snapshot (or latest pair already diverged). One data point =
            # not enough to confirm; a diverged latest pair = actively moving.
            total = len([s for s in snaps_by_cid.get(cid, []) if isinstance(s, dict)
                         and s.get("primary_price") is not None])
            if total >= 2:
                continue  # actively moving -> exclude (S3)
            confidence, stable_since = "provisional", None
            drivers.append("insufficient_history")
        else:
            confidence, stable_since = "stable", run[0][0]
            drivers.append("low_movement")
            bucket = _pair_bucket(m)
            if bucket:
                gk = _text(m.get("event_urn")) or _lower(m.get("market_type"))
                outcome = "DRAW" if bucket == "DRAW" else _team_slug_from_urn(bucket)
                edge = agree.get((gk, outcome))
                if edge is not None and edge <= agreement_bps:
                    confidence = "corroborated"
                    drivers.append("cross_venue_agree")

        results.append({
            "cache_id": cid,
            "title": _text(m.get("title")),
            "source": _text(m.get("source")),
            "event_urn": m.get("event_urn"),
            "related_team_urns": m.get("related_team_urns") or [],
            "outcome": _text((outs[0] or {}).get("name")),
            "price": _to_float(price_now),
            "confidence": confidence,
            "stable_since": stable_since,
            "drivers": drivers,
            "spread": spread,
            "volume": m.get("volume"),
            "resolution_risk_notes": [
                "Read-only stabilization signal. Verify book depth, fees, and resolution rules before acting.",
            ],
        })

    # Most-recently-stabilized first; provisional (no stable_since) last.
    tier_rank = {"corroborated": 0, "stable": 0, "provisional": 1}
    results.sort(key=lambda r: (tier_rank.get(r["confidence"], 1), r["stable_since"] is None,
                                "" if r["stable_since"] is None else r["stable_since"]),
                 reverse=False)
    # within the stable tier we want newest stable_since first
    stable_rows = [r for r in results if r["confidence"] != "provisional"]
    stable_rows.sort(key=lambda r: r["stable_since"] or "", reverse=True)
    provisional_rows = [r for r in results if r["confidence"] == "provisional"]
    ordered = (stable_rows + provisional_rows)[:limit]

    warnings = [
        "Detection-vs-feed latency is not benchmarked here (no suspension/feed baseline available).",
    ]
    if not markets:
        warnings.append("No reliable markets supplied -- run worldcup-sync-market-sources first.")

    return {
        "status": True,
        "data": {
            "stable_markets": ordered,
            "count": len(ordered),
            "thresholds": {"spread_bps": _int("spread_bps", 200), "movement_bps": _int("movement_bps", 150),
                           "agreement_bps": agreement_bps, "min_volume": min_volume},
            "warnings": warnings,
        },
    }


# Live status set — fixtures considered in-play for coverage cadence.
_LIVE_STATUS = {"1H", "HT", "2H", "ET", "BT", "P", "SUSP", "INT", "LIVE"}
_FINAL_STATUS = {"FT", "AET", "PEN"}
_REGULAR_TIME_STALE_STATUSES = {"2H", "LIVE"}


def compute_coverage_signals(request_data: dict[str, Any]) -> dict[str, Any]:
    """Match-phase signals from event docs (no API calls) for the coverage cadence.

    Live is detected by the SCHEDULE window [kickoff, kickoff+150min] plus
    explicit in-play sport:status for overtime/interruptions. Frozen regular-time
    provider docs stuck at "2H 90'" are demoted after the realistic live window.

    Params: events (worldcup:event values)
    """
    params = _params(request_data)
    now = datetime.now(timezone.utc)
    live: list[str] = []
    upcoming_24h = 0
    recent_done = 0
    for ev in _as_list(params.get("events")):
        if not isinstance(ev, dict):
            continue
        urn = _text(_first(ev, "_id", "@id", "id"))
        sd = _text(ev.get("schema:startDate"))
        status = _text(ev.get("sport:status")).upper()
        ko = None
        if sd:
            try:
                ko = datetime.fromisoformat(sd.replace("Z", "+00:00"))
            except ValueError:
                ko = None
            if ko is not None and ko.tzinfo is None:
                ko = ko.replace(tzinfo=timezone.utc)
        in_window = ko is not None and ko <= now <= ko + timedelta(minutes=150)
        elapsed = _first(ev.get("live_score") or {}, "elapsed")
        stale_regular_time = (
            status in _REGULAR_TIME_STALE_STATUSES
            and (elapsed is None or (isinstance(elapsed, (int, float)) and elapsed >= 90))
            and ko is not None
            and now > ko + timedelta(minutes=150)
        )
        explicit_live = (
            status in _LIVE_STATUS
            and not stale_regular_time
            and ko is not None
            and now <= ko + timedelta(hours=6)
        )
        if in_window or explicit_live:
            live.append(urn)
        elif ko is not None and now < ko <= now + timedelta(hours=24):
            upcoming_24h += 1
        elif ko is not None and ko + timedelta(minutes=150) < now <= ko + timedelta(hours=6):
            recent_done += 1
    return {
        "status": True,
        "data": {
            "has_live": len(live) > 0,
            "live_event_urns": live,
            "live_count": len(live),
            "upcoming_24h": upcoming_24h,
            "recent_done": recent_done,
        },
    }


def apply_live_status(request_data: dict[str, Any]) -> dict[str, Any]:
    """Merge live api-football fixture status + score onto matching event docs.

    Params: events (worldcup:event values), live_fixtures (api-football get-fixtures
    response(s), e.g. live=all). Returns only the events that have a live match,
    as full docs (status + live_score updated) ready for bulk-update.
    """
    params = _params(request_data)
    by_fid: dict[str, dict[str, Any]] = {}
    for resp in _flatten_foreach(params.get("live_fixtures")):
        data = _unwrap(resp)
        for f in (data.get("response", []) if isinstance(data, dict) else []):
            if not isinstance(f, dict):
                continue
            fixture = f.get("fixture") or {}
            fid = _text(fixture.get("id"))
            if not fid:
                continue
            goals = f.get("goals") or {}
            by_fid[fid] = {
                "status": _text((fixture.get("status") or {}).get("short")),
                "elapsed": (fixture.get("status") or {}).get("elapsed"),
                "home": goals.get("home"),
                "away": goals.get("away"),
            }
    out: list[dict[str, Any]] = []
    for ev in _as_list(params.get("events")):
        if not isinstance(ev, dict):
            continue
        fid = _text((ev.get("provider_ids") or {}).get("api_football"))
        info = by_fid.get(fid)
        if not info:
            continue
        # Overwrite (not setdefault): the doc-store upsert keys on (metadata, name),
        # so every writer MUST emit the SAME metadata or a stray/empty metadata on
        # the loaded value forks a duplicate event doc under a different key.
        ev["metadata"] = {"event_urn": _text(_first(ev, "_id", "@id", "id"))}
        if info["status"]:
            ev["sport:status"] = info["status"]
        ev["live_score"] = {"home": info["home"], "away": info["away"], "elapsed": info["elapsed"]}
        out.append(ev)
    return {"status": True, "data": {"normalized_items": out, "count": len(out)}}


def finalize_stale_live_events(request_data: dict[str, Any]) -> dict[str, Any]:
    """Mark stale regular-time live event docs as final.

    Params: events (worldcup:event values). Returns full docs ready for bulk-update.
    """
    params = _params(request_data)
    now = datetime.now(timezone.utc)
    out: list[dict[str, Any]] = []
    for ev in _as_list(params.get("events")):
        if not isinstance(ev, dict):
            continue
        status = _text(ev.get("sport:status")).upper()
        if status not in _REGULAR_TIME_STALE_STATUSES:
            continue
        ko = None
        sd = _text(ev.get("schema:startDate"))
        if sd:
            try:
                ko = datetime.fromisoformat(sd.replace("Z", "+00:00"))
            except ValueError:
                ko = None
            if ko is not None and ko.tzinfo is None:
                ko = ko.replace(tzinfo=timezone.utc)
        elapsed = _first(ev.get("live_score") or {}, "elapsed")
        is_stale = (
            ko is not None
            and now > ko + timedelta(minutes=150)
            and (elapsed is None or (isinstance(elapsed, (int, float)) and elapsed >= 90))
        )
        if not is_stale:
            continue
        next_ev = dict(ev)
        next_ev["sport:status"] = "FT"
        score = next_ev.get("live_score") if isinstance(next_ev.get("live_score"), dict) else {}
        next_ev["live_score"] = {k: score.get(k) for k in ("home", "away") if score.get(k) is not None}
        # Overwrite (not setdefault): see apply_live_status — consistent metadata
        # keeps the bulk-update upsert idempotent instead of forking a duplicate.
        next_ev["metadata"] = {"event_urn": _text(_first(next_ev, "_id", "@id", "id"))}
        out.append(next_ev)
    return {"status": True, "data": {"normalized_items": out, "count": len(out)}}


# -- Quantitative forecast layer ---------------------------------------------
# Pure-stdlib, deterministic statistical models. Read-only and INFORMATIONAL:
# probabilities are form-based estimates, gaps are not value/bet signals.

DISCLAIMER = (
    "Informational sports market intelligence only. "
    "Not betting, trading, financial, or investment advice."
)
MODEL_CAVEATS = [
    "Model probability is a form-based statistical estimate, not a market-calibrated forecast.",
    "Pre-tournament confidence is low: seeded from FIFA/qualifier form until group results land.",
]
GAP_CAVEATS = [
    "Gap is informational only, not a value or bet signal.",
    "Fee-, liquidity-, and resolution-rule-blind. Verify settlement terms before acting.",
]
_DEFAULT_RANK_WEIGHTS = {
    "outcome": 0.40, "attack": 0.32, "defense": 0.28,
    "win_rate": 0.60, "points_per_game": 0.40,
    "goals_per_game_norm": 0.70, "scoring_rate": 0.30,
    "concede_rate_inverted": 0.60, "clean_sheet_rate": 0.40,
}
_DEFAULT_XG_PARAMS = {
    "power_score_multiplier": 2.5,
    "goals_per_game_weight": 0.7,
    "defensive_impact_factor": 0.4,
    "home_advantage": 0.15,  # neutral-site tournament: much lower than club ~0.3
    "xg_min": 0.3,
    "xg_max": 4.0,
}


def _num(value: Any, default: float) -> float:
    """Float coercion that honors a default when value is None/non-numeric."""
    try:
        if value is None:
            return float(default)
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _minmax(values: list[float]) -> list[float]:
    if not values:
        return []
    lo, hi = min(values), max(values)
    if hi == lo:
        return [0.5] * len(values)
    return [(v - lo) / (hi - lo) for v in values]


def _poisson_pmf(k: int, lam: float) -> float:
    if lam <= 0:
        return 1.0 if k == 0 else 0.0
    return (lam ** k) * math.exp(-lam) / math.factorial(k)


def _dc_tau(h: int, a: int, lh: float, la: float, rho: float) -> float:
    """Dixon-Coles low-score correlation adjustment."""
    if rho == 0:
        return 1.0
    if h == 0 and a == 0:
        return 1 - lh * la * rho
    if h == 0 and a == 1:
        return 1 + lh * rho
    if h == 1 and a == 0:
        return 1 + la * rho
    if h == 1 and a == 1:
        return 1 - rho
    return 1.0


def compute_power_ranking(request_data: dict[str, Any]) -> dict[str, Any]:
    """Group-relative team power ranking (0-1) from finished fixtures + seed blend.

    Params:
      - finished_fixtures: api-football fixture objects (status FT/AET/PEN)
      - seed_ratings: [{team_urn, team_name, seed_rating(0-1)}] FIFA/qualifier prior
      - weights: optional override of _DEFAULT_RANK_WEIGHTS
      - min_games_full_confidence: games for full results confidence (default 3)
    Bootstrap blend: power = w*results + (1-w)*seed, w = games/min_games. With 0
    games a team is 100% seed (data_source "seed", low confidence). Default is 3:
    a 48-team World Cup side plays 3 group games, so a COMPLETED group stage gives
    full results confidence and the pre-tournament FIFA prior washes out for the
    knockouts — by then the seed's pre-tournament view is increasingly stale and
    the model should reflect actual tournament form, not where teams started.
    """
    params = _params(request_data)
    w = dict(_DEFAULT_RANK_WEIGHTS)
    w.update(params.get("weights") or {})
    try:
        min_games = max(1, int(params.get("min_games_full_confidence") or 3))
    except (TypeError, ValueError):
        min_games = 8

    seed_map: dict[str, float] = {}
    seed_names: dict[str, str] = {}
    for s in _as_list(params.get("seed_ratings")):
        if not isinstance(s, dict):
            continue
        urn = _canonical_team_urn(s.get("team_urn"), s.get("team_name"))
        if not urn:
            continue
        seed_map[urn] = _num(s.get("seed_rating"), 0.5)
        if _text(s.get("team_name")):
            seed_names[urn] = _text(s.get("team_name"))

    stats: dict[str, dict[str, Any]] = {}
    names: dict[str, str] = {}
    matches: list[tuple[str, str, int, int]] = []  # (home_urn, away_urn, hg, ag) for SoS fit
    for f in _as_list(params.get("finished_fixtures")):
        if not isinstance(f, dict):
            continue
        if _text(((f.get("fixture") or {}).get("status") or {}).get("short")).upper() not in _FINAL_STATUS:
            continue
        teams = f.get("teams") or {}
        goals = f.get("goals") or {}
        hg, ag = goals.get("home"), goals.get("away")
        if hg is None or ag is None:
            continue
        hg, ag = int(hg), int(ag)
        _hn = _text((teams.get("home") or {}).get("name"))
        _an = _text((teams.get("away") or {}).get("name"))
        if _hn and _an:
            matches.append((_machina_team_urn(_hn), _machina_team_urn(_an), hg, ag))
        for side, own, opp in (("home", hg, ag), ("away", ag, hg)):
            team = (teams.get(side) or {})
            name = _text(team.get("name"))
            if not name:
                continue
            urn = _machina_team_urn(name)
            names[urn] = name
            s = stats.setdefault(urn, {"games": 0, "wins": 0, "draws": 0, "losses": 0,
                                       "gf": 0, "ga": 0, "clean": 0, "scored": 0})
            s["games"] += 1
            s["gf"] += own
            s["ga"] += opp
            if own > opp:
                s["wins"] += 1
            elif own == opp:
                s["draws"] += 1
            else:
                s["losses"] += 1
            if opp == 0:
                s["clean"] += 1
            if own > 0:
                s["scored"] += 1

    played = []
    for urn, s in stats.items():
        g = s["games"]
        played.append({
            "team_urn": urn, "team_name": names.get(urn, urn), "games": g,
            "win_rate": s["wins"] / g, "points_per_game": (s["wins"] * 3 + s["draws"]) / g,
            "goals_per_game": s["gf"] / g, "concede_rate": s["ga"] / g,
            "clean_sheet_rate": s["clean"] / g, "scoring_rate": s["scored"] / g,
            "_raw": s,
        })

    gpg_norm = _minmax([t["goals_per_game"] for t in played])
    concede_norm = _minmax([t["concede_rate"] for t in played])

    # --- Opponent-adjusted (strength-of-schedule) attack/defense ---------------
    # Iterative Poisson fit: goals(i vs j) ~ mu * att[i] * dfn[j]. Beating a stiff
    # defense raises att; conceding to a weak attack hurts dfn — so 3-0 vs minnows
    # no longer equals 3-0 vs a giant. Goals capped at 4 (blowout dampening) and
    # the multipliers shrunk toward 1.0 by sample size, then min-max normalized.
    GCAP = 4
    gp = {t["team_urn"]: t["games"] for t in played}
    gf_a = {u: 0 for u in gp}
    ga_a = {u: 0 for u in gp}
    opp_list: dict[str, list[str]] = {u: [] for u in gp}
    for hu, au, hgl, agl in matches:
        if hu not in gp or au not in gp:
            continue
        hgl, agl = min(hgl, GCAP), min(agl, GCAP)
        gf_a[hu] += hgl; ga_a[hu] += agl; opp_list[hu].append(au)
        gf_a[au] += agl; ga_a[au] += hgl; opp_list[au].append(hu)
    mu_g = (sum(gf_a.values()) / (sum(gp.values()) or 1)) or 1.0
    att_m = {u: 1.0 for u in gp}
    dfn_m = {u: 1.0 for u in gp}
    for _ in range(100):
        na = {u: gf_a[u] / (sum(mu_g * dfn_m[o] for o in opp_list[u]) or 1e-9) for u in gp}
        nd = {u: ga_a[u] / (sum(mu_g * att_m[o] for o in opp_list[u]) or 1e-9) for u in gp}
        mean_a = (sum(na.values()) / len(na)) or 1.0
        mean_d = (sum(nd.values()) / len(nd)) or 1.0
        att_m = {u: na[u] / mean_a for u in gp}
        dfn_m = {u: nd[u] / mean_d for u in gp}
    _K = 4.0
    for u in gp:
        sw = gp[u] / (gp[u] + _K)
        att_m[u] = sw * att_m[u] + (1 - sw)
        dfn_m[u] = sw * dfn_m[u] + (1 - sw)
    oadj_att_n = _minmax([att_m[t["team_urn"]] for t in played])           # higher = better attack
    oadj_def_n = _minmax([1.0 / max(dfn_m[t["team_urn"]], 0.25) for t in played])  # higher = better defense

    rankings: list[dict[str, Any]] = []
    for i, t in enumerate(played):
        outcome = w["win_rate"] * t["win_rate"] + w["points_per_game"] * (t["points_per_game"] / 3.0)
        attack = w["goals_per_game_norm"] * oadj_att_n[i] + w["scoring_rate"] * t["scoring_rate"]
        defense = w["concede_rate_inverted"] * oadj_def_n[i] + w["clean_sheet_rate"] * t["clean_sheet_rate"]
        results_score = w["outcome"] * outcome + w["attack"] * attack + w["defense"] * defense
        urn = t["team_urn"]
        g = t["games"]
        blend_w = min(1.0, g / min_games)
        seed = seed_map.get(urn, 0.5)
        power = blend_w * results_score + (1 - blend_w) * seed
        # Blend attack/defense toward the seed too — NOT just power. The match
        # model (_match_probabilities) multiplies expected goals by attack_score
        # and (1 - opp defense_score), so leaving these as RAW small-sample
        # results crushed elite teams after a couple of modest games: e.g. Brazil
        # scored little in 1-2 games -> raw attack ~0.3 -> 0.9 xG / 49% vs Haiti,
        # while a still-unplayed Germany (attack = seed ~0.85) sat at 4.0 xG/91%.
        # Anchoring attack/defense to the seed (as power already is) keeps a
        # proven-elite side strong until enough games actually prove otherwise.
        attack_b = blend_w * attack + (1 - blend_w) * seed
        defense_b = blend_w * defense + (1 - blend_w) * seed
        rankings.append({
            "team_urn": urn, "team_name": t["team_name"],
            "power_score": round(power, 4),
            "breakdown": {"outcome_score": round(outcome, 4), "attack_score": round(attack_b, 4),
                          "defense_score": round(defense_b, 4),
                          "attack_results_raw": round(attack, 4), "defense_results_raw": round(defense, 4)},
            "metrics": {k: round(t[k], 4) for k in ("win_rate", "points_per_game", "goals_per_game",
                                                    "concede_rate", "clean_sheet_rate", "scoring_rate")},
            "games": g,
            "confidence": round(max(0.15, min(1.0, g / min_games)), 3),
            "data_source": "results" if g >= min_games else "blend",
        })

    ranked_urns = {r["team_urn"] for r in rankings}
    seeded_only = 0
    for urn, rating in seed_map.items():
        if urn in ranked_urns:
            continue
        seeded_only += 1
        rankings.append({
            "team_urn": urn, "team_name": seed_names.get(urn, urn),
            "power_score": round(rating, 4),
            "breakdown": {"outcome_score": round(rating, 4), "attack_score": round(rating, 4),
                          "defense_score": round(rating, 4)},
            "metrics": {"win_rate": 0.0, "points_per_game": 0.0, "goals_per_game": 0.0,
                        "concede_rate": 0.0, "clean_sheet_rate": 0.0, "scoring_rate": 0.0},
            "games": 0, "confidence": 0.15, "data_source": "seed",
        })

    rankings.sort(key=lambda r: r["power_score"], reverse=True)
    for idx, r in enumerate(rankings, 1):
        r["rank"] = idx
    team_index = {r["team_urn"]: r for r in rankings}

    warnings = []
    if not played:
        warnings.append("No finished fixtures -- ranking is 100% seed (pre-tournament cold start).")
    if not seed_map:
        warnings.append("No seed_ratings supplied -- teams without results default to 0.5.")

    return {
        "status": True,
        "data": {
            "rankings": rankings, "team_index": team_index,
            "field_size": len(rankings), "seeded_only": seeded_only,
            "min_games_full_confidence": min_games,
            "warnings": warnings, "disclaimer": DISCLAIMER,
        },
    }


def normalize_fifa_seed(request_data: dict[str, Any]) -> dict[str, Any]:
    """Normalize FIFA/qualifier ranking into 0-1 seed ratings per team URN.

    Params: rankings [{team_name, points?, rank?}]. Prefers `points` (higher =
    stronger); falls back to `rank` (1 = strongest, inverted) when points are
    mostly absent — ranking positions are far more reliably grounded than points.
    Scores are min-max normalized into a [0.2, 0.8] band (so the weakest team is
    not a degenerate 0.0 that would zero out xG).
    """
    params = _params(request_data)
    # Optional canonical team list ({name, team_urn}/{_id}) so seed URNs match the
    # event/crosswalk URNs exactly (avoids name-variant URN drift, e.g. "USA").
    team_urn_by_slug: dict[str, str] = {}
    for t in _as_list(params.get("teams")):
        if not isinstance(t, dict):
            continue
        turn = _text(t.get("team_urn") or t.get("_id") or t.get("@id"))
        tname = _text(t.get("team_name") or t.get("name"))
        if turn and tname:
            team_urn_by_slug[_canonical_team_slug(tname)] = _canonical_team_urn(turn, tname)

    rows = []  # (name, points|None, rank|None)
    for r in _as_list(params.get("rankings")):
        if not isinstance(r, dict):
            continue
        name = _text(r.get("team_name") or r.get("name"))
        if not name:
            continue
        pts = r.get("points", r.get("fifa_points"))
        rnk = r.get("rank", r.get("position"))
        pts = _to_float(pts) if pts is not None else None
        try:
            rnk = int(rnk) if rnk is not None else None
        except (TypeError, ValueError):
            rnk = None
        if pts is None and rnk is None:
            continue
        rows.append((name, pts, rnk))
    if not rows:
        return {"status": True, "data": {"seed_ratings": [], "count": 0,
                                         "warnings": ["No rankings supplied."], "disclaimer": DISCLAIMER}}

    have_points = [r for r in rows if r[1] is not None]
    use_points = len(have_points) >= max(1, len(rows) // 2)
    scored = []  # (name, score) — higher score = stronger
    for name, pts, rnk in rows:
        if use_points:
            if pts is None:
                continue
            scored.append((name, pts))
        elif rnk is not None:
            scored.append((name, -float(rnk)))  # rank 1 -> highest score
    norm = _minmax([s for _, s in scored])
    seen: dict[str, dict[str, Any]] = {}
    for (name, _s), n in zip(scored, norm):
        urn = team_urn_by_slug.get(_canonical_team_slug(name)) or _machina_team_urn(name)
        rating = round(0.2 + 0.6 * n, 4)
        prev = seen.get(urn)
        if prev is None or rating > prev["seed_rating"]:
            seen[urn] = {"team_urn": urn, "team_name": name, "seed_rating": rating}
    seeds = list(seen.values())
    return {"status": True, "data": {"seed_ratings": seeds, "count": len(seeds),
                                     "basis": "points" if use_points else "rank", "disclaimer": DISCLAIMER}}


def _match_probabilities(home_ranking: dict[str, Any], away_ranking: dict[str, Any],
                         xg_params: dict[str, Any] | None = None,
                         rho: float = -0.12, max_goals: int = 10) -> dict[str, Any]:
    """Analytic Dixon-Coles 1X2/O-U/scoreline probabilities (deterministic, no sampling)."""
    xg = dict(_DEFAULT_XG_PARAMS)
    xg.update(xg_params or {})
    try:
        rho = max(-0.20, min(0.0, float(rho)))
    except (TypeError, ValueError):
        rho = -0.12
    try:
        max_goals = max(4, min(int(max_goals), 15))
    except (TypeError, ValueError):
        max_goals = 10

    hp = _num((home_ranking or {}).get("power_score"), 0.5)
    ap = _num((away_ranking or {}).get("power_score"), 0.5)
    hb = (home_ranking or {}).get("breakdown") or {}
    ab = (away_ranking or {}).get("breakdown") or {}
    h_attack = _num(hb.get("attack_score"), hp)
    h_def = _num(hb.get("defense_score"), hp)
    a_attack = _num(ab.get("attack_score"), ap)
    a_def = _num(ab.get("defense_score"), ap)
    h_gpg = _num(((home_ranking or {}).get("metrics") or {}).get("goals_per_game"), 0.0)
    a_gpg = _num(((away_ranking or {}).get("metrics") or {}).get("goals_per_game"), 0.0)

    mult, gpgw, deffac = xg["power_score_multiplier"], xg["goals_per_game_weight"], xg["defensive_impact_factor"]
    home_xg = (hp * mult + h_gpg * gpgw) * max(h_attack, 0.2) * (1 - a_def * deffac) + xg["home_advantage"]
    away_xg = (ap * mult + a_gpg * gpgw) * max(a_attack, 0.2) * (1 - h_def * deffac)
    home_xg = max(xg["xg_min"], min(xg["xg_max"], home_xg))
    away_xg = max(xg["xg_min"], min(xg["xg_max"], away_xg))

    hp_probs = [_poisson_pmf(k, home_xg) for k in range(max_goals + 1)]
    ap_probs = [_poisson_pmf(k, away_xg) for k in range(max_goals + 1)]
    cells = []
    total = 0.0
    for h in range(max_goals + 1):
        for a in range(max_goals + 1):
            p = hp_probs[h] * ap_probs[a] * _dc_tau(h, a, home_xg, away_xg, rho)
            total += p
            cells.append((h, a, p))
    if total > 0:
        cells = [(h, a, p / total) for h, a, p in cells]

    hw = dw = aw = over = 0.0
    for h, a, p in cells:
        if h > a:
            hw += p
        elif h == a:
            dw += p
        else:
            aw += p
        if h + a > 2:  # integer goals: total > 2.5 == >= 3
            over += p

    top = sorted(cells, key=lambda c: c[2], reverse=True)
    most_likely = top[0]
    confidence = round(min(_num((home_ranking or {}).get("confidence"), 0.15),
                           _num((away_ranking or {}).get("confidence"), 0.15)), 3)
    return {
        "home_expected_goals": round(home_xg, 3),
        "away_expected_goals": round(away_xg, 3),
        "expected_total_goals": round(home_xg + away_xg, 3),
        "probabilities": {
            "home_win": round(hw, 4), "draw": round(dw, 4), "away_win": round(aw, 4),
            "over_2_5": round(over, 4), "under_2_5": round(1 - over, 4),
        },
        "most_likely_score": f"{most_likely[0]}-{most_likely[1]}",
        "exact_scorelines": {f"{h}-{a}": round(p, 4) for h, a, p in top[:8]},
        "confidence": confidence,
        "correlation_rho": rho,
        "method": "dixon_coles_analytic_stdlib",
    }


def compute_match_probabilities(request_data: dict[str, Any]) -> dict[str, Any]:
    """Command wrapper around _match_probabilities (one fixture).

    Params: home_ranking, away_ranking (compute_power_ranking entries), xg_params?,
    rho? (default -0.12), max_goals? (default 10).
    """
    params = _params(request_data)
    result = _match_probabilities(
        params.get("home_ranking") or {},
        params.get("away_ranking") or {},
        params.get("xg_params"),
        _num(params.get("rho"), -0.12),
        int(params.get("max_goals") or 10),
    )
    result["caveats"] = list(MODEL_CAVEATS)
    result["disclaimer"] = DISCLAIMER
    return {"status": True, "data": result}


def build_event_forecasts(request_data: dict[str, Any]) -> dict[str, Any]:
    """Build worldcup:model-forecast docs for upcoming events from a team_index.

    Params: events (worldcup:event docs), team_index ({team_urn: ranking} from
    compute_power_ranking), xg_params?, rho?, max_goals?.
    """
    params = _params(request_data)
    team_index = {
        _canonical_team_urn(urn): ranking
        for urn, ranking in (params.get("team_index") or {}).items()
    }
    xg_params = params.get("xg_params")
    rho = _num(params.get("rho"), -0.12)
    max_goals = int(params.get("max_goals") or 10)

    docs: list[dict[str, Any]] = []
    skipped: list[str] = []
    events_by_key: dict[str, dict[str, Any]] = {}
    for ev in _as_list(params.get("events")):
        if not isinstance(ev, dict):
            continue
        event_urn = _canonical_event_urn(_first(ev, "_id", "@id", "id"))
        fixture_id = _text((ev.get("provider_ids") or {}).get("api_football"))
        key = f"fixture:{fixture_id}" if fixture_id else f"event:{event_urn}"
        current = events_by_key.get(key)
        current_urn = _text(_first(current or {}, "_id", "@id", "id"))
        raw_urn = _text(_first(ev, "_id", "@id", "id"))
        if current is None or (raw_urn == event_urn, raw_urn) > (current_urn == event_urn, current_urn):
            events_by_key[key] = ev

    for key in sorted(events_by_key):
        ev = events_by_key[key]
        if not isinstance(ev, dict):
            continue
        event_urn = _canonical_event_urn(_first(ev, "_id", "@id", "id"))
        home = away = None
        for c in ev.get("sport:competitors") or []:
            q = _lower(c.get("sport:qualifier"))
            if q == "home":
                home = c
            elif q == "away":
                away = c
        if not home or not away or not event_urn:
            skipped.append(event_urn or "unknown")
            continue
        home_urn = _canonical_team_urn(home.get("@id"), home.get("name"))
        away_urn = _canonical_team_urn(away.get("@id"), away.get("name"))
        hr = team_index.get(home_urn)
        ar = team_index.get(away_urn)
        if not hr or not ar:
            skipped.append(event_urn)
            continue
        probs = _match_probabilities(hr, ar, xg_params, rho, max_goals)
        sources = {hr.get("data_source"), ar.get("data_source")}
        data_source = "results" if sources == {"results"} else ("seed" if "seed" in sources else "blend")
        confidence = probs["confidence"]
        flags = []
        if data_source != "results":
            flags.append("bootstrap_seeded")
        if confidence < 0.5:
            flags.append("low_sample_size")
        docs.append({
            "metadata": {"event_urn": event_urn},
            "_id": event_urn, "@id": event_urn, "id": event_urn,
            # competition travels with the forecast so signals, ledger and calibration rows inherit it
            "competition": _text(ev.get("machina_competition_slug")) or competition_profile(
                ((ev.get("sport:competition") or {}).get("@id") if isinstance(ev.get("sport:competition"), dict) else None)
                or ev.get("competition_urn"))["slug"],
            "provider_ids": {"api_football": _text((ev.get("provider_ids") or {}).get("api_football"))},
            "schema:startDate": ev.get("schema:startDate"),
            "home_team": {"urn": home_urn, "name": _text(home.get("name"))},
            "away_team": {"urn": away_urn, "name": _text(away.get("name"))},
            "home_expected_goals": probs["home_expected_goals"],
            "away_expected_goals": probs["away_expected_goals"],
            "probabilities": probs["probabilities"],
            "most_likely_score": probs["most_likely_score"],
            "exact_scorelines": probs["exact_scorelines"],
            "confidence": confidence,
            "data_source": data_source,
            "flags": flags,
            "model": {"method": probs["method"], "rho": probs["correlation_rho"], "computed_at": _now_iso()},
            "caveats": list(MODEL_CAVEATS),
            "disclaimer": DISCLAIMER,
        })

    return {
        "status": True,
        "data": {"forecasts": docs, "count": len(docs), "skipped": skipped, "disclaimer": DISCLAIMER},
    }


def _bucket_of(name: Any, home_slug: str, away_slug: str) -> str | None:
    """Map a market outcome name to a 1X2 bucket (home_win/draw/away_win), else None."""
    low = _lower(name)
    if "draw" in low or "tie" in low:
        return "draw"
    name_slug = _slugify(low)
    if home_slug and home_slug in name_slug:
        return "home_win"
    if away_slug and away_slug in name_slug:
        return "away_win"
    return None


def _gap_candidates(probs: dict[str, Any], outcomes: list[Any],
                    home_name: Any, away_name: Any, min_gap_bps: int) -> list[dict[str, Any]]:
    """Per-1X2-bucket model-vs-market gaps. Informational only."""
    home_slug = _slugify(home_name) if home_name else ""
    away_slug = _slugify(away_name) if away_name else ""
    buckets: dict[str, float] = {}
    for o in outcomes:
        if not isinstance(o, dict):
            continue
        if o.get("price") is None:
            continue
        price = _to_float(o.get("price"))
        if price == 0.0:
            continue
        bucket = _bucket_of(o.get("outcome_name") or o.get("name"), home_slug, away_slug)
        if not bucket:
            continue
        buckets.setdefault(bucket, price)

    gaps = []
    for bucket, price in buckets.items():
        model_prob = probs.get(bucket)
        if model_prob is None:
            continue
        model_prob = _to_float(model_prob)
        gap = round(model_prob - price, 4)
        gap_bps = round(abs(gap) * 10000)
        if gap_bps < min_gap_bps:
            continue
        gaps.append({
            "outcome": bucket, "model_prob": round(model_prob, 4), "market_price": round(price, 4),
            "gap": gap, "gap_bps": gap_bps, "model_richer": gap > 0,
        })
    gaps.sort(key=lambda g: g["gap_bps"], reverse=True)
    return gaps


def _model_vs_market_candidates(cached: list[dict[str, Any]], forecasts: list[Any],
                                min_edge_bps: int) -> list[dict[str, Any]]:
    """Build model_vs_market edge candidates for detect_market_edges.

    Markets are joined to forecasts by event_urn when present, and otherwise by the
    team-pair (related_team_urns) — so the gap works even when the market sync has
    not stamped an event_urn onto a cached market yet.
    """
    by_event: dict[str, list[Any]] = {}
    by_pair: dict[frozenset, list[Any]] = {}
    for m in cached:
        if not isinstance(m, dict):
            continue
        outs = _match_result_outcomes(m)
        eu = _text(m.get("event_urn"))
        if eu:
            by_event.setdefault(eu, []).extend(outs)
        pair = frozenset(_text(u) for u in (m.get("related_team_urns") or []) if _text(u))
        if len(pair) == 2:
            by_pair.setdefault(pair, []).extend(outs)

    candidates = []
    for fc in forecasts:
        if not isinstance(fc, dict):
            continue
        eu = _text(_first(fc, "_id", "@id", "id")) or _text((fc.get("metadata") or {}).get("event_urn"))
        probs = fc.get("probabilities") or {}
        if not probs:
            continue
        home = (fc.get("home_team") or {})
        away = (fc.get("away_team") or {})
        outcomes = by_event.get(eu)
        if not outcomes:
            pair = frozenset(x for x in (_text(home.get("urn")), _text(away.get("urn"))) if x)
            if len(pair) == 2:
                outcomes = by_pair.get(pair)
        if not outcomes:
            continue
        for g in _gap_candidates(probs, outcomes, home.get("name"), away.get("name"), min_edge_bps):
            candidates.append({
                "candidate_type": "model_vs_market",
                "event_urn": eu,
                "outcome": g["outcome"],
                "model_prob": g["model_prob"],
                "market_price": g["market_price"],
                "gap": g["gap"],
                "edge_bps": g["gap_bps"],
                "model_richer": g["model_richer"],
                "caveats": MODEL_CAVEATS + GAP_CAVEATS,
            })
    return candidates


def classify_archived_forecast(request_data: dict[str, Any]) -> dict[str, Any]:
    """Classify stored model and market timestamps against archived kickoff truth."""
    params = _params(request_data)
    forecast = params.get("forecast") if isinstance(params.get("forecast"), dict) else {}
    event = params.get("event") if isinstance(params.get("event"), dict) else {}
    model = forecast.get("model") if isinstance(forecast.get("model"), dict) else {}
    computed_raw = _text(model.get("computed_at"))
    kickoff_raw = _text(_first(event, "schema:startDate", "start_date"))
    computed_at = _parse_iso(computed_raw)
    kickoff = _parse_iso(kickoff_raw)
    warnings: list[str] = []
    if not computed_raw:
        forecast_classification = "missing_computed_at"
        warnings.append("Forecast has no stored model.computed_at timestamp.")
    elif computed_at is None:
        forecast_classification = "unparseable_computed_at"
        warnings.append("Forecast model.computed_at is not parseable.")
    elif not kickoff_raw or kickoff is None:
        forecast_classification = "unverified_missing_kickoff"
        warnings.append("Archived event kickoff is missing or unparseable.")
    elif computed_at < kickoff:
        forecast_classification = "verified_pre_kickoff"
    else:
        forecast_classification = "at_or_after_kickoff"
        warnings.append("Forecast was computed at or after kickoff and is not verified pre-match evidence.")

    markets = []
    market_outcomes: list[dict[str, Any]] = []
    market_times: list[datetime] = []
    missing_market_time = False
    for raw in _as_list(params.get("markets")):
        value, _ = _document_value(raw)
        if not value:
            continue
        markets.append(value)
        market_outcomes.extend(_match_result_outcomes(value))
        timestamp_raw = _text(_first(value, "snapshot_at", "fetched_at", "updated_at", "last_update_time"))
        timestamp = _parse_iso(timestamp_raw)
        if timestamp is None:
            missing_market_time = True
        else:
            market_times.append(timestamp)

    if not markets:
        market_classification = "unavailable"
    elif kickoff is None or missing_market_time or len(market_times) != len(markets):
        market_classification = "unknown_snapshot_timing"
        warnings.append("Market cache timing cannot be verified against kickoff; edge claims are suppressed.")
    elif all(timestamp < kickoff for timestamp in market_times):
        market_classification = "historical_prematch_quote"
    else:
        market_classification = "settled_or_late_cache"
        warnings.append("Market cache contains a snapshot at or after kickoff; edge claims are suppressed.")

    return {"status": True, "data": {
        "forecast_integrity": {
            "classification": forecast_classification,
            "computed_at": computed_raw or None,
            "kickoff": kickoff_raw or None,
            "verified_pre_kickoff": forecast_classification == "verified_pre_kickoff",
        },
        "market_integrity": {
            "classification": market_classification,
            "snapshot_times": sorted(timestamp.isoformat() for timestamp in market_times),
            "valid_for_edge_comparison": market_classification == "historical_prematch_quote",
        },
        "market_outcomes": market_outcomes,
        "warnings": warnings,
    }}


def compute_model_vs_market_edge(request_data: dict[str, Any]) -> dict[str, Any]:
    """Compare model 1X2 probabilities to market prices for ONE event.

    Params: model_probabilities {home_win,draw,away_win}, market_outcomes
    [{name|outcome_name, price}], home_team, away_team, min_gap_bps (default 100),
    event_urn.
    """
    params = _params(request_data)
    try:
        min_gap_bps = int(params.get("min_gap_bps") or 100)
    except (TypeError, ValueError):
        min_gap_bps = 100
    market_integrity = params.get("market_integrity") if isinstance(params.get("market_integrity"), dict) else {}
    forecast_integrity = params.get("forecast_integrity") if isinstance(params.get("forecast_integrity"), dict) else {}
    timing_valid = (
        (not market_integrity or market_integrity.get("classification") == "historical_prematch_quote")
        and (not forecast_integrity or forecast_integrity.get("classification") == "verified_pre_kickoff")
    )
    gaps = []
    if timing_valid:
        gaps = _gap_candidates(
            params.get("model_probabilities") or {},
            _as_list(params.get("market_outcomes")),
            params.get("home_team"), params.get("away_team"), min_gap_bps,
        )
    return {
        "status": True,
        "data": {
            "gaps": gaps,
            "max_gap_bps": max((g["gap_bps"] for g in gaps), default=0),
            "count": len(gaps),
            "event_urn": _text(params.get("event_urn")),
            "min_gap_bps": min_gap_bps,
            "comparison_status": "available" if timing_valid else "suppressed_invalid_snapshot_timing",
            "market_integrity": market_integrity,
            "forecast_integrity": forecast_integrity,
            "caveats": MODEL_CAVEATS + GAP_CAVEATS,
            "disclaimer": DISCLAIMER,
        },
    }


_OUTCOME_LABELS = {"home_win": "home", "draw": "Draw", "away_win": "away"}
SIGNAL_STAKE_CAVEAT = (
    "Suggested stake is fractional-Kelly position sizing for decision support, not financial "
    "advice -- size to your own bankroll and risk tolerance."
)


def _prob_to_decimal(p: float) -> float | None:
    """Fair decimal odds for a 0-1 probability (1/p)."""
    return round(1.0 / p, 2) if p and p > 0 else None


def _prob_to_american(p: float) -> int | None:
    """Fair American odds for a 0-1 probability."""
    if not p or p <= 0 or p >= 1:
        return None
    return round(-(p / (1 - p)) * 100) if p >= 0.5 else round(((1 - p) / p) * 100)


# -- Posterior fusion (OG Edge, fatia 1) ------------------------------------------------
# Design note "Bayes no OG Edge" §2: every price source is EVIDENCE about the outcome and the
# model is one source among them. The fused belief is a weighted log-odds pool, decomposable
# per source, with an entropy that says how much is still unknown. The weights below are the
# design note's INITIAL priors; fatia 3 learns them from settled Brier scores.
POSTERIOR_VERSION = "posterior v0"
DEFAULT_SOURCE_WEIGHTS = {"model": 0.8, "bookmaker": 1.0, "polymarket": 0.6, "kalshi": 0.4}
DEFAULT_VENUE_WEIGHT = 0.5
BOOKMAKER_SOURCES = ("bwin", "sportingbet", "betfair", "pinnacle", "bet365", "betano", "bookmaker")
# A venue whose de-vigged logit sits within this tolerance of a heavier source is quoting the
# same line and adds almost no information: its weight is cut to FOLLOWER_WEIGHT_FACTOR. This
# is the snapshot proxy for the design note's history-based follower rule (fatia 3).
FOLLOWER_LOGIT_TOLERANCE = 0.05
FOLLOWER_WEIGHT_FACTOR = 0.2
POSTERIOR_MIN_EFFECTIVE_SOURCES = 2.0
POSTERIOR_MAX_UNCERTAINTY = 0.95   # normalized entropy H / log2(k) above which the posterior abstains
POSTERIOR_CAVEAT = (
    "Posterior fuses model + venue prices with initial evidence weights (posterior v0), not yet "
    "calibrated against settled results; see brier fields in the CLV report."
)
_LOGIT_EPS = 1e-4


def _logit(p: float) -> float:
    p = min(1.0 - _LOGIT_EPS, max(_LOGIT_EPS, float(p)))
    return math.log(p / (1.0 - p))


def _sigmoid(x: float) -> float:
    if x >= 0:
        z = math.exp(-x)
        return 1.0 / (1.0 + z)
    z = math.exp(x)
    return z / (1.0 + z)


def _source_family(source: Any) -> str:
    """Weight family of a venue: bookmaker / polymarket / kalshi / the source name itself."""
    s = _lower(source)
    if not s:
        return "venue"
    if any(b in s for b in BOOKMAKER_SOURCES):
        return "bookmaker"
    if "polymarket" in s:
        return "polymarket"
    if "kalshi" in s:
        return "kalshi"
    return s


def _venue_bucket_probs(markets: Any, buckets: set[str], home_slug: str, away_slug: str) -> dict[str, dict[str, float]]:
    """Per venue (source), the implied probability of each 1X2 bucket from that venue's OWN
    prices: de-vigged by the venue's book sum when it prices every bucket, raw otherwise (a
    lone binary YES price already IS the venue's probability). Unreliable markets skipped;
    the lowest price wins when a venue quotes a bucket twice."""
    prices: dict[str, dict[str, float]] = {}
    for m in _as_list(markets):
        if not isinstance(m, dict) or m.get("price_quality") == "unreliable":
            continue
        source = _text(m.get("source"))
        if not source:
            continue
        for o in _match_result_outcomes(m):
            if o.get("price") is None:
                continue
            price = _to_float(o.get("price"))
            if price <= 0.0 or price >= 1.0:
                continue
            bucket = _bucket_of(o.get("name"), home_slug, away_slug)
            if not bucket or bucket not in buckets:
                continue
            cur = prices.setdefault(source, {})
            if bucket not in cur or price < cur[bucket]:
                cur[bucket] = price
    out: dict[str, dict[str, float]] = {}
    for source, by_bucket in prices.items():
        total = sum(by_bucket.values())
        full_book = len(by_bucket) >= len(buckets) and total > 0
        out[source] = {b: (round(p / total, 6) if full_book else round(p, 6)) for b, p in by_bucket.items()}
    return out


def _fuse_bucket(sources: list[dict[str, Any]]) -> dict[str, Any]:
    """Weighted log-odds pool of one bucket's evidence.

    sources: [{source, family, p, weight}], the model included. Applies the follower discount,
    then returns the raw posterior (before cross-bucket normalization), the per-source rows with
    share and pull, the effective number of sources (sum of weights over the heaviest weight)
    and the disagreement (population std of the source logits)."""
    rows: list[dict[str, Any]] = []
    for src in sources:
        p = _to_float(src.get("p"))
        w = _to_float(src.get("weight"))
        if p <= 0.0 or p >= 1.0 or w <= 0.0:
            continue
        rows.append({"source": _text(src.get("source")), "family": _text(src.get("family")) or "venue",
                     "p": round(p, 6), "logit": round(_logit(p), 6), "weight": round(w, 4), "follower_of": None})
    if not rows:
        return {}
    ranked = sorted(rows, key=lambda r: -r["weight"])   # stable: input order breaks ties
    for i, r in enumerate(ranked):
        if r["family"] == "model":
            continue
        for h in ranked[:i]:
            if h["family"] == "model" or h["follower_of"]:
                continue
            if abs(r["logit"] - h["logit"]) < FOLLOWER_LOGIT_TOLERANCE:
                r["follower_of"] = h["source"]
                r["weight"] = round(r["weight"] * FOLLOWER_WEIGHT_FACTOR, 4)
                break
    total_w = sum(r["weight"] for r in rows)
    if total_w <= 0:
        return {}
    fused_logit = sum(r["weight"] * r["logit"] for r in rows) / total_w
    posterior = _sigmoid(fused_logit)
    for r in rows:
        r["share"] = round(r["weight"] / total_w, 4)
        r["pull_pp"] = round(r["share"] * (r["p"] - posterior) * 100.0, 2)
    logits = [r["logit"] for r in rows]
    mean_l = sum(logits) / len(logits)
    disagreement = math.sqrt(sum((x - mean_l) ** 2 for x in logits) / len(logits)) if len(logits) > 1 else 0.0
    return {"posterior_raw": round(posterior, 6), "fused_logit": round(fused_logit, 6), "evidence": rows,
            "effective_sources": round(total_w / max(r["weight"] for r in rows), 2),
            "disagreement": round(disagreement, 4)}


def _entropy_bits(probs: list[float]) -> float:
    return round(-sum(p * math.log2(p) for p in probs if p and p > 0), 4)


def _confidence_tier(edge_bps: int, flags: list[str]) -> str:
    """Signal quality by edge magnitude (cents); a likely-noise edge is forced low."""
    if "edge_likely_model_noise" in flags:
        return "low"
    e = abs(edge_bps)
    if e >= 1200:   # >= 12c
        return "high"
    if e >= 600:    # 6-12c
        return "medium"
    return "low"


def compute_signal(request_data: dict[str, Any]) -> dict[str, Any]:
    """Fuse the model forecast + best market price into a structured 1X2 betting signal.

    Per outcome: best (lowest) back price line-shopped across venues, de-vigged fair market
    prob, fair odds (decimal + American), net-of-fees edge, EV per $1, full + fractional Kelly
    stake, a confidence tier, and risk flags. Read-only decision support -- recommends value +
    a suggested stake, never a guarantee.

    Params:
      - forecast: a worldcup:model-forecast value (probabilities, home_team, away_team,
        confidence, data_source, flags)
      - markets: worldcup:market-cache docs for the event (outcomes, source, price_quality,
        liquidity, spread)
      - event_urn, min_edge_bps (default 200), kelly_fraction (default 0.25), bankroll (optional),
        fee_bps (optional venue fee/slippage in bps; edge/EV/Kelly are computed net of it)
    """
    params = _params(request_data)
    forecast = params.get("forecast") if isinstance(params.get("forecast"), dict) else {}
    probs = forecast.get("probabilities") or {}
    home = (forecast.get("home_team") or {})
    away = (forecast.get("away_team") or {})
    home_name = _text(home.get("name"))
    away_name = _text(away.get("name"))
    confidence = _num(forecast.get("confidence"), 0.15)
    data_source = _text(forecast.get("data_source")) or "seed"
    forecast_flags = [f for f in _as_list(forecast.get("flags")) if _text(f)]

    try:
        min_edge_bps = int(params.get("min_edge_bps") or 200)
    except (TypeError, ValueError):
        min_edge_bps = 200
    kelly_fraction = _num(params.get("kelly_fraction"), 0.25)
    kelly_fraction = max(0.0, min(1.0, kelly_fraction))
    bankroll = params.get("bankroll")
    bankroll = _num(bankroll, 0.0) if bankroll not in (None, "", []) else None
    try:
        fee_bps = max(0, int(params.get("fee_bps") or 0))
    except (TypeError, ValueError):
        fee_bps = 0
    fee_fraction = fee_bps / 10000.0

    warnings: list[str] = []
    if not probs or not (home_name or away_name):
        warnings.append("No model forecast for this event -- run worldcup-sync-model-forecasts.")
        return {"status": True, "data": {"signal": {}, "recommendation": "No forecast available.",
                                         "top_pick": None, "warnings": warnings, "disclaimer": DISCLAIMER}}

    home_slug = _slugify(home_name) if home_name else ""
    away_slug = _slugify(away_name) if away_name else ""

    # Best (lowest) back price per 1X2 bucket, line-shopped across reliable venues.
    best: dict[str, dict[str, Any]] = {}
    for m in _as_list(params.get("markets")):
        if not isinstance(m, dict) or m.get("price_quality") == "unreliable":
            continue
        source = _text(m.get("source"))
        cache_id = _text(m.get("cache_id") or m.get("id"))
        liquidity = m.get("liquidity")
        spread = m.get("spread")
        for o in _match_result_outcomes(m):
            if o.get("price") is None:
                continue
            price = _to_float(o.get("price"))
            if price <= 0.0:
                continue
            bucket = _bucket_of(o.get("name"), home_slug, away_slug)
            if not bucket or bucket not in probs:
                continue
            cur = best.get(bucket)
            if cur is None or price < cur["best_price"]:
                best[bucket] = {"best_price": price, "best_venue": source,
                                "cache_id": cache_id, "outcome_name": _text(o.get("name")),
                                "liquidity": liquidity, "spread": spread}

    if not best:
        warnings.append("No reliable linked market prices for this event.")

    overround = sum(b["best_price"] for b in best.values())

    # -- posterior (fatia 1): the model is one source of evidence among the venues ----------
    weights = dict(DEFAULT_SOURCE_WEIGHTS)
    weights_learned = False   # fatia 3: weights handed in by the calibration loop replace the v0 priors
    if isinstance(params.get("source_weights"), dict):
        for k, v in params["source_weights"].items():
            try:
                weights[_lower(k)] = max(0.0, float(v))
                weights_learned = True
            except (TypeError, ValueError):
                continue
    model_weight = _num(params.get("model_weight"), weights.get("model", 0.8))
    if data_source != "results":
        model_weight = round(model_weight * 0.5, 4)   # seeded (pre-results) model: half the evidence weight
    min_eff = _num(params.get("min_effective_sources"), POSTERIOR_MIN_EFFECTIVE_SOURCES)
    max_unc = _num(params.get("max_uncertainty"), POSTERIOR_MAX_UNCERTAINTY)
    venue_probs = _venue_bucket_probs(params.get("markets"), set(probs), home_slug, away_slug)
    fusions: dict[str, dict[str, Any]] = {}
    for bucket in ("home_win", "draw", "away_win"):
        if bucket not in probs:
            continue
        srcs = [{"source": "model", "family": "model", "p": _to_float(probs.get(bucket)), "weight": model_weight}]
        for venue, by_bucket in venue_probs.items():
            if bucket in by_bucket:
                fam = _source_family(venue)
                srcs.append({"source": venue, "family": fam, "p": by_bucket[bucket],
                             "weight": weights.get(fam, weights.get(_lower(venue), DEFAULT_VENUE_WEIGHT))})
        fused = _fuse_bucket(srcs)
        if fused:
            fusions[bucket] = fused
    raw_total = sum(f["posterior_raw"] for f in fusions.values())
    for f in fusions.values():
        f["posterior"] = round(f["posterior_raw"] / raw_total, 4) if raw_total > 0 else None
    entropy = _entropy_bits([f["posterior"] for f in fusions.values() if f.get("posterior")]) if fusions else None
    uncertainty = (round(entropy / math.log2(len(fusions)), 4)
                   if entropy is not None and len(fusions) > 1 else None)

    legs: list[dict[str, Any]] = []
    for bucket in ("home_win", "draw", "away_win"):
        info = best.get(bucket)
        if not info or bucket not in probs:
            continue
        price = info["best_price"]
        model_prob = _to_float(probs.get(bucket))
        fair_market = round(price / overround, 4) if overround > 0 else None
        # Net-of-fees: entry cost = price + venue fee/slippage (fee_bps, default 0 -> net == gross).
        effective_price = min(0.999, round(price + fee_fraction, 6))
        gross_edge = round(model_prob - price, 4)
        edge = round(model_prob - effective_price, 4)
        edge_bps = round(edge * 10000)
        ev_per_dollar = round(model_prob / effective_price - 1.0, 4) if effective_price > 0 else 0.0
        kelly_full = round((model_prob - effective_price) / (1.0 - effective_price), 4) if effective_price < 1.0 else 0.0
        if kelly_full < 0:
            kelly_full = 0.0
        kelly_stake = round(kelly_full * kelly_fraction, 4)

        flags = list(forecast_flags)
        if data_source != "results":
            flags.append("model_low_confidence")
        if _to_float(info.get("liquidity")) and _to_float(info.get("liquidity")) < 100:
            flags.append("low_liquidity")
        if info.get("spread") is not None and _to_float(info.get("spread")) > 0.05:
            flags.append("wide_spread")
        if abs(edge_bps) >= 1500 and confidence < 0.5:
            flags.append("edge_likely_model_noise")
        flags = sorted(set(flags))
        tier = _confidence_tier(edge_bps, flags)

        is_value = edge_bps >= min_edge_bps and kelly_full > 0

        fusion = fusions.get(bucket) or {}
        post_fields: dict[str, Any] = {}
        post_p = fusion.get("posterior")
        if post_p is not None:
            post_edge = round(post_p - effective_price, 4)
            post_edge_bps = round(post_edge * 10000)
            post_kelly_full = round((post_p - effective_price) / (1.0 - effective_price), 4) if effective_price < 1.0 else 0.0
            if post_kelly_full < 0:
                post_kelly_full = 0.0
            shrink = round(1.0 / (1.0 + _to_float(fusion.get("disagreement"))), 4)
            eff = _to_float(fusion.get("effective_sources"))
            # spread of the sources, in probability points at the posterior (std of logits * p(1-p)):
            # when the sources disagree by more than the edge itself, the edge is not a call
            disagreement_pp = round(post_p * (1.0 - post_p) * _to_float(fusion.get("disagreement")), 4)
            would_be_value = post_edge_bps >= min_edge_bps and post_kelly_full > 0
            if uncertainty is not None and uncertainty > max_unc:
                post_rec, abstain = "abstain", "high_uncertainty"
            elif eff < min_eff:
                post_rec, abstain = "abstain", "single_source"
            elif would_be_value and disagreement_pp > post_edge:
                post_rec, abstain = "abstain", "sources_disagree"
            elif would_be_value:
                post_rec, abstain = "value", None
            else:
                post_rec, abstain = "no_edge", None
            post_fields = {
                "posterior_prob": post_p,
                "posterior_edge": post_edge,
                "posterior_edge_bps": post_edge_bps,
                "posterior_ev_per_dollar": round(post_p / effective_price - 1.0, 4) if effective_price > 0 else 0.0,
                "posterior_kelly_full": post_kelly_full,
                "posterior_kelly_stake": round(post_kelly_full * kelly_fraction * shrink, 4),
                "kelly_shrink": shrink,
                "posterior_recommendation": post_rec,
                "abstain_reason": abstain,
                "effective_sources": eff,
                "disagreement": fusion.get("disagreement"),
                "disagreement_pp": disagreement_pp,
                "evidence": fusion.get("evidence", []),
            }
        leg = {
            "outcome": bucket,
            "label": home_name if bucket == "home_win" else (away_name if bucket == "away_win" else "Draw"),
            "model_prob": round(model_prob, 4),
            "fair_decimal": _prob_to_decimal(model_prob),
            "fair_american": _prob_to_american(model_prob),
            "best_price": round(price, 4),
            "effective_price": effective_price,
            "fee_bps": fee_bps,
            "market_american": _prob_to_american(price),
            "best_venue": info["best_venue"],
            "cache_id": info.get("cache_id"),
            "outcome_name": info.get("outcome_name"),
            "fair_market_prob": fair_market,
            "edge": edge,
            "gross_edge": gross_edge,
            "edge_bps": edge_bps,
            "edge_pct": round(edge * 100, 2),
            "ev_per_dollar": ev_per_dollar,
            "kelly_full": kelly_full,
            "kelly_stake": kelly_stake,
            "stake_pct": round(kelly_stake * 100, 2),
            "confidence_tier": tier,
            "recommendation": "value" if is_value else "no_edge",
            "risk_flags": flags,
        }
        if bankroll is not None:
            leg["stake_amount"] = round(bankroll * kelly_stake, 2)
        leg.update(post_fields)
        legs.append(leg)

    if len(legs) < 3:
        warnings.append("Incomplete 1X2 market (fewer than 3 outcomes priced).")

    # top_pick = best +EV value leg that isn't flagged as model noise.
    eligible = [l for l in legs if l["recommendation"] == "value"
                and "edge_likely_model_noise" not in l["risk_flags"]]
    eligible.sort(key=lambda l: l["ev_per_dollar"], reverse=True)
    top_pick = eligible[0] if eligible else None

    conf_word = "low" if confidence < 0.4 else ("moderate" if confidence < 0.7 else "solid")
    if top_pick:
        recommendation = (
            "Value: back %s at %s @%.2f -- model %.0f%% vs market %.0f%%, edge %.1f%%, "
            "suggested stake %.2f%% of bankroll (quarter-Kelly). Model confidence: %s."
            % (top_pick["label"], top_pick["best_venue"], top_pick["best_price"],
               top_pick["model_prob"] * 100, top_pick["best_price"] * 100, top_pick["edge_pct"],
               top_pick["stake_pct"], conf_word)
        )
    elif legs:
        recommendation = "No actionable edge -- model and market broadly agree; pass."
    else:
        recommendation = "No reliable market prices to assess; pass."

    post_eligible = [l for l in legs if l.get("posterior_recommendation") == "value"]
    post_eligible.sort(key=lambda l: _to_float(l.get("posterior_ev_per_dollar")), reverse=True)
    posterior_top = post_eligible[0] if post_eligible else None
    abstain_reasons = sorted({l["abstain_reason"] for l in legs if l.get("abstain_reason")})
    eff_event = min((_to_float(f.get("effective_sources")) for f in fusions.values()), default=0.0)
    if posterior_top:
        post_summary = ("Posterior %.1f%% for %s vs %s @%.2f: edge %+.1fpp, H %.2f bits, %.1f effective sources."
                        % (posterior_top["posterior_prob"] * 100, posterior_top["label"], posterior_top["best_venue"],
                           posterior_top["best_price"], posterior_top["posterior_edge"] * 100, entropy or 0.0,
                           _to_float(posterior_top.get("effective_sources"))))
    elif abstain_reasons:
        post_summary = "Posterior abstains (%s); H %.2f bits, %.1f effective sources." % (
            ", ".join(abstain_reasons), entropy or 0.0, eff_event)
    elif fusions:
        post_summary = "Posterior sees no edge; H %.2f bits, %.1f effective sources." % (entropy or 0.0, eff_event)
    else:
        post_summary = "No posterior: no priced outcome to fuse."
    signal_competition = competition_profile(params.get("competition") or forecast.get("competition"))["slug"]
    posterior_block = {
        "version": POSTERIOR_VERSION,
        "competition": signal_competition,
        "weights": {"model": model_weight, **{k: v for k, v in weights.items() if k != "model"}},
        "by_outcome": {b: f.get("posterior") for b, f in fusions.items()},
        "entropy_bits": entropy,
        "uncertainty": uncertainty,
        "effective_sources": eff_event,
        "follower_rule": {"tolerance_logit": FOLLOWER_LOGIT_TOLERANCE, "weight_factor": FOLLOWER_WEIGHT_FACTOR},
        "abstain_reasons": abstain_reasons,
        "top_pick": posterior_top["outcome"] if posterior_top else None,
        "summary": post_summary,
        # fatia 3: where the weights came from, and where their track record lives
        "weights_source": "learned" if weights_learned else "default",
        "weights_updated_at": _text(params.get("weights_updated_at")) or None,
        "calibration_ref": f"{CALIBRATION_REF}?competition={signal_competition}",
    }

    caveats = MODEL_CAVEATS + GAP_CAVEATS + [SIGNAL_STAKE_CAVEAT, POSTERIOR_CAVEAT]
    signal = {
        "event_urn": _text(params.get("event_urn")) or _text(_first(forecast, "_id", "@id", "id")),
        "home_team": home_name,
        "away_team": away_name,
        "kickoff": forecast.get("schema:startDate"),
        "model_confidence": round(confidence, 3),
        "data_source": data_source,
        "kelly_fraction": kelly_fraction,
        "fee_bps": fee_bps,
        "vig_pct": round((overround - 1.0) * 100, 2) if overround > 0 else None,
        "legs": legs,
        "top_pick": top_pick,
        "recommendation": recommendation,
        "posterior": posterior_block,
        "caveats": caveats,
        "disclaimer": DISCLAIMER,
    }
    return {"status": True, "data": {"signal": signal, "recommendation": recommendation,
                                     "top_pick": top_pick, "warnings": warnings, "disclaimer": DISCLAIMER}}


def _single_audit(forecast: dict[str, Any], home_goals: int, away_goals: int) -> dict[str, Any]:
    probs = forecast.get("probabilities") or {}
    hw, dw, aw = _to_float(probs.get("home_win")), _to_float(probs.get("draw")), _to_float(probs.get("away_win"))
    ov, un = _to_float(probs.get("over_2_5")), _to_float(probs.get("under_2_5"))
    total = home_goals + away_goals
    a_home = 1 if home_goals > away_goals else 0
    a_draw = 1 if home_goals == away_goals else 0
    a_away = 1 if home_goals < away_goals else 0
    a_over = 1 if total > 2.5 else 0
    brier_home = (hw - a_home) ** 2
    brier_draw = (dw - a_draw) ** 2
    brier_away = (aw - a_away) ** 2
    brier_over = (ov - a_over) ** 2
    combined = (brier_home + brier_draw + brier_away) / 3
    probs3 = {"home_win": hw, "draw": dw, "away_win": aw}
    predicted = max(probs3, key=probs3.get)
    predicted_prob = probs3[predicted]
    actual_outcome = _result_outcome(home_goals, away_goals)
    cbin = min(int(predicted_prob * 10), 9)
    event_urn = _canonical_event_urn(_first(forecast, "_id", "@id", "id"))
    return {
        "metadata": {"event_urn": event_urn},
        "_id": event_urn,
        "event_urn": event_urn,
        "fixture_id": _text((forecast.get("provider_ids") or {}).get("api_football")),
        "predicted_probabilities": {"home_win": round(hw, 4), "draw": round(dw, 4),
                                    "away_win": round(aw, 4), "over_2_5": round(ov, 4), "under_2_5": round(un, 4)},
        "actual_result": {"home_goals": home_goals, "away_goals": away_goals,
                          "total_goals": total, "outcome": actual_outcome},
        "brier_scores": {"home_win": round(brier_home, 4), "draw": round(brier_draw, 4),
                         "away_win": round(brier_away, 4), "combined_1x2": round(combined, 4),
                         "over_2_5": round(brier_over, 4)},
        "calibration": {"predicted_outcome": predicted, "predicted_probability": round(predicted_prob, 4),
                        "actual_outcome": actual_outcome, "prediction_correct": predicted == actual_outcome,
                        "calibration_bin": cbin, "calibration_bin_label": f"{cbin * 10}-{(cbin + 1) * 10}%"},
        "exact_score_correct": _text(forecast.get("most_likely_score")) == f"{home_goals}-{away_goals}",
        "audited_at": _now_iso(),
        "disclaimer": DISCLAIMER,
    }


def _aggregate_audit(audits: list[dict[str, Any]]) -> dict[str, Any]:
    deduped: dict[str, dict[str, Any]] = {}
    for audit in audits:
        if not isinstance(audit, dict) or not audit.get("brier_scores"):
            continue
        key = _text(audit.get("fixture_id")) or _canonical_event_urn(
            audit.get("event_urn") or _first(audit, "_id", "@id", "id")
        )
        if not key:
            continue
        current = deduped.get(key)
        event_urn = _text(audit.get("event_urn") or _first(audit, "_id", "@id", "id"))
        current_urn = _text((current or {}).get("event_urn") or _first(current or {}, "_id", "@id", "id"))
        if current is None or (event_urn == _canonical_event_urn(event_urn), event_urn) > (
            current_urn == _canonical_event_urn(current_urn), current_urn
        ):
            deduped[key] = audit
    audits = [deduped[key] for key in sorted(deduped)]
    n = len(audits)
    if n == 0:
        return {"sample_size": 0, "sample_size_sufficient": False,
                "recommendation": "No audited forecasts yet.", "disclaimer": DISCLAIMER}
    avg_1x2 = sum(a["brier_scores"].get("combined_1x2", 0.25) for a in audits) / n
    avg_over = sum(a["brier_scores"].get("over_2_5", 0.25) for a in audits) / n
    correct = sum(1 for a in audits if (a.get("calibration") or {}).get("prediction_correct"))
    bins = [{"count": 0, "correct": 0, "sum_pred": 0.0} for _ in range(10)]
    for a in audits:
        cal = a.get("calibration") or {}
        b = int(cal.get("calibration_bin", 0))
        b = max(0, min(9, b))
        bins[b]["count"] += 1
        bins[b]["correct"] += 1 if cal.get("prediction_correct") else 0
        bins[b]["sum_pred"] += _to_float(cal.get("predicted_probability"))
    curve = []
    cal_error_num = 0.0
    for i, bk in enumerate(bins):
        if bk["count"] == 0:
            continue
        pred_avg = bk["sum_pred"] / bk["count"]
        actual_rate = bk["correct"] / bk["count"]
        curve.append({"bin": i, "label": f"{i * 10}-{(i + 1) * 10}%", "count": bk["count"],
                      "predicted_avg": round(pred_avg, 4), "actual_rate": round(actual_rate, 4)})
        cal_error_num += bk["count"] * abs(pred_avg - actual_rate)
    avg_cal_error = round(cal_error_num / n, 4)
    # combined_1x2 is the mean Brier over three outcomes, so a uniform
    # forecast has baseline 2/9. The binary over/under baseline remains 1/4.
    baseline_1x2 = round(2.0 / 9.0, 4)
    better = round(avg_1x2, 4) < baseline_1x2
    rec = ("1X2 mean Brier %.4f vs %.4f uniform baseline (%s); calibration error %.4f (target <0.05)."
           % (avg_1x2, baseline_1x2, "better than uniform" if better else "not better than uniform", avg_cal_error))
    return {
        "sample_size": n,
        "sample_size_sufficient": n >= 50,
        "brier_scores": {"avg_1x2": round(avg_1x2, 4), "avg_over_2_5": round(avg_over, 4),
                         "baseline_random": baseline_1x2,
                         "baseline_random_1x2": baseline_1x2,
                         "baseline_random_over_2_5": 0.25,
                         "is_better_than_random": better},
        "accuracy": {"correct": correct, "total": n, "accuracy_percent": round(100 * correct / n, 2)},
        "calibration": {"avg_calibration_error": avg_cal_error, "curve": curve},
        "recommendation": rec,
        "disclaimer": DISCLAIMER,
    }


def _normalize_score_pair(score: dict[str, Any]) -> dict[str, int] | None:
    """Return a complete non-negative integer score pair, or reject malformed data."""
    home, away = score.get("home"), score.get("away")
    if home is None and away is None:
        return None
    if home is None or away is None:
        raise ValueError("incomplete score")

    normalized = []
    for value in (home, away):
        if isinstance(value, bool):
            raise ValueError("invalid score")
        try:
            numeric = float(value)
        except (TypeError, ValueError):
            raise ValueError("invalid score") from None
        if not math.isfinite(numeric) or numeric < 0 or not numeric.is_integer():
            raise ValueError("invalid score")
        normalized.append(int(numeric))
    return {"home": normalized[0], "away": normalized[1]}


def select_backtest_finished_fixtures(request_data: dict[str, Any]) -> dict[str, Any]:
    """Select final fixtures, using the completed World Cup archive read-only."""
    params = _params(request_data)
    competition = _text(params.get("competition") or params.get("competition_slug")) or "world-cup-2026"
    live_fixtures = [
        fixture for fixture in _as_list(params.get("live_fixtures"))
        if isinstance(fixture, dict)
        and _text(((fixture.get("fixture") or {}).get("status") or {}).get("short")).upper() in _FINAL_STATUS
    ]
    if live_fixtures and competition != "world-cup-2026":
        return {
            "status": True,
            "data": {
                "finished_fixtures": live_fixtures,
                "fixture_status": "available",
                "provenance": "api-football-live",
                "warnings": [],
                "total_count": len(live_fixtures),
                "included_count": len(live_fixtures),
                "excluded_count": 0,
                "exclusion_reasons": {},
            },
        }

    cached_candidates: dict[str, list[dict[str, Any]]] = {}
    conflicted_fixture_ids: set[str] = set()
    exclusion_reasons: dict[str, int] = {}
    total_count = 0
    for event in _as_list(params.get("cached_events")):
        if not isinstance(event, dict) or event.get("machina_competition_slug") != "world-cup-2026":
            continue
        status = _text(event.get("sport:status") or event.get("status")).upper()
        provider_ids = event.get("provider_ids") if isinstance(event.get("provider_ids"), dict) else {}
        fixture_id = _text(provider_ids.get("api_football"))
        if not fixture_id or status not in _FINAL_STATUS:
            continue
        total_count += 1

        raw_score = event.get("score") if isinstance(event.get("score"), dict) else {}
        live_score = event.get("live_score") if isinstance(event.get("live_score"), dict) else {}
        extra_time = raw_score.get("extratime") if isinstance(raw_score.get("extratime"), dict) else {}
        full_time = raw_score.get("fulltime") if isinstance(raw_score.get("fulltime"), dict) else {}
        if status in {"AET", "PEN"}:
            if not full_time:
                exclusion_reasons["missing_regulation_score"] = exclusion_reasons.get("missing_regulation_score", 0) + 1
                continue
            score_candidates = (full_time,)
        else:
            score_candidates = (full_time, live_score, raw_score)
        try:
            goals = None
            for score in score_candidates:
                goals = _normalize_score_pair(score)
                if goals is not None:
                    break
            penalty = raw_score.get("penalty") if isinstance(raw_score.get("penalty"), dict) else {}
            penalty_goals = _normalize_score_pair(penalty) if status == "PEN" else None
        except ValueError:
            exclusion_reasons["invalid_score"] = exclusion_reasons.get("invalid_score", 0) + 1
            continue
        if goals is None:
            exclusion_reasons["missing_score"] = exclusion_reasons.get("missing_score", 0) + 1
            continue

        adapted = {
            "fixture": {"id": fixture_id, "status": {"short": status}},
            "goals": goals,
        }
        if penalty_goals is not None:
            adapted["score"] = {"penalty": penalty_goals}

        elapsed = live_score.get("elapsed")
        elapsed = float(elapsed) if isinstance(elapsed, (int, float)) else None
        candidate = {
            "fixture": adapted,
            "elapsed": elapsed,
            "richness": (
                1 if "score" in adapted else 0,
                {"FT": 0, "AET": 1, "PEN": 2}.get(status, 0),
                elapsed is not None,
                elapsed if elapsed is not None else -1.0,
                sum(
                    1 for score in (live_score, raw_score, full_time, extra_time, penalty)
                    if isinstance(score, dict) and score
                ),
            ),
        }
        cached_candidates.setdefault(fixture_id, []).append(candidate)

    cached_by_fixture: dict[str, dict[str, Any]] = {}
    for fixture_id, candidates in cached_candidates.items():
        by_goals: dict[tuple[Any, Any], list[dict[str, Any]]] = {}
        for candidate in candidates:
            goals = candidate["fixture"]["goals"]
            by_goals.setdefault((goals["home"], goals["away"]), []).append(candidate)

        if len(by_goals) > 1:
            newest_by_goals = {
                score: max(
                    (candidate["elapsed"] for candidate in score_candidates if candidate["elapsed"] is not None),
                    default=None,
                )
                for score, score_candidates in by_goals.items()
            }
            known_elapsed = [elapsed for elapsed in newest_by_goals.values() if elapsed is not None]
            if len(known_elapsed) != len(newest_by_goals) or known_elapsed.count(max(known_elapsed)) != 1:
                conflicted_fixture_ids.add(fixture_id)
                exclusion_reasons["conflicting_final_scores"] = exclusion_reasons.get("conflicting_final_scores", 0) + 1
                continue
            newest_score = next(score for score, elapsed in newest_by_goals.items() if elapsed == max(known_elapsed))
            candidates = by_goals[newest_score]

        penalty_candidates: dict[tuple[Any, Any], list[dict[str, Any]]] = {}
        for candidate in candidates:
            penalty = (candidate["fixture"].get("score") or {}).get("penalty")
            if penalty is not None:
                penalty_candidates.setdefault((penalty["home"], penalty["away"]), []).append(candidate)
        if len(penalty_candidates) > 1:
            newest_by_penalty = {
                score: max(
                    (candidate["elapsed"] for candidate in score_candidates if candidate["elapsed"] is not None),
                    default=None,
                )
                for score, score_candidates in penalty_candidates.items()
            }
            known_elapsed = [elapsed for elapsed in newest_by_penalty.values() if elapsed is not None]
            if len(known_elapsed) != len(newest_by_penalty) or known_elapsed.count(max(known_elapsed)) != 1:
                conflicted_fixture_ids.add(fixture_id)
                exclusion_reasons["conflicting_penalty_scores"] = exclusion_reasons.get("conflicting_penalty_scores", 0) + 1
                continue
            newest_penalty = next(
                score for score, elapsed in newest_by_penalty.items() if elapsed == max(known_elapsed)
            )
            candidates = [
                candidate for candidate in candidates
                if (candidate["fixture"].get("score") or {}).get("penalty") in (
                    None,
                    {"home": newest_penalty[0], "away": newest_penalty[1]},
                )
            ]

        cached_by_fixture[fixture_id] = max(candidates, key=lambda candidate: candidate["richness"])

    cached_fixtures = [
        cached_by_fixture[fixture_id]["fixture"]
        for fixture_id in sorted(cached_by_fixture)
    ]

    warnings = []
    if cached_fixtures:
        warnings.append(
            "Using cached World Cup 2026 final events; "
            "provider freshness and completeness are not inferred."
        )
    else:
        warnings.append("No usable final fixtures were returned live or found in the World Cup 2026 cache.")
    if conflicted_fixture_ids:
        warnings.append(
            "Excluded cached fixtures with conflicting final scores and no trustworthy freshness "
            "discriminator: %s." % ", ".join(sorted(conflicted_fixture_ids))
        )
    if params.get("cached_search_limit_reached"):
        warnings.append(
            "Cached World Cup 2026 event search reached its document limit; "
            "cached fallback may be incomplete."
        )
    return {
        "status": True,
        "data": {
            "finished_fixtures": cached_fixtures,
            "fixture_status": "partial" if cached_fixtures else "unavailable",
            "provenance": "worldcup-event-cache" if cached_fixtures else "none",
            "warnings": warnings,
            "total_count": total_count,
            "included_count": len(cached_fixtures),
            "excluded_count": max(0, total_count - len(cached_fixtures)),
            "exclusion_reasons": dict(sorted(exclusion_reasons.items())),
        },
    }


def compute_forecast_audit(request_data: dict[str, Any]) -> dict[str, Any]:
    """Brier + calibration audit. Modes: single | batch | aggregate (inferred if absent).

    single: forecast + actual_result {home_goals, away_goals}
    batch: forecasts[] + finished_fixtures[] (matched by api-football fixture id)
    aggregate: audit_results[] -> backtesting_report
    """
    params = _params(request_data)
    mode = _text(params.get("mode")).lower()
    if not mode:
        if params.get("audit_results") is not None:
            mode = "aggregate"
        elif params.get("forecasts") is not None:
            mode = "batch"
        else:
            mode = "single"

    if mode == "aggregate":
        report = _aggregate_audit(_as_list(params.get("audit_results")))
        return {"status": True, "data": {"backtesting_report": report,
                                         "_id": "worldcup:forecast-audit:aggregate",
                                         "metadata": {"event_urn": "worldcup:forecast-audit:aggregate"},
                                         "name_hint": "aggregate"}}

    if mode == "batch":
        by_fid: dict[str, tuple[int, int]] = {}
        for f in _as_list(params.get("finished_fixtures")):
            if not isinstance(f, dict):
                continue
            if _text(((f.get("fixture") or {}).get("status") or {}).get("short")).upper() not in _FINAL_STATUS:
                continue
            fid = _text((f.get("fixture") or {}).get("id"))
            goals = f.get("goals") or {}
            if fid and goals.get("home") is not None and goals.get("away") is not None:
                by_fid[fid] = (int(goals["home"]), int(goals["away"]))
        forecasts_by_fixture: dict[str, dict[str, Any]] = {}
        pre_exclusion_reasons: dict[str, int] = {}
        for fc in _as_list(params.get("forecasts")):
            if not isinstance(fc, dict):
                continue
            fid = _text((fc.get("provider_ids") or {}).get("api_football"))
            if not fid:
                pre_exclusion_reasons["missing_provider_fixture_id"] = pre_exclusion_reasons.get("missing_provider_fixture_id", 0) + 1
                continue
            current = forecasts_by_fixture.get(fid)
            event_urn = _text(_first(fc, "_id", "@id", "id"))
            canonical_urn = _canonical_event_urn(event_urn)
            current_urn = _text(_first(current or {}, "_id", "@id", "id"))
            if current is None or (event_urn == canonical_urn, event_urn) > (
                current_urn == _canonical_event_urn(current_urn), current_urn
            ):
                forecasts_by_fixture[fid] = fc
        events_by_fixture: dict[str, dict[str, Any]] = {}
        for event in _as_list(params.get("events")):
            if not isinstance(event, dict):
                continue
            provider_ids = event.get("provider_ids") if isinstance(event.get("provider_ids"), dict) else {}
            fid = _text(provider_ids.get("api_football"))
            if fid:
                events_by_fixture[fid] = event
        audits = []
        exclusion_reasons: dict[str, int] = dict(pre_exclusion_reasons)
        require_pre_kickoff = params.get("require_pre_kickoff") is True
        for fid in sorted(forecasts_by_fixture):
            fc = forecasts_by_fixture[fid]
            if require_pre_kickoff:
                probabilities = fc.get("probabilities") if isinstance(fc.get("probabilities"), dict) else {}
                required_probabilities = ("home_win", "draw", "away_win")
                totals_probabilities = ("over_2_5", "under_2_5")
                invalid_probabilities = any(
                    key not in probabilities
                    or isinstance(probabilities.get(key), bool)
                    or not isinstance(probabilities.get(key), (int, float))
                    or not math.isfinite(float(probabilities.get(key)))
                    or float(probabilities.get(key)) < 0
                    or float(probabilities.get(key)) > 1
                    for key in required_probabilities + totals_probabilities
                )
                if not invalid_probabilities:
                    invalid_probabilities = (
                        abs(sum(float(probabilities[key]) for key in required_probabilities) - 1.0) > 0.01
                        or abs(sum(float(probabilities[key]) for key in totals_probabilities) - 1.0) > 0.01
                    )
                if invalid_probabilities:
                    reason = "invalid_probability_schema"
                    exclusion_reasons[reason] = exclusion_reasons.get(reason, 0) + 1
                    continue
                model = fc.get("model") if isinstance(fc.get("model"), dict) else {}
                computed_raw = _text(model.get("computed_at"))
                if not computed_raw:
                    reason = "missing_forecast_timestamp"
                    exclusion_reasons[reason] = exclusion_reasons.get(reason, 0) + 1
                    continue
                computed_at = _parse_iso(computed_raw)
                if computed_at is None:
                    reason = "unparseable_forecast_timestamp"
                    exclusion_reasons[reason] = exclusion_reasons.get(reason, 0) + 1
                    continue
                event = events_by_fixture.get(fid) or {}
                kickoff_raw = _text(_first(event, "schema:startDate", "start_date"))
                kickoff = _parse_iso(kickoff_raw)
                if kickoff is None:
                    reason = "missing_event_kickoff" if not kickoff_raw else "unparseable_event_kickoff"
                    exclusion_reasons[reason] = exclusion_reasons.get(reason, 0) + 1
                    continue
                if computed_at >= kickoff:
                    reason = "forecast_at_or_after_kickoff"
                    exclusion_reasons[reason] = exclusion_reasons.get(reason, 0) + 1
                    continue
            res = by_fid.get(fid)
            if not res:
                reason = "missing_regulation_result"
                exclusion_reasons[reason] = exclusion_reasons.get(reason, 0) + 1
                continue
            audits.append(_single_audit(fc, res[0], res[1]))
        total_count = len(forecasts_by_fixture) + sum(pre_exclusion_reasons.values())
        return {"status": True, "data": {
            "audits": audits,
            "count": len(audits),
            "total_count": total_count,
            "included_count": len(audits),
            "excluded_count": total_count - len(audits),
            "exclusion_reasons": dict(sorted(exclusion_reasons.items())),
            "sources": ["worldcup:event", "worldcup:model-forecast"] if require_pre_kickoff else [],
            "disclaimer": DISCLAIMER,
        }}

    # single
    forecast = params.get("forecast") or {}
    actual = params.get("actual_result") or {}
    hg = actual.get("home_goals", (actual.get("goals") or {}).get("home"))
    ag = actual.get("away_goals", (actual.get("goals") or {}).get("away"))
    if not forecast or hg is None or ag is None:
        return {"status": False, "data": {"error": "single mode needs forecast + actual_result {home_goals, away_goals}"}}
    return {"status": True, "data": {"audit_result": _single_audit(forecast, int(hg), int(ag)), "disclaimer": DISCLAIMER}}


# -- Closing Line Value (CLV) tracking ---------------------------------------
# CLV = closing_price - entry_price (in cents) — did our signal's entry beat the
# market's closing line? The betting-native proof-of-skill that pairs with the
# Brier/calibration audit above. Pipeline: log value picks at signal time (entry)
# -> capture the last pre-kickoff snapshot once the fixture is final (closing) ->
# two-proportion Z-test on CLV+ vs CLV- win rates.

_CLV_NEUTRAL_CENTS = 0.5  # |CLV| <= 0.5c -> neutral bucket, excluded from the Z-test
_CLV_MIN_BUCKET = 30      # per-bucket sample needed before the Z-test is trustworthy


def _result_outcome(home_goals: int, away_goals: int) -> str:
    """1X2 outcome from a final score."""
    if home_goals > away_goals:
        return "home_win"
    if home_goals < away_goals:
        return "away_win"
    return "draw"


def _normal_cdf(z: float) -> float:
    """Standard-normal CDF via math.erf (stdlib)."""
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def build_signal_ledger_rows(request_data: dict[str, Any]) -> dict[str, Any]:
    """Log each value signal as a CLV ledger entry (insert-only).

    For every forecast with linked markets, run compute_signal and emit one row per
    value leg: the entry price + model prob + edge + the source market (cache_id /
    outcome_name) needed to later capture the closing line. Insert-only -- rows whose
    _id ("{event_urn}:{outcome}") already exists are skipped, so entry_price stays the
    FIRST time we flagged value (the true entry).

    Params: forecasts[], markets[], existing_ids[] (already-logged row ids), now_iso
      (optional), min_edge_bps / kelly_fraction / fee_bps / source_weights / weights_updated_at
      (passed through to compute_signal).

    Calibration sample (fatia 3): unless emit_calibration is False, ALSO emits one
    `calibration_rows` entry per 1X2 leg of every forecast with markets -- value or not --
    carrying each source's probability (`sources`), the posterior, the model and the best
    market price, so the resolved result can score every source without the value-pick
    selection bias of the CLV ledger. Insert-only too (existing_calibration_ids), id
    "{event_urn}:{outcome}:cal"; `competition` tags the rows (default world-cup-2026).
    """
    params = _params(request_data)
    existing = {_text(x) for x in _as_list(params.get("existing_ids")) if _text(x)}
    existing_cal = {_text(x) for x in _as_list(params.get("existing_calibration_ids")) if _text(x)}
    emit_calibration = params.get("emit_calibration") is not False
    competition = _text(params.get("competition")) or "world-cup-2026"
    now_iso = _text(params.get("now_iso")) or _now_iso()

    by_urn: dict[str, list[dict[str, Any]]] = {}
    for m in _as_list(params.get("markets")):
        if not isinstance(m, dict):
            continue
        urn = _text(m.get("event_urn"))
        if urn:
            by_urn.setdefault(urn, []).append(m)

    sig_params = {k: params.get(k) for k in ("min_edge_bps", "kelly_fraction", "fee_bps",
                                              "source_weights", "weights_updated_at")
                  if params.get(k) is not None}

    rows: list[dict[str, Any]] = []
    cal_rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    seen_cal: set[str] = set()
    for fc in _as_list(params.get("forecasts")):
        if not isinstance(fc, dict):
            continue
        event_urn = _text(_first(fc, "_id", "@id", "id"))
        evt_markets = by_urn.get(event_urn) or []
        if not event_urn or not evt_markets:
            continue
        row_competition = _text(fc.get("competition")) or competition   # the forecast's own competition wins
        sig = compute_signal({"params": dict(sig_params, forecast=fc, markets=evt_markets,
                                             event_urn=event_urn, competition=row_competition)}).get("data", {}).get("signal", {})
        fixture_id = _text((fc.get("provider_ids") or {}).get("api_football"))
        kickoff = fc.get("schema:startDate")
        posterior_meta = sig.get("posterior") or {}
        for leg in (sig.get("legs") or []):
            if emit_calibration:
                cal_id = "%s:%s:cal" % (event_urn, leg.get("outcome"))
                if cal_id not in existing_cal and cal_id not in seen_cal:
                    seen_cal.add(cal_id)
                    cal_rows.append({
                        "_id": cal_id,
                        "metadata": {"event_urn": event_urn, "outcome": leg.get("outcome"), "kind": "calibration"},
                        "event_urn": event_urn,
                        "outcome": leg.get("outcome"),
                        "outcome_name": leg.get("outcome_name"),
                        "competition": row_competition,
                        "kickoff": kickoff,
                        "fixture_id": fixture_id,
                        "data_source": fc.get("data_source"),
                        "model_prob": leg.get("model_prob"),
                        "posterior_prob": leg.get("posterior_prob"),
                        "market_prob": leg.get("best_price"),
                        "best_venue": leg.get("best_venue"),
                        "sources": [{k: e.get(k) for k in ("source", "family", "p", "weight", "follower_of")}
                                    for e in (leg.get("evidence") or []) if isinstance(e, dict)],
                        "recommendation": leg.get("recommendation"),
                        "posterior_recommendation": leg.get("posterior_recommendation"),
                        "weights_used": posterior_meta.get("weights"),
                        "weights_source": posterior_meta.get("weights_source"),
                        "posterior_version": POSTERIOR_VERSION,
                        "logged_at": now_iso,
                        "status": "pending",
                        "disclaimer": DISCLAIMER,
                    })
            if leg.get("recommendation") != "value":
                continue
            rid = "%s:%s" % (event_urn, leg.get("outcome"))
            if rid in existing or rid in seen:
                continue
            seen.add(rid)
            rows.append({
                "_id": rid,
                "metadata": {"event_urn": event_urn, "outcome": leg.get("outcome")},
                "event_urn": event_urn,
                "outcome": leg.get("outcome"),
                "label": leg.get("label"),
                "outcome_name": leg.get("outcome_name"),
                "cache_id": leg.get("cache_id"),
                "best_venue": leg.get("best_venue"),
                "entry_price": leg.get("best_price"),
                "model_prob": leg.get("model_prob"),
                "edge_bps": leg.get("edge_bps"),
                "confidence_tier": leg.get("confidence_tier"),
                # posterior (fatia 1): logged next to the model prob so settlement can score both
                "posterior_prob": leg.get("posterior_prob"),
                "posterior_edge_bps": leg.get("posterior_edge_bps"),
                "posterior_recommendation": leg.get("posterior_recommendation"),
                "effective_sources": leg.get("effective_sources"),
                "posterior_version": POSTERIOR_VERSION,
                "fixture_id": fixture_id,
                "kickoff": kickoff,
                "logged_at": now_iso,
                "status": "pending",
                "disclaimer": DISCLAIMER,
            })
    return {"status": True, "data": {"ledger_rows": rows, "count": len(rows),
                                     "calibration_rows": cal_rows, "calibration_count": len(cal_rows)}}


def _closing_price(snaps: list[dict[str, Any]], kickoff: Any, outcome_name: str) -> float | None:
    """Latest pre-kickoff snapshot price for an outcome (fallback: primary_price)."""
    ko = _parse_iso(kickoff)
    best_ts: datetime | None = None
    best_price: float | None = None
    for s in snaps:
        if not isinstance(s, dict):
            continue
        ts = _parse_iso(s.get("ts"))
        if ts is None or (ko is not None and ts >= ko):
            continue
        if best_ts is not None and ts <= best_ts:
            continue
        price = None
        for o in (s.get("outcomes") or []):
            if isinstance(o, dict) and _text(o.get("name")) == outcome_name and o.get("price") is not None:
                price = _to_float(o.get("price"))
                break
        if price is None and s.get("primary_price") is not None:
            price = _to_float(s.get("primary_price"))
        if price is None:
            continue
        best_ts, best_price = ts, price
    return best_price


def compute_clv(request_data: dict[str, Any]) -> dict[str, Any]:
    """Settle CLV for ledger rows whose fixture is now final.

    For each pending row: derive the actual 1X2 result and the closing line (latest
    pre-kickoff snapshot for the row's market/outcome), then CLV = (closing - entry)
    * 100 cents, bucketed CLV+/=/- at +/-0.5c, and won = (row outcome == actual).
    Already-settled rows carry forward unchanged so the first-captured closing line
    survives even after hourly snapshots age out. Rows with no pre-kickoff snapshot
    stay pending (unmeasured).

    Params: ledger_rows[], snapshots[] (worldcup:market-snapshot), finished_fixtures[],
      now_iso (optional).
    """
    params = _params(request_data)

    # regulation-time result: 1X2 legs settle on the 90 minutes (see _final_results_by_fixture)
    by_fid = _final_results_by_fixture(params.get("finished_fixtures"))

    snaps_by_cid: dict[str, list[dict[str, Any]]] = {}
    for s in _as_list(params.get("snapshots")):
        if not isinstance(s, dict):
            continue
        cid = _text(s.get("cache_id"))
        if cid:
            snaps_by_cid.setdefault(cid, []).append(s)

    now_iso = _text(params.get("now_iso")) or _now_iso()
    ledger: list[dict[str, Any]] = []
    settled_rows: list[dict[str, Any]] = []
    for row in _dedupe_rows(params.get("ledger_rows")):
        if row.get("clv_bucket"):           # already settled -> carry forward
            ledger.append(_with_store_key(row))
            continue
        res = by_fid.get(_text(row.get("fixture_id")))
        if not res:                         # fixture not final yet
            ledger.append(row)
            continue
        snaps = snaps_by_cid.get(_text(row.get("cache_id"))) or []
        closing = _closing_price(snaps, row.get("kickoff"), _text(row.get("outcome_name")))
        if closing is None:                 # no pre-kickoff snapshot -> unmeasured, stays pending
            ledger.append(row)
            continue
        entry = _to_float(row.get("entry_price"))
        clv_cents = round((closing - entry) * 100.0, 1)
        bucket = ("CLV+" if clv_cents > _CLV_NEUTRAL_CENTS
                  else ("CLV-" if clv_cents < -_CLV_NEUTRAL_CENTS else "CLV="))
        actual = _result_outcome(res[0], res[1])
        won = 1 if _text(row.get("outcome")) == actual else 0
        updated = _with_store_key(dict(row))   # re-attach the upsert key the store strips from `value`
        updated.update({
            "closing_price": round(closing, 4),
            "clv_cents": clv_cents,
            "clv_bucket": bucket,
            "won": won,
            # binary Brier of the logged pick (won in {0,1}); lower is better. posterior vs
            # market_entry is the fusion's proof-of-skill (design note "Bayes no OG Edge", fatia 1)
            "brier_model": round((_to_float(row.get("model_prob")) - won) ** 2, 4) if row.get("model_prob") is not None else None,
            "brier_posterior": round((_to_float(row.get("posterior_prob")) - won) ** 2, 4) if row.get("posterior_prob") is not None else None,
            "brier_market_entry": round((_to_float(row.get("entry_price")) - won) ** 2, 4) if row.get("entry_price") is not None else None,
            "actual_outcome": actual,
            "status": "settled",
            "settled_at": now_iso,
        })
        ledger.append(updated)
        settled_rows.append(updated)
    return {"status": True, "data": {"ledger": ledger, "settled_rows": settled_rows,
                                     "settled_count": len(settled_rows)}}


def compute_clv_report(request_data: dict[str, Any]) -> dict[str, Any]:
    """Two-proportion Z-test on CLV+ vs CLV- win rates -- the CLV track record.

    Settled rows split into CLV+ (entry beat the close) and CLV- (close beat entry);
    the gap between their win rates, with a pooled-variance Z-test, is the skill
    signal -- a model with real edge wins far more often when it also beat the close.
    Gated on >=30 settled rows per bucket before the gap is read as meaningful.

    Params: clv_rows[] (settled ledger rows). Saves to worldcup:clv-report:aggregate.
    """
    params = _params(request_data)
    rows = [r for r in _as_list(params.get("clv_rows"))
            if isinstance(r, dict) and r.get("clv_bucket") and r.get("won") is not None]

    plus = [r for r in rows if r.get("clv_bucket") == "CLV+"]
    minus = [r for r in rows if r.get("clv_bucket") == "CLV-"]
    neutral = [r for r in rows if r.get("clv_bucket") == "CLV="]
    n_plus, n_minus = len(plus), len(minus)
    wins_plus = sum(1 for r in plus if r.get("won"))
    wins_minus = sum(1 for r in minus if r.get("won"))

    measured = [r for r in rows if r.get("clv_cents") is not None]
    avg_clv = round(sum(_to_float(r.get("clv_cents")) for r in measured) / len(measured), 2) if measured else None
    clv_positive_rate = round(100.0 * n_plus / (n_plus + n_minus), 1) if (n_plus + n_minus) else None

    wr_plus = round(100.0 * wins_plus / n_plus, 1) if n_plus else None
    wr_minus = round(100.0 * wins_minus / n_minus, 1) if n_minus else None
    z = p_value = gap_pp = None
    if n_plus and n_minus:
        p1, p2 = wins_plus / n_plus, wins_minus / n_minus
        pooled = (wins_plus + wins_minus) / (n_plus + n_minus)
        se = math.sqrt(pooled * (1.0 - pooled) * (1.0 / n_plus + 1.0 / n_minus))
        if se > 0:
            z = round((p1 - p2) / se, 3)
            p_value = round(2.0 * (1.0 - _normal_cdf(abs(z))), 5)
        gap_pp = round((p1 - p2) * 100.0, 1)

    by_tier: dict[str, dict[str, Any]] = {}
    for r in rows:
        t = _text(r.get("confidence_tier")) or "unknown"
        d = by_tier.setdefault(t, {"count": 0, "clv_positive": 0, "wins": 0, "sum_clv": 0.0})
        d["count"] += 1
        d["clv_positive"] += 1 if r.get("clv_bucket") == "CLV+" else 0
        d["wins"] += 1 if r.get("won") else 0
        d["sum_clv"] += _to_float(r.get("clv_cents"))
    tier_breakdown = {t: {"count": d["count"], "clv_positive": d["clv_positive"],
                          "win_rate": round(100.0 * d["wins"] / d["count"], 1) if d["count"] else None,
                          "avg_clv_cents": round(d["sum_clv"] / d["count"], 2) if d["count"] else None}
                      for t, d in by_tier.items()}

    def _mean_of(key: str) -> tuple[float | None, int]:
        vals = [_to_float(r.get(key)) for r in rows if r.get(key) is not None]
        return (round(sum(vals) / len(vals), 4), len(vals)) if vals else (None, 0)

    brier_model, n_bm = _mean_of("brier_model")
    brier_posterior, n_bp = _mean_of("brier_posterior")
    brier_market, n_bk = _mean_of("brier_market_entry")
    brier = {
        "model": brier_model, "posterior": brier_posterior, "market_entry": brier_market,
        "n": {"model": n_bm, "posterior": n_bp, "market_entry": n_bk},
        "posterior_beats_market": (brier_posterior < brier_market) if (brier_posterior is not None and brier_market is not None) else None,
        "note": "binary Brier of logged picks, lower is better; posterior vs market_entry is the fusion's proof-of-skill (posterior v0 weights are uncalibrated priors until fatia 3)",
    }

    sample_size = n_plus + n_minus
    sufficient = n_plus >= _CLV_MIN_BUCKET and n_minus >= _CLV_MIN_BUCKET
    if not sample_size:
        rec = "No settled signals yet -- CLV accrues once matches finish."
    elif not sufficient:
        rec = ("CLV sample insufficient (CLV+ %d / CLV- %d; need >=%d each). Avg CLV %s c."
               % (n_plus, n_minus, _CLV_MIN_BUCKET, avg_clv))
    else:
        rec = ("CLV+ signals win %.1f%% vs CLV- %.1f%% (gap %.1fpp, z=%s, p=%s); avg CLV %s c."
               % (wr_plus, wr_minus, gap_pp, z, p_value, avg_clv))

    report = {
        "sample_size": sample_size,
        "sample_size_sufficient": sufficient,
        "counts": {"clv_positive": n_plus, "clv_negative": n_minus, "clv_neutral": len(neutral),
                   "settled_total": len(rows)},
        "win_rates": {"clv_positive": wr_plus, "clv_negative": wr_minus, "gap_pp": gap_pp},
        "z_test": {"z": z, "p_value": p_value, "method": "two-proportion pooled Z-test"},
        "avg_clv_cents": avg_clv,
        "clv_positive_rate": clv_positive_rate,
        "by_confidence_tier": tier_breakdown,
        "brier": brier,
        "recommendation": rec,
        "disclaimer": DISCLAIMER,
    }
    return {"status": True, "data": {"clv_report": report,
                                     "_id": "worldcup:clv-report:aggregate",
                                     "metadata": {"event_urn": "worldcup:clv-report:aggregate"}}}


# -- Prematch enrichment scheduling ------------------------------------------
# Countdown-aware refresh tiers: (countdown < N hours) -> refresh every M hours.
# Closer to kickoff = fresher. Beyond the last tier -> 72h.
_PREMATCH_TIERS = [(24.0, 2.0), (72.0, 6.0), (168.0, 48.0)]


def _parse_iso(value: Any) -> datetime | None:
    raw = _text(value)
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def select_prematch_fixtures(request_data: dict[str, Any]) -> dict[str, Any]:
    """Pick upcoming fixtures due for prematch enrichment, nearest kickoff first.

    Replaces the flat "first N events" selection with a countdown-aware staleness
    rule: a fixture is due when it has never been enriched OR its last enrichment
    is older than the tier interval for its kickoff countdown (see _PREMATCH_TIERS).
    Finished fixtures and those kicked off > 6h ago are skipped.

    Params: events (worldcup:event docs), limit (default 10), force (ignore
    staleness), now_iso (optional, for testing).
    """
    params = _params(request_data)
    try:
        limit = max(1, int(params.get("limit") or 10))
    except (TypeError, ValueError):
        limit = 10
    force = bool(params.get("force", False))
    now = _parse_iso(params.get("now_iso")) or datetime.now(timezone.utc)

    selected: list[tuple[datetime, dict[str, Any]]] = []
    for ev in _as_list(params.get("events")):
        if not isinstance(ev, dict):
            continue
        if _text(ev.get("sport:status")).upper() in _FINAL_STATUS:
            continue
        ko = _parse_iso(ev.get("schema:startDate"))
        if ko is None:
            continue
        countdown_h = (ko - now).total_seconds() / 3600.0
        if countdown_h < -6:  # already kicked off long ago (and not flagged final) — skip
            continue
        cd = countdown_h if countdown_h > 0 else 0.0
        interval_h = 72.0
        for max_h, iv in _PREMATCH_TIERS:
            if cd < max_h:
                interval_h = iv
                break
        last = _parse_iso(ev.get("prematch_research_at"))
        due = force or last is None or (now - last).total_seconds() / 3600.0 >= interval_h
        if due:
            selected.append((ko, ev))

    selected.sort(key=lambda x: x[0])
    fixtures = [ev for _, ev in selected[:limit]]
    return {
        "status": True,
        "data": {"fixtures": fixtures, "count": len(fixtures), "considered": len(_as_list(params.get("events")))},
    }


# -- Calibration: Brier per source, learned weights (OG Edge, fatia 3) --------
#
# Markets resolve, so the fusion weights need not stay operator priors. Every
# forecast with markets logs one calibration row per 1X2 outcome (ALL legs, not
# only the value picks the CLV ledger keeps), the row is settled against the
# final score, and the report scores the fused posterior, the model, the best
# market price and each source family with Brier, log-loss and a reliability
# curve. Weights are learned by an exponential blend towards 1/Brier, so the
# best source drifts to 1.0 and the rest settle at their relative sharpness.
# "/calibration is the product inside the product": nobody should read a 55%
# posterior without seeing, in the same contract, how often 55% came true.

CALIBRATION_VERSION = "calibration v0"
CALIBRATION_LAMBDA = 0.2             # memory of the weight update: w <- (1-λ)·w + λ·target
CALIBRATION_MIN_RESOLVED = 30        # settled rows a source needs before its weight moves
CALIBRATION_MIN_SAMPLE = 50          # report-level sufficiency
CALIBRATION_WEIGHT_FLOOR = 0.1
CALIBRATION_BINS = 10
CALIBRATION_WINDOW_DAYS = 90
CALIBRATION_FAMILIES = ("model", "bookmaker", "polymarket", "kalshi")
CALIBRATION_REPORT_ID = "worldcup:calibration-report:aggregate"
CALIBRATION_REF = "/world-cup/v1/calibration"
CALIBRATION_CAVEAT = (
    "calibration v0: Brier/log-loss over settled 1X2 legs of forecasts that had markets (one row "
    "per outcome, value pick or not); reliability bins under 10 rows are noisy; learned weights "
    "move only for sources with >= 30 settled rows, by an exponential blend towards 1/Brier "
    "relative to the best source, clipped to [0.1, 1.0]. Decision support, not betting advice."
)


def _final_results_by_fixture(finished_fixtures: Any, regulation_time: bool = True) -> dict[str, tuple[int, int]]:
    """api-football fixture id -> (home_goals, away_goals) for FT/AET/PEN fixtures.

    1X2 markets (and Kalshi "Reg Time" legs, and the Dixon-Coles forecast) are about the 90
    minutes, so a knockout tie decided in extra time or on penalties must settle on
    `score.fulltime`, not on the final `goals` -- otherwise a regulation-time draw scores as
    a home/away win and every source looks wrong at once (seen on world-cup-2: knockout
    draws priced 0.99 by Kalshi settled as losses). `regulation_time=False` keeps `goals`."""
    by_fid: dict[str, tuple[int, int]] = {}
    for f in _as_list(finished_fixtures):
        if not isinstance(f, dict):
            continue
        fixture = f.get("fixture") or {}
        if _text((fixture.get("status") or {}).get("short")).upper() not in _FINAL_STATUS:
            continue
        fid = _text(fixture.get("id"))
        goals = f.get("goals") or {}
        if regulation_time:
            score = f.get("score") if isinstance(f.get("score"), dict) else {}
            fulltime = score.get("fulltime") if isinstance(score.get("fulltime"), dict) else {}
            if fulltime.get("home") is not None and fulltime.get("away") is not None:
                goals = fulltime
        if fid and goals.get("home") is not None and goals.get("away") is not None:
            by_fid[fid] = (int(goals["home"]), int(goals["away"]))
    return by_fid


def settle_calibration_rows(request_data: dict[str, Any]) -> dict[str, Any]:
    """Settle pending calibration rows whose fixture is final: won = (row outcome == actual 1X2).

    Params: rows[] (worldcup:calibration-sample), finished_fixtures[] (api-football), now_iso.
    Already-settled rows carry forward unchanged; rows whose fixture is not final stay pending.
    """
    params = _params(request_data)
    by_fid = _final_results_by_fixture(params.get("finished_fixtures"))
    now_iso = _text(params.get("now_iso")) or _now_iso()
    rows: list[dict[str, Any]] = []
    settled: list[dict[str, Any]] = []
    for row in _dedupe_rows(params.get("rows")):
        if row.get("status") == "settled" and row.get("won") is not None:
            rows.append(_with_store_key(row, kind="calibration"))
            continue
        result = by_fid.get(_text(row.get("fixture_id")))
        if not result:
            rows.append(row)
            continue
        actual = _result_outcome(result[0], result[1])
        updated = _with_store_key(dict(row), kind="calibration")
        updated.update({
            "actual_outcome": actual,
            "won": 1 if _text(row.get("outcome")) == actual else 0,
            "status": "settled",
            "settled_at": now_iso,
        })
        rows.append(updated)
        settled.append(updated)
    return {"status": True, "data": {"rows": rows, "settled_rows": settled, "settled_count": len(settled)}}


def _with_store_key(row: dict[str, Any], kind: str | None = None) -> dict[str, Any]:
    """Re-attach the document-store upsert key to a row loaded back from the store.

    The document runner pops `metadata` out of the saved value (it lives on the document,
    not inside `value`), so a row read via `d.get('value')` comes back WITHOUT the metadata
    it was saved with. Writing it back as-is upserts on name + empty metadata: every row in
    the batch collapses into one document and the originals stay untouched. Rebuild the key
    from the row's own fields before re-saving (ledger: {event_urn, outcome}; calibration
    sample: {event_urn, outcome, kind})."""
    meta = row.get("metadata")
    if not isinstance(meta, dict) or not meta:
        meta = {"event_urn": _text(row.get("event_urn")), "outcome": _text(row.get("outcome"))}
        if kind:
            meta["kind"] = kind
        row["metadata"] = meta
    if not row.get("_id"):
        suffix = ":cal" if kind == "calibration" else ""
        row["_id"] = "%s:%s%s" % (_text(row.get("event_urn")), _text(row.get("outcome")), suffix)
    return row


def _dedupe_rows(rows: Any) -> list[dict[str, Any]]:
    """One row per `_id`, preferring a settled copy over a pending one (collapsed-upsert leftovers)."""
    by_id: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for row in _as_list(rows):
        if not isinstance(row, dict):
            continue
        rid = _text(row.get("_id")) or "%s:%s" % (_text(row.get("event_urn")), _text(row.get("outcome")))
        current = by_id.get(rid)
        if current is None:
            by_id[rid] = row
            order.append(rid)
        elif row.get("status") == "settled" and current.get("status") != "settled":
            by_id[rid] = row
    return [by_id[rid] for rid in order]


def _calibration_metrics(pairs: list[tuple[float, int]], bins: int = CALIBRATION_BINS) -> dict[str, Any]:
    """Brier, log-loss, base rate and a reliability curve for (probability, outcome) pairs."""
    n = len(pairs)
    if n == 0:
        return {"n": 0, "brier": None, "log_loss": None, "base_rate": None, "calibration_error": None, "reliability": []}
    eps = 1e-6
    brier = sum((p - y) ** 2 for p, y in pairs) / n
    log_loss = 0.0
    for p, y in pairs:
        q = min(max(p, eps), 1.0 - eps)
        log_loss -= y * math.log(q) + (1 - y) * math.log(1.0 - q)
    log_loss /= n
    buckets = [{"n": 0, "sum_p": 0.0, "wins": 0} for _ in range(bins)]
    for p, y in pairs:
        idx = min(bins - 1, max(0, int(p * bins)))
        buckets[idx]["n"] += 1
        buckets[idx]["sum_p"] += p
        buckets[idx]["wins"] += y
    reliability: list[dict[str, Any]] = []
    error = 0.0
    for i, bucket in enumerate(buckets):
        if not bucket["n"]:
            continue
        predicted = bucket["sum_p"] / bucket["n"]
        observed = bucket["wins"] / bucket["n"]
        reliability.append({"bin": f"{i / bins:.1f}-{(i + 1) / bins:.1f}", "predicted": round(predicted, 4),
                            "observed": round(observed, 4), "n": bucket["n"]})
        error += bucket["n"] * abs(predicted - observed)
    return {
        "n": n,
        "brier": round(brier, 4),
        "log_loss": round(log_loss, 4),
        "base_rate": round(sum(y for _, y in pairs) / n, 4),
        "calibration_error": round(error / n, 4),
        "reliability": reliability,
    }


def _learn_weights(weights_in_use: dict[str, float], by_source: dict[str, dict[str, Any]],
                   lam: float, min_resolved: int) -> tuple[dict[str, float], list[str]]:
    """w_i <- (1-λ)·w_i + λ·(Brier_best / Brier_i), clipped to [floor, 1.0].

    The target of each eligible source is its inverse Brier relative to the best eligible source,
    so the sharpest source drifts towards 1.0 and the others towards their relative sharpness;
    λ is the memory (small: do not chase noise; large: react to a degraded source). Sources with
    fewer than min_resolved settled rows keep their weight in use. Returns (weights, updated)."""
    learned = {k: round(float(v), 4) for k, v in weights_in_use.items()}
    eligible = {fam: 1.0 / stats["brier"] for fam, stats in by_source.items()
                if stats.get("n", 0) >= min_resolved and stats.get("brier")}
    if not eligible:
        return learned, []
    raw_max = max(eligible.values())
    for fam, raw in eligible.items():
        current = float(weights_in_use.get(fam, DEFAULT_VENUE_WEIGHT))
        blended = (1.0 - lam) * current + lam * (raw / raw_max)
        learned[fam] = round(min(1.0, max(CALIBRATION_WEIGHT_FLOOR, blended)), 4)
    return learned, sorted(eligible)


def compute_calibration(request_data: dict[str, Any]) -> dict[str, Any]:
    """Calibration report over settled calibration rows (OG Edge, fatia 3).

    Params:
      - rows: worldcup:calibration-sample rows (pending rows are counted, settled ones scored)
      - weights_in_use: fusion weights currently applied (defaults to DEFAULT_SOURCE_WEIGHTS)
      - previous_weights_updated_at: carried when no weight moves this run
      - window_days (90), competition ('' = all), venue ('' = none highlighted)
      - lambda, min_resolved, min_sample, now_iso (optional overrides)

    Scores the posterior, the model, the best market price and each source family (Brier,
    log-loss, reliability curve), decides `posterior_beats_market`, and learns the weights.
    Pure arithmetic; the same rows always give the same report.
    """
    params = _params(request_data)
    now_iso = _text(params.get("now_iso")) or _now_iso()
    now_ts = _ts_epoch(now_iso) or int(time.time())
    window_days = _num(params.get("window_days"), CALIBRATION_WINDOW_DAYS)
    competition = _lower(params.get("competition"))
    venue = _lower(params.get("venue"))
    lam = min(1.0, max(0.0, _num(params.get("lambda"), CALIBRATION_LAMBDA)))
    min_resolved = int(_num(params.get("min_resolved"), CALIBRATION_MIN_RESOLVED))
    min_sample = int(_num(params.get("min_sample"), CALIBRATION_MIN_SAMPLE))
    weights_in_use = dict(DEFAULT_SOURCE_WEIGHTS)
    if isinstance(params.get("weights_in_use"), dict):
        for k, v in params["weights_in_use"].items():
            try:
                weights_in_use[_lower(k)] = max(0.0, float(v))
            except (TypeError, ValueError):
                continue
    cutoff_ts = int(now_ts - window_days * 86400) if window_days and window_days > 0 else None

    settled: list[dict[str, Any]] = []
    n_pending = n_outside = 0
    for row in _dedupe_rows(params.get("rows")):
        if competition and _lower(row.get("competition")) != competition:
            continue
        if row.get("status") != "settled" or row.get("won") is None:
            n_pending += 1
            continue
        kickoff_ts = _ts_epoch(row.get("kickoff"))
        if cutoff_ts is not None and kickoff_ts is not None and kickoff_ts < cutoff_ts:
            n_outside += 1
            continue
        settled.append(row)

    pairs: dict[str, list[tuple[float, int]]] = {"posterior": [], "model": [], "market": []}
    family_pairs: dict[str, list[tuple[float, int]]] = {fam: [] for fam in CALIBRATION_FAMILIES}
    for row in settled:
        y = 1 if row.get("won") else 0
        for key, field in (("posterior", "posterior_prob"), ("model", "model_prob"), ("market", "market_prob")):
            if row.get(field) is not None:
                pairs[key].append((_to_float(row.get(field)), y))
        per_family: dict[str, list[float]] = {}
        for src in _as_list(row.get("sources")):
            if not isinstance(src, dict) or src.get("p") is None:
                continue
            fam = _lower(src.get("family"))
            if fam in family_pairs:
                per_family.setdefault(fam, []).append(_to_float(src.get("p")))
        for fam, probs in per_family.items():
            family_pairs[fam].append((sum(probs) / len(probs), y))

    posterior = _calibration_metrics(pairs["posterior"])
    model = _calibration_metrics(pairs["model"])
    market = _calibration_metrics(pairs["market"])
    by_source: dict[str, dict[str, Any]] = {}
    for fam in CALIBRATION_FAMILIES:
        metrics = _calibration_metrics(family_pairs[fam])
        if metrics["n"] == 0:
            continue
        by_source[fam] = dict(metrics, weight_in_use=weights_in_use.get(fam),
                              sample_sufficient=metrics["n"] >= min_resolved)
    learned, updated = _learn_weights(weights_in_use, by_source, lam, min_resolved)
    for fam in by_source:
        by_source[fam]["weight_learned"] = learned.get(fam)

    n_resolved = len(settled)
    uniform = round(sum((1.0 / 3.0 - (1 if r.get("won") else 0)) ** 2 for r in settled) / n_resolved, 4) if n_resolved else None
    beats = (posterior["brier"] < market["brier"]) if (posterior["brier"] is not None and market["brier"] is not None) else None
    weights_updated_at = now_iso if updated else (_text(params.get("previous_weights_updated_at")) or None)

    if not n_resolved:
        summary = "No settled calibration rows in the window yet; weights stay as in use."
    else:
        vs_market = ("beats" if beats else "does not beat") if beats is not None else "cannot be compared with"
        summary = ("Posterior Brier %s over %d settled legs (%s market %s, model %s, uniform %s); "
                   "log-loss %s; weights %s." % (
                       posterior["brier"], n_resolved, vs_market, market["brier"], model["brier"], uniform,
                       posterior["log_loss"],
                       ("updated for " + ", ".join(updated)) if updated else "unchanged (no source reached %d settled rows)" % min_resolved))

    report = {
        "version": CALIBRATION_VERSION,
        "competition": competition or "all",
        "venue": venue or None,
        "window_days": window_days,
        "cutoff": datetime.fromtimestamp(cutoff_ts, tz=timezone.utc).isoformat() if cutoff_ts is not None else None,
        "n_resolved": n_resolved,
        "n_pending": n_pending,
        "n_outside_window": n_outside,
        "sample_size_sufficient": n_resolved >= min_sample,
        "brier": posterior["brier"],
        "brier_market_baseline": market["brier"],
        "brier_model": model["brier"],
        "brier_uniform_baseline": uniform,
        "log_loss": posterior["log_loss"],
        "log_loss_market": market["log_loss"],
        "calibration_error": posterior["calibration_error"],
        "posterior_beats_market": beats,
        "reliability": posterior["reliability"],
        "reliability_market": market["reliability"],
        "by_source": by_source,
        "venue_stats": by_source.get(venue) if venue else None,
        "weights_in_use": weights_in_use,
        "weights_learned": learned,
        "weights_updated": updated,
        "weights_updated_at": weights_updated_at,
        "lambda": lam,
        "min_resolved": min_resolved,
        "computed_at": now_iso,
        "summary": summary,
        "caveat": CALIBRATION_CAVEAT,
        "disclaimer": DISCLAIMER,
    }
    if venue and venue not in by_source:
        report["warnings"] = [f"no settled rows priced by '{venue}' in the window"]
    report_id = f"worldcup:calibration-report:{competition}" if competition else CALIBRATION_REPORT_ID
    data: dict[str, Any] = {"calibration": report, "_id": report_id, "metadata": {"event_urn": report_id}}

    # fatia 4: one report per competition next to the aggregate -- catalogs and weights are per
    # competition, so get-signal reads the competition's own learned weights (falling back to
    # the aggregate, then to the v0 priors). Each chains from its own previous report.
    if params.get("split_by_competition") and not competition:
        by_comp = params.get("weights_by_competition") if isinstance(params.get("weights_by_competition"), dict) else {}
        updated_by_comp = params.get("updated_by_competition") if isinstance(params.get("updated_by_competition"), dict) else {}
        slugs = sorted({_lower(r.get("competition")) for r in _as_list(params.get("rows"))
                        if isinstance(r, dict) and _text(r.get("competition"))})
        reports = [{"_id": report_id, "metadata": {"event_urn": report_id}, "calibration": report}]
        for slug in slugs:
            sub = dict(params, competition=slug, split_by_competition=False,
                       weights_in_use=by_comp.get(slug) or params.get("weights_in_use") or {},
                       previous_weights_updated_at=updated_by_comp.get(slug) or "")
            sub_data = compute_calibration({"params": sub})["data"]
            reports.append({"_id": sub_data["_id"], "metadata": sub_data["metadata"], "calibration": sub_data["calibration"]})
        data["reports"] = reports
        data["competitions"] = slugs
    return {"status": True, "data": data}


# -- Completed-tournament archive serving -----------------------------------

LEGACY_FINAL_ARCHIVE_VERSION = "world-cup-2026-final-v1"
FINAL_ARCHIVE_VERSION = "world-cup-2026-final-v2"
NEXT_FINAL_ARCHIVE_VERSION = "world-cup-2026-final-v3"
SUPPORTED_FINAL_ARCHIVE_VERSIONS = {FINAL_ARCHIVE_VERSION, NEXT_FINAL_ARCHIVE_VERSION}
FINAL_RESULT_DETAILS_VERSION = "worldcup-result-details-v1"
FINAL_ARCHIVE_DOCUMENT = "worldcup:final-archive"
FINAL_ARCHIVE_MANIFEST_DOCUMENT = "worldcup:final-archive-manifest"
FINAL_ARCHIVE_FIXTURE_ENDPOINTS = {
    "worldcup-get-event-context",
    "worldcup-get-squads",
    "worldcup-get-injuries",
    "worldcup-get-player-performance-context",
    "worldcup-get-match-forecast",
    "worldcup-match-recap",
}
FINAL_ARCHIVE_ENDPOINTS = {
    "worldcup-resolve",
    "worldcup-get-schedule",
    "worldcup-get-event-context",
    "worldcup-get-standings",
    "worldcup-get-squads",
    "worldcup-get-injuries",
    "worldcup-get-player-performance-context",
    "worldcup-get-match-forecast",
    "worldcup-backtest-forecasts",
    "worldcup-match-recap",
    "worldcup-player-spotlight",
}


# Machine-readable causes for an unserved archive response (surfaced as
# `coverage.reason_code` / `archive.reason_code`). Request-side causes mean the
# caller can fix the request (the gateway answers 400/404 and never bills);
# archive-side causes mean nothing the caller does will help (503/502, never
# billed either). Before these codes existed every miss read as "No <version>
# archive row is available" — including a plain empty body — and was billed.
UNSERVED_REQUEST_REASONS = frozenset({
    "fixture_selector_required", "fixture_ambiguous", "fixture_not_found",
    "player_selector_required", "player_ambiguous", "player_not_found",
    "entity_selector_required", "entity_ambiguous", "entity_not_found",
    "unsupported_parameter",
})
UNSERVED_ARCHIVE_REASONS = frozenset({"archive_row_missing", "archive_error"})
FIXTURE_SELECTOR_FIELDS = ("event_urn", "provider_event_id", "event", "team", "opponent", "date")
PLAYER_SELECTOR_FIELDS = ("player_urn", "player_id", "player", "team", "team_id")
# Public request fields per archived endpoint, echoed as `coverage.accepted_fields`
# so an agent can self-correct without reading the OpenAPI document.
ARCHIVE_ACCEPTED_FIELDS = {
    "worldcup-resolve": ("id",),
    "worldcup-get-schedule": ("team", "opponent", "date_from", "date_to", "status", "limit", "offset"),
    "worldcup-get-event-context": FIXTURE_SELECTOR_FIELDS,
    "worldcup-get-standings": ("league", "season", "event_urn", "provider_event_id"),
    "worldcup-get-squads": FIXTURE_SELECTOR_FIELDS + ("home_team", "away_team"),
    "worldcup-get-injuries": FIXTURE_SELECTOR_FIELDS + ("league", "season"),
    "worldcup-get-player-performance-context": FIXTURE_SELECTOR_FIELDS + ("player_urn", "player_id", "player", "team_id"),
    "worldcup-get-match-forecast": FIXTURE_SELECTOR_FIELDS + ("include_reasoning", "min_gap_bps"),
    "worldcup-backtest-forecasts": ("competition", "league", "season", "calibration_window_days"),
    "worldcup-match-recap": FIXTURE_SELECTOR_FIELDS + ("force_regen",),
    "worldcup-player-spotlight": PLAYER_SELECTOR_FIELDS + ("force_regen",),
}
FIXTURE_SELECTOR_REQUIRED_MESSAGE = (
    "A fixture selector is required: pass event_urn, provider_event_id, event "
    "(e.g. \"Brazil vs Morocco\"), or team with opponent/date."
)
PLAYER_SELECTOR_REQUIRED_MESSAGE = "A player selector is required: pass player_urn, player_id, or player (optionally with team)."
ENTITY_SELECTOR_REQUIRED_MESSAGE = "An entity selector is required: pass `id` (a provider id or a canonical Machina URN)."
FIXTURE_NOT_FOUND_MESSAGE = "No archived FIFA World Cup 2026 fixture matched the supplied selector."
# What `forecast.data_source` means on an archived (pre-kickoff) model forecast.
# Attached to `archive.notes` on every forecast hit so a buyer never has to guess
# whether a `seed` forecast is a placeholder (it is not: it is the original output).
FORECAST_DATA_SOURCE_NOTES = {
    "seed": (
        "data_source=seed: the model's original pre-kickoff forecast, preserved as computed. "
        "No FIFA World Cup 2026 result existed yet for at least one side, so the Dixon-Coles "
        "model used the FIFA-ranking seed prior and `confidence` (0.15) reflects that. It is "
        "not a placeholder and nothing is recomputed at request time."
    ),
    "blend": (
        "data_source=blend: the model's original pre-kickoff forecast, blending FIFA World Cup "
        "2026 results with the FIFA-ranking seed prior; `confidence` rises with games played."
    ),
    "results": "data_source=results: the model's original pre-kickoff forecast, fitted on FIFA World Cup 2026 results only.",
}


def _closure_manifest_payload(value: dict[str, Any]) -> dict[str, Any]:
    return {key: item for key, item in value.items() if key != "manifest_sha256"}


def _archive_document_commitments(documents: Any) -> dict[str, str]:
    commitments = {}
    for document in _as_list(documents):
        value, _ = _document_value(document)
        document_id = _text(value.get("_id"))
        if not document_id:
            raise ValueError("archive commitment row is missing _id")
        key = _archive_sha256(document_id)
        if key in commitments:
            raise ValueError("archive commitment row id is duplicated")
        commitments[key] = _archive_sha256(value)
    return dict(sorted(commitments.items()))


def validate_final_archive_manifest(
    manifest: Any,
    *,
    archive_version: str = FINAL_ARCHIVE_VERSION,
) -> tuple[str, dict[str, Any], list[str]]:
    """Return migration/closed/error for the single active final-archive manifest."""
    values = []
    for document in _as_list(manifest):
        value, _ = _document_value(document)
        if value.get("archive_version") == archive_version:
            values.append(value)
    if not values:
        return "migration", {}, []
    if len(values) != 1:
        return "error", {}, ["Final archive closure manifest is duplicated."]
    value = values[0]
    failures = []
    if value.get("_id") != archive_version:
        failures.append("_id")
    if value.get("active") is not True or value.get("publication_ready") is not True:
        failures.append("publication state")
    if value.get("canonical_event_count") != 104 or len(_as_list(value.get("fixture_urns"))) != 104:
        failures.append("104-fixture enumeration")
    if value.get("manifest_sha256") != _archive_sha256(_closure_manifest_payload(value)):
        failures.append("manifest_sha256")
    if archive_version == NEXT_FINAL_ARCHIVE_VERSION:
        commitments = value.get("archive_document_commitments")
        commitment_count = value.get("archive_document_commitment_count")
        if (
            not isinstance(commitments, dict)
            or len(commitments) != value.get("expected_archive_count")
            or commitment_count != len(commitments)
            or any(
                re.fullmatch(r"[0-9a-f]{64}", key) is None
                or re.fullmatch(r"[0-9a-f]{64}", item) is None
                for key, item in commitments.items()
            )
        ):
            failures.append("archive document commitments")
        elif value.get("archive_document_commitments_sha256") != _archive_sha256(commitments):
            failures.append("archive_document_commitments_sha256")
    if failures:
        return "error", value, ["Final archive closure manifest is invalid: " + ", ".join(failures) + "."]
    return "closed", value, []


def build_final_archive_manifest(
    request_data: dict[str, Any],
    *,
    archive_version: str = FINAL_ARCHIVE_VERSION,
) -> dict[str, Any]:
    """Build the activation row only after exact 104-fixture coverage checks pass."""
    params = _params(request_data)
    raw_fixture_urns = [_text(item) for item in _as_list(params.get("fixture_urns")) if _text(item)]
    fixture_urns = sorted(set(raw_fixture_urns))
    coverage = params.get("fixture_coverage") if isinstance(params.get("fixture_coverage"), dict) else {}
    raw_recap_urns = [_text(item) for item in _as_list(params.get("grounded_recap_fixture_urns")) if _text(item)]
    recap_urns = sorted(set(raw_recap_urns))
    required = sorted(FINAL_ARCHIVE_FIXTURE_ENDPOINTS)
    if len(raw_fixture_urns) != 104 or len(fixture_urns) != 104:
        raise ValueError("closure requires exactly 104 unique fixture URNs")
    if set(coverage) != set(fixture_urns):
        raise ValueError("closure fixture coverage must exactly match the 104-fixture enumeration")
    allowed_states = {"complete", "partial", "unavailable", "historical_model", "evergreen_editorial"}
    for fixture_urn in fixture_urns:
        states = coverage.get(fixture_urn)
        if not isinstance(states, dict) or set(states) != set(required):
            raise ValueError(f"closure fixture capabilities are incomplete for {fixture_urn}")
        invalid = {name: state for name, state in states.items() if state not in allowed_states}
        if invalid:
            raise ValueError(f"closure fixture capability has an error state for {fixture_urn}: {invalid}")
        if states["worldcup-match-recap"] != "evergreen_editorial":
            raise ValueError(f"closure requires a valid grounded recap for {fixture_urn}")
    if len(raw_recap_urns) != 104 or recap_urns != fixture_urns:
        raise ValueError("closure requires grounded recap coverage for all 104 fixtures")
    baseline_forecast_hash = _text(params.get("forecast_baseline_sha256"))
    readback_forecast_hash = _text(params.get("forecast_readback_sha256"))
    if not baseline_forecast_hash or baseline_forecast_hash != readback_forecast_hash:
        raise ValueError("closure forecast baseline changed")
    raw_document_ids = [_text(item) for item in _as_list(params.get("archive_document_ids")) if _text(item)]
    document_ids = sorted(set(raw_document_ids))
    expected_count = params.get("expected_archive_count")
    if not isinstance(expected_count, int) or expected_count <= 0 or len(raw_document_ids) != expected_count or len(document_ids) != expected_count:
        raise ValueError("closure archive document enumeration/count mismatch")
    fixture_player_urns = params.get("fixture_player_urns") if isinstance(params.get("fixture_player_urns"), dict) else {}
    if set(fixture_player_urns) != set(fixture_urns):
        raise ValueError("closure fixture/player coverage must enumerate every fixture")
    if any(
        len(_as_list(fixture_player_urns[fixture_urn])) != len(set(_as_list(fixture_player_urns[fixture_urn])))
        for fixture_urn in fixture_urns
    ):
        raise ValueError("closure fixture/player coverage contains duplicate player URNs")
    if archive_version not in SUPPORTED_FINAL_ARCHIVE_VERSIONS:
        raise ValueError("unsupported final archive manifest version")
    commitments = params.get("archive_document_commitments")
    if archive_version == NEXT_FINAL_ARCHIVE_VERSION:
        expected_commitment_keys = {_archive_sha256(document_id) for document_id in document_ids}
        if (
            not isinstance(commitments, dict)
            or set(commitments) != expected_commitment_keys
            or any(re.fullmatch(r"[0-9a-f]{64}", _text(item)) is None for item in commitments.values())
        ):
            raise ValueError("v3 closure archive document commitments do not match the archive ids")
        commitments = dict(sorted(commitments.items()))
    value = {
        "_id": archive_version,
        "archive_version": archive_version,
        "active": True,
        "publication_ready": True,
        "canonical_event_count": 104,
        "fixture_urns": fixture_urns,
        "fixture_coverage": {key: coverage[key] for key in fixture_urns},
        "grounded_recap_fixture_urns": recap_urns,
        "fixture_player_urns": {key: sorted(set(_as_list(fixture_player_urns[key]))) for key in fixture_urns},
        "spotlight_targets": sorted({_text(item) for item in _as_list(params.get("spotlight_targets")) if _text(item)}),
        "spotlight_generation_enabled": False,
        "expected_archive_count": expected_count,
        "archive_document_ids_sha256": _archive_sha256(document_ids),
        "forecast_baseline_sha256": baseline_forecast_hash,
        "forecast_readback_sha256": readback_forecast_hash,
        "closed_at": _text(params.get("closed_at")),
    }
    if archive_version == NEXT_FINAL_ARCHIVE_VERSION:
        value.update({
            "archive_document_commitments": commitments,
            "archive_document_commitment_count": len(commitments),
            "archive_document_commitments_sha256": _archive_sha256(commitments),
        })
    if not value["closed_at"]:
        raise ValueError("closure requires an explicit closed_at timestamp")
    value["manifest_sha256"] = _archive_sha256(_closure_manifest_payload(value))
    return {"name": FINAL_ARCHIVE_MANIFEST_DOCUMENT, "value": value}


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _archive_sha256(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _archive_event_teams(event: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    competitors = [item for item in _as_list(event.get("sport:competitors") or event.get("teams")) if isinstance(item, dict)]
    home = next((item for item in competitors if _lower(item.get("sport:qualifier") or item.get("qualifier")) == "home"), {})
    away = next((item for item in competitors if _lower(item.get("sport:qualifier") or item.get("qualifier")) == "away"), {})
    if not home and competitors:
        home = competitors[0]
    if not away and len(competitors) > 1:
        away = competitors[1]
    return home, away


def validate_grounded_match_recap(request_data: dict[str, Any]) -> dict[str, Any]:
    """Validate final-result facts separately from the recap's storage format."""
    params = _params(request_data)
    event = params.get("event") if isinstance(params.get("event"), dict) else {}
    recap = params.get("recap") if isinstance(params.get("recap"), dict) else {}
    body = recap.get("body") if isinstance(recap.get("body"), dict) else recap
    event_urn = _text(_first(event, "_id", "@id", "id", "event_urn"))
    status = _text(_first(event, "sport:status", "status")).upper()
    score = event.get("live_score") if isinstance(event.get("live_score"), dict) else event.get("score")
    score = score if isinstance(score, dict) else {}
    home, away = _archive_event_teams(event)
    factual_failures = []
    if status not in {"FT", "AET", "PEN"}:
        factual_failures.append("fixture_status")
    if not event_urn or not _text(home.get("name")) or not _text(away.get("name")):
        factual_failures.append("fixture_identity")
    if score.get("home") is None or score.get("away") is None:
        factual_failures.append("final_score_source")
    score_text = _text(body.get("final_score"))
    score_match = re.search(r"(?<!\d)(\d+)\s*[-–—]\s*(\d+)(?!\d)", score_text)
    expected_score = [int(_to_float(score.get("home"))), int(_to_float(score.get("away")))] if score.get("home") is not None and score.get("away") is not None else []
    if not score_match or [int(score_match.group(1)), int(score_match.group(2))] != expected_score:
        factual_failures.append("final_score")
    elif score_match:
        prefix_text = score_text[:score_match.start()].strip()
        suffix_text = score_text[score_match.end():].strip()
        prefix = _canonical_team_slug(prefix_text) if prefix_text else ""
        suffix = _canonical_team_slug(suffix_text) if suffix_text else ""
        home_slug = _canonical_team_slug(home.get("name"))
        away_slug = _canonical_team_slug(away.get("name"))
        if prefix and home_slug and prefix != home_slug:
            factual_failures.append("home_team")
        result_only_suffixes = {"aet", "pen", "pens", "penalties", "after-extra-time", "after-penalties"}
        if suffix and suffix not in result_only_suffixes and away_slug and not (suffix == away_slug or suffix.startswith(away_slug + "-")):
            factual_failures.append("away_team")
    recap_event_urn = _text(body.get("event_urn") or recap.get("event_urn") or recap.get("subject_urn"))
    if recap_event_urn and recap_event_urn != event_urn:
        factual_failures.append("event_urn")
    grounding = body.get("grounding") if isinstance(body.get("grounding"), dict) else {}
    required = {"headline", "summary", "final_score", "forecast_scorecard", "standout_players", "turning_points", "what_it_means", "historical_perspective", "sources", "grounding"}
    archive_format = "grounded_v2" if required <= set(body) else "legacy_original_copy"
    format_failures = []
    if archive_format == "grounded_v2":
        if grounding.get("event_sha256") != _archive_sha256(event):
            format_failures.append("event_grounding")
        if grounding.get("claims_scope") != "final_result_only":
            format_failures.append("claims_scope")
    return {"status": True, "data": {
        "valid": not factual_failures and not format_failures,
        "factually_valid": not factual_failures,
        "format_valid": not format_failures,
        "format": archive_format,
        "failures": sorted(set(factual_failures + format_failures)),
        "factual_failures": sorted(set(factual_failures)),
        "format_failures": sorted(set(format_failures)),
        "event_urn": event_urn,
    }}


def build_grounded_match_recap(request_data: dict[str, Any]) -> dict[str, Any]:
    """Build conservative retrospective copy from event truth and the original forecast."""
    params = _params(request_data)
    event = params.get("event") if isinstance(params.get("event"), dict) else {}
    forecast = params.get("forecast") if isinstance(params.get("forecast"), dict) else {}
    result_details = params.get("result_details") if isinstance(params.get("result_details"), dict) else {}
    generated_at = _text(params.get("generated_at"))
    event_urn = _text(_first(event, "_id", "@id", "id", "event_urn"))
    status = _text(_first(event, "sport:status", "status")).upper()
    score = event.get("live_score") if isinstance(event.get("live_score"), dict) else event.get("score")
    score = score if isinstance(score, dict) else {}
    home, away = _archive_event_teams(event)
    home_name, away_name = _text(home.get("name")), _text(away.get("name"))
    if status not in {"FT", "AET", "PEN"} or not event_urn or not home_name or not away_name:
        raise ValueError("grounded recap requires one terminal fixture with two identified opponents")
    if score.get("home") is None or score.get("away") is None or not generated_at:
        raise ValueError("grounded recap requires a final score and explicit generated_at")
    home_score, away_score = int(score["home"]), int(score["away"])
    result_label = "draw" if home_score == away_score else (f"{home_name} win" if home_score > away_score else f"{away_name} win")
    status_note = {"FT": "full time", "AET": "after extra time", "PEN": "after penalties"}[status]
    probabilities = forecast.get("probabilities") if isinstance(forecast.get("probabilities"), dict) else {}
    outcomes = [("home_win", home_name + " Win"), ("draw", "Draw"), ("away_win", away_name + " Win")]
    available = [(key, label, probabilities.get(key)) for key, label in outcomes if isinstance(probabilities.get(key), (int, float))]
    predicted = max(available, key=lambda item: item[2])[1] if available else "Unavailable"
    actual = "Draw" if home_score == away_score else (home_name + " Win" if home_score > away_score else away_name + " Win")
    provider_fixture_id = _text((event.get("provider_ids") or {}).get("api_football"))
    verified_details = (
        result_details
        if result_details.get("schema_version") == FINAL_RESULT_DETAILS_VERSION
        and _text(result_details.get("fixture_id")) == provider_fixture_id
        and _text(result_details.get("status")).upper() == status
        else {}
    )
    regulation_score = None
    try:
        if verified_details:
            regulation_score = _normalize_score_pair(
                verified_details.get("regulation_time_score")
                if isinstance(verified_details.get("regulation_time_score"), dict)
                else {}
            )
    except ValueError:
        regulation_score = None
    if status in {"AET", "PEN"} and regulation_score is None:
        forecast_scorecard = {
            "actual_outcome": None,
            "predicted_outcome": predicted,
            "predicted_score": forecast.get("most_likely_score"),
            "hit": None,
            "regulation_outcome_status": "unavailable",
            "note": "The archived final score includes extra time or penalties, but no source-backed regulation-time result is stored; the regulation 1X2 forecast is not scored.",
        }
    else:
        evaluated_score = regulation_score or {"home": home_score, "away": away_score}
        actual = "Draw" if evaluated_score["home"] == evaluated_score["away"] else (home_name + " Win" if evaluated_score["home"] > evaluated_score["away"] else away_name + " Win")
        forecast_scorecard = {
            "actual_outcome": actual,
            "predicted_outcome": predicted,
            "predicted_score": forecast.get("most_likely_score"),
            "hit": predicted == actual if available else None,
            "regulation_outcome_status": "available",
            "note": "Compared with the preserved pre-kickoff regulation-time forecast using verified score.fulltime evidence; no post-match model generation was performed." if regulation_score is not None else ("Compared with the preserved pre-kickoff regulation-time forecast; no post-match model generation was performed." if forecast else "No verified original forecast was available."),
        }
    final_score = f"{home_name} {home_score}-{away_score} {away_name}"
    body = {
        "event_urn": event_urn,
        "headline": f"{home_name} {home_score}-{away_score} {away_name}",
        "summary": f"The archived final result records {home_name} {home_score}-{away_score} {away_name} ({status_note}).",
        "final_score": final_score,
        "forecast_scorecard": forecast_scorecard,
        "standout_players": [],
        "turning_points": [],
        "what_it_means": f"The tournament archive records this fixture as final with status {status}.",
        "historical_perspective": "retrospective_completed_tournament",
        "generation_method": "deterministic_source_only",
        "sources": [{"source": "worldcup:event", "event_urn": event_urn, "provider_ids": dict(event.get("provider_ids") or {})}],
        "grounding": {
            "claims_scope": "final_result_only",
            "event_sha256": _archive_sha256(event),
            "forecast_sha256": _archive_sha256(forecast) if forecast else None,
            "unsupported_claims_included": False,
        },
        "disclaimer": "Informational sports market intelligence only. Not betting, trading, financial, or investment advice.",
    }
    if verified_details:
        body["result_details"] = result_details
        body["sources"].append({
            "source": "api-football",
            "fixture_id": provider_fixture_id,
            **dict(result_details.get("provenance") or {}),
        })
    if status == "PEN" and verified_details:
        shootout = verified_details.get("shootout_score") if isinstance(verified_details.get("shootout_score"), dict) else {}
        winner = verified_details.get("winner") if isinstance(verified_details.get("winner"), dict) else {}
        if shootout.get("home") is not None and shootout.get("away") is not None and _text(winner.get("name")):
            winner_name = _text(winner["name"])
            winner_score = shootout["home"] if winner.get("qualifier") == "home" else shootout["away"]
            loser_score = shootout["away"] if winner.get("qualifier") == "home" else shootout["home"]
            body.update({
                "headline": f"{winner_name} wins {winner_score}-{loser_score} on penalties after {home_name} {home_score}-{away_score} {away_name}",
                "summary": f"The match was tied {home_name} {home_score}-{away_score} {away_name} after extra time before {winner_name} won the shootout {winner_score}-{loser_score}.",
                "shootout_score": f"{home_name} {shootout['home']}-{shootout['away']} {away_name}",
                "winner": winner,
                "what_it_means": f"{winner_name} advanced after winning the penalty shootout; the match score remained {home_score}-{away_score} after extra time.",
            })
            result_label = f"{winner_name} win on penalties"
    validation = validate_grounded_match_recap({"params": {"event": event, "recap": body}})["data"]
    if not validation["valid"]:
        raise ValueError("assembled recap failed grounding validation: " + ", ".join(validation["failures"]))
    return {"status": True, "data": {"body": body, "generated_at": generated_at, "validation": validation, "result_label": result_label}}


def build_fixture_player_pack(request_data: dict[str, Any]) -> dict[str, Any]:
    """Normalize one raw fixture payload and retain all participants in one scoped pack."""
    params = _params(request_data)
    event = params.get("event") if isinstance(params.get("event"), dict) else {}
    event_urn = _text(_first(event, "_id", "@id", "id", "event_urn"))
    identities = []
    for document in _as_list(params.get("identities")):
        value, _ = _document_value(document)
        if "sport:Player" in _as_list(value.get("@type")):
            identities.append(value)
    rankings = [_document_value(row)[0] for row in _as_list(params.get("rankings"))]
    ranking_manifest = next((row for row in rankings if row.get("record_type") == "snapshot_manifest"), {})
    ranking_records = [row for row in rankings if row.get("record_type") == "player_power_ranking"]
    normalized = normalize_player_match_stats({"params": {
        "event_urn": event_urn,
        "player_stats": params.get("player_stats"),
    }})["data"]
    fixture_candidates = normalize_schedule({"params": {"events": [event], "limit": 1}})["data"].get("events", [])
    packed = []
    warnings = list(normalized.get("warnings") or [])
    for player in normalized.get("players", []):
        player_id = _text(player.get("player_id"))
        team_name = _canonical_team_slug(player.get("team_name"))
        matches = []
        for identity in identities:
            ids = identity.get("provider_ids") if isinstance(identity.get("provider_ids"), dict) else {}
            id_aliases = identity.get("provider_id_aliases") if isinstance(identity.get("provider_id_aliases"), dict) else {}
            identity_team = identity.get("team") if isinstance(identity.get("team"), dict) else {}
            api_football_ids = {_text(ids.get("api_football"))}
            api_football_ids.update(_text(value) for value in _as_list(id_aliases.get("api_football")))
            if player_id not in api_football_ids:
                continue
            if team_name and team_name not in {
                _canonical_team_slug(identity_team.get("name")),
                _canonical_team_slug(identity.get("nationality")),
            }:
                continue
            matches.append(identity)
        if len(matches) > 1:
            warnings.append(f"Ambiguous canonical identity for fixture player {player_id}; participant omitted.")
            continue
        identity = matches[0] if matches else {}
        player_urn = _text(_first(identity, "_id", "@id", "player_urn"))
        official = select_official_player_power_ranking({"params": {
            "records": ranking_records,
            "snapshot_manifest": ranking_manifest,
            "player_urn": player_urn,
            "player_name": identity.get("name") or player.get("name"),
            "identity_resolved": bool(identity),
            "tournament_player": bool(identity),
            "trusted_minutes_evidence": identity.get("tournament_minutes_evidence", {}),
        }})["data"]["official_fifa_power_ranking"]
        provisional = score_provisional_player_performance({"params": {"player": player}})["data"]["machina_provisional_performance_signal"]
        context = merge_official_and_provisional_performance({"params": {
            "event": event,
            "player": player,
            "provisional_signal": provisional,
            "official_fifa_power_ranking": official,
            "fallback_path": ["api-football"],
            "freshness": {"provider_stats_fetched": True, "official_fifa_expected_lag_hours": 4},
        }})["data"]["player_performance_context"]
        canonical = {
            "_id": player_urn or None,
            "name": _text(identity.get("name") or player.get("name")),
            "aliases": list(identity.get("aliases") or []),
            "nationality": identity.get("nationality"),
            "team": dict(identity.get("team") or {}),
            "team_id": player.get("team_id"),
            "team_name": player.get("team_name"),
            "provider_ids": dict(identity.get("provider_ids") or {"api_football": player_id}),
            "provider_id_aliases": dict(identity.get("provider_id_aliases") or {}),
            "official_registration": copy.deepcopy(identity.get("official_registration")),
            "identity_mapping_status": "official_reconciled" if identity.get("official_registration") else ("canonical" if player_urn else "provider_only"),
        }
        packed.append({
            "player": canonical,
            "provider_observation": {"provider": "api-football", "player_id": player_id},
            "response": {
                "player_performance_context": context,
                "status": "available" if player else "unavailable",
                "candidates": fixture_candidates,
                "player_candidates": [{"player_urn": player_urn or None, "name": canonical["name"], "provider_ids": canonical["provider_ids"], "team": canonical["team_name"]}],
                "warnings": [],
            },
        })
    packed.sort(key=lambda item: (_text(item["player"].get("_id")), _text((item["player"].get("provider_ids") or {}).get("api_football"))))
    return {"status": True, "data": {
        "fixture_player_pack": {
            "event_urn": event_urn,
            "fixture_id": _text((event.get("provider_ids") or {}).get("api_football")),
            "players": packed,
            "player_count": len(packed),
            "raw_player_count": normalized.get("count", 0),
            "warnings": warnings,
        }
    }}


def _archive_parameter_identity(
    endpoint: str,
    subject: dict[str, Any],
    parameters: dict[str, Any],
    *,
    archive_version: str = FINAL_ARCHIVE_VERSION,
) -> dict[str, Any]:
    return {
        "archive_version": archive_version,
        "endpoint": endpoint,
        "subject": subject,
        "parameters": parameters,
    }


def _archive_name_lookup_keys(value: Any) -> set[str]:
    tokens = sorted(set(token for token in _slugify(value).split("-") if token))
    if len(tokens) > 16:
        raise ValueError("stored archive player name exceeds the 16-token lookup bound")
    return {
        "player-name:" + "-".join(parts)
        for size in range(1, len(tokens) + 1)
        for parts in itertools.combinations(tokens, size)
    }


def _archive_request_name_lookup_key(value: Any) -> tuple[str, str]:
    normalized = _slugify(value)
    tokens = sorted(set(token for token in normalized.split("-") if token))
    if len(normalized) > 256 or len(tokens) > 16:
        return "", "Player name selector exceeds the 256-character or 16-token lookup bound."
    return ("player-name:" + "-".join(tokens), "") if tokens else ("", "")


def _archive_subject_lookup_keys(endpoint: str, subject: dict[str, Any]) -> list[str]:
    entity = next(
        (
            subject.get(key)
            for key in ("player", "entity", "event")
            if isinstance(subject.get(key), dict)
        ),
        {},
    )
    keys = {
        "id:" + value
        for value in [_text(subject.get("key")), *[_text(item) for item in _as_list(subject.get("aliases"))]]
        if value
    }
    ids = entity.get("provider_ids") if isinstance(entity.get("provider_ids"), dict) else {}
    id_aliases = entity.get("provider_id_aliases") if isinstance(entity.get("provider_id_aliases"), dict) else {}
    keys.update("id:" + value for value in [_text(_first(entity, "_id", "@id", "player_urn")), *[_text(item) for item in ids.values()]] if value)
    keys.update("id:" + _text(item) for values in id_aliases.values() for item in _as_list(values) if _text(item))
    if endpoint == "worldcup-player-spotlight":
        for name in [entity.get("name"), *_as_list(entity.get("aliases"))]:
            keys.update(_archive_name_lookup_keys(name))
        team = entity.get("team") if isinstance(entity.get("team"), dict) else {}
        for value in (team.get("name"), team.get("@id"), entity.get("team_urn"), entity.get("nationality")):
            normalized = _canonical_team_slug(value)
            if normalized:
                keys.add("team:" + normalized)
        team_id = _text(entity.get("team_id") or (team.get("provider_ids") or {}).get("api_football"))
        if team_id:
            keys.add("team-id:" + team_id)
    return sorted(keys)


def build_final_archive_lookup(request_data: dict[str, Any]) -> dict[str, Any]:
    """Build bounded document-query keys from public singular selectors."""
    params = _params(request_data)
    endpoint = _text(params.get("endpoint"))
    request_params = params.get("request") if isinstance(params.get("request"), dict) else {}
    keys = set()
    if endpoint == "worldcup-resolve":
        value = _text(request_params.get("id"))
        if value:
            keys.add("id:" + value)
    elif endpoint == "worldcup-player-spotlight":
        for field in ("player_urn", "player_id"):
            value = _text(request_params.get(field))
            if value:
                keys.add("id:" + value)
        if _text(request_params.get("player")):
            name_key, lookup_error = _archive_request_name_lookup_key(request_params["player"])
            if lookup_error:
                return {"status": True, "data": {"lookup_keys": [], "lookup_error": lookup_error}}
            if name_key:
                keys.add(name_key)
        if _text(request_params.get("team")):
            keys.add("team:" + _canonical_team_slug(request_params["team"]))
        if _text(request_params.get("team_id")):
            keys.add("team-id:" + _text(request_params["team_id"]))
    return {"status": True, "data": {"lookup_keys": sorted(keys), "lookup_error": ""}}


def build_final_archive_document(
    endpoint: str,
    subject: dict[str, Any],
    parameters: dict[str, Any],
    response: dict[str, Any],
    source_manifest: list[dict[str, Any]],
    *,
    invalidated: bool = False,
    archive_version: str = FINAL_ARCHIVE_VERSION,
) -> dict[str, Any]:
    """Build one deterministic document-store import value for the final archive."""
    if endpoint not in FINAL_ARCHIVE_ENDPOINTS:
        raise ValueError(f"unsupported final archive endpoint: {endpoint}")
    if archive_version not in SUPPORTED_FINAL_ARCHIVE_VERSIONS:
        raise ValueError(f"unsupported final archive version: {archive_version}")
    subject = copy.deepcopy(subject)
    if archive_version == NEXT_FINAL_ARCHIVE_VERSION and endpoint in {"worldcup-resolve", "worldcup-player-spotlight"}:
        subject["lookup_keys"] = _archive_subject_lookup_keys(endpoint, subject)
    subject_key = _text(subject.get("key"))
    if not subject_key:
        raise ValueError("final archive subject.key is required")
    if not isinstance(response, dict):
        raise ValueError("final archive response must be an object")
    if not isinstance(source_manifest, list) or not source_manifest:
        raise ValueError("final archive source_manifest must be a non-empty list")
    archive = response.get("archive") if isinstance(response.get("archive"), dict) else {}
    required_archive_fields = {
        "mode", "competition", "competition_status", "live", "snapshot_as_of",
        "capability_status", "provenance", "missing_capabilities", "notes",
    }
    missing_archive_fields = sorted(required_archive_fields - set(archive))
    if missing_archive_fields:
        raise ValueError(f"final archive response metadata is missing: {missing_archive_fields}")
    if (
        archive.get("mode") != "final_archive"
        or archive.get("competition") != "FIFA World Cup 2026"
        or archive.get("competition_status") != "completed"
        or archive.get("live") is not False
    ):
        raise ValueError("final archive response metadata has invalid tournament constants")
    for field in ("provenance", "missing_capabilities", "notes"):
        if not isinstance(archive.get(field), list):
            raise ValueError(f"final archive response metadata {field} must be a list")
    skill_card = response.get("skill_card") if isinstance(response.get("skill_card"), dict) else {}
    editorial_status = (
        endpoint == "worldcup-player-spotlight" and archive.get("capability_status") == "archived_editorial"
    ) or (
        endpoint == "worldcup-match-recap" and skill_card.get("generation_method") != "deterministic_source_only"
    )
    if endpoint in {"worldcup-match-recap", "worldcup-player-spotlight"} and response.get("skill_card") and editorial_status:
        if not archive.get("snapshot_as_of"):
            raise ValueError(f"{endpoint} must preserve its original generation timestamp")
        source_times = {_text(source.get("generated_at")) for source in source_manifest if isinstance(source, dict)}
        if archive.get("snapshot_as_of") not in source_times:
            raise ValueError(f"{endpoint} snapshot_as_of must match source_manifest generated_at")
    if endpoint == "worldcup-match-recap" and response.get("skill_card"):
        perspective = response["skill_card"].get("historical_perspective")
        if perspective not in {"original_cached_matchday_copy", "retrospective_completed_tournament"}:
            raise ValueError("match recap must preserve its original historical perspective")
    if endpoint == "worldcup-get-match-forecast" and response.get("forecast"):
        forecast_time = ((response.get("forecast", {}).get("model") or {}).get("computed_at"))
        if not forecast_time or archive.get("snapshot_as_of") != forecast_time:
            raise ValueError("forecast archive must preserve model.computed_at as snapshot_as_of")
        kickoff = _text((subject.get("event") or {}).get("schema:startDate"))
        computed_at = _parse_iso(forecast_time)
        kickoff_at = _parse_iso(kickoff)
        verified = computed_at is not None and kickoff_at is not None and computed_at < kickoff_at
        integrity = response.get("forecast_integrity") if isinstance(response.get("forecast_integrity"), dict) else {}
        if integrity.get("verified_pre_kickoff") is not verified:
            raise ValueError("forecast archive integrity classification contradicts its stored timestamp")
    identity = _archive_parameter_identity(endpoint, subject, parameters, archive_version=archive_version)
    identity_hash = _archive_sha256(identity)
    return {
        "_id": f"{archive_version}:{endpoint}:{subject_key}:{identity_hash}",
        "archive_version": archive_version,
        "endpoint": endpoint,
        "subject": subject,
        "subject_sha256": _archive_sha256(subject),
        "parameter_identity": parameters,
        "parameter_identity_sha256": identity_hash,
        "response": response,
        "response_sha256": _archive_sha256(response),
        "source_manifest": source_manifest,
        "source_manifest_sha256": _archive_sha256(source_manifest),
        "invalidated": bool(invalidated),
    }


def _archive_bool(value: Any, default: bool) -> bool:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    normalized = _lower(value)
    if normalized in {"true", "1", "yes", "on"}:
        return True
    if normalized in {"false", "0", "no", "off"}:
        return False
    return default


def _archive_parameters(endpoint: str, request_params: dict[str, Any]) -> dict[str, Any]:
    """Normalize every non-selector input that can change an endpoint result."""
    if endpoint == "worldcup-get-event-context":
        return {
            "include_prematch_research": _archive_bool(request_params.get("include_prematch_research"), True),
            "include_social_pulse": _archive_bool(request_params.get("include_social_pulse"), False),
        }
    if endpoint in {"worldcup-get-standings", "worldcup-get-injuries"}:
        return {
            "league": _text(request_params.get("league")) or "1",
            "season": _text(request_params.get("season")) or "2026",
        }
    if endpoint == "worldcup-get-player-performance-context":
        return {"team_id": _text(request_params.get("team_id"))}
    if endpoint == "worldcup-get-match-forecast":
        try:
            min_gap_bps = max(0, int(request_params.get("min_gap_bps", 100)))
        except (TypeError, ValueError):
            min_gap_bps = -1
        return {
            "include_reasoning": _archive_bool(request_params.get("include_reasoning"), False),
            "min_gap_bps": min_gap_bps,
        }
    if endpoint == "worldcup-backtest-forecasts":
        try:
            window = int(request_params.get("calibration_window_days", 90))
        except (TypeError, ValueError):
            window = -1
        return {
            "competition": _text(request_params.get("competition")) or "world-cup-2026",
            "league": _text(request_params.get("league")),
            "season": _text(request_params.get("season")),
            "calibration_window_days": window,
        }
    return {}


def _archive_request_fields(endpoint: str, request_params: dict[str, Any]) -> dict[str, Any]:
    """Identity fields exposed for observability, including local schedule filters."""
    if endpoint == "worldcup-get-schedule":
        try:
            limit = max(1, min(int(request_params.get("limit") or 104), 500))
        except (TypeError, ValueError):
            limit = -1
        try:
            offset = max(0, int(request_params.get("offset") or 0))
        except (TypeError, ValueError):
            offset = -1
        return {
            "date_from": _text(request_params.get("date_from"))[:10],
            "date_to": _text(request_params.get("date_to"))[:10],
            "team": _slugify(request_params.get("team")) if _text(request_params.get("team")) else "",
            "opponent": _slugify(request_params.get("opponent")) if _text(request_params.get("opponent")) else "",
            "status": _lower(request_params.get("status")),
            "limit": limit,
            "offset": offset,
        }
    return _archive_parameters(endpoint, request_params)


def _archive_player_matches(player: dict[str, Any], request_params: dict[str, Any]) -> bool:
    player_urn = _text(request_params.get("player_urn"))
    player_id = _text(request_params.get("player_id"))
    player_name = _slugify(request_params.get("player")) if _text(request_params.get("player")) else ""
    team = _canonical_team_slug(request_params.get("team")) if _text(request_params.get("team")) else ""
    team_id = _text(request_params.get("team_id"))
    ids = player.get("provider_ids") if isinstance(player.get("provider_ids"), dict) else {}
    id_aliases = player.get("provider_id_aliases") if isinstance(player.get("provider_id_aliases"), dict) else {}
    player_team = player.get("team") if isinstance(player.get("team"), dict) else {}
    aliases = {_slugify(player.get("name"))}
    aliases.update(_slugify(alias) for alias in _as_list(player.get("aliases")) if _text(alias))
    team_aliases = {
        _canonical_team_slug(player_team.get("name")),
        _canonical_team_slug(player_team.get("@id")),
        _canonical_team_slug(player.get("team_urn")),
        _canonical_team_slug(player.get("nationality")),
    }
    checks = []
    if player_urn:
        checks.append(_text(_first(player, "_id", "@id", "player_urn")) == player_urn)
    if player_id:
        api_football_ids = {_text(ids.get("api_football"))}
        api_football_ids.update(_text(value) for value in _as_list(id_aliases.get("api_football")))
        checks.append(player_id in api_football_ids)
    if player_name:
        tokens = [token for token in player_name.split("-") if token]
        checks.append(any(all(token in alias for token in tokens) for alias in aliases))
    if team:
        checks.append(team in team_aliases)
    if team_id:
        checks.append(_text(player.get("team_id")) == team_id or _text((player_team.get("provider_ids") or {}).get("api_football")) == team_id)
    return bool(checks) and all(checks)


def _archive_exact_player_name(player: dict[str, Any], requested_name: Any) -> bool:
    requested = _slugify(requested_name)
    if not requested:
        return False
    aliases = {_slugify(player.get("name"))}
    aliases.update(_slugify(alias) for alias in _as_list(player.get("aliases")) if _text(alias))
    return requested in aliases


def _archive_subject_event(value: dict[str, Any]) -> dict[str, Any]:
    subject = value.get("subject") if isinstance(value.get("subject"), dict) else {}
    event = subject.get("event") if isinstance(subject.get("event"), dict) else {}
    if event:
        return event
    response = value.get("response") if isinstance(value.get("response"), dict) else {}
    context = response.get("event_context") if isinstance(response.get("event_context"), dict) else {}
    candidate = context.get("event") if isinstance(context.get("event"), dict) else {}
    return candidate


def _archive_subject_player(value: dict[str, Any]) -> dict[str, Any]:
    subject = value.get("subject") if isinstance(value.get("subject"), dict) else {}
    player = subject.get("player") if isinstance(subject.get("player"), dict) else {}
    if player:
        return player
    response = value.get("response") if isinstance(value.get("response"), dict) else {}
    player = response.get("resolved_player") if isinstance(response.get("resolved_player"), dict) else {}
    if player and "_id" not in player and player.get("player_urn"):
        player = dict(player, _id=player.get("player_urn"))
    return player


def _archive_base(
    status: str,
    *,
    warnings: list[str],
    version: str = FINAL_ARCHIVE_VERSION,
    missing: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "mode": "final_archive",
        "version": version,
        "status": status,
        "competition": "FIFA World Cup 2026",
        "competition_status": "completed",
        "live": False,
        "snapshot_as_of": None,
        "capability_status": "unavailable",
        "provenance": [],
        # A request the caller can fix is not a missing capability of the archive.
        "missing_capabilities": ["archived_response"] if missing is None else list(missing),
        "notes": warnings,
    }


def _final_archive_result(
    status: str,
    *,
    response: dict[str, Any] | None = None,
    row: dict[str, Any] | None = None,
    request_identity: dict[str, Any] | None = None,
    warnings: list[str] | None = None,
    version: str = FINAL_ARCHIVE_VERSION,
    reason_code: str | None = None,
    accepted_fields: tuple[str, ...] | list[str] | None = None,
    candidates: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    response = dict(response or {})
    row = row or {}
    warnings = list(warnings or [])
    archive = dict(response.get("archive") or {})
    if status != "hit":
        if reason_code is None:
            reason_code = "archive_error" if status == "error" else "archive_row_missing"
        request_side = reason_code in UNSERVED_REQUEST_REASONS
        archive = _archive_base(status, warnings=warnings, version=version, missing=[] if request_side else None)
        archive["reason_code"] = reason_code
        if candidates is not None:
            response["candidates"] = list(candidates)
    else:
        archive.update({
            "mode": "final_archive",
            "version": version,
            "status": "hit",
            "competition": "FIFA World Cup 2026",
            "competition_status": "completed",
            "live": False,
            "response_sha256": row.get("response_sha256"),
            "source_manifest_sha256": row.get("source_manifest_sha256"),
            "request_identity_sha256": _archive_sha256(request_identity or {}),
        })
        archive.setdefault("snapshot_as_of", None)
        archive.setdefault("capability_status", "unavailable")
        archive.setdefault("provenance", [])
        archive.setdefault("missing_capabilities", [])
        archive.setdefault("notes", [])
        forecast = response.get("forecast") if isinstance(response.get("forecast"), dict) else {}
        note = FORECAST_DATA_SOURCE_NOTES.get(_text(forecast.get("data_source")))
        if note and note not in archive["notes"]:
            archive["notes"] = list(archive["notes"]) + [note]
    response["archive"] = archive
    if status != "hit":
        response.setdefault("coverage", {
            "schema_version": "worldcup-storefront-coverage-v1",
            "status": "error" if status == "error" else "unavailable",
            "reason": warnings[0] if warnings else "Archived evidence is unavailable.",
            "scope": "completed_tournament_archive",
            "mode": "historical",
            "source_provenance": [],
            "population_count": None,
            "eligible_count": None,
            "included_count": None,
            "excluded_count": None,
            "exclusion_reasons": {},
            "unsupported_fields": [],
        })
        if isinstance(response.get("coverage"), dict):
            response["coverage"]["reason_code"] = reason_code
            if accepted_fields:
                response["coverage"]["accepted_fields"] = list(accepted_fields)
    response_warnings = response.get("warnings") if isinstance(response.get("warnings"), list) else []
    response["warnings"] = response_warnings + [warning for warning in warnings if warning not in response_warnings]
    return {"status": True, "data": {
        "archive_hit": status == "hit",
        "archive_status": status,
        "reason_code": None if status == "hit" else reason_code,
        "response": response,
        "archive": archive,
        "warnings": response["warnings"],
    }}


def _fixture_selector_supplied(request_params: dict[str, Any]) -> bool:
    return any(
        _text(request_params.get(key))
        for key in FIXTURE_SELECTOR_FIELDS + ("fixture_id", "home_team", "away_team")
    )


def _player_selector_supplied(request_params: dict[str, Any]) -> bool:
    return any(_text(request_params.get(key)) for key in ("player_urn", "player_id", "player"))


def _classify_fixture_request(request_params: dict[str, Any], canonical_events: Any) -> tuple[str, dict[str, Any]]:
    """Explain WHY a fixture request did not resolve: (kind, resolver_result).

    kind is "resolved" (event_urn found), or one of the request-side reason
    codes fixture_selector_required / fixture_ambiguous / fixture_not_found."""
    resolved = resolve_archived_fixture({"params": {
        "events": _as_list(canonical_events),
        "event_urn": request_params.get("event_urn"),
        "provider_event_id": request_params.get("provider_event_id") or request_params.get("fixture_id"),
        "event": request_params.get("event"),
        "team": request_params.get("team") or request_params.get("home_team"),
        "opponent": request_params.get("opponent") or request_params.get("away_team"),
        "date": request_params.get("date"),
    }})["data"]
    if _text(resolved.get("event_urn")):
        return "resolved", resolved
    if not _fixture_selector_supplied(request_params):
        return "fixture_selector_required", resolved
    if len(_as_list(resolved.get("candidates"))) > 1:
        return "fixture_ambiguous", resolved
    return "fixture_not_found", resolved


def _unserved_fixture_request(
    endpoint: str, status: str, version: str, kind: str, resolved: dict[str, Any],
) -> dict[str, Any]:
    if kind == "fixture_selector_required":
        warnings = [FIXTURE_SELECTOR_REQUIRED_MESSAGE]
    elif kind == "fixture_ambiguous":
        warnings = _as_list(resolved.get("warnings")) or ["Fixture input is ambiguous; add opponent/date or use one candidate event_urn."]
    else:
        warnings = [FIXTURE_NOT_FOUND_MESSAGE]
    return _final_archive_result(
        status, version=version, reason_code=kind,
        accepted_fields=ARCHIVE_ACCEPTED_FIELDS.get(endpoint),
        candidates=_as_list(resolved.get("candidates")),
        warnings=warnings,
    )


def _player_pack_reason(status: str, warnings: list[str]) -> str:
    text = " ".join(warnings)
    if status == "error":
        return "archive_error"
    if "player selector is required" in text:
        return "player_selector_required"
    if "ambiguous" in text:
        return "player_ambiguous"
    return "player_not_found"


def _archive_has_warmed_player_selector(rows: list[dict[str, Any]], request: dict[str, Any], identities: Any) -> bool:
    canonical = {}
    for document in _as_list(identities):
        player, _ = _document_value(document)
        canonical[_text(_first(player, "_id", "@id", "player_urn"))] = player
    players = [_archive_subject_player(row) for row in rows]
    players = [canonical.get(_text(_first(player, "_id", "@id", "player_urn")), player) for player in players]
    return any(
        _text(request.get(key)) and _archive_player_matches(player, {key: request[key]})
        for player in players for key in ("player_urn", "player_id", "player", "team_id")
    )


def _select_fixture_player_pack(rows: list[dict[str, Any]], request: dict[str, Any]) -> tuple[str, dict[str, Any], list[str]]:
    packs = []
    for row in rows:
        response = row.get("response") if isinstance(row.get("response"), dict) else {}
        pack = response.get("fixture_player_pack") if isinstance(response.get("fixture_player_pack"), dict) else None
        if pack is not None:
            packs.append((row, pack))
    if not packs:
        return "none", {}, []
    if len(packs) != 1:
        return "error", {}, ["Fixture player pack identity is ambiguous."]
    row, pack = packs[0]
    supplied = [key for key in ("player_urn", "player_id", "player", "team", "team_id") if _text(request.get(key))]
    if not supplied:
        return "miss", {}, ["A player selector is required for the fixture player pack."]
    players = [item for item in _as_list(pack.get("players")) if isinstance(item, dict) and isinstance(item.get("player"), dict)]
    matches = [item for item in players if _archive_player_matches(item["player"], request)]
    if _text(request.get("player")):
        exact = [item for item in matches if _archive_exact_player_name(item["player"], request.get("player"))]
        if exact:
            matches = exact
    if len(matches) > 1:
        return "miss", {}, ["Canonical player selector is ambiguous; add an exact player URN or provider id."]
    if not matches:
        single_selector_hits = {
            key: any(_archive_player_matches(item["player"], {key: request[key]}) for item in players)
            for key in supplied
        }
        status = "error" if len(supplied) > 1 and any(single_selector_hits.values()) else "miss"
        warning = "Conflicting canonical player identifiers; no fallback was allowed." if status == "error" else "Player is unavailable in the archived fixture pack."
        return status, {}, [warning]
    response = dict(matches[0].get("response") or {})
    response["fixture_player_pack"] = {
        "event_urn": pack.get("event_urn"),
        "fixture_id": pack.get("fixture_id"),
        "player_count": pack.get("player_count", len(players)),
    }
    return "hit", {"row": row, "response": response}, []


def serve_final_archive(request_data: dict[str, Any]) -> dict[str, Any]:
    """Validate and serve one immutable completed-tournament archive response."""
    params = _params(request_data)
    endpoint = _text(params.get("endpoint"))
    request_params = params.get("request") if isinstance(params.get("request"), dict) else {}
    version = _text(params.get("archive_version")) or FINAL_ARCHIVE_VERSION
    if endpoint not in FINAL_ARCHIVE_ENDPOINTS:
        return _final_archive_result("error", version=version, warnings=["Unsupported final archive endpoint or version."])
    if version == LEGACY_FINAL_ARCHIVE_VERSION:
        return _final_archive_result(
            "miss",
            version=version,
            warnings=["Legacy v1 workflow request received during the v2 definitions handoff; continuing through the legacy task graph."],
        )
    if version not in SUPPORTED_FINAL_ARCHIVE_VERSIONS:
        return _final_archive_result("error", version=version, warnings=["Unsupported final archive endpoint or version."])
    lookup_error = _text(params.get("lookup_error"))
    if lookup_error:
        return _final_archive_result("error", version=version, warnings=[lookup_error])
    closure_state, closure_manifest, closure_warnings = validate_final_archive_manifest(
        params.get("archive_manifest"), archive_version=version,
    )
    if closure_state == "error":
        return _final_archive_result("error", version=version, warnings=closure_warnings)
    closed = closure_state == "closed"
    if endpoint == "worldcup-backtest-forecasts" and _text(request_params.get("competition")) not in {"", "world-cup-2026"}:
        if version == NEXT_FINAL_ARCHIVE_VERSION:
            return _final_archive_result(
                "unavailable", version=version, reason_code="unsupported_parameter",
                accepted_fields=ARCHIVE_ACCEPTED_FIELDS.get(endpoint),
                warnings=["Competition is outside the World Cup 2026 v3 archive catalog; no fallback execution is allowed."],
            )
        closed = False
    if endpoint == "worldcup-get-standings" and (
        _text(request_params.get("league")) not in {"", "1"}
        or _text(request_params.get("season")) not in {"", "2026"}
    ):
        if version == NEXT_FINAL_ARCHIVE_VERSION:
            return _final_archive_result(
                "unavailable", version=version, reason_code="unsupported_parameter",
                accepted_fields=ARCHIVE_ACCEPTED_FIELDS.get(endpoint),
                warnings=["League or season is outside the World Cup 2026 v3 archive catalog; no fallback execution is allowed."],
            )
        # The active v2 migration keeps generic non-World-Cup compatibility.
        closed = False
    miss_status = "unavailable" if closed else "miss"

    fixture_endpoints = FINAL_ARCHIVE_FIXTURE_ENDPOINTS
    event_index_endpoints = fixture_endpoints | {"worldcup-resolve", "worldcup-get-schedule"}
    identity_index_endpoints = {
        "worldcup-resolve", "worldcup-get-player-performance-context", "worldcup-player-spotlight",
    }
    bound_failures = []
    if params.get("archive_search_limit_reached") is True or len(_as_list(params.get("documents"))) >= 5000:
        bound_failures.append("archive response scan reached its 5000-row safety bound")
    if endpoint in event_index_endpoints and params.get("event_search_limit_reached") is True:
        bound_failures.append("canonical event index reached its safety bound")
    if endpoint in identity_index_endpoints and params.get("identity_search_limit_reached") is True:
        bound_failures.append("canonical identity index reached its 5000-row safety bound")
    if bound_failures:
        return _final_archive_result(
            "error",
            version=version,
            warnings=["Final archive lookup is incomplete; no response or legacy fallback was allowed."] + bound_failures,
        )

    rows: list[dict[str, Any]] = []
    malformed: list[str] = []
    for document in _as_list(params.get("documents")):
        value, _ = _document_value(document)
        if value.get("archive_version") != version or value.get("endpoint") != endpoint:
            continue
        subject = value.get("subject") if isinstance(value.get("subject"), dict) else {}
        parameters = value.get("parameter_identity") if isinstance(value.get("parameter_identity"), dict) else {}
        response = value.get("response") if isinstance(value.get("response"), dict) else None
        sources = value.get("source_manifest") if isinstance(value.get("source_manifest"), list) else None
        subject_key = _text(subject.get("key"))
        expected_identity = _archive_parameter_identity(endpoint, subject, parameters, archive_version=version)
        expected_identity_hash = _archive_sha256(expected_identity)
        failures = []
        if value.get("invalidated") is not False:
            failures.append("invalidated")
        if not subject_key:
            failures.append("subject.key")
        if value.get("subject_sha256") != _archive_sha256(subject):
            failures.append("subject_sha256")
        if response is None:
            failures.append("response")
        if not sources:
            failures.append("source_manifest")
        if value.get("parameter_identity_sha256") != expected_identity_hash:
            failures.append("parameter_identity_sha256")
        expected_id = f"{version}:{endpoint}:{subject_key}:{expected_identity_hash}"
        if value.get("_id") != expected_id:
            failures.append("_id")
        if response is not None and value.get("response_sha256") != _archive_sha256(response):
            failures.append("response_sha256")
        if sources is not None and value.get("source_manifest_sha256") != _archive_sha256(sources):
            failures.append("source_manifest_sha256")
        if failures:
            malformed.append(f"{value.get('_id') or '<missing-id>'}: {', '.join(failures)}")
        else:
            rows.append(value)

    if malformed:
        return _final_archive_result(
            "error",
            version=version,
            warnings=["Final archive validation failed; no response was served."] + malformed[:5],
        )
    if closed and version == NEXT_FINAL_ARCHIVE_VERSION:
        commitments = closure_manifest.get("archive_document_commitments")
        uncommitted = [
            value.get("_id") or "<missing-id>"
            for value in rows
            if not isinstance(commitments, dict)
            or commitments.get(_archive_sha256(value.get("_id"))) != _archive_sha256(value)
        ]
        if uncommitted:
            return _final_archive_result(
                "error",
                version=version,
                warnings=["Final archive row is not committed by the active v3 closure; no fallback execution was allowed."] + uncommitted[:5],
            )
    if not rows:
        # Distinguish "the archive has no row" from "the request did not identify
        # anything" — the latter was the ZeroClick report of 2026-09-16 (an empty
        # body read as a missing archive row and was billed).
        if endpoint in fixture_endpoints:
            kind, resolved = _classify_fixture_request(request_params, params.get("canonical_events"))
            if kind != "resolved":
                return _unserved_fixture_request(endpoint, miss_status, version, kind, resolved)
        elif endpoint == "worldcup-resolve" and not _text(request_params.get("id")):
            return _final_archive_result(
                miss_status, version=version, reason_code="entity_selector_required",
                accepted_fields=ARCHIVE_ACCEPTED_FIELDS.get(endpoint), warnings=[ENTITY_SELECTOR_REQUIRED_MESSAGE],
            )
        elif endpoint == "worldcup-resolve" and closed:
            # Resolve loads rows by exact id, and a closed archive is the whole
            # tournament: no row means no archived entity carries this id. That
            # is a 404 the caller can fix, not a gap to retry — a prober sending
            # {"id": "example"} read the old 503 as an origin failure (ZeroClick,
            # 2026-10-06). Migration mode keeps the label: legacy may still match.
            return _final_archive_result(
                miss_status, version=version, reason_code="entity_not_found",
                accepted_fields=ARCHIVE_ACCEPTED_FIELDS.get(endpoint),
                warnings=[f"No archived FIFA World Cup 2026 entity matched id {_text(request_params.get('id'))!r}."],
            )
        elif endpoint == "worldcup-player-spotlight" and not _player_selector_supplied(request_params):
            return _final_archive_result(
                miss_status, version=version, reason_code="player_selector_required",
                accepted_fields=ARCHIVE_ACCEPTED_FIELDS.get(endpoint), warnings=[PLAYER_SELECTOR_REQUIRED_MESSAGE],
            )
        return _final_archive_result(
            miss_status, version=version, reason_code="archive_row_missing",
            accepted_fields=ARCHIVE_ACCEPTED_FIELDS.get(endpoint),
            warnings=[f"No {version} archive row is available for {endpoint}."],
        )
    if endpoint in fixture_endpoints and not _as_list(params.get("canonical_events")):
        return _final_archive_result("error", version=version, warnings=["Canonical event index is unavailable; no legacy fallback was allowed."])
    has_fixture_player_pack = endpoint == "worldcup-get-player-performance-context" and any(
        isinstance((row.get("response") or {}).get("fixture_player_pack"), dict) for row in rows
    )
    if version != NEXT_FINAL_ARCHIVE_VERSION and endpoint in identity_index_endpoints and not has_fixture_player_pack and not _as_list(params.get("canonical_identities")):
        return _final_archive_result("error", version=version, warnings=["Canonical identity index is unavailable; no legacy fallback was allowed."])

    subject_key = ""
    candidates = rows
    if endpoint == "worldcup-resolve":
        requested = _text(request_params.get("id"))
        if not requested:
            return _final_archive_result(
                miss_status, version=version, reason_code="entity_selector_required",
                accepted_fields=ARCHIVE_ACCEPTED_FIELDS.get(endpoint), warnings=[ENTITY_SELECTOR_REQUIRED_MESSAGE],
            )
        canonical_matches = []
        if version == NEXT_FINAL_ARCHIVE_VERSION:
            canonical_keys = {
                _text((row.get("subject") or {}).get("key"))
                for row in rows
                if "id:" + requested in _archive_subject_lookup_keys(endpoint, row.get("subject") or {})
            } if requested else set()
        else:
            for document in _as_list(params.get("canonical_identities")) + _as_list(params.get("canonical_events")):
                value, _ = _document_value(document)
                ids = value.get("provider_ids") if isinstance(value.get("provider_ids"), dict) else {}
                id_aliases = value.get("provider_id_aliases") if isinstance(value.get("provider_id_aliases"), dict) else {}
                aliases = {_text(_first(value, "_id", "@id", "id", "event_urn"))}
                aliases.update(_text(item) for item in ids.values() if _text(item))
                aliases.update(_text(item) for values in id_aliases.values() for item in _as_list(values) if _text(item))
                if requested and requested in aliases:
                    canonical_matches.append(value)
            canonical_keys = {_text(_first(value, "_id", "@id", "id", "event_urn")) for value in canonical_matches}
        if not canonical_keys and requested:
            for row in rows:
                entity = _archive_subject_player(row) or ((row.get("subject") or {}).get("entity") or {})
                ids = entity.get("provider_ids") if isinstance(entity.get("provider_ids"), dict) else {}
                id_aliases = entity.get("provider_id_aliases") if isinstance(entity.get("provider_id_aliases"), dict) else {}
                aliases = {_text(_first(entity, "_id", "@id", "id", "player_key"))}
                aliases.update(_text(item) for item in ids.values() if _text(item))
                aliases.update(_text(item) for values in id_aliases.values() for item in _as_list(values) if _text(item))
                aliases.update(_text(item) for item in _as_list((row.get("subject") or {}).get("aliases")) if _text(item))
                if requested in aliases:
                    canonical_keys.add(_text((row.get("subject") or {}).get("key")))
        if len(canonical_keys) > 1:
            return _final_archive_result(miss_status, version=version, reason_code="entity_ambiguous", warnings=["Canonical entity selector is ambiguous."])
        subject_key = next(iter(canonical_keys), "")
        if not subject_key:
            return _final_archive_result(
                miss_status, version=version, reason_code="entity_not_found",
                accepted_fields=ARCHIVE_ACCEPTED_FIELDS.get(endpoint),
                warnings=[f"No archived FIFA World Cup 2026 entity matched id {requested!r}."],
            )
        candidates = [row for row in rows if _text(row["subject"].get("key")) == subject_key]
    elif endpoint == "worldcup-get-schedule":
        candidates = [row for row in rows if _text(row["subject"].get("key")) == "tournament"]
        subject_key = "tournament"
    elif endpoint in fixture_endpoints:
        resolved = resolve_archived_fixture({"params": {
            "events": _as_list(params.get("canonical_events")),
            "event_urn": request_params.get("event_urn"),
            "provider_event_id": request_params.get("provider_event_id") or request_params.get("fixture_id"),
            "event": request_params.get("event"),
            "team": request_params.get("team") or request_params.get("home_team"),
            "opponent": request_params.get("opponent") or request_params.get("away_team"),
            "date": request_params.get("date"),
        }})["data"]
        subject_key = _text(resolved.get("event_urn"))
        if not subject_key:
            if not _fixture_selector_supplied(request_params):
                kind = "fixture_selector_required"
            elif len(_as_list(resolved.get("candidates"))) > 1:
                kind = "fixture_ambiguous"
            else:
                kind = "fixture_not_found"
            return _unserved_fixture_request(endpoint, miss_status, version, kind, resolved)
        if closed and subject_key not in set(_as_list(closure_manifest.get("fixture_urns"))):
            return _final_archive_result(
                "unavailable", version=version, reason_code="fixture_not_found",
                accepted_fields=ARCHIVE_ACCEPTED_FIELDS.get(endpoint),
                warnings=["Fixture is outside the closed 104-match archive manifest."],
            )
        candidates = [row for row in rows if _text(row["subject"].get("event_urn") or row["subject"].get("key")) == subject_key]
        if endpoint == "worldcup-get-player-performance-context":
            pack_status, packed, pack_warnings = _select_fixture_player_pack(candidates, request_params)
            if pack_status != "none":
                if pack_status != "hit":
                    return _final_archive_result(
                        "unavailable" if closed and pack_status == "miss" else pack_status,
                        version=version, reason_code=_player_pack_reason(pack_status, pack_warnings),
                        accepted_fields=ARCHIVE_ACCEPTED_FIELDS.get(endpoint), warnings=pack_warnings,
                    )
                row = packed["row"]
                response = packed["response"]
                stored_response = row.get("response") if isinstance(row.get("response"), dict) else {}
                response["archive"] = dict(stored_response.get("archive") or {})
                if isinstance(stored_response.get("coverage"), dict):
                    response["coverage"] = dict(stored_response["coverage"])
                if isinstance(stored_response.get("identity_coverage"), dict):
                    response["identity_coverage"] = dict(stored_response["identity_coverage"])
                request_identity = _archive_parameter_identity(
                    endpoint,
                    row["subject"],
                    _archive_request_fields(endpoint, request_params),
                    archive_version=version,
                )
                return _final_archive_result("hit", response=response, row=row, request_identity=request_identity, version=version)
            if not _archive_has_warmed_player_selector(candidates, request_params, params.get("canonical_identities")):
                if not _player_selector_supplied(request_params):
                    return _final_archive_result(
                        miss_status, version=version, reason_code="player_selector_required",
                        accepted_fields=ARCHIVE_ACCEPTED_FIELDS.get(endpoint), warnings=[PLAYER_SELECTOR_REQUIRED_MESSAGE],
                    )
                return _final_archive_result(
                    miss_status, version=version, reason_code="player_not_found",
                    accepted_fields=ARCHIVE_ACCEPTED_FIELDS.get(endpoint),
                    warnings=["Player request is outside the warmed fixture/player set."],
                )
            selectors = [key for key in ("player_urn", "player_id", "player", "team") if _text(request_params.get(key))]
            canonical_players = []
            for document in _as_list(params.get("canonical_identities")):
                player, _ = _document_value(document)
                types = _as_list(player.get("@type"))
                if "sport:Player" in types and _archive_player_matches(player, request_params):
                    canonical_players.append(player)
            exact_players = [player for player in canonical_players if _archive_exact_player_name(player, request_params.get("player"))]
            if len(exact_players) == 1:
                canonical_players = exact_players
            player_urns = {_text(_first(player, "_id", "@id", "player_urn")) for player in canonical_players}
            if len(player_urns) > 1:
                return _final_archive_result(miss_status, version=version, reason_code="player_ambiguous", warnings=["Canonical player selector is ambiguous."])
            if not player_urns and len(selectors) > 1:
                return _final_archive_result("error", version=version, warnings=["Conflicting canonical player identifiers; no legacy fallback was allowed."])
            selected_player_urn = next(iter(player_urns), "")
            candidates = [
                row for row in candidates
                if _text(_first(_archive_subject_player(row), "_id", "@id", "player_urn")) == selected_player_urn
            ]
            if len(candidates) == 1:
                subject_key = _text(candidates[0]["subject"].get("key"))
    elif endpoint == "worldcup-player-spotlight":
        canonical_identities = [] if version == NEXT_FINAL_ARCHIVE_VERSION else params.get("canonical_identities")
        if not _archive_has_warmed_player_selector(rows, request_params, canonical_identities):
            if not _player_selector_supplied(request_params):
                return _final_archive_result(
                    miss_status, version=version, reason_code="player_selector_required",
                    accepted_fields=ARCHIVE_ACCEPTED_FIELDS.get(endpoint), warnings=[PLAYER_SELECTOR_REQUIRED_MESSAGE],
                )
            return _final_archive_result(
                miss_status, version=version, reason_code="player_not_found",
                accepted_fields=ARCHIVE_ACCEPTED_FIELDS.get(endpoint),
                warnings=["Player request is outside the archived spotlight set."],
            )
        selectors = [key for key in ("player_urn", "player_id", "player", "team", "team_id") if _text(request_params.get(key))]
        canonical_by_urn = {}
        for document in _as_list(canonical_identities):
            player, _ = _document_value(document)
            player_urn = _text(_first(player, "_id", "@id", "player_urn"))
            if player_urn:
                canonical_by_urn[player_urn] = player
        indexed_rows = []
        for row in rows:
            subject_player = _archive_subject_player(row)
            player_urn = _text(_first(subject_player, "_id", "@id", "player_urn"))
            indexed_rows.append((row, canonical_by_urn.get(player_urn, subject_player)))
        matched_rows = [row for row, player in indexed_rows if _archive_player_matches(player, request_params)]
        if _text(request_params.get("player")):
            exact_rows = [
                row for row, player in indexed_rows
                if row in matched_rows and _archive_exact_player_name(player, request_params.get("player"))
            ]
            if exact_rows:
                matched_rows = exact_rows
        if len(matched_rows) > 1:
            return _final_archive_result(miss_status, version=version, reason_code="player_ambiguous", warnings=["Canonical player selector is ambiguous."])
        if not matched_rows and len(selectors) > 1 and _archive_has_warmed_player_selector(rows, request_params, canonical_identities):
            return _final_archive_result("error", version=version, warnings=["Conflicting canonical player identifiers; no legacy fallback was allowed."])
        selected_key = _text((matched_rows[0].get("subject") or {}).get("key")) if len(matched_rows) == 1 else ""
        if closed and selected_key not in set(_as_list(closure_manifest.get("spotlight_targets"))):
            return _final_archive_result(
                "unavailable", version=version, reason_code="player_not_found",
                accepted_fields=ARCHIVE_ACCEPTED_FIELDS.get(endpoint),
                warnings=["Player spotlight is outside the finite closed archive catalog."],
            )
        candidates = matched_rows
        subject_key = _text(candidates[0]["subject"].get("key")) if len(candidates) == 1 else ""
    else:
        requested_competition = _text(request_params.get("competition")) or "world-cup-2026"
        subject_key = requested_competition if endpoint == "worldcup-backtest-forecasts" else "world-cup-2026"
        candidates = [row for row in rows if _text(row["subject"].get("key")) == subject_key]

    expected_parameters = _archive_parameters(endpoint, request_params)
    candidates = [row for row in candidates if row.get("parameter_identity") == expected_parameters]
    if len(candidates) != 1:
        reason = "ambiguous" if len(candidates) > 1 else "not warmed"
        return _final_archive_result(
            "error" if len(candidates) > 1 else miss_status,
            version=version,
            # A parameter variant the archive never warmed (e.g. include_reasoning=true)
            # is something the caller can change; duplicate identities are ours.
            reason_code="archive_error" if len(candidates) > 1 else "unsupported_parameter",
            accepted_fields=ARCHIVE_ACCEPTED_FIELDS.get(endpoint),
            warnings=[f"Final archive request identity is {reason} for {endpoint}; no fallback execution is allowed."],
        )

    row = candidates[0]
    response = dict(row["response"])
    if endpoint == "worldcup-get-schedule":
        invalid_schedule = []
        for field in ("date_from", "date_to"):
            value = request_params.get(field)
            if value not in (None, "") and (not isinstance(value, str) or re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) is None):
                invalid_schedule.append(field)
        if request_params.get("date_from") and request_params.get("date_to") and str(request_params["date_from"]) > str(request_params["date_to"]):
            invalid_schedule.append("date_range")
        if request_params.get("status") not in (None, "") and _text(request_params.get("status")).upper() not in _FINAL_STATUS:
            invalid_schedule.append("status")
        for field, minimum in (("limit", 1), ("offset", 0)):
            if request_params.get(field) in (None, ""):
                continue
            value = request_params.get(field)
            if isinstance(value, bool):
                invalid_schedule.append(field)
                continue
            try:
                numeric = int(value)
            except (TypeError, ValueError):
                invalid_schedule.append(field)
                continue
            if numeric < minimum or (field == "limit" and numeric > 500):
                invalid_schedule.append(field)
        if invalid_schedule:
            return _final_archive_result(
                "error", version=version,
                warnings=["Invalid schedule filter(s): " + ", ".join(sorted(set(invalid_schedule))) + "."],
            )
        schedule = response.get("schedule") if isinstance(response.get("schedule"), dict) else {}
        filtered = normalize_schedule({"params": {
            "events": schedule.get("events", []),
            "date_from": request_params.get("date_from"),
            "date_to": request_params.get("date_to"),
            "team": request_params.get("team"),
            "opponent": request_params.get("opponent"),
            "status": request_params.get("status"),
            "limit": request_params.get("limit", 104),
            "offset": request_params.get("offset", 0),
        }})["data"]
        # Filtering may normalize legacy canonical events, but already-normalized
        # snapshot rows must retain fixture IDs, team URNs/qualifiers and venue.
        snapshot_rows = {
            event["event_urn"]: event for event in schedule.get("events", [])
            if isinstance(event, dict) and event.get("event_urn")
        }
        filtered["events"] = [snapshot_rows.get(event.get("event_urn"), event) for event in filtered["events"]]
        response["schedule"] = filtered

    request_identity = _archive_parameter_identity(
        endpoint,
        row["subject"],
        _archive_request_fields(endpoint, request_params),
        archive_version=version,
    )
    return _final_archive_result("hit", response=response, row=row, request_identity=request_identity, version=version)
