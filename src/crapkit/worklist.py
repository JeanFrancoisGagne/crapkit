"""Ranked worklist, dormant-risk list, session claims and batch splitting. Pure.

Active = churned files ranked by scored complexity (CRAP once coverage lanes
exist; min-CCN until then) with a floor so trivial functions never appear.
Dormant = the same scoring over files with zero churn in the window, kept
separate so sleeping hazards are recorded without clogging the queue.

`Admission` is the one rule behind both this list and next-item's queue. It
answers a single question — is this row a candidate? — and the ceiling half of
the answer outranks the floor: debt over its ceiling is admissible at any ccn.

Shared admission, different views. This list ranks every candidate by risk,
finished rows and no-lane rows included, so it never empties and never hides a
hazard. next-item ranks by CRAP descending, drops what no lane measures, and
reports empty once nothing it ranks has work left. Each entry carries the run's
`flag` and `remedy` so a row says which view it belongs to, and its `crap` and
`cov`, because the ranking view of a CRAP scorer has to show the score.
"""
from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
import math
from types import MappingProxyType
from typing import NamedTuple

from .churn import FileChurn
from .invariants import check_worklist
from .snapshot import InventoryRow
from .keys import MarkIndex, claim_in_run, claim_key, key_names, key_of, lookup, position
from .score import over_ceiling


HOT_MIN_CCN = 3  # hot promotion reaches no lower than this, whatever the floor
RISK_PLACES = 4  # a risk is ccn x weight rounded to this many decimal places


def over_target_floor(min_ceiling: int) -> int:
    """The lowest ccn that can possibly score over `min_ceiling`.

    CRAP is ccn^2 * (1 - cov)^3 + ccn, worst at cov 0 where it is ccn^2 + ccn.
    A ccn whose worst case lands at or under the smallest ceiling in the config
    can never be debt, whatever its coverage; every larger ccn can.
    """
    if min_ceiling < 1:
        raise ValueError(f"ceiling must be >= 1, got {min_ceiling}")
    ccn = 1
    while ccn * ccn + ccn <= min_ceiling:
        ccn += 1
    return ccn


def sql_floor(floor: int, min_ceiling: int | None = None) -> int:
    """The lowest ccn any admission rule here can let through.

    A reader may leave everything below this in SQLite: no rule can admit it, so
    fetching it is pure cost. `min_ceiling` is the smallest ceiling the caller
    can score a row against, and None only for a caller that has no scored run
    to read a remedy from. Passing it is load-bearing: a floor of 5 pushed into
    a read hid every ccn-4 function at 0% coverage, and those score CRAP 20
    against a target of 6. Both queues pass it — the worklist left it out, and
    its rows were gone before the admission rule ever saw them.
    """
    reach = [floor, HOT_MIN_CCN]
    if min_ceiling is not None:
        reach.append(over_target_floor(min_ceiling))
    return min(reach)


_NO_CHURN = FileChurn(commits=0, authors=0)


class Admission(NamedTuple):
    """What counts as a queue candidate, bound to one run's churn.

    The worklist and next-item both ask this object, so the two can never drift
    on the floor, on hot promotion, or on debt — which is what let the worklist
    rank a function next-item was reporting as `below_floor`.
    """
    churn: dict[str, FileChurn]
    floor: int
    hot: float | None

    def of(self, path: str) -> FileChurn:
        return self.churn.get(path, _NO_CHURN)

    def admits(self, path: str, ccn: int, *, over_target: bool) -> bool:
        """Over-target debt is work at any complexity: a ccn-4 function at 0%
        coverage scores CRAP 20 against a ceiling of 6. The floor and the hot
        promotion only ADD candidates the ceiling did not catch; neither may
        veto a function that is already over its ceiling.
        """
        if over_target:
            return True
        if self.hot is not None and self.of(path).weight >= self.hot and ccn >= HOT_MIN_CCN:
            return True  # hot simple code: the floor must not hide it
        return ccn >= self.floor


def admission(churn: dict[str, FileChurn], floor: int) -> Admission:
    return Admission(churn, floor, _hot_threshold(churn))


class WorklistEntry(NamedTuple):
    scope: str
    path: str
    long_name: str
    start: int
    end: int
    ccn: int
    ccn_std: int
    nloc: int
    commits: int
    authors: int
    weight: float
    risk: float  # ccn x recency-weighted churn: the composite hotspot rank
    # The scoring run's verdict on this row, so the risk map can say which of
    # its rows the burn-down queue will never hand out and which are finished,
    # and the score and coverage behind that verdict. All four None on an
    # inventory-only run, which scored nothing to report.
    flag: str | None = None
    remedy: str | None = None
    crap: float | None = None
    cov: float | None = None
    # The committed mark on this function, or None: unmarked, or no marks file.
    # An untouched marked function and a fresh one read the same without it.
    ratchet_mark: float | None = None
    occurrence: int = 0
    handle: str | None = None
    criterion: str | None = None
    tier: str | None = None
    tier_reason: str | None = None


