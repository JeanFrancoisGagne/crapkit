"""Claude Code Bash hook deploy cells, fresh and upgrade, with and without crapkit.toml.

- lin-claude-bash-fresh: installed plugin registers Edit|Write|Bash; a ccn-7
  TypeScript heredoc write advises via protocol 2 with no settings edit, and a
  repo with no crapkit.toml at or above cwd exits 0 silently with zero git spawns.
- lin-claude-bash-upgrade: upgrading an N-1 install that also carried the 0.8.x
  README hand-registered Bash entry flags that entry as a duplicate in
  `doctor --plugin-root`; removing it clears doctor and the plugin's Bash hook
  advises on a TypeScript heredoc write.
- win-claude-bash-fresh: native Windows cell: a Bash payload whose cwd carries
  a drive letter and backslashes, and the same cwd in its MSYS spelling,
  advises on a ccn-7 TypeScript heredoc write when crapkit.toml sits at or above
  cwd, and starts zero git processes when none does.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from kit import gitmirror, hooks_rules, hosts, profiles
from kit.cells import cell
from test_claude_plugin import (CLAUDE, cli_venv, doctor_plugin, edit_settings, installed,
                                page_lines, plain_repo, run_lines, upgrade_cli)

PACKET = "protocol-2-step-07"
USE_CASES = "Claude Code Bash hook, fresh and upgrade, with and without crapkit.toml"

TS_TOML = '[crapkit]\ntarget = 6\n\n[[scope]]\nname = "src"\npaths = ["src"]\nlanguages = ["typescript"]\n'
TS_OK = "export function ok(): number { return 1; }\n"
TS_CCN7 = (
    "export function classify(n: number): number {\n"
    "  if (n === 1) { return 1; }\n"
    "  if (n === 2) { return 2; }\n"
    "  if (n === 3) { return 3; }\n"
    "  if (n === 4) { return 4; }\n"
    "  if (n === 5) { return 5; }\n"
    "  if (n === 6) { return 6; }\n"
    "  return 0;\n"
    "}\n"
)
OLD_BASH_ENTRY = {
    "matcher": "Bash",
    "hooks": [{"type": "command", "command": "crapkit claude-hook --protocol 1", "timeout": 20}],
}


def _ts_repo(box, name: str = "ts-repo") -> Path:
    repo = box.root / name
    repo.mkdir(parents=True, exist_ok=True)
    box.run(["git", "init", "-q", "-b", "main"], cwd=repo, expect=0)
    (repo / "crapkit.toml").write_text(TS_TOML, encoding="utf-8", newline="\n")
    (repo / ".gitignore").write_text(".crapkit/\n", encoding="utf-8", newline="\n")
    (repo / "src").mkdir()
    (repo / "src" / "ok.ts").write_text(TS_OK, encoding="utf-8", newline="\n")
    box.run(["git", "add", "-A"], cwd=repo, expect=0)
    box.run(["git", "commit", "-q", "-m", "base"], cwd=repo, env=box.commit_env(), expect=0)
    return repo


def _install_candidate_plugin(box, candidate, repo: Path, mirror: gitmirror.Mirror) -> Path:
    mirror.publish(candidate.staged, candidate.version)
    run_lines(box, page_lines(CLAUDE), cwd=repo)
    root = Path(installed(box)["installPath"])
    assert root.is_dir()
    return root


def _bash_hook(box, cwd_str: str, argv: list[str], *, session: str = "bash-cell", cwd: Path | None = None):
    payload = {
        "session_id": session,
        "transcript_path": f"{cwd_str}/.transcript.jsonl",
        "cwd": cwd_str,
        "hook_event_name": "PostToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": "cat > src/a.ts <<'EOF'\nEOF"},
        "tool_response": {"stdout": "", "stderr": "", "interrupted": False},
    }
    return box.run(argv, cwd=cwd or box.root, input=json.dumps(payload))


def _assert_ts_p2(step) -> None:
    assert step.exit == 0 and step.stderr == "", (step.exit, step.stderr)
    obj = json.loads(step.stdout)
    ctx = obj["additionalContext"]
    assert obj["hookSpecificOutput"] == {"hookEventName": "PostToolUse", "additionalContext": ctx}
    assert "crapkit advisory: 1 function(s) over ceiling 6 in src/a.ts" in ctx
    assert "ccn 7" in ctx and "classify ( n )" in ctx
    assert "packet:" in ctx


def _plant_git_canary(box, directory: Path) -> Path:
    """Place a decoy `git` ahead of real git on PATH to prove zero git spawns."""
    canary_bin = directory / "no-git-bin"
    canary_bin.mkdir(parents=True, exist_ok=True)
    marker = directory / "git-spawned.txt"
    if os.name == "nt":
        (canary_bin / "git.cmd").write_text(f"@echo spawned > \"{marker}\"\n@exit /b 99\n", encoding="utf-8")
    else:
        shim = canary_bin / "git"
        shim.write_text(f"#!/bin/sh\necho spawned > '{marker}'\nexit 99\n", encoding="utf-8")
        shim.chmod(0o755)
    return marker


def _assert_no_git_silent(box, cwd_str: str, argv: list[str], canary_dir: Path, *, session: str) -> None:
    marker = _plant_git_canary(box, canary_dir)
    env = dict(box.env)
    env["PATH"] = os.pathsep.join([str(canary_dir / "no-git-bin"), env.get("PATH", "")])
    payload = {
        "session_id": session,
        "transcript_path": f"{cwd_str}/.transcript.jsonl",
        "cwd": cwd_str,
        "hook_event_name": "PostToolUse",
        "tool_name": "Bash",
        "tool_input": {"command": "cat > src/a.ts <<'EOF'\nEOF"},
        "tool_response": {"stdout": "", "stderr": "", "interrupted": False},
    }
    step = box.run(argv, cwd=box.root, input=json.dumps(payload), env=env)
    assert (step.exit, step.stdout, step.stderr) == (0, "", ""), (step.exit, step.stdout, step.stderr)
    assert not marker.exists(), "Bash hook spawned git in a repo with no crapkit.toml"


@cell("lin-claude-bash-fresh", channel="Claude marketplace", harness="Claude Code",
      scenario="fresh: plugin registers Edit|Write|Bash; TS heredoc advises with no settings edit, and no-toml starts no git",
      use_cases=USE_CASES, os="linux", image="core", cadence="push")
def test_claude_bash_fresh(box, candidate, templates):
    hosts.prepare(box, "claude-code", "fresh")
    cli_venv(box)
    repo = _ts_repo(box)
    mirror = gitmirror.make(box)
    root = _install_candidate_plugin(box, candidate, repo, mirror)
    spawns = hooks_rules.spawns(profiles.load("claude-code"), root, [("Bash", "")])
    assert spawns == [("Bash", "", ["crapkit", "claude-hook", "--protocol", "2"])]

    (repo / "src" / "a.ts").write_text(TS_CCN7, encoding="utf-8", newline="\n")
    _assert_ts_p2(_bash_hook(box, str(repo), spawns[0][2], cwd=repo))

    unmeasured = plain_repo(box, "no-toml-repo")
    (unmeasured / "src").mkdir()
    (unmeasured / "src" / "a.ts").write_text(TS_CCN7, encoding="utf-8", newline="\n")
    _assert_no_git_silent(box, str(unmeasured), spawns[0][2], box.root / "canary", session="bash-no-toml")


@cell("lin-claude-bash-upgrade", channel="Claude marketplace", harness="Claude Code",
      scenario="upgrade: leftover 0.8.x Bash settings entry is flagged as duplicate; removing it clears doctor and TS heredoc advises",
      use_cases=USE_CASES, os="linux", image="core", cadence="push")
def test_claude_bash_upgrade(box, candidate, templates):
    mirror = gitmirror.make(box)
    repo = _ts_repo(box)
    hosts.prepare(box, "claude-code", "upgrade", mirror=mirror, repo=repo)
    edit_settings(box, lambda s: s.setdefault("hooks", {}).setdefault("PostToolUse", []).append(OLD_BASH_ENTRY))

    mirror.publish(candidate.staged, candidate.version)
    steps = run_lines(box, page_lines(CLAUDE, index=1), cwd=repo, expect=None)
    assert [step.exit for step in steps[:-1]] == [0] * (len(steps) - 1), box.transcript.text()
    upgrade_cli(box)

    dup = doctor_plugin(box, cwd=repo)
    assert dup.exit == 1 and "duplicate" in dup.stdout and "(Bash)" in dup.stdout, dup.stdout

    edit_settings(box, lambda s: s.pop("hooks", None))
    clean = doctor_plugin(box, cwd=repo)
    assert clean.exit == 0, clean.stdout

    root = Path(installed(box)["installPath"])
    spawns = hooks_rules.spawns(profiles.load("claude-code"), root, [("Bash", "")])
    assert spawns == [("Bash", "", ["crapkit", "claude-hook", "--protocol", "2"])]
    (repo / "src" / "a.ts").write_text(TS_CCN7, encoding="utf-8", newline="\n")
    _assert_ts_p2(_bash_hook(box, str(repo), spawns[0][2], cwd=repo))


def _msys_spelling(path: Path) -> str:
    drive = path.drive.rstrip(":").lower()
    return f"/{drive}/" + path.as_posix().split(":/", 1)[1]


@cell("win-claude-bash-fresh", channel="Claude marketplace", harness="Claude Code",
      scenario="fresh native Windows: drive-letter and MSYS cwd spellings advise on TS heredoc with config and start no git without one",
      use_cases=USE_CASES, os="windows", image=None, cadence="nightly")
def test_claude_bash_fresh_windows(box, candidate, templates):
    hosts.prepare(box, "claude-code", "fresh")
    exe = cli_venv(box)
    assert exe.name.lower() == "crapkit.exe"
    repo = _ts_repo(box)
    mirror = gitmirror.make(box)
    root = _install_candidate_plugin(box, candidate, repo, mirror)
    spawns = hooks_rules.spawns(profiles.load("claude-code"), root, [("Bash", "")])
    assert spawns == [("Bash", "", ["crapkit", "claude-hook", "--protocol", "2"])]

    (repo / "src" / "a.ts").write_text(TS_CCN7, encoding="utf-8", newline="\n")
    for idx, cwd_str in enumerate((str(repo), _msys_spelling(repo))):
        _assert_ts_p2(_bash_hook(box, cwd_str, spawns[0][2], session=f"win-bash-{idx}", cwd=repo))

    unmeasured = plain_repo(box, "no-toml-win")
    (unmeasured / "src").mkdir()
    (unmeasured / "src" / "a.ts").write_text(TS_CCN7, encoding="utf-8", newline="\n")
    for idx, cwd_str in enumerate((str(unmeasured), _msys_spelling(unmeasured))):
        _assert_no_git_silent(box, cwd_str, spawns[0][2], box.root / f"canary-{idx}", session=f"win-none-{idx}")
