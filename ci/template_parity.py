#!/usr/bin/env python3
"""Template parity: an app carries this template's local start-up files as they are.

Every app backend starts the same way. These files must equal the template release the app
pins in ``.ajna/template-ref``, after the seed's placeholder substitution (ajna-app-infra
github_seed.py: {{app-name}}, {{APP_NAME}}, {{tenant-id}}):

    dev.sh  dev_platform.sh  dev_session.sh  dev_session_lib.sh  dev_branch.sh  dev_door.sh
    dev_dx.sh  local_start.sh
    local_kit_key.sh  local_dev_session.sh  local_dev.py
    docker-compose.local.yml  (its BASE_IMAGE line is the app's SDK pin and may differ)
    ci/schema_compat.py       (the schema gate: every app has the same gate)
    ci/keys_check.py          (the keys check: every app has the same check; its allow list,
                              ci/keys_check.allow, is the app's own)

``local_dev_hooks.py`` is the app's own file (its display name, app-only local routes): it must
exist; its content is the app's. ``.gitignore`` must contain every line of the template's
required block; the app may add its own lines.

THE PIN. ``.ajna/template-ref`` is one line: the full 40-hex template commit the app was born
from or last moved to. The seed (ajna-app-infra github_seed.py) writes it when it creates an app.
The check fetches exactly that commit (the template is public: no credentials).

THE LATEST RELEASE. A release is a ``vX.Y.Z`` tag that the template's release-tag workflow makes
when a promotion merges to ``main``; the latest is the highest version. ``--latest fail`` refuses a
pin that is not the latest release's commit (run it on the app's promotion PR into main: no app
releases on an old template). ``--latest warn`` prints the same finding as a named WARNING line
and keeps the exit code (run it on develop: a new template release never breaks every app's daily
CI at once). An app moves from release N to N+1 by ONE PR: copy N+1's files and write N+1's
commit into ``.ajna/template-ref``.

REPORT MODE. ``--template <path|commit>`` compares with that template checkout or commit and reads
no pin (an app that has no pin yet; the kit's pre-flight).

Usage, from the app's root:
    python3 template_parity.py --template-dir <checkout of the pinned commit>   # parity
    python3 template_parity.py --latest warn                # develop: parity + a lag warning
    python3 template_parity.py --latest fail                # promotion: parity + the latest pin
    python3 template_parity.py --template <path|commit>     # report against a given template
Prints "template parity: <app>: OK" (exit 0), or one line per problem naming the app and the file
(exit 1). Exit 2 = cannot check (no pin, no manifest, an unknown commit).
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

TEMPLATE_URL = "https://github.com/ajnacloud-ksj/ajna-app-backend-template.git"
PARITY_FILES = ("dev.sh", "dev_platform.sh", "dev_session.sh", "dev_session_lib.sh", "dev_branch.sh", "dev_door.sh", "dev_dx.sh", "local_start.sh", "local_kit_key.sh",
                "local_dev_session.sh", "local_dev.py", "docker-compose.local.yml",
                "ci/schema_compat.py", "ci/keys_check.py")
HOOKS_FILE = "local_dev_hooks.py"
#: Files an older release shipped and dev.sh no longer reads: drift once the pinned release lacks them.
RETIRED_FILES = (".ajna/dev-door",)
PIN_FILE = Path(".ajna") / "template-ref"
BLOCK_START = "# >>> ajna required (template parity) >>>"
BLOCK_END = "# <<< ajna required <<<"
#: The app's SDK pin in the compose: the only line of a parity file an app may change.
BASE_IMAGE_LINE = r"^(\s*BASE_IMAGE:\s*ghcr\.io/ajnacloud-ksj/ajna-lambda-base:)py312-\S+$"
_RELEASE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
_PIN = re.compile(r"^[0-9a-f]{40}$")


class ParityError(Exception):
    """The check cannot run (no pin, no manifest, no release): exit 2, named."""


def placeholder_values(app: str) -> dict[str, str]:
    """The seed's substitution for ``app`` (ajna-app-infra github_seed.py)."""
    return {"{{app-name}}": app, "{{APP_NAME}}": app.upper().replace("-", "_"),
            "{{tenant-id}}": app.replace("-", "_")}


def app_name(app_dir: Path) -> str:
    """The app's name, from its ajna.manifest.json ("app")."""
    path = app_dir / "ajna.manifest.json"
    try:
        name = json.loads(path.read_text(encoding="utf-8")).get("app")
    except (OSError, ValueError) as exc:
        raise ParityError(f"cannot read {path}: {exc}") from None
    if not isinstance(name, str) or not name or "{{" in name:
        raise ParityError(f"{path} has no app name (\"app\")")
    return name


def _normal(name: str, text: str) -> str:
    if name == "docker-compose.local.yml":
        return re.sub(BASE_IMAGE_LINE, r"\1<the app's SDK pin>", text, flags=re.MULTILINE)
    return text


def required_ignores(gitignore: str) -> list[str]:
    """The lines of the template's required block (none when it has no block)."""
    lines = [line.strip() for line in gitignore.splitlines()]
    if BLOCK_START not in lines or BLOCK_END not in lines:
        return []
    start = lines.index(BLOCK_START)
    end = lines.index(BLOCK_END, start + 1)
    return [line for line in lines[start + 1:end] if line and not line.startswith("#")]


