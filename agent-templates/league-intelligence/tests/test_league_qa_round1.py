"""QA PR #428 (commit 300e3c32): each test encodes the expected behaviour and FAILS on the commit."""
import importlib.util
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

ROOT = Path(os.environ.get("LI_ROOT", Path(__file__).resolve().parents[1]))
spec = importlib.util.spec_from_file_location("li", ROOT / "league-intelligence.py")
li = importlib.util.module_from_spec(spec); spec.loader.exec_module(li)
SPEC = json.loads((ROOT / "docs/openapi-import-source.json").read_text())

def run(c, **p): return getattr(li, c)({"params": p})["data"]

def af_fx(fid, home, away, day="2026-12-13", hh="15:00"):
    return {"fixture": {"id": fid, "date": f"{day}T{hh}:00+00:00", "status": {"short": "NS"}, "venue": {}},
            "league": {"round": "R16"}, "teams": {"home": {"id": 1, "name": home}, "away": {"id": 2, "name": away}}, "goals": {}}

def espn_ev(eid, home, away, start, comp=None):
    e = {"id": eid, "status": "scheduled", "start_time": start,
         "competitors": [{"team": {"id": "10", "name": home}, "home_away": "home"}, {"team": {"id": "20", "name": away}, "home_away": "away"}]}
    if comp: e["competition"] = {"id": comp}
    return e

# Q-01 event label split uses find() of the bare separator, so it cuts inside team names
@pytest.mark.parametrize("label,team,opp", [("Wolves v Arsenal", "Wolves", "Arsenal"),
    ("Patriots at Jets", "Patriots", "Jets"), ("Atlanta Hawks at Boston Celtics", "Atlanta Hawks", "Boston Celtics"),
    ("Aston Villa v Everton", "Aston Villa", "Everton")])
def test_q01_event_label_split(label, team, opp):
    plan = run("plan_request", league="epl", event=label, require_team=True)
    assert (plan["team"], plan["opponent"]) == (team, opp)

# Q-02 default date = today UTC, but ESPN NBA/NFL scoreboards are keyed by US day: tonight's live game is missed
# and the NEXT day's game for the same team comes back as status ok (reproduced live 2026-12-14T00:36Z: Bulls)
def test_q02_default_date_picks_tomorrows_game(monkeypatch):
    class FakeDT(datetime):
        @classmethod
        def now(cls, tz=None): return datetime(2026, 12, 14, 0, 36, tzinfo=timezone.utc)
    monkeypatch.setattr(li, "datetime", FakeDT)
    plan = run("plan_request", league="nba", team="Bulls", require_team=True)
    assert plan["date"] == "2026-12-13"  # ESPN day of the game live right now (CHI-HOU, 23:00Z)

# Q-03 sport-agnostic alias: 'spurs' -> tottenham-hotspur breaks NBA San Antonio Spurs
def test_q03_nba_spurs_resolves():
    r = run("build_events", league="nba", date="2026-12-13", team="Spurs", require_team=True,
            espn={"events": [espn_ev("1", "San Antonio Spurs", "LA Clippers", "2026-12-14T00:00Z")]})
    assert r["provenance"]["status"] == "ok"

@pytest.mark.parametrize("abbr", ["LAC", "SA", "Los Angeles Clippers"])
def test_q03b_nba_abbreviations(abbr):
    r = run("build_events", league="nba", date="2026-12-13", team=abbr, require_team=True,
            espn={"events": [espn_ev("1", "San Antonio Spurs", "LA Clippers", "2026-12-14T00:00Z")]})
    assert r["provenance"]["status"] == "ok"

# Q-04 canonical event URN depends on which provider answered (AF 'Wolves' vs ESPN 'Wolverhampton Wanderers')
def test_q04_event_urn_stable_across_identity_basis():
    espn = {"events": [espn_ev("9", "Wolverhampton Wanderers", "Arsenal", "2026-12-13T15:00Z", "premier-league")]}
    with_af = run("build_events", league="epl", date="2026-12-13", team="Arsenal", require_team=True,
                  af={"response": [af_fx(111, "Wolves", "Arsenal")], "errors": []}, espn=espn)["event"]
    espn_only = run("build_events", league="epl", date="2026-12-13", team="Arsenal", require_team=True, espn=espn)["event"]
    assert with_af["event_urn"] == espn_only["event_urn"]

