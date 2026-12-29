"""Route-table contract tests for src/app.py.

The edge (the SDK's DEFAULT_PUBLIC_ROUTES and every stack's publicRouteKeys) advertises
the /v1/auth/* routes as public. A route advertised there but not registered here 404s at
the Lambda — which is how POST /v1/auth/logout 404'd fleet-wide and sign-out left the
access token valid (ajna-cloud-sdk#270). These tests pin the served auth and /v1/me surface to
the SDK's canonical maps, and keep the removed user-management and role routes out.
"""
import json

import pytest
from ajna_cloud import make_me_routes

from src.app import router
from src.handlers import auth


def _keys_under(table, prefix):
    return {key for key in table if key[1].startswith(prefix)}


def _keys_at(table, path):
    """The routes of ``path`` and below it, by whole segments: /v1/me is not /v1/meta/build
    (the SDK's signed-in build route, ajna-cloud 8.8.1)."""
    return {key for key in table if key[1] == path or key[1].startswith(path + '/')}


def test_every_sdk_auth_route_is_served():
    served = _keys_under(router.route_table, '/v1/auth/')
    assert served == set(auth.routes), (
        "src/app.py must serve exactly the SDK's auth_routes(); "
        f"missing={set(auth.routes) - served} extra={served - set(auth.routes)}"
    )


def test_every_sdk_me_route_is_served():
    served = _keys_at(router.route_table, '/v1/me')
    sdk = make_me_routes(app_name="x")
    assert served == set(auth.me_routes) == set(sdk)


def test_auth_and_me_routes_map_to_the_sdk_handlers():
    table = router.route_table
    for key, handler in {**auth.routes, **auth.me_routes}.items():
        assert table[key] == handler, f"{key} is not wired to the SDK handler"


@pytest.mark.parametrize("key", [
    ('POST', '/v1/auth/logout'),
    ('GET',  '/v1/auth/oidc/start'),
    ('GET',  '/v1/auth/oidc/callback'),
    ('POST', '/v1/auth/oidc/refresh'),
    ('GET',  '/v1/auth/me'),
    ('GET',  '/v1/auth/config'),
    ('GET',  '/v1/me'),
    ('GET',  '/v1/me/memberships'),
])
def test_core_auth_route_is_registered(key):
    assert key in router.route_table


def test_the_body_driven_code_exchange_is_gone():
    """SDK 8.4 (#973, review H1): POST /v1/auth/oidc/token is removed; the callback signs in."""
    assert ('POST', '/v1/auth/oidc/token') not in router.route_table


@pytest.mark.parametrize("prefix", ['/v1/users', '/v1/admin/rbac', '/v1/admin/users'])
def test_no_user_management_or_role_route(prefix):
    """Invites, role changes and removals are the cockpit's /v1/scopes/{scope}/... routes."""
    assert not _keys_under(router.route_table, prefix)


@pytest.mark.parametrize("key", [
    ('GET', '/v1/auth/permissions'),
    ('POST', '/v1/admin/database/query'),
    ('GET', '/v1/admin/tenants'),
])
def test_removed_route_is_not_served(key):
    assert key not in router.route_table


def test_logout_is_public_at_the_router():
    assert router.is_public('POST', '/v1/auth/logout')


def test_post_logout_dispatches_instead_of_404():
    """No bearer token: the SDK logout clears the refresh cookie and returns 200."""
    event = {
        "httpMethod": "POST",
        "resource": "/v1/auth/logout",
        "path": "/v1/auth/logout",
        "headers": {},
        "queryStringParameters": None,
        "pathParameters": None,
        "body": None,
    }
    resp = router.route(event, {})
    assert resp["statusCode"] == 200, resp
    assert json.loads(resp["body"]).get("ok") is True


@pytest.mark.parametrize("key", [('GET', '/v1/auth/me'), ('GET', '/v1/me'), ('GET', '/v1/items')])
def test_a_gated_route_answers_401_to_nobody(key):
    method, path = key
    event = {"httpMethod": method, "resource": path, "path": path, "headers": {}, "body": None}
    resp = router.route(event, {})
    assert resp["statusCode"] == 401, (key, resp)


def test_the_sdk_people_route_is_served_and_is_not_public():
    """GET /v1/people (make_people_routes): every new app has it, gated like any data read
    (scope.read), never public."""
    from ajna_cloud.handlers.people import make_people_routes
    from src.handlers import people
    sdk = make_people_routes()
    assert ('GET', '/v1/people') in sdk
    served = _keys_under(router.route_table, '/v1/people')
    assert served == set(people.routes) == set(sdk)
    for key, handler in people.routes.items():
        assert router.route_table[key] == handler
        assert not router.is_public(*key)
