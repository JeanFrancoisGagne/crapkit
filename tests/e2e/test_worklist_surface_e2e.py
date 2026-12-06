"""The worklist surface end to end: scope cuts, session claims, and batching.

A four-function repo across two scopes, scored by a stub coverage.py artifact so
the lane is hermetic and every CRAP value in the assertions is hand-computable:
crap = ccn^2 * (1 - cov)^3 + ccn, and the plan file decides cov.
"""
import itertools
import json
import os
import sqlite3
import subprocess
import time
from pathlib import Path

import pytest

from conftest import cli_runner
from repo_templates import copy_of, template, unchanged

MAKE_COV = '''"""Fixture coverage generator: a coverage.py-format artifact from cov_plan.json.

Absent or empty plan means every function reads as untested, which is what an
uncovered fixture wants; a plan entry sets one function's branch counts.
"""
import json
import os

plan = {}
if os.path.isfile("cov_plan.json"):
    with open("cov_plan.json", encoding="utf-8") as fh:
        plan = json.load(fh)

files = {}
for path, fns in plan.items():
    entry = {}
    for name, spec in fns.items():
        entry[name] = {
            "start_line": spec["start"],
            "executed_lines": list(range(spec["start"], spec["end"] + 1)),
            "missing_lines": [],
            "summary": {"covered_lines": spec["end"] - spec["start"] + 1,
                        "num_statements": spec["end"] - spec["start"] + 1,
                        "num_branches": spec["branches"],
                        "covered_branches": spec["covered"]},
        }
    files[path] = {"functions": entry, "missing_lines": []}

with open("cov.json", "w", encoding="utf-8") as fh:
    json.dump({"meta": {"branch_coverage": True}, "files": files}, fh, sort_keys=True)
'''

CONFIG = """[crapkit]
target = 6
worklist_floor = 5

[[scope]]
name = "core"
paths = ["core"]
languages = ["python"]

[[scope]]
name = "extra"
paths = ["extra"]
languages = ["python"]

[[scope]]
name = "empty"
paths = ["empty"]
languages = ["python"]

[[lane]]
name = "py"
command = "python make_cov.py"
artifact = "cov.json"
parser = "coveragepy"
scopes = ["core", "extra", "empty"]
full_suite = false
"""

# (relative path, function, if-count). ccn is 1 + if-count, so the four
# functions score 72, 56, 42 and 30 against a target of 6, all uncovered.
FUNCTIONS = [
    ("core/alpha.py", "alpha", 7),
    ("core/beta.py", "beta", 6),
    ("extra/gamma.py", "gamma", 5),
    ("extra/delta.py", "delta", 4),
]


run_cli = cli_runner(timeout=180)


def _source(name: str, ifs: int) -> str:
    body = "".join(f"    if a > {i}:\n        r += {i}\n" for i in range(1, ifs + 1))
    return f"def {name}(a, b):\n    r = 0\n{body}    return r\n"


def _git(repo: Path, *args: str, env: dict | None = None) -> None:
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
                   cwd=repo, check=True, capture_output=True, env=env)


# One timestamp per commit, a minute apart, starting a day back so the churn
# window holds them all. Six commits inside one wall-clock second are a
# one-timestamp log, which churn._twr weighs 1.0 apiece, and the batch order
# then follows those weights instead of the path order the tests pin.
_CLOCK = itertools.count(int(time.time()) - 86400, 60)


def _commit(repo: Path, message: str) -> None:
    _git(repo, "add", "-A")
    when = f"@{next(_CLOCK)} +0000"
    _git(repo, "commit", "-q", "-m", message,
         env={**os.environ, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when})


def _build_repo(repo: Path) -> None:
    (repo / "core").mkdir()
    (repo / "extra").mkdir()
    for rel, name, ifs in FUNCTIONS:
        (repo / rel).write_text(_source(name, ifs), encoding="utf-8")
    (repo / "make_cov.py").write_text(MAKE_COV, encoding="utf-8")
    (repo / "crapkit.toml").write_text(CONFIG, encoding="utf-8")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True, capture_output=True)
    _commit(repo, "init")


def _unscored(tmp_path: Path) -> Path:
    return template(tmp_path, "worklist-surface", _build_repo)


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    """This test's copy of the tree its worker built once."""
    return copy_of(_unscored(tmp_path), tmp_path)


def _coverage(repo: Path) -> Path:
    res = run_cli(repo, "coverage", "--json")
    assert res.returncode == 0, res.stdout + res.stderr
    return repo


