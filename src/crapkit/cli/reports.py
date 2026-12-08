"""The read-only reporting commands: `digest` (delta between the last two scored
runs, optionally piped to alert_command), `trend` (per-run totals), `runs` (run
history and retention), `overrides` (the audit trail) and `explain` (one
function's trajectory, its ratchet mark, its dark lines, its commits and tests)."""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from types import MappingProxyType
from typing import Mapping, NamedTuple

from ..errors import ConfigError, CrapkitError, GitError, ToolError
from ..invocation import _self
from ..store import SnapshotStore
from ..uncovered import MissingLines, load_uncovered
from ._shared import (_command_root, _lane_lint_pointer, _load_repo_config, _not_a_directory,
                      _open_store, _print_json, _stand, _ratchet_entries, _ratchet_key_version,
                      _repo_out_path, _repo_relative, behind_head)


def _digest_pair(store):
    """The newest two runs that share a lane set, or None after saying why not."""
    from ..digest import latest_comparable_pair
    from ..store import trusted_runs
    scored_runs = trusted_runs(store)
    pair = latest_comparable_pair(scored_runs)
    if pair is None:
        print(f"crapkit digest: no two of the {len(scored_runs)} scored run(s) share a lane set; "
              "nothing comparable yet (a --lane subset run never pairs with a full run)")
    _warn_skipped_runs(scored_runs, pair)
    return pair


def _warn_skipped_runs(scored_runs: list[dict], pair) -> None:
    """Say so when the pair is not the newest run and the one before it.

    Stdout carries the digest body and the alert carries a copy of it, so this
    goes to stderr like every other crapkit warning: additive for a reader,
    invisible to anything parsing the report. It fires on a quiet digest too —
    silence read off a stale pair is the version of this that costs the most.
    """
    from ..digest import skipped_runs

    skipped = skipped_runs(scored_runs, pair)
    if not skipped:
        return
    print(f"warning: digest compared runs {pair[0]['id']} -> {pair[1]['id']}, "
          f"skipping run(s) {', '.join(str(r['id']) for r in skipped)} - "
          "a run only pairs with one whose lane set is identical", file=sys.stderr)


def _send_digest_alert(root: Path, cfg, prev: dict, cur: dict, lines: list[str]) -> None:
    """Hand the digest body to the configured alert command; a nonzero exit is fatal."""
    from ..override import ALERT_FIX, alert_failed, send_alert

    from ..override import alert_example

    if not cfg.alert_command.strip():
        raise ConfigError("digest --alert needs [crapkit] alert_command in crapkit.toml, "
                          f"for example {alert_example()}")
    body = f"crapkit digest (runs {prev['id']} -> {cur['id']}):\n" + "\n".join(lines) + "\n"
    code, printed = send_alert(cfg.alert_command, root, body)
    if code != 0:
        raise ToolError(f"{alert_failed('digest', code, printed)} - "
                        f"the digest above was not alerted; {ALERT_FIX}")


def _digest_store(root: Path) -> SnapshotStore:
    """The repo's snapshot store; a repo never measured is told to run coverage."""
    db_path = root / ".crapkit" / "crap.sqlite"
    if not db_path.is_file():
        raise CrapkitError(f"no snapshot in {root} - run `{_self()} coverage` first")
    return SnapshotStore(db_path)


def _has_coverage_goal(cfg) -> bool:
    return cfg.coverage_goal is not None or any(s.coverage_goal is not None for s in cfg.scopes)


def _digest_runs(store: SnapshotStore, prev: dict, cur: dict, cfg):
    from ..digest import build_digest, scope_coverage_pct

    if not _has_coverage_goal(cfg):
        return build_digest(store.read_crap(prev["id"]), store.read_crap(cur["id"]),
                            ceiling_of=cfg.ceiling_of)
    prev_rows, cur_rows = store.read_scored(prev["id"]), store.read_scored(cur["id"])
    return build_digest(prev_rows, cur_rows, ceiling_of=cfg.ceiling_of,
                        coverage_goal_of=cfg.coverage_goal_of,
                        prev_coverage=scope_coverage_pct(prev_rows),
                        cur_coverage=scope_coverage_pct(cur_rows))


