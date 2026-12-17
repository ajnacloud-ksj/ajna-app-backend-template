# shellcheck shell=bash
# shellcheck disable=SC2034  # the names set here are read by dev_session.sh, which sources this file
# The DEVELOPER mode of dev.sh, part 2 of 2 (sourced by dev_session.sh; never run on its own).
#
# What talks to the relay of the deployed dev app: the relay contract, this machine's key, the
# signed request, the answer checks, the sealed blob and the pairing. dev_session.sh has the
# commands (start, stop, status), the compose and the refresher, and says how the mode works.

# >>> the relay contract (spec 3.3, 3.4) >>>
# Every endpoint path, header name, JSON field and refusal code that this file uses. The server
# side is built from the same specification: change a name here and nowhere else.
DEV_SESSION_RELAY_PREFIX="/api/v1/dev/relay"
DEV_SESSION_PATH_PAIR_START="$DEV_SESSION_RELAY_PREFIX/pair/start"
DEV_SESSION_PATH_PAIR_CONSENT="$DEV_SESSION_RELAY_PREFIX/pair/consent"
DEV_SESSION_PATH_PAIR_STATUS="$DEV_SESSION_RELAY_PREFIX/pair/status"
DEV_SESSION_PATH_TOKEN="$DEV_SESSION_RELAY_PREFIX/token"
DEV_SESSION_PATH_REVOKE="$DEV_SESSION_RELAY_PREFIX/revoke"
# The developer's data branch (ajna-cloud-sdk S1, cockpit C1; the commands are in dev_branch.sh).
# The token route takes {blob, mode} or {blob, mode, as_role}; the relay has no default mode.
DEV_SESSION_PATH_SCHEMA_APPLY="$DEV_SESSION_RELAY_PREFIX/schema/apply"
DEV_SESSION_F_MODE="mode"
DEV_SESSION_MODE_BRANCH="branch"           # the developer's own branch: the default of dev.sh
DEV_SESSION_MODE_SHARED="shared"           # the shared dev data (--shared)
DEV_SESSION_F_AS_ROLE="as_role"            # view as a role: branch mode only
DEV_SESSION_AS_ROLE_RE='^[a-z0-9][a-z0-9_-]{0,63}$'
DEV_SESSION_F_AREA="area"                  # the branch: <the app's namespace>__dev_<8 hex>
DEV_SESSION_AREA_INFIX="__dev_"
DEV_SESSION_F_SCHEMA_HASH="schema_hash"    # 64 hex, or "" when nothing was applied
# A shared-mode answer carries developer_purpose: true, a branch answer its area (multi-role
# contract §1, §1a: a caller that does not find the marker must refuse the token).
DEV_SESSION_F_DEVELOPER_PURPOSE="developer_purpose"
# schema/apply: body {blob, schemas, capabilities?}, up to DEV_SESSION_SCHEMA_BODY_MAX bytes. The
# blob is NOT rotated. Answer: {area, complete, changes, menu, schema_hash, swap_again,
# unchecked_types, help?}. Not complete: send the same apply again. swap_again: a new token.
DEV_SESSION_F_SCHEMAS="schemas"
DEV_SESSION_F_CAPABILITIES="capabilities"
DEV_SESSION_F_COMPLETE="complete"
DEV_SESSION_F_CHANGES="changes"
DEV_SESSION_F_MENU="menu"                  # a state word: stored | unchanged | none
DEV_SESSION_F_SWAP_AGAIN="swap_again"
DEV_SESSION_F_UNCHECKED="unchecked_types"
DEV_SESSION_F_HELP="help"
DEV_SESSION_F_TABLE="table"; DEV_SESSION_F_ACTION="action"; DEV_SESSION_F_COLUMNS="columns"; DEV_SESSION_F_REASON="reason"
DEV_SESSION_SCHEMA_BODY_MAX=1048576
# The reset of the developer's OWN branch: body {blob}; the blob is NOT rotated. Answer {area,
# complete}; not complete: send the same call again. After it the branch is empty (tables,
# counters, files, the seed marker), and the next token answer has an empty schema hash.
DEV_SESSION_PATH_RESET="$DEV_SESSION_RELAY_PREFIX/reset"
# The SDK's tool (in the backend container): the app's table set and its hash, as ONE JSON line
# {"schemas": {...}, "capabilities": {...} | null, "schema_hash": "<64 hex>"}. The cockpit computes
# the hash with the same rule, so dev.sh never hashes a schema.
DEV_SESSION_FILES_MODULE="ajna_cloud.dev_branch_files"
# The SDK's seed step for a branch (in the RUNNING backend container, with its branch session):
# it reads the seed marker, runs the app's own seed when the branch has none, and records it.
# ONE JSON line {"seed": "ran" | "current" | "none", ...}; exit 0. An SDK without the module is
# named to the developer (the branch is then not seeded), never worked around.
DEV_SESSION_SEED_MODULE="ajna_cloud.dev_branch_seed"
DEV_SESSION_SEED_HANDLER="src.app:lambda_handler"
DEV_SESSION_F_SEED="seed"
DEV_SESSION_SEED_RAN="ran"; DEV_SESSION_SEED_CURRENT="current"; DEV_SESSION_SEED_NONE="none"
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
DEV_SESSION_F_COCKPIT_URL="cockpit_api_url"
DEV_SESSION_F_CODE="code"                  # a refusal's body is {"code": ..., "error": ...}
DEV_SESSION_STATE_STARTED="started"
# Refusal codes with their own line for the developer.
DEV_SESSION_CODE_REPLAYED="grant_replayed"
DEV_SESSION_CODE_EXPIRED="session_expired"
# The browser sign-in is too old to start a 24-hour session (the cockpit asks for a sign-in within
# the last hour): the consent page makes the developer sign in again.
DEV_SESSION_CODE_SIGN_IN_AGAIN="dev_sign_in_again"
DEV_SESSION_CODE_NOT_APPROVED="machine_not_approved"
DEV_SESSION_CODE_CLOCK="dev_request_stale"
DEV_SESSION_CODE_NOT_DEVELOPER="not_a_developer"
DEV_SESSION_CODE_UNAVAILABLE="dev_relay_unavailable"
DEV_SESSION_CODE_MACHINE_LIMIT="machine_limit"
DEV_SESSION_CODE_DOOR="dev_door_refused"
DEV_SESSION_CODE_ORG_NOT_READY="dev_org_not_ready"
DEV_SESSION_CODE_ENV="env_mismatch"
DEV_SESSION_CODE_NO_MAIL="dev_notice_unavailable"
# A bad signature and, on token and revoke, a key that the cockpit does not know.
DEV_SESSION_CODE_KEY_UNKNOWN="dev_signature_invalid"
# The branch (token and schema/apply). The data service's codes are UPPER case on the wire.
DEV_SESSION_CODE_AREA_LIMIT="DEV_AREA_LIMIT"
DEV_SESSION_CODE_AREA_DEV_ONLY="DEV_AREA_DEV_ONLY"
DEV_SESSION_CODE_AS_ROLE_UNKNOWN="AS_ROLE_NOT_DEFINED"
DEV_SESSION_CODE_AS_ROLE_LOCAL="AS_ROLE_LOCAL_ONLY"
DEV_SESSION_CODES_AREA_DROPPING="DEV_AREA_DROPPING DEV_AREA_DROP_IN_PROGRESS"
DEV_SESSION_CODE_AREA_NOT_OPEN="DEV_AREA_NOT_OPEN"
DEV_SESSION_CODE_AREA_APP="DEV_AREA_APP_NOT_ACTIVE"
DEV_SESSION_CODE_AREA_NOT_YOURS="DEV_AREA_NOT_YOURS"
DEV_SESSION_CODE_AREA_NOT_DEVELOPER="DEV_AREA_NOT_A_DEVELOPER"
DEV_SESSION_CODE_BRANCH_UNAVAILABLE="dev_branch_unavailable"
DEV_SESSION_CODE_MALFORMED="dev_request_malformed"
DEV_SESSION_CODE_SCHEMA_INVALID="dev_schema_invalid"
DEV_SESSION_CODE_BRANCH_UNKNOWN="dev_branch_unknown"     # reset: the developer has no branch yet
DEV_SESSION_CODE_AREA_DROPPED="DEV_AREA_DROPPED"
# Token refusals that no later try changes: the refresher says the line one time and ends.
DEV_SESSION_CODES_NO_RETRY="$DEV_SESSION_CODE_AREA_LIMIT $DEV_SESSION_CODE_AREA_DEV_ONLY $DEV_SESSION_CODE_AS_ROLE_UNKNOWN $DEV_SESSION_CODE_AS_ROLE_LOCAL $DEV_SESSION_CODE_AREA_NOT_OPEN $DEV_SESSION_CODE_AREA_APP $DEV_SESSION_CODE_AREA_NOT_YOURS $DEV_SESSION_CODE_AREA_NOT_DEVELOPER $DEV_SESSION_CODE_MALFORMED"
# schema/apply refusals that can pass: wait, then send the same apply again.
DEV_SESSION_CODES_APPLY_AGAIN="dev_apply_in_progress dev_schema_apply_failed"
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
# After one of them at start, `start` pairs again at once (a new sign-in gives a new session).
DEV_SESSION_CODES_FINAL="$DEV_SESSION_CODE_REPLAYED $DEV_SESSION_CODE_EXPIRED $DEV_SESSION_CODE_NOT_APPROVED grant_invalid $DEV_SESSION_CODE_NOT_DEVELOPER dev_blob_invalid machine_removed $DEV_SESSION_CODE_KEY_UNKNOWN"
# The container side (the SDK's developer mode: ajna-cloud-sdk docs/DEVELOPER_MODE.md): the tmpfs,
# the session file, the one-use entry secret of the local page and its entry path.
DEV_SESSION_DROP="/run/ajna-kit"
DEV_SESSION_FILE_NAME="dev-session.json"
DEV_SESSION_ENTER_NAME="dev-entry"
DEV_SESSION_ENTER_PATH="/api/v1/dev/local/enter"
# Fields that must stay outside the container: the SDK refuses a session file that has one. The
# blob is cut out of the answer; an answer with one of the others is refused as a whole.
DEV_SESSION_F_NEVER_IN_CONTAINER="grant id_token refresh_token machines"
# <<< the relay contract <<<

