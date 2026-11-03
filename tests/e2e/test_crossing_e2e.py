"""End-to-end: verify fails an untouched function that crossed its ceiling.

The probe: `band(x)` at ccn 4, four tests run every branch, CRAP 4.0 and no
mark. A commit deletes three tests and touches no line of `band`. coverage.py
now reports one of its six branch arms run, so `band` scores
4^2 x (5/6)^3 + 4 = 13.2593. Before the Crossing row verify printed a test-count
warning and passed; now it exits 7 with one CROSSED line.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from conftest import cli_runner, git_commit_all, git_init_repo

run_cli = cli_runner(timeout=600, encoding="utf-8", errors="replace",
                     env_extra={"CRAPKIT_OVERRIDE_REASON": None})

CONFIG = """[crapkit]
target = 6
alert_command = "python -c \\"import sys; sys.stdin.read()\\""

[[scope]]
name = "pkg"
paths = ["pkg"]
languages = ["python"]

[exclude]
globs = ["tests/**"]

[[lane]]
name = "py"
command = "python -m pytest -p no:cacheprovider -p no:randomly --cov=pkg --cov-branch --cov-report=json:.crapkit/cov/py.json --junitxml=.crapkit/cov/py.xml"
artifact = ".crapkit/cov/py.json"
results_artifact = ".crapkit/cov/py.xml"
parser = "coveragepy"
scopes = ["pkg"]
env = { COVERAGE_PROCESS_CONFIG = "", COV_CORE_DATAFILE = "" }
"""
CORE = '''"""A small band function."""

def band(x):
    if x < 0:
        return "neg"
    if x == 0:
        return "zero"
    if x < 10:
        return "small"
    return "big"
'''
KEPT = 'from pkg.core import band\n\n\ndef test_neg():\n    assert band(-1) == "neg"\n'
DROPPED = ('\n\ndef test_zero():\n    assert band(0) == "zero"\n'
           '\n\ndef test_small():\n    assert band(5) == "small"\n'
           '\n\ndef test_big():\n    assert band(50) == "big"\n')
TESTS = "tests/test_core.py"
CROSSED = ("  CROSSED crap 4.0 -> 13.3 ccn 4 cov 17% pkg/core.py:3 band( x ) "
           "(untouched; lane 'py' runs 3 fewer tests)")
# One commit that measures band at 4.0 when the lane runs all four tests and at
# 13.3 when SKIP3=1 skips three: a measurement that bounces on one commit.
BOUNCY = '''import os

import pytest

from pkg.core import band

skip3 = pytest.mark.skipif(os.environ.get("SKIP3") == "1", reason="a bounce")


def test_neg():
    assert band(-1) == "neg"


@skip3
def test_zero():
    assert band(0) == "zero"


@skip3
def test_small():
    assert band(5) == "small"


@skip3
def test_big():
    assert band(50) == "big"
'''
SKIP3 = {"SKIP3": "1"}


def _commit_probe(repo: Path, tests: str) -> None:
    (repo / "pkg").mkdir()
    (repo / "tests").mkdir()
    (repo / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "pkg" / "core.py").write_text(CORE, encoding="utf-8")
    (repo / TESTS).write_text(tests, encoding="utf-8")
    (repo / "crapkit.toml").write_text(CONFIG, encoding="utf-8")
    (repo / ".gitignore").write_text(".crapkit/\n__pycache__/\n.coverage\n", encoding="utf-8")
    git_init_repo(repo)
    git_commit_all(repo, "band with four tests")


def _cli(repo: Path, *args: str, **env: str):
    return run_cli(repo, *args, env_extra={"CRAPKIT_OVERRIDE_REASON": None, **env})


def _coverage(repo: Path, **env: str) -> None:
    done = _cli(repo, "coverage", **env)
    assert done.returncode == 0, done.stdout + done.stderr


def _probe(repo: Path) -> None:
    _commit_probe(repo, KEPT + DROPPED)
    _coverage(repo)


@pytest.fixture()
def probe(tmp_path: Path) -> Path:
    repo = tmp_path / "probe"
    repo.mkdir()
    _probe(repo)
    return repo


def _drop_three_tests(repo: Path) -> None:
    (repo / TESTS).write_text(KEPT, encoding="utf-8")
    git_commit_all(repo, "drop three tests")


def _crossings(payload: dict) -> list[dict]:
    return [item for item in payload["findings"] if item["kind"] == "crossing"]


def test_deleting_three_tests_fails_verify_with_one_crossing(probe: Path):
    _drop_three_tests(probe)

    text = run_cli(probe, "verify")
    as_json = run_cli(probe, "verify", "--json", "--sarif", "out.sarif")

    assert text.returncode == 7, text.stdout + text.stderr
    assert CROSSED in text.stdout.splitlines()
    assert as_json.returncode == 7, as_json.stderr
    (item,) = _crossings(json.loads(as_json.stdout))
    assert {key: item[key] for key in ("baseline_crap", "crap", "tests_dropped", "exit_code",
                                       "overridable", "path", "long_name", "start")} == {
        "baseline_crap": 4.0, "crap": 13.2593, "tests_dropped": 3, "exit_code": 7,
        "overridable": True, "path": "pkg/core.py", "long_name": "band( x )", "start": 3}
    results = json.loads((probe / "out.sarif").read_text(encoding="utf-8"))["runs"][0]["results"]
    assert [(r["ruleId"], r["level"]) for r in results if r["ruleId"] == "crapkit/crossing"] == [
        ("crapkit/crossing", "error")]


def test_a_commit_with_no_test_change_passes(probe: Path):
    (probe / "NOTES.md").write_text("notes\n", encoding="utf-8")
    git_commit_all(probe, "notes")

    done = run_cli(probe, "verify")

    assert done.returncode == 0, done.stdout + done.stderr
    assert "CROSSED" not in done.stdout


def test_an_override_grants_the_crossing_at_its_fresh_crap(probe: Path):
    _drop_three_tests(probe)

    done = run_cli(probe, "verify", "--override", "the dropped tests were redundant", "--json")

    assert done.returncode == 0, done.stdout + done.stderr
    (item,) = [item for item in json.loads(done.stdout)["findings"] if item["kind"] == "overridden"]
    assert sorted(item) == sorted(["kind", "fails", "exit_code", "overridable", "dirty", "rule",
                                   "path", "long_name", "key_name", "start", "baseline_crap",
                                   "crap", "ccn", "cov", "tests_dropped"])
    marks = (probe / "crapkit-ratchet.tsv").read_text(encoding="utf-8")
    assert "pkg/core.py\tband( x )\t13.2593" in marks
    listed = run_cli(probe, "overrides", "--json")
    assert "the dropped tests were redundant" in listed.stdout


def test_a_baseline_file_carries_the_rows_a_crossing_is_judged_against(probe: Path):
    emitted = run_cli(probe, "verify", "--emit-baseline", "baseline.tsv")
    assert emitted.returncode == 0, emitted.stdout + emitted.stderr
    _drop_three_tests(probe)
    shutil.rmtree(probe / ".crapkit")

    done = run_cli(probe, "verify", "--baseline-tsv", "baseline.tsv")

    assert done.returncode == 7, done.stdout + done.stderr
    assert CROSSED in done.stdout.splitlines()


# --- damping: an earlier trusted run of either commit measured band over 6 ------------

def _head(repo: Path) -> str:
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True,
                          capture_output=True, text=True).stdout.strip()


def _commit_notes(repo: Path) -> None:
    (repo / "NOTES.md").write_text("notes\n", encoding="utf-8")
    git_commit_all(repo, "notes")


def _held(run_id: int, commit: str) -> str:
    return (f"  NO CROSSING  pkg/core.py  band( x ): crap 4.0 -> 13.2593, but run {run_id} @ "
            f"{commit[:11]} measured it over its ceiling; a score that bounces is not a crossing")


def _assert_damped(done, line: str) -> None:
    assert done.returncode == 0, done.stdout + done.stderr
    assert _crossings(json.loads(done.stdout)) == []
    assert [held for held in done.stderr.splitlines() if "NO CROSSING" in held] == [line]


def test_an_earlier_run_of_the_baseline_commit_over_the_ceiling_damps(tmp_path: Path):
    """Run 1 of the baseline's commit measured band at 13.3 and run 2, the
    baseline, at 4.0: the fresh commit's 13.3 is a bounce, not a crossing."""
    _commit_probe(tmp_path, BOUNCY)
    base = _head(tmp_path)
    _coverage(tmp_path, **SKIP3)
    _coverage(tmp_path)
    _commit_notes(tmp_path)

    done = _cli(tmp_path, "verify", "--json", **SKIP3)

    _assert_damped(done, _held(1, base))


def test_an_earlier_run_of_the_fresh_commit_over_the_ceiling_damps(tmp_path: Path):
    """Run 1, the baseline, measured band at 4.0 and run 2 of the fresh commit
    at 13.3: verify against run 1 holds the same bounce."""
    _commit_probe(tmp_path, BOUNCY)
    _coverage(tmp_path)
    _commit_notes(tmp_path)
    fresh = _head(tmp_path)
    _coverage(tmp_path, **SKIP3)

    done = _cli(tmp_path, "verify", "--baseline", "1", "--json", **SKIP3)

    _assert_damped(done, _held(2, fresh))
