"""The coverage join, at the two places speed and correctness meet.

_finish builds a ScoredRow positionally, which is only safe while the inventory
row's fields ARE the scored row's first fields in the same order and cognitive
and occurrence trail both. That is a contract between two NamedTuples nothing else states,
so it is stated here.

The span join indexes each path's candidates by start line before searching,
because 91.5% of joinable rows hit a candidate declaring their exact start and
the scan behind them was 936,818 pairwise comparisons on the consumer repo. An index may
only ever be a faster route to the same winner, so the whole join is diffed
against the pre-index scan, kept verbatim below as its oracle.

Records score joins from line evidence enter the same candidate list, one set
per lane, and two lanes' evidence for one file is unioned on each span: hit
lines union across lanes, and the better single-lane figure floors the result.
"""
from array import array
import random

import pytest

from crapkit.score import FileEvidence, FnCoverage, ScoredRow, score_rows
from crapkit.snapshot import InventoryRow


def _fn(name, start, end, covered=2, total=4):
    return FnCoverage(name, start, end, True, total, covered)


def _row(path="src/a.ts", start=10, end=20, scope="src", ccn=8, cognitive=0):
    return InventoryRow(scope, path, f"{name_of(start)}( )", start, end,
                        ccn, ccn, ccn, 5, 1, 1, cognitive)


def name_of(start: int) -> str:
    return f"fn{start}"


LANE = {"src"}


# --- the field-order contract the positional build rests on ----------------

def test_the_inventory_row_is_the_scored_rows_prefix():
    inventory = InventoryRow._fields
    tail = ("cognitive", "occurrence", "inline_body")
    assert ScoredRow._fields[:len(inventory) - 3] == inventory[:-3]
    assert ScoredRow._fields[-5:-2] == inventory[-3:] == tail
    assert ScoredRow._fields[len(inventory) - 3:-5] == ("cov", "flag", "crap", "remedy")
    assert ScoredRow._fields[-2:] == ("cov_reason", "cov_floor")


def test_every_inventory_field_lands_in_its_own_scored_slot():
    """Distinct values in every slot, so a splice that shifts one column shows.
    cognitive, occurrence and inline_body sit LAST in both tuples with four fields
    between, so splicing the inventory row in positionally without moving them
    lands cognitive in cov."""
    row = InventoryRow("src", "p/q.ts", "name( a )", 3, 40, 5, 6, 7, 80, 9, 10, 11, 12, 1)

    (out,) = score_rows([row], {}, lane_scopes=LANE)

    assert out[:11] == row[:11]
    assert out.cognitive == 11
    assert out.occurrence == 12
    assert out.inline_body == 1
    assert (out.cov, out.flag) == (0.0, "untested")


def test_a_scope_target_still_overrides_the_repo_target():
    row = _row(ccn=7)
    (strict,) = score_rows([row], {}, lane_scopes=LANE, target=6, scope_targets={"src": 20})
    (loose,) = score_rows([row], {}, lane_scopes=LANE, target=20, scope_targets={"src": 6})
    assert strict.remedy == "add-tests"
    assert loose.remedy == "decompose"


def test_a_coverage_optional_scope_still_scores_as_its_own_complexity():
    row = _row(ccn=9)
    (out,) = score_rows([row], {}, lane_scopes=LANE, cc_only_scopes=frozenset({"src"}))
    assert (out.flag, out.crap, out.remedy) == ("cc-only", 9.0, "decompose")


# --- the join picks the same candidate an unindexed scan picked ------------

_SCAN_RANK = {"branch": 2, "statement": 1, "invoked": 0}


def _scan_collapse(candidates):
    """Collapse identical-span twins by best measurement before geometric scan."""
    groups = {}
    for fn in candidates:
        groups.setdefault((fn.start, fn.end), []).append(fn)
    merged = []
    for group in groups.values():
        best = max(group, key=lambda fn: (fn.measure()[0], _SCAN_RANK[fn.measure()[1]]))
        merged.append(best)
    return merged


