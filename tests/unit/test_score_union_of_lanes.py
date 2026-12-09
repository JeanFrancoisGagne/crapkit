"""Multi-lane union in score_rows: statements and branch arcs across lanes.

When several lanes measure one file, score_rows unions the statements any lane
ran and the branch arcs any lane ran (exact for coverage.py and istanbul;
per-line maximum for line-evidence readers such as lcov). The joined figure is
never below the best single lane's figure, a lane whose record does not span
the function adds nothing, and lane declaration order never moves a score.
"""
from __future__ import annotations

from array import array
import json
from pathlib import Path
import subprocess
import sys

import pytest

from crapkit import analyze, coverage_istanbul, coverage_lcov, coverage_py
from crapkit.cli import main
from crapkit.config import Lane
from crapkit.score import FileEvidence, FnCoverage, score_rows, scored_tsv_lines
from crapkit.snapshot import InventoryRow, build_inventory_rows

LANE_SCOPES = {"src"}
PY_PATH = "src/mod.py"
TS_PATH = "src/mod.ts"
RS_PATH = "src/mod.rs"


def _row(path: str, start: int = 1, end: int = 12, name: str = "probe( )", ccn: int = 8):
    return InventoryRow("src", path, name, start, end, ccn, ccn, ccn, end - start + 1, 1, 1, 0)


def _lane(parser: str, artifact: str = "cov.dat") -> Lane:
    return Lane(name="l", command="x", artifact=artifact, parser=parser, scopes=("src",))


def _py_report(
    path: str,
    *,
    exec_lines: list[int],
    miss_lines: list[int],
    exec_branches: list[list[int]],
    miss_branches: list[list[int]],
    excl_lines: list[int] | None = None,
    extra_fns: dict | None = None,
) -> dict:
    excl = excl_lines or []
    fn = {
        "start_line": 1,
        "executed_lines": exec_lines,
        "missing_lines": miss_lines,
        "excluded_lines": excl,
        "executed_branches": exec_branches,
        "missing_branches": miss_branches,
        "summary": {
            "num_statements": len(exec_lines) + len(miss_lines),
            "covered_lines": len(exec_lines),
            "num_branches": len(exec_branches) + len(miss_branches),
            "covered_branches": len(exec_branches),
            "excluded_lines": len(excl),
        },
    }
    fns = {"probe": fn, **(extra_fns or {})}
    return {
        "meta": {"version": "7.16.1", "branch_coverage": True},
        "files": {
            path: {
                "executed_lines": sorted({*exec_lines}),
                "missing_lines": sorted({*miss_lines}),
                "excluded_lines": excl,
                "executed_branches": exec_branches,
                "missing_branches": miss_branches,
                "functions": fns,
            }
        },
    }


def _read_py(tmp_path: Path, name: str, doc: dict):
    artifact = tmp_path / f"{name}.json"
    artifact.write_text(json.dumps(doc), encoding="utf-8")
    return coverage_py.parse_coveragepy_both_file(artifact, path_prefix="")


def _istanbul_report(
    root: Path,
    rel: str,
    *,
    stmt_hits: list[tuple[int, int]],
    branch_hits: list[tuple[int, list[int]]],
    end_line: int = 12,
) -> dict:
    key = f"{root.as_posix()}/{rel}"
    stmt_map = {str(i): {"start": {"line": line, "column": 2}}
                for i, (line, _) in enumerate(stmt_hits)}
    s = {str(i): hit for i, (_, hit) in enumerate(stmt_hits)}
    b_map = {
        str(i): {
            "loc": {"start": {"line": line, "column": 2}},
            "locations": [{"start": {"line": line}} for _ in hits],
        }
        for i, (line, hits) in enumerate(branch_hits)
    }
    b = {str(i): hits for i, (_, hits) in enumerate(branch_hits)}
    return {
        key: {
            "path": key,
            "fnMap": {
                "0": {
                    "name": "probe",
                    "decl": {"start": {"line": 1, "column": 0}},
                    "loc": {"start": {"line": 1, "column": 0}, "end": {"line": end_line, "column": 1}},
                }
            },
            "f": {"0": 1 if any(h > 0 for _, h in stmt_hits) else 0},
            "statementMap": stmt_map,
            "s": s,
            "branchMap": b_map,
            "b": b,
        }
    }


def _read_istanbul(tmp_path: Path, name: str, doc: dict):
    artifact = tmp_path / f"{name}.json"
    artifact.write_text(json.dumps(doc), encoding="utf-8")
    return coverage_istanbul.parse_istanbul_both_file(artifact, repo_root=tmp_path.as_posix())


def _read_lcov(tmp_path: Path, name: str, lines: list[str]):
    artifact = tmp_path / f"{name}.info"
    artifact.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return coverage_lcov.read(_lane("lcov", artifact.name), tmp_path, artifact)


