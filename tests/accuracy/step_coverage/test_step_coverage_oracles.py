"""Per-step coverage: what `crapkit step-coverage` prints for the functions a step
changed, against coverage.py's own report, lizard, the CRAP formula and git's diff.

A repo measures with coverage.py itself: its lane and its [crapkit.step_coverage]
template run a driver script under `coverage run --branch` and write `coverage
json`. The step appends band_of (ccn 5), which the driver calls once, and idle
(ccn 2), which nothing calls, to pkg/calc.py, and adds pkg/fresh.py, which
nothing imports.

- Oracle: coverage.py's JSON for the same working tree, read with json. A
  function's cov is its region's branch arms taken over its arms, else its
  statements run over its statements (README.md, Coverage); lizard run here gives
  ccn and the span, ccn^2 x (1 - cov)^3 + ccn is computed here in exact
  arithmetic, and a -U0 `git diff` parsed here gives the changed lines. The
  changed lines no test ran are the changed lines of the span coverage.py lists
  missing, and no test loads a file coverage.py lists with no executed line.
- Differential: the same tree committed. `crapkit coverage` and `worklist --json`
  give each changed function the step's ccn, cov and CRAP, and `verify --json`
  lists the step's changed lines no test ran as its diff_uncovered lines.
- Metamorphic: a whitespace edit outside every function moves no row, a call
  that covers a function never raises a CRAP, and undoing the step empties the
  answer.

The command prints its answer as text, cov as a whole percent and CRAP to one
decimal, so every expected value is compared in that form.
"""
from __future__ import annotations

from fractions import Fraction
import json
from pathlib import Path
import re
import sys

import lizard
import pytest

import hang_guard
from accuracy.kit import drive, repos

PY = Path(sys.executable).as_posix()
COVERAGE = f'"{PY}" -m coverage'
ARTIFACT = ".crapkit/cov/py.json"
MEASURE = f"{COVERAGE} run --branch --source=pkg drive.py && {COVERAGE} json -q -o {ARTIFACT}"
# The reach check runs this test under `coverage run --rcfile`, which exports
# COVERAGE_RCFILE to every child. A lane that runs coverage.py itself would read
# that rc, write into the check's data and fail combining its statement data
# with this branch data, so the lane and the oracle clear it as well.
LANE_ENV = '{ COVERAGE_PROCESS_CONFIG = "", COV_CORE_DATAFILE = "", COVERAGE_RCFILE = "" }'
CONFIG = ("[crapkit]\ntarget = 6\nworklist_floor = 1\n\n"
          '[[scope]]\nname = "pkg"\npaths = ["pkg"]\nlanguages = ["python"]\n\n'
          f"[[lane]]\nname = \"py\"\ncommand = '{MEASURE}'\nartifact = \"{ARTIFACT}\"\n"
          f'parser = "coveragepy"\nscopes = ["pkg"]\nenv = {LANE_ENV}\n\n'
          f"[crapkit.step_coverage]\npkg = '{MEASURE}'\n")
BASE = {"crapkit.toml": CONFIG, ".gitignore": ".crapkit/\n.coverage\n__pycache__/\n",
        "pkg/__init__.py": "", "pkg/calc.py": "def double(x):\n    return x * 2\n",
        "drive.py": "import pkg.calc\n\npkg.calc.double(2)\n"}
BAND = ("\n\ndef band_of(score, curve):\n"
        "    if curve > 10:\n        curve = 10\n"
        "    if score + curve >= 90:\n        return 'top'\n"
        "    if score + curve >= 50:\n        return 'middle'\n"
        "    if score < 0:\n        return 'invalid'\n"
        "    return 'bottom'\n")