def cmd_digest(args: argparse.Namespace) -> int:
    root = _command_root(args.repo)
    cfg = _load_repo_config(root)
    _lane_lint_pointer(root, cfg)
    store = _digest_store(root)
    pair = _digest_pair(store)
    if pair is None:
        return 0
    prev, cur = pair
    d = _digest_runs(store, prev, cur, cfg)
    if d.quiet:
        return 0  # an unchanged week says nothing
    for line in d.lines:
        print(line)
    if args.alert:
        _send_digest_alert(root, cfg, prev, cur, d.lines)
    return 0


def _scope_rollup_from_agg(scope_agg: dict, coverage_pct: dict | None = None,
                           cfg=None) -> dict[str, dict]:
    """Per-scope SQL sums shaped the way coverage --json shapes rows in hand.

    Both go through totals_from_counts, which is where the rounding rule lives:
    a second rounding here would make the same run read two ways.
    """
    from ..digest import scope_rollup, totals_from_counts

    return scope_rollup({scope: totals_from_counts(*agg) for scope, agg in scope_agg.items()},
                        coverage_pct=coverage_pct, thresholds=cfg)


def _trend_row(run: dict, agg: tuple, scope_agg: dict, *,
               coverage_pct: dict | None = None, cfg=None) -> dict:
    from ..digest import totals_from_counts

    t = totals_from_counts(*agg)
    return {"run_id": run["id"], "commit": run["commit"], "created_at": run["created_at"],
            "functions": t.functions, "over_target": t.over_target,
            "crap_load": t.crap_load, "avg": t.avg,
            "by_scope": _scope_rollup_from_agg(scope_agg, coverage_pct, cfg)}


def _print_trend(as_json: bool, rows_out: list, target: int) -> None:
    if as_json:
        _print_json({"target": target, "runs": rows_out})
        return
    for r in rows_out:
        print(f"run {r['run_id']:>3} @ {r['commit'][:11]} {r['created_at']}: "
              f"{r['over_target']} over ceiling, load {r['crap_load']}, avg {r['avg']}")


def _run_coverage_pct(store: SnapshotStore, run_id: int, scope_agg: dict) -> dict[str, float | None]:
    from ..digest import scope_coverage_pct

    return scope_coverage_pct(store.read_scored(run_id)) if scope_agg else {}


def _trend_payload(cfg, store: SnapshotStore) -> dict:
    """The whole series, shaped once. `trend --json` prints it and `report`
    renders it, so the page and the payload cannot describe the same run
    differently."""
    return {"target": cfg.target,
            "runs": [_trend_row(run, agg, scope_agg,
                                coverage_pct=_run_coverage_pct(store, run["id"], scope_agg),
                                cfg=cfg)
                     for run, agg, scope_agg in store.history_totals(
                         target=cfg.target, scope_targets=cfg.scope_targets)]}


def cmd_trend(args: argparse.Namespace) -> int:
    root = _command_root(args.repo)
    cfg = _load_repo_config(root)
    _lane_lint_pointer(root, cfg)
    payload = _trend_payload(cfg, _open_store(root))
    _print_trend(args.json, payload["runs"], cfg.target)
    return 0


# --- the static page ---------------------------------------------------------
#
# `report` measures nothing. It collects the payloads `worklist --json` and
# `trend --json` already answer, at their defaults, adds the per-lane staleness
# `load_uncovered` computes, and hands the lot to a pure renderer. Everything
# below is collection; the markup lives in crapkit.report.

