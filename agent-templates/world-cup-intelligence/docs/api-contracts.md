# World Cup Intelligence API Contracts

Public gateway routes should call only allowlisted workflows from this template. Do not expose raw workflow or connector execution.

All public routes are **read-only** market & match intelligence. Execution, betting placement, trading, and portfolio actions are out of scope.

## Identifiers

Every entity has a **canonical machina URN** minted deterministically from intrinsic attributes (stable across providers):

- event: `urn:machina:sport:soccer:event:{home-slug}-vs-{away-slug}:{YYYYMMDD}:wor`
- team: `urn:machina:sport:soccer:team:{name-slug}:{iso3}`
- player: `urn:machina:sport:soccer:player:{name-slug}:{YYYYMMDD-dob}:{iso3}`
- competition: `urn:machina:sport:soccer:competition:fifa-world-cup-2026:wor`
- venue: `urn:machina:sport:soccer:venue:{name-slug}:{iso3}` (omitted when the provider gives no venue)

`iso3` is the ISO-3166 alpha-3 country code (lowercased); the UK home nations use their FIFA codes (`eng`, `sco`, `wal`) since they have no ISO alpha-3. Players are minted only when a verified birth date exists (no placeholder date).

### Uniform `provider_ids`

Every doc (event, team, player, competition) carries a uniform `provider_ids` map: **one key per provider whose value is that provider's id for THIS object**.

- event: `{api_football: <fixture id>, sportradar: <sr:sport_event id>, opta: <match id>, entain: <fixture id>}`
- team: `{api_football, espn, opta, sportradar, entain}`
- player: `{api_football, espn, opta, sportradar}`
- competition: `{api_football, espn, sportradar, entain}`

