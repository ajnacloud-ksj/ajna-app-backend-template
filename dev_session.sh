# shellcheck shell=bash
# The DEVELOPER mode of dev.sh (sourced by dev.sh; never run on its own).
#
# An app developer runs only this app's backend and UI here, with hot reload. The platform stays
# in cloud dev: the cockpit, the sign-in and the data service. The developer has no AWS access, no
# kit and no platform checkout (design v3.1; spec 3.4 and 6).
#
#   ./dev.sh start --developer                       (the app's own door: .ajna/dev-door)
#   ./dev.sh start --developer=https://<devorg>.<app>.<zone>
#
# How it works:
#   * THE MACHINE KEY. One P-256 key for this machine, made here with openssl, owner-only
#     (0600 in a 0700 folder), in ${XDG_CONFIG_HOME:-$HOME/.config}/ajna/dev-session. It signs
#     each request to the relay of the deployed dev app. The private key never leaves this
#     machine: openssl reads it by file name, so it is in no argument, no container and no log.
#   * PAIRING. A start with no usable stored session shows a match number and opens the door's
#     consent page. The developer signs in there (MFA) and confirms only if the page shows the same
#     number. dev.sh asks for the result with signed requests: no listener on this machine.
#   * STOP AND SIGNOUT (owner, 2026-12-13). `./dev.sh stop` stops the containers and the refresher
#     and KEEPS the sealed session beside the key: the next start within the session's life uses it
#     again with no sign-in (restart too). `./dev.sh signout` ends it at the cockpit and removes it.
#     A stored session that is over or refused gives one line and a new pairing.
#   * THE DOOR. Only https://<devorg>.<this app>.<zone>, with the zone in the committed list
#     .ajna/dev-door-zones (no setting changes it). An answer for another organisation or another
#     app's scope is refused as a whole.
#   * THE SEALED BLOB. The relay answers with a sealed blob that only the deployed app can open.
#     It stays beside the key (0600, replaced by write-then-rename). Each token answer has a new
#     blob. The blob goes to the relay on curl's STDIN only, and never into a container.
#   * THE SESSION TOKEN. A data session token lives 5 minutes, so a background loop gets a new one
#     every 240 s. Each one goes into every running backend container of this app on `docker exec`
#     STDIN, into a tmpfs (dev_platform.sh _platform_put), without the blob. Nothing `docker inspect`
#     shows holds it.
#   * ONE LOOP. Two checkouts of the app share one loop (a mkdir lock beside the key), because
#     the grant has one holder: a second caller would make the cockpit close the session.
#
# Safety: the mode refuses any bind address but 127.0.0.1, refuses an .env that holds an app
# identity, opens only the door's own consent page, and writes only values it checked into the
# compose overlay. The compose mounts an EMPTY file where the kit key is and sets no cockpit
# credential: a developer machine holds no app identity.

# The relay side (the contract, the key, the signed request, the answer checks, the pairing).
# shellcheck source=dev_session_lib.sh
. "${BASH_SOURCE[0]%/*}/dev_session_lib.sh"
# The developer's data branch (the mode, the schema, the roles).
# shellcheck source=dev_branch.sh
. "${BASH_SOURCE[0]%/*}/dev_branch.sh"

# ── The checks before anything starts ──────────────────────────────────────────────────────────
# A shell trace would print the session: no command of this mode runs under one.
_dev_no_trace() {
  case "$-" in
    *x*) error "DEV_TRACE_REFUSED: the developer mode does not run under a shell trace (bash -x): a trace would print the session"; return 1 ;;
  esac
}

# The local app has no sign-in page: each request is the developer's. So it is published on the
# loopback address only (the compose default). Any other address is refused, an empty one too.
dev_session_bind_check() {
  if [ "${AJNA_BIND_ADDR-$DEV_SESSION_BIND_ADDR}" != "$DEV_SESSION_BIND_ADDR" ]; then
    error "DEV_BIND_ADDR_REFUSED: AJNA_BIND_ADDR='${AJNA_BIND_ADDR-}': the developer mode publishes on $DEV_SESSION_BIND_ADDR only (unset AJNA_BIND_ADDR); refused, nothing started"
    return 1
  fi
}

# The door's zone is a listed zone, or below one (mini.samagra.cloud is below samagra.cloud).
_dev_zone_listed() {
  local zone="$1" line label='[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?'
  [ -f "$DEV_SESSION_ZONES_FILE" ] || return 1
  while IFS= read -r line || [ -n "$line" ]; do
    [[ "$line" =~ ^($label)(\.$label)+$ ]] || continue
    if [ "$zone" = "$line" ] || [ "${zone%".$line"}" != "$zone" ]; then return 0; fi
  done < "$DEV_SESSION_ZONES_FILE"
  return 1
}

