"""dev.sh takes every kit name from the kit's table, never from a constant (bricks #309 / #319).

On a kit, ``ajna-cloud-bricks local/scripts/kit_instance.py --shell --app <app>`` prints the
names of the app's kit instance: the compose project, the ports, the app's data CELL (from the
kit's runner record, ``data_region``: Taksha's is local-2) and that cell's URLs, the key folder
and the cell's admin-key file. dev.sh reads only those. Nothing has a default: KIT_INSTANCE,
IBEX_BASE and the script are required, and a missing setting is refused by name (no fallback to
cell 1, the old host.docker.internal:9000, .dev_ports or a probed free port).

The real dev.sh functions are extracted and run in bash with a fake kit_instance.py and a fake
kit_local (adapted from takshaai-da's draft), as tests/test_dev_sh_local.py does.
"""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.no_sdk

ROOT = Path(__file__).resolve().parent.parent
DEV_SH = ROOT / "dev.sh"
BASH = shutil.which("bash") or ""
needs_bash = pytest.mark.skipif(not BASH, reason="needs bash")

#: What kit_instance.py --shell --app takshaai prints for KIT_INSTANCE=main (bricks #319).
TAKSHA = {
    "KIT_INSTANCE": "main", "KIT_PROJECT": "ajna-main", "KIT_ZONE": "main.kit.test",
    # The LIVE kit's door zone (before #309: the kit's base zone, not the instance zone above).
    "KIT_DOOR_ZONE": "kit.test",
    "KIT_STATE_DIR": "/kit-state/main",
    "KIT_CELL1_ID": "local:dev:local-1", "KIT_CELL1_PROJECT": "ibex-main-local-1",
    "KIT_CELL1_NETWORK": "ibex-main-local-1_default", "KIT_CELL1_CONTAINER_PREFIX": "ibex-main-local-1-",
    "KIT_CELL2_ID": "local:dev:local-2", "KIT_CELL2_PROJECT": "ibex-main-local-2",
    "KIT_CELL2_NETWORK": "ibex-main-local-2_default", "KIT_CELL2_CONTAINER_PREFIX": "ibex-main-local-2-",
    "KIT_APP": "takshaai", "KIT_APP_PROJECT": "takshaai-main", "KIT_APP_NETWORK": "takshaai-main_default",
    "KIT_APP_CONTAINER_PREFIX": "takshaai-main-", "KIT_APP_PORT_BACKEND": "8802",
    "KIT_APP_PORT_UI": "8803", "KIT_APP_CELL": "local-2", "KIT_APP_CELL_ID": "local:dev:local-2",
    "KIT_APP_CELL_PORT_API": "9100", "KIT_APP_DATA_URL": "https://ibexapi-local-2.main.kit.test",
    "KIT_APP_DATA_URL_HOST": "http://127.0.0.1:9100",
    "KIT_APP_DATA_URL_CONTAINER": "http://ibex-main-local-2-fastapi:8000",
}
#: Every name dev.sh needs: each one missing is refused by name.
NEEDED = ("KIT_APP_PROJECT", "KIT_APP_PORT_BACKEND", "KIT_APP_PORT_UI", "KIT_APP_CELL_ID",
          "KIT_APP_CELL", "KIT_APP_CELL_PORT_API", "KIT_APP_DATA_URL_HOST", "KIT_KEYS_DIR",
          "KIT_APP_ADMIN_KEY_FILE", "KIT_ZONE", "KIT_DOOR_ZONE", "KIT_CERTS_DIR")


def _text() -> str:
    return DEV_SH.read_text(encoding="utf-8")


def _function(name: str) -> str:
    match = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", _text(), re.MULTILINE | re.DOTALL)
    assert match, f"dev.sh defines no {name}"
    return match.group(0)


