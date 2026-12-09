"""ci/render_sample.py renders the template as the seed renders a new app (ajna-app-infra
github_seed.py), so CI can run the suite on that copy too (ci/test.sh). The seed's rules are copied
there; these tests pin them."""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.no_sdk

ROOT = Path(__file__).resolve().parent.parent


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "ci" / f"{name}.py")
    assert spec is not None and spec.loader is not None, name
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


rs = _load("render_sample")
tp = _load("template_parity")
TOKEN = "{{" + "app-name}}"   # never literal here: the seed would render this file too


def test_the_seed_rules_are_the_seeds():
    assert rs.EXTS == (".py", ".ts", ".tsx", ".js", ".jsx", ".json", ".toml", ".yml", ".yaml",
                       ".html", ".sh", ".md", ".txt", ".cfg", ".ini", ".env")
    assert rs.MAX_BYTES == 500_000
    # The parity check's substitution is the same, plus the seed's API base (empty for a backend).
    for app in ("acme", "plant-manager"):
        assert {k: v for k, v in rs.values(app).items() if k in tp.placeholder_values(app)} \
            == tp.placeholder_values(app)


@pytest.mark.parametrize("path", ["tests/test_x.py", ".env.example", "a/.env", "ci/x.sh", "m.json"])
def test_a_text_file_the_seed_reads_is_rendered(path):
    assert rs.rendered(path, f"APP={TOKEN}".encode(), rs.values("acme")) == b"APP=acme"


@pytest.mark.parametrize("path,data", [
    ("Dockerfile", f"APP={TOKEN}".encode()),
    ("logo.png", b"\x89PNG" + TOKEN.encode()),
    ("big.py", TOKEN.encode() + b"x" * 500_001),
    ("bin.py", b"\xff\xfe" + TOKEN.encode()),
])
def test_a_file_the_seed_skips_is_left_as_it_is(path, data):
    assert rs.rendered(path, data, rs.values("acme")) == data


def test_the_rendered_template_holds_no_seed_token(tmp_path):
    dest = tmp_path / "app"
    out = subprocess.run([sys.executable, str(ROOT / "ci" / "render_sample.py"), str(dest)],
                         capture_output=True, text=True, check=False)
    assert out.returncode == 0, out.stderr
    assert json.loads((dest / "ajna.manifest.json").read_text())["app"] == rs.SAMPLE_APP
    left = [str(p.relative_to(dest)) for p in dest.rglob("*")
            if p.is_file() and (p.name.endswith(rs.EXTS) or p.name.startswith(".env"))
            and TOKEN in p.read_text(encoding="utf-8", errors="ignore")]
    assert not left, left


def test_an_existing_destination_is_refused(tmp_path):
    out = subprocess.run([sys.executable, str(ROOT / "ci" / "render_sample.py"), str(tmp_path)],
                         capture_output=True, text=True, check=False)
    assert out.returncode != 0 and "RENDER_DEST_EXISTS" in out.stderr


def test_ci_runs_the_rendered_pass_only_in_the_template():
    """ci/test.sh's switch must survive the seed: rendered as an app it must not match the app."""
    text = (ROOT / "ci" / "test.sh").read_text(encoding="utf-8")
    assert "python ci/render_sample.py" in text
    assert TOKEN not in text
    as_app = rs.rendered("ci/test.sh", text.encode(), rs.values("acme")).decode()
    assert as_app == text
