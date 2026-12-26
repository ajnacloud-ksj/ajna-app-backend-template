"""The keys check (ci/keys_check.py): a pull request adds no new way around the two doors, the
SDK's get_secret for a secret and src/config/settings.py for a setting.

Only what the change ADDS against its base is refused; an old finding stays as it is. Every
refusal names the file and the line and shows the correct line of code. A key's value is never
printed. The key-shaped values below are built at run time, so this file holds none.
"""
from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.no_sdk

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("keys_check", ROOT / "ci" / "keys_check.py")
kc = importlib.util.module_from_spec(_spec)
sys.modules["keys_check"] = kc          # the script's dataclass needs its module by name
_spec.loader.exec_module(kc)

# Made-up values in each issuer's format (none is anybody's key).
AWS_ID = "AKIA" + "Q7" * 8
GITHUB = "ghp_" + "x1Y2" * 9
GOOGLE = "AIza" + "Sy" + "b3" * 16 + "_"
PEM = ("-----BEGIN " + "RSA PRIVATE KEY-----\n" + ("MIIEowIBAAKCAQEA" * 6 + "\n") * 3
       + "-----END RSA PRIVATE KEY-----\n")

#: One planted violation each: (path, the file's text, the rule that finds it).
PLANTED = [
    ("src/handlers/shop.py", 'import os\nURL = os.environ.get("SHOP_URL", "")\n', kc.ENV),
    ("src/lib/flags.py", 'import os\nON = os.getenv("FEATURE_X", "1") == "1"\n', kc.ENV),
    ("src/lib/ai.py", 'from os import environ as E\nKEY = E["GOOGLE_API_KEY"]\n', kc.ENV),
    ("src/lib/trace.py", 'import os\ndef on(v):\n    os.environ["LANGSMITH_API_KEY"] = v\n',
     kc.ENV),
    ("src/lib/sm.py", 'import boto3\nc = boto3.client("secretsmanager")\n', kc.SECRET),
    ("src/lib/ssm.py", 'def read(ssm):\n    return ssm.get_parameter(Name="/k", '
                       'WithDecryption=True)\n', kc.SECRET),
    ("src/app2.py", "from dotenv import load_dotenv\nload_dotenv()\n", kc.DOTENV),
    (".env.local", "SHOP_URL=https://shop.example\n", kc.FILE),
    ("tests/test_fixture.py", f'KEY = "{AWS_ID}"\n', kc.KEY),
    ("deploy/signing.pem", PEM, kc.FILE),
    ("src/lib/gh.py", f'TOKEN = "{GITHUB}"\n', kc.KEY),
    ("src/lib/maps.py", f'MAPS = {{"key": "{GOOGLE}"}}\n', kc.KEY),
    ("src/lib/own.py", "from src.lib.vault import get_secret\n", kc.SECRET),
    ("src/lib/boot.py", "from ajna_cloud import hydrate_env_from_secrets\n"
                        "hydrate_env_from_secrets()\n", kc.SECRET),
]

#: Lines that are right and must pass: (path, the file's text).
INNOCENT = [
    ("src/handlers/shop.py", 'from ajna_cloud import get_secret\n'
                             'def secret():\n    return get_secret("SHOPIFY_CLIENT_SECRET")\n'),
    ("src/handlers/items.py", "from src.config.settings import settings\n"
                              "ON = settings.config.feature_items_crud\n"),
    ("src/config/settings.py", 'import os\nX = os.environ.get("FEATURE_ITEMS_CRUD", "true")\n'),
    ("tests/test_env.py", 'import os\nos.environ["FEATURE_X"] = "1"\n'),
    ("src/lib/doc.py", '"""Never call os.environ.get("X") here; os.getenv neither."""\n'
                       'HELP = "set GOOGLE_API_KEY in the cockpit"\n'),
    ("src/lib/wsgi.py", "def host(request):\n    return request.environ.get('HTTP_HOST')\n"),
    ("tests/test_docs_key.py", 'EXAMPLE = "AKIAIOSFODNN7EXAMPLE"\n'),
    ("src/lib/ids.py", 'SHA = "' + "3f9a" * 10 + '"\nTEST = "sk_test_' + "a" * 24 + '"\n'),
    ("docs/env.md", "Settings live in src/config/settings.py. No .env file.\n"),
    ("src/app2.py", 'import os\nos.environ.setdefault("CORS_ALLOWED_ORIGINS", "https://a")\n'),
]
ALLOW = "# names a library reads only from its environment\n" \
        "CORS_ALLOWED_ORIGINS  # ajna_cloud.http reads it at import\n"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True).stdout


