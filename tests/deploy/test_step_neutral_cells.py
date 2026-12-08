"""Neutral `crapkit step` deploy cells: fresh, upgrade from N-1, and native Windows.

After a breach edit, `crapkit step --json --path` prints one schema 2 result
naming the function; in a repo with no crapkit.toml `crapkit step --path` prints
nothing and starts no git.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from kit import profiles, state, wheels
from kit.cells import cell

PACKET = "protocol-2-step-03a"
PIP = "pip in the active environment"
USE_CASES = "neutral step command, fresh and upgrade"

_BYTE_LINE = re.compile(r"^packet: (\d+) bytes \((\d+) left out, cap (\d+)\)$", re.MULTILINE)

TOML = """[crapkit]
target = 6

[[scope]]
name = "calc"
paths = ["calc"]
languages = ["python"]
"""

TOML_WITH_LANE = """[crapkit]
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
BREACH = ("def sprawl(n):\n"
          + "".join(f"    if n == {i}:\n        n += {i}\n" for i in range(1, 8))
          + "    return n\n")
TEST_GRADE = "from calc.grade import grade\n\ndef test_grade():\n    assert grade(2) == 3\n"
GRADE_BREACH = ("def grade(n):\n"
                + "".join(f"    if n == {i}:\n        return n + {i}\n" for i in range(1, 8))
                + "    return n\n")


def _sprawl(branches: int) -> str:
    body = "".join(f"    if n == {i}:\n        n += {i}\n" for i in range(1, branches + 1))
    return f"def sprawl(n):\n{body}    return n\n"


def _measured_repo(box) -> Path:
    repo = box.root / "repo"
    (repo / "calc").mkdir(parents=True)
    state.write(repo, {"crapkit.toml": TOML, ".gitignore": ".crapkit/\n", "calc/grade.py": CLEAN})
    box.run(["git", "init", "-q", "-b", "main"], cwd=repo, expect=0)
    profiles.commit(box, repo, "base")
    state.write(repo, {"calc/grade.py": BREACH})
    return repo


def _unconfigured_repo(box) -> Path:
    repo = box.root / "plain"
    (repo / "calc").mkdir(parents=True)
    state.write(repo, {"calc/grade.py": BREACH})
    box.run(["git", "init", "-q", "-b", "main"], cwd=repo, expect=0)
    return repo


def _assert_three_step_session(box, repo: Path, *, legacy_memory: bool = False) -> None:
    """Run the 3-step session (ccn 12 new -> ccn 8 changed -> ccn 4 back_under)."""
    if legacy_memory:
        legacy = repo / ".git" / "crapkit" / "claude-hook" / "S" / "legacy"
        legacy.parent.mkdir(parents=True, exist_ok=True)
        legacy.write_text("0" * 64, encoding="ascii")

    state.write(repo, {"calc/grade.py": _sprawl(11)})
    s1 = json.loads(box.run(["crapkit", "step", "--json", "--session", "S",
                             "--path", "calc/grade.py"], cwd=repo, expect=0).stdout)
    fn1 = s1["roots"][0]["functions"][0]
    assert (s1["step"], fn1["ccn"], fn1["history"]) == (1, 12, {"status": "new", "was": None}), s1

    state.write(repo, {"calc/grade.py": _sprawl(7)})
    s2 = json.loads(box.run(["crapkit", "step", "--json", "--session", "S",
                             "--path", "calc/grade.py"], cwd=repo, expect=0).stdout)
    fn2 = s2["roots"][0]["functions"][0]
    assert (s2["step"], fn2["ccn"], fn2["history"]) == (
        2, 8, {"status": "changed", "was": {"ccn": 12, "step": 1}}), s2

    state.write(repo, {"calc/grade.py": _sprawl(3)})
    s3 = json.loads(box.run(["crapkit", "step", "--json", "--session", "S",
                             "--path", "calc/grade.py"], cwd=repo, expect=0).stdout)
    fn3 = s3["roots"][0]["functions"][0]
    assert (s3["step"], fn3["ccn"], fn3["finding"], fn3["history"]) == (
        3, 4, "back_under", {"status": "back_under", "was": {"ccn": 8, "step": 2}}), s3
    assert (repo / ".crapkit" / "steps" / "S.json").is_file()
    if legacy_memory:
        assert (repo / ".git" / "crapkit" / "claude-hook" / "S" / "legacy").read_text(encoding="ascii") == "0" * 64


def _assert_packet_text(text: str, *, covered: bool) -> None:
    stripped = text.replace("\r\n", "\n").rstrip("\n")
    match = _BYTE_LINE.search(stripped)
    assert match is not None, text
    assert int(match.group(1)) == len(stripped.encode("utf-8")) <= 2000, text
    assert "Make failing tests pass first" in stripped, text
    assert "Ceiling" in stripped, text
    assert "ratchet seed --reason TEXT" in stripped, text
    if covered:
        assert "coverage: last run" in stripped, text
        assert "cov " in stripped and "%" in stripped, text
    else:
        assert "crapkit coverage" in stripped, text
        assert ".." in stripped, text


