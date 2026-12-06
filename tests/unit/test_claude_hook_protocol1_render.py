"""Protocol-1 renderer, step delegation call spy, exception silence, and import hygiene.

Pins the protocol-2-step-03b seam: `_advise` translates host payloads into a
`StepEvent`, calls `step.run`, updates session memory, and renders the returned
`StepResult` through `_render_protocol_1` into the exact protocol-1 text.
"""
from __future__ import annotations

import argparse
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
from crapkit.step import StepFile, StepFunction, StepResult, StepRoot
import claude_hook_repo as repo_kit

ROOT = Path(__file__).resolve().parents[2]
STEP_GOLDENS = ROOT / "tests" / "goldens" / "step"
HOOK_GOLDENS = ROOT / "tests" / "goldens" / "claude_hook"

CLOSING = ("the commit gate enforces this; decompose it, or sign it as new debt with "
           "crapkit ratchet seed --reason TEXT, which the pull request shows its reviewer")

# Every ladder function recorded in protocol-2-step-03a's premise check;
# protocol-2-step-03c deletes them once `_advise` no longer reaches any of them.
LADDER_FUNCTIONS = (
    "_judge_paths",
    "_judge_path",
    "_advise_command",
    "_repo_root",
    "_sequencing",
    "_judge",
    "_read",
    "_refused_name",
    "_claimed_lines",
    "_check_advisory",
    "_config",
    "_scoped",
    "_diff_proc",
    "_records",
    "_changed",
    "_without_diff",
    "_git_said",
    "_empty_diff",
    "_answer",
    "_base_ccn",
    "_scope_name",
    "_change",
    "_worded",
    "_records_of",
    "_unread_advisory",
    "_unjudged_lines",
    "_marks_for",
    "_file_lines",
    "_carries",
    "_names",
    "_proved_entries",
    "_advisory_lines",
    "_over_lines",
    "_with_ambiguity",
    "_past_mark_lines",
    "_rise_lines",
    "_ccn_rise",
    "_marked_lines",
)


@pytest.fixture(autouse=True)
def console_script(monkeypatch):
    """Pin the console-script spelling so off-PATH runs match the golden closing line."""
    monkeypatch.setattr(invocation, "_runs_here", lambda found: True)


def _step_result_from_doc(doc: dict) -> StepResult:
    """Rebuild a typed `StepResult` from one step golden's `expect` mapping."""
    roots = tuple(
        StepRoot(
            root=root["root"],
            files=tuple(
                StepFile(
                    path=item["path"],
                    scope=item["scope"],
                    ceiling=item["ceiling"],
                    state=item["state"],
                    reason=item["reason"],
                )
                for item in root["files"]
            ),
            functions=tuple(
                StepFunction(
                    path=fn["path"],
                    line=fn["line"],
                    handle=fn["handle"],
                    ccn=fn["ccn"],
                    finding=fn["finding"],
                    mark=fn["mark"],
                    base_ccn=fn["base_ccn"],
                    carried_from=fn["carried_from"],
                    mark_ambiguity=fn["mark_ambiguity"],
                )
                for fn in root["functions"]
            ),
        )
        for root in doc["roots"]
    )
    return StepResult(event=doc["event"], session=doc["session"], outcome=doc["outcome"], roots=roots)


def _paired_goldens() -> list:
    cases = []
    for path in sorted(STEP_GOLDENS.glob("*.json")):
        doc = json.loads(path.read_text(encoding="utf-8"))
        if "claude_hook_golden" in doc:
            cases.append(pytest.param(doc, id=doc["case"]))
    assert cases, f"no paired step goldens under {STEP_GOLDENS}"
    return cases


PAIRED_GOLDENS = _paired_goldens()


# --- render table against every step golden -----------------------------------


@pytest.mark.parametrize("step_golden", PAIRED_GOLDENS)
def test_protocol_1_renderer_matches_every_paired_golden_stderr(step_golden: dict):
    """For every step golden paired with a protocol-1 golden, the protocol-1
    renderer's lines equal the stderr of that protocol-1 golden."""
    p1 = json.loads((HOOK_GOLDENS / step_golden["claude_hook_golden"]).read_text(encoding="utf-8"))
    result = _step_result_from_doc(step_golden["expect"])

    rendered = claude_hook._render_protocol_1(result)

    expected = p1["expect"]["stderr"]
    if step_golden["case"] == "twin_ambiguity":
        # `analyze.py` writes the twin-key note straight to stderr during analysis,
        # ahead of the renderer's advisory block.
        assert expected[0].startswith("crapkit: calc/grade.py defines ")
        assert rendered == expected[1:]
    else:
        assert rendered == expected


