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
def test_cov_is_coverage_py_s_ratio_for_the_function(stepped, istanbul_stepped):
    printed, expected = _both(stepped, "cov")
    assert printed == expected
    js_printed, js_expected = _istanbul_both(istanbul_stepped, "cov")
    assert js_printed == js_expected


@pytest.mark.process
def test_crap_is_the_formula_over_lizard_s_ccn_and_that_cov(stepped, istanbul_stepped):
    printed, expected = _both(stepped, "line", "ccn", "crap")
    assert printed == expected
    js_printed, js_expected = _istanbul_both(istanbul_stepped, "line", "ccn", "crap")
    assert js_printed == js_expected


@pytest.mark.process
def test_the_unrun_changed_lines_are_the_diff_s_lines_coverage_py_lists_missing(stepped, istanbul_stepped):
    printed, expected = _both(stepped, "unrun")
    assert printed == expected
    js_printed, js_expected = _istanbul_both(istanbul_stepped, "unrun")
    assert js_printed == js_expected


@pytest.mark.process
def test_no_test_loads_a_file_coverage_py_lists_with_no_executed_line(stepped, istanbul_stepped):
    printed, expected = _both(stepped, "loaded")

    assert printed == expected == {"pkg/calc.py:band_of": (True,), "pkg/calc.py:idle": (True,),
                                   "pkg/fresh.py:fresh": (False,)}
    js_printed, js_expected = _istanbul_both(istanbul_stepped, "loaded")
    assert js_printed == js_expected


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


# --- istanbul oracles (vitest 5.0.2 and jest 30.5.2 recordings) ---------------------------

REPO_ROOT = Path(__file__).resolve().parents[3]
MINI_APP_TS = (REPO_ROOT / "tests" / "fixtures" / "mini_repo" / "src" / "app.ts").read_text(encoding="utf-8")
ISTANBUL_FIXTURES = REPO_ROOT / "tests" / "fixtures" / "step_coverage_istanbul"
REPLAY_SCRIPT = (ISTANBUL_FIXTURES / "replay.py").as_posix()
JS_ARTIFACT = "coverage/coverage-final.json"
JS_BAND = (
    "\nexport function bandOf(score: number, curve: number): string {\n"
    "  if (curve > 10) {\n"
    "    curve = 10;\n"
    "  }\n"
    "  if (score + curve >= 90) {\n"
    '    return "top";\n'
    "  }\n"
    "  if (score + curve >= 50) {\n"
    '    return "middle";\n'
    "  }\n"
    "  if (score < 0) {\n"
    '    return "invalid";\n'
    "  }\n"
    '  return "bottom";\n'
    "}\n"
)
JS_ZERO = (
    "export function idle(x: number): number {\n"
    "  if (x > 0) {\n"
    "    return 1;\n"
    "  }\n"
    "  return 0;\n"
    "}\n"
)
JS_UNLOADED = (
    "export function fresh(x: number): number {\n"
    "  if (x > 0) {\n"
    "    return 1;\n"
    "  }\n"
    "  return 2;\n"
    "}\n"
)
JS_RECORDINGS = {
    "vitest": ("vitest-5.0.2-untested.json", "vitest-5.0.2-tested.json"),
    "jest": ("jest-30.5.2-untested.json", "jest-30.5.2-tested.json"),
}


def _js_template(recording: str) -> str:
    rec = (ISTANBUL_FIXTURES / recording).as_posix()
    return f'"{PY}" "{REPLAY_SCRIPT}" "{rec}" "{JS_ARTIFACT}"'


def _js_config(recording: str) -> str:
    cmd = _js_template(recording)
    return (
        "[crapkit]\ntarget = 6\nworklist_floor = 1\n\n"
        '[[scope]]\nname = "src"\npaths = ["src"]\nlanguages = ["typescript"]\n\n'
        f'[[lane]]\nname = "js"\ncommand = \'{cmd}\'\nartifact = "{JS_ARTIFACT}"\n'
        'parser = "istanbul"\nscopes = ["src"]\n\n'
        f"[crapkit.step_coverage]\nsrc = '{cmd}'\n"
    )


