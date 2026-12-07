"""The split between the template repo's own CI (job template-self in test.yml: public repo, no
SDK, no AWS) and the apps' full CI must not rot: a test marked no_sdk may import neither ajna_cloud,
the app's code (including the modules pythonpath=src makes importable by their own names), nor
tests.conftest; it may not import relatively, and a dynamic import must name a module that passes
the same check."""
import ast
from pathlib import Path

import pytest

pytestmark = pytest.mark.no_sdk

TESTS = Path(__file__).resolve().parent
SRC = TESTS.parent / "src"
#: pyproject sets pythonpath = ["src"], so every top-level name under src/ is importable by itself.
APP_MODULES = {p.stem for p in SRC.iterdir() if p.suffix == ".py" or (p / "__init__.py").exists()
               or (p.is_dir() and any(p.glob("*.py")))}
FORBIDDEN_TOPS = {"ajna_cloud", "src", "conftest"} | APP_MODULES
#: tests.conftest builds SDK-shaped fixtures (it needs cryptography): the public job runs with
#: --noconftest, so a no_sdk test may not import it.
FORBIDDEN_MODULES = {"tests.conftest"}
DYNAMIC = {"__import__", "import_module"}


def _marked_no_sdk(text: str) -> bool:
    return "pytest.mark.no_sdk" in text


def _problems(tree: ast.AST):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                yield f"a relative import (from {'.' * node.level}{node.module or ''})"
                continue
            names = [node.module or ""]
        elif isinstance(node, ast.Call):
            func = node.func
            called = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
            if called not in DYNAMIC:
                continue
            arg = node.args[0] if node.args else None
            if not (isinstance(arg, ast.Constant) and isinstance(arg.value, str)):
                yield f"a dynamic {called}() of a computed name"
                continue
            names = [arg.value]
        else:
            continue
        for name in names:
            if name.split(".")[0] in FORBIDDEN_TOPS or name in FORBIDDEN_MODULES:
                yield f"an import of {name}"


def test_the_app_modules_are_known():
    assert APP_MODULES, f"no app modules found under {SRC}"


def test_no_sdk_tests_import_neither_the_sdk_nor_the_app():
    marked = [p for p in sorted(TESTS.glob("test_*.py")) if _marked_no_sdk(p.read_text(encoding="utf-8"))]
    assert len(marked) >= 6, [p.name for p in marked]
    found = [f"{p.name}: {problem}" for p in marked
             for problem in _problems(ast.parse(p.read_text(encoding="utf-8")))]
    assert not found, found


@pytest.mark.parametrize("source, bad", [
    ("from ajna_cloud import data_area", True),
    ("import handlers.health", True),            # an app module through pythonpath=src
    ("from tests.conftest import REPO_ROOT", True),
    ("from . import helpers", True),
    ("importlib.import_module('ajna_cloud.app')", True),
    ("__import__('src.app')", True),
    ("importlib.import_module(name)", True),     # computed: cannot be checked
    ("import re\nfrom pathlib import Path", False),
    ("importlib.import_module('json')", False),
])
def test_the_guard_catches_each_way_in(source, bad):
    assert bool(list(_problems(ast.parse(source)))) is bad


def test_the_dev_sh_tests_are_in_the_public_job():
    for name in ("test_dev_sh_local.py", "test_dev_sh_db_setup.py", "test_dev_sh_env_lookup.py",
                 "test_token_only.py"):
        assert _marked_no_sdk((TESTS / name).read_text(encoding="utf-8")), name


def test_every_action_is_pinned_by_sha():
    import re

    text = (TESTS.parent / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    uses = re.findall(r"uses:\s*(\S+)", text)
    assert uses and all(re.search(r"@[0-9a-f]{40}$", u) for u in uses), uses
