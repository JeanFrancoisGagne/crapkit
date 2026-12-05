"""Coverage verdict table: (cov, flag, cov_reason, cov_floor, criterion) over every
evidence shape, row shape and overlay case.

Every expected criterion in the table is derived by hand from the artifact's
own counters, never from crapkit's output. The floor-agreement cases that used
to live in test_a_body_on_the_signature_line_scores_as_uncovered.py live here
as rows of this same table.
"""
from __future__ import annotations

from array import array
import ast
import json
from pathlib import Path
import subprocess
import sys

import pytest

from crapkit import packet
from crapkit.analyze import analyze_source
from crapkit.coverage_istanbul import parse_istanbul_both_file
from crapkit.coverage_py import parse_coveragepy_both_file
from crapkit.score import (
    COV_FLOORS,
    CRITERIA,
    REASONS,
    FileEvidence,
    FnCoverage,
    ScoredRow,
    criterion,
    criterion_of,
    overlay_stale_coverage,
    score_rows,
)
from crapkit.snapshot import InventoryRow, build_inventory_rows
from untraced_child import untraced_env

LANE = {"src"}
BACKSLASH = "\\"
INLINE_MODULE = (
    "def multi_called(a,\n"
    "        b): return a\n"
    "def cont_uncalled(x): return [\n"
    "    x]\n"
    "def cont_called(x): return [\n"
    "    x]\n"
    "def joined_called(x): " + BACKSLASH + "\n"
    "    return x\n"
    "def two(x):\n"
    "    return x\n"
)
INLINE_DRIVER = (
    "import mod\n"
    "mod.multi_called(1, 2)\n"
    "mod.cont_called(1)\n"
    "mod.joined_called(1)\n"
    "mod.two(1)\n"
)
INLINE_ROW = InventoryRow("src", "src/mod.py", "f( a , b )", 1, 2, 3, 3, 3, 2, 2, 0, 0, 1,
                          inline_body=1)


def _inv(path: str, name: str, start: int, end: int, *, scope: str = "src",
         ccn: int = 3, occurrence: int = 1, inline_body: int = 0) -> InventoryRow:
    return InventoryRow(scope, path, name, start, end, ccn, ccn, ccn,
                        max(1, end - start + 1), 1, 0, 0, occurrence, inline_body)


def _parse_covpy(tmp_path: Path, filename: str, payload: dict) -> dict[str, list[FnCoverage]]:
    report = tmp_path / filename
    report.write_text(json.dumps(payload), encoding="utf-8")
    functions, _, _ = parse_coveragepy_both_file(report, path_prefix="")
    return functions


def _parse_istanbul(tmp_path: Path, filename: str, payload: dict) -> dict[str, list[FnCoverage]]:
    report = tmp_path / filename
    report.write_text(json.dumps(payload), encoding="utf-8")
    functions, _, _ = parse_istanbul_both_file(report, repo_root="")
    return functions


def _covpy_file(functions: dict, *, executed_lines=(), missing_lines=(),
                executed_branches=(), missing_branches=(), excluded_lines=()) -> dict:
    entry: dict = {
        "executed_lines": list(executed_lines),
        "missing_lines": list(missing_lines),
        "excluded_lines": list(excluded_lines),
        "functions": functions,
    }
    if executed_branches or missing_branches:
        entry["executed_branches"] = [list(arc) for arc in executed_branches]
        entry["missing_branches"] = [list(arc) for arc in missing_branches]
    return entry


def _covpy_fn(start: int, *, executed_lines=(), missing_lines=(),
              executed_branches=(), missing_branches=(), excluded_lines=(),
              with_branches: bool = True) -> dict:
    summary: dict = {
        "num_statements": len(executed_lines) + len(missing_lines),
        "covered_lines": len(executed_lines),
        "excluded_lines": len(excluded_lines),
    }
    fn: dict = {
        "start_line": start,
        "executed_lines": list(executed_lines),
        "missing_lines": list(missing_lines),
        "excluded_lines": list(excluded_lines),
        "summary": summary,
    }
    if with_branches:
        fn["executed_branches"] = [list(arc) for arc in executed_branches]
        fn["missing_branches"] = [list(arc) for arc in missing_branches]
        summary["num_branches"] = len(executed_branches) + len(missing_branches)
        summary["covered_branches"] = len(executed_branches)
    return fn


