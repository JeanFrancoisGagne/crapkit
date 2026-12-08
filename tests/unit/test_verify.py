"""Verify seam: fresh scored rows + baseline + ratchet + changed ranges in, Verdict out. Pure.

The last tests hold docs/agent-json.md's findings kind table and its 50-item
sentence to the table and the cap verify builds its findings from."""
from fractions import Fraction
from itertools import takewhile
import os
from pathlib import Path
import re
import shutil
import subprocess

import pytest

from accuracy.kit import exact

from crapkit import invocation, verify
from crapkit.ratchet import RatchetEntry
from crapkit.score import ScoredRow
from crapkit.verify import (FINDING_KINDS, Carried, GateViolation, RatchetRegression,
                            UncoveredViolation, UnreadableName, Unread, Verdict, evaluate,
                            unmarked_over_ceiling)

ROOT = Path(__file__).resolve().parents[2]


def scored(path="src/a.ts", name="f( )", start=1, end=9, ccn=5, cov=1.0, crap=None, scope="src", flag="measured"):
    c = crap if crap is not None else float(exact.crap(ccn, Fraction(cov)))
    remedy = "decompose" if ccn > 6 else ("ok" if c <= 6 else "add-tests")
    return ScoredRow(scope, path, name, start, end, ccn + 1, ccn, ccn, 5, 1, 1, cov, flag, c, remedy)


def test_clean_change_passes():
    v = evaluate(
        fresh=[scored(ccn=4, cov=1.0)],
        changed_ranges={"src/a.ts": [(1, 9)]},
        ratchet=[],
        baseline_failures=set(),
        fresh_failures=set(),
        target=6,
    )
    assert isinstance(v, Verdict)
    assert v.ok
    assert v.gate_violations == [] and v.ratchet_regressions == [] and v.new_failures == []


def test_touched_function_over_target_is_a_gate_violation():
    v = evaluate(fresh=[scored(ccn=5, cov=0.0)], changed_ranges={"src/a.ts": [(3, 4)]},
                 ratchet=[], baseline_failures=set(), fresh_failures=set(), target=6)
    assert not v.ok
    assert v.gate_violations[0].long_name == "f( )"
    assert v.gate_violations[0].crap == 30.0


def test_untouched_function_over_target_is_not_a_gate_violation():
    v = evaluate(fresh=[scored(ccn=5, cov=0.0)], changed_ranges={},
                 ratchet=[], baseline_failures=set(), fresh_failures=set(), target=6)
    assert v.ok, "legacy debt is trend, not a blocker, until touched"


def test_cc7_at_full_coverage_still_fails_the_gate():
    v = evaluate(fresh=[scored(ccn=7, cov=1.0)], changed_ranges={"src/a.ts": [(1, 9)]},
                 ratchet=[], baseline_failures=set(), fresh_failures=set(), target=6)
    assert not v.ok and v.gate_violations[0].ccn == 7


def test_ratchet_regression_fires_even_untouched():
    entry = RatchetEntry(path="src/a.ts", long_name="f( )", crap=20.0)
    v = evaluate(fresh=[scored(ccn=5, cov=0.0)], changed_ranges={},
                 ratchet=[entry], baseline_failures=set(), fresh_failures=set(), target=6)
    assert not v.ok
    assert v.ratchet_regressions[0].fresh_crap == 30.0
    assert v.ratchet_regressions[0].recorded == 20.0


OLD, NEW = "classify( a , b )", "classify( a , b , c = None )"
GRADE = "calc/grade.py"


def _probe_verdict(crap: float, ratchet=None):
    """The probe after its signature edit, judged with nothing changed."""
    return evaluate(fresh=[scored(GRADE, NEW, crap=crap, ccn=7)], changed_ranges={},
                    ratchet=ratchet or [RatchetEntry(GRADE, OLD, 7.0)], baseline_failures=set(),
                    fresh_failures=set(), target=6)


def test_a_carried_function_that_rose_past_its_mark_is_a_regression_naming_both_keys():
    v = _probe_verdict(8.0)

    (r,) = v.ratchet_regressions
    assert (v.ok, r.long_name, r.recorded, r.fresh_crap, r.carried_from) == (False, NEW, 7.0, 8.0, OLD)
    assert verify.lines_of("ratchet_regression", [r]) == [
        f"  RATCHET  {GRADE}  {NEW}: 7.0 -> 8.0 (mark recorded for {OLD})"]