No secondary ids (team/league/venue) live in `provider_ids` — those are resolved relationally (event `sport:competitors[].@id` → team crosswalk → that team's `provider_ids.api_football`; league via the competition). No internal `raw_provider` tag is exposed.

**Provider roles:** API-Football is the match-data source; sports-skills (ESPN) is fallback/enrichment; entain/sportradar/opta supply **ids only** (never their match data).

**Coverage note (provider-availability capped):** teams 100% on all 5 providers; events 100% on api_football/sportradar/opta/entain (ESPN event ids unavailable pre-tournament); players 100% api_football, ~92% espn, ~86% sportradar, ~27% opta (rises via the daily sync); no entain player ids exist.

**Alternate key:** reads accept the canonical `event_urn` OR `provider_event_id` (the API-Football fixture id, e.g. `1489417`, stored at `provider_ids.api_football`) — the latter is the stable, simple handle for clients. Markets are keyed by `{source}:{source_market_id}` (e.g. `polymarket:2415458`).

## Public (allowlisted) workflow set

**Identity & fixtures**
- `worldcup-resolve` — any provider id / URN → canonical entity + cross-provider ids
- `worldcup-get-schedule` — fixtures, filter by date/team/status
- `worldcup-get-event-context` — precomputed match context (event + any archived prematch research and sports context)
- `worldcup-get-iptc-event-context` — IPTC/semantic event shape
- `worldcup-get-standings` — archived final group tables
- `worldcup-get-squads` — preserves both observed fixture-team player pools and adds both complete 26-player teams from the final published FIFA registration snapshot, including source URL/page/hash/date and explicit lineup/eligibility/injury limitations
- `worldcup-get-injuries` — archived fixture-scoped injuries/suspensions; empty data remains explicitly incomplete unless source coverage proves otherwise
- `worldcup-get-player-performance-context` — archived player performance signals merged with persisted verified final FIFA player Power Ranking records by canonical player URN/name; caller-supplied official ranking overrides are ignored

**Market intelligence**
- `worldcup-search-markets` — market search (Kalshi + Polymarket, URN-linked)
- `worldcup-get-market-state` — current price + order-book depth + price history + trades (live)
- `worldcup-market-movers` — biggest price moves over a lookback window
- `worldcup-compare-market-sources` — cross-venue price comparison
- `worldcup-find-market-edges` — informational edge/arb candidates (AI); edge types `within_venue_book_sum`, `cross_venue_draw`, and (when forecasts exist) `model_vs_market`
- `worldcup-explain-market-move` — why a price moved, grounded (AI)
- `worldcup-generate-market-brief` — grounded market-intelligence brief (AI)
- `worldcup-fan-sentiment-context` — social/news pulse (AI, grok)

**Forecast & accuracy**
- `worldcup-get-match-forecast` — archived model-implied 1X2/O-U/scoreline probabilities (Dixon-Coles) for one event + a comparison with preserved market-cache evidence. Informational only.
- `worldcup-backtest-forecasts` — precomputed completed-tournament backtest over archived events, original forecasts, and verified regulation-time results. The v3 candidate has 98 eligible rows and six late exclusions; it performs no request-time audit recomputation or writes.

**Signals (decision support)**
- `worldcup-get-signal` — structured betting signal for one fixture (1X2). Fuses the model forecast
  with the best **line-shopped** Kalshi/Polymarket price per outcome → per-leg `model_prob`,
  `best_price`+`best_venue`, de-vigged `fair_market_prob`, `edge`/`edge_pct`/`edge_bps`,
  `ev_per_dollar`, `kelly_full` + `kelly_stake` (default **quarter-Kelly**; `kelly_fraction`
  overridable; `bankroll` → `stake_amount`), and `risk_flags`. Returns a `top_pick` (best +EV value
  leg, suppressed when flagged `edge_likely_model_noise`) + a plain `recommendation` string + `vig_pct`.
  `fair_market_prob` and `vig_pct` are `null` unless all three outcomes are priced.
  Unreliable/degenerate markets are excluded. Read-only **decision support** — recommends value + a
  suggested stake, never "guaranteed/lock". Set `include_reasoning:true` for a grounded rationale.
  Intended **STRATEGY tier** for the future metered gateway. Inputs: `{event_urn, min_edge_bps?:200,
  kelly_fraction?:0.25, bankroll?, fee_bps?:0, include_reasoning?:false}`.
  Each leg also carries `fair_decimal`/`fair_american` (model-implied odds) + `market_american`, a
  `confidence_tier` (high ≥12c / medium 6–12c / low; forced low when `edge_likely_model_noise`), and —
  when `fee_bps` is supplied — `effective_price`, `gross_edge`, and net-of-fee `edge`/`ev_per_dollar`/`kelly_*`.
  **Posterior (additive, `posterior v0`):** every price source is treated as *evidence* about the outcome and the
  model is one source among them. Per venue the implied probability of each 1X2 bucket is taken from the venue's
  own book (de-vigged by its book sum when it prices every bucket, raw otherwise) and fused with the model in a
  weighted log-odds pool (initial weights: bookmaker 1.0, model 0.8 — halved while `data_source != results` —,
  polymarket 0.6, kalshi 0.4, unknown venue 0.5; override with `source_weights{}` / `model_weight`). A venue whose
  logit sits within 0.05 of a heavier source is a *follower* and its weight is cut ×0.2. Each leg gains
  `posterior_prob` (normalized across the 1X2 buckets), `posterior_edge`/`posterior_edge_bps`/`posterior_ev_per_dollar`,
  `posterior_kelly_full`/`posterior_kelly_stake` (fractional Kelly × `kelly_shrink` = 1/(1+disagreement)),
  `effective_sources` (Σweights / heaviest weight), `disagreement` (std of source logits), `evidence[]`
  (`source`, `family`, `p`, `logit`, `weight`, `share`, `pull_pp`, `follower_of`) and `posterior_recommendation`
  ∈ `value | no_edge | abstain` with `abstain_reason` ∈ `high_uncertainty` (normalized entropy > `max_uncertainty`,
  default 0.95) | `single_source` (`effective_sources` < `min_effective_sources`, default 2) | `sources_disagree`
  (`disagreement_pp`, the spread of the sources in probability points at the posterior, exceeds the edge). The signal carries a `posterior` block (`weights`, `by_outcome`,
  `entropy_bits`, `uncertainty`, `effective_sources`, `abstain_reasons`, `top_pick`, `summary`). The legacy
  model-vs-price fields and `recommendation` are unchanged. Design: note "Bayes no OG Edge", fatia 1.

**Composite Skills** — live-oriented cards retain their normal cache/generation policy. The two completed-catalog skills below check the immutable archive first. Valid hits bypass generation even when `force_regen` is true; clean misses retain the legacy cache/generation path during canary migration.
- `worldcup-match-preview` (`event_urn`) — grounded preview; composes event + grounded news + optional model forecast + market snapshot. TTL 6h (FRESH).
- `worldcup-match-recap` (`event_urn`) — the original stored recap and generation provenance; retrospective copy retains its retrospective label and is never presented as matchday copy.
- `worldcup-player-spotlight` (`player_urn`, exact `player_id`, or conjunctive `player` + `team`) — the v3 candidate covers all 1,248 reconciled people observed across 1,249 provider IDs and 5,323 raw fixture observations. The two original editorial cards remain separately identified and preserved. Official birth dates are source-scoped to the FIFA registration snapshot; biographies, transfers, awards, and impact narratives are not invented.
- `worldcup-fan-pulse` (`query`/`event_urn`) — wraps `worldcup-fan-sentiment-context` (grok); caches the structured pulse. TTL 1h (HOT_SYNC).
- `worldcup-market-watch` (global) — composes movers + informational edges into a summary card. TTL ~20min (HOT_SYNC).

Original candidate docs remain in `worldcup:skill-<skill>`. Published completed-catalog responses live in `worldcup:final-archive`; public reads never update either store. The cron agent `worldcup-content-author` applies only to live-oriented cards outside the eleven-route completed catalog.

**Agents (conversational)** — `world-cup-intelligence-agent` (full read+market), `world-cup-market-analyst-agent` (market-focused). Activate before exposing.

## Final archive metadata

The following 11 workflows preserve their existing response fields and check `worldcup:final-archive` version `world-cup-2026-final-v2` first: `worldcup-resolve`, `worldcup-get-schedule`, `worldcup-get-event-context`, `worldcup-get-standings`, `worldcup-get-squads`, `worldcup-get-injuries`, `worldcup-get-player-performance-context`, `worldcup-get-match-forecast`, `worldcup-backtest-forecasts`, `worldcup-match-recap`, and `worldcup-player-spotlight`. Valid hits skip every legacy provider/model/write task. Clean misses run the original task graph; invalidated, malformed, ambiguous, or truncated lookups fail closed with `archive.status: error`. Archive version selection is server-owned and is not a public workflow input. During the connector-first deployment handoff, requests from still-installed v1 workflow definitions return a clean archive miss and continue through their legacy task graph.

The local `world-cup-2026-final-v3` candidate is additive and inactive. Its
builder and validators coexist with the active v2 contract; activation requires
an explicit reviewed import/readback and server-owned workflow version switch.
Every v3 response adds `coverage {status,reason,scope,mode,source_provenance,
population_count,eligible_count,included_count,excluded_count,
exclusion_reasons,unsupported_fields}`. The OpenAPI schemas describe the public
workflow response; the external HTTP gateway transport envelope is platform-owned
and is not implemented by this repository. Legacy responses with unrecorded
coverage use `null` counts, never synthetic zeros.

Every `archive` object contains:

```json
{
  "mode": "final_archive",
  "version": "world-cup-2026-final-v2",
  "status": "hit",
  "competition": "FIFA World Cup 2026",
  "competition_status": "completed",
  "live": false,
  "snapshot_as_of": "stored evidence timestamp or null",
  "capability_status": "endpoint-specific status",
  "provenance": ["sources actually represented in this response"],
  "missing_capabilities": [],
  "notes": []
}
```

Archive hits also carry `response_sha256`, `source_manifest_sha256`, and
`request_identity_sha256`. Published rows have no timed expiry. See
[archive-first-serving.md](archive-first-serving.md) for identity, invalidation,
and offline preparation rules.

`snapshot_as_of` never uses request time. It is taken from stored document evidence, a model `computed_at`, an audit cutoff, or a cached editorial `generated_at`; it is `null` when the source shape has no stored timestamp.

Capability semantics:

| Workflow | `capability_status` |
| --- | --- |
| resolve, schedule, standings | `complete` when their data collection exists; otherwise `unavailable` |
| squads | `complete` for the final published FIFA registration snapshot, with observed player pools and fixture-date eligibility/injury limitations kept separate |
| event context | `complete` with enrichment, `partial` when event truth exists without enrichment, otherwise `unavailable` |
| injuries | `partial` by default; `complete` only when the response explicitly carries `coverage_complete: true` |
| player performance | `complete` with provider statistics and a terminal official final state (`available`, `not_ranked`, or proven `not_eligible`); unresolved identity is `partial`; `pending` is reserved for a missing final snapshot |
| match forecast | `historical_model` when the stored model exists; otherwise `unavailable` |
| forecast backtest | `historical_aggregate` when the aggregate exists; otherwise `unavailable`. The archive object also exposes `sample_size` and `cutoff`. |
| match recap | `evergreen_editorial` for a published original archive card; its original `generated_at` is `snapshot_as_of` |
| player spotlight | `archived_editorial` for a published target-set card; its original `generated_at` is `snapshot_as_of` |

`missing_capabilities` records gaps without changing the existing endpoint payload. In particular, an empty injury list is not evidence of complete historical coverage, and a provisional player-performance score is not an official FIFA ranking.

## Internal/admin workflow set (cron-driven, not exposed)

- `worldcup-ingest-fixtures` — fetch fixtures + mint events + inline event crosswalk (cron `0 5 * * *`)
- `worldcup-sync-market-sources` — refresh market cache + entity links + hourly snapshots (cron `*/30 * * * *`)
- `worldcup-sync-player-crosswalk` — rebuild player crosswalk (cron `0 6 * * *`)
- `worldcup-sync-team-crosswalk`, `worldcup-sync-event-crosswalk`, `worldcup-sync-identity-crosswalk` — identity sync
- `worldcup-seed-fifa-ranking` — bootstrap FIFA-ranking seed prior (occasional; grounded)
- `worldcup-import-final-fifa-player-rankings` — deterministic, source-backed import of the completed 230-player FIFA leaderboard plus its validated snapshot manifest
- `worldcup-sync-model-forecasts` — precompute model forecasts for upcoming events (daily/cold)
- `worldcup-log-signals` — append-only CLV ledger writer: logs each value pick's entry price/model prob/edge (insert-only, keyed `{event_urn}:{outcome}`) so the closing line can be scored later (daily, after the forecast sync)
- `worldcup-refresh-prematch-enrichment` — grounded prematch research onto event docs
- `worldcup-health` — ops health check

The six `worldcup-backfill-*` names are installed read-only archive assessments,
not writers. Their bounded evidence contract, blocked capabilities, and approval
gate for any future mutation are documented in [archive-repair.md](archive-repair.md).

## Freshness tiers

- **Identity / fixtures** — synced docs; teams/events stable, players refresh daily (06:00 UTC).
- **Market cache** (`search-markets`) — refreshed every 30 min; responses carry a staleness warning past 15 min.
- **`get-market-state`** — live from the source (current price, order book, history, trades).
- **`market-movers`** — computed from the hourly `worldcup:market-snapshot` time series; needs ≥2 hourly buckets to show movement.
- **The eleven completed-catalog routes** — immutable `worldcup:final-archive` rows with explicit version/hash invalidation and no request-time expiry.
- **Stores added by this layer:** `worldcup:final-archive`, `worldcup:model-forecast` (`_id` = canonical event URN), `worldcup:forecast-audit` (`_id` = canonical event URN; `…:aggregate` singleton), `worldcup:fifa-ranking` (`_id` = team URN), `worldcup:final-fifa-player-power-ranking` (230 published final player records plus one source manifest), `worldcup:signal-ledger` (`_id` = `{event_urn}:{outcome}`; one row per logged value pick), `worldcup:clv-report` (`…:aggregate` singleton), `worldcup:calibration-sample` (`_id` = `{event_urn}:{outcome}:cal`; one row per 1X2 leg of every forecast with markets), `worldcup:calibration-report` (`…:aggregate` singleton; Brier per source + `weights_learned` read by `worldcup-get-signal`).

Identity aliases are migration-safe and deterministic: both `Czech Republic` and `Czechia` resolve to `urn:machina:sport:soccer:team:czechia:cze`. Forecast and audit builders deduplicate legacy/new alias documents by API-Football fixture id and emit the canonical Czechia event URN, preventing duplicate archive records without deleting legacy source documents.

## AI models

- Grounded search steps (`invoke_search`: prematch enrichment, brief context, move news) → **`gemini-3.1-flash-lite`** (fast; Google grounding carries factual quality).
- Reasoning/synthesis steps (`invoke_prompt`: brief synthesis, move explanation, edge analysis) → **`gemini-3.5-flash`**.
- Fan sentiment / live social (`grok` `post-responses`) → **`grok-4.3`**.
- **Completed-catalog forecast reads** (`worldcup-get-match-forecast`, `worldcup-backtest-forecasts`) are immutable archive reads with no request-time math or AI. Internal forecast sync and preparation remain separate operator paths.

## Connector and secret requirements

Warmed archive hits require only the document store and the local
`worldcup-market-intelligence` connector. The integrations below remain
requirements for clean-miss legacy execution and live/internal workflows.

- `api-football` connector + vault secret `TEMP_CONTEXT_VARIABLE_API_FOOTBALL_API_KEY` (fixtures, standings, fixture-scoped injuries, player stats). The completed-tournament squads endpoint reads persisted identities instead of current roster APIs.
- `sports-skills` connector (Kalshi/Polymarket/ESPN orchestration).
- `sportradar-soccer` + `TEMP_CONTEXT_VARIABLE_SPORTRADAR_SOCCER_V4_API_KEY`, `opta` (stats-perform) + `MACHINA_CONTEXT_VARIABLE_OPTA_OUTLET`/`_SECRET`, `bwin` + `TEMP_CONTEXT_VARIABLE_BWIN_ACCESS_ID`/`_TOKEN` — provider-id crosswalks only.
- `google-genai` + `TEMP_CONTEXT_VARIABLE_VERTEX_AI_CREDENTIAL` + `_VERTEX_AI_PROJECT_ID` (Gemini).
- `grok` + `MACHINA_CONTEXT_VARIABLE_GROK_API_KEY` (fan sentiment).

Secret lookup uses the literal name after `$` in a workflow's context-variables.

---

## `worldcup-resolve`

Resolve any provider id (api_football, sportradar, opta, entain, espn, transfermarkt) **or** a canonical machina URN to the entity it identifies (team / player / event / competition), with all cross-provider ids attached.

Request:

```json
{ "id": "sr:competitor:4748" }
```

Response:

```json
{
  "entity": {
    "_id": "urn:machina:sport:soccer:team:brazil:bra",
    "@type": ["sport:IdentityCrosswalk", "sport:Team"],
    "name": "Brazil",
    "country": "Brazil",
    "provider_ids": {"api_football": "6", "espn": "205", "opta": "ajab3...", "sportradar": "sr:competitor:4748", "entain": "234214"}
  },
  "entities": ["...all matches..."],
  "count": 1
}
```

Accepts: a machina URN (`urn:machina:…`), a fixture id (`1489389` → the event), any team/player provider id. Returns `entities: []` / `count: 0` when nothing matches. Searches both the identity-crosswalk (teams/players/competition) and the event store.

## Normalized WorldCupMarket shape

`worldcup-sync-market-sources` and `worldcup-search-markets` normalize Kalshi/Polymarket/Sports Skills records into this shape, then `link_market_entities` adds `competition_urn` / `related_team_urns` / `event_urn`.

```json
{
  "metadata": {"cache_id": "kalshi:KXWCGAME-26JUN19BRAHTI-BRA"},
  "id": "kalshi:KXWCGAME-26JUN19BRAHTI-BRA",
  "cache_id": "kalshi:KXWCGAME-26JUN19BRAHTI-BRA",
  "source": "kalshi",
  "source_market_id": "KXWCGAME-26JUN19BRAHTI-BRA",
  "source_event_id": "KXWCGAME-26JUN19BRAHTI",
  "title": "Brazil vs Haiti Winner?",
  "status": "open",
  "outcomes": [{"name": "Brazil", "price": 0.9, "source_outcome_id": "yes", "token_id": null}],
  "volume": 10818.56,
  "liquidity": null,
  "spread": null,
  "price_quality": "ok",
  "competition_urn": "urn:machina:sport:soccer:competition:fifa-world-cup-2026:wor",
  "related_team_urns": ["urn:machina:sport:soccer:team:brazil:bra", "urn:machina:sport:soccer:team:haiti:hti"],
  "event_urn": "urn:machina:sport:soccer:event:brazil-vs-haiti:20260620:wor",
  "fetched_at": "2026-06-06T15:17:27Z",
  "resolution_risk_notes": ["Read-only market intelligence. Verify provider resolution rules, fees, liquidity, and freshness before acting."]
}
```

**Market entity linking is implemented**: every cached market carries `competition_urn` (always the canonical WC competition), `related_team_urns` (team-name match against the crosswalk, with nation aliases), and `event_urn` for two-team markets matched to a fixture by team pair. Outright markets (winner/top-scorer/group) have ≤1 team and no `event_urn`.

`price_quality` is `ok` or `unreliable` — a binary market whose two sides don't sum to ~1.0 (thin/stale book, e.g. some illiquid outright series) is flagged `unreliable`; such markets are excluded from `worldcup-market-movers` and `worldcup-find-market-edges` and carry a price caveat. `worldcup-get-standings` returns the 12 real groups in `groups` (`group_count: 12`) and the WC best-third-placed table separately in `third_place_ranking`.

## `worldcup-search-markets`

Search same-pod cached markets first, then optionally fall back to live provider search.

Request: `{ "query": "Brazil", "source": "all", "status": "open", "limit": 20, "force_live": false }`

Response: `{ "markets": [WorldCupMarket], "count": 8, "sources": {...}, "warnings": [] }`

- `source` ∈ `all|polymarket|kalshi`. `force_live=true` bypasses cache preference.
- Records are filtered for World Cup/FIFA relevance.

## `worldcup-get-market-state`

Resolve a `market_id` to current state, order-book depth, price history, and trades (live).

Request: `{ "market_id": "kalshi:KXWCGAME-26JUN19BRAHTI-BRA", "include_book": true, "include_history": true, "history_hours": 24 }`

Response: `{ market_id, source, market, book {outcomes[{name,bids[],asks[],best_bid,best_ask,spread}]}, history [{ts,price,volume}], trades [], warnings [] }`

- `market_id` namespace = `kalshi:<ticker>` | `polymarket:<id>`.
- Kalshi asks implied from the opposite side's bids; depth needs `sports-skills >= 0.25.3`.
- Best bid/ask computed by sorting levels (provider ordering not trusted).

## `worldcup-market-movers`

Biggest price moves across cached markets over a lookback window, from the `worldcup:market-snapshot` hourly time series.

Request: `{ "window_hours": 24, "limit": 20 }`

Response: `{ "movers": [{cache_id, title, source, outcome, price_now, price_then, delta, abs_delta, since, volume, event_urn, related_team_urns}], "count": 20 }`

Ranked by absolute price move vs the earliest snapshot in the window. Needs ≥2 hourly snapshots to surface movement.

## `worldcup-get-match-forecast`

Serve the archived precomputed model forecast for one event plus a timing-qualified model-vs-market comparison.

Request: `{ "event_urn": "urn:…event:brazil-vs-haiti:20260620:wor", "include_reasoning": false, "min_gap_bps": 100 }`

Response: `{ forecast {...original stored fields}, forecast_integrity {classification,computed_at,kickoff,verified_pre_kickoff}, market_integrity {classification,snapshot_times,valid_for_edge_comparison}, model_vs_market {comparison_status,gaps[...]}, analysis?, warnings }`

- The forecast is a **Dixon-Coles** statistical estimate (deterministic, stdlib): power ranking (team form, min-max normalized) blended with a FIFA-ranking seed → expected goals → 1X2/O-U/scoreline probabilities. `data_source` ∈ `results|blend|seed`; pre-tournament it is `seed` with low `confidence` (`flags: ["bootstrap_seeded"]`).
- Probabilities and `model.computed_at` are preserved from `worldcup:model-forecast`. `verified_pre_kickoff` is true only when that timestamp parses and precedes the archived event `schema:startDate`.
- Market gaps are emitted only for cache records whose source timestamps all precede kickoff. Settled, late, missing, or unparseable market timing suppresses gap claims.
- **Informational only.** A gap is not a value/bet signal — fields are `gap`/`model_prob`/`market_price` (never stake/EV/Kelly). Missing forecast → empty `forecast` + a warning to run `worldcup-sync-model-forecasts`.


**`data_source` on an archived forecast (0.11.4).** The archived forecast is the model's *original pre-kickoff output*, preserved as computed — nothing is recomputed at request time. `seed` means no World Cup 2026 result existed yet for at least one side (every team's first match), so the Dixon-Coles model used the FIFA-ranking seed prior and `confidence` is 0.15; `blend` mixes tournament results with the seed prior (confidence rises with games played); `results` is fitted on tournament results only. A `seed` forecast is therefore the intended archived answer for a first-round fixture, not a placeholder — `archive.notes` repeats this explanation on every forecast hit, and the OpenAPI `ForecastResponse.forecast.data_source` enum documents it.

