"""The reviewed-records producer runs the league workflows offline and never grants rights."""

import importlib.util
from datetime import date
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "build_league_reviewed_records",
    Path(__file__).resolve().parents[1] / "scripts/build_league_reviewed_records.py",
)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)

DAY = "2026-12-19"


def fake(module, command, **kwargs):
    if command == "get_daily_schedule" and kwargs["date"] == DAY:
        return {
            "events": [
                {
                    "id": "1",
                    "status": "scheduled",
                    "start_time": f"{DAY}T15:00Z",
                    "competition": {"id": "premier-league"},
                    "competitors": [
                        {"team": {"id": "10", "name": "Arsenal"}, "qualifier": "home"},
                        {"team": {"id": "20", "name": "Everton"}, "qualifier": "away"},
                    ],
                }
            ]
        }
    return {}


def build(connector=None):
    flows = MODULE.Workflows(connector or MODULE.load_connector(), fetch=fake)
    return MODULE.build(flows, ["epl"], date.fromisoformat(DAY), 2)


def test_one_fixture_yields_schedule_and_fixture_records_with_exact_selectors():
    records, skipped = build()
    by_op = {r["operation"]: r for r in records}
    assert set(by_op) >= {"get-schedule", "resolve"}
    assert by_op["get-schedule"]["query"] == {"league": "epl", "date": DAY}
    assert by_op["resolve"]["query"] == {
        "league": "epl",
        "team": "Arsenal",
        "opponent": "Everton",
        "date": DAY,
    }
    urn = by_op["resolve"]["data"]["event"]["event_urn"]
    assert by_op["get-schedule"]["data"]["events"][0]["event_urn"] == urn
    # no standings came back, so that record is skipped, not written empty
    assert {"operation": "get-standings", "query": {"league": "epl"}} in skipped


@pytest.mark.parametrize(
    ("allowed", "status"), [(True, "allowed"), (False, "not_allowed")]
)
def test_records_carry_only_workflow_fields_and_keep_the_source_rights_untouched(
    allowed, status
):
    # The connector owns the rights; the producer only repeats them, either way.
    connector = MODULE.load_connector()
    espn = connector.SOURCES["espn"]
    espn.update(commercial_use=allowed, commercial_use_status=status)
    records, _ = build(connector)
    assert records
    for record in records:
        assert set(record) == {"operation", "query", "data"}
        provenance = record["data"]["provenance"]
        assert provenance["status"] == "ok"
        assert provenance["commercial_use"] is allowed
        assert provenance["commercial_use_status"] == status
        assert provenance["sources"] == [espn]
