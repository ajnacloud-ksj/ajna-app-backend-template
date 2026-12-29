#!/usr/bin/env python3
"""The schema gate: a change of an app table that existing data or a running release cannot
follow needs a declared expand/contract plan.

It compares the table schemas of this checkout (``src/schemas/*.json``) with the base
branch's. The reader is the SDK's own (``ajna_cloud.dev_branch_files.app_schemas``, ajna-cloud
8.1.0 or later): the same reading of a schema file as a developer's data branch. There is no
second parser here.

ACCEPTED with no plan: a new table; a new field; a new field inside a struct; a change of
``required``, ``default`` or of the app's own keys (``write_roles``, ...).

REFUSED:

* ``field_removed``: a field of the base is gone. A RENAME is a removal plus an addition.
* ``table_removed``: a table of the base is gone.
* ``type_changed``: a field's type differs (also inside a list, a map or a struct, and a
  field removed inside a struct). NO plan covers this: a type changes by a NEW field
  (expand), a backfill, and later the removal of the old field (contract).
* ``required_added``: a NEW field of an existing table that is required and has no default
  (old rows have no value for it). NO plan covers this: add it not required, or with a
  default.
* ``required_tightened``: an existing field became required with no default. A plan with
  ``change: tighten_field`` covers it (the backfill gave every old row a value first).
* ``key_changed``: ``primary_key`` or ``url_key`` of an existing table differs. NO plan covers
  this: a table with another key is a new table.

THE PLAN. A removal passes when a file ``src/schemas/migrations/<id>.json`` covers it::

    {"table": "app_orders", "change": "remove_field", "field": "qty",
     "replaced_by": "quantity",
     "expand":   {"release": "1.4.0"},
     "backfill": {"job": "backfill_orders_quantity"},
     "contract": {"release": "1.6.0"}}

* ``change``: ``remove_field`` (with ``field``), ``remove_table``, or ``tighten_field``
  (with ``field``; no ``replaced_by``).
* ``replaced_by`` (optional): the field (or table) that took over. It must ALREADY exist on
  the base branch and still exist here: the expand step ships in an earlier change, and this
  change only contracts. That is how a rename is done in two steps.
* ``expand.release``: the release that added the replacement (or stopped the writes).
* ``backfill``: exactly one of ``{"job": "<the job that copied the data>"}`` or
  ``{"none": "<why no data needs to move>"}``.
* ``contract.release``: the release that removes the old field or table (this change).
* ``reason`` (optional): free text.

A plan file that is not well formed is a problem by itself (``plan_invalid``), also when
nothing needs it. A plan that covers nothing in this change is fine (it stays as the record).
The folder is not read as a table: the SDK reads only ``src/schemas/*.json``.

FIELD MIGRATIONS (ajna-cloud 8.11.0 or later). The same folder holds the SDK's column
migrations, ``change`` ``rename_field``, ``convert_field`` or ``retire_field``::

    {"table": "app_orders", "change": "rename_field", "field": "qty", "to": "quantity"}

They are not plans. The gate reads and checks them with the SDK's own
``ajna_cloud.field_migrations`` (``read`` and ``check``, the one reader db-setup and the CLI use;
no second parser here). Each problem is ``migration_invalid``: a malformed file, a migration
that does not fit the table files (the old field must stay with ``"retired": true``, the new
field must exist), or a field marked ``"retired"`` that no migration names. One more rule: the
old field of a rename or conversion must not leave the table file in the change that adds
the migration (a running release still writes it); its ``remove_field`` plan comes in a later
change (``field_leaves_early``). A released migration (on the base) is never edited and never
deleted (``migration_invalid``: the data service records it by id and content hash). A rename or
conversion prints the SDK's ``DEV_ONLY`` note (it is not a problem).
With an SDK older than 8.11.0 such a file is ``plan_invalid`` (the SDK cannot run it).

Usage, from the repository root::

    python ci/schema_compat.py --base-ref origin/main        # CI: the PR's base branch
    python ci/schema_compat.py --base-dir <a src/schemas of the base>

Prints ``schema gate: OK (<n> tables)`` and exits 0; or one line per problem, each starting
``schema gate: ``, and exits 1. Exit 2: it cannot check (no base, an unreadable schema file,
an SDK without the reader). Exit 2 is never "OK".
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

PLANS_DIR = "migrations"
PLAN_KEYS = frozenset({"table", "change", "field", "replaced_by", "expand", "backfill",
                       "contract", "reason"})
REMOVE_FIELD, REMOVE_TABLE, TIGHTEN_FIELD = "remove_field", "remove_table", "tighten_field"
PLAN_CHANGES = (REMOVE_FIELD, REMOVE_TABLE, TIGHTEN_FIELD)
FIELD_REMOVED, TABLE_REMOVED = "field_removed", "table_removed"
TYPE_CHANGED, PLAN_INVALID = "type_changed", "plan_invalid"
REQUIRED_ADDED, REQUIRED_TIGHTENED, KEY_CHANGED = ("required_added", "required_tightened",
                                                   "key_changed")
MIGRATION_INVALID = "migration_invalid"
FIELD_LEAVES_EARLY = "field_leaves_early"
#: The first SDK with ajna_cloud.field_migrations.
FIELD_MIGRATIONS_SDK = "8.11.0"
#: The keys of a table that say how its rows are found.
TABLE_KEYS = ("primary_key", "url_key")
_TABLE = re.compile(r"app_[a-z0-9_]{1,60}", re.ASCII)
_FIELD = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}", re.ASCII)
#: The keys of a field's spec that are its TYPE (the rest: required, default, auto, ...).
_INNER = ("items", "value_type")


class CannotCheck(Exception):
    """The gate cannot compare (exit 2)."""


@dataclass(frozen=True)
class Problem:
    table: str
    field: str
    kind: str
    detail: str = ""

    def line(self) -> str:
        what = f"{self.table}.{self.field}" if self.field else self.table
        text = {
            FIELD_REMOVED: (f"{what}: the field is removed (or renamed) with no plan. Add "
                            f"src/schemas/{PLANS_DIR}/<id>.json (see ci/schema_compat.py)."),
            TABLE_REMOVED: (f"{what}: the table is removed with no plan. Add "
                            f"src/schemas/{PLANS_DIR}/<id>.json (see ci/schema_compat.py)."),
            TYPE_CHANGED: (f"{what}: the type changed. No plan covers a type change: add a "
                           "new field, backfill it, and remove the old field later."),
            REQUIRED_ADDED: (f"{what}: a new required field with no default. Old rows have "
                             "no value for it. No plan covers this: add it not required, or "
                             "with a default."),
            REQUIRED_TIGHTENED: (f"{what}: the field became required. Old rows may have no "
                                 "value. Backfill it and add a plan with change "
                                 f"tighten_field in src/schemas/{PLANS_DIR}/<id>.json."),
            KEY_CHANGED: (f"{what}: the table's key changed. No plan covers a key change: "
                          "make a new table, copy the rows, and remove the old table later."),
            PLAN_INVALID: f"{what}: the plan is not well formed.",
            MIGRATION_INVALID: "a field migration is refused.",
            FIELD_LEAVES_EARLY: (f"{what}: the field leaves the table file in the same change "
                                 "that adds its rename or conversion. The running release still "
                                 "writes it. Keep it (\"retired\": true) now, and remove it with "
                                 "a remove_field plan in a later change, after the release with "
                                 "the migration is live."),
        }[self.kind]
        return f"schema gate: {text}" + (f" ({self.detail})" if self.detail else "")


def _reader() -> Any:
    try:
        from ajna_cloud import dev_branch_files
    except ImportError:
        raise CannotCheck("this gate needs ajna-cloud 8.1.0 or later "
                          "(ajna_cloud.dev_branch_files)") from None
    return dev_branch_files


def _field_migrations() -> Any:
    """The SDK's field-migration module, or None (an SDK before 8.11.0 has none)."""
    try:
        from ajna_cloud import field_migrations
    except ImportError:
        return None
    return field_migrations