def _js_stepped(top: Path, recording: str) -> drive.Driver:
    top.mkdir(parents=True)
    repos.git(top, "init", "-q", "-b", "main")
    for key, value in repos.CONFIG:
        repos.git(top, "config", key, value)
    base_files = {
        "crapkit.toml": _js_config(recording),
        "package.json": '{"name": "oracle-js", "private": true}\n',
        ".gitignore": ".crapkit/\ncoverage/\nnode_modules/\n",
        "src/app.ts": MINI_APP_TS,
    }
    for name, text in base_files.items():
        (top / name).parent.mkdir(parents=True, exist_ok=True)
        (top / name).write_bytes(text.encode("utf-8"))
    repos.git(top, "add", "-A")
    repos.git(top, "commit", "-q", "-m", "base", date=repos.EPOCH)
    sentinel = top / "node_modules" / "pkg" / "sentinel.txt"
    sentinel.parent.mkdir(parents=True)
    sentinel.write_text("alive\n", encoding="utf-8")
    _append(top, "src/app.ts", JS_BAND)
    (top / "src/zero.ts").write_bytes(JS_ZERO.encode("utf-8"))
    (top / "src/unloaded.ts").write_bytes(JS_UNLOADED.encode("utf-8"))
    return drive.Driver(top)


def _pos(where: dict, line: int, default_col: int) -> tuple[int, int]:
    col = where.get("column")
    return line, col if type(col) is int else default_col


def _innermost_owner(spans: list[dict], point: tuple[int, int], start_key: str) -> dict | None:
    holders = [s for s in spans if s[start_key] <= point <= s["end"]]
    if not holders:
        return None
    return min(holders, key=lambda s: (s["end"][0] - s[start_key][0], s["end"][1] - s[start_key][1]))


def _istanbul_file_oracle(entry: dict) -> tuple[dict[int, Fraction], set[int]]:
    """Compute per-function coverage by coverage_istanbul's documented rule
    (branch hits in span, else statement hits in body, else invocation) and
    the file's dead statement start lines, reading raw JSON directly."""
    spans = []
    for fid, fn in entry.get("fnMap", {}).items():
        d_start = fn["decl"]["start"]
        l_start = fn.get("loc", {}).get("start", d_start)
        l_end = fn["loc"]["end"]
        sig = _pos(d_start, d_start["line"], 0)
        body = _pos(l_start, l_start["line"], 0)
        end = _pos(l_end, l_end["line"], sys.maxsize)
        spans.append({
            "line": sig[0], "sig": sig, "body": body, "end": end,
            "invoked": entry["f"][fid] > 0, "b_tot": 0, "b_cov": 0, "s_tot": 0, "s_cov": 0,
        })
    for bid, br in entry.get("branchMap", {}).items():
        loc_start = br.get("loc", {}).get("start") or {}
        line = loc_start.get("line", br.get("line"))
        owner = _innermost_owner(spans, _pos(loc_start, line, 0), "sig")
        if owner is not None:
            hits = entry["b"][bid]
            owner["b_tot"] += len(hits)
            owner["b_cov"] += sum(1 for h in hits if h > 0)
    for sid, st in entry.get("statementMap", {}).items():
        start = st["start"]
        owner = _innermost_owner(spans, _pos(start, start["line"], 0), "body")
        if owner is not None:
            owner["s_tot"] += 1
            owner["s_cov"] += 1 if entry["s"][sid] > 0 else 0

    by_line: dict[int, Fraction] = {}
    for s in spans:
        if s["b_tot"]:
            cov = Fraction(s["b_cov"], s["b_tot"])
        elif s["s_tot"]:
            cov = Fraction(s["s_cov"], s["s_tot"])
        else:
            cov = Fraction(1, 1) if s["invoked"] else Fraction(0, 1)
        by_line[s["line"]] = cov
    dead = {st["start"]["line"] for sid, st in entry.get("statementMap", {}).items() if entry["s"][sid] == 0}
    return by_line, dead


def _brace_end(lines: list[str], start_line: int, fallback: int) -> int:
    """Line of the closing brace matching the opening `{` of a TS/JS function."""
    depth = 0
    for lineno in range(start_line, len(lines) + 1):
        for ch in lines[lineno - 1]:
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return lineno
    return fallback


def _istanbul_expected(top: Path, recording: str, changed: dict[str, set[int]]) -> dict[str, dict]:
    raw = json.loads((ISTANBUL_FIXTURES / recording).read_text(encoding="utf-8"))
    rows = {}
    for path in sorted(name for name in changed if name.startswith("src/")):
        source = (top / path).read_text(encoding="utf-8")
        lines = source.splitlines()
        found = lizard.analyze_file.analyze_source_code(path, source)
        entry = raw.get(path)
        cov_by_line, dead = _istanbul_file_oracle(entry) if entry is not None else ({}, set())
        for fn in found.function_list:
            end_line = _brace_end(lines, fn.start_line, fn.end_line)
            span = set(range(fn.start_line, end_line + 1))
            if span & changed[path]:
                cov = cov_by_line.get(fn.start_line, Fraction(0, 1))
                ccn = fn.cyclomatic_complexity
                crap = ccn ** 2 * (1 - cov) ** 3 + ccn
                rows[f"{path}:{fn.name}"] = {
                    "line": fn.start_line, "ccn": ccn, "cov": f"{float(cov):.0%}",
                    "crap": f"{float(crap):.1f}",
                    "unrun": tuple(sorted(span & changed[path] & dead)),
                    "loaded": entry is not None,
                }
    return rows