def _repo(tmp_path: Path, files: dict) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    _write(repo, {"src/config/settings.py": "X = 1\n", "ci/keys_check.allow": ALLOW, **files})
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    return repo


def _write(repo: Path, files: dict) -> None:
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def _run(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(ROOT / "ci" / "keys_check.py"), *args],
                          cwd=repo, capture_output=True, text=True)


# ── one finding per planted violation, none for an innocent line ─────────────────────────────

def _found(path: str, text: str) -> list:
    out = kc.file_findings(path, text.encode())
    if path.endswith(".py"):
        out += kc.python_findings(path, text, kc.read_allow(ALLOW))
    return out


@pytest.mark.parametrize("path, text, rule", PLANTED, ids=[p[0] for p in PLANTED])
def test_each_planted_violation_is_found(path, text, rule):
    found = _found(path, text)
    assert [f.rule for f in found] == [rule], found
    assert found[0].correct, "a refusal shows the correct line of code"


@pytest.mark.parametrize("path, text", INNOCENT, ids=[p[0] for p in INNOCENT])
def test_an_innocent_line_is_not_found(path, text):
    assert _found(path, text) == []


def test_a_write_of_a_listed_name_passes_and_a_read_of_it_does_not():
    allowed = kc.read_allow(ALLOW)
    ok = 'import os\nos.environ["CORS_ALLOWED_ORIGINS"] = "x"\nos.environ.pop("CORS_ALLOWED_ORIGINS", None)\n'
    assert kc.python_findings("src/a.py", ok, allowed) == []
    read = 'import os\nv = os.environ["CORS_ALLOWED_ORIGINS"]\n'
    assert [f.line for f in kc.python_findings("src/a.py", read, allowed)] == [2]
    many = 'import os\nos.environ.update({"CORS_ALLOWED_ORIGINS": "x"})\n'
    assert [f.rule for f in kc.python_findings("src/a.py", many, allowed)] == [kc.ENV]


def test_an_allow_line_with_no_reason_cannot_be_checked():
    with pytest.raises(kc.CannotCheck):
        kc.read_allow("CORS_ALLOWED_ORIGINS\n")
    with pytest.raises(kc.CannotCheck):
        kc.read_allow("not a name  # reason\n")


def test_code_outside_src_may_use_the_environment_but_never_hold_a_key():
    text = f'import os\nos.environ["X"] = "1"\nK = "{AWS_ID}"\n'
    assert [f.rule for f in kc.python_findings("scripts/x.py", text, set())] == [kc.KEY]


# ── against the base: only what the change adds ───────────────────────────────────────────────

def test_an_unchanged_checkout_passes_with_its_old_findings(tmp_path):
    repo = _repo(tmp_path, dict((p, t) for p, t, _ in PLANTED))
    done = _run(repo, "--base-ref", "main")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "keys check: OK" in done.stdout and "older findings of the base kept" in done.stdout


def test_every_planted_violation_is_refused_with_its_file_line_and_correct_line(tmp_path):
    repo = _repo(tmp_path, {})
    _write(repo, dict((p, t) for p, t, _ in PLANTED))
    done = _run(repo, "--base-ref", "main")
    assert done.returncode == 1, done.stdout + done.stderr
    for path, _text, _rule in PLANTED:
        assert f"keys check: {path}:" in done.stdout, path
    assert done.stdout.count("    correct: ") >= len(PLANTED)
    for value in (AWS_ID, GITHUB, GOOGLE, "MIIEowIBAAKCAQEA"):
        assert value not in done.stdout + done.stderr, "a key's value is never printed"


def test_every_innocent_line_passes(tmp_path):
    repo = _repo(tmp_path, {})
    _write(repo, dict(INNOCENT))
    done = _run(repo, "--base-ref", "main")
    assert done.returncode == 0, done.stdout + done.stderr


