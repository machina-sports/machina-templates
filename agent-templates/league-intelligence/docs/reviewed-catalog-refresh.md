# Keeping the reviewed /leagues/v1 catalog fresh

The seller serves a record for 15 minutes after its `as_of`, so the catalog is a job,
not a file. `ops/league-catalog-refresh.yaml` holds it for `tenant-machina-drops/world-cup-2`.

## How it works

Every five minutes a CronJob runs `scripts/refresh_league_reviewed_catalog.py` in the
client-api image:

1. `scripts/build_league_reviewed_records.py` runs the five league workflows against
   sports-skills and yields `{operation, query, data}` records.
2. The seller's own importer, `core.sports.markets.reviewed_feed.refresh`, checks every
   record against the operator grants and the source and freshness gate.
3. The accepted file replaces the key `reviewed.json` of the ConfigMap
   `league-reviewed-catalog`. The client-api mounts it and re-reads it on each request;
   the kubelet delivers a new version within about a minute.

A run that fails publishes nothing and exits 2. The catalog then goes stale and the
routes answer "No verified result", unbilled. To stop selling at once, suspend the
CronJob and set the key back to `[]`.

One day of all four leagues was 77 records and about 280 kB for two days on 2026-12-18.
The job refuses to publish above 900 kB, because a ConfigMap holds 1 MiB.

## What has to exist before unsuspending

1. **A client-api image that accepts the sources.** The connector enables
   `sports-skills/espn` and `sports-skills/fpl` for `/leagues/v1`, but the importer in the
   job's image must accept them too. The digest currently in the manifest predates that
   and refuses every record: replace it with the digest the pod runs. `api-football`
   stays refused.
2. **Operator grants.** A Secret `league-catalog-grants` with `grants.json`: one entry per
   operation, league and exact sorted source list, each with `approval_ref` and
   `expires_at`. The job never writes it.
3. **The pod reads the new ConfigMap.** Mount `league-reviewed-catalog` (whole volume, no
   `subPath`, or updates never arrive) and point `SPORTS_REVIEWED_CATALOG` at its
   `reviewed.json`. This is pod configuration: it belongs in the project overlay of the
   core-api, not in a `kubectl patch`.
4. **`league-catalog-scripts`** created from the three files named in the manifest, and
   recreated whenever one of them changes.
