"""Protocol 1: one PostToolUse payload on stdin, a ccn advisory out.

The advisory is the only thing this ever says, and it says it about an edit in
a scope crapkit measures: a function the edit changed, over its ceiling, that
no ratchet mark pardons; a marked one whose ccn passed its mark, or rose since
HEAD while its CRAP range straddles the mark; or a changed file the edit left
unjudged, because no reader could read it, because git names it in bytes that
are not UTF-8, or because git ran and could not report what the edit changed.
The unjudged lines name the file and the reason; the commit gate refuses the
first two once staged. Everything else is exit 0 and silence: the malformed
payload, the unmeasured repo, a machine with no git and the internal exception
included.

The plugin's one handler runs under several harnesses, and each sends the event
in its own words. Claude Code and Cursor name the written file in
`tool_input.file_path`, GitHub Copilot CLI in `tool_input.path`, and VS Code in
`tool_input.filePath` or its patch text; Cursor also spells the event
`postToolUse`. Each file is judged on its own, and only when its suffix is one
crapkit measures. A Bash event carries `tool_input.command` instead (a heredoc
or `python - <<'PY'` writes source no file_path ever names), so it falls back to
the working tree: the changed *.py files fresh enough for this command to have
plausibly written, each through the same per-file ladder. Fresh means an mtime
inside the window and bytes this session has not judged yet, so a touch or a
same-bytes rewrite never repeats an advisory (`_Memory`).

Where the advisory goes depends on who reads the exit code. Claude Code hands
exit 2's stderr to the model, so there it is three lines of stderr and exit 2.
Cursor reads exit 2 as a deny, VS Code as a blocking error, and Copilot CLI
shows it to the user alone, so for those three it is exit 0 and one line of
JSON on stdout, the text under both keys they read: `additionalContext` (Copilot
CLI, Cursor) and `hookSpecificOutput.additionalContext` (VS Code).

That silence is the design, not laziness. On PostToolUse a nonzero exit that is
not 2 is invisible and a 2 is text the model has to read, so a hook that fires
where crapkit measures nothing is either useless or unbearable; 47.5% of the
edits this was measured against land in repos with no crapkit.toml. It is also
why this rung diverges from the house exit-3 policy: a hook that exited 3 in
every unmeasured repo could not be installed machine-wide at all.

The hook never blocks and never says it did. PostToolUse runs after the write.
`hook-precommit` stays the only enforcement point. Both are adapters of the
gate module: this one hands it the edited file, each function bounded as the
commit gate bounds a staged one, and HEAD as the base a straddling marked
function's ccn is compared with, and words what it finds as advice.

Two constraints shape the code rather than the contract:

- Module scope is stdlib only, and stays that way. `_Handler` imports this
  module before the body runs, so anything imported here is paid by every edit
  on the machine, including the ones in repos crapkit never measures.
- The snapshot store is never opened. The advisory needs source, configuration
  and the marks file in the working tree; opening a store would add schema inspection and
  database I/O to every edit. Old stores can still need a migration. The hook
  stays independent of that lifecycle. The one thing it writes is its session
  memory, under the git directory, so the working tree stays byte-identical.
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

PROTOCOL = "1"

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

# Git state meaning the working tree holds content this edit did not author.
_SEQUENCING_MARKERS = ("rebase-merge", "rebase-apply", "MERGE_HEAD", "CHERRY_PICK_HEAD")

# The Bash fallback's first filter: a dirty *.py whose mtime is older than this
# was not written by the command this event reports, so advising it again would
# repeat the advisory on every later Bash call in the session. A touch or a
# same-bytes rewrite moves an mtime into the window with no new content, so
# `_Memory` is the second filter. Content that lands with an old mtime (`mv`,
# `cp -p`, an unpacked archive, a write more than this long before the event)
# is never judged here: the documented miss, and the commit gate's to catch.
_FRESH_WINDOW_SECONDS = 12

# And its bound: PostToolUse waits this process out, so a huge dirty tree is a
# stall, not a license to judge everything in it.
_MAX_COMMAND_FILES = 25

# The session memory: `<git dir>/crapkit/claude-hook/<session_id>/`, one small
# file per judged path. A session idle this long is pruned when another starts;
# one resumed after that hears each advisory once more, and loses nothing else.
_MEMORY_DIR = ("crapkit", "claude-hook")
_MEMORY_DAYS = 7
_SESSION_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_")
_SESSION_MAX = 128

# The closing line of each advisory that judged nothing: what to do next.
_GIT_NEXT = "fix what git reports; until git can read this repository, no edit in it is judged"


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
    """Translate a PostToolUse payload into a step event, run step, and deliver protocol 1."""
    payload = _payload(stream)
    if args.protocol != PROTOCOL:
        return 0
    return _deliver(payload, _advisory(payload))


def _advisory(payload: dict) -> list[str]:
    """Every advisory line this event earns: translate edited or Bash-picked
    files into a `StepEvent`, call `step.run`, record judged content in session
    memory, and render protocol 1's lines."""
    from .. import step

    memory = _memory(payload)
    paths = _event_paths(payload, memory)
    if not paths:
        return []
    event = step.StepEvent(
        kind="end",
        cwd=_event_cwd(payload),
        session=memory.session,
        paths=tuple(os.path.abspath(path) for path in paths),
    )
    result = step.run(event)
    _remember_judged(result, memory)
    return _render_protocol_1(result)


