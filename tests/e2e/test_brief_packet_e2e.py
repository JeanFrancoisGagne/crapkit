"""The start-editing packet through the CLI, on a real repo with real git.

Same three-scope fixture the payload tests use: five functions, a stub coverage
artifact with hand-set numbers, and five commits that land alpha and beta
together. Every value asserted here is arithmetic on that fixture, so a packet
field that starts guessing fails rather than drifting.
"""
import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from conftest import cli_runner
from hang_guard import HANG_SECONDS
from repo_templates import copy_of, template

_LADDER = "".join(f"    if a > {i}:\n        r += {i}\n" for i in range(1, 8))

ALPHA = f"def alpha(a, b):\n    r = 0\n{_LADDER}    return r\n# rev 0\n"
GAMMA = f"def gamma(a, b):\n    r = 0\n{_LADDER}    return r\n"

BETA = '''def beta(a, b):
    total = 0
    for x in range(a):
        total += x
    while total > b:
        total -= b
    if total == 0:
        return "zero"
    if total < 0:
        return "negative"
    if total > 100:
        return "big"
    return str(total)


def helper(a):
    if a:
        return 1
    return 0
# rev 0
'''

OK = "def ok(a):\n    return a\n"

MAKE_COV = '''import json

PLAN = {
    "core/alpha.py": {"missing": [4, 6, 16], "functions": {"alpha": [1, 17]}},
    "core/beta.py": {"missing": [4, 8, 14, 18],
                     "functions": {"beta": [1, 13], "helper": [16, 19]}},
    "extra/gamma.py": {"missing": [], "functions": {"gamma": [1, 17]}},
    "clean/ok.py": {"missing": [], "functions": {"ok": [1, 2]}},
}

files = {}
for path, spec in PLAN.items():
    entry = {}
    for name, (start, end) in spec["functions"].items():
        entry[name] = {
            "start_line": start,
            "executed_lines": list(range(start, end + 1)),
            "missing_lines": [],
            "summary": {"covered_lines": end - start + 1,
                        "num_statements": end - start + 1,
                        "num_branches": 2, "covered_branches": 0},
        }
    files[path] = {"functions": entry, "missing_lines": spec["missing"]}

with open("cov.json", "w", encoding="utf-8") as fh:
    json.dump({"meta": {"branch_coverage": True}, "files": files}, fh, sort_keys=True)
'''

CONFIG = """[crapkit]
target = 6
worklist_floor = 5
diff_uncovered_max = 3

[crapkit.scoped_tests]
core = "python -m pytest {files}"

[[scope]]
name = "clean"
paths = ["clean"]
languages = ["python"]

[[scope]]
name = "core"
paths = ["core"]
languages = ["python"]

[[scope]]
name = "extra"
paths = ["extra"]
languages = ["python"]

[[lane]]
name = "py"
command = "python make_cov.py"
artifact = "cov.json"
parser = "coveragepy"
scopes = ["clean", "core", "extra"]
full_suite = false
""" + f"timeout_seconds = {HANG_SECONDS}\n"  # no test here is about the lane's bound


run_cli = cli_runner(timeout=180, encoding="utf-8", errors="replace")


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
                   cwd=repo, check=True, capture_output=True)


def _commit(repo: Path, message: str) -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)


def write(repo: Path, rel: str, text: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _build_repo(repo: Path) -> None:
    for rel, text in (("core/alpha.py", ALPHA), ("core/beta.py", BETA),
                      ("extra/gamma.py", GAMMA), ("clean/ok.py", OK),
                      ("make_cov.py", MAKE_COV), ("crapkit.toml", CONFIG)):
        write(repo, rel, text)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True,
                   capture_output=True)
    _git(repo, "config", "core.autocrlf", "false")
    _commit(repo, "init")
    for rev in range(1, 6):
        write(repo, "core/alpha.py", ALPHA.replace("# rev 0", f"# rev {rev}"))
        write(repo, "core/beta.py", BETA.replace("# rev 0", f"# rev {rev}"))
        _commit(repo, f"rev {rev}")
    assert run_cli(repo, "coverage", "--json").returncode == 0


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    """This test's copy of the tree its worker built once."""
    built = template(tmp_path, "brief-packet", _build_repo)
    return copy_of(built, tmp_path)


