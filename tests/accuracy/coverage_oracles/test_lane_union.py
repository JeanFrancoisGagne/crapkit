"""Lane union oracle: two coverage.py lanes vs `coverage combine`.

Check 1 (outside oracle): two pytest runs of a fixture repo with `--cov-branch`,
each running half its tests, are combined with `coverage combine` and reported
with `coverage json`. For every function, crapkit's two-lane statement coverage
equals the combined report's (`covered_lines / num_statements`) and its branch
coverage equals the combined report's (`covered_branches / num_branches`).

Check 2 (hand count): the ticket's ccn-8 probe (4 `if` statements, 3 with `and`)
has 10 statements and 8 branch arcs; lane A runs 4 of 8 arcs and 10 of 10
statements, lane B runs the other 4 of 8 arcs and 6 of 10 statements, and both
together run 8 of 8 arcs (cov 1.0, CRAP 8.0).

Check 3 (metamorphic): splitting one lane's tests into two lanes over disjoint
test sets leaves every function's coverage unchanged, and swapping the lanes'
order changes no byte of `scored.tsv`.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from accuracy.coverage_oracles import mini_repo
from accuracy.kit import surfaces

FIXTURE_MODULE = """\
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


def straight(x):
    total = x + 1
    if total == -999:
        return 0
    return total


def branchless(flag):
    a = 1
    b = 2
    try:
        if flag:
            raise ValueError("left")
        res = a + b
    except ValueError:
        res = a - b
    return res


def plain_steps(v):
    first = v + 1
    second = first * 2
    return second


def multiline_return(flag):
    if flag:
        return 1
    return (
        2
    )


def branchless_multiline(flag):
    a = 1
    try:
        x = 1 / flag
    except ZeroDivisionError:
        return (
            0
        )
    return (
        x
    )


def outer_multiline(flag):
    if flag:
        x = 1
    else:
        x = 2

    def inner_multiline(y):
        if y:
            return 10
        return (
            20
        )

    return (
        x + inner_multiline(flag)
    )
"""

# Hand count for `probe` (lines 1-11):
# Statements (10): lines 2, 3, 4, 5, 6, 7, 8, 9, 10, 11.
# Branch arcs (8): [3,4], [3,5], [5,6], [5,7], [7,8], [7,9], [9,10], [9,11].
# Lane A (all True): 10/10 statements, 4/8 arcs ([3,4], [5,6], [7,8], [9,10]).
# Lane B (all False): 6/10 statements, 4/8 arcs ([3,5], [5,7], [7,9], [9,11]).
# Union: 10/10 statements (1.0), 8/8 arcs (1.0), ccn 8 -> CRAP 8.0.
PROBE_HAND_STATEMENTS = 10
PROBE_HAND_ARCS = 8
PROBE_HAND_CCN = 8
PROBE_HAND_CRAP = 8.0

TESTS_A = """\
from pkg.mod import (
    branchless,
    branchless_multiline,
    multiline_return,
    outer_multiline,
    plain_steps,
    probe,
    straight,
)

def test_probe_true():
    assert probe(True, True, True, True, True, True, True) == 15

def test_straight_normal():
    assert straight(5) == 6

def test_branchless_true():
    assert branchless(True) == -1

def test_plain_steps():
    assert plain_steps(3) == 8

def test_multiline_true():
    assert multiline_return(True) == 1
    assert branchless_multiline(1) == 1.0
    assert outer_multiline(True) == 11
"""

TESTS_B = """\
from pkg.mod import (
    branchless,
    branchless_multiline,
    multiline_return,
    outer_multiline,
    probe,
    straight,
)

def test_probe_false():
    assert probe(False, False, False, False, False, False, False) == 0

def test_straight_sentinel():
    assert straight(-1000) == 0

def test_branchless_false():
    assert branchless(False) == 3

def test_multiline_false():
    assert multiline_return(False) == 2
    assert branchless_multiline(0) == 0
    assert outer_multiline(False) == 22
