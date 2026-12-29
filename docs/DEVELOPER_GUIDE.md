# Developer Guide: Local Development with dev.sh (platform maintainers)

**Audience:** platform maintainers. App developers use the ibex CLI: `ibex login`, then
`ibex start` (see "Run it locally" in `README.md`). Section 6 (table changes and the schema gate) is
for every developer.
**Last Updated:** 2026-12-29
**Source:** `dev.sh`, `dev_session.sh`, `dev_session_lib.sh`, `dev_branch.sh`, `dev_dx.sh`,
`local_start.sh`, `ci/schema_compat.py`, `src/schemas/migrations/README.md`, `README.md`.

This guide describes the developer mode of `dev.sh`. The developer mode runs your app backend and
UI on your computer. The platform runs in the cloud dev environment.

---

## 1. Rules

| Rule | Description |
|---|---|
| No AWS access | Developers never get AWS logins or roles. Your identity comes from the cockpit sign-in only. |
| Cloud dev data | All data calls go to the deployed dev app. No local database runs. |
| Your own branch | Each developer, app and organisation has one data branch. Only you work in it. |
| Session length | A developer session lasts 24 hours. |
| Idle branches | A branch that is idle for 30 days is removed. The cockpit sends an email notice on day 23. This rule is not in this checkout. |
| Schema gate | The gate refuses table changes that break compatibility. A plan file can cover some of them. See section 6. |

---

## 2. Prerequisites

### 2.1 Computer

- Docker Desktop, OrbStack, or Docker Engine on Linux. Docker must run. Docker Compose v2 is required.
- A bash shell. macOS and Linux work. Windows works only in a WSL 2 shell. Native Windows is not supported.
- A browser. `dev.sh` opens the sign-in page in it.
- GitHub access to the app's backend repo and UI repo.
- Read access to the base image on ghcr.io. If `doctor` reports `ghcr` as FAIL, run:
  ```bash
  gh auth refresh -h github.com -s read:packages
  gh auth token | docker login ghcr.io -u <your-github-username> --password-stdin
  ```

### 2.2 Access to the app

An owner or admin of the organisation must add you as a developer of the app in the portal
(Developers page). The developer role is checked when the start opens your branch.

| Refusal | What it means | What to do |
|---|---|---|
| `DEV_AREA_NOT_A_DEVELOPER` | Your account has no developer role for the app in this organisation. | Ask an admin of the organisation for the developer role. Start again after that. |
| `not_a_developer` | Same as above, from the sign-in step. | Same as above. |

### 2.3 App set-up (committed in the app repo)

The app team sets these files once. Until they do, the developer mode refuses to start.

| File | Must contain | Refusal if not set |
|---|---|---|
| `.ajna/app-name` | The app's registry id, one line. | `APP_NAME_NOT_SET`, `APP_NAME_FILE_INVALID`, `APP_NAME_INVALID` |
| `.ajna/dev-door-zones` | The zones a door can use, one per line. | `DEV_DOOR_ZONE_REFUSED` |

The SDK in the app's base image must be version 8.3.0 or later (8.3.0 has `ajna_cloud.jwt_verify`, which the sign-in
needs). `doctor --developer` checks it.

---

## 3. First Start

### 3.1 Commands

```bash
cd <app>-backend
./dev.sh doctor --developer
./dev.sh start --developer=<door>
```

`<door>` is the address of this app in YOUR organisation: the address you open the app at in your
browser, `https://<your-organisation>.<app>.<zone>`. No door is committed. A plain `--developer`
is refused with `DEVELOPER_DOOR_REQUIRED`.

### 3.2 What happens

1. `dev.sh` makes `.env` from `.env.example` when `.env` does not exist. The developer mode refuses
   a `.env` that holds an app identity. See section 8.
2. `dev.sh` makes a key for this computer at
   `${XDG_CONFIG_HOME:-$HOME/.config}/ajna/dev-session/machine.pem`. The file is owner-only.
3. `dev.sh` prints a match number in the form `NNN-NNN` and opens the sign-in page.
   Your terminal shows: `Type this number in the browser page that opens. Never type a number someone sent you.`
4. On the page, sign in. Your sign-in adds this computer. Type the match number on the page. Confirm
   only when the page shows the same number.
5. You have 5 minutes. After that the start stops with `DEV_PAIRING_TIMED_OUT`. Run the start again.
6. `dev.sh` starts the backend, then the UI. It prints a summary box with the URLs.

### 3.3 Which organisation

The organisation is the first label of the door. For `https://acme.<app>.<zone>`, the organisation is
`acme`. The start prints this line:

```
Developer mode: <app> in the developer organisation <devorg> (data: cloud dev, through <door>)
```

Check this line before you work. Each organisation has its own door, its own session and its own branch.

### 3.4 URLs

| Service | URL |
|---|---|
| Backend | `http://localhost:8000` (or the next free port) |
| UI | `http://<devorg>.<app>-<16 hex>.localhost:5173` (or the next free port) |

The 16 hex characters are new at each start. The UI address opens with a one-use secret. If no
browser opens, copy the address that the terminal prints.

Set other ports with `AJNA_DEV_PORT_BACKEND` and `AJNA_DEV_PORT_UI`. The two numbers must differ.

