"""Capabilities (ajna-cloud-sdk docs/ROLES_MIGRATION.md): the menu, the gates, and the guard.

* the generated menu (capabilities.generated.json) is up to date: ``capability_gen --check``;
* a route answers with its capability and 403 ``forbidden`` without it, through the real router;
* a viewer only reads;
* src never compares a role name, never uses the removed role API and never reads the tenant
  from the token (``request_tenant(context)`` is the one source).
"""
import ast
import json
from types import SimpleNamespace
from pathlib import Path

import pytest
from ajna_cloud import capability_gen
from ajna_cloud import cockpit_credential
from ajna_cloud.cookie_session import ID_KEY
from ajna_cloud.data_area import app_namespace
from ajna_cloud.handlers import domain_relay
from ajna_cloud.handlers import scope_relay as relay_module
from ajna_cloud.handlers.scope_relay import THIS_APP, make_scope_relay_routes

from src.app import router
from src.capabilities import registry
from tests.conftest import ITEM_PAYLOAD, ROLES, TEMPLATE_TEST_APP, FakeIbexDB, ctx, event

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"
MENU = REPO / "capabilities.generated.json"
SCHEMAS = SRC / "schemas"


# ── The generated menu ────────────────────────────────────────────────────────

def test_capability_gen_check_passes():
    """The same check CI runs first (ci/test.sh). Regenerate with:
    python -m ajna_cloud.capability_gen src --table-prefix app_ --schemas src/schemas
    --out capabilities.generated.json"""
    assert capability_gen.main([str(SRC), "--table-prefix", "app_", "--schemas", str(SCHEMAS),
                                "--out", str(MENU), "--check"]) == 0


def test_a_stale_menu_fails_the_check(tmp_path):
    stale = tmp_path / "menu.json"
    stale.write_text(MENU.read_text(encoding="utf-8").replace("Change items", "Old label"),
                     encoding="utf-8")
    assert capability_gen.main([str(SRC), "--table-prefix", "app_", "--schemas", str(SCHEMAS),
                                "--out", str(stale), "--check"]) == 1


def test_a_claimed_table_is_the_physical_name_the_data_call_sends():
    """The data service matches a claim by the exact name a data call sends; the CRUD handlers
    send physical(<schema>) ("app_items"). An unprefixed claim ("items") claims nothing, so any
    member with data.write could write the claimed table (contract 3)."""
    import json
    from src.config.tables import ITEMS, physical
    menu = json.loads(MENU.read_text(encoding="utf-8"))
    (cap,) = [c for c in menu["capabilities"] if c["name"] == "app.items.write"]
    assert cap["tables"] == [physical(ITEMS)] == ["app_items"]


def test_an_unprefixed_claim_fails_the_build(tmp_path):
    src = tmp_path / "src"; src.mkdir()
    (src / "capabilities.py").write_text(
        "from ajna_cloud import Registry\nregistry = Registry()\n"
        'registry.capability("app.x.write", "X", tables=["items"])\n', encoding="utf-8")
    (src / "h.py").write_text('from ajna_cloud import require\n@require("app.x.write")\n'
                              "def h(event, context):\n    return None\n", encoding="utf-8")
    assert capability_gen.main([str(src), "--table-prefix", "app_", "--schemas", str(SCHEMAS),
                                "--out", str(tmp_path / "m.json")]) != 0


def test_a_claim_on_an_undeclared_table_fails_the_build(tmp_path):
    """--schemas: a capability may claim only a table the app declares in src/schemas."""
    src = tmp_path / "src"; src.mkdir()
    (src / "capabilities.py").write_text(
        "from ajna_cloud import Registry\nregistry = Registry()\n"
        'registry.capability("app.x.write", "X", tables=["app_ghost"])\n', encoding="utf-8")
    (src / "h.py").write_text('from ajna_cloud import require\n@require("app.x.write")\n'
                              "def h(event, context):\n    return None\n", encoding="utf-8")
    assert capability_gen.main([str(src), "--table-prefix", "app_", "--schemas", str(SCHEMAS),
                                "--out", str(tmp_path / "m.json")]) != 0


