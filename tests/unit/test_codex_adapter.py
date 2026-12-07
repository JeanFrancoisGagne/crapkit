"""Codex host adapter (`crapkit codex-hook`) interface, golden, import, and seam tests.

Covers every acceptance criterion of the Codex host adapter:
- Translate goldens under `tests/goldens/hosts/codex/` for `apply_patch` edit,
  `apply_patch` add, shell heredoc (`Bash`), ignored tool, and malformed payload.
- Byte-for-byte parity between `hookSpecificOutput.additionalContext` and
  `step.render_text` of the matching golden under `tests/goldens/step/`.
- Strict Codex `PostToolUseCommandOutputWire` shape: only `hookSpecificOutput`
  at top level (`deny_unknown_fields` in Codex).
- Shared `apply_patch` reader with `claude_hook` (one copy, identical file list).
- No-git / no-lizard seam gate for a `Bash` call with no `crapkit.toml` at or
  above `cwd`.
- `python -X importtime` proves `crapkit.step` is not imported at module load.
- `crapkit codex-hook --help` phrase check under the colour/COLUMNS fixture.
- Catch-all exit 0 silence, Move to patches, unmeasured extensions, and shell
  shim launch (`crapkit codex-hook`).
"""
from __future__ import annotations

import ast
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import crapkit
from crapkit import invocation, step
from crapkit.cli import claude_hook, main

ROOT = Path(__file__).resolve().parents[2]
CODEX_GOLDENS = ROOT / "tests" / "goldens" / "hosts" / "codex"
STEP_GOLDENS = ROOT / "tests" / "goldens" / "step"
PY = sys.executable

CLEAN_PY = "def grade(n):\n    if n > 1:\n        return n + 1\n    return n\n"
_PY_BRANCHES = "".join(f"    if n == {i}:\n        n += {i}\n" for i in range(1, 8))
BREACH_PY = f"def sprawl(n):\n{_PY_BRANCHES}    return n\n"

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


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True,
                         text=True, encoding="utf-8")
    return res.stdout


def _write(repo: Path, rel: str, text: str) -> Path:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def _commit(repo: Path, msg: str = "base") -> None:
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", msg)


def _init_repo(repo: Path, toml: str = PY_TOML) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "core.autocrlf", "false")
    if toml:
        _write(repo, "crapkit.toml", toml)
        _write(repo, ".gitignore", ".crapkit/\n")
    return repo


def _child_env() -> dict[str, str]:
    env = dict(os.environ)
    src = str(Path(crapkit.__file__).resolve().parent.parent)
    env["PYTHONPATH"] = os.pathsep.join(p for p in (src, env.get("PYTHONPATH", "")) if p)
    return env


def _run_codex_hook(monkeypatch, capsys, raw_stdin: str) -> tuple[int, str, str]:
    monkeypatch.setattr("sys.stdin", io.StringIO(raw_stdin))
    code = main(["codex-hook"])
    out = capsys.readouterr()
    return code, out.out, out.err


def _golden_input(name: str, repo: Path) -> str:
    raw = (CODEX_GOLDENS / name).read_text(encoding="utf-8")
    if name.endswith(".json"):
        doc = json.loads(raw)
        doc["cwd"] = str(repo)
        return json.dumps(doc)
    return raw


def _assert_codex_packet(stdout: str, expected_text: str) -> None:
    parsed = json.loads(stdout)
    # Codex PostToolUseCommandOutputWire carries #[serde(deny_unknown_fields)],
    # so only hookSpecificOutput may appear at the top level.
    assert set(parsed) == {"hookSpecificOutput"}
    assert parsed["hookSpecificOutput"] == {
        "hookEventName": "PostToolUse",
        "additionalContext": expected_text,
    }


# --- Translate goldens under tests/goldens/hosts/codex/ -----------------------


