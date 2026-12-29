"""Shared fixtures for {{app-name}} backend tests."""

import atexit
import base64
import json
import shutil
import sys
import os
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import patch, MagicMock

import pytest

# Ensure src is importable
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

# Force cognito auth mode for tests. The SDK auth handler defaults AUTH_MODE to
# 'local' (handlers/auth.py), which skips token verification and returns a fixed
# local user — so the mock_cognito_pool() path (real token verification against a
# test JWKS) is only exercised in cognito mode. pytest does not load .env, so we set
# it here before any handler module is imported. The COGNITO_* values are
# placeholders; boto3 and the JWKS fetch are mocked, so they are never used for real
# calls — they only need to be present.
os.environ["AUTH_MODE"] = "cognito"
os.environ.setdefault("COGNITO_REGION", "ap-south-1")
os.environ.setdefault("COGNITO_CLIENT_ID", "test-client-id")
os.environ.setdefault("COGNITO_USER_POOL_ID", "test-pool-id")
# Every deployed app has APP_PREFIX (the cockpit's app record; the stack injects it), and
# src/handlers/auth.py names the app with it. Pin it here, as the deploy would.
os.environ.setdefault("APP_PREFIX", "{{app-name}}")
APP_PREFIX = os.environ["APP_PREFIX"]

# ── App manifest (ajna.manifest.json) ─────────────────────────────────────────
# The SDK reads ./ajna.manifest.json (or $AJNA_MANIFEST_PATH) at import, when a @scheduled job or
# the db-setup seed names a service user, and refuses a manifest whose "app" is not a slug. In
# the TEMPLATE repo the file still says "app": "{{app-name}}": the cockpit's repo seed
# (ajna-app-infra github_seed.py) replaces that placeholder in every .json file when it
# generates an app. So, in the template only, the tests read a copy of the ONE manifest with the
# placeholder rendered exactly as the seed renders it (a plain text replace). In a generated app
# the file has no placeholder, and the tests read the real file. No second manifest is kept.
#
# The placeholder is built from parts on purpose: the repo seed rewrites every literal copy of it
# in .py files too, and in a generated app this check must still look for the real placeholder.
REPO_ROOT = Path(__file__).resolve().parent.parent
MANIFEST_FILE = REPO_ROOT / "ajna.manifest.json"
APP_NAME_PLACEHOLDER = "{{" + "app-name" + "}}"
#: The app slug the template's own tests render the placeholder as.
TEMPLATE_TEST_APP = "template-app"


def _manifest_path_for_tests() -> Path:
    text = MANIFEST_FILE.read_text(encoding="utf-8")
    if APP_NAME_PLACEHOLDER not in text:
        return MANIFEST_FILE
    out_dir = Path(tempfile.mkdtemp(prefix="ajna-manifest-"))
    out = out_dir / MANIFEST_FILE.name
    out.write_text(text.replace(APP_NAME_PLACEHOLDER, TEMPLATE_TEST_APP), encoding="utf-8")
    atexit.register(shutil.rmtree, out_dir, True)   # only this run's own directory
    return out


if not os.environ.get("AJNA_MANIFEST_PATH"):
    os.environ["AJNA_MANIFEST_PATH"] = str(_manifest_path_for_tests())
MANIFEST_PATH = Path(os.environ["AJNA_MANIFEST_PATH"])

# The SDK is imported after the environment above is set.
from ajna_cloud.auth import set_trusted_auth
from ajna_cloud.capabilities import base_capabilities
from ajna_cloud.cookie_session import ID_KEY
from ajna_cloud.testing import person_db


@pytest.fixture(autouse=True)
def _config_blob_loaded_empty(monkeypatch):
    """The app's /config blob LOADED and holds no key: the coded defaults, and no SSM call.

    APP_PREFIX makes the SDK act as a deployed app, so it reads the blob from SSM. A test has no
    SSM: the load fails, and since ajna-cloud 8.8.3 (security read F1, ajna-cloud-sdk#1073) a
    deployed app whose blob failed to load fails every step-up window closed (503
    capabilities_unavailable, also on /v1/auth/me). ``_fetch_config_blob`` is the SDK's seam
    for this ("tests can replace it without patching boto3")."""
    from ajna_cloud import secrets

    monkeypatch.setattr(secrets, "_fetch_config_blob", lambda: {})
    monkeypatch.setattr(secrets, "_config_cache", None)

