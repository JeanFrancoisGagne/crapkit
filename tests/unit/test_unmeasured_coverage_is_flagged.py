"""A coverage number nobody measured is flagged `unmeasured` where an agent reads it.

A row whose scope no lane covers (`no-lane`) or whose scope asks for no coverage
(`cc-only`) scores at cov 0.0, and `brief` and `next-item` multiplied that
stand-in into `est_uncovered_paths`: every decision path untested, for code no
artifact could speak about. `rescore` and the MCP `check_gate` tool gave a
function added or renamed since the run cov 0% and `untested`, the same words a
function a test suite never reached gets.

Each of those rows now carries `unmeasured: true`, and the text says `not
measured`. `cov`, `crap`, `flag`, `remedy` and `est_uncovered_paths` keep the
values and meanings this schema has always given them; a function the run judged
`untested` was measured at 0.0 and reads `unmeasured: false`.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from cli_inproc_repo import add_knotty, commit_all, repo, seed_artifacts, template_repo  # noqa: F401
from hand_scored_repo import run

from crapkit import mcp_server

KNOT = ("def knot(a, b, c, d, e, f, g):\n"
        + "".join(f"    if {v}:\n        return {i}\n" for i, v in enumerate("abcdefg"))
        + "    return 0\n")
SRC = '[[scope]]\nname = "src"\npaths = ["src"]\nlanguages = ["python"]\n'
LIB = '[[scope]]\nname = "lib"\npaths = ["lib"]\nlanguages = ["python"]\n'


def lane(name: str, scope: str) -> str:
    return (f'[[lane]]\nname = "{name}"\ncommand = "python -c pass"\nartifact = "cov.json"\n'
            f'parser = "istanbul"\nscopes = ["{scope}"]\n')


# what an artifact says about src/a.py's knot: nothing, one of 15 statements, or no lane at all
CONFIGS = {
    "cc-only": (SRC + "coverage_optional = true\n", {}),
    "no-lane": (SRC + "\n" + LIB + "\n" + lane("lib", "lib"), {"lib/b.py": ("cold", 1, 4)}),
    "untested": (SRC + "\n" + lane("py", "src"), {"src/other.py": ("cold", 1, 4)}),
    "measured": (SRC + "\n" + lane("py", "src"), {"src/a.py": ("knot", 1, 16)}),
}


def istanbul(root: Path, functions: dict) -> None:
    """cov.json keyed by absolute path, one function per file, its first
    statement run and the rest not."""
    data = {}
    for rel, (name, start, end) in functions.items():
        key = str(root / rel)
        lines = range(start + 1, end + 1)
        data[key] = {"path": key, "branchMap": {}, "b": {}, "f": {"0": 1},
                     "fnMap": {"0": {"name": name, "decl": {"start": {"line": start}},
                                     "loc": {"start": {"line": start}, "end": {"line": end}}}},
                     "statementMap": {str(i): {"start": {"line": n}, "end": {"line": n}}
                                      for i, n in enumerate(lines)},
                     "s": {str(i): int(i == 0) for i, _ in enumerate(lines)}}
    (root / "cov.json").write_text(json.dumps(data), encoding="utf-8")


def git(root: Path, *args: str, env: dict[str, str] | None = None) -> None:
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "-c", "commit.gpgsign=false",
                    *args], cwd=root, check=True, capture_output=True, env=env)


@pytest.fixture(params=sorted(CONFIGS))
def measured_as(request, tmp_path, capsys) -> tuple[str, Path]:
    """A scored run in which src/a.py's knot (ccn 8) is `request.param`."""
    scopes, functions = CONFIGS[request.param]
    root = tmp_path / request.param
    for rel, text in {"src/a.py": KNOT, "src/other.py": "def cold(n):\n    if n:\n        return 1\n    return 0\n",
                      "lib/b.py": "def cold(n):\n    if n:\n        return 1\n    return 0\n",
                      ".gitignore": ".crapkit/\ncov.json\n",
                      "crapkit.toml": "[crapkit]\ntarget = 6\n\n" + scopes}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8", newline="\n")
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "init")
    istanbul(root, functions)
    code, out, err = run(root, capsys, "coverage", "--reuse-artifacts")
    assert code == 0, out + err
    return request.param, root


