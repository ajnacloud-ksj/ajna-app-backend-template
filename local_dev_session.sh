# shellcheck shell=sh
# Sourced by local_start.sh in dev.sh's DEVELOPER mode (dev_session.sh). The developer's data
# session token never reaches the container's configuration (no environment variable, no
# argument: nothing `docker inspect` shows). After the container starts, dev.sh streams the
# session on `docker exec` stdin into AJNA_DEV_SESSION_FILE (in a tmpfs), and again every 4
# minutes. This waits for the first one before the app starts. A folder that is not a tmpfs is
# refused: a token is never on the container's disk. A recreated container has an empty tmpfs:
# it waits again (the refresher hands the session over at its next turn, or ./dev.sh start at once).

KIT_MOUNTS="${KIT_MOUNTS:-/proc/mounts}"
DEV_SESSION_WAIT_S="${DEV_SESSION_WAIT_S:-300}"

dev_session_wait() {
  file="${AJNA_DEV_SESSION_FILE:-}"
  if [ -z "$file" ]; then
    echo "AJNA_DEV_SESSION_FILE is not set" >&2
    return 1
  fi
  dir="$(dirname "$file")"
  if ! awk -v d="$dir" '$2 == d && $3 == "tmpfs" { found = 1 } END { exit !found }' "$KIT_MOUNTS"; then
    echo "$dir is not a tmpfs mount: the developer session is never on the container's disk" >&2
    return 1
  fi
  waited=0
  until [ -s "$file" ]; do
    if [ "$waited" -ge "$DEV_SESSION_WAIT_S" ]; then
      echo "No developer session after ${DEV_SESSION_WAIT_S}s in $dir: run ./dev.sh start --developer=<door> (it hands the session over)" >&2
      return 1
    fi
    sleep 1
    waited=$((waited + 1))
  done
}
