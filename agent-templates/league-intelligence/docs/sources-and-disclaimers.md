# Sources and Disclaimers

League Intelligence serves EPL, UCL, NFL and NBA live (no archive, no document
cache). Every response carries `provenance`: the sources used and a response-level
`commercial_use`, always a boolean, true only when every source allows commercial
use and the answer carries data. `commercial_use_status` (`allowed`, `not_allowed`,
`unverified`, `no_data`) and `commercial_use_reason` say why.

## Source per league

| League | Identity basis | Schedule / resolve | Standings | Injuries |
|---|---|---|---|---|
| EPL (`epl`) | ESPN | ESPN | ESPN | FPL availability |
| UCL (`ucl`) | ESPN | ESPN | ESPN | unavailable |
| NFL (`nfl`) | ESPN | ESPN | ESPN | ESPN injury report |
| NBA (`nba`) | ESPN | ESPN | ESPN | ESPN injury report |

| Source | `commercial_use` / status | Basis |
|---|---|---|
| `sports-skills/espn` | true / `allowed` | Public ESPN data, enabled for `/leagues/v1` only |
| `sports-skills/fpl` | true / `allowed` | Public Fantasy Premier League availability feed, enabled for `/leagues/v1` only |

For these two sources, `allowed` is a setting of `/leagues/v1`, not a licence from the
provider. The sports-skills package marks both `commercial_use: false`, so other products
must not rely on this table.

The reviewed seller can separately ingest independently authored Machina records. Public records must retain their provenance.

Brasileirão is refused by name: the BR competition sync was disabled on
2026-10-19 because of the betting MP.

## Identity

- Event: `urn:machina:sport:<sport>:event:<home>-vs-<away>:<scope>:<league code>`, the
  World Cup Intelligence shape. Soccer scope is season + phase (`2026-league`,
  `2026-playoff`, `2026-r16`, `2026-qf`, `2026-sf`, `2026-final`): a home/away
  pairing happens once per phase, so the URN survives a postponement and a UCL
  knockout repeat of a league-phase pairing gets its own URN. The phase comes from
  the match date and the official UEFA 2026/27 calendar (league phase until the
  play-offs start on 16 Feb 2027, then play-off, R16, QF, SF, final), never from a
  provider's round text. A postponed match
  keeps its phase within its window. EPL is always `league`; an EPL match outside July 2026 to
  June 2027 falls back to the day. A UCL season with no
  calendar in the code falls back to the day. Pass a schedule date alongside season-scoped soccer URNs for daily lookups. The reviewed seller can match an already indexed URN directly.
- NFL/NBA repeat pairings, so their scope is the ESPN schedule day (US Eastern); a
  postponed NFL/NBA game gets a new URN.
- Competition URNs for EPL and UCL match the World Cup connector registry.
- Team: `urn:machina:sport:<sport>:team:<slug>:<league code>`. A club in both EPL and
  UCL gets two team URNs until a cross-competition team crosswalk exists.
- Team slugs are provider-independent: a per-league alias table maps provider
  spellings to one name ("Brighton" and "Brighton & Hove Albion" both mint
  `brighton-hove-albion`; NFL/NBA accept ESPN abbreviations). When two providers
  match the same team under different slugs, the response warns so the table can grow.
- EPL and UCL have a canonical team table for 2026-27 (the 20 and 36 ESPN names, read live
  on 2026-12-14). A shorter provider spelling snaps to the one entry it fits ("Feyenoord" ->
  `feyenoord-rotterdam`). A team outside the table keeps the slug of its provider name and
  the response warns that it may change with the provider; it is never snapped to a
  longer name. The tables need a refresh each season.
- A fixture that does not match across providers keeps only the ids it has, with a warning.

## Unserved answers

Ambiguous, not found (fixture, or a team missing from the table), not served
(Brasileirão, unknown league, a `season` other than the current one) and provider failures carry `provenance.reason_code`. The contract maps them to HTTP 400 / 404 /
503, never billed, as World Cup Intelligence does for `/world-cup/v1`. The gateway
has that mapping for `/world-cup/v1` only: `/leagues/v1` routes with it are a
precondition for any import.

## Known gaps

- Market links are not part of Match Context yet (`context_coverage.markets: unavailable`).
- An empty injury list means the feed listed nobody, not a fit squad.
- Lookup by provider id alone (without league + date) is not supported; there is no cache to search.

## Price (proposal, not active)

Nothing is priced in `openapi-import-source.json`. Proposal: $0.01 per call, service
`league-intelligence`, billed only when
`provenance.commercial_use` is true. ESPN and FPL are enabled for `/leagues/v1` only.

Required disclaimer:

> Informational sports market intelligence only. Not betting, trading, financial, or investment advice.

Every workflow returns it in `disclaimer`, the same text as World Cup Intelligence.
