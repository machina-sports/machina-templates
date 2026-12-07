import importlib.util
import json
from pathlib import Path

import google.auth.exceptions
import google.auth.transport.requests
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from google.oauth2 import service_account

CONNECTOR_DIR = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("machina_ai_wif_tests", CONNECTOR_DIR / "machina-ai.py")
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


def check(pair):
    class Raw:
        def resolve_vertex_auth(self):
            return pair

    return mod.RuntimeFacade(Raw()).resolve_vertex_auth()


def test_external_account_dict_and_string_build_federated_credentials():
    for value in (CFG, json.dumps(CFG)):
        cred = mod._vertex_service_account_credentials(value)
        assert type(cred).__module__ == "google.auth.identity_pool"
        assert SCOPE in cred._scopes


def test_service_account_path_unchanged(monkeypatch):
    seen = []
    monkeypatch.setattr(
        service_account.Credentials,
        "from_service_account_info",
        classmethod(lambda cls, info, **kw: seen.append((info, kw)) or "SA"),
    )
    assert mod._vertex_service_account_credentials(json.dumps(SA_FIXTURE)) == "SA"
    assert seen == [(SA_FIXTURE, {"scopes": [SCOPE]})]


def test_vault_check_accepts_complete_external_account_and_rejects_partial():
    assert check({"credential": CFG, "project": "example-project"})["project"] == "example-project"
    partial = {k: v for k, v in CFG.items() if k != "credential_source"}
    with pytest.raises(mod.RouterError) as raised:
        check({"credential": partial, "project": "p"})
    assert raised.value.error_class == "credential_invalid"


def test_vault_check_still_accepts_service_account():
    assert check({"credential": SA_FIXTURE, "project": "p"})["project"] == "p"


def test_external_account_does_not_fall_back(tmp_path):
    cfg = dict(CFG, credential_source={"file": str(tmp_path / "absent")})
    with pytest.raises(google.auth.exceptions.RefreshError):
        mod._vertex_service_account_credentials(cfg).refresh(google.auth.transport.requests.Request())


REJECTED = {
    "foreign token_url": dict(CFG, token_url="https://token.example.com/v1/token"),
    "url credential_source": dict(CFG, credential_source={"url": "http://169.254.169.254/token"}),
    "string credential_source": dict(CFG, credential_source="/proc/self/environ"),
    "foreign impersonation url": dict(
        CFG, service_account_impersonation_url="https://example.com/v1/projects/-/serviceAccounts/a@b.c:generateAccessToken"
    ),
}


@pytest.mark.parametrize("cfg", REJECTED.values(), ids=REJECTED.keys())
def test_rejected_federated_configs_fail_before_any_network_call(monkeypatch, cfg):
    def boom(*args, **kwargs):
        raise AssertionError("network call attempted")

    monkeypatch.setattr(google.auth.transport.requests.Request, "__call__", boom)
    with pytest.raises(ValueError):
        mod._google_credentials(cfg, [SCOPE])
    with pytest.raises(mod.RouterError) as raised:
        mod._vertex_service_account_credentials(cfg)
    assert raised.value.error_class == "credential_invalid"
