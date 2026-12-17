"""The app's registry id comes from ONE committed file, .ajna/app-name, never from .env.

A developer with an older .env (made before the id was in .env.example) and a fresh clone with
no .env at all must both start the developer mode: dev.sh reads the id from the repo.
Owner rules: one source, no fallback, refuse by name.
"""
from __future__ import annotations

import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
DEV_SH = ROOT / "dev.sh"
BASH = shutil.which("bash") or ""
pytestmark = pytest.mark.skipif(not BASH, reason="needs bash")

def _parity_files() -> tuple[str, ...]:
    """The start-up files every app copies (ci/template_parity.py PARITY_FILES): one list, so a new
    script (dev_dx.sh, 2026-12-12) is never missing from the fresh checkout below."""
    text = (ROOT / "ci" / "template_parity.py").read_text(encoding="utf-8")
    block = re.search(r"^PARITY_FILES = \((.*?)\)", text, re.S | re.M)
    assert block, "PARITY_FILES not found in ci/template_parity.py"
    return tuple(re.findall(r'"([^"]+)"', block.group(1)))


SHELL_FILES = tuple(f for f in _parity_files() if f.endswith(".sh"))


def _function(name: str) -> str:
    text = DEV_SH.read_text(encoding="utf-8")
    match = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", text, re.M | re.S)
    assert match, f"dev.sh defines no {name}"
    return match.group(0)


def _kit_app(tmp_path: Path, *, app_file: str | None, env: str | None):
    """Run the real kit_app against an .ajna/app-name (APP_NAME_FILE) and an .env."""
    app_path = tmp_path / ".ajna" / "app-name"
    env_path = tmp_path / ".env"
    if app_file is not None:
        app_path.parent.mkdir(exist_ok=True)
        app_path.write_text(app_file, encoding="utf-8")
    if env is not None:
        env_path.write_text(env, encoding="utf-8")
    script = "\n".join([
        'error() { echo "ERR $*" >&2; }',
        _function("_env_val"), _function("kit_app"),
        f'APP_NAME_FILE="{app_path}"', f'BACKEND_ENV="{env_path}"',
        "kit_app",
    ])
    return subprocess.run([BASH, "-c", script], capture_output=True, text=True, timeout=30, check=False)


# Written in two parts: the seed would otherwise replace it in a born app.
PLACEHOLDER = "{{" + "app-name}}"
COMMENTED = "# The app's registry id.\n# A second comment line.\nplantmanager\n"


def test_the_id_is_read_from_the_committed_file_without_comments(tmp_path):
    got = _kit_app(tmp_path, app_file=COMMENTED, env=None)
    assert got.returncode == 0 and got.stdout == "plantmanager\n", got.stderr


def test_an_old_env_without_app_name_works(tmp_path):
    got = _kit_app(tmp_path, app_file=COMMENTED, env="TENANT_ID=plantmanager\nPORT=8000\n")
    assert got.returncode == 0 and got.stdout == "plantmanager\n", got.stderr


def test_an_env_with_the_same_id_is_fine(tmp_path):
    got = _kit_app(tmp_path, app_file=COMMENTED, env="APP_NAME=plantmanager\n")
    assert got.returncode == 0 and got.stdout == "plantmanager\n", got.stderr


def test_an_env_with_another_id_is_refused_by_name_and_says_which_file_wins(tmp_path):
    got = _kit_app(tmp_path, app_file=COMMENTED, env="APP_NAME=other\n")
    assert got.returncode == 1 and got.stdout == ""
    assert "APP_NAME_ENV_DIFFERS" in got.stderr
    assert ".ajna/app-name" in got.stderr and "wins" in got.stderr
    assert "remove the APP_NAME line from" in got.stderr


def test_the_template_placeholder_is_refused_by_name(tmp_path):
    got = _kit_app(tmp_path, app_file="# comment\n" + PLACEHOLDER + "\n", env=None)
    assert got.returncode == 1 and got.stdout == ""
    assert "APP_NAME_NOT_SET" in got.stderr and ".ajna/app-name" in got.stderr


@pytest.mark.parametrize("value", ["Plant_Manager", "-bad", "a b", "x" * 64, "plant.manager"])
def test_an_invalid_id_is_refused_by_name(tmp_path, value):
    got = _kit_app(tmp_path, app_file=f"{value}\n", env=None)
    assert got.returncode == 1 and got.stdout == ""
    assert "APP_NAME_INVALID" in got.stderr


@pytest.mark.parametrize("content", ["", "# only a comment\n", "one\ntwo\n"])
def test_a_file_without_exactly_one_value_line_is_refused_by_name(tmp_path, content):
    got = _kit_app(tmp_path, app_file=content, env=None)
    assert got.returncode == 1 and got.stdout == ""
    assert "APP_NAME_FILE_INVALID" in got.stderr


