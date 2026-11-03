"""End to end: a lane with role = "held_out" runs only by name, into a run agents never read.

The harness step a new user takes: add the role to a lane, run a bare
`crapkit coverage` (which runs the other lanes and names no held-out one), then
`crapkit coverage --lane hidden --json` and read `run_id` and `lanes` off stdout.
Each lane here is a small script that writes a coverage.py report and a junit
file and appends its name to runs.log, so a test counts which lanes ran.

The accuracy checks hold the role to measuring nothing differently: the rows of
`--lane hidden` match those of the same run without the role, each row's cov
matches the coverage reader's own read of hidden's artifact, and a bare run
scores the same with or without hidden declared.

The agent readers show nothing of hidden: brief's dark lines and verify's
diff_uncovered match a fixture with no hidden lane and unit's own dark lines,
explain lists none of hidden's test ids or runs, and check_config and
list_runs answer what they answer without hidden. Plain doctor lists it.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from conftest import git_commit_all, git_init_repo, run_cli

from crapkit.config import load_config_text
from crapkit.coverage_py import read

SOURCE = ("def f(x):\n    if x:\n        return 1\n    return 2\n\n\n"
          "def g(y):\n    if y:\n        return 3\n    return 4\n")

# Each lane's measurement of src/app.py, as coverage.py's JSON report gives it:
# unit runs f whole and never g, hidden runs half of f and all of g. Only hidden
# fails a test; spare measures what hidden does and passes. hidden records its
# test_secret against line 8 of g, each other lane its test_open against line 2.
MEASURED = {
    "unit": {"f": ([1, 2, 3, 4], [], 2), "g": ([], [7, 8, 9, 10], 0)},
    "hidden": {"f": ([1, 2, 4], [3], 1), "g": ([7, 8, 9, 10], [], 2)},
    "spare": {"f": ([1, 2, 4], [3], 1), "g": ([7, 8, 9, 10], [], 2)},
}
MAKE_COV = '''import json, sys

lane = sys.argv[1]
open("runs.log", "a", encoding="ascii").write(lane + "\\n")
measured = json.loads(open("measured.json", encoding="utf-8").read())[lane]
functions = {name: {"start_line": hit[0][0] if hit[0] else hit[1][0], "executed_lines": hit[0],
                    "missing_lines": hit[1],
                    "summary": {"covered_lines": len(hit[0]), "num_statements": len(hit[0]) + len(hit[1]),
                                "num_branches": 2, "covered_branches": hit[2]}}
             for name, hit in measured.items()}
contexts = ({"8": ["tests/test_%s.py::test_secret|run" % lane]} if lane == "hidden"
            else {"2": ["tests/test_%s.py::test_open|run" % lane]})
lines = {key: sorted({n for hit in measured.values() for n in hit[at]})
         for at, key in ((0, "executed_lines"), (1, "missing_lines"))}
report = {"meta": {"branch_coverage": True},
          "files": {"src/app.py": {"functions": functions, "contexts": contexts, **lines}}}
open(f"cov-{lane}.json", "w", encoding="utf-8").write(json.dumps(report))
failed = '<failure message="hidden check"/>' if lane == "hidden" else ""
open(f"junit-{lane}.xml", "w", encoding="utf-8").write(
    '<testsuite tests="2" failures="%d"><testcase classname="tests.test_%s" name="test_secret">%s'
    '</testcase><testcase classname="tests.test_%s" name="test_open"/></testsuite>'
    % (1 if failed else 0, lane, failed, lane))
sys.exit(1 if failed else 0)
'''
# ccn 3 scores crap 12 at cov 0, over the default target of 6, so the grade and
# crap_load of a bare run move when the run leaves the extra scope's row unjudged.
SIDE = "def side(z):\n    if z > 1:\n        return 1\n    if z:\n        return 2\n    return 3\n"
SCOPE = '[[scope]]\nname = "src"\npaths = ["src"]\nlanguages = ["python"]\n'
EXTRA_SCOPE = '\n[[scope]]\nname = "extra"\npaths = ["extra"]\nlanguages = ["python"]\n'


def lane(name: str, *, role: bool = False, scopes: str = '["src"]', inputs: bool = False) -> str:
    return (f'\n[[lane]]\nname = "{name}"\ncommand = "python make_cov.py {name}"\n'
            f'artifact = "cov-{name}.json"\nresults_artifact = "junit-{name}.xml"\nparser = "coveragepy"\n'
            f'scopes = {scopes}\nfull_suite = false\n'
            + ('inputs = ["src", "make_cov.py", "measured.json"]\n' if inputs else "")
            + ('role = "held_out"\n' if role else ""))


HELD = SCOPE + lane("unit") + lane("hidden", role=True)


def write_config(repo: Path, text: str, message: str = "config") -> None:
    (repo / "crapkit.toml").write_text(text, encoding="utf-8")
    git_commit_all(repo, message)


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    (tmp_path / "repo").mkdir()
    root = git_init_repo(tmp_path / "repo")
    (root / "src").mkdir()
    (root / "extra").mkdir()
    (root / "src" / "app.py").write_text(SOURCE, encoding="utf-8")
    (root / "extra" / "side.py").write_text(SIDE, encoding="utf-8")
    (root / "make_cov.py").write_text(MAKE_COV, encoding="utf-8")
    (root / "measured.json").write_text(json.dumps(MEASURED), encoding="utf-8")
    (root / ".gitignore").write_text(".crapkit/\ncov-*.json\njunit-*.xml\nruns.log\n*.tsv\n",
                                     encoding="utf-8")
    write_config(root, HELD, "init")
    return root


def ran(repo: Path) -> list[str]:
    log = repo / "runs.log"
    return log.read_text(encoding="ascii").split() if log.is_file() else []


def coverage(repo: Path, *args: str, expect: int = 0) -> dict:
    res = run_cli(repo, "coverage", *args, "--json")
    assert res.returncode == expect, (res.stdout, res.stderr)
    return json.loads(res.stdout)


def exported(repo: Path, *args: str) -> dict:
    """The run's scored rows, keyed by (path, start line), each as (long_name, ccn, cov, flag, crap)."""
    coverage(repo, *args, "--export", "rows.tsv")
    header, *lines = (repo / "rows.tsv").read_text(encoding="utf-8").splitlines()
    names = header.split("\t")
    rows = [dict(zip(names, line.split("\t"))) for line in lines]
    return {(r["path"], int(r["start"])): (r["long_name"], r["ccn"], r["cov"], r["flag"], r["crap"])
            for r in rows}


