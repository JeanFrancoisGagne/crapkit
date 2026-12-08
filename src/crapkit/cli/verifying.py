"""The verdict commands: `verify` (baseline pick, lanes, gate/ratchet/failure
evaluation, override audit, claim release), `hook-precommit` (the staged-function
ceiling gate and its audited env override) and `test-scoped` (routing changed
files to their scope's isolated test command). All three answer the same
question at different moments: does this change hold?"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from .. import config, lane_results
from ..errors import ConfigError, CrapkitError, ToolError
from ..invariants import STORED, UNSETTLED, check_rows, check_verdict
from ..invocation import _self
from ..lane_command import refuse_lint
from ..named import first_few
from ..repopath import typed_path
from ..store import SnapshotStore, StoreFault
from ..universe import owning_scope, route_to_templates
from ._shared import (_analysis_tools, _command_root, _emit_findings,
                      _load_ratchet_or_die, _load_repo_config, _print_json,
                      _ratchet_key_version, _refuse_unwritable_outputs, _repo_out_path,
                      _repo_relative, _say_left_out, _stand, _unreadable_json, _write_tsv,
                      behind_head, no_config, repo_text)
from .scoring import _measured_uncommitted, _scored_run, _store_record_fields, refusal_head

if TYPE_CHECKING:
    from ..ratchet import RatchetDelta, RatchetEntry
    from ..ratchetfile import RatchetFile


def _emit_verify_findings(root: Path, args, verdict, uncovered: list) -> None:
    """`uncovered` is every changed line no lane ran: each one is a warning
    whether or not the lines breach diff_uncovered_max."""
    if not (args.sarif or args.github):
        return
    from ..verify import sarif_results

    _emit_findings(root, args.sarif, args.github, sarif_results(verdict, uncovered))


def _no_baseline(root: Path, runs: list[dict] = ()) -> str:
    """No trusted run to measure against. When the store holds a partial run,
    the line names the lanes it went without: while one of them keeps failing,
    every `coverage` comes back partial, and "run coverage first" loops."""
    partial = next((r for r in reversed(runs) if r["kind"] == "partial"), None)
    if partial is None:
        return (f"no trusted scored baseline in {root} - run `{_self()} coverage` first "
                "(failed verifies and hook runs never serve as baselines)")
    return (f"no trusted scored baseline in {root}: run {partial['id']} is partial, measured "
            f"without {_missing_lanes(root, partial)} (a lane that failed, or one `--lane` "
            f"left out), and a partial run never serves as a baseline; `{_self()} coverage` "
            "records one once every visible lane passes")


def _missing_lanes(root: Path, run: dict) -> str:
    """`lane ui` or `lanes a, b`: the visible lanes a run holds no provenance
    for. A held-out lane is never part of a baseline, so it is never missing."""
    missing = [lane.name for lane in _load_repo_config(root).visible_lanes if lane.name not in run["lanes"]]
    return f"lane{'s' if len(missing) > 1 else ''} {', '.join(missing)}"


def _taint_note(pick) -> str:
    """Why the newest trusted run is not the baseline, and the two ways past it.

    Both escapes are in the line because both are legitimate: answer the
    findings, or accept the newer run by name, which is a visible act somebody
    can audit later.
    """
    fallback = ("nothing older is left to measure against" if pick.run is None else
                f"measuring against run {pick.run['id']} @ {pick.run['commit'][:11]} instead")
    return (f"run {pick.skipped['id']} is not the baseline: verify run {pick.blocker['id']} "
            f"FAILED with {pick.blocker['findings']} finding(s) and no passing verify has "
            f"cleared it since - {fallback}, so those findings stay visible. Fix them, or "
            f"pass `--baseline {pick.skipped['id']}` to accept the newer run deliberately.")


def _named_baseline(store: SnapshotStore, root: Path, requested: int) -> dict:
    """`--baseline ID` bypasses the taint rule: naming a run is the deliberate act.
    `ratchet seed` and `ratchet prune` admit a named run by the same rule."""
    from ..store import admit_baseline

    return admit_baseline(store.list_runs(), requested, none_trusted=_no_baseline(root))


def _verify_baseline(root: Path, store: SnapshotStore, requested: int | None, git) -> dict:
    """The trusted run this verify measures against: the newest clean one
    behind HEAD that the taint rule admits."""
    from ..store import pick_baseline

    if requested is not None:
        return _named_baseline(store, root, requested)
    runs = store.list_runs()
    pick = pick_baseline(runs, behind_head(git))
    if pick.run is None:
        raise _unpicked(root, runs, pick, git)
    _warn_dirty_passed(runs, pick.run, behind_head(git))
    if pick.blocker:
        print(f"warning: {_taint_note(pick)}", file=sys.stderr)
    return pick.run


def _warn_dirty_passed(runs: list[dict], chosen: dict, behind) -> None:
    """Name the dirty runs newer than `chosen` the pick passed over, on one line."""
    from ..store import dirty_note, passed_dirty

    passed = passed_dirty(runs, chosen, behind)
    if passed:
        print(f"warning: {dirty_note(passed, chosen)}", file=sys.stderr)


def _unpicked(root: Path, runs: list[dict], pick, git) -> CrapkitError:
    """Why no run behind HEAD can serve: a failure stands in front of every one,
    every one measured uncommitted edits, the store holds no trusted run at
    all, or every trusted run sits on history HEAD does not contain (exit 4,
    as the ancestor check always gave)."""
    from ..store import dirty_note, passed_dirty

    if pick.blocker:
        return CrapkitError(_taint_note(pick))
    dirty = passed_dirty(runs, None, behind_head(git))
    if dirty:
        return CrapkitError(dirty_note(dirty, None))
    return _none_trusted_behind(root, runs, git)


def _none_trusted_behind(root: Path, runs: list[dict], git) -> CrapkitError:
    """No trusted run at all, or none at or behind HEAD."""
    from ..errors import GitError
    from ..store import is_trusted

    trusted = [r for r in runs if is_trusted(r)]
    if not trusted:
        return CrapkitError(_no_baseline(root, runs))
    commit = trusted[-1]["commit"]
    newest = f"the newest, run {trusted[-1]['id']} @ {commit[:11]},"
    return GitError(f"no trusted run in {root} is at or behind HEAD; "
                    f"{_not_behind(git, commit, newest)}")


def _require_ancestor(git, commit: str, held=None) -> None:
    """Exit 4 when a named or portable baseline's commit is not behind HEAD.

    `held(commit)` says whether this clone holds the commit at all. `git
    merge-base --is-ancestor` exits 128 on a commit it does not hold, which read
    as "not an ancestor" and was blamed on a rewrite."""
    from ..errors import GitError

    if not git.is_ancestor(commit):
        raise GitError(_not_behind(git, commit, f"baseline commit {commit[:11]}", held))


def _not_behind(git, commit: str, subject: str, held=None) -> str:
    """`SUBJECT is not an ancestor of HEAD` and the thing to blame, in order of
    what git can prove: a shallow clone that never fetched it (fetch deeper), a
    commit this clone does not hold, which a store copied from another clone (a
    CI cache keyed on a branch) can name (fetch it), a branch that holds it and
    HEAD does not (a branch switch: measure this branch), or no branch at all (a
    rebase or an amend rewrote it; an amend keeps the old commit in the object
    store, so that one still reads as a rewrite)."""
    head = f"{subject} is not an ancestor of HEAD"
    if git.is_shallow():
        return (f"{head} in this shallow clone, which does not hold it; set fetch-depth: 0 "
                "on the checkout or run git fetch --unshallow")
    if held is not None and not held(commit):
        return (f"{subject} is not in this clone, so git cannot say whether it is behind HEAD; "
                f"fetch it with `git fetch origin {commit}`, or run `{_self()} coverage` here "
                "for a baseline this clone holds")
    branches = git.branches_containing(commit)
    if branches:
        return (f"{head}: it was made on branch {', '.join(branches[:3])} - run "
                f"`{_self()} coverage` on this branch for a baseline here")
    return f"{head} (rebase or amend rewrote history) - run `{_self()} coverage` for a fresh baseline"


def _baseline_behind(git, store: SnapshotStore, basis: str) -> dict:
    """The newest trusted run at or behind the fork point.

    A run made further up the branch would measure the diff from its own commit,
    and everything committed before it stops being touched — which is exactly the
    shrinking --base exists to stop.

    A dirty run is passed over as verify's own pick passes it over, and the
    warning names it: it measured edits the fork point does not hold.
    """
    from ..store import passed_dirty, trusted_runs

    def behind(run: dict) -> bool:
        return git.is_ancestor(run["commit"], basis)

    trusted = trusted_runs(store)
    picked = next((r for r in reversed(trusted) if not r["dirty"] and behind(r)), None)
    if picked is None:
        raise CrapkitError(_none_behind(basis, passed_dirty(trusted, None, behind)))
    _warn_dirty_passed(trusted, picked, behind)
    return picked


def _none_behind(basis: str, dirty: list[dict]) -> str:
    """No clean trusted run at or behind the fork point: the dirty ones that are, or none."""
    from ..store import dirty_note

    if dirty:
        return dirty_note(dirty, None)
    return (f"no trusted scored run at or behind {basis[:11]} - run `{_self()} coverage` "
            "on the base commit before verifying against it")


def _tsv_baseline(root: Path, rel: str) -> dict:
    """A baseline read from a file the repo carries, for a clone whose .crapkit/
    is gitignored. Its lanes are the test results the file carries: a file
    written before it carried them holds none, so it can neither report a
    shrinking suite nor forgive a failure the baseline run already had, and
    verify says so."""
    from ..verify import parse_baseline_tsv

    path = typed_path(rel, root)
    if not path.is_file():
        raise CrapkitError(f"no baseline file at {path} - write one with `verify --emit-baseline`")
    try:
        parsed = parse_baseline_tsv(repo_text(path, rel))
    except (ValueError, UnicodeError) as exc:
        raise ConfigError(f"unreadable baseline file {rel}: {exc}") from exc
    return {"id": None, "commit": parsed.commit, "kind": parsed.kind,
            "lanes": parsed.lanes, "rows": parsed.rows, "fields": parsed.fields, "file": rel}


def _pick_baseline(root: Path, store: SnapshotStore, args, basis: str | None, git) -> dict:
    if args.baseline_tsv:
        return _tsv_baseline(root, args.baseline_tsv)
    if basis:
        return _baseline_behind(git, store, basis)
    return _verify_baseline(root, store, args.baseline, git)


def _seed_hint(store: SnapshotStore, args, baseline: dict, git) -> tuple[dict | None, bool]:
    """What a stamp refusal may say about the seed that clears it: the run
    `--baseline ID` named (None without one), and whether a failed verify pins
    a plain `ratchet seed` to an older run (#75).

    Only a run the caller named goes into the refusal. The newer run the taint
    rule passed over lives in this store alone: the Action quotes the refusal in
    a pull request comment, where its id names nothing, and on a runner that
    keeps its workspace it was the pull request head's own run, whose seed would
    sign the breach the failed verify found as the new ceiling. The refusal says
    the seed is pinned; the taint warning and seed's own line name the run on
    the machine that holds it.
    """
    from ..store import pick_baseline

    if args.baseline is not None:
        return baseline, False
    return None, pick_baseline(store.list_runs(), behind_head(git)).skipped is not None


def _verify_basis(root: Path, store: SnapshotStore, args, git) -> tuple[dict, str]:
    """(the baseline record, the commit the diff is measured from).

    --base pins the basis to merge-base(REF, HEAD) instead of the baseline run's
    own commit; without it the two are the same commit and nothing changes.
    """
    from ..gitio import has_commit, merge_base

    basis = merge_base(root, args.base) if args.base else None
    baseline = _pick_baseline(root, store, args, basis, git)
    _require_ancestor(git, baseline["commit"], held=lambda commit: has_commit(root, commit))
    return baseline, basis or baseline["commit"]


def _baseline_rows(store: SnapshotStore, baseline: dict) -> list:
    """The baseline's scored rows, read once: the `--baseline-tsv` file's own,
    or the stored run's. The portable file and the crossing check share them."""
    rows = baseline.get("rows")
    return store.read_scored(baseline["id"]) if rows is None else rows


def _lane_drops(lanes, baseline: dict, provenance: dict) -> dict[str, tuple[str, int | None]]:
    """Each scope's (lane, tests dropped): the first lane covering the scope,
    and the baseline's test count for it minus this run's, None when either
    run counted none."""
    drops: dict[str, tuple[str, int | None]] = {}
    for lane in lanes:
        then = lane_results.results_of(baseline, lane.name).tests
        now = lane_results.read_results(provenance.get(lane.name, {})).tests
        dropped = None if then is None or now is None else then - now
        for scope in lane.scopes:
            drops.setdefault(scope, (lane.name, dropped))
    return drops


def _damped(store: SnapshotStore, cfg, verdict, commits: tuple[str, ...]):
    """The verdict once each crossing an earlier trusted run of the fresh or
    the baseline's commit measured over its ceiling is damped, each named on
    stderr. stderr, because `--json` prints one object on stdout."""
    from ..verify import damp_crossings

    if not verdict.crossings:
        return verdict
    verdict, lines = damp_crossings(verdict, _over_before(store, cfg, commits))
    for line in lines:
        print(line, file=sys.stderr)
    return verdict


def _over_before(store: SnapshotStore, cfg, commits: tuple[str, ...]) -> dict[tuple[str, str], str]:
    """Each (path, key name) a trusted run of one of COMMITS measured over its
    ceiling, mapped to the newest such run."""
    from ..score import over_ceiling
    from ..store import trusted_runs
    from ..verify import keyed_rows

    found: dict[tuple[str, str], str] = {}
    for run in (r for r in trusted_runs(store) if r["commit"] in commits):
        found.update((key, f"run {run['id']} @ {run['commit'][:11]}")
                     for key, row in keyed_rows(store.read_scored(run["id"])).items()
                     if over_ceiling(row.crap, cfg.ceiling_of(row.scope)))
    return found


def _baseline_fields(store: SnapshotStore, baseline: dict) -> dict:
    """The baseline's extension fields: the `--baseline-tsv` file's own, or the stored run's."""
    fields = baseline.get("fields")
    if fields is not None:
        return fields
    return store.read_fields(baseline["id"]) if baseline.get("id") is not None else {}


def _emit_baseline(root: Path, baseline: dict, rows: list, rel: str | None,
                   fields: dict | None = None) -> None:
    """Write the baseline this run used as a portable file, before the verdict:
    a run that ends in a failure still owes the operator its basis. The file
    names the tests that run failed, so a verify against it forgives the same
    failures a verify against the stored run does.

    Through `_repo_out_path`, so `--emit-baseline out/new/b.tsv` creates the
    directory the way `--export`, `--sarif` and `report --out` do."""
    from ..verify import baseline_tsv_lines

    if not rel:
        return
    _write_tsv(_repo_out_path(root, rel, "--emit-baseline"),
               baseline_tsv_lines(baseline["commit"], baseline["kind"], rows,
                                  lane_results.portable_results(baseline), fields))


def _verify_store(root: Path, tsv_baseline: str | None) -> SnapshotStore:
    """A fresh clone has no .crapkit/ at all. With a portable baseline the store
    is created here, since this run is the first thing that will ever write it."""
    db_path = root / ".crapkit" / "crap.sqlite"
    if not (db_path.is_file() or tsv_baseline):
        raise CrapkitError(f"no baseline snapshot in {root} - run `{_self()} coverage` first")
    db_path.parent.mkdir(parents=True, exist_ok=True)
    return SnapshotStore(db_path)


def _guard_ratchet_stamp(saved, cfg, named: dict | None = None, pinned: bool = False) -> None:
    """Refuse to weigh fresh scores against marks another metric produced, in
    the scopes whose rules moved.

    Runs before the lanes do: a metric bump that silently kept 40k old marks is
    what this exists to stop, and finding out after a 40-minute run is too late.
    It runs after the baseline is read, so `named`, the run `--baseline ID`
    names, can be the run the refusal says to seed from, and `pinned` can say
    a failed verify holds a plain seed on an older run.
    """
    from ..ratchet import coverage_then_seed

    if saved.blank:
        return
    if not saved.metric_stamp:
        print(f"warning: {cfg.ratchet_file} carries no metric stamp (written before stamping) - "
              f"{coverage_then_seed()} to stamp it", file=sys.stderr)
        return
    _refuse_or_warn(verify_stamp_conflict(saved, cfg), cfg.ratchet_file, named, pinned)


def _refuse_or_warn(conflict, name: str, named: dict | None, pinned: bool) -> None:
    """Refuse when a marked scope moved; else warn once when a mode was inferred."""
    if conflict is None:
        return
    if conflict.refuses:
        raise ConfigError(_stamp_refusal(conflict, name, named, pinned))
    if conflict.inferred:
        print(_inferred_warning(conflict.inferred, name), file=sys.stderr)


def verify_stamp_conflict(saved, cfg):
    """How the marks differ from what a run on `cfg` measures, as verify weighs them.

    The marks are read first: a line no reader parses, a cut scope stamp line
    among them, refuses naming that line, as seed and prune do. Weighed as a
    stamp first, it would name coverage, prune and seed, and prune and seed
    refuse that line.

    Marks a scope's stamp can be read from are weighed scope by scope against
    the running per-scope stamp. A single-number file that holds no mark, and
    any other stamp crapkit cannot read, compare as one value with the single
    number; the tighten then signs the running per-scope stamp over a passing
    file."""
    from ..ratchet import ScopeStamps, SingleNumberStamp, as_one_value, running_stamp

    entries, stamp = saved.entries, saved.metric_stamp
    if isinstance(stamp, ScopeStamps) or (isinstance(stamp, SingleNumberStamp) and entries):
        return saved.stamp_conflict(running_stamp(cfg), marked_scopes(entries, cfg))
    return as_one_value(stamp, running_stamp(cfg))


def marked_scopes(entries, cfg) -> frozenset[str]:
    """The scopes the config places the marks' paths in, by the rule that
    places a scored function. A mark no scope claims counts toward none."""
    from ..universe import scope_matchers

    matchers = scope_matchers(cfg.scopes)
    return frozenset(filter(None, (owning_scope(entry.path, matchers) for entry in entries)))


def _inferred_warning(scopes: tuple, name: str) -> str:
    return (f"warning: {name} records one analysis number and no coverage mode, so verify read "
            f"scope(s) {', '.join(scopes)} as measured by the coverage readers 0.8.x read for "
            "their lanes; nothing to do: the next seed or passing verify records each scope's mode")


# Why the stock remedy alone would loop on a store a failed verify pins.
_PINNED_SEED = ("; a failed verify in this store pins a plain seed to an older run, and "
                "seed's line then names the newer run to read instead")

class _JudgedMarks(NamedTuple):
    """The marks verify judges against, and the commit that held them: None when
    they are the file on the tree."""
    marks: object
    commit: str | None


def _judged_marks(root: Path, saved, baseline: dict, name: str) -> _JudgedMarks:
    """The marks verify judges against: the file on disk, or, when it is missing
    or blank, the newest marks the history from the baseline's commit to HEAD
    committed.

    A deleted or emptied marks file read as a repo that never marked any debt,
    so a marked function whose CRAP rose passed with exit 0. Marks are usually
    seeded after the baseline run, so the baseline's own commit is not enough.
    The stand-in is only judged against; verify never writes it back. A history
    the clone cannot read refuses with GitError, exit 4, since judging against
    no marks would pass the rise the stand-in exists to catch.
    """
    from ..marks_history import newest_committed_marks

    found = newest_committed_marks(root, baseline["commit"], name) if saved.blank else None
    if found is None:
        return _JudgedMarks(saved, None)
    commit, committed = found
    _warn_marks_stand_in(saved, committed, commit[:11], name)
    return _JudgedMarks(committed, commit)


def _warn_marks_stand_in(saved, committed, commit: str, name: str) -> None:
    state = "missing" if saved.text is None else "empty"
    print(f"warning: {name} is {state}, but commit {commit}, the newest since the baseline to "
          f"hold it, has {len(committed.entries)} mark(s); verify judged against those and left "
          f"{name} as it is. Restore it with `git checkout {commit} -- {name}`, or drop the "
          f"marks of code that is gone with `{_self()} ratchet prune`", file=sys.stderr)


def _stamp_refusal(conflict, name: str, named: dict | None, pinned: bool = False) -> str:
    """The stamp refusal, with what it takes to clear it on this store.

    The stock remedy's `ratchet seed` reads the run verify would pick. A failed
    verify can pin that to a run an older crapkit measured, or one written
    before same-line positions, and seed then keeps the old stamp or refuses
    outright, so the remedy alone led back to this refusal (#75). `named` is
    the run `--baseline ID` named, the seed to name back; `pinned` adds that a
    failed verify holds the plain seed. Marks a newer crapkit wrote carry no
    seed remedy at all: an upgrade clears them, and a seed would restamp them
    backwards.
    """
    if named is not None:
        return conflict.refusal(name, _named_seed(named, conflict))
    pinned_line = _PINNED_SEED if pinned and not conflict.newer else ""
    return conflict.refusal(name) + pinned_line


def _named_seed(named: dict, conflict) -> str:
    """The seed that re-baselines the moved scopes from the run verify was handed.

    Seed stamps the metric of the run it reads, so a run whose stamp still
    differs from the running one in a moved scope needs a coverage run first,
    and that run is the one to name.
    """
    from ..ratchet import run_stamp, stamp_conflict

    run_id = named["id"]
    read = run_stamp
    behind = stamp_conflict(read(named["tool_versions"]), conflict.running, conflict.scopes)
    if not (behind and behind.refuses):
        return f"re-baseline from run {run_id} with {conflict.seeds(f' --baseline {run_id}')}"
    return (f"run {run_id} was measured under another metric too, so run `{_self()} coverage`, "
            f"then re-baseline from the run it writes with {conflict.seeds(' --baseline ID')}")


def _require_override_reason(reason: str | None) -> None:
    """Refuse an empty or blank --override before any lane runs.

    `--override ""` was falsy, so it ran as a plain verify and recorded the
    failure it was meant to grant; a blank one was refused only after the lanes,
    by the audit. The audit keeps its own check for the hook's grant.
    """
    if reason is not None and not reason.strip():
        raise ConfigError("an override requires a non-empty reason")


def _require_override_alert(reason: str | None, cfg) -> None:
    """Refuse an override no alert could carry, before any lane runs or any
    run is stored.

    The audit refused it too, but only after verify had run every lane and
    stored a run with no verdict, and after the hook had stored a run of its
    own; the pages promise the refusal comes before anything happens."""
    from ..override import _require_auditable_override

    if reason is not None:
        _require_auditable_override(reason, cfg.alert_command)


def _refuse_override(verdict, reason: str | None) -> None:
    """One stderr line when a reason was given and something disqualified it.

    stderr, because `--json` prints one object on stdout. Printed after the
    verdict's own lines, so a terminal reads the findings first and then why
    the override did not take. A passing run (an override that applied
    included), or a run with no reason, prints nothing: nothing was refused.
    """
    from ..verify import override_refusal

    refusal = override_refusal(verdict) if reason and not verdict.ok else None
    if refusal:
        print(refusal, file=sys.stderr)


def _apply_verify_override(store: SnapshotStore, run_id: int, root: Path, cfg, verdict, reason,
                            *, key_version: int | None = None, identity_rows=None,
                            ratchet_input=None):
    """Grant --override for what the finding kinds let it grant; a kind that
    refuses one grants nothing (`_refuse_override` says so once the verdict is
    printed)."""
    from ..override import record_override
    from ..ratchet import running_stamp
    from ..ratchetfile import RatchetFile
    from ..verify import grant, override_grants

    granted = override_grants(verdict) if reason else ()
    if not granted:
        return verdict
    saved = ratchet_input or RatchetFile.read(root / cfg.ratchet_file)
    record_override(store=store, run_id=run_id, root=root, ratchet_file=cfg.ratchet_file,
                    alert_command=cfg.alert_command, violations=list(granted),
                    reason=reason, key_version=key_version, identity_rows=identity_rows,
                    ratchet_input=saved, metric=running_stamp(cfg),
                    marked_scopes=marked_scopes(saved.entries, cfg))
    return grant(verdict)


def _prior_crap(store: SnapshotStore, commit: str, run_id: int) -> dict[tuple[str, str], float]:
    """What the same commit's last trusted run measured, by RATCHET KEY.

    Keyed the way the marks it will be compared against are keyed, twin ordinal
    included: a module's second `__post_init__` answers to `__post_init__#2`, and
    reading its score under the bare name asks about a different function. The
    fresh side of the same comparison is keyed by `verify.rows_by_key`, so the
    two agree by construction.

    Worst per key covers the one collision the ordinal leaves — two scopes
    claiming one path score one span twice — or the comparison is between two
    measurements of different things.
    """
    from ..keys import key_names, key_of

    prior_id = store.prior_scored_run(commit=commit, before=run_id)
    if prior_id is None:
        return {}
    rows = store.read_scored(prior_id)
    names = key_names(rows)
    worst: dict[tuple[str, str], float] = {}
    for row in rows:
        key = key_of(names, row)
        worst[key] = max(worst.get(key, 0.0), round(row.crap, 4))
    return worst


def _no_tighten_line(refusal) -> str:
    """One mark this run left alone, and the two numbers that decided it."""
    return (f"  NO TIGHTEN  {refusal.path}  {refusal.long_name}: measurement moved "
            f"{refusal.previous} -> {refusal.fresh} on the same commit; not tightening")


def _held_marks(store: SnapshotStore, cfg, commit: str, run_id: int, ratchet,
                scored) -> frozenset[tuple[str, str]]:
    """Marks a bouncing measurement may not pull down, named on stderr as it decides.

    stderr, not stdout: `--json` prints one object and nothing else, and this is
    a warning about the measurement rather than part of the verdict.
    """
    from ..ratchet import unstable_marks

    if not ratchet:
        return frozenset()  # no marks, nothing a tighten could move
    refusals = unstable_marks(ratchet, scored, _prior_crap(store, commit, run_id),
                              max_jump=cfg.tighten_max_jump)
    for refusal in refusals:
        print(_no_tighten_line(refusal), file=sys.stderr)
    return frozenset((r.path, r.long_name) for r in refusals)


def _write_marks_if_changed(saved, prior: list[RatchetEntry], updated: list[RatchetEntry], cfg,
                            scored, *, key_version: int | None = None) -> RatchetDelta | None:
    """Rewrite the marks file only when its text would change, and never create
    one to hold zero marks. Returns what the write did, or None when the file
    was left alone. The write signs the running per-scope stamp, so a
    single-number or unstamped file whose marks the guard passed converts
    here, and verify prints `restamped` when no mark moved.

    A clean checkout used to end every green verify with an untracked marks
    file holding a stamp, a header and no rows, and a repo with marks got a
    byte-identical rewrite whose mtime alone made it look touched. The tighten
    can only drop or lower marks, so a marks file that does not exist has
    nothing to write, and a text that matches the disk has nothing to say. An
    emptied file is left empty too: restamped into a header with no rows, it
    asked for a `git add` that committed the lost marks as a valid empty file.
    SCORED are the rows the tighten read, which name each re-keyed mark's
    carrier for the counts.
    """
    from ..keys import MarkIndex, carried_keys, rows_by_key
    from ..ratchet import ratchet_delta, running_stamp
    from ..ratchetfile import ReasonsFile, _lf, reasons_path

    if saved.blank:
        return None
    text = saved.measured(updated, running_stamp(cfg), marked_scopes(prior, cfg), keys=key_version)
    if _lf(text) == _lf(saved.text):
        return None
    sidecar = ReasonsFile.read(reasons_path(saved.path))
    reasons_text = sidecar.follow_text(
        prior, updated, carried_keys(rows_by_key(scored), MarkIndex(prior).keys()))
    saved.publish(text)
    sidecar.publish(reasons_text)
    return ratchet_delta(prior, updated, scored)


def _settle_verify(store: SnapshotStore, run_id: int, verdict,
                   saved, ratchet, scored, cfg, *, args,
                   commit: str, key_version: int | None = None) -> RatchetDelta | None:
    """Stamp the verdict; a clean pass (not an override) tightens the ratchet.
    Returns the tighten's counts, or None when the tighten wrote nothing.

    The verdict an override settled is checked against the README's exit
    table again first, so neither the stamp nor the tighten reads a verdict
    whose `ok` and exit disagree.

    `--no-tighten` is the blunt escape: the verdict still stands, the marks file
    is simply not rewritten.
    """
    from ..ratchet import update_ratchet
    from ..verify import dirty_counts

    check_verdict(verdict, _verify_exit_code(verdict), kept=UNSETTLED)
    changes = None
    if verdict.ok and not verdict.overridden and not args.no_tighten:
        hold = _held_marks(store, cfg, commit, run_id, ratchet, scored) | _unproved_carries(
            ratchet, scored, key_version)
        updated = update_ratchet(ratchet, scored, target=cfg.target,
                                 scope_targets=cfg.scope_targets, hold=hold)
        changes = _write_marks_if_changed(saved, ratchet, updated, cfg, scored, key_version=key_version)
    store.set_verdict_ok(run_id, verdict.ok, findings=sum(dirty_counts(verdict)))
    return changes


def _unproved_carries(ratchet, scored, key_version: int | None) -> frozenset[tuple[str, str]]:
    """The carried marks of a marks file whose key identity is unproved (key
    version 0): no row proves which function their key named, so the tighten
    holds them under their own keys and none is re-keyed."""
    from ..keys import MarkIndex, carried_keys, rows_by_key

    if key_version != 0:
        return frozenset()
    return frozenset(carried_keys(rows_by_key(scored), MarkIndex(ratchet).keys()))


def _release_claims(store: SnapshotStore, git, cfg, scored) -> None:
    """Verify is the only command that both rescores everything and knows where
    HEAD is, so it is the one that can tell a finished claim from a held one."""
    from ..worklist import closable_claims

    claims = store.open_claims()
    if not claims:
        return
    stale = {c["commit"] for c in claims if not git.is_ancestor(c["commit"])}
    store.close_claims(closable_claims(claims, scored, target=cfg.target,
                                       scope_targets=cfg.scope_targets, stale_commits=stale))


def _print_verify_findings(verdict) -> None:
    from ..verify import text_lines

    for line in text_lines(verdict):
        print(line)


def _print_finding_split(verdict) -> None:
    """A verdict measures the working tree, so a concurrent session's edits land
    in it. One line says how much of this one is not yours.

    "uncommitted edits and untracked files", not "uncommitted tracked edits":
    the dirty set is `status_names`, which unions `ls-files --others`, so a new
    failure in a test file git has never seen is counted here too.
    """
    from ..verify import dirty_counts

    committed, dirty = dirty_counts(verdict)
    if committed or dirty:
        print(f"  findings: {committed} committed / {dirty} dirty "
              "(uncommitted edits and untracked files)")


def _verify_exit_code(verdict) -> int:
    from ..verify import exit_code

    return exit_code(verdict)


def _warn_diff_cover_breach(verdict, maximum: int | None) -> None:
    if verdict.uncovered_violations:
        print(f"diff coverage: {len(verdict.uncovered_violations)} uncovered changed line(s) "
              f"over the ceiling {maximum}", file=sys.stderr)


def _test_files(root: Path, failures: set[str]) -> dict[str, str]:
    """Each failing test's file part as git spells the file, read off the disk
    here so the verdict stays a pure function of its inputs."""
    from ..repopath import Reported
    from ..verify import file_part

    reported = Reported(root)
    return {part: reported(part) for part in {file_part(f) for f in failures}}


class _RunsBehind:
    """Trusted runs older than the baseline and at or behind its commit, newest
    first: where a lane the baseline recorded no test results for is looked up.

    Read the first time a lane asks, so a baseline that recorded every lane
    costs no store read and no git call. A baseline file has no run behind it.
    """

    def __init__(self, store: SnapshotStore, git, baseline: dict):
        self._store, self._git, self._baseline = store, git, baseline
        self._older: list[dict] | None = None

    def __call__(self):
        commit = self._baseline["commit"]
        return (run for run in self._runs() if self._git.is_ancestor(run["commit"], commit))

    def _runs(self) -> list[dict]:
        if self._older is None:
            self._older = self._read()
        return self._older

    def _read(self) -> list[dict]:
        from ..store import trusted_runs

        if self._baseline["id"] is None:
            return []
        newest_first = reversed(trusted_runs(self._store))
        return [run for run in newest_first if run["id"] < self._baseline["id"]]


def _warn_baseline_gaps(found: lane_results.BaselineFailures, baseline: dict,
                        provenance: dict, new_failures) -> list[str]:
    """Say where a lane's baseline failures came from when the baseline held no
    list for it, and which lanes' new failures nothing recorded could judge.
    Returns those lanes.

    A failure the baseline cannot vouch for still counts as new, because a gate
    fails closed; the line is what keeps that from reading as this change's doing.
    """
    unjudged = lane_results.unjudged_lanes(found, provenance, new_failures)
    if _warn_baseline_file(baseline, provenance):
        return unjudged
    for name, run in found.borrowed.items():
        print(f"warning: lane {name!r}: baseline run {baseline['id']} "
              f"{_why_unread(baseline, name)}, so its failures are compared with run "
              f"{run['id']}'s", file=sys.stderr)
    for name in unjudged:
        print(_unjudged_line(name, baseline, provenance, new_failures), file=sys.stderr)
    return unjudged


def _why_unread(baseline: dict, name: str) -> str:
    """Why the baseline's own failure list for a lane was passed over."""
    if lane_results.distrusted_list(baseline, name):
        return (f"was written by crapkit {baseline['tool_versions']['crapkit']}, which kept a "
                "failure that passed its flake retry in its failure list")
    return "recorded no test results"


def _unjudged_line(name: str, baseline: dict, provenance: dict, new_failures) -> str:
    count = len(set(new_failures) & lane_results.recorded_failures(provenance, name))
    where = (f"the baseline file {baseline['file']} holds no record of" if baseline.get("file")
             else "no trusted run at or behind the baseline recorded")
    return (f"warning: lane {name!r}: {where} which of its tests failed, so its {count} new "
            f"failure{'' if count == 1 else 's'} may predate this change; a baseline measured "
            "with results_artifact declared tells them apart")


def _warn_baseline_file(baseline: dict, provenance: dict) -> bool:
    """A baseline file written before files carried test results: said once,
    when a lane this run recorded results the file cannot be compared with."""
    stale = bool(baseline.get("file")) and not baseline["lanes"] \
        and any(map(lane_results.lists_failures, provenance.values()))
    if stale:
        print(f"warning: the baseline file {baseline['file']} holds no test results, so every "
              "test failure counts as new and no suite size is compared; write it again with "
              f"`{_self()} verify --emit-baseline {baseline['file']}` to carry them",
              file=sys.stderr)
    return stale


def _refuse_unreadable_junits(lanes, provenance: dict) -> None:
    """Refuse a verdict over a declared junit this run reused and could not read.

    A lane that runs refuses that report and exits 5. Under `--reuse-artifacts`
    the lane only warns, which suits `coverage`, since scoring off a salvaged
    coverage file is its job. verify then passed with no test checked, stored
    the run as a passing verify, and made it the next baseline. So it exits 5
    here, before anything is stored, as a real run does. A lane that declares
    no junit had nothing to read and still passes, under `lanes_without_results`.
    """
    unreadable = _unreadable_junits(lanes, provenance)
    if unreadable:
        raise ToolError("; ".join(_unreadable_junit_line(lane) for lane in unreadable))


def _unreadable_junits(lanes, provenance: dict) -> list:
    """The lanes, in declaration order, that declare a `results_artifact` and
    recorded no failure list: this run reused a junit it could not read. A lane
    that ran refuses that report itself, and a lane that declares none has no
    report to read, so neither is named here."""
    unrecorded = set(lane_results.without_results(provenance))
    return [lane for lane in lanes if lane.results_artifact and lane.name in unrecorded]


def _unreadable_junit_line(lane) -> str:
    return (f"lane {lane.name!r} declares results_artifact {lane.results_artifact}, which "
            "this verify reused and could not read, so no test in it was checked for a new "
            "failure; run verify without --reuse-artifacts so the lane writes it again")


def _warn_unseen_failures(lanes, provenance: dict) -> None:
    """A lane with no results_artifact that exited nonzero: its exit code is
    recorded, not enforced, and it is the only sign a test failed."""
    for lane in lanes:
        code = provenance.get(lane.name, {}).get("exit_code")
        if code and not lane.results_artifact:
            print(f"warning: lane {lane.name!r} exited {code} and declares no results_artifact, "
                  "so verify cannot see which of its tests failed; declare results_artifact "
                  "(the lane's junit report) to check them", file=sys.stderr)


def _stored_lanes(provenance: dict, retried: tuple[str, ...]) -> dict:
    """Lane provenance as a verify run stores it: `failures` stays the lane's
    own report, and the ones that passed their flake retry are named again."""
    return {name: _with_retried(prov, retried) for name, prov in provenance.items()}


def _with_retried(prov: dict, retried: tuple[str, ...]) -> dict:
    passed = [f for f in sorted(lane_results.read_results(prov).failures or ()) if f in retried]
    return {**prov, "retried_passes": passed} if passed else prov


def _verify_attribution(verdict) -> dict:
    from ..verify import dirty_counts

    committed, dirty = dirty_counts(verdict)
    return {"committed_findings": committed, "dirty_findings": dirty,
            "dirty_failures": list(verdict.dirty_failures)}


def _verify_result(verdict, run_id: int | None, baseline: dict, commit: str, ranges,
                   uncovered: list, diff_uncovered_max: int | None,
                   unmarked_over_target: int, dirty: frozenset[str] | set[str] = frozenset()) -> dict:
    """`diff_uncovered_max` travels with the count it judges: a reader of exit 9
    (the Action's comment) can say which ceiling the lines went over.
    `unmarked_over_target` is the standing debt no mark covers (see
    `_warn_standing_debt`); it fires no exit code and is the one number that
    says how much of the tree the ratchet is not holding.

    `findings` lists every finding once, each kind's row giving its common
    fields, and `counts` the numbers beside them; no kind has a key of its
    own. `dirty` flags the uncovered lines in files with uncommitted edits."""
    from ..verify import finding_items

    return {
        "ok": verdict.ok,
        "run_id": run_id,
        "baseline_run": baseline["id"],
        "baseline_commit": baseline["commit"],
        "commit": commit,
        "changed_files": len(ranges),
        "changed_paths": sorted(ranges),
        "findings": finding_items(verdict, uncovered, dirty),
        "counts": {"diff_uncovered_count": len(uncovered), "diff_uncovered_max": diff_uncovered_max},
        "forgiven_failures": list(verdict.forgiven_failures),
        "retried_passes": list(verdict.retried_passes),
        "unmarked_over_target": unmarked_over_target,
        **_verify_attribution(verdict),
    }


def _warn_standing_debt(unmarked: list) -> None:
    """One stderr line for the over-ceiling functions no mark covers.

    The gate never looks at an untouched function and the ratchet check compares
    marks only, so a rise on these (coverage loss included) reaches no finding;
    docs/ratchet.md says "seed once, early" for exactly this, and a header-only
    marks file cannot say whether seed ever ran. stderr, because
    `--json` prints one object on stdout. Silent at zero, which is the state
    of a repo with no debt and of one seeded in full.
    """
    if not unmarked:
        return
    named = first_few([f"{row.path} {row.long_name}" for row in unmarked])
    print(f"warning: {len(unmarked)} function(s) over the ceiling carry no ratchet mark "
          f"({named}), so a rise on them (coverage loss included) passes unseen; record them "
          f"with `{_self()} ratchet seed`", file=sys.stderr)


def _untracked_in_scope(root: Path, cfg) -> list[str]:
    """Source files a scope would score if git tracked them.

    verify's diff and its corpus hold git-tracked files only, so a new file
    nobody added was judged as nothing and read as `(0 changed files)`. Asked
    before any lane runs, like the dirty set: a file a lane writes is the
    lane's output, not somebody's unjudged work.

    Each name is asked which scope takes it, not scanned: the scan refuses a
    claimed name that is not UTF-8, and verify judges no untracked file, so
    such a name is named here in its `\\xNN` spelling like any other."""
    from ..gitio import untracked_files
    from ..gitpaths import shown
    from ..universe import claiming_scope

    return sorted(shown(path) for path in untracked_files(root) if claiming_scope(path, cfg))


def _warn_untracked_in_scope(untracked: list[str]) -> None:
    """stderr, because `--json` prints one object on stdout; the paths are in
    it as `untracked_in_scope`."""
    if untracked:
        print(f"warning: {len(untracked)} untracked file(s) in a scope were not judged "
              f"({first_few(untracked)}): verify scores git-tracked files only; `git add` "
              "them to have them judged", file=sys.stderr)


def _warn_diff_uncovered(uncovered: list) -> None:
    from ..verify import lines_of

    if not uncovered:
        return
    print(f"warning: {len(uncovered)} changed line(s) have no coverage", file=sys.stderr)
    for line in lines_of("diff_uncovered", uncovered[:20]):
        print(line, file=sys.stderr)


def _receipt(tool_versions: dict, saved, judged: _JudgedMarks,
             changes: RatchetDelta | None) -> dict:
    """What produced the verdict and what the run did to the marks file: the
    tool versions, the marks file on the tree as read (hashed before any
    tighten, so the receipt names the input; null when the tree has none), the
    marks verify judged against (`ratchet_source` "tree", or "committed" with
    the commit that held them and their digest), and the tighten's counts, null
    when this run's tighten wrote nothing (a failed run, --no-tighten, nothing
    to move). An override's grant is its own write and is an `overridden`
    findings item, not counted here. The run's store-only stamp keys stay out:
    the payload prints the three versions it declares."""
    printed = {key: tool_versions[key] for key in ("analysis_version", "crapkit", "lizard")}
    return {"tool_versions": printed, "ratchet_sha256": saved.sha256,
            "ratchet_source": "committed" if judged.commit else "tree",
            "ratchet_source_commit": judged.commit,
            "ratchet_source_sha256": judged.marks.sha256,
            "ratchet_changes": None if changes is None else changes._asdict()}


def _marks_moved(changes: dict) -> str:
    """`6 dropped, 1 tightened`, with `, 1 re-keyed` only when a mark moved to
    the key of the function that carries it, or `restamped` for the one
    rewrite that moves no mark: a file written before stamping gains its
    stamp line."""
    rekeyed = f", {changes['rekeyed']} re-keyed" if changes["rekeyed"] else ""
    if changes["dropped"] or changes["tightened"] or rekeyed:
        return f"{changes['dropped']} dropped, {changes['tightened']} tightened{rekeyed}"
    return "restamped"


def _ratchet_suffix(changes: dict | None, overridden: list, ratchet_file: str) -> str:
    """The OK line's tail when the run wrote the marks file, by a tighten or by
    an override's grant. The `git add` is the point: a dirty marks file after
    a green run was a surprise before."""
    if overridden:
        plural = "" if len(overridden) == 1 else "s"
        return f" ratchet: {len(overridden)} mark{plural} granted -> git add {ratchet_file}"
    if changes is None:
        return ""
    return f" ratchet: {_marks_moved(changes)} -> git add {ratchet_file}"


def _counted(ids, noun: str, verb: str) -> str:
    """` (2 unchanged failures forgiven, first a::b)`, or nothing for no ids."""
    if not ids:
        return ""
    plural = "" if len(ids) == 1 else "s"
    return f" ({len(ids)} {noun}{plural} {verb}, first {ids[0]})"


def _forgiven_suffix(out: dict) -> str:
    """Failures this verdict forgives because the baseline carries them too.

    A regression verdict is about change, so an unchanged failure is not a
    regression. Saying nothing about it made `verify OK` read as a clean suite
    beside three failing tests, and the release guard downstream, which does not
    forgive them, then refused evidence the operator had just watched pass."""
    return _counted(out.get("forgiven_failures") or (), "unchanged failure", "forgiven")


def _retried_suffix(out: dict) -> str:
    """New failures that passed their flake retry, in words of their own.

    The baseline never failed them, so calling them unchanged was wrong. The
    stored run still records the failed first attempt, and the release guard
    refuses a lane that failed any test, so the OK line has to say one did."""
    return _counted(out.get("retried_passes") or (), "new failure", "passed on rerun")


def _report_verify(as_json: bool, out: dict, verdict, ratchet_file: str,
                   sources: frozenset[str] = frozenset()) -> None:
    from ..verify import lines_of

    # The carried line goes to stderr in both modes: --json stdout stays one object.
    for line in lines_of("carried", verdict.carried):
        print(line, file=sys.stderr)
    if as_json:
        _print_json(out)
        return
    state = "OK" if verdict.ok else "FAILED"
    print(f"verify {state} @ {out['commit'][:11]} vs baseline {out['baseline_commit'][:11]} "
          f"({out['changed_files']} changed files)"
          f"{_forgiven_suffix(out)}{_retried_suffix(out)}"
          f"{_ratchet_suffix(out['ratchet_changes'], verdict.overridden, ratchet_file)}")
    _print_changed_paths(out["changed_paths"], sources)
    _print_verify_findings(verdict)
    _print_finding_split(verdict)


def _print_changed_paths(paths: list[str], sources: frozenset[str] = frozenset()) -> None:
    """The files behind the count, on their own line so the verdict line keeps
    its shape. Nothing for an empty diff.

    The scored source files come first: they are what the verdict judged, and
    by name an adoption commit's .gitignore, marks file and crapkit.toml sorted
    ahead of its one source file and pushed it behind `and 1 more`."""
    if paths:
        print(f"  changed files: {first_few(sorted(paths, key=lambda p: (p not in sources, p)))}")


def _refuse_lane_less_verify(cfg) -> None:
    """Refuse a verdict on a scope nothing measures and no key excuses.

    Stricter than `coverage`, on purpose. `coverage` scores such a scope and
    flags every row `no-lane`, because scoring is its whole job; `verify` calls
    coverage half the verdict, so an unmeasured scope leaves it with half an
    answer and it says so instead. The test that a cc-only repo passes is that
    `lane_less_scopes` is empty, not that lanes exist: such a repo has none and
    never will, and its verdict is the gate and the ratchet, neither of which
    needs a coverage number.
    """
    if cfg.lane_less_scopes:
        raise ConfigError(f"verify needs a [[lane]] for scope(s) {', '.join(cfg.lane_less_scopes)}"
                          " - coverage is half the verdict; a scope no coverage parser can read "
                          "declares coverage_optional = true instead")


def _claimed_names(root: Path, cfg, dirty: set[str], git=None) -> tuple:
    """The gate's unreadable-name findings: each tracked file a scope takes
    whose name git gives in bytes that are not UTF-8, handed to the gate whole
    with its `dirty` flag. The gate refuses such a name before it judges
    anything, so verify stops on them before any lane runs (`_stopped`).
    The tracked files come from `git`, the command's GitFacts, which the
    inventory reads them from again."""
    from ..gate import WHOLE, ChangedFile, UnreadableName, judge
    from ..gitio import GitFacts
    from ..keys import MarkIndex
    from ..universe import claimed_unreadable

    claimed = claimed_unreadable(list((git or GitFacts(root)).tracked_files()), cfg)
    if not claimed:
        return ()
    return judge([ChangedFile(path, WHOLE, UnreadableName(path, scope, path in dirty))
                  for path, scope in claimed], cfg.ceiling_of, lambda: MarkIndex(())).unreadable_name


class _Stop(NamedTuple):
    """What verify knows when it stops on a claimed name: the baseline, HEAD,
    the marks it read and the untracked files a scope would take."""
    baseline: dict
    commit: str
    saved: RatchetFile
    judged: _JudgedMarks
    untracked: list[str]


def _stopped(args, root: Path, cfg, names: tuple, stop: _Stop) -> int:
    """The verdict on a tree holding a claimed name, exit 3, with no lane run
    and no run stored. stderr gets the scan's own sentence, naming the first
    name and counting the rest, as 0.8.1's refusal printed it; --json prints a
    verify payload whose findings hold one unreadable_name item per name,
    --sarif and --github one result each, and an --override says why it
    grants nothing."""
    from ..verify import Verdict, settle_verdict, text_lines

    verdict = settle_verdict(Verdict.passing()._replace(claimed_names=tuple(names)))
    for line in text_lines(verdict, "stderr"):
        print(line, file=sys.stderr)
    _emit_verify_findings(root, args, verdict, [])
    if args.json:
        _print_json(_stop_payload(verdict, cfg, stop))
    _refuse_override(verdict, args.override)
    return _verify_exit_code(verdict)


def _stop_payload(verdict, cfg, stop: _Stop) -> dict:
    """Every key a verify payload prints, each the value verify knew at the
    stop: no diff was read and nothing was measured, so run_id is null and the
    lists and counts a run fills are empty; each name is an unreadable_name
    item in `findings`."""
    return {**_verify_result(verdict, None, stop.baseline, stop.commit, {}, [], cfg.diff_uncovered_max, 0),
            **_receipt(_tool_versions(), stop.saved, stop.judged, None),
            "lanes": {}, "lanes_without_results": [], "lanes_without_baseline_results": [],
            "unreadable_names": [], "untracked_in_scope": stop.untracked}


def _tool_versions() -> dict:
    """The versions a run of this crapkit records, read without measuring."""
    from .. import __version__
    from ..analyze import ANALYSIS_VERSION

    lizard, *_ = _analysis_tools()
    return {"crapkit": __version__, "lizard": lizard.version, "analysis_version": str(ANALYSIS_VERSION)}


_COV_CONFIG_NAMES = frozenset({"pyproject.toml", ".coveragerc", "setup.cfg", "tox.ini"})


def _is_watched_config(path: str, lane_dirs: frozenset[str], match_exclude) -> bool:
    """True for root crapkit.toml or a coverage config at root, in a lane cwd,
    or outside `[exclude] globs` (so fixture configs under excluded tests/ stay quiet)."""
    if path == "crapkit.toml":
        return True
    name = path.rsplit("/", 1)[-1]
    if name not in _COV_CONFIG_NAMES:
        return False
    folder = path.rsplit("/", 1)[0] if "/" in path else ""
    return not folder or folder in lane_dirs or match_exclude(path) is None


def _tree_bytes(root: Path, rel: str) -> bytes | None:
    target = root / rel
    return target.read_bytes() if target.is_file() else None


def _config_sides(root: Path, basis: str, cfg, touched: set[str]
                  ) -> dict[str, tuple[bytes | None, bytes | None]]:
    """(basis bytes, tree bytes) for each watched config file in `touched`."""
    from ..gitio import blob_at
    from ..universe import exclude_matcher

    lane_dirs = frozenset(lane.cwd.rstrip("/") for lane in cfg.visible_lanes if lane.cwd)
    match_exclude = exclude_matcher(cfg.exclude_globs)
    paths = sorted(path for path in touched if _is_watched_config(path, lane_dirs, match_exclude))
    return {path: (blob_at(root, basis, path), _tree_bytes(root, path)) for path in paths}


def _added_suppressions(patch: str, cfg, dirty: set[str],
                        root: Path | None = None, basis: str | None = None,
                        changed: tuple[str, ...] = ()) -> tuple:
    """The coverage-suppression comments and coverage-setting edits the change makes."""
    from ..diffparse import added_lines
    from ..universe import claiming_scope
    from ..verify import added_suppressions

    added = added_lines(patch)
    claimed = {path for path in added if claiming_scope(path, cfg) is not None}
    configs = _config_sides(root, basis, cfg, set(changed) | dirty) if root and basis else {}
    return tuple(added_suppressions(added, claimed, dirty, configs, root=root))


def _read_reasons(root: Path, ratchet_file: str, commit: str | None) -> dict[tuple[str, str], str]:
    """`(path, key_name) -> reason` from `crapkit-reasons.tsv` beside `ratchet_file`,
    falling back to `commit`'s blob when verifying against a committed stand-in."""
    from ..errors import GitError
    from ..gitio import blob_at
    from ..ratchetfile import REASONS_FILE, ReasonsFile, reasons_path

    path = reasons_path(root / ratchet_file)
    sidecar = ReasonsFile.read(path)
    if not sidecar.blank or commit is None:
        return sidecar.reasons_map()
    rel = Path(ratchet_file).with_name(REASONS_FILE).as_posix()
    try:
        blob = blob_at(root, commit, rel)
    except GitError:
        return {}
    return {} if blob is None else ReasonsFile.committed(path, blob).reasons_map()


def _read_added_marks(root: Path, base_commit: str, ratchet_file: str, judged: _JudgedMarks,
                      judged_dict: dict, dirty: set[str]) -> tuple:
    """Compute the marks added since `base_commit` against `judged_dict`."""
    from ..marks_history import MarksRevision, baseline_history, held_functions, revision_moves
    from ..verify import added_marks

    base_marks, head_marks, moved = baseline_history(root, base_commit, ratchet_file)
    if judged.commit is None:
        moved = [*moved, *revision_moves(MarksRevision("", 0, judged_dict, head_marks))]
    candidates = added_marks(base_marks, judged_dict, moved, ())
    if not candidates:
        return ()
    held = held_functions(root, base_commit, {item.path for item in candidates})
    reasons = _read_reasons(root, ratchet_file, judged.commit)
    return tuple(added_marks(base_marks, judged_dict, moved, held, dirty=dirty, reasons=reasons))


def _added_marks(root: Path, base_commit: str, ratchet_file: str, judged: _JudgedMarks,
                 dirty: set[str]) -> tuple:
    """Marks the branch added since `base_commit`, against `judged.marks` (the
    committed stand-in included). A failed git read prints one stderr line
    naming the commit and gitio's shallow fix and lists none (report-only)."""
    from ..errors import GitError
    from ..gitio import shallow_fix
    from ..ratchet_report import crap_by_key

    judged_dict = crap_by_key(judged.marks.entries)
    if not judged_dict:
        return ()
    try:
        return _read_added_marks(root, base_commit, ratchet_file, judged, judged_dict, dirty)
    except GitError as exc:
        fix = shallow_fix(root)
        tail = "" if fix in str(exc) else fix
        print(f"warning: cannot read marks added since {base_commit[:11]}: {exc}{tail}",
              file=sys.stderr)
        return ()


def _lane_verdicts(freshness,
                   newly_skipped: dict[str, list[list[str]] | None] | None = None) -> dict:
    """verify --json's `lanes`: each visible lane the run ran or reused, by
    name, to its line verdict and any newly skipped tests."""
    skips = newly_skipped or {}
    return {name: {**line.fields(), "newly_skipped": skips.get(name)}
            for name, line in freshness.items()}


def _refuse_failed_lanes(run) -> None:
    if run.lane_errors:
        raise ToolError(f"verify cannot conclude with failed lanes: {'; '.join(run.lane_errors)}")


def cmd_verify(args: argparse.Namespace) -> int:
    from .. import record_fields
    from ..diffparse import worktree_ranges
    from ..gitio import GitFacts, diff_since
    from ..uncovered import missing_by_path
    from ..verify import diff_uncovered, evaluate, unmarked_over_ceiling, with_diff_coverage
    from ..ratchetfile import RatchetFile
    from ._shared import _check_ratchet_identity

    _require_override_reason(args.override)
    root = _command_root(args.repo)
    cfg = _load_repo_config(root)
    _require_override_alert(args.override, cfg)
    _refuse_lane_less_verify(cfg)
    refuse_lint(root, cfg.visible_lanes)
    _refuse_unwritable_outputs(root, {"--sarif": args.sarif, "--emit-baseline": args.emit_baseline})
    record_fields.registered()
    store = _verify_store(root, args.baseline_tsv)
    saved = RatchetFile.read(root / cfg.ratchet_file)
    # One context for the whole command: the ancestry checks, the lane runner and
    # this attribution all used to spawn their own git. Asking here also FIXES the
    # dirty set before any lane command runs, so a lane writing into a tracked file
    # cannot enlarge the set this verdict blames on somebody else.
    git = GitFacts(root)
    dirty = set(git.status_names())
    untracked = _untracked_in_scope(root, cfg)
    baseline, basis = _verify_basis(root, store, args, git)
    judged = _judged_marks(root, saved, baseline, cfg.ratchet_file)
    _guard_ratchet_stamp(judged.marks, cfg, *_seed_hint(store, args, baseline, git))
    baseline_rows = _baseline_rows(store, baseline)
    _emit_baseline(root, baseline, baseline_rows, args.emit_baseline,
                   _baseline_fields(store, baseline) if args.emit_baseline else None)
    claimed = _claimed_names(root, cfg, dirty, git)
    if claimed:
        return _stopped(args, root, cfg, claimed, _Stop(baseline, git.head_commit(), saved, judged, untracked))

    # Corpus and cache_hits are coverage's report line, not verdict inputs.
    # verify runs the visible lanes only: a held-out lane never gates it.
    lanes = list(cfg.visible_lanes)
    run = _scored_run(root, cfg, lanes, reuse_artifacts=args.reuse_artifacts,
                      reuse_unchanged=args.reuse_unchanged, git=git)
    commit, scored, provenance = run.commit, run.scored, run.provenance
    tool_versions, fresh_failures = run.tool_versions, run.test_failures
    _refuse_failed_lanes(run)
    _refuse_unreadable_junits(lanes, provenance)

    patch = diff_since(root, basis)
    ranges = worktree_ranges(patch, root)
    _warn_untracked_in_scope(untracked)
    ratchet = judged.marks.entries
    key_version = _check_ratchet_identity(judged.marks.text or "", root, cfg.ratchet_file,
                                          scored, store, entries=ratchet)
    allow_carry = key_version != 0

    from .scoring import _unmeasured_scopes

    behind = _RunsBehind(store, git, baseline)
    found = lane_results.baseline_failures(baseline, provenance, behind)
    verdict = evaluate(fresh=scored, changed_ranges=ranges, ratchet=ratchet,
                       baseline_failures=set(found.carried), fresh_failures=fresh_failures,
                       target=cfg.target, scope_targets=cfg.scope_targets, dirty_paths=dirty,
                       test_files=_test_files(root, fresh_failures), unread=run.corpus.unread,
                       allow_carry=allow_carry,
                       baseline_rows=baseline_rows,
                       lane_drops=_lane_drops(cfg.visible_lanes, baseline, provenance),
                       ccn_max=cfg.ccn_max_of, coverage_min=cfg.coverage_min_of,
                       unmeasured_scopes=_unmeasured_scopes(cfg, provenance))
    verdict = verdict._replace(
        suppressions=_added_suppressions(
            patch, cfg, dirty, root=root, basis=basis, changed=git.diff_names_since(basis)),
        added_marks=_added_marks(root, baseline["commit"], cfg.ratchet_file, judged, dirty))
    verdict = _damped(store, cfg, verdict, (commit, baseline["commit"]))
    verdict = _maybe_flake_retry(root, cfg, provenance, verdict)
    unjudged = _warn_baseline_gaps(found, baseline, provenance, verdict.new_failures)
    newly_skipped = _warn_suite_shrink(baseline, provenance, behind)
    _warn_unseen_failures(lanes, provenance)
    # diff_uncovered walks the changed ranges, so an empty diff is [] whatever
    # the artifacts say — and reading every lane's artifact to spell that [] is
    # the whole cost of the post-commit verify on an unchanged tree.
    uncovered = diff_uncovered(ranges, missing_by_path(root, cfg, folded=run.dead_lines),
                               scored) if ranges else []
    _warn_diff_uncovered(uncovered)
    unmarked = unmarked_over_ceiling(scored, ratchet, cfg.target, cfg.scope_targets,
                                     allow_carry=allow_carry)
    _warn_standing_debt(unmarked)
    verdict = with_diff_coverage(verdict, uncovered, cfg.diff_uncovered_max, dirty)
    _warn_diff_cover_breach(verdict, cfg.diff_uncovered_max)
    # Every row and the verdict meet their documented bounds, or nothing is written.
    check_rows(scored, cfg.ceiling_of)
    check_verdict(verdict, _verify_exit_code(verdict), kept=STORED)
    run_id = store.write_run(commit=commit, tool_versions=tool_versions, rows=scored,
                             lanes=_stored_lanes(provenance, verdict.retried_passes), kind="verify",
                             sources=run.sources,
                             dirty=_measured_uncommitted(root, commit, run.sources))
    _store_record_fields(root, store, run_id, scored)
    verdict = _apply_verify_override(store, run_id, root, cfg, verdict, args.override,
                                     key_version=key_version, identity_rows=scored,
                                     ratchet_input=saved)
    changes = _settle_verify(store, run_id, verdict, saved, ratchet, scored,
                             cfg, args=args, commit=commit, key_version=key_version)
    _release_claims(store, git, cfg, scored)
    _emit_verify_findings(root, args, verdict, uncovered)

    _report_verify(args.json,
                   {**_verify_result(verdict, run_id, baseline, commit, ranges,
                                     uncovered, cfg.diff_uncovered_max, len(unmarked), dirty),
                    **_receipt(tool_versions, saved, judged, changes),
                    "lanes": _lane_verdicts(run.freshness, newly_skipped),
                    "lanes_without_results": lane_results.without_results(provenance),
                    "lanes_without_baseline_results": unjudged,
                    "unreadable_names": _unreadable_json(run.corpus.unreadable),
                    "untracked_in_scope": untracked},
                   verdict, cfg.ratchet_file, frozenset(r.path for r in scored))
    _refuse_override(verdict, args.override)
    return _verify_exit_code(verdict)


def _flake_retry(root: Path, cfg, provenance: dict, new_failures: set) -> set:
    """Rerun just the newly-failed ids in lanes that declare retest_command.
    An id leaves the survivors only when every lane that failed it reran it
    and the rerun passed: a lane without retest_command keeps its failures,
    whatever another lane's rerun said about the same id. Only the visible
    lanes ran, so only they rerun."""
    passed, kept = set(), set()
    for lane in cfg.visible_lanes:
        lane_new = lane_results.recorded_failures(provenance, lane.name) & new_failures
        cleared = _rerun_passes(root, lane, lane_new)
        passed |= cleared
        kept |= lane_new - cleared
    return new_failures - (passed - kept)


def _rerun_passes(root: Path, lane, tests: set) -> set:
    """The ids this lane's rerun passed; none when it failed nothing new or
    declares no retest_command."""
    from ..lanes import retest_lane

    if not tests or not lane.retest_command:
        return set()
    return retest_lane(root, lane, tests)


def _maybe_flake_retry(root: Path, cfg, provenance: dict, verdict):
    from ..verify import settle_flake_retry

    if not verdict.new_failures:
        return verdict
    survivors = _flake_retry(root, cfg, provenance, set(verdict.new_failures))
    if len(survivors) == len(verdict.new_failures):
        return verdict
    print(f"flake retry: {len(verdict.new_failures) - len(survivors)} of "
          f"{len(verdict.new_failures)} new failures passed on rerun", file=sys.stderr)
    return settle_flake_retry(verdict, survivors)


_SKIP_DELTA_SHOW = 10


def _warn_suite_shrink(baseline: dict, provenance: dict,
                       behind=tuple) -> dict[str, list[list[str]] | None]:
    """Suite decay passes a pass/fail check silently; say it out loud.
    Returns {lane: newly_skipped} for verify --json's `lanes` entries."""
    newly_by_lane: dict[str, list[list[str]] | None] = {}
    for name, prov in provenance.items():
        source = lane_results.counted_record(baseline, behind, name)
        lines, newly = _suite_size_report(name, source, baseline, prov)
        newly_by_lane[name] = newly
        for line in lines:
            print(line, file=sys.stderr)
    return newly_by_lane


def _suite_size_report(name: str, source: dict | None, baseline: dict,
                       prov: dict) -> tuple[list[str], list[list[str]] | None]:
    """Suite-size stderr lines (prefixed) and newly_skipped for verify --json."""
    if source is None:
        return [], None
    then, now = lane_results.results_of(source, name), lane_results.read_results(prov)
    noun, note = _count_source(source, baseline)
    if now.tests is None:
        return [f"warning: lane {name!r} wrote no test counts this run (no results_artifact "
                f"was parsed), so {noun}'s {then.tests} tests cannot be compared{note}"], None
    newly = _newly_skipped_for(then, now)
    fewer = _fewer_tests_line(name, then.tests, now.tests)
    lines = [f"warning: {fewer} than {noun}{note}"] if fewer else []
    lines.extend(_more_skips_lines(name, then, now, noun, note, newly))
    return lines, newly


def _count_source(source: dict, baseline: dict) -> tuple[str, str]:
    """What a suite-size line compares with: the baseline, or the older run
    that counted the lane when the baseline did not."""
    if source is baseline:
        return "the baseline", ""
    return (f"run {source['id']}",
            f" (baseline run {baseline['id']} recorded no test count for it)")


def _fewer_tests_line(name: str, base_n: int, fresh_n: int) -> str | None:
    if fresh_n < base_n:
        return f"lane {name!r} runs {base_n - fresh_n} fewer tests"
    return None


def _skips_rose(base_n: int | None, fresh_n: int | None) -> bool:
    return base_n is not None and fresh_n is not None and fresh_n > base_n


def _more_skips_line(name: str, base_n: int | None, fresh_n: int | None) -> str | None:
    if _skips_rose(base_n, fresh_n):
        return f"lane {name!r} skips {fresh_n - base_n} more tests"  # type: ignore[operator]
    return None


def _baseline_skip_ids(then: lane_results.LaneResults) -> frozenset[str] | None:
    if then.skipped_ids is not None:
        return frozenset(cid for cid, _ in then.skipped_ids)
    return frozenset() if then.skipped == 0 else None


def _diff_skips(base_ids: frozenset[str],
                fresh: tuple[tuple[str, str], ...]) -> list[list[str]] | None:
    found = [[cid, msg] for cid, msg in fresh if cid not in base_ids]
    return found or None


def _newly_skipped_for(then: lane_results.LaneResults,
                       now: lane_results.LaneResults) -> list[list[str]] | None:
    """Newly skipped [id, message] pairs in id order when skips rose and both
    sides name their skips (or the baseline skipped 0); None otherwise."""
    if not _skips_rose(then.skipped, now.skipped) or now.skipped_ids is None:
        return None
    base_ids = _baseline_skip_ids(then)
    return None if base_ids is None else _diff_skips(base_ids, now.skipped_ids)


def _skip_suffix(newly: list[list[str]]) -> str:
    if len(newly) > _SKIP_DELTA_SHOW:
        return f"; newly skipped (first {_SKIP_DELTA_SHOW}):"
    return "; newly skipped:"


def _skip_detail_lines(newly: list[list[str]]) -> list[str]:
    lines = [f"  {cid}: {msg}" if msg else f"  {cid}" for cid, msg in newly[:_SKIP_DELTA_SHOW]]
    if len(newly) > _SKIP_DELTA_SHOW:
        lines.append(f"  and {len(newly) - _SKIP_DELTA_SHOW} more")
    return lines


def _more_skips_lines(name: str, then: lane_results.LaneResults, now: lane_results.LaneResults,
                      noun: str, note: str, newly: list[list[str]] | None) -> list[str]:
    head = _more_skips_line(name, then.skipped, now.skipped)
    if head is None:
        return []
    base = f"warning: {head} than {noun}{note}"
    if newly:
        return [base + _skip_suffix(newly), *_skip_detail_lines(newly)]
    if now.skipped_ids is not None and _baseline_skip_ids(then) is None:
        return [f"{base}; the baseline holds no names"]
    return [base]


def cmd_test_scoped(args: argparse.Namespace) -> int:
    import os
    from ..procs import own_processes, prepare_batches, run_owned

    root = _command_root(args.repo)
    cfg = _load_repo_config(root)
    templates = dict(cfg.scoped_tests)
    cwd = _stand(args.repo)
    by_scope = route_to_templates((_repo_relative(raw, root, cwd) for raw in args.files),
                                  cfg.scope_paths, templates, "scoped_tests")

    with own_processes(()) as owner:
        for scope, files in sorted(by_scope.items()):
            # Windows splits a long list under cmd.exe's line; the first batch that fails ends the run.
            for batch in prepare_batches(templates[scope], "files", files, cwd=root, env=os.environ):
                proc = run_owned(batch.command, cwd=root, env={**os.environ, **batch.environment}, owner=owner)
                if proc.returncode != 0:
                    print(f"crapkit: scoped tests for {scope!r} failed (runner exit {proc.returncode})",
                          file=sys.stderr)
                    return 1  # the runner's own code would collide with crapkit's 3/5/6/7/8
    return 0


def _note_stale_staged(root: Path, flagged_paths: set, shown: str = "") -> None:
    """A developer who fixed the file but forgot `git add` gets told exactly that.

    The difference is git's to decide, through its own filters: a byte compare
    of the blob against the file called every CRLF checkout stale and sent the
    reader hunting for a staging problem that did not exist.
    """
    from ..gitio import unstaged_paths

    for path in sorted(flagged_paths & unstaged_paths(root)):
        print(f"  note: {shown}{path} differs from the working tree - the STAGED blob is "
              "what commits; re-stage with `git add` if you already fixed it.")


def _clearing_spellings() -> str:
    """How to clear CRAPKIT_OVERRIDE_REASON in the shell the operator is in.

    `unset` is a POSIX builtin, and the receipt prescribed it everywhere. On
    Windows the command errors, the variable stays set, and the next commit is
    granted a full override for a brand new violating function without anyone
    typing a reason. Windows gets all three spellings because `SHELL_IS_CMD`
    knows the platform and not the shell the operator typed into, and the hook
    cannot tell either: git for Windows sets MSYSTEM and SHELL for it whether
    PowerShell or Git Bash started the commit.
    """
    if config.SHELL_IS_CMD:
        return ("`unset CRAPKIT_OVERRIDE_REASON` in Git Bash, "
                "`$env:CRAPKIT_OVERRIDE_REASON = $null` in PowerShell, "
                "`set CRAPKIT_OVERRIDE_REASON=` in cmd.exe")
    return "`unset CRAPKIT_OVERRIDE_REASON`"


def _print_clear_the_reason() -> None:
    """The second half is not decoration: a variable a CI job or a launcher
    exported is still set for the next commit however this shell clears it, and
    that is the case where the grant repeats invisibly."""
    print(f"crapkit: clear CRAPKIT_OVERRIDE_REASON now ({_clearing_spellings()}) - "
          "while set it grants again on every commit.")
    print("crapkit: a CI job or a launcher that exported it is not cleared by any command "
          "here - clear it where it was set.")


def _grant_env_override(root: Path, cfg, violations, reason: str, records=()) -> None:
    """The audited hook override: alert line, ratchet debt (staged into the
    pending commit), and a snapshot record — all three or nothing. A function
    the marks file already holds keeps its mark's value: a mark only falls.
    A store that cannot take the audit stops the grant before the alert."""
    from contextlib import suppress

    from ..gitio import head_commit
    from ..override import record_override
    from ..ratchet import running_stamp
    from ..ratchetfile import RatchetFile, ReasonsFile, reasons_path
    from ..verify import GateViolation
    from ._shared import _check_ratchet_identity

    _require_override_alert(reason, cfg)
    db_path = root / ".crapkit" / "crap.sqlite"
    # A root that takes no .crapkit folder (read only, or a read-only mount's
    # EROFS) leaves SQLite to refuse the store's open, a read-only store too.
    with suppress(OSError):
        db_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        store = SnapshotStore(db_path)
        saved = RatchetFile.read(root / cfg.ratchet_file)
        sidecar = ReasonsFile.read(reasons_path(saved.path))
        key_version = _check_ratchet_identity(saved.text or "", root, cfg.ratchet_file, records, store)
        run_id = store.write_run(commit=head_commit(root), tool_versions={}, rows=[],
                                 lanes={"_hook_override": {"staged": True}}, kind="hook")
    except StoreFault as fault:
        # The store opens and takes the hook run before the alert fires, so a
        # store a read-only tree holds, or one cut short, stops the grant before
        # any of its three parts.
        raise ToolError(_STORE_FAULT.format(store=db_path.relative_to(root).as_posix(), cause=fault.cause,
                                            state=fault.state, fix=fault.fix)) from fault
    # Each mark is the high end of the CRAP bound the gate judged the function on.
    gate = [GateViolation(v.path, v.long_name, v.start, v.ccn, 0.0, v.high, "decompose", False, v.key_name)
            for v in violations]
    record_override(store=store, run_id=run_id, root=root, ratchet_file=cfg.ratchet_file,
                    alert_command=cfg.alert_command, violations=gate, reason=reason,
                    raise_marks=False, key_version=key_version, identity_rows=records,
                    ratchet_input=saved, metric=running_stamp(cfg))
    _stage_if_written(root, cfg.ratchet_file, saved)
    _stage_if_written(root, reasons_path(Path(cfg.ratchet_file)).as_posix(), sidecar)
    print(f"crapkit: override granted with full audit ({reason}).")
    _print_kept_marks(saved, gate)
    _print_clear_the_reason()


# The grant's clause on the store's fault: the store names nothing granted.
_STORE_FAULT =("the store {store} is {state} ({cause}): the override records its audit there, "
                "so nothing was granted; {fix}, then commit again")


def _stage_if_written(root: Path, rel: str, saved) -> None:
    """Whatever the grant wrote goes IN the commit, not dangling beside it. A
    grant that only kept marks leaves the file's bytes alone, and staging it
    then would carry any unstaged edit of the marks into the commit."""
    from ..gitio import stage_path

    if type(saved).read(root / rel).sha256 != saved.sha256:
        stage_path(root, rel)


def _print_kept_marks(saved, violations) -> None:
    """One line naming each mark the grant kept at its recorded value, under
    the key it sits at (`#2` for a second twin). The next `verify` reports
    each one's rise as a ratchet regression, which no override grants."""
    from ..keys import MarkIndex, stated_key

    index = MarkIndex(saved.entries)
    kept = [f"{path} {name} {index.mark((path, name)):.4f}"
            for path, name in map(stated_key, violations) if (path, name) in index]
    if kept:
        print(f"crapkit: {_kept_count(len(kept))} (a mark only falls): {'; '.join(kept)}")


def _kept_count(count: int) -> str:
    if count == 1:
        return "1 ratchet mark kept as it was"
    return f"{count} ratchet marks kept as they were"


def _warn_unscoped_staged(unscoped: list) -> None:
    """Staged source no scope claims. A staged file ABOVE the crapkit root is
    never named here by design: the gate reads a diff relative to the root, and
    a file outside the root is outside the universe crapkit can score."""
    if unscoped:
        print(f"crapkit gate: {len(unscoped)} staged file(s) belong to no scope and were "
              f"not gated: {', '.join(unscoped)} - add a [[scope]] claiming them "
              "(see docs/configuration.md)", file=sys.stderr)


def _note_marked_staged(carried: int, noun: str = "staged") -> None:
    """One line, never a list. The count says how many breaches a mark carried
    through; the marks themselves are in the committed TSV, and naming them at
    every commit would reprint debt the repo reads through `crapkit ratchet
    report`."""
    if carried:
        print(f"crapkit gate: {carried} {noun} function(s) carry a ratchet mark and "
              "were not gated - `crapkit verify` fails a mark that rises", file=sys.stderr)


# The gate's pardon kinds the hook passes, counted on that one line. A blob has
# no coverage, so a marked function's CRAP is a range from its ccn to its
# untested CRAP: a range at or under the mark (pardoned) or across it (unproven)
# passes, and `verify` judges the exact CRAP. A range above the mark is a marked
# rise, refused: its ccn alone puts the CRAP past the mark at any coverage. An
# unproven function whose ccn rose since the diff base passes too, but on the
# warn block instead of this count. A carried pardon counts as a pardon, so a
# repo with no carry sees the count it always saw, and adds the carried line.
_CARRIED = ("pardoned", "unproven", "carried")

# A mark only falls, so the fix for a marked rise is in the code.
_RISE_FIX = "bring each one's ccn back to its mark or under it (a mark only falls, so no commit raises it)."


def _hook_marks(root: Path, cfg, records):
    """The marks callable the gate reads, at most once and only on a breach:
    a clean commit must not pay to load 40,303 rows it has no question for.

    Through `_load_ratchet_or_die`, so an unparseable marks file names itself
    and exits 3. Reading it raw would end a `git commit` in a traceback, which
    is the one thing a gate on the mandatory path must not do. A marks file
    whose key identity is unproved (`version == 0`) carries nothing."""
    from ..gate import Marks

    def marks() -> Marks:
        entries = _load_ratchet_or_die(root / cfg.ratchet_file, cfg.ratchet_file)
        proved = _ratchet_key_version(root, cfg, records, entries=entries) != 0
        return Marks(entries, proved)
    return marks


def _judge_hook(root: Path, cfg, gate):
    """The gate module's findings on the staged rows, each unproven function's
    ccn read at the staged diff's basis. Rows with no basis ask no base."""
    from ..gate import judge
    from ..hook import ccn_at

    base_ccn = None if gate.basis is None else (lambda keys: ccn_at(root, gate.basis, keys))
    return judge(gate.changes, cfg.ceiling_of, _hook_marks(root, cfg, gate.records), base_ccn,
                 ccn_max=cfg.ccn_max_of)


def _violation(breach):
    """A breach as the row the hook prints and grants: the function's ccn, the
    key its mark sits under, its scope's ceiling and the high end of its CRAP
    bound. A carried rise is granted under the key its mark was recorded under,
    so the kept mark stays there and no second mark lands under the new key."""
    from ..hook import Violation

    record = breach.function.record
    return Violation(breach.path, record.long_name, record.start, record.ccn,
                     breach.carried_from or breach.key_name, breach.ceiling, breach.function.bound.high)


def _ccn_limit_violation(breach):
    """A ccn_max breach as the row the hook prints and grants."""
    from ..hook import Violation

    record = breach.function.record
    return Violation(breach.path, record.long_name, record.start, record.ccn,
                     breach.key_name, None, breach.function.bound.high, breach.ccn_max)


def _breach_scopes(breaches) -> dict[str, list[str]]:
    """Each scope with the files of its breaches, as check_violations reads them."""
    scopes: dict[str, list[str]] = {}
    for breach in breaches:
        scopes.setdefault(breach.function.scope, []).append(breach.path)
    return scopes


class _Refused(NamedTuple):
    """What the hook refuses the commit for, each list worst ccn first, and how
    many breaches a mark carries through it."""
    violations: list  # hook.Violation rows over the ceiling that no mark covers
    rises: list  # gate.Breach rows whose ccn alone passed their mark
    carried: int
    paths: set  # the files of refused lists, for the note on a fix never staged
    ambiguous: dict  # keys' sentence for each (path, key name) no mark could carry to
    ccn_limits: list = []  # hook.Violation rows over their scope's ccn_max


def _refused_violations(cfg, result) -> _Refused:
    """The breaches the commit is refused for and how many a mark carries.
    Every breach is held to its scope's ceiling or ccn_max first."""
    from operator import attrgetter

    from ..invariants import check_violations

    refused, carried = _of_kinds(result, ("over_ceiling", "marked_rise")), _of_kinds(result, _CARRIED)
    breaches = refused + carried + list(result.unproven_rise)
    ccn_limits = list(map(_ccn_limit_violation, _worst_first(result.ccn_limit)))
    check_violations(list(map(_violation, breaches)),
                     _breach_scopes(breaches + list(result.ccn_limit)),
                     cfg.ceiling_of, ccn_limits=ccn_limits, ccn_max_of=cfg.ccn_max_of)
    ambiguous = {(b.path, b.key_name): b.mark_ambiguity for b in result.over_ceiling if b.mark_ambiguity}
    paths = set(map(attrgetter("path"), refused)) | set(map(attrgetter("path"), ccn_limits))
    return _Refused(list(map(_violation, _worst_first(result.over_ceiling))), _worst_first(result.marked_rise),
                    len(carried), paths, ambiguous, ccn_limits)


def _of_kinds(result, kinds: tuple) -> list:
    """The gate's breaches of `kinds`, kind by kind."""
    return [breach for kind in kinds for breach in getattr(result, kind)]


def _worst_first(breaches) -> list:
    """Highest ccn first, then by file and line: the order a refusal prints."""
    return sorted(breaches, key=lambda breach: (-breach.function.record.ccn, breach.path,
                                                breach.function.record.start))


def _contents(gate, kind) -> tuple:
    """The staged rows of one kind, read off the gate's input before it judges:
    `gate.judge` reads the marks file on a breach, so a finding the hook must
    say first cannot wait for its result. The hook takes an unread file whole,
    so every Unread row here is one `judge` reports."""
    return tuple(change.content for change in gate.changes if isinstance(change.content, kind))


def _refuse_claimed(gate) -> None:
    """Exit 3 on a staged name a scope takes that is not UTF-8, before any
    other line and any override side effect, with the sentence the scan
    refused it with in 0.8.1: the first name, the rest counted."""
    from ..errors import UnreadableNameError
    from ..gate import UnreadableName
    from ..universe import claimed_text

    names = _contents(gate, UnreadableName)
    if names:
        raise UnreadableNameError(claimed_text([(name.path, name.scope) for name in names]),
                                  [name.path for name in names])


def _staged_gate(root: Path, cfg, base: str | None = None, *, whole: bool = False):
    """The gate's verdict, with both git reads started before lizard is imported.

    Neither answer is needed until the import is paid for and the two do not
    depend on each other, so the spawns run underneath it. No git ANSWER is read
    until the analyzer is in hand: a machine without lizard still exits 5 having
    said nothing about the commit.
    """
    from ..gitio import staged_reads

    with staged_reads(root, base) as reads:
        _analysis_tools()  # importing crapkit.hook reaches lizard too, so it waits its turn
        from ..hook import gate_staged

        return gate_staged(root, cfg, reads, whole=whole)._replace(basis=reads.basis)


def _say_whole(gate) -> None:
    if gate.whole:
        print("crapkit gate: nothing is staged and no commit is running, so every tracked "
              "file was judged", file=sys.stderr)


def _in_a_commit() -> bool:
    """git sets GIT_INDEX_FILE for the hooks `git commit` runs; `pre-commit run
    --all-files` in CI and a command typed at a shell run without it."""
    import os

    return "GIT_INDEX_FILE" in os.environ


def cmd_hook_precommit(args: argparse.Namespace) -> int:
    """The commit gate, in every crapkit root that owns what the commit holds.
    Exit 6 when a staged function is over its ceiling, or when a staged file
    could not be read at all: zero records from a file nothing read are not
    zero functions over the ceiling, and the override has no function to
    record as debt for it."""
    base = getattr(args, "base", None)
    roots = _hook_roots(args.repo, base)
    if not roots:
        print(f"crapkit gate: no staged file sits under a crapkit.toml at or below "
              f"{Path.cwd()}, so nothing was gated; `{_self()} init` adopts a directory "
              "for the gate", file=sys.stderr)
        return 0
    return max(_hook_gate(root, shown, base) for root, shown in roots)


def _hook_roots(repo: str | None, base: str | None) -> list[tuple[Path, str]]:
    """The roots this gate runs in, each with the prefix its printed paths take.

    `--repo`, or a crapkit.toml at or above the working directory, names the one
    root, as for every command (ADR 0002). git runs the hook at the top, so a
    monorepo whose crapkit.toml sits in packages/api has none there, and the
    gate refused every commit, a docs-only one included. It now runs in each
    root below that owns a staged file and names paths from where git stands.
    """
    from ..rootfind import find_root

    cwd = Path.cwd().resolve()
    if repo is not None or find_root(cwd) is not None:
        return [(_command_root(repo), "")]
    roots = _roots_below(cwd, base)
    for root in roots:
        print(f"crapkit: using crapkit.toml at {root}", file=sys.stderr)
    return [(root, f"{root.relative_to(cwd).as_posix()}/") for root in roots]


def _roots_below(top: Path, base: str | None) -> list[Path]:
    """The roots below `top` that own the paths the gate judges, nearest
    crapkit.toml winning. A directory outside any repository has no staged
    file to place, and keeps the no-configuration refusal it always got."""
    from ..errors import GitError
    from ..rootfind import find_root

    try:
        paths = _owned_paths(top, base)
    except GitError:
        raise ConfigError(no_config(top)) from None
    return sorted({find_root((top / path).parent) for path in paths} - {None})


def _owned_paths(top: Path, base: str | None) -> list[str]:
    """What places the roots: the staged files inside a commit, and every tracked
    crapkit.toml when a `--base` diff or the tracked-file check is what runs."""
    from ..gitio import staged_names, tracked_configs

    if base is not None:
        return tracked_configs(top)
    staged = staged_names(top)
    if staged or _in_a_commit():
        return staged
    return tracked_configs(top)


def _hook_gate(root: Path, shown: str, base: str | None) -> int:
    """One root's verdict. `shown` prefixes every path it prints: "" at the
    command's own root, `packages/api/` for a root found below the top."""
    cfg = _load_repo_config(root)
    return _hook_exit(root, cfg, _staged_gate(root, cfg, base, whole=_may_judge_tracked(base)), shown)


def _hook_exit(root: Path, cfg, gate, shown: str = "") -> int:
    """The staged rows judged and mapped to the hook's exit: a claimed name
    exits 3 before anything else, an unread file exits 6 before any grant, a
    function over its ceiling no mark covers and a marked function whose ccn
    alone passed its mark exit 6 unless granted, a straddling marked function
    whose ccn rose passes on the warn block, and every other marked breach
    passes with the count line.

    Every line the gate says beside its verdict prints before `judge` runs:
    judging reads the marks file on a breach, and an unreadable one exits 3
    there, so printing after it lost the unread and unscoped lines 0.8.1 gave."""
    _refuse_claimed(gate)
    unread = _say_staged(gate, shown)
    code = _judge_staged(root, cfg, gate, _judge_hook(root, cfg, gate), unread, shown)
    return 6 if unread else code


def _say_staged(gate, shown: str) -> dict[str, str]:
    """The notes beside the verdict: the whole-tree note, the names left out,
    the staged files no scope takes and the unread block. Returns each unread
    path with why no reader read it."""
    from ..gate import Unread
    from ._shared import _print_unread

    _say_whole(gate)
    _say_left_out(gate.unreadable)
    _warn_unscoped_staged([shown + path for path in gate.unscoped])
    unread = {found.path: found.reason for found in _contents(gate, Unread)}
    _print_unread({shown + path: why for path, why in unread.items()}, _judged(gate))
    return unread


def _may_judge_tracked(base: str | None) -> bool:
    """An empty staged diff judges every tracked file only outside a commit and
    with no `--base`, whose own diff is the question asked."""
    return base is None and not _in_a_commit()


def _judged(gate) -> str:
    return "tracked" if gate.whole else "staged"


def _env_override_reason() -> str:
    import os

    return os.environ.get("CRAPKIT_OVERRIDE_REASON", "").strip()


def _hook_override_refusal(unread: dict) -> str | None:
    """The line verify --override prints for the same unread files, or None
    when every staged file was read."""
    from ..gate import Unread
    from ..verify import Verdict, override_refusal

    return override_refusal(Verdict.passing()._replace(
        unread_files=tuple(Unread(path, why) for path, why in sorted(unread.items()))))


def _judge_staged(root: Path, cfg, gate, result, unread: dict, shown: str = "") -> int:
    refused = _refused_violations(cfg, result)
    _say_carried(result.carried)
    _note_marked_staged(refused.carried, _judged(gate))
    _warn_unproven_rises(result.unproven_rise, shown, _judged(gate))
    refusal = _hook_override_refusal(unread) if _env_override_reason() else None
    _print_refused(root, cfg, gate, refused, shown)
    if refusal:
        # Before any side effect: the grant writes and stages the marks file,
        # raises the alert and stores a run, and the unread file refuses the
        # commit whatever the grant signed.
        print(f"crapkit: {refusal}")
        return 6
    return _grant_or_refuse(root, cfg, refused, gate.records, gate.whole)


def _say_carried(carried) -> None:
    """The carried line verify and `rescore --gate` print, once for each staged
    function a carried mark pardons: the count line still counts it, and this
    line names the key the mark sits under and the move that makes it its own."""
    from ..verify import carried_line, carried_of

    for breach in carried:
        print(carried_line(carried_of(breach, False)), file=sys.stderr)


def _print_refused(root: Path, cfg, gate, refused: _Refused, shown: str) -> None:
    """The breaches no mark covers, then ccn_max breaches, then the marked rises,
    then, inside a commit, each of their files whose fix was never staged."""
    if refused.violations:
        _print_breaches(refused.violations, cfg.target, shown, _judged(gate), refused.ambiguous)
    if refused.ccn_limits:
        _print_ccn_limits(refused.ccn_limits, shown, _judged(gate))
    if refused.rises:
        _print_rises(refused.rises, shown, _judged(gate))
    _note_unstaged_fix(root, gate, refused.paths, shown)


def _print_ccn_limits(violations: list, shown: str, judged: str) -> None:
    """Each touched function exceeding its scope's `ccn_max` limit."""
    limits = [v.ccn_max for v in violations]
    of = f"of {limits[0]}" if len(set(limits)) == 1 else "of their scope"
    print(f"crapkit gate: {len(violations)} {judged} function(s) exceed ccn_max {of}:")
    for v in violations:
        print(f"  ccn {v.ccn:>3} > ccn_max {v.ccn_max}  {shown}{v.path}:{v.start}  {v.long_name}")


def _note_unstaged_fix(root: Path, gate, paths: set, shown: str) -> None:
    """Asks git only when the hook refused something on a staged diff. With
    nothing staged outside a commit the index equals HEAD, every file was
    judged whole, and no fix can be left unstaged."""
    if paths and not gate.whole:
        _note_stale_staged(root, paths, shown)


def _print_rises(rises: list, shown: str, judged: str) -> None:
    """Each marked function whose ccn alone puts its CRAP past its mark at any
    coverage: a blob has no coverage, and CRAP is never below ccn. The handle
    is the key its mark sits under, `#2` for a second twin, or the function's
    new key with the key a carried mark was recorded under."""
    from ..gate import carried_note

    print(f"crapkit gate: {len(rises)} {judged} function(s) rose past their ratchet mark:")
    for breach in rises:
        record = breach.function.record
        print(f"  ccn {record.ccn:>3}  {shown}{breach.path}:{record.start}  {breach.key_name}  "
              f"mark {breach.mark:.4f}{carried_note(breach)}")


def _warn_unproven_rises(rises, shown: str, judged: str) -> None:
    """Each marked function whose range straddles its mark and whose ccn rose
    since the diff base, on stderr: the commit goes through, and `verify`
    reads the coverage that says whether the mark held. `new` stands for a
    base with no function under the key."""
    from ..gate import carried_note

    if not rises:
        return
    print(f"crapkit gate: {len(rises)} {judged} marked function(s) rose in ccn and may pass their "
          "ratchet mark; `crapkit verify` judges them with coverage:", file=sys.stderr)
    for breach in _worst_first(rises):
        record = breach.function.record
        before = "new" if breach.base_ccn is None else breach.base_ccn
        print(f"  ccn {before} -> {record.ccn}  {shown}{breach.path}:{record.start}  {breach.key_name}  "
              f"mark {breach.mark:.4f}{carried_note(breach)}", file=sys.stderr)


def _refuse_rises(violations: list, whole: bool) -> int:
    """A marked rise with no grant refuses the commit, with the fix for each
    block printed: a mark only falls, so the fix for a rise is in the code."""
    if violations:
        _refuse_breaches(whole)
    print(_RISE_FIX)
    return 6


_NO_AMBIGUITY: dict = {}


def _print_breaches(violations: list, target: int, shown: str, judged: str,
                    ambiguous: dict = _NO_AMBIGUITY) -> None:
    """The refusal's head line names the CRAP ceiling the breaches were judged
    against, a scope's own `target` included, and why each row shows a ccn: a
    blob has no coverage, so its CRAP is at least its ccn. Breaches under
    scopes with different ceilings each name theirs on the row, `ccn   6 > 5`.
    `target` stands in for a violation built without a ceiling. Under the row
    of a function no mark could carry to goes keys' sentence from `ambiguous`."""
    ceilings = [_judged_ceiling(v, target) for v in violations]
    shared = len(set(ceilings)) == 1
    print(refusal_head(judged, ceilings, no_coverage=True))
    for v, ceiling in zip(violations, ceilings):
        over = "" if shared else f" > {ceiling}"
        print(f"  ccn {v.ccn:>3}{over}  {shown}{v.path}:{v.start}  {v.long_name}")
        _print_ambiguity(ambiguous.get((v.path, v.key_name)))


def _print_ambiguity(sentence: str | None) -> None:
    if sentence:
        print(f"    {sentence}")


def _judged_ceiling(violation, target: int) -> int:
    return target if violation.ceiling is None else violation.ceiling


def _refuse_tracked() -> int:
    """No commit to refuse or grant: the breach is already committed, and on a
    first hand run it is the debt the repo adopts through `ratchet seed`.

    Seed marks what the stored run scored, so a function committed after the
    last `coverage` got no mark from seed alone and the hook refused again;
    the refusal names the run that seed reads first."""
    print("decompose them and commit the split (coverage cannot save a function above the target), "
          f"or record existing debt with `{_self()} coverage`, then `{_self()} ratchet seed`.")
    return 6


def _grant_or_refuse(root: Path, cfg, refused: _Refused, records, whole: bool = False) -> int:
    """CRAPKIT_OVERRIDE_REASON is not a bypass: it routes through the full
    three-record audit and the gate holds unless all three land. A marked
    rise or ccn_max breach joins the grant. Outside a commit nothing is
    granted: the breach is already committed."""
    violations = refused.violations + list(map(_violation, refused.rises)) + refused.ccn_limits
    if not violations:
        return 0
    reason = _env_override_reason()
    if reason and not whole:
        _grant_env_override(root, cfg, violations, reason, records)
        return 0
    if refused.rises:
        return _refuse_rises(refused.violations, whole)
    if refused.violations:
        return _refuse_breaches(whole)
    return _refuse_ccn_limits(whole)


def _refuse_ccn_limits(whole: bool) -> int:
    """The fix for ccn_max limit breaches."""
    where = "and commit the split" if whole else "before committing"
    print(f"decompose {where} (ccn exceeds the scope ccn_max limit).")
    return 6


def _refuse_breaches(whole: bool) -> int:
    """The fix for breaches no mark covers. Outside a commit nothing is
    granted, and the fix names the seed that records committed debt."""
    if whole:
        return _refuse_tracked()
    print("decompose before committing (coverage cannot save a function above the target).")
    return 6