def _event_paths(payload: dict, memory: _Memory) -> list[Path]:
    """Edited files after suffix screening, or the Bash fallback's fresh Python files."""
    edited = _edited_files(payload)
    if edited:
        return _measured(payload, edited)
    return _command_paths(payload, memory)


def _command_paths(payload: dict, memory: _Memory) -> list[Path]:
    """Fresh unjudged *.py files under the shell event's git worktree, or []."""
    if not _command_event(payload):
        return []
    top = _worktree_top(_native_path(payload.get("cwd")))
    return [] if top is None else _fresh_python(top, memory)


def _event_cwd(payload: dict) -> Path:
    """The payload's `cwd` as a native path when given as a string, else the process cwd."""
    raw = payload.get("cwd")
    return _native_path(raw) if isinstance(raw, str) and raw else Path.cwd()


def _is_git_unjudged(item) -> bool:
    """Whether an `unread` StepFile came from git failing to report changes."""
    reason = item.reason or ""
    return reason.startswith((f"git diff HEAD -- {item.path}: ", f"git ls-files -- {item.path}: "))


def _should_remember(item) -> bool:
    """Whether an evaluated `StepFile`'s bytes belong in session memory."""
    return item.state == "judged" or (item.state == "unread" and not _is_git_unjudged(item))


def _remember_judged(result, memory: _Memory) -> None:
    """Record the bytes of each judged or reader-unread file in session memory."""
    if memory.session is None:
        return
    for step_root in result.roots:
        root_path = Path(step_root.root)
        for item in step_root.files:
            if _should_remember(item):
                _remember_file(root_path / item.path, memory)


def _remember_file(path: Path, memory: _Memory) -> None:
    """Read `path`'s bytes and record them; unreadable paths record nothing."""
    try:
        raw = path.read_bytes()
    except OSError:
        return
    memory.remember(path, raw)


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
    from ..merge import UNREAD_ADVICE

    return [f"crapkit advisory: {item.path} could not be read, so no function in it was judged "
            "(the edit landed; nothing was blocked)",
            f"  UNREAD  {item.path}: {item.reason}",
            f"the commit gate refuses this file once staged; {UNREAD_ADVICE}"]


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


def _render_over_rows(rel: str, worst: list) -> list[str]:
    """One row per unmarked breach (bare long name, no `#N`), plus any ambiguity sentence."""
    from ..keys import split_ordinal

    rows: list[str] = []
    for fn in worst:
        rows.append(f"  ccn {fn.ccn}  {rel}:{fn.line}  {split_ordinal(fn.handle)[0]}")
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


def _judge_paths(paths: list[Path], memory: _Memory) -> list[str]:
    return [line for path in paths for line in _judge_path(path, memory)]


def _judge_path(path: Path, memory: _Memory) -> list[str]:
    """Root discovery and judgement for one absolute file path: the tail every
    event shape shares once it holds a file to answer for.

    The path below the root takes the case its directories list: on a
    case-insensitive disk a payload's `CALC\\mod.py` opens calc/mod.py, and
    keyed as typed it matched no scope, so a breach went unadvised, while
    `calc\\Mod.py` read the tracked file as untracked and advised debt the
    edit never touched."""
    from ..repopath import tracked_spelling

    root = _repo_root(path.parent)
    if root is None or _sequencing(root):
        return []
    return _judge(root, tracked_spelling(root, path.relative_to(root).as_posix()), memory)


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