def check(app_dir: Path, template_dir: Path) -> list[str]:
    """Every parity problem of the app at ``app_dir`` against the template tree ``template_dir``."""
    name = app_name(app_dir)
    values = placeholder_values(name)
    problems: list[str] = []
    for f in PARITY_FILES:
        theirs = app_dir / f
        if not theirs.is_file():
            problems.append(f"{name}: {f} is missing")
            continue
        want = (template_dir / f).read_text(encoding="utf-8")
        for key, value in values.items():
            want = want.replace(key, value)
        if _normal(f, theirs.read_text(encoding="utf-8")) != _normal(f, want):
            problems.append(f"{name}: {f} differs from the template release")
    if (template_dir / HOOKS_FILE).is_file() and not (app_dir / HOOKS_FILE).is_file():
        problems.append(f"{name}: {HOOKS_FILE} is missing")
    for f in RETIRED_FILES:
        if (app_dir / f).exists() and not (template_dir / f).exists():
            problems.append(f"{name}: {f} is no longer read: delete it")
    have = {line.strip() for line in _read(app_dir / ".gitignore").splitlines()}
    for line in required_ignores((template_dir / ".gitignore").read_text(encoding="utf-8")):
        if line not in have:
            problems.append(f"{name}: .gitignore lacks the required line '{line}'")
    return problems


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def read_pin(app_dir: Path) -> str:
    """The template commit the app pins: .ajna/template-ref is one full 40-hex commit."""
    path = app_dir / PIN_FILE
    if not path.is_file():
        raise ParityError(f"{PIN_FILE} is missing: pin the template commit (40 hex)")
    sha = path.read_text(encoding="utf-8").strip()
    if not _PIN.match(sha):
        raise ParityError(f"{PIN_FILE} must be one full 40-hex template commit, got {sha[:50]!r}")
    return sha


def _release_tags(ls_remote: str) -> dict[str, str]:
    """{tag: commit} of the release tags in ``git ls-remote --tags`` output (peeled ^{} wins)."""
    tags: dict[str, str] = {}
    for line in ls_remote.splitlines():
        sha, _, ref = line.partition("\t")
        tag = ref.removeprefix("refs/tags/")
        peeled = tag.endswith("^{}")
        tag = tag.removesuffix("^{}")
        if _RELEASE.match(tag) and (peeled or tag not in tags):
            tags[tag] = sha.strip()
    return tags


def _version(tag: str) -> tuple[int, int, int]:
    return tuple(int(x) for x in _RELEASE.match(tag).groups())  # type: ignore[union-attr]


def latest_release(ls_remote: str) -> tuple[str, str]:
    """(tag, commit) of the newest release."""
    tags = _release_tags(ls_remote)
    if not tags:
        raise ParityError("the template has no release tag (vX.Y.Z)")
    tag = max(tags, key=_version)
    return tag, tags[tag]


def lag_problems(name: str, sha: str, ls_remote: str) -> list[str]:
    """The pinned commit is the latest release's commit: [] when it is, else one named line."""
    latest, latest_sha = latest_release(ls_remote)
    if sha == latest_sha:
        return []
    mine = sorted((t for t, c in _release_tags(ls_remote).items() if c == sha), key=_version)
    if not mine:
        return [(f"{name}: the pinned commit {sha[:12]} is not a template release; the latest "
                 f"release is {latest} ({latest_sha[:12]})")]
    return [(f"{name}: pinned to template {mine[-1]} ({sha[:12]}); the latest release is "
             f"{latest} ({latest_sha[:12]}): move the pin and the files by one PR")]


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout


def _ls_remote_tags() -> str:
    return _git("ls-remote", "--tags", TEMPLATE_URL)


def _fetch(sha: str, into: Path) -> Path:
    """The public template at exactly ``sha`` (no credentials)."""
    into.mkdir(parents=True)
    _git("-C", str(into), "init", "--quiet")
    _git("-C", str(into), "fetch", "--quiet", "--depth", "1", TEMPLATE_URL, sha)
    _git("-C", str(into), "checkout", "--quiet", "FETCH_HEAD")
    return into


def _template_tree(given: str | None, pin: str | None, tmp: Path) -> Path:
    """A template checkout: a given path, a given commit, else the app's pin."""
    if given and Path(given).is_dir():
        return Path(given)
    sha = given or pin
    if not sha or not _PIN.match(sha):
        raise ParityError(f"--template must be a checkout path or a full 40-hex commit, got {sha!r}")
    return _fetch(sha, tmp / "template")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--app-dir", default=".", type=Path)
    parser.add_argument("--template", help="REPORT mode: compare with this template checkout path "
                        "or full commit; the app's pin is not read")
    parser.add_argument("--template-dir", help="a checkout of the PINNED commit (CI: fetched once)")
    parser.add_argument("--latest", choices=("fail", "warn"),
                        help="also check the pin is the latest release: fail (a promotion into "
                             "main) or warn (develop: a named warning line, exit unchanged)")
    args = parser.parse_args(argv)
    warnings: list[str] = []
    try:
        if args.template and args.latest:
            raise ParityError("--latest checks the app's pin; it does not mix with --template")
        name = app_name(args.app_dir)
        pin = None if args.template else read_pin(args.app_dir)
        with tempfile.TemporaryDirectory() as tmp:
            tree = _template_tree(args.template or args.template_dir, pin, Path(tmp))
            problems = check(args.app_dir, tree)
        if args.latest:
            lag = lag_problems(name, pin, _ls_remote_tags())
            (problems if args.latest == "fail" else warnings).extend(lag)
    except (ParityError, subprocess.CalledProcessError) as exc:
        detail = getattr(exc, "stderr", "") or exc
        print(f"template parity: cannot check: {detail}", file=sys.stderr)
        return 2
    for line in warnings:
        print(f"template parity: WARNING: {line}", file=sys.stderr)
    for problem in problems:
        print(f"template parity: {problem}", file=sys.stderr)
    if not problems:
        print(f"template parity: {name}: OK")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