def scored(repo: Path) -> None:
    """One coverage run on `repo`. A repo its test has not touched since the
    fixture copied it is the unscored tree, so it takes the worker's copy of
    that tree with the run already taken. `repo` is the test's tmp_path, which
    is what finds the worker's trees."""
    unscored = _unscored(repo)
    if not unchanged(repo, unscored):
        _coverage(repo)
        return
    built = template(repo, "worklist-surface-scored",
                     lambda staging: _coverage(copy_of(unscored, staging)))
    copy_of(built, repo)


def worklist(repo: Path, *args: str) -> dict:
    res = run_cli(repo, "worklist", "--json", *args)
    assert res.returncode == 0, res.stdout + res.stderr
    return json.loads(res.stdout)


def next_item(repo: Path, *args: str) -> dict:
    res = run_cli(repo, "next-item", *args)
    assert res.returncode == 0, res.stdout + res.stderr
    return json.loads(res.stdout)


def test_worklist_without_a_scope_flag_holds_every_scope(repo: Path):
    scored(repo)
    paths = [e["path"] for e in worklist(repo)["active"]]
    assert sorted(paths) == ["core/alpha.py", "core/beta.py", "extra/delta.py", "extra/gamma.py"]


def test_worklist_scope_flag_cuts_to_the_named_scopes(repo: Path):
    scored(repo)
    assert [e["path"] for e in worklist(repo, "--scope", "core")["active"]] == \
        ["core/alpha.py", "core/beta.py"]
    both = worklist(repo, "--scope", "core", "--scope", "extra")["active"]
    assert sorted(e["path"] for e in both) == \
        ["core/alpha.py", "core/beta.py", "extra/delta.py", "extra/gamma.py"]


def test_worklist_scope_holding_nothing_is_empty_not_everything(repo: Path):
    scored(repo)
    assert worklist(repo, "--scope", "empty")["active"] == []


def test_worklist_scope_nobody_declared_is_a_configuration_error(repo: Path):
    """An empty ranking at exit 0 is what CI reads as a clean pass."""
    scored(repo)
    res = run_cli(repo, "worklist", "--scope", "nope", "--json")

    assert res.returncode == 3, (res.returncode, res.stdout, res.stderr)
    assert "no scope named 'nope'" in res.stderr and "core, extra, empty" in res.stderr
    doc = json.loads(res.stdout)
    error = doc["error"]
    assert (doc["schema"], doc["status"], doc["exit"], error["kind"]) == (
        2, "error", 3, "config"), "under --json the refusal is one object"
    assert "exit" not in error
    assert error["message"] == "no scope named 'nope'; declared: core, extra, empty"


def test_next_item_scope_flag_picks_the_top_of_that_scope(repo: Path):
    scored(repo)
    assert next_item(repo)["item"]["path"] == "core/alpha.py", "crap 72 leads the repo"
    scoped = next_item(repo, "--scope", "extra")
    assert scoped["item"]["path"] == "extra/gamma.py", "crap 42 leads the extra scope"
    assert scoped["item"]["crap"] == 42.0


def test_next_item_scope_and_exclude_compose(repo: Path):
    scored(repo)
    item = next_item(repo, "--scope", "extra", "--exclude", "gamma")["item"]
    assert item["path"] == "extra/delta.py" and item["crap"] == 30.0


def test_next_item_below_floor_count_follows_the_scope_cut(repo: Path):
    # every function is ccn >= 5, so nothing sits below the floor in any scope;
    # a repo-wide count leaking into a scoped queue would say otherwise
    scored(repo)
    out = next_item(repo, "--scope", "empty")
    assert out["empty"] is True
    assert out["reasons"]["below_floor"] == 0


def test_next_item_scope_nobody_declared_is_a_configuration_error(repo: Path):
    """A typo and a declared scope with nothing queued used to produce the same
    payload: `empty: true`, every reason 0, exit 0."""
    scored(repo)
    res = run_cli(repo, "next-item", "--scope", "biling")

    assert res.returncode == 3, (res.returncode, res.stdout, res.stderr)
    assert "no scope named 'biling'" in res.stderr and "core, extra, empty" in res.stderr
    assert res.stdout == ""


def test_a_store_nobody_claimed_in_answers_exactly_as_before(repo: Path):
    scored(repo)
    first = run_cli(repo, "next-item")
    second = run_cli(repo, "next-item")
    assert first.stdout == second.stdout
    assert "skipped_claimed" not in first.stdout, \
        "the claim key is opt-in: no claim taken, no key, byte-identical output"


