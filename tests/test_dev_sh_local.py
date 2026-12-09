"""The local stack that ./dev.sh starts: no AWS, kit tokens, live libraries, current code, and a
pull that never touches work it does not own.

The real dev.sh functions are extracted and run in bash, against throwaway git repositories,
where behaviour matters; the compose and local_start.sh are checked as text.
"""
import re
import json
import os
import secrets
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.no_sdk

ROOT = Path(__file__).resolve().parent.parent
DEV_SH = ROOT / "dev.sh"
COMPOSE = ROOT / "docker-compose.local.yml"
LOCAL_START = ROOT / "local_start.sh"
BASH = shutil.which("bash") or ""

#: The kit's names for a cell-1 app "acme" in instance "main", as kit_instance.py prints them
#: (bricks #319): the one stub every dev.sh harness loads instead of the real kit_names.
KIT_STUB = ("kit_names() { KIT_NAMES_LOADED=1; KIT_INSTANCE=main; KIT_APP=acme; KIT_ZONE=main.kit.test; "
            "KIT_DOOR_ZONE=kit.test; KIT_CERTS_DIR=${KIT_CERTS_DIR:-/nonexistent-kit-certs}; "
            "KIT_STATE_DIR=${KIT_STATE_DIR:-/nonexistent-kit-state}; KIT_APP_PROJECT=acme-main; KIT_APP_NETWORK=acme-main_default; "
            "KIT_APP_PORT_BACKEND=8000; KIT_APP_PORT_UI=5173; PORT_BACKEND=8000; PORT_UI=5173; "
            "KIT_APP_CELL=local-1; KIT_APP_CELL_ID=local:dev:local-1; KIT_APP_CELL_N=1; "
            "KIT_APP_CELL_PROJECT=ibex-db-local; KIT_APP_CELL_CONTAINER_PREFIX=ibex-local-; "
            "KIT_PORT_CELL1_S3=9005; KIT_PORT_CELL1_CONSOLE=9006; KIT_PORT_RUNNER=8700; "
            "KIT_APP_DATA_URL=https://ibexapi.kit.test; IBEX_DATA_URL=https://ibexapi.kit.test; "
            "IBEX_DATA_HOST=ibexapi.kit.test; IBEX_CELL_LOCAL_URL=http://127.0.0.1:9100; IBEX_ADMIN_API_URL=http://host.docker.internal:9100; "
            "KIT_APP_ADMIN_KEY_IN_KIT_LOCAL=/ajna-local/ibex_admin_key; }")

GIT = shutil.which("git") or ""

needs_bash_git = pytest.mark.skipif(not BASH or not GIT, reason="needs bash and git")


def _function(name: str) -> str:
    text = DEV_SH.read_text(encoding="utf-8")
    match = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", text, re.M | re.S)
    assert match, f"dev.sh defines no {name}"
    return match.group(0)


def _bash(script: str, env=None):
    return subprocess.run([str(BASH), "-c", script], capture_output=True, text=True, timeout=60,
                          env=env)


def _git(*args, cwd):
    subprocess.run([GIT, *args], cwd=cwd, check=True, capture_output=True,
                   env={"PATH": "/usr/bin:/bin:/usr/local/bin", "HOME": str(cwd),
                        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.test",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.test"})


def _origin_and_clone(tmp_path: Path, branch: str = "main"):
    """A bare origin with one commit on ``branch``, and a clone of it."""
    origin = tmp_path / "origin.git"
    seed = tmp_path / "seed"
    seed.mkdir()
    _git("init", "-q", "-b", branch, cwd=seed)
    (seed / "f.txt").write_text("1\n")
    _git("add", ".", cwd=seed)
    _git("commit", "-q", "-m", "one", cwd=seed)
    _git("clone", "-q", "--bare", str(seed), str(origin), cwd=tmp_path)
    clone = tmp_path / "clone"
    _git("clone", "-q", str(origin), str(clone), cwd=tmp_path)
    return origin, seed, clone


def _advance_origin(tmp_path: Path, seed: Path, origin: Path, branch: str = "main"):
    (seed / "f.txt").write_text("2\n")
    _git("commit", "-q", "-am", "two", cwd=seed)
    _git("push", "-q", str(origin), branch, cwd=seed)


STUBS = "\n".join([
    "set -euo pipefail",
    'info() { echo "INFO $*"; }', 'warn() { echo "WARN $*"; }', 'error() { echo "ERROR $*"; }',
])


# ── pull: fast-forward only, never stash, never switch ─────────────────────────────────────

def _pull(clone: Path, branch: str = "main"):
    script = "\n".join([STUBS, "_PULL_FAILED=0", _function("pull_repo"),
                        f'pull_repo "{clone}" {branch}', 'echo "FAILED=$_PULL_FAILED"'])
    return _bash(script)


@needs_bash_git
def test_pull_fast_forwards_a_clean_clone(tmp_path):
    origin, seed, clone = _origin_and_clone(tmp_path)
    _advance_origin(tmp_path, seed, origin)
    out = _pull(clone)
    assert "FAILED=0" in out.stdout, out.stdout + out.stderr
    assert (clone / "f.txt").read_text() == "2\n"


@needs_bash_git
def test_pull_leaves_local_changes_alone_and_never_stashes(tmp_path):
    origin, seed, clone = _origin_and_clone(tmp_path)
    _advance_origin(tmp_path, seed, origin)
    (clone / "f.txt").write_text("my work\n")
    (clone / ".claude" / "worktrees").mkdir(parents=True)        # untracked: never swept
    out = _pull(clone)
    assert "FAILED=1" in out.stdout and "Local changes to tracked files" in out.stdout
    assert (clone / "f.txt").read_text() == "my work\n"
    assert (clone / ".claude" / "worktrees").is_dir()
    stash = subprocess.run([GIT, "stash", "list"], cwd=clone, capture_output=True, text=True)
    assert stash.stdout == ""


@needs_bash_git
def test_pull_never_switches_branches(tmp_path):
    origin, seed, clone = _origin_and_clone(tmp_path)
    _git("checkout", "-q", "-b", "feature", cwd=clone)
    out = _pull(clone)
    assert "FAILED=1" in out.stdout and "On branch 'feature', not 'main'" in out.stdout
    head = subprocess.run([GIT, "symbolic-ref", "--short", "HEAD"], cwd=clone,
                          capture_output=True, text=True)
    assert head.stdout.strip() == "feature"


@needs_bash_git
def test_pull_skips_a_detached_head(tmp_path):
    origin, seed, clone = _origin_and_clone(tmp_path)
    _git("checkout", "-q", "--detach", cwd=clone)
    out = _pull(clone)
    assert "FAILED=1" in out.stdout and "Detached HEAD" in out.stdout


def test_dev_sh_never_stashes_anything():
    assert "stash push" not in DEV_SH.read_text(encoding="utf-8")


# ── current code: a stale library stops the start, a stale app only warns ──────────────────

def _check_current(lib: Path, app: Path, branch: str = "main"):
    script = "\n".join([
        STUBS, "PROJECT_NAME=acme",
        f'IBEX_REPOS=("{lib}|x|{branch}")', f'AJNA_SDK_PATH="{tmp_missing(lib)}"',
        f'SDK_BRANCH={branch}', f'AJNA_BRICKS_PATH="{tmp_missing(lib)}"', f"BRICKS_BRANCH={branch}",
        f'UI_DIR="{app}"', f"UI_BRANCH={branch}",
        f'PLUGINS_DIR="{tmp_missing(lib)}"', f"PLUGINS_BRANCH={branch}",
        f'SCRIPT_DIR="{tmp_missing(lib)}"', f"SELF_BRANCH={branch}",
        _function("pin_var"), _function("pinned_commit"),
        _function("check_current"), "check_current", 'echo "WENT_ON"',
    ])
    return _bash(script)


def tmp_missing(near: Path) -> Path:
    return near.parent / "not-a-repo"


@needs_bash_git
def test_a_library_behind_its_branch_stops_the_start(tmp_path):
    origin, seed, lib = _origin_and_clone(tmp_path)
    _advance_origin(tmp_path, seed, origin)
    (tmp_path / "a").mkdir()
    _, _, app = _origin_and_clone(tmp_path / "a")
    out = _check_current(lib, app)
    assert "WENT_ON" not in out.stdout, out.stdout + out.stderr
    assert "is 1 commits behind origin/main: run ./dev.sh pull" in out.stdout


@needs_bash_git
def test_an_app_checkout_behind_only_warns(tmp_path):
    origin, seed, lib = _origin_and_clone(tmp_path)
    (tmp_path / "a").mkdir()
    app_origin, app_seed, app = _origin_and_clone(tmp_path / "a")
    _advance_origin(tmp_path / "a", app_seed, app_origin)
    out = _check_current(lib, app)
    assert "WENT_ON" in out.stdout, out.stdout + out.stderr
    assert "WARN" in out.stdout and "your working copy" in out.stdout


# ── .env writes under strict mode ──────────────────────────────────────────────────────────

@needs_bash_git
def test_set_env_kv_adds_a_new_key_under_strict_mode(tmp_path):
    env = tmp_path / ".env"
    env.write_text("A=1\n")
    script = "\n".join([STUBS, f'BACKEND_ENV="{env}"', _function("_env_val"),
                        _function("_set_env_kv"),
                        "_set_env_kv B 2", "_set_env_kv A 3", 'echo "DONE $IBEX_ENV_CHANGED"'])
    out = _bash(script)
    assert "DONE 1" in out.stdout, out.stdout + out.stderr
    assert env.read_text() == "A=3\nB=2\n"


# ── the compose and the start script ───────────────────────────────────────────────────────

def test_the_backend_mounts_no_aws_credentials():
    text = COMPOSE.read_text(encoding="utf-8")
    assert "/.aws" not in re.sub(r"#.*", "", text)
    assert 'AWS_EC2_METADATA_DISABLED: "true"' in text


def _service(name: str) -> str:
    """One service's block of the compose file (text, from its key to the next service)."""
    text = COMPOSE.read_text(encoding="utf-8")
    match = re.search(rf"^  {name}:\n(.*?)(?=^  [a-z][\w-]*:\n|^\S)", text, re.M | re.S)
    assert match, f"the compose has no service {name}"
    return match.group(1)


def test_the_backend_mounts_the_live_libraries_and_only_its_runtime_key():
    backend = _service("backend")
    assert "${AJNA_SDK_PATH:?dev.sh sets AJNA_SDK_PATH}:/ajna-cloud-sdk" in backend
    assert "${AJNA_BRICKS_PATH:?dev.sh sets AJNA_BRICKS_PATH}:/ajna-cloud-bricks" in backend
    assert "${AJNA_KIT_RUNTIME_KEY:?dev.sh sets AJNA_KIT_RUNTIME_KEY}:/ajna-kit/runtime.pem:ro" in backend
    assert "AJNA_KIT_ROLE: runtime" in backend and "AJNA_KIT_KEY_FILE: /ajna-kit/runtime.pem" in backend
    assert 'command: ["sh", "/var/task/local_start.sh"]' in backend
    # The running app can never act as its deploy identity, nor read the local admin key.
    for forbidden in ("deploy.pem", "AJNA_KIT_DEPLOY_KEY", "AJNA_LOCAL_DIR", "/ajna-local"):
        assert forbidden not in backend, forbidden


