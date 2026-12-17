"""The developer experience of dev.sh (dev_dx.sh): status, logs, doctor, the summary box, and the
terminal line for the important prompts.

Pain seen live on 2026-12-12 (a freelancer on Linux/Intel): the match number was lost behind a
pipe, nobody could tell the mode, the URL or the backend's health, the errors were spread over
several containers' logs, and kit values in .env reached the developer mode.

The real functions of dev_dx.sh run in bash. Docker is a fake on PATH that answers from files.
"""
from __future__ import annotations

import os
import re
import secrets
import shutil
import subprocess
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.no_sdk

ROOT = Path(__file__).resolve().parent.parent
DX_SH = ROOT / "dev_dx.sh"
BASH = shutil.which("bash") or ""
needs_bash = pytest.mark.skipif(not BASH, reason="needs bash")

# The fake docker: each call answers from a file in $FAKE (missing file: exit 1).
FAKE_DOCKER = r"""#!/usr/bin/env bash
echo "docker $*" >> "$FAKE/calls"
case "$1 $2" in
  "ps -a"|"ps --filter") [ -f "$FAKE/ps" ] && cat "$FAKE/ps"; exit 0 ;;
  "version --format") [ -f "$FAKE/version" ] || exit 1; cat "$FAKE/version"; exit 0 ;;
  "compose version") [ -f "$FAKE/compose" ] || exit 1; cat "$FAKE/compose"; exit 0 ;;
  "manifest inspect") [ -f "$FAKE/manifest" ] || exit 1; cat "$FAKE/manifest"; exit 0 ;;
  "image inspect") [ -f "$FAKE/image_arch" ] || exit 1; cat "$FAKE/image_arch"; exit 0 ;;
esac
case "$1" in
  inspect) cid="${@: -1}"; [ -f "$FAKE/inspect.$cid" ] || exit 1; cat "$FAKE/inspect.$cid"; exit 0 ;;
  exec) [ -f "$FAKE/sdk" ] || exit 1; cat "$FAKE/sdk"; exit 0 ;;
esac
exit 1
"""


def _sh(value: str) -> str:
    return "'" + value.replace("'", "'\\''") + "'"


def _setup(tmp_path: Path, *, compose_tag: str = "py312-8.1.0", env_text: str = "TENANT_ID=acme\n") -> Path:
    fake = tmp_path / "fake"
    fake.mkdir(parents=True, exist_ok=True)
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    docker = bindir / "docker"
    docker.write_text(FAKE_DOCKER, encoding="utf-8")
    docker.chmod(0o755)
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    compose = (ROOT / "docker-compose.local.yml").read_text(encoding="utf-8")
    compose = re.sub(r"ajna-lambda-base:py312-\S+", f"ajna-lambda-base:{compose_tag}", compose)
    (repo / "docker-compose.local.yml").write_text(compose, encoding="utf-8")
    (repo / ".env").write_text(env_text, encoding="utf-8")
    return fake


def _run(tmp_path: Path, body: str, *, env: dict | None = None, path_extra: str = "") -> subprocess.CompletedProcess:
    repo = tmp_path / "repo"
    script = "\n".join([
        "set -euo pipefail",
        f'SCRIPT_DIR="{repo}"', f'COMPOSE_FILE="{repo}/docker-compose.local.yml"', f'BACKEND_ENV="{repo}/.env"',
        'PROJECT_NAME="acme"',
        'error() { echo "ERROR $*" >&2; }', 'info() { echo "INFO $*"; }', 'warn() { echo "WARN $*" >&2; }',
        # What dev.sh / dev_session.sh give dev_dx.sh: overridden per test when it matters.
        "dev_session_active() { [ -n \"${FAKE_DEV_ACTIVE:-}\" ]; }",
        "dev_branch_doctor() { :; }",   # dev_branch.sh's check of the backend image (its own tests)
        "_dev_port_busy() { case \" ${FAKE_BUSY_PORTS:-} \" in *\" $1 \"*) return 0 ;; esac; return 1; }",
        'DEV_SESSION_ENV_REFUSED="COCKPIT_APP_CREDENTIAL AJNA_ORIGIN_VERIFY_SECRET AUTH_MODE"',
        "DEV_SESSION_DEFAULT_PORT_BACKEND=8000", "DEV_SESSION_DEFAULT_PORT_UI=5173",
        "_env_val() { awk -v k=\"${1}=\" 'index($0, k) == 1 { print substr($0, length(k) + 1); exit }' \"$2\" 2>/dev/null || true; }",
        f'. "{DX_SH}"',
        body,
    ])
    full_env = {"PATH": f"{path_extra}{tmp_path / 'bin'}:/usr/bin:/bin", "HOME": str(tmp_path),
                "FAKE": str(tmp_path / "fake"), "DX_TTY": str(tmp_path / "tty"), **(env or {})}
    return subprocess.run([BASH, "-c", script], capture_output=True, text=True, timeout=60, env=full_env, check=False)


