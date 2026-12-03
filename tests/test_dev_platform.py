"""dev.sh's remote-platform mode (dev_platform.sh, local_kit_key.sh): the app runs here against
the local platform on another tailnet machine.

The agreed conditions, each pinned here:
  1. each ssh read is all-or-nothing: on a failure or an empty value nothing is set or written;
  2. the key reaches the app only as a tmpfs file (0400), and the variable is unset before the
     app starts;
  3. no deploy key on this machine (db-setup refuses);
  4. every platform host must resolve to tailnet addresses only (100.64.0.0/10).
The real functions run in bash with ssh, name lookup and Tailscale stubbed. Fake keys and tokens
are made per run.
"""
import os
import re
import secrets
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.no_sdk

ROOT = Path(__file__).resolve().parent.parent
PLATFORM_SH = ROOT / "dev_platform.sh"
KIT_KEY_SH = ROOT / "local_kit_key.sh"
DEV_SH = ROOT / "dev.sh"
BASH = shutil.which("bash") or ""
SH = shutil.which("sh") or ""

needs_bash = pytest.mark.skipif(not BASH, reason="needs bash")
ZONE = "mini.example.test"
TAILNET = "100.103.20.76"


def _fake_pem() -> str:
    return "\n".join(["-----BEGIN PRIVATE KEY-----", secrets.token_hex(24), secrets.token_hex(24),
                      "-----END PRIVATE KEY-----"])


def _runtime_env(token: str) -> str:
    return "\n".join([
        f"AJNA_SECRET_SCHEDULER_DISPATCH_TOKEN={token}",
        f"IBEX_SCHEDULER_URL=https://scheduler.{ZONE}",
        "APP_PREFIX=acme",
        "AJNA_DATA_AREA=per-app",
        f"AJNA_NOTIFICATION_SMTP_HOST=mailpit.{ZONE}",
        f"AJNA_SIGNIN_ZONE={ZONE}",
        f"AJNA_LOGIN_OIDC_ISSUER=https://cockpit.{ZONE}/v1/oidc",
        f"AJNA_USER_ADMIN_KEYCLOAK_URL=https://keycloak.{ZONE}",
    ])


def _harness(tmp_path: Path, *, env_text: str, pem: str, resolve: str = TAILNET,
             ssh_fail: str = "", body: str) -> subprocess.CompletedProcess:
    """Source dev_platform.sh with the helpers it needs and stubs for ssh, name lookup, kit_local."""
    kit = tmp_path / "remote-kit"
    (kit / "acme").mkdir(parents=True)
    (kit / "acme" / "runtime.env").write_text(env_text)
    (kit / "acme" / "runtime.pem").write_text(pem)
    compose = tmp_path / "docker-compose.local.yml"
    compose.write_text("services:\n  backend:\n    image: ${APP_IMAGE}\n    volumes:\n"
                       "      - ${AJNA_SDK_PATH}:/sdk\n")
    (tmp_path / ".env").write_text("APP_NAME=acme\n")
    script = "\n".join([
        "set -euo pipefail",
        f'SCRIPT_DIR="{tmp_path}"', f'COMPOSE_FILE="{compose}"', f'BACKEND_ENV="{tmp_path}/.env"',
        'KIT_RECORD_SETTINGS="APP_PREFIX AJNA_DATA_AREA"',
        'error() { echo "ERROR $*" >&2; }', 'info() { echo "INFO $*"; }', 'warn() { echo "WARN $*" >&2; }',
        "_env_val() { grep -E \"^$1=\" \"$2\" 2>/dev/null | head -1 | cut -d= -f2-; }",
        "_sha256() { shasum -a 256 2>/dev/null | cut -d' ' -f1 || sha256sum | cut -d' ' -f1; }",
        "kit_app() { echo acme; }",
        "kit_env_lines() { printf '%s\\n' AJNA_WORKLOAD_PROOF=kit IBEX_CELL_ID=local:dev:local-1 APP_NAME=acme; }",
        # ssh stub: the argv is logged; `cat <relative path>` reads the fake remote kit.
        f'ssh() {{ echo "SSH $*" >> "{tmp_path}/ssh.log"; local p="${{@: -1}}";'
        f' case "$p" in *{ssh_fail}) [ -n "{ssh_fail}" ] && return 255 ;; esac;'
        f' cat "{tmp_path}/remote-kit/${{p#*kit/}}"; }}',
        f'. "{PLATFORM_SH}"',
        f"_resolve_addrs() {{ printf '%s\\n' '{resolve}'; }}",   # after the source: replaces the real one
        f'PLATFORM_KIT_DIR=".ajna/local/kit"',
        body,
    ])
    return subprocess.run([BASH, "-c", script], capture_output=True, text=True, timeout=60,
                          env={"PATH": os.environ["PATH"], "AJNA_BIND_ADDR": "100.116.229.101"})


