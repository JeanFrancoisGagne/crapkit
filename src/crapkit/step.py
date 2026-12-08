"""One agent step judged through the gate module, independent of any host.

Adapters translate their host's event into a `StepEvent`, call `run`, and render
the returned `StepResult` in their own channel. Module scope stays stdlib-only so
importing `step` costs nothing until a path actually reaches judging.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass, replace
import hashlib
import json
import os
from pathlib import Path
import threading
import time
from typing import Any
import uuid

EVENTS = ("start", "end", "stop")
OUTCOMES = ("silent", "advice", "unjudged")
FILE_STATES = ("judged", "unread", "unreadable_name", "skipped")
FINDINGS = ("over_ceiling", "ccn_limit", "marked_rise", "unproven_rise", "carried", "back_under")
_GATE_FINDINGS = ("over_ceiling", "ccn_limit", "marked_rise", "unproven_rise", "carried")
HISTORY_STATUSES = ("new", "changed", "same", "back_under")
COVERAGE_SOURCES = ("step", "last_run", "none")
STEP_ANSWER_STATES = ("fresh", "moved", "unknown", "expired", "none")
_ANSWER_PRIORITY = ("fresh", "moved", "unknown", "expired", "none")
STORE_STATES = ("missing", "needs-migration", "unreadable")
CAP_BYTES = 2000
NOTICE_CAP_BYTES = 600
FRESH_WINDOW_SECONDS = 12
MAX_COMMAND_FILES = 25

STEP_STATE_DIR = (".crapkit", "steps")
STATE_VERSION = 1
MAX_STEPS = 20
STATE_DAYS = 7
_SESSION_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_")
_SESSION_MAX = 128

_SEQUENCING_MARKERS = ("rebase-merge", "rebase-apply", "MERGE_HEAD", "CHERRY_PICK_HEAD")
_BREACH_KINDS = ("over_ceiling", "pardoned", "marked_rise", "unproven", "unproven_rise", "carried")
_ADVISORY_FINDINGS = frozenset({"over_ceiling", "ccn_limit", "marked_rise", "unproven_rise"})
_UNREADABLE_NAME_REASON = (
    "git names it in bytes that are not UTF-8 and crapkit reads every path as UTF-8; "
    "rename it to a UTF-8 name"
)


def valid_session(session: Any) -> str | None:
    """Return `session` when it matches `[A-Za-z0-9_-]{1,128}`, else None."""
    usable = isinstance(session, str) and 0 < len(session) <= _SESSION_MAX
    return session if usable and set(session) <= _SESSION_CHARS else None


@dataclass(frozen=True)
class StepBounds:
    """CRAP range from ccn alone: `low` at 100% coverage and `high` at 0% coverage."""

    low: float
    high: float


@dataclass(frozen=True)
class StepWas:
    """The ccn and 1-based step ordinal last recorded for one function."""

    ccn: int
    step: int


@dataclass(frozen=True)
class StepHistory:
    """Step-relative history for one function finding in a session."""

    status: str = "new"
    was: StepWas | None = None


@dataclass(frozen=True)
class StepEvent:
    """One agent step event: kind, working directory, session id and edited paths."""

    kind: str
    cwd: Path
    session: str | None = None
    paths: tuple[str, ...] = ()
    shell: bool = False


@dataclass(frozen=True)
class StepFile:
    """One file a step considered under a config root."""

    path: str
    scope: str | None
    ceiling: int | None
    state: str
    reason: str | None = None


@dataclass(frozen=True)
class StepAnswerState:
    """Delivery verdict from `step_coverage.last_answer` when `[crapkit.step_coverage]` is set."""

    state: str
    moved_files: tuple[str, ...] = ()
    git_error: str | None = None


@dataclass(frozen=True)
class StepFunction:
    """One changed function finding on a judged file."""

    path: str
    line: int
    handle: str
    ccn: int
    finding: str
    mark: float | None = None
    base_ccn: int | None = None
    carried_from: str | None = None
    mark_ambiguity: str | None = None
    history: StepHistory = StepHistory()
    crap: float | None = None
    cov: float | None = None
    crap_bounds: StepBounds | None = None
    uncovered_changed_lines: tuple[int, ...] | None = None
    loaded: bool | None = None
    ccn_max: int | None = None


@dataclass(frozen=True)
class StepRoot:
    """One config root judged during a step, with its files and function findings."""

    root: str
    files: tuple[StepFile, ...] = ()
    functions: tuple[StepFunction, ...] = ()


@dataclass(frozen=True)
class StepResult:
    """The judgement of one agent step across every affected config root."""

    event: str
    session: str | None
    outcome: str
    roots: tuple[StepRoot, ...] = ()
    step: int | None = None
    coverage_source: str = "none"
    store: str | None = None
    cap_bytes: int = CAP_BYTES
    omitted_files: int = 0
    notice: str | None = None
    step_answer: StepAnswerState | None = None
    commands: dict[str, str] | None = None

    def to_dict(self) -> dict[str, Any]:
        doc = {"cap_bytes": self.cap_bytes, "coverage_source": self.coverage_source,
               "event": self.event, "outcome": self.outcome,
               "roots": [_root_dict(item) for item in self.roots],
               "session": self.session, "step": self.step, "store": self.store}
        _attach_optional_result_fields(self, doc)
        return doc


def _step_answer_dict(answer: StepAnswerState) -> dict[str, Any]:
    doc: dict[str, Any] = {"state": answer.state}
    if answer.state == "moved":
        doc["moved_files"] = list(answer.moved_files)
    if answer.state == "unknown" and answer.git_error is not None:
        doc["git_error"] = answer.git_error
    return doc


def _attach_optional_result_fields(result: StepResult, doc: dict[str, Any]) -> None:
    if result.omitted_files:
        doc["omitted_files"] = result.omitted_files
    if result.event == "start" or result.notice is not None:
        doc["notice"] = result.notice
    if result.step_answer is not None:
        doc["step_answer"] = _step_answer_dict(result.step_answer)
    if result.commands is not None:
        doc["commands"] = dict(result.commands)


def _file_dict(item: StepFile) -> dict[str, Any]:
    return {"ceiling": item.ceiling, "path": item.path, "reason": item.reason,
            "scope": item.scope, "state": item.state}


def _bounds_dict(bounds: StepBounds | None) -> dict[str, float] | None:
    return None if bounds is None else {"high": bounds.high, "low": bounds.low}


def _was_dict(was: StepWas | None) -> dict[str, int] | None:
    return None if was is None else {"ccn": was.ccn, "step": was.step}


def _history_dict(history: StepHistory) -> dict[str, Any]:
    return {"status": history.status, "was": _was_dict(history.was)}


def _function_dict(item: StepFunction) -> dict[str, Any]:
    doc = {"base_ccn": item.base_ccn, "carried_from": item.carried_from, "ccn": item.ccn,
           "cov": item.cov, "crap": item.crap, "crap_bounds": _bounds_dict(item.crap_bounds),
           "finding": item.finding, "handle": item.handle, "history": _history_dict(item.history),
           "line": item.line, "mark": item.mark, "mark_ambiguity": item.mark_ambiguity,
           "path": item.path}
    if item.uncovered_changed_lines is not None:
        doc["uncovered_changed_lines"] = list(item.uncovered_changed_lines)
    if item.loaded is not None:
        doc["loaded"] = item.loaded
    if item.ccn_max is not None:
        doc["ccn_max"] = item.ccn_max
    return doc


def _root_dict(item: StepRoot) -> dict[str, Any]:
    return {"files": [_file_dict(f) for f in item.files],
            "functions": [_function_dict(fn) for fn in item.functions],
            "root": item.root}


def head_line(count: int, ceiling: int) -> str:
    """The one builder of the advisory prefix for functions over their ceiling."""
    return f"crapkit advisory: {count} function(s) over ceiling {ceiling}"


_NOTICE_CRAP = (
    "crapkit: CRAP combines cyclomatic complexity and uncovered risk "
    "(coverage cannot save ccn over Ceiling)."
)
_NOTICE_RULES = "Make failing tests pass first. Advisories follow edits."
_NOTICE_STOP = "One gate check runs at stop."


def _notice_notes(cfg) -> list[str]:
    """Repo-wide notes followed by per-scope notes in config order."""
    scoped = [f"[{scope}] {note}" for scope, items in cfg.scope_notes.items() for note in items]
    return [*cfg.notes, *scoped]


def _notice_ceilings(cfg, max_bytes: int) -> str:
    """`Ceilings: default N, ...` formatted from `cfg.ceilings`, bounded to `max_bytes`."""
    parts = ", ".join(f"{name} {limit}" for name, limit in cfg.ceilings.items())
    line = f"Ceilings: {parts}."
    return line if len(line.encode("utf-8")) <= max_bytes else _truncate_utf8(line, max_bytes)


def _notice_omitted_line(kept: int, omitted: int) -> str:
    if kept == 0:
        return f"Notes: {omitted} note(s) omitted; `crapkit brief` shows them."
    return f"... {omitted} more note(s) omitted; `crapkit brief` shows them."


def _notice_with_notes(header: list[str], kept: list[str], omitted: int) -> list[str]:
    if not kept:
        return [*header, _notice_omitted_line(0, omitted)]
    tail = [_notice_omitted_line(len(kept), omitted)] if omitted else []
    return [*header, "Notes:", *kept, *tail]


def _fit_notice_notes(header: list[str], notes: list[str]) -> list[str]:
    """Append as many notes as fit under `NOTICE_CAP_BYTES`, naming any omitted count."""
    if not notes:
        return header
    kept: list[str] = []
    total = len(notes)
    for note in notes:
        trial_kept = [*kept, f"- {note}"]
        trial = "\n".join(_notice_with_notes(header, trial_kept, total - len(trial_kept)))
        if len(trial.encode("utf-8")) > NOTICE_CAP_BYTES:
            break
        kept = trial_kept
    return _notice_with_notes(header, kept, total - len(kept))


def _notice_reserve(notes: list[str]) -> int:
    """Bytes reserved so a non-empty notes list always fits at least its omitted line."""
    return len(f"\n{_notice_omitted_line(0, len(notes))}".encode("utf-8")) if notes else 0


def session_notice(cfg) -> str:
    """Short session notice (<= 600 UTF-8 bytes) built from crapkit.toml alone.

    Shared by SessionStart, `crapkit step --event start`, and MCP `initialize`.
    Opens no store, starts no git process and imports no lizard.
    """
    notes = _notice_notes(cfg)
    rules = f"{_NOTICE_RULES} {_NOTICE_STOP}" if getattr(cfg, "stop_check", False) else _NOTICE_RULES
    fixed = len(f"{_NOTICE_CRAP}\n\n{rules}".encode("utf-8")) + _notice_reserve(notes)
    header = [_NOTICE_CRAP, _notice_ceilings(cfg, max(16, NOTICE_CAP_BYTES - fixed)), rules]
    return "\n".join(_fit_notice_notes(header, notes))


class SessionReader:
    """Read-only lookup for whether a session already judged a file's current bytes."""

    __slots__ = ("session",)

    def __init__(self, session: Any) -> None:
        self.session = valid_session(session)

    def judged(self, path: Path) -> bool:
        """Whether `path`'s current bytes match what this session last judged."""
        return self.session is not None and _path_bytes_judged(path, self.session)


