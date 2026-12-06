"""The advisory hook's ladder, rung by rung.

The goldens in tests/e2e drive the whole subcommand through a real spawn; these
pin the individual decisions, including the ones a golden can only observe as
silence. Every rung that fails to advance exits 0 and says nothing, so without
these a broken rung and a working one look identical from outside.
"""
import argparse
import io
import itertools
import json
import os
import time
from pathlib import Path

import pytest

from crapkit import gitio, invocation
from crapkit.cli.parser import build_parser
from crapkit.cli import main
from crapkit.cli import claude_hook
from crapkit.cli.claude_hook import (_advise, _advisory_lines, _command_event,
                                     _edited_files, _edited_path, _fresh, _fresh_python,
                                     _judgeable, _marks_for, _measured, _repo_root,
                                     _sequencing, cmd_claude_hook)
from crapkit.merge import FunctionRecord
import claude_hook_repo as repo_kit
from name_bytes import NOT_UTF8_NAMES

EVENT = {"hook_event_name": "PostToolUse", "tool_name": "Edit",
         "tool_input": {"file_path": "/repo/calc/grade.py"}}

CLOSING = ("the commit gate enforces this; decompose it, or sign it as new debt with "
           "crapkit ratchet seed --reason TEXT, which the pull request shows its reviewer")


@pytest.fixture(autouse=True)
def console_script(monkeypatch):
    """Pin the console-script spelling so off-PATH runs match the expected lines."""
    monkeypatch.setattr(invocation, "_runs_here", lambda found: True)


def record(name: str, ccn: int, start: int = 1, end: int = 16) -> FunctionRecord:
    return FunctionRecord("calc/grade.py", name, start, end, ccn, ccn, ccn, 9, 1, 1)


# --- rung 1: the payload -----------------------------------------------------

def test_a_post_tool_use_edit_names_the_file_it_touched():
    assert _edited_files(EVENT) == ["/repo/calc/grade.py"]


@pytest.mark.parametrize("payload", [
    {},
    {"hook_event_name": "PreToolUse", "tool_input": {"file_path": "/repo/a.py"}},
    {"hook_event_name": "Stop", "tool_input": {"file_path": "/repo/a.py"}},
    {"hook_event_name": "PostToolUse", "tool_input": {"notebook_path": "/repo/a.ipynb"}},
    {"hook_event_name": "PostToolUse", "tool_input": None},
    {"hook_event_name": "PostToolUse"},
    {"hook_event_name": "PostToolUse", "tool_input": {"file_path": 17}},
    {"hook_event_name": "preToolUse", "tool_input": {"file_path": "/repo/a.py"}},
])
def test_an_event_protocol_one_does_not_judge_names_no_file(payload: dict):
    assert _edited_files(payload) == []


# --- rung 1, as the other harnesses that run the plugin's hook send it ---------
#
# The plugin's one handler also runs under GitHub Copilot CLI, Cursor (which
# imports Claude Code plugins) and VS Code. Each names the edited file in its
# own vocabulary, captured from the harness at the version named.

# Copilot CLI 1.0.88: Claude's tool names, its own argument names.
COPILOT_EDIT = {"hook_event_name": "PostToolUse", "session_id": "s", "timestamp": "t",
                "cwd": "/repo", "tool_name": "Edit",
                "tool_input": {"path": "/repo/calc/grade.py", "old_str": "a", "new_str": "b"},
                "tool_result": {"result_type": "success"}}
# Cursor 2026.09.23: the event name in camelCase, Edit and Write both as Write.
CURSOR_WRITE = {"hook_event_name": "postToolUse", "conversation_id": "c", "cwd": "/repo",
                "tool_name": "Write",
                "tool_input": {"file_path": "/repo/calc/grade.py", "content": "b"}}
# VS Code 1.139.0: its own tool names, `filePath`, every tool call whatever the matcher.
VSCODE_REPLACE = {"hook_event_name": "PostToolUse", "session_id": "s", "timestamp": "t",
                  "tool_name": "replace_string_in_file",
                  "tool_input": {"filePath": "/repo/calc/grade.py", "oldString": "a",
                                 "newString": "b"}}
PATCH = ("*** Begin Patch\n*** Update File: /repo/calc/grade.py\n@@\n-a\n+b\n"
         "*** Add File: /repo/calc/new.py\n+x = 1\n*** Delete File: /repo/calc/old.py\n"
         "*** Update File: /repo/calc/moved.py\n*** Move to: /repo/calc/renamed.py\n"
         "*** End Patch\n")


@pytest.mark.parametrize("payload", [COPILOT_EDIT, CURSOR_WRITE, VSCODE_REPLACE],
                         ids=["copilot-path", "cursor-postToolUse", "vscode-filePath"])
def test_every_harness_names_the_edited_file_where_the_hook_finds_it(payload):
    """Copilot's `path` and Cursor's camelCase event each read as no event at
    all, so the hook exited 0 on every edit a Copilot or Cursor agent made."""
    assert _edited_files(payload) == ["/repo/calc/grade.py"]


def test_a_vscode_multi_replace_names_each_file_once():
    replacements = [{"filePath": "/repo/calc/grade.py"}, {"filePath": "/repo/calc/grade.py"},
                    {"filePath": "/repo/calc/other.py"}, "not an object"]
    payload = dict(VSCODE_REPLACE, tool_name="multi_replace_string_in_file",
                   tool_input={"explanation": "e", "replacements": replacements})

    assert _edited_files(payload) == ["/repo/calc/grade.py", "/repo/calc/other.py"]


def test_a_vscode_apply_patch_names_every_file_it_leaves_written():
    """A deleted file has nothing left to judge. A moved one names both paths;
    the old one is gone from disk by then and `_measured` drops it."""
    payload = dict(VSCODE_REPLACE, tool_name="apply_patch",
                   tool_input={"input": PATCH, "explanation": "e"})

    assert _edited_files(payload) == ["/repo/calc/grade.py", "/repo/calc/new.py",
                                      "/repo/calc/moved.py", "/repo/calc/renamed.py"]


@pytest.mark.parametrize("tool,tool_input", [
    ("read_file", {"filePath": "{FILE}", "startLine": 1, "endLine": 9}),
    ("list_dir", {"path": "{DIR}"}),
    ("run_in_terminal", {"command": "pytest", "explanation": "e", "isBackground": False}),
    ("apply_patch", {"input": 17}),
    ("multi_replace_string_in_file", {"replacements": "none"}),
])
def test_a_vscode_tool_that_writes_nothing_is_never_judged(tool, tool_input, tmp_path):
    """VS Code runs the plugin's hook on every tool call and ignores its
    `Edit|Write` matcher, so the hook applies it: a read, a listing or a terminal
    command beside a breaching file is neither an edit nor the `Bash` event the
    fallback answers."""
    edited = _breaching_repo(tmp_path)
    pointed = {key: str(value).replace("{FILE}", str(edited)).replace("{DIR}", str(edited.parent))
               if isinstance(value, str) else value for key, value in tool_input.items()}
    payload = dict(VSCODE_REPLACE, tool_name=tool, cwd=str(tmp_path), tool_input=pointed)

    assert (claude_hook._advisory(payload), _command_event(payload)) == ([], False)


def test_the_same_file_under_a_vscode_write_is_judged(tmp_path):
    """Guards the case above: the breaching repo it reads does draw an advisory."""
    edited = _breaching_repo(tmp_path)
    payload = dict(VSCODE_REPLACE, cwd=str(tmp_path), tool_input={"filePath": str(edited)})

    assert claude_hook._advisory(payload)[0].startswith("crapkit advisory: 1 function(s)")


