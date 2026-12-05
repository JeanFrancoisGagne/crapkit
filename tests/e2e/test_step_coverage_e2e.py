"""`crapkit step-coverage` on the demo's python package, end to end.

tools/demo/fixture goes through `crapkit init`, `doctor` and `coverage` as a
new user's repo does, and nothing there mentions the step mode. Then the repo
writes a `[crapkit.step_coverage]` template, the lane's own pytest-cov run of
the suite, and each step is the working tree against HEAD: an untested ccn-5
function added to calc/grade.py, a new module no test imports, and a test that
calls the function.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import child_env, git, git_commit_all, git_init_repo, run_cli

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tools" / "demo" / "fixture"
ARTIFACT = ".crapkit/cov/py.json"
# The suite's own coverage arms every Python child; the lane opts its children out.
QUIET = 'env = { COVERAGE_PROCESS_CONFIG = "", COV_CORE_DATAFILE = "" }\n'
SUITE = "{python} -m pytest tests -q -p no:cacheprovider --cov --cov-branch"
TEMPLATE = f"{SUITE} --cov-report=json:{ARTIFACT}"

# ccn 5: four ifs. Appended to calc/grade.py, its def lands on line 23.
BAND = ('\n\ndef band_of(score, curve):\n'
        '    """Where a curved score lands."""\n'
        '    if curve > 10:\n        curve = 10\n'
        '    if score + curve >= 90:\n        return "top"\n'
        '    if score + curve >= 50:\n        return "middle"\n'
        '    if score < 0:\n        return "invalid"\n'
        '    return "bottom"\n')
BAND_LINES = tuple(range(21, 34))
# No test imports calc/grade.py, so coverage.py lists every statement of it
# missing: the def line too, and never the docstring.
UNIMPORTED = (23, *range(25, 34))
FRESH = "def fresh(x):\n    if x:\n        return 1\n    return 2\n"
CALLS = "from calc.grade import band_of\n\n\ndef test_band_of_a_top_score():\n    assert band_of(95, 0) == \"top\"\n"
ROW = re.compile(r"^  (?P<path>\S+):(?P<line>\d+)  (?P<function>.+?)  ccn (?P<ccn>\d+)  "
                 r"cov (?P<cov>\d+)%  crap (?P<crap>[\d.]+)  (?P<remedy>[\w-]+); (?P<said>.*)$")


def _rows(out: str) -> dict[str, dict]:
    """Each printed row, by `path:function name`."""
    rows = [match.groupdict() for match in map(ROW.match, out.splitlines()) if match]
    return {f"{row['path']}:{row['function'].split('(')[0].strip()}": row for row in rows}


def _unrun(row: dict) -> tuple[int, ...]:
    said = row["said"].partition("changed lines no test ran: ")[2]
    return tuple(int(number) for number in said.split(",")) if said else ()


def _step_coverage(repo: Path) -> tuple[subprocess.CompletedProcess, dict[str, dict]]:
    result = run_cli(repo, "step-coverage")
    assert result.returncode == 0, result.stdout + result.stderr
    return result, _rows(result.stdout)


def _append(repo: Path, name: str, text: str) -> None:
    with open(repo / name, "ab") as handle:
        handle.write(text.encode("utf-8"))


@pytest.fixture
def demo(tmp_path, on_a_host) -> Path:
    """The demo package, committed, after init, doctor and a coverage run, with
    the step template committed on top."""
    repo = tmp_path / "ledger"
    shutil.copytree(FIXTURE, repo, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".crapkit",
                                                                 ".coverage", "crapkit.toml"))
    git_init_repo(repo)
    git(repo, "config", "core.autocrlf", "false")
    git_commit_all(repo, "ledger")
    onboarding = [run_cli(repo, *command) for command in (("init",), ("doctor",), ("coverage",))]
    assert [result.returncode for result in onboarding] == [0, 0, 0], onboarding
    assert not [result for result in onboarding
                if re.search("step.coverage", result.stdout + result.stderr)], onboarding
    config = (repo / "crapkit.toml").read_text(encoding="utf-8")
    lane = config.replace('scopes = ["calc"]\n', 'scopes = ["calc"]\n' + QUIET, 1)
    (repo / "crapkit.toml").write_text(f"{lane}\n[crapkit.step_coverage]\ncalc = \"{TEMPLATE}\"\n",
                                       encoding="utf-8")
    git_commit_all(repo, "crapkit")
    return repo


def test_an_untested_function_and_a_module_no_test_imports_print_their_rows(demo):
    _append(demo, "calc/grade.py", BAND)
    (demo / "calc/fresh.py").write_text(FRESH, encoding="utf-8")

    result, rows = _step_coverage(demo)

    band, fresh = rows["calc/grade.py:band_of"], rows["calc/fresh.py:fresh"]
    assert (band["line"], band["ccn"], band["cov"], band["crap"], band["remedy"]) == (
        "23", "5", "0", "30.0", "add-tests")
    assert band["said"] == ("no test loads this file; changed lines no test ran: "
                            + ",".join(map(str, UNIMPORTED)))
    assert (fresh["line"], fresh["ccn"], fresh["crap"]) == ("1", "2", "6.0")
    assert fresh["said"].startswith("no test loads this file")
    assert "step-coverage: 2 changed file(s), 2 function(s) touched (advisory, writes no run)" in result.stdout
    assert re.search(r"^  scope 'calc': lane 'py', runner exit 0, ", result.stdout, re.M)


def _coverage_py(repo: Path, out: Path) -> dict:
    """coverage.py's own JSON for the working tree, written outside the repo."""
    env = child_env({"COVERAGE_FILE": str(out / ".coverage"), "COVERAGE_PROCESS_CONFIG": "",
                     "COV_CORE_DATAFILE": ""})
    command = SUITE.replace("{python}", sys.executable).split() + [f"--cov-report=json:{out / 'py.json'}"]
    subprocess.run(command, cwd=repo, env=env, check=True, capture_output=True)
    files = json.loads((out / "py.json").read_text(encoding="utf-8"))["files"]
    # coverage.py keys a file by the OS's own spelling: calc\grade.py on Windows.
    return {key.replace("\\", "/"): value for key, value in files.items()}["calc/grade.py"]


def test_a_test_that_calls_the_function_moves_its_row_to_what_coverage_py_reports(demo, tmp_path):
    _append(demo, "calc/grade.py", BAND)
    (demo / "tests/test_grade.py").write_text(CALLS, encoding="utf-8")

    _, rows = _step_coverage(demo)
    reported = _coverage_py(demo, tmp_path)

    band = rows["calc/grade.py:band_of"]
    assert band["said"].startswith("changed lines no test ran: ")
    assert 0 < int(band["cov"]) < 100 and float(band["crap"]) < 30.0
    assert _unrun(band) == tuple(line for line in sorted(reported["missing_lines"])
                                 if line in BAND_LINES)