def test_a_missing_file_is_refused_by_name_and_env_is_not_a_fallback(tmp_path):
    got = _kit_app(tmp_path, app_file=None, env="APP_NAME=plantmanager\n")
    assert got.returncode == 1 and got.stdout == ""
    assert "APP_NAME_FILE_MISSING" in got.stderr


def test_dev_sh_has_no_other_read_of_app_name_from_env():
    """One reader: kit_app. (Its check of a differing .env line is the only other mention.)"""
    text = DEV_SH.read_text(encoding="utf-8")
    reads = re.findall(r'_env_val APP_NAME[^\n]*', text)
    assert len(reads) == 1, reads
    assert "APP_NAME" not in re.search(r'^KIT_ENV_NAMES="([^"]*)"', text, re.M).group(1)


def test_the_example_env_does_not_hold_the_id():
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert not re.search(r"^APP_NAME=", example, re.M)
    assert ".ajna/app-name" in example


def test_the_committed_file_exists_with_one_value_line():
    lines = [l for l in (ROOT / ".ajna" / "app-name").read_text(encoding="utf-8").splitlines()
             if l.strip() and not l.lstrip().startswith("#")]
    assert len(lines) == 1


@pytest.mark.parametrize("name", SHELL_FILES)
def test_every_shell_file_parses(name):
    got = subprocess.run([BASH, "-n", str(ROOT / name)], capture_output=True, text=True, check=False)
    assert got.returncode == 0, got.stderr[:300]


# --- a fresh checkout: no .env, no ../<app>-ui/.env -------------------------------------------

def _fake(bin_dir: Path, name: str, log: Path, body: str = "") -> None:
    path = bin_dir / name
    path.write_text(f'#!/bin/bash\necho "{name} $*" >> "{log}"\n{body}\n', encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


def _fresh_checkout(tmp_path: Path):
    """A checkout of this repo's start-up files with NO .env and NO ui .env, and fakes for every
    program that can reach a network. The first such call is logged and fails the run."""
    repo = tmp_path / "acme-backend"
    (repo / ".ajna").mkdir(parents=True)
    for name in (*SHELL_FILES, "docker-compose.local.yml", ".env.example", "local_dev.py", "local_dev_hooks.py"):
        if (ROOT / name).exists():
            shutil.copy(ROOT / name, repo / name)
    for name in ("dev-door-zones",):
        shutil.copy(ROOT / ".ajna" / name, repo / ".ajna" / name)
    (repo / ".ajna" / "app-name").write_text("# the id\nacme\n", encoding="utf-8")
    (tmp_path / "acme-ui").mkdir()        # the ui checkout is there, with NO .env
    (tmp_path / "acme-ui" / ".git").mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "network.log"
    for name in ("docker", "curl", "ssh", "git", "gh", "aws", "npm", "python3"):
        if name in ("git", "python3"):
            continue    # local programs: dev.sh may run them
        _fake(bin_dir, name, log, "exit 99")
    return repo, bin_dir, log


def test_a_fresh_checkout_reaches_the_first_network_call_of_the_developer_mode(tmp_path):
    repo, bin_dir, log = _fresh_checkout(tmp_path)
    assert not (repo / ".env").exists() and not (tmp_path / "acme-ui" / ".env").exists()
    import os
    env = {"PATH": f"{bin_dir}:{os.environ['PATH']}", "HOME": str(tmp_path / "home"),
           "XDG_CONFIG_HOME": str(tmp_path / "cfg"), "TERM": "dumb"}
    (tmp_path / "home").mkdir()
    zone = [x for x in (repo / ".ajna" / "dev-door-zones").read_text(encoding="utf-8").splitlines()
            if x and not x.startswith("#")][0]
    got = subprocess.run([BASH, str(repo / "dev.sh"), "start", f"--developer=https://org.acme.{zone}"],
                         capture_output=True, text=True, timeout=60, env=env, cwd=repo, check=False)
    out = got.stdout + got.stderr
    # No refusal about the id or about a missing .env: the id comes from the repo.
    assert "APP_NAME" not in out, out
    assert "must be set in .env" not in out, out
    # The backend .env the compose reads is made from the committed example (as check_env does).
    assert (repo / ".env").is_file(), out
    assert not re.search(r"^APP_NAME=", (repo / ".env").read_text(encoding="utf-8"), re.M)
    # The run got as far as the first network call (docker): that is where the fake stops it.
    assert log.exists() and log.read_text(encoding="utf-8").startswith("docker"), out
