"""One agent step judged through the gate module, independent of any host.

Adapters translate their host's event into a `StepEvent`, call `run`, and render
the returned `StepResult` in their own channel. Module scope stays stdlib-only so
importing `step` costs nothing until a path actually reaches judging.
"""
from __future__ import annotations

from dataclasses import dataclass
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
FINDINGS = ("over_ceiling", "marked_rise", "unproven_rise", "carried", "back_under")
_GATE_FINDINGS = ("over_ceiling", "marked_rise", "unproven_rise", "carried")
HISTORY_STATUSES = ("new", "changed", "same", "back_under")

STEP_STATE_DIR = (".crapkit", "steps")
STATE_VERSION = 1
MAX_STEPS = 20
STATE_DAYS = 7
_SESSION_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_")
_SESSION_MAX = 128

_SEQUENCING_MARKERS = ("rebase-merge", "rebase-apply", "MERGE_HEAD", "CHERRY_PICK_HEAD")
_BREACH_KINDS = ("over_ceiling", "pardoned", "marked_rise", "unproven", "unproven_rise", "carried")
_ADVISORY_FINDINGS = frozenset({"over_ceiling", "marked_rise", "unproven_rise"})
_UNREADABLE_NAME_REASON = (
    "git names it in bytes that are not UTF-8 and crapkit reads every path as UTF-8; "
    "rename it to a UTF-8 name"
)


def valid_session(session: Any) -> str | None:
    """Return `session` when it matches `[A-Za-z0-9_-]{1,128}`, else None."""
    usable = isinstance(session, str) and 0 < len(session) <= _SESSION_MAX
    return session if usable and set(session) <= _SESSION_CHARS else None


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


@dataclass(frozen=True)
class StepFile:
    """One file a step considered under a config root."""

    path: str
    scope: str | None
    ceiling: int | None
    state: str
    reason: str | None = None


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

    def to_dict(self) -> dict[str, Any]:
        return {"event": self.event, "outcome": self.outcome,
                "roots": [_root_dict(item) for item in self.roots],
                "session": self.session, "step": self.step}


def _file_dict(item: StepFile) -> dict[str, Any]:
    return {"ceiling": item.ceiling, "path": item.path, "reason": item.reason,
            "scope": item.scope, "state": item.state}


def _was_dict(was: StepWas | None) -> dict[str, int] | None:
    return None if was is None else {"ccn": was.ccn, "step": was.step}


def _history_dict(history: StepHistory) -> dict[str, Any]:
    return {"status": history.status, "was": _was_dict(history.was)}


def _function_dict(item: StepFunction) -> dict[str, Any]:
    return {"base_ccn": item.base_ccn, "carried_from": item.carried_from, "ccn": item.ccn,
            "finding": item.finding, "handle": item.handle, "history": _history_dict(item.history),
            "line": item.line, "mark": item.mark, "mark_ambiguity": item.mark_ambiguity,
            "path": item.path}


def _root_dict(item: StepRoot) -> dict[str, Any]:
    return {"files": [_file_dict(f) for f in item.files],
            "functions": [_function_dict(fn) for fn in item.functions],
            "root": item.root}


def head_line(count: int, ceiling: int) -> str:
    """The one builder of the advisory prefix for functions over their ceiling."""
    return f"crapkit advisory: {count} function(s) over ceiling {ceiling}"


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


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _empty_state(session: str) -> dict[str, Any]:
    return {"version": STATE_VERSION, "session": session, "files": {}, "steps": []}


def _read_state_bytes(path: Path, *, retries: int = 3) -> bytes | None:
    """Read `path`'s bytes, retrying briefly on transient OS contention."""
    attempt = 0
    while True:
        try:
            return path.read_bytes()
        except FileNotFoundError:
            return None
        except OSError:
            if attempt >= retries:
                return None
            time.sleep(0.005 * (attempt + 1))
            attempt += 1


def _parse_state(raw: bytes, session: str) -> dict[str, Any]:
    """Decode and validate a state JSON blob; corrupt or newer versions reset fresh."""
    try:
        doc = json.loads(raw)
    except (UnicodeDecodeError, ValueError):
        return _empty_state(session)
    if not _valid_state_doc(doc):
        return _empty_state(session)
    return {"version": STATE_VERSION, "session": session,
            "files": dict(doc["files"]), "steps": list(doc["steps"])}


