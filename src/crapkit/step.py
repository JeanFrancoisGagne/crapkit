"""One agent step judged through the gate module, independent of any host.

Adapters translate their host's event into a `StepEvent`, call `run`, and render
the returned `StepResult` in their own channel. Module scope stays stdlib-only so
importing `step` costs nothing until a path actually reaches judging.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
from typing import Any

EVENTS = ("start", "end", "stop")
OUTCOMES = ("silent", "advice", "unjudged")
FILE_STATES = ("judged", "unread", "unreadable_name", "skipped")
FINDINGS = ("over_ceiling", "marked_rise", "unproven_rise", "carried")

_SEQUENCING_MARKERS = ("rebase-merge", "rebase-apply", "MERGE_HEAD", "CHERRY_PICK_HEAD")
_BREACH_KINDS = ("over_ceiling", "pardoned", "marked_rise", "unproven", "unproven_rise", "carried")
_ADVISORY_FINDINGS = frozenset({"over_ceiling", "marked_rise", "unproven_rise"})
_UNREADABLE_NAME_REASON = (
    "git names it in bytes that are not UTF-8 and crapkit reads every path as UTF-8; "
    "rename it to a UTF-8 name"
)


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

    def to_dict(self) -> dict[str, Any]:
        return {"event": self.event, "outcome": self.outcome,
                "roots": [_root_dict(item) for item in self.roots], "session": self.session}


def _file_dict(item: StepFile) -> dict[str, Any]:
    return {"ceiling": item.ceiling, "path": item.path, "reason": item.reason,
            "scope": item.scope, "state": item.state}


def _function_dict(item: StepFunction) -> dict[str, Any]:
    return {"base_ccn": item.base_ccn, "carried_from": item.carried_from, "ccn": item.ccn,
            "finding": item.finding, "handle": item.handle, "line": item.line,
            "mark": item.mark, "mark_ambiguity": item.mark_ambiguity, "path": item.path}


def _root_dict(item: StepRoot) -> dict[str, Any]:
    return {"files": [_file_dict(f) for f in item.files],
            "functions": [_function_dict(fn) for fn in item.functions],
            "root": item.root}


def head_line(count: int, ceiling: int) -> str:
    """The one builder of the advisory prefix for functions over their ceiling."""
    return f"crapkit advisory: {count} function(s) over ceiling {ceiling}"


def run(event: StepEvent) -> StepResult:
    """Judge one step event against each affected root's config and marks."""
    if event.kind != "end" or not event.paths:
        return StepResult(event=event.kind, session=event.session, outcome="silent", roots=())
    grouped = _group_by_root(event.paths, event.cwd)
    roots = tuple(_judge_root(root, rels) for root, rels in grouped)
    return StepResult(event=event.kind, session=event.session,
                      outcome=_outcome(roots), roots=roots)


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


def _judge_root(root: Path, rels: tuple[str, ...]) -> StepRoot:
    """Judge every path belonging to one config root."""
    cfg = _config(root)
    files: list[StepFile] = []
    functions: list[StepFunction] = []
    for rel in rels:
        step_file, found = _judge_file(root, cfg, rel)
        files.append(step_file)
        functions.extend(found)
    return StepRoot(root=root.as_posix(), files=tuple(files), functions=tuple(functions))


def _judge_file(root: Path, cfg, rel: str) -> tuple[StepFile, tuple[StepFunction, ...]]:
    """Judge one file under `root` through the gate module."""
    from .universe import assign_files, claimed_unreadable

    claimed = claimed_unreadable([rel], cfg)
    if claimed:
        return _refused_name(cfg, *claimed[0]), ()
    if not (root / rel).exists():
        return StepFile(path=rel, scope=None, ceiling=None, state="skipped", reason="deleted"), ()
    in_scope = assign_files([rel], cfg)
    if not any(in_scope.values()):
        return StepFile(path=rel, scope=None, ceiling=None, state="skipped", reason="unscoped"), ()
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


def _judge_scoped(root: Path, cfg, in_scope: dict, rel: str) -> tuple[StepFile, tuple[StepFunction, ...]]:
    """Read diff, source and marks for one in-scope file and judge it with `gate.judge`."""
    from .gate import judge
    from .invariants import check_advisory

    scope = next(name for name, paths in in_scope.items() if paths)
    ceiling = cfg.ceiling_of(scope)
    records, ranges = _read(root, rel)
    if isinstance(ranges, _Unknown):
        return StepFile(path=rel, scope=scope, ceiling=ceiling, state="unread", reason=ranges.reason), ()
    change = _change(cfg, scope, rel, records, ranges)
    result = judge([change], cfg.ceiling_of,
                   lambda: _marks_for(root / cfg.ratchet_file, rel, records),
                   _base_ccn(root, ranges))
    check_advisory(_records_of(result, _BREACH_KINDS), ceiling, in_scope, cfg.ceiling_of)
    return _file_outcome(rel, scope, ceiling, result)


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
    for kind in FINDINGS:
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


def _root_has_advice(root: StepRoot) -> bool:
    return any(fn.finding in _ADVISORY_FINDINGS for fn in root.functions)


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


def _read(root: Path, rel: str) -> tuple[Any, Any]:
    """Start `git diff HEAD` before importing lizard so git runs alongside analysis."""
    from .errors import GitError
    from .gitio import SourcePatch

    try:
        diff = SourcePatch(root, "HEAD", paths=(rel,))
    except GitError as exc:
        return _records(root / rel, rel), _without_diff(root, rel, exc)
    try:
        records = _records(root / rel, rel)
        return records, _changed(root, rel, diff)
    finally:
        diff.close()


def _records(path: Path, rel: str):
    """Function records off the working tree, or `UnanalyzableFile` when unreadable."""
    from .analyze import analyze_source, decode_source
    from .merge import UnanalyzableFile

    try:
        raw = path.read_bytes()
    except OSError as exc:
        return UnanalyzableFile(f"{rel}: {exc.strerror or exc}")
    return analyze_source(rel, decode_source(raw), note=False)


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
