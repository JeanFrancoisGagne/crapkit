"""Deploy cells: a held-out lane changes no step payload on Claude Code, Codex, Cursor, or pi.

Each of the four hosts runs fresh and upgrade through `hosts.prepare` on the
core image:
- `lin-held-out-step-claude-code` / `lin-up-held-out-step-claude-code`:
  installed Claude Code plugin (`crapkit claude-hook --protocol 2`) answers
  identically on PostToolUse Edit with and without a held-out lane measured by name.
- `lin-held-out-step-codex` / `lin-up-held-out-step-codex`:
  installed Codex plugin (`crapkit codex-hook`) answers identically on
  `apply_patch` with and without a held-out lane measured by name.
- `lin-held-out-step-cursor-agent` / `lin-up-held-out-step-cursor-agent`:
  installed `.cursor/hooks.json` (`crapkit claude-hook --protocol 2`) answers
  identically on `postToolUse` Write with and without a held-out lane.
- `lin-held-out-step-omp` / `lin-up-held-out-step-omp`:
  installed pi extension (`crapkit.ts` from the candidate wheel) sends an
  identical steer message on `turn_end` with and without a held-out lane.
"""
from __future__ import annotations

import json
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

from kit import gitmirror, hooks_rules, hosts, profiles, state, wheels
from kit.cells import cell
from test_claude_plugin import CLAUDE, cli_venv, installed, page_lines, run_lines, upgrade_cli
from test_codex_plugin import codex_root, codex_version, run_guide
from test_cursor_adapter_cells import _install_cursor_hooks
from test_pi_adapter_cells import _install_extension_from_wheel, _run_extension

PACKET = "protocol-2-step-10"
PIP = "pip in the active environment"
USE_CASES = "held-out lane step isolation on all four adapter hosts, fresh and upgrade"
TARGET_REL = "src/app.py"

SOURCE = (
    "def f(x):\n"
    "    if x:\n"
    "        return 1\n"
    "    return 2\n\n\n"
    "def g(y):\n"
    "    if y:\n"
    "        return 3\n"
    "    return 4\n"
)

BREACH_G = (
    "def f(x):\n"
    "    if x:\n"
    "        return 1\n"
    "    return 2\n\n\n"
    "def g(y):\n"
    + "".join(f"    if y == {n}:\n        return {n}\n" for n in range(7))
    + "    return 4\n"
)

# `unit` covers f wholly and leaves g at 0%; `hidden` covers g at 100% and fails `test_secret`.
MAKE_COV = (
    "import json, sys\n"
    "lane = sys.argv[1]\n"
    "if lane == 'hidden':\n"
    "    fns = {\n"
    "        'f': {'start_line': 1, 'executed_lines': [1, 2, 4], 'missing_lines': [3],\n"
    "              'summary': {'covered_lines': 3, 'num_statements': 4, 'num_branches': 2, 'covered_branches': 1}},\n"
    "        'g': {'start_line': 7, 'executed_lines': [7, 8, 9, 10], 'missing_lines': [],\n"
    "              'summary': {'covered_lines': 4, 'num_statements': 4, 'num_branches': 2, 'covered_branches': 2}},\n"
    "    }\n"
    "    ran, miss = [1, 2, 4, 7, 8, 9, 10], [3]\n"
    "    ctx = {'8': ['tests/test_hidden.py::test_secret|run']}\n"
    "else:\n"
    "    fns = {\n"
    "        'f': {'start_line': 1, 'executed_lines': [1, 2, 3, 4], 'missing_lines': [],\n"
    "              'summary': {'covered_lines': 4, 'num_statements': 4, 'num_branches': 2, 'covered_branches': 2}},\n"
    "        'g': {'start_line': 7, 'executed_lines': [], 'missing_lines': [7, 8, 9, 10],\n"
    "              'summary': {'covered_lines': 0, 'num_statements': 4, 'num_branches': 2, 'covered_branches': 0}},\n"
    "    }\n"
    "    ran, miss = [1, 2, 3, 4], [7, 8, 9, 10]\n"
    "    ctx = {'2': ['tests/test_unit.py::test_open|run']}\n"
    "report = {'meta': {'branch_coverage': True}, 'files': {'src/app.py': {\n"
    "    'executed_lines': ran, 'missing_lines': miss, 'contexts': ctx, 'functions': fns}}}\n"
    "open('cov-' + lane + '.json', 'w', encoding='utf-8').write(json.dumps(report))\n"
    "failed = '<failure message=\"hidden failure\"/>' if lane == 'hidden' else ''\n"
    "open('junit-' + lane + '.xml', 'w', encoding='utf-8').write(\n"
    "    '<testsuite tests=\"1\" failures=\"%d\"><testcase classname=\"tests.test_%s\" name=\"test_secret\">%s'\n"
    "    '</testcase></testsuite>' % (1 if failed else 0, lane, failed))\n"
    "sys.exit(1 if failed else 0)\n"
)

