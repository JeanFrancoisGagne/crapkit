"""End-to-end: a coverage.py lane whose test runs `sys.executable -m pkg`.

pytest-cov 7.0.0 dropped its own subprocess measurement, so under it the child
is invisible to coverage unless the coverage configuration carries
`[tool.coverage.run] patch = ["subprocess"]`. doctor WARNs on that repo, naming
the key and crapkit's coverage floor, and exits 0. The function only the child
runs scores 0% before the key and above 0 after it, and the WARN is gone.

Real git, real CLI, the pytest-cov and coverage this suite has installed. The
lane blanks COVERAGE_PROCESS_CONFIG and COV_CORE_DATAFILE, so the suite's own
measurement does not reach into the lane's children.
"""
from importlib.metadata import version
from pathlib import Path

import pytest

from conftest import cli_runner, git_commit_all, git_init_repo
from crapkit.coverage_py import COVERAGE_FLOOR
from crapkit.score import parse_scored_tsv

run_cli = cli_runner(timeout=300, encoding="utf-8", errors="replace")

CORE = ("def parent_only(x):\n    if x:\n        return 1\n    return 0\n\n\n"
        "def child_only(x):\n    if x:\n        return x + 1\n    return 0\n")
MAIN = "import sys\n\nfrom pkg.core import child_only\n\nsys.exit(0 if child_only(1) == 2 else 1)\n"
TEST = ("import subprocess\nimport sys\n\nfrom pkg.core import parent_only\n\n\n"
        "def test_parent():\n    assert parent_only(1) == 1\n\n\n"
        "def test_child():\n"
        "    assert subprocess.run([sys.executable, \"-m\", \"pkg\"]).returncode == 0\n")
PYPROJECT = '[project]\nname = "pkg"\nversion = "0.1.0"\n'
PATCH = '\n[tool.coverage.run]\npatch = ["subprocess"]\n'
CONFIG = """[crapkit]
target = 6

[[scope]]
name = "pkg"
paths = ["pkg"]
languages = ["python"]

[crapkit.scoped_tests]
pkg = "python -m pytest tests -p no:randomly"

[[lane]]
name = "py"
command = "python -m pytest tests -n 0 -p no:cacheprovider -p no:randomly --cov=pkg --cov-branch --cov-report=json:cov.json --junitxml=junit.xml -q"
artifact = "cov.json"
results_artifact = "junit.xml"
parser = "coveragepy"
scopes = ["pkg"]
full_suite = false
env = { COVERAGE_PROCESS_CONFIG = "", COV_CORE_DATAFILE = "" }
"""

pytestmark = pytest.mark.skipif(
    int(version("pytest-cov").split(".")[0]) < 7,
    reason="pytest-cov before 7.0.0 measures subprocesses itself, so the child is never unseen")


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    files = {"pkg/__init__.py": "", "pkg/core.py": CORE, "pkg/__main__.py": MAIN,
             "tests/test_core.py": TEST, "pyproject.toml": PYPROJECT, "crapkit.toml": CONFIG,
             ".gitignore": ".crapkit/\ncov.json\njunit.xml\n.coverage*\n__pycache__/\nscored.tsv\n"}
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text, encoding="utf-8", newline="\n")
    git_init_repo(repo)
    git_commit_all(repo, "init")
    return repo


def _subprocess_warnings(stdout: str) -> list[str]:
    return [line for line in stdout.splitlines()
            if line.startswith("WARN") and "starts a Python subprocess" in line]


def _child_only_cov(repo: Path) -> float:
    res = run_cli(repo, "coverage", "--export", "scored.tsv")
    assert res.returncode == 0, res.stderr
    scored = parse_scored_tsv((repo / "scored.tsv").read_text(encoding="utf-8"))
    (row,) = [row for row in scored if row.long_name.startswith("child_only(")]
    return row.cov


def test_doctor_warns_until_the_patch_key_lets_coverage_see_the_child(tmp_path):
    repo = _repo(tmp_path)

    before = run_cli(repo, "doctor")

    assert before.returncode == 0, before.stdout + before.stderr
    assert _subprocess_warnings(before.stdout) == [
        "WARN lane 'py': tests/test_core.py starts a Python subprocess (sys.executable -m), "
        "and pyproject.toml holds no coverage patch naming subprocess, so pytest-cov 7 and "
        "later measure the parent alone and a function only the child runs scores 0%; add "
        f'`[tool.coverage.run] patch = ["subprocess"]` to pyproject.toml and install `{COVERAGE_FLOOR}`'
    ], before.stdout
    assert _child_only_cov(repo) == 0.0

    with (repo / "pyproject.toml").open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(PATCH)
    git_commit_all(repo, "measure the child")
    after = run_cli(repo, "doctor")

    assert after.returncode == 0, after.stdout + after.stderr
    assert _subprocess_warnings(after.stdout) == [], after.stdout
    assert _child_only_cov(repo) > 0.0