def test_brief_flags_a_cov_nobody_measured_and_publishes_null(measured_as, capsys):
    flag, root = measured_as

    code, out, err = run(root, capsys, "brief", "src/a.py", "knot", "--json")

    packet = json.loads(out)
    assert code == 0, err
    assert packet["scored"]["flag"] == flag
    assert packet["unmeasured"] is (flag in ("no-lane", "cc-only"))
    assert packet["est_splits"] == 2
    if packet["unmeasured"]:
        assert (packet["scored"]["cov"], packet["est_uncovered_paths"]) == (None, None)
    else:
        assert packet["scored"]["cov"] is not None
        assert isinstance(packet["est_uncovered_paths"], int)


def test_brief_text_says_not_measured_where_it_printed_0_percent(measured_as, capsys):
    flag, root = measured_as

    code, out, _ = run(root, capsys, "brief", "src/a.py", "knot")

    second = out.splitlines()[1]
    assert code == 0
    if flag in ("no-lane", "cc-only"):
        assert "cov not measured" in second and "0%" not in second
    else:
        assert "cov not measured" not in second and "%" in second


def test_next_item_flags_the_item_it_hands_out(measured_as, capsys):
    """A no-lane row never reaches next-item: it counts under skipped_no_lane,
    so that variation checks the count instead of an item."""
    flag, root = measured_as

    code, out, _ = run(root, capsys, "next-item")

    payload = json.loads(out)
    assert code == 0
    if flag == "no-lane":
        assert payload["empty"] is True and payload["skipped_no_lane"] == 1
        return
    item = payload["item"]
    assert (item["path"], item["flag"]) == ("src/a.py", flag)
    assert item["unmeasured"] is (flag == "cc-only")
    assert item["est_splits"] == 2
    if flag == "cc-only":
        assert (item["cov"], item["est_uncovered_paths"]) == (None, None)
    else:
        assert item["cov"] is not None and isinstance(item["est_uncovered_paths"], int)


# --- rescore and check_gate: a function the run never saw ----------------------

FRESH = """
export function fresh(a: number, b: number): number {
  if (a > 1) { return 1; }
  if (b > 1) { return 2; }
  return 3;
}
"""
QUIET = """
export function quiet(a: number, b: number): number {
  if (a > b) { return a; }
  return b;
}
"""


@pytest.fixture()
def rescored(repo, capsys) -> Path:  # noqa: F811 (the imported fixture)
    """The template measured, plus src/quiet.ts, which the run scored untested:
    its lane covers src and its artifact never mentions the file."""
    (repo / "src" / "quiet.ts").write_text(QUIET, encoding="utf-8", newline="\n")
    commit_all(repo, "quiet")
    seed_artifacts(repo)
    code, out, err = run(repo, capsys, "coverage", "--reuse-artifacts")
    assert code == 0, out + err
    return repo


def edit(root: Path, change: str) -> tuple[str, str]:
    """Change src/app.ts after the run: the file to rescore, and the function
    in it to look at."""
    path = root / "src" / "app.ts"
    text = path.read_text(encoding="utf-8")
    if change == "new":
        path.write_text(text + FRESH, encoding="utf-8", newline="\n")
        return "src/app.ts", "fresh"
    if change == "renamed":
        path.write_text(text.replace("function plain(", "function plain2("), encoding="utf-8",
                        newline="\n")
        return "src/app.ts", "plain2"
    return {"control": ("src/app.ts", "dispatch"),
            "judged-untested": ("src/quiet.ts", "quiet")}[change]


def rows_by_name(payload: dict) -> dict:
    return {r["function"].split("(")[0].strip(): r for r in payload["functions"]}


@pytest.mark.parametrize("change, unmeasured, cov, flag, remedy", [
    ("control", False, 1.0, "measured", "ok"),
    ("judged-untested", False, 0.0, "untested", "ok"),
    ("new", True, None, "untested", "run-coverage"),
    ("renamed", True, None, "untested", "ok"),
])
@pytest.mark.parametrize("argv", [("rescore",), ("rescore", "--gate")])
def test_rescore_flags_a_function_the_run_never_measured(rescored, capsys, argv, change,
                                                         unmeasured, cov, flag, remedy):
    path, name = edit(rescored, change)

    code, out, err = run(rescored, capsys, *argv, path, "--json")

    rows = rows_by_name(json.loads(out))
    assert code in (0, 6), err
    assert (rows[name]["unmeasured"], rows[name]["cov"], rows[name]["flag"],
            rows[name]["remedy"]) == (unmeasured, cov, flag, remedy)
    assert {r["unmeasured"] for n, r in rows.items() if n != name} <= {False}