def test_a_file_of_a_type_crapkit_does_not_measure_is_never_judged(tmp_path):
    """The plugin's per-file-type `if` rules skipped these before the spawn;
    with one handler for every edit the hook screens them itself."""
    for name in ("grade.py", "notes.md", "data.json"):
        (tmp_path / name).write_text("x = 1\n", encoding="utf-8")
    edited = [str(tmp_path / name) for name in ("grade.py", "notes.md", "data.json")]

    assert _measured({}, edited) == [tmp_path / "grade.py"]


def _touched(path: Path) -> str:
    path.write_text("", encoding="utf-8")
    return str(path)


def test_every_type_the_language_map_names_is_judged(tmp_path):
    """The screen and the map are one table, so a language added to the map is
    advised on its first edit."""
    from crapkit.universe import LANGUAGE_EXTENSIONS

    extensions = list(itertools.chain.from_iterable(LANGUAGE_EXTENSIONS.values()))
    edited = [_touched(tmp_path / f"x{extension}") for extension in extensions]

    assert [path.suffix for path in _measured({}, edited)] == extensions


def test_an_edited_file_gone_from_disk_is_not_judged(tmp_path):
    """A patch that moved a file names its old path too; judging a path that
    no longer exists would raise and silence the files beside it."""
    assert _measured({}, [str(tmp_path / "gone.py")]) == []


def test_a_relative_file_path_is_read_against_the_events_own_cwd():
    """The only base the payload offers. ${CLAUDE_PROJECT_DIR} is not consulted
    anywhere in this module: it stays at the session root while cwd follows a
    worktree, which resolves a worktree edit to the mainline store."""
    assert _edited_path({"cwd": "/repo"}, "calc/grade.py") == Path("/repo/calc/grade.py")


def test_an_absolute_file_path_is_taken_as_given():
    assert _edited_path({"cwd": "/elsewhere"}, "/repo/calc/grade.py") == Path("/repo/calc/grade.py")


# --- rung 1b: the Bash fallback ----------------------------------------------
#
# A Bash PostToolUse carries `tool_input.command` and never `file_path`, so the
# single-file ladder has nothing to climb. The fallback judges the *.py files
# the working tree changed, scoped by mtime to the ones this command plausibly
# wrote, minus the ones whose bytes this session already judged, and capped so
# the hook's own timeout holds. test_claude_hook_session_memory.py drives the
# memory through real events.

BASH_EVENT = {"hook_event_name": "PostToolUse", "tool_name": "Bash", "cwd": "/repo",
              "tool_input": {"command": "python - <<'PY'\nPY"}}


def test_a_bash_post_tool_use_is_a_command_event():
    assert _command_event(BASH_EVENT) is True


@pytest.mark.parametrize("payload", [
    {},
    {"hook_event_name": "PreToolUse", "tool_input": {"command": "ls"}},
    {"hook_event_name": "Stop", "tool_input": {"command": "ls"}},
    {"hook_event_name": "PostToolUse", "tool_input": {"file_path": "/repo/a.py"}},
    {"hook_event_name": "PostToolUse", "tool_input": {"command": 17}},
    {"hook_event_name": "PostToolUse", "tool_input": None},
    {"hook_event_name": "PostToolUse"},
])
def test_an_event_carrying_no_command_string_takes_no_fallback(payload: dict):
    """NotebookEdit and friends stay out of the fallback the same shape-based way
    they stay out of the single-file path: no `command`, nothing to answer for."""
    assert _command_event(payload) is False


@pytest.mark.parametrize("status,rel,verdict", [
    (" M", "calc/grade.py", True),
    ("??", "calc/new.py", True),
    ("R ", "calc/moved.py", True),
    (" M", "notes.md", False),
    (" D", "calc/gone.py", False),
    ("D ", "calc/gone.py", False),
])
def test_only_a_python_file_still_on_disk_is_judgeable(status, rel, verdict):
    assert _judgeable(status, rel) is verdict


def test_a_just_written_file_is_fresh(tmp_path):
    path = tmp_path / "hot.py"
    path.write_text("def f():\n    pass\n", encoding="utf-8")

    assert _fresh(path, time.time() - 12) is True


def test_a_file_dirty_since_before_the_command_is_not_fresh(tmp_path, monkeypatch):
    """Two filters, in order. The window: an mtime older than 12 s reads as
    "this command did not write it", which keeps an `ls` after an edit quiet
    and is also the documented miss (bytes moved in under an old mtime are
    never judged here). The memory: a fresh file whose bytes this session
    already judged is not judged again. Only a fresh file with unjudged bytes
    is left to judge."""
    stale, heard, new = (tmp_path / name for name in ("stale.py", "heard.py", "new.py"))
    for path in (stale, heard, new):
        path.write_text("def f():\n    pass\n", encoding="utf-8")
    past = time.time() - 3600
    os.utime(stale, (past, past))
    monkeypatch.setattr(gitio, "status_entries",
                        lambda top: [("??", "stale.py"), ("??", "heard.py"), ("??", "new.py")])

    assert _fresh(stale, time.time() - 12) is False
    assert _fresh_python(tmp_path, _HeardOnly(heard)) == [new]


class _HeardOnly:
    """A session memory that judged one file's bytes and nothing else."""

    def __init__(self, heard: Path) -> None:
        self.heard = heard

    def judged(self, path: Path) -> bool:
        return path == self.heard


def test_a_path_status_names_but_disk_lacks_is_not_fresh(tmp_path):
    assert _fresh(tmp_path / "gone.py", time.time() - 12) is False


def test_a_command_run_outside_any_git_repo_is_silent(tmp_path):
    """No top to walk from means nothing to judge — the unmeasured-machine case
    the module's silence contract is built around."""
    payload = dict(BASH_EVENT, cwd=str(tmp_path))

    assert claude_hook._advise_command(payload, claude_hook._Memory(None)) == []


def test_a_cwd_that_is_not_a_directory_names_no_top(tmp_path):
    """The event's cwd can be gone by the time the async hook runs (a command
    that removed its own directory). Silence, not a spawn error."""
    assert claude_hook._worktree_top(tmp_path / "gone") is None


def test_a_non_command_event_takes_no_fallback_judgement():
    assert claude_hook._advise_command({"hook_event_name": "PostToolUse",
                                        "tool_input": {}}, claude_hook._Memory(None)) == []


@pytest.mark.parametrize("tool", ["Bash", "Shell"])
def test_the_shell_tool_under_each_name_a_harness_sends_is_a_command_event(tool):
    """Claude Code and Copilot CLI send Bash; Cursor maps a Bash matcher onto its Shell tool."""
    assert _command_event(dict(BASH_EVENT, tool_name=tool)) is True


def test_a_command_string_under_another_tool_takes_no_fallback():
    """Codex's apply_patch carries its patch in `command`, and VS Code's terminal
    tool reaches the hook whatever the matcher says. Neither asked for the
    working-tree scan the Bash half is registered for."""
    assert _command_event(dict(BASH_EVENT, tool_name="apply_patch")) is False


def test_the_fallback_caps_the_files_it_judges(monkeypatch, tmp_path):
    """PostToolUse waits this process out, so a huge dirty tree is a stall, not
    a license to judge everything."""
    records = [("??", f"f{i}.py") for i in range(40)]
    monkeypatch.setattr(gitio, "status_entries", lambda top: records)
    monkeypatch.setattr(claude_hook, "_fresh", lambda path, cutoff: True)

    assert len(_fresh_python(tmp_path, claude_hook._Memory(None))) == 25


# --- rungs 2 and 3: the root -------------------------------------------------

def test_the_root_is_the_first_directory_above_the_edit_holding_a_toml(tmp_path):
    (tmp_path / "crapkit.toml").write_text("", encoding="utf-8")
    (tmp_path / "calc").mkdir()

    assert _repo_root(tmp_path / "calc") == tmp_path


def test_a_git_directory_with_no_toml_stops_the_walk(tmp_path):
    """The repo is not measured. 12 of the 14 repos on the machine this was
    measured against, and every non-git directory besides."""
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    (tmp_path / "crapkit.toml").write_text("", encoding="utf-8")

    assert _repo_root(tmp_path / "repo") is None