def test_golden_apply_patch_edit_matches_step_golden_byte_for_byte(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(invocation, "_self", lambda: "crapkit")
    repo = _init_repo(tmp_path / "repo", PY_TOML)
    _write(repo, "calc/grade.py", CLEAN_PY)
    _commit(repo)
    _write(repo, "calc/grade.py", BREACH_PY)

    code, out, err = _run_codex_hook(monkeypatch, capsys, _golden_input("01_apply_patch_edit.json", repo))
    expected = (STEP_GOLDENS / "10_scoped_breach.txt").read_text(encoding="utf-8")

    assert (code, err) == (0, "")
    _assert_codex_packet(out, expected)


def test_golden_apply_patch_add_matches_step_golden_byte_for_byte(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(invocation, "_self", lambda: "crapkit")
    repo = _init_repo(tmp_path / "repo", PY_TOML)
    _write(repo, "calc/grade.py", CLEAN_PY)
    _commit(repo)
    _write(repo, "calc/new.py", BREACH_PY)

    code, out, err = _run_codex_hook(monkeypatch, capsys, _golden_input("02_apply_patch_add.json", repo))
    expected = (STEP_GOLDENS / "13_untracked_breach.txt").read_text(encoding="utf-8")

    assert (code, err) == (0, "")
    _assert_codex_packet(out, expected)


def test_golden_shell_heredoc_matches_step_golden_byte_for_byte(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(invocation, "_self", lambda: "crapkit")
    repo = _init_repo(tmp_path / "repo", TS_TOML)
    _write(repo, "src/ok.ts", "export function ok(): number { return 1; }\n")
    _commit(repo)
    _write(repo, "src/a.ts", TS_CCN7)

    code, out, err = _run_codex_hook(monkeypatch, capsys, _golden_input("03_shell_heredoc.json", repo))
    expected = (STEP_GOLDENS / "34_walk_config_at_cwd.txt").read_text(encoding="utf-8")

    assert (code, err) == (0, "")
    _assert_codex_packet(out, expected)


@pytest.mark.parametrize("golden_name", ["04_ignored_tool.json", "05_malformed_payload.txt"])
def test_golden_ignored_tool_and_malformed_payload_exit_0_silent(tmp_path, monkeypatch, capsys, golden_name):
    repo = _init_repo(tmp_path / "repo", PY_TOML)
    _write(repo, "calc/grade.py", CLEAN_PY)
    _commit(repo)
    _write(repo, "calc/grade.py", BREACH_PY)

    code, out, err = _run_codex_hook(monkeypatch, capsys, _golden_input(golden_name, repo))

    assert (code, out, err) == (0, "", "")


def test_apply_patch_move_to_and_unmeasured_and_edge_payloads(tmp_path, monkeypatch, capsys):
    repo = _init_repo(tmp_path / "repo", PY_TOML)
    _write(repo, "calc/grade.py", CLEAN_PY)
    _commit(repo)
    _write(repo, "calc/moved.py", BREACH_PY)
    _write(repo, "README.md", "# notes\n")

    move_payload = {
        "session_id": "codex-move",
        "cwd": str(repo),
        "hook_event_name": "PostToolUse",
        "tool_name": "apply_patch",
        "tool_input": {"command": "*** Begin Patch\n*** Update File: calc/grade.py\n*** Move to: calc/moved.py\n*** End Patch\n"},
    }
    code, out, err = _run_codex_hook(monkeypatch, capsys, json.dumps(move_payload))
    assert (code, err) == (0, "")
    ctx = json.loads(out)["hookSpecificOutput"]["additionalContext"]
    assert "calc/moved.py" in ctx and "ccn 8" in ctx

    unmeasured = {
        "session_id": "codex-md",
        "cwd": str(repo),
        "hook_event_name": "PostToolUse",
        "tool_name": "apply_patch",
        "tool_input": {"command": "*** Begin Patch\n*** Update File: README.md\n*** End Patch\n"},
    }
    assert _run_codex_hook(monkeypatch, capsys, json.dumps(unmeasured)) == (0, "", "")

    for silent in (
        "[]",
        json.dumps({"hook_event_name": "PreToolUse", "tool_name": "apply_patch", "tool_input": {"command": ""}}),
        json.dumps({"hook_event_name": "PostToolUse", "tool_name": "apply_patch", "tool_input": "not-a-dict"}),
        json.dumps({"hook_event_name": "PostToolUse", "tool_name": "apply_patch", "tool_input": {"command": 123}}),
        json.dumps({"hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_input": {"command": 123}}),
    ):
        assert _run_codex_hook(monkeypatch, capsys, silent) == (0, "", "")


def test_codex_hook_catch_all_returns_0_on_unexpected_exception(monkeypatch, capsys):
    from crapkit.cli import codex_hook

    monkeypatch.setattr(codex_hook, "_advise", lambda stream: (_ for _ in ()).throw(RuntimeError("boom")))
    code = main(["codex-hook"])
    out = capsys.readouterr()

    assert (code, out.out, out.err) == (0, "", "")


# --- Shared apply_patch reader (one copy, imported from claude_hook) ----------


def test_one_patch_body_names_the_same_files_in_codex_hook_and_claude_hook():
    from crapkit.cli import codex_hook

    patch = (
        "*** Begin Patch\n"
        "*** Update File: calc/grade.py\n"
        "@@\n-return 1\n+return 2\n"
        "*** Add File: calc/new.py\n"
        "+def f(): return 1\n"
        "*** Update File: calc/old.py\n"
        "*** Move to: calc/moved.py\n"
        "*** Delete File: calc/gone.py\n"
        "*** End Patch\n"
    )
    codex_files = codex_hook._apply_patch_files({
        "hook_event_name": "PostToolUse",
        "tool_name": "apply_patch",
        "tool_input": {"command": patch},
    })
    vscode_files = claude_hook._edited_files({
        "hook_event_name": "PostToolUse",
        "tool_name": "apply_patch",
        "tool_input": {"input": patch},
    })

    assert codex_files == vscode_files == ["calc/grade.py", "calc/new.py", "calc/old.py", "calc/moved.py"]
    # Verify codex_hook imports _PATCHED from claude_hook rather than duplicating the regex.
    tree = ast.parse(Path(codex_hook.__file__).read_text(encoding="utf-8"))
    regex_compiles = [node for node in ast.walk(tree)
                      if isinstance(node, ast.Attribute) and node.attr == "compile"]
    assert regex_compiles == [], "codex_hook.py must reuse claude_hook._PATCHED, not compile its own"


# --- Seam test: Bash with no crapkit.toml starts zero git & imports no lizard -


def test_codex_bash_without_config_starts_no_git_and_imports_no_lizard(tmp_path):
    """Protocol-2-step-07's seam test through the Codex adapter."""
    _write(tmp_path, "crapkit.toml", TS_TOML)
    repo = _init_repo(tmp_path / "unmeasured", toml="")
    _write(repo, "src/a.ts", TS_CCN7)
    _commit(repo)
    _write(repo, "src/a.ts", TS_CCN7 + "\n// dirty\n")
    payload = _golden_input("03_shell_heredoc.json", repo)

    script = (
        "import io, json, subprocess, sys\n"
        "from contextlib import redirect_stdout, redirect_stderr\n"
        "spawns = []\n"
        "orig_popen, orig_run = subprocess.Popen, subprocess.run\n"
        "def rec_popen(*a, **kw):\n"
        "    spawns.append(a[0])\n"
        "    return orig_popen(*a, **kw)\n"
        "def rec_run(*a, **kw):\n"
        "    spawns.append(a[0])\n"
        "    return orig_run(*a, **kw)\n"
        "subprocess.Popen, subprocess.run = rec_popen, rec_run\n"
        f"sys.stdin = io.StringIO({payload!r})\n"
        "from crapkit.cli import main\n"
        "out, err = io.StringIO(), io.StringIO()\n"
        "with redirect_stdout(out), redirect_stderr(err):\n"
        "    code = main(['codex-hook'])\n"
        "print(json.dumps({'code': code, 'stdout': out.getvalue(), 'stderr': err.getvalue(),\n"
        "                  'spawns': len(spawns), 'lizard': 'lizard' in sys.modules,\n"
        "                  'gitio': 'crapkit.gitio' in sys.modules,\n"
        "                  'analyze': 'crapkit.analyze' in sys.modules}))\n"
    )
    done = subprocess.run([PY, "-c", script], cwd=tmp_path, capture_output=True, text=True,
                          encoding="utf-8", env=_child_env(), check=True)
    probed = json.loads(done.stdout.splitlines()[-1])

    assert probed == {
        "code": 0, "stdout": "", "stderr": "",
        "spawns": 0, "lizard": False, "gitio": False, "analyze": False,
    }


# --- Import hygiene: python -X importtime shows no crapkit.step at load -------


def test_importtime_shows_no_crapkit_step_at_module_load(tmp_path):
    done = subprocess.run([PY, "-X", "importtime", "-c", "import crapkit.cli.codex_hook"],
                          cwd=tmp_path, capture_output=True, text=True, encoding="utf-8",
                          env=_child_env(), check=True)
    imported = [line.rsplit("|", 1)[-1].strip() for line in done.stderr.splitlines() if "|" in line]

    for forbidden in ("crapkit.step", "crapkit.gate", "crapkit.analyze", "crapkit.gitio", "lizard"):
        assert forbidden not in imported, f"{forbidden} was imported at module load"


# --- --help phrase test under the colour/COLUMNS=80 fixture -------------------


def test_codex_hook_help_says_it_reads_one_codex_payload_and_is_not_run_by_hand(capsys):
    with pytest.raises(SystemExit) as exited:
        main(["codex-hook", "--help"])
    text = " ".join(capsys.readouterr().out.split())

    assert exited.value.code == 0
    assert "Codex" in text and "stdin" in text
    assert "not run by hand" in text


# --- Shell command launch via shim dir (PATHEXT on Windows, executable on POSIX)


def test_shell_command_string_starts_through_shim_dir_and_answers(tmp_path):
    """The Codex manifest runs `crapkit codex-hook` through a shell. A shim dir
    holding only the platform launcher (`crapkit.cmd` / `crapkit`) resolves it
    via PATH/PATHEXT and returns the step packet JSON on exit 0."""
    repo = _init_repo(tmp_path / "repo", PY_TOML)
    _write(repo, "calc/grade.py", CLEAN_PY)
    _commit(repo)
    _write(repo, "calc/grade.py", BREACH_PY)

    shim_dir = tmp_path / "shim-bin"
    shim_dir.mkdir()
    src = str(Path(crapkit.__file__).resolve().parent.parent)
    if os.name == "nt":
        (shim_dir / "crapkit.cmd").write_text(
            f'@set "PYTHONPATH={src}"\r\n@"{PY}" -m crapkit %*\r\n', encoding="utf-8"
        )
        cmd = ["cmd.exe", "/C", "crapkit codex-hook"]
    else:
        shim = shim_dir / "crapkit"
        shim.write_text(f'#!/bin/sh\nPYTHONPATH="{src}" exec "{PY}" -m crapkit "$@"\n', encoding="utf-8")
        shim.chmod(0o755)
        cmd = ["/bin/sh", "-c", "crapkit codex-hook"]

    env = dict(os.environ)
    env["PATH"] = os.pathsep.join([str(shim_dir), env.get("PATH", "")])
    done = subprocess.run(cmd, cwd=repo, input=_golden_input("01_apply_patch_edit.json", repo),
                          capture_output=True, text=True, encoding="utf-8", env=env)

    assert (done.returncode, done.stderr) == (0, "")
    ctx = json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"]
    assert "crapkit advisory: 1 function(s) over ceiling 6 in calc/grade.py" in ctx
    assert "ccn 8" in ctx
