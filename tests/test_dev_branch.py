"""Developer data branches in dev.sh (design: developer-data-branches, revision 2; item T1).

`./dev.sh start --developer` works in the developer's OWN data branch by default. The cockpit is
the only one that changes tables there: dev.sh sends the app's declarative schema (the SDK's own
table set, printed by a tool in the backend container) through the signed relay, only when its
hash differs from the hash on the branch record. `--shared` asks for the shared dev data and sends
no schema. `--as=<role>` asks for a narrower view, in the branch only.

No real network, no real key and no container: the relay is the local stand-in of the session
tests, and the container tool is a shell function of the test.
"""
from __future__ import annotations

import hashlib
import json
import secrets
import time

import pytest

from tests.dev_session_support import BASH, DOOR, OPENSSL, RELAY, ROOT, Relay, harness, use_stub

pytestmark = pytest.mark.skipif(not (BASH and OPENSSL), reason="needs bash and openssl")

AREA = "acme__dev_0a1b2c3d"
TOKEN = f"{RELAY}/token"
APPLY = f"{RELAY}/schema/apply"
BRANCH_SH = ROOT / "dev_branch.sh"


def _blob() -> str:
    return secrets.token_urlsafe(48)


def _hash() -> str:
    return hashlib.sha256(secrets.token_bytes(16)).hexdigest()


def _answer(blob: str, **over) -> dict:
    now = int(time.time())
    base = {"token": secrets.token_urlsafe(32), "expires_at": now + 300, "scope": "app:devs:acme",
            "tenant": "devs", "session_exp": now + 3600, "data_api_url": "https://data.example.test",
            "cell_id": "dev:ap-south-1", "cockpit_api_url": "https://cockpit.example.test", "blob": blob,
            "mode": "branch", "area": AREA, "schema_hash": ""}
    base.update(over)
    return {k: v for k, v in base.items() if v is not None}


def _shared(blob: str, **over) -> dict:
    """A shared-mode answer as the relay gives it (SDK 6fecd707): the developer marker, no area."""
    return _answer(blob, **{"mode": "shared", "area": None, "schema_hash": None, "developer_purpose": True, **over})


def _files_line(schema_hash: str, capabilities: dict | None = None, tables: int = 1) -> str:
    """What `python -m ajna_cloud.dev_branch_files` prints: ONE JSON line with sorted keys."""
    schemas = {f"app_t{i}": {"fields": {"id": {"type": "string"}}, "primary_key": ["id"]} for i in range(tables)}
    return json.dumps({"schemas": schemas, "capabilities": capabilities, "schema_hash": schema_hash}, sort_keys=True)


def _tool(tmp_path, line: str, rc: int = 0) -> str:
    """Shell: the container tool as a function (dev.sh runs it in the backend container)."""
    out = tmp_path / "tool.out"
    out.write_text(line + "\n")
    return (f'_dev_branch_tool() {{ echo "TOOL $*" >> "{tmp_path}/tool.calls"; cat "{out}"; return {rc}; }}')


def _stored(tmp_path, blob: str) -> str:
    return f'printf %s "{blob}" > "$DEV_SESSION_BLOB_FILE"'


@pytest.fixture
def relay(tmp_path):
    made = []

    def make(plan):
        r = Relay(tmp_path, plan)
        made.append(r)
        return r
    yield make
    for r in made:
        r.close()


def _bodies(r, path):
    return [json.loads(req["body"]) for req in r.requests(path)]


# ── the token request names the mode ────────────────────────────────────────────────────────────

def test_a_token_request_asks_for_the_branch_by_default(tmp_path, relay):
    old, new = _blob(), _blob()
    r = relay({TOKEN: [[200, _answer(new)]]})
    out = harness(tmp_path, "\n".join([use_stub(r.port), _stored(tmp_path, old),
                                       'dev_session_token; echo "RC=$? MODE=$DEV_SESSION_MODE AREA=$DEV_SESSION_AREA"']))
    assert f"RC=0 MODE=branch AREA={AREA}" in out.stdout, out.stderr
    assert _bodies(r, TOKEN) == [{"blob": old, "mode": "branch"}]


def test_shared_mode_asks_for_shared_and_takes_no_area(tmp_path, relay):
    old = _blob()
    r = relay({TOKEN: [[200, _shared(_blob())]]})
    out = harness(tmp_path, "\n".join([use_stub(r.port), _stored(tmp_path, old), "dev_branch_choose shared ''",
                                       'dev_session_token; echo "RC=$? MODE=$DEV_SESSION_MODE AREA=[$DEV_SESSION_AREA]"']))
    assert "RC=0 MODE=shared AREA=[]" in out.stdout, out.stderr
    assert _bodies(r, TOKEN) == [{"blob": old, "mode": "shared"}]


def test_view_as_goes_in_the_request_and_must_come_back(tmp_path, relay):
    old = _blob()
    r = relay({TOKEN: [[200, _answer(_blob(), as_role="item_editor")]]})
    out = harness(tmp_path, "\n".join([use_stub(r.port), _stored(tmp_path, old), "dev_branch_choose branch item_editor",
                                       'dev_session_token; echo "RC=$?"']))
    assert "RC=0" in out.stdout, out.stderr
    assert _bodies(r, TOKEN) == [{"blob": old, "mode": "branch", "as_role": "item_editor"}]


@pytest.mark.parametrize("role", ["Admin", "a b", "x" * 65, "-lead", 'a"b', "a;b", "a.b"])
def test_a_view_as_role_outside_the_relays_shape_is_refused_before_any_call(tmp_path, relay, role):
    r = relay({TOKEN: [[200, _answer(_blob())]]})
    out = harness(tmp_path, "\n".join([use_stub(r.port), f"dev_branch_choose branch '{role}' || echo REFUSED"]))
    assert "REFUSED" in out.stdout and "DEV_AS_ROLE_REFUSED" in out.stderr
    assert r.requests() == []


def test_view_as_is_for_the_branch_only(tmp_path, relay):
    r = relay({TOKEN: [[200, _shared(_blob())]]})
    out = harness(tmp_path, "\n".join([use_stub(r.port), "dev_branch_choose shared item_editor || echo REFUSED"]))
    assert "REFUSED" in out.stdout and "DEV_AS_ROLE_BRANCH_ONLY" in out.stderr
    assert r.requests() == []


def test_an_unknown_mode_is_refused(tmp_path):
    out = harness(tmp_path, f'dev_session_door "{DOOR}"\ndev_branch_choose both "" || echo REFUSED')
    assert "REFUSED" in out.stdout and "DEV_MODE_REFUSED" in out.stderr


# ── the token answer is for the mode that was asked ─────────────────────────────────────────────

@pytest.mark.parametrize("over", [
    {"mode": "shared"}, {"mode": None}, {"area": None}, {"schema_hash": None},
    {"area": "other__dev_0a1b2c3d"}, {"area": "acme"}, {"area": "acme__dev_0A1B2C3D"},
    {"area": "acme__dev_0a1b2c3"}, {"area": "acme__dev_0a1b2c3d4"}, {"schema_hash": "abc"},
    {"schema_hash": "Z" * 64}, {"as_role": "item_editor"},
])
def test_a_branch_answer_that_is_not_this_apps_branch_is_refused_as_a_whole(tmp_path, relay, over):
    old = _blob()
    r = relay({TOKEN: [[200, _answer(_blob(), **over)]]})
    out = harness(tmp_path, "\n".join([use_stub(r.port), _stored(tmp_path, old),
                                       'dev_session_token || echo "RC=$?"', 'echo "ANSWER=[$DEV_SESSION_ANSWER]"',
                                       'ls "$DEV_SESSION_BLOB_FILE" 2>/dev/null || echo NO_BLOB']))
    assert "RC=3" in out.stdout and "DEV_ANSWER_NOT_FOR_THIS_MODE" in out.stderr, out.stdout + out.stderr
    assert "ANSWER=[]" in out.stdout and "NO_BLOB" in out.stdout


