"""After `./dev.sh stop` in the developer mode, `db-setup` and `reset-db` must not take the KIT
path.

The bug (found while the developer guide was written): stop keeps the developer's sign-in and
says so, but it removes the marker of the running session. `db-setup` and `reset-db` chose
their path by that marker alone, so after a stop they took the kit path: `db-setup` answered
the kit's line (or ran the kit's deploy step), and `reset-db` DELETED the local data service's
volumes, in a checkout whose developer thinks "my branch".

The rule now: stop writes a second marker (the stopped session's door). While it is there and
no session runs, `db-setup` and `reset-db` are REFUSED by name (DEV_SESSION_STOPPED), in one
line that says the two ways on, and nothing runs: no kit step, no docker call, no call to the
relay. They are not run on the branch: both need the running backend (the new token goes to
it, and the seed runs in it). A start clears the marker: `start --developer` (the branch path
works again) or a kit `start` (the checkout is a kit checkout again). `signout` keeps it.

The real functions run in bash. Keys and tokens are made per run.
"""
from __future__ import annotations

import re
import shutil

import pytest

from tests.dev_session_support import BASH, DOOR, OPENSSL, RELAY, ROOT, Relay, harness, use_stub
from tests.test_dev_session import _LIVE_LOOP, _blob

pytestmark = [pytest.mark.no_sdk,
              pytest.mark.skipif(not BASH or not OPENSSL or not shutil.which("curl"),
                                 reason="needs bash, openssl and curl")]

DEV_SH = (ROOT / "dev.sh").read_text(encoding="utf-8")
ACTIVE = f'mkdir -p "$SCRIPT_DIR/.local"; printf "%s\\n" "{DOOR}" > "$DEV_SESSION_ACTIVE_FILE"'
STOPPED = f'mkdir -p "$SCRIPT_DIR/.local"; printf "%s\\n" "{DOOR}" > "$DEV_SESSION_STOPPED_FILE"'
#: Everything the kit path or the branch path would touch says so, loudly.
TRAPS = "\n".join([
    'docker() { echo "TOUCHED docker $*"; }', 'dc() { echo "TOUCHED dc $*"; }',
    'ibex_stop() { echo "TOUCHED ibex_stop"; }', 'ibex_use_local() { echo "TOUCHED kit-path"; return 0; }',
    'kit_names() { echo "TOUCHED kit_names"; }', 'check_docker() { echo "TOUCHED check_docker"; }',
    'wait_backend() { echo "TOUCHED wait_backend"; }',
    'dev_branch_db_setup() { echo "TOUCHED branch-db-setup"; }',
    'dev_branch_reset() { echo "TOUCHED branch-reset"; }',
    'DB_SETUP_RUNNERS_LINE="THE KIT LINE"', 'SETUP_MARKER="$SCRIPT_DIR/.local/setup"',
])


def _function(name: str) -> str:
    match = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", DEV_SH, re.M | re.S)
    assert match, f"dev.sh defines no {name}"
    return match.group(0)


@pytest.fixture
def relay(tmp_path):
    made = []

    def start(plan: dict) -> Relay:
        made.append(Relay(tmp_path, plan))
        return made[-1]
    yield start
    for r in made:
        r.close()


def _run(tmp_path, state: str, call: str):
    return harness(tmp_path, "\n".join([TRAPS, _function("cmd_db_setup"),
                                        _function("cmd_reset_db"), state, call]))


# ── the reproduction: what stop leaves behind ────────────────────────────────

def test_stop_leaves_the_stopped_marker_with_the_sessions_door(tmp_path, relay):
    r = relay({f"{RELAY}/revoke": [[200, {}]]})
    out = harness(tmp_path, "\n".join([
        use_stub(r.port), f"_dev_blob_write '{_blob()}'", ACTIVE, _LIVE_LOOP,
        'dev_session_dc() { echo "DC $*"; }', "docker() { :; }", "dev_session_stop",
        '[ -f "$DEV_SESSION_ACTIVE_FILE" ] && echo ACTIVE || echo NOT-ACTIVE',
        'echo "STOPPED=$(cat "$DEV_SESSION_STOPPED_FILE")"',
        "dev_session_stopped && echo IS-STOPPED"]))
    assert out.returncode == 0, out.stderr
    assert "NOT-ACTIVE" in out.stdout and f"STOPPED={DOOR}" in out.stdout
    assert "IS-STOPPED" in out.stdout


