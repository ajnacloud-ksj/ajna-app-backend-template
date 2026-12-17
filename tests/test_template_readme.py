"""The template's own README (not copied into apps: an app keeps its own README).

D9 (owner 2026-12-12): Windows means WSL 2 only. D6: computers are removed in the portal.
Owner 2026-12-13: `./dev.sh stop` keeps the developer session; `./dev.sh signout` ends it."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_the_readme_says_windows_means_wsl_2_only():
    readme = (ROOT / "README.md").read_text()
    assert "Windows: WSL 2 only" in readme
    assert "an operator can remove an old one" not in readme


def test_the_readme_says_stop_keeps_the_session_and_signout_ends_it():
    readme = (ROOT / "README.md").read_text()
    assert "`./dev.sh signout`" in readme
    assert "ends the session of this machine" not in readme