def _report_worklist(root: Path, cfg, store: SnapshotStore) -> tuple[dict, list[str] | None]:
    """The ranked queue through the SAME shaping `worklist --json` prints,
    beside the scored paths that moved since the run for the page's banner."""
    from ..report import report_top
    from .queue import _worklist_for, _worklist_payload, _worklist_run, run_freshness

    latest = _worklist_run(root, store)
    wl = _worklist_for(root, cfg, store, latest, top=report_top(cfg.worklist_top), scopes=[])
    fresh = run_freshness(root, store, latest)
    return _worklist_payload(wl, latest, cfg, fresh, None), fresh.changed


def _report_lanes(root: Path, cfg) -> list[dict]:
    """Per-lane staleness, the detail the joined note throws away, and whether
    each stale lane withholds every file's dark lines or only the ones it names."""
    from ..uncovered import lane_views

    return lane_views(root, cfg)


def _report_payload(root: Path, cfg, store: SnapshotStore) -> dict:
    from datetime import datetime, timezone

    worklist, changed = _report_worklist(root, cfg, store)
    return {"changed_files": changed,
            "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "lanes": _report_lanes(root, cfg),
            "repo": root.name,
            "target": cfg.target,
            "trend": _trend_payload(cfg, store),
            "worklist": worklist}


def _write_report(root: Path, out: str, page: str) -> Path:
    """Write the page and say where it went.

    `_repo_out_path` decides where: a relative `--out` is repo-relative and may
    not climb out of the tree, an absolute one is the reader naming a
    destination on purpose, and the parent directory is created. That rule
    started here and three other writers copied it, so it lives in one place
    now. The page carries no relative asset and reads nothing from where it
    lands, so the destination changes nothing but who can open it. LF endings,
    because the page is an artifact people diff and publish.
    """
    path = _repo_out_path(root, out, "--out")
    path.write_text(page, encoding="utf-8", newline="\n")
    print(path)
    return path


def cmd_report(args: argparse.Namespace) -> int:
    """One self-contained page: the ranked worklist, the per-scope grades, the
    trend series, and a banner when stale artifacts make them untrustworthy."""
    from ..report import render_report

    root = _command_root(args.repo)
    cfg = _load_repo_config(root)
    _lane_lint_pointer(root, cfg)
    payload = _report_payload(root, cfg, _open_store(root))
    _write_report(root, args.out, render_report(payload))
    return 0


def cmd_runs(args: argparse.Namespace) -> int:
    """History without SQL: every run with kind, verdict, commit, lane set.
    `--visible-only` leaves held-out runs out, as list_runs sends it."""
    root = _command_root(args.repo)
    _runs_pointer(root)
    store = _open_store(root)
    if args.action == "prune":
        return _runs_prune(store, keep=args.keep, as_json=args.json)
    return _runs_list(store, root, as_json=args.json, held_out=not args.visible_only)


def _runs_pointer(root: Path) -> None:
    """The lane-lint pointer, when crapkit.toml loads. runs reads the store
    alone, so a config that does not load skips the pointer and never stops
    the listing or a prune."""
    try:
        cfg = _load_repo_config(root)
    except ConfigError:
        return
    _lane_lint_pointer(root, cfg)


def _runs_list(store: SnapshotStore, root: Path, *, as_json: bool, held_out: bool) -> int:
    """Every run, held-out runs only when `held_out`, with the one `verify`
    compares against today marked.

    "Which run is my baseline" is the question the taint rule turns on, and this
    is the command a reader reaches for to answer it. Asked with verify's own
    rule, runs behind HEAD included: after a branch switch the newest run can
    sit on the other branch, and marking it named a baseline verify never reads.
    """
    from ..gitio import GitFacts
    from ..store import pick_baseline

    history = store.list_runs(held_out=held_out)
    picked = pick_baseline(history, behind_head(GitFacts(root))).run
    baseline_id = picked["id"] if picked else None
    runs = [{"id": r["id"], "kind": r["kind"], "verdict_ok": r["verdict_ok"],
             "findings": r["findings"], "baseline": r["id"] == baseline_id,
             "commit": r["commit"], "lanes": sorted(r["lanes"]), "created_at": r["created_at"],
             "dirty": r["dirty"]}
            for r in history]
    if as_json:
        _print_json({"runs": runs})
        return 0
    for r in runs:
        print(_run_line(r))
    return 0