def test_the_one_shot_deploy_service_has_only_the_deploy_key():
    deploy = _service("deploy")
    assert 'profiles: ["deploy"]' in deploy           # never started by `up`
    assert "${AJNA_KIT_DEPLOY_KEY:?dev.sh sets AJNA_KIT_DEPLOY_KEY}:/ajna-kit/deploy.pem:ro" in deploy
    assert "AJNA_KIT_ROLE: deploy" in deploy and "AJNA_KIT_KEY_FILE: /ajna-kit/deploy.pem" in deploy
    assert 'entrypoint: ["sh", "/var/task/local_start.sh"]' in deploy   # the mounted libraries
    for forbidden in ("runtime.pem", "AJNA_KIT_RUNTIME_KEY", "AJNA_LOCAL_DIR", "ports:"):
        assert forbidden not in deploy, forbidden
    # The same image the backend built.
    assert "image: ${APP_IMAGE:?dev.sh sets APP_IMAGE}" in deploy
    assert "image: ${APP_IMAGE:?dev.sh sets APP_IMAGE}" in _service("backend")


def test_local_start_runs_given_arguments_after_the_installs():
    text = LOCAL_START.read_text(encoding="utf-8")
    run_args = text.index('exec "$@"')
    assert text.index("-e /ajna-cloud-bricks") < run_args and text.index("import ajna_cloud") < run_args
    assert run_args < text.index("exec python -m uvicorn")


@pytest.mark.skipif(not BASH, reason="needs bash")
@pytest.mark.parametrize("have_keys", [True, False])
def test_dc_mounts_one_key_file_per_service_or_an_empty_placeholder(tmp_path, have_keys):
    """A missing key mounts an empty placeholder FILE: a bind mount of a missing path would make
    Docker create a root-owned directory there."""
    local = tmp_path / "local"; app_dir = local / "kit" / "acme"; app_dir.mkdir(parents=True)
    if have_keys:
        for role in ("runtime", "deploy"):
            (app_dir / f"{role}.pem").write_text("k", encoding="utf-8")
    (tmp_path / ".local").mkdir()
    certs = _kit_certs(tmp_path)
    script = "\n".join([
        "set -euo pipefail",
        f'KIT_CERTS_DIR="{certs}"',
        f'SCRIPT_DIR="{tmp_path}"; KIT_KEYS_DIR="{local}"; PROJECT_NAME=acme; PLUGINS_DIR=/nope; COMPOSE_FILE=c.yml; UI_DIR=/nope; AJNA_SDK_PATH=/s; AJNA_BRICKS_PATH=/b',
        KIT_STUB,
        "kit_app() { echo acme; }", "local_pkg_version() { echo 0; }",
        'docker() { if [ "$1 $2" = "network inspect" ]; then echo acme; return 0; fi; echo "IMG=$APP_IMAGE RT=$AJNA_KIT_RUNTIME_KEY DP=$AJNA_KIT_DEPLOY_KEY"; }',
        _function("kit_app_network_check"), _function("dc"), "dc config",
    ])
    out = _bash(script, env={"PATH": "/usr/bin:/bin"})
    assert out.returncode == 0, out.stderr
    placeholder = tmp_path / ".local" / "no-kit-key"
    rt = app_dir / "runtime.pem" if have_keys else placeholder
    dp = app_dir / "deploy.pem" if have_keys else placeholder
    assert out.stdout.strip() == f"IMG=acme-main-backend RT={rt} DP={dp}"
    if not have_keys:
        assert placeholder.is_file() and placeholder.stat().st_size == 0


def _kit_certs(tmp_path):
    """The kit's CA folder, as the kit's table names it (KIT_CERTS_DIR), with its bundle."""
    certs = tmp_path / "kit-certs"; certs.mkdir(exist_ok=True)
    (certs / "ca-bundle.pem").write_text("-----BEGIN CERTIFICATE-----\n", encoding="utf-8")
    return certs


def _deploy_script(tmp_path, checkout, curl_rc=0, http="202", provision_rc=0, platform=False,
                   provision=True):
    local = tmp_path / "local"; local.mkdir(exist_ok=True)
    (local / "runner_deploy_token").write_text("TOKEN-SHOULD-NOT-SHOW", encoding="utf-8")
    calls = tmp_path / "curl.log"
    # The kit's own provision step: a fake that logs its call (args + the two settings).
    base = tmp_path / "ibex"
    script_dir = base / "ajna-cloud-bricks" / "local"
    script_dir.mkdir(parents=True, exist_ok=True)
    if provision:
        prov = script_dir / "provision.sh"
        prov.write_text("#!/bin/bash\n"
                        f'echo "provision.sh $* KIT_INSTANCE=$KIT_INSTANCE AJNA_LOCAL_ZONE=$AJNA_LOCAL_ZONE" >> "{tmp_path}/provision.log"\n'
                        + ('echo "KIT_PROVISION_FAILED: acme/dev step provision: APP_NOT_DEPLOYED" >&2\n'
                           if provision_rc else 'echo "PROVISION OK $2"\n')
                        + f"exit {provision_rc}\n")
        prov.chmod(0o755)
    return calls, "\n".join([
        "set -euo pipefail",
        'info() { echo "INFO $*"; }', 'error() { echo "ERROR $*" >&2; }',
        f'IBEX_BASE="{base}"; KIT_INSTANCE=main; AJNA_LOCAL_ZONE=kit.test; '
        f'PLATFORM_MODE={1 if platform else 0}',
        _function("kit_provision"),
        f'SCRIPT_DIR="{checkout}"; KIT_KEYS_DIR="{local}"; LOCAL_RUNNER_URL=http://127.0.0.1:8700',
        KIT_STUB, "kit_app() { echo acme; }", "wait_backend() { :; }",
        # The fake curl logs its ARGUMENTS (the token must not be among them) and what the
        # header file holds, then answers.
        f'curl() {{ printf "%s\\n" "$*" >> "{calls}"; for a in "$@"; do case "$a" in @*) cat "${{a#@}}" >> "{calls}.hdr";; esac; done; '
        f'printf \'{{"ok":true}}\\n{http}\'; return {curl_rc}; }}',
        _function("cmd_deploy"),
        'cmd_deploy', 'echo "RC=0"',
    ])


@pytest.mark.skipif(not (BASH and GIT), reason="needs bash and git")
def test_deploy_refuses_a_dirty_tree_and_calls_nothing(tmp_path):
    checkout = tmp_path / "co"; checkout.mkdir()
    _git("init", "-q", cwd=checkout)
    (checkout / "a.txt").write_text("x", encoding="utf-8")
    _git("add", "a.txt", cwd=checkout); _git("commit", "-qm", "c", cwd=checkout)
    (checkout / "a.txt").write_text("changed", encoding="utf-8")
    calls, script = _deploy_script(tmp_path, checkout)
    out = _bash(script, env={"PATH": "/usr/bin:/bin:/usr/local/bin", "HOME": str(tmp_path)})
    assert "RC=0" not in out.stdout and "COMMITTED code" in out.stderr and "a.txt" in out.stderr
    assert not calls.exists()


@pytest.mark.skipif(not (BASH and GIT), reason="needs bash and git")
@pytest.mark.parametrize("http, rc", [("202", "RC=0"), ("409", "RC=1")])
def test_deploy_posts_the_app_with_the_token_in_a_header_file_never_an_argument(tmp_path, http, rc):
    checkout = tmp_path / "co"; checkout.mkdir()
    _git("init", "-q", cwd=checkout)
    (checkout / "a.txt").write_text("x", encoding="utf-8")
    _git("add", "a.txt", cwd=checkout); _git("commit", "-qm", "c", cwd=checkout)
    calls, script = _deploy_script(tmp_path, checkout, http=http)
    out = _bash(script, env={"PATH": "/usr/bin:/bin:/usr/local/bin", "HOME": str(tmp_path)})
    # a failure stops the script (as dev.sh does): no RC=0 and a non-zero exit
    assert (("RC=0" in out.stdout) == (rc == "RC=0")) and ((out.returncode == 0) == (rc == "RC=0")), \
        out.stdout + out.stderr
    args = calls.read_text(encoding="utf-8")
    assert "http://127.0.0.1:8700/v1/deploy" in args and '{"app":"acme","env":"dev"}' in args
    assert "TOKEN-SHOULD-NOT-SHOW" not in args + out.stdout + out.stderr
    assert (tmp_path / "curl.log.hdr").read_text(encoding="utf-8").strip() == \
        "Authorization: Bearer TOKEN-SHOULD-NOT-SHOW"


def test_local_start_installs_the_mounts_and_watches_each():
    text = LOCAL_START.read_text(encoding="utf-8")
    assert "pip install --quiet --no-deps --no-build-isolation -e /ajna-cloud-sdk" in text
    assert "-e /ajna-cloud-bricks" in text
    assert "--reload-dir /var/task/src" in text
    # The SDK and every brick package it carries itself are watched.
    assert "for pkg in /ajna-cloud-sdk/ajna_cloud /ajna-cloud-sdk/bricks/*/ajna_brick_*" in text
    # Every brick package is watched, not only the bricks' own package.
    assert "for pkg in /ajna-cloud-bricks/ajna_cloud_bricks /ajna-cloud-bricks/bricks/*/ajna_brick_*" in text
    # A baked copy would hide every edit: the start stops when the SDK or the bricks are not the
    # mounts.
    assert '(ajna_cloud, "/ajna-cloud-sdk/")' in text
    assert '(ajna_brick_secrets_env, "/ajna-cloud-bricks/")' in text and "sys.exit(" in text


def test_local_start_refuses_to_start_without_the_bricks():
    """The local adapters (secrets.env, the oidc login) live in ajna-cloud-bricks, not in the SDK
    core (it has only ssm): no bricks, no start."""
    text = LOCAL_START.read_text(encoding="utf-8")
    block = text[text.index("if [ ! -f /ajna-cloud-bricks/pyproject.toml ]"):]
    assert block.index("exit 1") < block.index("fi")
    dev = DEV_SH.read_text(encoding="utf-8")
    assert "no-bricks" not in dev
    assert '"$AJNA_BRICKS_PATH|git@github.com:ajnacloud-ksj/ajna-cloud-bricks.git|$BRICKS_BRANCH"' in dev
    assert "python -m uvicorn" in text   # pip puts console scripts off PATH in the base image


@pytest.mark.skipif(shutil.which("sh") is None, reason="needs sh")
def test_local_start_is_valid_sh():
    assert subprocess.run(["sh", "-n", str(LOCAL_START)]).returncode == 0


# ── the stack: no silent fallback, a whole reset, no friendly fire ─────────────────────────