# The door: https://<devorg>.<app>.<zone>, lower case, no port and no path. Its host is what each
# signature names; its first label is the developer organisation; its second label is this app
# (APP_NAME, the app's registry id: the same value the backend checks the session's scope with).
dev_session_door() {
  local door="$1" label='[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?' app rest
  if ! [[ "$door" =~ ^https://($label)(\.$label)+$ ]]; then
    error "DEV_DOOR_REFUSED: --developer must be https://<devorg>.<app host> (lower case, no port, no path), got '$door'"
    return 1
  fi
  app="$(kit_app)" || return 1
  [[ "$app" =~ ^[a-z0-9][a-z0-9-]{0,62}$ ]] \
    || { error "APP_NAME must be the app's registry id (got '$app')"; return 1; }
  DEV_SESSION_HOST="${door#https://}"
  DEV_SESSION_DOOR="$door"
  DEV_SESSION_BASE_URL="$door"
  DEV_SESSION_ORG="${DEV_SESSION_HOST%%.*}"
  # The door is <devorg>.<app>.<zone>: the data service of an answer must be a host of that zone.
  DEV_SESSION_ZONE="${DEV_SESSION_HOST#*.}"; DEV_SESSION_ZONE="${DEV_SESSION_ZONE#*.}"
  if ! [[ "$DEV_SESSION_ZONE" =~ ^($label)(\.$label)+$ ]]; then
    error "DEV_DOOR_REFUSED: --developer must be https://<devorg>.<app>.<zone> (the zone has two labels or more), got '$door'"
    DEV_SESSION_HOST=""
    return 1
  fi
  rest="${DEV_SESSION_HOST#*.}"
  if [ "${rest%%.*}" != "$app" ]; then
    error "DEV_DOOR_REFUSED: --developer must be a door of THIS app, https://<devorg>.$app.<zone>, got '$door'"
    DEV_SESSION_HOST=""
    return 1
  fi
  if ! _dev_zone_listed "$DEV_SESSION_ZONE"; then
    error "DEV_DOOR_ZONE_REFUSED: the zone $DEV_SESSION_ZONE of '$door' is not in this app's list of developer zones (${DEV_SESSION_ZONES_FILE#"$SCRIPT_DIR/"}, a committed file); refused"
    DEV_SESSION_HOST=""
    return 1
  fi
  DEV_SESSION_APP="$app"
  # The scope a token answer must name: the data service's rule for an app's namespace.
  DEV_SESSION_SCOPE="app:$DEV_SESSION_ORG:${app//[^a-zA-Z0-9_]/_}"
  DEV_SESSION_BLOB_FILE="$DEV_SESSION_DIR/$app.$DEV_SESSION_ORG.blob"
  DEV_SESSION_MODE_FILE="$DEV_SESSION_DIR/$app.$DEV_SESSION_ORG.mode"
  DEV_SESSION_LOOP_LOCK="$DEV_SESSION_DIR/$app.$DEV_SESSION_ORG.loop.lock"
  DEV_SESSION_CALL_LOCK="$DEV_SESSION_DIR/$app.$DEV_SESSION_ORG.call.lock"
}

# A later command (stop, logs, status) finds the door of the running session in its marker file.
_dev_resume() {
  [ -n "$DEV_SESSION_HOST" ] && return 0
  [ -f "$DEV_SESSION_ACTIVE_FILE" ] \
    || { error "No developer session is active in this checkout (./dev.sh start --developer=https://<devorg>.<app host>)"; return 1; }
  dev_session_door "$(cat "$DEV_SESSION_ACTIVE_FILE")"
}

dev_session_active() {
  [ -f "$DEV_SESSION_ACTIVE_FILE" ]
}

dev_session_env_check() {
  local name bad=0
  for name in $DEV_SESSION_ENV_REFUSED; do
    if grep -E "^[[:space:]]*(export[[:space:]]+)?${name}[[:space:]]*=" "$BACKEND_ENV" >/dev/null 2>&1; then
      error "DEV_ENV_HAS_APP_IDENTITY: $BACKEND_ENV sets $name: a developer computer holds no app identity and no edge secret; remove the line"
      bad=1
    fi
  done
  [ "$bad" -eq 0 ]
}

# The compose reads the backend .env (env_file), and a fresh checkout has none: make it from the
# committed .env.example, as check_env does for the other start. It holds no app id (that is
# .ajna/app-name). The ui's .env is not needed here: the compose sets the ui's API settings itself.
dev_session_env_file() {
  [ -f "$BACKEND_ENV" ] && return 0
  [ -f "$BACKEND_ENV_EXAMPLE" ] \
    || { error "DEV_ENV_EXAMPLE_MISSING: neither $BACKEND_ENV nor $BACKEND_ENV_EXAMPLE exists: restore .env.example from the repo (git checkout .env.example); refused"; return 1; }
  info ".env not found: creating it from .env.example ..."
  cp "$BACKEND_ENV_EXAMPLE" "$BACKEND_ENV" || { error "DEV_ENV_NOT_WRITTEN: could not write $BACKEND_ENV; refused"; return 1; }
}

# In a subshell that runs compose: take away each name of the refused list that this shell has, so
# no cloud runtime name and no app identity of the developer's other work reaches a container. The
# developer's own shell keeps its settings, and nothing is said.
_dev_unset_refused() {
  local name pattern
  for pattern in $DEV_SESSION_ENV_REFUSED; do
    while IFS= read -r name; do
      if [[ "$name" =~ ^${pattern}$ ]]; then unset "$name"; fi
    done < <(compgen -e)
  done
}

# The default door of this app: the one line of its committed door file.
_dev_default_door() {
  local line door=""
  if [ -f "$DEV_SESSION_DOOR_FILE" ]; then
    while IFS= read -r line || [ -n "$line" ]; do
      line="${line//[[:space:]]/}"
      case "$line" in "" | "#"*) continue ;; esac
      door="$line"
      break
    done < "$DEV_SESSION_DOOR_FILE"
  fi
  if [ -z "$door" ] || [ "$door" = "$DEV_SESSION_DOOR_NOT_SET" ]; then
    error "DEV_DOOR_NOT_SET: this app has no developer door yet: put https://<devorg>.<app>.<zone> in ${DEV_SESSION_DOOR_FILE#"$SCRIPT_DIR/"} (one line, committed), or give --developer=<door>"
    return 1
  fi
  printf '%s\n' "$door"
}

# The local page's host: <devorg>.<app>-<16 hex>.localhost. The hex is new at each start and the
# same for the life of that start, so the page's cookie belongs to a name that no other local
# service has. The organisation stays the FIRST label: the UI reads it there.
_dev_local_new() {
  local hex
  hex="$(openssl rand -hex 8)" && [[ "$hex" =~ ^[0-9a-f]{16}$ ]] \
    || { error "Developer session: could not make the local host name (openssl rand)"; return 1; }
  mkdir -p "$SCRIPT_DIR/.local"
  printf '%s\n' "$hex" > "$DEV_SESSION_LOCAL_FILE"
}

_dev_local_host() {
  local hex
  hex="$(cat "$DEV_SESSION_LOCAL_FILE" 2>/dev/null || true)"
  [[ "$hex" =~ ^[0-9a-f]{16}$ ]] || return 1
  printf '%s\n' "$DEV_SESSION_ORG.$DEV_SESSION_APP-$hex.$DEV_SESSION_LOCAL_ZONE"
}

_dev_project() {
  printf '%s\n' "$DEV_SESSION_APP$DEV_SESSION_PROJECT_INFIX$(printf '%s' "$SCRIPT_DIR" | _sha256 | cut -c1-8)"
}

# Something listens on this loopback port.
_dev_port_busy() {
  (exec 3<>"/dev/tcp/$DEV_SESSION_BIND_ADDR/$1") 2>/dev/null
}

# The first free port from $1 up that is not $2.
_dev_free_port() {
  local port="$1" tries=0
  while [ "$tries" -lt "$DEV_SESSION_PORT_TRIES" ]; do
    if [ "$port" != "${2:-}" ] && ! _dev_port_busy "$port"; then printf '%s\n' "$port"; return 0; fi
    port=$((port + 1)); tries=$((tries + 1))
  done
  return 1
}

# The ports of this start. The developer's own (AJNA_DEV_PORT_*) are used as they are. Else a
# checkout whose containers run keeps its ports; else the usual ports, or the next free ones when
# another checkout (or another program) has them: said in one line.
_dev_pick_ports() {
  local backend ui
  if [ -z "${AJNA_DEV_PORT_BACKEND:-}" ] && [ -z "${AJNA_DEV_PORT_UI:-}" ]; then
    if [ -f "$DEV_SESSION_PORTS_FILE" ] \
       && [ -z "$(docker ps -q --filter "label=com.docker.compose.project=$(_dev_project)" 2>/dev/null)" ]; then
      rm -f "$DEV_SESSION_PORTS_FILE"
    fi
    if [ ! -f "$DEV_SESSION_PORTS_FILE" ]; then
      if ! backend="$(_dev_free_port "$DEV_SESSION_DEFAULT_PORT_BACKEND")" \
         || ! ui="$(_dev_free_port "$DEV_SESSION_DEFAULT_PORT_UI" "$backend")"; then
        error "DEV_PORT_REFUSED: no free port near $DEV_SESSION_DEFAULT_PORT_BACKEND and $DEV_SESSION_DEFAULT_PORT_UI: set AJNA_DEV_PORT_BACKEND and AJNA_DEV_PORT_UI"
        return 1
      fi
      mkdir -p "$SCRIPT_DIR/.local"
      printf '%s %s\n' "$backend" "$ui" > "$DEV_SESSION_PORTS_FILE"
      if [ "$backend" != "$DEV_SESSION_DEFAULT_PORT_BACKEND" ] || [ "$ui" != "$DEV_SESSION_DEFAULT_PORT_UI" ]; then
        info "Developer session: the usual ports are in use, so this checkout uses backend $backend and ui $ui"
      fi
    fi
  fi
  dev_session_ports
}

dev_session_ports() {
  local chosen_backend="" chosen_ui=""
  if [ -f "$DEV_SESSION_PORTS_FILE" ]; then read -r chosen_backend chosen_ui < "$DEV_SESSION_PORTS_FILE" || true; fi
  PORT_BACKEND="${AJNA_DEV_PORT_BACKEND:-${chosen_backend:-$DEV_SESSION_DEFAULT_PORT_BACKEND}}"
  PORT_UI="${AJNA_DEV_PORT_UI:-${chosen_ui:-$DEV_SESSION_DEFAULT_PORT_UI}}"
  if ! [[ "$PORT_BACKEND" =~ ^[1-9][0-9]{1,4}$ ]] || ! [[ "$PORT_UI" =~ ^[1-9][0-9]{1,4}$ ]] || [ "$PORT_BACKEND" = "$PORT_UI" ]; then
    error "DEV_PORT_REFUSED: AJNA_DEV_PORT_BACKEND and AJNA_DEV_PORT_UI must be two different port numbers (no leading zero)"
    return 1
  fi
}

# The image the backend builds on. Not set: the compose file's own (the released base image). Set:
# that ONE image, named aloud at the start. It is for a proof of an SDK that has no release yet
# (a base image built from an SDK commit: the app still runs the libraries BAKED in its image).
dev_session_base_image() {
  local ref="${AJNA_DEV_BASE_IMAGE:-}"
  local re='^[a-z0-9][a-z0-9._-]*(:[0-9]{1,5})?(/[a-z0-9][a-z0-9._-]*)*(:[A-Za-z0-9_][A-Za-z0-9_.-]{0,127})?(@sha256:[0-9a-f]{64})?$'
  DEV_SESSION_BASE_IMAGE=""
  [ -n "$ref" ] || return 0
  if [ "${#ref}" -gt 255 ] || ! [[ "$ref" =~ $re ]]; then
    error "DEV_BASE_IMAGE_REFUSED: AJNA_DEV_BASE_IMAGE is not an image reference (name[:tag][@sha256:digest])"
    return 1
  fi
  DEV_SESSION_BASE_IMAGE="$ref"
  warn "DEV_BASE_IMAGE: the backend builds on $ref (AJNA_DEV_BASE_IMAGE), not on the compose file's base image"
}

# ── The compose: an overlay with checked, non-secret settings ──────────────────────────────────
dev_session_write_overlay() {
  local hosts local_host
  dev_session_ports || return 1
  local_host="$(_dev_local_host)" || { error "Developer session: this start has no local host name"; return 1; }
  dev_session_base_image || return 1
  # The UI's proxy calls backend:<port>; the container's health check calls localhost:<port>.
  hosts="backend:$DEV_SESSION_CONTAINER_PORT,localhost:$DEV_SESSION_CONTAINER_PORT"
  mkdir -p "$SCRIPT_DIR/.local"
  rm -f "$DEV_SESSION_OVERLAY"
  (
    umask 077
    {
      echo "# Written by dev.sh (developer mode). Non-secret settings only: the session token reaches"
      echo "# the container on docker exec stdin (dev_session.sh dev_session_deliver)."
      echo "services:"
      echo "  backend:"
      if [ -n "$DEV_SESSION_BASE_IMAGE" ]; then
        echo "    build:"
        echo "      args:"
        echo "        BASE_IMAGE: \"$DEV_SESSION_BASE_IMAGE\""
      fi
      echo "    environment:"
      echo "      AJNA_DEVELOPER_MODE: \"on\""
      echo "      AJNA_DEV_SESSION_FILE: $DEV_SESSION_DROP/$DEV_SESSION_FILE_NAME"
      echo "      AJNA_DEV_ALLOWED_HOSTS: \"$hosts\""
      echo "      AJNA_DEV_ALLOWED_ORIGINS: \"http://$local_host:$PORT_UI\""
      echo "      APP_NAME: \"$DEV_SESSION_APP\""
      echo "      IBEX_API_URL: \"$DEV_SESSION_API_URL\""
      # The relay's cockpit, the ONE source of this address (ajna-cloud-sdk DEV_COCKPIT_URL_MISMATCH).
      # Compose: an override's environment: wins over env_file:, so the app's .env (the local
      # kit's cockpit) loses.
      echo "      COCKPIT_API_URL: \"$DEV_SESSION_COCKPIT_URL\""
      echo "      IBEX_CELL_ID: \"$DEV_SESSION_CELL_ID\""
      echo "    labels:"
      echo "      $DEV_SESSION_LABEL: \"$(_dev_label_value)\""
      echo "    tmpfs:"
      echo "      - $DEV_SESSION_DROP:mode=0700"
      echo "    volumes:"
      echo "      - ./local_dev_session.sh:/var/task/local_dev_session.sh:ro"
      echo "  ui:"
      echo "    environment:"
      echo "      VITE_HMR_CLIENT_PORT: \"$PORT_UI\""
    } > "$DEV_SESSION_OVERLAY"
  )
}

_dev_empty_file() {
  [ -f "$1" ] || { : > "$1"; chmod 600 "$1"; }
}

# docker compose for the developer mode: the template's compose with the overlay. Where the kit
# mounts its key, its env file, its CA and the platform checkouts, this mode mounts EMPTY
# placeholders: the app runs the libraries of its image, trusts the public roots, and holds no key.
dev_session_dc() {
  local local_dir="$SCRIPT_DIR/.local" empty="$SCRIPT_DIR/.local/dev-session-empty" project lp="$PLUGINS_DIR"
  _dev_resume || return 1
  dev_session_ports || return 1
  project="$(_dev_project)"
  mkdir -p "$empty/sdk" "$empty/bricks" "$empty/certs"
  _dev_empty_file "$local_dir/no-kit-key"
  _dev_empty_file "$local_dir/no-kit-env"
  if [ -d "$lp" ]; then lp="$(cd "$lp" && pwd)"; else lp="./local-plugins"; fi
  (
  _dev_unset_refused
  APP_NAME="$DEV_SESSION_APP" \
  APP_IMAGE="$project-backend" \
  AJNA_BIND_ADDR="$DEV_SESSION_BIND_ADDR" \
  AJNA_KIT_RUNTIME_ENV="$local_dir/no-kit-env" \
  AJNA_KIT_DEPLOY_ENV="$local_dir/no-kit-env" \
  AJNA_KIT_RUNTIME_KEY="$local_dir/no-kit-key" \
  AJNA_KIT_DEPLOY_KEY="$local_dir/no-kit-key" \
  AJNA_LOCAL_CERTS="$empty/certs" \
  AJNA_KIT_CA="public-roots" \
  AJNA_APP_NETWORK="${project}_default" \
  AJNA_APP_NETWORK_EXTERNAL="false" \
  AJNA_SDK_PATH="$empty/sdk" \
  AJNA_BRICKS_PATH="$empty/bricks" \
  LOCAL_PLUGINS_DIR="$lp" \
  UI_DIR="$UI_DIR" \
  UI_LOCK_HASH="$(ui_lock_hash)" \
  KIT_APP_PORT_BACKEND="$PORT_BACKEND" \
  KIT_APP_PORT_UI="$PORT_UI" \
  KIT_APP_CELL_ID="set-in-the-overlay" \
  KIT_DOOR_ZONE="$DEV_SESSION_LOCAL_ZONE" \
    docker compose -p "$project" -f "$COMPOSE_FILE" -f "$DEV_SESSION_OVERLAY" "$@"
  )
}

# The label value of this machine's backends: app, organisation and the first 16 hex of the
# machine key's fingerprint. On a Docker daemon that more than one person uses, another person's
# container of the same app has another key, so it never gets this machine's token.
_dev_label_value() {
  [[ "$DEV_SESSION_FP" =~ ^[0-9a-f]{64}$ ]] || return 1
  printf '%s\n' "$DEV_SESSION_APP.$DEV_SESSION_ORG.${DEV_SESSION_FP:0:16}"
}

# The running backend containers of this app, organisation and machine key, of every checkout:
# by label, and only in a compose project that this mode names (<app>-dev-<8 hex>).
_dev_backends() {
  local value cid project listed
  value="$(_dev_label_value)" || return 1
  listed="$(docker ps --filter "label=$DEV_SESSION_LABEL=$value" \
    --filter "label=com.docker.compose.service=backend" \
    --format '{{.ID}} {{.Label "com.docker.compose.project"}}')" || return 1
  while read -r cid project; do
    if [[ "$project" =~ ^"$DEV_SESSION_APP$DEV_SESSION_PROJECT_INFIX"[0-9a-f]{8}$ ]]; then printf '%s\n' "$cid"; fi
  done <<< "$listed"
}

# The running backend of THIS checkout only (its compose project, <app>-dev-<8 hex of the path>):
# with two worktrees, a start waits on its own backend, never on the other checkout's.
_dev_own_backends() {
  local value
  value="$(_dev_label_value)" || return 1
  docker ps --filter "label=$DEV_SESSION_LABEL=$value" \
    --filter "label=com.docker.compose.service=backend" \
    --filter "label=com.docker.compose.project=$(_dev_project)" --format '{{.ID}}'
}

# A backend container that exits at its start (state not running, or restarted already): its
# compose restart policy brings it back, so the start would see only a failed handover. Then its
# OWN last error lines are shown (DEV_SDK_TOO_OLD is local_start.sh's line, not dev.sh's).
_dev_backend_exiting() {
  local state
  state="$(docker inspect -f '{{.State.Status}} {{.RestartCount}}' "$1" 2>/dev/null)" || state="gone 0"
  [ "${state%% *}" != "running" ] || [ "${state#* }" != "0" ]
}

_dev_backend_errors() {
  error "DEV_BACKEND_EXITING: the backend container exits at its start; its last error lines:"
  dx_container_last_errors "$1" >&2
  error "  More: ./dev.sh logs backend --errors; checks: ./dev.sh doctor --developer; refused"
}

# Hand the session (the token answer without the blob) to each running backend, on stdin. Never
# with no answer loaded: an empty session file would end the running backend's session.
dev_session_deliver() {
  local cids cid failed=0
  [ -n "${DEV_SESSION_ANSWER:-}" ] \
    || { error "DEV_SESSION_NO_ANSWER: no session answer is loaded, so nothing is handed over"; return 1; }
  cids="$(_dev_backends)" || { error "Developer session: could not list the backend containers (docker ps)"; return 1; }
  for cid in $cids; do
    _platform_put "$cid" "$DEV_SESSION_FILE_NAME" "$DEV_SESSION_ANSWER" \
      || { warn "Developer session: could not hand the session to container $cid"; failed=1; }
  done
  [ "$failed" -eq 0 ]
}

# The FIRST handover at start: the backend just started, and under emulation (an arm64 image on
# an amd64 machine) it can take a while to show in `docker ps`. Wait for it, then hand over. Never
# skip silently: no backend means the container would wait out its session time for nothing.
DEV_SESSION_DELIVER_WAIT_S="${DEV_SESSION_DELIVER_WAIT_S:-120}"
DEV_SESSION_DELIVER_POLL_S="${DEV_SESSION_DELIVER_POLL_S:-2}"
dev_session_deliver_first() {
  local cids="" waited=0
  while :; do
    cids="$(_dev_own_backends)" || { error "Developer session: could not list the backend containers (docker ps)"; return 1; }
    [ -n "$cids" ] && break
    if [ "$waited" -ge "$DEV_SESSION_DELIVER_WAIT_S" ]; then
      error "DEV_BACKEND_NOT_FOUND: no running backend container of this computer after ${DEV_SESSION_DELIVER_WAIT_S}s, so the session was not handed over. Check: docker ps -a, then ./dev.sh logs backend; refused"
      return 1
    fi
    sleep "$DEV_SESSION_DELIVER_POLL_S"
    waited=$((waited + DEV_SESSION_DELIVER_POLL_S))
  done
  if _dev_backend_exiting "${cids%%$'\n'*}"; then _dev_backend_errors "${cids%%$'\n'*}"; return 1; fi
  if ! dev_session_deliver; then
    if _dev_backend_exiting "${cids%%$'\n'*}"; then _dev_backend_errors "${cids%%$'\n'*}"; fi
    return 1
  fi
}

# Wait until the backend container reports healthy (its compose health check), before the ui
# starts and the page opens. Docker's own status: no port or address of this mode is assumed. An
# emulated backend (arm64 image on amd64) starts several times slower, hence the long default.
DEV_SESSION_HEALTH_WAIT_S="${DEV_SESSION_HEALTH_WAIT_S:-300}"
DEV_SESSION_HEALTH_POLL_S="${DEV_SESSION_HEALTH_POLL_S:-2}"
dev_session_wait_healthy() {
  local cids cid state status health waited=0
  cids="$(_dev_own_backends)" || { error "Developer session: could not list the backend containers (docker ps)"; return 1; }
  cid="${cids%%$'\n'*}"
  [ -n "$cid" ] || { error "DEV_BACKEND_NOT_FOUND: no running backend container of this computer. Check: docker ps -a, then ./dev.sh logs backend; refused"; return 1; }
  info "Developer session: waiting for the backend to be healthy (up to ${DEV_SESSION_HEALTH_WAIT_S}s)"
  while :; do
    state="$(docker inspect -f '{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}}' "$cid" 2>/dev/null)" || state=""
    status="${state%% *}"; health="${state#* }"
    if [ "$status" != "running" ]; then
      error "DEV_BACKEND_NOT_RUNNING: the backend container is '${status:-gone}', not running. Check: ./dev.sh logs backend; refused"
      error "  Its last error lines:"
      dx_container_last_errors "$cid" >&2
      return 1
    fi
    [ "$health" = "healthy" ] && return 0
    if [ "$waited" -ge "$DEV_SESSION_HEALTH_WAIT_S" ]; then
      error "DEV_BACKEND_NOT_HEALTHY: the backend is not healthy after ${DEV_SESSION_HEALTH_WAIT_S}s (health: ${health:-none}). Check: ./dev.sh logs backend; refused"
      error "  Its last error lines:"
      dx_container_last_errors "$cid" >&2
      return 1
    fi
    sleep "$DEV_SESSION_HEALTH_POLL_S"; waited=$((waited + DEV_SESSION_HEALTH_POLL_S))
  done
}

# Open the entry address with the one-use secret in NO process argument: the secret is in an
# owner-only page file (in a new 0700 folder) that sends the browser on, and the opener gets the
# file's name. The page and its folder are removed after DEV_SESSION_ENTER_PAGE_S, and when the
# remover is stopped first. Returns 1 when this machine has no opener (nothing stays then).
_dev_open_entry() {
  local url="$1" dir page
  dir="$(umask 077 && mktemp -d "${TMPDIR:-/tmp}/ajna-dev-enter.XXXXXXXX")" && [ -d "$dir" ] || return 1
  page="$dir/enter.html"
  ( umask 077
    printf '<!doctype html>\n<meta charset="utf-8">\n<meta name="referrer" content="no-referrer">\n<meta http-equiv="refresh" content="0;url=%s">\n<title>Your local app opens</title>\n' "$url" > "$page" ) \
    || { rm -rf "$dir"; return 1; }
  if ! _dev_open "$page"; then
    rm -rf "$dir"
    return 1
  fi
  ( trap 'rm -rf "$dir"' EXIT; trap 'exit 0' HUP INT TERM; sleep "$DEV_SESSION_ENTER_PAGE_S" ) < /dev/null > /dev/null 2>&1 &
}

# The local page's one-use secret: into this checkout's backend on stdin, then the browser opens
# the entry address (the SDK sets the page's cookie from it and deletes the secret).
_dev_enter() {
  local cid secret url local_host
  local_host="$(_dev_local_host)" || { error "Developer session: this start has no local host name"; return 1; }
  cid="$(dev_session_dc ps -q backend)" && [ -n "$cid" ] \
    || { error "Developer session: the backend container is not running"; return 1; }
  secret="$(openssl rand -hex 32)" && [[ "$secret" =~ ^[0-9a-f]{64}$ ]] || return 1
  _platform_put "$cid" "$DEV_SESSION_ENTER_NAME" "$secret" || return 1
  url="http://$local_host:$PORT_UI$DEV_SESSION_ENTER_PATH"
  # The secret is in the address by design (one use). It is printed only on a machine with no
  # opener, where the developer must open it by hand.
  if _dev_open_entry "$url?k=$secret"; then
    info "Developer session: your local app opens in the browser ($url, with a one-use secret)"
  else
    info "Developer session: open your local app with this address (it works one time): $url?k=$secret"
  fi
}

# ── The refresher ──────────────────────────────────────────────────────────────────────────────
# When a process started, as one word: with its id it names ONE process (an id alone is used again
# after a restart of the machine). Linux: field 22 of /proc/<pid>/stat; macOS: ps lstart.
_dev_proc_start() {
  if [ -r "/proc/$1/stat" ]; then
    sed -E 's/^.*\) //' "/proc/$1/stat" 2>/dev/null | awk '{ print $20 }'
  else
    ps -o lstart= -p "$1" 2>/dev/null | tr -s ' ' '_'
  fi
}

# The refresher's process id, when the lock names a process that still runs; else nothing.
_dev_loop_pid() {
  local entry pid stamp
  entry="$(cat "$DEV_SESSION_LOOP_LOCK/pid" 2>/dev/null || true)"
  pid="${entry%%|*}"; stamp="${entry#*|}"
  [[ "$pid" =~ ^[0-9]+$ ]] && [ -n "$stamp" ] && kill -0 "$pid" 2>/dev/null \
    && [ "$(_dev_proc_start "$pid")" = "$stamp" ] && printf '%s\n' "$pid"
}

_dev_tell() {
  echo "$1"
  # The loop's output is its log file: say the line on the developer's terminal too.
  if [ ! -t 1 ]; then { echo "$1" > /dev/tty; } 2>/dev/null || true; fi
}

# A new token every DEV_SESSION_REFRESH_S, to every running backend. It ends, with one line, when
# the session time is over, on a final refusal, or when the relay gave no answer for too long.
dev_session_loop() {
  local rc failed_s=0 wait="$DEV_SESSION_REFRESH_S"
  while :; do
    sleep "$wait"
    if [ "$(date +%s)" -ge "$DEV_SESSION_EXP" ]; then
      _dev_blob_remove
      _dev_tell "$(_dev_refusal_line "$DEV_SESSION_CODE_EXPIRED")"
      return 0
    fi
    rc=0
    # The mode is read at each round: a later start of this app can have chosen another one.
    if ! dev_branch_load; then
      _dev_tell "Developer session: the stored data mode of this session is gone, so no new token is asked. Run ./dev.sh start --developer=$DEV_SESSION_DOOR again."
      return 0
    fi
    dev_session_token || rc=$?
    case "$rc" in
      0) failed_s=0; wait="$DEV_SESSION_REFRESH_S"
         dev_session_deliver || true ;;
      2) _dev_tell "$(_dev_refusal_line "$DEV_SESSION_REFUSAL")"
         return 0 ;;
      3) _dev_tell "Developer session: the relay's answer could not be used. Run ./dev.sh start --developer=$DEV_SESSION_DOOR again."
         return 0 ;;
      *) if _dev_in "$DEV_SESSION_REFUSAL" "$DEV_SESSION_CODES_NO_RETRY"; then
           _dev_tell "Developer session: the refresher ends: the refusal above does not change with another try. Run ./dev.sh start --developer=$DEV_SESSION_DOOR again after it is solved."
           return 0
         fi
         wait="${DEV_SESSION_WAIT_S:-$DEV_SESSION_RETRY_S}"; failed_s=$((failed_s + wait))
         if [ "$failed_s" -ge "$DEV_SESSION_GIVE_UP_S" ]; then
           _dev_tell "Developer session: no answer from $DEV_SESSION_DOOR for ${DEV_SESSION_GIVE_UP_S}s. Run ./dev.sh start --developer=$DEV_SESSION_DOOR again."
           return 0
         fi ;;
    esac
  done
}