def _migration_changes() -> Tuple[str, ...]:
    module = _field_migrations()
    return tuple(module.CHANGES) if module is not None else ()


def read(schemas_dir: str) -> Dict[str, Dict[str, Any]]:
    """``{table: schema}`` of ``schemas_dir`` by the SDK's reader. An absent directory is no
    table (an app's first schema); an unreadable file is :class:`CannotCheck`."""
    reader = _reader()
    if not os.path.isdir(schemas_dir):
        return {}
    try:
        return reader.app_schemas(schemas_dir)
    except reader.BranchFilesError as exc:
        raise CannotCheck(f"{schemas_dir}: {exc}") from None


def _same_type(old: Any, new: Any) -> bool:
    """Can data written as ``old`` be read as ``new``? Only when the type is the same, a
    list's or map's inner type is the same, and a struct lost and changed no field."""
    if not isinstance(old, dict) or not isinstance(new, dict):
        return old == new
    if old.get("type") != new.get("type") or old.get("key_type") != new.get("key_type"):
        return False
    for key in _INNER:
        if (key in old) != (key in new) or (key in old and not _same_type(old[key], new[key])):
            return False
    was, now = old.get("fields"), new.get("fields")
    if (was is None) != (now is None):
        return False
    if isinstance(was, dict):
        if not isinstance(now, dict):
            return False
        return all(name in now and _same_type(spec, now[name]) for name, spec in was.items())
    return True