def table_lines(out: str, path: str, word: str = "") -> list[str]:
    """rescore's table rows for PATH, only those holding WORD when one is given."""
    return [ln for ln in out.splitlines() if f"{path}:" in ln and word in ln]


@pytest.mark.parametrize("change, said", [("control", False), ("new", True), ("renamed", True)])
def test_the_rescore_table_says_not_measured_on_that_row_alone(rescored, capsys, change, said):
    path, name = edit(rescored, change)

    code, out, _ = run(rescored, capsys, "rescore", path)

    lines = table_lines(out, path)
    flagged = table_lines(out, path, "not measured")
    assert code == 0 and len(lines) >= 2
    assert [f"  {name} (" in ln for ln in flagged] == ([True] if said else [])


def test_the_gate_line_says_not_measured_where_the_table_does(rescored, capsys):
    """One output, one answer: the GATE line said `cov 0%` for a function the
    run never saw while the table under it said `-` and `coverage not
    measured`. A measured breach keeps its percentage."""
    add_knotty(rescored)
    app = rescored / "src" / "app.ts"
    grown = "".join(f"  if (x > {n}) {{ return {n}; }}\n" for n in range(1, 7)) + "  return -x;"
    app.write_text(app.read_text(encoding="utf-8").replace("  return -x;", grown),
                   encoding="utf-8", newline="\n")

    code, out, err = run(rescored, capsys, "rescore", "--gate", "src/app.ts")

    gate = {ln.split("  ")[-2].split(" (")[0]: ln for ln in err.splitlines() if "GATE" in ln}
    assert code == 6, out + err
    assert table_lines(out, "src/app.ts", "knotty")[0].endswith("(coverage not measured)"), out
    assert " cov -  src/app.ts:" in gate["knotty"], err
    assert " cov 50%  src/app.ts:13  " in gate["plain"], err


def test_check_gate_carries_the_flag_to_an_mcp_client(rescored):
    edit(rescored, "new")

    result = mcp_server._call_tool(rescored, "check_gate", {"path": "src/app.ts"})

    assert result["isError"] is False, result["content"][0]["text"][-400:]
    rows = rows_by_name(result["structuredContent"])
    assert (rows["fresh"]["unmeasured"], rows["fresh"]["cov"], rows["fresh"]["remedy"]) == (
        True, None, "run-coverage")
    assert (rows["dispatch"]["unmeasured"], rows["dispatch"]["cov"]) == (False, 1.0)


def test_check_gate_breach_for_added_over_ceiling_function_prints_null_cov(rescored, capsys):
    add_knotty(rescored)

    code, out, err = run(rescored, capsys, "rescore", "--gate", "src/app.ts", "--json")

    payload = json.loads(out)
    assert code == 6, err
    (breach,) = payload["gate"]["breaches"]
    assert breach["function"].startswith("knotty")
    assert (breach["cov"], breach["remedy"]) == (None, "decompose")


def test_measured_zero_percent_prints_float_zero_not_null(tmp_path, capsys):
    """A function a lane measured at 0% coverage keeps cov 0.0 and unmeasured false."""
    root = tmp_path / "zero-measured"
    (root / "src").mkdir(parents=True)
    (root / "src" / "a.py").write_text(KNOT, encoding="utf-8", newline="\n")
    (root / ".gitignore").write_text(".crapkit/\ncov.json\n", encoding="utf-8", newline="\n")
    (root / "crapkit.toml").write_text(
        "[crapkit]\ntarget = 6\n\n" + SRC + "\n" + lane("py", "src"),
        encoding="utf-8", newline="\n",
    )
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "init")
    key = str(root / "src/a.py")
    (root / "cov.json").write_text(json.dumps({
        key: {"path": key, "branchMap": {}, "b": {}, "f": {"0": 0},
              "fnMap": {"0": {"name": "knot", "decl": {"start": {"line": 1}},
                              "loc": {"start": {"line": 1}, "end": {"line": 16}}}},
              "statementMap": {"0": {"start": {"line": 2}, "end": {"line": 2}}},
              "s": {"0": 0}}}), encoding="utf-8")
    assert run(root, capsys, "coverage", "--reuse-artifacts")[0] == 0

    brief = json.loads(run(root, capsys, "brief", "src/a.py", "knot", "--json")[1])
    nxt = json.loads(run(root, capsys, "next-item")[1])["item"]
    wl = json.loads(run(root, capsys, "worklist", "--json")[1])["active"][0]
    exp = json.loads(run(root, capsys, "explain", "src/a.py", "knot", "--json")[1])["functions"][0]["history"][0]

    assert (brief["unmeasured"], brief["scored"]["cov"], brief["est_uncovered_paths"]) == (False, 0.0, 8)
    assert (nxt["unmeasured"], nxt["cov"], nxt["est_uncovered_paths"]) == (False, 0.0, 8)
    assert wl["cov"] == 0.0 and wl["cov"] is not None
    assert exp["cov"] == 0.0 and exp["cov"] is not None


