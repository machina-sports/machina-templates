"""Tests for the worldcup-market-intelligence connector."""
import importlib.util
import os
from datetime import datetime, timedelta, timezone

# Load module with hyphenated filename using importlib
_parent_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_spec = importlib.util.spec_from_file_location(
    "worldcup_market_intelligence",
    os.path.join(_parent_dir, "worldcup-market-intelligence.py")
)
_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_module)

normalize_market_sources = _module.normalize_market_sources
filter_cached_markets = _module.filter_cached_markets
normalize_market_state = _module.normalize_market_state
normalize_standings = _module.normalize_standings
normalize_squads = _module.normalize_squads
normalize_injuries = _module.normalize_injuries
normalize_schedule = _module.normalize_schedule
resolve_player = _module.resolve_player
build_tournament_player_overview = _module.build_tournament_player_overview
normalize_identity_crosswalk = _module.normalize_identity_crosswalk
mint_event_identity = _module.mint_event_identity
merge_provider_entities = _module.merge_provider_entities
build_player_crosswalk = _module.build_player_crosswalk
build_event_crosswalk = _module.build_event_crosswalk
link_market_entities = _module.link_market_entities
build_market_snapshots = _module.build_market_snapshots
compute_market_movers = _module.compute_market_movers
compute_coverage_signals = _module.compute_coverage_signals
apply_live_status = _module.apply_live_status
finalize_stale_live_events = getattr(_module, "finalize_stale_live_events", None)
compute_power_ranking = _module.compute_power_ranking
compute_match_probabilities = _module.compute_match_probabilities
build_event_forecasts = _module.build_event_forecasts
compute_model_vs_market_edge = _module.compute_model_vs_market_edge
compute_forecast_audit = _module.compute_forecast_audit
detect_market_edges = _module.detect_market_edges
normalize_fifa_seed = _module.normalize_fifa_seed
select_prematch_fixtures = _module.select_prematch_fixtures
_match_team_urns = _module._match_team_urns
compute_signal = _module.compute_signal
build_signal_ledger_rows = _module.build_signal_ledger_rows
compute_clv = _module.compute_clv
compute_clv_report = _module.compute_clv_report
_result_outcome = _module._result_outcome
pair_cross_source = _module.pair_cross_source
compute_market_stability = _module.compute_market_stability


def _kalshi_record(**overrides):
    record = {
        "ticker": "KXWC-BRA",
        "title": "Will Brazil win the 2026 FIFA World Cup?",
        "status": "active",
        "yes_price": 22,
        "volume": 5000,
    }
    record.update(overrides)
    return record


def _poly_record(**overrides):
    record = {
        "id": "2415458",
        "question": "Will Belgium reach the Round of 16 at the 2026 FIFA World Cup?",
        "active": True,
        "outcomes": [{"name": "Yes", "price": 0.61}, {"name": "No", "price": 0.39}],
        "clob_token_ids": ["tok-yes", "tok-no"],
        "volume": "998.49",
    }
    record.update(overrides)
    return record


class TestNormalizeMarketSources:
    def test_empty_inputs(self):
        result = normalize_market_sources({"params": {}})
        assert result["status"] is True
        assert result["data"]["count"] == 0
        assert result["data"]["warnings"]

    def test_kalshi_cents_normalized_and_no_derived(self):
        result = normalize_market_sources(
            {"params": {"kalshi_markets": {"markets": [_kalshi_record()]}, "status": "all"}}
        )
        markets = result["data"]["markets"]
        assert len(markets) == 1
        outcomes = {o["name"]: o["price"] for o in markets[0]["outcomes"]}
        assert outcomes["Yes"] == 0.22
        assert outcomes["No"] == 0.78

    def test_polymarket_token_ids_aligned(self):
        result = normalize_market_sources(
            {"params": {"polymarket_markets": {"markets": [_poly_record()]}}}
        )
        markets = result["data"]["markets"]
        assert len(markets) == 1
        assert [o["token_id"] for o in markets[0]["outcomes"]] == ["tok-yes", "tok-no"]

    def test_polymarket_game_moneyline_passes_relevance_via_fifwc_slug(self):
        # Game markets are titled by team with no "World Cup" wording; the
        # fifwc-* slug is the only relevance signal (regression for U1).
        record = _poly_record(id="2735826", question="Will Mexico win on 2026-06-30?",
                              slug="fifwc-mex-ecu-2026-06-30-mex",
                              outcomes=[{"name": "Yes", "price": 0.435}, {"name": "No", "price": 0.565}],
                              clob_token_ids=["t-yes", "t-no"])
        result = normalize_market_sources({"params": {"polymarket_markets": {"markets": [record]}}})
        markets = result["data"]["markets"]
        assert len(markets) == 1 and markets[0]["source"] == "polymarket"
        assert markets[0]["title"] == "Will Mexico win on 2026-06-30?"

    def test_foreach_accumulated_polymarket_payloads(self):
        # The per-fixture sweep passes [bulk] + one {'markets': [...]} per
        # foreach iteration; records in every wrapper must be extracted.
        bulk = {"markets": [_poly_record()]}  # futures via "FIFA World Cup" wording
        sweep = {"markets": [_poly_record(id="2735826", question="Will Mexico win on 2026-06-30?",
                                          slug="fifwc-mex-ecu-2026-06-30-mex")]}
        result = normalize_market_sources({"params": {"polymarket_markets": [bulk, sweep]}})
        ids = {m["cache_id"] for m in result["data"]["markets"]}
        assert "polymarket:2735826" in ids and "polymarket:2415458" in ids

    def test_advance_market_tagged_by_round(self):
        # Per-nation 'reach round X' binaries carry no sportsMarketType; the
        # round is detected from the question/slug so pairing can bucket them.
        r16 = _poly_record(id="2415420", question="Will Mexico reach the Round of 16 at the 2026 FIFA World Cup?",
                           slug="will-mexico-reach-the-round-of-16-at-the-2026-fifa-world-cup")
        sf = _poly_record(id="9001", question="Will Brazil reach the Semifinals at the 2026 FIFA World Cup?",
                          slug="will-brazil-reach-the-semifinals")
        result = normalize_market_sources({"params": {"polymarket_markets": {"markets": [r16, sf]}}})
        by_id = {m["cache_id"]: m for m in result["data"]["markets"]}
        assert by_id["polymarket:2415420"]["market_type"] == "advance_r16"
        assert by_id["polymarket:9001"]["market_type"] == "advance_sf"

    def test_advance_round_qf_and_final_and_gating(self):
        qf = _poly_record(id="9002", question="Will France reach the Quarterfinals at the 2026 FIFA World Cup?",
                          slug="will-france-reach-the-quarterfinals")
        fin = _poly_record(id="9003", question="Will Spain reach the Final at the 2026 FIFA World Cup?",
                           slug="will-spain-reach-the-final")
        # A knockout moneyline that mentions a round but is NOT a "reach" market
        # must stay a moneyline (advance tag is gated on "reach").
        final_game = _poly_record(id="9004", question="Will Argentina win the Final on 2026-07-19?",
                                  slug="fifwc-arg-fra-2026-07-19-arg", sports_market_type="moneyline")
        result = normalize_market_sources({"params": {"polymarket_markets": {"markets": [qf, fin, final_game]}}})
        by_id = {m["cache_id"]: m for m in result["data"]["markets"]}
        assert by_id["polymarket:9002"]["market_type"] == "advance_qf"
        assert by_id["polymarket:9003"]["market_type"] == "advance_final"
        assert by_id["polymarket:9004"]["market_type"] == "moneyline"

    def test_moneyline_market_type_preserved_over_advance(self):
        # A plain game moneyline keeps its provider market type (no false advance tag).
        ml = _poly_record(id="2735826", question="Will Mexico win on 2026-06-30?",
                          slug="fifwc-mex-ecu-2026-06-30-mex", sports_market_type="moneyline")
        result = normalize_market_sources({"params": {"polymarket_markets": {"markets": [ml]}}})
        assert result["data"]["markets"][0]["market_type"] == "moneyline"

    def test_warns_when_one_venue_returns_no_records(self):
        # Kalshi-only sync -> warn that cross-source pairing is unavailable.
        result = normalize_market_sources(
            {"params": {"kalshi_markets": {"markets": [_kalshi_record()]}, "status": "all"}})
        assert any("Polymarket returned no records" in w for w in result["data"]["warnings"])

    def test_metadata_is_upsert_key(self):
        result = normalize_market_sources(
            {"params": {"polymarket_markets": {"markets": [_poly_record()]}}}
        )
        market = result["data"]["markets"][0]
        assert market["id"] == market["cache_id"] == "polymarket:2415458"
        # Document-store bulk-update upserts on {metadata, name}; without a
        # unique per-item metadata every market collapses into one document.
        assert market["metadata"] == {"cache_id": "polymarket:2415458"}

    def test_search_entity_payload_shape(self):
        payload = {"kalshi": [_kalshi_record()], "polymarket": [_poly_record()], "total_results": 2}
        result = normalize_market_sources({"params": {"sports_skills_markets": payload}})
        sources = {m["source"] for m in result["data"]["markets"]}
        assert sources == {"kalshi", "polymarket"}

    def test_placeholder_wide_spread_book_flagged_unreliable(self):
        # Just-listed props quote 0.50/0.50 (sums to 1.0 -> passes the binary
        # check) with a ~0.96 spread — meaningless midpoint, must be flagged.
        record = _poly_record(outcomes=[{"name": "Yes", "price": 0.5}, {"name": "No", "price": 0.5}],
                              spread=0.96, volume=0)
        result = normalize_market_sources({"params": {"polymarket_markets": {"markets": [record]}}})
        assert result["data"]["markets"][0]["price_quality"] == "unreliable"
        # A normal tight book stays ok.
        tight = _poly_record(spread=0.01)
        result2 = normalize_market_sources({"params": {"polymarket_markets": {"markets": [tight]}}})
        assert result2["data"]["markets"][0]["price_quality"] == "ok"

    def test_foreach_accumulated_kalshi_payloads(self):
        # The sync workflow's per-fixture sweep passes a LIST of payload
        # wrappers ([bulk] + one {'markets': [...]} per foreach iteration);
        # records inside every wrapper must be extracted and deduped by ticker.
        bulk = {"markets": [_kalshi_record()]}
        sweep1 = {"markets": [_kalshi_record(ticker="KXWCGAME-26JUN13BRAMAR-BRA",
                                             title="Brazil vs Morocco Winner?",
                                             yes_price=58, volume=157878)]}
        sweep2 = {"markets": [_kalshi_record()]}  # duplicate of bulk record
        result = normalize_market_sources(
            {"params": {"kalshi_markets": [bulk, sweep1, sweep2], "status": "all"}}
        )
        ids = sorted(m["cache_id"] for m in result["data"]["markets"])
        assert ids == ["kalshi:KXWC-BRA", "kalshi:KXWCGAME-26JUN13BRAMAR-BRA"]

    def test_dedup_same_market_across_payloads(self):
        result = normalize_market_sources(
            {
                "params": {
                    "sports_skills_markets": {"polymarket": [_poly_record()]},
                    "polymarket_markets": {"markets": [_poly_record()]},
                }
            }
        )
        assert result["data"]["count"] == 1

    def test_non_numeric_volume_does_not_crash_sort(self):
        records = [
            _poly_record(id="a", volume={"total": 1}),
            _poly_record(id="b", volume="not-a-number"),
            _poly_record(id="c", volume="50.5"),
        ]
        result = normalize_market_sources({"params": {"polymarket_markets": {"markets": records}}})
        assert result["data"]["count"] == 3
        # Numeric volume sorts first; non-numeric coerces to 0.0.
        assert result["data"]["markets"][0]["cache_id"] == "polymarket:c"

    def test_query_with_specific_token_filters(self):
        records = [_kalshi_record(), _kalshi_record(ticker="KXWC-ARG", title="Will Argentina win the 2026 FIFA World Cup?")]
        result = normalize_market_sources(
            {"params": {"kalshi_markets": {"markets": records}, "query": "Brazil", "status": "all"}}
        )
        titles = [m["title"] for m in result["data"]["markets"]]
        assert titles == ["Will Brazil win the 2026 FIFA World Cup?"]

    def test_generic_query_keeps_all_world_cup_markets(self):
        records = [_kalshi_record(), _kalshi_record(ticker="KXWC-ARG", title="Will Argentina win the 2026 FIFA World Cup?")]
        result = normalize_market_sources(
            {"params": {"kalshi_markets": {"markets": records}, "query": "FIFA World Cup 2026", "status": "all"}}
        )
        assert result["data"]["count"] == 2

    def test_non_world_cup_market_filtered_out(self):
        records = [_kalshi_record(ticker="NBA-LAL", title="Will the Lakers win the NBA Finals?")]
        result = normalize_market_sources({"params": {"kalshi_markets": {"markets": records}, "status": "all"}})
        assert result["data"]["count"] == 0

    def test_status_open_filter(self):
        records = [_kalshi_record(), _kalshi_record(ticker="KXWC-X", status="settled")]
        result = normalize_market_sources({"params": {"kalshi_markets": {"markets": records}, "status": "open"}})
        assert result["data"]["count"] == 1
        assert result["data"]["markets"][0]["status"] == "open"

    def test_kalshi_dollar_fields_and_series_ticker_relevance(self):
        # Real KXWCGAME shape: dollar-string prices, no World Cup wording in
        # the title — the series ticker is the relevance signal.
        record = {
            "ticker": "KXWCGAME-26JUN27CODUZB-UZB",
            "event_ticker": "KXWCGAME-26JUN27CODUZB",
            "title": "Congo DR vs Uzbekistan Winner?",
            "yes_sub_title": "Uzbekistan",
            "no_sub_title": "Uzbekistan",
            "status": "active",
            "yes_bid_dollars": "0.29",
            "no_bid_dollars": "0.67",
            "volume_fp": "357.97",
            "liquidity_dollars": "0.0000",
        }
        result = normalize_market_sources({"params": {"kalshi_markets": {"markets": [record]}}})
        assert result["data"]["count"] == 1
        market = result["data"]["markets"][0]
        outcomes = {o["name"]: o["price"] for o in market["outcomes"]}
        assert outcomes == {"Uzbekistan": 0.29, "No": 0.67}
        assert market["volume"] == "357.97"


class TestFilterCachedMarkets:
    def _cached(self, fetched_at, **overrides):
        market = {
            "id": "kalshi:KXWC-BRA",
            "cache_id": "kalshi:KXWC-BRA",
            "source": "kalshi",
            "title": "Will Brazil win the 2026 FIFA World Cup?",
            "status": "open",
            "volume": 100,
            "fetched_at": fetched_at,
        }
        market.update(overrides)
        return market

    def test_limit_clamped_to_500(self):
        # 500, not 250: the full tournament book exceeds 250 and the volume
        # sort was silently dropping the thin tail (near-term draw legs).
        now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        cached = [self._cached(now, id=f"kalshi:{i}", cache_id=f"kalshi:{i}") for i in range(600)]
        result = filter_cached_markets({"params": {"cached_markets": cached, "limit": 9999}})
        assert result["data"]["count"] == 500

    def test_fresh_cache_has_no_staleness_warning(self):
        now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        result = filter_cached_markets({"params": {"cached_markets": [self._cached(now)]}})
        assert result["data"]["warnings"] == []

    def test_stale_cache_warns(self):
        old = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat().replace("+00:00", "Z")
        result = filter_cached_markets({"params": {"cached_markets": [self._cached(old)]}})
        assert any("minutes old" in w for w in result["data"]["warnings"])

    def test_missing_fetched_at_warns_unknown_freshness(self):
        result = filter_cached_markets({"params": {"cached_markets": [self._cached("")]}})
        assert any("freshness unknown" in w for w in result["data"]["warnings"])

    def test_no_match_warning(self):
        result = filter_cached_markets({"params": {"cached_markets": [], "query": "Brazil"}})
        assert result["data"]["count"] == 0
        assert result["data"]["warnings"]


class TestNormalizeMarketState:
    def test_kalshi_state_full(self):
        # Shapes captured live from Kalshi (KXWCGAME-26JUN16FRASEN-FRA).
        result = normalize_market_state({"params": {
            "market_id": "kalshi:KXWCGAME-26JUN16FRASEN-FRA",
            "cached": {"cache_id": "kalshi:KXWCGAME-26JUN16FRASEN-FRA", "source": "kalshi", "title": "France vs Senegal Winner?"},
            "kalshi_market": {
                "ticker": "KXWCGAME-26JUN16FRASEN-FRA",
                "title": "France vs Senegal Winner?",
                "yes_sub_title": "France",
                "status": "active",
                "yes_bid_dollars": "0.6900",
                "no_bid_dollars": "0.2900",
                "volume_fp": "12988.99",
            },
            "kalshi_book": {"ticker": "KXWCGAME-26JUN16FRASEN-FRA", "orderbook": {
                "yes_dollars": [["0.0100", "100.00"], ["0.6900", "568.15"]],
                "no_dollars": [["0.0200", "50.00"], ["0.2900", "300.00"]],
            }},
            "kalshi_candles": {"candlesticks": [
                {"end_period_ts": 1780545600, "price": {"close_dollars": "0.7000"}, "volume_fp": "140.72"},
                {"end_period_ts": 1780549200, "price": {"close_dollars": "0.6900"}, "volume_fp": "10.00"},
            ]},
            "kalshi_trades": {"trades": [{"taker_side": "yes", "count_fp": "5"}]},
        }})
        d = result["data"]
        assert d["source"] == "kalshi"
        assert d["market"]["outcomes"][0]["name"] == "France"
        yes_book = d["book"]["outcomes"][0]
        # Best bid is the HIGHEST yes bid, not the first level.
        assert yes_book["best_bid"] == 0.69
        # Yes asks implied from no bids: 1 - 0.29 = 0.71 best.
        assert yes_book["best_ask"] == 0.71
        assert yes_book["spread"] == 0.02
        assert [h["price"] for h in d["history"]] == [0.7, 0.69]
        assert d["trades"] and d["warnings"] == []

    def test_state_refresh_preserves_entity_links(self):
        # The live re-normalization can't know entity links — they must be
        # carried forward from the cached record, or a state read unlinks the
        # market from its fixture and get-signal loses the leg.
        result = normalize_market_state({"params": {
            "market_id": "kalshi:KXWCGAME-26JUN13BRAMAR-MAR",
            "cached": {
                "cache_id": "kalshi:KXWCGAME-26JUN13BRAMAR-MAR", "source": "kalshi",
                "event_urn": "urn:machina:sport:soccer:event:brazil-vs-morocco:20260613:wor",
                "related_team_urns": ["urn:t:bra", "urn:t:mar"],
                "competition_urn": "urn:c:wc2026",
            },
            "kalshi_market": {
                "ticker": "KXWCGAME-26JUN13BRAMAR-MAR", "title": "Brazil vs Morocco Winner?",
                "yes_sub_title": "Morocco", "status": "active",
                "yes_bid_dollars": "0.1700", "no_bid_dollars": "0.8200",
            },
        }})
        m = result["data"]["market"]
        assert m["event_urn"] == "urn:machina:sport:soccer:event:brazil-vs-morocco:20260613:wor"
        assert m["related_team_urns"] == ["urn:t:bra", "urn:t:mar"]
        assert m["competition_urn"] == "urn:c:wc2026"
        # And the refreshed price still comes from the live record.
        assert m["outcomes"][0]["price"] == 0.17

    def test_polymarket_state_full(self):
        # Shapes captured live from Polymarket (Belgium R16, token 7804...).
        result = normalize_market_state({"params": {
            "market_id": "polymarket:2415458",
            "cached": {
                "cache_id": "polymarket:2415458", "source": "polymarket",
                "title": "Will Belgium reach the Round of 16?",
                "outcomes": [
                    {"name": "Yes", "token_id": "tok-yes"},
                    {"name": "No", "token_id": "tok-no"},
                ],
            },
            "poly_books": [{
                "token_id": "tok-yes",
                # CLOB returns bids ascending / asks descending — worst first.
                "bids": [{"price": 0.01, "size": 100.0}, {"price": 0.60, "size": 200.0}],
                "asks": [{"price": 0.99, "size": 300.0}, {"price": 0.62, "size": 50.0}],
            }],
            "poly_history": {"history": [{"t": 1780547104, "p": 0.605}]},
            "poly_last_trade": {"token_id": "tok-yes", "price": 0.62, "side": "BUY"},
        }})
        d = result["data"]
        book = d["book"]["outcomes"][0]
        assert book["name"] == "Yes"
        # Correct best levels despite provider ordering.
        assert book["best_bid"] == 0.60
        assert book["best_ask"] == 0.62
        assert d["history"][0] == {"ts": 1780547104, "price": 0.605, "volume": None}
        assert d["last_trade"]["price"] == 0.62

    def test_unknown_source_rejected(self):
        result = normalize_market_state({"params": {"market_id": "bovada:123"}})
        assert result["status"] is False

    def test_missing_everything_warns(self):
        result = normalize_market_state({"params": {"market_id": "kalshi:KXNOPE-1"}})
        d = result["data"]
        assert d["market"] == {}
        assert len(d["warnings"]) == 3


detect_market_edges = _module.detect_market_edges
detect_price_move = _module.detect_price_move
explain_move_belief = _module.explain_move_belief
settle_calibration_rows = _module.settle_calibration_rows
compute_calibration = _module.compute_calibration


def _leg(cache_id, event_id, name, price):
    return {
        "cache_id": cache_id, "source": "kalshi", "source_event_id": event_id,
        "title": "Game", "outcomes": [{"name": name, "price": price}],
    }


class TestDetectMarketEdges:
    def test_within_venue_book_sum_underround(self):
        # Three-way book summing to 0.97 → 300 bps "buy all no" lock.
        cached = [
            _leg("kalshi:G-A", "G", "Colombia", 0.66),
            _leg("kalshi:G-B", "G", "Congo DR", 0.10),
            _leg("kalshi:G-TIE", "G", "Tie", 0.21),
        ]
        r = detect_market_edges({"params": {"cached_markets": cached, "min_edge_bps": 50}})
        cands = r["data"]["edge_candidates"]
        assert len(cands) == 1
        assert cands[0]["candidate_type"] == "within_venue_book_sum"
        assert cands[0]["book_sum"] == 0.97
        assert cands[0]["edge_bps"] == 300
        assert cands[0]["direction"] == "buy_all_no"

    def test_cross_venue_moneyline_from_event_urn(self):
        # Both venues priced for one game, paired on event_urn (no match_markets).
        EV = "urn:machina:sport:soccer:event:mexico-vs-ecuador:20260701:wor"
        rel = ["urn:machina:sport:soccer:team:mexico:mex", "urn:machina:sport:soccer:team:ecuador:ecu"]

        def k(cid, name, price):
            return {"cache_id": cid, "source": "kalshi", "title": "Mexico vs Ecuador Winner?",
                    "event_urn": EV, "related_team_urns": rel, "price_quality": "ok",
                    "outcomes": [{"name": name, "price": price}, {"name": "No", "price": round(1 - price, 2)}]}

        def p(cid, title, price):
            return {"cache_id": cid, "source": "polymarket", "title": title,
                    "event_urn": EV, "related_team_urns": rel, "price_quality": "ok",
                    "outcomes": [{"name": "Yes", "price": price}, {"name": "No", "price": round(1 - price, 2)}]}

        cached = [
            k("kalshi:MEX", "Reg Time: Mexico", 0.50), k("kalshi:ECU", "Reg Time: Ecuador", 0.30),
            k("kalshi:TIE", "Tie", 0.20),
            p("polymarket:mex", "Will Mexico win on 2026-06-30?", 0.55),
            p("polymarket:ecu", "Will Ecuador win on 2026-06-30?", 0.25),
            p("polymarket:draw", "Will Mexico vs. Ecuador end in a draw?", 0.20),
        ]
        r = detect_market_edges({"params": {"cached_markets": cached, "min_edge_bps": 50}})
        cv = [c for c in r["data"]["edge_candidates"] if c["candidate_type"] == "cross_venue_moneyline"]
        mex = next(c for c in cv if c["outcome"] == "mexico")
        assert mex["edge_bps"] == 500
        assert mex["cheaper_venue"] == "kalshi"
        assert mex["kalshi_price"] == 0.50 and mex["polymarket_price"] == 0.55

    def test_efficient_book_no_edge(self):
        cached = [
            _leg("kalshi:G-A", "G", "A", 0.50),
            _leg("kalshi:G-B", "G", "B", 0.48),
            _leg("kalshi:G-TIE", "G", "Tie", 0.03),
        ]  # sum 1.01 → 100 bps
        r = detect_market_edges({"params": {"cached_markets": cached, "min_edge_bps": 150}})
        assert r["data"]["count"] == 0

    def test_group_qualify_market_not_flagged(self):
        # "Top 2 advance" group markets sum to ~2.0 by design (no draw leg) —
        # must NOT be reported as a book-sum edge.
        cached = [
            _leg("kalshi:Q-MAR", "Q", "Morocco", 0.84),
            _leg("kalshi:Q-BRA", "Q", "Brazil", 0.98),
            _leg("kalshi:Q-SCO", "Q", "Scotland", 0.73),
            _leg("kalshi:Q-HAI", "Q", "Haiti", 0.13),
        ]
        r = detect_market_edges({"params": {"cached_markets": cached, "min_edge_bps": 50}})
        assert r["data"]["count"] == 0

    def test_cross_venue_draw(self):
        cached = [_leg("kalshi:KXWCGAME-26JUN27JORARG-TIE", "KXWCGAME-26JUN27JORARG", "Tie", 0.28)]
        matches = [{
            "title": "Jordan vs. Argentina", "match_method": "code",
            "kalshi": {"market_tickers": ["KXWCGAME-26JUN27JORARG-JOR", "KXWCGAME-26JUN27JORARG-TIE"]},
            "polymarket": {"markets": [
                {"question": "Will Jordan vs. Argentina end in a draw?",
                 "outcomes": [{"name": "Yes", "price": 0.125}, {"name": "No", "price": 0.875}]},
            ]},
        }]
        r = detect_market_edges({"params": {"cached_markets": cached, "matches": matches, "min_edge_bps": 50}})
        cross = [c for c in r["data"]["edge_candidates"] if c["candidate_type"] == "cross_venue_draw"]
        assert len(cross) == 1
        assert cross[0]["kalshi_tie_price"] == 0.28
        assert cross[0]["polymarket_draw_price"] == 0.125
        assert cross[0]["edge_bps"] == 1550
        assert cross[0]["cheaper_venue"] == "polymarket"

    def test_empty_warns(self):
        r = detect_market_edges({"params": {}})
        assert r["data"]["count"] == 0
        assert any("sync" in w for w in r["data"]["warnings"])


