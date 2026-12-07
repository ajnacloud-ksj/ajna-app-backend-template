"""Tenant routes: the app reads and updates the request tenant's own record, never creates one.

A customer is added to an app only in the cockpit ("add org to app"). The cockpit writes its
tenant row and the org, then provisions the app through the `_provision` Lambda event
(ajna-app-backend-template#13). Reading needs ``scope.read``; changing needs ``settings.write``
with a sign-in within the hour (step-up).
"""
import json
import os

import pytest

from src.app import router
from src.handlers import admin
from tests.conftest import FakeIbexDB, ctx, event

CREATE_KEY = ('POST', '/v1/admin/tenants')
UPDATE_KEY = ('PUT', '/v1/admin/tenants/{tenant_id}')
GET_KEY = ('GET', '/v1/admin/tenants/{tenant_id}')
CREATE_BODY = {"tenant_id": "acme", "company_name": "Acme", "contact_email": "a@acme.test"}


def _db_with_acme():
    db = FakeIbexDB()
    db.write("app_tenant_config", [{"tenant_id": "acme", "company_name": "Old"}])
    return db


def _update(db, role, *, tenant_id="acme", fresh=True):
    return router.route_table[UPDATE_KEY](
        event(method="PUT", body={"company_name": "New"}, path_params={"tenant_id": "acme"},
              tenant_id=tenant_id, fresh=fresh),
        ctx(db, role, tenant_id=tenant_id, fresh=fresh),
    )


def test_create_returns_410_and_points_to_the_cockpit():
    db = FakeIbexDB()
    resp = router.route_table[CREATE_KEY](event(body=CREATE_BODY), ctx(db, "owner"))
    assert resp["statusCode"] == 410, resp
    error = json.loads(resp["body"])["error"].lower()
    assert "cockpit" in error
    assert "add org to app" in error
    assert db._tables == {}


@pytest.mark.parametrize("key, handler_name", [(GET_KEY, 'get_tenant'), (UPDATE_KEY, 'update_tenant')])
def test_read_and_update_are_the_sdk_handlers(key, handler_name):
    assert router.route_table[key] is getattr(admin._tenant_admin, handler_name)


def test_a_viewer_reads_its_own_tenant():
    resp = router.route_table[GET_KEY](
        event(method="GET", path_params={"tenant_id": "acme"}), ctx(_db_with_acme(), "viewer"))
    assert resp["statusCode"] == 200, resp
    assert json.loads(resp["body"])["data"]["company_name"] == "Old"


def test_an_admin_updates_its_own_tenant():
    db = _db_with_acme()
    resp = _update(db, "admin")
    assert resp["statusCode"] == 200, resp
    assert db._tables["app_tenant_config"][0]["company_name"] == "New"


@pytest.mark.parametrize("role", ["viewer", "member", "item_editor"])
def test_without_settings_write_the_update_is_403(role):
    db = _db_with_acme()
    resp = _update(db, role)
    assert resp["statusCode"] == 403
    assert json.loads(resp["body"])["capability"] == "settings.write"
    assert db._tables["app_tenant_config"][0]["company_name"] == "Old"


def test_an_old_sign_in_must_sign_in_again():
    """settings.write needs a sign-in within the hour: 403 reauth, nothing written."""
    db = _db_with_acme()
    resp = _update(db, "admin", fresh=False)
    assert resp["statusCode"] == 403
    assert json.loads(resp["body"])["code"] == "reauth"
    assert db._tables["app_tenant_config"][0]["company_name"] == "Old"


def test_another_tenant_in_the_path_is_refused():
    resp = _update(_db_with_acme(), "admin", tenant_id="other")
    assert resp["statusCode"] == 403
    assert json.loads(resp["body"])["code"] == "TENANT_MISMATCH"


def test_no_onboarding_script_bypasses_the_cockpit():
    """scripts/onboard_tenant.sh created Cognito groups + a user, then POSTed the create route."""
    root = os.path.join(os.path.dirname(__file__), "..")
    assert not os.path.exists(os.path.join(root, "scripts", "onboard_tenant.sh"))
