"""The burn-down queue and everything that reads it: `next-item` (the ranked
candidate an agent session takes, with its admission rules and empty-queue
reasons), `claims` (the loop state that keeps two sessions off one function),
`brief` (one function's whole start-editing packet, one at a time or a batch of
them) and `worklist` (the ranked risk queue and its batch split)."""
from __future__ import annotations

import argparse
import sys
from collections.abc import Collection, Mapping
from pathlib import Path
from typing import NamedTuple

from .. import keys, packet
from ..churn_cache import load_churn
from ..errors import ConfigError, CrapkitError
from ..gitio import head_commit, ls_files, shallow_checkout, shallow_warning
from ..invocation import _self, console_script
from ..repopath import Fragment, fragments
from ..keys import claim_key, key_names, key_of, lookup, position, split_ordinal
from ..named import first_few
from ..score import CRAP_PLACES, EXPORT_COLUMNS, criterion, export_values, published_coverage
from ..snapshot import tail_field_names
from ..store import SnapshotStore
from ..uncovered import lane_verdicts, load_uncovered
from ..worklist import (NO_RATCHET, NO_THRESHOLDS, Marks, RatchetMarks, Thresholds, Worklist,
                        admission, below_coverage_goal, build_worklist, classify_row,
                        sql_floor, thresholds_from_config)
from ._shared import (_command_root, _lane_lint_pointer, _latest_scored, _load_repo_config,
                      _load_sources,
                      _open_store, _positive_top, _print_json, _ratchet_entries,
                      _ratchet_key_version, _repo_relative, _scope_names, _stand)


def _scored_store(root: Path) -> tuple[SnapshotStore, dict]:
    """The store and the run next-item ranks, or the error naming what to run."""
    db_path = root / ".crapkit" / "crap.sqlite"
    if not db_path.is_file():
        raise CrapkitError(f"no snapshot in {root} - run `{_self()} coverage` first")
    store = SnapshotStore(db_path)
    latest = _latest_scored(store)
    if latest is None:
        raise CrapkitError(f"no scored run in {root} - run `{_self()} coverage` first")
    return store, latest


def _judged_today(rows: list, cfg, rows_of) -> list:
    """The rows with the remedy today's ceiling gives each one.

    `target` and the budget come from the crapkit.toml on disk, so the remedy
    printed beside them has to as well, or an uncommitted ceiling edit prints
    `ok` next to `est_splits: 2` and the queue never offers the function.
    `rows_of(path)` is a file's rows, read only when a shared span is in doubt.
    """
    ceilings = {scope: cfg.ceiling_of(scope) for scope in {r.scope for r in rows}}
    return [packet.rejudged(r, ceilings[r.scope], rows_of) for r in rows]


def _file_reader(store, run_id: int):
    """One scored-file read per path, kept, for the rows that need neighbours."""
    from functools import lru_cache

    return lru_cache(maxsize=None)(lambda path: store.read_scored_file(run_id, path))


def _min_ccn_for_crap(limit: float) -> int:
    ccn = 1
    while ccn * ccn + ccn <= limit:
        ccn += 1
    return ccn


def _has_cov_threshold(holder) -> bool:
    return holder.coverage_min is not None or holder.coverage_goal is not None


def _holder_ccn_floors(holder) -> list[int]:
    if _has_cov_threshold(holder):
        return [1]
    out = [v + 1 for v in (holder.ccn_max, holder.ccn_goal) if v is not None]
    if holder.crap_goal is not None:
        out.append(_min_ccn_for_crap(holder.crap_goal))
    return out


def _pushdown_floor(cfg) -> int:
    """The lowest ccn next-item's SQL read may skip.

    Nothing under it can be admitted by any rule — floor, hot promotion, CRAP
    ceiling, or any configured ccn_max, coverage_min, crap_goal, ccn_goal, or
    coverage_goal — so below it is a COUNT rather than scanning every row.
    """
    base = sql_floor(cfg.worklist_floor, min([cfg.target, *cfg.scope_targets.values()]))
    extras = [f for h in (cfg, *cfg.scopes) for f in _holder_ccn_floors(h)]
    return max(1, min([base, *extras]))


def _row_tiers(scored: list, cfg) -> tuple[Thresholds, dict]:
    """Classify each scored row as (tier, tier_reason) under configured limits and goals."""
    from ..digest import scope_coverage_pct

    thresholds = thresholds_from_config(cfg)
    low_cov = below_coverage_goal(scope_coverage_pct(scored), thresholds) if thresholds.active else frozenset()
    tiers = {
        lookup(r): classify_row(r.scope, r.ccn, r.crap, r.cov, r.flag, r.remedy, thresholds, low_cov)
        for r in scored
    }
    return thresholds, tiers


def _row_tier(row, tiers: Mapping | None) -> tuple[str | None, str | None]:
    if tiers is not None:
        return tiers.get(lookup(row), (None, None))
    return ("limit", "target") if row.remedy != "ok" else (None, None)


def _warn_shallow(shallow: bool, counts: str) -> None:
    """The stderr line that says the churn or mark ages below count a history
    this clone holds only part of. The JSON carries the same fact as `shallow`."""
    if shallow:
        print(shallow_warning(counts), file=sys.stderr)


def cmd_next_item(args: argparse.Namespace) -> int:
    _positive_top("next-item", args.top)
    root = _command_root(args.repo)
    cfg = _load_repo_config(root)
    _lane_lint_pointer(root, cfg)
    scopes = _scope_names(cfg, args.scope)
    store, latest = _scored_store(root)
    scored = _judged_today(store.read_scored(latest["id"], min_ccn=_pushdown_floor(cfg),
                                             scopes=scopes),
                           cfg, _file_reader(store, latest["id"]))
    adm = admission(load_churn(root, cfg.churn_window_months), cfg.worklist_floor)
    thresholds, tiers = _row_tiers(scored, cfg)
    ranked, skipped_no_lane = _next_ranked(scored, adm, tiered=thresholds.active, tiers=tiers)
    excludes = fragments(args.exclude or [], root)
    ranked = [r for r in ranked if not _excluded_item(r, excludes)]
    handles = _Handles(store, latest["id"])
    ranked, skipped_claimed = _unclaimed(store, ranked, handles)
    commit = head_commit(root) if args.claim else ""
    ranked, conflicts = _maybe_claim(commit, args.claim, ranked, handles, args.top, tiers=tiers)
    fresh = run_freshness(root, store, latest)
    head = _next_head(latest, skipped_no_lane, skipped_claimed + conflicts,
                      fresh, shallow_checkout(root))
    _warn_unknown_freshness(fresh, latest)
    _warn_shallow(head["shallow"], "churn counts")
    unmeasured = _run_unmeasured_scopes(cfg, latest)
    _emit_next(store, head, ranked, args.top, adm, cfg, scored, excludes, scopes, root, handles,
               unmeasured, tiers=tiers)
    return 0


def _run_unmeasured_scopes(cfg, run: dict) -> frozenset[str]:
    """Scopes a visible lane declares that RUN did not measure."""
    from .scoring import _run_unmeasured_scopes as _scopes

    return _scopes(cfg, run)


class _Handles:
    """The handle for a ranked row, counted over its whole file.

    The queue is a cut of the run: rows under the pushdown floor never reach it,
    and a scope filter can drop more. An ordinal counted over that cut would
    number a different function than the one `brief` names, so the count runs
    over the file's rows, read once per path and kept.
    """

    def __init__(self, store, run_id: int) -> None:
        self._store = store
        self._run_id = run_id
        self._by_path: dict[str, dict] = {}
        self._keys: dict[str, dict] = {}
        self._rows: dict[str, list] = {}

    def _positions(self, path: str) -> list:
        if path not in self._rows:
            self._rows[path] = self._store.read_positions(self._run_id, path)
        return self._rows[path]

    def names(self, path: str) -> set[str]:
        """Every long_name the run holds in PATH, which a claim is matched against."""
        return {r.long_name for r in self._positions(path)}

    def of(self, row) -> str:
        if row.path not in self._by_path:
            rows = self._positions(row.path)
            self._by_path[row.path] = keys.handles(rows, run_id=self._run_id)
            self._keys[row.path] = key_names(rows, run_id=self._run_id)
        return self._by_path[row.path][lookup(row)]

    def key(self, row) -> tuple[str, str]:
        self.of(row)
        return key_of(self._keys[row.path], row)

    def claim(self, row, commit: str) -> int | None:
        return self._store.record_claim(path=row.path, long_name=row.long_name,
            commit=commit, handle=self.of(row), key_name=self.key(row)[1],
            source_run_id=self._run_id)