def _container(fake: Path, cid: str, service: str, state: str, health: str = "-", code: int = 0,
               restarts: int = 0) -> None:
    with (fake / "ps").open("a", encoding="utf-8") as f:
        f.write(cid + "\n")
    (fake / f"inspect.{cid}").write_text(
        f"{service}|{state}|{health}|{code}|{restarts}|2026-12-12T10:00:00Z\n", encoding="utf-8")


# ── The terminal line (the match number) ───────────────────────────────────────────────────────

@needs_bash
def test_a_told_line_reaches_the_terminal_when_stdout_is_a_pipe(tmp_path):
    _setup(tmp_path)
    out = _run(tmp_path, 'dx_tell "Match number:  123-456" "second line"')
    assert out.returncode == 0, out.stderr
    assert "123-456" in out.stdout                      # the pipe (tee, a log) keeps it
    assert "123-456" in (tmp_path / "tty").read_text()  # and the person sees it
    assert "second line" in (tmp_path / "tty").read_text()


@needs_bash
def test_with_no_terminal_the_told_line_goes_to_stderr(tmp_path):
    _setup(tmp_path)
    out = _run(tmp_path, 'dx_tell "Match number:  123-456"', env={"DX_TTY": str(tmp_path / "no" / "such" / "tty")})
    assert out.returncode == 0, out.stderr
    assert "123-456" in out.stdout and "123-456" in out.stderr


@needs_bash
def test_the_match_box_names_the_number_on_the_terminal(tmp_path):
    _setup(tmp_path)
    out = _run(tmp_path, 'dx_match_box "123-456"')
    assert out.returncode == 0, out.stderr
    assert "Match number:  123-456" in (tmp_path / "tty").read_text()


def test_the_pairing_prints_the_match_number_through_the_match_box():
    text = (ROOT / "dev_session_lib.sh").read_text(encoding="utf-8")
    body = re.search(r"^dev_session_pair\(\) \{\n.*?^\}\n", text, re.MULTILINE | re.DOTALL).group(0)
    assert 'dx_match_box "$match"' in body
    assert 'echo "        Match number:' not in body


# ── status: the truth from docker inspect ──────────────────────────────────────────────────────

@needs_bash
def test_status_says_healthy_only_when_every_service_runs_healthy(tmp_path):
    fake = _setup(tmp_path)
    _container(fake, "c1", "backend", "running", "healthy")
    _container(fake, "c2", "ui", "running")
    out = _run(tmp_path, 'dx_status_table acme-main')
    assert out.returncode == 0, out.stdout + out.stderr
    assert re.search(r"^backend\s+running\s+healthy", out.stdout, re.MULTILINE), out.stdout
    assert re.search(r"^ui\s+running\s+-", out.stdout, re.MULTILINE), out.stdout
    assert "Verdict: HEALTHY" in out.stdout
    assert "label=com.docker.compose.project=acme-main" in (fake / "calls").read_text()