# Start the loop in the background, once for all checkouts of this app and organisation: the
# mkdir lock beside the key names the loop's process. A lock of a dead process is taken.
dev_session_spawn() {
  local lock="$DEV_SESSION_LOOP_LOCK" pid_file="$DEV_SESSION_PID_FILE" pid
  if ! mkdir "$lock" 2>/dev/null; then
    pid="$(_dev_loop_pid || true)"
    # A lock with no process yet, made in the last minute, is a refresher that starts now.
    if [ -n "$pid" ] || { [ ! -s "$lock/pid" ] && [ -z "$(find "$lock" -maxdepth 0 -mmin +1 2>/dev/null)" ]; }; then
      info "Developer session: the refresher already runs (process ${pid:-starting}): one for all checkouts"
      return 0
    fi
    rm -f "$lock/pid" "$lock/pid.self" "$lock/pid.part"
    rmdir "$lock" 2>/dev/null || true
    mkdir "$lock" 2>/dev/null || { info "Developer session: the refresher already runs"; return 0; }
  fi
  mkdir -p "$SCRIPT_DIR/.local"
  ( umask 077 && : >> "$DEV_SESSION_LOG" ) && chmod 600 "$DEV_SESSION_LOG"
  (
    umask 077
    trap '' HUP
    # This subshell's own process id (bash 3.2 has no BASHPID): the parent of a child it starts.
    # Not in a $(...): there the parent would be the substitution's own process.
    sh -c 'echo "$PPID"' > "$lock/pid.self"
    read -r me < "$lock/pid.self"
    rm -f "$lock/pid.self"
    me="$me|$(_dev_proc_start "$me")"
    # At the end, remove the lock only when it still names this process.
    trap 'if [ "$(cat "$lock/pid" 2>/dev/null)" = "$me" ]; then rm -f "$lock/pid" "$lock/pid.self" "$pid_file"; rmdir "$lock" 2>/dev/null || true; fi' EXIT
    printf '%s\n' "$me" > "$lock/pid.part" && mv "$lock/pid.part" "$lock/pid"
    printf '%s\n' "${me%%|*}" > "$pid_file"
    dev_session_loop
  ) < /dev/null >> "$DEV_SESSION_LOG" 2>&1 &
  info "Developer session: a new token every ${DEV_SESSION_REFRESH_S}s (log: $DEV_SESSION_LOG)"
}

