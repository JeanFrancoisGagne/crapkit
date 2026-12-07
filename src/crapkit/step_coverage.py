"""`crapkit step-coverage`: the functions a step changed, measured before verify.

A step is the working tree against HEAD. gitio writes it as a commit no ref
names, mutate's pool lends a worktree at that commit, and each scope a changed
file belongs to runs its `[crapkit.step_coverage]` template there, started the
way the first lane claiming the scope starts its command (cwd, `[lane.env]`,
UTF-8 stdio). The lane's format reads the artifact the template wrote in the
lent tree, score joins it to the changed files' functions as `coverage` does,
and the gate module's touch rule keeps the functions a changed line touches.

Advisory: it writes no run and is never a baseline. The store, `.crapkit/cov/`,
the lane logs and the marks file stay as they were, and so do HEAD, the index
and the working tree. The MCP server and claude-hook never import it.
"""
from __future__ import annotations

import posixpath
import time
from collections import Counter
from itertools import filterfalse
from pathlib import Path
from typing import NamedTuple

from .analyze import analyze_source, read_source
from .coverage_format import lane_format
from .diffparse import changed_ranges
from .errors import UNREAD_NAME_REASON, ConfigError, ToolError, UnreadableNameError
from .gate import touches
from .gitio import has_commit, snapshot_commit, snapshot_patch, worktree_root
from .gitpaths import readable, shown
from .lane_command import launch_spec, refuse_container_python
from .merge import UnanalyzableFile
from .mutate_pool import lend_tree
from .named import first_few
from .packet import lane_for
from .procs import own_processes, prepare_template, run_owned
from .repopath import Reported
from .score import score_rows
from .snapshot import build_inventory_rows
from .universe import claiming_scope, owning_scope, path_matchers, route_to_templates

TABLE = "step_coverage"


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
    the runner's exit and its wall seconds. The runner's output stays off
    stdout, which holds the answer; `tail` keeps its last lines when it failed."""
    scope: str
    lane: str
    runner_exit: int
    seconds: float
    tail: tuple[str, ...] = ()


class StepAnswer(NamedTuple):
    """`changed` counts the step's changed files (the named ones, when FILE
    narrows it); 0 is an empty step. `untemplated` counts the changed files of
    each scope with no template, and `left_out` holds each changed name that
    is not UTF-8 and that no scope takes."""
    changed: int
    rows: tuple[StepRow, ...] = ()
    unread: tuple[UnreadFile, ...] = ()
    scopes: tuple[ScopeRun, ...] = ()
    untemplated: tuple[tuple[str, int], ...] = ()
    left_out: tuple[str, ...] = ()
    tree: str = ""
    commit: str = ""
    parent: str = ""

    def to_json(self) -> dict:
        """The schema 2 payload body; `_print_json` adds schema, status and exit."""
        return {
            "tree": self.tree,
            "commit": self.commit,
            "parent": self.parent,
            "scopes": [_scope_json(run) for run in self.scopes],
            "functions": [_row_json(row) for row in self.rows],
            "unread_files": [_unread_json(item) for item in self.unread],
            "writes_run": False,
        }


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
    """A name that is not UTF-8 and that a scope takes gets the rename sentence,
    as a scan refuses it."""
    claimed = [name for name in unreadable if claiming_scope(name, cfg) is not None]
    if claimed:
        raise UnreadableNameError(f"{shown(claimed[0])}: {UNREAD_NAME_REASON}", claimed)


def _readable_names(selected: list[str], cfg) -> tuple[list[str], tuple[str, ...]]:
    """(the UTF-8 names, the names that are not UTF-8 and that no scope takes)."""
    unreadable = tuple(filterfalse(readable, selected))
    _refuse_claimed(unreadable, cfg)
    return list(filter(readable, selected)), unreadable


def _owners(names: list[str], cfg) -> dict[str, str | None]:
    matchers = path_matchers(cfg.scope_paths)
    return {path: owning_scope(path, matchers) for path in names}


def _untemplated(owners: dict[str, str | None], templates: dict) -> tuple[tuple[str, int], ...]:
    counts = Counter(owner for owner in owners.values() if owner not in {None, *templates})
    return tuple(sorted(counts.items()))


def _refuse_untemplated(names: list[str], owned: list[str]) -> None:
    if names and not owned:
        raise ConfigError(_NO_TEMPLATED_SCOPE.format(n=len(names), table=TABLE))


def _candidates(names: list[str], owners: dict, templates: dict, files: tuple[str, ...]) -> list[str]:
    """What the template runs on: the named files, or every changed file a
    templated scope owns, refused when the step holds files and none is one."""
    if files:
        return names
    owned = [path for path in names if owners[path] in templates]
    _refuse_untemplated(names, owned)
    return owned


def _scored(routed: dict[str, list[str]], cfg) -> dict[str, list[str]]:
    """The routed files the scan's rule gives the same scope: a test file or a
    file in no language of the scope runs the template and is never scored."""
    return {scope: [path for path in paths if claiming_scope(path, cfg) == scope]
            for scope, paths in routed.items()}


def _step(changed: tuple[str, ...], cfg, templates: dict, files: tuple[str, ...]) -> _Step:
    """The step's files, routed by the test-scoped rule. With no FILE every
    changed file a templated scope owns; FILE narrows to the named ones."""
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
    """The first visible lane claiming the scope, in config order, which supplies
    the launch spec and the artifact's path and format."""
    lane = lane_for(scope, cfg.visible_lanes)
    if lane is None:
        raise ConfigError(_NO_LANE.format(scope=scope, table=TABLE))
    return lane


