#!/usr/bin/env bash
# dev.sh — Local development helper for an Ajna app (GENERIC: derives the app name from the folder)
#
# Run from inside {app}-backend/ (this repo):
#   ./dev.sh setup                  — first-time setup (copy .env, check SDK + UI repo)
#   ./dev.sh start   [backend|ui]   — build & start (all services or one)
#   ./dev.sh stop    [backend|ui]   — stop (all or one); developer mode keeps your sign-in
#   ./dev.sh signout [--developer=<door>] — developer mode: end the session (the next start signs in)
#   ./dev.sh start --developer [--shared | --as=<role>] — your own data branch (default), the shared
#                                     dev data, or your branch seen as a role (./dev.sh roles)
#   ./dev.sh restart [backend|ui]   — stop + start
#   ./dev.sh logs    [backend|ui|all] [-f] [--since 10m] [--tail N] [--errors]
#   ./dev.sh status                 — mode, URLs, health of each service, SDK
#   ./dev.sh doctor  [--developer]  — the checks before a start (Docker, ghcr, ports, .env, SDK)
#   ./dev.sh build   [backend|ui]   — rebuild image(s) without starting

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# The app name: PROJECT_NAME if set, else the git remote's repo name, else the folder name
# (strips -backend). The remote works from a worktree too (.claude/worktrees/<name>), where the
# folder name is not the app's.
_remote_repo="$(git -C "$SCRIPT_DIR" remote get-url origin 2>/dev/null | sed -E 's#.*/##; s#\.git$##' || true)"
PROJECT_NAME="${PROJECT_NAME:-$(basename "${_remote_repo:-$SCRIPT_DIR}" | sed 's/-backend$//')}"
COMPOSE_FILE="$SCRIPT_DIR/docker-compose.local.yml"
# Marker that db-setup has run. Survives 'stop' so setup runs once,
# not on every restart. Removed by 'reset-db' to force a fresh setup.
SETUP_MARKER="$SCRIPT_DIR/.db_setup_done"
# On the kit path (the local data service) dev.sh runs NO db-setup: the kit's runner runs db_setup
# after the cockpit installs the app (./dev.sh deploy). A db-setup from here came before the install
# and always failed (13f: AUTH_NOT_INSTALLED). The one line both `start` and `db-setup` print:
DB_SETUP_RUNNERS_LINE="DB_SETUP_IS_THE_RUNNERS: on the kit, the kit's runner runs db_setup after the cockpit installs the app (./dev.sh deploy); dev.sh runs no db-setup"
# .env lives alongside dev.sh inside {app}-backend/
BACKEND_ENV="$SCRIPT_DIR/.env"
BACKEND_ENV_EXAMPLE="$SCRIPT_DIR/.env.example"
# The app's registry id: ONE committed file (never .env, which is untracked and goes stale).
APP_NAME_FILE="$SCRIPT_DIR/.ajna/app-name"
# status, logs, doctor and the summary box (dev_dx.sh): its own file, see there.
# shellcheck source=dev_dx.sh
. "$SCRIPT_DIR/dev_dx.sh"
# The remote-platform mode (AJNA_PLATFORM_HOST): its own file, see there.
# shellcheck source=dev_platform.sh
. "$SCRIPT_DIR/dev_platform.sh"
# The developer mode (./dev.sh start --developer=<door>): its own file, see there.
# shellcheck source=dev_session.sh
. "$SCRIPT_DIR/dev_session.sh"
# UI repo is expected as a sibling directory
# Override UI_DIR to use another checkout (for example a worktree of the UI repo).
UI_DIR="${UI_DIR:-$SCRIPT_DIR/../${PROJECT_NAME}-ui}"
# Derived from the app name (PROJECT_NAME strips -backend) → the "{app}-plugins" convention,
# so this stays generic across apps (no hard-coded app name). Override PLUGINS_DIR to relocate.
PLUGINS_DIR="${PLUGINS_DIR:-$SCRIPT_DIR/../${PROJECT_NAME}-plugins}"
UI_ENV="$UI_DIR/.env"
UI_ENV_EXAMPLE="$UI_DIR/.env.example"

# ── The platform checkouts: IBEX_BASE (REQUIRED, no default) ─────────────────────
# IBEX_BASE is the folder that holds the platform repos (ajna-cloud-sdk, ajna-cloud-bricks,
# ibex-db-lambda, ...). It has no default: a missing one is refused by name (IBEX_BASE_MISSING)
# by every command that needs it (require_ibex_base). The kit's naming table is found ONLY at
# $IBEX_BASE/ajna-cloud-bricks/local/scripts/kit_instance.py.
IBEX_BASE="${IBEX_BASE:-}"
KIT_INSTANCE_PY="${IBEX_BASE:-}/ajna-cloud-bricks/local/scripts/kit_instance.py"

# SDK path resolution (checked in order):
#   1. AJNA_SDK_PATH env var (explicit override)
#   2. $IBEX_BASE/ajna-cloud-sdk   (standard team clone location)
#   3. ../ajna-cloud-sdk           (sibling directory of this repo)
if [ -z "${AJNA_SDK_PATH:-}" ]; then
  if [ -d "$IBEX_BASE/ajna-cloud-sdk" ]; then
    AJNA_SDK_PATH="$IBEX_BASE/ajna-cloud-sdk"
  elif [ -d "$SCRIPT_DIR/../ajna-cloud-sdk" ]; then
    AJNA_SDK_PATH="$(cd "$SCRIPT_DIR/../ajna-cloud-sdk" && pwd)"
  else
    AJNA_SDK_PATH="$IBEX_BASE/ajna-cloud-sdk"  # show this path in error message
  fi
fi

# ajna-cloud-bricks: REQUIRED and mounted for hot reload like the SDK, ONLY at
# $IBEX_BASE/ajna-cloud-bricks (no other path). The local adapters and the kit live there.
AJNA_BRICKS_PATH="$IBEX_BASE/ajna-cloud-bricks"

# IbexDB local stack path resolution:  env var override → derived path → empty.
# Defined as a function so it can be re-run after an auto-clone makes the repo appear.
# When present, IbexDB runs locally (MinIO + Iceberg + FastAPI) for zero-latency dev.
resolve_ibex_paths() {
  if [ -n "${IBEX_LAMBDA_PATH:-}" ]; then
    :  # explicit override — keep as set
  elif [ -d "$IBEX_BASE/ibex-db-lambda" ]; then
    IBEX_LAMBDA_PATH="$IBEX_BASE/ibex-db-lambda"
  else
    IBEX_LAMBDA_PATH=""
  fi
  IBEX_COMPOSE_FILE="${IBEX_LAMBDA_PATH}/docker-compose.local.yml"
  # The data service's URL (IBEX_DATA_URL) is the app's CELL's TLS door, from the kit's table
  # (kit_names): never a host port, never http.
}
resolve_ibex_paths

# ── Per-repo tracking branches ────────────────────────────────────────────────
# Override any of these via env vars before running dev.sh. Libraries (the SDK, the engine, the
# policy lib) are released from main. ibex-db-lambda is a deployed SERVICE: local runs develop,
# which is what the dev cells run (main is what prod runs).
SDK_BRANCH="${SDK_BRANCH:-main}"
BRICKS_BRANCH="${BRICKS_BRANCH:-main}"
IBEX_DB_BRANCH="${IBEX_DB_BRANCH:-develop}"
IBEX_POLICY_BRANCH="${IBEX_POLICY_BRANCH:-main}"
IBEX_QE_BRANCH="${IBEX_QE_BRANCH:-main}"
UI_BRANCH="${UI_BRANCH:-develop}"
PLUGINS_BRANCH="${PLUGINS_BRANCH:-main}"
SELF_BRANCH="${SELF_BRANCH:-develop}"

# Repos required for the local IbexDB stack — auto-cloned when missing.
# Each entry: "<local-path>|<git-remote>|<branch>". ibex-policy-lib and
# ibex-query-engine-lib are bind-mounted by ibex-db-lambda's compose file.
# Each path can be overridden (a worktree in place of a clone): IBEX_LAMBDA_PATH,
# IBEX_POLICY_PATH, IBEX_ENGINE_PATH. ibex-db-lambda's compose reads the last two.
IBEX_POLICY_PATH="${IBEX_POLICY_PATH:-$IBEX_BASE/ibex-policy-lib}"
IBEX_ENGINE_PATH="${IBEX_ENGINE_PATH:-$IBEX_BASE/ibex-query-engine-lib}"
export IBEX_POLICY_PATH IBEX_ENGINE_PATH
IBEX_REPOS=(
  "${IBEX_LAMBDA_PATH:-$IBEX_BASE/ibex-db-lambda}|git@github.com:ajnacloud-ksj/ibex-db-lambda.git|$IBEX_DB_BRANCH"
  "$IBEX_POLICY_PATH|git@github.com:ajnacloud-ksj/ibex-policy-lib.git|$IBEX_POLICY_BRANCH"
  "$IBEX_ENGINE_PATH|git@github.com:ajnacloud-ksj/ibex-query-engine-lib.git|$IBEX_QE_BRANCH"
)

# App repos needed regardless of DB mode — auto-cloned on every 'start':
#   SDK is bind-mounted into the backend (editable install); UI is its own service.
APP_REPOS=(
  "$AJNA_SDK_PATH|git@github.com:ajnacloud-ksj/ajna-cloud-sdk.git|$SDK_BRANCH"
  "$AJNA_BRICKS_PATH|git@github.com:ajnacloud-ksj/ajna-cloud-bricks.git|$BRICKS_BRANCH"
  "$UI_DIR|git@github.com:ajnacloud-ksj/${PROJECT_NAME}-ui.git|$UI_BRANCH"
  # Per-app tenant-plugins repo ({app}-plugins, SSH like the others — it is private, derived from PROJECT_NAME → generic).
  # Bind-mounted into the backend as /app/local-plugins for hot-reloaded local dev;
  # edit here → commit → CI publishes to /v1/plugins.
  "$PLUGINS_DIR|git@github.com:ajnacloud-ksj/${PROJECT_NAME}-plugins.git|$PLUGINS_BRANCH"
)

# Everything './dev.sh setup' clones, so a fresh machine bootstraps in one command.
SETUP_REPOS=(
  "${IBEX_REPOS[@]}"
  "${APP_REPOS[@]}"
)

# Repos that './dev.sh pull' / 'update' refresh — the setup set plus this repo itself.
PULL_REPOS=(
  "${SETUP_REPOS[@]}"
  "$SCRIPT_DIR|git@github.com:ajnacloud-ksj/${PROJECT_NAME}-backend.git|$SELF_BRANCH"
)

# Default preferred ports (will find next free one if taken)

# ── Colours ──────────────────────────────────────────────────────────────────
GREEN='\033[0;32m'; YELLOW='\033[1;33m'; RED='\033[0;31m'; CYAN='\033[0;36m'; NC='\033[0m'
info()    { echo -e "${GREEN}[dev]${NC} $*"; }
warn()    { echo -e "${YELLOW}[dev]${NC} $*"; }
error()   { echo -e "${RED}[dev]${NC} $*" >&2; }
section() { echo -e "\n${CYAN}── $* ──${NC}"; }

# ── Ports ─────────────────────────────────────────────────────────────────────
# The app's host ports are the kit's (kit_names: KIT_APP_PORT_BACKEND / KIT_APP_PORT_UI, one pair
# per app and kit instance). Nothing is probed or remembered: two apps, and two
# kit instances, never collide because the one table gives each its own.

# Free dev.sh's published ports from leftover/stale containers before bringing
# services up. After a crashed run or a wedged OrbStack/Docker daemon, an old
# container can keep a port reserved, so `docker compose up` fails with
# "Bind for :::8000 failed: port is already allocated". We remove our own and
# any *stale* (non-running) container holding the port (volumes/data untouched);
# a RUNNING container from another compose project is reported by name, not killed.
# Free the host ports of the services being started ("$1": backend | ui | empty = all) from
# STALE containers only. A running container of THIS compose project is left alone: compose
# recreates it itself, and removing it would stop a service nobody asked to restart (restart
# backend used to remove the running UI).
preflight_free_ports() {
  command -v docker &>/dev/null || return 0
  local only="${1:-}" pair nm pt cid cname cstate cproj
  for pair in "backend:$PORT_BACKEND" "UI:$PORT_UI"; do
    nm=${pair%%:*}; pt=${pair##*:}
    if [ -n "$only" ] && [ "$(printf '%s' "$nm" | tr '[:upper:]' '[:lower:]')" != "$only" ]; then
      continue
    fi
    for cid in $(docker ps -aq --filter "publish=${pt}" 2>/dev/null); do
      cname=$(docker inspect -f '{{.Name}}' "$cid" 2>/dev/null | sed 's#^/##')
      cstate=$(docker inspect -f '{{.State.Status}}' "$cid" 2>/dev/null)
      cproj=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}}' "$cid" 2>/dev/null)
      if [ "$cproj" = "$KIT_APP_PROJECT" ] && [ "$cstate" = "running" ]; then
        continue
      elif [ "$cstate" != "running" ]; then
        warn "Freeing port ${pt} (${nm}): removing ${cstate:-stale} container '${cname:-$cid}'"
        docker rm -f "$cid" &>/dev/null || true
      else
        warn "Port ${pt} (${nm}) is held by RUNNING container '${cname}' (compose project '${cproj:-none}')."
        warn "  → stop it:  docker stop ${cname}"
      fi
    done
  done
}

# ── Helpers ───────────────────────────────────────────────────────────────────
check_docker() {
  if ! command -v docker &>/dev/null; then
    error "Docker not found. Install Docker Desktop: https://docs.docker.com/get-docker/"
    exit 1
  fi
  # Liveness check via `docker ps` (lighter than `docker info`, which can hang for
  # minutes on a stalled OrbStack/Docker Desktop). Wrap it in a timeout WHEN one is
  # available — stock macOS has neither `timeout` nor `gtimeout` (they're GNU
  # coreutils), so we must NOT hard-depend on them: otherwise the check would
  # falsely report "daemon not responding" on every machine without coreutils.
  local _to=""
  if command -v timeout &>/dev/null; then _to="timeout 20"
  elif command -v gtimeout &>/dev/null; then _to="gtimeout 20"; fi
  if ! $_to docker ps &>/dev/null; then
    error "Docker daemon not responding. Start/restart OrbStack (or Docker Desktop) and retry."
    exit 1
  fi
  dx_require_compose || exit 1
}

