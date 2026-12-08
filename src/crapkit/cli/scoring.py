"""The scoring pipeline and the commands built on it: `inventory` (complexity
snapshot), `coverage` (lanes run, coverage joined onto a fresh inventory, scored
run written) and `rescore` (fresh complexity for named files over the latest
run's coverage or a coverage artifact the caller names, plus its --gate
policy). The lane runner lives here because scoring is what lanes exist to
feed; `verify` borrows _scored_run from it."""
from __future__ import annotations

import argparse
import sys
from collections.abc import Mapping
from contextlib import closing, contextmanager
from functools import cache, partial
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, NamedTuple

from .. import __version__
from ..cache import merged_cache
from ..config import HELD_OUT
from ..errors import UNREAD_NAME_REASON, ConfigError, CrapkitError, GitError, ToolError
from ..gate import WHOLE, ChangedFile, CrapBound, Function, GateResult, Unread, UnreadableName, judge
from ..gitpaths import shown
from ..invariants import check_rows
from ..gitio import GitFacts, ls_files
from ..keys import MarkIndex
from ..invocation import _self
from ..lane_command import refuse_lint
from ..repopath import typed_path
from ..snapshot import build_inventory_rows, tsv_lines
from ..store import SnapshotStore
from ..universe import assign_files, claiming_scope
from ..uncovered import DeadLineFold
from ._shared import (_analysis_tools, _command_root, _emit_findings, _file_sizer, _gate_line,
                      _lane_lint_pointer, _latest_scored, _load_repo_config, _load_sources,
                      _print_json, _print_unread, _ratchet_entries, _ratchet_key_version,
                      _refuse_unwritable_outputs,
                      _repo_out_path, _say_left_out, _scan, _scored_arguments, _stand,
                      _unreadable_json, _write_tsv)

if TYPE_CHECKING:
    from ..verify import GateViolation


def _tracked_files(files_by_scope: dict) -> list[str]:
    """Every scope's files flattened into one sorted list, each path once."""
    return sorted({f for files in files_by_scope.values() for f in files})


def _present_on_disk(root: Path, tracked: list[str]) -> list[str]:
    """Keep the tracked paths that exist, naming each dropped one on stderr in
    `tracked`'s order. A set difference named them in hash order, which moves
    with the per-process string hash seed, so one tree printed another order on
    every run."""
    # git ls-files lists staged deletions too; a tracked-but-absent file has no
    # functions and must not crash the run
    present = []
    for path in tracked:
        if (root / path).is_file():
            present.append(path)
        else:
            print(f"crapkit: tracked file missing from working tree, skipped: {path}",
                  file=sys.stderr)
    return present


def _records_by_scope(files_by_scope: dict, records_by_path: dict) -> dict:
    """Regroup per-file analysis records under the scope that owns each file.

    A scope's file list comes from git, so it can name a path the analysis never
    saw — one `_present_on_disk` dropped. Those files contribute no records.
    """
    return {
        scope: [r for f in files for r in records_by_path.get(f, ())]
        for scope, files in files_by_scope.items()
    }


def _analysis_workers(cfg) -> int | None:
    """Requested pool ceiling; zero delegates to the shared resource policy."""
    return cfg.analysis_workers or None


def _analyzed_corpus(root: Path, cache_path: Path, flat: list,
                     workers: int | None = None, worker_budget: int = 0) -> tuple[dict, int]:
    """Analyze the whole corpus cache-first and write the rebuilt cache back.

    The prior cache dies with this frame on purpose: it holds a second copy of
    every record on a warm corpus, and nothing downstream reads it.
    """
    _, analyze_files, load_cache, save_cache = _analysis_tools()
    prior = load_cache(cache_path)
    records_by_path, cache_hits, new_cache = analyze_files(
        root, flat, cache=prior, workers=workers, worker_budget=worker_budget)
    # Saved unmerged on purpose: this rebuild is the one point that evicts the
    # entries for content no longer in the corpus.
    save_cache(cache_path, new_cache, prior=prior)
    return records_by_path, cache_hits


class _Corpus(NamedTuple):
    """What the analyzed file list came to: files in, files the byte ceiling
    cut, {path: why} for the files no reader could read, {scope: files} for
    the declared scopes that scored no function, and the unreadable names no
    scope takes, left out."""
    files: int
    skipped_max_bytes: int
    unread: dict = {}
    empty_scopes: dict = {}
    unreadable: tuple[str, ...] = ()


def _empty_scopes(cfg, by_scope: dict, unread: dict) -> dict[str, int]:
    """{scope: its file count} for every declared scope that claims no file, or
    whose every file no reader could read: it scored no function, and a run
    with nothing scored in it reads as 0 over the ceiling."""
    return {s.name: len(by_scope.get(s.name, ())) for s in cfg.scopes
            if set(by_scope.get(s.name, ())) <= unread.keys()}


def _empty_scope_line(scope, files: int) -> str:
    if files:
        return (f"warning: scope {scope.name!r} scored no function: no reader could read any "
                f"of its {files} file(s), named above")
    return (f"warning: scope {scope.name!r} claims no file (paths: {', '.join(scope.paths)}; "
            f"languages: {', '.join(scope.languages)}), so none of its code was scored; point "
            f"its paths and languages at the code in crapkit.toml, and `{_self()} doctor` "
            "lists the files each scope claims")


def _warn_empty_scopes(cfg, empty: dict[str, int]) -> None:
    for scope in cfg.scopes:
        if scope.name in empty:
            print(_empty_scope_line(scope, empty[scope.name]), file=sys.stderr)


def _run_versions(cfg, lizard_version: str) -> dict:
    """The tool_versions a run records: the three keys verify --json prints, and
    the store-only analysis number per language, reader number per parser, and
    each scope's stamp (`ratchet.running_stamp`)."""
    from ..analyze import ANALYSIS_VERSION, ANALYSIS_VERSIONS
    from ..coverage_format import READER_VERSIONS
    from ..ratchet import running_stamp

    return {"crapkit": __version__, "lizard": lizard_version,
            "analysis_version": str(ANALYSIS_VERSION),
            "analysis_versions": dict(ANALYSIS_VERSIONS), "reader_versions": dict(READER_VERSIONS),
            "scope_stamps": {name: stamp._asdict()
                             for name, stamp in running_stamp(cfg).scopes.items()}}


def _build_inventory(root: Path, cfg, git=None) -> tuple[str, list, _Corpus, int, dict]:
    """Shared by inventory/coverage: returns (commit, rows, corpus, cache_hits, tool_versions)."""
    lizard, *_ = _analysis_tools()
    from ..analyze import unread_reasons
    facts = git or GitFacts(root)
    commit = facts.head_commit()
    universe = _scan(root, list(facts.tracked_files()), cfg)
    _say_left_out(universe.unreadable)
    flat = _present_on_disk(root, _tracked_files(universe.by_scope))
    records_by_path, cache_hits = _analyzed_corpus(
        root, root / ".crapkit" / "cache.json", flat, _analysis_workers(cfg), cfg.analysis_worker_budget)
    rows = build_inventory_rows(_records_by_scope(universe.by_scope, records_by_path))
    tool_versions = _run_versions(cfg, lizard.version)
    unread = unread_reasons(records_by_path)
    empty = _empty_scopes(cfg, universe.by_scope, unread)
    _warn_empty_scopes(cfg, empty)
    corpus = _Corpus(len(flat), len(universe.oversized), unread, empty, universe.unreadable)
    return commit, rows, corpus, cache_hits, tool_versions


def _record_twin_index(root: Path, store: SnapshotStore, run_id: int) -> None:
    """Store the run's shingle index beside its rows, so the first brief opens
    one file and duplication reads its owner lists back.

    Read back from the store, not taken from the rows in hand: brief and
    duplication build from `read_rows`, and so does this. verify skips it, since
    it runs on every commit; the first reader of a verify run stores it."""
    from ..dup import run_index

    rows = store.read_rows(run_id)
    run_index(store, run_id, rows, lambda: _load_sources(root, {r.path for r in rows}))


def _store_record_fields(root: Path, store: SnapshotStore, run_id: int, rows: list) -> None:
    """Compute and store any extender-registered fields beside the written run."""
    from .. import record_fields

    values = record_fields.compute_for_run(root, rows)
    if values:
        store.write_fields(run_id, values, kinds=record_fields.field_kinds())