def test_an_unavailable_or_unhealthy_local_stack_stops_the_start():
    body = _function("ibex_start")
    assert "using remote IBEX_API_URL" not in body
    assert body.count("exit 1") >= 2


def test_reset_db_removes_every_volume_of_the_data_service():
    body = _function("cmd_reset_db")
    # Every volume of the app's CELL (its compose project, from the kit's table).
    assert 'label=com.docker.compose.project=$KIT_APP_CELL_PROJECT' in body


def test_preflight_leaves_the_projects_own_running_containers_alone():
    body = _function("preflight_free_ports")
    # The app's OWN compose project: the kit's name (KIT_APP_PROJECT), not the repo name.
    assert '[ "$cproj" = "$KIT_APP_PROJECT" ] && [ "$cstate" = "running" ]' in body
    assert "continue" in body


def test_db_setup_is_the_deploy_actor_and_start_wires_kit_tokens():
    # The LOCAL platform branch (the remote-platform branch before it makes no kit identities).
    start = _function("cmd_start").split('elif [ -z "$svc" ] || [ "$svc" = "backend" ]; then', 1)[1]
    for step in ("check_current", "kit_admin_key", "ibex_start", "kit_setup"):
        assert step in start, step
    calls = [m.group(1) for m in re.finditer(r"^\s+(check_current|kit_admin_key|ibex_start|kit_setup)\b",
                                              start, re.M)]
    assert calls == ["check_current", "kit_admin_key", "ibex_start", "kit_setup"], calls
    assert "-m ajna_cloud.kit_local --dir /ajna-local" in _function("kit_local")
    assert "python -m ajna_cloud.provision_cli" in _function("cmd_db_setup")


def test_the_ui_calls_its_own_host_at_api_v1_as_in_the_cloud():
    """The cloud's shape: the page calls its OWN host at /api/v1 (CloudFront and the local door
    route /api/* to the backend). The Vite server proxies /api/* to the backend on the compose
    network, so the plain dev port works the same way. No backend port in the page."""
    ui = _service("ui")
    assert 'VITE_API_URL: "/api/v1"' in ui
    assert 'VITE_BACKEND_URL: "http://backend:8000"' in ui
    assert "localhost:${PORT_BACKEND" not in ui


def test_dev_sh_never_edits_the_ui_repos_env():
    """A per-developer edit of the UI's .env (the old ui_sync_api_url) is gone: the compose sets
    the UI's API base for every developer alike."""
    text = DEV_SH.read_text(encoding="utf-8")
    assert "ui_sync_api_url" not in text
    assert 'VITE_API_URL=' not in text


def test_the_reloader_is_watchfiles_never_a_silent_statreload():
    """StatReload (uvicorn's fallback without watchfiles) polls every watched file over the bind
    mounts: ~25% of a core per idle backend. local_start.sh stops when watchfiles is missing,
    and the uvicorn line sets the check interval."""
    text = LOCAL_START.read_text(encoding="utf-8")
    check = text.index('python -c "import watchfiles"')
    assert check < text.index("exec python -m uvicorn")
    assert "exit 1" in text[check:text.index("exec python -m uvicorn")]
    assert "--reload --reload-delay 1.5 $reload_dirs" in text


def test_kit_setup_registers_identities_and_never_installs():
    """As in the cloud, installing an app into a tenant is the cockpit's tenant provision
    (app_install). dev.sh registers only the app's kit identities."""
    body = _function("kit_setup")
    assert "kit_local identities --app" in body
    assert "--tenant" not in body
    text = DEV_SH.read_text(encoding="utf-8")
    assert "PLATFORM_APP_INSTALL" not in text
    assert "kit_local setup" not in text          # anywhere in dev.sh: setup also installs
    assert "install the app" not in text.lower() or "the cockpit installs the app" in text.lower()


def _kit_setup_with(tmp_path, env_output: str):
    """Run the real kit_setup with a fake kit_local whose `env` prints ``env_output``."""
    env_file = tmp_path / ".env"
    env_file.write_text("APP_NAME=acme\n", encoding="utf-8")
    fake = (f"kit_local() {{ case \"$1\" in identities) echo IDENTITIES;; "
            f"env) printf '{env_output}';; esac; }}")
    script = "\n".join([
        "set -euo pipefail", 'info() { :; }', 'warn() { echo "WARN $*" >&2; }',
        'error() { echo "ERROR $*" >&2; }', f'BACKEND_ENV="{env_file}"',
        KIT_STUB, "kit_names", fake,
        _function("_env_val"), _function("_set_env_kv"), _function("_unset_env_kv"), _function("kit_app"),
        re.search(r"^KIT_ENV_NAMES=.*$", DEV_SH.read_text(encoding="utf-8"), re.M).group(0),
        _function("kit_env_lines"), _function("kit_setup"),
        'kit_setup', 'echo RC=0',
    ])
    out = _bash(script, env={"PATH": "/usr/bin:/bin"})
    return out, env_file.read_text(encoding="utf-8")


@pytest.mark.skipif(not BASH, reason="needs bash")
def test_kit_setup_writes_only_the_kit_settings(tmp_path):
    out, env = _kit_setup_with(tmp_path, "AJNA_WORKLOAD_PROOF=kit\\nAJNA_KIT_KEY_FILE=/x\\n"
                                         "AJNA_KIT_ROLE=runtime\\nIBEX_CELL_ID=local:dev:local-1\\n"
                                         "APP_NAME=acme\\nSOMETHING_ELSE=1\\n")
    assert "RC=0" in out.stdout, out.stdout + out.stderr
    # The cell id has ONE source, the kit's table (the compose sets it): never written to .env.
    assert "AJNA_WORKLOAD_PROOF=kit" in env and "IBEX_CELL_ID" not in env
    assert "AJNA_KIT_KEY_FILE" not in env and "AJNA_KIT_ROLE" not in env
    assert "SOMETHING_ELSE" not in env and "not a kit setting" in out.stderr


@pytest.mark.skipif(not BASH, reason="needs bash")
@pytest.mark.parametrize("key", ["IBEX_ADMIN_KEY", "IBEX_API_KEY", "AJNA_SCHEDULER_SECRET",
                                 "AJNA_RUNTIME_ASGI_SCHEDULER_TOKEN", "SOME_TOKEN_VALUE"])
def test_kit_setup_refuses_a_key_whatever_kit_local_prints(tmp_path, key):
    """An ALLOWED line printed BEFORE the refused name is not written either: .env stays exactly
    as it was (kit_setup checks every name before it writes)."""
    out, env = _kit_setup_with(tmp_path, f"AJNA_WORKLOAD_PROOF=kit\\nIBEX_CELL_ID=c1\\n{key}=ibx_x1\\n")
    assert "RC=0" not in out.stdout and "never goes into .env" in out.stderr
    assert env == "APP_NAME=acme\n", env              # unchanged: nothing half-written


TOKEN = "AJNA_RUNTIME_ASGI_SCHEDULER_TOKEN"


def test_the_scheduler_token_comes_only_from_the_kit_file_on_the_backend():
    """The dispatch token reaches the backend ONLY through the kit's own 0600 file (env_file); the
    compose interpolates only its PATH, never the token, and .env never holds it."""
    backend, deploy = _service("backend"), _service("deploy")
    assert "- path: ${AJNA_KIT_RUNTIME_ENV:?dev.sh sets AJNA_KIT_RUNTIME_ENV}" in backend
    assert "required: false" in backend   # remote mode: no local kit, compose must not fail
    assert "AJNA_KIT_RUNTIME_ENV" not in deploy                 # the deploy step runs no jobs
    compose = COMPOSE.read_text(encoding="utf-8")
    assert "${" + TOKEN not in compose and TOKEN + ":" not in compose
    assert TOKEN not in DEV_SH.read_text(encoding="utf-8")      # dev.sh never reads or writes it
    for name in (".env.example",):
        path = ROOT / name
        if path.exists():
            assert TOKEN not in path.read_text(encoding="utf-8"), name
    dc = _function("dc")
    assert 'local runtime_env="$KIT_KEYS_DIR/kit/$app/runtime.env"' in dc
    assert 'AJNA_KIT_RUNTIME_ENV="$runtime_env"' in dc


def _runtime_env_check(tmp_path, mode=None):
    local = tmp_path / "local"
    (local / "kit" / "acme").mkdir(parents=True)
    if mode is not None:
        f = local / "kit" / "acme" / "runtime.env"
        f.write_text("X=1\n", encoding="utf-8")
        f.chmod(mode)
    script = "\n".join(["set -euo pipefail", 'error() { echo "ERROR $*" >&2; }',
                        f'KIT_KEYS_DIR="{local}"', "kit_app() { echo acme; }",
                        _function("kit_runtime_env"),
                        "kit_runtime_env", "echo RC=0"])
    return _bash(script, env={"PATH": "/usr/bin:/bin"})


@pytest.mark.skipif(not BASH, reason="needs bash")
def test_a_start_without_the_kit_runtime_env_is_refused(tmp_path):
    out = _runtime_env_check(tmp_path)
    assert "RC=0" not in out.stdout and "gen_local" in out.stderr


@pytest.mark.skipif(not BASH, reason="needs bash")
@pytest.mark.parametrize("mode, rc", [(0o600, "RC=0"), (0o400, "RC=0"), (0o644, "RC=1")])
def test_the_kit_runtime_env_must_be_owner_only(tmp_path, mode, rc):
    out = _runtime_env_check(tmp_path, mode)
    assert (("RC=0" in out.stdout) == (rc == "RC=0")) and ((out.returncode == 0) == (rc == "RC=0")), \
        out.stdout + out.stderr


def test_start_checks_the_kit_runtime_env_after_the_kit_setup():
    text = DEV_SH.read_text(encoding="utf-8")
    assert text.index("      kit_setup ") < text.index("      kit_runtime_env ")


DOCKER = shutil.which("docker") or ""


