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
        (t / name).parent.mkdir(parents=True, exist_ok=True)   # a parity file may be in a folder
        shutil.copyfile(ROOT / name, t / name)
    return t


def _app(tmp: Path, template: Path, name: str = "acme-app", ref: str = SHA) -> Path:
    """An app born from ``template`` and seeded as ``name`` (the seed's substitution)."""
    a = tmp / "app"
    a.mkdir()
    values = tp.placeholder_values(name)
    for f in sorted(p for p in template.rglob("*") if p.is_file()):
        text = f.read_text(encoding="utf-8")
        for key, value in values.items():
            text = text.replace(key, value)
        target = a / f.relative_to(template)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    (a / "ajna.manifest.json").write_text(f'{{"app": "{name}", "version": 1}}', encoding="utf-8")
    (a / ".ajna").mkdir()
    (a / ".ajna" / "template-ref").write_text(ref + "\n", encoding="utf-8")
    return a


# --- the comparison -------------------------------------------------------------------------

def test_a_freshly_seeded_app_is_in_parity(tmp_path):
    t = _template(tmp_path)
    assert tp.check(_app(tmp_path, t), t) == []


def test_an_app_that_still_holds_the_old_door_file_is_named(tmp_path):
    """The template release has no .ajna/dev-door: a copy left in an app is drift (dev.sh refuses it)."""
    t = _template(tmp_path)
    a = _app(tmp_path, t)
    (a / ".ajna" / "dev-door").write_text("not-set\n", encoding="utf-8")
    assert tp.check(a, t) == ["acme-app: .ajna/dev-door is no longer read: delete it"]


def test_an_app_on_a_release_that_still_ships_the_door_file_may_hold_it(tmp_path):
    t = _template(tmp_path)
    a = _app(tmp_path, t)
    (t / ".ajna").mkdir()
    (t / ".ajna" / "dev-door").write_text("not-set\n", encoding="utf-8")
    (a / ".ajna" / "dev-door").write_text("not-set\n", encoding="utf-8")
    assert tp.check(a, t) == []


def test_the_template_neither_ships_nor_requires_a_door_file():
    assert not (ROOT / ".ajna" / "dev-door").exists()
    assert tp.RETIRED_FILES == (".ajna/dev-door",)
    assert not any("dev-door" in f for f in tp.PARITY_FILES)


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


def test_an_older_template_without_hooks_does_not_require_them(tmp_path):
    """Comparing with a release before local_dev_hooks.py existed: the app needs none."""
    t = _template(tmp_path)
    (t / "local_dev_hooks.py").unlink()
    a = _app(tmp_path, t)
    assert not (a / "local_dev_hooks.py").exists()
    assert tp.check(a, t) == []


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

def test_the_pin_is_one_full_commit(tmp_path):
    t = _template(tmp_path)
    a = _app(tmp_path, t)
    assert tp.read_pin(a) == SHA
    for bad in ("v3.1.0", "v3.1.0 " + SHA, "abc123", SHA.upper(), SHA + " extra"):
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
NOT_A_RELEASE = "c" * 40


def test_the_latest_release_is_the_highest_version_tag():
    assert tp.latest_release(LS_REMOTE) == ("v3.1.0", SHA)


def test_a_pin_on_the_latest_release_passes():
    assert tp.lag_problems("acme-app", SHA, LS_REMOTE) == []


def test_a_pin_behind_the_latest_release_is_named():
    (msg,) = tp.lag_problems("acme-app", OTHER, LS_REMOTE)
    assert msg.startswith(f"acme-app: pinned to template v3.0.10 ({OTHER[:12]})")
    assert "the latest release is v3.1.0" in msg


def test_a_pin_that_is_no_release_is_named():
    (msg,) = tp.lag_problems("acme-app", NOT_A_RELEASE, LS_REMOTE)
    assert f"{NOT_A_RELEASE[:12]} is not a template release" in msg


def test_no_release_tag_at_all_is_refused():
    with pytest.raises(tp.ParityError, match="no release tag"):
        tp.latest_release(f"{SHA}\trefs/tags/not-a-release")


# --- the command line: pinned, latest (fail or warn), and the report mode -------------------

def _run(capsys, argv, monkeypatch, ls_remote=LS_REMOTE):
    monkeypatch.setattr(tp, "_ls_remote_tags", lambda: ls_remote)
    code = tp.main(argv)
    out = capsys.readouterr()
    return code, out.out, out.err


