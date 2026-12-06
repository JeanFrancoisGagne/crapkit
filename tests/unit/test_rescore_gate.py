"""`rescore --gate` decides on the pre-commit hook's policy, mid-session.

The hook gates on ccn against the file's scope ceiling and reads no coverage at
all, so the two selections worked by hand below are the whole contract: a fully
covered ccn-7 function is a violation, and a ccn-6 function at zero coverage
(CRAP 42) is not. Same ceilings the commit will use, hours earlier.

Parity is more than the policy: the hook judges the functions the diff touched,
and a ratchet mark is a recorded decision to carry a function as it stands. Both
filters run before the ceiling rule, or a repo with seeded debt gates red forever.
Each case runs the rescore adapter's own path: its changed files, the gate
module's judge, and the breaches it fails on.
"""
from crapkit import invocation
from crapkit.cli.scoring import _gate_breaches, _gate_changes, _report_gate, _RescoreGate, gate_block
from crapkit.config import Config, Scope
from crapkit.gate import judge
from crapkit.hook import file_ceilings
from crapkit.keys import MarkIndex
from crapkit.ratchet import RatchetEntry
from crapkit.score import ScoredRow

CFG = Config(target=6, scopes=(Scope("src", ("src",), ("python",)),
                               Scope("legacy", ("legacy",), ("python",), target=10)))


def row(path: str, name: str, ccn: int, cov: float, crap: float, start: int = 10,
        scope: str = "src") -> ScoredRow:
    return ScoredRow(scope, path, name, start, start + 5, ccn, ccn, ccn,
                     12, 2, 1, cov, "measured", crap, "decompose")


def judged(rows: list, marks=(), ranges: dict | None = None):
    """The gate module's result on rescore --gate's changes. With no `ranges`
    every file is untracked, so the gate takes each whole."""
    untracked = {r.path for r in rows} if ranges is None else set()
    changes = _gate_changes(rows, ranges or {}, untracked, {})
    return judge(changes, CFG.ceiling_of, lambda: MarkIndex(marks))


def gated(rows: list, marks=(), ranges: dict | None = None) -> list:
    """The breaches rescore --gate fails on."""
    return _gate_breaches(judged(rows, marks, ranges), rows)


def test_coverage_never_saves_a_function_over_the_ceiling():
    rows = [row("src/a.py", "over( n )", 7, 1.0, 7.0)]

    breaches = gated(rows)

    assert [(b.path, b.ccn, b.cov, b.crap) for b in breaches] == [("src/a.py", 7, 1.0, 7.0)]


def test_a_ccn_at_the_ceiling_passes_however_bad_its_crap_is():
    rows = [row("src/a.py", "at_ceiling( n )", 6, 0.0, 42.0)]

    assert gated(rows) == []


def test_breaches_are_ordered_worst_ccn_first_then_by_position():
    rows = [row("src/b.py", "mild( n )", 7, 1.0, 7.0, start=40),
            row("src/a.py", "worst( n )", 9, 1.0, 9.0, start=90),
            row("src/a.py", "mild( x )", 7, 0.5, 16.5, start=10)]

    breaches = gated(rows)

    assert [(b.path, b.start) for b in breaches] == [
        ("src/a.py", 90), ("src/a.py", 10), ("src/b.py", 40)]


def test_the_ceilings_come_from_the_hooks_own_per_scope_map():
    in_scope = {"src": ["src/a.py"], "legacy": ["legacy/old.py"]}

    ceilings = file_ceilings(CFG, in_scope, ["src/a.py", "legacy/old.py"])

    assert ceilings == {"src/a.py": 6, "legacy/old.py": 10}
    rows = [row("src/a.py", "eight( n )", 8, 1.0, 8.0),
            row("legacy/old.py", "eight( n )", 8, 1.0, 8.0, scope="legacy")]
    assert [b.path for b in gated(rows)] == ["src/a.py"]


def test_only_functions_a_changed_span_overlaps_reach_the_ceiling_rule():
    rows = [row("src/a.py", "edited( n )", 9, 1.0, 9.0, start=10),
            row("src/a.py", "legacy( n )", 15, 0.4, 63.6, start=100)]

    assert [b.long_name for b in gated(rows, ranges={"src/a.py": [(12, 12)]})] == ["edited( n )"]