def cmd_inventory(args: argparse.Namespace) -> int:
    from .. import record_fields

    root = _command_root(args.repo)
    cfg = _load_repo_config(root)
    _lane_lint_pointer(root, cfg)
    _refuse_unwritable_outputs(root, {"--export": args.export})
    record_fields.registered()
    commit, rows, corpus, cache_hits, tool_versions = _build_inventory(root, cfg)
    state_dir = root / ".crapkit"

    db_path = typed_path(args.db) if args.db else state_dir / "crap.sqlite"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    check_rows(rows, cfg.ceiling_of)
    with closing(SnapshotStore(db_path)) as store:
        run_id = store.write_run(commit=commit, tool_versions=tool_versions, rows=rows, kind="inventory")
        _store_record_fields(root, store, run_id, rows)
        _record_twin_index(root, store, run_id)

        if args.export:
            _write_tsv(_repo_out_path(root, args.export, "--export"),
                       tsv_lines(rows, store.read_fields(run_id)))

    summary = {
        "run_id": run_id,
        "commit": commit,
        "files": corpus.files,
        "functions": len(rows),
        "cache_hits": cache_hits,
        "skipped_max_bytes": corpus.skipped_max_bytes,
        "empty_scopes": corpus.empty_scopes,
        "unreadable_names": _unreadable_json(corpus.unreadable),
        "db": str(db_path),
    }
    if args.json:
        _print_json(summary)
    else:
        print(f"run {run_id} @ {commit[:11]}: {summary['functions']} functions "
              f"in {summary['files']} files ({cache_hits} cached) -> {db_path}")
    return 0


def _lane_reuse(fresh, lane, reuse_artifacts: bool, reuse_unchanged: bool):
    """The lane's verdict under --reuse-unchanged, None when that was not asked,
    with one stderr line either way: the commit it reuses, or why it reruns. A
    declined reuse printed nothing, and on a large consumer repo it costs a
    rerun of up to 88 minutes."""
    if reuse_artifacts or not reuse_unchanged:
        return None
    verdict = fresh.reuse(lane)
    _report_reuse(lane.name, verdict, fresh.leaves_out(lane))
    return verdict


def _report_reuse(name: str, verdict, leaves_out: str) -> None:
    """A reuse names what its proof leaves out: gitignored files and whatever
    lives outside the repository never enter it, so an edit there reuses."""
    if not verdict.commit:
        print(f"crapkit: lane {name!r}: rerunning: {verdict.reason}", file=sys.stderr)
        return
    print(f"crapkit: lane {name!r}: measurement inputs unchanged; reusing without rerun "
          f"(artifact built at {verdict.commit[:11]}); its proof leaves out {leaves_out}",
          file=sys.stderr)


def _reuse_decisions(fresh, lanes, reuse_artifacts: bool, reuse_unchanged: bool):
    """Each lane's verdict under --reuse-unchanged, and whether the lane reuses."""
    verdicts = {lane: _lane_reuse(fresh, lane, reuse_artifacts, reuse_unchanged) for lane in lanes}
    return verdicts, {lane: _reused(verdict, reuse_artifacts) for lane, verdict in verdicts.items()}


def _reused(verdict, reuse_artifacts: bool) -> bool:
    return reuse_artifacts or bool(verdict and verdict.commit)


def _record_rerun_reasons(provenance: dict, verdicts: dict) -> None:
    """`rerun_reason` on each lane that succeeded under --reuse-unchanged: ""
    when its artifact was reused, else the reason its stderr line gave."""
    for lane, verdict in verdicts.items():
        if verdict and lane.name in provenance:
            provenance[lane.name]["rerun_reason"] = verdict.reason


def _progress(message: str) -> None:
    """One write, so two lanes reporting at once cannot split each other's line."""
    sys.stderr.write(f"crapkit: {message}\n")


def _run_one_lane(fresh, lane, reuse: bool, dead_lines=None, owner=None):
    """One lane's outcome or the error that failed it; a failed lane never sinks
    the run. The error object, not its text: a refusal carries the sha256 of
    each file the attempt left unwritten, which the fold persists."""
    from ..lanes import run_lane

    try:
        return run_lane(fresh.root, lane, reuse_artifact=reuse, dead_lines=dead_lines,
                        owner=owner, freshness=fresh), ""
    except ToolError as exc:
        return None, exc


def _traced_lane(fresh, lane, reuse: bool, dead_lines=None, owner=None):
    _progress(f"lane {lane.name!r} started")
    outcome = _run_one_lane(fresh, lane, reuse, dead_lines, owner)
    _progress(f"lane {lane.name!r} finished")
    return outcome


def _execute_parallel(fresh, ordered, reuse: dict, max_parallel: int, dead_lines=None,
                      owner=None) -> dict:
    """Lanes are subprocess-bound, so threads are enough: subprocess.run drops the
    GIL for the whole command and each lane streams to its own log file."""
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=max_parallel) as pool:
        futures = {lane: pool.submit(_traced_lane, fresh, lane, reuse[lane], dead_lines, owner)
                   for lane in ordered}
    return {lane: future.result() for lane, future in futures.items()}


def _execute_lanes(fresh, ordered, reuse: dict, max_parallel: int, dead_lines=None,
                   owner=None) -> dict:
    """Lane outcomes, serial below 2 and parallel otherwise."""
    if max_parallel < 2:
        return {lane: _run_one_lane(fresh, lane, reuse[lane], dead_lines, owner)
                for lane in ordered}
    return _execute_parallel(fresh, ordered, reuse, max_parallel, dead_lines, owner)


def _refuse_all_failed(lanes, lane_errors: dict, succeeded: list) -> None:
    # `lane_errors` and not `lanes`: a cc-only repo declares no lanes, so nothing
    # succeeded and nothing failed either, and that run is still a scored run.
    # A held-out lane that failed still writes its run: no agent reader picks
    # the kind, and the harness reads the failure from it.
    if lane_errors and not succeeded and not _holds_held_out(lanes):
        failed = len(lane_errors)
        raise ToolError(f"every lane failed ({failed} of {len(lanes)}); the errors are above")


def _collect_lanes(root: Path, lanes, outcomes: dict):
    """Fold the outcomes back together in DECLARATION order, whatever order they
    finished in, and persist every stamp in one write: the fresh stamps of the
    lanes that succeeded, and the refusal each failed lane's error carries for
    the artifact its attempt left unwritten. Each lane's FileEvidence joins
    evidence_by_path as its own entry under the path: score_rows joins every
    lane on its own and never unions their hits."""
    from ..lanes import refusal_stamp, write_stamps

    coverage_by_path: dict[str, list] = {}
    evidence_by_path: dict[str, list] = {}
    provenance: dict[str, dict] = {}
    lane_errors: dict[str, str] = {}
    stamps: dict[str, dict] = {}
    succeeded = []
    for lane in lanes:
        outcome, error = outcomes[lane]
        if error:
            lane_errors[lane.name] = str(error)
            print(f"crapkit: lane {lane.name!r} FAILED: {error}", file=sys.stderr)
            stamps.update(refusal_stamp(root, lane, error))
            continue
        _gather(coverage_by_path, outcome, evidence_by_path)
        provenance[lane.name] = outcome.provenance
        stamps[lane.artifact] = outcome.stamp
        succeeded.append(lane)
    write_stamps(root, stamps)
    _refuse_all_failed(lanes, lane_errors, succeeded)
    return coverage_by_path, provenance, lane_errors, succeeded, evidence_by_path


def _gather(coverage_by_path: dict, outcome, evidence_by_path: dict) -> None:
    """One lane's function records onto each path's list, and its evidence as
    one more entry on each path's."""
    for path, fns in outcome.coverage.items():
        coverage_by_path.setdefault(path, []).extend(fns)
    for path, evidence in outcome.evidence.items():
        evidence_by_path.setdefault(path, []).append(evidence)


def _run_lanes(root: Path, lanes, reuse_artifacts: bool, scope_paths: dict | None = None,
               reuse_unchanged: bool = False, max_parallel: int = 1, git=None, dead_lines=None):
    from ..lanes import measurement_owner

    with measurement_owner(root, lanes) as owner:
        return _run_owned_lanes(root, lanes, reuse_artifacts, scope_paths, reuse_unchanged,
                                max_parallel, git, dead_lines, owner)


def _run_owned_lanes(root, lanes, reuse_artifacts, scope_paths, reuse_unchanged,
                      max_parallel, git, dead_lines, owner):
    """Run each lane; a failed lane is recorded and skipped, never fatal alone.

    Every reuse decision is taken up front, on one thread: it reads the working
    tree and a lane command WRITES to the working tree, so deciding lane by lane
    would let one lane's output change the next lane's answer. The stamp file is
    read once for the whole command (lane_freshness.Freshness). Results then
    merge in declaration order however the lanes finished, so
    max_parallel_lanes moves wall time only — never a score.
    """
    from ..lane_freshness import Freshness
    from ..lanes import lane_order

    fresh = Freshness(root, lanes, scope_paths, git=git or GitFacts(root))
    verdicts, reuse = _reuse_decisions(fresh, lanes, reuse_artifacts, reuse_unchanged)
    ordered = lane_order(root, list(lanes), fresh.stamps) if max_parallel > 1 else list(lanes)
    outcomes = _execute_lanes(fresh, ordered, reuse, max_parallel, dead_lines, owner)
    if owner is not None:
        owner.check()
    collected = _collect_lanes(root, lanes, outcomes)
    _record_rerun_reasons(collected[1], verdicts)
    return (*collected, _line_verdicts(fresh, collected[3], reuse, outcomes))


def _line_verdicts(fresh, succeeded, reuse: dict, outcomes: dict) -> dict:
    """Each lane that ran or reused, by name, to its line verdict, taken once
    the stamps are written: a lane that ran answers from its new stamp, and a
    reused lane keeps the verdict its stderr warning printed."""
    fresh.restamp({lane.artifact: outcomes[lane][0].stamp for lane in succeeded if not reuse[lane]})
    return {lane.name: fresh.line_verdict(lane) for lane in succeeded}


