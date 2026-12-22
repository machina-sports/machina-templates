"""Polymarket connector: inputs reach the provider and its answers are read correctly. Offline."""
import io
import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse
import urllib.request

import pytest

SOURCE = Path(__file__).resolve().parents[1] / "connectors/polymarket/scripts/polymarket.py"
# Gamma sends these three lists as JSON text.
MARKET = {
    "id": "1", "question": "Will Arsenal win?", "active": True, "closed": False, "sportsMarketType": "moneyline",
    "outcomes": '["Yes", "No"]', "outcomePrices": '["0.62", "0.38"]', "clobTokenIds": '["tok-yes", "tok-no"]',
}
EVENT = {"id": "9", "title": "Arsenal vs Everton", "slug": "arsenal-everton", "active": True, "markets": [MARKET]}
OUTCOMES = [{"name": "Yes", "price": 0.62, "clob_token_id": "tok-yes"}, {"name": "No", "price": 0.38, "clob_token_id": "tok-no"}]


@pytest.fixture
def call(monkeypatch):
    # Same loading as the platform: the source runs in one namespace.
    scope = {}
    exec(compile(SOURCE.read_text(), str(SOURCE), "exec"), scope)

    def run(command, answer, request):
        seen = []

        def urlopen(req, timeout=None):
            url = urlparse(req.full_url)
            seen.append((url.path, {k: v[0] for k, v in parse_qs(url.query).items()}))
            return io.BytesIO(json.dumps(answer).encode())

        monkeypatch.setattr(urllib.request, "urlopen", urlopen)
        return scope[command](request), seen

    return run


def test_workflow_inputs_reach_the_provider(call):
    inputs = {"tag_id": 7, "limit": 5, "offset": 100, "sports_market_types": "moneyline", "active": True, "closed": False}
    _, seen = call("get_sports_markets", [], {"headers": {}, "params": inputs})
    path, query = seen[0]
    assert path == "/markets"
    assert query["tag_id"] == "7" and query["limit"] == "5" and query["offset"] == "100"
    assert query["sports_market_types"] == "moneyline"


def test_direct_inputs_still_work_and_unset_inputs_use_the_defaults(call):
    _, seen = call("get_sports_markets", [], {"limit": 5, "offset": None, "tag_id": ""})
    assert (seen[0][1]["limit"], seen[0][1]["offset"], seen[0][1]["tag_id"]) == ("5", "0", "1")
    _, seen = call("get_sports_markets", [], {"headers": {}, "params": {}, "limit": 5})
    assert seen[0][1]["limit"] == "5"
    _, seen = call("get_sports_markets", [], {"headers": {}, "params": {}})
    assert seen[0][1]["limit"] == "50"


@pytest.mark.parametrize("command, answer, params, markets", [
    ("get_sports_markets", [MARKET], {}, lambda d: d["markets"]),
    ("get_sports_events", [EVENT], {}, lambda d: d["events"][0]["markets"]),
    ("get_market_details", MARKET, {"market_id": "1"}, lambda d: [d]),
    ("get_event_details", EVENT, {"event_id": "9"}, lambda d: d["markets"]),
    ("search_markets", [EVENT], {"query": "arsenal"}, lambda d: d["markets"]),
])
def test_outcomes_are_names_with_prices_and_tokens(call, command, answer, params, markets):
    result, _ = call(command, answer, {"params": params})
    assert result["status"] is True, result
    market = markets(result["data"])[0]
    assert market["outcomes"] == OUTCOMES
    assert market["clob_token_ids"] == ["tok-yes", "tok-no"]


def test_event_is_found_by_slug(call):
    result, seen = call("get_event_details", [EVENT], {"params": {"slug": "arsenal-everton"}})
    assert seen == [("/events", {"slug": "arsenal-everton"})]
    assert result["data"]["id"] == "9"
    result, _ = call("get_event_details", [], {"params": {"slug": "none"}})
    assert result["status"] is False


def test_order_book_reports_the_best_prices(call):
    # The provider lists the worst level first.
    book = {"bids": [{"price": "0.01", "size": "100"}, {"price": "0.60", "size": "20"}],
            "asks": [{"price": "0.99", "size": "300"}, {"price": "0.62", "size": "5"}]}
    data = call("get_order_book", book, {"params": {"token_id": "tok-yes"}})[0]["data"]
    assert (data["best_bid"], data["best_ask"], data["spread"]) == (0.60, 0.62, 0.02)
    assert data["bids"][0]["price"] == 0.60 and data["asks"][0]["price"] == 0.62
