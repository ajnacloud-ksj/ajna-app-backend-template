# shellcheck shell=bash
# The DEVELOPER mode of dev.sh (sourced by dev.sh; never run on its own).
#
# An app developer runs only this app's backend and UI here, with hot reload. The platform stays
# in cloud dev: the cockpit, the sign-in and the data service. The developer has no AWS access, no
# kit and no platform checkout (design v3.1; spec 3.4 and 6).
#
#   ./dev.sh start --developer=https://<devorg>.<app host>
#
# How it works:
#   * THE MACHINE KEY. One P-256 key for this machine, made here with openssl, owner-only
#     (0600 in a 0700 folder), in ${XDG_CONFIG_HOME:-$HOME/.config}/ajna/dev-session. It signs
#     each request to the relay of the deployed dev app. The private key never leaves this
#     machine: openssl reads it by file name, so it is in no argument, no container and no log.
#   * PAIRING. EACH start shows a match number and opens the door's consent page. The developer
#     signs in there (MFA) and confirms only if the page shows the same number. dev.sh asks for the
#     result with signed requests: no listener on this machine. The only start with no sign-in is
#     one in a session that this host's refresher still holds (a container made again, a second
#     checkout): a copied key folder gives nothing.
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

# >>> the relay contract (spec 3.3, 3.4) >>>
# Every endpoint path, header name, JSON field and refusal code that this file uses. The server
# side is built from the same specification: change a name here and nowhere else.
DEV_SESSION_RELAY_PREFIX="/api/v1/dev/relay"
DEV_SESSION_PATH_PAIR_START="$DEV_SESSION_RELAY_PREFIX/pair/start"
DEV_SESSION_PATH_PAIR_CONSENT="$DEV_SESSION_RELAY_PREFIX/pair/consent"
DEV_SESSION_PATH_PAIR_STATUS="$DEV_SESSION_RELAY_PREFIX/pair/status"
DEV_SESSION_PATH_TOKEN="$DEV_SESSION_RELAY_PREFIX/token"
DEV_SESSION_PATH_REVOKE="$DEV_SESSION_RELAY_PREFIX/revoke"
# The signed request (spec 3.4): a detached DER ECDSA P-256 SHA-256 signature of the canonical
# string, in base64. The canonical string is these 8 fields joined by a newline, no last newline:
#   format, method, host (lower case), viewer path, ts, nonce, fp, hex sha256 of the body bytes.
DEV_SESSION_SIG_FORMAT="AJNA-DEV-REQ-V1"
DEV_SESSION_SIG_METHOD="POST"
DEV_SESSION_HDR_KEY="X-Ajna-Dev-Key"       # fp: hex SHA-256 of the DER SubjectPublicKeyInfo
DEV_SESSION_HDR_TS="X-Ajna-Dev-Ts"         # unix seconds
DEV_SESSION_HDR_NONCE="X-Ajna-Dev-Nonce"   # 32 hex, one use
DEV_SESSION_HDR_SIG="X-Ajna-Dev-Sig"       # base64 of the DER signature
# JSON fields: requests.
DEV_SESSION_F_PUBLIC_KEY="public_key_pem"
DEV_SESSION_F_LABEL="label"
DEV_SESSION_F_PAIRING="pairing_id"
DEV_SESSION_F_BLOB="blob"
# Limits of the relay: a request body, the machine's label, the sealed blob, the consent ticket.
DEV_SESSION_BODY_MAX=8192
DEV_SESSION_LABEL_MAX=64
DEV_SESSION_LABEL_NOT='A-Za-z0-9._/-'
DEV_SESSION_SEALED_RE='^[A-Za-z0-9._-]+$'   # a sealed blob and a consent ticket
DEV_SESSION_SEALED_MAX=4096
DEV_SESSION_CONSENT_QUERY="p"
# JSON fields: answers. The token answer goes to the backend as it is, without the blob field.
DEV_SESSION_F_MATCH="match"
DEV_SESSION_F_CONSENT="consent_url"
DEV_SESSION_F_STATE="state"
DEV_SESSION_F_TOKEN="token"
DEV_SESSION_F_TENANT="tenant"
DEV_SESSION_F_SCOPE="scope"                # app:<tenant>:<the app's namespace>
DEV_SESSION_F_EXPIRES_AT="expires_at"
DEV_SESSION_F_SESSION_EXP="session_exp"
DEV_SESSION_F_API_URL="data_api_url"
DEV_SESSION_F_CELL="cell_id"
DEV_SESSION_F_CODE="code"                  # a refusal's body is {"code": ..., "error": ...}
DEV_SESSION_STATE_STARTED="started"
DEV_SESSION_STATE_PENDING="machine_pending"
# Refusal codes with their own line for the developer.
DEV_SESSION_CODE_REPLAYED="grant_replayed"
DEV_SESSION_CODE_EXPIRED="session_expired"
DEV_SESSION_CODE_NOT_APPROVED="machine_not_approved"
DEV_SESSION_CODE_CLOCK="dev_request_stale"
DEV_SESSION_CODE_NOT_DEVELOPER="not_a_developer"
DEV_SESSION_CODE_UNAVAILABLE="dev_relay_unavailable"
DEV_SESSION_CODE_MACHINE_LIMIT="machine_limit"
DEV_SESSION_CODE_DOOR="dev_door_refused"
DEV_SESSION_CODE_ORG_NOT_READY="dev_org_not_ready"
DEV_SESSION_CODE_ENV="env_mismatch"
# A pairing that ended: the wrong number too many times, or its time is over.
DEV_SESSION_CODES_PAIRING_ENDED="match_wrong pairing_unknown"
# The platform cannot serve developers: only an operator can act.
DEV_SESSION_CODES_PLATFORM="dev_store_not_atomic dev_sessions_unavailable"
# Too many requests: wait (the answer's retry_after seconds, when it has that field) and go on.
DEV_SESSION_CODES_RATE="relay_proof_rate_limited dev_rate_limited"
DEV_SESSION_F_RETRY_AFTER="retry_after"
# revoke answers {} or {"revoked": true|false}; false = the cockpit ended nothing.
DEV_SESSION_F_REVOKED="revoked"
# Final refusals: the stored blob is of no more use, and the refresher stops.
DEV_SESSION_CODES_FINAL="$DEV_SESSION_CODE_REPLAYED $DEV_SESSION_CODE_EXPIRED $DEV_SESSION_CODE_NOT_APPROVED grant_invalid $DEV_SESSION_CODE_NOT_DEVELOPER dev_blob_invalid machine_removed"
# Final refusals after which `start` pairs again at once (a new sign-in gives a new session).
DEV_SESSION_CODES_PAIR_AGAIN="$DEV_SESSION_CODE_REPLAYED $DEV_SESSION_CODE_EXPIRED grant_invalid dev_blob_invalid"
# The container side (the SDK's developer mode: ajna-cloud-sdk docs/DEVELOPER_MODE.md): the tmpfs,
# the session file, the one-use entry secret of the local page and its entry path.
DEV_SESSION_DROP="/run/ajna-kit"
DEV_SESSION_FILE_NAME="dev-session.json"
DEV_SESSION_ENTER_NAME="dev-entry"
DEV_SESSION_ENTER_PATH="/api/v1/dev/local/enter"
# Fields that must stay outside the container: the SDK refuses a session file that has one. The
# blob is cut out of the answer; an answer with one of the others is refused as a whole.
DEV_SESSION_F_NEVER_IN_CONTAINER="grant id_token refresh_token"
# <<< the relay contract <<<