def _advise_command(payload: dict, memory: _Memory) -> list[str]:
    """The Bash fallback: judge the fresh *.py files the working tree changed.

    A shell heredoc or `python - <<'PY'` writes source no Edit event ever names,
    so judging only `file_path` left every Bash-written breach unadvised. Each
    file takes the same per-file ladder an Edit takes, so a file under no
    crapkit root, mid-sequencing, unscoped or pardoned by its marks stays
    silent, and the advisory means what it always means.
    """
    if not _command_event(payload):
        return []
    top = _worktree_top(_native_path(payload.get("cwd")))
    if top is None:
        return []
    return _judge_paths(_fresh_python(top, memory), memory)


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


def _fresh_python(top: Path, memory: _Memory) -> list[Path]:
    """Absolute paths of the changed *.py files this command plausibly wrote,
    at most `_MAX_COMMAND_FILES` of them."""
    cutoff = time.time() - _FRESH_WINDOW_SECONDS
    fresh: list[Path] = []
    for status, rel in _status_entries(top):
        if _unheard(top / rel, status, rel, cutoff, memory):
            fresh.append(top / rel)
        if len(fresh) == _MAX_COMMAND_FILES:
            break
    return fresh


def _unheard(path: Path, status: str, rel: str, cutoff: float, memory: _Memory) -> bool:
    """Dirty or untracked per git, on disk, with an mtime inside the window, and
    holding bytes no judgement in this session has read."""
    return _judgeable(status, rel) and _fresh(path, cutoff) and not memory.judged(path)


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
    it", which `_Memory.judged` narrows to bytes the session has not judged.
    A path status names but disk lacks is not fresh, whatever the record said."""
    try:
        return path.stat().st_mtime >= cutoff
    except OSError:
        return False


def _repo_root(start: Path) -> Path | None:
    """The crapkit root above an edited file, or None when there is none.

    `rootfind.find_root`, the walk every command makes (ADR 0002): the nearest
    `crapkit.toml` wins and a `.git` entry without one stops the walk, so a
    linked worktree never borrows its parent checkout's config and store. The
    walk was born here and moved out when the commands adopted it; the import
    stays inside the function so this module's scope remains stdlib-only, and
    rootfind itself imports nothing of crapkit's.
    """
    from ..rootfind import find_root

    return find_root(start)


def _sequencing(root: Path) -> bool:
    """True mid-rebase, mid-merge or mid-cherry-pick.

    lizard reads live conflict markers as two coexisting copies of every
    function, and the changed-range rule inverts against the rebase's temporary
    HEAD: the same function draws opposite verdicts depending on which direction
    the rebase runs.
    """
    git_dir = root / ".git"
    return any((git_dir / marker).exists() for marker in _SEQUENCING_MARKERS)


def _judge(root: Path, rel: str, memory: _Memory) -> list[str]:
    """Rungs 6 to 9: scope, analysis, the gate's findings, the advisory's
    lines, and the session's record of the bytes the verdict read. A name a
    scope takes that git gives in bytes that are not UTF-8 goes to the gate
    before anything is read. A git failure records nothing: its advisory says
    nothing about the bytes, and the next read may get git's answer."""
    from ..universe import claimed_unreadable

    cfg = _config(root)
    claimed = claimed_unreadable([rel], cfg)
    if claimed:
        return _refused_name(cfg, *claimed[0])
    in_scope = _scoped(cfg, rel)
    if in_scope is None:
        return []
    raw, records, ranges = _read(root, rel)
    lines = _answer(root, cfg, in_scope, rel, records, ranges)
    if not isinstance(ranges, _Unknown):
        memory.remember(root / rel, raw)
    return lines


def _read(root: Path, rel: str) -> tuple:
    """The file's bytes, its function records and what the edit changed.

    The statement order is the latency budget. `git diff` on one file costs
    31.4 ms and importing lizard costs 38.1, so the diff is started first and
    finishes inside the import that follows it.
    """
    diff = _diff_proc(root, rel)
    try:
        raw, records = _records(root / rel, rel)
        return raw, records, _changed(root, rel, diff)
    finally:
        diff.close()


def _refused_name(cfg, path: str, scope: str) -> list[str]:
    """The gate's finding on an edited file a scope takes whose name git gives
    in bytes that are not UTF-8: refused before any function is judged, since
    none in it can be keyed. The gate never asks for marks on a refusal."""
    from ..gate import WHOLE, ChangedFile, UnreadableName, judge
    from ..keys import MarkIndex

    result = judge([ChangedFile(path, WHOLE, UnreadableName(path, scope))], cfg.ceiling_of,
                   lambda: MarkIndex(()))
    return _worded(path, result, None)


