"""Cursor standalone hook file (`plugin/cursor/hooks.json`) deploy cells.

Uses `hosts.prepare` on the core image and native Windows:
- lin-cursor-adapter-fresh: copies `plugin/cursor/hooks.json` into `.cursor/hooks.json`,
  runs its `crapkit claude-hook --protocol 2` command with Cursor's `postToolUse`
  `Write` and `Shell` payloads, and asserts exit 0 (never exit 2 / deny) with the
  bounded step packet in `additionalContext`, plus silent zero-git Shell without config.
- lin-cursor-adapter-upgrade: prepares N-1 (`cursor-agent` wired to 0.8.1), copies
  `plugin/cursor/hooks.json`, verifies N-1 stays silent on exit 0 (never denies), then
  upgrades crapkit and verifies exit 0 with the bounded step packet and MCP tools.
- win-cursor-adapter-fresh: native Windows cell: resolves the command in
  `plugin/cursor/hooks.json` to `crapkit.exe` through the cursor profile's
  `cross-spawn` rule, and asserts exit 0 with the step packet as `additionalContext`.
"""
from __future__ import annotations

import json
import os
import shlex
import shutil
from pathlib import Path

from kit import gitmirror, hooks_rules, hosts, profiles
from kit.cells import cell
from test_claude_plugin import (BREACH, cli_venv, measured_repo, plain_repo, upgrade_cli)

PACKET = "protocol-2-step-12"
USE_CASES = "Cursor standalone hook file, fresh and upgrade"
BIG = "calc/big.py"


def _install_cursor_hooks(candidate, repo: Path) -> list[str]:
    """Copy `plugin/cursor/hooks.json` into `.cursor/hooks.json` and return its argv."""
    src = candidate.staged / "plugin" / "cursor" / "hooks.json"
    dst = repo / ".cursor" / "hooks.json"
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)
    data = json.loads(dst.read_text(encoding="utf-8"))
    assert data["version"] == 1
    entries = data["hooks"]["postToolUse"]
    assert len(entries) == 1
    argv = shlex.split(entries[0]["command"])
    assert argv == ["crapkit", "claude-hook", "--protocol", "2"]
    return argv


def _write_breach(repo: Path) -> None:
    (repo / BIG).write_text(BREACH, encoding="utf-8", newline="\n")


def _run_cursor_write(box, repo: Path, argv: list[str], *, session: str = "cursor-write"):
    payload = hooks_rules.payload(repo, BIG, tool="Write", profile=profiles.load("cursor"),
                                  session_id=session)
    return box.run(argv, cwd=repo, input=json.dumps(payload))


def _run_cursor_shell(box, repo: Path, argv: list[str], *, session: str = "cursor-shell",
                      env: dict[str, str] | None = None):
    payload = hooks_rules.payload(repo, tool="Shell", profile=profiles.load("cursor"),
                                  command=f"cat > {BIG} <<'EOF'\nEOF", session_id=session)
    return box.run(argv, cwd=repo, input=json.dumps(payload), env=env)


def _assert_cursor_packet(step, argv: list[str]) -> dict:
    cursor = profiles.load("cursor")
    assert step.exit == 0 and step.stderr == "", (step.exit, step.stderr)
    assert hooks_rules.problems(cursor, argv, step.exit) == []
    assert hooks_rules.heard(cursor, step), step.stdout
    obj = json.loads(step.stdout)
    ctx = obj["additionalContext"]
    assert obj["hookSpecificOutput"] == {"hookEventName": "PostToolUse", "additionalContext": ctx}
    assert "crapkit advisory: 1 function(s) over ceiling 6 in calc/big.py" in ctx
    assert "ccn 11" in ctx and "route(" in ctx
    assert "packet:" in ctx
    return obj