def test_a_file_with_no_changed_range_contributes_no_candidate():
    rows = [row("src/a.py", "legacy( n )", 15, 0.4, 63.6)]

    assert gated(rows, ranges={"src/b.py": [(1, 400)]}) == []


def test_a_change_at_the_last_line_of_a_function_still_selects_it():
    rows = [row("src/a.py", "edge( n )", 9, 1.0, 9.0, start=10)]  # spans 10..15

    assert len(gated(rows, ranges={"src/a.py": [(15, 15)]})) == 1


def test_a_breach_sitting_at_its_recorded_mark_is_carried_debt():
    rows = [row("src/a.py", "legacy( n )", 15, 0.4, 63.6)]

    assert gated(rows, [RatchetEntry("src/a.py", "legacy( n )", 63.6)]) == []


def test_a_breach_past_its_recorded_mark_still_fires():
    rows = [row("src/a.py", "legacy( n )", 15, 0.4, 70.0)]

    kept = gated(rows, [RatchetEntry("src/a.py", "legacy( n )", 63.6)])

    assert [b.crap for b in kept] == [70.0]


def test_a_mark_on_another_function_exempts_nothing():
    rows = [row("src/a.py", "fresh( n )", 9, 1.0, 9.0)]

    kept = gated(rows, [RatchetEntry("src/a.py", "legacy( n )", 63.6)])

    assert [b.long_name for b in kept] == ["fresh( n )"]


def test_marks_compare_at_the_four_decimals_they_are_stored_at():
    rows = [row("src/a.py", "legacy( n )", 15, 0.4, 63.60001)]

    assert gated(rows, [RatchetEntry("src/a.py", "legacy( n )", 63.6)]) == []


OLD, NEW = "classify( a , b )", "classify( a , b , c = None )"
CARRY_LINE = (f"crapkit gate: src/a.py {NEW} carries the mark 7.0000 recorded for {OLD}; a passing "
              f'verify re-keys it, or run crapkit ratchet move --function src/a.py "{OLD}" "{NEW}"')


def test_a_signature_edit_passes_on_the_mark_its_old_key_carries(monkeypatch, capsys):
    """The probe: seed marked classify( a , b ) at 7.0; the edit added `c=None`
    at ccn 7. The JSON lists the carry and the stderr line names both keys."""
    monkeypatch.setattr(invocation, "_self", lambda: "crapkit")
    rows = [row("src/a.py", NEW, 7, 1.0, 7.0)]
    result = judged(rows, [RatchetEntry("src/a.py", OLD, 7.0)])
    verdict = _RescoreGate(result, _gate_breaches(result, rows), {"src/a.py": 6}, [])

    block = gate_block(result, verdict.ceilings, verdict.breaches)

    assert (block["ok"], block["breaches"]) == (True, [])
    assert block["carried"] == [{"path": "src/a.py", "long_name": NEW, "key_name": NEW,
                                 "carried_from": OLD, "mark": 7.0}]
    assert _report_gate(verdict, as_json=True) == 0
    assert capsys.readouterr().err.splitlines() == [CARRY_LINE]


def test_a_carried_function_is_judged_on_the_coverage_its_old_key_holds(tmp_path):
    """The overlay joins the baseline's coverage by name, so the edit's new
    name joins nothing and its CRAP spans 7 to 56 across the mark of 7.0.
    The adapter joins it again under the key the mark carried from: the stale
    number a body edit keeps under its own name."""
    from functools import partial

    from crapkit.cli.scoring import _carried_judgement, _overlay_named
    from crapkit.snapshot import InventoryRow
    from crapkit.store import SnapshotStore

    latest = {"id": 1, "commit": "0123456789abcdef", "lanes": {"unit": {"scopes": ["src"]}}}
    store = SnapshotStore(tmp_path / "crap.sqlite")
    store.write_run(commit=latest["commit"], tool_versions={}, rows=[row("src/a.py", OLD, 7, 1.0, 7.0)],
                    lanes=latest["lanes"])
    fresh = [InventoryRow("src", "src/a.py", NEW, 10, 15, 7, 7, 7, 12, 3, 1)]
    overlay_of = partial(_overlay_named, store, latest, fresh, ["src/a.py"], CFG)
    first = overlay_of({})
    marks = [RatchetEntry("src/a.py", OLD, 7.0)]
    assert [b.carried_from for b in judged(first.rows, marks).unproven] == [OLD]

    result, view = _carried_judgement(lambda rows: judged(rows, marks), first, overlay_of)
    store.close()

    assert ([(b.carried_from, b.mark) for b in result.carried], result.unproven) == ([(OLD, 7.0)], ())
    assert [(r.long_name, r.cov, r.crap) for r in view.rows] == [(NEW, 1.0, 7.0)]
    assert view.unjoined == set()