class TestDetectPriceMove:
    def test_detects_net_move(self):
        hist = [{"ts": 1, "price": 0.50}, {"ts": 2, "price": 0.55}, {"ts": 3, "price": 0.62}]
        r = detect_price_move({"params": {"history": hist, "min_move_bps": 200}})
        d = r["data"]
        assert d["moved"] is True
        assert d["net_move_bps"] == 1200
        assert d["direction"] == "up"
        assert d["from_price"] == 0.50 and d["to_price"] == 0.62

    def test_swing_within_flat_net(self):
        # Net flat, but a real intraday swing should still register.
        hist = [{"timestamp": 1, "p": 0.50}, {"timestamp": 2, "p": 0.40}, {"timestamp": 3, "p": 0.50}]
        r = detect_price_move({"params": {"history": hist, "min_move_bps": 500}})
        assert r["data"]["swing_bps"] == 1000
        assert r["data"]["moved"] is True

    def test_quiet_market_no_move(self):
        hist = [{"ts": 1, "price": 0.70}, {"ts": 2, "price": 0.705}, {"ts": 3, "price": 0.70}]
        r = detect_price_move({"params": {"history": hist, "min_move_bps": 200}})
        assert r["data"]["moved"] is False

    def test_insufficient_history(self):
        r = detect_price_move({"params": {"history": [{"ts": 1, "price": 0.5}]}})
        assert r["data"]["moved"] is False
        assert r["data"]["warnings"]


class TestEdgeDataQuality:
    def test_duplicate_leg_deduped(self):
        # Two cache docs for the same outcome must count once.
        cached = [
            _leg("kalshi:M-FRA", "M", "France", 0.70),
            _leg("kalshi:M-FRA", "M", "France", 0.70),  # dup
            _leg("kalshi:M-SEN", "M", "Senegal", 0.13),
            _leg("kalshi:M-TIE", "M", "Tie", 0.20),
        ]
        r = detect_market_edges({"params": {"cached_markets": cached, "min_edge_bps": 50}})
        cands = r["data"]["edge_candidates"]
        assert len(cands) == 1
        assert cands[0]["book_sum"] == 1.03  # not 1.73

    def test_zero_priced_tie_excluded_from_book(self):
        cached = [
            _leg("kalshi:M-A", "M", "A", 0.70),
            _leg("kalshi:M-B", "M", "B", 0.13),
            _leg("kalshi:M-TIE", "M", "Tie", 0.0),  # unpriced
        ]
        r = detect_market_edges({"params": {"cached_markets": cached, "min_edge_bps": 50}})
        assert r["data"]["count"] == 0

    def test_zero_kalshi_tie_excluded_cross_venue(self):
        cached = [_leg("kalshi:KXWCGAME-X-TIE", "KXWCGAME-X", "Tie", 0.0)]
        matches = [{
            "title": "A vs. B", "match_method": "code",
            "kalshi": {"market_tickers": ["KXWCGAME-X-TIE"]},
            "polymarket": {"markets": [
                {"question": "Will A vs. B end in a draw?",
                 "outcomes": [{"name": "Yes", "price": 0.30}]},
            ]},
        }]
        r = detect_market_edges({"params": {"cached_markets": cached, "matches": matches, "min_edge_bps": 50}})
        assert not [c for c in r["data"]["edge_candidates"] if c["candidate_type"] == "cross_venue_draw"]


# -- Canonical reads: standings + squads -------------------------------------


def _af_standings(**overrides):
    """Minimal api-football /standings response (one group, two rows)."""
    return {
        "response": [{
            "league": {
                "id": 1, "name": "World Cup", "season": 2026,
                "standings": [[
                    {"rank": 1, "team": {"id": 7, "name": "Uruguay", "logo": "af://7.png"},
                     "points": 6, "goalsDiff": 3, "group": "Group H",
                     "all": {"played": 2, "win": 2, "draw": 0, "lose": 0,
                             "goals": {"for": 4, "against": 1}}},
                    {"rank": 2, "team": {"id": 9, "name": "Spain"},
                     "points": 3, "goalsDiff": 0, "group": "Group H",
                     "all": {"played": 2, "win": 1, "draw": 0, "lose": 1,
                             "goals": {"for": 2, "against": 2}}},
                ]],
            }
        }]
    }


def _ss_standings():
    """Minimal sports-skills get_season_standings payload (with crests)."""
    return {"standings": [{
        "name": "Group H", "type": "TOTAL", "entries": [
            {"position": 1, "team": {"id": "203", "name": "Uruguay", "crest": "espn://uru.png"},
             "played": 2, "won": 2, "drawn": 0, "lost": 0,
             "goals_for": 4, "goals_against": 1, "goal_difference": 3, "points": 6},
            {"position": 2, "team": {"id": "204", "name": "Spain", "crest": "espn://esp.png"},
             "played": 2, "won": 1, "drawn": 0, "lost": 1,
             "goals_for": 2, "goals_against": 2, "goal_difference": 0, "points": 3},
        ],
    }]}


class TestNormalizeStandings:
    def test_af_primary(self):
        r = normalize_standings({"params": {"af": _af_standings(), "season": "2026", "league_id": "1"}})
        assert r["status"] is True
        data = r["data"]
        assert data["source"] == "api-football"
        assert data["group_count"] == 1
        table = data["groups"][0]["table"]
        assert data["groups"][0]["group"] == "Group H"
        assert table[0]["team"] == "Uruguay"
        assert table[0]["points"] == 6 and table[0]["goal_diff"] == 3
        assert table[0]["goals_for"] == 4 and table[0]["goals_against"] == 1

    def test_ss_fallback_when_af_empty(self):
        r = normalize_standings({"params": {"af": {}, "ss": _ss_standings()}})
        assert r["data"]["source"] == "sports-skills"
        assert r["data"]["groups"][0]["table"][0]["crest"] == "espn://uru.png"

    def test_crest_backfill_from_ss(self):
        # Spain has no logo in af; should be backfilled from ss by name.
        r = normalize_standings({"params": {"af": _af_standings(), "ss": _ss_standings()}})
        assert r["data"]["source"] == "api-football"
        rows = {row["team"]: row for row in r["data"]["groups"][0]["table"]}
        assert rows["Uruguay"]["crest"] == "af://7.png"   # af logo kept
        assert rows["Spain"]["crest"] == "espn://esp.png"  # backfilled

    def test_rows_sorted_by_rank(self):
        r = normalize_standings({"params": {"af": _af_standings()}})
        ranks = [row["rank"] for row in r["data"]["groups"][0]["table"]]
        assert ranks == [1, 2]

    def test_empty(self):
        r = normalize_standings({"params": {}})
        assert r["data"]["group_count"] == 0
        assert r["data"]["warnings"]


def _af_squad(team_id, team_name, n=2):
    return {"response": [{
        "team": {"id": team_id, "name": team_name},
        "players": [
            {"id": team_id * 10 + i, "name": f"{team_name} Player {i}",
             "number": i, "position": "Midfielder", "age": 25 + i,
             "photo": f"af://p{i}.png"}
            for i in range(1, n + 1)
        ],
    }]}


class TestNormalizeSquads:
    def test_two_teams(self):
        r = normalize_squads({"params": {
            "home_af": _af_squad(7, "Uruguay", 3),
            "away_af": _af_squad(9, "Spain", 2),
            "home_team": "Uruguay", "away_team": "Spain",
            "home_team_id": 7, "away_team_id": 9,
        }})
        assert r["status"] is True
        teams = {t["side"]: t for t in r["data"]["teams"]}
        assert teams["home"]["team"] == "Uruguay" and teams["home"]["count"] == 3
        assert teams["away"]["count"] == 2
        assert teams["home"]["players"][0]["position"] == "Midfielder"
        assert teams["home"]["source"] == "api-football"

    def test_team_identity_backfilled_from_payload(self):
        # No labels passed; should read team identity from the af response.
        r = normalize_squads({"params": {"home_af": _af_squad(7, "Uruguay", 1)}})
        team = r["data"]["teams"][0]
        assert team["team"] == "Uruguay" and team["team_id"] == 7

    def test_bare_list_is_api_football_squad_not_fallback(self):
        bare = _af_squad(7, "Uruguay", 2)["response"]
        ss_profile = {"team": {"id": "212", "name": "Uruguay"},
                      "players": [{"id": "fallback", "name": "Fallback Player"}]}
        team = normalize_squads({"params": {"home_af": bare, "home_ss": ss_profile}})["data"]["teams"][0]

        assert team["source"] == "api-football"
        assert team["count"] == 2
        assert all(player["id"] != "fallback" for player in team["players"])

    def test_empty_payload_skipped(self):
        r = normalize_squads({"params": {"home_af": {}, "away_af": {}}})
        assert r["data"]["teams"] == []
        assert r["data"]["warnings"]

    def test_ss_fallback_when_af_empty(self):
        # api-football empty (e.g. unauthenticated) -> fall back to ss roster.
        ss_profile = {"team": {"id": "212", "name": "Uruguay", "crest": "espn://uru.png"},
                      "players": [
                          {"id": "1", "name": "Sergio Rochet", "position": "G",
                           "shirt_number": "1", "age": 33, "nationality": "Uruguay"},
                          {"id": "2", "name": "Federico Valverde", "position": "M",
                           "shirt_number": "15", "age": 27, "nationality": "Uruguay"},
                      ]}
        r = normalize_squads({"params": {"home_af": {}, "home_ss": ss_profile}})
        team = r["data"]["teams"][0]
        assert team["source"] == "sports-skills"
        assert team["team"] == "Uruguay" and team["team_id"] == "212"
        assert team["count"] == 2
        # shirt_number maps to number.
        assert team["players"][1]["number"] == "15"

    def test_af_preferred_over_ss(self):
        ss_profile = {"team": {"id": "212", "name": "Uruguay"},
                      "players": [{"id": "x", "name": "Pool Player", "position": "M"}]}
        r = normalize_squads({"params": {
            "home_af": _af_squad(7, "Uruguay", 3), "home_ss": ss_profile,
        }})
        team = r["data"]["teams"][0]
        assert team["source"] == "api-football" and team["count"] == 3


# -- Canonical reads: injuries -----------------------------------------------


def _af_injury(team_id, team_name, player_id, name, reason, itype="Missing Fixture",
               fixture_id=1, ts=1000):
    # Matches the real api-football /injuries shape: type/reason nested in player.
    return {
        "player": {"id": player_id, "name": name, "photo": f"af://p{player_id}.png",
                   "type": itype, "reason": reason},
        "team": {"id": team_id, "name": team_name, "logo": f"af://t{team_id}.png"},
        "fixture": {"id": fixture_id, "timezone": "UTC", "date": "2026-06-26T18:00:00+00:00",
                    "timestamp": ts},
        "league": {"id": 1, "season": 2026, "name": "World Cup"},
    }


class TestNormalizeInjuries:
    def test_filters_to_two_teams_and_maps_fields(self):
        af = {"response": [
            _af_injury(7, "Uruguay", 100, "G. De Arrascaeta", "Calf Injury"),
            _af_injury(9, "Spain", 200, "Fermin Lopez", "Suspended", itype="Questionable"),
            _af_injury(50, "Other", 300, "Someone Else", "Knee Injury"),  # filtered out
        ]}
        r = normalize_injuries({"params": {
            "af": af, "home_team_id": 7, "away_team_id": 9,
            "home_team": "Uruguay", "away_team": "Spain",
        }})
        assert r["status"] is True and r["data"]["source"] == "api-football"
        teams = {t["side"]: t for t in r["data"]["teams"]}
        assert teams["home"]["count"] == 1
        m = teams["home"]["missing"][0]
        assert m["name"] == "G. De Arrascaeta" and m["reason"] == "Calf Injury"
        assert m["type"] == "Missing Fixture" and m["player_id"] == 100
        assert teams["away"]["missing"][0]["reason"] == "Suspended"
        # the third team's player must not leak into either side
        assert all(p["player_id"] != 300 for t in teams.values() for p in t["missing"])

    def test_dedup_keeps_latest_fixture_per_player(self):
        af = {"response": [
            _af_injury(7, "Uruguay", 100, "Player A", "Thigh Injury", fixture_id=1, ts=1000),
            _af_injury(7, "Uruguay", 100, "Player A", "Thigh Injury", fixture_id=2, ts=2000),
        ]}
        r = normalize_injuries({"params": {"af": af, "home_team_id": 7, "home_team": "Uruguay"}})
        team = r["data"]["teams"][0]
        assert team["count"] == 1
        assert team["missing"][0]["fixture_id"] == 2  # most recent kept
        assert "_ts" not in team["missing"][0]         # helper field stripped

    def test_fixture_scoped_response_preserves_neymar_calf_injury(self):
        af = {"response": [
            _af_injury("bra", "Brazil", 10, "Neymar", "Calf Injury", fixture_id=1489371, ts=1000),
            _af_injury("bra", "Brazil", 10, "Neymar", "Knock", fixture_id=1489999, ts=2000),
        ]}
        result = normalize_injuries({"params": {
            "af": af,
            "fixture_id": "1489371",
            "home_team_id": None,
            "home_team": "Brazil",
        }})["data"]

        assert result["teams"][0]["missing"] == [{
            "name": "Neymar",
            "player_id": 10,
            "photo": "af://p10.png",
            "type": "Missing Fixture",
            "reason": "Calf Injury",
            "fixture_id": 1489371,
            "fixture_date": "2026-06-26T18:00:00+00:00",
        }]

    def test_fixture_mismatch_warns_instead_of_claiming_verified_empty(self):
        result = normalize_injuries({"params": {
            "af": {"response": [_af_injury(6, "Brazil", 10, "Neymar", "Calf Injury", fixture_id=999)]},
            "fixture_id": "1489371",
            "home_team_id": 6,
            "home_team": "Brazil",
        }})["data"]

        assert result["teams"][0]["count"] == 0
        assert any("none matched fixture 1489371" in warning for warning in result["warnings"])

    def test_empty_injuries_warns(self):
        r = normalize_injuries({"params": {
            "af": {"response": []}, "home_team_id": 7, "away_team_id": 9,
            "home_team": "Uruguay", "away_team": "Spain",
        }})
        assert len(r["data"]["teams"]) == 2
        assert all(t["count"] == 0 for t in r["data"]["teams"])
        assert any("does not prove complete historical" in w for w in r["data"]["warnings"])

    def test_accepts_bare_list(self):
        items = [_af_injury(7, "Uruguay", 100, "Player A", "Injury")]
        r = normalize_injuries({"params": {"af": items, "home_team_id": 7, "home_team": "Uruguay"}})
        assert r["data"]["teams"][0]["count"] == 1

    def test_no_team_ids_skips(self):
        r = normalize_injuries({"params": {"af": {"response": []}}})
        assert r["data"]["teams"] == []
        assert r["data"]["warnings"]


# -- Canonical reads: schedule -----------------------------------------------


def _event_doc(urn, name, start, status="NS", home="A", away="B", venue="Stadium", fixture="100"):
    # Mirrors the worldcup:event doc value shape (IPTC summary fields).
    return {
        "_id": urn, "name": name, "start_date": start, "status": status,
        "competition": "World Cup",
        "teams": [
            {"name": home, "sport:qualifier": "home", "schema:logo": f"af://{home}.png"},
            {"name": away, "sport:qualifier": "away", "schema:logo": f"af://{away}.png"},
        ],
        "venue": {"name": venue, "schema:addressLocality": "City"},
        "provider_ids": {"api_football": fixture},
    }


class TestNormalizeSchedule:
    def _events(self):
        return [
            _event_doc("urn:x:1", "Uruguay vs Spain", "2026-06-27T00:00:00+00:00", home="Uruguay", away="Spain"),
            _event_doc("urn:x:2", "Brazil vs Serbia", "2026-06-15T18:00:00+00:00", home="Brazil", away="Serbia"),
            _event_doc("urn:x:3", "France vs Senegal", "2026-06-16T15:00:00+00:00", status="FT", home="France", away="Senegal"),
        ]

    def test_sorted_by_start_and_shaped(self):
        r = normalize_schedule({"params": {"events": self._events()}})
        assert r["status"] is True
        evs = r["data"]["events"]
        assert [e["event_urn"] for e in evs] == ["urn:x:2", "urn:x:3", "urn:x:1"]
        first = evs[0]
        assert first["name"] == "Brazil vs Serbia"
        assert first["venue"] == "Stadium" and first["fixture_id"] == "100"
        assert {t["qualifier"] for t in first["teams"]} == {"home", "away"}
        assert first["teams"][0]["crest"] == "af://Brazil.png"

    def test_team_filter(self):
        r = normalize_schedule({"params": {"events": self._events(), "team": "spain"}})
        assert [e["event_urn"] for e in r["data"]["events"]] == ["urn:x:1"]

    def test_event_free_text_resolves_fixture(self):
        # The landing's contract: {"event": "Brazil vs Morocco"} must resolve.
        r = normalize_schedule({"params": {"events": self._events(), "event": "Uruguay vs Spain"}})
        assert [e["event_urn"] for e in r["data"]["events"]] == ["urn:x:1"]
        # Alternate separators and reversed order also pin the fixture.
        r2 = normalize_schedule({"params": {"events": self._events(), "event": "spain x uruguay"}})
        assert [e["event_urn"] for e in r2["data"]["events"]] == ["urn:x:1"]
        # Single-team text falls back to a team filter.
        r3 = normalize_schedule({"params": {"events": self._events(), "event": "Brazil"}})
        assert [e["event_urn"] for e in r3["data"]["events"]] == ["urn:x:2"]
        # Explicit team/opponent take precedence over event text.
        r4 = normalize_schedule({"params": {"events": self._events(),
                                            "event": "Uruguay vs Spain", "team": "france"}})
        assert [e["event_urn"] for e in r4["data"]["events"]] == ["urn:x:3"]

    def test_team_and_opponent_pin_single_fixture(self):
        # "Uruguay vs Spain" resolves uniquely; same team without the opponent would
        # match nothing extra here, but team+opponent is how callers resolve "X vs Y".
        r = normalize_schedule({"params": {"events": self._events(),
                                           "team": "uruguay", "opponent": "spain"}})
        assert [e["event_urn"] for e in r["data"]["events"]] == ["urn:x:1"]
        # Opponent that doesn't share a fixture with the team yields nothing.
        r2 = normalize_schedule({"params": {"events": self._events(),
                                            "team": "uruguay", "opponent": "serbia"}})
        assert r2["data"]["events"] == []

    def test_date_range_inclusive(self):
        r = normalize_schedule({"params": {"events": self._events(),
                                           "date_from": "2026-06-15", "date_to": "2026-06-16"}})
        urns = {e["event_urn"] for e in r["data"]["events"]}
        assert urns == {"urn:x:2", "urn:x:3"}

    def test_status_filter(self):
        r = normalize_schedule({"params": {"events": self._events(), "status": "FT"}})
        assert [e["event_urn"] for e in r["data"]["events"]] == ["urn:x:3"]

    def test_limit_and_empty_warns(self):
        r = normalize_schedule({"params": {"events": self._events(), "limit": 1}})
        assert len(r["data"]["events"]) == 1
        r2 = normalize_schedule({"params": {"events": [], "team": "nobody"}})
        assert r2["data"]["events"] == [] and r2["data"]["warnings"]

    def test_finished_semifinal_carries_score_and_stage(self):
        # A completed knockout fixture must surface its result (live_score) and
        # its round/stage so schedule consumers can show "Semi-finals · 2-0".
        ev = _event_doc("urn:x:sf", "Spain vs France", "2026-07-14T18:00:00+00:00",
                        status="FT", home="Spain", away="France")
        ev["round"] = "Semi-finals"
        ev["stage"] = "Semi-finals"
        ev["live_score"] = {"home": 2, "away": 0, "elapsed": 90}
        out = normalize_schedule({"params": {"events": [ev]}})["data"]["events"][0]
        assert out["score"] == {"home": 2, "away": 0, "elapsed": 90}
        assert out["round"] == "Semi-finals"
        assert out["stage"] == "Semi-finals"

    def test_upcoming_final_carries_round_and_stage(self):
        # An unplayed fixture has no score, but round/stage still flow through —
        # here from a sport:round dict ({name}), the IPTC-derived shape.
        ev = _event_doc("urn:x:final", "TBD vs TBD", "2026-07-19T18:00:00+00:00",
                        status="NS", home="Winner SF1", away="Winner SF2")
        ev["sport:round"] = {"name": "Final"}
        out = normalize_schedule({"params": {"events": [ev]}})["data"]["events"][0]
        assert out["round"] == "Final"
        assert out["stage"] == "Final"
        assert out["score"] is None

    def test_event_without_score_or_round_is_backward_compatible(self):
        # Docs minted before this change carry no score/round/stage; the fields
        # must resolve to null rather than break the schedule shape.
        out = normalize_schedule({"params": {"events": self._events()}})["data"]["events"][0]
        assert out["score"] is None
        assert out["round"] is None
        assert out["stage"] is None

    def test_plain_score_fallback_preserves_zero_and_omits_null_elapsed(self):
        # No live_score block: fall back to a plain `score` object. A 0-0 result
        # must survive (0 is a real score, not "missing"), while a null elapsed
        # is dropped rather than emitted as an explicit None.
        ev = _event_doc("urn:x:draw", "Japan vs Egypt", "2026-06-20T18:00:00+00:00",
                        status="FT", home="Japan", away="Egypt")
        ev["score"] = {"home": 0, "away": 0, "elapsed": None}
        out = normalize_schedule({"params": {"events": [ev]}})["data"]["events"][0]
        assert out["score"] == {"home": 0, "away": 0}
        assert "elapsed" not in out["score"]


# -- Identity resolution: player ----------------------------------------------


def _player_doc(urn, name, team, nationality="", position="Attacker"):
    return {"_id": urn, "@id": urn, "id": urn, "@type": ["sport:IdentityCrosswalk", "sport:Player"],
            "name": name, "position": position, "nationality": nationality,
            "team": {"@id": "urn:t:" + team.lower(), "name": team}, "provider_ids": {}}


class TestResolvePlayer:
    def _players(self):
        return [
            _player_doc("urn:p:vinicius", "Vinícius Júnior", "Brazil", "Brazil"),
            _player_doc("urn:p:rodrygo", "Rodrygo", "Brazil", "Brazil"),
            _player_doc("urn:p:hakimi", "Achraf Hakimi", "Morocco", "Morocco", position="Defender"),
            _player_doc("urn:p:rodri", "Rodri", "Spain", "Spain", position="Midfielder"),
        ]

    def test_accent_insensitive_match(self):
        r = resolve_player({"params": {"players": self._players(), "player": "vinicius junior"}})
        assert r["data"]["player"]["player_urn"] == "urn:p:vinicius"
        assert r["data"]["warnings"] == []

    def test_partial_name_with_team_filter(self):
        r = resolve_player({"params": {"players": self._players(), "player": "hakimi", "team": "morocco"}})
        assert r["data"]["player"]["player_urn"] == "urn:p:hakimi"

    def test_exact_slug_ranks_before_superstring(self):
        # "rodri" is a substring of "rodrygo"'s slug? (no) but of nothing here;
        # exact match must outrank any longer candidate that also contains it.
        r = resolve_player({"params": {"players": self._players(), "player": "Rodri"}})
        assert r["data"]["player"]["player_urn"] == "urn:p:rodri"

    def test_no_match_warns_and_skips_non_players(self):
        team_doc = {"_id": "urn:t:bra", "@type": ["sport:IdentityCrosswalk", "sport:Team"],
                    "name": "Brazil", "team": {}}
        r = resolve_player({"params": {"players": self._players() + [team_doc], "player": "Brazil"}})
        assert r["data"]["player"] == {} and r["data"]["candidates"] == []
        assert r["data"]["warnings"]

    def test_empty_query_warns(self):
        r = resolve_player({"params": {"players": self._players(), "player": ""}})
        assert r["data"]["player"] == {} and r["data"]["warnings"]


class TestTournamentPlayerOverview:
    def test_provider_tournament_position_precedes_identity_fallback(self):
        overview = build_tournament_player_overview({"params": {"player": {
            "_id": "urn:p:vinicius",
            "name": "Vinicius Junior",
            "team": {"name": "Brazil"},
            "position": "Midfielder",
            "provider_position": "Forward",
            "club": "Do not expose",
            "contract": "Do not expose",
        }}})["data"]["player_overview"]

        assert overview["position"] == "Forward"
        assert overview["scope"] == "tournament_squad"
        assert "club" not in overview and "contract" not in overview

    def test_identity_position_is_used_as_fallback(self):
        overview = build_tournament_player_overview({"params": {"player": {
            "_id": "urn:p:keeper", "name": "Keeper", "position": "Goalkeeper",
        }}})["data"]["player_overview"]
        assert overview["position"] == "Goalkeeper"

    def test_real_iptc_doc_shape(self):
        # The actual worldcup:event value is raw IPTC: schema:startDate,
        # sport:status, sport:competitors, sport:venue, sport:competition.
        iptc = {
            "_id": "urn:apifootball:sport_event:1489417",
            "name": "Uruguay vs Spain - World Cup",
            "schema:startDate": "2026-06-27T00:00:00+00:00",
            "sport:status": "NS",
            "sport:competition": {"@type": "sport:Competition", "name": "World Cup"},
            "sport:venue": {"@type": "sport:Venue", "name": "Estadio Akron"},
            "sport:competitors": [
                {"name": "Uruguay", "sport:qualifier": "home", "schema:logo": "u.png"},
                {"name": "Spain", "sport:qualifier": "away", "schema:logo": "s.png"},
            ],
            "provider_ids": {"api_football": "1489417"},
        }
        r = normalize_schedule({"params": {"events": [iptc], "team": "spain"}})
        ev = r["data"]["events"][0]
        assert ev["event_urn"] == "urn:apifootball:sport_event:1489417"
        assert ev["start_date"] == "2026-06-27T00:00:00+00:00"
        assert ev["status"] == "ns"
        assert ev["competition"] == "World Cup"
        assert ev["venue"] == "Estadio Akron"
        assert ev["fixture_id"] == "1489417"
        assert {t["name"] for t in ev["teams"]} == {"Uruguay", "Spain"}