class _ScoredRun(NamedTuple):
    """One inventory-lanes-score pass, for the two commands that need one.

    Two fields are failures of different kinds and used to sit next to each other
    in an unnamed tuple: `lane_errors` is the lanes that produced no coverage at
    all, keyed by lane name, and `test_failures` is the test ids that failed
    inside the lanes that ran. coverage exits 5 on a lane error and reads no test
    failure; verify refuses to conclude on a lane error and weighs each test
    failure against its baseline. `corpus` and `cache_hits` are coverage's report
    line, which is why verify names neither. `sources` is the run's content
    record for the store (store.write_run), None when git could not give it.
    `freshness` is each succeeded lane's LineVerdict by name, the one verdict
    both payloads print and the reuse warning read."""
    commit: str
    scored: list
    provenance: dict
    lane_errors: dict
    test_failures: set
    tool_versions: dict
    corpus: _Corpus
    cache_hits: int
    dead_lines: DeadLineFold | None = None
    sources: dict | None = None
    freshness: Mapping = MappingProxyType({})


def _scored_run(root: Path, cfg, lanes, *, reuse_artifacts: bool, reuse_unchanged: bool = False,
                git=None) -> _ScoredRun:
    """Shared by coverage/verify: inventory + lanes + score. Returns everything both need.

    `git` is the caller's GitFacts when it already has one — verify asks for the
    dirty set before this runs, and that answer is the one the lanes must see too.
    """
    from ..lane_results import failure_ids
    from ..score import SharedSpanFold, score_rows

    git = git or GitFacts(root)
    commit, rows, corpus, cache_hits, tool_versions = _build_inventory(root, cfg, git)
    sources = _content_record(root, rows)
    dead_lines = DeadLineFold()

    coverage_by_path, provenance, lane_errors, succeeded, evidence_by_path, freshness = _run_lanes(
        root, lanes, reuse_artifacts, cfg.scope_paths, reuse_unchanged,
        cfg.max_parallel_lanes, git, dead_lines)

    # Only scopes a SUCCESSFUL lane covers count as measured; a failed lane's
    # scopes fall back to no-lane flags rather than reading as untested code.
    lane_scopes = {s for lane in succeeded for s in lane.scopes}
    shared_spans = SharedSpanFold()
    scored = score_rows(rows, coverage_by_path, lane_scopes=lane_scopes, target=cfg.target,
                        scope_targets=cfg.scope_targets,
                        cc_only_scopes=cfg.coverage_optional_scopes,
                        shared_spans=shared_spans, evidence_by_path=evidence_by_path)
    _note_shared_spans(shared_spans, cfg)
    return _ScoredRun(commit, scored, provenance, lane_errors, set(failure_ids(provenance)),
                      tool_versions, corpus, cache_hits, dead_lines, sources, freshness)


def _content_record(root: Path, rows) -> dict | None:
    """The git blob id of every scored file as the inventory read it, which
    `scored_changes` compares with the tree; None when git cannot give it."""
    from ..lane_sources import record

    try:
        return record(root, {row.path for row in rows})
    except GitError:
        return None


def _measured_uncommitted(root: Path, commit: str, sources: dict | None) -> bool:
    """Whether a run read a scored file in bytes `commit` does not hold: a
    recorded blob id its tree holds at no such path, or another id there.
    coverage and verify store it as the run's `dirty` flag (store.write_run).

    Blob ids, not `git status`: a touched file git reports modified holds its
    commit's id, and a CRLF checkout under core.autocrlf hashes through git's
    clean filter to the id it was committed under, so neither reads dirty. A
    new file the index holds is scored at a path the tree does not hold, so it
    does; a file git does not track is never scored. A run with no record (git
    could not give one) reads clean, as every run before the flag does: the
    flag only ever passes a run over."""
    if not sources:
        return False
    try:
        held = _tree_blobs(root, commit)
    except GitError:
        return False
    return any(held.get(path) != blob for path, blob in sources.items())


def _tree_blobs(root: Path, commit: str) -> dict[str, str]:
    """path -> object id for every entry of `commit`'s tree under `root`, from
    `mode type id<TAB>path` records; ls-tree names them from the cwd, as the
    content record does, so a root below the checkout's top lines up."""
    from ..gitio import _git_paths

    blobs = {}
    for entry in _git_paths(root, "ls-tree", "-r", "-z", commit):
        meta, _, path = entry.partition("\t")
        blobs[path] = meta.split(" ")[2]
    return blobs


_SPANS_NAMED = 3


def _over_target_at_zero(members, cfg):
    """The worst function on each shared span that its ceiling can fail.

    Every function on a shared span scores as uncovered, and a function of
    complexity 2 scores 6 at zero coverage, so no ceiling of 6 can fail it.
    The count carries those; the named lines are the ones worth splitting.
    """
    from ..score import crap, over_ceiling

    for span in members:
        worst = max(span, key=lambda row: row.ccn)
        if over_ceiling(crap(worst.ccn, 0.0), cfg.ceiling_of(worst.scope)):
            yield worst


def _note_shared_spans(fold, cfg) -> None:
    """Name the source line spans more than one function declares.

    Loud but not fatal, the shape `_note_unanalyzable` settled for unreadable
    files: the join cannot tell whose coverage is whose on such a span, and
    ending the run over it left the consumer repo with no coverage run at all.
    """
    if not fold.sites:
        return
    over = sorted(_over_target_at_zero(fold.sites, cfg), key=lambda row: (-row.ccn, row.path))
    tail = f"; {len(over)} of them hold a function over its target:" if over else ""
    print(f"crapkit: {len(fold.sites)} source line span(s) hold more than one function; "
          "coverage cannot say whose is whose, so those functions score as uncovered, and "
          f"splitting the definitions onto separate lines measures them{tail}", file=sys.stderr)
    for row in over[:_SPANS_NAMED]:
        print(f"crapkit:   {row.path}:{row.start} (complexity {row.ccn})", file=sys.stderr)
    if len(over) > _SPANS_NAMED:
        print(f"crapkit:   ... and {len(over) - _SPANS_NAMED} more", file=sys.stderr)


def _holds_held_out(lanes) -> bool:
    return any(lane.role == HELD_OUT for lane in lanes)


def _run_kind(lanes, cfg, failures) -> str:
    """held_out when a held-out lane ran, failed or not: no agent reader picks
    it. Otherwise a --lane subset or a run with failed lanes must never serve as
    the verify baseline: its lane set differs from what verify runs, so every
    pre-existing failure in the missing lanes would read as NEW forever."""
    if _holds_held_out(lanes):
        return HELD_OUT
    full = not failures and {lane.name for lane in lanes} == {lane.name for lane in cfg.visible_lanes}
    return "coverage" if full else "partial"


class _RunShape(NamedTuple):
    """What the summary says about the run's own shape, on every path: the
    kind `runs list` files it under, the lanes that ran and failed, and the
    scopes a declared lane measures that no succeeding lane reached."""
    kind: str
    ran: list[str]
    failed: list[str]
    unmeasured: list[str]


def _measured_scopes(provenance: dict) -> set[str]:
    """The scopes the lanes that succeeded this run cover."""
    return {s for prov in provenance.values() for s in prov.get("scopes", ())}


def _unmeasured_scopes(cfg, provenance: dict) -> list[str]:
    """Scopes a visible lane measures that this run did not, in declaration
    order. A scope no visible lane declares is `no-lane` on every bare run and
    is not listed: it is a configuration `doctor` names, not this run's shape."""
    declared = {s for lane in cfg.visible_lanes for s in lane.scopes} - _measured_scopes(provenance)
    return [s.name for s in cfg.scopes if s.name in declared]


def _normalized_provenance(cfg, provenance: dict) -> dict:
    """Fill declared scopes when a stored lane entry omits `scopes`."""
    filled = dict(provenance)
    for lane in cfg.visible_lanes:
        prov = filled.get(lane.name)
        if prov is not None and "scopes" not in prov:
            filled[lane.name] = {**prov, "scopes": lane.scopes}
    return filled


def _run_unmeasured_scopes(cfg, run: dict) -> frozenset[str]:
    """Scopes a visible lane declares that RUN did not measure."""
    if not hasattr(cfg, "visible_lanes") or "lanes" not in run:
        return frozenset()
    return frozenset(_unmeasured_scopes(cfg, _normalized_provenance(cfg, run["lanes"])))


def _run_shape(lanes, cfg, run: _ScoredRun) -> _RunShape:
    return _RunShape(_run_kind(lanes, cfg, run.lane_errors), list(run.provenance),
                     list(run.lane_errors), _unmeasured_scopes(cfg, run.provenance))


