#!/bin/sh
# The local backend's start (docker-compose.local.yml `command`). Hot reload for the app AND
# the platform libraries:
#   1. install the mounted ajna-cloud-sdk (and ajna-cloud-bricks, when mounted) editable over
#      the image's baked copy, with the version the host's git gives (dev.sh);
#   2. stop when ajna_cloud is not imported from the mount: a baked copy would hide SDK edits;
#   3. run uvicorn --reload, watching src and each mounted package.
# Local only: the Lambda image never runs this file.
set -eu

reload_dirs="--reload-dir /var/task/src"

SETUPTOOLS_SCM_PRETEND_VERSION_FOR_AJNA_CLOUD="${AJNA_SDK_VERSION:-0.0.0+local}" \
  pip install --quiet --no-deps --no-build-isolation -e /ajna-cloud-sdk
reload_dirs="$reload_dirs --reload-dir /ajna-cloud-sdk/ajna_cloud"

if [ -f /ajna-cloud-bricks/pyproject.toml ]; then
  SETUPTOOLS_SCM_PRETEND_VERSION_FOR_AJNA_CLOUD_BRICKS="${AJNA_BRICKS_VERSION:-0.0.0+local}" \
    pip install --quiet --no-deps --no-build-isolation -e /ajna-cloud-bricks
  reload_dirs="$reload_dirs --reload-dir /ajna-cloud-bricks/ajna_cloud_bricks"
fi

python - <<'PY'
import sys

import ajna_cloud

where = ajna_cloud.__file__
print("ajna_cloud from", where, flush=True)
if not where.startswith("/ajna-cloud-sdk/"):
    sys.exit("ajna_cloud is not the mounted SDK: " + where)
PY

# shellcheck disable=SC2086  # reload_dirs is a list of flags
exec python -m uvicorn local_dev:app --host 0.0.0.0 --port 8000 --reload $reload_dirs