@needs_bash
def test_status_names_an_exited_service_with_its_exit_code_and_the_next_step(tmp_path):
    fake = _setup(tmp_path)
    _container(fake, "c1", "backend", "running", "healthy")
    _container(fake, "c2", "ui", "exited", code=1, restarts=3)
    out = _run(tmp_path, 'dx_status_table acme-main')
    assert out.returncode == 1
    assert re.search(r"^ui\s+exited\s+-\s+exit code 1, restarts 3", out.stdout, re.MULTILINE), out.stdout
    assert "./dev.sh logs ui --errors" in out.stdout
    assert "Verdict: NOT HEALTHY (ui exited)" in out.stdout


@needs_bash
def test_status_says_unhealthy_and_starting_by_name(tmp_path):
    fake = _setup(tmp_path)
    _container(fake, "c1", "backend", "running", "unhealthy")
    out = _run(tmp_path, 'dx_status_table acme-main')
    assert out.returncode == 1 and "Verdict: NOT HEALTHY (backend unhealthy)" in out.stdout
    fake2 = _setup(tmp_path / "s")
    _container(fake2, "c1", "backend", "running", "starting")
    out = _run(tmp_path / "s", 'dx_status_table acme-main')
    assert out.returncode == 1 and "Verdict: STARTING (backend)" in out.stdout


@needs_bash
def test_status_with_no_container_says_not_running_and_how_to_start(tmp_path):
    _setup(tmp_path)
    out = _run(tmp_path, 'dx_status_table acme-main')
    assert out.returncode == 1
    assert "Verdict: NOT RUNNING" in out.stdout and "./dev.sh start" in out.stdout


@needs_bash
def test_status_reads_the_sdk_of_the_image_and_of_the_running_backend(tmp_path):
    fake = _setup(tmp_path, compose_tag="py312-7.2.0")
    _container(fake, "c1", "backend", "running", "healthy")
    (fake / "sdk").write_text("7.2.0\n", encoding="utf-8")
    out = _run(tmp_path, 'dx_status_sdk acme-main')
    assert out.returncode == 0, out.stderr
    assert "base image py312-7.2.0" in out.stdout and "running backend: ajna-cloud 7.2.0" in out.stdout


@needs_bash
def test_the_session_end_is_said_with_the_time_left(tmp_path):
    _setup(tmp_path)
    soon = int(time.time()) + 3 * 3600 + 120
    out = _run(tmp_path, f'dx_session_end_text {soon}; dx_session_end_text 1000000000')
    assert out.returncode == 0, out.stderr
    first, second = out.stdout.strip().splitlines()
    assert re.search(r"UTC \(in 3h [0-9]+m\)$", first), first
    # A plain --developer is refused (no committed door): the hint names what to give.
    assert second.endswith("(ENDED: ./dev.sh start --developer=<your organisation's address of this app>)"), second


def test_no_hint_offers_a_plain_developer_start():
    for line in DX_SH.read_text(encoding="utf-8").splitlines():
        assert not re.search(r"dev\.sh start --developer(?!=)", line), line


# ── logs: one merged stream, a service filter, --errors ───────────────────────────────────────

LOG_LINES = "\n".join([
    "backend-1  | INFO:     Started server process [8]",
    "backend-1  | Traceback (most recent call last):",
    'backend-1  |   File "/var/task/src/app.py", line 3, in <module>',
    "backend-1  |     import nope",
    "backend-1  | ModuleNotFoundError: No module named 'nope'",
    "backend-1  | INFO:     Uvicorn running on http://0.0.0.0:8000",
    "ui-1       | VITE v5 ready in 300 ms",
    "ui-1       | [vite] http proxy error: /api/v1/items ECONNREFUSED",
    "backend-1  | DEV_BACKEND_NOT_FOUND: no running backend",
])


def _logs(tmp_path: Path, args: str, *, running: bool = True) -> subprocess.CompletedProcess:
    _setup(tmp_path)
    (tmp_path / "logs.txt").write_text(LOG_LINES + "\n", encoding="utf-8")
    ps = "echo c1" if running else ":"
    dc = (f'dc() {{ if [ "$1" = ps ]; then {ps}; return 0; fi; echo "dc $*" >> "$FAKE/dc"; '
          f'cat "{tmp_path}/logs.txt"; }}')
    return _run(tmp_path, f"{dc}\ndx_logs {args}")