def _score_pair(inv: InventoryRow, a_out, b_out, path: str):
    """Score two reader outputs in both declaration orders and assert they match."""
    cov_a, ev_a = a_out[0], a_out[1]
    cov_b, ev_b = b_out[0], b_out[1]
    results = []
    for (c1, e1), (c2, e2) in (((cov_a, ev_a), (cov_b, ev_b)),
                               ((cov_b, ev_b), (cov_a, ev_a))):
        merged_cov = {path: [*c1.get(path, ()), *c2.get(path, ())]}
        merged_ev = {path: [e for m in (e1, e2) if path in m for e in (m[path],)]}
        (scored,) = score_rows([inv], merged_cov, lane_scopes=LANE_SCOPES, target=10,
                               evidence_by_path=merged_ev)
        results.append(scored)
    assert results[0] == results[1], "lane declaration order must never move a score"
    return results[0]


# --- 1. Table test across coverage.py, istanbul and lcov ---------------------

ALL_ARCS_8 = [[3, 4], [3, 5], [5, 6], [5, 7], [7, 8], [7, 9], [9, 10], [9, 11]]
TRUE_ARCS_4 = [[3, 4], [5, 6], [7, 8], [9, 10]]
FALSE_ARCS_4 = [[3, 5], [5, 7], [7, 9], [9, 11]]
EXTRA_ARCS_2 = [[11, 12], [11, 13]]
ALL_LINES_10 = [2, 3, 4, 5, 6, 7, 8, 9, 10, 11]
FALSE_LINES_6 = [2, 3, 5, 7, 9, 11]


@pytest.mark.parametrize("case, expected_cov", [
    ("complementary-halves", 1.0),
    ("all-and-none", 1.0),
    ("same-half", 0.5),
    ("excluded-lines-floor", 1.0),
])
def test_coveragepy_two_lane_table(tmp_path, case, expected_cov):
    if case == "complementary-halves":
        doc_a = _py_report(PY_PATH, exec_lines=ALL_LINES_10, miss_lines=[],
                           exec_branches=TRUE_ARCS_4, miss_branches=FALSE_ARCS_4)
        doc_b = _py_report(PY_PATH, exec_lines=FALSE_LINES_6, miss_lines=[4, 6, 8, 10],
                           exec_branches=FALSE_ARCS_4, miss_branches=TRUE_ARCS_4)
        inv = _row(PY_PATH, 1, 11)
    elif case == "all-and-none":
        doc_a = _py_report(PY_PATH, exec_lines=ALL_LINES_10, miss_lines=[],
                           exec_branches=ALL_ARCS_8, miss_branches=[])
        doc_b = _py_report(PY_PATH, exec_lines=[], miss_lines=ALL_LINES_10,
                           exec_branches=[], miss_branches=ALL_ARCS_8)
        inv = _row(PY_PATH, 1, 11)
    elif case == "same-half":
        doc_a = _py_report(PY_PATH, exec_lines=ALL_LINES_10, miss_lines=[],
                           exec_branches=TRUE_ARCS_4, miss_branches=FALSE_ARCS_4)
        doc_b = _py_report(PY_PATH, exec_lines=ALL_LINES_10, miss_lines=[],
                           exec_branches=TRUE_ARCS_4, miss_branches=FALSE_ARCS_4)
        inv = _row(PY_PATH, 1, 11)
    else:
        # Lane A excludes lines 12-13 (lists and runs 8 arcs -> 1.0); lane B
        # lists 10 arcs (the 2 excluded lines included) and misses those 2 -> 0.8.
        # Union is 8/10 = 0.8, so step 3's floor keeps lane A's 1.0.
        doc_a = _py_report(PY_PATH, exec_lines=ALL_LINES_10, miss_lines=[],
                           exec_branches=ALL_ARCS_8, miss_branches=[],
                           excl_lines=[12, 13])
        doc_b = _py_report(PY_PATH, exec_lines=ALL_LINES_10, miss_lines=[12, 13],
                           exec_branches=ALL_ARCS_8, miss_branches=EXTRA_ARCS_2)
        inv = _row(PY_PATH, 1, 13)

    row = _score_pair(inv, _read_py(tmp_path, "a", doc_a), _read_py(tmp_path, "b", doc_b), PY_PATH)
    assert (row.cov, row.flag) == (expected_cov, "measured")


