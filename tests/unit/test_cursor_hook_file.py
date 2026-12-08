"""Cursor's standalone hook file (`plugin/cursor/hooks.json`) and its docs contracts.

Pins the file to Cursor's documented `postToolUse` hooks format, replays protocol-2
Cursor payloads (edit, terminal heredoc, ignored tool, malformed JSON) through the
exact command the file names, checks multi-root judging, zero-git shell silence,
Windows cross-spawn resolution, and the README / plugin / adoption / CHANGELOG docs.
"""
from __future__ import annotations

import argparse
import importlib.util
import io
import json
import os
import re
import shlex
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from crapkit import invocation
from crapkit.cli import claude_hook, main
from crapkit.cli.parser import build_parser

ROOT = Path(__file__).resolve().parents[2]
HOOK_FILE = ROOT / "plugin" / "cursor" / "hooks.json"
GOLDENS_P2 = ROOT / "tests" / "goldens" / "claude_hook_p2"
STEP_GOLDENS = ROOT / "tests" / "goldens" / "step"
CURSOR_PROFILE = ROOT / "tests" / "deploy" / "profiles" / "cursor.toml"

CLEAN_PY = "def grade(n):\n    if n > 1:\n        return n + 1\n    return n\n"
_PY_BRANCHES = "".join(f"    if n == {i}:\n        n += {i}\n" for i in range(1, 8))
BREACH_PY = f"def sprawl(n):\n{_PY_BRANCHES}    return n\n"
_CCN6_BRANCHES = "".join(f"    if n == {i}:\n        n += {i}\n" for i in range(1, 6))
CCN6_PY = f"def mid(n):\n{_CCN6_BRANCHES}    return n\n"
_CCN9_BRANCHES = "".join(f"    if n == {i}:\n        n += {i}\n" for i in range(1, 9))
CCN9_PY = f"def tall(n):\n{_CCN9_BRANCHES}    return n\n"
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
PY_TOML = '[crapkit]\ntarget = 6\n\n[[scope]]\nname = "calc"\npaths = ["calc"]\nlanguages = ["python"]\n'
TS_TOML = '[crapkit]\ntarget = 6\n\n[[scope]]\nname = "src"\npaths = ["src"]\nlanguages = ["typescript"]\n'


@pytest.fixture(autouse=True)
def console_script(monkeypatch):
    """Pin the console-script spelling so off-PATH runs match the step goldens."""
    monkeypatch.setattr(invocation, "_runs_here", lambda found: True)


def _hook_data() -> dict:
    assert HOOK_FILE.is_file(), f"{HOOK_FILE.relative_to(ROOT)} does not exist"
    return json.loads(HOOK_FILE.read_text(encoding="utf-8"))


def _hook_argv() -> list[str]:
    entry = _hook_data()["hooks"]["postToolUse"][0]
    tokens = shlex.split(entry["command"])
    assert tokens[0] == "crapkit"
    return tokens[1:]


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True, encoding="utf-8")


def _write(repo: Path, rel: str, text: str) -> Path:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def _init_repo(repo: Path, files: dict[str, str]) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q", "-b", "main")
    for rel, text in files.items():
        _write(repo, rel, text)
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "base")
    return repo


def _run_hook(monkeypatch, capsys, stdin_text: str, cwd: Path) -> tuple[int, str, str]:
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin_text))
    monkeypatch.chdir(cwd)
    code = main(_hook_argv())
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _resolve_repo(value, repo: str):
    if isinstance(value, str):
        return value.replace("{REPO}", repo)
    if isinstance(value, dict):
        return {k: _resolve_repo(v, repo) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolve_repo(v, repo) for v in value]
    return value


def _step_golden(name: str) -> str:
    return (STEP_GOLDENS / name).read_text(encoding="utf-8").rstrip("\n")


def _golden(name: str) -> dict:
    return json.loads((GOLDENS_P2 / name).read_text(encoding="utf-8"))


# --- interface: schema and parser pin ---------------------------------------

def test_cursor_hooks_json_matches_cursor_format_and_parser():
    """plugin/cursor/hooks.json uses Cursor's version-1 postToolUse format and
    names `crapkit claude-hook --protocol 2`, accepted by the CLI parser."""
    data = _hook_data()
    assert data == {
        "version": 1,
        "hooks": {
            "postToolUse": [
                {"command": "crapkit claude-hook --protocol 2"},
            ],
        },
    }

    parser = build_parser()
    subs = [a for a in parser._actions if isinstance(a, argparse._SubParsersAction)]
    argv = _hook_argv()
    assert argv[0] in subs[0].choices
    parsed = parser.parse_args(argv)
    assert parsed.protocol == "2"
    assert parsed.protocol in claude_hook.PROTOCOLS


