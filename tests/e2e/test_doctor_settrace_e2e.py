"""End-to-end: a coverage.py lane whose first test replaces the trace function.

tests/test_a.py calls `sys.settrace` and never puts the old function back, and
tests/test_b.py runs every line and branch of `pkg/mod.py:f`. Under one xdist
worker with test_a first, coverage.py's C tracer is gone before test_b runs:
`f` scores 0% and doctor's WARN names tests/test_a.py. Once test_a saves the
trace function and restores it, `f` scores 100% and the WARN is gone.

On CPython 3.14 and later coverage.py measures through sys.monitoring by
default, so `f` scores 100% both times and doctor still WARNs: doctor reads
the test, not the interpreter.

Real git, real CLI, the pytest-cov, pytest-xdist and coverage this suite has
installed. The lane blanks COVERAGE_PROCESS_CONFIG and COV_CORE_DATAFILE, so
the suite's own measurement does not reach into the lane's children.
"""
import json
from pathlib import Path

from coverage import env as coverage_env

from conftest import cli_runner, git_commit_all, git_init_repo, repo_warns
from crapkit.score import parse_scored_tsv

run_cli = cli_runner(timeout=300, encoding="utf-8", errors="replace")

MOD = "def f(x):\n    if x:\n        return 1\n    return 0\n"
REPLACES = "import sys\n\n\ndef test_a():\n    sys.settrace(lambda *a: None)\n"
RESTORES = ("import sys\n\n\ndef test_a():\n    old = sys.gettrace()\n    try:\n"
            "        sys.settrace(lambda *a: None)\n    finally:\n        sys.settrace(old)\n")
COVERS = "from pkg.mod import f\n\n\ndef test_b():\n    assert f(1) == 1\n    assert f(0) == 0\n"
PYPROJECT = '[project]\nname = "pkg"\nversion = "0.1.0"\n'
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
command = "python -m pytest tests -n 1 -p no:cacheprovider -p no:randomly --cov=pkg --cov-branch --cov-report=json:cov.json --junitxml=junit.xml -q"
artifact = "cov.json"
results_artifact = "junit.xml"
parser = "coveragepy"
scopes = ["pkg"]
full_suite = false
env = { COVERAGE_PROCESS_CONFIG = "", COV_CORE_DATAFILE = "" }
"""
WARN = ("WARN lane 'py': tests/test_a.py:5 calls sys.settrace(), which replaces coverage.py's "
        "tracer, and the file never calls gettrace() to save it; save sys.gettrace() before "
        "the call and pass it back in a `finally` or a fixture's teardown, or the rest of the "
        "worker's tests go unmeasured (coverage.py on CPython 3.14 and later measures through "
        "sys.monitoring by default and is not affected)")
# What test_b leaves `f` at while test_a's trace function stands: nothing on
# the C tracer, everything on sys.monitoring.
SILENCED = 1.0 if coverage_env.SYSMON_DEFAULT else 0.0


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    files = {"pkg/__init__.py": "", "pkg/mod.py": MOD, "tests/test_a.py": REPLACES,
             "tests/test_b.py": COVERS, "pyproject.toml": PYPROJECT, "crapkit.toml": CONFIG,
             ".gitignore": ".crapkit/\ncov.json\njunit.xml\n.coverage*\n__pycache__/\nscored.tsv\n"}
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text, encoding="utf-8", newline="\n")
    git_init_repo(repo)
    git_commit_all(repo, "init")
    return repo


def _trace_warns(repo: Path) -> list[str]:
    res = run_cli(repo, "doctor")
    assert res.returncode == 0, res.stdout + res.stderr
    return [line for line in repo_warns(res.stdout) if "coverage.py's tracer" in line]


def _f_cov(repo: Path) -> float:
    res = run_cli(repo, "coverage", "--export", "scored.tsv")
    assert res.returncode == 0, res.stdout + res.stderr
    scored = parse_scored_tsv((repo / "scored.tsv").read_text(encoding="utf-8"))
    (row,) = [row for row in scored if row.long_name.startswith("f(")]
    return row.cov


def test_doctor_warns_until_the_test_restores_the_trace_function(tmp_path):
    repo = _repo(tmp_path)

    assert _trace_warns(repo) == [WARN]
    assert _f_cov(repo) == SILENCED
    report = run_cli(repo, "doctor", "--json")
    assert WARN.removeprefix("WARN ") in json.loads(report.stdout)["warnings"]

    (repo / "tests" / "test_a.py").write_text(RESTORES, encoding="utf-8", newline="\n")
    git_commit_all(repo, "restore the trace function")

    assert _trace_warns(repo) == []
    assert _f_cov(repo) == 1.0