# Timing (seconds). The refresh is below the token's life of 300 s; a retry after a lost answer is
# inside the cockpit's 10 s grace for the previous blob.
DEV_SESSION_REFRESH_S=240
DEV_SESSION_RETRY_S=5
DEV_SESSION_GIVE_UP_S=300
DEV_SESSION_POLL_S=3
DEV_SESSION_PAIR_WAIT_S=600
DEV_SESSION_HTTP_TIMEOUT_S=20
DEV_SESSION_HTTP_MAX_BYTES=65536
# Each call is https only, redirects too. (The tests name their local stand-in here.)
DEV_SESSION_CURL_PROTO="=https"
# How long the one-use entry page stays on this machine before it is removed.
DEV_SESSION_ENTER_PAGE_S=20
DEV_SESSION_CALL_LOCK_WAIT_S=60

# Ports. Developer mode has no kit table, so the two ports are these, or the developer's own.
DEV_SESSION_DEFAULT_PORT_BACKEND=8000
DEV_SESSION_DEFAULT_PORT_UI=5173
DEV_SESSION_CONTAINER_PORT=8000
DEV_SESSION_BIND_ADDR="127.0.0.1"
DEV_SESSION_LOCAL_ZONE="localhost"
DEV_SESSION_LABEL="ajna.dev-session"
# A checkout's compose project: <app>-dev-<8 hex of the checkout's path>.
DEV_SESSION_PROJECT_INFIX="-dev-"
# .env names (as patterns) that are an app identity, an edge secret, a cloud runtime marker or a
# sign-in setting: never on a developer machine. The SDK's developer mode refuses to start with
# one of them (ajna-cloud-sdk docs/DEVELOPER_MODE.md); dev.sh refuses first, by name.
DEV_SESSION_ENV_REFUSED="COCKPIT_APP_CREDENTIAL AJNA_ORIGIN_VERIFY_SECRET AJNA_KIT_RUNTIME_KEY_PEM AJNA_KIT_KEY_FILE AJNA_WORKLOAD_PROOF AJNA_RUNTIME_ASGI_SCHEDULER_TOKEN AWS_LAMBDA_FUNCTION_NAME CONTAINER_APP_NAME WEBSITE_INSTANCE_ID FUNCTIONS_WORKER_RUNTIME AJNA_LOGIN_ADAPTER COCKPIT_SSO_[A-Z0-9_]* AWS_EXECUTION_ENV ECS_CONTAINER_METADATA_URI ECS_CONTAINER_METADATA_URI_V4 AWS_CONTAINER_CREDENTIALS_RELATIVE_URI AWS_CONTAINER_CREDENTIALS_FULL_URI AWS_WEB_IDENTITY_TOKEN_FILE AWS_ROLE_ARN K_SERVICE KUBERNETES_SERVICE_HOST AJNA_RUNTIME_ADAPTER"

DEV_SESSION_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/ajna/dev-session"
DEV_SESSION_KEY_FILE="$DEV_SESSION_DIR/machine.pem"
# The zones a door can be in: one per line, committed with the app. A door is taken when its zone
# is a listed zone or below one. No setting and no flag changes the list.
DEV_SESSION_ZONES_FILE="$SCRIPT_DIR/.ajna/dev-door-zones"
DEV_SESSION_OVERLAY="$SCRIPT_DIR/.local/dev-session.compose.yml"
DEV_SESSION_ACTIVE_FILE="$SCRIPT_DIR/.local/dev-session.active"
DEV_SESSION_PID_FILE="$SCRIPT_DIR/.local/dev-session.pid"
DEV_SESSION_LOG="$SCRIPT_DIR/.local/dev-session.log"

DEV_SESSION_HOST=""; DEV_SESSION_DOOR=""; DEV_SESSION_BASE_URL=""; DEV_SESSION_ORG=""; DEV_SESSION_APP=""
DEV_SESSION_ZONE=""; DEV_SESSION_SCOPE=""
DEV_SESSION_FP=""; DEV_SESSION_ANSWER=""; DEV_SESSION_EXP=0; DEV_SESSION_API_URL=""; DEV_SESSION_CELL_ID=""
DEV_SESSION_REFUSAL=""; DEV_HTTP_STATUS=""; DEV_HTTP_BODY=""; DEV_SESSION_WAIT_S=""
DEV_SIG_TS=""; DEV_SIG_NONCE=""; DEV_SIG_B64=""
DEV_SESSION_BLOB_FILE=""; DEV_SESSION_LOOP_LOCK=""; DEV_SESSION_CALL_LOCK=""

