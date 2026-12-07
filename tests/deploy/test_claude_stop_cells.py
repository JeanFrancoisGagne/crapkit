"""Claude Code Stop check deploy cells: fresh install and N-1 upgrade.

- lin-claude-stop-fresh: installed plugin registers synchronous Stop; blocks a
  dirty breach once with `decision: "block"`, lets the second Stop in the same
  session through, respects `stop_hook_active: true`, and stays silent when
  `stop_check = false` or the tree is clean.
- lin-claude-stop-upgrade: upgrading an N-1 install to the candidate plugin and
  CLI delivers the gate-module Stop verdict (matching `rescore --gate --json`,
  mission-7 check) and passes `doctor --plugin-root`.
"""
from __future__ import annotations

import json
from pathlib import Path

from kit import gitmirror, hooks_rules, hosts, profiles
from kit.cells import cell
from test_claude_plugin import (CLAUDE, cli_venv, doctor_plugin, installed, measured_repo,
                                page_lines, run_lines, upgrade_cli)

PACKET = "protocol-2-step-09"
USE_CASES = "Stop check gate verdict, loop safety, stop_check off key"
EDITED = "calc/grade.py"
BREACH = ('    return "D"', '    if attempts > 5 and bonus:\n        return "E"\n    return "D"')


def _install_candidate_plugin(box, candidate, repo: Path, mirror: gitmirror.Mirror) -> Path:
    mirror.publish(candidate.staged, candidate.version)
    run_lines(box, page_lines(CLAUDE), cwd=repo)
    root = Path(installed(box)["installPath"])
    assert root.is_dir()
    return root


def _stop_argv(plugin_root: Path) -> list[str]:
    handlers = [h for h in hooks_rules.handlers(plugin_root) if h.event == "Stop"]
    assert len(handlers) == 1
    assert not handlers[0].entry.get("async", False)
    assert handlers[0].entry["timeout"] == 20
    return hooks_rules.argv(profiles.load("claude-code"), handlers[0])


def _run_stop(box, repo: Path, argv: list[str], *, session_id: str = "stop-cell",
              stop_hook_active: bool = False):
    payload = hooks_rules.payload(repo, tool="", event="Stop", session_id=session_id,
                                  stop_hook_active=stop_hook_active)
    return box.run(argv, cwd=repo, input=json.dumps(payload))


def _breach(repo: Path) -> None:
    path = repo / EDITED
    path.write_text(path.read_text(encoding="utf-8").replace(*BREACH), encoding="utf-8")


@cell("lin-claude-stop-fresh", channel="Claude marketplace", harness="Claude Code",
      scenario="fresh: plugin Stop blocks once on dirty breach, allows second Stop, respects active flag and stop_check = false",
      use_cases=USE_CASES, os="linux", image="core", cadence="push")
def test_claude_stop_fresh(box, candidate, templates):
    hosts.prepare(box, "claude-code", "fresh")
    cli_venv(box)
    repo = measured_repo(box, templates)
    mirror = gitmirror.make(box)
    root = _install_candidate_plugin(box, candidate, repo, mirror)
    argv = _stop_argv(root)

    clean = _run_stop(box, repo, argv, session_id="fresh-clean")
    assert (clean.exit, clean.stdout, clean.stderr) == (0, "", "")

    _breach(repo)
    active = _run_stop(box, repo, argv, session_id="fresh-loop", stop_hook_active=True)
    assert (active.exit, active.stdout, active.stderr) == (0, "", "")

    blocked = _run_stop(box, repo, argv, session_id="fresh-loop")
    assert blocked.exit == 0 and blocked.stderr == ""
    obj = json.loads(blocked.stdout)
    assert obj["decision"] == "block" and "grade(" in obj["reason"]

    second = _run_stop(box, repo, argv, session_id="fresh-loop")
    assert (second.exit, second.stdout, second.stderr) == (0, "", "")

    toml_path = repo / "crapkit.toml"
    toml_path.write_text(
        toml_path.read_text(encoding="utf-8").replace("[crapkit]\n", "[crapkit]\nstop_check = false\n", 1),
        encoding="utf-8",
    )
    disabled = _run_stop(box, repo, argv, session_id="fresh-off")
    assert (disabled.exit, disabled.stdout, disabled.stderr) == (0, "", "")


@cell("lin-claude-stop-upgrade", channel="Claude marketplace", harness="Claude Code",
      scenario="upgrade: N-1 plugin and CLI upgraded to candidate deliver gate-module Stop verdict and pass doctor",
      use_cases=USE_CASES, os="linux", image="core", cadence="push")
def test_claude_stop_upgrade(box, candidate, templates):
    mirror = gitmirror.make(box)
    repo = box.root / "work"
    repo.mkdir()
    hosts.prepare(box, "claude-code", "upgrade", mirror=mirror, repo=repo)
    box.run(["python", "-m", "pip", "install", "-q", "pytest", "pytest-cov"], expect=0)
    measured = measured_repo(box, templates)

    mirror.publish(candidate.staged, candidate.version)
    steps = run_lines(box, page_lines(CLAUDE, index=1), cwd=measured, expect=None)
    assert [s.exit for s in steps[:-1]] == [0] * (len(steps) - 1), box.transcript.text()
    upgrade_cli(box)

    root = Path(installed(box)["installPath"])
    argv = _stop_argv(root)
    _breach(measured)

    # Mission-7 check: Stop verdict comes from the gate module and agrees with rescore --gate --json.
    gate = box.run(["crapkit", "rescore", EDITED, "--gate", "--json"], cwd=measured, expect=6)
    gate_doc = json.loads(gate.stdout)
    assert gate_doc["gate"]["ok"] is False

    blocked = _run_stop(box, measured, argv, session_id="upgrade-stop")
    assert blocked.exit == 0 and blocked.stderr == ""
    obj = json.loads(blocked.stdout)
    assert obj["decision"] == "block"
    for breach in gate_doc["gate"]["breaches"]:
        assert breach["key_name"] in obj["reason"]

    doc = doctor_plugin(box, cwd=measured)
    assert doc.exit == 0 and doc.stdout.splitlines() == [f"crapkit doctor: checking {root}"]