def brief(repo: Path, *args: str) -> dict:
    res = run_cli(repo, "brief", *args, "--json")
    assert res.returncode == 0, res.stdout + res.stderr
    return json.loads(res.stdout)


# --- the packet fields ----------------------------------------------------------

def test_the_packet_carries_the_functions_own_source(repo: Path):
    out = brief(repo, "core/beta.py", "helper")

    assert out["source"] == "def helper(a):\n    if a:\n        return 1\n    return 0"


def test_the_packet_carries_every_function_in_the_file_not_just_this_one(repo: Path):
    out = brief(repo, "core/beta.py", "helper")

    assert out["file_functions"] == [
        {"function": "beta( a , b )", "start": 1, "end": 13, "ccn": 6, "crap": 42.0,
         "remedy": "add-tests", "occurrence": 1},
        {"function": "helper( a )", "start": 16, "end": 19, "ccn": 2, "crap": 6.0,
         "remedy": "ok", "occurrence": 1},
    ]
    assert out["file_totals"] == {"functions": 2, "over_target": 1, "crap_load": 48.0}, \
        "helper sits exactly at the ceiling of 6, which is not over it"


def test_the_packet_spells_out_the_rule_the_gate_will_apply(repo: Path):
    rule = brief(repo, "core/alpha.py", "alpha")["gate_rule"]

    assert rule["ceiling"] == 6 and rule["diff_uncovered_max"] == 3
    assert rule["ratchet_mark"] is None and rule["mark_age_days"] is None
    assert "changed functions only" in rule["binds"]


def test_a_marked_function_reports_the_mark_and_how_long_it_has_stood(repo: Path):
    assert run_cli(repo, "ratchet", "seed").returncode == 0
    _commit(repo, "seed the ratchet")
    assert run_cli(repo, "coverage", "--json").returncode == 0

    rule = brief(repo, "core/alpha.py", "alpha")["gate_rule"]

    assert rule["ratchet_mark"] == 72.0
    assert rule["mark_age_days"] == 0, "the mark entered on the newest commit in its history"


def test_the_packet_names_the_lane_that_measures_the_scope(repo: Path):
    """The lane as declared, and since 0.9.0 its line verdict: the lane just ran."""
    assert brief(repo, "core/alpha.py", "alpha")["lane"] == {
        "name": "py", "command": "python make_cov.py", "artifact": "cov.json",
        "parser": "coveragepy", "cwd": "", "env": {}, "timeout_seconds": HANG_SECONDS,
        "fresh": True, "changed": [], "git_error": None, "state": "fresh"}


def test_the_packet_carries_the_commands_to_run_next(repo: Path):
    out = brief(repo, "core/alpha.py", "alpha")

    assert out["commands"] == {
        "gate": "crapkit rescore core/alpha.py --gate",
        "scoped_tests": 'crapkit test-scoped core/alpha.py',
        "step_coverage": None,
        "verify": "crapkit verify",
        "refresh": "crapkit coverage --reuse-unchanged",
        "refresh_writes_run": True,
    }


def test_step_coverage_command_follows_each_scopes_template_in_brief_batch_and_mcp(repo: Path):
    """Two scopes: core has a [crapkit.step_coverage] template and extra does not.
    brief --json, brief --batch and MCP get_function_brief each follow the packet's
    own scope, with no step_coverage_note key."""
    assert brief(repo, "core/alpha.py", "alpha")["commands"]["step_coverage"] is None
    assert "step_coverage_note" not in brief(repo, "core/alpha.py", "alpha")["commands"]

    toml = repo / "crapkit.toml"
    toml.write_text(
        toml.read_text(encoding="utf-8") + '\n[crapkit.step_coverage]\ncore = "python make_cov.py"\n',
        encoding="utf-8", newline="\n",
    )

    core_brief = brief(repo, "core/alpha.py", "alpha")
    extra_brief = brief(repo, "extra/gamma.py", "gamma")
    assert core_brief["commands"]["step_coverage"] == "crapkit step-coverage core/alpha.py"
    assert extra_brief["commands"]["step_coverage"] is None
    assert "step_coverage_note" not in extra_brief["commands"]

    batched = json.loads(run_cli(repo, "brief", "--batch", "3", "--json").stdout)
    by_path = {p["path"]: p["commands"]["step_coverage"] for p in batched["packets"]}
    assert by_path == {
        "core/alpha.py": "crapkit step-coverage core/alpha.py",
        "extra/gamma.py": None,
        "core/beta.py": "crapkit step-coverage core/beta.py",
    }

    mcp_core, mcp_extra = _mcp(
        repo,
        ("get_function_brief", {"path": "core/alpha.py", "name": "alpha"}),
        ("get_function_brief", {"path": "extra/gamma.py", "name": "gamma"}),
    )
    assert mcp_core["commands"]["step_coverage"] == "crapkit step-coverage core/alpha.py"
    assert mcp_extra["commands"]["step_coverage"] is None
    assert "step_coverage_note" not in mcp_extra["commands"]