---

## 4. Daily Use

| Task | Command | Result |
|---|---|---|
| Start all | `./dev.sh start --developer=<door>` | Starts the backend and the UI. Uses the stored session. No sign-in while it lasts. |
| Start one service | `./dev.sh start --developer=<door> backend` or `ui` | Only `backend` and `ui` are allowed. The UI needs an active backend first. |
| Stop | `./dev.sh stop` | Stops the containers and the token loop. **Keeps your session.** |
| Restart | `./dev.sh restart` | Stop and start. Keeps your session, your door and your data mode. |
| Status | `./dev.sh status` | Mode, URLs, health of each container, the data mode, and the end of the session. |
| Logs | `./dev.sh logs [backend\|ui\|all] [-f] [--since 10m] [--tail N] [--errors]` | Shows the last 200 lines. `-f` follows. `--errors` keeps error lines and full tracebacks. |
| Sign out | `./dev.sh signout` | Ends the session at the cockpit and removes it from this computer. The next start signs in. |
| Doctor | `./dev.sh doctor --developer` | Runs the checks. See section 7. |
| Roles | `./dev.sh roles` | Lists the roles for `--as`. See section 5. |

### 4.1 Session rules

- A session lasts 24 hours. The start message says when it ends.
- A background loop gets a new token every 240 seconds. Each token lasts 5 minutes.
- `stop` keeps the session. The next start in the session's life needs no sign-in.
- `signout` ends the session. The next start needs a sign-in.
- A session that ended or was refused prints one line. The start then opens the sign-in page again.
- `signout` with no door ends the session of this checkout. If you give a door that differs from the
  active door, the command refuses with `DEV_SIGNOUT_DOOR_DIFFERS`.

### 4.2 Combinations that refuse

| Refusal | Cause | Fix |
|---|---|---|
| `DEV_MODE_EXCLUSIVE` | `--developer` used with `--local`, `--platform`, or `AJNA_PLATFORM_HOST`. | Remove the other flag. The developer mode runs no kit and no local data service. |
| `DEV_FLAG_NEEDS_DEVELOPER` | `--shared` or `--as=` used without `--developer`. | Add `--developer`. |
| `DEV_SESSION_ACTIVE` | `start` without `--developer` in a checkout that runs a developer session. | Run `./dev.sh stop`, or start with `--developer=<door>`. |
| `DEV_BIND_ADDR_REFUSED` | `AJNA_BIND_ADDR` is set. | Unset `AJNA_BIND_ADDR`. The mode publishes on `127.0.0.1` only. |
| `DEV_TRACE_REFUSED` | Run under `bash -x`. | Run `./dev.sh` without a shell trace. A trace prints the session. |

---

## 5. Data Branches

### 5.1 The three data modes

| Mode | Start command | Data | Table changes | Seed rows |
|---|---|---|---|---|
| Your branch (default) | `./dev.sh start --developer=<door>` | Your own branch | Applied by the cockpit when `src/schemas` changes. | Yes, once for a new or reset branch. |
| Shared dev data | `./dev.sh start --developer=<door> --shared` | Shared dev data, with the developer role | None. `db-setup` refuses with `DEV_DB_SETUP_BRANCH_ONLY`. | No |
| Your branch as a role | `./dev.sh start --developer=<door> --as=<role>` | Your branch, seen as the role | Same as your branch. | No. A new branch stays empty. |

The data mode is stored with the session. A `restart` keeps the mode. To change the mode, run
`./dev.sh stop`, then start with the other flag.

### 5.2 Branch name

Each branch name has this form:

```
<app-id with "-" written as "_">__dev_<8 hex characters>
```

For example, an app with id `plant-manager` has a branch name like `plant_manager__dev_3fa91c2e`.
The start prints the name: `Data: your own branch <name> (only you work in it)`.
The 8 hex characters come from the cockpit. Use the printed name. Do not create a name.

### 5.3 Default branch

`./dev.sh start --developer=<door>` opens your branch at the first start. The branch starts empty. The
app's seed fills it. The seed runs one time for each branch. A reset branch runs the seed again.
The seed never runs with `--shared` or with `--as`.

### 5.4 `--shared`

`--shared` works on the shared dev data with the developer role. No schema is sent. No seed runs.
Use `--shared` for screens that need jobs, notifications, connections, roles, exports or the audit
log. These areas are not in a branch. The SDK refuses them there with `DataAreaViolation`.

### 5.5 `--as=<role>`

```bash
./dev.sh roles
./dev.sh start --developer=<door> --as=<role>
```

- `<role>` must match `^[a-z0-9][a-z0-9_-]{0,63}$`. Otherwise the command refuses with `DEV_AS_ROLE_REFUSED`.
- `--as` works in your own branch only. With `--shared` it refuses with `DEV_AS_ROLE_BRANCH_ONLY`.
- A role never gives more rights than your own rights.
- `roles` reads the starter roles in `capabilities.generated.json`. If the file has no starter role,
  it refuses with `DEV_ROLES_NONE`. If the file is absent, it refuses with `DEV_ROLES_FILE_MISSING`.
- A new branch that starts with `--as` has no seed rows. To seed it, run `./dev.sh stop`, then
  `./dev.sh start --developer=<door>` without `--as`.

