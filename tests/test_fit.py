"""The app STARTS on its example environment (deploy/fit-example.json), through the SDK's start
fit (ajna_cloud.fit): the app's REAL cold start in a fresh interpreter, nothing mocked.

A change that makes the start refuse (a missing role source, a brick setting that holds a
secret, a bad data-area choice, an import that needs the cloud) fails here, before any deploy.
Keep deploy/fit-example.json in step with what the stack renders for this app: the Lambda's own
environment, the /config keys and the NAMES under /secrets (never values). Docs: the SDK's
docs/FIT.md.

Started is not configured: settings read on the first request are not proven here.
"""
from __future__ import annotations

import json

from ajna_cloud.testing import assert_refuses, assert_starts

from tests.conftest import APP_NAME_PLACEHOLDER, MANIFEST_PATH, REPO_ROOT, TEMPLATE_TEST_APP

EXAMPLE = REPO_ROOT / "deploy" / "fit-example.json"


def _blob() -> dict:
    """The example blob. In the template repo its app placeholder is rendered as the tests
    render the manifest (the repo seed renders it in a generated app). The run gets the
    manifest the tests read: in a generated app that is the real file."""
    blob = json.loads(EXAMPLE.read_text(encoding="utf-8").replace(APP_NAME_PLACEHOLDER,
                                                                  TEMPLATE_TEST_APP))
    blob["lambda_env"]["AJNA_MANIFEST_PATH"] = str(MANIFEST_PATH)
    return blob


def test_the_app_starts_on_its_example_environment():
    assert_starts("src.app", _blob(), root=REPO_ROOT)


def test_a_bad_data_area_choice_is_refused_at_start():
    """The check is real: the start's own refusal comes back by key name."""
    blob = _blob()
    blob["config"]["AJNA_DATA_AREA"] = "bogus"
    assert_refuses("src.app", blob, root=REPO_ROOT, contains="AJNA_DATA_AREA")