# ── Fake IbexDB ────────────────────────────────────────────────────────────────

class FakeIbexDB:
    def __init__(self):
        self._tables: Dict[str, List[Dict]] = {}

    def write(self, table, records, tenant_id=None, **kw):
        self._tables.setdefault(table, []).extend(records)
        return {"success": True, "data": {"records": records}}

    def query(self, table, filters=None, sort=None, limit=50, use_cache=True,
              tenant_id=None, offset=0, **kw):
        rows = list(self._tables.get(table, []))
        if filters:
            for f in filters:
                field, op, val = f["field"], f.get("operator", "eq"), f["value"]
                if op == "eq":
                    rows = [r for r in rows if r.get(field) == val]
        return {"success": True, "data": {"records": rows[offset:offset + limit]}}

    def update(self, table, filters, updates, tenant_id=None, **kw):
        for row in self._tables.get(table, []):
            if all(row.get(f["field"]) == f["value"] for f in filters if f.get("operator", "eq") == "eq"):
                row.update(updates)
        return {"success": True}

    def delete(self, table, filters, tenant_id=None, **kw):
        rows = self._tables.get(table, [])
        before = len(rows)
        self._tables[table] = [
            r for r in rows
            if not all(r.get(f["field"]) == f["value"] for f in filters if f.get("operator", "eq") == "eq")
        ]
        return {"success": True, "data": {"deleted": before - len(self._tables[table])}}


@pytest.fixture
def fake_db():
    return FakeIbexDB()


# ── A signed-in person (the roles release: ajna-cloud-sdk docs/ROLES_MIGRATION.md) ──
# Access is the person's capabilities in the request's tenant, from their membership record (the
# data service's swap). ``person_db`` (the SDK's test helper) stands in for that swap; there is no
# role list, no group and no tenant in the token.

#: An admin or owner holds every app capability on the menu (src/capabilities.py).
APP_CAPABILITIES = frozenset({"app.items.write"})

#: role name -> capabilities, as the data service would answer them.
ROLES = {
    "viewer": base_capabilities("viewer"),
    "member": base_capabilities("member"),
    "item_editor": base_capabilities("member") | {"app.items.write"},   # the starter role
    "admin": base_capabilities("admin") | APP_CAPABILITIES,
    "owner": base_capabilities("owner") | APP_CAPABILITIES,
}


def id_token(sub: str = "u-test", auth_time: float | None = None) -> str:
    """An ID token's shape with ``auth_time`` (read for step-up only; never verified here)."""
    claims = {"sub": sub, "auth_time": int(time.time() if auth_time is None else auth_time)}
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"h.{body}.s"


#: An old sign-in: older than the SDK's step-up window (one hour).
OLD_SIGN_IN_S = 2 * 3600


def ctx(db, role: str, tenant_id: str = "acme", *, fresh: bool = True) -> Dict[str, Any]:
    """The request context of a person holding ``role`` (its capabilities) in ``tenant_id``.
    ``db`` (a fake) serves the data calls. ``fresh``: signed in just now, else two hours ago
    (step-up reads the session's ``auth_time``, the data service's sign-in stamp)."""
    signed_in = int(time.time()) - (0 if fresh else OLD_SIGN_IN_S)
    return {"db": person_db(tenant_id, role, ROLES[role], base=db, auth_time=signed_in)}