# Log Docker into ghcr.io so the PRIVATE ajna-lambda-base image can be pulled for the
# local build. The base is pushed to both ECR (deploy) and ghcr.io (local-dev,
# GitHub-token auth); docker-compose.local.yml pulls the ghcr mirror (build.target: dev). Idempotent + best-effort:
# if you can already pull (already logged in), it does nothing. Image ref is read from
# the compose BASE_IMAGE arg so this stays correct across tag bumps (and no-ops if you move off ghcr).
ensure_ghcr_login() {
  local img
  img="$(awk '/BASE_IMAGE:[[:space:]]*ghcr\.io/{print $2; exit}' "$SCRIPT_DIR/docker-compose.local.yml" 2>/dev/null)"
  [ -n "$img" ] || return 0                                   # local base isn't on ghcr → nothing to do
  docker manifest inspect "$img" &>/dev/null && return 0      # already pullable → already authed
  if command -v gh &>/dev/null; then
    local tok user
    tok="$(gh auth token 2>/dev/null || true)"
    user="$(gh api user --jq .login 2>/dev/null || true)"
    if [ -n "$tok" ] && [ -n "$user" ]; then
      docker logout ghcr.io &>/dev/null || true   # clear any stale entry so the fresh token saves cleanly
      echo "$tok" | docker login ghcr.io -u "$user" --password-stdin &>/dev/null || true
      if docker manifest inspect "$img" &>/dev/null; then
        info "Authenticated to ghcr.io as $user (base image pull)"
        return 0
      fi
    fi
  fi
  warn "Cannot pull the private base image from ghcr.io: $img"
  warn "Log Docker into GHCR once (your GitHub token needs the 'read:packages' scope):"
  warn "  gh auth refresh -h github.com -s read:packages"
  warn "  gh auth token | docker login ghcr.io -u <your-github-username> --password-stdin"
}

# The keys of an env file whose value is still a placeholder: the whole value is {{...}} or <...>
# (quotes and spaces around it allowed). An empty value is not a placeholder; a comment is not a line.
env_placeholders() {
  sed -n -E "s/^[[:space:]]*([A-Za-z_][A-Za-z0-9_]*)=[[:space:]]*[\"']?[[:space:]]*(\{\{[^}]*\}\}|<[^>]*>)[[:space:]]*[\"']?[[:space:]]*\$/\1/p" "$1"
}

# A missing .env (backend and ../<app>-ui) is made from its .env.example.
# - The local kit (no --platform, not IBEX_MODE=remote): the kit gives the app's settings (runtime.env,
#   the ports, the keys), so a new machine's start goes on with the examples. An example value that is
#   still a placeholder would reach the app as if it were real: it is refused by name, BEFORE the copy
#   (so the next start checks it again). An existing .env is never replaced.
# - Remote (IBEX_MODE=remote or --platform): a person must give real values, so the start stops.
check_env() {
  local missing=0 kit=0 example key bad=0
  [ -z "${AJNA_PLATFORM_HOST:-}" ] && ibex_use_local && kit=1

  if [ "$kit" -eq 1 ]; then
    for example in "$BACKEND_ENV_EXAMPLE" "$UI_ENV_EXAMPLE"; do
      [ "$example" = "$BACKEND_ENV_EXAMPLE" ] && [ -f "$BACKEND_ENV" ] && continue
      [ "$example" = "$UI_ENV_EXAMPLE" ] && { [ -f "$UI_ENV" ] || [ ! -f "$UI_ENV_EXAMPLE" ]; } && continue
      for key in $(env_placeholders "$example"); do
        error "KIT_ENV_EXAMPLE_PLACEHOLDER: $key in $example (would become ${example%.example}): give it a value or leave it empty"
        bad=1
      done
    done
    [ "$bad" -eq 0 ] || exit 1
  fi

  if [ ! -f "$BACKEND_ENV" ]; then
    warn ".env not found — creating from .env.example ..."
    cp "$BACKEND_ENV_EXAMPLE" "$BACKEND_ENV"
    missing=1
  fi

  if [ ! -f "$UI_ENV" ]; then
    if [ -f "$UI_ENV_EXAMPLE" ]; then
      info "../${PROJECT_NAME}-ui/.env not found — creating from .env.example ..."
      cp "$UI_ENV_EXAMPLE" "$UI_ENV"
    else
      warn "../${PROJECT_NAME}-ui not found — UI service will be skipped."
      warn "Clone it: git clone git@github.com:ajnacloud-ksj/${PROJECT_NAME}-ui.git ../${PROJECT_NAME}-ui"
    fi
  fi

  if [ "$missing" -eq 1 ] && [ "$kit" -eq 0 ]; then
    error "Fix the above before starting. Run './dev.sh setup' for guided setup."
    exit 1
  fi
}

check_sdk() {
  if [ ! -d "$AJNA_SDK_PATH" ]; then
    warn "ajna-cloud-sdk not found at: $AJNA_SDK_PATH"
    warn "Clone it with:"
    warn "  git clone git@github.com:ajnacloud-ksj/ajna-cloud-sdk.git $AJNA_SDK_PATH"
    warn "Or set AJNA_SDK_PATH to your existing clone."
    warn "Continuing anyway — SDK will be installed from PyPI (no hot-reload for SDK changes)."
  else
    info "SDK found at: $AJNA_SDK_PATH"
  fi
}

# ── IbexDB local stack helpers ────────────────────────────────────────────────
# When ibex-db-lambda is cloned alongside (see IBEX_BASE), IbexDB runs locally
# (MinIO + Iceberg + FastAPI) so the backend talks to a zero-latency local DB
# instead of the remote dev cluster. Falls back to remote when not present.
ibex_available() {
  [ -n "$IBEX_LAMBDA_PATH" ] && [ -f "$IBEX_COMPOSE_FILE" ]
}

# Run docker compose against the app's data CELL, as the kit before #309 starts it (ibex-db-lambda
# #591): its project and compose files come from the one table, kit_cell_pre309.
dc_ibex() {
  docker compose -p "$KIT_APP_CELL_PROJECT" "${KIT_APP_CELL_COMPOSE_FILES[@]}" "$@"
}

# Decide whether to use the local IbexDB stack. Honors IBEX_MODE (auto|local|remote):
#   remote → never use local (always the remote IBEX_API_URL from .env)
#   local  → force local (auto-clone the stack if missing)
#   auto   → use/auto-clone local (default); falls back to remote if clone fails
ibex_use_local() {
  [ "${IBEX_MODE:-auto}" != "remote" ]
}

# Clone one or more "<path>|<remote>|<branch>" repo entries that aren't present yet.
# Quiet about repos already cloned. Returns the number cloned via $_CLONED.
clone_repos() {
  migrate_ibex_policy_dir
  _CLONED=0
  local entry repo_path remote branch name
  for entry in "$@"; do
    IFS='|' read -r repo_path remote branch <<< "$entry"
    name="$(basename "$repo_path")"
    if [ -e "$repo_path/.git" ]; then
      continue
    fi
    info "Cloning $name ($branch) from $remote ..."
    mkdir -p "$(dirname "$repo_path")"
    # Clone the target branch; fall back to the default branch if it doesn't exist.
    # Only a missing branch falls back to the default branch; an access error is
    # printed, not hidden, so a new machine sees WHY a repo did not clone.
    if git clone -b "$branch" "$remote" "$repo_path" \
       || { warn "Branch $branch not cloneable — trying the default branch"; git clone "$remote" "$repo_path"; }; then
      _CLONED=$((_CLONED + 1))
    else
      warn "Could not clone $remote — check your SSH key / GitHub access."
    fi
  done
}

# Generate the local file-mode binding shim from the per-app plugins repo's plugins.json.
# The repo is the single source of truth (plugins.json = hook→file); the SDK dev-loader reads
# bindings.dev.json, so we derive it here. Plugins bind under the LOCAL tenant (TENANT_ID) so
# they fire for the dev's own login, regardless of the manifest's production target tenant.
# bindings.dev.json is a generated, gitignored dev artifact — never committed to the plugins repo.
sync_local_plugins() {
  local manifest="$PLUGINS_DIR/plugins.json"
  if [ ! -f "$manifest" ]; then
    warn "No plugins.json in $PLUGINS_DIR — skipping plugin sync (is ${PROJECT_NAME}-plugins cloned?)"
    return
  fi
  # The plugins repo ignores the shim itself (the plugins template's required .gitignore block).
  # dev.sh never edits another repo's tracked files: an edited .gitignore made the plugins
  # checkout "uncommitted" and the kit deploy refused it.
  if ! grep -qxF 'bindings.dev.json' "$PLUGINS_DIR/.gitignore" 2>/dev/null; then
    error "${PROJECT_NAME}-plugins/.gitignore does not ignore bindings.dev.json: add the plugins template's required block (ajna-app-plugins-template .gitignore)"
    return 1
  fi
  python3 - "$manifest" "$PLUGINS_DIR/bindings.dev.json" "$SCRIPT_DIR/.env" "$PROJECT_NAME" <<'PY' && info "Synced local plugins from ${PROJECT_NAME}-plugins/plugins.json"
import json, os, re, sys
manifest, out, envfile, proj = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
tenant = proj.replace("-", "")  # default = app name w/o hyphens; TENANT_ID in .env overrides
if os.path.exists(envfile):
    for line in open(envfile):
        m = re.match(r"\s*TENANT_ID\s*=\s*(.+)", line)
        if m:
            tenant = m.group(1).strip().strip('"').strip("'"); break
data = json.load(open(manifest))
mapping = {p["hook"]: p["file"] for p in data.get("plugins", []) if p.get("hook") and p.get("file")}
json.dump({tenant: mapping}, open(out, "w"), indent=2)
print(f"  {len(mapping)} plugin(s) -> bindings.dev.json (tenant={tenant})")
PY
}

# ibex-policy was renamed ibex-policy-lib, and ibex-db-lambda's compose now mounts
# ../ibex-policy-lib (ibex-db-lambda a14901e). Machines set up before the rename have
# the clone at ibex-policy, so the stack failed with "/ibex-policy does not appear to
# be a Python project" — Docker had bind-mounted, and so created, an EMPTY
# ibex-policy-lib. Point the new name at the existing clone instead of re-cloning.
# Never moves or deletes a real checkout; only an empty directory is replaced.
migrate_ibex_policy_dir() {
  local old="$IBEX_BASE/ibex-policy" new="$IBEX_BASE/ibex-policy-lib"
  [ -e "$old/.git" ] || return 0                      # nothing to migrate from
  if [ -d "$new" ] && [ ! -L "$new" ] && [ -z "$(ls -A "$new" 2>/dev/null)" ]; then
    rmdir "$new"                                      # empty dir left by a bind mount
  fi
  [ -e "$new" ] || [ -L "$new" ] && return 0          # already a clone or a link
  ln -s ibex-policy "$new" && info "Linked ibex-policy-lib → ibex-policy (repo renamed; existing clone reused)"
}

# Auto-clone the IbexDB stack repos if missing, then re-resolve paths so the
# stack becomes usable within this same invocation.
ibex_clone_if_missing() {
  clone_repos "${IBEX_REPOS[@]}"
  [ "${_CLONED:-0}" -gt 0 ] && resolve_ibex_paths || true
}

#: The bucket step (minio-init) must finish within this; past it, the start is a FAIL.
INIT_WAIT_S="${INIT_WAIT_S:-120}"

ibex_start() {
  # Auto-clone the stack first so a fresh checkout "just works" (request: like SDK/UI).
  ibex_clone_if_missing
  if ! ibex_available; then
    error "IbexDB local stack unavailable (clone failed or repos missing: check SSH access to"
    error "  github.com:ajnacloud-ksj, or set IBEX_LAMBDA_PATH). To use the remote dev cluster"
    error "  on purpose, run with IBEX_MODE=remote."
    exit 1
  fi
  # Self-heal (general, not service-specific): the cell must NEVER publish a host port that the
  # app needs (PORT_BACKEND/PORT_UI). If any of the cell's containers (its kit prefix) squats on
  # one, evict it and let `up` recreate it on its own port. Runs BEFORE the "reuse if healthy"
  # shortcut, which would otherwise pin the stale mapping forever.
  local _p _squat=""
  for _p in "$PORT_BACKEND" "$PORT_UI"; do
    _squat="$_squat $(docker ps --format '{{.Names}} {{.Ports}}' 2>/dev/null \
      | awk -v pat=":${_p}->" -v pre="$KIT_APP_CELL_CONTAINER_PREFIX" \
          '$0 ~ pat && index($1, pre) == 1 {print $1}')"
  done
  _squat=$(echo $_squat | xargs 2>/dev/null)
  if [ -n "$_squat" ]; then
    warn "IbexDB container(s) on an app port: $_squat — evicting; the start below recreates them on their own ports ..."
    docker rm -f $_squat >/dev/null
  fi
  # Idempotent: if the stack is already healthy, reuse it as-is. Recreating the
  # fixed-name containers (container_name in the compose) would otherwise conflict.
  if curl -sf "$IBEX_CELL_LOCAL_URL/health" &>/dev/null; then
    info "IbexDB local stack already running at $IBEX_CELL_LOCAL_URL (reusing)"
    return
  fi
  # Clear any stale container of the cell (left by an interrupted run, or started outside its
  # compose project) so 'up' creates cleanly without a name conflict.
  local stale
  stale=$(docker ps -aq --filter "name=^${KIT_APP_CELL_CONTAINER_PREFIX}" 2>/dev/null || true)
  [ -n "$stale" ] && docker rm -f $stale >/dev/null 2>&1 || true
  info "Starting IbexDB local stack (MinIO + Iceberg + FastAPI) ..."
  dc_ibex up -d --build fastapi minio minio-init iceberg-rest
  # The bucket step is a one-shot: `up -d` does not report its exit code, and it now exits
  # non-zero when a bucket command fails (ibex-db-lambda #541). Read the REAL exit code of its
  # container once it has exited (`docker inspect`). Not `compose wait`: it answers 1 "no
  # containers" for a one-shot that has already exited, whatever its code. The data service's
  # health alone would pass a stack whose buckets were never made.
  local init_cid init_state="" init_code waited=0
  # The NEWEST container of the service: an older exited one-shot (an earlier run or restart)
  # can still be listed next to it.
  init_cid="$(dc_ibex ps -a -q minio-init)" \
    || { error "IbexDB local stack: could not list the bucket step (minio-init)"; exit 1; }
  [ -n "$init_cid" ] || { error "IbexDB local stack: no bucket step (minio-init) container after up"; exit 1; }
  init_cid="$(docker inspect -f '{{.Created}} {{.Id}}' $init_cid | sort | tail -1 | cut -d' ' -f2)"
  # Bounded: a container that never starts would block `docker wait` forever.
  while :; do
    init_state="$(docker inspect -f '{{.State.Status}}' "$init_cid")" \
      || { error "IbexDB local stack: could not read the bucket step's (minio-init) state"; exit 1; }
    case "$init_state" in
      exited) break ;;
      created|running|restarting) ;;
      *) error "IbexDB local stack: the bucket step (minio-init) is '$init_state'"; exit 1 ;;
    esac
    if [ "$waited" -ge "$INIT_WAIT_S" ]; then
      error "IbexDB local stack: the bucket step (minio-init) did not finish in ${INIT_WAIT_S}s (state: $init_state)"
      exit 1
    fi
    sleep 1; waited=$((waited+1))
  done
  init_code="$(docker inspect -f '{{.State.ExitCode}}' "$init_cid")" \
    || { error "IbexDB local stack: could not read the bucket step's (minio-init) exit code"; exit 1; }
  if [ "$init_code" != "0" ]; then
    error "IbexDB local stack: the bucket step (minio-init) exited $init_code — see: docker compose -p $KIT_APP_CELL_PROJECT logs minio-init"
    exit 1
  fi
  # Wait for FastAPI to be healthy
  local retries=0
  until curl -sf "$IBEX_CELL_LOCAL_URL/health" &>/dev/null || [ $retries -ge 30 ]; do
    sleep 2; retries=$((retries+1))
  done
  if curl -sf "$IBEX_CELL_LOCAL_URL/health" &>/dev/null; then
    info "IbexDB local stack ready at $IBEX_CELL_LOCAL_URL"
  else
    error "IbexDB local stack did not become healthy — see: docker logs ${KIT_APP_CELL_CONTAINER_PREFIX}fastapi"
    exit 1
  fi
}