### 5.6 `db-setup`

```bash
./dev.sh db-setup
```

Sends `src/schemas` to your branch now. Use it after you edit the schema files. Run it while the
developer session is active (after `start`, before `stop`). The command needs the running backend.
After `stop`, the command does nothing and refuses with `DEV_SESSION_STOPPED` (see below).

Refusals:

| Refusal | Description |
|---|---|
| `DEV_DB_SETUP_BRANCH_ONLY` | The session uses `--shared`. Tables change only with a deploy. Run `./dev.sh restart` without `--shared` for your branch. |
| `DEV_SCHEMA_APPLY_NOT_COMPLETE` | The cockpit did not finish the apply in 20 tries. Run `./dev.sh db-setup`. If it stays, tell the platform operator. |

### 5.7 `reset-db`

```bash
./dev.sh reset-db          # asks first
./dev.sh reset-db --yes    # for scripts
```

`reset-db` empties your own branch: tables, files and seed rows. Then it sends the schema again and
runs the seed. If the app keeps data in memory, run `./dev.sh restart backend` after the reset.

The command asks this question:

```
Delete all data in your branch <name> of <app>? [y/N]
```

| Answer | Result |
|---|---|
| `y`, `Y` or `yes` | The reset runs. |
| Anything else, or empty | `DEV_RESET_NOT_CONFIRMED`. Nothing changes. |
| `--yes` | The question is skipped. |

Other refusals:

| Refusal | Description |
|---|---|
| `reset-db in the developer mode takes only --yes (got '<arg>'); nothing changed` | Another argument was given. |
| `DEV_RESET_BRANCH_ONLY` | The session uses `--shared`. The organisation owner resets the shared dev data. |
| `DEV_RESET_NOT_COMPLETE` | The cockpit did not finish the reset in 20 tries. Run `./dev.sh reset-db` again. |

Run `reset-db` while the session is active. The reset needs the running backend: the seed runs in
it. After `stop`, the command does nothing and refuses with `DEV_SESSION_STOPPED`. It never deletes
the local data service's volumes in a developer checkout.

### 5.8 After `stop`: `db-setup` and `reset-db`

`./dev.sh stop` keeps your sign-in. It also writes `.local/dev-session.stopped` in the checkout.
While that file is there and no session runs, `db-setup` and `reset-db` do nothing. They print one
line:

```text
DEV_SESSION_STOPPED: <command> did nothing: this checkout's developer session is stopped (your sign-in is kept). For your branch: ./dev.sh start --developer=<door>, then ./dev.sh <command>. For the local kit instead: ./dev.sh start, then ./dev.sh <command>
```

Two ways to continue:

1. For your branch: `./dev.sh start --developer=<door>`, then the command again.
2. For the local kit: `./dev.sh start`, then the command again.

A start in either mode removes the file. `./dev.sh signout` keeps it. `./dev.sh stop <service>` (one
service) does not write it.

---

## 6. Table Changes

### 6.1 Steps

1. Edit the files in `src/schemas/`. Each table is one file: `src/schemas/app_<name>.json`.
2. Run `./dev.sh start --developer=<door>`, or `./dev.sh restart`, or `./dev.sh db-setup` now.
3. `dev.sh` compares the schema hash with the hash of your branch. When they differ, it sends the
   schema to the cockpit. The cockpit applies it. No build runs.
4. Run your tests. The CI gate runs again when you open a pull request.

Limits from the cockpit: only `app_` tables, at most 64 tables, and at most 200 fields a table.
A table name matches `app_[a-z0-9_]{1,60}`. A field name matches `[A-Za-z][A-Za-z0-9_]{0,63}`.

### 6.2 What the apply does to your branch

The apply is destructive in your branch. Your branch holds test data.

| Change | Result in your branch |
|---|---|
| Table file removed | The table is dropped. |
| Column removed, or type changed | The table is recreated. Its rows in the branch are lost. |
| Type change of a list, a map, a struct or a decimal | Not applied. `DEV_SCHEMA_UNCHECKED_TYPES` lists the columns. |
| Another checkout of the app runs on the same branch | The start refuses with `DEV_SCHEMA_OTHER_CHECKOUT`. Run `./dev.sh stop` in the other checkout. |

A start never changes the schema under another checkout's active backend. Only `db-setup` can.

### 6.3 The schema gate (CI)

`ci/schema_compat.py` runs in CI on each pull request. It compares `src/schemas` with the base branch.
It does not run at `start`. A local apply has no gate.

**Allowed with no plan:**

| Change | Gate result |
|---|---|
| Add a table | Allowed. |
| Add a field that is not required, or that has a default | Allowed. |
| Add a field inside a struct | Allowed. |
| Change `default`, or an app key such as `write_roles` | Allowed. |

**Refused:**

