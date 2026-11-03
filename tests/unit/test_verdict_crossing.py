"""The crossing set: a hand table from (baseline row, fresh row, marked,
touched) to what `verify.evaluate` finds, plus the probe's text line, the
damping rule, the exit order and the override grant on a crossing."""
from fractions import Fraction

import pytest

from accuracy.kit import exact

from crapkit import verify
from crapkit.cli import verifying
from crapkit.config import Lane
from crapkit.ratchet import RatchetEntry
from crapkit.score import ScoredRow
from crapkit.verify import Crossing, RatchetRegression, evaluate

PATH = "pkg/core.py"
NAME = "band( x )"


def row(crap, *, name=NAME, start=3, end=12, ccn=4, cov=1.0, scope="py", occurrence=0):
    return ScoredRow(scope, PATH, name, start, end, ccn, ccn, ccn, 8, 1, 1, cov, "measured",
                     crap, "add-tests", 0, occurrence)


def judge(base, fresh, *, marked=None, touched=False, drops=None, **more):
    return evaluate(fresh=[fresh], changed_ranges={PATH: [(5, 5)]} if touched else {},
                    ratchet=[RatchetEntry(PATH, NAME, marked)] if marked is not None else [],
                    baseline_failures=set(), fresh_failures=set(), target=6,
                    baseline_rows=[base] if base is not None else [], lane_drops=drops, **more)


# (case, baseline crap, fresh crap, mark, touched, crossings, unmarked over target)
HAND = [
    ("under, then over, untouched", 4.0, 13.2593, None, False, 1, 1),
    ("exactly at the ceiling, then over", 6.0, 6.0001, None, False, 1, 1),
    ("4-decimal tie with the ceiling counts as at", 6.00004, 6.5, None, False, 1, 1),
    ("over at the baseline stays standing debt", 6.5, 13.0, None, False, 0, 1),
    ("under, then at the ceiling", 4.0, 6.0, None, False, 0, 0),
    ("under, then over, touched: the gate's", 4.0, 13.2593, None, True, 0, 1),
    ("under, then over, marked: the ratchet's", 4.0, 13.2593, 20.0, False, 0, 0),
    ("no baseline row", None, 13.2593, None, False, 0, 1),
]


@pytest.mark.parametrize("case,before,after,mark,touched,crossings,unmarked", HAND,
                         ids=[case[0] for case in HAND])
def test_crossing_set_matches_the_hand_table(case, before, after, mark, touched, crossings, unmarked):
    base = None if before is None else row(before)
    verdict = judge(base, row(after), marked=mark, touched=touched)
    assert len(verdict.crossings) == crossings
    standing = verify.unmarked_over_ceiling([row(after)],
                                            [RatchetEntry(PATH, NAME, mark)] if mark else [], 6)
    assert len(standing) == unmarked
    if touched:
        assert [v.long_name for v in verdict.gate_violations] == [NAME]


def probe_crap() -> float:
    """ccn 4, one of six lines run: 4^2 x (5/6)^3 + 4."""
    return float(exact.crap(4, Fraction(1, 6)))


def test_probe_crap_is_the_formula_by_hand():
    assert round(probe_crap(), 4) == 13.2593 == round(4 ** 2 * (5 / 6) ** 3 + 4, 4)


def test_probe_crossing_carries_every_field_and_prints_one_line():
    verdict = judge(row(4.0), row(probe_crap(), cov=1 / 6), drops={"py": ("py", 3)})
    assert verdict.crossings == (Crossing(PATH, NAME, NAME, 3, 4.0, 13.2593, 4, 1 / 6, 3, "py"),)
    assert verify.exit_code(verdict) == 7 and not verdict.ok
    assert verify.text_lines(verdict) == [
        "  CROSSED crap 4.0 -> 13.3 ccn 4 cov 17% pkg/core.py:3 band( x ) "
        "(untouched; lane 'py' runs 3 fewer tests)"]
    item, = verify.finding_items(verdict)
    assert item == {"kind": "crossing", "fails": True, "exit_code": 7, "overridable": True,
                    "rule": "ceiling crossings", "dirty": False, "path": PATH, "long_name": NAME,
                    "key_name": NAME, "start": 3, "baseline_crap": 4.0, "crap": 13.2593, "ccn": 4,
                    "cov": 1 / 6, "tests_dropped": 3}


def test_a_lane_with_no_count_leaves_the_test_clause_out():
    verdict = judge(row(4.0), row(probe_crap(), cov=1 / 6), drops={"py": ("py", None)})
    assert verdict.crossings[0].tests_dropped is None
    assert verify.text_lines(verdict)[0].endswith("band( x ) (untouched)")