def test_an_unconfigured_scope_gets_a_null_test_command_and_a_reason(repo: Path):
    out = brief(repo, "extra/gamma.py", "gamma")

    assert out["commands"]["scoped_tests"] is None
    assert "'extra'" in out["commands"]["scoped_tests_note"]


def test_the_packet_names_the_versions_that_produced_the_numbers(repo: Path):
    from crapkit.analyze import ANALYSIS_VERSIONS
    from crapkit.coverage_format import READER_VERSIONS

    versions = brief(repo, "core/alpha.py", "alpha")["versions"]

    assert set(versions) == {"crapkit", "lizard", "analysis_version", "python"}
    assert versions["analysis_version"] == {
        "languages": {"python": ANALYSIS_VERSIONS["python"]},
        "readers": {"coveragepy": READER_VERSIONS["coveragepy"]}}


def test_the_packet_reads_the_signature_off_the_long_name(repo: Path):
    assert brief(repo, "core/alpha.py", "alpha")["params"] == [
        {"name": "a", "type": None}, {"name": "b", "type": None}]


def test_a_function_nobody_claimed_has_no_attempts_and_no_regrowth(repo: Path):
    out = brief(repo, "core/alpha.py", "alpha")

    assert out["attempts"] == []
    assert out["regrowth"]["regrown"] is False
    assert out["regrowth"]["history"] == [[1, 8]], "one run, one point"


def test_a_claim_taken_on_this_function_shows_up_as_an_attempt(repo: Path):
    assert run_cli(repo, "next-item", "--claim").returncode == 0

    (attempt,) = brief(repo, "core/alpha.py", "alpha")["attempts"]

    assert attempt["closed"] is None and attempt["opened"]


def test_coupling_says_which_partner_is_a_test_file(repo: Path):
    out = brief(repo, "core/alpha.py", "alpha")

    assert out["coupling"] == [{"path": "core/beta.py", "support": 6,
                                "confidence": 1.0, "is_test": False}]


def test_coupling_leaves_out_a_partner_git_stopped_tracking(repo: Path):
    """beta.py leaves the index under a new name. Its six shared commits stay in
    the log for a year, and the packet would keep telling a session to open a
    file that is not there."""
    _git(repo, "mv", "core/beta.py", "core/beta2.py")
    _commit(repo, "rename beta")

    assert brief(repo, "core/alpha.py", "alpha")["coupling"] == []


def test_a_twin_reports_whether_it_is_contained(repo: Path):
    (twin,) = brief(repo, "core/alpha.py", "alpha")["duplication_twins"]

    assert twin["path"] == "extra/gamma.py" and twin["similarity"] == 0.9286
    assert twin["contained"] is False, "a flag the dup pass did not raise is not a maybe"


def test_notes_are_null_until_the_config_carries_them(repo: Path):
    assert brief(repo, "core/alpha.py", "alpha")["notes"] == {"repo": None, "scope": None}


def test_a_moved_head_with_unchanged_scored_content_is_not_stale(repo: Path):
    assert brief(repo, "core/alpha.py", "alpha")["stale"] is False

    write(repo, "clean/second.py", "def second(a):\n    return a\n")
    _commit(repo, "move HEAD past the run without changing scored files")

    out = brief(repo, "core/alpha.py", "alpha")
    assert (out["stale"], out["scored_changes"]) == (False, 0)

    write(repo, "core/alpha.py",
          (repo / "core" / "alpha.py").read_text(encoding="utf-8") + "\n# changed\n")
    edited = brief(repo, "core/alpha.py", "alpha")
    assert (edited["stale"], edited["scored_changes"]) == (True, 1)