## `worldcup-backtest-forecasts` (accuracy track record)

For the completed World Cup, the endpoint serves the already computed, versioned aggregate without provider calls, document writes, or request-time audit recomputation. The v3 candidate recomputes the artifact offline from immutable evidence: 98 forecasts predate kickoff and have verified 90-minute results; six at/after-kickoff forecasts are excluded. AET/PEN fixtures use `event_context.result_details.regulation_time_score`; extra-time and shootout winners never determine the 1X2 result.

Response metadata includes `total_count`, `included_count`, `excluded_count`, `exclusion_reasons`, and `sources`, alongside `backtesting_report { brier_scores{avg_1x2, avg_over_2_5, baseline_random: 0.25, is_better_than_random}, accuracy{correct,total,accuracy_percent}, calibration{avg_calibration_error, curve[10 bins]}, sample_size_sufficient (≥50), recommendation }`.

Read the aggregate doc to surface the model's published accuracy. `sample_size_sufficient` gates over-reading early-tournament numbers.

## CLV (closing line value) — `worldcup-log-signals` + `worldcup-backtest-forecasts`

**Brier from day one (fatia 1):** each ledger row also stores `posterior_prob` / `posterior_edge_bps` /
`posterior_recommendation` / `effective_sources` / `posterior_version` next to `model_prob`. On settlement the
row gains the binary Brier of the pick for three probabilities — `brier_model`, `brier_posterior`,
`brier_market_entry` (the entry price read as a probability) — and `worldcup:clv-report:aggregate` carries their
means under `brier` (`posterior_beats_market` = posterior mean < market-entry mean). This is the measurement the
fatia-3 weight learning will consume.

