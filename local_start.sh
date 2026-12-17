#!/bin/sh
# The local backend's start (docker-compose.local.yml `command`). Hot reload for the app AND
# the platform libraries:
#   1. install the mounted ajna-cloud-sdk and ajna-cloud-bricks (both required) editable over
#      the image's baked copy, with the version the host's git gives (dev.sh);
#   2. stop when the SDK or the bricks are not imported from the mounts: a baked copy would
#      hide every edit;
#   3. run uvicorn --reload, watching src, the SDK and every brick package; or, with arguments
#      (the one-shot deploy service), run them instead, on the same mounted libraries.
# Local only: the Lambda image never runs this file.
set -eu

reload_dirs="--reload-dir /var/task/src"

# >>> kit CA >>>
# The CA the app trusts for the platform's TLS doors (cockpit, keycloak, the data cell's
# ibexapi[-<region>].<zone>), declared by dev.sh as AJNA_KIT_CA, never guessed from a file:
#   kit           the local kit's own CA (/certs, KIT_CERTS_DIR): required; missing = refused;
#   public-roots  a remote platform with a publicly trusted certificate (AJNA_PLATFORM_TLS=acme):
#                 the image's public roots.
case "${AJNA_KIT_CA:-}" in
  kit)
    if [ ! -s /certs/ca-bundle.pem ]; then
      echo "KIT_CA_BUNDLE_MISSING: /certs/ca-bundle.pem is missing or empty (the kit's CA, KIT_CERTS_DIR): refused" >&2
      exit 1
    fi
    export REQUESTS_CA_BUNDLE=/certs/ca-bundle.pem SSL_CERT_FILE=/certs/ca-bundle.pem ;;
  public-roots) ;;
  *) echo "AJNA_KIT_CA='${AJNA_KIT_CA:-}': must be kit or public-roots (dev.sh sets it): refused" >&2
     exit 1 ;;
esac
# <<< kit CA <<<

# Developer mode (dev.sh dev_session.sh): the developer has no platform checkout, so nothing is
# mounted at /ajna-cloud-sdk and /ajna-cloud-bricks. The app runs the libraries of its image, and
# only src reloads. Every other mode installs the mounted checkouts, as below.
if [ "${AJNA_DEVELOPER_MODE:-}" != "on" ]; then
SETUPTOOLS_SCM_PRETEND_VERSION_FOR_AJNA_CLOUD="${AJNA_SDK_VERSION:-0.0.0+local}" \
  pip install --quiet --no-deps --no-build-isolation -e /ajna-cloud-sdk
# Watch the SDK and EVERY brick package it carries itself (bricks/<name>/ajna_brick_*:
# login-cognito, secrets-ssm, ...).
for pkg in /ajna-cloud-sdk/ajna_cloud /ajna-cloud-sdk/bricks/*/ajna_brick_*; do
  [ -d "$pkg" ] && reload_dirs="$reload_dirs --reload-dir $pkg"
done

# The bricks are REQUIRED: the local adapters (secrets.env, the oidc login, ...) live there, not
# in the SDK core (it has only ssm). A start without them would fall back to AWS adapters.
if [ ! -f /ajna-cloud-bricks/pyproject.toml ]; then
  echo "ajna-cloud-bricks is not mounted at /ajna-cloud-bricks (set AJNA_BRICKS_PATH, or ./dev.sh setup)" >&2
  exit 1
fi
SETUPTOOLS_SCM_PRETEND_VERSION_FOR_AJNA_CLOUD_BRICKS="${AJNA_BRICKS_VERSION:-0.0.0+local}" \
  pip install --quiet --no-deps --no-build-isolation -e /ajna-cloud-bricks
# Watch the bricks' own package and EVERY brick package (bricks/<name>/ajna_brick_*).
for pkg in /ajna-cloud-bricks/ajna_cloud_bricks /ajna-cloud-bricks/bricks/*/ajna_brick_*; do
  [ -d "$pkg" ] && reload_dirs="$reload_dirs --reload-dir $pkg"
done

python - <<'PY'
import sys

import ajna_cloud
import ajna_brick_secrets_env

for module, mount in ((ajna_cloud, "/ajna-cloud-sdk/"),
                      (ajna_brick_secrets_env, "/ajna-cloud-bricks/")):
    where = module.__file__
    print(module.__name__, "from", where, flush=True)
    if not where.startswith(mount):
        sys.exit(f"{module.__name__} is not the mounted checkout: {where}")
PY
fi

# Developer mode: wait for the first session file that dev.sh streams into the tmpfs on docker
# exec stdin, BEFORE the app or any command starts.
if [ "${AJNA_DEVELOPER_MODE:-}" = "on" ]; then
  # The image's SDK must have developer mode with the session's cockpit address (7.3.0), the
  # developer's data branch (8.1.0) and the id token check of the sign-in (ajna_cloud.jwt_verify,
  # 8.3.0; dev_dx.sh DX_DEV_MIN_SDK). 7.2.0 takes COCKPIT_API_URL unchecked; an SDK before 8.1.0
  # does not keep its data calls to the session's branch; one before 8.3.0 refuses every sign-in;
  # older SDKs ignore the setting and read the kit's bricks from .env (an unclear later error).
  if ! python -c "from ajna_cloud.developer_guard import COCKPIT_MISMATCH; import ajna_cloud.dev_branch_files; import ajna_cloud.jwt_verify" 2>/dev/null; then
    echo "DEV_SDK_TOO_OLD: the image's ajna-cloud SDK cannot run the developer mode (data branches and id token checks; needs 8.3.0 or later); the compose's BASE_IMAGE is too old: refused" >&2
    exit 1
  fi
  . /var/task/local_dev_session.sh
  dev_session_wait || exit 1
fi

# Remote-platform mode (dev.sh dev_platform.sh): wait for the kit key and runtime env that dev.sh
# streams into the tmpfs on docker exec stdin, and load them BEFORE the app or any command starts.
if [ -n "${AJNA_KIT_DROP:-}" ]; then
  . /var/task/local_kit_key.sh
  kit_load_drop || exit 1
fi

if [ "$#" -gt 0 ]; then
  exec "$@"
fi
# The reloader must be WatchFiles (event-based). Without the watchfiles package uvicorn falls back,
# silently, to StatReload, which stats every watched .py file every 0.25 s over the macOS bind
# mounts: ~25% of a core per idle backend, enough with a few apps to slow the shared local stack.
# So a missing watchfiles stops the start: the image's `dev` stage installs it (Dockerfile).
if ! python -c "import watchfiles" 2>/dev/null; then
  echo "watchfiles is not installed: build the image's dev stage (the Dockerfile's 'FROM base AS dev' installs watchfiles==1.3.0)" >&2
  exit 1
fi

# --reload-delay 1.5: the reloader's check interval (a change still reloads within 1.5 s).
# shellcheck disable=SC2086  # reload_dirs is a list of flags
exec python -m uvicorn local_dev:app --host 0.0.0.0 --port 8000 --reload --reload-delay 1.5 $reload_dirs