@pytest.mark.parametrize("over", [{"area": AREA}, {"mode": "branch"}, {"as_role": "x"}, {"schema_hash": ""}])
def test_a_shared_answer_with_a_branch_field_is_refused(tmp_path, relay, over):
    r = relay({TOKEN: [[200, _shared(_blob(), **over)]]})
    out = harness(tmp_path, "\n".join([use_stub(r.port), _stored(tmp_path, _blob()), "dev_branch_choose shared ''",
                                       'dev_session_token || echo "RC=$?"']))
    assert "RC=3" in out.stdout and "DEV_ANSWER_NOT_FOR_THIS_MODE" in out.stderr


# ── contract §1, §1a: a shared answer carries the developer marker; a branch answer its area ──

def test_a_shared_answer_with_the_developer_marker_is_taken(tmp_path, relay):
    r = relay({TOKEN: [[200, _shared(_blob())]]})
    out = harness(tmp_path, "\n".join([use_stub(r.port), _stored(tmp_path, _blob()), "dev_branch_choose shared ''",
                                       'dev_session_token; echo "RC=$? MODE=$DEV_SESSION_MODE"']))
    assert "RC=0 MODE=shared" in out.stdout, out.stderr


@pytest.mark.parametrize("purpose", [None, False, "true", 1], ids=["absent", "false", "a-string", "a-number"])
def test_a_shared_answer_without_the_developer_marker_is_refused_by_name(tmp_path, relay, purpose):
    r = relay({TOKEN: [[200, _shared(_blob(), developer_purpose=purpose)]]})
    out = harness(tmp_path, "\n".join([use_stub(r.port), _stored(tmp_path, _blob()), "dev_branch_choose shared ''",
                                       'dev_session_token || echo "RC=$?"', 'echo "ANSWER=[$DEV_SESSION_ANSWER]"']))
    assert "RC=3" in out.stdout and "DEV_ANSWER_NOT_DEVELOPER_PURPOSE" in out.stderr, out.stdout + out.stderr
    assert "ANSWER=[]" in out.stdout          # nothing goes to the backend


def test_a_shared_answer_with_the_marker_twice_is_refused(tmp_path):
    raw = '{"mode": "shared", "developer_purpose": true, "developer_purpose": true}'
    out = harness(tmp_path, f"_dev_answer_mode '{raw}' shared || echo \"RC=$?\"")
    assert "RC=1" in out.stdout and "DEV_ANSWER_NOT_DEVELOPER_PURPOSE" in out.stderr, out.stdout + out.stderr


def test_a_branch_answer_carries_its_area_and_no_marker_and_is_taken(tmp_path, relay):
    answer = _answer(_blob())
    assert "developer_purpose" not in answer and answer["area"] == AREA
    r = relay({TOKEN: [[200, answer]]})
    out = harness(tmp_path, "\n".join([use_stub(r.port), _stored(tmp_path, _blob()),
                                       'dev_session_token; echo "RC=$? AREA=$DEV_SESSION_AREA"']))
    assert f"RC=0 AREA={AREA}" in out.stdout, out.stderr


def test_a_view_as_answer_for_another_role_is_refused(tmp_path, relay):
    r = relay({TOKEN: [[200, _answer(_blob(), as_role="owner")]]})
    out = harness(tmp_path, "\n".join([use_stub(r.port), _stored(tmp_path, _blob()),
                                       "dev_branch_choose branch item_editor", 'dev_session_token || echo "RC=$?"']))
    assert "RC=3" in out.stdout and "DEV_ANSWER_NOT_FOR_THIS_MODE" in out.stderr


def test_after_pairing_the_first_token_call_names_the_mode(tmp_path, relay):
    """pair/status answers with a session that has no mode: it is never handed to a backend."""
    first, second = _blob(), _blob()
    paired = _answer(first, mode=None, area=None, schema_hash=None)
    r = relay({f"{RELAY}/pair/start": [[200, {"pairing_id": "p" * 24, "match": "123-456",
                                              "consent_url": f"{DOOR}{RELAY}/pair/consent?p=ticket"}]],
               f"{RELAY}/pair/status": [[200, paired]], TOKEN: [[200, _answer(second)]]})
    out = harness(tmp_path, "\n".join([use_stub(r.port), "dx_opener() { return 1; }", "DEV_SESSION_POLL_S=0",
                                       'dev_session_obtain; echo "RC=$? AREA=$DEV_SESSION_AREA"',
                                       'cat "$DEV_SESSION_BLOB_FILE"']))
    assert f"RC=0 AREA={AREA}" in out.stdout, out.stderr
    assert _bodies(r, TOKEN) == [{"blob": first, "mode": "branch"}]
    assert out.stdout.rstrip().endswith(second)


def test_a_pairing_answer_that_names_a_mode_is_refused(tmp_path, relay):
    r = relay({f"{RELAY}/pair/start": [[200, {"pairing_id": "p" * 24, "match": "123-456",
                                              "consent_url": f"{DOOR}{RELAY}/pair/consent?p=ticket"}]],
               f"{RELAY}/pair/status": [[200, _answer(_blob())]]})
    out = harness(tmp_path, "\n".join([use_stub(r.port), "dx_opener() { return 1; }", "DEV_SESSION_POLL_S=0",
                                       'dev_session_obtain || echo "RC=$?"']))
    assert "RC=1" in out.stdout and "DEV_ANSWER_MALFORMED" in out.stderr
    assert r.requests(TOKEN) == []


@pytest.mark.parametrize("code,status,words", [
    ("DEV_AREA_LIMIT", 409, "maximum number of developer branches"),
    ("DEV_AREA_DEV_ONLY", 403, "dev environment"),
    ("AS_ROLE_NOT_DEFINED", 403, "./dev.sh roles"),
    ("AS_ROLE_LOCAL_ONLY", 403, "your own branch"),
    ("DEV_AREA_DROPPING", 409, "run ./dev.sh reset-db again"),
    ("DEV_AREA_DROP_IN_PROGRESS", 409, "being removed"),
    ("DEV_AREA_NOT_OPEN", 409, "not open"),
    ("DEV_AREA_APP_NOT_ACTIVE", 409, "not active"),
    ("DEV_AREA_NOT_YOURS", 403, "not yours"),
    ("DEV_AREA_NOT_A_DEVELOPER", 403, "developer role"),
    ("dev_branch_unavailable", 503, "Tell the platform operator"),
    ("dev_request_malformed", 400, "newer than the deployed dev app"),
])
def test_each_branch_refusal_of_the_token_route_has_its_own_line(tmp_path, relay, code, status, words):
    """The data service's codes are UPPER case on the wire: they are read, not turned into 'unknown'."""
    r = relay({TOKEN: [[status, {"code": code, "error": "x"}]]})
    out = harness(tmp_path, "\n".join([use_stub(r.port), _stored(tmp_path, _blob()), 'dev_session_token || echo "RC=$?"',
                                       'echo "REFUSAL=$DEV_SESSION_REFUSAL"', '_dev_refusal_line "$DEV_SESSION_REFUSAL"']))
    assert f"REFUSAL={code}" in out.stdout, out.stdout + out.stderr
    assert f"({code})" in out.stdout and words in out.stdout