class TestNormalizeIdentityCrosswalk:
    def test_player_urn_uses_birth_date_and_country_to_avoid_same_name_collisions(self):
        result = normalize_identity_crosswalk({"params": {"items": [
            {
                "type": "player",
                "name": "Luis Suárez Jr.",
                "birth_date": "1987-01-24",
                "country": "Uruguay",
                "provider_ids": {"api_football": "123", "entain": "p-9"},
                "source_evidence": [{"provider": "api_football", "id": "123"}],
            }
        ]}})
        doc = result["data"]["normalized_items"][0]
        assert doc["@id"] == "urn:machina:sport:soccer:player:luis-suarez:19870124:ury"
        assert doc["metadata"] == {"entity_urn": doc["@id"]}
        assert doc["provider_ids"] == {"api_football": "123", "entain": "p-9"}
        assert doc["mapping_status"]["verified_ids_only"] is True
        assert doc["source_evidence"] == [{"provider": "api_football", "id": "123"}]

    def test_same_team_names_are_country_scoped(self):
        result = normalize_identity_crosswalk({"params": {"items": [
            {"type": "team", "name": "Georgia", "country": "Georgia", "provider_ids": {"api_football": "1"}},
            {"type": "team", "name": "Georgia", "country": "United States", "provider_ids": {"espn": "uga"}},
        ]}})
        urns = [d["@id"] for d in result["data"]["normalized_items"]]
        assert urns == [
            "urn:machina:sport:soccer:team:georgia:geo",
            "urn:machina:sport:soccer:team:georgia:usa",
        ]

    def test_czech_republic_alias_mints_czechia_canonical_urn(self):
        result = normalize_identity_crosswalk({"params": {"items": [
            {"type": "team", "name": "Czech Republic", "country": "Czech Republic"},
            {"type": "team", "name": "Czechia", "country": "Czechia"},
        ]}})["data"]
        assert {item["_id"] for item in result["normalized_items"]} == {
            "urn:machina:sport:soccer:team:czechia:cze"
        }

    def test_event_and_competition_documents_use_standard_metadata_keys(self):
        result = normalize_identity_crosswalk({"params": {"items": [
            {"type": "event", "home_team": "Brazil", "away_team": "Serbia", "date": "2026-06-15", "provider_ids": {"entain": "2:7811126"}},
            {"type": "competition", "name": "FIFA World Cup 2026", "scope": "world", "provider_ids": {"entain": "102868"}},
        ]}})
        event, competition = result["data"]["normalized_items"]
        assert event["@id"] == "urn:machina:sport:soccer:event:brazil-vs-serbia:20260615:wor"
        assert event["metadata"] == {"event_urn": event["@id"]}
        assert competition["@id"] == "urn:machina:sport:soccer:competition:fifa-world-cup-2026:wor"
        assert competition["metadata"] == {"entity_urn": competition["@id"]}

    def test_force_disambiguator_adds_verified_provider_hash_suffix(self):
        result = normalize_identity_crosswalk({"params": {"items": [
            {
                "type": "player",
                "name": "Same Name",
                "birth_date": "2000-01-01",
                "country": "Brazil",
                "provider_ids": {"provider_a": "abc"},
                "force_disambiguator": True,
            }
        ]}})
        urn = result["data"]["normalized_items"][0]["@id"]
        assert urn.startswith("urn:machina:sport:soccer:player:same-name:20000101:bra:")
        assert len(urn.rsplit(":", 1)[-1]) == 8


# -- Canonical event identity (machina URN) ----------------------------------


def _af_fixture(**overrides):
    base = {
        "fixture": {"id": 1489417, "date": "2026-06-27T00:00:00+00:00",
                    "status": {"short": "NS"},
                    "venue": {"id": 1076, "name": "Estadio Akron", "city": "Guadalajara"}},
        "league": {"id": 1, "name": "World Cup"},
        "teams": {"home": {"id": 7, "name": "Uruguay", "logo": "u.png"},
                  "away": {"id": 9, "name": "Spain", "logo": "s.png"}},
    }
    base.update(overrides)
    return base


class TestMintEventIdentity:
    def test_machina_urns_and_provider_ids(self):
        d = mint_event_identity({"params": {"fixtures": [_af_fixture()]}})["data"]["events"][0]
        assert d["_id"] == d["@id"] == d["metadata"]["event_urn"]
        assert d["_id"] == "urn:machina:sport:soccer:event:uruguay-vs-spain:20260627:wor"
        assert d["sport:competition"]["@id"] == "urn:machina:sport:soccer:competition:fifa-world-cup-2026:wor"
        comps = {c["sport:qualifier"]: c["@id"] for c in d["sport:competitors"]}
        assert comps["home"] == "urn:machina:sport:soccer:team:uruguay:ury"
        assert comps["away"] == "urn:machina:sport:soccer:team:spain:esp"
        assert d["provider_ids"] == {"api_football": "1489417"}
        assert d["sport:status"] == "NS"

    def test_full_iso_date_not_degraded_to_year(self):
        # Regression: trailing \b in _event_date dropped the day/month on ISO datetimes.
        d = mint_event_identity({"params": {"fixtures": [_af_fixture()]}})["data"]["events"][0]
        assert ":20260627:wor" in d["_id"]

    def test_null_venue_omits_urn_no_none_string(self):
        fx = _af_fixture()
        fx["fixture"]["venue"] = {"id": None, "name": None}
        d = mint_event_identity({"params": {"fixtures": [fx]}})["data"]["events"][0]
        assert "@id" not in d["sport:venue"]
        assert "None" not in d["_id"]
        assert "api_football_venue_id" not in d["provider_ids"]

    def test_idempotent_urn_for_same_fixture(self):
        a = mint_event_identity({"params": {"fixtures": [_af_fixture()]}})["data"]["events"][0]
        b = mint_event_identity({"params": {"fixtures": [_af_fixture()]}})["data"]["events"][0]
        assert a["_id"] == b["_id"]

    def test_skips_fixture_missing_ids(self):
        fx = _af_fixture()
        fx["teams"]["home"] = {}
        r = mint_event_identity({"params": {"fixtures": [fx]}})
        assert r["data"]["events"] == []
        assert r["data"]["warnings"]

    def test_carries_forward_crosswalk_event_ids(self):
        # Existing event doc holds crosswalk-added ids; re-mint must preserve them.
        existing = [{"provider_ids": {"api_football_fixture_id": "1489417",
                                      "sportradar_event_id": "sr:sport_event:123",
                                      "entain_event_id": "7722030"}}]
        d = mint_event_identity({"params": {"fixtures": [_af_fixture()],
                                            "existing_events": existing}})["data"]["events"][0]
        assert d["provider_ids"]["sportradar"] == "sr:sport_event:123"
        assert d["provider_ids"]["entain"] == "7722030"
        # Ingest still owns the api_football (fixture) id.
        assert d["provider_ids"]["api_football"] == "1489417"

    def test_carries_league_round_as_round_and_stage(self):
        # API-Football labels knockout fixtures via league.round; persist it as
        # top-level round/stage so the schedule view can read it back.
        fx = _af_fixture()
        fx["league"] = {"id": 1, "name": "World Cup", "round": "Semi-finals"}
        d = mint_event_identity({"params": {"fixtures": [fx]}})["data"]["events"][0]
        assert d["round"] == "Semi-finals"
        assert d["stage"] == "Semi-finals"
        # When league.round is absent, no null round/stage keys are added.
        d2 = mint_event_identity({"params": {"fixtures": [_af_fixture()]}})["data"]["events"][0]
        assert "round" not in d2 and "stage" not in d2

    def test_czech_aliases_mint_the_same_canonical_event_and_team_urn(self):
        republic = _af_fixture()
        republic["teams"]["home"]["name"] = "Czech Republic"
        czechia = _af_fixture()
        czechia["teams"]["home"]["name"] = "Czechia"

        first = mint_event_identity({"params": {"fixtures": [republic]}})["data"]["events"][0]
        second = mint_event_identity({"params": {"fixtures": [czechia]}})["data"]["events"][0]

        assert first["_id"] == second["_id"]
        assert first["_id"].startswith("urn:machina:sport:soccer:event:czechia-vs-")
        assert first["sport:competitors"][0]["@id"] == "urn:machina:sport:soccer:team:czechia:cze"


# -- Provider entity merge (identity crosswalk producer) ---------------------


class TestMergeProviderEntities:
    def test_iso3_join_converges_name_variants(self):
        r = merge_provider_entities({"params": {
            "api_football_teams": [{"id": "17", "name": "Korea Republic"}, {"id": "7", "name": "Uruguay"}],
            "espn_teams": [{"id": "451", "name": "South Korea"}, {"id": "212", "name": "Uruguay"}],
        }})["data"]
        assert r["count"] == 2
        by_name = {it["name"]: it for it in r["items"]}
        # canonical name comes from api_football ("Korea Republic", not "South Korea")
        assert "Korea Republic" in by_name
        assert by_name["Korea Republic"]["provider_ids"] == {"api_football": "17", "espn": "451"}
        assert by_name["Uruguay"]["provider_ids"] == {"api_football": "7", "espn": "212"}
        assert r["provider_summary"] == {"api_football": 2, "espn": 2}

    def test_only_id_provider_creates_entity_when_api_football_missing(self):
        r = merge_provider_entities({"params": {"espn_teams": [{"id": "99", "name": "Wales"}]}})["data"]
        assert r["items"][0]["provider_ids"] == {"espn": "99"}
        assert r["items"][0]["name"] == "Wales"

    def test_unmapped_names_do_not_collide(self):
        # Two distinct names that fall back to "unk" must not merge into one.
        r = merge_provider_entities({"params": {"api_football_teams": [
            {"id": "1", "name": "Zzzland"}, {"id": "2", "name": "Qqqstan"},
        ]}})["data"]
        assert r["count"] == 2

    def test_skips_incomplete_rows_and_warns_when_empty(self):
        r = merge_provider_entities({"params": {"api_football_teams": [{"id": "", "name": "X"}, {"name": "NoId"}]}})["data"]
        assert r["count"] == 0
        assert r["warnings"]


# -- Provider entity merge (identity crosswalk producer) ---------------------


class TestMergeProviderEntities:
    def test_iso3_join_converges_name_variants(self):
        r = merge_provider_entities({"params": {
            "api_football_teams": [{"id": "17", "name": "Korea Republic"}, {"id": "7", "name": "Uruguay"}],
            "espn_teams": [{"id": "451", "name": "South Korea"}, {"id": "212", "name": "Uruguay"}],
        }})["data"]
        by_name = {it["name"]: it for it in r["items"]}
        assert r["count"] == 2
        # canonical name from api_football ("Korea Republic", not ESPN's "South Korea")
        assert by_name["Korea Republic"]["provider_ids"] == {"api_football": "17", "espn": "451"}
        assert by_name["Uruguay"]["provider_ids"] == {"api_football": "7", "espn": "212"}

    def test_enrich_only_provider_attaches_but_never_creates(self):
        # Sportradar lists a superset (incl. teams not in the 48). It should only
        # attach to existing canonical teams, never add new ones.
        r = merge_provider_entities({"params": {
            "api_football_teams": [{"id": "7", "name": "Uruguay"}],
            "sportradar_teams": [
                {"id": "sr:competitor:1", "name": "Uruguay"},      # matches -> attaches
                {"id": "sr:competitor:9", "name": "Scotland"},     # not in 48 -> skipped
            ],
        }})["data"]
        assert r["count"] == 1
        assert r["items"][0]["provider_ids"] == {"api_football": "7", "sportradar": "sr:competitor:1"}

    def test_canonical_provider_creates_entity(self):
        r = merge_provider_entities({"params": {"espn_teams": [{"id": "99", "name": "Wales"}]}})["data"]
        assert r["count"] == 1 and r["items"][0]["provider_ids"] == {"espn": "99"}

    def test_unmapped_names_do_not_collide(self):
        r = merge_provider_entities({"params": {"api_football_teams": [
            {"id": "1", "name": "Zzzland"}, {"id": "2", "name": "Qqqstan"},
        ]}})["data"]
        assert r["count"] == 2

    def test_warns_when_empty(self):
        r = merge_provider_entities({"params": {}})["data"]
        assert r["count"] == 0 and r["warnings"]


# -- iso3 accent normalization + Opta enrich convergence ---------------------

_to_iso3 = _module._to_iso3


class TestIso3AccentNormalization:
    def test_accents_and_variants_converge(self):
        assert _to_iso3("Cape Verde Islands") == _to_iso3("Cabo Verde") == "cpv"
        assert _to_iso3("Ivory Coast") == _to_iso3("Côte d'Ivoire") == "civ"
        assert _to_iso3("Türkiye") == _to_iso3("Turkey") == "tur"
        assert _to_iso3("Korea Republic") == _to_iso3("South Korea") == "kor"

    def test_opta_names_enrich_canonical_team_by_iso3(self):
        # Opta's "Cabo Verde"/"Côte d'Ivoire" must attach to api-football's
        # "Cape Verde Islands"/"Ivory Coast" — enrich-only, by iso3.
        r = merge_provider_entities({"params": {
            "api_football_teams": [{"id": "1533", "name": "Cape Verde Islands"},
                                   {"id": "1501", "name": "Ivory Coast"}],
            "opta_teams": [{"id": "opta-cpv", "name": "Cabo Verde"},
                           {"id": "opta-civ", "name": "Côte d'Ivoire"},
                           {"id": "opta-x", "name": "Kenya"}],  # not in 48 -> skipped
        }})["data"]
        by_name = {it["name"]: it for it in r["items"]}
        assert r["count"] == 2
        assert by_name["Cape Verde Islands"]["provider_ids"] == {"api_football": "1533", "opta": "opta-cpv"}
        assert by_name["Ivory Coast"]["provider_ids"] == {"api_football": "1501", "opta": "opta-civ"}


# -- Player crosswalk (api-football canonical, others enrich by team+name) ----


class TestBuildPlayerCrosswalk:
    def _teams(self):
        return [{"_id": "urn:machina:sport:soccer:team:spain:esp", "name": "Spain", "country": "Spain",
                 "provider_ids": {"api_football": "9", "opta": "o-esp"}}]

    def test_af_canonical_plus_opta_enrich(self):
        af = [{"response": [{"team": {"id": 9}, "players": [
            {"id": 386828, "name": "Lamine Yamal", "position": "Attacker"}]}]}]
        afp = [{"response": [{"player": {"id": 386828, "name": "Lamine Yamal",
                                          "birth": {"date": "2007-07-13"}}}]}]
        opta = {"squad": [{"contestantId": "o-esp", "person": [
            {"id": "o-yamal", "firstName": "Lamine", "lastName": "Yamal", "type": "player"}]}]}
        r = build_player_crosswalk({"params": {"teams": self._teams(), "af_squads": af,
                                               "af_players": afp, "opta_squads": opta}})["data"]
        d = r["normalized_items"][0]
        assert r["count"] == 1
        assert d["_id"] == "urn:machina:sport:soccer:player:lamine-yamal:20070713:esp"
        assert d["provider_ids"] == {"api_football": "386828", "opta": "o-yamal"}
        assert d["team"]["@id"] == "urn:machina:sport:soccer:team:spain:esp"
        assert d["tournament_position"] == "Attacker"
        assert d["position_source"] == "api-football-tournament-squad"
        assert "sport:Player" in d["@type"]

    def test_unmatched_opta_name_leaves_af_only(self):
        af = [{"response": [{"team": {"id": 9}, "players": [{"id": "44", "name": "Rodri"}]}]}]
        afp = [{"response": [{"player": {"id": 44, "name": "Rodri", "birth": {"date": "1996-06-22"}}}]}]
        opta = {"squad": [{"contestantId": "o-esp", "person": [
            {"id": "o-r", "firstName": "Rodrigo", "lastName": "Hernandez", "type": "player"}]}]}
        r = build_player_crosswalk({"params": {"teams": self._teams(), "af_squads": af,
                                               "af_players": afp, "opta_squads": opta}})["data"]
        assert r["normalized_items"][0]["provider_ids"] == {"api_football": "44"}

    def test_empty_warns(self):
        r = build_player_crosswalk({"params": {}})["data"]
        assert r["count"] == 0 and r["warnings"]

    def test_player_without_dob_is_excluded(self):
        af = [{"response": [{"team": {"id": 9}, "players": [{"id": "44", "name": "Rodri"}]}]}]
        r = build_player_crosswalk({"params": {"teams": self._teams(), "af_squads": af}})["data"]
        assert r["count"] == 0
        assert r["provider_summary"]["excluded_no_dob"] == 1

    def test_dob_from_af_players_plus_espn_id(self):
        teams = [{"_id": "urn:machina:sport:soccer:team:spain:esp", "name": "Spain", "country": "Spain",
                  "provider_ids": {"api_football": "9", "opta": "o-esp", "espn": "e-esp"}}]
        af_squads = [{"response": [{"team": {"id": 9}, "players": [
            {"id": "386828", "name": "Lamine Yamal", "position": "Attacker"}]}]}]
        af_players = [{"response": [{"player": {
            "id": 386828, "name": "Lamine Yamal", "birth": {"date": "2007-07-13"}, "nationality": "Spain"}}]}]
        espn = {"team": {"id": "e-esp"}, "players": [{"id": "espn-yamal", "name": "Lamine Yamal"}]}
        r = build_player_crosswalk({"params": {"teams": teams, "af_squads": af_squads,
                                               "af_players": af_players, "espn_rosters": [espn]}})["data"]
        d = r["normalized_items"][0]
        assert d["_id"] == "urn:machina:sport:soccer:player:lamine-yamal:20070713:esp"
        assert d["birth_date"] == "2007-07-13"
        assert d["provider_ids"] == {"api_football": "386828", "espn": "espn-yamal"}
        assert r["provider_summary"]["with_dob"] == 1

    def test_players_full_name_overrides_abbreviated_squad_name(self):
        teams = [{"_id": "urn:machina:sport:soccer:team:uruguay:ury", "name": "Uruguay", "country": "Uruguay",
                  "provider_ids": {"api_football": "7"}}]
        # Squad name is abbreviated; /players carries the full name.
        af_squads = [{"response": [{"team": {"id": 7}, "players": [
            {"id": "429", "name": "F. Muslera", "position": "Goalkeeper"}]}]}]
        af_players = [{"response": [{"player": {
            "id": 429, "firstname": "Fernando", "lastname": "Muslera",
            "name": "Fernando Muslera", "birth": {"date": "1986-06-16"}, "nationality": "Uruguay"}}]}]
        r = build_player_crosswalk({"params": {"teams": teams, "af_squads": af_squads,
                                               "af_players": af_players}})["data"]
        d = r["normalized_items"][0]
        assert d["_id"] == "urn:machina:sport:soccer:player:fernando-muslera:19860616:ury"
        assert d["name"] == "Fernando Muslera"
        assert d["birth_date"] == "1986-06-16"

    def test_carry_forward_entain_transfermarkt_by_af_id(self):
        teams = [{"_id": "urn:machina:sport:soccer:team:argentina:arg", "name": "Argentina", "country": "Argentina",
                  "provider_ids": {"api_football": "26"}}]
        af_squads = [{"response": [{"team": {"id": 26}, "players": [
            {"id": "154", "name": "L. Messi", "position": "Attacker"}]}]}]
        af_players = [{"response": [{"player": {
            "id": 154, "firstname": "Lionel", "lastname": "Messi", "name": "Lionel Messi",
            "birth": {"date": "1987-06-24"}, "nationality": "Argentina"}}]}]
        # Legacy doc uses the *_player_id key style; ids must be inherited + renamed.
        existing = [{"provider_ids": {"api_football_player_id": "154",
                                      "entain_player_id": "223306",
                                      "transfermarkt_player_id": "28003"}}]
        r = build_player_crosswalk({"params": {"teams": teams, "af_squads": af_squads,
                                               "af_players": af_players, "existing_players": existing}})["data"]
        d = r["normalized_items"][0]
        assert d["_id"] == "urn:machina:sport:soccer:player:lionel-messi:19870624:arg"
        assert d["provider_ids"] == {"api_football": "154", "entain": "223306", "transfermarkt": "28003"}

    def test_profiles_abbreviated_name_falls_back_to_firstlast(self):
        teams = [{"_id": "urn:machina:sport:soccer:team:uruguay:ury", "name": "Uruguay", "country": "Uruguay",
                  "provider_ids": {"api_football": "7"}}]
        af = [{"response": [{"team": {"id": 7}, "players": [{"id": "5995", "name": "N. de la Cruz"}]}]}]
        # /players/profiles abbreviates `name` but carries full firstname/lastname.
        afp = [{"response": [{"player": {"id": 5995, "name": "N. de la Cruz",
                                          "firstname": "Diego Nicolás", "lastname": "de la Cruz Arcosa",
                                          "birth": {"date": "1997-06-01"}}}]}]
        r = build_player_crosswalk({"params": {"teams": teams, "af_squads": af, "af_players": afp}})["data"]
        d = r["normalized_items"][0]
        assert d["name"] == "Diego Nicolás de la Cruz Arcosa"
        assert d["_id"] == "urn:machina:sport:soccer:player:diego-nicolas-de-la-cruz-arcosa:19970601:ury"


class TestBuildEventCrosswalk:
    def _teams(self):
        return [
            {"_id": "urn:machina:sport:soccer:team:mexico:mex", "name": "Mexico",
             "provider_ids": {"sportradar": "sr:competitor:4781", "entain": "234216"}},
            {"_id": "urn:machina:sport:soccer:team:south-africa:zaf", "name": "South Africa",
             "provider_ids": {"sportradar": "sr:competitor:4736", "entain": "201277"}},
        ]

    def _events(self):
        return [{
            "_id": "urn:machina:sport:soccer:event:mexico-vs-south-africa:20260611:wor",
            "sport:competitors": [
                {"@id": "urn:machina:sport:soccer:team:mexico:mex"},
                {"@id": "urn:machina:sport:soccer:team:south-africa:zaf"},
            ],
            "provider_ids": {"api_football": "1489369"},
        }]

    def test_attaches_sportradar_and_entain_event_ids(self):
        sr = {"schedules": [{"sport_event": {"id": "sr:sport_event:66456904", "competitors": [
            {"id": "sr:competitor:4781"}, {"id": "sr:competitor:4736"}]}}]}
        bwin = {"items": [{"id": {"entityId": 7722030, "full": "2:7722030"},
                           "participants": [{"id": 201277}, {"id": 234216}]}]}
        r = build_event_crosswalk({"params": {"teams": self._teams(), "events": self._events(),
                                              "sportradar_schedule": sr, "entain_fixtures": bwin}})["data"]
        ev = r["normalized_items"][0]
        assert ev["provider_ids"]["api_football"] == "1489369"
        assert ev["provider_ids"]["sportradar"] == "sr:sport_event:66456904"
        assert ev["provider_ids"]["entain"] == "7722030"
        assert ev["metadata"]["event_urn"] == "urn:machina:sport:soccer:event:mexico-vs-south-africa:20260611:wor"
        assert r["provider_summary"] == {"events": 1, "sportradar": 1, "entain": 1, "opta": 0}

    def test_unmatched_pair_is_left_untouched(self):
        # sportradar event for a different pair (one unknown competitor) → no attach.
        sr = {"schedules": [{"sport_event": {"id": "sr:sport_event:999", "competitors": [
            {"id": "sr:competitor:4781"}, {"id": "sr:competitor:0000"}]}}]}
        r = build_event_crosswalk({"params": {"teams": self._teams(), "events": self._events(),
                                              "sportradar_schedule": sr}})["data"]
        assert "sportradar_event_id" not in r["normalized_items"][0]["provider_ids"]
        assert r["provider_summary"]["sportradar"] == 0


def test_build_event_crosswalk_opta():
    teams = [
        {"_id": "urn:machina:sport:soccer:team:mexico:mex", "provider_ids": {"opta": "4vofb84dzb5fyc81n2ssws6ah"}},
        {"_id": "urn:machina:sport:soccer:team:south-africa:zaf", "provider_ids": {"opta": "xmip8t9f2kefltjkraxzsxl9"}},
    ]
    events = [{"_id": "urn:machina:sport:soccer:event:mexico-vs-south-africa:20260611:wor",
               "sport:competitors": [{"@id": "urn:machina:sport:soccer:team:mexico:mex"},
                                     {"@id": "urn:machina:sport:soccer:team:south-africa:zaf"}],
               "provider_ids": {"api_football": "1489369"}}]
    opta = {"matchDate": [{"match": [{"id": "4tcpns1nwyc0jtpucgzj9dp90",
            "homeContestantId": "4vofb84dzb5fyc81n2ssws6ah", "awayContestantId": "xmip8t9f2kefltjkraxzsxl9"}]}]}
    r = build_event_crosswalk({"params": {"teams": teams, "events": events, "opta_schedule": opta}})["data"]
    assert r["normalized_items"][0]["provider_ids"]["opta"] == "4tcpns1nwyc0jtpucgzj9dp90"
    assert r["provider_summary"]["opta"] == 1


def test_build_player_crosswalk_sportradar():
    teams = [{"_id": "urn:machina:sport:soccer:team:belgium:bel", "name": "Belgium", "country": "Belgium",
              "provider_ids": {"api_football": "1", "sportradar": "sr:competitor:4717"}}]
    af_squads = [{"response": [{"team": {"id": 1}, "players": [{"id": "100", "name": "Axel Witsel"}]}]}]
    af_players = [{"response": [{"player": {"id": 100, "name": "Axel Witsel", "firstname": "Axel",
                  "lastname": "Witsel", "birth": {"date": "1989-01-12"}}}]}]
    sr = [{"competitor": {"id": "sr:competitor:4717"}, "players": [{"id": "sr:player:35612", "name": "Witsel, Axel"}]}]
    r = build_player_crosswalk({"params": {"teams": teams, "af_squads": af_squads,
            "af_players": af_players, "sportradar_rosters": sr}})["data"]
    d = r["normalized_items"][0]
    assert d["provider_ids"]["sportradar"] == "sr:player:35612"
    assert d["provider_ids"]["api_football"] == "100"


