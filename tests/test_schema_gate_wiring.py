"""The schema gate (ci/schema_compat.py) runs in CI on every pull request, against the pull
request's base branch, and a run with no base says so instead of passing in silence."""
import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.no_sdk

ROOT = Path(__file__).resolve().parent.parent
CI_TEST = (ROOT / "ci" / "test.sh").read_text()
WORKFLOW = (ROOT / ".github" / "workflows" / "test.yml").read_text()


def test_ci_runs_the_gate_after_the_capability_check_and_before_the_tests():
    menu = CI_TEST.index("python -m ajna_cloud.capability_gen src")
    gate = CI_TEST.index('python ci/schema_compat.py --base-ref "$SCHEMA_BASE_REF"')
    suite = CI_TEST.index("python -m pytest tests")
    assert menu < gate < suite


def test_the_base_ref_is_required_and_has_no_default():
    assert re.search(r'^: "\$\{SCHEMA_BASE_REF:\?[^"]+\}"$', CI_TEST, re.M)
    assert "SCHEMA_BASE_REF:-" not in CI_TEST and "SCHEMA_BASE_REF:=" not in CI_TEST


def test_a_run_with_no_base_says_that_the_gate_did_not_run():
    assert 'if [ "$SCHEMA_BASE_REF" = "none" ]; then' in CI_TEST
    assert "schema gate: NOT RUN" in CI_TEST


def test_the_gate_is_not_followed_by_an_or_true():
    line = next(text for text in CI_TEST.splitlines()
                if "ci/schema_compat.py --base-ref" in text)
    assert "||" not in line and line.strip().startswith("python ci/schema_compat.py")


def test_the_workflow_gives_the_pull_requests_base_branch_and_fetches_it():
    assert ("SCHEMA_BASE_REF: ${{ github.event_name == 'pull_request' && "
            "format('origin/{0}', github.base_ref) || 'none' }}") in WORKFLOW
    fetch = WORKFLOW.index('git fetch --no-tags --depth=1 origin "$BASE_BRANCH"')
    run = WORKFLOW.index("ci/test.sh\n")
    assert fetch < run
    # The branch name reaches the shell through the environment, never by text substitution.
    assert "BASE_BRANCH: ${{ github.base_ref }}" in WORKFLOW
    assert "origin ${{" not in WORKFLOW and 'origin "${{' not in WORKFLOW