ibex_stop() {
  info "Stopping IbexDB local stack ..."
  # Every container of the cell's compose project, by its label (the one-shots kek-init and
  # minio-init included), and any container with the cell's kit prefix started outside it.
  # Not `compose down`: it must interpolate the stack's settings (its admin key), which a
  # reset loads only after this stop, and its failure was hidden (2>/dev/null || true), so the
  # one-shots kept holding the KEK volume. A failed listing or removal is an error.
  local ids
  ids="$( { docker ps -aq --filter "label=com.docker.compose.project=$KIT_APP_CELL_PROJECT" \
            && docker ps -aq --filter "name=^${KIT_APP_CELL_CONTAINER_PREFIX}"; } | sort -u )" \
    || { error "Could not list the local IbexDB containers (is Docker up?)"; return 1; }
  [ -n "$ids" ] || return 0
  # shellcheck disable=SC2086  # one id per word
  docker rm -f $ids >/dev/null \
    || { error "Could not remove the local IbexDB containers: $(echo $ids)"; return 1; }
}

# Point the backend at the app's cell by overriding IBEX_API_URL in .env: the cell's TLS door
# (KIT_APP_DATA_URL), which the backend reaches through the kit proxy on its own network.
# Set a single .env key to a value, creating the line if absent. Marks IBEX_ENV_CHANGED=1
# only when the value actually changed — so callers can force a backend recreate (Docker
# Compose does NOT recreate a running container when env_file *contents* change, so a stale
# container would otherwise keep the old value until a manual stop/start).
# ── The kit's names: ONE table (ajna-cloud-bricks local/scripts/kit_instance.py) ──────────────
# Every kit name comes from `kit_instance.py --shell --app <app>`: the app's compose project, its
# ports, its data CELL (the kit's runner record "data_region": Taksha's is local-2) and that cell's
# URLs, the key folder and the cell's admin-key file. Nothing has a default. KIT_INSTANCE names the
# kit instance (main, kit2) and is REQUIRED (KIT_INSTANCE_MISSING); IBEX_BASE is required, and
# the table is read only from $IBEX_BASE/ajna-cloud-bricks. A missing name is refused by name.

# IBEX_BASE, required (no default; a refusal by name).
require_ibex_base() {
  [ -n "${IBEX_BASE:-}" ] || { error "IBEX_BASE_MISSING: set IBEX_BASE to the folder of the platform checkouts (ajna-cloud-sdk, ajna-cloud-bricks, ibex-db-lambda, ...): it has no default"; return 1; }
}

# THE KIT BEFORE #309 (13e's kit; ibex-db-lambda #591): its two data cells still run under fixed
# names, not the instance's KIT_CELLn_* ones. This table is the ONE place they are named, keyed by
# the app's cell from the kit's table (KIT_APP_CELL), and the #309 cut-over PR replaces it with
# `kit_instance.py --shell --cell <n>` (ibex-db-lambda #598). An unknown cell is refused by name.
kit_cell_pre309() {
  case "$KIT_APP_CELL" in
    local-1) KIT_APP_CELL_PROJECT=ibex-db-local; KIT_APP_CELL_CONTAINER_PREFIX=ibex-local-
             KIT_APP_CELL_COMPOSE_FILES=(-f "$IBEX_COMPOSE_FILE") ;;
    local-2) KIT_APP_CELL_PROJECT=ibex-db-local-2; KIT_APP_CELL_CONTAINER_PREFIX=ibex-local-2-
             KIT_APP_CELL_COMPOSE_FILES=(-f "$IBEX_COMPOSE_FILE" -f "${IBEX_LAMBDA_PATH}/docker-compose.cell-local-2.yml") ;;
    *) error "KIT_APP_CELL=$KIT_APP_CELL: the kit before #309 has the cells local-1 and local-2 only: refused"; return 1 ;;
  esac
}

# ── No http:// platform URL in a kit app's env (KIT_PLATFORM_URL_NOT_HTTPS) ───────────────────
# A kit app reaches the platform as in the cloud: through the kit's TLS doors, trusting the kit CA.
kit_platform_url_check() {
  # `kit_platform_url_check NAME VALUE` checks one URL; with no arguments it checks every platform
  # URL the app's container gets: .env and the kit's runtime.env (IBEX_API_URL, IBEX_SCHEDULER_URL,
  # COCKPIT_API_URL and every URL-valued COCKPIT_SSO_*). Anything but https (any case), or the
  # Docker host's name host.docker.internal, is refused by name. The one deliberate exception is
  # dev.sh's own LOCAL_RUNNER_URL: the deploy runner on host loopback; no cloud URL shape to match
  # (it is never in an app's env).
  if [ "$#" -eq 2 ]; then
    local name="$1" value="$2" lower
    lower="$(printf '%s' "$value" | tr '[:upper:]' '[:lower:]')"
    case "$lower" in
      https://host.docker.internal|https://host.docker.internal[:/]*)
        error "KIT_PLATFORM_URL_NOT_HTTPS: $name names host.docker.internal: a kit app reaches the platform through the kit's TLS door (https://<host>.<zone>), never the Docker host: refused"; return 1 ;;
      https://?*) return 0 ;;
      *) error "KIT_PLATFORM_URL_NOT_HTTPS: $name is not an https URL: a kit app reaches the platform through the kit's TLS door, trusting the kit CA: refused"; return 1 ;;
    esac
  fi
  local runtime file line name value rc=0
  runtime="$KIT_KEYS_DIR/kit/$(kit_app)/runtime.env"
  for file in "$BACKEND_ENV" "$runtime"; do
    [ -f "$file" ] || continue
    while IFS= read -r line || [ -n "$line" ]; do
      line="${line#"${line%%[![:space:]]*}"}"; line="${line#export }"
      name="${line%%=*}"; value="${line#*=}"; value="${value%\"}"; value="${value#\"}"
      case "$name" in
        IBEX_API_URL|IBEX_SCHEDULER_URL|COCKPIT_API_URL) ;;
        COCKPIT_SSO_*) case "$(printf '%s' "$value" | tr '[:upper:]' '[:lower:]')" in
                         *://*) ;;
                         *) continue ;;
                       esac ;;
        *) continue ;;
      esac
      kit_platform_url_check "$name" "$value" || rc=1
    done < "$file"
  done
  return "$rc"
}

# The names every kit flow needs, from the kit's table: all of them, or a refusal by name.
# KIT_DOOR_ZONE and KIT_CERTS_DIR are the LIVE kit's: the zone its doors are served in and the
# folder of its public CA (ca-bundle.pem). Before #309 they are the kit's base zone and its
# ~/.ajna/local/certs, not KIT_ZONE / KIT_STATE_DIR (13f: the UI refused its door and every
# sign-in failed TLS to cockpit.<zone>).
KIT_NAMES_NEEDED="KIT_APP KIT_ZONE KIT_DOOR_ZONE KIT_CERTS_DIR KIT_STATE_DIR KIT_KEYS_DIR KIT_APP_PROJECT KIT_APP_NETWORK KIT_APP_PORT_BACKEND KIT_APP_PORT_UI KIT_APP_CELL KIT_APP_CELL_ID KIT_APP_DATA_URL KIT_APP_DATA_URL_HOST KIT_APP_ADMIN_KEY_FILE"
kit_names() {
  require_ibex_base || return 1
  [ -n "${KIT_INSTANCE:-}" ] || { error "KIT_INSTANCE_MISSING: set KIT_INSTANCE to the kit instance (main, kit2): every kit name comes from it, and it has no default"; return 1; }
  [ -f "$KIT_INSTANCE_PY" ] || { error "KIT_INSTANCE_SCRIPT_MISSING: $KIT_INSTANCE_PY is missing (the kit's naming table lives only in \$IBEX_BASE/ajna-cloud-bricks)"; return 1; }
  local app names name n cell
  app="$(kit_app)" || return 1
  names="$(python3 "$KIT_INSTANCE_PY" --shell --app "$app")" \
    || { error "kit_instance.py refused $app in $KIT_INSTANCE (see above)"; return 1; }
  eval "$names"
  for name in $KIT_NAMES_NEEDED; do
    [ -n "${!name:-}" ] || { error "$name is not set by kit_instance.py --shell --app $app: refused (no default)"; return 1; }
  done
  # The app's cell in the instance's table: its number (KIT_CELLn_* = its ports). Read from the
  # table, never parsed from a name.
  KIT_APP_CELL_N=""; n=1
  while cell="KIT_CELL${n}_ID"; [ -n "${!cell:-}" ]; do
    if [ "${!cell}" = "$KIT_APP_CELL_ID" ]; then KIT_APP_CELL_N=$n; break; fi
    n=$((n + 1))
  done
  [ -n "$KIT_APP_CELL_N" ] || { error "KIT_APP_CELL_ID=$KIT_APP_CELL_ID is not a cell of the kit instance $KIT_INSTANCE: refused"; return 1; }
  kit_cell_pre309 || return 1
  # The cell's admin-key file lies directly in the ONE folder kit_local mounts (KIT_KEYS_DIR, at
  # /ajna-local): kit_local sees it as /ajna-local/<file>. Any other place is refused by name.
  [ "$(dirname "$KIT_APP_ADMIN_KEY_FILE")" = "$KIT_KEYS_DIR" ] \
    || { error "KIT_APP_ADMIN_KEY_FILE=$KIT_APP_ADMIN_KEY_FILE is not directly in KIT_KEYS_DIR=$KIT_KEYS_DIR (the folder kit_local mounts): refused"; return 1; }
  KIT_APP_ADMIN_KEY_IN_KIT_LOCAL="/ajna-local/$(basename "$KIT_APP_ADMIN_KEY_FILE")"
  # The app's cell through the kit's TLS door, as in the cloud (https://ibexapi[-<region>].<door
  # zone>, bricks #338), trusting the kit CA (KIT_CERTS_DIR): from the host (the health checks), from
  # the app's containers (the proxy's aliases on the app's network) and from kit_local (the kit's
  # TLS front on the host's 443). Only https: anything else is refused by name.
  kit_platform_url_check KIT_APP_DATA_URL "$KIT_APP_DATA_URL" || return 1
  IBEX_DATA_URL="$KIT_APP_DATA_URL"
  # The cell's own local port: ONLY for ibex_start's health wait (the cell runs before the kit's
  # proxy may exist, so its health must not depend on the door). Never in the app's env.
  IBEX_CELL_LOCAL_URL="$KIT_APP_DATA_URL_HOST"
  # The cell's admin key never leaves this machine (ajna-cloud-sdk #578 refuses any non-local
  # --api-url): kit_local, a one-shot container, reaches the cell's OWN port published on the host,
  # never the door. Only kit_local uses it; the app's runtime keeps the door above.
  local cell_port="${KIT_APP_DATA_URL_HOST##*:}"; cell_port="${cell_port%%/*}"
  case "$KIT_APP_DATA_URL_HOST" in
    http://127.0.0.1:*|http://localhost:*) ;;
    *) cell_port="" ;;
  esac
  [[ "$cell_port" =~ ^[0-9]+$ ]] \
    || { error "KIT_APP_DATA_URL_HOST=$KIT_APP_DATA_URL_HOST is not the cell's local http://127.0.0.1:<port>: refused"; return 1; }
  IBEX_ADMIN_API_URL="http://host.docker.internal:$cell_port"
  IBEX_DATA_HOST="${IBEX_DATA_URL#https://}"; IBEX_DATA_HOST="${IBEX_DATA_HOST%%/*}"; IBEX_DATA_HOST="${IBEX_DATA_HOST%%:*}"
  PORT_BACKEND="$KIT_APP_PORT_BACKEND"
  PORT_UI="$KIT_APP_PORT_UI"
  KIT_NAMES_LOADED=1
}

# The app's OWN old stack (the names before KIT_INSTANCE), refused by the kit's module: exit 3
# prints the module's lines (what it found and the one delete command) and stops the start; 0
# continues. App-only: it never names the kit's or the cells' resources (the kit-level check runs
# at the kit's cut-over). dev.sh never deletes anything itself.
kit_refuse_legacy() {
  local rc=0
  python3 "$KIT_INSTANCE_PY" --refuse-legacy --app-only --old-project "$PROJECT_NAME" || rc=$?
  case "$rc" in
    0) return 0 ;;
    3) error "$PROJECT_NAME has an old stack under the names before KIT_INSTANCE (above): delete it with the command shown, then start again"; return 1 ;;
    *) error "kit_instance.py --refuse-legacy failed (exit $rc)"; return 1 ;;
  esac
}

# ── Local tokens: the kit workload proof (SDK ajna_cloud.kit_local, docs/LOCAL_DEV_TOKENS.md) ──
# The SDK is token only, and a laptop has no AWS: the app proves itself to the local data
# service with its own P-256 kit key. ajna_cloud.kit_local makes the cell's admin-key file and
# the app's two keys (runtime, deploy) in ONE owner-only folder outside every repo (KIT_KEYS_DIR,
# from the kit's table), registers the public keys with the app's cell, and prints the app's env
# lines. It runs in the base image (it has the crypto library) from the mounted SDK, so the host
# needs nothing but Docker.
kit_local() {
  local img
  img="$(awk '/BASE_IMAGE:[[:space:]]*ghcr\.io/{print $2; exit}' "$COMPOSE_FILE" 2>/dev/null)"
  [ -n "$img" ] || { error "No BASE_IMAGE in $COMPOSE_FILE"; return 1; }
  mkdir -p "$KIT_KEYS_DIR" && chmod 700 "$KIT_KEYS_DIR"
  # It carries the cell's admin key, so it reaches only the cell's local port on the host
  # (IBEX_ADMIN_API_URL, kit_names), as host.docker.internal: never the door (ajna-cloud-sdk #578).
  docker run --rm --entrypoint python \
    -e PYTHONPATH=/ajna-cloud-sdk -e PYTHONDONTWRITEBYTECODE=1 \
    -e REQUESTS_CA_BUNDLE=/certs/ca-bundle.pem -e SSL_CERT_FILE=/certs/ca-bundle.pem \
    --add-host "host.docker.internal:host-gateway" \
    -v "$AJNA_SDK_PATH":/ajna-cloud-sdk:ro -v "$KIT_KEYS_DIR":/ajna-local -v "$KIT_CERTS_DIR":/certs:ro \
    "$img" -m ajna_cloud.kit_local --dir /ajna-local "$@"
}