def test_a_moved_old_finding_passes_and_one_more_is_refused(tmp_path):
    old = 'import os\nA = os.environ.get("SHOP_URL", "")\n'
    repo = _repo(tmp_path, {"src/shop.py": old})
    _write(repo, {"src/shop.py": '"""Shop."""\nimport os\n\n\nA = os.environ.get("SHOP_URL", "x")\n'})
    assert _run(repo, "--base-ref", "main").returncode == 0
    _write(repo, {"src/shop.py": old + 'B = os.environ.get("SHOP_URL")\n'})
    done = _run(repo, "--base-ref", "main")
    assert done.returncode == 1 and "src/shop.py:3:" in done.stdout, done.stdout
    _write(repo, {"src/shop.py": old, "src/other.py": old})
    done = _run(repo, "--base-ref", "main")
    assert done.returncode == 1 and "src/other.py:2:" in done.stdout, done.stdout


def test_a_renamed_file_keeps_its_old_findings(tmp_path):
    old = 'import os\nV = os.environ.get("VERSION")\n'
    key = f'KEY = "{AWS_ID}"\n'
    repo = _repo(tmp_path, {"src/handlers/health.py": old, "tests/test_k.py": key})
    _git(repo, "checkout", "-q", "-b", "change")
    _git(repo, "mv", "src/handlers/health.py", "src/handlers/healthz.py")
    _git(repo, "mv", "tests/test_k.py", "tests/test_key.py")
    done = _run(repo, "--base-ref", "main")
    assert done.returncode == 0, done.stdout + done.stderr
    _git(repo, "commit", "-q", "-m", "rename")          # also once committed, and moved again
    _write(repo, {"src/lib/health.py": old})
    (repo / "src/handlers/healthz.py").unlink()
    done = _run(repo, "--base-ref", "main")
    assert done.returncode == 0, done.stdout + done.stderr


def test_code_moved_to_another_file_is_not_new_and_one_more_copy_is(tmp_path):
    read = 'def version():\n    return os.environ.get("VERSION")\n'
    repo = _repo(tmp_path, {"src/a.py": "import os\n" + read + "X = 1\n", "src/b.py": "import os\n"})
    _write(repo, {"src/a.py": "X = 1\n", "src/b.py": "import os\n\n\n" + read})
    done = _run(repo, "--base-ref", "main")
    assert done.returncode == 0, done.stdout + done.stderr
    _write(repo, {"src/a.py": "import os\n" + read + "X = 1\n"})
    done = _run(repo, "--base-ref", "main")
    assert done.returncode == 1 and "keys check: src/b.py:5:" in done.stdout, done.stdout
    assert "src/a.py" not in done.stdout


def test_an_edited_argument_of_an_old_finding_is_not_new(tmp_path):
    base = ('import os\nimport boto3\nc = boto3.client("secretsmanager", region_name="eu-west-1")\n'
            'S = c.get_secret_value(SecretId="shop")\ndef f(var):\n    return os.getenv(var, "a")\n'
            'def g(var):\n    return os.environ[var]\n')
    repo = _repo(tmp_path, {"src/s.py": base})
    edited = (base.replace('"eu-west-1"', 'REGION').replace('SecretId="shop")', 'SecretId="shop", '
              'VersionStage="AWSCURRENT")').replace('os.getenv(var, "a")', 'os.getenv(var, None)'))
    _write(repo, {"src/s.py": edited})
    done = _run(repo, "--base-ref", "main")
    assert done.returncode == 0, done.stdout + done.stderr
    _write(repo, {"src/s.py": edited + 'T = c.get_secret_value(SecretId="other")\n'
                  'def h(name):\n    return os.getenv(name)\n'})
    done = _run(repo, "--base-ref", "main")
    assert done.returncode == 1, done.stdout + done.stderr
    assert "src/s.py:9:" in done.stdout and "src/s.py:11:" in done.stdout, done.stdout


def test_a_fake_key_of_one_repeated_character_is_not_a_key():
    for fake in ("AIza" + "A" * 35, "AKIA" + "X" * 16, "ghp_" + "x" * 36,
                 "sk_live_" + "0" * 24):
        assert kc.python_findings("tests/test_mask.py", f'K = "{fake}"\n', set()) == [], fake
    assert [f.rule for f in kc.python_findings("tests/t.py", f'K = "{GOOGLE}"\n', set())] \
        == [kc.KEY]


def test_a_copy_added_above_an_old_finding_is_the_one_refused(tmp_path):
    old = '"""Shop."""\nimport os\nA = os.environ.get("SHOP_URL", "")\n'
    repo = _repo(tmp_path, {"src/shop.py": old})
    _write(repo, {"src/shop.py": 'import os\nB = os.environ.get("SHOP_URL", "")\n' + old})
    done = _run(repo, "--base-ref", "main")
    assert done.returncode == 1 and "keys check: src/shop.py:2:" in done.stdout, done.stdout
    assert "src/shop.py:5:" not in done.stdout


