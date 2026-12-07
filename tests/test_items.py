"""Tests for src/handlers/items.py — CRUD, the rich query, and the capability each one needs.

A read needs ``scope.read``; a write needs ``app.items.write`` (the capability that claims the
items table). The person's capabilities come from ``person_db`` (tests/conftest.py ROLES).
"""

import json
import pytest
from ajna_cloud.data_errors import DataAccessDenied

from src.app import router
from src.handlers.items import (
    query_items, create_item, get_item, update_item, delete_item,
)
from tests.conftest import FakeIbexDB, ctx, event, ITEM_PAYLOAD
from tests.data_fakes import data_error


# ── Helpers ───────────────────────────────────────────────────────────────────

def _create(db, role="admin", payload=None):
    return create_item(event(body=payload or ITEM_PAYLOAD), ctx(db, role))


def _created_id(db, role="admin", payload=None):
    resp = _create(db, role, payload)
    assert resp["statusCode"] == 201, json.loads(resp["body"])
    return json.loads(resp["body"])["id"]


def _forbidden(resp, capability="app.items.write"):
    assert resp["statusCode"] == 403, resp
    body = json.loads(resp["body"])
    assert body["code"] == "forbidden" and body["capability"] == capability


# ── create_item ────────────────────────────────────────────────────────────────

def test_create_item_success_admin():
    db = FakeIbexDB()
    resp = _create(db, "admin")
    assert resp["statusCode"] == 201
    body = json.loads(resp["body"])
    assert body["name"] == "Widget"
    assert body["code"] == "ITM-001"
    assert "id" in body
    assert "created_at" in body


def test_create_item_with_the_app_capability_only():
    """The starter role: a member plus app.items.write may write items."""
    resp = _create(FakeIbexDB(), "item_editor")
    assert resp["statusCode"] == 201


@pytest.mark.parametrize("role", ["viewer", "member"])
def test_create_item_forbidden_without_the_capability(role):
    """A member holds data.write, but the items table is claimed by app.items.write."""
    db = FakeIbexDB()
    _forbidden(_create(db, role))
    assert db._tables == {}


def test_create_item_requires_name():
    db = FakeIbexDB()
    payload = {**ITEM_PAYLOAD, "name": ""}
    resp = _create(db, "admin", payload)
    assert resp["statusCode"] == 400
    assert "name" in json.loads(resp["body"])["error"]


def test_create_item_optional_fields_are_accepted():
    db = FakeIbexDB()
    payload = {
        **ITEM_PAYLOAD,
        "sku": "SKU-9",
        "status": "active",
        "quantity": 10,
        "price": 4.99,
    }
    resp = _create(db, "admin", payload)
    assert resp["statusCode"] == 201
    body = json.loads(resp["body"])
    assert body["sku"] == "SKU-9"
    assert body["status"] == "active"


# ── query_items ──────────────────────────────────────────────────────────────

def test_query_items_returns_all_for_every_role():
    db = FakeIbexDB()
    _create(db, "admin")
    _create(db, "admin", {**ITEM_PAYLOAD, "code": "ITM-002", "name": "Gadget"})

    for role in ("viewer", "member", "item_editor", "admin", "owner"):
        resp = query_items(event(method="GET"), ctx(db, role))
        assert resp["statusCode"] == 200, f"role={role} got {resp['statusCode']}"
        assert len(json.loads(resp["body"])["data"]) == 2


def test_query_items_without_a_session_is_401():
    resp = query_items(event(method="GET", signed_in=False), ctx(FakeIbexDB(), "admin"))
    assert resp["statusCode"] == 401


def test_query_items_with_filter():
    db = FakeIbexDB()
    _create(db, "admin")
    _create(db, "admin", {**ITEM_PAYLOAD, "code": "ITM-002", "name": "Gadget"})

    resp = query_items(
        event(body={"filters": [{"field": "code", "operator": "eq", "value": "ITM-002"}]}),
        ctx(db, "viewer"),
    )
    assert resp["statusCode"] == 200
    records = json.loads(resp["body"])["data"]
    assert len(records) == 1
    assert records[0]["code"] == "ITM-002"


def test_query_items_pagination():
    db = FakeIbexDB()
    for i in range(5):
        _create(db, "admin", {**ITEM_PAYLOAD, "code": f"ITM-{i:03d}", "name": f"Item {i}"})

    resp = query_items(event(body={"limit": 2, "offset": 0}), ctx(db, "viewer"))
    assert resp["statusCode"] == 200
    assert len(json.loads(resp["body"])["data"]) == 2

    resp = query_items(event(body={"limit": 2, "offset": 2}), ctx(db, "viewer"))
    assert resp["statusCode"] == 200
    assert len(json.loads(resp["body"])["data"]) == 2


class _RecordingDB(FakeIbexDB):
    """FakeIbexDB that records the kwargs of every query call."""

    def __init__(self):
        super().__init__()
        self.query_calls = []

    def query(self, table, **kw):
        self.query_calls.append(kw)
        return super().query(table, **kw)


def test_query_items_list_read_uses_the_sdk_default_cache():
    db = _RecordingDB()
    resp = query_items(event(body={"limit": 10}), ctx(db, "viewer"))
    assert resp["statusCode"] == 200
    assert "use_cache" not in db.query_calls[-1]


def test_query_items_with_projection_bypasses_the_cache():
    # The SDK cache key does not include the projection, so a caller-chosen column set
    # must not be served from (or stored into) the shared read cache.
    db = _RecordingDB()
    resp = query_items(event(body={"projection": ["id", "name"]}), ctx(db, "viewer"))
    assert resp["statusCode"] == 200
    assert db.query_calls[-1]["projection"] == ["id", "name"]
    assert db.query_calls[-1]["use_cache"] is False