# ── start, stop, status ────────────────────────────────────────────────────────────────────────
dev_session_start() {
  # $3: empty for the developer's own branch (the default), or --shared; $4: the --as role.
  local door="$1" svc="${2:-}" mode="$DEV_SESSION_MODE_BRANCH" as_role="${4:-}"
  case "${3:-}" in
    "") ;;
    --shared) mode="$DEV_SESSION_MODE_SHARED" ;;
    *) error "DEV_MODE_REFUSED: the developer mode takes --shared or no data flag (got '${3:-}')"; return 1 ;;
  esac
  case "$svc" in
    "" | backend | ui) ;;
    *) error "The developer mode starts backend and ui only (got '$svc')"; return 1 ;;
  esac
  _dev_no_trace || return 1
  dev_session_bind_check || return 1
  if [ -z "$door" ]; then door="$(_dev_default_door)" || return 1; fi
  dev_session_door "$door" || return 1
  dev_branch_choose "$mode" "$as_role" || return 1
  dev_session_ports || return 1
  dev_session_env_check || return 1
  dev_session_env_file || return 1
  check_docker
  ensure_ghcr_login
  if [ "$svc" != "backend" ] && [ ! -e "$UI_DIR/.git" ]; then
    clone_repos "$UI_DIR|git@github.com:ajnacloud-ksj/${PROJECT_NAME}-ui.git|$UI_BRANCH"
    [ -d "$UI_DIR" ] || { error "DEV_UI_MISSING: $UI_DIR is missing and could not be cloned (your GitHub access to ${PROJECT_NAME}-ui)"; return 1; }
  fi
  if [ "$svc" = "ui" ]; then
    dev_session_active || { error "The developer mode's ui needs the backend first: ./dev.sh start --developer=$door"; return 1; }
    # The ui alone: never recreate the backend that holds the session (--no-deps). Nothing is
    # handed over: the backend keeps its session, and no key or answer is loaded on this path.
    dev_session_dc up -d --build --no-deps ui || return 1
    return
  fi
  dev_session_key || return 1
  dev_branch_same_as_running || return 1
  _dev_pick_ports || return 1
  dev_session_obtain || return 1
  # The refresher and each later command read the mode beside the session.
  dev_branch_store || return 1
  # The session end (a unix time, no secret) for ./dev.sh status (dev_dx.sh).
  mkdir -p "$SCRIPT_DIR/.local"
  printf '%s\n' "$DEV_SESSION_EXP" > "$DX_SESSION_EXP_FILE"
  _dev_local_new || return 1
  dev_session_write_overlay || return 1
  printf '%s\n' "$DEV_SESSION_DOOR" > "$DEV_SESSION_ACTIVE_FILE"
  dev_session_forget_stopped   # the session runs again: db-setup and reset-db are the branch's
  # Branch mode: the cockpit applies the app's schema when its hash changed (dev_branch.sh). A
  # failure stops the start: the backend would run on tables that are not the code's.
  dev_branch_sync || return 1
  # The backend starts ALONE first: its start waits for the session file, and the UI waits for
  # a healthy backend (the same order as dev_platform.sh platform_up).
  dev_session_dc up -d --build --force-recreate --no-deps backend \
    || { error "Developer session: the backend did not start"; return 1; }
  dev_session_deliver_first || return 1
  dev_session_wait_healthy || return 1
  if [ -z "$svc" ]; then
    # The ui ALONE (--no-deps): a plain `up --build` may recreate the backend (an emulated
    # arm64 build on an amd64 machine is not byte-identical), and a new container has an empty
    # session folder. Then hand the session over again, in case anything did recreate it.
    dev_session_dc up -d --build --no-deps ui || { error "Developer session: the ui did not start (./dev.sh logs)"; return 1; }
    dev_session_deliver || warn "Developer session: the session could not be handed over again (the refresher retries)"
  fi
  dev_session_spawn
  # A new branch gets the app's seed rows (dev_branch.sh): after the refresher runs (a failed seed
  # leaves a backend that keeps its session), and with a NEW token, because the build and the
  # wait above can take longer than a token lives.
  dev_branch_seed_at_start || return 1
  echo ""
  info "Developer mode: $DEV_SESSION_APP in the developer organisation $DEV_SESSION_ORG (data: cloud dev, through $DEV_SESSION_DOOR)"
  info "$(dev_branch_summary)"
  # The one box to read (dev_dx.sh): also on the terminal when stdout is a pipe. The UI name is
  # new at each start; ./dev.sh stop keeps the session, ./dev.sh signout ends it.
  dx_summary_box "$(dx_mode_label developer)" "http://$(_dev_local_host):$PORT_UI" \
    "http://localhost:$PORT_BACKEND" "$(dx_backend_health "$(_dev_project)")" "$(dx_session_end_text "$DEV_SESSION_EXP")"
  # A new backend container has an empty tmpfs: a new entry secret, and the page opens again.
  _dev_enter
}