"""


def _run_pytest_cov(root: Path, test_path: str, data_file: str, json_out: Path) -> None:
    env = {**os.environ, "COVERAGE_FILE": data_file}
    subprocess.run(
        [sys.executable, "-m", "pytest", test_path, "--cov=pkg", "--cov-branch",
         f"--cov-report=json:{json_out}", "-q"],
        cwd=root, env=env, check=True, capture_output=True, text=True,
    )


def _run_combine(root: Path, data_files: list[str], json_out: Path) -> dict:
    env = {k: v for k, v in os.environ.items() if k != "COVERAGE_FILE"}
    subprocess.run(
        [sys.executable, "-m", "coverage", "combine", "--keep", *data_files],
        cwd=root, env=env, check=True, capture_output=True, text=True,
    )
    subprocess.run(
        [sys.executable, "-m", "coverage", "json", "-o", str(json_out)],
        cwd=root, env=env, check=True, capture_output=True, text=True,
    )
    return json.loads(json_out.read_text(encoding="utf-8"))


def _score_repo(top: Path, module_text: str, artifacts: dict[str, bytes]) -> tuple[bytes, dict]:
    lanes = [mini_repo.lane(name, "coveragepy", ["pkg"]) for name in artifacts]
    scopes = [mini_repo.scope("pkg", ["pkg"], ["python"])]
    tree = {
        "crapkit.toml": mini_repo.config(scopes, lanes, target=10),
        "pkg/__init__.py": "",
        "pkg/mod.py": module_text,
        **{f"recorded/{name}.json": raw for name, raw in artifacts.items()},
    }
    driver = mini_repo.build(top, tree)
    result = driver.run("coverage", "--export", "scored.tsv")
    assert result.code == 0, result.stderr
    raw_tsv = (driver.root / "scored.tsv").read_bytes()
    rows = surfaces.read_tsv(raw_tsv.decode("utf-8"))[1]
    by_name = {row["long_name"].split("(")[0].strip(): row for row in rows
               if row["path"] == "pkg/mod.py"}
    return raw_tsv, by_name


def _fixture_runs(work: Path) -> dict:
    (work / "pkg").mkdir(parents=True)
    (work / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (work / "pkg" / "mod.py").write_text(FIXTURE_MODULE, encoding="utf-8")
    (work / "tests_a").mkdir()
    (work / "tests_b").mkdir()
    (work / "tests_a" / "test_a.py").write_text(TESTS_A, encoding="utf-8")
    (work / "tests_b" / "test_b.py").write_text(TESTS_B, encoding="utf-8")

    a_json = work / "a.json"
    b_json = work / "b.json"
    both_json = work / "both.json"
    combined_json = work / "combined.json"

    _run_pytest_cov(work, "tests_a", ".coverage.a", a_json)
    _run_pytest_cov(work, "tests_b", ".coverage.b", b_json)
    _run_pytest_cov(work, ".", ".coverage.both", both_json)
    combined = _run_combine(work, [".coverage.a", ".coverage.b"], combined_json)

    # Also build statement-only copies (meta.branch_coverage=False, branch counts
    # stripped) to verify two-lane statement coverage matches combined covered_lines.
    def _strip_branches(raw: bytes) -> bytes:
        doc = json.loads(raw.decode("utf-8"))
        doc["meta"]["branch_coverage"] = False
        for file_data in doc["files"].values():
            file_data.pop("executed_branches", None)
            file_data.pop("missing_branches", None)
            file_data.get("summary", {}).pop("num_branches", None)
            file_data.get("summary", {}).pop("covered_branches", None)
            for fn in file_data.get("functions", {}).values():
                fn.pop("executed_branches", None)
                fn.pop("missing_branches", None)
                fn.get("summary", {}).pop("num_branches", None)
                fn.get("summary", {}).pop("covered_branches", None)
        return json.dumps(doc).encode("utf-8")

    return {
        "a": a_json.read_bytes(),
        "b": b_json.read_bytes(),
        "both": both_json.read_bytes(),
        "a_stmt": _strip_branches(a_json.read_bytes()),
        "b_stmt": _strip_branches(b_json.read_bytes()),
        "combined": combined,
    }


@pytest.mark.process
def test_two_lanes_match_coverage_combine_hand_count_and_metamorphics(tmp_path):
    """Checks 1, 2 and 3 over real pytest --cov --cov-branch + coverage combine."""
    runs = _fixture_runs(tmp_path / "work")
    combined_fns = next(
        file_data["functions"]
        for key, file_data in runs["combined"]["files"].items()
        if Path(key).as_posix() == "pkg/mod.py"
    )

    # Check 1: branch and statement coverage equal `coverage combine` for every function.
    tsv_ab, scored_ab = _score_repo(tmp_path / "ab", FIXTURE_MODULE,
                                    {"a": runs["a"], "b": runs["b"]})
    _, scored_stmt = _score_repo(tmp_path / "ab-stmt", FIXTURE_MODULE,
                                 {"a": runs["a_stmt"], "b": runs["b_stmt"]})

    for name, fn_data in combined_fns.items():
        if not name:
            continue
        summary = fn_data["summary"]
        expected_stmt = summary["covered_lines"] / summary["num_statements"]
        assert float(scored_stmt[name]["cov"]) == pytest.approx(expected_stmt), name
        if summary["num_branches"] > 0:
            expected_branch = summary["covered_branches"] / summary["num_branches"]
            assert float(scored_ab[name]["cov"]) == pytest.approx(expected_branch), name
        else:
            assert float(scored_ab[name]["cov"]) == pytest.approx(expected_stmt), name

    # Check 2: hand count on `probe` (10 statements, 8 arcs, ccn 8 -> CRAP 8.0).
    probe_summary = combined_fns["probe"]["summary"]
    assert probe_summary["num_statements"] == PROBE_HAND_STATEMENTS
    assert probe_summary["num_branches"] == PROBE_HAND_ARCS
    assert probe_summary["covered_branches"] == PROBE_HAND_ARCS
    assert int(scored_ab["probe"]["ccn"]) == PROBE_HAND_CCN
    assert float(scored_ab["probe"]["cov"]) == 1.0
    assert float(scored_ab["probe"]["crap"]) == PROBE_HAND_CRAP

    # Check 3: metamorphic — splitting one lane into two disjoint lanes preserves
    # every function's coverage, and swapping lane order changes no byte of scored.tsv.
    _, scored_one = _score_repo(tmp_path / "one", FIXTURE_MODULE, {"both": runs["both"]})
    tsv_ba, _ = _score_repo(tmp_path / "ba", FIXTURE_MODULE,
                            {"b": runs["b"], "a": runs["a"]})

    assert {k: r["cov"] for k, r in scored_ab.items()} == {
        k: r["cov"] for k, r in scored_one.items()}
    assert tsv_ab == tsv_ba