def _compose_config(tmp_path, runtime_env: Path, deploy_env: Path = None):
    """`docker compose config` of the real compose with dev.sh's variables, or None when no
    docker compose is available."""
    if not DOCKER or subprocess.run([DOCKER, "compose", "version"], capture_output=True).returncode:
        return None
    key = tmp_path / "k.pem"
    key.write_text("k", encoding="utf-8")
    # The compose in its own folder with an (empty) app .env, as a developer checkout has.
    project = tmp_path / "project"
    project.mkdir()
    (project / "docker-compose.local.yml").write_text(COMPOSE.read_text(encoding="utf-8"),
                                                      encoding="utf-8")
    (project / ".env").write_text("", encoding="utf-8")
    # The real HOME: the compose plugin lives under ~/.docker/cli-plugins.
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": os.environ.get("HOME", ""),
           "APP_IMAGE": "acme-backend", "AJNA_KIT_RUNTIME_ENV": str(runtime_env),
           "AJNA_KIT_DEPLOY_ENV": str(deploy_env or tmp_path / "missing" / "kit-deploy.env"),
           "AJNA_KIT_RUNTIME_KEY": str(key), "AJNA_KIT_DEPLOY_KEY": str(key),
           "AJNA_LOCAL_CERTS": str(tmp_path), "AJNA_KIT_CA": "kit", "AJNA_APP_NETWORK": "acme-main_default", "AJNA_APP_NETWORK_EXTERNAL": "true", "AJNA_SDK_PATH": str(tmp_path),
           "AJNA_BRICKS_PATH": str(tmp_path),
           # Required by the ui service (dev.sh ui_lock_hash sets it): set here as dev.sh would.
           "UI_LOCK_HASH": "0" * 64,
           # The kit's names, as dc() passes them (kit_instance.py, a cell-1 app in "main").
           "KIT_APP_PORT_BACKEND": "8000", "KIT_APP_PORT_UI": "5173", "KIT_DOOR_ZONE": "kit.test",
           "KIT_APP_CELL_ID": "local:dev:local-1"}
    return subprocess.run([DOCKER, "compose", "-p", "acme-main", "--profile", "deploy", "-f",
                           str(project / "docker-compose.local.yml"), "--env-file", os.devnull,
                           "config", "--format", "json"], capture_output=True, text=True,
                          env=env, timeout=60, cwd=str(project))


def test_compose_does_not_fail_when_the_kit_runtime_env_is_absent(tmp_path):
    """IBEX_MODE=remote: no local kit, so the runtime env file does not exist; compose must still
    load (dev.sh refuses a LOCAL start without it, test_a_start_without_the_kit_runtime_env_...)."""
    out = _compose_config(tmp_path, tmp_path / "missing" / "runtime.env")
    if out is None:
        pytest.skip("needs docker compose")
    assert out.returncode == 0, out.stderr[-400:]
    backend = json.loads(out.stdout)["services"]["backend"]
    assert "AJNA_RUNTIME_ASGI_SCHEDULER_TOKEN" not in (backend.get("environment") or {})


def test_compose_takes_the_token_from_the_kit_file_when_present(tmp_path):
    runtime_env = tmp_path / "runtime.env"
    runtime_env.write_text("AJNA_RUNTIME_ASGI_SCHEDULER_TOKEN=secret_ref:scheduler_dispatch_token\n",
                           encoding="utf-8")
    out = _compose_config(tmp_path, runtime_env)
    if out is None:
        pytest.skip("needs docker compose")
    assert out.returncode == 0, out.stderr[-400:]
    services = json.loads(out.stdout)["services"]
    assert services["backend"]["environment"]["AJNA_RUNTIME_ASGI_SCHEDULER_TOKEN"] == \
        "secret_ref:scheduler_dispatch_token"
    assert "AJNA_RUNTIME_ASGI_SCHEDULER_TOKEN" not in (services.get("deploy", {}).get("environment") or {})


LOGIN_NAMES = re.compile(r"(?m)^\s*(export\s+)?(AUTH_MODE|AJNA_LOGIN_\w*|AJNA_USER_ADMIN_\w*|COGNITO_\w*|COCKPIT_SSO_\w*)\s*=")


def test_env_example_has_no_login_or_cognito_settings():
    """Locally the kit selects the login and user-admin bricks (Keycloak); in the cloud the runtime
    config does (Cognito). The app's .env.example names neither: no AUTH_MODE, AJNA_LOGIN_*,
    AJNA_USER_ADMIN_* or COGNITO_* assignment."""
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert not LOGIN_NAMES.search(text), LOGIN_NAMES.findall(text)


def _login_check(tmp_path, env_text=None):
    """The REAL check, called as dev.sh calls it: a PLAIN command under `set -euo pipefail`
    (inside an `if`, bash switches `set -e` off, which hid a silent exit on a clean .env).
    ``env_text`` None: the .env cannot be read."""
    env = tmp_path / ".env"
    if env_text is None:
        env.mkdir()                     # a directory: grep cannot read it (exit 2)
    else:
        env.write_text(env_text, encoding="utf-8")
    script = "\n".join(["set -euo pipefail", 'error() { echo "ERROR $*" >&2; }',
                        f'BACKEND_ENV="{env}"', _function("local_login_env_check"),
                        "local_login_env_check", "echo RC=0"])
    return _bash(script, env={"PATH": "/usr/bin:/bin"})


@pytest.mark.skipif(not BASH, reason="needs bash")
@pytest.mark.parametrize("line", ["AUTH_MODE=cognito", "COGNITO_USER_POOL_ID=ap-south-1_x",
                                  "export COGNITO_CLIENT_ID=abc", "AJNA_LOGIN_ADAPTER=oidc",
                                  "  AJNA_USER_ADMIN_ADAPTER = keycloak",
                                  "COCKPIT_SSO_ISSUER=https://cockpit.localtest.me"])
def test_a_local_start_refuses_login_settings_in_env(tmp_path, line):
    out = _login_check(tmp_path, f"APP_NAME=acme\n{line}\nTENANT_ID=t\n")
    assert out.returncode != 0 and "RC=0" not in out.stdout
    assert "from the local kit" in out.stderr, out.stdout + out.stderr


@pytest.mark.skipif(not BASH, reason="needs bash")
def test_a_local_start_takes_an_env_without_login_settings(tmp_path):
    out = _login_check(tmp_path, "APP_NAME=acme\n# COGNITO_USER_POOL_ID=x (a comment)\nTENANT_ID=t\n")
    # The reset window's step 3: a CLEAN .env ended dev.sh with no message (grep's "no match"
    # exit 1 failed the assignment under pipefail).
    assert "RC=0" in out.stdout and out.returncode == 0, out.stdout + out.stderr


@pytest.mark.skipif(not BASH, reason="needs bash")
def test_an_unreadable_env_is_an_error_never_a_pass(tmp_path):
    out = _login_check(tmp_path, None)
    assert out.returncode != 0 and "RC=0" not in out.stdout
    assert "could not read" in out.stderr.lower(), out.stdout + out.stderr


def test_start_checks_the_login_settings_in_local_mode():
    text = DEV_SH.read_text(encoding="utf-8")
    assert text.index("      kit_runtime_env ") < text.index("      local_login_env_check ")



# ── The deploy step's login settings (kit_deploy_env) ──────────────────────────────────────────
# The one-shot deploy service builds the app in-process (provision_cli), and the SDK needs the
# login brick's settings to build it. In the cloud the deploy build reads them from the app's
# runtime config; locally they are in the kit's runtime.env, next to the scheduler's dispatch
# token. So dev.sh copies ONLY the login lines into a deploy-only 0600 file.

KIT_RUNTIME_ENV = (
    "AJNA_RUNTIME_ASGI_SCHEDULER_TOKEN=secret_ref:scheduler_dispatch_token\n"
    "AJNA_SECRET_SCHEDULER_DISPATCH_TOKEN=abc123\n"
    "IBEX_SCHEDULER_URL=https://scheduler.localtest.me\n"
    "AJNA_LOGIN_ADAPTER=oidc\n"
    "AJNA_LOGIN_OIDC_ISSUER=https://cockpit.localtest.me/v1/oidc\n"
    "AJNA_LOGIN_OIDC_AUDIENCE=acme\n"
    "AJNA_LOGIN_OIDC_CLIENT_SECRET=s3\n"
    "AJNA_LOGIN_SIGNING_KEY=k1\n"
    "COCKPIT_SSO_TOKEN=t1\n"
    "COCKPIT_SSO_ISSUER=ajna-cockpit-sso\n"
    "COCKPIT_SSO_JWKS_URL=https://cockpit.localtest.me/v1/portal/handoff/jwks\n"
)


def _kit_deploy_env(tmp_path, runtime_env=KIT_RUNTIME_ENV):
    local, root = tmp_path / "local", tmp_path / "app"
    (local / "kit" / "acme").mkdir(parents=True)
    root.mkdir(exist_ok=True)
    if runtime_env is not None:
        (local / "kit" / "acme" / "runtime.env").write_text(runtime_env, encoding="utf-8")
    script = "\n".join(["set -euo pipefail", 'error() { echo "ERROR $*" >&2; }',
                        f'KIT_KEYS_DIR="{local}"', f'SCRIPT_DIR="{root}"',
                        "kit_app() { echo acme; }", _function("kit_deploy_env"),
                        "kit_deploy_env", "echo RC=0"])
    out = _bash(script, env={"PATH": "/usr/bin:/bin"})
    return out, root / ".local" / "kit-deploy.env"


@pytest.mark.skipif(not BASH, reason="needs bash")
def test_the_deploy_env_has_only_the_login_settings(tmp_path):
    out, f = _kit_deploy_env(tmp_path)
    assert "RC=0" in out.stdout, out.stderr
    assert f.read_text(encoding="utf-8").splitlines() == [
        "AJNA_LOGIN_ADAPTER=oidc",
        "AJNA_LOGIN_OIDC_ISSUER=https://cockpit.localtest.me/v1/oidc",
        "AJNA_LOGIN_OIDC_AUDIENCE=acme",
        "COCKPIT_SSO_ISSUER=ajna-cockpit-sso",
        "COCKPIT_SSO_JWKS_URL=https://cockpit.localtest.me/v1/portal/handoff/jwks",
    ]      # never the dispatch token, the scheduler, or a SECRET/TOKEN/KEY name
    assert (f.stat().st_mode & 0o777) == 0o600


@pytest.mark.skipif(not BASH, reason="needs bash")
def test_the_deploy_env_replaces_an_old_file(tmp_path):
    old = tmp_path / "app" / ".local" / "kit-deploy.env"
    old.parent.mkdir(parents=True)
    old.write_text("AJNA_LOGIN_ADAPTER=cognito\nSTALE=1\n", encoding="utf-8")
    old.chmod(0o644)
    out, f = _kit_deploy_env(tmp_path)
    assert "RC=0" in out.stdout, out.stderr
    assert "STALE" not in f.read_text(encoding="utf-8")
    assert "AJNA_LOGIN_ADAPTER=oidc" in f.read_text(encoding="utf-8")
    assert (f.stat().st_mode & 0o777) == 0o600


@pytest.mark.skipif(not BASH, reason="needs bash")
def test_the_deploy_env_is_empty_without_a_kit(tmp_path):
    out, f = _kit_deploy_env(tmp_path, runtime_env=None)
    assert "RC=0" in out.stdout, out.stderr
    assert f.read_text(encoding="utf-8") == ""


def test_the_deploy_service_takes_the_deploy_env_and_db_setup_writes_it():
    assert 'rm -f "$out"' in _function("kit_deploy_env")
    deploy = _service("deploy")
    assert "- path: ${AJNA_KIT_DEPLOY_ENV:?dev.sh sets AJNA_KIT_DEPLOY_ENV}" in deploy
    assert "AJNA_KIT_DEPLOY_ENV" not in _service("backend")     # the backend has runtime.env
    assert 'AJNA_KIT_DEPLOY_ENV="$SCRIPT_DIR/.local/kit-deploy.env"' in _function("dc")
    body = _function("cmd_db_setup")
    assert body.index("kit_deploy_env") < body.index("dc run")