@pytest.fixture(scope="module")
def istanbul_stepped(tmp_path_factory):
    """Per-runner (repo, driver, printed answer, recording name, changed lines) for tested recordings."""
    out = {}
    for runner, (_, tested_rec) in JS_RECORDINGS.items():
        top = tmp_path_factory.mktemp(f"step-{runner}") / "repo"
        driver = _js_stepped(top, tested_rec)
        out[runner] = (top, driver, _answer(driver), tested_rec, _changed(top))
    return out


def _istanbul_both(istanbul_stepped, *fields: str) -> tuple[dict, dict]:
    printed_all, expected_all = {}, {}
    for runner, (top, _, answer, recording, changed) in istanbul_stepped.items():
        expected = _istanbul_expected(top, recording, changed)
        assert sorted(answer) == sorted(expected) == [
            "src/app.ts:bandOf", "src/unloaded.ts:fresh", "src/zero.ts:idle"
        ]
        for key in expected:
            printed_all[(runner, key)] = tuple(answer[key][f] for f in fields)
            expected_all[(runner, key)] = tuple(expected[key][f] for f in fields)
    return printed_all, expected_all


@pytest.mark.process
def test_istanbul_cov_matches_the_recorded_artifact_rule(istanbul_stepped):
    printed, expected = _istanbul_both(istanbul_stepped, "cov")

    assert printed == expected


@pytest.mark.process
def test_istanbul_crap_matches_the_formula_over_lizard_ccn_and_artifact_cov(istanbul_stepped):
    printed, expected = _istanbul_both(istanbul_stepped, "line", "ccn", "crap")

    assert printed == expected


@pytest.mark.process
def test_istanbul_unrun_changed_lines_are_diff_lines_with_zero_statement_count(istanbul_stepped):
    printed, expected = _istanbul_both(istanbul_stepped, "unrun")

    assert printed == expected


@pytest.mark.process
def test_istanbul_omitted_file_prints_no_test_loads_this_file(istanbul_stepped):
    printed, expected = _istanbul_both(istanbul_stepped, "loaded")

    assert printed == expected
    for runner in JS_RECORDINGS:
        assert printed[(runner, "src/app.ts:bandOf")] == (True,)
        assert printed[(runner, "src/zero.ts:idle")] == (True,)
        assert printed[(runner, "src/unloaded.ts:fresh")] == (False,)


@pytest.mark.process
def test_istanbul_committed_step_matches_coverage_and_worklist(istanbul_stepped):
    for _, (top, driver, answer, _, _) in istanbul_stepped.items():
        repos.git(top, "add", "-A")
        repos.git(top, "commit", "-q", "-m", "the js step", date=repos.EPOCH + 60)
        assert driver.run("coverage").code == 0
        listed = {
            f"{row['path']}:{_name(row['function'])}": row
            for row in driver.json("worklist")["active"]
        }
        assert {
            key: (listed[key]["ccn"], f"{listed[key]['cov']:.0%}", f"{listed[key]['crap']:.1f}")
            for key in answer
        } == {key: (row["ccn"], row["cov"], row["crap"]) for key, row in answer.items()}


@pytest.mark.process
def test_istanbul_covering_recording_never_raises_crap(tmp_path):
    for runner, (untested_rec, tested_rec) in JS_RECORDINGS.items():
        driver = _js_stepped(tmp_path / runner / "repo", untested_rec)
        before = _answer(driver)
        (driver.root / "crapkit.toml").write_text(_js_config(tested_rec), encoding="utf-8")
        after = _answer(driver)

        assert sorted(after) == sorted(before)
        assert [k for k in before if float(after[k]["crap"]) > float(before[k]["crap"])] == []
        assert float(after["src/app.ts:bandOf"]["crap"]) < float(before["src/app.ts:bandOf"]["crap"])


@pytest.mark.process
def test_istanbul_whitespace_edit_outside_functions_leaves_every_row_unchanged(tmp_path):
    driver = _js_stepped(tmp_path / "repo", JS_RECORDINGS["vitest"][1])
    before = _answer(driver)
    _append(driver.root, "src/app.ts", "\n\n")
    _append(driver.root, "src/zero.ts", "\n")

    assert _answer(driver) == before