def test_the_session_file_of_the_backend_names_the_mode_the_branch_and_the_role_unchanged(tmp_path, relay):
    """The SDK checks the file against the token: mode always, area and as_role exactly as answered."""
    for wanted, answer in (("branch ''", _answer(_blob())), ("branch item_editor", _answer(_blob(), as_role="item_editor")),
                           ("shared ''", _shared(_blob()))):
        r = relay({TOKEN: [[200, answer]]})
        out = harness(tmp_path, "\n".join([use_stub(r.port), _stored(tmp_path, _blob()), f"dev_branch_choose {wanted}",
                                            "dev_session_token", 'echo "FILE=$DEV_SESSION_ANSWER"']))
        kept = json.loads(out.stdout.split("FILE=", 1)[1].splitlines()[0])
        assert kept == {k: v for k, v in answer.items() if k != "blob"}, out.stderr
        assert ("area" in kept) is (kept["mode"] == "branch")


# ── the mode of this computer's session: one for all checkouts ──────────────────────────────────

def test_the_chosen_mode_is_stored_beside_the_session_and_the_refresher_reads_it(tmp_path, relay):
    r = relay({TOKEN: [[200, _shared(_blob())]]})
    out = harness(tmp_path, "\n".join([use_stub(r.port), _stored(tmp_path, _blob()), "dev_branch_choose shared ''",
                                       "dev_branch_store", 'ls -l "$DEV_SESSION_MODE_FILE" | cut -c1-10',
                                       # A later process (the refresher, another command) knows only the door.
                                       'DEV_SESSION_MODE=""; DEV_SESSION_AS_ROLE=""', "dev_branch_load",
                                       'dev_session_token; echo "RC=$? MODE=$DEV_SESSION_MODE"']))
    assert "-rw-------" in out.stdout and "RC=0 MODE=shared" in out.stdout, out.stderr
    assert _bodies(r, TOKEN)[0]["mode"] == "shared"


def test_the_stored_mode_keeps_the_view_as_role(tmp_path):
    out = harness(tmp_path, "\n".join([f'dev_session_door "{DOOR}"', "dev_branch_choose branch item_editor",
                                       'mkdir -p "$DEV_SESSION_DIR"', "dev_branch_store",
                                       'DEV_SESSION_MODE=""; DEV_SESSION_AS_ROLE=""', "dev_branch_load",
                                       'echo "MODE=$DEV_SESSION_MODE AS=$DEV_SESSION_AS_ROLE"']))
    assert "MODE=branch AS=item_editor" in out.stdout, out.stderr


@pytest.mark.parametrize("content", ["", "both", "branch Admin", "shared item_editor", "branch a b", "branch\nshared"])
def test_a_stored_mode_that_is_not_this_scripts_is_refused(tmp_path, content):
    out = harness(tmp_path, "\n".join([f'dev_session_door "{DOOR}"', 'mkdir -p "$DEV_SESSION_DIR"',
                                       f"printf '%s' '{content}' > \"$DEV_SESSION_MODE_FILE\"",
                                       'dev_branch_load || echo "RC=$?"']))
    assert "RC=1" in out.stdout and "DEV_MODE_FILE_REFUSED" in out.stderr


def test_with_no_stored_mode_a_later_command_is_refused_and_does_not_guess(tmp_path):
    out = harness(tmp_path, "\n".join([f'dev_session_door "{DOOR}"', 'DEV_SESSION_MODE=""',
                                       'dev_branch_load || echo "RC=$?"']))
    assert "RC=1" in out.stdout and "DEV_MODE_NOT_STORED" in out.stderr


def test_another_checkout_with_another_mode_is_refused_while_its_backend_runs(tmp_path):
    """One session and one refresher serve every checkout: two modes at once cannot be."""
    out = harness(tmp_path, "\n".join([f'dev_session_door "{DOOR}"', 'mkdir -p "$DEV_SESSION_DIR"',
                                       "dev_branch_choose shared ''", "dev_branch_store",
                                       "_dev_backends() { echo other1; echo mine1; }", "_dev_own_backends() { echo mine1; }",
                                       "dev_branch_choose branch ''", 'dev_branch_same_as_running || echo "RC=$?"']))
    assert "RC=1" in out.stdout and "DEV_MODE_DIFFERS" in out.stderr and "shared" in out.stderr


@pytest.mark.parametrize("others,stored,wanted", [("", "shared ''", "branch ''"),
                                                  ("other1", "branch ''", "branch ''"),
                                                  ("other1", "branch item_editor", "branch item_editor")])
def test_a_new_mode_is_taken_when_no_other_checkout_runs_or_the_mode_is_the_same(tmp_path, others, stored, wanted):
    out = harness(tmp_path, "\n".join([f'dev_session_door "{DOOR}"', 'mkdir -p "$DEV_SESSION_DIR"',
                                       f"dev_branch_choose {stored}", "dev_branch_store",
                                       f"_dev_backends() {{ echo mine1; [ -z '{others}' ] || echo '{others}'; }}",
                                       "_dev_own_backends() { echo mine1; }",
                                       f"dev_branch_choose {wanted}", 'dev_branch_same_as_running; echo "RC=$?"']))
    assert "RC=0" in out.stdout, out.stderr


# ── the schema: applied by the cockpit, only when its hash changed ──────────────────────────────

def _sync(tmp_path, r, line, server_hash, *, force="", extra=()):
    blob = _blob()
    body = "\n".join([use_stub(r.port), _stored(tmp_path, blob), _tool(tmp_path, line),
                      "DEV_SESSION_RETRY_S=0", f'DEV_SESSION_SERVER_HASH="{server_hash}"',
                      f'DEV_SESSION_AREA="{AREA}"', *extra,
                      f'rc=0; dev_branch_sync {force} || rc=$?; echo "RC=$rc"',
                      'echo "BLOB=$(cat "$DEV_SESSION_BLOB_FILE" 2>/dev/null || true)"'])
    return blob, harness(tmp_path, body)


def _applied(schema_hash, **over):
    base = {"area": AREA, "complete": True, "changes": [], "menu": "unchanged", "schema_hash": schema_hash,
            "swap_again": False, "unchecked_types": []}
    base.update(over)
    return base


def test_the_same_hash_sends_nothing(tmp_path, relay):
    h = _hash()
    r = relay({APPLY: [[200, _applied(h)]]})
    _, out = _sync(tmp_path, r, _files_line(h), h)
    assert "RC=0" in out.stdout and "up to date" in out.stdout, out.stderr
    assert r.requests() == []


def test_a_new_hash_sends_the_sdks_table_set_unchanged(tmp_path, relay):
    h = _hash()
    caps = {"capabilities": [{"name": "app.items.write"}], "starter_roles": [{"name": "item_editor"}], "version": 1}
    line = _files_line(h, caps, tables=3)
    r = relay({APPLY: [[200, _applied(h, changes=[{"table": "app_t0", "action": "create"},
                                                 {"table": "app_t1", "action": "recreate", "columns": "qty",
                                                  "reason": "type changed"}], menu="stored")]]})
    blob, out = _sync(tmp_path, r, line, "")
    assert "RC=0" in out.stdout, out.stderr
    sent = json.loads(line)
    assert _bodies(r, APPLY) == [{"blob": blob, "schemas": sent["schemas"], "capabilities": caps}]
    # Signed like every machine route, and the blob is NOT rotated by an apply.
    assert "x-ajna-dev-sig" in r.requests(APPLY)[0]["headers"]
    assert f"BLOB={blob}" in out.stdout
    assert "app_t0: create" in out.stdout and "app_t1: recreate (qty) type changed" in out.stdout
    assert "role menu: stored" in out.stdout
    assert r.requests(TOKEN) == []