def _refuse_empty_lane_run(cfg, requested) -> None:
    """Refuse a run that selected no lane, unless running with none is right.

    Right for a repo whose every scope declares `coverage_optional`: a scope
    whose runner writes none of the formats coverage_format reads, or that no
    lane measures yet, is scored from complexity alone, and demanding a lane
    refused exactly the repos that cannot supply one. Wrong the moment one scope
    has neither, which is what the message names: the scopes, not the empty
    list, because the list is a symptom and the scopes are the gap.
    """
    if requested is not None:
        raise ConfigError(f"no lane named {requested!r}")
    if cfg.lane_less_scopes:
        raise ConfigError(
            f"no [[lane]] to run for scope(s) {', '.join(cfg.lane_less_scopes)} - declare a "
            "[[lane]] measuring them in crapkit.toml, or set coverage_optional = true on a "
            "scope no coverage parser can read")


def _select_lanes(cfg, requested):
    """The lanes this run executes: the visible lanes, or the one lane named,
    looked up among every lane, held-out ones included. An empty list is a
    legitimate answer."""
    if requested is None:
        lanes = list(cfg.visible_lanes)
    else:
        lanes = [lane for lane in cfg.lanes if lane.name == requested]
    if not lanes:
        _refuse_empty_lane_run(cfg, requested)
    return lanes


def _export_scored(root: Path, export: str, scored, fields=None) -> None:
    from ..score import scored_tsv_lines

    _write_tsv(_repo_out_path(root, export, "--export"), scored_tsv_lines(scored, fields))


def _flag_counts(scored) -> dict[str, int]:
    from ..score import FLAGS

    flags = dict.fromkeys(FLAGS, 0)
    for r in scored:
        flags[r.flag] += 1
    return flags


def _by_scope(scored, cfg) -> dict[str, dict]:
    from ..digest import scope_coverage_pct, scope_rollup, scope_totals

    return scope_rollup(scope_totals(scored, target=cfg.target,
                                     scope_targets=cfg.scope_targets),
                        coverage_pct=scope_coverage_pct(scored),
                        thresholds=cfg)


def _judged_rows(scored, unmeasured: list[str]) -> list:
    """The rows the run's over-ceiling count and grade are taken over: every
    scope but the ones no lane measured this run. A skipped lane's functions
    score at cov 0 and read as debt; they are the scope's to report under
    `by_scope`, not this run's grade. On a full run this is every row."""
    left_out = set(unmeasured)
    return [r for r in scored if r.scope not in left_out]


def _lane_result_fields(prov: dict) -> dict:
    """The four result keys from lane_results' typed record, null when absent."""
    from ..lane_results import read_results

    record = read_results(prov)
    sha = prov.get("results_artifact_sha256")
    return {
        "failures": sorted(record.failures) if record.failures is not None else None,
        "tests_total": record.tests,
        "tests_skipped": record.skipped,
        "results_artifact_sha256": sha if isinstance(sha, str) else None,
    }


def _public_provenance(prov: dict) -> dict:
    return {key: value for key, value in prov.items() if key != "skipped_ids"}


def _lane_entries(run: _ScoredRun) -> dict:
    """coverage --json's `lanes`: each succeeded lane's provenance beside the
    fields of its line verdict, omitting store-only `skipped_ids`."""
    return {
        name: {**_public_provenance(prov), **_lane_result_fields(prov),
               **run.freshness[name].fields()}
        for name, prov in run.provenance.items()
    }


def _coverage_summary(run_id: int, run: _ScoredRun, cfg, shape: _RunShape, db_path) -> dict:
    """The run's summary, its counts and grade checked against their bounds
    before anything prints it (`invariants.check_summary`)."""
    from ..invariants import check_summary
    from ..score import FLAGS, crap_load, grade, over_ceiling

    flags = _flag_counts(run.scored)
    judged = _judged_rows(run.scored, shape.unmeasured)
    over = sum(1 for r in judged if over_ceiling(r.crap, cfg.ceiling_of(r.scope)))
    summary = {
        "run_id": run_id, "commit": run.commit, "files": run.corpus.files,
        "functions": len(run.scored), "cache_hits": run.cache_hits,
        **{flag.replace("-", "_"): flags[flag] for flag in FLAGS},
        "skipped_max_bytes": run.corpus.skipped_max_bytes, "empty_scopes": run.corpus.empty_scopes,
        "unreadable_names": _unreadable_json(run.corpus.unreadable),
        "over_target": over, "grade": grade(over, len(judged)),
        "by_scope": _by_scope(run.scored, cfg),
        "crap_load": round(crap_load(r.crap for r in judged), 2), "lanes": _lane_entries(run),
        "lane_failures": run.lane_errors, "db": str(db_path),
        "kind": shape.kind, "unmeasured_scopes": shape.unmeasured, "ceilings": cfg.ceilings,
    }
    check_summary(summary, len(judged))
    return summary


def _lanes_word(names: list[str]) -> str:
    plural = "s" if len(names) > 1 else ""
    return f"lane{plural} {', '.join(names)}"


def _partial_opening(shape: _RunShape) -> str:
    """The first line of a partial run's text, so a `--lane` run is never
    mistaken for a baseline: what ran, what failed, what went unmeasured."""
    parts = [_lanes_word(shape.ran)]
    if shape.failed:
        parts.append(f"{_lanes_word(shape.failed)} failed")
    if shape.unmeasured:
        parts.append(f"{', '.join(shape.unmeasured)} unmeasured")
    return f"partial run ({'; '.join(parts)}; not a baseline)"


def _held_out_opening(shape: _RunShape) -> str:
    """The first line of a held-out run's text: the lane it ran, failed or
    not, and that no agent reader reads the run."""
    return f"held-out run ({_lanes_word(shape.ran + shape.failed)}; agents never read it)"


# The run kinds whose text opens with a line about the run's own shape.
_OPENINGS = {"partial": _partial_opening, HELD_OUT: _held_out_opening}


def _bucket_text(summary: dict) -> str:
    """The five flags counted, zero buckets dropped: `2 measured / 1 no-lane`."""
    from ..score import FLAGS

    return " / ".join(f"{n} {flag}" for flag in FLAGS
                      if (n := summary[flag.replace("-", "_")]))


def _ceiling_label(ceilings: dict[str, int]) -> str:
    """`ceiling 6`, or `their ceilings (6; reports 12, util 4)` when a scope
    sets its own."""
    own = ", ".join(f"{scope} {c}" for scope, c in ceilings.items() if scope != "default")
    if not own:
        return f"ceiling {ceilings['default']}"
    return f"their ceilings ({ceilings['default']}; {own})"


def _summary_line(summary: dict) -> str:
    buckets = _bucket_text(summary)
    counted = f": {buckets}" if buckets else ""
    scored_grade = "no grade: nothing scored" if summary["grade"] is None else f"grade {summary['grade']}"
    return (f"run {summary['run_id']} @ {summary['commit'][:11]}{_dirty_tag(summary)}: "
            f"{summary['functions']} functions scored{counted}, "
            f"{summary['over_target']} over {_ceiling_label(summary['ceilings'])}, "
            f"CRAP load {summary['crap_load']}, {scored_grade}")


# What the run line says of a run that measured uncommitted edits: the commit
# beside it is HEAD's, which git reads, and without the tag the line read as a
# measurement of HEAD (store.pick_baseline passes such a run over).
_DIRTY_TAG = " (dirty: measured uncommitted edits)"


def _dirty_tag(summary: dict) -> str:
    return _DIRTY_TAG if summary["dirty"] else ""


def _next_command(kind: str, root: Path) -> str:
    """What to run next: the ranking after a trusted run, the lanes a partial
    run skipped after a partial one. A held-out run feeds no ranking, so the
    line names the one listing that shows it."""
    if kind == HELD_OUT:
        return f"-> {_self()} runs lists it; no agent reader reads it"
    if kind == "partial":
        return f"-> rerun changed lanes: {_self()} coverage --reuse-unchanged{_dirty_note(root)}"
    return f"-> next: {_self()} worklist"


# What the hinted run does on a dirty tree: reuse proves a lane without `inputs`
# only at a clean HEAD, so every such lane runs again.
_DIRTY_TREE_NOTE = "(the working tree has uncommitted changes, so every lane that lists no `inputs` reruns)"
_UNREAD_TREE_NOTE = ("(git cannot say whether the working tree is clean ({error}), so every lane "
                     "that lists no `inputs` reruns)")


def _dirty_note(root: Path) -> str:
    """The note for a dirty tree, and for a tree git cannot read: that one
    proves no lane either, and reading the failure as clean hid the note."""
    from ..lane_freshness import uncommitted_changes

    try:
        dirty = uncommitted_changes(root)
    except GitError as exc:
        return f" {_UNREAD_TREE_NOTE.format(error=exc)}"
    return f" {_DIRTY_TREE_NOTE}" if dirty else ""


def _print_coverage(as_json: bool, summary: dict, shape: _RunShape, root: Path) -> None:
    if as_json:
        _print_json(summary)
        return
    opening = _OPENINGS.get(shape.kind)
    if opening:
        print(opening(shape))
    print(_summary_line(summary))
    for name, err in summary["lane_failures"].items():
        print(f"  lane {name!r} FAILED: {err}")
    print(_next_command(shape.kind, root))