| Change | Code | Can a plan cover it? |
|---|---|---|
| Remove a field, or rename it | `field_removed` | Yes. Use `change: remove_field`. |
| Remove a table | `table_removed` | Yes. Use `change: remove_table`. |
| A field becomes required and has no default | `required_tightened` | Yes. Use `change: tighten_field`. Backfill the old rows first. |
| Add a required field with no default to a current table | `required_added` | No. Add the field not required, or with a default. |
| Change the type of a field (also inside a list, a map or a struct) | `type_changed` | No. Add a new field, backfill it, and remove the old field later. |
| Change `primary_key` or `url_key` of a current table | `key_changed` | No. Make a new table. |
| A plan file is not well formed | `plan_invalid` | Fix the plan file. |
| A field migration file is not well formed or does not fit the table files, or a released one was changed or deleted | `migration_invalid` | Fix the file, or put the released file back. See section 6.7. |
| The old field leaves in the same change that adds its rename or conversion | `field_leaves_early` | Keep the field (`"retired": true`). Remove it in a later change. |

### 6.4 Rename in two steps

1. **Expand (earlier change):** add the new field. Release it.
2. **Contract (later change):** remove the old field with a plan. Set `replaced_by` to the new field.
   The new field must already exist on the base branch.

### 6.5 Plan file

Put the plan in `src/schemas/migrations/<id>.json`. One plan covers one change. Keep plan files in the
repo. They are the record of each change.

Every plan has these keys:

| Key | Required | Value |
|---|---|---|
| `table` | Yes | The table name, `app_<name>`. |
| `change` | Yes | `remove_field`, `remove_table` or `tighten_field`. |
| `field` | For `remove_field` and `tighten_field` | The field name. Not allowed with `remove_table`. |
| `replaced_by` | No | The field or table that took over. Not allowed with `tighten_field`. |
| `expand` | Yes | `{"release": "<release>"}` only. |
| `backfill` | Yes | Exactly one of `{"job": "<job name>"}` or `{"none": "<why no data moves>"}`. |
| `contract` | Yes | `{"release": "<release>"}` only. |
| `reason` | No | Free text, at most 200 characters. |

Any other key refuses the plan with `plan_invalid`.

Example for a rename of `qty` to `quantity`:

```json
{"table": "app_orders", "change": "remove_field", "field": "qty",
 "replaced_by": "quantity",
 "expand":   {"release": "1.4.0"},
 "backfill": {"job": "backfill_orders_quantity"},
 "contract": {"release": "1.6.0"}}
```

### 6.6 Run the gate locally

Run from the repo root. The base branch must exist locally.

```bash
python3 ci/schema_compat.py --base-ref origin/<base-branch>
```

| Output | Exit code | Description |
|---|---|---|
| `schema gate: OK (<n> tables)` | 0 | No problem. |
| One line per problem, each beginning with `schema gate: ` | 1 | Fix each line. |
| `schema gate: cannot check: <reason>` | 2 | The gate cannot compare. Exit 2 is never OK. |

Exit 2 with `this gate needs ajna-cloud 8.1.0 or later` means the Python in use has no SDK of that version.

After `OK`, the gate prints one `schema gate: note:` line for each rename or conversion that this
change adds. The note is the SDK's own sentence about prod (see section 6.7). A note is not a problem.

### 6.7 Field migrations (SDK 8.11.0 or later)

The SDK can rename, convert or retire a column and keep the data. A field migration is a file in the
same folder as the plans, `src/schemas/migrations/<id>.json`. The id (the file name) is 3 to 60 of
`a-z`, `0-9` and `-`.

```json
{"table": "app_orders", "change": "rename_field", "field": "qty", "to": "quantity"}
{"table": "app_orders", "change": "convert_field", "field": "weight_text", "to": "weight", "as": "number", "on_invalid": "stop"}
{"table": "app_orders", "change": "retire_field", "field": "old_note"}
```

The rules come from the SDK (`ajna_cloud.field_migrations`). The gate uses the SDK's own check:

- The old field stays in the table file with `"retired": true`.
- The new field of a rename or a conversion is in the table file. A rename keeps the type. A
  conversion gives the new field the type of `as`.
- A field with `"retired": true` needs a migration that names it.
- Do not remove the old field in the change that adds its rename or conversion. A running release
  still writes it. Remove it in a later change with a `remove_field` plan.
- Do not edit or delete a released migration file (a file on the base branch). Make a new one with
  a new id. The gate refuses a changed or deleted released file.

**Dev and prod.** A rename or a conversion needs `dbSetupBeforeDeploy` turned on in the app's dev
stack. The setting is off by default. Ask the platform maintainers to turn it on. When it is off,
SDK 8.12.0 or later refuses the rename or conversion in db-setup with the code
`DB_SETUP_MIGRATION_NEEDS_DB_FIRST`. Prod cannot run a rename or a conversion yet. The SDK says: "A
rename or convert works on the dev system only: prod cannot run it until the promote job runs
db-setup before the switch." Keep these files, and the code that reads their new fields, out of
what goes to `main`. A `retire_field` and the plans are not refused. `ibex diff` writes a retire
for you. It writes no rename while prod cannot run it.

---

## 7. Doctor

```bash
./dev.sh doctor --developer
```

Each line starts with `ok`, `WARN` or `FAIL`. The labels are:

| Label | Checks |
|---|---|
| `docker` | Docker daemon answers. Docker Compose v2 is present. |
| `ghcr` | The base image can be pulled. |
| `arch` | The base image has a build for this computer. |
| `port` | The default ports are free, or a developer session of this checkout uses them. |
| `tools` | Required command-line tools exist. |
| `opener` | A command opens the browser. Without one, `dev.sh` prints the address. |
| `sdk` | The base image's SDK is 8.3.0 or later. |
| `branch` | The SDK in the backend image has the developer branch tools. A WARN means the image is not built yet. |
| `.env` | No key is refused or ignored in the developer mode. |