IDLE = "\n\ndef idle(x):\n    if x:\n        return 1\n    return 0\n"
FRESH = "def fresh(x):\n    if x:\n        return 1\n    return 2\n"
QUIET = {"COVERAGE_PROCESS_CONFIG": "", "COV_CORE_DATAFILE": "", "COVERAGE_RCFILE": ""}
ROW = re.compile(r"^  (?P<path>\S+):(?P<line>\d+)  (?P<function>.+?)  ccn (?P<ccn>\d+)  "
                 r"cov (?P<cov>\d+%)  crap (?P<crap>[\d.]+)  [\w-]+; (?P<said>.*)$")
HUNK = re.compile(r"^@@ -\S+ \+(\d+)(?:,(\d+))? @@")


def _append(top: Path, name: str, text: str) -> None:
    with open(top / name, "ab") as handle:
        handle.write(text.encode("utf-8"))


def _built(top: Path) -> drive.Driver:
    """The base committed and measured once, so verify has its baseline."""
    top.mkdir(parents=True)
    repos.git(top, "init", "-q", "-b", "main")
    for key, value in repos.CONFIG:
        repos.git(top, "config", key, value)
    for name, text in BASE.items():
        (top / name).parent.mkdir(parents=True, exist_ok=True)
        (top / name).write_bytes(text.encode("utf-8"))
    repos.git(top, "add", "-A")
    repos.git(top, "commit", "-q", "-m", "base", date=repos.EPOCH)
    driver = drive.Driver(top)
    assert driver.run("coverage").code == 0
    return driver


def _stepped(top: Path) -> drive.Driver:
    driver = _built(top)
    _append(top, "pkg/calc.py", BAND + IDLE)
    _append(top, "drive.py", "pkg.calc.band_of(95, 0)\n")
    (top / "pkg/fresh.py").write_bytes(FRESH.encode("utf-8"))
    return driver


def _name(function: str) -> str:
    return function.split("(")[0].strip()


def _unrun(said: str) -> tuple[int, ...]:
    listed = said.partition("changed lines no test ran: ")[2]
    return tuple(int(line) for line in listed.split(",")) if listed else ()


def _answer(driver: drive.Driver) -> dict[str, dict]:
    """The printed rows, by path:function."""
    result = driver.run("step-coverage")
    assert result.code == 0, result.stdout + result.stderr
    rows = [match.groupdict() for match in map(ROW.match, result.stdout.splitlines()) if match]
    return {f"{row['path']}:{_name(row['function'])}":
            {"line": int(row["line"]), "ccn": int(row["ccn"]), "cov": row["cov"], "crap": row["crap"],
             "unrun": _unrun(row["said"]), "loaded": "no test loads this file" not in row["said"]}
            for row in rows}


# --- the oracle ---------------------------------------------------------------------------

def _coverage_py(top: Path, out: Path) -> dict:
    """coverage.py's JSON report of the driver on the working tree, written to `out`."""
    env = drive.child_env({**QUIET, "COVERAGE_FILE": str(out / ".coverage")})
    for argv in (["run", "--branch", "--source=pkg", "drive.py"], ["json", "-q", "-o", str(out / "py.json")]):
        done = hang_guard.run([sys.executable, "-m", "coverage", *argv], cwd=top, env=env, text=True)
        assert done.returncode == 0, done.stdout + done.stderr
    files = json.loads((out / "py.json").read_text(encoding="utf-8"))["files"]
    # coverage.py keys a file by the OS's own spelling: pkg\calc.py on Windows.
    return {key.replace("\\", "/"): value for key, value in files.items()}


def _changed(top: Path) -> dict[str, set[int]]:
    """The working tree's added and changed lines against HEAD, from git's -U0 diff,
    and every line of a file git does not track yet."""
    changed: dict[str, set[int]] = {}
    path = None
    for line in repos.git(top, "diff", "-U0", "--no-color", "--no-ext-diff", "HEAD").splitlines():
        path = line[len("+++ b/"):] if line.startswith("+++ b/") else path
        hunk = HUNK.match(line)
        if hunk:
            start, count = int(hunk[1]), int(hunk[2] or 1)
            changed.setdefault(path, set()).update(range(start, start + count))
    for new in repos.git(top, "ls-files", "--others", "--exclude-standard").splitlines():
        lines = (top / new).read_text(encoding="utf-8").count("\n")
        changed.setdefault(new, set()).update(range(1, lines + 1))
    return changed