def test_a_git_file_stops_the_walk_the_same_way(tmp_path):
    """A linked worktree carries `.git` as a file. Walking past it would lend the
    worktree its parent checkout's config and its parent's store, with the edited
    file untracked from that root."""
    (tmp_path / "crapkit.toml").write_text("", encoding="utf-8")
    (tmp_path / "wt").mkdir()
    (tmp_path / "wt" / ".git").write_text("gitdir: /elsewhere\n", encoding="utf-8")

    assert _repo_root(tmp_path / "wt") is None


def test_a_toml_beside_a_git_entry_still_wins(tmp_path):
    """Every measured repo is this shape: the toml and `.git` sit in one
    directory, and the toml is tested first."""
    (tmp_path / ".git").mkdir()
    (tmp_path / "crapkit.toml").write_text("", encoding="utf-8")

    assert _repo_root(tmp_path) == tmp_path


def test_a_path_under_no_repo_at_all_resolves_to_nothing(tmp_path):
    (tmp_path / "loose").mkdir()

    assert _repo_root(tmp_path / "loose") is None


# --- rung 4: the sequencing guard -------------------------------------------

@pytest.mark.parametrize("marker", ["rebase-merge", "rebase-apply", "MERGE_HEAD",
                                    "CHERRY_PICK_HEAD"])
def test_every_sequencing_marker_silences_the_hook(marker: str, tmp_path):
    """lizard parses live conflict markers as two coexisting copies of every
    function, and the changed-range rule inverts against the rebase's temporary
    HEAD: the same function draws opposite verdicts by rebase direction."""
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / marker).write_text("", encoding="utf-8")

    assert _sequencing(tmp_path) is True


def test_a_settled_checkout_carries_no_marker(tmp_path):
    (tmp_path / ".git").mkdir()

    assert _sequencing(tmp_path) is False


# --- rung 8: the gate's case rows for claude-hook ------------------------------
#
# claude-hook hands the edited file to the gate module as one ChangedFile: the
# spans the edit changed, `WHOLE` for an untracked file, and each function
# bounded as the commit gate bounds a staged one. These rows pin what the gate
# then judges, through the advisory's own lines.

GATE_TOML = ('[crapkit]\ntarget = 6\n\n'
             '[[scope]]\nname = "calc"\npaths = ["calc"]\nlanguages = ["python"]\n')
IN_SCOPE = {"calc": ["calc/grade.py"]}


def _cfg(root: Path):
    from crapkit.config import load_config_text

    return load_config_text(GATE_TOML, root=root)


def _answered(root: Path, records, ranges) -> list[str]:
    return claude_hook._answer(root, _cfg(root), IN_SCOPE, "calc/grade.py", records, ranges)


def _named(lines: list[str]) -> list[str]:
    return [line.rsplit("  ", 1)[-1] for line in lines if line.startswith("  ccn ")]


def test_an_untracked_file_is_handed_to_the_gate_whole(tmp_path):
    """git diff cannot see a file it never recorded, so `None` ranges become
    the gate's `WHOLE` span, which keeps an empty diff from passing every
    function in it."""
    from crapkit.gate import WHOLE

    records = [record("sprawl( n )", 8), record("wide( n )", 7, start=20, end=30)]
    change = claude_hook._change(_cfg(tmp_path), "calc", "calc/grade.py", records, None)

    assert change.spans == WHOLE
    assert [f.long_name for f in change.content] == ["sprawl( n )", "wide( n )"]
    assert _named(_answered(tmp_path, records, None)) == ["sprawl( n )", "wide( n )"]


def test_each_function_carries_the_commit_gates_bound(tmp_path):
    """No coverage stands behind a working-tree file: CRAP at least ccn, at
    most what an untested function scores, the bound hook-precommit gives a
    staged one."""
    change = claude_hook._change(_cfg(tmp_path), "calc", "calc/grade.py", [record("sprawl( n )", 8)],
                                 [(1, 3)])

    assert [(f.bound.low, f.bound.high, f.scope) for f in change.content] == [(8, 72.0, "calc")]


def test_only_a_function_the_edit_touched_and_over_the_ceiling_breaches(tmp_path):
    records = [record("sprawl( n )", 8), record("calm( n )", 3, start=20, end=24)]

    assert _named(_answered(tmp_path, records, [(1, 3)])) == ["sprawl( n )"]


def test_an_over_ceiling_function_the_edit_missed_is_not_a_breach(tmp_path):
    assert _answered(tmp_path, [record("sprawl( n )", 8)], [(40, 41)]) == []


def test_breaches_come_out_worst_first(tmp_path):
    records = [record("mild( n )", 7), record("sprawl( n )", 9, start=20, end=30)]

    lines = _answered(tmp_path, records, None)

    assert [line.split()[1] for line in lines if line.startswith("  ccn ")] == ["9", "7"]
    assert lines[0].startswith("crapkit advisory: 2 function(s) over ceiling 6 in calc/grade.py")


def test_a_claimed_name_is_refused_before_any_function_is_judged(tmp_path, monkeypatch):
    """A name a scope takes that is not UTF-8 goes to the gate as an
    UnreadableName: the advisory names it and the rename, and the file is
    never read, so no function in it is judged."""
    (tmp_path / "crapkit.toml").write_text(GATE_TOML, encoding="utf-8")
    monkeypatch.setattr(claude_hook, "_read", lambda root, rel: pytest.fail("the file was read"))

    lines = claude_hook._judge(tmp_path, "calc/caf\udce9.py", claude_hook._Memory(None))

    assert lines == [UNREAD, RENAME]


def test_a_name_no_scope_takes_stays_silent_whatever_its_bytes(tmp_path):
    (tmp_path / "crapkit.toml").write_text(GATE_TOML, encoding="utf-8")

    assert claude_hook._judge(tmp_path, "docs/caf\udce9.md", claude_hook._Memory(None)) == []


# --- rung 8: the ratchet exemption ------------------------------------------

RATCHET = ("# crapkit-analysis=5 lizard=1.24.0\n"
           "path\tlong_name\tcrap\n"
           "calc/grade.py\tsprawl( n )\t72.0000\n"
           "calc/other.py\twide( n )\t51.0000\n")


def test_a_mark_is_found_by_path_and_function_name(tmp_path):
    marks = tmp_path / "crapkit-ratchet.tsv"
    marks.write_text(RATCHET, encoding="utf-8")

    assert _marks_for(marks, "calc/grade.py").mark(("calc/grade.py", "sprawl( n )")) == 72.0


def test_another_files_mark_never_covers_this_one(tmp_path):
    marks = tmp_path / "crapkit-ratchet.tsv"
    marks.write_text(RATCHET, encoding="utf-8")

    assert list(_marks_for(marks, "calc/grade.py").keys()) == [("calc/grade.py", "sprawl( n )")]


def test_a_repo_with_no_marks_file_carries_no_marks(tmp_path):
    assert list(_marks_for(tmp_path / "crapkit-ratchet.tsv", "calc/grade.py").keys()) == []


@pytest.mark.parametrize(("stamp", "expected"), [("", False), ("# crapkit-keys=1\n", True)],
                         ids=["unproved", "proved"])
def test_marks_for_carries_only_when_key_identity_is_proved(tmp_path, stamp, expected):
    marks = tmp_path / "crapkit-ratchet.tsv"
    marks.write_text(f"# crapkit-analysis=13 lizard=1.24.0\n{stamp}path\tlong_name\tcrap\n"
                     "calc/grade.py\tclassify( a , b )\t7.0000\n", encoding="utf-8")

    loaded = _marks_for(marks, "calc/grade.py", [record("classify( a , b , c = None )", 7)])

    assert (loaded.carry, loaded.mark(("calc/grade.py", "classify( a , b )"))) == (expected, 7.0)


