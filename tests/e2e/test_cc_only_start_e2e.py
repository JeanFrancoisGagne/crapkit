"""The README's 60-second start, run verbatim on a repo with no coverage parser.

Scopes whose languages have no live lane init writes score cc-only, and a repo made only of them was
the one shape the printed start could not survive: `init` wrote a bare scope and
said "declare a [[lane]]", `coverage` exited 3 on the empty lane list, and every
command that needs a scored run then reported there was none. The README
promises the opposite — "a cc-only scope declares coverage_optional = true,
scores crap = ccn, and needs no lane. Nothing about it is provisional."

So the commands here are read out of the README rather than typed: the test
fails the day the printed start stops matching the one that runs. The mixed repo
at the bottom is the other half of the same fix — a Go scope beside a Python one
must go cc-only without costing the Python scope its lane.
"""
import json
import re
import subprocess
from pathlib import Path

import pytest

from crapkit.analyze import ANALYSIS_VERSIONS
from crapkit.config import load_config_text
from crapkit.ratchet import RatchetEntry, ScopeStamp, ScopeStamps, dump_ratchet
from lizard import version as LIZARD_VERSION

from conftest import cli_runner

ROOT = Path(__file__).resolve().parent.parent.parent

# Classify: base 1 + 5 ifs = 6, exactly the default ceiling. Scored cc-only it
# is crap 6.0 and remedy ok; scored no-lane the same function is crap 42.0 and
# remedy add-tests, about coverage no Go artifact could ever produce.
# Route: base 1 + 6 branch points = 9, over the ceiling either way.
ROUTE_GO = """package main

func Classify(n int, m int) string {
\tif n > 0 {
\t\treturn "pos"
\t}
\tif m > 0 {
\t\treturn "m"
\t}
\tif n == m {
\t\treturn "eq"
\t}
\tif n < m {
\t\treturn "lt"
\t}
\tif n+m == 0 {
\t\treturn "zero"
\t}
\treturn "none"
}

func Route(code int, force bool) string {
\tif code == 1 {
\t\treturn "one"
\t}
\tif code == 2 {
\t\treturn "two"
\t}
\tif code == 3 {
\t\treturn "three"
\t}
\tif code == 4 && force {
\t\treturn "four"
\t}
\tif code == 5 || force {
\t\treturn "five"
\t}
\tif code == 6 {
\t\treturn "six"
\t}
\treturn ""
}
"""
CLASSIFY_CCN = 6
ROUTE_CCN = 9

GRADE_PY = """def classify(score, attempts, late, bonus):
    if score > 90:
        return "A"
    if attempts > 3:
        return "retry"
    if late:
        return "late"
    if bonus:
        return "bonus"
    return "ok"
"""

# pytest-cov is not a dependency of this suite, so the lane init detects gets its
# command swapped for this generator. Everything else init wrote stands, the
# parser included: what is under test is which scopes the lane claims and which
# scope went coverage_optional, not pytest's ability to write a report.
MAKE_COV = '''import json
import os

files = {"calc/grade.py": {"functions": {"classify": {"start_line": 1,
    "executed_lines": [1, 2, 3],
    "missing_lines": [4, 5, 6, 7, 8, 9],
    "summary": {"covered_lines": 3, "num_statements": 9,
                "num_branches": 8, "covered_branches": 4}}},
    "missing_lines": [4, 5, 6, 7, 8, 9]}}
os.makedirs(os.path.join(".crapkit", "cov"), exist_ok=True)
with open(os.path.join(".crapkit", "cov", "py.json"), "w", encoding="utf-8") as fh:
    json.dump({"meta": {"branch_coverage": True}, "files": files}, fh, sort_keys=True)
'''


run_cli = cli_runner(timeout=300, encoding="utf-8", errors="replace",
                     env_extra={"CRAPKIT_OVERRIDE_REASON": None})


def run_git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=120)