def _required(spec: Any) -> bool:
    return isinstance(spec, dict) and spec.get("required") is True


def _needs_value(spec: Any) -> bool:
    """A field every row must hold and that has no default: an old row without it is not a
    valid row any more."""
    return _required(spec) and isinstance(spec, dict) and spec.get("default") is None


def differences(base: Dict[str, Dict[str, Any]], head: Dict[str, Dict[str, Any]]
                ) -> List[Problem]:
    out: List[Problem] = []
    for table in sorted(base):
        if table not in head:
            out.append(Problem(table, "", TABLE_REMOVED))
            continue
        was, now = base[table].get("fields") or {}, head[table].get("fields") or {}
        for field in sorted(was):
            if field not in now:
                out.append(Problem(table, field, FIELD_REMOVED))
            elif not _same_type(was[field], now[field]):
                out.append(Problem(table, field, TYPE_CHANGED))
            elif _needs_value(now[field]) and not _required(was[field]):
                out.append(Problem(table, field, REQUIRED_TIGHTENED))
        for field in sorted(set(now) - set(was)):
            if _needs_value(now[field]):
                out.append(Problem(table, field, REQUIRED_ADDED))
        for key in TABLE_KEYS:
            if base[table].get(key) != head[table].get(key):
                out.append(Problem(table, key, KEY_CHANGED))
    return out


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip()) and len(value) <= 200


def plan_error(plan: Any) -> str:
    """Why ``plan`` is not a well-formed plan, or ""."""
    if not isinstance(plan, dict):
        return "not a JSON object"
    extra = sorted(set(plan) - PLAN_KEYS)
    if extra:
        return f"unknown key {extra[0]}"
    table, change = plan.get("table"), plan.get("change")
    if not isinstance(table, str) or not _TABLE.fullmatch(table):
        return "table is not a table name (app_<name>)"
    if change not in PLAN_CHANGES:
        return ("change must be remove_field, remove_table or tighten_field (a type change, "
                "a key change and a new required field have no plan)")
    field = plan.get("field")
    if change in (REMOVE_FIELD, TIGHTEN_FIELD) and not (isinstance(field, str)
                                                        and _FIELD.fullmatch(field)):
        return f"{change} needs field"
    if change == REMOVE_TABLE and field is not None:
        return "remove_table takes no field"
    replaced = plan.get("replaced_by")
    if change == TIGHTEN_FIELD and replaced is not None:
        return "tighten_field takes no replaced_by"
    shape = _FIELD if change == REMOVE_FIELD else _TABLE
    if replaced is not None and not (isinstance(replaced, str) and shape.fullmatch(replaced)):
        return "replaced_by is not a name"
    for step in ("expand", "contract"):
        value = plan.get(step)
        if not isinstance(value, dict) or set(value) != {"release"} \
                or not _text(value["release"]):
            return f"{step} needs exactly a release"
    backfill = plan.get("backfill")
    if not isinstance(backfill, dict) or set(backfill) not in ({"job"}, {"none"}) \
            or not _text(next(iter(backfill.values()))):
        return "backfill needs exactly one of job or none (text)"
    if "reason" in plan and not _text(plan["reason"]):
        return "reason is not text"
    return ""


