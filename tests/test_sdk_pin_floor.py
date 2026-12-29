"""The app's SDK pin (the compose BASE_IMAGE line) is never below the developer floor (issue #138).

The pin has ONE owner, the fleet bump: a template sync must keep each app's line (the parity
check masks it). The floor is dev_dx.sh DX_DEV_MIN_SDK, 8.3.0: the first SDK with
ajna_cloud.jwt_verify (SDK #939), so the first whose backend can verify sign-in id tokens. A
plant-manager sync wrote the template's py312-8.1.0 over its own pin (2026-12-17); this test
refuses any pin below the floor, whatever wrote it. The pin is compared AT OR ABOVE the floor,
never equal: an app may pin any later release.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.no_sdk

ROOT = Path(__file__).resolve().parents[1]
#: The first SDK release with ajna_cloud.jwt_verify (SDK #939, v8.3.0).
JWT_VERIFY_FIRST = (8, 3, 0)
_PIN = re.compile(r"^\s*BASE_IMAGE:\s*ghcr\.io/ajnacloud-ksj/ajna-lambda-base:py312-(\d+)\.(\d+)\.(\d+)(\S*)\s*$", re.M)


def pin(text: str) -> tuple[int, int, int, int]:
    """(X, Y, Z, 1) for a release; a pre-release (X.Y.Z.devN, X.Y.ZrcN) is (X, Y, Z, 0), below X.Y.Z."""
    found = _PIN.findall(text)
    assert len(found) == 1, f"one BASE_IMAGE pin expected, found {len(found)}"
    x, y, z, pre = found[0]
    return int(x), int(y), int(z), 0 if pre else 1


def floor() -> tuple[int, int, int]:
    found = re.search(r'^DX_DEV_MIN_SDK="(\d+)\.(\d+)\.(\d+)"', (ROOT / "dev_dx.sh").read_text(encoding="utf-8"), re.M)
    assert found, "dev_dx.sh names no DX_DEV_MIN_SDK"
    return tuple(int(x) for x in found.groups())


def test_the_floor_is_the_first_sdk_that_can_verify_sign_in_tokens():
    assert floor() >= JWT_VERIFY_FIRST


def test_the_sdk_pin_is_at_or_above_the_floor():
    got = pin((ROOT / "docker-compose.local.yml").read_text(encoding="utf-8"))
    assert got >= (*floor(), 1), \
        f"BASE_IMAGE pins SDK {'.'.join(map(str, got[:3]))}: below the developer floor " \
        f"{'.'.join(map(str, floor()))} (a template sync must keep the app's pin; the fleet bump owns it)"


@pytest.mark.parametrize("tag, below", [("8.1.0", True), ("8.2.9", True), ("8.3.0.dev3", True), ("8.3.0rc1", True),
                                        ("8.3.0", False), ("8.4.2", False), ("8.12.1", False),
                                        ("9.0.0", False)])
def test_the_comparison_is_at_or_above_never_equal(tag, below):
    line = f"        BASE_IMAGE: ghcr.io/ajnacloud-ksj/ajna-lambda-base:py312-{tag}\n"
    assert (pin(line) < (*JWT_VERIFY_FIRST, 1)) is below