def _run_line(r: dict) -> str:
    """`verdict=-` means a run that produces no verdict, not a run that failed.
    `dirty` marks a run that measured uncommitted edits, which is why a newer
    run than the one marked `baseline` can stand above it."""
    verdict = {True: "ok", False: "FAILED", None: "-"}[r["verdict_ok"]]
    marks = "".join(f"  {word}" for word, on in (("dirty", r["dirty"]), ("baseline", r["baseline"]))
                    if on)
    return (f"run {r['id']:>3} @ {r['commit'][:11]} {r['created_at']} {r['kind']:<9} "
            f"verdict={verdict:<6} lanes={','.join(r['lanes']) or '-'}{marks}")


def _runs_prune(store: SnapshotStore, *, keep: int, as_json: bool) -> int:
    """Drop the runs outside the keep-set and hand the pages back to the OS.

    Keep is a floor on retention, not a cap: the keep-set also holds the digest
    pair, every passing verify baseline, every run an override names, and the
    newest non-hook run and identity collision witnesses. Runs added after
    selection belong to a later retention decision.
    """
    from ..store import prune_keep_set

    if keep < 1:
        raise ConfigError(f"runs prune --keep must be >= 1, got {keep}")
    history = store.list_runs(held_out=True)
    keep_ids = prune_keep_set(history, store.override_run_ids(), keep=keep,
                              identity_run_ids=store.identity_witness_run_ids())
    before = store.size_bytes()
    store.prune_claims(keep_ids)  # retention is one decision, runs and loop state together
    deleted = store.prune_runs(keep_ids, observed_ids={run["id"] for run in history})
    store.vacuum()  # the DELETE alone frees pages, not disk
    _print_prune(deleted, len(keep_ids), before - store.size_bytes(), as_json)
    return 0


def _print_prune(deleted: int, kept: int, freed: int, as_json: bool) -> None:
    if as_json:
        _print_json({"pruned_runs": deleted, "kept_runs": kept, "freed_bytes": freed})
        return
    print(f"runs prune: deleted {deleted} run(s), kept {kept}, freed {freed} byte(s)")


def cmd_overrides(args: argparse.Namespace) -> int:
    """The override audit trail, read back out of the snapshot store."""
    store = _open_store(_command_root(args.repo))
    trail = [{"run_id": rid, "path": path, "function": name, "crap": crap,
              "reason": reason, "created_at": ts, "commit": sha}
             for rid, path, name, crap, reason, ts, sha in store.read_overrides_all()]
    if args.json:
        _print_json({"overrides": trail})
        return 0
    for o in trail:
        print(f"run {o['run_id']:>3} @ {o['commit'][:11]} {o['created_at']}  crap {o['crap']:.1f}  "
              f"{o['path']}  {o['function']}  ({o['reason']})")
    return 0


_NO_SPAN = "function not in the latest run"

_NO_CONTEXT = ("no context data - run the py lane with dynamic_context = "
               "test_function and a --show-contexts JSON report")

class _ExplainCtx(NamedTuple):
    """What explain looks up ONCE for the whole command and reuses per match.

    Every one of these used to be redone for each matched function: the lane
    artifacts reparsed for dark lines and again for test attribution, the
    ratchet file reread, crapkit.toml reloaded, the run table rescanned to find
    the newest run. None of them depends on which function is being explained,
    so a file with four overloads paid for four of each.
    """
    root: Path
    path: str
    run_id: int | None
    uncovered: MissingLines
    ratchet: list | None
    contexts: dict
    rows: list  # the selector run's rows of the file: what a carried mark is asked against
    proved: bool  # the marks file proves its key identity, so a mark may carry
    scope: str = ""
    unmeasured_by_run: Mapping = MappingProxyType({})