The last line is `Result: ok`, or `Result: <n> FAIL line(s) above: fix them, then ./dev.sh doctor again`.
A FAIL gives exit code 1.

---

## 8. Error Codes and Fixes

Each code below is printed by the scripts. Some codes come from the cockpit relay. The relay code appears
in brackets after `Developer session (`.

### 8.1 Sign-in and session (cockpit relay)

| Code | Description | What to do |
|---|---|---|
| `grant_replayed` | The session was used from another place. The cockpit closed it. | Run `./dev.sh start --developer=<door>` again and sign in. |
| `session_expired` | The 24-hour session ended. | Run `./dev.sh start --developer=<door>` and sign in on the page. |
| `dev_sign_in_again` | The browser sign-in is too old for a new session. | Run the start. On the page, sign in again when it asks, then type the number. |
| `machine_not_approved` | This computer was removed from developer sessions. | Run the start and sign in. That adds the computer again. |
| `dev_signature_invalid` | The computer is not registered, or its key changed. | Run the start to pair the computer again. |
| `dev_request_stale` | The clock differs from the server by more than 30 seconds. | Set the computer clock. Run the start again. |
| `not_a_developer` | Your account has no developer role for the app. | Ask an admin of the organisation for the developer role. |
| `machine_limit` | You have the maximum number of computers for the app. | Remove an old computer in the portal (My account, then Computers). Or ask an admin of the organisation. |
| `dev_org_not_ready` | Local development is not on for the organisation. | An owner of the organisation asks the platform team to turn it on. |
| `dev_door_refused` | The door is not a developer door of the app. | Use `https://<developer organisation>.<app>.<zone>`. |
| `env_mismatch` | The app at the door is not the dev environment. | Use a dev door only. |
| `dev_notice_unavailable` | Developer access is not ready. The operator must configure mail. | Tell the platform operator. |
| `dev_relay_unavailable` | The deployed dev app cannot serve developers now. | Tell the platform operator. Try again later. |
| `dev_rate_limited`, `relay_proof_rate_limited` | Too many requests. | Wait a minute. The start retries on its own when the relay gives a wait time. |
| `match_wrong`, `pairing_unknown` | The pair step ended. The wrong number was typed too often, or the time is over. | Run the start again. |
| `DEV_PAIRING_TIMED_OUT` | No confirmation in 300 seconds. | Run the start again. |
| `Developer session: no answer from <door>` | The door did not answer. | Check your network. Check that the deployed dev app is up. Try again. |
| `DEV_CONSENT_URL_REFUSED` | The consent address is not the door's page. The page is not opened. | Tell the platform operator. |
| `DEV_COCKPIT_URL_CHANGED` (WARN) | The relay names another cockpit than the backend uses. | Run `./dev.sh stop`, then start again. |
| `DEV_COCKPIT_URL_MISMATCH` | The SDK refuses requests until the backend restarts. | Run `./dev.sh stop`, then start again. |
| `Developer session: the relay's answer for your stored session could not be used, so it is removed` | The stored session is not usable. It was removed. | Run `./dev.sh start --developer=<door>` and sign in. |

### 8.2 Data branch (cockpit relay and data service)

