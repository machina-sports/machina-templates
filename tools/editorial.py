"""Local, synthetic result desk. No publication, network access or charging."""

import argparse
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

from tools.iptc.canonical.ids import surrogate_resolver

FIXTURE = Path(__file__).parents[1] / "tests/sports/nba-feed-game.json"


def projected(game):
    return {"teams": [game[k]["name"] for k in ("home", "away")],
            "score": [game[k]["score"] for k in ("home", "away")],
            "machina_event": game["machina_event"], "status": game["status"]}


def draft(row):
    # The only cleared input for this rehearsal is the shared synthetic NBA game.
    game = json.loads(FIXTURE.read_text())
    expected = projected(game)
    if not isinstance(row, dict) or not isinstance(row.get("machina_event"), dict):
        raise ValueError("Expected an event object")
    ref = row["machina_event"]
    if (set(ref) != set(expected["machina_event"]) or not isinstance(ref["rights"], dict)
            or not isinstance(ref["observed_at"], str)):
        raise ValueError("Invalid event metadata")
    rights = ref["rights"]
    identity = surrogate_resolver(ref["provider_namespace"])("event", ref["provider_id"])
    if (identity != ref["event_id"] or row.get("teams") != expected["teams"]
            or row.get("status") != "closed" or rights.get("commercial_use") is not True
            or rights.get("prototype_only") is not False or rights.get("data_class") != "synthetic"
            or any(ref[k] != expected["machina_event"][k] for k in expected["machina_event"] if k != "observed_at")):
        raise ValueError("Unapproved identity, source or rights")
    when = datetime.fromisoformat(ref["observed_at"].replace("Z", "+00:00"))
    if not isinstance(row.get("score"), list) or len(row["score"]) != 2:
        raise ValueError("Expected two scores")
    home, away = row["score"]
    start = datetime.fromisoformat(game["start_time"].replace("Z", "+00:00"))
    if not when.tzinfo or when < start or home == away or any(type(n) is not int or n < 0 for n in (home, away)):
        raise ValueError("Invalid final")
    if when > datetime.now(timezone.utc) + timedelta(minutes=2):
        raise ValueError("Future observation")
    a, b = row["teams"]
    result = f"{a} {home}, {b} {away}"
    return {"headline": result, "summary": f"Final score: {result}.",
            "captions": [f"Final · {result}", f"{result} · Full time"],
            "evidence": {"event_id": identity, "observed_at": ref["observed_at"],
                         "fields": ["teams", "score", "status"]},
            "synthetic": True}