PAST_MARK = ["crapkit advisory: 1 marked function(s) rose past their ratchet mark in calc/grade.py "
             "(the edit landed; nothing was blocked)",
             "  ccn 8  calc/grade.py:1  sprawl( n )  mark 3.0000",
             "the commit gate refuses a ccn past its mark, and a mark only falls: bring the ccn back to its "
             "mark or under it"]
NEW_RISE = ["crapkit advisory: 1 marked function(s) rose in ccn and may pass their ratchet mark in "
            "calc/grade.py (the edit landed; nothing was blocked)",
            "  ccn new -> 8  calc/grade.py:1  sprawl( n )  mark 40.0000",
            "`crapkit verify` judges the mark with coverage: add tests that run the new branches, or decompose"]


@pytest.mark.parametrize(("crap", "lines"), [("72.0000", []), ("40.0000", NEW_RISE), ("3.0000", PAST_MARK)],
                         ids=["pardoned", "straddling-new", "past-the-mark"])
def test_a_marked_breach_is_held_to_its_mark_by_the_range_rule(tmp_path, crap, lines):
    """A working-tree file has no coverage, so its CRAP is a range, ccn 8 up to
    72. A mark at the high end pardons it; one inside the range, on a file HEAD
    does not hold, is a rise from nothing and warns; one under the ccn is past
    the mark at any coverage and draws the marked block."""
    (tmp_path / "crapkit-ratchet.tsv").write_text(
        f"# crapkit-analysis=5 lizard=1.24.0\npath\tlong_name\tcrap\ncalc/grade.py\tsprawl( n )\t{crap}\n",
        encoding="utf-8")

    assert _answered(tmp_path, [record("sprawl( n )", 8)], None) == lines


# --- the adapter mapping: one row per finding kind ----------------------------

def _breach(ccn: int, mark: float | None = None, base_ccn: int | None = None, name: str = "sprawl( n )",
            start: int = 1):
    """A gate breach on calc/grade.py, its function bounded as the commit gate bounds a blob."""
    from crapkit.gate import Breach, CrapBound, Function

    rec = record(name, ccn, start=start, end=start + 15)
    return Breach("calc/grade.py", name, Function(name, start, start + 15, CrapBound(ccn, ccn * ccn + ccn),
                                                  "calc", 0, rec), 6, mark, base_ccn)


UNMARKED = ["crapkit advisory: 1 function(s) over ceiling 6 in calc/grade.py "
            "(the edit landed; nothing was blocked)",
            "  ccn 8  calc/grade.py:1  sprawl( n )",
            CLOSING]
MAPPING = {
    "over_ceiling": (_breach(8), UNMARKED),
    "marked_rise": (_breach(8, mark=3.0), PAST_MARK),
    "unproven_rise": (_breach(8, mark=40.0), NEW_RISE),
    "pardoned": (_breach(8, mark=72.0), []),
    "unproven": (_breach(8, mark=40.0, base_ccn=8), []),
}


@pytest.mark.parametrize("kind", sorted(MAPPING))
def test_each_finding_kind_maps_to_its_own_block_or_to_silence(kind):
    """claude-hook maps every kind the gate finds: the unmarked block for an
    over-ceiling function, the marked block for a ccn past its mark, the warn
    block for a rise across it, and silence for a pardon or an unproven
    function whose ccn did not rise. No kind is dropped beside the pardon."""
    from crapkit.gate import GateResult

    breach, lines = MAPPING[kind]

    assert claude_hook._worded("calc/grade.py", GateResult(**{kind: (breach,)}), 6) == lines


def test_the_unmarked_block_comes_first_then_the_marked_then_the_warn():
    """One file can hold all three. The unmarked block keeps its 0.8.1 lines,
    and the marked blocks follow, each with its own closing line."""
    from crapkit.gate import GateResult

    result = GateResult(over_ceiling=(_breach(8),), marked_rise=(_breach(8, mark=3.0),),
                        unproven_rise=(_breach(8, mark=40.0),))

    assert claude_hook._worded("calc/grade.py", result, 6) == [*UNMARKED, *PAST_MARK, *NEW_RISE]


def test_a_marked_block_lists_its_functions_worst_ccn_first_under_their_handles():
    """The handle is the key the mark sits under, `#2` for a second twin, as
    the commit gate prints it."""
    from crapkit.gate import GateResult

    rises = (_breach(7, mark=6.5, start=1), _breach(9, mark=6.5, name="sprawl( n )#2", start=20))

    rows = claude_hook._worded("calc/grade.py", GateResult(marked_rise=rises), 6)[1:3]

    assert rows == ["  ccn 9  calc/grade.py:20  sprawl( n )#2  mark 6.5000",
                    "  ccn 7  calc/grade.py:1  sprawl( n )  mark 6.5000"]


def test_a_warn_row_names_the_ccn_head_held():
    from crapkit.gate import GateResult

    result = GateResult(unproven_rise=(_breach(9, mark=40.0, base_ccn=7),))

    assert claude_hook._worded("calc/grade.py", result, 6)[1] == "  ccn 7 -> 9  calc/grade.py:1  sprawl( n )  mark 40.0000"


# A signature edit renamed sprawl( m ) to sprawl( n ); its mark carried.
FROM = "sprawl( m )"
AMBIGUITY = ('calc/grade.py: no mark carries to "sprawl( n )", "sprawl( n )#2" under the name sprawl: '
             'twins never carry a mark; the marks that left the file are "sprawl( m )"; ratchet move '
             '--function is the explicit form: crapkit ratchet move --function calc/grade.py "sprawl( m )" '
             '"sprawl( n )" or crapkit ratchet move --function calc/grade.py "sprawl( m )" "sprawl( n )#2"')
CARRIED_MAPPING = {
    "carried": (_breach(8, mark=72.0)._replace(carried_from=FROM), []),
    "marked_rise": (_breach(8, mark=3.0)._replace(carried_from=FROM),
                    [PAST_MARK[0], f"{PAST_MARK[1]} (carried from {FROM})", PAST_MARK[2]]),
    "unproven_rise": (_breach(8, mark=40.0)._replace(carried_from=FROM),
                      [NEW_RISE[0], f"{NEW_RISE[1]} (carried from {FROM})", NEW_RISE[2]]),
    "over_ceiling": (_breach(8)._replace(mark_ambiguity=AMBIGUITY),
                     [*UNMARKED[:2], f"    {AMBIGUITY}", UNMARKED[2]]),
}


@pytest.mark.parametrize("kind", sorted(CARRIED_MAPPING))
def test_a_carried_or_ambiguous_finding_maps_to_silence_or_to_mission_3_s_blocks(kind):
    """A carried pardon says nothing, as an exact one does; a rise on a carried
    function names the key its mark sits under; a refused carry prints keys'
    sentence under the function's row, and the closing line keeps its bytes."""
    from crapkit.gate import GateResult

    breach, lines = CARRIED_MAPPING[kind]

    assert claude_hook._worded("calc/grade.py", GateResult(**{kind: (breach,)}), 6) == lines


# --- one bound builder for both hooks ------------------------------------------

@pytest.mark.parametrize("optional", [False, True], ids=["measured", "cc-only"])
def test_the_advisory_and_the_commit_gate_build_one_bound(tmp_path, optional):
    """claude-hook bounds a working-tree function with the function
    hook-precommit bounds a staged one, so the same scope and ccn give the same
    CrapBound: ccn to ccn^2 + ccn measured, ccn to ccn cc-only."""
    from crapkit.config import load_config_text
    from crapkit.hook import _changed_file

    cfg = load_config_text(GATE_TOML + ("coverage_optional = true\n" if optional else ""), root=tmp_path)
    rows = [record("sprawl( n )", 8)]

    advised = claude_hook._change(cfg, "calc", "calc/grade.py", rows, [(1, 3)]).content
    staged = _changed_file("calc/grade.py", rows, [(1, 3)], "calc", cfg, {}).content

    assert [f.bound for f in advised] == [f.bound for f in staged] == [(8, 8 if optional else 72)]