# The app's REGISTRY id (the SDK reads only APP_NAME; never APP_PREFIX). ONE source: the committed
# file .ajna/app-name (one value line; lines that start with # are comments). Not .env: that file
# is untracked, so an older one never got a line a newer .env.example added. A missing file, a
# value the template still holds, or an invalid id is refused by name (no fallback). A .env that
# still holds an APP_NAME line must agree with the file. The kit identity, the install, the data
# area and the kit's table (kit_names) all use it, as the cockpit does in the cloud. APP_PREFIX
# names only the app's secrets prefix.
kit_app() {
  local line value="" count=0 env_app placeholder='{{''app-name}}' shown=".ajna/app-name"
  [ -f "$APP_NAME_FILE" ] \
    || { error "APP_NAME_FILE_MISSING: $shown is not there: it holds the app's registry id on one line (committed in the repo); refused"; return 1; }
  while IFS= read -r line || [ -n "$line" ]; do
    line="${line#"${line%%[![:space:]]*}"}"; line="${line%"${line##*[![:space:]]}"}"
    case "$line" in ""|"#"*) continue ;; esac
    value="$line"; count=$((count + 1))
  done < "$APP_NAME_FILE"
  [ "$count" -eq 1 ] \
    || { error "APP_NAME_FILE_INVALID: $shown must have exactly one value line (the app's registry id), it has $count; refused"; return 1; }
  [ "$value" != "$placeholder" ] \
    || { error "APP_NAME_NOT_SET: $shown still holds the template's placeholder: write the app's registry id there; refused"; return 1; }
  [[ "$value" =~ ^[a-z0-9][a-z0-9-]{0,62}$ ]] \
    || { error "APP_NAME_INVALID: $shown must be the app's registry id (lower case letters, digits and -, at most 63; got '$value'); refused"; return 1; }
  env_app="$(_env_val APP_NAME "$BACKEND_ENV" | tr -d ' ')"
  if [ -n "$env_app" ] && [ "$env_app" != "$value" ]; then
    error "APP_NAME_ENV_DIFFERS: $BACKEND_ENV sets APP_NAME=$env_app, but $shown says $value, and $shown wins (the id is the same for every developer): remove the APP_NAME line from $BACKEND_ENV; refused"
    return 1
  fi
  printf '%s\n' "$value"
}

# Export the app's cell's admin key into THIS process only (the compose needs it; it is never
# written into a repo or a log). The cell's own file, from the kit's table (kit_names first).
kit_admin_key() {
  IBEX_ADMIN_KEY="$(kit_local admin-key --admin-key-file "$KIT_APP_ADMIN_KEY_IN_KIT_LOCAL" --print)" \
    || { error "kit_local admin-key failed"; return 1; }
  export IBEX_ADMIN_KEY
}

# Make and register the app's kit keys (its runtime and deploy identities; the cockpit installs
# the app) in the app's CELL, then write the app's kit settings into .env. Only an ALLOW-LIST of
# names is written: the key file and the role are set per service by the compose (the backend has
# only the runtime key, the one-shot deploy service only the deploy key), the cell id comes from
# the kit's table (the compose sets IBEX_CELL_ID), and no data-service key ever reaches .env,
# whatever kit_local prints.
KIT_ENV_NAMES="AJNA_WORKLOAD_PROOF"
# The kit's TLS door answers (its proxy is up), or the kit is started with its OWN entry, up.sh,
# once, and the door must answer then. One ./dev.sh on a fresh machine: dev.sh boots the cell,
# the kit makes its networks, certificates and proxy (dev.sh creates nothing the kit owns).
# The kit's own required settings, checked BEFORE anything starts (dev.sh passes them to the
# kit's up.sh, which refuses them by the same names): a developer learns it at once, not after
# the cell has booted.
kit_start_env_check() {
  [ -n "${KIT_INSTANCE:-}" ] || { error "KIT_INSTANCE_MISSING: export KIT_INSTANCE (main, kit2): the kit instance has no default; refused"; return 1; }
  case "${AJNA_KIT_UI_MODE:-}" in
    bundle|dev) ;;
    "") error "KIT_UI_MODE_UNSET: export AJNA_KIT_UI_MODE=bundle (the shipped UI bundles) or dev (hot reload); no default; refused"; return 1 ;;
    *) error "KIT_UI_MODE_INVALID: AJNA_KIT_UI_MODE='$AJNA_KIT_UI_MODE' (bundle or dev); refused"; return 1 ;;
  esac
  # The local @ajnacloud/ui overlay (off by default) needs the built ui checkout.
  if [ "${AJNA_KIT_UI_OVERLAY:-}" = "on" ] && [ -z "${AJNA_UI_BUILD:-}" ]; then
    error "KIT_UI_BUILD_MISSING: AJNA_KIT_UI_OVERLAY=on needs AJNA_UI_BUILD (a built @ajnacloud/ui checkout); refused"; return 1
  fi
}

kit_door_up() {
  curl -sf --max-time 5 --cacert "$KIT_CERTS_DIR/ca-bundle.pem" "$IBEX_DATA_URL/health" &>/dev/null
}
kit_running() {
  kit_door_up && return 0
  local up="$IBEX_BASE/ajna-cloud-bricks/local/up.sh" rc=0
  [ -x "$up" ] || { error "KIT_CHECKOUT_MISSING: $up is not there (the kit checkout under IBEX_BASE); refused"; return 1; }
  info "The kit is not running: starting it ($up) ..."
  KIT_INSTANCE="$KIT_INSTANCE" AJNA_LOCAL_ZONE="${AJNA_LOCAL_ZONE:-}" IBEX_DB_LAMBDA_PATH="$IBEX_LAMBDA_PATH" \
    "$up" || rc=$?
  if [ "$rc" != "0" ]; then
    error "KIT_START_FAILED: the kit's up.sh exited $rc (its own refusal is above); refused"; return 1
  fi
  kit_door_up || { error "KIT_START_FAILED: up.sh finished but the door $IBEX_DATA_URL does not answer; refused"; return 1; }
}

kit_setup() {
  local app line
  app="$(kit_app)" || return 1
  # ONLY the kit identities. Installing the app into a tenant is the COCKPIT's tenant provision
  # (app_install), as in the cloud: dev.sh never installs, so the cockpit stays the one installer.
  info "Kit tokens: registering $app's runtime and deploy identities in $KIT_APP_CELL_ID (the cockpit installs the app) ..."
  kit_local identities --app "$app" --cell "$KIT_APP_CELL_ID" \
      --admin-key-file "$KIT_APP_ADMIN_KEY_IN_KIT_LOCAL" --api-url "$IBEX_ADMIN_API_URL" \
    || { error "kit_local identities failed (is the app's cell $KIT_APP_CELL_ID running with its admin key?)"; return 1; }
  # Write only when every line passed (kit_env_lines), so a refused run leaves .env as it was.
  local lines
  lines="$(kit_env_lines "$app")" || return 1
  while IFS= read -r line; do
    [ -n "$line" ] && _set_env_kv "${line%%=*}" "${line#*=}"
  done <<< "$lines"
  # The cell id has ONE source, the kit's table (the compose sets it): no second copy in .env.
  _unset_env_kv IBEX_CELL_ID
}

# The app's kit settings from kit_local (KIT_ENV_NAMES only), printed as NAME=value lines. ALL of
# kit_local's output is read and checked first: a key name anywhere refuses the whole run, and so
# does a cell id that is not the app's cell in the kit's table.
kit_env_lines() {
  local app="$1" out line name
  out="$(kit_local env --app "$app" --cell "$KIT_APP_CELL_ID")" || { error "kit_local env failed"; return 1; }
  while IFS= read -r line; do
    name="${line%%=*}"
    case "$name" in
      *_KEY|*SECRET*|*TOKEN*)   # any key (the data service's admin or app key included)
        error "kit_local printed $name: a key never goes into .env (refused; .env unchanged)"; return 1 ;;
    esac
  done <<< "$out"
  while IFS= read -r line; do
    case "${line%%=*}" in
      IBEX_CELL_ID)
        [ "${line#*=}" = "$KIT_APP_CELL_ID" ] \
          || { error "kit_local printed IBEX_CELL_ID=${line#*=}, but the kit's table names $KIT_APP_CELL_ID: refused (.env unchanged)"; return 1; } ;;
    esac
  done <<< "$out"
  while IFS= read -r line; do
    name="${line%%=*}"
    case "$name" in ""|AJNA_KIT_KEY_FILE|AJNA_KIT_ROLE|IBEX_CELL_ID) continue ;; esac   # per service (compose)
    # The app's id is .ajna/app-name (kit_app); the compose gets it from dc, never from .env.
    if [ "$name" = "APP_NAME" ]; then
      [ "${line#*=}" = "$app" ] || { error "kit_local printed APP_NAME=${line#*=}, but .ajna/app-name says $app: refused (.env unchanged)"; return 1; }
      continue
    fi
    case " $KIT_ENV_NAMES " in
      *" $name "*) printf '%s\n' "$line" ;;
      *) warn "kit_local printed $name, which is not a kit setting: not used" ;;
    esac
  done <<< "$out"
}

# The app's runtime env from the local kit: the scheduler's dispatch token for the app's job
# receiver, in the kit's own 0600 file (ajna-cloud-bricks local/ gen_local writes it). dev.sh never
# reads or writes the token; it checks the file is there and owner-only, so a start never runs
# without it (no fallback) and never with a file another user can read.
# A SHA-256 of stdin, hex only (GNU sha256sum, or macOS shasum).
_sha256() {
  if command -v sha256sum >/dev/null 2>&1; then sha256sum | cut -d' ' -f1; else shasum -a 256 | cut -d' ' -f1; fi
}

# What the app backend runs against, as one hash: the local data service's container id and the
# kit's runtime key and runtime env (its identity and scheduler token). When it differs from the
# last start's, start recreates the backend: a reset or recreated data service, or a new key after
# a re-seed, must never meet an old container that still caches a token or an install from
# before. Only the hash is printed or stored, never a key. An unreadable input is an error.
backend_runtime_fingerprint() {
  local app data_id key env_file
  app="$(kit_app)" || return 1
  data_id="$(docker inspect -f '{{.Id}}' "${KIT_APP_CELL_CONTAINER_PREFIX}fastapi")" \
    || { error "Could not read the app's cell's data service container id (${KIT_APP_CELL_CONTAINER_PREFIX}fastapi)"; return 1; }
  [ -n "$data_id" ] || { error "The app's cell's data service (${KIT_APP_CELL_CONTAINER_PREFIX}fastapi) has no container id"; return 1; }
  key="$KIT_KEYS_DIR/kit/$app/runtime.pem"; env_file="$KIT_KEYS_DIR/kit/$app/runtime.env"
  [ -r "$key" ] && [ -r "$env_file" ] \
    || { error "Could not read the kit's runtime key or runtime env for $app"; return 1; }
  { printf '%s\n' "$data_id"; _sha256 < "$key"; _sha256 < "$env_file"; } | _sha256
}

kit_runtime_env() {
  local file
  file="$KIT_KEYS_DIR/kit/$(kit_app)/runtime.env"
  [ -f "$file" ] || { error "No $file: run the local stack's gen_local (ajna-cloud-bricks local/), which writes the app's scheduler token"; return 1; }
  # The mode bits, portably: GNU stat first (-c %a; BSD stat has no -c and fails), then BSD
  # (-f %Lp). Not the other order: GNU `stat -f` succeeds and prints file-SYSTEM data.
  local mode
  mode="$(stat -c %a "$file" 2>/dev/null)" || mode="$(stat -f %Lp "$file")"
  case "$mode" in
    600|400) ;;
    *) error "$file must be owner-only (chmod 600): it holds the scheduler's dispatch token"; return 1 ;;
  esac
}

# Settings the cockpit's APP RECORD owns (one source each): the app's prefix in group names
# ({prefix}-{org}-{role}) and its data area (per-app: {tenant}_{app}). The cloud stack sets them
# from the record; locally the kit writes them into runtime.env, which compose loads after .env,
# so the record's values are the ones the app runs with. A local start therefore needs each in
# runtime.env, and refuses a .env value that DIFFERS (two values for one fact: a person's groups
# or the data's namespace would match neither). An equal one is harmless (remote mode still
# reads .env).
KIT_RECORD_SETTINGS="APP_PREFIX AJNA_DATA_AREA"
kit_record_settings_check() {
  local file key kit_value env_value
  file="$KIT_KEYS_DIR/kit/$(kit_app)/runtime.env"
  for key in $KIT_RECORD_SETTINGS; do
    kit_value="$(_env_val "$key" "$file" | tr -d ' ')"
    [ -n "$kit_value" ] || { error "$file has no $key: the local kit writes the cockpit record's value there (ajna-cloud-bricks local/ gen_local)"; return 1; }
    env_value="$(_env_val "$key" "$BACKEND_ENV" | tr -d ' ')"
    if [ -n "$env_value" ] && [ "$env_value" != "$kit_value" ]; then
      error "$BACKEND_ENV sets $key=$env_value, but the cockpit record's value is $kit_value: remove the line from .env (the record is the one source)"
      return 1
    fi
  done
}

# The deploy step's share of the kit's runtime.env: the login brick's settings ONLY (the adapter,
# the cockpit issuer, the audience, the SSO JWKS URL; none is a secret). The one-shot deploy
# service builds the app in-process (provision_cli), and the SDK needs them to build it; the cloud
# deploy build reads the same from the app's runtime config. Never the scheduler's dispatch token
# or any *SECRET*/*TOKEN*/*KEY* name: the deploy identity runs no jobs. No kit: an empty file.
# The KEY filter also drops a *KEYCLOAK* name: none is a login setting the SDK needs to build.
kit_deploy_env() {
  local src out
  src="$KIT_KEYS_DIR/kit/$(kit_app)/runtime.env"
  out="$SCRIPT_DIR/.local/kit-deploy.env"
  mkdir -p "$SCRIPT_DIR/.local"
  rm -f "$out"   # a fresh 0600 file every time, never an old one with other mode bits
  (
    umask 077
    { grep -E '^(AJNA_LOGIN_[A-Z0-9_]*|COCKPIT_SSO_[A-Z0-9_]*|APP_PREFIX|AJNA_DATA_AREA)=' "$src" 2>/dev/null \
        | grep -vE '^[A-Z0-9_]*(SECRET|TOKEN|KEY)[A-Z0-9_]*=' || true; } > "$out"
  )
  chmod 600 "$out"
}

