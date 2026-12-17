# shellcheck shell=bash
# The DEVELOPER mode of dev.sh, the data branch (sourced by dev_session.sh; never run on its own).
#
# A developer works on cloud dev data only, and by default in their OWN branch of it: one branch
# for each developer, app and organisation, which the cockpit opens at the first token.
#
#   ./dev.sh start --developer=<door>                 your own branch (the default)
#   ./dev.sh start --developer=<door> --shared        the shared dev data, with the developer role
#   ./dev.sh start --developer=<door> --as=<role>     your branch, seen as that role (never above your own)
#   ./dev.sh db-setup                          send the schema to your branch now
#   ./dev.sh reset-db                          empty your own branch; its schema and seed again
#   ./dev.sh roles                             the roles that --as takes
#
# How it works:
#   * THE MODE is in each token request (the relay has no default). The answer must be for that
#     mode, and a branch answer must name a branch of THIS app. It is stored beside the session
#     (one session and one refresher serve every checkout of the app, so they share one mode).
#   * THE SCHEMA. Only the cockpit changes tables in a branch; a person's token has no table
#     rights. At a start in branch mode the SDK's tool (in the backend container) prints the app's
#     table set and its hash. When the hash differs from the one on the branch record, dev.sh
#     sends the table set through the signed relay, and the cockpit applies it. No build runs.
#     The apply is destructive IN THE BRANCH by design: a table with no schema file is dropped,
#     and a removed column or a changed type recreates that table (branch data is test data).
#   * WHAT A BRANCH HAS. Rows, table descriptions and the three file calls. Jobs, notifications,
#     connections, roles, exports and the audit log are refused in a branch (the SDK raises
#     DataAreaViolation): an app screen that needs one of them is for --shared.
#   * THE SEED. A new or reset branch is empty; the app's own seed fills it one time, from the
#     running backend with the branch session. Never under --shared or --as.
#   * NO AWS, NO LOCAL DATABASE. Every call goes to the relay of the deployed dev app.
#
# The names of the relay (paths, fields, codes) are in the contract block of dev_session_lib.sh.

# How often an apply that is not complete is sent again before the start stops.
DEV_BRANCH_APPLY_TRIES="${DEV_BRANCH_APPLY_TRIES:-20}"
# Where the tool finds the app's files in the backend container.
DEV_BRANCH_SCHEMAS_DIR="/var/task/src/schemas"
DEV_BRANCH_CAPS_FILE="capabilities.generated.json"
DEV_BRANCH_CAPS_MOUNT="/run/ajna-branch"
# The tool's answer of this run: the hash, and the request's schema part (the two body fields).
DEV_BRANCH_LOCAL_HASH=""; DEV_BRANCH_FIELDS=""
# 1 when this start found a branch with no schema yet (a new branch).
DEV_BRANCH_WAS_NEW=0

# ── The mode of this computer's session ────────────────────────────────────────────────────────
# Take the mode and the view-as role of a command line: checked here, before any call.
dev_branch_choose() {
  local mode="$1" as_role="${2:-}"
  case "$mode" in
    "$DEV_SESSION_MODE_BRANCH" | "$DEV_SESSION_MODE_SHARED") ;;
    *) error "DEV_MODE_REFUSED: the data mode is $DEV_SESSION_MODE_BRANCH (your own branch) or $DEV_SESSION_MODE_SHARED (--shared), got '$mode'"; return 1 ;;
  esac
  if [ -n "$as_role" ]; then
    if ! [[ "$as_role" =~ $DEV_SESSION_AS_ROLE_RE ]]; then
      error "DEV_AS_ROLE_REFUSED: --as takes a role name (lower case letters, digits, _ and -; see ./dev.sh roles), got '$as_role'"
      return 1
    fi
    if [ "$mode" != "$DEV_SESSION_MODE_BRANCH" ]; then
      error "DEV_AS_ROLE_BRANCH_ONLY: --as=<role> works in your own branch only, never with --shared; refused, nothing started"
      return 1
    fi
  fi
  DEV_SESSION_MODE="$mode"; DEV_SESSION_AS_ROLE="$as_role"
}

# One line: the mode, and the view-as role after one space.
_dev_branch_line() {
  printf '%s%s\n' "$DEV_SESSION_MODE" "${DEV_SESSION_AS_ROLE:+ $DEV_SESSION_AS_ROLE}"
}

# Store the chosen mode beside the session (owner-only, write-then-rename): the refresher and each
# later command read it there.
dev_branch_store() {
  local part="$DEV_SESSION_MODE_FILE.part.$$"
  ( umask 077 && _dev_branch_line > "$part" && mv "$part" "$DEV_SESSION_MODE_FILE" ) \
    || { rm -f "$part"; error "Developer session: could not store the data mode in $DEV_SESSION_DIR"; return 1; }
}

