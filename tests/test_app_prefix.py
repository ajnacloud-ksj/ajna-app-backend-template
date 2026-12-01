"""APP_PREFIX has ONE source (the cockpit's app record): the app reads it, never writes it."""
import re
from pathlib import Path

import pytest

from src.config import app_prefix as ap

ROOT = Path(__file__).resolve().parent.parent


def test_the_prefix_is_read_from_the_setting(monkeypatch):
    monkeypatch.setenv("APP_PREFIX", " plant-manager ")
    assert ap.app_prefix() == "plant-manager"


@pytest.mark.parametrize("value", [None, "", "   "])
def test_a_missing_prefix_fails_loud_naming_the_record(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("APP_PREFIX", raising=False)
    else:
        monkeypatch.setenv("APP_PREFIX", value)
    with pytest.raises(ap.AppPrefixMissing, match="cockpit's app record"):
        ap.app_prefix()


def test_no_handler_carries_a_literal_prefix():
    for f in (ROOT / "src").rglob("*.py"):
        text = f.read_text(encoding="utf-8")
        assert not re.search(r'app_prefix\s*=\s*["\']', text), f"{f}: a literal app_prefix"
        assert not re.search(r'environ\.get\(\s*["\']APP_PREFIX["\']\s*,', text), \
            f"{f}: APP_PREFIX read with a literal default"