class Desk:
    """One synthetic event, one destination per tenant. Append revisions and retain prior decisions."""
    def __init__(self, db):
        self.db = db
        db.execute("""CREATE TABLE IF NOT EXISTS revisions(
            tenant TEXT, revision INTEGER, payload TEXT, accepted INTEGER DEFAULT 0,
            PRIMARY KEY(tenant, revision))""")

    def latest(self, tenant):
        return self.db.execute(
            "SELECT revision, payload, accepted FROM revisions WHERE tenant=? ORDER BY revision DESC LIMIT 1",
            (tenant,)).fetchone()

    def receive(self, tenant, revision, row):
        if type(revision) is not int or revision < 1 or not tenant:
            raise ValueError("Missing tenant or revision")
        payload = json.dumps(draft(row), sort_keys=True) if row is not None else None
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            previous = self.latest(tenant)
            if previous and revision <= previous[0]:
                if revision == previous[0] and payload != previous[1]:
                    raise ValueError("Conflicting revision")
                return
            # A withdrawal invalidates export, not the observation history.
            prior = self.db.execute(
                "SELECT payload FROM revisions WHERE tenant=? AND payload IS NOT NULL "
                "ORDER BY revision DESC LIMIT 1", (tenant,)).fetchone()
            if prior and payload:
                last = json.loads(prior[0])["evidence"]["observed_at"]
                if datetime.fromisoformat(last.replace("Z", "+00:00")) >= datetime.fromisoformat(
                        row["machina_event"]["observed_at"].replace("Z", "+00:00")):
                    raise ValueError("Non-advancing observation")
            self.db.execute("INSERT INTO revisions(tenant,revision,payload) VALUES(?,?,?)",
                            (tenant, revision, payload))

    def accept(self, tenant, revision):
        with self.db:
            updated = self.db.execute("""UPDATE revisions SET accepted=1
                WHERE tenant=? AND revision=? AND payload IS NOT NULL
                AND revision=(SELECT max(revision) FROM revisions WHERE tenant=?)""",
                                      (tenant, revision, tenant))
            if not updated.rowcount:
                raise ValueError("Superseded, missing or withdrawn")

    def review(self, tenant):
        rows = self.db.execute(
            "SELECT revision, payload, accepted FROM revisions WHERE tenant=? ORDER BY revision DESC LIMIT 2",
            (tenant,)).fetchall()
        if not rows:
            raise ValueError("No result to review")
        revision, payload, accepted = rows[0]
        previous = json.loads(rows[1][1]) if len(rows) > 1 and rows[1][1] else {}
        current = json.loads(payload) if payload else {}
        return {"revision": revision, "state": "withdrawn" if not payload else "accepted" if accepted else "needs_review",
                "changed_fields": [k for k in ("headline", "summary", "captions") if previous.get(k) != current.get(k)],
                "previous": previous, "current": current}

    def export(self, tenant):
        row = self.latest(tenant)
        return json.loads(row[1]) if row and row[2] and row[1] else None


def rehearsal(game, pair=None):
    first, second = pair or (projected(game), projected(game))
    if pair is None:
        second["score"] = [101, 100]
        second["machina_event"] = dict(game["machina_event"], observed_at="2026-03-01T23:06:00Z")
    if first["score"] == second["score"]:
        raise ValueError("Expected a score correction")
    with closing(sqlite3.connect(":memory:")) as db:
        desk = Desk(db)
        desk.receive("demo", 1, first)
        desk.accept("demo", 1)
        before = desk.export("demo")
        desk.receive("demo", 2, second)
        if desk.export("demo") is not None:
            raise RuntimeError("Stale export")
        notice = desk.review("demo")
        desk.accept("demo", 2)
        return {"input": first, "status": "accepted_correction", "accepted": before,
                "changed_fields": notice["changed_fields"], "review": "simulated",
                "corrected": desk.export("demo"), "charge_count": 0}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pair", nargs=2, type=Path)
    parser.add_argument("--db", type=Path, help="Persistent local synthetic rehearsal")
    parser.add_argument("--tenant", default="demo")
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--receive", type=Path)
    actions.add_argument("--withdraw", action="store_true")
    actions.add_argument("--accept", action="store_true")
    actions.add_argument("--export", action="store_true")
    parser.add_argument("--revision", type=int)
    args = parser.parse_args()
    if args.db:
        if args.pair:
            parser.error("--pair is only for the disposable rehearsal")
        if (args.receive or args.accept or args.withdraw) and not args.revision:
            parser.error("Specify the revision")
        with closing(sqlite3.connect(args.db)) as db:
            desk = Desk(db)
            if args.receive or args.withdraw:
                desk.receive(args.tenant, args.revision, json.loads(args.receive.read_text()) if args.receive else None)
            if args.accept:
                desk.accept(args.tenant, args.revision)
            result = desk.export(args.tenant) if args.export else desk.review(args.tenant)
            if result is None:
                parser.error("No accepted current copy")
    else:
        if args.receive or args.accept or args.withdraw or args.export or args.revision is not None:
            parser.error("Use --db for interactive review")
        inputs = [json.loads(p.read_text()) for p in args.pair] if args.pair else None
        result = rehearsal(json.loads(FIXTURE.read_text()), inputs)
    print(json.dumps(result, indent=2))
