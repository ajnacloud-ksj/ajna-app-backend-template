"""Shared helpers of the developer-session tests: the bash harness, an independent canonical
string, openssl verification and a local stub of the relay. No real network, no real key: every
key is made per run."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SESSION_SH = ROOT / "dev_session.sh"
SESSION_LIB = ROOT / "dev_session_lib.sh"


def session_text() -> str:
    """The files of the developer mode (session, lib, door checks), as one text."""
    return SESSION_SH.read_text() + SESSION_LIB.read_text() + (ROOT / "dev_door.sh").read_text()
PLATFORM_SH = ROOT / "dev_platform.sh"
BASH = shutil.which("bash") or ""
OPENSSL = shutil.which("openssl") or ""
DOOR_HOST = "devs.acme.example.test"
DOOR = f"https://{DOOR_HOST}"
RELAY = "/api/v1/dev/relay"
PREFIX = "AJNA-DEV-REQ-V1"
_IMAGE = re.compile(r"[a-z0-9][a-z0-9._/-]*(:[A-Za-z0-9_.-]+)?")


def _alpine_image() -> str:
    """The image of the live Docker test: AJNA_TEST_ALPINE_IMAGE when set (CI), else Docker Hub's."""
    if "AJNA_TEST_ALPINE_IMAGE" not in os.environ:
        return "alpine:3.20"
    value = os.environ["AJNA_TEST_ALPINE_IMAGE"]
    if not _IMAGE.fullmatch(value):
        raise ValueError(f"AJNA_TEST_ALPINE_IMAGE must be an image reference, got {value!r}")
    return value


ALPINE_IMAGE = _alpine_image()


def canonical(method: str, host: str, path: str, ts: str, nonce: str, fp: str, body: bytes) -> bytes:
    """Spec 3.4, written again here on purpose: the shell's string must equal this one."""
    return "\n".join([PREFIX, method, host, path, str(ts), nonce, fp,
                      hashlib.sha256(body).hexdigest()]).encode("utf-8")


def verifies(public_pem: str, message: bytes, signature_der: bytes, work: Path) -> bool:
    """openssl's own check of a DER ECDSA P-256 SHA-256 signature."""
    work.mkdir(parents=True, exist_ok=True)
    (work / "pub.pem").write_text(public_pem)
    (work / "msg.bin").write_bytes(message)
    (work / "sig.der").write_bytes(signature_der)
    out = subprocess.run([OPENSSL, "dgst", "-sha256", "-verify", str(work / "pub.pem"),
                          "-signature", str(work / "sig.der"), str(work / "msg.bin")],
                         capture_output=True, text=True, timeout=30)
    return out.returncode == 0 and "Verified OK" in out.stdout


def public_pem(key_file: Path) -> str:
    return subprocess.run([OPENSSL, "ec", "-in", str(key_file), "-pubout"], capture_output=True,
                          text=True, check=True, timeout=30).stdout


def fingerprint(key_file: Path) -> str:
    der = subprocess.run([OPENSSL, "ec", "-in", str(key_file), "-pubout", "-outform", "DER"],
                         capture_output=True, check=True, timeout=30).stdout
    return hashlib.sha256(der).hexdigest()


def key_file(tmp_path: Path) -> Path:
    return tmp_path / "cfg" / "ajna" / "dev-session" / "machine.pem"