# --- rung 9: the advisory ----------------------------------------------------

def test_the_advisory_says_the_edit_landed_and_points_at_the_commit_gate():
    lines = _advisory_lines("calc/grade.py", [record("sprawl( n )", 8)], 6)

    assert lines == [
        "crapkit advisory: 1 function(s) over ceiling 6 in calc/grade.py "
        "(the edit landed; nothing was blocked)",
        "  ccn 8  calc/grade.py:1  sprawl( n )",
        CLOSING,
    ]


@pytest.mark.parametrize("on_path", [True, False], ids=["console-script", "interpreter"])
def test_the_advisory_spells_ratchet_seed_through_invocation_self(on_path, monkeypatch):
    """The closing line names `crapkit` when the console script is on PATH,
    and the running interpreter's `-P -m crapkit` spelling otherwise."""
    monkeypatch.setattr(invocation, "runs_from_cache", lambda: False)
    monkeypatch.setattr(invocation, "_runs_here", lambda found: on_path)

    closing = _advisory_lines("calc/grade.py", [record("sprawl( n )", 8)], 6)[-1]
    expected_cmd = "crapkit" if on_path else invocation._module_form()

    assert closing == (f"the commit gate enforces this; decompose it, or sign it as new debt with "
                       f"{expected_cmd} ratchet seed --reason TEXT, which the pull request shows its reviewer")
    assert closing.isascii()


@pytest.mark.parametrize("banned", ["crapkit gate", "gate:", "decompose before committing"])
def test_the_advisory_never_borrows_the_commit_gates_wording(banned: str):
    """PostToolUse cannot block, and the edit is already on disk. The commit
    gate's own text would tell the agent its landed edit was rejected."""
    text = "\n".join(_advisory_lines("calc/grade.py", [record("sprawl( n )", 8)], 6))

    assert banned not in text


def test_the_advisory_says_outright_that_nothing_was_blocked():
    """The reader is a model that has just been handed a nonzero exit. Without
    this clause it reads the advisory as a refusal and reverts its own edit."""
    head = _advisory_lines("calc/grade.py", [record("sprawl( n )", 8)], 6)[0]

    assert "the edit landed; nothing was blocked" in head


# --- the catch-all -----------------------------------------------------------

class _Exploding(io.StringIO):
    def read(self, *args):
        raise OSError("the harness closed the pipe")


def test_any_internal_exception_leaves_the_edit_alone(monkeypatch):
    """On PostToolUse everything except exit 2 is invisible anyway, and an
    uncaught failure would be exit 1 with a stall nobody can see."""
    monkeypatch.setattr("sys.stdin", _Exploding())

    assert cmd_claude_hook(argparse.Namespace(protocol="1")) == 0


def test_a_payload_that_is_not_an_object_advances_no_rung():
    assert _advise(argparse.Namespace(protocol="1"), io.StringIO("[1, 2, 3]")) == 0


# --- the namespace guard -----------------------------------------------------

def test_the_parser_knows_the_subcommand():
    args = build_parser().parse_args(["claude-hook", "--protocol", "1"])

    assert args.protocol == "1"


def test_the_subcommand_defaults_to_protocol_one():
    assert build_parser().parse_args(["claude-hook"]).protocol == "1"




@pytest.mark.parametrize("argv", [["claude-anything"], ["claude-hook-v2", "--protocol", "2"],
                                  ["claude-"]])
def test_an_unknown_claude_subcommand_exits_zero_with_no_usage_dump(argv, capsys, monkeypatch):
    """A plugin's hooks.json ships machine-wide and can name a subcommand the
    installed CLI does not have. argparse answers that with exit 2 and a usage
    dump, which on PostToolUse lands in the model's context on every edit."""
    monkeypatch.setattr("sys.stdin", io.StringIO(""))

    code = main(argv)

    assert (code, capsys.readouterr()) == (0, ("", ""))


@pytest.mark.parametrize("argv", [["worklist-nope"], ["not-a-command"]])
def test_a_non_claude_typo_is_still_an_argparse_error(argv):
    """The guard covers the claude-* namespace and nothing else: a human typo on
    any other subcommand must still be told about."""
    with pytest.raises(SystemExit) as exit_code:
        main(argv)

    assert exit_code.value.code == 2


def test_every_claude_subcommand_the_parser_defines_is_in_the_guards_own_set():
    """The guard tests argv[1] against a named set rather than the parser, so a
    new claude-* subcommand that nobody adds to it would be silenced instead of
    run."""
    from crapkit.cli.parser import _CLAUDE_SUBCOMMANDS

    subs = [action for action in build_parser()._actions
            if isinstance(action, argparse._SubParsersAction)]
    defined = {name for name in subs[0].choices if name.startswith("claude-")}

    assert defined == set(_CLAUDE_SUBCOMMANDS)


# --- stdin arrives as UTF-8 whatever the console's code page says --------------

_BRANCHES = "".join(f"    if n == {i}:\n        n += {i}\n" for i in range(1, 8))
BREACH = f"def sprawl(n):\n{_BRANCHES}    return n\n"  # ccn 8, over the ceiling of 6
TOML = ('[crapkit]\ntarget = 6\n\n'
        '[[scope]]\nname = "calc"\npaths = ["calc"]\nlanguages = ["python"]\n')


def _cp1252_stdin(payload: dict) -> io.TextIOWrapper:
    """What a Windows console hands the hook: Claude Code's UTF-8 bytes, wrapped
    in the locale code page. A TextIOWrapper, because that is what sys.stdin is,
    reconfigure() included."""
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return io.TextIOWrapper(io.BytesIO(raw), encoding="cp1252")


def _breaching_repo(tmp_path: Path, toml_bytes: bytes = TOML.encode("utf-8")) -> Path:
    (tmp_path / "crapkit.toml").write_bytes(toml_bytes)
    (tmp_path / "calc").mkdir()
    edited = tmp_path / "calc" / "café.py"
    edited.write_text(BREACH, encoding="utf-8")
    return edited


def _event(edited: Path, root: Path) -> dict:
    return {"hook_event_name": "PostToolUse", "tool_name": "Edit",
            "tool_input": {"file_path": str(edited)}, "cwd": str(root)}


def test_a_non_ascii_path_under_a_cp1252_stdin_still_draws_the_advisory(tmp_path, capsys,
                                                                         monkeypatch):
    """Under code page 437 the advisory for an edit in `calc/café.py` was exit 0
    and silence: stdin decoded the path as `cafÃ©.py`, no such file, catch-all."""
    edited = _breaching_repo(tmp_path)
    monkeypatch.setattr("sys.stdin", _cp1252_stdin(_event(edited, tmp_path)))

    code = main(["claude-hook", "--protocol", "1"])

    err = capsys.readouterr().err
    assert code == 2, err
    assert "calc/café.py" in err, err


def test_a_configuration_saved_with_a_bom_reads_as_the_same_configuration(tmp_path, capsys,
                                                                          monkeypatch):
    """PowerShell's `Out-File -Encoding utf8` writes a BOM; the hook's own
    config read choked on it (`does not parse`), so the advisory went silent in
    every repo whose crapkit.toml came from that shell."""
    edited = _breaching_repo(tmp_path, TOML.encode("utf-8-sig"))
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(_event(edited, tmp_path))))

    code = main(["claude-hook", "--protocol", "1"])

    err = capsys.readouterr().err
    assert code == 2, err
    assert "crapkit advisory" in err, err