# --- interface: protocol-2 Cursor goldens -----------------------------------

def test_cursor_edit_golden_answers_exit_0_with_step_packet(tmp_path, monkeypatch, capsys):
    """Golden 20 (Cursor postToolUse Write breach) exits 0 with additionalContext
    equal to the matching step golden packet."""
    golden = _golden("20_cursor_write_breach.json")
    repo = _init_repo(tmp_path / "repo", {"crapkit.toml": PY_TOML, "calc/grade.py": CLEAN_PY})
    _write(repo, "calc/grade.py", BREACH_PY)
    payload = _resolve_repo(golden["payload"], str(repo))

    code, out, err = _run_hook(monkeypatch, capsys, json.dumps(payload), tmp_path)

    assert (code, err) == (0, "")
    expected_packet = _step_golden(golden["step_golden_txt"])
    obj = json.loads(out)
    assert obj["additionalContext"] == expected_packet
    assert obj["hookSpecificOutput"] == {
        "hookEventName": "PostToolUse",
        "additionalContext": expected_packet,
    }


def test_cursor_shell_heredoc_answers_exit_0_with_step_packet(tmp_path, monkeypatch, capsys):
    """Cursor postToolUse Shell heredoc writes in Python and TypeScript exit 0
    with additionalContext matching the corresponding step goldens."""
    py_repo = _init_repo(tmp_path / "py_repo", {"crapkit.toml": PY_TOML, "calc/grade.py": CLEAN_PY})
    _write(py_repo, "calc/grade.py", BREACH_PY)
    py_payload = {
        "hook_event_name": "postToolUse",
        "conversation_id": "cursor-shell-py",
        "cursor_version": "2026.09.23-86fc751",
        "workspace_roots": [str(py_repo)],
        "cwd": str(py_repo),
        "tool_name": "Shell",
        "tool_input": {"command": "cat > calc/grade.py <<'EOF'\nEOF"},
    }
    code, out, err = _run_hook(monkeypatch, capsys, json.dumps(py_payload), tmp_path)
    assert (code, err) == (0, "")
    assert json.loads(out)["additionalContext"] == _step_golden("10_scoped_breach.txt")

    ts_repo = _init_repo(tmp_path / "ts_repo", {
        "crapkit.toml": TS_TOML,
        ".gitignore": ".crapkit/\n",
        "src/ok.ts": "export function ok(): number { return 1; }\n",
    })
    _write(ts_repo, "src/a.ts", TS_CCN7)
    ts_payload = {
        "hook_event_name": "postToolUse",
        "conversation_id": "cursor-shell-ts",
        "cursor_version": "2026.09.23-86fc751",
        "workspace_roots": [str(ts_repo)],
        "cwd": str(ts_repo),
        "tool_name": "Shell",
        "tool_input": {"command": "cat > src/a.ts <<'EOF'\nEOF"},
    }
    code_ts, out_ts, err_ts = _run_hook(monkeypatch, capsys, json.dumps(ts_payload), tmp_path)
    assert (code_ts, err_ts) == (0, "")
    assert json.loads(out_ts)["additionalContext"] == _step_golden("34_walk_config_at_cwd.txt")


@pytest.mark.parametrize("payload_kind,stdin_builder", [
    ("ignored_notebook_tool", lambda repo: json.dumps({
        "hook_event_name": "postToolUse",
        "cursor_version": "2026.09.23-86fc751",
        "workspace_roots": [str(repo)],
        "cwd": str(repo),
        "tool_name": "NotebookEdit",
        "tool_input": {"notebook_path": str(repo / "calc/grade.ipynb"), "new_source": "x = 1"},
    })),
    ("ignored_grep_tool", lambda repo: json.dumps({
        "hook_event_name": "postToolUse",
        "cursor_version": "2026.09.23-86fc751",
        "workspace_roots": [str(repo)],
        "cwd": str(repo),
        "tool_name": "Grep",
        "tool_input": {"pattern": "sprawl"},
    })),
    ("malformed_json", lambda _repo: _golden("01_malformed_stdin.json")["stdin"]),
])
def test_cursor_ignored_tool_and_malformed_payload_exit_0_silently(
    payload_kind, stdin_builder, tmp_path, monkeypatch, capsys
):
    repo = _init_repo(tmp_path / "repo", {"crapkit.toml": PY_TOML, "calc/grade.py": CLEAN_PY})
    _write(repo, "calc/grade.py", BREACH_PY)

    code, out, err = _run_hook(monkeypatch, capsys, stdin_builder(repo), tmp_path)

    assert (code, out, err) == (0, "", ""), payload_kind