class TestLinkMarketEntities:
    def _teams(self):
        return [
            {"_id": "urn:machina:sport:soccer:team:brazil:bra", "name": "Brazil"},
            {"_id": "urn:machina:sport:soccer:team:haiti:hti", "name": "Haiti"},
            {"_id": "urn:machina:sport:soccer:team:czech-republic:cze", "name": "Czech Republic"},
            {"_id": "urn:machina:sport:soccer:team:south-africa:zaf", "name": "South Africa"},
        ]

    def _events(self):
        return [{"_id": "urn:machina:sport:soccer:event:brazil-vs-haiti:20260619:wor",
                 "sport:competitors": [{"@id": "urn:machina:sport:soccer:team:brazil:bra"},
                                       {"@id": "urn:machina:sport:soccer:team:haiti:hti"}]}]

    def test_game_market_links_teams_and_event(self):
        markets = [{"cache_id": "kalshi:x", "title": "Brazil vs Haiti Winner?",
                    "slug": "KXWCGAME-26JUN19BRAHTI-BRA", "outcomes": [{"name": "Brazil"}, {"name": "No"}]}]
        r = link_market_entities({"params": {"markets": markets, "teams": self._teams(), "events": self._events()}})["data"]
        m = r["normalized_markets"][0]
        assert m["competition_urn"] == "urn:machina:sport:soccer:competition:fifa-world-cup-2026:wor"
        assert set(m["related_team_urns"]) == {"urn:machina:sport:soccer:team:brazil:bra", "urn:machina:sport:soccer:team:haiti:hti"}
        assert m["event_urn"] == "urn:machina:sport:soccer:event:brazil-vs-haiti:20260619:wor"

    def test_outright_market_single_team_no_event(self):
        markets = [{"cache_id": "poly:y", "title": "Will Brazil win the 2026 FIFA World Cup?", "slug": "", "outcomes": []}]
        r = link_market_entities({"params": {"markets": markets, "teams": self._teams(), "events": self._events()}})["data"]
        m = r["normalized_markets"][0]
        assert m["related_team_urns"] == ["urn:machina:sport:soccer:team:brazil:bra"]
        assert m["event_urn"] is None

    def test_alias_czechia_matches_czech_republic(self):
        markets = [{"cache_id": "k:z", "title": "Will Czechia advance?", "slug": "", "outcomes": []}]
        r = link_market_entities({"params": {"markets": markets, "teams": self._teams(), "events": self._events()}})["data"]
        assert r["normalized_markets"][0]["related_team_urns"] == ["urn:machina:sport:soccer:team:czechia:cze"]

    def test_no_team_market_empty(self):
        markets = [{"cache_id": "k:w", "title": "2026 World Cup - Top Goalscorer", "slug": "", "outcomes": []}]
        r = link_market_entities({"params": {"markets": markets, "teams": self._teams(), "events": self._events()}})["data"]
        assert r["normalized_markets"][0]["related_team_urns"] == []
        assert r["normalized_markets"][0]["event_urn"] is None


class TestMarketSnapshotsAndMovers:
    def test_snapshot_id_is_hourly_and_slim(self):
        markets = [{"cache_id": "kalshi:x", "source": "kalshi", "title": "Brazil vs Haiti Winner?",
                    "fetched_at": "2026-06-06T15:17:27.989043Z",
                    "outcomes": [{"name": "Brazil", "price": 0.9}, {"name": "No", "price": 0.1}],
                    "volume": 100, "event_urn": "urn:e", "related_team_urns": ["urn:t"]}]
        r = build_market_snapshots({"params": {"markets": markets}})["data"]
        s = r["snapshots"][0]
        assert s["metadata"]["snapshot_id"] == "kalshi:x:2026-06-06T15"
        assert s["primary_name"] == "Brazil" and s["primary_price"] == 0.9
        assert s["ts"] == "2026-06-06T15:17:27.989043Z"

    def test_movers_rank_by_abs_delta(self):
        markets = [
            {"cache_id": "m1", "title": "A", "source": "kalshi", "outcomes": [{"name": "Yes", "price": 0.90}]},
            {"cache_id": "m2", "title": "B", "source": "poly", "outcomes": [{"name": "Yes", "price": 0.50}]},
        ]
        snaps = [
            {"cache_id": "m1", "ts": "2026-06-06T10:00:00Z", "primary_price": 0.88},
            {"cache_id": "m1", "ts": "2026-06-06T08:00:00Z", "primary_price": 0.70},  # earliest = baseline
            {"cache_id": "m2", "ts": "2026-06-06T09:00:00Z", "primary_price": 0.49},
        ]
        r = compute_market_movers({"params": {"markets": markets, "snapshots": snaps, "limit": 10}})["data"]
        assert r["movers"][0]["cache_id"] == "m1"
        assert r["movers"][0]["price_then"] == 0.70
        assert r["movers"][0]["delta"] == 0.2
        assert r["movers"][1]["cache_id"] == "m2"
        assert r["movers"][1]["delta"] == 0.01

    def test_movers_skips_markets_without_baseline(self):
        markets = [{"cache_id": "new", "title": "N", "source": "kalshi", "outcomes": [{"name": "Yes", "price": 0.5}]}]
        r = compute_market_movers({"params": {"markets": markets, "snapshots": [], "limit": 10}})["data"]
        assert r["movers"] == []


class TestCoverageCadence:
    def _ev(self, urn, start, status="NS", fid=None):
        d = {"_id": urn, "schema:startDate": start, "sport:status": status}
        if fid:
            d["provider_ids"] = {"api_football": fid}
        return d

    def test_coverage_signals_phases(self):
        from datetime import datetime, timedelta, timezone
        now = datetime.now(timezone.utc)
        iso = lambda dt: dt.isoformat()
        events = [
            self._ev("urn:live-window", iso(now - timedelta(minutes=30))),     # kicked off 30m ago → live
            self._ev("urn:live-status", iso(now - timedelta(minutes=160)), "ET"),  # explicit in-play → live
            self._ev("urn:upcoming", iso(now + timedelta(hours=2))),           # upcoming 24h
            self._ev("urn:done", iso(now - timedelta(hours=4))),               # finished window
            self._ev("urn:far", iso(now + timedelta(days=3))),                 # neither
        ]
        r = compute_coverage_signals({"params": {"events": events}})["data"]
        assert r["has_live"] is True
        assert set(r["live_event_urns"]) == {"urn:live-window", "urn:live-status"}
        assert r["live_count"] == 2
        assert r["upcoming_24h"] == 1
        assert r["recent_done"] == 1

    def test_coverage_signals_none_live(self):
        from datetime import datetime, timedelta, timezone
        now = datetime.now(timezone.utc)
        events = [self._ev("urn:far", (now + timedelta(days=5)).isoformat())]
        r = compute_coverage_signals({"params": {"events": events}})["data"]
        assert r["has_live"] is False and r["live_event_urns"] == []

    def test_coverage_signals_demotes_stale_regular_time_status(self):
        from datetime import datetime, timedelta, timezone
        now = datetime.now(timezone.utc)
        events = [
            {
                **self._ev("urn:stale", (now - timedelta(hours=5)).isoformat(), "2H"),
                "live_score": {"home": 1, "away": 1, "elapsed": 90},
            }
        ]
        r = compute_coverage_signals({"params": {"events": events}})["data"]
        assert r["has_live"] is False
        assert r["live_event_urns"] == []
        assert r["recent_done"] == 1

    def test_apply_live_status_merges_score(self):
        events = [
            self._ev("urn:machina:sport:soccer:event:brazil-vs-haiti:20260620:wor",
                     "2026-06-20T00:30:00+00:00", "NS", fid="1489389"),
            self._ev("urn:other", "2026-06-21T00:00:00+00:00", "NS", fid="999"),
        ]
        live = {"response": [{"fixture": {"id": 1489389, "status": {"short": "2H", "elapsed": 67}},
                              "goals": {"home": 2, "away": 0}}]}
        r = apply_live_status({"params": {"events": events, "live_fixtures": live}})["data"]
        assert r["count"] == 1
        d = r["normalized_items"][0]
        assert d["_id"].endswith("brazil-vs-haiti:20260620:wor")
        assert d["sport:status"] == "2H"
        assert d["live_score"] == {"home": 2, "away": 0, "elapsed": 67}
        assert d["metadata"]["event_urn"].endswith("brazil-vs-haiti:20260620:wor")

    def test_finalize_stale_live_events_marks_regular_time_docs_ft(self):
        assert callable(finalize_stale_live_events)
        from datetime import datetime, timedelta, timezone
        now = datetime.now(timezone.utc)
        events = [
            {
                **self._ev("urn:stale", (now - timedelta(hours=5)).isoformat(), "2H", fid="1489389"),
                "live_score": {"home": 1, "away": 1, "elapsed": 90},
            },
            {
                **self._ev("urn:extra-time", (now - timedelta(minutes=160)).isoformat(), "ET", fid="1489390"),
                "live_score": {"home": 1, "away": 1, "elapsed": 105},
            },
        ]
        r = finalize_stale_live_events({"params": {"events": events}})["data"]
        assert r["count"] == 1
        d = r["normalized_items"][0]
        assert d["_id"] == "urn:stale"
        assert d["sport:status"] == "FT"
        assert d["live_score"] == {"home": 1, "away": 1}
        assert d["metadata"]["event_urn"] == "urn:stale"

    def test_live_writers_overwrite_stray_metadata(self):
        # Regression: a loaded value carrying a stray/empty `metadata` must be
        # overwritten with the canonical {event_urn}, else the (metadata, name)
        # upsert forks a duplicate event doc (observed: Colombia vs Portugal).
        from datetime import datetime, timedelta, timezone
        now = datetime.now(timezone.utc)
        live_ev = self._ev("urn:machina:sport:soccer:event:brazil-vs-haiti:20260620:wor",
                            "2026-06-20T00:30:00+00:00", "NS", fid="1489389")
        live_ev["metadata"] = {}
        live = {"response": [{"fixture": {"id": 1489389, "status": {"short": "2H", "elapsed": 67}},
                              "goals": {"home": 2, "away": 0}}]}
        d = apply_live_status({"params": {"events": [live_ev], "live_fixtures": live}})["data"]["normalized_items"][0]
        assert d["metadata"] == {"event_urn": "urn:machina:sport:soccer:event:brazil-vs-haiti:20260620:wor"}

        stale_ev = {
            **self._ev("urn:stale", (now - timedelta(hours=5)).isoformat(), "2H", fid="1489389"),
            "live_score": {"home": 1, "away": 1, "elapsed": 90},
            "metadata": {},
        }
        d = finalize_stale_live_events({"params": {"events": [stale_ev]}})["data"]["normalized_items"][0]
        assert d["metadata"] == {"event_urn": "urn:stale"}


def _ranking(power, gpg=1.4, conf=0.8, source="results"):
    return {"power_score": power, "breakdown": {"attack_score": power, "defense_score": power},
            "metrics": {"goals_per_game": gpg}, "confidence": conf, "data_source": source}


class TestComputeMatchProbabilities:
    def test_probabilities_sum_to_one(self):
        r = compute_match_probabilities({"params": {
            "home_ranking": _ranking(0.6), "away_ranking": _ranking(0.6),
            "xg_params": {"home_advantage": 0.0}}})["data"]
        p = r["probabilities"]
        assert abs(p["home_win"] + p["draw"] + p["away_win"] - 1.0) < 1e-3
        assert abs(p["over_2_5"] + p["under_2_5"] - 1.0) < 1e-3
        assert r["disclaimer"]

    def test_symmetry_equal_rankings_no_home_adv(self):
        p = compute_match_probabilities({"params": {
            "home_ranking": _ranking(0.6), "away_ranking": _ranking(0.6),
            "xg_params": {"home_advantage": 0.0}}})["data"]["probabilities"]
        assert abs(p["home_win"] - p["away_win"]) < 1e-9

    def test_favorite_ordering(self):
        r = compute_match_probabilities({"params": {
            "home_ranking": _ranking(0.95, gpg=2.2, conf=1.0),
            "away_ranking": _ranking(0.1, gpg=0.6, conf=1.0)}})["data"]
        assert r["probabilities"]["home_win"] > r["probabilities"]["away_win"]
        assert r["home_expected_goals"] > r["away_expected_goals"]

    def test_rho_raises_draw_mass(self):
        base = {"home_ranking": _ranking(0.6), "away_ranking": _ranking(0.6),
                "xg_params": {"home_advantage": 0.0}}
        d0 = compute_match_probabilities({"params": dict(base, rho=0.0)})["data"]["probabilities"]["draw"]
        dn = compute_match_probabilities({"params": dict(base, rho=-0.15)})["data"]["probabilities"]["draw"]
        assert dn > d0

    def test_rho_clamped(self):
        r = compute_match_probabilities({"params": {
            "home_ranking": _ranking(0.6), "away_ranking": _ranking(0.6), "rho": -5.0}})["data"]
        assert r["correlation_rho"] == -0.20


class TestComputePowerRanking:
    FIX = [
        {"fixture": {"id": "1", "status": {"short": "FT"}},
         "teams": {"home": {"name": "Aland"}, "away": {"name": "Bland"}}, "goals": {"home": 3, "away": 0}},
        {"fixture": {"id": "2", "status": {"short": "FT"}},
         "teams": {"home": {"name": "Aland"}, "away": {"name": "Cland"}}, "goals": {"home": 2, "away": 1}},
        {"fixture": {"id": "3", "status": {"short": "FT"}},
         "teams": {"home": {"name": "Bland"}, "away": {"name": "Cland"}}, "goals": {"home": 0, "away": 2}},
    ]

    def test_winner_outranks_loser(self):
        rk = compute_power_ranking({"params": {"finished_fixtures": self.FIX,
                                               "min_games_full_confidence": 2}})["data"]["rankings"]
        order = [r["team_name"] for r in rk]
        assert order.index("Aland") < order.index("Bland")
        for r in rk:
            assert 0.0 <= r["power_score"] <= 1.0
        assert [r["rank"] for r in rk] == list(range(1, len(rk) + 1))

    def test_degenerate_single_team(self):
        one = [self.FIX[0]]
        rk = compute_power_ranking({"params": {"finished_fixtures": one}})["data"]["rankings"]
        for r in rk:
            assert 0.0 <= r["power_score"] <= 1.0  # no divide-by-zero

    def test_bootstrap_blend(self):
        seed = [{"team_urn": _module._machina_team_urn("Aland"), "team_name": "Aland", "seed_rating": 0.9}]
        rk = compute_power_ranking({"params": {"finished_fixtures": [self.FIX[0]],
                                               "min_games_full_confidence": 5, "seed_ratings": seed}})["data"]
        aland = [r for r in rk["rankings"] if r["team_name"] == "Aland"][0]
        assert aland["data_source"] == "blend"
        assert aland["confidence"] < 1.0

    def test_seed_only_team_when_no_games(self):
        seed = [{"team_urn": "urn:machina:sport:soccer:team:dland:dla", "team_name": "Dland", "seed_rating": 0.7}]
        rk = compute_power_ranking({"params": {"finished_fixtures": self.FIX, "seed_ratings": seed}})["data"]
        dland = [r for r in rk["rankings"] if r["team_name"] == "Dland"][0]
        assert dland["data_source"] == "seed"
        assert dland["power_score"] == 0.7

    def test_default_min_games_full_confidence_after_group_stage(self):
        # Default min_games is 3: a COMPLETED group stage (3 games) yields full
        # results confidence so the pre-tournament FIFA seed washes out
        # (data_source "results", blend_w = 1.0) for the knockout phase.
        fix = self.FIX + [
            {"fixture": {"id": "4", "status": {"short": "FT"}},
             "teams": {"home": {"name": "Aland"}, "away": {"name": "Dland"}}, "goals": {"home": 1, "away": 1}},
        ]  # Aland now has 3 games (fixtures 1, 2, 4) — a full group stage.
        seed = [{"team_urn": _module._machina_team_urn("Aland"), "team_name": "Aland", "seed_rating": 0.9}]
        rk = compute_power_ranking({"params": {"finished_fixtures": fix, "seed_ratings": seed}})["data"]
        assert rk["min_games_full_confidence"] == 3
        aland = [r for r in rk["rankings"] if r["team_name"] == "Aland"][0]
        assert aland["games"] == 3
        assert aland["data_source"] == "results"
        assert aland["confidence"] == 1.0


class TestForecastAudit:
    PERFECT = {"probabilities": {"home_win": 1, "draw": 0, "away_win": 0, "over_2_5": 1, "under_2_5": 0},
               "most_likely_score": "2-0", "_id": "e1"}
    WORST = {"probabilities": {"home_win": 0, "draw": 0, "away_win": 1}, "most_likely_score": "0-2", "_id": "e2"}

    def test_perfect_prediction(self):
        a = compute_forecast_audit({"params": {"mode": "single", "forecast": self.PERFECT,
                                               "actual_result": {"home_goals": 2, "away_goals": 0}}})["data"]["audit_result"]
        assert a["brier_scores"]["combined_1x2"] == 0.0
        assert a["calibration"]["prediction_correct"] is True
        assert a["exact_score_correct"] is True

    def test_worst_prediction(self):
        a = compute_forecast_audit({"params": {"mode": "single", "forecast": self.WORST,
                                               "actual_result": {"home_goals": 2, "away_goals": 0}}})["data"]["audit_result"]
        assert abs(a["brier_scores"]["combined_1x2"] - (1 + 0 + 1) / 3) < 1e-3
        assert a["calibration"]["prediction_correct"] is False

    def test_calibration_bin(self):
        fc = {"probabilities": {"home_win": 0.55, "draw": 0.25, "away_win": 0.20}, "most_likely_score": "1-0", "_id": "e3"}
        a = compute_forecast_audit({"params": {"mode": "single", "forecast": fc,
                                               "actual_result": {"home_goals": 1, "away_goals": 0}}})["data"]["audit_result"]
        assert a["calibration"]["calibration_bin"] == 5
        assert a["calibration"]["calibration_bin_label"] == "50-60%"

    def test_batch_matches_by_fixture_id(self):
        fc = dict(self.PERFECT, provider_ids={"api_football": "111"})
        fixtures = [{"fixture": {"id": 111, "status": {"short": "FT"}}, "goals": {"home": 2, "away": 0}}]
        r = compute_forecast_audit({"params": {"mode": "batch", "forecasts": [fc],
                                               "finished_fixtures": fixtures}})["data"]
        assert r["count"] == 1

    def test_batch_dedupes_legacy_czech_alias_forecasts_by_fixture(self):
        forecasts = [
            dict(self.PERFECT, _id="urn:machina:sport:soccer:event:czech-republic-vs-spain:20260612:wor",
                 provider_ids={"api_football": "111"}),
            dict(self.PERFECT, _id="urn:machina:sport:soccer:event:czechia-vs-spain:20260612:wor",
                 provider_ids={"api_football": "111"}),
        ]
        fixtures = [{"fixture": {"id": 111, "status": {"short": "FT"}}, "goals": {"home": 2, "away": 0}}]
        result = compute_forecast_audit({"params": {
            "mode": "batch", "forecasts": forecasts, "finished_fixtures": fixtures,
        }})["data"]

        assert result["count"] == 1
        assert result["audits"][0]["_id"] == "urn:machina:sport:soccer:event:czechia-vs-spain:20260612:wor"

    def test_aggregate_baseline_and_sample_gate(self):
        audits = []
        for _ in range(3):
            audits.append(compute_forecast_audit({"params": {"mode": "single", "forecast": self.PERFECT,
                                                             "actual_result": {"home_goals": 2, "away_goals": 0}}})["data"]["audit_result"])
        rep = compute_forecast_audit({"params": {"mode": "aggregate", "audit_results": audits}})["data"]["backtesting_report"]
        assert rep["brier_scores"]["is_better_than_random"] is True
        assert rep["sample_size_sufficient"] is False  # only 3 < 50

    def test_aggregate_dedupes_legacy_alias_audits_by_fixture(self):
        canonical = compute_forecast_audit({"params": {
            "mode": "single",
            "forecast": dict(self.PERFECT,
                             _id="urn:machina:sport:soccer:event:czechia-vs-spain:20260612:wor",
                             provider_ids={"api_football": "111"}),
            "actual_result": {"home_goals": 2, "away_goals": 0},
        }})["data"]["audit_result"]
        legacy = dict(canonical, _id="urn:machina:sport:soccer:event:czech-republic-vs-spain:20260612:wor",
                      event_urn="urn:machina:sport:soccer:event:czech-republic-vs-spain:20260612:wor",
                      brier_scores=dict(canonical["brier_scores"], combined_1x2=0.5))

        forward = compute_forecast_audit({"params": {
            "mode": "aggregate", "audit_results": [legacy, canonical],
        }})["data"]["backtesting_report"]
        reverse = compute_forecast_audit({"params": {
            "mode": "aggregate", "audit_results": [canonical, legacy],
        }})["data"]["backtesting_report"]

        assert forward == reverse
        assert forward["sample_size"] == 1
        assert forward["brier_scores"]["avg_1x2"] == 0.0


class TestModelVsMarketEdge:
    def test_gap_math(self):
        r = compute_model_vs_market_edge({"params": {
            "model_probabilities": {"home_win": 0.60, "draw": 0.25, "away_win": 0.15},
            "market_outcomes": [{"name": "Aland", "price": 0.50}, {"name": "Draw", "price": 0.25}],
            "home_team": "Aland", "away_team": "Bland", "min_gap_bps": 100}})["data"]
        hw = [g for g in r["gaps"] if g["outcome"] == "home_win"][0]
        assert hw["gap_bps"] == 1000
        assert hw["model_richer"] is True
        assert r["disclaimer"]

    def test_zero_price_skipped_and_threshold(self):
        r = compute_model_vs_market_edge({"params": {
            "model_probabilities": {"home_win": 0.51, "away_win": 0.49},
            "market_outcomes": [{"name": "Aland", "price": 0.0}, {"name": "Bland", "price": 0.50}],
            "home_team": "Aland", "away_team": "Bland", "min_gap_bps": 100}})["data"]
        # Aland skipped (price 0); Bland gap = |0.49-0.50| = 100 bps -> below threshold filtered
        assert all(g["outcome"] != "home_win" for g in r["gaps"])


class TestDetectMarketEdgesBackwardCompat:
    def test_no_forecasts_param_unchanged(self):
        r = detect_market_edges({"params": {"cached_markets": []}})["data"]
        assert "edge_candidates" in r and r["count"] == 0

    def test_forecasts_append_model_vs_market(self):
        cached = [{"cache_id": "kalshi:x", "event_urn": "urn:ev:1", "source": "kalshi",
                   "source_event_id": "x", "title": "Aland vs Bland",
                   "outcomes": [{"name": "Aland", "price": 0.50}]}]
        forecasts = [{"_id": "urn:ev:1", "probabilities": {"home_win": 0.70, "draw": 0.2, "away_win": 0.1},
                      "home_team": {"name": "Aland"}, "away_team": {"name": "Bland"}}]
        r = detect_market_edges({"params": {"cached_markets": cached, "forecasts": forecasts,
                                            "min_edge_bps": 100}})["data"]
        mvm = [c for c in r["edge_candidates"] if c["candidate_type"] == "model_vs_market"]
        assert len(mvm) == 1 and mvm[0]["edge_bps"] == 2000

    def test_model_vs_market_matches_by_team_pair_without_event_urn(self):
        # Market has NO event_urn, only related_team_urns -> still joins by pair.
        cached = [{"cache_id": "kalshi:y", "source": "kalshi", "source_event_id": "y",
                   "title": "Aland vs Bland", "related_team_urns": ["urn:t:bla", "urn:t:ala"],
                   "outcomes": [{"name": "Aland", "price": 0.50}]}]
        forecasts = [{"_id": "urn:ev:2", "probabilities": {"home_win": 0.70, "draw": 0.2, "away_win": 0.1},
                      "home_team": {"name": "Aland", "urn": "urn:t:ala"},
                      "away_team": {"name": "Bland", "urn": "urn:t:bla"}}]
        r = detect_market_edges({"params": {"cached_markets": cached, "forecasts": forecasts,
                                            "min_edge_bps": 100}})["data"]
        mvm = [c for c in r["edge_candidates"] if c["candidate_type"] == "model_vs_market"]
        assert len(mvm) == 1 and mvm[0]["edge_bps"] == 2000


def test_build_event_forecasts_from_index():
    event = {"_id": "urn:machina:sport:soccer:event:aland-vs-bland:20260612:wor",
             "schema:startDate": "2026-06-12T18:00:00+00:00",
             "provider_ids": {"api_football": "555"},
             "sport:competitors": [
                 {"@id": "urn:machina:sport:soccer:team:aland:ala", "name": "Aland", "sport:qualifier": "home"},
                 {"@id": "urn:machina:sport:soccer:team:bland:bla", "name": "Bland", "sport:qualifier": "away"}]}
    team_index = {"urn:machina:sport:soccer:team:aland:ala": _ranking(0.8, conf=1.0),
                  "urn:machina:sport:soccer:team:bland:bla": _ranking(0.3, conf=1.0)}
    r = build_event_forecasts({"params": {"events": [event], "team_index": team_index}})["data"]
    assert r["count"] == 1
    fc = r["forecasts"][0]
    assert fc["_id"] == event["_id"]
    assert fc["metadata"]["event_urn"] == event["_id"]
    assert abs(sum([fc["probabilities"]["home_win"], fc["probabilities"]["draw"],
                    fc["probabilities"]["away_win"]]) - 1.0) < 1e-3
    assert fc["disclaimer"]


def test_build_event_forecasts_dedupes_czech_alias_events_deterministically():
    old_urn = "urn:machina:sport:soccer:event:czech-republic-vs-spain:20260612:wor"
    new_urn = "urn:machina:sport:soccer:event:czechia-vs-spain:20260612:wor"
    old_team = "urn:machina:sport:soccer:team:czech-republic:cze"
    new_team = "urn:machina:sport:soccer:team:czechia:cze"
    spain = "urn:machina:sport:soccer:team:spain:esp"
    events = [
        {"_id": old_urn, "provider_ids": {"api_football": "555"}, "sport:competitors": [
            {"@id": old_team, "name": "Czech Republic", "sport:qualifier": "home"},
            {"@id": spain, "name": "Spain", "sport:qualifier": "away"},
        ]},
        {"_id": new_urn, "provider_ids": {"api_football": "555"}, "sport:competitors": [
            {"@id": new_team, "name": "Czechia", "sport:qualifier": "home"},
            {"@id": spain, "name": "Spain", "sport:qualifier": "away"},
        ]},
    ]
    team_index = {new_team: _ranking(0.7), spain: _ranking(0.6)}

    forward = build_event_forecasts({"params": {"events": events, "team_index": team_index}})["data"]
    reverse = build_event_forecasts({"params": {"events": list(reversed(events)), "team_index": team_index}})["data"]

    assert forward["count"] == reverse["count"] == 1
    assert forward["forecasts"][0]["_id"] == reverse["forecasts"][0]["_id"] == new_urn
    assert forward["forecasts"][0]["home_team"]["urn"] == new_team


def test_event_alias_canonicalization_uses_shared_alias_map_for_both_sides():
    assert _module._canonical_event_urn(
        "urn:machina:sport:soccer:event:korea-republic-vs-czech-republic:20260612:wor"
    ) == "urn:machina:sport:soccer:event:south-korea-vs-czechia:20260612:wor"


def test_normalize_fifa_seed_band_and_order():
    r = normalize_fifa_seed({"params": {"rankings": [
        {"team_name": "Strongland", "points": 2000},
        {"team_name": "Midland", "points": 1500},
        {"team_name": "Weakland", "points": 1000}]}})["data"]
    seeds = {s["team_name"]: s["seed_rating"] for s in r["seed_ratings"]}
    assert seeds["Strongland"] == 0.8 and seeds["Weakland"] == 0.2  # [0.2, 0.8] band
    assert seeds["Strongland"] > seeds["Midland"] > seeds["Weakland"]
    assert r["count"] == 3
    assert r["basis"] == "points"