dev_session_stop() {
  local svc="${1:-}" others exp
  _dev_no_trace || return 1
  _dev_resume || return 1
  if [ -n "$svc" ]; then
    dev_session_dc stop "$svc"
    return
  fi
  # stop KEEPS the sealed session on this computer (owner, 2026-12-13): the next start within the
  # session's life uses it again with no sign-in. `./dev.sh signout` ends it.
  exp="$(cat "$DX_SESSION_EXP_FILE" 2>/dev/null || true)"
  dev_session_dc down || warn "Developer session: docker compose down failed; the refresher stops all the same"
  # The checkout stays a DEVELOPER checkout after the stop (written before the running
  # session's marker goes): db-setup and reset-db must not take the kit path now.
  printf '%s\n' "$DEV_SESSION_DOOR" > "$DEV_SESSION_STOPPED_FILE"
  rm -f "$DEV_SESSION_ACTIVE_FILE" "$DEV_SESSION_OVERLAY" "$DEV_SESSION_PORTS_FILE" "$DEV_SESSION_LOCAL_FILE" "$DX_SESSION_EXP_FILE"
  dev_session_key || warn "Developer session: this computer's key could not be read"
  others="$(_dev_backends 2>/dev/null || true)"
  if [ -n "$others" ]; then
    info "Developer session: another checkout's backend still runs, so the session and its refresher stay"
    return 0
  fi
  _dev_stop_refresher || { error "Developer session: the refresher is NOT stopped (run ./dev.sh stop again)"; return 1; }
  info "Developer session: stopped. Your sign-in stays on this computer (it ends $(dx_session_end_text "$exp")): the next ./dev.sh start --developer needs no sign-in. To end it now: ./dev.sh signout"
}