def _istanbul_file(path: str, fn_map: dict, f_counts: dict,
                   stmt_map: dict | None = None, s_counts: dict | None = None) -> dict:
    return {
        path: {
            "path": path,
            "fnMap": fn_map,
            "f": f_counts,
            "statementMap": stmt_map or {},
            "s": s_counts or {},
            "branchMap": {},
            "b": {},
        }
    }


def _loc(start: int, end: int) -> dict:
    return {"start": {"line": start, "column": 0}, "end": {"line": end, "column": 10}}


def _real_covpy_inline(tmp_path: Path) -> tuple[list[InventoryRow], dict[str, list[FnCoverage]]]:
    work = tmp_path / "inline_run"
    work.mkdir()
    (work / "mod.py").write_text(INLINE_MODULE, encoding="utf-8")
    (work / "driver.py").write_text(INLINE_DRIVER, encoding="utf-8")
    env = {**untraced_env(), "COVERAGE_FILE": str(work / ".coverage")}
    for command in (["run", "--branch", "driver.py"], ["json", "-o", "coverage.json"]):
        subprocess.run([sys.executable, "-m", "coverage", *command], cwd=work, env=env,
                       check=True, capture_output=True, text=True)
    functions, _, _ = parse_coveragepy_both_file(work / "coverage.json", path_prefix="")
    rows = build_inventory_rows({"src": analyze_source("mod.py", INLINE_MODULE)})
    return rows, functions


