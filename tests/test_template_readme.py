"""The template's own README (not copied into apps: an app keeps its own README).

D9 (owner 2026-12-12): Windows means WSL 2 only. D6: computers are removed in the portal."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_the_readme_says_windows_means_wsl_2_only():
    readme = (ROOT / "README.md").read_text()
    assert "Windows: WSL 2 only" in readme
    assert "an operator can remove an old one" not in readme