@pytest.mark.parametrize("case, expected_cov", [
    ("complementary-halves", 1.0),
    ("all-and-none", 1.0),
    ("same-half", 0.5),
    ("excluded-lines-floor", 1.0),
])
def test_istanbul_two_lane_table(tmp_path, case, expected_cov):
    stmts_all = [(line, 1) for line in range(2, 10)]
    stmts_none = [(line, 0) for line in range(2, 10)]
    if case == "complementary-halves":
        doc_a = _istanbul_report(tmp_path, TS_PATH, stmt_hits=stmts_all,
                                 branch_hits=[(3, [1, 0]), (5, [1, 0]), (7, [1, 0]), (9, [1, 0])])
        doc_b = _istanbul_report(tmp_path, TS_PATH, stmt_hits=stmts_all,
                                 branch_hits=[(3, [0, 1]), (5, [0, 1]), (7, [0, 1]), (9, [0, 1])])
    elif case == "all-and-none":
        doc_a = _istanbul_report(tmp_path, TS_PATH, stmt_hits=stmts_all,
                                 branch_hits=[(3, [1, 1]), (5, [1, 1]), (7, [1, 1]), (9, [1, 1])])
        doc_b = _istanbul_report(tmp_path, TS_PATH, stmt_hits=stmts_none,
                                 branch_hits=[(3, [0, 0]), (5, [0, 0]), (7, [0, 0]), (9, [0, 0])])
    elif case == "same-half":
        doc_a = _istanbul_report(tmp_path, TS_PATH, stmt_hits=stmts_all,
                                 branch_hits=[(3, [1, 0]), (5, [1, 0]), (7, [1, 0]), (9, [1, 0])])
        doc_b = _istanbul_report(tmp_path, TS_PATH, stmt_hits=stmts_all,
                                 branch_hits=[(3, [1, 0]), (5, [1, 0]), (7, [1, 0]), (9, [1, 0])])
    else:
        # Lane A lists and runs 8 arcs (4 branches); lane B lists 10 arcs (5 branches)
        # and misses the 2 arcs of the 5th branch -> union 8/10, floor keeps A's 1.0.
        doc_a = _istanbul_report(tmp_path, TS_PATH, stmt_hits=stmts_all,
                                 branch_hits=[(3, [1, 1]), (5, [1, 1]), (7, [1, 1]), (9, [1, 1])])
        doc_b = _istanbul_report(tmp_path, TS_PATH, stmt_hits=[*stmts_all, (11, 0)],
                                 branch_hits=[(3, [1, 1]), (5, [1, 1]), (7, [1, 1]), (9, [1, 1]),
                                              (11, [0, 0])])

    inv = _row(TS_PATH, 1, 12)
    row = _score_pair(inv, _read_istanbul(tmp_path, "a", doc_a),
                      _read_istanbul(tmp_path, "b", doc_b), TS_PATH)
    assert (row.cov, row.flag) == (expected_cov, "measured")


@pytest.mark.parametrize("case, lines_a, lines_b, expected_cov", [
    # Complementary statements (no branches): union is 4/4 = 1.0.
    ("complementary-statements",
     [f"SF:{RS_PATH}", "DA:2,1", "DA:3,1", "DA:4,0", "DA:5,0", "end_of_record"],
     [f"SF:{RS_PATH}", "DA:2,0", "DA:3,0", "DA:4,1", "DA:5,1", "end_of_record"],
     1.0),
    # Branch lines: lcov hands (line, total, covered) triples, so each branch
    # line takes the per-line maximum (not a sum across arms on one line).
    # Complementary full lines (line 3 2/2 in A, line 5 2/2 in B) reach 4/4 = 1.0.
    ("complementary-branch-lines-per-line-max",
     [f"SF:{RS_PATH}", "DA:2,1", "DA:3,1", "DA:5,0",
      "BRDA:3,0,0,1", "BRDA:3,0,1,1", "BRDA:5,0,0,0", "BRDA:5,0,1,0", "end_of_record"],
     [f"SF:{RS_PATH}", "DA:2,1", "DA:3,0", "DA:5,1",
      "BRDA:3,0,0,0", "BRDA:3,0,1,0", "BRDA:5,0,0,1", "BRDA:5,0,1,1", "end_of_record"],
     1.0),
    # Opposite arms on the SAME line: lcov keeps no arcs, so per-line max of
    # (1 of 2) and (1 of 2) stays 1 of 2 = 0.5, a lower bound of the true union.
    ("same-line-opposite-arms-stays-per-line-max",
     [f"SF:{RS_PATH}", "DA:3,1", "BRDA:3,0,0,1", "BRDA:3,0,1,0", "end_of_record"],
     [f"SF:{RS_PATH}", "DA:3,1", "BRDA:3,0,0,0", "BRDA:3,0,1,1", "end_of_record"],
     0.5),
    ("all-and-none",
     [f"SF:{RS_PATH}", "DA:2,1", "DA:3,1", "BRDA:3,0,0,1", "BRDA:3,0,1,1", "end_of_record"],
     [f"SF:{RS_PATH}", "DA:2,0", "DA:3,0", "BRDA:3,0,0,0", "BRDA:3,0,1,0", "end_of_record"],
     1.0),
    ("same-half",
     [f"SF:{RS_PATH}", "DA:2,1", "DA:3,0", "BRDA:3,0,0,1", "BRDA:3,0,1,0", "end_of_record"],
     [f"SF:{RS_PATH}", "DA:2,1", "DA:3,0", "BRDA:3,0,0,1", "BRDA:3,0,1,0", "end_of_record"],
     0.5),
    # Lane A lists and runs 8 arms (4 lines x 2); lane B adds a 5th branch line
    # with 2 missed arms -> union 8/10 = 0.8, floor keeps lane A's 1.0.
    ("excluded-lines-floor",
     [f"SF:{RS_PATH}", "DA:2,1",
      "BRDA:3,0,0,1", "BRDA:3,0,1,1", "BRDA:5,0,0,1", "BRDA:5,0,1,1",
      "BRDA:7,0,0,1", "BRDA:7,0,1,1", "BRDA:9,0,0,1", "BRDA:9,0,1,1", "end_of_record"],
     [f"SF:{RS_PATH}", "DA:2,1",
      "BRDA:3,0,0,1", "BRDA:3,0,1,1", "BRDA:5,0,0,1", "BRDA:5,0,1,1",
      "BRDA:7,0,0,1", "BRDA:7,0,1,1", "BRDA:9,0,0,1", "BRDA:9,0,1,1",
      "BRDA:11,0,0,0", "BRDA:11,0,1,0", "end_of_record"],
     1.0),
])
def test_lcov_two_lane_table(tmp_path, case, lines_a, lines_b, expected_cov):
    inv = _row(RS_PATH, 1, 12)
    row = _score_pair(inv, _read_lcov(tmp_path, "a", lines_a),
                      _read_lcov(tmp_path, "b", lines_b), RS_PATH)
    assert (row.cov, row.flag) == (expected_cov, "measured")


