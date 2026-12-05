"""End-to-end: verify lists each changed function's CRAP before and after.

The probe: `band(x)` at ccn 4 with four tests (CRAP 4.0), `grade(x)` at ccn 2
that no test runs (CRAP 6.0), and `keep(x)`. One commit gives band a fifth
arm with its test (5.0, worse), edits grade and tests both arms (2.0,
improved), adds `half(x)` with a test (new) and leaves keep alone. verify
passes at exit 0 and lists three items; each score is checked against the
baseline row `explain` shows, the row `worklist --json` ranks and the formula.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import cli_runner, git_commit_all, git_init_repo

run_cli = cli_runner(timeout=600, encoding="utf-8", errors="replace",
                     env_extra={"CRAPKIT_OVERRIDE_REASON": None})

# worklist_floor 1 admits grade (ccn 2) and half (ccn 1) to `worklist --json`.
CONFIG = """[crapkit]
target = 6
worklist_floor = 1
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
BEFORE = '''"""Bands and grades."""

def band(x):
    if x < 0:
        return "neg"
    if x == 0:
        return "zero"
    if x < 10:
        return "small"
    return "big"


def grade(x):
    if x > 50:
        return "pass"
    return "fail"


def keep(x):
    return x + 1
'''
AFTER = '''"""Bands and grades."""

def band(x):
    if x < 0:
        return "neg"
    if x == 0:
        return "zero"
    if x < 10:
        return "small"
    if x < 100:
        return "medium"
    return "big"


def grade(x):
    if x > 60:
        return "pass"
    return "fail"


def keep(x):
    return x + 1


def half(x):
    return x / 2
'''
BAND_TESTS = ('from pkg.core import band, grade, half, keep\n\n\n'
              'def test_neg():\n    assert band(-1) == "neg"\n\n\n'
              'def test_zero():\n    assert band(0) == "zero"\n\n\n'
              'def test_small():\n    assert band(5) == "small"\n\n\n'
              'def test_big():\n    assert band(500) == "big"\n\n\n'
              'def test_keep():\n    assert keep(1) == 2\n')
MORE_TESTS = ('\n\ndef test_medium():\n    assert band(50) == "medium"\n\n\n'
              'def test_pass():\n    assert grade(70) == "pass"\n\n\n'
              'def test_fail():\n    assert grade(10) == "fail"\n\n\n'
              'def test_half():\n    assert half(4) == 2\n')
TESTS = "tests/test_core.py"
CORE = "pkg/core.py"
# (long_name, baseline_crap, fresh_crap, status), highest fresh_crap first.
EXPECTED = [("band( x )", 4.0, 5.0, "worse"), ("grade( x )", 6.0, 2.0, "improved"),
            ("half( x )", None, 1.0, "new")]


def _write(repo: Path, core: str, tests: str) -> None:
    (repo / CORE).write_text(core, encoding="utf-8")
    (repo / TESTS).write_text(tests, encoding="utf-8")


def _json(repo: Path, *args: str) -> dict:
    done = run_cli(repo, *args, "--json")
    assert done.returncode == 0, done.stdout + done.stderr
    return json.loads(done.stdout)


@pytest.fixture()
def changed(tmp_path: Path) -> tuple[Path, dict]:
    """The probe measured once, then the change committed; with each touched
    function's baseline row as `explain` shows it before verify runs."""
    repo = tmp_path / "probe"
    (repo / "pkg").mkdir(parents=True)
    (repo / "tests").mkdir()
    (repo / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    _write(repo, BEFORE, BAND_TESTS.replace(", grade, half, keep", ", keep"))
    (repo / "crapkit.toml").write_text(CONFIG, encoding="utf-8")
    (repo / ".gitignore").write_text(".crapkit/\n__pycache__/\n.coverage\n", encoding="utf-8")
    git_init_repo(repo)
    git_commit_all(repo, "bands")
    done = run_cli(repo, "coverage")
    assert done.returncode == 0, done.stdout + done.stderr
    explained = {name: _json(repo, "explain", CORE, name.split("(")[0].strip())
                 for name in ("band( x )", "grade( x )")}
    _write(repo, AFTER, BAND_TESTS + MORE_TESTS)
    git_commit_all(repo, "band medium, grade at 60, half")
    return repo, explained


def _items(payload: dict) -> list[dict]:
    return [item for item in payload["findings"] if item["kind"] == "changed_function"]


def _crap(row: dict) -> float:
    """The CRAP formula by hand: ccn^2 x (1 - cov)^3 + ccn, at a mark's 4 places."""
    return round(row["ccn"] ** 2 * (1 - row["cov"]) ** 3 + row["ccn"], 4)


def test_verify_lists_each_touched_and_new_function_with_both_scores(changed):
    repo, _ = changed

    # The first pass advances the baseline to its own run; --baseline 1 keeps
    # the second judging the same change.
    text = run_cli(repo, "verify", "--baseline", "1")
    payload = _json(repo, "verify", "--baseline", "1")

    assert text.returncode == 0, text.stdout + text.stderr
    assert [line for line in text.stdout.splitlines() if "CHANGED" in line] == [
        f"  CHANGED  {status:<8} crap {'-' if before is None else before} -> {after}  "
        f"{CORE}:{start}  {name}"
        for (name, before, after, status), start in zip(EXPECTED, (3, 15, 25))]
    items = _items(payload)
    assert [(i["long_name"], i["baseline_crap"], i["fresh_crap"], i["status"]) for i in items] == EXPECTED
    assert {(i["fails"], i["exit_code"], i["overridable"], i["dirty"]) for i in items} == {
        (False, None, False, False)}
    assert payload["ok"] is True and (payload["committed_findings"], payload["dirty_findings"]) == (0, 0)


def test_each_score_is_the_stored_row_and_the_formula(changed):
    """baseline_crap is the baseline run's row as `explain` showed it,
    fresh_crap the row `worklist --json` ranks now, and both the formula."""
    repo, explained = changed

    items = {item["long_name"]: item for item in _items(_json(repo, "verify"))}
    ranked = {row["function"]: row for row in _json(repo, "worklist")["active"]}

    for name in ("band( x )", "grade( x )"):
        (function,) = [f for f in explained[name]["functions"] if f["long_name"] == name]
        (base,) = [run for run in function["history"] if run["run_id"] == 1]
        assert items[name]["baseline_crap"] == round(base["crap"], 4) == _crap(base), name
    for name, item in items.items():
        assert item["fresh_crap"] == round(ranked[name]["crap"], 4) == _crap(ranked[name]), name