# Stop the refresher of this app and organisation. The call lock FIRST: a refresher is never
# stopped between its token call and the new blob.
_dev_stop_refresher() {
  local pid
  _dev_call_lock || return 1
  pid="$(_dev_loop_pid || true)"
  [ -z "$pid" ] || kill "$pid" 2>/dev/null || true
  rm -f "$DEV_SESSION_LOOP_LOCK/pid" "$DEV_SESSION_LOOP_LOCK/pid.self" "$DEV_SESSION_LOOP_LOCK/pid.part" "$DEV_SESSION_PID_FILE"
  rmdir "$DEV_SESSION_LOOP_LOCK" 2>/dev/null || true
  _dev_call_unlock
}

# ./dev.sh signout [--developer=<door>]: end the session at the cockpit and remove it from this
# computer. A running developer session of this checkout stops first. The door: the running
# session's, else the one given, else the app's committed door. The computer's key stays.
dev_session_signout() {
  local door="${1:-}" others
  _dev_no_trace || return 1
  if dev_session_active; then
    _dev_resume || return 1
    if [ -n "$door" ] && [ "$door" != "$DEV_SESSION_DOOR" ]; then
      error "DEV_SIGNOUT_DOOR_DIFFERS: this checkout runs a session of $DEV_SESSION_DOOR, not $door: ./dev.sh signout with no door ends it; refused, nothing changed"
      return 1
    fi
    dev_session_stop || return 1
  elif [ -z "$DEV_SESSION_HOST" ]; then
    if [ -z "$door" ]; then door="$(_dev_default_door)" || return 1; fi
    dev_session_door "$door" || return 1
  fi
  if [ ! -e "$DEV_SESSION_BLOB_FILE" ]; then
    rm -f "$DEV_SESSION_MODE_FILE"
    info "Developer session: no session of $DEV_SESSION_APP in $DEV_SESSION_ORG on this computer: nothing to end"
    return 0
  fi
  dev_session_key || return 1
  others="$(_dev_backends 2>/dev/null || true)"
  [ -z "$others" ] || warn "Developer session: another checkout's backend of $DEV_SESSION_APP still runs; it loses its session in 5 minutes or less"
  _dev_stop_refresher || { error "Developer session: the refresher is NOT stopped, so the session is NOT ended (run ./dev.sh signout again)"; return 1; }
  # The token in a running container ends in 5 minutes or less.
  _dev_end_stored || return 1
  # The data mode belongs to the session that is over (the branch itself stays at the cockpit).
  rm -f "$DEV_SESSION_MODE_FILE"
  info "Developer session: signed out. The session is ended and removed from this computer; the next start signs in"
}