def _unclaimed(store, ranked: list, handles) -> tuple[list, int]:
    """The rows no session is holding, and how many an open claim hid.

    Filtering happens whether or not this session claims anything: a claim is
    worthless if only the session that took it honours it. A claim is read
    against the run's own names, so one taken before analysis version 11 on a
    nested def still holds it (keys.claim_in_run).
    """
    held, legacy = {}, set()
    for saved in store.open_claims():
        claim = keys.claim_in_run(saved, handles.names)
        key = claim_key(claim)
        if key is None:
            legacy.add((claim["path"], claim["long_name"]))
        else:
            held.setdefault((claim["path"], claim["long_name"]), set()).add(key)
    free = [r for r in ranked if _claim_available(r, held, legacy, handles)]
    return free, len(ranked) - len(free)


def _claim_available(row, held: dict, legacy: set, handles) -> bool:
    pair = row.path, row.long_name
    precise = held.get(pair)
    return pair not in legacy and (not precise or handles.key(row) not in precise)


class RunFreshness(NamedTuple):
    """Whether the run a payload ranks still describes the tree.

    `changed` names the files the run scored that hold other content now than
    the run recorded, or is None for a run that recorded none (every run 0.8.0
    wrote) and when git could not read the tree to compare, whose error
    `unread` carries. `stale` derives from `changed` here and nowhere else:
    True when any scored file moved, False when none did, None when unknown.
    """
    changed: list[str] | None
    unread: str = ""

    @property
    def stale(self) -> bool | None:
        return None if self.changed is None else bool(self.changed)

    @property
    def scored_changes(self) -> int | None:
        return None if self.changed is None else len(self.changed)

    def fields(self) -> dict:
        """The two keys every payload about a scored run carries."""
        return {"stale": self.stale, "scored_changes": self.scored_changes}

    def envelope(self) -> dict:
        """The two keys plus the command that answers them, for a payload that
        names no per-file commands of its own."""
        return {**self.fields(), "commands": packet.refresh_command()}


def run_freshness(root: Path, store, latest: dict) -> RunFreshness:
    """`stale` and the scored files that moved since the run, for every payload
    that carries them, so no two payloads can disagree about one run."""
    changed, unread = _moved_since(root, store.run_sources(latest["id"]))
    return RunFreshness(changed, unread)


def _moved_since(root: Path, recorded: dict | None) -> tuple[list[str] | None, str]:
    """The recorded files whose content differs now, deleted ones included,
    and "". None and git's error when git cannot read the tree: a failed read
    is neither "changed" nor "unchanged"."""
    from ..errors import GitError
    from ..lane_sources import moved

    if recorded is None:
        return None, ""
    try:
        return moved(root, recorded), ""
    except GitError as exc:
        return None, str(exc)


def _next_head(latest: dict, skipped_no_lane: int, skipped_claimed: int,
               fresh: RunFreshness, shallow: bool) -> dict:
    """skipped_claimed appears only when a claim actually hid something, so a
    store nobody ever claimed in emits exactly the JSON it emitted before.

    `stale` and `scored_changes` are the verdict worklist prints its warnings
    from, and `commands.refresh` is the one call that answers both. `shallow`
    says the churn the queue ranks ties on was counted in a clone that holds
    only part of its history.
    """
    head = {"run_id": latest["id"], "commit": latest["commit"],
            "skipped_no_lane": skipped_no_lane, **fresh.envelope(), "shallow": shallow}
    if skipped_claimed:
        head["skipped_claimed"] = skipped_claimed
    return head


def _claimable(ranked: list, top: int, tiers: Mapping | None = None) -> list:
    """What this call is about to hand out. Nothing at all once the queue is
    finished, so an exploratory --claim on it cannot hide tomorrow's top item."""
    return _actionable(ranked, tiers)[:top]


def _maybe_claim(commit: str, take: bool, items: list, handles,
                 top: int, *, tiers: Mapping | None = None) -> tuple[list, int]:
    """Record a claim per item this invocation is about to hand out.

    HEAD, not the snapshot's commit: the claim describes the tree the session
    starts editing, which is what makes the ancestor test at verify meaningful.

    The handle goes down with it, because it is the string the release takes:
    an anonymous function's long_name names every anonymous function in its file.
    """
    if not take:
        return items, 0
    candidates = _actionable(items, tiers)
    selected, conflicts = [], 0
    for row in candidates:
        if len(selected) == top:
            break
        taken = handles.claim(row, commit)
        if taken is None:
            conflicts += 1
        else:
            selected.append(row)
    return (selected, conflicts) if candidates else (items, 0)


def _actionable(ranked: list, tiers: Mapping | None = None) -> list:
    """The candidates with work left in them.

    A row whose remedy is "ok" and that passes every configured limit and goal
    has nothing left to decompose or test; handing it back would loop forever.
    """
    return [r for r in ranked if r.remedy != "ok" or _row_tier(r, tiers)[0] is not None]


def _next_reasons(store, run_id: int, ranked: list, scored, adm, cfg,
                  excludes: list, scopes: list, tiers: Mapping | None = None) -> dict:
    """Why the queue is empty, including the case where it is empty because the
    work is done rather than because a filter ate everything."""
    reasons = _empty_reasons(store, run_id, scored, adm, cfg, excludes, scopes, tiers)
    if ranked:
        reasons["all_remaining_at_or_under_target"] = len(ranked)
    return reasons


def _fields_for_row(row, run_fields: Mapping | None,
                    names: tuple[str, ...]) -> dict[str, object] | None:
    """Per-row `fields` object for JSON payloads, or None when the run stored none."""
    if not names or not run_fields:
        return None
    values = run_fields.get(lookup(row), {})
    return {name: values.get(name) for name in names}


def _emit_next(store, head: dict, ranked, top: int, adm, cfg, scored,
               excludes: list, scopes: list, root: Path, handles=None,
               unmeasured_scopes: Collection[str] = (), *,
               tiers: Mapping | None = None) -> None:
    """Only an item prints dark lines, so only an item parses the lane
    artifacts: an empty queue asks one Freshness for the `lanes` verdicts and
    reads no artifact, which was nearly all of an empty call's time. An item's
    dark lines and `lanes` come from the one Freshness load_uncovered opens."""
    if not _actionable(ranked, tiers):
        head.update(empty=True, lanes=lane_verdicts(root, cfg),
                    reasons=_next_reasons(store, head["run_id"], ranked, scored, adm, cfg,
                                          excludes, scopes, tiers))
    else:
        uncovered = load_uncovered(root, cfg)
        run_fields = store.read_fields(head["run_id"])
        head.update(empty=False, lanes=uncovered.verdicts(),
                    **_next_packets(ranked, top, adm, cfg, uncovered, handles,
                                    unmeasured_scopes, run_fields, tiers))
    _print_json(head)


def _next_packets(ranked, top: int, adm, cfg, uncovered, handles,
                  unmeasured_scopes: Collection[str] = (),
                  run_fields: Mapping | None = None,
                  tiers: Mapping | None = None) -> dict:
    """`items`, up to TOP packets, when top is above 1, else the one `item`."""
    names = tail_field_names(run_fields)
    if top > 1:
        return {"items": [_next_item_payload(r, adm, cfg, uncovered, _handle(handles, r),
                                             unmeasured_scopes,
                                             _fields_for_row(r, run_fields, names), tiers)
                          for r in _claimable(ranked, top, tiers)]}
    first = _claimable(ranked, 1, tiers)[0]
    return {"item": _next_item_payload(first, adm, cfg, uncovered, _handle(handles, first),
                                       unmeasured_scopes,
                                       _fields_for_row(first, run_fields, names), tiers)}


def _handle(handles, row) -> str | None:
    """This row's handle, or None for a caller holding no file rows to count."""
    return None if handles is None else handles.of(row)


def _excluded_item(r, excludes: list[Fragment]) -> bool:
    """A row whose path holds an `--exclude`'s path side (repopath's fragment
    entry), or whose function name holds it as typed: a name keeps its case."""
    return any(ex.within(r.path) or ex.typed in r.long_name for ex in excludes)