# ── 4. tailnet addresses only ──────────────────────────────────────────────────────────────────

@needs_bash
@pytest.mark.parametrize("ip,ok", [
    ("100.64.0.1", True), ("100.127.255.255", True), (TAILNET, True),
    ("100.63.255.255", False), ("100.128.0.1", False), ("8.8.8.8", False), ("10.0.0.1", False),
    ("192.168.1.10", False), ("", False), ("100.64.0", False), ("fd7a:115c:a1e0::1", False),
])
def test_only_the_tailnet_range_counts_as_a_tailnet_address(tmp_path, ip, ok):
    out = _harness(tmp_path, env_text=_runtime_env("t"), pem=_fake_pem(),
                   body=f'_is_tailnet_ipv4 "{ip}" && echo YES || echo NO')
    assert out.stdout.strip().endswith("YES" if ok else "NO"), out.stderr


@needs_bash
def test_every_platform_host_is_checked(tmp_path):
    out = _harness(tmp_path, env_text=_runtime_env("t"), pem=_fake_pem(),
                   body=f'_platform_hosts "$(cat "$SCRIPT_DIR/remote-kit/acme/runtime.env")" {ZONE} | sort -u')
    assert out.returncode == 0, out.stderr
    assert out.stdout.split() == sorted({f"{h}.{ZONE}" for h in
                                         ("cockpit", "ibexapi", "scheduler", "mailpit", "keycloak")})


@needs_bash
@pytest.mark.parametrize("addrs", ["203.0.113.7", f"{TAILNET}\n203.0.113.7", "fd00::1"])
def test_a_public_address_refuses_the_start_and_sets_nothing(tmp_path, addrs):
    out = _harness(tmp_path, env_text=_runtime_env("t"), pem=_fake_pem(), resolve=addrs,
                   body='platform_load ajna-mini && echo STARTED; echo "MODE=$PLATFORM_MODE PEM=${#PLATFORM_RUNTIME_PEM} ENV=${#PLATFORM_RUNTIME_ENV}"')
    assert "STARTED" not in out.stdout
    assert "not a tailnet address" in out.stderr
    assert "MODE=0 PEM=0 ENV=0" in out.stdout
    assert not (tmp_path / ".local" / "platform.compose.yml").exists()


# ── 1. all-or-nothing ssh reads ────────────────────────────────────────────────────────────────

@needs_bash
@pytest.mark.parametrize("failing", ["runtime.env", "runtime.pem"])
def test_a_failed_ssh_read_starts_nothing_and_writes_nothing(tmp_path, failing):
    out = _harness(tmp_path, env_text=_runtime_env("t"), pem=_fake_pem(), ssh_fail=failing,
                   body='platform_load ajna-mini && echo STARTED; echo "MODE=$PLATFORM_MODE PEM=${#PLATFORM_RUNTIME_PEM} ENV=${#PLATFORM_RUNTIME_ENV}"')
    assert "STARTED" not in out.stdout and "MODE=0 PEM=0 ENV=0" in out.stdout
    assert f"could not read .ajna/local/kit/acme/{failing}" in out.stderr
    assert not (tmp_path / ".local").exists()


@needs_bash
@pytest.mark.parametrize("env_text,pem,why", [
    ("", None, "is empty"),
    (None, "", "is empty"),
    ("APP_PREFIX=acme\nnot a line\n", None, "not NAME=value"),
    ('APP_PREFIX="acme"\n', None, "quotes the value"),
    ("AJNA_SDK_PATH=/tmp/evil\n", None, "dev.sh and the compose own"),
    ("PATH=/tmp/evil\n", None, "dev.sh and the compose own"),
    (None, "not a key\n", "not a PEM private key"),
])
def test_a_malformed_read_is_refused(tmp_path, env_text, pem, why):
    out = _harness(tmp_path, env_text=_runtime_env("t") if env_text is None else env_text,
                   pem=_fake_pem() if pem is None else pem,
                   body='platform_load ajna-mini && echo STARTED; echo "MODE=$PLATFORM_MODE PEM=${#PLATFORM_RUNTIME_PEM}"')
    assert "STARTED" not in out.stdout and "MODE=0 PEM=0" in out.stdout, out.stdout
    assert why in out.stderr