def test_claiming_the_top_item_hands_the_next_session_the_one_below(repo: Path):
    scored(repo)
    assert next_item(repo, "--claim")["item"]["path"] == "core/alpha.py"
    after = next_item(repo)
    assert after["item"]["path"] == "core/beta.py"
    assert after["skipped_claimed"] == 1


def test_claims_walk_down_the_queue_and_an_all_claimed_queue_says_so(repo: Path):
    scored(repo)
    assert next_item(repo, "--claim")["item"]["path"] == "core/alpha.py"
    assert next_item(repo, "--claim")["item"]["path"] == "core/beta.py"
    pair = next_item(repo, "--claim", "--top", "2")["items"]
    assert [i["path"] for i in pair] == ["extra/gamma.py", "extra/delta.py"]
    out = next_item(repo)
    assert out["empty"] is True and out["skipped_claimed"] == 4


def cover_delta(repo: Path) -> None:
    """delta is ccn 5 spanning lines 1-11; 7 of its 10 branches covered puts it at
    5^2 * (1 - 0.7)^3 + 5 = 5.675, under the target of 6, so its remedy is ok."""
    (repo / "cov_plan.json").write_text(json.dumps(
        {"extra/delta.py": {"delta": {"start": 1, "end": 11, "branches": 10, "covered": 7}}}),
        encoding="utf-8")


def claims(repo: Path, *args: str) -> dict:
    res = run_cli(repo, "claims", "--json", *args)
    assert res.returncode == 0, res.stdout + res.stderr
    return json.loads(res.stdout)


def test_verify_releases_the_claim_on_a_function_back_under_target(repo: Path):
    scored(repo)
    held = next_item(repo, "--scope", "extra", "--exclude", "gamma", "--claim")["item"]
    assert held["path"] == "extra/delta.py"
    assert next_item(repo, "--scope", "extra", "--exclude", "gamma")["skipped_claimed"] == 1

    cover_delta(repo)
    res = run_cli(repo, "verify", "--json")
    assert res.returncode == 0, res.stdout + res.stderr

    out = next_item(repo, "--scope", "extra", "--exclude", "gamma")
    assert "skipped_claimed" not in out, "the claim outlived its reason to exist"
    assert out["reasons"]["all_remaining_at_or_under_target"] == 1, \
        "delta is back in the ranking; it is just done"


def test_a_queue_whose_every_candidate_sits_at_target_is_empty(repo: Path):
    cover_delta(repo)
    scored(repo)

    out = next_item(repo, "--scope", "extra", "--exclude", "gamma")

    assert out["empty"] is True, "remedy ok on every candidate: an agent loop must stop"
    assert out["reasons"]["all_remaining_at_or_under_target"] == 1
    assert "item" not in out


def test_one_actionable_candidate_keeps_the_queue_answering(repo: Path):
    cover_delta(repo)
    scored(repo)

    out = next_item(repo, "--scope", "extra")

    assert out["empty"] is False
    assert out["item"]["path"] == "extra/gamma.py" and out["item"]["remedy"] == "add-tests"


def test_a_finished_queue_hands_nothing_out_so_claiming_it_hides_nothing(repo: Path):
    cover_delta(repo)
    scored(repo)

    assert next_item(repo, "--scope", "extra", "--exclude", "gamma", "--claim")["empty"] is True

    assert claims(repo)["claims"] == [], "there was nothing to hand out, so nothing was claimed"


def test_claims_lists_what_a_claiming_session_holds(repo: Path):
    scored(repo)
    next_item(repo, "--claim")

    (held,) = claims(repo)["claims"]

    assert held["path"] == "core/alpha.py" and held["long_name"] == "alpha( a , b )"
    assert held["commit"] and held["created_at"]


def test_releasing_a_claim_hands_the_item_back_to_the_queue(repo: Path):
    scored(repo)
    assert next_item(repo, "--claim")["item"]["path"] == "core/alpha.py"
    assert next_item(repo)["item"]["path"] == "core/beta.py"

    res = run_cli(repo, "claims", "release", "core/alpha.py", "alpha( a , b )")
    assert res.returncode == 0, res.stdout + res.stderr

    out = next_item(repo)
    assert out["item"]["path"] == "core/alpha.py"
    assert "skipped_claimed" not in out
    assert claims(repo)["claims"] == []