def _refuse_containers(lanes: dict, templates: dict) -> None:
    """The lane runner's own refusal of a pytest command in a container, asked
    of each template with its owning lane's container_ok. Its sentence, at
    exit 3: here it refuses an input before anything runs."""
    try:
        for scope, lane in lanes.items():
            refuse_container_python(templates[scope], lane.container_ok, lane.name)
    except ToolError as refused:
        raise ConfigError(str(refused)) from refused


# --- running one scope's template ----------------------------------------------

_NO_ARTIFACT = ("the [crapkit.{table}] template for scope {scope!r} exited 0 and wrote no "
                "artifact at {artifact}, where lane {lane!r} reads it; make the template "
                "write that file, in the format the lane's parser reads")
_LIVE_CHECKOUT = ("lane {lane!r}'s artifact names {n} file(s) in the live checkout ({names}): "
                  "the tests loaded the live checkout, not the step's snapshot, so no number "
                  "here is the step's; keep the [crapkit.{table}] command cwd-relative, since "
                  "an editable install of this checkout imports the live code")


class _Lent(NamedTuple):
    """The lent tree at the config root's place in it, the live root, and the
    owner every template runs under."""
    root: Path
    live: Path
    owner: object


class _Coverage(NamedTuple):
    """One artifact, keyed by the lent tree's root-relative paths."""
    functions: dict
    evidence: dict
    missing: dict


def _cwd_files(files: list[str], cwd: str) -> list[str]:
    """`{files}` as the shell in the lane's cwd reads them."""
    return [posixpath.relpath(path, cwd) for path in files] if cwd else files


# How many of a failed runner's last lines the answer keeps.
_TAIL_LINES = 20


def _tail(proc) -> tuple[str, ...]:
    if proc.returncode == 0:
        return ()
    return tuple((proc.stdout + proc.stderr).splitlines()[-_TAIL_LINES:])


def _run_template(scope: str, lane, template: str, files: list[str], lent: _Lent) -> ScopeRun:
    spec = launch_spec(lent.root, lane)
    command, additions = prepare_template(template, {"files": _cwd_files(files, lane.cwd)})
    started = time.monotonic()
    proc = run_owned(command, cwd=spec.cwd, env=spec.child_env(additions), owner=lent.owner,
                     capture_output=True)
    return ScopeRun(scope, lane.name, proc.returncode, time.monotonic() - started, _tail(proc))


def _places(reported: Reported, key: str) -> bool:
    reported(key)
    return key not in reported.unplaced