def _ratio(summary: dict) -> Fraction:
    """README.md's coverage term: branch arms, else statements."""
    if summary["num_branches"]:
        return Fraction(summary["covered_branches"], summary["num_branches"])
    return Fraction(summary["covered_lines"], summary["num_statements"])


def _expected_row(start: int, ccn: int, span: set[int], changed: set[int], report: dict, name: str) -> dict:
    cov = _ratio(report["functions"][name]["summary"])
    crap = ccn ** 2 * (1 - cov) ** 3 + ccn
    return {"line": start, "ccn": ccn, "cov": f"{float(cov):.0%}", "crap": f"{float(crap):.1f}",
            "unrun": tuple(sorted(span & changed & set(report["missing_lines"]))),
            "loaded": bool(report["executed_lines"])}


def _expected(top: Path, reports: dict, changed: dict[str, set[int]]) -> dict[str, dict]:
    """One row per function lizard finds in a changed scope file that a changed line touches."""
    rows = {}
    for path in sorted(name for name in changed if name.startswith("pkg/")):
        found = lizard.analyze_file.analyze_source_code(path, (top / path).read_text(encoding="utf-8"))
        for function in found.function_list:
            span = set(range(function.start_line, function.end_line + 1))
            if span & changed[path]:
                rows[f"{path}:{function.name}"] = _expected_row(
                    function.start_line, function.cyclomatic_complexity, span, changed[path],
                    reports[path], function.name)
    return rows


@pytest.fixture(scope="module")
def stepped(tmp_path_factory):
    """(repo, driver, the printed answer, coverage.py's report, the changed lines)."""
    top = tmp_path_factory.mktemp("step") / "repo"
    driver = _stepped(top)
    answer = _answer(driver)
    return top, driver, answer, _coverage_py(top, tmp_path_factory.mktemp("report")), _changed(top)


def _both(stepped, *fields: str) -> tuple[dict, dict]:
    """(printed, expected) for these fields of every row, the same three functions on both sides."""
    top, _, answer, reports, changed = stepped
    expected = _expected(top, reports, changed)
    assert sorted(answer) == sorted(expected) == [
        "pkg/calc.py:band_of", "pkg/calc.py:idle", "pkg/fresh.py:fresh"]
    pick = lambda rows: {key: tuple(row[field] for field in fields) for key, row in rows.items()}  # noqa: E731
    return pick(answer), pick(expected)


@pytest.mark.process
def test_cov_is_coverage_py_s_ratio_for_the_function(stepped):
    printed, expected = _both(stepped, "cov")

    assert printed == expected


@pytest.mark.process
def test_crap_is_the_formula_over_lizard_s_ccn_and_that_cov(stepped):
    printed, expected = _both(stepped, "line", "ccn", "crap")

    assert printed == expected


@pytest.mark.process
def test_the_unrun_changed_lines_are_the_diff_s_lines_coverage_py_lists_missing(stepped):
    printed, expected = _both(stepped, "unrun")

    assert printed == expected


@pytest.mark.process
def test_no_test_loads_a_file_coverage_py_lists_with_no_executed_line(stepped):
    printed, expected = _both(stepped, "loaded")

    assert printed == expected == {"pkg/calc.py:band_of": (True,), "pkg/calc.py:idle": (True,),
                                   "pkg/fresh.py:fresh": (False,)}


@pytest.mark.process
def test_the_hand_values_of_the_step(stepped):
    """Worked by hand: band_of(95, 0) takes 2 of band_of's 8 arms, so cov 25% and
    CRAP 25 x 0.75^3 + 5 = 15.546875; idle runs nothing in a loaded file, CRAP 2^2 + 2."""
    _, _, answer, _, _ = stepped

    assert {key: (row["cov"], row["crap"], row["loaded"]) for key, row in answer.items()} == {
        "pkg/calc.py:band_of": ("25%", "15.5", True), "pkg/calc.py:idle": ("0%", "6.0", True),
        "pkg/fresh.py:fresh": ("0%", "6.0", False)}