def test_no_capabilities_file_leaves_the_key_out(tmp_path, relay):
    h = _hash()
    line = _files_line(h, None)
    r = relay({APPLY: [[200, _applied(h)]]})
    blob, out = _sync(tmp_path, r, line, "")
    assert "RC=0" in out.stdout, out.stderr
    assert _bodies(r, APPLY) == [{"blob": blob, "schemas": json.loads(line)["schemas"]}]


def test_db_setup_forces_the_apply_with_the_same_hash(tmp_path, relay):
    h = _hash()
    r = relay({APPLY: [[200, _applied(h)]]})
    _, out = _sync(tmp_path, r, _files_line(h), h, force="force")
    assert "RC=0" in out.stdout and len(r.requests(APPLY)) == 1, out.stderr


def test_an_apply_that_is_not_complete_is_sent_again_until_it_is(tmp_path, relay):
    h = _hash()
    r = relay({APPLY: [[200, _applied("", complete=False, changes=[{"table": "app_t0", "action": "create"}])],
                       [200, _applied("", complete=False)], [200, _applied(h)]]})
    blob, out = _sync(tmp_path, r, _files_line(h), "")
    assert "RC=0" in out.stdout, out.stderr
    bodies = _bodies(r, APPLY)
    assert len(bodies) == 3 and bodies[0] == bodies[1] == bodies[2]


def test_an_apply_that_never_completes_stops_with_a_named_error(tmp_path, relay):
    r = relay({APPLY: [[200, _applied("", complete=False)]]})
    _, out = _sync(tmp_path, r, _files_line(_hash()), "", extra=("DEV_BRANCH_APPLY_TRIES=3",))
    assert "RC=1" in out.stdout and "DEV_SCHEMA_APPLY_NOT_COMPLETE" in out.stderr
    assert len(r.requests(APPLY)) == 3


def test_swap_again_takes_a_new_branch_token(tmp_path, relay):
    h, new = _hash(), _blob()
    r = relay({APPLY: [[200, _applied(h, swap_again=True)]], TOKEN: [[200, _answer(new, schema_hash=h)]]})
    blob, out = _sync(tmp_path, r, _files_line(h), "")
    assert "RC=0" in out.stdout, out.stderr
    assert _bodies(r, TOKEN) == [{"blob": blob, "mode": "branch"}]
    assert f"BLOB={new}" in out.stdout


@pytest.mark.parametrize("code,status", [("dev_apply_in_progress", 409), ("dev_schema_apply_failed", 502),
                                         ("dev_rate_limited", 429)])
def test_a_refusal_that_can_pass_is_tried_again(tmp_path, relay, code, status):
    h = _hash()
    r = relay({APPLY: [[status, {"code": code, "error": "x", "retry_after": 1}], [200, _applied(h)]]})
    _, out = _sync(tmp_path, r, _files_line(h), "")
    assert "RC=0" in out.stdout and len(r.requests(APPLY)) == 2, out.stderr


@pytest.mark.parametrize("code,status,words", [
    ("dev_schema_invalid", 400, "src/schemas"),
    ("DEV_AREA_DROPPING", 409, "being removed"),
    ("dev_branch_unavailable", 503, "Tell the platform operator"),
    ("not_a_developer", 403, "developer role"),
    ("session_expired", 401, "sign in"),
])
def test_a_final_refusal_of_the_apply_stops_with_its_line_and_one_call(tmp_path, relay, code, status, words):
    r = relay({APPLY: [[status, {"code": code, "error": "x"}]]})
    _, out = _sync(tmp_path, r, _files_line(_hash()), "")
    assert "RC=1" in out.stdout and f"({code})" in out.stderr and words in out.stderr, out.stderr
    assert len(r.requests(APPLY)) == 1


def test_an_apply_answer_for_another_branch_is_refused(tmp_path, relay):
    h = _hash()
    r = relay({APPLY: [[200, _applied(h, area="acme__dev_ffffffff")]]})
    _, out = _sync(tmp_path, r, _files_line(h), "")
    assert "RC=1" in out.stdout and "DEV_ANSWER_MALFORMED" in out.stderr


def test_a_complete_apply_with_another_hash_than_the_sdks_is_named(tmp_path, relay):
    """The SDK in the image and the cockpit must agree on the hash, or every start applies again."""
    r = relay({APPLY: [[200, _applied(_hash())]]})
    _, out = _sync(tmp_path, r, _files_line(_hash()), "")
    assert "RC=0" in out.stdout and "DEV_SCHEMA_HASH_DIFFERS" in out.stderr


def test_columns_the_cockpit_cannot_compare_are_named_with_its_help(tmp_path, relay):
    h = _hash()
    r = relay({APPLY: [[200, _applied(h, unchecked_types=[{"table": "app_t0", "columns": "tags, dims"}],
                                      help="remove the schema file, start, put it back, start")]]})
    _, out = _sync(tmp_path, r, _files_line(h), "")
    assert "RC=0" in out.stdout, out.stderr
    assert "DEV_SCHEMA_UNCHECKED_TYPES" in out.stderr and "app_t0: tags, dims" in out.stderr
    assert "remove the schema file, start, put it back, start" in out.stderr


def test_a_request_over_the_relays_limit_for_this_route_is_not_sent(tmp_path, relay):
    h = _hash()
    r = relay({APPLY: [[200, _applied(h)]]})
    line = _files_line(h, {"pad": "x" * 1048576})
    _, out = _sync(tmp_path, r, line, "")
    assert "RC=1" in out.stdout and "DEV_REQUEST_TOO_LARGE" in out.stderr
    assert r.requests() == []


def test_the_other_routes_keep_their_small_limit(tmp_path, relay):
    r = relay({TOKEN: [[200, _answer(_blob())]]})
    out = harness(tmp_path, "\n".join([use_stub(r.port), '_dev_post "$DEV_SESSION_PATH_TOKEN" "$(printf "%09000d" 0)" || echo "RC=$?"']))
    assert "RC=1" in out.stdout and "DEV_REQUEST_TOO_LARGE" in out.stderr and r.requests() == []


_H = "a" * 64


@pytest.mark.parametrize("line", [
    "", "not json", '{"schemas": {}}', '["schemas"]',
    '{"capabilities": null, "schema_hash": "abc", "schemas": {}}',
    f'{{"capabilities": null, "schema_hash": "{_H}", "schemas": {{}}}} x',
    f'{{"schemas": {{}}, "capabilities": null, "schema_hash": "{_H}"}}',
    f'{{"capabilities": 7, "schema_hash": "{_H}", "schemas": {{}}}}',
    f'{{"capabilities": [1], "schema_hash": "{_H}", "schemas": {{}}}}',
    # The hash marker two times: which one is the tool's is not for dev.sh to choose.
    f'{{"capabilities": {{"x": 1, "schema_hash": "{_H}", "schemas": {{}}}}, "schema_hash": "{_H}", "schemas": {{}}}}',
])
def test_tool_output_that_is_not_the_one_json_line_is_refused(tmp_path, relay, line):
    r = relay({APPLY: [[200, _applied(_hash())]]})
    _, out = _sync(tmp_path, r, line, "")
    assert "RC=1" in out.stdout and "DEV_SCHEMA_FILES_REFUSED" in out.stderr and r.requests() == []


def test_two_lines_of_tool_output_are_refused(tmp_path, relay):
    r = relay({APPLY: [[200, _applied(_hash())]]})
    _, out = _sync(tmp_path, r, _files_line(_hash()) + "\n" + _files_line(_hash()), "")
    assert "RC=1" in out.stdout and "DEV_SCHEMA_FILES_REFUSED" in out.stderr and r.requests() == []