The betting-native proof-of-skill: did a signal's entry price beat the market's **closing line**?
Two stages, both pure-stdlib:

1. **Log (entry)** — `worldcup-log-signals` recomputes signals for every forecast with markets and writes one
   `worldcup:signal-ledger` row per **value** pick (insert-only, `_id = {event_urn}:{outcome}` — `entry_price`
   is the first time we flagged value). Each row carries `entry_price`, `model_prob`, `edge_bps`,
   `confidence_tier`, `cache_id`/`outcome_name` (the source market for closing-line lookup), `fixture_id`, `kickoff`.
2. **Settle (closing)** — `worldcup-backtest-forecasts` finds, for each ledger row whose fixture is final, the
   **latest pre-kickoff** `worldcup:market-snapshot` for that market/outcome → `closing_price`, then
   `clv_cents = (closing − entry) × 100`, bucketed **CLV+** (>+0.5c) / **CLV=** (±0.5c) / **CLV−** (<−0.5c), and
   `won` from the actual 1X2 result. Already-settled rows carry forward (first-captured close preserved). Rows
   with no pre-kickoff snapshot stay `pending` (unmeasured).

The singleton `worldcup:clv-report:aggregate`:

`clv_report { sample_size, sample_size_sufficient (≥30/bucket), counts{clv_positive,clv_negative,clv_neutral,settled_total}, win_rates{clv_positive,clv_negative,gap_pp}, z_test{z,p_value, method:"two-proportion pooled Z-test"}, avg_clv_cents, clv_positive_rate, by_confidence_tier, recommendation }`

