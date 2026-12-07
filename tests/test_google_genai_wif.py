import importlib.util
import json
from pathlib import Path

import google.auth.transport.requests
import pytest
from google.auth import identity_pool
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from google.oauth2 import service_account

SOURCE = Path(__file__).resolve().parents[1] / "connectors/google-genai/google-genai.py"
spec = importlib.util.spec_from_file_location("google_genai_wif_tests", SOURCE)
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


def _fake_service_account():
    pem = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    return {
        "type": "service_account",
        "project_id": "fake-project",
        "private_key_id": "fake",
        "private_key": pem,
        "client_email": "fake@fake-project.iam.gserviceaccount.com",
        "token_uri": "https://oauth2.googleapis.com/token",
    }


SA_FIXTURE = _fake_service_account()


class _Stop(Exception):
    pass


def _image_client_credentials(monkeypatch, credential):
    captured = {}

    def fake_client(**kwargs):
        captured.update(kwargs)
        raise _Stop

    monkeypatch.setattr(mod.genai, "Client", fake_client)
    mod.invoke_image(
        {"params": {"provider": "vertex_ai", "project_id": "p", "credential": credential, "prompt": "x"}}
    )
    return captured["credentials"]


def test_gcp_access_token_uses_federated_credentials(monkeypatch):
    refreshed = []

    def fake_refresh(self, request):
        refreshed.append(self)
        self.token = "federated-token"

    monkeypatch.setattr(identity_pool.Credentials, "refresh", fake_refresh)
    for value in (CFG, json.dumps(CFG)):
        assert mod._gcp_access_token(value) == "federated-token"
    assert all(type(c).__module__ == "google.auth.identity_pool" and SCOPE in c._scopes for c in refreshed)
    assert len(refreshed) == 2


def test_gcp_access_token_service_account_path_unchanged(monkeypatch):
    seen = []

    class Fake:
        token = "sa-token"

        def refresh(self, request):
            pass

    monkeypatch.setattr(
        service_account.Credentials,
        "from_service_account_info",
        classmethod(lambda cls, info, **kw: seen.append((info, kw)) or Fake()),
    )
    assert mod._gcp_access_token(json.dumps(SA_FIXTURE)) == "sa-token"
    assert seen == [(SA_FIXTURE, {"scopes": [SCOPE]})]


def test_image_call_site_uses_federated_credentials_for_external_account(monkeypatch):
    for value in (CFG, json.dumps(CFG)):
        cred = _image_client_credentials(monkeypatch, value)
        assert type(cred).__module__ == "google.auth.identity_pool"
        assert SCOPE in cred._scopes


def test_service_account_path_unchanged(monkeypatch):
    seen = []
    monkeypatch.setattr(
        service_account.Credentials,
        "from_service_account_info",
        classmethod(lambda cls, info, **kw: seen.append((info, kw)) or "SA"),
    )
    assert _image_client_credentials(monkeypatch, json.dumps(SA_FIXTURE)) == "SA"
    assert seen == [(SA_FIXTURE, {"scopes": [SCOPE]})]


def _no_network(monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("network call attempted")

    monkeypatch.setattr(google.auth.transport.requests.Request, "__call__", boom)
    monkeypatch.setattr(identity_pool.Credentials, "refresh", boom)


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
def test_rejected_federated_configs_fail_before_any_network_call(monkeypatch, cfg):
    _no_network(monkeypatch)
    with pytest.raises(ValueError):
        mod._google_credentials(cfg, [SCOPE])
    with pytest.raises(ValueError):
        mod._gcp_access_token(cfg)
    result = mod.invoke_image(
        {"params": {"provider": "vertex_ai", "project_id": "p", "credential": cfg, "prompt": "x"}}
    )
    assert result["status"] is False
    result = mod.invoke_search(
        {"params": {"project_id": "p", "credential": json.dumps(cfg), "search_query": "q"}, "headers": {}}
    )
    assert result["status"] is False
    result = mod.invoke_prompt(
        {"provider": "vertex_ai", "project_id": "p", "credential": cfg, "model_name": "m"}
    )
    assert result["status"] is False


def test_federated_config_without_impersonation_is_accepted():
    cfg = {k: v for k, v in CFG.items() if k != "service_account_impersonation_url"}
    assert type(mod._google_credentials(cfg, [SCOPE])).__module__ == "google.auth.identity_pool"


def _prompt_credentials(monkeypatch, credential):
    captured = {}

    class FakeChat:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setattr(mod, "ChatVertexAI", FakeChat)
    result = mod.invoke_prompt(
        {"provider": "vertex_ai", "project_id": "p", "credential": credential, "model_name": "m"}
    )
    assert result["status"] is True, result
    return captured["credentials"]


def test_invoke_prompt_external_account_carries_cloud_platform_scope(monkeypatch):
    cred = _prompt_credentials(monkeypatch, CFG)
    assert type(cred).__module__ == "google.auth.identity_pool"
    assert SCOPE in cred._scopes


def test_invoke_prompt_service_account_call_has_no_scopes_kwarg(monkeypatch):
    seen = []
    monkeypatch.setattr(
        service_account.Credentials,
        "from_service_account_info",
        classmethod(lambda cls, info, **kw: seen.append((info, kw)) or "SA"),
    )
    assert _prompt_credentials(monkeypatch, SA_FIXTURE) == "SA"
    assert seen == [(SA_FIXTURE, {})]
