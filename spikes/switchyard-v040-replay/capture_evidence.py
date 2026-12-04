#!/usr/bin/env python3
"""Capture frozen tool evidence for the SportsClaw answer-routing replay.

RESEARCH ONLY. Runs each tool call ONCE against real public
data through the `sports-skills` CLI and freezes the result, trimmed to the fields
the relay would hand the answer model. Every arm of the replay later reads these
files; no arm ever calls a data tool.

Each frozen record keeps:
  tool      relay tool name (e.g. polymarket_get_todays_events)
  args      CLI arguments used
  source    the venue/provider the answer must name (Polymarket, Kalshi, ESPN)
  read_at   UTC instant the engine received the result (same meaning as the
            relay's MarketCard.readAt)
  result    trimmed payload (what the answer model sees)
  raw_sha256 hash of the untrimmed CLI output, for audit

Usage:
  python3 spikes/switchyard-v040-replay/capture_evidence.py --snapshot A
  python3 spikes/switchyard-v040-replay/capture_evidence.py --snapshot B   # ~1h later
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import shutil
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
EVIDENCE = HERE / "evidence"

# (key, module, command, args, tool name, source, trim, snapshots)
CALLS = [
    ("pm_nba_today_ml", "polymarket", "get_todays_events",
     {"sport": "nba", "timezone": "America/New_York", "limit": "100", "sports_market_types": "moneyline", "compact": "true"},
     "polymarket_get_todays_events", "Polymarket", "pm_events", "AB"),
    ("pm_nhl_today_ml", "polymarket", "get_todays_events",
     {"sport": "nhl", "timezone": "America/New_York", "limit": "100", "sports_market_types": "moneyline", "compact": "true"},
     "polymarket_get_todays_events", "Polymarket", "pm_events", "AB"),
    ("pm_nfl_today_ml", "polymarket", "get_todays_events",
     {"sport": "nfl", "timezone": "America/New_York", "limit": "100", "sports_market_types": "moneyline", "compact": "true"},
     "polymarket_get_todays_events", "Polymarket", "pm_events", "AB"),
    ("pm_nfl_today_spreads", "polymarket", "get_todays_events",
     {"sport": "nfl", "timezone": "America/New_York", "limit": "100", "sports_market_types": "spreads", "compact": "true"},
     "polymarket_get_todays_events", "Polymarket", "pm_events", "AB"),
    ("pm_nfl_today_totals", "polymarket", "get_todays_events",
     {"sport": "nfl", "timezone": "America/New_York", "limit": "100", "sports_market_types": "totals", "compact": "true"},
     "polymarket_get_todays_events", "Polymarket", "pm_events", "AB"),
    ("pm_cbb_today_ml", "polymarket", "get_todays_events",
     {"sport": "cbb", "timezone": "America/New_York", "limit": "100", "sports_market_types": "moneyline", "compact": "true"},
     "polymarket_get_todays_events", "Polymarket", "pm_events", "A"),
    ("kalshi_nfl_today", "kalshi", "get_todays_events", {"sport": "nfl", "limit": "20"},
     "kalshi_get_todays_events", "Kalshi", "kalshi_events", "AB"),
    ("kalshi_nba_today", "kalshi", "get_todays_events", {"sport": "nba", "limit": "20"},
     "kalshi_get_todays_events", "Kalshi", "kalshi_events", "A"),
    ("espn_nba_scoreboard_1202", "nba", "get_scoreboard", {"date": "2026-12-02"},
     "nba_get_scoreboard", "ESPN", "scoreboard", "A"),
    ("espn_nhl_scoreboard_1202", "nhl", "get_scoreboard", {"date": "2026-12-02"},
     "nhl_get_scoreboard", "ESPN", "scoreboard", "A"),
    ("espn_nfl_scoreboard_wk13", "nfl", "get_scoreboard", {"week": "13", "season": "2026"},
     "nfl_get_scoreboard", "ESPN", "scoreboard", "A"),
    ("espn_nba_scoreboard_1203", "nba", "get_scoreboard", {"date": "2026-12-03"},
     "nba_get_scoreboard", "ESPN", "scoreboard", "A"),
    ("espn_nfl_injuries", "nfl", "get_injuries", {},
     "nfl_get_injuries", "ESPN", "injuries:Kansas City Chiefs|Los Angeles Rams", "A"),
    ("espn_nba_injuries", "nba", "get_injuries", {},
     "nba_get_injuries", "ESPN", "injuries:Miami Heat|Washington Wizards|Cleveland Cavaliers|Chicago Bulls", "A"),
]


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def trim_pm_events(data: dict) -> dict:
    events = []
    for event in data.get("events") or []:
        markets = []
        for market in event.get("markets") or []:
            if not market.get("outcomes"):
                continue
            markets.append({
                "question": market.get("question"),
                "slug": market.get("slug"),
                "sports_market_type": market.get("sports_market_type"),
                "accepting_orders": market.get("accepting_orders"),
                "outcomes": [{"name": o.get("name"), "price": o.get("price")} for o in market.get("outcomes") or []],
            })
        if not markets:
            continue
        events.append({
            "title": event.get("title"),
            "slug": event.get("slug"),
            "status": event.get("status"),
            "game_start_time": event.get("game_start_time"),
            "markets": markets,
        })
    return {"date": data.get("date"), "timezone": data.get("timezone"), "count": len(events), "events": events}


def trim_kalshi_events(data: dict) -> dict:
    events = []
    for event in data.get("events") or []:
        markets = []
        for market in event.get("markets") or []:
            markets.append({
                "ticker": market.get("ticker"),
                "yes_sub_title": market.get("yes_sub_title"),
                "no_sub_title": market.get("no_sub_title"),
                "last_price_dollars": market.get("last_price_dollars"),
                "yes_bid_dollars": market.get("yes_bid_dollars"),
                "yes_ask_dollars": market.get("yes_ask_dollars"),
                "occurrence_datetime": market.get("occurrence_datetime"),
                "status": market.get("status"),
            })
        events.append({"event_ticker": event.get("event_ticker"), "title": event.get("title"), "markets": markets})
    return {"count": len(events), "events": events}


def trim_scoreboard(data: dict) -> dict:
    events = []
    for event in data.get("events") or []:
        events.append({
            "name": event.get("name"),
            "short_name": event.get("short_name"),
            "status_detail": event.get("status_detail"),
            "start_time": event.get("start_time"),
            "game_date": event.get("game_date"),
            "competitors": [
                {
                    "team": (c.get("team") or {}).get("name"),
                    "abbreviation": (c.get("team") or {}).get("abbreviation"),
                    "home_away": c.get("home_away"),
                    "score": c.get("score"),
                    "period_scores": c.get("period_scores"),
                    "record": c.get("record"),
                    "winner": c.get("winner"),
                }
                for c in event.get("competitors") or []
            ],
        })
    return {"count": len(events), "events": events}


def trim_injuries(data: dict, teams: list[str]) -> dict:
    keep = []
    for team in data.get("teams") or []:
        if team.get("team") not in teams:
            continue
        keep.append({
            "team": team.get("team"),
            "injuries": [
                {k: i.get(k) for k in ("name", "position", "status", "type", "detail", "return_date")}
                for i in team.get("injuries") or []
            ],
        })
    return {"count": len(keep), "teams": keep}


def trim(kind: str, data: dict) -> dict:
    if kind == "pm_events":
        return trim_pm_events(data)
    if kind == "kalshi_events":
        return trim_kalshi_events(data)
    if kind == "scoreboard":
        return trim_scoreboard(data)
    if kind.startswith("injuries:"):
        return trim_injuries(data, kind.split(":", 1)[1].split("|"))
    raise ValueError(kind)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", required=True, choices=["A", "B"])
    parser.add_argument("--only", nargs="*")
    args = parser.parse_args()
    cli = shutil.which("sports-skills")
    if not cli:
        raise SystemExit("sports-skills CLI not found on PATH")
    version = subprocess.run([cli, "--version"], capture_output=True, text=True).stdout.strip()
    out_dir = EVIDENCE / f"snapshot_{args.snapshot}"
    out_dir.mkdir(parents=True, exist_ok=True)
    for key, module, command, cli_args, tool, source, kind, snaps in CALLS:
        if args.snapshot not in snaps or (args.only and key not in args.only):
            continue
        argv = [cli, module, command] + [f"--{k}={v}" for k, v in cli_args.items()]
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=180)
        read_at = _now()
        raw = proc.stdout
        record = {
            "key": key,
            "tool": tool,
            "args": cli_args,
            "source": source,
            "read_at": read_at,
            "cli": version,
            "raw_sha256": hashlib.sha256(raw.encode()).hexdigest(),
        }
        try:
            payload = json.loads(raw)
            record["status"] = payload.get("status")
            record["message"] = payload.get("message")
            record["result"] = trim(kind, payload.get("data") or {}) if payload.get("status") else None
        except json.JSONDecodeError:
            record["status"] = False
            record["message"] = (proc.stderr or raw)[:400]
            record["result"] = None
        (out_dir / f"{key}.json").write_text(json.dumps(record, indent=1, ensure_ascii=False) + "\n")
        size = len(json.dumps(record["result"])) if record["result"] is not None else 0
        print(f"{args.snapshot} {key:28s} status={record['status']} read_at={read_at} chars={size} :: {record['message']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
