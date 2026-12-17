"""dev.sh's developer mode (dev_session.sh): the app's backend and UI run here against cloud dev,
through the deployed dev app's relay, with no AWS access and no kit (design v3.1, spec 3.4 and 6).

Pinned here:
  1. the machine key is one P-256 key, 0600 in a 0700 folder, and never leaves this machine;
  2. each relay request has the exact canonical string of spec 3.4 and a DER signature that
     openssl verifies under the machine's public key;
  3. the sealed blob and the private key never reach a container, a process argument or a log:
     the session goes into the backend on docker exec stdin (a tmpfs), without the blob;
  4. the mode refuses any bind address but 127.0.0.1, and refuses --platform and --local.
The real functions run in bash against a local stub of the relay. Keys and tokens are made per run.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import time
from pathlib import Path

import pytest

from tests.test_dev_app_name import _fresh_checkout
from tests.dev_session_support import (ALPINE_IMAGE, BASH, DOOR, DOOR_HOST, OPENSSL, RELAY, ROOT, SESSION_LIB, SESSION_SH, Relay, canonical,
                                       fingerprint, harness, key_file, public_pem, session_text, use_stub, verifies)

pytestmark = [pytest.mark.no_sdk,
              pytest.mark.skipif(not BASH or not OPENSSL or not shutil.which("curl"),
                                 reason="needs bash, openssl and curl")]

DEV_SH = ROOT / "dev.sh"
VECTORS = ROOT / "tests" / "vectors" / "dev_session_signed_request.json"
HEX64 = re.compile(r"[0-9a-f]{64}")
#: The cockpit of the dev cell, as the relay names it: inside the door's zone, path kept.
COCKPIT_URL = "https://cockpit.example.test/api"


def _blob() -> str:
    return f"v1.k1.{secrets.token_urlsafe(12)}.{secrets.token_urlsafe(48)}"


def _answer(blob: str, **over) -> dict:
    now = int(time.time())
    return {"token": secrets.token_urlsafe(32), "expires_at": now + 300, "scope": "app:devs:acme",
            "role_name": "developer", "capabilities": ["app.items.read", "app.items.write"],
            "auth_time": now, "sub": secrets.token_hex(8), "email": "dev@example.test", "tenant": "devs",
            "session_exp": now + 3600, "blob": blob, "data_api_url": "https://ibexapi.example.test",
            "cell_id": "ibex:dev:ap-south-1", "cockpit_api_url": COCKPIT_URL, **over}


@pytest.fixture
def relay(tmp_path):
    made = []

    def start(plan: dict) -> Relay:
        made.append(Relay(tmp_path, plan))
        return made[-1]
    yield start
    for r in made:
        r.close()


def _dev_function(name: str) -> str:
    match = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", DEV_SH.read_text(), re.M | re.S)
    assert match, name
    return match.group(0)


# ── 1. the machine key ─────────────────────────────────────────────────────────────────────────

def test_the_machine_key_is_made_owner_only_in_an_owner_only_folder(tmp_path):
    out = harness(tmp_path, 'dev_session_key; echo "FP=$DEV_SESSION_FP"')
    assert out.returncode == 0, out.stderr
    key = key_file(tmp_path)
    assert stat.S_IMODE(key.stat().st_mode) == 0o600
    assert stat.S_IMODE(key.parent.stat().st_mode) == 0o700
    assert "BEGIN EC PRIVATE KEY" in key.read_text()
    assert "prime256v1" in subprocess.run([OPENSSL, "ec", "-in", str(key), "-noout", "-text"],
                                          capture_output=True, text=True).stdout
    # The fingerprint: hex SHA-256 of the DER SubjectPublicKeyInfo, computed here without the script.
    assert f"FP={fingerprint(key)}" in out.stdout
    assert "PRIVATE KEY" not in out.stdout + out.stderr


def test_the_same_key_is_used_on_the_next_start(tmp_path):
    first = harness(tmp_path, 'dev_session_key; echo "FP=$DEV_SESSION_FP"')
    text = key_file(tmp_path).read_text()
    second = harness(tmp_path, 'dev_session_key; echo "FP=$DEV_SESSION_FP"')
    assert HEX64.search(first.stdout)
    assert first.stdout.splitlines()[-1] == second.stdout.splitlines()[-1]
    assert key_file(tmp_path).read_text() == text


@pytest.mark.parametrize("target,mode", [("file", 0o644), ("file", 0o640), ("dir", 0o755)])
def test_a_key_another_user_can_read_is_refused(tmp_path, target, mode):
    harness(tmp_path, "dev_session_key")
    key = key_file(tmp_path)
    (key if target == "file" else key.parent).chmod(mode)
    out = harness(tmp_path, "dev_session_key && echo USED")
    assert "USED" not in out.stdout and "DEV_KEY_NOT_OWNER_ONLY" in out.stderr


def test_a_file_that_is_not_a_p256_key_is_refused(tmp_path):
    key = key_file(tmp_path)
    key.parent.mkdir(parents=True, mode=0o700)
    key.write_text("not a key\n")
    key.chmod(0o600)
    out = harness(tmp_path, "dev_session_key && echo USED")
    assert "USED" not in out.stdout and "DEV_KEY_UNREADABLE" in out.stderr


# ── 2. the canonical string and the signature (spec 3.4) ───────────────────────────────────────

def test_the_canonical_string_is_exactly_the_spec_form_with_no_trailing_newline(tmp_path):
    fp, nonce, body = "ab" * 32, "cd" * 16, b'{"blob":"x"}'
    out = harness(tmp_path, f"dev_session_canonical POST {DOOR_HOST} {RELAY}/token 1765400000 {nonce} {fp} "
                            f'{hashlib.sha256(body).hexdigest()} > "{tmp_path}/canonical.bin"')
    want = canonical("POST", DOOR_HOST, f"{RELAY}/token", "1765400000", nonce, fp, body)
    assert out.returncode == 0 and (tmp_path / "canonical.bin").read_bytes() == want, out.stderr
    assert want.split(b"\n")[0] == b"AJNA-DEV-REQ-V1" and not want.endswith(b"\n") and want.count(b"\n") == 7


def test_a_signature_from_the_script_verifies_with_openssl_under_the_public_key(tmp_path):
    body = json.dumps({"blob": _blob()})
    out = harness(tmp_path, "\n".join([
        f'dev_session_door "{DOOR}"', "dev_session_key",
        f"dev_session_sign {RELAY}/token '{body}'",
        'echo "TS=$DEV_SIG_TS NONCE=$DEV_SIG_NONCE SIG=$DEV_SIG_B64"']))
    assert out.returncode == 0, out.stderr
    ts, nonce, sig = re.search(r"TS=(\d+) NONCE=([0-9a-f]{32}) SIG=(\S+)", out.stdout).groups()
    assert abs(int(ts) - time.time()) < 30
    key = key_file(tmp_path)
    message = canonical("POST", DOOR_HOST, f"{RELAY}/token", ts, nonce, fingerprint(key), body.encode())
    assert verifies(public_pem(key), message, base64.b64decode(sig, validate=True), tmp_path / "v")
    # One changed byte of the body: the same signature no longer verifies.
    tampered = canonical("POST", DOOR_HOST, f"{RELAY}/token", ts, nonce, fingerprint(key), body.encode() + b" ")
    assert not verifies(public_pem(key), tampered, base64.b64decode(sig), tmp_path / "v2")


def test_each_signature_has_a_new_nonce(tmp_path):
    out = harness(tmp_path, "\n".join([
        f'dev_session_door "{DOOR}"', "dev_session_key",
        f"dev_session_sign {RELAY}/token x; echo $DEV_SIG_NONCE", f"dev_session_sign {RELAY}/token x; echo $DEV_SIG_NONCE"]))
    a, b = out.stdout.split()[-2:]
    assert a != b and len(a) == len(b) == 32


def test_the_shared_vectors_verify_and_match_the_scripts_canonical_string(tmp_path):
    """tests/vectors/dev_session_signed_request.json is the one vector file the cockpit and the SDK
    reuse: every vector's canonical string is what the script builds, and openssl gives the
    recorded verdict for its signature."""
    data = json.loads(VECTORS.read_text())
    assert data["format"] == "AJNA-DEV-REQ-V1" and len(data["vectors"]) >= 4
    assert {v["valid"] for v in data["vectors"]} == {True, False}
    for i, v in enumerate(data["vectors"]):
        body = base64.b64decode(v["body_b64"])
        want = canonical(v["method"], v["host"], v["path"], v["ts"], v["nonce"], v["fp"], body)
        assert v["canonical"].encode() == want, v["name"]
        harness(tmp_path, f"dev_session_canonical {v['method']} {v['host']} {v['path']} {v['ts']} "
                          f'{v["nonce"]} {v["fp"]} {v["body_sha256"]} > "{tmp_path}/canonical.{i}.bin"')
        assert (tmp_path / f"canonical.{i}.bin").read_bytes() == want, v["name"]
        signed = (v.get("signed_canonical") or v["canonical"]).encode()
        ok = verifies(data["public_key_pem"], want, base64.b64decode(v["sig_b64"]), tmp_path / f"vec{i}")
        assert ok is v["valid"], v["name"]
        if not v["valid"]:   # the signature is a real one, of the text the vector names
            assert verifies(data["public_key_pem"], signed, base64.b64decode(v["sig_b64"]), tmp_path / f"neg{i}")
    assert "PRIVATE KEY" not in VECTORS.read_text()


# ── the request on the wire ────────────────────────────────────────────────────────────────────

def test_a_relay_request_carries_the_four_headers_and_never_shows_the_blob_or_key_in_an_argument(tmp_path, relay):
    blob, new_blob = _blob(), _blob()
    r = relay({f"{RELAY}/token": [[200, _answer(new_blob)]]})
    argv = tmp_path / "argv.log"
    out = harness(tmp_path, "\n".join([
        use_stub(r.port),
        f'curl() {{ echo "curl $*" >> "{argv}"; command curl "$@"; }}',
        f'openssl() {{ echo "openssl $*" >> "{argv}"; command openssl "$@"; }}',
        f"_dev_blob_write '{blob}'",
        'dev_session_token; echo "RC=$? STATUS=$DEV_HTTP_STATUS"']))
    assert "RC=0 STATUS=200" in out.stdout, out.stderr
    (req,) = r.requests(f"{RELAY}/token")
    assert json.loads(req["body"]) == {"blob": blob}
    key = key_file(tmp_path)
    h = req["headers"]
    assert h["x-ajna-dev-key"] == fingerprint(key)
    message = canonical("POST", DOOR_HOST, f"{RELAY}/token", h["x-ajna-dev-ts"], h["x-ajna-dev-nonce"],
                        h["x-ajna-dev-key"], req["body"].encode())
    assert verifies(public_pem(key), message, base64.b64decode(h["x-ajna-dev-sig"], validate=True), tmp_path / "v")
    args = argv.read_text()
    private = "".join(key.read_text().splitlines()[1:-1])
    for secret in (blob, new_blob, private[:40]):
        assert secret not in args and secret not in out.stdout + out.stderr
    assert "--data-binary @-" in args


# ── 3. pairing ─────────────────────────────────────────────────────────────────────────────────

def _pair_plan(answer: dict, pairing: str, states=("started", "started"), consent: str | None = None) -> dict:
    return {
        f"{RELAY}/pair/start": [[200, {"pairing_id": pairing, "match": "123-456", "expires_in": 300,
                                       "consent_url": consent or f"{DOOR}{RELAY}/pair/consent?p={pairing}"}]],
        f"{RELAY}/pair/status": [[200, {"state": s}] for s in states] + [[200, answer]],
    }


def test_pairing_shows_the_match_number_opens_the_consent_page_and_polls_with_signed_requests(tmp_path, relay):
    blob, pairing = _blob(), secrets.token_urlsafe(32)
    answer = _answer(blob)
    r = relay(_pair_plan(answer, pairing))
    out = harness(tmp_path, "\n".join([
        use_stub(r.port), "DEV_SESSION_POLL_S=0",
        '_dev_open() { echo "OPENED $1"; }',
        "dev_session_pair", 'echo "ANSWER=$DEV_SESSION_ANSWER"', 'echo "EXP=$DEV_SESSION_EXP"']))
    assert out.returncode == 0, out.stderr
    assert "123-456" in out.stdout
    assert f"OPENED {DOOR}{RELAY}/pair/consent?p={pairing}" in out.stdout
    start = json.loads(r.requests(f"{RELAY}/pair/start")[0]["body"])
    key = key_file(tmp_path)
    assert start["public_key_pem"] == public_pem(key)
    assert re.fullmatch(r"[A-Za-z0-9._/-]{1,64}", start["label"])
    polls = r.requests(f"{RELAY}/pair/status")
    assert len(polls) == 3 and all(json.loads(p["body"]) == {"pairing_id": pairing} for p in polls)
    assert len({p["headers"]["x-ajna-dev-nonce"] for p in polls}) == 3
    for p in polls:
        h = p["headers"]
        message = canonical("POST", DOOR_HOST, f"{RELAY}/pair/status", h["x-ajna-dev-ts"], h["x-ajna-dev-nonce"],
                            h["x-ajna-dev-key"], p["body"].encode())
        assert verifies(public_pem(key), message, base64.b64decode(h["x-ajna-dev-sig"]), tmp_path / "v")
    # The blob: beside the key, 0600, and nowhere in the output or the answer kept for the container.
    stored = key.parent / "acme.devs.blob"
    assert stored.read_text() == blob and stat.S_IMODE(stored.stat().st_mode) == 0o600
    assert blob not in out.stdout + out.stderr
    kept = json.loads(out.stdout.split("ANSWER=", 1)[1].splitlines()[0])
    assert kept == {k: v for k, v in answer.items() if k != "blob"}
    assert f"EXP={answer['session_exp']}" in out.stdout
    assert not list(key.parent.glob("*.part*"))


@pytest.mark.parametrize("consent", ["https://evil.example.test/api/v1/dev/relay/pair/consent?p=x",
                                     f"http://{DOOR_HOST}{RELAY}/pair/consent?p=x",
                                     f"{DOOR}{RELAY}/pair/consent?p=x y", f"{DOOR}/other?p=x",
                                     f"{DOOR}{RELAY}/pair/consent?q=x", f"{DOOR}{RELAY}/pair/consent?p=",
                                     f"{DOOR}{RELAY}/pair/consent?p=x&next=https://evil.example.test"])
def test_a_consent_url_that_is_not_the_doors_consent_page_is_never_opened(tmp_path, relay, consent):
    r = relay(_pair_plan(_answer(_blob()), "p" * 32, consent=consent))
    out = harness(tmp_path, "\n".join([use_stub(r.port), "DEV_SESSION_POLL_S=0", '_dev_open() { echo "OPENED $1"; }',
                                       "dev_session_pair && echo PAIRED"]))
    assert "OPENED" not in out.stdout and "PAIRED" not in out.stdout
    assert "DEV_CONSENT_URL_REFUSED" in out.stderr and not r.requests(f"{RELAY}/pair/status")


def test_pairing_ends_after_its_time_without_an_answer(tmp_path, relay):
    r = relay({f"{RELAY}/pair/start": _pair_plan({}, "p" * 32)[f"{RELAY}/pair/start"],
               f"{RELAY}/pair/status": [[200, {"state": "started"}]]})
    out = harness(tmp_path, "\n".join([use_stub(r.port), "DEV_SESSION_POLL_S=1", "DEV_SESSION_PAIR_WAIT_S=2",
                                       "_dev_open() { :; }", "dev_session_pair && echo PAIRED"]))
    assert "PAIRED" not in out.stdout and "DEV_PAIRING_TIMED_OUT" in out.stderr


# ── the three named refusals: one clear line each ──────────────────────────────────────────────

REFUSALS = [("grant_replayed", 401, "was used from another place"),
            ("session_expired", 401, "has ended"),
            ("machine_not_approved", 403, "was removed"),
            ("not_a_developer", 403, "is not a developer of acme")]


@pytest.mark.parametrize("code,status,words", REFUSALS)
def test_a_named_refusal_gives_one_clear_line_and_removes_the_blob(tmp_path, relay, code, status, words):
    blob = _blob()
    r = relay({f"{RELAY}/token": [[status, {"code": code, "error": "refused"}]]})
    out = harness(tmp_path, "\n".join([
        use_stub(r.port), f"_dev_blob_write '{blob}'",
        'dev_session_token || echo "RC=$? CODE=$DEV_SESSION_REFUSAL"', "_dev_refusal_line \"$DEV_SESSION_REFUSAL\""]))
    assert f"RC=2 CODE={code}" in out.stdout, out.stderr
    lines = [line for line in out.stdout.splitlines() if code in line and "RC=" not in line]
    assert len(lines) == 1 and words in lines[0] and "./dev.sh start --developer=" + DOOR in lines[0]
    assert blob not in out.stdout + out.stderr


_LIVE_LOOP = ('sleep 30 & loop=$!; mkdir -p "$DEV_SESSION_LOOP_LOCK"; '
              'echo "$loop|$(_dev_proc_start "$loop")" > "$DEV_SESSION_LOOP_LOCK/pid"')


def test_a_start_with_a_stored_session_and_no_live_refresher_ends_it_and_pairs(tmp_path, relay):
    """A copied key folder (key and blob side by side) gives nothing without the developer's sign-in."""
    old, new_blob = _blob(), _blob()
    r = relay({**_pair_plan(_answer(new_blob), "p" * 32, states=()), f"{RELAY}/revoke": [[200, {}]],
               f"{RELAY}/token": [[200, _answer(_blob())]]})
    out = harness(tmp_path, "\n".join([use_stub(r.port), "DEV_SESSION_POLL_S=0", '_dev_open() { echo OPENED; }',
                                       f"_dev_blob_write '{old}'", "dev_session_obtain && echo OBTAINED"]))
    assert "OBTAINED" in out.stdout and "OPENED" in out.stdout, out.stderr
    assert not r.requests(f"{RELAY}/token"), "a stored session is never used without a live refresher"
    (revoked,) = r.requests(f"{RELAY}/revoke")
    assert json.loads(revoked["body"]) == {"blob": old}
    paths = [q["path"] for q in r.requests()]
    assert paths.index(f"{RELAY}/revoke") < paths.index(f"{RELAY}/pair/start")
    assert (key_file(tmp_path).parent / "acme.devs.blob").read_text() == new_blob
    assert old not in out.stdout + out.stderr