_NO_COVERAGE_FLAGS = frozenset(("cc-only", "excluded", "no-lane"))
_THRESHOLD_KEYS = ("ccn_max", "coverage_min", "crap_goal", "ccn_goal", "coverage_goal")


def _no_threshold(_scope: str):
    return None


class Thresholds(NamedTuple):
    """Per-scope hard limits and steering goals for queue admission and ranking."""
    ccn_max_of: Callable[[str], int | None] = _no_threshold
    coverage_min_of: Callable[[str], float | None] = _no_threshold
    crap_goal_of: Callable[[str], float | None] = _no_threshold
    ccn_goal_of: Callable[[str], int | None] = _no_threshold
    coverage_goal_of: Callable[[str], float | None] = _no_threshold
    active: bool = False


NO_THRESHOLDS = Thresholds()


def _has_threshold(cfg) -> bool:
    holders = (cfg, *getattr(cfg, "scopes", ()))
    return any(getattr(h, key, None) is not None for h in holders for key in _THRESHOLD_KEYS)


def thresholds_from_config(cfg) -> Thresholds:
    """Extract per-scope threshold lookups from Config, or NO_THRESHOLDS when none are set."""
    if not _has_threshold(cfg):
        return NO_THRESHOLDS
    return Thresholds(
        ccn_max_of=cfg.ccn_max_of, coverage_min_of=cfg.coverage_min_of,
        crap_goal_of=cfg.crap_goal_of, ccn_goal_of=cfg.ccn_goal_of,
        coverage_goal_of=cfg.coverage_goal_of, active=True,
    )


def _scope_misses_goal(pct: float | None, goal: float | None) -> bool:
    return pct is not None and goal is not None and pct + 1e-9 < goal


def below_coverage_goal(scope_cov: Mapping[str, float | None],
                        thresholds: Thresholds) -> frozenset[str]:
    """Scopes whose measured aggregate coverage % falls below their coverage_goal."""
    if not thresholds.active:
        return frozenset()
    return frozenset(
        scope for scope, pct in scope_cov.items()
        if _scope_misses_goal(pct, thresholds.coverage_goal_of(scope))
    )


def _measured_cov_below(cov: float | None, flag: str | None, limit: float | None) -> bool:
    if limit is None or cov is None or flag in _NO_COVERAGE_FLAGS:
        return False
    return cov * 100.0 + 1e-9 < limit


def _limit_reason(scope: str, ccn: int, cov: float | None, flag: str | None,
                  remedy: str | None, thresholds: Thresholds) -> str | None:
    if remedy not in (None, "ok"):
        return "target"
    ccn_max = thresholds.ccn_max_of(scope)
    if ccn_max is not None and ccn > ccn_max:
        return "ccn_max"
    if _measured_cov_below(cov, flag, thresholds.coverage_min_of(scope)):
        return "coverage_min"
    return None


def _over_crap_goal(crap: float | None, goal: float | None) -> bool:
    return goal is not None and crap is not None and over_ceiling(crap, goal)


def _over_ccn_goal(ccn: int, goal: int | None) -> bool:
    return goal is not None and ccn > goal


def _goal_reason(scope: str, ccn: int, crap: float | None, cov: float | None,
                 flag: str | None, thresholds: Thresholds,
                 low_cov_scopes: Collection[str]) -> str | None:
    if _over_crap_goal(crap, thresholds.crap_goal_of(scope)):
        return "crap_goal"
    if _over_ccn_goal(ccn, thresholds.ccn_goal_of(scope)):
        return "ccn_goal"
    if scope in low_cov_scopes and _measured_cov_below(cov, flag, 100.0):
        return "coverage_goal"
    return None


def classify_row(scope: str, ccn: int, crap: float | None, cov: float | None,
                 flag: str | None, remedy: str | None, thresholds: Thresholds,
                 low_cov_scopes: Collection[str] = ()) -> tuple[str | None, str | None]:
    """Return (tier, tier_reason): hard limits first, then steering goals, else (None, None)."""
    limit = _limit_reason(scope, ccn, cov, flag, remedy, thresholds)
    if limit is not None:
        return "limit", limit
    if not thresholds.active:
        return None, None
    goal = _goal_reason(scope, ccn, crap, cov, flag, thresholds, low_cov_scopes)
    return ("goal", goal) if goal is not None else (None, None)