# --- 2. The real coverage.py --cov-branch probe ------------------------------

PROBE_SOURCE = """\
def probe(a, b, c, d, e, f, g):
    out = 0
    if a and b:
        out += 1
    if c and d:
        out += 2
    if e and f:
        out += 4
    if g:
        out += 8
    return out
"""


def test_the_coveragepy_probe_unions_two_branch_lanes_to_full_coverage(tmp_path):
    """ccn 8, 8 branch arcs over 10 statements: lane A runs the true arm of
    each `if` (4/8 -> cov 0.50, CRAP 16.00), lane B the false arm (4/8 -> 0.50,
    CRAP 16.00); together they score cov 1.00 and CRAP 8.00, passing ceiling 10,
    matching the single-run file."""
    (tmp_path / "mod.py").write_text(PROBE_SOURCE, encoding="utf-8")
    (tmp_path / "ta").mkdir()
    (tmp_path / "tb").mkdir()
    (tmp_path / "ta" / "test_a.py").write_text(
        "from mod import probe\n"
        "def test_true():\n"
        "    assert probe(True, True, True, True, True, True, True) == 15\n",
        encoding="utf-8",
    )
    (tmp_path / "tb" / "test_b.py").write_text(
        "from mod import probe\n"
        "def test_false():\n"
        "    assert probe(False, False, False, False, False, False, False) == 0\n",
        encoding="utf-8",
    )

    for name, folder in (("a", "ta"), ("b", "tb"), ("both", ".")):
        subprocess.run(
            [sys.executable, "-m", "pytest", folder, "--cov=mod", "--cov-branch",
             f"--cov-report=json:{name}.json", "-q"],
            cwd=tmp_path, check=True, capture_output=True, text=True,
        )

    cov_a, ev_a, _ = coverage_py.parse_coveragepy_both_file(tmp_path / "a.json", path_prefix="")
    cov_b, ev_b, _ = coverage_py.parse_coveragepy_both_file(tmp_path / "b.json", path_prefix="")
    cov_ab, ev_ab, _ = coverage_py.parse_coveragepy_both_file(tmp_path / "both.json", path_prefix="")

    recs, _, _ = analyze.analyze_files(tmp_path, ["mod.py"], cache={})
    inv = build_inventory_rows({"src": recs["mod.py"]})
    assert inv[0].ccn == 8

    (alone_a,) = score_rows(inv, cov_a, lane_scopes=LANE_SCOPES, target=10,
                            evidence_by_path={"mod.py": [ev_a["mod.py"]]})
    (alone_b,) = score_rows(inv, cov_b, lane_scopes=LANE_SCOPES, target=10,
                            evidence_by_path={"mod.py": [ev_b["mod.py"]]})
    (one_run,) = score_rows(inv, cov_ab, lane_scopes=LANE_SCOPES, target=10,
                            evidence_by_path={"mod.py": [ev_ab["mod.py"]]})
    both_lanes = _score_pair(inv[0], (cov_a, ev_a), (cov_b, ev_b), "mod.py")

    assert (alone_a.cov, alone_a.crap, alone_a.remedy) == (0.5, 16.0, "add-tests")
    assert (alone_b.cov, alone_b.crap, alone_b.remedy) == (0.5, 16.0, "add-tests")
    assert (both_lanes.cov, both_lanes.crap, both_lanes.remedy) == (1.0, 8.0, "ok")
    assert both_lanes == one_run


# --- 3. Mixed branch + statement-only lanes, non-spanning lane, single lane --

def test_branch_lane_beside_statement_only_line_evidence_never_lowers_score(tmp_path):
    doc = _py_report(PY_PATH, exec_lines=[2, 3, 4], miss_lines=[5],
                     exec_branches=[[3, 4]], miss_branches=[[3, 5]])
    cov_py, ev_py, _ = _read_py(tmp_path, "py", doc)
    stmt_full = FileEvidence(array("I", [2, 3, 4, 5]), array("I"))
    stmt_low = FileEvidence(array("I", [2]), array("I", [3, 4, 5]))
    inv = _row(PY_PATH, 1, 5, ccn=3)

    (high,) = score_rows([inv], cov_py, lane_scopes=LANE_SCOPES,
                         evidence_by_path={PY_PATH: [ev_py[PY_PATH], stmt_full]})
    (low,) = score_rows([inv], cov_py, lane_scopes=LANE_SCOPES,
                        evidence_by_path={PY_PATH: [ev_py[PY_PATH], stmt_low]})
    assert high.cov == 1.0
    assert low.cov == 0.5


