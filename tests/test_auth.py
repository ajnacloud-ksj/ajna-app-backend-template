"""Tests for /v1/auth/me (src/handlers/auth.py, the SDK's handler).

The app has no sign-in code (people sign in at the platform sign-in host). Here a test pool key
signs the AccessToken that sign-in would give, and mock_cognito_pool() serves its JWKS, so the
real SDK verification runs without a live pool. /me answers the person and, for the request's
tenant (``X-Tenant-ID``), the role name and capabilities from their membership record: the
data service's swap, which ``person_db`` stands in for.
"""

import json
import pytest

from ajna_cloud.errors import NotAMember
from ajna_cloud.testing import person_db

from src.handlers.auth import routes
from tests.conftest import ROLES, access_token, event, mock_cognito_pool

me = routes[("GET", "/v1/auth/me")]


class _RefusingDb:
    """A data client whose swap refuses the person (``refuse``) or has no person (None)."""

    tenant_id = "acme"

    def __init__(self, refuse=None):
        self.refuse = refuse

    def ensure_person_member(self):
        if self.refuse is not None:
            raise self.refuse


def _me(db, username="ann", tenant_id="acme"):
    token = access_token(username)
    ev = event(method="GET", headers={"Authorization": f"Bearer {token}"}, tenant_id=tenant_id,
               signed_in=False)
    with mock_cognito_pool():
        return me(ev, {"db": db})


@pytest.mark.parametrize("role", ["viewer", "item_editor", "admin"])
def test_me_answers_the_role_name_and_capabilities_of_the_record(role):
    resp = _me(person_db("acme", role, ROLES[role]))
    assert resp["statusCode"] == 200, resp
    body = json.loads(resp["body"])
    assert body["tenant_id"] == "acme"
    assert body["role_name"] == role
    assert body["capabilities"] == sorted(ROLES[role])
    assert "role" not in body and "groups" not in body


def test_me_without_a_person_session_is_401_person_session_required():
    resp = _me(_RefusingDb())
    assert resp["statusCode"] == 401
    assert json.loads(resp["body"])["code"] == "person_session_required"


def test_me_with_no_membership_record_is_not_a_member():
    """No record in this tenant: NotAMember, which the app answers as 403."""
    with pytest.raises(NotAMember):
        _me(_RefusingDb(refuse=NotAMember("AUTH_NOT_MEMBER")))


def test_me_with_a_malformed_tenant_is_400():
    resp = _me(person_db("acme", "viewer", ROLES["viewer"]), tenant_id="not a tenant!")
    assert resp["statusCode"] == 400
    assert json.loads(resp["body"])["code"] == "TENANT_INVALID"


def test_me_rejects_missing_token():
    with mock_cognito_pool():
        resp = me(event(method="GET", signed_in=False), {})
    assert resp["statusCode"] == 401


def test_me_rejects_invalid_token():
    ev = event(method="GET", headers={"Authorization": "Bearer invalid.token.here"}, signed_in=False)
    with mock_cognito_pool():
        resp = me(ev, {})
    assert resp["statusCode"] == 401


def test_me_rejects_token_not_signed_by_the_pool():
    """/me must verify the signature: a well-formed token with valid-looking claims,
    signed by a key that is not in the pool's JWKS, is a forgery and gets 401."""
    import time
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from jose import jwt as jose_jwt
    from tests.conftest import _TEST_ISSUER, _TEST_KID

    other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
    ).decode()
    now = int(time.time())
    forged = jose_jwt.encode(
        {
            "iss": _TEST_ISSUER, "iat": now, "exp": now + 3600, "sub": "attacker",
            "token_use": "access", "client_id": "test-client-id",
        },
        other_key, algorithm="RS256", headers={"kid": _TEST_KID},
    )
    ev = event(method="GET", headers={"Authorization": f"Bearer {forged}"}, signed_in=False)
    with mock_cognito_pool():
        resp = me(ev, {"db": person_db("acme", "owner", ROLES["owner"])})
    assert resp["statusCode"] == 401
