"""Scoring seam: inventory rows + lane coverage in, scored rows with flags out. Pure."""
import pytest

from crapkit.score import FnCoverage, crap, flagged_crap, score_rows
from crapkit.snapshot import InventoryRow


def row(path="src/a.ts", name="f( )", start=1, end=13, ccn=7, scope="src"):
    return InventoryRow(scope, path, name, start, end, ccn + 2, ccn, ccn, 8, 1, 2)


def test_crap_formula_exact_values():
    got = {case: crap(*case) for case in ((5, 1.0), (5, 0.0), (1, 0.0), (6, 1.0), (7, 1.0))}
    # README.md#crapkit: ccn^2 * (1 - cov)^3 + ccn; ccn 7 at full coverage still scores 7
    assert got == {(5, 1.0): 5, (5, 0.0): 30, (1, 0.0): 2, (6, 1.0): 6, (7, 1.0): 7}


def test_crap_formula_cubes_the_uncovered_share():
    """At cov 0 and 1 every power of (1 - cov) agrees, so only a partial
    coverage tells the cube from a square or a fourth power."""
    got = {case: crap(*case) for case in ((4, 0.5), (7, 0.75))}
    # README.md#crapkit worked by hand: 16 * 0.5^3 + 4 = 6; 49 * 0.25^3 + 7 = 49/64 + 7
    assert got == {(4, 0.5): 6.0, (7, 0.75): 7.765625}


def test_crap_cubes_by_products_so_every_platform_prints_one_score():
    """IEEE 754 rounds a product correctly everywhere and leaves pow() to each
    libm. Through `** 3`, Windows UCRT and glibc parted in the last bit on
    CRAP(2, 26/99), and CRAP(36, 53/120), exactly 261.57225, printed 261.5723
    on both where the exact value rounds half to even to 261.5722."""
    parted, tie = crap(2, 26 / 99), crap(36, 53 / 120)

    assert parted.hex() == "0x1.cd460645bebedp+1"
    assert tie.hex() == "0x1.05927ef9db22dp+8"
    assert f"{tie:.4f}" == "261.5722"


@pytest.mark.parametrize(("flag", "cov", "expected"), [
    ("cc-only", 0.0, 8.0),
    ("untested", 0.0, 72.0),
    ("no-lane", 0.0, 72.0),
    ("measured", 1.0, 8.0),
])
def test_a_cc_only_row_scores_its_ccn_and_every_other_flag_the_formula(flag, cov, expected):
    """cc-only has no coverage number at all, so its CRAP is ccn. The override
    grant reads this same rule, where it once wrote 72 for a cc-only ccn 8."""
    assert flagged_crap(8, cov, flag) == expected


def test_join_by_span_overlap_flags_measured():
    cov = {"src/a.ts": [FnCoverage("f", 1, 13, True, 4, 3)]}
    (scored,) = score_rows([row()], cov, lane_scopes={"src"})
    assert scored.flag == "measured"
    assert scored.cov == 0.75
    assert scored.crap == 7.765625  # 49 / 64 + 7, exact in binary


def test_function_absent_from_artifact_scores_zero_untested():
    (scored,) = score_rows([row()], {"src/a.ts": []}, lane_scopes={"src"})
    assert scored.flag == "untested"
    assert scored.cov == 0.0
    assert scored.crap == 56.0  # 7^2 + 7


def test_scope_with_no_lane_flags_no_lane_never_conflated():
    (scored,) = score_rows([row(scope="ui")], {}, lane_scopes={"src"})
    assert scored.flag == "no-lane"
    assert scored.cov == 0.0


def test_remedy_column_add_tests_vs_decompose():
    easy, hard = score_rows([row(ccn=5), row(ccn=9, name="g( )", start=20, end=30)], {"src/a.ts": []}, lane_scopes={"src"})
    assert easy.remedy == "add-tests"
    assert hard.remedy == "decompose"


def test_covered_file_with_multiple_functions_joins_each_by_overlap():
    cov = {"src/a.ts": [FnCoverage("f", 1, 13, True, 2, 2), FnCoverage("g", 20, 30, False, 2, 0)]}
    rows = [row(), row(name="g( )", start=20, end=30, ccn=3)]
    f, g = score_rows(rows, cov, lane_scopes={"src"})
    assert f.cov == 1.0 and f.flag == "measured"
    assert g.cov == 0.0 and g.flag == "measured"


