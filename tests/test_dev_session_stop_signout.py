"""`./dev.sh stop` keeps the developer session; `./dev.sh signout` ends it (owner, 2026-12-13).

Pinned here:
  1. stop stops the containers and the refresher, and keeps the sealed session on this computer;
     the next start reuses it with one token call: no pairing, no revoke;
  2. signout ends the session at the cockpit (revoke) and removes it from this computer; the next
     start pairs;
  3. a stored session that is over or refused at start leads to a new pairing, with one clear line;
  4. restart keeps the session (it carries the active door), and the help names signout
     (the README: tests/test_template_readme.py).
The real functions run in bash against a local stub of the relay. Keys and tokens are made per run.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess

import pytest

from tests.dev_session_support import BASH, DOOR, OPENSSL, RELAY, ROOT, Relay, harness, key_file, use_stub
from tests.test_dev_session import _LIVE_LOOP, _answer, _blob, _pair_plan

pytestmark = [pytest.mark.no_sdk,
              pytest.mark.skipif(not BASH or not OPENSSL or not shutil.which("curl"),
                                 reason="needs bash, openssl and curl")]

DEV_SH = ROOT / "dev.sh"


@pytest.fixture
def relay(tmp_path):
    made = []

    def start(plan: dict) -> Relay:
        made.append(Relay(tmp_path, plan))
        return made[-1]
    yield start
    for r in made:
        r.close()


def _blob_file(tmp_path):
    return key_file(tmp_path).parent / "acme.devs.blob"


def _active(door: str = DOOR) -> str:
    return f'mkdir -p "$SCRIPT_DIR/.local"; printf "%s\\n" "{door}" > "$DEV_SESSION_ACTIVE_FILE"'


def _function(text: str, name: str) -> str:
    match = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", text, re.M | re.S)
    assert match, name
    return match.group(0)


# ── 1. stop keeps the session ──────────────────────────────────────────────────────────────────

def test_stop_ends_the_refresher_but_keeps_the_session_and_calls_no_revoke(tmp_path, relay):
    blob = _blob()
    r = relay({f"{RELAY}/revoke": [[200, {}]]})
    out = harness(tmp_path, "\n".join([
        use_stub(r.port), f"_dev_blob_write '{blob}'", _active(), _LIVE_LOOP,
        'dev_session_dc() { echo "DC $*"; }', "docker() { :; }",   # no other checkout's backend runs
        "dev_session_stop", 'kill -0 "$loop" 2>/dev/null && echo ALIVE || echo GONE']))
    assert out.returncode == 0, out.stderr
    assert "DC down" in out.stdout and "GONE" in out.stdout
    assert not r.requests(), "stop never ends the session at the cockpit"
    assert _blob_file(tmp_path).read_text() == blob
    assert not (key_file(tmp_path).parent / "acme.devs.loop.lock").exists()
    assert not (tmp_path / "repo" / ".local" / "dev-session.active").exists()
    assert "./dev.sh signout" in out.stdout
    assert blob not in out.stdout + out.stderr


def test_after_stop_the_next_start_reuses_the_session_with_no_sign_in(tmp_path, relay):
    """stop, then start: one token call with the stored blob; no pair/start and no revoke."""
    old, new_blob = _blob(), _blob()
    r = relay({**_pair_plan(_answer(_blob()), "p" * 32, states=()), f"{RELAY}/revoke": [[200, {}]],
               f"{RELAY}/token": [[200, _answer(new_blob)]]})
    out = harness(tmp_path, "\n".join([
        use_stub(r.port), "DEV_SESSION_POLL_S=0", '_dev_open() { echo OPENED; }',
        f"_dev_blob_write '{old}'", _active(), _LIVE_LOOP,
        'dev_session_dc() { :; }', "docker() { :; }",
        "dev_session_stop", "dev_session_obtain && echo OBTAINED"]))
    assert "OBTAINED" in out.stdout, out.stderr
    assert "OPENED" not in out.stdout
    assert [q["path"] for q in r.requests()] == [f"{RELAY}/token"]
    assert json.loads(r.requests(f"{RELAY}/token")[0]["body"]) == {"blob": old, "mode": "branch"}
    assert _blob_file(tmp_path).read_text() == new_blob
    assert "no sign-in" in out.stdout


def test_a_failed_down_still_stops_the_refresher_and_keeps_the_session(tmp_path, relay):
    blob = _blob()
    r = relay({})
    out = harness(tmp_path, "\n".join([
        use_stub(r.port), f"_dev_blob_write '{blob}'", _active(), _LIVE_LOOP,
        'dev_session_dc() { return 1; }', "docker() { :; }",
        "dev_session_stop", 'kill -0 "$loop" 2>/dev/null && echo ALIVE || echo GONE']))
    assert out.returncode == 0, out.stderr
    assert "GONE" in out.stdout and not r.requests()
    assert _blob_file(tmp_path).read_text() == blob


def test_a_start_with_no_answer_for_the_stored_session_keeps_it_and_does_not_pair(tmp_path, relay):
    blob = _blob()
    r = relay({**_pair_plan(_answer(_blob()), "p" * 32, states=()),
               f"{RELAY}/token": [[503, {"code": "dev_relay_unavailable", "error": "x"}]]})
    out = harness(tmp_path, "\n".join([use_stub(r.port), "DEV_SESSION_POLL_S=0", "_dev_open() { :; }",
                                       f"_dev_blob_write '{blob}'", "dev_session_obtain && echo OBTAINED"]))
    assert "OBTAINED" not in out.stdout
    assert not r.requests(f"{RELAY}/pair/start")
    assert _blob_file(tmp_path).read_text() == blob


# ── 2. signout ends the session ────────────────────────────────────────────────────────────────

def test_signout_stops_a_running_session_revokes_it_and_removes_it(tmp_path, relay):
    blob = _blob()
    r = relay({f"{RELAY}/revoke": [[200, {}]]})
    out = harness(tmp_path, "\n".join([
        use_stub(r.port), f"_dev_blob_write '{blob}'", _active(), _LIVE_LOOP,
        'dev_session_dc() { echo "DC $*"; }', "docker() { :; }",
        "dev_session_signout", 'kill -0 "$loop" 2>/dev/null && echo ALIVE || echo GONE']))
    assert out.returncode == 0, out.stderr
    assert "DC down" in out.stdout and "GONE" in out.stdout
    (req,) = r.requests(f"{RELAY}/revoke")
    assert json.loads(req["body"]) == {"blob": blob} and "x-ajna-dev-sig" in req["headers"]
    assert not _blob_file(tmp_path).exists()
    assert key_file(tmp_path).exists(), "the computer's key stays: it is the computer's identity"
    assert blob not in out.stdout + out.stderr


def test_signout_after_stop_uses_the_named_door_and_the_next_start_pairs(tmp_path, relay):
    blob = _blob()
    r = relay({**_pair_plan(_answer(_blob()), "p" * 32, states=()), f"{RELAY}/revoke": [[200, {}]],
               f"{RELAY}/token": [[200, _answer(_blob())]]})
    # No active session: signout takes the door that the developer names; the stub serves that door.
    out = harness(tmp_path, "\n".join([
        use_stub(r.port), f"_dev_blob_write '{blob}'",
        'eval "_real_door() $(declare -f dev_session_door | sed 1d)"',
        f'dev_session_door() {{ _real_door "$@" && DEV_SESSION_BASE_URL="http://127.0.0.1:{r.port}"; }}',
        'DEV_SESSION_HOST=""', "DEV_SESSION_POLL_S=0", "_dev_open() { :; }",
        f'dev_session_signout "{DOOR}" && echo SIGNED_OUT', "dev_session_obtain && echo OBTAINED"]))
    assert "SIGNED_OUT" in out.stdout and "OBTAINED" in out.stdout, out.stderr
    paths = [q["path"] for q in r.requests()]
    assert paths[0] == f"{RELAY}/revoke" and f"{RELAY}/pair/start" in paths
    # After signout no stored session is used: the one token call is the new sign-in's first
    # (it names the data mode), after the pairing.
    assert paths.count(f"{RELAY}/token") == 1 and paths.index(f"{RELAY}/token") > paths.index(f"{RELAY}/pair/status")


def test_signout_after_stop_with_no_door_is_refused_by_name_and_calls_nothing(tmp_path, relay):
    """No door is committed (#136): with no running session and no door, signout is refused."""
    r = relay({})
    out = harness(tmp_path, "\n".join([use_stub(r.port), f"_dev_blob_write '{_blob()}'", 'DEV_SESSION_HOST=""',
                                       "dev_session_signout || echo REFUSED"]))
    assert "REFUSED" in out.stdout and "DEVELOPER_DOOR_REQUIRED" in out.stderr, out.stderr
    assert not r.requests() and _blob_file(tmp_path).exists()


def test_signout_with_no_session_on_this_computer_says_so_and_calls_nothing(tmp_path, relay):
    r = relay({})
    out = harness(tmp_path, "\n".join([use_stub(r.port), "dev_session_signout && echo DONE"]))
    assert "DONE" in out.stdout, out.stderr
    assert "nothing to end" in out.stdout and not r.requests()


def test_signout_refuses_a_door_that_is_not_the_running_sessions(tmp_path, relay):
    r = relay({})
    out = harness(tmp_path, "\n".join([use_stub(r.port), f"_dev_blob_write '{_blob()}'", _active(),
                                       'dev_session_dc() { echo "DC $*"; }', "docker() { :; }",
                                       'dev_session_signout "https://devs.acme.mini.example.test" || echo "RC=$?"']))
    assert "RC=1" in out.stdout and "DEV_SIGNOUT_DOOR_DIFFERS" in out.stderr
    assert "DC down" not in out.stdout and not r.requests()


def test_signout_refuses_a_shell_trace(tmp_path):
    out = harness(tmp_path, "set -x\ndev_session_signout || echo REFUSED")
    assert "REFUSED" in out.stdout and "DEV_TRACE_REFUSED" in out.stderr


# ── 3. a stored session that is over or refused at start ───────────────────────────────────────

@pytest.mark.parametrize("code,status", [("session_expired", 401), ("grant_replayed", 401),
                                         ("machine_not_approved", 403), ("dev_blob_invalid", 401),
                                         ("dev_signature_invalid", 401)])
def test_a_stored_session_that_is_over_or_refused_at_start_pairs_with_one_clear_line(tmp_path, relay, code, status):
    new_blob = _blob()
    r = relay({**_pair_plan(_answer(new_blob), "p" * 32, states=()),
               f"{RELAY}/token": [[status, {"code": code, "error": "x"}], [200, _answer(new_blob)]]})
    out = harness(tmp_path, "\n".join([use_stub(r.port), "DEV_SESSION_POLL_S=0", "_dev_open() { :; }",
                                       f"_dev_blob_write '{_blob()}'", "dev_session_obtain && echo OBTAINED"]))
    assert "OBTAINED" in out.stdout, out.stderr
    assert r.requests(f"{RELAY}/pair/start")
    lines = [x for x in (out.stdout + out.stderr).splitlines() if code in x]
    assert len(lines) == 1 and "a new sign-in" in lines[0], lines
    assert "ERROR" not in out.stderr
    assert _blob_file(tmp_path).read_text() == new_blob


def test_an_expired_session_says_that_it_has_ended(tmp_path, relay):
    r = relay({**_pair_plan(_answer(_blob()), "p" * 32, states=()),
               f"{RELAY}/token": [[401, {"code": "session_expired", "error": "x"}]]})
    out = harness(tmp_path, "\n".join([use_stub(r.port), "DEV_SESSION_POLL_S=0", "_dev_open() { :; }",
                                       f"_dev_blob_write '{_blob()}'", "dev_session_obtain"]))
    assert "has ended" in out.stdout, out.stdout + out.stderr


# ── 4. wiring: dev.sh, restart, help, README ───────────────────────────────────────────────────

def test_dev_sh_routes_signout_and_names_it_in_the_help():
    text = DEV_SH.read_text()
    assert re.search(r"^  signout\)\s+cmd_signout\s+\"\$@\" ;;", text, re.M)
    assert "dev_session_signout" in _function(text, "cmd_signout")
    help_text = text.split("help|*)", 1)[1]
    assert "signout" in help_text and "keeps your sign-in" in help_text


def test_restart_in_developer_mode_carries_the_active_door_so_the_session_is_kept():
    restart = _function(DEV_SH.read_text(), "cmd_restart")
    assert "DEV_SESSION_ACTIVE_FILE" in restart and "--developer=" in restart
    assert restart.index("DEV_SESSION_ACTIVE_FILE") < restart.index("cmd_stop")


def test_restart_without_the_flag_starts_the_developer_mode_again_with_the_active_door(tmp_path):
    work = tmp_path / "repo"
    (work / ".local").mkdir(parents=True)
    active = work / ".local" / "dev-session.active"
    active.write_text(f"{DOOR}\n")
    script = "\n".join([
        f'DEV_SESSION_ACTIVE_FILE="{active}"',
        'dev_session_active() { [ -f "$DEV_SESSION_ACTIVE_FILE" ]; }',
        'cmd_stop() { echo "STOP $*"; rm -f "$DEV_SESSION_ACTIVE_FILE"; }',
        'cmd_start() { echo "START $*"; }',
        _function(DEV_SH.read_text(), "cmd_restart"),
        "cmd_restart", "cmd_restart backend"])
    out = subprocess.run([BASH, "-c", script], capture_output=True, text=True, timeout=30)
    assert f"START --developer={DOOR}" in out.stdout, out.stdout + out.stderr


def test_the_summary_box_says_that_stop_keeps_the_sign_in():
    box = _function((ROOT / "dev_dx.sh").read_text(), "dx_summary_box")
    assert "./dev.sh signout" in box