def _scan_best_match(row, candidates):
    """Unindexed geometric scan over collapsed candidates, kept as the oracle."""
    def overlap(a_start, a_end, b_start, b_end):
        return max(0, min(a_end, b_end) - max(a_start, b_start) + 1)

    best, best_key = None, None
    for fn in _scan_collapse(candidates):
        o = overlap(row.start, row.end, fn.start, fn.end)
        if o <= 0:
            continue
        key = (fn.start == row.start, o, -(fn.end - fn.start))
        if best_key is None or key > best_key:
            best, best_key = fn, key
    return best


def _scan_join(row, coverage_by_path):
    if row.path not in coverage_by_path:
        return 0.0, "untested", "silent-file", None
    match = _scan_best_match(row, coverage_by_path[row.path])
    if match is None:
        return 0.0, "untested", "no-evidence", None
    cov, crit = match.measure()
    return cov, "measured", crit, None


def test_an_exact_start_beats_a_wider_enclosing_span():
    """A nested function must join its own entry: joining the encloser inherits
    the parent's coverage and understates the nested function's risk."""
    row = _row(start=10, end=20)
    candidates = [_fn("outer", 1, 400, covered=4), _fn("own", 10, 20, covered=0)]

    (out,) = score_rows([row], {"src/a.ts": candidates}, lane_scopes=LANE)

    assert (out.cov, out.flag) == (0.0, "measured")
    assert (out.cov, out.flag, out.cov_reason, out.cov_floor) == _scan_join(
        row, {"src/a.ts": candidates})


def test_identical_span_twins_keep_the_better_measurement():
    """Two lanes measuring the same file must not let declaration order move a
    score, so the higher of the two branch numbers wins either way round."""
    row = _row(start=10, end=20)
    poor, rich = _fn("f", 10, 20, covered=0), _fn("f", 10, 20, covered=4)
    for candidates in ([poor, rich], [rich, poor]):
        (out,) = score_rows([row], {"src/a.ts": candidates}, lane_scopes=LANE)
        assert out.cov == 1.0


def test_the_tightest_span_wins_when_the_overlap_ties():
    row = _row(start=10, end=20)
    tight, loose = _fn("tight", 10, 25, covered=0), _fn("loose", 10, 30, covered=4)
    candidates = [loose, tight]

    (out,) = score_rows([row], {"src/a.ts": candidates}, lane_scopes=LANE)

    assert out.cov == 0.0, "same overlap, so the tighter span owns the row"
    assert (out.cov, out.flag, out.cov_reason, out.cov_floor) == _scan_join(
        row, {"src/a.ts": candidates})


def test_a_dead_even_tie_keeps_the_first_candidate():
    row = _row(start=10, end=20)
    first, second = _fn("first", 10, 20, covered=2), _fn("second", 10, 20, covered=2)
    (out,) = score_rows([row], {"src/a.ts": [first, second]}, lane_scopes=LANE)
    assert out.cov == _scan_best_match(row, [first, second]).coverage


def test_a_candidate_declaring_the_rows_start_but_ending_before_it_is_no_match():
    """An artifact can report an end line above its start line. Such a candidate
    shares the row's start and still overlaps nothing, so the search must fall
    back rather than hand it the row."""
    row = _row(start=10, end=20)
    broken, real = _fn("broken", 10, 4, covered=4), _fn("real", 8, 30, covered=0)
    candidates = [broken, real]

    (out,) = score_rows([row], {"src/a.ts": candidates}, lane_scopes=LANE)

    assert (out.cov, out.flag, out.cov_reason, out.cov_floor) == _scan_join(
        row, {"src/a.ts": candidates})
    assert out.cov == 0.0


def test_a_row_no_candidate_overlaps_reads_as_untested():
    row = _row(start=100, end=110)
    candidates = [_fn("elsewhere", 1, 20, covered=4)]
    (out,) = score_rows([row], {"src/a.ts": candidates}, lane_scopes=LANE)
    assert (out.cov, out.flag) == (0.0, "untested")


# --- and the same thing at corpus scale ------------------------------------