# The stored mode, for a process that knows only the door. No stored mode is an error: a later
# command never guesses which data a running session works on.
dev_branch_load() {
  local text mode as_role
  if [ ! -e "$DEV_SESSION_MODE_FILE" ]; then
    error "DEV_MODE_NOT_STORED: this computer has no stored data mode for $DEV_SESSION_APP in $DEV_SESSION_ORG. Run ./dev.sh start --developer=$DEV_SESSION_DOOR"
    return 1
  fi
  text="$(cat "$DEV_SESSION_MODE_FILE" 2>/dev/null || true)"
  mode="${text%% *}"; as_role=""
  [ "$mode" = "$text" ] || as_role="${text#* }"
  if [[ "$text" == *$'\n'* ]] || { [ "$mode" != "$DEV_SESSION_MODE_BRANCH" ] && [ "$mode" != "$DEV_SESSION_MODE_SHARED" ]; } \
     || { [ "$mode" != "$text" ] && ! [[ "$as_role" =~ $DEV_SESSION_AS_ROLE_RE ]]; } \
     || { [ -n "$as_role" ] && [ "$mode" != "$DEV_SESSION_MODE_BRANCH" ]; }; then
    error "DEV_MODE_FILE_REFUSED: $DEV_SESSION_MODE_FILE is not this script's file; remove it, then ./dev.sh start --developer=$DEV_SESSION_DOOR"
    return 1
  fi
  DEV_SESSION_MODE="$mode"; DEV_SESSION_AS_ROLE="$as_role"
}

# One session and one refresher serve every checkout of this app: a start with another mode is
# refused while another checkout's backend runs (its data would change under it).
# The running backends of this app, organisation and computer in OTHER checkouts (one line).
_dev_branch_others() {
  local all own cid others=""
  all="$(_dev_backends)" || { error "Developer session: could not list the backend containers (docker ps)"; return 1; }
  own="$(_dev_own_backends)" || { error "Developer session: could not list the backend containers (docker ps)"; return 1; }
  for cid in $all; do
    _dev_in "$cid" "$(printf '%s' "$own" | tr '\n' ' ')" || others="$others $cid"
  done
  printf '%s\n' "${others# }"
}

dev_branch_same_as_running() {
  local stored others
  [ -e "$DEV_SESSION_MODE_FILE" ] || return 0
  stored="$(cat "$DEV_SESSION_MODE_FILE" 2>/dev/null || true)"
  [ "$stored" != "$(_dev_branch_line)" ] || return 0
  others="$(_dev_branch_others)" || return 1
  [ -n "$others" ] || return 0
  error "DEV_MODE_DIFFERS: another checkout of $DEV_SESSION_APP runs on this computer with the data mode '$stored', and one session serves both. Run ./dev.sh stop there first, or start here with the same mode; refused, nothing started"
  return 1
}

# The flags that give the stored mode again (./dev.sh restart).
dev_branch_restart_flags() {
  dev_branch_load 2>/dev/null || return 0
  if [ "$DEV_SESSION_MODE" = "$DEV_SESSION_MODE_SHARED" ]; then echo "--shared"
  elif [ -n "$DEV_SESSION_AS_ROLE" ]; then echo "--as=$DEV_SESSION_AS_ROLE"; fi
}

# One line for the developer: which data this start works on.
dev_branch_summary() {
  if [ "$DEV_SESSION_MODE" = "$DEV_SESSION_MODE_SHARED" ]; then
    echo "Data: the SHARED dev data of $DEV_SESSION_ORG (developer role; no table changes from here)"
  elif [ -n "$DEV_SESSION_AS_ROLE" ]; then
    echo "Data: your own branch $DEV_SESSION_AREA, seen as the role $DEV_SESSION_AS_ROLE"
  else
    echo "Data: your own branch $DEV_SESSION_AREA (only you work in it)"
  fi
}

# ── The schema ─────────────────────────────────────────────────────────────────────────────────
# The SDK's tool, in the backend container of this checkout, on the app's own files. It needs no
# network and no session. The image is built first: the tool is the SDK's of THIS app's image.
_dev_branch_tool() {
  local caps="$SCRIPT_DIR/$DEV_BRANCH_CAPS_FILE"
  local -a mount=() args=(--schemas-dir "$DEV_BRANCH_SCHEMAS_DIR")
  if [ -f "$caps" ]; then
    mount=(-v "$caps:$DEV_BRANCH_CAPS_MOUNT/$DEV_BRANCH_CAPS_FILE:ro")
    args+=(--capabilities "$DEV_BRANCH_CAPS_MOUNT/$DEV_BRANCH_CAPS_FILE")
  fi
  # The seed marker table is part of the set when the app has a seed (src/seed.py).
  [ ! -f "$SCRIPT_DIR/src/seed.py" ] || args+=(--seed)
  dev_session_dc build backend >&2 || return 1
  dev_session_dc run --rm --no-deps -T --entrypoint python ${mount[@]+"${mount[@]}"} backend \
    -m "$DEV_SESSION_FILES_MODULE" "${args[@]}"
}

