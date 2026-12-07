"""Claude Code SessionStart and every-harness MCP initialize session-notice deploy cells.

- lin-claude-session-fresh: installed plugin registers synchronous SessionStart;
  answers exit 0 with hookSpecificOutput.hookEventName SessionStart and the short
  session notice (<= 600 bytes), and stays silent with no config or session_notice = false.
- lin-claude-session-upgrade: upgrading an N-1 install to the candidate plugin and
  CLI delivers the SessionStart notice cleanly and passes doctor --plugin-root.
- lin-claude-session-skew: with CLAUDE_PLUGIN_ROOT pointing at a plugin manifest one
  release ahead of the installed CLI, SessionStart's additionalContext ends with the
  version-skew line naming both versions and `crapkit doctor --plugin-root`.
- lin-mcp-session-notice-<harness> (row `protocol-2-step-08`, nightly = "all"):
  under every harness pinned in tools/deploy/pins.toml, `crapkit mcp` initialize
  returns the session notice alongside the base instructions and lists 12 tools.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from kit import gitmirror, hooks_rules, hosts, profiles
from kit.cells import cell
from kit.mcp_client import McpClient
from test_claude_plugin import (CLAUDE, cli_venv, doctor_plugin, installed, measured_repo,
                                page_lines, plain_repo, run_lines, upgrade_cli)

PACKET = "protocol-2-step-08"
ROW = "protocol-2-step-08"
HARNESSES = profiles.pins()["harness"]
USE_CASES = "SessionStart notice, version-skew notice, MCP initialize instructions"
TOOLS = 12


def _marks(decorator) -> list:
    def test():
        pass
    return decorator(test).pytestmark


def _harness_cells(prefix: str, scenario: str) -> list:
    return [pytest.param(key, id=key, marks=_marks(cell(
        f"{prefix}-{key}", channel="pip venv", harness=key, scenario=scenario,
        use_cases=USE_CASES, os="linux", image=spec["image"],
        cadence="nightly", row=ROW, packet=PACKET)))
        for key, spec in sorted(HARNESSES.items())]


def _install_candidate_plugin(box, candidate, repo: Path, mirror: gitmirror.Mirror) -> Path:
    mirror.publish(candidate.staged, candidate.version)
    run_lines(box, page_lines(CLAUDE), cwd=repo)
    root = Path(installed(box)["installPath"])
    assert root.is_dir()
    return root


def _session_start_argv(plugin_root: Path) -> list[str]:
    handlers = [h for h in hooks_rules.handlers(plugin_root) if h.event == "SessionStart"]
    assert len(handlers) == 1
    assert not handlers[0].entry.get("async", False)
    return hooks_rules.argv(profiles.load("claude-code"), handlers[0])


def _run_session_start(box, repo: Path, argv: list[str], *, env: dict[str, str] | None = None,
                       source: str = "startup"):
    payload = hooks_rules.payload(repo, tool="", event="SessionStart", source=source)
    run_env = dict(box.env if env is None else env)
    if env is None:
        run_env.pop("CLAUDE_PLUGIN_ROOT", None)
    return box.run(argv, cwd=repo, input=json.dumps(payload), env=run_env)


def _assert_session_notice(step) -> str:
    assert step.exit == 0 and step.stderr == "", (step.exit, step.stderr)
    obj = json.loads(step.stdout)
    nested = obj["hookSpecificOutput"]
    assert nested["hookEventName"] == "SessionStart"
    ctx = nested["additionalContext"]
    assert "crapkit:" in ctx and "Ceilings:" in ctx and "Advisories follow edits." in ctx
    assert len(ctx.encode("utf-8")) <= 600
    return ctx


def _next_patch(version: str) -> str:
    parts = [int(part) for part in version.split(".")[:3]]
    return f"{parts[0]}.{parts[1]}.{parts[2] + 1}"


@cell("lin-claude-session-fresh", channel="Claude marketplace", harness="Claude Code",
      scenario="fresh: plugin SessionStart delivers <= 600-byte notice, silent without config or when disabled",
      use_cases=USE_CASES, os="linux", image="core", cadence="push")
def test_claude_session_fresh(box, candidate, templates):
    hosts.prepare(box, "claude-code", "fresh")
    cli_venv(box)
    repo = measured_repo(box, templates)
    mirror = gitmirror.make(box)
    root = _install_candidate_plugin(box, candidate, repo, mirror)
    argv = _session_start_argv(root)

    ctx = _assert_session_notice(_run_session_start(box, repo, argv))
    assert "doctor --plugin-root" not in ctx

    unmeasured = plain_repo(box, "no-toml-session")
    silent = _run_session_start(box, unmeasured, argv)
    assert (silent.exit, silent.stdout, silent.stderr) == (0, "", "")

    toml_path = repo / "crapkit.toml"
    toml_path.write_text(
        toml_path.read_text(encoding="utf-8").replace("[crapkit]\n", "[crapkit]\nsession_notice = false\n", 1),
        encoding="utf-8",
    )
    disabled = _run_session_start(box, repo, argv)
    assert (disabled.exit, disabled.stdout, disabled.stderr) == (0, "", "")


@cell("lin-claude-session-upgrade", channel="Claude marketplace", harness="Claude Code",
      scenario="upgrade: N-1 plugin and CLI upgraded to candidate deliver SessionStart notice and pass doctor",
      use_cases=USE_CASES, os="linux", image="core", cadence="push")
def test_claude_session_upgrade(box, candidate, templates):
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
    argv = _session_start_argv(root)
    _assert_session_notice(_run_session_start(box, measured, argv))
    doc = doctor_plugin(box, cwd=measured)
    assert doc.exit == 0 and doc.stdout.splitlines() == [f"crapkit doctor: checking {root}"]


@cell("lin-claude-session-skew", channel="Claude marketplace", harness="Claude Code",
      scenario="skew: CLAUDE_PLUGIN_ROOT one release ahead of CLI appends the version-skew line to SessionStart",
      use_cases=USE_CASES, os="linux", image="core", cadence="push")
def test_claude_session_skew(box, candidate, templates):
    hosts.prepare(box, "claude-code", "fresh")
    cli_venv(box)
    repo = measured_repo(box, templates)
    mirror = gitmirror.make(box)
    root = _install_candidate_plugin(box, candidate, repo, mirror)
    argv = _session_start_argv(root)

    ahead = box.root / "plugin-ahead"
    shutil.copytree(root, ahead)
    manifest = ahead / ".claude-plugin" / "plugin.json"
    data = json.loads(manifest.read_text(encoding="utf-8"))
    ahead_ver = _next_patch(candidate.version)
    data["version"] = ahead_ver
    manifest.write_text(json.dumps(data, indent=2), encoding="utf-8")

    env = {**box.env, "CLAUDE_PLUGIN_ROOT": str(ahead)}
    step = _run_session_start(box, repo, argv, env=env)
    assert step.exit == 0 and step.stderr == "", (step.exit, step.stderr)
    nested = json.loads(step.stdout)["hookSpecificOutput"]
    assert nested["hookEventName"] == "SessionStart"
    ctx = nested["additionalContext"]
    assert ctx.startswith("crapkit:")
    assert ahead_ver in ctx and candidate.version in ctx
    assert "crapkit doctor --plugin-root" in ctx


@pytest.mark.parametrize("key", _harness_cells(
    "lin-mcp-session-notice",
    "fresh: MCP initialize returns 12 tools and appends the session notice when crapkit.toml is present"))
def test_mcp_initialize_session_notice(box, templates, key):
    profiles.session_crapkit(box, templates)
    repo = profiles.measured_repo(box, templates)
    profiles.add_harnesses(box)

    with McpClient.in_box(box, ["crapkit", "mcp"], cwd=repo) as client:
        info = client.initialize("2025-06-18")
        names = [tool["name"] for tool in client.tools()]

    instructions = info["instructions"]
    assert len(names) == TOOLS
    assert "crapkit: CRAP combines" in instructions
    assert "Ceilings: default 6." in instructions
    assert "Advisories follow edits." in instructions
