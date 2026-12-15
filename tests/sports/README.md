# NBA reference contract

Run `python3 -m pip install -r requirements-iptc-validator.txt` and `scripts/verify-sdlc`.

The canonical example is nba-synthetic-envelope.json. For iOS, the bridge and video,
`machina_event` is the compact reference shown in nba-feed-game.json. Copy the
schema version, profile, canonical event URN, unique event provider namespace and
ID, provenance observation time and three rights fields verbatim from an eligible
envelope. The outer event_id remains the provider ID. Reject ambiguous IDs,
mismatched rights or restricted data on commercial surfaces.

These examples share identity only. The feed case simulates a separately cleared
synthetic source. The full example is prototype-only. A bounded start without
a graph supports schedule inspection only. Keep its declared interval and
do not manufacture a precise start or replay action.

## Review a synthetic final locally

Run `python3 -m tools.editorial` for a disposable rehearsal, or supply the two projected
JSON files from sports-skills with `--pair first.json corrected.json`. For a manual review
use a new local SQLite file. Each file is for the one synthetic NBA reference game.

```sh
python3 -m tools.editorial --db review.sqlite --receive first.json --revision 1
python3 -m tools.editorial --db review.sqlite --accept --revision 1
python3 -m tools.editorial --db review.sqlite --export
python3 -m tools.editorial --db review.sqlite --receive corrected.json --revision 2
python3 -m tools.editorial --db review.sqlite --accept --revision 2
python3 -m tools.editorial --db review.sqlite --withdraw --revision 3
```

Receiving a revision returns the review notice and changed fields. Export is local JSON
only and refuses a pending or withdrawn revision. A correction needs a newer observation
and approval. Tenant labels scope the local test rows, not access control. No CMS,
publishing credential, customer data or payment path is connected. The newsletter
generation workflow remains independent of this deterministic score-only draft.