def test_a_carried_function_past_its_mark_fails_with_no_carried_item(capsys):
    rows = [row("src/a.py", NEW, 8, 1.0, 8.0)]
    result = judged(rows, [RatchetEntry("src/a.py", OLD, 7.0)])
    verdict = _RescoreGate(result, _gate_breaches(result, rows), {"src/a.py": 6}, [])

    block = gate_block(result, verdict.ceilings, verdict.breaches)

    assert (block["ok"], block["carried"]) == (False, [])
    assert [(b["function"], b["mark_ambiguity"]) for b in block["breaches"]] == [(NEW, None)]
    assert _report_gate(verdict, as_json=True) == 6
    assert "carries the mark" not in capsys.readouterr().err


def test_twins_left_by_the_edit_refuse_and_the_breach_names_the_ambiguity():
    """`classify` and `classify#2` after the edit: the refusal names the move."""
    rows = [row("src/a.py", NEW, 7, 1.0, 7.0, start=10), row("src/a.py", NEW, 7, 1.0, 7.0, start=40)]
    result = judged(rows, [RatchetEntry("src/a.py", OLD, 7.0)])

    block = gate_block(result, {"src/a.py": 6}, _gate_breaches(result, rows))

    assert (block["ok"], block["carried"]) == (False, [])
    ambiguity = {b["key_name"]: b["mark_ambiguity"] for b in block["breaches"]}
    assert set(ambiguity) == {NEW, f"{NEW}#2"}
    assert all("twins never carry a mark" in text for text in ambiguity.values())
    assert f'ratchet move --function src/a.py "{OLD}" "{NEW}#2"' in ambiguity[f"{NEW}#2"]


def _seed_criterion_repo(tmp_path, name: str, *, target: int = 6):
    import shutil
    from pathlib import Path
    from cli_inproc_repo import commit_all, git
    from crapkit.cli import main

    fixtures = Path(__file__).resolve().parents[1] / "fixtures" / "criterion"
    dest = tmp_path / name
    shutil.copytree(fixtures / name, dest)
    if target != 6:
        toml = dest / "crapkit.toml"
        toml.write_text(
            toml.read_text(encoding="utf-8").replace("target = 6", f"target = {target}"),
            encoding="utf-8", newline="\n",
        )
    git(dest, "init", "-q", "-b", "main")
    commit_all(dest, f"seed {name}")
    assert main(["coverage", "--reuse-artifacts", "--repo", str(dest)]) == 0
    return dest


def _rescore_json(repo, capsys, *args: str) -> tuple[int, dict]:
    import json
    from crapkit.cli import main

    code = main(["rescore", *args, "--json", "--repo", str(repo)])
    return code, json.loads(capsys.readouterr().out)


def _by_bare(functions: list[dict]) -> dict[tuple[str, str], dict]:
    return {(r["path"], r["function"].split("(")[0].strip()): r for r in functions}