# ── JSON, with standard tools only (the host has no guaranteed Python) ─────────────────────────
# One string field of a one-line JSON text on stdin. A value with a backslash gives nothing: the
# caller refuses an empty value, so an escaped value is never used half read.
_dev_json_str() {
  sed -n -E 's/.*"'"$1"'"[[:space:]]*:[[:space:]]*"([^"\\]*)".*/\1/p'
}

# One whole-number field.
_dev_json_num() {
  sed -n -E 's/.*"'"$1"'"[[:space:]]*:[[:space:]]*([0-9]+)[[:space:]]*[,}].*/\1/p'
}

# How many times a field name is in the JSON on stdin.
_dev_json_count() {
  grep -o '"'"$1"'"[[:space:]]*:' | wc -l | tr -d ' '
}

# A sealed value of the relay (a blob, a consent ticket): its character set and its length. (No
# {1,4096} in the pattern: the regex library of macOS takes no count over 255.)
_dev_is_sealed() {
  [[ "$1" =~ $DEV_SESSION_SEALED_RE ]] && [ "${#1}" -le "$DEV_SESSION_SEALED_MAX" ]
}

# The JSON on stdin without its blob field.
_dev_strip_blob() {
  sed -E 's/"'"$DEV_SESSION_F_BLOB"'"[[:space:]]*:[[:space:]]*"[^"\\]*"[[:space:]]*,?[[:space:]]*//; s/,[[:space:]]*\}[[:space:]]*$/}/'
}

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
      error "DEV_ENV_HAS_APP_IDENTITY: $BACKEND_ENV sets $name: a developer machine holds no app identity and no edge secret; remove the line"
      bad=1
    fi
    # The shell's own environment too: a name the compose could hand to the backend.
    if env | grep -E "^${name}=" >/dev/null 2>&1; then
      error "DEV_ENV_HAS_APP_IDENTITY: this shell's environment sets $name (a cloud runtime or an app identity): unset it; refused"
      bad=1
    fi
  done
  [ "$bad" -eq 0 ]
}

dev_session_ports() {
  PORT_BACKEND="${AJNA_DEV_PORT_BACKEND:-$DEV_SESSION_DEFAULT_PORT_BACKEND}"
  PORT_UI="${AJNA_DEV_PORT_UI:-$DEV_SESSION_DEFAULT_PORT_UI}"
  if ! [[ "$PORT_BACKEND" =~ ^[0-9]{2,5}$ ]] || ! [[ "$PORT_UI" =~ ^[0-9]{2,5}$ ]] || [ "$PORT_BACKEND" = "$PORT_UI" ]; then
    error "DEV_PORT_REFUSED: AJNA_DEV_PORT_BACKEND and AJNA_DEV_PORT_UI must be two different port numbers"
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

# ── The machine key ────────────────────────────────────────────────────────────────────────────
# The first 10 characters of `ls -ld` (type and permissions) equal $2. The same on macOS and Linux.
_dev_perms_are() {
  local line
  line="$(ls -ld "$1" 2>/dev/null)" || return 1
  # The 11th character + is an access list (macOS, Linux): more than the owner could read.
  [ "${line:0:10}" = "$2" ] && [ "${line:10:1}" != "+" ]
}

_dev_owned_by_me() {
  [ -O "$1" ]
}

# Make the key on the first start; check it on each start. Sets DEV_SESSION_FP.
dev_session_key() {
  local dir="$DEV_SESSION_DIR" key="$DEV_SESSION_KEY_FILE" fp
  if [ ! -e "$key" ]; then
    ( umask 077 && mkdir -p "$dir" && chmod 700 "$dir" \
        && openssl ecparam -name prime256v1 -genkey -noout -out "$key.part.$$" 2>/dev/null \
        && chmod 600 "$key.part.$$" && ln "$key.part.$$" "$key" ) 2>/dev/null || true
    # `ln` never replaces a key: when another start made one in between, that key stays and is used.
    rm -f "$key.part.$$"
    [ -e "$key" ] || { error "DEV_KEY_NOT_MADE: could not make this machine's key in $dir (openssl)"; return 1; }
    info "Developer session: this machine's key is in $dir (it never leaves this machine)"
  fi
  if ! _dev_perms_are "$dir" "drwx------" || ! _dev_perms_are "$key" "-rw-------" \
     || ! _dev_owned_by_me "$dir" || ! _dev_owned_by_me "$key"; then
    error "DEV_KEY_NOT_OWNER_ONLY: $key must be yours, 0600 in a 0700 folder of yours (chmod 700 '$dir' && chmod 600 '$key'); refused"
    return 1
  fi
  if ! openssl ec -in "$key" -noout -text 2>/dev/null | grep -E 'prime256v1|P-256' >/dev/null; then
    error "DEV_KEY_UNREADABLE: $key is not a P-256 private key; move it away and start again (a new key needs a new approval)"
    return 1
  fi
  fp="$(openssl ec -in "$key" -pubout -outform DER 2>/dev/null | _sha256)" && [[ "$fp" =~ ^[0-9a-f]{64}$ ]] \
    || { error "DEV_KEY_UNREADABLE: could not read the public key of $key"; return 1; }
  DEV_SESSION_FP="$fp"
}

# ── The signed request (spec 3.4) ──────────────────────────────────────────────────────────────
# The canonical string: method, host, viewer path, ts, nonce, fp, hex sha256 of the body.
dev_session_canonical() {
  printf '%s\n%s\n%s\n%s\n%s\n%s\n%s\n%s' "$DEV_SESSION_SIG_FORMAT" "$1" "$2" "$3" "$4" "$5" "$6" "$7"
}

# Sign one request: sets DEV_SIG_TS, DEV_SIG_NONCE and DEV_SIG_B64. The body goes to the hash on
# stdin; openssl reads the key by its file name.
dev_session_sign() {
  local path="$1" body="$2" body_sha
  body_sha="$(printf '%s' "$body" | _sha256)" || return 1
  DEV_SIG_TS="$(date +%s)"
  DEV_SIG_NONCE="$(openssl rand -hex 16)" && [[ "$DEV_SIG_NONCE" =~ ^[0-9a-f]{32}$ ]] \
    || { error "Developer session: could not make a nonce (openssl rand)"; return 1; }
  DEV_SIG_B64="$(dev_session_canonical "$DEV_SESSION_SIG_METHOD" "$DEV_SESSION_HOST" "$path" "$DEV_SIG_TS" \
                   "$DEV_SIG_NONCE" "$DEV_SESSION_FP" "$body_sha" \
                 | openssl dgst -sha256 -sign "$DEV_SESSION_KEY_FILE" | openssl base64 -A)" && [ -n "$DEV_SIG_B64" ] \
    || { error "Developer session: could not sign the request (openssl)"; return 1; }
}

# One signed POST. The body (it can hold the blob) goes on curl's STDIN, never in an argument.
# Sets DEV_HTTP_STATUS and DEV_HTTP_BODY (one line). Returns 1 when no answer came.
_dev_post() {
  local path="$1" body="$2" out
  DEV_HTTP_STATUS=""; DEV_HTTP_BODY=""
  if [ "${#body}" -gt "$DEV_SESSION_BODY_MAX" ]; then
    error "DEV_REQUEST_TOO_LARGE: a request of ${#body} bytes is over the relay's limit ($DEV_SESSION_BODY_MAX); not sent"
    return 1
  fi
  dev_session_sign "$path" "$body" || return 1
  # -q first: no curl config file of this machine changes the call.
  out="$(printf '%s' "$body" | curl -q -sS --proto "$DEV_SESSION_CURL_PROTO" --proto-redir "$DEV_SESSION_CURL_PROTO" --max-time "$DEV_SESSION_HTTP_TIMEOUT_S" --max-filesize "$DEV_SESSION_HTTP_MAX_BYTES" -X "$DEV_SESSION_SIG_METHOD" \
           -H "Content-Type: application/json" \
           -H "$DEV_SESSION_HDR_KEY: $DEV_SESSION_FP" -H "$DEV_SESSION_HDR_TS: $DEV_SIG_TS" \
           -H "$DEV_SESSION_HDR_NONCE: $DEV_SIG_NONCE" -H "$DEV_SESSION_HDR_SIG: $DEV_SIG_B64" \
           --data-binary @- -w '\n%{http_code}' "$DEV_SESSION_BASE_URL$path")" || return 1
  DEV_HTTP_STATUS="${out##*$'\n'}"
  DEV_HTTP_BODY="${out%$'\n'*}"
  DEV_HTTP_BODY="${DEV_HTTP_BODY//$'\n'/}"
  DEV_HTTP_BODY="${DEV_HTTP_BODY//$'\r'/}"
}

# The refusal code of the last answer (lower case letters and _ only), else "unknown".
_dev_code() {
  local code
  code="$(printf '%s' "$DEV_HTTP_BODY" | _dev_json_str "$DEV_SESSION_F_CODE")"
  [[ "$code" =~ ^[a-z_]{1,64}$ ]] || code="unknown"
  printf '%s\n' "$code"
}

# How long to wait after a rate limit: the answer's own number when it is 1 to DEV_SESSION_GIVE_UP_S
# seconds, else the usual retry time.
_dev_wait_after_limit() {
  local s
  s="$(printf '%s' "$DEV_HTTP_BODY" | _dev_json_num "$DEV_SESSION_F_RETRY_AFTER")"
  if [[ "$s" =~ ^[0-9]{1,4}$ ]] && [ "$s" -ge 1 ] && [ "$s" -le "$DEV_SESSION_GIVE_UP_S" ]; then printf '%s\n' "$s"
  else printf '%s\n' "$DEV_SESSION_RETRY_S"; fi
}

_dev_in() {
  case " $2 " in *" $1 "*) return 0 ;; esac
  return 1
}

