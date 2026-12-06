"""Change control's verdict on seeded repos: each rule fails its two-commit repo,
and a declared change passes.

This is the independent test of the calc "Change-control verdict". Each
scenario's expected rule set is written from the rules as the accuracy plan
states them (tools/accuracy/change_control.py's docstring repeats them), before
the tool ran: an edited metric-digests row breaks B1, a relock under an old
change breaks B5, and so on. The goldens' numbers come from the README's CRAP
definition and from radon and complexipy, worked by hand in cc_seeds.

Three methods: hand (the scenario table on real git repos), model (a Hypothesis
draw of independent edits whose expected rules follow from the plan's text, run
on in-memory trees) and metamorphic (a diff split over two commits gets the
verdict it gets as one).
"""
from __future__ import annotations

from fractions import Fraction
import hashlib
from pathlib import Path
import re

from hypothesis import given, strategies as st
import pytest

from accuracy.change_control import cc_seeds as seeds
from accuracy.kit import repos
from accuracy.kit.settings import pure

REPO = Path(__file__).resolve().parents[3]
cc = seeds.tool()

LIZARD = "1.24.0"
BASE = seeds.base()
BASE_CCN8 = seeds.base(seeds.ccn8())


def _tree(files: dict[str, str]) -> cc.DictTree:
    return cc.DictTree({path: text.encode("utf-8") for path, text in files.items()})


def pure_rules(base: dict, head: dict) -> set[str]:
    problems, _ = cc.verdict(_tree(base), _tree(head), cc.running(_tree(head), LIZARD))
    return {problem.rule for problem in problems}


LEDGER = "tests/accuracy/suite_strength/retro/ledger.tsv"
LEDGER_HEADER = "id\ttest\tbefore\tfix\tdigest\n"


def test_a_replay_re_records_its_ledger_row_and_a_dropped_row_is_lost():
    """`retro.py run --record` turns a pending row into red and pass under the same
    (id, test), which adds evidence: B2 holds. A row that leaves the ledger is lost."""
    pending = {**BASE, LEDGER: LEDGER_HEADER + "R01\ttests/a.py::t\tpending\tpending\t\n"}
    replayed = {**BASE, LEDGER: LEDGER_HEADER + "R01\ttests/a.py::t\tred\tpass\tab12\n"}

    assert "B2" not in pure_rules(pending, replayed)
    assert "B2" in pure_rules(pending, {**BASE, LEDGER: LEDGER_HEADER})
    assert "B2" in pure_rules(replayed, {**BASE, LEDGER: LEDGER_HEADER.replace("id", "bug")})


BUGS_HEADER = "id\ttest\tfix_commits\treplay\n"


def _open_bug_tree(bugs: str, ledger: str, retro: str) -> dict:
    return {**BASE, seeds.BUGS: BUGS_HEADER + "R01\ttests/a.py::t\t2222222\tpublic\n" + bugs,
            LEDGER: LEDGER_HEADER + ledger, seeds.RETRO: "id\ttest\n" + retro}


OPEN_BUG = _open_bug_tree(
    "R98\ttests/a.py::t_v6\t978a6c9\topen\nR98\ttests/a.py::t_green\t978a6c9\topen\n",
    "R98\ttests/a.py::t_v6\topen\topen\t\nR98\ttests/a.py::t_green\topen\topen\t\n",
    "R98\ttests/a.py::t_v6\nR98\ttests/a.py::t_green\n")
LANDED_BUG = _open_bug_tree("R98\ttests/a.py::t_v6\t9703f4b\tpublic\n",
                            "R98\ttests/a.py::t_v6\tred\tpass\tab12\n", "R98\ttests/a.py::t_v6\n")


def test_an_open_bug_s_rows_follow_its_fix_when_it_lands():
    """A bug bugs.tsv marks `open` waits on a fix off main, and a cherry-pick lands that
    fix as other commits, so its bugs.tsv, retro.tsv and ledger rows name the landed
    commits and drop a pair that never caught it: B2 holds while the bug keeps a
    bugs.tsv row. Every other row still stays byte for byte."""
    settled_edit = LANDED_BUG[seeds.BUGS].replace("2222222", "3333333")

    assert "B2" not in pure_rules(OPEN_BUG, LANDED_BUG)
    assert "B2" in pure_rules(OPEN_BUG, {**LANDED_BUG, seeds.BUGS: BUGS_HEADER})
    assert "B2" in pure_rules(OPEN_BUG, {**LANDED_BUG, seeds.BUGS: settled_edit})
    assert "B2" in pure_rules(LANDED_BUG, _open_bug_tree("", "", ""))


REWRITTEN = "tests/accuracy/suite_strength/retro/rewritten.tsv"
REWRITTEN_HEADER = "old_commit\tnew_commit\treason\n"


def _rewritten(*pairs: tuple[str, str]) -> str:
    return REWRITTEN_HEADER + "".join(f"{old}\t{new}\tsame tree\n" for old, new in pairs)


def test_a_row_names_the_twin_rewritten_tsv_declares_for_a_rewritten_commit():
    """A history rewrite gives a commit a new name, and a row that names the old one
    replays from no clone of main. rewritten.tsv declares each old name's twin, and a
    row may swap an old name for its twin and nothing else; the declarations only
    grow."""
    twin = {**LANDED_BUG, seeds.BUGS: LANDED_BUG[seeds.BUGS].replace("2222222", "4444444"),
            REWRITTEN: _rewritten(("2222222", "4444444"))}
    other_cell = {**twin, seeds.BUGS: twin[seeds.BUGS].replace("public", "bundle", 1)}

    assert "B2" not in pure_rules(LANDED_BUG, twin)
    assert "B2" in pure_rules(LANDED_BUG, {**twin, REWRITTEN: _rewritten()})
    assert "B2" in pure_rules(LANDED_BUG, {**twin, REWRITTEN: _rewritten(("2222222", "5555555"))})
    assert "B2" in pure_rules(LANDED_BUG, other_cell)
    assert "B2" in pure_rules(twin, {**twin, REWRITTEN: _rewritten()})


# --- the scenarios -------------------------------------------------------------------------

def _edited_metric_row(tree):
    return seeds.replace(tree, seeds.DIGESTS, "0123456789abcdef", "fedcba9876543210")


def _golden_relocked_under_an_old_change(tree):
    return seeds.relock(seeds.replace(tree, seeds.WORKLIST, "12", "13"), "C2", seeds.WORKLIST)


def _golden_changed_lock_untouched(tree):
    return seeds.replace(tree, seeds.WORKLIST, "12", "13")


def _defect_to_fixed_with_no_fix_change(tree, key="C3"):
    head = seeds.replace(tree, seeds.RULINGS, "\t2\t1\tdefect\t", "\t1\t1\tfixed\t")
    head = seeds.change(head, key, "none", "", reason="the ?? row now agrees")
    return seeds.relock(head, key, seeds.RULINGS)


REACH_NODE = ("tests/accuracy/suite_strength/test_calc_reach.py::"
              "test_each_calc_function_runs_on_the_golden_run_or_its_independent_test"
              "[Cognitive complexity]")
# R-D2 as a reach row: it judges whether the golden run reaches the calc, not the calc's value.
BASE_REACH = seeds.relock(seeds.replace(BASE, seeds.RULINGS, f"{seeds.SEED_TEST}::test_cognitive",
                                        REACH_NODE), "C2", seeds.RULINGS)


def _defect_to_fixed_named(tree, key="C3"):
    """R-D2 from defect to fixed under a kind-none change whose reason names the row."""
    head = seeds.replace(tree, seeds.RULINGS, "\t2\t1\tdefect\t", "\t1\t1\tfixed\t")
    head = seeds.change(head, key, "none", "", reason="R-D2 reads fixed: the golden run reaches it")
    return seeds.relock(head, key, seeds.RULINGS)


def _deleted_rulings_row(tree, key="C3"):
    line = next(line for line in tree[seeds.RULINGS].splitlines() if line.startswith("R-D5\t"))
    head = seeds.replace(tree, seeds.RULINGS, line + "\n", "")
    head = seeds.change(head, key, "none", "", reason="the tie ruling is gone")
    return seeds.relock(head, key, seeds.RULINGS)


def _declared_definition(tree):
    head = seeds.fixed_crap(tree, kind="definition", bug=False)
    head = seeds.append(head, seeds.RULINGS, "R-F1", "CRAP score", "kit.exact",
                        "a function every test reaches", "1.0", "1.0", "definition",
                        "https://www.artima.com/weblogs/viewpost.jsp?thread=210575#crap",
                        "README.md#crap", f"{seeds.SEED_TEST}::test_crap", "")
    head = seeds.moved(head, "C3", [(seeds.SCORED, "src/a.py", "f1", "crap", "1.5", "1.0",
                                     "kit.exact", "1.0", "R-F1")])
    head = seeds.append(head, seeds.HAND, 1, "1.0", "1.0", "Savoia and Evans (2007): cov 1 "
                                                           "leaves ccn")
    head = seeds.relock(head, "C3", seeds.RULINGS, seeds.HAND)
    return seeds.replace(head, "README.md", "+ ccn.", "+ ccn; full coverage leaves ccn.")


def _lock_names_an_undeclared_change(tree):
    return seeds.relock(seeds.replace(tree, seeds.WORKLIST, "12", "13"), "C9", seeds.WORKLIST)


def _ruling_under_a_fix(tree, calc="Cognitive complexity"):
    """R-D2 from defect to fixed (crapkit 2 to 1), or into another calc, under a
    fix that names Cognitive complexity."""
    head = (seeds.replace(tree, seeds.RULINGS, "\t2\t1\tdefect\t", "\t1\t1\tfixed\t")
            if calc == "Cognitive complexity" else seeds.replace(
                tree, seeds.RULINGS, "R-D2\tCognitive complexity\t", f"R-D2\t{calc}\t"))
    head = seeds.change(head, "C3", "fix", "Cognitive complexity")
    return seeds.with_bug(seeds.changelog(seeds.relock(head, "C3", seeds.RULINGS), "C3"))


def _golden_gone_from_the_lock(tree):
    head = {path: text for path, text in tree.items() if path != seeds.WORKLIST}
    return seeds.relock(head, "C2")


TABLES = 'ANALYSIS_VERSIONS = {\n    "go": 11,\n    "python": 11,\n}\n'
READERS = 'READER_VERSIONS = {"istanbul": 1, "coveragepy": 1}\n'
SMALL_TOML = '[[lane]]\nname = "py"\nparser = "coveragepy"\nscopes = ["py"]\n'
SUFFIXES = 'LANGUAGE_EXTENSIONS = {"python": (".py",), "go": (".go",)}\n'


def _numbered(tree: dict[str, str], languages: str = TABLES, readers: str = READERS,
              body: str = "") -> dict[str, str]:
    """The tree with analyze.py's two number tables and coverage_format.py's
    readers, `body` appended to analyze.py."""
    return {**tree, seeds.ANALYZE: tree[seeds.ANALYZE] + languages + body,
            cc.COVERAGE_FORMAT: readers + "def lane_format(lane):\n    return lane\n"}


def _per_number(tree: dict[str, str], python: int = 11, go: int = 11,
                coveragepy: int = 1) -> dict[str, str]:
    """The tree under the per-number tables, its small corpus measured by one
    coveragepy lane over scope py."""
    tables = f'ANALYSIS_VERSIONS = {{\n    "go": {go},\n    "python": {python},\n}}\n'
    readers = f'READER_VERSIONS = {{"istanbul": 1, "coveragepy": {coveragepy}}}\n'
    return {**_numbered(tree, tables, readers), cc.LANGUAGE_MAP: SUFFIXES,
            f"{cc.SMALL_CORPUS}/crapkit.toml": SMALL_TOML}


def _go_raised_for_a_python_fix(tree):
    """A declared Python ccn fix that raises the go number in place of python's."""
    return seeds.replace(seeds.fixed_ccn(tree), seeds.ANALYZE, '"go": 11', '"go": 12')


F1_CRAP = (seeds.SCORED, "src/a.py", "f1", "crap", "1.5", "1.0", "kit.exact", "1.0", "")


def _crap_fixed_in_turn(tree, c3=None, c4=(F1_CRAP,)):
    """fixed_ccn's C3 moves parse's ccn and CRAP in scored.tsv and inventory.tsv, then
    C4 fixes f1's CRAP (1.5 to 1.0) and relocks scored.tsv after it, so the lock row
    names C4 alone. `c3` replaces C3's moved rows (None keeps its seven) and `c4` is C4's."""
    head = seeds.fixed_ccn(tree)
    head = seeds.moved(head, "C3", list(seeds.ccn_cells() if c3 is None else c3))
    head = {**head, seeds.SCORED: seeds.scored(seeds.scored_rows(f_crap={1: "1.0"}))}
    head = seeds.relock(seeds.change(head, "C4", "fix", "CRAP score", analysis="13"), "C4",
                        seeds.SCORED)
    head = seeds.replace(seeds.changelog(seeds.moved(head, "C4", list(c4)), "C4"),
                         seeds.ANALYZE, "ANALYSIS_VERSION = 12", "ANALYSIS_VERSION = 13")
    return seeds.with_bug(seeds.with_digest(head, "13", "C4"), "R03")