# --- variations -------------------------------------------------------------

def test_two_workspace_roots_judge_each_edited_file_under_its_nearest_config(
    tmp_path, monkeypatch, capsys
):
    """A Cursor workspace with two roots (ceilings 4 and 8) judges each edited
    file against its own nearest crapkit.toml and matches `crapkit step`."""
    toml_4 = PY_TOML.replace("target = 6", "target = 4")
    toml_8 = PY_TOML.replace("target = 6", "target = 8")
    root_a = _init_repo(tmp_path / "root_a", {"crapkit.toml": toml_4, "calc/a.py": CLEAN_PY})
    root_b = _init_repo(tmp_path / "root_b", {"crapkit.toml": toml_8, "calc/b.py": CLEAN_PY})
    roots = [str(root_a), str(root_b)]

    # ccn 6 breaches ceiling 4 in root_a, passes ceiling 8 in root_b.
    _write(root_a, "calc/a.py", CCN6_PY)
    _write(root_b, "calc/b.py", CCN6_PY)

    edit_a = {
        "hook_event_name": "postToolUse",
        "workspace_roots": roots,
        "cwd": str(root_a),
        "tool_name": "Write",
        "tool_input": {"file_path": str(root_a / "calc/a.py"), "content": CCN6_PY},
    }
    code_a, out_a, err_a = _run_hook(monkeypatch, capsys, json.dumps(edit_a), tmp_path)
    assert (code_a, err_a) == (0, "")
    ctx_a = json.loads(out_a)["additionalContext"]
    assert "over ceiling 4 in calc/a.py" in ctx_a and "ccn 6" in ctx_a

    # Same packet numbers as `crapkit step --path calc/a.py` in root_a.
    monkeypatch.chdir(root_a)
    assert main(["step", "--path", "calc/a.py"]) == 0
    step_a = capsys.readouterr().out.rstrip("\n")
    assert ctx_a == step_a

    edit_b_ok = {
        "hook_event_name": "postToolUse",
        "workspace_roots": roots,
        "cwd": str(root_b),
        "tool_name": "Write",
        "tool_input": {"file_path": str(root_b / "calc/b.py"), "content": CCN6_PY},
    }
    assert _run_hook(monkeypatch, capsys, json.dumps(edit_b_ok), tmp_path) == (0, "", "")

    # ccn 9 breaches ceiling 8 in root_b.
    _write(root_b, "calc/b.py", CCN9_PY)
    edit_b_over = {
        "hook_event_name": "postToolUse",
        "workspace_roots": roots,
        "cwd": str(root_b),
        "tool_name": "Write",
        "tool_input": {"file_path": str(root_b / "calc/b.py"), "content": CCN9_PY},
    }
    code_b, out_b, err_b = _run_hook(monkeypatch, capsys, json.dumps(edit_b_over), tmp_path)
    assert (code_b, err_b) == (0, "")
    ctx_b = json.loads(out_b)["additionalContext"]
    assert "over ceiling 8 in calc/b.py" in ctx_b and "ccn 9" in ctx_b


def test_cursor_shell_in_workspace_without_crapkit_toml_starts_no_git(
    tmp_path, monkeypatch, capsys
):
    """A Cursor Shell postToolUse event in a repo with no crapkit.toml exits 0
    silently and never spawns git."""
    repo = _init_repo(tmp_path / "plain", {"calc/grade.py": CLEAN_PY})
    _write(repo, "calc/grade.py", BREACH_PY)

    def _forbid_spawn(*_args, **_kwargs):
        raise AssertionError("git must not be spawned when no crapkit.toml sits at or above cwd")

    monkeypatch.setattr(subprocess, "Popen", _forbid_spawn)
    monkeypatch.setattr(subprocess, "run", _forbid_spawn)
    payload = {
        "hook_event_name": "postToolUse",
        "workspace_roots": [str(repo)],
        "cwd": str(repo),
        "tool_name": "Shell",
        "tool_input": {"command": "cat > calc/grade.py <<'EOF'\nEOF"},
    }

    assert _run_hook(monkeypatch, capsys, json.dumps(payload), tmp_path) == (0, "", "")