def test_protocol_1_renderer_handles_step_only_git_failure_and_unread_goldens():
    """The two step-only goldens (git failure and reader unread) render to
    protocol 1's exact unjudged and unread blocks."""
    git_doc = json.loads((STEP_GOLDENS / "32_git_failure.json").read_text(encoding="utf-8"))
    git_lines = claude_hook._render_protocol_1(_step_result_from_doc(git_doc["expect"]))
    assert git_lines == [
        "crapkit advisory: git could not report what changed in calc/grade.py, "
        "so no function in it was judged (the edit landed; nothing was blocked)",
        "  git diff HEAD -- calc/grade.py: fatal: .git/index: index file smaller than expected",
        claude_hook._GIT_NEXT,
    ]

    unread_doc = json.loads((STEP_GOLDENS / "33_unread_file.json").read_text(encoding="utf-8"))
    unread_reason = unread_doc["expect"]["roots"][0]["files"][0]["reason"]
    unread_lines = claude_hook._render_protocol_1(_step_result_from_doc(unread_doc["expect"]))
    assert unread_lines == [
        "crapkit advisory: src/app.ts could not be read, so no function in it was judged "
        "(the edit landed; nothing was blocked)",
        f"  UNREAD  src/app.ts: {unread_reason}",
        "the commit gate refuses this file once staged; change what the reason names so "
        "a reader can parse the file, or list it under [exclude] globs in crapkit.toml "
        "to leave it ungated",
    ]


def test_protocol_1_renderer_uses_step_head_line(monkeypatch):
    """The unmarked head line comes from `step.head_line`, not a second literal."""
    monkeypatch.setattr(step, "head_line", lambda count, ceiling: f"HEAD({count},{ceiling})")
    result = StepResult(
        event="end",
        session=None,
        outcome="advice",
        roots=(
            StepRoot(
                root="/repo",
                files=(StepFile("calc/grade.py", "calc", 6, "judged"),),
                functions=(StepFunction("calc/grade.py", 1, "sprawl( n )", 8, "over_ceiling"),),
            ),
        ),
    )

    lines = claude_hook._render_protocol_1(result)

    assert lines[0] == "HEAD(1,6) in calc/grade.py (the edit landed; nothing was blocked)"


def test_protocol_1_renderer_edge_cases():
    """Missing git is silent; ls-files failure renders unjudged; multi-block file
    renders over_ceiling (without #2), marked_rise (with #2), unproven_rise
    (with new -> ccn and carried_from), and drops carried and skipped rows."""
    no_git = StepResult(
        event="end",
        session=None,
        outcome="unjudged",
        roots=(
            StepRoot(
                root="/repo",
                files=(StepFile("calc/grade.py", "calc", 6, "unread",
                                "git diff HEAD -- calc/grade.py: git executable not found"),),
            ),
        ),
    )
    assert claude_hook._render_protocol_1(no_git) == []

    ls_fail = StepResult(
        event="end",
        session=None,
        outcome="unjudged",
        roots=(
            StepRoot(
                root="/repo",
                files=(StepFile("calc/grade.py", "calc", 6, "unread",
                                "git ls-files -- calc/grade.py: fatal: index corrupt"),),
            ),
        ),
    )
    assert claude_hook._render_protocol_1(ls_fail) == [
        "crapkit advisory: git could not report what changed in calc/grade.py, "
        "so no function in it was judged (the edit landed; nothing was blocked)",
        "  git ls-files -- calc/grade.py: fatal: index corrupt",
        claude_hook._GIT_NEXT,
    ]

    mixed = StepResult(
        event="end",
        session="s",
        outcome="advice",
        roots=(
            StepRoot(
                root="/repo",
                files=(
                    StepFile("docs/readme.md", None, None, "skipped", "unscoped"),
                    StepFile("calc/grade.py", "calc", 6, "judged"),
                ),
                functions=(
                    StepFunction("calc/grade.py", 20, "dup( n )#2", 9, "over_ceiling"),
                    StepFunction("calc/grade.py", 1, "past( n )#2", 8, "marked_rise", mark=7.0),
                    StepFunction("calc/grade.py", 40, "warn( n )", 8, "unproven_rise",
                                 mark=40.0, base_ccn=None, carried_from="warn( m )"),
                    StepFunction("calc/grade.py", 60, "kept( n )", 7, "carried",
                                 mark=7.0, carried_from="kept( m )"),
                ),
            ),
        ),
    )
    assert claude_hook._render_protocol_1(mixed) == [
        "crapkit advisory: 1 function(s) over ceiling 6 in calc/grade.py (the edit landed; nothing was blocked)",
        "  ccn 9  calc/grade.py:20  dup( n )",
        CLOSING,
        "crapkit advisory: 1 marked function(s) rose past their ratchet mark in calc/grade.py "
        "(the edit landed; nothing was blocked)",
        "  ccn 8  calc/grade.py:1  past( n )#2  mark 7.0000",
        "the commit gate refuses a ccn past its mark, and a mark only falls: bring the ccn back to its "
        "mark or under it",
        "crapkit advisory: 1 marked function(s) rose in ccn and may pass their ratchet mark in calc/grade.py "
        "(the edit landed; nothing was blocked)",
        "  ccn new -> 8  calc/grade.py:40  warn( n )  mark 40.0000 (carried from warn( m ))",
        "`crapkit verify` judges the mark with coverage: add tests that run the new branches, or decompose",
    ]