def cmd_explain(args: argparse.Namespace) -> int:
    """The trajectory behind a verdict, assembled once and then rendered.

    Text and --json read the same payload, so a section can never say one thing
    to a human and another to a wrapper.
    """
    root = _command_root(args.repo)
    cfg = _load_repo_config(root)
    _lane_lint_pointer(root, cfg)
    store = _open_store(root)
    # from where the user stands; a directory holds no function to explain
    args.path = _not_a_directory(_repo_relative(args.path, root, _stand(args.repo)), root)
    runs = store.list_runs()
    selector = _selector_run(store, runs, args.path)
    matches = _explain_selection(store, selector, args.path, args.name)
    if not matches:
        raise CrapkitError(f"no function matching {args.name!r} in {args.path} appears in any run")
    ctx = _explain_ctx(root, cfg, store, args, runs, selector)
    _print_explain(args, [_explain_payload(ctx, store, args, *match) for match in matches])
    return 0


def _newest_id(runs: list[dict], admit) -> int | None:
    """The newest run ADMIT admits."""
    return next((r["id"] for r in reversed(runs) if admit(r)), None)


def _selector_run(store: SnapshotStore, runs: list[dict], path: str) -> int | None:
    """The run a start line and an `(anonymous)#N` handle name a position in.

    The one `brief` reads, the newest trusted run, so one line names one
    function in both commands. A failed verify after it holds other positions
    and is not that run. When that run no longer holds PATH, the newest trusted
    run that does, so a dropped file keeps its positions. A store with no
    trusted run holding the file falls back to its newest run with rows for it.
    """
    from ..store import is_rowful, is_trusted

    for admit in (is_trusted, is_rowful):
        found = _newest_holding(store, [r["id"] for r in runs if admit(r)], path)
        if found is not None:
            return found
    return None


def _newest_holding(store: SnapshotStore, ids: list[int], path: str) -> int | None:
    """The newest of IDS whose run holds rows for PATH."""
    return next((run_id for run_id in reversed(ids) if store.read_positions(run_id, path)), None)


def _explain_selection(store: SnapshotStore, run_id: int | None, path: str,
                       name: str) -> list[tuple[str, str]]:
    """What NAME selects, as (long name, key name) pairs, by the rule `brief`
    runs: `keys.select` over one run's positions in the file. Names match
    against every long name a stored run scored there, so a function that run
    no longer holds keeps its trajectory, under the key its ordinal spells."""
    from ..keys import select

    rows = store.read_positions(run_id, path) if run_id is not None else []
    return select(rows, name, store.long_names(path), run_id=run_id)


def _explain_ctx(root: Path, cfg, store: SnapshotStore, args, runs: list[dict],
                 selector: int | None) -> _ExplainCtx:
    """The legacy mark proof reads SELECTOR's rows, the run the name was
    resolved in. The newest run can hold nothing of a file it dropped, and an
    empty proof covers no file the tree still holds."""
    from ..store import is_rowful
    from ..universe import owning_scope, scope_matchers
    from .scoring import _run_unmeasured_scopes

    run_id = _newest_id(runs, is_rowful)
    rows = store.read_positions(selector, args.path) if selector is not None else []
    entries = _ratchet_entries(root, cfg)
    proved = _ratchet_key_version(root, cfg, rows, store, entries) != 0
    scope = owning_scope(args.path, scope_matchers(cfg.scopes)) or ""
    unmeasured = {r["id"]: _run_unmeasured_scopes(cfg, r)
                  for r in runs if r["kind"] != "inventory"}
    return _ExplainCtx(root, args.path, run_id, load_uncovered(root, cfg), entries,
                       _contexts_for_path(root, cfg, args.path) if args.tests else {},
                       rows, proved, scope, unmeasured)


def _explain_history(ctx: _ExplainCtx, store: SnapshotStore, key: str) -> list[dict]:
    """One function's run history with published cov (None when unmeasured)."""
    from types import SimpleNamespace
    from ..score import published_coverage

    out = []
    for h in store.function_history(ctx.path, key):
        unmeasured = ctx.unmeasured_by_run.get(h["run_id"], ())
        row = SimpleNamespace(scope=ctx.scope, cov=h["cov"], flag=h["flag"], remedy=None)
        out.append({**h, "cov": published_coverage(row, unmeasured).cov})
    return out