@needs_bash
def test_logs_by_default_print_the_recent_lines_of_all_services_and_end(tmp_path):
    out = _logs(tmp_path, "")
    assert out.returncode == 0, out.stderr
    assert (tmp_path / "fake" / "dc").read_text().strip() == "dc logs --tail 200"
    assert "VITE v5 ready" in out.stdout and "Started server process" in out.stdout


@needs_bash
def test_logs_take_a_service_follow_and_since(tmp_path):
    out = _logs(tmp_path, "backend -f --since 10m")
    assert out.returncode == 0, out.stderr
    assert (tmp_path / "fake" / "dc").read_text().strip() == "dc logs --follow --since 10m backend"


@needs_bash
def test_logs_all_is_every_service(tmp_path):
    out = _logs(tmp_path, "all --tail 20")
    assert out.returncode == 0, out.stderr
    assert (tmp_path / "fake" / "dc").read_text().strip() == "dc logs --tail 20"


@needs_bash
def test_logs_errors_keep_error_lines_and_whole_tracebacks_only(tmp_path):
    out = _logs(tmp_path, "--errors")
    assert out.returncode == 0, out.stderr
    assert (tmp_path / "fake" / "dc").read_text().strip() == "dc logs --no-color --tail 200"
    kept = out.stdout.strip().splitlines()
    assert kept == [
        "backend-1  | Traceback (most recent call last):",
        'backend-1  |   File "/var/task/src/app.py", line 3, in <module>',
        "backend-1  |     import nope",
        "backend-1  | ModuleNotFoundError: No module named 'nope'",
        "ui-1       | [vite] http proxy error: /api/v1/items ECONNREFUSED",
        "backend-1  | DEV_BACKEND_NOT_FOUND: no running backend",
    ], out.stdout


@needs_bash
@pytest.mark.parametrize("args, code", [
    ("nope", "DEV_LOGS_ARG"), ("--since 'x;rm'", "DEV_LOGS_ARG"), ("--tail -3", "DEV_LOGS_ARG"),
    ("--since", "DEV_LOGS_ARG"), ("backend ui", "DEV_LOGS_ARG"),
    ("--since 10", "DEV_LOGS_ARG"),   # no unit: docker reads it as unix time 10 = all history
])
def test_logs_refuse_a_bad_argument_by_name(tmp_path, args, code):
    out = _logs(tmp_path, args)
    assert out.returncode == 1
    assert code in out.stderr
    assert not (tmp_path / "fake" / "dc").exists()


@needs_bash
def test_logs_with_nothing_running_say_so_and_how_to_start(tmp_path):
    out = _logs(tmp_path, "", running=False)
    assert out.returncode == 1
    assert "DEV_NOT_RUNNING" in out.stderr and "./dev.sh start" in out.stderr


# ── doctor ──────────────────────────────────────────────────────────────────────────────────────

def _good_machine(fake: Path, arch: str = "arm64") -> None:
    (fake / "version").write_text(f"27.3.1 {arch}\n", encoding="utf-8")
    (fake / "compose").write_text("2.29.7\n", encoding="utf-8")
    (fake / "manifest").write_text('{"manifests":[{"platform":{"architecture":"arm64","os":"linux"}}]}\n',
                                   encoding="utf-8")


def _opener(tmp_path: Path, name: str = "xdg-open") -> str:
    d = tmp_path / "openers"
    d.mkdir(exist_ok=True)
    (d / name).write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (d / name).chmod(0o755)
    return f"{d}:"


def _doctor(tmp_path: Path, args: str = "", *, host_arch: str = "aarch64", env: dict | None = None,
            opener: bool = True) -> subprocess.CompletedProcess:
    body = f'uname() {{ if [ "${{1:-}}" = -m ]; then echo {host_arch}; else echo Linux; fi; }}\ndx_doctor {args}'
    return _run(tmp_path, body, env=env, path_extra=_opener(tmp_path) if opener else "")