def test_rescore_criterion_matches_store_and_oracle_across_fixtures(tmp_path, capsys):
    """Every joined rescore row carries the baseline row's criterion, matching
    both SnapshotStore.read_scored and the independent criterion oracle."""
    from accuracy.criterion import oracle
    from crapkit.score import criterion as row_criterion
    from crapkit.store import SnapshotStore

    fixture_files = {
        "py-branch": ["src/py/branch.py", "src/py/silent.py", "src/cc_only/mod.py", "src/unlaned/mod.py"],
        "py-statement": ["src/stmt.py"],
        "istanbul": ["src/sample.js"],
    }
    expected_map = {
        "py-branch": {
            ("src/py/branch.py", "decide"): "branch",
            ("src/py/branch.py", "linear"): "statement",
            ("src/py/branch.py", "inline_fn"): None,
            ("src/py/silent.py", "silent_fn"): None,
            ("src/cc_only/mod.py", "optional_fn"): None,
            ("src/unlaned/mod.py", "unlaned_fn"): None,
        },
        "py-statement": {
            ("src/stmt.py", "choose"): "statement",
            ("src/stmt.py", "plain"): "statement",
        },
        "istanbul": {
            ("src/sample.js", "branching"): "branch",
            ("src/sample.js", "straight"): "statement",
            ("src/sample.js", "empty"): "invoked",
            ("src/sample.js", "pairA"): None,
            ("src/sample.js", "pairB"): None,
        },
    }

    for name, files in fixture_files.items():
        repo = _seed_criterion_repo(tmp_path, name)
        capsys.readouterr()
        store = SnapshotStore(repo / ".crapkit" / "crap.sqlite")
        latest = store.list_runs()[0]
        stored = store.read_scored(latest["id"])
        store.close()

        oracle_rows = [
            {"scope": r.scope, "path": r.path, "start": str(r.start), "end": str(r.end)}
            for r in stored
        ]
        oracle_expected = {
            (r.path, r.long_name, r.start, r.occurrence): (crit or None)
            for r, crit in zip(stored, oracle.expected_criterion(repo, oracle_rows))
        }
        store_expected = {
            (r.path, r.long_name, r.start, r.occurrence): row_criterion(r)
            for r in stored
        }

        code_plain, plain = _rescore_json(repo, capsys, *files)
        code_gate, gated_doc = _rescore_json(repo, capsys, *files, "--gate")
        assert code_plain == 0 and code_gate == 0
        assert plain["functions"] == gated_doc["functions"]

        for fn in plain["functions"]:
            key = (fn["path"], fn["function"], fn["start"], fn["occurrence"])
            assert fn["criterion"] == store_expected[key] == oracle_expected[key], (name, key)

        by_bare = _by_bare(plain["functions"])
        for bare_key, want in expected_map[name].items():
            assert by_bare[bare_key]["criterion"] == want, (name, bare_key)