def test_a_failed_tool_stops_the_start_and_names_the_sdk(tmp_path, relay):
    r = relay({APPLY: [[200, _applied(_hash())]]})
    blob = _blob()
    out = harness(tmp_path, "\n".join([use_stub(r.port), _stored(tmp_path, blob), _tool(tmp_path, "boom", rc=2),
                                       'DEV_SESSION_SERVER_HASH=""', 'dev_branch_sync || echo "RC=$?"']))
    assert "RC=1" in out.stdout and "DEV_SCHEMA_FILES_FAILED" in out.stderr and "ajna_cloud.dev_branch_files" in out.stderr
    assert r.requests() == []


def test_the_tool_runs_in_the_backend_container_on_the_apps_own_files(tmp_path):
    """The real function (not the test's): its docker compose call, with compose as a recorder."""
    work = tmp_path / "repo"
    (work / "src").mkdir(parents=True)
    (work / "src" / "seed.py").write_text("")
    (work / "capabilities.generated.json").write_text("{}")
    out = harness(tmp_path, "\n".join([f'dev_session_door "{DOOR}"',
                                       'dev_session_dc() { echo "DC $*"; }', "_dev_branch_tool"]))
    assert out.returncode == 0, out.stderr
    build, run = [ln for ln in (out.stderr + out.stdout).splitlines() if ln.startswith("DC ")]
    assert build == "DC build backend"
    assert run.startswith("DC run --rm --no-deps -T --entrypoint python ")
    assert f"-v {work}/capabilities.generated.json:/run/ajna-branch/capabilities.generated.json:ro" in run
    assert run.endswith("backend -m ajna_cloud.dev_branch_files --schemas-dir /var/task/src/schemas "
                        "--capabilities /run/ajna-branch/capabilities.generated.json --seed")


def test_an_app_with_no_seed_and_no_capabilities_file_names_neither(tmp_path):
    (tmp_path / "repo").mkdir()
    out = harness(tmp_path, "\n".join([f'dev_session_door "{DOOR}"',
                                       'dev_session_dc() { echo "DC $*"; }', "_dev_branch_tool"]))
    run = out.stdout.splitlines()[-1]
    assert run == ("DC run --rm --no-deps -T --entrypoint python backend -m ajna_cloud.dev_branch_files "
                   "--schemas-dir /var/task/src/schemas")


def test_shared_mode_never_sends_a_schema(tmp_path, relay):
    r = relay({APPLY: [[200, _applied(_hash())]]})
    out = harness(tmp_path, "\n".join([use_stub(r.port), _stored(tmp_path, _blob()), _tool(tmp_path, _files_line(_hash())),
                                       "dev_branch_choose shared ''", 'dev_branch_sync; echo "RC=$?"',
                                       'dev_branch_sync force || echo "FORCED=$?"']))
    assert "RC=0" in out.stdout and "FORCED=1" in out.stdout and "DEV_DB_SETUP_BRANCH_ONLY" in out.stderr
    assert r.requests() == [] and not (tmp_path / "tool.calls").exists()


# ── the seed of a new branch ────────────────────────────────────────────────────────────────────

def _seed(tmp_path, *, line="", err="", rc=0, pre=()):
    (tmp_path / "seed.out").write_text(line + ("\n" if line else ""))
    (tmp_path / "seed.err").write_text(err)
    tool = (f'_dev_branch_seed_tool() {{ echo CALLED >> "{tmp_path}/seed.calls"; cat "{tmp_path}/seed.err" > "$1"; '
            f'cat "{tmp_path}/seed.out"; return {rc}; }}')
    return harness(tmp_path, "\n".join([f'dev_session_door "{DOOR}"', tool, *pre,
                                        'rc=0; dev_branch_seed || rc=$?; echo "RC=$rc"',
                                        'ls "$SCRIPT_DIR/.local/dev-session.seed.err" 2>/dev/null || echo NO_ERR_FILE']))


def test_a_new_branch_gets_the_apps_seed_and_says_so(tmp_path):
    out = _seed(tmp_path, line='{"seed": "ran", "version": 1}')
    assert "RC=0" in out.stdout and "has the app's seed rows now" in out.stdout and "NO_ERR_FILE" in out.stdout


@pytest.mark.parametrize("state", ["current", "none"])
def test_a_seeded_branch_or_an_app_with_no_seed_says_nothing(tmp_path, state):
    out = _seed(tmp_path, line=json.dumps({"seed": state}))
    assert "RC=0" in out.stdout and "seed" not in out.stdout.replace("NO_ERR_FILE", "") and out.stderr == ""


def test_a_failed_seed_stops_the_start_with_the_apps_own_lines(tmp_path):
    out = _seed(tmp_path, err="dev_branch_seed: SeedFailed: upsert into app_tenant_config was refused\n", rc=1)
    assert "RC=1" in out.stdout and "DEV_BRANCH_SEED_FAILED" in out.stderr
    assert "SeedFailed: upsert into app_tenant_config was refused" in out.stderr
    assert (tmp_path / "seed.calls").read_text().count("CALLED") == 1      # no retry loop
    assert "NO_ERR_FILE" in out.stdout


def test_an_sdk_with_no_seed_step_is_named_and_the_start_goes_on(tmp_path):
    out = _seed(tmp_path, err="/usr/bin/python: No module named ajna_cloud.dev_branch_seed\n", rc=1)
    assert "RC=0" in out.stdout and "DEV_BRANCH_SEED_NOT_AVAILABLE" in out.stderr and "NOT seeded" in out.stderr


def test_another_missing_module_is_a_failed_seed_not_a_missing_step(tmp_path):
    out = _seed(tmp_path, err="ModuleNotFoundError: No module named 'src.missing'\n", rc=1)
    assert "RC=1" in out.stdout and "DEV_BRANCH_SEED_FAILED" in out.stderr


def test_a_seed_step_that_does_not_say_what_it_did_is_a_failure(tmp_path):
    out = _seed(tmp_path, line="ok")
    assert "RC=1" in out.stdout and "DEV_BRANCH_SEED_FAILED" in out.stderr


def test_the_shared_dev_data_is_never_seeded(tmp_path):
    out = _seed(tmp_path, line='{"seed": "ran"}', pre=("dev_branch_choose shared ''",))
    assert "RC=0" in out.stdout and not (tmp_path / "seed.calls").exists()


@pytest.mark.parametrize("new,said", [("1", True), ("0", False)])
def test_view_as_never_seeds_and_a_new_branch_says_how_to(tmp_path, new, said):
    out = _seed(tmp_path, line='{"seed": "ran"}', pre=("dev_branch_choose branch item_editor", f"DEV_BRANCH_WAS_NEW={new}"))
    assert "RC=0" in out.stdout and not (tmp_path / "seed.calls").exists()
    assert ("start one time without --as" in out.stdout) is said


def test_the_seed_step_runs_in_this_checkouts_running_backend(tmp_path):
    out = harness(tmp_path, "\n".join([f'dev_session_door "{DOOR}"', "_dev_own_backends() { echo cid7; echo cid8; }",
                                        'docker() { echo "DOCKER $*"; }', '_dev_branch_seed_tool "$SCRIPT_DIR/e"']))
    assert "DOCKER exec -i cid7 python -m ajna_cloud.dev_branch_seed --handler src.app:lambda_handler" in out.stdout