def test_normalize_fifa_seed_rank_fallback():
    # No points -> fall back to rank (1 = strongest -> top of band).
    r = normalize_fifa_seed({"params": {"rankings": [
        {"team_name": "Topland", "rank": 1},
        {"team_name": "Midland", "rank": 25},
        {"team_name": "Lowland", "rank": 50}]}})["data"]
    seeds = {s["team_name"]: s["seed_rating"] for s in r["seed_ratings"]}
    assert r["basis"] == "rank"
    assert seeds["Topland"] == 0.8 and seeds["Lowland"] == 0.2
    assert seeds["Topland"] > seeds["Midland"] > seeds["Lowland"]


def test_normalize_fifa_seed_resolves_canonical_urn_from_teams():
    # A name variant resolves to the canonical crosswalk URN, not a re-derived one.
    r = normalize_fifa_seed({"params": {
        "rankings": [{"team_name": "South Korea", "rank": 1}, {"team_name": "Japan", "rank": 2}],
        "teams": [{"team_name": "South Korea", "team_urn": "urn:machina:sport:soccer:team:korea-republic:kor"},
                  {"team_name": "Japan", "team_urn": "urn:machina:sport:soccer:team:japan:jpn"}]}})["data"]
    urns = {s["team_name"]: s["team_urn"] for s in r["seed_ratings"]}
    assert urns["South Korea"] == "urn:machina:sport:soccer:team:south-korea:kor"


NOW = "2026-06-13T12:00:00Z"


def _ev_pm(urn, start, status="NS", enriched=None):
    d = {"_id": urn, "schema:startDate": start, "sport:status": status}
    if enriched:
        d["prematch_research_at"] = enriched
    return d


class TestSelectPrematchFixtures:
    def test_finished_and_long_past_excluded(self):
        events = [
            _ev_pm("a", "2026-06-13T14:00:00Z"),                 # +2h upcoming
            _ev_pm("b", "2026-06-12T12:00:00Z", status="FT"),   # finished
            _ev_pm("c", "2026-06-13T00:00:00Z"),                 # kicked off 12h ago
        ]
        r = select_prematch_fixtures({"params": {"events": events, "now_iso": NOW}})["data"]
        urns = [f["_id"] for f in r["fixtures"]]
        assert urns == ["a"]

    def test_nearest_kickoff_first(self):
        events = [
            _ev_pm("far", "2026-06-20T12:00:00Z"),
            _ev_pm("near", "2026-06-13T15:00:00Z"),
            _ev_pm("mid", "2026-06-15T12:00:00Z"),
        ]
        r = select_prematch_fixtures({"params": {"events": events, "now_iso": NOW}})["data"]
        assert [f["_id"] for f in r["fixtures"]] == ["near", "mid", "far"]

    def test_countdown_tier_staleness(self):
        # Imminent (+2h, <24h tier -> 2h interval): enriched 1h ago = not due; 3h ago = due.
        fresh = _ev_pm("fresh", "2026-06-13T14:00:00Z", enriched="2026-06-13T11:00:00Z")  # 1h ago
        stale = _ev_pm("stale", "2026-06-13T14:00:00Z", enriched="2026-06-13T08:00:00Z")  # 4h ago
        r = select_prematch_fixtures({"params": {"events": [fresh, stale], "now_iso": NOW}})["data"]
        assert [f["_id"] for f in r["fixtures"]] == ["stale"]

    def test_far_fixture_longer_interval(self):
        # +8d (>168h tier -> 72h interval): enriched 2 days ago = NOT due.
        ev = _ev_pm("x", "2026-06-21T12:00:00Z", enriched="2026-06-11T12:00:00Z")
        r = select_prematch_fixtures({"params": {"events": [ev], "now_iso": NOW}})["data"]
        assert r["count"] == 0

    def test_force_and_limit(self):
        events = [_ev_pm(str(i), "2026-06-1%dT12:00:00Z" % (4 + i), enriched=NOW) for i in range(5)]
        # All enriched "now" -> none due normally; force overrides; limit caps.
        r = select_prematch_fixtures({"params": {"events": events, "now_iso": NOW, "force": True, "limit": 2}})["data"]
        assert r["count"] == 2


class TestFuzzyTeamMatch:
    INDEX = [("brazil", "u:bra"), ("morocco", "u:mar"), ("iran", "u:irn"),
             ("iraq", "u:irq"), ("england", "u:eng"), ("croatia", "u:cro")]

    def test_exact_pair_unchanged(self):
        assert _match_team_urns("brazil-vs-morocco-winner", self.INDEX) == ["u:bra", "u:mar"]

    def test_iran_does_not_match_iraq(self):
        # Exact finds iran; fuzzy must NOT add iraq (ratio 0.75 < 0.88).
        assert _match_team_urns("iran-winner", self.INDEX) == ["u:irn"]

    def test_fuzzy_fills_typo(self):
        # "ngland" misses exact; fuzzy fills england alongside exact croatia.
        out = _match_team_urns("ngland-vs-croatia", self.INDEX)
        assert set(out) == {"u:eng", "u:cro"}


def test_build_event_forecasts_skips_unknown_team():
    event = {"_id": "urn:ev:z", "sport:competitors": [
        {"@id": "urn:unknown:a", "name": "A", "sport:qualifier": "home"},
        {"@id": "urn:unknown:b", "name": "B", "sport:qualifier": "away"}]}
    r = build_event_forecasts({"params": {"events": [event], "team_index": {}}})["data"]
    assert r["count"] == 0 and "urn:ev:z" in r["skipped"]


class TestMarketDataQuality:
    def test_degenerate_kalshi_outright_flagged(self):
        # Sparse outright payload (yes_bid 100c / no_bid 98c) -> Yes 1.0 / No 0.98 (sum 1.98).
        rec = {"ticker": "KXMENWORLDCUP-26-JP", "title": "Will the Japan win the 2026 Men's World Cup?",
               "event_ticker": "KXMENWORLDCUP-26", "yes_bid": 100, "no_bid": 98, "volume": 123}
        m = _module._normalize_record("kalshi", rec, "2026-06-06T00:00:00Z")
        assert m["price_quality"] == "unreliable"
        assert any("unreliable" in n.lower() for n in m["resolution_risk_notes"])

    def test_normal_binary_ok_and_spread_computed(self):
        rec = {"ticker": "KXWCGAME-X-ENG", "title": "England vs Croatia Winner?",
               "yes_sub_title": "England", "yes_bid_dollars": "0.56",
               "yes_ask_dollars": "0.57", "no_bid_dollars": "0.43"}
        m = _module._normalize_record("kalshi", rec, "2026-06-06T00:00:00Z")
        assert m["price_quality"] == "ok"
        assert m["spread"] == 0.01

    def test_movers_skips_unreliable(self):
        markets = [
            {"cache_id": "kalshi:JP", "source": "kalshi", "price_quality": "unreliable",
             "outcomes": [{"name": "Yes", "price": 1.0}], "title": "Japan win WC"},
            {"cache_id": "kalshi:G", "source": "kalshi", "price_quality": "ok",
             "outcomes": [{"name": "Brazil", "price": 0.6}], "title": "Brazil vs X"},
        ]
        snaps = [{"cache_id": "kalshi:JP", "ts": "2026-06-06T10:00:00", "primary_price": 0.02},
                 {"cache_id": "kalshi:G", "ts": "2026-06-06T10:00:00", "primary_price": 0.5}]
        r = compute_market_movers({"params": {"markets": markets, "snapshots": snaps, "limit": 10}})["data"]
        cids = [m["cache_id"] for m in r["movers"]]
        assert "kalshi:JP" not in cids and "kalshi:G" in cids

    def test_edges_exclude_unreliable(self):
        cached = [{"cache_id": "kalshi:JP", "source": "kalshi", "source_event_id": "KXMENWORLDCUP-26",
                   "price_quality": "unreliable", "title": "Japan win WC",
                   "outcomes": [{"name": "Yes", "price": 1.0}]}]
        r = detect_market_edges({"params": {"cached_markets": cached}})["data"]
        assert r["count"] == 0

    def test_snapshots_skip_unreliable(self):
        markets = [
            {"cache_id": "kalshi:JP", "source": "kalshi", "price_quality": "unreliable",
             "fetched_at": "2026-06-06T20:00:00Z", "outcomes": [{"name": "Yes", "price": 1.0}]},
            {"cache_id": "kalshi:G", "source": "kalshi", "price_quality": "ok",
             "fetched_at": "2026-06-06T20:00:00Z", "outcomes": [{"name": "Brazil", "price": 0.6}]},
        ]
        r = build_market_snapshots({"params": {"markets": markets}})["data"]
        cids = [s["cache_id"] for s in r["snapshots"]]
        assert cids == ["kalshi:G"]


def test_standings_separates_third_place_ranking():
    af = {"response": [{"league": {"standings": [
        [{"rank": 1, "group": "Group A", "team": {"id": 1, "name": "Mexico"}, "all": {}, "points": 0}],
        [{"rank": 1, "group": "Ranking of third-placed teams", "team": {"id": 2, "name": "Foo"}, "all": {}, "points": 0}],
    ]}}]}
    r = normalize_standings({"params": {"af": af, "league_id": "1", "season": "2026"}})["data"]
    assert r["group_count"] == 1
    assert len(r["groups"]) == 1 and r["groups"][0]["group"] == "Group A"
    assert len(r["third_place_ranking"]) == 1


def _sig_forecast(probs=None, confidence=0.8, data_source="results", flags=None):
    return {"_id": "urn:ev:1", "schema:startDate": "2026-06-13T22:00:00+00:00",
            "home_team": {"name": "Brazil", "urn": "u:bra"},
            "away_team": {"name": "Morocco", "urn": "u:mar"},
            "probabilities": probs or {"home_win": 0.60, "draw": 0.25, "away_win": 0.15},
            "confidence": confidence, "data_source": data_source, "flags": flags or []}


def _ok(source, name, price, liquidity=5000, spread=0.01):
    return {"source": source, "price_quality": "ok", "liquidity": liquidity, "spread": spread,
            "outcomes": [{"name": name, "price": price}]}


class TestComputeSignal:
    def test_value_pick_line_shop_devig_and_bankroll(self):
        markets = [_ok("kalshi", "Brazil", 0.55), _ok("polymarket", "Brazil", 0.50),
                   _ok("kalshi", "Draw", 0.30), _ok("kalshi", "Morocco", 0.22),
                   {"source": "kalshi", "price_quality": "unreliable", "outcomes": [{"name": "Brazil", "price": 0.01}]}]
        r = compute_signal({"params": {"forecast": _sig_forecast(), "markets": markets,
                                       "event_urn": "urn:ev:1", "bankroll": 1000}})["data"]
        sig = r["signal"]
        home = [l for l in sig["legs"] if l["outcome"] == "home_win"][0]
        assert home["best_price"] == 0.50 and home["best_venue"] == "polymarket"  # line-shop + unreliable ignored
        assert home["edge"] == 0.10 and home["ev_per_dollar"] == 0.20 and home["kelly_full"] == 0.20
        assert home["stake_pct"] == 5.0 and home["stake_amount"] == 50.0  # quarter-Kelly * 1000
        assert home["recommendation"] == "value"
        assert sig["vig_pct"] == 2.0  # 0.50+0.30+0.22 = 1.02
        assert r["top_pick"]["outcome"] == "home_win"
        assert "Value: back Brazil" in r["recommendation"]

    def test_no_edge(self):
        fc = _sig_forecast(probs={"home_win": 0.50, "draw": 0.27, "away_win": 0.23})
        r = compute_signal({"params": {"forecast": fc, "markets": [_ok("kalshi", "Brazil", 0.52)]}})["data"]
        leg = r["signal"]["legs"][0]
        assert leg["recommendation"] == "no_edge" and leg["kelly_full"] == 0.0
        assert r["top_pick"] is None

    def test_low_confidence_huge_edge_suppressed(self):
        fc = _sig_forecast(probs={"home_win": 0.90, "draw": 0.07, "away_win": 0.03},
                           confidence=0.15, data_source="seed")
        r = compute_signal({"params": {"forecast": fc, "markets": [_ok("kalshi", "Brazil", 0.50)]}})["data"]
        leg = r["signal"]["legs"][0]
        assert "edge_likely_model_noise" in leg["risk_flags"]
        assert "model_low_confidence" in leg["risk_flags"]
        assert r["top_pick"] is None  # noise leg never becomes the pick

    def test_empty_forecast_graceful(self):
        r = compute_signal({"params": {"forecast": {}, "markets": [_ok("kalshi", "Brazil", 0.5)]}})["data"]
        assert r["signal"] == {} and r["top_pick"] is None and r["warnings"]

    def test_kelly_matches_betting_formula(self):
        # (p - price)/(1 - price) — parity with the sports-skills betting skill.
        r = compute_signal({"params": {"forecast": _sig_forecast(), "markets": [_ok("kalshi", "Brazil", 0.50)]}})["data"]
        leg = r["signal"]["legs"][0]
        assert leg["kelly_full"] == round((0.60 - 0.50) / (1 - 0.50), 4)

    def test_signal_buckets_sparse_kalshi_legs(self):
        # End-to-end: sparse Kalshi legs (team in subtitle, "-TIE" ticker) normalize so
        # compute_signal buckets home/draw/away by the team-named YES outcome.
        recs = [
            {"ticker": "KXWCGAME-X-BRA", "title": "Brazil vs Morocco Winner?", "subtitle": "Brazil", "yes_bid": 50, "no_bid": 49},
            {"ticker": "KXWCGAME-X-MAR", "title": "Brazil vs Morocco Winner?", "subtitle": "Morocco", "yes_bid": 22, "no_bid": 77},
            {"ticker": "KXWCGAME-X-TIE", "title": "Brazil vs Morocco Winner?", "yes_bid": 28, "no_bid": 71},
        ]
        markets = [_module._normalize_record("kalshi", r, "2026-06-06T00:00:00Z") for r in recs]
        r = compute_signal({"params": {"forecast": _sig_forecast(), "markets": markets}})["data"]
        buckets = {l["outcome"]: l["best_price"] for l in r["signal"]["legs"]}
        assert buckets == {"home_win": 0.50, "away_win": 0.22, "draw": 0.28}
        assert r["top_pick"]["outcome"] == "home_win"


def test_kalshi_sparse_payload_names_team_from_subtitle():
    rec = {"ticker": "KXWCGAME-26JUN19SCOMAR-MAR", "title": "Scotland vs Morocco Winner?",
           "subtitle": "Morocco", "yes_bid": 49, "no_bid": 50}
    m = _module._normalize_record("kalshi", rec, "2026-06-06T00:00:00Z")
    assert "Morocco" in [o["name"] for o in m["outcomes"]]


def test_kalshi_tie_leg_named_tie():
    rec = {"ticker": "KXWCGAME-26JUN19SCOMAR-TIE", "title": "Scotland vs Morocco Winner?",
           "yes_bid": 28, "no_bid": 71}
    m = _module._normalize_record("kalshi", rec, "2026-06-06T00:00:00Z")
    assert m["outcomes"][0]["name"] == "Tie"


def test_signal_net_of_fees():
    fc, mk = _sig_forecast(), [_ok("kalshi", "Brazil", 0.50)]
    gross = compute_signal({"params": {"forecast": fc, "markets": mk}})["data"]["signal"]["legs"][0]
    net = compute_signal({"params": {"forecast": fc, "markets": mk, "fee_bps": 200}})["data"]["signal"]["legs"][0]
    assert gross["edge"] == 0.10 and net["gross_edge"] == 0.10        # gross unchanged
    assert net["edge"] == 0.08 and net["effective_price"] == 0.52     # net of 200bps fee
    assert net["ev_per_dollar"] < gross["ev_per_dollar"] and net["fee_bps"] == 200


def test_signal_confidence_tier_and_fair_odds():
    # ~1000bps edge, results-confidence -> medium; fair odds for p=0.60 -> -150 / 1.67.
    leg = compute_signal({"params": {"forecast": _sig_forecast(), "markets": [_ok("kalshi", "Brazil", 0.50)]}})["data"]["signal"]["legs"][0]
    assert leg["confidence_tier"] == "medium"
    assert leg["fair_american"] == -150 and leg["fair_decimal"] == 1.67


def test_signal_noise_edge_tier_low():
    fc = _sig_forecast(probs={"home_win": 0.90, "draw": 0.07, "away_win": 0.03}, confidence=0.15, data_source="seed")
    leg = compute_signal({"params": {"forecast": fc, "markets": [_ok("kalshi", "Brazil", 0.50)]}})["data"]["signal"]["legs"][0]
    assert "edge_likely_model_noise" in leg["risk_flags"] and leg["confidence_tier"] == "low"


# -- CLV tracker --------------------------------------------------------------

def _mkt(source, name, price, *, cache_id, event_urn="urn:ev:1"):
    m = _ok(source, name, price)
    m.update({"cache_id": cache_id, "event_urn": event_urn})
    return m


def _ledger_forecast():
    fc = _sig_forecast()
    fc["provider_ids"] = {"api_football": "100"}
    fc["schema:startDate"] = "2026-06-19T18:00:00+00:00"
    return fc


def _snap(cache_id, ts, name, price):
    return {"cache_id": cache_id, "ts": ts, "primary_name": name, "primary_price": price,
            "outcomes": [{"name": name, "price": price}]}


def _clv_row(bucket, won, tier="high"):
    clv = 3.0 if bucket == "CLV+" else (-3.0 if bucket == "CLV-" else 0.0)
    return {"clv_bucket": bucket, "won": won, "confidence_tier": tier, "clv_cents": clv}


class TestResultOutcome:
    def test_outcomes(self):
        assert _result_outcome(2, 0) == "home_win"
        assert _result_outcome(1, 1) == "draw"
        assert _result_outcome(0, 2) == "away_win"


class TestBuildSignalLedger:
    def test_value_legs_become_rows(self):
        markets = [_mkt("kalshi", "Brazil", 0.50, cache_id="c-bra"),
                   _mkt("kalshi", "Draw", 0.30, cache_id="c-tie"),
                   _mkt("kalshi", "Morocco", 0.22, cache_id="c-mar")]
        out = build_signal_ledger_rows({"params": {"forecasts": [_ledger_forecast()],
                                                    "markets": markets, "existing_ids": []}})["data"]
        rows = {r["_id"]: r for r in out["ledger_rows"]}
        assert "urn:ev:1:home_win" in rows  # model 0.60 vs 0.50 -> value
        row = rows["urn:ev:1:home_win"]
        assert row["entry_price"] == 0.50 and row["cache_id"] == "c-bra"
        assert row["outcome_name"] == "Brazil" and row["fixture_id"] == "100"
        assert row["kickoff"] == "2026-06-19T18:00:00+00:00" and row["status"] == "pending"
        assert row["metadata"] == {"event_urn": "urn:ev:1", "outcome": "home_win"}

    def test_insert_only_skips_existing(self):
        markets = [_mkt("kalshi", "Brazil", 0.50, cache_id="c-bra")]
        out = build_signal_ledger_rows({"params": {"forecasts": [_ledger_forecast()], "markets": markets,
                                                    "existing_ids": ["urn:ev:1:home_win"]}})["data"]
        assert out["ledger_rows"] == []  # already logged -> not re-emitted

    def test_no_markets_no_rows(self):
        out = build_signal_ledger_rows({"params": {"forecasts": [_ledger_forecast()], "markets": [],
                                                    "existing_ids": []}})["data"]
        assert out["ledger_rows"] == []


class TestComputeClv:
    def _row(self, **over):
        row = {"_id": "urn:ev:1:home_win", "event_urn": "urn:ev:1", "outcome": "home_win",
               "outcome_name": "Brazil", "cache_id": "c-bra", "entry_price": 0.28,
               "fixture_id": "100", "kickoff": "2026-06-19T18:00:00+00:00",
               "confidence_tier": "high", "status": "pending"}
        row.update(over)
        return row

    def _final(self, h, a):
        return [{"fixture": {"id": "100", "status": {"short": "FT"}}, "goals": {"home": h, "away": a}}]

    def test_clv_positive_and_won(self):
        snaps = [_snap("c-bra", "2026-06-19T17:00:00+00:00", "Brazil", 0.34),
                 _snap("c-bra", "2026-06-19T19:00:00+00:00", "Brazil", 0.40)]  # post-kickoff, ignored
        out = compute_clv({"params": {"ledger_rows": [self._row()], "snapshots": snaps,
                                      "finished_fixtures": self._final(2, 0)}})["data"]
        row = out["settled_rows"][0]
        assert row["closing_price"] == 0.34 and row["clv_cents"] == 6.0
        assert row["clv_bucket"] == "CLV+" and row["won"] == 1 and row["status"] == "settled"

    def test_clv_neutral_bucket(self):
        snaps = [_snap("c-bra", "2026-06-19T17:00:00+00:00", "Brazil", 0.498)]
        out = compute_clv({"params": {"ledger_rows": [self._row(entry_price=0.50)], "snapshots": snaps,
                                      "finished_fixtures": self._final(0, 1)}})["data"]
        row = out["settled_rows"][0]
        assert row["clv_cents"] == -0.2 and row["clv_bucket"] == "CLV="  # within +/-0.5c band
        assert row["won"] == 0  # home_win pick, away_win result

    def test_no_pre_kickoff_snapshot_stays_pending(self):
        snaps = [_snap("c-bra", "2026-06-19T19:00:00+00:00", "Brazil", 0.40)]  # only post-kickoff
        out = compute_clv({"params": {"ledger_rows": [self._row()], "snapshots": snaps,
                                      "finished_fixtures": self._final(2, 0)}})["data"]
        assert out["settled_rows"] == []
        assert out["ledger"][0].get("clv_bucket") is None and out["ledger"][0]["status"] == "pending"

    def test_fixture_not_final_stays_pending(self):
        snaps = [_snap("c-bra", "2026-06-19T17:00:00+00:00", "Brazil", 0.34)]
        out = compute_clv({"params": {"ledger_rows": [self._row()], "snapshots": snaps,
                                      "finished_fixtures": []}})["data"]
        assert out["settled_rows"] == [] and out["ledger"][0].get("clv_bucket") is None

    def test_already_settled_carried_forward(self):
        settled = self._row(clv_bucket="CLV+", clv_cents=6.0, won=1, closing_price=0.34, status="settled")
        out = compute_clv({"params": {"ledger_rows": [settled],
                                      "snapshots": [_snap("c-bra", "2026-06-19T17:00:00+00:00", "Brazil", 0.99)],
                                      "finished_fixtures": self._final(2, 0)}})["data"]
        assert out["settled_rows"] == []                 # not re-settled
        assert out["ledger"][0]["closing_price"] == 0.34  # first capture preserved


class TestComputeClvReport:
    def test_significant_gap_and_sufficiency(self):
        rows = ([_clv_row("CLV+", 1) for _ in range(27)] + [_clv_row("CLV+", 0) for _ in range(3)]
                + [_clv_row("CLV-", 1) for _ in range(3)] + [_clv_row("CLV-", 0) for _ in range(27)])
        rep = compute_clv_report({"params": {"clv_rows": rows}})["data"]["clv_report"]
        assert rep["sample_size"] == 60 and rep["sample_size_sufficient"] is True
        assert rep["win_rates"]["clv_positive"] == 90.0 and rep["win_rates"]["clv_negative"] == 10.0
        assert rep["win_rates"]["gap_pp"] == 80.0
        assert rep["z_test"]["z"] > 5 and rep["z_test"]["p_value"] < 0.001
        assert "high" in rep["by_confidence_tier"]

    def test_small_sample_insufficient(self):
        rows = [_clv_row("CLV+", 1) for _ in range(10)] + [_clv_row("CLV-", 0) for _ in range(10)]
        rep = compute_clv_report({"params": {"clv_rows": rows}})["data"]["clv_report"]
        assert rep["sample_size"] == 20 and rep["sample_size_sufficient"] is False
        assert "insufficient" in rep["recommendation"]

    def test_empty(self):
        rep = compute_clv_report({"params": {"clv_rows": []}})["data"]["clv_report"]
        assert rep["sample_size"] == 0 and rep["z_test"]["z"] is None
        assert rep["sample_size_sufficient"] is False

    def test_z_test_parity_small_sample(self):
        # CLV+ 8/10, CLV- 2/10: p1=.8 p2=.2 pooled=.5 se=sqrt(.05) -> z=0.6/0.223607=2.683
        rows = ([_clv_row("CLV+", 1) for _ in range(8)] + [_clv_row("CLV+", 0) for _ in range(2)]
                + [_clv_row("CLV-", 1) for _ in range(2)] + [_clv_row("CLV-", 0) for _ in range(8)])
        rep = compute_clv_report({"params": {"clv_rows": rows}})["data"]["clv_report"]
        assert rep["z_test"]["z"] == 2.683 and rep["win_rates"]["gap_pp"] == 60.0


MEX_ECU = ("urn:machina:sport:soccer:team:mexico:mex",
           "urn:machina:sport:soccer:team:ecuador:ecu")