def test_span_tie_prefers_exact_start_then_tightest_span():
    outer = FnCoverage("nested_outer", 25, 30, True, 2, 2)
    inner = FnCoverage("inner", 26, 29, True, 2, 1)
    cov = {"src/a.ts": [outer, inner]}
    (scored,) = score_rows([row(start=26, end=29, ccn=7)], cov, lane_scopes={"src"})
    assert scored.cov == 0.5, "the nested function must join its own entry, not the enclosing one"


def test_overlay_prefers_name_match_when_spans_shift():
    from crapkit.score import ScoredRow, overlay_stale_coverage
    baseline = [
        ScoredRow("src", "src/a.ts", "alpha( )", 1, 10, 5, 5, 5, 8, 1, 1, 0.9, "measured", 5.005, "ok"),
        ScoredRow("src", "src/a.ts", "beta( )", 12, 20, 5, 5, 5, 8, 1, 1, 0.05, "measured", 26.4, "add-tests"),
    ]
    fresh = [row(name="alpha( )", start=16, end=25, ccn=5), row(name="beta( )", start=27, end=35, ccn=5)]
    scored = {r.long_name: r for r in overlay_stale_coverage(fresh, baseline, lane_scopes={"src"})}
    assert scored["alpha( )"].cov == 0.9, "shifted alpha keeps ITS coverage, not beta's"
    assert scored["beta( )"].cov == 0.05


def test_identical_span_twins_from_two_lanes_keep_the_better_measurement():
    a = FnCoverage("f( )", 1, 13, True, 4, 0)
    b = FnCoverage("f( )", 1, 13, True, 4, 4)
    for order in ([a, b], [b, a]):
        (scored,) = score_rows([row(ccn=7, start=1, end=13)], {"src/a.ts": list(order)},
                               lane_scopes={"src"})
        assert scored.cov == 1.0, "lane declaration order must never change a score"


def test_remedy_respects_the_configured_target():
    (scored,) = score_rows([row(ccn=8)], {"src/a.ts": [FnCoverage("f( )", 1, 13, True, 4, 4)]},
                           lane_scopes={"src"}, target=10)
    assert scored.remedy == "ok", "ccn 8 fully covered is fine under target 10"
    (scored6,) = score_rows([row(ccn=8)], {"src/a.ts": [FnCoverage("f( )", 1, 13, True, 4, 4)]},
                            lane_scopes={"src"}, target=6)
    assert scored6.remedy == "decompose"


def test_overlay_renamed_function_never_inherits_a_neighbours_coverage():
    from crapkit.score import ScoredRow, overlay_stale_coverage
    baseline = [ScoredRow("src", "src/a.ts", "outer( )", 1, 40, 5, 5, 5, 8, 1, 1, 0.9,
                          "measured", 5.005, "ok")]
    # outer( ) still exists (its named match creates a stub); the RENAMED
    # function nests inside outer's span and must not span-join that stub.
    fresh = [row(name="outer( )", start=1, end=40, ccn=5),
             row(name="renamed( )", start=10, end=20, ccn=5)]
    scored = {r.long_name: r for r in overlay_stale_coverage(fresh, baseline, lane_scopes={"src"})}
    assert scored["outer( )"].cov == 0.9
    assert scored["renamed( )"].flag == "untested" and scored["renamed( )"].cov == 0.0, \
        "a renamed function has no baseline identity; inheriting outer( )'s stale 0.9 misleads the preview"


def test_scope_targets_pick_the_ceiling_per_row():
    rows = [row(ccn=8, scope="src"), row(ccn=8, scope="legacy", path="old/a.py")]
    cov = {"src/a.ts": [FnCoverage("f( )", 1, 13, True, 4, 4)],
           "old/a.py": [FnCoverage("f( )", 1, 13, True, 4, 4)]}
    strict, lenient = score_rows(rows, cov, lane_scopes={"src", "legacy"}, target=6,
                                 scope_targets={"src": 6, "legacy": 10})
    assert strict.remedy == "decompose", "ccn 8 breaks the src ceiling of 6"
    assert lenient.remedy == "ok", "ccn 8 fully covered clears the legacy ceiling of 10"


