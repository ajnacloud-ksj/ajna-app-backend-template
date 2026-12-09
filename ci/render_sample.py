"""Render this template as a sample app, the way the seed renders a new app's repo.

Every app's repo is this template after ajna-app-infra's github_seed.py: each text file (by
extension, or a name that starts with .env, at most 500 kB) has its {{placeholders}} replaced. A
test that passes here but uses a placeholder can fail in every app after the seed (2026-12-09: a
case built on the app-name token became a real value in Taksha). So CI also runs the suite on the
rendered copy: ``python ci/render_sample.py <dest>`` then the tests in <dest>.

The rules below are github_seed.py's (_EXTS, _PLACEHOLDERS, the size limit). A change there must
be made here too; tests/test_render_sample.py pins them.

Usage: python ci/render_sample.py <dest> [--app <name>]   (dest must not exist)
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

#: github_seed.py _EXTS: the text files the seed renders (plus names that start with ".env").
EXTS = (".py", ".ts", ".tsx", ".js", ".jsx", ".json", ".toml", ".yml", ".yaml",
        ".html", ".sh", ".md", ".txt", ".cfg", ".ini", ".env")
#: github_seed.py: files over this size are left as they are.
MAX_BYTES = 500_000
SAMPLE_APP = "sample-app"
ROOT = Path(__file__).resolve().parent.parent


def values(app: str) -> dict[str, str]:
    """github_seed.py's substitution for an app (tenant id = the app name with "_"; no API base)."""
    return {"{{app-name}}": app, "{{APP_NAME}}": app.upper().replace("-", "_"),
            "{{tenant-id}}": app.replace("-", "_"), "{{api-base}}": ""}


def rendered(path: str, data: bytes, subs: dict[str, str]) -> bytes:
    """The file as the seed leaves it: substituted when the seed reads it as text, else unchanged."""
    name = path.rsplit("/", 1)[-1]
    if len(data) > MAX_BYTES or not (path.endswith(EXTS) or name.startswith(".env")):
        return data
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return data
    for token, value in subs.items():
        text = text.replace(token, value)
    return text.encode("utf-8")


def tracked_files(root: Path) -> list[str]:
    out = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True, check=True)
    return [p for p in out.stdout.decode("utf-8").split("\0") if p]


def render(root: Path, dest: Path, app: str) -> int:
    if dest.exists():
        raise SystemExit(f"RENDER_DEST_EXISTS: {dest}")
    subs = values(app)
    count = 0
    for path in tracked_files(root):
        src = root / path
        if not src.is_file():
            continue   # a tracked file deleted in the working tree
        out = dest / path
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(rendered(path, src.read_bytes(), subs))
        out.chmod(src.stat().st_mode & 0o777)
        count += 1
    return count


def main(argv: list[str]) -> int:
    if len(argv) not in (1, 3) or (len(argv) == 3 and argv[1] != "--app"):
        print((__doc__ or "").strip().splitlines()[-1], file=sys.stderr)
        return 2
    app = argv[2] if len(argv) == 3 else SAMPLE_APP
    n = render(ROOT, Path(argv[0]).resolve(), app)
    print(f"rendered {n} files as app {app!r} into {argv[0]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
