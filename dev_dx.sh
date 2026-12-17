# shellcheck shell=bash
# The developer experience of dev.sh (sourced by dev.sh; never run on its own).
#
#   ./dev.sh status                                       mode, URLs, health per service, SDK
#   ./dev.sh logs [backend|ui|all] [-f] [--since D] [--tail N] [--errors]
#   ./dev.sh doctor [--developer]                         the checks before a start
#
# and the summary box at the end of each start. Every state comes from Docker itself (docker ps,
# docker inspect), never from a file that remembers it. A missing tool or a failed check is said by
# name with the next step; nothing is guessed.
#
# THE TERMINAL LINE. An important line (the match number, the summary box) goes to stdout AND,
# when stdout is not a terminal (| tee, | grep, a log file), to the terminal (DX_TTY, /dev/tty), or
# to stderr when there is no terminal. A pipe never hides it again (2026-12-12).

DX_TTY="${DX_TTY:-/dev/tty}"
# Where the WSL check reads the kernel name (a test names another file).
DX_PROC_VERSION="${DX_PROC_VERSION:-/proc/version}"
# The session end of the developer mode (a unix time, not a secret) for ./dev.sh status.
# shellcheck disable=SC2034  # dev_session.sh writes and reads it
DX_SESSION_EXP_FILE="$SCRIPT_DIR/.local/dev-session.exp"
# The lowest SDK (base image) the developer mode works with: the relay pairing came in 7.2.0, the
# session's cockpit_api_url (the guard's DEV_COCKPIT_URL_MISMATCH check) in 7.3.0, the developer's
# data branch (the token's mode and area, the branch tools of dev_branch.sh) in 8.1.0, and
# ajna_cloud.jwt_verify (SDK #939) in 8.3.0: the backend's sign-in verifies id tokens with it, so an
# 8.1.0 or 8.2.x backend refuses every sign-in (issue #138). The compose's BASE_IMAGE pin must be
# AT OR ABOVE this floor (tests/test_sdk_pin_floor.py); the fleet bump owns that line.
DX_DEV_MIN_SDK="8.3.0"
# The oldest Docker Compose that reads docker-compose.local.yml: 2.24.0 first reads the env_file
# entry form "- path: ... / required: false". An older one fails the start with "env_file.1 must
# be a string" (2026-12-16, a new developer's machine). One floor: the doctor and every start.
DX_MIN_COMPOSE="2.24.0"
# The keys the developer overlay (dev_session.sh dev_session_write_overlay) sets for the backend: a
# .env line for one of them is ignored. tests/test_dev_dx.py fails when the overlay sets a key that
# is not here.
DX_DEV_OVERLAY_KEYS="AJNA_DEVELOPER_MODE AJNA_DEV_SESSION_FILE AJNA_DEV_ALLOWED_HOSTS AJNA_DEV_ALLOWED_ORIGINS APP_NAME IBEX_API_URL IBEX_CELL_ID COCKPIT_API_URL"
# Hosts that only the local kit serves: such a value in .env is wrong in the developer mode.
DX_INSPECT_FORMAT='{{index .Config.Labels "com.docker.compose.service"}}|{{.State.Status}}|{{if .State.Health}}{{.State.Health.Status}}{{else}}-{{end}}|{{.State.ExitCode}}|{{.RestartCount}}|{{.State.StartedAt}}'
DX_LOGS_TAIL_DEFAULT=200
DX_LOGS_TAIL_FOLLOW=50
DX_RULE="=================================================================="

# ── The terminal line ──────────────────────────────────────────────────────────────────────────
dx_tell() {
  local line
  for line in "$@"; do printf '%s\n' "$line"; done
  [ -t 1 ] && return 0
  if ! { for line in "$@"; do printf '%s\n' "$line"; done > "$DX_TTY"; } 2>/dev/null; then
    for line in "$@"; do printf '%s\n' "$line"; done >&2
  fi
}

dx_match_box() {
  dx_tell "" "      ===========================" "        Match number:  $1" "      ===========================" ""
}