def test_a_stored_session_is_discarded_and_paired_again_when_the_relay_does_not_confirm_its_end(tmp_path, relay):
    r = relay({**_pair_plan(_answer(_blob()), "p" * 32, states=()),
               f"{RELAY}/revoke": [[503, {"code": "dev_relay_unavailable", "error": "x"}]]})
    out = harness(tmp_path, "\n".join([use_stub(r.port), "DEV_SESSION_POLL_S=0", "_dev_open() { :; }",
                                       f"_dev_blob_write '{_blob()}'", "dev_session_obtain && echo OBTAINED"]))
    assert "OBTAINED" in out.stdout and r.requests(f"{RELAY}/pair/start"), out.stderr


def test_a_start_reuses_the_stored_session_only_while_this_hosts_refresher_holds_it(tmp_path, relay):
    """A container made again, or a second checkout in a session: no new sign-in."""
    old, new_blob = _blob(), _blob()
    r = relay({f"{RELAY}/token": [[200, _answer(new_blob)]]})
    out = harness(tmp_path, "\n".join([use_stub(r.port), f"_dev_blob_write '{old}'", _LIVE_LOOP,
                                       'dev_session_obtain && echo OBTAINED; kill "$loop"']))
    assert "OBTAINED" in out.stdout, out.stderr
    assert [q["path"] for q in r.requests()] == [f"{RELAY}/token"]
    assert (key_file(tmp_path).parent / "acme.devs.blob").read_text() == new_blob


def test_start_pairs_again_when_the_held_session_has_ended_but_stops_for_an_unapproved_machine(tmp_path, relay):
    new_blob = _blob()
    plan = _pair_plan(_answer(new_blob), "p" * 32, states=())
    r = relay({**plan, f"{RELAY}/token": [[401, {"code": "session_expired", "error": "x"}]]})
    body = [use_stub(r.port), "DEV_SESSION_POLL_S=0", "_dev_open() { :; }", f"_dev_blob_write '{_blob()}'", _LIVE_LOOP,
            'dev_session_obtain && echo OBTAINED; kill "$loop"']
    out = harness(tmp_path, "\n".join(body))
    assert "OBTAINED" in out.stdout, out.stderr
    assert (key_file(tmp_path).parent / "acme.devs.blob").read_text() == new_blob

    r2 = relay({f"{RELAY}/token": [[403, {"code": "machine_not_approved", "error": "x"}]]})
    body[0] = use_stub(r2.port)
    out = harness(tmp_path, "\n".join(body))
    assert "OBTAINED" not in out.stdout and "was removed" in out.stderr
    assert not r2.requests(f"{RELAY}/pair/start")


# ── 3. the refresher: stdin only, no blob in a container ───────────────────────────────────────

_DOCKER_STUB = ('docker() {{ local n; n=$(ls "{d}"/stdin.* 2>/dev/null | wc -l | tr -d " "); echo "ARGS $*" >> "{d}/docker.log";'
                ' case "$*" in "ps --filter"*) echo "cid1 acme-dev-0a0a0a0a"; echo "cid2 acme-dev-1b1b1b1b"; echo "cid3 acme"; echo "cid4 other-dev-0a0a0a0a" ;; "exec -i "*) cat > "{d}/stdin.$n" ;; esac; }}')


def test_the_refresher_pushes_each_token_on_stdin_only_and_stops_with_one_line_on_a_refusal(tmp_path, relay):
    blobs = [_blob() for _ in range(3)]
    answers = [_answer(blobs[1]), _answer(blobs[2])]
    r = relay({f"{RELAY}/token": [[200, answers[0]], [200, answers[1]],
                                  [401, {"code": "grant_replayed", "error": "x"}]]})
    out = harness(tmp_path, "\n".join([
        use_stub(r.port), "DEV_SESSION_REFRESH_S=0", f"_dev_blob_write '{blobs[0]}'",
        _DOCKER_STUB.format(d=tmp_path),
        f"DEV_SESSION_EXP={int(time.time()) + 3600}", "dev_session_loop; echo LOOP_ENDED"]))
    assert "LOOP_ENDED" in out.stdout, out.stderr
    assert [json.loads(q["body"])["blob"] for q in r.requests(f"{RELAY}/token")] == blobs   # rotated each tick
    log = (tmp_path / "docker.log").read_text()
    calls = [c for c in log.splitlines() if c.startswith("ARGS exec")]
    assert len(calls) == 4, log                                           # 2 tokens x 2 backend containers
    assert all(re.fullmatch(r"ARGS exec -i cid[12] sh -c umask 077 && cat > /run/ajna-kit/dev-session.json.part "
                            r"&& mv /run/ajna-kit/dev-session.json.part /run/ajna-kit/dev-session.json", c)
               for c in calls), calls
    assert f"label=ajna.dev-session=acme.devs.{fingerprint(key_file(tmp_path))[:16]} " in log
    pushed = [json.loads((tmp_path / f"stdin.{i}").read_text()) for i in range(4)]
    assert pushed == [{k: v for k, v in a.items() if k != "blob"} for a in answers for _ in (1, 2)]
    for secret in blobs + [a["token"] for a in answers]:
        assert secret not in log, "a value must never be a docker argument"
        assert secret not in out.stdout + out.stderr
    stops = [line for line in (out.stdout + out.stderr).splitlines() if "grant_replayed" in line]
    assert len(stops) == 1 and "was used from another place" in stops[0]
    assert not (key_file(tmp_path).parent / "acme.devs.blob").exists()


def test_the_refresher_stops_without_a_call_when_the_session_time_is_over(tmp_path, relay):
    r = relay({})
    out = harness(tmp_path, "\n".join([use_stub(r.port), "DEV_SESSION_REFRESH_S=0", f"_dev_blob_write '{_blob()}'",
                                       f"DEV_SESSION_EXP={int(time.time()) - 1}", "dev_session_loop; echo LOOP_ENDED"]))
    assert "LOOP_ENDED" in out.stdout and "has ended" in out.stdout + out.stderr and not r.requests()


def test_an_answer_whose_blob_cannot_be_taken_out_is_never_pushed(tmp_path, relay):
    bad = _answer(_blob())
    bad["blob"] = 'a"b'           # an escaped quote: the shell cannot cut it out safely, so it refuses
    r = relay({f"{RELAY}/token": [[200, bad]]})
    out = harness(tmp_path, "\n".join([use_stub(r.port), f"_dev_blob_write '{_blob()}'", _DOCKER_STUB.format(d=tmp_path),
                                       'dev_session_token && dev_session_deliver; echo "RC=$?"']))
    assert "RC=0" not in out.stdout and "DEV_ANSWER_MALFORMED" in out.stderr
    assert not (tmp_path / "docker.log").exists()


@pytest.mark.parametrize("field,value", [("data_api_url", "http://ibexapi.example.test"),
                                         ("data_api_url", "https://ibexapi.evil.test"), ("data_api_url", "https://example.test"),
                                         ("data_api_url", "https://203.0.113.7"), ("data_api_url", "https://xexample.test"), ("data_api_url", 'https://x"\n  y: z'),
                                         ("cockpit_api_url", "http://cockpit.example.test/api"),
                                         ("cockpit_api_url", "https://cockpit.evil.test/api"),
                                         ("cockpit_api_url", "https://cockpit.localtest.me"),
                                         ("cockpit_api_url", "https://example.test"), ("cockpit_api_url", "https://xexample.test"),
                                         ("cockpit_api_url", "https://u:p@cockpit.example.test/api"),
                                         ("cockpit_api_url", "https://cockpit.example.test/api?x=1"),
                                         ("cockpit_api_url", 'https://x"\n  y: z'), ("cockpit_api_url", ""),
                                         ("cell_id", "a b"), ("tenant", "a b"), ("session_exp", "soon"),
                                         ("tenant", "other"), ("scope", "app:other:acme"), ("scope", "app:devs:other"),
                                         ("scope", "org:devs"), ("scope", "platform"), ("expires_at", "soon"),
                                         ("grant", "g"), ("id_token", "t"), ("refresh_token", "r")])
def test_an_answer_with_a_bad_field_is_refused(tmp_path, relay, field, value):
    r = relay({f"{RELAY}/token": [[200, _answer(_blob(), **{field: value})]]})
    out = harness(tmp_path, "\n".join([use_stub(r.port), f"_dev_blob_write '{_blob()}'", 'dev_session_token || echo "RC=$?"']))
    assert "RC=3" in out.stdout and re.search(
        r"DEV_ANSWER_MALFORMED|DEV_DATA_URL_REFUSED|DEV_COCKPIT_URL_REFUSED|DEV_ANSWER_NOT_FOR_THIS_DOOR", out.stderr)


def test_one_refresher_for_all_checkouts_and_a_dead_ones_lock_is_taken(tmp_path, relay):
    r = relay({f"{RELAY}/token": [[401, {"code": "session_expired", "error": "x"}]]})
    lock = key_file(tmp_path).parent / "acme.devs.loop.lock"
    body = [use_stub(r.port), f"_dev_blob_write '{_blob()}'", f"DEV_SESSION_EXP={int(time.time()) + 3600}",
            "DEV_SESSION_REFRESH_S=0"]
    alive = harness(tmp_path, "\n".join(body + [
        "sleep 30 & other=$!", f'mkdir -p "{lock}"; echo "$other|$(_dev_proc_start "$other")" > "{lock}/pid"',
        'dev_session_spawn; echo "SPAWN=$?"; kill "$other"']))
    assert "already runs" in alive.stdout and not r.requests()
    dead = harness(tmp_path, "\n".join(body + [
        f'mkdir -p "{lock}"; echo "999999|x" > "{lock}/pid"', "dev_session_spawn", 'wait; echo "WAITED"']))
    assert "WAITED" in dead.stdout, dead.stderr
    assert len(r.requests(f"{RELAY}/token")) == 1                 # the new loop ran (and ended: refused)
    assert not lock.exists() and not (tmp_path / "repo" / ".local" / "dev-session.pid").exists()
    assert "session_expired" in (tmp_path / "repo" / ".local" / "dev-session.log").read_text()


def test_stop_ends_the_refresher_revokes_the_grant_and_removes_the_blob(tmp_path, relay):
    blob = _blob()
    r = relay({f"{RELAY}/revoke": [[200, {}]]})
    out = harness(tmp_path, "\n".join([
        use_stub(r.port), f"_dev_blob_write '{blob}'", 'mkdir -p "$SCRIPT_DIR/.local"',
        f'printf "%s\\n" "{DOOR}" > "$DEV_SESSION_ACTIVE_FILE"',
        "sleep 1 & sleep 30 & loop=$!", 'echo "$loop" > "$DEV_SESSION_PID_FILE"',
        'mkdir -p "$DEV_SESSION_LOOP_LOCK"; echo "$loop|$(_dev_proc_start "$loop")" > "$DEV_SESSION_LOOP_LOCK/pid"',
        'dev_session_dc() { echo "DC $*"; return 1; }', "docker() { :; }",   # a failed down; no other backend runs
        "dev_session_stop", 'kill -0 "$loop" 2>/dev/null && echo ALIVE || echo GONE']))
    assert out.returncode == 0, out.stderr
    assert "DC down" in out.stdout and "GONE" in out.stdout
    (req,) = r.requests(f"{RELAY}/revoke")
    assert json.loads(req["body"]) == {"blob": blob} and "x-ajna-dev-sig" in req["headers"]
    d = key_file(tmp_path).parent
    assert not (d / "acme.devs.blob").exists() and not (d / "acme.devs.loop.lock").exists()
    assert key_file(tmp_path).exists(), "the machine key stays: it is the machine's identity"
    assert not (tmp_path / "repo" / ".local" / "dev-session.active").exists()
    assert blob not in out.stdout + out.stderr