def _build_verdict_cases(tmp_path: Path) -> list[tuple[str, ScoredRow, tuple, dict]]:
    """Every case in the verdict table: (case_id, actual_row, expected_tuple, extras).

    expected_tuple is (cov, flag, cov_reason, cov_floor, criterion), each hand-
    derived from the artifact's own counters.
    """
    cases: list[tuple[str, ScoredRow, tuple, dict]] = []

    # 1. coverage.py function with branches: 1 executed arc of 2 -> 0.5, branch
    # 2. zero-branch function in the same branch report: 1 of 2 lines -> 0.5, statement
    # 3. excluded function (pragma: no cover): 2 excluded lines, 0 executed -> excluded
    # 4. unjoined span in the same measured file: no function covers lines 40..44 -> no-evidence
    # 5. one-line Python def in the same measured file: line 50..50 -> untested, no-evidence, def-line
    covpy_branch = _parse_covpy(tmp_path, "covpy_branch.json", {
        "files": {
            "src/branchy.py": _covpy_file(
                {
                    "branched": _covpy_fn(1, executed_lines=[2, 3], missing_lines=[4],
                                          executed_branches=[[2, 3]], missing_branches=[[2, 4]]),
                    "straight": _covpy_fn(10, executed_lines=[11], missing_lines=[12],
                                          executed_branches=[], missing_branches=[]),
                    "skipped": _covpy_fn(20, excluded_lines=[21, 22]),
                    "oneline": _covpy_fn(50, executed_lines=[50]),
                },
                executed_lines=[2, 3, 11, 50],
                missing_lines=[4, 12],
                executed_branches=[[2, 3]],
                missing_branches=[[2, 4]],
                excluded_lines=[21, 22],
            ),
        },
    })
    rows_branch = [
        _inv("src/branchy.py", "branched( x )", 1, 4),
        _inv("src/branchy.py", "straight( x )", 10, 12),
        _inv("src/branchy.py", "skipped( x )", 20, 22),
        _inv("src/branchy.py", "unlisted( x )", 40, 44),
        _inv("src/branchy.py", "oneline( x )", 50, 50, inline_body=1),
    ]
    by_name = {r.long_name: r for r in score_rows(rows_branch, covpy_branch, lane_scopes=LANE)}
    cases.extend([
        ("covpy-branch", by_name["branched( x )"], (0.5, "measured", "branch", None, "branch"), {}),
        ("covpy-zero-branch-in-branch-report", by_name["straight( x )"],
         (0.5, "measured", "statement", None, "statement"), {}),
        ("covpy-excluded-pragma", by_name["skipped( x )"],
         (0.0, "excluded", "excluded", None, None), {}),
        ("measured-file-no-overlapping-span", by_name["unlisted( x )"],
         (0.0, "untested", "no-evidence", None, None), {}),
        ("one-line-py-def-measured-file", by_name["oneline( x )"],
         (0.0, "untested", "no-evidence", "def-line", None), {"remedy": "split-lines"}),
    ])

    # 6. coverage.py report with no branch counts at all: 2 of 3 lines -> 2/3, statement
    covpy_lines = _parse_covpy(tmp_path, "covpy_lines.json", {
        "files": {
            "src/lines_only.py": _covpy_file(
                {"plain": _covpy_fn(1, executed_lines=[2, 3], missing_lines=[4], with_branches=False)},
                executed_lines=[2, 3],
                missing_lines=[4],
            ),
        },
    })
    (plain_row,) = score_rows([_inv("src/lines_only.py", "plain( x )", 1, 4)],
                              covpy_lines, lane_scopes=LANE)
    cases.append(("covpy-no-branch-counts", plain_row,
                  (2 / 3, "measured", "statement", None, "statement"), {}))

    # 7. istanbul straight-line function: 1 of 2 statements -> 0.5, statement
    # 8. istanbul function with no statement in its span, called (f=1 -> 1.0, invoked)
    # 9. istanbul function with no statement in its span, uncalled (f=0 -> 0.0, invoked)
    # 10. istanbul ignored function (absent from full_listing) -> excluded, excluded, None
    istanbul = _parse_istanbul(tmp_path, "istanbul.json", _istanbul_file(
        "src/app.ts",
        fn_map={
            "0": {"name": "linear", "decl": _loc(1, 1), "loc": _loc(1, 4)},
            "1": {"name": "calledEmpty", "decl": _loc(10, 10), "loc": _loc(10, 11)},
            "2": {"name": "uncalledEmpty", "decl": _loc(15, 15), "loc": _loc(15, 16)},
        },
        f_counts={"0": 1, "1": 1, "2": 0},
        stmt_map={"0": _loc(2, 2), "1": _loc(3, 3)},
        s_counts={"0": 1, "1": 0},
    ))
    rows_ts = [
        _inv("src/app.ts", "linear( x )", 1, 4),
        _inv("src/app.ts", "calledEmpty( )", 10, 11),
        _inv("src/app.ts", "uncalledEmpty( )", 15, 16),
        _inv("src/app.ts", "ignored( )", 20, 22),
    ]
    ts_by_name = {r.long_name: r for r in score_rows(rows_ts, istanbul, lane_scopes=LANE)}
    cases.extend([
        ("istanbul-straight-line", ts_by_name["linear( x )"],
         (0.5, "measured", "statement", None, "statement"), {}),
        ("istanbul-no-stmt-called", ts_by_name["calledEmpty( )"],
         (1.0, "measured", "invoked", None, "invoked"), {}),
        ("istanbul-no-stmt-uncalled", ts_by_name["uncalledEmpty( )"],
         (0.0, "measured", "invoked", None, "invoked"), {}),
        ("istanbul-ignore-comment", ts_by_name["ignored( )"],
         (0.0, "excluded", "excluded", None, None), {}),
    ])

    # 11. FileEvidence with branch triples (3 of 4 arms -> 0.75, branch)
    # 12. FileEvidence with line hits only (1 of 2 lines -> 0.5, statement)
    ev_rows = [
        _inv("src/lib.rs", "branched( x )", 1, 5),
        _inv("src/lib.rs", "linear( x )", 10, 14),
    ]
    ev_map = {
        "src/lib.rs": [FileEvidence(
            hit_lines=array("I", [2, 3, 11]),
            missed_lines=array("I", [4, 12]),
            branches=((2, 4, 3),),
        )],
    }
    ev_by_name = {r.long_name: r for r in score_rows(ev_rows, {}, lane_scopes=LANE,
                                                     evidence_by_path=ev_map)}
    cases.extend([
        ("evidence-with-branches", ev_by_name["branched( x )"],
         (0.75, "measured", "branch", None, "branch"), {}),
        ("evidence-lines-only", ev_by_name["linear( x )"],
         (0.5, "measured", "statement", None, "statement"), {}),
    ])

    # 13. File absent from every artifact: silent-file
    # 14. One-line Python def in a silent file: silent-file with def-line floor
    # 15. Two defs on one line in a silent file: silent-file with shared-span floor
    silent_rows = [
        _inv("src/silent.py", "normal( x )", 1, 4),
        _inv("src/silent.py", "one( x )", 10, 10, inline_body=1),
        _inv("src/silent.py", "left( x )", 20, 20, occurrence=1, inline_body=1),
        _inv("src/silent.py", "right( x )", 20, 20, occurrence=2, inline_body=1),
    ]
    silent_by_name = {r.long_name: r for r in score_rows(silent_rows, {}, lane_scopes=LANE)}
    cases.extend([
        ("silent-file-plain", silent_by_name["normal( x )"],
         (0.0, "untested", "silent-file", None, None), {}),
        ("silent-file-one-line-def", silent_by_name["one( x )"],
         (0.0, "untested", "silent-file", "def-line", None), {"remedy": "split-lines"}),
        ("silent-file-two-defs-one-line-left", silent_by_name["left( x )"],
         (0.0, "untested", "silent-file", "shared-span", None), {"remedy": "split-lines"}),
        ("silent-file-two-defs-one-line-right", silent_by_name["right( x )"],
         (0.0, "untested", "silent-file", "shared-span", None), {"remedy": "split-lines"}),
    ])

    # 16. no-lane and cc-only scopes: no-evidence, cov_floor None, criterion None
    (no_lane_row, cc_only_row) = score_rows(
        [_inv("legacy/a.py", "f( x )", 1, 1, scope="legacy", inline_body=1),
         _inv("tools/b.py", "g( x )", 1, 1, scope="tools", inline_body=1)],
        {},
        lane_scopes=LANE,
        cc_only_scopes=frozenset({"tools"}),
    )
    cases.extend([
        ("no-lane", no_lane_row, (0.0, "no-lane", "no-evidence", None, None), {}),
        ("cc-only", cc_only_row, (0.0, "cc-only", "no-evidence", None, None), {}),
    ])

    # 17. Measured shared span: untested, no-evidence, shared-span
    shared_rows = [
        _inv("src/shared.ts", "first( x )", 5, 5, occurrence=1),
        _inv("src/shared.ts", "second( x )", 5, 5, occurrence=2),
    ]
    shared_cov = {"src/shared.ts": [FnCoverage("first", 5, 5, True, 2, 2)]}
    sh_a, sh_b = score_rows(shared_rows, shared_cov, lane_scopes=LANE)
    cases.extend([
        ("measured-shared-span-first", sh_a,
         (0.0, "untested", "no-evidence", "shared-span", None), {"remedy": "split-lines"}),
        ("measured-shared-span-second", sh_b,
         (0.0, "untested", "no-evidence", "shared-span", None), {"remedy": "split-lines"}),
    ])

    # 18. Real coverage.py inline-body shapes (moved from test_a_body_on_the_signature_line...)
    inline_inv, inline_cov = _real_covpy_inline(tmp_path)
    inline_scored = {r.long_name.split("(")[0].strip(): r
                     for r in score_rows(inline_inv, inline_cov, lane_scopes=LANE, target=1)}
    for fn_name in ("multi_called", "cont_uncalled", "cont_called", "joined_called"):
        cases.append((
            f"covpy-inline-body-{fn_name}",
            inline_scored[fn_name],
            (0.0, "untested", "no-evidence", "def-line", None),
            {"remedy": "split-lines"},
        ))
    cases.append((
        "covpy-multiline-body-two",
        inline_scored["two"],
        (1.0, "measured", "statement", None, "statement"),
        {"remedy": "ok"},
    ))

    # 19. Overlay rows through overlay_stale_coverage
    baseline = [
        ScoredRow("src", "src/ov.py", "kept_branch( x )", 1, 5, 3, 3, 3, 5, 1, 0,
                  0.75, "measured", 3.140625, "ok", 0, 1, 0, "branch", None),
        ScoredRow("src", "src/ov.py", "pre_upgrade( x )", 10, 14, 3, 3, 3, 5, 1, 0,
                  0.5, "measured", 4.125, "ok", 0, 1, 0, None, None),
        ScoredRow("src", "src/ov.py", "moved_a( x )", 20, 24, 3, 3, 3, 5, 1, 0,
                  1.0, "measured", 3.0, "ok", 0, 1, 0, "statement", None),
        ScoredRow("src", "src/ov.py", "moved_b( x )", 30, 34, 3, 3, 3, 5, 1, 0,
                  1.0, "measured", 3.0, "ok", 0, 1, 0, "statement", None),
        ScoredRow("src", "src/mod.py", "f( a , b )", 1, 3, 3, 3, 3, 3, 2, 0,
                  1.0, "measured", 3.0, "ok", 0, 1, 0, "statement", None),
    ]
    fresh = [
        _inv("src/ov.py", "kept_branch( x )", 1, 5),
        _inv("src/ov.py", "pre_upgrade( x )", 10, 14),
        _inv("src/ov.py", "added_fn( x )", 40, 44),
        _inv("src/ov.py", "moved_a( x )", 50, 50, occurrence=1),
        _inv("src/ov.py", "moved_b( x )", 50, 50, occurrence=2),
        INLINE_ROW,
    ]
    unmeasured_rows: set[ScoredRow] = set()
    ov_scored = {r.long_name: r for r in overlay_stale_coverage(
        fresh, baseline, lane_scopes=LANE, target=6, unjoined=unmeasured_rows)}
    cases.extend([
        ("overlay-measured-baseline-reason", ov_scored["kept_branch( x )"],
         (0.75, "measured", "branch", None, "branch"),
         {"unmeasured": ov_scored["kept_branch( x )"] in unmeasured_rows, "expect_unmeasured": False}),
        ("overlay-pre-upgrade-baseline-none", ov_scored["pre_upgrade( x )"],
         (0.5, "measured", None, None, None),
         {"unmeasured": ov_scored["pre_upgrade( x )"] in unmeasured_rows, "expect_unmeasured": False}),
        ("overlay-added-or-renamed", ov_scored["added_fn( x )"],
         (0.0, "untested", "no-evidence", None, None),
         {"unmeasured": ov_scored["added_fn( x )"] in unmeasured_rows, "expect_unmeasured": True}),
        ("overlay-edited-onto-shared-span-a", ov_scored["moved_a( x )"],
         (0.0, "untested", "no-evidence", "shared-span", None), {"remedy": "split-lines"}),
        ("overlay-edited-onto-shared-span-b", ov_scored["moved_b( x )"],
         (0.0, "untested", "no-evidence", "shared-span", None), {"remedy": "split-lines"}),
        ("overlay-body-moved-onto-signature-line", ov_scored["f( a , b )"],
         (0.0, "untested", "no-evidence", "def-line", None), {"remedy": "split-lines"}),
    ])

    # 20. Packet rejudge of a marked inline-body def (moved from
    # test_a_body_on_the_signature_line_scores_as_uncovered.py): stored verdict
    # and pre-0.9.0 fallback both rejudge to split-lines without a file read.
    def _refuse(path: str):
        raise AssertionError(f"the mark answers without a read of {path}")

    marked_stored = ScoredRow("src", "src/app.py", "multi( a , b )", 30, 31, 1, 1, 1, 2, 2, 0,
                              0.0, "untested", 2.0, "ok", 0, 1, inline_body=1,
                              cov_reason="no-evidence", cov_floor="def-line")
    marked_legacy = ScoredRow("src", "src/app.py", "multi_legacy( a , b )", 30, 31, 1, 1, 1, 2, 2, 0,
                              0.0, "untested", 2.0, "ok", 0, 1, inline_body=1)
    cases.extend([
        ("packet-rejudge-marked-def-stored", packet.rejudged(marked_stored, 1, _refuse),
         (0.0, "untested", "no-evidence", "def-line", None), {"remedy": "split-lines"}),
        ("packet-rejudge-marked-def-legacy", packet.rejudged(marked_legacy, 1, _refuse),
         (0.0, "untested", None, None, None), {"remedy": "split-lines"}),
    ])
    return cases