# Run the tool and take its ONE line apart. The line is the SDK's, with sorted keys: the
# capabilities (an object or null), then the hash, then the table set (the contract block).
# Sets DEV_BRANCH_LOCAL_HASH and DEV_BRANCH_FIELDS (the request's two fields, with the tool's own
# text of each value, unchanged). The hash marker must be in the line exactly one time.
dev_branch_files() {
  local line marker marker_re head caps schemas n
  DEV_BRANCH_LOCAL_HASH=""; DEV_BRANCH_FIELDS=""
  if ! line="$(_dev_branch_tool)"; then
    error "DEV_SCHEMA_FILES_FAILED: the SDK's tool ($DEV_SESSION_FILES_MODULE, in the backend container) did not give the app's table set; its own line is above. The app's base image needs the SDK with developer branches (BASE_IMAGE in docker-compose.local.yml); refused, nothing started"
    return 1
  fi
  marker_re=", \"$DEV_SESSION_F_SCHEMA_HASH\": \"[0-9a-f]{64}\", \"$DEV_SESSION_F_SCHEMAS\": \{"
  n="$(printf '%s\n' "$line" | grep -o -E "$marker_re" | wc -l | tr -d ' ')"
  head="{\"$DEV_SESSION_F_CAPABILITIES\": "
  if [[ "$line" == *$'\n'* ]] || [ "$n" != "1" ] || [ "${line:0:${#head}}" != "$head" ] || [ "${line: -1}" != "}" ]; then
    error "DEV_SCHEMA_FILES_REFUSED: the SDK's tool ($DEV_SESSION_FILES_MODULE) did not print its one JSON line ($DEV_SESSION_F_CAPABILITIES, $DEV_SESSION_F_SCHEMA_HASH, $DEV_SESSION_F_SCHEMAS); nothing sent"
    return 1
  fi
  marker="$(printf '%s\n' "$line" | grep -o -E "$marker_re")"
  # awk cuts the line at the marker (a shell pattern on a line of this size takes minutes).
  caps="$(printf '%s\n' "$line" | awk -v m="$marker" '{ print substr($0, 1, index($0, m) - 1) }')"
  schemas="$(printf '%s\n' "$line" | awk -v m="$marker" '{ print substr($0, index($0, m) + length(m)) }')"
  caps="${caps#"$head"}"
  schemas="{${schemas%\}}"
  DEV_BRANCH_LOCAL_HASH="$(printf '%s' "$marker" | _dev_json_str "$DEV_SESSION_F_SCHEMA_HASH")"
  case "$caps" in
    null) DEV_BRANCH_FIELDS="\"$DEV_SESSION_F_SCHEMAS\":$schemas" ;;   # no capabilities file: the key is left out
    "{"*"}") DEV_BRANCH_FIELDS="\"$DEV_SESSION_F_SCHEMAS\":$schemas,\"$DEV_SESSION_F_CAPABILITIES\":$caps" ;;
    *) error "DEV_SCHEMA_FILES_REFUSED: the SDK's tool ($DEV_SESSION_FILES_MODULE) printed a $DEV_SESSION_F_CAPABILITIES value that is not an object or null; nothing sent"
       DEV_BRANCH_LOCAL_HASH=""; return 1 ;;
  esac
}

# A value of an answer, for the terminal: letters, digits, spaces and plain punctuation only. A
# control byte of an answer (an escape sequence) never reaches the terminal.
_dev_shown() {
  LC_ALL=C tr -cd 'A-Za-z0-9 _.,:;/()<>=+@#%!?*\047-'
}

