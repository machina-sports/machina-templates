"""QA PR #428 round 3 (commit 91791bca): soccer URN = season + phase."""
import importlib.util
import os
from pathlib import Path

import pytest

ROOT = Path(os.environ.get("LI_ROOT", Path(__file__).resolve().parents[1]))
spec = importlib.util.spec_from_file_location("li3", ROOT / "league-intelligence.py")
li = importlib.util.module_from_spec(spec); spec.loader.exec_module(li)
def run(c, **p): return getattr(li, c)({"params": p})["data"]
def af_fx(fid, home, away, day, rnd):
    return {"fixture": {"id": fid, "date": f"{day}T20:00:00+00:00", "status": {"short": "NS"}, "venue": {}},
            "league": {"round": rnd}, "teams": {"home": {"id": 1, "name": home}, "away": {"id": 2, "name": away}}, "goals": {}}
def espn(home, away, day):  # live ESPN UCL events carry round_name '' (checked 2026-12-08/09)
    return {"events": [{"id": "9", "status": "scheduled", "start_time": f"{day}T20:00Z", "round_name": "", "competition": {"id": "champions-league"},
            "competitors": [{"team": {"id": "1", "name": home}, "qualifier": "home"}, {"team": {"id": "2", "name": away}, "qualifier": "away"}]}]}
def urn(day, af=None, e=None):
    return run("build_events", league="ucl", date=day, season="2026", af=af or {}, espn=e or {})["events"][0]["event_urn"]

# S-01 same UCL knockout match: URN changes with the provider that answered (declared risk, still an identity split)
def test_s01_ko_urn_independent_of_provider():
    d = "2027-02-17"
    assert urn(d, af={"response": [af_fx(1, "Arsenal", "Real Madrid", d, "Round of 16")], "errors": []}) == urn(d, e=espn("Arsenal", "Real Madrid", d))

# S-02 league-phase match postponed past Jan 31: AF keeps 'league', ESPN-only falls back to the day
def test_s02_postponed_league_phase_espn_only():
    d = "2027-02-03"
    assert urn(d, af={"response": [af_fx(1, "Arsenal", "Real Madrid", d, "League Stage - 8")], "errors": []}) == urn(d, e=espn("Arsenal", "Real Madrid", d))

# S-03 live ESPN names without an alias: 'Feyenoord Rotterdam', 'Viking FK' (AF short names assumed: 'Feyenoord', 'Viking')
@pytest.mark.parametrize("af_name,espn_name", [("Feyenoord", "Feyenoord Rotterdam"), ("Viking", "Viking FK")])
def test_s03_slug_independent_of_provider(af_name, espn_name):
    d = "2026-12-08"
    assert urn(d, af={"response": [af_fx(1, af_name, "Arsenal", d, "League Stage - 6")], "errors": []}) == urn(d, e=espn(espn_name, "Arsenal", d))
