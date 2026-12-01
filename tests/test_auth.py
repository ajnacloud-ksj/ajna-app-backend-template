"""Tests for src/handlers/auth.py — /me across all roles.

The app has no password sign-in (people sign in at the platform portal), so there is no login
test: tests/test_password_door_closed.py proves every password route answers 410. Here a test
pool key signs the AccessToken the portal sign-in would give, and mock_cognito_pool() serves its
JWKS, so the real SDK verification path runs without a live pool.
"""

import json
import pytest

from ajna_cloud import data_area, role_scope
from ajna_cloud.errors import NotAMember

from src.handlers.auth import me
from tests.conftest import access_token, event, mock_cognito_pool


# ── /me ───────────────────────────────────────────────────────────────────────

def _get_token(username="admin"):
    return access_token(username)


# The SDK's contract for /auth/me (ajna-cloud-sdk, the Access Design): the directory group only
# CLAIMS a membership; the person's fresh token swap at the data service PROVES it on every call,
# and the role is the STORED one, answered bare. These fakes stand in for that swap
# (``db.ensure_person_member``), as the data service answers it.

class _Session:
    """The person's swapped session: its tenant and its stored roles."""

    def __init__(self, tenant: str, roles: list):
        self.tenant = tenant
        self._roles = roles

    def roles(self):
        return self._roles


class _Db:
    """A data client whose swap answers ``session`` (None: no person token) or raises ``refuse``."""

    def __init__(self, session=None, refuse=None):
        self.session, self.refuse = session, refuse

    def ensure_person_member(self):
        if self.refuse is not None:
            raise self.refuse
        return self.session


def _stored(role: str) -> dict:
    """A stored role row of THIS app, with the id the SDK stores: app-scoped (``<app>.admin``),
    or tenant-wide for a reserved role (``super_admin``)."""
    scope = data_area.app_namespace(data_area.app_name())
    scoped = role_scope.qualify(role, scope) if role not in role_scope.RESERVED_ROLE_IDS else role
    return {"role": role_scope.assignment_role_id(role, scope, [scoped])}


def _me(username: str, db: _Db):
    token = _get_token(username)
    with mock_cognito_pool():
        return me(event(method="GET", headers={"Authorization": f"Bearer {token}"}), {"db": db})


@pytest.mark.parametrize("username,stored,expected_role", [
    ("admin",     "super_admin", "super_admin"),
    ("org_admin", "admin",       "admin"),
    ("member",    "user",        "user"),
])
def test_me_answers_the_stored_role_bare(username, stored, expected_role):
    resp = _me(username, _Db(_Session("acme", [_stored(stored)])))
    assert resp["statusCode"] == 200
    body = json.loads(resp["body"])
    assert body["role"] == expected_role
    assert body["tenant_id"] == "acme"


def test_me_takes_the_stored_role_not_the_directory_group():
    """A role change is stored at once; the directory group can lag. /me reports the stored one."""
    resp = _me("org_admin", _Db(_Session("acme", [_stored("user")])))
    assert resp["statusCode"] == 200
    assert json.loads(resp["body"])["role"] == "user"


def test_me_without_a_person_session_is_401_person_session_required():
    resp = _me("member", _Db(session=None))
    assert resp["statusCode"] == 401
    assert json.loads(resp["body"])["code"] == "person_session_required"


def test_me_with_no_stored_role_is_403_not_a_member():
    """A disabled or removed person (no stored role) is refused: NotAMember, which the app's
    router answers as 403 NOT_A_MEMBER."""
    with pytest.raises(NotAMember) as refused:
        _me("member", _Db(refuse=NotAMember("AUTH_NOT_MEMBER")))
    assert refused.value.code == "NOT_A_MEMBER"


def test_me_with_only_another_apps_role_is_not_a_member():
    other = {"role": role_scope.qualify("admin", "another_app")}
    with pytest.raises(NotAMember):
        _me("member", _Db(_Session("acme", [other])))


def test_me_rejects_missing_token():
    with mock_cognito_pool():
        resp = me(event(method="GET"), {})
    assert resp["statusCode"] == 401


def test_me_rejects_invalid_token():
    with mock_cognito_pool():
        resp = me(event(method="GET", headers={"Authorization": "Bearer invalid.token.here"}), {})
    assert resp["statusCode"] == 401


def test_me_rejects_token_not_signed_by_the_pool():
    """/me must verify the signature: a well-formed token with valid-looking claims,
    signed by a key that is not in the pool's JWKS, is a forgery and gets 401."""
    import time
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from jose import jwt as jose_jwt
    from tests.conftest import APP_PREFIX, _TEST_ISSUER, _TEST_KID

    other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
    ).decode()
    now = int(time.time())
    forged = jose_jwt.encode(
        {
            "iss": _TEST_ISSUER, "iat": now, "exp": now + 3600, "sub": "attacker",
            "token_use": "access", "client_id": "test-client-id",
            "cognito:groups": [f"{APP_PREFIX}-acme-super_admin"],
        },
        other_key, algorithm="RS256", headers={"kid": _TEST_KID},
    )
    with mock_cognito_pool():
        resp = me(event(method="GET", headers={"Authorization": f"Bearer {forged}"}), {})
    assert resp["statusCode"] == 401