The Z-test compares CLV+ vs CLV− win rates — a model with real edge wins far more often when it also beat the
close. **Pre-tournament there are 0 settled signals** (the singleton reads `sample_size: 0` / insufficient); CLV
accrues from match 1 as the hourly snapshot series captures closing lines.

## `worldcup-find-market-edges`

Request: `{ "min_edge_bps": 100, "include_reasoning": true, "limit": 50 }`

Returns `edge_candidates[]` — `within_venue_book_sum` (Kalshi YES prices summing off 1.0) or `cross_venue_draw` (Kalshi tie vs Polymarket draw) — plus `analysis` (gemini-3.5-flash, with fee/liquidity/resolution caveats). Informational only.

## `worldcup-explain-market-move`

Request: `{ "market_id": "kalshi:…", "window_hours": 24, "min_move_bps": 200, "include_reasoning": true, "include_book": true }`

Returns `move` (`moved`, `net_move_bps`, `swing_bps`, `direction`, from/to price+ts) and, when moved, `belief` and `explanation`.

**`belief` (belief v0, OG Edge fatia 2)** — the deterministic investigator's verdict on *why* the price moved. Code decides, the model narrates: `explanation` is written from this block and must copy `top_cause`/`confidence` from it.

- `hypotheses[]`: the five catalog causes ranked by posterior `p` (sums to 1), each with `prior`, `label`, `implication` (what it means for a user holding an edge) and `next_check`.

  | cause | prior | implication |
  |---|---|---|
  | `news_or_injury` | 0.35 | the new price tends to be fair; an edge against it is suspect |
  | `liquidity_whale` | 0.25 | reversion likely; the edge is real but ephemeral |
  | `bookmaker_catchup` | 0.20 | no new information at the venue; look at the bookmaker |
  | `correlated_market` | 0.12 | the cause lives in a sibling market; check consistency |
  | `resolution_ambiguity` | 0.08 | contract risk, not football risk; abstain |

