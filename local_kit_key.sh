# shellcheck shell=sh
# Sourced by local_start.sh in dev.sh's REMOTE-PLATFORM mode (dev_platform.sh). The app's runtime
# kit key and runtime env never reach the container's configuration (no environment variable,
# no argument: nothing `docker inspect` shows). After the container starts, dev.sh streams them
# on `docker exec` stdin into AJNA_KIT_DROP (a tmpfs) and then writes a `ready` marker. This waits
# for the marker, makes the key owner-read-only (0400), exports the runtime env's NAME=value lines
# (no shell evaluation of a value), deletes the env file and points AJNA_KIT_KEY_FILE at the key.
# A directory that is not a tmpfs is refused: nothing of the kit is on the container's disk.
# A restarted container has an empty tmpfs: it waits again (./dev.sh start hands them over).

KIT_MOUNTS="${KIT_MOUNTS:-/proc/mounts}"
KIT_DROP_WAIT_S="${KIT_DROP_WAIT_S:-120}"

kit_load_drop() {
  dir="${AJNA_KIT_DROP:-}"
  if [ -z "$dir" ]; then
    echo "AJNA_KIT_DROP is not set" >&2
    return 1
  fi
  if ! awk -v d="$dir" '$2 == d && $3 == "tmpfs" { found = 1 } END { exit !found }' "$KIT_MOUNTS"; then
    echo "$dir is not a tmpfs mount: the kit key and runtime env are never on the container's disk" >&2
    return 1
  fi
  waited=0
  until [ -f "$dir/ready" ]; do
    if [ "$waited" -ge "$KIT_DROP_WAIT_S" ]; then
      echo "No kit key and runtime env after ${KIT_DROP_WAIT_S}s in $dir: run ./dev.sh start (it hands them over)" >&2
      return 1
    fi
    sleep 1
    waited=$((waited + 1))
  done
  if [ ! -s "$dir/runtime.pem" ] || [ ! -s "$dir/runtime.env" ]; then
    echo "The hand-over in $dir is incomplete (runtime.pem and runtime.env must both be there)" >&2
    return 1
  fi
  chmod 0400 "$dir/runtime.pem" || return 1
  while IFS= read -r line || [ -n "$line" ]; do
    [ -n "$line" ] || continue
    case "${line%%=*}" in
      "" | [0-9]* | *[!A-Z0-9_]*) echo "runtime.env has a line that is not NAME=value" >&2; return 1 ;;
    esac
    case "$line" in *=*) ;; *) echo "runtime.env has a line that is not NAME=value" >&2; return 1 ;; esac
    # shellcheck disable=SC2163  # exports NAME=value from the line, without evaluating the value
    export "$line"
  done < "$dir/runtime.env"
  rm -f "$dir/runtime.env" "$dir/ready" || return 1
  # The compose healthcheck's direct /health call needs the origin header, and the secret is not
  # in the container's config: it reads it from this tmpfs file (owner-read-only).
  if [ -n "${AJNA_ORIGIN_VERIFY_SECRET:-}" ]; then
    rm -f "$dir/origin-verify" || return 1
    (umask 077 && printf '%s' "$AJNA_ORIGIN_VERIFY_SECRET" > "$dir/origin-verify") || return 1
    chmod 0400 "$dir/origin-verify" || return 1
  fi
  AJNA_KIT_KEY_FILE="$dir/runtime.pem"
  export AJNA_KIT_KEY_FILE
}
