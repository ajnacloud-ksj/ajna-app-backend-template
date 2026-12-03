# shellcheck shell=bash
# The REMOTE-PLATFORM mode of dev.sh (sourced by dev.sh; never run on its own).
#
# The app runs here, with hot reload, against a local platform (the kit: cockpit, data service,
# Keycloak, scheduler, doors) that runs on ANOTHER machine of the developer's tailnet, for example
# a Mac mini on AJNA_LOCAL_ZONE=mini.samagra.cloud. The platform's door is the app's front
# (as CloudFront is in the cloud) and reaches this machine's backend and UI over the tailnet.
#
#   AJNA_PLATFORM_HOST=ajna-mini ./dev.sh start
#
# What it reads, and how:
#   * the app's runtime.env and runtime.pem from the platform machine's kit, one `ssh` read each
#     (BatchMode: no password prompt). Both reads must succeed and be well formed before compose
#     runs; on any failure nothing is written and nothing starts.
#   * the values live in dev.sh's memory and go to the backend container as ENVIRONMENT only:
#     never a file on this machine. The compose overlay dev.sh writes lists NAMES only.
#   * the key reaches the container as AJNA_KIT_RUNTIME_KEY_PEM; local_start.sh writes it to a
#     tmpfs file (0400) and unsets the variable before the app starts (local_kit_key.sh).
#     Known limit: the value stays in the container's config (`docker inspect`) while the
#     container exists. `./dev.sh stop` removes the container.
#   * no deploy key: the platform machine's runner deploys the app, so db-setup here refuses.
#
# Safety: every platform host the app will call (the kit's URLs, cockpit.<zone>, ibexapi.<zone>,
# the SMTP host) must resolve to tailnet addresses only (100.64.0.0/10), so a typo in a zone or a
# host never sends the kit key or a token to a public host. The backend and UI publish on this
# machine's tailnet address only (AJNA_BIND_ADDR), never on every interface.

# Where the platform machine keeps the kit, relative to its login home (ajna_cloud.kit_local's
# default AJNA_LOCAL_DIR is ~/.ajna/local).
PLATFORM_KIT_DIR="${AJNA_PLATFORM_KIT_DIR:-.ajna/local/kit}"
PLATFORM_MODE=0
PLATFORM_RUNTIME_ENV=""
PLATFORM_RUNTIME_PEM=""
PLATFORM_KIT_ENV=""
PLATFORM_ZONE=""
PLATFORM_OVERLAY="$SCRIPT_DIR/.local/platform.compose.yml"

# Names the runtime.env from another machine may NOT set in the compose process: the compose
# interpolates them (mounts, image, ports), or the shell and Docker read them.
_platform_reserved_names() {
  printf '%s\n' PATH HOME SHELL USER IFS
  grep -oE '\$\{[A-Z_][A-Z0-9_]*' "$COMPOSE_FILE" | cut -c3- | sort -u
}

# 100.64.0.0/10 (the tailnet's CGNAT range): first octet 100, second 64..127.
_is_tailnet_ipv4() {
  local ip="$1" a b c d
  [[ "$ip" =~ ^[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}$ ]] || return 1
  IFS=. read -r a b c d <<< "$ip"
  [ "$a" -eq 100 ] && [ "$b" -ge 64 ] && [ "$b" -le 127 ] && [ "$c" -le 255 ] && [ "$d" -le 255 ]
}

# Every address a host name resolves to on this machine, one per line (IPv4 and IPv6).
_resolve_addrs() {
  python3 -I - "$1" <<'PY'
import socket, sys
try:
    infos = socket.getaddrinfo(sys.argv[1], 443, proto=socket.IPPROTO_TCP)
except OSError:
    sys.exit(1)
print("\n".join(sorted({info[4][0] for info in infos})))
PY
}