def test_release_takes_the_bare_name_as_well_as_the_printed_one(repo: Path):
    scored(repo)
    next_item(repo, "--claim")

    res = run_cli(repo, "claims", "release", "core/alpha.py", "alpha")

    assert res.returncode == 0, res.stdout + res.stderr
    assert claims(repo)["claims"] == []


def test_release_all_empties_the_claim_table(repo: Path):
    scored(repo)
    next_item(repo, "--claim", "--top", "3")
    assert len(claims(repo)["claims"]) == 3

    res = run_cli(repo, "claims", "release", "--all")

    assert res.returncode == 0, res.stdout + res.stderr
    assert claims(repo)["claims"] == []
    assert next_item(repo)["item"]["path"] == "core/alpha.py"


def test_releasing_a_claim_nobody_holds_says_what_is_held(repo: Path):
    scored(repo)
    next_item(repo, "--claim")

    res = run_cli(repo, "claims", "release", "core/beta.py", "beta")

    assert res.returncode == 1, (res.returncode, res.stdout, res.stderr)
    assert "core/alpha.py" in res.stderr and "Traceback" not in res.stderr


def test_release_without_a_path_and_name_says_what_it_needs(repo: Path):
    scored(repo)

    res = run_cli(repo, "claims", "release")

    assert res.returncode == 1, (res.returncode, res.stdout, res.stderr)
    assert "PATH NAME" in res.stderr and "--all" in res.stderr


def test_claims_without_json_prints_the_open_claims(repo: Path):
    scored(repo)
    next_item(repo, "--claim")

    res = run_cli(repo, "claims")

    assert res.returncode == 0, res.stdout + res.stderr
    assert "1 open claim(s)" in res.stdout
    assert "core/alpha.py" in res.stdout and "alpha( a , b )" in res.stdout


def test_verify_keeps_the_claim_on_a_function_still_over_target(repo: Path):
    scored(repo)
    assert next_item(repo, "--claim")["item"]["path"] == "core/alpha.py"
    assert run_cli(repo, "verify", "--json").returncode == 0
    assert next_item(repo)["item"]["path"] == "core/beta.py", \
        "alpha still scores 72; nothing about a passing verify fixed it"


def backdate_claims(repo: Path, when: str) -> None:
    conn = sqlite3.connect(repo / ".crapkit" / "crap.sqlite")
    conn.execute("UPDATE attempts SET created_at = ?", (when,))
    conn.commit()
    conn.close()


def test_runs_prune_drops_claims_older_than_the_runs_it_keeps(repo: Path):
    scored(repo)
    assert next_item(repo, "--claim")["item"]["path"] == "core/alpha.py"
    backdate_claims(repo, "2000-01-01T00:00:00Z")

    res = run_cli(repo, "runs", "prune", "--keep", "1")
    assert res.returncode == 0, res.stdout + res.stderr

    out = next_item(repo)
    assert out["item"]["path"] == "core/alpha.py"
    assert "skipped_claimed" not in out


def couple(repo: Path) -> None:
    """Five commits touching core/alpha.py and core/beta.py together, which with
    the initial commit is support 6 at confidence 1.0 for that pair alone."""
    for i in range(5):
        for rel in ("core/alpha.py", "core/beta.py"):
            with (repo / rel).open("a", encoding="utf-8") as fh:
                fh.write(f"# touch {i}\n")
        _commit(repo, f"touch {i}")


def batches(repo: Path, count: str, *args: str) -> list[dict]:
    res = run_cli(repo, "worklist", "--batches", count, "--json", *args)
    assert res.returncode == 0, res.stdout + res.stderr
    return json.loads(res.stdout)["batches"]


def test_batches_hold_co_changing_files_together_and_share_no_file(repo: Path):
    couple(repo)
    scored(repo)
    out = batches(repo, "2")
    assert [b["files"] for b in out] == [["core/alpha.py", "core/beta.py"],
                                         ["extra/delta.py", "extra/gamma.py"]]
    seen = [f for b in out for f in b["files"]]
    assert len(seen) == len(set(seen)), "a shared file is a worktree collision"


def test_a_batch_carries_whole_worklist_entries(repo: Path):
    couple(repo)
    scored(repo)
    first = batches(repo, "2")[0]["entries"][0]
    assert first["path"] == "core/alpha.py"
    assert first["function"] == "alpha( a , b )"
    assert first["ccn"] == 8
    assert {"scope", "start", "end", "commits", "authors", "risk"} <= set(first)