# --- the fields that were already there ------------------------------------------

def test_every_field_the_brief_published_before_is_unchanged(repo: Path):
    out = brief(repo, "core/alpha.py", "alpha")

    assert out["path"] == "core/alpha.py" and out["function"] == "alpha( a , b )"
    assert out["target"] == 6 and out["ratchet_mark"] is None
    assert out["scored"]["crap"] == 72.0 and out["scored"]["cognitive"] == 7
    assert out["churn"]["commits"] == 6 and out["churn"]["authors"] == 1
    assert out["uncovered_lines"] == [4, 6, 16], "alpha spans 1-17"
    assert out["run_id"] == 1 and len(out["commit"]) == 40


def test_the_text_brief_keeps_its_lines_and_appends_the_new_ones(repo: Path):
    res = run_cli(repo, "brief", "core/alpha.py", "alpha")

    assert res.returncode == 0, res.stdout + res.stderr
    lines = res.stdout.splitlines()
    assert lines[0] == "core/alpha.py:1  alpha( a , b )"
    assert "uncovered lines: 4, 6" in res.stdout
    assert "gate ceiling 6  lane py" in res.stdout
    assert "crap 72.0 vs ceiling 6  -> decompose" in res.stdout, res.stdout
    assert "1 function(s), 1 over ceiling, crap load 72.0" in res.stdout


# --- the start line as a name ----------------------------------------------------

def test_a_bare_start_line_names_the_function_that_opens_there(repo: Path):
    assert brief(repo, "core/beta.py", "16")["function"] == "helper( a )"
    assert brief(repo, "core/beta.py", "1")["function"] == "beta( a , b )"


def test_a_line_no_function_opens_on_says_which_lines_do(repo: Path):
    res = run_cli(repo, "brief", "core/beta.py", "17", "--json")

    assert res.returncode == 1, (res.returncode, res.stdout, res.stderr)
    assert "no function starts at line 17" in res.stderr
    assert "1, 16" in res.stderr
    assert "Traceback" not in res.stderr


SAME_NAME = '''def dup(a):
    if a > 1:
        return 1
    return 0


def dup(a):
    return a
'''


def test_the_start_line_resolves_a_name_two_functions_share(repo: Path):
    write(repo, "core/samename.py", SAME_NAME)
    _commit(repo, "one name, two spans")
    assert run_cli(repo, "coverage", "--json").returncode == 0

    assert brief(repo, "core/samename.py", "7")["scored"]["ccn"] == 1
    assert brief(repo, "core/samename.py", "1")["scored"]["ccn"] == 2


# --- batch mode -------------------------------------------------------------------

def test_a_batch_emits_one_packet_per_queue_item(repo: Path):
    res = run_cli(repo, "brief", "--batch", "2", "--json")

    assert res.returncode == 0, res.stdout + res.stderr
    out = json.loads(res.stdout)
    assert (out["schema"], out["status"], out["exit"]) == (2, "ok", 0) and out["stale"] is False
    assert out["run_id"] == 1 and len(out["commit"]) == 40
    assert [p["function"] for p in out["packets"]] == ["alpha( a , b )", "gamma( a , b )"]


def test_a_batch_packet_is_what_a_single_brief_prints(repo: Path):
    batched = json.loads(run_cli(repo, "brief", "--batch", "1", "--json").stdout)

    single = brief(repo, "core/alpha.py", "alpha")

    assert batched["packets"][0] == {k: v for k, v in single.items() if k not in {"schema", "status", "exit"}}


def test_a_batch_packet_reports_the_twins_its_own_single_brief_reports(repo: Path):
    """Every packet in a batch is scored against ONE shingle index, built while
    the first packet was assembled. gamma is the second item in the queue, so
    its twins come out of an index another function paid for; a single brief
    builds that index for gamma alone. Both must name alpha at the same score."""
    batched = json.loads(run_cli(repo, "brief", "--batch", "3", "--json").stdout)
    packets = {p["path"]: p for p in batched["packets"]}

    twins = packets["extra/gamma.py"]["duplication_twins"]

    assert twins == brief(repo, "extra/gamma.py", "gamma")["duplication_twins"]
    assert [t["path"] for t in twins] == ["core/alpha.py"], "gamma is alpha's copy"