def test_stop_keeps_the_shared_refresher_while_another_checkouts_backend_runs(tmp_path, relay):
    r = relay({f"{RELAY}/revoke": [[200, {}]]})
    out = harness(tmp_path, "\n".join([
        use_stub(r.port), f"_dev_blob_write '{_blob()}'", 'mkdir -p "$SCRIPT_DIR/.local"',
        f'printf "%s\\n" "{DOOR}" > "$DEV_SESSION_ACTIVE_FILE"', "sleep 30 & loop=$!",
        'mkdir -p "$DEV_SESSION_LOOP_LOCK"; echo "$loop|$(_dev_proc_start "$loop")" > "$DEV_SESSION_LOOP_LOCK/pid"',
        'dev_session_dc() { :; }', 'docker() { case "$*" in "ps --filter"*) echo "other-cid acme-dev-12345678" ;; esac; }',
        "dev_session_stop", 'kill -0 "$loop" 2>/dev/null && echo ALIVE || echo GONE; kill "$loop"']))
    assert "ALIVE" in out.stdout and not r.requests(f"{RELAY}/revoke")
    assert (key_file(tmp_path).parent / "acme.devs.blob").exists()


# ── 4. the refusals before anything starts ─────────────────────────────────────────────────────

@pytest.mark.parametrize("addr,ok", [(None, True), ("127.0.0.1", True), ("0.0.0.0", False), ("100.103.20.76", False),
                                     ("", False), ("localhost", False), ("::1", False), ("192.168.1.4", False)])
def test_the_mode_refuses_every_bind_address_but_loopback(tmp_path, addr, ok):
    out = harness(tmp_path, "dev_session_bind_check && echo BOUND", env={} if addr is None else {"AJNA_BIND_ADDR": addr})
    assert ("BOUND" in out.stdout) is ok
    if not ok:
        assert "DEV_BIND_ADDR_REFUSED" in out.stderr and not key_file(tmp_path).exists()


@pytest.mark.parametrize("door", ["http://devs.acme.example.test", "https://devs.acme.example.test/x",
                                  "https://DEVS.acme.example.test", "https://devs.acme.example.test:8443",
                                  "devs.acme.example.test", "https://localhost", "https://-x.example.test", "",
                                  "https://devs.acme.test", "https://devs.acme",
                                  "https://devs.other.example.test", "https://devs.acme.evil.test",
                                  "https://devs.acme.xexample.test", "https://acme.example.test",
                                  "https://devs.x.acme.example.test"])
def test_a_door_that_is_not_a_plain_https_host_is_refused(tmp_path, door):
    out = harness(tmp_path, f"dev_session_door '{door}' && echo OK")
    assert "OK" not in out.stdout and re.search(r"DEV_DOOR_REFUSED|DEV_DOOR_ZONE_REFUSED", out.stderr)


def test_the_door_gives_the_host_the_organisation_and_the_https_base(tmp_path):
    out = harness(tmp_path, f'dev_session_door "{DOOR}"; echo "$DEV_SESSION_HOST $DEV_SESSION_ORG $DEV_SESSION_BASE_URL"')
    assert out.stdout.strip() == f"{DOOR_HOST} devs {DOOR}"


@pytest.mark.parametrize("flags,why", [(["--platform=ajna-mini"], "--platform"), (["--local"], "--local")])
def test_start_refuses_developer_together_with_platform_or_local(flags, why):
    script = "\n".join(['error() { echo "ERROR $*" >&2; }', 'check_docker() { echo DOCKER; }',
                        'dev_session_start() { echo "SESSION $*"; }', 'dev_session_active() { return 1; }',
                        _dev_function("cmd_start"),
                        f"cmd_start --developer={DOOR} {' '.join(flags)}; echo rc=$?"])
    for order in (script, script.replace(f"--developer={DOOR} {' '.join(flags)}", f"{' '.join(flags)} --developer={DOOR}")):
        out = subprocess.run([BASH, "-c", order], capture_output=True, text=True, timeout=30)
        assert "rc=1" in out.stdout and "SESSION" not in out.stdout and "DOCKER" not in out.stdout
        assert "DEV_MODE_EXCLUSIVE" in out.stderr and why in out.stderr


def test_start_refuses_developer_when_a_platform_host_is_set_in_the_environment():
    script = "\n".join(['error() { echo "ERROR $*" >&2; }', 'dev_session_start() { echo "SESSION $*"; }',
                        'dev_session_active() { return 1; }', _dev_function("cmd_start"),
                        f"AJNA_PLATFORM_HOST=ajna-mini cmd_start --developer={DOOR}; echo rc=$?"])
    out = subprocess.run([BASH, "-c", script], capture_output=True, text=True, timeout=30)
    assert "rc=1" in out.stdout and "SESSION" not in out.stdout and "DEV_MODE_EXCLUSIVE" in out.stderr


def test_start_hands_the_developer_mode_to_dev_session_before_any_kit_step():
    script = "\n".join(['error() { echo "ERROR $*" >&2; }', 'dev_session_start() { echo "SESSION $*"; }',
                        'dev_session_active() { return 1; }', 'require_ibex_base() { echo KIT; }',
                        'check_docker() { echo KIT; }', _dev_function("cmd_start"), f"cmd_start ui --developer={DOOR}; echo rc=$?"])
    out = subprocess.run([BASH, "-c", script], capture_output=True, text=True, timeout=30)
    assert out.stdout.split() == ["SESSION", DOOR, "ui", "rc=0"], out.stderr


def test_a_kit_start_is_refused_while_a_developer_session_is_active():
    script = "\n".join(['error() { echo "ERROR $*" >&2; }', 'dev_session_active() { return 0; }',
                        'check_docker() { echo KIT; }', _dev_function("cmd_start"), "cmd_start; echo rc=$?"])
    out = subprocess.run([BASH, "-c", script], capture_output=True, text=True, timeout=30)
    assert "rc=1" in out.stdout and "KIT" not in out.stdout and "DEV_SESSION_ACTIVE" in out.stderr


@pytest.mark.parametrize("line", ["COCKPIT_APP_CREDENTIAL=x", "AJNA_ORIGIN_VERIFY_SECRET=x", "AJNA_KIT_RUNTIME_KEY_PEM=x",
                                  "export COCKPIT_APP_CREDENTIAL=x", "  COCKPIT_APP_CREDENTIAL = x", "AJNA_KIT_KEY_FILE=",
                                  "AJNA_WORKLOAD_PROOF=kit", "AJNA_RUNTIME_ASGI_SCHEDULER_TOKEN=x", "AWS_LAMBDA_FUNCTION_NAME=f",
                                  "CONTAINER_APP_NAME=c", "WEBSITE_INSTANCE_ID=w", "FUNCTIONS_WORKER_RUNTIME=python",
                                  "AJNA_LOGIN_ADAPTER=oidc", "COCKPIT_SSO_CLIENT_ID=x"])
def test_an_env_file_with_an_app_identity_is_refused(tmp_path, line):
    (tmp_path / "repo").mkdir()
    (tmp_path / "repo" / ".env").write_text(f"APP_NAME=acme\n{line}\n")
    out = harness(tmp_path, "dev_session_env_check && echo OK")
    name = line.replace("export", "").split("=")[0].strip()
    assert "OK" not in out.stdout and "DEV_ENV_HAS_APP_IDENTITY" in out.stderr and name[:11] in out.stderr


# ── the overlay: no kit key, no cockpit credential, no secret ──────────────────────────────────

def test_the_overlay_holds_the_developer_settings_and_no_secret(tmp_path, relay):
    blob, answer = _blob(), _answer(_blob())
    r = relay({f"{RELAY}/token": [[200, answer]]})
    out = harness(tmp_path, "\n".join([use_stub(r.port), f"_dev_blob_write '{blob}'", "dev_session_token",
                                       "_dev_local_new", "dev_session_write_overlay"]))
    assert out.returncode == 0, out.stderr
    overlay = tmp_path / "repo" / ".local" / "dev-session.compose.yml"
    text = overlay.read_text()
    assert stat.S_IMODE(overlay.stat().st_mode) == 0o600
    for line in ('AJNA_DEVELOPER_MODE: "on"', "AJNA_DEV_SESSION_FILE: /run/ajna-kit/dev-session.json",
                 'IBEX_API_URL: "https://ibexapi.example.test"', f'COCKPIT_API_URL: "{COCKPIT_URL}"', 'IBEX_CELL_ID: "ibex:dev:ap-south-1"',
                 'AJNA_DEV_ALLOWED_HOSTS: "backend:8000,localhost:8000"', 'APP_NAME: "acme"',
                 "- /run/ajna-kit:mode=0700", f'ajna.dev-session: "acme.devs.{fingerprint(key_file(tmp_path))[:16]}"',
                 "- ./local_dev_session.sh:/var/task/local_dev_session.sh:ro", 'VITE_HMR_CLIENT_PORT: "5173"'):
        assert line in text, line
    assert re.search(r'AJNA_DEV_ALLOWED_ORIGINS: "http://devs\.acme-[0-9a-f]{16}\.localhost:5173"\n', text)
    for absent in ("COCKPIT_APP", "AJNA_KIT_DROP", "runtime.pem", "PRIVATE KEY", "ORIGIN_VERIFY", blob, answer["blob"],
                   answer["token"], answer["sub"], "machine.pem",
                   # ajna-cloud-sdk docs/DEVELOPER_MODE.md, "Settings that stop the start":
                   "AWS_LAMBDA_FUNCTION_NAME", "CONTAINER_APP_NAME", "WEBSITE_INSTANCE_ID", "FUNCTIONS_WORKER_RUNTIME",
                   "AJNA_ORIGIN_VERIFY_SECRET", "COCKPIT_APP_CREDENTIAL", "AJNA_WORKLOAD_PROOF",
                   "AJNA_RUNTIME_ASGI_SCHEDULER_TOKEN", "AJNA_KIT_KEY_FILE", "COCKPIT_SSO_", "AJNA_LOGIN_ADAPTER"):
        assert absent not in text, absent


def test_the_compose_wrapper_mounts_no_kit_file_no_platform_checkout_and_publishes_on_loopback(tmp_path):
    out = harness(tmp_path, "\n".join([
        f'dev_session_door "{DOOR}"', 'mkdir -p "$SCRIPT_DIR/.local"; : > "$DEV_SESSION_OVERLAY"',
        'docker() { echo "DOCKER $*"; env | grep -E "^(AJNA_|KIT_|APP_IMAGE|UI_DIR)" | sort; }',
        "dev_session_dc ps"]), env={"AJNA_DEV_PORT_BACKEND": "8010", "AJNA_DEV_PORT_UI": "5180"})
    assert out.returncode == 0, out.stderr
    env = dict(line.split("=", 1) for line in out.stdout.splitlines() if "=" in line and not line.startswith("DOCKER"))
    repo = tmp_path / "repo"
    assert env["AJNA_BIND_ADDR"] == "127.0.0.1"
    assert env["KIT_APP_PORT_BACKEND"] == "8010" and env["KIT_APP_PORT_UI"] == "5180"
    assert env["AJNA_KIT_CA"] == "public-roots" and env["KIT_DOOR_ZONE"] == "localhost"
    for name in ("AJNA_KIT_RUNTIME_KEY", "AJNA_KIT_DEPLOY_KEY", "AJNA_KIT_RUNTIME_ENV"):
        placeholder = Path(env[name])
        assert placeholder.parent == repo / ".local" and placeholder.stat().st_size == 0, name
    for name in ("AJNA_SDK_PATH", "AJNA_BRICKS_PATH", "AJNA_LOCAL_CERTS"):
        assert Path(env[name]).parent == repo / ".local" / "dev-session-empty" and not list(Path(env[name]).iterdir())
    line = next(c for c in out.stdout.splitlines() if c.startswith("DOCKER"))
    project = re.search(r"compose -p (acme-dev-[0-9a-f]{8}) ", line).group(1)
    assert env["APP_IMAGE"] == f"{project}-backend" and env["AJNA_APP_NETWORK"] == f"{project}_default"
    assert line.endswith(f'-f {ROOT}/docker-compose.local.yml -f {repo}/.local/dev-session.compose.yml ps')


@pytest.mark.parametrize("name", ["AJNA_DEV_PORT_BACKEND", "AJNA_DEV_PORT_UI"])
def test_a_port_that_is_not_a_number_is_refused(tmp_path, name):
    out = harness(tmp_path, "dev_session_ports && echo OK", env={name: "80; rm"})
    assert "OK" not in out.stdout and "DEV_PORT_REFUSED" in out.stderr


# ── the hand-over on a real container ──────────────────────────────────────────────────────────

needs_docker = pytest.mark.skipif(
    not shutil.which("docker") or subprocess.run(["docker", "info"], capture_output=True).returncode != 0,
    reason="needs a running Docker")


@needs_docker
def test_live_docker_inspect_holds_neither_the_token_nor_the_blob(tmp_path, relay):
    blob, answer = _blob(), _answer(_blob())
    r = relay({f"{RELAY}/token": [[200, answer]]})
    name = f"ajna-dev-session-test-{secrets.token_hex(4)}"
    harness(tmp_path, "dev_session_key")
    fp16 = fingerprint(key_file(tmp_path))[:16]
    subprocess.run(["docker", "run", "-d", "--rm", "--name", name, "--tmpfs", "/run/ajna-kit:mode=0700",
                    "--label", f"ajna.dev-session=acme.devs.{fp16}", "--label", "com.docker.compose.service=backend",
                    "--label", "com.docker.compose.project=acme-dev-0a0a0a0a",
                    ALPINE_IMAGE, "sleep", "120"], check=True, capture_output=True)
    try:
        out = harness(tmp_path, "\n".join([use_stub(r.port), f"_dev_blob_write '{blob}'", "dev_session_token",
                                           "dev_session_deliver"]),
                      env={k: os.environ[k] for k in ("DOCKER_HOST", "DOCKER_CONTEXT") if k in os.environ})
        assert out.returncode == 0, out.stderr
        inspect = subprocess.run(["docker", "inspect", name], capture_output=True, text=True, check=True).stdout
        top = subprocess.run(["docker", "top", name], capture_output=True, text=True).stdout
        inside = subprocess.run(["docker", "exec", name, "sh", "-c",
                                 "cat /run/ajna-kit/dev-session.json; stat -c %a /run/ajna-kit/dev-session.json"],
                                capture_output=True, text=True, check=True).stdout
        for secret in (answer["token"], blob, answer["blob"], "PRIVATE KEY"):
            assert secret not in inspect and secret not in top
        assert answer["token"] in inside and "600" in inside
        assert blob not in inside and answer["blob"] not in inside and "blob" not in inside
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)


