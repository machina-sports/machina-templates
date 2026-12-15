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