def write(repo: Path, rel: str, text: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def commit_all(repo: Path, message: str) -> None:
    run_git(repo, "add", "-A")
    run_git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", message)


def start_commands() -> list[list[str]]:
    """The crapkit calls the README's 60-second start prints, in printed order.

    Comments come off and `&& git add ...` is dropped, because the test runs the
    git half itself. Nothing else is rewritten: an argument the README grows is
    an argument this test starts passing.
    """
    block = re.search(r"^## The 60-second start$(.*?)^## ", ROOT.joinpath("README.md")
                      .read_text(encoding="utf-8"), re.M | re.S).group(1)
    lines = [ln.split("#", 1)[0].strip() for ln in block.splitlines()
             if ln.startswith("crapkit ")]
    return [ln.split(" && ")[0].split() for ln in lines]


def rows_by_name(payload: dict) -> dict[str, dict]:
    """Rescored rows keyed by the bare identifier. A long_name carries the
    parameter list, and lizard spells it `f( a , b )` for Python and `f a , b`
    for Go, so the first token is the only common cut."""
    return {re.split(r"[ (]", r["function"], maxsplit=1)[0]: r for r in payload["functions"]}


@pytest.fixture()
def go_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "gorepo"
    repo.mkdir()
    run_git(repo, "init", "-q", "-b", "main")
    write(repo, "cmd/route.go", ROUTE_GO)
    commit_all(repo, "init")
    return repo


def test_the_readme_start_matches_the_commands_this_test_runs():
    """A guard on the extractor, not on crapkit: a README rewrite that changes
    the sequence must change this list, not silently narrow what runs below."""
    assert start_commands() == [["crapkit", "init"], ["crapkit", "doctor"],
                                ["crapkit", "coverage"],
                                ["crapkit", "worklist"], ["crapkit", "ratchet", "seed"],
                                ["crapkit", "verify"]]


def test_the_printed_start_runs_clean_on_a_go_only_repo(go_repo: Path):
    """Every line, in order, exit 0 — then the two verdict commands on top.

    `verify` and `rescore --gate` are the pair a session actually loops on. Both
    read the run `coverage` wrote, and neither could see it while an empty lane
    list meant "nothing was measured".
    """
    for command in start_commands():
        res = run_cli(go_repo, *command[1:])
        assert res.returncode == 0, f"`{' '.join(command)}` exited {res.returncode}: " + res.stderr
    run_git(go_repo, "add", "crapkit.toml", "crapkit-ratchet.tsv", ".gitignore")

    verify = run_cli(go_repo, "verify")
    gate = run_cli(go_repo, "rescore", "cmd/route.go", "--gate")

    assert verify.returncode == 0, verify.stdout + verify.stderr
    assert gate.returncode == 0, gate.stdout + gate.stderr


def test_init_writes_the_key_that_makes_the_scope_scorable(go_repo: Path):
    res = run_cli(go_repo, "init")

    assert res.returncode == 0, res.stderr
    assert "coverage_optional = true" in (go_repo / "crapkit.toml").read_text(encoding="utf-8")


def test_the_init_summary_does_not_send_a_go_repo_looking_for_a_lane(go_repo: Path):
    """The printed next step was `declare a [[lane]] per coverage command`, and
    for this repo there is no lane to declare in any language crapkit reads."""
    res = run_cli(go_repo, "init")

    assert "declare a [[lane]]" not in res.stdout
    assert "crapkit coverage" in res.stdout


def test_doctor_does_not_call_the_missing_lane_a_gap(go_repo: Path):
    """`no [[lane]] declared - inventory works; coverage needs one` is true of a
    Python repo nobody wired and false here, where coverage needs none."""
    run_cli(go_repo, "init")

    res = run_cli(go_repo, "doctor")

    assert res.returncode == 0, res.stdout + res.stderr
    assert "coverage needs one" not in res.stdout
    assert "every scope is cc-only" in res.stdout


def test_coverage_scores_the_cc_only_rows_instead_of_exiting_3(go_repo: Path):
    run_cli(go_repo, "init")

    res = run_cli(go_repo, "coverage", "--json")

    assert res.returncode == 0, res.stdout + res.stderr
    summary = json.loads(res.stdout)
    assert (summary["cc_only"], summary["no_lane"]) == (2, 0)
    assert (summary["measured"], summary["untested"]) == (0, 0)


def test_the_stored_rows_have_the_cc_only_shape(go_repo: Path):
    """crap IS ccn: 6.0 for the ccn-6 function, not the 42.0 the CRAP formula
    returns at cov 0. And remedy answers ok or decompose, never add-tests."""
    run_cli(go_repo, "init")
    run_cli(go_repo, "coverage")

    res = run_cli(go_repo, "rescore", "cmd/route.go", "--json")

    assert res.returncode == 0, res.stdout + res.stderr
    rows = rows_by_name(json.loads(res.stdout))
    assert [(rows[n]["ccn"], rows[n]["crap"], rows[n]["flag"], rows[n]["cov"], rows[n]["remedy"])
            for n in ("Classify", "Route")] == [
        (CLASSIFY_CCN, float(CLASSIFY_CCN), "cc-only", None, "ok"),
        (ROUTE_CCN, float(ROUTE_CCN), "cc-only", None, "decompose")]


def test_the_run_coverage_wrote_is_the_baseline_verify_emits(go_repo: Path):
    """--emit-baseline reads the same trusted run the taint rule picks, so a
    portable baseline proves the run is trusted rather than merely present."""
    run_cli(go_repo, "init")
    run_cli(go_repo, "coverage")

    res = run_cli(go_repo, "verify", "--emit-baseline", "baseline.tsv", "--json")

    assert res.returncode == 0, res.stdout + res.stderr
    assert json.loads(res.stdout)["baseline_run"] is not None
    assert "Classify" in (go_repo / "baseline.tsv").read_text(encoding="utf-8")


def test_ratchet_seed_signs_the_function_over_the_ceiling(go_repo: Path):
    run_cli(go_repo, "init")
    run_cli(go_repo, "coverage")

    res = run_cli(go_repo, "ratchet", "seed")

    assert res.returncode == 0, res.stdout + res.stderr
    marks = (go_repo / "crapkit-ratchet.tsv").read_text(encoding="utf-8")
    assert "Route" in marks and "Classify" not in marks


def test_next_item_ranks_the_cc_only_debt_with_nothing_skipped(go_repo: Path):
    run_cli(go_repo, "init")
    run_cli(go_repo, "coverage")

    res = run_cli(go_repo, "next-item")

    assert res.returncode == 0, res.stdout + res.stderr
    assert json.loads(res.stdout)["skipped_no_lane"] == 0


# --- the mixed repo: one scope with a parser, one without --------------------

@pytest.fixture()
def mixed_repo(tmp_path: Path) -> Path:
    """A python scope with a detected lane and a go scope with none.

    The generator lands untracked, after the commit: crapkit scores git-tracked
    files only, so an untracked .py at the root is invisible to init, to the
    corpus and to doctor's unclaimed-file check.
    """
    repo = tmp_path / "mixed"
    repo.mkdir()
    run_git(repo, "init", "-q", "-b", "main")
    write(repo, "pyproject.toml", '[project]\nname = "mixed"\nversion = "0"\n')
    write(repo, "calc/grade.py", GRADE_PY)
    write(repo, "cmd/route.go", ROUTE_GO)
    commit_all(repo, "init")
    write(repo, "make_cov.py", MAKE_COV)
    run_cli(repo, "init")
    _swap_lane_command(repo)
    return repo


def _swap_lane_command(repo: Path) -> None:
    """The fake producer writes coverage only, so the junit results file init
    declares for the pytest lane (#26) goes with the command it belonged to;
    a declared-but-missing results file refuses the lane."""
    path = repo / "crapkit.toml"
    text = path.read_text(encoding="utf-8")
    swapped = re.sub(r'^command = "(?:\{python\}|python3?|py) -m pytest .*"$', 'command = "python make_cov.py"',
                     text, count=1, flags=re.M)
    assert swapped != text, "init stopped writing a pytest lane for a pyproject repo"
    swapped = re.sub(r'^results_artifact = .*\n', "", swapped, count=1, flags=re.M)
    path.write_text(swapped, encoding="utf-8", newline="\n")


def test_init_marks_the_go_scope_and_leaves_the_python_scope_alone(mixed_repo: Path):
    text = (mixed_repo / "crapkit.toml").read_text(encoding="utf-8")
    go_stanza = text.split("[[scope]]")[2]

    assert text.count("coverage_optional = true") == 1
    assert 'name = "cmd"' in go_stanza and "coverage_optional = true" in go_stanza


def test_the_detected_lane_still_claims_the_python_scope(mixed_repo: Path):
    """The go scope going optional must not cost the py lane the scope it does
    measure, and the config init wrote must still leave doctor with nothing to
    report: no lane-less scope, no unclaimed file."""
    cfg = load_config_text((mixed_repo / "crapkit.toml").read_text(encoding="utf-8"))

    assert {lane.name: lane.scopes for lane in cfg.lanes} == {"py": ("calc",)}
    assert cfg.lane_less_scopes == ()
    assert run_cli(mixed_repo, "doctor").returncode == 0


def test_one_coverage_run_measures_python_and_scores_go_cc_only(mixed_repo: Path):
    res = run_cli(mixed_repo, "coverage", "--json")

    assert res.returncode == 0, res.stdout + res.stderr
    summary = json.loads(res.stdout)
    assert (summary["measured"], summary["cc_only"], summary["no_lane"]) == (1, 2, 0)


def test_the_go_row_scores_ccn_not_the_no_lane_formula(mixed_repo: Path):
    run_cli(mixed_repo, "coverage")

    res = run_cli(mixed_repo, "rescore", "cmd/route.go", "--json")

    assert res.returncode == 0, res.stdout + res.stderr
    classify = rows_by_name(json.loads(res.stdout))["Classify"]
    assert (classify["flag"], classify["crap"]) == ("cc-only", float(CLASSIFY_CCN))


def test_next_item_skips_nothing_for_want_of_a_lane(mixed_repo: Path):
    run_cli(mixed_repo, "coverage")

    res = run_cli(mixed_repo, "next-item")

    assert res.returncode == 0, res.stdout + res.stderr
    assert json.loads(res.stdout)["skipped_no_lane"] == 0


# --- the php-only repo: a language a scope opts into -------------------------

# The Go pair again, in PHP: classify is base 1 + 5 ifs = 6, route 1 + 6 ifs + && + || = 9.
ROUTER_PHP = """<?php
class Router
{
    public function classify($n, $m)
    {
        if ($n > 0) { return "pos"; }
        if ($m > 0) { return "m"; }
        if ($n == $m) { return "eq"; }
        if ($n < $m) { return "lt"; }
        if ($n + $m == 0) { return "zero"; }
        return "none";
    }

    public function route($code, $force)
    {
        if ($code == 1) { return "one"; }
        if ($code == 2) { return "two"; }
        if ($code == 3) { return "three"; }
        if ($code == 4 && $force) { return "four"; }
        if ($code == 5 || $force) { return "five"; }
        if ($code == 6) { return "six"; }
        return "";
    }
}
"""


@pytest.fixture()
def php_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "phprepo"
    repo.mkdir()
    run_git(repo, "init", "-q", "-b", "main")
    write(repo, "app/Http/Router.php", ROUTER_PHP)
    commit_all(repo, "init")
    return repo


def test_the_printed_start_runs_clean_on_a_php_only_repo(php_repo: Path):
    """init writes a php scope that needs no lane, coverage scores both methods
    cc-only, and the seed signs the one over the ceiling."""
    printed = {}
    for command in start_commands():
        res = run_cli(php_repo, *command[1:])
        assert res.returncode == 0, f"`{' '.join(command)}` exited {res.returncode}: " + res.stderr
        printed[" ".join(command[1:])] = res.stdout + res.stderr
    run_git(php_repo, "add", "crapkit.toml", "crapkit-ratchet.tsv", ".gitignore")

    verify = run_cli(php_repo, "verify")
    next_item = run_cli(php_repo, "next-item")
    config = load_config_text((php_repo / "crapkit.toml").read_text(encoding="utf-8"))

    assert [scope.languages for scope in config.scopes] == [("php",)]
    assert "coverage_optional = true" in (php_repo / "crapkit.toml").read_text(encoding="utf-8")
    assert "2 functions scored: 2 cc-only" in printed["coverage"]
    assert (verify.returncode, next_item.returncode) == (0, 0), verify.stdout + verify.stderr
    marks = (php_repo / "crapkit-ratchet.tsv").read_text(encoding="utf-8")
    assert "Router::route" in marks and "Router::classify" not in marks


# --- the start on a Kotlin plus C# repo, and on a.ts beside b.mts ------------

# The Go pair once more, in Kotlin: classify is 1 + 5 ifs = 6, route 1 + 6 ifs + && + || = 9.
# sign and weigh are expression-bodied, 3 and 2, each a row of its own.
ROUTER_KT = """package com.example

class Router {
    fun classify(n: Int, m: Int): String {
        if (n > 0) { return "pos" }
        if (m > 0) { return "m" }
        if (n == m) { return "eq" }
        if (n < m) { return "lt" }
        if (n + m == 0) { return "zero" }
        return "none"
    }

    fun route(code: Int, force: Boolean): String {
        if (code == 1) { return "one" }
        if (code == 2) { return "two" }
        if (code == 3) { return "three" }
        if (code == 4 && force) { return "four" }
        if (code == 5 || force) { return "five" }
        if (code == 6) { return "six" }
        return ""
    }

    fun sign(n: Int) = if (n > 0) 1 else if (n < 0) -1 else 0

    fun weigh(xs: List<Int>) =
        xs.filter { it > 0 }
            .sumOf { it } ?: 0
}
"""
INVOICE_CS = """public class Invoice
{
    public int Total(int a)
    {
        if (a > 0)
        {
            return a;
        }
        return 0;
    }
}
"""
TIER_CS = """public class Tier
{
    public string Label(int n) => n switch
    {
        1 => "one",
        2 => "two",
        _ => "other",
    };
}
"""


def _printed_start(repo: Path, commands: list[list[str]]) -> dict[str, str]:
    """Run each printed command in order, each exit 0; their output by command."""
    printed = {}
    for command in commands:
        res = run_cli(repo, *command[1:])
        assert res.returncode == 0, f"`{' '.join(command)}` exited {res.returncode}: " + res.stderr
        printed[" ".join(command[1:])] = res.stdout + res.stderr
    run_git(repo, "add", "crapkit.toml", "crapkit-ratchet.tsv", ".gitignore")
    return printed


def test_the_printed_start_runs_clean_on_a_kotlin_plus_csharp_repo(tmp_path: Path):
    """init writes one cc-only scope per language directory, coverage scores all
    six functions cc-only, the Kotlin expression-bodied ones and C# switch-expression
    member included, and the seed signs the one over the ceiling."""
    repo = tmp_path / "jvmnet"
    repo.mkdir()
    run_git(repo, "init", "-q", "-b", "main")
    write(repo, "app/src/main/kotlin/Router.kt", ROUTER_KT)
    write(repo, "app/build.gradle.kts", 'plugins {\n    kotlin("jvm")\n}\n')
    write(repo, "svc/Billing/Invoice.cs", INVOICE_CS)
    write(repo, "svc/Billing/Tier.cs", TIER_CS)
    commit_all(repo, "init")

    printed = _printed_start(repo, start_commands())
    verify = run_cli(repo, "verify")
    config = load_config_text((repo / "crapkit.toml").read_text(encoding="utf-8"))

    assert {scope.name: scope.languages for scope in config.scopes} == {
        "app": ("kotlin",), "svc": ("csharp",)}
    assert config.coverage_optional_scopes == frozenset({"app", "svc"})
    assert "6 functions scored: 6 cc-only" in printed["coverage"]
    assert verify.returncode == 0, verify.stdout + verify.stderr
    marks = (repo / "crapkit-ratchet.tsv").read_text(encoding="utf-8")
    assert "\troute " in marks and "classify" not in marks and "Total" not in marks and "Label" not in marks


MAKE_TS_COV = """import json
import os

path = os.path.join(os.getcwd(), "src", "a.ts")
artifact = {path: {
    "path": path,
    "fnMap": {"0": {"name": "f", "decl": {"start": {"line": 1}},
                    "loc": {"start": {"line": 1}, "end": {"line": 1}}}},
    "f": {"0": 3},
    "branchMap": {"0": {"loc": {"start": {"line": 1}},
                        "locations": [{"start": {"line": 1}}, {"start": {"line": 1}}]}},
    "b": {"0": [1, 1]},
}}
os.makedirs(os.path.join(".crapkit", "cov", "js"), exist_ok=True)
with open(os.path.join(".crapkit", "cov", "js", "coverage-final.json"), "w", encoding="utf-8") as fh:
    json.dump(artifact, fh)
"""
PACKAGE_JSON = ('{"name": "esm", "type": "module", "scripts": {"test": "vitest run"}, '
                '"devDependencies": {"vitest": "^2.0.0", "@vitest/coverage-istanbul": "^2.0.0"}}\n')


def test_the_printed_start_runs_clean_on_a_repo_holding_a_ts_and_b_mts(tmp_path: Path):
    """The js lane init detects runs a generator in place of vitest, as the mixed
    repo swaps its pytest lane; every printed command exits 0 either way b.mts
    is read."""
    repo = tmp_path / "esm"
    repo.mkdir()
    run_git(repo, "init", "-q", "-b", "main")
    write(repo, "package.json", PACKAGE_JSON)
    write(repo, "src/a.ts", "export function f(a: number) { return a ? 1 : 2; }\n")
    write(repo, "src/b.mts", "export function g(b: number) { return b ? 1 : 2; }\n")
    commit_all(repo, "init")
    write(repo, "make_cov.py", MAKE_TS_COV)
    init, *rest = start_commands()
    _printed_start(repo, [init])
    path = repo / "crapkit.toml"
    text = path.read_text(encoding="utf-8")
    swapped = re.sub(r'^command = "npm run test .*"$', 'command = "python make_cov.py"', text,
                     count=1, flags=re.M)
    assert swapped != text, "init stopped writing a vitest lane for a package.json repo"
    path.write_text(re.sub(r'^results_artifact = .*\n', "", swapped, count=1, flags=re.M),
                    encoding="utf-8", newline="\n")

    printed = _printed_start(repo, rest)

    assert "1 measured" in printed["coverage"], printed["coverage"]
    assert run_cli(repo, "verify").returncode == 0


# --- a Rails-shaped repo: ruby, listed in the scope's languages -------------------

# ccn 1 + if, if, &&, while, modifier if, if = 7, over the default ceiling of 6.
# Cognitive (Sonar v1.7): if 1, nested if 2, && 1, while 1, the modifier in the
# loop 2, the if in the loop 2 = 9. The deepest structure sits in one other: 2.
ORDER_RB = """class Order
  def status(paid, shipped, items, rush)
    if paid
      if shipped && rush
        return :done
      end
    end
    while items.any?
      items.pop if items.last.nil?
      if items.size > 9
        break
      end
    end
    :open
  end
end
"""
STATUS_COUNTS = {"ccn": 7, "cognitive": 9, "nesting": 2}


@pytest.fixture()
def ruby_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "rails"
    repo.mkdir()
    run_git(repo, "init", "-q", "-b", "main")
    write(repo, "app/models/order.rb", ORDER_RB)
    commit_all(repo, "init")
    return repo


def test_the_printed_start_runs_clean_on_a_ruby_only_repo(ruby_repo: Path):
    for command in start_commands():
        res = run_cli(ruby_repo, *command[1:])
        assert res.returncode == 0, f"`{' '.join(command)}` exited {res.returncode}: " + res.stderr
    run_git(ruby_repo, "add", "crapkit.toml", "crapkit-ratchet.tsv", ".gitignore")

    verify = run_cli(ruby_repo, "verify")
    gate = run_cli(ruby_repo, "rescore", "app/models/order.rb", "--gate")

    assert 'languages = ["ruby"]' in (ruby_repo / "crapkit.toml").read_text(encoding="utf-8")
    assert verify.returncode == 0, verify.stdout + verify.stderr
    assert gate.returncode == 0, gate.stdout + gate.stderr


def test_next_item_reads_the_hand_counted_ruby_method(ruby_repo: Path):
    run_cli(ruby_repo, "init")
    run_cli(ruby_repo, "coverage")

    res = run_cli(ruby_repo, "next-item")

    assert res.returncode == 0, res.stdout + res.stderr
    item = json.loads(res.stdout)["item"]
    assert item["function"].startswith("status")
    assert {key: item[key] for key in STATUS_COUNTS} == STATUS_COUNTS
    assert item["flag"] == "cc-only"


# --- 0.8.1 -> 0.9.0 language-map upgrade walkthrough and payloads (mission-2-14) ---

UPGRADE_HEADING = "New languages and file extensions"
UPGRADE_CONFIG = """[crapkit]
target = 6

[[scope]]
name = "web"
paths = ["web"]
languages = ["typescript"]
coverage_optional = true

[[scope]]
name = "native"
paths = ["native"]
languages = ["cpp"]
coverage_optional = true
"""
UPGRADE_TS = """export function routeTs(a: number, b: number, c: number, d: number, e: number): number {
  if (a > 0) { return 1; }
  if (b > 0) { return 2; }
  if (c > 0) { return 3; }
  if (d > 0) { return 4; }
  if (e > 0) { return 5; }
  if (a + b > 10) { return 6; }
  return 0;
}
"""
UPGRADE_MTS = UPGRADE_TS.replace("routeTs", "routeMts")
UPGRADE_CPP = """int routeCpp(int a, int b, int c, int d, int e) {
    if (a > 0) { return 1; }
    if (b > 0) { return 2; }
    if (c > 0) { return 3; }
    if (d > 0) { return 4; }
    if (e > 0) { return 5; }
    if (a + b > 10) { return 6; }
    return 0;
}
"""
UPGRADE_HH = "inline " + UPGRADE_CPP.replace("routeCpp", "routeHeader")
UPGRADE_PHP = """<?php
function routePhp($a, $b, $c, $d, $e) {
    if ($a > 0) { return 1; }
    if ($b > 0) { return 2; }
    if ($c > 0) { return 3; }
    if ($d > 0) { return 4; }
    if ($e > 0) { return 5; }
    if ($a + $b > 10) { return 6; }
    return 0;
}
"""
MARKS_0_8_1 = dump_ratchet(
    [
        RatchetEntry("native/core.cpp", "routeCpp( int a , int b , int c , int d , int e)", 7.0),
        RatchetEntry("web/base.ts", "routeTs ( a , b , c , d , e )", 7.0),
    ],
    stamp=ScopeStamps(
        LIZARD_VERSION,
        {
            "native": ScopeStamp({"cpp": ANALYSIS_VERSIONS["cpp"]}, "cc-only"),
            "web": ScopeStamp({"typescript": ANALYSIS_VERSIONS["typescript"]}, "cc-only"),
        },
        file_name="crapkit-ratchet.tsv",
    ),
    key_version=1,
)
INVOICE_OVER_CS = """public class Invoice
{
    public int RouteInvoice(int code, bool force)
    {
        if (code == 1) { return 1; }
        if (code == 2) { return 2; }
        if (code == 3) { return 3; }
        if (code == 4 && force) { return 4; }
        if (code == 5 || force) { return 5; }
        if (code == 6) { return 6; }
        return 0;
    }
}
"""


def _upgrading_walkthrough_commands() -> list[str]:
    """The `sh` fence under `### New languages and file extensions` in docs/upgrading.md."""
    text = (ROOT / "docs" / "upgrading.md").read_text(encoding="utf-8")
    match = re.search(rf"^### {re.escape(UPGRADE_HEADING)}\n(.*?)(?=^### |\Z)", text, re.M | re.S)
    assert match, f"docs/upgrading.md has no `### {UPGRADE_HEADING}` heading"
    fence = re.search(r"```sh\n(.*?)\n```", match.group(1), re.S)
    assert fence, f"docs/upgrading.md > {UPGRADE_HEADING} has no ```sh walkthrough fence"
    return [line.strip() for line in fence.group(1).splitlines()
            if line.strip() and not line.lstrip().startswith("#")]


def _upgrade_repo_0_8_1(tmp_path: Path) -> Path:
    """A repo shaped as 0.8.1 seeded it: .ts and .cpp marked; .mts, .hh and .php
    already committed over the ceiling but unscored under 0.8.1."""
    repo = tmp_path / "upgrade_langs"
    repo.mkdir()
    run_git(repo, "init", "-q", "-b", "main")
    write(repo, ".gitignore", ".crapkit/\n")
    write(repo, "crapkit.toml", UPGRADE_CONFIG)
    write(repo, "web/base.ts", UPGRADE_TS)
    write(repo, "web/esm.mts", UPGRADE_MTS)
    write(repo, "native/core.cpp", UPGRADE_CPP)
    write(repo, "native/bounds.hh", UPGRADE_HH)
    write(repo, "web/route.php", UPGRADE_PHP)
    write(repo, "crapkit-ratchet.tsv", MARKS_0_8_1)
    commit_all(repo, "seeded under 0.8.1")
    return repo


def test_the_language_map_upgrade_walkthrough_runs_verbatim_and_php_opt_in_has_no_stamp_conflict(
    tmp_path: Path,
):
    """docs/upgrading.md's mission-2 walkthrough runs verbatim, signs .mts and .hh
    without --reason as held at baseline, leaves .php opt-in with doctor WARN,
    and opts php into web with no stamp conflict."""
    repo = _upgrade_repo_0_8_1(tmp_path)
    page_commands = _upgrading_walkthrough_commands()
    ran: list[str] = []
    outputs: list[tuple[str, subprocess.CompletedProcess]] = []
    for line in page_commands:
        argv = line.split()
        assert argv[0] == "crapkit", f"unexpected command in walkthrough: {line!r}"
        res = run_cli(repo, *argv[1:])
        assert res.returncode == 0, f"`{line}` exited {res.returncode}:\n{res.stdout}\n{res.stderr}"
        ran.append(line)
        outputs.append((line, res))

    assert ran == page_commands
    doctor_out = outputs[0][1].stdout + outputs[0][1].stderr
    assert "WARN" in doctor_out and "web/route.php" in doctor_out and "php" in doctor_out

    verifies = [res for line, res in outputs if line == "crapkit verify"]
    assert len(verifies) == 2
    first_warn = verifies[0].stderr
    assert "carry no ratchet mark" in first_warn
    assert "web/esm.mts" in first_warn and "native/bounds.hh" in first_warn
    assert "web/route.php" not in first_warn

    assert not (repo / "crapkit-reasons.tsv").exists()
    second_out = verifies[1].stdout + verifies[1].stderr
    assert "carry no ratchet mark" not in verifies[1].stderr
    assert "MARKED ON THIS BRANCH" in second_out and "(held at the baseline commit)" in second_out

    verify_json = run_cli(repo, "verify", "--json", "--no-tighten")
    assert verify_json.returncode == 0, verify_json.stdout + verify_json.stderr
    payload = json.loads(verify_json.stdout)
    assert payload["ok"] is True and payload["unmarked_over_target"] == 0
    added = {(item["path"], item["held_at_baseline"], item["reason"])
             for item in payload["findings"] if item["kind"] == "added_mark"}
    assert added == {("web/esm.mts", True, None), ("native/bounds.hh", True, None)}

    marks_after = (repo / "crapkit-ratchet.tsv").read_text(encoding="utf-8")
    assert "web/base.ts\trouteTs ( a , b , c , d , e )\t7.0000\n" in marks_after
    assert "native/core.cpp\trouteCpp( int a , int b , int c , int d , int e)\t7.0000\n" in marks_after
    assert "web/esm.mts\trouteMts ( a , b , c , d , e )\t7.0000\n" in marks_after
    assert "native/bounds.hh\trouteHeader( int a , int b , int c , int d , int e)\t7.0000\n" in marks_after
    assert "web/route.php" not in marks_after

    # Commit the restamped marks, then opt php into the existing `web` scope: no stamp conflict.
    commit_all(repo, "seed new extensions")
    assert run_cli(repo, "coverage").returncode == 0
    assert run_cli(repo, "verify").returncode == 0

    write(repo, "crapkit.toml", UPGRADE_CONFIG.replace('["typescript"]', '["typescript", "php"]'))
    commit_all(repo, "opt php into web")
    doc_after = run_cli(repo, "doctor")
    assert doc_after.returncode == 0 and "web/route.php" not in (doc_after.stdout + doc_after.stderr)
    assert run_cli(repo, "coverage").returncode == 0
    after_php = run_cli(repo, "verify")
    assert after_php.returncode == 0, after_php.stdout + after_php.stderr
    assert "carry no ratchet mark" in after_php.stderr and "web/route.php" in after_php.stderr


def test_agent_payloads_name_kotlin_csharp_and_mts_files(tmp_path: Path):
    """worklist, next-item and check_config (doctor --visible-only --json) name the
    new Kotlin, C# and .mts files after the 60-second start."""
    kt_cs = tmp_path / "kt_cs"
    kt_cs.mkdir()
    run_git(kt_cs, "init", "-q", "-b", "main")
    write(kt_cs, "app/src/main/kotlin/Router.kt", ROUTER_KT)
    write(kt_cs, "svc/Billing/Invoice.cs", INVOICE_OVER_CS)
    commit_all(kt_cs, "init")
    _printed_start(kt_cs, start_commands())
    commit_all(kt_cs, "adopt")
    assert run_cli(kt_cs, "verify").returncode == 0

    wl = json.loads(run_cli(kt_cs, "worklist", "--json").stdout)
    ni = json.loads(run_cli(kt_cs, "next-item").stdout)
    cfg_check = json.loads(run_cli(kt_cs, "doctor", "--visible-only", "--json").stdout)
    shown = run_cli(kt_cs, "doctor", "--show-files").stdout
    assert {item["path"] for item in wl["active"]} == {
        "app/src/main/kotlin/Router.kt", "svc/Billing/Invoice.cs"}
    assert ni["item"]["path"] in {"app/src/main/kotlin/Router.kt", "svc/Billing/Invoice.cs"}
    assert cfg_check["problems"] == [] and cfg_check["warnings"] == []
    assert "app/src/main/kotlin/Router.kt" in shown and "svc/Billing/Invoice.cs" in shown

    ts_mts = tmp_path / "ts_mts"
    ts_mts.mkdir()
    run_git(ts_mts, "init", "-q", "-b", "main")
    write(ts_mts, "package.json", PACKAGE_JSON)
    write(ts_mts, "src/a.ts", UPGRADE_TS)
    write(ts_mts, "src/b.mts", UPGRADE_MTS)
    commit_all(ts_mts, "init")
    write(ts_mts, "make_cov.py", MAKE_TS_COV)
    init, *rest = start_commands()
    _printed_start(ts_mts, [init])
    toml = ts_mts / "crapkit.toml"
    swapped = re.sub(r'^command = "npm run test .*"$', 'command = "python make_cov.py"',
                     toml.read_text(encoding="utf-8"), count=1, flags=re.M)
    toml.write_text(re.sub(r'^results_artifact = .*\n', "", swapped, count=1, flags=re.M),
                    encoding="utf-8", newline="\n")
    _printed_start(ts_mts, rest)
    commit_all(ts_mts, "adopt")
    assert run_cli(ts_mts, "verify").returncode == 0

    ts_wl = json.loads(run_cli(ts_mts, "worklist", "--json").stdout)
    ts_ni = json.loads(run_cli(ts_mts, "next-item").stdout)
    ts_cfg = json.loads(run_cli(ts_mts, "doctor", "--visible-only", "--json").stdout)
    ts_shown = run_cli(ts_mts, "doctor", "--show-files").stdout
    assert {item["path"] for item in ts_wl["active"]} == {"src/a.ts", "src/b.mts"}
    assert ts_ni["item"]["path"] in {"src/a.ts", "src/b.mts"}
    assert ts_cfg["problems"] == []
    assert "src/a.ts" in ts_shown and "src/b.mts" in ts_shown


def test_no_stale_hand_typed_language_counts_remain():
    """The last hand-typed counts are gone from scoring.py and the cc-only tests."""
    pattern = re.compile(r"\b(?:fourteen|14|fifteen|15)\s+languages\b", re.I)
    for rel in ("src/crapkit/cli/scoring.py", "tests/e2e/test_cc_only_start_e2e.py",
                "tests/unit/test_cc_only_scaffold.py"):
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert not pattern.search(text), f"{rel} still names a hand-typed language count"

