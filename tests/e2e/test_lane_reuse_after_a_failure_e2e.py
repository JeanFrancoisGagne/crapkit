"""End-to-end: `--reuse-unchanged` reruns a lane whose last results recorded a
failing test, and reuses it once its results are green. Real git, real CLI.

The repo holds two tests, and one fails once: it fails while a marker file
exists and deletes the marker as it runs. Through 0.8.1 the lane's first run
recorded that failure and every `--reuse-unchanged` after it reused the lane
and reported the same failure without running anything. `--reuse-artifacts`
stays the caller's request to score the files as they are.

The lane script counts its runs in `runs.txt`, so each test can say whether
the lane ran. The marker, the counter and both reports are gitignored, so the
tree stays clean and the whole-tree proof holds between runs.
"""
import json
import subprocess
from pathlib import Path

import pytest

from conftest import run_cli

LANE = """import json, os
with open('runs.txt', 'a', encoding='utf-8') as fh:
    fh.write('run\\n')
app = os.path.join(os.getcwd(), 'src', 'app.ts')
cov = {app: {'path': app,
             'fnMap': {'0': {'name': 'f', 'decl': {'start': {'line': 1}},
                             'loc': {'start': {'line': 1}, 'end': {'line': 3}}}},
             'f': {'0': 1}, 'branchMap': {}, 'b': {}}}
with open('cov.json', 'w', encoding='utf-8') as fh:
    json.dump(cov, fh)
flaky = '<testcase classname="tests.test_grade" name="test_flaky"/>'
if os.path.exists('flaky.marker'):
    os.remove('flaky.marker')
    flaky = ('<testcase classname="tests.test_grade" name="test_flaky">'
             '<failure>boom</failure></testcase>')
steady = '<testcase classname="tests.test_grade" name="test_steady"/>'
with open('junit.xml', 'w', encoding='utf-8') as fh:
    fh.write('<testsuite>' + flaky + steady + '</testsuite>')
"""

TOML = (
    '[crapkit]\ntarget = 6\n\n'
    '[[scope]]\nname = "src"\npaths = ["src"]\nlanguages = ["typescript"]\n\n'
    '[[lane]]\nname = "unit"\ncommand = "python lane.py"\nartifact = "cov.json"\n'
    'parser = "istanbul"\nscopes = ["src"]\nresults_artifact = "junit.xml"\n'
)

FLAKY = "tests.test_grade::test_flaky"
RERUN = "crapkit: lane 'unit': rerunning: its last run recorded 1 failing test; it runs again"
REUSED = "crapkit: lane 'unit': measurement inputs unchanged; reusing without rerun"


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "app.ts").write_text("export function f() { return 1; }\n", encoding="utf-8")
    (repo / "lane.py").write_text(LANE, encoding="utf-8")
    (repo / "crapkit.toml").write_text(TOML, encoding="utf-8")
    (repo / ".gitignore").write_text(".crapkit/\ncov.json\njunit.xml\nruns.txt\nflaky.marker\n",
                                     encoding="utf-8")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "-c", "commit.gpgsign=false",
                    "commit", "-q", "-m", "init"], cwd=repo, check=True, capture_output=True)
    (repo / "flaky.marker").write_text("fail once\n", encoding="utf-8")
    return repo


def _runs(repo: Path) -> int:
    return len((repo / "runs.txt").read_text(encoding="utf-8").splitlines())


def _coverage(repo: Path, *flags: str):
    """One `crapkit coverage --json`, its exit code and stderr, and the lane's record."""
    done = run_cli(repo, "coverage", "--json", *flags)
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stderr, json.loads(done.stdout)["lanes"]["unit"]


def _red_first_run(repo: Path) -> None:
    stderr, lane = _coverage(repo)
    assert lane["failures"] == [FLAKY], stderr
    assert _runs(repo) == 1


def test_a_red_lane_reruns_and_its_green_results_then_reuse(repo: Path):
    _red_first_run(repo)

    stderr, lane = _coverage(repo, "--reuse-unchanged")
    assert RERUN in stderr, stderr
    assert REUSED not in stderr, stderr
    assert _runs(repo) == 2 and lane["failures"] == [], stderr
    assert lane["rerun_reason"] == "its last run recorded 1 failing test; it runs again"

    stderr, lane = _coverage(repo, "--reuse-unchanged")
    assert REUSED in stderr, stderr
    assert _runs(repo) == 2 and lane["failures"] == [] and lane["rerun_reason"] == "", stderr


def test_reuse_artifacts_still_scores_the_red_results_without_running_the_lane(repo: Path):
    _red_first_run(repo)

    stderr, lane = _coverage(repo, "--reuse-artifacts")
    assert _runs(repo) == 1, stderr
    assert lane["failures"] == [FLAKY], stderr
    assert "rerunning" not in stderr, stderr
