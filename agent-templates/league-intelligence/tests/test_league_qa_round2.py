"""QA PR #428 round 2 (commit 988eee23). Each test FAILS on that commit."""
import importlib.util
import json
import os
from pathlib import Path

import pytest

ROOT = Path(os.environ.get("LI_ROOT", Path(__file__).resolve().parents[1]))
spec = importlib.util.spec_from_file_location("li2", ROOT / "league-intelligence.py")
li = importlib.util.module_from_spec(spec); spec.loader.exec_module(li)
SPEC = json.loads((ROOT / "docs/openapi-import-source.json").read_text())
def run(c, **p): return getattr(li, c)({"params": p})["data"]
def af_fx(fid, home, away, day, rnd="League Stage - 3"):
    return {"fixture": {"id": fid, "date": f"{day}T20:00:00+00:00", "status": {"short": "NS"}, "venue": {}},
            "league": {"round": rnd}, "teams": {"home": {"id": 1, "name": home}, "away": {"id": 2, "name": away}}, "goals": {}}

# R-01 UCL: league-phase pairing repeated in the knockout play-off / R16 / neutral final -> two matches, one URN
@pytest.mark.parametrize("rnd", ["Knockout Round Play-offs", "Round of 16", "Final"])
def test_r01_ucl_urn_unique_per_match(rnd):
    af = {"response": [af_fx(1, "Arsenal", "Bayern Munich", "2026-10-21"), af_fx(2, "Arsenal", "Bayern Munich", "2027-02-17", rnd)], "errors": []}
    evs = run("build_events", league="ucl", date="", season="2026", af=af)["events"]
    assert evs[0]["event_urn"] != evs[1]["event_urn"]

# R-02 an event_urn minted by resolve must resolve back to one event on its own
def test_r02_ucl_event_urn_alone_resolves():
    af = {"response": [af_fx(1, "Arsenal", "Bayern Munich", "2026-10-21"), af_fx(2, "Arsenal", "Bayern Munich", "2027-02-17", "Round of 16")], "errors": []}
    urn = run("build_events", league="ucl", date="2027-02-17", season="2026", af={"response": [af["response"][1]], "errors": []})["event"]["event_urn"]
    plan = run("plan_request", event_urn=urn, require_team=True)
    r = run("build_events", league=plan["league_key"], date=plan["date"], season=plan["af_season"], af=af,
            team=plan["team"], opponent=plan["opponent"], event_urn=urn, require_team=True)
    assert r["provenance"]["status"] == "ok"

# R-03 UCL fixture with zero reported injuries (API-Football answered []) -> 503 provider_unavailable
def test_r03_ucl_no_injuries_is_not_503():
    ev = run("build_events", league="ucl", date="2026-10-21", af={"response": [af_fx(1, "Arsenal", "Bayern Munich", "2026-10-21")], "errors": []})["event"]
    inj = run("normalize_injuries", league="ucl", event=ev, af={"response": [], "errors": []})
    assert inj["provenance"].get("reason_code") != "provider_unavailable"

# R-04 get-injuries / get-event-context report fixture_not_found (404) when resolve was ambiguous (400) or providers were down (503)
def test_r04_ambiguous_propagates_to_injuries_and_context():
    af = {"response": [af_fx(1, "Manchester City", "Fulham", "2026-12-13"), af_fx(2, "Manchester United", "Leeds", "2026-12-13")], "errors": []}
    res = run("build_events", league="epl", date="2026-12-13", team="Manchester", af=af, require_team=True)
    assert res["provenance"]["reason_code"] == "fixture_ambiguous"
    # changed from the QA original: the resolve provenance is passed as `resolution`; an unresolved event stays {} per the contract
    inj = run("normalize_injuries", league="epl", event=res["event"], af={}, resolution=res["provenance"])
    ctx = run("build_event_context", league="epl", event=res["event"], resolution=res["provenance"])
    assert inj["provenance"]["reason_code"] == "fixture_ambiguous"
    assert ctx["provenance"]["reason_code"] == "fixture_ambiguous"

def test_r04b_provider_down_propagates_as_503():
    res = run("build_events", league="nba", date="2026-12-13", team="Bulls", espn={}, require_team=True)
    assert res["provenance"]["reason_code"] == "provider_unavailable"
    # changed from the QA original: `resolution` carries the reason, as above
    assert run("build_event_context", league="nba", event=res["event"], resolution=res["provenance"])["provenance"]["reason_code"] == "provider_unavailable"

# R-05 standings team filter that matches nobody -> 503 "retry later" although the provider answered
def test_r05_standings_unknown_team_not_503():
    af = {"response": [{"league": {"standings": [[{"rank": 1, "team": {"id": 1, "name": "Arsenal"}, "all": {}}]]}}], "errors": []}
    st = run("normalize_standings", league="epl", af=af, teams=["Flamengo"])
    assert st["provenance"]["reason_code"] != "provider_unavailable"

# R-06 "unverified" is truthy: any consumer doing if commercial_use bills it
def test_r06_commercial_use_not_truthy_when_unverified():
    prov = li.provenance(["api-football"], "ok")
    assert not prov["commercial_use"]

# R-07 error bodies (400/404/503) carry no disclaimer
def test_r07_gateway_error_has_disclaimer():
    assert "disclaimer" in json.dumps(SPEC["components"]["schemas"]["GatewayError"])


# ESPN and FPL are enabled for /leagues/v1. API-Football is not.
def test_enabled_sources_are_allowed_and_say_the_flag_is_not_a_licence():
    prov = li.provenance(["espn", "fpl"])
    assert prov["commercial_use"] is True and prov["commercial_use_status"] == "allowed"
    assert [s["source"] for s in prov["sources"]] == ["sports-skills/espn", "sports-skills/fpl"]
    assert all("not a provider licence" in s["rights_note"] for s in prov["sources"])


def test_enabling_does_not_cover_api_football_or_empty_answers():
    mixed = li.provenance(["espn", "api-football"])
    assert mixed["commercial_use"] is False and mixed["commercial_use_status"] == "unverified"
    empty = li.provenance(["espn"], status="not_found")
    assert empty["commercial_use"] is False and empty["commercial_use_status"] == "no_data"