| Code | Description | What to do |
|---|---|---|
| `DEV_AREA_LIMIT` | The organisation has the maximum number of developer branches. | An admin removes an unused branch. Or work on the shared data: `./dev.sh start --developer=<door> --shared`. |
| `DEV_AREA_DEV_ONLY` | A developer branch exists only in the dev environment. The door is not in it. | Use the dev door. |
| `DEV_AREA_NOT_OPEN` | Your branch is not open. | Run the start again. If it stays, tell the platform operator. |
| `DEV_AREA_APP_NOT_ACTIVE` | The app is not active in the organisation, so it has no branches. | Ask an admin of the organisation. |
| `DEV_AREA_NOT_YOURS` | The cockpit named a branch that is not yours. Nothing was done. | Tell the platform operator. |
| `DEV_AREA_NOT_A_DEVELOPER` | Your account has no developer role for the app. | Ask an admin of the organisation. |
| `DEV_AREA_DROPPED` | Your branch was removed. | Run `./dev.sh restart`. It opens a new empty branch with the seed. |
| `DEV_AREA_DROPPING`, `DEV_AREA_DROP_IN_PROGRESS` | The branch is removed now, or its reset did not finish. | Wait a minute. Run `./dev.sh reset-db` again. |
| `dev_branch_unknown` | You have no branch yet. For `reset-db`, there is nothing to reset. | Run `./dev.sh start --developer=<door>`. |
| `dev_branch_unavailable` | The platform cannot serve branches now. | Tell the platform operator. Try again later. |
| `dev_schema_invalid` | The cockpit refused the files in `src/schemas`. | Correct the files. Run `./dev.sh db-setup`. |
| `dev_apply_in_progress`, `dev_schema_apply_failed` | The cockpit cannot finish the schema change now. | Wait a minute. Run `./dev.sh db-setup`. |
| `AS_ROLE_NOT_DEFINED` | The role is not in your branch's role menu. | Run `./dev.sh roles`. A new role in the code reaches the branch with `./dev.sh db-setup`. |
| `AS_ROLE_LOCAL_ONLY` | `--as` was used with the shared data. | Remove `--shared`, or remove `--as`. |
| `dev_request_malformed` | This `dev.sh` and the deployed dev app do not match. | Tell the platform operator. |
| `DEV_ANSWER_NOT_FOR_THIS_MODE` | The relay answer is not for the data mode you asked for. Nothing was kept. | Run the start again. |
| `DEV_ANSWER_NOT_DEVELOPER_PURPOSE` | A shared-mode answer does not carry `developer_purpose: true`, so it is not a developer token. Nothing was kept. | Tell the platform team: the cockpit's relay can be older than your `dev.sh`. Work in your branch until it is fixed. |
| `DEV_ANSWER_MALFORMED` | The relay answer is not in the expected form. Nothing was kept. | Run the start again. If it stays, tell the platform operator. |
| `DEV_REQUEST_TOO_LARGE` | The schema files are larger than the relay accepts. | Reduce the schema size. |
| `DEV_SCHEMA_OTHER_CHECKOUT` | Another checkout of the app runs on the same branch. | Run `./dev.sh stop` in the other checkout. |
| `DEV_SCHEMA_APPLY_NOT_COMPLETE` | The cockpit did not finish the apply in 20 tries. | Run `./dev.sh db-setup`. If it stays, tell the platform operator. |
| `DEV_SCHEMA_FILES_FAILED` | The SDK tool did not return the table set. The base image needs the SDK with developer branches. | Update `BASE_IMAGE` in `docker-compose.local.yml`. Run `./dev.sh build backend`. |
| `DEV_SCHEMA_FILES_REFUSED` | The SDK tool did not print its JSON line. Nothing was sent. | Update the base image. Run the start again. |
| `DEV_DB_SETUP_BRANCH_ONLY` | The session uses `--shared`. | Run `./dev.sh restart` without `--shared`. |
| `DEV_RESET_BRANCH_ONLY` | `reset-db` was used with `--shared`. | The organisation owner resets the shared data. |
| `DEV_RESET_NOT_CONFIRMED` | The answer was not `y`. Nothing changed. | Run `./dev.sh reset-db` and answer `y`, or use `--yes`. |
| `DEV_RESET_NOT_COMPLETE` | The cockpit did not finish the reset in 20 tries. | Run `./dev.sh reset-db` again. |
| `DEV_BRANCH_SEED_FAILED` | The seed did not finish. The branch can have no seed rows. | Read the error lines that the command prints. Run the start again. |
| `DEV_BRANCH_SEED_NOT_AVAILABLE` (WARN) | The SDK in the image has no seed step for branches. The branch is empty. | Update the base image to an SDK with developer branches. |
| `DEV_SCHEMA_UNCHECKED_TYPES` (WARN) | A type change of a list, struct or decimal column is not applied. | Read the listed columns. Use a new field. |
| `DEV_SCHEMA_HASH_DIFFERS` (WARN) | The cockpit schema hash differs from the SDK hash. Each start sends the schema again. | Tell the platform operator. The base image and the cockpit must use the same release. |
| `DEV_ROLES_FILE_MISSING` | `capabilities.generated.json` is not in the checkout. | Restore the file from the repo. |
| `DEV_ROLES_NONE` | The file names no starter role. | Tell the app team. |
| `DEV_MODE_DIFFERS` | Another checkout of the app runs with a different data mode on this computer. | Run `./dev.sh stop` in that checkout first. |
| `DEV_MODE_NOT_STORED` | No data mode is stored for the app in this organisation. | Run `./dev.sh start --developer=<door>`. |
| `DEV_MODE_FILE_REFUSED` | The stored mode file is not the file that `dev.sh` writes. | Remove the file. Run `./dev.sh start --developer=<door>`. |
| `DEV_MODE_REFUSED` | The data mode is not `branch` or `shared`. | Use `--shared` or no data flag. |

### 8.3 Start, stop and command errors

