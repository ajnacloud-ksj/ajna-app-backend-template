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
#   * the values live in dev.sh's memory only, never in a file on this machine and never in the
#     container's configuration (no environment, no argument, no label: nothing `docker inspect`
#     shows). After the backend container starts, dev.sh streams the key and the runtime env on
#     `docker exec` STDIN into a tmpfs in the container (/run/ajna-kit); local_start.sh waits for
#     them, loads them (local_kit_key.sh) and only then starts the app. A recreated or restarted
#     container has an empty tmpfs and waits again: run ./dev.sh start.
#   * the compose overlay dev.sh writes holds only non-secret settings (the platform URLs, the
#     zone, the kit's constant settings) and the tmpfs.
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
  # The door stamps the origin header with this secret, and the SDK refuses a request without
  # it. Without the secret any tailnet peer could call the backend directly on its port.
  # Here-strings and parameter expansion, never a pipe into grep -q / head: under pipefail the
  # writer can take SIGPIPE and a good env would be refused at random (template #107).
  grep -qE '^AJNA_ORIGIN_VERIFY_SECRET=.+' <<< "$env_text" \
    || { error "Remote platform: the kit's runtime.env has no AJNA_ORIGIN_VERIFY_SECRET: refused (the backend would answer any tailnet peer)"; return 1; }
  [[ "${pem%%$'\n'*}" =~ ^-----BEGIN\ [A-Z\ ]*PRIVATE\ KEY-----$ ]] \
    && [[ "$(printf '%s\n' "$pem" | tail -1)" =~ ^-----END\ [A-Z\ ]*PRIVATE\ KEY-----$ ]] \
    || { error "Remote platform: runtime.pem on $host is not a PEM private key (refused)"; return 1; }
  PLATFORM_RUNTIME_ENV="$env_text"
  PLATFORM_RUNTIME_PEM="$pem"
}

# The platform's zone: AJNA_LOCAL_ZONE if set, else the kit's AJNA_SIGNIN_ZONE. Two different
# values are refused (one fact, one value).
platform_zone() {
  local kit_zone zone
  kit_zone="$(awk -v k=AJNA_SIGNIN_ZONE= 'index($0, k) == 1 { print substr($0, length(k) + 1); exit }' <<< "$PLATFORM_RUNTIME_ENV")"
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
      addr="$("$cli" ip -4 2>/dev/null | awk 'NR == 1')" && [ -n "$addr" ] && break
    done
  fi
  _is_tailnet_ipv4 "$addr" \
    || { error "Remote platform: this machine's tailnet address is unknown or not 100.64.0.0/10 (got '$addr'); set AJNA_BIND_ADDR or start Tailscale"; return 1; }
  printf '%s\n' "$addr"
}

# The compose overlay for the remote mode: NON-SECRET settings only (the platform URLs, the zone,
# the kit's constant settings), the tmpfs the key and runtime env are streamed into, and the flag
# that makes local_start.sh wait for them. Nothing from runtime.env is written here.
platform_write_overlay() {
  local line
  mkdir -p "$SCRIPT_DIR/.local"
  rm -f "$PLATFORM_OVERLAY"
  (
    umask 077
    {
      echo "# Written by dev.sh (remote-platform mode). Non-secret settings only: the kit key and the"
      echo "# runtime env reach the container on docker exec stdin (dev_platform.sh platform_deliver)."
      echo "services:"
      echo "  backend:"
      echo "    environment:"
      echo "      IBEX_API_URL: \"https://ibexapi.$PLATFORM_ZONE\""
      echo "      COCKPIT_API_URL: \"https://cockpit.$PLATFORM_ZONE\""
      echo "      AJNA_LOCAL_ZONE: \"$PLATFORM_ZONE\""
      while IFS= read -r line; do
        [ -n "$line" ] && echo "      ${line%%=*}: \"${line#*=}\""
      done <<< "$PLATFORM_KIT_ENV"
      echo "      AJNA_KIT_KEY_FILE: /run/ajna-kit/runtime.pem"
      echo "      AJNA_KIT_DROP: /run/ajna-kit"
      echo "    tmpfs:"
      echo "      - /run/ajna-kit:mode=0700"
      echo "  ui:"
      echo "    environment:"
      echo "      AJNA_LOCAL_ZONE: \"$PLATFORM_ZONE\""
    } > "$PLATFORM_OVERLAY"
  )
}

# Stream one value into a file in the backend container's tmpfs, on docker exec STDIN (never an
# argument or an environment variable, so neither the process list nor the container's
# configuration holds it). Written to a part file, then renamed.
_platform_put() {
  local cid="$1" name="$2" value="$3"
  printf '%s\n' "$value" | docker exec -i "$cid" sh -c \
    "umask 077 && cat > /run/ajna-kit/$name.part && mv /run/ajna-kit/$name.part /run/ajna-kit/$name"
}

# After the backend container started: the key, then the runtime env, then the ready marker
# local_start.sh waits for.
platform_deliver() {
  local cid
  cid="$(dc ps -q backend)" && [ -n "$cid" ] \
    || { error "Remote platform: the backend container is not running: nothing delivered"; return 1; }
  _platform_put "$cid" runtime.pem "$PLATFORM_RUNTIME_PEM" \
    && _platform_put "$cid" runtime.env "$PLATFORM_RUNTIME_ENV" \
    && docker exec "$cid" sh -c ': > /run/ajna-kit/ready' \
    || { error "Remote platform: could not hand the kit key and runtime env to the backend (docker exec)"; return 1; }
  info "Remote platform: kit key and runtime env handed to the backend (tmpfs, on stdin)"
}

# The cockpit record's settings come from the platform's kit; a .env value that differs is
# refused, as in local mode (kit_record_settings_check).
platform_record_settings_check() {
  local key kit_value env_value
  for key in $KIT_RECORD_SETTINGS; do
    kit_value="$(awk -v k="$key=" 'index($0, k) == 1 { print substr($0, length(k) + 1); exit }' <<< "$PLATFORM_RUNTIME_ENV" | tr -d ' ')"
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

# Start the backend in the remote mode. Its start waits for the hand-over (local_kit_key.sh), and
# the UI waits for a HEALTHY backend: one `up` of both would wait for the health that only the
# hand-over after it can give (a deadlock until the backend's wait ends). So the backend starts
# ALONE (compose waits for no health then; recreated: an empty tmpfs needs a new hand-over), gets
# the hand-over, and the caller starts the rest.
platform_up() {
  dc up -d --build --force-recreate --no-deps backend \
    || { error "Remote platform: the backend did not start"; return 1; }
  platform_deliver
}

# What the backend runs against in the remote mode, as one hash (never a value).
platform_fingerprint() {
  { printf 'platform %s\n' "$PLATFORM_ZONE"
    printf '%s' "$PLATFORM_RUNTIME_ENV" | _sha256
    printf '%s' "$PLATFORM_RUNTIME_PEM" | _sha256; } | _sha256
}
