"""A lane command problem stops only coverage, under every harness.

A repo measured by its lane `unit` gains a lane `narrow` whose pytest command
narrows a full-suite run. From the harness's shell, `crapkit mcp` starts and
answers list_worklist and get_next_item, check_config reports the FAIL row,
and `crapkit coverage` exits 3 naming the lane (lanes-visible-10).

The server and coverage are CLI behavior the harness carries through its
shell, so the cells form one every-harness row with nightly = "core": a
nightly run keeps the 3 core-image harnesses and the release candidate runs
all 17 (MAP.toml [every_harness]).

Fresh: the candidate installed as the README's 60-second start installs it.
Upgrade: crapkit N-1 measures the repo, the guide's pip row upgrades it to the
candidate, and the narrowing lane is added after the upgrade.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from kit import profiles, state, wheels
from kit.cells import cell

PACKET = "lanes-visible-10"
ROW = "lanes-visible-10"
HARNESSES = profiles.pins()["harness"]
PIP = "pip in the active environment"
USE_CASES = "coverage, mcp, doctor, lane lint"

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
command = "python make_cov.py"
artifact = "cov-unit.json"
parser = "coveragepy"
scopes = ["src"]
full_suite = false
"""
NARROW = """
[[lane]]
name = "narrow"
command = "python -m pytest tests --cov=src"
artifact = "cov-narrow.json"
parser = "coveragepy"
scopes = ["src"]
"""
REFUSAL = "lane 'narrow': positional argument 'tests' narrows a full-suite coverage run"
# A coverage.py report for src/app.py, written by the lane itself so the lane
# needs no test runner.
MAKE_COV = (
    "import json\n"
    "report = {'meta': {'branch_coverage': True}, 'files': {'src/app.py': {'functions': {\n"
    "    'f': {'start_line': 1, 'executed_lines': [1, 2], 'missing_lines': [],\n"
    "          'summary': {'covered_lines': 2, 'num_statements': 2,\n"
    "                      'num_branches': 0, 'covered_branches': 0}}}}}}\n"
    "open('cov-unit.json', 'w', encoding='utf-8').write(json.dumps(report))\n"
)
SOURCE = "def f(x):\n    return x\n"


def _marks(decorator) -> list:
    """The marks a decorator puts on a test."""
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


def _repo(box) -> Path:
    """The fixture repo with the unit lane alone, committed."""
    repo = box.root / "repo"
    (repo / "src").mkdir(parents=True)
    state.write(repo, {"crapkit.toml": CONFIG, ".gitignore": ".crapkit/\ncov-*.json\n",
                       "src/app.py": SOURCE, "make_cov.py": MAKE_COV})
    if profiles.in_container():
        profiles.allow_container_lane(repo)
    box.run(["git", "init", "-q", "-b", "main"], cwd=repo, expect=0)
    profiles.commit(box, repo, "base")
    return repo


def _narrowed(box, repo: Path) -> None:
    (repo / "crapkit.toml").write_text(CONFIG + NARROW, encoding="utf-8")
    profiles.commit(box, repo, "add a lane that narrows its run")


def _in_the_harness_shell(box, key: str) -> None:
    profiles.add_harnesses(box)
    command = HARNESSES[key].get("command")
    assert command is None or box.which(command), f"{key}: {command} is not on PATH: {box.env['PATH']}"


def _served(box, repo: Path) -> dict:
    """The server's replies to list_worklist, get_next_item and check_config."""
    calls = ["list_worklist", "get_next_item", "check_config"]
    frames = [{"jsonrpc": "2.0", "id": 0, "method": "initialize",
               "params": {"protocolVersion": "2025-06-18", "capabilities": {}}}]
    frames += [{"jsonrpc": "2.0", "id": at, "method": "tools/call",
                "params": {"name": name, "arguments": {}}} for at, name in enumerate(calls, 1)]
    served = box.run(["crapkit", "mcp", "--repo", str(repo)], cwd=repo, expect=0,
                     input="\n".join(map(json.dumps, frames)) + "\n")
    replies = {m["id"]: m["result"] for m in map(json.loads, served.stdout.strip().splitlines())}
    return {name: replies[at] for at, name in enumerate(calls, 1)}


def assert_only_coverage_stops(box, repo: Path) -> None:
    """The reads answer, check_config FAILs the lane, coverage exits 3."""
    replies = _served(box, repo)
    coverage = box.script("crapkit coverage", shell="sh", cwd=repo, expect=3)

    assert replies["list_worklist"]["isError"] is False, box.transcript.text()
    assert replies["get_next_item"]["isError"] is False, box.transcript.text()
    assert REFUSAL in replies["check_config"]["content"][0]["text"], box.transcript.text()
    assert REFUSAL in coverage.stderr, box.transcript.text()


def _fresh(box, templates, key) -> Path:
    """The README's start, the repo measured, the narrowing lane added."""
    profiles.session_crapkit(box, templates)
    repo = _repo(box)
    box.run(["crapkit", "coverage"], cwd=repo, expect=0)
    _narrowed(box, repo)
    _in_the_harness_shell(box, key)
    return repo


def _upgraded(box, candidate, record_property, key) -> Path:
    """N-1 measures the repo, the guide's pip row upgrades it, then the
    narrowing lane is added and the harness's shell set up."""
    n1 = wheels.n_minus_1()
    record_property("n_minus_1", n1)
    state.pip_venv(box, "3.12")
    state.pip_install(box, f"crapkit=={n1}")
    repo = _repo(box)
    box.run(["crapkit", "coverage"], cwd=repo, expect=0)
    state.upgrade_to(box, repo, candidate, state.upgrade_line(PIP))
    _narrowed(box, repo)
    _in_the_harness_shell(box, key)
    return repo


@pytest.mark.parametrize("key", _harness_cells(
    "lin-lane-lint", "fresh: README pip start; with a lane that narrows its run the MCP reads "
                     "answer, check_config FAILs it and coverage exits 3 naming it"))
def test_lane_lint_fresh(box, templates, key):
    assert_only_coverage_stops(box, _fresh(box, templates, key))


@pytest.mark.parametrize("key", _harness_cells(
    "lin-up-lane-lint", "upgrade from N-1 by the guide's pip row, then a lane that narrows its "
                        "run: the MCP reads answer, check_config FAILs it, coverage exits 3"))
def test_lane_lint_upgrade(box, candidate, record_property, key):
    assert_only_coverage_stops(box, _upgraded(box, candidate, record_property, key))