| Code | Description | What to do |
|---|---|---|
| `DEVELOPER_DOOR_REQUIRED` | `--developer` with no address. No door is committed. | Give the address of this app in YOUR organisation: `--developer=https://<your-organisation>.<app>.<zone>`. |
| `DEVELOPER_DOOR_FILE_STALE` | The checkout still has `.ajna/dev-door` of an older template. It is not read. | Delete it (`git rm .ajna/dev-door`). Give `--developer=<door>`. |
| `DEV_DOOR_REFUSED` | The door is not `https://<devorg>.<app>.<zone>` of this app (lower case, no port, no path). | Use the correct door. |
| `DEV_DOOR_ZONE_REFUSED` | The zone is not in `.ajna/dev-door-zones`. | Use a listed zone. The list is committed to the app repo. |
| `DEV_ENV_HAS_APP_IDENTITY` | `.env` sets a key that a developer computer must not hold. | Remove the line from `.env`. |
| `DEV_ENV_EXAMPLE_MISSING` | Neither `.env` nor `.env.example` exists. | Run `git checkout .env.example`. |
| `DEV_ENV_NOT_WRITTEN` | `dev.sh` cannot write `.env`. | Check the folder permissions. |
| `DEV_PORT_REFUSED` | No free port near the defaults, or the two port variables are equal. | Set `AJNA_DEV_PORT_BACKEND` and `AJNA_DEV_PORT_UI` to two different numbers. |
| `DEV_BASE_IMAGE_REFUSED` | `AJNA_DEV_BASE_IMAGE` is not an image reference. | Use `name[:tag][@sha256:digest]`. |
| `DEV_BASE_IMAGE` (WARN) | The backend builds on `AJNA_DEV_BASE_IMAGE`, not the compose base image. | Check that this is intended. |
| `DEV_SDK_TOO_OLD` | The base image has an SDK older than 8.3.0. | Update `BASE_IMAGE` in `docker-compose.local.yml`. Run `./dev.sh build backend`. |
| `DEV_BACKEND_EXITING` | The backend container exits at start. The last error lines follow. | Read the lines. Run `./dev.sh logs backend --errors`. |
| `DEV_BACKEND_NOT_FOUND` | No backend container is active. | Run `docker ps -a`, then `./dev.sh logs backend`. |
| `DEV_BACKEND_NOT_RUNNING` | The backend container is not in the state 'running'. | Run `./dev.sh logs backend`. |
| `DEV_BACKEND_NOT_HEALTHY` | The backend is not healthy after 300 seconds. | Run `./dev.sh logs backend --errors`. |
| `DEV_UI_MISSING` | The UI checkout is not present and cannot be cloned. | Check your GitHub access to the UI repo. |
| `The developer mode's ui needs the backend first` | `start --developer ui` ran with no active backend. | Run `./dev.sh start --developer=<door>` first. |
| `The developer mode starts backend and ui only` | Another service name was given. | Use `backend` or `ui`. |
| `DEV_KEY_NOT_MADE` | `openssl` cannot make the computer key. | Install or repair `openssl`. |
| `DEV_KEY_NOT_OWNER_ONLY` | The key or its folder is not owner-only. | Run `chmod 700 <folder>` and `chmod 600 <key>`. |
| `DEV_KEY_UNREADABLE` | The key is not a P-256 private key. | Move the file away. Run the start again. A new key needs a new sign-in. |
| `DEV_SESSION_ACTIVE` | `start` without `--developer` while a developer session runs. | Run `./dev.sh stop`. |
| `DEV_SESSION_STOPPED` | `db-setup` or `reset-db` after `./dev.sh stop`, with no session running. Nothing ran. | For your branch: `./dev.sh start --developer=<door>`, then the command again. For the local kit: `./dev.sh start`, then the command again. |
| `DEV_NOT_RUNNING` | `logs` found no container in this mode. | Run `./dev.sh start`, then `./dev.sh status`. |
| `DEV_STATUS_DOCKER` | `docker ps` failed. | Start Docker. Run `./dev.sh doctor`. |
| `DEV_LOGS_ARG` | `logs` received an unknown argument. | Use `./dev.sh logs [backend\|ui\|all] [-f] [--since 10m] [--tail N] [--errors]`. |
| `DEV_DOCTOR_ARG` | `doctor` received an unknown option. | Use `./dev.sh doctor` or `./dev.sh doctor --developer`. |
| `DEV_SIGNOUT_DOOR_DIFFERS` | `signout` received a door that differs from the active session. | Run `./dev.sh signout` with no door. Nothing changed. |
| `signout takes only --developer=<door>` | `signout` received another argument. | Use `./dev.sh signout` or `./dev.sh signout --developer=<door>`. |
| `Developer session: could not store the session` | The session folder is not writable. | Check the permissions of `${XDG_CONFIG_HOME:-$HOME/.config}/ajna/dev-session`. |

### 8.4 App name (`.ajna/app-name`)

| Code | Description | What to do |
|---|---|---|
| `APP_NAME_FILE_MISSING` | `.ajna/app-name` is not in the repo. | The app team adds the file. |
| `APP_NAME_FILE_INVALID` | The file must have exactly one value line. | The app team fixes the file. |
| `APP_NAME_NOT_SET` | The file still holds the template placeholder. | The app team writes the app id. |
| `APP_NAME_INVALID` | The id is not lower case letters, digits and `-`, at most 63 characters. | The app team fixes the id. |
| `APP_NAME_ENV_DIFFERS` | `.env` sets `APP_NAME`, and it differs from `.ajna/app-name`. | Remove the `APP_NAME` line from `.env`. |

### 8.5 Platform and kit codes

Developers do not use the kit. The developer mode refuses the kit with `DEV_MODE_EXCLUSIVE`. These codes
belong to platform staff. You see them only when you run a kit or platform command.