def test_coverage_verdict_table(tmp_path):
    """Every evidence shape, row shape and overlay row gets its hand-derived
    (cov, flag, cov_reason, cov_floor, criterion)."""
    for case_id, row, expected, extras in _build_verdict_cases(tmp_path):
        actual = (row.cov, row.flag, row.cov_reason, row.cov_floor, criterion(row))
        assert actual == expected, f"{case_id}: got {actual!r}, expected {expected!r}"
        if "remedy" in extras:
            assert row.remedy == extras["remedy"], f"{case_id}: remedy {row.remedy!r}"
        if "expect_unmeasured" in extras:
            assert extras["unmeasured"] is extras["expect_unmeasured"], f"{case_id}: unmeasured"


def test_vocabulary_and_measure_contract():
    assert CRITERIA == ("branch", "statement", "invoked")
    assert REASONS == ("branch", "statement", "invoked", "silent-file", "no-evidence", "excluded")
    assert COV_FLOORS == ("shared-span", "def-line")
    for reason in CRITERIA:
        assert criterion_of(reason) == reason
    for reason in ("silent-file", "no-evidence", "excluded", None, "unknown"):
        assert criterion_of(reason) is None

    samples = [
        (FnCoverage("a", 1, 5, True, 4, 3, 10, 10), (0.75, "branch")),
        (FnCoverage("b", 1, 5, True, 0, 0, 4, 2), (0.5, "statement")),
        (FnCoverage("c", 1, 5, True, 0, 0, 0, 0), (1.0, "invoked")),
        (FnCoverage("d", 1, 5, False, 0, 0, 0, 0), (0.0, "invoked")),
    ]
    for fn, expected in samples:
        assert fn.measure() == expected
        assert fn.coverage == expected[0]