@needs_bash
def test_doctor_on_a_good_machine_passes(tmp_path):
    _good_machine(_setup(tmp_path))
    out = _doctor(tmp_path, "--developer")
    assert out.returncode == 0, out.stdout + out.stderr
    assert "FAIL" not in out.stdout
    assert re.search(r"ok\s+docker\s+.*27\.3\.1", out.stdout), out.stdout
    assert re.search(r"ok\s+opener\s+xdg-open", out.stdout), out.stdout
    assert re.search(r"ok\s+sdk\s+.*8\.1\.0", out.stdout), out.stdout


@needs_bash
def test_doctor_names_emulation_when_the_image_has_no_build_for_this_machine(tmp_path):
    _good_machine(_setup(tmp_path), arch="amd64")
    out = _doctor(tmp_path, "--developer", host_arch="x86_64")
    assert re.search(r"WARN\s+arch\s+.*amd64.*emulat", out.stdout), out.stdout
    # A one-platform image names its platform only in the verbose manifest (the 7.2.0 base: arm64).
    assert "docker manifest inspect -v" in (tmp_path / "fake" / "calls").read_text()


@needs_bash
def test_doctor_fails_without_ghcr_access_and_gives_the_login_steps(tmp_path):
    fake = _setup(tmp_path)
    _good_machine(fake)
    (fake / "manifest").unlink()
    out = _doctor(tmp_path, "--developer")
    assert out.returncode == 1
    assert re.search(r"FAIL\s+ghcr", out.stdout), out.stdout
    assert "gh auth token | docker login ghcr.io" in out.stdout


@needs_bash
def test_doctor_fails_when_docker_does_not_answer(tmp_path):
    _setup(tmp_path)
    out = _doctor(tmp_path, "--developer")
    assert out.returncode == 1
    assert re.search(r"FAIL\s+docker\s+.*daemon", out.stdout), out.stdout


@needs_bash
@pytest.mark.parametrize("old", ["7.2.0", "7.3.0", "8.0.0", "8.1.0.dev3"])
def test_doctor_in_developer_mode_fails_an_sdk_below_8_1_0(tmp_path, old):
    # 8.1.0 has the developer's data branch (the token's mode and area, the branch tools). 7.3.0
    # had the session's cockpit_api_url only; its relay and data client know no branch.
    _good_machine(_setup(tmp_path, compose_tag=f"py312-{old}"))
    out = _doctor(tmp_path, "--developer")
    assert out.returncode == 1
    assert re.search(rf"FAIL\s+sdk\s+.*{re.escape(old)}.*8\.1\.0", out.stdout), out.stdout


def test_one_developer_sdk_floor_in_doctor_start_check_and_compose():
    floor = re.search(r'^DX_DEV_MIN_SDK="([0-9.]+)"', DX_SH.read_text(encoding="utf-8"), re.MULTILINE)
    assert floor and floor.group(1) == "8.1.0", floor
    start = (ROOT / "local_start.sh").read_text(encoding="utf-8")
    assert "needs 8.1.0 or later" in start and "7.3.0 or later" not in start
    # The compose pin is AT OR ABOVE the floor, never equal to it: the fleet bump owns each app's
    # BASE_IMAGE line, and the parity check masks it (issue #138).
    assert compose_pin() >= (*(int(x) for x in floor.group(1).split(".")), 1), compose_pin()


#: The compose's BASE_IMAGE line: the app's SDK pin. A pre-release (X.Y.Z.devN, X.Y.ZrcN) is BELOW
#: X.Y.Z, as dev_dx.sh dx_version_ge reads it.
_PIN = re.compile(r"^\s*BASE_IMAGE:\s*ghcr\.io/ajnacloud-ksj/ajna-lambda-base:py312-(\d+)\.(\d+)\.(\d+)(\S*)\s*$", re.M)


def compose_pin(text: str | None = None) -> tuple[int, int, int, int]:
    """(X, Y, Z, 1) for a release, (X, Y, Z, 0) for a pre-release: compare with floor + (1,)."""
    text = (ROOT / "docker-compose.local.yml").read_text(encoding="utf-8") if text is None else text
    found = _PIN.findall(text)
    assert len(found) == 1, f"one BASE_IMAGE pin expected, found {len(found)}"
    x, y, z, pre = found[0]
    return int(x), int(y), int(z), 0 if pre else 1


