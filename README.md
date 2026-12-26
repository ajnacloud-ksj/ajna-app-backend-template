# {{app-name}} — Backend

Python Lambda backend (FastAPI shim for local dev) for the **{{app-name}}** app on the
Ajna platform. Data is stored in IbexDB via the `ajna-cloud-sdk`. People sign in at the
platform portal (see "Sign-in" below).

The local stack runs the **real Lambda handler** (`src/app.py`) wrapped by a FastAPI
hot-reload server, plus the UI, both in Docker.

---

## Prerequisites

- **Docker Desktop** (or OrbStack) running.
- **ajna-cloud-sdk** cloned (the local stack installs it editable):
  ```bash
  git clone git@github.com:ajnacloud-ksj/ajna-cloud-sdk.git ~/ajna/ibex/ajna-cloud-sdk
  ```
  `dev.sh` auto-detects it at `~/ajna/ibex/ajna-cloud-sdk` or `../ajna-cloud-sdk`
  (override with `AJNA_SDK_PATH`).
- The **UI repo** cloned as a sibling directory:
  ```bash
  git clone git@github.com:{{github-org}}/{{app-name}}-ui.git ../{{app-name}}-ui
  ```

Expected layout:
```
parent/
├── {{app-name}}-backend/   ← this repo (run dev.sh from here)
├── {{app-name}}-ui/        ← UI (sibling)
└── ../ajna-cloud-sdk    or  ~/ajna/ibex/ajna-cloud-sdk
```

---

## Quick start

```bash
# 1. From this directory:
cp .env.example .env
#    Edit .env and set the Cognito pool values for your app (token verification only).
#    There is NO IbexDB key: the SDK (ajna-cloud 4.x) is token only (see "Data access: token
#    only" below).

# 2. Start the full stack (backend + UI, hot-reload):
./dev.sh start
```

`dev.sh` picks the first free ports (defaults backend `8000`, UI `5173`), prints them,
and on first start runs the database setup automatically:

```
Backend  →  http://localhost:8000
UI       →  http://localhost:5173
API docs →  http://localhost:8000/docs
```

### Sign-in

People sign in at the platform sign-in host; the app carries no sign-in code and never sees a
password. Local dev: the Keycloak kit (coming in the next template PR). Until then, use a dev
session from the deployed dev app.

The app serves the SDK's `/v1/auth/*` map (`me`, logout, config, the org-door sign-in) and the
person's own `/v1/me/*` routes (`make_me_routes`). `tests/test_no_sign_in_code.py` fails if a
sign-in route comes back.

### Access: capabilities

Access comes from the person's membership record in the data service, never from a role name,
a group or the token. Code asks for a **capability**:

| Route | Capability |
|-------|------------|
| Any read of the tenant's data (the Router's default for every route that is not public) | `scope.read` |
| Write an item (`/v1/items`, the example) | `app.items.write` (the app's own) |
| Change field config or the tenant record; db setup and health | `settings.write` |
| Export / import | `data.export` / `data.import` |
| Audit log | `audit.read` |
| Reset or clean the database | `scope.delete` |
| `/v1/auth/me`, `/v1/me/*` | a session only |

Base roles: viewer `{scope.read}` < member `+{data.write}` < admin `+{members.*, settings.write,
audit.read, data.export, data.import, roles.define}` < owner `+{owners.manage, scope.delete}`.
An admin or owner holds every app capability.

To add an app capability: gate the handler with `@require("app.<name>")` (or check
`can(context, event, "app.<name>")` inside it), give it a label in `src/capabilities.py`, then run
`python -m ajna_cloud.capability_gen src --table-prefix app_ --schemas src/schemas --out capabilities.generated.json` and commit the file.
CI runs the generator with `--check`. Members, invites and roles are managed in the cockpit and
the org portal, never in the app. The contract: `docs/ROLES_MIGRATION.md` in ajna-cloud-sdk.

### Commands

```bash
./dev.sh setup               # first-time guided setup (.env files, SDK check)
./dev.sh doctor [--developer]  # checks before a start: Docker, ghcr, arch, ports, opener, .env keys, SDK
./dev.sh status              # mode, URLs, the health of each container, SDK (exit 1 when not healthy)
./dev.sh logs [backend|ui|all] [-f] [--since 10m] [--tail N] [--errors]
                             # one merged stream: the last 200 lines; -f follows;
                             # --errors keeps error lines and whole tracebacks (paste them in a bug report)
./dev.sh restart backend     # rebuild + restart one service
./dev.sh stop                # stop everything
./dev.sh db-setup            # (re)create tables — idempotent
```

---

## Do I need AWS credentials?

**No — not for normal local development.** Token verification and all data CRUD work with
**no AWS credentials**:

- **Token verification** fetches Cognito's public JWKS over HTTPS and verifies locally.
- **Data CRUD** goes to IbexDB over HTTPS with a short session token per actor, never a key
  (see "Data access: token only" below).

No app feature needs AWS credentials: members and invites are managed in the cockpit, not in
the app.

---

## Choosing a tenant

A request's tenant is the UI's selector, the `X-Tenant-ID` header, and nothing else (never the
token, a group or a default). No header is 400 `TENANT_REQUIRED`. The data service's person swap
proves that the person is a member of that tenant (403 `NOT_A_MEMBER` when not). In a handler, read
the tenant with `request_tenant(context)` (`from ajna_cloud.request_tenant import request_tenant`).

The app does not create tenants: `POST /v1/admin/tenants` returns 410. Add a customer in the
cockpit (Organizations -> add org to app). The cockpit creates the org and the tenant, then
provisions this app. The deploy-time db-setup creates the tables of every org.

---

## Data access: token only

The SDK (ajna-cloud 4.x) sends no IbexDB key. Each data call carries a short session token for
ONE actor, issued by the data service against the app's AWS workload proof:

| Actor | Who | Where in this repo |
|-------|-----|--------------------|
| A person | the signed-in user (their capabilities apply) | every route |
| The deploy actor | the backend build: db-setup (tables) | `make_database_admin_handlers` in `src/app.py` |
| `app-seed` (job) | db-setup's seed, a one-shot job after each deploy and each org added | `src/seed.py` |
| `app-jobs` (job) | scheduled jobs | `src/handlers/housekeeping.py` (the example to replace) |
| `app-events` (event) | webhook receivers: append-only on `app_webhook_inbox` | none yet (`ajna_cloud.webhook_inbox`) |

Service users are declared in `ajna.manifest.json` (repo root, shipped in the image). The cockpit
registers the version at the deployed commit; the data service enforces only that version. A
service user gets ONLY the tables listed for it. When you add a job or a seed step, add its
tables to its user in the manifest. `tests/test_manifest.py` checks the manifest with the SDK's
own validator. The manifest says `"app": "{{app-name}}"` in the template: the cockpit's repo seed
replaces it with the app's name, and the template's own tests render a temporary copy
(`tests/conftest.py`).

Per-app data area (`AJNA_DATA_AREA=per-app`): the app's tables live in its own namespace.

**Local dev:** the local IbexDB stack cannot issue a token to a laptop yet (it needs the app's
AWS role), so data calls from `./dev.sh start` are refused (`AUTH_PROOF_UNAVAILABLE` or
`AUTH_ACTOR_REQUIRED`). Test data behaviour with the unit tests, and end to end on the deployed
dev app.

---

## Project structure

```
src/
├── app.py                  # Lambda entry point + route table
├── capabilities.py         # EXAMPLE app capability label + starter role (the menu's hand-written part)
├── seed.py                 # db-setup's seed (runs as the app-seed job)
├── config/
│   ├── app_prefix.py       # APP_PREFIX, the app's name (from the cockpit's app record)
│   ├── service_users.py    # service user names declared in ajna.manifest.json
│   ├── settings.py         # App-specific config (env-driven)
│   └── tables.py           # Single source of truth for IbexDB table names
├── lib/
│   ├── logger.py           # Structured logging helper
│   └── sanitize.py         # Input sanitisation helpers
├── handlers/
│   ├── health.py           # /health, /ready, /status
│   ├── auth.py             # the SDK's /v1/auth/* and /v1/me/* maps
│   ├── admin.py            # the request tenant's own record (read / update)
│   ├── housekeeping.py     # EXAMPLE @scheduled job (webhook inbox retention)
│   ├── audit.py            # changelog + record history
│   ├── field_config.py     # per-tenant custom fields
│   ├── storage.py          # S3 upload/download presigned URLs
│   ├── items.py            # EXAMPLE rich entity — CRUD + rich query, gated on app.items.write
│   ├── exports.py          # CSV/Excel export registry
│   └── imports.py          # CSV/Excel import registry
└── schemas/
    ├── items.json          # EXAMPLE entity schema — copy & rename for your domain
    ├── tenant_config.json
    ├── tenant_field_config.json
    └── webhook_inbox.json  # append-only webhook deliveries (event user)
tests/
capabilities.generated.json # GENERATED capability menu (capability_gen; CI checks it)
Dockerfile                  # Production ARM64 Lambda image
Dockerfile.local            # Local dev with hot-reload
docker-compose.local.yml    # Local stack (backend + sibling UI)
dev.sh                      # Start/stop/logs helper
```

`items` is the worked example of a "rich" domain entity: schema-validated CRUD (via the
SDK CRUD factory), a dedicated rich query endpoint (`POST /v1/items/query`), and
CSV/Excel export/import. Copy `items` to add your own entities — see the workspace
README one level up for the full add-an-entity cycle.

---

## Developer mode: the app here, the platform in cloud dev

```bash
./dev.sh start --developer=https://<your-organisation>.<app>.<zone>
./dev.sh start --developer=<address> --shared               # the shared dev data, not your branch
./dev.sh start --developer=<address> --as=<role>            # your branch, seen as a role
./dev.sh db-setup | reset-db | roles                        # your branch's schema, reset, role list
```

This mode starts only the backend and the UI of this app. The cockpit, the sign-in and the data
service stay in cloud dev. You need Docker and a browser. You need no AWS access, no kit and no
platform checkout. `dev_session.sh`, `dev_session_lib.sh` and `dev_branch.sh` have the details.
For the full developer guide, read [docs/DEVELOPER_GUIDE.md](docs/DEVELOPER_GUIDE.md).

- **The door.** It is the address of this app in YOUR organisation: the address you open this
  app at in your browser. No door is committed: `--developer` with no address is refused
  (`DEVELOPER_DOOR_REQUIRED`). The zone must be in `.ajna/dev-door-zones` (a committed
  file of the app). No setting changes that list. The `ibex` CLI uses the same address:
  `ibex login --door <address>`, then `ibex dev start --developer`.
- **First start on a computer.** `dev.sh` makes a key for this computer
  (`~/.config/ajna/dev-session/machine.pem`, owner-only). Your sign-in adds the computer. You can
  have 2 computers for an app. To remove an old one, use the portal (My account → Computers), or
  ask an admin of the organisation. An owner or admin of the organisation adds developers in the
  portal (Developers page): no other approval is necessary.
- **Windows: WSL 2 only.** Run `dev.sh` in a WSL 2 shell. The scripts are bash, so native
  Windows is not supported.
- **The first start.** `dev.sh` shows a match number and opens the sign-in page. Type the number
  on the page; never type a number that someone sent you. Then `dev.sh` gets a data session token
  and gives it to the backend container. A background loop gets a new token every 4 minutes. The
  private key and the sealed session stay on this machine, outside every container.
- **Stop keeps your sign-in.** `./dev.sh stop` stops the containers and the token loop. The
  sealed session stays on this machine. The next `./dev.sh start --developer=<address>` in the session's
  life needs no sign-in. `./dev.sh restart` keeps the session too.
- **Sign out.** `./dev.sh signout` ends the session at the cockpit and removes it from this
  machine. The next start signs in again. If the stored session has ended or the cockpit refuses
  it, the start prints one line and opens the sign-in page.
- **Your data branch.** A start works in your own branch of the cloud dev data. Only you work in
  it. The cockpit opens it at your first start. There is one branch for each developer, app and
  organisation. It starts empty, then the app's seed fills it one time.
- **The schema.** At each start `dev.sh` compares the hash of `src/schemas` with the hash on the
  branch. When they differ, the cockpit applies the schema files to your branch. No build runs.
  A table with no schema file is dropped. A removed column or a changed type recreates that
  table, and its rows in the branch are lost. `./dev.sh db-setup` sends the schema at once.
- **Reset.** `./dev.sh reset-db` empties your own branch. Then the schema and the seed go in
  again. It asks first; `--yes` answers for a script. It never touches the shared dev data.
- **After a stop.** `db-setup` and `reset-db` work on your branch only while the session runs.
  After `./dev.sh stop` they do nothing and say `DEV_SESSION_STOPPED`. Start again first:
  `./dev.sh start --developer=<address>` for your branch, or `./dev.sh start` for the local kit.
- **Shared dev data.** `./dev.sh start --developer=<address> --shared` works on the shared dev data with
  the developer role. No schema is sent, and no seed runs.
- **See the app as a role.** `./dev.sh roles` lists the roles of the app. `./dev.sh start
  --developer=<address> --as=<role>` shows your branch as that role. It never gives more than your own
  rights, and it works in your branch only.
- **What a branch has.** Rows, table descriptions and files. Jobs, notifications, connections,
  roles, exports and the audit log are not in a branch: use `--shared` for a screen that needs
  one of them.
- **The local page.** Its address is `http://<your-organisation>.<app>-<16 hex>.localhost:<port>`. The hex
  part is new at each start. `dev.sh` prints the address and opens it.
- **Limits.** The mode publishes on `127.0.0.1` only. It does not go with `--platform` or
  `--local`. Scheduled jobs and webhooks are not available: test them on the deployed dev app. A second checkout of the same app gets the next free ports; `dev.sh` prints
  them. You can set them: `AJNA_DEV_PORT_BACKEND`, `AJNA_DEV_PORT_UI`.

---

## Template parity: one way to start every app

Every app starts locally the same way. These files are the template's, unchanged:
`dev.sh`, `dev_platform.sh`, `dev_session.sh`, `dev_session_lib.sh`, `dev_branch.sh`, `dev_door.sh`, `local_start.sh`,
`local_kit_key.sh`,
`local_dev_session.sh`, `local_dev.py`,
`docker-compose.local.yml` and `ci/schema_compat.py` (the schema gate). The compose's
`BASE_IMAGE` line is the one exception: it is the
app's SDK pin. `ci/template_parity.py` checks it, and it fails naming the app and the file.

- **Your own local settings** go in `local_dev_hooks.py`: `DISPLAY_NAME` (the dev server's title)
  and `extend(app)` (app-only local routes, for example a static mount). `local_dev.py` imports
  it; do not edit `local_dev.py`.
- **`.gitignore`** must contain every line of the template's required block
  (`# >>> ajna required (template parity) >>>`). Add your own lines anywhere else.
- **The pin.** `.ajna/template-ref` is one line: the full template commit the app was born from
  or last moved to. The seed writes it when it creates an app. The check fetches that commit (this
  repo is public: no credentials).
- **The latest release.** A release is a `vX.Y.Z` tag that `.github/workflows/release-tag.yml`
  makes when a promotion merges to `main`. `--latest fail` refuses a pin that is not the latest
  release's commit: run it on the app's promotion PR into `main`, so no app releases on an old
  template. `--latest warn` prints the same finding as a named WARNING line and keeps the exit
  code: run it on develop, so a new template release never breaks every app's daily CI at once.
- **Moving from release N to N+1** is one PR in the app: copy N+1's files and write N+1's commit
  into `.ajna/template-ref`.
- **Report mode** (`--template <path|commit>`) compares with a given template and reads no pin.

```bash
python3 ci/template_parity.py --latest warn               # develop: parity + a lag warning
python3 ci/template_parity.py --latest fail               # promotion: parity + the latest pin
python3 ci/template_parity.py --template <path|commit>    # report against a given template
```

## Settings and secrets

One door for each, in every app (the keys plan of 2026-12-25):

- **A secret** (an API key, a client secret, a webhook secret) comes only from the SDK, where it
  is used. A library that wants a key gets it passed in, never through the environment. A
  missing secret stops only that feature, in plain words:

  ```python
  from ajna_cloud import get_secret
  from ajna_cloud.http import respond

  key = get_secret("GOOGLE_API_KEY")
  if not key:
      return respond(503, {"error": "Drawing recognition is not set up: GOOGLE_API_KEY is missing"})
  client = genai.Client(api_key=key)
  ```

  The name is the same everywhere; the value differs by where the app runs (the cockpit keeps
  it for each environment).
- **A setting** is a field with a default in `src/config/settings.py`, read as
  `settings.config.<field>` (`from src.config.settings import settings`).
- **Never** in `src/`: `os.environ` or `os.getenv` outside `src/config/settings.py`; `dotenv`;
  Secrets Manager or parameter store reads of your own. **Never** in the repository: a `.env`
  file, a key file, a key in the code. (`.env` is `./dev.sh`'s, for the local start; the app's
  code never reads it.)
- **A library that reads only its environment** (LangSmith's tracing switches, for example): each
  name it needs goes in `ci/keys_check.allow`, one `NAME  # the library, and why` per line. Only
  a write of a listed name is allowed; a key is never on the list.

**The check.** `ci/keys_check.py` runs in `ci/test.sh` on every pull request, against the pull
request's base branch (Python is read as Python, not as text). It refuses only what the change
adds; older findings are counted, not refused. Each refusal names the file and the line and
shows the correct line of code; a key's value is never printed. Exit 0: OK; 1: refused; 2: it
cannot check (never OK).

```bash
python3 ci/keys_check.py --base-ref origin/develop   # what your pull request gets
python3 ci/keys_check.py --all                       # every finding, the old ones too
```

## Environment variables

| Variable | Purpose |
|----------|---------|
| `IBEX_API_URL` | IbexDB cluster URL |
| `TENANT_ID` | The host's own tenant, for its shared system client only (a request's tenant is `X-Tenant-ID`) |
| `DB_NAMESPACE` | IbexDB namespace (`default`); in per-app mode the SDK uses the app namespace instead |
| `AJNA_DATA_AREA` | `per-app` — tenant data in `{tenant}_{app namespace}` (the default for new apps, same as the deployed app) |
| `APP_NAME` | Not in `.env`. The app's registry id (the cockpit app name; gives the per-app namespace) is the one value line of `.ajna/app-name`; `dev.sh` passes it to the containers |
| `AUTH_MODE` | `cognito` |
| `COGNITO_USER_POOL_ID` / `COGNITO_CLIENT_ID` / `COGNITO_REGION` | Cognito pool (session token verification) |
| `APP_PREFIX` | `{{app-name}}` — the app's name, from the cockpit's app record |
| `IBEX_AUDIT_ENABLED` | audit logging |

> **Never commit `.env`.** `.env.example` holds non-secret placeholders only.

---

## Deploying

Push to `main` (prod) or `develop` (dev) — GitHub Actions builds the ARM64 Docker image,
pushes to ECR, and updates the Lambda. Configure the repo's environment **Variables**
(`AWS_REGION`, `LAMBDA_FUNCTION_NAME`, `LAMBDA_ROLE_ARN`, `COGNITO_*`, `S3_PATH`, etc.)
and bump `sdk-version` in `.github/workflows/deploy-backend.yml` to upgrade the SDK.

---

## Troubleshooting

- **Port already in use** — `dev.sh` auto-shifts to the next free port; check the printed URLs.
- **SDK not found** — clone it (see Prerequisites) or set `AJNA_SDK_PATH`.
- **401 on data calls** — the call has no session; see "Sign-in" above.
- **403 `forbidden` with a `capability`** — the person's role lacks that capability; an org admin
  changes the role in the org portal. **403 `reauth`** — an admin action needs a sign-in within
  the last hour.
- **CORS errors** — leave `CORS_ALLOWED_ORIGINS` unset locally; the SDK reflects the UI origin.