class _RefusingDB(FakeIbexDB):
    """The data service refuses the read (SDK 7: the client raises DataAccessDenied)."""

    def query(self, table, **kw):
        raise data_error(DataAccessDenied, "QUERY", table, "AUTH_SCOPE")


def test_query_items_never_answers_a_data_error_with_its_text():
    """A refused read is not caught and answered with the error text (it was a 500 that
    carried the exception message)."""
    resp = query_items(event(body={"limit": 10}), ctx(_RefusingDB(), "viewer"))
    assert resp["statusCode"] != 200
    body = resp["body"] or ""
    assert "DataAccessDenied" not in body and "AUTH_SCOPE" not in body and "app_items" not in body


@pytest.mark.xfail(strict=True, reason=(
    "ajna-cloud-sdk feat/data-call-errors: ajna_cloud.logger.log_handler answers every "
    "Exception with 500, so a DataCallFailed in a @log_handler route never reaches the "
    "Router's named answer. Remove this mark when log_handler re-raises DataCallFailed."))
def test_query_items_data_refusal_is_answered_by_name_at_the_router():
    """Uncaught, the refusal reaches the SDK Router, which answers 403 forbidden_data."""
    ev = {**event(body={"limit": 10}), "resource": "/v1/items/query", "path": "/v1/items/query"}
    resp = router.route(ev, ctx(_RefusingDB(), "viewer"))
    assert resp["statusCode"] == 403, resp
    assert json.loads(resp["body"])["code"] == "forbidden_data"

# ── get_item ───────────────────────────────────────────────────────────────────

def test_get_item_found():
    db = FakeIbexDB()
    iid = _created_id(db)

    for role in ("viewer", "member", "admin"):
        resp = get_item(event(method="GET", path_params={"item_id": iid}), ctx(db, role))
        assert resp["statusCode"] == 200, f"role={role}"
        assert json.loads(resp["body"])["id"] == iid


def test_get_item_not_found():
    db = FakeIbexDB()
    resp = get_item(event(method="GET", path_params={"item_id": "nonexistent-id"}), ctx(db, "admin"))
    assert resp["statusCode"] == 404


# ── update_item ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("role", ["item_editor", "admin", "owner"])
def test_update_item_with_the_capability(role):
    db = FakeIbexDB()
    iid = _created_id(db)
    resp = update_item(
        event(method="PUT", body={"description": "Updated"}, path_params={"item_id": iid}),
        ctx(db, role),
    )
    assert resp["statusCode"] == 200


@pytest.mark.parametrize("role", ["viewer", "member"])
def test_update_item_forbidden_without_the_capability(role):
    db = FakeIbexDB()
    iid = _created_id(db)
    _forbidden(update_item(
        event(method="PUT", body={"description": "Hacked"}, path_params={"item_id": iid}),
        ctx(db, role),
    ))
    assert db._tables["app_items"][0]["description"] == ITEM_PAYLOAD["description"]


def test_update_item_rejects_empty_body():
    db = FakeIbexDB()
    iid = _created_id(db)
    resp = update_item(
        event(method="PUT", body={}, path_params={"item_id": iid}),
        ctx(db, "admin"),
    )
    assert resp["statusCode"] == 400


def test_update_item_strips_id_and_created_at():
    db = FakeIbexDB()
    iid = _created_id(db)
    resp = update_item(
        event(
            method="PUT",
            body={"description": "Safe", "id": "injected-id", "created_at": "1970-01-01"},
            path_params={"item_id": iid},
        ),
        ctx(db, "admin"),
    )
    assert resp["statusCode"] == 200
    record = db._tables["app_items"][0]
    assert record["id"] == iid


# ── delete_item ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("role", ["item_editor", "admin"])
def test_delete_item_with_the_capability(role):
    db = FakeIbexDB()
    iid = _created_id(db)
    resp = delete_item(event(method="DELETE", path_params={"item_id": iid}), ctx(db, role))
    assert resp["statusCode"] == 204


@pytest.mark.parametrize("role", ["viewer", "member"])
def test_delete_item_forbidden_without_the_capability(role):
    db = FakeIbexDB()
    iid = _created_id(db)
    _forbidden(delete_item(event(method="DELETE", path_params={"item_id": iid}), ctx(db, role)))
    assert len(db._tables["app_items"]) == 1


# ── The access matrix (documents the capability contract) ─────────────────────

ACCESS_MATRIX = [
    # (role,          create, read, update, delete)
    ("viewer",        403,    200,  403,    403),
    ("member",        403,    200,  403,    403),
    ("item_editor",   201,    200,  200,    204),
    ("admin",         201,    200,  200,    204),
    ("owner",         201,    200,  200,    204),
]


@pytest.mark.parametrize("role,exp_create,exp_read,exp_update,exp_delete", ACCESS_MATRIX)
def test_item_access_matrix(role, exp_create, exp_read, exp_update, exp_delete):
    db = FakeIbexDB()

    create_resp = create_item(event(body=ITEM_PAYLOAD), ctx(db, role))
    assert create_resp["statusCode"] == exp_create, f"create: role={role}"

    # Seed an item as an admin for the read/update/delete checks
    iid = _created_id(db, "admin")

    read_resp = get_item(event(method="GET", path_params={"item_id": iid}), ctx(db, role))
    assert read_resp["statusCode"] == exp_read, f"read: role={role}"

    upd_resp = update_item(
        event(method="PUT", body={"description": "X"}, path_params={"item_id": iid}),
        ctx(db, role),
    )
    assert upd_resp["statusCode"] == exp_update, f"update: role={role}"

    del_resp = delete_item(event(method="DELETE", path_params={"item_id": iid}), ctx(db, role))
    assert del_resp["statusCode"] == exp_delete, f"delete: role={role}"