# ── Mode and summary ───────────────────────────────────────────────────────────────────────────
dx_mode() {
  if dev_session_active; then echo developer
  elif [ -n "${AJNA_PLATFORM_HOST:-}" ]; then echo platform
  elif [ "${IBEX_MODE:-auto}" = "remote" ]; then echo remote
  else echo kit
  fi
}

dx_mode_label() {
  case "$1" in
    developer) echo "developer mode (live cloud dev data through ${DEV_SESSION_DOOR:-the developer door})" ;;
    platform) echo "remote platform on ${AJNA_PLATFORM_HOST}" ;;
    remote) echo "IBEX_MODE=remote (data: IBEX_API_URL from .env)" ;;
    *) echo "local kit (the whole platform on Docker: sign-in, data service, files)" ;;
  esac
}

# The box at the end of a start: title, UI URL, backend URL, backend health, session line (or "").
dx_summary_box() {
  local lines=("" "$DX_RULE" "  $PROJECT_NAME: $1" "  UI       $2" "  Backend  $3  ($4)")
  local stop="./dev.sh stop"
  # A developer session: stop keeps the sign-in, signout ends it.
  [ -z "${5:-}" ] || { lines+=("  Session  $5"); stop="./dev.sh stop   (keeps your sign-in; end it: ./dev.sh signout)"; }
  lines+=("  Logs     ./dev.sh logs   (errors: ./dev.sh logs --errors; follow: ./dev.sh logs -f)"
          "  Status   ./dev.sh status   (checks: ./dev.sh doctor)"
          "  Stop     $stop" "$DX_RULE")
  dx_tell "${lines[@]}"
}

# A unix time as "YYYY-MM-DD HH:MM" in UTC (GNU date -d, else BSD date -r).
_dx_utc() {
  date -u -d "@$1" '+%Y-%m-%d %H:%M' 2>/dev/null || date -u -r "$1" '+%Y-%m-%d %H:%M'
}

dx_session_end_text() {
  local exp="$1" left
  [[ "$exp" =~ ^[0-9]{9,11}$ ]] || { echo "unknown (no session end recorded)"; return 0; }
  left=$(( exp - $(date +%s) ))
  if [ "$left" -le 0 ]; then
    echo "ended $(_dx_utc "$exp") UTC (ENDED: ./dev.sh start --developer=<your organisation's address of this app>)"
  else
    echo "ends $(_dx_utc "$exp") UTC (in $((left / 3600))h $(((left % 3600) / 60))m)"
  fi
}

# ── status ─────────────────────────────────────────────────────────────────────────────────────
# One row per container of the compose project, then one verdict line. 0 only when every
# container runs and no health check says otherwise.
dx_status_table() {
  local project="$1" ids cid row svc state health code restarts started detail bad="" starting=""
  ids="$(docker ps -a --filter "label=com.docker.compose.project=$project" --format '{{.ID}}')" \
    || { error "DEV_STATUS_DOCKER: docker ps failed (is Docker running? ./dev.sh doctor)"; return 1; }
  if [ -z "$ids" ]; then
    echo "Verdict: NOT RUNNING (no container of $project): ./dev.sh start"
    return 1
  fi
  printf '%-10s %-10s %-10s %s\n' SERVICE STATE HEALTH DETAIL
  for cid in $ids; do
    row="$(docker inspect -f "$DX_INSPECT_FORMAT" "$cid" 2>/dev/null)" || continue   # removed meanwhile
    IFS='|' read -r svc state health code restarts started <<< "$row"
    if [ "$state" = "running" ]; then
      detail="up since $started"
      [ "${restarts:-0}" = "0" ] || detail="$detail, restarts $restarts"
      case "$health" in
        unhealthy) bad="$bad, $svc unhealthy"; detail="$detail -> ./dev.sh logs $svc --errors" ;;
        starting) starting="$starting, $svc" ;;
      esac
    else
      detail="exit code $code, restarts $restarts -> ./dev.sh logs $svc --errors"
      bad="$bad, $svc $state"
    fi
    printf '%-10s %-10s %-10s %s\n' "$svc" "$state" "$health" "$detail"
  done
  if [ -n "$bad" ]; then echo "Verdict: NOT HEALTHY (${bad#, })"; return 1; fi
  if [ -n "$starting" ]; then echo "Verdict: STARTING (${starting#, }): wait, then ./dev.sh status"; return 1; fi
  echo "Verdict: HEALTHY"
}