def _claimed_lines(name) -> list[str]:
    """The advisory for the gate's unreadable_name finding. The commit gate
    refuses the file at exit 3; saying nothing here would pass it unread.
    Advisory wording, as rung 9's: the edit landed. A name no scope takes
    never reaches the gate, and stays silent like any unscoped edit."""
    from ..gitpaths import shown

    return [f"crapkit advisory: {shown(name.path)} is in scope {name.scope!r}, but git names it in bytes "
            "that are not UTF-8 and crapkit reads every path as UTF-8, so no function in it was "
            "judged (the edit landed; nothing was blocked)",
            "the commit gate refuses such a file (exit 3); rename it to a UTF-8 name"]


def _check_advisory(breaches: list, ceiling: int, in_scope: dict, cfg) -> None:
    """The breaches and the ceiling the head line prints, against the parsed
    config (`invariants.check_advisory`). A number past its bound stops the
    advisory before it prints; the catch-all turns that stop into the silent
    exit 0 every internal failure here gets."""
    from ..invariants import check_advisory

    check_advisory(breaches, ceiling, in_scope, cfg.ceiling_of)


def _config(root: Path):
    """crapkit.toml, parsed straight rather than through `cli._shared`, whose
    module scope imports the snapshot store this hook must never open.

    The read is `repotext.repo_text`, the one reader every command uses, and a
    core module that imports nothing but `errors`: a config PowerShell's
    `Out-File -Encoding utf8` wrote carries a BOM, and reading it strictly made
    every advisory in that repo exit 0 on a `does not parse` the catch-all
    swallowed. A UTF-16 file is the reader's configuration error, and the
    catch-all still turns that into silence; `crapkit doctor` is where that
    file gets named."""
    from ..config import load_config_text
    from ..repotext import repo_text

    return load_config_text(repo_text(root / "crapkit.toml", "crapkit.toml"), root=root)


def _scoped(cfg, rel: str) -> dict | None:
    """The scope assignment for the one edited path, or None when no scope claims it.

    1.1 ms, and it runs before anything imports lizard. The loud unscoped warning
    stays where it already lives, in `hook-precommit` at commit time; per edit,
    silence wins.
    """
    from ..universe import assign_files

    in_scope = assign_files([rel], cfg)
    return in_scope if any(in_scope.values()) else None


def _diff_proc(root: Path, rel: str):
    """`git diff HEAD` for one file, started and not awaited.

    Scoped to the path on purpose: 31.4 ms against 92.4 for the whole tree.
    The commit gate's adapter owns display flags, exact paths and binary-marked
    source fallback. A git that cannot start raises here, before anything is
    judged, and the catch-all keeps a machine with no git silent. A diff that
    started and failed is `_changed`'s to read.
    """
    from ..gitio import SourcePatch

    return SourcePatch(root, "HEAD", paths=(rel,))


def _records(path: Path, rel: str) -> tuple:
    """The edited file's bytes and functions, off the working tree the edit just
    landed in: (None, a refusal) when the file cannot be read at all.

    This import is what pulls lizard in, so it happens here, with the diff
    subprocess already running. A file no reader could read comes back as an
    `UnanalyzableFile`, empty and carrying the reader's reason, and `_unjudged`
    names it instead of reading its zero records as zero breaches.
    """
    from ..analyze import analyze_source, decode_source
    from ..merge import UnanalyzableFile

    try:
        raw = path.read_bytes()
    except OSError as exc:
        return None, UnanalyzableFile(f"{rel}: {exc.strerror or exc}")
    return raw, analyze_source(rel, decode_source(raw), note=False)


class _Unknown:
    """The change set git could not report, carrying git's error."""

    __slots__ = ("reason",)

    def __init__(self, reason: str) -> None:
        self.reason = reason


def _changed(root: Path, rel: str, diff):
    """New-side ranges this edit changed; None when every function in the file
    counts; `_Unknown` when git ran and could not say.

    None is not "nothing changed": git diff cannot see a file it never recorded,
    and reading its empty diff as an empty change set would pass every function
    in it. So an untracked file is judged in full, exactly as `rescore --gate`
    judges one, and so is every file before the first commit. A failed read is
    never an answer: it read as "nothing changed" (a staged breach before the
    first commit drew silence) and as "untracked" (a corrupt index made a
    one-line edit answer for every legacy function in the file).
    """
    from ..errors import GitError

    try:
        text = diff.result()
    except GitError as exc:
        return _without_diff(root, rel, exc)
    if text.strip():
        from ..diffparse import worktree_ranges

        return worktree_ranges(text, root).get(rel, [])
    return _empty_diff(root, rel)