dev_session_status() {
  local pid rc=0
  _dev_no_trace || return 1
  _dev_resume || return 1
  dev_session_ports || return 1
  echo "Mode: $(dx_mode_label developer)"
  dx_status_table "$(_dev_project)" || rc=$?
  dx_status_sdk "$(_dev_project)"
  echo ""
  info "Developer mode: $DEV_SESSION_APP in $DEV_SESSION_ORG, through $DEV_SESSION_DOOR"
  echo "  Backend  →  http://localhost:$PORT_BACKEND"
  echo "  UI       →  http://$(_dev_local_host || echo "<not started>"):$PORT_UI"
  echo "  Ends     →  $(dx_session_end_text "$(cat "$DX_SESSION_EXP_FILE" 2>/dev/null || true)")"
  if dev_branch_load 2>/dev/null; then
    if [ "$DEV_SESSION_MODE" = "$DEV_SESSION_MODE_SHARED" ]; then echo "  Data     →  the shared dev data (--shared)"
    else echo "  Data     →  your own branch${DEV_SESSION_AS_ROLE:+, seen as the role $DEV_SESSION_AS_ROLE}"; fi
  fi
  pid="$(_dev_loop_pid || true)"
  if [ -n "$pid" ]; then
    echo "  Session  →  the refresher runs (process $pid)"
  else
    echo "  Session  →  the refresher does NOT run: ./dev.sh start --developer=$DEV_SESSION_DOOR"
    [ ! -s "$DEV_SESSION_LOG" ] || echo "  Last line of its log: $(awk 'END { print }' "$DEV_SESSION_LOG")"
  fi
  return "$rc"
}