# The lines of an apply answer for the developer: each table change, the role menu's state, and
# the columns the cockpit could not compare.
_dev_branch_report() {
  local body="$1" list piece table action columns reason menu help
  list="$(printf '%s' "$body" | sed -n -E 's/.*"'"$DEV_SESSION_F_CHANGES"'"[[:space:]]*:[[:space:]]*\[([^]]*)\].*/\1/p')"
  while IFS= read -r piece; do
    table="$(printf '%s' "$piece" | _dev_json_str "$DEV_SESSION_F_TABLE" | _dev_shown)"
    [ -n "$table" ] || continue
    action="$(printf '%s' "$piece" | _dev_json_str "$DEV_SESSION_F_ACTION" | _dev_shown)"
    columns="$(printf '%s' "$piece" | _dev_json_str "$DEV_SESSION_F_COLUMNS" | _dev_shown)"
    reason="$(printf '%s' "$piece" | _dev_json_str "$DEV_SESSION_F_REASON" | _dev_shown)"
    info "  $table: $action${columns:+ ($columns)}${reason:+ $reason}"
  done < <(printf '%s\n' "$list" | tr '}' '\n')
  menu="$(printf '%s' "$body" | _dev_json_str "$DEV_SESSION_F_MENU" | _dev_shown)"
  [ -z "$menu" ] || info "  role menu: $menu"
  list="$(printf '%s' "$body" | sed -n -E 's/.*"'"$DEV_SESSION_F_UNCHECKED"'"[[:space:]]*:[[:space:]]*\[([^]]*)\].*/\1/p')"
  [ -n "${list//[[:space:]]/}" ] || return 0
  warn "DEV_SCHEMA_UNCHECKED_TYPES: the cockpit does not compare these columns (list, struct and decimal types), so a change of their type is not applied:"
  while IFS= read -r piece; do
    table="$(printf '%s' "$piece" | _dev_json_str "$DEV_SESSION_F_TABLE" | _dev_shown)"
    [ -n "$table" ] || continue
    warn "  $table: $(printf '%s' "$piece" | _dev_json_str "$DEV_SESSION_F_COLUMNS" | _dev_shown)"
  done < <(printf '%s\n' "$list" | tr '}' '\n')
  help="$(printf '%s' "$body" | _dev_json_str "$DEV_SESSION_F_HELP" | _dev_shown)"
  [ -z "$help" ] || warn "  $help"
}

# One apply call with the stored blob (the blob is not rotated; the call lock keeps the refresher
# from changing it in between). Returns 0 with DEV_HTTP_BODY, 1 for no answer, 2 for a refusal.
_dev_branch_apply_once() {
  local blob rc=0
  _dev_call_lock || return 1
  if ! blob="$(_dev_blob_read)"; then
    _dev_call_unlock
    DEV_HTTP_STATUS=""; DEV_HTTP_BODY="{\"$DEV_SESSION_F_CODE\":\"$DEV_SESSION_CODE_EXPIRED\"}"
    return 2
  fi
  if ! _dev_post "$DEV_SESSION_PATH_SCHEMA_APPLY" "{\"$DEV_SESSION_F_BLOB\":\"$blob\",$DEV_BRANCH_FIELDS}" "$DEV_SESSION_SCHEMA_BODY_MAX"; then
    rc=1
  elif [ "$DEV_HTTP_STATUS" != "200" ]; then
    rc=2
  fi
  _dev_call_unlock
  return "$rc"
}