# --- the differential ---------------------------------------------------------------------

def _diff_uncovered(payload: dict) -> dict[str, tuple[int, ...]]:
    found: dict[str, set[int]] = {}
    for item in payload["findings"]:
        if item["kind"] == "diff_uncovered":
            found.setdefault(item["path"], set()).add(item["line"])
    return {path: tuple(sorted(lines)) for path, lines in found.items()}


@pytest.mark.process
def test_the_committed_step_scores_the_same_in_coverage_worklist_and_verify(stepped):
    top, driver, answer, _, _ = stepped
    repos.git(top, "add", "-A")
    repos.git(top, "commit", "-q", "-m", "the step", date=repos.EPOCH + 60)

    verified = driver.json("verify")
    assert driver.run("coverage").code == 0
    listed = {f"{row['path']}:{_name(row['function'])}": row for row in driver.json("worklist")["active"]}

    assert {key: (listed[key]["ccn"], f"{listed[key]['cov']:.0%}", f"{listed[key]['crap']:.1f}")
            for key in answer} == {key: (row["ccn"], row["cov"], row["crap"]) for key, row in answer.items()}
    unrun: dict[str, set[int]] = {}
    for key, row in answer.items():
        unrun.setdefault(key.split(":")[0], set()).update(row["unrun"])
    assert _diff_uncovered(verified) == {path: tuple(sorted(lines)) for path, lines in unrun.items() if lines}


# --- the metamorphic relations ------------------------------------------------------------

@pytest.mark.process
def test_a_whitespace_edit_outside_every_function_moves_no_row(tmp_path):
    driver = _stepped(tmp_path / "repo")
    before = _answer(driver)
    _append(driver.root, "pkg/calc.py", "\n\n")
    _append(driver.root, "pkg/__init__.py", "\n")

    assert _answer(driver) == before


@pytest.mark.process
def test_a_covering_call_never_raises_a_crap(tmp_path):
    driver = _stepped(tmp_path / "repo")
    before = _answer(driver)
    _append(driver.root, "drive.py", "pkg.calc.idle(1)\n")

    after = _answer(driver)

    assert sorted(after) == sorted(before)
    assert [key for key in before if float(after[key]["crap"]) > float(before[key]["crap"])] == []
    assert float(after["pkg/calc.py:idle"]["crap"]) < float(before["pkg/calc.py:idle"]["crap"])


@pytest.mark.process
def test_undoing_the_step_empties_the_answer(tmp_path):
    driver = _stepped(tmp_path / "repo")
    assert _answer(driver)
    repos.git(driver.root, "checkout", "--", ".")
    (driver.root / "pkg/fresh.py").unlink()

    result = driver.run("step-coverage")

    assert (result.code, result.stdout.strip()) == (0, "step-coverage: nothing changed since HEAD")


@pytest.mark.process
def test_the_seed_step_golden_matches_this_packets_expected_values(stepped):
    """The seed-step golden carries the same ccn, cov, crap and loaded values as
    this packet's oracle checks, with no new calculation."""
    from accuracy.kit import goldens

    golden_path = goldens.SEED_GOLDENS / "step-coverage.json"
    assert golden_path.is_file(), f"missing {golden_path}"
    payload = json.loads(golden_path.read_text(encoding="utf-8"))
    top, _, _, reports, changed = stepped
    expected = _expected(top, reports, changed)

    got = {
        _name(row["function"]): (row["ccn"], f"{row['cov']:.0%}", f"{row['crap']:.1f}", row["loaded"])
        for row in payload["functions"]
    }
    want = {
        key.split(":")[1]: (row["ccn"], row["cov"], row["crap"], row["loaded"])
        for key, row in expected.items()
    }
    assert got == want