def test_a_start_seeds_after_the_backend_is_healthy():
    text = (ROOT / "dev_session.sh").read_text()
    start = text[text.index("\ndev_session_start() {"):text.index("\ndev_session_stop() {")]
    # After the refresher runs: a failed seed leaves a backend that keeps its session.
    assert start.index("dev_session_wait_healthy || return 1") < start.index("dev_session_spawn") \
        < start.index("dev_branch_seed_at_start || return 1")


# ── from the code review of this change ─────────────────────────────────────────────────────────

def test_a_control_byte_of_an_answer_never_reaches_the_terminal(tmp_path, relay):
    h = _hash()
    esc = "\x1b[31m"
    r = relay({APPLY: [[200, _applied(h, changes=[{"table": f"app_t0{esc}", "action": "create\x07", "reason": f"{esc}x"}],
                                      menu=f"stored{esc}",
                                      unchecked_types=[{"table": "app_t1", "columns": f"tags{esc}"}], help=f"read{esc} this")]]})
    blob = _blob()
    body = "\n".join([use_stub(r.port), _stored(tmp_path, blob), _tool(tmp_path, _files_line(h)),
                      'DEV_SESSION_SERVER_HASH=""', f'DEV_SESSION_AREA="{AREA}"', "_dev_backends() { :; }",
                      "_dev_own_backends() { :; }", 'dev_branch_sync; echo "RC=$?"'])
    # The stub sends real control bytes (ensure_ascii would escape them, and an escaped value is dropped).
    plan = r.dir / "plan.json"
    assert "\\u001b" in plan.read_text()
    out = harness(tmp_path, body)
    assert "\x1b" not in out.stdout + out.stderr and "\x07" not in out.stdout + out.stderr


def test_a_raw_control_byte_in_a_shown_value_is_cut(tmp_path):
    out = harness(tmp_path, "printf 'app_t0\\033[31m (qty)\\007\\n' | _dev_shown")
    assert out.stdout == "app_t031m (qty)"      # the ESC, the [ and the BEL are cut


def test_the_seeds_error_file_is_owner_only_and_its_lines_are_printable(tmp_path):
    tool = (f'_dev_branch_seed_tool() {{ ls -l "$1" | cut -c1-10 > "{tmp_path}/perms"; '
            'printf \'dev_branch_seed: SEED_FAILED: X\\033[2J\\n\' > "$1"; return 1; }')
    out = harness(tmp_path, "\n".join([f'dev_session_door "{DOOR}"', "umask 022", tool, 'dev_branch_seed || echo "RC=$?"']))
    assert "RC=1" in out.stdout and "SEED_FAILED: X" in out.stderr and "\x1b" not in out.stderr
    assert (tmp_path / "perms").read_text().strip() == "-rw-------"


def test_a_start_does_not_change_the_schema_under_another_checkouts_backend(tmp_path, relay):
    h = _hash()
    r = relay({APPLY: [[200, _applied(h)]]})
    others = ("_dev_backends() { echo mine1; echo other1; }", "_dev_own_backends() { echo mine1; }")
    _, out = _sync(tmp_path, r, _files_line(h), _hash(), extra=others)
    assert "RC=1" in out.stdout and "DEV_SCHEMA_OTHER_CHECKOUT" in out.stderr and r.requests() == []
    # db-setup is the explicit way; and with the same hash another checkout is no problem.
    _, forced = _sync(tmp_path, r, _files_line(h), _hash(), force="force", extra=others)
    assert "RC=0" in forced.stdout and len(r.requests(APPLY)) == 1, forced.stderr
    _, same = _sync(tmp_path, r, _files_line(h), h, extra=others)
    assert "RC=0" in same.stdout and len(r.requests(APPLY)) == 1


def test_an_apply_that_is_not_complete_waits_before_it_is_sent_again(tmp_path, relay):
    h = _hash()
    r = relay({APPLY: [[200, _applied("", complete=False)], [200, _applied(h)]]})
    _, out = _sync(tmp_path, r, _files_line(h), "", extra=('sleep() { echo "SLEPT $1"; }',))
    assert "RC=0" in out.stdout and out.stdout.count("SLEPT 0") == 1, out.stdout


def test_the_seed_of_a_start_runs_with_a_new_token(tmp_path, relay):
    new = _blob()
    r = relay({TOKEN: [[200, _answer(new)]]})
    out = harness(tmp_path, "\n".join([use_stub(r.port), _stored(tmp_path, _blob()), "_dev_backends() { echo cid1; }",
                                        '_platform_put() { echo "PUT $1 $2"; }',
                                        '_dev_branch_seed_tool() { echo SEED_RUNS >&2; : > "$1"; echo \'{"seed":"current"}\'; }',
                                        'dev_branch_seed_at_start; echo "RC=$?"']))
    assert "RC=0" in out.stdout and len(r.requests(TOKEN)) == 1, out.stderr
    assert out.stdout.index("PUT cid1 dev-session.json") < out.stdout.index("RC=0")
    # Under --as and --shared nothing is asked: the seed does not run there.
    for mode in ("shared ''", "branch item_editor"):
        r2 = relay({TOKEN: [[200, _answer(_blob())]]})
        out = harness(tmp_path, "\n".join([use_stub(r2.port), _stored(tmp_path, _blob()), f"dev_branch_choose {mode}",
                                            'dev_branch_seed_at_start; echo "RC=$?"']))
        assert "RC=0" in out.stdout and r2.requests() == []


def test_the_refresher_ends_on_a_branch_refusal_that_no_later_try_changes():
    text = (ROOT / "dev_session.sh").read_text()
    loop = text[text.index("\ndev_session_loop() {"):text.index("\ndev_session_spawn() {")]
    assert '_dev_in "$DEV_SESSION_REFUSAL" "$DEV_SESSION_CODES_NO_RETRY"' in loop
    lib = (ROOT / "dev_session_lib.sh").read_text()
    line = next(ln for ln in lib.splitlines() if ln.startswith("DEV_SESSION_CODES_NO_RETRY="))
    # The codes that a wait can change are not in it.
    assert "DROPPING" not in line and "UNAVAILABLE" not in line and "AREA_LIMIT" in line


# ── roles, reset, and what dev.sh routes ────────────────────────────────────────────────────────

def test_roles_lists_the_starter_roles_of_the_apps_own_capabilities_file(tmp_path):
    work = tmp_path / "repo"
    work.mkdir()
    (work / "capabilities.generated.json").write_text((ROOT / "capabilities.generated.json").read_text())
    out = harness(tmp_path, f'dev_session_door "{DOOR}"\ndev_branch_roles')
    assert out.returncode == 0, out.stderr
    assert "item_editor" in out.stdout and "member" in out.stdout
    assert "./dev.sh start --developer=<door> --as=item_editor" in out.stdout   # no committed door (#136)


def test_roles_reads_every_role_of_a_larger_file(tmp_path):
    work = tmp_path / "repo"
    work.mkdir()
    doc = {"capabilities": [{"name": "app.items.write", "label": "x", "tables": ["app_items"]}],
           "starter_roles": [{"base": "member", "capabilities": ["app.items.write"], "name": "picker"},
                             {"base": "admin", "capabilities": [], "name": "plant_lead"}], "version": 1}
    (work / "capabilities.generated.json").write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n")
    out = harness(tmp_path, f'dev_session_door "{DOOR}"\ndev_branch_roles')
    rows = [ln.split() for ln in out.stdout.splitlines() if ln.startswith("  ") and "--as=" not in ln]
    assert ["picker", "member"] in rows and ["plant_lead", "admin"] in rows, out.stdout
    assert "app.items.write" not in " ".join(sum(rows, []))