def test_main_passes_an_app_in_parity(tmp_path, capsys, monkeypatch):
    t = _template(tmp_path)
    a = _app(tmp_path, t)
    code, out, _ = _run(capsys, ["--app-dir", str(a), "--template", str(t)], monkeypatch)
    assert code == 0 and "template parity: acme-app: OK" in out


def test_main_fails_on_drift_naming_app_and_file(tmp_path, capsys, monkeypatch):
    t = _template(tmp_path)
    a = _app(tmp_path, t)
    (a / "local_dev.py").write_text("# edited\n")
    code, _, err = _run(capsys, ["--app-dir", str(a), "--template", str(t)], monkeypatch)
    assert code == 1
    assert "template parity: acme-app: local_dev.py differs from the template release" in err


def test_report_mode_reads_no_pin(tmp_path, capsys, monkeypatch):
    """--template compares with a given checkout: an app with no pin yet can be reported."""
    t = _template(tmp_path)
    a = _app(tmp_path, t)
    (a / ".ajna" / "template-ref").unlink()
    code, out, _ = _run(capsys, ["--app-dir", str(a), "--template", str(t)], monkeypatch)
    assert code == 0 and "OK" in out


def test_latest_fail_mode_fails_an_old_pin(tmp_path, capsys, monkeypatch):
    t = _template(tmp_path)
    a = _app(tmp_path, t, ref=OTHER)
    code, _, err = _run(capsys, ["--app-dir", str(a), "--template-dir", str(t), "--latest", "fail"],
                        monkeypatch)
    assert code == 1 and "the latest release is v3.1.0" in err


def test_latest_warn_mode_warns_and_passes(tmp_path, capsys, monkeypatch):
    t = _template(tmp_path)
    a = _app(tmp_path, t, ref=OTHER)
    code, _, err = _run(capsys, ["--app-dir", str(a), "--template-dir", str(t), "--latest", "warn"],
                        monkeypatch)
    assert code == 0
    assert "template parity: WARNING: acme-app: pinned to template v3.0.10" in err


def test_latest_warn_mode_still_fails_on_drift(tmp_path, capsys, monkeypatch):
    t = _template(tmp_path)
    a = _app(tmp_path, t, ref=OTHER)
    (a / "dev.sh").write_text("# edited\n")
    code, _, _ = _run(capsys, ["--app-dir", str(a), "--template-dir", str(t), "--latest", "warn"],
                      monkeypatch)
    assert code == 1


def test_the_latest_check_needs_a_pin(tmp_path, capsys, monkeypatch):
    """--template (report) and --latest do not mix: the latest check is about the app's pin."""
    t = _template(tmp_path)
    a = _app(tmp_path, t)
    code, _, err = _run(capsys, ["--app-dir", str(a), "--template", str(t), "--latest", "fail"],
                        monkeypatch)
    assert code == 2 and "--latest" in err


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


def test_the_schema_gate_is_a_parity_file_in_a_subfolder(tmp_path):
    """ci/schema_compat.py is the template's, unchanged, in every app (the first parity file
    that is not at the repository root)."""
    assert "ci/schema_compat.py" in tp.PARITY_FILES
    t = _template(tmp_path)
    a = _app(tmp_path, t)
    assert (a / "ci" / "schema_compat.py").is_file() and tp.check(a, t) == []
    gate = a / "ci" / "schema_compat.py"
    gate.write_text(gate.read_text() + "\n# a local edit\n")
    assert tp.check(a, t) == ["acme-app: ci/schema_compat.py differs from the template release"]
    gate.unlink()
    assert tp.check(a, t) == ["acme-app: ci/schema_compat.py is missing"]



def test_the_keys_check_is_a_parity_file_and_its_allow_list_is_the_apps(tmp_path):
    """ci/keys_check.py is the template's, unchanged, in every app; ci/keys_check.allow (the
    environment writes a library of the app needs) is the app's own."""
    assert "ci/keys_check.py" in tp.PARITY_FILES
    assert "ci/keys_check.allow" not in tp.PARITY_FILES
    t = _template(tmp_path)
    a = _app(tmp_path, t)
    assert tp.check(a, t) == []
    (a / "ci" / "keys_check.allow").write_text("LANGSMITH_TRACING  # LangSmith reads it only from its environment\n")
    assert tp.check(a, t) == []
    check = a / "ci" / "keys_check.py"
    check.write_text(check.read_text() + "\n# a local edit\n")
    assert tp.check(a, t) == ["acme-app: ci/keys_check.py differs from the template release"]