FAILING = {
    "a python ccn fix that raises the go number": (_per_number(BASE_CCN8),
                                                   _go_raised_for_a_python_fix, {"B12"}),
    "an edited metric-digests row": (BASE, _edited_metric_row, {"B1"}),
    "a golden relocked under an old change": (BASE, _golden_relocked_under_an_old_change,
                                              {"B5", "B10"}),
    "a golden changed with the lock untouched": (BASE, _golden_changed_lock_untouched,
                                                 {"T2", "B10"}),
    "a fix row with no bugs row": (BASE, lambda tree: seeds.fixed_crap(tree, bug=False), {"B7"}),
    "defect to fixed with no fix row": (BASE, _defect_to_fixed_with_no_fix_change, {"B9"}),
    "a calc row read fixed under a none change naming it": (BASE, _defect_to_fixed_named, {"B9"}),
    "a reach row read fixed under a none change naming no row": (
        BASE_REACH, _defect_to_fixed_with_no_fix_change, {"B9"}),
    "a moved calc not declared": (BASE_CCN8,
                                  lambda tree: seeds.fixed_ccn(tree, calcs="CRAP score"),
                                  {"B10"}),
    "over-declared calcs": (BASE, lambda tree: seeds.fixed_crap(
        tree, calcs="CRAP score; Cognitive complexity"), {"B10"}),
    "a definition with no docs or rulings change": (BASE, lambda tree: seeds.fixed_crap(
        tree, kind="definition", bug=False), {"B8"}),
    "a deleted rulings row": (BASE, _deleted_rulings_row, {"B2"}),
    "a lowered floor": (BASE, lambda tree: seeds.replace(tree, seeds.FLOORS, "\t95", "\t90"),
                        {"B3"}),
    "a dropped test count": (BASE, lambda tree: seeds.replace(tree, seeds.COUNTS, "\t3", "\t2"),
                             {"B4"}),
    "a calc-module diff with no change row": (BASE, seeds.module_changed, {"B6"}),
    "a calc-module diff under a change naming another module's calc": (
        BASE_CCN8, lambda tree: seeds.module_changed(seeds.fixed_ccn(tree)), {"B6"}),
    "an analyze.py edit beyond the version bump under a CRAP fix": (
        BASE, lambda tree: seeds.reader_changed(seeds.fixed_crap(tree)), {"B6"}),
}
CLEAN = {
    "a python ccn fix that raises the python number": (
        _per_number(BASE_CCN8), lambda tree: seeds.replace(
            seeds.fixed_ccn(tree), seeds.ANALYZE, '"python": 11', '"python": 12')),
    "a declared fix": (BASE, seeds.fixed_crap),
    "a declared ccn fix": (BASE_CCN8, seeds.fixed_ccn),
    "a declared definition": (BASE, _declared_definition),
    "a module refactor declared as none": (BASE, lambda tree: seeds.change(
        seeds.module_changed(tree), "C3", "none", "", reason="a comment, nothing moves")),
    "a CRAP fix in score.py with the ANALYSIS_VERSION bump": (
        BASE, lambda tree: seeds.module_changed(seeds.fixed_crap(tree))),
    "a fix of a calc no golden shows": (BASE, seeds.fixed_gate),
    "a none change next to a fix": (BASE_CCN8, lambda tree: seeds.change(
        seeds.module_changed(seeds.fixed_ccn(tree)), "C4", "none", "",
        reason="a comment in score.py")),
    "two fixes relocking scored.tsv in turn": (BASE_CCN8, _crap_fixed_in_turn),
    "a ruling fixed under a fix naming its calc": (BASE, _ruling_under_a_fix),
    "a reach row read fixed under a none change naming it": (BASE_REACH, _defect_to_fixed_named),
}



# --- hand: each scenario on a real two-commit repo ------------------------------------------

def _rules(text: str) -> set[str]:
    return set(re.findall(r"^(T\d|B\d+) ", text, re.M))


def git_verdict(make_repo, *trees: dict) -> tuple[int, str]:
    top = seeds.seeded(make_repo, *trees)
    return cc.check(top, f"HEAD~{len(trees) - 1}", "HEAD", lizard=LIZARD)


@pytest.mark.process
@pytest.mark.parametrize("name", sorted(FAILING))
def test_each_rule_fails_its_seeded_repo(make_repo, name):
    base, edit, expected = FAILING[name]

    code, text = git_verdict(make_repo, base, edit(base))

    assert (code, _rules(text)) == (1, expected), text
    assert "moved calcs:" in text and "  fix: " in text


@pytest.mark.process
@pytest.mark.parametrize("name", sorted(CLEAN))
def test_a_declared_change_passes_its_seeded_repo(make_repo, name):
    base, edit = CLEAN[name]

    code, text = git_verdict(make_repo, base, edit(base))

    assert (code, text.splitlines()[0][:21]) == (0, "change control: pass "), text


def _many_moved(tree):
    rows = seeds.scored_rows(f_cov="0.5", f_crap={k: "1.125" for k in range(1, 12)})
    return seeds.module_changed({**tree, seeds.SCORED: seeds.scored(rows)})


@pytest.mark.process
def test_a_failure_prints_the_moved_calcs_the_first_ten_rows_and_the_fix(make_repo):
    """f1 to f11 lose half their coverage: 11 cov cells and 11 CRAP cells, (1 - 0.5)^3 + 1
    = 1.125 each, under a module edit nobody declared."""
    code, text = git_verdict(make_repo, BASE, _many_moved(BASE))

    assert code == 1
    assert "moved calcs: CRAP score (11 cells), Function coverage ratio (11 cells)" in text
    assert "moved rows (first 10 of 22):" in text
    shown = [line for line in text.splitlines() if line.startswith(f"  {seeds.SCORED}\t")]
    assert len(shown) == 10
    assert f"  {seeds.SCORED}\tsrc/a.py\tf1\tcov\t1.0\t0.5\t-" in shown
    assert f"  {seeds.SCORED}\tsrc/a.py\tf10\tcrap\t1.0\t1.125\tkit.exact 1.125" in shown
    assert ('fix: python tools/accuracy/change_control.py declare C3 --kind fix --calcs '
            '"Function coverage ratio"') in text
    assert {"B6", "B10", "T2", "T5"} <= _rules(text)


# --- metamorphic: one diff in two commits ----------------------------------------------------