# The platform hosts the app will call: every http(s) URL host in the kit's runtime.env, the
# SMTP host, and the zone's cockpit and data service.
_platform_hosts() {
  local env_text="$1" zone="$2" line value
  printf '%s\n' "cockpit.$zone" "ibexapi.$zone"
  while IFS= read -r line; do
    value="${line#*=}"
    case "$line" in AJNA_NOTIFICATION_SMTP_HOST=*) printf '%s\n' "$value" ;; esac
    if [[ "$value" =~ ^https?://([^/:]+) ]]; then printf '%s\n' "${BASH_REMATCH[1]}"; fi
  done <<< "$env_text"
}

platform_check_hosts() {
  local env_text="$1" zone="$2" host addrs addr
  while IFS= read -r host; do
    [ -n "$host" ] || continue
    addrs="$(_resolve_addrs "$host")" && [ -n "$addrs" ] \
      || { error "Remote platform: $host does not resolve on this machine (is Tailscale up?)"; return 1; }
    while IFS= read -r addr; do
      _is_tailnet_ipv4 "$addr" \
        || { error "Remote platform: $host resolves to $addr, not a tailnet address (100.64.0.0/10): refused, nothing started"; return 1; }
    done <<< "$addrs"
  done < <(_platform_hosts "$env_text" "$zone" | sort -u)
}

# One ssh read of one kit file. All or nothing: a failed or empty read is an error.
_platform_ssh_cat() {
  local host="$1" path="$2" out
  out="$(ssh -o BatchMode=yes -o ConnectTimeout=10 "$host" cat "$path")" \
    || { error "Remote platform: could not read $path on $host (ssh)"; return 1; }
  [ -n "$out" ] || { error "Remote platform: $path on $host is empty"; return 1; }
  printf '%s' "$out"
}

# Read and check the app's runtime env and key from the platform machine. On success the values
# are in PLATFORM_RUNTIME_ENV / PLATFORM_RUNTIME_PEM (this process only); on any failure both stay
# empty.
platform_read() {
  local host="$1" app="$2" env_text pem line name reserved
  [[ "$host" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,252}$ ]] \
    || { error "AJNA_PLATFORM_HOST must be an ssh host name (got '$host')"; return 1; }
  [[ "$app" =~ ^[a-z0-9][a-z0-9-]{0,62}$ ]] \
    || { error "APP_NAME must be the app's registry id (got '$app')"; return 1; }
  [[ "$PLATFORM_KIT_DIR" =~ ^[A-Za-z0-9._][A-Za-z0-9._/-]*$ ]] && [[ "$PLATFORM_KIT_DIR" != *..* ]] \
    || { error "AJNA_PLATFORM_KIT_DIR must be a plain relative path (got '$PLATFORM_KIT_DIR')"; return 1; }
  env_text="$(_platform_ssh_cat "$host" "$PLATFORM_KIT_DIR/$app/runtime.env")" || return 1
  pem="$(_platform_ssh_cat "$host" "$PLATFORM_KIT_DIR/$app/runtime.pem")" || return 1
  reserved=" $(_platform_reserved_names | tr '\n' ' ') "
  while IFS= read -r line; do
    [ -n "$line" ] || continue
    name="${line%%=*}"
    [[ "$line" =~ ^[A-Z][A-Z0-9_]*=. ]] \
      || { error "Remote platform: runtime.env has a line that is not NAME=value (refused)"; return 1; }
    case "${line#*=}" in \"*|\'*) error "Remote platform: runtime.env quotes the value of $name (refused: the kit writes plain values)"; return 1 ;; esac
    case "$reserved" in *" $name "*) error "Remote platform: runtime.env sets $name, which dev.sh and the compose own (refused)"; return 1 ;; esac
  done <<< "$env_text"
  [[ "$(printf '%s\n' "$pem" | head -1)" =~ ^-----BEGIN\ [A-Z\ ]*PRIVATE\ KEY-----$ ]] \
    && [[ "$(printf '%s\n' "$pem" | tail -1)" =~ ^-----END\ [A-Z\ ]*PRIVATE\ KEY-----$ ]] \
    || { error "Remote platform: runtime.pem on $host is not a PEM private key (refused)"; return 1; }
  PLATFORM_RUNTIME_ENV="$env_text"
  PLATFORM_RUNTIME_PEM="$pem"
}

# The platform's zone: AJNA_LOCAL_ZONE if set, else the kit's AJNA_SIGNIN_ZONE. Two different
# values are refused (one fact, one value).
platform_zone() {
  local kit_zone zone
  kit_zone="$(printf '%s\n' "$PLATFORM_RUNTIME_ENV" | sed -n 's/^AJNA_SIGNIN_ZONE=//p' | head -1)"
  zone="${AJNA_LOCAL_ZONE:-$kit_zone}"
  [ -n "$zone" ] || { error "Remote platform: no zone (set AJNA_LOCAL_ZONE, or the kit's AJNA_SIGNIN_ZONE)"; return 1; }
  if [ -n "$kit_zone" ] && [ "$zone" != "$kit_zone" ]; then
    error "AJNA_LOCAL_ZONE=$zone, but the platform's kit is on $kit_zone: refused"; return 1
  fi
  [[ "$zone" =~ ^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$ ]] \
    || { error "The platform zone '$zone' is not a DNS name"; return 1; }
  printf '%s\n' "$zone"
}

# This machine's tailnet address: AJNA_BIND_ADDR if set, else the Tailscale CLI's. It must be a
# tailnet address: the remote mode publishes the app there and nowhere else.
platform_bind_addr() {
  local addr="${AJNA_BIND_ADDR:-}" cli
  if [ -z "$addr" ]; then
    for cli in tailscale /Applications/Tailscale.app/Contents/MacOS/Tailscale; do
      command -v "$cli" >/dev/null 2>&1 || [ -x "$cli" ] || continue
      addr="$("$cli" ip -4 2>/dev/null | head -1)" && [ -n "$addr" ] && break
    done
  fi
  _is_tailnet_ipv4 "$addr" \
    || { error "Remote platform: this machine's tailnet address is unknown or not 100.64.0.0/10 (got '$addr'); set AJNA_BIND_ADDR or start Tailscale"; return 1; }
  printf '%s\n' "$addr"
}

