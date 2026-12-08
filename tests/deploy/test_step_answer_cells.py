"""Neutral `crapkit step` with mission-6 (`[crapkit.step_coverage]`): fresh and upgrade.

Runs `crapkit step-coverage`, verifies `crapkit step` shows the fresh step answer
(`coverage_source: "step"`, cov and uncovered changed lines), edits the measured
file, and verifies `crapkit step` marks the answer as moved for an earlier tree
while keeping last-run coverage.
"""
from __future__ import annotations

import json
from pathlib import Path

from kit import profiles, state, wheels
from kit.cells import cell

PACKET = "protocol-2-step-15"
PIP = "pip in the active environment"
USE_CASES = "neutral step command reading mission-6 answer, fresh and upgrade"

TOML_M6 = """[crapkit]
target = 6

[[scope]]
name = "calc"
paths = ["calc"]
languages = ["python"]

[[lane]]
name = "py"
command = "python -m pytest -q --cov=calc --cov-branch --cov-report=json:.crapkit/cov/py.json"
artifact = ".crapkit/cov/py.json"
parser = "coveragepy"
scopes = ["calc"]
container_ok = true

[crapkit.step_coverage]
calc = "python -m pytest -q --cov=calc --cov-branch --cov-report=json:.crapkit/cov/py.json"
"""

TOML_LEGACY = """[crapkit]
target = 6

[[scope]]
name = "calc"
paths = ["calc"]
languages = ["python"]

[[lane]]
name = "py"
command = "python -m pytest -q --cov=calc --cov-branch --cov-report=json:.crapkit/cov/py.json"
artifact = ".crapkit/cov/py.json"
parser = "coveragepy"
scopes = ["calc"]
container_ok = true
"""

CLEAN = "def grade(n):\n    if n > 1:\n        return n + 1\n    return n\n"
TEST_BASE = "from calc.grade import grade\n\ndef test_grade():\n    assert grade(2) == 3\n"
SPRAWL = (
    "def sprawl(n):\n"
    + "".join(f"    if n == {i}:\n        return {i * 10}\n" for i in range(1, 8))
    + "    return n\n"
)
TEST_SPRAWL = "from calc.grade import sprawl\n\ndef test_sprawl_one():\n    assert sprawl(1) == 10\n"


def _make_repo(box, name: str, toml: str) -> Path:
    repo = box.root / name
    (repo / "calc").mkdir(parents=True)
    (repo / "tests").mkdir(parents=True)
    state.write(repo, {
        "crapkit.toml": toml,
        ".gitignore": ".crapkit/\n.coverage\n__pycache__/\n.pytest_cache/\n",
        "calc/__init__.py": "",
        "calc/grade.py": CLEAN,
        "tests/test_grade.py": TEST_BASE,
    })
    box.run(["git", "init", "-q", "-b", "main"], cwd=repo, expect=0)
    profiles.commit(box, repo, "base")
    return repo


def _assert_fresh_then_moved(box, repo: Path) -> None:
    box.run(["crapkit", "coverage"], cwd=repo, expect=0)
    state.write(repo, {
        "calc/grade.py": CLEAN + "\n\n" + SPRAWL,
        "tests/test_grade.py": TEST_BASE + "\n" + TEST_SPRAWL,
    })
    box.run(["crapkit", "step-coverage"], cwd=repo, expect=0)

    fresh_json = json.loads(
        box.run(["crapkit", "step", "--json", "--path", "calc/grade.py"], cwd=repo, expect=0).stdout,
    )
    fn_fresh = fresh_json["roots"][0]["functions"][0]
    assert fresh_json["coverage_source"] == "step", fresh_json
    assert fresh_json["step_answer"] == {"state": "fresh"}, fresh_json
    assert fresh_json["commands"] == {"step_coverage": "crapkit step-coverage"}, fresh_json
    assert fn_fresh["cov"] is not None and fn_fresh["cov"] > 0.0, fn_fresh
    assert fn_fresh["loaded"] is True and len(fn_fresh["uncovered_changed_lines"]) > 0, fn_fresh

    fresh_txt = box.run(["crapkit", "step", "--path", "calc/grade.py"], cwd=repo, expect=0).stdout
    assert "coverage: step" in fresh_txt, fresh_txt
    assert "coverage: last run" not in fresh_txt, fresh_txt
    assert "changed lines no test ran:" in fresh_txt, fresh_txt

    state.write(repo, {"calc/grade.py": CLEAN + "\n\n" + SPRAWL + "# post-measure edit\n"})
    moved_json = json.loads(
        box.run(["crapkit", "step", "--json", "--path", "calc/grade.py"], cwd=repo, expect=0).stdout,
    )
    fn_moved = moved_json["roots"][0]["functions"][0]
    assert moved_json["coverage_source"] == "last_run", moved_json
    assert moved_json["step_answer"] == {"state": "moved", "moved_files": ["calc/grade.py"]}, moved_json
    assert fn_moved["cov"] is None and "uncovered_changed_lines" not in fn_moved, fn_moved

    moved_txt = box.run(["crapkit", "step", "--path", "calc/grade.py"], cwd=repo, expect=0).stdout
    assert "coverage: last run" in moved_txt, moved_txt
    assert "earlier tree" in moved_txt and "calc/grade.py" in moved_txt, moved_txt
    assert "crapkit step-coverage" in moved_txt, moved_txt


@cell("lin-step-answer-fresh", channel="pip venv", harness="none",
      scenario="fresh: `crapkit step` with `[crapkit.step_coverage]` shows fresh answer then moved after edit",
      use_cases=USE_CASES, os="linux", image="core", cadence="push")
def test_step_answer_fresh_linux(box, templates):
    profiles.session_crapkit(box, templates)
    repo = _make_repo(box, "step_answer_fresh", TOML_M6)
    _assert_fresh_then_moved(box, repo)


@cell("lin-step-answer-upgrade", channel="pip venv", harness="none",
      scenario="upgrade from N-1: add `[crapkit.step_coverage]`, `crapkit step` shows fresh then moved after edit",
      use_cases=USE_CASES, os="linux", image="core", cadence="push")
def test_step_answer_upgrade_linux(box, candidate, record_property):
    n1 = wheels.n_minus_1()
    record_property("n_minus_1", n1)
    state.pip_venv(box, "3.12")
    state.pip_install(box, f"crapkit=={n1}", "pytest", "pytest-cov")
    repo = _make_repo(box, "step_answer_upgrade", TOML_LEGACY)
    box.run(["crapkit", "coverage"], cwd=repo, expect=0)
    state.upgrade_to(box, box.root, candidate, state.upgrade_line(PIP))
    state.write(repo, {"crapkit.toml": TOML_M6})
    profiles.commit(box, repo, "enable step_coverage")
    _assert_fresh_then_moved(box, repo)
