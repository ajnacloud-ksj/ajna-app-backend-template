"""This app's own local-dev settings: the one local start-up file an app may edit.

local_dev.py is the same file in every app (ci/template_parity.py checks it). What differs per
app goes here, and local_dev.py always imports it.
"""

#: The name the local dev server shows: "<DISPLAY_NAME> (Local Dev)".
DISPLAY_NAME = "{{app-name}}"


def extend(app) -> None:
    """Add app-only local routes to the dev server (for example a static mount). None here."""