@needs_bash
@pytest.mark.parametrize("host", ["-oProxyCommand=x", "a b", "", "x;y"])
def test_a_bad_host_name_is_refused_before_any_ssh(tmp_path, host):
    out = _harness(tmp_path, env_text=_runtime_env("t"), pem=_fake_pem(),
                   body=f"platform_read '{host}' acme && echo READ")
    assert "READ" not in out.stdout and "ssh host name" in out.stderr
    assert not (tmp_path / "ssh.log").exists()


@needs_bash
def test_the_reads_are_non_interactive_and_never_touch_the_deploy_key(tmp_path):
    out = _harness(tmp_path, env_text=_runtime_env("t"), pem=_fake_pem(), body="platform_load ajna-mini")
    assert out.returncode == 0, out.stderr
    calls = (tmp_path / "ssh.log").read_text().splitlines()
    assert len(calls) == 2 and all("-o BatchMode=yes" in c for c in calls)
    assert [c.rsplit(" ", 1)[1] for c in calls] == [".ajna/local/kit/acme/runtime.env",
                                                     ".ajna/local/kit/acme/runtime.pem"]
    assert "deploy" not in (tmp_path / "ssh.log").read_text()


@needs_bash
def test_a_zone_that_differs_from_the_kits_is_refused(tmp_path):
    out = _harness(tmp_path, env_text=_runtime_env("t"), pem=_fake_pem(),
                   body="AJNA_LOCAL_ZONE=other.example.test platform_load ajna-mini && echo STARTED; echo MODE=$PLATFORM_MODE")
    assert "STARTED" not in out.stdout and "MODE=0" in out.stdout
    assert "the platform's kit is on mini.example.test" in out.stderr


@needs_bash
def test_a_record_setting_that_differs_in_env_is_refused(tmp_path):
    out = _harness(tmp_path, env_text=_runtime_env("t"), pem=_fake_pem(),
                   body='echo APP_PREFIX=other >> "$BACKEND_ENV"; platform_load ajna-mini && echo STARTED')
    assert "STARTED" not in out.stdout and "APP_PREFIX=other" in out.stderr


# ── the overlay: names only; the values only in the compose process ───────────────────────────

@needs_bash
def test_the_overlay_holds_names_only_and_the_values_reach_only_the_compose_process(tmp_path):
    token, pem = secrets.token_hex(16), _fake_pem()
    out = _harness(tmp_path, env_text=_runtime_env(token), pem=pem, body="\n".join([
        "platform_load ajna-mini",
        'platform_env_run sh -c \'printf "%s" "$AJNA_KIT_RUNTIME_KEY_PEM" > "$0/seen.pem"; '
        'echo "TOKEN_OK=$([ "$AJNA_SECRET_SCHEDULER_DISPATCH_TOKEN" = "$1" ] && echo y)"; '
        'echo "IBEX=$IBEX_API_URL COCKPIT=$COCKPIT_API_URL ZONE=$AJNA_LOCAL_ZONE"\' '
        f'"{tmp_path}" "{token}"',
        'echo "AFTER=${AJNA_KIT_RUNTIME_KEY_PEM:-unset}"',
    ]))
    assert out.returncode == 0, out.stderr
    assert "TOKEN_OK=y" in out.stdout
    assert f"IBEX=https://ibexapi.{ZONE} COCKPIT=https://cockpit.{ZONE} ZONE={ZONE}" in out.stdout
    assert "AFTER=unset" in out.stdout, "the values stay in the subshell"
    assert (tmp_path / "seen.pem").read_text() == pem
    overlay = tmp_path / ".local" / "platform.compose.yml"
    text = overlay.read_text()
    assert stat.S_IMODE(overlay.stat().st_mode) == 0o600
    assert token not in text and "PRIVATE KEY" not in text and "=https" not in text
    for name in ("AJNA_SECRET_SCHEDULER_DISPATCH_TOKEN", "APP_PREFIX", "AJNA_KIT_RUNTIME_KEY_PEM",
                 "IBEX_API_URL", "COCKPIT_API_URL", "AJNA_WORKLOAD_PROOF", "IBEX_CELL_ID"):
        assert f"      - {name}\n" in text
    assert "      - /run/ajna-kit:mode=0700\n" in text
    assert "      - AJNA_KIT_KEY_FILE=/run/ajna-kit/runtime.pem\n" in text
    for secret in (token, pem):
        assert secret not in out.stdout + out.stderr


@needs_bash
def test_no_bind_address_outside_the_tailnet(tmp_path):
    out = _harness(tmp_path, env_text=_runtime_env("t"), pem=_fake_pem(),
                   body="AJNA_BIND_ADDR=0.0.0.0 platform_bind_addr && echo BOUND")
    assert "BOUND" not in out.stdout and "not 100.64.0.0/10" in out.stderr


