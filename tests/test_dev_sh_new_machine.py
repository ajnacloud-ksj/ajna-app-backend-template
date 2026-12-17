"""A new machine: one ``./dev.sh start --local`` reaches a running, provisioned app.

On a kit the app's settings come from the kit (runtime.env from the render, the ports, the keys), so
a missing .env is made from .env.example and the start goes on: no hand-edited value is needed. A
value in the example that is still a placeholder ({{...}} or <...>) would reach the app as if it
were real, so it is refused by name (KIT_ENV_EXAMPLE_PLACEHOLDER). The remote mode keeps its
refusal: there a person must supply the real values (./dev.sh setup).

Stopping one app never stops the kit's shared data cells (template #111): ``./dev.sh stop`` stops
the app's own compose project only; the cells stop only through the kit's down.sh.

The real dev.sh functions are extracted and run in bash; every other function they call is a fake
that logs its name, as tests/test_dev_sh_local.py does.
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

EXAMPLE = "ENVIRONMENT=development\nAPP_NAME=acme\n# a comment {{not-a-value}}\nPORT=8000\n"
UI_EXAMPLE = "VITE_APP_NAME=acme\n"


def _text() -> str:
    return DEV_SH.read_text(encoding="utf-8")


def _function(name: str) -> str:
    match = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", _text(), re.MULTILINE | re.DOTALL)
    assert match, f"dev.sh defines no {name}"
    return match.group(0)


def _defined() -> set[str]:
    """The functions of dev.sh and of dev_dx.sh (status, logs, doctor, the summary box), which it sources."""
    text = _text() + (ROOT / "dev_dx.sh").read_text(encoding="utf-8")
    return set(re.findall(r"^([a-z_][a-z0-9_]*)\(\) \{", text, re.MULTILINE))


def _fakes(body: str, real: tuple[str, ...]) -> list[str]:
    """A logging fake for every dev.sh function the body calls, except the real ones."""
    called = {w for w in re.findall(r"\b([a-z_][a-z0-9_]*)\b", body) if w in _defined()}
    return [f'{n}() {{ echo "{n} $*" >> "$CALLS"; }}' for n in sorted(called - set(real))]


def _machine(tmp_path: Path, example: str = EXAMPLE, ui_example: str | None = UI_EXAMPLE) -> Path:
    """A clean checkout: .env.example only (no .env, .dev_ports, .db_setup_done or .local)."""
    app = tmp_path / "acme-backend"
    app.mkdir()
    (app / ".env.example").write_text(example, encoding="utf-8")
    ui = tmp_path / "acme-ui"
    ui.mkdir()
    if ui_example is not None:
        (ui / ".env.example").write_text(ui_example, encoding="utf-8")
    return app


def _head(app: Path, tmp_path: Path) -> list[str]:
    ui = tmp_path / "acme-ui"
    return [
        "set -euo pipefail", 'info() { echo "INFO $*"; }', 'warn() { echo "WARN $*" >&2; }',
        'error() { echo "ERROR $*" >&2; }', 'PROJECT_NAME="acme"', f'SCRIPT_DIR="{app}"',
        # A kit start in a checkout with no developer session (dev_session.sh is not loaded).
        "dev_session_active() { return 1; }", "dev_session_forget_stopped() { :; }",
        f'BACKEND_ENV="{app}/.env"', f'BACKEND_ENV_EXAMPLE="{app}/.env.example"',
        f'UI_DIR="{ui}"', f'UI_ENV="{ui}/.env"', f'UI_ENV_EXAMPLE="{ui}/.env.example"',
        f'SETUP_MARKER="{app}/.db_setup_done"', 'DB_SETUP_RUNNERS_LINE="db setup"',
        # What the faked steps before the compose (kit_names, ...) would have set, and the colours.
        "PORT_BACKEND=8000", "NC=", "CYAN=", "IBEX_DATA_URL=https://ibexapi.kit.test",
        "KIT_APP_CELL_N=1", "KIT_PORT_CELL1_S3=9005", "KIT_PORT_CELL1_CONSOLE=9006",
        "KIT_PORT_RUNNER=8700", "KIT_APP_PROJECT=acme-main", "APP_REPOS=(fake)", f'AJNA_SDK_PATH="{tmp_path}/sdk"',
    ]


def _bash(lines: list[str], tmp_path: Path, **env):
    calls = tmp_path / "calls"
    full = {"PATH": "/usr/bin:/bin:/usr/local/bin", "HOME": str(tmp_path), "CALLS": str(calls), **env}
    out = subprocess.run([BASH, "-c", "\n".join(lines)], capture_output=True, text=True,
                         timeout=60, env=full, check=False)
    return out, (calls.read_text(encoding="utf-8") if calls.exists() else "")


def _check_env(tmp_path: Path, app: Path, **env):
    lines = _head(app, tmp_path) + [_function("ibex_use_local"), _function("env_placeholders"), _function("check_env"),
                                    "check_env", 'echo "AFTER check_env"']
    return _bash(lines, tmp_path, **env)


# --- a new machine: the kit-mode start goes on --------------------------------------------------

@needs_bash
def test_a_kit_start_on_a_new_machine_reaches_the_compose_and_the_first_deploy(tmp_path):
    app = _machine(tmp_path)
    start = _function("cmd_start")
    lines = (_head(app, tmp_path) + _fakes(start, ("check_env", "ibex_use_local"))
             + [_function("ibex_use_local"), _function("env_placeholders"), _function("check_env"), start, "cmd_start --local"])
    out, calls = _bash(lines, tmp_path)
    assert out.returncode == 0, out.stderr
    assert "dc up -d --build" in calls, calls
    assert "kit_first_deploy" in calls, calls
    assert calls.index("dc up") < calls.index("kit_first_deploy"), calls
    assert (app / ".env").read_text(encoding="utf-8") == EXAMPLE
    assert (tmp_path / "acme-ui" / ".env").read_text(encoding="utf-8") == UI_EXAMPLE


@needs_bash
@pytest.mark.parametrize("mode", [None, "local", "auto"])
def test_kit_mode_makes_the_env_files_from_the_examples_and_goes_on(tmp_path, mode):
    app = _machine(tmp_path)
    out, _ = _check_env(tmp_path, app, **({"IBEX_MODE": mode} if mode else {}))
    assert out.returncode == 0, out.stderr
    assert "AFTER check_env" in out.stdout
    assert (app / ".env").read_text(encoding="utf-8") == EXAMPLE
    assert (tmp_path / "acme-ui" / ".env").read_text(encoding="utf-8") == UI_EXAMPLE


@needs_bash
def test_kit_mode_without_a_ui_example_still_goes_on(tmp_path):
    app = _machine(tmp_path, ui_example=None)
    out, _ = _check_env(tmp_path, app, IBEX_MODE="local")
    assert out.returncode == 0, out.stderr
    assert not (tmp_path / "acme-ui" / ".env").exists()


@needs_bash
@pytest.mark.parametrize("line,key", [
    ("IBEX_API_URL={{ibex-api-url}}", "IBEX_API_URL"),
    ("GOOGLE_API_KEY=<YOUR_GOOGLE_API_KEY>", "GOOGLE_API_KEY"),
    ("AWS_REGION= {{aws-region}} ", "AWS_REGION"),
    # Never a seed token (app-name ...): the seed renders it into the app's real name.
    ('TENANT_ID="{{tenant-name}}"', "TENANT_ID"),
])
def test_a_placeholder_in_the_example_is_refused_by_name(tmp_path, line, key):
    app = _machine(tmp_path, example=EXAMPLE + line + "\n")
    out, _ = _check_env(tmp_path, app, IBEX_MODE="local")
    assert out.returncode != 0
    assert "AFTER check_env" not in out.stdout
    assert f"KIT_ENV_EXAMPLE_PLACEHOLDER: {key}" in out.stderr, out.stderr
    assert str(app / ".env") in out.stderr, out.stderr


@needs_bash
def test_a_placeholder_in_the_ui_example_is_refused_by_name(tmp_path):
    app = _machine(tmp_path, ui_example="VITE_API_URL={{api-url}}\n")
    out, _ = _check_env(tmp_path, app, IBEX_MODE="local")
    assert out.returncode != 0
    assert "KIT_ENV_EXAMPLE_PLACEHOLDER: VITE_API_URL" in out.stderr, out.stderr


@needs_bash
@pytest.mark.parametrize("line", ["LANGSMITH_API_KEY=", "CORS_ALLOWED_ORIGINS=http://a<b",
                                  "NOTE=a {{ b", "# GOOGLE_API_KEY=<YOUR_GOOGLE_API_KEY>"])
def test_an_empty_value_or_a_comment_is_not_a_placeholder(tmp_path, line):
    app = _machine(tmp_path, example=EXAMPLE + line + "\n")
    out, _ = _check_env(tmp_path, app, IBEX_MODE="local")
    assert out.returncode == 0, out.stderr


@needs_bash
def test_an_existing_env_is_never_replaced_or_scanned(tmp_path):
    app = _machine(tmp_path, example=EXAMPLE + "IBEX_API_URL={{ibex-api-url}}\n")
    (app / ".env").write_text("MINE=1\n", encoding="utf-8")
    (tmp_path / "acme-ui" / ".env").write_text("UI_MINE=1\n", encoding="utf-8")
    out, _ = _check_env(tmp_path, app, IBEX_MODE="local")
    assert out.returncode == 0, out.stderr
    assert (app / ".env").read_text(encoding="utf-8") == "MINE=1\n"


# --- the remote mode keeps its refusal ----------------------------------------------------------

@needs_bash
def test_remote_mode_on_a_new_machine_still_asks_for_setup(tmp_path):
    app = _machine(tmp_path)
    out, _ = _check_env(tmp_path, app, IBEX_MODE="remote")
    assert out.returncode == 1
    assert "./dev.sh setup" in out.stderr
    assert (app / ".env").exists()


@needs_bash
def test_a_remote_platform_start_on_a_new_machine_still_asks_for_setup(tmp_path):
    app = _machine(tmp_path)
    out, _ = _check_env(tmp_path, app, AJNA_PLATFORM_HOST="box.example.test")
    assert out.returncode == 1
    assert "./dev.sh setup" in out.stderr


# --- stop never stops the kit's shared cells (#111) ---------------------------------------------

def _stop(tmp_path: Path, *args: str):
    app = _machine(tmp_path)
    stop = _function("cmd_stop")
    lines = _head(app, tmp_path) + _fakes(stop, ()) + [stop, "cmd_stop " + " ".join(args)]
    return _bash(lines, tmp_path, IBEX_BASE="/kit-base")


@needs_bash
def test_stop_stops_only_the_apps_own_project(tmp_path):
    out, calls = _stop(tmp_path)
    assert out.returncode == 0, out.stderr
    assert "dc down" in calls, calls
    assert "ibex_stop" not in calls, calls


@needs_bash
def test_stop_names_the_kits_command_for_the_shared_cells(tmp_path):
    out, _ = _stop(tmp_path)
    said = out.stdout + out.stderr
    assert "/kit-base/ajna-cloud-bricks/local/down.sh" in said, said


@needs_bash
def test_stopping_one_service_never_touches_the_cells(tmp_path):
    out, calls = _stop(tmp_path, "backend")
    assert out.returncode == 0, out.stderr
    assert "dc stop backend" in calls and "ibex_stop" not in calls, calls


def test_only_reset_db_removes_the_cells_containers():
    callers = [m.group(1) for m in re.finditer(r"^([a-z_]+)\(\) \{\n(?:(?!^\}).*\n)*?.*\bibex_stop\b",
                                               _text(), re.MULTILINE)]
    assert callers == ["cmd_reset_db"], callers


def test_this_file_holds_no_seed_token():
    """The seed (ajna-app-infra github_seed.py) renders its tokens in every app's copy of this file,
    so a test case built on one turns into a real value there and fails in every app (TA, 2026-12-09)."""
    seed = ("{{" + "app-name}}", "{{" + "APP_NAME}}", "{{" + "tenant-id}}")
    text = Path(__file__).read_text(encoding="utf-8")
    assert not [s for s in seed if s in text]