def _explain_payload(ctx: _ExplainCtx, store: SnapshotStore, args, long_name: str,
                     key: str) -> dict:
    """One function's whole packet. The span is looked up once and passed down:
    dark lines, --history and --tests all want the same line range."""
    span = _latest_place(store, ctx.run_id, ctx.path, key)
    out = {"long_name": long_name,
           "history": _explain_history(ctx, store, key),
           **_mark_fields(ctx, key),
           **_dark_fields(ctx.uncovered, ctx.path, span)}
    if args.history:
        out.update(_commits_fields(ctx.root, ctx.path, span))
    if args.tests:
        out.update(_tests_fields(ctx.contexts, span, _withheld(ctx.uncovered, ctx.path)))
    return out


def _print_explain(args, payloads: list[dict]) -> None:
    """Text unless asked for JSON. The flag is read defensively because explain
    answered in text long before it had one, and an absent flag means text."""
    if getattr(args, "json", False):
        _print_json({"path": args.path, "name": args.name, "functions": payloads})
        return
    for p in payloads:
        print(f"{args.path}  {p['long_name']}")
        _print_history(p["history"])
        print(f"  mark: {_ratchet_mark(p)}")
        _print_uncovered(p)
        _explain_extras(p)


def _latest_place(store: SnapshotStore, run_id: int | None, path: str, long_name: str):
    """The newest non-hook run's FunctionPlace for one function, or None: its
    (start, end), scope and flag.

    A targeted lookup off the (run_id, path) index; this used to materialize
    every row of that run to find one.
    """
    return None if run_id is None else store.function_place(run_id, path, long_name)


def _mark_fields(ctx: _ExplainCtx, key: str) -> dict:
    """The mark brief reads for the function under KEY, and the key a signature
    edit carried it from. null and a note when the repo carries no marks file:
    an unmarked function and a repo with no ratchet both read as null, and they
    want different moves.

    KEY is the key name, so `explain path f#2` reads the second twin's mark and
    a bare `f` reads the worst twin's, as `brief` does.
    """
    from .queue import _brief_mark

    mark = _brief_mark(ctx.ratchet, (ctx.path, key), ctx.rows, ctx.proved)
    fields = {"ratchet_mark": mark.value, "carried_from": mark.carried_from}
    return fields if ctx.ratchet is not None else {**fields, "ratchet_mark_note": "no ratchet file"}


def _dark_fields(uncovered: MissingLines, path: str, span) -> dict:
    """The dark lines inside one span, or null and the reason there are none.

    null when no artifact could answer, never []: [] is what a function every
    artifact ran reports, and it would read as nothing left to test. The note
    reads the row's flag and scope, as brief's does: a function in a scope no
    lane covers gets that note, never another lane's.
    """
    if span is None:
        return {"uncovered_lines": None, "uncovered_lines_note": _NO_SPAN}
    note = uncovered.note_for(path, span.flag or "", span.scope)
    if note:
        return {"uncovered_lines": None, "uncovered_lines_note": note}
    return {"uncovered_lines": uncovered.in_span(path, span[0], span[1])}


def _commits_fields(root: Path, path: str, span) -> dict:
    """The commits that touched the span, or null and why git had none to give.

    A git failure is named, never read as a function nothing ever touched."""
    if span is None:
        return {"commits": None, "commits_note": _NO_SPAN}
    try:
        return _span_commits(root, path, span)
    except GitError as exc:
        return {"commits": None,
                "commits_note": (f"git cannot read the history of {path}:{span[0]}-{span[1]} ({exc}); "
                                 "fix what git reports, then run `crapkit explain --history` again")}