def plans(schemas_dir: str) -> Tuple[List[Dict[str, Any]], List[Problem]]:
    """``(the well-formed plans, a problem per file that is not one)``."""
    directory = os.path.join(schemas_dir, PLANS_DIR)
    good: List[Dict[str, Any]] = []
    bad: List[Problem] = []
    if not os.path.isdir(directory):
        return good, bad
    for entry in sorted(os.listdir(directory)):
        if not entry.endswith(".json"):
            continue
        where = f"src/schemas/{PLANS_DIR}/{entry}"
        try:
            with open(os.path.join(directory, entry), encoding="utf-8") as handle:
                plan = json.load(handle)
        except (OSError, ValueError):
            bad.append(Problem(where, "", PLAN_INVALID, "not readable JSON"))
            continue
        if isinstance(plan, dict) and plan.get("change") in _migration_changes():
            continue            # the SDK's field migration: migrations() checks it
        why = plan_error(plan)
        if why and isinstance(plan, dict) and plan.get("change") in (
                "rename_field", "convert_field", "retire_field"):
            why = (f"{plan['change']} is a field migration: it needs ajna-cloud "
                   f"{FIELD_MIGRATIONS_SDK} or later (ajna_cloud.field_migrations)")
        if why:
            bad.append(Problem(where, "", PLAN_INVALID, why))
        else:
            good.append({**plan, "_file": where})
    return good, bad


def _migration_files(schemas_dir: str, into: str) -> str:
    """Copy the files of ``<schemas_dir>/migrations`` whose ``change`` is a field migration
    into ``<into>/migrations``, so the SDK's reader sees them and not the plans next to them.
    An unreadable file stays behind: plans() names it."""
    source, target = os.path.join(schemas_dir, PLANS_DIR), os.path.join(into, PLANS_DIR)
    os.makedirs(target, exist_ok=True)
    if not os.path.isdir(source):
        return into
    for entry in sorted(os.listdir(source)):
        if not entry.endswith(".json"):
            continue
        try:
            with open(os.path.join(source, entry), encoding="utf-8") as handle:
                text = handle.read()
            doc = json.loads(text)
        except (OSError, ValueError):
            continue
        if isinstance(doc, dict) and doc.get("change") in _migration_changes():
            with open(os.path.join(target, entry), "w", encoding="utf-8") as handle:
                handle.write(text)
    return into


def migrations(schemas_dir: str, head: Dict[str, Dict[str, Any]]
               ) -> Tuple[List[Any], List[Problem]]:
    """``(the SDK's migrations of schemas_dir, a migration_invalid problem per SDK finding)``.
    An SDK with no field migrations reads none (plans() names such a file)."""
    module = _field_migrations()
    if module is None:
        return [], []
    with tempfile.TemporaryDirectory(prefix="schema-gate-migrations-") as work:
        try:
            found = module.read(_migration_files(schemas_dir, work))
        except module.MigrationFileError as exc:
            return [], [Problem("", "", MIGRATION_INVALID, why) for why in exc.problems]
    return found, [Problem("", "", MIGRATION_INVALID, why) for why in module.check(found, head)]