- `evidence[]`: the cheap signals that fired, as `signal=value` labels, with `evidence_detail[]` (`note`, `likelihood` row) and `unobserved[]` (signal + why it could not be read). Signals and how they are read:
  - `volume=spike|thin|normal` — leg hourly volume vs the pre-window median of the venue history (≥3× spike, ≤0.5× thin); when the venue history carries no volume, cached `liquidity` < 2000 reads as `thin`.
  - `orderbook=single_fill|many_fills|wide_spread|deep` — trades inside the leg (≤3 trades or one ≥60% of the contracts = `single_fill`), else the book (spread ≥ 0.05 = `wide_spread`, top-3 depth ≥ 1000 = `deep`). Needs `include_book` (default true).
  - `bookmaker=moved_first|moved_after|flat` — bookmaker-source rows in `worldcup:market-snapshot` for the same event: did a bookmaker line leave its baseline by ≥ `min_move_bps` before the venue leg started?
  - `sibling=moved|flat` — non-bookmaker snapshot rows for the same event or sharing a `related_team_urn` (champion, group, handicap).
  - `dispute=open|none` — dispute/resolution flags on the cached record or the live market.
  - `news=found|not_found` — only after the grounded web search ran; keyword read of the answer (injury, lineup, suspension, weather, …).
- `top` (`cause`, `p`), `confidence` (`high` ≥ 0.7, `medium` ≥ 0.5, `low`), `undecided` (top < 0.5), `entropy_bits`, `stance` (`price_likely_fair | reversion_likely | follow_bookmaker | check_sibling | abstain_contract_risk | insufficient_evidence | no_move`).
- `needs_web_search` / `web_search_reason` / `web_search_run` — the **value-of-information gate**: the grounded search (the only expensive evidence) runs only when, after the cheap evidence, the top cause is still below 0.5 or `news_or_injury` is still ≥ 0.25. When it runs, the belief is recomputed from scratch with `news=…` as one more row (same inputs → same belief; replayable).
- `summary`: one deterministic sentence (the fallback when `include_reasoning` is false); `caveat`: likelihoods are operator judgment (belief v0) pending calibration against resolved moves.

`explanation` (when `include_reasoning`): `summary`, `top_cause` (= `belief.top.cause`), `likely_drivers[]` (`driver`, `cause`, `kind` confirmed/speculative/noise), `confidence` (= `belief.top.p`), `evidence[]` (cited research when it ran), `disclaimer`.