def _halves(base: dict, head: dict) -> dict:
    """base with the first half (by path) of the diff to head applied."""
    delta = sorted(seeds.delta(base, head).items())
    first = dict(delta[:len(delta) // 2])
    tree = {**base, **{path: text for path, text in first.items() if text is not None}}
    return {path: text for path, text in tree.items() if first.get(path, "") is not None}


SPLIT = ("a fix row with no bugs row", "a moved calc not declared", "a deleted rulings row")


@pytest.mark.process
@pytest.mark.parametrize("name", [*SPLIT, "a declared fix"])
def test_a_diff_split_over_two_commits_gets_the_same_verdict(make_repo, name):
    base, edit, *_ = FAILING.get(name) or CLEAN[name]
    head = edit(base)

    whole = git_verdict(make_repo, base, head)
    split = git_verdict(make_repo, base, _halves(base, head), head)

    assert (split[0], _rules(split[1])) == (whole[0], _rules(whole[1]))


# --- model: independent edits drawn together --------------------------------------------------

EDITS = {
    "metric": _edited_metric_row,
    "floor": lambda tree: seeds.replace(tree, seeds.FLOORS, "\t95", "\t90"),
    "count": lambda tree: seeds.replace(tree, seeds.COUNTS, "\t3", "\t2"),
    "module": seeds.module_changed,
    "ruling fixed": lambda tree: _defect_to_fixed_with_no_fix_change(tree, "C4"),
    "ruling deleted": lambda tree: _deleted_rulings_row(tree, "C5"),
    "surface": _golden_relocked_under_an_old_change,
}
FIXES = {"": lambda tree: tree, "fix": seeds.fixed_crap,
         "fix, no bug": lambda tree: seeds.fixed_crap(tree, bug=False)}


# An edit that breaks its rule whatever else the diff holds.
ALWAYS = {"metric": "B1", "floor": "B3", "count": "B4", "ruling fixed": "B9",
          "ruling deleted": "B2", "surface": "B5"}


def _fresh(edits: set[str], fix: str) -> bool:
    """Each ruling edit brings a fresh kind-none change, and a fix a fresh fix."""
    return bool(fix) or bool(edits & {"ruling fixed", "ruling deleted"})


def _b6(edits: set[str], fix: str) -> bool:
    """A module edit with no fresh change at all; a fresh none change covers a
    module edit that moves nothing."""
    return "module" in edits and not _fresh(edits, fix)


def _b10(edits: set[str], fix: str) -> bool:
    """A moved surface needs its own calc unless a table cell of its golden set moved."""
    return "surface" in edits and not fix


CONDITIONAL = (("B6", _b6), ("B10", _b10), ("B7", lambda edits, fix: fix == "fix, no bug"))


def expected_rules(edits: set[str], fix: str) -> set[str]:
    """The plan's rules applied to the drawn edits, read off its text."""
    always = {ALWAYS[edit] for edit in edits if edit in ALWAYS}
    return always | {rule for rule, hit in CONDITIONAL if hit(edits, fix)}


def _apply(edits: set[str], fix: str) -> dict:
    head = FIXES[fix](BASE)
    for name in sorted(edits):
        head = EDITS[name](head)
    return head


@pure
@given(edits=st.sets(st.sampled_from(sorted(EDITS))), fix=st.sampled_from(sorted(FIXES)))
def test_drawn_edits_break_exactly_the_rules_the_plan_names(edits, fix):
    assert pure_rules(BASE, _apply(edits, fix)) == expected_rules(edits, fix)


@pytest.mark.parametrize("name", sorted(FAILING))
def test_each_scenario_gets_the_same_verdict_in_memory(name):
    base, edit, expected = FAILING[name]

    assert pure_rules(base, edit(base)) == expected


# --- more ways to break a rule, judged in memory ------------------------------------------------

def _unlogged_fix(tree):
    return seeds.without_line(seeds.fixed_crap(tree), "CHANGELOG.md", "- a change.")


def _stale_metric_row(tree):
    return seeds.without_line(seeds.fixed_crap(tree), seeds.DIGESTS, "12\t")


def _swapped_metric_rows(tree):
    first, second = tree[seeds.DIGESTS].splitlines()[1:3]
    return seeds.replace(tree, seeds.DIGESTS, f"{first}\n{second}\n", f"{second}\n{first}\n")


def _hand_row_under_another_packets_calc(tree):
    head = seeds.append(tree, seeds.HAND, 1, "1.0", "1.0", "Savoia and Evans (2007)")
    head = seeds.change(head, "C3", "fix", "Churn counts and recency weight")
    return seeds.relock(seeds.changelog(head, "C3"), "C3", seeds.HAND)


def _silent_none(tree):
    return seeds.change(seeds.module_changed(tree), "C3", "none", "", reason="")


def _misquoted_oracle(tree):
    return seeds.fixed_crap(tree, listed=[(seeds.SCORED, "src/a.py", "f1", "crap", "1.5", "1.0",
                                           "kit.exact", "2.0", "")])


def _disagreement_under_a_ruling_of_another_calc(tree):
    """f1's CRAP set to 1.25, which the formula does not give (1.0), cited under the
    ccn ruling R-CCN."""
    return seeds.fixed_crap(tree, new="1.25", listed=[
        (seeds.SCORED, "src/a.py", "f1", "crap", "1.5", "1.25", "kit.exact", "1.0", "R-CCN")])


MORE_FAILING = {
    "an unknown change kind": (lambda tree: seeds.changelog(
        seeds.change(tree, "C3", "tweak", "CRAP score"), "C3"), {"T3"}),
    "a repeated change id": (lambda tree: seeds.change(tree, "C2", "none", "", reason="again"),
                             {"T3"}),
    "a fix missing from the changelog": (_unlogged_fix, {"T4"}),
    "a stale last metric row": (_stale_metric_row, {"T5"}),
    "metric rows out of order": (_swapped_metric_rows, {"T5", "B1"}),
    "a renamed column in bugs.tsv": (lambda tree: seeds.replace(
        tree, seeds.BUGS, "id\tplatform", "bug\tplatform"), {"B2"}),
    "a survivor added with no reason": (lambda tree: seeds.append(
        tree, seeds.SURVIVORS, "src/crapkit/score.py", "crap", "ab" * 32, "", "2026-09-29"),
                                        {"B3"}),
    "an equivalent added with no evidence": (lambda tree: seeds.append(
        tree, seeds.EQUIVALENT, "src/crapkit/score.py", "crap", "ef" * 32, "", "st", "2026-09-29"),
                                             {"B3"}),
    "a hand row relocked under another packet's calc": (_hand_row_under_another_packets_calc,
                                                        {"B5", "B7", "B10"}),
    "a bug with no retro row": (lambda tree: seeds.without_line(
        seeds.fixed_crap(tree), seeds.RETRO, "R02\t"), {"B7"}),
    "a none change with no reason": (_silent_none, {"B6"}),
    "golden cells moved under a none change": (lambda tree: seeds.fixed_crap(
        tree, kind="none", calcs="", bug=False), {"B6", "B10"}),
    "moved.tsv misses its cell": (lambda tree: seeds.fixed_crap(tree, listed=[]), {"B11"}),
    "moved.tsv misquotes the oracle": (_misquoted_oracle, {"B11"}),
    "a disagreement under a ruling of another calc": (
        _disagreement_under_a_ruling_of_another_calc, {"B11"}),
    "a lock row naming an undeclared change": (_lock_names_an_undeclared_change,
                                               {"T3", "B5", "B10"}),
    "a ruling moved to another calc": (lambda tree: _ruling_under_a_fix(tree, "Nesting depth"),
                                       {"B9", "B10"}),
    "a golden gone from the lock with no change": (_golden_gone_from_the_lock, {"B5"}),
    "a packet gone from the test counts": (lambda tree: seeds.replace(
        tree, seeds.COUNTS, "score_model\t3\n", ""), {"B4"}),
    "the first bugs.tsv row deleted": (lambda tree: seeds.without_line(
        tree, seeds.BUGS, "R01\t"), {"B2"}),
    "a golden cell moved with no change": (lambda tree: {
        **tree, seeds.SCORED: seeds.scored(seeds.scored_rows(f_crap={1: "1.0"}))},
        {"T2", "T5", "B10"}),
    "a metric-digests row written twice": (lambda tree: seeds.append(
        tree, seeds.DIGESTS, *tree[seeds.DIGESTS].splitlines()[-1].split("\t")), {"T5"}),
}


@pytest.mark.parametrize("name", sorted(MORE_FAILING))
def test_each_further_break_fails_its_rule_in_memory(name):
    edit, expected = MORE_FAILING[name]

    assert pure_rules(BASE, edit(BASE)) == expected


# --- what each failure says: the facts a reader acts on, and the command that fixes it ------------
# The wording is the tool's; every fact inside it (the path, the row, the count, the
# calc, the change id the fix should use) is worked out here from the scenario.

DECLARE = "python tools/accuracy/change_control.py declare"
ANY_DECLARE = f'{DECLARE} <id> --kind <kind> --calcs "<calc>" --reason "<why>"'
T5_FIX = (f"declare the move with `{ANY_DECLARE}` after raising the number of each language "
          "(ANALYSIS_VERSIONS in src/crapkit/analyze.py) or coverage reader (READER_VERSIONS in "
          "src/crapkit/coverage_format.py) it moves and ANALYSIS_VERSION in "
          "src/crapkit/analyze.py; never edit an old row")
NAME_ONE = ("name one of them in the change's calcs, or declare the edit as a change that "
            "moves nothing: ")
WORKLIST_B10 = ("B10", "moved calc not declared: Queue admission and floors or Worklist ranking "
                       "and dormant list",
                f'{DECLARE} C3 --kind fix --calcs "Worklist ranking and dormant list" '
                '--reason "<why>"')
FIX_BUGS = ("add a row per fixed bug to tests/accuracy/suite_strength/retro/bugs.tsv with its "
            "before and fix commits")
SCORE_CALCS = "CRAP score; Cognitive complexity; Pre-commit gate; ccn_std, ccn_mod and gated ccn"


def _sha12(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def _last_digest(tree: dict) -> str:
    return tree[seeds.DIGESTS].splitlines()[-1].split("\t")[3]


def _t5(head: dict, *found: tuple[str, str, str]) -> list[tuple]:
    return [("T5", f"metric-digests.tsv: {text}", T5_FIX) for text in found]


def _facts(name: str, head: dict) -> list[tuple]:
    worklist = BASE[seeds.WORKLIST]
    digest = cc.metric_digest(_tree(head))
    return {
        "an edited metric-digests row": [(
            "B1", f"{seeds.DIGESTS} changed a row the base had; rows only append",
            f"git checkout BASE -- {seeds.DIGESTS}, then declare the move as a new row")],
        "a golden relocked under an old change": [(
            "B5", f"{seeds.WORKLIST} was relocked under C2, a change the base already had",
            ANY_DECLARE), WORKLIST_B10],
        "a golden changed with the lock untouched": [(
            "T2", f"{seeds.WORKLIST} changed with no declared change (lock {_sha12(worklist)}, "
                  f"now {_sha12(worklist.replace('12', '13'))})", ANY_DECLARE), WORKLIST_B10],
        "a fix row with no bugs row": [("B7", "1 fix change(s) (C3) and 0 new bugs.tsv row(s)",
                                        FIX_BUGS)],
        "defect to fixed with no fix row": [(
            "B9", "rulings row R-D2 changed (defect to fixed, crapkit 2 to 1) with no fresh fix "
                  "or definition change naming Cognitive complexity",
            f'{DECLARE} C4 --kind fix --calcs "Cognitive complexity" --reason "<why>"')],
        "a calc row read fixed under a none change naming it": [(
            "B9", "rulings row R-D2 changed (defect to fixed, crapkit 2 to 1) with no fresh fix "
                  "or definition change naming Cognitive complexity",
            f'{DECLARE} C4 --kind fix --calcs "Cognitive complexity" --reason "<why>"')],
        "a reach row read fixed under a none change naming no row": [(
            "B9", "reach row R-D2 changed (defect to fixed, crapkit 2 to 1) and no fresh change "
                  "names R-D2",
            f'{DECLARE} C4 --kind none --reason "<why>", a reason that names R-D2')],
        "a moved calc not declared": [(
            "B10", "moved calc not declared: Python reader: spans, names, inline_body, "
                   "unread-def net or ccn_std, ccn_mod and gated ccn",
            f'{DECLARE} C4 --kind fix --calcs "ccn_std, ccn_mod and gated ccn" --reason "<why>"')],
        "over-declared calcs": [(
            "B10", "declared calc did not move: Cognitive complexity",
            "drop Cognitive complexity from the change's calcs column; a fix the goldens can "
            "show moves a golden row, so add the fixed shape to the small corpus if it is "
            "missing")],
        "a definition with no docs or rulings change": [
            ("B8", "definition C3 edits no docs file (README.md, CONTEXT.md, docs/agent-json.md, "
                   "docs/accuracy.md)", "state the definition where users read it, in the same "
                                        "diff"),
            ("B8", "definition C3: moved rows cite ruling <none>, which this diff neither adds "
                   "nor changes", "add or change the rulings row whose construct covers them"),
            ("B8", "definition C3: no hand or probe row with an outside source exercises CRAP "
                   "score", "add one to that calc's packet, citing its source")],
        "a deleted rulings row": [(
            "B2", f"rulings row R-D5 ({seeds.RULINGS}) is gone",
            "restore it; a ruling that no longer applies moves to `fixed`")],
        "a lowered floor": [(
            "B3", f"{seeds.FLOORS}: floor src/crapkit/score.py fell from 95 to 90",
            "restore the floor; a floor only rises")],
        "a dropped test count": [(
            "B4", "packet score_model collects 2 tests, the base 3",
            "restore the tests; a check is replaced, never dropped")],
        "a calc-module diff with no change row": [(
            "B6", "src/crapkit/score.py holds CRAP score and changed with no declared change "
                  "naming one of them", f'{NAME_ONE}{DECLARE} C3 --kind none --reason "<why>"')],
        "a calc-module diff under a change naming another module's calc": [(
            "B6", "src/crapkit/score.py holds CRAP score and changed with no declared change "
                  "naming one of them", f'{NAME_ONE}{DECLARE} C4 --kind none --reason "<why>"')],
        "an analyze.py edit beyond the version bump under a CRAP fix": [(
            "B6", "src/crapkit/analyze.py holds Cognitive complexity; ccn_std, ccn_mod and gated "
                  "ccn and changed with no declared change naming one of them",
            f'{NAME_ONE}{DECLARE} C4 --kind none --reason "<why>"')],
        "an unknown change kind": [(
            "T3", "CHANGES.tsv: C3 has kind 'tweak', not one of fix, definition, feature, none",
            f"edit the new row in {seeds.CHANGES}")],
        "a repeated change id": [("T3", "CHANGES.tsv: C2 appears 2 times",
                                  f"edit the new row in {seeds.CHANGES}")],
        "a fix missing from the changelog": [(
            "T4", "CHANGELOG.md never names change C3",
            f"add a line to the newest `## X.Y.Z {chr(0x2014)} unreleased` section of "
            "CHANGELOG.md that ends `(accuracy change C3)`")],
        "a stale last metric row": _t5(
            head, "the last row has analysis_version 11, the tree gives 12",
            f"the last row has digest {_last_digest(head)}, the tree gives {digest}"),
        "metric rows out of order": _t5(
            head, "rows are not in ascending version order",
            "the last row has analysis_version 10, the tree gives 11",
            f"the last row has digest 0123456789abcdef, the tree gives {digest}") + [(
                "B1", f"{seeds.DIGESTS} changed a row the base had; rows only append",
                f"git checkout BASE -- {seeds.DIGESTS}, then declare the move as a new row")],
        "a renamed column in bugs.tsv": [(
            "B2", f"{seeds.BUGS} lost or changed 1 row(s) the base had, the first being header id",
            f"restore them from the base (git checkout <base> -- {seeds.BUGS}) and add new rows "
            "below them")],
        "a survivor added with no reason": [(
            "B3", f"{seeds.SURVIVORS}: src/crapkit/score.py/crap/{'ab' * 32} is added with no "
                  "reason", "fill its reason column: why no test can tell the mutant from the "
                            "original")],
        "an equivalent added with no evidence": [(
            "B3", f"{seeds.EQUIVALENT}: src/crapkit/score.py/crap/{'ef' * 32} is added with no "
                  "evidence", "fill its evidence column from `python tools/accuracy/mutation.py` "
                              "(10,000 examples showing equal outputs)")],
        "a hand row relocked under another packet's calc": [
            ("B5", f"{seeds.HAND} moved under C3, which names no calc of packet score_model "
                   f"({SCORE_CALCS})", "name the calc in C3's calcs column"),
            ("B7", "1 fix change(s) (C3) and 0 new bugs.tsv row(s)", FIX_BUGS),
            ("B10", "declared calc did not move: Churn counts and recency weight",
             "drop Churn counts and recency weight from the change's calcs column, or change "
             "the module that holds it")],
        "a bug with no retro row": [("B7", "bug R02 has no retro.tsv row naming its test",
                                     "add `<id>\\t<test node id>` to the owning packet's "
                                     "retro.tsv")],
        "a none change with no reason": [("B6", "change C3 is kind none with no reason",
                                          "give C3 a reason")],
        "golden cells moved under a none change": [
            ("B6", "every fresh change is kind none, yet 1 golden cells moved",
             f'{DECLARE} C4 --kind fix --calcs "CRAP score" --reason "<why>"'),
            ("B10", "moved calc not declared: CRAP score",
             f'{DECLARE} C4 --kind fix --calcs "CRAP score" --reason "<why>"')],
        "moved.tsv misses its cell": [(
            "B11", "changes/C3.moved.tsv lists 0 cells that did not move and misses 1 that did",
            f"rerun the declare: {DECLARE} C3 ... writes it")],
        "moved.tsv misquotes the oracle": [(
            "B11", "changes/C3.moved.tsv records kit.exact 2.0 at src/a.py:f1 crap; kit.exact "
                   "says 1.0", "rerun the declare of C3")],
        "a disagreement under a ruling of another calc": [(
            "B11", "changes/C3.moved.tsv: src/a.py:f1 crap 1.25 disagrees with kit.exact 1.0 and "
                   "ruling R-CCN does not cover that calc and oracle",
            "fix the code, or name the covering ruling with --against-oracle")],
        "a lock row naming an undeclared change": [
            ("T3", f"{seeds.WORKLIST} names change C9, which no CHANGES row declares",
             ANY_DECLARE),
            # the kit's wording for a relock under a change the head lacks too
            ("B5", f"{seeds.WORKLIST} was relocked under C9, a change the base already had",
             ANY_DECLARE), WORKLIST_B10],
        "a ruling moved to another calc": [
            ("B9", "rulings row R-D2 moved from Cognitive complexity to Nesting depth; a ruling "
                   "keeps its calc", "put R-D2 back under Cognitive complexity and add a new "
                                     "rulings row for Nesting depth"),
            ("B10", "declared calc did not move: Cognitive complexity",
             "drop Cognitive complexity from the change's calcs column; a fix the goldens can "
             "show moves a golden row, so add the fixed shape to the small corpus if it is "
             "missing")],
        "a golden gone from the lock with no change": [(
            "B5", f"{seeds.WORKLIST} left the lock with no new change", ANY_DECLARE)],
        "a packet gone from the test counts": [(
            "B4", "packet score_model collects 0 tests, the base 3",
            "restore the tests; a check is replaced, never dropped")],
        "the first bugs.tsv row deleted": [(
            "B2", f"{seeds.BUGS} lost or changed 1 row(s) the base had, the first being R01",
            f"restore them from the base (git checkout <base> -- {seeds.BUGS}) and add new rows "
            "below them")],
        "a golden cell moved with no change": [
            ("T2", f"{seeds.SCORED} changed with no declared change (lock "
                   f"{_sha12(BASE[seeds.SCORED])}, now {_sha12(head[seeds.SCORED])})",
             ANY_DECLARE)] + _t5(
                head, f"the last row has digest {_last_digest(BASE)}, the tree gives {digest}") + [
            ("B10", "moved calc not declared: CRAP score",
             f'{DECLARE} C3 --kind fix --calcs "CRAP score" --reason "<why>"')],
        "a metric-digests row written twice": _t5(
            head, f"row 11/1.24.0/{seeds.corpus_digest(head)}/{digest} appears 2 times"),
        "a python ccn fix that raises the go number": [(
            "B12", f'{golden}: 3 cell(s) moved (ccn, ccn_mod, ccn_std, first src/a.py) and '
                   'ANALYSIS_VERSIONS["python"] in src/crapkit/analyze.py did not rise: raise '
                   f'it, then {DECLARE} C4 --kind fix --calcs "<calc>" --reason "<why>"',
            "raise each number it names by one in this change")
            for golden in (seeds.INVENTORY, seeds.SCORED)],
    }[name]


def _scenario(name: str) -> tuple[dict, dict]:
    if name in FAILING:
        base, edit, _ = FAILING[name]
        return base, edit(base)
    return BASE, MORE_FAILING[name][0](BASE)


@pytest.mark.parametrize("name", sorted({*FAILING, *MORE_FAILING}))
def test_each_break_names_its_facts_and_the_command_that_fixes_it(name):
    base, head = _scenario(name)

    problems, _ = cc.verdict(_tree(base), _tree(head), cc.running(_tree(head), LIZARD))

    assert [(problem.rule, problem.text, problem.fix) for problem in problems] == \
        _facts(name, head)


# --- rulings and hand rows: which ones cover a move -------------------------------------------

B8_HAND = "add one to that calc's packet, citing its source"
OTHER_HAND = "tests/accuracy/verdict_model/hand_verdict.tsv"
OTHER_CALCS = "tests/accuracy/verdict_model/calcs.tsv"
SAVOIA = "Savoia and Evans (2007): cov 1 leaves ccn"


def _f1_at_1_25_cited_under(tree: dict, ruling: str) -> dict:
    """f1's CRAP set to 1.25 where the formula gives 1.0, citing `ruling`."""
    return seeds.fixed_crap(tree, new="1.25", listed=[
        (seeds.SCORED, "src/a.py", "f1", "crap", "1.5", "1.25", "kit.exact", "1.0", ruling)])


def _with_ruling(tree: dict, *cells: str) -> dict:
    head = seeds.append(tree, seeds.RULINGS, *cells, "definition", "https://example.org/rule",
                        "", f"{seeds.SEED_TEST}::test_cognitive", "")
    return seeds.relock(head, "C2", seeds.RULINGS)


def _unsourced_hand_row(tree: dict) -> dict:
    head = seeds.replace(_declared_definition(tree), seeds.HAND, SAVOIA, "observed")
    return seeds.relock(head, "C3", seeds.HAND)


def _other_packet() -> dict:
    tree = {**BASE, OTHER_HAND: "ccn\tcov\tcrap\tsource\n", OTHER_CALCS: seeds._tsv(
        ("calc", "independent_test", "modules", "functions"),
        [("Pre-commit gate", "t::x", seeds.HOOK, f"{seeds.HOOK}:violations")])}
    return seeds.relock(tree, "C1", OTHER_HAND)


def _hand_row_in_another_packet(tree: dict) -> dict:
    head = seeds.replace(_declared_definition(tree), seeds.HAND, f"1\t1.0\t1.0\t{SAVOIA}\n", "")
    head = seeds.append(head, OTHER_HAND, 1, "1.0", "1.0", "Savoia and Evans (2007)")
    return seeds.relock(head, "C3", seeds.HAND, OTHER_HAND)


def _ruling_fixed_under_a_definition(tree: dict) -> dict:
    head = seeds.replace(tree, seeds.RULINGS, "\t2\t1\tdefect\t", "\t1\t1\tfixed\t")
    head = seeds.change(head, "C3", "definition", "Cognitive complexity")
    head = seeds.append(head, seeds.HAND, 1, "1.0", "1.0", "Sonar cognitive complexity v1.7 B1")
    head = seeds.changelog(seeds.relock(head, "C3", seeds.RULINGS, seeds.HAND), "C3")
    return seeds.replace(head, "README.md", "+ ccn.", "+ ccn; `??` adds one to cognitive.")


RULING_WITH_KIT = _with_ruling(BASE, "R-X", "Cognitive complexity", "kit.exact", "x", "1", "1")
COVERING = {
    "a disagreement cited under its own calc's ruling": (
        BASE, lambda tree: _f1_at_1_25_cited_under(tree, "R-D5"), []),
    "a ruling of another calc that names the same oracle": (
        RULING_WITH_KIT, lambda tree: _f1_at_1_25_cited_under(tree, "R-X"), [(
            "B11", "changes/C3.moved.tsv: src/a.py:f1 crap 1.25 disagrees with kit.exact 1.0 "
                   "and ruling R-X does not cover that calc and oracle",
            "fix the code, or name the covering ruling with --against-oracle")]),
    "a definition whose new hand row has no outside source": (BASE, _unsourced_hand_row, [(
        "B8", "definition C3: no hand or probe row with an outside source exercises CRAP score",
        B8_HAND)]),
    "a definition whose sourced hand row sits in another packet": (
        _other_packet(), _hand_row_in_another_packet, [
            ("B5", f"{OTHER_HAND} moved under C3, which names no calc of packet verdict_model "
                   "(Pre-commit gate)", "name the calc in C3's calcs column"),
            ("B8", "definition C3: no hand or probe row with an outside source exercises CRAP "
                   "score", B8_HAND)]),
    "a ruling fixed under a definition naming its calc": (
        BASE, _ruling_fixed_under_a_definition, []),
}


@pytest.mark.parametrize("name", sorted(COVERING))
def test_a_ruling_or_hand_row_covers_only_its_own_calc(name):
    base, edit, expected = COVERING[name]
    head = edit(base)

    problems, _ = cc.verdict(_tree(base), _tree(head), cc.running(_tree(head), LIZARD))

    assert [(problem.rule, problem.text, problem.fix) for problem in problems] == expected


def test_before_the_first_lock_only_the_in_tree_rules_hold():
    """Neither side locked: a calc-module diff passes, a lockable file waits for
    the lock (T2); an emptied CHANGES.tsv on a locked base still fails B2."""
    bare = seeds.uninitialized()
    no_goldens = {path: text for path, text in bare.items() if path not in seeds.LOCKED}
    emptied = {**BASE, seeds.CHANGES: BASE[seeds.CHANGES].splitlines()[0] + "\n"}

    assert pure_rules(no_goldens, seeds.module_changed(no_goldens)) == set()
    assert pure_rules(bare, seeds.module_changed(bare)) == {"T2"}
    assert [(problem.text, problem.fix) for problem in cc.in_tree(
        _tree(bare), cc.running(_tree(bare), LIZARD))] == [(
            f"5 locked files wait for the first lock, the first being {seeds.INVENTORY}",
            "python tools/accuracy/change_control.py lock --initial")]
    assert {"B2"} <= pure_rules(BASE, emptied)


def test_a_survivor_with_a_reason_passes_and_is_printed(capsys):
    """survivors.tsv says why in its reason column; only equivalent.tsv has an
    evidence column, which mutation.py fills from its 10,000 examples."""
    head = seeds.append(BASE, seeds.SURVIVORS, "src/crapkit/score.py", "crap", "cd" * 32,
                        "no test reads the label a refusal prints", "2026-09-29")

    assert pure_rules(BASE, head) == set()
    assert "survivors.tsv adds src/crapkit/score.py/crap/cdcd" in capsys.readouterr().out


# --- golden sets, surfaces and the corpus each set measures -------------------------------------

SESSION = "tests/accuracy/corpus_goldens/goldens/session"
CLAIMS = f"{SESSION}/claims.json"
HISTORY = "tests/accuracy/corpus_goldens/goldens/history/scored.tsv"


def _with_claims(tree: dict, text: str, change: str) -> dict:
    return seeds.relock({**tree, CLAIMS: text}, change, CLAIMS)


def _problem_texts(base: dict, head: dict) -> list[str]:
    problems, _ = cc.verdict(_tree(base), _tree(head), cc.running(_tree(head), LIZARD))
    return [f"{problem.rule} {problem.text}" for problem in problems]


def test_a_session_file_that_moves_alone_needs_its_own_calc():
    """claims.json moves under a CRAP fix whose goldens did not move."""
    base = _with_claims(BASE, '{"claims": []}\n', "C1")
    head = seeds.with_bug(seeds.changelog(seeds.change(
        _with_claims(base, '{"claims": [1]}\n', "C3"), "C3", "fix", "CRAP score"), "C3"))

    assert sorted(_problem_texts(base, head)) == [
        "B10 declared calc did not move: CRAP score",
        "B10 moved calc not declared: Claim ownership and closing"]


def test_a_session_file_moves_with_a_small_corpus_row_and_needs_nothing_more():
    """The session set measures the small corpus, so f1's moved CRAP explains it."""
    base = _with_claims(BASE, '{"claims": []}\n', "C1")
    head = _with_claims(seeds.fixed_crap(base), '{"claims": [1]}\n', "C3")

    assert _problem_texts(base, head) == []


@pytest.mark.parametrize("path, calcs", [
    (CLAIMS, ("Claim ownership and closing",)),
    (f"{SESSION}/verify.json.stderr", ("verify gate violations",
                                       "Verdict exit code and dirty split")),
    (f"{SESSION}/coverage.json.stderr", ("Coverage run summary",)),
    (f"{SESSION}/worklist-batches.json", ("Batch split",)),
    (f"{SESSION}/mcp-get_trend.json", ("MCP tool results",)),
    (f"{SESSION}/something-new.bin", ("Inventory rows and TSV exports",)),
    ("tests/accuracy/corpus_goldens/goldens/printed/posix.tsv", ("Printed commands",)),
    ("tests/accuracy/corpus_goldens/goldens/printed/win32.tsv", ("Printed commands",)),
])
def test_each_surface_maps_to_its_calc(path, calcs):
    assert cc.surface_calcs(path)[:len(calcs)] == calcs


def test_a_history_row_is_judged_on_the_small_corpus_source(oracle):
    """The history bundle's last commit is the small corpus, so radon reads parse there."""
    oracle("radon")
    tree = _tree({**BASE, HISTORY: seeds.scored(seeds.ccn8())})
    cell = cc.Cell(HISTORY, "src/a.py", "parse", "ccn", "7", "8")

    judged = cc.judge(tree, cell)

    assert (judged.oracle, judged.value, judged.agrees) == ("radon", "7", False)


def test_a_member_set_reads_the_full_corpus(tmp_path, monkeypatch, oracle):
    oracle("radon")
    member = tmp_path / "requests" / "src" / "a.py"
    member.parent.mkdir(parents=True)
    member.write_text(seeds.PARSE.replace("    return text\n", ""), encoding="utf-8")
    monkeypatch.setenv(cc.CORPUS_ENV, str(tmp_path))
    golden = "tests/accuracy/corpus_goldens/goldens/requests/scored.tsv"
    tree = _tree({cc.CORPUS_TOML: '[small]\n\n[member.requests]\ncommit = "x"\n',
                  golden: seeds.scored(seeds.scored_rows())})

    judged = cc.judge(tree, cc.Cell(golden, "src/a.py", "parse", "ccn", "8", "7"))

    assert (cc.corpus_name(tree, golden), judged.oracle, judged.value) == ("requests", "radon", "7")
    assert cc.corpus_name(tree, "tests/accuracy/corpus_goldens/goldens/history/x") == "small"


def test_an_oracle_that_finds_no_function_at_the_start_line_answers_nothing(oracle):
    oracle("radon")
    oracle("complexipy")
    tree = _tree(BASE)
    cell = cc.Cell(seeds.SCORED, "src/a.py", "parse", "ccn", "8", "7")
    moved = cc.Cell(seeds.SCORED, "src/a.py", "f1", "cognitive", "0", "1")

    assert cc.radon_ccn({"start": "2"}, seeds.SMALL) is None
    assert cc.radon_ccn({"start": "1"}, "def parse(:\n") is None
    assert cc.complexipy_cognitive({"start": "1"}, "def parse(:\n") is None
    assert cc.judge(tree, cell).value == "7"
    assert cc.judge(tree, moved).value == "0"


BOX = '''class Box:
    def put(self, x):
        if x and self:
            return x
        return None


def outer(x):
    def inner(y):
        if y:
            return y
        return 0
    return inner(x)
'''


def test_radon_answers_for_a_method_and_a_nested_function(oracle):
    """McCabe by hand: put is 1 + if + `and` = 3 (line 2); inner is 1 + if = 2 (line 9);
    line 1 holds a class, no function."""
    oracle("radon")

    assert [cc.radon_ccn({"start": str(line)}, BOX) for line in (1, 2, 9)] == [None, "3", "2"]


def test_a_stopped_measurement_with_no_phase_or_error_says_so(tmp_path):
    (tmp_path / "base").mkdir()
    (tmp_path / "base" / "failure.json").write_text("{}", encoding="utf-8")

    assert cc.measurement_stopped(tmp_path) == ("change control: skipped, the base measurement "
                                                "stopped in ?: ?")


SEED_HEADER = "id\tdate\tkind\tcalcs\tanalysis_version\tlizard_version\tchangelog\treason\n"
SEED_BASE = {**BASE, cc.SEED_LOCK: "path\tsha256\tchange\nseed/a.json\taaa\tK1\n"
                                   "seed/b.json\tccc\tK1\n",
             cc.SEED_CHANGES: SEED_HEADER + "K1\t2026-09-24\tnone\t\t\t\t\tthe seed goldens\n"}


@pytest.mark.parametrize("edit, text", [
    (lambda lock: lock.replace("aaa", "bbb"),
     "seed/a.json was relocked under K1, a change the base already had"),
    (lambda lock: lock.replace("seed/b.json\tccc\tK1\n", ""),
     "seed/b.json left the lock with no new change"),
])
def test_the_kit_s_seed_lock_follows_the_same_lock_rule(edit, text):
    head = {**SEED_BASE, cc.SEED_LOCK: edit(SEED_BASE[cc.SEED_LOCK])}
    declared = {**head, cc.SEED_CHANGES: head[cc.SEED_CHANGES]
                + "K2\t2026-09-25\tnone\t\t\t\t\tthe seed goldens moved\n"}
    declared = {**declared, cc.SEED_LOCK: declared[cc.SEED_LOCK].replace("bbb\tK1", "bbb\tK2")}

    problems, _ = cc.verdict(_tree(SEED_BASE), _tree(head), cc.running(_tree(head), LIZARD))

    assert [(problem.rule, problem.text) for problem in problems] == [("B5", text)]
    assert pure_rules(SEED_BASE, declared) == set()


class _CountsTable:
    """A stand-in for the coverage packet's counts table: f1 (start 14) with one
    row, f2 (start 18) measured by two lanes. Each row is its own ratio, 1/2."""

    def __init__(self):
        self.read = []

    def table(self, directory: Path) -> dict:
        self.read.append(sorted(path.relative_to(directory).as_posix()
                                for path in directory.rglob("*") if path.is_file()))
        half = Fraction(1, 2)
        return {("src/a.py", 14): [half], ("src/a.py", 18): [half, half]}

    @staticmethod
    def ratio(counts: Fraction) -> Fraction:
        return counts


def test_a_cov_cell_is_judged_by_the_counts_table_on_the_written_out_corpus(monkeypatch):
    stand_in = _CountsTable()
    monkeypatch.setattr(cc, "counts_module", lambda: stand_in)
    tree = _tree(BASE)
    f1 = cc.judge(tree, cc.Cell(seeds.SCORED, "src/a.py", "f1", "cov", "1.0", "0.75"))
    f2 = cc.judge(tree, cc.Cell(seeds.SCORED, "src/a.py", "f2", "cov", "1.0", "0.5"))

    assert (f1.oracle, f1.value, f1.agrees) == ("counts table", "0.5", False)
    assert cc._refusal(f1).startswith("crapkit now says 0.75, counts table says 0.5 at "
                                      "src/a.py:f1 (cov)")
    assert (f2.oracle, f2.value) == ("", "")
    assert stand_in.read == [["src/a.py"]]


@pytest.mark.parametrize("row, crap", [
    ({"ccn": "3", "cov": "0.0", "flag": "cc-only"}, "3.0"),
    ({"ccn": "3", "cov": "0.0", "flag": "excluded"}, "3.0"),
    ({"ccn": "3", "cov": "0.0", "flag": "untested"}, "12.0"),
    ({"ccn": "7", "cov": "0.5", "flag": "measured"}, "13.125"),
    ({"ccn": "7", "cov": "nan?"}, None),
])
def test_the_crap_oracle_follows_the_readme_formula_and_the_cc_only_flag(row, crap):
    """README: CRAP = ccn^2 (1 - cov)^3 + ccn (9 * 1 + 3 = 12, 49 * 0.125 + 7 =
    13.125), and a cc-only or excluded row scores crap = ccn."""
    assert cc.exact_crap(row, None) == crap


def test_an_untested_excluded_or_no_lane_row_reads_cov_0_without_the_counts_table(monkeypatch):
    monkeypatch.setattr(cc, "counts_module", lambda: pytest.fail("the table was read"))

    for flag in ("untested", "excluded", "no-lane"):
        assert cc.counts_cov(_tree(BASE), cc.Cell(seeds.SCORED, "src/a.py", "f1", "cov", "", ""),
                             {"start": "14", "flag": flag}) == "0.0"


def test_without_the_counts_table_a_cov_cell_has_no_oracle():

    judged = cc.judge(_tree(BASE), cc.Cell(seeds.SCORED, "src/a.py", "f1", "cov", "1.0", "0.5"))

    assert cc.counts_module() is None or callable(cc.counts_module().table)
    assert cc.counts_module() is not None or (judged.oracle, judged.value) == ("", "")


# --- the row oracle: Python's ast on a function that appears or goes ---------------------------

F11 = "\n\ndef f11(x):\n    return x\n"


def _without_f11(tree: dict, source: bool) -> dict:
    """f11's row gone from both goldens; with `source`, its def gone from src/a.py too."""
    rows = [row for row in seeds.scored_rows() if row["long_name"] != "f11( x )"]
    head = {**tree, seeds.SCORED: seeds.scored(rows), seeds.INVENTORY: seeds.inventory(rows)}
    return seeds.replace(head, seeds.SOURCE, F11, "") if source else head


def test_a_row_that_goes_moves_one_row_cell_per_golden_table():
    cells = cc.moved_cells(_tree(BASE), _tree(_without_f11(BASE, source=False)))

    assert [cell.key() for cell in cells] == [
        (golden, "src/a.py", "f11", "row", "present", "absent")
        for golden in (seeds.INVENTORY, seeds.SCORED)]


@pytest.mark.parametrize("source, value", [(False, "present"), (True, "absent")])
def test_ast_judges_a_row_that_goes_at_its_base_start_line(source, value):
    """f11's def stands at line 54 of src/a.py (F_START): ast finds it there while
    the source keeps it, and finds nothing once the source drops it too."""
    head = _tree(_without_f11(BASE, source))
    cell = cc.Cell(seeds.SCORED, "src/a.py", "f11", "row", "present", "absent")

    judged = cc.judge(head, cell, _tree(BASE))

    assert (judged.oracle, judged.value, judged.agrees) == ("ast", value, value == "absent")


def test_ast_refuses_a_new_row_where_the_source_has_no_def_of_that_name():
    """A row g at line 2, which is parse's `if not text:`: no def g starts there."""
    rows = seeds.scored_rows()
    rows.append({**rows[1], "long_name": "g( x )", "start": 2, "end": 3})
    head = _tree({**BASE, seeds.SCORED: seeds.scored(rows), seeds.INVENTORY: seeds.inventory(rows)})

    judged = cc.judge(head, cc.Cell(seeds.SCORED, "src/a.py", "g", "row", "absent", "present"))
    kept = cc.judge(head, cc.Cell(seeds.SCORED, "src/a.py", "f11", "row", "absent", "present"))

    assert (judged.oracle, judged.value, judged.agrees) == ("ast", "absent", False)
    assert (kept.oracle, kept.value, kept.agrees) == ("ast", "present", True)


def test_ast_answers_nothing_on_a_source_it_cannot_parse():
    head = seeds.replace(_without_f11(BASE, source=False), seeds.SOURCE, "strict):", "strict)")
    cell = cc.Cell(seeds.SCORED, "src/a.py", "f11", "row", "present", "absent")

    judged = cc.judge(_tree(head), cell, _tree(BASE))

    assert (judged.oracle, judged.value, judged.agrees) == ("", "", True)


@pytest.mark.parametrize("text, oracle, hit", [

    ("radon", "radon", True), ("radon 6.0.1 cc_visit", "radon", True),
    ("kit.exact half-even", "kit.exact", True), ("Radon 6.0.1", "radon", True),
    ("radon_mccabe", "radon", False), ("hand: NIST SP 500-235", "radon", False),
    ("kit.exactly", "kit.exact", False), ("", "radon", False), ("radon", "", False),
])
def test_a_rulings_oracle_cell_names_the_oracle_as_a_word(text, oracle, hit):
    assert cc.names_oracle(text, oracle) is hit


def test_a_version_only_analyze_edit_touches_no_calc():
    bumped = seeds.bump(BASE, "12")
    rows = cc.calcs_of(_tree(BASE))

    assert cc.touched_calcs(rows, {seeds.ANALYZE}, _tree(BASE), _tree(bumped)) == {}
    assert cc.touched_calcs(rows, {seeds.ANALYZE}, _tree(BASE),
                            _tree(seeds.reader_changed(bumped))) == {
        seeds.ANALYZE: ["Cognitive complexity", seeds.CCN]}


def test_an_edit_of_only_the_revision_and_number_tables_touches_no_calc():
    calced = seeds.append(BASE, seeds.CALCS, "Coverage reader", f"{seeds.SEED_TEST}::test_crap",
                          cc.COVERAGE_FORMAT, f"{cc.COVERAGE_FORMAT}:lane_format")
    base = _numbered(calced)
    head = _numbered(seeds.bump(calced, "12"), TABLES.replace('"python": 11', '"python": 12'),
                     READERS.replace('"coveragepy": 1', '"coveragepy": 2'))
    rows = cc.calcs_of(_tree(base))
    changed = {seeds.ANALYZE, cc.COVERAGE_FORMAT}

    assert cc.touched_calcs(rows, changed, _tree(base), _tree(head)) == {}
    fingerprint = _numbered(seeds.bump(calced, "12"), body="def fingerprint():\n    return 'x'\n")
    assert list(cc.touched_calcs(rows, changed, _tree(base), _tree(fingerprint))) == [
        seeds.ANALYZE]


# --- pieces the verdict rests on -----------------------------------------------------------------


def test_the_metric_digest_is_the_documented_fields_hashed():
    """One scored row, its digest line written out from the docstring's field order:
    path, handle, ccn_std, ccn_mod, ccn, cognitive, nesting, nloc, params, start,
    end, CRAP at 4 dp (half even) and cov."""
    row = seeds.scored_rows()[:1]
    line = "src/a.py\tparse\t7\t7\t7\t8\t2\t11\t2\t1\t11\t13.1250\t0.5"

    tree = _tree({seeds.SCORED: seeds.scored(row)})

    assert cc.metric_digest(tree) == hashlib.sha256(line.encode()).hexdigest()[:16]


@pytest.mark.parametrize("pattern, path, hit", [
    ("tests/accuracy/*/goldens/**", "tests/accuracy/corpus_goldens/goldens/small/a.tsv", True),
    ("tests/accuracy/*/goldens/**", "tests/accuracy/corpus_goldens/x/goldens.tsv", False),
    ("tests/accuracy/*/probes/**/probes.tsv", "tests/accuracy/analysis_oracles/probes/probes.tsv",
     True),
    ("tests/accuracy/*/probes/**/probes.tsv", "tests/accuracy/a/probes/py/deep/probes.tsv", True),
    ("tests/accuracy/*/rulings.tsv", "tests/accuracy/a/b/rulings.tsv", False),
    ("tests/accuracy/suite_strength/retro/probes/R*.py",
     "tests/accuracy/suite_strength/retro/probes/R12.py", True),
    ("tests/accuracy/**/floors.tsv", "tests/accuracy/floors.tsv", True),
])
def test_patterns_keep_star_inside_one_directory(pattern, path, hit):
    assert cc.matches(path, pattern) is hit


def test_calcs_typed_with_commas_keep_the_names_that_hold_one():
    known = {"CRAP score", seeds.CCN, "Parameter list (params, packet.params)"}

    parsed = cc.parse_calcs("CRAP score,ccn_std, ccn_mod and gated ccn,"
                            "Parameter list (params, packet.params)", known)

    assert parsed == sorted(known)
    assert cc.parse_calcs("CRAP score; Remedy label", known) == ["CRAP score", "Remedy label"]


def test_a_stopped_measurement_is_one_skip_line(tmp_path):
    (tmp_path / "candidate").mkdir()
    (tmp_path / "candidate" / "failure.json").write_text(
        '{"phase": "install", "error": "no wheel"}', encoding="utf-8")

    assert cc.measurement_stopped(tmp_path) == ("change control: skipped, the candidate "
                                                "measurement stopped in install: no wheel")
    assert cc.measurement_stopped(None) is None
    assert cc.measurement_stopped(tmp_path / "absent") is None


@pytest.mark.process
def test_check_exits_0_with_the_skip_line_on_a_stopped_measurement(tmp_path, capsys):
    (tmp_path / "base").mkdir()
    (tmp_path / "base" / "failure.json").write_text('{"phase": "measure", "error": "boom"}',
                                                    encoding="utf-8")

    code = cc.main(["--base", "no-such-ref", "--measured", str(tmp_path)])

    assert code == 0
    assert capsys.readouterr().out.strip() == ("change control: skipped, the base measurement "
                                               "stopped in measure: boom")


def test_the_pushed_heads_are_every_line_that_deletes_nothing():
    zero = "0" * 40
    stdin = (f"refs/heads/a {'1' * 40} refs/heads/a {zero}\n"
             f"(delete) {zero} refs/heads/b {'2' * 40}\n"
             f"refs/heads/c {'3' * 40} refs/heads/c {'4' * 40}\n")

    assert cc.pushed_heads(stdin) == ["1" * 40, "3" * 40]


# --- declare --------------------------------------------------------------------------------------

def _working(make_repo, base: dict, head: dict):
    """A repo holding `base` as its one commit and `head` in its working tree."""
    top = seeds.seeded(make_repo, base)
    seeds.write(top, base, head)
    return top


def _request(kind="fix", calcs=(seeds.CCN,), against=(), key="C3"):
    return cc.Request(key, kind, tuple(calcs), "parse's ccn moved", tuple(against), "2026-09-24")


def _declare(top: Path, request) -> str:
    return cc.declare(top, request, "HEAD", regenerate_goldens=False, lizard=LIZARD)


@pytest.mark.process
def test_declare_refuses_a_move_the_oracle_disagrees_with(make_repo, oracle):
    oracle("radon")
    top = _working(make_repo, BASE, seeds.ccn9(BASE))

    with pytest.raises(cc.ChangeControlError) as refused:
        _declare(top, _request())

    assert str(refused.value).startswith(
        "declare refused:\n  crapkit now says 9, radon says 7 at src/a.py:parse (ccn): this looks "
        "like a regression, fix the code; if crapkit is right to differ, name the rulings row "
        "that covers it with --against-oracle <ruling-id>\n")
    assert "\nmoved calcs: " in str(refused.value)
    assert not (top / cc.MOVED).exists()


@pytest.mark.process
def test_declare_takes_a_disagreement_a_named_ruling_covers(make_repo, oracle):
    oracle("radon")
    top = _working(make_repo, BASE, seeds.ccn9(BASE))

    text = _declare(top, _request(against=("R-D5", "R-CCN")))

    moved = cc.rows((top / cc.MOVED / "C3.moved.tsv").read_bytes())
    assert {(row["column"], row["oracle"], row["oracle_value"], row["ruling"]) for row in moved} \
        == {(column, "radon", "7", "R-CCN") for column in ("ccn", "ccn_mod", "ccn_std")} \
        | {("crap", "kit.exact", "19.125", "")}
    assert "ruling(s) R-CCN cover a difference" in text


@pytest.mark.process
def test_declare_refuses_a_crap_the_formula_does_not_give(make_repo):
    head = seeds.replace(BASE, seeds.SCORED, "\tf2( x )\t18\t19\t1\t1\t1\t2\t1\t0\t1.0\tmeasured"
                         "\t1.0\t", "\tf2( x )\t18\t19\t1\t1\t1\t2\t1\t0\t1.0\tmeasured\t1.5\t")
    top = _working(make_repo, BASE, seeds.bump(head, "12"))

    with pytest.raises(cc.ChangeControlError) as refused:
        _declare(top, _request(calcs=("CRAP score",)))

    assert "crapkit now says 1.5, kit.exact says 1.0 at src/a.py:f2 (crap)" in str(refused.value)


@pytest.mark.nightly
@pytest.mark.process
def test_declare_asks_for_the_analysis_bump_a_moved_digest_needs(make_repo):
    head = {**BASE_CCN8, **{path: seeds.base()[path] for path in (seeds.SCORED, seeds.INVENTORY)}}
    top = _working(make_repo, BASE_CCN8, head)

    with pytest.raises(cc.ChangeControlError) as refused:
        _declare(top, _request())

    moved_to = seeds.corpus_digest(head)  # the corpus is unchanged; the metrics moved
    assert moved_to == seeds.corpus_digest(BASE_CCN8)
    assert (f"the metric digest moved from {_last_digest(BASE_CCN8)} to "
            f"{cc.metric_digest(_tree(head))} under analysis 11, lizard 1.24.0: raise "
            "ANALYSIS_VERSION in src/crapkit/analyze.py by one (ANALYSIS_VERSION to 12), then "
            "rerun this declare") in str(refused.value)


@pytest.mark.nightly
@pytest.mark.process
def test_declare_refuses_undeclared_and_over_declared_calcs_and_a_none_that_moves(make_repo):
    head = seeds.bump({**BASE_CCN8, **{path: BASE[path] for path in (seeds.SCORED,
                                                                     seeds.INVENTORY)}}, "12")
    top = _working(make_repo, BASE_CCN8, head)

    with pytest.raises(cc.ChangeControlError) as wrong:
        _declare(top, _request(calcs=("CRAP score", "Cognitive complexity")))
    with pytest.raises(cc.ChangeControlError) as none:
        _declare(top, _request(kind="none", calcs=()))

    assert "moved calc not declared: Python reader: spans, names, inline_body, unread-def net " \
           "or ccn_std, ccn_mod and gated ccn" in str(wrong.value)
    assert "declared calc did not move: Cognitive complexity" in str(wrong.value)
    assert "7 golden cells or files moved; kind none declares a change that moves nothing" \
        in str(none.value)


@pytest.mark.process
def test_a_declared_and_committed_move_passes_the_check(make_repo, oracle):
    """parse's ccn goes from 8 to 7, where radon puts it; declare records it, the
    author adds the CHANGELOG line, the bug and its retro row, and the push passes."""
    oracle("radon")
    head = seeds.bump({**BASE_CCN8, **{path: BASE[path] for path in (seeds.SCORED,
                                                                     seeds.INVENTORY)}}, "12")
    top = _working(make_repo, BASE_CCN8, head)

    text = _declare(top, _request())
    tree = {path: (top / path).read_text(encoding="utf-8") for path in cc.DirTree(top).paths()}
    tree = seeds.with_bug(seeds.changelog(tree, "C3"))
    for path in (seeds.BUGS, seeds.RETRO, "CHANGELOG.md"):
        (top / path).write_bytes(tree[path].encode("utf-8"))
    repos.git(top, "add", "-A")
    repos.git(top, "commit", "-q", "-m", "fix parse's ccn", date=repos.EPOCH + 120)

    code, verdict = cc.check(top, "HEAD~1", "HEAD", lizard=LIZARD)
    assert "7 golden cells moved, 7 judged by an oracle" in text
    assert ("metric-digests: new row for analysis 12, lizard 1.24.0 (ANALYSIS_VERSION was 11 at "
            "the base)") in text
    assert "- parse's ccn moved. (accuracy change C3)" in text
    assert code == 0, verdict


@pytest.mark.nightly
@pytest.mark.process
def test_a_second_declare_in_the_same_diff_answers_only_for_what_is_left(make_repo, oracle):
    """C3 declares parse's ccn fix; a comment in score.py then goes under a kind none
    C4, which does not see the seven cells C3 already relocked."""
    oracle("radon")
    head = seeds.module_changed(seeds.bump(
        {**BASE_CCN8, **{path: BASE[path] for path in (seeds.SCORED, seeds.INVENTORY)}}, "12"))
    top = _working(make_repo, BASE_CCN8, head)

    _declare(top, _request())
    text = _declare(top, _request(kind="none", calcs=(), key="C4"))

    assert text.startswith("declared C4 (none: no calc): 0 locked files relocked, 0 golden "
                           "cells moved, 0 judged by an oracle")


@pytest.mark.nightly
@pytest.mark.process
def test_an_edited_metric_row_is_restored_from_the_base_commit(make_repo):
    top = seeds.seeded(make_repo, BASE, _edited_metric_row(BASE))
    base = repos.git(top, "rev-parse", "HEAD~1").strip()

    code, text = cc.check(top, "HEAD~1", "HEAD", lizard=LIZARD)

    assert code == 1
    assert (f"  fix: git checkout {base} -- {seeds.DIGESTS}, then declare the move as a new "
            "row") in text


@pytest.mark.process
def test_declare_refuses_a_row_that_goes_while_its_def_stays(make_repo):
    top = _working(make_repo, BASE, seeds.bump(_without_f11(BASE, source=False), "12"))

    with pytest.raises(cc.ChangeControlError) as refused:
        _declare(top, _request(calcs=(cc.SPAN,)))

    text = str(refused.value)
    assert "crapkit now says absent, ast says present at src/a.py:f11 (row)" in text
    assert f"  {seeds.SCORED}\tsrc/a.py\tf11\trow\tpresent\tabsent\tast present" in text


@pytest.mark.nightly
@pytest.mark.process
def test_a_row_that_goes_with_its_def_is_declared_and_passes_the_check(make_repo):
    """f11 leaves the corpus and both goldens: ast finds no def at line 54, so the
    two row cells agree, and the check re-judges them against the base's rows."""
    top = _working(make_repo, BASE, seeds.bump(_without_f11(BASE, source=True), "12"))

    text = _declare(top, _request(kind="feature", calcs=(cc.SPAN,)))
    tree = seeds.changelog({path: (top / path).read_text(encoding="utf-8")
                            for path in cc.DirTree(top).paths()}, "C3")
    (top / "CHANGELOG.md").write_bytes(tree["CHANGELOG.md"].encode("utf-8"))
    repos.git(top, "add", "-A")
    repos.git(top, "commit", "-q", "-m", "drop f11", date=repos.EPOCH + 120)

    code, verdict = cc.check(top, "HEAD~1", "HEAD", lizard=LIZARD)
    moved = cc.rows((top / cc.MOVED / "C3.moved.tsv").read_bytes())
    assert "2 golden cells moved, 2 judged by an oracle" in text
    assert {(row["column"], row["oracle"], row["oracle_value"]) for row in moved} == {
        ("row", "ast", "absent")}
    assert code == 0, verdict


def _unscored_f11() -> dict:
    """BASE with f11's def in the corpus and no f11 row in either golden: a file
    crapkit did not read yet, such as one whose extension is upper case. Its
    lock and its analysis-11 digest row are this tree's own."""
    tree = _without_f11(BASE, source=False)
    kept = "".join(line + "\n" for line in tree[seeds.DIGESTS].splitlines()[:2])
    tree = seeds.relock({**tree, seeds.DIGESTS: kept}, "C2", seeds.SCORED, seeds.INVENTORY)
    return seeds.with_digest(tree, "11", "C2")


def _scored_f11(tree: dict) -> dict:
    """crapkit reads the file now: f11's rows appear in both goldens."""
    return {**tree, seeds.SCORED: BASE[seeds.SCORED], seeds.INVENTORY: BASE[seeds.INVENTORY]}


@pytest.mark.process
def test_a_function_crapkit_starts_to_score_is_declared_under_the_running_version(make_repo):
    """f11's def was in the corpus all along, and its rows appear in both goldens.
    That moves no function that was there, so the metric digest takes a second
    row under analysis 11 with no bump, and the check passes the commit."""
    base = _unscored_f11()
    top = _working(make_repo, base, _scored_f11(base))

    text = _declare(top, _request(calcs=(cc.SPAN,)))
    tree = seeds.with_bug(seeds.changelog({path: (top / path).read_text(encoding="utf-8")
                                           for path in cc.DirTree(top).paths()}, "C3"))
    for path in (seeds.BUGS, seeds.RETRO, "CHANGELOG.md"):
        (top / path).write_bytes(tree[path].encode("utf-8"))
    repos.git(top, "add", "-A")
    repos.git(top, "commit", "-q", "-m", "score f11", date=repos.EPOCH + 120)

    code, verdict = cc.check(top, "HEAD~1", "HEAD", lizard=LIZARD)
    last = cc.rows((top / cc.DIGESTS).read_bytes())[-1]
    assert ("metric-digests: new row for analysis 11, lizard 1.24.0 (ANALYSIS_VERSION was 11 at "
            "the base)") in text
    assert (last["analysis_version"], last["digest"], last["change"]) == (
        "11", cc.metric_digest(_tree(BASE)), "C3")
    assert code == 0, verdict


def test_a_digest_row_under_the_base_s_version_breaks_b1_unless_rows_only_appear():
    """A second analysis-11 row is kept for scored rows that appear; one written
    after f1's CRAP moved asks for the bump, as a declare would."""
    moved = seeds.with_digest(
        {**BASE, seeds.SCORED: seeds.scored(seeds.scored_rows(f_crap={1: "1.0"}))}, "11", "C2")
    base = _unscored_f11()
    appeared = seeds.with_digest(_scored_f11(base), "11", "C2")

    problems, _ = cc.verdict(_tree(BASE), _tree(moved), cc.running(_tree(moved), LIZARD))
    assert [(problem.text, problem.fix) for problem in problems if problem.rule == "B1"] == [(
        f"{seeds.DIGESTS} adds a row under analysis 11, lizard 1.24.0, which the base holds, "
        "while scored rows that were there moved",
        "raise ANALYSIS_VERSION in src/crapkit/analyze.py, then declare the move again")]
    assert not {"B1", "T5"} & pure_rules(base, appeared)


@pytest.mark.nightly
@pytest.mark.process
def test_declare_reads_a_staged_edit_of_a_calc_module(make_repo):
    """hook.py holds the pre-commit gate, a calc no golden shows: its fix moves no
    golden, and a staged edit still counts as the diff's."""
    top = _working(make_repo, BASE, seeds.replace(BASE, seeds.HOOK, "row not in marks",
                                                  "row.key not in marks"))
    repos.git(top, "add", "-A")

    text = _declare(top, _request(calcs=("Pre-commit gate",)))

    assert text.startswith("declared C3 (fix: Pre-commit gate): 0 locked files relocked, 0 "
                           "golden cells moved, 0 judged by an oracle")


@pytest.mark.nightly
@pytest.mark.process
def test_declare_none_records_a_change_that_moves_nothing(make_repo):
    top = _working(make_repo, BASE, seeds.module_changed(BASE))
    lock = (top / cc.LOCK).read_bytes()

    text = _declare(top, _request(kind="none", calcs=()))

    assert text.startswith("declared C3 (none: no calc): 0 locked files relocked")
    assert (top / cc.LOCK).read_bytes() == lock
    assert cc.changes_of(cc.DirTree(top))["C3"]["kind"] == "none"


def _cognitive9(tree: dict) -> dict:
    """parse's cognitive at 9, where complexipy gives 8."""
    head = seeds.replace(tree, seeds.SCORED, "add-tests\t8\t1", "add-tests\t9\t1")
    head = seeds.replace(head, seeds.INVENTORY, "\t2\t2\t8\t1\n", "\t2\t2\t9\t1\n")
    return seeds.bump(head, "12")


@pytest.mark.process
def test_declare_judges_python_cognitive_by_complexipy(make_repo, oracle):
    oracle("complexipy")
    top = _working(make_repo, BASE, _cognitive9(BASE))

    with pytest.raises(cc.ChangeControlError) as refused:
        _declare(top, _request(calcs=("Cognitive complexity",)))

    assert "crapkit now says 9, complexipy says 8 at src/a.py:parse (cognitive)" in \
        str(refused.value)


@pytest.mark.nightly
@pytest.mark.process
def test_a_definition_records_its_named_ruling_on_every_cell_of_that_calc(make_repo):
    top = _working(make_repo, BASE_CCN8, seeds.bump(
        {**BASE_CCN8, **{path: BASE[path] for path in (seeds.SCORED, seeds.INVENTORY)}}, "12"))

    _declare(top, _request(kind="definition", against=("R-CCN",)))

    moved = cc.rows((top / cc.MOVED / "C3.moved.tsv").read_bytes())
    assert {(row["column"], row["ruling"]) for row in moved} == {
        ("ccn", "R-CCN"), ("ccn_mod", "R-CCN"), ("ccn_std", "R-CCN"), ("crap", "")}


@pytest.mark.nightly
@pytest.mark.process
def test_declare_refuses_a_lizard_older_than_the_last_metric_row(make_repo):
    head = {**BASE_CCN8, **{path: BASE[path] for path in (seeds.SCORED, seeds.INVENTORY)}}
    top = _working(make_repo, BASE_CCN8, head)

    with pytest.raises(cc.ChangeControlError) as refused:
        cc.declare(top, _request(), "HEAD", regenerate_goldens=False, lizard="1.23.0")

    assert ("analysis 11, lizard 1.23.0 is older than the last metric-digests row (11, 1.24.0)"
            in str(refused.value))


@pytest.mark.nightly
@pytest.mark.process
def test_declare_refuses_a_fix_when_nothing_moved_and_a_reused_id(make_repo):
    top = _working(make_repo, BASE, BASE)

    with pytest.raises(cc.ChangeControlError) as refused:
        _declare(top, _request(key="C2", calcs=("No such calc",)))

    text = str(refused.value)
    assert "nothing moved since the lock; a change that moves nothing is kind none" in text
    assert "C2 is already declared; the next free id is C3" in text
    assert "no calc is named 'No such calc'" in text


# --- what moved, and what a declaration answers for, read on in-memory trees ---------------------

def test_a_column_the_head_adds_moves_on_every_row():
    base = seeds.tool().DictTree({seeds.SCORED: b"path\tlong_name\tstart\tccn\n"
                                                b"src/a.py\tf( )\t1\t2\n"})
    head = seeds.tool().DictTree({seeds.SCORED: b"path\tlong_name\tstart\tccn\tnesting\n"
                                                b"src/a.py\tf( )\t1\t2\t0\n"})

    assert [cell.key() for cell in cc.moved_cells(base, head)] == [
        (seeds.SCORED, "src/a.py", "f", "nesting", "", "0")]


def test_a_row_that_appears_moves_from_absent_to_present():
    rows = seeds.scored_rows()
    rows.append({**rows[1], "long_name": "g( x )", "start": 58, "end": 59})
    head = {**BASE, seeds.SCORED: seeds.scored(rows)}

    assert [cell.key() for cell in cc.moved_cells(_tree(BASE), _tree(head))] == [
        (seeds.SCORED, "src/a.py", "g", "row", "absent", "present")]


def test_a_survivor_the_base_had_without_a_reason_is_left_alone():
    base = seeds.append(BASE, seeds.SURVIVORS, "src/crapkit/score.py", "crap", "ab" * 32, "",
                        "2026-09-28")
    head = seeds.append(base, seeds.SURVIVORS, "src/crapkit/score.py", "crap", "cd" * 32,
                        "no test reads the label a refusal prints", "2026-09-29")

    assert pure_rules(base, head) == set()


def test_an_initialized_tree_with_no_metric_row_says_the_last_row_is_missing():
    tree = {**BASE, seeds.DIGESTS: BASE[seeds.DIGESTS].splitlines()[0] + "\n"}

    texts = [problem.text for problem in cc.in_tree(_tree(tree), cc.running(_tree(tree), LIZARD))]

    assert texts[:2] == ["metric-digests.tsv: the last row has analysis_version <none>, the tree "
                         "gives 11", "metric-digests.tsv: the last row has lizard_version <none>, "
                                     "the tree gives 1.24.0"]


def test_a_corpus_toml_with_no_member_leaves_every_set_on_the_small_corpus():
    tree = _tree({**BASE, cc.CORPUS_TOML: "[small]\npath = 'small'\n"})

    assert cc.corpus_name(tree, "tests/accuracy/corpus_goldens/goldens/requests/scored.tsv") == \
        "small"


def test_a_declaration_answers_for_changed_rulings_and_moved_files_it_did_not_relock():
    """R-D2 goes from defect to fixed and worklist.json moves. Relocked under the
    fresh C3, the file is C3's; relocked under the old C2 it is still to declare."""
    head = seeds.replace(BASE, seeds.RULINGS, "\t2\t1\tdefect\t", "\t1\t1\tfixed\t")
    head = seeds.change(seeds.replace(head, seeds.WORKLIST, "12", "13"), "C3", "fix",
                        "Cognitive complexity")
    changed = frozenset({seeds.WORKLIST, seeds.RULINGS})

    fresh = cc.moves_of(_tree(BASE), _tree(seeds.relock(head, "C3", seeds.WORKLIST)), changed)
    old = cc.moves_of(_tree(BASE), _tree(seeds.relock(head, "C2", seeds.WORKLIST)), changed)

    assert (fresh.surfaces, old.surfaces) == ([], [seeds.WORKLIST])
    assert fresh.more == old.more == {"Cognitive complexity"}


def test_a_declaration_leaves_the_cells_another_fresh_change_lists():
    """C3 moved, relocked and listed parse's cells in scored.tsv; f1's CRAP then moves
    in the same golden. A declaration answers for f1 alone, so no cell is listed twice."""
    head = seeds.fixed_ccn(BASE_CCN8)
    head = {**head, seeds.SCORED: seeds.scored(seeds.scored_rows(f_crap={1: "1.0"}))}

    moves = cc.moves_of(_tree(BASE_CCN8), _tree(head), frozenset({seeds.SCORED}))

    assert [cell.key() for cell in moves.cells] == [F1_CRAP[:6]]


def test_a_relock_keeps_rows_of_files_still_there_and_adds_new_ones():
    head = {path: text for path, text in BASE.items() if path != seeds.WORKLIST}
    head = {**head, "tests/accuracy/score_model/hand_extra.tsv": "a\tsource\n1\tpaper\n"}

    lock, moved = cc._relock(_tree(head), "C3")

    assert moved == ["tests/accuracy/corpus_goldens/goldens/small/worklist.json",
                     "tests/accuracy/score_model/hand_extra.tsv"]
    assert sorted(lock) == sorted([*(path for path in seeds.LOCKED if path != seeds.WORKLIST),
                                   "tests/accuracy/score_model/hand_extra.tsv"])
    assert lock["tests/accuracy/score_model/hand_extra.tsv"][1] == "C3"


@pytest.mark.parametrize("values, answer", [([], None), ([3, 3], "3"), ([3, 4], None)])
def test_an_oracle_answers_only_when_every_function_at_the_line_agrees(values, answer):
    assert cc._one(values) == answer


def test_declare_refuses_before_the_first_lock():
    bare = _tree(seeds.uninitialized())

    with pytest.raises(cc.ChangeControlError, match="the lock is not initialized: run python "
                                                    "tools/accuracy/change_control.py lock "
                                                    "--initial first"):
        cc.plan_declare(bare, bare, _request(kind="none", calcs=()), cc.running(bare, LIZARD))


def test_a_base_from_before_the_first_lock_holds_no_golden_to_move():
    """A branch that brings the suite to a main without it: the base holds no
    lock, no golden and no bugs.tsv, so every golden is new and a new golden moves
    nothing. A fix the head declared against its own first lock (C2) cannot show
    a move here, and B10 judges nothing; the other base-aware rules still hold."""
    bare = seeds.uninitialized()
    main = {path: text for path, text in bare.items()
            if path not in seeds.LOCKED and path not in (seeds.BUGS, seeds.RETRO)}

    assert pure_rules(main, BASE) == set()
    assert "B7" in pure_rules(main, seeds.without_line(BASE, seeds.RETRO, "R01\t"))


def test_the_commit_that_takes_the_first_lock_is_judged_by_the_base_aware_rules():
    """kit-close's commit locks for the first time: the base has no lock, the head
    has one, so a bugs.tsv row the same commit deletes is still refused (B2)."""
    assert "B2" in pure_rules(seeds.uninitialized(),
                              seeds.without_line(BASE, seeds.BUGS, "R01\t"))


def test_a_path_on_one_side_only_changed():
    base = seeds.tool().DictTree({"a.txt": b"1\n", "gone.txt": b"x\n"})
    head = seeds.tool().DictTree({"a.txt": b"1\n", "new.txt": b"y\n"})

    assert cc.changed_paths(base, head) == frozenset({"gone.txt", "new.txt"})


def test_a_changelog_byte_that_is_not_utf8_hides_no_change():
    tree = {path: text.encode("utf-8") for path, text in BASE.items()}
    tree["CHANGELOG.md"] = b"# Changelog\n\xff\n- f1's CRAP. (accuracy change C2)\n"

    assert cc.changelog_problems(seeds.tool().DictTree(tree)) == []


def test_the_first_ten_refusals_and_a_count_of_the_rest():
    assert cc._first_ten([f"r{k}" for k in range(10)]) == [f"r{k}" for k in range(10)]
    assert cc._first_ten([f"r{k}" for k in range(12)])[10:] == [
        "... and 2 more moved cells an oracle disagrees with"]


@pytest.mark.parametrize("path, compiled", [
    ("tests/accuracy/kit/__pycache__/goldens.cpython-312.pyc", True),
    ("tests/accuracy/kit/goldens.pyc", True),
    ("tests/accuracy/kit/__pycache__/notes.txt", True),
    ("tests/accuracy/kit/goldens.py", False),
])
def test_bytecode_is_anything_under_pycache_or_ending_pyc(path, compiled):
    assert cc._bytecode(path) is compiled


def test_a_cell_whose_row_the_tree_lacks_or_whose_column_has_no_oracle_gets_none():
    tree = _tree(BASE)
    nesting = cc.Cell(seeds.SCORED, "src/a.py", "f1", "nesting", "0", "1")

    gone = cc.judge(tree, cc.Cell(seeds.SCORED, "src/a.py", "nope", "crap", "1.0", "2.0"))
    unjudged = cc.judge(tree, nesting)

    assert (gone.oracle, gone.value, unjudged.cell, unjudged.oracle) == ("", "", nesting, "")


def test_table_lines_drop_a_carriage_return_and_blank_lines():
    assert cc.lines(b"a\tb\r\n\r\nc\td\r\n") == ["a\tb", "c\td"]


def test_a_golden_table_on_one_side_only_moves_no_cell():
    history = "tests/accuracy/corpus_goldens/goldens/history/scored.tsv"
    head = {**BASE, history: BASE[seeds.SCORED]}

    assert cc.moved_cells(_tree(BASE), _tree(head)) == []
    assert cc.moved_cells(_tree(head), _tree(BASE)) == []


def test_every_fresh_change_keeps_its_listing_problem():
    """C3 relocks scored.tsv and C4 relocks inventory.tsv; C3's moved.tsv lists
    nothing, C4's lists its cells. C3's problem stays reported after C4 is read."""
    head = seeds.fixed_ccn(BASE_CCN8)
    head = seeds.relock(seeds.change(head, "C4", "fix", seeds.CCN), "C4", seeds.INVENTORY)
    inventory = [cell for cell in seeds.ccn_cells() if cell[0] == seeds.INVENTORY]
    head = seeds.moved(seeds.moved(head, "C3", []), "C4", inventory)

    assert _b11(BASE_CCN8, head) == [
        "changes/C3.moved.tsv lists 0 cells that did not move and misses 4 that did"]


def _b11(base: dict, head: dict) -> list[str]:
    problems, _ = cc.verdict(_tree(base), _tree(head), cc.running(_tree(head), LIZARD))
    return [problem.text for problem in problems if problem.rule == "B11"]


def test_two_fresh_changes_relocking_one_golden_in_turn_each_answer_for_their_own_cells():
    """C3 and then C4 move and relock scored.tsv, so its lock row names C4 alone. Five of
    its cells moved: C3 lists parse's four, C4 lists f1's one, and the diff is clean."""
    head = _crap_fixed_in_turn(BASE_CCN8)

    assert seeds.lock_rows(head)[seeds.SCORED][1] == "C4"
    assert _b11(BASE_CCN8, head) == []
    assert pure_rules(BASE_CCN8, head) == set()


F2_CRAP = (seeds.SCORED, "src/a.py", "f2", "crap", "1.5", "1.0", "kit.exact", "1.0", "")
LISTED_IN_TURN = {
    "a moved cell two fresh changes list": (
        [*seeds.ccn_cells(), F1_CRAP], [F1_CRAP],
        [f"src/a.py:f1 crap 1.5 to 1.0 in {seeds.SCORED} is listed by changes/C3.moved.tsv "
         "and changes/C4.moved.tsv"]),
    "a listed cell that did not move": (
        None, [F1_CRAP, F2_CRAP],
        ["changes/C4.moved.tsv lists 1 cells that did not move and misses 0 that did"]),
    "a moved cell no fresh change lists, charged to its lock row's change": (
        None, [], ["changes/C4.moved.tsv lists 0 cells that did not move and misses 1 that did"]),
}


@pytest.mark.parametrize("name", sorted(LISTED_IN_TURN))
def test_a_cell_is_credited_by_listing_and_the_listing_stays_exact(name):
    c3, c4, expected = LISTED_IN_TURN[name]

    assert _b11(BASE_CCN8, _crap_fixed_in_turn(BASE_CCN8, c3, c4)) == expected


def test_a_fresh_change_that_only_lists_unmoved_cells_is_judged():
    """C4 relocks nothing and its moved table lists a cell that did not move."""
    head = seeds.moved(seeds.change(seeds.fixed_ccn(BASE_CCN8), "C4", "none", ""), "C4",
                       [F2_CRAP])

    assert _b11(BASE_CCN8, head) == [
        "changes/C4.moved.tsv lists 1 cells that did not move and misses 0 that did"]


def test_a_packet_of_one_test_gone_from_the_counts_drops():
    base = seeds.append(BASE, seeds.COUNTS, "kit", 1)

    assert pure_rules(base, BASE) == {"B4"}


def test_a_tree_with_no_small_goldens_digests_nothing():
    assert cc.metric_digest(seeds.tool().DictTree({})) == "e3b0c44298fc1c14"


def test_corpus_source_reads_a_byte_that_is_not_utf8_as_a_replacement():
    tree = seeds.tool().DictTree({f"{cc.SMALL_CORPUS}/src/a.py": b"x = '\xff'\n"})
    cell = cc.Cell(seeds.SCORED, "src/a.py", "f", "ccn", "1", "2")

    assert cc.corpus_source(tree, cell) == "x = '\ufffd'\n"


def test_the_analysis_version_is_read_past_a_tuple_assignment():
    tree = seeds.tool().DictTree({cc.ANALYZE: b"a, b = 1, 2\nANALYSIS_VERSION = 12\n"})

    assert cc.analysis_version(tree) == "12"


# The plan's change-control section lists what goldens.lock holds: the goldens,
# every rulings, hand, probe, ground-truth, equivalence and definitions table, the
# retro probes, and every oracle and adapter. Near misses stay out.
LOCK_CASES = {
    "tests/accuracy/corpus_goldens/goldens/small/scored.tsv": True,
    "tests/accuracy/corpus_goldens/goldens/requests/surfaces/worklist.json": True,
    "tests/accuracy/score_model/rulings.tsv": True,
    "tests/accuracy/score_model/hand_score.tsv": True,
    "tests/accuracy/analysis_oracles/probes/py/probes.tsv": True,
    "tests/accuracy/coverage_oracles/probes/ts/ground_truth.tsv": True,
    "tests/accuracy/analysis_oracles/equivalence.tsv": True,
    "tests/accuracy/definitions/definitions.tsv": True,
    "tests/accuracy/suite_strength/retro/probes/R97.py": True,
    "tests/accuracy/analysis_oracles/oracles/ts_functions.cjs": True,
    "tests/accuracy/history_oracles/oracles/git_walk.py": True,
    "tests/accuracy/score_model/calcs.tsv": False,
    "tests/accuracy/score_model/retro.tsv": False,
    "tests/accuracy/score_model/test_crap.py": False,
    "tests/accuracy/change_control/CHANGES.tsv": False,
    "tests/accuracy/analysis_oracles/probes/py/sample.py": False,
    "tests/accuracy/analysis_oracles/oracles/__pycache__/git_walk.cpython-312.pyc": False,
    "tests/accuracy/suite_strength/retro/probes/helper.py": False,
    "src/crapkit/score.py": False,
}


def test_the_lock_holds_exactly_the_plan_s_expected_value_files():
    tree = seeds.tool().DictTree({path: b"x\n" for path in LOCK_CASES})

    assert sorted(cc.lockable(tree)) == sorted(path for path, locked in LOCK_CASES.items()
                                               if locked)


def test_a_corpus_change_under_the_same_analysis_version_adds_a_metric_row():
    """f12 joins the corpus and both goldens under ANALYSIS_VERSION 11: the corpus
    digest is new, so no bump is asked for and the new row keeps version 11."""
    source = seeds.SMALL + "\n\ndef f12(x):\n    return x\n"
    rows = seeds.scored_rows()
    rows.append({**rows[1], "long_name": "f12( x )", "start": 58, "end": 59})
    head = {**BASE, seeds.SOURCE: source, seeds.SCORED: seeds.scored(rows),
            seeds.INVENTORY: seeds.inventory(rows)}

    plan = cc.plan_declare(_tree(BASE), _tree(head), _request(kind="feature", calcs=(cc.SPAN,)),
                           cc.running(_tree(head), LIZARD))

    assert (plan.digest["analysis_version"], plan.digest["corpus"]) == (
        "11", seeds.corpus_digest(head))


@pytest.mark.nightly
@pytest.mark.process
def test_the_check_reads_the_running_lizard_and_a_gone_row_at_the_base(make_repo):
    """The check judges against the lizard it is told; a row that went is read at the
    base, where ast still finds f11's def in the source."""
    top = seeds.seeded(make_repo, BASE, seeds.bump(_without_f11(BASE, source=False), "12"))

    code, text = cc.check(top, "HEAD~1", "HEAD", lizard="1.25.0")

    assert code == 1
    assert "metric-digests.tsv: the last row has lizard_version 1.24.0, the tree gives 1.25.0" \
        in text
    assert f"  {seeds.SCORED}\tsrc/a.py\tf11\trow\tpresent\tabsent\tast present" in text


def test_a_declaration_names_every_problem_with_its_id_kind_reason_and_calcs():
    changes = cc.changes_of(_tree(BASE))
    known = cc.known_calcs(_tree(BASE))

    wrong = cc._request_problems(cc.Request("c3", "tweak", ("Nope", "Nor this"), " "), changes,
                                 known)
    fine = cc._request_problems(cc.Request("Cfix", "none", (), "why"), changes, known)

    assert wrong == ["id 'c3' is not a word starting with a capital, such as C3",
                     "kind 'tweak' is not one of fix, definition, feature, none",
                     "a declared change gives a --reason",
                     "no calc is named 'Nope', 'Nor this'"]
    assert fine == []


F1 = cc.Cell(seeds.SCORED, "src/a.py", "f1", "crap", "1.5", "1.0")


@pytest.mark.parametrize("row, judged, text", [
    ({"oracle": "radon", "oracle_value": "7"}, cc.Judgement(F1, "", ""),
     "changes/C3.moved.tsv records radon 7 at src/a.py:f1 crap; no oracle answers"),
    ({"oracle": "", "oracle_value": ""}, cc.Judgement(F1, "kit.exact", "1.0"),
     "changes/C3.moved.tsv records no oracle at src/a.py:f1 crap; kit.exact says 1.0"),
])
def test_a_misquoted_oracle_names_what_was_recorded_and_what_answers_now(row, judged, text):
    assert cc._misrecorded("C3", row, judged) == cc.Problem("B11", text, "rerun the declare of C3")


# --- B12: the analysis-bump rule, per number -----------------------------------------------------

def _b12(base: dict[str, str], head: dict[str, str]) -> list[str]:
    before, after = _tree(base), _tree(head)
    diff = cc.Diff(before, after, cc.changed_paths(before, after))
    return [problem.text for problem in cc.rule_b12(diff)]


PY_MOVED = {**BASE, seeds.SCORED: seeds.scored(seeds.scored_rows(parse_ccn=8))}
COV_MOVED = {**BASE, seeds.SCORED: seeds.scored(seeds.scored_rows(f_cov="0.5"))}


def test_b12_replays_the_analysis_11_python_change_and_asks_for_the_python_number():
    """Method 3: a Python ccn move passes with the python number raised, and a
    rise of the go number alone, or of the revision alone, fails naming python."""
    base = _per_number(BASE)

    assert _b12(base, _per_number(seeds.bump(PY_MOVED, "12"), python=12)) == []
    for head in (_per_number(seeds.bump(PY_MOVED, "12"), go=12),
                 _per_number(seeds.bump(PY_MOVED, "12"))):
        [text] = _b12(base, head)
        assert text.startswith(f"{seeds.SCORED}: 3 cell(s) moved (ccn, ccn_mod, ccn_std, first "
                               "src/a.py) and ANALYSIS_VERSIONS[\"python\"] in "
                               "src/crapkit/analyze.py did not rise")
        assert text.endswith(f'{cc.TOOL} declare C3 --kind fix --calcs "<calc>" --reason '
                             '"<why>"')


def test_b12_replays_the_n22_coveragepy_change_and_accepts_the_reader_rise():
    """Method 2: a cov move of the coveragepy lane's scope asks for the coveragepy
    number and accepts its rise; a python rise in its place fails."""
    base = _per_number(BASE)

    assert _b12(base, _per_number(seeds.bump(COV_MOVED, "12"), coveragepy=2)) == []
    [text] = _b12(base, _per_number(seeds.bump(COV_MOVED, "12"), python=12))
    assert 'READER_VERSIONS["coveragepy"] in src/crapkit/coverage_format.py' in text


def test_b12_asks_for_the_revision_with_the_right_number():
    [text] = _b12(_per_number(BASE), _per_number(PY_MOVED, python=12))

    assert "ANALYSIS_VERSION in src/crapkit/analyze.py did not rise" in text


def test_b12_leaves_an_edited_corpus_and_a_single_number_base_to_the_revision():
    edited = {**PY_MOVED, seeds.SOURCE: seeds.SMALL + "\n"}

    era = {**BASE, cc.LANGUAGE_MAP: SUFFIXES, f"{cc.SMALL_CORPUS}/crapkit.toml": SMALL_TOML}

    assert _b12(_per_number(BASE), _per_number(edited)) == []
    assert _b12(era, _per_number(seeds.bump(PY_MOVED, "12"))) == []
    [text] = _b12(era, _per_number(PY_MOVED))
    assert "ANALYSIS_VERSION in src/crapkit/analyze.py did not rise" in text


def test_b2_lets_the_changes_header_grow_and_refuses_any_other_header_change():
    grown = seeds.replace(BASE, seeds.CHANGES, "reason\n", "reason\tanalysis_versions\t"
                                                            "reader_versions\n")
    renamed = seeds.replace(BASE, seeds.CHANGES, "reason\n", "why\n")

    assert "B2" not in pure_rules(BASE, grown)
    assert "B2" in pure_rules(BASE, renamed)
    assert cc.changes_of(_tree(grown))["C1"].get("analysis_versions", "") == ""