def _without_diff(root: Path, rel: str, exc) -> None | _Unknown:
    """What a failed `git diff HEAD` leaves, read off HEAD itself (gitio's
    head_resolves, which reads the refs before it asks git).

    When HEAD resolves, git failed at something else, so its error is named.
    When it does not, there is no commit to diff against: before the first
    commit, or in a measured directory no repository holds. Every function in
    the file is new there, so the file is judged whole, staged or not.
    """
    from ..gitio import head_resolves

    if head_resolves(root):
        return _Unknown(f"git diff HEAD -- {rel}: {_git_said(exc, root)}")
    return None


def _git_said(exc, root: Path) -> str:
    """git's own words out of a GitError, without the argv the model has no use
    for; the whole message when it is not shaped `... failed in ROOT: WORDS`."""
    text = str(exc)
    return text.partition(f" failed in {root}: ")[2] or text


def _empty_diff(root: Path, rel: str) -> list | None | _Unknown:
    """For a file with no diff against HEAD: [] when the index lists it (nothing
    changed), None when it does not (untracked), git's error when the read
    fails. Asked only when the diff came back empty, the one case that cannot
    tell untracked from unchanged. gitio reads the name literally, so `[id].py`
    never matches `i.py`."""
    from ..errors import GitError
    from ..gitio import is_tracked

    try:
        return [] if is_tracked(root, rel) else None
    except GitError as exc:
        return _Unknown(f"git ls-files -- {rel}: {_git_said(exc, root)}")


def _answer(root: Path, cfg, in_scope: dict, rel: str, records: list, ranges) -> list[str]:
    """Rungs 8 and 9: a change set git could not report says so, since nothing
    can be judged without it; every other edit goes to the gate module, every
    breach it finds is held to its ceiling, and its findings become the
    advisory."""
    from ..gate import judge

    if isinstance(ranges, _Unknown):
        return _unjudged_lines(f"git could not report what changed in {rel}", ranges.reason,
                               _GIT_NEXT)
    scope = _scope_name(in_scope)
    change = _change(cfg, scope, rel, records, ranges)
    result = judge([change], cfg.ceiling_of, lambda: _marks_for(root / cfg.ratchet_file, rel, records),
                   _base_ccn(root, ranges))
    ceiling = cfg.ceiling_of(scope)
    _check_advisory(_records_of(result, _BREACH_KINDS), ceiling, in_scope, cfg)
    return _worded(rel, result, ceiling)


def _base_ccn(root: Path, ranges):
    """The gate's base fetch: each unproven function's ccn at HEAD, read by
    `hook.ccn_at`, the fetch the commit gate reads at its diff's basis. A file
    judged whole (untracked, before the first commit, or under no repository)
    has no HEAD copy, so every function in it is new and no git is asked."""
    if ranges is None:
        return dict.fromkeys
    from ..hook import ccn_at

    return lambda keys: ccn_at(root, "HEAD", keys)


def _scope_name(in_scope: dict) -> str:
    """The one scope that takes the edited file."""
    return next(scope for scope, paths in in_scope.items() if paths)


def _change(cfg, scope: str, rel: str, records: list, ranges):
    """The edited file as the gate reads it: the spans the edit changed, all
    of an untracked file (`WHOLE`, since git diff cannot see it), and its
    functions bounded as the commit gate bounds a staged one, or why no reader
    could read it. An unread file the edit left as HEAD has it carries no
    span, and the gate stays silent on it, as the commit gate never judges an
    untouched file."""
    from ..gate import WHOLE, ChangedFile, Unread
    from ..hook import gate_functions

    spans = WHOLE if ranges is None else ranges
    reason = getattr(records, "reason", None)
    if reason is not None:
        return ChangedFile(rel, spans, Unread(rel, reason))
    return ChangedFile(rel, spans, gate_functions(records, scope, cfg))