def _assert_step_works(box, *, legacy_memory: bool = False) -> None:
    repo = _measured_repo(box)
    step = box.run(["crapkit", "step", "--json", "--path", "calc/grade.py"], cwd=repo, expect=0)
    doc = json.loads(step.stdout)
    assert (doc["schema"], doc["status"], doc["exit"], doc["outcome"]) == (2, "ok", 0, "advice"), step.stdout
    assert (doc["coverage_source"], doc["cap_bytes"]) == ("none", 2000), step.stdout
    fn = doc["roots"][0]["functions"][0]
    assert (fn["path"], fn["handle"], fn["ccn"], fn["finding"]) == (
        "calc/grade.py", "sprawl( n )", 8, "over_ceiling"), step.stdout
    assert fn["crap_bounds"] == {"low": 8.0, "high": 72.0}, step.stdout
    packet = box.run(["crapkit", "step", "--path", "calc/grade.py"], cwd=repo, expect=0)
    _assert_packet_text(packet.stdout, covered=False)
    _assert_three_step_session(box, repo, legacy_memory=legacy_memory)

    plain = _unconfigured_repo(box)
    shim_dir = box.root / "no-git-shim"
    shim_dir.mkdir(exist_ok=True)
    marker = box.root / "git-ran.txt"
    if os.name == "nt":
        (shim_dir / "git.cmd").write_text(f"@echo ran>>\"{marker}\"\r\n@exit /b 99\r\n", encoding="ascii")
    else:
        git_shim = shim_dir / "git"
        git_shim.write_text(f"#!/bin/sh\necho ran >> '{marker}'\nexit 99\n", encoding="ascii")
        git_shim.chmod(0o755)
    env = {"PATH": str(shim_dir) + os.pathsep + box.env["PATH"]}
    silent = box.run(["crapkit", "step", "--path", "calc/grade.py"], cwd=plain, env=env, expect=0)
    assert (silent.stdout, silent.stderr) == ("", ""), box.transcript.text()
    assert not marker.exists(), "crapkit step spawned git with no crapkit.toml"


def _legacy_measured_repo(box) -> Path:
    repo = box.root / "upgrade_repo"
    (repo / "calc").mkdir(parents=True)
    (repo / "tests").mkdir(parents=True)
    state.write(repo, {
        "crapkit.toml": TOML_WITH_LANE,
        ".gitignore": ".crapkit/\n.coverage\n__pycache__/\n",
        "calc/__init__.py": "",
        "calc/grade.py": CLEAN,
        "tests/test_grade.py": TEST_GRADE,
    })
    box.run(["git", "init", "-q", "-b", "main"], cwd=repo, expect=0)
    profiles.commit(box, repo, "base")
    return repo


def _assert_upgrade_store_packet(box, repo: Path) -> None:
    db = repo / ".crapkit" / "crap.sqlite"
    before_bytes = db.read_bytes()
    state.write(repo, {"calc/grade.py": GRADE_BREACH})

    as_json = box.run(["crapkit", "step", "--json", "--path", "calc/grade.py"], cwd=repo, expect=0)
    doc = json.loads(as_json.stdout)
    assert (doc["coverage_source"], doc["store"]) == ("none", "needs-migration"), as_json.stdout
    assert db.read_bytes() == before_bytes
    packet_before = box.run(["crapkit", "step", "--path", "calc/grade.py"], cwd=repo, expect=0)
    _assert_packet_text(packet_before.stdout, covered=False)

    box.run(["crapkit", "coverage"], cwd=repo, expect=0)
    as_json_after = box.run(["crapkit", "step", "--json", "--path", "calc/grade.py"], cwd=repo, expect=0)
    doc_after = json.loads(as_json_after.stdout)
    fn_after = doc_after["roots"][0]["functions"][0]
    assert (doc_after["coverage_source"], doc_after["store"]) == ("last_run", None), as_json_after.stdout
    assert fn_after["cov"] is not None and fn_after["crap"] is not None, as_json_after.stdout
    packet_after = box.run(["crapkit", "step", "--path", "calc/grade.py"], cwd=repo, expect=0)
    _assert_packet_text(packet_after.stdout, covered=True)


@cell("lin-step-neutral-fresh", channel="pip venv", harness="none",
      scenario="fresh: `crapkit step --json --path` runs 3-step session; no crapkit.toml is silent with no git spawn",
      use_cases=USE_CASES, os="linux", image="core", cadence="push")
def test_step_neutral_fresh_linux(box, templates):
    profiles.session_crapkit(box, templates)
    _assert_step_works(box)


@cell("lin-step-neutral-upgrade", channel="pip venv", harness="none",
      scenario="upgrade from N-1 with pip: 3-step session ignores 0.8.1 git-dir memory; no crapkit.toml is silent",
      use_cases=USE_CASES, os="linux", image="core", cadence="push")
def test_step_neutral_upgrade_linux(box, candidate, record_property):
    n1 = wheels.n_minus_1()
    record_property("n_minus_1", n1)
    state.pip_venv(box, "3.12")
    state.pip_install(box, f"crapkit=={n1}", "pytest", "pytest-cov")
    upgrade_repo = _legacy_measured_repo(box)
    box.run(["crapkit", "coverage"], cwd=upgrade_repo, expect=0)
    state.upgrade_to(box, box.root, candidate, state.upgrade_line(PIP))
    _assert_upgrade_store_packet(box, upgrade_repo)
    _assert_step_works(box, legacy_memory=True)


@cell("win-step-neutral-fresh", channel="pip venv", harness="none",
      scenario="fresh native Windows: `crapkit step --json --path` names breach; no crapkit.toml is silent with no git spawn",
      use_cases=USE_CASES, os="windows", image=None, cadence="nightly")
def test_step_neutral_fresh_windows(box, templates):
    profiles.session_crapkit(box, templates)
    _assert_step_works(box)