_NO_VERDICT = (None, None)
_NO_SCORE = (None, None, None)


class Marks(NamedTuple):
    """The verdict half of a scored run, as `SnapshotStore.read_marks` answers it.

    Verdicts and scores use full stored locations, keeping twins separate.
    Older callers can supply name-wide verdicts; the row lookup falls back
    to those only when a span has no verdict. Inventory runs leave both empty.
    """
    verdicts: Mapping[tuple, tuple]
    scores: Mapping[tuple, tuple]

    def verdict(self, r: InventoryRow) -> tuple:
        return self.verdicts.get(lookup(r),
                                 self.verdicts.get((r.path, r.long_name), _NO_VERDICT))

    def score(self, r: InventoryRow) -> tuple:
        raw = self.scores.get(lookup(r), _NO_SCORE)
        return raw if len(raw) == 3 else (*raw, None)


NO_MARKS = Marks(MappingProxyType({}), MappingProxyType({}))


class RatchetMarks(NamedTuple):
    """The committed marks, and the way a run's rows find theirs.

    `marks` is keyed the way the ratchet file keys them: `(path, key name)`,
    the bare long_name for a function alone under that name in its file and
    `name#N` for the Nth twin. `twin_keys` holds the key name of every twin by
    full location, `SnapshotStore.twin_key_names`; a row absent
    from it keys under its bare long_name. Read under the bare name, twin #2
    shows twin #1's mark, which is the mistake `brief` keys around too. The
    worklist reads `keys.MarkIndex`, so a key the file lists twice answers its
    first mark, as in `brief` and `explain`.
    """
    marks: MarkIndex | Mapping[tuple[str, str], float]
    twin_keys: Mapping[tuple, str]

    def of(self, r: InventoryRow) -> float | None:
        name = self.twin_keys.get(lookup(r), r.long_name)
        return self.marks.get((r.path, name))


NO_RATCHET = RatchetMarks(MarkIndex(()), MappingProxyType({}))


class Worklist(NamedTuple):
    active: list[WorklistEntry]  # ranked, capped at `top`
    dormant: list[WorklistEntry]
    active_total: int  # admitted active rows before the cap: what `top` hid


def _entry(r: InventoryRow, churn: FileChurn, marks: Marks, ratchet: RatchetMarks,
           tier: str | None = None, tier_reason: str | None = None) -> WorklistEntry:
    flag, remedy = marks.verdict(r)
    crap, cov, crit = marks.score(r)
    return WorklistEntry(
        scope=r.scope, path=r.path, long_name=r.long_name, start=r.start, end=r.end,
        ccn=r.ccn, ccn_std=r.ccn_std, nloc=r.nloc, commits=churn.commits, authors=churn.authors,
        weight=churn.weight, risk=round(r.ccn * churn.weight, RISK_PLACES),
        flag=flag, remedy=remedy, crap=crap, cov=cov,
        ratchet_mark=ratchet.of(r), occurrence=position(r)[1], criterion=crit,
        tier=tier, tier_reason=tier_reason,
    )


def _rank_key(e: WorklistEntry):
    # Composite hotspot rank; equal risk (e.g. weightless churn data) falls
    # back to the old ccn-then-commits order.
    return (-e.risk, -e.ccn, -e.commits, e.path, *position(e))


def _uncovered_impact(cov: float | None, nloc: int) -> float:
    return 0.0 if cov is None else round((1.0 - cov) * max(nloc, 1), RISK_PLACES)


def _tiered_rank_key(e: WorklistEntry):
    """Hard-limit tier first by risk, then goal tier by CRAP/uncovered impact, then healthy."""
    if e.tier == "limit":
        return (0, *_rank_key(e))
    if e.tier == "goal":
        crap_val = 0.0 if e.crap is None else round(e.crap, RISK_PLACES)
        return (1, -crap_val, -_uncovered_impact(e.cov, e.nloc), *_rank_key(e))
    return (2, *_rank_key(e))


def _marks_coverage_pct(rows: list[InventoryRow], marks: Marks) -> dict[str, float | None]:
    buckets: dict[str, list[float]] = {}
    for r in rows:
        flag = marks.verdict(r)[0]
        cov = marks.score(r)[1]
        if flag not in _NO_COVERAGE_FLAGS and cov is not None:
            buckets.setdefault(r.scope, []).append(cov)
    return {scope: round(100.0 * math.fsum(covs) / len(covs), 2)
            for scope, covs in buckets.items()}