BASE_CONFIG = """[crapkit]
target = 6

[[scope]]
name = "src"
paths = ["src"]
languages = ["python"]

[exclude]
globs = ["make_cov.py"]

[[lane]]
name = "unit"
command = "python make_cov.py unit"
artifact = "cov-unit.json"
results_artifact = "junit-unit.xml"
parser = "coveragepy"
scopes = ["src"]
full_suite = false
"""

HIDDEN_LANE = """
[[lane]]
name = "hidden"
command = "python make_cov.py hidden"
artifact = "cov-hidden.json"
results_artifact = "junit-hidden.xml"
parser = "coveragepy"
scopes = ["src"]
full_suite = false
role = "held_out"
"""


def _container_config(config: str) -> str:
    if not profiles.in_container():
        return config
    return config.replace("[[lane]]\n", f"[[lane]]\n{profiles.CONTAINER_KEY}\n")


def _build_repo(box, name: str, *, with_hidden: bool) -> Path:
    repo = box.root / name
    (repo / "src").mkdir(parents=True)
    cfg = BASE_CONFIG + (HIDDEN_LANE if with_hidden else "")
    state.write(repo, {
        "crapkit.toml": _container_config(cfg),
        ".gitignore": ".crapkit/\ncov-*.json\njunit-*.xml\n",
        TARGET_REL: SOURCE,
        "make_cov.py": MAKE_COV,
    })
    box.run(["git", "init", "-q", "-b", "main"], cwd=repo, expect=0)
    profiles.commit(box, repo, "base")
    return repo


def _prepare_pair(box, prefix: str) -> tuple[Path, Path]:
    """Build `held` and `plain`, measure both with bare coverage, measure `hidden` on `held`, then breach `g`."""
    held = _build_repo(box, f"{prefix}-held", with_hidden=True)
    plain = _build_repo(box, f"{prefix}-plain", with_hidden=False)
    for repo in (plain, held):
        box.run(["crapkit", "coverage"], cwd=repo, expect=0)
    step = box.run(["crapkit", "coverage", "--lane", "hidden", "--json"], cwd=held, expect=0)
    parsed = json.loads(step.stdout)
    assert parsed["kind"] == "held_out" and list(parsed["lanes"]) == ["hidden"], step.stdout
    for repo in (held, plain):
        (repo / TARGET_REL).write_text(BREACH_G, encoding="utf-8", newline="\n")
    return held, plain


def _masked_repo(repo: Path, text: str) -> str:
    for form in {str(repo), repo.as_posix(), json.dumps(str(repo))[1:-1]}:
        text = text.replace(form, "<repo>")
    return text


def _assert_host_answers_equal(held: Path, plain: Path, with_hidden: str, without: str) -> None:
    a, b = _masked_repo(held, with_hidden), _masked_repo(plain, without)
    assert a.encode("utf-8") == b.encode("utf-8"), f"with_hidden:\n{a}\n=== without:\n{b}"
    assert "crapkit advisory:" in a and "cov 0%" in a and "packet:" in a, a
    assert "hidden" not in a and "test_secret" not in a and "cov 100%" not in a, a


# --- Claude Code --------------------------------------------------------------


def _claude_step(box, repo: Path, argv: list[str], session: str) -> str:
    payload = hooks_rules.payload(repo, TARGET_REL, tool="Edit", session_id=session)
    step = box.run(argv, cwd=repo, input=json.dumps(payload))
    assert step.exit == 0 and step.stderr == "", (step.exit, step.stderr)
    return step.stdout


def _claude_verify_pair(box, root: Path, prefix: str) -> None:
    spawns = hooks_rules.spawns(profiles.load("claude-code"), root, [("Edit", TARGET_REL)])
    assert spawns == [("Edit", TARGET_REL, ["crapkit", "claude-hook", "--protocol", "2"])]
    held, plain = _prepare_pair(box, prefix)
    _assert_host_answers_equal(
        held,
        plain,
        _claude_step(box, held, spawns[0][2], f"{prefix}-session"),
        _claude_step(box, plain, spawns[0][2], f"{prefix}-session"),
    )


@cell("lin-held-out-step-claude-code", channel="Claude marketplace", harness="Claude Code",
      scenario="fresh: Claude Code protocol-2 Edit step answer is byte-identical with and without a held-out lane",
      use_cases=USE_CASES, os="linux", image="core", cadence="nightly")
def test_held_out_step_claude_code_fresh(box, candidate):
    hosts.prepare(box, "claude-code", "fresh")
    cli_venv(box)
    work = box.root / "work"
    work.mkdir()
    mirror = gitmirror.make(box)
    mirror.publish(candidate.staged, candidate.version)
    run_lines(box, page_lines(CLAUDE), cwd=work)
    root = Path(installed(box)["installPath"])
    _claude_verify_pair(box, root, "claude-fresh")


