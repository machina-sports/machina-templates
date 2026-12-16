# Sports Intelligence on the World Cup pod

The existing World Cup template and deployment keep their names, selector, routes, six containers and database. The optional overlay adds the label `machina.gg/capability=sports-intelligence`. Only the normal worker image changes. It needs sports-skills 0.45.6 for the paper monitor, while the original worker has 0.37.2. The pinned image is the tested World Cup API image. The API and normal worker receive an immutable, read-only module bundle because the checkout scripts are outside the released wheel.

## Prepare offline

Run `python render.py /path/to/sports-skills /tmp/sports-intelligence` from this directory. Fetch the revision from sports-skills PR 382 into that checkout if needed. The renderer uses Git objects from the reviewed revision, ignores working tree edits and makes no cluster changes. Review modules.json and patch.json. The latter is a **strategic merge** patch, never a replacement deployment or JSON merge patch.

## Rollout sequence

1. Check the target namespace tenant-machina-drops, deployment tenant-machina-drops-world-cup-2-deployment and database world-cup-2. Confirm the API and worker have no other scripts directory at /usr/src/app/scripts and the pinned worker is compatible with current queues. Check available memory and disk. Record the deployment revision and prior capability label.
2. Create the immutable ConfigMap, then apply patch.json to the existing deployment with strategic merge. This rolls the shared pod. Check all six containers, original app selector and services, World Cup health, MCP and worker queues before continuing.
3. Run `python -m scripts.market_mongo indexes` in the normal worker with its existing Mongo environment. This touches only the sports_intelligence collection. Raw snapshots expire after 90 days. Event identities, latest markets, paper predictions, sourced resolutions and coverage are retained. Rankings are computed on demand. The existing World Cup document collection and its 30-day policy stay separate.
4. Install only the sports-intelligence connector, the two sports-intelligence workflows and the inactive sports-intelligence-monitor agent from the template. Run sports-intelligence-collect once. Check the coverage counts and inspect sports-intelligence-rankings with a league such as nba. Enable the agent only once the rehearsal passes. There are no new public API endpoints, model calls or billing operations.
5. Verify a full rotation after 15 distinct scheduled minute ticks. Inspect counts grouped by coverage status and last checked time, queue latency and collection growth. A listing may have no usable bid. Missing venues or unavailable fees cannot establish profitability. The signal and settlement operator formats are in scripts/market_watch.md in sports-skills.

For rollback disable the monitor, revert the deployment to the recorded revision and restore the previous metadata label. Check original services and queues again. Retain the Mongo collection and module bundle for recovery. No database rollback is needed.