def kinds(repo: Path) -> list[tuple[str, bool]]:
    """Each stored run's kind, and whether verify would take it as its baseline."""
    res = run_cli(repo, "runs", "--json")
    assert res.returncode == 0, res.stderr
    return [(r["kind"], r["baseline"]) for r in json.loads(res.stdout)["runs"]]


# --- the harness step -----------------------------------------------------------------

def test_the_harness_step_works_end_to_end(repo):
    bare = run_cli(repo, "coverage")
    assert bare.returncode == 0, bare.stderr
    assert "hidden" not in bare.stdout + bare.stderr
    assert ran(repo) == ["unit"]

    held = coverage(repo, "--lane", "hidden")

    assert ran(repo) == ["unit", "hidden"]
    assert held["kind"] == "held_out" and isinstance(held["run_id"], int)
    assert list(held["lanes"]) == ["hidden"]
    assert held["lanes"]["hidden"]["exit_code"] == 1
    assert [f for f in held["lanes"]["hidden"]["failures"] if "test_secret" in f], held["lanes"]


def test_bare_coverage_writes_a_trusted_coverage_run_of_the_visible_lanes(repo):
    summary = coverage(repo)

    assert (summary["kind"], list(summary["lanes"])) == ("coverage", ["unit"])
    assert kinds(repo) == [("coverage", True)]