# --- a file no reader could read ---------------------------------------------
#
# Since 0.7.2 a file a reader refuses scores as zero functions, and zero
# functions read as zero breaches: the hook exited 0 in silence on an edit that
# left a ccn-8 function beside a TypeScript arrow the reader refuses, and on a
# Python def cut off at its signature, while the commit gate refuses both once
# staged. The advisory now names the file, the reader's reason and the fix.

ARROW_TOML = ('[crapkit]\ntarget = 6\n\n'
              '[[scope]]\nname = "src"\npaths = ["src"]\nlanguages = ["typescript"]\n')
KNOTTY_TS = ("export function knotty(n: number): number {\n"
             + "".join(f"  if (n === {i}) {{ n += {i}; }}\n" for i in range(1, 8))
             + "  return n;\n}\n")
ARROW = "export const pick = (x: number) => convert<string, number>(x);\n"
UNREAD_TAIL = ("the commit gate refuses this file once staged; change what the reason names so "
               "a reader can parse the file, or list it under [exclude] globs in crapkit.toml "
               "to leave it ungated")


def _unread_repo(tmp_path: Path, rel: str, toml: str, source: str) -> Path:
    (tmp_path / "crapkit.toml").write_text(toml, encoding="utf-8")
    edited = tmp_path / rel
    edited.parent.mkdir(parents=True, exist_ok=True)
    edited.write_text(source, encoding="utf-8", newline="\n")
    return edited


@pytest.mark.parametrize(("rel", "toml", "source", "reason"), [
    pytest.param("src/a.ts", ARROW_TOML, KNOTTY_TS + ARROW,
                 "expression-arrow body has '<' before a comma", id="typescript-arrow"),
    pytest.param("calc/grade.py", TOML, BREACH.replace("sprawl(n)", "sprawl(n"),
                 "the Python reader reached no body for 1 def(s)", id="python-signature-cut-off"),
])
def test_an_edit_that_leaves_a_file_no_reader_can_read_draws_the_advisory(
        tmp_path, capsys, monkeypatch, rel, toml, source, reason):
    edited = _unread_repo(tmp_path, rel, toml, source)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(_event(edited, tmp_path))))

    code = main(["claude-hook", "--protocol", "1"])

    lines = capsys.readouterr().err.splitlines()
    assert code == 2, lines
    assert lines[0] == (f"crapkit advisory: {rel} could not be read, so no function in it was "
                        "judged (the edit landed; nothing was blocked)")
    assert lines[1].startswith(f"  UNREAD  {rel}: ") and reason in lines[1], lines
    assert lines[2:] == [UNREAD_TAIL]


def test_the_unread_advisory_keeps_the_advisorys_own_voice():
    text = "\n".join(claude_hook._unread_advisory("src/a.ts", "why"))

    assert "the edit landed; nothing was blocked" in text
    for banned in ("crapkit gate", "gate:", "decompose before committing"):
        assert banned not in text


@pytest.mark.parametrize(("ranges", "advised"), [
    pytest.param(None, True, id="untracked"),
    pytest.param([(3, 4)], True, id="edited-lines"),
    pytest.param([], False, id="tracked-and-unchanged-against-HEAD"),
])
def test_an_unread_file_is_advised_only_when_the_edit_changed_it(ranges, advised):
    """The commit gate refuses an unread file it was asked to judge, a staged
    one; a tracked file whose diff against HEAD is empty holds no change."""
    from crapkit.merge import UnanalyzableFile

    unread = _answered(Path("."), UnanalyzableFile("why"), ranges)

    assert unread == (claude_hook._unread_advisory("calc/grade.py", "why") if advised else [])
    assert _answered(Path("."), [], ranges) == []
# --- every shape of the PostToolUse payload, through the whole subcommand -----
#
# A field null, absent, of another type or not UTF-8 either still names the
# edited file, and the advisory fires (exit 2), or names none, and the hook
# exits 0 in silence. Neither ends in a traceback.

def _payload_bytes(root: Path, edited: Path, **over) -> bytes:
    event = {"session_id": "s", "transcript_path": "t", "cwd": str(root),
             "hook_event_name": "PostToolUse", "tool_name": "Edit",
             "tool_input": {"file_path": str(edited), "old_string": "a", "new_string": "b"},
             "tool_response": {"filePath": str(edited), "success": True}}
    for key, value in over.items():
        if value == "absent":
            event.pop(key, None)
        else:
            event[key] = value
    return json.dumps(event).encode("utf-8")


_RELATIVE = {"file_path": "calc/café.py"}
_PAYLOADS = {
    "session_id-null": (lambda r, e: _payload_bytes(r, e, session_id=None), 2),
    "tool_response-null": (lambda r, e: _payload_bytes(r, e, tool_response=None), 2),
    "cwd-null-absolute-path": (lambda r, e: _payload_bytes(r, e, cwd=None), 2),
    "cwd-a-number-absolute-path": (lambda r, e: _payload_bytes(r, e, cwd=5), 2),
    "cwd-absent-relative-path": (lambda r, e: _payload_bytes(r, e, cwd="absent",
                                                             tool_input=_RELATIVE), 2),
    "cwd-null-relative-path": (lambda r, e: _payload_bytes(r, e, cwd=None, tool_input=_RELATIVE), 2),
    # A number is no base to read a relative path against, so the hook stays silent.
    "cwd-a-number-relative-path": (lambda r, e: _payload_bytes(r, e, cwd=5, tool_input=_RELATIVE),
                                   0),
    "a-byte-that-is-not-utf8": (lambda r, e: _payload_bytes(r, e).replace(
        b'"session_id": "s"', b'"session_id": "' + bytes([0xE9]) + b'"'), 2),
    "a-5-MB-field": (lambda r, e: _payload_bytes(r, e, transcript_path="x" * 5_000_000), 2),
    "hook_event_name-null": (lambda r, e: _payload_bytes(r, e, hook_event_name=None), 0),
    "hook_event_name-absent": (lambda r, e: _payload_bytes(r, e, hook_event_name="absent"), 0),
    "tool_input-null": (lambda r, e: _payload_bytes(r, e, tool_input=None), 0),
    "tool_input-a-list": (lambda r, e: _payload_bytes(r, e, tool_input=["x"]), 0),
    "tool_input-a-string": (lambda r, e: _payload_bytes(r, e, tool_input="calc/café.py"), 0),
    "file_path-null": (lambda r, e: _payload_bytes(r, e, tool_input={"file_path": None}), 0),
    "file_path-a-number": (lambda r, e: _payload_bytes(r, e, tool_input={"file_path": 5}), 0),
    "file_path-empty": (lambda r, e: _payload_bytes(r, e, tool_input={"file_path": ""}), 0),
    "file_path-a-list": (lambda r, e: _payload_bytes(r, e, tool_input={"file_path": [str(e)]}), 0),
    "bash-command-null": (lambda r, e: _payload_bytes(r, e, tool_name="Bash",
                                                      tool_input={"command": None}), 0),
    "payload-a-list": (lambda r, e: b"[1, 2]", 0),
    "payload-null": (lambda r, e: b"null", 0),
    "payload-a-json-string": (lambda r, e: b'"PostToolUse"', 0),
    "payload-empty": (lambda r, e: b"", 0),
    "payload-truncated": (lambda r, e: _payload_bytes(r, e)[:40], 0),
}


@pytest.mark.parametrize("shape", list(_PAYLOADS))
def test_every_payload_shape_draws_the_advisory_or_silence_never_a_traceback(
        tmp_path, capsys, monkeypatch, shape):
    edited = _breaching_repo(tmp_path)
    make, expected = _PAYLOADS[shape]
    monkeypatch.chdir(tmp_path)  # where Claude Code starts the hook: the project
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(make(tmp_path, edited)),
                                                      encoding="utf-8"))

    code = main(["claude-hook", "--protocol", "1"])

    err = capsys.readouterr().err
    assert code == expected, err
    assert "Traceback" not in err
    assert ("calc/café.py" in err) == (expected == 2), err
