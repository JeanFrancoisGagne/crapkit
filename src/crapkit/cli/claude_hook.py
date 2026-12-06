"""Protocols 1 and 2: translate a Claude Code (or sibling harness) PostToolUse
payload into a `StepEvent`, call `step.run`, and print the advisory answer.

Protocol 2 prints the bounded step packet as two-key `additionalContext` JSON
on exit 0 for every harness; protocol 1 keeps 0.8.1's text (stderr on exit 2
for Claude Code) for one minor release. The hook never blocks and never says it
did. Module scope stays stdlib-only so unmeasured edits pay nothing until a
path reaches judging, and the catch-all turns any failure into exit 0 and
silence. The snapshot store is opened read-only and never migrated; the hook
writes bounded step state under `.crapkit/steps/` and nothing else.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

PROTOCOLS = frozenset({"1", "2"})

# The one event judged, as Claude Code, Copilot CLI and VS Code spell it, then
# as Cursor does.
_EVENTS = ("PostToolUse", "postToolUse")

# Where an Edit or Write names its file: Claude Code and Cursor, then Copilot CLI.
_PATH_KEYS = ("file_path", "path")

# VS Code's tools that write a file. VS Code runs every plugin hook on every
# tool call and drops the `Edit|Write` matcher, so this set is that matcher in
# VS Code's own tool names.
_VSCODE_WRITES = frozenset({"create_file", "insert_edit_into_file", "replace_string_in_file",
                            "multi_replace_string_in_file", "apply_patch"})

# The file lines of an apply_patch body that leave a file written.
_PATCHED = re.compile(r"^\*\*\* (?:Update File|Add File|Move to): (.+?)[ \t\r]*$", re.MULTILINE)

# The shell tool, as Claude Code and Copilot CLI name it and as Cursor maps a
# Bash matcher onto its own.
_SHELL_TOOLS = frozenset({"Bash", "Shell"})

# The Bash fallback's first filter: a dirty *.py whose mtime is older than this
# was not written by the command this event reports, so advising it again would
# repeat the advisory on every later Bash call in the session. A touch or a
# same-bytes rewrite moves an mtime into the window with no new content, so
# step state's content digests are the second filter. Content that lands with an
# old mtime (`mv`, `cp -p`, an unpacked archive, a write more than this long
# before the event) is never judged here: the documented miss, and the commit
# gate's to catch.
_FRESH_WINDOW_SECONDS = 12

# And its bound: PostToolUse waits this process out, so a huge dirty tree is a
# stall, not a license to judge everything in it.
_MAX_COMMAND_FILES = 25

# The closing line of each advisory that judged nothing: what to do next.
_GIT_NEXT = "fix what git reports; until git can read this repository, no edit in it is judged"

# The unread closing advice matches merge.UNREAD_ADVICE, spelled out here so
# claude_hook stays free of judging-module imports; a guard test holds them equal.
_UNREAD_ADVICE = ("change what the reason names so a reader can parse the file, or list it "
                  "under [exclude] globs in crapkit.toml to leave it ungated")

# What each marked block says its functions did, and its closing line.
_PAST_MARK = ("rose past their ratchet mark",
              "the commit gate refuses a ccn past its mark, and a mark only falls: "
              "bring the ccn back to its mark or under it")
_ROSE = ("rose in ccn and may pass their ratchet mark",
         "`crapkit verify` judges the mark with coverage: add tests that run the new branches, or decompose")


def cmd_claude_hook(args) -> int:
    """The whole subcommand, wrapped in the catch-all the contract promises.

    An uncaught failure here would be exit 1, which PostToolUse shows nobody,
    after a stall the harness waits out. Silence is the same answer without the
    stall.
    """
    try:
        return _advise(args, sys.stdin)
    except Exception:  # noqa: BLE001 - the catch-all IS the contract
        return 0


def _advise(args, stream) -> int:
    """Translate a PostToolUse payload into a step event, run step, and deliver."""
    payload = _payload(stream)
    if args.protocol not in PROTOCOLS:
        return 0
    if args.protocol == "2":
        return _deliver_context(_step_packet(payload))
    return _deliver(payload, _advisory(payload))


def _run_step(payload: dict):
    """Translate edited or Bash-picked files into a `StepEvent` and call `step.run`, or None."""
    from .. import step

    reader = step.StepState.reader(payload.get("session_id"))
    paths = _event_paths(payload, reader)
    if not paths:
        return None
    event = step.StepEvent(
        kind="end",
        cwd=_event_cwd(payload),
        session=reader.session,
        paths=tuple(os.path.abspath(path) for path in paths),
    )
    return step.run(event)


def _advisory(payload: dict) -> list[str]:
    """Every protocol-1 advisory line this event earns."""
    result = _run_step(payload)
    return [] if result is None else _render_protocol_1(result)


def _step_packet(payload: dict) -> str:
    """Protocol-2 bounded step packet text for this event, or empty string when silent."""
    from .. import step

    result = _run_step(payload)
    return "" if result is None else step.render_text(result)


def _event_paths(payload: dict, reader=None) -> list[Path]:
    """Edited files after suffix screening, or the Bash fallback's fresh Python files."""
    edited = _edited_files(payload)
    if edited:
        return _measured(payload, edited)
    return _command_paths(payload, reader)


