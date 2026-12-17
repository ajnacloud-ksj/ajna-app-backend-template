"""The REAL dev script's token requests against the SDK relay's OWN /token contract (issue #138).

The relay (SDK >= 8.1.0, ajna_cloud.handlers.dev_relay.token) requires ``mode`` with no default.
dev_session_lib.sh of template v3.1.0 sent ``{blob}`` only, and every token call was 400
MALFORMED. The other tests compare the script's bodies with literals (a copy of the contract), so
nothing tied the script to the relay. Here each body that the real script sends (the default,
shared, and view-as) is checked against the relay's field sets and modes, read from the INSTALLED
SDK: a change on either side fails this test. Adapted from plant-manager-backend
tests/test_dev_token_relay_contract.py (eba3591e).

Not marked no_sdk: it needs the SDK, so it runs in each app's full CI (ci/test.sh) and skips in
the public template job.
"""
from __future__ import annotations

import pytest

from tests.dev_session_support import harness, use_stub
from tests.test_dev_branch import TOKEN, _answer, _blob, _bodies, _shared, _stored, relay  # noqa: F401

dev_relay = pytest.importorskip("ajna_cloud.handlers.dev_relay", reason="the SDK is required")
C = pytest.importorskip("ajna_cloud.dev_relay_contract", reason="the SDK is required")


def _check_against_the_relay(body: dict) -> None:
    keys = set(body)
    assert dev_relay._TOKEN_FIELDS <= keys, f"missing {sorted(dev_relay._TOKEN_FIELDS - keys)}"
    assert keys <= dev_relay._TOKEN_FIELDS | dev_relay._TOKEN_OPTIONAL, \
        f"fields the relay does not take: {sorted(keys - dev_relay._TOKEN_FIELDS - dev_relay._TOKEN_OPTIONAL)}"
    assert body[C.F_MODE] in C.MODES
    if C.F_AS_ROLE in body:
        assert body[C.F_MODE] == C.MODE_BRANCH          # the relay refuses view-as outside branch


@pytest.mark.parametrize("choose,answer,mode", [
    ("", _answer, "branch"),                                                      # the script's default
    ("dev_branch_choose shared ''", lambda b: _shared(b, developer_purpose=True), "shared"),
    ("dev_branch_choose branch item_editor", lambda b: _answer(b, as_role="item_editor"), "branch"),
], ids=["default", "shared", "view-as"])
def test_every_token_request_of_the_real_script_is_one_the_relay_takes(tmp_path, relay, choose, answer, mode):  # noqa: F811
    old = _blob()
    r = relay({TOKEN: [[200, answer(_blob())]]})
    steps = [use_stub(r.port), _stored(tmp_path, old)] + ([choose] if choose else []) + ['dev_session_token; echo "RC=$?"']
    out = harness(tmp_path, "\n".join(steps))
    assert "RC=0" in out.stdout, out.stderr
    bodies = _bodies(r, TOKEN)
    assert bodies, "the script sent no token request"
    for body in bodies:
        _check_against_the_relay(body)
        assert body[C.F_MODE] == mode


def test_the_script_names_the_relay_s_own_modes_and_fields():
    """The names in the script's contract block are the relay's names (the same strings)."""
    from tests.dev_session_support import SESSION_LIB
    lib = SESSION_LIB.read_text(encoding="utf-8")
    for line in (f'DEV_SESSION_F_MODE="{C.F_MODE}"', f'DEV_SESSION_MODE_BRANCH="{C.MODE_BRANCH}"',
                 f'DEV_SESSION_MODE_SHARED="{C.MODE_SHARED}"', f'DEV_SESSION_F_AS_ROLE="{C.F_AS_ROLE}"'):
        assert line in lib, line