def test_the_menu_is_the_example_capability_and_starter_role():
    menu = json.loads(MENU.read_text(encoding="utf-8"))
    assert [c["name"] for c in menu["capabilities"]] == ["app.items.write"]
    assert menu["capabilities"][0]["checked_in"] == ["handlers/items.py"]
    assert menu["starter_roles"] == [
        {"name": "item_editor", "base": "member", "capabilities": ["app.items.write"]}]
    assert registry.labels() == {"app.items.write": "Change items"}


# ── The gates, through the real router ────────────────────────────────────────

def _route(method, path, role, *, body=None, path_params=None, db=None):
    ev = event(method=method, body=body, path_params=path_params)
    ev.update({"resource": path, "path": path})
    return router.route(ev, ctx(db if db is not None else FakeIbexDB(), role))


def test_a_route_is_allowed_with_its_capability():
    resp = _route("POST", "/v1/items", "item_editor", body=ITEM_PAYLOAD)
    assert resp["statusCode"] == 201, resp


def test_a_route_is_forbidden_without_its_capability():
    db = FakeIbexDB()
    resp = _route("POST", "/v1/items", "member", body=ITEM_PAYLOAD, db=db)
    assert resp["statusCode"] == 403
    body = json.loads(resp["body"])
    assert body == {**body, "code": "forbidden", "capability": "app.items.write"}
    assert db._tables == {}


def test_a_person_with_no_capability_is_refused_every_route():
    """The Router's default gate: every route that is not public needs scope.read."""
    ev = event(method="GET")
    ev.update({"resource": "/v1/items", "path": "/v1/items"})
    from ajna_cloud.testing import person_db

    resp = router.route(ev, {"db": person_db("acme", "nobody", [], base=FakeIbexDB())})
    assert resp["statusCode"] == 403
    assert json.loads(resp["body"])["capability"] == "scope.read"


# ── A viewer only reads ───────────────────────────────────────────────────────

#: POST routes that only read (the body is the query).
READ_POSTS = {("POST", "/v1/items/query"), ("POST", "/v1/storage/download-url")}
#: Answers 410 to everyone and writes nothing.
GONE = {("POST", "/v1/admin/tenants")}


class _WriteSpy(FakeIbexDB):
    """Records every data write; the viewer must cause none."""

    def __init__(self):
        super().__init__()
        self.writes = []

    def __getattribute__(self, name):
        if name in {"write", "update", "delete", "upsert", "hard_delete", "batch_write",
                    "undelete", "update_if", "create_table", "drop_table"}:
            object.__getattribute__(self, "writes").append(name)
        return object.__getattribute__(self, name)


#: The SDK's app-mode scope relay (ajna-cloud 7.1.0, #877): the members and roles routes of this
#: app's own scope, mounted by create_lambda_app. The COCKPIT decides who may call them (this app
#: holds no member or role records), so the viewer check for them is the relay's: refused closed
#: with no cockpit, and the cockpit's refusal passed on unchanged.
RELAY = frozenset(make_scope_relay_routes(THIS_APP))
#: The SDK's custom-domain relay (ajna-cloud 8.4, custom-domain design §6): it forwards the person's
#: request to the cockpit with the session's own ID token; the COCKPIT decides who may file one
#: (the app's admin or developer record). It writes nothing to this app's data.
DOMAIN_RELAY = frozenset({domain_relay.ROUTE})


def _write_routes():
    """Every gated route of THIS app that changes or exports data (not public, not a read, not
    the person's own /v1/auth or /v1/me, not the SDK's relay)."""
    return sorted(
        (method, path) for method, path in router.route_table
        if method != "GET" and not router.is_public(method, path)
        and not path.startswith(("/v1/auth/", "/v1/me"))
        and (method, path) not in READ_POSTS | GONE | RELAY | DOMAIN_RELAY)


def _relay_writes():
    return sorted((m, p) for m, p in router.route_table if m != "GET" and (m, p) in RELAY)


def test_the_write_scan_is_not_vacuous():
    routes = _write_routes()
    assert ("POST", "/v1/items") in routes and ("PUT", "/v1/admin/tenants/{tenant_id}") in routes
    assert ("POST", "/v1/items/import") in routes and ("POST", "/v1/items/export") in routes


@pytest.mark.parametrize("route", _write_routes(), ids=" ".join)
def test_a_viewer_cannot_write(route):
    method, path = route
    db = _WriteSpy()
    resp = _route(method, path, "viewer", body={"x": 1}, db=db)
    assert resp["statusCode"] == 403, (route, resp)
    assert db.writes == []