def _skip_reason(r, adm, excludes: list, tiers: Mapping | None = None) -> str | None:
    """The reasons bucket this scored row falls in, or None when the queue took it.

    One walk, one rule: every count here is the complement of the admission the
    ranking used, so `below_floor` can never claim a row the queue handed out.
    """
    if r.flag == "no-lane":
        return "no_lane"
    if _excluded_item(r, excludes):
        return "excluded_by_flag"
    if _rankable(r, adm, tiers):
        return None
    return "no_churn_in_window" if r.path not in adm.churn else "below_floor"


def _no_lane_debt(r) -> bool:
    """A no-lane row that is over its ceiling.

    `no_lane` alone counts a wiring gap, which may hold nothing but healthy
    code. This is the half a stop condition has to read: work the queue can
    never hand out, because no lane measures its scope.
    """
    return r.flag == "no-lane" and r.remedy != "ok"


def _empty_reasons(store, run_id: int, scored, adm, cfg, excludes: list,
                   scopes: list, tiers: Mapping | None = None) -> dict:
    """An empty queue must say what was filtered, or the silence reads as done.

    Rows under the pushdown floor can never be admitted by any rule, so one
    COUNT stands in for them; every row the read did return is bucketed by the
    admission itself. The count takes the same scope cut, or a scoped queue
    reports rows it was never going to offer.
    """
    reasons = {"no_lane": 0, "no_churn_in_window": 0, "excluded_by_flag": 0,
               "below_floor": store.count_scored_below(run_id, _pushdown_floor(cfg), scopes),
               "churn_window_months": cfg.churn_window_months,
               "no_lane_over_target": sum(1 for r in scored if _no_lane_debt(r))}
    for r in scored:
        bucket = _skip_reason(r, adm, excludes, tiers)
        if bucket:
            reasons[bucket] += 1
    return reasons


def _rankable(r, adm, tiers: Mapping | None = None) -> bool:
    """A scored row the queue may hand out.

    no-lane rows score cov=0 for lack of TOOLING, not lack of tests; handing one
    to a session would rank a wiring gap above real risk. A file with no churn in
    the window belongs to the worklist's dormant list rather than to the queue —
    unless it breaches a limit or misses a goal, and then it is work wherever it sleeps.
    """
    over = r.remedy != "ok" or _row_tier(r, tiers)[0] is not None
    if r.flag == "no-lane" or (r.path not in adm.churn and not over):
        return False
    return adm.admits(r.path, r.ccn, over_target=over)


def _no_lane_gap(r, adm, tiers: Mapping | None = None) -> bool:
    """A row the queue declines only because its scope has no lane.

    Its cov=0 is a tooling gap, so it never ranks, but an agent still has to be
    told it exists — including when only a threshold would have admitted it.
    """
    over = r.remedy != "ok" or _row_tier(r, tiers)[0] is not None
    return r.flag == "no-lane" and adm.admits(r.path, r.ccn, over_target=over)


def _next_sort_key(r, adm, tiered: bool, tiers: Mapping | None):
    base = (-round(r.crap, CRAP_PLACES), -adm.of(r.path).commits, r.path, r.start)
    if not tiered:
        return base
    tier = _row_tier(r, tiers)[0]
    if tier == "limit":
        return (0, *base)
    if tier == "goal":
        impact = round((1.0 - r.cov) * max(r.nloc, 1), 4)
        return (1, -round(r.crap, CRAP_PLACES), -impact, -adm.of(r.path).commits, r.path, r.start)
    return (2, *base)


def _next_ranked(scored, adm, *, tiered: bool = False, tiers: Mapping | None = None):
    """Worst CRAP first, hard-limit tier strictly before steering goals when configured."""
    ranked = sorted((r for r in scored if _rankable(r, adm, tiers)),
                    key=lambda r: _next_sort_key(r, adm, tiered, tiers))
    return ranked, sum(1 for r in scored if _no_lane_gap(r, adm, tiers))


def _uncovered_fields(uncovered, row) -> dict:
    """The dark lines inside one function's span, or null and the reason there
    are none to be had.

    null, not []: [] is what a function every artifact ran reports, so answering
    [] for a file no artifact spoke about tells an agent there is nothing left to
    test. The note key stays opt-in, so a repo whose artifacts answer emits
    exactly the JSON it emitted before dark lines existed.
    """
    note = uncovered.note_for(row.path, row.flag, row.scope)
    if note:
        return {"uncovered_lines": None, "uncovered_lines_note": note}
    return {"uncovered_lines": uncovered.in_span(row.path, row.start, row.end)}


def _next_item_payload(top, adm, cfg, uncovered, handle: str | None = None,
                       unmeasured_scopes: Collection[str] = (),
                       row_fields: Mapping[str, object] | None = None,
                       tiers: Mapping | None = None) -> dict:
    c = adm.of(top.path)
    ceiling = cfg.ceiling_of(top.scope)
    pub = published_coverage(top, unmeasured_scopes)
    tier, tier_reason = _row_tier(top, tiers)
    out = {
        "scope": top.scope, "path": top.path, "function": top.long_name,
        # the name form that survives the session's own edit: a start line moves,
        # a position among the file's anonymous functions does not
        "handle": handle,
        "start": top.start, "end": top.end, "occurrence": position(top)[1],
        "ccn": top.ccn, "ccn_std": top.ccn_std,
        "cov": pub.cov, "criterion": criterion(top), "flag": top.flag, "crap": top.crap, "remedy": pub.remedy,
        "tier": tier, "tier_reason": tier_reason,
        "nloc": top.nloc, "nesting": top.nesting, "cognitive": top.cognitive,
        "commits": c.commits, "authors": c.authors,
        "target": ceiling,
        # budgeting hints: pieces a decomposition needs; decision paths no test
        # walks. brief publishes these from the same helper, never a second copy
        **packet.budget(top, ceiling, unmeasured=pub.unmeasured),
        "unmeasured": pub.unmeasured,
        # est_uncovered_paths counts them; these name them, so an add-tests
        # remedy no longer costs a by-hand read of the coverage artifact
        **_uncovered_fields(uncovered, top),
    }
    if row_fields is not None:
        out["fields"] = dict(row_fields)
    return out


def _claims_summary(claims: list) -> str:
    return ", ".join(f"{c['path']} {c['long_name']}" for c in claims) or "none"


def _print_claims(as_json: bool, claims: list) -> None:
    if as_json:
        public = [{key: value for key, value in claim.items() if key not in ("key_name", "key_version")}
                  for claim in claims]
        _print_json({"claims": public, "open": len(claims)})
        return
    print(f"{len(claims)} open claim(s)")
    for c in claims:
        print(f"  {c['created_at']}  {c['commit'][:11]}  {c['path']}  {c['long_name']}")


def _release_target(target: list) -> tuple[str, str]:
    if len(target) != 2:
        raise CrapkitError("claims release needs PATH NAME - the path and function "
                           "next-item printed - or --all to close every open claim")
    return target[0], target[1]


def _claim_matches(c: dict, name: str) -> bool:
    """Does this claim answer to `name`?

    Either name form it was handed out under. The handle is the one that works
    for an anonymous function: its long_name is `(anonymous)`, which every
    anonymous function in the file also answers to, so a release by long_name
    would close whichever claim sorts first.
    """
    if c.get("handle") == name:
        return True
    wanted, ordinal = split_ordinal(name)
    if wanted != name and wanted == c["long_name"]:
        return claim_key(c) == (c["path"], keys.key_name(wanted, ordinal))
    return keys.named_by(c["long_name"], name)


def _as_saved(claim: dict) -> dict:
    return claim


def _answering(claims: list, name: str, spelled=_as_saved) -> list:
    return [c for c in claims if _claim_matches(spelled(c), name)]


def _named_claims(claims: list, path: str, name: str) -> list:
    """The open claims on PATH that answer to NAME.

    A claim taken before analysis version 11 on a def nested three or more deep
    saved the name that version renamed, and brief and next-item print the new
    one. When no claim answers to NAME as saved, a claim answers to it under the
    new spelling, so a claim saved as that new name is never closed with it.
    """
    on_path = [c for c in claims if c["path"] == path]
    held = _answering(on_path, name) or _answering(on_path, name, keys.respelled_claim)
    if not held:
        raise CrapkitError(f"no open claim on {name!r} in {path} - "
                           f"open: {_claims_summary(claims)}")
    return held


