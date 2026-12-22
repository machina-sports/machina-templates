"""invoke_video must not pay twice, wait forever, or hide a finished video. Offline."""
import ast
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS

import pytest
import requests

SOURCE = Path(__file__).resolve().parents[1] / "connectors/google-genai/google-genai.py"
NAMES = {"invoke_video", "_output_root", "_is_omni_video_model", "_download_generated_video"}
VIDEO_URI = "https://files.example.test/video.mp4"
DONE = {"done": True, "response": {"generateVideoResponse": {"generatedSamples": [{"video": {"uri": VIDEO_URI}}]}}}


class Provider:
    """Fake HTTP provider and clock: sleeping only moves the clock."""

    RequestException = requests.RequestException

    def __init__(self, polls, downloads):
        self.polls, self.downloads = list(polls), list(downloads)
        self.started, self.timeouts, self.now = 0, [], 0.0

    def post(self, url, timeout=None, **kwargs):
        self.started += 1
        self.timeouts.append(timeout)
        return self._answer((200, {"name": "operations/op-1"}))

    def get(self, url, timeout=None):
        self.timeouts.append(timeout)
        queue = self.downloads if url.startswith(VIDEO_URI) else self.polls
        return self._answer(queue.pop(0) if len(queue) > 1 else queue[0])

    @staticmethod
    def _answer(item):
        if isinstance(item, Exception):
            raise item
        response = requests.Response()
        response.status_code, body = item
        response._content = body if isinstance(body, bytes) else json.dumps(body).encode()
        return response

    def sleep(self, seconds):
        self.now += seconds
        assert self.now < 100_000, "waits forever"


def run(tmp_path, monkeypatch, polls=((200, DONE),), downloads=((200, b"mp4"),), **params):
    monkeypatch.setenv("MACHINA_WORK_DIR", str(tmp_path))
    provider = Provider(polls, downloads)
    scope = dict(os=os, json=json, tempfile=tempfile, Path=Path, requests=provider,
                 time=NS(sleep=provider.sleep, monotonic=lambda: provider.now),
                 OMNI_VIDEO_MODEL_PREFIX="gemini-omni", OMNI_DEFAULT_VIDEO_MODEL="gemini-omni-flash-preview")
    tree = ast.parse(SOURCE.read_text())
    body = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in NAMES]
    exec(compile(ast.Module(body=body, type_ignores=[]), str(SOURCE), "exec"), scope)
    result = scope["invoke_video"]({
        "headers": {"api_key": "test"},
        "params": {"prompt": "A stadium at night", "model_name": "veo-3.1-generate-preview", **params},
    })
    return result, provider


def test_video_is_generated_once_and_every_request_has_a_timeout(tmp_path, monkeypatch):
    result, provider = run(tmp_path, monkeypatch, polls=[(200, {}), (200, DONE)])
    assert result["status"] is True
    assert Path(result["data"]["video_path"]).read_bytes() == b"mp4"
    assert provider.started == 1
    assert all(provider.timeouts)


def test_failed_download_is_retried_without_a_new_generation(tmp_path, monkeypatch):
    result, provider = run(tmp_path, monkeypatch, downloads=[(503, b""), requests.ConnectionError("reset"), (200, b"mp4")])
    assert result["status"] is True
    assert provider.started == 1


def test_lost_download_reports_the_paid_video_instead_of_generating_again(tmp_path, monkeypatch):
    result, provider = run(tmp_path, monkeypatch, downloads=[(503, b"")])
    assert result["status"] is False
    assert provider.started == 1
    assert result["operation_name"] == "operations/op-1"
    assert VIDEO_URI in result["raw_api_response"]


@pytest.mark.parametrize("poll", [(503, {}), (200, {}), requests.ReadTimeout("slow")])
def test_waiting_ends(tmp_path, monkeypatch, poll):
    result, provider = run(tmp_path, monkeypatch, polls=[poll], max_wait_seconds=60)
    assert result["status"] is False
    assert result["operation_name"] == "operations/op-1"
    assert provider.now == 60


def test_refused_status_check_stops_at_once(tmp_path, monkeypatch):
    result, provider = run(tmp_path, monkeypatch, polls=[(403, {})])
    assert result["status"] is False and "403" in result["message"]
    assert provider.now == 10


def test_one_failed_status_check_does_not_lose_the_video(tmp_path, monkeypatch):
    result, _ = run(tmp_path, monkeypatch, polls=[requests.ReadTimeout("slow"), (500, {}), (200, DONE)])
    assert result["status"] is True


def test_empty_result_is_still_generated_again_up_to_max_retries(tmp_path, monkeypatch):
    result, provider = run(tmp_path, monkeypatch, polls=[(200, {"done": True, "response": {}})], max_retries=2)
    assert result["status"] is False
    assert provider.started == 3