def _refuse_live_keys(keys, lane, live: Path) -> None:
    """An absolute key the lent tree does not hold that the live root places:
    the tests imported the live checkout. repopath's reported entry decides
    where a key lands, never a compare of its own."""
    reported = Reported(live)
    inside = sorted(key for key in keys if _places(reported, key))
    if inside:
        raise ToolError(_LIVE_CHECKOUT.format(lane=lane.name, n=len(inside),
                                              names=first_few(inside), table=TABLE))


def _placed(fmt, lane, artifact: Path, lent: _Lent) -> _Coverage:
    """The artifact read in the lane's format, each key placed by the reported
    entry rooted at the lent tree."""
    functions, evidence, _digest = fmt.read(lane, lent.root, artifact)
    missing = fmt.missing(lane, lent.root, artifact)
    reported = Reported(lent.root)
    keys = {key: reported(key) for key in {*functions, *evidence, *missing}}
    _refuse_live_keys(list(reported.unplaced), lane, lent.live)
    return _Coverage(*({keys[key]: value for key, value in found.items()}
                       for found in (functions, evidence, missing)))


def _measured(scope: str, lane, template: str, files: list[str],
              lent: _Lent) -> tuple[ScopeRun, _Coverage | None]:
    """The scope's run, and its artifact when one was written. A run that
    exits 0 and writes none is refused; a failed run's missing artifact is the
    failure the exit already reports."""
    artifact = lent.root / lane.artifact
    artifact.unlink(missing_ok=True)
    run = _run_template(scope, lane, template, files, lent)
    if artifact.is_file():
        return run, _placed(lane_format(lane), lane, artifact, lent)
    if run.runner_exit == 0:
        raise ToolError(_NO_ARTIFACT.format(table=TABLE, scope=scope, artifact=lane.artifact,
                                            lane=lane.name))
    return run, None


# --- the answer for one scope ------------------------------------------------------

def _held(paths: list[str], tree: Path) -> list[str]:
    """The paths the lent tree holds: a file the step deleted, or renamed
    away, is gone from it, and a template given its name would fail."""
    return [path for path in paths if (tree / path).is_file()]


def _records(paths: list[str], tree: Path) -> dict:
    """Each held file's functions as the snapshot holds it."""
    return {path: analyze_source(path, read_source(str(tree / path)), note=False) for path in paths}


def _unrun(row, spans, dead) -> tuple[int, ...]:
    """The changed lines inside the function that the artifact says never ran."""
    changed = {line for lo, hi in spans for line in range(lo, hi + 1)}
    return tuple(sorted(changed.intersection(range(row.start, row.end + 1), dead)))


def _loaded(path: str, records: dict, missing: dict) -> bool:
    """Did any test load the file? The artifact names it, and some function's
    def line ran: a module no test imports runs none of them, and coverage.py
    lists it with every line missing when its `source` reaches it."""
    dead = missing.get(path)
    return dead is not None and not {record.start for record in records[path]} <= dead


def _scored_rows(scope: str, records: dict, coverage: _Coverage, cfg) -> list:
    rows = build_inventory_rows({scope: [record for found in records.values() for record in found]})
    return score_rows(rows, coverage.functions, lane_scopes={scope}, target=cfg.target,
                      scope_targets=cfg.scope_targets, cc_only_scopes=cfg.coverage_optional_scopes,
                      evidence_by_path={path: [found] for path, found in coverage.evidence.items()})


def _touched(scored, records: dict, coverage: _Coverage, ranges: dict) -> list[StepRow]:
    rows = []
    for row in scored:
        spans = ranges.get(row.path, ())
        if touches(row, spans):
            rows.append(StepRow(row.path, row.long_name, row.start, row.ccn, row.crap, row.cov,
                                _unrun(row, spans, coverage.missing.get(row.path, ())),
                                _loaded(row.path, records, coverage.missing), row.remedy))
    return rows


def _unread(records: dict) -> list[UnreadFile]:
    return [UnreadFile(path, found.reason) for path, found in records.items()
            if isinstance(found, UnanalyzableFile)]


# --- the step ----------------------------------------------------------------------

class _Scope(NamedTuple):
    run: ScopeRun
    rows: list
    unread: list