@pytest.mark.parametrize("row_start", [10, 11], ids=["exact-start", "shifted-start"])
@pytest.mark.parametrize("stronger,weaker,expected_reason", [
    (FnCoverage("f", 10, 20, True, 2, 2, 0, 0), FnCoverage("f", 10, 20, True, 0, 0, 2, 2), "branch"),
    (FnCoverage("f", 10, 20, True, 0, 0, 2, 2), FnCoverage("f", 10, 20, True, 0, 0, 0, 0), "statement"),
    (FnCoverage("f", 10, 20, True, 4, 2, 0, 0), FnCoverage("f", 10, 20, True, 0, 0, 4, 2), "branch"),
], ids=["branch-over-statement-1.0", "statement-over-invoked-1.0", "branch-over-statement-0.5"])
def test_tie_prefers_branch_then_statement_then_invoked_in_both_lane_orders(
    row_start, stronger, weaker, expected_reason
):
    row = _inv("src/a.ts", "f( x )", row_start, 20)
    assert stronger.coverage == weaker.coverage
    for candidates in ([stronger, weaker], [weaker, stronger]):
        (out,) = score_rows([row], {"src/a.ts": candidates}, lane_scopes=LANE)
        assert (out.cov, out.flag, out.cov_reason, criterion(out)) == (
            stronger.coverage, "measured", expected_reason, expected_reason)