class TestPairCrossSource:
    MEX = "urn:machina:sport:soccer:team:mexico:mex"
    ECU = "urn:machina:sport:soccer:team:ecuador:ecu"
    EV = "urn:machina:sport:soccer:event:mexico-vs-ecuador:20260701:wor"

    def _game_markets(self):
        rel = [MEX_ECU[0], MEX_ECU[1]]
        return [
            {"cache_id": "kalshi:MEX", "source": "kalshi", "title": "Mexico vs Ecuador Winner?",
             "event_urn": self.EV, "related_team_urns": rel, "price_quality": "ok",
             "outcomes": [{"name": "Reg Time: Mexico", "price": 0.43}, {"name": "No", "price": 0.56}]},
            {"cache_id": "kalshi:ECU", "source": "kalshi", "title": "Mexico vs Ecuador Winner?",
             "event_urn": self.EV, "related_team_urns": rel, "price_quality": "ok",
             "outcomes": [{"name": "Reg Time: Ecuador", "price": 0.23}, {"name": "No", "price": 0.76}]},
            {"cache_id": "kalshi:TIE", "source": "kalshi", "title": "Mexico vs Ecuador Winner?",
             "event_urn": self.EV, "related_team_urns": rel, "price_quality": "ok",
             "outcomes": [{"name": "Tie", "price": 0.33}, {"name": "No", "price": 0.66}]},
            {"cache_id": "polymarket:mex", "source": "polymarket", "title": "Will Mexico win on 2026-06-30?",
             "event_urn": self.EV, "related_team_urns": rel, "price_quality": "ok",
             "outcomes": [{"name": "Yes", "price": 0.435}, {"name": "No", "price": 0.565}]},
            {"cache_id": "polymarket:ecu", "source": "polymarket", "title": "Will Ecuador win on 2026-06-30?",
             "event_urn": self.EV, "related_team_urns": rel, "price_quality": "ok",
             "outcomes": [{"name": "Yes", "price": 0.225}, {"name": "No", "price": 0.775}]},
            {"cache_id": "polymarket:draw", "source": "polymarket", "title": "Will Mexico vs. Ecuador end in a draw?",
             "event_urn": self.EV, "related_team_urns": rel, "price_quality": "ok",
             "outcomes": [{"name": "Yes", "price": 0.335}, {"name": "No", "price": 0.665}]},
        ]

    def _rows_by_outcome(self, markets):
        r = pair_cross_source({"params": {"markets": markets}})["data"]
        return {row["outcome"]: row for row in r["pairs"]}, r

    def test_pairs_game_moneyline_three_outcomes(self):
        rows, r = self._rows_by_outcome(self._game_markets())
        assert set(rows) == {"mexico", "ecuador", "DRAW"}
        assert rows["mexico"]["kalshi_yes"] == 0.43 and rows["mexico"]["poly_yes"] == 0.435
        assert rows["ecuador"]["edge_bps"] == -62
        assert rows["mexico"]["edge_bps"] == 29
        assert rows["DRAW"]["edge_bps"] == 34
        # sorted by absolute edge, largest first
        assert abs(r["pairs"][0]["edge_bps"]) >= abs(r["pairs"][-1]["edge_bps"])

    def test_devig_fair_probs_sum_to_one_per_source(self):
        # De-vig normalizes each source's 3-way to sum to 1.0; displayed fair
        # values are rounded to 4dp, so allow sub-bps rounding drift.
        rows, _ = self._rows_by_outcome(self._game_markets())
        k = sum(rows[o]["kalshi_fair"] for o in rows)
        p = sum(rows[o]["poly_fair"] for o in rows)
        assert abs(k - 1.0) <= 0.001 and abs(p - 1.0) <= 0.001

    def test_cheaper_venue_marked(self):
        rows, _ = self._rows_by_outcome(self._game_markets())
        # Ecuador YES is cheaper on Polymarket (0.2261 fair) than Kalshi (0.2323)
        assert rows["ecuador"]["cheaper_venue"] == "polymarket"

    def test_single_source_yields_no_edge(self):
        kalshi_only = [m for m in self._game_markets() if m["source"] == "kalshi"]
        rows, _ = self._rows_by_outcome(kalshi_only)
        assert rows["mexico"]["poly_yes"] is None
        assert "edge_bps" not in rows["mexico"]

    def test_skips_unreliable_leg(self):
        markets = self._game_markets()
        markets[0]["price_quality"] = "unreliable"  # kalshi mexico
        rows, _ = self._rows_by_outcome(markets)
        # mexico bucket still present (poly side), but no kalshi price / edge
        assert rows["mexico"]["kalshi_yes"] is None
        assert "edge_bps" not in rows["mexico"]
        # Dropping one leg leaves Kalshi's book incomplete (ecu+tie=0.56); its
        # surviving legs must NOT be de-vigged against that short total and
        # must NOT manufacture an edge on ecuador/DRAW.
        assert rows["ecuador"]["kalshi_fair"] is None
        assert "edge_bps" not in rows["ecuador"]
        assert "edge_bps" not in rows["DRAW"]

    def test_incomplete_book_does_not_fabricate_edge(self):
        # Kalshi carries only the Mexico leg; Polymarket has the full 3-way.
        # De-vigging the lone Kalshi leg to 1.0 would fabricate a huge edge.
        markets = [m for m in self._game_markets()
                   if m["cache_id"] in ("kalshi:MEX", "polymarket:mex", "polymarket:ecu", "polymarket:draw")]
        rows, _ = self._rows_by_outcome(markets)
        assert rows["mexico"]["kalshi_yes"] == 0.43      # raw price still shown
        assert rows["mexico"]["kalshi_fair"] is None     # but not de-vigged
        assert "edge_bps" not in rows["mexico"]          # and no fabricated edge

    def test_fuzzy_fallback_matches_typo(self):
        # "ngland" is not an exact/substring/iso3 match for "england" but the
        # difflib ratio is >= 0.85, so the fuzzy fallback should resolve it.
        EV = "urn:machina:sport:soccer:event:england-vs-wales:20260615:wor"
        eng = "urn:machina:sport:soccer:team:england:eng"
        wal = "urn:machina:sport:soccer:team:wales:wal"
        m = {"cache_id": "polymarket:x", "source": "polymarket",
             "title": "Will Ngland win on 2026-06-15?", "event_urn": EV,
             "related_team_urns": [eng, wal], "price_quality": "ok",
             "outcomes": [{"name": "Yes", "price": 0.5}, {"name": "No", "price": 0.5}]}
        rows, _ = self._rows_by_outcome([m])
        assert "england" in rows and "wales" not in rows

    def test_fuzzy_does_not_collide_near_distinct_nations(self):
        # Iran/Iraq differ by one char (ratio 0.75 < 0.85): a Kalshi leg whose
        # only discriminator is the iso3 ticker suffix must bucket to exactly
        # one nation, never cross-match the other.
        EV = "urn:machina:sport:soccer:event:iran-vs-iraq:20260615:wor"
        iran = "urn:machina:sport:soccer:team:iran:irn"
        iraq = "urn:machina:sport:soccer:team:iraq:irq"

        def kalshi(cid, suffix, price):
            return {"cache_id": cid, "source": "kalshi", "title": "Iran vs Iraq Winner?",
                    "slug": f"KXWCGAME-26JUN15IRNIRQ-{suffix}", "event_urn": EV,
                    "related_team_urns": [iran, iraq], "price_quality": "ok",
                    "outcomes": [{"name": "Yes", "price": price}, {"name": "No", "price": round(1 - price, 3)}]}
        rows, _ = self._rows_by_outcome([kalshi("kalshi:IRN", "IRN", 0.6), kalshi("kalshi:IRQ", "IRQ", 0.4)])
        assert rows["iran"]["kalshi_yes"] == 0.6
        assert rows["iraq"]["kalshi_yes"] == 0.4

    def test_advance_pairs_by_team_and_round(self):
        markets = [
            {"cache_id": "polymarket:adv-mex", "source": "polymarket", "market_type": "advance_r16",
             "title": "Will Mexico reach the Round of 16 at the 2026 FIFA World Cup?",
             "event_urn": None, "related_team_urns": [MEX_ECU[0]], "price_quality": "ok",
             "outcomes": [{"name": "Yes", "price": 0.63}, {"name": "No", "price": 0.37}]},
            {"cache_id": "kalshi:adv-mex", "source": "kalshi", "market_type": "advance_r16",
             "title": "Mexico to reach Round of 16?",
             "event_urn": None, "related_team_urns": [MEX_ECU[0]], "price_quality": "ok",
             "outcomes": [{"name": "Mexico", "price": 0.60}, {"name": "No", "price": 0.40}]},
        ]
        rows, _ = self._rows_by_outcome(markets)
        assert "mexico" in rows
        row = rows["mexico"]
        assert row["kind"] == "advance"
        # advance markets are independent binaries -> not de-vigged, fair == raw
        assert row["kalshi_yes"] == 0.60 and row["poly_yes"] == 0.63
        assert row["kalshi_fair"] == 0.60 and row["poly_fair"] == 0.63
        assert row["edge_bps"] == 300

    def test_outright_futures_unpairable_skipped(self):
        markets = [
            {"cache_id": "polymarket:win", "source": "polymarket", "title": "Will Mexico win the 2026 World Cup?",
             "event_urn": None, "related_team_urns": [MEX_ECU[0]], "price_quality": "ok",
             "outcomes": [{"name": "Yes", "price": 0.05}]},
        ]
        r = pair_cross_source({"params": {"markets": markets}})["data"]
        assert r["pairs"] == []


class TestCrossSourceEndToEnd:
    """Full chain on realistic payloads: normalize -> link -> pair.

    Guards the production-shape gotcha: cached Kalshi game legs name the YES
    side "Yes" (not the team), so pairing must discriminate via the ticker
    suffix / iso3, not the outcome name.
    """
    TEAMS = [
        {"_id": "urn:machina:sport:soccer:team:mexico:mex", "name": "Mexico"},
        {"_id": "urn:machina:sport:soccer:team:ecuador:ecu", "name": "Ecuador"},
    ]
    EVENTS = [{"_id": "urn:machina:sport:soccer:event:mexico-vs-ecuador:20260701:wor",
               "sport:competitors": [{"@id": "urn:machina:sport:soccer:team:mexico:mex"},
                                     {"@id": "urn:machina:sport:soccer:team:ecuador:ecu"}]}]

    def _kalshi_payload(self):
        # Shape returned by sports-skills invoke_kalshi search_markets (no
        # yes_sub_title -> normalized YES name becomes "Yes").
        def leg(suffix, last_price):
            return {"ticker": f"KXWCGAME-26JUN30MEXECU-{suffix}",
                    "event_ticker": "KXWCGAME-26JUN30MEXECU",
                    "title": "Mexico vs Ecuador Winner?", "status": "active",
                    "last_price": last_price, "volume": 1000}
        return {"markets": [leg("MEX", 43), leg("ECU", 23), leg("TIE", 33)]}

    def _poly_payload(self):
        # Shape returned by sports-skills invoke_polymarket search_markets.
        def mk(mid, q, slug, price):
            return {"id": mid, "question": q, "slug": slug, "sports_market_type": "moneyline",
                    "outcomes": [{"name": "Yes", "price": price}, {"name": "No", "price": round(1 - price, 3)}],
                    "clob_token_ids": [f"{mid}-y", f"{mid}-n"], "volume": "100000", "spread": 0.01}
        return {"markets": [
            mk("1", "Will Mexico win on 2026-06-30?", "fifwc-mex-ecu-2026-06-30-mex", 0.435),
            mk("2", "Will Ecuador win on 2026-06-30?", "fifwc-mex-ecu-2026-06-30-ecu", 0.225),
            mk("3", "Will Mexico vs. Ecuador end in a draw?", "fifwc-mex-ecu-2026-06-30-draw", 0.335),
        ]}

    def test_normalize_link_pair_produces_cross_source_edges(self):
        norm = normalize_market_sources({"params": {
            "kalshi_markets": self._kalshi_payload(),
            "polymarket_markets": self._poly_payload(),
            "status": "all"}})["data"]["markets"]
        # both venues, all three legs each
        assert sum(1 for m in norm if m["source"] == "kalshi") == 3
        assert sum(1 for m in norm if m["source"] == "polymarket") == 3

        linked = link_market_entities({"params": {
            "markets": norm, "teams": self.TEAMS, "events": self.EVENTS}})["data"]["normalized_markets"]
        assert all(m["event_urn"] == self.EVENTS[0]["_id"] for m in linked)

        pairs = pair_cross_source({"params": {"markets": linked}})["data"]["pairs"]
        by_outcome = {p["outcome"]: p for p in pairs}
        assert set(by_outcome) == {"mexico", "ecuador", "DRAW"}
        # Kalshi YES leg discriminated by ticker suffix despite "Yes" outcome name
        assert by_outcome["mexico"]["kalshi_yes"] == 0.43
        assert by_outcome["mexico"]["poly_yes"] == 0.435
        # every leg paired across both venues -> an edge on each
        assert all("edge_bps" in p for p in pairs)
        assert by_outcome["ecuador"]["cheaper_venue"] == "polymarket"


class TestMatchResultMarketsOnly:
    """Signals, gaps and book sums read the win/draw/win markets of a match, on both venues."""
    TEAMS = TestCrossSourceEndToEnd.TEAMS
    EVENTS = TestCrossSourceEndToEnd.EVENTS
    FORECAST = {
        "_id": EVENTS[0]["_id"],
        "home_team": {"name": "Mexico", "urn": TEAMS[0]["_id"]},
        "away_team": {"name": "Ecuador", "urn": TEAMS[1]["_id"]},
        "probabilities": {"home_win": 0.45, "draw": 0.32, "away_win": 0.23},
        "confidence": 0.8, "data_source": "results", "flags": [],
    }

    def _linked(self, kalshi=None, polymarket=None):
        norm = normalize_market_sources({"params": {
            "kalshi_markets": kalshi or {"markets": []}, "polymarket_markets": polymarket or {"markets": []},
            "status": "all"}})["data"]["markets"]
        return link_market_entities({"params": {
            "markets": norm, "teams": self.TEAMS, "events": self.EVENTS}})["data"]["normalized_markets"]

    def _polymarket(self, *extra):
        payload = TestCrossSourceEndToEnd()._poly_payload()
        payload["markets"].extend(extra)
        return payload

    def _spread(self, **over):
        return {"id": "9", "question": "Spread: Mexico (-1.5)", "slug": "fifwc-mex-ecu-2026-06-30-spread-home-1pt5",
                "sports_market_type": "spreads", "volume": "100000", "spread": 0.01,
                "outcomes": [{"name": "Mexico", "price": 0.20}, {"name": "Ecuador", "price": 0.80}], **over}

    def _signal(self, markets):
        signal = compute_signal({"params": {"forecast": self.FORECAST, "markets": markets}})["data"]
        return {leg["outcome"]: leg for leg in signal["signal"]["legs"]}, signal

    def test_polymarket_yes_legs_are_priced(self):
        legs, _ = self._signal(self._linked(polymarket=self._polymarket()))
        assert {b: leg["best_price"] for b, leg in legs.items()} == {
            "home_win": 0.435, "draw": 0.335, "away_win": 0.225}
        assert {e["source"] for e in legs["home_win"]["evidence"]} == {"model", "polymarket"}

    def test_best_price_is_shopped_across_both_venues(self):
        legs, _ = self._signal(self._linked(TestCrossSourceEndToEnd()._kalshi_payload(), self._polymarket()))
        assert (legs["home_win"]["best_venue"], legs["home_win"]["best_price"]) == ("kalshi", 0.43)
        assert (legs["away_win"]["best_venue"], legs["away_win"]["best_price"]) == ("polymarket", 0.225)

    def test_spread_is_not_a_cheap_win_price(self):
        markets = self._linked(polymarket=self._polymarket(self._spread()))
        assert next(m for m in markets if m["cache_id"] == "polymarket:9")["event_urn"] == self.EVENTS[0]["_id"]
        legs, signal = self._signal(markets)
        assert legs["home_win"]["best_price"] == 0.435
        assert signal["top_pick"] is None

    def test_kalshi_side_series_is_not_a_win_price(self):
        kalshi = {"markets": [{"ticker": "KXWCSPREAD-26JUN30MEXECU-MEX2", "event_ticker": "KXWCSPREAD-26JUN30MEXECU",
                               "title": "Mexico vs Ecuador: Spreads", "subtitle": "Mexico wins by over 1.5 goals",
                               "status": "active", "last_price": 20, "volume": 1000}]}
        legs, _ = self._signal(self._linked(kalshi, self._polymarket()))
        assert legs["home_win"]["best_price"] == 0.435

    def test_spread_does_not_replace_the_venue_win_price_when_pairing(self):
        markets = self._linked(TestCrossSourceEndToEnd()._kalshi_payload(), self._polymarket(self._spread()))
        rows = {r["outcome"]: r for r in pair_cross_source({"params": {"markets": markets}})["data"]["pairs"]}
        assert rows["mexico"]["poly_yes"] == 0.435

    def test_model_gap_reads_polymarket_and_skips_the_spread(self):
        markets = self._linked(polymarket=self._polymarket(self._spread()))
        rows = detect_market_edges({"params": {
            "cached_markets": markets, "forecasts": [self.FORECAST], "min_edge_bps": 1}})["data"]["edge_candidates"]
        gaps = {r["outcome"]: r["market_price"] for r in rows if r["candidate_type"] == "model_vs_market"}
        assert gaps == {"home_win": 0.435, "draw": 0.335, "away_win": 0.225}

    def test_book_sum_leaves_out_the_other_markets_of_the_event(self):
        payload = self._polymarket(self._spread())
        for market in payload["markets"]:
            market["event_id"] = "evt-1"
        rows = detect_market_edges({"params": {
            "cached_markets": self._linked(polymarket=payload), "min_edge_bps": 1}})["data"]["edge_candidates"]
        book = next(r for r in rows if r["candidate_type"] == "within_venue_book_sum")
        assert (book["book_sum"], len(book["legs"])) == (0.995, 3)

    def test_archived_forecast_names_the_side_of_each_quote(self):
        data = _module.classify_archived_forecast({"params": {
            "forecast": self.FORECAST, "event": self.EVENTS[0],
            "markets": self._linked(polymarket=self._polymarket(self._spread()))}})["data"]
        gaps = compute_model_vs_market_edge({"params": {
            "model_probabilities": self.FORECAST["probabilities"], "market_outcomes": data["market_outcomes"],
            "home_team": "Mexico", "away_team": "Ecuador", "min_gap_bps": 1}})["data"]["gaps"]
        assert {g["outcome"]: g["market_price"] for g in gaps} == {
            "home_win": 0.435, "draw": 0.335, "away_win": 0.225}


class TestComputeMarketStability:
    EV = "urn:machina:sport:soccer:team-event:mex-ecu"  # opaque; only identity matters here
    MEX = "urn:machina:sport:soccer:team:mexico:mex"
    ECU = "urn:machina:sport:soccer:team:ecuador:ecu"

    def _mkt(self, cache_id, source, name, price, **kw):
        m = {"cache_id": cache_id, "source": source, "title": "Mexico vs Ecuador Winner?",
             "event_urn": self.EV, "related_team_urns": [self.MEX, self.ECU],
             "price_quality": "ok", "spread": 0.01, "volume": 5000,
             "outcomes": [{"name": name, "price": price}, {"name": "No", "price": round(1 - price, 3)}]}
        m.update(kw)
        return m

    def _snaps(self, cache_id, prices, start_hour=10):
        # oldest -> newest hourly snapshots
        return [{"cache_id": cache_id, "ts": f"2026-06-30T{start_hour + i:02d}:00:00Z",
                 "primary_price": p} for i, p in enumerate(prices)]

    def _run(self, markets, snapshots, **params):
        p = {"markets": markets, "snapshots": snapshots}
        p.update(params)
        return compute_market_stability({"params": p})["data"]

    def _by_id(self, data):
        return {r["cache_id"]: r for r in data["stable_markets"]}

    def test_stable_happy_path_with_drivers_and_since(self):
        m = self._mkt("kalshi:MEX", "kalshi", "Yes", 0.43)
        snaps = self._snaps("kalshi:MEX", [0.43, 0.44, 0.43, 0.43])
        rows = self._by_id(self._run([m], snaps))
        assert "kalshi:MEX" in rows
        r = rows["kalshi:MEX"]
        assert r["confidence"] == "stable"
        assert r["stable_since"] == "2026-06-30T10:00:00Z"  # whole window is within band
        assert set(["reliable", "spread_tight", "low_movement", "volume_present"]).issubset(set(r["drivers"]))

    def test_corroborated_when_both_venues_agree(self):
        # Full 3-way on both venues so pair_cross_source emits an in-agreement edge.
        markets = [
            self._mkt("kalshi:MEX", "kalshi", "Reg Time: Mexico", 0.43),
            self._mkt("kalshi:ECU", "kalshi", "Reg Time: Ecuador", 0.23),
            self._mkt("kalshi:TIE", "kalshi", "Tie", 0.33),
            self._mkt("polymarket:mex", "polymarket", "Yes", 0.435, title="Will Mexico win on 2026-06-30?"),
            self._mkt("polymarket:ecu", "polymarket", "Yes", 0.225, title="Will Ecuador win on 2026-06-30?"),
            self._mkt("polymarket:draw", "polymarket", "Yes", 0.335, title="Will Mexico vs. Ecuador end in a draw?"),
        ]
        snaps = self._snaps("kalshi:MEX", [0.43, 0.43, 0.43])
        rows = self._by_id(self._run(markets, snaps, agreement_bps=150))
        assert rows["kalshi:MEX"]["confidence"] == "corroborated"
        assert "cross_venue_agree" in rows["kalshi:MEX"]["drivers"]

    def test_single_venue_is_stable_not_corroborated(self):
        m = self._mkt("kalshi:MEX", "kalshi", "Yes", 0.43)
        snaps = self._snaps("kalshi:MEX", [0.43, 0.43, 0.43])
        rows = self._by_id(self._run([m], snaps))
        assert rows["kalshi:MEX"]["confidence"] == "stable"
        assert "cross_venue_agree" not in rows["kalshi:MEX"]["drivers"]

    def test_actively_moving_excluded(self):
        m = self._mkt("kalshi:MEX", "kalshi", "Yes", 0.57)
        snaps = self._snaps("kalshi:MEX", [0.43, 0.50, 0.57])  # latest pair diverges > band
        rows = self._by_id(self._run([m], snaps))
        assert "kalshi:MEX" not in rows

    def test_stable_since_is_post_move_streak_start(self):
        m = self._mkt("kalshi:MEX", "kalshi", "Yes", 0.43)
        # moved early, then re-stabilized: stable_since must be the post-move point
        snaps = self._snaps("kalshi:MEX", [0.60, 0.60, 0.43, 0.43])
        r = self._by_id(self._run([m], snaps))["kalshi:MEX"]
        assert r["confidence"] == "stable"
        assert r["stable_since"] == "2026-06-30T12:00:00Z"  # 3rd snapshot (first 0.43)

    def test_unreliable_excluded(self):
        m = self._mkt("kalshi:MEX", "kalshi", "Yes", 0.43, price_quality="unreliable")
        snaps = self._snaps("kalshi:MEX", [0.43, 0.43, 0.43])
        assert "kalshi:MEX" not in self._by_id(self._run([m], snaps))

    def test_wide_spread_excluded(self):
        m = self._mkt("kalshi:MEX", "kalshi", "Yes", 0.43, spread=0.30)
        snaps = self._snaps("kalshi:MEX", [0.43, 0.43, 0.43])
        assert "kalshi:MEX" not in self._by_id(self._run([m], snaps))

    def test_low_volume_excluded(self):
        m = self._mkt("kalshi:MEX", "kalshi", "Yes", 0.43, volume=100)
        snaps = self._snaps("kalshi:MEX", [0.43, 0.43, 0.43])
        assert "kalshi:MEX" not in self._by_id(self._run([m], snaps, min_volume=1000))

    def test_provisional_when_no_history(self):
        m = self._mkt("kalshi:MEX", "kalshi", "Yes", 0.43)
        r = self._by_id(self._run([m], []))["kalshi:MEX"]
        assert r["confidence"] == "provisional"
        assert r["stable_since"] is None
        assert "insufficient_history" in r["drivers"]

    def test_team_filter_and_sort(self):
        a = self._mkt("kalshi:MEX", "kalshi", "Yes", 0.43)
        snaps = self._snaps("kalshi:MEX", [0.43, 0.43, 0.43])
        # team filter that doesn't match -> excluded
        assert "kalshi:MEX" not in self._by_id(self._run([a], snaps, team="Brazil"))
        assert "kalshi:MEX" in self._by_id(self._run([a], snaps, team="Mexico"))

    def test_threshold_tightening_flips_borderline(self):
        m = self._mkt("kalshi:MEX", "kalshi", "Yes", 0.43, spread=0.018)
        snaps = self._snaps("kalshi:MEX", [0.43, 0.43, 0.43])
        assert "kalshi:MEX" in self._by_id(self._run([m], snaps, spread_bps=200))   # 0.018 <= 0.02
        assert "kalshi:MEX" not in self._by_id(self._run([m], snaps, spread_bps=150))  # 0.018 > 0.015

    def test_workflow_contract_shapes(self):
        # Guards the field-name contract the worldcup-stable-markets workflow relies
        # on: market-cache fields and snapshot {cache_id, ts, primary_price}, and the
        # output envelope keys the workflow maps to its outputs. (Covers S1.)
        m = self._mkt("kalshi:MEX", "kalshi", "Yes", 0.43)  # no spread arg -> uses default 0.01
        m_nullspread = self._mkt("kalshi:ECU", "kalshi", "Yes", 0.23, spread=None)  # real Kalshi cache shape
        snaps = self._snaps("kalshi:MEX", [0.43, 0.43, 0.43]) + self._snaps("kalshi:ECU", [0.23, 0.23, 0.23])
        data = self._run([m, m_nullspread], snaps)
        assert set(["stable_markets", "count", "thresholds", "warnings"]).issubset(data.keys())
        assert data["count"] == len(data["stable_markets"])
        # null-spread Kalshi market is NOT excluded (spread gate is conditional)
        rows = self._by_id(data)
        assert "kalshi:ECU" in rows and "spread_tight" not in rows["kalshi:ECU"]["drivers"]
        row = rows["kalshi:MEX"]
        assert set(["cache_id", "confidence", "stable_since", "drivers", "outcome", "price"]).issubset(row.keys())
        assert any("latency is not benchmarked" in w for w in data["warnings"])


# -- Posterior fusion (OG Edge, fatia 1) ----------------------------------------------------

import math as _math

_fuse_bucket = _module._fuse_bucket
_venue_bucket_probs = _module._venue_bucket_probs


def _book(source, brazil, draw, morocco):
    """A venue quoting the full 1X2 book as three market docs (one per outcome)."""
    return [_ok(source, "Brazil", brazil), _ok(source, "Draw", draw), _ok(source, "Morocco", morocco)]


