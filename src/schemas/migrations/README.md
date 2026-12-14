# Schema migration plans

A plan file `<id>.json` in this folder lets the schema gate (`ci/schema_compat.py`) accept
the removal of a field or a table. Read the top of `ci/schema_compat.py` for the format and
the rules.

- A type change has no plan. Add a new field, backfill it, and remove the old field later.
- A rename is two changes. First add the new field (expand). Later remove the old field with
  a plan that names the new field in `replaced_by` (contract).
- A field that becomes required needs a plan with `change: tighten_field`. Backfill the old
  rows first.
- A new required field with no default, and a changed `primary_key` or `url_key`, have no
  plan. Add the field not required or with a default. For another key, make a new table.
- Keep the plan files. They are the record of each change.

This folder holds no table schema. The SDK reads only `src/schemas/*.json` as tables.
