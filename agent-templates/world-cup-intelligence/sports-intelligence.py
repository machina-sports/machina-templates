"""Internal scheduled worker. No caller-supplied destinations, quotes or settlement writes."""

from datetime import datetime, timezone


def _runtime():
    from pathlib import Path

    from celery.utils.imports import cwd_in_path
    from core.system.database import MongoDBConnection

    # Celery removes the temporary application path after loading -A core.
    if Path.cwd() != Path("/usr/src/app"):
        raise RuntimeError("Unexpected worker directory")
    with cwd_in_path():
        from scripts import market_mongo

    collection = MongoDBConnection().get_collection(market_mongo.COLLECTION)
    return market_mongo, collection


def collect_market_batch(request_data):
    monitor, collection = _runtime()
    ttl = collection.index_information().get("expire_snapshots_90d", {})
    if (
        ttl.get("expireAfterSeconds") != 90 * 86400
        or ttl.get("key") != [("created", 1)]
        or ttl.get("partialFilterExpression") != {"name": monitor.SNAPSHOT}
    ):
        raise RuntimeError("Install sports intelligence indexes before collection")
    counts = monitor.cycle(collection, datetime.now(timezone.utc))
    return {"status": True, "data": {"counts": counts}}


def paper_rankings(request_data):
    monitor, collection = _runtime()
    league = (request_data.get("params") or {}).get("league")
    rows = monitor.rankings(collection, league)
    return {
        "status": True,
        "data": {"league": league, "paper_only": True, "rows": rows},
    }