def test_the_same_store_and_history_split_the_same_way_every_time(repo: Path):
    couple(repo)
    scored(repo)
    first = run_cli(repo, "worklist", "--batches", "3", "--json")
    second = run_cli(repo, "worklist", "--batches", "3", "--json")
    assert first.returncode == 0, first.stdout + first.stderr
    assert first.stdout == second.stdout


def test_more_batches_than_units_returns_one_per_unit(repo: Path):
    couple(repo)
    scored(repo)
    assert [b["files"] for b in batches(repo, "9")] == [
        ["core/alpha.py", "core/beta.py"], ["extra/delta.py"], ["extra/gamma.py"]]


def test_batching_composes_with_the_scope_cut(repo: Path):
    couple(repo)
    scored(repo)
    assert [b["files"] for b in batches(repo, "2", "--scope", "extra")] == [
        ["extra/delta.py"], ["extra/gamma.py"]]


def test_batches_are_added_to_the_worklist_payload_not_swapped_for_it(repo: Path):
    couple(repo)
    scored(repo)

    plain = worklist(repo)
    batched = worklist(repo, "--batches", "2")

    assert {k: v for k, v in batched.items() if k != "batches"} == plain, \
        "an agent reading active[] or stale off a batched call must not get a KeyError"
    assert [b["files"] for b in batched["batches"]] == [["core/alpha.py", "core/beta.py"],
                                                        ["extra/delta.py", "extra/gamma.py"]]


def test_the_plain_worklist_payload_carries_no_batches_key(repo: Path):
    scored(repo)

    assert "batches" not in worklist(repo)


def test_a_batch_count_below_one_is_a_config_error_not_a_traceback(repo: Path):
    scored(repo)
    res = run_cli(repo, "worklist", "--batches", "0", "--json")
    assert res.returncode == 3, (res.returncode, res.stdout, res.stderr)
    assert "batches" in res.stderr and "Traceback" not in res.stderr


def test_batches_without_json_print_one_line_each(repo: Path):
    couple(repo)
    scored(repo)
    res = run_cli(repo, "worklist", "--batches", "2")
    assert res.returncode == 0, res.stdout + res.stderr
    lines = [line for line in res.stdout.splitlines() if line.startswith("batch ")]
    assert len(lines) == 2 and "core/alpha.py" in lines[0]


def test_worklist_prefers_the_newest_scored_run_over_a_later_inventory(repo: Path):
    """Round-7 audit: worklist's own error told a stranger to run `inventory`,
    which then blinded the markers and split the two views onto different runs."""
    scored(repo)
    assert run_cli(repo, "inventory").returncode == 0

    wl = worklist(repo, "--json")
    ni = json.loads(run_cli(repo, "next-item").stdout)
    assert wl["run_id"] == ni["run_id"], "the two views must describe one run"
    assert all(e.get("flag") is not None for e in wl["active"]), "markers survive"


def test_worklist_with_no_runs_names_coverage_first(repo: Path):
    res = run_cli(repo, "worklist")
    assert res.returncode == 1
    out = res.stdout + res.stderr
    assert "crapkit coverage" in out


# --- the number on the row ---------------------------------------------------

def worklist_lines(repo: Path, *args: str) -> tuple[str, list[str]]:
    res = run_cli(repo, "worklist", *args)
    assert res.returncode == 0, res.stdout + res.stderr
    lines = res.stdout.splitlines()
    return lines[0], [ln for ln in lines[1:] if ln.startswith("  risk")]


def test_every_worklist_row_carries_the_crap_score_and_the_coverage(repo: Path):
    """The ranking view of a CRAP scorer printed risk, ccn and churn and never
    the score; a reader had to run `explain` per row to see it."""
    scored(repo)
    by_path = {e["path"]: e for e in worklist(repo)["active"]}

    assert (by_path["core/alpha.py"]["crap"], by_path["core/alpha.py"]["cov"]) == (72.0, 0.0)
    assert (by_path["extra/delta.py"]["crap"], by_path["extra/delta.py"]["cov"]) == (30.0, 0.0)


def test_the_printed_row_shows_the_score_and_the_coverage(repo: Path):
    scored(repo)
    _, rows = worklist_lines(repo)

    assert "crap    72.0  cov   0%" in rows[0], rows[0]
    assert " std)" not in rows[0] and " w " not in rows[0], "JSON keeps ccn_std and weight"
    assert rows[0].endswith("core/alpha.py:1  alpha( a , b )"), rows[0]


# A scope that asks for no coverage: its rows score crap = ccn, flag cc-only.
PLAIN_SCOPE = """
[[scope]]
name = "plain"
paths = ["plain"]
languages = ["python"]
coverage_optional = true
"""