MID = ("def mid(a, b, c):\n"
       "    if a:\n        return 1\n"
       "    if b:\n        return 2\n"
       "    if c:\n        return 3\n"
       "    return 0\n")


def _unmeasured_lane_repo(tmp_path: Path, capsys, mode: str) -> Path:
    """A repo where `lib` succeeds and `src` either failed (`failed-lane`) or
    was left out by `--lane lib` (`skipped-lane`), with both active (`src/a.py`)
    and dormant (`src/dormant.py`) files in `src`."""
    root = tmp_path / mode
    write_lib = (
        "import json, pathlib\n"
        "p = str(pathlib.Path('lib/b.py').resolve())\n"
        "data = {p: {'path': p, 'branchMap': {}, 'b': {}, 'f': {'0': 1}, "
        "'fnMap': {'0': {'name': 'cold', 'decl': {'start': {'line': 1}}, "
        "'loc': {'start': {'line': 1}, 'end': {'line': 4}}}}, "
        "'statementMap': {'0': {'start': {'line': 2}, 'end': {'line': 2}}}, 's': {'0': 1}}}\n"
        "pathlib.Path('cov-lib.json').write_text(json.dumps(data), encoding='utf-8')\n"
    )
    root.mkdir(parents=True, exist_ok=True)
    git(root, "init", "-q", "-b", "main")
    (root / "src").mkdir(parents=True, exist_ok=True)
    (root / "src" / "dormant.py").write_text(
        MID.replace("def mid(", "def sleepy("), encoding="utf-8", newline="\n",
    )
    git(root, "add", "src/dormant.py")
    old_env = {**os.environ, "GIT_AUTHOR_DATE": "2020-01-01T00:00:00Z",
               "GIT_COMMITTER_DATE": "2020-01-01T00:00:00Z"}
    git(root, "commit", "-q", "-m", "dormant", env=old_env)

    for rel, text in {
        "src/a.py": MID + "\n" + KNOT,
        "lib/b.py": "def cold(n):\n    if n:\n        return 1\n    return 0\n",
        "write_lib.py": write_lib,
        ".gitignore": ".crapkit/\ncov-lib.json\ncov-src.json\n",
        "crapkit.toml": (
            "[crapkit]\ntarget = 6\nworklist_floor = 1\n\n" + SRC + "\n" + LIB + "\n"
            + '[[lane]]\nname = "lib"\ncommand = "{python} write_lib.py"\nartifact = "cov-lib.json"\n'
              'parser = "istanbul"\nscopes = ["lib"]\n\n'
            + '[[lane]]\nname = "src"\ncommand = "{python} -c \'import sys; sys.exit(1)\'"\n'
              'artifact = "cov-src.json"\nparser = "istanbul"\nscopes = ["src"]\n'
        ),
    }.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8", newline="\n")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "init")

    if mode == "failed-lane":
        code, _, _ = run(root, capsys, "coverage")
        assert code == 5
    else:
        istanbul(root, {"lib/b.py": ("cold", 1, 4)})
        (root / "cov.json").rename(root / "cov-lib.json")
        code, _, err = run(root, capsys, "coverage", "--lane", "lib", "--reuse-artifacts")
        assert code == 0, err
    return root