# One clear line for a refusal.
_dev_refusal_line() {
  local code="$1" again="Run ./dev.sh start --developer=$DEV_SESSION_DOOR again"
  case "$code" in
    "$DEV_SESSION_CODE_REPLAYED")
      echo "Developer session ($code): this session was used from another place, so the cockpit closed it. $again and sign in." ;;
    "$DEV_SESSION_CODE_EXPIRED")
      echo "Developer session ($code): your sign-in has ended (the session maximum). $again and sign in." ;;
    "$DEV_SESSION_CODE_NOT_APPROVED")
      echo "Developer session ($code): this machine (key ...${DEV_SESSION_FP: -8}) is not approved. Ask a cockpit operator to approve it. $again after that." ;;
    "$DEV_SESSION_CODE_NOT_DEVELOPER")
      echo "Developer session ($code): your account is not a developer of $DEV_SESSION_APP in the organisation $DEV_SESSION_ORG. Ask an admin of that organisation for the developer role. $again after that." ;;
    "$DEV_SESSION_CODE_MACHINE_LIMIT")
      echo "Developer session ($code): you have the maximum number of machines for $DEV_SESSION_APP. Ask the operator to remove an old machine. $again after that." ;;
    "$DEV_SESSION_CODE_UNAVAILABLE")
      echo "Developer session ($code): the deployed dev app at $DEV_SESSION_DOOR cannot serve developers now (HTTP ${DEV_HTTP_STATUS:-none}). Tell the platform operator. $again later." ;;
    "$DEV_SESSION_CODE_DOOR")
      echo "Developer session ($code): $DEV_SESSION_DOOR is not a developer door of $DEV_SESSION_APP. Use https://<developer organisation>.$DEV_SESSION_APP.<zone>." ;;
    "$DEV_SESSION_CODE_ORG_NOT_READY")
      echo "Developer session ($code): developer access is not enabled for the organisation $DEV_SESSION_ORG; ask the operator. $again after that." ;;
    "$DEV_SESSION_CODE_ENV")
      echo "Developer session ($code): the app at $DEV_SESSION_DOOR is not the dev environment. The developer mode works with a dev door only." ;;
    "$DEV_SESSION_CODE_CLOCK")
      echo "Developer session ($code): this machine's clock differs from the server's by more than 30 s. Set the clock. $again." ;;
    *)
      if _dev_in "$code" "$DEV_SESSION_CODES_PAIRING_ENDED"; then
        echo "Developer session ($code): this pairing has ended (a wrong number too many times, or its time is over). $again."
      elif _dev_in "$code" "$DEV_SESSION_CODES_PLATFORM"; then
        echo "Developer session ($code): the platform cannot serve developers now. Tell the platform operator. $again later."
      elif _dev_in "$code" "$DEV_SESSION_CODES_RATE"; then
        echo "Developer session ($code): too many requests. Wait a minute. $again."
      else
        echo "Developer session ($code): the relay refused the request (HTTP ${DEV_HTTP_STATUS:-none}). $again."
      fi ;;
  esac
}