def _scope_answer(scope: str, files: list[str], step: _Step, lane, cfg, lent: _Lent,
                  ranges: dict) -> _Scope:
    """One scope measured over `files`, its routed files the lent tree holds."""
    run, coverage = _measured(scope, lane, dict(cfg.step_coverage)[scope], files, lent)
    records = _records(_held(step.scored[scope], lent.root), lent.root)
    if coverage is None:
        return _Scope(run, [], _unread(records))
    scored = _scored_rows(scope, records, coverage, cfg)
    return _Scope(run, _touched(scored, records, coverage, ranges), _unread(records))


def _below_top(root: Path) -> Path:
    """The config root's place under its checkout's top: a monorepo member
    runs its templates at the same place in the lent tree."""
    return root.resolve().relative_to(worktree_root(root))


def _lent_answers(root: Path, cfg, step: _Step, lanes: dict, snapshot) -> list[_Scope]:
    """Each scope with a routed file the lent tree holds. A scope the step
    only deleted from has no function to score, so its template never runs."""
    ranges = changed_ranges(snapshot_patch(root, snapshot))
    with lend_tree(root, snapshot.commit) as tree, own_processes(()) as owner:
        lent = _Lent(tree / _below_top(root), root, owner)
        held = {scope: _held(step.routed[scope], lent.root) for scope in sorted(step.routed)}
        return [_scope_answer(scope, files, step, lanes[scope], cfg, lent, ranges)
                for scope, files in held.items() if files]


def measure(root: Path, cfg, files: tuple[str, ...] = ()) -> StepAnswer:
    """The step's answer: one StepRow per function a changed line touches, in
    every scope a templated step file belongs to. `files` are root-relative
    paths in git's spelling; given, they narrow the step to themselves.

    Raises ConfigError for an input refusal, ToolError when a template exits 0
    and writes no artifact or its artifact measured the live checkout."""
    templates = _templates(root, cfg, files)
    snapshot = snapshot_commit(root)
    step = _step(snapshot.changed, cfg, templates, tuple(files))
    if not step.routed:
        return StepAnswer(step.changed, untemplated=step.untemplated, left_out=step.left_out,
                          tree=snapshot.tree, commit=snapshot.commit, parent=snapshot.parent)
    lanes = {scope: _owning_lane(scope, cfg) for scope in sorted(step.routed)}
    _refuse_containers(lanes, templates)
    return _answer(step, _lent_answers(root, cfg, step, lanes, snapshot), snapshot)


def _templates(root: Path, cfg, files: tuple[str, ...]) -> dict:
    """The step_coverage templates, once the refusals that need no snapshot
    have passed: an unborn HEAD, and a named file no template runs."""
    if not has_commit(root, "HEAD"):
        raise ConfigError(_UNBORN.format(root=root))
    templates = dict(cfg.step_coverage)
    if files:
        route_to_templates(files, cfg.scope_paths, templates, TABLE)
    return templates


def _answer(step: _Step, answers: list[_Scope], snapshot) -> StepAnswer:
    rows: list[StepRow] = []
    unread: list[UnreadFile] = []
    for answer in answers:
        rows += answer.rows
        unread += answer.unread
    rows.sort(key=lambda row: (row.path, row.line))
    return StepAnswer(step.changed, tuple(rows), tuple(unread), tuple(answer.run for answer in answers),
                      step.untemplated, step.left_out, snapshot.tree, snapshot.commit, snapshot.parent)


# --- the text --------------------------------------------------------------------------

def _lines_said(row: StepRow) -> str:
    """Whether a test loads the file, then the changed lines no test ran. A
    file coverage.py lists from its `source` and no test imports has both."""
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


def render(answer: StepAnswer) -> str:
    """The answer as text: a header, each scope's run, one line per touched
    function, the unread files and the untemplated count."""
    if not answer.changed:
        return "step-coverage: nothing changed since HEAD"
    head = (f"step-coverage: {answer.changed} changed file(s), {len(answer.rows)} function(s) "
            "touched (advisory, writes no run)")
    return "\n".join([head, *map(_run_line, answer.scopes), *map(_row_line, answer.rows),
                      *(f"  unread {shown(item.path)}: {item.reason}" for item in answer.unread),
                      *_untemplated_line(answer.untemplated)])
