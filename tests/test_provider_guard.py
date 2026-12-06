"""App code uses the SDK, never a cloud provider library directly.

This is the bricks rule that lets the same app run on Ajna Cloud (AWS) and on a customer's
Azure or on-prem kit: a direct boto3 call cannot be redirected by a brick. An app born from
this template starts with NO exceptions: secrets go through ``ajna_cloud.put_secret`` and the
other provider work through the SDK, so there is no ``provider-imports.allow`` file. Adding
one is a design change that needs the owner's approval. (Copied from plant-manager-backend.)
"""
import pathlib

import pytest

provider_guard = pytest.importorskip(
    "ajna_cloud.provider_guard", reason="SDK older than the bricks provider guard")

ROOT = pathlib.Path(__file__).resolve().parents[1]
ALLOW_FILE = ROOT / "provider-imports.allow"


def test_no_direct_provider_imports(monkeypatch):
    monkeypatch.chdir(ROOT)  # the guard reports paths relative to the app root
    provider_guard.assert_no_provider_imports("src", ALLOW_FILE)


def test_there_is_no_allow_list():
    """The list may only shrink, and it is empty: a new entry must be a deliberate
    change to this test, not a quiet line in a config file."""
    assert not ALLOW_FILE.exists(), "provider-imports.allow is back; apps use the SDK"


def test_the_guard_catches_a_direct_import(tmp_path, monkeypatch):
    """The guard is not a no-op: a direct boto3 import in app code fails it."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "handler.py").write_text("import boto3\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    with pytest.raises(AssertionError):
        provider_guard.assert_no_provider_imports("src", tmp_path / "provider-imports.allow")