# --- a Bash-written file whose name git gives in bytes that are not UTF-8 ------
#
# The Bash fallback read `git status --porcelain -z` as lenient text, so a name
# in Latin-1 bytes came back holding U+FFFD, named no file on disk, and the hook
# passed the breach in silence. Names now keep their bytes, and a file a scope
# takes whose name crapkit cannot read gets an advisory naming it and the
# rename: no function in it can be keyed, and the commit gate refuses it.

POSIX_NAMES = pytest.mark.skipif(os.name == "nt", reason="NTFS stores names as UTF-16, so a "
                                                         "name that is not UTF-8 exists only on POSIX")
CLEAN = "def fine(n):\n    return n\n"
UNREAD = ("crapkit advisory: calc/caf\\xe9.py is in scope 'calc', but git names it in bytes that "
          "are not UTF-8 and crapkit reads every path as UTF-8, so no function in it was judged "
          "(the edit landed; nothing was blocked)")
RENAME = "the commit gate refuses such a file (exit 3); rename it to a UTF-8 name"
BASH_WRITTEN = [
    # id, the name as bytes, its source, the exit, a line stderr must hold ("" = silent)
    pytest.param(b"calc/caf\xe9.py", BREACH, 2, UNREAD, marks=(POSIX_NAMES, NOT_UTF8_NAMES), id="latin1-scoped-breach"),
    pytest.param(b"calc/caf\xe9.py", CLEAN, 2, UNREAD, marks=(POSIX_NAMES, NOT_UTF8_NAMES), id="latin1-scoped-clean"),
    pytest.param(b"tools/caf\xe9.py", BREACH, 0, "", marks=(POSIX_NAMES, NOT_UTF8_NAMES), id="latin1-unscoped"),
    pytest.param("calc/café.py".encode(), BREACH, 2, "in calc/café.py (the edit landed", id="utf8-scoped-breach"),
    pytest.param("calc/李.py".encode(), CLEAN, 0, "", id="utf8-cjk-scoped-clean"),
    pytest.param(b"calc/plain.py", BREACH, 2, "in calc/plain.py (the edit landed", id="ascii-scoped-breach"),
]


@pytest.mark.parametrize("name, source, code, line", BASH_WRITTEN)
def test_a_bash_written_file_is_judged_by_the_name_git_gives_it(tmp_path, capsys, monkeypatch,
                                                              name, source, code, line):
    from raw_git import repository

    root = repository(tmp_path / "repo")
    (root / "crapkit.toml").write_text(TOML, encoding="utf-8")
    written = Path(os.fsdecode(os.fsencode(root) + b"/" + name))
    written.parent.mkdir(parents=True, exist_ok=True)
    written.write_text(source, encoding="utf-8")
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(dict(BASH_EVENT, cwd=str(root)))))

    exit_code = main(["claude-hook", "--protocol", "1"])

    err = capsys.readouterr().err
    assert exit_code == code, err
    assert (line in err) if line else err == "", err
    assert (RENAME in err) is (line == UNREAD), err
    assert "gate:" not in err and "crapkit gate" not in err, err


# --- where the advisory goes, per harness ---------------------------------------
#
# Exit 2's stderr is text for the model in Claude Code alone. Cursor reads it as
# a deny, VS Code as a blocking error, and Copilot CLI shows it to the user and
# not the model (1.0.88, a stub-model session: of stderr on exit 2, a nested
# hookSpecificOutput, a systemMessage and a top-level additionalContext, only
# the last reached the model request). So those three get exit 0 and one JSON
# object carrying the text under both keys they read.

def _run(payload: dict, capsys, monkeypatch) -> tuple[int, str, str]:
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    code = main(["claude-hook", "--protocol", "1"])
    out, err = capsys.readouterr()
    return code, out, err


def _aimed(payload: dict, edited: Path, root: Path) -> dict:
    """One of the recorded payloads, pointed at a breaching file on disk."""
    tool_input = {key: str(edited) if key in ("file_path", "path", "filePath") else value
                  for key, value in payload["tool_input"].items()}
    return dict(payload, tool_input=tool_input, cwd=str(root))


def test_claude_code_hears_the_advisory_through_exit_2_and_stdout_stays_empty(
        tmp_path, capsys, monkeypatch):
    edited = _breaching_repo(tmp_path)

    code, out, err = _run(_aimed(EVENT, edited, tmp_path), capsys, monkeypatch)

    assert (code, out) == (2, "")
    assert err.startswith("crapkit advisory: 1 function(s) over ceiling 6 in calc/café.py"), err


@pytest.mark.parametrize("payload", [COPILOT_EDIT, CURSOR_WRITE, VSCODE_REPLACE],
                         ids=["copilot", "cursor", "vscode"])
def test_every_other_harness_hears_it_as_context_on_exit_0(payload, tmp_path, capsys,
                                                          monkeypatch):
    """Nothing is denied, blocked or left on a terminal the model never reads."""
    edited = _breaching_repo(tmp_path)

    code, out, err = _run(_aimed(payload, edited, tmp_path), capsys, monkeypatch)

    assert (code, err) == (0, "")
    answer = json.loads(out)
    context = answer["additionalContext"]
    assert answer["hookSpecificOutput"] == {"hookEventName": "PostToolUse",
                                            "additionalContext": context}
    assert context.startswith("crapkit advisory: 1 function(s) over ceiling 6"), context
    assert context.endswith(CLOSING), context


def test_copilots_bash_half_hears_it_as_context_too(tmp_path, capsys, monkeypatch):
    """The Bash entry a Copilot user adds to .claude/settings.json sends the
    same `tool_result` key, so its fallback verdict takes the same channel."""
    payload = dict(COPILOT_EDIT, tool_name="Bash", tool_input={"command": "python gen.py"})

    assert claude_hook._reads_context(payload) is True
    assert claude_hook._reads_context(BASH_EVENT) is False


def test_the_json_channel_stays_ascii_whatever_the_console_code_page(tmp_path, capsys,
                                                                    monkeypatch):
    """stdout is the harness's pipe in the console's code page; an escaped
    non-ASCII path survives any of them."""
    edited = _breaching_repo(tmp_path)

    _, out, _ = _run(_aimed(CURSOR_WRITE, edited, tmp_path), capsys, monkeypatch)

    assert out.isascii() and json.dumps("calc/café.py")[1:-1] in out


@pytest.mark.parametrize("payload", [EVENT, COPILOT_EDIT, CURSOR_WRITE, VSCODE_REPLACE],
                         ids=["claude", "copilot", "cursor", "vscode"])
def test_a_clean_edit_prints_nothing_on_either_channel(payload, tmp_path, capsys, monkeypatch):
    edited = _breaching_repo(tmp_path)
    edited.write_text("def calm(n):\n    return n\n", encoding="utf-8")

    assert _run(_aimed(payload, edited, tmp_path), capsys, monkeypatch) == (0, "", "")


# --- marked functions on real trees ---------------------------------------------
#
# A straddling marked function's ccn is compared with its ccn at HEAD, read by
# hook.ccn_at, the fetch hook-precommit reads at its staged diff's basis.

def _fn(name: str, ccn: int) -> str:
    """`def NAME(n)` at `ccn`: ccn - 1 ifs, 2 * ccn lines."""
    ifs = "".join(f"    if n == {i}:\n        n += {i}\n" for i in range(1, ccn))
    return f"def {name}(n):\n{ifs}    return n\n"


def _marks(*rows: tuple[str, float]) -> str:
    return "path\tlong_name\tcrap\n" + "".join(f"calc/grade.py\t{key}\t{mark:.4f}\n" for key, mark in rows)