def _valid_state_doc(doc: Any) -> bool:
    if not isinstance(doc, dict) or doc.get("version") != STATE_VERSION:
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


def _replace_with_retry(tmp: Path, target: Path, *, retries: int = 5) -> bool:
    """Replace `target` with `tmp`, retrying briefly on transient OS contention."""
    attempt = 0
    while True:
        try:
            os.replace(tmp, target)
            return True
        except OSError:
            if attempt >= retries:
                _unlink_quiet(tmp)
                return False
            time.sleep(0.005 * (attempt + 1))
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


def run(event: StepEvent) -> StepResult:
    """Judge one step event against each affected root's config, marks and session state."""
    if event.kind != "end" or not event.paths:
        return StepResult(event=event.kind, session=event.session, outcome="silent", roots=(), step=None)
    usable = valid_session(event.session)
    judged = [_judge_root(root, rels, usable) for root, rels in _group_by_root(event.paths, event.cwd)]
    roots = tuple(item[0] for item in judged)
    return StepResult(event=event.kind, session=event.session,
                      outcome=_outcome(roots), roots=roots, step=_max_step(judged))


def _max_step(judged: list[tuple[StepRoot, int | None]]) -> int | None:
    ordinals = [item[1] for item in judged if item[1] is not None]
    return max(ordinals) if ordinals else None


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


def _judge_root(root: Path, rels: tuple[str, ...],
                session: str | None) -> tuple[StepRoot, int | None]:
    """Judge every path belonging to one config root and apply session history."""
    cfg = _config(root)
    files: list[StepFile] = []
    functions: list[StepFunction] = []
    live: dict[str, dict[str, tuple[int, int]]] = {}
    digests: dict[str, str] = {}
    for rel in rels:
        step_file, found, live_map, raw = _judge_file_with_state(root, cfg, rel)
        files.append(step_file)
        functions.extend(found)
        if step_file.state == "judged":
            live[rel] = live_map
        if raw is not None:
            digests[rel] = _sha256(raw)
    final_fns, step_num = _apply_session(root, session, tuple(files), functions, live, digests)
    return StepRoot(root=root.as_posix(), files=tuple(files), functions=final_fns), step_num


def _judged_paths(files: tuple[StepFile, ...]) -> tuple[str, ...]:
    return tuple(item.path for item in files if item.state == "judged")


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
        state.save({"version": STATE_VERSION, "session": session,
                    "files": merged_files, "steps": doc["steps"]})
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
    state.save({"version": STATE_VERSION, "session": state.session,
                "files": merged_files, "steps": kept})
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
    return StepFunction(
        path=fn.path, line=fn.line, handle=fn.handle, ccn=fn.ccn, finding=fn.finding,
        mark=fn.mark, base_ccn=fn.base_ccn, carried_from=fn.carried_from,
        mark_ambiguity=fn.mark_ambiguity, history=history,
    )


def _back_under_rows(judged_paths: tuple[str, ...],
                     prev_by_path: dict[str, tuple[int, dict[str, dict[str, Any]]] | None],
                     current: list[StepFunction],
                     live: dict[str, dict[str, tuple[int, int]]]) -> list[StepFunction]:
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
                     live_map: dict[str, tuple[int, int]]) -> list[StepFunction]:
    prev_step, by_handle = previous
    rows: list[StepFunction] = []
    for handle, old in by_handle.items():
        if (path, handle) not in active:
            line, ccn = live_map.get(handle, (old["line"], 0))
            rows.append(StepFunction(
                path=path, line=line, handle=handle, ccn=ccn, finding="back_under",
                history=StepHistory(status="back_under", was=StepWas(ccn=old["ccn"], step=prev_step)),
            ))
    return rows


def _state_rows(functions: list[StepFunction]) -> list[dict[str, Any]]:
    return [{"path": fn.path, "handle": fn.handle, "line": fn.line,
             "ccn": fn.ccn, "finding": fn.finding}
            for fn in functions if fn.finding in _ADVISORY_FINDINGS]


def _judge_file(root: Path, cfg, rel: str) -> tuple[StepFile, tuple[StepFunction, ...]]:
    """Judge one file under `root` through the gate module."""
    step_file, found, _, _ = _judge_file_with_state(root, cfg, rel)
    return step_file, found


