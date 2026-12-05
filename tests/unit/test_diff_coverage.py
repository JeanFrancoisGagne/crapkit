"""Added-lines diff coverage: changed lines with no execution are where the
next bug ships. Line-level truth comes from the same artifacts the lanes wrote."""
import json
from pathlib import Path

import pytest

from coverage_readers import parse_istanbul_missing
from coverage_readers import parse_coveragepy_missing
from crapkit.coverage_py import parse_coveragepy_both_file
from crapkit.score import ScoredRow, score_rows
from crapkit.snapshot import InventoryRow
from crapkit.verify import diff_uncovered


def test_istanbul_missing_lines_are_the_dead_statements():
    artifact = {
        "C:/r/src/a.ts": {
            "statementMap": {
                "0": {"start": {"line": 2}, "end": {"line": 2}},
                "1": {"start": {"line": 5}, "end": {"line": 5}},
                "2": {"start": {"line": 9}, "end": {"line": 9}},
            },
            "s": {"0": 3, "1": 0, "2": 0},
            "fnMap": {}, "f": {}, "branchMap": {}, "b": {},
        }
    }
    assert parse_istanbul_missing(json.dumps(artifact), repo_root="C:/r") == {"src/a.ts": {5, 9}}


def test_coveragepy_missing_lines_come_from_the_file_level():
    report = {
        "meta": {"branch_coverage": True},
        "files": {"pylib/mod.py": {"missing_lines": [4, 7], "functions": {}}},
    }
    assert parse_coveragepy_missing(json.dumps(report), path_prefix="") == {"pylib/mod.py": {4, 7}}


def test_diff_uncovered_is_the_intersection_of_changed_and_dead():
    changed = {"src/a.ts": [(1, 6)], "src/b.ts": [(10, 12)]}
    missing = {"src/a.ts": {5, 9}, "src/c.ts": {1}}
    assert diff_uncovered(changed, missing) == [("src/a.ts", 5)]


def test_diff_uncovered_is_empty_when_nothing_overlaps():
    assert diff_uncovered({"src/a.ts": [(1, 3)]}, {"src/a.ts": {9}}) == []


def test_diff_uncovered_hunk_bounds_are_inclusive_at_both_ends():
    changed = {"src/a.ts": [(4, 8)]}
    missing = {"src/a.ts": {3, 4, 6, 8, 9}}
    assert diff_uncovered(changed, missing) == [("src/a.ts", 4), ("src/a.ts", 6), ("src/a.ts", 8)]


def test_diff_uncovered_reports_each_hunk_in_range_order_lines_ascending():
    changed = {"src/b.ts": [(20, 22), (1, 3)], "src/a.ts": [(1, 9)]}
    missing = {"src/a.ts": {9, 1}, "src/b.ts": {21, 2}}
    assert diff_uncovered(changed, missing) == [
        ("src/a.ts", 1), ("src/a.ts", 9), ("src/b.ts", 21), ("src/b.ts", 2)
    ], "paths sort, hunks keep the diff's own order, lines ascend inside a hunk"


def _row(path: str, start: int, end: int, flag: str,
         cov_reason: str | None = None, cov_floor: str | None = None):
    if cov_reason is None:
        cov_reason = "silent-file" if flag == "untested" else "no-evidence"
    return ScoredRow("src", path, f"f{start}( )", start, end, 1, 1, 1, end - start + 1,
                     0, 0, 0.0, flag, 1.0, "ok", 0, 1, 0, cov_reason, cov_floor)


def test_a_changed_file_no_artifact_mentions_counts_its_untested_functions_lines():
    """Nothing imported the file, so coverage recorded nothing for it and none of
    its functions ran. Leaving it out passed a new module under a ceiling of 0."""
    changed = {"src/new.py": [(1, 9)]}
    rows = [_row("src/new.py", 2, 4, "untested", "silent-file"),
            _row("src/new.py", 7, 8, "untested", "silent-file")]
    assert diff_uncovered(changed, {}, rows) == [
        ("src/new.py", 2), ("src/new.py", 3), ("src/new.py", 4),
        ("src/new.py", 7), ("src/new.py", 8)]


def test_a_file_an_artifact_mentions_keeps_the_artifacts_own_dead_lines():
    """A measured file's rows can floor to untested (a def on its own line) while
    the artifact saw every line run; the artifact is the line-level truth there."""
    changed = {"src/a.py": [(1, 9)]}
    rows = [_row("src/a.py", 2, 4, "untested", "no-evidence", "def-line")]
    assert diff_uncovered(changed, {"src/a.py": set()}, rows) == []
    assert diff_uncovered(changed, {"src/a.py": {3}}, rows) == [("src/a.py", 3)]