def _bricks(tmp_path: Path, values: dict | None, rc: int = 0, err: str = "",
            legacy_rc: int = 0, legacy_err: str = "") -> Path:
    """$IBEX_BASE with a fake ajna-cloud-bricks/local/scripts/kit_instance.py."""
    base = tmp_path / "ibex"
    scripts = base / "ajna-cloud-bricks" / "local" / "scripts"
    scripts.mkdir(parents=True)
    lines = "".join(f"print('export {k}={v}')\n" for k, v in (values or {}).items())
    (scripts / "kit_instance.py").write_text(
        "import os, sys\n"
        "open(os.environ['ARGS_LOG'], 'a').write(' '.join(sys.argv[1:])"
        " + ' KIT_INSTANCE=' + os.environ.get('KIT_INSTANCE', '<unset>') + '\\n')\n"
        "if sys.argv[1:2] == ['--refuse-legacy']:\n"
        # A live pre-#309 KIT is reported only WITHOUT --app-only (the kit-level check).
        "    if '--app-only' not in sys.argv:\n"
        "        sys.stderr.write('KIT_LEGACY_NAMES: ibex-local-fastapi ajna-local-proxy-1\\n'); sys.exit(3)\n"
        f"    sys.stderr.write({legacy_err!r}); sys.exit({legacy_rc})\n"
        + (f"sys.stderr.write({err!r}); sys.exit({rc})\n" if rc else lines), encoding="utf-8")
    return base


def _values(tmp_path: Path, **change) -> dict:
    keys = tmp_path / "keys"
    keys.mkdir(exist_ok=True)
    certs = tmp_path / "kit-certs"
    certs.mkdir(exist_ok=True)
    v = dict(TAKSHA, KIT_KEYS_DIR=str(keys), KIT_APP_ADMIN_KEY_FILE=str(keys / "ibex_admin_key.local-2"),
             KIT_CERTS_DIR=str(certs))
    v.update(change)
    return {k: x for k, x in v.items() if x is not None}


FUNCS = ("require_ibex_base", "kit_cell_pre309", "ui_local_url", "dc_ibex", "_env_val", "_set_env_kv", "_unset_env_kv", "kit_app", "kit_names", "kit_local",
         "kit_admin_key", "kit_env_lines", "kit_setup", "kit_refuse_legacy")


def _run(tmp_path: Path, body: str, values: dict | None = None, *, rc: int = 0, err: str = "",
         legacy_rc: int = 0, legacy_err: str = "", kit_instance: str | None = "main",
         ibex_base: bool = True, script: bool = True):
    values = _values(tmp_path) if values is None else values
    base = _bricks(tmp_path, values, rc, err, legacy_rc, legacy_err)
    if not script:
        (base / "ajna-cloud-bricks" / "local" / "scripts" / "kit_instance.py").unlink()
    env_file = tmp_path / ".env"
    env_file.write_text("APP_NAME=takshaai\nIBEX_CELL_ID=local:dev:local-1\n", encoding="utf-8")
    compose = tmp_path / "docker-compose.local.yml"
    compose.write_text("    args:\n        BASE_IMAGE: ghcr.io/x/ajna-lambda-base:py312-6.0.0\n")
    calls = tmp_path / "docker.calls"
    text = _text()
    lines = [
        "set -euo pipefail", "info() { :; }", 'warn() { echo "WARN $*" >&2; }',
        'error() { echo "ERROR $*" >&2; }', f'BACKEND_ENV="{env_file}"', f'COMPOSE_FILE="{compose}"',
        f'AJNA_SDK_PATH="{tmp_path}/sdk"', 'PROJECT_NAME="takshaai"',
        f'IBEX_LAMBDA_PATH="{tmp_path}/idl"', f'IBEX_COMPOSE_FILE="{tmp_path}/idl/docker-compose.local.yml"',
        # docker is faked: kit_local's `docker run` is logged; its stdout is what kit_local prints.
        (f'docker() {{ echo "docker $*" >> "{calls}"; case " $* " in '
         '*" admin-key "*) echo ibx_admin_test;; '
         '*" env "*) printf "AJNA_WORKLOAD_PROOF=kit\\nIBEX_CELL_ID=local:dev:local-2\\nAPP_NAME=takshaai\\n";; '
         "esac; }"),
        re.search(r"^KIT_ENV_NAMES=.*$", text, re.MULTILINE).group(0),
    ]
    if ibex_base:
        lines.append(f'IBEX_BASE="{base}"')
    lines += [re.search(r"^KIT_INSTANCE_PY=.*$", text, re.MULTILINE).group(0),
              re.search(r"^KIT_NAMES_NEEDED=.*$", text, re.MULTILINE).group(0)]
    lines += [_function(f) for f in FUNCS] + [body]
    env = {"PATH": "/usr/bin:/bin:/usr/local/bin", "ARGS_LOG": str(tmp_path / "ki.args"),
           "HOME": str(tmp_path)}
    if kit_instance is not None:
        env["KIT_INSTANCE"] = kit_instance
    out = subprocess.run([BASH, "-c", "\n".join(lines)], capture_output=True, text=True,
                         timeout=60, env=env, check=False)
    log = calls.read_text(encoding="utf-8") if calls.exists() else ""
    ki_args = (tmp_path / "ki.args").read_text() if (tmp_path / "ki.args").exists() else ""
    return out, log, ki_args, env_file.read_text(encoding="utf-8")


