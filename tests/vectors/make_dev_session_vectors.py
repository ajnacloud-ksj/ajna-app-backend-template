#!/usr/bin/env python3
"""Make tests/vectors/dev_session_signed_request.json: the shared test vectors of the developer
session's signed request (spec 3.4). The cockpit and the SDK copy the JSON file and check their
own canonical string and signature check against it.

Run by hand, from the template's root, only when the format changes:
    python3 tests/vectors/make_dev_session_vectors.py
A new P-256 key is made for the run and deleted after it: the file holds the PUBLIC key and
signatures only. The canonical strings and the signatures come from the real dev_session.sh.
"""
from __future__ import annotations

import base64
import hashlib
import json
import secrets
import subprocess
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
OUT = HERE / "dev_session_signed_request.json"
HOST = "devs.acme.example.test"
RELAY = "/api/v1/dev/relay"
TS = "1765400000"


def _run(*args: str, stdin: bytes | None = None) -> bytes:
    return subprocess.run(list(args), input=stdin, capture_output=True, check=True, timeout=30).stdout


def _canonical(method: str, host: str, path: str, ts: str, nonce: str, fp: str, body: bytes) -> bytes:
    """The real shell function's output."""
    script = (f'SCRIPT_DIR=/nonexistent; . "{ROOT}/dev_session.sh"; '
              'dev_session_canonical "$@"')
    return _run("bash", "-c", script, "bash", method, host, path, ts, nonce, fp, hashlib.sha256(body).hexdigest())


def _vector(name: str, key: Path, fp: str, *, path: str, body: bytes, note: str,
            host: str = HOST, signed: dict | None = None) -> dict:
    nonce = secrets.token_hex(16)
    fields = {"method": "POST", "host": host, "path": path, "ts": TS, "nonce": nonce, "fp": fp, "body": body}
    text = _canonical(**fields)
    signed_text = _canonical(**{**fields, **signed}) if signed else text
    sig = _run("openssl", "dgst", "-sha256", "-sign", str(key), stdin=signed_text)
    vector = {"name": name, "note": note, "valid": signed is None, "method": "POST", "host": host, "path": path,
              "ts": TS, "nonce": nonce, "fp": fp, "body_b64": base64.b64encode(body).decode(),
              "body_sha256": hashlib.sha256(body).hexdigest(), "canonical": text.decode(),
              "sig_b64": base64.b64encode(sig).decode()}
    if signed:
        vector["signed_canonical"] = signed_text.decode()
    return vector


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        key = Path(tmp) / "key.pem"
        _run("openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(key))
        public = _run("openssl", "ec", "-in", str(key), "-pubout").decode()
        fp = hashlib.sha256(_run("openssl", "ec", "-in", str(key), "-pubout", "-outform", "DER")).hexdigest()
        blob = "v1.k1." + secrets.token_urlsafe(12) + "." + secrets.token_urlsafe(48)
        token_body = json.dumps({"blob": blob}, separators=(",", ":")).encode()
        vectors = [
            _vector("token", key, fp, path=f"{RELAY}/token", body=token_body, note="a token request"),
            _vector("pair-status", key, fp, path=f"{RELAY}/pair/status",
                    body=json.dumps({"pairing_id": secrets.token_urlsafe(32)}, separators=(",", ":")).encode(),
                    note="a pairing poll"),
            _vector("empty-body", key, fp, path=f"{RELAY}/revoke", body=b"",
                    note="an empty body: its hash is the SHA-256 of zero bytes"),
            _vector("utf8-body", key, fp, path=f"{RELAY}/pair/start",
                    body='{"label":"münchen/Darwin"}'.encode("utf-8"),
                    note="the hash is of the exact body bytes (UTF-8), not of a parsed form"),
            _vector("tampered-body", key, fp, path=f"{RELAY}/token", body=token_body + b" ",
                    signed={"body": token_body}, note="INVALID: one more byte in the body than was signed"),
            _vector("other-path", key, fp, path=f"{RELAY}/token", body=token_body,
                    signed={"path": f"{RELAY}/revoke"}, note="INVALID: signed for another path"),
            _vector("other-host", key, fp, path=f"{RELAY}/token", body=token_body,
                    signed={"host": "devs.other.example.test"}, note="INVALID: signed for another door"),
            _vector("other-ts", key, fp, path=f"{RELAY}/token", body=token_body,
                    signed={"ts": str(int(TS) + 1)}, note="INVALID: signed with another time"),
        ]
    OUT.write_text(json.dumps({
        "format": "AJNA-DEV-REQ-V1",
        "about": ("Developer session signed request (developer-session-spec.md 3.4). canonical = the 8 "
                  "fields format, method, host, path, ts, nonce, fp, body_sha256 joined by \\n, UTF-8, no "
                  "last newline. sig_b64 = base64 of a DER ECDSA P-256 SHA-256 signature. valid=true: the "
                  "signature verifies over canonical under public_key_pem. valid=false: it does NOT (it is a "
                  "real signature of signed_canonical). fp = hex SHA-256 of the DER SubjectPublicKeyInfo of "
                  "public_key_pem. Headers: X-Ajna-Dev-Key=fp, X-Ajna-Dev-Ts=ts, X-Ajna-Dev-Nonce=nonce, "
                  "X-Ajna-Dev-Sig=sig_b64."),
        "made_by": "ajna-app-backend-template tests/vectors/make_dev_session_vectors.py (dev_session.sh)",
        "public_key_pem": public,
        "vectors": vectors,
    }, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {OUT} ({len(vectors)} vectors)")


if __name__ == "__main__":
    main()