def test_a_file_not_yet_added_is_checked_and_an_ignored_one_is_not(tmp_path):
    repo = _repo(tmp_path, {".gitignore": ".env\n"})
    _write(repo, {".env": "SHOP_URL=x\n"})
    assert _run(repo, "--base-ref", "main").returncode == 0
    _write(repo, {".env.prod": "SHOP_URL=x\n"})
    done = _run(repo, "--base-ref", "main")
    assert done.returncode == 1 and "keys check: .env.prod:1:" in done.stdout


def test_the_all_mode_lists_the_old_findings_too(tmp_path):
    repo = _repo(tmp_path, {"src/shop.py": 'import os\nA = os.getenv("SHOP_URL")\n'})
    done = _run(repo, "--all")
    assert done.returncode == 1 and "src/shop.py:2:" in done.stdout


# ── exit 2 is never OK ────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("args", [(), ("--all", "--base-ref", "main"),
                                  ("--base-ref", "no-such-branch"), ("--base-ref=-x",)])
def test_it_cannot_check_without_exactly_one_real_base(tmp_path, args):
    done = _run(_repo(tmp_path, {}), *args)
    assert done.returncode == 2 and "keys check: cannot check:" in done.stderr
    assert "OK" not in done.stdout


def test_a_missing_base_says_which_ref_to_fetch(tmp_path):
    done = _run(_repo(tmp_path, {}), "--base-ref", "origin/no-such-branch")
    assert done.returncode == 2, done.stdout + done.stderr
    assert "the base ref origin/no-such-branch is not in this checkout (fetch it" in done.stderr


def test_a_python_file_that_does_not_parse_cannot_be_checked(tmp_path):
    repo = _repo(tmp_path, {})
    _write(repo, {"src/broken.py": "def f(:\n"})
    done = _run(repo, "--base-ref", "main")
    assert done.returncode == 2 and "src/broken.py:1:" in done.stderr


def test_a_bad_allow_list_cannot_be_checked(tmp_path):
    repo = _repo(tmp_path, {})
    _write(repo, {"ci/keys_check.allow": "CORS_ALLOWED_ORIGINS\n"})
    done = _run(repo, "--base-ref", "main")
    assert done.returncode == 2 and "ci/keys_check.allow:1:" in done.stderr


# ── this repository itself, and CI ────────────────────────────────────────────────────────────

def _repository_files() -> dict:
    """This repository's files: git's list, or every file of a copy that is not a checkout (the
    template's rendered sample in ci/test.sh holds the tracked files only)."""
    listed = subprocess.run(["git", "-C", str(ROOT), "ls-files", "--cached", "--others",
                             "--exclude-standard"], capture_output=True, text=True)
    if listed.returncode == 0 and (ROOT / ".git").exists():
        names = listed.stdout.splitlines()
    else:
        names = [str(p.relative_to(ROOT)) for p in ROOT.rglob("*")
                 if "__pycache__" not in p.parts and ".pytest_cache" not in p.parts]
    return {p: (ROOT / p).read_bytes() for p in names if (ROOT / p).is_file()}


def test_this_repository_holds_no_key_and_no_key_file():
    files = _repository_files()
    assert "ci/keys_check.py" in files, sorted(files)[:5]
    found = [f for f in kc.findings(files, set(), strict=True) if f.rule in (kc.KEY, kc.FILE)
             and f.same != "env-file"]
    assert found == [], [f.text() for f in found]


CI_TEST = (ROOT / "ci" / "test.sh").read_text()


def test_ci_runs_the_keys_check_against_the_base_after_the_schema_gate_and_before_the_tests():
    schema = CI_TEST.index('python ci/schema_compat.py --base-ref "$SCHEMA_BASE_REF"')
    keys = CI_TEST.index('python ci/keys_check.py --base-ref "$SCHEMA_BASE_REF"')
    suite = CI_TEST.index("python -m pytest tests")
    assert schema < keys < suite
    line = next(t for t in CI_TEST.splitlines() if "ci/keys_check.py --base-ref" in t)
    assert "||" not in line and line.strip().startswith("python ci/keys_check.py")


def test_a_run_with_no_base_says_that_the_keys_check_did_not_run():
    assert "keys check: NOT RUN" in CI_TEST