# ── The sealed blob: beside the key, owner-only, replaced by write-then-rename ─────────────────
_dev_blob_write() {
  local part="$DEV_SESSION_BLOB_FILE.part.$$"
  ( umask 077 && printf '%s' "$1" > "$part" && mv "$part" "$DEV_SESSION_BLOB_FILE" ) \
    || { rm -f "$part"; error "Developer session: could not store the session in $DEV_SESSION_DIR"; return 1; }
}

_dev_blob_remove() {
  rm -f "$DEV_SESSION_BLOB_FILE"
}

# The stored blob, only when it is in the blob's character set: it goes into a JSON text. A file
# with another content is removed (it is not this script's). Prints nothing then, and returns 1.
_dev_blob_read() {
  local blob
  blob="$(cat "$DEV_SESSION_BLOB_FILE" 2>/dev/null || true)"
  if ! _dev_is_sealed "$blob"; then
    _dev_blob_remove
    return 1
  fi
  printf '%s\n' "$blob"
}

# One caller at a time reads the blob, calls the relay and stores the new blob (the grant has
# one holder). A lock older than a minute is a dead caller's.
_dev_call_lock() {
  local waited=0 stale="$DEV_SESSION_CALL_LOCK.stale.$$"
  until mkdir "$DEV_SESSION_CALL_LOCK" 2>/dev/null; do
    if [ -n "$(find "$DEV_SESSION_CALL_LOCK" -maxdepth 0 -mmin +1 2>/dev/null)" ]; then
      # Moved away under a name of this process, then checked again: a lock that another caller
      # took in between is new, and goes back.
      if mv "$DEV_SESSION_CALL_LOCK" "$stale" 2>/dev/null; then
        if [ -n "$(find "$stale" -maxdepth 0 -mmin +1 2>/dev/null)" ]; then rmdir "$stale" 2>/dev/null || true
        else mv "$stale" "$DEV_SESSION_CALL_LOCK" 2>/dev/null || true; fi
      fi
      continue
    fi
    [ "$waited" -lt "$DEV_SESSION_CALL_LOCK_WAIT_S" ] \
      || { error "Developer session: another dev.sh holds the session ($DEV_SESSION_CALL_LOCK)"; return 1; }
    sleep 1
    waited=$((waited + 1))
  done
}

_dev_call_unlock() {
  rmdir "$DEV_SESSION_CALL_LOCK" 2>/dev/null || true
}