# ── in the container: wait for the first session file ──────────────────────────────────────────

def _wait(tmp_path: Path, mount_type: str = "tmpfs", *, content: str | None = "{}", wait: int = 2):
    d = tmp_path / "run-ajna-kit"
    d.mkdir()
    mounts = tmp_path / "mounts"
    mounts.write_text(f"overlay / overlay rw 0 0\n{mount_type} {d} {mount_type} rw 0 0\n")
    if content is not None:
        (d / "dev-session.json").write_text(content)
    script = f'KIT_MOUNTS="{mounts}" DEV_SESSION_WAIT_S={wait}; . "{ROOT}/local_dev_session.sh"; dev_session_wait || exit 3; echo READY'
    return subprocess.run([shutil.which("sh"), "-c", script], capture_output=True, text=True, timeout=30,
                          env={"PATH": os.environ["PATH"], "AJNA_DEV_SESSION_FILE": str(d / "dev-session.json")})


def test_the_backend_starts_only_after_the_first_session_file_is_in_the_tmpfs(tmp_path):
    assert "READY" in _wait(tmp_path).stdout


def test_a_session_folder_that_is_not_a_tmpfs_is_refused(tmp_path):
    out = _wait(tmp_path, "ext4")
    assert out.returncode == 3 and "not a tmpfs mount" in out.stderr


@pytest.mark.parametrize("content", [None, ""])
def test_no_session_file_in_time_stops_the_start(tmp_path, content):
    out = _wait(tmp_path, content=content, wait=1)
    assert out.returncode == 3 and "run ./dev.sh start --developer" in out.stderr


def test_local_start_skips_the_platform_checkouts_and_waits_for_the_session_in_developer_mode():
    text = (ROOT / "local_start.sh").read_text()
    guard = text.index('if [ "${AJNA_DEVELOPER_MODE:-}" != "on" ]; then')
    assert guard < text.index("pip install --quiet --no-deps --no-build-isolation -e /ajna-cloud-sdk")
    wait = text.index("dev_session_wait || exit 1")
    assert text.index("is not the mounted checkout") < wait < text.index('exec "$@"') < text.index("exec python -m uvicorn")


# ── wiring ─────────────────────────────────────────────────────────────────────────────────────

def test_dev_sh_sources_the_developer_mode_and_routes_its_commands():
    text = DEV_SH.read_text()
    assert '. "$SCRIPT_DIR/dev_session.sh"' in text
    assert "if dev_session_active; then dev_session_dc \"$@\"; return; fi" in _dev_function("dc")
    assert "dev_session_stop" in _dev_function("cmd_stop") and "dev_session_status" in _dev_function("cmd_status")
    assert "--developer=https://<your-organisation>.<app>.<zone>" in text    # the help
    assert ".ajna/dev-door)" not in text and "  --developer  " not in text    # no plain form is offered


def test_every_endpoint_header_and_field_name_is_defined_once_at_the_top():
    head, rest = SESSION_LIB.read_text().split("# <<< the relay contract <<<", 1)
    rest += SESSION_SH.read_text()
    assert "# >>> the relay contract (spec 3.3, 3.4) >>>" in head
    for literal in ("/api/v1/dev/relay", "X-Ajna-Dev-", "AJNA-DEV-REQ-V1", "pair/start", "pair/status", "pairing_id",
                    "public_key_pem", "consent_url", "session_exp", "data_api_url", "cell_id", "cockpit_api_url", '"blob"',
                    "grant_replayed", "session_expired", "machine_not_approved", "not_a_developer",
                    "dev_relay_unavailable", "machine_limit", "expires_at", '"scope"', "retry_after", "revoked",
                    "dev_org_not_ready", "dev_rate_limited", "match_wrong", "pairing_unknown", "dev_notice_unavailable", "dev_signature_invalid"):
        assert literal in head and literal not in rest, literal


def test_the_new_files_are_parity_files_and_sigpipe_guarded():
    from tests.test_no_sigpipe_checks import SCRIPTS
    from tests.test_template_parity import tp
    for name in ("dev_session.sh", "dev_session_lib.sh", "local_dev_session.sh"):
        assert name in tp.PARITY_FILES and name in SCRIPTS, name


# ── from the security review of this change ────────────────────────────────────────────────────

def test_an_answer_with_a_field_two_times_is_refused(tmp_path, relay):
    """The backend's JSON reader could take the second value, which this file did not check."""
    answer = _answer(_blob())
    answer["nested"] = {"data_api_url": "https://ibexapi.evil.test"}
    r = relay({f"{RELAY}/token": [[200, answer]]})
    out = harness(tmp_path, "\n".join([use_stub(r.port), f"_dev_blob_write '{_blob()}'", 'dev_session_token || echo "RC=$?"']))
    assert "RC=3" in out.stdout and "does not have each field one time" in out.stderr


def test_a_lock_that_names_another_process_with_the_same_id_is_dead_and_that_process_is_not_stopped(tmp_path, relay):
    """A process id is used again after a restart: the lock names the process by id AND start time."""
    r = relay({f"{RELAY}/revoke": [[200, {}]]})
    out = harness(tmp_path, "\n".join([
        use_stub(r.port), f"_dev_blob_write '{_blob()}'", 'mkdir -p "$SCRIPT_DIR/.local"',
        f'printf "%s\\n" "{DOOR}" > "$DEV_SESSION_ACTIVE_FILE"', "sleep 30 & other=$!",
        'mkdir -p "$DEV_SESSION_LOOP_LOCK"; echo "$other|another-start-time" > "$DEV_SESSION_LOOP_LOCK/pid"',
        '[ -z "$(_dev_loop_pid || true)" ] && echo LOCK_IS_DEAD',
        'dev_session_dc() { :; }', "docker() { :; }", "dev_session_stop",
        'kill -0 "$other" 2>/dev/null && echo ALIVE || echo GONE; kill "$other"']))
    assert "LOCK_IS_DEAD" in out.stdout and "ALIVE" in out.stdout, out.stderr
    assert len(r.requests(f"{RELAY}/revoke")) == 1


def test_a_lock_of_a_refresher_that_starts_now_is_not_taken(tmp_path, relay):
    r = relay({})
    lock = key_file(tmp_path).parent / "acme.devs.loop.lock"
    out = harness(tmp_path, "\n".join([use_stub(r.port), f'mkdir -p "{lock}"', "dev_session_spawn", "wait"]))
    assert "already runs (process starting)" in out.stdout and lock.exists() and not r.requests()


def test_a_first_start_never_replaces_a_key_that_another_start_made(tmp_path):
    """Two first starts at one time: the second finds the first one's key and uses it."""
    harness(tmp_path, "dev_session_key")
    key = key_file(tmp_path)
    text = key.read_text()
    out = harness(tmp_path, "\n".join([
        # the check `[ ! -e key ]` saw no key; the other start's key arrives before the link
        f'mv "{key}" "{key}.other"',
        f'openssl() {{ if [ "$1" = ecparam ]; then mv "{key}.other" "{key}"; fi; command openssl "$@"; }}',
        'dev_session_key; echo "FP=$DEV_SESSION_FP"']))
    assert out.returncode == 0, out.stderr
    assert key.read_text() == text and f"FP={fingerprint(key)}" in out.stdout
    assert not list(key.parent.glob("*.part*"))


def test_the_developer_mode_refuses_a_shell_trace(tmp_path):
    out = harness(tmp_path, f'set -x; dev_session_start "{DOOR}" && echo STARTED')
    assert "STARTED" not in out.stdout and "DEV_TRACE_REFUSED" in out.stderr and not key_file(tmp_path).exists()


@pytest.mark.parametrize("command", ["dev_session_stop", "dev_session_status"])
def test_stop_and_status_refuse_a_shell_trace_too(tmp_path, command):
    out = harness(tmp_path, "\n".join(['mkdir -p "$SCRIPT_DIR/.local"',
                                       f'printf "%s\\n" "{DOOR}" > "$DEV_SESSION_ACTIVE_FILE"',
                                       'dev_session_dc() { echo "DC $*"; }', "docker() { :; }",
                                       f"set -x; {command} && echo RAN"]))
    assert "RAN" not in out.stdout and "DC " not in out.stdout and "DEV_TRACE_REFUSED" in out.stderr


def test_the_refresher_log_is_owner_only(tmp_path, relay):
    r = relay({f"{RELAY}/token": [[401, {"code": "session_expired", "error": "x"}]]})
    harness(tmp_path, "\n".join([use_stub(r.port), "umask 022", f"_dev_blob_write '{_blob()}'", "DEV_SESSION_REFRESH_S=0",
                                 f"DEV_SESSION_EXP={int(time.time()) + 3600}", "dev_session_spawn", "wait"]))
    log = tmp_path / "repo" / ".local" / "dev-session.log"
    assert stat.S_IMODE(log.stat().st_mode) == 0o600 and "session_expired" in log.read_text()


# ── the SDK's contract for the container side (ajna-cloud-sdk docs/DEVELOPER_MODE.md) ──────────

def test_the_environment_the_backend_gets_holds_no_setting_that_stops_the_sdks_start(tmp_path):
    """The compose's own environment for the backend plus the overlay: none of the names the SDK's
    developer mode refuses, but AJNA_KIT_KEY_FILE, which names the EMPTY placeholder."""
    compose = (ROOT / "docker-compose.local.yml").read_text()
    backend = compose.split("  backend:", 1)[1].split("\n  deploy:", 1)[0]
    for name in ("AWS_LAMBDA_FUNCTION_NAME", "CONTAINER_APP_NAME", "WEBSITE_INSTANCE_ID", "FUNCTIONS_WORKER_RUNTIME",
                 "COCKPIT_APP_CREDENTIAL", "AJNA_WORKLOAD_PROOF", "AJNA_RUNTIME_ASGI_SCHEDULER_TOKEN",
                 "COCKPIT_SSO_", "AJNA_LOGIN_ADAPTER"):
        assert not re.search(rf"^\s+{name}[A-Z0-9_]*:", backend, re.M), name
    assert "AJNA_KIT_KEY_FILE: /ajna-kit/runtime.pem" in backend      # dev_session_dc mounts an empty file there
    assert "ENVIRONMENT: development" in backend


_ENTER = [f'dev_session_door "{DOOR}"', "dev_session_ports", "_dev_local_new", 'dev_session_dc() { echo cid9; }']


def test_the_entry_secret_is_in_no_argument_the_browser_opens_an_owner_only_page_that_goes_away(tmp_path):
    seen = tmp_path / "seen"
    seen.mkdir()
    out = harness(tmp_path, "\n".join(_ENTER + [
        _DOCKER_STUB.format(d=tmp_path), "DEV_SESSION_ENTER_PAGE_S=1",
        f'_dev_open() {{ echo "$*" > "{seen}/args"; cat "$1" > "{seen}/page"; ls -ld "$1" > "{seen}/ls"; ls -ld "$(dirname "$1")" >> "{seen}/ls"; }}',
        "_dev_enter", "wait", '[ -e "$(cat "' + str(seen) + '/args")" ] && echo STILL_THERE || echo REMOVED']))
    assert out.returncode == 0, out.stderr
    secret = (tmp_path / "stdin.0").read_text()
    assert re.fullmatch(r"[0-9a-f]{64}\n", secret)
    args = (seen / "args").read_text().strip()
    assert secret.strip() not in args and args.endswith(".html") and " " not in args
    page = (seen / "page").read_text()
    host = (tmp_path / "repo" / ".local" / "dev-session.local").read_text().strip()
    assert re.fullmatch(r"[0-9a-f]{16}", host)
    url = f"http://devs.acme-{host}.localhost:5173/api/v1/dev/local/enter?k={secret.strip()}"
    assert f'<meta http-equiv="refresh" content="0;url={url}">' in page and 'content="no-referrer"' in page
    file_line, dir_line = (seen / "ls").read_text().splitlines()
    assert file_line.startswith("-rw-------") and dir_line.startswith("drwx------")
    assert "REMOVED" in out.stdout and not Path(args).parent.exists()
    log = (tmp_path / "docker.log").read_text()
    assert "cat > /run/ajna-kit/dev-entry.part && mv /run/ajna-kit/dev-entry.part /run/ajna-kit/dev-entry" in log
    assert secret.strip() not in log + out.stdout + out.stderr
    assert "dev-cookie" not in session_text()


def test_a_machine_with_no_browser_opener_gets_the_entry_address_printed_once_and_no_page_stays(tmp_path):
    out = harness(tmp_path, "\n".join(_ENTER + [
        _DOCKER_STUB.format(d=tmp_path), f'export TMPDIR="{tmp_path}/t"; mkdir -p "$TMPDIR"',
        "_dev_open() { return 1; }", "_dev_enter"]))
    secret = (tmp_path / "stdin.0").read_text().strip()
    assert (out.stdout + out.stderr).count(secret) == 1 and "works one time" in out.stdout
    assert not list((tmp_path / "t").iterdir())


# ── the base image the backend builds on: the compose file's, or ONE named other ───────────────

def _overlay_with(tmp_path, relay, env=None):
    blob = _blob()
    r = relay({f"{RELAY}/token": [[200, _answer(blob)]]})
    out = harness(tmp_path, "\n".join([use_stub(r.port), f"_dev_blob_write '{blob}'", "dev_session_token",
                                       "_dev_local_new", "dev_session_write_overlay"]), env=env or {})
    return out, tmp_path / "repo" / ".local" / "dev-session.compose.yml"


def test_the_overlay_names_no_base_image_by_default(tmp_path, relay):
    out, overlay = _overlay_with(tmp_path, relay)
    assert out.returncode == 0, out.stderr
    assert "build:" not in overlay.read_text() and "BASE_IMAGE" not in overlay.read_text()
    assert "DEV_BASE_IMAGE" not in out.stdout + out.stderr