def _claims_to_release(claims: list, release_all: bool, target: list,
                       root: Path = Path("."), cwd: Path | None = None) -> list:
    if release_all:
        return claims
    path, name = _release_target(target)
    return _named_claims(claims, _repo_relative(path, root, cwd), name)


def _print_released(as_json: bool, closed: int) -> None:
    if as_json:
        _print_json({"released": closed})
        return
    print(f"released {closed} claim(s)")


def cmd_claims(args: argparse.Namespace) -> int:
    """The queue's loop state, and the way back out of a `next-item --claim`.

    Without a release path, one exploratory claim hides the top item until some
    verify happens to score that function at its ceiling — which, for the worst
    function in the repo, is the whole job.
    """
    root = _command_root(args.repo)
    store = _open_store(root)
    claims = store.open_claims()
    if args.action != "release":
        _print_claims(args.json, claims)
        return 0
    to_close = _claims_to_release(claims, args.all, args.target, root, _stand(args.repo))
    _print_released(args.json, store.close_claims([c["id"] for c in to_close]))
    return 0


def _no_match_message(path: str, name: str, rows: list, candidates: list) -> str:
    if candidates:
        return f"{name!r} in {path} is ambiguous - candidates: {', '.join(candidates)}"
    known = sorted({keys.bare_name(r.long_name) for r in rows})
    return (f"no function named {name!r} in {path} in the latest scored run"
            f" - it holds: {', '.join(known) or 'nothing'}")


def _no_line_message(path: str, name: str, rows: list) -> str:
    starts = ", ".join(str(s) for s in sorted({r.start for r in rows}))
    return (f"no function starts at line {name} in {path} in the latest scored run"
            f" - it starts functions at: {starts or 'nothing'}")


def _no_handle_message(path: str, name: str, rows: list) -> str:
    held = ", ".join(keys.handle_names(rows))
    return (f"no {name} in {path} in the latest scored run"
            f" - it holds: {held or 'no anonymous functions'}")


def _pick_function(path: str, rows: list, name: str, run_id: int | None = None):
    """The one row `name` names, or an error listing what the file does hold.

    `keys.select` decides which function NAME means: a bare twin name means
    the worst twin, `name#2` the second in file order. What is left here is
    brief's own wording for a miss. A legacy-identity refusal names RUN_ID,
    the run the rows came from, as explain's does.
    """
    picked = keys.select(rows, name, run_id=run_id)
    if len(picked) != 1:
        raise CrapkitError(_miss_message(path, name, rows, picked))
    return _selected_row(path, rows, name, picked[0], run_id)


def _miss_message(path: str, name: str, rows: list, picked: list) -> str:
    """Why NAME selected no one function, said in terms of the form it took.

    A start line or an `(anonymous)#N` handle is unambiguously that form, so a
    miss lists the lines or handles the file does hold rather than reporting an
    unknown name and sending a session hunting for one.
    """
    if name.isdigit():
        return _no_line_message(path, name, rows)
    if keys.handle_ordinal(name) is not None:
        return _no_handle_message(path, name, rows)
    return _no_match_message(path, name, rows, sorted(long for long, _ in picked))


def _selected_row(path: str, rows: list, name: str, picked: tuple[str, str],
                  run_id: int | None = None):
    """The row behind the selected key. One span scored under two scopes is one
    function, and the worse copy answers for it."""
    long_name, key = picked
    names = key_names(rows, run_id=run_id)
    held = [r for r in rows if key_of(names, r)[1] == key]
    if not held:
        raise CrapkitError(_past_the_last_twin(path, name, rows, long_name))
    return max(held, key=lambda r: r.crap)


def _past_the_last_twin(path: str, name: str, rows: list, long_name: str) -> str:
    """`name#N` for an N the file does not reach: how many twins it does hold."""
    twins = len({position(r) for r in rows if r.long_name == long_name})
    return _no_twin_message(path, name, split_ordinal(name)[0], twins)


def _no_twin_message(path: str, name: str, wanted: str, held: int) -> str:
    return (f"no {name} in {path} in the latest scored run"
            f" - it holds {held} function(s) named {wanted!r}")


class BriefMark(NamedTuple):
    """The mark that judges one function: its value (None when no mark does),
    the key it is read under, and that key's name when a signature edit
    carried the mark to the function."""
    value: float | None
    key: tuple[str, str] | None
    carried_from: str | None


_NO_MARK = BriefMark(None, None, None)


def _brief_mark(entries: list | None, key: tuple[str, str], rows: list,
                proved: bool) -> BriefMark:
    """The committed mark keys.resolve names for KEY: its own key's mark, or
    the one a signature edit carried to it from another key, asked against
    ROWS, KEY's file in the run read. No mark when the repo carries no marks
    file or no mark carries. A marks file that does not prove its key identity
    (PROVED false) carries nothing: KEY reads its own mark alone."""
    if entries is None:
        return _NO_MARK
    index = keys.MarkIndex(entries)
    own = index.mark(key)
    if own is not None or not proved:
        return BriefMark(own, key, None)
    old = _carried_key(key, rows, index.keys())
    return _NO_MARK if old is None else BriefMark(index.mark(old), old, old[1])


def _carried_key(key: tuple[str, str], rows: list,
                 marks: Collection[tuple[str, str]]) -> tuple[str, str] | None:
    """The key of the mark keys.resolve carries to KEY from MARKS, or None.
    The answer turns only on the keys of KEY's bare name in ROWS, so nothing
    else is keyed, and a name `_name_keys` cannot key carries nothing. An
    anonymous function never carries."""
    name = _carry_name(key[1])
    held = _name_keys(key[0], name, rows) if name else None
    if held is None:
        return None
    answer = keys.resolve(key, held, marks)
    return answer.old_key if isinstance(answer, keys.Carry) else None


def _name_keys(path: str, name: str, rows: list) -> set[tuple[str, str]] | None:
    """The keys PATH holds under the bare NAME, keyed from those ROWS alone.
    None when a legacy same-line collision among them hides which keys they
    are: the carry is then unresolvable, so the collision is neither keyed nor
    refused here, and only a read of the colliding name itself refuses."""
    kin = [r for r in rows if _carry_name(r.long_name) == name]
    if keys.ambiguous_groups(kin, legacy_only=True):
        return None
    return {(path, n) for n in key_names(kin).values()}


def _carry_name(name: str) -> str:
    """The bare name a key or long NAME carries a mark under, its twin ordinal
    cut; "" for an anonymous function."""
    return keys.bare_name(keys.split_ordinal(name)[0])


def carried_text(carried_from: str | None) -> str:
    """What brief and explain print after a carried mark: the key it was
    recorded under. "" for a mark under the function's own key."""
    return "" if carried_from is None else f" (carried from {carried_from})"


def _brief_churn(churn: dict, path: str) -> dict | None:
    c = churn.get(path)
    return None if c is None else {"commits": c.commits, "authors": c.authors,
                                   "weight": c.weight}


def _brief_coupling(ranked: list, path: str) -> list[dict]:
    """This file's partners, cut out of the ranking every path in a batch shares.
    A partner is a test by the rule init and doctor read, directory or runner
    naming convention, so x_test.go counts and tools/test_deploy.sh does not."""
    from ..universe import is_test_file

    return packet.coupling_partners(ranked, path, is_test_file)


def _brief_twins(loader, row) -> list[dict]:
    from ..dup import twins_in

    return packet.with_contained(twins_in(loader.twin_index(), row, loader.source(row.path),
                                          loader.scored_file(row.path)))