# The login and user-admin bricks come from the KIT locally (runtime.env: Keycloak behind the
# portal), as the runtime config does in the cloud. An app .env that still selects or configures
# them (AUTH_MODE, AJNA_LOGIN_*, AJNA_USER_ADMIN_*, COGNITO_*, COCKPIT_SSO_*) would point a local app at another
# provider (cloud Cognito) or conflict with the kit's choice, so a local start refuses it.
local_login_env_check() {
  local lines rc=0 found
  # grep's exit 1 means "no such line" (the intended, clean case) and passes; 2 or more means the
  # .env could not be read, an error. Under `set -euo pipefail` a grep inside a pipeline in an
  # assignment would end dev.sh SILENTLY on the clean case (the reset window's step 3).
  lines="$(grep -E '^[[:space:]]*(export[[:space:]]+)?(AUTH_MODE|AJNA_LOGIN_[A-Z0-9_]*|AJNA_USER_ADMIN_[A-Z0-9_]*|COGNITO_[A-Z0-9_]*|COCKPIT_SSO_[A-Z0-9_]*)[[:space:]]*=' "$BACKEND_ENV")" || rc=$?
  if [ "$rc" -gt 1 ]; then
    error "Could not read $BACKEND_ENV to check its login settings"
    return 1
  fi
  found="$(printf '%s\n' "$lines" | sed -E 's/^[[:space:]]*(export[[:space:]]+)?([A-Z0-9_]+).*/\2/' | sort -u | tr '\n' ' ')"
  found="${found# }"
  if [ -n "${found// /}" ]; then
    error "$BACKEND_ENV sets ${found% }: locally the login and user-admin bricks come from the local kit (Keycloak), never from .env. Remove those lines."
    return 1
  fi
}

# ── Current code ──────────────────────────────────────────────────────────────
# A stale checkout of a platform library runs old code that nobody tests (a month-old data
# service, an engine without a module the service needs). So: a LIBRARY or SERVICE checkout that
# is behind its branch on origin stops the start; an app checkout (the code you work on) only
# warns. './dev.sh pull' brings every clone up to date. A worktree on another commit counts by
# its HEAD, the same way.
# ── Pinned commits ────────────────────────────────────────────────────────────
# A run that needs exact, unreleased commits (an end-to-end run against unreleased branches)
# pins a repo with <REPO>_COMMIT (SDK_COMMIT, BRICKS_COMMIT, IBEX_DB_COMMIT, IBEX_POLICY_COMMIT,
# IBEX_QE_COMMIT, UI_COMMIT, PLUGINS_COMMIT, SELF_COMMIT: one per *_BRANCH). A pinned repo must be
# checked out at exactly that commit (check_current refuses it otherwise, by name) and is never
# pulled. The value is a full 40-hex sha: a short sha or a branch name is refused, never matched
# as a prefix. Unset: the branch rules below, unchanged.

# The pin variable of a repo, from its remote (a URL or a bare repo name); empty for none.
pin_var() {
  local repo="${1##*/}"; repo="${repo%.git}"
  case "$repo" in
    ibex-db-lambda) echo IBEX_DB_COMMIT ;;
    ibex-policy-lib) echo IBEX_POLICY_COMMIT ;;
    ibex-query-engine-lib) echo IBEX_QE_COMMIT ;;
    ajna-cloud-sdk) echo SDK_COMMIT ;;
    ajna-cloud-bricks) echo BRICKS_COMMIT ;;
    "${PROJECT_NAME}-ui") echo UI_COMMIT ;;
    "${PROJECT_NAME}-plugins") echo PLUGINS_COMMIT ;;
    "${PROJECT_NAME}-backend") echo SELF_COMMIT ;;
  esac
}

# The pinned commit of a repo (its remote), or empty when it is not pinned. A set pin that is not
# a full 40-hex sha stops dev.sh, naming the variable.
pinned_commit() {
  local var value
  var="$(pin_var "$1")"
  [ -n "$var" ] || return 0
  value="${!var:-}"
  [ -n "$value" ] || return 0
  if ! [[ "$value" =~ ^[0-9a-f]{40}$ ]]; then
    # stderr: this runs inside $(...), whose stdout is the captured value.
    error "$var must be a full 40-character commit sha, not '$value' (no short sha, no branch)" >&2
    exit 1
  fi
  echo "$value"
}

check_current() {
  local entry repo_path remote branch kind name behind pin head stale=0 data=()
  # The local data service's repos count only when this machine runs it: in the remote-platform
  # mode (AJNA_PLATFORM_HOST) the data service is the platform machine's.
  [ -n "${AJNA_PLATFORM_HOST:-}" ] || data=("${IBEX_REPOS[@]/%/|lib}")
  for entry in ${data[@]+"${data[@]}"} "$AJNA_SDK_PATH|ajna-cloud-sdk|$SDK_BRANCH|lib" \
               "$AJNA_BRICKS_PATH|ajna-cloud-bricks|$BRICKS_BRANCH|lib" \
               "$UI_DIR|${PROJECT_NAME}-ui|$UI_BRANCH|app" \
               "$PLUGINS_DIR|${PROJECT_NAME}-plugins|$PLUGINS_BRANCH|app" \
               "$SCRIPT_DIR|${PROJECT_NAME}-backend|$SELF_BRANCH|app"; do
    IFS='|' read -r repo_path remote branch kind <<< "$entry"
    [ -e "$repo_path/.git" ] || continue
    name="$(basename "$(git -C "$repo_path" rev-parse --show-toplevel 2>/dev/null || echo "$repo_path")")"
    # `|| exit 1`: a bad pin's exit happens in the $(...) subshell; stop here too, never go on.
    pin="$(pinned_commit "$remote")" || exit 1
    if [ -n "$pin" ]; then
      # A pinned repo: exactly that commit, or a refusal naming the repo, the pin and the HEAD.
      head="$(git -C "$repo_path" rev-parse HEAD 2>/dev/null || echo none)"
      if [ "$head" = "$pin" ]; then
        info "  $name is pinned at $(pin_var "$remote")=${pin:0:12} ✓"
      else
        error "  $name is not at its pin: $(pin_var "$remote")=$pin, HEAD=$head (check it out at the pin)"
        stale=1
      fi
      continue
    fi
    if ! git -C "$repo_path" fetch --quiet origin "$branch" 2>/dev/null; then
      warn "  $name: could not fetch origin/$branch, so its age is not checked"
      continue
    fi
    behind="$(git -C "$repo_path" rev-list --count HEAD..FETCH_HEAD 2>/dev/null || echo 0)"
    [ "$behind" -gt 0 ] || continue
    if [ "$kind" = lib ]; then
      error "  $name is $behind commits behind origin/$branch: run ./dev.sh pull (or move your worktree)"
      stale=1
    else
      warn "  $name is $behind commits behind origin/$branch (your working copy; ./dev.sh pull updates it)"
    fi
  done
  [ "$stale" = 0 ] || exit 1
}

# The value of KEY in an env FILE, or empty. Never fails: under `set -euo pipefail` a bare
# grep-and-cut command substitution exits the whole script SILENTLY when the line or the file is
# missing. Callers check for empty and say which setting is missing.
_env_val() {
  # awk reads the file itself: no pipe into an early reader, so no SIGPIPE under pipefail (#107).
  awk -v k="${1}=" 'index($0, k) == 1 { print substr($0, length(k) + 1); exit }' "$2" 2>/dev/null || true
}

_set_env_kv() {
  local key="$1" val="$2" cur
  cur=$(_env_val "${key}" "$BACKEND_ENV")
  [ "$cur" = "$val" ] && return 0
  if grep -q "^${key}=" "$BACKEND_ENV" 2>/dev/null; then
    sed -i.bak "s|^${key}=.*|${key}=${val}|" "$BACKEND_ENV" && rm -f "$BACKEND_ENV.bak"
  else
    echo "${key}=${val}" >> "$BACKEND_ENV"
  fi
  IBEX_ENV_CHANGED=1
}

# Remove a .env key (a key dev.sh wrote before the token-only SDK). Marks IBEX_ENV_CHANGED=1
# only when a line was removed.
_unset_env_kv() {
  local key="$1"
  grep -q "^${key}=" "$BACKEND_ENV" 2>/dev/null || return 0
  sed -i.bak "/^${key}=/d" "$BACKEND_ENV" && rm -f "$BACKEND_ENV.bak"
  IBEX_ENV_CHANGED=1
}

ibex_inject_env() {
  if ! ibex_available; then return; fi
  _set_env_kv IBEX_API_URL "$IBEX_DATA_URL"
  info "IBEX_API_URL → $IBEX_DATA_URL (the app's cell $KIT_APP_CELL_ID, through the kit's TLS door)"
  # No key: the SDK is token only (docs/LOCAL_DEV_TOKENS.md). Drop one an older dev.sh wrote.
  _unset_env_kv IBEX_API_KEY
}

# Restore the remote IBEX_API_URL from .env.example so stopping the local stack
# (or switching to --remote) doesn't leave .env pointing at the local cell.
# Safe to call unconditionally: only rewrites when .env holds the container URL.
ibex_restore_env() {
  local remote_url
  remote_url=$(_env_val IBEX_API_URL "$BACKEND_ENV_EXAMPLE")
  if [ -n "$remote_url" ] && grep -q "^IBEX_API_URL=$IBEX_DATA_URL" "$BACKEND_ENV" 2>/dev/null; then
    _set_env_kv IBEX_API_URL "$remote_url"
    info "IBEX_API_URL restored to remote: $remote_url"
  fi
  _unset_env_kv IBEX_API_KEY
}

# Local UI URL INCLUDING the tenant subdomain. The app derives the tenant from the first
# host label (resolveTenant), so plain localhost:PORT won't resolve a tenant — devs must
# open {tenant}.{app}.localhost. *.localhost resolves to 127.0.0.1 automatically.
ui_local_url() {
  local tenant
  tenant=$(_env_val TENANT_ID "$BACKEND_ENV" | tr -d ' ')
  # The app's door in the zone the kit serves its doors in: <org>.<app>.<KIT_DOOR_ZONE>.
  echo "https://${tenant:-default}.${KIT_APP}.${KIT_DOOR_ZONE}"
}

# Run docker compose with dynamic port + SDK env vars
# Project name is pinned so it's stable regardless of which directory dev.sh is invoked from.
# The version of a mounted platform library for its editable install in the container: the
# highest release tag merged into the checkout, marked +local (a worktree mount has no usable .git inside
# the container, so setuptools-scm cannot read it there).
local_pkg_version() {
  local tag
  tag="$(git -C "${1:-.}" tag --merged HEAD -l 'v[0-9]*' --sort=-v:refname 2>/dev/null | awk 'NR == 1' || true)"
  echo "${tag#v}${tag:+"+local"}"
}

# The UI's package-lock.json hash, for the UI service (docker-compose.local.yml UI_LOCK_HASH):
# a changed lockfile changes the service's env, so Compose recreates the container, which then
# runs `npm ci` (its stamp in the node_modules volume differs). No lockfile: "missing", and the
# UI container stops with that name (npm ci needs a lockfile); other commands still work.
ui_lock_hash() {
  if [ -f "$UI_DIR/package-lock.json" ]; then _sha256 < "$UI_DIR/package-lock.json"; else echo missing; fi
}

# ── The app's network belongs to the kit (up.sh creates it, labelled ajna.kit.network=<app>) ──
# The compose joins it (external) and never makes its own: so the kit's proxy is on it before the
# app's first start, and the app reaches cockpit/keycloak/ibexapi.<zone> from its first request.
# A missing network, or one the kit did not make (an older compose run's), is refused by name;
# dev.sh never deletes it.
kit_app_network_check() {
  local label
  label="$(docker network inspect -f '{{ index .Labels "ajna.kit.network" }}' "$KIT_APP_NETWORK" 2>/dev/null)" \
    || { error "KIT_APP_NETWORK_MISSING: the app's network $KIT_APP_NETWORK does not exist: the kit owns the app networks (its up.sh creates them): start the kit first; refused"; return 1; }
  if [ "$label" != "$(kit_app)" ]; then
    error "KIT_APP_NETWORK_NOT_THE_KITS: $KIT_APP_NETWORK exists but the kit did not make it (label ajna.kit.network='$label', want '$(kit_app)'): an older compose run made it. With the app stopped: docker network rm $KIT_APP_NETWORK, then start the kit again; refused"
    return 1
  fi
}