def test_compose_gives_the_deploy_service_the_login_settings_only(tmp_path):
    runtime_env = tmp_path / "runtime.env"
    runtime_env.write_text(KIT_RUNTIME_ENV, encoding="utf-8")
    deploy_env = tmp_path / "kit-deploy.env"
    deploy_env.write_text("AJNA_LOGIN_ADAPTER=oidc\n", encoding="utf-8")
    out = _compose_config(tmp_path, runtime_env, deploy_env)
    if out is None:
        pytest.skip("needs docker compose")
    assert out.returncode == 0, out.stderr[-400:]
    deploy = json.loads(out.stdout)["services"]["deploy"]["environment"]
    assert deploy["AJNA_LOGIN_ADAPTER"] == "oidc"
    assert "AJNA_SECRET_SCHEDULER_DISPATCH_TOKEN" not in deploy


# ── reset-db --data-only: wipe + the data service ONLY (a fresh stack's first step) ──────────────
# A fresh local stack starts in this order: the data service, then the cockpit's seed
# (PLATFORM_BOOTSTRAP), then the apps. `reset-db --data-only` does the first step and stops: no
# kit identities, no app container, no db-setup before the bootstrap.

def _reset_db(tmp_path, arg="", volumes=("ibex-db-local_minio_data",), holders=None,
              list_fails=False):
    """cmd_reset_db with stubs. ``ibex_start`` READS $PORT_BACKEND under `set -u`, as the real
    one does (its port-squat check), so a path that skips kit_names fails here as it failed in
    the reset window. ``holders`` maps a volume to the container names that still hold it."""
    log = tmp_path / "calls.log"
    holders = holders or {}
    stubs = [f'{name}() {{ echo {name} >> "{log}"; }}' for name in
             ("check_docker", "ibex_stop", "check_current", "kit_admin_key", "cmd_start",
              "kit_setup")]
    stubs.append(KIT_STUB[:-1] + f'echo kit_names >> "{log}"; }}')
    stubs.append(f'ibex_start() {{ : "$PORT_BACKEND"; echo ibex_start >> "{log}"; }}')
    cases = "".join(f'      *"volume={v}"*) printf "%s\\n" {" ".join(h)} ;;\n'
                    for v, h in holders.items())
    ls_line = ('    "volume ls") return 1 ;;\n' if list_fails else
               f'    "volume ls") printf "%s\\n" {" ".join(volumes)} ;;\n')
    docker = (
        "docker() {\n"
        f'  echo "docker $*" >> "{log}"\n'
        '  case "$1 $2" in\n'
        + ls_line +
        '    "ps -a") case "$*" in\n'
        f"{cases}"
        "      esac ;;\n"
        "  esac\n"
        "}"
    )
    script = "\n".join(["set -euo pipefail", 'info() { :; }', 'warn() { :; }',
                        'error() { echo "ERROR $*" >&2; }', docker,
                        f'SETUP_MARKER="{tmp_path}/.db_setup_done"', *stubs,
                        _function("cmd_reset_db"),
                        f'cmd_reset_db {arg}', 'echo RC=0'])
    out = _bash(script, env={"PATH": "/usr/bin:/bin"})
    lines = log.read_text().splitlines() if log.exists() else []
    calls = [line for line in lines if not line.startswith("docker ")]
    removed = [line.split()[-1] for line in lines if line.startswith("docker volume rm")]
    return out, calls, removed


@pytest.mark.skipif(not BASH, reason="needs bash")
def test_reset_db_data_only_starts_the_data_service_and_nothing_else(tmp_path):
    out, calls, removed = _reset_db(tmp_path, "--data-only")
    assert "RC=0" in out.stdout, out.stderr
    # kit_names FIRST: ibex_start reads PORT_BACKEND (the reset window's step 1 failed here).
    assert calls == ["check_docker", "kit_names", "ibex_stop", "check_current", "kit_admin_key",
                     "ibex_start"]
    assert removed == ["ibex-db-local_minio_data"]


@pytest.mark.skipif(not BASH, reason="needs bash")
def test_reset_db_without_a_flag_still_restarts_the_app(tmp_path):
    out, calls, _ = _reset_db(tmp_path)
    assert "RC=0" in out.stdout, out.stderr
    assert calls == ["check_docker", "kit_names", "ibex_stop", "cmd_start"]


@pytest.mark.skipif(not BASH, reason="needs bash")
def test_reset_db_refuses_an_unknown_flag_before_it_wipes(tmp_path):
    out, calls, _ = _reset_db(tmp_path, "--everything")
    assert "RC=0" not in out.stdout and "--everything" in out.stderr
    assert calls == []        # nothing stopped, nothing wiped


def test_the_entry_point_passes_the_reset_db_flag():
    assert 'reset-db) cmd_reset_db "$@" ;;' in DEV_SH.read_text(encoding="utf-8")


@pytest.mark.skipif(not BASH, reason="needs bash")
def test_a_volume_still_held_by_a_container_stops_the_reset_before_anything_is_removed(tmp_path):
    """The reset window: the kit's stopped scheduler still held ibex-db-local_ibex_kek, its rm
    failed SILENTLY and the reset called itself complete. Now every holder is named first, and
    NOTHING is removed or started: no partial wipe, no retry."""
    vols = ("ibex-db-local_minio_data", "ibex-db-local_ibex_kek")
    out, calls, removed = _reset_db(tmp_path, "--data-only", volumes=vols,
                                    holders={"ibex-db-local_ibex_kek": ["ajna-local-scheduler-1"]})
    assert "RC=0" not in out.stdout
    assert "ibex-db-local_ibex_kek" in out.stderr and "ajna-local-scheduler-1" in out.stderr
    assert "docker rm" in out.stderr                  # the exact way to free it
    assert removed == []                              # nothing wiped
    assert "ibex_start" not in calls and "cmd_start" not in calls


@pytest.mark.skipif(not BASH, reason="needs bash")
def test_every_volume_is_removed_when_none_is_held(tmp_path):
    vols = ("ibex-db-local_minio_data", "ibex-db-local_iceberg_catalog",
            "ibex-db-local_dynamodb_data", "ibex-db-local_ibex_kek")
    out, calls, removed = _reset_db(tmp_path, "--data-only", volumes=vols)
    assert "RC=0" in out.stdout, out.stderr
    assert removed == list(vols)


@pytest.mark.skipif(not BASH, reason="needs bash")
def test_a_failed_volume_listing_stops_the_reset_never_already_clean(tmp_path):
    out, calls, removed = _reset_db(tmp_path, "--data-only", list_fails=True)
    assert "RC=0" not in out.stdout and "could not list" in out.stderr
    assert removed == [] and "ibex_start" not in calls


# ── ibex_start: the bucket step's exit code and no swallowed `up` (platform-5d, #541) ──────────
# minio-init is a one-shot that now EXITS NON-ZERO when a bucket command fails; `compose up -d`
# does not report a one-shot's exit code, so the start waits for it (`compose wait`, whose own
# status IS the service's exit code) and stops on a non-zero one. The data service's health
# alone would otherwise pass a start whose buckets were never made.

def _ibex_start(tmp_path, init_code=0, squatter="", no_init=0, containers=None,
                states=("exited",), wait_s=120):
    """The REAL ibex_start with stubs. ``containers``: (id, created, exit code) of minio-init's
    containers (default one exited container with ``init_code``); ``states``: what
    `docker inspect .State.Status` answers on each poll (the last one repeats)."""
    log, up, polls = tmp_path / "calls.log", tmp_path / "up.marker", tmp_path / "polls"
    containers = containers or [("cid-new", "2026-11-30T04:27:00Z", init_code)]
    ids = " ".join(c[0] for c in containers)
    created = "".join(f'{c[1]} {c[0]}\\n' for c in containers)
    codes = "".join(f' {c[0]}) echo {c[2]} ;;' for c in containers)
    state_list = " ".join(states)
    script = "\n".join([
        "set -euo pipefail",
        'info() { :; }', 'warn() { echo "WARN $*" >&2; }', 'error() { echo "ERROR $*" >&2; }',
        "sleep() { :; }", "ibex_clone_if_missing() { :; }", "ibex_available() { return 0; }",
        KIT_STUB, "kit_names",
        f"INIT_WAIT_S={wait_s}",
        f'curl() {{ [ -f "{up}" ]; }}',
        # docker: ps (squatter), rm, and inspect (created+id, the state per poll, the exit code)
        "docker() {",
        f'  echo "docker $*" >> "{log}"',
        '  case "$1" in',
        f'    ps) [ -n "{squatter}" ] && echo "{squatter} 0.0.0.0:8000->8000/tcp"; return 0 ;;',
        "    inspect)",
        '      case "$3" in',
        f"        '{{{{.Created}}}} {{{{.Id}}}}') printf '{created}' ;;",
        f"        '{{{{.State.Status}}}}') n=$(cat \"{polls}\" 2>/dev/null || echo 0); echo $((n+1)) > \"{polls}\";"
        f" set -- {state_list}; i=$((n+1)); [ $i -gt $# ] && i=$#; eval echo \\${{$i}} ;;",
        f"        '{{{{.State.ExitCode}}}}') case \"$4\" in{codes} esac ;;",
        "      esac ;;",
        "  esac",
        "  return 0",
        "}",
        f'dc_ibex() {{ echo "dc_ibex $*" >> "{log}";'
        f' case "$1" in up) : > "{up}" ;;'
        f' ps) [ "{no_init}" = 1 ] || echo {ids} ;;'
        f' wait) echo "no containers for project"; return 1 ;; esac; }}',
        _function("ibex_start"),
        'ibex_start', 'echo RC=0',
    ])
    out = _bash(script, env={"PATH": "/usr/bin:/bin"})
    calls = log.read_text().splitlines() if log.exists() else []
    return out, calls


@pytest.mark.skipif(not BASH, reason="needs bash")
def test_the_start_waits_for_the_bucket_step_and_passes_on_exit_0(tmp_path):
    out, calls = _ibex_start(tmp_path, init_code=0)
    assert "RC=0" in out.stdout, out.stderr
    ups = [c for c in calls if c.startswith("dc_ibex up")]
    assert len(ups) == 1 and "minio-init" in ups[0]
    # the REAL exit code of the (already exited) container, never `compose wait`
    assert "dc_ibex ps -a -q minio-init" in calls
    assert any(c.startswith("docker inspect -f {{.State.ExitCode}} cid-new") for c in calls)
    assert not any(c.startswith("dc_ibex wait") for c in calls)


@pytest.mark.skipif(not BASH, reason="needs bash")
def test_a_failed_bucket_step_stops_the_start_with_its_exit_code(tmp_path):
    out, calls = _ibex_start(tmp_path, init_code=5)
    assert "RC=0" not in out.stdout
    assert "minio-init" in out.stderr and "5" in out.stderr, out.stderr


