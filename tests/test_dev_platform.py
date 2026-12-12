"""dev.sh's remote-platform mode (dev_platform.sh, local_kit_key.sh): the app runs here against
the local platform on another tailnet machine.

The agreed conditions, each pinned here:
  1. each ssh read is all-or-nothing: on a failure or an empty value nothing is set or written;
  2. the key and the runtime env never reach the container's configuration (no environment, no
     argument): they go on docker exec stdin into a tmpfs, the key 0400, before the app starts;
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

#: An image reference: lowercase registry/path:tag, optionally pinned by digest. No spaces, no
#: shell characters: the value goes into a Dockerfile and a compose file.
_IMAGE_REF = re.compile(r"[a-z0-9][a-z0-9._/-]*(?::[A-Za-z0-9._-]+)?(?:@sha256:[0-9a-f]{64})?")


def live_test_image(var: str, default: str, environ=os.environ) -> str:
    """The image a live Docker test runs: `var` when set, else today's Docker Hub name.

    CI sets both variables in test.yml to public.ecr.aws's copy of the Docker official images (the
    same digests, without Docker Hub's anonymous pull limit; ajna-app-infra#2077). A developer's
    machine sets neither and keeps today's names. Set but empty or malformed stops the run."""
    if var not in environ:
        return default
    value = environ[var]
    if not _IMAGE_REF.fullmatch(value):
        raise ValueError(f"{var} must be an image reference (registry/path:tag), got {value!r}")
    return value


PYTHON_IMAGE = live_test_image("AJNA_TEST_PYTHON_IMAGE", "python:3.12-alpine")
ALPINE_IMAGE = live_test_image("AJNA_TEST_ALPINE_IMAGE", "alpine:3.20")
ZONE = "mini.example.test"
TAILNET = "100.103.20.76"


def _fake_pem() -> str:
    return "\n".join(["-----BEGIN PRIVATE KEY-----", secrets.token_hex(24), secrets.token_hex(24),
                      "-----END PRIVATE KEY-----"])