# The backend container's health in one word, for the summary box.
dx_backend_health() {
  local cid state
  cid="$(docker ps -a --filter "label=com.docker.compose.project=$1" \
    --filter "label=com.docker.compose.service=backend" --format '{{.ID}}' 2>/dev/null)" || cid=""
  cid="${cid%%$'\n'*}"
  [ -n "$cid" ] || { echo "not running"; return 0; }
  state="$(docker inspect -f '{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}}' "$cid" 2>/dev/null)" \
    || { echo "not running"; return 0; }
  if [ "${state%% *}" != "running" ]; then echo "${state%% *}"; else echo "${state#* }"; fi
}

# The base image tag the compose (or the developer overlay) builds on.
dx_base_image_tag() {
  local img=""
  if [ -n "${DEV_SESSION_OVERLAY:-}" ] && [ -f "$DEV_SESSION_OVERLAY" ]; then
    img="$(awk '/BASE_IMAGE:/{ gsub(/"/, "", $2); print $2; exit }' "$DEV_SESSION_OVERLAY")"
  fi
  [ -n "$img" ] || img="$(awk '/BASE_IMAGE:[[:space:]]*[^[:space:]]*ajna-lambda-base:/{print $2; exit}' "$COMPOSE_FILE")"
  echo "${img##*:}"
}

dx_status_sdk() {
  local cid running="none (the backend does not run)" ver
  cid="$(docker ps --filter "label=com.docker.compose.project=$1" \
    --filter "label=com.docker.compose.service=backend" --format '{{.ID}}' 2>/dev/null)" || cid=""
  cid="${cid%%$'\n'*}"
  if [ -n "$cid" ]; then
    ver="$(docker exec "$cid" python -c "import importlib.metadata as m; print(m.version('ajna-cloud'))" 2>/dev/null)" \
      && running="ajna-cloud $ver" || running="not readable (docker exec failed)"
  fi
  echo "  SDK      base image $(dx_base_image_tag); running backend: $running"
}

# The last error lines of one container (its own log: stdout and stderr), indented. A start that
# failed shows them, so a named refusal of the container (DEV_SDK_TOO_OLD) is never hidden.
DX_LAST_ERRORS_SCAN=200
DX_LAST_ERRORS_SHOW=15
dx_container_last_errors() {
  local lines
  lines="$(docker logs --tail "$DX_LAST_ERRORS_SCAN" "$1" 2>&1 | dx_errors_filter | tail -n "$DX_LAST_ERRORS_SHOW")" || lines=""
  if [ -z "$lines" ]; then
    echo "    (no error line in its last $DX_LAST_ERRORS_SCAN log lines: ./dev.sh logs backend)"
  else
    printf '%s\n' "$lines" | sed 's/^/    /'
  fi
}

# ── logs ───────────────────────────────────────────────────────────────────────────────────────
_dx_logs_refuse() {
  error "DEV_LOGS_ARG: $1. Usage: ./dev.sh logs [backend|ui|all] [-f] [--since 10m] [--tail N] [--errors]"
  return 1
}

# Error lines and whole Python tracebacks only (the compose prefix "svc-1  | " is kept).
dx_errors_filter() {
  awk '
    { msg = $0; p = index(msg, "| "); if (p > 0) msg = substr(msg, p + 2) }
    tb && msg ~ /^[ \t]/ { print; fflush(); next }
    { tb = 0 }
    msg ~ /^Traceback \(most recent call last\)/ { tb = 1; print; fflush(); next }
    tolower(msg) ~ /error|exception|critical|fatal|refused|denied|failed|panic|unhealthy/ { print; fflush(); next }
    msg ~ /[A-Z][A-Z0-9]*_[A-Z0-9_]+: / { print; fflush() }
  '
}