def _warn_suite_drop(store: SnapshotStore, provenance: dict) -> None:
    """Say when a lane ran far fewer tests than the last trusted run measured.

    Read before this run is written, so the comparison point is a run nothing in
    this command has touched. `verify` already reports any shrink against its
    baseline; `coverage` is the command that WRITES a baseline, and until now it
    said nothing at all about a suite that halved.
    """
    from ..lane_results import suite_drops
    from ..store import trusted_runs

    for note in suite_drops(lambda: reversed(trusted_runs(store)), provenance):
        print(f"crapkit: {note}", file=sys.stderr)


def cmd_coverage(args: argparse.Namespace) -> int:
    from .. import record_fields

    root = _command_root(args.repo)
    cfg = _load_repo_config(root)
    lanes = _select_lanes(cfg, args.lane)
    refuse_lint(root, lanes)
    _refuse_unwritable_outputs(root, {"--export": args.export, "--sarif": args.sarif})
    record_fields.registered()

    run = _scored_run(root, cfg, lanes, reuse_artifacts=args.reuse_artifacts,
                      reuse_unchanged=args.reuse_unchanged)

    db_path = root / ".crapkit" / "crap.sqlite"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    check_rows(run.scored, cfg.ceiling_of)
    with closing(SnapshotStore(db_path)) as store:
        _warn_suite_drop(store, run.provenance)
        shape = _run_shape(lanes, cfg, run)
        dirty = _measured_uncommitted(root, run.commit, run.sources)
        run_id = store.write_run(commit=run.commit, tool_versions=run.tool_versions, rows=run.scored,
                                 lanes=run.provenance, kind=shape.kind, sources=run.sources,
                                 dirty=dirty)
        _store_record_fields(root, store, run_id, run.scored)
        _record_twin_index(root, store, run_id)
        if args.export:
            _export_scored(root, args.export, run.scored, store.read_fields(run_id))
    _emit_coverage_findings(root, args, run.scored, cfg)

    summary = {**_coverage_summary(run_id, run, cfg, shape, db_path), "dirty": dirty}
    _print_coverage(args.json, summary, shape, root)
    return 5 if run.lane_errors else 0


def _emit_coverage_findings(root: Path, args, scored, cfg) -> None:
    if not (args.sarif or args.github):
        return
    from ..sarif import over_target_results

    _emit_findings(root, args.sarif, args.github,
                   over_target_results(scored, cfg.scope_targets, cfg.target))


# The named source past which loading the shared cache costs less than lizard.
# On a large consumer repo lizard reads 0.3 to 2.1 ms a KB in process (median
# 1.1 on its 15 largest files, 1.4 on 15 median-sized ones), and loading the
# 21.8 MB cache takes 0.36 to 0.41 s on a quiet machine: 256 KB is about that
# load at the 1.4 ms rate. End to end there, three unchanged files of 194 KB
# ran 0.55 s faster outright than through the cache, while outright cost the
# fifteen largest (1.1 MB) 0.65 s and the eight largest (640 KB) 0.14 s.
_RESCORE_OUTRIGHT_BYTES = 256 * 1024


def _outright_sized(root: Path, flat: list) -> bool:
    """Few enough files for the hook's rule, and few enough bytes that lizard on
    them costs less than loading the cache would."""
    from ..hook import commit_sized

    return commit_sized(flat) and sum(map(_file_sizer(root), flat)) < _RESCORE_OUTRIGHT_BYTES


def _rescored_records(root: Path, cache_path: Path, flat: list,
                      workers: int | None = None, worker_budget: int = 0) -> dict:
    """Fresh records for `flat`.

    A few small files are analyzed outright and the shared cache is neither read
    nor written: loading a 21.8 MB cache costs 0.41 s and rewriting it after an
    edit 0.17 s more, against 3 to 7 ms of lizard for a median-sized file and
    24 to 123 ms for one of 58 to 89 KB. Past the hook's file threshold or
    _RESCORE_OUTRIGHT_BYTES the cache is the cheaper read. The next inventory
    analyzes those few files once.
    """
    if _outright_sized(root, flat):
        return _records_in_process(root, flat)
    return _cached_records(root, cache_path, flat, workers, worker_budget)


def _records_in_process(root: Path, flat: list) -> dict:
    """Records for `flat` from the per-file analysis the cache path runs on a
    miss, in this process and with no cache: the same read, hash check, decode
    and reader chain, and the notes that path prints for a miss. Every file
    here is one, so a file with twin names prints its note on every run."""
    from ..analyze import analyze_jobs, content_hash

    jobs = [(str(root / rel), rel) for rel in flat]
    return analyze_jobs(jobs, workers=1, hashes={rel: content_hash(root / rel) for rel in flat})


def _cached_records(root: Path, cache_path: Path, flat: list,
                    workers: int | None, worker_budget: int) -> dict:
    """Fresh records for `flat`, folded INTO the shared cache rather than over it.

    Writing the rescore's own entry map straight out would throw away every
    other file's analysis and leave the next full run cold.
    """
    _, analyze_files, load_cache, save_cache = _analysis_tools()
    prior = load_cache(cache_path)
    records_by_path, _, new_cache = analyze_files(
        root, flat, cache=prior, workers=workers, worker_budget=worker_budget)
    save_cache(cache_path, merged_cache(prior, new_cache), prior=prior)
    return records_by_path


def _refuse_missing(root: Path, rel_paths: list) -> None:
    """A path crapkit cannot open is refused the way one it cannot place is.

    Unchecked, a typo reached the analyzer and came back as a FileNotFoundError
    traceback with exit 1; through the MCP server that traceback was the whole
    answer. A config error says which path, and exits 3 like every other
    argument the command cannot act on."""
    missing = [rel for rel in rel_paths if not (root / rel).exists()]
    if missing:
        raise ConfigError(f"{', '.join(missing)} does not exist under {root}")


def _rescore_analyze(root: Path, cfg, files,
                     cwd: Path | None = None) -> tuple[list, list, dict, dict]:
    """Fresh complexity for the named files, said from `cwd` where the user
    stands, and {path: why} for the ones no reader could read. A commit's
    worth of files leaves the shared cache alone; more are merged into it,
    never truncated."""
    from ..analyze import unread_reasons
    from ..hook import file_ceilings

    rel_paths = _scored_arguments(files, root, cfg, cwd)
    _refuse_missing(root, rel_paths)
    files_by_scope = assign_files(rel_paths, cfg, size_of=_file_sizer(root))
    flat = _tracked_files(files_by_scope)
    records_by_path = _rescored_records(root, root / ".crapkit" / "cache.json", flat,
                                        _analysis_workers(cfg), cfg.analysis_worker_budget)
    rows = build_inventory_rows(_records_by_scope(files_by_scope, records_by_path))
    return rows, flat, file_ceilings(cfg, files_by_scope, flat), unread_reasons(records_by_path)


def _baseline_rows(store: SnapshotStore, run_id: int, flat: list) -> list:
    """The baseline run's scored rows for the rescored files, read per file.

    A rescore knows a handful of paths. Reading the whole run and dropping the
    rest built a ScoredRow for every function in the repo to keep fifty of them:
    799.5 ms against 0.8 ms on a 140,990-row store, and `watch` pays it on every
    file it sees change.

    The concatenation is re-sorted into the store's own row order (scope, path,
    span, name). Reading path by path does not produce it when the files span
    two scopes, and the overlay picks the nearest start among same-name twins,
    so a different order can hand a function a different baseline row.
    """
    rows = [r for path in flat for r in store.read_scored_file(run_id, path)]
    rows.sort(key=lambda r: (r.scope, r.path, r.start, r.end, r.long_name))
    return rows


def _rescore_overlay(store: SnapshotStore, latest: dict, rows: list, flat: list, cfg,
                     unjoined: set | None = None):
    """Fresh complexity joined onto the LATEST run's stale coverage, by NAME first.
    `unjoined` collects the rows whose cov no measurement stands behind."""
    from ..score import overlay_stale_coverage

    lane_scopes = {s for prov in latest["lanes"].values() for s in prov.get("scopes", ())}
    return overlay_stale_coverage(rows, _baseline_rows(store, latest["id"], flat),
                                  lane_scopes=lane_scopes, target=cfg.target,
                                  scope_targets=cfg.scope_targets,
                                  cc_only_scopes=cfg.coverage_optional_scopes,
                                  baseline_run_id=latest["id"], unjoined=unjoined)


class _Overlay(NamedTuple):
    """The rescored rows over the baseline's coverage, and the rows whose cov
    no measurement stands behind."""
    rows: list
    unjoined: set


def _renamed(rows, names: dict) -> list:
    """ROWS with each (path, long_name) that NAMES holds under the name it maps to."""
    return [r._replace(long_name=names.get((r.path, r.long_name), r.long_name)) for r in rows]


def _overlay_named(store: SnapshotStore, latest: dict, rows: list, flat: list, cfg,
                   names: dict) -> _Overlay:
    """The overlay with each (path, long_name) in NAMES joined to the baseline
    under the name it maps to, then given its own name back. A signature edit
    leaves the function's stale coverage under its old key, and a carried mark
    names that key."""
    unjoined: set = set()
    joined = _rescore_overlay(store, latest, _renamed(rows, names), flat, cfg, unjoined)
    back = {(path, old): new for (path, new), old in names.items()}
    return _Overlay(_renamed(joined, back), set(_renamed(unjoined, back)))