def _command_paths(payload: dict, reader=None) -> list[Path]:
    """Fresh unjudged *.py files under the shell event's git worktree, or []."""
    if not _command_event(payload):
        return []
    top = _worktree_top(_native_path(payload.get("cwd")))
    return [] if top is None else _fresh_python(top, reader)


def _event_cwd(payload: dict) -> Path:
    """The payload's `cwd` as a native path when given as a string, else the process cwd."""
    raw = payload.get("cwd")
    return _native_path(raw) if isinstance(raw, str) and raw else Path.cwd()


def _is_git_unjudged(item) -> bool:
    """Whether an `unread` StepFile came from git failing to report changes."""
    reason = item.reason or ""
    return reason.startswith((f"git diff HEAD -- {item.path}: ", f"git ls-files -- {item.path}: "))


def _render_protocol_1(result) -> list[str]:
    """Render a `StepResult` as protocol 1's advisory lines."""
    return [line for step_root in result.roots for line in _render_root(step_root)]


def _render_root(step_root) -> list[str]:
    """Render each file in one `StepRoot` in file order."""
    return [line for item in step_root.files for line in _render_file(item, step_root.functions)]


def _render_file(item, functions) -> list[str]:
    """Render one `StepFile` and its matching `StepFunction` rows."""
    if item.state == "unreadable_name":
        return _render_unreadable_name(item)
    if item.state == "unread":
        return _render_unread(item)
    if item.state != "judged":
        return []
    return _render_judged(item, _for_path(functions, item.path))


def _for_path(functions, rel: str) -> list:
    return [fn for fn in functions if fn.path == rel]


def _of_finding(functions: list, finding: str) -> list:
    return [fn for fn in functions if fn.finding == finding]


def _render_judged(item, functions: list) -> list[str]:
    """Render unmarked, marked, and warn blocks for one judged file."""
    return [
        *_render_over(item.path, item.ceiling, _of_finding(functions, "over_ceiling")),
        *_render_marked(item.path, _of_finding(functions, "marked_rise"), _PAST_MARK, _render_ccn),
        *_render_marked(item.path, _of_finding(functions, "unproven_rise"), _ROSE, _render_ccn_rise),
    ]


def _render_unreadable_name(item) -> list[str]:
    """Protocol-1 advisory for a claimed file whose name is not UTF-8."""
    return [f"crapkit advisory: {item.path} is in scope {item.scope!r}, but git names it in bytes "
            "that are not UTF-8 and crapkit reads every path as UTF-8, so no function in it was "
            "judged (the edit landed; nothing was blocked)",
            "the commit gate refuses such a file (exit 3); rename it to a UTF-8 name"]


def _render_unread(item) -> list[str]:
    """Protocol-1 advisory for a git failure or reader refusal on one file."""
    if _is_git_unjudged(item):
        if (item.reason or "").endswith(": git executable not found"):
            return []
        return [f"crapkit advisory: git could not report what changed in {item.path}, "
                "so no function in it was judged (the edit landed; nothing was blocked)",
                f"  {item.reason}", _GIT_NEXT]
    return [f"crapkit advisory: {item.path} could not be read, so no function in it was judged "
            "(the edit landed; nothing was blocked)",
            f"  UNREAD  {item.path}: {item.reason}",
            f"the commit gate refuses this file once staged; {_UNREAD_ADVICE}"]


def _render_over(rel: str, ceiling: int | None, over: list) -> list[str]:
    """Protocol-1 unmarked breach block, opening with `step.head_line`."""
    if not over:
        return []
    from ..invocation import _self
    from ..step import head_line

    head = f"{head_line(len(over), ceiling)} in {rel} (the edit landed; nothing was blocked)"
    worst = sorted(over, key=lambda fn: (-fn.ccn, fn.line))
    closing = (f"the commit gate enforces this; decompose it, or sign it as new debt with "
               f"{_self()} ratchet seed --reason TEXT, which the pull request shows its reviewer")
    return [head, *_render_over_rows(rel, worst), closing]


def _bare_name(handle: str) -> str:
    """Strip a trailing `#N` twin ordinal (N >= 1) from a key handle."""
    head, sep, tail = handle.rpartition("#")
    if sep and tail.isdigit() and int(tail) >= 1:
        return head
    return handle