def test_a_batch_stops_at_the_queue_it_has(repo: Path):
    out = json.loads(run_cli(repo, "brief", "--batch", "50", "--json").stdout)

    assert [p["path"] for p in out["packets"]] == [
        "core/alpha.py", "extra/gamma.py", "core/beta.py"], \
        "three actionable rows; clean/ok.py and beta's helper are at their ceiling"


def test_a_batch_of_zero_is_refused(repo: Path):
    res = run_cli(repo, "brief", "--batch", "0", "--json")

    assert res.returncode == 3, (res.returncode, res.stdout, res.stderr)
    assert "--batch" in res.stderr


def test_brief_without_a_function_says_what_it_needs(repo: Path):
    res = run_cli(repo, "brief", "core/alpha.py")

    assert res.returncode == 1, (res.returncode, res.stdout, res.stderr)
    assert "--batch" in res.stderr and "PATH NAME" in res.stderr


def test_the_same_run_produces_the_same_batch_twice(repo: Path):
    first = run_cli(repo, "brief", "--batch", "3", "--json").stdout

    assert run_cli(repo, "brief", "--batch", "3", "--json").stdout == first


# --- next-item gains the same staleness verdict -----------------------------------

def test_next_item_says_whether_its_snapshot_still_describes_scored_content(repo: Path):
    res = run_cli(repo, "next-item")
    assert res.returncode == 0, res.stdout + res.stderr
    assert json.loads(res.stdout)["stale"] is False

    write(repo, "clean/second.py", "def second(a):\n    return a\n")
    _commit(repo, "move HEAD past the run")
    assert json.loads(run_cli(repo, "next-item").stdout)["stale"] is False

    write(repo, "core/alpha.py",
          (repo / "core" / "alpha.py").read_text(encoding="utf-8") + "\n# changed\n")
    assert json.loads(run_cli(repo, "next-item").stdout)["stale"] is True


# --- a mark a signature edit carried: the probe -----------------------------------

PROBE_TOML = """[crapkit]
target = 6

[[scope]]
name = "calc"
paths = ["calc"]
languages = ["python"]
coverage_optional = true
"""
OLD, NEW = "classify( a , b )", "classify( a , b , c = None )"
_BRANCHES = "".join(f"    if a == {n}:\n        return {n}\n" for n in range(6)) + "    return b\n"
SEEDED, SIGNED = "def classify(a, b):\n" + _BRANCHES, "def classify(a, b, c=None):\n" + _BRANCHES
MARKS = "crapkit-ratchet.tsv"
NO_REASON = {"CRAPKIT_OVERRIDE_REASON": None}
SEED_AGE = 40


def _dated_commit(repo: Path, message: str, days_ago: int = 0) -> None:
    """Every change committed, author and committer dated DAYS_AGO: a mark's
    age counts from the commit that brought it in."""
    stamp = f"@{int(time.time()) - days_ago * 86400} +0000"
    env = {**os.environ, "GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp}
    for args in (("add", "-A"), ("commit", "-q", "-m", message)):
        subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args], cwd=repo,
                       env=env, check=True, capture_output=True)


def _ok(repo: Path, *args: str):
    res = run_cli(repo, *args, env_extra=NO_REASON)
    assert res.returncode == 0, res.stdout + res.stderr
    return res


def _signed(repo: Path, source: str) -> Path:
    """The probe: classify seeded at 7.0000 SEED_AGE days ago, then SOURCE, its
    signature edit, committed and measured, before any verify re-keys the mark."""
    for rel, text in (("crapkit.toml", PROBE_TOML), (".gitignore", ".crapkit/\n"),
                      ("calc/grade.py", SEEDED)):
        write(repo, rel, text)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True, capture_output=True)
    _git(repo, "config", "core.autocrlf", "false")
    _dated_commit(repo, "base", SEED_AGE)
    _ok(repo, "coverage")
    _ok(repo, "ratchet", "seed")
    assert f"calc/grade.py\t{OLD}\t7.0000" in (repo / MARKS).read_text(encoding="utf-8")
    _dated_commit(repo, "seed", SEED_AGE)
    write(repo, "calc/grade.py", source)
    _dated_commit(repo, "the signature edit")
    _ok(repo, "coverage")
    return repo