# What every rescore payload over the latest run says about its two sources,
# check_gate's verdict on a name that is not UTF-8 included.
RESCORE_NOTE = ("coverage is the baseline run's; complexity is the working tree's. "
                "Run verify for the real verdict.")
ARTIFACT_NOTE = ("coverage is the named artifact's; complexity is the working tree's. A run of "
                 "part of the suite covers no more than the whole, so crap here is at or above "
                 "verify's.")


class _Source(NamedTuple):
    """Where a rescore's coverage came from: the payload keys and the table
    line that name it, the payload's note, whether this tree measured it, and
    the scopes the baseline run left unmeasured. The latest run holds nothing
    of a function the branch wrote, so its gate reads ccn alone; an artifact
    the caller measured on this tree gives the CRAP, which the gate holds to
    the ceiling, as verify does."""
    header: dict
    heading: str
    note: str
    measured: bool
    unmeasured_scopes: frozenset[str] = frozenset()


def _latest_source(latest: dict, unmeasured_scopes: frozenset[str] = frozenset()) -> _Source:
    return _Source({"baseline_run": latest["id"], "baseline_commit": latest["commit"]},
                   f"rescore vs run {latest['id']} @ {latest['commit'][:11]} "
                   "(coverage STALE, complexity fresh)", RESCORE_NOTE, False, unmeasured_scopes)


def _artifact_source(artifact: Path) -> _Source:
    return _Source({"coverage_artifact": str(artifact)},
                   f"rescore vs {artifact} (coverage from the artifact, complexity fresh)",
                   ARTIFACT_NOTE, True)


def _coverage_path(root: Path, raw: str, stand: Path | None) -> Path:
    """The --coverage artifact, read from where FILE arguments are read. A path
    that names no file exits 3, as a FILE that does not exist does."""
    path = typed_path(raw, stand or root)
    if not path.is_file():
        raise ConfigError(f"--coverage {raw}: no such file ({path})")
    return path


@contextmanager
def _coverage_source(root: Path, cfg, args: argparse.Namespace):
    """The source and the overlay that goes with it, called as
    overlay(rows, flat, cfg, names) for an `_Overlay`. Settled before any
    analysis, so a refusal (no run, no artifact) costs nothing. An artifact
    joins by span, so NAMES, the old keys a carried mark reads, move nothing."""
    if args.coverage is None:
        store, latest = _rescore_baseline(root)
        with closing(store):
            yield (_latest_source(latest, _run_unmeasured_scopes(cfg, latest)),
                   partial(_overlay_named, store, latest))
        return
    artifact = _coverage_path(root, args.coverage, _stand(args.repo))

    def on_artifact(rows: list, flat: list, cfg, _names: dict) -> _Overlay:
        return _Overlay(_rescore_on_artifact(root, cfg, rows, flat, artifact), set())

    yield _artifact_source(artifact), on_artifact


def _matching_lanes(cfg, scopes: set) -> list:
    return [lane for lane in cfg.visible_lanes if scopes.intersection(lane.scopes)]


def _lane_scopes(lanes: list) -> set[str]:
    return {s for lane in lanes for s in lane.scopes}


def _artifact_readers(lanes: list) -> set:
    from ..coverage_format import lane_format

    return {(lane_format(lane), lane.path_prefix) for lane in lanes}


def _artifact_lanes(cfg, scopes: set) -> list:
    """The lanes that measure these scopes, which must cover every named scope
    and all read an artifact one way: an artifact has one format, and a
    coverage.py reader rebases its keys by the lane's path_prefix. Files whose
    lanes read two ways need one --coverage each."""
    lanes = _matching_lanes(cfg, scopes)
    unmeasured = scopes - _lane_scopes(lanes)
    if not lanes or unmeasured:
        raise ConfigError(_unmeasured_artifact_refusal(unmeasured))
    if len(_artifact_readers(lanes)) != 1:
        raise ConfigError(_two_readers_refusal(scopes, lanes))
    return lanes


def _unmeasured_artifact_refusal(unmeasured: set) -> str:
    named = ", ".join(sorted(unmeasured)) or "the named files"
    return (f"--coverage: no lane measures {named}, so no lane parser can read the "
            "artifact; rescore without --coverage, or declare a [[lane]] for it")


def _two_readers_refusal(scopes: set, lanes: list) -> str:
    named = ", ".join(sorted(scopes)) or "the named files"
    return (f"--coverage: {named} are measured by lanes that read an artifact differently "
            f"({', '.join(map(_reader, lanes))}); rescore one lane's files per --coverage")


def _artifact_reader(lanes: list):
    """One lane view covering every matched lane's scopes (all share one format
    and path_prefix), so read_artifact checks overlap across all of them."""
    if len(lanes) == 1:
        return lanes[0]
    scopes = tuple(dict.fromkeys(s for lane in lanes for s in lane.scopes))
    names = ", ".join(lane.name for lane in lanes)
    return lanes[0]._replace(name=names, scopes=scopes)


def _reader(lane) -> str:
    """A lane as the two-readers refusal names it: its parser, and its
    path_prefix when it sets one."""
    prefix = f", path_prefix {lane.path_prefix!r}" if lane.path_prefix else ""
    return f"{lane.name} ({lane.parser}{prefix})"


def _rescore_on_artifact(root: Path, cfg, rows: list, flat: list, artifact: Path) -> list:
    """Fresh complexity for the scored files `flat` joined onto a coverage
    artifact the caller names, read as a run of the lane that measures their
    scopes reads its own, and scored by the join `coverage` uses: by span, not
    by name. The scopes come from the files, not the rows: a file with no
    function, or one no reader could read, still names its lane."""
    from ..lanes import read_artifact
    from ..score import score_rows

    lanes = _artifact_lanes(cfg, {claiming_scope(path, cfg) for path in flat})
    coverage, evidence = read_artifact(_artifact_reader(lanes), root, artifact, cfg.scope_paths)
    return score_rows(rows, coverage, lane_scopes=_lane_scopes(lanes),
                      target=cfg.target, scope_targets=cfg.scope_targets,
                      cc_only_scopes=cfg.coverage_optional_scopes,
                      evidence_by_path={path: [found] for path, found in evidence.items()})


def _rescore_row_json(r, source: _Source, unjoined: set) -> dict:
    from ..score import criterion, published_coverage

    pub = published_coverage(r, source.unmeasured_scopes, unjoined)
    return {
        "scope": r.scope, "path": r.path, "function": r.long_name, "start": r.start,
        "occurrence": r.occurrence,
        "end": r.end, "ccn": r.ccn, "cov": pub.cov, "criterion": criterion(r),
        "flag": r.flag, "crap": r.crap, "remedy": pub.remedy,
        "stale_coverage": not source.measured,
        "unmeasured": pub.unmeasured,
    }


def _rescore_json(overlay, source: _Source, gate: dict | None = None,
                  unjoined: set = frozenset()) -> None:
    """The functions, and under --gate the verdict beside them: one object,
    so an agent reading the payload never has to read stderr for the finding."""
    payload = {
        **source.header,
        "functions": [_rescore_row_json(r, source, unjoined) for r in overlay],
        "note": source.note,
    }
    if gate is not None:
        payload["gate"] = gate
    _print_json(payload)


def _changed_since_head(root: Path, base: str | None = None) -> dict:
    """The spans the working tree changed against HEAD (or merge-base(base, HEAD)
    when `--base` is named), index included, which is the set the pre-commit hook
    will see."""
    from ..diffparse import worktree_ranges
    from ..gitio import diff_since, merge_base

    basis = merge_base(root, base) if base is not None else "HEAD"
    return worktree_ranges(diff_since(root, basis), root)


# What `rescore --gate` exits on each kind of finding the gate module gives, in
# precedence order. A name no reader can key is refused before anything is
# judged (3); a breach or a changed file no reader could read fails the gate
# (6). A breach whose mark sits between its fresh ccn and its stale CRAP is
# unproven, and nothing pardons it. A pardoned breach is no finding.
_GATE_EXITS = (("unreadable_name", 3), ("over_ceiling", 6), ("ccn_limit", 6),
               ("coverage_limit", 6), ("marked_rise", 6), ("unproven", 6), ("unread", 6))
# The exits check_gate answers as a verdict when they carry the gate payload.
GATE_VERDICT_EXITS = tuple(sorted({code for _, code in _GATE_EXITS}))


def gate_exit(result: GateResult) -> int:
    """rescore --gate's exit on the gate's findings: the first kind present decides."""
    return next((code for kind, code in _GATE_EXITS if getattr(result, kind)), 0)