def test_rescore_criterion_on_edits_added_renamed_shared_span_and_legacy_baseline(tmp_path, capsys):
    """Body edit keeps baseline criterion; added, renamed, shared-span, no-lane,
    cc-only and pre-0.9.0 baseline rows report null."""
    import sqlite3
    from contextlib import closing

    py_repo = _seed_criterion_repo(tmp_path, "py-branch")
    capsys.readouterr()
    branch_py = py_repo / "src" / "py" / "branch.py"
    branch_py.write_text(
        "def decide(x):\n"
        "    if x > 0:\n"
        "        return 1\n"
        "    if x < -10:\n"
        "        return -2\n"
        "    return -1\n\n\n"
        "def linear_renamed(x):\n"
        "    y = x + 1\n"
        "    return y\n\n\n"
        "def inline_fn(x): return x * 2\n\n\n"
        "def brand_new(x):\n"
        "    return x + 5\n",
        encoding="utf-8", newline="\n",
    )

    files = ["src/py/branch.py", "src/cc_only/mod.py", "src/unlaned/mod.py"]
    _, plain = _rescore_json(py_repo, capsys, *files)
    _, gated_doc = _rescore_json(py_repo, capsys, *files, "--gate")
    assert plain["functions"] == gated_doc["functions"]

    rows = _by_bare(gated_doc["functions"])
    assert rows[("src/py/branch.py", "decide")]["criterion"] == "branch"
    assert rows[("src/py/branch.py", "decide")]["cov"] == 0.5
    assert rows[("src/py/branch.py", "decide")]["unmeasured"] is False
    assert (rows[("src/py/branch.py", "linear_renamed")]["criterion"],
            rows[("src/py/branch.py", "linear_renamed")]["unmeasured"]) == (None, True)
    assert (rows[("src/py/branch.py", "brand_new")]["criterion"],
            rows[("src/py/branch.py", "brand_new")]["unmeasured"]) == (None, True)
    assert rows[("src/py/branch.py", "inline_fn")]["criterion"] is None
    assert (rows[("src/cc_only/mod.py", "optional_fn")]["criterion"],
            rows[("src/cc_only/mod.py", "optional_fn")]["unmeasured"]) == (None, True)
    assert (rows[("src/unlaned/mod.py", "unlaned_fn")]["criterion"],
            rows[("src/unlaned/mod.py", "unlaned_fn")]["unmeasured"]) == (None, True)

    # Pre-0.9.0 baseline (cov_reason IS NULL) keeps measured cov and reports criterion null.
    with closing(sqlite3.connect(py_repo / ".crapkit" / "crap.sqlite")) as db, db:
        db.execute("UPDATE functions SET cov_reason = NULL, cov_floor = NULL")
    _, legacy_doc = _rescore_json(py_repo, capsys, "src/py/branch.py", "--gate")
    legacy_decide = _by_bare(legacy_doc["functions"])[("src/py/branch.py", "decide")]
    assert (legacy_decide["flag"], legacy_decide["cov"], legacy_decide["criterion"]) == (
        "measured", 0.5, None)

    # Editing two previously measured functions onto one shared span floors them to null.
    js_repo = _seed_criterion_repo(tmp_path, "istanbul")
    capsys.readouterr()
    sample_js = js_repo / "src" / "sample.js"
    sample_js.write_text(
        "export function branching(x) {\n"
        "  if (x > 0) {\n"
        "    return 1;\n"
        "  }\n"
        "  return 0;\n"
        "}\n\n"
        "export function straight(x) { const y = x + 1; return y; } export function empty() {}\n\n"
        "export const pairA = (x) => x + 1; export const pairB = (x) => x + 2;\n",
        encoding="utf-8", newline="\n",
    )
    _, js_doc = _rescore_json(js_repo, capsys, "src/sample.js", "--gate")
    js_rows = _by_bare(js_doc["functions"])
    assert js_rows[("src/sample.js", "branching")]["criterion"] == "branch"
    assert (js_rows[("src/sample.js", "straight")]["flag"],
            js_rows[("src/sample.js", "straight")]["criterion"]) == ("untested", None)
    assert (js_rows[("src/sample.js", "empty")]["flag"],
            js_rows[("src/sample.js", "empty")]["criterion"]) == ("untested", None)


def test_rescore_text_gate_lines_and_breaches_omit_criterion(tmp_path, capsys):
    """Text table, GATE lines, gate verdict, exit code and gate.breaches[] are unchanged."""
    from crapkit.cli import main

    repo = _seed_criterion_repo(tmp_path, "py-branch", target=2)
    capsys.readouterr()
    branch_py = repo / "src" / "py" / "branch.py"
    branch_py.write_text(
        "def decide(x):\n"
        "    if x > 0:\n"
        "        return 1\n"
        "    if x < -10:\n"
        "        return -2\n"
        "    return -1\n\n\n"
        "def linear(x):\n"
        "    y = x + 1\n"
        "    return y\n\n\n"
        "def inline_fn(x): return x * 2\n",
        encoding="utf-8", newline="\n",
    )

    code_text = main(["rescore", "src/py/branch.py", "--gate", "--repo", str(repo)])
    out_text = capsys.readouterr()
    assert code_text == 6
    assert "branch" not in out_text.out.splitlines()[1]
    assert "(branch)" not in out_text.out and "(statement)" not in out_text.out
    assert "(branch)" not in out_text.err and "(statement)" not in out_text.err
    assert "crapkit gate: 1 rescored function(s) exceed the CRAP ceiling of 2:" in out_text.err
    assert "GATE" in out_text.err

    code_json, doc = _rescore_json(repo, capsys, "src/py/branch.py", "--gate")
    assert code_json == 6
    assert doc["gate"]["ok"] is False
    (breach,) = doc["gate"]["breaches"]
    assert "criterion" not in breach
    assert (breach["ccn"], breach["cov"], breach["crap"]) == (3, 0.5, 4.125)
    rows = _by_bare(doc["functions"])
    assert rows[("src/py/branch.py", "decide")]["criterion"] == "branch"