def test_a_cc_only_row_prints_a_dash_where_no_coverage_was_measured(repo: Path):
    """brief said `cov not measured` for a cc-only function while the worklist
    row printed `cov   0%` beside the cc-only crap of 7.0, which is ccn, not
    the 0% formula's 56.0."""
    (repo / "plain").mkdir()
    (repo / "plain" / "eps.py").write_text(_source("eps", 6), encoding="utf-8")
    with (repo / "crapkit.toml").open("a", encoding="utf-8") as fh:
        fh.write(PLAIN_SCOPE)
    _commit(repo, "a cc-only scope")
    scored(repo)
    _, rows = worklist_lines(repo)
    plain = next(row for row in rows if "  plain/eps.py:1  " in row)
    alpha = next(row for row in rows if "  core/alpha.py:1  " in row)

    assert "crap     7.0  cov    -  " in plain, plain
    assert "crap    72.0  cov   0%  " in alpha, "a lane measured this 0%"
    brief = run_cli(repo, "brief", "plain/eps.py", "eps")
    assert brief.returncode == 0, brief.stdout + brief.stderr
    assert "cov not measured" in brief.stdout, brief.stdout


def test_the_header_says_how_many_active_rows_the_cap_hid(repo: Path):
    """`50 active` on a repo with 3,980 admitted rows read as 50 in total."""
    scored(repo)
    header, rows = worklist_lines(repo, "--top", "1")

    assert header.endswith(" 1 of 4 active (--top 1), 0 dormant"), header
    assert len(rows) == 1
    header, _ = worklist_lines(repo)
    assert header.endswith(" 4 of 4 active (worklist_top 50), 0 dormant"), header


def test_the_json_carries_the_active_total_beside_the_capped_list(repo: Path):
    scored(repo)
    out = worklist(repo, "--top", "1")

    assert out["active_total"] == 4 and len(out["active"]) == 1
    assert out["dormant_count"] == 0


# --- the committed mark on the row --------------------------------------------

def seed(repo: Path) -> None:
    res = run_cli(repo, "ratchet", "seed")
    assert res.returncode == 0, res.stdout + res.stderr


def test_every_row_carries_its_ratchet_mark_once_the_repo_signs_for_one(repo: Path):
    """An untouched marked function and the PR's own new function looked the
    same in the comment's table; the row now says which is accepted debt."""
    scored(repo)
    assert {e["ratchet_mark"] for e in worklist(repo)["active"]} == {None}, "no marks file yet"

    seed(repo)

    by_path = {e["path"]: e["ratchet_mark"] for e in worklist(repo)["active"]}
    assert by_path == {"core/alpha.py": 72.0, "core/beta.py": 56.0,
                       "extra/gamma.py": 42.0, "extra/delta.py": 30.0}


def _twins(ifs_first: int, ifs_second: int) -> str:
    """Two functions named `twin` in one file: the ratchet keys the second one
    `twin( a )#2`, and the first keeps the bare name."""
    return _source("twin", ifs_first) + "\n\n" + _source("twin", ifs_second)


def test_twins_carry_their_own_marks_and_never_each_others(repo: Path):
    (repo / "core" / "twins.py").write_text(_twins(6, 7), encoding="utf-8")
    _commit(repo, "twins")
    scored(repo)
    seed(repo)

    twins = {e["start"]: e for e in worklist(repo)["active"] if e["path"] == "core/twins.py"}

    assert {s: e["ratchet_mark"] for s, e in twins.items()} == {1: 56.0, 18: 72.0}, twins
    assert {s: e["crap"] for s, e in twins.items()} == {1: 56.0, 18: 72.0},         "each twin prints its own score, never the worse sibling's"


# --- a one-commit repository ---------------------------------------------------

def test_a_one_commit_repo_ranks_by_complexity_instead_of_risk_zero(repo: Path):
    """Every row read `risk 0.0` with `weight 0.0` and `commits 1`, and the
    tool promises a queue ordered by ccn times recency-weighted churn, so an
    agent read ccn 8 at risk 0.0 as no risk."""
    scored(repo)
    active = worklist(repo)["active"]

    assert [e["risk"] for e in active] == [8.0, 7.0, 6.0, 5.0]
    assert {e["weight"] for e in active} == {1.0}
    _, rows = worklist_lines(repo)
    assert rows[0].startswith("  risk      8.0  ccn   8"), rows[0]