# Timing (seconds). The refresh is below the token's life of 300 s; a retry after a lost answer is
# inside the cockpit's 10 s grace for the previous blob.
DEV_SESSION_REFRESH_S=240
DEV_SESSION_RETRY_S=5
DEV_SESSION_GIVE_UP_S=300
DEV_SESSION_POLL_S=3
DEV_SESSION_PAIR_WAIT_S=300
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
DEV_SESSION_ENV_REFUSED="COCKPIT_APP_CREDENTIAL AJNA_ORIGIN_VERIFY_SECRET AJNA_KIT_RUNTIME_KEY_PEM AJNA_KIT_KEY_FILE AJNA_WORKLOAD_PROOF AJNA_RUNTIME_ASGI_SCHEDULER_TOKEN AWS_LAMBDA_FUNCTION_NAME CONTAINER_APP_NAME WEBSITE_INSTANCE_ID FUNCTIONS_WORKER_RUNTIME AJNA_LOGIN_ADAPTER COCKPIT_SSO_[A-Z0-9_]* AWS_EXECUTION_ENV ECS_CONTAINER_METADATA_URI ECS_CONTAINER_METADATA_URI_V4 AWS_CONTAINER_CREDENTIALS_RELATIVE_URI AWS_CONTAINER_CREDENTIALS_FULL_URI AWS_WEB_IDENTITY_TOKEN_FILE AWS_ROLE_ARN K_SERVICE KUBERNETES_SERVICE_HOST AJNA_RUNTIME_ADAPTER AUTH_MODE"