class _BriefLoader:
    """Everything a packet reads that is not about one function, read once.

    A batch of N packets asked git for the same churn window N times, split the
    same file texts N times and reopened the same scored file per packet. Each
    read here happens on first use and is answered from memory afterwards, keyed
    by what actually invalidates it — the path — never by which packet asked.
    """

    def __init__(self, root: Path, cfg, store, latest: dict, shallow: bool | None = None) -> None:
        """`shallow` is the command's one answer to whether this clone holds its
        whole history; None only for a loader no command built."""
        self.root = root
        self.cfg = cfg
        self.store = store
        self.latest = latest
        self.shallow = shallow
        self.unmeasured_scopes = _run_unmeasured_scopes(cfg, latest)
        self._whole_repo: dict = {}
        self._scored_files: dict = {}
        self._file_keys: dict = {}
        self._attempts: dict = {}
        self._texts: dict = {}

    def _once(self, key: str, build):
        """The one read behind `key`, kept for every packet after the first."""
        if key not in self._whole_repo:
            self._whole_repo[key] = build()
        return self._whole_repo[key]

    def rows(self) -> list:
        return self._once("rows", lambda: self.store.read_rows(self.latest["id"]))

    def twin_index(self):
        """The run's shingle index, fetched once for the whole batch.

        The store keeps one per run, and inventory and coverage store it as they
        record the run. verify does not, to keep the commit gate off that cost,
        so on a verify run the first packet builds it from every scored file and
        stores it, paying more than a packet did before the index existed. Every
        later packet, in this process or another, shingles its own function and
        looks the rest up. Built at
        dup.STORED_MIN_LINES, the only threshold brief asks at and the only one
        the store is ever handed.
        """
        return self._once("twin_index",
                          lambda: self.store.twin_index(self.latest["id"], self._build_twin_index))

    def _build_twin_index(self):
        from ..dup import STORED_MIN_LINES, function_index

        rows = self.rows()
        # the texts go straight into the build and die with it: a batch holds
        # one file's text per packet, never the repo's
        return function_index(rows, _load_sources(self.root, {r.path for r in rows}),
                              STORED_MIN_LINES)

    def source(self, path: str) -> str | None:
        """One file's text, read the first time a packet asks for it.

        Never the whole repo: a packet shows its own function and its twins come
        from the stored index. A path that is not a file reads as None."""
        if path not in self._texts:
            self._texts[path] = _load_sources(self.root, {path}).get(path)
        return self._texts[path]

    def churn(self) -> dict:
        return self._once("churn",
                          lambda: load_churn(self.root, self.cfg.churn_window_months))

    def coupling(self) -> list:
        """Every co-change pair in the window, ranked before any per-path cut."""
        return self._once("coupling", self._rank_coupling)

    def _rank_coupling(self) -> list:
        from ..coupling_cache import load_coupling

        return load_coupling(self.root, self.cfg.churn_window_months, ls_files(self.root))

    def uncovered(self):
        return self._once("uncovered", lambda: load_uncovered(self.root, self.cfg))

    def head(self) -> str:
        return self._once("head", lambda: head_commit(self.root))

    def freshness(self) -> RunFreshness:
        """One content compare of the run's record for a whole batch."""
        return self._once("freshness",
                          lambda: run_freshness(self.root, self.store, self.latest))

    def versions(self) -> dict:
        return self._once("versions", _brief_versions)

    def scored_file(self, path: str) -> list:
        """One file's rows, each judged against today's ceiling for its scope."""
        if path not in self._scored_files:
            stored = self.store.read_scored_file(self.latest["id"], path)
            self._scored_files[path] = _judged_today(stored, self.cfg, lambda _path: stored)
        return self._scored_files[path]

    def key(self, row) -> tuple[str, str]:
        """The row's ratchet key, counted over the whole file it lives in.

        Cached per path beside the rows it is built from: a batch of packets
        about one file would otherwise recount its ordinals per packet.
        """
        if row.path not in self._file_keys:
            self._file_keys[row.path] = key_names(self.scored_file(row.path),
                                                  run_id=self.latest["id"])
        return key_of(self._file_keys[row.path], row)

    def mark(self, row) -> BriefMark:
        """The mark that judges the row's function. The marks are read once per
        batch, and legacy identity is proved for the row's own file, the only
        file whose mark a packet reads."""
        entries = self._once("marks", lambda: _ratchet_entries(self.root, self.cfg))
        version = self._once(f"marks-proof:{row.path}",
                             lambda: _ratchet_key_version(self.root, self.cfg,
                                                          lambda: self.scored_file(row.path),
                                                          self.store, entries))
        return _brief_mark(entries, self.key(row), self.scored_file(row.path), version != 0)

    def mark_age(self, mark: BriefMark) -> int | None:
        """How long the mark has stood, under the key it was recorded under, so
        a carried mark's age is ratchet report's for its old key. No mark, no
        history read: reading the ratchet file's git log is a spawn, and an
        unmarked function owes none."""
        if mark.value is None:
            return None
        return packet.mark_age_days(self._once("mark_events", self._read_mark_events), mark.key)

    def _read_mark_events(self) -> list:
        """The mark events off the marks file's whole history, renames
        included, read once per batch: the ages ratchet report gives."""
        from ..marks_history import marks_history
        from ..ratchet_report import mark_events

        return mark_events(marks_history(self.root, self.cfg.ratchet_file))

    def attempts(self, row) -> list:
        key = self.key(row)
        if key not in self._attempts:
            self._attempts.update(self.store.attempts_for([key], self.names))
        return self._attempts[key]

    def prime_attempts(self, rows: list) -> None:
        """One query for a whole batch's claims, before the packets ask one by one."""
        self._attempts.update(
            self.store.attempts_for([self.key(r) for r in rows], self.names))

    def names(self, path: str) -> set[str]:
        """Every long_name the run holds in PATH, which a claim pairs against."""
        return {r.long_name for r in self.scored_file(path)}

    def record_fields(self) -> tuple[dict, tuple[str, ...]]:
        """Stored extender fields and sorted names for this run, read once per batch."""
        return self._once("record_fields", self._read_record_fields)

    def _read_record_fields(self) -> tuple[dict, tuple[str, ...]]:
        read = getattr(self.store, "read_fields", None)
        values = read(self.latest["id"]) if read is not None else {}
        return values, tail_field_names(values)


def _brief_versions() -> dict:
    """What produced these numbers. doctor already assembles the tool block, so
    a packet and a doctor report name the same three strings."""
    from .admin import _version_report

    return _version_report()


def _row_ceiling(cfg, row) -> int:
    return cfg.ceiling_of(row.scope)


def _packet_scope(cfg, row) -> str:
    """The scope that OWNS the path, which is what routes a lane and a scoped
    test command. The scored row's scope is the fallback, for a path no
    [[scope]] claims by prefix.

    universe's rule, the one that also set row.scope when the run scored this
    file: the deepest declared path whose languages claim the extension too.
    Asked with the extension arm open it answered `b` for a nested path the
    scored row put in `a`, so one packet named the deeper scope's lane and test
    command beside the shallower scope's ceiling.
    """
    from ..universe import owning_scope, scope_matchers

    return owning_scope(row.path, scope_matchers(cfg.scopes)) or row.scope


def _scope_config(cfg, name: str):
    return next((s for s in cfg.scopes if s.name == name), None)


def _packet_gate(loader, row, mark: BriefMark) -> dict:
    cfg = loader.cfg
    return packet.gate_rule(
        ceiling=_row_ceiling(cfg, row), mark=mark.value,
        mark_age_days=loader.mark_age(mark),
        diff_uncovered_max=cfg.diff_uncovered_max,
        ccn_max=cfg.ccn_max_of(row.scope),
        coverage_min=cfg.coverage_min_of(row.scope),
        crap_goal=cfg.crap_goal_of(row.scope),
        ccn_goal=cfg.ccn_goal_of(row.scope),
        coverage_goal=cfg.coverage_goal_of(row.scope),
    )


def _packet_commands(cfg, row, scope: str) -> dict:
    scoped = bool(dict(cfg.scoped_tests).get(scope))
    step = bool(dict(cfg.step_coverage).get(scope))
    return packet.commands(row.path, scoped,
                           f"no [crapkit.scoped_tests] template for scope {scope!r}",
                           step=step)


def _packet_context(loader, row, rows: list, mark: BriefMark) -> dict:
    """What the packet ADDED around the brief: the function's own text, the rest
    of its file, the rule it will be judged by, the lane that measures it, its
    history of attempts, and the commands to run next."""
    cfg = loader.cfg
    scope = _packet_scope(cfg, row)
    lane = packet.lane_for(scope, cfg.visible_lanes)
    reader = None if lane is None or scope in cfg.coverage_optional_scopes else lane.parser
    return {
        "source": packet.function_source(loader.source(row.path), row.start, row.end),
        "file_functions": packet.file_functions(rows, loader.unmeasured_scopes),
        "file_totals": packet.file_totals(rows, cfg.scope_targets, cfg.target),
        "gate_rule": _packet_gate(loader, row, mark),
        "lane": packet.lane_record(lane, loader.uncovered().verdicts()),
        **loader.freshness().fields(),
        "shallow": loader.shallow,
        "versions": packet.versions_block(loader.versions(), row.path, reader),
        "commands": _packet_commands(cfg, row, scope),
        "attempts": loader.attempts(row),
        "regrowth": packet.regrowth(loader.store.function_history(*loader.key(row))),
        "params": packet.params(row.long_name),
        "notes": packet.notes(cfg, _scope_config(cfg, scope)),
    }