def test_a_carried_function_at_its_mark_is_no_regression():
    assert _probe_verdict(7.0).ratchet_regressions == []


@pytest.mark.parametrize("crap", [6.5, 7.0, 7.5, 9.0])
def test_a_carried_mark_s_verdict_equals_its_verdict_under_the_function_s_own_key(crap):
    carried = _probe_verdict(crap).ratchet_regressions
    own = _probe_verdict(crap, [RatchetEntry(GRADE, NEW, 7.0)]).ratchet_regressions

    assert [r._replace(carried_from=None) for r in carried] == own


def test_a_function_that_carries_a_mark_is_no_unmarked_debt():
    fresh = [scored(GRADE, NEW, crap=8.0, ccn=7), scored(GRADE, "grade( x )", crap=9.0, ccn=7)]

    rows = unmarked_over_ceiling(fresh, [RatchetEntry(GRADE, OLD, 7.0)], target=6)

    assert [row.long_name for row in rows] == ["grade( x )"]


def test_unproved_key_identity_carries_nothing_in_verify():
    """With allow_carry=False (key_version 0), a signature edit refuses the gate,
    carries no ratchet regression, and stays unmarked debt."""
    marks = [RatchetEntry(GRADE, OLD, 7.0)]
    fresh = [scored(GRADE, NEW, crap=7.0, ccn=7)]

    gated = evaluate(fresh=fresh, changed_ranges={GRADE: [(1, 9)]}, ratchet=marks,
                     baseline_failures=set(), fresh_failures=set(), target=6, allow_carry=False)
    risen = evaluate(fresh=[scored(GRADE, NEW, crap=8.0, ccn=7)], changed_ranges={}, ratchet=marks,
                     baseline_failures=set(), fresh_failures=set(), target=6, allow_carry=False)
    unmarked = unmarked_over_ceiling(fresh, marks, target=6, allow_carry=False)

    assert not gated.ok and gated.carried == ()
    assert [(v.long_name, v.mark_ambiguity) for v in gated.gate_violations] == [(NEW, None)]
    assert risen.ok and risen.ratchet_regressions == []
    assert [row.long_name for row in unmarked] == [NEW]


def test_ratchet_regressions_default_allows_carry():
    """Direct _check_input and evaluate calls default to allow_carry=True."""
    marks = [RatchetEntry(GRADE, OLD, 7.0)]
    (regression,) = verify._regressions(
        verify._check_input([scored(GRADE, NEW, crap=8.0, ccn=7)], marks, target=6, scope_targets=None),
        set())
    carried = evaluate(fresh=[scored(GRADE, NEW, crap=7.0, ccn=7)], changed_ranges={GRADE: [(1, 9)]},
                       ratchet=marks, baseline_failures=set(), fresh_failures=set(), target=6)

    assert (regression.long_name, regression.carried_from) == (NEW, OLD)
    assert carried.ok and [(c.key_name, c.carried_from) for c in carried.carried] == [(NEW, OLD)]


def test_ratchet_improvement_is_not_a_regression():
    entry = RatchetEntry(path="src/a.ts", long_name="f( )", crap=40.0)
    v = evaluate(fresh=[scored(ccn=5, cov=0.5)], changed_ranges={},
                 ratchet=[entry], baseline_failures=set(), fresh_failures=set(), target=6)
    assert v.ok


def test_new_test_failures_vs_baseline_fail_the_verdict():
    v = evaluate(fresh=[scored(ccn=2)], changed_ranges={},
                 ratchet=[], baseline_failures={"t_old"}, fresh_failures={"t_old", "t_new"}, target=6)
    assert not v.ok and v.new_failures == ["t_new"]


def test_preexisting_failures_do_not_fail_the_verdict():
    v = evaluate(fresh=[scored(ccn=2)], changed_ranges={},
                 ratchet=[], baseline_failures={"t_old"}, fresh_failures={"t_old"}, target=6)
    assert v.ok