@pytest.mark.parametrize("mode", ["failed-lane", "skipped-lane"])
def test_failed_and_left_out_lanes_publish_null_cov_and_run_coverage_remedy(tmp_path, capsys, mode):
    """A scope whose lane failed or --lane left out prints cov null, text `-`,
    and remedy `run-coverage` where add-tests stood, in worklist (active,
    dormant_top, and batches) and explain history; decompose stays decompose."""
    root = _unmeasured_lane_repo(tmp_path, capsys, mode)

    wl = json.loads(run(root, capsys, "worklist", "--json")[1])
    active = {r["function"].split("(")[0].strip(): r for r in wl["active"]}
    assert (active["mid"]["cov"], active["mid"]["remedy"]) == (None, "run-coverage")
    assert (active["knot"]["cov"], active["knot"]["remedy"]) == (None, "decompose")

    dormant = {r["function"].split("(")[0].strip(): r for r in wl["dormant_top"]}
    assert "sleepy" in dormant
    assert (dormant["sleepy"]["cov"], dormant["sleepy"]["remedy"]) == (None, "run-coverage")

    wl_b = json.loads(run(root, capsys, "worklist", "--batches", "2", "--json")[1])
    batched = {r["function"].split("(")[0].strip(): r
               for batch in wl_b["batches"] for r in batch["entries"]}
    assert (batched["mid"]["cov"], batched["mid"]["remedy"]) == (None, "run-coverage")
    assert (batched["knot"]["cov"], batched["knot"]["remedy"]) == (None, "decompose")

    _, wl_text, _ = run(root, capsys, "worklist")
    assert any("cov    -" in ln and "mid(" in ln for ln in wl_text.splitlines()), wl_text

    exp = json.loads(run(root, capsys, "explain", "src/a.py", "mid", "--json")[1])
    assert exp["functions"][0]["history"][0]["cov"] is None


def _added_lane_repo(tmp_path: Path, capsys, name: str) -> Path:
    """A repo with a trusted baseline run covering `lib` only, after which a
    visible lane for `src` is declared in crapkit.toml so `src` is in
    `unmeasured_scopes` for baseline-backed commands (`brief`, `rescore`)."""
    root = tmp_path / name
    base_toml = "[crapkit]\ntarget = 6\n\n" + SRC + "\n" + LIB + "\n" + lane("lib", "lib")
    for rel, text in {
        "src/a.py": MID + "\n" + KNOT,
        "lib/b.py": "def cold(n):\n    if n:\n        return 1\n    return 0\n",
        ".gitignore": ".crapkit/\ncov.json\n",
        "crapkit.toml": base_toml,
    }.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8", newline="\n")
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "init")
    istanbul(root, {"lib/b.py": ("cold", 1, 4)})
    code, out, err = run(root, capsys, "coverage", "--reuse-artifacts")
    assert code == 0, out + err
    (root / "crapkit.toml").write_text(
        base_toml + '\n[[lane]]\nname = "src"\ncommand = "python -c pass"\n'
        'artifact = "cov-src.json"\nparser = "istanbul"\nscopes = ["src"]\n',
        encoding="utf-8", newline="\n",
    )
    return root


def test_brief_on_unmeasured_scope_publishes_run_coverage_and_null_budget(tmp_path, capsys):
    """brief --json for a scope in unmeasured_scopes publishes cov null,
    est_uncovered_paths null, and remedy run-coverage at top level, in scored,
    and in file_functions."""
    root = _added_lane_repo(tmp_path, capsys, "brief-unmeasured")

    code, out, err = run(root, capsys, "brief", "src/a.py", "mid", "--json")

    assert code == 0, err
    pkt = json.loads(out)
    assert pkt["unmeasured"] is True
    assert pkt["remedy"] == "run-coverage"
    assert pkt["scored"]["remedy"] == "run-coverage"
    assert pkt["scored"]["cov"] is None
    assert pkt["est_uncovered_paths"] is None
    by_fn = {r["function"].split("(")[0].strip(): r for r in pkt["file_functions"]}
    assert by_fn["mid"]["remedy"] == "run-coverage"
    assert by_fn["knot"]["remedy"] == "decompose"