class StepState:
    """Bounded per-session step state under `<root>/.crapkit/steps/<session>.json`."""

    __slots__ = ("root", "session", "path")

    def __init__(self, root: Path, session: str) -> None:
        self.root = root
        self.session = session
        self.path = root.joinpath(*STEP_STATE_DIR, f"{session}.json")

    @classmethod
    def reader(cls, session: Any) -> SessionReader:
        """Read-only session lookup for shell-event content deduplication."""
        return SessionReader(session)

    def load(self) -> dict[str, Any]:
        """Read this session's state, or a fresh empty state if missing, corrupt or newer."""
        raw = _read_state_bytes(self.path)
        if raw is None:
            return _empty_state(self.session)
        return _parse_state(raw, self.session)

    def save(self, doc: dict[str, Any]) -> None:
        """Atomically write `doc` via a temp file + `os.replace` and prune idle sessions."""
        data = json.dumps(doc, sort_keys=True).encode("utf-8")
        if _write_atomic(self.path, data):
            _prune_idle(self.path.parent, self.path)

    def bytes_judged(self, rel: str, raw: bytes) -> bool:
        """Whether `raw` matches the sha256 last recorded for `rel` in this session."""
        return self.load()["files"].get(rel) == _sha256(raw)

    def stop_blocked(self) -> bool:
        """Whether this session has already blocked a Stop hook once."""
        return bool(self.load().get("stop_blocked", False))

    def record_stop_block(self) -> None:
        """Persist `stop_blocked: true` so a second Stop in this session goes through."""
        doc = self.load()
        doc["stop_blocked"] = True
        self.save(doc)


def stop_already_blocked(cwd: Path, session: Any) -> bool:
    """Whether `session` under the active config root at or above `cwd` already blocked Stop."""
    usable = valid_session(session)
    root = _walk_root(cwd) if usable is not None else None
    return root is not None and StepState(root, usable).stop_blocked()


def record_stop_block(result: StepResult, session: Any) -> None:
    """Record a Stop block in step state for each judged root in `result`."""
    usable = valid_session(session)
    if usable is None:
        return
    for step_root in result.roots:
        StepState(Path(step_root.root), usable).record_stop_block()


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _empty_state(session: str) -> dict[str, Any]:
    return {"version": STATE_VERSION, "session": session, "files": {}, "steps": []}


def _read_state_bytes(path: Path, *, retries: int = 14) -> bytes | None:
    """Read `path`'s bytes, retrying on transient OS contention."""
    attempt = 0
    while True:
        try:
            return path.read_bytes()
        except FileNotFoundError:
            return None
        except OSError:
            if attempt >= retries:
                return None
            time.sleep(min(0.05, 0.005 * (attempt + 1)))
            attempt += 1


def _parse_state(raw: bytes, session: str) -> dict[str, Any]:
    """Decode and validate a state JSON blob; corrupt or newer versions reset fresh."""
    try:
        doc = json.loads(raw)
    except (UnicodeDecodeError, ValueError):
        return _empty_state(session)
    if not _valid_state_doc(doc):
        return _empty_state(session)
    out = {"version": STATE_VERSION, "session": session,
           "files": dict(doc["files"]), "steps": list(doc["steps"])}
    if doc.get("stop_blocked") is True:
        out["stop_blocked"] = True
    return out


def _valid_state_doc(doc: Any) -> bool:
    if not isinstance(doc, dict) or doc.get("version") != STATE_VERSION:
        return False
    if not isinstance(doc.get("stop_blocked", False), bool):
        return False
    return _valid_files_map(doc.get("files")) and _valid_steps_list(doc.get("steps"))


def _valid_files_map(files: Any) -> bool:
    return isinstance(files, dict) and all(isinstance(k, str) and isinstance(v, str) for k, v in files.items())


def _valid_steps_list(steps: Any) -> bool:
    return isinstance(steps, list) and all(_valid_step_entry(entry) for entry in steps)


def _valid_step_entry(entry: Any) -> bool:
    if not isinstance(entry, dict):
        return False
    step_num = entry.get("step")
    if type(step_num) is not int or step_num < 1:
        return False
    return _valid_paths(entry.get("paths")) and _valid_fn_entries(entry.get("functions"))


def _valid_paths(paths: Any) -> bool:
    return isinstance(paths, list) and all(isinstance(p, str) for p in paths)


def _valid_fn_entries(funcs: Any) -> bool:
    return isinstance(funcs, list) and all(_valid_fn_entry(fn) for fn in funcs)


def _valid_fn_entry(fn: Any) -> bool:
    if not isinstance(fn, dict):
        return False
    return (isinstance(fn.get("path"), str) and isinstance(fn.get("handle"), str)
            and type(fn.get("line")) is int and type(fn.get("ccn")) is int)


def _write_atomic(target: Path, data: bytes) -> bool:
    """Write `data` to a private temp file beside `target`, then `os.replace`."""
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(f"{target.stem}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp")
        tmp.write_bytes(data)
    except OSError:
        return False
    return _replace_with_retry(tmp, target)


def _replace_with_retry(tmp: Path, target: Path, *, retries: int = 14) -> bool:
    """Replace `target` with `tmp`, retrying on transient OS contention."""
    attempt = 0
    while True:
        try:
            os.replace(tmp, target)
            return True
        except OSError:
            if attempt >= retries:
                _unlink_quiet(tmp)
                return False
            time.sleep(min(0.05, 0.005 * (attempt + 1)))
            attempt += 1