# --- the names come from the kit's table -----------------------------------------------------

@needs_bash
def test_the_cell_its_urls_and_the_ports_come_from_the_kit(tmp_path):
    shown = ("LOCAL=$IBEX_LOCAL_URL", "CONTAINER=$IBEX_CONTAINER_URL", "PORTS=$PORT_BACKEND/$PORT_UI",
             "CELLPROJ=$KIT_APP_CELL_PROJECT", "CELLPREFIX=$KIT_APP_CELL_CONTAINER_PREFIX",
             "CELLN=$KIT_APP_CELL_N", "KEY=$KIT_APP_ADMIN_KEY_IN_KIT_LOCAL")
    body = "kit_names\n" + "\n".join(f'echo "{line}"' for line in shown)
    out, _, ki_args, _ = _run(tmp_path, body)
    assert out.returncode == 0, out.stderr
    # The kit before #309 (13e's): the container reaches its cell through the host, on the cell's
    # API port; the cell runs under ibex-db-lambda #591's names for local-2.
    for want in ("LOCAL=http://127.0.0.1:9100", "CONTAINER=http://host.docker.internal:9100",
                 "PORTS=8802/8803", "CELLPROJ=ibex-db-local-2", "CELLPREFIX=ibex-local-2-", "CELLN=2",
                 "KEY=/ajna-local/ibex_admin_key.local-2"):
        assert want in out.stdout, (want, out.stdout)
    # The app's registry id from .env, and the kit instance passed through (never a default).
    assert ki_args.splitlines() == ["--shell --app takshaai KIT_INSTANCE=main"], ki_args


@needs_bash
def test_kit_instance_is_required(tmp_path):
    out, _, ki_args, _ = _run(tmp_path, "kit_names", kit_instance=None)
    assert out.returncode != 0 and "KIT_INSTANCE_MISSING" in out.stderr, out.stderr
    assert ki_args == ""                                   # the kit was never asked


@needs_bash
def test_ibex_base_is_required(tmp_path):
    out, _, _, _ = _run(tmp_path, "kit_names", ibex_base=False)
    assert out.returncode != 0 and "IBEX_BASE_MISSING" in out.stderr, out.stderr


@needs_bash
def test_a_missing_kit_instance_script_is_refused_by_name(tmp_path):
    out, _, _, _ = _run(tmp_path, "kit_names", script=False)
    assert out.returncode != 0 and "KIT_INSTANCE_SCRIPT_MISSING" in out.stderr, out.stderr
    assert "ajna-cloud-bricks/local/scripts/kit_instance.py" in out.stderr