def test_rescore_on_unmeasured_scope_publishes_null_cov_and_run_coverage(tmp_path, capsys):
    """rescore --json and rescore --gate --json on a scope whose visible lane is
    absent from the baseline run publish cov null, unmeasured true, and remedy
    run-coverage."""
    root = _added_lane_repo(tmp_path, capsys, "rescore-unmeasured")

    for argv in (("rescore",), ("rescore", "--gate")):
        code, out, err = run(root, capsys, *argv, "src/a.py", "--json")
        assert code == 0, err
        rows = rows_by_name(json.loads(out))
        assert (rows["mid"]["cov"], rows["mid"]["unmeasured"],
                rows["mid"]["remedy"]) == (None, True, "run-coverage")
        assert (rows["knot"]["cov"], rows["knot"]["unmeasured"],
                rows["knot"]["remedy"]) == (None, True, "decompose")

    app = root / "src" / "a.py"
    app.write_text(app.read_text(encoding="utf-8").replace("    return 0\n", "    return -1\n"),
                   encoding="utf-8", newline="\n")
    code, out, err = run(root, capsys, "rescore", "--gate", "src/a.py", "--json")

    assert code == 6, err
    payload = json.loads(out)
    rows = rows_by_name(payload)
    assert (rows["mid"]["cov"], rows["mid"]["unmeasured"],
            rows["mid"]["remedy"]) == (None, True, "run-coverage")
    (breach,) = payload["gate"]["breaches"]
    assert breach["function"].startswith("knot")
    assert (breach["cov"], breach["remedy"]) == (None, "decompose")


def test_rescore_renamed_over_ceiling_function_gets_run_coverage(rescored, capsys):
    """Renaming a ccn-3..6 function whose stored remedy is add-tests turns it
    into run-coverage with cov null and unmeasured true."""
    path = rescored / "src" / "app.ts"
    extra = (
        "\nexport function midTs(a: number, b: number, c: number): number {\n"
        "  if (a > 0) { return 1; }\n  if (b > 0) { return 2; }\n"
        "  if (c > 0) { return 3; }\n  return 0;\n}\n"
    )
    path.write_text(path.read_text(encoding="utf-8") + extra, encoding="utf-8", newline="\n")
    commit_all(rescored, "add midTs")
    seed_artifacts(rescored)
    assert run(rescored, capsys, "coverage", "--reuse-artifacts")[0] == 0

    path.write_text(path.read_text(encoding="utf-8").replace("function midTs(", "function midTs2("),
                    encoding="utf-8", newline="\n")
    code, out, err = run(rescored, capsys, "rescore", "src/app.ts", "--json")

    assert code == 0, err
    rows = rows_by_name(json.loads(out))
    assert (rows["midTs2"]["unmeasured"], rows["midTs2"]["cov"],
            rows["midTs2"]["remedy"]) == (True, None, "run-coverage")


def test_no_lane_and_cc_only_rows_keep_remedy_and_print_null_in_worklist_and_explain(measured_as, capsys):
    flag, root = measured_as
    wl = json.loads(run(root, capsys, "worklist", "--json")[1])
    (row,) = [r for r in wl["active"] if r["path"] == "src/a.py"]
    exp = json.loads(run(root, capsys, "explain", "src/a.py", "knot", "--json")[1])
    hist = exp["functions"][0]["history"][0]
    _, wl_text, _ = run(root, capsys, "worklist")

    if flag in ("no-lane", "cc-only"):
        assert row["cov"] is None and row["remedy"] == "decompose"
        assert hist["cov"] is None
        assert any("cov    -" in ln and "knot(" in ln for ln in wl_text.splitlines()), wl_text
    else:
        assert row["cov"] is not None and hist["cov"] is not None


def test_verify_gate_violation_on_cc_only_scope_prints_null_cov(tmp_path, capsys):
    root = tmp_path / "cc-verify"
    (root / "src").mkdir(parents=True)
    (root / "src" / "a.py").write_text("def tiny(x):\n    return x\n", encoding="utf-8", newline="\n")
    (root / ".gitignore").write_text(".crapkit/\n", encoding="utf-8", newline="\n")
    (root / "crapkit.toml").write_text(
        "[crapkit]\ntarget = 6\n\n" + SRC + "coverage_optional = true\n",
        encoding="utf-8", newline="\n",
    )
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "init")
    assert run(root, capsys, "coverage")[0] == 0

    (root / "src" / "a.py").write_text(KNOT, encoding="utf-8", newline="\n")
    code, out, err = run(root, capsys, "verify", "--json")

    assert code == 6, err
    data = json.loads(out)
    (gv,) = [f for f in data["findings"] if f["kind"] == "gate_violation"]
    assert (gv["cov"], gv["remedy"]) == (None, "decompose")

