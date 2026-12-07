"""The login brick is DECLARED as AJNA_LOGIN_ADAPTER, never through the retired alias AUTH_MODE.

ajna-cloud-sdk#832 removes the alias and the "cognito" default: a process with only AUTH_MODE set
does not start. The tests declare AJNA_LOGIN_ADAPTER (tests/conftest.py), and no tracked file sets
or reads AUTH_MODE. Locally the kit selects the login brick, so .env.example declares no login key
at all; dev.sh refuses one there, AUTH_MODE included (tests/test_dev_sh_local.py), and those two
files name AUTH_MODE only to refuse it.
"""
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_SETS_ALIAS = re.compile(r"""(^|[\s"'{,(])AUTH_MODE\s*[=:]|["']AUTH_MODE["']""", re.MULTILINE)
#: The files that name AUTH_MODE only to REFUSE it in a local .env.
_REFUSERS = {"dev.sh", "tests/test_dev_sh_local.py"}


def _tracked() -> list[str]:
    out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True)
    return [p for p in out.stdout.splitlines() if p]


def test_no_tracked_file_sets_or_reads_the_retired_alias():
    me = Path(__file__).resolve()
    offenders = []
    for rel in _tracked():
        path = ROOT / rel
        if rel in _REFUSERS or path.resolve() == me:
            continue
        if path.suffix in {".md", ".png", ".jpg", ".svg", ".lock"}:
            continue
        try:
            text = path.read_text()
        except (UnicodeDecodeError, FileNotFoundError, IsADirectoryError):
            continue
        if _SETS_ALIAS.search(text):
            offenders.append(rel)
    assert offenders == [], f"AUTH_MODE is retired (use AJNA_LOGIN_ADAPTER): {offenders}"


def test_the_tests_declare_the_cognito_login_brick():
    text = (ROOT / "tests" / "conftest.py").read_text()
    assert re.search(r"""^os\.environ\[\s*["']AJNA_LOGIN_ADAPTER["']\s*\]\s*=\s*["']cognito["']""",
                     text, re.MULTILINE), "tests/conftest.py must declare AJNA_LOGIN_ADAPTER=cognito"