def _leaves_with_its_new_migration(problem: Problem, added: List[Any]) -> str:
    """The migration that is new (or changed) in this change and renames or converts the
    removed field: it may not leave yet (a running release still writes it). "" = it may."""
    for m in added:
        if m.to and (m.table, m.field) == (problem.table, problem.field):
            return f"migration {m.id} is new in this change"
    return ""


def _migration_ids(schemas_dir: str) -> set:
    """The ids (file names) of every .json file in ``<schemas_dir>/migrations``."""
    folder = os.path.join(schemas_dir, PLANS_DIR)
    if not os.path.isdir(folder):
        return set()
    return {entry[: -len(".json")] for entry in os.listdir(folder) if entry.endswith(".json")}


def released_problems(base_found: List[Any], found: List[Any], schemas_dir: str
                      ) -> List[Problem]:
    """A released migration (on the base) is never edited and never deleted: the data service
    records each by id and content hash, and db-setup refuses a changed one
    (MIGRATION_CHANGED)."""
    now = {m.id: m.content_hash for m in found}
    present = _migration_ids(schemas_dir)
    out: List[Problem] = []
    for m in base_found:
        where = f"src/schemas/{PLANS_DIR}/{m.id}.json"
        if m.id not in present:
            out.append(Problem("", "", MIGRATION_INVALID,
                               f"{where}: {m.id} is released and was deleted. Put the file back "
                               "as it was; it stays as the record"))
        elif m.id in now and now[m.id] != m.content_hash:
            out.append(Problem("", "", MIGRATION_INVALID,
                               f"{where}: {m.id} is released and its content changed. Put the "
                               "file back as it was, and make a new migration with a new id"))
    return out


def _covered(problem: Problem, plan: Dict[str, Any], base: Dict[str, Dict[str, Any]],
             head: Dict[str, Dict[str, Any]]) -> Tuple[bool, str]:
    """``(does the plan cover the problem, why a matching plan still does not pass)``."""
    replaced = plan.get("replaced_by")
    if problem.kind == FIELD_REMOVED:
        if (plan["change"], plan["table"], plan.get("field")) != (
                REMOVE_FIELD, problem.table, problem.field):
            return False, ""
        if replaced is not None:
            in_base = replaced in (base[problem.table].get("fields") or {})
            in_head = replaced in (head[problem.table].get("fields") or {})
            if not (in_base and in_head):
                return False, (f"{plan['_file']}: the replacement {replaced} must already "
                               "exist on the base branch (expand first, in an earlier change)")
        return True, ""
    if problem.kind == REQUIRED_TIGHTENED:
        return (plan["change"], plan["table"], plan.get("field")) == (
            TIGHTEN_FIELD, problem.table, problem.field), ""
    if problem.kind == TABLE_REMOVED:
        if (plan["change"], plan["table"]) != (REMOVE_TABLE, problem.table):
            return False, ""
        if replaced is not None and not (replaced in base and replaced in head):
            return False, (f"{plan['_file']}: the replacement {replaced} must already exist "
                           "on the base branch (expand first, in an earlier change)")
        return True, ""
    return False, ""


def check(base_dir: str, schemas_dir: str) -> List[Problem]:
    """Every problem of the change from ``base_dir`` to ``schemas_dir`` (both ``src/schemas``
    directories) that no plan covers, and every plan file that is not well formed."""
    base, head = read(base_dir), read(schemas_dir)
    good, problems = plans(schemas_dir)
    found, invalid = migrations(schemas_dir, head)
    problems.extend(invalid)
    base_found, _ = migrations(base_dir, base)
    problems.extend(released_problems(base_found, found, schemas_dir))
    released = {m.id: m.content_hash for m in base_found}
    added = [m for m in found if released.get(m.id) != m.content_hash]
    for problem in differences(base, head):
        notes = []
        early = _leaves_with_its_new_migration(problem, added) \
            if problem.kind == FIELD_REMOVED else ""
        if early:
            problems.append(Problem(problem.table, problem.field, FIELD_LEAVES_EARLY, early))
            continue
        for plan in good:
            covered, why = _covered(problem, plan, base, head)
            if covered:
                break
            if why:
                notes.append(why)
        else:
            problems.append(Problem(problem.table, problem.field, problem.kind,
                                    "; ".join(notes)))
    return problems


