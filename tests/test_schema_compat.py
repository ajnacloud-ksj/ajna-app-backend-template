"""The CI schema gate (ci/schema_compat.py): a change of an app table that existing data or a
running release cannot follow needs a declared expand/contract plan.

Added table or field: accepted. Removed field, removed table (a rename is a removal plus an
addition): refused unless a plan in ``src/schemas/migrations/<id>.json`` covers it AND its
replacement already exists on the base branch (the expand step shipped first). A changed type:
always refused (a type changes by a new field, never in place).
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("schema_compat", ROOT / "ci" / "schema_compat.py")
sc = importlib.util.module_from_spec(_spec)
sys.modules["schema_compat"] = sc          # the script's dataclass needs its module by name
_spec.loader.exec_module(sc)

#: The schema reader is the SDK's own (ajna-cloud >= 8.1.0); there is no second parser here.
pytest.importorskip("ajna_cloud.dev_branch_files")

ORDERS = {"fields": {"id": {"type": "string", "required": True},
                     "qty": {"type": "integer"},
                     "tags": {"type": "array", "items": {"type": "string"}},
                     "addr": {"type": "struct", "fields": {"city": {"type": "string"},
                                                           "zip": {"type": "string"}}}}}
LOTS = {"fields": {"id": {"type": "string", "required": True}}}


def _tree(root: Path, schemas: dict, plans: dict | None = None) -> Path:
    directory = root / "src" / "schemas"
    directory.mkdir(parents=True)
    for name, schema in schemas.items():
        (directory / f"{name}.json").write_text(json.dumps(schema))
    if plans is not None:
        (directory / "migrations").mkdir()
        for name, plan in plans.items():
            (directory / "migrations" / f"{name}.json").write_text(
                plan if isinstance(plan, str) else json.dumps(plan))
    return directory


def _check(tmp_path, base, head, plans=None):
    old = _tree(tmp_path / "base", base)
    new = _tree(tmp_path / "head", head, plans)
    return sc.check(str(old), str(new))


def _changed(**fields):
    return {"fields": {**ORDERS["fields"], **fields}}


def _without(*names):
    return {"fields": {k: v for k, v in ORDERS["fields"].items() if k not in names}}


def _plan(**over):
    return {"table": "app_orders", "change": "remove_field", "field": "qty",
            "expand": {"release": "1.4.0"}, "backfill": {"job": "backfill_orders_quantity"},
            "contract": {"release": "1.6.0"}, **over}


# ── what passes with no plan ─────────────────────────────────────────────────────────────────

def test_no_change_passes(tmp_path):
    assert _check(tmp_path, {"orders": ORDERS}, {"orders": ORDERS}) == []


def test_a_new_table_and_a_new_field_pass(tmp_path):
    head = {"orders": _changed(note={"type": "string"}), "lots": LOTS}
    assert _check(tmp_path, {"orders": ORDERS}, head) == []


def test_a_change_that_is_not_the_columns_shape_passes(tmp_path):
    """``required``, ``default`` and the app's own keys are not the column's type."""
    head = {"orders": {**_changed(qty={"type": "integer", "required": True, "default": 0}),
                       "write_roles": ["admin"], "table_name": "app_orders"}}
    assert _check(tmp_path, {"orders": ORDERS}, head) == []


def test_the_first_schema_of_an_app_passes(tmp_path):
    assert _check(tmp_path, {}, {"orders": ORDERS}) == []


# ── what is refused ──────────────────────────────────────────────────────────────────────────

def test_a_removed_field_is_refused_by_name(tmp_path):
    (problem,) = _check(tmp_path, {"orders": ORDERS}, {"orders": _without("qty")})
    assert (problem.table, problem.field, problem.kind) == ("app_orders", "qty", "field_removed")
    assert "src/schemas/migrations/" in problem.line() and "app_orders.qty" in problem.line()


def test_a_rename_is_a_removal_and_needs_a_plan(tmp_path):
    head = {"orders": {"fields": {**_without("qty")["fields"], "quantity": {"type": "integer"}}}}
    (problem,) = _check(tmp_path, {"orders": ORDERS}, head)
    assert (problem.field, problem.kind) == ("qty", "field_removed")


@pytest.mark.parametrize("new", [
    {"type": "string"}, {"type": "long"},
    {"type": "integer", "items": {"type": "string"}}])
def test_a_changed_type_is_refused(tmp_path, new):
    (problem,) = _check(tmp_path, {"orders": ORDERS}, {"orders": _changed(qty=new)})
    assert (problem.field, problem.kind) == ("qty", "type_changed")
    assert "new field" in problem.line()


@pytest.mark.parametrize("field, new", [
    ("tags", {"type": "array", "items": {"type": "integer"}}),
    ("addr", {"type": "struct", "fields": {"city": {"type": "string"}}}),          # zip removed
    ("addr", {"type": "struct", "fields": {"city": {"type": "integer"},
                                           "zip": {"type": "string"}}})])
def test_a_change_inside_a_list_or_a_struct_is_a_type_change(tmp_path, field, new):
    (problem,) = _check(tmp_path, {"orders": ORDERS}, {"orders": _changed(**{field: new})})
    assert (problem.field, problem.kind) == (field, "type_changed")


def test_a_field_added_inside_a_struct_passes(tmp_path):
    wider = {"type": "struct", "fields": {**ORDERS["fields"]["addr"]["fields"],
                                          "country": {"type": "string"}}}
    assert _check(tmp_path, {"orders": ORDERS}, {"orders": _changed(addr=wider)}) == []


def test_a_removed_table_is_refused(tmp_path):
    (problem,) = _check(tmp_path, {"orders": ORDERS, "lots": LOTS}, {"orders": ORDERS})
    assert (problem.table, problem.field, problem.kind) == ("app_lots", "", "table_removed")


def test_orders_json_and_app_orders_json_are_the_same_table(tmp_path):
    assert _check(tmp_path, {"orders": ORDERS}, {"app_orders": ORDERS}) == []


def test_every_problem_is_reported_not_only_the_first(tmp_path):
    head = {"orders": _changed(qty={"type": "string"}, tags=None) | {}}
    head["orders"]["fields"].pop("tags")
    problems = _check(tmp_path, {"orders": ORDERS, "lots": LOTS}, head)
    assert sorted((p.table, p.field, p.kind) for p in problems) == [
        ("app_lots", "", "table_removed"), ("app_orders", "qty", "type_changed"),
        ("app_orders", "tags", "field_removed")]


# ── the plan ─────────────────────────────────────────────────────────────────────────────────

def test_a_removal_with_a_plan_passes(tmp_path):
    assert _check(tmp_path, {"orders": ORDERS}, {"orders": _without("qty")},
                  {"0007-drop-qty": _plan()}) == []


def test_a_rename_plan_passes_only_when_the_new_field_is_already_on_the_base(tmp_path):
    """Expand first: the replacement ships in an EARLIER change; this one only contracts."""
    plan = {"0008-qty": _plan(replaced_by="quantity")}
    both = _changed(quantity={"type": "integer"})
    only_new = {"fields": {**_without("qty")["fields"], "quantity": {"type": "integer"}}}
    assert _check(tmp_path / "a", {"orders": both}, {"orders": only_new}, plan) == []
    (problem,) = _check(tmp_path / "b", {"orders": ORDERS}, {"orders": only_new}, plan)
    assert problem.kind == "field_removed" and "quantity" in problem.line()
    assert "already" in problem.line()


def test_a_plan_never_covers_a_type_change(tmp_path):
    plans = {"0009": _plan(change="change_type")}
    problems = _check(tmp_path, {"orders": ORDERS}, {"orders": _changed(qty={"type": "string"})},
                      plans)
    assert any(p.kind == "plan_invalid" for p in problems)
    assert any(p.kind == "type_changed" for p in problems)


def test_a_table_removal_plan(tmp_path):
    plan = {"0010": {"table": "app_lots", "change": "remove_table",
                     "expand": {"release": "1.0.0"}, "backfill": {"none": "the table is empty"},
                     "contract": {"release": "1.2.0"}}}
    assert _check(tmp_path, {"orders": ORDERS, "lots": LOTS}, {"orders": ORDERS}, plan) == []


@pytest.mark.parametrize("plan", [
    _plan(field="other"), _plan(table="app_lots"), _plan(change="remove_table"),
    _plan(expand={}), _plan(expand={"release": ""}), _plan(contract={"release": 7}),
    _plan(backfill={}), _plan(backfill={"job": ""}), _plan(backfill={"none": ""}),
    _plan(backfill={"job": "x", "none": "y"}), _plan(extra="key"),
    {k: v for k, v in _plan().items() if k != "contract"}, "not json", "[]",
    _plan(table="orders"), _plan(field="Not A Field")])
def test_a_plan_that_does_not_cover_the_change_or_is_not_complete_does_not_pass(tmp_path, plan):
    problems = _check(tmp_path, {"orders": ORDERS}, {"orders": _without("qty")}, {"0007": plan})
    assert any(p.kind == "field_removed" for p in problems)


def test_a_malformed_plan_is_named_even_when_nothing_needs_it(tmp_path):
    (problem,) = _check(tmp_path, {"orders": ORDERS}, {"orders": ORDERS}, {"0001": "not json"})
    assert problem.kind == "plan_invalid" and "0001.json" in problem.line()


def test_an_old_plan_that_covers_nothing_now_is_fine(tmp_path):
    assert _check(tmp_path, {"orders": _without("qty")}, {"orders": _without("qty")},
                  {"0007": _plan()}) == []


def test_the_plans_folder_is_not_read_as_a_table(tmp_path):
    from ajna_cloud import dev_branch_files
    directory = _tree(tmp_path, {"orders": ORDERS}, {"0007": _plan()})
    assert set(dev_branch_files.app_schemas(str(directory))) == {"app_orders"}


# ── the command ──────────────────────────────────────────────────────────────────────────────

def _run(*args, cwd=None):
    return subprocess.run([sys.executable, str(ROOT / "ci" / "schema_compat.py"), *args],
                          capture_output=True, text=True, cwd=cwd)


def test_the_command_prints_ok_and_exits_0(tmp_path):
    old = _tree(tmp_path / "base", {"orders": ORDERS})
    new = _tree(tmp_path / "head", {"orders": _changed(note={"type": "string"})})
    done = _run("--base-dir", str(old), "--schemas-dir", str(new))
    assert (done.returncode, done.stdout.strip()) == (0, "schema gate: OK (1 tables)")


def test_the_command_prints_one_line_per_problem_and_exits_1(tmp_path):
    old = _tree(tmp_path / "base", {"orders": ORDERS, "lots": LOTS})
    new = _tree(tmp_path / "head", {"orders": _without("qty")})
    done = _run("--base-dir", str(old), "--schemas-dir", str(new))
    lines = done.stdout.strip().splitlines()
    assert done.returncode == 1 and len(lines) == 2
    assert all(line.startswith("schema gate: ") for line in lines)


def test_the_command_reads_the_base_from_a_git_ref(tmp_path):
    repo = tmp_path / "repo"
    _tree(repo, {"orders": ORDERS})

    def git(*args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                       cwd=repo, check=True, capture_output=True)
    git("init", "-q", "-b", "main")
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    (repo / "src/schemas/orders.json").write_text(json.dumps(_without("qty")))
    done = _run("--base-ref", "main", cwd=repo)
    assert done.returncode == 1 and "app_orders.qty" in done.stdout
    (repo / "src/schemas/migrations").mkdir()
    (repo / "src/schemas/migrations/0007.json").write_text(json.dumps(_plan()))
    assert _run("--base-ref", "main", cwd=repo).returncode == 0


@pytest.mark.parametrize("args", [(), ("--base-ref", "no-such-ref"),
                                  ("--base-dir", "/no/such/dir"),
                                  ("--base-ref", "main", "--base-dir", "x")])
def test_a_base_that_cannot_be_read_is_exit_2_never_ok(tmp_path, args):
    _tree(tmp_path, {"orders": ORDERS})
    done = _run(*args, cwd=tmp_path)
    assert done.returncode == 2 and "schema gate: OK" not in done.stdout


def test_a_schema_file_that_is_not_readable_is_exit_2(tmp_path):
    old = _tree(tmp_path / "base", {"orders": ORDERS})
    new = _tree(tmp_path / "head", {"orders": ORDERS})
    (new / "broken.json").write_text("not json")
    assert _run("--base-dir", str(old), "--schemas-dir", str(new)).returncode == 2