@needs_bash
@pytest.mark.parametrize("missing", NEEDED)
def test_a_missing_kit_setting_is_refused_by_name(tmp_path, missing):
    out, _, _, _ = _run(tmp_path, 'kit_names; echo "CONTAINER=$IBEX_CONTAINER_URL"',
                        values=_values(tmp_path, **{missing: None}))
    assert out.returncode != 0
    assert missing in out.stderr, out.stderr
    assert "CONTAINER=" not in out.stdout          # no URL at all, so no fallback to cell 1


@needs_bash
def test_the_kits_own_refusal_stops_the_start(tmp_path):
    out, _, _, _ = _run(tmp_path, "kit_names", rc=2,
                        err="KIT_APP_CELL_UNDECLARED: takshaai has no data_region\n")
    assert out.returncode != 0
    assert "KIT_APP_CELL_UNDECLARED" in out.stderr and "kit_instance.py" in out.stderr


@needs_bash
def test_a_cell_that_is_not_in_the_instance_is_refused(tmp_path):
    out, _, _, _ = _run(tmp_path, "kit_names", values=_values(tmp_path, KIT_APP_CELL_ID="local:dev:local-7"))
    assert out.returncode != 0 and "KIT_APP_CELL_ID" in out.stderr, out.stderr


# --- the admin key: the cell's own file, inside the one mounted folder ------------------------

@needs_bash
def test_kit_local_mounts_the_kit_keys_folder(tmp_path):
    out, log, _, _ = _run(tmp_path, "kit_names; kit_admin_key")
    assert out.returncode == 0, out.stderr
    keys = tmp_path / "keys"
    assert f"-v {keys}:/ajna-local" in log, log
    assert "--dir /ajna-local" in log, log
    assert "--network" not in log, log          # the kit before #309: the cell is reached via the host


@needs_bash
def test_the_admin_key_is_the_cells_own_file(tmp_path):
    out, log, _, _ = _run(tmp_path, 'kit_names; kit_admin_key; echo "KEY=${IBEX_ADMIN_KEY:+set}"')
    assert out.returncode == 0, out.stderr
    assert "KEY=set" in out.stdout and "ibx_admin_test" not in out.stdout   # never printed
    assert "admin-key --admin-key-file /ajna-local/ibex_admin_key.local-2 --print" in log, log


@needs_bash
def test_an_admin_key_file_outside_the_kit_keys_folder_is_refused(tmp_path):
    values = _values(tmp_path, KIT_APP_ADMIN_KEY_FILE="/etc/elsewhere/ibex_admin_key.local-2")
    out, log, _, _ = _run(tmp_path, "kit_names; kit_admin_key", values=values)
    assert out.returncode != 0 and "KIT_APP_ADMIN_KEY_FILE" in out.stderr, out.stderr
    assert "admin-key" not in log                  # kit_local was never asked


@needs_bash
def test_an_admin_key_file_in_a_subfolder_of_the_keys_folder_is_refused(tmp_path):
    values = _values(tmp_path, KIT_APP_ADMIN_KEY_FILE=str(tmp_path / "keys" / "sub" / "k"))
    out, _, _, _ = _run(tmp_path, "kit_names", values=values)
    assert out.returncode != 0 and "KIT_APP_ADMIN_KEY_FILE" in out.stderr, out.stderr


@needs_bash
def test_identities_and_env_name_the_apps_cell(tmp_path):
    out, log, _, env = _run(tmp_path, "kit_names; kit_setup")
    assert out.returncode == 0, out.stderr
    assert ("identities --app takshaai --cell local:dev:local-2 --admin-key-file "
            "/ajna-local/ibex_admin_key.local-2 --api-url http://host.docker.internal:9100") in log, log
    assert "env --app takshaai --cell local:dev:local-2" in log, log
    # The cell id comes from the kit's table (compose sets it); .env holds no second copy.
    assert "IBEX_CELL_ID" not in env, env
    assert "AJNA_WORKLOAD_PROOF=kit" in env