def test_the_held_out_run_text_opens_by_naming_the_lane(repo):
    res = run_cli(repo, "coverage", "--lane", "hidden")

    assert res.returncode == 0, res.stderr
    assert res.stdout.splitlines()[0] == "held-out run (lane hidden; agents never read it)"


def test_a_failing_hidden_lane_writes_a_held_out_run_and_exits_5(repo):
    (repo / "make_cov.py").write_text("import sys\nsys.exit(2)\n", encoding="utf-8")
    git_commit_all(repo, "break the lanes")

    summary = coverage(repo, "--lane", "hidden", expect=5)

    assert summary["kind"] == "held_out" and list(summary["lane_failures"]) == ["hidden"]
    assert [kind for kind, _ in kinds(repo)] == ["held_out"]


def test_a_visible_lane_by_name_stays_partial_while_another_visible_lane_is_left_out(repo):
    write_config(repo, SCOPE + lane("unit") + lane("lint") + lane("hidden", role=True))

    assert coverage(repo, "--lane", "unit")["kind"] == "partial"


# --- verify --------------------------------------------------------------------------

def test_verify_runs_the_visible_lanes_and_a_failing_hidden_lane_moves_nothing(repo):
    coverage(repo)
    before = run_cli(repo, "verify", "--json")
    write_config(repo, SCOPE + lane("unit"), "drop hidden")
    coverage(repo)
    without = run_cli(repo, "verify", "--json")

    assert before.returncode == without.returncode == 0, (before.stderr, without.stderr)
    assert json.loads(before.stdout)["findings"] == json.loads(without.stdout)["findings"] == []
    assert "hidden" not in before.stdout + before.stderr
    assert "hidden" not in ran(repo)


def test_the_no_baseline_line_names_visible_lanes_only(repo):
    write_config(repo, SCOPE + lane("unit") + lane("lint") + lane("hidden", role=True))
    coverage(repo, "--lane", "unit")

    res = run_cli(repo, "verify")

    assert res.returncode == 1
    assert "measured without lane lint (" in res.stderr, res.stderr


# --- question 2: a scope only held-out lanes measure ------------------------------

def test_a_scope_only_held_out_lanes_measure_scores_no_lane_on_a_bare_run(repo):
    write_config(repo, SCOPE + EXTRA_SCOPE + lane("unit")
                 + lane("hidden", role=True, scopes='["src", "extra"]'))

    rows_with = exported(repo)
    summary = coverage(repo)
    write_config(repo, SCOPE + EXTRA_SCOPE + lane("unit"), "drop hidden")
    rows_without = exported(repo)
    without = coverage(repo)

    assert summary["kind"] == "coverage" and ran(repo) == ["unit"] * 4
    assert summary["no_lane"] == 1 and "extra" in summary["by_scope"], summary
    assert summary["unmeasured_scopes"] == [], summary
    assert rows_with == rows_without and len(rows_with) == 3
    judged = ("over_target", "crap_load", "grade")
    assert {k: summary[k] for k in judged} == {k: without[k] for k in judged}, (summary, without)


# --- the reuse proof -------------------------------------------------------------------

# --reuse-unchanged reruns a lane whose last results recorded a failing test, as
# hidden's always do, so the toggle runs on spare, whose tests pass.
@pytest.mark.parametrize("inputs", [False, True], ids=["tree-proof", "inputs-proof"])
def test_toggling_the_role_reruns_the_lane_once(repo, inputs):
    write_config(repo, SCOPE + lane("unit") + lane("spare", inputs=inputs))
    coverage(repo, "--lane", "spare", "--reuse-unchanged")
    coverage(repo, "--lane", "spare", "--reuse-unchanged")
    assert ran(repo) == ["spare"]

    write_config(repo, SCOPE + lane("unit") + lane("spare", role=True, inputs=inputs), "hold out")
    coverage(repo, "--lane", "spare", "--reuse-unchanged")
    coverage(repo, "--lane", "spare", "--reuse-unchanged")

    assert ran(repo) == ["spare", "spare"]