def test_the_relay_scan_is_not_vacuous():
    # create_lambda_app mounts the relay (7.1.0); if a release stops mounting it, say so.
    assert ("PUT", "/v1/scopes/{scope}/members/{sub}/role") in _relay_writes()
    assert not set(_write_routes()) & RELAY


_SCOPE = f"app:acme:{app_namespace(TEMPLATE_TEST_APP)}"   # the scope id names the namespace


def _relay_route(method, path, db):
    params = {"scope": _SCOPE, "sub": "sub-1", "name": "viewer", "invite_id": "i-1"}
    ev = event(method=method, body={"x": 1}, path_params=params, query_params={"env": "dev"})
    ev.update({"resource": path, "path": path})
    ev[ID_KEY] = "id-tok"
    return router.route(ev, ctx(db, "viewer"))


@pytest.mark.parametrize("route", _relay_writes(), ids=" ".join)
def test_a_viewer_write_on_a_relay_route_is_refused_closed_without_a_cockpit(route, monkeypatch):
    monkeypatch.delenv("COCKPIT_API_URL", raising=False)
    monkeypatch.setenv("ENVIRONMENT", "development")
    db = _WriteSpy()
    resp = _relay_route(*route, db)
    assert resp["statusCode"] == 503, (route, resp)
    assert json.loads(resp["body"])["code"] == "scope_relay_unavailable"
    assert db.writes == []


def test_a_viewer_domain_request_writes_nothing_and_is_refused_without_a_cockpit(monkeypatch):
    monkeypatch.delenv("COCKPIT_API_URL", raising=False)
    monkeypatch.setenv("ENVIRONMENT", "development")
    method, path = domain_relay.ROUTE
    assert (method, path) in router.route_table          # create_lambda_app mounts it (8.4)
    db = _WriteSpy()
    ev = event(method=method, body={"domain": "shop.example.test"})
    ev.update({"resource": path, "path": path})
    ev[ID_KEY] = "id-tok"
    resp = router.route(ev, ctx(db, "viewer"))
    assert resp["statusCode"] >= 400, resp
    assert db.writes == []


class _Cockpit:
    """The cockpit, answering a refusal (what it says to a viewer, or with members_hosting off)."""

    def __init__(self, code):
        self.code, self.calls = code, []

    def request(self, method, url, **kw):
        self.calls.append((method, url))
        return SimpleNamespace(status_code=403, content=json.dumps(
            {"code": self.code, "error": "Refused."}).encode(),
            headers={"Content-Type": "application/json"})


@pytest.mark.parametrize("code", ["relay_not_enabled", "forbidden"])
@pytest.mark.parametrize("route", _relay_writes(), ids=" ".join)
def test_a_cockpit_refusal_on_a_relay_route_is_passed_on_unchanged(route, code, monkeypatch):
    cockpit = _Cockpit(code)
    monkeypatch.setenv("COCKPIT_API_URL", "https://cockpit.example.test")
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("APP_NAME", TEMPLATE_TEST_APP)
    monkeypatch.setenv("AJNA_WORKLOAD_PROOF", "aws_sts")
    monkeypatch.setattr(relay_module, "_http", lambda: cockpit)
    monkeypatch.setattr(cockpit_credential, "fresh_workload_identity_token", lambda: "proof")
    db = _WriteSpy()
    resp = _relay_route(*route, db)
    assert resp["statusCode"] == 403, (route, resp)
    assert json.loads(resp["body"])["code"] == code
    assert len(cockpit.calls) == 1 and db.writes == []


@pytest.mark.parametrize("method,path,params", [
    ("GET", "/v1/items", None),
    ("GET", "/v1/items/{item_id}", {"item_id": "i-1"}),
    ("POST", "/v1/items/query", None),
    ("GET", "/v1/field-config/{entity_type}", {"entity_type": "items"}),
])
def test_a_viewer_reads(method, path, params):
    db = FakeIbexDB()
    db.write("app_items", [{**ITEM_PAYLOAD, "id": "i-1"}])
    resp = _route(method, path, "viewer", path_params=params, db=db)
    assert resp["statusCode"] == 200, (path, resp)


def test_the_viewer_role_is_the_base_read_only_role():
    assert ROLES["viewer"] == frozenset({"scope.read"})


# ── The guard: no role names, no removed role API, no tenant from the token ────