@pytest.fixture()
def probe(tmp_path: Path) -> Path:
    return _signed(tmp_path / "probe", SIGNED)


def _report_age(repo: Path, long_name: str) -> int:
    report = json.loads(_ok(repo, "ratchet", "report", "--json").stdout)
    (age,) = [row["age_days"] for row in report["oldest"] if row["long_name"] == long_name]
    return age


def _explained(repo: Path, name: str = "classify") -> dict:
    """explain's entry for the new signature; the old one keeps its own
    trajectory, and its own key's mark, beside it."""
    payload = json.loads(_ok(repo, "explain", "calc/grade.py", name, "--json").stdout)
    (entry,) = [f for f in payload["functions"] if f["long_name"] == NEW]
    return entry


def test_the_probe_s_brief_reads_the_carried_mark_and_its_age_before_verify(probe):
    out = brief(probe, "calc/grade.py", "classify")
    (line,) = [line for line in (probe / MARKS).read_text(encoding="utf-8").splitlines()
               if line.startswith(f"calc/grade.py\t{OLD}\t")]

    assert (out["function"], out["ratchet_mark"], out["carried_from"]) == (NEW, 7.0, OLD)
    assert out["gate_rule"]["ratchet_mark"] == float(line.split("\t")[2]), "the file's own value"
    assert out["gate_rule"]["mark_age_days"] == _report_age(probe, OLD)


def test_the_re_key_commit_clears_carried_from_and_keeps_the_mark_and_its_age(probe):
    _ok(probe, "verify")
    assert f"calc/grade.py\t{NEW}\t7.0000" in (probe / MARKS).read_text(encoding="utf-8")
    _dated_commit(probe, "re-key the mark")

    out = brief(probe, "calc/grade.py", "classify")

    assert (out["ratchet_mark"], out["carried_from"], out["gate_rule"]["ratchet_mark"]) == (7.0, None, 7.0)
    assert out["gate_rule"]["mark_age_days"] == _report_age(probe, NEW) == SEED_AGE, \
        "the moved event keeps the seed's entry date"


def test_explain_prints_the_carried_mark_brief_prints(probe):
    entry = _explained(probe)

    assert (entry["ratchet_mark"], entry["carried_from"]) == (7.0, OLD)
    assert "ratchet_mark_note" not in entry


def test_the_text_brief_and_explain_name_the_key_the_mark_was_recorded_under(probe):
    told = _ok(probe, "brief", "calc/grade.py", "classify").stdout
    explained = _ok(probe, "explain", "calc/grade.py", "classify").stdout

    assert f"  mark 7.0000 (carried from {OLD})  churn " in told, told
    assert f"  mark: 7.0000 (committed high-water mark) (carried from {OLD})\n" in explained
    assert told.isascii() and explained.isascii()


@pytest.mark.parametrize("name", ["classify", "classify#2"])
def test_twins_left_by_the_edit_carry_no_mark_to_brief_or_explain(tmp_path, name):
    repo = _signed(tmp_path / "twins", SIGNED + "\n\n" + SIGNED)

    out = brief(repo, "calc/grade.py", name)
    entry = _explained(repo, name)

    assert (out["ratchet_mark"], out["carried_from"], out["gate_rule"]["mark_age_days"]) == (None, None, None)
    assert (entry["ratchet_mark"], entry["carried_from"]) == (None, None)


def test_the_worklist_row_shows_the_carried_mark(probe):
    (row,) = [r for r in json.loads(_ok(probe, "worklist", "--json").stdout)["active"]
              if r["path"] == "calc/grade.py"]

    assert (row["function"], row["ratchet_mark"]) == (NEW, 7.0)
    assert "carried_from" not in row, "the worklist adds no field"