def _independent_floor(rows: list[InventoryRow], lane_scopes: set[str],
                       cc_only_scopes: frozenset[str]) -> list[str | None]:
    """An independent scan of cov_floor from inventory rows and scope config alone."""
    by_span: dict[tuple[str, int, int], set[tuple[str, int]]] = {}
    for r in rows:
        if r.scope in cc_only_scopes or r.scope not in lane_scopes:
            continue
        by_span.setdefault((r.path, r.start, r.end), set()).add((r.long_name, r.occurrence))
    floors: list[str | None] = []
    for r in rows:
        if r.scope in cc_only_scopes or r.scope not in lane_scopes:
            floors.append(None)
        elif len(by_span[(r.path, r.start, r.end)]) > 1:
            floors.append("shared-span")
        elif r.path.lower().endswith(".py") and (r.start == r.end or r.inline_body == 1):
            floors.append("def-line")
        else:
            floors.append(None)
    return floors


def test_seed_corpus_lane_order_and_independent_cov_floor():
    """Accuracy checks 3 and 4 over the small seed corpus's two lanes:
    every lane order gives identical scored rows, and cov_floor equals what an
    independent scan of the inventory rows alone finds."""
    from crapkit.analyze import analyze_files
    from crapkit.config import load_config_text
    from crapkit.universe import assign_files

    small = Path(__file__).resolve().parents[1] / "accuracy" / "corpus_goldens" / "small"
    cfg = load_config_text((small / "crapkit.toml").read_text(encoding="utf-8"), root=small)
    rel_files = sorted(
        p.relative_to(small).as_posix() for p in small.rglob("*") if p.is_file()
    )
    assigned = assign_files(rel_files, cfg)
    all_files = sorted({p for paths in assigned.values() for p in paths})
    records_by_file, _, _ = analyze_files(small, all_files, cache={}, workers=1)
    rows = build_inventory_rows({
        scope: [r for p in paths for r in records_by_file.get(p, ())]
        for scope, paths in assigned.items()
    })
    py_cov, _, _ = parse_coveragepy_both_file(small / "recorded" / "py.json", path_prefix="")
    js_cov, _, _ = parse_istanbul_both_file(small / "recorded" / "js.json", repo_root="")

    def merged(order):
        out: dict[str, list[FnCoverage]] = {}
        for part in order:
            for path, fns in part.items():
                out.setdefault(path, []).extend(fns)
        return out

    lane_scopes = {scope for lane in cfg.lanes for scope in lane.scopes}
    cc_only = frozenset(s.name for s in cfg.scopes if s.coverage_optional)
    scope_targets = cfg.scope_targets

    forward = score_rows(rows, merged((py_cov, js_cov)), lane_scopes=lane_scopes,
                         target=cfg.target, scope_targets=scope_targets, cc_only_scopes=cc_only)
    backward = score_rows(rows, merged((js_cov, py_cov)), lane_scopes=lane_scopes,
                          target=cfg.target, scope_targets=scope_targets, cc_only_scopes=cc_only)

    assert forward == backward
    assert [r.cov_floor for r in forward] == _independent_floor(rows, lane_scopes, cc_only)
    assert all(r.cov_reason in REASONS for r in forward)


