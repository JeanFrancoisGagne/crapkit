"""`crapkit step-coverage`: the functions a step changed, measured before verify.

A step is the working tree against HEAD. One answer per step lives at
`.crapkit/step-coverage/answer.json`, keyed to the snapshot tree it measured,
with a deadline and the recorded blob ids of the files the step changed.
`last_answer(root)` reads that file and asks `lane_sources.moved` whether those
files still hold their measured bytes.

Module scope imports no heavy runner, pool, analyzer or coverage reader so
callers on the hook path pay only one JSON read and one content-record check.
"""
from __future__ import annotations

import json
import math
import os
import posixpath
import stat
import sys
import time
from collections import Counter
from contextlib import ExitStack, contextmanager, suppress
from datetime import datetime, timezone
from itertools import filterfalse
from pathlib import Path
from typing import NamedTuple

from . import lane_sources
from .errors import UNREAD_NAME_REASON, ConfigError, GitError, ToolError, UnreadableNameError
from .gitpaths import readable, shown
from .locks import LockOpenError, exclusive_lock
from .repotext import repo_json

TABLE = "step_coverage"
DEFAULT_DEADLINE = 300
ANSWER_VERSION = 1
DELIVERY_STATES = ("fresh", "moved", "unknown", "expired", "none", "dropped")

_ANSWER_REL = Path(".crapkit") / "step-coverage" / "answer.json"
_LOCK_WAIT = 5.0
_TIMESTAMP_FMT = "%Y-%m-%dT%H:%M:%S.%fZ"


class StepRow(NamedTuple):
    """One function a changed line touches. `uncovered_changed_lines` are the
    changed lines inside it the artifact says never ran; `loaded` is False when
    no test loaded its file at all."""
    path: str
    function: str
    line: int
    ccn: int
    crap: float
    cov: float
    uncovered_changed_lines: tuple[int, ...]
    loaded: bool
    remedy: str


class UnreadFile(NamedTuple):
    """A changed file no reader could read, with the reader's reason."""
    path: str
    reason: str


class ScopeRun(NamedTuple):
    """One scope's template run: the lane whose launch spec and format it took,
    the runner's exit and its wall seconds. `tail` keeps its last lines when it
    failed."""
    scope: str
    lane: str
    runner_exit: int
    seconds: float
    tail: tuple[str, ...] = ()


class StepAnswer(NamedTuple):
    """One step-coverage answer, keyed to its snapshot tree with its delivery
    metadata (`requested_at`, `deadline`, `delivery`, `moved_files`, `git_error`
    and `reused`)."""
    changed: int
    rows: tuple[StepRow, ...] = ()
    unread: tuple[UnreadFile, ...] = ()
    scopes: tuple[ScopeRun, ...] = ()
    untemplated: tuple[tuple[str, int], ...] = ()
    left_out: tuple[str, ...] = ()
    tree: str = ""
    commit: str = ""
    parent: str = ""
    requested_at: str = ""
    deadline: float = DEFAULT_DEADLINE
    delivery: str = "fresh"
    moved_files: tuple[str, ...] = ()
    git_error: str | None = None
    reused: bool = False

    def to_json(self) -> dict:
        """The schema 2 payload body; `_print_json` adds schema, status and exit."""
        return {
            "tree": self.tree,
            "commit": self.commit,
            "parent": self.parent,
            "requested_at": self.requested_at,
            "deadline": _json_number(self.deadline),
            "delivery": self.delivery,
            "moved_files": list(self.moved_files),
            "git_error": self.git_error,
            "reused": self.reused,
            "scopes": [_scope_json(run) for run in self.scopes],
            "functions": [_row_json(row) for row in self.rows],
            "unread_files": [_unread_json(item) for item in self.unread],
            "writes_run": False,
        }


class Delivery(NamedTuple):
    """Delivery verdict for the last recorded step-coverage answer: `state` is
    fresh, moved, unknown, expired or none."""
    state: str
    answer: StepAnswer | None = None
    moved_files: tuple[str, ...] = ()
    git_error: str | None = None

    def payload(self) -> dict:
        """The schema 2 payload body for `step-coverage --last --json`."""
        base = self.answer or StepAnswer(changed=0, deadline=0, delivery=self.state)
        return base._replace(delivery=self.state, moved_files=self.moved_files,
                             git_error=self.git_error, reused=False).to_json()


def _json_number(value: float) -> int | float:
    return int(value) if float(value).is_integer() else float(value)


def _scope_json(run: ScopeRun) -> dict:
    return {"scope": run.scope, "lane": run.lane, "runner_exit": run.runner_exit,
            "seconds": round(run.seconds, 3)}