def _gate_function(row, measured: bool = False, unmeasured: bool = False) -> Function:
    """A rescored row as the gate judges it. Over the latest run, rescore knows
    the fresh ccn, which no CRAP sits under, and the CRAP over the baseline's
    stale coverage: the ceiling reads the ccn, and a mark pardons only at or
    above that CRAP. Over an artifact this tree `measured`, the CRAP is known,
    and the ceiling and the mark both read it."""
    low = row.crap if measured else row.ccn
    return Function(row.long_name, row.start, row.end, CrapBound(low, row.crap), row.scope,
                    row.occurrence, row, unmeasured)


def _gate_spans(path: str, ranges: dict, untracked: set[str]):
    """What the change since HEAD touched in one file: all of an untracked
    file, which git diff cannot scope, else the spans the diff gives. Judging
    every file whole would flag every legacy function, so on a repo with
    seeded debt the gate would be red forever."""
    return WHOLE if path in untracked else ranges.get(path, ())


def _unread_changes(unread: dict[str, str], ranges: dict, untracked: set[str]) -> list[ChangedFile]:
    """Each rescored file no reader could read, taken whole when the change
    touched it, which the gate refuses. Every file this gate judges is a
    working-tree change, so each is dirty."""
    changed = set(ranges) | untracked
    return [ChangedFile(path, WHOLE if path in changed else (), Unread(path, why, True))
            for path, why in sorted(unread.items())]


def _gate_changes(overlay, ranges: dict, untracked: set[str], unread: dict[str, str],
                  measured: bool = False,
                  unjoined: set | frozenset = frozenset()) -> list[ChangedFile]:
    """The rescored files as the gate reads the change since HEAD, each with
    every rescored function in it, so the gate keys a twin over its whole file."""
    functions: dict[str, list[Function]] = {}
    for row in overlay:
        functions.setdefault(row.path, []).append(_gate_function(row, measured, row in unjoined))
    read = [ChangedFile(path, _gate_spans(path, ranges, untracked), tuple(found))
            for path, found in functions.items()]
    return read + _unread_changes(unread, ranges, untracked)


def _violation(breach, unmeasured_scopes=(), unjoined: set = frozenset()) -> GateViolation:
    from ..score import published_coverage
    from ..verify import GateViolation

    r = breach.function.record
    pub = published_coverage(r, unmeasured_scopes, unjoined)
    return GateViolation(r.path, r.long_name, r.start, r.ccn, pub.cov, r.crap, pub.remedy, False,
                         breach.key_name, breach.mark_ambiguity)


def _worst_ccn_first(v: GateViolation) -> tuple:
    return -v.ccn, v.path, v.start


def _gate_breaches(result: GateResult, overlay, measured: bool = False,
                   unmeasured_scopes=(), unjoined: set = frozenset()) -> list[GateViolation]:
    """The breaches the gate fails on as verify's printer reads them: worst ccn
    first, or worst CRAP first as verify lists them when the CRAP was
    `measured`, then path and start, twins on one line in the overlay's order."""
    from ..verify import _worst_first

    place = {id(row): n for n, row in enumerate(overlay)}
    found = sorted((*result.over_ceiling, *result.marked_rise, *result.unproven),
                   key=lambda breach: place[id(breach.function.record)])
    return sorted((_violation(b, unmeasured_scopes, unjoined) for b in found),
                  key=_worst_first if measured else _worst_ccn_first)


def _unreadable_item(name: UnreadableName) -> dict:
    """A name no reader can key, as the item the CLI's error object lists it in."""
    return {"path": shown(name.path), "reason": UNREAD_NAME_REASON, "dirty": name.dirty}


def gate_unread_files(result: GateResult) -> list[dict]:
    """`gate.unread_files`: verify's name and item shape, {path, reason, dirty},
    for each name no reader can key and each changed file no reader could read."""
    return [*map(_unreadable_item, result.unreadable_name),
            *({"path": u.path, "reason": u.reason, "dirty": u.dirty} for u in result.unread)]


def _untracked_of(root: Path, paths: set[str]) -> set[str]:
    """Rescored paths git tracks nothing of. Invisible to git diff, so without
    special handling their violations print and then exit 0 — the one state
    where the gate lies."""
    return paths - set(ls_files(root))


def _warn_untracked(untracked: set[str]) -> None:
    if untracked:
        print(f"crapkit: {len(untracked)} untracked file(s) gated in full "
              f"({', '.join(sorted(untracked))}) - git add to gate only future edits",
              file=sys.stderr)


class _RescoreGate(NamedTuple):
    """The commit's verdict, hours before the commit: the gate module's
    findings, the breaches it fails on, the ceiling each rescored file is
    judged at, the untracked files it took whole, and the (path, start,
    long_name) of each row whose cov no measurement stands behind."""
    result: GateResult
    breaches: list
    ceilings: dict[str, int]
    untracked: list[str]
    unmeasured: frozenset = frozenset()
    ccn_limits: tuple = ()
    coverage_limits: tuple = ()


def _ccn_limits(result: GateResult) -> tuple:
    from ..verify import CcnLimitViolation

    items = [CcnLimitViolation(b.path, b.function.record.long_name, b.function.record.start,
                               b.function.record.ccn, b.ccn_max, b.function.record.cov,
                               b.function.record.crap, False, b.key_name)
             for b in result.ccn_limit]
    items.sort(key=lambda v: (-v.ccn, v.path, v.start))
    return tuple(items)


def _coverage_limits(result: GateResult) -> tuple:
    from ..verify import CoverageLimitViolation

    items = [CoverageLimitViolation(b.path, b.function.record.long_name, b.function.record.start,
                                    b.function.record.ccn, b.function.record.cov, b.coverage_min,
                                    b.function.record.crap, False, b.key_name)
             for b in result.coverage_limit]
    items.sort(key=lambda v: (v.cov, v.path, v.start))
    return tuple(items)


def _gate_verdict(root: Path, cfg, overlay_of, ceilings: dict[str, int],
                  unread: dict[str, str], measured: bool = False,
                  unmeasured_scopes=(), base: str | None = None) -> tuple[_RescoreGate, _Overlay]:
    """The verdict and the rows it judged, once the rows and the breaches meet
    their bounds against the parsed config (`invariants.check_gate`).
    `overlay_of` is `_overlay_named` over the rescored rows. check_gate holds a
    breach to ccn over its ceiling; a breach on a `measured` CRAP need not be
    one, so only the rows meet it then.

    The gate reads the marks only when a touched function is over its ceiling,
    as hook-precommit does. On a large consumer repo the read cost a clean gate
    several seconds, most of it proving legacy ratchet keys against every
    stored run. The trade: a clean gate no longer reports a marks file it
    cannot parse, and the next gate that breaches still does."""
    from ..invariants import check_gate

    first = overlay_of({})
    untracked = _untracked_of(root, {r.path for r in first.rows} | set(unread))
    current = [first]
    judged = _judging(root, cfg, first.rows, untracked, unread, measured,
                      lambda: current[0].unjoined, base)
    result, view = _carried_judgement(
        judged, first, lambda stale: current.__setitem__(0, overlay_of(stale)) or current[0])
    breaches = _gate_breaches(result, view.rows, measured, unmeasured_scopes, view.unjoined)
    ccn_limits, coverage_limits = _ccn_limits(result), _coverage_limits(result)
    check_gate(view.rows, () if measured else breaches, cfg.ceiling_of,
               ccn_limits=ccn_limits, coverage_limits=coverage_limits,
               ccn_max_of=cfg.ccn_max_of, coverage_min_of=cfg.coverage_min_of)
    unmeasured = _unmeasured_keys(view.rows, view.unjoined, unmeasured_scopes)
    return _RescoreGate(result, breaches, ceilings, sorted(untracked), unmeasured,
                        ccn_limits, coverage_limits), view


def _rescore_marks(root: Path, cfg, overlay: list) -> tuple[MarkIndex, bool]:
    """The committed marks and whether their key identity is proved: an unproved
    file (key version 0) pardons only under a function's own key, never by carry."""
    entries = _ratchet_entries(root, cfg)
    proved = entries is not None and _ratchet_key_version(root, cfg, overlay, entries=entries) != 0
    return MarkIndex(entries or ()), proved


def _judging(root: Path, cfg, overlay: list, untracked: set[str], unread: dict[str, str],
             measured: bool = False, unjoined=frozenset, base: str | None = None):
    """The gate module's judgement of rescored rows against the change since
    HEAD (or merge-base(base, HEAD)), the marks read at most once however often
    it judges. Over a `measured` CRAP the ceiling and the mark both read it."""
    ranges = _changed_since_head(root, base)
    loaded = cache(lambda: _rescore_marks(root, cfg, overlay))
    return lambda rows: judge(_gate_changes(rows, ranges, untracked, unread, measured, unjoined()),
                              cfg.ceiling_of, lambda: loaded()[0], allow_carry=lambda: loaded()[1],
                              ccn_max=cfg.ccn_max_of, coverage_min=cfg.coverage_min_of)