def _mcp(repo: Path, *calls: tuple[str, dict]) -> list:
    frames = [{"jsonrpc": "2.0", "id": 1, "method": "initialize",
               "params": {"protocolVersion": "2025-06-18", "capabilities": {}}},
              {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}]
    frames += [{"jsonrpc": "2.0", "id": n, "method": "tools/call",
                "params": {"name": name, "arguments": arguments}}
               for n, (name, arguments) in enumerate(calls, 3)]
    res = run_cli(repo, "mcp", "--repo", str(repo), stdin="".join(json.dumps(f) + "\n" for f in frames))
    assert res.returncode == 0, res.stderr
    replies = {m["id"]: m["result"] for m in map(json.loads, res.stdout.strip().splitlines())}
    assert len(replies[2]["tools"]) == 12
    return [replies[n]["structuredContent"] for n in range(3, 3 + len(calls))]


def test_the_mcp_tools_return_what_the_cli_prints_for_the_carried_mark(probe):
    served, listed = _mcp(probe, ("get_function_brief", {"path": "calc/grade.py", "name": "classify"}),
                          ("list_worklist", {}))

    assert (served["ratchet_mark"], served["carried_from"]) == (7.0, OLD)
    assert served["carried_from"] == brief(probe, "calc/grade.py", "classify")["carried_from"]
    assert [r["ratchet_mark"] for r in listed["active"] if r["function"] == NEW] == [7.0]


def test_unmeasured_cc_only_row_matches_across_next_item_brief_and_mcp(tmp_path):
    """Accuracy Check 2: next-item and brief print the same null cov and null
    est_uncovered_paths (with est_splits unchanged), and MCP structuredContent
    equals CLI JSON; brief text prints 'not measured' and worklist text '-'."""
    repo = tmp_path / "unmeasured-e2e"
    (repo / "opt").mkdir(parents=True)
    (repo / "opt" / "big.py").write_text(ALPHA, encoding="utf-8", newline="\n")
    (repo / ".gitignore").write_text(".crapkit/\n", encoding="utf-8", newline="\n")
    (repo / "crapkit.toml").write_text(
        '[crapkit]\ntarget = 6\nworklist_floor = 5\n\n'
        '[[scope]]\nname = "opt"\npaths = ["opt"]\nlanguages = ["python"]\n'
        'coverage_optional = true\n',
        encoding="utf-8", newline="\n",
    )
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "-c", "commit.gpgsign=false",
                    "commit", "-q", "-m", "init"], cwd=repo, check=True)
    _ok(repo, "coverage")

    cli_next = json.loads(_ok(repo, "next-item").stdout)
    cli_brief = json.loads(_ok(repo, "brief", "opt/big.py", "alpha", "--json").stdout)
    brief_text = _ok(repo, "brief", "opt/big.py", "alpha").stdout
    worklist_text = _ok(repo, "worklist").stdout
    mcp_next, mcp_brief = _mcp(
        repo,
        ("get_next_item", {}),
        ("get_function_brief", {"path": "opt/big.py", "name": "alpha"}),
    )

    assert (cli_next["item"]["cov"], cli_next["item"]["est_uncovered_paths"],
            cli_next["item"]["est_splits"], cli_next["item"]["unmeasured"]) == (None, None, 2, True)
    assert (cli_brief["scored"]["cov"], cli_brief["est_uncovered_paths"],
            cli_brief["est_splits"], cli_brief["unmeasured"]) == (None, None, 2, True)
    assert mcp_next == cli_next
    assert mcp_brief == cli_brief
    assert "cov not measured" in brief_text
    assert "cov    -" in worklist_text
    from crapkit.analyze import ANALYSIS_VERSIONS
    assert cli_brief["versions"]["analysis_version"] == {
        "languages": {"python": ANALYSIS_VERSIONS["python"]}, "readers": {}}


