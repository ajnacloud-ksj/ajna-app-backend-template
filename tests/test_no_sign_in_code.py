"""The app carries no sign-in code: people sign in at the platform sign-in host.

The roles release (ajna-cloud-sdk docs/ROLES_MIGRATION.md §1) removed the SDK's password
sign-in, its switch and the users routes that reset a sign-in. The checks walk the REAL route
table (``src.app.router``), so a sign-in route that a later change adds fails here. The only route
whose path names a password is the person's own ``/v1/me/change-password`` (``make_me_routes``,
§8: the provider checks the current password).

The template check at the end fails when password-era sign-in comes back into the template's
source, scripts, CI, dev.sh, .env.example, README or docs.
"""
import json
import re
from pathlib import Path

import pytest

from src import app as app_module

REPO = Path(__file__).resolve().parent.parent
ROUTES = app_module.router.route_table

#: Routes the app must never serve again: the SDK's removed sign-in steps and sign-in resets.
REMOVED_SIGN_IN_ROUTES = frozenset({
    ("POST", "/v1/auth/login"),
    ("POST", "/v1/auth/refresh"),
    ("POST", "/v1/auth/oidc/token"),   # the body-driven code exchange (SDK 8.4, #973 review H1)
    ("POST", "/v1/auth/mfa"),
    ("POST", "/v1/auth/new-password"),
    ("POST", "/v1/auth/mfa/enroll"),
    ("POST", "/v1/auth/mfa/verify"),
    ("POST", "/v1/users/{username}/reset-password"),
    ("GET", "/v1/users/password-policy"),
})

#: The person's own route, from make_me_routes.
OWN_PASSWORD_ROUTES = frozenset({("POST", "/v1/me/change-password")})


@pytest.mark.parametrize("route", sorted(REMOVED_SIGN_IN_ROUTES), ids=" ".join)
def test_a_removed_sign_in_route_is_not_served(route):
    assert route not in ROUTES


def test_the_only_password_route_is_the_persons_own():
    named = {r for r in ROUTES if "password" in r[1].lower()}
    assert named == OWN_PASSWORD_ROUTES


def test_the_org_door_sign_in_stays_the_sdk_handlers():
    from ajna_cloud.handlers import oidc_bff, oidc_session

    assert ROUTES[("GET", "/v1/auth/oidc/start")] is oidc_bff.oidc_start
    assert ROUTES[("GET", "/v1/auth/oidc/callback")] is oidc_bff.oidc_callback
    assert ROUTES[("POST", "/v1/auth/oidc/refresh")] is oidc_session.oidc_refresh


def test_auth_config_is_public_and_answers(monkeypatch):
    """Contract 7: it also answers the backend's env, and refuses when the env is unknown (no
    default). The template runs with ENVIRONMENT=development (docker-compose.local.yml)."""
    monkeypatch.setenv("ENVIRONMENT", "development")
    resp = ROUTES[("GET", "/v1/auth/config")]({"headers": {}}, {})
    assert resp["statusCode"] == 200
    body = json.loads(resp["body"])
    assert "provider" in body and "client_id" in body
    assert body["env"] == "dev"


# ── No file in the template teaches or calls password sign-in ────────────────────────────────

FORBIDDEN = re.compile(
    r"DEV_LOGIN_EMAIL|DEV_LOGIN_PASSWORD|/v1/auth/login|cognito-idp|initiate_auth|InitiateAuth"
    r"|USER_PASSWORD_AUTH|admin_set_user_password|AdminSetUserPassword|set_password\("
    r"|password_sign_in|AJNA_PASSWORD_SIGN_IN"
)

#: The only allowed hits, as {(relative path, matched text): reason}. A reviewer agrees to each.
#: This guard file is outside the scanned paths (tests/), so it needs no entry.
ALLOWED_HITS: dict = {}

SCANNED_DIRS = ("src", "scripts", "ci", "docs")
SCANNED_FILES = ("dev.sh", ".env.example", "README.md")


def _scanned_files():
    for top in SCANNED_DIRS:
        root = REPO / top
        if root.is_dir():
            yield from (p for p in sorted(root.rglob("*")) if p.is_file()
                        and "__pycache__" not in p.parts)
    for name in SCANNED_FILES:
        if (REPO / name).is_file():
            yield REPO / name


def _hits(text: str, rel: str):
    for n, line in enumerate(text.splitlines(), 1):
        for m in FORBIDDEN.finditer(line):
            if (rel, m.group(0)) not in ALLOWED_HITS:
                yield f"{rel}:{n}: {m.group(0)}"


def test_the_template_has_no_password_sign_in():
    hits = []
    for path in _scanned_files():
        rel = str(path.relative_to(REPO))
        hits.extend(_hits(path.read_text(encoding="utf-8", errors="replace"), rel))
    assert not hits, "password sign-in in the template:\n" + "\n".join(hits)


def test_every_allowed_hit_is_still_there():
    # A stale allow-list entry would quietly allow a later hit in that file.
    for rel, token in ALLOWED_HITS:
        assert token in (REPO / rel).read_text(encoding="utf-8"), f"stale entry {rel}"


@pytest.mark.parametrize("sample", [
    "c = boto3.client('cognito-idp')",
    "idp.initiate_auth(AuthFlow='USER_PASSWORD_AUTH')",
    "admin.set_password(u, p, permanent=True)",
    "idp.admin_set_user_password(UserPoolId=p, Username=u, Permanent=True)",
    'curl -X POST "$URL/v1/auth/login"',
    "make_auth_handlers(app_prefix=p, password_sign_in=False)",
    # Built at run time: never the word-like literal in the source.
    "_".join(["DEV", "LOGIN", "EMAIL"]),  # noqa: FLY002
    "_".join(["DEV", "LOGIN", "PASSWORD"]),  # noqa: FLY002
])
def test_the_scan_finds_a_planted_password_flow(sample):
    assert list(_hits(sample, "planted.py"))
