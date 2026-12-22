import importlib.util
import json
from pathlib import Path

import google.auth.transport.requests
import pytest
from google.auth import identity_pool

SOURCE = Path(__file__).resolve().parents[1] / "connectors/google-storage/google-storage.py"
spec = importlib.util.spec_from_file_location("google_storage_wif_tests", SOURCE)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

SCOPE = "https://www.googleapis.com/auth/cloud-platform"
CFG = {
    "type": "external_account",
    "audience": "//iam.googleapis.com/projects/123456789012/locations/global/workloadIdentityPools/example-pool/providers/example-provider",
    "subject_token_type": "urn:ietf:params:oauth:token-type:jwt",
    "token_url": "https://sts.googleapis.com/v1/token",
    "service_account_impersonation_url": "https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/example-sa@example-project.iam.gserviceaccount.com:generateAccessToken",
    "credential_source": {"file": "/var/run/secrets/gcp/token"},
}
SA = {"type": "service_account", "project_id": "fake-project", "client_email": "fake@fake-project.iam.gserviceaccount.com"}


class _Stop(Exception):
    pass


def _no_network(monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("network call attempted")

    monkeypatch.setattr(google.auth.transport.requests.Request, "__call__", boom)
    monkeypatch.setattr(identity_pool.Credentials, "refresh", boom)


def _upload(api_key, tmp_path, **extra):
    image = tmp_path / "x.png"
    image.write_bytes(b"\x89PNG")
    params = {"image_path": str(image), **extra}
    return mod.invoke_upload({"headers": {"api_key": api_key, "bucket_name": "b"}, "params": params})


def test_external_account_builds_federated_client_without_key_file(monkeypatch, tmp_path):
    _no_network(monkeypatch)
    captured = []

    def fake_client(**kwargs):
        captured.append(kwargs)
        raise _Stop

    monkeypatch.setattr(mod.storage, "Client", fake_client)
    monkeypatch.setattr(mod.storage.Client, "from_service_account_json", lambda *a, **k: pytest.fail("key path used"), raising=False)
    for value in (CFG, json.dumps(CFG)):
        result = _upload(value, tmp_path)
        assert result["status"] == "error"
    assert len(captured) == 2
    for kwargs in captured:
        assert type(kwargs["credentials"]).__module__ == "google.auth.identity_pool"
        assert SCOPE in kwargs["credentials"]._scopes
        assert kwargs["project"] is None


def test_external_account_passes_project_id_when_given(monkeypatch, tmp_path):
    _no_network(monkeypatch)
    captured = {}

    def fake_client(**kwargs):
        captured.update(kwargs)
        raise _Stop

    monkeypatch.setattr(mod.storage, "Client", fake_client)
    _upload(CFG, tmp_path, project_id="example-project")
    assert captured["project"] == "example-project"


REJECTED = {
    "foreign token_url": dict(CFG, token_url="https://token.example.com/v1/token"),
    "url credential_source": dict(CFG, credential_source={"url": "http://169.254.169.254/token"}),
    "string credential_source": dict(CFG, credential_source="/proc/self/environ"),
    "file plus url credential_source": dict(CFG, credential_source={"file": "/x", "url": "http://example.com"}),
    "foreign impersonation url": dict(
        CFG, service_account_impersonation_url="https://example.com/v1/projects/-/serviceAccounts/a@b.c:generateAccessToken"
    ),
}


@pytest.mark.parametrize("cfg", REJECTED.values(), ids=REJECTED.keys())
def test_rejected_federated_configs_fail_before_any_client(monkeypatch, tmp_path, cfg):
    _no_network(monkeypatch)
    monkeypatch.setattr(mod.storage, "Client", lambda **k: pytest.fail("client built"))
    result = _upload(cfg, tmp_path)
    assert result["status"] == "error"
    assert "workload identity" in result["message"]


def test_service_account_path_unchanged(monkeypatch, tmp_path):
    seen = []

    def fake_from_json(path):
        seen.append(json.loads(Path(path).read_text()))
        raise _Stop

    monkeypatch.setattr(mod.storage.Client, "from_service_account_json", staticmethod(fake_from_json))
    result = _upload(json.dumps(SA), tmp_path)
    assert result["status"] == "error"
    assert seen == [SA]


class _FakeBlob:
    def upload_from_file(self, f, content_type=None):
        f.read()

    def reload(self):
        pass


class _FakeClient:
    def bucket(self, name):
        return self

    def blob(self, name):
        return _FakeBlob()


def _download_headers(monkeypatch, url):
    seen = []

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        headers = {"Content-Type": "image/png"}

        def read(self, size=-1, _data=[b"\x89PNG"]):
            return _data.pop() if _data else b""

    def fake_urlopen(req, *a, **k):
        seen.append({k.lower(): v for k, v in req.header_items()})
        return _Resp()

    monkeypatch.setattr(mod.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(mod.storage.Client, "from_service_account_json", staticmethod(lambda path: _FakeClient()))
    result = mod.invoke_upload(
        {"headers": {"api_key": json.dumps(SA), "bucket_name": "b"}, "params": {"image_path": url}}
    )
    assert result["status"] is True, result
    assert len(seen) == 1
    return seen[0]


def test_instagram_cdn_download_sends_browser_headers_and_referer(monkeypatch):
    headers = _download_headers(monkeypatch, "https://scontent.cdninstagram.com/v/t51/x.jpg")
    assert headers["user-agent"].startswith("Mozilla/5.0 (")
    assert headers["referer"] == "https://www.instagram.com/"
    assert headers["accept"].startswith("image/")


def test_other_hosts_get_no_instagram_referer(monkeypatch):
    headers = _download_headers(monkeypatch, "https://example.com/x.jpg")
    assert headers["user-agent"].startswith("Mozilla/5.0 (")
    assert "referer" not in headers
