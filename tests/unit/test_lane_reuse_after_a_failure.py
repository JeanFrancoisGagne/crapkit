"""`--reuse-unchanged` reruns a lane whose last results recorded a failing test.

A stamp that proves nothing the lane reads moved used to reuse the lane
whatever its results said, so a test that failed once was reported failed on
every reuse after it, and only an edit or a forced rerun cleared it. The reuse
verdict now reads the results artifact the stamp vouches for: a failure or an
error there reruns the lane, and a green report or a lane that declares no
results artifact reuses as before (docs/lanes.md, Reusing artifacts).

Each row measures through the coverage command's own lane runner, so the
stamp's proof and digests are the ones a real run writes, then asks
`lane_reuse_verdict`, the decision `--reuse-unchanged` takes per lane.
"""
from __future__ import annotations

from pathlib import Path

import pytest

import stale_tree

RESULTS = "coverage/junit.xml"

PASS = '<testcase classname="t" name="steady"/>'
FAILURE = '<testcase classname="t" name="flaky"><failure>boom</failure></testcase>'
ERROR = '<testcase classname="t" name="setup"><error>fixture died</error></testcase>'


def _measured_with_results(tmp_path: Path, cases: str) -> Path:
    """stale_tree's lane, which also writes a JUnit report holding `cases`."""
    script = stale_tree.MAKE_COV + (
        f'with open("{RESULTS}", "w", encoding="utf-8") as fh:\n'
        f'    fh.write({"<testsuite>" + cases + "</testsuite>"!r})\n')
    config = stale_tree.toml() + f'results_artifact = "{RESULTS}"\n'
    root = stale_tree.build(tmp_path / "repo", extra={"crapkit.toml": config, "make_cov.py": script})
    return stale_tree.measure(root)


def _verdict(root: Path):
    from crapkit.lanes import lane_reuse_verdict

    return lane_reuse_verdict(root, stale_tree.config(root).lanes[0])


def _stamp_vouches_for_the_results(root: Path) -> None:
    """The proof and both digests hold, so reuse reaches the results."""
    stamp = stale_tree.stamp(root)["coverage/coverage-final.json"]
    assert stamp["proof"] and RESULTS in stamp["artifacts"], stamp


@pytest.mark.parametrize("cases, reason", [
    (FAILURE + PASS, "its last run recorded 1 failing test; it runs again"),
    (ERROR + PASS, "its last run recorded 1 failing test; it runs again"),
    (FAILURE + ERROR + PASS, "its last run recorded 2 failing tests; it runs again"),
], ids=["failure", "error", "failure-and-error"])
def test_a_results_artifact_that_records_a_failure_reruns_the_lane(cases, reason, tmp_path):
    root = _measured_with_results(tmp_path, cases)
    _stamp_vouches_for_the_results(root)

    assert _verdict(root) == ("", reason)


def test_a_green_results_artifact_reuses_as_before(tmp_path):
    root = _measured_with_results(tmp_path, PASS)
    _stamp_vouches_for_the_results(root)

    verdict = _verdict(root)
    assert verdict.reason == "" and verdict.commit == stale_tree.stamp(root)[
        "coverage/coverage-final.json"]["commit"]


def test_a_lane_with_no_results_artifact_reuses_as_before(tmp_path):
    """Nothing tells crapkit such a lane's tests failed, so it reuses."""
    root = stale_tree.measure(stale_tree.build(tmp_path / "repo"))

    verdict = _verdict(root)
    assert verdict.reason == "" and verdict.commit