dc() {
  # Developer mode (dev_session.sh): its own compose wrapper, with no kit name and no kit file.
  if dev_session_active; then dev_session_dc "$@"; return; fi
  [ "${KIT_NAMES_LOADED:-0}" = "1" ] || kit_names || return 1
  # Bind-mount the per-app plugins repo as /app/local-plugins (normalized to an absolute path);
  # fall back to the in-repo ./local-plugins if the plugins repo isn't cloned.
  local lp="$PLUGINS_DIR"
  [ -d "$lp" ] && lp="$(cd "$lp" && pwd)" || lp="./local-plugins"
  # The kit's public CA (the TLS front of cockpit.<zone>, keycloak.<zone> and the doors): the
  # folder the kit's table names. A local kit without its ca-bundle.pem is refused by name: an
  # empty stand-in made every sign-in fail TLS to cockpit (13f).
  # Remote platform (the MODE, never a missing file): this machine runs no kit. The platform's
  # TLS trust is that kit's AJNA_PROXY_TLS (bricks kit_compose.sh), declared here as
  # AJNA_PLATFORM_TLS: `acme` = a publicly trusted Let's Encrypt certificate, so no CA is needed
  # and the container keeps the public roots (an empty, named folder); `files` (the kit's
  # default) = the platform kit's OWN CA, which is not delivered to this machine yet: refused by
  # name (template follow-up issue), since an empty mount would fail every sign-in's TLS.
  local certs="$KIT_CERTS_DIR" kit_ca=kit
  if [ "${PLATFORM_MODE:-0}" = "1" ]; then
    case "${AJNA_PLATFORM_TLS:-}" in
      acme) certs="$SCRIPT_DIR/.local/remote-platform-public-tls"; mkdir -p "$certs"; kit_ca=public-roots ;;
      files) error "REMOTE_PLATFORM_CA_NOT_DELIVERED: the remote platform serves its kit's own CA (AJNA_PLATFORM_TLS=files), which dev.sh cannot deliver to this computer yet: refused"; return 1 ;;
      "") error "AJNA_PLATFORM_TLS_MISSING: set AJNA_PLATFORM_TLS to the remote platform kit's AJNA_PROXY_TLS (acme or files): it has no default; refused"; return 1 ;;
      *) error "AJNA_PLATFORM_TLS=${AJNA_PLATFORM_TLS}: must be acme or files; refused"; return 1 ;;
    esac
  elif [ ! -s "$certs/ca-bundle.pem" ]; then
    error "KIT_CA_BUNDLE_MISSING: $certs/ca-bundle.pem is missing or empty (KIT_CERTS_DIR from the kit's table): start the kit first; refused"
    return 1
  fi
  # The app's network: the kit's own on a kit (external, checked first); a remote platform keeps
  # the compose's own default network (no kit on this machine).
  local app_net="${KIT_APP_PROJECT}_default" app_net_external=false
  if [ "${PLATFORM_MODE:-0}" != "1" ]; then
    kit_app_network_check || return 1
    app_net="$KIT_APP_NETWORK"; app_net_external=true
  fi
  # One key FILE per service. A key that is not there yet mounts an empty placeholder (the SDK
  # then stops with a clear error): a bind mount of a missing path would make Docker create a
  # root-owned directory there, which breaks kit_local.
  local app runtime_key deploy_key
  app="$(kit_app)" || return 1
  runtime_key="$KIT_KEYS_DIR/kit/$app/runtime.pem"; deploy_key="$KIT_KEYS_DIR/kit/$app/deploy.pem"
  local runtime_env="$KIT_KEYS_DIR/kit/$app/runtime.env" files=(-f "$COMPOSE_FILE")
  if [ "${PLATFORM_MODE:-0}" = "1" ]; then
    # Remote platform: no local kit file at all (the values are in dev.sh's memory).
    runtime_key=/nonexistent; deploy_key=/nonexistent
    runtime_env="$SCRIPT_DIR/.local/no-kit-env"
    [ -f "$runtime_env" ] || { : > "$runtime_env"; chmod 600 "$runtime_env"; }
    files+=(-f "$PLATFORM_OVERLAY")
  fi
  if [ -z "$app" ] || [ ! -f "$runtime_key" ] || [ ! -f "$deploy_key" ]; then
    [ -f "$SCRIPT_DIR/.local/no-kit-key" ] || { : > "$SCRIPT_DIR/.local/no-kit-key"; chmod 600 "$SCRIPT_DIR/.local/no-kit-key"; }
    [ -n "$app" ] && [ -f "$runtime_key" ] || runtime_key="$SCRIPT_DIR/.local/no-kit-key"
    [ -n "$app" ] && [ -f "$deploy_key" ] || deploy_key="$SCRIPT_DIR/.local/no-kit-key"
  fi
  APP_NAME="$app" \
  APP_IMAGE="$KIT_APP_PROJECT-backend" \
  AJNA_KIT_RUNTIME_ENV="$runtime_env" \
  AJNA_KIT_DEPLOY_ENV="$SCRIPT_DIR/.local/kit-deploy.env" \
  AJNA_KIT_RUNTIME_KEY="$runtime_key" \
  AJNA_KIT_DEPLOY_KEY="$deploy_key" \
  AJNA_LOCAL_CERTS="$certs" \
  AJNA_KIT_CA="$kit_ca" \
  AJNA_APP_NETWORK="$app_net" \
  AJNA_APP_NETWORK_EXTERNAL="$app_net_external" \
  AJNA_SDK_PATH="$AJNA_SDK_PATH" \
  AJNA_SDK_VERSION="$(local_pkg_version "$AJNA_SDK_PATH")" \
  AJNA_BRICKS_PATH="$AJNA_BRICKS_PATH" \
  AJNA_BRICKS_VERSION="$(local_pkg_version "$AJNA_BRICKS_PATH")" \
  LOCAL_PLUGINS_DIR="$lp" \
  UI_DIR="$UI_DIR" \
  UI_LOCK_HASH="$(ui_lock_hash)" \
  KIT_APP_PORT_BACKEND="$KIT_APP_PORT_BACKEND" \
  KIT_APP_PORT_UI="$KIT_APP_PORT_UI" \
  KIT_APP_CELL_ID="$KIT_APP_CELL_ID" \
  KIT_DOOR_ZONE="$KIT_DOOR_ZONE" \
    docker compose -p "$KIT_APP_PROJECT" "${files[@]}" "$@"
}

# ── Commands ──────────────────────────────────────────────────────────────────
cmd_setup() {
  section "First-time Setup"

  echo "1. Cloning missing repositories (SDK, UI, IbexDB local stack) ..."
  clone_repos "${SETUP_REPOS[@]}"
  # ibex-db-lambda may have just appeared — re-resolve so its paths/ports are known.
  resolve_ibex_paths
  for entry in "${SETUP_REPOS[@]}"; do
    repo_path="${entry%%|*}"
    [ -e "$repo_path/.git" ] && info "  $(basename "$repo_path") ✓" \
      || warn "  $(basename "$repo_path") — not cloned (check SSH access)"
  done

  echo ""
  echo "2. Setting up .env files ..."
  if [ ! -f "$BACKEND_ENV" ]; then
    cp "$BACKEND_ENV_EXAMPLE" "$BACKEND_ENV"
    info "Created .env from .env.example"
  else
    info ".env already exists ✓"
  fi

  if [ -d "$UI_DIR" ]; then
    if [ ! -f "$UI_ENV" ] && [ -f "$UI_ENV_EXAMPLE" ]; then
      cp "$UI_ENV_EXAMPLE" "$UI_ENV"
      info "Created ../${PROJECT_NAME}-ui/.env from .env.example"
    else
      info "../${PROJECT_NAME}-ui/.env already exists ✓"
    fi
  else
    warn "../${PROJECT_NAME}-ui not cloned yet — UI service won't start until you clone it:"
    warn "  git clone git@github.com:ajnacloud-ksj/${PROJECT_NAME}-ui.git $UI_DIR"
  fi

  echo ""
  info "Setup complete. Next steps:"
  echo "  1. Run: ./dev.sh start"
  echo "  2. Then: ./dev.sh deploy (on the kit its runner runs db_setup; ./dev.sh db-setup only with IBEX_MODE=remote)"
  echo ""
  echo "  No IbexDB key: the SDK is token only. See docs/LOCAL_DEV_TOKENS.md."
}

# Pull one repo: a FAST-FORWARD of its target branch, and nothing else. It never stashes, never
# switches branches and never merges, because the clones under IBEX_BASE are shared (other tools
# and sessions keep worktrees and work in them). Refused, with the reason, when:
#   - tracked files have local changes (commit or stash them yourself);
#   - the checkout is on another branch, or detached (a worktree on purpose);
#   - the branch has diverged from origin (no fast-forward).
# Untracked files (for example .claude/worktrees/) are left alone. Increments $_PULL_FAILED.
pull_repo() {
  local dir="$1" branch="$2" cur
  cur="$(git -C "$dir" symbolic-ref --quiet --short HEAD 2>/dev/null || echo "")"
  if [ -z "$cur" ]; then
    warn "  Detached HEAD (a worktree on a fixed commit?) — not pulled"
    _PULL_FAILED=$((_PULL_FAILED + 1)); return
  fi
  if [ "$cur" != "$branch" ]; then
    warn "  On branch '$cur', not '$branch' — not pulled (switch it yourself if you mean to)"
    _PULL_FAILED=$((_PULL_FAILED + 1)); return
  fi
  if [ -n "$(git -C "$dir" status --porcelain --untracked-files=no 2>/dev/null)" ]; then
    warn "  Local changes to tracked files — not pulled (commit or stash them first)"
    _PULL_FAILED=$((_PULL_FAILED + 1)); return
  fi
  if ! git -C "$dir" fetch --quiet origin "$branch" 2>/dev/null; then
    warn "  Could not fetch origin/$branch (network or SSH access?)"
    _PULL_FAILED=$((_PULL_FAILED + 1)); return
  fi
  if git -C "$dir" merge --ff-only --quiet FETCH_HEAD >/dev/null 2>&1; then
    info "  Up to date with origin/$branch ✓ ($(git -C "$dir" rev-parse --short HEAD))"
  else
    warn "  '$branch' has diverged from origin/$branch — not pulled (no fast-forward)"
    _PULL_FAILED=$((_PULL_FAILED + 1))
  fi
}

# Pull latest code for every repo onto its configured branch.
cmd_pull() {
  section "Pulling Latest Code"
  migrate_ibex_policy_dir
  _PULL_FAILED=0
  local entry repo_path remote branch name
  for entry in "${PULL_REPOS[@]}"; do
    IFS='|' read -r repo_path remote branch <<< "$entry"
    name="$(basename "$repo_path")"
    if [ ! -e "$repo_path/.git" ]; then
      warn "  $name — not cloned (run './dev.sh setup')"
      continue
    fi
    local pin
    pin="$(pinned_commit "$remote")" || exit 1
    if [ -n "$pin" ]; then
      info "  $name is pinned ($(pin_var "$remote")=${pin:0:12}) — not pulled"
      echo ""
      continue
    fi
    printf "${CYAN}── %s (→ %s) ──${NC}\n" "$name" "$branch"
    pull_repo "$repo_path" "$branch"
    echo ""
  done
  [ "${_PULL_FAILED:-0}" -eq 0 ] \
    && info "All repos up to date." \
    || warn "$_PULL_FAILED issue(s) — see warnings above (nothing was changed in those repos)."
}

# Pull all repos then rebuild + restart services.
cmd_update() {
  cmd_pull
  echo ""
  section "Restarting Services"
  cmd_restart "$@"
}

cmd_start() {
  # Parse args: an optional service name plus optional --local / --remote DB flag.
  local svc="" arg developer="" developer_flag=0 not_with="" mode="" as_role="" branch_flag=""
  for arg in "$@"; do
    case "$arg" in
      # Developer mode only (dev_branch.sh): the shared dev data, or the branch seen as a role.
      --shared) mode="--shared"; branch_flag="--shared" ;;
      --as=*)   as_role="${arg#--as=}"; branch_flag="--as"
                [ -n "$as_role" ] || { error "DEV_AS_ROLE_REFUSED: --as needs a role name (--as=<role>; see ./dev.sh roles)"; return 1; } ;;
      --local)  IBEX_MODE=local; not_with="--local" ;;
      --remote) IBEX_MODE=remote ;;
      --platform=*) AJNA_PLATFORM_HOST="${arg#--platform=}"; not_with="--platform" ;;
      --developer=*) developer="${arg#--developer=}"; developer_flag=1 ;;
      --developer) developer_flag=1 ;;
      *)        svc="$arg" ;;
    esac
  done
  # Developer mode (dev_session.sh): this app's backend and ui only, against cloud dev through the
  # deployed dev app's relay. No kit, no data service, no deploy: so never with --platform (or
  # AJNA_PLATFORM_HOST) or --local, and before every kit step below.
  if [ "$developer_flag" = "1" ]; then
    [ -z "${AJNA_PLATFORM_HOST:-}" ] || not_with="--platform (AJNA_PLATFORM_HOST)"
    if [ -n "$not_with" ]; then
      error "DEV_MODE_EXCLUSIVE: --developer does not go with $not_with: the developer mode runs no kit and no local data service; refused, nothing started"
      return 1
    fi
    dev_session_start "$developer" "$svc" "$mode" "$as_role"
    return
  fi
  if [ -n "$branch_flag" ]; then
    error "DEV_FLAG_NEEDS_DEVELOPER: $branch_flag is a flag of the developer mode: ./dev.sh start --developer $branch_flag; refused, nothing started"
    return 1
  fi
  if dev_session_active; then
    error "DEV_SESSION_ACTIVE: this checkout runs in the developer mode: ./dev.sh stop first, or start again with --developer=<door>"
    return 1
  fi
  # A kit start: the checkout is a kit checkout again (db-setup and reset-db are the kit's).
  dev_session_forget_stopped
  check_docker
  require_ibex_base || exit 1
  ensure_ghcr_login   # auth to ghcr.io so the private base image is pullable for the build
  # Auto-clone the SDK + UI if missing (the IbexDB stack is cloned by ibex_start),
  # so 'start' works even without a prior 'setup'. Run before check_env/check_sdk
  # so they see the freshly cloned directories.
  clone_repos "${APP_REPOS[@]}"
  sync_local_plugins   # derive bindings.dev.json from the plugins repo's plugins.json
  check_env
  check_sdk
  # Auto-run db setup only when it has NOT been done yet — tracked by a dedicated marker
  # that 'stop' never deletes.
  [ ! -f "$SETUP_MARKER" ] && _FIRST_START=1 || _FIRST_START=0
  # Every kit name (ports, the cell and its URLs, the keys) from the kit's table; then the app's
  # own old stack (the names before KIT_INSTANCE) stops the start, never deleted here.
  kit_names || exit 1
  kit_refuse_legacy || exit 1

  # Choose IbexDB backend: local stack (default/auto) or remote dev cluster.
  # IBEX_ENV_CHANGED is set by the inject/restore helpers when .env actually changes,
  # so we can force-recreate the backend below (Compose ignores env_file content changes).
  IBEX_ENV_CHANGED=0
  if [ -n "${AJNA_PLATFORM_HOST:-}" ]; then
    # Remote platform (dev_platform.sh): the platform machine's kit; no local data service, no
    # kit identities made here, no deploy key. Every check passes before compose runs.
    check_current
    platform_load "$AJNA_PLATFORM_HOST" || exit 1
    local_login_env_check
    BACKEND_FP="$(platform_fingerprint)"
    _FIRST_START=0   # the platform's runner deploys the app (db-setup refuses here)
  elif [ -z "$svc" ] || [ "$svc" = "backend" ]; then
    if ibex_use_local; then
      kit_start_env_check   # KIT_INSTANCE + AJNA_KIT_UI_MODE first (named refusals)
      KIT_LOCAL_START=1     # after the compose: a first start deploys + provisions the app
      check_current     # stale library or service checkouts stop the start
      kit_admin_key     # the local data service's admin key (this machine's one key)
      ibex_start        # auto-clones + boots the stack; refuses to go on without it
      ibex_inject_env   # points IBEX_API_URL at the local stack
      kit_running       # the kit's door answers, or the kit's up.sh starts it (named refusals)
      kit_setup         # the app's kit keys and env (token only: no key ever goes to the app)
      _FIRST_START=0    # the kit's runner owns db_setup (after the cockpit install)
      info "$DB_SETUP_RUNNERS_LINE"
      kit_runtime_env   # the kit's runtime env file (the scheduler's dispatch token) is there
      kit_record_settings_check   # APP_PREFIX, AJNA_DATA_AREA from the cockpit record (runtime.env)
      local_login_env_check   # no login/user-admin brick settings in .env (the kit gives them)
      kit_platform_url_check || exit 1   # no http:// platform URL in the app's env
      BACKEND_FP="$(backend_runtime_fingerprint)"   # what the backend runs against (see there)
    else
      info "IBEX_MODE=remote — using remote IbexDB from .env"
      ibex_restore_env  # ensure .env points at the remote dev cluster
    fi
  fi

  preflight_free_ports "$svc"   # clear STALE containers holding the ports being started

  info "Starting ${svc:-all services} ..."
  info "SDK path: $AJNA_SDK_PATH"

  # Force-recreate so the backend picks up an .env that ibex_inject/restore just changed
  # (Docker Compose does NOT recreate a running container when only env_file contents change).
  local recreate="" old_fp=""
  local BACKEND_FP_FILE="$SCRIPT_DIR/.local/backend-runtime.fp"
  [ "${IBEX_ENV_CHANGED:-0}" = "1" ] && { recreate="--force-recreate"; info "IbexDB env changed — recreating backend to apply it"; }
  if [ -n "${BACKEND_FP:-}" ]; then
    [ -f "$BACKEND_FP_FILE" ] && old_fp="$(cat "$BACKEND_FP_FILE")"
    if [ "$old_fp" != "$BACKEND_FP" ]; then
      recreate="--force-recreate"
      info "The data service or the kit's runtime identity changed — recreating the backend"
    fi
  fi
  # Remote platform: the backend starts ALONE first and gets the key and runtime env
  # (dev_platform.sh platform_up); only then the rest, which waits for a healthy backend. The
  # second `up` must not recreate the backend (its tmpfs would be empty again).
  if [ "${PLATFORM_MODE:-0}" = "1" ] && { [ -z "$svc" ] || [ "$svc" = "backend" ]; }; then
    platform_up || exit 1
    recreate=""
  fi
  if [ -n "$svc" ]; then
    dc up -d --build $recreate "$svc"
  else
    dc up -d --build $recreate
  fi
  # Recorded only after a successful up: a failed start recreates again next time.
  if [ -n "${BACKEND_FP:-}" ]; then
    mkdir -p "$SCRIPT_DIR/.local"
    ( umask 077; printf '%s\n' "$BACKEND_FP" > "$BACKEND_FP_FILE" )
  fi
  # The local kit: an app not yet provisioned is deployed and provisioned now (one ./dev.sh).
  if [ "${KIT_LOCAL_START:-0}" = "1" ] && { [ -z "$svc" ] || [ "$svc" = "backend" ]; }; then kit_first_deploy || exit 1; fi

  echo ""
  info "Services running:"
  echo "  Backend  →  http://${AJNA_BIND_ADDR:-localhost}:$PORT_BACKEND"
  echo "  UI       →  $(ui_local_url)"
  echo "  API docs →  http://${AJNA_BIND_ADDR:-localhost}:$PORT_BACKEND/docs"
  if [ "${PLATFORM_MODE:-0}" = "1" ]; then
    echo "  Platform →  https://cockpit.$PLATFORM_ZONE  (on $AJNA_PLATFORM_HOST)"
    echo "  The platform's door for this app needs this computer as its upstream:"
    echo "    backend $AJNA_BIND_ADDR:$PORT_BACKEND   ui $AJNA_BIND_ADDR:$PORT_UI"
  elif ibex_available; then
    echo "  IbexDB   →  $IBEX_DATA_URL  (the app's cell, through the kit's TLS door)"
    local s3="KIT_PORT_CELL${KIT_APP_CELL_N}_S3" console="KIT_PORT_CELL${KIT_APP_CELL_N}_CONSOLE"
    echo "  MinIO    →  http://localhost:${!s3:?kit_instance.py sets $s3}  (console: http://localhost:${!console:?kit_instance.py sets $console})"
  fi
  echo ""

  echo -e "${CYAN}── Dev login ──${NC}"
  echo "  UI       →  $(ui_local_url)"
  echo "  (open the tenant subdomain above — NOT plain localhost — so the app resolves your tenant)"
  echo "  Sign in  →  your own account at the org portal (no shared password; password sign-in is closed)"
  echo ""

  # Auto-run db setup only the first time (no setup marker yet). cmd_db_setup creates the
  # marker, so subsequent restarts skip this.
  if [ "${_FIRST_START:-0}" = "1" ]; then
    info "First start (no db-setup marker) — running database setup ..."
    # The containers are up either way; a failed setup is reported (and retried on the
    # next start, since no marker is written) instead of aborting `start` under set -e.
    if cmd_db_setup; then
      echo ""
      info "Database ready. You can re-run anytime: ./dev.sh db-setup"
    else
      warn "Containers are running, but the database is NOT set up yet — see the error above."
    fi
  fi

  info "More:"
  echo "  Rebuild:     ./dev.sh restart backend"
  echo "  DB setup:    ./dev.sh deploy on the kit (its runner); ./dev.sh db-setup only with IBEX_MODE=remote"
  # The one box to read (dev_dx.sh): also on the terminal when stdout is a pipe.
  dx_summary_box "$(dx_mode_label "$(dx_mode)")" "$(ui_local_url)" \
    "http://${AJNA_BIND_ADDR:-localhost}:$PORT_BACKEND" "$(dx_backend_health "$KIT_APP_PROJECT")" ""
}