def test_only_score_imports_floor_helpers_and_packet_drops_span_helpers():
    """Guard: no module under src/crapkit other than score.py imports
    shares_its_def_line or _shared_source_spans, and packet.py defines neither
    _shares_span nor _same_span."""
    src_root = Path(__file__).resolve().parents[2] / "src" / "crapkit"
    forbidden_imports = {"shares_its_def_line", "_shared_source_spans"}
    forbidden_packet_defs = {"_shares_span", "_same_span"}
    bad_imports: list[tuple[str, str]] = []
    bad_defs: list[str] = []

    for py_file in sorted(src_root.rglob("*.py")):
        rel = py_file.relative_to(src_root).as_posix()
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=rel)
        if rel != "score.py":
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    for alias in node.names:
                        if alias.name in forbidden_imports:
                            bad_imports.append((rel, alias.name))
                elif isinstance(node, ast.Attribute) and node.attr in forbidden_imports:
                    bad_imports.append((rel, node.attr))
        if rel == "packet.py":
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    if node.name in forbidden_packet_defs:
                        bad_defs.append(node.name)

    assert bad_imports == [], f"unexpected imports of floor helpers: {bad_imports}"
    assert bad_defs == [], f"deleted helpers still defined in packet.py: {bad_defs}"
    assert not hasattr(packet, "_shares_span")
    assert not hasattr(packet, "_same_span")
