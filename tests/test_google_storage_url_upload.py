"""URL uploads keep the real file type, end, and leave no temp files. Offline."""
import importlib.util
import io
import json
from pathlib import Path
import tempfile

import pytest

SOURCE = Path(__file__).resolve().parents[1] / "connectors/google-storage/google-storage.py"
spec = importlib.util.spec_from_file_location("google_storage_url_tests", SOURCE)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

SA = json.dumps({"type": "service_account", "project_id": "fake-project"})


class Response(io.BytesIO):
    def __init__(self, content_type):
        super().__init__(b"file-bytes")
        self.headers = {"Content-Type": content_type} if content_type else {}


class Blob:
    def __init__(self, store, name):
        self.store, self.name, self.content_type = store, name, None

    def download_to_filename(self, path):
        self.store["source"] = self.name
        Path(path).write_bytes(b"file-bytes")
        self.content_type = "image/webp"

    def upload_from_file(self, f, content_type=None):
        self.store["uploaded"] = (f.read(), content_type)

    def reload(self):
        pass


class Client:
    def __init__(self, store):
        self.store = store

    def bucket(self, name):
        return self

    def blob(self, name):
        return Blob(self.store, name)


@pytest.fixture
def upload(tmp_path, monkeypatch):
    def run(url, header=None, error=None, **params):
        store = {}

        def urlopen(request, timeout=None):
            store["timeout"] = timeout
            if error:
                raise error
            return Response(header)

        monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
        monkeypatch.setattr(mod.urllib.request, "urlopen", urlopen)
        monkeypatch.setattr(mod.storage.Client, "from_service_account_json", staticmethod(lambda path: Client(store)))
        result = mod.invoke_upload({"headers": {"api_key": SA, "bucket_name": "b"}, "params": {"file_path": url, **params}})
        assert list(tmp_path.iterdir()) == [], "temp files left behind"
        return result, store

    return run


@pytest.mark.parametrize("url, header, params, expected", [
    ("https://example.com/photo", "image/webp", {}, "image/webp"),
    ("https://example.com/report.pdf", None, {}, "application/pdf"),
    ("https://example.com/report.pdf", "binary/octet-stream", {}, "application/pdf"),
    ("https://example.com/x", "image/webp", {"content_type": "image/avif"}, "image/avif"),
    ("https://example.com/x", None, {}, "application/octet-stream"),
])
def test_url_upload_keeps_the_file_type(upload, url, header, params, expected):
    result, store = upload(url, header, **params)
    assert result["status"] is True
    assert store["uploaded"] == (b"file-bytes", expected)
    assert store["timeout"]


def test_failed_download_leaves_no_temp_file(upload):
    result, store = upload("https://example.com/x.png", error=TimeoutError("timed out"))
    assert result["status"] == "error" and "uploaded" not in store


def test_storage_url_with_an_encoded_name_reads_the_real_object(upload):
    result, store = upload("https://storage.googleapis.com/src/clips/final%20cut.webp")
    assert result["status"] is True
    assert store["source"] == "clips/final cut.webp"
    assert store["uploaded"][1] == "image/webp"


@pytest.mark.parametrize("remote_path, link", [
    ("static/a-b_1.png", "static/a-b_1.png"),
    ("static/final cut.png", "static/final%20cut.png"),
    ("static/final%20cut.png", "static/final%2520cut.png"),
])
def test_returned_link_opens_the_stored_object(upload, remote_path, link):
    result, _ = upload("https://example.com/x.png", remote_path=remote_path)
    assert result["data"]["path"] == remote_path
    assert result["data"]["url"] == f"https://storage.googleapis.com/b/{link}"
    # The connector itself can read the link back.
    _, store = upload(result["data"]["url"])
    assert store["source"] == remote_path