@pytest.mark.parametrize("content,code", [(None, "DEV_ROLES_FILE_MISSING"), ("{}", "DEV_ROLES_NONE"),
                                          ('{"starter_roles": []}', "DEV_ROLES_NONE")])
def test_roles_with_no_file_or_no_role_says_so(tmp_path, content, code):
    work = tmp_path / "repo"
    work.mkdir()
    if content is not None:
        (work / "capabilities.generated.json").write_text(content)
    out = harness(tmp_path, f'dev_session_door "{DOOR}"\ndev_branch_roles || echo "RC=$?"')
    assert "RC=1" in out.stdout and code in out.stderr


RESET = f"{RELAY}/reset"


def _reset(tmp_path, r, *, pre=(), line=None, new_hash=None, args="--yes", stdin=""):
    """./dev.sh reset-db in a running developer session: the stub relay, a backend that takes the
    session, the files tool and the seed tool as shell functions."""
    blob = _blob()
    (tmp_path / "seed.out").write_text('{"seed":"ran","version":1}\n')
    (tmp_path / "stdin").write_text(stdin)
    body = "\n".join([use_stub(r.port), _stored(tmp_path, blob), _tool(tmp_path, line or _files_line(new_hash or _hash())),
                      "DEV_SESSION_RETRY_S=0", "_dev_backends() { echo cid1; }",
                      f'_platform_put() {{ echo "PUT $1 $2" >> "{tmp_path}/puts"; }}',
                      f'_dev_branch_seed_tool() {{ echo CALLED >> "{tmp_path}/seed.calls"; : > "$1"; cat "{tmp_path}/seed.out"; }}',
                      *pre, f'rc=0; dev_branch_reset {args} < "{tmp_path}/stdin" || rc=$?; echo "RC=$rc"',
                      'echo "BLOB=$(cat "$DEV_SESSION_BLOB_FILE" 2>/dev/null || true)"'])
    return blob, harness(tmp_path, body)


def _done(complete=True):
    return [200, {"area": AREA, "complete": complete}]


def test_reset_empties_the_branch_then_runs_the_start_steps_again(tmp_path, relay):
    h, first, new = _hash(), _blob(), _blob()
    r = relay({RESET: [_done(False), _done()],
               TOKEN: [[200, _answer(first, schema_hash=_hash())], [200, _answer(new, schema_hash="")]],
               APPLY: [[200, _applied(h, changes=[{"table": "app_t0", "action": "create"}])]]})
    blob, out = _reset(tmp_path, r, new_hash=h)
    assert "RC=0" in out.stdout, out.stderr
    # A token first (the branch's name comes from the cockpit only), the reset until it is
    # complete, then the start's own steps: token, schema.
    assert [q["path"] for q in r.requests()] == [TOKEN, RESET, RESET, TOKEN, APPLY]
    # The reset is signed, has the blob only, and does not rotate it; each token call does.
    assert _bodies(r, RESET) == [{"blob": first}, {"blob": first}]
    assert "x-ajna-dev-sig" in r.requests(RESET)[0]["headers"]
    assert _bodies(r, TOKEN) == [{"blob": blob, "mode": "branch"}, {"blob": first, "mode": "branch"}]
    assert f"BLOB={new}" in out.stdout
    assert "app_t0: create" in out.stdout and "is empty" in out.stdout and "seed rows now" in out.stdout
    # The running backend gets each new token (the one before the question, the one after the
    # reset), and the seed runs one time.
    assert (tmp_path / "puts").read_text().count("PUT cid1 dev-session.json") == 2
    assert (tmp_path / "seed.calls").read_text().count("CALLED") == 1


@pytest.mark.parametrize("typed", ["y\n", "Y\n", "yes\n"])
def test_reset_asks_first_and_goes_on_with_a_yes(tmp_path, relay, typed):
    h = _hash()
    r = relay({RESET: [_done()], TOKEN: [[200, _answer(_blob())]], APPLY: [[200, _applied(h)]]})
    _, out = _reset(tmp_path, r, new_hash=h, args="", stdin=typed)
    assert "RC=0" in out.stdout, out.stderr
    assert f"Delete all data in your branch {AREA} of acme? [y/N]" in out.stdout + out.stderr
    assert len(r.requests(RESET)) == 1


@pytest.mark.parametrize("typed", ["", "\n", "n\n", "no\n", "yy\n", " y\n", "maybe\n"])
def test_reset_changes_nothing_without_a_yes(tmp_path, relay, typed):
    """The default is No: an empty line, the end of the input (a script) and every other word."""
    r = relay({RESET: [_done()], TOKEN: [[200, _answer(_blob())]]})
    _, out = _reset(tmp_path, r, args="", stdin=typed)
    assert "RC=1" in out.stdout and "DEV_RESET_NOT_CONFIRMED" in out.stderr and "--yes" in out.stderr
    assert r.requests(RESET) == [] and not (tmp_path / "seed.calls").exists()


def test_reset_takes_only_the_yes_flag(tmp_path, relay):
    r = relay({RESET: [_done()], TOKEN: [[200, _answer(_blob())]]})
    _, out = _reset(tmp_path, r, args="--force")
    assert "RC=1" in out.stdout and "only --yes" in out.stderr and r.requests() == []


def test_reset_is_for_your_own_branch_only(tmp_path, relay):
    r = relay({RESET: [_done()]})
    _, out = _reset(tmp_path, r, pre=("dev_branch_choose shared ''", "dev_branch_store"))
    assert "RC=1" in out.stdout and "DEV_RESET_BRANCH_ONLY" in out.stderr and "your own branch only" in out.stderr
    assert r.requests() == []


def test_reset_with_no_branch_yet_says_so_and_ends_well(tmp_path, relay):
    r = relay({RESET: [[404, {"code": "dev_branch_unknown", "error": "x"}]], TOKEN: [[200, _answer(_blob())]]})
    _, out = _reset(tmp_path, r)
    assert "RC=0" in out.stdout and "no branch yet" in out.stdout
    assert [q["path"] for q in r.requests()] == [TOKEN, RESET]


@pytest.mark.parametrize("code,status", [("dev_apply_in_progress", 409), ("dev_rate_limited", 429)])
def test_a_reset_refusal_that_can_pass_is_tried_again(tmp_path, relay, code, status):
    h = _hash()
    r = relay({RESET: [[status, {"code": code, "error": "x", "retry_after": 1}], _done()],
               TOKEN: [[200, _answer(_blob())]], APPLY: [[200, _applied(h)]]})
    _, out = _reset(tmp_path, r, new_hash=h)
    assert "RC=0" in out.stdout and len(r.requests(RESET)) == 2, out.stderr


@pytest.mark.parametrize("code,status,words", [("DEV_AREA_DROPPED", 409, "opens a new one"),
                                               ("DEV_AREA_DROPPING", 409, "being removed"),
                                               ("dev_branch_unavailable", 503, "Tell the platform operator"),
                                               ("dev_request_malformed", 400, "newer than the deployed dev app"),
                                               ("session_expired", 401, "sign in")])
def test_a_final_reset_refusal_stops_with_its_line(tmp_path, relay, code, status, words):
    r = relay({RESET: [[status, {"code": code, "error": "x"}]], TOKEN: [[200, _answer(_blob())]]})
    _, out = _reset(tmp_path, r)
    assert "RC=1" in out.stdout and f"({code})" in out.stderr and words in out.stderr, out.stderr
    assert [q["path"] for q in r.requests()] == [TOKEN, RESET]
    assert not (tmp_path / "seed.calls").exists() and not (tmp_path / "tool.calls").exists()