def _worded(rel: str, result, ceiling: int | None) -> list[str]:
    """The advisory for the gate's findings on one edited file: a claimed name
    or an unread file alone, else the unmarked block, the marked block and the
    warn block, each present only when its kind is. A pardoned or unproven
    function says nothing: the commit gate passes it without a warn. [] when
    there is nothing to say; `_deliver` decides where the lines go."""
    if result.unreadable_name:
        return _claimed_lines(result.unreadable_name[0])
    if result.unread:
        return _unread_advisory(rel, result.unread[0].reason)
    return [*_over_lines(rel, result.over_ceiling, ceiling), *_past_mark_lines(rel, result.marked_rise),
            *_rise_lines(rel, result.unproven_rise)]


# Every kind of breach the gate finds; each is held to its ceiling before the advisory prints.
_BREACH_KINDS = ("over_ceiling", "pardoned", "marked_rise", "unproven", "unproven_rise", "carried")


def _records_of(result, kinds: tuple) -> list:
    """The function records behind the gate's breaches of `kinds`."""
    return [breach.function.record for kind in kinds for breach in getattr(result, kind)]


def _unread_advisory(rel: str, reason: str) -> list[str]:
    """The advisory for an edited file no reader could read, in the advisory's
    own voice: the head line says nothing was blocked, the reason is the
    commit gate's own UNREAD line, and the last line says what that gate will
    do and how to clear it."""
    from ..merge import UNREAD_ADVICE

    return [f"crapkit advisory: {rel} could not be read, so no function in it was judged "
            "(the edit landed; nothing was blocked)",
            f"  UNREAD  {rel}: {reason}",
            f"the commit gate refuses this file once staged; {UNREAD_ADVICE}"]


def _unjudged_lines(what: str, reason: str, next_step: str) -> list[str]:
    """Three lines, shaped like the breach advisory: what went unjudged, why in
    the reader's or git's own words, and what to do."""
    return [f"crapkit advisory: {what}, so no function in it was judged "
            "(the edit landed; nothing was blocked)", f"  {reason}", next_step]


def _marks_for(marks_path: Path, rel: str, records=()):
    """The marks one file carries, as `gate.Marks` (a `keys.MarkIndex` carrying
    whether key identity is proved), `#N` ordinals included. The gate asks for
    it only when a judged function is over its ceiling.

    Parse only this file's lines and the format comments. Whole-repo entry
    construction costs 35 ms for 40,303 marks and answers no extra question.
    The file reads by `repotext.marks_text`, the rule every marks reader
    shares, so a UTF-16 save keeps its marks and a cp1252 byte costs only the
    mark whose name held it.
    """
    from ..gate import Marks
    from ..repotext import marks_text

    if not marks_path.is_file():
        return Marks((), False)
    text = _file_lines(marks_text(marks_path.read_bytes()), rel)
    return Marks(*_proved_entries(text, records))


def _file_lines(text: str, rel: str) -> str:
    """The format comments and every mark line naming `rel`. A mark whose path
    starts with `#` or holds a tab or a line break is written as an
    `@crapkit-record-v1` line, which the raw prefix alone never matches."""
    from ..records import record_lines

    prefix = rel + "\t"
    return "\n".join(line for line in record_lines(text) if line.startswith(prefix)
                     or (line.startswith(("#", "@")) and _carries(line, rel)))


def _carries(line: str, rel: str) -> bool:
    """A comment line, or an `@` line whose decoded path is `rel`. A raw line
    naming `rel` already matched its prefix, so only these two shapes remain."""
    from ..ratchet import comment_line

    if line.startswith("#"):
        return comment_line(line)
    return _names(line, rel)


def _names(line: str, rel: str) -> bool:
    from ..records import decode_record

    try:
        return decode_record(line)[:1] == [rel]
    except ValueError:
        return False


def _proved_entries(text: str, records) -> tuple[list, bool]:
    """The mark entries of `text` and whether its key identity is proved
    (`version != 0`), or none when a legacy same-line collision cannot be
    proved: an unproved key pardons nothing and carries nothing."""
    from ..ratchet import checked_key_version, read_ratchet

    entries = read_ratchet(text)[0]
    try:
        version = checked_key_version(text, records, entries=entries)
    except ValueError:
        return [], False
    return entries, version != 0