def _brief_packet(loader, row) -> dict:
    """One function's whole start-editing context.

    Every field `brief --json` published before is here unchanged; the rest is
    what a session used to open the file, the config and the store to work out.

    `remedy` and the two estimates are promoted out of `scored` and out of
    `next-item`: they are what the session decides on, and reading one of them
    off a nested object while the queue published it at the top made the two
    payloads look like different answers.
    """
    rows = loader.scored_file(row.path)
    ceiling = _row_ceiling(loader.cfg, row)
    # the handle first: a legacy-twin refusal names the run before any mark is read
    handle = keys.handles(rows, run_id=loader.latest["id"])[lookup(row)]
    mark = loader.mark(row)
    pub = published_coverage(row, loader.unmeasured_scopes)
    scored = {**dict(zip(EXPORT_COLUMNS, export_values(row))), "cov": pub.cov, "remedy": pub.remedy}
    out = {
        "run_id": loader.latest["id"], "commit": loader.latest["commit"],
        "path": row.path, "function": row.long_name,
        "handle": handle,
        "scored": scored,
        "target": ceiling,
        "remedy": pub.remedy,
        **packet.budget(row, ceiling, unmeasured=pub.unmeasured),
        "unmeasured": pub.unmeasured,
        "ratchet_mark": mark.value,
        "carried_from": mark.carried_from,
        "churn": _brief_churn(loader.churn(), row.path),
        "coupling": _brief_coupling(loader.coupling(), row.path),
        "duplication_twins": _brief_twins(loader, row),
        **_uncovered_fields(loader.uncovered(), row),
        **_packet_context(loader, row, rows, mark),
    }
    fields = _fields_for_row(row, *loader.record_fields())
    if fields is not None:
        out["fields"] = fields
    return out


def _mark_text(out: dict) -> str:
    mark = out["ratchet_mark"]
    return "none" if mark is None else f"{mark:.4f}{carried_text(out['carried_from'])}"


def _churn_text(churn: dict | None) -> str:
    if churn is None:
        return "none in the window"
    return f"{churn['commits']} commits / {churn['authors']} authors"


def _brief_lines_text(out: dict) -> str:
    """null lines print their note; an empty list is a covered function, and says so."""
    lines = out["uncovered_lines"]
    if lines is None:
        return out["uncovered_lines_note"]
    return ", ".join(str(n) for n in lines) or "none"


def _print_brief_neighbours(out: dict) -> None:
    for t in out["duplication_twins"]:
        print(f"  twin {t['similarity']:.0%}  {t['path']}:{t['start']}  {t['long_name']}")
    for c in out["coupling"]:
        print(f"  co-changes {c['confidence']:.0%} ({c['support']}x)  {c['path']}")


def _fmt_limit(value) -> str:
    return f"{value:g}" if isinstance(value, float) else str(value)


def _threshold_group(rule: dict, spec: tuple[tuple[str, str], ...]) -> str:
    return ", ".join(f"{k} {_fmt_limit(rule[k])}{unit}"
                     for k, unit in spec if rule.get(k) is not None)


def _print_brief_thresholds(rule: dict) -> None:
    limits = _threshold_group(rule, (("ccn_max", ""), ("coverage_min", "%")))
    goals = _threshold_group(rule, (("crap_goal", ""), ("ccn_goal", ""), ("coverage_goal", "%")))
    parts = [p for p in (f"limits: {limits}" if limits else "",
                         f"goals: {goals}" if goals else "") if p]
    if parts:
        print("  " + "  ".join(parts))


def _print_brief_context(out: dict) -> None:
    """The packet fields a human at a terminal still wants: what else is in the
    file, what the gate will hold this function to, and the command to run."""
    totals = out["file_totals"]
    lane = out["lane"]
    print(f"  file: {totals['functions']} function(s), {totals['over_target']} over "
          f"ceiling, crap load {totals['crap_load']}")
    print(f"  gate ceiling {out['gate_rule']['ceiling']}  "
          f"lane {lane['name'] if lane else 'none'}  ->  {out['commands']['gate']}")
    _print_brief_thresholds(out["gate_rule"])


def _cov_word(out: dict) -> str:
    """The coverage a reader at a terminal sees: a percentage with its criterion
    on a measured row (or a not-recorded note when an older crapkit stored the
    run), a bare percentage on untested or excluded rows, or `not measured`."""
    if out["unmeasured"]:
        return "not measured"
    scored = out["scored"]
    pct = f"{scored['cov']:.0%}"
    if scored["flag"] != "measured":
        return pct
    crit = scored["criterion"]
    if crit is not None:
        return f"{pct} ({crit})"
    return (f"{pct} (criterion not recorded: an older crapkit stored run "
            f"{out['run_id']}; run {console_script()} coverage)")


def _print_brief(as_json: bool, out: dict) -> None:
    if as_json:
        _print_json(out)
        return
    s = out["scored"]
    print(f"{out['path']}:{s['start']}  {out['function']}")
    print(f"  ccn {s['ccn']} (cognitive {s['cognitive']})  cov {_cov_word(out)}  "
          f"crap {s['crap']:.1f} vs ceiling {out['target']}  -> {s['remedy']}")
    print(f"  mark {_mark_text(out)}  churn {_churn_text(out['churn'])}")
    print(f"  uncovered lines: {_brief_lines_text(out)}")
    _print_brief_neighbours(out)
    _print_brief_context(out)


def _resolve_batch(requested: int) -> int:
    if requested < 1:
        raise ConfigError(f"brief --batch must be >= 1, got {requested}")
    return requested


def _batch_rows(loader, count: int) -> tuple[list, int]:
    """The top N actionable queue items, admitted exactly as next-item admits
    them, and how many rows an open claim hid.

    The claim filter is next-item's own: a function one session holds under
    `next-item --claim` is not handed to another session inside a packet.
    """
    run_id = loader.latest["id"]
    scored = _judged_today(loader.store.read_scored(run_id, min_ccn=_pushdown_floor(loader.cfg)),
                           loader.cfg, loader.scored_file)
    thresholds, tiers = _row_tiers(scored, loader.cfg)
    ranked, _ = _next_ranked(scored, admission(loader.churn(), loader.cfg.worklist_floor),
                             tiered=thresholds.active, tiers=tiers)
    ranked, skipped_claimed = _unclaimed(loader.store, ranked, _Handles(loader.store, run_id))
    return _actionable(ranked, tiers)[:count], skipped_claimed


def _brief_batch(loader, count: int) -> dict:
    """N start-editing packets out of ONE process.

    A session that briefs its whole batch one command at a time pays for the
    store, the config, the churn window, the git log and every file text once
    per function. Here they are read once and every packet is cut from them.

    `skipped_claimed` appears only when a claim hid something, as on next-item,
    so a store nobody claims in emits the payload it always did.
    """
    rows, skipped_claimed = _batch_rows(loader, count)
    loader.prime_attempts(rows)
    out = {"run_id": loader.latest["id"], "commit": loader.latest["commit"],
           **loader.freshness().envelope(), "shallow": loader.shallow,
           "packets": [_brief_packet(loader, row) for row in rows]}
    if skipped_claimed:
        out["skipped_claimed"] = skipped_claimed
    return out


def _brief_target(args: argparse.Namespace) -> tuple[str, str]:
    """PATH and NAME, which only --batch may leave out."""
    if not args.path or not args.name:
        raise CrapkitError("brief needs PATH NAME - the path and function next-item "
                           "printed - or --batch N for the top N queue items")
    return args.path, args.name