# The NAMES the backend gets from dev.sh's process (values never go into the file).
_platform_names() {
  { printf '%s\n' "$PLATFORM_RUNTIME_ENV"; printf '%s\n' "$PLATFORM_KIT_ENV"; } | sed -n 's/^\([A-Z][A-Z0-9_]*\)=.*/\1/p'
  printf '%s\n' IBEX_API_URL COCKPIT_API_URL AJNA_LOCAL_ZONE AJNA_KIT_RUNTIME_KEY_PEM
}

# The compose overlay for the remote mode: names only, the tmpfs for the key, the UI's zone.
platform_write_overlay() {
  local name
  mkdir -p "$SCRIPT_DIR/.local"
  rm -f "$PLATFORM_OVERLAY"
  (
    umask 077
    {
      echo "# Written by dev.sh (remote-platform mode). NAMES only: the values come from dev.sh's own"
      echo "# process, read from the platform machine over ssh; none is ever written to a file."
      echo "services:"
      echo "  backend:"
      echo "    environment:"
      _platform_names | sort -u | while IFS= read -r name; do echo "      - $name"; done
      echo "      - AJNA_KIT_KEY_FILE=/run/ajna-kit/runtime.pem"
      echo "    tmpfs:"
      echo "      - /run/ajna-kit:mode=0700"
      echo "  ui:"
      echo "    environment:"
      echo "      - AJNA_LOCAL_ZONE"
    } > "$PLATFORM_OVERLAY"
  )
}

# Run a command with the platform's values in ITS environment only (a subshell).
platform_env_run() {
  (
    local line
    while IFS= read -r line; do
      [ -n "$line" ] && export "${line%%=*}=${line#*=}"
    done < <(printf '%s\n%s\n' "$PLATFORM_RUNTIME_ENV" "$PLATFORM_KIT_ENV")
    export IBEX_API_URL="https://ibexapi.$PLATFORM_ZONE" COCKPIT_API_URL="https://cockpit.$PLATFORM_ZONE"
    export AJNA_LOCAL_ZONE="$PLATFORM_ZONE" AJNA_KIT_RUNTIME_KEY_PEM="$PLATFORM_RUNTIME_PEM"
    "$@"
  )
}

# The cockpit record's settings come from the platform's kit; a .env value that differs is
# refused, as in local mode (kit_record_settings_check).
platform_record_settings_check() {
  local key kit_value env_value
  for key in $KIT_RECORD_SETTINGS; do
    kit_value="$(printf '%s\n' "$PLATFORM_RUNTIME_ENV" | sed -n "s/^$key=//p" | head -1 | tr -d ' ')"
    [ -n "$kit_value" ] || { error "The platform's runtime.env has no $key"; return 1; }
    env_value="$(_env_val "$key" "$BACKEND_ENV" | tr -d ' ')"
    if [ -n "$env_value" ] && [ "$env_value" != "$kit_value" ]; then
      error "$BACKEND_ENV sets $key=$env_value, but the platform's record says $kit_value: remove the line from .env"
      return 1
    fi
  done
}

# Everything the remote mode needs, checked before compose runs. Nothing is written until every
# check passed (then only the names-only overlay).
platform_load() {
  local host="$1" app zone addr kit_env
  app="$(kit_app)"
  platform_read "$host" "$app" || return 1
  zone="$(platform_zone)" || { PLATFORM_RUNTIME_ENV=""; PLATFORM_RUNTIME_PEM=""; return 1; }
  platform_check_hosts "$PLATFORM_RUNTIME_ENV" "$zone" || { PLATFORM_RUNTIME_ENV=""; PLATFORM_RUNTIME_PEM=""; return 1; }
  addr="$(platform_bind_addr)" || { PLATFORM_RUNTIME_ENV=""; PLATFORM_RUNTIME_PEM=""; return 1; }
  kit_env="$(kit_env_lines "$app")" || { PLATFORM_RUNTIME_ENV=""; PLATFORM_RUNTIME_PEM=""; return 1; }
  platform_record_settings_check || { PLATFORM_RUNTIME_ENV=""; PLATFORM_RUNTIME_PEM=""; return 1; }
  PLATFORM_KIT_ENV="$kit_env"
  PLATFORM_ZONE="$zone"
  AJNA_BIND_ADDR="$addr"; export AJNA_BIND_ADDR
  # shellcheck disable=SC2034  # read by dev.sh (dc, kit_origin_secret, start)
  PLATFORM_MODE=1
  platform_write_overlay
  info "Remote platform: $host on $zone; this app publishes on $addr (tailnet only)"
}

# What the backend runs against in the remote mode, as one hash (never a value).
platform_fingerprint() {
  { printf 'platform %s\n' "$PLATFORM_ZONE"
    printf '%s' "$PLATFORM_RUNTIME_ENV" | _sha256
    printf '%s' "$PLATFORM_RUNTIME_PEM" | _sha256; } | _sha256
}
