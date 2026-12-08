"""Codex host adapter deploy cells, fresh and upgrade, Linux core image and native Windows.

- lin-codex-adapter-fresh: Codex fresh via `hosts.prepare`, plugin installed via
  README's Codex lines; `hooks/list` shows only the Codex manifest's `apply_patch`
  and `Bash` handlers (`crapkit codex-hook`); an `apply_patch` edit past the
  ceiling returns the step packet in `hookSpecificOutput.additionalContext` on
  exit 0, and a `Bash` write in a repo with no `crapkit.toml` starts zero git.
- lin-codex-adapter-upgrade: upgrading an N-1 Codex install (`hosts.prepare`
  upgrade) to the candidate CLI and plugin; `doctor --plugin-root` exits 0,
  `hooks/list` moves to the Codex manifest's handlers, and `apply_patch` +
  no-toml `Bash` behave identically.
- win-codex-adapter-fresh: native Windows cell: `crapkit codex-hook` starts
  through `crapkit.exe` from `shim-bin` (PATHEXT), an `apply_patch` edit past
  the ceiling returns the step packet in `hookSpecificOutput.additionalContext`
  on exit 0, and a no-toml `Bash` call starts zero git.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from kit import gitmirror, hooks_rules, hosts, profiles, shim
from kit.cells import cell
from test_claude_plugin import cli_venv, doctor_plugin, measured_repo, page_lines, plain_repo, run_lines, upgrade_cli
from test_codex_plugin import (CodexSession, assert_codex_manifest_hooks, codex_root, codex_version,
                               ran_as, run_guide)

PACKET = "protocol-2-step-11"
USE_CASES = "Codex host adapter (apply_patch and Bash), fresh and upgrade"

BREACH_PATCH = (
    "*** Begin Patch\n"
    "*** Update File: calc/grade.py\n"
    "@@\n"
    '     return "D"\n'
    "+    if attempts > 5 and bonus:\n"
    '+        return "E"\n'
    "*** End Patch\n"
)
BREACH_REPLACE = ('    return "D"', '    if attempts > 5 and bonus:\n        return "E"\n    return "D"')


def _apply_patch_payload(cwd: Path, session: str = "codex-cell-edit") -> str:
    return json.dumps({
        "session_id": session,
        "turn_id": "turn-1",
        "transcript_path": None,
        "cwd": str(cwd),
        "hook_event_name": "PostToolUse",
        "model": "gpt-5.4",
        "permission_mode": "default",
        "tool_name": "apply_patch",
        "tool_use_id": "call_1",
        "tool_input": {"command": BREACH_PATCH},
        "tool_response": {"output": "Success. Updated the following files:\nM calc/grade.py\n"},
    })


def _bash_payload(cwd: Path, session: str = "codex-cell-bash") -> str:
    return json.dumps({
        "session_id": session,
        "turn_id": "turn-1",
        "transcript_path": None,
        "cwd": str(cwd),
        "hook_event_name": "PostToolUse",
        "model": "gpt-5.4",
        "permission_mode": "default",
        "tool_name": "Bash",
        "tool_use_id": "call_2",
        "tool_input": {"command": "cat > calc/grade.py <<'EOF'\nEOF"},
        "tool_response": {"output": ""},
    })


def _breach_grade(repo: Path) -> None:
    target = repo / "calc" / "grade.py"
    target.write_text(target.read_text(encoding="utf-8").replace(*BREACH_REPLACE), encoding="utf-8")


def _assert_codex_packet(step) -> None:
    assert step.exit == 0 and step.stderr == "", (step.exit, step.stderr)
    parsed = json.loads(step.stdout)
    assert set(parsed) == {"hookSpecificOutput"}, parsed
    nested = parsed["hookSpecificOutput"]
    assert nested["hookEventName"] == "PostToolUse"
    ctx = nested["additionalContext"]
    assert "crapkit advisory: 1 function(s) over ceiling 6 in calc/grade.py" in ctx
    assert "packet:" in ctx


def _plant_git_canary(directory: Path) -> Path:
    canary_bin = directory / "no-git-bin"
    canary_bin.mkdir(parents=True, exist_ok=True)
    marker = directory / "git-spawned.txt"
    if os.name == "nt":
        (canary_bin / "git.cmd").write_text(f'@echo spawned > "{marker}"\n@exit /b 99\n', encoding="utf-8")
    else:
        decoy = canary_bin / "git"
        decoy.write_text(f"#!/bin/sh\necho spawned > '{marker}'\nexit 99\n", encoding="utf-8")
        decoy.chmod(0o755)
    return marker


def _assert_no_git_silent(box, unmeasured: Path, argv: list[str], canary_dir: Path, *, session: str) -> None:
    marker = _plant_git_canary(canary_dir)
    env = dict(box.env)
    env["PATH"] = os.pathsep.join([str(canary_dir / "no-git-bin"), env.get("PATH", "")])
    step = box.run(argv, cwd=unmeasured, input=_bash_payload(unmeasured, session=session), env=env)
    assert (step.exit, step.stdout, step.stderr) == (0, "", ""), (step.exit, step.stdout, step.stderr)
    assert not marker.exists(), "Codex Bash hook spawned git in a repo with no crapkit.toml"


def _verify_adapter_behaviour(box, root: Path, repo: Path, templates, *, prefix: str) -> None:
    spawns = hooks_rules.spawns(profiles.load("codex"), root, [("apply_patch", "calc/grade.py"), ("Bash", "")])
    assert spawns == [
        ("apply_patch", "calc/grade.py", ["crapkit", "codex-hook"]),
        ("Bash", "", ["crapkit", "codex-hook"]),
    ]
    _breach_grade(repo)
    _assert_codex_packet(box.run(spawns[0][2], cwd=repo, input=_apply_patch_payload(repo, f"{prefix}-edit")))

    unmeasured = plain_repo(box, f"{prefix}-no-toml")
    (unmeasured / "calc").mkdir(exist_ok=True)
    (unmeasured / "calc" / "grade.py").write_text((repo / "calc" / "grade.py").read_text(encoding="utf-8"),
                                                  encoding="utf-8")
    _assert_no_git_silent(box, unmeasured, spawns[1][2], box.root / f"{prefix}-canary", session=f"{prefix}-none")


@cell("lin-codex-adapter-fresh", channel="Codex marketplace", harness="Codex",
      scenario="fresh: Codex manifest registers codex-hook on apply_patch and Bash; edit past ceiling returns "
      "step packet on exit 0; no-toml Bash starts zero git",
      use_cases=USE_CASES, os="linux", image="core", cadence="push")
def test_codex_adapter_fresh(box, candidate, templates):
    hosts.prepare(box, "codex", "fresh")
    cli_venv(box)
    repo = measured_repo(box, templates)
    mirror = gitmirror.make(box)
    mirror.publish(candidate.staged, candidate.version)
    run_lines(box, page_lines("Codex"), cwd=repo)

    # Resolve the installed plugin root and verify adapter behavior before starting
    # `codex app-server`: Codex kicks off a background marketplace refresh on startup
    # that can be torn down mid-rewrite when CodexSession exits, breaking a later
    # `codex plugin list --json` read of `.tmp/marketplaces/crapkit`.
    root = codex_root(box, codex_version(box) or "")
    assert root.is_dir()
    _verify_adapter_behaviour(box, root, repo, templates, prefix="codex-fresh")

    with CodexSession(box) as codex:
        assert_codex_manifest_hooks(codex.listing("hooks/list", repo))


@cell("lin-codex-adapter-upgrade", channel="Codex marketplace", harness="Codex",
      scenario="upgrade: N-1 Codex plugin upgraded to candidate; doctor --plugin-root exits 0; hooks/list "
      "registers codex-hook; edit past ceiling advises and no-toml Bash starts zero git",
      use_cases=USE_CASES, os="linux", image="core", cadence="push")
def test_codex_adapter_upgrade(box, candidate, templates):
    mirror = gitmirror.make(box)
    hosts.prepare(box, "codex", "upgrade", mirror=mirror)
    box.run(["python", "-m", "pip", "install", "-q", "pytest", "pytest-cov"], expect=0)
    repo = measured_repo(box, templates)

    mirror.publish(candidate.staged, candidate.version)
    upgrade_cli(box)
    steps = run_guide(box, repo)
    assert all(step.exit == 0 for step in steps)

    root = codex_root(box, codex_version(box) or "")
    assert root.is_dir()
    clean = doctor_plugin(box, str(root), cwd=repo)
    assert (clean.exit, clean.stdout) == (0, ""), clean.stdout

    _verify_adapter_behaviour(box, root, repo, templates, prefix="codex-upgrade")

    with CodexSession(box) as codex:
        assert_codex_manifest_hooks(codex.listing("hooks/list", repo))


@cell("win-codex-adapter-fresh", channel="Codex marketplace", harness="Codex",
      scenario="fresh native Windows: manifest command string starts through crapkit.exe in shim-bin (PATHEXT) "
      "and apply_patch breach returns step packet in hookSpecificOutput.additionalContext",
      use_cases=USE_CASES, os="windows", image=None, cadence="nightly")
def test_codex_adapter_fresh_windows(box, candidate, templates):
    hosts.prepare(box, "codex", "fresh")
    real = cli_venv(box)
    assert real.name.lower() == "crapkit.exe"
    repo = measured_repo(box, templates)
    shim_bin = shim.install(box, real)
    box.prepend_path(shim_bin)
    mirror = gitmirror.make(box)
    mirror.publish(candidate.staged, candidate.version)
    run_lines(box, page_lines("Codex"), cwd=repo)

    root = codex_root(box, codex_version(box) or "")
    assert root.is_dir()
    assert [path.name for path in shim_bin.iterdir()] == ["crapkit.exe"]
    spawns = hooks_rules.spawns(profiles.load("codex"), root, [("apply_patch", "calc/grade.py"), ("Bash", "")])
    assert spawns == [
        ("apply_patch", "calc/grade.py", ["crapkit", "codex-hook"]),
        ("Bash", "", ["crapkit", "codex-hook"]),
    ]

    _breach_grade(repo)
    before = len(shim.starts(box))
    command_line = " ".join(spawns[0][2])
    step = box.run(["cmd.exe", "/C", command_line], cwd=repo, input=_apply_patch_payload(repo, "win-codex-edit"))
    _assert_codex_packet(step)
    hook_starts = [s for s in shim.starts(box)[before:] if s["argv"][1:] == ["codex-hook"]]
    assert hook_starts and {ran_as(s) for s in hook_starts} == {(shim_bin, "crapkit")}

    unmeasured = plain_repo(box, "win-codex-no-toml")
    (unmeasured / "calc").mkdir(exist_ok=True)
    (unmeasured / "calc" / "grade.py").write_text((repo / "calc" / "grade.py").read_text(encoding="utf-8"),
                                                  encoding="utf-8")
    _assert_no_git_silent(box, unmeasured, ["cmd.exe", "/C", command_line],
                          box.root / "win-codex-canary", session="win-codex-none")