@needs_bash
def test_doctor_names_kit_values_and_overridden_keys_in_env_for_developer_mode(tmp_path):
    env_text = ("COCKPIT_API_URL=https://cockpit.localtest.me\nAPP_NAME=acme\nTENANT_ID=acme\n"
                "AUTH_MODE=cognito\nPORTAL_URL=https://portal.localtest.me\n")
    _good_machine(_setup(tmp_path, env_text=env_text))
    out = _doctor(tmp_path, "--developer")
    # PR #121: the overlay sets COCKPIT_API_URL from the session, so the .env line is ignored.
    assert re.search(r"WARN\s+\.env\s+COCKPIT_API_URL is ignored", out.stdout), out.stdout
    assert re.search(r"WARN\s+\.env\s+PORTAL_URL holds a kit address \(localtest\.me\)", out.stdout), out.stdout
    assert re.search(r"WARN\s+\.env\s+APP_NAME is ignored", out.stdout), out.stdout
    assert re.search(r"FAIL\s+\.env\s+AUTH_MODE", out.stdout), out.stdout
    assert "TENANT_ID" not in out.stdout
    assert "https://cockpit.localtest.me" not in out.stdout   # a value is never printed
    assert out.returncode == 1


@needs_bash
@pytest.mark.parametrize("mode", ["", "--developer"])
def test_doctor_never_puts_an_env_value_in_a_shell_trace(tmp_path, mode):
    secret = "v-" + secrets.token_hex(12)
    env_text = (f"COCKPIT_APP_CREDENTIAL={secret}\nSOME_TOKEN={secret}\n"
                "PORTAL_URL=https://portal.localtest.me\n")
    _good_machine(_setup(tmp_path, env_text=env_text))
    body = f'uname() {{ if [ "${{1:-}}" = -m ]; then echo aarch64; else echo Linux; fi; }}\nset -x\ndx_doctor {mode}'
    out = _run(tmp_path, body, path_extra=_opener(tmp_path))
    assert secret not in out.stdout + out.stderr   # `bash -x ./dev.sh doctor` must not show values
    if mode:
        # The kit-address check reads a value (COCKPIT_API_URL is an overlay key since PR #121).
        assert "PORTAL_URL holds a kit address (localtest.me)" in out.stdout, out.stdout


@needs_bash
def test_doctor_names_a_busy_port_and_its_holder(tmp_path):
    fake = _setup(tmp_path)
    _good_machine(fake)
    (fake / "ps").write_text("other-app-ui-1\n", encoding="utf-8")
    out = _doctor(tmp_path, "--developer", env={"FAKE_BUSY_PORTS": "5173"})
    assert re.search(r"WARN\s+port\s+5173 is in use \(other-app-ui-1\)", out.stdout), out.stdout
    assert re.search(r"ok\s+port\s+8000 is free", out.stdout), out.stdout


@needs_bash
@pytest.mark.skipif(any(Path(d, "xdg-open").exists() or Path(d, "wslview").exists() for d in ("/usr/bin", "/bin")),
                    reason="this machine has a system opener on the test PATH")
def test_doctor_warns_when_no_browser_opener_exists(tmp_path):
    _good_machine(_setup(tmp_path))
    out = _doctor(tmp_path, "--developer", opener=False)
    assert re.search(r"WARN\s+opener\s+none", out.stdout), out.stdout


@needs_bash
def test_doctor_refuses_an_unknown_option(tmp_path):
    _setup(tmp_path)
    out = _doctor(tmp_path, "--nope")
    assert out.returncode == 1 and "DEV_DOCTOR_ARG" in out.stderr


