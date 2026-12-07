"""The changed functions: a hand table from (baseline row, fresh row, touched)
to the changed_function items `verify.evaluate` yields, the story-75 fixture
read three ways (JSON, text, the Action's comment), the text cap, and the rule
that the row never moves the exit code, `ok` or the dirty split."""
from functools import lru_cache
import importlib.util
from itertools import combinations
import json
from pathlib import Path
import random

import pytest

from crapkit import verify
from crapkit.cli import verifying
from crapkit.score import ScoredRow
from crapkit.verify import ChangedFunction, change_status, evaluate

BUILDER = Path(__file__).resolve().parents[2] / "tools" / "action" / "comment.py"
PATH = "app/calc.py"


@lru_cache(maxsize=None)
def builder():
    """The comment builder, loaded by path the way the Action runs it."""
    spec = importlib.util.spec_from_file_location("crapkit_action_comment_changed", BUILDER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def row(name, crap, *, start=1, end=8, path=PATH, ccn=4, cov=1.0):
    return ScoredRow("py", path, name, start, end, ccn, ccn, ccn, 8, 1, 1, cov, "measured",
                     crap, "add-tests", 0, 0)


def judge(base, fresh, spans, **more):
    return evaluate(fresh=fresh, changed_ranges=spans, ratchet=[], baseline_failures=set(),
                    fresh_failures=set(), target=30, baseline_rows=base, **more)


def payload(verdict):
    result = verifying._verify_result(
        verdict, 3, {"id": 1, "commit": "a" * 40}, "b" * 40, {PATH: [(1, 200)]}, [], None, 0)
    result.update({"lanes_without_results": [], "lanes_without_baseline_results": []})
    return json.loads(json.dumps(result))


def comment(verdict) -> list[str]:
    return builder().verdict_line(payload(verdict), verify.exit_code(verdict)).splitlines()


# (case, baseline crap, fresh crap, touched, listed, status)
HAND = [
    ("touched and improved", 38.5, 6.7, True, True, "improved"),
    ("touched and worse", 3.0, 5.8, True, True, "worse"),
    ("touched and unchanged", 5.0, 5.0, True, True, "same"),
    ("touched with no baseline row", None, 2.0, True, True, "new"),
    ("untouched and worse", 3.0, 5.8, False, False, None),
]


@pytest.mark.parametrize("case,before,after,touched,listed,status", HAND, ids=[h[0] for h in HAND])
def test_changed_items_match_the_hand_table(case, before, after, touched, listed, status):
    base = [] if before is None else [row("f( x )", before)]
    verdict = judge(base, [row("f( x )", after)], {PATH: [(2, 2)]} if touched else {})

    expected = [ChangedFunction(PATH, "f( x )", "f( x )", 1, before, after, status)] if listed else []
    assert list(verdict.changed_functions) == expected


# Story 75: a fix that splits classify into three new helpers and makes route worse.
STORY_BASE = [row("classify( data )", 38.5, start=1, end=30), row("route( a , b )", 3.0, start=40, end=50)]
STORY_FRESH = [row("classify( data )", 6.7, start=1, end=9), row("_rank( x )", 2.0, start=11, end=14),
               row("_band( x )", 1.0, start=16, end=19), row("_pick( x )", 3.0, start=21, end=24),
               row("route( a , b )", 5.8, start=40, end=52)]
STORY_SPANS = {PATH: [(1, 24), (45, 46)]}
STORY = [("classify( data )", 38.5, 6.7, "improved"), ("route( a , b )", 3.0, 5.8, "worse"),
         ("_pick( x )", None, 3.0, "new"), ("_rank( x )", None, 2.0, "new"), ("_band( x )", None, 1.0, "new")]


def test_story_75_reads_the_same_in_json_text_and_the_comment():
    verdict = judge(STORY_BASE, STORY_FRESH, STORY_SPANS)

    items = [i for i in payload(verdict)["findings"] if i["kind"] == "changed_function"]
    assert [(i["long_name"], i["baseline_crap"], i["fresh_crap"], i["status"]) for i in items] == STORY
    assert {(i["fails"], i["exit_code"], i["overridable"], i["rule"]) for i in items} == {
        (False, None, False, "changed functions")}
    assert verify.text_lines(verdict) == [
        f"  CHANGED  {status:<8} crap {'-' if b is None else b} -> {f}  {PATH}:{start}  {name}"
        for (name, b, f, status), start in zip(STORY, (1, 40, 21, 11, 16))]
    bullets = [line for line in comment(verdict) if line.startswith("- changed functions:")]
    assert len(bullets) == 5
    for bullet, (name, b, f, status) in zip(bullets, STORY):
        assert f"`{name}`" in bullet and f"status `{status}`" in bullet
        assert f"baseline_crap {json.dumps(b)}" in bullet and f"fresh_crap {f}" in bullet


def test_a_passing_verify_lists_its_changed_functions_in_the_text_and_the_comment():
    verdict = judge(STORY_BASE, STORY_FRESH, STORY_SPANS)

    assert verdict.ok and verify.exit_code(verdict) == 0
    assert len([line for line in verify.text_lines(verdict) if "CHANGED" in line]) == 5
    lines = comment(verdict)
    assert lines[0].startswith("**verify passed.**")
    assert len([line for line in lines if line.startswith("- changed functions:")]) == 5


def test_a_failing_verify_lists_its_changed_functions_after_its_findings():
    worse = row("classify( data )", 60.0, start=1, end=30, ccn=12, cov=0.0)
    verdict = judge(STORY_BASE[:1], [worse], {PATH: [(2, 2)]})

    lines = comment(verdict)
    assert lines[0].startswith("**verify failed, exit 6: complexity gate")
    bullets = [line for line in lines if line.startswith("- ")]
    assert bullets[0].startswith("- gate:") and bullets[-1].startswith("- changed functions:")
    assert "status `worse`" in bullets[-1]


def test_a_signature_edit_is_one_changed_function_with_both_values():
    """The edit renames classify( a ) to classify( a , b ); the baseline row
    under the bare name carries to it, so one item holds both scores."""
    verdict = judge([row("classify( a )", 38.5)], [row("classify( a , b )", 6.7)], {PATH: [(1, 1)]})

    assert list(verdict.changed_functions) == [
        ChangedFunction(PATH, "classify( a , b )", "classify( a , b )", 1, 38.5, 6.7, "improved")]


def test_values_equal_at_four_places_read_same():
    verdict = judge([row("f( x )", 10.00001)], [row("f( x )", 10.00004)], {PATH: [(1, 1)]})

    assert [(c.baseline_crap, c.fresh_crap, c.status) for c in verdict.changed_functions] == [
        (10.0, 10.0, "same")]


def _score_pairs(n: int = 400) -> list[tuple[float, float]]:
    """Seeded (baseline, fresh) pairs: any two scores, then pairs 0 to 9e-5
    apart, where the 4-place rounding decides between same and a move."""
    rng = random.Random(75)
    wide = [(rng.uniform(0, 10_000), rng.uniform(0, 10_000)) for _ in range(n)]
    near = [(base, base + rng.choice((0.0, 1e-5, 4e-5, 5e-5, 6e-5, 9e-5)))
            for base in (rng.uniform(0, 100) for _ in range(n))]
    return wide + near


def test_status_agrees_with_the_sign_of_the_four_place_difference():
    for before, after in _score_pairs():
        verdict = judge([row("f( x )", before)], [row("f( x )", after)], {PATH: [(1, 1)]})
        (changed,) = verdict.changed_functions
        sign = (round(after, 4) > round(before, 4)) - (round(after, 4) < round(before, 4))

        assert (changed.baseline_crap, changed.fresh_crap) == (round(before, 4), round(after, 4))
        assert changed.status == {-1: "improved", 0: "same", 1: "worse"}[sign], (before, after)


def test_change_status_without_a_baseline_score_is_new():
    assert change_status(None, 0.0) == "new"


def test_sixty_changed_functions_print_twenty_lines_and_list_sixty_items():
    fresh = [row(f"f{n}( )", 2.0, start=n * 10, end=n * 10 + 5) for n in range(60)]
    verdict = judge([], fresh, {PATH: [(0, 1000)]})

    text = verify.text_lines(verdict)
    assert len(text) == 21 and text[-1] == "  and 40 more; --json lists them all"
    items = [i for i in payload(verdict)["findings"] if i["kind"] == "changed_function"]
    assert len(items) == 60
    bullets = [line for line in comment(verdict) if line.startswith("- ")]
    assert len(bullets) == 21 and bullets[-1].startswith("- and 40 more")


def test_a_row_with_no_text_cap_prints_every_line():
    verdict = verify.settle_verdict(verify.Verdict.passing()._replace(
        new_failures=[f"tests/t.py::t{n}" for n in range(30)]))

    assert len(verify.text_lines(verdict)) == 30


def test_a_dirty_file_flags_its_changed_function_and_counts_nowhere():
    verdict = judge([row("f( x )", 3.0)], [row("f( x )", 5.8)], {PATH: [(1, 1)]}, dirty_paths={PATH})

    assert verdict.changed_functions[0].dirty
    assert verify.text_lines(verdict)[-1].endswith("  [dirty]")
    assert verify.dirty_counts(verdict) == (0, 0)


# One entry of each kind that fails a verdict, for the report-only check below.
FAILING = {
    "claimed_names": (verify.UnreadableName("x.py", "py", False),),
    "gate_violations": [verify.GateViolation(PATH, "g( )", 1, 9, 0.0, 90.0, "split", True)],
    "unread_files": (verify.Unread("u.py", "unreadable"),),
    "ratchet_regressions": [verify.RatchetRegression(PATH, "r( )", 7.0, 8.0)],
    "crossings": (verify.Crossing(PATH, "c( )", "c( )", 3, 4.0, 40.0, 4, 0.5, dirty=True),),
    "new_failures": ["tests/t.py::t"],
    "uncovered_violations": (verify.UncoveredViolation(PATH, 4),),
}
SUBSETS = [dict(pick) for n in range(len(FAILING) + 1) for pick in combinations(FAILING.items(), n)]
CHANGED = (ChangedFunction(PATH, "f( x )", "f( x )", 1, 3.0, 5.8, "worse", True),
           ChangedFunction(PATH, "g( )", "g( )", 9, None, 1.0, "new"))


@pytest.mark.parametrize("subset", SUBSETS, ids=["+".join(s) or "none" for s in SUBSETS])
def test_changed_functions_never_move_the_exit_ok_or_the_dirty_split(subset):
    without = verify.settle_verdict(verify.Verdict.passing()._replace(**subset))
    with_changed = verify.settle_verdict(without._replace(changed_functions=CHANGED))
    plain, listed = payload(without), payload(with_changed)

    assert verify.exit_code(with_changed) == verify.exit_code(without)
    assert with_changed.ok is without.ok
    assert verify.dirty_counts(with_changed) == verify.dirty_counts(without)
    assert (listed["committed_findings"], listed["dirty_findings"]) == (
        plain["committed_findings"], plain["dirty_findings"])
    assert listed["findings"][:len(plain["findings"])] == plain["findings"]


def test_the_changed_row_is_report_only():
    changed = verify.kind("changed_function")

    assert (changed.exit, changed.fails, changed.granted, changed.refusal, changed.sarif) == (
        None, False, False, None, None)
    assert (changed.rule, changed.text_cap, changed.cap) == ("changed functions", 20, None)
    assert verify.FINDING_KINDS[-1] is changed