def test_a_reset_that_never_completes_stops_with_a_named_error(tmp_path, relay):
    r = relay({RESET: [_done(False)], TOKEN: [[200, _answer(_blob())]]})
    _, out = _reset(tmp_path, r, pre=("DEV_BRANCH_APPLY_TRIES=3",))
    assert "RC=1" in out.stdout and "DEV_RESET_NOT_COMPLETE" in out.stderr and len(r.requests(RESET)) == 3
    assert len(r.requests(TOKEN)) == 1


@pytest.mark.parametrize("answer", [{"area": "acme__dev_ffffffff", "complete": True}, {"area": AREA}, {"complete": True}])
def test_a_reset_answer_that_is_not_for_this_branch_is_refused(tmp_path, relay, answer):
    r = relay({RESET: [[200, answer]], TOKEN: [[200, _answer(_blob())]]})
    _, out = _reset(tmp_path, r)
    assert "RC=1" in out.stdout and "DEV_ANSWER_MALFORMED" in out.stderr
    assert len(r.requests(TOKEN)) == 1 and not (tmp_path / "tool.calls").exists()


def test_a_reset_under_view_as_does_not_seed_and_says_how_to(tmp_path, relay):
    h = _hash()
    r = relay({RESET: [_done()],
               TOKEN: [[200, _answer(_blob(), as_role="item_editor")]], APPLY: [[200, _applied(h)]]})
    _, out = _reset(tmp_path, r, new_hash=h, pre=("dev_branch_choose branch item_editor", "dev_branch_store"))
    assert "RC=0" in out.stdout, out.stderr
    assert not (tmp_path / "seed.calls").exists() and "start one time without --as" in out.stdout


# ── doctor --developer: the SDK in the backend image has the branch tools ───────────────────────

def _doctor(tmp_path, docker: str):
    return harness(tmp_path, "\n".join([
        'DX_DOCTOR_FAILS=0', docker, 'dev_branch_doctor; echo "FAILS=$DX_DOCTOR_FAILS"']))


def test_doctor_imports_both_sdk_modules_in_this_checkouts_backend_image(tmp_path):
    out = _doctor(tmp_path, f'docker() {{ echo "DOCKER $*" >> "{tmp_path}/docker.calls"; }}')
    assert "FAILS=0" in out.stdout and " ok " in out.stdout and "branch" in out.stdout, out.stderr
    inspect, run = (tmp_path / "docker.calls").read_text().splitlines()
    image = inspect.split()[-1]
    assert inspect.startswith("DOCKER image inspect ") and image.startswith("acme-dev-") and image.endswith("-backend")
    assert run == (f"DOCKER run --rm --network none --entrypoint python {image} -c "
                   "import ajna_cloud.dev_branch_files, ajna_cloud.dev_branch_seed")


def test_doctor_fails_by_name_when_the_image_has_an_older_sdk(tmp_path):
    out = _doctor(tmp_path, 'docker() { [ "$1" = image ] && return 0; echo "No module named ajna_cloud.dev_branch_files" >&2; return 1; }')
    assert "FAILS=1" in out.stdout and "FAIL" in out.stdout and "BASE_IMAGE" in out.stdout
    assert "./dev.sh build backend" in out.stdout and "--shared" in out.stdout


def test_doctor_only_warns_when_the_image_is_not_built_yet(tmp_path):
    out = _doctor(tmp_path, f'docker() {{ echo "DOCKER $*" >> "{tmp_path}/docker.calls"; return 1; }}')
    assert "FAILS=0" in out.stdout and "WARN" in out.stdout and "not built yet" in out.stdout
    assert (tmp_path / "docker.calls").read_text().count("DOCKER") == 1       # no run of a missing image


def test_dx_doctor_runs_the_branch_check_in_developer_mode_only():
    text = (ROOT / "dev_dx.sh").read_text()
    doctor = text[text.index("\ndx_doctor() {"):]
    assert 'if [ "$mode" = developer ]; then dev_branch_doctor; fi' in doctor


def _dev_sh_function(name: str) -> str:
    text = (ROOT / "dev.sh").read_text()
    start = text.index(f"\n{name}() {{")
    return text[start:text.index("\n}\n", start)]


def test_dev_sh_routes_the_flags_and_commands_of_the_branch():
    start = _dev_sh_function("cmd_start")
    assert "--shared)" in start and "--as=*)" in start
    assert "DEV_FLAG_NEEDS_DEVELOPER" in start
    assert 'dev_session_start "$developer" "$svc" "$mode" "$as_role"' in start
    assert "dev_branch_db_setup" in _dev_sh_function("cmd_db_setup")
    assert "dev_branch_reset" in _dev_sh_function("cmd_reset_db")
    text = (ROOT / "dev.sh").read_text()
    assert "  roles)" in text and "cmd_roles" in text
    for line in ("--shared", "--as=<role>", "roles  "):
        assert line in text[text.index("Usage"):], line


def test_a_restart_keeps_the_mode_of_the_running_session():
    restart = _dev_sh_function("cmd_restart")
    assert "dev_branch_restart_flags" in restart


def test_the_restart_flags_are_the_stored_mode(tmp_path):
    out = harness(tmp_path, "\n".join([f'dev_session_door "{DOOR}"', 'mkdir -p "$DEV_SESSION_DIR"',
                                       "dev_branch_choose shared ''", "dev_branch_store", 'echo "FLAGS=[$(dev_branch_restart_flags)]"',
                                       "dev_branch_choose branch item_editor", "dev_branch_store",
                                       'echo "FLAGS=[$(dev_branch_restart_flags)]"',
                                       "dev_branch_choose branch ''", "dev_branch_store", 'echo "FLAGS=[$(dev_branch_restart_flags)]"']))
    assert out.stdout.count("FLAGS=") == 3, out.stderr
    assert "FLAGS=[--shared]" in out.stdout and "FLAGS=[--as=item_editor]" in out.stdout and "FLAGS=[]" in out.stdout


def test_start_syncs_the_schema_after_the_overlay_and_before_the_backend():
    text = (ROOT / "dev_session.sh").read_text()
    start = text[text.index("\ndev_session_start() {"):text.index("\ndev_session_stop() {")]
    order = [start.index(s) for s in ("dev_branch_choose", "dev_session_key", "dev_branch_same_as_running",
                                      "dev_session_obtain", "dev_branch_store", "dev_session_write_overlay",
                                      "dev_branch_sync", "up -d --build --force-recreate --no-deps backend")]
    assert order == sorted(order), order


def test_the_branch_names_are_in_the_contract_block_only():
    from tests.dev_session_support import SESSION_LIB, SESSION_SH
    head, rest = SESSION_LIB.read_text().split("# <<< the relay contract <<<", 1)
    rest += SESSION_SH.read_text() + BRANCH_SH.read_text()
    for literal in ("schema/apply", '"mode"', '"as_role"', '"area"', '"schema_hash"', '"schemas"', "swap_again",
                    "unchecked_types", "__dev_", "DEV_AREA_LIMIT", "dev_schema_invalid", "dev_apply_in_progress",
                    "ajna_cloud.dev_branch_files", "1048576", "ajna_cloud.dev_branch_seed", "src.app:lambda_handler",
                    "RELAY_PREFIX/reset", "dev_branch_unknown", "DEV_AREA_DROPPED"):
        assert literal.strip('"') in head and literal not in rest, literal


def test_the_new_file_is_a_parity_file_and_sigpipe_guarded():
    from tests.test_no_sigpipe_checks import SCRIPTS
    from tests.test_template_parity import tp
    assert "dev_branch.sh" in tp.PARITY_FILES and "dev_branch.sh" in SCRIPTS
