"""Produce the records file for the reviewed /leagues/v1 seller from sports-skills.

Runs the five league-intelligence workflows in process (same connector code, same
sports-skills calls, same output mapping) and writes one JSON array of
{operation, query, data} for `python -m core.sports.markets.reviewed_feed`.

It only writes a local file. It does not grant rights: the grants file stays with
the operator, and the seller still refuses any record its source gate rejects.
"""

from __future__ import annotations

import argparse
import importlib
import importlib.util
import json
import os
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "agent-templates/league-intelligence"
LEAGUES = ("epl", "ucl", "nfl", "nba")
DISCLAIMER = (
    "Informational sports market intelligence only. "
    "Not betting, trading, financial, or investment advice."
)
UNAVAILABLE = {
    "mode": "live",
    "status": "unavailable",
    "as_of": None,
    "sources": [],
    "commercial_use": False,
}
EVENTS = {
    "invoke_football": ("football", "get_daily_schedule"),
    "invoke_nfl": ("nfl", "get_scoreboard"),
    "invoke_nba": ("nba", "get_scoreboard"),
}
STANDINGS = {
    "invoke_football": ("football", "get_season_standings"),
    "invoke_nfl": ("nfl", "get_standings"),
    "invoke_nba": ("nba", "get_standings"),
}
INJURIES = {
    "invoke_nfl": ("nfl", "get_injuries"),
    "invoke_nba": ("nba", "get_injuries"),
}