ROLE_NAMES = {"viewer", "member", "admin", "owner", "super_admin", "user", "org_admin"}
#: Names removed by the roles release (ROLES_MIGRATION.md §1-§2): never in src.
REMOVED_NAMES = {
    "require_roles", "require_admin", "is_super_admin", "ANY_ROLE", "RESERVED_ROLES",
    "PLATFORM_ROLES", "COCKPIT_PROVISIONED_ROLES", "make_rbac_handlers", "build_role_catalog",
    "reconcile_role_catalog", "make_user_management_handlers", "user_routes",
    "make_profile_handlers", "caller_tenant", "extract_tenant_from_host", "password_sign_in",
    "role_source", "default_roles", "read_roles", "write_roles", "default_write_roles",
    "manage_roles", "tenant_roles", "orgs_of",
}
REMOVED_MODULES = {"ajna_cloud.roles", "ajna_cloud.password_sign_in", "ajna_cloud.handlers.user_roles"}


def _strings(node):
    """String constants of a compared value (a literal, or a tuple/list/set of literals)."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return {node.value}
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return set().union(*(_strings(e) for e in node.elts)) if node.elts else set()
    return set()


def _key(node):
    """The key a subscript or .get() reads: ``x["auth"]`` / ``x.get("auth")`` -> "auth"."""
    if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant):
        return node.slice.value
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr == "get" and node.args and isinstance(node.args[0], ast.Constant)):
        return node.args[0].value
    return None


def _problems(source: str):
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Compare):
            names = set().union(*(_strings(n) for n in [node.left, *node.comparators]))
            if names & ROLE_NAMES:
                yield f"line {node.lineno}: compares a role name {sorted(names & ROLE_NAMES)}"
            sides = [node.left, *node.comparators]
            if any(_key(n) in {"role", "role_name", "roles", "groups"}
                   or getattr(n, "attr", None) in {"role", "role_name", "roles", "groups"}
                   for n in sides):
                yield f"line {node.lineno}: compares a role"
        elif isinstance(node, ast.Name) and node.id in REMOVED_NAMES:
            yield f"line {node.lineno}: {node.id}"
        elif isinstance(node, ast.Attribute) and node.attr in REMOVED_NAMES:
            yield f"line {node.lineno}: .{node.attr}"
        elif isinstance(node, ast.keyword) and node.arg in REMOVED_NAMES:
            yield f"line {getattr(node, 'lineno', '?')}: {node.arg}="
        elif isinstance(node, ast.alias) and (node.name in REMOVED_NAMES
                                              or node.name in REMOVED_MODULES):
            yield f"imports {node.name}"
        elif isinstance(node, ast.ImportFrom) and node.module in REMOVED_MODULES:
            yield f"line {node.lineno}: from {node.module}"
        elif _key(node) == "auth":
            yield f"line {node.lineno}: reads the token's auth (use request_tenant(context))"


def test_src_has_no_role_name_check_no_removed_api_and_no_auth_tenant_read():
    found = [f"{path.relative_to(REPO)}: {problem}" for path in sorted(SRC.rglob("*.py"))
             for problem in _problems(path.read_text(encoding="utf-8"))]
    assert not found, "\n".join(found)


@pytest.mark.parametrize("source", [
    "if role == 'admin': pass",
    "ok = auth['role'] in ('admin', 'owner')",
    "ok = session.role_name != r",
    "from ajna_cloud import require_roles",
    "from ajna_cloud.auth import require_admin",
    "from ajna_cloud.roles import ADMIN",
    "import ajna_cloud.roles",
    "h = make_crud_handlers(default_write_roles=W)",
    "app = create_lambda_app(router=r, role_source='stored')",
    "tenant = context['auth']['tenant_id']",
    "tenant = context.get('auth', {}).get('tenant_id')",
    "t = caller_tenant(event)",
])
def test_the_guard_finds_a_planted_problem(source):
    assert list(_problems(source)), source


def test_the_guard_passes_the_capability_pattern():
    ok = ("from ajna_cloud import require, can\n"
          "from ajna_cloud.request_tenant import request_tenant\n"
          "@require('app.items.write')\n"
          "def h(event, context):\n"
          "    tenant = request_tenant(context)\n"
          "    return can(context, event, 'app.items.write')\n")
    assert list(_problems(ok)) == []
