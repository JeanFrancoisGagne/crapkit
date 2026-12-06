"""Neutral `crapkit step` deploy cells: fresh, upgrade from N-1, and native Windows.

After a breach edit, `crapkit step --json --path` prints one schema 2 result
naming the function; in a repo with no crapkit.toml `crapkit step --path` prints
nothing and starts no git.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from kit import profiles, state, wheels
from kit.cells import cell

PACKET = "protocol-2-step-03a"
PIP = "pip in the active environment"
USE_CASES = "neutral step command, fresh and upgrade"

TOML = """[crapkit]
target = 6

[[scope]]
name = "calc"
paths = ["calc"]
languages = ["python"]
"""
CLEAN = "def grade(n):\n    if n > 1:\n        return n + 1\n    return n\n"
BREACH = ("def sprawl(n):\n"
          + "".join(f"    if n == {i}:\n        n += {i}\n" for i in range(1, 8))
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


def _assert_step_works(box, *, legacy_memory: bool = False) -> None:
    repo = _measured_repo(box)
    step = box.run(["crapkit", "step", "--json", "--path", "calc/grade.py"], cwd=repo, expect=0)
    doc = json.loads(step.stdout)
    assert (doc["schema"], doc["status"], doc["exit"], doc["outcome"]) == (2, "ok", 0, "advice"), step.stdout
    fn = doc["roots"][0]["functions"][0]
    assert (fn["path"], fn["handle"], fn["ccn"], fn["finding"]) == (
        "calc/grade.py", "sprawl( n )", 8, "over_ceiling"), step.stdout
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
    state.pip_install(box, f"crapkit=={n1}")
    state.upgrade_to(box, box.root, candidate, state.upgrade_line(PIP))
    _assert_step_works(box, legacy_memory=True)


@cell("win-step-neutral-fresh", channel="pip venv", harness="none",
      scenario="fresh native Windows: `crapkit step --json --path` names breach; no crapkit.toml is silent with no git spawn",
      use_cases=USE_CASES, os="windows", image=None, cadence="nightly")
def test_step_neutral_fresh_windows(box, templates):
    profiles.session_crapkit(box, templates)
    _assert_step_works(box)