def test_non_spanning_lane_adds_nothing_and_single_lane_bytes_stay_identical(tmp_path):
    doc_main = _py_report(PY_PATH, exec_lines=[2, 3], miss_lines=[4, 5],
                          exec_branches=[[3, 4]], miss_branches=[[3, 5]])
    other_fn = {
        "other": {
            "start_line": 20, "executed_lines": [21, 22], "missing_lines": [],
            "excluded_lines": [], "executed_branches": [[21, 22]], "missing_branches": [],
            "summary": {"num_statements": 2, "covered_lines": 2,
                        "num_branches": 1, "covered_branches": 1, "excluded_lines": 0},
        }
    }
    doc_other = {
        "meta": {"version": "7.16.1", "branch_coverage": True},
        "files": {PY_PATH: {"executed_lines": [21, 22], "missing_lines": [],
                            "executed_branches": [[21, 22]], "missing_branches": [],
                            "functions": other_fn}},
    }
    cov_m, ev_m, _ = _read_py(tmp_path, "main", doc_main)
    cov_o, ev_o, _ = _read_py(tmp_path, "other", doc_other)
    rows = [_row(PY_PATH, 1, 6, name="probe( )", ccn=3),
            _row(PY_PATH, 20, 23, name="other( )", ccn=2)]

    single_bytes = "".join(scored_tsv_lines(
        score_rows([rows[0]], cov_m, lane_scopes=LANE_SCOPES,
                   evidence_by_path={PY_PATH: [ev_m[PY_PATH]]})))
    single_no_ev = "".join(scored_tsv_lines(
        score_rows([rows[0]], cov_m, lane_scopes=LANE_SCOPES)))
    assert single_bytes == single_no_ev

    combined = score_rows(rows, {PY_PATH: [*cov_m[PY_PATH], *cov_o[PY_PATH]]},
                          lane_scopes=LANE_SCOPES,
                          evidence_by_path={PY_PATH: [ev_m[PY_PATH], ev_o[PY_PATH]]})
    assert (combined[0].cov, combined[1].cov) == (0.5, 1.0)


# --- 4. E2E verify: uncovered-changed-lines and coverage agree on statements -

def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.email=t@example.com", "-c", "user.name=t",
         "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false", *args],
        cwd=root, check=True, capture_output=True, text=True,
    )


def test_verify_uncovered_changed_lines_and_coverage_agree_on_two_lane_file(tmp_path, capsys):
    """Two lanes split a branchless function's statements across two halves.
    verify reports zero uncovered changed lines AND cov 1.0 on the function."""
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "steps.py").write_text(
        "def run_steps(flag):\n"
        "    x = 1\n"
        "    return x\n",
        encoding="utf-8",
    )
    lane_a = _py_report(
        "src/steps.py",
        exec_lines=[2, 3], miss_lines=[4, 5],
        exec_branches=[], miss_branches=[],
    )
    lane_b = _py_report(
        "src/steps.py",
        exec_lines=[4, 5], miss_lines=[2, 3],
        exec_branches=[], miss_branches=[],
    )
    (repo / ".crapkit" / "cov").mkdir(parents=True)
    (repo / ".crapkit" / "cov" / "a.json").write_text(json.dumps(lane_a), encoding="utf-8")
    (repo / ".crapkit" / "cov" / "b.json").write_text(json.dumps(lane_b), encoding="utf-8")
    (repo / "crapkit.toml").write_text(
        '[crapkit]\n'
        'target = 10\n'
        'analysis_workers = 1\n\n'
        '[[scope]]\n'
        'name = "src"\n'
        'paths = ["src"]\n'
        'languages = ["python"]\n\n'
        '[[lane]]\n'
        'name = "a"\n'
        'command = "python -c pass"\n'
        'artifact = ".crapkit/cov/a.json"\n'
        'parser = "coveragepy"\n'
        'scopes = ["src"]\n'
        'full_suite = false\n\n'
        '[[lane]]\n'
        'name = "b"\n'
        'command = "python -c pass"\n'
        'artifact = ".crapkit/cov/b.json"\n'
        'parser = "coveragepy"\n'
        'scopes = ["src"]\n'
        'full_suite = false\n',
        encoding="utf-8",
    )
    (repo / ".gitignore").write_text(".crapkit/\n", encoding="utf-8")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")

    assert main(["coverage", "--reuse-artifacts", "--repo", str(repo)]) == 0
    capsys.readouterr()

    # Edit src/steps.py so all four body lines are changed lines.
    (repo / "src" / "steps.py").write_text(
        "def run_steps(flag):\n"
        "    a = 1\n"
        "    b = a + 1\n"
        "    c = b + 1\n"
        "    return c\n",
        encoding="utf-8",
    )
    code = main(["verify", "--reuse-artifacts", "--json", "--repo", str(repo)])
    out, err = capsys.readouterr()
    assert code == 0, err
    payload = json.loads(out)
    assert payload["counts"]["diff_uncovered_count"] == 0

    # Export the scored rows to confirm coverage agrees: 4 of 4 statements = 1.0.
    assert main(["coverage", "--reuse-artifacts", "--export", str(repo / "scored.tsv"),
                 "--repo", str(repo)]) == 0
    capsys.readouterr()
    from crapkit.score import parse_scored_tsv
    (scored_row,) = parse_scored_tsv((repo / "scored.tsv").read_text(encoding="utf-8"))
    assert (scored_row.cov, scored_row.flag) == (1.0, "measured")