# --- call spy: _advise reaches step.run and no ladder function ----------------


def _poison_ladder(monkeypatch) -> None:
    for name in LADDER_FUNCTIONS:
        assert hasattr(claude_hook, name), f"ladder function {name} missing before 03c"
        monkeypatch.setattr(
            claude_hook,
            name,
            lambda *args, _name=name, **kwargs: pytest.fail(f"_advise reached ladder function {_name}"),
        )


def test_advise_reaches_step_run_and_no_ladder_function(tmp_path, monkeypatch, capsys):
    """Edit, Bash, Copilot CLI, Cursor and VS Code payloads all flow through
    `step.run` and touch none of the legacy ladder functions."""
    _poison_ladder(monkeypatch)
    real_run = step.run
    seen: list[step.StepEvent] = []

    def spy_run(event: step.StepEvent) -> step.StepResult:
        seen.append(event)
        return real_run(event)

    monkeypatch.setattr(step, "run", spy_run)

    repo = repo_kit.measured(tmp_path)
    edited = repo_kit.write(repo, "calc/grade.py", repo_kit.CLEAN + "\n\n" + repo_kit.BREACH)
    args = argparse.Namespace(protocol="1")

    payloads = [
        ("claude-edit", repo_kit.edit_event(edited, session=None), 2),
        ("bash", repo_kit.bash_event(repo, session=None), 2),
        ("copilot", {"hook_event_name": "PostToolUse", "cwd": str(repo), "tool_name": "Edit",
                     "tool_input": {"path": str(edited)}, "tool_result": {"result_type": "success"}}, 0),
        ("cursor", {"hook_event_name": "postToolUse", "cwd": str(repo), "tool_name": "Write",
                    "tool_input": {"file_path": str(edited)}}, 0),
        ("vscode", {"hook_event_name": "PostToolUse", "cwd": str(repo),
                    "tool_name": "replace_string_in_file",
                    "tool_input": {"filePath": str(edited)}}, 0),
    ]

    for label, payload, expected_code in payloads:
        before = len(seen)
        code = claude_hook._advise(args, io.StringIO(json.dumps(payload)))
        out, err = capsys.readouterr()
        assert code == expected_code, (label, out, err)
        assert len(seen) == before + 1, f"{label} did not call step.run"
        assert "crapkit advisory: 1 function(s) over ceiling 6" in (err if code == 2 else out), label


# --- exception inside step.run exits 0 in silence -----------------------------


def test_exception_inside_step_run_exits_zero_in_silence(tmp_path, monkeypatch, capsys):
    """Any exception raised inside `step.run` exits 0 in silence, as the
    protocol-1 contract promises."""
    repo = repo_kit.measured(tmp_path)
    edited = repo_kit.write(repo, "calc/grade.py", repo_kit.BREACH)
    monkeypatch.setattr(step, "run", lambda event: (_ for _ in ()).throw(RuntimeError("step boom")))

    for payload in (repo_kit.edit_event(edited), repo_kit.bash_event(repo)):
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
        code = main(["claude-hook", "--protocol", "1"])
        assert (code, *capsys.readouterr()) == (0, "", "")


# --- import hygiene: module load does not import crapkit.step -----------------


def test_importing_claude_hook_does_not_import_step(tmp_path):
    """`python -X importtime` proves `crapkit.step` is imported lazily inside
    `_advise`, never at module load."""
    env = dict(os.environ)
    src = str(Path(crapkit.__file__).resolve().parent.parent)
    env["PYTHONPATH"] = os.pathsep.join(p for p in (src, env.get("PYTHONPATH", "")) if p)
    done = subprocess.run(
        [sys.executable, "-X", "importtime", "-c", "import crapkit.cli.claude_hook"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
        env=env,
    )
    imported = {line.rsplit("|", 1)[-1].strip() for line in done.stderr.splitlines() if "|" in line}

    assert done.returncode == 0, done.stderr
    assert "crapkit.cli.claude_hook" in imported, done.stderr
    assert "crapkit.step" not in imported, done.stderr


def test_remember_file_ignores_oserror(tmp_path):
    """Unreadable paths record nothing in session memory."""
    recorded: list[tuple[Path, bytes]] = []

    class _Recorder:
        def remember(self, path: Path, raw: bytes) -> None:
            recorded.append((path, raw))

    claude_hook._remember_file(tmp_path / "gone.py", _Recorder())
    assert recorded == []