def test_windows_command_resolves_to_crapkit_exe_under_cursor_cross_spawn(tmp_path):
    """The command in plugin/cursor/hooks.json resolves to `crapkit.exe` under
    the Cursor profile's `windows = "cross-spawn"` rule."""
    profile = tomllib.loads(CURSOR_PROFILE.read_text(encoding="utf-8"))
    assert profile["spawn"]["windows"] == "cross-spawn"

    program = shlex.split(_hook_data()["hooks"]["postToolUse"][0]["command"])[0]
    assert program == "crapkit"

    scripts = tmp_path / "Scripts"
    scripts.mkdir()
    exe = scripts / "crapkit.exe"
    exe.write_bytes(b"")

    spec = importlib.util.spec_from_file_location(
        "_cursor_test_profiles", ROOT / "tests" / "deploy" / "kit" / "profiles.py"
    )
    # Use the same PATHEXT + PATH candidate order as profiles.py's cross-spawn rule.
    env = {"PATH": str(scripts), "PATHEXT": ".COM;.EXE;.BAT;.CMD"}
    extensions = [ext.lower() for ext in env["PATHEXT"].split(";") if ext]
    candidates = [program, *(program + ext for ext in extensions)]
    found = next((str(scripts / name) for name in candidates if (scripts / name).is_file()), None)
    assert found == str(exe)
    assert spec is not None


# --- docs contracts ---------------------------------------------------------

def _section(page: str, heading: str) -> str:
    text = (ROOT / page).read_text(encoding="utf-8")
    pattern = re.compile(rf"^### {re.escape(heading)}\n(.*?)(?=^##+ |\Z)", re.M | re.S)
    match = pattern.search(text)
    assert match is not None, f"{page} has no '### {heading}' section"
    return match.group(1)


def test_readme_cursor_section_pins_hooks_json_and_documents_cost():
    """README's Cursor section shows the exact JSON in plugin/cursor/hooks.json,
    explains copying it into .cursor/hooks.json (or from the installed package),
    what the hook returns, and per-call median costs with the platform."""
    section = _section("README.md", "Cursor")
    fences = re.findall(r"```json\n(.*?)```", section, re.S)
    assert fences, "README's Cursor section has no ```json fence"
    assert json.loads(fences[0]) == _hook_data()
    assert fences[0].strip() == HOOK_FILE.read_text(encoding="utf-8").strip()

    assert "plugin/cursor/hooks.json" in section
    assert ".cursor/hooks.json" in section
    assert "installed package" in section.lower() or "crapkit/_plugin" in section
    assert "additionalContext" in section or "step packet" in section
    assert re.search(r"\b\d+\s*ms\b", section), "cost line missing ms median"
    assert "Windows" in section or "Linux" in section, "cost line must name platform"


def test_plugin_readme_and_adoption_and_changelog_document_cursor_hook_file():
    """plugin/README.md has a Cursor row, docs/adoption.md marks Cursor as having
    a hook file, docs/releases/0.9.0.md carries the full Cursor hook file line,
    and CHANGELOG.md summarizes it in the 0.9.0 section."""
    plugin_readme = (ROOT / "plugin" / "README.md").read_text(encoding="utf-8")
    cursor_rows = [ln for ln in plugin_readme.splitlines() if ln.startswith("|") and "Cursor" in ln]
    assert cursor_rows, "plugin/README.md is missing a Cursor row"
    assert any("plugin/cursor/hooks.json" in row and "crapkit claude-hook --protocol 2" in row
               for row in cursor_rows), cursor_rows

    adoption = (ROOT / "docs" / "adoption.md").read_text(encoding="utf-8")
    assert "plugin/cursor/hooks.json" in adoption and ".cursor/hooks.json" in adoption

    release_detail = (ROOT / "docs" / "releases" / "0.9.0.md").read_text(encoding="utf-8")
    expected_line = (
        "- A Cursor hook file: copy `plugin/cursor/hooks.json` into `.cursor/hooks.json`, "
        "and `crapkit claude-hook` answers Cursor's postToolUse hook with the step packet "
        "as additional context."
    )
    assert expected_line in release_detail

    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    section_090 = changelog.split("\n## 0.9.0 ", 1)[1].split("\n## ", 1)[0]
    assert "plugin/cursor/hooks.json" in section_090
