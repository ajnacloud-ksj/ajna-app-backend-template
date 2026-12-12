"""`./dev.sh db-setup` (cmd_db_setup) under `set -euo pipefail`.

db-setup is DEPLOY-actor work (contract section 14 (a)): the SDK's provision CLI runs the app's own
`_provision` in-process as the deploy actor, in the ONE-SHOT compose service `deploy`, which alone
mounts the app's deploy kit key (the running backend has only its runtime key). The runtime actor is never used (the SDK refuses it in token-only mode), there is no
sign-in, and setup is marked done ONLY on a reported `"status": "ok"`.

On the kit path (the local data service, IBEX_MODE local or auto) dev.sh runs NO db-setup: the
kit's runner runs db_setup after the cockpit installs the app (13f attempt 3: dev.sh's own run
came before the install and always failed with AUTH_NOT_INSTALLED). `./dev.sh db-setup` there is
refused by name (DB_SETUP_IS_THE_RUNNERS) in one line. Outside the kit (IBEX_MODE=remote) it is
unchanged; the harness below runs that mode unless a test names another.

The real functions are extracted from dev.sh and run in bash with a fake `dc` (the compose call)
and a fake `kit_local`, so no container, data service or network is needed.
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

DEV_SH = Path(__file__).resolve().parent.parent / "dev.sh"
BASH = shutil.which("bash")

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
            "IBEX_DATA_HOST=ibexapi.kit.test; "
            "KIT_APP_ADMIN_KEY_IN_KIT_LOCAL=/ajna-local/ibex_admin_key; }")

TOOLS = ("grep", "awk", "cut", "tr", "sed", "tail", "touch", "cat")

pytestmark = [pytest.mark.no_sdk, pytest.mark.skipif(BASH is None, reason="needs bash")]



def _function(name: str) -> str:
    text = DEV_SH.read_text(encoding="utf-8")
    match = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", text, re.M | re.S)
    assert match, f"dev.sh defines no {name}"
    return match.group(0)


def _db_setup_runners_line() -> str:
    """dev.sh's one line for the kit path (a constant, so start and db-setup say the same)."""
    text = DEV_SH.read_text(encoding="utf-8")
    match = re.search(r"^DB_SETUP_RUNNERS_LINE=.*$", text, re.M)
    assert match, "dev.sh defines no DB_SETUP_RUNNERS_LINE"
    return match.group(0)


def _bin(tmp_path: Path) -> Path:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for tool in TOOLS:
        (bindir / tool).symlink_to(str(shutil.which(tool)))
    return bindir


def _run(tmp_path: Path, answer, env_lines: str = "TENANT_ID=acme\nAPP_NAME=acme-app\n",
         deploy_key: bool = True, cli_rc: int = 0, plain: bool = False,
         healthy: bool = True, ibex_mode: str = "remote"):
    """Run cmd_db_setup. ``answer`` is the provision CLI's JSON line (a dict), or None for none."""
    env_file = tmp_path / ".env"
    # The app's id is the committed .ajna/app-name, never .env: split the APP_NAME line out.
    app_name = re.search(r"^APP_NAME=(.*)$", env_lines, re.M).group(1)
    env_file.write_text(re.sub(r"^APP_NAME=.*\n", "", env_lines, flags=re.M), encoding="utf-8")
    app_file = tmp_path / "app-name"
    app_file.write_text(f"# the registry id\n{app_name}\n", encoding="utf-8")
    marker = tmp_path / ".db_setup_done"
    calls = tmp_path / "dc.log"
    line = json.dumps(answer) if answer is not None else ""
    local = tmp_path / "local"
    (local / "kit" / "acme-app").mkdir(parents=True)
    if deploy_key:
        (local / "kit" / "acme-app" / "deploy.pem").write_text("k", encoding="utf-8")
    script = "\n".join([
        "set -euo pipefail",
        'info() { echo "INFO $*"; }', 'warn() { echo "WARN $*"; }', 'error() { echo "ERROR $*" >&2; }',
        KIT_STUB, "PORT_BACKEND=8000; BACKEND_WAIT_S=2; sleep() { :; }",
        "kit_deploy_env() { :; }",   # its own tests: test_dev_sh_local.py
        # The fake backend health check (curl): healthy or never healthy.
        f"curl() {{ return {0 if healthy else 7}; }}",
        f'BACKEND_ENV="{env_file}"; APP_NAME_FILE="{app_file}"; SETUP_MARKER="{marker}"; KIT_KEYS_DIR="{local}"',
        f"IBEX_MODE={ibex_mode}" if ibex_mode else "unset IBEX_MODE",
        # The fake compose call logs its arguments and prints the provision CLI's answer.
        f"dc() {{ printf '%s\\n' \"$*\" >> \"{calls}\"; printf '%s\\n' '{line}'; return {cli_rc}; }}",
        _function("_env_val"), _function("kit_app"), _function("kit_origin_secret"),
        _function("backend_health"), _function("wait_backend"),
        _function("ibex_use_local"), _db_setup_runners_line(), _function("cmd_db_setup"),
        # plain: called as dev.sh calls it (a plain command, so `set -e` is live inside it; an
        # `if` would switch it off); the process exit code is then the result.
        'cmd_db_setup; echo "RC=0"' if plain else
        'cmd_db_setup', 'echo "RC=0"',
    ])
    out = subprocess.run([str(BASH), "-c", script], capture_output=True, text=True, timeout=30,
                         env={"PATH": str(_bin(tmp_path)), "HOME": str(tmp_path)})
    logged = calls.read_text(encoding="utf-8").splitlines() if calls.exists() else []
    return out, marker, logged