def test_a_named_base_image_is_the_build_argument_and_is_said_aloud(tmp_path, relay):
    image = "ajna-lambda-base:devsession-0123abcd4567"
    out, overlay = _overlay_with(tmp_path, relay, env={"AJNA_DEV_BASE_IMAGE": image})
    assert out.returncode == 0, out.stderr
    assert f'    build:\n      args:\n        BASE_IMAGE: "{image}"\n' in overlay.read_text()
    assert "DEV_BASE_IMAGE" in out.stderr and image in out.stderr


@pytest.mark.parametrize("image", ["two words", 'a"b', "a$b", "a\nb", "-leading", "a:b:c:d e", "x" * 300, "UPPER/case"])
def test_a_base_image_that_is_not_an_image_reference_is_refused(tmp_path, relay, image):
    out, overlay = _overlay_with(tmp_path, relay, env={"AJNA_DEV_BASE_IMAGE": image})
    assert out.returncode != 0 and "DEV_BASE_IMAGE_REFUSED" in out.stderr
    assert not overlay.exists()


# ── from the independent security review (H2, M3, M4, M8 and the low items) ────────────────────

@pytest.mark.parametrize("name", ["My Mac Book", "höst näme", "a_b", "x" * 90, "semi;colon$(id)"])
def test_the_machine_label_is_always_in_the_relays_character_set(tmp_path, relay, name):
    r = relay(_pair_plan(_answer(_blob()), "p" * 32, states=()))
    out = harness(tmp_path, "\n".join([use_stub(r.port), "DEV_SESSION_POLL_S=0", "_dev_open() { :; }",
                                       'hostname() { printf "%s\\n" "$FAKE_HOST"; }', "dev_session_pair"]),
                  env={"FAKE_HOST": name})
    assert out.returncode == 0, out.stderr
    label = json.loads(r.requests(f"{RELAY}/pair/start")[0]["body"])["label"]
    assert re.fullmatch(r"[A-Za-z0-9._/-]{1,64}", label), label
    assert label.endswith("/" + os.uname().sysname) or len(label) == 64


def _zones(tmp_path: Path, text: str | None) -> None:
    f = tmp_path / "repo" / ".ajna" / "dev-door-zones"
    f.parent.mkdir(parents=True, exist_ok=True)
    if text is None:
        f.unlink(missing_ok=True)
        f.parent.rmdir()
        (tmp_path / "repo" / ".ajna-no-zones").touch()
    else:
        f.write_text(text)


@pytest.mark.parametrize("zones", ["", "# example.test\n", "other.test\n", "test\n", "le.test\n", "*.test\n",
                                   "EXAMPLE.TEST extra\n"])
def test_a_door_outside_the_committed_zone_list_is_refused(tmp_path, zones):
    (tmp_path / "repo").mkdir()
    _zones(tmp_path, zones)
    out = harness(tmp_path, f'dev_session_door "{DOOR}" && echo OK', env={"AJNA_DEV_DOOR_ZONES": "example.test"})
    assert "OK" not in out.stdout and "DEV_DOOR_ZONE_REFUSED" in out.stderr


def test_a_checkout_with_no_zone_list_refuses_every_door(tmp_path):
    out = harness(tmp_path, f'rm -rf "$SCRIPT_DIR/.ajna"; dev_session_door "{DOOR}" && echo OK')
    assert "OK" not in out.stdout and "DEV_DOOR_ZONE_REFUSED" in out.stderr and ".ajna/dev-door-zones" in out.stderr


@pytest.mark.parametrize("door", [DOOR, "https://devs.acme.mini.example.test"])
def test_a_door_in_a_listed_zone_or_below_it_is_taken(tmp_path, door):
    out = harness(tmp_path, f'dev_session_door "{door}" && echo "OK $DEV_SESSION_ZONE"')
    assert f"OK {door.split('.acme.', 1)[1]}" in out.stdout, out.stderr


def test_the_template_ships_its_zone_list():
    lines = [x for x in (ROOT / ".ajna" / "dev-door-zones").read_text().splitlines() if x and not x.startswith("#")]
    assert lines == ["samagra.cloud"]


def test_an_answer_without_expires_at_is_refused(tmp_path, relay):
    answer = _answer(_blob())
    del answer["expires_at"]
    r = relay({f"{RELAY}/token": [[200, answer]]})
    out = harness(tmp_path, "\n".join([use_stub(r.port), f"_dev_blob_write '{_blob()}'", 'dev_session_token || echo "RC=$?"']))
    assert "RC=3" in out.stdout and "DEV_ANSWER_MALFORMED" in out.stderr


def test_the_scope_names_the_apps_namespace(tmp_path, relay):
    """plant-manager is the namespace plant_manager (the data service's rule)."""
    r = relay({f"{RELAY}/token": [[200, _answer(_blob(), scope="app:devs:plant_manager")]]})
    out = harness(tmp_path, "\n".join([
        "kit_app() { echo plant-manager; }", 'dev_session_door "https://devs.plant-manager.example.test"',
        f'DEV_SESSION_BASE_URL="http://127.0.0.1:{r.port}"; DEV_SESSION_CURL_PROTO="=http"; dev_session_key',
        f"_dev_blob_write '{_blob()}'", "dev_session_token && echo TAKEN"]))
    assert "TAKEN" in out.stdout, out.stderr


def test_each_call_is_https_only_and_reads_no_curl_config(tmp_path):
    out = harness(tmp_path, "\n".join([f'dev_session_door "{DOOR}"', "dev_session_key",
                                       'curl() { echo "CURL $*" >&2; cat > /dev/null; return 7; }',
                                       f'_dev_post "{RELAY}/token" "{{}}" || true']))
    line = next(x for x in out.stderr.splitlines() if x.startswith("CURL "))
    assert line.startswith("CURL -q ") and " --proto =https " in line and " --proto-redir =https " in line


def test_a_plain_http_relay_is_never_called(tmp_path, relay):
    r = relay({f"{RELAY}/token": [[200, _answer(_blob())]]})
    out = harness(tmp_path, "\n".join([f'dev_session_door "{DOOR}"', f'DEV_SESSION_BASE_URL="http://127.0.0.1:{r.port}"',
                                       "dev_session_key", f"_dev_blob_write '{_blob()}'",
                                       'dev_session_token || echo "RC=$?"']))
    assert "RC=1" in out.stdout and not r.requests()


def test_a_request_body_over_the_relays_limit_is_not_sent(tmp_path, relay):
    r = relay({f"{RELAY}/token": [[200, {}]]})
    out = harness(tmp_path, "\n".join([use_stub(r.port), f'big="$(printf "%08193d" 0)"',
                                       f'_dev_post "{RELAY}/token" "$big" || echo "RC=$?"']))
    assert "RC=1" in out.stdout and "DEV_REQUEST_TOO_LARGE" in out.stderr and not r.requests()


@pytest.mark.parametrize("stored", ['a"b', "a b", "a\\nb", "x" * 4097, '","blob":"x'])
def test_a_stored_blob_outside_its_character_set_is_never_put_in_a_request(tmp_path, relay, stored):
    r = relay({f"{RELAY}/token": [[200, _answer(_blob())]], f"{RELAY}/revoke": [[200, {}]]})
    blob_file = key_file(tmp_path).parent / "acme.devs.blob"
    out = harness(tmp_path, "\n".join([use_stub(r.port), f'printf "%s" "$BAD" > "{blob_file}"',
                                       'dev_session_token || echo "RC=$? CODE=$DEV_SESSION_REFUSAL"',
                                       f'printf "%s" "$BAD" > "{blob_file}"', "_dev_end_stored"]), env={"BAD": stored})
    assert "RC=2 CODE=session_expired" in out.stdout, out.stderr
    assert not r.requests() and not blob_file.exists()


def test_a_key_folder_of_another_owner_is_refused(tmp_path):
    harness(tmp_path, "dev_session_key")
    out = harness(tmp_path, "\n".join(['_dev_owned_by_me() { return 1; }', "dev_session_key && echo OK"]))
    assert "OK" not in out.stdout and "DEV_KEY_NOT_OWNER_ONLY" in out.stderr
    assert "_dev_owned_by_me()" in session_text() and '[ -O "$1" ]' in session_text()


def test_stop_takes_the_call_lock_before_it_stops_the_refresher(tmp_path, relay):
    """A refresher in the middle of a token call is never stopped between the call and the new blob."""
    r = relay({f"{RELAY}/revoke": [[200, {}]]})
    out = harness(tmp_path, "\n".join([
        use_stub(r.port), f"_dev_blob_write '{_blob()}'", 'mkdir -p "$SCRIPT_DIR/.local"',
        f'printf "%s\\n" "{DOOR}" > "$DEV_SESSION_ACTIVE_FILE"', _LIVE_LOOP,
        'dev_session_dc() { :; }', "docker() { :; }", "DEV_SESSION_CALL_LOCK_WAIT_S=1",
        'mkdir "$DEV_SESSION_CALL_LOCK"', 'dev_session_stop || echo "STOP_RC=$?"',
        'kill -0 "$loop" 2>/dev/null && echo ALIVE || echo GONE; kill "$loop"']))
    assert "STOP_RC=1" in out.stdout and "ALIVE" in out.stdout, out.stderr
    assert not r.requests() and (key_file(tmp_path).parent / "acme.devs.blob").exists()


def test_the_relays_own_refusals_have_one_line_each(tmp_path):
    out = harness(tmp_path, "\n".join([f'dev_session_door "{DOOR}"', "DEV_HTTP_STATUS=503",
                                       "_dev_refusal_line dev_relay_unavailable", "_dev_refusal_line not_a_developer"]))
    first, second = out.stdout.splitlines()
    assert "dev_relay_unavailable" in first and "cannot serve developers now" in first
    assert "not_a_developer" in second and "is not a developer of acme in the organisation devs" in second


def test_a_third_computer_is_told_to_remove_an_old_one_in_the_portal(tmp_path):
    """D6 (owner 2026-12-12): the developer and the org admins remove a computer, never the operator."""
    out = harness(tmp_path, f'dev_session_door "{DOOR}"; DEV_HTTP_STATUS=409; _dev_refusal_line machine_limit')
    (line,) = out.stdout.splitlines()
    assert "machine_limit" in line and "maximum number of computers for acme" in line
    assert "Remove an old computer in the portal (My account → Computers), or ask an admin" in line
    assert "operator" not in line


def test_a_removed_computer_is_told_that_signing_in_adds_it_again(tmp_path):
    """machine_not_approved means this key has no approved row: the computer was removed
    (cockpit dev_sessions_relay). A missing developer role is not_a_developer. D2: no operator
    approves anything; the developer signs in again."""
    out = harness(tmp_path, f'dev_session_door "{DOOR}"; DEV_HTTP_STATUS=403; _dev_refusal_line machine_not_approved')
    (line,) = out.stdout.splitlines()
    assert "this computer (key ..." in line and "was removed" in line
    assert "./dev.sh start --developer=" in line and "adds it again" in line
    assert "operator" not in line and "adds developers" not in line


def test_no_developer_text_sends_the_developer_to_the_operator_for_people_or_computers():
    text = session_text()
    for retired in ("Ask a cockpit operator to approve", "Ask the operator to remove",
                    "when the operator removes the machine", "for the operator's list", "; ask the operator"):
        assert retired not in text, retired


_PRINTED = re.compile(r'\b(?:info|warn|error|echo|_dx_check\s+\w+\s+\S+)\s+"((?:[^"\\]|\\.)*)"')


def test_every_printed_developer_message_says_computer_not_machine():
    """Vocabulary rule (owner 2026-12-12): the developer reads "computer". Code names
    (machine_limit, machine.pem, variables) are not printed words and stay."""
    found = []
    for path in (SESSION_SH, SESSION_LIB, ROOT / "dev.sh", ROOT / "dev_dx.sh"):
        for number, line in enumerate(path.read_text().splitlines(), 1):
            if line.lstrip().startswith("#"):
                continue
            for text in _PRINTED.findall(line):
                words = re.sub(r"\$\{[^}]*\}|\$[A-Za-z_][A-Za-z0-9_]*|machine[_.][a-z]+", "", text)
                if re.search(r"\bmachines?\b", words, re.IGNORECASE):
                    found.append(f"{path.name}:{number}: {text}")
    assert not found, "\n".join(found)


# ── the SDK contract fa26f91: the cloud runtime names, in the .env and in the shell ────────────
CLOUD_NAMES = ["AWS_EXECUTION_ENV", "ECS_CONTAINER_METADATA_URI", "ECS_CONTAINER_METADATA_URI_V4",
               "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI", "AWS_CONTAINER_CREDENTIALS_FULL_URI",
               "AWS_WEB_IDENTITY_TOKEN_FILE", "AWS_ROLE_ARN", "K_SERVICE", "KUBERNETES_SERVICE_HOST",
               "AJNA_RUNTIME_ADAPTER"]


@pytest.mark.parametrize("name", CLOUD_NAMES)
def test_a_cloud_runtime_name_is_refused_in_the_env_file(tmp_path, name):
    (tmp_path / "repo").mkdir()
    (tmp_path / "repo" / ".env").write_text(f"APP_NAME=acme\n{name}=x\n")
    in_file = harness(tmp_path, "dev_session_env_check && echo OK")
    assert "OK" not in in_file.stdout and f"sets {name}" in in_file.stderr


def test_the_shells_cloud_names_never_reach_compose_and_nothing_is_said(tmp_path):
    """A developer with other AWS work in this shell is not stopped: compose runs without the names."""
    shell = {name: "from-the-shell" for name in CLOUD_NAMES + ["COCKPIT_SSO_CLIENT", "COCKPIT_APP_CREDENTIAL",
                                                               "AJNA_ORIGIN_VERIFY_SECRET", "AJNA_LOGIN_ADAPTER"]}
    out = harness(tmp_path, "\n".join([
        "dev_session_env_check && echo CHECK_OK", f'dev_session_door "{DOOR}"',
        'mkdir -p "$SCRIPT_DIR/.local"; : > "$DEV_SESSION_OVERLAY"',
        'docker() { echo "DOCKER $*"; env; }', "dev_session_dc ps", 'echo "AFTER=${AWS_ROLE_ARN:-gone}"']),
        env={**shell, "KEEP_ME": "kept"})
    assert out.returncode == 0 and "CHECK_OK" in out.stdout, out.stderr
    seen = out.stdout.split("DOCKER ", 1)[1].split("AFTER=", 1)[0]
    assert "KEEP_ME=kept" in seen and "AJNA_BIND_ADDR=127.0.0.1" in seen
    for name in shell:
        assert f"{name}=" not in seen, name
    assert "AFTER=from-the-shell" in out.stdout, "the developer's own shell keeps its settings"
    assert not any(name in out.stderr for name in shell)