def dev_only_notes(base_dir: str, schemas_dir: str) -> List[str]:
    """One line per rename or conversion that this change adds: the SDK's own sentence that it
    runs on the dev system only. A migration already on the base prints nothing again."""
    module = _field_migrations()
    if module is None:
        return []
    released = {m.id: m.content_hash for m in migrations(base_dir, read(base_dir))[0]}
    found, _ = migrations(schemas_dir, read(schemas_dir))
    return [f"{m.id}: {module.DEV_ONLY}" for m in found
            if m.to and released.get(m.id) != m.content_hash]


def _git(*args: str) -> str:
    done = subprocess.run(["git", *args], capture_output=True, text=True)
    if done.returncode != 0:
        raise CannotCheck(f"git {' '.join(args[:2])} failed")
    return done.stdout


def base_from_ref(ref: str, schemas_dir: str, into: str) -> str:
    """The base branch's schema files (``<schemas_dir>/*.json`` at ``ref``) written to
    ``into``. A ref that is not a commit is :class:`CannotCheck`; a base with no schema
    directory is an empty one."""
    if not re.fullmatch(r"[A-Za-z0-9._/@^~-]{1,200}", ref or "") or ref.startswith("-"):
        raise CannotCheck("the base ref is not a ref name")
    _git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    path = schemas_dir.rstrip("/") + "/"
    names = [n for n in _git("ls-tree", "--name-only", ref, path).splitlines()
             if n.endswith(".json") and "/" not in n[len(path):]]
    for name in names:
        with open(os.path.join(into, os.path.basename(name)), "w", encoding="utf-8") as handle:
            handle.write(_git("show", f"{ref}:{name}"))
    # The base's migration files: a rename released before this change lets its old field go.
    folder = path + PLANS_DIR + "/"
    entries = [n for n in _git("ls-tree", "--name-only", ref, folder).splitlines()
               if n.endswith(".json") and "/" not in n[len(folder):]]
    if entries:
        os.makedirs(os.path.join(into, PLANS_DIR), exist_ok=True)
    for name in entries:
        target = os.path.join(into, PLANS_DIR, os.path.basename(name))
        with open(target, "w", encoding="utf-8") as handle:
            handle.write(_git("show", f"{ref}:{name}"))
    return into


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="schema_compat.py",
                                     description="The schema gate (expand/contract).")
    parser.add_argument("--schemas-dir", default="src/schemas")
    parser.add_argument("--base-ref", default=None)
    parser.add_argument("--base-dir", default=None)
    args = parser.parse_args(argv)
    try:
        if bool(args.base_ref) == bool(args.base_dir):
            raise CannotCheck("give exactly one of --base-ref and --base-dir")
        if not os.path.isdir(args.schemas_dir):
            raise CannotCheck(f"{args.schemas_dir}: not a directory")
        with tempfile.TemporaryDirectory(prefix="schema-gate-") as work:
            if args.base_ref:
                base_dir = base_from_ref(args.base_ref, args.schemas_dir, work)
            else:
                base_dir = args.base_dir
                if not os.path.isdir(base_dir):
                    raise CannotCheck(f"{base_dir}: not a directory")
            problems = check(base_dir, args.schemas_dir)
            tables = len(read(args.schemas_dir))
            notes = dev_only_notes(base_dir, args.schemas_dir) if not problems else []
    except CannotCheck as cannot:
        sys.stderr.write(f"schema gate: cannot check: {cannot}\n")
        return 2
    if problems:
        sys.stdout.write("\n".join(p.line() for p in problems) + "\n")
        return 1
    sys.stdout.write(f"schema gate: OK ({tables} tables)\n")
    for note in notes:
        sys.stdout.write(f"schema gate: note: {note}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
