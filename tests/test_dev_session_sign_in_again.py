"""The terminal line when the cockpit needs a FRESH browser sign-in (live bug 2026-12-13).

A browser that stayed signed in for days paired with a sign-in older than the 24-hour session,
and the first poll answered ``session_expired``: "your sign-in has ended (the session maximum)",
which did not say what to do. The cockpit now refuses that sign-in on the consent page and, if a
pairing still has no session time at the poll, answers ``dev_sign_in_again``. Each line says
exactly what to do: start again, and sign in again on the page that opens.
"""
from __future__ import annotations

import secrets
import shutil

import pytest

from tests.dev_session_support import BASH, DOOR, OPENSSL, RELAY, Relay, harness, use_stub

pytestmark = [pytest.mark.no_sdk,
              pytest.mark.skipif(not BASH or not OPENSSL or not shutil.which("curl"),
                                 reason="needs bash, openssl and curl")]


def _line(tmp_path, code: str) -> str:
    out = harness(tmp_path, f'dev_session_door "{DOOR}"\n_dev_refusal_line "{code}"')
    assert out.returncode == 0, out.stderr
    return out.stdout.strip()


def test_sign_in_again_says_to_start_again_and_sign_in_on_the_page(tmp_path):
    line = _line(tmp_path, "dev_sign_in_again")
    assert line.startswith("Developer session (dev_sign_in_again):")
    assert f"./dev.sh start --developer={DOOR} again" in line
    assert "sign in again" in line and "page that opens" in line
    assert "session maximum" not in line


def test_session_expired_names_the_24_hour_session_and_what_to_do(tmp_path):
    line = _line(tmp_path, "session_expired")
    assert "has ended" in line and "24-hour" in line and "session maximum" not in line
    assert f"./dev.sh start --developer={DOOR} again" in line and "page that opens" in line


def test_a_pairing_whose_poll_says_sign_in_again_stops_with_that_line(tmp_path):
    pairing = secrets.token_urlsafe(32)
    plan = {f"{RELAY}/pair/start": [[200, {"pairing_id": pairing, "match": "123-456",
                                           "expires_in": 300,
                                           "consent_url": f"{DOOR}{RELAY}/pair/consent?p={pairing}"}]],
            f"{RELAY}/pair/status": [[200, {"state": "started"}],
                                     [401, {"code": "dev_sign_in_again", "error": "x",
                                            "max_age": 3600}]]}
    r = Relay(tmp_path, plan)
    try:
        out = harness(tmp_path, "\n".join([use_stub(r.port), "DEV_SESSION_POLL_S=0",
                                           "_dev_open() { :; }",
                                           "dev_session_pair && echo PAIRED"]))
    finally:
        r.close()
    assert "PAIRED" not in out.stdout
    assert "(dev_sign_in_again)" in out.stderr and "sign in again" in out.stderr, out.stderr