## Competitions (OG Edge fatia 4) — `worldcup-get-competitions`

"Catalogs and weights are per competition; generalise the venue connectors and the forecast model per sport; the rest of the layer does not change." The connector carries a **competition registry** (`COMPETITIONS`): for each competition its slug, name, sport, forecast model, `knockout` flag, api-football league/season, competition URN and URN code, venue search terms and query, Kalshi sport key, and belief-catalog prior overrides. Registered today (soccer, Dixon-Coles): `world-cup-2026` (default, knockout), `brasileirao-2026` (league 71), `premier-league-2026` (league 39), `champions-league-2026` (league 2, knockout). Market terms for the non-World-Cup entries are seed values to tune against live venue payloads; per-fixture team queries do the heavy lifting.

Request: `{ "competition": "brasileirao-2026" }` (optional) → `competitions[]` (the registry), `default`, `resolved` (the anchors for the requested slug / league id / URN / code; unknown keys resolve to the default with a warning). Cost class **data (1)**.

**What `competition` changes downstream** — pass the slug to:

- `worldcup-ingest-fixtures`, `worldcup-sync-model-forecasts`, `worldcup-backtest-forecasts`: a `resolve-competition` task fills league/season/sr_season_id from the registry (explicit values still win); events are minted with the competition URN, name and URN code (`…:bra`, `…:wor`) and tagged `machina_competition_slug`; forecasts carry `competition`.
- `worldcup-sync-market-sources`: the venue search query, the Kalshi sport key and the relevance gate follow the competition; cached markets are tagged `competition`.
- `worldcup-get-signal` / `compute_signal`: `signal.posterior.competition` and `calibration_ref: /world-cup/v1/calibration?competition=<slug>`; the fusion weights come from the competition's own calibration report first, the aggregate second, the v0 priors otherwise.
- `worldcup-explain-market-move`: the belief catalog priors follow the competition (`belief.competition`, `belief.priors_source: competition | default`) — knockout competitions start `resolution_ambiguity` at 0.12 and `news_or_injury` at 0.31, because Reg-Time markets resolve on 90 minutes while the tie is decided later.
- `worldcup-log-signals` / `worldcup-backtest-forecasts`: calibration rows inherit the forecast's competition; the backtest publishes the aggregate report **and one report per competition** (`worldcup:calibration-report:<slug>`), each chaining its learned weights from its own previous report.
- **Regulation time:** CLV and calibration settle 1X2 legs on `score.fulltime` when present (`_final_results_by_fixture`), so a knockout tie decided in extra time or on penalties scores as the 90-minute result the markets and the model are about.

Activating a second competition in a pod is an operator decision for the live/internal workflows. The completed World Cup storefront remains pinned to its explicit archive version; exposing another competition requires a separately prepared archive contract and version. Other sports need a forecast model per sport (`model` in the registry); the fusion, belief and calibration layers are already sport-agnostic.

## `worldcup-get-calibration` (calibration v0, OG Edge fatia 3)

Request: `{ "venue": "kalshi", "competition": "world-cup-2026", "window_days": 90 }` — all optional (`window_days: 0` = all time). Cost class **data (1)**: arithmetic over the calibration sample, no model call.

**Why:** markets resolve, so the fusion weights need not stay operator priors. Every forecast with markets logs one `worldcup:calibration-sample` row per 1X2 leg — value pick or not, so the sample carries none of the value-pick selection bias of the CLV ledger — with each source's probability (`sources[]`: `source`, `family`, `p`, `weight`, `follower_of`), the posterior, the model and the best market price, and the `weights_used`. `worldcup-backtest-forecasts` settles the rows against the final score (`won`, `actual_outcome`) and publishes `worldcup:calibration-report:aggregate`; `worldcup-get-signal` reads that report's `weights_learned` into `compute_signal` (`signal.posterior.weights_source: "learned" | "default"`, `weights_updated_at`, `calibration_ref`).

Returns `calibration`:

- `n_resolved`, `n_pending`, `n_outside_window`, `sample_size_sufficient` (≥ 50), `competition`, `venue`, `window_days`, `cutoff`, `computed_at`.
- `brier` (fused posterior), `brier_market_baseline` (best market price at signal time), `brier_model`, `brier_uniform_baseline` (p = 1/3 on every leg), `log_loss`, `log_loss_market`, `calibration_error` (n-weighted |predicted − observed| over the bins), `posterior_beats_market`.
- `reliability[]` / `reliability_market[]`: `{bin: "0.5-0.6", predicted, observed, n}` per 0.1 bin of the posterior / the market price.
- `by_source{family}`: `n`, `brier`, `log_loss`, `base_rate`, `calibration_error`, `reliability[]`, `weight_in_use`, `weight_learned`, `sample_sufficient` (≥ 30 settled rows) for `model`, `bookmaker`, `polymarket`, `kalshi` (a family with several venues in one row is averaged per row). `venue_stats` mirrors `by_source[venue]` when `venue` is given (`warnings` when it has no rows).
- `weights_in_use`, `weights_learned`, `weights_updated[]`, `weights_updated_at`, `lambda`, `min_resolved`.

**Learning rule:** for each source with ≥ 30 settled rows, `w ← (1 − λ)·w + λ·(Brier_best / Brier_source)` with λ = 0.2, clipped to [0.1, 1.0] — the sharpest source drifts to 1.0, the others to their relative sharpness, sources without sample keep their weight. The exponential blend chains from the last report's `weights_learned`, so one noisy day cannot flip the weights. `summary` states the comparison in one sentence; `caveat` carries the version and its limits.