@pytest.mark.skipif(not BASH, reason="needs bash")
def test_an_evicted_squatter_is_recreated_by_the_one_checked_up_never_a_swallowed_one(tmp_path):
    out, calls = _ibex_start(tmp_path, squatter="ibex-local-dynamodb")
    assert "RC=0" in out.stdout, out.stderr
    assert any(c.startswith("docker rm -f") and "ibex-local-dynamodb" in c for c in calls)
    assert len([c for c in calls if c.startswith("dc_ibex up")]) == 1
    assert ">/dev/null 2>&1 || true" not in [l for l in _function("ibex_start").splitlines()
                                             if "dc_ibex up" in l][0]


@pytest.mark.skipif(not BASH, reason="needs bash")
def test_no_bucket_step_container_after_up_stops_the_start(tmp_path):
    out, calls = _ibex_start(tmp_path, no_init=1)
    assert "RC=0" not in out.stdout and "no bucket step" in out.stderr


@pytest.mark.skipif(not BASH, reason="needs bash")
def test_only_the_newest_bucket_step_container_counts(tmp_path):
    """An older exited one-shot (exit 0) is still listed; the NEWEST one failed: a FAIL."""
    out, calls = _ibex_start(tmp_path, containers=[("cid-old", "2026-11-29T10:00:00Z", 0),
                                                   ("cid-new", "2026-11-30T04:27:00Z", 7)])
    assert "RC=0" not in out.stdout and "exited 7" in out.stderr, out.stderr


@pytest.mark.skipif(not BASH, reason="needs bash")
def test_the_bucket_step_is_waited_for_until_it_exits(tmp_path):
    out, calls = _ibex_start(tmp_path, states=("created", "running", "exited"))
    assert "RC=0" in out.stdout, out.stderr


@pytest.mark.skipif(not BASH, reason="needs bash")
def test_a_bucket_step_that_never_finishes_stops_at_the_bound(tmp_path):
    out, calls = _ibex_start(tmp_path, states=("running",), wait_s=3)
    assert "RC=0" not in out.stdout and "did not finish in 3s" in out.stderr, out.stderr


# ── The backend is recreated when what it runs against changes (the reset window, step 3) ──────
# After a data reset the old app container stayed (Compose recreates only on a config change, and
# a reset changes no .env line), holding state from the wiped store. Now start hashes what the
# backend depends on (the data service's container id, the kit's runtime key and runtime env)
# and force-recreates the backend whenever that fingerprint differs from the last start's.

def _fingerprint(tmp_path, data_id="cid-1", key="KEY-A", env="TOKEN=a", data_fails=False):
    local = tmp_path / "local"
    (local / "kit" / "acme").mkdir(parents=True, exist_ok=True)
    if key is not None:
        (local / "kit" / "acme" / "runtime.pem").write_text(key, encoding="utf-8")
    if env is not None:
        (local / "kit" / "acme" / "runtime.env").write_text(env, encoding="utf-8")
    script = "\n".join([
        "set -euo pipefail", 'error() { echo "ERROR $*" >&2; }',
        f'KIT_KEYS_DIR="{local}"', "kit_app() { echo acme; }", KIT_STUB, "kit_names",
        f'docker() {{ {"return 1" if data_fails else f"echo {data_id}"}; }}',
        _function("_sha256"), _function("backend_runtime_fingerprint"),
        "backend_runtime_fingerprint",
    ])
    return _bash(script, env={"PATH": "/usr/bin:/bin"})


@pytest.mark.skipif(not BASH, reason="needs bash")
def test_the_fingerprint_is_stable_for_the_same_inputs(tmp_path):
    a, b = _fingerprint(tmp_path), _fingerprint(tmp_path)
    assert a.returncode == 0 and len(a.stdout.strip()) == 64 and a.stdout == b.stdout, a.stderr
    assert "KEY-A" not in a.stdout and "TOKEN=a" not in a.stdout      # a hash, never the content


@pytest.mark.skipif(not BASH, reason="needs bash")
@pytest.mark.parametrize("change", [{"data_id": "cid-2"}, {"key": "KEY-B"}, {"env": "TOKEN=b"}])
def test_the_fingerprint_changes_with_the_data_service_the_key_or_the_env(tmp_path, change):
    base = _fingerprint(tmp_path).stdout
    assert _fingerprint(tmp_path, **change).stdout != base, change


@pytest.mark.skipif(not BASH, reason="needs bash")
@pytest.mark.parametrize("broken", [{"data_fails": True}, {"key": None}, {"env": None}])
def test_an_unreadable_input_is_an_error_never_a_fingerprint(tmp_path, broken):
    out = _fingerprint(tmp_path / "x", **broken)
    assert out.returncode != 0 and out.stdout.strip() == "" and "ERROR" in out.stderr, out


def test_start_force_recreates_the_backend_when_the_fingerprint_changed():
    start = _function("cmd_start")
    assert "backend_runtime_fingerprint" in start
    assert start.index("backend_runtime_fingerprint") < start.index("dc up -d")
    assert "BACKEND_FP_FILE" in start and '--force-recreate' in start
    # recorded only AFTER a successful up (a failed start recreates again next time)
    assert start.index("dc up -d") < start.rindex('> "$BACKEND_FP_FILE"')


# ── ibex_stop: every container of the data service's project, by label; nothing swallowed ────
# The reset window: `dc_ibex down ... 2>/dev/null || true` failed SILENTLY (compose could not
# interpolate the stack's IBEX_ADMIN_KEY, which reset-db loads only later), and the fallback
# removed only ibex-local-* names: the one-shots (ibex-db-local-kek-init-1, -minio-init-1) kept
# holding ibex_kek. Now every container of the project goes, by label, without compose.

def _ibex_stop(tmp_path, project_ids=(), named_ids=(), rm_fails=False):
    log = tmp_path / "calls.log"
    script = "\n".join([
        "set -euo pipefail",
        'info() { :; }', 'warn() { :; }', 'error() { echo "ERROR $*" >&2; }',
        "ibex_available() { return 0; }", KIT_STUB, "kit_names",
        f'dc_ibex() {{ echo "dc_ibex $*" >> "{log}"; return 1; }}',
        "docker() {",
        f'  echo "docker $*" >> "{log}"',
        '  case "$*" in',
        f'    *"label=com.docker.compose.project=ibex-db-local"*) printf "%s\\n" {" ".join(project_ids)} ;;',
        f'    *"name=^ibex-local-"*) printf "%s\\n" {" ".join(named_ids)} ;;',
        f'    "rm -f"*) return {1 if rm_fails else 0} ;;',
        "  esac",
        "}",
        _function("ibex_stop"),
        'ibex_stop', 'echo RC=0',
    ])
    out = _bash(script, env={"PATH": "/usr/bin:/bin"})
    return out, (log.read_text().splitlines() if log.exists() else [])


@pytest.mark.skipif(not BASH, reason="needs bash")
def test_ibex_stop_removes_every_container_of_the_project_one_shots_included(tmp_path):
    out, calls = _ibex_stop(tmp_path, project_ids=("c-fastapi", "c-kek-init", "c-minio-init"),
                            named_ids=("c-fastapi", "c-stray"))
    assert "RC=0" in out.stdout, out.stderr
    rm = [c for c in calls if c.startswith("docker rm -f")]
    assert len(rm) == 1
    for cid in ("c-fastapi", "c-kek-init", "c-minio-init", "c-stray"):
        assert cid in rm[0].split(), (cid, rm)
    assert rm[0].split().count("c-fastapi") == 1          # listed twice, removed once
    assert not any(c.startswith("dc_ibex") for c in calls)  # no compose (no interpolation)


@pytest.mark.skipif(not BASH, reason="needs bash")
def test_ibex_stop_with_nothing_running_removes_nothing(tmp_path):
    out, calls = _ibex_stop(tmp_path)
    assert "RC=0" in out.stdout, out.stderr
    assert not any(c.startswith("docker rm") for c in calls)


@pytest.mark.skipif(not BASH, reason="needs bash")
def test_ibex_stop_that_cannot_remove_a_container_is_an_error(tmp_path):
    out, calls = _ibex_stop(tmp_path, project_ids=("c-kek-init",), rm_fails=True)
    assert "RC=0" not in out.stdout and out.returncode != 0 and "c-kek-init" in out.stderr, out.stderr


# ── Record-owned settings from the cockpit record (kit_record_settings_check) ──────────────────

GOOD_KIT = "APP_PREFIX=acme-app\nAJNA_DATA_AREA=per-app\n"


def _record_check(tmp_path, kit_lines, env_lines):
    local, root = tmp_path / "local", tmp_path / "app"
    (local / "kit" / "acme").mkdir(parents=True)
    root.mkdir(exist_ok=True)
    (local / "kit" / "acme" / "runtime.env").write_text(
        "IBEX_SCHEDULER_URL=https://scheduler.localtest.me\n" + (kit_lines or ""), encoding="utf-8")
    (root / ".env").write_text("APP_NAME=acme\n" + (env_lines or ""), encoding="utf-8")
    script = "\n".join(["set -euo pipefail", 'error() { echo "ERROR $*" >&2; }',
                        f'KIT_KEYS_DIR="{local}"', f'BACKEND_ENV="{root}/.env"',
                        'KIT_RECORD_SETTINGS="APP_PREFIX AJNA_DATA_AREA"',
                        "kit_app() { echo acme; }", _function("_env_val"),
                        _function("kit_record_settings_check"), "kit_record_settings_check",
                        "echo RC=0"])
    return _bash(script, env={"PATH": "/usr/bin:/bin"})


@pytest.mark.skipif(not BASH, reason="needs bash")
@pytest.mark.parametrize("env_lines", [None, "APP_PREFIX=acme-app\nAJNA_DATA_AREA=per-app\n"])
def test_the_records_settings_pass_with_no_or_equal_env_lines(tmp_path, env_lines):
    out = _record_check(tmp_path, GOOD_KIT, env_lines)
    assert "RC=0" in out.stdout, out.stderr


@pytest.mark.skipif(not BASH, reason="needs bash")
@pytest.mark.parametrize("missing", ["APP_PREFIX", "AJNA_DATA_AREA"])
def test_a_kit_without_a_record_setting_is_refused(tmp_path, missing):
    kit = "".join(line + "\n" for line in GOOD_KIT.splitlines() if not line.startswith(missing))
    out = _record_check(tmp_path, kit, None)
    assert "RC=0" not in out.stdout and f"has no {missing}" in out.stderr, out.stderr


@pytest.mark.skipif(not BASH, reason="needs bash")
@pytest.mark.parametrize("line,key,kit_value", [("APP_PREFIX=acmeapp", "APP_PREFIX", "acme-app"),
                                                 ("AJNA_DATA_AREA=shared", "AJNA_DATA_AREA", "per-app")])
def test_a_different_env_value_is_refused_naming_both(tmp_path, line, key, kit_value):
    out = _record_check(tmp_path, GOOD_KIT, line + "\n")
    assert "RC=0" not in out.stdout
    assert f"sets {line}" in out.stderr and f"value is {kit_value}" in out.stderr, out.stderr