DEV_SESSION_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/ajna/dev-session"
DEV_SESSION_KEY_FILE="$DEV_SESSION_DIR/machine.pem"
# The zones a door can be in: one per line, committed with the app. A door is taken when its zone
# is a listed zone or below one. No setting and no flag changes the list.
DEV_SESSION_ZONES_FILE="$SCRIPT_DIR/.ajna/dev-door-zones"
# No door is committed: the developer names the app address of their own organisation. An older
# template committed one door here. The file is never read; a start refuses while it is there.
DEV_SESSION_STALE_DOOR_FILE="$SCRIPT_DIR/.ajna/dev-door"
# What one start chose, for the life of that start: the two ports and the local page's host label.
DEV_SESSION_PORTS_FILE="$SCRIPT_DIR/.local/dev-session.ports"
DEV_SESSION_LOCAL_FILE="$SCRIPT_DIR/.local/dev-session.local"
DEV_SESSION_PORT_TRIES=100
DEV_SESSION_OVERLAY="$SCRIPT_DIR/.local/dev-session.compose.yml"
DEV_SESSION_ACTIVE_FILE="$SCRIPT_DIR/.local/dev-session.active"
# The door of a session that `./dev.sh stop` stopped in this checkout (the sign-in is kept).
# While it is there and no session runs, db-setup and reset-db are refused by name: without it
# they took the KIT path after a stop. A start in either mode removes it.
DEV_SESSION_STOPPED_FILE="$SCRIPT_DIR/.local/dev-session.stopped"
DEV_SESSION_PID_FILE="$SCRIPT_DIR/.local/dev-session.pid"
DEV_SESSION_LOG="$SCRIPT_DIR/.local/dev-session.log"