def test_the_compose_hands_no_host_aws_setting_to_the_backend():
    compose = (ROOT / "docker-compose.local.yml").read_text()
    assert not re.search(r"\$\{?AWS_", compose) and ".aws:" not in compose
    assert not re.search(r"^\s+- AWS_[A-Z_]+\s*$", compose, re.M)


def test_the_session_file_is_owner_only_before_it_has_its_name():
    """The SDK refuses a session file that is not 0600: the mode is set on the .part file."""
    put = re.search(r"^_platform_put\(\) \{\n.*?^\}\n", (ROOT / "dev_platform.sh").read_text(), re.M | re.S).group(0)
    assert put.index("umask 077") < put.index(".part") < put.index("mv ")


# ── the final relay contract (2b): typed match number, revoke answer, more refusal lines ──────
def test_the_terminal_tells_the_developer_to_type_the_number_and_never_a_number_from_someone(tmp_path, relay):
    r = relay(_pair_plan(_answer(_blob()), "p" * 32, states=()))
    out = harness(tmp_path, "\n".join([use_stub(r.port), "DEV_SESSION_POLL_S=0", "_dev_open() { :; }", "dev_session_pair"]))
    assert "123-456" in out.stdout
    assert "Type this number in the browser page that opens. Never type a number someone sent you." in out.stdout
    assert "ONLY if it shows" not in out.stdout


@pytest.mark.parametrize("code,status", [("match_wrong", 409), ("pairing_unknown", 404)])
def test_a_pairing_that_ended_says_to_start_again(tmp_path, relay, code, status):
    plan = _pair_plan({}, "p" * 32)
    r = relay({**plan, f"{RELAY}/pair/status": [[200, {"state": "started"}], [status, {"code": code, "error": "x"}]]})
    out = harness(tmp_path, "\n".join([use_stub(r.port), "DEV_SESSION_POLL_S=0", "_dev_open() { :; }",
                                       "dev_session_pair && echo PAIRED"]))
    assert "PAIRED" not in out.stdout and code in out.stderr
    assert "this pairing has ended" in out.stderr and f"./dev.sh start --developer={DOOR} again" in out.stderr


def test_a_revoke_that_ended_nothing_gives_one_warning_line(tmp_path, relay):
    r = relay({f"{RELAY}/revoke": [[200, {"revoked": False}]]})
    out = harness(tmp_path, "\n".join([use_stub(r.port), f"_dev_blob_write '{_blob()}'", "_dev_end_stored"]))
    lines = [x for x in out.stderr.splitlines() if "WARN" in x]
    assert len(lines) == 1 and "ends at the session's end or when this computer is removed in the portal (My account → Computers)" in lines[0]
    assert not (key_file(tmp_path).parent / "acme.devs.blob").exists()


@pytest.mark.parametrize("answer", [{}, {"revoked": True}])
def test_a_confirmed_revoke_gives_no_warning(tmp_path, relay, answer):
    r = relay({f"{RELAY}/revoke": [[200, answer]]})
    out = harness(tmp_path, "\n".join([use_stub(r.port), f"_dev_blob_write '{_blob()}'", "_dev_end_stored"]))
    assert "WARN" not in out.stderr and len(r.requests()) == 1


MORE_LINES = [("dev_door_refused", "is not a developer door of acme"),
              ("dev_org_not_ready", "local development is not on for the organisation devs. An owner of that organisation can ask the platform team to turn it on"),
              ("env_mismatch", "is not the dev environment"),
              ("dev_store_not_atomic", "Tell the platform operator"),
              ("dev_sessions_unavailable", "Tell the platform operator"),
              ("relay_proof_rate_limited", "Wait a minute"),
              ("dev_rate_limited", "Wait a minute")]


@pytest.mark.parametrize("code,words", MORE_LINES)
def test_each_pass_through_refusal_has_its_own_line(tmp_path, code, words):
    out = harness(tmp_path, f'dev_session_door "{DOOR}"; DEV_HTTP_STATUS=403; _dev_refusal_line {code}')
    (line,) = out.stdout.splitlines()
    assert code in line and words in line and "the relay refused the request" not in line


@pytest.mark.parametrize("body,seconds", [('{"code":"dev_rate_limited","retry_after":7}', "7"),
                                          ('{"code":"dev_rate_limited"}', "5"),
                                          ('{"code":"dev_rate_limited","retry_after":99999}', "5"),
                                          ('{"code":"dev_rate_limited","retry_after":"7; rm"}', "5"),
                                          ('{"code":"dev_rate_limited","retry_after":0}', "5")])
def test_the_wait_after_a_rate_limit_is_the_relays_number_when_it_is_a_sane_one(tmp_path, body, seconds):
    out = harness(tmp_path, "DEV_HTTP_BODY=\"$BODY\"; _dev_wait_after_limit", env={"BODY": body})
    assert out.stdout.strip() == seconds


def test_a_rate_limited_pairing_poll_waits_and_goes_on(tmp_path, relay):
    blob = _blob()
    plan = _pair_plan(_answer(blob), "p" * 32, states=())
    r = relay({**plan, f"{RELAY}/pair/status": [[429, {"code": "dev_rate_limited", "retry_after": 1}], [200, _answer(blob)]]})
    out = harness(tmp_path, "\n".join([use_stub(r.port), "DEV_SESSION_POLL_S=0", "_dev_open() { :; }",
                                       "dev_session_pair && echo PAIRED"]))
    assert "PAIRED" in out.stdout, out.stderr
    assert len(r.requests(f"{RELAY}/pair/status")) == 2


def test_the_refresher_waits_the_relays_time_after_a_rate_limit(tmp_path, relay):
    blobs = [_blob(), _blob()]
    r = relay({f"{RELAY}/token": [[429, {"code": "dev_rate_limited", "retry_after": 1}], [200, _answer(blobs[1])],
                                  [401, {"code": "session_expired", "error": "x"}]]})
    out = harness(tmp_path, "\n".join([
        use_stub(r.port), "DEV_SESSION_REFRESH_S=0", f"_dev_blob_write '{blobs[0]}'", "docker() { :; }",
        'sleep() { echo "SLEEP $1"; }', f"DEV_SESSION_EXP={int(time.time()) + 3600}", "dev_session_loop"]))
    assert [x for x in out.stdout.splitlines() if x.startswith("SLEEP")][:3] == ["SLEEP 0", "SLEEP 1", "SLEEP 0"]
    assert [json.loads(q["body"])["blob"] for q in r.requests(f"{RELAY}/token")] == [blobs[0], blobs[0], blobs[1]]


def test_each_file_of_the_developer_mode_is_under_the_size_limit():
    for f in (SESSION_SH, SESSION_LIB):
        assert len(f.read_text().splitlines()) <= 800, f.name


# ── the door is the developer's own: no committed door, free ports, a private local host name ──
STALE_DOOR_FILE = Path(".ajna") / "dev-door"
#: A real host label where the organisation goes: a door that names an organisation.
_ORG_DOOR = r"https://[a-z0-9][a-z0-9-]*\.[a-z0-9][a-z0-9-]*\."


#: A door file that points at nothing: still a door file of an older template.
DANGLING = object()
ACTIVE_MARKER = Path(".local") / "dev-session.active"


def _start(tmp_path: Path, args: str = "--developer", *, zone: str = "zone-a5t.example",
           stale: str | object | None = None, command: str = "start", active: bool = False):
    """./dev.sh COMMAND ARGS in a fresh checkout of app `acme`, with a fake for every network program."""
    repo, bin_dir, log = _fresh_checkout(tmp_path)
    (repo / ".ajna" / "dev-door-zones").write_bytes(f"# the zones\n{zone}\n".encode())
    if stale is DANGLING:
        (repo / STALE_DOOR_FILE).symlink_to(repo / "no-such-file-a5t")
    elif stale is not None:
        (repo / STALE_DOOR_FILE).write_text(stale, encoding="utf-8")
    if active:
        (repo / ACTIVE_MARKER).parent.mkdir()
        (repo / ACTIVE_MARKER).write_text("https://org-a5t.acme.zone-a5t.example\n", encoding="utf-8")
    (tmp_path / "home").mkdir()
    env = {"PATH": f"{bin_dir}:{os.environ['PATH']}", "HOME": str(tmp_path / "home"),
           "XDG_CONFIG_HOME": str(tmp_path / "cfg"), "TERM": "dumb"}
    got = subprocess.run([BASH, str(repo / "dev.sh"), command, *args.split()], capture_output=True, text=True,
                         timeout=60, env=env, cwd=repo, check=False)
    return got, log


def _nothing_started(tmp_path: Path, log: Path) -> bool:
    return not log.exists() and not key_file(tmp_path).exists()


@pytest.mark.parametrize("args", ["--developer", "--developer=", "--developer ui"])
def test_a_plain_developer_start_is_refused_by_name_before_any_sign_in(tmp_path, args):
    got, log = _start(tmp_path, args)
    assert got.returncode == 1, got.stdout + got.stderr
    assert "DEVELOPER_DOOR_REQUIRED" in got.stderr and "nothing started" in got.stderr
    assert _nothing_started(tmp_path, log), log.read_text() if log.exists() else ""


def test_the_refusal_names_the_app_and_the_zone_of_the_repo_and_no_organisation(tmp_path):
    got, _ = _start(tmp_path)
    address = "https://<your-organisation>.acme.zone-a5t.example"
    assert f"ibex login --door {address}" in got.stderr                 # app: .ajna/app-name; zone: the zones file
    assert "ibex dev start --developer" in got.stderr and "./dev.sh start --developer=<that address>" in got.stderr
    assert f"the address you open this app at in your browser, {address}; refused" in got.stderr
    assert "portal" not in got.stderr and "Computers" not in got.stderr    # true today: no screen shows it yet
    assert not re.search(_ORG_DOOR, got.stderr), got.stderr
    lines = [re.sub(r"\x1b\[[0-9;]*m", "", x) for x in got.stderr.splitlines() if x.strip()]
    assert len(lines) == 3 and all(len(x) <= 120 for x in lines[1:]), lines   # the code line and two short lines
    assert lines[1].startswith("  Run: ") and lines[2].startswith("  Or:  ")


def test_the_refusal_lists_every_zone_when_the_repo_has_more_than_one(tmp_path):
    got, _ = _start(tmp_path, zone="zone-a5t.example\nother-a5t.example")
    lines = got.stderr.splitlines()
    assert len(lines) == 4 and "https://<your-organisation>.acme.<zone>" in lines[0]
    assert "ibex login --door https://<your-organisation>.acme.<zone> " in lines[1]
    # The list has its own line: never inside a line that the developer copies.
    assert not any("zone-a5t.example" in x for x in lines[:3])
    assert lines[3].endswith("zone-a5t.example, other-a5t.example")


@pytest.mark.parametrize("zone", ["zone-a5t.example\r", "zone-a5t.example  ", "zone-a5t.example \t\r"])
def test_a_zone_line_with_a_carriage_return_or_trailing_spaces_is_read(tmp_path, zone):
    got, _ = _start(tmp_path, zone=zone)
    assert "https://<your-organisation>.acme.zone-a5t.example; refused" in got.stderr, got.stderr
    assert "\r" not in got.stderr
    out = harness(tmp_path, "\n".join([f"printf 'example.test{zone[len('zone-a5t.example'):]}\\n' > \"$DEV_SESSION_ZONES_FILE\"",
                                       f'dev_session_door "{DOOR}" && echo OK']))
    assert "OK" in out.stdout, out.stderr


@pytest.mark.parametrize("args", ["--developer", "--developer=", "--developer ui"])
def test_a_refused_restart_keeps_the_session_that_runs(tmp_path, args):
    got, log = _start(tmp_path, args, command="restart", active=True)
    assert got.returncode == 1 and "DEVELOPER_DOOR_REQUIRED" in got.stderr, got.stdout + got.stderr
    assert (tmp_path / "acme-backend" / ACTIVE_MARKER).is_file()      # nothing was stopped
    assert _nothing_started(tmp_path, log), log.read_text() if log.exists() else ""


def test_a_restart_with_a_stale_door_file_keeps_the_session_that_runs(tmp_path):
    got, log = _start(tmp_path, "--developer=https://org-a5t.acme.zone-a5t.example", command="restart",
                      active=True, stale="not-set\n")
    assert got.returncode == 1 and "DEVELOPER_DOOR_FILE_STALE" in got.stderr, got.stdout + got.stderr
    assert (tmp_path / "acme-backend" / ACTIVE_MARKER).is_file() and _nothing_started(tmp_path, log)


def test_a_repo_with_no_listed_zone_is_refused_by_that_name(tmp_path):
    got, log = _start(tmp_path, zone="# none")
    assert got.returncode == 1 and "DEV_DOOR_ZONE_REFUSED" in got.stderr and ".ajna/dev-door-zones" in got.stderr
    assert _nothing_started(tmp_path, log)


def test_a_typed_door_starts_as_before(tmp_path):
    got, log = _start(tmp_path, "--developer=https://org-a5t.acme.zone-a5t.example")
    out = got.stdout + got.stderr
    assert "DEVELOPER_DOOR" not in out, out
    assert log.exists() and log.read_text(encoding="utf-8").startswith("docker"), out   # the first network call


@pytest.mark.parametrize("args", ["--developer", "--developer=https://org-a5t.acme.zone-a5t.example"])
@pytest.mark.parametrize("stale", ["not-set\n", "https://org-a5t.acme.zone-a5t.example\n", "", DANGLING],
                         ids=["not-set", "a-door", "empty", "dangling-symlink"])
def test_a_door_file_of_an_older_template_is_refused_and_never_read(tmp_path, args, stale):
    got, log = _start(tmp_path, args, stale=stale)
    assert got.returncode == 1, got.stdout + got.stderr
    assert "DEVELOPER_DOOR_FILE_STALE" in got.stderr and str(STALE_DOOR_FILE) in got.stderr
    assert "no longer read" in got.stderr and "delete" in got.stderr.lower()
    assert _nothing_started(tmp_path, log)


def test_no_code_of_the_developer_mode_reads_a_door_file():
    text = session_text() + DEV_SH.read_text()
    for gone in ("_dev_default_door", "DEV_SESSION_DOOR_FILE", "DEV_DOOR_NOT_SET", "DEV_SESSION_DOOR_NOT_SET"):
        assert gone not in text, gone
    # The one mention left is the refusal of a file that is still there (an existence test, no read).
    uses = [x for x in text.splitlines() if "DEV_SESSION_STALE_DOOR_FILE" in x and not x.lstrip().startswith("#")]
    assert uses and not any(re.search(r"(cat|read|<|\.)\s.*DEV_SESSION_STALE_DOOR_FILE", x) for x in uses), uses


def test_the_template_ships_no_door_file():
    assert not (ROOT / STALE_DOOR_FILE).exists()


