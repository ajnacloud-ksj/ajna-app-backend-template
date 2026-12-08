"""Template parity: every app carries the template's local start-up files as they are.

ci/template_parity.py compares an app with the template release the app pins in
.ajna/template-ref. These tests drive it with throwaway template and app trees.
"""
from __future__ import annotations

import importlib.util
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
BASH = shutil.which("bash")

_spec = importlib.util.spec_from_file_location("template_parity", ROOT / "ci" / "template_parity.py")
tp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tp)

SHA = "a" * 40
OTHER = "b" * 40


def _template(tmp: Path) -> Path:
    """A copy of this template's parity files (the real ones), as a release would hold them."""
    t = tmp / "template"
    t.mkdir()
    for name in tp.PARITY_FILES + (".gitignore", "local_dev_hooks.py"):
        shutil.copyfile(ROOT / name, t / name)
    return t


def _app(tmp: Path, template: Path, name: str = "acme-app", ref: str = f"v3.1.0 {SHA}") -> Path:
    """An app born from ``template`` and seeded as ``name`` (the seed's substitution)."""
    a = tmp / "app"
    a.mkdir()
    values = tp.placeholder_values(name)
    for f in template.iterdir():
        text = f.read_text(encoding="utf-8")
        for key, value in values.items():
            text = text.replace(key, value)
        (a / f.name).write_text(text, encoding="utf-8")
    (a / "ajna.manifest.json").write_text(f'{{"app": "{name}", "version": 1}}', encoding="utf-8")
    (a / ".ajna").mkdir()
    (a / ".ajna" / "template-ref").write_text(ref + "\n", encoding="utf-8")
    return a


# --- the comparison -------------------------------------------------------------------------

def test_a_freshly_seeded_app_is_in_parity(tmp_path):
    t = _template(tmp_path)
    assert tp.check(_app(tmp_path, t), t) == []


def test_an_edited_file_is_named_with_the_app(tmp_path):
    t = _template(tmp_path)
    a = _app(tmp_path, t)
    (a / "dev.sh").write_text((a / "dev.sh").read_text() + "\n# a local edit\n")
    assert tp.check(a, t) == ["acme-app: dev.sh differs from the template release"]


def test_a_missing_file_is_named(tmp_path):
    t = _template(tmp_path)
    a = _app(tmp_path, t)
    (a / "dev_platform.sh").unlink()
    assert tp.check(a, t) == ["acme-app: dev_platform.sh is missing"]


def test_the_base_image_pin_may_differ(tmp_path):
    """The compose's BASE_IMAGE line is the app's SDK pin (the fleet bump edits it)."""
    t = _template(tmp_path)
    a = _app(tmp_path, t)
    compose = a / "docker-compose.local.yml"
    text = compose.read_text()
    assert re.search(tp.BASE_IMAGE_LINE, text, re.MULTILINE), "the template's compose has no BASE_IMAGE pin"
    compose.write_text(re.sub(r"py312-[0-9][^\s\"']*", "py312-9.9.9", text))
    assert tp.check(a, t) == []


def test_another_compose_edit_is_still_drift(tmp_path):
    t = _template(tmp_path)
    a = _app(tmp_path, t)
    compose = a / "docker-compose.local.yml"
    compose.write_text(compose.read_text().replace("AJNA_KIT_ROLE: runtime", "AJNA_KIT_ROLE: deploy", 1))
    assert tp.check(a, t) == ["acme-app: docker-compose.local.yml differs from the template release"]


def test_the_hooks_file_is_the_apps_own(tmp_path):
    """local_dev_hooks.py may hold anything (the display name, app-only routes), but must exist."""
    t = _template(tmp_path)
    a = _app(tmp_path, t)
    (a / "local_dev_hooks.py").write_text('DISPLAY_NAME = "Acme"\n\ndef extend(app):\n    pass\n')
    assert tp.check(a, t) == []
    (a / "local_dev_hooks.py").unlink()
    assert tp.check(a, t) == ["acme-app: local_dev_hooks.py is missing"]


def test_a_missing_required_ignore_line_is_named(tmp_path):
    t = _template(tmp_path)
    a = _app(tmp_path, t)
    gi = a / ".gitignore"
    gi.write_text("\n".join(l for l in gi.read_text().splitlines() if l.strip() != ".local/") + "\n")
    assert tp.check(a, t) == ["acme-app: .gitignore lacks the required line '.local/'"]


def test_an_app_may_add_its_own_ignore_lines(tmp_path):
    t = _template(tmp_path)
    a = _app(tmp_path, t)
    (a / ".gitignore").write_text("assets/best.onnx\n" + (a / ".gitignore").read_text())
    assert tp.check(a, t) == []


def test_an_app_without_a_manifest_is_refused(tmp_path):
    t = _template(tmp_path)
    a = _app(tmp_path, t)
    (a / "ajna.manifest.json").unlink()
    with pytest.raises(tp.ParityError, match="ajna.manifest.json"):
        tp.check(a, t)


# --- the pin and the latest release --------------------------------------------------------