@needs_bash
def test_kit_local_naming_another_cell_is_refused(tmp_path):
    """kit_local's env must agree with the kit's table: two cell ids for one app are refused."""
    out, _, _, env = _run(tmp_path, "kit_names; kit_setup",
                          values=_values(tmp_path, KIT_APP_CELL_ID="local:dev:local-1",
                                         KIT_APP_ADMIN_KEY_FILE=str(tmp_path / "keys" / "ibex_admin_key")))
    assert out.returncode != 0 and "IBEX_CELL_ID" in out.stderr, out.stderr
    assert "AJNA_WORKLOAD_PROOF" not in env        # .env unchanged


# --- the kit before #309: its cells' fixed names, in ONE table -------------------------------

@needs_bash
def test_cell_2_starts_under_its_own_project_with_the_cell_2_overlay(tmp_path):
    out, log, _, _ = _run(tmp_path, "kit_names; dc_ibex up -d fastapi")
    assert out.returncode == 0, out.stderr
    idl = tmp_path / "idl"
    assert (f"docker compose -p ibex-db-local-2 -f {idl}/docker-compose.local.yml "
            f"-f {idl}/docker-compose.cell-local-2.yml up -d fastapi") in log, log


@needs_bash
def test_cell_1_starts_under_its_own_project_alone(tmp_path):
    keys = tmp_path / "keys"
    out, log, _, _ = _run(tmp_path, "kit_names; dc_ibex up -d fastapi", values=_values(
        tmp_path, KIT_APP_CELL="local-1", KIT_APP_CELL_ID="local:dev:local-1",
        KIT_APP_CELL_PORT_API="9000", KIT_APP_ADMIN_KEY_FILE=str(keys / "ibex_admin_key")))
    assert out.returncode == 0, out.stderr
    assert f"docker compose -p ibex-db-local -f {tmp_path}/idl/docker-compose.local.yml up -d fastapi" in log, log
    assert "cell-local-2" not in log


@needs_bash
def test_a_cell_the_kit_before_309_does_not_have_is_refused(tmp_path):
    out, _, _, _ = _run(tmp_path, "kit_names", values=_values(tmp_path, KIT_APP_CELL="local-3"))
    assert out.returncode != 0 and "KIT_APP_CELL=local-3" in out.stderr, out.stderr


# --- old stacks: refused by the kit, never deleted by dev.sh ---------------------------------

@needs_bash
def test_a_legacy_stack_stops_the_start_and_prints_the_kits_command(tmp_path):
    msg = "KIT_LEGACY_NAMES: old names: takshaai-backend-1. Delete them:\n  docker rm -f takshaai-backend-1\n"
    out, log, ki_args, _ = _run(tmp_path, "kit_names; kit_refuse_legacy; echo STARTED",
                                legacy_rc=3, legacy_err=msg)
    assert out.returncode != 0 and "STARTED" not in out.stdout
    assert "KIT_LEGACY_NAMES" in out.stderr and "docker rm -f takshaai-backend-1" in out.stderr
    assert "--refuse-legacy --app-only --old-project takshaai KIT_INSTANCE=main" in ki_args, ki_args
    assert log == ""                               # dev.sh ran no docker command at all


@needs_bash
def test_a_live_pre_309_kit_never_stops_an_app_start(tmp_path):
    """The app-only check names only the app's OWN old stack: tonight's kit still runs under the
    pre-#309 names (ibex-local-*, ajna-local*), and that must not stop an app's start."""
    out, _, _, _ = _run(tmp_path, "kit_names; kit_refuse_legacy; echo STARTED")
    assert out.returncode == 0 and "STARTED" in out.stdout, out.stderr
    assert "ibex-local-fastapi" not in out.stderr


@needs_bash
def test_a_clean_machine_passes_the_legacy_check(tmp_path):
    out, _, _, _ = _run(tmp_path, "kit_names; kit_refuse_legacy; echo STARTED")
    assert out.returncode == 0 and "STARTED" in out.stdout, out.stderr