@needs_bash
def test_the_opener_is_wslview_on_wsl(tmp_path):
    _setup(tmp_path)
    (tmp_path / "proc_version").write_text("Linux version 5.15 (microsoft-standard-WSL2)\n")
    extra = _opener(tmp_path, "wslview") + _opener(tmp_path, "xdg-open")
    out = _run(tmp_path, 'uname() { echo Linux; }\ndx_opener', path_extra=extra,
               env={"DX_PROC_VERSION": str(tmp_path / "proc_version")})
    assert out.stdout.strip() == "wslview", out.stdout + out.stderr


@needs_bash
@pytest.mark.parametrize("have, want, ok", [
    ("7.2.0", "7.2.0", True), ("7.10.0", "7.2.0", True), ("8.0.0", "7.2.0", True),
    ("7.1.9", "7.2.0", False), ("7.2.0.dev3", "7.2.0", False), ("7.2.1rc1", "7.2.0", True),
])
def test_version_compare(tmp_path, have, want, ok):
    _setup(tmp_path)
    out = _run(tmp_path, f"dx_version_ge {have} {want}")
    assert (out.returncode == 0) is ok, out.stderr


# ── the summary box ────────────────────────────────────────────────────────────────────────────

@needs_bash
def test_the_summary_box_names_mode_urls_session_and_next_commands(tmp_path):
    _setup(tmp_path)
    out = _run(tmp_path, 'dx_summary_box "developer mode (live cloud dev data)" "http://x.localhost:5173" '
                         '"http://localhost:8000" "healthy" "ends 2026-12-13 10:00 UTC (in 23h 59m)"')
    assert out.returncode == 0, out.stderr
    for want in ("acme: developer mode (live cloud dev data)", "UI       http://x.localhost:5173",
                 "Backend  http://localhost:8000  (healthy)", "Session  ends 2026-12-13", "./dev.sh logs",
                 "./dev.sh logs --errors", "./dev.sh status", "./dev.sh doctor", "./dev.sh stop"):
        assert want in out.stdout, want
    assert "UI       http://x.localhost:5173" in (tmp_path / "tty").read_text()


@needs_bash
def test_the_summary_box_has_no_session_line_without_a_session(tmp_path):
    _setup(tmp_path)
    out = _run(tmp_path, 'dx_summary_box "local kit" "https://acme.acme.localtest.me" "http://localhost:8000" "starting" ""')
    assert out.returncode == 0, out.stderr
    assert "Session" not in out.stdout


# ── wiring ─────────────────────────────────────────────────────────────────────────────────────

def _dev_sh() -> str:
    return (ROOT / "dev.sh").read_text(encoding="utf-8")


def _fn(path: str, name: str) -> str:
    text = (ROOT / path).read_text(encoding="utf-8")
    return re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", text, re.MULTILINE | re.DOTALL).group(0)


def test_dev_sh_sources_dev_dx_and_routes_the_commands():
    text = _dev_sh()
    assert '. "$SCRIPT_DIR/dev_dx.sh"' in text
    assert re.search(r"^  logs\)\s+cmd_logs\s+\"\$@\" ;;", text, re.MULTILINE)
    assert re.search(r"^  doctor\)\s+cmd_doctor\s+\"\$@\" ;;", text, re.MULTILINE)
    for want in ("doctor", "--errors", "--since"):
        assert want in text.split("help|*)", 1)[1], want


def test_status_and_start_use_the_dx_helpers():
    assert "dx_status_table" in _fn("dev.sh", "cmd_status")
    assert "dx_summary_box" in _fn("dev.sh", "cmd_start")
    assert "dx_status_table" in _fn("dev_session.sh", "dev_session_status")
    assert "dx_session_end_text" in _fn("dev_session.sh", "dev_session_status")
    start = _fn("dev_session.sh", "dev_session_start")
    assert "dx_summary_box" in start and "DX_SESSION_EXP_FILE" in start
    assert "DX_SESSION_EXP_FILE" in _fn("dev_session.sh", "dev_session_stop")
    assert "dx_opener" in _fn("dev_session_lib.sh", "_dev_open")


def test_dev_dx_is_a_parity_file_and_in_the_sigpipe_guard():
    assert '"dev_dx.sh"' in (ROOT / "ci" / "template_parity.py").read_text(encoding="utf-8")
    assert '"dev_dx.sh"' in (ROOT / "tests" / "test_no_sigpipe_checks.py").read_text(encoding="utf-8")