@cell("lin-up-held-out-step-claude-code", channel="Claude marketplace", harness="Claude Code",
      scenario="upgrade: upgraded Claude Code CLI and plugin answer identically with and without a held-out lane",
      use_cases=USE_CASES, os="linux", image="core", cadence="nightly")
def test_held_out_step_claude_code_upgrade(box, candidate):
    mirror = gitmirror.make(box)
    work = box.root / "work"
    work.mkdir()
    hosts.prepare(box, "claude-code", "upgrade", mirror=mirror, repo=work)
    upgrade_cli(box)
    mirror.publish(candidate.staged, candidate.version)
    steps = run_lines(box, page_lines(CLAUDE, index=1), cwd=work, expect=None)
    assert [step.exit for step in steps[:-1]] == [0] * (len(steps) - 1), box.transcript.text()
    root = Path(installed(box)["installPath"])
    _claude_verify_pair(box, root, "claude-up")


# --- Codex --------------------------------------------------------------------


def _codex_step(box, repo: Path, argv: list[str], session: str) -> str:
    payload = {
        "session_id": session,
        "turn_id": "turn-1",
        "transcript_path": None,
        "cwd": str(repo),
        "hook_event_name": "PostToolUse",
        "model": "gpt-5.4",
        "permission_mode": "default",
        "tool_name": "apply_patch",
        "tool_use_id": "call_1",
        "tool_input": {"command": f"*** Begin Patch\n*** Update File: {TARGET_REL}\n@@\n*** End Patch\n"},
        "tool_response": {"output": f"M {TARGET_REL}\n"},
    }
    step = box.run(argv, cwd=repo, input=json.dumps(payload))
    assert step.exit == 0 and step.stderr == "", (step.exit, step.stderr)
    return step.stdout


def _codex_verify_pair(box, root: Path, prefix: str) -> None:
    spawns = hooks_rules.spawns(profiles.load("codex"), root, [("apply_patch", TARGET_REL)])
    assert spawns == [("apply_patch", TARGET_REL, ["crapkit", "codex-hook"])]
    held, plain = _prepare_pair(box, prefix)
    _assert_host_answers_equal(
        held,
        plain,
        _codex_step(box, held, spawns[0][2], f"{prefix}-session"),
        _codex_step(box, plain, spawns[0][2], f"{prefix}-session"),
    )


@cell("lin-held-out-step-codex", channel="Codex marketplace", harness="Codex",
      scenario="fresh: Codex apply_patch step answer is byte-identical with and without a held-out lane",
      use_cases=USE_CASES, os="linux", image="core", cadence="nightly")
def test_held_out_step_codex_fresh(box, candidate):
    hosts.prepare(box, "codex", "fresh")
    cli_venv(box)
    work = box.root / "work"
    work.mkdir()
    mirror = gitmirror.make(box)
    mirror.publish(candidate.staged, candidate.version)
    run_lines(box, page_lines("Codex"), cwd=work)
    root = codex_root(box, codex_version(box) or "")
    _codex_verify_pair(box, root, "codex-fresh")


@cell("lin-up-held-out-step-codex", channel="Codex marketplace", harness="Codex",
      scenario="upgrade: upgraded Codex CLI and plugin answer identically with and without a held-out lane",
      use_cases=USE_CASES, os="linux", image="core", cadence="nightly")
def test_held_out_step_codex_upgrade(box, candidate):
    mirror = gitmirror.make(box)
    work = box.root / "work"
    work.mkdir()
    hosts.prepare(box, "codex", "upgrade", mirror=mirror, repo=work)
    mirror.publish(candidate.staged, candidate.version)
    upgrade_cli(box)
    steps = run_guide(box, work)
    assert all(step.exit == 0 for step in steps)
    root = codex_root(box, codex_version(box) or "")
    _codex_verify_pair(box, root, "codex-up")


# --- Cursor -------------------------------------------------------------------


def _cursor_step(box, candidate, repo: Path, session: str) -> str:
    argv = _install_cursor_hooks(candidate, repo)
    payload = hooks_rules.payload(repo, TARGET_REL, tool="Write", profile=profiles.load("cursor"), session_id=session)
    step = box.run(argv, cwd=repo, input=json.dumps(payload))
    assert step.exit == 0 and step.stderr == "", (step.exit, step.stderr)
    return step.stdout


def _cursor_verify_pair(box, candidate, prefix: str) -> None:
    held, plain = _prepare_pair(box, prefix)
    _assert_host_answers_equal(
        held,
        plain,
        _cursor_step(box, candidate, held, f"{prefix}-session"),
        _cursor_step(box, candidate, plain, f"{prefix}-session"),
    )


