"""A held-out lane stays out of a bare coverage and runs by name, under every harness.

A repo declares lanes `unit` and `hidden`, and `hidden` carries
role = "held_out". From the harness's shell, a bare `crapkit coverage` runs
unit alone and names no hidden lane on stdout or stderr, and
`crapkit coverage --lane hidden --json` measures hidden into a run of kind
held_out whose `lanes` provenance holds hidden alone (lanes-visible-04).

coverage is CLI behavior the harness carries through its shell, so the cells
form one every-harness row with nightly = "core": a nightly run keeps the 3
core-image harnesses and the release candidate runs all 17 (MAP.toml
[every_harness]).

Fresh: the candidate installed as the README's 60-second start installs it.
Upgrade: crapkit N-1 measures the repo with no role, so its store and config
are 0.8.1's, the guide's pip row upgrades it to the candidate, and the role is
added after the upgrade.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from kit import profiles, state, wheels
from kit.cells import cell

PACKET = "lanes-visible-04"
ROW = "lanes-visible-04"
HARNESSES = profiles.pins()["harness"]
PIP = "pip in the active environment"
USE_CASES = "coverage, held-out lane"

CONFIG = """[crapkit]
target = 6

[[scope]]
name = "src"
paths = ["src"]
languages = ["python"]

[exclude]
globs = ["make_cov.py"]

[[lane]]
name = "unit"
command = "python make_cov.py unit"
artifact = "cov-unit.json"
parser = "coveragepy"
scopes = ["src"]
full_suite = false

[[lane]]
name = "hidden"
command = "python make_cov.py hidden"
artifact = "cov-hidden.json"
parser = "coveragepy"
scopes = ["src"]
full_suite = false
"""
ROLE = 'role = "held_out"\n'
# A coverage.py report for src/app.py, written by the lane itself so the lane
# needs no test runner; each run appends the lane's name to runs.log.
MAKE_COV = (
    "import json, sys\n"
    "lane = sys.argv[1]\n"
    "open('runs.log', 'a', encoding='ascii').write(lane + '\\n')\n"
    "report = {'meta': {'branch_coverage': True}, 'files': {'src/app.py': {'functions': {\n"
    "    'f': {'start_line': 1, 'executed_lines': [1, 2], 'missing_lines': [],\n"
    "          'summary': {'covered_lines': 2, 'num_statements': 2,\n"
    "                      'num_branches': 0, 'covered_branches': 0}}}}}}\n"
    "open('cov-' + lane + '.json', 'w', encoding='utf-8').write(json.dumps(report))\n"
)
SOURCE = "def f(x):\n    return x\n"


def _marks(decorator) -> list:
    """The marks a decorator puts on a test. A lambda would not do: pytest
    reads one as a mark argument, not as the test."""
    def test():
        pass
    return decorator(test).pytestmark


def _harness_cells(prefix: str, scenario: str) -> list:
    """One parameter per pinned harness, each marked by @cell as a cell of the
    row, in the image pins.toml runs that harness in."""
    return [pytest.param(key, id=key, marks=_marks(cell(
        f"{prefix}-{key}", channel="pip venv", harness=key, scenario=scenario, use_cases=USE_CASES,
        os="linux", image=spec["image"], cadence="nightly", row=ROW, packet=PACKET)))
        for key, spec in sorted(HARNESSES.items())]


def _repo(box, config: str) -> Path:
    """The fixture repo with `config`, committed."""
    repo = box.root / "repo"
    (repo / "src").mkdir(parents=True)
    state.write(repo, {"crapkit.toml": config, ".gitignore": ".crapkit/\ncov-*.json\nruns.log\n",
                       "src/app.py": SOURCE, "make_cov.py": MAKE_COV})
    if profiles.in_container():
        profiles.allow_container_lane(repo)
    box.run(["git", "init", "-q", "-b", "main"], cwd=repo, expect=0)
    profiles.commit(box, repo, "base")
    return repo


def _ran(repo: Path) -> list[str]:
    log = repo / "runs.log"
    return log.read_text(encoding="ascii").split() if log.is_file() else []


def _in_the_harness_shell(box, key: str) -> None:
    """The pinned harness CLIs on PATH, as their user has them; a harness with
    a command of its own must resolve to it."""
    profiles.add_harnesses(box)
    command = HARNESSES[key].get("command")
    assert command is None or box.which(command), f"{key}: {command} is not on PATH: {box.env['PATH']}"


def assert_hidden_runs_only_by_name(box, repo: Path) -> None:
    """A bare coverage runs unit and names no hidden lane; --lane hidden --json
    measures hidden into a held-out run."""
    before = _ran(repo)

    bare = box.script("crapkit coverage", shell="sh", cwd=repo, expect=0)
    after_bare = _ran(repo)
    held = box.script("crapkit coverage --lane hidden --json", shell="sh", cwd=repo, expect=0)
    printed = json.loads(held.stdout)

    assert "hidden" not in bare.stdout + bare.stderr, box.transcript.text()
    assert after_bare == [*before, "unit"], box.transcript.text()
    assert _ran(repo) == [*after_bare, "hidden"], box.transcript.text()
    assert (printed["kind"], list(printed["lanes"])) == ("held_out", ["hidden"]), held.stdout


def _add_the_role(box, repo: Path) -> None:
    (repo / "crapkit.toml").write_text(CONFIG + ROLE, encoding="utf-8")
    profiles.commit(box, repo, "hold out the hidden lane")


def _fresh(box, templates, key) -> Path:
    """The README's start, the repo with the role, the harness's shell."""
    profiles.session_crapkit(box, templates)
    repo = _repo(box, CONFIG + ROLE)
    _in_the_harness_shell(box, key)
    return repo


def _upgraded(box, candidate, record_property, key) -> Path:
    """N-1 measures the repo with no role, the guide's pip row upgrades it,
    then the role is added and the harness's shell set up."""
    n1 = wheels.n_minus_1()
    record_property("n_minus_1", n1)
    state.pip_venv(box, "3.12")
    state.pip_install(box, f"crapkit=={n1}")
    repo = _repo(box, CONFIG)
    box.run(["crapkit", "coverage"], cwd=repo, expect=0)
    state.upgrade_to(box, repo, candidate, state.upgrade_line(PIP))
    _add_the_role(box, repo)
    _in_the_harness_shell(box, key)
    return repo


@pytest.mark.parametrize("key", _harness_cells(
    "lin-held-out", "fresh: README pip start; a bare coverage names no held-out lane and "
                    "coverage --lane hidden --json measures it into a held_out run"))
def test_held_out_lane_fresh(box, templates, key):
    assert_hidden_runs_only_by_name(box, _fresh(box, templates, key))


@pytest.mark.parametrize("key", _harness_cells(
    "lin-up-held-out", "upgrade from N-1 by the guide's pip row, then the role added: a bare coverage "
                       "names no held-out lane and coverage --lane hidden --json measures it"))
def test_held_out_lane_upgrade(box, candidate, record_property, key):
    assert_hidden_runs_only_by_name(box, _upgraded(box, candidate, record_property, key))