def _advisory_lines(rel: str, breaches: list, ceiling: int) -> list[str]:
    """The advisory, word for word.

    It never claims the edit was blocked, never opens with "crapkit gate:", and
    never asks for a decomposition "before committing". PostToolUse cannot block
    and the edit is already on disk, so the commit gate's own wording would tell
    an agent its landed edit was rejected when it was not. The head line says the
    opposite outright, because the reader is a model holding a nonzero exit code.
    """
    from ..invocation import _self

    head = (f"crapkit advisory: {len(breaches)} function(s) over ceiling {ceiling} "
            f"in {rel} (the edit landed; nothing was blocked)")
    body = [f"  ccn {rec.ccn}  {rel}:{rec.start}  {rec.long_name}" for rec in breaches]
    closing = (f"the commit gate enforces this; decompose it, or sign it as new debt with "
               f"{_self()} ratchet seed --reason TEXT, which the pull request shows its reviewer")
    return [head, *body, closing]


def _over_lines(rel: str, breaches, ceiling: int) -> list[str]:
    """The unmarked block: the functions over `ceiling` no mark covers, worst
    first, with keys' sentence under each one no mark could carry to."""
    worst = sorted(breaches, key=lambda breach: (-breach.function.record.ccn, breach.function.record.start))
    if not worst:
        return []
    head, *rows, closing = _advisory_lines(rel, [breach.function.record for breach in worst], ceiling)
    return [head, *_with_ambiguity(rows, worst), closing]


def _with_ambiguity(rows: list[str], breaches) -> list[str]:
    """Each function's row, then keys' sentence when a mark left the file under
    its bare name and could not carry to it: the sentence names every candidate
    and the `ratchet move --function` command that ends the question."""
    lines = []
    for row, breach in zip(rows, breaches):
        lines += [row] if breach.mark_ambiguity is None else [row, f"    {breach.mark_ambiguity}"]
    return lines


# What each marked block says its functions did, and its closing line. A ccn
# past the mark is refused at the commit and only a decomposition clears it; a
# ccn rise across the mark passes the commit, and coverage decides it.
_PAST_MARK = ("rose past their ratchet mark",
              "the commit gate refuses a ccn past its mark, and a mark only falls: "
              "bring the ccn back to its mark or under it")
_ROSE = ("rose in ccn and may pass their ratchet mark",
         "`crapkit verify` judges the mark with coverage: add tests that run the new branches, or decompose")


def _past_mark_lines(rel: str, rises) -> list[str]:
    """The marked block: each function whose ccn alone passed its mark."""
    return _marked_lines(rel, rises, _PAST_MARK, lambda breach: f"{breach.function.record.ccn}")


def _rise_lines(rel: str, rises) -> list[str]:
    """The warn block: each straddling marked function whose ccn rose since
    HEAD, `new` where HEAD holds no function under its key."""
    return _marked_lines(rel, rises, _ROSE, _ccn_rise)


def _ccn_rise(breach) -> str:
    before = "new" if breach.base_ccn is None else breach.base_ccn
    return f"{before} -> {breach.function.record.ccn}"


def _marked_lines(rel: str, breaches, said: tuple[str, str], ccn_of) -> list[str]:
    """One marked block, the advisory's head line, then each function worst
    ccn first under the handle its mark sits under (`#2` for a second twin),
    as the commit gate prints it, a carried mark's old key noted after it,
    then the closing line. [] for none."""
    from ..gate import carried_note

    if not breaches:
        return []
    rose, closing = said
    head = (f"crapkit advisory: {len(breaches)} marked function(s) {rose} in {rel} "
            "(the edit landed; nothing was blocked)")
    worst = sorted(breaches, key=lambda breach: (-breach.function.record.ccn, breach.function.record.start))
    rows = [f"  ccn {ccn_of(breach)}  {rel}:{breach.function.record.start}  {breach.key_name}  "
            f"mark {breach.mark:.4f}{carried_note(breach)}" for breach in worst]
    return [head, *rows, closing]


# --- the session memory ------------------------------------------------------


class _Memory:
    """The bytes this session's judgements read: per file, the sha256 of the
    bytes last judged there, one small file per path under the git directory.

    Every judgement writes its record, a silent one included, so bytes that
    leave and come back count as new. The Bash fallback reads it and skips a
    fresh file whose bytes match: a touch, a same-bytes rewrite or a command
    that writes nothing right after an Edit never repeats an advisory. An Edit
    is always judged; it names its file, and the record only follows it.

    A payload with no usable `session_id` gets no memory, and a record that
    cannot be read or written reads as "not judged". Either way the hook
    judges as it did before this memory existed, and no verdict changes.
    """

    __slots__ = ("session",)

    def __init__(self, session: str | None) -> None:
        self.session = session

    def judged(self, path: Path) -> bool:
        """Whether the bytes at `path` are the ones this session last judged there."""
        slot = self._slot(path)
        if slot is None:
            return False
        try:
            return slot.read_text(encoding="ascii") == _digest(path.read_bytes())
        except (OSError, ValueError):
            return False

    def remember(self, path: Path, raw: bytes | None) -> None:
        """Record `raw` as the bytes judged at `path`; nothing when there are none."""
        slot = self._slot(path) if raw is not None else None
        if slot is not None:
            _record(slot, _digest(raw))

    def _slot(self, path: Path) -> Path | None:
        git_dir = _git_dir(path.parent) if self.session is not None else None
        if git_dir is None:
            return None
        return git_dir.joinpath(*_MEMORY_DIR, self.session, _path_key(path))