def test_overlay_picks_the_nearest_same_name_twin_and_never_a_twin_in_another_file():
    from crapkit.score import ScoredRow, overlay_stale_coverage

    def measured(path, name, start, cov):
        return ScoredRow("src", path, name, start, start + 5, 5, 5, 5, 6, 1, 1, cov,
                         "measured", 5.0, "ok")

    # b.ts holds the nearest f( ) of all (one line away); a.ts's own is two away.
    baseline = [measured("src/a.ts", "f( )", 10, 0.1), measured("src/a.ts", "f( )", 90, 0.9),
                measured("src/b.ts", "f( )", 89, 0.4)]
    fresh = [row(path="src/a.ts", name="f( )", start=88, end=94, ccn=5)]
    (scored,) = overlay_stale_coverage(fresh, baseline, lane_scopes={"src"})
    assert scored.cov == 0.9, "nearest start among the SAME file's twins wins, never another file's"
    assert scored.flag == "measured"


def test_overlay_equidistant_twins_keep_the_first_one_the_baseline_recorded():
    from crapkit.score import ScoredRow, overlay_stale_coverage

    def measured(start, cov):
        return ScoredRow("src", "src/a.ts", "f( )", start, start + 5, 5, 5, 5, 6, 1, 1, cov,
                         "measured", 5.0, "ok")

    fresh = [row(path="src/a.ts", name="f( )", start=20, end=26, ccn=5)]
    baseline = [measured(10, 0.1), measured(30, 0.9)]  # both 10 lines away
    (first_wins,) = overlay_stale_coverage(fresh, baseline, lane_scopes={"src"})
    (order_flipped,) = overlay_stale_coverage(fresh, list(reversed(baseline)), lane_scopes={"src"})
    assert first_wins.cov == 0.1
    assert order_flipped.cov == 0.9, \
        "the tie-break is the baseline's own order; grouping by name must not reorder it"


def test_overlay_ignores_unmeasured_baseline_rows_with_the_same_name():
    from crapkit.score import ScoredRow, overlay_stale_coverage
    baseline = [ScoredRow("src", "src/a.ts", "f( )", 1, 6, 5, 5, 5, 6, 1, 1, 0.0,
                          "untested", 5.0, "add-tests")]
    (scored,) = overlay_stale_coverage([row(path="src/a.ts", name="f( )", start=1, end=6, ccn=5)],
                                       baseline, lane_scopes={"src"})
    assert scored.flag == "untested", "only measured baseline rows carry coverage forward"


# --- a row no measurement stands behind -----------------------------------------

@pytest.mark.parametrize("case, name, scope, baseline_flag, cov, flag, stand_in", [
    ("joined", "f( )", "src", "measured", 0.5, "measured", False),
    ("baseline-judged-untested", "f( )", "src", "untested", 0.0, "untested", False),
    ("added-since-the-run", "g( )", "src", "measured", 0.0, "untested", True),
    ("renamed-since-the-run", "f2( )", "src", "measured", 0.0, "untested", True),
    ("no-lane-scope", "f( )", "ui", "measured", 0.0, "no-lane", True),
    ("cc-only-scope", "f( )", "opt", "measured", 0.0, "cc-only", True),
])
def test_overlay_collects_every_row_whose_cov_nothing_measured(case, name, scope, baseline_flag,
                                                               cov, flag, stand_in):
    """A function the baseline holds no row for reads cov 0.0 and `untested`,
    the values the preview has always given it. The collector is how a caller
    learns that nothing measured that 0.0; a function the baseline judged
    untested was measured at 0.0 and is not collected."""
    from crapkit.score import ScoredRow, overlay_stale_coverage

    baseline = [ScoredRow("src", "src/a.ts", "f( )", 1, 6, 5, 5, 5, 6, 1, 1,
                          0.5 if baseline_flag == "measured" else 0.0, baseline_flag, 9.4, "add-tests")]
    found: set = set()
    (scored,) = overlay_stale_coverage([row(name=name, start=1, end=6, ccn=5, scope=scope)], baseline,
                                       lane_scopes={"src", "opt"}, cc_only_scopes=frozenset({"opt"}),
                                       unjoined=found)

    assert (scored.cov, scored.flag) == (cov, flag), case
    assert (scored in found) is stand_in, case