def test_twin_functions_regression_cannot_hide_behind_its_sibling():
    entry = RatchetEntry(path="src/a.ts", long_name="handlers ( )", crap=20.0)
    twin_bad = scored(name="handlers ( )", start=1, end=1, ccn=9, cov=0.0)   # crap 90
    twin_ok = scored(name="handlers ( )", start=2, end=2, ccn=2, cov=1.0)
    v = evaluate(fresh=[twin_bad, twin_ok], changed_ranges={}, ratchet=[entry],
                 baseline_failures=set(), fresh_failures=set(), target=6)
    assert not v.ok and v.ratchet_regressions, "the WORST twin is compared against the mark"
    v2 = evaluate(fresh=[twin_ok, twin_bad], changed_ranges={}, ratchet=[entry],
                  baseline_failures=set(), fresh_failures=set(), target=6)
    assert not v2.ok, "input order must not decide"


def test_gate_uses_the_scope_ceiling():
    from crapkit.score import ScoredRow
    from crapkit.verify import evaluate
    rows = [
        ScoredRow("src", "src/a.ts", "f( )", 1, 9, 8, 8, 8, 5, 1, 1, 1.0, "measured", 8.0, "decompose"),
        ScoredRow("legacy", "old/b.py", "g( )", 1, 9, 8, 8, 8, 5, 1, 1, 1.0, "measured", 8.0, "ok"),
    ]
    changed = {"src/a.ts": [(1, 9)], "old/b.py": [(1, 9)]}
    v = evaluate(fresh=rows, changed_ranges=changed, ratchet=[], baseline_failures=set(),
                 fresh_failures=set(), target=6, scope_targets={"src": 6, "legacy": 10})
    assert [g.path for g in v.gate_violations] == ["src/a.ts"], \
        "the legacy scope's ceiling of 10 admits ccn 8; src's ceiling of 6 does not"


def test_marks_that_rose_by_the_same_amount_list_in_path_order():
    """a.ts and b.ts rose by 0.2 each, c.ts by 1.0. In binary floating point
    10.3 - 10.1 is 0.20000000000000107 and 20.3 - 20.1 is 0.1999999999999993,
    which listed b.ts ahead of a.ts."""
    marks = [RatchetEntry(path="src/a.ts", long_name="f( )", crap=20.1),
             RatchetEntry(path="src/b.ts", long_name="f( )", crap=10.1),
             RatchetEntry(path="src/c.ts", long_name="f( )", crap=7.0)]
    fresh = [scored(path="src/a.ts", crap=20.3), scored(path="src/b.ts", crap=10.3),
             scored(path="src/c.ts", crap=8.0)]
    v = evaluate(fresh=fresh, changed_ranges={}, ratchet=marks, baseline_failures=set(),
                 fresh_failures=set(), target=6)
    assert [(r.path, r.recorded, r.fresh_crap) for r in v.ratchet_regressions] == [
        ("src/c.ts", 7.0, 8.0), ("src/a.ts", 20.1, 20.3), ("src/b.ts", 10.1, 10.3)]


# ccn 25 at 80% coverage and ccn 5 at none both score 30 exactly. The floats read
# 29.999999999999996 and 30.0, and a sort on the float put the second first
# whatever the paths said.
SCORE_30 = [scored(path="src/a.ts", ccn=25, cov=0.8), scored(path="src/b.ts", ccn=5, cov=0.0)]


def test_gate_violations_with_the_same_crap_list_in_path_order():
    v = evaluate(fresh=SCORE_30, changed_ranges={"src/a.ts": [(1, 9)], "src/b.ts": [(1, 9)]},
                 ratchet=[], baseline_failures=set(), fresh_failures=set(), target=6)

    assert [g.path for g in v.gate_violations] == ["src/a.ts", "src/b.ts"]


def test_unmarked_debt_with_the_same_crap_lists_in_path_order():
    rows = unmarked_over_ceiling(SCORE_30, [], target=6)

    assert [r.path for r in rows] == ["src/a.ts", "src/b.ts"]


# --- the carried line --------------------------------------------------------------------

def _carried(key: str) -> Carried:
    return Carried("calc/grade.py", key, key, "classify( a , b )", 7.0)


@pytest.mark.parametrize("spelled", ["uvx crapkit", "/usr/bin/python3 -P -m crapkit"])
def test_the_carried_line_names_crapkit_the_way_this_process_runs_it(monkeypatch, spelled):
    """uvx puts no `crapkit` on PATH and a module-form install runs through its
    interpreter, so the move names crapkit through invocation._self."""
    monkeypatch.setattr(invocation, "_self", lambda: spelled)

    assert verify.carried_line(_carried("classify( a , b , c = None )")) == (
        "crapkit gate: calc/grade.py classify( a , b , c = None ) carries the mark 7.0000 recorded "
        f"for classify( a , b ); a passing verify re-keys it, or run {spelled} ratchet move "
        '--function calc/grade.py "classify( a , b )" "classify( a , b , c = None )"')