def test_a_dirty_file_flags_its_crossing():
    verdict = judge(row(4.0), row(13.0), dirty_paths={PATH})
    assert verdict.crossings[0].dirty
    assert verify.dirty_counts(verdict) == (0, 1)


def test_a_signature_edit_pairs_with_its_baseline_row():
    verdict = judge(row(4.0, name="band( )"), row(13.0))
    assert [(c.long_name, c.key_name, c.baseline_crap) for c in verdict.crossings] == [(NAME, NAME, 4.0)]


def test_a_crossing_on_a_twin_names_its_ordinal_key():
    base = [row(4.0, start=3, end=5), row(4.0, start=9, end=12)]
    fresh = [row(4.0, start=3, end=5), row(13.0, start=9, end=12)]
    verdict = evaluate(fresh=fresh, changed_ranges={}, ratchet=[], baseline_failures=set(),
                       fresh_failures=set(), target=6, baseline_rows=base)
    assert [(c.start, c.key_name) for c in verdict.crossings] == [(9, f"{NAME}#2")]


def test_a_scope_target_sets_the_ceiling():
    verdict = judge(row(7.0), row(9.0), scope_targets={"py": 8})
    assert [c.crap for c in verdict.crossings] == [9.0]


def test_no_baseline_rows_keep_existing_results():
    verdict = evaluate(fresh=[row(13.0)], changed_ranges={}, ratchet=[], baseline_failures=set(),
                       fresh_failures=set(), target=6)
    assert verdict.ok and verdict.crossings == ()


@pytest.mark.parametrize("beside,code", [
    ("gate", 6), ("new failure", 7), ("ratchet regression", 7), ("nothing", 7)])
def test_exit_order(beside, code):
    crossing = Crossing(PATH, NAME, NAME, 3, 4.0, 13.0, 4, 0.5)
    verdict = verify.settle_verdict(verify.Verdict.passing()._replace(crossings=(crossing,)))
    other = {"gate": {"gate_violations": [verify.GateViolation("a.py", "g( )", 1, 9, 0.0, 90.0, "x")]},
             "new failure": {"new_failures": ["tests/t.py::t"]},
             "ratchet regression": {"ratchet_regressions": [RatchetRegression("a.py", "r( )", 7.0, 8.0)]},
             "nothing": {}}[beside]
    assert verify.exit_code(verify.settle_verdict(verdict._replace(**other))) == code


def test_an_override_grants_a_crossing_only_verdict():
    crossing = Crossing(PATH, NAME, NAME, 3, 4.0, 13.0, 4, 0.5)
    verdict = verify.settle_verdict(verify.Verdict.passing()._replace(crossings=(crossing,)))
    assert verify.override_grants(verdict) == (crossing,)
    granted = verify.grant(verdict)
    assert granted.ok and granted.overridden == (crossing,) and not granted.crossings


def test_a_ratchet_regression_beside_refuses_the_override_and_is_named_alone():
    crossing = Crossing(PATH, NAME, NAME, 3, 4.0, 13.0, 4, 0.5)
    regression = RatchetRegression("a.py", "r( )", 7.0, 8.0)
    verdict = verify.settle_verdict(verify.Verdict.passing()._replace(
        crossings=(crossing,), ratchet_regressions=[regression]))
    assert verify.override_grants(verdict) == ()
    assert verify.override_refusal(verdict) == (
        "override refused: 1 ratchet regression (a.py r( ) 7.0 -> 8.0) never qualifies for an "
        "override; raise the mark by hand and commit it")


def test_sarif_writes_a_crossing_result_at_level_error():
    verdict = judge(row(4.0), row(13.0))
    result, = verify.sarif_results(verdict)
    assert result["ruleId"] == "crapkit/crossing" and result["level"] == "error"


def test_damping_drops_a_crossing_an_earlier_run_measured_over():
    verdict = judge(row(5.9), row(6.1))
    damped, lines = verify.damp_crossings(verdict, {(PATH, NAME): "run 1 @ 0123456789a"})
    assert damped.ok and damped.crossings == ()
    assert lines == [f"  NO CROSSING  {PATH}  {NAME}: crap 5.9 -> 6.1, but run 1 @ 0123456789a "
                     "measured it over its ceiling; a score that bounces is not a crossing"]


def test_damping_keeps_a_crossing_no_earlier_run_measured_over():
    verdict = judge(row(5.9), row(6.1))
    damped, lines = verify.damp_crossings(verdict, {(PATH, "other( )"): "run 1 @ 0123456789a"})
    assert damped is verdict and lines == [] and verify.exit_code(damped) == 7


# --- verify's seam: the baseline rows, the lane drops and the damping query -------------