# --- 5. Multi-lane statement-only, zero-coverage, excluded and guard edges --

def test_three_lanes_where_one_omits_the_function_trims_absent_lane_sets():
    """Three producer lanes measure one file while only two report `f`.
    Trimming the absent lane's empty missed set preserves both complementary
    unions, shared dead lines, and partial-evidence fallback."""
    from array import array
    from crapkit.score import FileEvidence, FnCoverage

    row = InventoryRow("src", PY_PATH, "f()", 1, 6, 3, 2, 2, 6, 0, 0, 0, 1)
    ev_a = FileEvidence(None, array("I", [2]))
    ev_b = FileEvidence(None, array("I", [4]))
    ev_empty = FileEvidence(None, array("I", []))

    # Neither lane is 100%: absent lane's empty set is trimmed, complementary union -> 1.0.
    fn_a = FnCoverage("f", 1, 6, True, 0, 0, 4, 3)
    fn_b = FnCoverage("f", 1, 6, True, 0, 0, 4, 3)
    (out,) = score_rows([row], {PY_PATH: [fn_a, fn_b]}, lane_scopes=LANE_SCOPES,
                        evidence_by_path={PY_PATH: [ev_a, ev_b, ev_empty]})
    assert out.cov == 1.0

    # One lane is 100%, one misses line 4, third omits `f`: keeps 1 empty set -> 1.0.
    fn_full = FnCoverage("f", 1, 6, True, 0, 0, 4, 4)
    (out_full,) = score_rows([row], {PY_PATH: [fn_full, fn_b]}, lane_scopes=LANE_SCOPES,
                             evidence_by_path={PY_PATH: [ev_empty, ev_b, ev_empty]})
    assert out_full.cov == 1.0

    # Both lanes miss line 4 (common dead line), third omits `f`: excess + common -> 0.75.
    (out_shared,) = score_rows([row], {PY_PATH: [fn_b, fn_b]}, lane_scopes=LANE_SCOPES,
                               evidence_by_path={PY_PATH: [ev_b, ev_b, ev_empty]})
    assert out_shared.cov == 0.75

    # Two partial records but only one lane lists missed lines: kept < 2 -> falls back to best.
    fn_half = FnCoverage("f", 1, 6, True, 0, 0, 4, 2)
    (out_partial,) = score_rows([row], {PY_PATH: [fn_half, fn_half]}, lane_scopes=LANE_SCOPES,
                                evidence_by_path={PY_PATH: [ev_a, ev_empty, ev_empty]})
    assert out_partial.cov == 0.5


def test_zero_coverage_union_and_all_excluded_span_and_missed_by_span_guard():
    """Zero-covered arcs preserve invoked status, all-excluded spans stay
    excluded, and _missed_by_span returns {} with fewer than two lanes or no rows."""
    from array import array
    from crapkit import score
    from crapkit.score import FileEvidence, FnCoverage

    row = InventoryRow("src", PY_PATH, "f()", 1, 6, 3, 2, 2, 6, 0, 0, 0, 1)
    # Zero coverage on both lanes with arcs present -> _any_invoked checks fn.invoked.
    ev_zero = FileEvidence(None, array("I", [2, 3]), arcs=((1, 6, (2, 3), False),))
    fn_uninvoked = FnCoverage("f", 1, 6, False, 1, 0, 2, 0)
    fn_invoked = FnCoverage("f", 1, 6, True, 1, 0, 2, 0)
    (out_zero,) = score_rows([row], {PY_PATH: [fn_uninvoked, fn_invoked]}, lane_scopes=LANE_SCOPES,
                             evidence_by_path={PY_PATH: [ev_zero, ev_zero]})
    assert out_zero.cov == 0.0

    # Both lanes mark the function excluded -> stays excluded.
    fn_excl = FnCoverage("f", 1, 6, False, 0, 0, 0, 0, excluded=True)
    (out_excl,) = score_rows([row], {PY_PATH: [fn_excl, fn_excl]}, lane_scopes=LANE_SCOPES,
                             evidence_by_path={PY_PATH: [ev_zero, ev_zero]})
    assert out_excl.flag == "excluded"

    # Direct guard checks on _missed_by_span.
    assert score._missed_by_span({}, [ev_zero, ev_zero]) == {}
    assert score._missed_by_span({(1, 6): [fn_invoked]}, [ev_zero]) == {}