OK = {"status": "ok", "tenant": "acme", "tables_total": 30, "result": {"failed_tables": []}}


def test_success_runs_the_provision_cli_in_the_one_shot_deploy_service(tmp_path):
    out, marker, calls = _run(tmp_path, OK)
    assert "RC=0" in out.stdout, out.stdout + out.stderr
    assert marker.exists()
    assert len(calls) == 1, calls
    assert calls[0] == ("run --rm --no-deps -T deploy python -m ajna_cloud.provision_cli "
                        "--handler src.app:lambda_handler --tenant acme --action db_setup")


@pytest.mark.parametrize("answer", [
    {"status": "error", "error": "db_setup failed: status=200 failures=1"},
    {"status": "error", "error": "AUTH_ACTOR_REQUIRED"},
    None,   # no answer at all (the container is down, the CLI crashed)
])
def test_a_failed_setup_is_loud_and_leaves_no_marker(tmp_path, answer):
    out, marker, _ = _run(tmp_path, answer)
    assert "RC=0" not in out.stdout, out.stdout + out.stderr
    assert "db-setup did not report success" in out.stderr
    assert not marker.exists()


def test_no_deploy_key_is_an_error_and_runs_nothing(tmp_path):
    out, marker, calls = _run(tmp_path, OK, deploy_key=False)
    assert "RC=0" not in out.stdout, out.stdout + out.stderr
    assert "No deploy kit key" in out.stderr
    assert calls == [] and not marker.exists()


def test_a_missing_tenant_is_named_and_runs_nothing(tmp_path):
    out, marker, calls = _run(tmp_path, OK, env_lines="APP_NAME=acme-app\n")
    assert "RC=0" not in out.stdout, out.stdout + out.stderr
    assert "TENANT_ID not set" in out.stdout
    assert calls == [] and not marker.exists()


def test_db_setup_never_signs_in_and_never_uses_the_runtime_actor():
    body = _function("cmd_db_setup")
    assert "Authorization" not in body and "/auth/" not in body
    assert '"_provision": {' not in body          # the old runtime-actor call
    assert "run --rm --no-deps -T deploy" in body and " exec " not in body   # never the backend


def test_a_cli_that_exits_1_is_reported_not_a_silent_exit(tmp_path):
    """The provision CLI exits 1 on a failed setup. Under `set -euo pipefail` the answer must
    still be printed and judged: dev.sh must not end silently in the assignment."""
    failed = {"status": "error", "error": "db_setup failed: status=200 failures=61"}
    out, marker, calls = _run(tmp_path, failed, cli_rc=1, plain=True)
    assert out.returncode == 1 and "RC=0" not in out.stdout, out.stdout + out.stderr
    assert "failures=61" in out.stdout                  # the answer line was printed
    assert "db-setup did not report success" in out.stderr
    assert len(calls) == 1 and not marker.exists()