## `worldcup-generate-market-brief`

Request: `{ "event_urn": "urn:…event:brazil-vs-haiti:20260620:wor", "depth": "standard", "include_social_pulse": false }`

Returns `brief` (headline, summary, key_factors, market_snapshot, risks_and_uncertainties, watch_items) — grounded search (lite) + synthesis (flash).

## `worldcup-fan-sentiment-context`

Request: `{ "query": "Brazil World Cup", "lookback_hours": 48, "force_live": true }`

Returns `fan_sentiment` (home/away narratives, breaking_news, buzz_level, narrative_threads, overall_sentiment) + `citations[]`, via grok-4.3 live X/web search.

## `worldcup-get-player-performance-context`

Player-level context from an archived fixture-statistics response plus the persisted final FIFA Power Ranking record matched by canonical player URN or name. Official FIFA fields and Machina provisional signals are kept separate. Scale 0–10. A published official row is `available`; a resolved tournament player absent from the completed leaderboard is `not_ranked`; `not_eligible` requires trusted tournament-minute evidence loaded from the archived identity. Callers cannot supply that evidence, and fixture-only minutes never prove tournament ineligibility. Unresolved identity is `unmatched`; `pending` is used only when the completed snapshot manifest is unavailable. Caller-supplied `official_fifa_power_ranking` values are ignored by this public workflow; official fields come only from the published archive.

## Guardrails

- Never expose raw connector execution publicly.
- Never include betting/trading/order placement endpoints in the public allowlist.
- Do not use “guaranteed edge,” “guaranteed profit,” or “bet this” language.
- Return source, freshness, and resolution/liquidity caveats with market-intelligence outputs.

## Unserved responses and `reason_code` (0.11.4)

The eleven archived storefront workflows never fail loudly: when they cannot answer they return `workflow-status: skipped` and describe the gap in `archive.status` / `coverage.status` (`unavailable` or `error`). Since 0.11.4 every such response also carries a machine-readable `coverage.reason_code` (mirrored in `archive.reason_code`) and, for request-side causes, `coverage.accepted_fields` and `candidates`:

| `reason_code` | Meaning | Gateway HTTP |
|---|---|---|
| `fixture_selector_required` | No fixture identifier in the request (empty body). Pass `event_urn`, `provider_event_id`, `event` ("Brazil vs Morocco") or `team` (+`opponent`/`date`). | 400 |
| `fixture_ambiguous` | The selector matched several fixtures; `candidates` lists them — add `opponent`/`date` or pass one `event_urn`. | 400 |
| `fixture_not_found` | The selector matched no World Cup 2026 fixture. | 404 |
| `player_selector_required` / `player_ambiguous` / `player_not_found` | Same, for `player_urn` / `player_id` / `player` (+`team`). | 400 / 400 / 404 |
| `entity_selector_required` / `entity_ambiguous` / `entity_not_found` | Same, for `worldcup-resolve` `id`. | 400 / 400 / 404 |
| `unsupported_parameter` | A parameter variant outside the archive catalog (another `league`/`competition`, `include_reasoning=true`, …). | 400 |
| `archive_row_missing` | A valid selector for which the archive holds no row — our gap, retry later. | 503 |
| `archive_error` | Malformed / uncommitted / duplicated archive rows; nothing was served. | 502 |

Request-side codes set `archive.missing_capabilities` to `[]` — a request the caller can fix is not a missing capability of the archive. Only `archive_row_missing` / `archive_error` keep `["archived_response"]`. The upstream gateway service maps these to the HTTP codes above **before** any credit debit, and a non-2xx carries no ZeroClick `zc-usage`, so an unserved answer is never billed on either rail. Before 0.11.4 an empty body answered HTTP 200 with "No world-cup-2026-final-v3 archive row is available for …" and was charged (ZeroClick report, 2026-09-16).

Since 0.11.5 a `worldcup-resolve` `id` with no row in a closed archive is `entity_not_found` (404), not `archive_row_missing` (503): resolve loads rows by exact id, so a miss means no archived entity carries that id. Spec 1.5.1 also gives the `id` property a real `examples` value (`1489371`). A prober that fills strings from the schema kept sending `{"id": "example"}` and read the 503 as an origin failure (ZeroClick report, 2026-10-06).


## Transport envelope (spec 1.5.0)

Every public answer leaves the platform wrapped in the `SystemResponse` envelope of the upstream gateway service, and the ZeroClick storefront proxies it verbatim:

```json
{ "status": "success", "meta": { "code": 200 }, "data": { "archive": {}, "coverage": {}, "warnings": [], "...": "endpoint payload" } }
{ "status": "error",   "meta": { "code": 400 }, "data": {}, "error": { "code": 400, "type": "selector_required", "reason_code": "fixture_selector_required", "message": "...", "billed": false, "accepted_fields": [], "candidates": [], "archive": {}, "coverage": {} } }
```

Until spec 1.4.0 the OpenAPI 200 schemas and examples described only the inner `data` block, so a buyer who validated the raw body against the spec saw a mismatch (ZeroClick, 2026-09-22). Since 1.5.0 `docs/openapi.json` describes the wrapped body: each 200 schema is the envelope with the endpoint payload under `data` (`components.schemas.TransportMeta` for `meta`), every non-2xx references `components.schemas.GatewayError`, and the six endpoints from the ZeroClick report carry real 4xx bodies captured through the storefront as examples. `tests/test_worldcup_openapi_examples.py` validates every example against its schema, so the two must move together.