def _runtime_env(token: str, origin: str = "origin-fake") -> str:
    return "\n".join([
        f"AJNA_SECRET_SCHEDULER_DISPATCH_TOKEN={token}",
        f"AJNA_ORIGIN_VERIFY_SECRET={origin}",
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
        'PLATFORM_KIT_DIR=".ajna/local/kit"',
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
@pytest.mark.parametrize("origin_line,why", [(None, "no AJNA_ORIGIN_VERIFY_SECRET"),
                                             ("AJNA_ORIGIN_VERIFY_SECRET=", "not NAME=value")])
def test_a_kit_without_an_origin_secret_is_refused(tmp_path, origin_line, why):
    """Without the secret the SDK checks no origin header: any tailnet peer could call the backend
    directly on its port."""
    lines = [line for line in _runtime_env("t").splitlines() if not line.startswith("AJNA_ORIGIN_VERIFY_SECRET=")]
    if origin_line:
        lines.append(origin_line)
    out = _harness(tmp_path, env_text="\n".join(lines), pem=_fake_pem(),
                   body='platform_load ajna-mini && echo STARTED; echo "MODE=$PLATFORM_MODE PEM=${#PLATFORM_RUNTIME_PEM}"')
    assert "STARTED" not in out.stdout and "MODE=0 PEM=0" in out.stdout
    assert why in out.stderr
    assert not (tmp_path / ".local").exists()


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


# ── the overlay and the hand-over: the values never in the container's configuration ─────────

@needs_bash
def test_the_overlay_holds_no_runtime_value_only_the_non_secret_settings(tmp_path):
    token, origin, pem = secrets.token_hex(16), secrets.token_hex(16), _fake_pem()
    out = _harness(tmp_path, env_text=_runtime_env(token, origin), pem=pem, body="platform_load ajna-mini")
    assert out.returncode == 0, out.stderr
    overlay = tmp_path / ".local" / "platform.compose.yml"
    text = overlay.read_text()
    assert stat.S_IMODE(overlay.stat().st_mode) == 0o600
    for value in (token, origin, "PRIVATE KEY", "AJNA_SECRET_", "AJNA_ORIGIN_VERIFY", "APP_PREFIX",
                  "AJNA_KIT_RUNTIME_KEY_PEM"):
        assert value not in text, value
    for line in (f'IBEX_API_URL: "https://ibexapi.{ZONE}"', f'COCKPIT_API_URL: "https://cockpit.{ZONE}"',
                 f'AJNA_LOCAL_ZONE: "{ZONE}"', 'AJNA_WORKLOAD_PROOF: "kit"', 'IBEX_CELL_ID: "local:dev:local-1"',
                 "AJNA_KIT_KEY_FILE: /run/ajna-kit/runtime.pem", "AJNA_KIT_DROP: /run/ajna-kit",
                 "- /run/ajna-kit:mode=0700"):
        assert line in text, line
    for secret in (token, origin, pem):
        assert secret not in out.stdout + out.stderr


@needs_bash
def test_the_hand_over_goes_on_stdin_only_key_then_env_then_ready(tmp_path):
    token, pem = secrets.token_hex(16), _fake_pem()
    log = tmp_path / "docker.log"
    out = _harness(tmp_path, env_text=_runtime_env(token), pem=pem, body="\n".join([
        "platform_load ajna-mini",
        "dc() { echo cid123; }",
        f'docker() {{ local n; n=$(ls "{tmp_path}"/stdin.* 2>/dev/null | wc -l | tr -d " ");'
        f' echo "ARGS $*" >> "{log}"; case "$*" in "exec -i "*) cat > "{tmp_path}/stdin.$n";; esac; }}',
        "platform_deliver",
    ]))
    assert out.returncode == 0, out.stderr
    calls = log.read_text().splitlines()
    assert [c.split("/run/ajna-kit/", 1)[1].split(".part")[0] if ".part" in c else c for c in calls[:2]] == ["runtime.pem", "runtime.env"]
    assert all(c.startswith("ARGS exec -i cid123 sh -c ") for c in calls[:2])
    assert calls[2] == "ARGS exec cid123 sh -c : > /run/ajna-kit/ready"
    for secret in (token, pem):
        assert secret not in log.read_text(), "a value must never be a docker argument"
        assert secret not in out.stdout + out.stderr
    assert (tmp_path / "stdin.0").read_text() == pem + "\n"
    assert token in (tmp_path / "stdin.1").read_text()


@needs_bash
def test_no_hand_over_when_the_backend_is_not_running(tmp_path):
    out = _harness(tmp_path, env_text=_runtime_env("t"), pem=_fake_pem(), body="\n".join([
        "platform_load ajna-mini", "dc() { :; }", 'docker() { echo "DOCKER $*"; }',
        "platform_deliver && echo DELIVERED"]))
    assert "DELIVERED" not in out.stdout and "DOCKER" not in out.stdout
    assert "not running" in out.stderr


needs_docker = pytest.mark.skipif(
    not shutil.which("docker") or subprocess.run(["docker", "info"], capture_output=True).returncode != 0,
    reason="needs a running Docker")


@needs_bash
@needs_docker
def test_live_docker_inspect_holds_neither_the_key_nor_the_token(tmp_path):
    """A real container with the overlay's tmpfs, handed over by the real platform_deliver: its
    configuration (docker inspect) holds neither value; the tmpfs has both, the key 0400."""
    token, pem = secrets.token_hex(16), _fake_pem()
    name = f"ajna-kit-drop-test-{secrets.token_hex(4)}"
    subprocess.run(["docker", "run", "-d", "--rm", "--name", name, "--tmpfs", "/run/ajna-kit:mode=0700",
                    "-e", "AJNA_KIT_DROP=/run/ajna-kit", ALPINE_IMAGE, "sleep", "120"],
                   check=True, capture_output=True)
    try:
        out = _harness(tmp_path, env_text=_runtime_env(token), pem=pem, body="\n".join([
            "platform_load ajna-mini", f"dc() {{ docker ps -q --filter name={name}; }}", "platform_deliver"]))
        assert out.returncode == 0, out.stderr
        inspect = subprocess.run(["docker", "inspect", name], capture_output=True, text=True, check=True).stdout
        assert token not in inspect and "PRIVATE KEY" not in inspect
        inside = subprocess.run(["docker", "exec", name, "sh", "-c",
                                 "cat /run/ajna-kit/runtime.env; stat -c %a /run/ajna-kit; ls /run/ajna-kit"],
                                capture_output=True, text=True, check=True).stdout
        assert f"AJNA_SECRET_SCHEDULER_DISPATCH_TOKEN={token}" in inside
        assert "700" in inside and "ready" in inside and "runtime.pem" in inside
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)


@needs_bash
def test_no_bind_address_outside_the_tailnet(tmp_path):
    out = _harness(tmp_path, env_text=_runtime_env("t"), pem=_fake_pem(),
                   body="AJNA_BIND_ADDR=0.0.0.0 platform_bind_addr && echo BOUND")
    assert "BOUND" not in out.stdout and "not 100.64.0.0/10" in out.stderr


# ── 2. in the container: wait for the hand-over, key 0400, env loaded, then the app ───────────

def _drop(tmp_path: Path, mount_type: str = "tmpfs", *, ready: bool = True, pem: str | None = None,
          env_text: str | None = None, wait: int = 2) -> subprocess.CompletedProcess:
    d = tmp_path / "run-ajna-kit"
    d.mkdir()
    mounts = tmp_path / "mounts"
    mounts.write_text(f"overlay / overlay rw 0 0\n{mount_type} {d} {mount_type} rw 0 0\n")
    if pem is not None:
        (d / "runtime.pem").write_text(pem + "\n")
    if env_text is not None:
        (d / "runtime.env").write_text(env_text + "\n")
    if ready:
        (d / "ready").write_text("")
    script = (f'KIT_MOUNTS="{mounts}" KIT_DROP_WAIT_S={wait}; . "{KIT_KEY_SH}"; kit_load_drop || exit 3; '
              'sh -c \'echo "CHILD_TOKEN=${AJNA_SECRET_SCHEDULER_DISPATCH_TOKEN:-unset} FILE=$AJNA_KIT_KEY_FILE '
              'PREFIX=${APP_PREFIX:-unset} ODD=${ODD:-unset}"\'')
    return subprocess.run([SH, "-c", script], capture_output=True, text=True, timeout=30,
                          env={"PATH": os.environ["PATH"], "AJNA_KIT_DROP": str(d)})


@pytest.mark.skipif(not SH, reason="needs sh")
def test_the_hand_over_is_loaded_the_key_0400_and_the_env_file_removed(tmp_path):
    token, pem = secrets.token_hex(16), _fake_pem()
    out = _drop(tmp_path, pem=pem, env_text=f"AJNA_SECRET_SCHEDULER_DISPATCH_TOKEN={token}\nAPP_PREFIX=acme\n"
                                            "ODD=$(touch /tmp/never) `x` $HOME")
    assert out.returncode == 0, out.stderr
    key = tmp_path / "run-ajna-kit" / "runtime.pem"
    assert f"CHILD_TOKEN={token} FILE={key} PREFIX=acme" in out.stdout
    assert "ODD=$(touch /tmp/never) `x` $HOME" in out.stdout, "a value is never evaluated"
    assert stat.S_IMODE(key.stat().st_mode) == 0o400
    assert not (tmp_path / "run-ajna-kit" / "runtime.env").exists()
    assert not (tmp_path / "run-ajna-kit" / "ready").exists()
    assert not (tmp_path / "run-ajna-kit" / "origin-verify").exists()   # no secret in this env


@pytest.mark.skipif(not SH, reason="needs sh")
def test_the_origin_secret_gets_its_own_0400_file_for_the_healthcheck(tmp_path):
    origin = secrets.token_hex(16)
    out = _drop(tmp_path, pem=_fake_pem(), env_text=f"AJNA_ORIGIN_VERIFY_SECRET={origin}\nAPP_PREFIX=acme")
    assert out.returncode == 0, out.stderr
    f = tmp_path / "run-ajna-kit" / "origin-verify"
    assert f.read_text() == origin and stat.S_IMODE(f.stat().st_mode) == 0o400
    assert origin not in out.stdout + out.stderr


def _healthcheck_code(path: Path, port: int) -> str:
    """The compose healthcheck's Python, aimed at a test file and port."""
    line = next(c for c in (ROOT / "docker-compose.local.yml").read_text().splitlines()
                if "urllib.request.urlopen" in c and "X-Ajna-Origin-Verify" in c)
    code = line.strip()[3:-1]                                  # - "<code>"
    return code.replace("/run/ajna-kit/origin-verify", str(path)).replace("localhost:8000", f"127.0.0.1:{port}")


@pytest.mark.skipif(not SH, reason="needs sh")
def test_a_directory_that_is_not_a_tmpfs_is_refused(tmp_path):
    out = _drop(tmp_path, "ext4", pem=_fake_pem(), env_text="A=1")
    assert out.returncode == 3 and "not a tmpfs mount" in out.stderr


@pytest.mark.skipif(not SH, reason="needs sh")
def test_no_hand_over_in_time_stops_the_start(tmp_path):
    out = _drop(tmp_path, ready=False, wait=1)
    assert out.returncode == 3 and "run ./dev.sh start" in out.stderr


@pytest.mark.skipif(not SH, reason="needs sh")
@pytest.mark.parametrize("env_text", ["lower=1", "1A=2", "NOEQUALS", "A-B=1"])
def test_a_bad_runtime_env_line_stops_the_start(tmp_path, env_text):
    out = _drop(tmp_path, pem=_fake_pem(), env_text=env_text)
    assert out.returncode == 3 and "not NAME=value" in out.stderr


@pytest.mark.skipif(not SH, reason="needs sh")
def test_an_incomplete_hand_over_stops_the_start(tmp_path):
    out = _drop(tmp_path, pem=None, env_text="A=1")
    assert out.returncode == 3 and "incomplete" in out.stderr


def test_local_start_loads_the_hand_over_before_the_app_or_any_command_starts():
    text = (ROOT / "local_start.sh").read_text()
    step = text.index("kit_load_drop || exit 1")
    assert text.index('if [ -n "${AJNA_KIT_DROP:-}" ]; then') < step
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
    # The remote block that swaps the kit's key FILES (dc also has one for the CA, chosen by the
    # platform's declared TLS: test_dev_sh_kit_instance.py).
    blocks = [b.split("fi\n", 1)[0] for b in dc.split('if [ "${PLATFORM_MODE:-0}" = "1" ]; then')[1:]]
    remote = next(b for b in blocks if "runtime_key=" in b)
    assert "runtime_key=/nonexistent; deploy_key=/nonexistent" in remote
    assert 'files+=(-f "$PLATFORM_OVERLAY")' in remote
    # The app's compose project is the kit's name.
    assert 'docker compose -p "$KIT_APP_PROJECT" "${files[@]}" "$@"' in dc


def test_start_loads_the_platform_before_compose_and_runs_no_local_db_setup():
    start = _dev_function("cmd_start")
    load = start.index('platform_load "$AJNA_PLATFORM_HOST" || exit 1')
    assert load < start.index("dc up -d --build")
    # remote: the backend alone first with its hand-over (platform_up), THEN the rest, which
    # must not recreate the backend again
    up = start.index("platform_up || exit 1")
    assert up < start.index("dc up -d --build $recreate")
    assert start.index('recreate=""', up) < start.index("dc up -d --build $recreate")
    remote = start[load:start.index("elif [ -z \"$svc\" ]")]
    assert "_FIRST_START=0" in remote
    for local_only in ("ibex_start", "kit_setup", "kit_admin_key"):
        assert local_only not in remote



@needs_bash
@pytest.mark.parametrize("platform,checked_data", [("", True), ("ajna-mini", False)])
def test_the_local_data_service_repos_are_checked_only_without_a_remote_platform(tmp_path, platform, checked_data):
    """The remote mode runs no local data service, so its repos are not checked (a stale clone
    there must not stop the start); the libraries the app mounts still are."""
    repos = {}
    for name in ("ibexdb", "sdk", "bricks", "ui", "plugins", "self"):
        (tmp_path / name / ".git").mkdir(parents=True)
        repos[name] = tmp_path / name
    log = tmp_path / "git.log"
    script = "\n".join([
        "set -euo pipefail", 'error() { echo "ERROR $*" >&2; }', 'warn() { echo "WARN $*" >&2; }',
        f'git() {{ echo "$2" >> "{log}"; case "$3" in fetch) return 0;; rev-list) echo 0;; *) basename "$2";; esac; }}',
        f'IBEX_REPOS=("{repos["ibexdb"]}|x|main")',
        f'AJNA_SDK_PATH="{repos["sdk"]}" AJNA_BRICKS_PATH="{repos["bricks"]}" UI_DIR="{repos["ui"]}"',
        f'PLUGINS_DIR="{repos["plugins"]}" SCRIPT_DIR="{repos["self"]}"',
        "SDK_BRANCH=main BRICKS_BRANCH=main UI_BRANCH=develop PLUGINS_BRANCH=main SELF_BRANCH=develop",
        f'AJNA_PLATFORM_HOST="{platform}"', "PROJECT_NAME=acme", _dev_function("pin_var"), _dev_function("pinned_commit"), _dev_function("check_current"), "check_current; echo OK",
    ])
    out = subprocess.run([BASH, "-c", script], capture_output=True, text=True, timeout=30)
    assert "OK" in out.stdout, out.stderr
    seen = set(log.read_text().split())
    assert (str(repos["ibexdb"]) in seen) is checked_data
    for name in ("sdk", "bricks", "ui", "plugins", "self"):
        assert str(repos[name]) in seen, name



@needs_bash
def test_platform_up_starts_the_backend_alone_then_hands_over(tmp_path):
    """One `up` of the backend and the UI would wait for the backend's health, which only the
    hand-over after it can give (a deadlock): the backend starts alone, recreated, then the
    hand-over."""
    out = _harness(tmp_path, env_text=_runtime_env("t"), pem=_fake_pem(), body="\n".join([
        "platform_load ajna-mini",
        'dc() { echo "DC $*"; }', 'platform_deliver() { echo "DELIVER"; }', "platform_up"]))
    assert out.returncode == 0, out.stderr
    assert out.stdout.splitlines()[-2:] == ["DC up -d --build --force-recreate --no-deps backend", "DELIVER"]


@needs_bash
@needs_docker
def test_live_compose_the_backend_and_ui_start_with_the_hand_over(tmp_path):
    """The real start sequence on real compose: a backend that waits for the hand-over before it
    is healthy, and a UI that waits for a healthy backend (as the template's compose)."""
    project = f"ajna-kit-order-{secrets.token_hex(3)}"
    compose = tmp_path / "c.yml"
    compose.write_text(
        "services:\n"
        f"  backend:\n    image: {ALPINE_IMAGE}\n    tmpfs: ['/run/ajna-kit:mode=0700']\n"
        "    command: ['sh', '-c', 'until [ -f /run/ajna-kit/ready ]; do sleep 1; done; "
        "touch /tmp/healthy; sleep 300']\n"
        "    healthcheck: {test: ['CMD', 'test', '-f', '/tmp/healthy'], interval: 1s, retries: 60}\n"
        f"  ui:\n    image: {ALPINE_IMAGE}\n    command: ['sleep', '300']\n"
        "    depends_on: {backend: {condition: service_healthy}}\n")
    try:
        out = _harness(tmp_path, env_text=_runtime_env("t"), pem=_fake_pem(), body="\n".join([
            "platform_load ajna-mini",
            f'dc() {{ docker compose -p {project} -f "{compose}" "$@"; }}',
            "platform_up",
            "dc up -d",
            'docker inspect -f "{{.State.Health.Status}}" "$(dc ps -q backend)"',
            'docker inspect -f "{{.State.Status}}" "$(dc ps -q ui)"']))
        assert out.returncode == 0, out.stderr[-2000:]
        assert out.stdout.splitlines()[-2:] == ["healthy", "running"]
    finally:
        subprocess.run(["docker", "compose", "-p", project, "-f", str(compose), "down", "-t", "1"],
                       capture_output=True)



_HEADER_SERVER = """
import http.server, os, sys
want = sys.argv[2]
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200 if self.headers.get("X-Ajna-Origin-Verify") == want else 403)
        self.end_headers()
    def log_message(self, *a):
        pass
http.server.HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
"""


@pytest.mark.parametrize("source,ok", [("env", True), ("file", True), ("none", False)])
def test_the_healthcheck_sends_the_header_from_the_env_or_the_hand_over_file(tmp_path, source, ok):
    """The compose healthcheck's own code against a server that answers 200 only WITH the header:
    the secret comes from the env (local mode) or the tmpfs file (remote mode)."""
    import socket
    import sys
    import time
    origin = secrets.token_hex(16)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = subprocess.Popen([sys.executable, "-c", _HEADER_SERVER, str(port), origin])
    try:
        time.sleep(0.5)
        f = tmp_path / "origin-verify"
        if source == "file":
            f.write_text(origin)
        env = {"PATH": os.environ["PATH"], **({"AJNA_ORIGIN_VERIFY_SECRET": origin} if source == "env" else {})}
        out = subprocess.run([sys.executable, "-c", _healthcheck_code(f, port)], env=env,
                             capture_output=True, text=True, timeout=20)
        assert (out.returncode == 0) is ok, out.stderr[-400:]
        assert origin not in out.stdout + out.stderr
    finally:
        server.kill()


def test_the_health_compose_mounts_nothing_from_the_host():
    """The live test's compose runs a built image and bind-mounts no host path. A CI runner's Docker
    daemon can sit outside the job's container (CodeBuild): it cannot see the job's /tmp, makes an
    empty directory for each source it cannot see, and the backend exits 1 (ibexresident-backend#20)."""
    text = _health_compose("ajna-kit-health-img:abc123", "'probe'")
    assert "volumes" not in text
    assert "image: ajna-kit-health-img:abc123\n" in text
    assert PYTHON_IMAGE not in text


@needs_bash
@needs_docker
def test_live_compose_the_healthcheck_passes_through_the_real_loader_with_the_header(tmp_path):
    """A python backend that loads the hand-over with the REAL local_kit_key.sh, then serves /health
    only WITH the header; its healthcheck is the template's own. Healthy only through the file."""
    project = f"ajna-kit-health-{secrets.token_hex(3)}"
    image = f"{project}-img:test"
    # The REAL loader and the server go into an image: `docker build` sends its context to the
    # daemon, so this works where the daemon cannot see this process's files (see the test above).
    context = tmp_path / "image"
    context.mkdir()
    shutil.copyfile(KIT_KEY_SH, context / "k.sh")
    (context / "server.py").write_text(_HEADER_SERVER.replace('want = sys.argv[2]',
                                                              'want = os.environ["AJNA_ORIGIN_VERIFY_SECRET"]'))
    (context / "Dockerfile").write_text(f"FROM {PYTHON_IMAGE}\nCOPY k.sh server.py /\n")
    health = next(c for c in (ROOT / "docker-compose.local.yml").read_text().splitlines()
                  if "urllib.request.urlopen" in c and "X-Ajna-Origin-Verify" in c).strip()[2:]
    compose = tmp_path / "c.yml"
    compose.write_text(_health_compose(image, health))
    token, origin = secrets.token_hex(16), secrets.token_hex(16)
    try:
        built = subprocess.run(["docker", "build", "-q", "-t", image, str(context)],
                               capture_output=True, text=True, timeout=300, check=False)
        assert built.returncode == 0, built.stderr[-2000:]
        out = _harness(tmp_path, env_text=_runtime_env(token, origin), pem=_fake_pem(), body="\n".join([
            "platform_load ajna-mini",
            f'dc() {{ docker compose -p {project} -f "{compose}" "$@"; }}',
            # On a failed start, print the backend's own output: CI logs nothing else from it.
            'backend_output() { echo "--- backend output:" >&2; dc logs --no-color backend >&2 || true; exit 1; }',
            "platform_up || backend_output", "dc up -d || backend_output",
            'docker inspect -f "{{.State.Health.Status}}" "$(dc ps -q backend)"']))
        assert out.returncode == 0, out.stderr[-2000:]
        assert out.stdout.splitlines()[-1] == "healthy"
        inspect = subprocess.run(["docker", "compose", "-p", project, "-f", str(compose), "ps", "-q", "backend"],
                                 capture_output=True, text=True).stdout.strip()
        config = subprocess.run(["docker", "inspect", inspect], capture_output=True, text=True).stdout
        assert origin not in config and token not in config
    finally:
        subprocess.run(["docker", "compose", "-p", project, "-f", str(compose), "down", "-t", "1"],
                       capture_output=True)
        subprocess.run(["docker", "rmi", "-f", image], capture_output=True, check=False)


WORKFLOW = ROOT / ".github" / "workflows" / "test.yml"
ECR_PUBLIC_LIBRARY = "public.ecr.aws/docker/library/"


@pytest.mark.parametrize("var,default", [("AJNA_TEST_PYTHON_IMAGE", "python:3.12-alpine"),
                                         ("AJNA_TEST_ALPINE_IMAGE", "alpine:3.20")])
def test_a_live_test_image_keeps_todays_name_when_its_variable_is_unset(var, default):
    """A developer's machine sets neither variable: the live tests run today's images."""
    assert live_test_image(var, default, environ={}) == default


def test_a_live_test_image_comes_from_its_variable_when_set():
    image = f"{ECR_PUBLIC_LIBRARY}python:3.12-alpine"
    assert live_test_image("AJNA_TEST_PYTHON_IMAGE", "python:3.12-alpine",
                           environ={"AJNA_TEST_PYTHON_IMAGE": image}) == image


@pytest.mark.parametrize("value", ["", " ", "python:3.12-alpine; rm -rf /", "Python:3.12"])
def test_a_live_test_image_variable_that_is_not_an_image_reference_stops_the_run(value):
    """Set but empty or malformed is a mistake, never a silent return to the default."""
    with pytest.raises(ValueError, match="AJNA_TEST_PYTHON_IMAGE"):
        live_test_image("AJNA_TEST_PYTHON_IMAGE", "python:3.12-alpine",
                        environ={"AJNA_TEST_PYTHON_IMAGE": value})


def test_the_module_images_are_the_resolved_variables():
    assert PYTHON_IMAGE == live_test_image("AJNA_TEST_PYTHON_IMAGE", "python:3.12-alpine")
    assert ALPINE_IMAGE == live_test_image("AJNA_TEST_ALPINE_IMAGE", "alpine:3.20")


LIVE_IMAGES = {"AJNA_TEST_PYTHON_IMAGE": "python:3.12-alpine", "AJNA_TEST_ALPINE_IMAGE": "alpine:3.20"}


#: A step that runs the suite: pytest itself, or ci/test.sh (which runs pytest; pinned below).
_RUNS_THE_SUITE = re.compile(r"\bpytest\b|\bci/test\.sh\b")


def _workflow_jobs(text: str) -> dict:
    """{job name: its lines}, read by indentation: a job is a 2-space key under `jobs:`. No YAML
    library: the template-self job installs pytest only."""
    lines = text.splitlines()
    if "jobs:" not in lines:
        return {}
    jobs, name = {}, None
    for line in lines[lines.index("jobs:") + 1:]:
        if line and not line.startswith(" "):
            break  # the next top-level key ends `jobs:`
        key = re.fullmatch(r"  ([A-Za-z0-9_-]+):\s*", line)
        if key:
            name = key.group(1)
            jobs[name] = []
        elif name:
            jobs[name].append(line)
    return jobs


def _job_env(job: list) -> dict:
    """The job-level `env:` block (4-space `env:`, 6-space entries); comments and blank lines in it
    are skipped. A step's own env does not count: it reaches only that step."""
    env, inside = {}, False
    for line in job:
        if re.fullmatch(r"    env:\s*", line):
            inside = True
        elif inside and (not line.strip() or line.strip().startswith("#")):
            continue
        elif inside and (entry := re.fullmatch(r"      ([A-Za-z_][A-Za-z0-9_]*): *(.*?)\s*", line)):
            env[entry.group(1)] = entry.group(2).strip("\"'")
        else:
            inside = False
    return env


def _live_image_problems(text: str) -> list:
    """Every job whose steps run the suite sets both variables, in its job env, to the ECR Public
    copy at the default's tag; at least one such job exists. The jobs come from the workflow itself,
    so the same rule holds in the template (2 suite jobs) and in an app (1)."""
    suite = {name: job for name, job in _workflow_jobs(text).items()
             if any(_RUNS_THE_SUITE.search(line) for line in job if not line.strip().startswith("#"))}
    if not suite:
        return ["no job in the workflow runs the suite (pytest or ci/test.sh)"]
    problems = []
    for name, job in suite.items():
        env = _job_env(job)
        for var, default in LIVE_IMAGES.items():
            want = f"{ECR_PUBLIC_LIBRARY}{default}"
            if env.get(var) != want:
                problems.append(f"job {name}: {var} is {env.get(var)!r}, must be {want!r}")
    return problems


def test_ci_test_sh_runs_pytest():
    """A job that runs ci/test.sh runs the suite: _RUNS_THE_SUITE relies on it."""
    text = (ROOT / "ci" / "test.sh").read_text(encoding="utf-8")
    assert re.search(r"^[^#\n]*python -m pytest\b", text, re.M)


_FIXTURE_ENV = "".join(f"      {v}: {ECR_PUBLIC_LIBRARY}{d}\n" for v, d in LIVE_IMAGES.items())


def _fixture_job(name: str, run: str, env: str = _FIXTURE_ENV) -> str:
    return (f"  {name}:\n    runs-on: ubuntu-latest\n" + (f"    env:\n{env}" if env else "")
            + f"    steps:\n      - name: {name} step\n        run: |\n          {run}\n")


def test_live_image_check_passes_a_one_job_workflow():
    """An app's test.yml has ONE suite job (backend-tests): the same check must hold there."""
    assert _live_image_problems("jobs:\n" + _fixture_job("backend-tests", "ci/test.sh")) == []


def test_live_image_check_passes_two_suite_jobs_and_ignores_a_job_without_pytest():
    text = "jobs:\n" + _fixture_job("tests", "ci/test.sh") + _fixture_job(
        "self", "python -m pytest -m no_sdk tests") + _fixture_job("lint", "ruff check .", env="")
    assert _live_image_problems(text) == []


def test_live_image_check_names_a_suite_job_without_the_variables():
    text = "jobs:\n" + _fixture_job("tests", "ci/test.sh") + _fixture_job(
        "self", "python -m pytest tests", env="")
    problems = _live_image_problems(text)
    assert problems and all("self" in p for p in problems), problems


def test_live_image_check_refuses_another_tag_or_registry():
    wrong = _FIXTURE_ENV.replace("alpine:3.20", "alpine:3.21").replace(
        f"{ECR_PUBLIC_LIBRARY}python", "python")
    problems = _live_image_problems("jobs:\n" + _fixture_job("backend-tests", "ci/test.sh", env=wrong))
    assert len(problems) == 2 and all("backend-tests" in p for p in problems), problems


def test_live_image_check_needs_a_suite_job():
    problems = _live_image_problems("jobs:\n" + _fixture_job("lint", "ruff check .", env=""))
    assert problems and "no job" in problems[0], problems


def test_ci_pulls_the_live_test_images_from_ecr_public_not_docker_hub():
    """Every job of test.yml that runs the suite sets each variable to public.ecr.aws's copy of the
    Docker official image (the same digests, without Docker Hub's anonymous pull limit;
    ajna-app-infra#2077), at the same tag as the default, so CI and a developer's machine run the
    same image. The rule holds unchanged in the template (2 jobs) and in an app (1 job)."""
    assert _live_image_problems(WORKFLOW.read_text(encoding="utf-8")) == []


def _health_compose(image: str, health: str) -> str:
    """The live test's compose: a backend that loads the hand-over with the real loader, then serves
    /health with the template's own healthcheck; a UI that waits for it. No host bind mount."""
    return (
        f"services:\n  backend:\n    image: {image}\n"
        "    tmpfs: ['/run/ajna-kit:mode=0700']\n"
        "    environment: {AJNA_KIT_DROP: /run/ajna-kit, KIT_DROP_WAIT_S: '60'}\n"
        "    command: ['sh', '-c', '. /k.sh && kit_load_drop && exec python /server.py 8000']\n"
        "    healthcheck:\n      test: [CMD, python, -c, " + health + "]\n"
        "      interval: 1s\n      retries: 60\n"
        f"  ui:\n    image: {ALPINE_IMAGE}\n    command: ['sleep', '300']\n"
        "    depends_on: {backend: {condition: service_healthy}}\n")