def test_rows_no_lane_measures_add_no_lines():
    changed = {"src/a.py": [(1, 9)]}
    rows = [_row("src/a.py", 2, 4, "no-lane", "no-evidence"),
            _row("src/a.py", 5, 6, "cc-only", "no-evidence")]
    assert diff_uncovered(changed, {}, rows) == []


def test_untested_row_with_no_evidence_reason_does_not_count_as_silent_file():
    """_silent_file_lines reads cov_reason == 'silent-file', never flag == 'untested'
    and path not in missing."""
    changed = {"src/floored.py": [(1, 10)]}
    rows = [_row("src/floored.py", 5, 5, "untested", "no-evidence", "def-line")]
    assert diff_uncovered(changed, {}, rows) == []


def _inv(path: str, name: str, start: int, end: int, *, scope: str = "src",
         occurrence: int = 1, inline_body: int = 0) -> InventoryRow:
    return InventoryRow(scope, path, name, start, end, 1, 1, 1,
                        max(1, end - start + 1), 0, 0, 0, occurrence, inline_body)


def _covpy_fn(start: int, *, executed_lines=(), missing_lines=()) -> dict:
    return {
        "start_line": start,
        "executed_lines": list(executed_lines),
        "missing_lines": list(missing_lines),
        "excluded_lines": [],
        "summary": {
            "num_statements": len(executed_lines) + len(missing_lines),
            "covered_lines": len(executed_lines),
            "excluded_lines": 0,
        },
    }


def _base_diff_uncovered(changed_ranges: dict, missing: dict, rows: list[ScoredRow]) -> list[tuple[str, int]]:
    """The pre-0.9.0 base tree's rule: flag == 'untested' and path not in missing."""
    silent: dict[str, set[int]] = {}
    for row in rows:
        if row.flag == "untested" and row.path in changed_ranges and row.path not in missing:
            silent.setdefault(row.path, set()).update(range(row.start, row.end + 1))
    dead_by_path = {**silent, **missing}
    out = []
    for path, ranges in sorted(changed_ranges.items()):
        dead = sorted(dead_by_path.get(path, ()))
        for start, end in ranges:
            out.extend((path, line) for line in dead if start <= line <= end)
    return out


def _json_line_oracle(report_json: str, changed_ranges: dict, inv_rows: list[InventoryRow],
                      lane_scopes: set[str], cc_only_scopes: frozenset[str]) -> list[tuple[str, int]]:
    """Independent line oracle reading executed and missing lines directly with json."""
    files = json.loads(report_json)["files"]
    out = []
    for path, ranges in sorted(changed_ranges.items()):
        if path in files:
            entry = files[path]
            executed = set(entry["executed_lines"])
            missing_lines = set(entry["missing_lines"])
            assert executed.isdisjoint(missing_lines)
            dead = sorted(missing_lines)
        else:
            lines: set[int] = set()
            for row in inv_rows:
                if row.path == path and row.scope in lane_scopes and row.scope not in cc_only_scopes:
                    lines.update(range(row.start, row.end + 1))
            dead = sorted(lines)
        for start, end in ranges:
            out.extend((path, line) for line in dead if start <= line <= end)
    return out