def harness(tmp_path: Path, body: str, *, env: dict | None = None,
            timeout: int = 60) -> subprocess.CompletedProcess:
    """Source dev_platform.sh and dev_session.sh with the helpers of dev.sh they use, then run BODY."""
    work = tmp_path / "repo"
    work.mkdir(exist_ok=True)
    if not (work / ".env").exists():
        (work / ".env").write_text("APP_NAME=acme\n")
    zones = work / ".ajna" / "dev-door-zones"
    if not zones.exists():
        zones.parent.mkdir(exist_ok=True)
        zones.write_text("# the zones a developer door can be in\nexample.test\n")
    script = "\n".join([
        "set -euo pipefail",
        f'SCRIPT_DIR="{work}"', f'COMPOSE_FILE="{ROOT}/docker-compose.local.yml"',
        f'BACKEND_ENV="{work}/.env"', f'BACKEND_ENV_EXAMPLE="{work}/.env.example"',
        f'UI_DIR="{work}/ui"', f'PLUGINS_DIR="{work}/plugins"',
        'error() { echo "ERROR $*" >&2; }', 'info() { echo "INFO $*"; }', 'warn() { echo "WARN $*" >&2; }',
        "_env_val() { awk -v k=\"${1}=\" 'index($0, k) == 1 { print substr($0, length(k) + 1); exit }' \"$2\" 2>/dev/null || true; }",
        "_sha256() { if command -v sha256sum >/dev/null 2>&1; then sha256sum | cut -d' ' -f1; else shasum -a 256 | cut -d' ' -f1; fi; }",
        "kit_app() { echo acme; }", "ui_lock_hash() { echo missing; }",
        f'. "{ROOT / "dev_dx.sh"}"', f'. "{PLATFORM_SH}"', f'. "{SESSION_SH}"',
        body,
    ])
    full_env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path / "home"),
                "XDG_CONFIG_HOME": str(tmp_path / "cfg"),
                # dev_dx.sh's terminal line: a file, never the real terminal of the test run.
                "DX_TTY": str(tmp_path / "tty"), **(env or {})}
    (tmp_path / "home").mkdir(exist_ok=True)
    return subprocess.run([BASH, "-c", script], capture_output=True, text=True, timeout=timeout, env=full_env)


def use_stub(port: int) -> str:
    """Shell lines: the door (its host is what the signature names), with the stub as the server."""
    return (f'dev_session_door "{DOOR}"\nDEV_SESSION_BASE_URL="http://127.0.0.1:{port}"\n'
            'DEV_SESSION_CURL_PROTO="=http"\ndev_session_key\n'
            # A start stores the data mode beside the session before anything asks for a token.
            'dev_branch_store')


_STUB = r"""
import http.server, json, sys
port, plan_file, log_file = int(sys.argv[1]), sys.argv[2], sys.argv[3]
plan = json.load(open(plan_file))
class H(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        with open(log_file, "a") as f:
            f.write(json.dumps({"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()},
                                "body": body.decode("utf-8")}) + "\n")
        steps = plan.get(self.path) or [[404, {"code": "not_found", "error": "no such route"}]]
        status, answer = steps.pop(0) if len(steps) > 1 else steps[0]
        data = json.dumps(answer).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)
    def log_message(self, *a):
        pass
http.server.HTTPServer(("127.0.0.1", port), H).serve_forever()
"""


class Relay:
    """A local stand-in for the deployed app's relay: scripted answers per path, every request
    logged. ``plan`` is {path: [[status, json], ...]}; the last step of a path repeats."""

    def __init__(self, tmp_path: Path, plan: dict):
        self.dir = tmp_path / f"relay-{len(list(tmp_path.glob('relay-*')))}"
        self.dir.mkdir()
        self.log = self.dir / "requests.jsonl"
        (self.dir / "plan.json").write_text(json.dumps(plan))
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.proc = subprocess.Popen([sys.executable, "-c", _STUB, str(self.port),
                                      str(self.dir / "plan.json"), str(self.log)])
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", self.port), timeout=0.2).close()
                return
            except OSError:
                time.sleep(0.05)
        raise RuntimeError("the relay stub did not start")

    def requests(self, path: str | None = None) -> list[dict]:
        if not self.log.exists():
            return []
        rows = [json.loads(line) for line in self.log.read_text().splitlines()]
        return [r for r in rows if path is None or r["path"] == path]

    def close(self) -> None:
        self.proc.kill()
        self.proc.wait(timeout=10)