def _unlink_quiet(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def _prune_idle(steps_dir: Path, keep: Path) -> None:
    """Remove other `.json` session files idle past `STATE_DAYS`."""
    cutoff = time.time() - STATE_DAYS * 86400
    for other in _list_dir(steps_dir):
        if other != keep and other.suffix == ".json" and _mtime_or_now(other) < cutoff:
            _unlink_quiet(other)


def _list_dir(directory: Path) -> list[Path]:
    try:
        return list(directory.iterdir())
    except OSError:
        return []


def _mtime_or_now(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return time.time()


def _path_bytes_judged(path: Path, session: str) -> bool:
    """Whether `path`'s bytes match what `session` last judged under its config root."""
    from .repopath import tracked_spelling
    from .rootfind import find_root

    resolved = Path(os.path.abspath(path))
    root = find_root(resolved.parent)
    if root is None:
        return False
    rel = tracked_spelling(root, resolved.relative_to(root).as_posix())
    try:
        raw = resolved.read_bytes()
    except OSError:
        return False
    return StepState(root, session).bytes_judged(rel, raw)


def _start_notice(cwd: Path) -> str | None:
    """Session notice for the nearest `crapkit.toml` at or above `cwd`, or None."""
    from .rootfind import find_root

    if not cwd.is_dir():
        return None
    root = find_root(Path(os.path.abspath(cwd)))
    if root is None:
        return None
    cfg = _config(root)
    return session_notice(cfg) if cfg.session_notice else None


def run(event: StepEvent) -> StepResult:
    """Judge one step event against each affected root's config, marks, store and session."""
    if event.kind == "start":
        return StepResult(event="start", session=event.session, outcome="silent",
                          roots=(), step=None, notice=_start_notice(event.cwd))
    if event.kind == "stop":
        return _run_stop(event)
    if event.kind != "end":
        return StepResult(event=event.kind, session=event.session, outcome="silent", roots=(), step=None)
    return _run_end(event)


def _run_end(event: StepEvent) -> StepResult:
    """Judge an `end` step event over explicit paths or the working-tree walk."""
    usable = valid_session(event.session)
    paths, omitted = _resolve_event_paths(event, usable)
    if not paths:
        return StepResult(event=event.kind, session=event.session, outcome="silent", roots=(), step=None)
    judged = [_judge_root(root, rels, usable) for root, rels in _group_by_root(paths, event.cwd)]
    roots = tuple(item[0] for item in judged)
    cov_source, store_reason, step_answer, commands = _merge_coverage_state(judged)
    return StepResult(event=event.kind, session=event.session,
                      outcome=_outcome(roots), roots=roots, step=_max_step(judged),
                      coverage_source=cov_source, store=store_reason, cap_bytes=CAP_BYTES,
                      omitted_files=omitted, step_answer=step_answer, commands=commands)


def _run_stop(event: StepEvent) -> StepResult:
    """Judge the dirty tree under the active config root the way `rescore --gate` does."""
    root = _walk_root(event.cwd)
    if root is None:
        return StepResult(event="stop", session=event.session, outcome="silent")
    cfg = _config(root)
    if not cfg.stop_check:
        return StepResult(event="stop", session=event.session, outcome="silent")
    kept, omitted = _stop_dirty_files(root, cfg)
    if not kept:
        return StepResult(event="stop", session=event.session, outcome="silent")
    step_rows, step_answer = _step_delivery_for(root, cfg)
    step_root, cov_source, store_reason = _judge_stop_root(root, cfg, kept, step_rows)
    return StepResult(event="stop", session=event.session, outcome=_outcome((step_root,)),
                      roots=(step_root,), step=None, coverage_source=cov_source,
                      store=store_reason, cap_bytes=CAP_BYTES, omitted_files=omitted,
                      step_answer=step_answer, commands=_step_commands(step_answer is not None))


def _stop_dirty_files(root: Path, cfg) -> tuple[tuple[str, ...], int]:
    """Claimed dirty files from `gitio.status_names`, sorted and capped at `MAX_COMMAND_FILES`."""
    from .errors import GitError
    from .gitio import status_names
    from .universe import claiming_scope

    try:
        dirty = status_names(root)
    except GitError:
        return (), 0
    matched = [rel for rel in dirty if (root / rel).exists() and claiming_scope(rel, cfg) is not None]
    return tuple(matched[:MAX_COMMAND_FILES]), max(0, len(matched) - MAX_COMMAND_FILES)


def _read_stop_entry(root: Path, cfg, rel: str):
    """Classify one dirty claimed path as a finished `StepFile` or an analyzed tuple."""
    from .universe import claimed_unreadable, claiming_scope

    claimed = claimed_unreadable([rel], cfg)
    if claimed:
        return _refused_name(cfg, *claimed[0]), None
    scope = claiming_scope(rel, cfg)
    ceiling = cfg.ceiling_of(scope)
    records, _, ranges = _read(root, rel)
    if isinstance(ranges, _Unknown):
        return StepFile(path=rel, scope=scope, ceiling=ceiling, state="unread", reason=ranges.reason), None
    reason = getattr(records, "reason", None)
    if reason is not None:
        return StepFile(path=rel, scope=scope, ceiling=ceiling, state="unread", reason=reason), None
    return None, (rel, scope, ceiling, records, ranges)


def _partition_stop_entries(
    root: Path, cfg, rels: tuple[str, ...],
) -> tuple[dict[str, StepFile], list[tuple[str, str, int, list, Any]]]:
    """Split dirty claimed paths into early-finished `StepFile`s and analyzed entries."""
    early: dict[str, StepFile] = {}
    analyzed: list[tuple[str, str, int, list, Any]] = []
    for rel in rels:
        done, item = _read_stop_entry(root, cfg, rel)
        if done is not None:
            early[rel] = done
        else:
            analyzed.append(item)
    return early, analyzed


def _ordered_files(rels: tuple[str, ...], by_rel: dict[str, StepFile]) -> tuple[StepFile, ...]:
    return tuple(by_rel[rel] for rel in rels if rel in by_rel)


def _judge_stop_root(
    root: Path, cfg, rels: tuple[str, ...], step_rows: dict | None = None,
) -> tuple[StepRoot, str, str | None]:
    """Judge dirty files under `root` over fresh step coverage, last-run coverage, or ccn bounds."""
    early, analyzed = _partition_stop_entries(root, cfg, rels)
    if not analyzed:
        return StepRoot(root=root.as_posix(), files=_ordered_files(rels, early), functions=()), "none", None
    judged_files, functions, cov_source, store_reason = _judge_stop_analyzed(root, cfg, analyzed, step_rows)
    files = _ordered_files(rels, {**early, **judged_files})
    return StepRoot(root=root.as_posix(), files=files, functions=functions), cov_source, store_reason


def _stop_cov_outcome(used_step: bool, fallback_source: str,
                      store_reason: str | None) -> tuple[str, str | None]:
    return ("step", None) if used_step else (fallback_source, store_reason)


def _judge_stop_analyzed(
    root: Path, cfg, analyzed: list[tuple[str, str, int, list, Any]],
    step_rows: dict | None = None,
) -> tuple[dict[str, StepFile], tuple[StepFunction, ...], str, str | None]:
    """Open the snapshot store read-only once and judge `analyzed` against step, store, or ccn bounds."""
    from .store import SnapshotStore, StoreUnavailable, default_baseline

    try:
        store = SnapshotStore.read_only(root / ".crapkit" / "crap.sqlite")
    except StoreUnavailable as exc:
        files, fns, used_step = _judge_stop_ccn_only(root, cfg, analyzed, step_rows)
        return files, fns, *_stop_cov_outcome(used_step, "none", exc.reason)
    with closing(store):
        latest = default_baseline(store)
        if latest is None:
            files, fns, used_step = _judge_stop_ccn_only(root, cfg, analyzed, step_rows)
            return files, fns, *_stop_cov_outcome(used_step, "none", None)
        files, fns, used_step = _judge_stop_with_store(store, latest, root, cfg, analyzed, step_rows)
    return files, fns, *_stop_cov_outcome(used_step, "last_run", None)


def _judge_stop_ccn_only(
    root: Path, cfg, analyzed: list[tuple[str, str, int, list, Any]],
    step_rows: dict | None = None,
) -> tuple[dict[str, StepFile], tuple[StepFunction, ...], bool]:
    """Judge analyzed dirty files using fresh step coverage or the ccn-only bound when no trusted run exists."""
    from .gate import judge
    from .invariants import check_advisory

    files: dict[str, StepFile] = {}
    functions: list[StepFunction] = []
    used_step = False
    for rel, scope, ceiling, records, ranges in analyzed:
        change = _change(cfg, scope, rel, records, ranges, step_rows)
        result = judge([change], cfg.ceiling_of,
                       lambda r=rel, recs=records: _marks_for(root / cfg.ratchet_file, r, recs),
                       _base_ccn(root, ranges), ccn_max=cfg.ccn_max_of)
        check_advisory(_records_of(result, _BREACH_KINDS), ceiling, {scope: [rel]}, cfg.ceiling_of,
                       ccn_limits=_records_of(result, ("ccn_limit",)), ccn_max_of=cfg.ccn_max_of)
        step_file, found = _file_outcome(rel, scope, ceiling, result, step_rows)
        files[rel] = step_file
        functions.extend(found)
        used_step = used_step or _step_used_in_result(rel, result, step_rows)
    return files, tuple(functions), used_step


def _stop_overlay(store, latest: dict, cfg, inv_rows: list, baseline: list,
                  lane_scopes: set[str], names: dict[tuple[str, str], str]) -> tuple[list, set]:
    """Overlay stale coverage onto `inv_rows`, temporarily renaming keys in `names`."""
    from .score import overlay_stale_coverage

    renamed = [r._replace(long_name=names.get((r.path, r.long_name), r.long_name)) for r in inv_rows]
    unjoined: set = set()
    joined = overlay_stale_coverage(
        renamed, baseline, lane_scopes=lane_scopes, target=cfg.target,
        scope_targets=cfg.scope_targets, cc_only_scopes=cfg.coverage_optional_scopes,
        baseline_run_id=latest["id"], unjoined=unjoined,
    )
    back = {(path, old): new for (path, new), old in names.items()}
    restored = [r._replace(long_name=back.get((r.path, r.long_name), r.long_name)) for r in joined]
    restored_unjoined = {r._replace(long_name=back.get((r.path, r.long_name), r.long_name)) for r in unjoined}
    return restored, restored_unjoined


def _stop_gate_change(rel: str, rows: list, ranges):
    """Build one `gate.ChangedFile` using `rescore --gate`'s `CrapBound(ccn, crap)`."""
    from .gate import WHOLE, ChangedFile, CrapBound, Function

    spans = WHOLE if ranges is None else ranges
    fns = tuple(
        Function(r.long_name, r.start, r.end, CrapBound(r.ccn, r.crap), r.scope, r.occurrence, r)
        for r in rows
    )
    return ChangedFile(rel, spans, fns)


def _stale_carried_names(result, unjoined: set) -> dict[tuple[str, str], str]:
    """Carried breaches whose new name missed the baseline, mapped to their old long name."""
    from .keys import split_ordinal

    return {
        (b.path, b.function.long_name): split_ordinal(b.carried_from)[0]
        for b in (*result.unproven, *result.marked_rise)
        if b.carried_from is not None and b.function.record in unjoined
    }


def _stop_scores(row, breach, known: bool) -> tuple[float | None, float | None, StepBounds | None]:
    if known:
        return row.crap, row.cov, None
    return None, None, _step_bounds(breach.function.bound)


def _stop_breach_to_fn(
    rel: str, finding: str, breach, unjoined: set, step_rows: dict | None = None,
) -> StepFunction:
    """Convert one `gate.Breach` from a store-backed stop judgement into a `StepFunction`."""
    from .score import unjoined as unjoined_flag

    row = breach.function.record
    known = row not in unjoined and not unjoined_flag(row.flag)
    crap, cov, bounds = _stop_scores(row, breach, known)
    fn = StepFunction(
        path=rel,
        line=row.start,
        handle=breach.key_name,
        ccn=row.ccn,
        finding=finding,
        mark=getattr(breach, "mark", None),
        base_ccn=None,
        carried_from=getattr(breach, "carried_from", None),
        mark_ambiguity=getattr(breach, "mark_ambiguity", None) if finding == "over_ceiling" else None,
        crap=crap,
        cov=cov,
        crap_bounds=bounds,
        ccn_max=getattr(breach, "ccn_max", None),
    )
    return _maybe_apply_step(fn, step_rows, rel, row)


def _collect_stop_functions(
    rel: str, result, unjoined: set, step_rows: dict | None = None,
) -> list[StepFunction]:
    """Collect store-backed stop findings; `unproven` maps to `marked_rise` like `rescore --gate`."""
    mapping = (("over_ceiling", "over_ceiling"), ("ccn_limit", "ccn_limit"),
               ("marked_rise", "marked_rise"), ("unproven", "marked_rise"),
               ("carried", "carried"))
    rows: list[StepFunction] = []
    for attr, finding in mapping:
        breaches = sorted(getattr(result, attr), key=_breach_order)
        rows.extend(_stop_breach_to_fn(rel, finding, breach, unjoined, step_rows) for breach in breaches)
    return rows


def _judge_stop_file_with_store(
    store, latest: dict, root: Path, cfg, item: tuple[str, str, int, list, Any],
    inv_rows: list, baseline: list, lane_scopes: set[str],
    rows: list, unjoined: set, step_rows: dict | None = None,
) -> tuple[StepFile, list[StepFunction], bool]:
    """Judge one analyzed file against fresh step or last-run coverage, retrying once for carried coverage."""
    from .gate import judge
    from .invariants import check_advisory

    rel, scope, ceiling, records, ranges = item
    marks_fn = lambda: _marks_for(root / cfg.ratchet_file, rel, records)
    file_rows = [r for r in rows if r.path == rel]
    result = judge([_stop_gate_change(rel, file_rows, ranges)], cfg.ceiling_of, marks_fn,
                   ccn_max=cfg.ccn_max_of)
    stale = _stale_carried_names(result, unjoined)
    if stale:
        rows, unjoined = _stop_overlay(store, latest, cfg, inv_rows, baseline, lane_scopes, stale)
        rows, unjoined = _apply_stop_step_rows(rows, unjoined, step_rows)
        file_rows = [r for r in rows if r.path == rel]
        result = judge([_stop_gate_change(rel, file_rows, ranges)], cfg.ceiling_of, marks_fn,
                       ccn_max=cfg.ccn_max_of)
    check_advisory(_records_of(result, _BREACH_KINDS), ceiling, {scope: [rel]}, cfg.ceiling_of,
                   ccn_limits=_records_of(result, ("ccn_limit",)), ccn_max_of=cfg.ccn_max_of)
    step_file = StepFile(path=rel, scope=scope, ceiling=ceiling, state="judged", reason=None)
    used_step = _step_used_in_result(rel, result, step_rows)
    return step_file, _collect_stop_functions(rel, result, unjoined, step_rows), used_step


def _judge_stop_with_store(
    store, latest: dict, root: Path, cfg, analyzed: list[tuple[str, str, int, list, Any]],
    step_rows: dict | None = None,
) -> tuple[dict[str, StepFile], tuple[StepFunction, ...], bool]:
    """Judge analyzed dirty files over fresh step coverage or `latest`'s coverage, matching `rescore --gate`."""
    records_by_file = {rel: (scope, list(records)) for rel, scope, _, records, _ in analyzed}
    paths = sorted(records_by_file)
    inv_rows, _ = _inventory_and_handles(paths, records_by_file)
    baseline = _baseline_rows(store, latest["id"], paths)
    lane_scopes = _lane_scopes(latest)
    rows, unjoined = _stop_overlay(store, latest, cfg, inv_rows, baseline, lane_scopes, {})
    rows, unjoined = _apply_stop_step_rows(rows, unjoined, step_rows)
    files: dict[str, StepFile] = {}
    functions: list[StepFunction] = []
    used_step = False
    for item in analyzed:
        step_file, found, file_used = _judge_stop_file_with_store(
            store, latest, root, cfg, item, inv_rows, baseline, lane_scopes, rows, unjoined, step_rows,
        )
        files[item[0]] = step_file
        functions.extend(found)
        used_step = used_step or file_used
    return files, tuple(functions), used_step


def _resolve_event_paths(event: StepEvent, session: str | None) -> tuple[tuple[str, ...], int]:
    """Explicit paths as given, or the working-tree walk when no paths were named."""
    if event.paths:
        return event.paths, 0
    return _walk_tree(event.cwd, session, shell=event.shell)


def _walk_root(cwd: Path) -> Path | None:
    """Active config root at or above `cwd` (ADR 0002 and ADR 0005), or None."""
    from .rootfind import find_root

    if not cwd.is_dir():
        return None
    root = find_root(Path(os.path.abspath(cwd)))
    return None if root is None or _sequencing(root) else root


def _find_git_top(start: Path) -> Path | None:
    """Nearest directory at or above `start` holding a `.git` file or directory."""
    from .rootfind import MAX_LEVELS

    for directory in [start, *start.parents][:MAX_LEVELS]:
        if (directory / ".git").exists():
            return directory
    return None


def _status_entries(root: Path) -> list:
    """One `git status --porcelain -z -uall` read, or [] when git cannot answer."""
    from .errors import GitError
    from .gitio import status_entries

    try:
        return status_entries(root)
    except GitError:
        return []


def _scored_suffixes() -> frozenset[str]:
    """Every lowercase extension `universe.LANGUAGE_EXTENSIONS` scores."""
    from .universe import LANGUAGE_EXTENSIONS

    return frozenset(ext.lower() for exts in LANGUAGE_EXTENSIONS.values() for ext in exts)


def _fresh(path: Path, cutoff: float) -> bool:
    """Whether `path` exists on disk with mtime inside the shell freshness window."""
    try:
        return path.stat().st_mtime >= cutoff
    except OSError:
        return False


def _walk_live(path: Path, cutoff: float | None, reader: SessionReader | None) -> bool:
    """Live on disk, and for shell events, fresh and not yet judged by this session."""
    if cutoff is None:
        return path.exists()
    return _fresh(path, cutoff) and not (reader is not None and reader.judged(path))


def _walk_configured(path: Path) -> bool:
    """Whether `path` sits under an active (non-sequencing) config root."""
    from .rootfind import find_root

    root = find_root(path.parent)
    return root is not None and not _sequencing(root)


def _walk_keep(path: Path, status: str, suffixes: frozenset[str],
               cutoff: float | None, reader: SessionReader | None) -> bool:
    """Whether one status entry is a live, scored, configured, unjudged candidate."""
    if "D" in status or path.suffix.lower() not in suffixes:
        return False
    return _walk_live(path, cutoff, reader) and _walk_configured(path)


def _shell_filters(session: str | None, shell: bool) -> tuple[float | None, SessionReader | None]:
    """Freshness cutoff and session reader for shell events, or (None, None) for turn events."""
    if not shell:
        return None, None
    reader = StepState.reader(session) if session is not None else None
    return time.time() - FRESH_WINDOW_SECONDS, reader


def _walk_matched(config_root: Path, top: Path, cutoff: float | None,
                  reader: SessionReader | None) -> list[str]:
    """Sorted relative paths of every changed, scored, configured file under `top`."""
    suffixes = _scored_suffixes()
    return sorted(
        rel for status, rel in _status_entries(config_root)
        if _walk_keep(top / rel, status, suffixes, cutoff, reader)
    )


def _walk_tree(cwd: Path, session: str | None, *, shell: bool) -> tuple[tuple[str, ...], int]:
    """Find config at or above `cwd`, read status once, filter, sort, and cap at 25."""
    config_root = _walk_root(cwd)
    if config_root is None:
        return (), 0
    top = _find_git_top(config_root) or config_root
    cutoff, reader = _shell_filters(session, shell)
    matched = _walk_matched(config_root, top, cutoff, reader)
    kept = tuple(os.path.abspath(top / rel) for rel in matched[:MAX_COMMAND_FILES])
    return kept, max(0, len(matched) - MAX_COMMAND_FILES)


def _max_step(
    judged: list[tuple[StepRoot, int | None, str, str | None, StepAnswerState | None]],
) -> int | None:
    ordinals = [item[1] for item in judged if item[1] is not None]
    return max(ordinals) if ordinals else None


def _first_store_reason(reasons: set[str]) -> str | None:
    for preferred in ("needs-migration", "unreadable", "missing"):
        if preferred in reasons:
            return preferred
    return None


def _pick_step_answer(answers: list[StepAnswerState]) -> StepAnswerState | None:
    by_state = {ans.state: ans for ans in reversed(answers)}
    for state in _ANSWER_PRIORITY:
        if state in by_state:
            return by_state[state]
    return None


def _merge_coverage_source(sources: set[str]) -> str:
    if "step" in sources:
        return "step"
    return "last_run" if "last_run" in sources else "none"


def _merge_coverage_state(
    judged: list[tuple[StepRoot, int | None, str, str | None, StepAnswerState | None]],
) -> tuple[str, str | None, StepAnswerState | None, dict[str, str] | None]:
    """Combine per-root coverage sources, store errors, step answers and commands."""
    sources = {item[2] for item in judged}
    reasons = {item[3] for item in judged if item[3] is not None}
    answers = [item[4] for item in judged if item[4] is not None]
    return (
        _merge_coverage_source(sources),
        _first_store_reason(reasons),
        _pick_step_answer(answers),
        _step_commands(bool(answers)),
    )


def _place_path(raw: str, cwd: Path) -> Path:
    """Resolve one typed path against `cwd` without touching git or resolving shares."""
    from .repopath import typed_path

    return Path(os.path.abspath(typed_path(raw, cwd)))


def _sequencing(root: Path) -> bool:
    """True mid-rebase, mid-merge or mid-cherry-pick."""
    git_dir = root / ".git"
    return any((git_dir / marker).exists() for marker in _SEQUENCING_MARKERS)


def _add_path(roots: dict[str, Path], files: dict[str, list[str]], raw: str, cwd: Path) -> None:
    """Place one path under its nearest active config root, deduplicating per root."""
    from .repopath import tracked_spelling
    from .rootfind import find_root

    path = _place_path(raw, cwd)
    root = find_root(path.parent)
    if root is None or _sequencing(root):
        return
    key = os.path.normcase(os.path.realpath(root))
    canonical = roots.setdefault(key, root)
    rel = tracked_spelling(canonical, path.relative_to(root).as_posix())
    bucket = files.setdefault(key, [])
    if rel not in bucket:
        bucket.append(rel)


def _group_by_root(raw_paths: tuple[str, ...], cwd: Path) -> list[tuple[Path, tuple[str, ...]]]:
    """Group edited paths under their nearest config root, in deterministic path order."""
    roots: dict[str, Path] = {}
    files: dict[str, list[str]] = {}
    for raw in raw_paths:
        _add_path(roots, files, raw, cwd)
    ordered = sorted(roots, key=lambda key: roots[key].as_posix())
    return [(roots[key], tuple(files[key])) for key in ordered]


def _config(root: Path):
    """Load `crapkit.toml` directly so unconfigured paths never open the snapshot store."""
    from .config import load_config_text
    from .repotext import repo_text

    return load_config_text(repo_text(root / "crapkit.toml", "crapkit.toml"), root=root)


def _collect_root_entries(
    root: Path, cfg, rels: tuple[str, ...], step_rows: dict,
) -> tuple[
    tuple[StepFile, ...], list[StepFunction], dict[str, dict[str, tuple[int, int, StepBounds]]],
    dict[str, str], dict[str, tuple[str, list]], bool,
]:
    files: list[StepFile] = []
    functions: list[StepFunction] = []
    live: dict[str, dict[str, tuple[int, int, StepBounds]]] = {}
    digests: dict[str, str] = {}
    records_by_file: dict[str, tuple[str, list]] = {}
    used_flags: list[bool] = []
    for rel in rels:
        step_file, found, live_map, raw, scope_recs, used_step = _judge_file_with_state(root, cfg, rel, step_rows)
        files.append(step_file)
        functions.extend(found)
        used_flags.append(used_step)
        if step_file.state == "judged":
            live[rel] = live_map
            if scope_recs is not None:
                records_by_file[rel] = scope_recs
        if raw is not None:
            digests[rel] = _sha256(raw)
    return tuple(files), functions, live, digests, records_by_file, any(used_flags)


def _judge_root(root: Path, rels: tuple[str, ...], session: str | None) -> tuple[
    StepRoot, int | None, str, str | None, StepAnswerState | None,
]:
    """Judge every path under one config root, applying fresh step coverage, session history and last-run coverage."""
    cfg = _config(root)
    step_rows, step_answer = _step_delivery_for(root, cfg)
    files, functions, live, digests, records_by_file, used_step = _collect_root_entries(
        root, cfg, rels, step_rows,
    )
    final_fns, step_num = _apply_session(root, session, files, functions, live, digests)
    enriched, cov_source, store_reason = _finalize_end_coverage(
        root, cfg, final_fns, records_by_file, step_rows, used_step,
    )
    step_root = StepRoot(root=root.as_posix(), files=files, functions=enriched)
    return step_root, step_num, cov_source, store_reason, step_answer


def _judged_paths(files: tuple[StepFile, ...]) -> tuple[str, ...]:
    return tuple(item.path for item in files if item.state == "judged")


def _state_doc(session: str, files: dict[str, str], steps: list[dict[str, Any]],
               prev: dict[str, Any]) -> dict[str, Any]:
    doc = {"version": STATE_VERSION, "session": session, "files": files, "steps": steps}
    if prev.get("stop_blocked") is True:
        doc["stop_blocked"] = True
    return doc


def _apply_session(root: Path, session: str | None, files: tuple[StepFile, ...],
                   functions: list[StepFunction], live: dict[str, dict[str, tuple[int, int]]],
                   digests: dict[str, str]) -> tuple[tuple[StepFunction, ...], int | None]:
    """Update per-session state under `root` and attach step-relative history."""
    judged_paths = _judged_paths(files)
    if session is None or (not judged_paths and not digests):
        return tuple(functions), None
    state = StepState(root, session)
    doc = state.load()
    merged_files = {**doc["files"], **digests}
    if not judged_paths:
        state.save(_state_doc(session, merged_files, doc["steps"], doc))
        return tuple(functions), None
    return _advance_session(state, doc, merged_files, judged_paths, functions, live)


def _advance_session(state: StepState, doc: dict[str, Any], merged_files: dict[str, str],
                     judged_paths: tuple[str, ...], functions: list[StepFunction],
                     live: dict[str, dict[str, tuple[int, int]]]) -> tuple[tuple[StepFunction, ...], int]:
    """Compute history against previous steps, append this step, and persist."""
    prev_steps = doc["steps"]
    next_step = prev_steps[-1]["step"] + 1 if prev_steps else 1
    prev_by_path = {path: _last_for_path(prev_steps, path) for path in judged_paths}
    annotated = [_with_history(fn, prev_by_path.get(fn.path)) for fn in functions]
    recovered = _back_under_rows(judged_paths, prev_by_path, annotated, live)
    entry = {"step": next_step, "paths": list(judged_paths), "functions": _state_rows(annotated)}
    kept = [*prev_steps, entry][-MAX_STEPS:]
    state.save(_state_doc(state.session, merged_files, kept, doc))
    return tuple([*annotated, *recovered]), next_step


def _last_for_path(steps: list[dict[str, Any]], path: str) -> tuple[int, dict[str, dict[str, Any]]] | None:
    """Most recent step entry that judged `path`, mapped by function handle."""
    for entry in reversed(steps):
        if path in entry["paths"]:
            by_handle = {fn["handle"]: fn for fn in entry["functions"] if fn["path"] == path}
            return entry["step"], by_handle
    return None


def _with_history(fn: StepFunction,
                  previous: tuple[int, dict[str, dict[str, Any]]] | None) -> StepFunction:
    """Attach `StepHistory` to one current finding relative to `previous`."""
    if fn.finding not in _ADVISORY_FINDINGS or previous is None:
        return fn
    prev_step, by_handle = previous
    old = by_handle.get(fn.handle)
    if old is None:
        return fn
    was = StepWas(ccn=old["ccn"], step=prev_step)
    status = "same" if fn.ccn == old["ccn"] else "changed"
    return _replace_history(fn, StepHistory(status=status, was=was))


def _replace_history(fn: StepFunction, history: StepHistory) -> StepFunction:
    return replace(fn, history=history)


def _back_under_rows(judged_paths: tuple[str, ...],
                     prev_by_path: dict[str, tuple[int, dict[str, dict[str, Any]]] | None],
                     current: list[StepFunction],
                     live: dict[str, dict[str, tuple[int, int, StepBounds]]]) -> list[StepFunction]:
    """Functions that had an advisory finding on the previous step for their file and do not now."""
    active = {(fn.path, fn.handle) for fn in current if fn.finding in _ADVISORY_FINDINGS}
    rows: list[StepFunction] = []
    for path in judged_paths:
        previous = prev_by_path.get(path)
        if previous is None:
            continue
        rows.extend(_path_back_under(path, previous, active, live.get(path, {})))
    return rows


def _path_back_under(path: str, previous: tuple[int, dict[str, dict[str, Any]]],
                     active: set[tuple[str, str]],
                     live_map: dict[str, tuple[int, int, StepBounds]]) -> list[StepFunction]:
    prev_step, by_handle = previous
    rows: list[StepFunction] = []
    for handle, old in by_handle.items():
        if (path, handle) not in active:
            line, ccn, bounds = live_map.get(handle, (old["line"], 0, StepBounds(0.0, 0.0)))
            rows.append(StepFunction(
                path=path, line=line, handle=handle, ccn=ccn, finding="back_under",
                history=StepHistory(status="back_under", was=StepWas(ccn=old["ccn"], step=prev_step)),
                crap_bounds=bounds,
            ))
    return rows


def _state_rows(functions: list[StepFunction]) -> list[dict[str, Any]]:
    return [{"path": fn.path, "handle": fn.handle, "line": fn.line,
             "ccn": fn.ccn, "finding": fn.finding}
            for fn in functions if fn.finding in _ADVISORY_FINDINGS]


def _judge_file(root: Path, cfg, rel: str) -> tuple[StepFile, tuple[StepFunction, ...]]:
    """Judge one file under `root` through the gate module."""
    step_file, found, _, _, _, _ = _judge_file_with_state(root, cfg, rel)
    return step_file, found


def _judge_file_with_state(root: Path, cfg, rel: str, step_rows: dict | None = None) -> tuple[
    StepFile, tuple[StepFunction, ...], dict[str, tuple[int, int, StepBounds]],
    bytes | None, tuple[str, list] | None, bool,
]:
    """Judge one file under `root`, returning live bounds, raw bytes, scope records and step-row use."""
    from .universe import assign_files, claimed_unreadable

    claimed = claimed_unreadable([rel], cfg)
    if claimed:
        return _refused_name(cfg, *claimed[0]), (), {}, None, None, False
    if not (root / rel).exists():
        return StepFile(path=rel, scope=None, ceiling=None, state="skipped", reason="deleted"), (), {}, None, None, False
    in_scope = assign_files([rel], cfg)
    if not any(in_scope.values()):
        return StepFile(path=rel, scope=None, ceiling=None, state="skipped", reason="unscoped"), (), {}, None, None, False
    return _judge_scoped(root, cfg, in_scope, rel, step_rows)


def _refused_name(cfg, path: str, scope: str) -> StepFile:
    """Gate refusal for a claimed file whose name git gives in bytes that are not UTF-8."""
    from .gate import WHOLE, ChangedFile, UnreadableName, judge
    from .gitpaths import shown
    from .keys import MarkIndex

    result = judge([ChangedFile(path, WHOLE, UnreadableName(path, scope))], cfg.ceiling_of,
                   lambda: MarkIndex(()))
    name = result.unreadable_name[0]
    return StepFile(path=shown(name.path), scope=name.scope,
                    ceiling=cfg.ceiling_of(name.scope), state="unreadable_name",
                    reason=_UNREADABLE_NAME_REASON)


def _judge_scoped(root: Path, cfg, in_scope: dict, rel: str, step_rows: dict | None = None) -> tuple[
    StepFile, tuple[StepFunction, ...], dict[str, tuple[int, int, StepBounds]],
    bytes | None, tuple[str, list] | None, bool,
]:
    """Read diff, source and marks for one in-scope file and judge it with `gate.judge`."""
    from .gate import judge
    from .invariants import check_advisory

    scope = next(name for name, paths in in_scope.items() if paths)
    ceiling = cfg.ceiling_of(scope)
    records, raw, ranges = _read(root, rel)
    if isinstance(ranges, _Unknown):
        return StepFile(path=rel, scope=scope, ceiling=ceiling, state="unread", reason=ranges.reason), (), {}, None, None, False
    change = _change(cfg, scope, rel, records, ranges, step_rows)
    result = judge([change], cfg.ceiling_of,
                   lambda: _marks_for(root / cfg.ratchet_file, rel, records),
                   _base_ccn(root, ranges), ccn_max=cfg.ccn_max_of)
    check_advisory(_records_of(result, _BREACH_KINDS), ceiling, in_scope, cfg.ceiling_of,
                   ccn_limits=_records_of(result, ("ccn_limit",)), ccn_max_of=cfg.ccn_max_of)
    step_file, found = _file_outcome(rel, scope, ceiling, result, step_rows)
    if step_file.state != "judged":
        return step_file, found, {}, raw, None, False
    used_step = _step_used_in_result(rel, result, step_rows)
    return step_file, found, _live_map(records, change.content), raw, (scope, list(records)), used_step


def _step_bounds(bound) -> StepBounds:
    return StepBounds(low=float(bound.low), high=float(bound.high))


def _live_map(records, gate_fns) -> dict[str, tuple[int, int, StepBounds]]:
    """Map each analyzed function's ratchet key in a judged file to `(start, ccn, bounds)`."""
    if not isinstance(records, (list, tuple)) or not records:
        return {}
    from .keys import key_names, key_of

    names = key_names(records)
    return {
        key_of(names, rec)[1]: (rec.start, rec.ccn, _step_bounds(fn.bound))
        for rec, fn in zip(records, gate_fns)
    }


def _file_outcome(rel: str, scope: str, ceiling: int,
                  result, step_rows: dict | None = None) -> tuple[StepFile, tuple[StepFunction, ...]]:
    """Map one `gate.GateResult` to its `StepFile` and ordered `StepFunction` rows."""
    if result.unread:
        return (StepFile(path=rel, scope=scope, ceiling=ceiling, state="unread",
                         reason=result.unread[0].reason), ())
    return (StepFile(path=rel, scope=scope, ceiling=ceiling, state="judged", reason=None),
            _collect_functions(rel, result, step_rows))


def _partition_step_breaches(rel: str, breaches, step_rows: dict) -> tuple[list, list]:
    hit, miss = [], []
    for breach in breaches:
        (hit if _step_row(step_rows, rel, breach.function.record) is not None else miss).append(breach)
    return hit, miss


def _promoted_step_breaches(rel: str, result, step_rows: dict | None) -> tuple[list, list]:
    """Split unproven/unproven_rise into step-measured marked rises and remaining unproven rises."""
    if not step_rows:
        return [], list(result.unproven_rise)
    promoted, _ = _partition_step_breaches(rel, (*result.unproven, *result.unproven_rise), step_rows)
    _, remaining = _partition_step_breaches(rel, result.unproven_rise, step_rows)
    return promoted, remaining


def _collect_functions(rel: str, result, step_rows: dict | None = None) -> tuple[StepFunction, ...]:
    """Ordered function findings: over_ceiling, marked_rise, unproven_rise, then carried."""
    promoted, remaining_unproven = _promoted_step_breaches(rel, result, step_rows)
    groups = (
        ("over_ceiling", result.over_ceiling),
        ("ccn_limit", result.ccn_limit),
        ("marked_rise", (*result.marked_rise, *promoted)),
        ("unproven_rise", remaining_unproven),
        ("carried", result.carried),
    )
    rows: list[StepFunction] = []
    for kind, items in groups:
        breaches = sorted(items, key=_breach_order)
        rows.extend(_step_function(rel, kind, breach, step_rows) for breach in breaches)
    return tuple(rows)


def _breach_order(breach) -> tuple[int, int, str]:
    rec = breach.function.record
    return (-rec.ccn, rec.start, breach.key_name)


def _step_function(rel: str, kind: str, breach, step_rows: dict | None = None) -> StepFunction:
    rec = breach.function.record
    fn = StepFunction(
        path=rel,
        line=rec.start,
        handle=breach.key_name,
        ccn=rec.ccn,
        finding=kind,
        mark=getattr(breach, "mark", None),
        base_ccn=getattr(breach, "base_ccn", None) if kind == "unproven_rise" else None,
        carried_from=getattr(breach, "carried_from", None),
        mark_ambiguity=getattr(breach, "mark_ambiguity", None) if kind == "over_ceiling" else None,
        crap_bounds=_step_bounds(breach.function.bound),
        ccn_max=getattr(breach, "ccn_max", None),
    )
    return _maybe_apply_step(fn, step_rows, rel, rec)


def _records_of(result, kinds: tuple[str, ...]) -> list:
    return [breach.function.record for kind in kinds for breach in getattr(result, kind)]


def _has_advice(roots: tuple[StepRoot, ...]) -> bool:
    return any(_root_has_advice(root) for root in roots)


def _is_visible_advice(fn: StepFunction) -> bool:
    if fn.finding == "back_under":
        return True
    return fn.finding in _ADVISORY_FINDINGS and fn.history.status != "same"


def _root_has_advice(root: StepRoot) -> bool:
    return any(_is_visible_advice(fn) for fn in root.functions)


def _has_unjudged(roots: tuple[StepRoot, ...]) -> bool:
    return any(_root_has_unjudged(root) for root in roots)


def _root_has_unjudged(root: StepRoot) -> bool:
    return any(item.state in ("unread", "unreadable_name") for item in root.files)


def _outcome(roots: tuple[StepRoot, ...]) -> str:
    """Step-level outcome: advice when any function needs action, else unjudged, else silent."""
    if _has_advice(roots):
        return "advice"
    return "unjudged" if _has_unjudged(roots) else "silent"


class _Unknown:
    """Change set git could not report, carrying git's error."""

    __slots__ = ("reason",)

    def __init__(self, reason: str) -> None:
        self.reason = reason


def _read(root: Path, rel: str) -> tuple[Any, bytes | None, Any]:
    """Start `git diff HEAD` before importing lizard so git runs alongside analysis."""
    from .errors import GitError
    from .gitio import SourcePatch

    try:
        diff = SourcePatch(root, "HEAD", paths=(rel,))
    except GitError as exc:
        records, raw = _records_with_bytes(root / rel, rel)
        return records, raw, _without_diff(root, rel, exc)
    try:
        records, raw = _records_with_bytes(root / rel, rel)
        return records, raw, _changed(root, rel, diff)
    finally:
        diff.close()


def _records(path: Path, rel: str):
    """Function records off the working tree, or `UnanalyzableFile` when unreadable."""
    return _records_with_bytes(path, rel)[0]


def _records_with_bytes(path: Path, rel: str) -> tuple[Any, bytes | None]:
    """Function records and raw bytes off the working tree, or `UnanalyzableFile` when unreadable."""
    from .analyze import analyze_source, decode_source
    from .merge import UnanalyzableFile

    try:
        raw = path.read_bytes()
    except OSError as exc:
        return UnanalyzableFile(f"{rel}: {exc.strerror or exc}"), None
    return analyze_source(rel, decode_source(raw), note=False), raw


def _changed(root: Path, rel: str, diff):
    """Changed line ranges against HEAD, None for whole-file judging, or `_Unknown` on git error."""
    from .errors import GitError

    try:
        text = diff.result()
    except GitError as exc:
        return _without_diff(root, rel, exc)
    if text.strip():
        from .diffparse import worktree_ranges

        return worktree_ranges(text, root).get(rel, [])
    return _empty_diff(root, rel)


def _without_diff(root: Path, rel: str, exc) -> None | _Unknown:
    """When HEAD resolves, report git's error; before the first commit, judge the file whole."""
    from .gitio import head_resolves

    if head_resolves(root):
        return _Unknown(f"git diff HEAD -- {rel}: {_git_said(exc, root)}")
    return None


def _git_said(exc, root: Path) -> str:
    text = str(exc)
    return text.partition(f" failed in {root}: ")[2] or text


def _empty_diff(root: Path, rel: str):
    """Empty diff against HEAD: [] when tracked (unchanged), None when untracked, or `_Unknown`."""
    from .errors import GitError
    from .gitio import is_tracked

    try:
        return [] if is_tracked(root, rel) else None
    except GitError as exc:
        return _Unknown(f"git ls-files -- {rel}: {_git_said(exc, root)}")


def _gate_fns_with_step(records: list, scope: str, cfg, rel: str, step_rows: dict | None):
    """Build gate functions, substituting fresh step-coverage CRAP bounds when present."""
    from .gate import CrapBound, Function
    from .hook import gate_functions

    fns = gate_functions(records, scope, cfg)
    if not step_rows:
        return fns
    out = []
    for fn in fns:
        hit = _step_row(step_rows, rel, fn.record)
        if hit is None:
            out.append(fn)
        else:
            out.append(Function(fn.long_name, fn.start, fn.end,
                                CrapBound(fn.record.ccn, hit.crap),
                                fn.scope, fn.occurrence, fn.record))
    return tuple(out)


def _change(cfg, scope: str, rel: str, records, ranges, step_rows: dict | None = None):
    """Build one `gate.ChangedFile` with fresh step coverage or the hook's CrapBound."""
    from .gate import WHOLE, ChangedFile, Unread

    spans = WHOLE if ranges is None else ranges
    reason = getattr(records, "reason", None)
    if reason is not None:
        return ChangedFile(rel, spans, Unread(rel, reason))
    return ChangedFile(rel, spans, _gate_fns_with_step(records, scope, cfg, rel, step_rows))


def _base_ccn(root: Path, ranges):
    """HEAD ccn fetch for unproven functions; whole-file runs have no HEAD copy."""
    if ranges is None:
        return dict.fromkeys
    from .hook import ccn_at

    return lambda keys: ccn_at(root, "HEAD", keys)


def _marks_for(marks_path: Path, rel: str, records=()):
    """Parse only `rel`'s mark lines and format comments into `gate.Marks`."""
    from .gate import Marks
    from .repotext import marks_text

    if not marks_path.is_file():
        return Marks((), False)
    text = _file_lines(marks_text(marks_path.read_bytes()), rel)
    return Marks(*_proved_entries(text, records))


def _file_lines(text: str, rel: str) -> str:
    """Format comments and every mark line naming `rel`, including `@crapkit-record-v1` lines."""
    from .records import record_lines

    prefix = rel + "\t"
    return "\n".join(line for line in record_lines(text) if line.startswith(prefix)
                     or (line.startswith(("#", "@")) and _carries(line, rel)))


def _carries(line: str, rel: str) -> bool:
    from .ratchet import comment_line

    if line.startswith("#"):
        return comment_line(line)
    return _names(line, rel)


def _names(line: str, rel: str) -> bool:
    from .records import decode_record

    try:
        return decode_record(line)[:1] == [rel]
    except ValueError:
        return False


def _proved_entries(text: str, records) -> tuple[list, bool]:
    """Parsed mark entries and whether key identity is proved (`version != 0`)."""
    from .ratchet import checked_key_version, read_ratchet

    entries = read_ratchet(text)[0]
    try:
        version = checked_key_version(text, records, entries=entries)
    except ValueError:
        return [], False
    return entries, version != 0


# --- last-run coverage overlay ------------------------------------------------


def _overlay_last_run(
    root: Path, cfg, functions: tuple[StepFunction, ...],
    records_by_file: dict[str, tuple[str, list]],
) -> tuple[tuple[StepFunction, ...], str, str | None]:
    """Overlay the last trusted run's coverage onto `functions` via a read-only store open."""
    if not functions:
        return functions, "none", None
    from .store import SnapshotStore, StoreUnavailable, default_baseline

    try:
        store = SnapshotStore.read_only(root / ".crapkit" / "crap.sqlite")
    except StoreUnavailable as exc:
        return functions, "none", exc.reason
    with closing(store):
        latest = default_baseline(store)
        if latest is None:
            return functions, "none", None
        scored_map = _scored_overlay_map(store, latest, cfg, functions, records_by_file)
    return tuple(_apply_scored(fn, scored_map.get((fn.path, fn.handle))) for fn in functions), "last_run", None


def _apply_scored(fn: StepFunction, hit: tuple[float, float] | None) -> StepFunction:
    return fn if hit is None else replace(fn, crap=hit[0], cov=hit[1], crap_bounds=None)


def _record_identity(rel: str, rec) -> tuple[str, str, int, int, int]:
    return (rel, rec.long_name, rec.start, rec.occurrence, rec.end)


def _inventory_and_handles(
    paths: list[str], records_by_file: dict[str, tuple[str, list]],
) -> tuple[list, dict[tuple[str, str, int, int, int], str]]:
    """Build inventory rows for `paths` and map each record's identity to its ratchet handle."""
    from .keys import key_names, key_of
    from .snapshot import build_inventory_rows

    by_scope: dict[str, list] = {}
    handle_of: dict[tuple[str, str, int, int, int], str] = {}
    for rel in paths:
        scope, records = records_by_file[rel]
        by_scope.setdefault(scope, []).extend(records)
        names = key_names(records)
        for rec in records:
            handle_of[_record_identity(rel, rec)] = key_of(names, rec)[1]
    return build_inventory_rows(by_scope), handle_of


def _carried_old_names(functions: tuple[StepFunction, ...]) -> dict[tuple[str, str], str]:
    from .keys import split_ordinal

    return {(fn.path, fn.handle): split_ordinal(fn.carried_from)[0]
            for fn in functions if fn.carried_from is not None}


def _rename_for_carry(row, handle_of: dict, carried: dict[tuple[str, str], str]):
    handle = handle_of[_record_identity(row.path, row)]
    old = carried.get((row.path, handle))
    return row if old is None else row._replace(long_name=old)


def _baseline_rows(store, run_id: int, paths: list[str]) -> list:
    rows = [r for path in paths for r in store.read_scored_file(run_id, path)]
    rows.sort(key=lambda r: (r.scope, r.path, r.start, r.end, r.long_name))
    return rows


def _lane_scopes(latest: dict) -> set[str]:
    return {s for prov in latest["lanes"].values() for s in prov.get("scopes", ())}


def _joined_scores(inv_rows: list, scored: list, unjoined: set, handle_of: dict) -> dict[tuple[str, str], tuple[float, float]]:
    from .score import unjoined as unjoined_flag

    out: dict[tuple[str, str], tuple[float, float]] = {}
    for orig, row in zip(inv_rows, scored):
        if row not in unjoined and not unjoined_flag(row.flag):
            out[(orig.path, handle_of[_record_identity(orig.path, orig)])] = (row.crap, row.cov)
    return out


def _scored_overlay_map(
    store, latest: dict, cfg, functions: tuple[StepFunction, ...],
    records_by_file: dict[str, tuple[str, list]],
) -> dict[tuple[str, str], tuple[float, float]]:
    """Map `(path, handle)` to `(crap, cov)` for every joined function in `latest`."""
    from .score import overlay_stale_coverage

    paths = sorted({fn.path for fn in functions if fn.path in records_by_file})
    inv_rows, handle_of = _inventory_and_handles(paths, records_by_file)
    carried = _carried_old_names(functions)
    renamed = [_rename_for_carry(r, handle_of, carried) for r in inv_rows]
    unjoined: set = set()
    scored = overlay_stale_coverage(
        renamed, _baseline_rows(store, latest["id"], paths),
        lane_scopes=_lane_scopes(latest), target=cfg.target, scope_targets=cfg.scope_targets,
        cc_only_scopes=cfg.coverage_optional_scopes, baseline_run_id=latest["id"],
        unjoined=unjoined,
    )
    return _joined_scores(inv_rows, scored, unjoined, handle_of)


# --- mission-6 step-coverage answer overlay -----------------------------------


def _step_commands(has_template: bool) -> dict[str, str] | None:
    """`commands` carrying `step_coverage` spelled through `invocation._self`, or None."""
    return {"step_coverage": f"{_invocation_cmd()} step-coverage"} if has_template else None


def _read_step_delivery(root: Path):
    """Read mission-6's recorded answer lazily so repos without templates never import it."""
    from . import step_coverage

    delivery = step_coverage.last_answer(root)
    return delivery, StepAnswerState(delivery.state, delivery.moved_files, delivery.git_error)


_StepRows = dict[tuple[str, int, str], Any]


def _step_delivery_for(root: Path, cfg) -> tuple[_StepRows, StepAnswerState | None]:
    """Read fresh step-coverage rows indexed by `(path, line, name)`, or empty map + state."""
    if not cfg.step_coverage:
        return {}, None
    delivery, state = _read_step_delivery(root)
    if delivery.state == "fresh" and delivery.answer is not None:
        return {(row.path, row.line, row.function): row for row in delivery.answer.rows}, state
    return {}, state


def _step_row(step_rows: _StepRows | None, rel: str, rec) -> Any:
    return step_rows.get((rel, rec.start, rec.long_name)) if step_rows else None


def _fn_step_row(step_rows: _StepRows, fn: StepFunction) -> Any:
    if not step_rows:
        return None
    from .keys import split_ordinal

    return step_rows.get((fn.path, fn.line, split_ordinal(fn.handle)[0]))


def _apply_step_row(fn: StepFunction, row) -> StepFunction:
    return replace(
        fn,
        crap=row.crap,
        cov=row.cov,
        crap_bounds=None,
        uncovered_changed_lines=row.uncovered_changed_lines,
        loaded=row.loaded,
    )


def _maybe_apply_step(fn: StepFunction, step_rows: dict | None, rel: str, rec) -> StepFunction:
    hit = _step_row(step_rows, rel, rec)
    return fn if hit is None else _apply_step_row(fn, hit)


def _step_used_in_result(rel: str, result, step_rows: dict | None) -> bool:
    if not step_rows:
        return False
    for kind in _BREACH_KINDS:
        for breach in getattr(result, kind):
            if _step_row(step_rows, rel, breach.function.record) is not None:
                return True
    return False


def _apply_stop_step_rows(rows: list, unjoined: set, step_rows: dict | None) -> tuple[list, set]:
    """Replace last-run coverage with fresh step-coverage rows before `gate.judge` runs."""
    if not step_rows:
        return rows, unjoined
    out = []
    kept_unjoined = set(unjoined)
    for row in rows:
        hit = _step_row(step_rows, row.path, row)
        if hit is None:
            out.append(row)
        else:
            kept_unjoined.discard(row)
            out.append(row._replace(cov=hit.cov, crap=hit.crap, flag="measured"))
    return out, kept_unjoined


def _enrich_with_step_rows(functions: tuple[StepFunction, ...], step_rows: dict) -> tuple[StepFunction, ...]:
    if not step_rows:
        return functions
    out = []
    for fn in functions:
        hit = _fn_step_row(step_rows, fn) if fn.loaded is None else None
        out.append(fn if hit is None else _apply_step_row(fn, hit))
    return tuple(out)


def _last_run_map(
    root: Path, cfg, unmatched: tuple[StepFunction, ...],
    records_by_file: dict[str, tuple[str, list]],
) -> dict[tuple[str, str], StepFunction]:
    overlaid, _, _ = _overlay_last_run(root, cfg, unmatched, records_by_file)
    return {(fn.path, fn.handle): fn for fn in overlaid}


def _merge_step_and_last_run(
    root: Path, cfg, functions: tuple[StepFunction, ...],
    records_by_file: dict[str, tuple[str, list]],
) -> tuple[StepFunction, ...]:
    unmatched = tuple(fn for fn in functions if fn.loaded is None)
    if not unmatched:
        return functions
    by_key = _last_run_map(root, cfg, unmatched, records_by_file)
    return tuple(fn if fn.loaded is not None else by_key[(fn.path, fn.handle)] for fn in functions)


def _finalize_end_coverage(
    root: Path, cfg, functions: tuple[StepFunction, ...],
    records_by_file: dict[str, tuple[str, list]],
    step_rows: dict, used_step: bool,
) -> tuple[tuple[StepFunction, ...], str, str | None]:
    """Apply step rows to session-added rows and overlay last-run coverage on any remainder."""
    if not functions:
        return functions, ("step" if used_step else "none"), None
    enriched = _enrich_with_step_rows(functions, step_rows)
    if not any(fn.loaded is not None for fn in enriched):
        return _overlay_last_run(root, cfg, enriched, records_by_file)
    return _merge_step_and_last_run(root, cfg, enriched, records_by_file), "step", None


# --- pure step packet renderer ------------------------------------------------


def _render_end_packet(doc: dict[str, Any]) -> str:
    """Render an `end` step result into a bounded packet, or '' when silent."""
    if doc.get("outcome") == "silent":
        return ""
    cap = int(doc.get("cap_bytes", CAP_BYTES))
    visible, ceilings, unjudged = _packet_parts(doc)
    if not visible and not unjudged:
        return ""
    if not visible:
        return _render_unjudged_packet(unjudged, cap, _omitted_files_lines(doc))
    return _render_advice_packet(doc, visible, ceilings, unjudged, cap)


def render_text(result: StepResult | dict[str, Any]) -> str:
    """Render a step result JSON object into the bounded step packet text.

    Pure over the result JSON: opens no file, starts no process and reads no
    store. Orders changed functions highest CRAP first, drops rows once the
    packet would pass `cap_bytes`, counts omitted rows, and prints its own
    UTF-8 byte length.
    """
    doc = result.to_dict() if isinstance(result, StepResult) else result
    if doc.get("event") == "start":
        return doc.get("notice") or ""
    return _render_end_packet(doc)


def _invocation_cmd() -> str:
    from .invocation import _self

    return _self()


def _doc_fn_visible(fn: dict[str, Any]) -> bool:
    finding = fn.get("finding")
    if finding == "back_under":
        return True
    status = (fn.get("history") or {}).get("status", "new")
    return finding in _ADVISORY_FINDINGS and status != "same"


def _packet_sort_key(fn: dict[str, Any]) -> tuple[float, int, str, int, str]:
    crap = fn.get("crap")
    bounds = fn.get("crap_bounds")
    score = float(crap) if crap is not None else (
        float(bounds["high"]) if bounds is not None else float(fn["ccn"])
    )
    return (-score, -int(fn["ccn"]), str(fn["path"]), int(fn["line"]), str(fn["handle"]))


def _packet_parts(doc: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, int], list[dict[str, Any]]]:
    """Collect visible function rows (highest CRAP first), file ceilings, and unjudged files."""
    visible: list[dict[str, Any]] = []
    ceilings: dict[str, int] = {}
    unjudged: list[dict[str, Any]] = []
    for root in doc.get("roots", ()):
        _collect_root_files(root, ceilings, unjudged)
        visible.extend(fn for fn in root.get("functions", ()) if _doc_fn_visible(fn))
    visible.sort(key=_packet_sort_key)
    return visible, ceilings, unjudged


def _collect_root_files(
    root: dict[str, Any], ceilings: dict[str, int], unjudged: list[dict[str, Any]],
) -> None:
    for item in root.get("files", ()):
        if item.get("ceiling") is not None:
            ceilings.setdefault(item["path"], int(item["ceiling"]))
        if item.get("state") in ("unread", "unreadable_name"):
            unjudged.append(item)


def _place_suffix(items: list[dict[str, Any]]) -> str:
    paths = sorted({fn["path"] for fn in items})
    return f" in {paths[0]}" if len(paths) == 1 else f" across {len(paths)} files"


_HEAD_PHRASES = (
    ("marked_rise", "marked function(s) rose past their ratchet mark"),
    ("unproven_rise", "marked function(s) rose in ccn and may pass their ratchet mark"),
)


def _of_kind(visible: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    return [fn for fn in visible if fn["finding"] == kind]


def _packet_head(visible: list[dict[str, Any]], ceilings: dict[str, int]) -> str:
    """Advisory head line, opening with `head_line` for unmarked ceiling breaches."""
    over = _of_kind(visible, "over_ceiling")
    if over:
        ceiling = ceilings.get(over[0]["path"], 0)
        return f"{head_line(len(over), ceiling)}{_place_suffix(over)}"
    limits = _of_kind(visible, "ccn_limit")
    if limits:
        return f"crapkit advisory: {len(limits)} function(s) over ccn_max {limits[0].get('ccn_max', 0)}{_place_suffix(limits)}"
    for kind, phrase in _HEAD_PHRASES:
        items = _of_kind(visible, kind)
        if items:
            return f"crapkit advisory: {len(items)} {phrase}{_place_suffix(items)}"
    return f"crapkit advisory: {len(visible)} function(s) back under ceiling{_place_suffix(visible)}"


def _row_ccn(fn: dict[str, Any]) -> str:
    if fn.get("ccn_max") is not None:
        return f"{fn['ccn']} > ccn_max {fn['ccn_max']}"
    if fn.get("finding") != "unproven_rise":
        return str(fn["ccn"])
    before = "new" if fn.get("base_ccn") is None else fn["base_ccn"]
    return f"{before} -> {fn['ccn']}"


def _row_score(fn: dict[str, Any]) -> str:
    crap, cov = fn.get("crap"), fn.get("cov")
    if crap is not None and cov is not None:
        return f"cov {cov:.0%}  crap {crap:.1f}"
    bounds = fn.get("crap_bounds")
    if bounds is not None:
        return f"crap {bounds['low']:.1f}..{bounds['high']:.1f}"
    return ""


def _row_mark(fn: dict[str, Any]) -> str:
    mark = fn.get("mark")
    if mark is None:
        return ""
    carried = "" if fn.get("carried_from") is None else f" (carried from {fn['carried_from']})"
    return f"  mark {mark:.4f}{carried}"


def _row_history(fn: dict[str, Any]) -> str:
    hist = fn.get("history") or {}
    status, was = hist.get("status", "new"), hist.get("was")
    if was is None:
        if status == "new":
            return "  new"
        return "  back under" if status == "back_under" else ""
    if status == "back_under":
        return f"  back under (was {was['ccn']} at step {was['step']})"
    return f"  was {was['ccn']} at step {was['step']}"


def _step_detail_line(fn: dict[str, Any]) -> str | None:
    """Per-function step-coverage note: unloaded file and/or uncovered changed lines."""
    parts: list[str] = []
    if fn.get("loaded") is False:
        parts.append("no test loads this file")
    uncovered = fn.get("uncovered_changed_lines")
    if uncovered:
        parts.append("changed lines no test ran: " + ",".join(map(str, uncovered)))
    return f"    {'; '.join(parts)}" if parts else None


def _format_row(fn: dict[str, Any]) -> tuple[str, ...]:
    score = _row_score(fn)
    mid = f"  {score}" if score else ""
    lines = [f"  ccn {_row_ccn(fn)}{mid}  {fn['path']}:{fn['line']}  "
             f"{fn['handle']}{_row_mark(fn)}{_row_history(fn)}"]
    ambiguity = fn.get("mark_ambiguity")
    if ambiguity is not None:
        lines.append(f"    {ambiguity}")
    detail = _step_detail_line(fn)
    if detail is not None:
        lines.append(detail)
    return tuple(lines)


_MAX_MOVED_SHOWN = 3
_MAX_GIT_ERROR_BYTES = 160
_SIMPLE_ANSWER_LINES = {
    "expired": "step-coverage: last answer expired (run `{cmd}`)",
    "none": "step-coverage: no answer (run `{cmd}`)",
}


def _moved_summary(files: list[str]) -> str:
    shown = files[:_MAX_MOVED_SHOWN]
    extra = len(files) - len(shown)
    joined = ", ".join(shown)
    return f"{joined}, and {extra} more" if extra > 0 else joined


def _moved_answer_line(answer: dict[str, Any], step_cmd: str) -> str:
    names = _moved_summary(list(answer.get("moved_files") or ()))
    detail = f"moved: {names}; run `{step_cmd}`" if names else f"run `{step_cmd}`"
    return f"step-coverage: answer is for an earlier tree ({detail})"


def _unknown_answer_line(answer: dict[str, Any], step_cmd: str) -> str:
    raw = str(answer.get("git_error") or "git error")
    err = raw if len(raw.encode("utf-8")) <= _MAX_GIT_ERROR_BYTES else _truncate_utf8(raw, _MAX_GIT_ERROR_BYTES)
    return f"step-coverage: answer could not be checked ({err}; run `{step_cmd}`)"


def _step_answer_line(answer: dict[str, Any], step_cmd: str) -> str:
    state = answer.get("state")
    if state == "moved":
        return _moved_answer_line(answer, step_cmd)
    if state == "unknown":
        return _unknown_answer_line(answer, step_cmd)
    return _SIMPLE_ANSWER_LINES.get(state, "step-coverage: run `{cmd}`").format(cmd=step_cmd)


def _step_cmd(doc: dict[str, Any], cmd: str) -> str:
    commands = doc.get("commands")
    found = commands.get("step_coverage") if isinstance(commands, dict) else None
    return found or f"{cmd} step-coverage"


def _last_run_coverage_line(doc: dict[str, Any], visible: list[dict[str, Any]], cmd: str) -> str:
    if doc.get("coverage_source") == "last_run":
        if any(fn.get("crap") is None for fn in visible):
            return "coverage: last run (functions absent from it show CRAP bounds)"
        return "coverage: last run"
    store = doc.get("store")
    if store == "needs-migration":
        return f"coverage: none (store needs migration; run `{cmd} coverage`)"
    if store == "unreadable":
        return f"coverage: none (store unreadable; run `{cmd} coverage`)"
    return f"coverage: none (run `{cmd} coverage` for CRAP with coverage)"


def _coverage_lines(doc: dict[str, Any], visible: list[dict[str, Any]], cmd: str) -> tuple[str, ...]:
    """Coverage lines: step coverage when fresh; otherwise last-run/none plus any step-answer note."""
    if doc.get("coverage_source") == "step":
        if any(fn.get("crap") is None for fn in visible):
            return ("coverage: step (functions absent from it show CRAP bounds)",)
        return ("coverage: step",)
    base = _last_run_coverage_line(doc, visible, cmd)
    answer = doc.get("step_answer")
    if not isinstance(answer, dict):
        return (base,)
    return (base, _step_answer_line(answer, _step_cmd(doc, cmd)))


def _recipe_lines(cmd: str) -> tuple[str, ...]:
    return (
        "recipe:",
        "  - Make failing tests pass first.",
        "  - Decompose any function over its Ceiling (coverage cannot save ccn over the Ceiling).",
        f"  - New debt needs `{cmd} ratchet seed --reason TEXT`, which the pull request shows its reviewer.",
        "  - Add no assertion-free tests, one-line wrappers, or weakened tests.",
    )


def _solve_byte_count(base_len: int) -> int:
    """Unique fixed point `n` where `n == base_len + len(str(n))`."""
    digits = 1
    while True:
        candidate = base_len + digits
        if len(str(candidate)) == digits:
            return candidate
        digits += 1


def _finalize_packet(lines: list[str], left_out: int, cap: int) -> str:
    prefix = "\n".join(lines) + ("\n" if lines else "")
    tail = f" bytes ({left_out} left out, cap {cap})"
    nbytes = _solve_byte_count(len(f"{prefix}packet: {tail}".encode("utf-8")))
    return f"{prefix}packet: {nbytes}{tail}"


def _rest_lines(left_out: int) -> list[str]:
    return [f"  ... {left_out} more row(s) left out"] if left_out > 0 else []


def _truncate_utf8(text: str, max_bytes: int) -> str:
    """Trim `text` so its UTF-8 encoding fits within `max_bytes` bytes."""
    limit = max(0, max_bytes - 3)
    kept: list[str] = []
    used = 0
    for ch in text:
        size = len(ch.encode("utf-8"))
        if used + size > limit:
            break
        kept.append(ch)
        used += size
    return "".join(kept) + ("..." if max_bytes >= 3 else "")


def _fit_head(head: str, tail_lines: list[str], total: int, cap: int) -> str:
    """Shorten `head` only when even a zero-row packet would exceed `cap`."""
    empty_packet = _finalize_packet([head, *_rest_lines(total), *tail_lines], total, cap)
    excess = len(empty_packet.encode("utf-8")) - cap
    if excess <= 0:
        return head
    target = max(0, len(head.encode("utf-8")) - excess)
    return _truncate_utf8(head, target)


def _unjudged_line(item: dict[str, Any]) -> str:
    return f"crapkit advisory: {item['path']} could not be judged: {item['reason']}"


def _append_unjudged_fit(body: list[str], unjudged: list[dict[str, Any]],
                         tail_lines: list[str], left_out: int, cap: int) -> None:
    for item in unjudged:
        line = _unjudged_line(item)
        trial = _finalize_packet([*body, line, *tail_lines], left_out, cap)
        if len(trial.encode("utf-8")) <= cap:
            body.append(line)


def _omitted_files_lines(doc: dict[str, Any]) -> list[str]:
    """Tail note when the 25-file tree-walk cap left additional changed files unjudged."""
    omitted = int(doc.get("omitted_files") or 0)
    if omitted <= 0:
        return []
    return [f"files: {omitted} more changed file(s) not judged (cap {MAX_COMMAND_FILES})"]


def _render_advice_packet(
    doc: dict[str, Any], visible: list[dict[str, Any]],
    ceilings: dict[str, int], unjudged: list[dict[str, Any]], cap: int,
) -> str:
    cmd = _invocation_cmd()
    tail_lines = [*_omitted_files_lines(doc), *_coverage_lines(doc, visible, cmd), *_recipe_lines(cmd)]
    total = len(visible)
    head = _fit_head(_packet_head(visible, ceilings), tail_lines, total, cap)
    kept: list[str] = []
    shown = 0
    for fn in visible:
        row_lines = _format_row(fn)
        rem = total - (shown + 1)
        trial = _finalize_packet([head, *kept, *row_lines, *_rest_lines(rem), *tail_lines], rem, cap)
        if len(trial.encode("utf-8")) > cap:
            break
        kept.extend(row_lines)
        shown += 1
    left_out = total - shown
    body = [head, *kept, *_rest_lines(left_out)]
    _append_unjudged_fit(body, unjudged, tail_lines, left_out, cap)
    return _finalize_packet([*body, *tail_lines], left_out, cap)


def _render_unjudged_packet(
    unjudged: list[dict[str, Any]], cap: int, tail_lines: list[str] = (),
) -> str:
    """Bounded packet when a step has unjudged files and no advisory function rows."""
    lines: list[str] = []
    for idx, item in enumerate(unjudged):
        line = _unjudged_line(item)
        rem = len(unjudged) - (idx + 1)
        trial = _finalize_packet([*lines, line, *_rest_lines(rem), *tail_lines], rem, cap)
        if len(trial.encode("utf-8")) <= cap:
            lines.append(line)
            continue
        if not lines:
            excess = len(trial.encode("utf-8")) - cap
            lines.append(_truncate_utf8(line, max(0, len(line.encode("utf-8")) - excess)))
            continue
        break
    left_out = len(unjudged) - len(lines)
    return _finalize_packet([*lines, *_rest_lines(left_out), *tail_lines], left_out, cap)
