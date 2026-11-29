"""The split between the template repo's own CI (job template-self in test.yml: public repo, no
SDK, no AWS) and the apps' full CI must not rot: a test marked no_sdk may import neither ajna_cloud
nor the app's code, or the public job would fail (or worse, be tempted to install the SDK)."""
import ast
from pathlib import Path

import pytest

pytestmark = pytest.mark.no_sdk

TESTS = Path(__file__).resolve().parent
FORBIDDEN = ("ajna_cloud", "src")
#: tests.conftest builds SDK-shaped fixtures (it needs cryptography): the public job runs with
#: --noconftest, so a no_sdk test may not import it either.
FORBIDDEN_MODULES = ("tests.conftest", "conftest")


def _marked_no_sdk(text: str) -> bool:
    return "pytest.mark.no_sdk" in text


def _imports(tree: ast.AST):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            yield node.module
        elif isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "import_module":
            if node.args and isinstance(node.args[0], ast.Constant):
                yield str(node.args[0].value)


def test_no_sdk_tests_import_neither_the_sdk_nor_the_app():
    marked = [p for p in sorted(TESTS.glob("test_*.py")) if _marked_no_sdk(p.read_text(encoding="utf-8"))]
    assert len(marked) >= 6, [p.name for p in marked]
    for path in marked:
        for name in _imports(ast.parse(path.read_text(encoding="utf-8"))):
            assert name.split(".")[0] not in FORBIDDEN, f"{path.name} is no_sdk but imports {name}"
            assert name not in FORBIDDEN_MODULES, f"{path.name} is no_sdk but imports {name}"


def test_the_dev_sh_tests_are_in_the_public_job():
    for name in ("test_dev_sh_local.py", "test_dev_sh_db_setup.py", "test_dev_sh_env_lookup.py",
                 "test_token_only.py"):
        assert _marked_no_sdk((TESTS / name).read_text(encoding="utf-8")), name