class TestSignalPosterior:
    def test_fusion_matches_the_design_note_worked_example(self):
        # "Bayes no OG Edge" §2: bookmaker 0.52 (w1.0), Polymarket 0.55 (w0.6), Kalshi 0.50 (w0.4),
        # model 0.62 (w0.8) -> posterior 0.5527, +5.3pp over 0.50, every source >0.05 logit apart.
        f = _fuse_bucket([
            {"source": "model", "family": "model", "p": 0.62, "weight": 0.8},
            {"source": "bwin", "family": "bookmaker", "p": 0.52, "weight": 1.0},
            {"source": "polymarket", "family": "polymarket", "p": 0.55, "weight": 0.6},
            {"source": "kalshi", "family": "kalshi", "p": 0.50, "weight": 0.4},
        ])
        assert abs(f["posterior_raw"] - 0.5527) < 0.0006
        assert f["effective_sources"] == 2.8
        by = {r["source"]: r for r in f["evidence"]}
        assert all(r["follower_of"] is None for r in f["evidence"])
        assert by["model"]["share"] == round(0.8 / 2.8, 4)
        assert by["model"]["pull_pp"] > 0 > by["kalshi"]["pull_pp"]  # model pulls up, kalshi pulls down
        assert abs(sum(r["share"] for r in f["evidence"]) - 1.0) < 1e-6

    def test_follower_venue_is_discounted(self):
        # kalshi quotes bwin's line (same logit) -> weight 0.4 * 0.2, flagged as follower of bwin
        f = _fuse_bucket([
            {"source": "model", "family": "model", "p": 0.60, "weight": 0.8},
            {"source": "bwin", "family": "bookmaker", "p": 0.52, "weight": 1.0},
            {"source": "kalshi", "family": "kalshi", "p": 0.52, "weight": 0.4},
        ])
        by = {r["source"]: r for r in f["evidence"]}
        assert by["kalshi"]["follower_of"] == "bwin" and by["kalshi"]["weight"] == 0.08
        assert by["bwin"]["follower_of"] is None
        assert f["effective_sources"] == round((0.8 + 1.0 + 0.08) / 1.0, 2)

    def test_model_is_never_a_follower_and_bad_inputs_are_dropped(self):
        f = _fuse_bucket([
            {"source": "model", "family": "model", "p": 0.52, "weight": 0.8},
            {"source": "bwin", "family": "bookmaker", "p": 0.52, "weight": 1.0},
            {"source": "broken", "family": "venue", "p": 0.0, "weight": 0.5},     # dropped
            {"source": "zero", "family": "venue", "p": 0.5, "weight": 0.0},       # dropped
        ])
        by = {r["source"]: r for r in f["evidence"]}
        assert set(by) == {"model", "bwin"} and by["model"]["follower_of"] is None
        assert _fuse_bucket([]) == {}

    def test_venue_probs_devig_full_books_and_keep_single_legs_raw(self):
        markets = _book("bwin", 0.55, 0.30, 0.25) + [_ok("kalshi", "Brazil", 0.50)]
        vp = _venue_bucket_probs(markets, {"home_win", "draw", "away_win"}, "brazil", "morocco")
        assert vp["bwin"]["home_win"] == 0.5 and abs(sum(vp["bwin"].values()) - 1.0) < 1e-6  # 1.10 book de-vigged
        assert vp["kalshi"] == {"home_win": 0.5}                                             # lone YES stays raw

    def test_signal_carries_posterior_and_keeps_legacy_fields(self):
        markets = _book("bwin", 0.52, 0.25, 0.23) + [_ok("polymarket", "Brazil", 0.55), _ok("kalshi", "Brazil", 0.50)]
        fc = _sig_forecast(probs={"home_win": 0.62, "draw": 0.23, "away_win": 0.15})
        r = compute_signal({"params": {"forecast": fc, "markets": markets}})["data"]
        sig = r["signal"]
        home = [l for l in sig["legs"] if l["outcome"] == "home_win"][0]
        # legacy model-vs-price fields untouched
        assert home["model_prob"] == 0.62 and home["best_price"] == 0.50 and home["edge"] == 0.12
        assert home["recommendation"] == "value" and r["top_pick"]["outcome"] == "home_win"
        # posterior fields ride along
        assert 0.5 < home["posterior_prob"] < 0.62               # pulled toward the venues
        assert home["effective_sources"] == 2.8 and home["posterior_recommendation"] == "value"
        assert home["posterior_edge_bps"] == round((home["posterior_prob"] - 0.50) * 10000)
        assert home["posterior_kelly_stake"] <= home["posterior_kelly_full"] * 0.25
        assert 0 < home["kelly_shrink"] <= 1.0
        weights = {e["source"]: e["weight"] for e in home["evidence"]}
        assert weights == {"model": 0.8, "bwin": 1.0, "polymarket": 0.6, "kalshi": 0.4}
        post = sig["posterior"]
        assert post["version"] == "posterior v0" and post["top_pick"] == "home_win"
        assert abs(sum(post["by_outcome"].values()) - 1.0) < 1e-3   # per-outcome values are rounded to 4dp
        assert 0 < post["entropy_bits"] <= _math.log2(3) and 0 < post["uncertainty"] <= 1
        assert post["summary"].startswith("Posterior ")
        assert any("posterior v0" in c for c in sig["caveats"])
        # draw and away only have model + bwin -> single-source abstention, never a value call
        draw = [l for l in sig["legs"] if l["outcome"] == "draw"][0]
        assert draw["effective_sources"] == 1.8 and draw["abstain_reason"] == "single_source"

    def test_seeded_model_weighs_half(self):
        markets = _book("bwin", 0.52, 0.25, 0.23)
        r = compute_signal({"params": {"forecast": _sig_forecast(data_source="seed", confidence=0.2), "markets": markets}})["data"]
        home = [l for l in r["signal"]["legs"] if l["outcome"] == "home_win"][0]
        assert {e["source"]: e["weight"] for e in home["evidence"]}["model"] == 0.4
        assert r["signal"]["posterior"]["weights"]["model"] == 0.4

    def test_single_venue_abstains_as_single_source(self):
        r = compute_signal({"params": {"forecast": _sig_forecast(), "markets": [_ok("kalshi", "Brazil", 0.50)]}})["data"]
        leg = r["signal"]["legs"][0]
        assert leg["recommendation"] == "value"                     # legacy still calls value
        assert leg["posterior_recommendation"] == "abstain" and leg["abstain_reason"] == "single_source"
        assert r["signal"]["posterior"]["top_pick"] is None and r["signal"]["posterior"]["abstain_reasons"] == ["single_source"]
        assert "abstains" in r["signal"]["posterior"]["summary"]

    def test_near_uniform_outcomes_abstain_on_uncertainty(self):
        fc = _sig_forecast(probs={"home_win": 0.34, "draw": 0.33, "away_win": 0.33})
        markets = _book("bwin", 0.34, 0.33, 0.33) + _book("polymarket", 0.34, 0.33, 0.33)
        r = compute_signal({"params": {"forecast": fc, "markets": markets}})["data"]
        post = r["signal"]["posterior"]
        assert post["uncertainty"] > 0.95 and post["abstain_reasons"] == ["high_uncertainty"]
        assert all(l["posterior_recommendation"] == "abstain" for l in r["signal"]["legs"])

    def test_sources_disagree_blocks_a_value_call(self):
        # model far above every venue: the edge is model-only, so the posterior refuses to call value
        fc = _sig_forecast(probs={"home_win": 0.80, "draw": 0.12, "away_win": 0.08})
        # polymarket sits 0.08 logit above bwin, so it is NOT a follower and two real sources exist
        markets = _book("bwin", 0.45, 0.30, 0.25) + _book("polymarket", 0.47, 0.29, 0.24)
        r = compute_signal({"params": {"forecast": fc, "markets": markets, "min_edge_bps": 100}})["data"]
        home = [l for l in r["signal"]["legs"] if l["outcome"] == "home_win"][0]
        assert home["effective_sources"] >= 2 and home["posterior_edge_bps"] >= 100   # would be value on edge alone...
        assert home["abstain_reason"] == "sources_disagree"                             # ...but the model is alone up there

    def test_source_weight_overrides(self):
        markets = _book("bwin", 0.52, 0.25, 0.23) + [_ok("polymarket", "Brazil", 0.55)]
        r = compute_signal({"params": {"forecast": _sig_forecast(), "markets": markets,
                                       "source_weights": {"polymarket": 1.5}, "model_weight": 0.2}})["data"]
        home = [l for l in r["signal"]["legs"] if l["outcome"] == "home_win"][0]
        w = {e["source"]: e["weight"] for e in home["evidence"]}
        assert w["polymarket"] == 1.5 and w["model"] == 0.2 and w["bwin"] == 1.0
        assert home["effective_sources"] == round((1.5 + 1.0 + 0.2) / 1.5, 2)

    def test_no_markets_means_no_posterior_block_content(self):
        r = compute_signal({"params": {"forecast": _sig_forecast(), "markets": []}})["data"]
        post = r["signal"]["posterior"]
        assert post["by_outcome"] and post["top_pick"] is None      # model alone still yields a distribution
        assert r["signal"]["legs"] == []


class TestPosteriorLedgerAndBrier:
    def test_ledger_rows_carry_the_posterior(self):
        markets = [_mkt("kalshi", "Brazil", 0.50, cache_id="c-bra"), _mkt("kalshi", "Draw", 0.30, cache_id="c-tie"),
                   _mkt("kalshi", "Morocco", 0.22, cache_id="c-mar"), _mkt("polymarket", "Brazil", 0.51, cache_id="p-bra")]
        out = build_signal_ledger_rows({"params": {"forecasts": [_ledger_forecast()], "markets": markets, "existing_ids": []}})["data"]
        row = {r["_id"]: r for r in out["ledger_rows"]}["urn:ev:1:home_win"]
        assert row["posterior_version"] == "posterior v0"
        assert 0 < row["posterior_prob"] < 1 and row["posterior_recommendation"] in ("value", "no_edge", "abstain")
        assert row["model_prob"] == 0.60 and row["entry_price"] == 0.50     # legacy row fields unchanged

    def test_settlement_scores_brier_for_model_posterior_and_market(self):
        snaps = [_snap("c-bra", "2026-06-19T17:00:00+00:00", "Brazil", 0.34)]
        row = {"_id": "urn:ev:1:home_win", "event_urn": "urn:ev:1", "outcome": "home_win", "outcome_name": "Brazil",
               "cache_id": "c-bra", "entry_price": 0.28, "model_prob": 0.60, "posterior_prob": 0.45,
               "fixture_id": "100", "kickoff": "2026-06-19T18:00:00+00:00", "confidence_tier": "high", "status": "pending"}
        final = [{"fixture": {"id": "100", "status": {"short": "FT"}}, "goals": {"home": 2, "away": 0}}]
        settled = compute_clv({"params": {"ledger_rows": [row], "snapshots": snaps, "finished_fixtures": final}})["data"]["settled_rows"][0]
        assert settled["won"] == 1
        assert settled["brier_model"] == round((0.60 - 1) ** 2, 4)
        assert settled["brier_posterior"] == round((0.45 - 1) ** 2, 4)
        assert settled["brier_market_entry"] == round((0.28 - 1) ** 2, 4)

    def test_settlement_without_posterior_leaves_it_null(self):
        snaps = [_snap("c-bra", "2026-06-19T17:00:00+00:00", "Brazil", 0.34)]
        row = {"_id": "urn:ev:1:home_win", "event_urn": "urn:ev:1", "outcome": "home_win", "outcome_name": "Brazil",
               "cache_id": "c-bra", "entry_price": 0.28, "model_prob": 0.60,
               "fixture_id": "100", "kickoff": "2026-06-19T18:00:00+00:00", "status": "pending"}
        final = [{"fixture": {"id": "100", "status": {"short": "FT"}}, "goals": {"home": 0, "away": 1}}]
        settled = compute_clv({"params": {"ledger_rows": [row], "snapshots": snaps, "finished_fixtures": final}})["data"]["settled_rows"][0]
        assert settled["won"] == 0 and settled["brier_posterior"] is None and settled["brier_model"] == 0.36

    def test_report_aggregates_brier_and_compares_posterior_to_market(self):
        rows = [dict(_clv_row("CLV+", 1), brier_model=0.16, brier_posterior=0.09, brier_market_entry=0.25),
                dict(_clv_row("CLV-", 0), brier_model=0.36, brier_posterior=0.25, brier_market_entry=0.16),
                _clv_row("CLV=", 1)]                                   # legacy row without brier fields
        rep = compute_clv_report({"params": {"clv_rows": rows}})["data"]["clv_report"]["brier"]
        assert rep["model"] == 0.26 and rep["posterior"] == 0.17 and rep["market_entry"] == 0.205
        assert rep["n"] == {"model": 2, "posterior": 2, "market_entry": 2}
        assert rep["posterior_beats_market"] is True

    def test_report_without_brier_rows_is_null_safe(self):
        rep = compute_clv_report({"params": {"clv_rows": [_clv_row("CLV+", 1)]}})["data"]["clv_report"]["brier"]
        assert rep["model"] is None and rep["posterior_beats_market"] is None and rep["n"]["posterior"] == 0


# -- OG Edge fatia 2: belief over the causes of a price move -----------------

_MV_T0 = 1_750_000_000  # arbitrary epoch anchor; fixtures are hourly points


def _mv_iso(ts):
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def _mv_fixture(leg_volume=None, with_volume=True):
    """12 baseline hours before a 6h window; window prices 0.51,0.51,0.51,0.50(low),0.55,0.57,0.58.

    The leg that ends at to_price starts at the low (hour 3 of the window), so
    leg_start = window_start + 3h. Baseline/window-before-leg volume is 100/h;
    `leg_volume` sets the leg hours (None keeps 100)."""
    hist = []
    for i in range(12):
        point = {"ts": _MV_T0 + i * 3600, "price": 0.51}
        if with_volume:
            point["volume"] = 100
        hist.append(point)
    base = _MV_T0 + 12 * 3600
    prices = [0.51, 0.51, 0.51, 0.50, 0.55, 0.57, 0.58]
    for i, p in enumerate(prices):
        point = {"ts": base + i * 3600, "price": p}
        if with_volume:
            point["volume"] = 100 if i < 3 else (leg_volume if leg_volume is not None else 100)
        hist.append(point)
    move = detect_price_move({"params": {"history": hist, "window_hours": 6, "min_move_bps": 200}})["data"]
    assert move["moved"] is True and move["direction"] == "up" and move["low"]["ts"] == base + 3 * 3600
    return hist, move, base


def _mv_snap(cache_id, source, ts, price, event_urn="urn:e1", teams=("urn:t:bra",)):
    return {"metadata": {"snapshot_id": f"{cache_id}:{_mv_iso(ts)[:13]}"}, "id": f"{cache_id}:{_mv_iso(ts)[:13]}",
            "cache_id": cache_id, "source": source, "title": cache_id, "ts": _mv_iso(ts), "primary_price": price,
            "event_urn": event_urn, "related_team_urns": list(teams)}


def _mv_belief(hist, move, **extra):
    params = {"market_id": "kalshi:BRA", "move": move, "history": hist, "min_move_bps": 200, "window_hours": 6}
    params.setdefault("cached", {"cache_id": "kalshi:BRA", "status": "active", "event_urn": "urn:e1",
                                 "related_team_urns": ["urn:t:bra"]})
    params.update(extra)
    r = explain_move_belief({"params": params})
    assert r["status"] is True
    return r["data"]


def _mv_p(belief, cause):
    return next(h["p"] for h in belief["hypotheses"] if h["cause"] == cause)


class TestExplainMoveBelief:
    def test_priors_only_is_undecided_and_asks_for_the_web_search(self):
        hist, move, _ = _mv_fixture(with_volume=False)
        b = _mv_belief(hist, move, cached={"cache_id": "kalshi:BRA"})  # no status, no liquidity -> nothing observable
        assert b["version"] == "belief v0" and b["applicable"] is True
        assert b["evidence"] == [] and {u["signal"] for u in b["unobserved"]} == {
            "volume", "orderbook", "bookmaker", "sibling", "dispute", "news"}
        # default competition = World Cup, whose knockout catalog starts news at .31 / ambiguity at .12
        assert b["top"] == {"cause": "news_or_injury", "p": 0.31} and b["priors_source"] == "competition"
        assert b["competition"] == "world-cup-2026"
        assert b["undecided"] is True and b["confidence"] == "low" and b["stance"] == "insufficient_evidence"
        assert b["needs_web_search"] is True and b["web_search_run"] is False
        assert [h["cause"] for h in b["hypotheses"]] == [
            "news_or_injury", "liquidity_whale", "bookmaker_catchup", "correlated_market", "resolution_ambiguity"]
        assert abs(sum(h["p"] for h in b["hypotheses"]) - 1.0) < 1e-3
        assert b["entropy_bits"] > 2.0  # five causes on priors alone ~ 2.1 bits
        assert "priors alone" in b["summary"] and b["caveat"].startswith("belief v0")

    def test_thin_volume_and_single_fill_point_to_a_whale_without_the_web_search(self):
        hist, move, base = _mv_fixture(leg_volume=20)
        state = {"trades": [{"count": 500, "yes_price": 55, "created_time": _mv_iso(base + 4 * 3600)}],
                 "book": {"outcomes": []}}
        b = _mv_belief(hist, move, market_state=state)
        assert b["evidence"] == ["volume=thin", "orderbook=single_fill", "dispute=none"]
        assert b["top"]["cause"] == "liquidity_whale" and b["top"]["p"] >= 0.7
        assert b["confidence"] == "high" and b["undecided"] is False and b["stance"] == "reversion_likely"
        assert b["needs_web_search"] is False and "settled" in b["web_search_reason"]
        assert _mv_p(b, "news_or_injury") < 0.25
        detail = {d["label"]: d for d in b["evidence_detail"]}
        assert "500 of 500 contracts" in detail["orderbook=single_fill"]["note"]
        assert detail["volume=thin"]["likelihood"]["liquidity_whale"] == 0.9
        assert b["summary"].startswith("Most likely liquidity_whale") and "revert within 2h" in b["summary"]

    def test_bookmaker_moved_first_leaves_it_open_until_the_web_search_finds_news(self):
        hist, move, base = _mv_fixture(with_volume=False)
        # bwin moved +400 bps at window hour 2 -- one hour BEFORE the venue leg started (hour 3)
        snaps = [_mv_snap("bwin:BRA-1x2", "bwin", base + h * 3600, p) for h, p in ((0, 0.40), (1, 0.40), (2, 0.44), (4, 0.44))]
        first = _mv_belief(hist, move, snapshots=snaps)
        assert "bookmaker=moved_first" in first["evidence"]
        assert {h["cause"] for h in first["hypotheses"][:2]} == {"news_or_injury", "bookmaker_catchup"}
        assert first["undecided"] is True and first["needs_web_search"] is True
        assert _mv_p(first, "liquidity_whale") < 0.1  # a bookmaker lead is strong evidence against a whale
        # ...the search runs and finds an injury story -> news wins, decided, no further search
        research = "Brazil's starting striker was ruled out with a hamstring injury hours before kickoff, per the federation."
        second = _mv_belief(hist, move, snapshots=snaps, research=research,
                         research_sources=[{"url": "https://example.org/news"}], research_ran=True)
        assert second["evidence"][-1] == "news=found" and second["web_search_run"] is True
        assert second["top"]["cause"] == "news_or_injury" and second["top"]["p"] >= 0.6
        assert second["undecided"] is False and second["confidence"] == "medium"
        assert second["stance"] == "price_likely_fair" and second["needs_web_search"] is False
        assert second["web_search_reason"] == "web search already run"

    def test_bookmaker_that_moved_after_the_venue_is_not_a_catchup(self):
        hist, move, base = _mv_fixture(with_volume=False)
        snaps = [_mv_snap("bwin:BRA-1x2", "bwin", base + h * 3600, p) for h, p in ((0, 0.40), (3, 0.40), (5, 0.45))]
        b = _mv_belief(hist, move, snapshots=snaps)
        assert "bookmaker=moved_after" in b["evidence"]
        assert _mv_p(b, "bookmaker_catchup") < 0.1 and b["top"]["cause"] == "news_or_injury"

    def test_sibling_move_raises_the_correlated_market_cause(self):
        hist, move, base = _mv_fixture(with_volume=False)
        snaps = [_mv_snap("polymarket:CHAMP-BRA", "polymarket", base + h * 3600, p, event_urn="urn:e-champ")
                 for h, p in ((0, 0.20), (2, 0.20), (4, 0.25))]
        b = _mv_belief(hist, move, snapshots=snaps)
        assert "sibling=moved" in b["evidence"]
        assert b["hypotheses"][1]["cause"] == "correlated_market" and _mv_p(b, "correlated_market") >= 0.25
        assert b["undecided"] is True and b["needs_web_search"] is True
        assert "+500 bps" in next(d["note"] for d in b["evidence_detail"] if d["label"] == "sibling=moved")

    def test_open_dispute_dominates_when_the_rest_is_flat(self):
        hist, move, base = _mv_fixture(with_volume=False)
        snaps = ([_mv_snap("polymarket:CHAMP-BRA", "polymarket", base + h * 3600, p, event_urn="urn:e-champ")
                  for h, p in ((0, 0.30), (2, 0.30), (4, 0.301))]
                 + [_mv_snap("bwin:BRA-1x2", "bwin", base + h * 3600, 0.40) for h in (0, 2, 5)])
        cached = {"cache_id": "kalshi:BRA", "status": "disputed", "event_urn": "urn:e1", "related_team_urns": ["urn:t:bra"]}
        b = _mv_belief(hist, move, snapshots=snaps, cached=cached)
        assert set(b["evidence"]) == {"dispute=open", "sibling=flat", "bookmaker=flat"}
        assert b["top"]["cause"] == "resolution_ambiguity" and b["undecided"] is False
        assert b["stance"] == "abstain_contract_risk"
        assert b["needs_web_search"] is False  # news is far below the 0.25 floor once a dispute is open

    def test_volume_spike_raises_news_and_normal_volume_is_mild(self):
        hist, move, _ = _mv_fixture(leg_volume=400)
        spike = _mv_belief(hist, move)
        assert "volume=spike" in spike["evidence"] and _mv_p(spike, "news_or_injury") > 0.35
        hist, move, _ = _mv_fixture(leg_volume=100)
        normal = _mv_belief(hist, move)
        assert "volume=normal" in normal["evidence"] and abs(_mv_p(normal, "news_or_injury") - 0.35) < 0.05

    def test_thin_liquidity_stands_in_when_the_venue_history_has_no_volume(self):
        hist, move, _ = _mv_fixture(with_volume=False)
        b = _mv_belief(hist, move, cached={"cache_id": "polymarket:x", "liquidity": 800, "status": "active"})
        assert b["evidence"][0] == "volume=thin"
        assert "liquidity 800" in b["evidence_detail"][0]["note"]

    def test_wide_spread_is_read_from_the_book_when_there_are_no_trades(self):
        hist, move, _ = _mv_fixture(with_volume=False)
        state = {"trades": [], "book": {"outcomes": [{"name": "Yes", "best_bid": 0.40, "best_ask": 0.48, "spread": 0.08,
                                                       "bids": [{"price": 0.40, "size": 10}], "asks": [{"price": 0.48, "size": 10}]}]}}
        b = _mv_belief(hist, move, market_state=state)
        assert "orderbook=wide_spread" in b["evidence"]
        deep = {"trades": [], "book": {"outcomes": [{"name": "Yes", "spread": 0.01,
                                                      "bids": [{"price": 0.5, "size": 600}], "asks": [{"price": 0.51, "size": 600}]}]}}
        assert "orderbook=deep" in _mv_belief(hist, move, market_state=deep)["evidence"]

    def test_web_search_that_finds_nothing_lowers_news(self):
        hist, move, _ = _mv_fixture(with_volume=False)
        before = _mv_belief(hist, move)
        after = _mv_belief(hist, move, research="Nothing specific was reported about this fixture in the last day.",
                        research_sources=[], research_ran=True)
        assert "news=not_found" in after["evidence"]
        assert _mv_p(after, "news_or_injury") < _mv_p(before, "news_or_injury")
        assert after["needs_web_search"] is False and after["web_search_run"] is True

    def test_no_move_returns_an_inapplicable_belief(self):
        quiet = [{"ts": _MV_T0 + i * 3600, "price": 0.50} for i in range(5)]
        move = detect_price_move({"params": {"history": quiet, "min_move_bps": 200}})["data"]
        b = _mv_belief(quiet, move)
        assert b["applicable"] is False and b["hypotheses"] == [] and b["stance"] == "no_move"
        assert b["needs_web_search"] is False and b["warnings"]

    def test_same_inputs_same_belief_and_unobserved_signals_carry_reasons(self):
        hist, move, _ = _mv_fixture(leg_volume=20)
        a, b = _mv_belief(hist, move), _mv_belief(hist, move)
        assert a == b
        reasons = {u["signal"]: u["reason"] for u in a["unobserved"]}
        assert "snapshot store" in reasons["bookmaker"] and "value-of-information" in reasons["news"]
        assert "market_state" in reasons["orderbook"]

    def test_catalog_and_likelihood_table_are_complete(self):
        causes = set(_module.MOVE_CAUSES)
        assert abs(sum(h["prior"] for h in _module.MOVE_HYPOTHESES) - 1.0) < 1e-9
        for label, row in _module.MOVE_LIKELIHOOD.items():
            assert set(row) == causes, label
            assert all(0.0 < v <= 1.0 for v in row.values()), label
        emitted = {"volume=spike", "volume=thin", "volume=normal", "orderbook=single_fill", "orderbook=many_fills",
                   "orderbook=wide_spread", "orderbook=deep", "bookmaker=moved_first", "bookmaker=moved_after",
                   "bookmaker=flat", "sibling=moved", "sibling=flat", "dispute=open", "dispute=none",
                   "news=found", "news=not_found"}
        assert emitted == set(_module.MOVE_LIKELIHOOD)
        assert set(_module.MOVE_STANCE) == causes

    def test_timestamps_accept_epoch_seconds_millis_and_mv_iso(self):
        assert _module._ts_epoch(1_750_000_000) == 1_750_000_000
        assert _module._ts_epoch(1_750_000_000_000) == 1_750_000_000
        assert _module._ts_epoch("1750000000") == 1_750_000_000
        assert _module._ts_epoch("2025-06-15T15:06:40Z") == 1_750_000_000
        assert _module._ts_epoch("2025-06-15T15:06:40+00:00") == 1_750_000_000
        assert _module._ts_epoch(None) is None and _module._ts_epoch("not a date") is None and _module._ts_epoch(True) is None


# -- OG Edge fatia 3: calibration sample, settlement, Brier per source, learned weights ----

def _cal_row(i, won, post, model, market, *, kalshi=None, polymarket=None, kickoff="2026-06-19T18:00:00+00:00",
             competition="world-cup-2026", status="settled"):
    sources = [{"source": "model", "family": "model", "p": model, "weight": 0.8, "follower_of": None}]
    if kalshi is not None:
        sources.append({"source": "kalshi", "family": "kalshi", "p": kalshi, "weight": 0.4, "follower_of": None})
    if polymarket is not None:
        sources.append({"source": "polymarket", "family": "polymarket", "p": polymarket, "weight": 0.6, "follower_of": None})
    row = {"_id": f"urn:ev:{i}:home_win:cal", "event_urn": f"urn:ev:{i}", "outcome": "home_win",
           "competition": competition, "kickoff": kickoff, "fixture_id": str(i),
           "posterior_prob": post, "model_prob": model, "market_prob": market, "sources": sources, "status": status}
    if status == "settled":
        row["won"] = won
    return row