cmd_stop() {
  local svc="${1:-}"
  check_docker
  if dev_session_active; then dev_session_stop "$svc"; return; fi
  if [ -n "$svc" ]; then
    info "Stopping $svc ..."
    dc stop "$svc"
  else
    info "Stopping all services ..."
    dc down
    ibex_restore_env
    # The kit's data cells are shared by every app and the kit (#111): an app never stops them.
    info "The kit's data cells keep running; stop them with ${IBEX_BASE:-\$IBEX_BASE}/ajna-cloud-bricks/local/down.sh"
  fi
}

cmd_restart() {
  # Extract the service (first non-flag arg) for stop; forward all args to start
  # so --local / --remote are honored.
  local svc="" arg developer="" developer_flag=0 branch_flag="" kept
  for arg in "$@"; do
    case "$arg" in
      --developer=*) developer="${arg#--developer=}"; developer_flag=1 ;;
      --developer) developer_flag=1 ;;
      --shared|--as=*) branch_flag="$arg" ;;
      --local|--remote|--platform=*) ;;
      *) svc="$arg" ;;
    esac
  done
  # A developer restart that the start would refuse for its door stops nothing.
  if [ "$developer_flag" = "1" ]; then dev_session_door_given "$developer" || return 1; fi
  # Developer mode: stop keeps the session, and the start goes on with the running session's door
  # (read BEFORE the stop removes its marker), so a restart with no developer flag needs no sign-in.
  if [ "$developer_flag" = "0" ] && dev_session_active; then
    set -- "$@" "--developer=$(cat "$DEV_SESSION_ACTIVE_FILE")"
  fi
  # ... and with the running session's data mode, when this command line names none (read
  # before the stop, like the door): a restart never moves a session to other data.
  if [ -z "$branch_flag" ] && dev_session_active && dev_session_door "$(cat "$DEV_SESSION_ACTIVE_FILE")"; then
    kept="$(dev_branch_restart_flags)"
    [ -z "$kept" ] || set -- "$@" "$kept"
  fi
  cmd_stop "$svc" || true
  cmd_start "$@"
}

# The roles that `start --developer --as=<role>` takes (dev_branch.sh): the app's own file, no call.
cmd_roles() {
  dev_branch_roles
}

# Developer mode: end the session at the cockpit and remove it from this computer.
cmd_signout() {
  local arg door=""
  for arg in "$@"; do
    case "$arg" in
      --developer=*) door="${arg#--developer=}" ;;
      --developer) ;;
      *) error "signout takes only --developer=<door> (got '$arg')"; return 1 ;;
    esac
  done
  if dev_session_active; then check_docker; fi
  dev_session_signout "$door"
}

# One merged, service-prefixed stream (dev_dx.sh dx_logs): the recent lines, or -f to follow.
cmd_logs() {
  check_docker
  dx_logs "$@"
}

# The checks before a start (dev_dx.sh dx_doctor); exit 1 on a FAIL line.
cmd_doctor() {
  dx_doctor "$@"
}

cmd_status() {
  check_docker
  if dev_session_active; then dev_session_status; return; fi
  kit_names || return 1
  local rc=0
  echo "Mode: $(dx_mode_label "$(dx_mode)")"
  dx_status_table "$KIT_APP_PROJECT" || rc=$?
  dx_status_sdk "$KIT_APP_PROJECT"
  echo ""
  info "Ports (the kit's, $KIT_INSTANCE):"
  echo "  Backend  →  http://${AJNA_BIND_ADDR:-localhost}:$PORT_BACKEND"
  echo "  UI       →  $(ui_local_url)"
  if ibex_available; then
    local s3="KIT_PORT_CELL${KIT_APP_CELL_N}_S3" console="KIT_PORT_CELL${KIT_APP_CELL_N}_CONSOLE"
    echo ""
    info "The app's data cell ($KIT_APP_CELL_ID):"
    dc_ibex ps
    echo "  IbexDB FastAPI  →  $IBEX_DATA_URL"
    echo "  MinIO API       →  http://localhost:${!s3:?kit_instance.py sets $s3}"
    echo "  MinIO Console   →  http://localhost:${!console:?kit_instance.py sets $console}"
  fi
  return "$rc"
}

cmd_build() {
  local svc="${1:-}"
  check_docker
  ensure_ghcr_login   # auth to ghcr.io so the private base image is pullable for the build
  kit_names || return 1
  if [ -n "$svc" ]; then
    info "Building $svc ..."
    dc build "$svc"
  else
    info "Building all images ..."
    dc build
  fi
}

# Wait until the backend answers GET /health (the app's own route). A restart returns before
# local_start.sh has installed the SDK and the bricks, so a command run at once would use the
# image's baked copies. Not healthy in time is an error, never a silent go-ahead.
BACKEND_WAIT_S="${BACKEND_WAIT_S:-90}"
# The kit's origin secret for a DIRECT call to the backend (the proxy stamps it on /api/*), read
# from the app's runtime.env and never printed; empty with no kit (remote mode: the SDK checks none).
kit_origin_secret() {
  local file
  if [ "${PLATFORM_MODE:-0}" = "1" ]; then   # the platform's kit, in memory (dev_platform.sh)
    awk -v k=AJNA_ORIGIN_VERIFY_SECRET= 'index($0, k) == 1 { print substr($0, length(k) + 1); exit }' <<< "$PLATFORM_RUNTIME_ENV" | tr -d ' '
    return 0
  fi
  file="$KIT_KEYS_DIR/kit/$(kit_app)/runtime.env"
  [ -r "$file" ] || return 0
  _env_val AJNA_ORIGIN_VERIFY_SECRET "$file" | tr -d ' '
}

# GET the backend's /health directly; with the kit's origin secret it sends the origin header,
# passed to curl through a file descriptor so the secret is in no process list and no log.
backend_health() {
  local secret
  secret="$(kit_origin_secret)"
  if [ -n "$secret" ]; then
    curl -sf -H @<(printf 'X-Ajna-Origin-Verify: %s\n' "$secret") "http://${AJNA_BIND_ADDR:-localhost}:$PORT_BACKEND/health"
  else
    curl -sf "http://${AJNA_BIND_ADDR:-localhost}:$PORT_BACKEND/health"
  fi
}

wait_backend() {
  local waited=0
  until backend_health &>/dev/null; do
    if [ "$waited" -ge "$BACKEND_WAIT_S" ]; then
      error "The backend is not healthy on http://${AJNA_BIND_ADDR:-localhost}:$PORT_BACKEND/health after ${BACKEND_WAIT_S}s. Check: ./dev.sh logs backend"
      return 1
    fi
    sleep 1; waited=$((waited+1))
  done
}

cmd_db_setup() {
  # Developer mode: the cockpit applies the schema to the developer's branch (dev_branch.sh).
  if dev_session_active; then dev_branch_db_setup; return; fi
  # ... and after ./dev.sh stop it is refused by name: never the kit path below (dev_session.sh).
  if dev_session_stopped; then dev_session_stopped_refusal db-setup; return; fi
  if [ -n "${AJNA_PLATFORM_HOST:-}" ]; then
    error "Remote platform: the platform host's runner deploys this app (./dev.sh deploy there); no deploy key comes to this computer"
    return 1
  fi
  # The kit path: the runner owns db_setup. Refused by name, one line, nothing run.
  if ibex_use_local; then
    error "$DB_SETUP_RUNNERS_LINE"
    return 1
  fi
  kit_names || return 1
  wait_backend || return 1
  local tenant
  tenant=$(_env_val TENANT_ID "$BACKEND_ENV" | tr -d ' ')
  if [ -z "$tenant" ]; then
    warn "TENANT_ID not set in .env — set it to your dev tenant, then: ./dev.sh db-setup"
    return 1
  fi
  info "Database setup for tenant: $tenant"

  # db-setup is DEPLOY-actor work (contract section 14 (a)): the SDK's provision CLI runs the
  # app's own `_provision` in-process as the deploy actor, the same step the backend build runs.
  # It runs in the one-shot `deploy` service, which alone has the deploy key: the running
  # backend has only its runtime key.
  local provision_out
  [ -f "$KIT_KEYS_DIR/kit/$(kit_app)/deploy.pem" ] || { error "No deploy kit key: run ./dev.sh start first"; return 1; }
  kit_deploy_env   # the login brick's settings for the deploy step (never the dispatch token)
  provision_out=$(dc run --rm --no-deps -T deploy \
    python -m ajna_cloud.provision_cli --handler src.app:lambda_handler \
      --tenant "$tenant" --action db_setup 2>/dev/null | tail -1 || true)
  # `|| true`: the CLI exits 1 on a failed setup, and under pipefail the assignment would end
  # dev.sh SILENTLY here. The answer line is printed and judged below instead.
  echo "  $provision_out"

  # Only mark setup done on a reported success: the marker suppresses the retry on every later
  # start, so a silent failure would leave the tables uncreated.
  if ! grep -qE '"status": ?"ok"' <<< "$provision_out"; then
    error "db-setup did not report success — not marking it done. Check: ./dev.sh logs backend"
    return 1
  fi
  touch "$SETUP_MARKER"   # mark setup done so it isn't re-run on every restart
}