DEV_SESSION_HOST=""; DEV_SESSION_DOOR=""; DEV_SESSION_BASE_URL=""; DEV_SESSION_ORG=""; DEV_SESSION_APP=""
DEV_SESSION_ZONE=""; DEV_SESSION_SCOPE=""
DEV_SESSION_FP=""; DEV_SESSION_ANSWER=""; DEV_SESSION_EXP=0; DEV_SESSION_API_URL=""; DEV_SESSION_CELL_ID=""
DEV_SESSION_COCKPIT_URL=""
# The data mode of this computer's session for the app and organisation (dev_branch.sh), and what
# the last token answer said of the branch.
DEV_SESSION_MODE="$DEV_SESSION_MODE_BRANCH"; DEV_SESSION_AS_ROLE=""; DEV_SESSION_MODE_FILE=""
DEV_SESSION_AREA=""; DEV_SESSION_SERVER_HASH=""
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

# One true/false field: prints true or false, else nothing.
_dev_json_bool() {
  sed -n -E 's/.*"'"$1"'"[[:space:]]*:[[:space:]]*(true|false)[[:space:]]*[,}].*/\1/p'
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
    [ -e "$key" ] || { error "DEV_KEY_NOT_MADE: could not make this computer's key in $dir (openssl)"; return 1; }
    info "Developer session: this computer's key is in $dir (it never leaves this computer)"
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
# Sets DEV_HTTP_STATUS and DEV_HTTP_BODY (one line). Returns 1 when no answer came. $3: the
# route's own body limit (the schema route), else the relay's usual one.
_dev_post() {
  local path="$1" body="$2" max="${3:-$DEV_SESSION_BODY_MAX}" out
  DEV_HTTP_STATUS=""; DEV_HTTP_BODY=""
  if [ "$(printf '%s' "$body" | wc -c | tr -d ' ')" -gt "$max" ]; then
    error "DEV_REQUEST_TOO_LARGE: a request of ${#body} characters is over the relay's limit for this route ($max bytes); not sent"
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

# The refusal code of the last answer (letters and _ only: the data service's codes are UPPER
# case), else "unknown".
_dev_code() {
  local code
  code="$(printf '%s' "$DEV_HTTP_BODY" | _dev_json_str "$DEV_SESSION_F_CODE")"
  [[ "$code" =~ ^[A-Za-z_]{1,64}$ ]] || code="unknown"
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
      echo "Developer session ($code): your 24-hour developer session has ended. $again and sign in on the page that opens." ;;
    "$DEV_SESSION_CODE_SIGN_IN_AGAIN")
      echo "Developer session ($code): your browser sign-in is too old to start a developer session. $again. On the page that opens, sign in again when it asks, then type the number." ;;
    "$DEV_SESSION_CODE_NOT_APPROVED")
      echo "Developer session ($code): this computer (key ...${DEV_SESSION_FP: -8}) was removed from developer sessions for $DEV_SESSION_APP. $again and sign in: that adds it again." ;;
    "$DEV_SESSION_CODE_NOT_DEVELOPER")
      echo "Developer session ($code): your account is not a developer of $DEV_SESSION_APP in the organisation $DEV_SESSION_ORG. Ask an admin of that organisation for the developer role. $again after that." ;;
    "$DEV_SESSION_CODE_MACHINE_LIMIT")
      echo "Developer session ($code): you have the maximum number of computers for $DEV_SESSION_APP. Remove an old computer in the portal (My account → Computers), or ask an admin of the organisation $DEV_SESSION_ORG. $again after that." ;;
    "$DEV_SESSION_CODE_UNAVAILABLE")
      echo "Developer session ($code): the deployed dev app at $DEV_SESSION_DOOR cannot serve developers now (HTTP ${DEV_HTTP_STATUS:-none}). Tell the platform operator. $again later." ;;
    "$DEV_SESSION_CODE_DOOR")
      echo "Developer session ($code): $DEV_SESSION_DOOR is not a developer door of $DEV_SESSION_APP. Use https://<developer organisation>.$DEV_SESSION_APP.<zone>." ;;
    "$DEV_SESSION_CODE_ORG_NOT_READY")
      echo "Developer session ($code): local development is not on for the organisation $DEV_SESSION_ORG. An owner of that organisation can ask the platform team to turn it on. $again after that." ;;
    "$DEV_SESSION_CODE_ENV")
      echo "Developer session ($code): the app at $DEV_SESSION_DOOR is not the dev environment. The developer mode works with a dev door only." ;;
    "$DEV_SESSION_CODE_NO_MAIL")
      echo "Developer session ($code): developer access is not ready: the operator must set up mail. $again after that." ;;
    "$DEV_SESSION_CODE_KEY_UNKNOWN")
      echo "Developer session ($code): this computer is not registered or its key changed. $again to pair." ;;
    "$DEV_SESSION_CODE_CLOCK")
      echo "Developer session ($code): this computer's clock differs from the server's by more than 30 s. Set the clock. $again." ;;
    "$DEV_SESSION_CODE_AREA_LIMIT")
      echo "Developer session ($code): the organisation $DEV_SESSION_ORG has the maximum number of developer branches. Ask an admin of that organisation to remove an unused one, or work on the shared dev data: ./dev.sh start --developer=<door> --shared." ;;
    "$DEV_SESSION_CODE_AREA_DEV_ONLY")
      echo "Developer session ($code): a developer branch exists only in the dev environment, and $DEV_SESSION_DOOR is not in it." ;;
    "$DEV_SESSION_CODE_AS_ROLE_UNKNOWN")
      echo "Developer session ($code): the role '$DEV_SESSION_AS_ROLE' is not in your branch's role menu. List the roles: ./dev.sh roles (a new role in the code reaches the branch with ./dev.sh db-setup)." ;;
    "$DEV_SESSION_CODE_AS_ROLE_LOCAL")
      echo "Developer session ($code): --as=<role> works in your own branch only, never on the shared dev data." ;;
    "$DEV_SESSION_CODE_AREA_NOT_OPEN")
      echo "Developer session ($code): your branch of $DEV_SESSION_APP is not open. $again; if it stays, tell the platform operator." ;;
    "$DEV_SESSION_CODE_AREA_APP")
      echo "Developer session ($code): the app $DEV_SESSION_APP is not active in the organisation $DEV_SESSION_ORG, so it has no developer branches. Ask an admin of that organisation." ;;
    "$DEV_SESSION_CODE_AREA_NOT_YOURS")
      echo "Developer session ($code): the branch the cockpit named is not yours, so nothing was done. Tell the platform operator." ;;
    "$DEV_SESSION_CODE_AREA_NOT_DEVELOPER")
      echo "Developer session ($code): your account does not have the developer role of $DEV_SESSION_APP in the organisation $DEV_SESSION_ORG. Ask an admin of that organisation. $again after that." ;;
    "$DEV_SESSION_CODE_BRANCH_UNAVAILABLE")
      echo "Developer session ($code): the platform cannot serve developer branches now (HTTP ${DEV_HTTP_STATUS:-none}). Tell the platform operator. $again later." ;;
    "$DEV_SESSION_CODE_MALFORMED")
      echo "Developer session ($code): the deployed dev app at $DEV_SESSION_DOOR did not take this request: this dev.sh is newer than the deployed dev app (it needs the SDK with developer branches), or the reverse. Tell the platform operator." ;;
    "$DEV_SESSION_CODE_AREA_DROPPED")
      echo "Developer session ($code): your branch of $DEV_SESSION_APP was removed. ./dev.sh restart opens a new one (empty, with the app's seed)." ;;
    "$DEV_SESSION_CODE_BRANCH_UNKNOWN")
      echo "Developer session ($code): you have no branch of $DEV_SESSION_APP yet. ./dev.sh start --developer=<door> opens it." ;;
    "$DEV_SESSION_CODE_SCHEMA_INVALID")
      echo "Developer session ($code): the cockpit refused the schema files in src/schemas: only app_ tables, at most 64 tables and 200 fields a table, and each field inside the schema rules. Correct the files. ./dev.sh db-setup after that." ;;
    *)
      if _dev_in "$code" "$DEV_SESSION_CODES_AREA_DROPPING"; then
        echo "Developer session ($code): your branch of $DEV_SESSION_APP is being removed, or its reset did not finish. Wait a minute, then run ./dev.sh reset-db again (with no running session: $again)."
      elif _dev_in "$code" "$DEV_SESSION_CODES_APPLY_AGAIN"; then
        echo "Developer session ($code): the cockpit could not finish the schema change now. Wait a minute, then ./dev.sh db-setup."
      elif _dev_in "$code" "$DEV_SESSION_CODES_PAIRING_ENDED"; then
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
# $2: the data mode the request asked for; empty for the pairing's first answer, which names none.
_dev_take_answer() {
  local body="$1" asked="${2:-}" blob exp api cell cockpit tenant token kept name api_host scope expires cockpit_host
  # Each field this file checks is in the answer one time: the backend's JSON reader must see the
  # value that was checked here, never a second one.
  for name in "$DEV_SESSION_F_BLOB" "$DEV_SESSION_F_TOKEN" "$DEV_SESSION_F_TENANT" "$DEV_SESSION_F_API_URL" \
              "$DEV_SESSION_F_CELL" "$DEV_SESSION_F_COCKPIT_URL" "$DEV_SESSION_F_SESSION_EXP" "$DEV_SESSION_F_SCOPE" "$DEV_SESSION_F_EXPIRES_AT"; do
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
  cockpit="$(printf '%s' "$body" | _dev_json_str "$DEV_SESSION_F_COCKPIT_URL")"
  exp="$(printf '%s' "$body" | _dev_json_num "$DEV_SESSION_F_SESSION_EXP")"
  scope="$(printf '%s' "$body" | _dev_json_str "$DEV_SESSION_F_SCOPE")"
  expires="$(printf '%s' "$body" | _dev_json_num "$DEV_SESSION_F_EXPIRES_AT")"
  kept="$(printf '%s' "$body" | _dev_strip_blob)"
  if ! _dev_is_sealed "$blob" || [ -z "$token" ] || ! [[ "$exp" =~ ^[0-9]{9,11}$ ]] \
     || ! [[ "$expires" =~ ^[0-9]{9,11}$ ]] \
     || ! [[ "$tenant" =~ ^[A-Za-z0-9_-]{1,128}$ ]] || ! [[ "$cell" =~ ^[A-Za-z0-9:._-]{1,128}$ ]] \
     || ! [[ "$api" =~ ^https://[a-z0-9]([a-z0-9.-]*[a-z0-9])?(:[0-9]{2,5})?(/[A-Za-z0-9._/-]*)?$ ]] \
     || ! [[ "$cockpit" =~ ^https://[a-z0-9]([a-z0-9.-]*[a-z0-9])?(:[0-9]{2,5})?(/[A-Za-z0-9._/-]*)?$ ]]; then
    error "DEV_ANSWER_MALFORMED: the relay's answer is not a token answer this dev.sh can use; nothing kept"
    return 1
  fi
  # The session is for THIS door's organisation and THIS app, or it is not used at all.
  if [ "$tenant" != "$DEV_SESSION_ORG" ] || [ "$scope" != "$DEV_SESSION_SCOPE" ]; then
    error "DEV_ANSWER_NOT_FOR_THIS_DOOR: the relay's answer is not for the organisation $DEV_SESSION_ORG and the scope $DEV_SESSION_SCOPE; nothing kept"
    return 1
  fi
  _dev_answer_mode "$body" "$asked" || return 1
  api_host="${api#https://}"; api_host="${api_host%%/*}"; api_host="${api_host%%:*}"
  if [ "${api_host%".$DEV_SESSION_ZONE"}" = "$api_host" ]; then
    error "DEV_DATA_URL_REFUSED: the relay named a data service outside the door's zone ($DEV_SESSION_ZONE); nothing kept"
    return 1
  fi
  # The cockpit address is the relay's, and only inside the same zone: the app's .env (the local
  # kit's cockpit) is never a source of it, and there is no fallback.
  cockpit_host="${cockpit#https://}"; cockpit_host="${cockpit_host%%/*}"; cockpit_host="${cockpit_host%%:*}"
  if [ "${cockpit_host%".$DEV_SESSION_ZONE"}" = "$cockpit_host" ]; then
    error "DEV_COCKPIT_URL_REFUSED: the relay named a cockpit outside the door's zone ($DEV_SESSION_ZONE); nothing kept"
    return 1
  fi
  case "$kept" in
    *"$blob"* | *"\"$DEV_SESSION_F_BLOB\""*)
      error "DEV_ANSWER_MALFORMED: could not take the sealed blob out of the answer; nothing goes to a container"
      return 1 ;;
  esac
  _dev_blob_write "$blob" || return 1
  _dev_cockpit_changed "$cockpit"
  DEV_SESSION_ANSWER="$kept"
  DEV_SESSION_EXP="$exp"
  DEV_SESSION_API_URL="$api"
  DEV_SESSION_CELL_ID="$cell"
  DEV_SESSION_COCKPIT_URL="$cockpit"
}

# The branch part of a token answer, against the mode that was asked ($2). The pairing's first
# answer names no mode. A branch answer names THIS app's branch, its schema hash, and the view-as
# role only when one was asked. A shared answer names none of them. Sets DEV_SESSION_AREA and
# DEV_SESSION_SERVER_HASH. On any difference the whole answer is refused.
_dev_answer_mode() {
  local body="$1" asked="$2" mode area hash as n_mode n_area n_hash n_as ns
  n_mode="$(printf '%s\n' "$body" | _dev_json_count "$DEV_SESSION_F_MODE")"
  n_area="$(printf '%s\n' "$body" | _dev_json_count "$DEV_SESSION_F_AREA")"
  n_hash="$(printf '%s\n' "$body" | _dev_json_count "$DEV_SESSION_F_SCHEMA_HASH")"
  n_as="$(printf '%s\n' "$body" | _dev_json_count "$DEV_SESSION_F_AS_ROLE")"
  if [ -z "$asked" ]; then
    if [ "$n_mode$n_area$n_hash$n_as" != "0000" ]; then
      error "DEV_ANSWER_MALFORMED: the relay's pairing answer names a data mode, which only a token answer does; nothing kept"
      return 1
    fi
    DEV_SESSION_AREA=""; DEV_SESSION_SERVER_HASH=""
    return 0
  fi
  mode="$(printf '%s' "$body" | _dev_json_str "$DEV_SESSION_F_MODE")"
  area="$(printf '%s' "$body" | _dev_json_str "$DEV_SESSION_F_AREA")"
  hash="$(printf '%s' "$body" | _dev_json_str "$DEV_SESSION_F_SCHEMA_HASH")"
  as="$(printf '%s' "$body" | _dev_json_str "$DEV_SESSION_F_AS_ROLE")"
  ns="${DEV_SESSION_SCOPE##*:}"
  if [ "$n_mode" != "1" ] || [ "$mode" != "$asked" ]; then
    error "DEV_ANSWER_NOT_FOR_THIS_MODE: the relay's answer is not for the data mode '$asked'; nothing kept"
    return 1
  fi
  if [ "$asked" = "$DEV_SESSION_MODE_SHARED" ]; then
    if [ "$n_area$n_hash$n_as" != "000" ]; then
      error "DEV_ANSWER_NOT_FOR_THIS_MODE: the relay's answer for the shared dev data names a branch; nothing kept"
      return 1
    fi
    if [ "$(printf '%s\n' "$body" | _dev_json_count "$DEV_SESSION_F_DEVELOPER_PURPOSE")" != "1" ] \
       || [ "$(printf '%s' "$body" | _dev_json_bool "$DEV_SESSION_F_DEVELOPER_PURPOSE")" != "true" ]; then
      error "DEV_ANSWER_NOT_DEVELOPER_PURPOSE: the relay's answer for the shared dev data does not carry $DEV_SESSION_F_DEVELOPER_PURPOSE: true once, so it is not a developer token; nothing kept (the cockpit's relay may be older than this dev.sh)"
      return 1
    fi
    DEV_SESSION_AREA=""; DEV_SESSION_SERVER_HASH=""
    return 0
  fi
  if [ "$n_area" != "1" ] || [ "$n_hash" != "1" ] || ! [[ "$area" =~ ^"$ns$DEV_SESSION_AREA_INFIX"[0-9a-f]{8}$ ]] \
     || ! [[ "$hash" =~ ^([0-9a-f]{64})?$ ]]; then
    error "DEV_ANSWER_NOT_FOR_THIS_MODE: the relay's answer does not name a branch of $DEV_SESSION_APP ($ns$DEV_SESSION_AREA_INFIX<8 hex>) and its schema hash; nothing kept"
    return 1
  fi
  if { [ -z "$DEV_SESSION_AS_ROLE" ] && [ "$n_as" != "0" ]; } \
     || { [ -n "$DEV_SESSION_AS_ROLE" ] && { [ "$n_as" != "1" ] || [ "$as" != "$DEV_SESSION_AS_ROLE" ]; }; }; then
    error "DEV_ANSWER_NOT_FOR_THIS_MODE: the relay's answer is not for the view-as role that was asked ('${DEV_SESSION_AS_ROLE:-none}'); nothing kept"
    return 1
  fi
  DEV_SESSION_AREA="$area"; DEV_SESSION_SERVER_HASH="$hash"
}

# The cockpit address in the overlay of this start (a renewal cannot change a running container's
# environment). Nothing when there is no overlay yet.
_dev_overlay_cockpit() {
  [ -f "$DEV_SESSION_OVERLAY" ] || return 0
  sed -n -E '/^[[:space:]]*COCKPIT_API_URL:/{s/^[^"]*"([^"]*)".*/\1/p;q;}' "$DEV_SESSION_OVERLAY"
}

# A renewal that names another cockpit than the running backend has: warn by name, and never
# rewrite anything (the SDK refuses requests, DEV_COCKPIT_URL_MISMATCH, until the restart).
_dev_cockpit_changed() {
  local held; held="$(_dev_overlay_cockpit)"
  if [ -n "$held" ] && [ "$held" != "$1" ]; then
    warn "DEV_COCKPIT_URL_CHANGED: the relay now names another cockpit than this backend runs with; the backend refuses requests until you restart: ./dev.sh stop, then ./dev.sh start --developer=$DEV_SESSION_DOOR"
  fi
  return 0
}

# The token request: the stored blob, the data mode, and the view-as role when one was asked.
_dev_token_body() {
  local as=""
  [ -z "$DEV_SESSION_AS_ROLE" ] || as=",\"$DEV_SESSION_F_AS_ROLE\":\"$DEV_SESSION_AS_ROLE\""
  printf '{"%s":"%s","%s":"%s"%s}' "$DEV_SESSION_F_BLOB" "$1" "$DEV_SESSION_F_MODE" "$DEV_SESSION_MODE" "$as"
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
  if ! _dev_post "$DEV_SESSION_PATH_TOKEN" "$(_dev_token_body "$blob")"; then
    rc=1
  elif [ "$DEV_HTTP_STATUS" = "200" ]; then
    _dev_take_answer "$DEV_HTTP_BODY" "$DEV_SESSION_MODE" || { _dev_blob_remove; rc=3; }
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
# The opener is dev_dx.sh's dx_opener: open (macOS), wslview (WSL), xdg-open (Linux).
_dev_open() {
  local opener
  opener="$(dx_opener)" || return 1
  "$opener" "$1" >/dev/null 2>&1
}

# This computer's name: hostname/os in the relay's character set (each other byte is a "-"), cut
# to the relay's length.
_dev_label() {
  local label
  label="$(hostname -s 2>/dev/null || hostname)/$(uname -s)"
  label="$(printf '%s' "$label" | LC_ALL=C tr -c "$DEV_SESSION_LABEL_NOT" '-')"
  printf '%s\n' "${label:0:$DEV_SESSION_LABEL_MAX}"
}

# Start a pairing, show the match number, open the door's consent page, then ask for the result
# with signed requests until the relay gives the first token answer.
dev_session_pair() {
  local pem body pairing match consent state deadline page ticket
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
  # On the terminal even when stdout is a pipe (dev_dx.sh): a | tee hid it (2026-12-12).
  dx_match_box "$match"
  info "Type this number in the browser page that opens. Never type a number someone sent you."
  info "You have $((DEV_SESSION_PAIR_WAIT_S / 60)) minutes."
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
        info "Developer session: this computer is signed in (key ...${DEV_SESSION_FP: -8})"
        return 0
      else
        state="$(printf '%s' "$DEV_HTTP_BODY" | _dev_json_str "$DEV_SESSION_F_STATE")"
        case "$state" in
          "$DEV_SESSION_STATE_STARTED") ;;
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
      warn "Developer session: the cockpit did not confirm the end of this computer's session: its access ends at the session's end or when this computer is removed in the portal (My account → Computers)"
    fi
  fi
  _dev_blob_remove
  _dev_call_unlock
}

# A session for this start. A session stored on this computer (by an earlier start: `./dev.sh stop`
# keeps it; `./dev.sh signout` ends it) is used again within its life, with no sign-in. A stored
# session that is over or refused gives one line, then a new pairing (sign-in and match number).
# No answer at all keeps the stored session and stops the start: try again later.
dev_session_obtain() {
  local rc=0
  if [ -e "$DEV_SESSION_BLOB_FILE" ]; then
    dev_session_token || rc=$?
    case "$rc" in
      0) info "Developer session: your session from an earlier start goes on (no sign-in; it ends $(dx_session_end_text "$DEV_SESSION_EXP"))"
         return 0 ;;
      2) info "$(_dev_stored_over_line "$DEV_SESSION_REFUSAL")" ;;
      3) error "Developer session: the relay's answer for your stored session could not be used, so it is removed. Run ./dev.sh start --developer=$DEV_SESSION_DOOR again to sign in"
         return 1 ;;
      *) error "Developer session: no usable answer from $DEV_SESSION_DOOR for your stored session; it stays on this computer. Try again later, or ./dev.sh signout and start again to sign in"
         return 1 ;;
    esac
  fi
  dev_session_pair || return 1
  # The pairing's answer names no data mode: the first token call does, and only its answer is
  # used (a backend never gets the pairing's answer).
  rc=0
  dev_session_token || rc=$?
  case "$rc" in
    0) return 0 ;;
    2) error "$(_dev_refusal_line "$DEV_SESSION_REFUSAL")" ;;
    3) error "Developer session: the relay's first token answer could not be used. Run ./dev.sh start --developer=$DEV_SESSION_DOOR again to sign in" ;;
    *) error "Developer session: no usable token answer from $DEV_SESSION_DOOR after the sign-in; the session stays on this computer. Run ./dev.sh start --developer=$DEV_SESSION_DOOR again" ;;
  esac
  return 1
}

# The one line before a new pairing, when the stored session cannot be used any more.
_dev_stored_over_line() {
  if [ "$1" = "$DEV_SESSION_CODE_EXPIRED" ]; then
    echo "Developer session ($1): your session from an earlier start has ended: a new sign-in now."
  else
    echo "Developer session ($1): the cockpit refused the session stored on this computer: a new sign-in now."
  fi
}