def _row_json(row: StepRow) -> dict:
    return {"path": row.path, "function": row.function, "line": row.line, "ccn": row.ccn,
            "crap": row.crap, "cov": row.cov,
            "uncovered_changed_lines": list(row.uncovered_changed_lines),
            "loaded": row.loaded, "remedy": row.remedy}


def _unread_json(item: UnreadFile) -> dict:
    return {"path": shown(item.path), "reason": item.reason, "dirty": True}


# --- stored answer and delivery verdict ----------------------------------------

class _Stored(NamedTuple):
    """One persisted `.crapkit/step-coverage/answer.json` record."""
    answer: StepAnswer
    recorded: dict[str, str]
    files: tuple[str, ...]
    timed_out: bool


def _answer_path(root: Path) -> Path:
    return root / _ANSWER_REL


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime(_TIMESTAMP_FMT)


def _parse_iso(text: str) -> float:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()


def _deadline_passed(requested_at: str, deadline: float) -> bool:
    return time.time() - _parse_iso(requested_at) > deadline


def _is_newer(existing: _Stored, requested_at: str) -> bool:
    return _parse_iso(existing.answer.requested_at) > _parse_iso(requested_at)


@contextmanager
def _answer_lock(root: Path):
    """Hold the short exclusive publication lock on `answer.json`, waiting
    briefly if another step-coverage process is publishing right now."""
    lock = _answer_path(root).with_suffix(".lock")
    until = time.monotonic() + _LOCK_WAIT
    with ExitStack() as stack:
        while True:
            try:
                stack.enter_context(exclusive_lock(lock, label="step-coverage answer",
                                                   remove_on_release=True))
                break
            except LockOpenError:
                raise
            except ToolError:
                if time.monotonic() >= until:
                    raise
                time.sleep(0.01)
        yield


def _serialize(answer: StepAnswer, recorded: dict[str, str], files: tuple[str, ...],
               timed_out: bool) -> dict:
    return {
        "version": ANSWER_VERSION,
        "tree": answer.tree,
        "commit": answer.commit,
        "parent": answer.parent,
        "requested_at": answer.requested_at,
        "deadline": _json_number(answer.deadline),
        "timed_out": timed_out,
        "changed": answer.changed,
        "files": list(files),
        "recorded": dict(sorted(recorded.items())),
        "scopes": [_scope_json(run) for run in answer.scopes],
        "functions": [_row_json(row) for row in answer.rows],
        "unread": [{"path": item.path, "reason": item.reason} for item in answer.unread],
        "untemplated": [[scope, count] for scope, count in answer.untemplated],
        "left_out": list(answer.left_out),
    }


def _write_atomic(path: Path, payload: dict) -> None:
    """Write JSON whole through a sibling temp file and `os.replace`."""
    part = path.with_name(f".answer-{os.getpid()}-{os.urandom(6).hex()}.tmp")
    data = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with part.open("wb") as handle:
            handle.write(data)
            handle.flush()
        os.replace(part, path)
    except OSError as exc:
        raise ToolError(f"cannot write step-coverage answer {path}: {exc}") from exc
    finally:
        with suppress(OSError):
            part.unlink(missing_ok=True)


def _decode_scope(raw: dict) -> ScopeRun:
    return ScopeRun(str(raw["scope"]), str(raw["lane"]), int(raw["runner_exit"]),
                    float(raw["seconds"]))


def _decode_row(raw: dict) -> StepRow:
    return StepRow(str(raw["path"]), str(raw["function"]), int(raw["line"]), int(raw["ccn"]),
                   float(raw["crap"]), float(raw["cov"]),
                   tuple(int(n) for n in raw["uncovered_changed_lines"]),
                   bool(raw["loaded"]), str(raw["remedy"]))


def _decode_unread(raw: dict) -> UnreadFile:
    return UnreadFile(str(raw["path"]), str(raw["reason"]))


def _check_dict_strings(value: object, name: str) -> dict[str, str]:
    if not isinstance(value, dict) or not all(isinstance(k, str) and isinstance(v, str)
                                              for k, v in value.items()):
        raise ValueError(f"{name} must be a string map")
    return dict(value)