# Take a token answer: check each field this file uses, store the new blob, and keep the answer
# WITHOUT the blob for the backend (DEV_SESSION_ANSWER). On any doubt nothing is kept.
_dev_take_answer() {
  local body="$1" blob exp api cell tenant token kept name api_host scope expires
  # Each field this file checks is in the answer one time: the backend's JSON reader must see the
  # value that was checked here, never a second one.
  for name in "$DEV_SESSION_F_BLOB" "$DEV_SESSION_F_TOKEN" "$DEV_SESSION_F_TENANT" "$DEV_SESSION_F_API_URL" \
              "$DEV_SESSION_F_CELL" "$DEV_SESSION_F_SESSION_EXP" "$DEV_SESSION_F_SCOPE" "$DEV_SESSION_F_EXPIRES_AT"; do
    if [ "$(printf '%s\n' "$body" | _dev_json_count "$name")" != "1" ]; then
      error "DEV_ANSWER_MALFORMED: the relay's answer does not have each field one time; nothing kept"
      return 1
    fi
  done
  for name in $DEV_SESSION_F_NEVER_IN_CONTAINER; do
    if [ "$(printf '%s\n' "$body" | _dev_json_count "$name")" != "0" ]; then
      error "DEV_ANSWER_MALFORMED: the relay's answer has the field $name, which must never reach a container; nothing kept"
      return 1
    fi
  done
  blob="$(printf '%s' "$body" | _dev_json_str "$DEV_SESSION_F_BLOB")"
  token="$(printf '%s' "$body" | _dev_json_str "$DEV_SESSION_F_TOKEN")"
  tenant="$(printf '%s' "$body" | _dev_json_str "$DEV_SESSION_F_TENANT")"
  api="$(printf '%s' "$body" | _dev_json_str "$DEV_SESSION_F_API_URL")"
  cell="$(printf '%s' "$body" | _dev_json_str "$DEV_SESSION_F_CELL")"
  exp="$(printf '%s' "$body" | _dev_json_num "$DEV_SESSION_F_SESSION_EXP")"
  scope="$(printf '%s' "$body" | _dev_json_str "$DEV_SESSION_F_SCOPE")"
  expires="$(printf '%s' "$body" | _dev_json_num "$DEV_SESSION_F_EXPIRES_AT")"
  kept="$(printf '%s' "$body" | _dev_strip_blob)"
  if ! _dev_is_sealed "$blob" || [ -z "$token" ] || ! [[ "$exp" =~ ^[0-9]{9,11}$ ]] \
     || ! [[ "$expires" =~ ^[0-9]{9,11}$ ]] \
     || ! [[ "$tenant" =~ ^[A-Za-z0-9_-]{1,128}$ ]] || ! [[ "$cell" =~ ^[A-Za-z0-9:._-]{1,128}$ ]] \
     || ! [[ "$api" =~ ^https://[a-z0-9]([a-z0-9.-]*[a-z0-9])?(:[0-9]{2,5})?(/[A-Za-z0-9._/-]*)?$ ]]; then
    error "DEV_ANSWER_MALFORMED: the relay's answer is not a token answer this dev.sh can use; nothing kept"
    return 1
  fi
  # The session is for THIS door's organisation and THIS app, or it is not used at all.
  if [ "$tenant" != "$DEV_SESSION_ORG" ] || [ "$scope" != "$DEV_SESSION_SCOPE" ]; then
    error "DEV_ANSWER_NOT_FOR_THIS_DOOR: the relay's answer is not for the organisation $DEV_SESSION_ORG and the scope $DEV_SESSION_SCOPE; nothing kept"
    return 1
  fi
  api_host="${api#https://}"; api_host="${api_host%%/*}"; api_host="${api_host%%:*}"
  if [ "${api_host%".$DEV_SESSION_ZONE"}" = "$api_host" ]; then
    error "DEV_DATA_URL_REFUSED: the relay named a data service outside the door's zone ($DEV_SESSION_ZONE); nothing kept"
    return 1
  fi
  case "$kept" in
    *"$blob"* | *"\"$DEV_SESSION_F_BLOB\""*)
      error "DEV_ANSWER_MALFORMED: could not take the sealed blob out of the answer; nothing goes to a container"
      return 1 ;;
  esac
  _dev_blob_write "$blob" || return 1
  DEV_SESSION_ANSWER="$kept"
  DEV_SESSION_EXP="$exp"
  DEV_SESSION_API_URL="$api"
  DEV_SESSION_CELL_ID="$cell"
}

# One token call with the stored blob. Returns 0 (new token and blob taken), 2 (the relay refused:
# DEV_SESSION_REFUSAL has the code; a final refusal removed the blob), 3 (an answer that cannot be
# used), 1 (no answer, or a refusal that can pass: try again).
dev_session_token() {
  local blob rc=0
  DEV_SESSION_REFUSAL=""; DEV_SESSION_WAIT_S=""
  _dev_call_lock || return 1
  if ! blob="$(_dev_blob_read)"; then
    _dev_call_unlock
    DEV_SESSION_REFUSAL="$DEV_SESSION_CODE_EXPIRED"
    return 2
  fi
  if ! _dev_post "$DEV_SESSION_PATH_TOKEN" "{\"$DEV_SESSION_F_BLOB\":\"$blob\"}"; then
    rc=1
  elif [ "$DEV_HTTP_STATUS" = "200" ]; then
    _dev_take_answer "$DEV_HTTP_BODY" || { _dev_blob_remove; rc=3; }
  else
    DEV_SESSION_REFUSAL="$(_dev_code)"
    if _dev_in "$DEV_SESSION_REFUSAL" "$DEV_SESSION_CODES_FINAL"; then
      _dev_blob_remove
      rc=2
    elif _dev_in "$DEV_SESSION_REFUSAL" "$DEV_SESSION_CODES_RATE"; then
      DEV_SESSION_WAIT_S="$(_dev_wait_after_limit)"
      rc=1
    else
      warn "$(_dev_refusal_line "$DEV_SESSION_REFUSAL")"
      rc=1
    fi
  fi
  _dev_call_unlock
  return "$rc"
}

# ── Pairing (design 3.3) ───────────────────────────────────────────────────────────────────────
# Open an address in the developer's browser. Returns 1 when this machine has no opener.
_dev_open() {
  if [ "$(uname -s)" = "Darwin" ] && command -v open >/dev/null 2>&1; then
    open "$1" >/dev/null 2>&1
  elif command -v xdg-open >/dev/null 2>&1; then
    xdg-open "$1" >/dev/null 2>&1
  else
    return 1
  fi
}

# This machine's name for the operator's list: hostname/os in the relay's character set (each
# other byte is a "-"), cut to the relay's length.
_dev_label() {
  local label
  label="$(hostname -s 2>/dev/null || hostname)/$(uname -s)"
  label="$(printf '%s' "$label" | LC_ALL=C tr -c "$DEV_SESSION_LABEL_NOT" '-')"
  printf '%s\n' "${label:0:$DEV_SESSION_LABEL_MAX}"
}

# Start a pairing, show the match number, open the door's consent page, then ask for the result
# with signed requests until the relay gives the first token answer.
dev_session_pair() {
  local pem body pairing match consent state deadline told=0 page ticket
  pem="$(openssl ec -in "$DEV_SESSION_KEY_FILE" -pubout 2>/dev/null | awk '{ printf "%s\\n", $0 }')" && [ -n "$pem" ] \
    || { error "DEV_KEY_UNREADABLE: could not read the public key of $DEV_SESSION_KEY_FILE"; return 1; }
  body="{\"$DEV_SESSION_F_PUBLIC_KEY\":\"$pem\",\"$DEV_SESSION_F_LABEL\":\"$(_dev_label)\"}"
  _dev_post "$DEV_SESSION_PATH_PAIR_START" "$body" \
    || { error "Developer session: no answer from $DEV_SESSION_DOOR (is the deployed dev app up?)"; return 1; }
  [ "$DEV_HTTP_STATUS" = "200" ] || { error "$(_dev_refusal_line "$(_dev_code)")"; return 1; }
  pairing="$(printf '%s' "$DEV_HTTP_BODY" | _dev_json_str "$DEV_SESSION_F_PAIRING")"
  match="$(printf '%s' "$DEV_HTTP_BODY" | _dev_json_str "$DEV_SESSION_F_MATCH")"
  consent="$(printf '%s' "$DEV_HTTP_BODY" | _dev_json_str "$DEV_SESSION_F_CONSENT")"
  if ! [[ "$pairing" =~ ^[A-Za-z0-9_-]{16,128}$ ]] || ! [[ "$match" =~ ^[0-9]{3}-[0-9]{3}$ ]]; then
    error "DEV_ANSWER_MALFORMED: the relay's pairing answer has no pairing id or match number"
    return 1
  fi
  # Only the door's own consent page is opened, never another address from an answer.
  page="$DEV_SESSION_DOOR$DEV_SESSION_PATH_PAIR_CONSENT?$DEV_SESSION_CONSENT_QUERY="
  ticket="${consent#"$page"}"
  if [ "$ticket" = "$consent" ] || ! _dev_is_sealed "$ticket"; then
    error "DEV_CONSENT_URL_REFUSED: the relay's consent address is not $DEV_SESSION_DOOR$DEV_SESSION_PATH_PAIR_CONSENT; not opened"
    return 1
  fi
  info "Developer session: sign in on the page that opens now: $consent"
  echo ""
  echo "      ==========================="
  echo "        Match number:  $match"
  echo "      ==========================="
  echo ""
  info "Type this number in the browser page that opens. Never type a number someone sent you."
  _dev_open "$consent" || info "Open the page above in your browser."
  deadline=$(( $(date +%s) + DEV_SESSION_PAIR_WAIT_S ))
  body="{\"$DEV_SESSION_F_PAIRING\":\"$pairing\"}"
  while :; do
    if _dev_post "$DEV_SESSION_PATH_PAIR_STATUS" "$body"; then
      if [ "$DEV_HTTP_STATUS" != "200" ]; then
        _dev_in "$(_dev_code)" "$DEV_SESSION_CODES_RATE" || { error "$(_dev_refusal_line "$(_dev_code)")"; return 1; }
        sleep "$(_dev_wait_after_limit)"
      elif [ -n "$(printf '%s' "$DEV_HTTP_BODY" | _dev_json_str "$DEV_SESSION_F_BLOB")" ]; then
        _dev_take_answer "$DEV_HTTP_BODY" || return 1
        info "Developer session: this machine is signed in (key ...${DEV_SESSION_FP: -8})"
        return 0
      else
        state="$(printf '%s' "$DEV_HTTP_BODY" | _dev_json_str "$DEV_SESSION_F_STATE")"
        case "$state" in
          "$DEV_SESSION_STATE_STARTED") ;;
          "$DEV_SESSION_STATE_PENDING")
            [ "$told" -eq 1 ] || info "Developer session: this machine (key ...${DEV_SESSION_FP: -8}) waits for a cockpit operator's approval"
            told=1 ;;
          *) error "DEV_ANSWER_MALFORMED: the relay's pairing answer has no known state"; return 1 ;;
        esac
      fi
    fi
    if [ "$(date +%s)" -ge "$deadline" ]; then
      error "DEV_PAIRING_TIMED_OUT: no confirmation in ${DEV_SESSION_PAIR_WAIT_S}s. Run ./dev.sh start --developer=$DEV_SESSION_DOOR again"
      return 1
    fi
    sleep "$DEV_SESSION_POLL_S"
  done
}

