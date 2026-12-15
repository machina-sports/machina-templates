# Fantasy round companion v1

Validate one observation against [the schema](../tools/iptc/fantasy.schema.json). This sidecar does not change the IPTC graph or attest a complete event. Use the existing rights gate on the companion and any linked event. Prototype rights never grant resale. Carry the strictest rights of all inputs, including projections.

The identity is competition, season starting year, round, athlete ID and scoring. Times are UTC epoch seconds except the existing compact event reference. NFL uses ESPN game kickoff and an ESPN athlete. FPL uses the gameweek deadline and element ID, even for double gameweeks. Omit unavailable chance and price rather than imputing zero. A missing injury listing means unknown.

Points are forecasts under the stated profile. Deduplicate sources, require as_of no later than observation and freeze forecasts before lock. A new status supersedes the previous status for this identity. Preserve prior snapshots for audit. Examples in tests/sports/fantasy-*.json are synthetic and cannot be sold.