# A local DEPLOY, as the cloud's push deploy: the local runner (ajna-cloud-bricks local/, the
# CodeBuild stand-in) records the build at this checkout's HEAD and tells the local cockpit, which
# then runs its own deploy path (db_setup, service users, register_jobs) through the runner.
# COMMITTED code only, as in the cloud: a dirty tree is refused (a local commit is enough, no
# push). The runner's deploy token stays in its file; it is never echoed or logged.
# The app's part of the kit seed, after its deploy (the platform part is up.sh's): the kit's
# OWN step provisions THIS app (record + dev door, provision, data area, its tenant in the org,
# its grants), idempotent, ending "PROVISION OK <app>". A remote platform's kit owns
# provisioning there, so --platform mode never calls it.
kit_provision() {
  local app="$1" prov="$IBEX_BASE/ajna-cloud-bricks/local/provision.sh" rc=0
  if [ "${PLATFORM_MODE:-0}" = "1" ]; then
    info "The platform's kit provisions $app (--platform mode): no local provision"
    return 0
  fi
  [ -x "$prov" ] || { error "KIT_CHECKOUT_MISSING: $prov is not there (the kit checkout under IBEX_BASE); refused"; return 1; }
  info "Provisioning $app on the kit ($prov) ..."
  KIT_INSTANCE="$KIT_INSTANCE" AJNA_LOCAL_ZONE="${AJNA_LOCAL_ZONE:-}" "$prov" --app "$app" || rc=$?
  if [ "$rc" != "0" ]; then
    error "KIT_PROVISION_FAILED: the kit's provision.sh exited $rc (its refusal is above); refused"; return 1
  fi
}

cmd_deploy() {
  kit_names || return 1
  # The kit instance's runner (its port from the kit's table).
  local LOCAL_RUNNER_URL="http://127.0.0.1:${KIT_PORT_RUNNER:?kit_instance.py sets KIT_PORT_RUNNER}"
  local app dirty token_file answer code
  app="$(kit_app)" || return 1
  dirty="$(git -C "$SCRIPT_DIR" status --porcelain 2>/dev/null)" || { error "$SCRIPT_DIR is not a git checkout"; return 1; }
  if [ -n "$dirty" ]; then
    error "Deploy runs COMMITTED code: commit your changes first (a local commit is enough). Uncommitted:"
    awk 'NR <= 10' <<< "$dirty" >&2
    return 1
  fi
  token_file="$KIT_KEYS_DIR/runner_deploy_token"
  [ -s "$token_file" ] || { error "No local runner token at $token_file (the local stack's gen_local.py makes it)"; return 1; }
  wait_backend || return 1
  info "Deploying $app at $(git -C "$SCRIPT_DIR" rev-parse --short HEAD) through the local runner ..."
  answer="$(curl -sS -m 900 -X POST "$LOCAL_RUNNER_URL/v1/deploy" \
    -H @<(printf 'Authorization: Bearer %s\n' "$(cat "$token_file")") \
    -H 'Content-Type: application/json' -d "{\"app\":\"$app\",\"env\":\"dev\"}" \
    -w '\n%{http_code}' 2>&1 || true)"
  code="${answer##*$'\n'}"
  echo "  ${answer%$'\n'*}"
  case "$code" in
    2??) info "Deploy accepted (HTTP $code)." ;;
    *) error "The local runner refused or failed the deploy (HTTP ${code:-none})."; return 1 ;;
  esac
  # The runner records the deploy BEFORE it answers, so the kit's provision finds it.
  kit_provision "$app" || return 4   # 4: the provision failed (named above), not the deploy
}

# One ./dev.sh start leaves the app usable: on the local kit, a first start (the kit's
# provision.sh --status answers 3: not yet provisioned) deploys the app, and the deploy
# provisions it. Already provisioned (0): nothing. Any other answer is the kit's named refusal.
kit_first_deploy() {
  local app prov="$IBEX_BASE/ajna-cloud-bricks/local/provision.sh" st=0 rc=0 dirty
  app="$(kit_app)" || return 1
  [ -x "$prov" ] || { error "KIT_CHECKOUT_MISSING: $prov is not there (the kit checkout under IBEX_BASE); refused"; return 1; }
  KIT_INSTANCE="$KIT_INSTANCE" AJNA_LOCAL_ZONE="${AJNA_LOCAL_ZONE:-}" "$prov" --app "$app" --status || st=$?
  case "$st" in
    0) info "$app is provisioned on this kit"; return 0 ;;
    3) ;;
    *) error "the kit's provision.sh --status exited $st (its refusal is above); refused"; return 1 ;;
  esac
  dirty="$(git -C "$SCRIPT_DIR" status --porcelain 2>/dev/null)" || { error "$SCRIPT_DIR is not a git checkout"; return 1; }
  if [ -n "$dirty" ]; then
    error "KIT_FIRST_DEPLOY_DIRTY: the app is not yet deployed on this kit and the deploy runs committed code: commit first (a local commit is enough), then ./dev.sh start"
    return 1
  fi
  info "$app is not yet deployed on this kit: deploying it (then the kit provisions it) ..."
  cmd_deploy || rc=$?
  case "$rc" in
    0) return 0 ;;
    4) return 1 ;;   # KIT_PROVISION_FAILED, named by kit_provision
    *) error "KIT_FIRST_DEPLOY_FAILED: the first deploy of $app on this kit failed (above); refused"; return 1 ;;
  esac
}

# Wipe local IbexDB data (MinIO warehouse + Iceberg catalog) and rebuild a fresh DB.
# Local-only — does NOT touch the remote dev cluster. The volumes are the app's cell's
# (its compose project, from the kit's table).
# `reset-db --data-only`: wipe, then start the data service ONLY. A fresh local stack starts in
# this order: the data service, the cockpit's seed (PLATFORM_BOOTSTRAP), then the apps
# (./dev.sh start --local). So no kit identities, no app container and no db-setup run here.
cmd_reset_db() {
  # Developer mode: no local database to wipe; the cockpit empties the developer's own branch,
  # then the schema and the seed go in again (dev_branch.sh).
  if dev_session_active; then dev_branch_reset "$@"; return; fi
  # ... and after ./dev.sh stop it is refused by name: the kit path below DELETES the local
  # data service's volumes, which is never what "reset my branch" means (dev_session.sh).
  if dev_session_stopped; then dev_session_stopped_refusal reset-db; return; fi
  local data_only=0
  case "${1:-}" in
    "") ;;
    --data-only) data_only=1 ;;
    *) error "reset-db: unknown option '$1' (only --data-only)"; return 1 ;;
  esac
  check_docker
  kit_names || return 1   # the cell's names, and the app's ports (the cell's port-squat check)
  warn "RESET: deleting ALL local IbexDB data: the MinIO warehouse, the Iceberg catalog, and the"
  warn "       data service's side-state (identities, keys, namespace owners in DynamoDB Local)."
  warn "       A partial reset would leave side-state that names tables that no longer exist."
  warn "       This is local-only — the remote dev cluster is untouched."
  ibex_stop   # frees the volumes
  local removed=0 v held="" holders vols
  # Every volume of the data service's compose project (minio, catalog, DynamoDB, the KEK; the
  # KEK is made again by kek-init at start), by label, so a new volume is never missed.
  # A failed listing is an error, never "already clean".
  vols="$(docker volume ls -q --filter "label=com.docker.compose.project=$KIT_APP_CELL_PROJECT")" \
    || { error "reset-db: could not list the local IbexDB volumes (is Docker up?); nothing was removed"; return 1; }
  # A container of ANOTHER project can mount one of these volumes (the local kit's scheduler
  # mounts ibex_kek): Docker then refuses the removal. Name every holder BEFORE anything is
  # removed, so a reset is all or nothing (never a partial wipe that calls itself complete).
  for v in $vols; do
    holders="$(docker ps -a --filter "volume=$v" --format '{{.Names}}' 2>/dev/null | tr '\n' ' ')"
    [ -n "${holders// /}" ] && held="$held $v (held by: ${holders% })"
  done
  if [ -n "$held" ]; then
    error "reset-db: these volumes are still held by containers, so nothing was removed:$held"
    error "  Remove those containers first (docker rm <name>; a running one: stop it first), then reset again."
    return 1
  fi
  for v in $vols; do
    docker volume rm "$v" >/dev/null || { error "reset-db: could not remove volume $v; the reset stopped"; return 1; }
    info "removed volume $v"; removed=$((removed+1))
  done
  [ "$removed" -eq 0 ] && info "no local IbexDB volumes present (already clean)"
  rm -f "$SETUP_MARKER"       # force a fresh db-setup on the next start
  if [ "$data_only" = "1" ]; then
    IBEX_MODE=local
    check_current               # the same checks as a start, before the data service runs
    kit_admin_key
    ibex_start
    info "Local IbexDB reset: the data service runs on empty volumes; no app was started."
    info "Next: the cockpit's seed (PLATFORM_BOOTSTRAP), then: ./dev.sh start --local"
    return 0
  fi
  info "Rebooting local stack on a fresh DB ..."
  cmd_start --local           # recreates the stack on empty volumes (the kit's runner runs db_setup)
  info "Local IbexDB reset complete."
}

# ── Entry point ───────────────────────────────────────────────────────────────
CMD="${1:-help}"
shift || true
case "$CMD" in
  setup)    cmd_setup ;;
  pull)     cmd_pull ;;
  update)   cmd_update   "$@" ;;
  start)    cmd_start    "$@" ;;
  stop)     cmd_stop     "${1:-}" ;;
  signout)  cmd_signout  "$@" ;;
  restart)  cmd_restart  "$@" ;;
  logs)     cmd_logs     "$@" ;;
  status)   cmd_status ;;
  build)    cmd_build    "${1:-}" ;;
  db-setup) cmd_db_setup ;;
  deploy)   cmd_deploy ;;
  reset-db) cmd_reset_db "$@" ;;
  doctor)   cmd_doctor   "$@" ;;
  roles)    cmd_roles ;;
  help|*)
    echo ""
    echo "Usage: $0 <command> [service] [--local|--remote]"
    echo ""
    echo "Commands:"
    echo "  setup              First-time setup: clone all repos (SDK, UI, IbexDB stack), copy .env"
    echo "  pull               Pull latest code in all repos onto their configured branches"
    echo "  update [svc]       Pull all repos + rebuild & restart services"
    echo "  start  [svc]       Build and start (all, or: backend | ui)"
    echo "                     On the kit (local mode) export first: KIT_INSTANCE (main|kit2),"
    echo "                     AJNA_KIT_UI_MODE (bundle|dev), IBEX_BASE (the platform checkouts);"
    echo "                     AJNA_LOCAL_ZONE if the kit is not on localtest.me. dev.sh starts"
    echo "                     the kit (its up.sh) when its door does not answer."
    echo "                     With AJNA_KIT_UI_OVERLAY=on also AJNA_UI_BUILD (a built ui checkout)."
    echo "                     The kit needs these checkouts: under IBEX_BASE ajna-cockpit/"
    echo "                     ajna-cockpit-backend and ajna-cockpit-ui, ibex-scheduler,"
    echo "                     ajna-app-infra, ajna-cloud-bricks; and ~/ajna/apps/portal/"
    echo "                     portal-backend and portal-ui (or PORTAL_BACKEND_PATH/PORTAL_UI_PATH)."
    echo "  stop   [svc]       Stop (all or one service). Developer mode: keeps your sign-in"
    echo "  signout            Developer mode: end your session (the next start signs in)"
    echo "  restart [svc]      Stop + start (developer mode: keeps your sign-in and its door)"
    echo "  logs [backend|ui|all] [-f] [--since 10m] [--tail N] [--errors]"
    echo "                     One merged stream: the last 200 lines (-f follows); --errors keeps"
    echo "                     the error lines and whole tracebacks (paste them in a bug report)"
    echo "  status             Mode, URLs, the health of each container (docker inspect), SDK"
    echo "  doctor [--developer]  Checks: Docker, compose, ghcr, arch, ports, opener, .env keys, SDK"
    echo "  roles              Developer mode: the roles that start --developer --as=<role> takes"
    echo "  build  [svc]       Rebuild image(s) without starting"
    echo "  db-setup           Database setup with IBEX_MODE=remote only (on the kit the runner runs it: ./dev.sh deploy)"
    echo "                     Developer mode: send src/schemas to your branch now (the cockpit applies them)"
    echo "  deploy             Local deploy of the COMMITTED HEAD via the local runner and cockpit"
    echo "  reset-db           Wipe local IbexDB data (volumes) + rebuild fresh — local only"
    echo "                     Developer mode: empty YOUR OWN branch, then its schema and seed again"
    echo "                     (it asks first; --yes answers for a script)"
    echo "  reset-db --data-only  Wipe, then start ONLY the data service (the cockpit seeds next)"
    echo ""
    echo "IbexDB backend selection (start/restart/update):"
    echo "  --local            Force the local IbexDB stack (auto-clones it if missing)"
    echo "  --remote           Force the remote dev cluster (IBEX_API_URL from .env)"
    echo "  (default 'auto')   Use the local stack when present/cloneable, else remote"
    echo ""
    echo "Developer mode (start/restart): this app's backend and ui only, against cloud dev:"
    echo "  --developer=https://<your-organisation>.<app>.<zone>"
    echo "                     The address you open this app at in your browser, in YOUR organisation."
    echo "                     No address is committed: --developer alone is refused."
    echo "                     No kit, no AWS access. The first start shows a match number and opens"
    echo "                     the sign-in page: type the number there. Your sign-in adds this computer."
    echo "                     stop keeps your sign-in: the next start in the session needs none."
    echo "                     signout ends it. A session that ended or was refused: a new sign-in."
    echo "                     DATA: your own branch of the cloud dev data (only you work in it). The"
    echo "                     cockpit applies src/schemas to it at a start when they changed (no build)."
    echo "                     A branch has rows, table descriptions and files only: jobs, notifications,"
    echo "                     connections, roles, exports and the audit log need --shared."
    echo "  --shared           With --developer=<address>: the shared dev data, with the developer role."
    echo "  --as=<role>        With --developer=<address>: your branch seen as that role (see: roles)."
    echo "                     Not with --platform or --local. Loopback only. Ports: 8000 and 5173,"
    echo "                     or the next free ones (AJNA_DEV_PORT_BACKEND, AJNA_DEV_PORT_UI)."
    echo ""
    echo "Per-repo branches for pull/update (override via env var):"
    echo "  ajna-cloud-sdk → \$SDK_BRANCH (main)         ibex-db-lambda → \$IBEX_DB_BRANCH (develop)"
    echo "  ibex-policy-lib → \$IBEX_POLICY_BRANCH (main)     ibex-query-engine-lib → \$IBEX_QE_BRANCH (main)"
    echo "  ${PROJECT_NAME}-ui → \$UI_BRANCH (develop)          ${PROJECT_NAME}-backend → \$SELF_BRANCH (develop)"
    echo "  pull only fast-forwards: a repo with local changes, on another branch or diverged is left as it is."
    echo ""
    echo "Environment variables:"
    echo "  IBEX_MODE          auto (default) | local | remote — same as the flags above"
    echo "  AJNA_SDK_PATH      Path to ajna-cloud-sdk clone (default: <root>/ibex/ajna-cloud-sdk)"
    echo "  IBEX_LAMBDA_PATH   Override path to ibex-db-lambda clone"
    echo "                     When used locally, dev.sh boots MinIO + Iceberg + FastAPI and"
    echo "                     points IBEX_API_URL at the local stack (zero latency)."
    echo ""
    ;;
esac