def _varied_fn(i: int, start: int, end: int) -> FnCoverage:
    kind = i % 3
    if kind == 0:
        return FnCoverage(f"c{i}", start, end, True, 4, i % 5)
    if kind == 1:
        return FnCoverage(f"c{i}", start, end, True, 0, 0, 4, i % 5)
    return FnCoverage(f"c{i}", start, end, bool(i % 2), 0, 0)


def _corpus(seed=20260823, n_paths=40, per_path=25, rows_per_path=25):
    rnd = random.Random(seed)
    coverage, rows = {}, []
    for p in range(n_paths):
        path = f"src/m{p}.ts"
        spans = [(rnd.randint(1, 200), rnd.choice([0, 1, 5, 5, 40, 200])) for _ in range(per_path)]
        coverage[path] = [_varied_fn(i, s, s + length) for i, (s, length) in enumerate(spans)]
        for i in range(rows_per_path):
            # half the rows land on a candidate's exact start, half do not
            start = spans[i % len(spans)][0] if i % 2 else rnd.randint(1, 260)
            rows.append(_row(path=path, start=start, end=start + rnd.choice([0, 3, 30, 300])))
    return coverage, rows


def test_the_indexed_join_agrees_with_the_scan_on_every_row():
    coverage, rows = _corpus()
    scored = score_rows(rows, coverage, lane_scopes=LANE)
    expected = [_scan_join(r, coverage) for r in rows]
    disagreed = [(r.path, r.start) for r, s, e in zip(rows, scored, expected)
                 if (s.cov, s.flag, s.cov_reason, s.cov_floor) != e]
    assert disagreed == [], f"{len(disagreed)} rows joined differently, first {disagreed[:5]}"


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_the_indexed_join_agrees_with_the_scan_on_other_corpora(seed):
    coverage, rows = _corpus(seed=seed)
    scored = score_rows(rows, coverage, lane_scopes=LANE)
    assert [(s.cov, s.flag, s.cov_reason, s.cov_floor) for s in scored] == [
        _scan_join(r, coverage) for r in rows]


@pytest.mark.parametrize("seed", [1, 2])
def test_no_evidence_keyword_and_an_empty_one_answer_alike(seed):
    coverage, rows = _corpus(seed=seed)
    assert (score_rows(rows, coverage, lane_scopes=LANE, evidence_by_path={})
            == score_rows(rows, coverage, lane_scopes=LANE))


# --- two lanes' evidence for one file ----------------------------------------

def _lines(hit, missed):
    return FileEvidence(array("I", hit), array("I", missed))


def test_two_lanes_evidence_joins_separately_never_as_a_union_of_hits():
    """Each lane ran line 11 or line 12 of three, so the union across lanes
    runs two of the three statements (2/3) in either declaration order."""
    row = _row(start=10, end=20)
    first, second = _lines([11], [12, 13]), _lines([12], [11, 13])
    for lanes in ([first, second], [second, first]):
        (out,) = score_rows([row], {}, lane_scopes=LANE, evidence_by_path={"src/a.ts": lanes})
        assert (out.cov, out.flag) == (2 / 3, "measured")


def test_two_lanes_evidence_on_one_span_keeps_the_better_record():
    row = _row(start=10, end=20)
    poor, rich = _lines([11], [12, 13]), _lines([11, 12], [13])
    for lanes in ([poor, rich], [rich, poor]):
        (out,) = score_rows([row], {}, lane_scopes=LANE, evidence_by_path={"src/a.ts": lanes})
        assert out.cov == 2 / 3


def test_a_joined_record_and_a_producer_record_are_judged_by_one_rule():
    """A producer record on the same span stands beside the joined one, and the
    better measurement wins whichever side made it."""
    row = _row(start=10, end=20)
    evidence = {"src/a.ts": [_lines([11, 12], [13])]}
    for producer, expected in ((_fn("f", 10, 20, covered=0), 2 / 3),
                               (_fn("f", 10, 20, covered=4), 1.0)):
        (out,) = score_rows([row], {"src/a.ts": [producer]}, lane_scopes=LANE,
                            evidence_by_path=evidence)
        assert (out.cov, out.flag) == (expected, "measured")