# --- accuracy: the role moves no measured number ---------------------------------------

def test_the_held_out_rows_equal_the_rows_of_the_same_run_without_the_role(repo):
    held = exported(repo, "--lane", "hidden")
    write_config(repo, SCOPE + lane("unit") + lane("hidden"), "no role")

    plain = exported(repo, "--lane", "hidden")

    assert held == plain and len(held) == 2


def test_each_held_out_cov_equals_the_coverage_readers_own_read(repo):
    rows = exported(repo, "--lane", "hidden")
    hidden = next(lane for lane in load_config_text(HELD).lanes if lane.name == "hidden")

    per_file, _, _ = read(hidden, repo, repo / "cov-hidden.json")

    expected = {fn.start: fn.coverage for fn in per_file["src/app.py"]}
    assert {start: float(row[2]) for (_, start), row in rows.items()} == pytest.approx(expected)
    assert expected == pytest.approx({1: 0.5, 7: 1.0})


def test_a_bare_run_scores_the_same_with_or_without_hidden_declared(repo):
    with_hidden = exported(repo)
    summary_with = coverage(repo)
    write_config(repo, SCOPE + lane("unit"), "drop hidden")

    without = exported(repo)
    summary_without = coverage(repo)

    assert with_hidden == without
    assert (summary_with["crap_load"], summary_with["grade"]) == (summary_without["crap_load"],
                                                                  summary_without["grade"])


# --- agent readers see nothing of the held-out lane --------------------------------

def cli_json(repo: Path, *args: str) -> dict:
    res = run_cli(repo, *args, "--json")
    assert res.returncode == 0, (res.stdout, res.stderr)
    return json.loads(res.stdout)


def _drop_hidden(repo: Path) -> str:
    """crapkit.toml without hidden, uncommitted; the text with it comes back."""
    text = (repo / "crapkit.toml").read_text(encoding="utf-8")
    (repo / "crapkit.toml").write_text(text.replace(lane("hidden", role=True), ""), encoding="utf-8")
    return text


def _mcp(repo: Path, name: str) -> str:
    """What an MCP client gets from `name`, called in process through mcp_server,
    as JSON text with the store's byte size zeroed (a held-out run adds rows)."""
    from crapkit import mcp_server

    answer = json.dumps(mcp_server._call_tool(repo, name, {}), sort_keys=True)
    return re.sub(r'size_bytes(\\*)": \d+', r'size_bytes\1": 0', answer)


def test_the_harness_authors_path_lints_and_measures_hidden_and_no_agent_reader_shows_it(repo):
    doctor = run_cli(repo, "doctor")
    held = coverage(repo, "--lane", "hidden")
    coverage(repo)

    brief = run_cli(repo, "brief", "src/app.py", "g", "--json")
    explain = run_cli(repo, "explain", "src/app.py", "g", "--tests", "--history", "--json")
    check = _mcp(repo, "check_config")

    assert "lane 'hidden'" in doctor.stdout, doctor.stdout
    assert held["kind"] == "held_out" and list(held["lanes"]) == ["hidden"]
    assert brief.returncode == explain.returncode == 0, (brief.stderr, explain.stderr)
    shown = brief.stdout + brief.stderr + explain.stdout + explain.stderr + check
    assert "hidden" not in shown and "test_secret" not in shown


def test_explain_lists_no_test_id_and_no_run_of_the_held_out_lane(repo):
    coverage(repo)
    held = coverage(repo, "--lane", "hidden")

    explained = cli_json(repo, "explain", "src/app.py", "g", "--tests", "--history")

    assert "test_secret" not in json.dumps(explained)
    run_ids = {item["run_id"] for entry in explained["functions"] for item in entry["history"]}
    assert run_ids and held["run_id"] not in run_ids