def _memory(payload: dict) -> _Memory:
    """The session's memory, keyed on the payload's `session_id`. Claude Code
    sends one on every event; an id that could climb out of the memory
    directory, or none at all, turns the memory off."""
    session = payload.get("session_id")
    usable = isinstance(session, str) and 0 < len(session) <= _SESSION_MAX
    return _Memory(session if usable and set(session) <= _SESSION_CHARS else None)


def _git_dir(start: Path) -> Path | None:
    """The git directory above `start`, found without starting git: the first
    `.git` directory, or the directory a `.git` file names (a linked worktree
    or a submodule). The crapkit root sits at or under the git top, so the walk
    from any judged file ends at the repository that tracks it."""
    for directory in [start, *start.parents][:64]:
        entry = directory / ".git"
        if entry.is_dir():
            return entry
        if entry.is_file():
            return _named_git_dir(entry)
    return None


def _named_git_dir(entry: Path) -> Path | None:
    """The directory a `.git` file's `gitdir:` line names, relative to the file."""
    try:
        first = entry.read_text(encoding="utf-8").splitlines()[0]
    except (OSError, UnicodeDecodeError, IndexError):
        return None
    name = first.partition("gitdir:")[2].strip()
    return entry.parent / name if first.startswith("gitdir:") and name else None


def _path_key(path: Path) -> str:
    """One file name per judged path, the same whichever event spelled it: an
    Edit's payload path and the Bash fallback's `git status` path resolve alike."""
    import hashlib

    name = os.path.normcase(os.path.realpath(path))
    return hashlib.sha256(os.fsencode(name)).hexdigest()[:32]


def _digest(raw: bytes) -> str:
    import hashlib

    return hashlib.sha256(raw).hexdigest()


def _record(slot: Path, digest: str) -> None:
    """Write one record whole, through a rename, so a parallel hook reads the
    old record or the new one. A session directory made now prunes idle ones.
    A write that fails loses a record and changes no verdict."""
    started = not slot.parent.is_dir()
    try:
        slot.parent.mkdir(parents=True, exist_ok=True)
        part = slot.with_name(f"{slot.name}.{os.getpid()}.part")
        part.write_text(digest, encoding="ascii")
        os.replace(part, slot)
    except OSError:
        return
    if started:
        _prune(slot.parent)


def _prune(session: Path) -> None:
    """Remove every other session directory idle past `_MEMORY_DAYS`."""
    import shutil

    cutoff = time.time() - _MEMORY_DAYS * 86400
    for other in _sessions(session.parent):
        if other != session and _last_write(other) < cutoff:
            shutil.rmtree(other, ignore_errors=True)


def _sessions(directory: Path) -> list[Path]:
    try:
        return list(directory.iterdir())
    except OSError:
        return []


def _last_write(directory: Path) -> float:
    """When the session last wrote a record; unknown reads as now, and stays."""
    try:
        return directory.stat().st_mtime
    except OSError:
        return time.time()


def _deliver(payload: dict, lines: list[str]) -> int:
    """Hand the advisory to the harness that sent the event, or stay silent.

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
    print(json.dumps({"additionalContext": text,
                      "hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": text}}))
    return 0


def _reads_context(payload: dict) -> bool:
    """Whether the harness that sent this event reads exit 2 as something
    other than text for the model, told apart by its own payload: Cursor (a
    deny) by its camelCase event, VS Code (a blocking error) by its own tool
    names, Copilot CLI (shown to the user only) by `tool_result`, where Claude
    Code sends `tool_response`."""
    return (payload.get("hook_event_name") == "postToolUse"
            or payload.get("tool_name") in _VSCODE_WRITES
            or "tool_result" in payload)
