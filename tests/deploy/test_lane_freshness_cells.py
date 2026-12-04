"""After an edit, coverage --reuse-artifacts --json names the edited file under the lane, under every harness.

A repo with one lane is measured, then src/app.py is edited and not
committed. From the harness's shell, `crapkit coverage --reuse-artifacts
--json` prints the lane with `fresh` false and src/app.py in `changed`, the
verdict the stderr warning reads (lanes-visible-08). Over MCP stdio,
list_worklist and get_next_item carry the same verdict under `lanes`
(lanes-visible-09).

coverage is CLI behavior the harness carries through its shell, so the cells
form one every-harness row with nightly = "core": a nightly run keeps the 3
core-image harnesses and the release candidate runs all 17 (MAP.toml
[every_harness]).

Fresh: the candidate installed as the README's 60-second start installs it.
Upgrade: crapkit N-1 measures the repo, so the stamp is the one N-1 wrote,
and the guide's pip row upgrades it to the candidate: a stamp with no blob
ids reads `legacy_changed`, one with them `changed`.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from kit import profiles, state, wheels
from kit.cells import cell
from kit.mcp_client import McpClient

PACKET = "lanes-visible-08"
ROW = "lanes-visible-08"
HARNESSES = profiles.pins()["harness"]
PIP = "pip in the active environment"
USE_CASES = "coverage, artifact reuse"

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
EDITED = SOURCE + "\n\ndef g(y):\n    return y\n"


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


def _repo(box) -> Path:
    """The fixture repo, committed."""
    repo = box.root / "repo"
    (repo / "src").mkdir(parents=True)
    state.write(repo, {"crapkit.toml": CONFIG, ".gitignore": ".crapkit/\ncov-*.json\n",
                       "src/app.py": SOURCE, "make_cov.py": MAKE_COV})
    if profiles.in_container():
        profiles.allow_container_lane(repo)
    box.run(["git", "init", "-q", "-b", "main"], cwd=repo, expect=0)
    profiles.commit(box, repo, "base")
    return repo


def _in_the_harness_shell(box, key: str) -> None:
    """The pinned harness CLIs on PATH, as their user has them; a harness with
    a command of its own must resolve to it."""
    profiles.add_harnesses(box)
    command = HARNESSES[key].get("command")
    assert command is None or box.which(command), f"{key}: {command} is not on PATH: {box.env['PATH']}"


def assert_the_edit_is_named(box, repo: Path) -> None:
    """The edit, then coverage --reuse-artifacts --json: the lane reads stale
    and names the edited file, and the stderr warning names it too."""
    (repo / "src" / "app.py").write_text(EDITED, encoding="utf-8")

    reused = box.script("crapkit coverage --reuse-artifacts --json", shell="sh", cwd=repo, expect=0)
    lane = json.loads(reused.stdout)["lanes"]["unit"]

    assert (lane["fresh"], lane["changed"], lane["git_error"]) == (
        False, ["src/app.py"], None), box.transcript.text()
    assert lane["state"] in ("changed", "legacy_changed"), reused.stdout
    assert "src/app.py" in reused.stderr, box.transcript.text()


def _fresh(box, templates, key) -> Path:
    """The README's start, the repo measured, the harness's shell."""
    profiles.session_crapkit(box, templates)
    repo = _repo(box)
    box.run(["crapkit", "coverage"], cwd=repo, expect=0)
    _in_the_harness_shell(box, key)
    return repo


def _upgraded(box, candidate, record_property, key) -> Path:
    """N-1 measures the repo, the guide's pip row upgrades it, then the
    harness's shell set up."""
    n1 = wheels.n_minus_1()
    record_property("n_minus_1", n1)
    state.pip_venv(box, "3.12")
    state.pip_install(box, f"crapkit=={n1}")
    repo = _repo(box)
    box.run(["crapkit", "coverage"], cwd=repo, expect=0)
    state.upgrade_to(box, repo, candidate, state.upgrade_line(PIP))
    _in_the_harness_shell(box, key)
    return repo


@pytest.mark.parametrize("key", _harness_cells(
    "lin-lane-fresh", "fresh: README pip start; after an edit, coverage --reuse-artifacts --json "
                      "shows the lane fresh false with the edited path"))
def test_lane_freshness_json_fresh(box, templates, key):
    assert_the_edit_is_named(box, _fresh(box, templates, key))


@pytest.mark.parametrize("key", _harness_cells(
    "lin-up-lane-fresh", "upgrade from N-1 by the guide's pip row over N-1's stamp: after an edit, "
                         "coverage --reuse-artifacts --json shows the lane fresh false with the "
                         "edited path"))
def test_lane_freshness_json_upgrade(box, candidate, record_property, key):
    assert_the_edit_is_named(box, _upgraded(box, candidate, record_property, key))


# --- lanes-visible-09: the agent's MCP reads carry the same verdict ----------------
#
# After the same edit, list_worklist and get_next_item over MCP stdio, the
# client the harness speaks, report the lane fresh false with the edited path.

RANKED = "lanes-visible-09"


def _ranked_cells(prefix: str, scenario: str) -> list:
    """One parameter per pinned harness, each a cell of the lanes-visible-09 row."""
    return [pytest.param(key, id=key, marks=_marks(cell(
        f"{prefix}-{key}", channel="pip venv", harness=key, scenario=scenario,
        use_cases="worklist, next-item, MCP", os="linux", image=spec["image"],
        cadence="nightly", row=RANKED, packet=RANKED)))
        for key, spec in sorted(HARNESSES.items())]


def assert_the_mcp_reads_name_the_edit(box, repo: Path) -> None:
    """The edit, then list_worklist and get_next_item: each answer's `lanes`
    holds unit, fresh false, with src/app.py in `changed`."""
    (repo / "src" / "app.py").write_text(EDITED, encoding="utf-8")

    with McpClient.in_box(box, ["crapkit", "mcp"], cwd=repo) as client:
        client.initialize()
        answers = [client.call(name, {}) for name in ("list_worklist", "get_next_item")]

    for answer in answers:
        lane = answer["structuredContent"]["lanes"]["unit"]
        assert (lane["fresh"], lane["changed"], lane["git_error"]) == (
            False, ["src/app.py"], None), box.transcript.text()
        assert lane["state"] in ("changed", "legacy_changed"), answer


@pytest.mark.parametrize("key", _ranked_cells(
    "lin-lane-fresh-mcp", "fresh: README pip start; after an edit, list_worklist and "
                          "get_next_item report the lane fresh false with the edited path"))
def test_lane_freshness_mcp_fresh(box, templates, key):
    assert_the_mcp_reads_name_the_edit(box, _fresh(box, templates, key))


@pytest.mark.parametrize("key", _ranked_cells(
    "lin-up-lane-fresh-mcp", "upgrade from N-1 by the guide's pip row over N-1's stamp: after an "
                             "edit, list_worklist and get_next_item report the lane fresh false "
                             "with the edited path"))
def test_lane_freshness_mcp_upgrade(box, candidate, record_property, key):
    assert_the_mcp_reads_name_the_edit(box, _upgraded(box, candidate, record_property, key))
