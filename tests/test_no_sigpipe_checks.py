"""No check in the template scripts can take SIGPIPE (template #107).

Under `set -euo pipefail`, a writer piped into a reader that exits early (`grep -q`, `head -1`)
can be killed by SIGPIPE (exit 141) when the reader stops reading; pipefail then makes the
pipeline fail. A FOUND line became a refusal at random (4/3000 runs with a 411-byte env on Linux
bash 5; 3000/3000 with a 108 KB env), and it turned takshaai-backend #86's CI red.

1. A guard: no script pipes a writer into `grep -q` or `head`.
2. A repeat test: each fixed check, the real function from the script, runs 1000 times on a
   large env (>= 100 KB) and never refuses a good input.
"""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.no_sdk

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ("dev.sh", "dev_platform.sh", "dev_session.sh", "dev_session_lib.sh", "dev_branch.sh", "dev_door.sh", "dev_dx.sh", "local_kit_key.sh", "local_dev_session.sh",
           "local_start.sh", "ci/test.sh")
BASH = shutil.which("bash") or ""
needs_bash = pytest.mark.skipif(not BASH, reason="needs bash")
RUNS = 1000

# A pipe into a reader that can stop before its writer is done.
EARLY_EXIT_READER = re.compile(r"\|\s*(grep\s+-[A-Za-z]*q|head\b)")


def _text(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def _function(script: str, name: str) -> str:
    match = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", _text(script), re.MULTILINE | re.DOTALL)
    assert match, f"{script} defines no {name}"
    return match.group(0)


def test_no_script_pipes_a_writer_into_an_early_exit_reader():
    found = [f"{name}:{n}: {line.strip()}"
             for name in SCRIPTS if (ROOT / name).exists()
             for n, line in enumerate(_text(name).splitlines(), 1)
             if not line.lstrip().startswith("#") and EARLY_EXIT_READER.search(line)]
    assert not found, "SIGPIPE under pipefail (template #107); use a here-string or awk:\n" + "\n".join(found)


def test_the_guard_finds_each_old_form():
    for old in ("printf '%s\\n' \"$x\" | grep -qE '^K=.+'", "echo \"$x\" | grep -q ok",
                "sed -n 's/^K=//p' | head -1", "git tag | head -n 1", "printf '%s\\n' \"$d\" | head -10"):
        assert EARLY_EXIT_READER.search(old), old


def _big_env(first: str) -> str:
    """A good env of >= 100 KB with the wanted line FIRST, so an early reader stops at once."""
    filler = "".join(f"AJNA_FILLER_{i:05d}={'x' * 100}\n" for i in range(1100))
    text = first + "\n" + filler
    assert len(text) >= 100_000
    return text


def _repeat(tmp_path: Path, setup: str, check: str, expect: str = "") -> None:
    """Runs CHECK RUNS times in one bash under pipefail; every run must succeed (and print EXPECT)."""
    script = "\n".join([
        "set -euo pipefail", 'error() { echo "ERROR $*" >&2; }', "info() { :; }", setup,
        # As dev.sh runs it: errexit on, outside any `if`/`||`/`$()` (each of those turns it off).
        f"fails=0; for _ in $(seq {RUNS}); do",
        f"  set +e; ( set -e; {check} ) > out.txt 2>/dev/null; rc=$?; set -e",
        f"  if [ $rc -ne 0 ] || [ \"$(cat out.txt)\" != {expect!r} ]; then fails=$((fails + 1)); fi",
        "done", 'echo "FAILS=$fails"',
    ])
    # From a file: a >= 100 KB env in a `bash -c` argument exceeds Linux's 128 KB argument limit.
    path = tmp_path / "repeat.sh"
    path.write_text(script, encoding="utf-8")
    out = subprocess.run([BASH, str(path)], capture_output=True, text=True, timeout=600, cwd=tmp_path,
                         check=False)
    assert out.returncode == 0, out.stderr[-2000:]
    assert out.stdout.strip().endswith("FAILS=0"), out.stdout[-500:]


@needs_bash
def test_env_val_never_fails_on_a_large_env_file(tmp_path):
    (tmp_path / "big.env").write_text(_big_env("APP_NAME=takshaai"), encoding="utf-8")
    _repeat(tmp_path, _function("dev.sh", "_env_val"), "_env_val APP_NAME big.env", "takshaai")


@needs_bash
def test_the_platform_origin_secret_is_read_whole_on_a_large_env(tmp_path):
    env = _big_env("AJNA_ORIGIN_VERIFY_SECRET=origin-fake")
    setup = "\n".join(["PLATFORM_MODE=1", f"PLATFORM_RUNTIME_ENV={_sh(env)}",
                       _function("dev.sh", "kit_origin_secret")])
    _repeat(tmp_path, setup, "kit_origin_secret", "origin-fake")


@needs_bash
def test_the_platform_zone_is_read_whole_on_a_large_env(tmp_path):
    env = _big_env("AJNA_SIGNIN_ZONE=kit.test")
    setup = "\n".join(["unset AJNA_LOCAL_ZONE", f"PLATFORM_RUNTIME_ENV={_sh(env)}",
                       _function("dev_platform.sh", "platform_zone")])
    _repeat(tmp_path, setup, "platform_zone >/dev/null; echo ok", "ok")


@needs_bash
def test_the_record_settings_are_read_whole_on_a_large_env(tmp_path):
    env = _big_env("AJNA_APP_TIER=standard")
    (tmp_path / ".env").write_text("APP_NAME=takshaai\n", encoding="utf-8")
    setup = "\n".join(["KIT_RECORD_SETTINGS=AJNA_APP_TIER", "BACKEND_ENV=.env",
                       f"PLATFORM_RUNTIME_ENV={_sh(env)}", _function("dev.sh", "_env_val"),
                       _function("dev_platform.sh", "platform_record_settings_check")])
    _repeat(tmp_path, setup, "platform_record_settings_check; echo ok", "ok")


@needs_bash
def test_the_runtime_env_check_never_refuses_a_good_large_env(tmp_path):
    """The origin-secret and PEM checks of dev_platform.sh's runtime-env validation."""
    env = _big_env("AJNA_ORIGIN_VERIFY_SECRET=origin-fake")
    pem = "-----BEGIN PRIVATE KEY-----\n" + "QUJD\n" * 20000 + "-----END PRIVATE KEY-----"
    body = _text("dev_platform.sh")
    start = body.index("  printf '%s\\n' \"$env_text\" | grep -qE") if "| grep -qE" in body \
        else body.index("  grep -qE '^AJNA_ORIGIN_VERIFY_SECRET=.+'")
    check = body[start:body.index("  PLATFORM_RUNTIME_ENV=\"$env_text\"", start)]
    setup = "\n".join([f"env_text={_sh(env)}", f"pem={_sh(pem)}", "host=h",
                       "validate() {", check, "}"])
    _repeat(tmp_path, setup, "validate; echo ok", "ok")


@needs_bash
def test_db_setup_reads_a_large_answer_whole(tmp_path):
    answer = '{"status": "ok"}\n' + "x" * 120_000
    line = next(x for x in _text("dev.sh").splitlines() if '"status": ?"ok"' in x and "if !" in x)
    setup = "\n".join([f"provision_out={_sh(answer)}", "judge() {", line, "  return 1; fi", "}"])
    _repeat(tmp_path, setup, "judge; echo ok", "ok")


def _sh(value: str) -> str:
    """A bash single-quoted literal."""
    return "'" + value.replace("'", "'\\''") + "'"