# Send the table set until the cockpit says that it is complete. Sets DEV_SESSION_SERVER_HASH.
dev_branch_apply() {
  local tries=0 rc code complete area hash swap size
  # The body is the two fields, the blob and its key: over the route's limit, nothing is sent.
  size=$(( $(printf '%s' "$DEV_BRANCH_FIELDS" | wc -c | tr -d ' ') + DEV_SESSION_SEALED_MAX + 16 ))
  if [ "$size" -gt "$DEV_SESSION_SCHEMA_BODY_MAX" ]; then
    error "DEV_REQUEST_TOO_LARGE: the app's schema and capability files make a request of about $size bytes, over the relay's limit for this route ($DEV_SESSION_SCHEMA_BODY_MAX); not sent"
    return 1
  fi
  info "Developer session: the schema of your branch $DEV_SESSION_AREA changes now (the cockpit applies src/schemas; no build)"
  while [ "$tries" -lt "$DEV_BRANCH_APPLY_TRIES" ]; do
    tries=$((tries + 1)); rc=0
    _dev_branch_apply_once || rc=$?
    if [ "$rc" = "1" ]; then
      sleep "$DEV_SESSION_RETRY_S"
      continue
    fi
    if [ "$rc" = "2" ]; then
      code="$(_dev_code)"
      if _dev_in "$code" "$DEV_SESSION_CODES_APPLY_AGAIN $DEV_SESSION_CODES_RATE"; then
        sleep "$(_dev_wait_after_limit)"
        continue
      fi
      error "$(_dev_refusal_line "$code")"
      return 1
    fi
    complete="$(printf '%s' "$DEV_HTTP_BODY" | _dev_json_bool "$DEV_SESSION_F_COMPLETE")"
    swap="$(printf '%s' "$DEV_HTTP_BODY" | _dev_json_bool "$DEV_SESSION_F_SWAP_AGAIN")"
    # shellcheck disable=SC2153  # the field's name (dev_session_lib.sh), not DEV_SESSION_AREA
    area="$(printf '%s' "$DEV_HTTP_BODY" | _dev_json_str "$DEV_SESSION_F_AREA")"
    hash="$(printf '%s' "$DEV_HTTP_BODY" | _dev_json_str "$DEV_SESSION_F_SCHEMA_HASH")"
    if [ -z "$complete" ] || [ -z "$swap" ] || [ "$area" != "$DEV_SESSION_AREA" ] || ! [[ "$hash" =~ ^([0-9a-f]{64})?$ ]] \
       || { [ "$complete" = "true" ] && [ -z "$hash" ]; }; then
      error "DEV_ANSWER_MALFORMED: the relay's schema answer is not for your branch $DEV_SESSION_AREA, or does not say whether it is complete, whether a new token is needed, and its hash; the start stops"
      return 1
    fi
    _dev_branch_report "$DEV_HTTP_BODY"
    if [ "$complete" != "true" ]; then sleep "$DEV_SESSION_RETRY_S"; continue; fi
    DEV_SESSION_SERVER_HASH="$hash"
    if [ "$hash" != "$DEV_BRANCH_LOCAL_HASH" ]; then
      warn "DEV_SCHEMA_HASH_DIFFERS: the cockpit's schema hash is not the hash of the SDK in this app's image, so each start sends the schema again. The app's base image and the cockpit must be of the same release: tell the platform operator"
    fi
    info "Developer session: the schema of your branch is applied"
    [ "$swap" = "true" ] || return 0
    # The branch's tables changed what the token must reach: a new token, for the same mode.
    rc=0
    dev_session_token || rc=$?
    [ "$rc" = "0" ] && return 0
    [ -z "$DEV_SESSION_REFUSAL" ] || [ "$rc" != "2" ] || error "$(_dev_refusal_line "$DEV_SESSION_REFUSAL")"
    error "Developer session: no new token after the schema change. Run ./dev.sh start --developer=$DEV_SESSION_DOOR again"
    return 1
  done
  error "DEV_SCHEMA_APPLY_NOT_COMPLETE: the cockpit did not finish the schema of your branch in $DEV_BRANCH_APPLY_TRIES tries. Run ./dev.sh db-setup; if it stays, tell the platform operator"
  return 1
}

# The schema step of a start (and, with `force`, of ./dev.sh db-setup): nothing in shared mode;
# in branch mode the tool, then an apply only when the hash differs.
dev_branch_sync() {
  local force="${1:-}" others
  if [ "$DEV_SESSION_MODE" != "$DEV_SESSION_MODE_BRANCH" ]; then
    [ -z "$force" ] && return 0
    error "DEV_DB_SETUP_BRANCH_ONLY: this session works on the shared dev data, and its tables change only with a deploy. For your own branch: ./dev.sh restart, without --shared"
    return 1
  fi
  DEV_BRANCH_WAS_NEW=0
  [ -n "$DEV_SESSION_SERVER_HASH" ] || DEV_BRANCH_WAS_NEW=1
  dev_branch_files || return 1
  if [ -z "$force" ] && [ "$DEV_BRANCH_LOCAL_HASH" = "$DEV_SESSION_SERVER_HASH" ]; then
    info "Developer session: the schema of your branch is up to date"
    return 0
  fi
  # Every checkout of this app works in the SAME branch, and an apply drops and recreates tables:
  # a start never changes the schema under another checkout's running backend. db-setup can.
  if [ -z "$force" ]; then
    others="$(_dev_branch_others)" || return 1
    if [ -n "$others" ]; then
      error "DEV_SCHEMA_OTHER_CHECKOUT: src/schemas of this checkout differ from your branch, and another checkout of $DEV_SESSION_APP runs on the same branch (an apply can drop its tables). Run ./dev.sh stop there first; or, to change the branch under it on purpose: ./dev.sh db-setup here after this start. Refused, nothing changed"
      return 1
    fi
  fi
  dev_branch_apply
}

# ── The seed of a new branch ───────────────────────────────────────────────────────────────────
# The SDK's seed step in this checkout's running backend (it holds the branch session). stdout is
# the step's one line; its error lines go to the file $1.
_dev_branch_seed_tool() {
  local cids cid
  cids="$(_dev_own_backends)" && cid="${cids%%$'\n'*}" && [ -n "$cid" ] \
    || { echo "no running backend container of this checkout" > "$1"; return 1; }
  docker exec -i "$cid" python -m "$DEV_SESSION_SEED_MODULE" --handler "$DEV_SESSION_SEED_HANDLER" 2> "$1" < /dev/null
}