def test_unjoined_flags_are_the_ones_no_artifact_can_speak_about():
    from crapkit.score import unjoined

    assert [f for f in ("measured", "untested", "no-lane", "cc-only") if unjoined(f)] == \
        ["no-lane", "cc-only"]


@pytest.mark.parametrize("flag, scope_unmeasured, in_unjoined, stored_remedy, want", [
    # Measured rows keep their cov (including 0.0) and remedy.
    ("measured", False, False, "ok", (0.5, False, "ok")),
    ("measured", False, False, "add-tests", (0.5, False, "add-tests")),
    ("measured", False, False, "decompose", (0.5, False, "decompose")),
    ("measured", False, False, "split-lines", (0.5, False, "split-lines")),
    ("untested", False, False, "add-tests", (0.0, False, "add-tests")),
    ("excluded", False, False, "decompose", (0.0, False, "decompose")),
    # Truly no-lane and cc-only rows publish cov=None, unmeasured=True, and keep their remedy
    # (even when rescore's unjoined set also contains them).
    ("no-lane", False, False, "add-tests", (None, True, "add-tests")),
    ("no-lane", False, True, "add-tests", (None, True, "add-tests")),
    ("no-lane", False, False, "decompose", (None, True, "decompose")),
    ("no-lane", False, False, "split-lines", (None, True, "split-lines")),
    ("no-lane", False, False, "ok", (None, True, "ok")),
    ("cc-only", False, False, "decompose", (None, True, "decompose")),
    ("cc-only", False, False, "ok", (None, True, "ok")),
    ("cc-only", False, True, "add-tests", (None, True, "add-tests")),
    ("cc-only", True, False, "add-tests", (None, True, "add-tests")),
    # Failed or --lane left-out scope turns add-tests into run-coverage; other remedies stay.
    ("no-lane", True, False, "add-tests", (None, True, "run-coverage")),
    ("no-lane", True, True, "add-tests", (None, True, "run-coverage")),
    ("no-lane", True, False, "decompose", (None, True, "decompose")),
    ("no-lane", True, False, "split-lines", (None, True, "split-lines")),
    ("no-lane", True, False, "ok", (None, True, "ok")),
    # Added or renamed function in rescore (untested + in unjoined) turns add-tests into run-coverage.
    ("untested", False, True, "add-tests", (None, True, "run-coverage")),
    ("untested", False, True, "decompose", (None, True, "decompose")),
    ("untested", False, True, "split-lines", (None, True, "split-lines")),
    ("untested", False, True, "ok", (None, True, "ok")),
])
def test_published_coverage_table(flag, scope_unmeasured, in_unjoined, stored_remedy, want):
    from crapkit.score import ScoredRow, published_coverage

    cov = 0.5 if flag == "measured" else 0.0
    sr = ScoredRow("src", "src/a.py", "f( )", 1, 6, 5, 5, 5, 6, 1, 1, cov, flag, 30.0, stored_remedy)
    unmeasured_scopes = frozenset({"src"}) if scope_unmeasured else frozenset()
    unjoined_rows = {sr} if in_unjoined else frozenset()

    got = published_coverage(sr, unmeasured_scopes, unjoined_rows)

    assert (got.cov, got.unmeasured, got.remedy) == want


def test_published_coverage_keeps_measured_zero_percent_as_float_zero():
    from crapkit.score import ScoredRow, published_coverage

    sr = ScoredRow("src", "src/a.py", "f( )", 1, 6, 5, 5, 5, 6, 1, 1, 0.0, "measured", 30.0, "add-tests")

    got = published_coverage(sr)

    assert got.cov == 0.0 and got.cov is not None and got.unmeasured is False and got.remedy == "add-tests"