def _render_over_rows(rel: str, worst: list) -> list[str]:
    """One row per unmarked breach (bare long name, no `#N`), plus any ambiguity sentence."""
    rows: list[str] = []
    for fn in worst:
        rows.append(f"  ccn {fn.ccn}  {rel}:{fn.line}  {_bare_name(fn.handle)}")
        if fn.mark_ambiguity is not None:
            rows.append(f"    {fn.mark_ambiguity}")
    return rows


def _render_ccn(fn) -> str:
    return f"{fn.ccn}"


def _render_ccn_rise(fn) -> str:
    """`HEAD -> now` ccn transition for a straddling marked function."""
    before = "new" if fn.base_ccn is None else fn.base_ccn
    return f"{before} -> {fn.ccn}"


def _render_marked(rel: str, breaches: list, said: tuple[str, str], ccn_of) -> list[str]:
    """Protocol-1 marked or warn block, worst ccn first under each function's mark handle."""
    if not breaches:
        return []
    rose, closing = said
    head = (f"crapkit advisory: {len(breaches)} marked function(s) {rose} in {rel} "
            "(the edit landed; nothing was blocked)")
    worst = sorted(breaches, key=lambda fn: (-fn.ccn, fn.line))
    rows = [f"  ccn {ccn_of(fn)}  {rel}:{fn.line}  {fn.handle}  mark {fn.mark:.4f}"
            f"{'' if fn.carried_from is None else f' (carried from {fn.carried_from})'}"
            for fn in worst]
    return [head, *rows, closing]


def _payload(stream) -> dict:
    """The event as a dict; anything that is not one JSON object reads as no event."""
    event = json.loads(stream.read())
    return event if isinstance(event, dict) else {}


def _edited_files(payload: dict) -> list[str]:
    """The paths this event wrote, or [] when protocol 1 does not judge the event.

    PostToolUse only: PreToolUse arrives before the edit lands and judges source
    that does not exist yet, and a Stop hook's exit 2 blocks the stop, which on a
    verdict read off the filesystem is an infinite loop generator. NotebookEdit
    carries `notebook_path`, so it falls out here rather than needing a rule.
    """
    tool_input = payload.get("tool_input")
    if payload.get("hook_event_name") not in _EVENTS or not isinstance(tool_input, dict):
        return []
    if payload.get("tool_name") in _VSCODE_WRITES:
        return _vscode_files(tool_input)
    return _named_file(tool_input)


def _named_file(tool_input: dict) -> list[str]:
    """The one file an Edit or Write names, under whichever key its harness uses."""
    for key in _PATH_KEYS:
        if isinstance(tool_input.get(key), str):
            return [tool_input[key]]
    return []


def _vscode_files(tool_input: dict) -> list[str]:
    """The files one of VS Code's writing tools names, each once: `filePath`,
    every replacement's `filePath`, and every file an apply_patch body leaves
    written."""
    named = [tool_input.get("filePath"), *(r.get("filePath") for r in _replacements(tool_input))]
    patch = tool_input.get("input")
    patched = _PATCHED.findall(patch) if isinstance(patch, str) else []
    return list(dict.fromkeys(p for p in [*named, *patched] if isinstance(p, str)))


def _replacements(tool_input: dict) -> list[dict]:
    """multi_replace_string_in_file's edits, one object per replacement."""
    items = tool_input.get("replacements")
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []


def _measured(payload: dict, edited: list[str]) -> list[Path]:
    """The edited files a scope could hold, absolute, each once: on disk, with a
    suffix crapkit measures. The plugin's per-file-type `if` rules used to screen
    the suffix before the spawn; one handler now serves every edit, so the screen
    runs here, before any config is read.

    The screen lets through what the ladder must answer for. A suffix matches in
    any letter case, because a case-folding disk opens `calc\\MOD.PY` as the
    tracked `calc/mod.py`; the scope rung still decides on the tracked spelling.
    A directory spelled like a source file stays, so its read names the OS error."""
    suffixes = _suffixes()
    paths = dict.fromkeys(_edited_path(payload, p) for p in edited)
    return [path for path in paths if path.suffix.lower() in suffixes and path.exists()]


def _suffixes() -> frozenset[str]:
    from ..languages import LANGUAGE_EXTENSIONS

    return frozenset(e.lower() for extensions in LANGUAGE_EXTENSIONS.values() for e in extensions)


def _edited_path(payload: dict, edited: str) -> Path:
    """The edited file as an absolute path.

    A relative one is read against the event's own `cwd`, the only base the
    payload offers. `${CLAUDE_PROJECT_DIR}` is deliberately absent from this
    module: it stays at the session root while `cwd` follows a worktree, so an
    edit inside a worktree would resolve to the mainline checkout's store with
    the edited file untracked from that root.
    """
    return _native_path(edited, payload.get("cwd"))


