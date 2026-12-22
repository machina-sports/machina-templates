"""Offline tests for the SociaVault Instagram commands: missing counts and post attribution."""
import json
import runpy
from pathlib import Path
from unittest.mock import patch

import pytest

COMMANDS = runpy.run_path(str(Path(__file__).resolve().parents[1] / "connectors/sociavault/sociavault.py"))
COUNTS = ("followers_count", "following_count", "media_count")


def call(command, body, **params):
    with patch("urllib.request.urlopen") as get:
        get.return_value.__enter__.return_value.read.return_value = json.dumps(body).encode()
        result = COMMANDS[command]({"headers": {"api_key": "synthetic"}, "params": params})
        assert "previous_counts" not in get.call_args.args[0].full_url
    return result


def profile(username="sample", followers=1, following=2, media=3, previous=None):
    body = {"user": {"username": username, "edge_followed_by": {"count": followers},
                     "edge_follow": {"count": following}, "edge_owner_to_timeline_media": {"count": media}}}
    params = {"previous_counts": previous} if previous else {}
    return call("instagram_get_profile", body, handle="sample", **params)


def snapshot(handle="sample"):
    return {"handle": handle, "followers_count": 42, "following_count": 9, "media_count": 12}


def counts(result):
    assert result["status"] is True
    data = result["data"]["profile"]
    return [data[key] for key in COUNTS], data["missing_counts"], data["carried_counts"]


def test_complete_profile_keeps_real_zeros():
    assert counts(profile(followers=0, following=0, media="5")) == ([0, 0, 5], [], [])


def test_missing_count_is_unknown_and_named_not_zero_and_not_an_error():
    assert counts(profile(media=None)) == ([1, 2, None], ["media_count"], [])


def test_existing_callers_that_coerce_counts_still_work():
    data = profile(media=None)["data"]["profile"]
    assert int(data.get("media_count", 0) or 0) == 0


def test_missing_count_is_carried_from_the_same_handle_and_named():
    assert counts(profile(followers=None, following=0, previous=snapshot())) == ([42, 0, 3], [], ["followers_count"])


@pytest.mark.parametrize("kwargs, missing", [
    ({"followers": None, "previous": snapshot("different")}, ["followers_count"]),
    ({"followers": None, "previous": snapshot(), "username": "different"}, ["followers_count"]),
    ({"followers": None, "previous": "not a dict"}, ["followers_count"]),
    ({"followers": None, "following": None, "media": None, "previous": snapshot()}, list(COUNTS)),
])
def test_never_carries_across_accounts_or_without_a_current_count(kwargs, missing):
    values, reported, carried = counts(profile(**kwargs))
    assert reported == missing and carried == []
    assert [k for k, v in zip(COUNTS, values) if v is None] == missing


ITEM = {"code": "ABC", "user": {"username": "Publisher", "email": "private"},
        "usertags": {"in": {"0": {"user": {"username": "Tagged"}}}},
        "coauthor_producers": [{"username": "Coauthor"}], "like_count": 0, "comment_count": -1}


def post(**params):
    return call("instagram_get_posts", {"items": [ITEM]}, handle="publisher", **params)["data"]["posts"][0]


def test_post_attribution_is_opt_in():
    assert not {"tagged", "coauthors", "author"} & post().keys()


def test_post_attribution_returns_handles_only_and_keeps_missing_metrics_empty():
    data = post(attribution=True)
    assert (data["author"], data["coauthors"], data["tagged"]) == ("publisher", ["coauthor"], ["tagged"])
    assert "private" not in str(data)
    assert (data["like_count"], data["play_count"], data["comment_count"]) == (0, None, None)


@pytest.mark.parametrize("command, params", [
    ("get_credits", {}),
    ("instagram_get_profile", {"handle": "sample"}),
    ("instagram_get_posts", {"handle": "sample"}),
    ("instagram_get_reels", {"handle": "sample"}),
    ("instagram_get_post_info", {"url": "https://www.instagram.com/p/abc/"}),
    ("instagram_get_comments", {"url": "https://www.instagram.com/p/abc/"}),
    ("instagram_get_highlights", {"handle": "sample"}),
    ("instagram_get_transcript", {"url": "https://www.instagram.com/p/abc/"}),
])
def test_requests_name_their_client(command, params):
    # Python's default client name has been refused with HTTP 403 in front of this provider.
    with patch("urllib.request.urlopen") as get:
        get.return_value.__enter__.return_value.read.return_value = b"{}"
        COMMANDS[command]({"headers": {"api_key": "synthetic"}, "params": params})
        assert get.call_args.args[0].get_header("User-agent", "").startswith("MachinaSports/")