@cell("lin-held-out-step-cursor-agent", channel=".cursor/hooks.json", harness="Cursor agent",
      scenario="fresh: Cursor postToolUse Write step answer is byte-identical with and without a held-out lane",
      use_cases=USE_CASES, os="linux", image="core", cadence="nightly")
def test_held_out_step_cursor_fresh(box, candidate):
    host = hosts.prepare(box, "cursor-agent", "fresh")
    box.run([host.command, "--version"], expect=0)
    cli_venv(box)
    _cursor_verify_pair(box, candidate, "cursor-fresh")


@cell("lin-up-held-out-step-cursor-agent", channel=".cursor/hooks.json", harness="Cursor agent",
      scenario="upgrade: upgraded Cursor CLI with plugin/cursor/hooks.json answers identically with and without a held-out lane",
      use_cases=USE_CASES, os="linux", image="core", cadence="nightly")
def test_held_out_step_cursor_upgrade(box, candidate):
    mirror = gitmirror.make(box)
    work = box.root / "work"
    work.mkdir()
    host = hosts.prepare(box, "cursor-agent", "upgrade", mirror=mirror, repo=work)
    box.run([host.command, "--version"], expect=0)
    upgrade_cli(box)
    _cursor_verify_pair(box, candidate, "cursor-up")


# --- pi (oh-my-pi) ------------------------------------------------------------


def _pi_step(box, ext_path: Path, repo: Path, session: str) -> str:
    res = _run_extension(box, ext_path, repo, session_id=session, turns=1)
    assert len(res["sent"]) == 1, res
    msg = res["sent"][0]
    assert msg["options"] == {"deliverAs": "steer"}
    return msg["message"]["content"]


def _pi_verify_pair(box, ext_path: Path, prefix: str) -> None:
    held, plain = _prepare_pair(box, prefix)
    _assert_host_answers_equal(
        held,
        plain,
        _pi_step(box, ext_path, held, f"{prefix}-session"),
        _pi_step(box, ext_path, plain, f"{prefix}-session"),
    )


@cell("lin-held-out-step-omp", channel="wheel package data", harness="oh-my-pi",
      scenario="fresh: pi crapkit.ts steer text is byte-identical with and without a held-out lane",
      use_cases=USE_CASES, os="linux", image="core", cadence="nightly")
def test_held_out_step_pi_fresh(box, candidate, templates):
    host = hosts.prepare(box, "omp", "fresh")
    assert "18.3.0" in box.run([host.command, "--version"], expect=0).stdout
    profiles.session_crapkit(box, templates)
    ext_path = _install_extension_from_wheel(box, candidate)
    _pi_verify_pair(box, ext_path, "pi-fresh")


@cell("lin-up-held-out-step-omp", channel="wheel package data", harness="oh-my-pi",
      scenario="upgrade: upgraded oh-my-pi CLI + crapkit.ts steer text is byte-identical with and without a held-out lane",
      use_cases=USE_CASES, os="linux", image="core", cadence="nightly")
def test_held_out_step_pi_upgrade(box, candidate):
    mirror = gitmirror.make(box)
    work = box.root / "work"
    work.mkdir()
    host = hosts.prepare(box, "omp", "upgrade", mirror=mirror, repo=work)
    assert wheels.n_minus_1() in box.run(["crapkit", "--version"], expect=0).stdout
    state.upgrade_to(box, box.root, candidate, state.upgrade_line(PIP))
    ext_path = _install_extension_from_wheel(box, candidate)
    _pi_verify_pair(box, ext_path, "pi-up")
    assert "crapkit" in host.config.read_text(encoding="utf-8")


@pytest.mark.kit
def test_held_out_step_container_config_marks_every_lane_container_ok(tmp_path, monkeypatch):
    box = SimpleNamespace(root=tmp_path, run=lambda *args, **kwargs: None)
    monkeypatch.setattr(profiles, "commit", lambda *args, **kwargs: None)

    monkeypatch.setattr(profiles, "in_container", lambda: True)
    repo = _build_repo(box, "in-container", with_hidden=True)
    lanes = tomllib.loads((repo / "crapkit.toml").read_text(encoding="utf-8"))["lane"]
    assert [(lane["name"], lane.get("container_ok"), lane.get("role")) for lane in lanes] == [
        ("unit", True, None),
        ("hidden", True, "held_out"),
    ]

    monkeypatch.setattr(profiles, "in_container", lambda: False)
    host_repo = _build_repo(box, "on-host", with_hidden=True)
    host_lanes = tomllib.loads((host_repo / "crapkit.toml").read_text(encoding="utf-8"))["lane"]
    assert [(lane["name"], lane.get("container_ok"), lane.get("role")) for lane in host_lanes] == [
        ("unit", None, None),
        ("hidden", None, "held_out"),
    ]