# A string default, a JavaScript name opening with `$`, a backtick, a backslash
# and a `!`: each is a character sh or bash rewrites inside double quotes. A key
# holding only a single quote stays in the double quotes every shell reads.
QUOTED_KEYS = {
    'classify( a , b , mode = "fast" )': "'classify( a , b , mode = \"fast\" )'",
    "$init( a )": "'$init( a )'",
    "tick( s = `x` )": "'tick( s = `x` )'",
    "esc( s = '\\n' )": "'esc( s = '\"'\"'\\n'\"'\"' )'",
    "neg( a = !b )": "'neg( a = !b )'",
    "grade( x = 'a' )": "\"grade( x = 'a' )\"",
}


@pytest.mark.parametrize("key", QUOTED_KEYS)
def test_the_carried_move_quotes_each_key_so_the_shell_hands_it_over_intact(monkeypatch, key):
    monkeypatch.setattr(invocation, "_self", lambda: "crapkit")

    line = verify.carried_line(_carried(key))

    assert line.endswith(f'--function calc/grade.py "classify( a , b )" {QUOTED_KEYS[key]}'), line


@pytest.mark.skipif(os.name == "nt" or shutil.which("sh") is None,
                    reason="reads the printed move through a POSIX sh")
@pytest.mark.parametrize("key", QUOTED_KEYS)
def test_sh_reads_both_keys_of_the_carried_move_back_as_written(monkeypatch, key):
    monkeypatch.setattr(invocation, "_self", lambda: "crapkit")
    move = verify.carried_line(_carried(key)).split(" or run crapkit ", 1)[1]

    read = subprocess.run(["sh", "-c", f"printf '%s\\n' {move}"], capture_output=True, text=True,
                          check=True)

    assert read.stdout.splitlines() == ["ratchet", "move", "--function", "calc/grade.py",
                                        "classify( a , b )", key]


# --- docs/agent-json.md's findings kind table ------------------------------------------

AGENT_JSON = ROOT / "docs" / "agent-json.md"

# One entry of each kind, keyed by kind; a verdict holds it in the kind's field.
ENTRY = {
    "unreadable_name": UnreadableName("src/caf\udce9.py", "src"),
    "gate_violation": GateViolation("src/a.py", "f( x )", 3, 9, 0.5, 84.0, "decompose"),
    "ccn_limit": verify.CcnLimitViolation("src/a.py", "f( x )", 3, 9, 6, 0.5, 84.0, key_name="f( x )"),
    "coverage_limit": verify.CoverageLimitViolation("src/a.py", "f( x )", 3, 4, 0.5, 90.0, 6.0,
                                                    key_name="f( x )"),
    "unread_file": Unread("src/b.ts", "src/b.ts:12: arrow refused"),
    "ratchet_regression": RatchetRegression("lib/m.py", "g( y )", 4.0, 9.0),
    "crossing": verify.Crossing("pkg/core.py", "band( x )", "band( x )", 3, 4.0, 13.2593, 4,
                                1 / 6, 3, "py"),
    "new_failure": "tests/t.py::test_a",
    "diff_uncovered": UncoveredViolation("src/a.py", 7),
    "overridden": GateViolation("src/a.py", "f( x )", 3, 9, 0.5, 84.0, "decompose"),
    "carried": Carried("calc/grade.py", "classify( a , b , c = None )",
                       "classify( a , b , c = None )", "classify( a , b )", 7.0),
    "suppression": verify.Suppression("calc/grade.py", 12, "# pragma: no cover",
                                      "    if total == 0:  # pragma: no cover"),
    "added_mark": verify.AddedMark("calc/new.py", "fresh( a , b )", "fresh( a , b )", 72.0, False),
    "changed_function": verify.ChangedFunction("app/calc.py", "route( a , b )", "route( a , b )", 40,
                                               3.0, 5.8, "worse"),
}
COMMON = {"kind", "fails", "exit_code", "overridable", "dirty", "rule"}


def _holding(*kinds: str) -> Verdict:
    entries = {row.field: [ENTRY[row.kind]] for row in FINDING_KINDS if row.kind in kinds}
    return Verdict.passing()._replace(**entries)