@pytest.mark.parametrize("env_lines, app", [
    ("TENANT_ID=acme\nAPP_PREFIX=acme-app\n", "acmeapp"),   # APP_PREFIX is never the id
    ("TENANT_ID=acme\n", "acmeapp"),
])
def test_the_kit_app_is_the_registry_id_from_the_committed_file(tmp_path, env_lines, app):
    env_file = tmp_path / ".env"
    env_file.write_text(env_lines, encoding="utf-8")
    app_file = tmp_path / "app-name"
    app_file.write_text("acmeapp\n", encoding="utf-8")
    script = "\n".join(["set -euo pipefail", f'BACKEND_ENV="{env_file}"', f'APP_NAME_FILE="{app_file}"',
                        _function("_env_val"), _function("kit_app"), "kit_app"])
    out = subprocess.run([str(BASH), "-c", script], capture_output=True, text=True, timeout=30,
                         env={"PATH": str(_bin(tmp_path)), "HOME": str(tmp_path)})
    assert out.returncode == 0 and out.stdout.strip() == app, out.stdout + out.stderr


def test_db_setup_waits_for_the_backend_and_an_unhealthy_one_is_an_error(tmp_path):
    """A restart returns before local_start.sh has installed the SDK and the bricks; db-setup
    must wait for GET /health, and a backend that never answers stops it (no CLI call)."""
    out, marker, calls = _run(tmp_path, OK, healthy=False)
    assert "RC=0" not in out.stdout, out.stdout + out.stderr
    assert "not healthy on http://localhost:8000/health after 2s" in out.stderr
    assert calls == [] and not marker.exists()


def test_the_backend_wait_uses_the_apps_own_health_route():
    assert "until backend_health" in _function("wait_backend")
    body = _function("backend_health")
    # The address the backend publishes on: loopback by default, the tailnet address in the
    # remote-platform mode (AJNA_BIND_ADDR).
    assert '"http://${AJNA_BIND_ADDR:-localhost}:$PORT_BACKEND/health"' in body
    assert "/v1/health" not in DEV_SH.read_text(encoding="utf-8")   # the route no app serves



@pytest.mark.parametrize("ibex_mode", ["local", "auto", ""])   # "": unset, the default (auto)
def test_on_the_kit_path_db_setup_is_refused_by_name_in_one_line(tmp_path, ibex_mode):
    """The kit's runner owns db_setup (after the cockpit install): dev.sh runs nothing."""
    out, marker, calls = _run(tmp_path, OK, ibex_mode=ibex_mode)
    assert out.returncode != 0 and "RC=0" not in out.stdout, out.stdout + out.stderr
    errors = [ln for ln in out.stderr.splitlines() if ln.startswith("ERROR")]
    assert len(errors) == 1, out.stderr
    assert errors[0].startswith("ERROR DB_SETUP_IS_THE_RUNNERS:"), errors
    assert "runner" in errors[0] and "install" in errors[0]
    assert calls == [] and not marker.exists()


def test_outside_the_kit_db_setup_is_unchanged(tmp_path):
    out, marker, calls = _run(tmp_path, OK, ibex_mode="remote")
    assert "RC=0" in out.stdout and marker.exists() and len(calls) == 1, out.stdout + out.stderr
    assert "DB_SETUP_IS_THE_RUNNERS" not in out.stderr


def test_start_on_the_kit_path_runs_no_db_setup_and_says_so_once():
    start = _function("cmd_start")
    local = start[start.index("    if ibex_use_local; then"):]
    local = local[:local.index("    else\n")]
    assert "_FIRST_START=0" in local, "the kit path must never auto-run db-setup"
    assert local.count("DB_SETUP_RUNNERS_LINE") == 1, "one line, from the shared constant"
    # Outside the kit the first-start run is unchanged.
    assert 'if [ "${_FIRST_START:-0}" = "1" ]; then' in start and "if cmd_db_setup; then" in start


def test_the_shared_line_names_the_runner_and_the_install():
    line = _db_setup_runners_line()
    assert "runner" in line and "install" in line and "db_setup" in line