def _diffcov_fixture(tmp_path: Path):
    """Fixture holding all 8 differential cases: silent file, silent one-line def,
    silent shared span, measured one-line def, fully covered measured file with a
    floored one-line def, measured file with an unjoined function, no-lane scope,
    and cc-only scope."""
    report_payload = {
        "files": {
            "src/meas_one.py": {
                "executed_lines": [2, 10],
                "missing_lines": [3, 4],
                "excluded_lines": [],
                "functions": {
                    "body": _covpy_fn(1, executed_lines=[2], missing_lines=[3, 4]),
                    "one": _covpy_fn(10, executed_lines=[10]),
                },
            },
            "src/meas_full.py": {
                "executed_lines": [2, 3, 10],
                "missing_lines": [],
                "excluded_lines": [],
                "functions": {
                    "ok": _covpy_fn(1, executed_lines=[2, 3]),
                    "one": _covpy_fn(10, executed_lines=[10]),
                },
            },
            "src/meas_unjoined.py": {
                "executed_lines": [2],
                "missing_lines": [3],
                "excluded_lines": [],
                "functions": {
                    "other": _covpy_fn(1, executed_lines=[2], missing_lines=[3]),
                },
            },
        },
    }
    report_text = json.dumps(report_payload)
    report_path = tmp_path / "covpy.json"
    report_path.write_text(report_text, encoding="utf-8")
    coverage_by_path, evidence, _ = parse_coveragepy_both_file(report_path, path_prefix="")
    missing = {path: set(ev.missed_lines) for path, ev in evidence.items()}

    inv_rows = [
        _inv("src/silent.py", "plain( x )", 2, 5),
        _inv("src/silent_one.py", "one( x )", 10, 10, inline_body=1),
        _inv("src/silent_shared.py", "left( x )", 20, 20, occurrence=1, inline_body=1),
        _inv("src/silent_shared.py", "right( x )", 20, 20, occurrence=2, inline_body=1),
        _inv("src/meas_one.py", "body( x )", 1, 5),
        _inv("src/meas_one.py", "one( x )", 10, 10, inline_body=1),
        _inv("src/meas_full.py", "ok( x )", 1, 4),
        _inv("src/meas_full.py", "one( x )", 10, 10, inline_body=1),
        _inv("src/meas_unjoined.py", "other( x )", 1, 4),
        _inv("src/meas_unjoined.py", "unlisted( x )", 20, 24),
        _inv("legacy/no_lane.py", "f( x )", 1, 4, scope="legacy"),
        _inv("tools/cc_only.py", "g( x )", 1, 4, scope="tools"),
    ]
    lane_scopes = {"src"}
    cc_only_scopes = frozenset({"tools"})
    scored = score_rows(inv_rows, coverage_by_path,
                        lane_scopes=lane_scopes, cc_only_scopes=cc_only_scopes)
    return report_text, inv_rows, scored, missing, lane_scopes, cc_only_scopes


@pytest.mark.parametrize("case_path,expected_lines", [
    ("src/silent.py", [("src/silent.py", 2), ("src/silent.py", 3), ("src/silent.py", 4), ("src/silent.py", 5)]),
    ("src/silent_one.py", [("src/silent_one.py", 10)]),
    ("src/silent_shared.py", [("src/silent_shared.py", 20)]),
    ("src/meas_one.py", [("src/meas_one.py", 3), ("src/meas_one.py", 4)]),
    ("src/meas_full.py", []),
    ("src/meas_unjoined.py", [("src/meas_unjoined.py", 3)]),
    ("legacy/no_lane.py", []),
    ("tools/cc_only.py", []),
], ids=[
    "silent-file",
    "silent-file-one-line-def",
    "silent-file-two-functions-one-line",
    "measured-file-one-line-def",
    "measured-file-fully-covered-floored-one-line-def",
    "measured-file-unjoined-function",
    "no-lane-scope",
    "cc-only-scope",
])
def test_diff_uncovered_matches_base_tree_and_json_oracle_per_case(tmp_path, case_path, expected_lines):
    report_text, inv_rows, scored, missing, lane_scopes, cc_only_scopes = _diffcov_fixture(tmp_path)
    changed = {case_path: [(1, 30)]}

    actual = diff_uncovered(changed, missing, scored)
    base = _base_diff_uncovered(changed, missing, scored)
    oracle = _json_line_oracle(report_text, changed, inv_rows, lane_scopes, cc_only_scopes)

    assert actual == base == oracle == expected_lines


def test_diff_uncovered_matches_base_tree_and_json_oracle_combined(tmp_path):
    report_text, inv_rows, scored, missing, lane_scopes, cc_only_scopes = _diffcov_fixture(tmp_path)
    changed = {
        "src/silent.py": [(1, 30)],
        "src/silent_one.py": [(1, 30)],
        "src/silent_shared.py": [(1, 30)],
        "src/meas_one.py": [(1, 30)],
        "src/meas_full.py": [(1, 30)],
        "src/meas_unjoined.py": [(1, 30)],
        "legacy/no_lane.py": [(1, 30)],
        "tools/cc_only.py": [(1, 30)],
    }

    actual = diff_uncovered(changed, missing, scored)
    base = _base_diff_uncovered(changed, missing, scored)
    oracle = _json_line_oracle(report_text, changed, inv_rows, lane_scopes, cc_only_scopes)

    assert actual == base == oracle