# End the stored session at the cockpit (best effort) and remove it from this machine.
_dev_end_stored() {
  local blob
  [ -e "$DEV_SESSION_BLOB_FILE" ] || return 0
  _dev_call_lock || return 1
  if blob="$(_dev_blob_read)"; then
    if ! _dev_post "$DEV_SESSION_PATH_REVOKE" "{\"$DEV_SESSION_F_BLOB\":\"$blob\"}" || [ "$DEV_HTTP_STATUS" != "200" ] \
       || printf '%s' "$DEV_HTTP_BODY" | grep -E "\"$DEV_SESSION_F_REVOKED\"[[:space:]]*:[[:space:]]*false" >/dev/null; then
      warn "Developer session: the cockpit did not confirm the end of this machine's session: its access ends at the session's end or when the operator removes the machine"
    fi
  fi
  _dev_blob_remove
  _dev_call_unlock
}

# A session for this start. EACH start pairs: the developer signs in and confirms the match
# number. The one exception: a refresher of this host runs and holds the stored session (a
# container made again, a second checkout in the session). A stored session with NO live refresher
# is ended and removed first: a copied key folder (key and blob) gives nothing without a sign-in.
dev_session_obtain() {
  local rc=0
  if [ -e "$DEV_SESSION_BLOB_FILE" ]; then
    if [ -n "$(_dev_loop_pid || true)" ]; then
      dev_session_token || rc=$?
      case "$rc" in
        0) return 0 ;;
        2) if ! _dev_in "$DEV_SESSION_REFUSAL" "$DEV_SESSION_CODES_PAIR_AGAIN"; then
             error "$(_dev_refusal_line "$DEV_SESSION_REFUSAL")"
             return 1
           fi
           info "Developer session: the session is over ($DEV_SESSION_REFUSAL): a new sign-in" ;;
        *) error "Developer session: no usable answer from $DEV_SESSION_DOOR"; return 1 ;;
      esac
    else
      info "Developer session: a session from an earlier start is ended; this start signs in again"
      _dev_end_stored || return 1
    fi
  fi
  dev_session_pair
}