@pytest.mark.skipif(not BASH, reason="needs bash")
def test_the_deploy_env_carries_the_records_settings(tmp_path):
    out, f = _kit_deploy_env(tmp_path, KIT_RUNTIME_ENV + GOOD_KIT)
    assert "RC=0" in out.stdout, out.stderr
    lines = f.read_text(encoding="utf-8").splitlines()
    assert "APP_PREFIX=acme-app" in lines and "AJNA_DATA_AREA=per-app" in lines


def test_start_checks_the_record_settings_right_after_the_kit_runtime_env():
    text = DEV_SH.read_text(encoding="utf-8")
    assert text.index("      kit_runtime_env ") < text.index("      kit_record_settings_check ")


def _health_script(tmp_path: Path, runtime_env: str | None) -> str:
    """backend_health with curl stubbed: the stub prints its arguments, then every header file."""
    kit = tmp_path / "local"
    if runtime_env is not None:
        (kit / "kit" / "acme").mkdir(parents=True)
        (kit / "kit" / "acme" / "runtime.env").write_text(runtime_env)
    stub = (
        'curl() { echo "ARGS $*"; local a; for a in "$@"; do\n'
        '  case "$a" in @*) echo "HEADER $(cat "${a#@}")";; esac; done; }\n'
    )
    return "\n".join([
        "set -euo pipefail", f'KIT_KEYS_DIR="{kit}"', "PORT_BACKEND=18000",
        "kit_app() { echo acme; }", stub, _function("_env_val"),
        _function("kit_origin_secret"), _function("backend_health"), "backend_health",
    ])


@needs_bash_git
def test_the_direct_health_call_sends_the_kit_origin_secret_in_a_header_file(tmp_path):
    origin = secrets.token_hex(12)   # a fake, made per run
    out = _bash(_health_script(tmp_path, f"APP_PREFIX=acme\nAJNA_ORIGIN_VERIFY_SECRET={origin}\n"))
    assert out.returncode == 0, out.stderr
    assert f"HEADER X-Ajna-Origin-Verify: {origin}" in out.stdout
    args = next(line for line in out.stdout.splitlines() if line.startswith("ARGS"))
    assert origin not in args, "the secret must never be a curl argument (process list)"
    assert "http://localhost:18000/health" in args


@needs_bash_git
@pytest.mark.parametrize("runtime_env", [None, "APP_PREFIX=acme\n"])
def test_the_direct_health_call_sends_no_header_without_a_kit_secret(tmp_path, runtime_env):
    out = _bash(_health_script(tmp_path, runtime_env))
    assert out.returncode == 0, out.stderr
    assert "HEADER" not in out.stdout and "-H" not in out.stdout


def test_wait_backend_uses_the_header_aware_health_call():
    assert "until backend_health" in _function("wait_backend")
    assert "curl" not in _function("wait_backend")


def test_the_compose_healthcheck_sends_the_origin_header_when_the_secret_is_set():
    health = _service("backend").split("healthcheck:", 1)[1].split("interval:", 1)[0]
    assert "os.environ.get('AJNA_ORIGIN_VERIFY_SECRET') or (open(f).read().strip()" in health
    assert "f = '/run/ajna-kit/origin-verify'" in health      # the remote-platform hand-over's file
    assert "'X-Ajna-Origin-Verify': s" in health



def test_the_local_ports_listen_on_loopback_unless_named():
    """A local app is never published on every interface (any network the laptop joins could reach
    it). Both ports bind ${AJNA_BIND_ADDR:-127.0.0.1}: loopback by default, another address only on
    purpose."""
    lines = (ROOT / "docker-compose.local.yml").read_text().splitlines()
    published = []
    for i, line in enumerate(lines):
        if line.strip() == "ports:":
            j = i + 1
            while j < len(lines) and (lines[j].strip().startswith("-") or lines[j].strip().startswith("#")):
                if lines[j].strip().startswith("-"):
                    published.append(lines[j].strip()[1:].strip().strip('"'))
                j += 1
    assert len(published) >= 2, published                       # the backend and the UI
    for port in published:
        assert port.startswith("${AJNA_BIND_ADDR:-127.0.0.1}:"), port



def test_the_ui_gets_the_door_zone_for_its_allowed_hosts():
    """The zone the kit serves its doors in (KIT_DOOR_ZONE, from the kit's table) is the host name
    the dev server allows (the UI's dev-server-hosts.ts). Required: no default zone. 13f: the #309
    instance zone (KIT_ZONE) made the dev server refuse the door."""
    assert "      AJNA_LOCAL_ZONE: ${KIT_DOOR_ZONE:?dev.sh sets KIT_DOOR_ZONE}\n" in _service("ui")


# ── The UI reinstalls when its lockfile changes (2026-12-04) ───────────────────────────────────
# The UI's node_modules is a named volume, and `dev.sh start` leaves an unchanged container
# running: after a dependency bump (@ajnacloud/ui beta.16 → beta.17) the dev server kept the OLD
# packages, and a kit proof saw the old library. Now dev.sh hands the lockfile's hash to the UI
# service (its env, so Compose recreates the container when the lockfile changes), and the
# container runs `npm ci` whenever the hash differs from the stamp it wrote in the volume.

def test_the_ui_service_takes_the_lockfile_hash_from_dev_sh():
    assert "      UI_LOCK_HASH: ${UI_LOCK_HASH:?dev.sh sets UI_LOCK_HASH}\n" in _service("ui")


def test_the_ui_reinstalls_by_the_lockfile_stamp_never_a_plain_npm_install():
    ui = _service("ui")
    assert "npm ci" in ui and ".ajna-lock-hash" in ui
    assert "npm install" not in ui
    assert "package-lock.json is missing" in ui        # no lockfile: a named stop, not a guess


@pytest.mark.skipif(not BASH, reason="needs bash")
@pytest.mark.parametrize("lockfile", [True, False])
def test_dc_passes_the_ui_lockfiles_hash(tmp_path, lockfile):
    ui = tmp_path / "ui"; ui.mkdir()
    if lockfile:
        (ui / "package-lock.json").write_text('{"lockfileVersion": 3}\n', encoding="utf-8")
    local = tmp_path / "local"; (local / "kit" / "acme").mkdir(parents=True)
    (tmp_path / ".local").mkdir()
    certs = _kit_certs(tmp_path)
    script = "\n".join([
        "set -euo pipefail",
        f'KIT_CERTS_DIR="{certs}"',
        f'SCRIPT_DIR="{tmp_path}"; KIT_KEYS_DIR="{local}"; PROJECT_NAME=acme; PLUGINS_DIR=/nope; COMPOSE_FILE=c.yml; UI_DIR="{ui}"; AJNA_SDK_PATH=/s; AJNA_BRICKS_PATH=/b',
        KIT_STUB,
        "kit_app() { echo acme; }", "local_pkg_version() { echo 0; }",
        'docker() { if [ "$1 $2" = "network inspect" ]; then echo acme; return 0; fi; echo "UI_LOCK_HASH=$UI_LOCK_HASH"; }',
        _function("_sha256"), _function("ui_lock_hash"), _function("kit_app_network_check"), _function("dc"), "dc config",
    ])
    out = _bash(script, env={"PATH": "/usr/bin:/bin"})
    assert out.returncode == 0, out.stderr
    import hashlib
    want = hashlib.sha256((ui / "package-lock.json").read_bytes()).hexdigest() if lockfile else "missing"
    assert out.stdout.strip() == f"UI_LOCK_HASH={want}"


# ── pinned commits: <REPO>_COMMIT (an end-to-end run against unreleased commits) ───────────

def _head(repo: Path) -> str:
    return subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True,
                          text=True, check=True).stdout.strip()


def _check_pinned(sdk: Path, app: Path, *pins: str):
    script = "\n".join([
        STUBS, "PROJECT_NAME=acme", "AJNA_PLATFORM_HOST=remote", "IBEX_REPOS=()",
        f'AJNA_SDK_PATH="{sdk}"', "SDK_BRANCH=main",
        f'AJNA_BRICKS_PATH="{tmp_missing(sdk)}"', "BRICKS_BRANCH=main",
        f'UI_DIR="{app}"', "UI_BRANCH=main",
        f'PLUGINS_DIR="{tmp_missing(sdk)}"', "PLUGINS_BRANCH=main",
        f'SCRIPT_DIR="{tmp_missing(sdk)}"', "SELF_BRANCH=main", *pins,
        _function("pin_var"), _function("pinned_commit"), _function("check_current"),
        "check_current", 'echo "WENT_ON"',
    ])
    return _bash(script)


@needs_bash_git
def test_a_pinned_library_at_its_pin_starts_even_when_behind_its_branch(tmp_path):
    origin, seed, sdk = _origin_and_clone(tmp_path)
    _advance_origin(tmp_path, seed, origin)             # unpinned, this would stop the start
    (tmp_path / "a").mkdir()
    _, _, app = _origin_and_clone(tmp_path / "a")
    out = _check_pinned(sdk, app, f"SDK_COMMIT={_head(sdk)}")
    assert "WENT_ON" in out.stdout, out.stdout + out.stderr
    assert f"is pinned at SDK_COMMIT={_head(sdk)[:12]}" in out.stdout
    assert "behind" not in out.stdout                    # no behind-count for a pinned repo


@needs_bash_git
def test_a_pinned_repo_elsewhere_is_refused_naming_the_repo_the_pin_and_the_head(tmp_path):
    origin, seed, sdk = _origin_and_clone(tmp_path)
    _advance_origin(tmp_path, seed, origin)
    newer = _head(seed)
    (tmp_path / "a").mkdir()
    _, _, app = _origin_and_clone(tmp_path / "a")
    out = _check_pinned(sdk, app, f"SDK_COMMIT={newer}")
    assert "WENT_ON" not in out.stdout, out.stdout + out.stderr
    assert f"{sdk.name} is not at its pin: SDK_COMMIT={newer}, HEAD={_head(sdk)}" in out.stdout


@needs_bash_git
def test_a_pinned_app_checkout_elsewhere_stops_too(tmp_path):
    """Unpinned, an app checkout only warns; pinned, the run needs exactly that commit."""
    _, _, sdk = _origin_and_clone(tmp_path)
    (tmp_path / "a").mkdir()
    app_origin, app_seed, app = _origin_and_clone(tmp_path / "a")
    _advance_origin(tmp_path / "a", app_seed, app_origin)
    out = _check_pinned(sdk, app, f"UI_COMMIT={_head(app_seed)}")
    assert "WENT_ON" not in out.stdout, out.stdout + out.stderr
    assert "is not at its pin: UI_COMMIT=" in out.stdout