def _check_deadline(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise ValueError("deadline must be a positive number")
    return float(value)


def _decode_pairs(items) -> tuple[tuple[str, int], ...]:
    return tuple((str(scope), int(count)) for scope, count in items)


def _decode_answer(doc: dict, requested_at: str, deadline: float, timed_out: bool) -> StepAnswer:
    return StepAnswer(
        changed=int(doc["changed"]),
        rows=tuple(_decode_row(item) for item in doc["functions"]),
        unread=tuple(_decode_unread(item) for item in doc["unread"]),
        scopes=tuple(_decode_scope(item) for item in doc["scopes"]),
        untemplated=_decode_pairs(doc.get("untemplated", ())),
        left_out=tuple(map(str, doc.get("left_out", ()))),
        tree=str(doc["tree"]), commit=str(doc["commit"]), parent=str(doc["parent"]),
        requested_at=requested_at, deadline=deadline,
        delivery="expired" if timed_out else "fresh",
    )


def _decode_stored(doc: dict) -> _Stored:
    version = doc.get("version")
    if version != ANSWER_VERSION:
        raise ValueError(f"unsupported answer version {version!r} (expected {ANSWER_VERSION})")
    requested_at = str(doc["requested_at"])
    _parse_iso(requested_at)
    deadline = _check_deadline(doc["deadline"])
    recorded = _check_dict_strings(doc["recorded"], "recorded")
    files = tuple(map(str, doc.get("files", ())))
    timed_out = bool(doc.get("timed_out", False))
    return _Stored(_decode_answer(doc, requested_at, deadline, timed_out), recorded, files, timed_out)


def _read_stored(root: Path, *, warn: bool) -> _Stored | None:
    """Read `.crapkit/step-coverage/answer.json` through repotext's JSON rule.
    Missing, corrupt, UTF-16 or foreign-version files return None (with one
    stderr warning naming the file when `warn` is True). Unreadable paths raise
    ToolError."""
    path = _answer_path(root)
    label = _ANSWER_REL.as_posix()
    try:
        # Use path.stat() directly: Python 3.14 Path.is_file() swallows PermissionError.
        if not stat.S_ISREG(path.stat().st_mode):
            return None
        return _decode_stored(repo_json(path, label))
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as exc:
        raise ToolError(f"cannot read step-coverage answer {path}: {exc}") from exc
    except (ConfigError, KeyError, TypeError, ValueError) as exc:
        if warn:
            print(f"crapkit: ignoring {label}: {exc}", file=sys.stderr)
        return None


def _delivery_state(root: Path, recorded: dict[str, str]) -> tuple[str, tuple[str, ...], str | None]:
    """Compare recorded blob ids against disk through `lane_sources.moved`."""
    try:
        changed = lane_sources.moved(root, recorded)
    except GitError as exc:
        return "unknown", (), str(exc)
    if changed:
        return "moved", tuple(changed), None
    return "fresh", (), None


def last_answer(root: Path) -> Delivery:
    """Read `.crapkit/step-coverage/answer.json` and report its delivery state:
    fresh, moved, unknown, expired or none. Runs no test and writes nothing."""
    stored = _read_stored(root, warn=True)
    if stored is None:
        return Delivery("none", None, (), None)
    if stored.timed_out or _deadline_passed(stored.answer.requested_at, stored.answer.deadline):
        expired = stored.answer._replace(delivery="expired", moved_files=(), git_error=None)
        return Delivery("expired", expired, (), None)
    state, changed, git_error = _delivery_state(root, stored.recorded)
    answer = stored.answer._replace(delivery=state, moved_files=changed, git_error=git_error)
    return Delivery(state, answer, changed, git_error)


def _matches_step(stored: _Stored | None, tree: str, files: tuple[str, ...]) -> bool:
    return (stored is not None and not stored.timed_out
            and stored.answer.tree == tree and stored.files == files)


def _reusable(root: Path, tree: str, files: tuple[str, ...]) -> StepAnswer | None:
    """Return the stored answer marked reused when it is fresh and matches
    `(tree, files)`; None otherwise."""
    stored = _read_stored(root, warn=False)
    if not _matches_step(stored, tree, files):
        return None
    if _deadline_passed(stored.answer.requested_at, stored.answer.deadline):
        return None
    if _delivery_state(root, stored.recorded)[0] != "fresh":
        return None
    return stored.answer._replace(delivery="fresh", moved_files=(), git_error=None, reused=True)


def _publish(root: Path, answer: StepAnswer, recorded: dict[str, str], files: tuple[str, ...],
             *, timed_out: bool) -> bool:
    """Write `answer.json` under the exclusive lock unless a newer request
    already published; returns True when published, False when superseded."""
    with _answer_lock(root):
        existing = _read_stored(root, warn=False)
        if existing is not None and _is_newer(existing, answer.requested_at):
            return False
        _write_atomic(_answer_path(root), _serialize(answer, recorded, files, timed_out))
        return True


# --- what the step holds -------------------------------------------------------

_UNBORN = ("the git repository at {root} has no commit yet: step-coverage measures what "
           "changed since HEAD, so make the first commit (git add, then git commit) and run it again")
_NO_TEMPLATED_SCOPE = ("none of the {n} changed file(s) is in a scope with a [crapkit.{table}] "
                       "template; add one for the scope you changed under [crapkit.{table}], "
                       "or let verify judge the step")


class _Step(NamedTuple):
    """The changed files by the scope whose template runs them (`routed`) and
    by the scope that scores them (`scored`)."""
    changed: int
    routed: dict[str, list[str]]
    scored: dict[str, list[str]]
    untemplated: tuple[tuple[str, int], ...]
    left_out: tuple[str, ...]


def _selected(changed: tuple[str, ...], files: tuple[str, ...]) -> list[str]:
    return [path for path in changed if path in files] if files else list(changed)


def _refuse_claimed(unreadable: tuple[str, ...], cfg) -> None:
    from .universe import claiming_scope

    claimed = [name for name in unreadable if claiming_scope(name, cfg) is not None]
    if claimed:
        raise UnreadableNameError(f"{shown(claimed[0])}: {UNREAD_NAME_REASON}", claimed)


def _readable_names(selected: list[str], cfg) -> tuple[list[str], tuple[str, ...]]:
    unreadable = tuple(filterfalse(readable, selected))
    _refuse_claimed(unreadable, cfg)
    return list(filter(readable, selected)), unreadable


def _owners(names: list[str], cfg) -> dict[str, str | None]:
    from .universe import owning_scope, path_matchers

    matchers = path_matchers(cfg.scope_paths)
    return {path: owning_scope(path, matchers) for path in names}


def _untemplated(owners: dict[str, str | None], templates: dict) -> tuple[tuple[str, int], ...]:
    counts = Counter(owner for owner in owners.values() if owner not in {None, *templates})
    return tuple(sorted(counts.items()))


def _refuse_untemplated(names: list[str], owned: list[str]) -> None:
    if names and not owned:
        raise ConfigError(_NO_TEMPLATED_SCOPE.format(n=len(names), table=TABLE))


def _candidates(names: list[str], owners: dict, templates: dict, files: tuple[str, ...]) -> list[str]:
    if files:
        return names
    owned = [path for path in names if owners[path] in templates]
    _refuse_untemplated(names, owned)
    return owned


def _scored(routed: dict[str, list[str]], cfg) -> dict[str, list[str]]:
    from .universe import claiming_scope

    return {scope: [path for path in paths if claiming_scope(path, cfg) == scope]
            for scope, paths in routed.items()}


def _step(changed: tuple[str, ...], cfg, templates: dict, files: tuple[str, ...]) -> _Step:
    from .universe import route_to_templates

    selected = _selected(changed, files)
    names, left_out = _readable_names(selected, cfg)
    owners = _owners(names, cfg)
    routed = route_to_templates(_candidates(names, owners, templates, files), cfg.scope_paths,
                                templates, TABLE)
    return _Step(len(selected), routed, _scored(routed, cfg), _untemplated(owners, templates), left_out)


# --- who measures each scope ------------------------------------------------------

_NO_LANE = ("scope {scope!r} has a [crapkit.{table}] template and no lane claims it; a "
            "[[lane]] claiming {scope!r} supplies the artifact path and format the template "
            "writes, so add the scope to one")


def _owning_lane(scope: str, cfg):
    from .packet import lane_for

    lane = lane_for(scope, cfg.visible_lanes)
    if lane is None:
        raise ConfigError(_NO_LANE.format(scope=scope, table=TABLE))
    return lane


def _refuse_containers(lanes: dict, templates: dict) -> None:
    from .lane_command import refuse_container_python

    try:
        for scope, lane in lanes.items():
            refuse_container_python(templates[scope], lane.container_ok, lane.name)
    except ToolError as refused:
        raise ConfigError(str(refused)) from refused


def _validate_deadline(override: float | None) -> float | None:
    if override is None:
        return None
    if isinstance(override, bool) or not math.isfinite(override) or override <= 0:
        raise ConfigError(f"step-coverage --deadline must be > 0, got {override}")
    return float(override)


def _deadline_seconds(lanes: dict, override: float | None) -> float:
    """One deadline per request: `--deadline` when set, else the largest
    positive `timeout_seconds` among the owning lanes, else DEFAULT_DEADLINE."""
    if override is not None:
        return override
    configured = [lane.timeout_seconds for lane in lanes.values() if lane.timeout_seconds > 0]
    return float(max(configured)) if configured else float(DEFAULT_DEADLINE)


# --- running one scope's template ----------------------------------------------

_NO_ARTIFACT = ("the [crapkit.{table}] template for scope {scope!r} exited 0 and wrote no "
                "artifact at {artifact}, where lane {lane!r} reads it; make the template "
                "write that file, in the format the lane's parser reads")
_LIVE_CHECKOUT = ("lane {lane!r}'s artifact names {n} file(s) in the live checkout ({names}): "
                  "the tests loaded the live checkout, not the step's snapshot, so no number "
                  "here is the step's; keep the [crapkit.{table}] command cwd-relative, since "
                  "an editable install of this checkout imports the live code")
_CMD_LINE_LIMIT = ("the [crapkit.{table}] template for scope {scope!r} expands to {length} "
                   "characters for {count} changed file(s), exceeding Windows cmd.exe's "
                   "{limit}-character command-line limit (cmd.exe would drop {{files}} and run "
                   "with no file arguments); run on a narrower edit batch or use a "
                   "[crapkit.{table}] template without inline {{files}}")


class _Lent(NamedTuple):
    root: Path
    live: Path
    owner: object
    end: float


class _Coverage(NamedTuple):
    functions: dict
    evidence: dict
    missing: dict


def _cwd_files(files: list[str], cwd: str) -> list[str]:
    return [posixpath.relpath(path, cwd) for path in files] if cwd else files


_TAIL_LINES = 20


def _tail(proc) -> tuple[str, ...]:
    if proc.returncode == 0:
        return ()
    return tuple((proc.stdout + proc.stderr).splitlines()[-_TAIL_LINES:])


def _norm_cwd(cwd: str) -> str:
    cleaned = cwd.strip().strip("/")
    return "" if cleaned in ("", ".") else cleaned


def _package_dirs(root: Path, cwds) -> tuple[str, ...]:
    seen = dict.fromkeys(_norm_cwd(cwd) for cwd in cwds)
    return tuple(rel for rel in seen if (root / rel / "package.json").is_file())


def _node_module_links(root: Path, lanes: dict) -> tuple[str, ...]:
    """Every `node_modules` beside a `package.json` at an owning lane's cwd or
    at the config root."""
    cwds = ("", *(lane.cwd for lane in lanes.values()))
    return tuple(posixpath.join(rel, "node_modules") for rel in _package_dirs(root, cwds))


def _missing_node_modules(live: Path, lent_root: Path, lane) -> tuple[str, ...]:
    candidates = tuple(posixpath.join(rel, "node_modules")
                       for rel in _package_dirs(live, (lane.cwd, "")))
    if not candidates or any((lent_root / rel).is_dir() for rel in candidates):
        return ()
    return candidates


def _failed_tail(proc, lane, lent: _Lent) -> tuple[str, ...]:
    if proc.returncode == 0:
        return ()
    tail = _tail(proc)
    missing = _missing_node_modules(lent.live, lent.root, lane)
    if not missing:
        return tail
    note = (f"crapkit: missing {', '.join(missing)} in the live checkout; "
            "install packages before running step-coverage")
    return (note, *tail)


def _windows_expanded_length(command: str, additions: dict[str, str], cwd, env) -> int:
    """Character length cmd.exe sees once variables in `env` and `additions`
    substitute into `command`."""
    from .procs import _BANG, _cmd_names, _expand

    names = {**_cmd_names(cwd, env), **{key.upper(): value for key, value in additions.items()}}
    return len(_expand(command, names, "!" if _BANG in additions else "%"))


def _check_windows_command_line(scope: str, command: str, additions: dict[str, str],
                                cwd, env, file_count: int, *,
                                windows: bool | None = None) -> None:
    """Refuse a Windows template whose expanded line reaches `procs.CMD_LINE`,
    since cmd.exe silently drops an overflowing `%VAR%` and runs with 0 args."""
    from . import procs

    if not (procs.os.name == "nt" if windows is None else windows):
        return
    expanded = _windows_expanded_length(command, additions, cwd, env)
    if expanded >= procs.CMD_LINE:
        raise ToolError(_CMD_LINE_LIMIT.format(
            table=TABLE, scope=scope, length=expanded, count=file_count, limit=procs.CMD_LINE,
        ))


def _run_template(scope: str, lane, template: str, files: list[str], lent: _Lent) -> ScopeRun:
    import subprocess
    from .lane_command import launch_spec
    from .procs import prepare_template, run_owned

    spec = launch_spec(lent.root, lane)
    cwd_files = _cwd_files(files, lane.cwd)
    command, additions = prepare_template(template, {"files": cwd_files})
    env = spec.child_env(additions)
    _check_windows_command_line(scope, command, additions, spec.cwd, env, len(cwd_files))
    remaining = lent.end - time.monotonic()
    if remaining <= 0:
        raise subprocess.TimeoutExpired(command, 0)
    started = time.monotonic()
    proc = run_owned(command, timeout=remaining, cwd=spec.cwd, env=env,
                     owner=lent.owner, capture_output=True)
    return ScopeRun(scope, lane.name, proc.returncode, time.monotonic() - started,
                    _failed_tail(proc, lane, lent))


def _live_measured(reported, key: str, measured: set[str]) -> bool:
    rel = reported(key)
    return key not in reported.unplaced and rel in measured


def _refuse_live_keys(keys, lane, live: Path, measured: set[str]) -> None:
    from .named import first_few
    from .repopath import Reported

    reported = Reported(live)
    inside = sorted(key for key in keys if _live_measured(reported, key, measured))
    if inside:
        raise ToolError(_LIVE_CHECKOUT.format(lane=lane.name, n=len(inside),
                                              names=first_few(inside), table=TABLE))


def _placed(fmt, lane, artifact: Path, lent: _Lent, measured: set[str]) -> _Coverage:
    from .repopath import Reported

    functions, evidence, _digest = fmt.read(lane, lent.root, artifact)
    missing = fmt.missing(lane, lent.root, artifact)
    reported = Reported(lent.root)
    keys = {key: reported(key) for key in {*functions, *evidence, *missing}}
    _refuse_live_keys(list(reported.unplaced), lane, lent.live, measured)
    return _Coverage(*({keys[key]: value for key, value in found.items()}
                       for found in (functions, evidence, missing)))


def _measured(scope: str, lane, template: str, files: list[str],
              lent: _Lent, measured: set[str]) -> tuple[ScopeRun, _Coverage | None]:
    from .coverage_format import lane_format

    artifact = lent.root / lane.artifact
    artifact.unlink(missing_ok=True)
    run = _run_template(scope, lane, template, files, lent)
    if artifact.is_file():
        return run, _placed(lane_format(lane), lane, artifact, lent, measured)
    if run.runner_exit == 0:
        raise ToolError(_NO_ARTIFACT.format(table=TABLE, scope=scope, artifact=lane.artifact,
                                            lane=lane.name))
    return run, None


# --- the answer for one scope ------------------------------------------------------

def _held(paths: list[str], tree: Path) -> list[str]:
    return [path for path in paths if (tree / path).is_file()]


def _records(paths: list[str], tree: Path) -> dict:
    from .analyze import analyze_source, read_source

    return {path: analyze_source(path, read_source(str(tree / path)), note=False) for path in paths}


def _unrun(row, spans, dead) -> tuple[int, ...]:
    changed = {line for lo, hi in spans for line in range(lo, hi + 1)}
    return tuple(sorted(changed.intersection(range(row.start, row.end + 1), dead)))


def _loaded(path: str, records: dict, missing: dict) -> bool:
    dead = missing.get(path)
    return dead is not None and not {record.start for record in records[path]} <= dead


def _scored_rows(scope: str, records: dict, coverage: _Coverage, cfg) -> list:
    from .score import score_rows
    from .snapshot import build_inventory_rows

    rows = build_inventory_rows({scope: [record for found in records.values() for record in found]})
    return score_rows(rows, coverage.functions, lane_scopes={scope}, target=cfg.target,
                      scope_targets=cfg.scope_targets, cc_only_scopes=cfg.coverage_optional_scopes,
                      evidence_by_path={path: [found] for path, found in coverage.evidence.items()})


def _touched(scored, records: dict, coverage: _Coverage, ranges: dict) -> list[StepRow]:
    from .gate import touches

    rows = []
    for row in scored:
        spans = ranges.get(row.path, ())
        if touches(row, spans):
            rows.append(StepRow(row.path, row.long_name, row.start, row.ccn, row.crap, row.cov,
                                _unrun(row, spans, coverage.missing.get(row.path, ())),
                                _loaded(row.path, records, coverage.missing), row.remedy))
    return rows


def _unread(records: dict) -> list[UnreadFile]:
    from .merge import UnanalyzableFile

    return [UnreadFile(path, found.reason) for path, found in records.items()
            if isinstance(found, UnanalyzableFile)]


# --- the step ----------------------------------------------------------------------

class _Scope(NamedTuple):
    run: ScopeRun
    rows: list
    unread: list


def _scope_answer(scope: str, files: list[str], step: _Step, lane, cfg, lent: _Lent,
                  ranges: dict) -> _Scope:
    scored_files = _held(step.scored[scope], lent.root)
    run, coverage = _measured(scope, lane, dict(cfg.step_coverage)[scope], files, lent,
                              set(scored_files))
    records = _records(scored_files, lent.root)
    if coverage is None:
        return _Scope(run, [], _unread(records))
    scored = _scored_rows(scope, records, coverage, cfg)
    return _Scope(run, _touched(scored, records, coverage, ranges), _unread(records))


def _below_top(root: Path) -> Path:
    from .gitio import worktree_root

    return root.resolve().relative_to(worktree_root(root))


def _lent_answers(root: Path, cfg, step: _Step, lanes: dict, snapshot,
                  limit: float) -> list[_Scope] | None:
    """Each scope with a routed file the lent tree holds; None when the request
    deadline expires before all scopes finish."""
    import subprocess
    from .diffparse import changed_ranges
    from .gitio import snapshot_patch
    from .mutate_pool import lend_tree
    from .procs import own_processes

    ranges = changed_ranges(snapshot_patch(root, snapshot))
    links = _node_module_links(root, lanes)
    end = time.monotonic() + limit
    try:
        with lend_tree(root, snapshot.commit, links=links) as tree, own_processes(()) as owner:
            lent = _Lent(tree / _below_top(root), root, owner, end)
            held = {scope: _held(step.routed[scope], lent.root) for scope in sorted(step.routed)}
            return [_scope_answer(scope, files, step, lanes[scope], cfg, lent, ranges)
                    for scope, files in held.items() if files]
    except subprocess.TimeoutExpired:
        return None


def _finish(root: Path, answer: StepAnswer, recorded: dict[str, str], files: tuple[str, ...],
            *, timed_out: bool, persist: bool) -> StepAnswer:
    if persist and not _publish(root, answer, recorded, files, timed_out=timed_out):
        return answer._replace(delivery="dropped", moved_files=(), git_error=None, reused=False)
    if timed_out:
        return answer._replace(delivery="expired", moved_files=(), git_error=None, reused=False)
    state, changed, git_error = _delivery_state(root, recorded)
    return answer._replace(delivery=state, moved_files=changed, git_error=git_error, reused=False)


def _measure_step(root: Path, cfg, step: _Step, lanes: dict, snapshot,
                  normalized: tuple[str, ...], requested_at: str, limit: float,
                  persist: bool) -> StepAnswer:
    if not step.routed:
        empty = StepAnswer(step.changed, untemplated=step.untemplated, left_out=step.left_out,
                           tree=snapshot.tree, commit=snapshot.commit, parent=snapshot.parent,
                           requested_at=requested_at, deadline=limit)
        return _finish(root, empty, {}, normalized, timed_out=False, persist=persist)
    recorded = lane_sources.tree_record(root, snapshot.tree, _selected(snapshot.changed, normalized))
    answers = _lent_answers(root, cfg, step, lanes, snapshot, limit)
    if answers is None:
        expired = StepAnswer(step.changed, untemplated=step.untemplated, left_out=step.left_out,
                             tree=snapshot.tree, commit=snapshot.commit, parent=snapshot.parent,
                             requested_at=requested_at, deadline=limit, delivery="expired")
        return _finish(root, expired, recorded, normalized, timed_out=True, persist=True)
    built = _answer(step, answers, snapshot, requested_at, limit)
    return _finish(root, built, recorded, normalized, timed_out=False, persist=True)


def measure(root: Path, cfg, files: tuple[str, ...] = (), *,
            deadline: float | None = None) -> StepAnswer:
    """Measure the step in a lent worktree, enforcing one request deadline,
    reusing a fresh answer for the same tree, and dropping superseded results.

    Raises ConfigError for an input refusal, ToolError when a template exits 0
    and writes no artifact or its artifact measured the live checkout."""
    from .gitio import snapshot_commit

    override = _validate_deadline(deadline)
    normalized = tuple(sorted(set(files)))
    templates = _templates(root, cfg, normalized)
    snapshot = snapshot_commit(root)
    requested_at = _now_iso()
    step = _step(snapshot.changed, cfg, templates, normalized)
    lanes = {scope: _owning_lane(scope, cfg) for scope in sorted(step.routed)}
    _refuse_containers(lanes, templates)
    limit = _deadline_seconds(lanes, override)
    reused = _reusable(root, snapshot.tree, normalized) if templates else None
    if reused is not None:
        return reused
    return _measure_step(root, cfg, step, lanes, snapshot, normalized,
                         requested_at, limit, bool(templates))


def _templates(root: Path, cfg, files: tuple[str, ...]) -> dict:
    from .gitio import has_commit
    from .universe import route_to_templates

    if not has_commit(root, "HEAD"):
        raise ConfigError(_UNBORN.format(root=root))
    templates = dict(cfg.step_coverage)
    if files:
        route_to_templates(files, cfg.scope_paths, templates, TABLE)
    return templates


def _answer(step: _Step, answers: list[_Scope], snapshot, requested_at: str,
            limit: float) -> StepAnswer:
    rows: list[StepRow] = []
    unread: list[UnreadFile] = []
    for answer in answers:
        rows += answer.rows
        unread += answer.unread
    rows.sort(key=lambda row: (row.path, row.line))
    return StepAnswer(step.changed, tuple(rows), tuple(unread), tuple(answer.run for answer in answers),
                      step.untemplated, step.left_out, snapshot.tree, snapshot.commit, snapshot.parent,
                      requested_at, limit)


# --- the text --------------------------------------------------------------------------

def _lines_said(row: StepRow) -> str:
    said = [] if row.loaded else ["no test loads this file"]
    if row.uncovered_changed_lines:
        said.append("changed lines no test ran: " + ",".join(map(str, row.uncovered_changed_lines)))
    return "; ".join(said) or "every changed line ran"


def _row_line(row: StepRow) -> str:
    return (f"  {row.path}:{row.line}  {row.function}  ccn {row.ccn}  cov {row.cov:.0%}  "
            f"crap {row.crap:.1f}  {row.remedy}; {_lines_said(row)}")


def _run_line(run: ScopeRun) -> str:
    return f"  scope {run.scope!r}: lane {run.lane!r}, runner exit {run.runner_exit}, {run.seconds:.1f}s"


def _untemplated_line(untemplated) -> list[str]:
    if not untemplated:
        return []
    total = sum(count for _, count in untemplated)
    names = ", ".join(f"{scope} ({count})" for scope, count in untemplated)
    return [f"  not measured: {total} changed file(s) in scopes with no [crapkit.{TABLE}] "
            f"template: {names}"]


def _delivery_tail(answer: StepAnswer) -> list[str]:
    if answer.delivery == "moved":
        names = ", ".join(shown(path) for path in answer.moved_files)
        return [f"  delivery: moved ({names})"]
    if answer.delivery == "unknown":
        return [f"  delivery: unknown ({answer.git_error})"]
    return []


def _header(answer: StepAnswer) -> str:
    if not answer.changed:
        suffix = " (reused)" if answer.reused else ""
        return f"step-coverage: nothing changed since HEAD{suffix}"
    note = "advisory, writes no run; reused" if answer.reused else "advisory, writes no run"
    return f"step-coverage: {answer.changed} changed file(s), {len(answer.rows)} function(s) touched ({note})"


def render(answer: StepAnswer) -> str:
    """The answer as text: special delivery lines for dropped, expired or none;
    otherwise the header, each scope's run, touched functions, unread files and
    any moved/unknown delivery line."""
    if answer.delivery == "dropped":
        return "step-coverage: dropped: a newer step was measured"
    if answer.delivery == "expired":
        return f"step-coverage: no answer: deadline {answer.deadline:g} s passed"
    if answer.delivery == "none":
        return "step-coverage: delivery none (no answer recorded)"
    return "\n".join([_header(answer), *map(_run_line, answer.scopes), *map(_row_line, answer.rows),
                      *(f"  unread {shown(item.path)}: {item.reason}" for item in answer.unread),
                      *_untemplated_line(answer.untemplated), *_delivery_tail(answer)])


def render_delivery(delivery: Delivery) -> str:
    """Text view for `crapkit step-coverage --last`."""
    if delivery.state == "none":
        return "step-coverage: delivery none (no answer recorded)"
    if delivery.state == "expired":
        limit = delivery.answer.deadline if delivery.answer else 0
        return f"step-coverage: delivery expired (no answer: deadline {limit:g} s passed)"
    shown_answer = delivery.answer._replace(delivery=delivery.state, moved_files=delivery.moved_files,
                                            git_error=delivery.git_error, reused=False)
    body = render(shown_answer)
    return f"{body}\n  delivery: fresh" if delivery.state == "fresh" else body