# Q-05 postponed fixture: same AF fixture id gets a new event URN when the date moves; old URN no longer resolves
def test_q05_postponed_keeps_urn():
    a = run("build_events", league="epl", date="2026-12-13", af={"response": [af_fx(111, "Arsenal", "Everton")], "errors": []})["events"][0]
    b = run("build_events", league="epl", date="2027-01-20", af={"response": [af_fx(111, "Arsenal", "Everton", "2027-01-20")], "errors": []})["events"][0]
    assert a["event_urn"] == b["event_urn"]

# Q-06 AF payload with errors is still used as identity, but api-football is dropped from provenance.sources
def test_q06_af_errors_provenance_hides_source():
    r = run("build_events", league="epl", date="2026-12-13", team="Arsenal", require_team=True,
            af={"response": [af_fx(111, "Arsenal", "Everton")], "errors": {"requests": "limit"}})
    # changed from the QA original: ["identity_basis"] -> .get(); the fix drops the errored body, so no event is returned
    assert r["event"].get("identity_basis") != "api_football" or "api-football" in r["sources"]
    assert r["provenance"]["status"] == "unavailable"  # round 2: the errored body is dropped, nothing else answered

# Q-07 disclaimer missing from every response (WC workflows emit it)
@pytest.mark.parametrize("wf", sorted((ROOT / "workflows").glob("*.yml")), ids=lambda p: p.name)
def test_q07_workflow_outputs_disclaimer(wf):
    assert "disclaimer" in yaml.safe_load(wf.read_text())["workflow"]["outputs"]

def test_q07b_openapi_requires_disclaimer():
    assert "disclaimer" in SPEC["components"]["schemas"]["ResponseBase"]["required"]

# Q-08 unserved answers are 200 bodies (would be billed under payPerUse)
def test_q08_not_served_is_not_200():
    ex = SPEC["paths"]["/leagues/v1/resolve"]["post"]["responses"]["200"]["content"]["application/json"]["examples"]
    assert "notServed" not in ex

# Q-09 empty/ambiguous answer flagged commercial_use=true
def test_q09_ambiguous_not_commercial():
    r = run("build_events", league="epl", date="2026-12-13", team="Manchester", require_team=True,
            af={"response": [af_fx(1, "Manchester City", "Fulham"), af_fx(2, "Manchester United", "Leeds")], "errors": []})
    assert not (r["provenance"]["status"] != "ok" and r["provenance"]["commercial_use"])

# Q-10 commercial_use=True for api-football has no cited licence/evidence
def test_q10_af_commercial_claim_has_evidence():
    # changed from the QA original: a note that merely mentions "contract" passed while still claiming True;
    # the claim itself must not be True unless the note cites the licence.
    src = li.SOURCES["api-football"]
    note = src["rights_note"]
    assert src["commercial_use"] is not True or "http" in note or "contract" in note.lower()
    assert src["commercial_use"] is not True

# Q-11 UCL injuries fall back to the FPL (Premier League) feed despite docs saying API-Football only
def test_q11_fpl_fallback_not_for_ucl():
    wf = yaml.safe_load((ROOT / "workflows/league-get-injuries.yml").read_text())["workflow"]
    cond = next(t for t in wf["tasks"] if t["name"] == "fetch-injuries-fpl")["condition"]
    assert "ucl" in cond or "league_key" in cond

# Brasileirao escape attempts: all must be refused (control; expected to PASS)
@pytest.mark.parametrize("lg", ["Série A", "Brasileirão Betano", "71", "bra", "campeonato-brasileiro", "urn:machina:sport:soccer:competition:brasileirao-2026:bra"])
def test_brasileirao_variants_refused(lg):
    assert run("plan_request", league=lg, team="Flamengo", require_team=True)["served"] is False