class Store:
    """The two reads the crossing check makes of a store: its runs and a run's rows."""

    def __init__(self, runs, rows):
        self.runs, self.rows, self.read = runs, rows, []

    def list_runs(self):
        return self.runs

    def read_scored(self, run_id):
        self.read.append(run_id)
        return self.rows[run_id]


def run(run_id, commit, kind="coverage", ok=None):
    return {"id": run_id, "commit": commit, "kind": kind, "verdict_ok": ok, "lanes": {},
            "dirty": False, "tool_versions": {}}


class Config:
    target = 6
    scope_targets = {"py": 8}

    def ceiling_of(self, scope):
        return self.scope_targets.get(scope, self.target)


def test_the_baseline_rows_come_from_the_file_or_from_one_store_read():
    store = Store([], {4: [row(4.0)]})

    assert verifying._baseline_rows(store, {"id": None, "rows": [row(5.0)]}) == [row(5.0)]
    assert verifying._baseline_rows(store, {"id": 4}) == [row(4.0)] and store.read == [4]


def test_each_scope_takes_the_first_lane_that_covers_it_and_its_drop():
    lanes = [Lane("py", "pytest", "a.json", "coveragepy", ("py", "lib")),
             Lane("more", "pytest", "b.json", "coveragepy", ("py", "web"))]
    baseline = {"kind": "coverage", "lanes": {"py": {"tests_total": 4}, "more": {}}}
    provenance = {"py": {"tests_total": 1}, "more": {"tests_total": 9}}

    assert verifying._lane_drops(lanes, baseline, provenance) == {
        "py": ("py", 3), "lib": ("py", 3), "web": ("more", None)}


def test_a_trusted_run_of_either_commit_over_the_ceiling_damps():
    """A failed verify is not trusted; a run of a third commit is not asked."""
    runs = [run(1, "base"), run(2, "other"), run(3, "fresh", "verify", ok=False),
            run(4, "fresh", "verify", ok=True)]
    store = Store(runs, {1: [row(6.1, scope="core")], 4: [row(8.5, name="wide( )")]})

    assert verifying._over_before(store, Config(), ("fresh", "base")) == {
        (PATH, NAME): "run 1 @ base", (PATH, "wide( )"): "run 4 @ fresh"}
    assert store.read == [1, 4]


def test_damped_names_each_held_crossing_on_stderr(capsys):
    store = Store([run(1, "base")], {1: [row(6.1, scope="core")]})
    verdict = judge(row(5.9, scope="core"), row(6.2, scope="core"))

    damped = verifying._damped(store, Config(), verdict, ("fresh", "base"))

    assert damped.ok and verify.exit_code(damped) == 0
    assert capsys.readouterr().err == (f"  NO CROSSING  {PATH}  {NAME}: crap 5.9 -> 6.2, but run 1 @ "
                                       "base measured it over its ceiling; a score that bounces is "
                                       "not a crossing\n")


def test_damped_reads_no_run_when_nothing_crossed():
    store = Store([run(1, "base")], {})
    verdict = verify.Verdict.passing()

    assert verifying._damped(store, Config(), verdict, ("base",)) is verdict and store.read == []


def test_a_bounce_with_no_earlier_run_over_still_fails():
    """The baseline's commit measured 5.9 and the fresh commit 6.1, with no
    earlier run of either over 6: a bounce across two commits still fails."""
    store = Store([run(1, "base")], {1: [row(5.9, scope="core")]})
    verdict = judge(row(5.9, scope="core"), row(6.1, scope="core"))

    held = verifying._damped(store, Config(), verdict, ("fresh", "base"))

    assert verify.exit_code(held) == 7 and len(held.crossings) == 1


def test_legacy_same_line_twins_in_the_baseline_pair_with_nothing():
    """A run written before within-line positions holds two `(anonymous)` rows
    on one line with occurrence 0: no key tells them apart, so they never
    cross, and the rest of the baseline still pairs."""
    twins = [row(4.0, name="(anonymous)", start=7, end=7), row(4.0, name="(anonymous)", start=7, end=7)]
    fresh = [row(13.0, name="(anonymous)", start=7, end=7, occurrence=1), row(13.0)]
    verdict = evaluate(fresh=fresh, changed_ranges={}, ratchet=[], baseline_failures=set(),
                       fresh_failures=set(), target=6, baseline_rows=[*twins, row(4.0)])

    assert [c.long_name for c in verdict.crossings] == [NAME]
    store = Store([run(1, "base")], {1: [*twins, row(6.5, scope="core")]})
    assert verifying._over_before(store, Config(), ("base",)) == {(PATH, NAME): "run 1 @ base"}