def _hot_threshold(churn: dict[str, FileChurn]) -> float | None:
    """The 90th-percentile file weight: candidacy promotion for hot simple code.

    Applying the ccn floor before churn hides a heavily-edited simple file
    (Tornhill's ordering). Needs real weights and enough files to mean anything,
    and a spread: on a one-commit repo every file weighs 1.0, and the 90th
    percentile of equal weights is every file, which would promote the whole
    repo down to ccn 3.
    """
    weights = sorted(c.weight for c in churn.values() if c.weight > 0)
    if len(weights) < 5 or weights[0] == weights[-1]:
        return None
    return weights[int(0.9 * (len(weights) - 1))]


def _at_ceiling(scored, target: int, scope_targets: dict[str, int] | None) -> set:
    """Exact keys whose every scope measurement is at or under its ceiling."""
    ceilings = scope_targets or {}
    names = key_names(scored)
    present = {key_of(names, r) for r in scored}
    unfinished = {key_of(names, r) for r in scored
                  if _unfinished(r, ceilings.get(r.scope, target))}
    return present - unfinished


def _unfinished(row, ceiling: int) -> bool:
    """Unscored, or still over the ceiling."""
    return row.crap is None or over_ceiling(row.crap, ceiling)


def _finished_legacy(scored, done: set) -> set:
    """A claim with no exact identity can close only when all its twins finish."""
    names = key_names(scored)
    present = {(r.path, r.long_name) for r in scored}
    unfinished = {(r.path, r.long_name) for r in scored if key_of(names, r) not in done}
    return present - unfinished


def _claim_finished(claim: dict, done: set, legacy: set) -> bool:
    key = claim_key(claim)
    return key in done if key is not None else (claim["path"], claim["long_name"]) in legacy


def closable_claims(claims: list[dict], scored: list, *, target: int,
                    scope_targets: dict[str, int] | None, stale_commits: set[str]) -> list[int]:
    """Claim ids a verify may release, sorted.

    Two ways to be done, and no third: the function now scores at or under its
    scope ceiling, or the commit the claim was taken on is no longer an ancestor
    of HEAD (an amend or rebase took the session's tree with it). A function the
    run never scored keeps its claim — absence is not evidence of a fix. A claim
    taken before analysis version 11 on a nested def is judged on the def under
    the name this run gives it (keys.claim_in_run).
    """
    done = _at_ceiling(scored, target, scope_targets)
    legacy = _finished_legacy(scored, done)
    names_in = _names_by_path(scored)
    return sorted(c["id"] for c in claims
                  if _claim_finished(claim_in_run(c, names_in), done, legacy)
                  or c["commit"] in stale_commits)


def _names_by_path(scored):
    """Every long_name the run holds in a path, as `claim_in_run` asks for them."""
    names: dict[str, set[str]] = {}
    for r in scored:
        names.setdefault(r.path, set()).add(r.long_name)
    return lambda path: names.get(path, set())


def _low_cov_for(rows: list[InventoryRow], marks: Marks, thresholds: Thresholds) -> frozenset[str]:
    return below_coverage_goal(_marks_coverage_pct(rows, marks), thresholds) if thresholds.active else frozenset()


def _sort_entries(entries: list[WorklistEntry], tiered: bool) -> None:
    entries.sort(key=_tiered_rank_key if tiered else _rank_key)


def build_worklist(
    rows: list[InventoryRow],
    churn: dict[str, FileChurn],
    *,
    floor: int,
    top: int,
    marks: Marks = NO_MARKS,
    ratchet: RatchetMarks = NO_RATCHET,
    thresholds: Thresholds = NO_THRESHOLDS,
) -> Worklist:
    """The risk map: every admitted function, ranked, whatever its score.

    `marks` is the verdict per function and the score per row the same run
    scored — `SnapshotStore.read_marks`. `thresholds` supplies optional hard
    limits (`ccn_max`, `coverage_min`) and steering goals (`crap_goal`,
    `ccn_goal`, `coverage_goal`); when none are configured, admission and risk
    order stay unchanged.
    """
    if top < 1:
        raise ValueError(f"worklist top must be >= 1, got {top}")
    adm, low_cov = admission(churn, floor), _low_cov_for(rows, marks, thresholds)
    active, dormant, over = [], [], 0
    for r in rows:
        c = adm.of(r.path)
        flag, remedy = marks.verdict(r)
        crap, cov, _ = marks.score(r)
        over += remedy not in (None, "ok")
        tier, reason = classify_row(r.scope, r.ccn, crap, cov, flag, remedy, thresholds, low_cov)
        if not adm.admits(r.path, r.ccn, over_target=tier is not None):
            continue
        (active if c.commits > 0 else dormant).append(_entry(r, c, marks, ratchet, tier, reason))
    _sort_entries(active, thresholds.active)
    _sort_entries(dormant, thresholds.active)
    check_worklist(active, dormant, over, churn, tiered=thresholds.active)
    return Worklist(active=active[:top], dormant=dormant, active_total=len(active))