def _marked_repo(tmp_path: Path, head: str | None, edited: str, marks: str, *, born: bool = True) -> Path:
    """calc/grade.py holds `head` at HEAD (no file when None) and `edited` on
    disk, beside `marks`; `born` False leaves the repo with no commit."""
    root = tmp_path / "repo"
    root.mkdir()
    repo_kit.git(root, "init", "-q", "-b", "main")
    repo_kit.write(root, "crapkit.toml", TOML)
    repo_kit.write(root, "crapkit-ratchet.tsv", marks)
    if head is not None:
        repo_kit.write(root, "calc/grade.py", head)
    if born:
        repo_kit.git(root, "add", "-A")
        repo_kit.git(root, "commit", "-q", "-m", "base")
    repo_kit.write(root, "calc/grade.py", edited)
    return root


def _advised(root: Path, monkeypatch, capsys) -> tuple[int, list[str]]:
    return repo_kit.hook(monkeypatch, capsys, repo_kit.edit_event(root / "calc" / "grade.py", session=None))


def _warn(rows: list[str], count: int = 1) -> list[str]:
    return [f"crapkit advisory: {count} marked function(s) rose in ccn and may pass their ratchet mark in "
            "calc/grade.py (the edit landed; nothing was blocked)", *rows, NEW_RISE[-1]]


def test_a_mark_the_whole_range_sits_under_never_reads_head(tmp_path, monkeypatch, capsys):
    """Golden 14's tree: ccn 8 under a mark of 72.0 is pardoned before any
    base is asked for, so the HEAD blob is never read."""
    import crapkit.gitio
    import crapkit.hook

    asked = []
    monkeypatch.setattr(crapkit.hook, "ccn_at", lambda *args: asked.append(args) or {})
    monkeypatch.setattr(crapkit.gitio, "blobs_at", lambda *args: asked.append(args) or {})
    root = _marked_repo(tmp_path, repo_kit.CLEAN, repo_kit.BREACH, _marks(("sprawl( n )", 72.0)))

    assert (*_advised(root, monkeypatch, capsys), asked) == (0, [], [])


def test_an_unmarked_breach_prints_its_0_8_1_block_before_the_marked_block(tmp_path, monkeypatch, capsys):
    root = _marked_repo(tmp_path, repo_kit.CLEAN, _fn("wide", 8) + "\n\n" + _fn("sprawl", 8),
                        _marks(("sprawl( n )", 7.0)))

    code, err = _advised(root, monkeypatch, capsys)

    assert code == 2
    assert err == ["crapkit advisory: 1 function(s) over ceiling 6 in calc/grade.py "
                   "(the edit landed; nothing was blocked)",
                   "  ccn 8  calc/grade.py:1  wide( n )",
                   CLOSING,
                   PAST_MARK[0], "  ccn 8  calc/grade.py:19  sprawl( n )  mark 7.0000", PAST_MARK[-1]]


def test_an_untracked_marked_file_has_no_head_ccn_so_a_straddling_function_warns(
        tmp_path, monkeypatch, capsys):
    root = _marked_repo(tmp_path, None, _fn("sprawl", 8), _marks(("sprawl( n )", 10.0)))

    assert _advised(root, monkeypatch, capsys) == (
        2, _warn(["  ccn new -> 8  calc/grade.py:1  sprawl( n )  mark 10.0000"]))


def test_before_the_first_commit_every_straddling_function_warns(tmp_path, monkeypatch, capsys):
    """No HEAD to read: every function is new, and the unborn HEAD reaches the
    gate as an answer, never as a GitError the catch-all would turn to silence."""
    root = _marked_repo(tmp_path, None, _fn("sprawl", 8) + "\n" + _fn("wide", 9),
                        _marks(("sprawl( n )", 10.0), ("wide( n )", 10.0)), born=False)

    assert _advised(root, monkeypatch, capsys) == (2, _warn(
        ["  ccn new -> 9  calc/grade.py:18  wide( n )  mark 10.0000",
         "  ccn new -> 8  calc/grade.py:1  sprawl( n )  mark 10.0000"], count=2))


def test_a_twin_is_judged_by_its_own_mark_against_its_own_head_counterpart(tmp_path, monkeypatch, capsys):
    """The first sprawl fell from 9 to 8, the second rose from 7 to 8, both
    across a mark of 10.0. Only the second warns, under its `#2` handle. The
    reader's twin note comes first, as it does on any edit to a twin file."""
    root = _marked_repo(tmp_path, _fn("sprawl", 9) + "\n" + _fn("sprawl", 7),
                        _fn("sprawl", 8) + "\n" + _fn("sprawl", 8),
                        _marks(("sprawl( n )", 10.0), ("sprawl( n )#2", 10.0)))

    code, err = _advised(root, monkeypatch, capsys)

    assert err[0].startswith("crapkit: calc/grade.py defines sprawl( n ) more than once")
    assert (code, err[1:]) == (2, _warn(["  ccn 7 -> 8  calc/grade.py:18  sprawl( n )#2  mark 10.0000"]))


def test_a_utf16_source_is_judged_on_its_text_lines_against_its_head_ccn(tmp_path, monkeypatch, capsys):
    """上 is 0A 4E in UTF-16LE, a line git counts and the text does not. The
    edit on the function's last line lands inside it, and HEAD's ccn comes
    from the UTF-16 blob."""
    import codecs

    def utf16(source: str) -> bytes:
        return codecs.BOM_UTF16_LE + f"# 上\n{source}print(sprawl(1))\n".encode("utf-16-le")

    head = _fn("sprawl", 7)
    root = _marked_repo(tmp_path, None, "", _marks(("sprawl( n )", 10.0)))
    grade = root / "calc" / "grade.py"
    grade.write_bytes(utf16(head))
    repo_kit.git(root, "add", "-A")
    repo_kit.git(root, "commit", "-q", "-m", "utf-16")
    grade.write_bytes(utf16(head.replace("    return n\n", "    return n if n else 0\n")))

    assert _advised(root, monkeypatch, capsys) == (
        2, _warn(["  ccn 7 -> 8  calc/grade.py:2  sprawl( n )  mark 10.0000"]))


def test_an_unread_file_keeps_its_advisory_beside_a_marks_file(tmp_path, monkeypatch, capsys):
    """The unread block decides first, as in 0.8.1: a marks file changes nothing about it."""
    root = _marked_repo(tmp_path, repo_kit.CLEAN, "def sprawl(n:\n    return n\n", _marks(("sprawl( n )", 7.0)))

    code, err = _advised(root, monkeypatch, capsys)

    assert (code, err[0], err[-1]) == (2, "crapkit advisory: calc/grade.py could not be read, so no function in "
                                          "it was judged (the edit landed; nothing was blocked)", UNREAD_TAIL)


def test_legacy_ladder_entry_points_stay_covered_until_removal(tmp_path):
    """Exercise `_judge_paths`, `_judge_path`, and `_changed` directly while
    the legacy ladder remains defined ahead of protocol-2-step-03c's cleanup."""
    from crapkit.errors import GitError

    repo = repo_kit.measured(tmp_path)
    edited = repo_kit.write(repo, "calc/grade.py", repo_kit.CLEAN + "\n\n" + repo_kit.BREACH)
    loose = tmp_path / "loose" / "a.py"
    loose.parent.mkdir()
    loose.write_text(repo_kit.BREACH, encoding="utf-8")

    lines = claude_hook._judge_paths([loose, edited], claude_hook._Memory(None))
    assert lines[0].startswith("crapkit advisory: 1 function(s) over ceiling 6 in calc/grade.py")

    class _Diff:
        def __init__(self, answer):
            self.answer = answer

        def result(self):
            if isinstance(self.answer, Exception):
                raise self.answer
            return self.answer

    assert claude_hook._changed(repo, "calc/grade.py", _Diff("")) == []
    failed = claude_hook._changed(repo, "calc/grade.py", _Diff(GitError("fatal: bad")))
    assert isinstance(failed, claude_hook._Unknown) and "fatal: bad" in failed.reason