def _native_path(raw: str | None, stand: str | None = None) -> Path:
    """A payload path as this OS opens it, through repopath's typed entry,
    imported here so an event that judges nothing never loads it. Claude Code on
    Windows reports a session cwd as `/c/Users/...`, and a model can write a
    file_path the same way; either one read as a Windows path named no
    directory. A payload with no `cwd` reads as the directory the hook runs in."""
    from ..repopath import typed_path

    return typed_path(raw or ".", stand or "")


def _command_event(payload: dict) -> bool:
    """Whether this is a PostToolUse for the shell tool, carrying its command.

    Bash carries `tool_input.command` and never `file_path`, so protocol 1 has
    no single file to judge and reads the working tree instead. Named rather
    than shape-based: Codex's apply_patch carries its patch in `command`, and
    VS Code's terminal tool reaches the hook whatever the matcher says, and
    neither was registered for the working-tree scan.
    """
    if payload.get("hook_event_name") not in _EVENTS or payload.get("tool_name") not in _SHELL_TOOLS:
        return False
    tool_input = payload.get("tool_input")
    return isinstance(tool_input, dict) and isinstance(tool_input.get("command"), str)


def _worktree_top(cwd: Path) -> Path | None:
    """The git working-tree top above the command's own cwd (gitio's
    worktree_root), or None: a cwd gone from disk, or no repository git opens.
    The event's `cwd` is where the command ran, and the status records name
    every file from this top whatever directory asks."""
    from ..errors import GitError
    from ..gitio import worktree_root

    if not cwd.is_dir():
        return None
    try:
        return worktree_root(cwd)
    except GitError:
        return None


def _fresh_python(top: Path, reader=None) -> list[Path]:
    """Absolute paths of the changed *.py files this command plausibly wrote,
    at most `_MAX_COMMAND_FILES` of them."""
    cutoff = time.time() - _FRESH_WINDOW_SECONDS
    fresh: list[Path] = []
    for status, rel in _status_entries(top):
        if _unheard(top / rel, status, rel, cutoff, reader):
            fresh.append(top / rel)
        if len(fresh) == _MAX_COMMAND_FILES:
            break
    return fresh


def _unheard(path: Path, status: str, rel: str, cutoff: float, reader=None) -> bool:
    """Dirty or untracked per git, on disk, with an mtime inside the window, and
    holding bytes no judgement in this session has read."""
    already = reader is not None and reader.judged(path)
    return _judgeable(status, rel) and _fresh(path, cutoff) and not already


def _status_entries(top: Path) -> list:
    """gitio's status records over the whole tree, each new file of a new
    directory and each name in the bytes git gave it, or none when git cannot
    answer: the fallback has no one file to name that failure against."""
    from ..errors import GitError
    from ..gitio import status_entries

    try:
        return status_entries(top)
    except GitError:
        return []


def _judgeable(status: str, rel: str) -> bool:
    """A *.py with content on disk. A deletion in either column has nothing
    left to judge, and every other language stays the commit gate's business:
    only Python is cheap enough to analyze per shell call."""
    return rel.endswith(".py") and "D" not in status


def _fresh(path: Path, cutoff: float) -> bool:
    """mtime inside the window: the first approximation of "this command wrote
    it", which step state narrows to bytes the session has not judged.
    A path status names but disk lacks is not fresh, whatever the record said."""
    try:
        return path.stat().st_mtime >= cutoff
    except OSError:
        return False


def _deliver_context(text: str) -> int:
    """Print `text` as the two-key PostToolUse context JSON on exit 0, or stay silent."""
    if not text:
        return 0
    print(json.dumps({"additionalContext": text,
                      "hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": text}}))
    return 0


def _deliver(payload: dict, lines: list[str]) -> int:
    """Hand protocol 1's advisory to the harness that sent the event, or stay silent.

    Claude Code gets three lines of stderr and exit 2, which `asyncRewake`
    hands the model; its stdout stays empty, because it parses stdout JSON on
    exit 0. Every other harness gets exit 0 and one JSON object carrying the
    text under both keys harnesses read: top-level `additionalContext` for
    Copilot CLI and Cursor, `hookSpecificOutput.additionalContext` for VS Code.
    """
    if not lines:
        return 0
    text = "\n".join(lines)
    if not _reads_context(payload):
        print(text, file=sys.stderr)
        return 2
    return _deliver_context(text)


def _reads_context(payload: dict) -> bool:
    """Whether the harness that sent this event reads exit 2 as something
    other than text for the model, told apart by its own payload: Cursor (a
    deny) by its camelCase event, VS Code (a blocking error) by its own tool
    names, Copilot CLI (shown to the user only) by `tool_result`, where Claude
    Code sends `tool_response`."""
    return (payload.get("hook_event_name") == "postToolUse"
            or payload.get("tool_name") in _VSCODE_WRITES
            or "tool_result" in payload)