# A new branch is empty: the app's own seed fills it, one time, with the developer's branch
# session (rows only). Never on the shared dev data, and never under --as (a narrowed token is not
# the seed's). A failed seed stops the start with the app's error; the next start tries again.
dev_branch_seed() {
  local errors out rc=0 state
  [ "$DEV_SESSION_MODE" = "$DEV_SESSION_MODE_BRANCH" ] || return 0
  if [ -n "$DEV_SESSION_AS_ROLE" ]; then
    [ "$DEV_BRANCH_WAS_NEW" != "1" ] \
      || info "Developer session: your branch is new and has no seed rows yet: start one time without --as (./dev.sh restart is not enough: ./dev.sh stop, then ./dev.sh start --developer=<door>)"
    return 0
  fi
  errors="$SCRIPT_DIR/.local/dev-session.seed.err"
  # Owner-only before the step writes to it: the step's error lines are the app's and the SDK's.
  ( umask 077 && mkdir -p "$SCRIPT_DIR/.local" && rm -f "$errors" && : > "$errors" ) \
    || { error "Developer session: could not make $errors"; return 1; }
  out="$(_dev_branch_seed_tool "$errors")" || rc=$?
  if [ "$rc" != "0" ]; then
    if grep -F "No module named" "$errors" 2>/dev/null | grep -F "$DEV_SESSION_SEED_MODULE" >/dev/null; then
      rm -f "$errors"
      warn "DEV_BRANCH_SEED_NOT_AVAILABLE: your branch is NOT seeded: the SDK in this app's image has no seed step for developer branches ($DEV_SESSION_SEED_MODULE). Its tables exist and are empty until the app's base image has that SDK"
      return 0
    fi
    error "DEV_BRANCH_SEED_FAILED: the app's seed did not finish in your branch (exit $rc); its last lines:"
    tail -n 20 "$errors" 2>/dev/null | LC_ALL=C tr -cd '[:print:]\n' >&2 || true
    rm -f "$errors"
    error "  Correct the seed (src/seed.py), then ./dev.sh restart: the next start runs it again. The backend runs, on a branch with no seed rows"
    return 1
  fi
  rm -f "$errors"
  state="$(printf '%s' "$out" | _dev_json_str "$DEV_SESSION_F_SEED")"
  case "$state" in
    "$DEV_SESSION_SEED_RAN") info "Developer session: your branch has the app's seed rows now" ;;
    "$DEV_SESSION_SEED_CURRENT" | "$DEV_SESSION_SEED_NONE") ;;
    *) error "DEV_BRANCH_SEED_FAILED: the SDK's seed step ($DEV_SESSION_SEED_MODULE) did not say what it did; the branch may have no seed rows"
       return 1 ;;
  esac
}

# The seed step of a start: a new token to the backend first (only when the seed will run).
dev_branch_seed_at_start() {
  if [ "$DEV_SESSION_MODE" = "$DEV_SESSION_MODE_BRANCH" ] && [ -z "$DEV_SESSION_AS_ROLE" ]; then
    if dev_session_token; then dev_session_deliver || true
    else warn "Developer session: no new token before the seed step; it runs with the start's token"; fi
  fi
  dev_branch_seed
}

# ./dev.sh db-setup in the developer mode: send the schema now, then hand a new token to the
# running backends when the cockpit asked for one.
dev_branch_db_setup() {
  local before
  _dev_no_trace || return 1
  _dev_resume || return 1
  dev_session_key || return 1
  dev_branch_load || return 1
  # The branch's name comes from the cockpit only: one token call gives it (and a new token).
  dev_session_token || { [ -z "$DEV_SESSION_REFUSAL" ] || error "$(_dev_refusal_line "$DEV_SESSION_REFUSAL")"; error "Developer session: no token answer from $DEV_SESSION_DOOR, so nothing was sent"; return 1; }
  before="$DEV_SESSION_ANSWER"
  dev_branch_sync force || { dev_session_deliver || true; return 1; }
  [ "$before" = "$DEV_SESSION_ANSWER" ] || info "Developer session: the running backend gets the new token"
  dev_session_deliver || warn "Developer session: the new token could not be handed over (the refresher retries)"
}