# ── The compose: an overlay with checked, non-secret settings ──────────────────────────────────
dev_session_write_overlay() {
  local hosts
  dev_session_ports || return 1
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
      echo "      AJNA_DEV_ALLOWED_ORIGINS: \"http://$DEV_SESSION_ORG.$DEV_SESSION_APP.$DEV_SESSION_LOCAL_ZONE:$PORT_UI\""
      echo "      APP_NAME: \"$DEV_SESSION_APP\""
      echo "      IBEX_API_URL: \"$DEV_SESSION_API_URL\""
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
  project="$DEV_SESSION_APP$DEV_SESSION_PROJECT_INFIX$(printf '%s' "$SCRIPT_DIR" | _sha256 | cut -c1-8)"
  mkdir -p "$empty/sdk" "$empty/bricks" "$empty/certs"
  _dev_empty_file "$local_dir/no-kit-key"
  _dev_empty_file "$local_dir/no-kit-env"
  if [ -d "$lp" ]; then lp="$(cd "$lp" && pwd)"; else lp="./local-plugins"; fi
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

# Hand the session (the token answer without the blob) to each running backend, on stdin.
dev_session_deliver() {
  local cids cid failed=0
  cids="$(_dev_backends)" || { error "Developer session: could not list the backend containers (docker ps)"; return 1; }
  for cid in $cids; do
    _platform_put "$cid" "$DEV_SESSION_FILE_NAME" "$DEV_SESSION_ANSWER" \
      || { warn "Developer session: could not hand the session to container $cid"; failed=1; }
  done
  [ "$failed" -eq 0 ]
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
  local cid secret url
  cid="$(dev_session_dc ps -q backend)" && [ -n "$cid" ] \
    || { error "Developer session: the backend container is not running"; return 1; }
  secret="$(openssl rand -hex 32)" && [[ "$secret" =~ ^[0-9a-f]{64}$ ]] || return 1
  _platform_put "$cid" "$DEV_SESSION_ENTER_NAME" "$secret" || return 1
  url="http://$DEV_SESSION_ORG.$DEV_SESSION_APP.$DEV_SESSION_LOCAL_ZONE:$PORT_UI$DEV_SESSION_ENTER_PATH"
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
    dev_session_token || rc=$?
    case "$rc" in
      0) failed_s=0; wait="$DEV_SESSION_REFRESH_S"
         dev_session_deliver || true ;;
      2) _dev_tell "$(_dev_refusal_line "$DEV_SESSION_REFUSAL")"
         return 0 ;;
      3) _dev_tell "Developer session: the relay's answer could not be used. Run ./dev.sh start --developer=$DEV_SESSION_DOOR again."
         return 0 ;;
      *) wait="${DEV_SESSION_WAIT_S:-$DEV_SESSION_RETRY_S}"; failed_s=$((failed_s + wait))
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
  local door="$1" svc="${2:-}"
  case "$svc" in
    "" | backend | ui) ;;
    *) error "The developer mode starts backend and ui only (got '$svc')"; return 1 ;;
  esac
  _dev_no_trace || return 1
  dev_session_bind_check || return 1
  dev_session_door "$door" || return 1
  dev_session_ports || return 1
  dev_session_env_check || return 1
  check_docker
  ensure_ghcr_login
  if [ "$svc" != "backend" ] && [ ! -e "$UI_DIR/.git" ]; then
    clone_repos "$UI_DIR|git@github.com:ajnacloud-ksj/${PROJECT_NAME}-ui.git|$UI_BRANCH"
    [ -d "$UI_DIR" ] || { error "DEV_UI_MISSING: $UI_DIR is missing and could not be cloned (your GitHub access to ${PROJECT_NAME}-ui)"; return 1; }
  fi
  if [ "$svc" = "ui" ]; then
    dev_session_active || { error "The developer mode's ui needs the backend first: ./dev.sh start --developer=$door"; return 1; }
    dev_session_dc up -d --build ui
    return
  fi
  dev_session_key || return 1
  dev_session_obtain || return 1
  dev_session_write_overlay || return 1
  printf '%s\n' "$DEV_SESSION_DOOR" > "$DEV_SESSION_ACTIVE_FILE"
  # The backend starts ALONE first: its start waits for the session file, and the UI waits for
  # a healthy backend (the same order as dev_platform.sh platform_up).
  dev_session_dc up -d --build --force-recreate --no-deps backend \
    || { error "Developer session: the backend did not start"; return 1; }
  dev_session_deliver || return 1
  if [ -z "$svc" ]; then
    dev_session_dc up -d --build || { error "Developer session: the ui did not start (./dev.sh logs)"; return 1; }
  fi
  dev_session_spawn
  echo ""
  info "Developer mode: $DEV_SESSION_APP in the developer organisation $DEV_SESSION_ORG (data: cloud dev, through $DEV_SESSION_DOOR)"
  echo "  Backend  →  http://localhost:$PORT_BACKEND  (loopback only)"
  echo "  UI       →  http://$DEV_SESSION_ORG.$DEV_SESSION_APP.$DEV_SESSION_LOCAL_ZONE:$PORT_UI"
  echo "  Stop     →  ./dev.sh stop  (it also ends the session of this machine)"
  # A new backend container has an empty tmpfs: a new entry secret, and the page opens again.
  _dev_enter
}

dev_session_stop() {
  local svc="${1:-}" others pid
  _dev_no_trace || return 1
  _dev_resume || return 1
  if [ -n "$svc" ]; then
    dev_session_dc stop "$svc"
    return
  fi
  # A failed `down` must not keep the session alive: the end of the session goes on.
  dev_session_dc down || warn "Developer session: docker compose down failed; the session of this machine is ended all the same"
  rm -f "$DEV_SESSION_ACTIVE_FILE" "$DEV_SESSION_OVERLAY"
  dev_session_key || warn "Developer session: this machine's key could not be read"
  others="$(_dev_backends 2>/dev/null || true)"
  if [ -n "$others" ]; then
    info "Developer session: another checkout's backend still runs, so the session and its refresher stay"
    return 0
  fi
  # The call lock FIRST: a refresher is never stopped between its token call and the new blob.
  _dev_call_lock || { error "Developer session: the session of this machine is NOT ended (run ./dev.sh stop again)"; return 1; }
  pid="$(_dev_loop_pid || true)"
  [ -z "$pid" ] || kill "$pid" 2>/dev/null || true
  rm -f "$DEV_SESSION_LOOP_LOCK/pid" "$DEV_SESSION_LOOP_LOCK/pid.self" "$DEV_SESSION_LOOP_LOCK/pid.part" "$DEV_SESSION_PID_FILE"
  rmdir "$DEV_SESSION_LOOP_LOCK" 2>/dev/null || true
  _dev_call_unlock
  # End the grant at the cockpit too; the token on this machine ends in 5 minutes or less.
  [ -n "$DEV_SESSION_FP" ] || { _dev_blob_remove; return 0; }
  _dev_end_stored || return 1
  info "Developer session: stopped; this machine's session is ended"
}

dev_session_status() {
  local pid
  _dev_no_trace || return 1
  _dev_resume || return 1
  dev_session_dc ps
  echo ""
  info "Developer mode: $DEV_SESSION_APP in $DEV_SESSION_ORG, through $DEV_SESSION_DOOR"
  echo "  Backend  →  http://localhost:$PORT_BACKEND"
  echo "  UI       →  http://$DEV_SESSION_ORG.$DEV_SESSION_APP.$DEV_SESSION_LOCAL_ZONE:$PORT_UI"
  pid="$(_dev_loop_pid || true)"
  if [ -n "$pid" ]; then
    echo "  Session  →  the refresher runs (process $pid)"
  else
    echo "  Session  →  the refresher does NOT run: ./dev.sh start --developer=$DEV_SESSION_DOOR"
    [ ! -s "$DEV_SESSION_LOG" ] || echo "  Last line of its log: $(awk 'END { print }' "$DEV_SESSION_LOG")"
  fi
}