def test_dev_sh_never_deletes_legacy_names_itself():
    """The kit module names the old resources and the delete command; dev.sh only prints it."""
    fn = _function("kit_refuse_legacy")
    assert not re.search(r"\b(rm|rmdir|docker\s+(rm|volume\s+rm|network\s+rm))\b", fn), fn


# --- no constant is left ---------------------------------------------------------------------

def test_no_fixed_kit_name_is_left_in_dev_sh():
    """The cells' fixed names (the kit before #309) live in ONE table, kit_cell_pre309; the host
    URL is built once, from the cell's port; nothing else names a cell, a port or a folder."""
    text = _text()
    for gone in (".dev_ports", "find_free_port", "_app_port_offset", "resolve_ports", "load_ports",
                 "AJNA_LOCAL_DIR", "local:dev:", "_ibex_port"):
        assert gone not in text, gone
    assert not re.search(r"\b9000\b", text)
    rest = text.replace(_function("kit_cell_pre309"), "")
    for name in ("ibex-local-", "ibex-db-local"):
        assert name not in rest, name
    assert re.findall(r"host\.docker\.internal[^\s\"]*", text) == ["host.docker.internal:$KIT_APP_CELL_PORT_API"]


def test_the_compose_takes_its_ports_and_zone_from_the_kit():
    compose = (ROOT / "docker-compose.local.yml").read_text(encoding="utf-8")
    assert "${KIT_APP_PORT_BACKEND:?" in compose and "${KIT_APP_PORT_UI:?" in compose
    assert "${KIT_DOOR_ZONE:?" in compose and "${KIT_APP_CELL_ID:?" in compose
    # The doors' zone, not the #309 instance zone (13f: the dev server refused the door).
    assert "${KIT_ZONE" not in compose
    for gone in ("PORT_BACKEND:-", "PORT_UI:-", "AJNA_LOCAL_ZONE:-"):
        assert gone not in compose, gone


def test_every_kit_flow_reads_the_names_before_the_admin_key():
    text = _text()
    for flow in re.finditer(r"^\s+kit_admin_key\b", text, re.MULTILINE):
        before = text[:flow.start()]
        assert re.search(r"^\s+kit_names\b", before, re.MULTILINE), "kit_admin_key before kit_names"


# --- the LIVE kit's door zone and CA (13f attempt 2) -------------------------------------------
# 13f: (1) PM's dev server refused https://plantmanager.localtest.me/ (403 "This host is not
# allowed"): the UI got KIT_ZONE (main.localtest.me, the #309 instance zone) while the kit serves
# its doors in KIT_DOOR_ZONE. (2) Every template backend mounted an EMPTY certs folder (the CA was
# looked for in KIT_STATE_DIR/certs, the #309 place) and its sign-in failed TLS to cockpit.<zone>.
# Both now come from the kit's table, and a missing CA is refused by name: no empty stand-in.

@needs_bash
def test_the_printed_door_is_in_the_door_zone(tmp_path):
    out, _, _, _ = _run(tmp_path, 'kit_names\necho "URL=$(ui_local_url)"')
    assert out.returncode == 0, out.stderr
    assert "URL=https://default.takshaai.kit.test" in out.stdout, out.stdout
    assert TAKSHA["KIT_ZONE"] not in out.stdout