def cmd_brief(args: argparse.Namespace) -> int:
    """One call for everything a burn-down session opens a file already knowing."""
    root = _command_root(args.repo)
    cfg = _load_repo_config(root)
    _lane_lint_pointer(root, cfg)
    store, latest = _scored_store(root)
    loader = _BriefLoader(root, cfg, store, latest, shallow_checkout(root))
    _warn_shallow(loader.shallow, "churn counts and mark ages")
    if args.batch is not None:
        out = _brief_batch(loader, _resolve_batch(args.batch))
        _warn_unknown_freshness(loader.freshness(), latest)
        _print_json(out)
        return 0
    path, name = _brief_target(args)
    path = _repo_relative(path, root, _stand(args.repo))  # said from where the user stands
    row = _pick_function(path, loader.scored_file(path), name, latest["id"])
    out = _brief_packet(loader, row)
    _warn_unknown_freshness(loader.freshness(), latest)
    _print_brief(args.json, out)
    return 0


def _resolve_top(requested: int | None, cfg) -> int:
    top = requested if requested is not None else cfg.worklist_top
    if top < 1:
        raise ConfigError(f"worklist top must be >= 1, got {top}")
    return top


def _unknown_freshness_warning(fresh: RunFreshness, latest: dict) -> str:
    """The stderr line when crapkit cannot tell whether scored files moved:
    either git failed reading the tree or the run recorded no content.

    An inventory-only run never scored files and records no content by design;
    `_worklist_next` already points the user at `coverage`.
    """
    if fresh.changed is not None:
        return ""
    refresh = f"`{_self()} {packet.REFRESH}`"
    if fresh.unread:
        return (f"warning: cannot tell which files changed since run {latest['id']} "
                f"scored them, because git failed: {fresh.unread} - fix what git "
                f"reports, then rerun {refresh}")
    if latest.get("kind") == "inventory":
        return ""
    return (f"warning: cannot tell which files changed since run {latest['id']} "
            f"scored them, because the run recorded no content - rerun {refresh}")


def _warn_unknown_freshness(fresh: RunFreshness, latest: dict) -> None:
    """Emit the unknown-freshness stderr line on text and JSON commands alike."""
    line = _unknown_freshness_warning(fresh, latest)
    if line:
        print(line, file=sys.stderr)


def _stale_warning(fresh: RunFreshness, as_json: bool, latest: dict) -> None:
    """Plain worklist warns on changed files and unknown freshness; --json
    warns only on unknown freshness, whose cause JSON does not carry."""
    if as_json:
        _warn_unknown_freshness(fresh, latest)
        return
    for line in _freshness_warnings(fresh, latest):
        print(line, file=sys.stderr)


def _freshness_warnings(fresh: RunFreshness, latest: dict) -> list[str]:
    """One line when scored files changed since the run, or when crapkit
    cannot tell (git failed, or the run recorded no content)."""
    if fresh.changed is None:
        line = _unknown_freshness_warning(fresh, latest)
        return [line] if line else []
    if fresh.changed:
        return [f"warning: {len(fresh.changed)} file(s) changed since run {latest['id']} "
                f"scored them: {first_few(fresh.changed)} - rerun `{_self()} {packet.REFRESH}`"]
    return []


def _entry_json(e, unmeasured_scopes: Collection[str] = (),
                row_fields: Mapping[str, object] | None = None) -> dict:
    """One ranked row. `flag` and `remedy` are the run's verdict on it, so a
    caller can tell a wiring gap and a finished row from real work without a
    second call; `crap`, `cov` and `criterion` are the numbers behind that
    verdict. All five are null on an inventory-only run."""
    pub = published_coverage(e, unmeasured_scopes)
    out = {"scope": e.scope, "path": e.path, "function": e.long_name,
           "start": e.start, "end": e.end, "ccn": e.ccn, "ccn_std": e.ccn_std,
           "nloc": e.nloc, "commits": e.commits, "authors": e.authors,
           "weight": e.weight, "risk": e.risk, "flag": e.flag, "remedy": pub.remedy,
           "tier": e.tier, "tier_reason": e.tier_reason,
           "crap": e.crap, "cov": pub.cov, "criterion": e.criterion,
           "ratchet_mark": e.ratchet_mark, "occurrence": e.occurrence, "handle": e.handle}
    if row_fields is not None:
        out["fields"] = dict(row_fields)
    return out


def _tier_marker(e) -> str:
    if e.tier == "goal" and e.tier_reason:
        return f"goal:{e.tier_reason}"
    if e.tier == "limit" and e.tier_reason in ("ccn_max", "coverage_min"):
        return f"limit:{e.tier_reason}"
    return ""


def _row_marker(e) -> str:
    """What the burn-down queue will do with this row, when that is not "hand it out".

    `no-lane` is a wiring gap next-item never ranks; `ok` is finished work the
    risk map still lists. Without them the two views read as contradicting each
    other on the same screen.
    """
    marks = []
    if e.flag == "no-lane":
        marks.append("no-lane")
    if e.remedy == "ok":
        marks.append("ok")
    tier_note = _tier_marker(e)
    if tier_note:
        marks.append(tier_note)
    return "  " + " ".join(marks) if marks else ""


def _worklist_payload(wl, latest: dict, cfg, fresh: RunFreshness,
                      batches: list | None, *,
                      run_fields: Mapping | None = None) -> dict:
    """The queue, plus `batches` when one was asked for.

    ADDED, never swapped in: a reader that wants active[] or stale off a batched
    call gets them, because the cut is a second view of the same queue.
    """
    unmeasured = _run_unmeasured_scopes(cfg, latest)
    names = tail_field_names(run_fields)
    payload = {
        "run_id": latest["id"], "commit": latest["commit"],
        **fresh.envelope(),
        "floor": cfg.worklist_floor, "churn_window_months": cfg.churn_window_months,
        "active": [_entry_json(e, unmeasured, _fields_for_row(e, run_fields, names))
                   for e in wl.active],
        # what the cap hid: distinct from the over-ceiling total `trend` carries
        "active_total": wl.active_total,
        "dormant_count": len(wl.dormant),
        "dormant_top": [_entry_json(e, unmeasured, _fields_for_row(e, run_fields, names))
                        for e in wl.dormant[:10]],
    }
    if batches is not None:
        payload["batches"] = [_batch_json(b, unmeasured, run_fields, names) for b in batches]
    return payload


def _crap_text(crap: float | None) -> str:
    return "      -" if crap is None else f"{crap:>7.1f}"


def _cov_text(e, unmeasured_scopes: Collection[str] = ()) -> str:
    """A dash where no number was measured: an inventory-only run, and any
    unmeasured row whose cov publishes as null."""
    cov = published_coverage(e, unmeasured_scopes).cov
    return "   -" if cov is None else f"{cov:>4.0%}"


def _row_text(e, unmeasured_scopes: Collection[str] = ()) -> str:
    """One printed row: the rank, the two numbers the score is made of, the
    churn, the place, the name. `ccn_std` and `weight` stay in the JSON."""
    return (f"  risk {e.risk:>8.1f}  ccn {e.ccn:>3}  crap {_crap_text(e.crap)}  "
            f"cov {_cov_text(e, unmeasured_scopes)}  {e.commits:>3}c/{e.authors}a  "
            f"{e.path}:{e.start}  {e.long_name}{_row_marker(e)}")


def _cap_label(requested: int | None, top: int) -> str:
    """The knob that set the cap, so a reader knows which one raises it."""
    return f"--top {top}" if requested is not None else f"worklist_top {top}"


def _worklist_print(as_json: bool, wl, latest: dict, cfg, fresh: RunFreshness,
                    batches: list | None, cap: str, shallow: bool, root: Path,
                    run_fields: Mapping | None = None) -> None:
    """The plain table names no line, so only --json asks each visible lane
    whether its line numbers still hold (`lanes`)."""
    _stale_warning(fresh, as_json, latest)
    _warn_shallow(shallow, "churn counts")
    if as_json:
        _print_json({**_worklist_payload(wl, latest, cfg, fresh, batches,
                                         run_fields=run_fields),
                     "shallow": shallow, "lanes": lane_verdicts(root, cfg)})
        return
    print(f"worklist @ {latest['commit'][:11]} (run {latest['id']}, floor ccn>={cfg.worklist_floor}, "
          f"churn {cfg.churn_window_months}mo) - {len(wl.active)} of {wl.active_total} active "
          f"({cap}), {len(wl.dormant)} dormant")
    unmeasured = _run_unmeasured_scopes(cfg, latest)
    for e in wl.active:
        print(_row_text(e, unmeasured))
    _print_batches(batches)


def _print_next_step(as_json: bool, root: Path, cfg, latest: dict) -> None:
    if not as_json:
        print("\n".join(_worklist_next(root, cfg, latest)))