def test_brief_narrows_analysis_version_across_languages_lanes_and_no_lane(tmp_path):
    """Python+coveragepy, TypeScript+istanbul, no-lane and brief --batch 2 --json
    each publish only the language and lane reader that apply to their own row."""
    from crapkit.analyze import ANALYSIS_VERSIONS
    from crapkit.coverage_format import READER_VERSIONS

    root = tmp_path / "polyglot-versions"
    for d in ("py", "web", "orphan"):
        (root / d).mkdir(parents=True)
    (root / "py" / "alpha.py").write_text(ALPHA, encoding="utf-8", newline="\n")
    (root / "orphan" / "lonely.py").write_text(ALPHA, encoding="utf-8", newline="\n")
    ts_body = ("export function knotty(a: number): number {\n  let r = 0;\n"
               + "".join(f"  if (a > {i}) r += {i};\n" for i in range(1, 9))
               + "  return r;\n}\n")
    (root / "web" / "app.ts").write_text(ts_body, encoding="utf-8", newline="\n")
    (root / "make_cov.py").write_text(
        'import json, os, sys\n'
        'py_cov = {"meta": {"branch_coverage": True}, "files": {"py/alpha.py": {\n'
        '  "functions": {"alpha": {"start_line": 1, "executed_lines": [1, 2, 3],\n'
        '    "missing_lines": [], "summary": {"covered_lines": 3, "num_statements": 17,\n'
        '    "num_branches": 2, "covered_branches": 0}}}, "missing_lines": [4, 6]}}}\n'
        'open(".crapkit/cov/py.json", "w", encoding="utf-8").write(json.dumps(py_cov))\n'
        'ts_key = os.path.join(os.getcwd(), "web", "app.ts")\n'
        'ts_cov = {ts_key: {"path": ts_key, "fnMap": {"0": {"name": "knotty",\n'
        '  "decl": {"start": {"line": 1}}, "loc": {"start": {"line": 1}, "end": {"line": 12}}}},\n'
        '  "f": {"0": 1}, "statementMap": {"0": {"start": {"line": 2}, "end": {"line": 2}}},\n'
        '  "s": {"0": 1}, "branchMap": {}, "b": {}}}\n'
        'open(".crapkit/cov/ts.json", "w", encoding="utf-8").write(json.dumps(ts_cov))\n',
        encoding="utf-8", newline="\n",
    )
    (root / ".gitignore").write_text(".crapkit/\n", encoding="utf-8", newline="\n")
    (root / "crapkit.toml").write_text(
        '[crapkit]\ntarget = 6\nworklist_floor = 5\n\n'
        '[[scope]]\nname = "py"\npaths = ["py"]\nlanguages = ["python"]\n\n'
        '[[scope]]\nname = "web"\npaths = ["web"]\nlanguages = ["typescript"]\n\n'
        '[[scope]]\nname = "orphan"\npaths = ["orphan"]\nlanguages = ["python"]\n\n'
        '[[lane]]\nname = "py"\ncommand = "python make_cov.py"\n'
        'artifact = ".crapkit/cov/py.json"\nparser = "coveragepy"\nscopes = ["py"]\n\n'
        '[[lane]]\nname = "ts"\ncommand = "python make_cov.py"\n'
        'artifact = ".crapkit/cov/ts.json"\nparser = "istanbul"\nscopes = ["web"]\n',
        encoding="utf-8", newline="\n",
    )
    (root / ".crapkit" / "cov").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=root, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A"],
                   cwd=root, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "-c", "commit.gpgsign=false",
                    "commit", "-q", "-m", "init"], cwd=root, check=True)
    _ok(root, "coverage")

    py_brief = json.loads(_ok(root, "brief", "py/alpha.py", "alpha", "--json").stdout)
    ts_brief = json.loads(_ok(root, "brief", "web/app.ts", "knotty", "--json").stdout)
    no_lane = json.loads(_ok(root, "brief", "orphan/lonely.py", "alpha", "--json").stdout)
    batch = json.loads(_ok(root, "brief", "--batch", "2", "--json").stdout)

    want_py = {"languages": {"python": ANALYSIS_VERSIONS["python"]},
               "readers": {"coveragepy": READER_VERSIONS["coveragepy"]}}
    want_ts = {"languages": {"typescript": ANALYSIS_VERSIONS["typescript"]},
               "readers": {"istanbul": READER_VERSIONS["istanbul"]}}
    assert py_brief["versions"]["analysis_version"] == want_py
    assert ts_brief["versions"]["analysis_version"] == want_ts
    assert no_lane["versions"]["analysis_version"] == {
        "languages": {"python": ANALYSIS_VERSIONS["python"]}, "readers": {}}
    by_path = {p["path"]: p["versions"]["analysis_version"] for p in batch["packets"]}
    assert by_path == {"py/alpha.py": want_py, "web/app.ts": want_ts}