# ── 2. the key in the container: a tmpfs file, 0400, the variable unset ────────────────────────

def _kit_key(tmp_path: Path, mount_type: str, pem: str) -> subprocess.CompletedProcess:
    d = tmp_path / "run-ajna-kit"
    d.mkdir()
    mounts = tmp_path / "mounts"
    mounts.write_text(f"overlay / overlay rw 0 0\n{mount_type} {d} {mount_type} rw 0 0\n")
    script = (f'KIT_KEY_DIR="{d}" KIT_MOUNTS="{mounts}"; . "{KIT_KEY_SH}"; kit_key_from_env || exit 3; '
              'sh -c \'echo "CHILD=${AJNA_KIT_RUNTIME_KEY_PEM:-unset} FILE=$AJNA_KIT_KEY_FILE"\'')
    return subprocess.run([SH, "-c", script], capture_output=True, text=True, timeout=30,
                          env={"PATH": os.environ["PATH"], "AJNA_KIT_RUNTIME_KEY_PEM": pem})


@pytest.mark.skipif(not SH, reason="needs sh")
def test_the_key_goes_to_a_0400_tmpfs_file_and_the_variable_is_unset(tmp_path):
    pem = _fake_pem()
    out = _kit_key(tmp_path, "tmpfs", pem)
    assert out.returncode == 0, out.stderr
    key = tmp_path / "run-ajna-kit" / "runtime.pem"
    assert f"CHILD=unset FILE={key}" in out.stdout, "the app process must not inherit the key"
    assert stat.S_IMODE(key.stat().st_mode) == 0o400
    assert key.read_text() == pem + "\n"
    assert pem not in out.stdout + out.stderr


@pytest.mark.skipif(not SH, reason="needs sh")
def test_a_directory_that_is_not_a_tmpfs_is_refused_and_nothing_is_written(tmp_path):
    out = _kit_key(tmp_path, "ext4", _fake_pem())
    assert out.returncode == 3 and "not a tmpfs mount" in out.stderr
    assert not (tmp_path / "run-ajna-kit" / "runtime.pem").exists()


def test_local_start_writes_the_key_before_the_app_or_any_command_starts():
    text = (ROOT / "local_start.sh").read_text()
    step = text.index("kit_key_from_env || exit 1")
    assert text.index('if [ -n "${AJNA_KIT_RUNTIME_KEY_PEM:-}" ]; then') < step
    assert step < text.index('exec "$@"') < text.index("exec python -m uvicorn")


def test_the_backend_mounts_the_key_helper():
    assert "      - ./local_kit_key.sh:/var/task/local_kit_key.sh:ro\n" in (ROOT / "docker-compose.local.yml").read_text()


# ── 3. no deploy key; dev.sh wiring ────────────────────────────────────────────────────────────

def _dev_function(name: str) -> str:
    match = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", DEV_SH.read_text(), re.M | re.S)
    assert match, name
    return match.group(0)


@needs_bash
def test_db_setup_refuses_in_the_remote_mode():
    script = "\n".join(['error() { echo "ERROR $*" >&2; }', "load_ports() { echo LOADED; }",
                        _dev_function("cmd_db_setup"), "AJNA_PLATFORM_HOST=ajna-mini cmd_db_setup; echo rc=$?"])
    out = subprocess.run([BASH, "-c", script], capture_output=True, text=True, timeout=30)
    assert "rc=1" in out.stdout and "LOADED" not in out.stdout
    assert "runner deploys this app" in out.stderr


def test_dev_sh_sources_the_remote_mode_and_its_compose_wrapper_mounts_no_local_kit_file():
    text = DEV_SH.read_text()
    assert '. "$SCRIPT_DIR/dev_platform.sh"' in text
    dc = _dev_function("dc")
    remote = dc.split('if [ "${PLATFORM_MODE:-0}" = "1" ]; then', 1)[1].split("fi\n", 1)[0]
    assert "runtime_key=/nonexistent; deploy_key=/nonexistent" in remote
    assert 'files+=(-f "$PLATFORM_OVERLAY"); run=(platform_env_run)' in remote
    assert '${run[@]+"${run[@]}"} docker compose' in dc


def test_start_loads_the_platform_before_compose_and_runs_no_local_db_setup():
    start = _dev_function("cmd_start")
    load = start.index('platform_load "$AJNA_PLATFORM_HOST" || exit 1')
    assert load < start.index("dc up -d --build")
    remote = start[load:start.index("elif [ -z \"$svc\" ]")]
    assert "_FIRST_START=0" in remote
    for local_only in ("ibex_start", "kit_setup", "kit_admin_key"):
        assert local_only not in remote