def _tracked_files() -> list[Path]:
    out = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-z"], capture_output=True, check=False)
    if out.returncode != 0:
        pytest.skip("not a git checkout: there is no list of tracked files")
    return [ROOT / name for name in out.stdout.decode("utf-8").split("\0") if name]


def test_no_tracked_file_holds_a_full_developer_door():
    zones = [x for x in (ROOT / ".ajna" / "dev-door-zones").read_text().splitlines() if x and not x.startswith("#")]
    door = re.compile(_ORG_DOOR + "(" + "|".join(re.escape(z) for z in zones) + r")(?![a-z0-9.-])")
    hits = []
    for path in _tracked_files():
        if not path.is_file():
            continue    # deleted in the work tree, not committed yet
        text = path.read_text(encoding="utf-8", errors="ignore")
        if door.search(text):
            hits.append(str(path.relative_to(ROOT)))
    assert hits == []


def test_dev_sh_takes_developer_with_and_without_a_door():
    start = _dev_function("cmd_start")
    assert "--developer=*) developer=" in start and "--developer) developer_flag=1" in start
    restart = _dev_function("cmd_restart")
    assert "--developer=*) developer=" in restart and "--developer) developer_flag=1" in restart
    assert restart.index("dev_session_door_given") < restart.index("cmd_stop")     # refuse before the stop


def test_a_start_picks_free_ports_when_the_usual_ones_are_in_use_and_says_so(tmp_path, relay):
    busy = relay({}).port
    out = harness(tmp_path, "\n".join([
        f'dev_session_door "{DOOR}"', f"DEV_SESSION_DEFAULT_PORT_BACKEND={busy}", "docker() { :; }",
        '_dev_pick_ports && echo "PORTS=$PORT_BACKEND,$PORT_UI"',
        'PORT_BACKEND=; PORT_UI=; dev_session_ports && echo "AGAIN=$PORT_BACKEND,$PORT_UI"']))
    assert out.returncode == 0, out.stderr
    backend, ui = out.stdout.split("PORTS=", 1)[1].splitlines()[0].split(",")
    assert int(backend) > busy and ui == "5173" and backend != ui
    assert f"backend {backend}" in out.stdout and "in use" in out.stdout
    assert f"AGAIN={backend},{ui}" in out.stdout, "the same ports for the life of this start"


def test_free_usual_ports_are_taken_without_a_word(tmp_path):
    out = harness(tmp_path, "\n".join([f'dev_session_door "{DOOR}"', "docker() { :; }", "_dev_port_busy() { return 1; }",
                                       '_dev_pick_ports && echo "PORTS=$PORT_BACKEND,$PORT_UI"']))
    assert out.stdout.strip() == "PORTS=8000,5173"


def test_the_developers_own_ports_are_used_as_they_are(tmp_path):
    out = harness(tmp_path, "\n".join([f'dev_session_door "{DOOR}"', "docker() { :; }", "_dev_port_busy() { return 0; }",
                                       '_dev_pick_ports && echo "PORTS=$PORT_BACKEND,$PORT_UI"']),
                  env={"AJNA_DEV_PORT_BACKEND": "8010", "AJNA_DEV_PORT_UI": "5180"})
    assert "PORTS=8010,5180" in out.stdout, out.stderr


def test_a_running_checkout_keeps_its_ports_and_a_stopped_one_picks_again(tmp_path):
    body = [f'dev_session_door "{DOOR}"', 'mkdir -p "$SCRIPT_DIR/.local"; echo "8044 5199" > "$DEV_SESSION_PORTS_FILE"',
            "_dev_port_busy() { return 1; }"]
    running = harness(tmp_path, "\n".join(body + ['docker() { case "$*" in ps*) echo cid ;; esac; }',
                                                  '_dev_pick_ports && echo "PORTS=$PORT_BACKEND,$PORT_UI"']))
    assert "PORTS=8044,5199" in running.stdout, running.stderr
    stopped = harness(tmp_path, "\n".join(body + ["docker() { :; }", '_dev_pick_ports && echo "PORTS=$PORT_BACKEND,$PORT_UI"']))
    assert "PORTS=8000,5173" in stopped.stdout, stopped.stderr


def test_each_start_has_a_new_local_host_name_and_the_start_keeps_it(tmp_path):
    out = harness(tmp_path, "\n".join([f'dev_session_door "{DOOR}"', "_dev_local_new", 'echo "A=$(_dev_local_host)"',
                                       'echo "A2=$(_dev_local_host)"', "_dev_local_new", 'echo "B=$(_dev_local_host)"']))
    got = dict(x.split("=", 1) for x in out.stdout.splitlines() if "=" in x)
    assert re.fullmatch(r"devs\.acme-[0-9a-f]{16}\.localhost", got["A"]) and got["A"] == got["A2"] != got["B"]


@pytest.mark.parametrize("stored", [None, "", "xyz", "0123456789abcdef.evil.test", "0123456789ABCDEF"])
def test_a_local_host_file_that_is_not_this_modes_is_not_used(tmp_path, stored):
    make = "" if stored is None else f'mkdir -p "$SCRIPT_DIR/.local"; printf "%s\\n" "{stored}" > "$DEV_SESSION_LOCAL_FILE"'
    out = harness(tmp_path, "\n".join([f'dev_session_door "{DOOR}"', make, '_dev_local_host && echo USED']))
    assert "USED" not in out.stdout


def test_a_machine_list_in_an_answer_is_refused_whole(tmp_path, relay):
    """The contract has no machines key in an answer, and the SDK refuses a session file with
    one: such an answer is not used at all."""
    r = relay({f"{RELAY}/token": [[200, _answer(_blob(), machines=[{"label": "x", "fp_tail": "0a1b2c3d"}])]]})
    out = harness(tmp_path, "\n".join([use_stub(r.port), f"_dev_blob_write '{_blob()}'",
                                       'dev_session_token || echo "RC=$?"']))
    assert "RC=" in out.stdout and "DEV_ANSWER_MALFORMED" in out.stderr and "machines" in out.stderr
    assert "machines registered" not in session_text()


def test_a_pairing_waits_five_minutes_and_says_so(tmp_path, relay):
    r = relay(_pair_plan(_answer(_blob()), "p" * 32, states=()))
    out = harness(tmp_path, "\n".join([use_stub(r.port), "DEV_SESSION_POLL_S=0", "_dev_open() { :; }",
                                       'echo "WAIT=$DEV_SESSION_PAIR_WAIT_S"', "dev_session_pair"]))
    assert "WAIT=300" in out.stdout and "You have 5 minutes." in out.stdout, out.stderr


@pytest.mark.parametrize("code,words", [
    ("dev_notice_unavailable", "developer access is not ready: the operator must set up mail"),
    ("dev_signature_invalid", "this computer is not registered or its key changed")])
def test_the_review_refusals_have_their_own_lines(tmp_path, code, words):
    out = harness(tmp_path, f'dev_session_door "{DOOR}"; DEV_HTTP_STATUS=401; _dev_refusal_line {code}')
    (line,) = out.stdout.splitlines()
    assert code in line and words in line and f"./dev.sh start --developer={DOOR} again" in line


def test_a_key_the_cockpit_does_not_know_ends_the_stored_session_and_the_next_start_pairs(tmp_path, relay):
    r = relay({**_pair_plan(_answer(_blob()), "p" * 32, states=()),
               f"{RELAY}/token": [[401, {"code": "dev_signature_invalid", "error": "x"}]]})
    body = [use_stub(r.port), "DEV_SESSION_POLL_S=0", "_dev_open() { :; }", f"_dev_blob_write '{_blob()}'", _LIVE_LOOP,
            'dev_session_obtain && echo OBTAINED; kill "$loop"']
    out = harness(tmp_path, "\n".join(body))
    assert "OBTAINED" in out.stdout and r.requests(f"{RELAY}/pair/start"), out.stderr


def test_auth_mode_is_a_refused_env_name(tmp_path):
    (tmp_path / "repo").mkdir()
    (tmp_path / "repo" / ".env").write_text("APP_NAME=acme\nAUTH_MODE=cognito\n")
    out = harness(tmp_path, "dev_session_env_check && echo OK")
    assert "OK" not in out.stdout and "DEV_ENV_HAS_APP_IDENTITY" in out.stderr and "AUTH_MODE" in out.stderr


_ORIGIN_HOST = r"[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?"     # the SDK guard's rule for a host


def test_the_allowed_origin_is_one_exact_lower_case_origin_with_its_port(tmp_path, relay):
    """The SDK guard compares the Origin header to AJNA_DEV_ALLOWED_ORIGINS as a whole string:
    ONE origin, scheme + host + explicit port, lower case, no trailing slash; and it is the
    origin of the entry link of THIS start."""
    r = relay({f"{RELAY}/token": [[200, _answer(_blob())]]})
    out = harness(tmp_path, "\n".join([use_stub(r.port), f"_dev_blob_write '{_blob()}'", "dev_session_token",
                                       "_dev_local_new", "dev_session_write_overlay",
                                       'echo "HOST=$(_dev_local_host) PORT=$PORT_UI"']))
    assert out.returncode == 0, out.stderr
    text = (tmp_path / "repo" / ".local" / "dev-session.compose.yml").read_text()
    (value,) = re.findall(r'AJNA_DEV_ALLOWED_ORIGINS: "([^"]*)"', text)
    found = re.fullmatch(rf"http://({_ORIGIN_HOST}):([1-9][0-9]{{1,4}})", value)
    assert found and "," not in value and value == value.lower() and not value.endswith("/"), value
    assert f"HOST={found.group(1)} PORT={found.group(3)}" in out.stdout


@pytest.mark.parametrize("port", ["05173", "0080"])
def test_a_port_with_a_leading_zero_is_refused(tmp_path, port):
    """A browser writes the port of an origin without leading zeros: such a setting could never
    equal the Origin header."""
    out = harness(tmp_path, "\n".join([f'dev_session_door "{DOOR}"', "docker() { :; }", "_dev_port_busy() { return 1; }",
                                       "_dev_pick_ports && echo OK"]),
                  env={"AJNA_DEV_PORT_BACKEND": "8010", "AJNA_DEV_PORT_UI": port})
    assert "OK" not in out.stdout and "DEV_PORT_REFUSED" in out.stderr


@pytest.mark.parametrize("name", ["Acme", "my_app", "acme.x"])
def test_an_app_name_that_cannot_be_a_host_label_is_refused(tmp_path, name):
    out = harness(tmp_path, "kit_app() { echo " + name + '; }; dev_session_door "https://devs.' + name.lower() + '.example.test" && echo OK')
    assert "OK" not in out.stdout


def test_a_code_the_cockpit_removed_has_no_line_of_its_own(tmp_path):
    """signin_too_old is not in the final contract: no constant and no text for it."""
    assert "signin_too_old" not in session_text()


def test_the_retired_waiting_state_is_nowhere_and_is_not_a_known_state(tmp_path, relay):
    """No operator approves a machine: the state name is not in the scripts, and an answer with it
    is a malformed answer, not a wait."""
    retired = "machine" + "_pending"
    assert retired not in session_text() and "operator's approval" not in session_text()
    r = relay(_pair_plan({}, "p" * 32, states=(retired,)))
    out = harness(tmp_path, "\n".join([use_stub(r.port), "DEV_SESSION_POLL_S=0", "_dev_open() { :; }",
                                       "dev_session_pair"]))
    assert out.returncode != 0 and "DEV_ANSWER_MALFORMED" in out.stdout + out.stderr


@pytest.mark.parametrize("name", ["dev.sh", "dev_session.sh", "dev_session_lib.sh"])
def test_every_shell_file_of_the_start_parses(name):
    """A file that does not parse fails EVERY command of dev.sh, not one branch of it (2026-12-11:
    one missing quote in the help text, and no test ran dev.sh itself)."""
    got = subprocess.run([BASH, "-n", str(ROOT / name)], capture_output=True, text=True, check=False)
    assert got.returncode == 0, got.stderr[:300]


# ── 3b. the first handover at start: wait for the backend, never skip silently ─────────────────

_NO_BACKEND_STUB = ('_dev_own_backends() {{ local n; n=$(cat "{d}/tries" 2>/dev/null || echo 0); echo $((n + 1)) > "{d}/tries";'
                    ' [ "$n" -ge {after} ] && echo cid1; return 0; }};'
                    ' _dev_backends() {{ echo cid1; }};'
                    ' docker() {{ [ "$1" = inspect ] && echo "running 0"; return 0; }};'
                    ' DEV_SESSION_ANSWER=answer;'
                    ' _platform_put() {{ echo "PUT $1" >> "{d}/put.log"; }}')


def test_the_first_handover_refuses_by_name_when_no_backend_container_appears(tmp_path):
    out = harness(tmp_path, "\n".join(["DEV_SESSION_DELIVER_WAIT_S=2 DEV_SESSION_DELIVER_POLL_S=1",
                                       _NO_BACKEND_STUB.format(d=tmp_path, after=99),
                                       'dev_session_deliver_first; echo "RC=$?"']))
    assert "RC=0" not in out.stdout and "DEV_BACKEND_NOT_FOUND" in out.stderr
    assert "docker ps" in out.stderr and not (tmp_path / "put.log").exists()


def test_the_first_handover_waits_for_a_slow_backend_then_hands_the_session_over(tmp_path):
    out = harness(tmp_path, "\n".join(["DEV_SESSION_DELIVER_WAIT_S=10 DEV_SESSION_DELIVER_POLL_S=1",
                                       _NO_BACKEND_STUB.format(d=tmp_path, after=2),
                                       'dev_session_deliver_first; echo "RC=$?"']))
    assert "RC=0" in out.stdout, out.stderr
    assert (tmp_path / "put.log").read_text().strip() == "PUT cid1"


# ── 3c. the ui start never recreates the backend that holds the session ────────────────────────

def _start_body() -> str:
    text = (ROOT / "dev_session.sh").read_text()
    i = text.index("dev_session_start() {")
    return text[i:text.index("\n}\n", i)]


def test_the_ui_is_started_alone_so_the_backend_with_the_session_is_never_recreated():
    # An emulated arm64 build on an amd64 machine (2026-12-12) is not byte-identical, so a plain
    # `up -d --build` after the handover recreated the backend with an empty session folder.
    body = _start_body()
    ups = [line.strip() for line in body.splitlines() if "dev_session_dc up " in line]
    assert ups, body
    for line in ups:
        assert "--no-deps" in line, line
    assert sum("--no-deps backend" in u for u in ups) == 1
    assert all(u.split("||")[0].rstrip().endswith((" backend", " ui", " backend \\")) for u in ups), ups