def _judge_file_with_state(root: Path, cfg, rel: str) -> tuple[StepFile, tuple[StepFunction, ...],
                                                               dict[str, tuple[int, int]], bytes | None]:
    """Judge one file under `root`, returning its live function map and bytes for step state."""
    from .universe import assign_files, claimed_unreadable

    claimed = claimed_unreadable([rel], cfg)
    if claimed:
        return _refused_name(cfg, *claimed[0]), (), {}, None
    if not (root / rel).exists():
        return StepFile(path=rel, scope=None, ceiling=None, state="skipped", reason="deleted"), (), {}, None
    in_scope = assign_files([rel], cfg)
    if not any(in_scope.values()):
        return StepFile(path=rel, scope=None, ceiling=None, state="skipped", reason="unscoped"), (), {}, None
    return _judge_scoped(root, cfg, in_scope, rel)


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


def _judge_scoped(root: Path, cfg, in_scope: dict, rel: str) -> tuple[StepFile, tuple[StepFunction, ...],
                                                                      dict[str, tuple[int, int]], bytes | None]:
    """Read diff, source and marks for one in-scope file and judge it with `gate.judge`."""
    from .gate import judge
    from .invariants import check_advisory

    scope = next(name for name, paths in in_scope.items() if paths)
    ceiling = cfg.ceiling_of(scope)
    records, raw, ranges = _read(root, rel)
    if isinstance(ranges, _Unknown):
        return StepFile(path=rel, scope=scope, ceiling=ceiling, state="unread", reason=ranges.reason), (), {}, None
    change = _change(cfg, scope, rel, records, ranges)
    result = judge([change], cfg.ceiling_of,
                   lambda: _marks_for(root / cfg.ratchet_file, rel, records),
                   _base_ccn(root, ranges))
    check_advisory(_records_of(result, _BREACH_KINDS), ceiling, in_scope, cfg.ceiling_of)
    step_file, found = _file_outcome(rel, scope, ceiling, result)
    live_map = _live_map(records) if step_file.state == "judged" else {}
    return step_file, found, live_map, raw


def _live_map(records) -> dict[str, tuple[int, int]]:
    """Map each analyzed function's ratchet key in a judged file to `(start_line, ccn)`."""
    if not isinstance(records, (list, tuple)) or not records:
        return {}
    from .keys import key_names, key_of

    names = key_names(records)
    return {key_of(names, rec)[1]: (rec.start, rec.ccn) for rec in records}


def _file_outcome(rel: str, scope: str, ceiling: int,
                  result) -> tuple[StepFile, tuple[StepFunction, ...]]:
    """Map one `gate.GateResult` to its `StepFile` and ordered `StepFunction` rows."""
    if result.unread:
        return (StepFile(path=rel, scope=scope, ceiling=ceiling, state="unread",
                         reason=result.unread[0].reason), ())
    return (StepFile(path=rel, scope=scope, ceiling=ceiling, state="judged", reason=None),
            _collect_functions(rel, result))


def _collect_functions(rel: str, result) -> tuple[StepFunction, ...]:
    """Ordered function findings: over_ceiling, marked_rise, unproven_rise, then carried."""
    rows: list[StepFunction] = []
    for kind in _GATE_FINDINGS:
        breaches = sorted(getattr(result, kind), key=_breach_order)
        rows.extend(_step_function(rel, kind, breach) for breach in breaches)
    return tuple(rows)


def _breach_order(breach) -> tuple[int, int, str]:
    rec = breach.function.record
    return (-rec.ccn, rec.start, breach.key_name)


def _step_function(rel: str, kind: str, breach) -> StepFunction:
    rec = breach.function.record
    return StepFunction(
        path=rel,
        line=rec.start,
        handle=breach.key_name,
        ccn=rec.ccn,
        finding=kind,
        mark=breach.mark,
        base_ccn=breach.base_ccn if kind == "unproven_rise" else None,
        carried_from=breach.carried_from,
        mark_ambiguity=breach.mark_ambiguity if kind == "over_ceiling" else None,
    )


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


def _change(cfg, scope: str, rel: str, records, ranges):
    """Build one `gate.ChangedFile` with the hook's CrapBound."""
    from .gate import WHOLE, ChangedFile, Unread
    from .hook import gate_functions

    spans = WHOLE if ranges is None else ranges
    reason = getattr(records, "reason", None)
    if reason is not None:
        return ChangedFile(rel, spans, Unread(rel, reason))
    return ChangedFile(rel, spans, gate_functions(records, scope, cfg))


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
