# shellcheck shell=bash
# The developer mode's DOOR checks (sourced by dev_session.sh; never run on its own).
#
# No door is committed (#136): the developer names the address of the app in THEIR organisation
# with --developer=<door>. These checks need no session and stop nothing, so a start, a restart
# and a signout run them before anything else. dev_session_door (dev_session.sh) checks the
# door's shape, app and zone.

# A door file of an older template named ONE organisation for every developer. It is never read.
# While it is there the start refuses, so a committed door cannot look as if it were in use.
_dev_no_stale_door_file() {
  [ -e "$DEV_SESSION_STALE_DOOR_FILE" ] || [ -L "$DEV_SESSION_STALE_DOOR_FILE" ] || return 0
  error "DEVELOPER_DOOR_FILE_STALE: ${DEV_SESSION_STALE_DOOR_FILE#"$SCRIPT_DIR/"} is no longer read: delete it (git rm ${DEV_SESSION_STALE_DOOR_FILE#"$SCRIPT_DIR/"}) and name your own door with --developer=<door>; refused, nothing started"
  return 1
}

# The zones of this app on one line ("a, b"), for a message.
_dev_zones_shown() {
  local line out=""
  while IFS= read -r line; do out="${out:+$out, }$line"; done < <(_dev_zones)
  printf '%s\n' "$out"
}

# A start with no door: there is no default and no guess. The refusal shows the shape of the
# address with this app's id and this app's zone; the organisation is the developer's own. With
# two zones or more the list has its own line, so no line to copy holds it.
_dev_door_required() {
  local app zones zone
  app="$(kit_app)" || return 1
  zones="$(_dev_zones_shown)"
  case "$zones" in
    "") error "DEV_DOOR_ZONE_REFUSED: this app lists no developer zone (${DEV_SESSION_ZONES_FILE#"$SCRIPT_DIR/"}, a committed file); refused, nothing started"
        return 1 ;;
    *", "*) zone="<zone>" ;;
    *) zone="$zones" ;;
  esac
  error "DEVELOPER_DOOR_REQUIRED: name the address of $app in YOUR organisation: the address you open this app at in your browser, https://<your-organisation>.$app.$zone; refused, nothing started"
  echo "  Run: ibex login --door https://<your-organisation>.$app.$zone   then: ibex dev start --developer" >&2
  echo "  Or:  ./dev.sh start --developer=<that address>" >&2
  [ "$zone" = "$zones" ] || echo "  <zone> is one of the zones of this app: $zones" >&2
  return 1
}

# The checks of the door argument that need no session and stop nothing: before a start, and
# before the stop of a restart (a refused restart must leave the session that runs).
dev_session_door_given() {
  _dev_no_stale_door_file || return 1
  [ -n "$1" ] || { _dev_door_required; return 1; }
}