# What dev_session_start needs around it, for a behaviour test of its paths (docker and compose
# are fakes that log; the door, the ports and the env checks are the real ones).
def _start_stubs(d) -> str:
    return "\n".join([
        f'mkdir -p "{d}/repo/ui/.git" "{d}/repo/.local"', 'UI_DIR="$SCRIPT_DIR/ui"',
        'check_docker() { :; }', 'ensure_ghcr_login() { :; }',
        f'dev_session_dc() {{ echo "DC $*" >> "{d}/dc.log"; }}',
        f'_platform_put() {{ echo "PUT $1" >> "{d}/put.log"; }}',
        f'docker() {{ echo "DOCKER $*" >> "{d}/docker.log"; return 1; }}',
    ])


def test_the_ui_alone_never_hands_a_session_over(tmp_path):
    """2026-12-12 review of #120: `start ui` handed over before any key or answer was loaded. It
    said a false "could not list the backend containers", and with an answer still empty it would
    have wiped the running backend's session. The ui alone never touches the backend."""
    body = "\n".join([_start_stubs(tmp_path), f'printf "%s\\n" "{DOOR}" > "$DEV_SESSION_ACTIVE_FILE"',
                      f'dev_session_start "{DOOR}" ui; echo "RC=$?"'])
    out = harness(tmp_path, body)
    assert "RC=0" in out.stdout, out.stdout + out.stderr
    assert (tmp_path / "dc.log").read_text().strip() == "DC up -d --build --no-deps ui"
    assert not (tmp_path / "put.log").exists()
    assert "could not list" not in out.stderr and "could not be handed" not in out.stderr


def test_a_handover_without_an_answer_is_refused_and_puts_nothing(tmp_path):
    out = harness(tmp_path, "\n".join([f'_platform_put() {{ echo "PUT $1" >> "{tmp_path}/put.log"; }}',
                                       '_dev_backends() { echo cid1; }', 'DEV_SESSION_ANSWER=""',
                                       'dev_session_deliver; echo "RC=$?"']))
    assert "RC=0" not in out.stdout and "DEV_SESSION_NO_ANSWER" in out.stderr
    assert not (tmp_path / "put.log").exists()


def test_the_full_start_hands_the_session_over_again_after_the_ui_start():
    body = _start_body()
    ui = body.index("--no-deps ui", body.index("dev_session_deliver_first"))
    assert "dev_session_deliver" in body[ui:]


# ── 3c'. two checkouts: the start waits on ITS OWN backend ─────────────────────────────────────

_TWO_CHECKOUTS = (
    'docker() {{ echo "DOCKER $*" >> "{d}/docker.log"; case "$*" in'
    ' *"label=com.docker.compose.project=$(_dev_project)"*) echo own1 ;;'
    ' "ps "*) printf "other1 acme-dev-00000000\\nown1 %s\\n" "$(_dev_project)" ;;'
    ' "inspect "*) echo "running healthy" ;;'
    ' esac; return 0; }}')


def test_with_two_checkouts_the_health_wait_inspects_this_checkouts_backend(tmp_path):
    out = harness(tmp_path, "\n".join([
        f'dev_session_door "{DOOR}"', "DEV_SESSION_FP=" + "a" * 64, "DEV_SESSION_HEALTH_POLL_S=1",
        _TWO_CHECKOUTS.format(d=tmp_path), 'dev_session_wait_healthy; echo "RC=$?"']))
    assert "RC=0" in out.stdout, out.stderr
    inspects = [x for x in (tmp_path / "docker.log").read_text().splitlines() if x.startswith("DOCKER inspect")]
    assert inspects and all(x.endswith(" own1") for x in inspects), inspects


def test_the_own_backends_filter_by_this_checkouts_compose_project(tmp_path):
    out = harness(tmp_path, "\n".join([
        f'dev_session_door "{DOOR}"', "DEV_SESSION_FP=" + "a" * 64,
        _TWO_CHECKOUTS.format(d=tmp_path), '_dev_own_backends']))
    assert out.stdout.split() == ["own1"], out.stdout + out.stderr


# ── 3c''. a backend that exits at start says its own error (DEV_SDK_TOO_OLD) ──────────────────

_EXITING = (
    'docker() {{ echo "DOCKER $*" >> "{d}/docker.log"; case "$1" in'
    ' inspect) echo "{state}" ;;'
    ' logs) echo "INFO: start"; echo "DEV_SDK_TOO_OLD: the image\x27s ajna-cloud SDK has no developer mode" >&2 ;;'
    ' esac; return 0; }}')


def test_the_first_handover_names_a_backend_that_keeps_exiting_with_its_last_error(tmp_path):
    out = harness(tmp_path, "\n".join([
        "DEV_SESSION_DELIVER_WAIT_S=4 DEV_SESSION_DELIVER_POLL_S=1", "DEV_SESSION_ANSWER=answer",
        '_dev_own_backends() { echo cid1; }', '_dev_backends() { echo cid1; }',
        f'_platform_put() {{ echo "PUT $1" >> "{tmp_path}/put.log"; }}',
        _EXITING.format(d=tmp_path, state="restarting 3"), 'dev_session_deliver_first; echo "RC=$?"']))
    assert "RC=0" not in out.stdout
    assert "DEV_BACKEND_EXITING" in out.stderr and "DEV_SDK_TOO_OLD" in out.stderr, out.stderr
    assert "INFO: start" not in out.stderr
    assert not (tmp_path / "put.log").exists()


def test_a_backend_that_stops_while_the_start_waits_shows_its_last_error(tmp_path):
    out = harness(tmp_path, "\n".join([
        "DEV_SESSION_HEALTH_WAIT_S=4 DEV_SESSION_HEALTH_POLL_S=1", '_dev_own_backends() { echo cid1; }',
        _EXITING.format(d=tmp_path, state="restarting "), 'dev_session_wait_healthy; echo "RC=$?"']))
    assert "RC=0" not in out.stdout
    assert "DEV_BACKEND_NOT_RUNNING" in out.stderr and "DEV_SDK_TOO_OLD" in out.stderr, out.stderr


# ── 3d. developer mode needs an SDK that has it ────────────────────────────────────────────────

DEVELOPER_SDK_FLOOR = (7, 3, 0)  # 7.2.0 added developer mode; 7.3.0 the session's cockpit_api_url


def test_the_local_base_image_carries_an_sdk_with_developer_mode():
    # 2026-12-12: the compose built on py312-7.0.0, whose SDK ignores AJNA_DEVELOPER_MODE, so the
    # backend read the kit's AJNA_SECRETS_ADAPTER=env and crashed ("no 'secrets' adapter 'env'").
    import re
    text = (ROOT / "docker-compose.local.yml").read_text()
    m = re.search(r"BASE_IMAGE: ghcr\.io/ajnacloud-ksj/ajna-lambda-base:py312-(\d+)\.(\d+)\.(\d+)", text)
    assert m, "the compose names no released base image"
    assert tuple(int(x) for x in m.groups()) >= DEVELOPER_SDK_FLOOR, m.group(0)


def test_developer_mode_refuses_by_name_an_image_without_it():
    text = (ROOT / "local_start.sh").read_text()
    i = text.index('if [ "${AJNA_DEVELOPER_MODE:-}" = "on" ]; then')
    block = text[i:text.index("\nfi\n", i)]
    # 7.3.0 (ajna-cloud-sdk #897): the guard checks COCKPIT_API_URL against the session's
    # cockpit_api_url. An older SDK takes the overlay's value unchecked, so the floor is 7.3.0.
    assert "from ajna_cloud.developer_guard import COCKPIT_MISMATCH" in block
    assert "import ajna_cloud.developer_bricks" not in block
    assert "DEV_SDK_TOO_OLD" in block and "needs 7.3.0 or later" in block
    assert block.index("DEV_SDK_TOO_OLD") < block.index("dev_session_wait")


# ── 3e. the ui starts and the page opens only once the backend is healthy ──────────────────────

# docker inspect answers "<State.Status> <Health.Status>", one line per call, from a list.
_HEALTH_STUB = ('_dev_own_backends() {{ echo cid1; }};'
                ' docker() {{ [ "$1" = inspect ] || return 0;'
                ' local n; n=$(cat "{d}/n" 2>/dev/null || echo 0); echo $((n + 1)) > "{d}/n";'
                ' sed -n "$((n + 1))p" "{d}/states" | grep . || tail -n 1 "{d}/states"; }}')


def _health(tmp_path, states, wait=6):
    (tmp_path / "states").write_text("\n".join(states) + "\n")
    return harness(tmp_path, "\n".join([f"DEV_SESSION_HEALTH_WAIT_S={wait} DEV_SESSION_HEALTH_POLL_S=1",
                                        _HEALTH_STUB.format(d=tmp_path),
                                        'dev_session_wait_healthy; echo "RC=$?"']))


def test_it_waits_for_a_slow_backend_to_become_healthy(tmp_path):
    # 2026-12-12: an emulated backend was still starting when the page opened (ECONNREFUSED).
    out = _health(tmp_path, ["running starting", "running starting", "running healthy"])
    assert "RC=0" in out.stdout, out.stderr


def test_it_stops_at_once_by_name_when_the_backend_is_not_running(tmp_path):
    out = _health(tmp_path, ["restarting ", "restarting "], wait=30)
    assert "RC=0" not in out.stdout and "DEV_BACKEND_NOT_RUNNING" in out.stderr
    assert "./dev.sh logs backend" in out.stderr
    assert int((tmp_path / "n").read_text()) == 1


def test_it_refuses_by_name_when_the_backend_never_becomes_healthy(tmp_path):
    out = _health(tmp_path, ["running starting"], wait=2)
    assert "RC=0" not in out.stdout and "DEV_BACKEND_NOT_HEALTHY" in out.stderr
    assert "./dev.sh logs backend" in out.stderr


def test_the_start_waits_for_health_after_the_handover_and_before_the_ui():
    body = _start_body()
    handover = body.index("dev_session_deliver_first")
    healthy = body.index("dev_session_wait_healthy")
    assert handover < healthy < body.index("--no-deps ui", handover)


# ── the cockpit address: the relay's answer is its one source ──────────────────────────────────

def _take(tmp_path, relay, answer, *more):
    r = relay({f"{RELAY}/token": [[200, answer]]})
    return harness(tmp_path, "\n".join([use_stub(r.port), f"_dev_blob_write '{_blob()}'", *more]))


def test_the_answers_cockpit_address_is_kept_for_the_overlay_and_the_container(tmp_path, relay):
    out = _take(tmp_path, relay, _answer(_blob()), "dev_session_token",
                'echo "COCKPIT=$DEV_SESSION_COCKPIT_URL"', 'echo "ANSWER=$DEV_SESSION_ANSWER"')
    assert out.returncode == 0, out.stderr
    assert f"COCKPIT={COCKPIT_URL}\n" in out.stdout
    assert f'"cockpit_api_url":"{COCKPIT_URL}"' in out.stdout.replace(": ", ":")    # the file's field


def test_an_answer_without_the_cockpit_address_is_refused_by_name_and_keeps_nothing(tmp_path, relay):
    answer = _answer(_blob())
    del answer["cockpit_api_url"]
    out = _take(tmp_path, relay, answer, 'dev_session_token || echo "RC=$?"',
                'echo "COCKPIT=[$DEV_SESSION_COCKPIT_URL] ANSWER=[$DEV_SESSION_ANSWER]"')
    assert "RC=3" in out.stdout and "DEV_ANSWER_MALFORMED" in out.stderr
    assert "COCKPIT=[] ANSWER=[]" in out.stdout


def test_a_cockpit_address_outside_the_doors_zone_is_refused_by_name_and_keeps_nothing(tmp_path, relay):
    out = _take(tmp_path, relay, _answer(_blob(), cockpit_api_url="https://cockpit.evil.test/api"),
                'dev_session_token || echo "RC=$?"', 'echo "COCKPIT=[$DEV_SESSION_COCKPIT_URL] ANSWER=[$DEV_SESSION_ANSWER]"')
    assert "RC=3" in out.stdout and "DEV_COCKPIT_URL_REFUSED" in out.stderr
    assert "COCKPIT=[] ANSWER=[]" in out.stdout


def test_the_overlay_sets_the_cockpit_address_that_the_app_env_file_would_lose_to(tmp_path, relay):
    """Compose: `environment:` of an override wins over `env_file:`, so the kit's .env value
    (https://cockpit.localtest.me) cannot reach the developer backend."""
    (tmp_path / "repo").mkdir()
    (tmp_path / "repo" / ".env").write_text("APP_NAME=acme\nCOCKPIT_API_URL=https://cockpit.localtest.me\n")
    out = _take(tmp_path, relay, _answer(_blob()), "dev_session_token", "_dev_local_new", "dev_session_write_overlay")
    assert out.returncode == 0, out.stderr
    text = (tmp_path / "repo" / ".local" / "dev-session.compose.yml").read_text()
    assert text.count("COCKPIT_API_URL") == 1 and "localtest.me" not in text
    assert f'      COCKPIT_API_URL: "{COCKPIT_URL}"\n' in text
    assert text.index("    environment:") < text.index("COCKPIT_API_URL") < text.index("    labels:")


def test_a_renewal_with_another_cockpit_address_warns_by_name_and_rewrites_nothing(tmp_path, relay):
    r = relay({f"{RELAY}/token": [[200, _answer(_blob())],
                                  [200, _answer(_blob(), cockpit_api_url="https://cockpit2.example.test/api")]]})
    out = harness(tmp_path, "\n".join([use_stub(r.port), f"_dev_blob_write '{_blob()}'", "dev_session_token",
                                       "_dev_local_new", "dev_session_write_overlay", "dev_session_token",
                                       'echo "RC=$?"']))
    assert "RC=0" in out.stdout, out.stderr
    assert "DEV_COCKPIT_URL_CHANGED" in out.stderr and "./dev.sh stop" in out.stderr
    assert COCKPIT_URL not in out.stderr and "cockpit2" not in out.stderr          # names, never values
    text = (tmp_path / "repo" / ".local" / "dev-session.compose.yml").read_text()
    assert f'COCKPIT_API_URL: "{COCKPIT_URL}"' in text and "cockpit2" not in text


def test_a_renewal_with_the_same_cockpit_address_says_nothing(tmp_path, relay):
    r = relay({f"{RELAY}/token": [[200, _answer(_blob())]]})
    out = harness(tmp_path, "\n".join([use_stub(r.port), f"_dev_blob_write '{_blob()}'", "dev_session_token",
                                       "_dev_local_new", "dev_session_write_overlay", "dev_session_token", 'echo "RC=$?"']))
    assert "RC=0" in out.stdout and "DEV_COCKPIT_URL_CHANGED" not in out.stderr