def test_every_key_the_developer_overlay_sets_is_named_for_doctor():
    """A key the overlay starts to set (PR #121: COCKPIT_API_URL) must join DX_DEV_OVERLAY_KEYS."""
    overlay = _fn("dev_session.sh", "dev_session_write_overlay")
    block = overlay.split('echo "    environment:"', 1)[1].split('echo "    labels:"', 1)[0]
    keys = set(re.findall(r'echo "      ([A-Z][A-Z0-9_]*):', block))
    assert keys, block
    listed = re.search(r'^DX_DEV_OVERLAY_KEYS="([^"]*)"', DX_SH.read_text(encoding="utf-8"), re.MULTILINE)
    assert listed, "dev_dx.sh defines no DX_DEV_OVERLAY_KEYS"
    assert keys <= set(listed.group(1).split()), keys - set(listed.group(1).split())


# ── The Compose floor (2026-12-16) ─────────────────────────────────────────────────────────────
# Live: a new developer's machine paired, then the start failed with "services.backend.env_file.1
# must be a string": their Docker Compose was older than 2.24.0, which first reads the env_file
# entry form ``- path: ... / required: false`` that docker-compose.local.yml uses. Both the doctor
# and every start now refuse such a Compose by name, with the floor and how to update.

@needs_bash
@pytest.mark.parametrize("old", ["2.20.2", "v2.23.3", "2.23.99-desktop.1"])
def test_doctor_fails_a_compose_below_the_floor(tmp_path, old):
    fake = _setup(tmp_path)
    _good_machine(fake)
    (fake / "compose").write_text(old + "\n", encoding="utf-8")
    out = _doctor(tmp_path, "--developer")
    assert out.returncode == 1
    assert re.search(r"FAIL\s+compose\s+COMPOSE_TOO_OLD: .*2\.24\.0", out.stdout), out.stdout
    assert "update Docker Desktop" in out.stdout


@needs_bash
@pytest.mark.parametrize("good", ["2.24.0", "v2.24.0-desktop.1", "2.29.7"])
def test_doctor_accepts_a_compose_at_or_above_the_floor(tmp_path, good):
    fake = _setup(tmp_path)
    _good_machine(fake)
    (fake / "compose").write_text(good + "\n", encoding="utf-8")
    out = _doctor(tmp_path, "--developer")
    assert re.search(r"ok\s+compose\s+", out.stdout), out.stdout
    assert "COMPOSE_TOO_OLD" not in out.stdout


@needs_bash
def test_the_start_check_refuses_an_old_compose_by_name(tmp_path):
    fake = _setup(tmp_path)
    (fake / "compose").write_text("2.20.2\n", encoding="utf-8")
    out = _run(tmp_path, "dx_require_compose")
    assert out.returncode == 1
    assert "COMPOSE_TOO_OLD" in out.stderr and "2.24.0" in out.stderr and "2.20.2" in out.stderr


@needs_bash
def test_the_start_check_passes_a_new_compose(tmp_path):
    fake = _setup(tmp_path)
    (fake / "compose").write_text("2.29.7\n", encoding="utf-8")
    assert _run(tmp_path, "dx_require_compose").returncode == 0


def test_every_start_runs_the_compose_check_and_the_floor_matches_the_compose_file():
    dev = (ROOT / "dev.sh").read_text(encoding="utf-8")
    body = dev[dev.index("check_docker() {"):]
    body = body[:body.index("\n}\n")]
    assert "dx_require_compose" in body, "check_docker (every start) must refuse an old Compose"
    floor = re.search(r'^DX_MIN_COMPOSE="([0-9.]+)"', DX_SH.read_text(encoding="utf-8"), re.MULTILINE)
    assert floor and floor.group(1) == "2.24.0", floor
    # The floor exists for this form: drop the floor only together with the form.
    assert re.search(r"^\s+- path: ", (ROOT / "docker-compose.local.yml").read_text(encoding="utf-8"),
                     re.MULTILINE)