def test_check_config_and_list_runs_answer_what_they_answer_without_hidden(repo):
    coverage(repo)
    text = _drop_hidden(repo)
    without = _mcp(repo, "check_config"), _mcp(repo, "list_runs")
    (repo / "crapkit.toml").write_text(text, encoding="utf-8")
    coverage(repo, "--lane", "hidden")

    with_hidden = _mcp(repo, "check_config"), _mcp(repo, "list_runs")

    assert with_hidden == without
    assert [run["kind"] for run in json.loads(with_hidden[1])["structuredContent"]["runs"]] == ["coverage"]


def test_check_config_names_no_typo_key_only_the_held_out_lane_carries(repo):
    text = _drop_hidden(repo)
    without = _mcp(repo, "check_config")
    hidden = lane("hidden", role=True)
    write_config(repo, text.replace(hidden, hidden + 'comand_typo = "x"\n'), "typo in hidden")

    doctor, check = run_cli(repo, "doctor"), _mcp(repo, "check_config")

    assert doctor.returncode == 1 and "FAIL unknown key lane 'hidden'.comand_typo" in doctor.stdout
    assert check == without


# --- accuracy: the dark lines agents read --------------------------------------------

def _dark(repo: Path, name: str) -> list[int]:
    return cli_json(repo, "brief", "src/app.py", name)["uncovered_lines"]


def _reader_dark(repo: Path) -> dict[str, list[int]]:
    """unit's dark lines per function, from the coverage reader alone."""
    from crapkit.coverage_py import missing

    unit = next(lane for lane in load_config_text(HELD).lanes if lane.name == "unit")
    dark = missing(unit, repo, repo / "cov-unit.json")["src/app.py"]
    return {"f": sorted(n for n in dark if n <= 4), "g": sorted(n for n in dark if 7 <= n <= 10)}


def test_brief_uncovered_lines_equal_the_no_hidden_fixture_and_unit_s_own_dark_lines(repo):
    coverage(repo)
    coverage(repo, "--lane", "hidden")
    with_hidden = {name: _dark(repo, name) for name in ("f", "g")}
    write_config(repo, SCOPE + lane("unit"), "drop hidden")
    coverage(repo)

    without = {name: _dark(repo, name) for name in ("f", "g")}

    assert with_hidden == without == _reader_dark(repo)
    assert with_hidden["g"] == [7, 8, 9, 10]


def _uncovered_findings(repo: Path) -> tuple[list, int]:
    res = run_cli(repo, "verify", "--json")
    payload = json.loads(res.stdout)
    found = [f for f in payload["findings"] if f["kind"] == "diff_uncovered"]
    return found, payload["counts"]["diff_uncovered_count"]


def _edit_g(repo: Path) -> None:
    source = (repo / "src" / "app.py").read_text(encoding="utf-8")
    (repo / "src" / "app.py").write_text(source.replace("return 3", "return 33"), encoding="utf-8")
    git_commit_all(repo, "edit g")


def test_verify_lists_an_edited_line_only_hidden_covers_as_the_no_hidden_fixture_does(repo, tmp_path):
    coverage(repo)
    coverage(repo, "--lane", "hidden")
    _edit_g(repo)
    with_hidden = _uncovered_findings(repo)

    plain = tmp_path / "plain"
    plain.mkdir()
    root = git_init_repo(plain)
    for rel in ("src/app.py", "extra/side.py", "make_cov.py", "measured.json", ".gitignore"):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text((repo / rel).read_text(encoding="utf-8").replace("return 33", "return 3"),
                                encoding="utf-8")
    write_config(root, SCOPE + lane("unit"), "init")
    coverage(root)
    _edit_g(root)
    without = _uncovered_findings(root)

    assert with_hidden == without
    assert with_hidden[1] >= 1 and "9" in json.dumps(with_hidden[0])