def test_statement_union_matches_fn_span_when_shorter_than_inventory(tmp_path):
    """coverage.py and istanbul statement union keys missed lines by FnCoverage
    spans, not lizard inventory spans, so multiline-ending functions (fn.end <
    row.end) still union across lanes and a sibling line-evidence span does not
    interfere."""
    # coverage.py statement-only where lizard spans (1, 6) and coverage.py ends at 4.
    doc_py_a = _py_report(PY_PATH, exec_lines=[2, 3], miss_lines=[4],
                          exec_branches=[], miss_branches=[])
    doc_py_b = _py_report(PY_PATH, exec_lines=[2, 4], miss_lines=[3],
                          exec_branches=[], miss_branches=[])
    inv_py = _row(PY_PATH, 1, 6, ccn=2)
    scored_py = _score_pair(inv_py, _read_py(tmp_path, "py_a", doc_py_a),
                            _read_py(tmp_path, "py_b", doc_py_b), PY_PATH)
    assert (scored_py.cov, scored_py.flag) == (1.0, "measured")

    # istanbul branchless function where lizard spans (1, 8) and loc.end.line is 5.
    doc_ts_a = _istanbul_report(tmp_path, TS_PATH,
                                stmt_hits=[(2, 1), (3, 1), (4, 0), (5, 0)],
                                branch_hits=[], end_line=5)
    doc_ts_b = _istanbul_report(tmp_path, TS_PATH,
                                stmt_hits=[(2, 0), (3, 0), (4, 1), (5, 1)],
                                branch_hits=[], end_line=5)
    inv_ts = _row(TS_PATH, 1, 8, ccn=2)
    scored_ts = _score_pair(inv_ts, _read_istanbul(tmp_path, "ts_a", doc_ts_a),
                            _read_istanbul(tmp_path, "ts_b", doc_ts_b), TS_PATH)
    assert (scored_ts.cov, scored_ts.flag) == (1.0, "measured")

    # Mixed producer lanes (fn span 1..4) beside a line-evidence lane on a
    # sibling function (inventory span 10..14): the joined-only group is skipped
    # by _producer_spans and the multiline producer union still reaches 1.0.
    cov_a, ev_a, _ = _read_py(tmp_path, "mix_a", doc_py_a)
    cov_b, ev_b, _ = _read_py(tmp_path, "mix_b", doc_py_b)
    inv_other = _row(PY_PATH, 10, 14, name="other( )", ccn=2)
    line_ev = FileEvidence(array("I", [11, 12]), array("I", [13]))
    scored_probe, scored_other = score_rows(
        [inv_py, inv_other], {PY_PATH: [*cov_a[PY_PATH], *cov_b[PY_PATH]]},
        lane_scopes=LANE_SCOPES,
        evidence_by_path={PY_PATH: [ev_a[PY_PATH], ev_b[PY_PATH], line_ev]},
    )
    assert (scored_probe.cov, scored_probe.flag) == (1.0, "measured")
    assert (scored_other.cov, scored_other.flag) == (pytest.approx(2 / 3), "measured")


def test_nested_multiline_functions_attribute_missed_lines_to_innermost_fn_span():
    """Nested functions whose FnCoverage spans are shorter than their inventory
    spans keep missed lines in their innermost FnCoverage span without
    double-counting or leaking inner dead lines into the outer function."""
    outer_row = _row(PY_PATH, 1, 14, name="outer( flag )", ccn=3)
    inner_row = _row(PY_PATH, 6, 11, name="inner( y )", ccn=2)

    outer_a = FnCoverage("outer", 1, 12, True, 0, 0, 5, 4)
    outer_b = FnCoverage("outer", 1, 12, True, 0, 0, 5, 4)
    inner_a = FnCoverage("outer.inner", 6, 9, True, 0, 0, 3, 2)
    inner_b = FnCoverage("outer.inner", 6, 9, True, 0, 0, 3, 2)

    # Complementary misses in both outer ({5} vs {3}) and inner ({9} vs {8}) -> both 1.0.
    ev_a = FileEvidence(None, array("I", [5, 9]))
    ev_b = FileEvidence(None, array("I", [3, 8]))
    both_full = score_rows(
        [outer_row, inner_row],
        {PY_PATH: [outer_a, inner_a, outer_b, inner_b]},
        lane_scopes=LANE_SCOPES,
        evidence_by_path={PY_PATH: [ev_a, ev_b]},
    )
    assert [r.cov for r in both_full] == [1.0, 1.0]

    # Inner misses line 9 in BOTH lanes while outer misses disjoint {5} vs {3}:
    # outer reaches 1.0 and inner stays at 2/3.
    ev_b_shared_inner = FileEvidence(None, array("I", [3, 9]))
    outer_full_inner_partial = score_rows(
        [outer_row, inner_row],
        {PY_PATH: [outer_a, inner_a, outer_b, inner_b]},
        lane_scopes=LANE_SCOPES,
        evidence_by_path={PY_PATH: [ev_a, ev_b_shared_inner]},
    )
    assert outer_full_inner_partial[0].cov == 1.0
    assert outer_full_inner_partial[1].cov == pytest.approx(2 / 3)



