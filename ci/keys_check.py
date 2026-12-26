#!/usr/bin/env python3
"""The keys check: settings and secrets reach the app by one door each, and a pull request adds
no new way around them.

THE STANDARD (docs/keys-plan-2026-12-25.md). Secrets come only from the SDK's
``get_secret("NAME")``, where they are used. Settings come only from ``src/config/settings.py``,
with a default. No .env, no ``os.environ`` for either. A library that wants a key gets it passed
in.

WHAT IS REFUSED. Only what this change ADDS against the base branch: an old finding that the
base already has is counted and printed as a number, never refused. A finding is new when the
whole repository has more of it than the whole base (counted per rule and name: the name read
or written, the secret's name, the key's hash; never the rest of the line). So a moved or
renamed file, code moved to another file, other line numbers and a changed default or argument
are not new; one more copy is. Of several same findings, the ones on the lines the change added
(git diff) are the new ones. Python is read as Python (``ast``), never as text.

* ``env`` (``src/``, except ``src/config/settings.py``): a use of ``os.environ``,
  ``os.environb``, ``os.getenv``, ``os.putenv`` or ``os.unsetenv`` (also through
  ``from os import ...`` and an alias). ALLOWED: a WRITE of a name listed in
  ``ci/keys_check.allow`` (``os.environ["N"] = ...``, ``os.environ.setdefault("N", ...)``,
  ``os.environ.pop("N", ...)``, ``del os.environ["N"]``, ``os.putenv("N", ...)``), for a library
  that reads only its environment. A read is never allowed.
* ``secret`` (``src/``): a secret read past ``get_secret``: a ``secretsmanager`` client, a
  ``get_secret_value`` or ``batch_get_secret_value`` call, a ``WithDecryption=True`` read, a
  call of ``hydrate_env_from_secrets`` or ``hydrate_env_from_ssm`` (they copy every key into the
  process environment), or a ``get_secret`` imported from anything but ``ajna_cloud``.
* ``dotenv`` (``src/``): an import of ``dotenv`` (a .env file read).
* ``file`` (every file of the repository, also one not yet added, never an ignored one): a file
  named ``.env`` or ``.env.<anything>``, an SSH key file (``id_rsa``, ``id_ecdsa``,
  ``id_ed25519``, ``id_dsa``), or a file that holds a PEM private key block.
* ``key`` (every ``.py`` file, tests and scripts too): a string that is certainly a real key,
  by its issuer's own prefix: an AWS access key id, a GitHub token, a Google API key, a Slack
  token or webhook, a Stripe live key, a Shopify token, an OpenAI or Anthropic key, a PEM
  private key. AWS's documented example key id is not a key, and neither is a fake one whose
  last 16 characters are one repeated character (``"AIza" + "A" * 35``, for a masking test).
  There is no guessing (no entropy rule). The value is never printed.

``src/`` is what the app's image runs (the Dockerfile copies ``src/``); tests, scripts and the
developer's start-up files are not the app, so ``env``, ``secret`` and ``dotenv`` do not read
them.

THE ALLOW LIST. ``ci/keys_check.allow``: one ``NAME  # reason`` per line (the library and why it
reads only its environment). No file is an empty list. A line with no reason is refused
(exit 2). A key is never on the list: a library that wants a key gets it passed in.

Every refusal names the file and the line and shows the correct line of code.

Usage, from the repository root::

    python ci/keys_check.py --base-ref origin/develop    # CI: the pull request's base branch
    python ci/keys_check.py --all                        # every finding, old ones too

Prints ``keys check: OK (...)`` and exits 0; or the refusals, each starting ``keys check: ``,
and exits 1. Exit 2: it cannot check (not a git checkout, no base, a Python file that does not
parse, a bad allow list). Exit 2 is never "OK".
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import os
import re
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Set, Tuple

APP_DIR = "src/"
SETTINGS_FILE = "src/config/settings.py"
ALLOW_FILE = "ci/keys_check.allow"
ENV, SECRET, DOTENV, FILE, KEY = "env", "secret", "dotenv", "file", "key"
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")

#: The issuers' own key formats. Each is certain: a prefix that only that issuer's keys have.
KEY_PATTERNS: Tuple[Tuple[str, "re.Pattern[str]"], ...] = tuple(
    (what, re.compile(pattern)) for what, pattern in (
        ("an AWS access key id", r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
        ("a GitHub token", r"\b(?:gh[pousr]_[A-Za-z0-9]{36}|github_pat_[A-Za-z0-9_]{80,})\b"),
        ("a Google API key", r"\bAIza[0-9A-Za-z_-]{35}(?![0-9A-Za-z_-])"),
        ("a Slack token or webhook", r"\bxox[abposr]-[0-9A-Za-z-]{20,}|"
                                     r"https://hooks\.slack\.com/services/T[0-9A-Z]+/B[0-9A-Z]+/"
                                     r"[0-9A-Za-z]{20,}"),
        ("a Stripe live key", r"\b(?:sk|rk)_live_[0-9A-Za-z]{20,}\b"),
        ("a Shopify token", r"\bshp(?:at|ss|ca|pa)_[0-9a-fA-F]{32}\b"),
        ("an OpenAI or Anthropic key", r"\bsk-(?:proj-|ant-api\d\d-)[0-9A-Za-z_-]{40,}"),
        ("a PEM private key", r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----\s*[0-9A-Za-z+/=\s]{64,}"),
    ))
#: AWS's documented example key id (docs and SDK tests): not a key.
NOT_KEYS = frozenset({"AKIAIOSFODNN7EXAMPLE"})
_PEM = re.compile(rb"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----\s*[0-9A-Za-z+/=\s]{64,}")
SSH_KEY_FILES = frozenset({"id_rsa", "id_dsa", "id_ecdsa", "id_ed25519"})

_ENV_ATTRS = frozenset({"environ", "environb", "getenv", "putenv", "unsetenv"})
_WRITE_METHODS = frozenset({"setdefault", "pop"})
#: Writes of many names at once: never allowed (write each listed name by itself).
_WHOLE_WRITES = frozenset({"update", "clear", "popitem"})
_HYDRATE = frozenset({"hydrate_env_from_secrets", "hydrate_env_from_ssm"})
_SECRET_CALLS = frozenset({"get_secret_value", "batch_get_secret_value"})
_SDK_MODULES = frozenset({"ajna_cloud", "ajna_cloud.secrets"})


class CannotCheck(Exception):
    """The check cannot run (exit 2)."""


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    rule: str
    #: What makes two findings of a file the same one (never a key's value: its hash).
    same: str
    #: What was found, in plain words (never a key's value).
    found: str
    #: The correct line(s) of code.
    correct: Tuple[str, ...]

    def text(self) -> str:
        head = f"keys check: {self.path}:{self.line}: {self.found}"
        return "\n".join([head] + [f"    correct: {line}" for line in self.correct])


def _fake(value: str) -> bool:
    """A made-up key: its last 16 characters are one character repeated (``"A" * 35``)."""
    tail = re.sub(r"\s", "", value)[-16:]
    return len(tail) == 16 and len(set(tail)) == 1


def _redact(text: str) -> str:
    for _what, pattern in KEY_PATTERNS:
        text = pattern.sub("<a key, not shown>", text)
    return text


def _code(node: ast.AST) -> str:
    code = _redact(ast.unparse(node))
    return code if len(code) <= 100 else code[:97] + "..."


def _literal(node: Optional[ast.AST]) -> Optional[str]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _name_node(node: ast.AST) -> ast.AST:
    """What names a finding: the key of ``os.environ[k]``; of a call, its ``SecretId``/``Name``
    (or ``service_name``) or else its first argument. Never the other arguments (a changed
    default or region is not new). With none of them: the expression itself."""
    if isinstance(node, ast.Subscript):
        return node.slice
    if isinstance(node, ast.Call):
        for kw in node.keywords:
            if kw.arg in ("SecretId", "Name", "Names", "SecretIdList", "service_name"):
                return kw.value
        if node.args:
            return node.args[0]
        return node.func
    return node


def _setting_lines(name: Optional[str]) -> Tuple[str, ...]:
    key = name or "NAME"
    field = (name or "name").lower()
    return (f'a secret:  get_secret("{key}")    # from ajna_cloud import get_secret',
            f"a setting: settings.config.{field}    # from src.config.settings import settings;"
            f" the field {field}, with a default, in {SETTINGS_FILE}")


def _secret_line(name: Optional[str] = None) -> str:
    return f'value = get_secret("{name or "NAME"}")    # from ajna_cloud import get_secret'


class _Visitor:
    """The findings of one parsed file."""

    def __init__(self, path: str, tree: ast.AST, allowed: Set[str]) -> None:
        self.path, self.tree, self.allowed = path, tree, allowed
        self.in_app = path.startswith(APP_DIR) and path.endswith(".py")
        self.env_rule = self.in_app and path != SETTINGS_FILE
        self.parent: Dict[ast.AST, ast.AST] = {}
        for node in ast.walk(tree):
            for child in ast.iter_child_nodes(node):
                self.parent[child] = node
        self.os_names = {"os"}
        #: Local name -> the os attribute it is (from os import environ as E).
        self.os_attrs: Dict[str, str] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "os" and alias.asname:
                        self.os_names.add(alias.asname)
            elif isinstance(node, ast.ImportFrom) and node.module == "os" and not node.level:
                for alias in node.names:
                    if alias.name in _ENV_ATTRS:
                        self.os_attrs[alias.asname or alias.name] = alias.name
        self.out: List[Finding] = []

    def _add(self, node: ast.AST, rule: str, same: str, found: str, correct: Tuple[str, ...]):
        self.out.append(Finding(self.path, getattr(node, "lineno", 1), rule, same, found, correct))

    # ── env ──────────────────────────────────────────────────────────────────────────────────

    def _env_attr(self, node: ast.AST) -> Optional[str]:
        """``environ``/``getenv``/... when ``node`` is ``os.<that>`` or its imported name."""
        if isinstance(node, ast.Attribute) and node.attr in _ENV_ATTRS \
                and isinstance(node.value, ast.Name) and node.value.id in self.os_names:
            return node.attr
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) \
                and node.id in self.os_attrs:
            return self.os_attrs[node.id]
        return None

    def _written_name(self, node: ast.AST, attr: str) -> Tuple[bool, Optional[str], ast.AST]:
        """``(is a write, the literal name written or read, the whole expression)``."""
        up = self.parent.get(node)
        if attr in ("environ", "environb"):
            if isinstance(up, ast.Subscript) and up.value is node:
                name = _literal(up.slice)
                return isinstance(up.ctx, (ast.Store, ast.Del)), name, up
            if isinstance(up, ast.Attribute) and up.value is node:
                call = self.parent.get(up)
                if isinstance(call, ast.Call) and call.func is up:
                    if up.attr in _WHOLE_WRITES:
                        return True, None, call
                    name = _literal(call.args[0]) if call.args else None
                    return up.attr in _WRITE_METHODS and name is not None \
                        and (up.attr == "pop" or len(call.args) > 1), name, call
                return False, None, up
            return False, None, node
        call = up if isinstance(up, ast.Call) and up.func is node else None
        name = _literal(call.args[0]) if call is not None and call.args else None
        return attr in ("putenv", "unsetenv"), name, call or node

    def env(self, node: ast.AST) -> None:
        attr = self._env_attr(node)
        if attr is None or not self.env_rule:
            return
        write, name, whole = self._written_name(node, attr)
        if write and name in self.allowed:
            return
        code = _code(whole)
        name_of = name or _code(_name_node(whole))
        if write:
            shown = name or "NAME"
            self._add(whole, ENV, f"write:{name_of}",
                      f"the process environment is written ({code}). A library that wants a "
                      f"key gets it passed in; a library that reads only its environment: name "
                      f"{shown} in {ALLOW_FILE}, with the reason.",
                      (f'SomeClient(api_key=get_secret("{shown}"))    # the value passed in',
                       f'{shown}  # <the library, and why it reads only its environment>'
                       f"    # one line of {ALLOW_FILE}"))
            return
        self._add(whole, ENV, f"read:{name_of}",
                  f"the process environment is read outside {SETTINGS_FILE} ({code}).",
                  _setting_lines(name))

    # ── secret, dotenv ───────────────────────────────────────────────────────────────────────

    def call(self, node: ast.Call) -> None:
        if not self.in_app:
            return
        func = node.func
        called = func.attr if isinstance(func, ast.Attribute) else (
            func.id if isinstance(func, ast.Name) else "")
        service = _literal(node.args[0]) if node.args else None
        for kw in node.keywords:
            if kw.arg == "service_name":
                service = _literal(kw.value)
        decrypt = any(kw.arg == "WithDecryption" and isinstance(kw.value, ast.Constant)
                      and kw.value.value is True for kw in node.keywords)
        if called in ("client", "resource") and service == "secretsmanager":
            why = "a Secrets Manager client"
        elif called in _SECRET_CALLS:
            why = f"a Secrets Manager read ({called})"
        elif decrypt:
            why = "a parameter store read of a secret (WithDecryption=True)"
        elif called in _HYDRATE:
            why = f"{called}() copies every key into the process environment"
        else:
            return
        self._add(node, SECRET, f"{called}:{_code(_name_node(node))}",
                  f"a secret is read past the SDK's get_secret: {why} ({_code(node)}).",
                  (_secret_line(),))

    def imports(self, node: ast.AST) -> None:
        if not self.in_app:
            return
        if isinstance(node, ast.Import):
            mods = [a.name for a in node.names]
            names: List[str] = []
            module = ""
        elif isinstance(node, ast.ImportFrom):
            module = ("." * node.level) + (node.module or "")
            mods = [module]
            names = [a.name for a in node.names]
        else:
            return
        if any(m == "dotenv" or m.startswith("dotenv.") for m in mods):
            self._add(node, DOTENV, "dotenv",
                      f"a .env file is read ({_code(node)}). No .env: settings have their "
                      f"default in {SETTINGS_FILE}, secrets come from get_secret.",
                      (_secret_line(), _setting_lines(None)[1]))
        if "get_secret" in names and module not in _SDK_MODULES:
            self._add(node, SECRET, f"import:{module}",
                      f"get_secret is imported from {module}, not from the SDK "
                      f"({_code(node)}).",
                      ("from ajna_cloud import get_secret",))

    # ── key ──────────────────────────────────────────────────────────────────────────────────

    def constant(self, node: ast.Constant) -> None:
        value = node.value
        if isinstance(value, bytes):
            value = value.decode("latin-1")
        if not isinstance(value, str):
            return
        for what, pattern in KEY_PATTERNS:
            for match in pattern.finditer(value):
                if match.group(0) in NOT_KEYS or _fake(match.group(0)):
                    continue
                digest = hashlib.sha256(match.group(0).encode()).hexdigest()[:16]
                self._add(node, KEY, f"{what}:{digest}",
                          f"{what} is written in the code (the value is not shown). It is in "
                          "the history now: revoke it at its issuer.",
                          (_secret_line(),))
                break

    def run(self) -> List[Finding]:
        for node in ast.walk(self.tree):
            if isinstance(node, (ast.Attribute, ast.Name)):
                self.env(node)
            elif isinstance(node, ast.Call):
                self.call(node)
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                self.imports(node)
            elif isinstance(node, ast.Constant):
                self.constant(node)
        return self.out


def python_findings(path: str, text: str, allowed: Set[str]) -> List[Finding]:
    """The findings of one Python file. A file that does not parse is :class:`CannotCheck`."""
    try:
        tree = ast.parse(text, filename=path)
    except SyntaxError as exc:
        raise CannotCheck(f"{path}:{exc.lineno or 1}: does not parse as Python ({exc.msg})") \
            from None
    except ValueError as exc:
        raise CannotCheck(f"{path}: does not parse as Python ({exc})") from None
    return _Visitor(path, tree, allowed).run()


def file_findings(path: str, data: Optional[bytes]) -> List[Finding]:
    """The ``file`` findings of one path (``data``: its bytes; None when only the name counts)."""
    base = path.rsplit("/", 1)[-1]
    remove = f"git rm --cached {path}    # and keep the value in the store, never in the repository"
    if base == ".env" or base.startswith(".env."):
        return [Finding(path, 1, FILE, "env-file", "a .env file is in the repository. No .env: "
                        f"settings have their default in {SETTINGS_FILE}, secrets come from "
                        "get_secret.", (remove, _secret_line()))]
    if base in SSH_KEY_FILES:
        return [Finding(path, 1, FILE, "ssh-key", "an SSH private key file is in the repository "
                        "(revoke it).", (remove,))]
    if data is not None and not path.endswith(".py"):
        match = _PEM.search(data)
        if match and not _fake(match.group(0).decode("latin-1")):
            line = data.count(b"\n", 0, match.start()) + 1
            return [Finding(path, line, FILE, "pem-key", "a PEM private key is in the "
                            "repository (the value is not shown; revoke it).",
                            (remove, _secret_line()))]
    return []


def read_allow(text: str) -> Set[str]:
    """The names of ``ci/keys_check.allow``. A line with no reason is :class:`CannotCheck`."""
    names: Set[str] = set()
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        name, _, reason = line.partition("#")
        name, reason = name.strip(), reason.strip()
        if not _NAME.fullmatch(name) or not reason:
            raise CannotCheck(f"{ALLOW_FILE}:{number}: write NAME  # reason (the library, and "
                              "why it reads only its environment)")
        names.add(name)
    return names


# ── the repository ──────────────────────────────────────────────────────────────────────────

def _git(*args: str, data: Optional[bytes] = None) -> bytes:
    done = subprocess.run(["git", *args], input=data, capture_output=True)
    if done.returncode != 0:
        raise CannotCheck(f"git {' '.join(args[:2])} failed: "
                          f"{done.stderr.decode(errors='replace').strip()[:200]}")
    return done.stdout


def _paths(listing: bytes) -> List[str]:
    return sorted({p.decode("utf-8", "surrogateescape") for p in listing.split(b"\0") if p})


def head_files() -> Dict[str, bytes]:
    """Every file of this checkout that git keeps or would add (never an ignored one)."""
    out: Dict[str, bytes] = {}
    for path in _paths(_git("ls-files", "-z", "--cached", "--others", "--exclude-standard")):
        if os.path.islink(path) or not os.path.isfile(path):
            continue                      # a deleted file, a submodule, a link
        with open(path, "rb") as handle:
            out[path] = handle.read()
    return out


def base_files(ref: str) -> Dict[str, bytes]:
    """Every file of the base ``ref`` (its bytes)."""
    if not re.fullmatch(r"[A-Za-z0-9._/@^~-]{1,200}", ref or "") or ref.startswith("-"):
        raise CannotCheck("the base ref is not a ref name")
    if subprocess.run(["git", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
                      capture_output=True).returncode != 0:
        branch = ref.split("/", 1)[1] if ref.startswith("origin/") else ref
        raise CannotCheck(f"the base ref {ref} is not in this checkout (fetch it: "
                          f"git fetch origin {branch})")
    names = _paths(_git("ls-tree", "-r", "-z", "--name-only", ref))
    out: Dict[str, bytes] = {}
    if not names:
        return out
    batch = _git("cat-file", "--batch", data="".join(f"{ref}:{p}\n" for p in names).encode())
    at = 0
    for path in names:
        end = batch.index(b"\n", at)
        header = batch[at:end].split()
        if len(header) == 3 and header[1] == b"commit":       # a submodule: no bytes
            at = end + 1 + int(header[2]) + 1
            continue
        if len(header) != 3 or header[1] != b"blob":
            raise CannotCheck(f"cannot read {path} at {ref}")
        size = int(header[2])
        out[path] = batch[end + 1:end + 1 + size]
        at = end + 1 + size + 1
    return out


def findings(files: Dict[str, bytes], allowed: Set[str], *, strict: bool) -> List[Finding]:
    """Every finding of ``files``. ``strict``: a Python file that does not parse cannot be
    checked (the head); else it has no finding (the base: its findings then count as new)."""
    out: List[Finding] = []
    for path, data in sorted(files.items()):
        out.extend(file_findings(path, data))
        if not path.endswith(".py"):
            continue
        try:
            text = data.decode("utf-8")
            out.extend(python_findings(path, text, allowed))
        except UnicodeDecodeError:
            if strict:
                raise CannotCheck(f"{path}: not UTF-8 text") from None
        except CannotCheck:
            if strict:
                raise
    return out


def added_lines(ref: str, path: str) -> Set[int]:
    """The lines of ``path`` in this checkout that are new against ``ref`` (``git diff``)."""
    out: Set[int] = set()
    diff = _git("diff", "-U0", "--no-color", "--no-ext-diff", ref, "--", path).decode(
        "utf-8", "replace")
    for match in re.finditer(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@", diff, re.M):
        start, count = int(match.group(1)), int(match.group(2) or "1")
        out.update(range(start, start + count))
    return out


def new_findings(head: List[Finding], base: List[Finding],
                 added: Callable[[str], Set[int]] = lambda path: set()) -> List[Finding]:
    """The findings of ``head`` that ``base`` does not have: over the whole repository, per rule
    and sameness, the ones beyond the base's count (a moved file or moved code is not new).
    When there are more of the same finding than the base has, the ones on the lines this change
    added (``added(path)``) are the new ones, then the later files and lines."""
    have = Counter((f.rule, f.same) for f in base)
    groups: Dict[Tuple[str, str], List[Finding]] = {}
    for finding in head:
        groups.setdefault((finding.rule, finding.same), []).append(finding)
    lines: Dict[str, Set[int]] = {}

    def is_added(finding: Finding) -> bool:
        if finding.path not in lines:
            lines[finding.path] = added(finding.path)
        return finding.line in lines[finding.path]

    out: List[Finding] = []
    for key, group in groups.items():
        extra = len(group) - have[key]
        if extra <= 0:
            continue
        if have[key]:
            group.sort(key=lambda f: (is_added(f), f.path, f.line))
        out.extend(group[-extra:])
    return sorted(out, key=lambda f: (f.path, f.line))


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="keys_check.py", description="The keys check.")
    parser.add_argument("--base-ref", default=None, help="the base branch of this change")
    parser.add_argument("--all", action="store_true", help="every finding, old ones too")
    args = parser.parse_args(argv)
    try:
        if bool(args.base_ref) == bool(args.all):
            raise CannotCheck("give exactly one of --base-ref and --all")
        if _git("rev-parse", "--show-toplevel").decode().strip() != os.path.realpath(os.getcwd()):
            raise CannotCheck("run it from the repository root")
        files = head_files()
        allowed = read_allow(files[ALLOW_FILE].decode("utf-8")) if ALLOW_FILE in files else set()
        head = findings(files, allowed, strict=True)
        if args.all:
            refused = head
        else:
            old = base_files(args.base_ref)
            base = findings(old, allowed, strict=False)
            # A file the base does not have (new, renamed, not yet added): every line is added.
            refused = new_findings(head, base, lambda path: added_lines(args.base_ref, path)
                                   if path in old else set(range(1, files[path].count(b"\n") + 2)))
    except CannotCheck as cannot:
        sys.stderr.write(f"keys check: cannot check: {cannot}\n")
        return 2
    if refused:
        sys.stdout.write("\n".join(f.text() for f in refused) + "\n")
        sys.stdout.write(f"keys check: {len(refused)} refused"
                         + ("" if args.all else f" (new against {args.base_ref})")
                         + ". The rules: the top of ci/keys_check.py.\n")
        return 1
    sys.stdout.write(f"keys check: OK ({len(files)} files; {len(head)} older findings of the "
                     f"base kept as they are; {ALLOW_FILE} names {len(allowed)})\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