def _carried_judgement(judged, view: _Overlay, overlay_of) -> tuple[GateResult, _Overlay]:
    """The verdict on VIEW, judged again where a carried mark judges a breach
    whose new name joined no coverage: that function takes the coverage the
    baseline holds under the key its mark carried from, so an unproven carry
    can pass and a rise reports the CRAP verify would measure."""
    result = judged(view.rows)
    stale = {(b.path, b.function.long_name): b.carried_from for b in (*result.unproven, *result.marked_rise)
             if b.carried_from is not None and b.function.record in view.unjoined}
    if not stale:
        return result, view
    view = overlay_of(stale)
    return judged(view.rows), view


def _unmeasured_keys(rows, unjoined: set, unmeasured_scopes=()) -> frozenset:
    """(path, start, long_name) of each row whose cov no measurement stands
    behind, so the GATE line can say `cov -` where the table says so."""
    from ..score import published_coverage

    return frozenset((r.path, r.start, r.long_name) for r in rows
                     if published_coverage(r, unmeasured_scopes, unjoined).unmeasured)


def _breach_json(v, ceilings: dict[str, int]) -> dict:
    return {"path": v.path, "function": v.long_name, "start": v.start, "ccn": v.ccn,
            "cov": v.cov, "crap": v.crap, "remedy": v.remedy, "key_name": v.key_name,
            "ceiling": ceilings[v.path], "mark_ambiguity": v.mark_ambiguity}


def gate_carried(result: GateResult) -> list:
    """The functions a carried mark pardons, as verify's `carried` finding;
    every file this gate judges is a working-tree change, so each is dirty."""
    from ..verify import carried_of

    return [carried_of(breach, True) for breach in result.carried]


def gate_block(result: GateResult, ceilings: dict[str, int], breaches: list = (),
               untracked: list = ()) -> dict:
    """The `gate` block of `rescore --gate --json`, check_gate's verdict on a
    name no reader can key included: the fields a wrapper needs to say which
    function, which rule, and whether the tree clears the gate. `carried` lists
    each function a carried mark pardons, with verify's carried item fields."""
    from ..agent_fields import CARRIED_FIELDS

    return {"ok": gate_exit(result) == 0, "judged": result.judged, "ceilings": ceilings,
            "breaches": [_breach_json(v, ceilings) for v in breaches],
            "carried": [{name: getattr(c, name) for name in CARRIED_FIELDS}
                        for c in gate_carried(result)],
            "untracked": list(untracked), "unread_files": gate_unread_files(result)}


def _gate_json(verdict: _RescoreGate) -> dict:
    return gate_block(verdict.result, verdict.ceilings, verdict.breaches, verdict.untracked)


def _gate_ceiling_label(ceilings: dict[str, int]) -> str:
    """`ceiling 6` when every rescored file is judged at one number, else
    `their ceilings` (the per-file map is in the JSON)."""
    distinct = sorted(set(ceilings.values()))
    return f"ceiling {distinct[0]}" if len(distinct) == 1 else "their ceilings"


def _report_gate(verdict: _RescoreGate, as_json: bool) -> int:
    """The verdict on stderr when it fails, so `--json` stdout stays one
    parseable object; one stdout line when it passes, so the exit code is
    not the only signal."""
    from ..verify import carried_line

    _warn_untracked(set(verdict.untracked))
    for carried in gate_carried(verdict.result):
        print(carried_line(carried), file=sys.stderr)
    code = gate_exit(verdict.result)
    if code == 0:
        if not as_json:
            print(f"gate: {verdict.result.judged} changed function(s) judged, "
                  f"0 over {_gate_ceiling_label(verdict.ceilings)}")
        return 0
    _print_unread({u.path: u.reason for u in verdict.result.unread}, "changed", file=sys.stderr)
    _print_breaches(verdict.breaches, verdict.ceilings, verdict.unmeasured)
    _print_ccn_limit_breaches(verdict.ccn_limits)
    _print_coverage_limit_breaches(verdict.coverage_limits)
    return code


def _print_ccn_limit_breaches(violations: tuple) -> None:
    """Rescored functions exceeding their scope's `ccn_max`, printed on stderr."""
    if not violations:
        return
    from ..verify import ccn_limit_line

    limits = [v.ccn_max for v in violations]
    of = f"of {limits[0]}" if len(set(limits)) == 1 else "of their scope"
    print(f"crapkit gate: {len(violations)} rescored function(s) exceed ccn_max {of}:", file=sys.stderr)
    for v in violations:
        print(ccn_limit_line(v, False), file=sys.stderr)


def _print_coverage_limit_breaches(violations: tuple) -> None:
    """Rescored functions falling below their scope's `coverage_min`, printed on stderr."""
    if not violations:
        return
    from ..verify import coverage_limit_line

    limits = [v.coverage_min for v in violations]
    of = f"of {limits[0]:g}%" if len(set(limits)) == 1 else "of their scope"
    print(f"crapkit gate: {len(violations)} rescored function(s) fall below coverage_min {of}:",
          file=sys.stderr)
    for v in violations:
        print(coverage_limit_line(v, False), file=sys.stderr)


def refusal_head(judged: str, ceilings: list[int], no_coverage: bool) -> str:
    """The head line of a gate refusal, the hook's and `rescore --gate`'s:
    the CRAP ceiling the breaches share, else `their scope`. With
    `no_coverage`, a listed function has no known coverage, so the line says
    why its ccn decides: coverage brings CRAP down to ccn at best."""
    of = f"of {ceilings[0]}" if len(set(ceilings)) == 1 else "of their scope"
    why = " (with no coverage known, CRAP is at least ccn)" if no_coverage else ""
    return f"crapkit gate: {len(ceilings)} {judged} function(s) exceed the CRAP ceiling {of}{why}:"


def _print_breaches(breaches: list, ceilings: dict[str, int], unmeasured: frozenset) -> None:
    """The breaches under the hook's head line, each as verify's GATE row; a
    row whose cov no measurement stands behind prints `cov -`."""
    if not breaches:
        return
    blind = [v.cov is None or (v.path, v.start, v.long_name) in unmeasured for v in breaches]
    print(refusal_head("rescored", [ceilings[v.path] for v in breaches], any(blind)), file=sys.stderr)
    for v, no_cov in zip(breaches, blind):
        print(_gate_line(v, no_cov), file=sys.stderr)


def _rescore_baseline(root: Path) -> tuple[SnapshotStore, dict]:
    """The store and the newest scored run a rescore overlays on, or the
    refusal naming the command that makes one."""
    db_path = root / ".crapkit" / "crap.sqlite"
    if not db_path.is_file():
        raise CrapkitError(f"no snapshot in {root} - run `{_self()} coverage` first")
    store = SnapshotStore(db_path)
    try:
        latest = _latest_scored(store)
        if latest is None:
            raise CrapkitError(f"no scored run in {root} - run `{_self()} coverage` first")
    except BaseException:
        store.close()
        raise
    return store, latest


def cmd_rescore(args: argparse.Namespace) -> int:
    base = getattr(args, "base", None)
    if base is not None and not args.gate:
        raise ConfigError("--base requires --gate")
    root = _command_root(args.repo)
    cfg = _load_repo_config(root)
    _lane_lint_pointer(root, cfg)
    with _coverage_source(root, cfg, args) as (source, overlay):
        rows, flat, ceilings, unread = _rescore_analyze(root, cfg, args.files, cwd=_stand(args.repo))
        overlay_of = partial(overlay, rows, flat, cfg)
        if not args.gate:
            _print_rescore(overlay_of({}), source, args.json)
            return 0
        verdict, view = _gate_verdict(root, cfg, overlay_of, ceilings, unread,
                                      source.measured, source.unmeasured_scopes, base)
        _print_rescore(view, source, args.json, _gate_json(verdict))
        return _report_gate(verdict, args.json)


def _print_rescore(view: _Overlay, source: _Source, as_json: bool, gate: dict | None = None) -> None:
    """The rescored rows as the payload, the gate's verdict beside them under
    --gate, or as the table."""
    if as_json:
        _rescore_json(view.rows, source, gate, view.unjoined)
    else:
        _print_rescore_table(view.rows, source, view.unjoined)


def _rescore_cov(r, unjoined: set, unmeasured_scopes=()) -> tuple[str, str]:
    """The cov cell and the row's tail: a percentage, or a dash and the words
    `coverage not measured` where nothing measured the row."""
    from ..score import published_coverage

    pub = published_coverage(r, unmeasured_scopes, unjoined)
    if pub.unmeasured:
        return f"{'-':>5}", "  (coverage not measured)"
    return f"{pub.cov:>5.0%}", ""


def _print_rescore_table(overlay, source: _Source, unjoined: set = frozenset()) -> None:
    """The refactor loop's view: fresh ccn, worst first, the coverage's source named."""
    from ..score import published_coverage

    print(source.heading)
    print(f"  {'ccn':>4} {'cov':>5} {'crap':>8}  {'remedy':11} function")
    for r in sorted(overlay, key=lambda x: (-x.ccn, x.path, x.start)):
        cov, tail = _rescore_cov(r, unjoined, source.unmeasured_scopes)
        remedy_now = published_coverage(r, source.unmeasured_scopes, unjoined).remedy
        print(f"  {r.ccn:>4} {cov} {r.crap:>8.1f}  {remedy_now:11} {r.path}:{r.start}  "
              f"{r.long_name}{tail}")