def test_union_helpers_boundary_counts_and_exact_span_selection():
    from crapkit import score
    from crapkit.analyze import FunctionRecord

    # _any_invoked: b_cov > 0 alone, s_cov > 0 alone, both 0 with invoked=False vs True
    uninvoked = [FnCoverage("f", 1, 5, False, 0, 0, 0, 0)]
    invoked_fn = [FnCoverage("f", 1, 5, True, 0, 0, 0, 0)]
    assert score._any_invoked(uninvoked, 1, 0) is True
    assert score._any_invoked(uninvoked, 0, 1) is True
    assert score._any_invoked(uninvoked, 0, 0) is False
    assert score._any_invoked(invoked_fn, 0, 0) is True

    # _has_any_branch: boundary at branches_total == 1
    assert score._has_any_branch([FnCoverage("f", 1, 5, True, 1, 0, 0, 0)]) is True
    assert score._has_any_branch([FnCoverage("f", 1, 5, True, 0, 0, 2, 1)]) is False

    # _stmt_fns: boundary at statements_total == 0 vs == 1
    f0 = FnCoverage("f", 1, 5, True, 0, 0, 0, 0)
    f1 = FnCoverage("f", 1, 5, True, 0, 0, 1, 1)
    assert score._stmt_fns([f0, f1]) == [f1]

    # _union_statements: excess > 0 clamped at 0, and single stmt_fn returns None
    one_stmt = [FnCoverage("f", 1, 5, True, 0, 0, 2, 1)]
    assert score._union_statements(one_stmt, [{2}, {3}]) is None
    two_zero = [FnCoverage("f", 1, 5, True, 0, 0, 1, 0), FnCoverage("f", 1, 5, True, 0, 0, 1, 0)]
    assert score._union_statements(two_zero, [{2}, {2}]) == (1, 0)
    excess_fns = [FnCoverage("f", 1, 5, True, 0, 0, 2, 0), FnCoverage("f", 1, 5, True, 0, 0, 2, 0)]
    assert score._union_statements(excess_fns, [{2}, {2}]) == (2, 0)

    # _full_lane_count: distinguishes 0, 1, 2 full_listing lanes
    fl_a = FnCoverage("a", 1, 5, True, 0, 0, 1, 1, full_listing=True)
    fl_b = FnCoverage("b", 1, 5, True, 0, 0, 1, 1, full_listing=True)
    assert score._full_lane_count([fl_a, fl_b]) == 2
    assert score._full_lane_count([fl_a]) == 1

    # _best_exact: single-line overlap (o == 1) matches, and narrower span wins tie
    row = FunctionRecord("pkg/a.py", "f()", 10, 10, 1, 1, 1, 1, 0, 0, 0, 1, False)
    narrow = FnCoverage("f", 10, 10, True, 0, 0, 1, 1)
    wide = FnCoverage("f", 9, 12, True, 0, 0, 1, 0)
    assert score._best_exact(row, [wide, narrow]) is narrow

    # _producer_spans anchors span start at column 0 so missed line == start is attributed
    spans = score._producer_spans({(10, 15): [narrow]})
    assert spans[0][8] == (10, 0)
    # _union_line_evidence returns unsigned int ('I') arrays
    ev_u = score._union_line_evidence([
        FileEvidence(array("I", [1]), array("I", [2]), {}),
        FileEvidence(array("I", [2]), array("I", [3]), {}),
    ])
    assert ev_u.hit_lines.typecode == "I" and ev_u.missed_lines.typecode == "I"

    # _statement_excess, _trim_absent_lanes, _union_branch_triples, _union_record, _union_stmt_counts, _merge_span_group
    f_ex = [FnCoverage("f", 1, 5, True, 0, 0, 3, 2), FnCoverage("f", 1, 5, True, 0, 0, 3, 2)]
    assert score._statement_excess(f_ex, [{2}, {3}], set()) == 0
    assert score._statement_excess(f_ex, [{2}, {2}], {2}) == 0
    f_ex2 = [FnCoverage("f", 1, 5, True, 0, 0, 4, 1), FnCoverage("f", 1, 5, True, 0, 0, 4, 1)]
    assert score._statement_excess(f_ex2, [{2}, {2}], {2}) == 2
    trimmed = score._trim_absent_lanes([fl_a], [{2}, set(), set()])
    assert trimmed == [{2}, set()]
    tri = score._union_branch_triples([FileEvidence(array("I", []), array("I", []), ((5, 0, 0),))])
    assert tri == ((5, 0, 0),)
    u_m = [FnCoverage("f", 1, 5, False, 0, 0, 2, 0), FnCoverage("f", 1, 5, False, 0, 0, 2, 0)]
    u_rec = score._union_record(u_m, u_m[0], FnCoverage, None, [{2}, {2}])
    assert u_rec == FnCoverage("f", 1, 5, False, 0, 0, 2, 0, False, False)
    assert u_rec.name == "f" and u_rec.invoked is False and u_rec.excluded is False and u_rec.full_listing is False
    assert score._union_stmt_counts([FnCoverage("f", 1, 5, True, 1, 1, 2, 1), FnCoverage("f", 1, 5, True, 1, 1, 2, 1)], 1, [{2}, {3}]) == (2, 2)
    assert score._union_stmt_counts([FnCoverage("f", 1, 5, True, 1, 1, 2, 1), FnCoverage("f", 1, 5, True, 1, 1, 2, 1)], 0, [{2}, {3}]) is None
    m_single = score._merge_span_group([FnCoverage("f", 1, 5, True, 0, 0, 1, 1)], None, None)
    assert m_single.name == "f" and m_single.excluded is False
    merged_out = {}
    score._apply_evidence(merged_out, {}, {"src/only.py": [FileEvidence(array("I", [1]), array("I", []), {})]})
    assert "src/only.py" in merged_out