| Codes | Description |
|---|---|
| `IBEX_BASE_MISSING` | The folder of the platform checkouts is not set. Not needed for the developer mode. |
| `KIT_INSTANCE_MISSING`, `KIT_INSTANCE_SCRIPT_MISSING`, `KIT_CHECKOUT_MISSING`, `KIT_START_FAILED` | Kit set-up is absent or failed. |
| `KIT_UI_MODE_UNSET`, `KIT_UI_MODE_INVALID`, `KIT_UI_BUILD_MISSING` | The kit UI mode is not set or not valid. |
| `KIT_APP_NETWORK_MISSING`, `KIT_APP_NETWORK_NOT_THE_KITS` | The kit app network is absent or belongs to another stack. |
| `KIT_ENV_EXAMPLE_PLACEHOLDER` | `.env.example` has a placeholder value. |
| `KIT_FIRST_DEPLOY_DIRTY`, `KIT_FIRST_DEPLOY_FAILED`, `KIT_PROVISION_FAILED` | The first deploy on the kit failed or has uncommitted changes. |
| `KIT_PLATFORM_URL_NOT_HTTPS`, `KIT_CA_BUNDLE_MISSING`, `AJNA_PLATFORM_TLS_MISSING`, `REMOTE_PLATFORM_CA_NOT_DELIVERED` | TLS set-up for the kit or the remote platform is absent. |
| `DB_SETUP_IS_THE_RUNNERS` (message) | On the kit, the runner runs `db_setup`. Not an error for developers. |

### 8.6 Schema gate codes (CI)

| Code | Description | What to do |
|---|---|---|
| `field_removed` | A field was removed or renamed with no plan. | Add a `remove_field` plan, or do the rename in two steps. |
| `table_removed` | A table was removed with no plan. | Add a `remove_table` plan. |
| `required_tightened` | A field became required with no default. | Backfill the rows. Add a `tighten_field` plan. |
| `required_added` | A new required field with no default in a current table. | Add the field not required, or with a default. No plan covers this. |
| `type_changed` | A field type changed. | Add a new field, backfill it, and remove the old field later. No plan covers this. |
| `key_changed` | `primary_key` or `url_key` changed. | Make a new table. No plan covers this. |
| `plan_invalid` | A plan file is not well formed. | Fix the keys and values. See section 6.5. |
| `migration_invalid` | The SDK's check refuses a field migration, a retired field has no migration, or a released migration was changed or deleted. | Fix the file or the table file, or put the released file back. See section 6.7. |
| `field_leaves_early` | The old field leaves in the change that adds its rename or conversion. | Keep it with `"retired": true`. Remove it with a `remove_field` plan in a later change. |
| `cannot check` (exit 2) | The gate cannot compare the schemas. | Check the base ref, the files and the SDK version. |

---

## 9. FAQ

**Two developers work on the same app. Do they share data?**
No. Each developer has one branch for each app and organisation. Each developer has a separate session.
Both developers can use `--shared`. The shared data has no table changes from a developer. Tables change only with a deploy.

**I use a new computer. What do I do?**
Run `./dev.sh doctor --developer`, then `./dev.sh start --developer=<door>`. The key is made on the new computer.
Sign in on the page to add it. The README states a limit of 2 computers for each app. The code states only
"the maximum number". Remove an old computer in the portal (My account, then Computers) when you reach the limit.
The old computer keeps its session until it ends.

**I switch to another organisation. What do I do?**
Run `./dev.sh stop`. Then run `./dev.sh start --developer=https://<other-org>.<app>.<zone>`. Each organisation
has its own session and its own branch. A checkout holds one active session, so stop the first session before
you start the second. To end the first session, run `./dev.sh signout` before you switch.

**Why is there no local database?**
The developer mode runs only your backend and UI. It runs no kit and no local data service. The data lives in the
cloud dev environment. Developers have no AWS access. Every data call goes through the relay of the deployed dev app.

**Why does `db-setup` or `reset-db` say `DEV_SESSION_STOPPED`?**
The commands use your branch only while a session runs, because they need the running backend. After `./dev.sh stop`
they do nothing. Run `./dev.sh start --developer=<door>` first (or `./dev.sh start` for the local kit). See section 5.8.

**Does a schema change wait for a build?**
No. The cockpit applies the schema to your branch. The backend image does not change.

**Can I change tables in a `--shared` session?**
No. `--shared` sends no schema, and `db-setup` refuses with `DEV_DB_SETUP_BRANCH_ONLY`. A table change for the shared data needs a deploy.

**Can I set `COCKPIT_APP_CREDENTIAL` or a similar key in `.env`?**
No. The developer mode refuses app-identity keys, such as `COCKPIT_APP_CREDENTIAL`, with `DEV_ENV_HAS_APP_IDENTITY`. A developer computer holds no app identity.

---

## 10. Source Files

| File | Purpose |
|---|---|
| `dev.sh` | Command dispatch and the kit and platform paths. |
| `dev_session.sh` | Developer mode: door, start, stop, signout, status, refresher, overlay. |
| `dev_session_lib.sh` | Relay contract, signed requests, pairing, refusal lines. |
| `dev_branch.sh` | Data modes, schema apply, seed, `db-setup`, `reset-db`, `roles`. |
| `dev_dx.sh` | `status`, `logs`, `doctor` and the summary box. |
| `local_start.sh` | Backend container start and the SDK check. |
| `ci/schema_compat.py` | The schema gate. |
| `src/schemas/migrations/README.md` | Plan files. |
| `.ajna/app-name`, `.ajna/dev-door-zones` | App identity and the zones of a door. No door is committed. |