def test_the_pin_is_a_release_tag_and_a_full_commit(tmp_path):
    t = _template(tmp_path)
    a = _app(tmp_path, t)
    assert tp.read_pin(a) == ("v3.1.0", SHA)
    for bad in ("v3.1.0", "main " + SHA, "v3.1 " + SHA, "v3.1.0 abc123"):
        (a / ".ajna" / "template-ref").write_text(bad + "\n")
        with pytest.raises(tp.ParityError, match="template-ref"):
            tp.read_pin(a)


def test_a_missing_pin_is_refused(tmp_path):
    t = _template(tmp_path)
    a = _app(tmp_path, t)
    (a / ".ajna" / "template-ref").unlink()
    with pytest.raises(tp.ParityError, match="template-ref"):
        tp.read_pin(a)


LS_REMOTE = "\n".join([
    f"{OTHER}\trefs/tags/v3.0.1",
    f"{SHA}\trefs/tags/v3.1.0",
    f"{OTHER}\trefs/tags/v3.0.10",
    f"{OTHER}\trefs/tags/not-a-release",
])


def test_the_latest_release_is_the_highest_version_tag():
    assert tp.latest_release(LS_REMOTE) == ("v3.1.0", SHA)


def test_a_pin_on_the_latest_release_passes():
    assert tp.lag_problems("acme-app", ("v3.1.0", SHA), LS_REMOTE) == []


def test_a_pin_behind_the_latest_release_fails_by_name():
    (msg,) = tp.lag_problems("acme-app", ("v3.0.1", OTHER), LS_REMOTE)
    assert msg.startswith("acme-app: pinned to template v3.0.1")
    assert "the latest release is v3.1.0" in msg


def test_a_pin_whose_sha_is_not_its_tag_fails():
    (msg,) = tp.lag_problems("acme-app", ("v3.1.0", OTHER), LS_REMOTE)
    assert "is not the commit of tag v3.1.0" in msg


def test_no_release_tag_at_all_is_refused():
    with pytest.raises(tp.ParityError, match="no release tag"):
        tp.latest_release(f"{SHA}\trefs/tags/not-a-release")


# --- the template itself ---------------------------------------------------------------------

def test_local_dev_py_has_no_placeholder():
    """local_dev.py is the same file in every app: the per-app name lives in local_dev_hooks.py."""
    assert "{{" not in (ROOT / "local_dev.py").read_text()


def test_the_hooks_file_declares_the_display_name_and_extend():
    text = (ROOT / "local_dev_hooks.py").read_text()
    assert 'DISPLAY_NAME = "{{app-name}}"' in text
    assert "def extend(app" in text


def test_every_service_that_mounts_local_dev_also_mounts_the_hooks():
    compose = (ROOT / "docker-compose.local.yml").read_text()
    assert compose.count("./local_dev.py:/var/task/local_dev.py:ro") >= 1
    assert compose.count("./local_dev.py:/var/task/local_dev.py:ro") == \
        compose.count("./local_dev_hooks.py:/var/task/local_dev_hooks.py:ro")


def test_the_template_gitignore_has_the_required_block():
    lines = tp.required_ignores((ROOT / ".gitignore").read_text())
    for line in (".local/", ".dev_ports", ".env", "*.whl", "__pycache__/", ".pytest_cache/"):
        assert line in lines


def _sync_local_plugins(tmp_path, plugins_gitignore):
    plugins = tmp_path / "acme-plugins"
    plugins.mkdir()
    (plugins / "plugins.json").write_text('{"plugins": [{"hook": "x.y", "file": "y.py"}]}')
    if plugins_gitignore is not None:
        (plugins / ".gitignore").write_text(plugins_gitignore)
    text = (ROOT / "dev.sh").read_text(encoding="utf-8")
    fn = re.search(r"^sync_local_plugins\(\) \{\n.*?^\}\n", text, re.MULTILINE | re.DOTALL).group(0)
    script = "\n".join([
        "set -euo pipefail",
        'info() { echo "INFO $*"; }', 'warn() { echo "WARN $*" >&2; }', 'error() { echo "ERROR $*" >&2; }',
        f'PLUGINS_DIR="{plugins}"', f'SCRIPT_DIR="{tmp_path}"', 'PROJECT_NAME="acme"',
        fn, "sync_local_plugins",
    ])
    (tmp_path / ".env").write_text("TENANT_ID=acme\n")
    out = subprocess.run([BASH, "-c", script], capture_output=True, text=True, timeout=60, check=False)
    return out, plugins


@pytest.mark.skipif(not BASH, reason="needs bash")
def test_dev_sh_refuses_a_plugins_repo_that_does_not_ignore_the_shim(tmp_path):
    out, plugins = _sync_local_plugins(tmp_path, "__pycache__/\n")
    assert out.returncode != 0
    assert "acme-plugins/.gitignore does not ignore bindings.dev.json" in out.stderr
    assert (plugins / ".gitignore").read_text() == "__pycache__/\n"   # never edited
    assert not (plugins / "bindings.dev.json").exists()


@pytest.mark.skipif(not BASH, reason="needs bash")
def test_dev_sh_writes_the_shim_when_the_plugins_repo_ignores_it(tmp_path):
    out, plugins = _sync_local_plugins(tmp_path, "bindings.dev.json\n")
    assert out.returncode == 0, out.stderr
    assert (plugins / "bindings.dev.json").exists()
    assert (plugins / ".gitignore").read_text() == "bindings.dev.json\n"