def _dc_script(tmp_path: Path, certs: Path, platform: bool = False) -> str:
    local = tmp_path / "local"; (local / "kit" / "acme").mkdir(parents=True, exist_ok=True)
    (tmp_path / ".local").mkdir(exist_ok=True)
    return "\n".join([
        "set -euo pipefail", 'error() { echo "ERROR $*" >&2; }', "info() { :; }",
        f'SCRIPT_DIR="{tmp_path}"; KIT_KEYS_DIR="{local}"; PROJECT_NAME=acme; PLUGINS_DIR=/nope; '
        'COMPOSE_FILE=c.yml; UI_DIR=/nope; AJNA_SDK_PATH=/s; AJNA_BRICKS_PATH=/b; '
        f'PLATFORM_OVERLAY="{tmp_path}/.local/overlay.yml"',
        f'KIT_NAMES_LOADED=1; KIT_APP_PROJECT=acme-main; KIT_DOOR_ZONE=kit.test; KIT_CERTS_DIR="{certs}"; '
        "KIT_APP_PORT_BACKEND=8000; KIT_APP_PORT_UI=5173; KIT_APP_CELL_ID=local:dev:local-1",
        "PLATFORM_MODE=1" if platform else "PLATFORM_MODE=0",
        "kit_app() { echo acme; }", "local_pkg_version() { echo 0; }", "ui_lock_hash() { echo 0; }",
        'docker() { echo "CERTS=$AJNA_LOCAL_CERTS ZONE=$KIT_DOOR_ZONE"; }',
        _function("dc"), "dc config",
    ])


@needs_bash
def test_dc_mounts_the_kits_ca_folder_and_the_door_zone(tmp_path):
    certs = tmp_path / "kit-certs"; certs.mkdir()
    (certs / "ca-bundle.pem").write_text("-----BEGIN CERTIFICATE-----\n", encoding="utf-8")
    out = subprocess.run([BASH, "-c", _dc_script(tmp_path, certs)], capture_output=True, text=True,
                         timeout=30, env={"PATH": "/usr/bin:/bin"}, check=False)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == f"CERTS={certs} ZONE=kit.test"


@needs_bash
@pytest.mark.parametrize("bundle", ["missing", "empty"])
def test_a_local_kit_without_its_ca_bundle_is_refused_by_name(tmp_path, bundle):
    certs = tmp_path / "kit-certs"; certs.mkdir()
    if bundle == "empty":
        (certs / "ca-bundle.pem").write_text("", encoding="utf-8")
    out = subprocess.run([BASH, "-c", _dc_script(tmp_path, certs)], capture_output=True, text=True,
                         timeout=30, env={"PATH": "/usr/bin:/bin"}, check=False)
    assert out.returncode != 0 and "KIT_CA_BUNDLE_MISSING" in out.stderr, out.stderr
    assert str(certs / "ca-bundle.pem") in out.stderr
    assert "CERTS=" not in out.stdout                      # compose never ran


def test_the_empty_certs_stand_in_is_gone():
    text = _text()
    assert "no-certs" not in text
    assert "$KIT_STATE_DIR/certs" not in text


@needs_bash
@pytest.mark.parametrize("tls,want", [
    ("acme", "OK"), ("files", "REMOTE_PLATFORM_CA_NOT_DELIVERED"), ("", "AJNA_PLATFORM_TLS_MISSING"),
    ("self-signed", "must be acme or files")])
def test_remote_platform_mode_picks_its_ca_by_the_platforms_declared_tls(tmp_path, tls, want):
    """Remote mode never mounts the local kit's folder and never decides by a missing file: the
    remote kit's TLS mode decides. acme = public roots (an empty, named folder); files = the remote
    kit's own CA, not delivered here yet: refused by name (an empty mount would fail TLS)."""
    certs = tmp_path / "no-local-kit"                       # this machine runs no kit
    script = (f'AJNA_PLATFORM_TLS="{tls}"\n' if tls else "") + _dc_script(tmp_path, certs, platform=True)
    out = subprocess.run([BASH, "-c", script], capture_output=True, text=True, timeout=30,
                         env={"PATH": "/usr/bin:/bin"}, check=False)
    assert not certs.exists()
    if want == "OK":
        assert out.returncode == 0, out.stderr
        assert out.stdout.strip() == f"CERTS={tmp_path}/.local/remote-platform-public-tls ZONE=kit.test"
    else:
        assert out.returncode != 0 and want in out.stderr, out.stderr
        assert "CERTS=" not in out.stdout                  # compose never ran
