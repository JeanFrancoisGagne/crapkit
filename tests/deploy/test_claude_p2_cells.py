"""Claude Code protocol 1 and protocol 2 deploy cells, fresh and upgrade, plus Windows native.

Uses `hosts.prepare` on the core image:
- lin-claude-p1-fresh: protocol-1 Edit advisory stays exit 2 on stderr with empty stdout.
- lin-claude-p1-upgrade: N-1 plugin upgraded to 0.9.0 CLI still speaks protocol 1;
  doctor --plugin-root notes protocol 1 as kept for one minor release.
- lin-claude-p2-fresh: installed plugin spawns `crapkit claude-hook --protocol 2` and answers
  exit 0 with the bounded step packet in additionalContext and hookSpecificOutput.additionalContext.
- lin-claude-p2-upgrade: 0.9.0 plugin over the 0.8.1 CLI stays silent and `doctor --plugin-root`
  names the protocol gap; after upgrading the CLI, protocol 2 answers exit 0 with the packet.
- win-claude-p2-fresh: native Windows cell: edited hooks.json handler spawns
  `crapkit claude-hook --protocol 2` through installed `crapkit.exe`, answering exit 0 with
  the packet naming the same function (`route`) and ccn (11) as Linux.
"""
from __future__ import annotations

import json
from pathlib import Path

from kit import gitmirror, hooks_rules, hosts, profiles
from kit.cells import cell
from test_claude_plugin import (BREACH, CLAUDE, cli_venv, doctor_plugin, installed, measured_repo,
                                page_lines, run_lines, upgrade_cli)

PACKET = "protocol-2-step-06"
USE_CASES = "protocol 2 Claude Code hook, fresh and upgrade"
BIG = "calc/big.py"


def _write_breach(repo: Path) -> None:
    (repo / BIG).write_text(BREACH, encoding="utf-8", newline="\n")


def _install_candidate_plugin(box, candidate, repo: Path, mirror: gitmirror.Mirror) -> Path:
    mirror.publish(candidate.staged, candidate.version)
    run_lines(box, page_lines(CLAUDE), cwd=repo)
    root = Path(installed(box)["installPath"])
    assert root.is_dir()
    return root


def _run_hook(box, repo: Path, argv: list[str], tool: str = "Edit"):
    payload = hooks_rules.payload(repo, BIG, tool=tool)
    return box.run(argv, cwd=repo, input=json.dumps(payload))


def _assert_p2_packet(step) -> dict:
    assert step.exit == 0 and step.stderr == "", (step.exit, step.stderr)
    obj = json.loads(step.stdout)
    ctx = obj["additionalContext"]
    assert obj["hookSpecificOutput"] == {"hookEventName": "PostToolUse", "additionalContext": ctx}
    assert "crapkit advisory: 1 function(s) over ceiling 6 in calc/big.py" in ctx
    assert "ccn 11" in ctx and "route(" in ctx
    assert "packet:" in ctx
    return obj


def _assert_p1_stderr(step) -> None:
    assert step.exit == 2 and step.stdout == "", (step.exit, step.stdout, step.stderr)
    assert "crapkit advisory: 1 function(s) over ceiling 6 in calc/big.py" in step.stderr
    assert "ccn 11" in step.stderr and "route(" in step.stderr


@cell("lin-claude-p1-fresh", channel="Claude marketplace", harness="Claude Code",
      scenario="fresh: protocol 1 keeps exit 2 on stderr and empty stdout",
      use_cases=USE_CASES, os="linux", image="core", cadence="push")
def test_claude_p1_fresh(box, candidate, templates):
    hosts.prepare(box, "claude-code", "fresh")
    cli_venv(box)
    repo = measured_repo(box, templates)
    _write_breach(repo)
    step = _run_hook(box, repo, ["crapkit", "claude-hook", "--protocol", "1"])
    _assert_p1_stderr(step)


@cell("lin-claude-p1-upgrade", channel="Claude marketplace", harness="Claude Code",
      scenario="upgrade: N-1 plugin over 0.9.0 CLI still speaks protocol 1 and doctor notes kept for one release",
      use_cases=USE_CASES, os="linux", image="core", cadence="push")
def test_claude_p1_upgrade(box, candidate, templates):
    mirror = gitmirror.make(box)
    repo = box.root / "work"
    repo.mkdir()
    hosts.prepare(box, "claude-code", "upgrade", mirror=mirror, repo=repo)
    upgrade_cli(box)
    box.run(["python", "-m", "pip", "install", "-q", "pytest", "pytest-cov"], expect=0)
    measured = measured_repo(box, templates)
    _write_breach(measured)
    root = Path(installed(box)["installPath"])
    spawns = hooks_rules.spawns(profiles.load("claude-code"), root, [("Edit", BIG)])
    assert spawns == [("Edit", BIG, ["crapkit", "claude-hook", "--protocol", "1"])]
    _assert_p1_stderr(_run_hook(box, measured, spawns[0][2]))
    doc = doctor_plugin(box, cwd=measured)
    assert "protocol 1" in doc.stdout and "kept for one minor release" in doc.stdout, doc.stdout