def _kind_table() -> list[list[str]]:
    """The cells of each row of the page's table whose first column is Kind."""
    lines = AGENT_JSON.read_text(encoding="utf-8").splitlines()
    header = next(i for i, line in enumerate(lines) if re.match(r"\|\s*Kind\s*\|", line))
    rows = takewhile(lambda line: line.startswith("|"), lines[header + 2:])
    return [[cell.strip() for cell in row.strip().strip("|").split("|")] for row in rows]


def _documented(rows: list[list[str]]) -> dict[str, tuple]:
    """kind: (the field sets its items carry, its exit code, its rule) as the
    table gives them. A fields cell naming other kinds (`the gate_violation
    fields`) means the fields of any one of them; `none` in the exit column
    means no exit code."""
    named = {row[0].strip("`"): frozenset(re.findall(r"`(\w+)`", row[1])) for row in rows}
    documented = {}
    for row in rows:
        kind = row[0].strip("`")
        shapes = {named[name] for name in named[kind] if name in named} or {named[kind]}
        code = re.match(r"\d+", row[2])
        documented[kind] = (shapes, int(code.group()) if code else None, row[3].strip("`"))
    return documented


def _listed(verdict: Verdict) -> dict[str, tuple]:
    """kind: (the field sets of its items, its exit code, its rule) as verify lists them."""
    product: dict[str, tuple] = {}
    for item in verify.finding_items(verdict):
        shapes = product.get(item["kind"], (set(),))[0]
        product[item["kind"]] = (shapes | {frozenset(item) - COMMON}, item["exit_code"], item["rule"])
    return product


def test_the_agent_page_s_kind_table_lists_verify_s_kinds_fields_exits_and_rules():
    """Each row against the items verify lists for one entry of that kind, in
    the order verify lists the kinds, which is the exit order. `overridden`
    holds one entry of each kind an override grants."""
    rows = _kind_table()
    granted = tuple(ENTRY[row.kind] for row in FINDING_KINDS if row.granted)

    product = _listed(_holding(*ENTRY)._replace(overridden=granted))

    assert [row[0].strip("`") for row in rows] == [row.kind for row in FINDING_KINDS]
    assert _documented(rows) == product


def test_each_exit_code_the_kind_table_names_is_verify_s_and_a_row_of_readme_s_exit_table():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    exit_table = readme.split("\n## Exit codes\n", 1)[1].split("\n## ", 1)[0]
    readme_codes = {int(code) for code in re.findall(r"^\| (\d+) \|", exit_table, re.MULTILINE)}

    for kind, (_, code, _) in _documented(_kind_table()).items():
        assert verify.exit_code(_holding(kind)) == (code or 0), kind
        assert code is None or code in readme_codes, kind


def test_the_agent_page_says_diff_uncovered_items_stop_where_verify_stops_them():
    """The page says the items stop and the count does not, and every sentence
    giving the cap names verify's."""
    text = AGENT_JSON.read_text(encoding="utf-8")
    stops = re.findall(r"`diff_uncovered` items stop at (\d+); `counts\.diff_uncovered_count` does not",
                       text)
    caps = [*stops, *re.findall(r"`findings` lists the first (\d+)", text),
            *re.findall(r"Above (\d+) the\s+two disagree", text)]

    assert stops
    assert {int(cap) for cap in caps} == {verify.LISTED_LINES}


def test_crossing_cause_reports_a_single_dropped_test_and_omits_zero():
    one_dropped = verify.Crossing("pkg/core.py", "band( x )", "band( x )", 3, 4.0, 13.3, 4, 0.25, 1, "py")
    none_dropped = one_dropped._replace(tests_dropped=0)

    assert verify.lines_of("crossing", [one_dropped]) == [
        "  CROSSED crap 4.0 -> 13.3 ccn 4 cov 25% pkg/core.py:3 band( x ) "
        "(untouched; lane 'py' runs 1 fewer tests)"
    ]
    assert verify.lines_of("crossing", [none_dropped]) == [
        "  CROSSED crap 4.0 -> 13.3 ccn 4 cov 25% pkg/core.py:3 band( x ) (untouched)"
    ]


def test_each_formats_every_entry_with_its_paired_dirty_flag():
    formatter = verify.each(lambda entry, dirty: f"{entry}:{dirty!r}")

    assert formatter(["a", "b"], [False, True]) == ["a:False", "b:True"]