def test_stopping_one_service_is_not_a_stopped_session(tmp_path, relay):
    r = relay({})
    out = harness(tmp_path, "\n".join([
        use_stub(r.port), ACTIVE, 'dev_session_dc() { echo "DC $*"; }', "dev_session_stop ui",
        '[ -f "$DEV_SESSION_STOPPED_FILE" ] && echo MARKED || echo NOT-MARKED',
        '[ -f "$DEV_SESSION_ACTIVE_FILE" ] && echo ACTIVE']))
    assert out.returncode == 0, out.stderr
    assert "NOT-MARKED" in out.stdout and "ACTIVE" in out.stdout


# ── the two commands after a stop ────────────────────────────────────────────

@pytest.mark.parametrize("call", ["cmd_db_setup", "cmd_reset_db", "cmd_reset_db --data-only",
                                  "cmd_reset_db --yes"])
def test_after_a_stop_the_command_is_refused_by_name_and_nothing_runs(tmp_path, call):
    out = _run(tmp_path, STOPPED, f"{call} || echo RC=$?")
    assert "RC=1" in out.stdout, out.stdout + out.stderr
    assert "DEV_SESSION_STOPPED" in out.stderr
    assert "TOUCHED" not in out.stdout, out.stdout           # no kit step, no branch step
    assert "THE KIT LINE" not in out.stderr
    assert out.stderr.count("ERROR") == 1                    # one line


def test_the_refusal_says_the_two_ways_on_and_names_the_door(tmp_path):
    out = _run(tmp_path, STOPPED, "cmd_reset_db || true")
    line = out.stderr
    assert "./dev.sh start --developer" in line and DOOR in line
    assert "./dev.sh start" in line.replace("./dev.sh start --developer", "")   # the kit start
    assert "nothing" in line.lower() and "branch" in line


def test_a_running_session_still_takes_the_branch_path(tmp_path):
    out = _run(tmp_path, ACTIVE + "\n" + STOPPED, "cmd_db_setup; cmd_reset_db --yes")
    assert out.returncode == 0, out.stderr
    assert "TOUCHED branch-db-setup" in out.stdout and "TOUCHED branch-reset" in out.stdout
    assert "kit-path" not in out.stdout and "TOUCHED docker" not in out.stdout


def test_with_no_session_and_no_stopped_marker_the_kit_path_is_unchanged(tmp_path):
    out = _run(tmp_path, "", "cmd_db_setup || echo RC=$?")
    assert "THE KIT LINE" in out.stderr and "RC=1" in out.stdout
    assert "DEV_SESSION_STOPPED" not in out.stderr
    out = _run(tmp_path, "", "cmd_reset_db --bad || echo RC=$?")
    assert "unknown option" in out.stderr and "DEV_SESSION_STOPPED" not in out.stderr


# ── what clears the marker ───────────────────────────────────────────────────

def test_a_start_in_either_mode_clears_the_marker_and_signout_keeps_it(tmp_path):
    out = harness(tmp_path, "\n".join([STOPPED, "dev_session_forget_stopped",
                                       '[ -f "$DEV_SESSION_STOPPED_FILE" ] && echo MARKED || echo CLEAR']))
    assert out.returncode == 0 and "CLEAR" in out.stdout
    session_sh = (ROOT / "dev_session.sh").read_text(encoding="utf-8")
    start = re.search(r"^dev_session_start\(\) \{\n.*?^\}\n", session_sh, re.M | re.S).group(0)
    # The developer start clears it where it writes the marker of the running session.
    assert start.index("dev_session_forget_stopped") > start.index('> "$DEV_SESSION_ACTIVE_FILE"') - 400
    assert "dev_session_forget_stopped" in start
    # The kit start clears it only after it is sure that this is a kit start (past the
    # developer branch and the DEV_SESSION_ACTIVE refusal).
    kit_start = _function("cmd_start")
    assert kit_start.index("dev_session_forget_stopped") > kit_start.index("DEV_SESSION_ACTIVE:")
    signout = re.search(r"^dev_session_signout\(\) \{\n.*?^\}\n", session_sh, re.M | re.S).group(0)
    assert "dev_session_forget_stopped" not in signout and "DEV_SESSION_STOPPED_FILE" not in signout


def test_the_marker_is_a_local_file_of_the_checkout_that_git_ignores():
    lib = (ROOT / "dev_session_lib.sh").read_text(encoding="utf-8")
    assert 'DEV_SESSION_STOPPED_FILE="$SCRIPT_DIR/.local/dev-session.stopped"' in lib
    ignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
    assert re.search(r"^\.local/?$", ignore, re.M), ".local must be ignored"