def _span_commits(root: Path, path: str, span) -> dict:
    """`git log -L` over HEAD's lines, which is what it reads. The run measured
    the working tree, so its span moves through the uncommitted diff first: four
    new lines above a function made git answer with the function below it, and
    forty made it refuse a span past HEAD's last line. Before the first commit
    every line is uncommitted. Raises GitError."""
    from ..gitio import has_commit

    head = _head_span(_worktree_hunks(root, path), span[0], span[1]) if has_commit(root, "HEAD") else None
    if head is None:
        return {"commits": None,
                "commits_note": (f"{path}:{span[0]}-{span[1]} holds only uncommitted lines, "
                                 "so no commit has touched it yet")}
    return {"commits": _function_commits(root, path, *head)}


_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", re.MULTILINE)


class _Hunk(NamedTuple):
    """One `git diff -U0 HEAD` hunk: HEAD's `old_count` lines from `old` became
    the working tree's `new_count` lines from `new`. With a count of 0 the
    other side's number is the line the insertion or deletion sits after."""
    old: int
    old_count: int
    new: int
    new_count: int

    def holds(self, line: int) -> bool:
        """The working-tree LINE is one of this hunk's new lines."""
        return self.new <= line < self.new + self.new_count

    def before(self, line: int) -> bool:
        """This hunk ends above the working-tree LINE."""
        return self.new + max(self.new_count, 1) - 1 < line

    def head_lines(self) -> tuple[int, int] | None:
        """The HEAD lines this hunk replaced, or None for a pure insertion."""
        return (self.old, self.old + self.old_count - 1) if self.old_count else None


def _worktree_hunks(root: Path, rel_path: str) -> list[_Hunk]:
    """How the working tree's copy of REL_PATH, staged edits included, differs
    from HEAD's. Raises GitError."""
    from ..gitio import _git

    out = _git(root, "--literal-pathspecs", "diff", "-U0", "--no-color", "--no-ext-diff",
               "--no-textconv", "HEAD", "--", rel_path)
    return [_Hunk(int(old), int(old_count or 1), int(new), int(new_count or 1))
            for old, old_count, new, new_count in _HUNK.findall(out)]


def _head_line(hunks: list[_Hunk], line: int) -> tuple[int, int] | None:
    """The HEAD lines behind one working-tree LINE: itself shifted past the
    hunks above it, the lines an edit replaced, or None for a new line."""
    shift = 0
    for hunk in hunks:
        if hunk.holds(line):
            return hunk.head_lines()
        if not hunk.before(line):
            break
        shift += hunk.old_count - hunk.new_count
    return line + shift, line + shift


def _head_span(hunks: list[_Hunk], start: int, end: int) -> tuple[int, int] | None:
    """The HEAD lines a working-tree span came from, or None when every line in
    it is new. The mapping never runs backwards, so the ends bound it."""
    found = [pair for pair in (_head_line(hunks, n) for n in range(start, end + 1)) if pair]
    if not found:
        return None
    return found[0][0], found[-1][1]


def _withheld(uncovered: MissingLines, path: str) -> str:
    """Why PATH's line numbers in the lane artifacts no longer point at its
    code, or "": the verdict that withholds its dark lines."""
    return uncovered.note or uncovered.moved(path)


def _tests_fields(contexts: dict, span, withheld: str = "") -> dict:
    """No span means silence, not guidance: nothing is missing for a function
    the latest run does not carry.

    The test ids sit on the same line numbers as the dark lines, so a file
    whose dark lines are withheld has its tests withheld with the same note.
    Read off a stale artifact they credited a function with the tests that ran
    whatever used to sit on its lines."""
    if span is None:
        return {"tests": None}
    if withheld and contexts:
        return {"tests": None, "tests_note": withheld}
    tests = _contexts_for_span(contexts, span)
    return {"tests": tests} if tests else {"tests": None, "tests_note": _NO_CONTEXT}