dx_logs() {
  local svc="" follow=0 since="" tail="" errors=0 ids args=(logs)
  while [ "$#" -gt 0 ]; do
    case "$1" in
      backend | ui | all) [ -z "$svc" ] || { _dx_logs_refuse "one service only (got '$svc' and '$1')"; return 1; }
                          svc="$1" ;;
      -f | --follow) follow=1 ;;
      --errors) errors=1 ;;
      --since) [ "$#" -ge 2 ] || { _dx_logs_refuse "--since needs a value"; return 1; }; since="$2"; shift ;;
      --since=*) since="${1#--since=}" ;;
      --tail) [ "$#" -ge 2 ] || { _dx_logs_refuse "--tail needs a value"; return 1; }; tail="$2"; shift ;;
      --tail=*) tail="${1#--tail=}" ;;
      *) _dx_logs_refuse "unknown argument '$1'"; return 1 ;;
    esac
    shift
  done
  if [ -n "$since" ] && ! [[ "$since" =~ ^[0-9]+[smhd]$|^[0-9]{4}-[0-9]{2}-[0-9]{2}(T[0-9:]+Z?)?$ ]]; then
    _dx_logs_refuse "--since '$since' is not a duration (10m, 2h) or a date (2026-12-12T10:00:00Z)"; return 1
  fi
  if [ -n "$tail" ] && ! [[ "$tail" =~ ^[0-9]+$|^all$ ]]; then
    _dx_logs_refuse "--tail '$tail' is not a number or 'all'"; return 1
  fi
  [ "$svc" != "all" ] || svc=""
  if [ -n "$svc" ]; then ids="$(dc ps -a -q "$svc")" || return 1; else ids="$(dc ps -a -q)" || return 1; fi
  if [ -z "$ids" ]; then
    error "DEV_NOT_RUNNING: no ${svc:-app} container in this checkout's mode ($(dx_mode)): ./dev.sh start (then ./dev.sh status)"
    return 1
  fi
  if [ -z "$tail" ] && [ -z "$since" ]; then
    if [ "$follow" = "1" ]; then tail="$DX_LOGS_TAIL_FOLLOW"; else tail="$DX_LOGS_TAIL_DEFAULT"; fi
  fi
  [ "$errors" = "0" ] || args+=(--no-color)
  [ "$follow" = "0" ] || args+=(--follow)
  [ -z "$since" ] || args+=(--since "$since")
  [ -z "$tail" ] || args+=(--tail "$tail")
  [ -z "$svc" ] || args+=("$svc")
  if [ "$errors" = "1" ]; then dc "${args[@]}" | dx_errors_filter; else dc "${args[@]}"; fi
}

# ── doctor ─────────────────────────────────────────────────────────────────────────────────────
DX_DOCTOR_FAILS=0
_dx_check() {
  local level="$1" name="$2" detail="$3"
  printf '  %-5s %-7s %s\n' "$level" "$name" "$detail"
  [ "$level" != "FAIL" ] || DX_DOCTOR_FAILS=$((DX_DOCTOR_FAILS + 1))
}

_dx_arch() {
  case "$1" in x86_64 | amd64) echo amd64 ;; aarch64 | arm64) echo arm64 ;; *) echo "$1" ;; esac
}

# The browser opener of this machine: open (macOS), wslview (WSL), xdg-open (Linux). 1: none.
dx_opener() {
  if [ "$(uname -s)" = "Darwin" ] && command -v open >/dev/null 2>&1; then echo open
  elif command -v wslview >/dev/null 2>&1 && grep -qi microsoft "$DX_PROC_VERSION" 2>/dev/null; then echo wslview
  elif command -v xdg-open >/dev/null 2>&1; then echo xdg-open
  else return 1
  fi
}

_dx_base() { [[ "$1" =~ ^([0-9]+)\.([0-9]+)\.([0-9]+) ]] && echo "${BASH_REMATCH[1]} ${BASH_REMATCH[2]} ${BASH_REMATCH[3]}"; }