def _cal_sample(n_each=30):
    """60 settled legs: half quoted at 0.7 (70% win), half at 0.3 (30% win).

    posterior is calibrated (0.7/0.3), the market (= kalshi) is flatter (0.6/0.4), the model
    overconfident (0.9/0.1). Brier: posterior .21, market .22, model .25 -- posterior beats market."""
    rows = []
    for i in range(n_each):
        won = 1 if i < round(0.7 * n_each) else 0
        rows.append(_cal_row(i, won, 0.7, 0.9, 0.6, kalshi=0.6))
    for i in range(n_each):
        won = 1 if i < round(0.3 * n_each) else 0
        rows.append(_cal_row(100 + i, won, 0.3, 0.1, 0.4, kalshi=0.4))
    return rows


_CAL_NOW = "2026-07-01T00:00:00+00:00"


class TestCalibrationSampleAndSettlement:
    def test_ledger_builder_also_emits_one_calibration_row_per_leg(self):
        markets = [_mkt("kalshi", "Brazil", 0.50, cache_id="c-bra"),
                   _mkt("kalshi", "Draw", 0.30, cache_id="c-tie"),
                   _mkt("kalshi", "Morocco", 0.22, cache_id="c-mar")]
        out = build_signal_ledger_rows({"params": {"forecasts": [_ledger_forecast()], "markets": markets,
                                                    "existing_ids": [], "existing_calibration_ids": []}})["data"]
        cal = {r["_id"]: r for r in out["calibration_rows"]}
        assert out["calibration_count"] == 3 and set(cal) == {"urn:ev:1:home_win:cal", "urn:ev:1:draw:cal", "urn:ev:1:away_win:cal"}
        row = cal["urn:ev:1:home_win:cal"]
        assert row["metadata"] == {"event_urn": "urn:ev:1", "outcome": "home_win", "kind": "calibration"}
        assert row["competition"] == "world-cup-2026" and row["status"] == "pending" and row["fixture_id"] == "100"
        assert row["market_prob"] == 0.50 and row["model_prob"] == 0.6 and row["posterior_prob"] is not None
        assert {s["family"] for s in row["sources"]} == {"model", "kalshi"}
        assert row["weights_used"]["kalshi"] == 0.4 and row["weights_source"] == "default"
        # the value ledger is unchanged: only the value leg lands there
        assert [r["_id"] for r in out["ledger_rows"]] == ["urn:ev:1:home_win"]

    def test_calibration_rows_are_insert_only_and_optional(self):
        markets = [_mkt("kalshi", "Brazil", 0.50, cache_id="c-bra")]
        out = build_signal_ledger_rows({"params": {"forecasts": [_ledger_forecast()], "markets": markets, "existing_ids": [],
                                                    "existing_calibration_ids": ["urn:ev:1:home_win:cal"]}})["data"]
        assert out["calibration_rows"] == []
        out = build_signal_ledger_rows({"params": {"forecasts": [_ledger_forecast()], "markets": markets, "existing_ids": [],
                                                    "emit_calibration": False}})["data"]
        assert out["calibration_rows"] == [] and out["calibration_count"] == 0

    def test_learned_weights_flow_into_the_logged_posterior(self):
        markets = [_mkt("kalshi", "Brazil", 0.50, cache_id="c-bra")]
        out = build_signal_ledger_rows({"params": {"forecasts": [_ledger_forecast()], "markets": markets, "existing_ids": [],
                                                    "source_weights": {"kalshi": 0.9, "model": 0.5},
                                                    "weights_updated_at": "2026-06-18T06:00:00+00:00"}})["data"]
        row = out["calibration_rows"][0]
        assert row["weights_used"]["kalshi"] == 0.9 and row["weights_source"] == "learned"

    def test_settlement_marks_won_and_leaves_unfinished_pending(self):
        pending = [_cal_row(1, None, 0.7, 0.9, 0.6, kalshi=0.6, status="pending"),
                   _cal_row(2, None, 0.3, 0.1, 0.4, kalshi=0.4, status="pending")]
        pending[1]["outcome"] = "away_win"
        done = _cal_row(3, 1, 0.5, 0.5, 0.5, kalshi=0.5)
        done["settled_at"] = "earlier"
        fixtures = [{"fixture": {"id": "1", "status": {"short": "FT"}}, "goals": {"home": 2, "away": 0}},
                    {"fixture": {"id": "3", "status": {"short": "FT"}}, "goals": {"home": 0, "away": 1}}]
        out = settle_calibration_rows({"params": {"rows": pending + [done], "finished_fixtures": fixtures,
                                                   "now_iso": _CAL_NOW}})["data"]
        by = {r["_id"]: r for r in out["rows"]}
        assert out["settled_count"] == 1
        assert by["urn:ev:1:home_win:cal"]["won"] == 1 and by["urn:ev:1:home_win:cal"]["actual_outcome"] == "home_win"
        assert by["urn:ev:1:home_win:cal"]["status"] == "settled" and by["urn:ev:1:home_win:cal"]["settled_at"] == _CAL_NOW
        assert by["urn:ev:2:home_win:cal"]["status"] == "pending"          # fixture 2 not final
        assert by["urn:ev:3:home_win:cal"]["settled_at"] == "earlier"      # already settled -> untouched


class TestComputeCalibration:
    def test_scores_every_probability_and_posterior_beats_market(self):
        rep = compute_calibration({"params": {"rows": _cal_sample(), "now_iso": _CAL_NOW}})["data"]["calibration"]
        assert rep["version"] == "calibration v0" and rep["n_resolved"] == 60 and rep["sample_size_sufficient"] is True
        assert rep["brier"] == 0.21 and rep["brier_market_baseline"] == 0.22 and rep["brier_model"] == 0.25
        assert rep["posterior_beats_market"] is True
        assert rep["brier_uniform_baseline"] == round((30 * (2 / 3) ** 2 + 30 * (1 / 3) ** 2) / 60, 4)  # 30 wins of 60 at p=1/3
        assert rep["log_loss"] < rep["log_loss_market"]
        assert rep["calibration_error"] == 0.0      # 0.7 came true 70%, 0.3 came true 30%
        bins = {b["bin"]: b for b in rep["reliability"]}
        assert bins["0.7-0.8"] == {"bin": "0.7-0.8", "predicted": 0.7, "observed": 0.7, "n": 30}
        assert bins["0.3-0.4"]["observed"] == 0.3 and sum(b["n"] for b in rep["reliability"]) == 60
        assert set(rep["by_source"]) == {"model", "kalshi"}
        assert rep["by_source"]["kalshi"]["brier"] == 0.22 and rep["by_source"]["model"]["brier"] == 0.25
        assert rep["competition"] == "all" and rep["cutoff"].startswith("2026-04-02")
        assert "beats market" in rep["summary"]

    def test_weights_move_towards_the_sharper_source_and_stay_bounded(self):
        rep = compute_calibration({"params": {"rows": _cal_sample(), "now_iso": _CAL_NOW}})["data"]["calibration"]
        w0, w1 = rep["weights_in_use"], rep["weights_learned"]
        assert w0 == {"model": 0.8, "bookmaker": 1.0, "polymarket": 0.6, "kalshi": 0.4}
        # kalshi (Brier .22) is the best eligible source -> target 1.0; model (Brier .25) -> target .88
        assert w1["kalshi"] == round(0.8 * 0.4 + 0.2 * 1.0, 4) == 0.52
        assert w1["model"] == round(0.8 * 0.8 + 0.2 * (0.22 / 0.25), 4)
        assert w1["bookmaker"] == 1.0 and w1["polymarket"] == 0.6      # no rows priced by them -> unchanged
        assert rep["weights_updated"] == ["kalshi", "model"] and rep["weights_updated_at"] == _CAL_NOW
        assert all(0.1 <= v <= 1.0 for v in w1.values())
        assert rep["by_source"]["kalshi"]["weight_in_use"] == 0.4 and rep["by_source"]["kalshi"]["weight_learned"] == 0.52

    def test_update_chains_from_the_weights_in_use(self):
        rep = compute_calibration({"params": {"rows": _cal_sample(), "now_iso": _CAL_NOW,
                                              "weights_in_use": {"kalshi": 0.52, "model": 0.816}}})["data"]["calibration"]
        assert rep["weights_learned"]["kalshi"] == round(0.8 * 0.52 + 0.2 * 1.0, 4)   # keeps drifting to 1.0
        assert rep["weights_in_use"]["bookmaker"] == 1.0                                # defaults fill the gaps

    def test_insufficient_sample_keeps_weights_and_carries_the_previous_timestamp(self):
        rep = compute_calibration({"params": {"rows": _cal_sample(n_each=10), "now_iso": _CAL_NOW,
                                              "previous_weights_updated_at": "2026-06-01T00:00:00+00:00"}})["data"]["calibration"]
        assert rep["n_resolved"] == 20 and rep["sample_size_sufficient"] is False
        assert rep["by_source"]["kalshi"]["sample_sufficient"] is False
        assert rep["weights_learned"] == rep["weights_in_use"] and rep["weights_updated"] == []
        assert rep["weights_updated_at"] == "2026-06-01T00:00:00+00:00"
        assert "unchanged" in rep["summary"]

    def test_window_competition_and_venue_filters(self):
        rows = _cal_sample()
        old = _cal_row(999, 1, 0.7, 0.9, 0.6, kalshi=0.6, kickoff="2026-01-01T18:00:00+00:00")   # outside 90d
        other = _cal_row(998, 1, 0.7, 0.9, 0.6, kalshi=0.6, competition="copa-america")
        pending = _cal_row(997, None, 0.7, 0.9, 0.6, kalshi=0.6, status="pending")
        rep = compute_calibration({"params": {"rows": rows + [old, other, pending], "now_iso": _CAL_NOW,
                                              "competition": "world-cup-2026", "venue": "kalshi"}})["data"]["calibration"]
        assert rep["n_resolved"] == 60 and rep["n_outside_window"] == 1 and rep["n_pending"] == 1
        assert rep["competition"] == "world-cup-2026" and rep["venue"] == "kalshi"
        assert rep["venue_stats"] == rep["by_source"]["kalshi"] and "warnings" not in rep
        wide = compute_calibration({"params": {"rows": rows + [old], "now_iso": _CAL_NOW, "window_days": 0}})["data"]["calibration"]
        assert wide["n_resolved"] == 61 and wide["cutoff"] is None
        missing = compute_calibration({"params": {"rows": rows, "now_iso": _CAL_NOW, "venue": "bookmaker"}})["data"]["calibration"]
        assert missing["venue_stats"] is None and missing["warnings"] == ["no settled rows priced by 'bookmaker' in the window"]

    def test_empty_sample_is_explicit(self):
        rep = compute_calibration({"params": {"rows": [], "now_iso": _CAL_NOW}})["data"]["calibration"]
        assert rep["n_resolved"] == 0 and rep["brier"] is None and rep["posterior_beats_market"] is None
        assert rep["reliability"] == [] and rep["by_source"] == {}
        assert rep["weights_learned"] == rep["weights_in_use"] and rep["weights_updated_at"] is None
        assert rep["summary"].startswith("No settled calibration rows")

    def test_multiple_sources_of_one_family_are_averaged_per_row(self):
        row = _cal_row(1, 1, 0.6, 0.6, 0.6, kalshi=0.6)
        row["sources"] += [{"source": "bwin", "family": "bookmaker", "p": 0.5}, {"source": "betano", "family": "bookmaker", "p": 0.7}]
        rep = compute_calibration({"params": {"rows": [row], "now_iso": _CAL_NOW, "min_sample": 1}})["data"]["calibration"]
        assert rep["by_source"]["bookmaker"]["n"] == 1 and rep["by_source"]["bookmaker"]["brier"] == round((0.6 - 1) ** 2, 4)

    def test_report_is_deterministic_and_carries_the_store_id(self):
        out = compute_calibration({"params": {"rows": _cal_sample(), "now_iso": _CAL_NOW}})["data"]
        again = compute_calibration({"params": {"rows": _cal_sample(), "now_iso": _CAL_NOW}})["data"]
        assert out == again and out["_id"] == "worldcup:calibration-report:aggregate"
        assert out["metadata"] == {"event_urn": "worldcup:calibration-report:aggregate"}


class TestSignalWeightsProvenance:
    def test_default_weights_are_labelled_and_point_at_calibration(self):
        markets = [_mkt("kalshi", "Brazil", 0.50, cache_id="c-bra")]
        sig = compute_signal({"params": {"forecast": _ledger_forecast(), "markets": markets, "event_urn": "urn:ev:1"}})["data"]["signal"]
        post = sig["posterior"]
        assert post["weights_source"] == "default" and post["weights_updated_at"] is None
        assert post["calibration_ref"] == "/world-cup/v1/calibration?competition=world-cup-2026" and post["weights"]["kalshi"] == 0.4

    def test_learned_weights_replace_the_priors(self):
        markets = [_mkt("kalshi", "Brazil", 0.50, cache_id="c-bra")]
        sig = compute_signal({"params": {"forecast": _ledger_forecast(), "markets": markets, "event_urn": "urn:ev:1",
                                         "source_weights": {"kalshi": 0.52, "model": 0.816},
                                         "weights_updated_at": "2026-07-01T00:00:00+00:00"}})["data"]["signal"]
        post = sig["posterior"]
        assert post["weights_source"] == "learned" and post["weights_updated_at"] == "2026-07-01T00:00:00+00:00"
        assert post["weights"]["kalshi"] == 0.52


class TestStoreKeyRoundTrip:
    """Rows read back from the document store come WITHOUT `metadata` (the runner keeps it on the
    document, not in `value`); re-saving them must re-attach the upsert key or the whole batch
    collapses into one document -- seen live on world-cup-2: 5 settled legs -> 1 document."""

    def _loaded(self, row):
        loaded = dict(row)
        loaded.pop("metadata", None)   # what `d.get('value')` gives back
        return loaded

    def test_settled_calibration_rows_carry_metadata_and_id_again(self):
        pending = [self._loaded(_cal_row(1, None, 0.7, 0.9, 0.6, kalshi=0.6, status="pending")),
                   self._loaded(_cal_row(2, None, 0.3, 0.1, 0.4, kalshi=0.4, status="pending"))]
        fixtures = [{"fixture": {"id": "1", "status": {"short": "FT"}}, "goals": {"home": 2, "away": 0}},
                    {"fixture": {"id": "2", "status": {"short": "FT"}}, "goals": {"home": 1, "away": 1}}]
        out = settle_calibration_rows({"params": {"rows": pending, "finished_fixtures": fixtures, "now_iso": _CAL_NOW}})["data"]
        metas = [r["metadata"] for r in out["settled_rows"]]
        assert metas == [{"event_urn": "urn:ev:1", "outcome": "home_win", "kind": "calibration"},
                         {"event_urn": "urn:ev:2", "outcome": "home_win", "kind": "calibration"}]
        assert [r["_id"] for r in out["settled_rows"]] == ["urn:ev:1:home_win:cal", "urn:ev:2:home_win:cal"]
        assert len({tuple(sorted(m.items())) for m in metas}) == 2   # distinct upsert keys

    def test_settlement_and_report_dedupe_a_collapsed_leftover(self):
        pending = self._loaded(_cal_row(1, None, 0.7, 0.9, 0.6, kalshi=0.6, status="pending"))
        stray = dict(_cal_row(1, 0, 0.7, 0.9, 0.6, kalshi=0.6))      # same _id, already settled, saved with empty metadata
        stray["metadata"] = {}
        out = settle_calibration_rows({"params": {"rows": [pending, stray], "finished_fixtures": [], "now_iso": _CAL_NOW}})["data"]
        assert len(out["rows"]) == 1 and out["rows"][0]["status"] == "settled"
        assert out["rows"][0]["metadata"] == {"event_urn": "urn:ev:1", "outcome": "home_win", "kind": "calibration"}
        rep = compute_calibration({"params": {"rows": [pending, stray, stray], "now_iso": _CAL_NOW}})["data"]["calibration"]
        assert rep["n_resolved"] == 1 and rep["n_pending"] == 0

    def test_clv_settlement_re_attaches_the_ledger_key(self):
        row = {"_id": "urn:ev:1:home_win", "event_urn": "urn:ev:1", "outcome": "home_win", "outcome_name": "Brazil",
               "cache_id": "c-bra", "entry_price": 0.28, "fixture_id": "100", "kickoff": "2026-06-19T18:00:00+00:00",
               "confidence_tier": "high", "status": "pending"}     # as loaded: no metadata
        snaps = [_snap("c-bra", "2026-06-19T17:00:00+00:00", "Brazil", 0.34)]
        fixtures = [{"fixture": {"id": "100", "status": {"short": "FT"}}, "goals": {"home": 1, "away": 0}}]
        out = compute_clv({"params": {"ledger_rows": [row, dict(row)], "snapshots": snaps, "finished_fixtures": fixtures}})["data"]
        assert out["settled_count"] == 1 and len(out["ledger"]) == 1
        assert out["settled_rows"][0]["metadata"] == {"event_urn": "urn:ev:1", "outcome": "home_win"}
        assert out["settled_rows"][0]["_id"] == "urn:ev:1:home_win"


# -- OG Edge fatia 4: competition registry -----------------------------------------------

resolve_competition = _module.resolve_competition
competition_profile = _module.competition_profile
mint_event_identity_fn = _module.mint_event_identity
build_event_forecasts_fn = _module.build_event_forecasts


class TestCompetitionRegistry:
    def test_resolution_by_slug_league_urn_and_code_with_world_cup_default(self):
        assert competition_profile("brasileirao-2026")["api_football"]["league"] == "71"
        assert competition_profile("71")["slug"] == "brasileirao-2026"
        assert competition_profile("urn:machina:sport:soccer:competition:premier-league-2026:eng")["slug"] == "premier-league-2026"
        assert competition_profile("uefa")["slug"] == "champions-league-2026"
        default = competition_profile(None)
        assert default["slug"] == "world-cup-2026" and default["resolved"] is True
        unknown = competition_profile("nba-2026")
        assert unknown["slug"] == "world-cup-2026" and unknown["resolved"] is False

    def test_resolve_command_honours_explicit_overrides_and_lists_the_registry(self):
        d = resolve_competition({"params": {"competition": "brasileirao-2026"}})["data"]
        assert d["league"] == "71" and d["season"] == "2026" and d["competition_code"] == "bra"
        assert d["search_query"] == "Brasileirão Série A" and d["knockout"] is False and d["warnings"] == []
        d = resolve_competition({"params": {"competition": "brasileirao-2026", "season": "2027", "query": "Flamengo"}})["data"]
        assert d["season"] == "2027" and d["search_query"] == "Flamengo" and d["league"] == "71"
        d = resolve_competition({"params": {"competition": "nba-2026"}})["data"]
        assert d["competition_slug"] == "world-cup-2026" and d["warnings"]
        wc = resolve_competition({"params": {}})["data"]
        assert wc["league"] == "1" and wc["sr_season_id"] == "sr:season:101177" and wc["kalshi_sport"] == "worldcup"
        listing = resolve_competition({"params": {"list": True}})["data"]
        assert listing["default"] == "world-cup-2026" and {c["slug"] for c in listing["competitions"]} >= {"world-cup-2026", "brasileirao-2026"}
        assert all(isinstance(c["market_terms"], list) for c in listing["competitions"])

    def test_market_gate_follows_the_competition(self):
        rec = _poly_record(id="777", question="Will Flamengo win the 2026 Brasileirão Série A?", slug="brasileirao-2026-winner")
        under_default = normalize_market_sources({"params": {"polymarket_markets": {"markets": [rec]}}})["data"]
        assert under_default["count"] == 0 and "FIFA World Cup 2026" in under_default["warnings"][0]
        under_bra = normalize_market_sources({"params": {"polymarket_markets": {"markets": [rec]}, "competition": "brasileirao-2026"}})["data"]
        assert under_bra["count"] == 1 and under_bra["markets"][0]["competition"] == "brasileirao-2026"
        # a World Cup market still passes the default gate and is tagged with the default slug
        wc = normalize_market_sources({"params": {"polymarket_markets": {"markets": [_poly_record()]}}})["data"]
        assert wc["count"] == 1 and wc["markets"][0]["competition"] == "world-cup-2026"

    def test_events_are_minted_with_the_competition_code_and_urn(self):
        fixture = {"fixture": {"id": "9001", "date": "2026-09-20T19:00:00+00:00", "status": {"short": "NS"}, "venue": {"name": "Maracanã", "city": "Rio de Janeiro"}},
                   "teams": {"home": {"name": "Flamengo"}, "away": {"name": "Palmeiras"}}}
        out = mint_event_identity_fn({"params": {"fixtures": [fixture], "competition_slug": "brasileirao-2026"}})["data"]
        ev = (out.get("events") or out.get("iptc_events") or [None])[0]
        assert ev is not None
        assert ev["_id"].startswith("urn:machina:sport:soccer:event:") and ev["_id"].endswith(":bra")
        assert ev["sport:competition"]["@id"] == "urn:machina:sport:soccer:competition:brasileirao-serie-a-2026:bra"
        assert ev["sport:competition"]["name"] == "Brasileirão Série A 2026" and ev["machina_competition_slug"] == "brasileirao-2026"
        wc = mint_event_identity_fn({"params": {"fixtures": [fixture]}})["data"]
        wc_ev = (wc.get("events") or wc.get("iptc_events"))[0]
        assert wc_ev["_id"].endswith(":wor") and wc_ev["machina_competition_slug"] == "world-cup-2026"

    def test_forecast_signal_ledger_and_calibration_inherit_the_competition(self):
        fc = _ledger_forecast()
        fc["competition"] = "brasileirao-2026"
        markets = [_mkt("kalshi", "Brazil", 0.50, cache_id="c-bra")]
        sig = compute_signal({"params": {"forecast": fc, "markets": markets, "event_urn": "urn:ev:1"}})["data"]["signal"]
        assert sig["posterior"]["competition"] == "brasileirao-2026"
        assert sig["posterior"]["calibration_ref"] == "/world-cup/v1/calibration?competition=brasileirao-2026"
        out = build_signal_ledger_rows({"params": {"forecasts": [fc], "markets": markets, "existing_ids": []}})["data"]
        assert {r["competition"] for r in out["calibration_rows"]} == {"brasileirao-2026"}
        default_sig = compute_signal({"params": {"forecast": _ledger_forecast(), "markets": markets, "event_urn": "urn:ev:1"}})["data"]["signal"]
        assert default_sig["posterior"]["competition"] == "world-cup-2026"

    def test_belief_priors_follow_the_competition_catalog(self):
        hist, move, _ = _mv_fixture(with_volume=False)
        wc = _mv_belief(hist, move, cached={"cache_id": "kalshi:BRA", "competition": "world-cup-2026"})
        bra = _mv_belief(hist, move, cached={"cache_id": "kalshi:BRA", "competition": "brasileirao-2026"})
        assert wc["competition"] == "world-cup-2026" and wc["priors_source"] == "competition"
        assert bra["competition"] == "brasileirao-2026" and bra["priors_source"] == "default"
        # knockout competition: resolution ambiguity starts higher, everything still sums to 1
        assert _mv_p(wc, "resolution_ambiguity") > _mv_p(bra, "resolution_ambiguity") == 0.08
        assert abs(sum(h["p"] for h in wc["hypotheses"]) - 1.0) < 1e-3
        assert next(h["prior"] for h in wc["hypotheses"] if h["cause"] == "resolution_ambiguity") == 0.12
        # a URN resolves too
        by_urn = _mv_belief(hist, move, cached={"cache_id": "kalshi:BRA", "competition_urn": "urn:machina:sport:soccer:competition:uefa-champions-league-2026:uefa"})
        assert by_urn["competition"] == "champions-league-2026"

    def test_calibration_reports_split_by_competition_and_chain_their_own_weights(self):
        rows = _cal_sample()
        for r in rows[:30]:
            r["competition"] = "brasileirao-2026"
        out = compute_calibration({"params": {"rows": rows, "now_iso": _CAL_NOW, "split_by_competition": True,
                                              "weights_by_competition": {"brasileirao-2026": {"kalshi": 0.9}},
                                              "updated_by_competition": {"brasileirao-2026": "2026-06-20T00:00:00+00:00"}}})["data"]
        ids = [r["_id"] for r in out["reports"]]
        assert ids == ["worldcup:calibration-report:aggregate", "worldcup:calibration-report:brasileirao-2026", "worldcup:calibration-report:world-cup-2026"]
        assert out["competitions"] == ["brasileirao-2026", "world-cup-2026"]
        by = {r["calibration"]["competition"]: r["calibration"] for r in out["reports"]}
        assert by["all"]["n_resolved"] == 60 and by["brasileirao-2026"]["n_resolved"] == 30 and by["world-cup-2026"]["n_resolved"] == 30
        assert by["brasileirao-2026"]["weights_in_use"]["kalshi"] == 0.9          # chained from its own report
        assert by["brasileirao-2026"]["weights_updated"] == ["kalshi", "model"] and by["brasileirao-2026"]["weights_updated_at"] == _CAL_NOW
        assert by["brasileirao-2026"]["weights_learned"]["kalshi"] == round(0.8 * 0.9 + 0.2 * 1.0, 4)   # chained from 0.9, not 0.4
        assert all(r["metadata"] == {"event_urn": r["_id"]} for r in out["reports"])
        single = compute_calibration({"params": {"rows": rows, "now_iso": _CAL_NOW, "competition": "world-cup-2026"}})["data"]
        assert single["_id"] == "worldcup:calibration-report:world-cup-2026" and "reports" not in single

    def test_knockout_ties_settle_on_regulation_time(self):
        aet = {"fixture": {"id": "500", "status": {"short": "AET"}}, "goals": {"home": 2, "away": 1},
               "score": {"fulltime": {"home": 1, "away": 1}, "extratime": {"home": 1, "away": 0}}}
        ft = {"fixture": {"id": "501", "status": {"short": "FT"}}, "goals": {"home": 0, "away": 3},
              "score": {"fulltime": {"home": 0, "away": 3}}}
        assert _module._final_results_by_fixture([aet, ft]) == {"500": (1, 1), "501": (0, 3)}
        assert _module._final_results_by_fixture([aet], regulation_time=False) == {"500": (2, 1)}
        row = _cal_row(1, None, 0.7, 0.9, 0.99, kalshi=0.99, status="pending")
        row["outcome"] = "draw"
        row["fixture_id"] = "500"
        out = settle_calibration_rows({"params": {"rows": [row], "finished_fixtures": [aet], "now_iso": _CAL_NOW}})["data"]
        assert out["settled_rows"][0]["actual_outcome"] == "draw" and out["settled_rows"][0]["won"] == 1