def _contexts_for_path(root: Path, cfg, path: str) -> dict[int, set]:
    """line -> test ids for ONE file, off every visible lane's artifact, parsed once.

    Every matched function used to reparse every artifact to ask the same
    question about the same file. Each lane's format adapter answers; istanbul
    records no contexts and answers without opening its artifact.
    """
    from ..coverage_format import lane_format

    by_line: dict[int, set] = {}
    for lane in cfg.visible_lanes:
        artifact = root / lane.artifact
        if not artifact.is_file():
            continue
        for line, ids in lane_format(lane).contexts(lane, root, artifact, path).items():
            by_line.setdefault(line, set()).update(ids)
    return by_line


def _contexts_for_span(contexts: dict, span) -> list[str]:
    """The test ids recorded against any line inside one span, sorted."""
    return sorted({t for line, ids in contexts.items()
                   if span[0] <= line <= span[1] for t in ids})


def _function_commits(root: Path, rel_path: str, start: int, end: int,
                      limit: int = 10) -> list[dict]:
    """Commits that touched HEAD's lines START to END, subject AND body, as git
    stored them but for a CRLF, which ends a body line as LF does. Raises
    GitError.

    The body is what says why a span keeps changing; a subject line rarely does.
    The span is the reader's, and git numbers it in HEAD's copy of the file at LF
    only, so HEAD's bytes place it first.
    """
    from ..diffparse import git_span
    from ..gitio import commit_messages, line_commits, start_read

    start, end = git_span(start_read(root, "cat-file", "blob", f"HEAD:./{rel_path}").result(),
                          start, end)
    messages = commit_messages(root, line_commits(root, rel_path, start, end, limit))
    return [{"sha": sha, "date": date, "subject": subject,
             "body": body.replace("\r\n", "\n").strip("\n")}
            for sha, date, subject, body in messages]


def _explain_extras(p: dict) -> None:
    if "commits" in p:
        _explain_commits(p)
    if "tests" in p:
        _explain_tests(p)


def _explain_commits(p: dict) -> None:
    """A body indents under its commit; a bodiless commit keeps the one line it
    always printed. A paragraph break stays blank rather than six spaces."""
    if p["commits"] is None:
        print(f"  commits: {p['commits_note']}")
        return
    for c in p["commits"]:
        print("\n".join(_commit_text(c)))


def _commit_text(c: dict) -> list[str]:
    """A commit's printed lines. Every break str.splitlines knows ends one, so a
    \\r or a form feed in a message starts an indented line instead of moving the
    cursor back over the sha or the indent. --json keeps them as committed."""
    head, *rest = c["subject"].splitlines() or [""]
    return [f"    {c['sha']} {c['date']} {head}"] + [
        f"      {line}" if line else "" for line in rest + c["body"].splitlines()]


def _explain_tests(p: dict) -> None:
    if p["tests"] is None:
        if "tests_note" in p:
            print(f"  tests: {p['tests_note']}")
        return
    for t in p["tests"]:
        print(f"    covered by {t}")


def _print_uncovered(p: dict) -> None:
    print(f"  uncovered lines: {_uncovered_text(p)}")


def _uncovered_text(p: dict) -> str:
    lines = p["uncovered_lines"]
    if lines is None:
        return f"none ({p['uncovered_lines_note']})"
    return ", ".join(str(n) for n in lines) or "none"


def _print_history(history: list) -> None:
    for h in history:
        cov = "-" if h["cov"] is None else f"{h['cov']:.0%}"
        crap = "-" if h["crap"] is None else f"{h['crap']:.1f}"
        print(f"  run {h['run_id']:>3} @ {h['commit'][:11]} {h['kind']:<9} "
              f"ccn {h['ccn']:>3}  cov {cov:>5}  crap {crap:>8}  {h['flag'] or '-'}")


def _ratchet_mark(p: dict) -> str:
    if "ratchet_mark_note" in p:
        return p["ratchet_mark_note"]
    from .queue import carried_text

    mark = p["ratchet_mark"]
    return ("none (below target or never marked)" if mark is None
            else f"{mark:.4f} (committed high-water mark){carried_text(p['carried_from'])}")