def _worklist_next(root: Path, cfg, latest: dict) -> list[str]:
    """The command to run after reading the map, and why when that is not plain.

    The README's first run is coverage, worklist, ratchet seed and verify.
    worklist was the one step that printed no next step, so a user who followed
    what crapkit printed stopped at the map with no mark signed. The order here
    is that path: a run next-item and seed can read, then a marks file, then
    the burn-down queue, whose `empty: true` is its own stop condition.
    """
    from ..store import is_trusted, untrusted_reason

    if not is_trusted(latest):
        return [f"run {latest['id']} is {untrusted_reason(latest)} and cannot serve as a "
                "baseline for next-item, ratchet seed or verify", f"-> next: {_self()} coverage"]
    if not (root / cfg.ratchet_file).is_file():
        return [f"no {cfg.ratchet_file} yet: seed marks each function over its ceiling at "
                "today's score, and from then on a mark may only fall",
                f"-> next: {_self()} ratchet seed"]
    return [f"-> next: {_self()} next-item"]


def _worklist_run(root: Path, store) -> dict:
    """The newest TRUSTED run, which is the run next-item ranks: one state, two
    commands.

    `kind != "inventory"` used to stand in for "scored", and it admitted the two
    runs trust refuses. A partial run measures a fraction of the suite and its
    CRAP is inflated to match; a failed verify's scores can come off a red tree.
    Either one ranked the queue while next-item picked its item off an older
    run, so the two commands answered one question differently.

    The fallback is the newest run with rows, for a repo that has only run
    `inventory`: next-item refuses that repo and a complexity-only ranking is
    still worth printing.

    The store is open by now, so the refusal names the run that is missing
    rather than the store: a store holding only hook runs used to read as
    `no snapshot` with `.crapkit/crap.sqlite` on disk.
    """
    from ..store import default_baseline, rowful_runs

    trusted = default_baseline(store)
    if trusted is not None:
        return trusted
    runs = rowful_runs(store)
    if runs:
        return runs[-1]
    raise CrapkitError(f"no run with rows in {root} - run `{_self()} coverage` first "
                       f"(or `{_self()} inventory` for complexity-only ranking, "
                       "with no coverage, flags or remedies)")


def cmd_worklist(args: argparse.Namespace) -> int:
    root = _command_root(args.repo)
    cfg = _load_repo_config(root)
    _lane_lint_pointer(root, cfg)
    scopes = _scope_names(cfg, args.scope)
    store = _open_store(root, first_command="coverage")
    latest = _worklist_run(root, store)
    top = _resolve_top(args.top, cfg)
    wl = _worklist_for(root, cfg, store, latest, top=top, scopes=scopes)
    batches = _worklist_batches(root, cfg, wl.active, args.batches)
    run_fields = store.read_fields(latest["id"]) if args.json else None
    _worklist_print(args.json, wl, latest, cfg,
                    run_freshness(root, store, latest), batches,
                    _cap_label(args.top, top), shallow_checkout(root), root, run_fields)
    _print_next_step(args.json, root, cfg, latest)
    return 0


def _worklist_for(root: Path, cfg, store, latest: dict, *, top: int, scopes: list) -> Worklist:
    """The ranked queue off one run, shaped once for the command and the report:
    the rows, the churn window, the run's verdicts and the committed marks."""
    run_id = latest["id"]
    # the same pushdown next-item uses: no rule can admit anything below it, and
    # anything above it might be over target, so those rows have to be read
    rows = store.read_rows(run_id, min_ccn=_pushdown_floor(cfg), scopes=scopes)
    wl = build_worklist(rows, load_churn(root, cfg.churn_window_months),
                        floor=cfg.worklist_floor, top=top,
                        marks=_worklist_marks(store, cfg, run_id, scopes),
                        ratchet=_worklist_ratchet(root, cfg, store, run_id, rows),
                        thresholds=thresholds_from_config(cfg))
    return _worklist_handles(wl, _Handles(store, run_id))


def _worklist_handles(wl: Worklist, handles: _Handles) -> Worklist:
    """Resolve printed entries against their whole file, including hidden rows."""
    active = [e._replace(handle=handles.of(e)) for e in wl.active]
    dormant = [e._replace(handle=handles.of(e)) for e in wl.dormant[:10]]
    return wl._replace(active=active, dormant=dormant + wl.dormant[10:])


def _worklist_ratchet(root: Path, cfg, store, run_id: int, rows: list) -> RatchetMarks:
    """The committed marks keyed for the run's rows, or nothing when the repo
    carries no marks file. The first mark under a key wins, as `keys.MarkIndex`
    answers every reader. A ROWS function whose signature edit carried a mark
    shows that mark, by `keys.carriers`, unless the marks file does not prove
    its key identity."""
    entries = _ratchet_entries(root, cfg)
    if not entries:
        return NO_RATCHET
    own = RatchetMarks(keys.MarkIndex(entries), store.twin_key_names(run_id))
    if _ratchet_key_version(root, cfg, lambda: store.read_rows(run_id), store, entries) == 0:
        return own
    carried = _carried_marks(store, run_id, own.marks, {r.path for r in rows if own.of(r) is None})
    return own._replace(marks={**_marks_by_key(own.marks), **carried}) if carried else own


def _carried_marks(store, run_id: int, index, unmarked: set[str]) -> dict:
    """The mark each function a signature edit carried one to shows, by
    keys.carriers over every function the run holds in the files of UNMARKED,
    the ranked rows whose own key holds no mark, that also hold a mark."""
    paths = unmarked & {key[0] for key in index.keys()}
    marks = [key for key in index.keys() if key[0] in paths]
    found = keys.carried_keys(_run_keys(store, run_id, paths), marks)
    return {carrier: index.mark(mark) for mark, carrier in found.items()}


def _run_keys(store, run_id: int, paths: set[str]) -> set[tuple[str, str]]:
    """Every (path, key name) the run holds in PATHS."""
    return {(path, name) for path in paths
            for name in key_names(store.read_positions(run_id, path), run_id=run_id).values()}


def _marks_by_key(index) -> dict:
    """The index as a plain map of key to mark, for a reader that adds keys."""
    return {key: index.mark(key) for key in index.keys()}


def _worklist_marks(store, cfg, run_id: int, scopes: list) -> Marks:
    """The run's verdict per function and score per row: what the floor may
    not hide, what each ranked row is, and the number it prints.

    Empty on an inventory-only run, which scored no remedy: a run with no
    verdict has no debt to protect from the floor and nothing to say about a
    row, and there the floor is the whole admission rule.
    """
    return store.read_marks(run_id, min_ccn=_pushdown_floor(cfg), scopes=scopes)


def _worklist_batches(root: Path, cfg, active: list, requested: int | None) -> list | None:
    """The split queue when --batches asked for one, else None — the flag adds a
    view of the queue, it does not replace the queue."""
    if requested is None:
        return None
    return _split_worklist(root, cfg, active, _resolve_batches(requested))


def _resolve_batches(requested: int) -> int:
    if requested < 1:
        raise ConfigError(f"worklist --batches must be >= 1, got {requested}")
    return requested


def _split_worklist(root: Path, cfg, active: list, count: int) -> list:
    """The active queue cut into collision-free batches, coupling included.

    BATCH_CONTAINMENT is the ranking's own default confidence, so the batch cut
    is a truncation of the cached total order rather than a question of its own.
    test_coupling_cache pins that equality; retune one and this goes back to a
    walk of its own.
    """
    from ..coupling_cache import load_coupling
    from ..worklist import BATCH_PAIR_LIMIT, split_batches

    pairs = load_coupling(root, cfg.churn_window_months, ls_files(root))
    return split_batches(active, pairs[:BATCH_PAIR_LIMIT], batches=count)


def _batch_json(b, unmeasured_scopes: Collection[str] = (),
                run_fields: Mapping | None = None,
                names: tuple[str, ...] = ()) -> dict:
    return {"files": b.files,
            "entries": [_entry_json(e, unmeasured_scopes, _fields_for_row(e, run_fields, names))
                        for e in b.entries]}


def _print_batches(batches: list | None) -> None:
    for i, b in enumerate(batches or [], 1):
        print(f"batch {i}: {len(b.entries)} items in {len(b.files)} files: {', '.join(b.files)}")