def test_published_coverage_none_flag_and_other_scope_and_parse_scored_row_edges():
    from types import SimpleNamespace
    from crapkit.score import (
        EXPORT_COLUMNS,
        ScoredRow,
        _parse_scored_header,
        parse_scored_row,
        published_coverage,
    )

    # flag=None returns row.cov, unmeasured=False, remedy_in unchanged
    bare = SimpleNamespace(cov=0.75, flag=None, remedy="add-tests")
    got_bare = published_coverage(bare, unmeasured_scopes=frozenset({"other"}))
    assert (got_bare.cov, got_bare.unmeasured, got_bare.remedy) == (0.75, False, "add-tests")

    # row in a measured scope when ANOTHER scope is unmeasured stays measured
    measured_other = ScoredRow("web", "web/a.py", "f( )", 1, 6, 5, 5, 5, 6, 1, 1, 0.5, "measured", 30.0, "add-tests")
    got_other = published_coverage(measured_other, unmeasured_scopes=frozenset({"api"}))
    assert (got_other.cov, got_other.unmeasured, got_other.remedy) == (0.5, False, "add-tests")

    # row without scope attribute when unmeasured_scopes is non-empty
    no_scope = SimpleNamespace(cov=0.5, flag="measured", remedy="add-tests")
    got_ns = published_coverage(no_scope, unmeasured_scopes=frozenset({"api"}))
    assert (got_ns.cov, got_ns.unmeasured, got_ns.remedy) == (0.5, False, "add-tests")

    # parse_scored_row accepts 16-column legacy row and 17-column occurrence=0, rejects negative occurrence
    cols16 = ["src", "src/a.py", "f()", "1", "5", "2", "1", "1", "4", "1", "0", "0.5", "measured", "4.0", "ok", "0"]
    parsed16 = parse_scored_row("\t".join(cols16))
    assert parsed16.occurrence == 0 and parsed16.cov_reason is None
    parsed17 = parse_scored_row("\t".join([*cols16, "0"]))
    assert parsed17.occurrence == 0
    with pytest.raises(ValueError):
        parse_scored_row("\t".join([*cols16, "-1"]))

    # _parse_scored_header recognizes tab-separated header and rejects space-separated one
    assert _parse_scored_header("\t".join(EXPORT_COLUMNS), 1) == (len(EXPORT_COLUMNS), ())
    assert _parse_scored_header(" ".join(EXPORT_COLUMNS), 1) is None

    # Exact error wording and line number on _cast_field, _check_row_width, _decode_scored_line, parse_scored_row
    from crapkit.score import _cast_field, _check_row_width, _decode_scored_line
    with pytest.raises(ValueError, match=r"line 1, column 4 \(start\): invalid int.*re-emit the file or fix the value"):
        _cast_field(int, "nope", 3, 1)
    with pytest.raises(ValueError, match=r"line 1, column 4 \(start\):"):
        parse_scored_row("\t".join([*cols16[:3], "nope", *cols16[4:]]))
    with pytest.raises(ValueError, match=r"add the 18-column header with namespace\.name tail columns or drop columns after column 18"):
        _check_row_width(["x"] * 19, None, 1)
    with pytest.raises(ValueError, match=r"re-emit the file with all base columns"):
        _check_row_width(["x"] * 15, None, 1)
    with pytest.raises(ValueError, match=r"re-emit the row as tab-separated fields or @crapkit-record-v1 JSON"):
        _decode_scored_line("@crapkit-record-v1\tnot-json", 1)

    from crapkit.score import _check_header_column, _parse_criterion, _validate_tail, parse_scored_export
    with pytest.raises(ValueError, match=r"line 2, column 2: unexpected header 'wrong', expected 'path'; re-emit the export with 'path' in column 2"):
        _check_header_column(["scope", "wrong"], 1, 2)
    with pytest.raises(ValueError, match=r"use branch, statement, invoked, or empty"):
        _parse_criterion("bogus", 1)
    with pytest.raises(ValueError, match=r"use 0 or a positive occurrence"):
        parse_scored_export("\t".join([*cols16, "-1"]) + "\n")
    with pytest.raises(ValueError, match=r"use namespace\.name with lowercase ASCII letters, digits and underscores, each part starting with a letter"):
        _validate_tail("BAD", 1, 19, set())
    with pytest.raises(ValueError, match=r"'crapkit' namespace; rename it under your own namespace"):
        _validate_tail("crapkit.col", 1, 19, set())
    with pytest.raises(ValueError, match=r"remove or rename the duplicate column"):
        _validate_tail("acme.col", 1, 19, {"acme.col"})
    exp_no_hdr = parse_scored_export("\t".join(cols16) + "\n")
    assert len(exp_no_hdr.rows) == 1 and exp_no_hdr.fields == {}
    with pytest.raises(ValueError, match=r"line 1,"):
        parse_scored_export("bad\trow\n")