def _assert_no_git_shell(box, argv: list[str], canary_dir: Path, *, session: str) -> None:
    unmeasured = plain_repo(box, f"no-toml-{session}")
    (unmeasured / "calc").mkdir(exist_ok=True)
    _write_breach(unmeasured)
    canary_bin = canary_dir / "no-git-bin"
    canary_bin.mkdir(parents=True, exist_ok=True)
    marker = canary_dir / "git-spawned.txt"
    if os.name == "nt":
        (canary_bin / "git.cmd").write_text(f"@echo spawned > \"{marker}\"\n@exit /b 99\n",
                                            encoding="utf-8")
    else:
        shim = canary_bin / "git"
        shim.write_text(f"#!/bin/sh\necho spawned > '{marker}'\nexit 99\n", encoding="utf-8")
        shim.chmod(0o755)
    env = dict(box.env)
    env["PATH"] = os.pathsep.join([str(canary_bin), env.get("PATH", "")])
    step = _run_cursor_shell(box, unmeasured, argv, session=session, env=env)
    assert (step.exit, step.stdout, step.stderr) == (0, "", ""), (step.exit, step.stdout, step.stderr)
    assert not marker.exists(), "Cursor Shell hook spawned git in a repo with no crapkit.toml"


@cell("lin-cursor-adapter-fresh", channel=".cursor/hooks.json", harness="Cursor agent",
      scenario="fresh: plugin/cursor/hooks.json in .cursor/hooks.json answers postToolUse Write and Shell with exit 0 step packet",
      use_cases=USE_CASES, os="linux", image="core", cadence="push")
def test_cursor_adapter_fresh(box, candidate, templates):
    host = hosts.prepare(box, "cursor-agent", "fresh")
    box.run([host.command, "--version"], expect=0)
    cli_venv(box)
    repo = measured_repo(box, templates)
    argv = _install_cursor_hooks(candidate, repo)
    _write_breach(repo)

    _assert_cursor_packet(_run_cursor_write(box, repo, argv, session="lin-write"), argv)
    _assert_cursor_packet(_run_cursor_shell(box, repo, argv, session="lin-shell"), argv)
    _assert_no_git_shell(box, argv, box.root / "canary", session="lin-no-toml")


@cell("lin-cursor-adapter-upgrade", channel=".cursor/hooks.json", harness="Cursor agent",
      scenario="upgrade: N-1 CLI stays silent on exit 0 for protocol 2; after CLI upgrade postToolUse delivers step packet",
      use_cases=USE_CASES, os="linux", image="core", cadence="push")
def test_cursor_adapter_upgrade(box, candidate, templates):
    mirror = gitmirror.make(box)
    repo = box.root / "work"
    repo.mkdir()
    host = hosts.prepare(box, "cursor-agent", "upgrade", mirror=mirror, repo=repo)
    box.run([host.command, "--version"], expect=0)
    box.run(["python", "-m", "pip", "install", "-q", "pytest", "pytest-cov"], expect=0)
    measured = measured_repo(box, templates)
    argv = _install_cursor_hooks(candidate, measured)
    _write_breach(measured)

    # N-1 (0.8.1) does not speak protocol 2: stays silent on exit 0 (never exit 2 / deny).
    silent = _run_cursor_write(box, measured, argv, session="up-before")
    assert (silent.exit, silent.stdout, silent.stderr) == (0, "", "")

    # Upgrade CLI to 0.9.0: protocol 2 delivers the bounded step packet on exit 0.
    upgrade_cli(box)
    _assert_cursor_packet(_run_cursor_write(box, measured, argv, session="up-after"), argv)


@cell("win-cursor-adapter-fresh", channel=".cursor/hooks.json", harness="Cursor agent",
      scenario="fresh native Windows: plugin/cursor/hooks.json resolves to crapkit.exe via cross-spawn and answers exit 0 with step packet",
      use_cases=USE_CASES, os="windows", image=None, cadence="nightly")
def test_cursor_adapter_fresh_windows(box, candidate, templates):
    hosts.prepare(box, "cursor-agent", "fresh")
    exe = cli_venv(box)
    assert exe.name.lower() == "crapkit.exe"
    repo = measured_repo(box, templates)
    argv = _install_cursor_hooks(candidate, repo)
    cursor = profiles.load("cursor")
    found = profiles.resolved(argv[0], cursor.spawn["windows"], box.env, repo)
    assert Path(found).name.lower() == "crapkit.exe"
    assert Path(found).resolve() == exe.resolve()

    _write_breach(repo)
    resolved_argv = [found, *argv[1:]]
    _assert_cursor_packet(_run_cursor_write(box, repo, resolved_argv, session="win-write"), argv)
    _assert_no_git_shell(box, resolved_argv, box.root / "canary-win", session="win-no-toml")