def load_connector():
    """LEAGUE_CONNECTOR_PATH lets a job mount the connector file next to this script."""
    path = os.getenv("LEAGUE_CONNECTOR_PATH") or ROOT / "league-intelligence.py"
    spec = importlib.util.spec_from_file_location("league_intelligence", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def skills(module, command, **kwargs):
    """One sports-skills call, as the connector task maps it: data on success, else {}."""
    fn = getattr(importlib.import_module(f"sports_skills.{module}"), command)
    try:
        result = fn(**kwargs)
    except Exception:  # noqa: BLE001 - continue_on_error in the workflow
        return {}
    if not isinstance(result, dict) or not result.get("status"):
        return {}
    return result.get("data") or {}


class Workflows:
    """The five workflows, task by task. `fetch` is injectable for tests."""

    def __init__(self, connector, fetch=skills):
        self.c = connector
        self.fetch = fetch
        self.cache = {}

    def call(self, command, **params):
        return getattr(self.c, command)({"params": params})["data"]

    def cached(self, table, plan, **kwargs):
        module, command = table[plan["espn_command"]]
        key = (module, command, tuple(sorted(kwargs.items())))
        if key not in self.cache:
            self.cache[key] = self.fetch(module, command, **kwargs)
        return self.cache[key]

    def plan(self, query, **flags):
        return self.call("plan_request", **query, **flags)

    def events(self, plan):
        if not plan.get("served") or plan.get("espn_command") not in EVENTS:
            return {}
        if plan["espn_command"] == "invoke_football" and not plan.get("date"):
            return {}
        return self.cached(EVENTS, plan, date=plan.get("date"))

    def standings_raw(self, plan):
        if not plan.get("served") or plan.get("espn_command") not in STANDINGS:
            return {}
        if plan["espn_command"] == "invoke_football":
            return self.cached(STANDINGS, plan, season_id=plan.get("espn_season_id"))
        return self.cached(STANDINGS, plan)

    def injuries_raw(self, plan, resolved):
        if not plan.get("served") or not resolved.get("event"):
            return {}
        if plan.get("espn_command") == "invoke_football":
            if plan.get("league_key") != "epl":
                return {}
            return self.cached(
                {"invoke_football": ("football", "get_missing_players")},
                plan,
                season_id=plan.get("espn_season_id"),
            )
        if plan.get("espn_command") in INJURIES:
            return self.cached(INJURIES, plan)
        return {}

    def resolved(self, plan, query, require_team):
        return self.call(
            "build_events",
            league=plan.get("league_key", ""),
            date=plan.get("date", ""),
            espn=self.events(plan),
            team=plan.get("team", ""),
            opponent=plan.get("opponent", ""),
            season=plan.get("season", ""),
            event_urn=query.get("event_urn", ""),
            require_team=require_team,
        )

    def schedule(self, query):
        plan = self.plan(query, require_team=False)
        resolved = self.resolved(plan, {}, False)
        return {
            "league": plan.get("league", {}),
            "events": resolved.get("events", []),
            "date": plan.get("date", ""),
            "provenance": plan.get("provenance") or resolved.get("provenance") or UNAVAILABLE,
            "warnings": plan.get("warnings", []) + resolved.get("warnings", []),
            "disclaimer": DISCLAIMER,
        }

    def standings(self, query):
        plan = self.plan(query, require_team=False)
        table = self.call(
            "normalize_standings",
            league=plan.get("league_key", ""),
            espn=self.standings_raw(plan),
            teams=[plan["team"]] if plan.get("team") else [],
        )
        return {
            "league": plan.get("league", {}),
            "standings": {"groups": table.get("groups", [])},
            "provenance": plan.get("provenance") or table.get("provenance") or UNAVAILABLE,
            "warnings": plan.get("warnings", []) + table.get("warnings", []),
            "disclaimer": DISCLAIMER,
        }

    def _fixture(self, query):
        plan = self.plan(query, daily_only=True, require_team=True)
        return plan, self.resolved(plan, query, True)

    def _absences(self, plan, resolved):
        return self.call(
            "normalize_injuries",
            league=plan.get("league_key", ""),
            event=resolved.get("event", {}),
            resolution=resolved.get("provenance", {}),
            espn=self.injuries_raw(plan, resolved),
        )

    def resolve(self, query):
        plan, resolved = self._fixture(query)
        return {
            "league": plan.get("league", {}),
            "event": resolved.get("event", {}),
            "candidates": resolved.get("candidates", []),
            "provenance": plan.get("provenance") or resolved.get("provenance") or UNAVAILABLE,
            "warnings": plan.get("warnings", []) + resolved.get("warnings", []),
            "disclaimer": DISCLAIMER,
        }

    def injuries(self, query):
        plan, resolved = self._fixture(query)
        absences = self._absences(plan, resolved)
        return {
            "league": plan.get("league", {}),
            "event": resolved.get("event", {}),
            "candidates": resolved.get("candidates", []),
            "injuries": {"teams": absences.get("teams", [])},
            "provenance": plan.get("provenance") or absences.get("provenance") or UNAVAILABLE,
            "warnings": plan.get("warnings", [])
            + resolved.get("warnings", [])
            + absences.get("warnings", []),
            "disclaimer": DISCLAIMER,
        }

    def event_context(self, query):
        plan, resolved = self._fixture(query)
        event = resolved.get("event", {})
        table = self.call(
            "normalize_standings",
            league=plan.get("league_key", ""),
            espn=self.standings_raw(plan) if event else {},
            teams=[t.get("name") for t in event.get("teams", [])],
        )
        absences = self._absences(plan, resolved)
        context = self.call(
            "build_event_context",
            league=plan.get("league_key", ""),
            event=event,
            resolution=resolved.get("provenance", {}),
            event_sources=resolved.get("sources", []),
            standings=table,
            injuries=absences,
        )
        return {
            "league": plan.get("league", {}),
            "event_context": context.get("event_context", {}),
            "event_urn": event.get("event_urn", ""),
            "candidates": resolved.get("candidates", []),
            "provenance": plan.get("provenance") or context.get("provenance") or UNAVAILABLE,
            "warnings": plan.get("warnings", [])
            + resolved.get("warnings", [])
            + table.get("warnings", [])
            + absences.get("warnings", []),
            "disclaimer": DISCLAIMER,
        }


def build(workflows, leagues, start, days):
    """Standings per league, a schedule per day with fixtures, three records per fixture."""
    records, skipped = [], []

    def add(operation, query, data):
        if (data.get("provenance") or {}).get("status") == "ok":
            records.append({"operation": operation, "query": query, "data": data})
        else:
            skipped.append({"operation": operation, "query": query})

    for league in leagues:
        add("get-standings", {"league": league}, workflows.standings({"league": league}))
        for offset in range(days):
            day = (start + timedelta(days=offset)).isoformat()
            query = {"league": league, "date": day}
            slate = workflows.schedule(query)
            if not slate["events"]:
                continue
            add("get-schedule", query, slate)
            for event in slate["events"]:
                names = {t["qualifier"]: t["name"] for t in event["teams"]}
                fixture = {
                    "league": league,
                    "team": names["home"],
                    "opponent": names["away"],
                    "date": day,
                }
                add("resolve", fixture, workflows.resolve(fixture))
                add("get-injuries", fixture, workflows.injuries(fixture))
                add("get-event-context", fixture, workflows.event_context(fixture))
    return records, skipped


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--leagues", default=",".join(LEAGUES))
    parser.add_argument("--date", type=date.fromisoformat, default=date.today())
    parser.add_argument("--days", type=int, default=2)
    args = parser.parse_args()
    leagues = [k for k in args.leagues.split(",") if k]
    if not set(leagues) <= set(LEAGUES) or not 1 <= args.days <= 7:
        parser.exit(2, "unknown league or days outside 1..7\n")
    records, skipped = build(Workflows(load_connector()), leagues, args.date, args.days)
    if not records:
        parser.exit(2, "no records produced\n")
    args.output.write_text(json.dumps(records, allow_nan=False), encoding="utf-8")
    counts = {}
    for record in records:
        counts[record["operation"]] = counts.get(record["operation"], 0) + 1
    json.dump({"records": len(records), "by_operation": counts, "skipped": len(skipped)}, sys.stdout)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