# One signed call with the stored blob only, which the route does not rotate (the call lock keeps
# the refresher from changing the blob in between). $1: the path. Returns 0 with DEV_HTTP_BODY,
# 1 for no answer, 2 for a refusal.
_dev_branch_call() {
  local blob rc=0
  _dev_call_lock || return 1
  if ! blob="$(_dev_blob_read)"; then
    _dev_call_unlock
    DEV_HTTP_STATUS=""; DEV_HTTP_BODY="{\"$DEV_SESSION_F_CODE\":\"$DEV_SESSION_CODE_EXPIRED\"}"
    return 2
  fi
  if ! _dev_post "$1" "{\"$DEV_SESSION_F_BLOB\":\"$blob\"}"; then rc=1
  elif [ "$DEV_HTTP_STATUS" != "200" ]; then rc=2; fi
  _dev_call_unlock
  return "$rc"
}

# ./dev.sh reset-db in the developer mode: empty the developer's OWN branch at the cockpit (its
# tables, counters, files and seed marker), then the start's own steps again: a token, the
# schema, the new session to the running backend, the seed. Never the shared dev data.
# It asks first; --yes is the answer of a script. The default is No.
dev_branch_reset() {
  local tries=0 rc code complete area yes=0 typed=""
  case "${1:-}" in
    "") ;;
    --yes) yes=1 ;;
    *) error "reset-db in the developer mode takes only --yes (got '$1'); nothing changed"; return 1 ;;
  esac
  _dev_no_trace || return 1
  _dev_resume || return 1
  dev_session_key || return 1
  dev_branch_load || return 1
  if [ "$DEV_SESSION_MODE" != "$DEV_SESSION_MODE_BRANCH" ]; then
    error "DEV_RESET_BRANCH_ONLY: reset-db resets your own branch only, and this session works on the shared dev data (the organisation's owner resets that); refused, nothing changed"
    return 1
  fi
  # The branch's name comes from the cockpit only: one token call gives it, for the question.
  rc=0
  dev_session_token || rc=$?
  if [ "$rc" != "0" ]; then
    [ -z "$DEV_SESSION_REFUSAL" ] || [ "$rc" != "2" ] || error "$(_dev_refusal_line "$DEV_SESSION_REFUSAL")"
    error "Developer session: no token answer from $DEV_SESSION_DOOR, so nothing was changed"
    return 1
  fi
  dev_session_deliver || warn "Developer session: the new token could not be handed over (the refresher retries)"
  if [ "$yes" != "1" ]; then
    printf 'Delete all data in your branch %s of %s? [y/N] ' "$DEV_SESSION_AREA" "$DEV_SESSION_APP"
    IFS= read -r typed || typed=""
    case "$typed" in
      y | Y | yes) ;;
      *) error "DEV_RESET_NOT_CONFIRMED: nothing was changed (the answer was not y). A script answers with: ./dev.sh reset-db --yes"; return 1 ;;
    esac
  fi
  info "Developer session: your branch $DEV_SESSION_AREA is emptied now (its tables, files and seed rows)"
  while :; do
    if [ "$tries" -ge "$DEV_BRANCH_APPLY_TRIES" ]; then
      error "DEV_RESET_NOT_COMPLETE: the cockpit did not finish the reset of your branch in $DEV_BRANCH_APPLY_TRIES tries. Run ./dev.sh reset-db again; if it stays, tell the platform operator"
      return 1
    fi
    tries=$((tries + 1)); rc=0
    _dev_branch_call "$DEV_SESSION_PATH_RESET" || rc=$?
    if [ "$rc" = "1" ]; then sleep "$DEV_SESSION_RETRY_S"; continue; fi
    if [ "$rc" = "2" ]; then
      code="$(_dev_code)"
      if [ "$code" = "$DEV_SESSION_CODE_BRANCH_UNKNOWN" ]; then
        info "Developer session: you have no branch yet, so there is nothing to reset (./dev.sh start --developer=<door> opens it)"
        return 0
      fi
      if _dev_in "$code" "$DEV_SESSION_CODES_APPLY_AGAIN $DEV_SESSION_CODES_RATE"; then sleep "$(_dev_wait_after_limit)"; continue; fi
      error "$(_dev_refusal_line "$code")"
      return 1
    fi
    complete="$(printf '%s' "$DEV_HTTP_BODY" | _dev_json_bool "$DEV_SESSION_F_COMPLETE")"
    area="$(printf '%s' "$DEV_HTTP_BODY" | _dev_json_str "$DEV_SESSION_F_AREA")"
    if [ -z "$complete" ] || ! [[ "$area" =~ ^"${DEV_SESSION_SCOPE##*:}$DEV_SESSION_AREA_INFIX"[0-9a-f]{8}$ ]] \
       || { [ -n "$DEV_SESSION_AREA" ] && [ "$area" != "$DEV_SESSION_AREA" ]; }; then
      error "DEV_ANSWER_MALFORMED: the relay's reset answer does not name your branch of $DEV_SESSION_APP and whether it is complete; stopped"
      return 1
    fi
    [ "$complete" = "true" ] && break
    sleep "$DEV_SESSION_RETRY_S"
  done
  info "Developer session: your branch $area is empty"
  # The start's own steps, in its order: the token names the (now empty) branch, the cockpit
  # applies the schema, the running backend gets the session, the seed fills the branch.
  rc=0
  dev_session_token || rc=$?
  if [ "$rc" != "0" ]; then
    [ -z "$DEV_SESSION_REFUSAL" ] || [ "$rc" != "2" ] || error "$(_dev_refusal_line "$DEV_SESSION_REFUSAL")"
    error "Developer session: the branch is empty, and no token answer came for the next step. Run ./dev.sh restart: it applies the schema and the seed"
    return 1
  fi
  if [ "$area" != "$DEV_SESSION_AREA" ]; then
    error "DEV_ANSWER_MALFORMED: the reset named the branch $area and the token names $DEV_SESSION_AREA; stopped. Run ./dev.sh restart"
    return 1
  fi
  dev_branch_sync force || { error "  The branch is empty. Run ./dev.sh restart: it applies the schema and the seed"; return 1; }
  DEV_BRANCH_WAS_NEW=1
  dev_session_deliver || warn "Developer session: the new session could not be handed over (the refresher retries)"
  dev_branch_seed || return 1
  info "Developer session: the reset is done. If the app keeps data in memory: ./dev.sh restart backend"
}