def event(method="POST", body=None, path_params=None, query_params=None, headers=None,
          tenant_id: str | None = "acme", signed_in: bool = True, fresh: bool = True):
    """A request. ``signed_in``: a verified person (``set_trusted_auth``); ``tenant_id``: the
    ``X-Tenant-ID`` selector; ``fresh``: signed in just now (step-up capabilities pass)."""
    headers = dict(headers or {})
    if tenant_id is not None:
        headers["X-Tenant-ID"] = tenant_id
    ev = {
        "httpMethod": method,
        "body": json.dumps(body) if body else "{}",
        "pathParameters": path_params or {},
        "queryStringParameters": query_params or {},
        "headers": headers,
    }
    if fresh:
        ev[ID_KEY] = id_token()
    if signed_in:
        set_trusted_auth(ev, {"user_id": "u-test", "email": "u-test@test.local"})
    return ev


# ── Cognito pool mock for auth tests ──────────────────────────────────────────
# The app has no sign-in code: people sign in at the platform sign-in host, so the tests mint
# the session token that sign-in would give. The token names the person only (no role, no group).


# A test RSA key pair stands in for the Cognito user pool's signing key. /v1/auth/me
# VERIFIES the bearer token (signature, issuer, expiry, client_id) through the SDK's
# CognitoAuthProvider, so the tokens must be real RS256 JWTs that the pool's JWKS
# (served by the patched requests.get below) can verify.
_TEST_KID = "test-kid"
_TEST_ISSUER = (
    f"https://cognito-idp.{os.environ['COGNITO_REGION']}.amazonaws.com/"
    f"{os.environ['COGNITO_USER_POOL_ID']}"
)
_TEST_JWKS_URL = f"{_TEST_ISSUER}/.well-known/jwks.json"


def _make_test_signing_key():
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from jwt.algorithms import RSAAlgorithm

    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    # PyJWT, the SDK's one JWT library from 8.3.0 (ajna_cloud.jwt_verify); python-jose is gone.
    public_jwk = {**RSAAlgorithm.to_jwk(private_key.public_key(), as_dict=True), "alg": "RS256", "kid": _TEST_KID, "use": "sig"}
    return private_pem, {"keys": [public_jwk]}


_TEST_PRIVATE_PEM, _TEST_JWKS = _make_test_signing_key()


def _jwt(claims: Dict[str, Any]) -> str:
    import time

    import jwt

    now = int(time.time())
    base = {"iss": _TEST_ISSUER, "iat": now, "exp": now + 3600}
    return jwt.encode({**base, **claims}, _TEST_PRIVATE_PEM, algorithm="RS256",
                           headers={"kid": _TEST_KID})


def access_token(username: str) -> str:
    """An RS256 AccessToken for a test person, signed by the test pool key: the pool issuer,
    ``token_use=access`` and the app client id. No role and no group."""
    return _jwt({
        "sub": username,
        "username": username,
        "token_use": "access",
        "client_id": os.environ["COGNITO_CLIENT_ID"],
    })


@contextmanager
def mock_cognito_pool():
    """
    Patches boto3 and the JWKS fetch so the SDK verifies tokens without a real pool.

    /me verifies the AccessToken against the pool's JWKS before it trusts any claim, so
    the JWKS served here holds the test key that :func:`access_token` signs with.
    """
    def fake_requests_get(url, *args, **kwargs):
        # Only the user pool's JWKS is served. Any other URL fails the test loudly
        # instead of reaching the network.
        if url != _TEST_JWKS_URL:
            raise AssertionError(f"unexpected HTTP GET in auth tests: {url}")
        response = MagicMock()
        response.json.return_value = _TEST_JWKS
        response.raise_for_status.return_value = None
        return response

    mock_client = MagicMock()
    # me() and the provider look up the email best-effort (admin_get_user / get_user);
    # let both fail so the SDK takes its no-email fallback (auth tests do not assert on email).
    mock_client.admin_get_user.side_effect = Exception("admin_get_user not mocked")
    mock_client.get_user.side_effect = Exception("get_user not mocked")

    with patch("boto3.client", return_value=mock_client), \
            patch("requests.get", side_effect=fake_requests_get):
        yield


# ── Minimum valid item payload ────────────────────────────────────────────────
ITEM_PAYLOAD = {
    "name": "Widget",
    "code": "ITM-001",
    "category": "general",
    "description": "A generic example item",
}