@cell("lin-claude-p2-fresh", channel="Claude marketplace", harness="Claude Code",
      scenario="fresh: plugin hooks.json spawns --protocol 2; exit 0 stdout JSON carries step packet",
      use_cases=USE_CASES, os="linux", image="core", cadence="push")
def test_claude_p2_fresh(box, candidate, templates):
    hosts.prepare(box, "claude-code", "fresh")
    cli_venv(box)
    repo = measured_repo(box, templates)
    mirror = gitmirror.make(box)
    root = _install_candidate_plugin(box, candidate, repo, mirror)
    _write_breach(repo)
    spawns = hooks_rules.spawns(profiles.load("claude-code"), root, [("Edit", BIG)])
    assert spawns == [("Edit", BIG, ["crapkit", "claude-hook", "--protocol", "2"])]
    _assert_p2_packet(_run_hook(box, repo, spawns[0][2]))
    doc = doctor_plugin(box, cwd=repo)
    assert doc.exit == 0 and doc.stdout.splitlines() == [f"crapkit doctor: checking {root}"]


@cell("lin-claude-p2-upgrade", channel="Claude marketplace", harness="Claude Code",
      scenario="upgrade: 0.9.0 plugin over 0.8.1 CLI stays silent and doctor names the protocol gap; CLI upgrade clears it",
      use_cases=USE_CASES, os="linux", image="core", cadence="push")
def test_claude_p2_upgrade(box, candidate, templates):
    mirror = gitmirror.make(box)
    repo = box.root / "work"
    repo.mkdir()
    hosts.prepare(box, "claude-code", "upgrade", mirror=mirror, repo=repo)
    box.run(["python", "-m", "pip", "install", "-q", "pytest", "pytest-cov"], expect=0)
    measured = measured_repo(box, templates)
    _write_breach(measured)
    # Move plugin ahead to 0.9.0 while CLI stays on N-1 (0.8.1)
    mirror.publish(candidate.staged, candidate.version)
    steps = run_lines(box, page_lines(CLAUDE, index=1), cwd=measured, expect=None)
    assert [step.exit for step in steps[:-1]] == [0] * (len(steps) - 1), box.transcript.text()
    root = Path(installed(box)["installPath"])
    spawns = hooks_rules.spawns(profiles.load("claude-code"), root, [("Edit", BIG)])
    assert spawns == [("Edit", BIG, ["crapkit", "claude-hook", "--protocol", "2"])]
    silent = _run_hook(box, measured, spawns[0][2])
    assert (silent.exit, silent.stdout, silent.stderr) == (0, "", "")
    gap = doctor_plugin(box, cwd=measured)
    assert gap.exit == 1 and "hook protocol 2" in gap.stdout, gap.stdout
    # Upgrade CLI to 0.9.0: protocol 2 now answers with the packet and doctor passes
    upgrade_cli(box)
    _assert_p2_packet(_run_hook(box, measured, spawns[0][2]))
    after = doctor_plugin(box, cwd=measured)
    assert after.exit == 0 and after.stdout.splitlines() == [f"crapkit doctor: checking {root}"]


@cell("win-claude-p2-fresh", channel="Claude marketplace", harness="Claude Code",
      scenario="fresh native Windows: edited hooks.json spawns --protocol 2 through crapkit.exe; exit 0 additionalContext matches Linux",
      use_cases=USE_CASES, os="windows", image=None, cadence="nightly")
def test_claude_p2_fresh_windows(box, candidate, templates):
    hosts.prepare(box, "claude-code", "fresh")
    exe = cli_venv(box)
    assert exe.name.lower() == "crapkit.exe"
    repo = measured_repo(box, templates)
    mirror = gitmirror.make(box)
    root = _install_candidate_plugin(box, candidate, repo, mirror)
    _write_breach(repo)
    spawns = hooks_rules.spawns(profiles.load("claude-code"), root, [("Edit", BIG)])
    assert spawns == [("Edit", BIG, ["crapkit", "claude-hook", "--protocol", "2"])]
    _assert_p2_packet(_run_hook(box, repo, spawns[0][2]))
    doc = doctor_plugin(box, cwd=repo)
    assert doc.exit == 0 and doc.stdout.splitlines() == [f"crapkit doctor: checking {root}"]