# ./dev.sh doctor --developer: the SDK in this checkout's backend image has the two branch tools.
# A real import in the image, with no network. An image that is not built yet is a WARN (the
# first start builds it, and the start itself names an SDK that is too old).
dev_branch_doctor() {
  local app image
  app="$(kit_app 2>/dev/null)" && [ -n "$app" ] \
    || { _dx_check WARN branch "the app's id is not set, so the backend image is not checked"; return 0; }
  image="$app$DEV_SESSION_PROJECT_INFIX$(printf '%s' "$SCRIPT_DIR" | _sha256 | cut -c1-8)-backend"
  if ! docker image inspect "$image" >/dev/null 2>&1; then
    _dx_check WARN branch "the backend image is not built yet: the first ./dev.sh start --developer=<door> builds it and checks its SDK"
    return 0
  fi
  if docker run --rm --network none --entrypoint python "$image" -c "import $DEV_SESSION_FILES_MODULE, $DEV_SESSION_SEED_MODULE" >/dev/null 2>&1; then
    _dx_check ok branch "the SDK in the backend image has the developer branch tools"
  else
    _dx_check FAIL branch "the SDK in the backend image has no developer branch tools ($DEV_SESSION_FILES_MODULE, $DEV_SESSION_SEED_MODULE): update BASE_IMAGE in docker-compose.local.yml, then ./dev.sh build backend (the shared dev data works without them: --shared)"
  fi
}

# ./dev.sh roles: the starter roles of the app's own capabilities file (the committed, generated
# file: 2-space JSON with sorted keys). The data service is the judge of --as; this is the menu.
dev_branch_roles() {
  local file="$SCRIPT_DIR/$DEV_BRANCH_CAPS_FILE" rows
  if [ ! -f "$file" ]; then
    error "DEV_ROLES_FILE_MISSING: $DEV_BRANCH_CAPS_FILE is not in this checkout (the capability menu check writes it); no roles to list"
    return 1
  fi
  rows="$(awk '
    /^  "starter_roles": \[/ { on = 1; next }
    on && /^  \]/ { on = 0 }
    on && /^    \{/ { name = ""; base = "" }
    on && /^      "name": "/ { name = $0; sub(/^      "name": "/, "", name); sub(/",?$/, "", name) }
    on && /^      "base": "/ { base = $0; sub(/^      "base": "/, "", base); sub(/",?$/, "", base) }
    on && /^    \}/ { if (name != "") printf "  %-32s %s\n", name, base }
  ' "$file")"
  if [ -z "$rows" ]; then
    error "DEV_ROLES_NONE: $DEV_BRANCH_CAPS_FILE names no starter role (starter_roles), so --as has nothing to take"
    return 1
  fi
  echo "Roles of this app (from $DEV_BRANCH_CAPS_FILE): the name, then the base role"
  printf '%s\n' "$rows"
  echo ""
  echo "  See your branch as one of them: ./dev.sh start --developer=<door> --as=$(printf '%s\n' "$rows" | awk 'NR == 1 { print $1 }')"
  echo "  A role works in your own branch only, and never gives more than your own rights."
}
