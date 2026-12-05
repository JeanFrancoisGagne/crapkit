"""End-to-end: the combine recipe docs/lanes.md prints under "Several lanes on one file".

A fixture repo holds one function with two branches. The `impl` testpath's test
runs one branch and the `conform` testpath's test runs the other, one test file
in each. The test reads the section's command block and runs each line as
printed: two pytest runs under coverage.py, each with its own COVERAGE_FILE,
then `coverage combine`, `coverage json -o` and `crapkit verify
--reuse-artifacts`. The function then reads at cov 1.0. Reading the commands
from the page keeps the page and this test from drifting apart.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import sys
from itertools import takewhile
from pathlib import Path

import hang_guard

from conftest import child_env, cli_runner, git_commit_all, git_init_repo

run_cli = cli_runner(encoding="utf-8")

PAGE = Path(__file__).resolve().parents[2] / "docs" / "lanes.md"
SECTION = "### Several lanes on one file"
_ASSIGNMENT = re.compile(r"^[A-Z_][A-Z0-9_]*=")

# The words a recipe line starts with, as this interpreter runs them. crapkit
# runs through run_cli like every other e2e call.
PROGRAMS = {"python": [sys.executable], "coverage": [sys.executable, "-m", "coverage"]}

# The lane runs the `impl` half alone, so its own run leaves `grade` short of
# full coverage. Its env clears the suite's own coverage settings, as every
# fixture lane that runs pytest-cov does.
CONFIG = """[crapkit]
target = 6

[[scope]]
name = "impl"
paths = ["impl"]
languages = ["python"]

[[lane]]
name = "py"
command = "python -m pytest impl --cov --cov-branch --cov-report=json:.crapkit/cov/py.json"
artifact = ".crapkit/cov/py.json"
parser = "coveragepy"
scopes = ["impl"]
full_suite = false
env = { COVERAGE_PROCESS_CONFIG = "", COV_CORE_DATAFILE = "", COVERAGE_FILE = "" }
"""

FILES = {
    "impl/__init__.py": "",
    "impl/grade.py": 'def grade(score):\n    if score >= 50:\n        return "pass"\n    return "fail"\n',
    "impl/test_grade.py": ("from impl.grade import grade\n\n\n"
                           'def test_a_high_score_passes():\n    assert grade(70) == "pass"\n'),
    "conform/test_conform.py": ("from impl.grade import grade\n\n\n"
                                'def test_a_low_score_fails():\n    assert grade(10) == "fail"\n'),
    "pytest.ini": "[pytest]\n",
    ".gitignore": ".crapkit/\n.coverage*\n.pytest_cache/\n__pycache__/\n",
    "crapkit.toml": CONFIG,
}


def _repo(root: Path) -> Path:
    repo = root / "repo"
    for rel, body in FILES.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(body, encoding="utf-8")
    git_init_repo(repo)
    git_commit_all(repo, "one function, a test file per testpath")
    return repo


def _recipe() -> list[str]:
    """The lines of the first plain fence in the section."""
    text = PAGE.read_text(encoding="utf-8")
    assert f"\n{SECTION}\n" in text, f"docs/lanes.md has no {SECTION!r} section"
    body = re.split(r"^#{2,3} ", text.split(f"\n{SECTION}\n", 1)[1], maxsplit=1, flags=re.M)[0]
    fence = re.search(r"^```\n(.*?)^```", body, re.M | re.S)
    assert fence, f"{SECTION!r} prints no command block"
    return fence.group(1).splitlines()


def _parsed(line: str) -> tuple[dict[str, str], list[str]]:
    """The line's leading NAME=value assignments, and the command after them."""
    words = shlex.split(line)
    assignments = list(takewhile(_ASSIGNMENT.match, words))
    return dict(word.split("=", 1) for word in assignments), words[len(assignments):]


def _unmeasured(assigned: dict[str, str]) -> dict:
    """The child environment less the suite's own coverage settings, which
    would measure the fixture's runs into the suite's data, plus the line's
    assignments."""
    dropped = {key: None for key in os.environ if key.startswith(("COVERAGE_", "COV_CORE_"))}
    return child_env({**dropped, **assigned})


def _run(repo: Path, line: str):
    assigned, (program, *args) = _parsed(line)
    if program == "crapkit":
        return run_cli(repo, *args)
    return hang_guard.run([*PROGRAMS[program], *args], cwd=repo, text=True, encoding="utf-8",
                          errors="replace", env=_unmeasured(assigned))


def test_each_pytest_half_writes_its_own_coverage_data_file():
    """pytest-cov deletes its data file when a run starts, so two halves on
    one file keep only the second."""
    files = [assigned.get("COVERAGE_FILE") for assigned, argv in map(_parsed, _recipe())
             if argv[:3] == ["python", "-m", "pytest"]]

    assert len(files) == 2 and None not in files and len(set(files)) == 2, files


def _cov(repo: Path) -> float:
    """`grade`'s coverage in the newest run."""
    brief = run_cli(repo, "brief", "impl/grade.py", "grade", "--json")
    assert brief.returncode == 0, brief.stderr
    return json.loads(brief.stdout)["scored"]["cov"]


def test_the_combined_artifact_scores_a_function_both_halves_cover_at_full_coverage(tmp_path):
    """The lane's own run measures one half and is the baseline verify judges
    the combined artifact against."""
    repo = _repo(tmp_path)
    measured = run_cli(repo, "coverage")
    assert measured.returncode == 0, measured.stderr
    assert _cov(repo) < 1.0

    for line in _recipe():
        ran = _run(repo, line)
        assert ran.returncode == 0, f"{line}\n{ran.stdout}\n{ran.stderr}"

    assert _cov(repo) == 1.0