@needs_bash_git
@pytest.mark.parametrize("value", ["abc1234", "main", "ABCDEF" + "0" * 34, "0" * 39])
def test_a_pin_that_is_not_a_full_sha_is_refused_by_name(tmp_path, value):
    _, _, sdk = _origin_and_clone(tmp_path)
    (tmp_path / "a").mkdir()
    _, _, app = _origin_and_clone(tmp_path / "a")
    out = _check_pinned(sdk, app, f"SDK_COMMIT={value}")
    assert "WENT_ON" not in out.stdout, out.stdout + out.stderr
    assert "SDK_COMMIT must be a full 40-character commit sha" in out.stdout + out.stderr


@needs_bash_git
def test_pull_leaves_a_pinned_repo_alone(tmp_path):
    origin, seed, clone = _origin_and_clone(tmp_path)
    _advance_origin(tmp_path, seed, origin)
    before = _head(clone)
    script = "\n".join([
        STUBS, "PROJECT_NAME=acme", 'section() { :; }', 'migrate_ibex_policy_dir() { :; }',
        'CYAN=""; NC=""',
        f'PULL_REPOS=("{clone}|git@github.com:ajnacloud-ksj/ajna-cloud-sdk.git|main")',
        f"SDK_COMMIT={before}",
        _function("pin_var"), _function("pinned_commit"), _function("pull_repo"),
        _function("cmd_pull"), "cmd_pull", 'echo "FAILED=$_PULL_FAILED"',
    ])
    out = _bash(script)
    assert "is pinned (SDK_COMMIT=" in out.stdout and "not pulled" in out.stdout, out.stdout + out.stderr
    assert "FAILED=0" in out.stdout
    assert _head(clone) == before                         # origin moved; the pinned clone did not


def test_every_branch_setting_has_its_pin():
    """One pin per repo entry, named after its *_BRANCH (platform-d4, 2026-12-04)."""
    text = DEV_SH.read_text(encoding="utf-8")
    branches = set(re.findall(r'^([A-Z_]+)_BRANCH="\$\{', text, re.M))
    pins = set(re.findall(r"echo ([A-Z_]+)_COMMIT ;;", text))
    assert branches == pins == {"SDK", "BRICKS", "IBEX_DB", "IBEX_POLICY", "IBEX_QE", "UI",
                                "PLUGINS", "SELF"}


@needs_bash_git
@pytest.mark.parametrize("env_text,want_app", [
    ("APP_NAME=acme-app\nAPP_PREFIX=acme\n", "acme-app"),
    ("APP_PREFIX=acme\n", None),   # APP_PREFIX is never the app name: no fallback
    ("", None),
])
def test_kit_app_is_app_name_and_refuses_without_it(tmp_path, env_text, want_app):
    env_file = tmp_path / ".env"
    env_file.write_text(env_text)
    script = "\n".join([
        'error() { echo "ERR $*" >&2; }',
        _function("_env_val"),
        _function("kit_app"),
        f'BACKEND_ENV="{env_file}"',
        "kit_app",
    ])
    out = _bash(script)
    if want_app:
        assert out.returncode == 0 and out.stdout.strip() == want_app
    else:
        assert out.returncode == 1 and out.stdout == ""
        assert "APP_NAME (the app's registry id) must be set" in out.stderr


# --- the app's kit provision runs at the end of its deploy (the kit seed's per-app part) ------

def _committed(tmp_path):
    checkout = tmp_path / "co"; checkout.mkdir()
    _git("init", "-q", cwd=checkout)
    (checkout / "a.txt").write_text("x", encoding="utf-8")
    _git("add", "a.txt", cwd=checkout); _git("commit", "-qm", "c", cwd=checkout)
    return checkout


def _env(tmp_path):
    return {"PATH": "/usr/bin:/bin:/usr/local/bin", "HOME": str(tmp_path)}


@pytest.mark.skipif(not (BASH and GIT), reason="needs bash and git")
def test_an_accepted_deploy_provisions_the_app_with_the_kits_own_step(tmp_path):
    _, script = _deploy_script(tmp_path, _committed(tmp_path))
    out = _bash(script, env=_env(tmp_path))
    assert out.returncode == 0 and "RC=0" in out.stdout, out.stdout + out.stderr
    assert (tmp_path / "provision.log").read_text(encoding="utf-8").strip() == \
        "provision.sh --app acme KIT_INSTANCE=main AJNA_LOCAL_ZONE=kit.test"


@pytest.mark.skipif(not (BASH and GIT), reason="needs bash and git")
def test_a_refused_deploy_provisions_nothing(tmp_path):
    _, script = _deploy_script(tmp_path, _committed(tmp_path), http="409")
    out = _bash(script, env=_env(tmp_path))
    assert out.returncode != 0
    assert not (tmp_path / "provision.log").exists()


@pytest.mark.skipif(not (BASH and GIT), reason="needs bash and git")
def test_a_failed_provision_stops_the_deploy_by_name(tmp_path):
    _, script = _deploy_script(tmp_path, _committed(tmp_path), provision_rc=1)
    out = _bash(script, env=_env(tmp_path))
    assert out.returncode != 0 and "RC=0" not in out.stdout, out.stdout
    assert "KIT_PROVISION_FAILED" in out.stderr and "exited 1" in out.stderr, out.stderr


@pytest.mark.skipif(not (BASH and GIT), reason="needs bash and git")
def test_platform_mode_does_not_provision(tmp_path):
    _, script = _deploy_script(tmp_path, _committed(tmp_path), platform=True)
    out = _bash(script, env=_env(tmp_path))
    assert out.returncode == 0, out.stderr
    assert not (tmp_path / "provision.log").exists()


@pytest.mark.skipif(not (BASH and GIT), reason="needs bash and git")
def test_a_kit_checkout_without_provision_sh_is_refused_by_name(tmp_path):
    _, script = _deploy_script(tmp_path, _committed(tmp_path), provision=False)
    out = _bash(script, env=_env(tmp_path))
    assert out.returncode != 0 and "KIT_CHECKOUT_MISSING" in out.stderr, out.stderr


# --- one ./dev.sh start leaves the app usable: a first start deploys and provisions it --------

def _first_deploy_script(tmp_path, checkout, status_rc, deploy_rc=0):
    base = tmp_path / "ibex"
    d = base / "ajna-cloud-bricks" / "local"
    d.mkdir(parents=True, exist_ok=True)
    log = tmp_path / "steps.log"
    prov = d / "provision.sh"
    prov.write_text("#!/bin/bash\n"
                    f'echo "provision.sh $*" >> "{log}"\n'
                    f'[ "$3" = "--status" ] && exit {status_rc}\nexit 0\n')
    prov.chmod(0o755)
    return log, "\n".join([
        "set -euo pipefail",
        'info() { echo "INFO $*"; }', 'error() { echo "ERROR $*" >&2; }',
        f'IBEX_BASE="{base}"; KIT_INSTANCE=main; AJNA_LOCAL_ZONE=kit.test; SCRIPT_DIR="{checkout}"',
        "kit_app() { echo acme; }",
        # cmd_deploy is faked: it logs, and answers like the real one (4 = its provision failed).
        f'cmd_deploy() {{ echo "cmd_deploy" >> "{log}"; return {deploy_rc}; }}',
        _function("kit_first_deploy"),
        "kit_first_deploy", 'echo "RC=0"',
    ])


@pytest.mark.skipif(not (BASH and GIT), reason="needs bash and git")
def test_a_first_start_deploys_then_the_deploy_provisions(tmp_path):
    log, script = _first_deploy_script(tmp_path, _committed(tmp_path), status_rc=3)
    out = _bash(script, env=_env(tmp_path))
    assert out.returncode == 0 and "RC=0" in out.stdout, out.stderr
    assert log.read_text(encoding="utf-8").splitlines() == [
        "provision.sh --app acme --status", "cmd_deploy"]


@pytest.mark.skipif(not (BASH and GIT), reason="needs bash and git")
def test_an_already_provisioned_app_is_neither_deployed_nor_provisioned_again(tmp_path):
    log, script = _first_deploy_script(tmp_path, _committed(tmp_path), status_rc=0)
    out = _bash(script, env=_env(tmp_path))
    assert out.returncode == 0, out.stderr
    assert log.read_text(encoding="utf-8").splitlines() == ["provision.sh --app acme --status"]


@pytest.mark.skipif(not (BASH and GIT), reason="needs bash and git")
def test_a_first_start_with_a_dirty_tree_is_refused_before_the_runner(tmp_path):
    checkout = _committed(tmp_path)
    (checkout / "a.txt").write_text("changed", encoding="utf-8")
    log, script = _first_deploy_script(tmp_path, checkout, status_rc=3)
    out = _bash(script, env=_env(tmp_path))
    assert out.returncode != 0 and "KIT_FIRST_DEPLOY_DIRTY" in out.stderr, out.stderr
    assert "cmd_deploy" not in log.read_text(encoding="utf-8")


@pytest.mark.skipif(not (BASH and GIT), reason="needs bash and git")
def test_a_refused_first_deploy_stops_the_start_by_name(tmp_path):
    log, script = _first_deploy_script(tmp_path, _committed(tmp_path), status_rc=3, deploy_rc=1)
    out = _bash(script, env=_env(tmp_path))
    assert out.returncode != 0 and "KIT_FIRST_DEPLOY_FAILED" in out.stderr, out.stderr


@pytest.mark.skipif(not (BASH and GIT), reason="needs bash and git")
def test_a_failed_first_provision_is_named_once_not_as_a_failed_deploy(tmp_path):
    _, script = _first_deploy_script(tmp_path, _committed(tmp_path), status_rc=3, deploy_rc=4)
    out = _bash(script, env=_env(tmp_path))
    assert out.returncode != 0 and "KIT_FIRST_DEPLOY_FAILED" not in out.stderr, out.stderr


@pytest.mark.skipif(not (BASH and GIT), reason="needs bash and git")
@pytest.mark.parametrize("status_rc", [1, 2])
def test_a_status_refusal_stops_the_start(tmp_path, status_rc):
    log, script = _first_deploy_script(tmp_path, _committed(tmp_path), status_rc=status_rc)
    out = _bash(script, env=_env(tmp_path))
    assert out.returncode != 0 and f"exited {status_rc}" in out.stderr, out.stderr
    assert "cmd_deploy" not in log.read_text(encoding="utf-8")


def test_cmd_start_runs_the_first_deploy_only_on_the_local_kit_after_the_compose():
    text = DEV_SH.read_text(encoding="utf-8")
    start = text[text.index("cmd_start() {"):]
    start = start[:start.index("\n}\n")]
    assert re.search(r"^\s*KIT_LOCAL_START=1\b", start, re.MULTILINE)
    call = start.index("kit_first_deploy")
    assert start.index("dc up -d --build $recreate") < call
    line = start[start.rfind("\n", 0, call):start.index("\n", call)]
    assert "KIT_LOCAL_START" in line, line
    # Only the local kit branch sets it (never --platform, never IBEX_MODE=remote).
    kit = start[start.index("if ibex_use_local; then"):start.index('info "IBEX_MODE=remote')]
    assert "KIT_LOCAL_START=1" in kit