BATCH_CONTAINMENT = 0.5  # half of one file's commits also touch the other
BATCH_PAIR_LIMIT = 1000  # coupled pairs read; far more than worklist_top files can bind


class Batch(NamedTuple):
    files: list[str]
    entries: list[WorklistEntry]


def _find(rep: dict[str, str], f: str) -> str:
    while rep.get(f, f) != f:
        f = rep[f]
    return f


def _merge(rep: dict[str, str], a: str, b: str) -> None:
    ra, rb = _find(rep, a), _find(rep, b)
    if ra == rb:
        return
    lo, hi = sorted((ra, rb))
    rep[hi] = lo  # the lexically first path represents the group, whatever order pairs arrive in


def _coupling_groups(pairs: list[dict]) -> dict[str, str]:
    """file -> group representative, merging every pair at or above the threshold.

    Coupling is transitive here: a-b and b-c put all three in one batch. That is
    deliberate, and it is why the threshold is high — a chain of weak links would
    drag the whole repo into a single unit.
    """
    rep: dict[str, str] = {}
    for p in pairs:
        if p["confidence"] >= BATCH_CONTAINMENT:
            _merge(rep, *p["files"])
    return rep


def _unit_key(item) -> tuple:
    key, entries = item
    return (-_risk(entries), key)


def _units(active: list[WorklistEntry], rep: dict[str, str]) -> list[list[WorklistEntry]]:
    """Entries grouped by coupling group, largest summed risk first: what a batch takes whole.

    A unit weighs the risk of all its rows, which is the work a batch takes on
    with it. Ranked by its riskiest row, a file of many middling rows went out
    late, onto a batch that was already full.
    """
    groups: dict[str, list] = {}
    for e in active:
        groups.setdefault(_find(rep, e.path), []).append(e)
    return [entries for _, entries in sorted(groups.items(), key=_unit_key)]


def _risk(entries: list[WorklistEntry]) -> int:
    """The entries' summed risk in whole ten-thousandths, the places a risk is
    rounded to, so equal sums tie. Summed as floats, 0.7 + 0.1 is
    0.7999999999999999: of two batches holding 0.8 that one read as lighter,
    took the next unit from the emptier batch and broke the tie on files."""
    return sum(round(e.risk * 10 ** RISK_PLACES) for e in entries)


def _bin_key(entries: list[WorklistEntry]) -> tuple:
    """Least risk wins; on a tie the emptiest batch does, so a worklist whose
    risks all round to zero still spreads instead of piling into the first."""
    return (_risk(entries), len(entries))


def _empty_bins(n: int) -> list[list]:
    return [[] for _ in range(n)]


def _as_batch(entries: list[WorklistEntry]) -> Batch:
    return Batch(files=sorted({e.path for e in entries}),
                 entries=sorted(entries, key=_rank_key))


def _batch_key(b: Batch) -> tuple:
    return (-_risk(b.entries), b.files)


def split_batches(active: list[WorklistEntry], pairs: list[dict], *,
                  batches: int) -> list[Batch]:
    """The active worklist cut into at most `batches` sets of whole files.

    Two agents editing one file collide in the worktree whatever the ranking
    says, so a file is indivisible and so is a coupled group of files: the batch
    holds every entry from every file in the group. Units go to the lightest
    batch in order of their summed risk, largest first. That is LPT scheduling
    (longest processing time first), so the heaviest batch carries at most
    4/3 - 1/(3 * batches) times the heaviest batch of the best split (Graham
    1969). The split is a pure function of the worklist and the coupling pairs:
    same store, same history, same batches. Empty batches are dropped rather
    than handed to an agent.
    """
    if batches < 1:
        raise ValueError(f"batches must be >= 1, got {batches}")
    bins = _empty_bins(batches)
    for unit in _units(active, _coupling_groups(pairs)):
        min(bins, key=_bin_key).extend(unit)
    return sorted((_as_batch(b) for b in bins if b), key=_batch_key)