# 0 when version $1 >= $2 (X.Y.Z; a .devN/aN/bN/rcN of the same X.Y.Z is lower, as in PEP 440).
dx_version_ge() {
  local h w i
  read -r -a h <<< "$(_dx_base "$1")"; read -r -a w <<< "$(_dx_base "$2")"
  [ "${#h[@]}" = 3 ] && [ "${#w[@]}" = 3 ] || return 1
  for i in 0 1 2; do
    [ "${h[$i]}" -gt "${w[$i]}" ] && return 0
    [ "${h[$i]}" -lt "${w[$i]}" ] && return 1
  done
  [ "$1" = "${h[0]}.${h[1]}.${h[2]}" ] || [ "$2" != "${w[0]}.${w[1]}.${w[2]}" ]
}

# 0 when Compose version $1 ("2.29.7", "v2.24.0-desktop.1") is at least DX_MIN_COMPOSE. Only
# X.Y.Z counts: a vendor suffix is not a pre-release.
dx_compose_ok() {
  local base
  base="$(_dx_base "${1#v}")" || return 1
  dx_version_ge "${base// /.}" "$DX_MIN_COMPOSE"
}

dx_compose_too_old() {
  echo "COMPOSE_TOO_OLD: Docker Compose $1 is older than $DX_MIN_COMPOSE, which this app needs. Fix: update Docker Desktop / OrbStack, or on Linux the docker-compose-plugin package (sudo apt-get install --only-upgrade docker-compose-plugin), then: docker compose version"
}

# The start's check (dev.sh check_docker): refuse an old Compose by name before compose runs.
dx_require_compose() {
  local v
  v="$(docker compose version --short 2>/dev/null)" \
    || { error "COMPOSE_MISSING: docker compose v2 is missing: install the compose plugin"; return 1; }
  dx_compose_ok "$v" || { error "$(dx_compose_too_old "$v")"; return 1; }
}

# Docker, compose, the architectures and ghcr. Returns 1 when the daemon does not answer.
_dx_doctor_docker() {
  local to="" ver v img arches host
  command -v docker >/dev/null 2>&1 \
    || { _dx_check FAIL docker "not found: install Docker Desktop, OrbStack or Docker Engine (https://docs.docker.com/get-docker/)"; return 1; }
  if command -v timeout >/dev/null 2>&1; then to="timeout 20"; elif command -v gtimeout >/dev/null 2>&1; then to="gtimeout 20"; fi
  ver="$($to docker version --format '{{.Server.Version}} {{.Server.Arch}}' 2>/dev/null)" \
    || { _dx_check FAIL docker "the daemon does not answer: start Docker Desktop / OrbStack (Linux: sudo systemctl start docker)"; return 1; }
  _dx_check ok docker "server ${ver%% *} (${ver#* })"
  if v="$(docker compose version --short 2>/dev/null)"; then
    if dx_compose_ok "$v"; then _dx_check ok compose "$v"
    else _dx_check FAIL compose "$(dx_compose_too_old "$v")"; fi
  else _dx_check FAIL compose "docker compose v2 is missing: install the compose plugin"; fi
  img="$(awk '/BASE_IMAGE:[[:space:]]*ghcr\.io/{print $2; exit}' "$COMPOSE_FILE")"
  # -v: a one-platform image (no manifest list) names its platform only in the verbose form.
  if arches="$(docker manifest inspect -v "$img" 2>/dev/null)"; then
    _dx_check ok ghcr "the base image is pullable ($img)"
    arches="$(grep -o '"architecture": *"[a-z0-9]*"' <<< "$arches" | sed 's/.*"\([a-z0-9]*\)"$/\1/' | sort -u | tr '\n' ' ')" || arches=""
  else
    _dx_check FAIL ghcr "cannot read $img: gh auth refresh -h github.com -s read:packages; then gh auth token | docker login ghcr.io -u <your-github-username> --password-stdin"
    arches="$(docker image inspect -f '{{.Architecture}}' "$img" 2>/dev/null)" || arches=""
  fi
  host="$(_dx_arch "$(uname -m)")"; ver="$(_dx_arch "${ver#* }")"
  if [ "$host" != "$ver" ]; then _dx_check WARN arch "this computer is $host but Docker runs $ver: every container is emulated (slow)"
  elif [ -z "$arches" ]; then _dx_check WARN arch "the base image's platforms are unknown (no ghcr access, not pulled)"
  elif [[ " $arches " == *" $ver "* ]]; then _dx_check ok arch "$ver (the base image has a build for $ver)"
  else _dx_check WARN arch "the base image has no linux/$ver build (only: ${arches% }): it runs emulated, so the build and start are slow"
  fi
}

_dx_doctor_ports() {
  local p holder
  if dev_session_active; then _dx_check ok port "a developer session of this checkout runs (./dev.sh status)"; return 0; fi
  for p in "${DEV_SESSION_DEFAULT_PORT_BACKEND:?}" "${DEV_SESSION_DEFAULT_PORT_UI:?}"; do
    if _dev_port_busy "$p"; then
      holder="$(docker ps --filter "publish=$p" --format '{{.Names}}' 2>/dev/null | tr '\n' ' ')" || holder=""
      holder="${holder% }"
      [ -n "$holder" ] || holder="not a container"
      _dx_check WARN port "$p is in use ($holder): dev.sh takes the next free port"
    else
      _dx_check ok port "$p is free"
    fi
  done
}

_dx_compose_backend_keys() {
  awk '/^  backend:/{b=1; next} /^  [a-z]/{b=0} b && /^    environment:/{e=1; next}
       b && e && /^      [A-Z][A-Z0-9_]*:/{k=$1; sub(":", "", k); print k; next} b && e && !/^      /{e=0}' "$COMPOSE_FILE"
}

_dx_refused_key() {
  local pattern
  for pattern in $DEV_SESSION_ENV_REFUSED; do [[ "$1" =~ ^${pattern}$ ]] && return 0; done
  return 1
}

# The kit host a .env key's value names (localtest.me or localhost), or 1. The value never enters a
# shell variable, so `bash -x ./dev.sh doctor` cannot show it: grep matches it inside the file.
_dx_kit_host_of() {
  local key="$1" h re
  local prefix="^[[:space:]]*(export[[:space:]]+)?${key}=.*"
  for h in localtest.me localhost; do
    if [ "$h" = localtest.me ]; then re="${prefix}localtest\.me"; else re="${prefix}\.localhost"; fi
    if grep -q -E "$re" "$BACKEND_ENV" 2>/dev/null; then printf '%s\n' "$h"; return 0; fi
  done
  return 1
}

# The .env keys that this mode ignores (the compose or the overlay sets them), refuses, or that hold
# a kit-only address in the developer mode. Keys and hosts are named; a value is never printed.
_dx_doctor_env() {
  local mode="$1" set_keys key host said=0
  [ -f "$BACKEND_ENV" ] || { _dx_check ok .env "none yet (the start makes it from .env.example)"; return 0; }
  set_keys=" $(_dx_compose_backend_keys | tr '\n' ' ')"
  [ "$mode" != "developer" ] || set_keys="$set_keys $DX_DEV_OVERLAY_KEYS "
  while IFS= read -r key; do
    if [ "$mode" = "developer" ] && _dx_refused_key "$key"; then
      _dx_check FAIL .env "$key is refused in the developer mode (the start stops): remove the line"; said=1
    elif [[ "$set_keys" == *" $key "* ]]; then
      _dx_check WARN .env "$key is ignored: the $mode mode sets it itself (remove the line)"; said=1
    elif [ "$mode" = "developer" ] && host="$(_dx_kit_host_of "$key")"; then
      _dx_check WARN .env "$key holds a kit address ($host): it reaches the developer backend; remove the line or leave it empty"; said=1
    fi
  done < <(sed -n -E 's/^[[:space:]]*(export[[:space:]]+)?([A-Za-z_][A-Za-z0-9_]*)=.*/\2/p' "$BACKEND_ENV")
  [ "$said" = "1" ] || _dx_check ok .env "no key that the $mode mode ignores or refuses"
}

_dx_doctor_tools() {
  local mode="$1" t o
  for t in git curl openssl; do
    if command -v "$t" >/dev/null 2>&1; then continue; fi
    if [ "$t" = openssl ] && [ "$mode" != developer ]; then continue; fi
    _dx_check FAIL tools "$t is missing: install it"
  done
  if o="$(dx_opener)"; then _dx_check ok opener "$o"
  else _dx_check WARN opener "none (open, wslview, xdg-open): dev.sh prints each page's address; open it by hand"; fi
}

_dx_doctor_sdk() {
  local mode="$1" tag v
  tag="$(dx_base_image_tag)"; v="${tag#py312-}"
  if [ "$mode" != developer ]; then _dx_check ok sdk "base image $tag"
  elif dx_version_ge "$v" "$DX_DEV_MIN_SDK"; then _dx_check ok sdk "base image $tag (developer mode needs $DX_DEV_MIN_SDK or later)"
  else _dx_check FAIL sdk "base image $tag is SDK $v: the developer mode needs $DX_DEV_MIN_SDK or later (update BASE_IMAGE in docker-compose.local.yml)"
  fi
}

dx_doctor() {
  local mode
  mode="$(dx_mode)"
  case "${1:-}" in
    "") ;;
    --developer) mode=developer ;;
    *) error "DEV_DOCTOR_ARG: unknown option '$1' (only --developer)"; return 1 ;;
  esac
  DX_DOCTOR_FAILS=0
  echo "dev.sh doctor: checks for the $mode mode ($(uname -s) $(uname -m))"
  _dx_doctor_docker || true
  if [ "$mode" = developer ]; then _dx_doctor_ports
  elif [ -n "${IBEX_BASE:-}" ] && [ -f "${IBEX_BASE}/ajna-cloud-bricks/local/scripts/kit_instance.py" ]; then
    _dx_check ok kit "IBEX_BASE=$IBEX_BASE (the kit's ports come from its table)"
  else
    _dx_check FAIL kit "IBEX_BASE_MISSING: export IBEX_BASE=<folder of the platform checkouts> (with ajna-cloud-bricks), or use ./dev.sh start --developer=<your organisation's address of this app>"
  fi
  _dx_doctor_tools "$mode"
  _dx_doctor_sdk "$mode"
  # The SDK's developer branch tools in the backend image (dev_branch.sh).
  if [ "$mode" = developer ]; then dev_branch_doctor; fi
  _dx_doctor_env "$mode"
  if [ "$DX_DOCTOR_FAILS" -gt 0 ]; then echo "Result: $DX_DOCTOR_FAILS FAIL line(s) above: fix them, then ./dev.sh doctor again"; return 1; fi
  echo "Result: ok"
}

# ── a stopped developer session (dev_session.sh writes and clears the marker) ─────────────────
# This checkout's developer session was stopped with `./dev.sh stop` and no start came since.
dev_session_stopped() {
  [ -f "$DEV_SESSION_STOPPED_FILE" ] && ! dev_session_active
}

# A start (the developer mode or the kit) ends the "stopped" state of the checkout.
dev_session_forget_stopped() {
  rm -f "$DEV_SESSION_STOPPED_FILE"
}

# db-setup and reset-db after a stop: REFUSED by name, one line, nothing run. They work on the
# developer's branch only while the session runs (the new token goes to the running backend and
# the seed runs in it), and they must never take the kit path in a developer checkout
# (reset-db there deletes the local data service's volumes). $1: the command.
dev_session_stopped_refusal() {
  local door
  door="$(cat "$DEV_SESSION_STOPPED_FILE" 2>/dev/null || true)"
  error "DEV_SESSION_STOPPED: $1 did nothing: this checkout's developer session is stopped (your sign-in is kept). For your branch: ./dev.sh start --developer=${door:-<door>}, then ./dev.sh $1. For the local kit instead: ./dev.sh start, then ./dev.sh $1"
  return 1
}
