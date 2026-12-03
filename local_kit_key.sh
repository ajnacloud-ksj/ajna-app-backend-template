# shellcheck shell=sh
# Sourced by local_start.sh in dev.sh's REMOTE-PLATFORM mode (dev_platform.sh): the app's runtime
# kit key arrives as AJNA_KIT_RUNTIME_KEY_PEM (read from the platform machine over ssh, never a
# file on the developer's machine). This writes it to a tmpfs file, owner-read-only (0400), points
# AJNA_KIT_KEY_FILE there and UNSETS the variable, so the app process never has the key in its
# environment. A directory that is not a tmpfs is refused: the key is never written to the
# container's disk layer.
# Known limit: the value stays in the container's config (`docker inspect`) while the container
# exists.

KIT_KEY_DIR="${KIT_KEY_DIR:-/run/ajna-kit}"
KIT_MOUNTS="${KIT_MOUNTS:-/proc/mounts}"

kit_key_from_env() {
  if [ -z "${AJNA_KIT_RUNTIME_KEY_PEM:-}" ]; then
    echo "AJNA_KIT_RUNTIME_KEY_PEM is empty: no kit key to write" >&2
    return 1
  fi
  if ! awk -v d="$KIT_KEY_DIR" '$2 == d && $3 == "tmpfs" { found = 1 } END { exit !found }' "$KIT_MOUNTS"; then
    echo "$KIT_KEY_DIR is not a tmpfs mount: the kit key is never written to the container's disk" >&2
    return 1
  fi
  rm -f "$KIT_KEY_DIR/runtime.pem" || return 1
  (umask 077 && printf '%s\n' "$AJNA_KIT_RUNTIME_KEY_PEM" > "$KIT_KEY_DIR/runtime.pem") || return 1
  chmod 0400 "$KIT_KEY_DIR/runtime.pem" || return 1
  unset AJNA_KIT_RUNTIME_KEY_PEM
  AJNA_KIT_KEY_FILE="$KIT_KEY_DIR/runtime.pem"
  export AJNA_KIT_KEY_FILE
}
