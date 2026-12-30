"""League Intelligence workflows parse, wire their state correctly, and the connector logic holds."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("league_intelligence", ROOT / "league-intelligence.py")
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)
WORKFLOWS = sorted((ROOT / "workflows").glob("*.yml"))
GET_KEY = re.compile(r"\$\.get\('([^']+)'")


def run(command, **params):
    return getattr(MODULE, command)({"params": params})["data"]


def load(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))["workflow"]


def test_install_lists_every_workflow_and_the_connector():
    install = yaml.safe_load((ROOT / "_install.yml").read_text(encoding="utf-8"))
    paths = {item["path"] for item in install["datasets"]}
    assert paths == {"league-intelligence.yml"} | {f"workflows/{p.name}" for p in WORKFLOWS}
    assert len(WORKFLOWS) == 5


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_workflow_name_matches_file_and_connector_commands_exist(path):
    workflow = load(path)
    assert workflow["name"] == path.stem
    declared = {c["value"] for c in yaml.safe_load((ROOT / "league-intelligence.yml").read_text())["connector"]["commands"]}
    for task in workflow["tasks"]:
        if task["connector"]["name"] == "league-intelligence":
            assert task["connector"]["command"] in declared
            assert callable(getattr(MODULE, task["connector"]["command"]))


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_task_inputs_and_conditions_read_only_declared_state(path):
    """A $.get on a key nobody put in the state silently returns its default."""
    workflow = load(path)
    state = set(workflow["inputs"])
    for task in workflow["tasks"]:
        reads = [task.get("condition", "")] + [str(v) for v in (task.get("inputs") or {}).values()]
        for key in {k for text in reads for k in GET_KEY.findall(text)}:
            assert key in state, (path.name, task["name"], key)
        state |= set(task.get("outputs") or {})
    for key in {k for v in workflow["outputs"].values() for k in GET_KEY.findall(str(v))}:
        assert key in state, (path.name, "outputs", key)


def _af_fixture(fid, home, away, day="2026-12-13"):
    return {"fixture": {"id": fid, "date": f"{day}T15:00:00+00:00", "status": {"short": "NS"}, "venue": {"name": "Ground"}},
            "league": {"round": "Regular Season - 16"},
            "teams": {"home": {"id": 1, "name": home}, "away": {"id": 2, "name": away}}, "goals": {"home": None, "away": None}}


def _espn_event(eid, home, away, competition="premier-league", day="2026-12-13"):
    return {"id": eid, "status": "scheduled", "start_time": f"{day}T15:00Z", "competition": {"id": competition},
            "competitors": [{"team": {"id": "10", "name": home}, "qualifier": "home"},
                            {"team": {"id": "20", "name": away}, "qualifier": "away"}]}


@pytest.mark.parametrize("a,b,league,same", [
    ("Brighton", "Brighton & Hove Albion", "epl", True),
    ("AFC Bournemouth", "Bournemouth", "epl", True),
    ("Wolves", "Wolverhampton Wanderers", "epl", True),
    ("Manchester City", "Manchester United", "epl", False),
    ("49ers", "San Francisco 49ers", "nfl", True),
    ("Spurs", "Tottenham Hotspur", "nba", False),  # aliases are per league
])
def test_team_matching_across_provider_spellings(a, b, league, same):
    assert MODULE.team_matches(a, b, league) is same


def test_soccer_fixture_carries_both_provider_ids_and_api_football_identity():
    data = run("build_events", league="epl", date="2026-12-13", team="Brighton", require_team=True,
               af={"response": [_af_fixture(111, "Brighton", "Everton")], "errors": []},
               espn={"events": [_espn_event("999", "Brighton & Hove Albion", "Everton"),
                                _espn_event("555", "Real Madrid", "Getafe", competition="la-liga")]})
    event = data["event"]
    assert event["event_urn"] == "urn:machina:sport:soccer:event:brighton-hove-albion-vs-everton:2026-league:eng"
    assert event["provider_ids"] == {"api_football": "111", "espn": "999"}
    assert event["teams"][0]["provider_ids"] == {"api_football": "1", "espn": "10"}
    assert event["identity_basis"] == "api_football"
    assert data["provenance"]["status"] == "ok"
    assert data["provenance"]["commercial_use"] is False  # ESPN ids were used too


def test_unlisted_spelling_pair_is_flagged_so_the_alias_table_can_grow():
    data = run("build_events", league="ucl", date="2026-12-09",
               af={"response": [_af_fixture(5, "Kairat", "Arsenal", day="2026-12-09")], "errors": []},
               espn={"events": [_espn_event("6", "Kairat Almaty", "Arsenal", competition="champions-league", day="2026-12-09")]})
    assert data["events"][0]["provider_ids"] == {"api_football": "5", "espn": "6"}
    assert any("Kairat" in w and "add a league alias" in w for w in data["warnings"])


def test_api_football_error_body_is_not_used_by_any_command():
    err = {"response": [_af_fixture(111, "Arsenal", "Everton")], "errors": {"requests": "limit"}}
    assert run("build_events", league="epl", date="2026-12-13", af=err)["events"] == []
    assert run("normalize_standings", league="epl", af={**err, "response": [{"league": {"standings": [[{"rank": 1, "team": {"name": "Arsenal"}}]]}}]})["groups"] == []
    event = run("build_events", league="epl", date="2026-12-13", af={"response": [_af_fixture(111, "Arsenal", "Everton")], "errors": []})["events"][0]
    inj = run("normalize_injuries", league="epl", event=event, af={"errors": ["bad key"], "response": [
        {"player": {"name": "X"}, "team": {"name": "Arsenal"}}]})
    assert "api-football" not in inj["sources"] and any("errors" in w for w in inj["warnings"])


def test_ambiguous_team_returns_candidates_not_a_guess():
    data = run("build_events", league="epl", date="2026-12-13", team="Manchester", require_team=True,
               af={"response": [_af_fixture(1, "Manchester City", "Fulham"), _af_fixture(2, "Manchester United", "Leeds")], "errors": []})
    assert data["event"] == {}
    assert len(data["candidates"]) == 2
    assert data["provenance"]["status"] == "ambiguous"
    assert data["provenance"]["commercial_use"] is False  # no data, no commercial-use claim


def test_event_urn_round_trips_through_plan_request():
    urn = "urn:machina:sport:basketball:event:brooklyn-nets-vs-boston-celtics:20261213:nba"
    plan = run("plan_request", event_urn=urn, require_team=True)
    assert (plan["league_key"], plan["date"], plan["espn_command"]) == ("nba", "2026-12-13", "invoke_nba")
    rebuilt = run("build_events", league="nba", date=plan["date"], team=plan["team"], opponent=plan["opponent"], require_team=True,
                  espn={"events": [{"id": "1", "start_time": "2026-12-14T00:30Z", "status": "scheduled",
                                    "competitors": [{"team": {"id": "17", "name": "Brooklyn Nets"}, "home_away": "home"},
                                                    {"team": {"id": "2", "name": "Boston Celtics"}, "home_away": "away"}]}]})
    assert rebuilt["event"]["event_urn"] == urn  # day comes from the schedule day, not the UTC start


def test_season_scoped_soccer_urn_resolves_without_a_day_and_keeps_home_away():
    urn = "urn:machina:sport:soccer:event:arsenal-vs-everton:2026-league:eng"
    plan = run("plan_request", event_urn=urn, require_team=True)
    assert (plan["league_key"], plan["date"], plan["af_season"]) == ("epl", "", "2026")
    season = {"response": [_af_fixture(1, "Everton", "Arsenal", day="2026-09-20"), _af_fixture(2, "Arsenal", "Everton", day="2027-03-01")], "errors": []}
    data = run("build_events", league="epl", date="", season="2026", af=season, team=plan["team"], opponent=plan["opponent"],
               event_urn=urn, require_team=True)
    assert data["event"]["provider_ids"] == {"api_football": "2"}


@pytest.mark.parametrize("params,reason", [
    ({"league": "brasileirao", "team": "Flamengo"}, "unsupported_parameter"),
    ({"league": "epl"}, "fixture_selector_required"),
])
def test_unserved_plans_carry_the_reason_the_gateway_maps_to_4xx(params, reason):
    plan = run("plan_request", require_team=True, **params)
    assert plan["provenance"]["reason_code"] == reason and plan["provenance"]["commercial_use"] is False


def test_a_whole_ucl_season_never_mints_one_urn_twice():
    season = {"response": [
        _af_fixture(1, "Arsenal", "Bayern Munich", day="2026-10-21") | {"league": {"round": "League Stage - 3"}},
        _af_fixture(2, "Arsenal", "Bayern Munich", day="2027-02-17") | {"league": {"round": "Knockout Round Play-offs"}},
        _af_fixture(3, "Bayern Munich", "Arsenal", day="2027-02-24") | {"league": {"round": "Knockout Round Play-offs"}},
        _af_fixture(4, "Arsenal", "Bayern Munich", day="2027-05-29") | {"league": {"round": "Final"}},
        _af_fixture(5, "Arsenal", "Bayern Munich", day="2027-03-10") | {"league": {"round": "Some New Round"}},
    ], "errors": []}
    urns = [e["event_urn"] for e in run("build_events", league="ucl", date="", season="2026", af=season)["events"]]
    assert len(urns) == len(set(urns)) == 5
    # the phase comes from the UEFA calendar, whatever the round text says
    assert sorted(u.split(":")[-2] for u in urns) == ["2026-league", "2026-playoff", "2026-playoff", "2026-r16", "2026-sf"]


def test_espn_only_ucl_knockout_gets_the_same_urn_as_api_football():
    espn = {"events": [_espn_event("7", "Arsenal", "Bayern Munich", competition="champions-league", day="2027-03-10")]}
    af = {"response": [_af_fixture(8, "Arsenal", "Bayern München", day="2027-03-10") | {"league": {"round": "Round of 16"}}], "errors": []}
    espn_only = run("build_events", league="ucl", date="2027-03-10", espn=espn)["events"][0]["event_urn"]
    af_only = run("build_events", league="ucl", date="2027-03-10", af=af)["events"][0]["event_urn"]
    assert espn_only == af_only == "urn:machina:sport:soccer:event:arsenal-vs-bayern-munich:2026-r16:uefa"


@pytest.mark.parametrize("day,phase", [("2026-07-08", "qualifying"), ("2026-09-08", "league"), ("2027-02-03", "league"),
                                       ("2027-02-16", "playoff"), ("2027-05-05", "sf"), ("2027-06-05", "final"), ("2027-08-01", "")])
def test_ucl_phase_comes_from_the_uefa_calendar(day, phase):
    assert MODULE.soccer_phase(MODULE.LEAGUES["ucl"], day, "2026") == phase


def test_a_season_without_a_calendar_keeps_the_day():
    af = {"response": [_af_fixture(8, "Arsenal", "Bayern München", day="2028-03-10")], "errors": []}
    urn = run("build_events", league="ucl", date="2028-03-10", season="2027", af=af)["events"][0]["event_urn"]
    assert urn.endswith(":20280310:uefa")


def test_standings_for_a_team_not_in_the_table_is_team_not_found():
    af = {"response": [{"league": {"standings": [[{"rank": 1, "team": {"id": 1, "name": "Arsenal"}, "all": {}}]]}}], "errors": []}
    prov = run("normalize_standings", league="epl", af=af, teams=["Flamengo"])["provenance"]
    assert (prov["status"], prov["reason_code"]) == ("not_found", "team_not_found")


def test_brasileirao_and_unknown_leagues_are_refused():
    assert run("plan_request", league="brasileirao", team="Flamengo")["served"] is False
    assert "2026-10-19" in run("plan_request", league="brasileirao", team="Flamengo")["warnings"][0]
    assert run("plan_request", league="mls", team="x")["served"] is False
    assert run("build_events", league="")["provenance"]["status"] == "unavailable"


def test_standings_and_injuries_attach_canonical_teams():
    st = run("normalize_standings", league="epl", teams=["Brighton"], af={"response": [{"league": {"standings": [[
        {"rank": 5, "team": {"id": 51, "name": "Brighton"}, "points": 25, "goalsDiff": 4, "group": "Premier League", "form": "WWDLW",
         "all": {"played": 15, "win": 7, "draw": 4, "lose": 4}},
        {"rank": 6, "team": {"id": 45, "name": "Everton"}, "points": 24, "goalsDiff": 2, "all": {}}]]}}]})
    assert [r["team"]["team_urn"] for g in st["groups"] for r in g["rows"]] == ["urn:machina:sport:soccer:team:brighton-hove-albion:eng"]
    event = run("build_events", league="epl", date="2026-12-13", team="Brighton", require_team=True,
                af={"response": [_af_fixture(111, "Brighton", "Everton")], "errors": []})["event"]
    inj = run("normalize_injuries", league="epl", event=event, af={"response": [
        {"player": {"id": 7, "name": "A Player", "type": "Missing Fixture", "reason": "Knee"}, "team": {"id": 51, "name": "Brighton"}}]})
    assert [len(t["injuries"]) for t in inj["teams"]] == [1, 0]
    ctx = run("build_event_context", event=event, event_sources=["api-football"], standings=st, injuries=inj)
    home = ctx["event_context"]["teams"][0]
    assert home["form"] == "WWDLW" and home["table"]["rank"] == 5
    assert ctx["event_context"]["context_coverage"] == {"table": "partial", "injuries": "available", "markets": "unavailable"}
    assert ctx["provenance"]["commercial_use"] is False  # api-football licence not cited
    assert ctx["provenance"]["commercial_use_status"] == "unverified"


# ESPN (display name, short name), read live 2026-12-14 with sports-skills get_season_standings.
ESPN_EPL_2026 = [
    ("Arsenal", "Arsenal"),
    ("Manchester City", "Man City"),
    ("Brighton & Hove Albion", "Brighton"),
    ("Liverpool", "Liverpool"),
    ("Brentford", "Brentford"),
    ("Leeds United", "Leeds"),
    ("Chelsea", "Chelsea"),
    ("Aston Villa", "Aston Villa"),
    ("Newcastle United", "Newcastle"),
    ("AFC Bournemouth", "Bournemouth"),
    ("Hull City", "Hull"),
    ("Tottenham Hotspur", "Spurs"),
    ("Everton", "Everton"),
    ("Nottingham Forest", "Nottm Forest"),
    ("Coventry City", "Coventry"),
    ("Fulham", "Fulham"),
    ("Sunderland", "Sunderland"),
    ("Ipswich Town", "Ipswich"),
    ("Manchester United", "Man Utd"),
    ("Crystal Palace", "C Palace"),
]
ESPN_UCL_2026 = [
    ("Real Madrid", "Real Madrid"),
    ("Barcelona", "Barcelona"),
    ("Paris Saint-Germain", "PSG"),
    ("Como", "Como"),
    ("Real Betis", "Betis"),
    ("Borussia Dortmund", "Dortmund"),
    ("Liverpool", "Liverpool"),
    ("Sporting CP", "Sporting"),
    ("Arsenal", "Arsenal"),
    ("Aston Villa", "Aston Villa"),
    ("Manchester City", "Man City"),
    ("Galatasaray", "Galatasaray"),
    ("Internazionale", "Inter Milan"),
    ("FC Porto", "FC Porto"),
    ("Club Brugge", "Club Brugge"),
    ("Villarreal", "Villarreal"),
    ("Fenerbahce", "Fenerbahce"),
    ("Bayern Munich", "Bayern"),
    ("Atlético Madrid", "Atlético"),
    ("Manchester United", "Man Utd"),
    ("Shakhtar Donetsk", "Shakhtar"),
    ("LASK Linz", "LASK Linz"),
    ("VfB Stuttgart", "Stuttgart"),
    ("Viking FK", "Viking FK"),
    ("Napoli", "Napoli"),
    ("RB Leipzig", "RB Leipzig"),
    ("Lille", "Lille"),
    ("Bodo/Glimt", "Bodo/Glimt"),
    ("AS Roma", "AS Roma"),
    ("Lens", "Lens"),
    ("PSV Eindhoven", "PSV"),
    ("Slavia Prague", "Slavia Prague"),
    ("AEK Athens", "AEK Athens"),
    ("Feyenoord Rotterdam", "Feyenoord"),
    ("Sabah FK", "Sabah"),
    ("Slovan Bratislava", "S Bratislava"),
]


@pytest.mark.parametrize("league,teams,size", [("epl", ESPN_EPL_2026, 20), ("ucl", ESPN_UCL_2026, 36)])
def test_every_current_espn_name_mints_its_canonical_slug(league, teams, size):
    table = MODULE._CANONICAL_SLUGS[league]
    assert len(table) == size
    for name, short in teams:
        slug = MODULE.canonical_slug(name, league)
        assert slug in table, name
        assert MODULE.canonical_slug(short, league) == slug, short


@pytest.mark.parametrize("league,af_name,espn_name", [
    ("ucl", "Feyenoord", "Feyenoord Rotterdam"), ("ucl", "Viking", "Viking FK"), ("ucl", "Bayern München", "Bayern Munich"),
    ("ucl", "Slavia Praha", "Slavia Prague"), ("ucl", "LASK", "LASK Linz"), ("ucl", "FK Bodo/Glimt", "Bodo/Glimt"),
    ("ucl", "Inter", "Internazionale"), ("ucl", "Atletico Madrid", "Atlético Madrid"), ("ucl", "PSV", "PSV Eindhoven"),
    ("ucl", "Club Brugge KV", "Club Brugge"), ("ucl", "Sabah", "Sabah FK"), ("ucl", "RC Lens", "Lens"),
    ("epl", "Tottenham", "Tottenham Hotspur"), ("epl", "Brighton", "Brighton & Hove Albion"), ("epl", "Hull", "Hull City"),
    ("epl", "Nottingham Forest", "Nottingham Forest"), ("epl", "Bournemouth", "AFC Bournemouth"),
])
def test_api_football_spellings_mint_the_espn_slug(league, af_name, espn_name):
    assert MODULE.canonical_slug(af_name, league) == MODULE.canonical_slug(espn_name, league)


def test_a_team_off_the_table_is_warned_not_snapped():
    espn = {"events": [_espn_event("7", "Arsenal Tula", "Real Madrid", competition="champions-league", day="2026-12-08")]}
    data = run("build_events", league="ucl", date="2026-12-08", espn=espn)
    assert data["events"][0]["teams"][0]["team_urn"] == "urn:machina:sport:soccer:team:arsenal-tula:uefa"
    assert any("'Arsenal Tula' is not in the UEFA Champions League 2026/27 canonical team table" in w for w in data["warnings"])
    assert not any("Real Madrid" in w and "canonical team table" in w for w in data["warnings"])


def test_live_workflows_use_only_sports_skills():
    install = yaml.safe_load((ROOT / "_install.yml").read_text())
    assert install["setup"]["integrations"] == ["sports-skills"]
    for path in WORKFLOWS:
        workflow = load(path)
        assert set(workflow["context-variables"]) == {"debugger"}
        assert {task["connector"]["name"] for task in workflow["tasks"]} == {"league-intelligence", "sports-skills"}
        assert all("af" not in task.get("inputs", {}) for task in workflow["tasks"])
        assert "af_" not in path.read_text()
        if "event_urn" in workflow["inputs"]:
            assert workflow["tasks"][0]["inputs"]["daily_only"] == "True"


def test_daily_soccer_urn_needs_schedule_day():
    urn = "urn:machina:sport:soccer:event:arsenal-vs-everton:2026-league:eng"
    params = dict(league="epl", event_urn=urn, daily_only=True, require_team=True)
    missing = run("plan_request", **params)
    assert not missing["served"]
    assert missing["provenance"]["reason_code"] == "fixture_selector_required"
    plan = run("plan_request", date="2026-12-13", **params)
    assert plan["served"] and plan["season"] == "2026"


@pytest.mark.parametrize("league", ["epl", "ucl", "nfl", "nba"])
def test_only_the_served_season_is_answered(league):
    for season in ("", "2026", "2026-27", "2026/27"):
        plan = run("plan_request", league=league, season=season)
        assert plan["served"] and plan["season"] == "2026"
    plan = run("plan_request", league=league, season="2024")
    assert not plan["served"]
    assert plan["provenance"]["reason_code"] == "unsupported_parameter"
    assert "2024" in plan["warnings"][0]


def test_a_urn_from_another_season_is_refused():
    urn = "urn:machina:sport:soccer:event:arsenal-vs-everton:2025-league:eng"
    plan = run("plan_request", event_urn=urn, date="2026-12-13", daily_only=True, require_team=True)
    assert not plan["served"] and plan["provenance"]["reason_code"] == "unsupported_parameter"


@pytest.mark.parametrize("day,scope", [("2026-08-15", "2026-league"), ("2027-05-23", "2026-league"),
                                       ("2025-12-01", "20251201"), ("2027-08-14", "20270814")])
def test_an_epl_match_from_another_season_is_not_named_as_this_one(day, scope):
    urn = MODULE.event_urn(MODULE.LEAGUES["epl"], "Arsenal", "Everton", day)
    assert urn == f"urn:machina:sport:soccer:event:arsenal-vs-everton:{scope}:eng"
