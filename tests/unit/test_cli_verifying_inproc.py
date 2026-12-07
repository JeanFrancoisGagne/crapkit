"""`verify`, `test-scoped` and `hook-precommit` driven in-process over a tmp repo.

verify assembles a verdict out of parts that were each unit-tested one layer down
— pick_baseline, unstable_marks, stamp_conflict, closable_claims, evaluate — and
the assembly itself was reached only from tests/e2e, at a process per case. That
left 33 of the file's 49 functions with no unit test at all, the exit-code map
included.

`main(argv)` is the same entry point `python -m crapkit` uses. Everything here is
asserted through it: exit code, stdout, stderr, and what the store and the marks
file hold afterwards.
"""
import json
import sys
from pathlib import Path

from cli_inproc_repo import (add_knotty, commit_all, git, istanbul,  # noqa: F401
                             repo, seed_artifacts, template_repo)
from stamps import running_in, single_number

import pytest

from crapkit import config
from crapkit.analyze import ANALYSIS_VERSIONS
from crapkit.cli.verifying import _verify_exit_code
from crapkit.cli import main
from crapkit.cli import verifying
from crapkit.invocation import _self
from crapkit.ratchet import MetricStamp, RatchetEntry, dump_ratchet, read_stamp
from crapkit.store import SnapshotStore
from crapkit.verify import GateViolation, RatchetRegression, Verdict, parse_baseline_tsv

MARKS = "crapkit-ratchet.tsv"


def run(argv: list[str], repo, capsys) -> tuple[int, str, str]:
    """The command at its public seam: exit code, stdout, stderr."""
    code = main([*argv, "--repo", str(repo)])
    out = capsys.readouterr()
    return code, out.out, out.err


def found(payload: dict, kind: str) -> list[dict]:
    """verify --json's findings items of one kind."""
    return [item for item in payload["findings"] if item["kind"] == kind]


def new_failure_ids(payload: dict) -> list[str]:
    """The test ids of verify --json's new_failure items."""
    return [item["test"] for item in found(payload, "new_failure")]


def store_of(repo) -> SnapshotStore:
    return SnapshotStore(repo / ".crapkit" / "crap.sqlite")


def head(repo) -> str:
    return git(repo, "rev-parse", "HEAD").strip()


def write_marks(repo, *entries: tuple[str, str, float], stamp: MetricStamp | None = None,
                key_version: int = 0) -> None:
    (repo / MARKS).write_text(
        dump_ratchet([RatchetEntry(*e) for e in entries], file_name=MARKS,
                     stamp=running_in(repo) if stamp is None else stamp, key_version=key_version),
        encoding="utf-8", newline="\n")


@pytest.fixture()
def baselined(repo, capsys):
    """A repo carrying one trusted coverage run at HEAD, which is what verify
    measures against."""
    seed_artifacts(repo)
    assert main(["coverage", "--reuse-artifacts", "--repo", str(repo)]) == 0
    capsys.readouterr()
    return repo


# --- the exit-code map --------------------------------------------------------
#
# Five codes, and their ORDER is the contract: a caller reading exit 8 has to be
# able to conclude there was no gate violation and no regression.

def verdict(**kw) -> Verdict:
    return Verdict(**{"ok": False, "gate_violations": [], "ratchet_regressions": [],
                      "new_failures": [], "dirty_failures": [], **kw})


GATE = GateViolation("src/a.ts", "f ( x )", 3, 9, 0.5, 84.0, "decompose")
ROSE = RatchetRegression("src/a.ts", "g ( y )", 4.0, 9.0)


def test_a_clean_verdict_exits_0():
    assert _verify_exit_code(verdict(ok=True)) == 0


def test_a_gate_violation_outranks_every_other_finding():
    from crapkit.verify import UncoveredViolation

    assert _verify_exit_code(verdict(gate_violations=[GATE], ratchet_regressions=[ROSE],
                                     new_failures=["t::a"],
                                     uncovered_violations=(UncoveredViolation("src/a.py", 1),))) == 6


def test_a_ratchet_regression_outranks_a_new_failure():
    assert _verify_exit_code(verdict(ratchet_regressions=[ROSE], new_failures=["t::a"])) == 7


def test_a_new_failure_alone_is_8():
    assert _verify_exit_code(verdict(new_failures=["t::a"])) == 8


def test_the_diff_coverage_breach_is_9_and_never_hides_a_finding():
    from crapkit.verify import UncoveredViolation

    uncovered = (UncoveredViolation("src/a.py", 1),)
    assert _verify_exit_code(verdict(uncovered_violations=uncovered)) == 9
    assert _verify_exit_code(verdict(new_failures=["t::a"], uncovered_violations=uncovered)) == 8


# --- which run the verdict is measured against --------------------------------

def test_verify_with_no_snapshot_says_which_command_makes_one(repo, capsys):
    code, _, err = run(["verify"], repo, capsys)

    assert code == 1
    assert "no baseline snapshot" in err and "crapkit coverage" in err, err


def test_an_inventory_run_is_no_baseline_and_the_refusal_says_why(repo, capsys):
    run(["inventory"], repo, capsys)

    code, _, err = run(["verify"], repo, capsys)

    assert code == 1
    assert "no trusted scored baseline" in err, err
    assert "failed verifies and hook runs never serve as baselines" in err


def test_naming_a_run_that_is_not_trusted_is_refused(baselined, capsys):
    """The refusal is about the run that was named, not about an empty store.

    Run 1 is trusted here, so "no trusted scored baseline, run `crapkit
    coverage` first" would be false in its first clause and expensive in its
    remedy (#27): the answer is `--baseline 1`, and the line says so.
    """
    code, _, err = run(["verify", "--reuse-artifacts", "--baseline", "99"], baselined, capsys)

    assert code == 1
    assert "no run 99 in the store" in err, err
    assert "trusted runs: 1" in err, err

    assert main(["inventory", "--repo", str(baselined)]) == 0
    capsys.readouterr()
    code, _, err = run(["verify", "--reuse-artifacts", "--baseline", "2"], baselined, capsys)

    assert code == 1
    assert "run 2 is an inventory run" in err, err
    assert "--baseline 1" in err, err


def test_naming_the_baseline_run_by_id_accepts_it(baselined, capsys):
    code, out, _ = run(["verify", "--reuse-artifacts", "--baseline", "1", "--json"],
                       baselined, capsys)

    assert code == 0
    assert json.loads(out)["baseline_run"] == 1


def test_a_run_taken_after_a_failed_verify_is_named_and_stepped_over(baselined, capsys):
    """The taint rule at the command. A `coverage` run between a failed verify
    and its fix would move the comparison point past the findings, so the
    baseline stays behind it and one stderr line says so."""
    store = store_of(baselined)
    failed = store.write_run(commit=head(baselined), tool_versions={}, rows=[],
                             lanes={"unit": {}}, kind="verify")
    store.set_verdict_ok(failed, False, findings=3)
    skipped = store.write_run(commit=head(baselined), tool_versions={}, rows=[],
                              lanes={"unit": {}}, kind="coverage")

    code, out, err = run(["verify", "--reuse-artifacts", "--json"], baselined, capsys)

    assert code == 0
    assert f"run {skipped} is not the baseline" in err, err
    assert f"verify run {failed} FAILED with 3 finding(s)" in err, err
    assert json.loads(out)["baseline_run"] == 1


def test_a_baseline_commit_history_rewrote_away_is_refused(baselined, capsys):
    """An amend or a rebase leaves the baseline run pointing at a commit that is
    no longer an ancestor, and every diff measured from it is a fiction."""
    git(baselined, "-c", "user.email=t@example.com", "-c", "user.name=t",
        "-c", "commit.gpgsign=false", "commit", "-q", "--amend", "-m", "reworded")

    code, _, err = run(["verify", "--reuse-artifacts"], baselined, capsys)

    assert code == 4
    assert "is not an ancestor of HEAD" in err, err
    assert "rewrote history" in err and "shallow" not in err, err


def test_a_shallow_clone_missing_the_baseline_commit_is_named_as_such(baselined, capsys, tmp_path):
    """actions/checkout clones one commit by default. The commit the portable
    baseline names is not in that clone at all, and blaming a rewrite sent the
    platform engineer after a fresh baseline when the fix was a deeper fetch.
    Same exit 4; a different sentence."""
    run(["verify", "--reuse-artifacts", "--emit-baseline", "crapkit-baseline.tsv"],
        baselined, capsys)
    commit_all(baselined, "carry the baseline")
    clone = tmp_path / "shallow"
    git(baselined, "clone", "-q", "--depth", "1", "--no-local", str(baselined), str(clone))

    code, _, err = run(["verify", "--reuse-artifacts", "--baseline-tsv", "crapkit-baseline.tsv"],
                       clone, capsys)

    assert code == 4
    assert ("is not an ancestor of HEAD in this shallow clone, which does not hold it; "
            "set fetch-depth: 0 on the checkout or run git fetch --unshallow") in err, err
    assert "rewrote history" not in err


# --- the portable baseline file -----------------------------------------------

def test_a_baseline_written_out_reads_back_in(baselined, capsys):
    """The clone whose .crapkit/ is gitignored: the baseline travels as a file
    the repo carries. It holds no lane provenance, so `baseline_run` is null."""
    code, _, _ = run(["verify", "--reuse-artifacts", "--emit-baseline", ".crapkit/base.tsv"],
                     baselined, capsys)
    assert code == 0
    assert (baselined / ".crapkit" / "base.tsv").is_file()

    again, out, _ = run(["verify", "--reuse-artifacts", "--json",
                         "--baseline-tsv", ".crapkit/base.tsv"], baselined, capsys)
    payload = json.loads(out)

    assert again == 0
    assert payload["baseline_run"] is None
    assert payload["baseline_commit"] == head(baselined)


@pytest.fixture()
def failing_record(repo, capsys):
    """A trusted run whose one test fails, written out as .crapkit/base.tsv by
    a verify that measured against it."""
    seed_artifacts(repo)
    _junit(repo, failing=True)
    _results_artifact(repo)
    assert main(["coverage", "--reuse-artifacts", "--repo", str(repo)]) == 0
    capsys.readouterr()
    code, _, _ = run(["verify", "--reuse-artifacts", "--emit-baseline", ".crapkit/base.tsv"],
                     repo, capsys)
    assert code == 0
    return repo


def test_a_failure_the_baseline_had_is_forgiven_under_its_portable_record(failing_record, capsys):
    """README exit 8: failures the baseline already had do not count. The store
    baseline forgave a test that failed at the baseline run while the record of
    that same run counted it as new, so a repo with one known-failing test failed
    every PR job on the documented --baseline-tsv recipe."""
    code, out, _ = run(["verify", "--reuse-artifacts", "--json",
                        "--baseline-tsv", ".crapkit/base.tsv"], failing_record, capsys)
    payload = json.loads(out)

    assert code == 0, payload
    assert new_failure_ids(payload) == []
    assert payload["forgiven_failures"] == ["src/app.test.ts::renders"]


def _drop_results_field(record) -> None:
    """The record as crapkit 0.8.0 and older wrote it: a stamp with no results=."""
    stamp, _, body = record.read_bytes().decode("utf-8").partition("\n")
    kept = " ".join(part for part in stamp.split(" ") if not part.startswith("results="))
    record.write_bytes(f"{kept}\n{body}".encode("utf-8"))


def _named_failures(record: bytes) -> list[str]:
    lanes = parse_baseline_tsv(record.decode("utf-8")).lanes
    return [test for lane in lanes.values() for test in lane.get("failures", [])]


def test_a_record_that_cannot_name_its_failures_says_why_a_failure_reads_as_new(
        failing_record, capsys, monkeypatch):
    """An older record forgives nothing, which is what it always did, and the
    line says why a failure that run already had reads as new."""
    monkeypatch.setattr(sys, "argv", ["/usr/local/bin/crapkit", "verify"])
    _drop_results_field(failing_record / ".crapkit" / "base.tsv")

    code, out, err = run(["verify", "--reuse-artifacts", "--baseline-tsv", ".crapkit/base.tsv"],
                         failing_record, capsys)

    assert code == 8
    assert "NEW FAILURE  src/app.test.ts::renders" in out, out
    assert ("warning: the baseline file .crapkit/base.tsv holds no test results, so every "
            "test failure counts as new and no suite size is compared; write it again with "
            f"`{_self()} verify --emit-baseline .crapkit/base.tsv` to carry them") in err, err


def test_a_record_that_cannot_name_its_failures_passes_a_green_suite(failing_record, capsys):
    """A green suite has no failure to forgive, so an older record still
    passes; the line stays, since no suite size is compared either."""
    _drop_results_field(failing_record / ".crapkit" / "base.tsv")
    _junit(failing_record, failing=False)

    code, _, err = run(["verify", "--reuse-artifacts", "--baseline-tsv", ".crapkit/base.tsv"],
                       failing_record, capsys)

    assert code == 0
    assert "holds no test results" in err and "no suite size is compared" in err, err


@pytest.mark.parametrize("field", [True, False], ids=["named", "older"])
def test_re_emitting_a_record_keeps_what_it_knew_about_failures(failing_record, capsys, field):
    """Written from the store the field names the run's failures; written from
    a record it repeats that record's field, and an older record's missing
    field stays missing rather than turning into a claim that nothing failed."""
    record = failing_record / ".crapkit" / "base.tsv"
    if not field:
        _drop_results_field(record)

    run(["verify", "--reuse-artifacts", "--baseline-tsv", ".crapkit/base.tsv",
         "--emit-baseline", ".crapkit/again.tsv"], failing_record, capsys)

    again = (failing_record / ".crapkit" / "again.tsv").read_bytes()
    assert again == record.read_bytes()
    assert (_named_failures(again) == ["src/app.test.ts::renders"]) is field


def test_a_missing_baseline_file_names_the_flag_that_writes_one(baselined, capsys):
    code, _, err = run(["verify", "--reuse-artifacts", "--baseline-tsv", "gone.tsv"],
                       baselined, capsys)

    assert code == 1
    assert "no baseline file at" in err and "--emit-baseline" in err, err


def test_an_unreadable_baseline_file_is_a_config_error(baselined, capsys):
    (baselined / "bad.tsv").write_text("not\ta\tbaseline\n", encoding="utf-8")

    code, _, err = run(["verify", "--reuse-artifacts", "--baseline-tsv", "bad.tsv"],
                       baselined, capsys)

    assert code == 3
    assert "unreadable baseline file bad.tsv" in err, err


# --- --base, and the run that has to sit behind the fork point ----------------

def test_base_measures_from_the_fork_point_and_takes_the_run_behind_it(baselined, capsys):
    code, out, _ = run(["verify", "--reuse-artifacts", "--base", "HEAD", "--json"],
                       baselined, capsys)

    assert code == 0
    assert json.loads(out)["baseline_run"] == 1


def test_base_refuses_when_every_trusted_run_sits_ahead_of_the_fork_point(repo, capsys):
    """A run made further up the branch measures the diff from its own commit,
    and everything committed before it stops being touched, which is exactly the
    shrinking --base exists to stop."""
    app = repo / "src" / "app.ts"
    app.write_text(app.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    commit_all(repo, "second")
    seed_artifacts(repo)
    assert main(["coverage", "--reuse-artifacts", "--repo", str(repo)]) == 0
    capsys.readouterr()

    code, _, err = run(["verify", "--reuse-artifacts", "--base", "HEAD~1"], repo, capsys)

    assert code == 1
    assert "no trusted scored run at or behind" in err, err
    assert "crapkit coverage` on the base commit" in err, err


# --- the verdict --------------------------------------------------------------

def test_a_clean_tree_verifies_and_names_what_it_compared(baselined, capsys):
    code, out, err = run(["verify", "--reuse-artifacts"], baselined, capsys)

    assert (code, err) == (0, "")
    assert f"verify OK @ {head(baselined)[:11]}" in out, out
    assert "(0 changed files)" in out, out


def test_the_json_verdict_carries_the_receipt_that_dates_it(baselined, capsys):
    """tool_versions and the ratchet hash are what let a reader tell a verdict
    from a verdict taken under a different metric."""
    write_marks(baselined)

    _, out, _ = run(["verify", "--reuse-artifacts", "--json"], baselined, capsys)
    payload = json.loads(out)

    assert payload["ok"] is True and payload["commit"] == head(baselined)
    assert payload["tool_versions"]["crapkit"]
    assert len(payload["ratchet_sha256"]) == 64
    assert payload["committed_findings"] == 0 and payload["dirty_findings"] == 0
    assert payload["counts"]["diff_uncovered_count"] == 0


def test_the_json_verdict_carries_the_diff_coverage_ceiling(baselined, capsys):
    """The count alone cannot say whether exit 9 is near: the ceiling it is
    judged against travels with it, null when the repo set none (warn only)."""
    _, out, _ = run(["verify", "--reuse-artifacts", "--json"], baselined, capsys)
    assert json.loads(out)["counts"]["diff_uncovered_max"] is None

    text = (baselined / "crapkit.toml").read_text(encoding="utf-8")
    (baselined / "crapkit.toml").write_text(
        text.replace("target = 6", "target = 6\ndiff_uncovered_max = 1"), encoding="utf-8")

    _, out, _ = run(["verify", "--reuse-artifacts", "--json"], baselined, capsys)
    assert json.loads(out)["counts"]["diff_uncovered_max"] == 1


def test_a_function_this_tree_pushed_over_the_ceiling_fails_the_verdict(baselined, capsys):
    code, out, _ = run(["verify", "--reuse-artifacts"], _knotty(baselined), capsys)

    assert code == 6
    assert "verify FAILED @" in out and "GATE" in out and "knotty" in out, out
    assert "[dirty]" in out, "an uncommitted breach is not the committed tree's"
    assert "findings: 0 committed / 1 dirty" in out, out


def _knotty(repo):
    add_knotty(repo)
    return repo


# --- the files verify judged, by name -----------------------------------------
#
# "(1 changed files)" named nothing, so a reader could not check what verify
# judged, and a new file nobody added read as "(0 changed files)".

def test_the_text_verdict_names_the_changed_files_under_the_count(baselined, capsys):
    code, out, _ = run(["verify", "--reuse-artifacts"], _knotty(baselined), capsys)

    assert code == 6
    lines = out.splitlines()
    assert lines[0].endswith("(1 changed files)"), lines[0]
    assert lines[1] == "  changed files: src/app.ts", out


def test_the_json_verdict_lists_the_changed_paths_beside_the_count(baselined, capsys):
    _, out, _ = run(["verify", "--reuse-artifacts", "--json"], _knotty(baselined), capsys)
    payload = json.loads(out)

    assert payload["changed_files"] == 1
    assert payload["changed_paths"] == ["src/app.ts"]


def test_past_three_changed_files_the_line_counts_the_rest(baselined, capsys):
    for name in ("a", "b", "c", "d"):
        (baselined / f"{name}.txt").write_text(f"{name}\n", encoding="utf-8")
    git(baselined, "add", "a.txt", "b.txt", "c.txt", "d.txt")
    add_knotty(baselined)

    _, out, _ = run(["verify", "--reuse-artifacts"], baselined, capsys)

    assert "  changed files: src/app.ts, a.txt, b.txt and 2 more" in out.splitlines(), out


def test_the_scored_source_file_is_named_before_the_config_files(baselined, capsys):
    """An adoption commit changes .gitignore, the marks and crapkit.toml beside
    one source file; sorted by name, the source file was the one behind
    `and 1 more`. The JSON list stays sorted."""
    (baselined / ".gitignore").write_text(".crapkit/\ncoverage/\nalerts.log\nout/\n",
                                          encoding="utf-8")
    with open(baselined / "crapkit.toml", "a", encoding="utf-8") as fh:
        fh.write("# adopted\n")
    write_marks(baselined, ("src/app.ts", "dispatch ( kind : string )", 99.0))
    git(baselined, "add", ".gitignore", "crapkit.toml", MARKS)
    add_knotty(baselined)

    _, out, _ = run(["verify", "--reuse-artifacts"], baselined, capsys)
    _, as_json, _ = run(["verify", "--reuse-artifacts", "--json"], baselined, capsys)

    assert ("  changed files: src/app.ts, .gitignore, crapkit-ratchet.tsv and 1 more"
            in out.splitlines()), out
    assert json.loads(as_json)["changed_paths"] == [".gitignore", MARKS, "crapkit.toml",
                                                     "src/app.ts"]


def test_a_clean_tree_prints_no_changed_files_line(baselined, capsys):
    _, out, _ = run(["verify", "--reuse-artifacts"], baselined, capsys)

    assert "changed files:" not in out, out


def test_an_untracked_source_file_in_a_scope_is_named_as_not_judged(baselined, capsys):
    """verify scores git-tracked files only. A breach in a file nobody added
    is not judged, and the run says so instead of reading as no change."""
    (baselined / "src" / "added.ts").write_text(
        "export function added(): number { return 1; }\n", encoding="utf-8")

    code, out, err = run(["verify", "--reuse-artifacts", "--json"], baselined, capsys)
    payload = json.loads(out)

    assert code == 0, err
    assert payload["changed_files"] == 0 and payload["changed_paths"] == []
    assert payload["untracked_in_scope"] == ["src/added.ts"]
    assert ("warning: 1 untracked file(s) in a scope were not judged (src/added.ts): verify "
            "scores git-tracked files only; `git add` them to have them judged") in err, err


def test_an_untracked_file_no_scope_would_score_is_not_named(baselined, capsys):
    """Notes beside the source, and files outside every scope, are nothing a
    scope scores, so naming them as unjudged would be noise."""
    (baselined / "src" / "notes.md").write_text("notes\n", encoding="utf-8")
    (baselined / "scratch.ts").write_text("export const x = 1;\n", encoding="utf-8")

    code, out, err = run(["verify", "--reuse-artifacts", "--json"], baselined, capsys)

    assert (code, err) == (0, "")
    assert json.loads(out)["untracked_in_scope"] == []


# --- the content record a verify run leaves ------------------------------------
#
# next-item, brief and worklist count `scored_changes` against the latest run's
# record of what each scored file held, and after a commit the latest run is
# often a verify. The record lives in the store (`write_run(sources=)`, read back
# through `run_sources`); verify passes its run's `sources` to that write.

def test_a_verify_run_records_what_each_file_it_scored_held(baselined, capsys):
    _, out, _ = run(["verify", "--reuse-artifacts", "--json"], baselined, capsys)

    recorded = store_of(baselined).run_sources(json.loads(out)["run_id"])

    assert recorded and "src/app.ts" in recorded, recorded


def _documented_verify_keys() -> set[str]:
    """The top-level keys of the `crapkit verify --json` sample in docs/agent-json.md."""
    page = (Path(__file__).resolve().parents[2] / "docs" / "agent-json.md").read_text(
        encoding="utf-8")
    sample = page.split("$ crapkit verify --json", 1)[1].split("```json", 1)[1]
    return set(json.loads(sample.split("```", 1)[0]))


def test_the_agent_json_verify_sample_carries_every_key_verify_prints(baselined, capsys):
    """An agent reads that page as the payload's contract, and `changed_paths`
    and `untracked_in_scope` reached the README and the changelog first."""
    _, out, _ = run(["verify", "--reuse-artifacts", "--json"], baselined, capsys)

    assert set(json.loads(out)) == _documented_verify_keys()


@pytest.mark.parametrize("reason", ["", "   "])
def test_an_empty_override_reason_is_refused_before_anything_runs(baselined, capsys, reason):
    """`--override ""` ran as a plain verify and recorded the failure it was
    meant to grant, which then held every later run back as tainted."""
    runs = len(store_of(baselined).list_runs())

    code, out, err = run(["verify", "--reuse-artifacts", "--override", reason],
                         _knotty(baselined), capsys)

    assert (code, out) == (3, "")
    assert err == "crapkit: an override requires a non-empty reason\n", err
    assert len(store_of(baselined).list_runs()) == runs, "a refused override records no run"


def test_an_override_grants_a_pure_gate_violation_and_leaves_a_record(baselined, capsys):
    """--override is not a bypass: the violation is printed as OVERRIDDEN, the
    debt lands in the marks file, and the store carries the reason."""
    code, out, _ = run(["verify", "--reuse-artifacts", "--override", "shipping the spike"],
                       _knotty(baselined), capsys)

    assert code == 0
    assert "OVERRIDDEN" in out and "knotty" in out, out
    assert "knotty" in (baselined / MARKS).read_text(encoding="utf-8")
    assert "crapkit OVERRIDE (shipping the spike)" in \
        (baselined / "alerts.log").read_text(encoding="utf-8")


def test_a_granted_override_names_the_mark_it_wrote_and_asks_for_git_add(baselined, capsys):
    """The grant is the override's own write to the marks file: the OK line
    says so and names the file to stage, so a dirty marks file after a green
    run is no more a surprise here than after a tighten."""
    code, out, _ = run(["verify", "--reuse-artifacts", "--override", "shipping the spike"],
                       _knotty(baselined), capsys)

    assert code == 0
    assert (f"verify OK @ {head(baselined)[:11]} vs baseline {head(baselined)[:11]} "
            f"(1 changed files) ratchet: 1 mark granted -> git add {MARKS}") in out, out


def test_a_granted_override_keeps_ratchet_changes_null_under_json(baselined, capsys):
    """`ratchet_changes` counts what a tighten did; a grant is listed as an
    `overridden` findings item and is not counted twice."""
    code, out, _ = run(["verify", "--reuse-artifacts", "--override", "shipping the spike",
                        "--json"], _knotty(baselined), capsys)

    payload = json.loads(out)
    assert code == 0
    assert payload["ratchet_changes"] is None
    assert [v["long_name"] for v in found(payload, "overridden")] == ["knotty ( n )"]


def test_an_override_never_grants_a_ratchet_regression(baselined, capsys):
    """Regressions and new failures never qualify. A run holding both keeps its
    findings, and the exit code is still the gate's."""
    write_marks(baselined, ("src/app.ts", "plain ( x )", 0.1))

    code, out, _ = run(["verify", "--reuse-artifacts", "--override", "please"],
                       _knotty(baselined), capsys)

    assert code == 6
    assert "OVERRIDDEN" not in out, out
    assert "RATCHET" in out and "plain ( x ): 0.1 -> 2.5" in out, out


def test_a_mark_that_rose_is_its_own_exit_code(baselined, capsys):
    write_marks(baselined, ("src/app.ts", "plain ( x )", 0.1))

    code, out, _ = run(["verify", "--reuse-artifacts"], baselined, capsys)

    assert code == 7
    assert "RATCHET  src/app.ts  plain ( x ): 0.1 -> 2.5" in out, out


# --- the marks file: the stamp guard, the tighten, and what holds it ----------

def test_marks_recorded_under_another_metric_are_refused_before_the_lanes_run(baselined, capsys):
    """Finding this out after a 40-minute lane run is too late, so the guard runs
    first. A metric bump that silently kept 40k old marks is what it exists for."""
    write_marks(baselined, ("src/app.ts", "plain ( x )", 9.0), stamp=MetricStamp.parse("lizard 0.0.1 analysis 0"))

    code, _, err = run(["verify", "--reuse-artifacts"], baselined, capsys)

    assert code == 3
    assert "were recorded under [lizard 0.0.1 analysis 0]" in err, err
    assert "crapkit ratchet seed" in err


def _cut_after(text: str, line_start: str) -> str:
    """`text` cut off right after `line_start`, as a write stopped mid-line leaves it."""
    return text[:text.index(line_start) + len(line_start)]


def _respelled(text: str, line_start: str, rest: str) -> str:
    """`text` with the rest of the line that opens with `line_start` replaced."""
    return "\n".join(line_start + rest if line.startswith(line_start) else line
                     for line in text.split("\n"))


# A per-scope marks file whose stamp lines a cut write or a hand edit left
# unreadable, and the complaint seed and prune refuse it with.
UNREADABLE_STAMP_LINES = {
    "cut-scope-line": (lambda text: _cut_after(text, "#scope\tsrc\t"),
                       "ratchet line 3 has an unreadable scope stamp: '#scope\\tsrc\\t'"),
    "garbage-scope-line": (lambda text: _respelled(text, "#scope\tsrc\t", "analysis typescript=thirteen"),
                           "ratchet line 3 has an unreadable scope stamp: "
                           "'#scope\\tsrc\\tanalysis typescript=thirteen'"),
    "cut-first-line": (lambda text: _respelled(text, "# crapkit-stamp=2 ", "liz"),
                       "ratchet line 3 is a scope stamp, but line 1 stamps the file [crapkit-stamp=2 liz]; "
                       "a marks file holds one stamp form, single-number or per scope"),
}


@pytest.mark.parametrize("how", list(UNREADABLE_STAMP_LINES))
def test_an_unreadable_stamp_line_is_named_by_verify_and_doctor_as_seed_and_prune_name_it(
        baselined, capsys, how):
    """verify read the line as marks another metric measured and named coverage,
    prune and seed, and seed and prune refuse that same line: the remedy could
    not run. Every command now names the line, and doctor fails on it as on any
    marks file verify cannot read."""
    degrade, complaint = UNREADABLE_STAMP_LINES[how]
    write_marks(baselined, ("src/app.ts", "plain ( x )", 9.0), key_version=1)
    marks = baselined / MARKS
    marks.write_text(degrade(marks.read_text(encoding="utf-8")), encoding="utf-8", newline="\n")
    refusal = f"unreadable ratchet file {MARKS}: {complaint}"

    for argv in (["ratchet", "seed"], ["ratchet", "prune"], ["verify", "--reuse-artifacts"]):
        code, _, err = run(argv, baselined, capsys)
        assert (code, err) == (3, f"crapkit: {refusal}\n"), argv
    code, out, _ = run(["verify", "--reuse-artifacts", "--json"], baselined, capsys)
    assert (code, json.loads(out)["error"]["message"]) == (3, refusal)
    code, out, _ = run(["doctor", "--json"], baselined, capsys)
    payload = json.loads(out)
    named = {kind: [text for text in payload[kind] if MARKS in text] for kind in ("problems", "warnings")}
    assert (code, named) == (1, {"problems": [refusal], "warnings": []}), payload


def test_a_marks_file_written_before_stamping_warns_and_still_verifies(baselined, capsys):
    write_marks(baselined, ("src/app.ts", "plain ( x )", 9.0), stamp=MetricStamp.NONE)

    code, _, err = run(["verify", "--reuse-artifacts"], baselined, capsys)

    assert code == 0
    assert f"{MARKS} carries no metric stamp" in err, err


def test_a_clean_pass_tightens_the_marks(baselined, capsys):
    """On a commit the store has never scored, the tighten has nothing to
    compare this measurement against, so no mark is held back."""
    write_marks(baselined, ("src/app.ts", "plain ( x )", 9.0), stamp=running_in(baselined))
    git(baselined, "-c", "user.email=t@example.com", "-c", "user.name=t",
        "-c", "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m", "empty")

    code, _, err = run(["verify", "--reuse-artifacts"], baselined, capsys)

    assert (code, err) == (0, "")
    assert "plain" not in (baselined / MARKS).read_text(encoding="utf-8"), \
        "a mark under the scope ceiling is debt paid off, not debt to tighten"


def test_no_tighten_passes_the_verdict_without_rewriting_the_marks(baselined, capsys):
    """The blunt escape: the verdict still stands, the file is simply not rewritten."""
    write_marks(baselined, ("src/app.ts", "plain ( x )", 9.0))
    before = (baselined / MARKS).read_text(encoding="utf-8")

    code, _, _ = run(["verify", "--reuse-artifacts", "--no-tighten"], baselined, capsys)

    assert code == 0
    assert (baselined / MARKS).read_text(encoding="utf-8") == before


def _commit_marks(repo, crap: float) -> str:
    write_marks(repo, ("src/app.ts", "plain ( x )", crap))
    commit_all(repo, f"a {crap} mark on plain")
    return head(repo)


@pytest.fixture(params=["seeded-before-the-baseline", "seeded-after-the-baseline"])
def committed_marks(request, repo, capsys):
    """A trusted coverage run and a committed 0.1 mark on plain, which scores 2.5,
    so a verify that reads the mark exits 7. Seeding usually follows the run it
    reads, so the marks commit often comes after the baseline's. Returns the
    repo and the commit holding the marks."""
    seed_artifacts(repo)
    first = request.param == "seeded-before-the-baseline"
    marked = _commit_marks(repo, 0.1) if first else None
    assert main(["coverage", "--reuse-artifacts", "--repo", str(repo)]) == 0
    capsys.readouterr()
    return repo, marked or _commit_marks(repo, 0.1)


def _lose_marks(repo, form: str) -> None:
    marks = repo / MARKS
    if form.startswith("emptied"):
        marks.write_bytes(b"")
    elif form == "blank-lines":
        marks.write_bytes(b"\n\r\n  \n")
    else:
        marks.unlink()
    if form.endswith("-in-commit"):
        commit_all(repo, "lose the marks file")


@pytest.mark.parametrize("form", ["deleted", "deleted-in-commit", "emptied", "emptied-in-commit",
                                  "blank-lines"])
def test_a_marks_file_gone_from_the_tree_is_judged_by_its_newest_committed_marks(
        committed_marks, capsys, form):
    """A deleted or emptied marks file read as a repo that never marked any debt,
    so a mark that rose passed with exit 0. The history since the baseline still
    holds the marks; verify judges against the newest and says which commit."""
    repo, marked = committed_marks
    _lose_marks(repo, form)
    before = (repo / MARKS).read_bytes() if (repo / MARKS).exists() else None

    code, out, err = run(["verify", "--reuse-artifacts"], repo, capsys)

    assert code == 7, out + err
    assert "RATCHET  src/app.ts  plain ( x ): 0.1 -> 2.5" in out, out
    state = "missing" if before is None else "empty"
    short = marked[:11]
    assert (f"warning: {MARKS} is {state}, but commit {short}, the newest since the baseline to "
            f"hold it, has 1 mark(s); verify judged against those and left {MARKS} as it is. "
            f"Restore it with `git checkout {short} -- {MARKS}`, or drop the marks of code that "
            f"is gone with `{_self()} ratchet prune`") in err, err
    assert "written before stamping" not in err, err
    after = (repo / MARKS).read_bytes() if (repo / MARKS).exists() else None
    assert after == before, "verify must not write the marks back, or rewrite an empty file"


def test_the_newest_marks_since_the_baseline_are_the_ones_judged(committed_marks, capsys):
    """Two marks commits after the baseline: the newer 0.2 is what the file held
    last, so it is the mark a deletion must not escape."""
    repo, _ = committed_marks
    newer = _commit_marks(repo, 0.2)
    (repo / MARKS).unlink()

    code, out, err = run(["verify", "--reuse-artifacts"], repo, capsys)

    assert code == 7, out + err
    assert "RATCHET  src/app.ts  plain ( x ): 0.2 -> 2.5" in out, out
    assert f"but commit {newer[:11]}, the newest" in err, err


RECEIPT_KEYS = ("ratchet_sha256", "ratchet_source", "ratchet_source_commit",
                "ratchet_source_sha256")


@pytest.mark.parametrize("form", ["deleted", "emptied", "kept"])
def test_the_receipt_keeps_the_trees_digest_and_names_the_marks_verify_judged(
        committed_marks, capsys, form):
    """ratchet_sha256 keeps its meaning under JSON schema 1: the digest of the
    marks file on the tree, null when there is none. The stand-in verify judged
    against is named beside it, in fields of its own: ratchet_source says
    whether the marks came from the tree or from a commit, and
    ratchet_source_commit and ratchet_source_sha256 say which."""
    import hashlib

    repo, marked = committed_marks
    committed = hashlib.sha256((repo / MARKS).read_bytes()).hexdigest()
    if form != "kept":
        _lose_marks(repo, form)
    on_tree = (hashlib.sha256((repo / MARKS).read_bytes()).hexdigest()
               if (repo / MARKS).exists() else None)

    code, out, _ = run(["verify", "--reuse-artifacts", "--json"], repo, capsys)

    receipt = json.loads(out)
    expected = {"kept": (committed, "tree", None, committed),
                "deleted": (None, "committed", marked, committed),
                "emptied": (on_tree, "committed", marked, committed)}[form]
    assert code == 7
    assert tuple(receipt[key] for key in RECEIPT_KEYS) == expected


def test_an_emptied_marks_file_that_nothing_rose_against_passes_and_stays_empty(committed_marks,
                                                                                capsys):
    """A pass used to restamp an emptied file into a header with no rows and ask
    for a `git add`, which commits the lost marks as a valid empty file."""
    repo, _ = committed_marks
    looser = _commit_marks(repo, 9.0)
    (repo / MARKS).write_bytes(b"")

    code, out, err = run(["verify", "--reuse-artifacts"], repo, capsys)

    assert code == 0, out + err
    assert f"{MARKS} is empty, but commit {looser[:11]}" in err, err
    assert "git add" not in out, out
    assert (repo / MARKS).read_bytes() == b""


@pytest.mark.parametrize("form", ["deleted", "emptied"])
def test_no_marks_at_the_baseline_and_none_now_says_nothing(baselined, capsys, form):
    """With no marks file at the baseline either, there is nothing to stand in."""
    if form == "emptied":
        (baselined / MARKS).write_bytes(b"")

    code, _, err = run(["verify", "--reuse-artifacts"], baselined, capsys)

    assert code == 0, err
    assert f"{MARKS} is" not in err, err
    assert "written before stamping" not in err, err
    assert (baselined / MARKS).exists() == (form == "emptied")


def test_a_measurement_that_bounced_on_one_commit_holds_its_mark(baselined, capsys):
    """One commit measured twice cannot have improved, so a score that moved past
    tighten_max_jump is the measurement's own noise. Tightening on the lucky half
    makes the next run fail on the unlucky one."""
    write_marks(baselined, ("src/app.ts", "dispatch ( kind )", 6.0))
    istanbul(baselined, "coverage/unit.json", "src/app.ts",
             {"dispatch": (1, 13, 0), "plain": (13, 20, 1)})

    code, _, err = run(["verify", "--reuse-artifacts"], baselined, capsys)

    assert code == 0
    assert "NO TIGHTEN  src/app.ts  dispatch ( kind )" in err, err
    assert "measurement moved 2.0 -> 6.0 on the same commit" in err, err
    assert "6.0000" in (baselined / MARKS).read_text(encoding="utf-8")


# --- what else a verdict settles ---------------------------------------------

def test_a_function_back_at_its_ceiling_releases_the_claim_on_it(baselined, capsys):
    """verify is the only command that rescores everything AND knows where HEAD
    is, so it is the one that can tell a finished claim from a held one."""
    store = store_of(baselined)
    store.record_claim(path="src/app.ts", long_name="dispatch ( kind )",
                       commit=head(baselined), handle="session-a")
    assert len(store.open_claims()) == 1

    code, _, _ = run(["verify", "--reuse-artifacts"], baselined, capsys)

    assert code == 0
    assert store_of(baselined).open_claims() == []


def test_a_lane_running_fewer_tests_than_the_baseline_is_named(baselined, capsys):
    """Suite decay passes a pass/fail check silently; say it out loud. Skips are
    the second half of the same decay and get their own line."""
    _junit(baselined, failing=False, skipped=True)
    _results_artifact(baselined)
    store_of(baselined).write_run(commit=head(baselined), tool_versions={}, rows=[],
                                  lanes={"unit": {"tests_total": 400, "tests_skipped": 0}},
                                  kind="coverage")

    code, _, err = run(["verify", "--reuse-artifacts"], baselined, capsys)

    assert code == 0
    assert "lane 'unit' runs 398 fewer tests than the baseline" in err, err
    assert "lane 'unit' skips 1 more tests than the baseline" in err, err
    assert "'ui'" not in err, "a lane the baseline never counted cannot have shrunk"


def test_a_lane_that_lost_its_test_count_names_the_gap(baselined, capsys):
    """The baseline counted this lane's tests, this run counted none: the lane
    no longer declares a results_artifact. Say the count is gone rather than
    subtract a number that does not exist."""
    store_of(baselined).write_run(commit=head(baselined), tool_versions={}, rows=[],
                                  lanes={"unit": {"tests_total": 100}}, kind="coverage")

    code, _, err = run(["verify", "--reuse-artifacts"], baselined, capsys)

    assert code == 0
    assert ("lane 'unit' wrote no test counts this run (no results_artifact was parsed), "
            "so the baseline's 100 tests cannot be compared") in err, err
    assert "fewer tests" not in err, err


def test_dead_lines_in_the_diff_warn_and_breach_the_ceiling(baselined, capsys):
    """Exit 9 is its own code because the tree is otherwise clean: nothing is
    over the gate, no mark rose, no test broke, and the change is still untested."""
    text = (baselined / "crapkit.toml").read_text(encoding="utf-8")
    (baselined / "crapkit.toml").write_text(
        text.replace("target = 6", "target = 6\ndiff_uncovered_max = 0"), encoding="utf-8")
    istanbul(baselined, "coverage/unit.json", "src/app.ts",
             {"dispatch": (1, 13, 2), "plain": (13, 20, 1)}, dead=(17,))
    app = baselined / "src" / "app.ts"
    app.write_text(app.read_text(encoding="utf-8").replace("return -x;", "return 0 - x;"),
                   encoding="utf-8")

    code, _, err = run(["verify", "--reuse-artifacts"], baselined, capsys)

    assert code == 9
    assert "warning: 1 changed line(s) have no coverage" in err, err
    assert "uncovered src/app.ts:17" in err, err
    assert "1 uncovered changed line(s) over the ceiling 0" in err, err


def test_a_new_module_no_test_imports_breaches_the_ceiling(baselined, capsys):
    """No artifact mentions a file nothing imports, so its functions score flag
    untested and none of their lines ran. A ceiling of 0 passed such a module."""
    text = (baselined / "crapkit.toml").read_text(encoding="utf-8")
    (baselined / "crapkit.toml").write_text(
        text.replace("target = 6", "target = 6\ndiff_uncovered_max = 0"), encoding="utf-8")
    (baselined / "src" / "fresh.ts").write_text(
        "export function small(a: number): number {\n  return a > 0 ? a : -a;\n}\n",
        encoding="utf-8")
    commit_all(baselined, "a module no test imports")

    code, _, err = run(["verify", "--reuse-artifacts"], baselined, capsys)

    assert code == 9, err
    assert "warning: 3 changed line(s) have no coverage" in err, err
    assert "uncovered src/fresh.ts:1" in err, err
    assert "3 uncovered changed line(s) over the ceiling 0" in err, err


def test_dead_changed_lines_under_the_ceiling_warn_without_failing(baselined, capsys):
    """The warning is unconditional; only the ceiling decides the verdict."""
    text = (baselined / "crapkit.toml").read_text(encoding="utf-8")
    (baselined / "crapkit.toml").write_text(
        text.replace("target = 6", "target = 6\ndiff_uncovered_max = 1"), encoding="utf-8")
    istanbul(baselined, "coverage/unit.json", "src/app.ts",
             {"dispatch": (1, 13, 2), "plain": (13, 20, 1)}, dead=(17,))
    app = baselined / "src" / "app.ts"
    app.write_text(app.read_text(encoding="utf-8").replace("return -x;", "return 0 - x;"),
                   encoding="utf-8")

    code, _, err = run(["verify", "--reuse-artifacts"], baselined, capsys)

    assert code == 0
    assert "warning: 1 changed line(s) have no coverage" in err, err
    assert "over the ceiling" not in err, err


def test_a_clean_tree_does_not_walk_the_artifacts_for_diff_coverage(
        baselined, capsys, monkeypatch):
    """diff_uncovered iterates the changed ranges, so an empty diff makes it []
    whatever the artifacts hold. Reading every lane's artifact to build that []
    is unconditional work that grows with lane count and artifact size; on a
    31,459-file tree whose istanbul lanes now fold their dead lines in as they
    are walked it is the last 0.2 s of a 17.6 s verify."""
    from crapkit import uncovered

    def refuse(*_args, **_kwargs):
        raise AssertionError("an empty diff must not walk the lane artifacts")

    monkeypatch.setattr(uncovered, "missing_by_path", refuse)

    code, out, err = run(["verify", "--reuse-artifacts", "--json"], baselined, capsys)

    assert (code, err) == (0, "")
    assert json.loads(out)["counts"]["diff_uncovered_count"] == 0


def test_an_empty_diff_cannot_breach_the_diff_coverage_ceiling(repo, capsys):
    """The skip has to leave exit 9 exactly as unreachable as it already was.
    The dead line seeded here is real and breaches the ceiling of 0 the moment
    it lands in a diff — that is the test two above — so the only thing keeping
    this run at 0 is the empty diff, both before and after the skip."""
    text = (repo / "crapkit.toml").read_text(encoding="utf-8")
    (repo / "crapkit.toml").write_text(
        text.replace("target = 6", "target = 6\ndiff_uncovered_max = 0"), encoding="utf-8")
    istanbul(repo, "coverage/unit.json", "src/app.ts",
             {"dispatch": (1, 13, 2), "plain": (13, 20, 1)}, dead=(17,))
    istanbul(repo, "coverage/ui.json", "web/ui.ts", {"render": (1, 3, 2)})
    commit_all(repo, "a ceiling of zero")
    assert main(["coverage", "--reuse-artifacts", "--repo", str(repo)]) == 0
    capsys.readouterr()

    code, out, err = run(["verify", "--reuse-artifacts"], repo, capsys)

    assert (code, err) == (0, "")
    assert "(0 changed files)" in out, out
    assert "have no coverage" not in err and "over the ceiling" not in err, err


def test_a_verdict_writes_the_findings_file_it_was_asked_for(baselined, capsys):
    code, _, _ = run(["verify", "--reuse-artifacts", "--sarif", ".crapkit/v.sarif"],
                     _knotty(baselined), capsys)

    sarif = json.loads((baselined / ".crapkit" / "v.sarif").read_text(encoding="utf-8"))
    assert code == 6
    assert any("knotty" in json.dumps(r) for r in sarif["runs"][0]["results"])


# --- what verify refuses to conclude on --------------------------------------

def test_verify_refuses_a_scope_no_lane_measures(repo, capsys):
    """Stricter than `coverage`, on purpose: coverage scores such a scope and
    flags it no-lane, verify calls coverage half the verdict."""
    text = (repo / "crapkit.toml").read_text(encoding="utf-8")
    (repo / "crapkit.toml").write_text(text.split("[[lane]]\nname = \"ui\"")[0],
                                       encoding="utf-8")

    code, _, err = run(["verify"], repo, capsys)

    assert code == 3
    assert "verify needs a [[lane]] for scope(s) web" in err, err


def test_verify_cannot_conclude_with_a_lane_that_failed(baselined, capsys):
    (baselined / "coverage" / "ui.json").unlink()

    code, _, err = run(["verify", "--reuse-artifacts"], baselined, capsys)

    assert code == 5
    assert "verify cannot conclude with failed lanes" in err, err


def test_a_test_the_baseline_never_saw_fail_is_a_new_failure(baselined, capsys):
    """A lane declaring no retest_command keeps its failures untouched, so the
    verdict is the lane's report. The baseline's lane declared no
    results_artifact, so exit 8 comes with the line saying the failure may
    predate the change: a gate fails closed, and the line keeps that from
    reading as this change's doing."""
    _junit(baselined, failing=True)
    _results_artifact(baselined)

    code, out, err = run(["verify", "--reuse-artifacts"], baselined, capsys)

    assert code == 8
    assert "NEW FAILURE  src/app.test.ts::renders" in out, out
    assert "findings: 1 committed / 0 dirty" in out, \
        "nothing in this tree edited the test file, so the failure is the commit's"
    assert ("no trusted run at or behind the baseline recorded which of its tests failed, so "
            "its 1 new failure may predate this change") in err, err


def test_a_failure_that_passes_on_rerun_is_reported_as_a_flake(baselined, capsys):
    """A lane declaring retest_command reruns just the newly-failed ids. Only
    the ids that pass the rerun leave the verdict."""
    _junit(baselined, failing=True)
    (baselined / "repair.py").write_text(
        "import pathlib\n"
        "pathlib.Path('junit.xml').write_text("
        "'<testsuite tests=\"1\"><testcase classname=\"src/app.test.ts\" "
        "name=\"renders\"/></testsuite>', encoding='utf-8')\n", encoding="utf-8")
    _results_artifact(baselined, retest=True)

    code, out, err = run(["verify", "--reuse-artifacts"], baselined, capsys)

    assert code == 0, (out, err)
    assert "flake retry: 1 of 1 new failures passed on rerun" in err, err


# The rerun's own report is the only proof a failure was a flake. Each of these
# leaves no report that proves it, so nothing it names may leave the verdict.
_RERUNS_WITH_NO_RESULT = {
    "writes-nothing": "pass\n",
    "deletes-the-junit": "import os\nos.remove('junit.xml')\n",
    "writes-malformed-xml": ("import pathlib\n"
                             "pathlib.Path('junit.xml').write_text('<testsuite><testcase')\n"),
    "writes-an-unfinished-run": (
        "import pathlib\n"
        "pathlib.Path('junit.xml').write_text('<testsuites><testsuite tests=\"1\">"
        "<testcase classname=\"src/app.test.ts\" name=\"renders\"/></testsuite>"
        "<error message=\"worker &apos;gw0&apos; crashed while running "
        "&apos;src/app.test.ts::renders&apos;\"/></testsuites>')\n"),
    "exits-3": "import sys\nsys.exit(3)\n",
}


@pytest.mark.parametrize("rerun", sorted(_RERUNS_WITH_NO_RESULT))
def test_a_rerun_that_leaves_no_readable_result_keeps_every_failure(baselined, capsys, rerun):
    _junit(baselined, failing=True)
    (baselined / "repair.py").write_text(_RERUNS_WITH_NO_RESULT[rerun], encoding="utf-8")
    _results_artifact(baselined, retest=True)

    code, out, err = run(["verify", "--reuse-artifacts", "--json"], baselined, capsys)

    payload = json.loads(out)
    assert code == 8, (out, err)
    assert new_failure_ids(payload) == ["src/app.test.ts::renders"]
    assert payload["retried_passes"] == []


def _junit(repo, *, failing: bool, skipped: bool = False) -> None:
    body = '<failure message="boom">trace</failure>' if failing else ""
    extra = ('<testcase classname="src/app.test.ts" name="later"><skipped/></testcase>'
             if skipped else "")
    (repo / "junit.xml").write_text(
        f'<testsuite tests="{2 if skipped else 1}" failures="{int(failing)}">'
        f'<testcase classname="src/app.test.ts" name="renders">{body}</testcase>'
        f"{extra}</testsuite>", encoding="utf-8")


def _results_artifact(repo, retest: bool = False) -> None:
    """Give the `unit` lane a junit report, and optionally a retest command."""
    line = 'artifact = "coverage/unit.json"\nresults_artifact = "junit.xml"'
    if retest:
        line += '\nretest_command = "python repair.py {tests}"'
    text = (repo / "crapkit.toml").read_text(encoding="utf-8")
    (repo / "crapkit.toml").write_text(
        text.replace('artifact = "coverage/unit.json"', line), encoding="utf-8")


# --- test-scoped: routing changed files to their scope's own suite ------------

def test_test_scoped_runs_the_template_of_the_scope_that_owns_the_file(repo, capsys):
    code, _, err = run(["test-scoped", "src/app.ts"], repo, capsys)

    assert (code, err) == (0, "")


def test_a_failing_runner_reports_its_own_exit_code_under_crapkits(repo, capsys):
    """The runner's code would collide with crapkit's 3/5/6/7/8, so the command
    exits 1 and names the runner's code in the line."""
    text = (repo / "crapkit.toml").read_text(encoding="utf-8")
    (repo / "crapkit.toml").write_text(
        text.replace('src = "python -c pass"',
                     "src = 'python -c \"import sys; sys.exit(3)\"'"), encoding="utf-8")

    code, _, err = run(["test-scoped", "src/app.ts"], repo, capsys)

    assert code == 1
    assert "scoped tests for 'src' failed (runner exit 3)" in err, err


@pytest.mark.parametrize("path", ["tests/app.test.ts", "Tests/AppTests.swift",
                                  "e2e/__tests__/flow.ts", "tools/test/run.sh"])
def test_a_test_file_outside_every_scope_routes_to_the_only_templated_scope(repo, capsys, path):
    """Test directories sit outside every scope by design. A test, tests or
    __tests__ component in any case is the one rule the scored corpus drops a
    test directory by."""
    code, _, err = run(["test-scoped", path], repo, capsys)

    assert (code, err) == (0, "")


@pytest.mark.parametrize("path", ["tools/test_helper.py", "tools/x.spec.py", "lib/app.test.ts"])
def test_a_test_name_outside_a_test_directory_is_source_no_scope_claims(repo, capsys, path):
    """The scored corpus reads such a file as source, which leaves it only
    through an exclude glob, so no scope's runner owns it. Routing it on its
    name ran the only templated scope's command on a file that scope never owned."""
    code, _, err = run(["test-scoped", path], repo, capsys)

    assert code == 3
    assert (f"{path} belongs to no declared scope, and only a file under a test, tests or "
            "__tests__ directory runs without one") in err, err


def test_a_test_file_two_templated_scopes_could_own_names_both_routes_out(repo, capsys):
    text = (repo / "crapkit.toml").read_text(encoding="utf-8")
    (repo / "crapkit.toml").write_text(
        text.replace('src = "python -c pass"',
                     'src = "python -c pass"\nweb = "python -c pass"'), encoding="utf-8")

    code, _, err = run(["test-scoped", "tests/app.test.ts"], repo, capsys)

    assert code == 3
    assert "2 scopes declare templates (src, web)" in err, err
    assert "scoped_tests template with no {files} placeholder" in err, err


def test_a_source_file_no_scope_claims_is_a_config_error(repo, capsys):
    code, _, err = run(["test-scoped", "docs/intro.md"], repo, capsys)

    assert code == 3
    assert "docs/intro.md belongs to no declared scope" in err, err


def test_a_scope_with_no_template_names_the_table_it_is_missing_from(repo, capsys):
    code, _, err = run(["test-scoped", "web/ui.ts"], repo, capsys)

    assert code == 3
    assert "no [crapkit.scoped_tests] template for scope 'web'" in err, err


# --- hook-precommit: the staged-blob gate ------------------------------------

def stage(repo, *paths: str) -> None:
    git(repo, "add", *paths)


def test_a_commit_that_stages_nothing_passes_the_gate(repo, capsys, monkeypatch):
    """git sets GIT_INDEX_FILE for the hooks a commit runs; outside one, nothing
    staged makes the hook judge every tracked file instead."""
    monkeypatch.setenv("GIT_INDEX_FILE", ".git/index")
    code, out, err = run(["hook-precommit"], repo, capsys)

    assert (code, out, err) == (0, "", "")


def test_a_staged_function_over_the_ceiling_refuses_the_commit(repo, capsys):
    add_knotty(repo)
    stage(repo, "src/app.ts")

    code, out, err = run(["hook-precommit"], repo, capsys)

    assert (code, err) == (6, "")
    assert "1 staged function(s) exceed the CRAP ceiling of 6" in out, out
    assert "ccn   8  src/app.ts:" in out and "knotty" in out, out
    assert "decompose before committing" in out


def test_a_fix_the_developer_forgot_to_stage_is_named_as_such(repo, capsys):
    """The STAGED blob is what commits. A byte compare against the working tree
    called every CRLF checkout stale, so git's own filters decide this."""
    add_knotty(repo)
    stage(repo, "src/app.ts")
    add_knotty(repo, "src/app.ts")

    code, out, _ = run(["hook-precommit"], repo, capsys)

    assert code == 6
    assert "note: src/app.ts differs from the working tree" in out, out
    assert "re-stage with `git add`" in out


def test_a_staged_function_the_repo_already_signed_for_is_not_gated(repo, capsys):
    """A blob carries no coverage, so the hook reads knotty's CRAP as the range
    from ccn 8 to 72, its CRAP untested. A mark of 72 holds the whole range,
    so the repo already signed for it. `verify` keeps the numeric check."""
    add_knotty(repo)
    stage(repo, "src/app.ts")
    write_marks(repo, ("src/app.ts", "knotty ( n )", 72.0))

    code, out, err = run(["hook-precommit"], repo, capsys)

    assert (code, out) == (0, "")
    assert "1 staged function(s) carry a ratchet mark and were not gated" in err, err


def test_a_staged_function_whose_ccn_passed_its_mark_refuses_the_commit(repo, capsys):
    """ccn 8 against a mark of 7.5: CRAP is never under ccn, so the mark rose
    at any coverage and the hook refuses, naming the mark it passed."""
    add_knotty(repo)
    stage(repo, "src/app.ts")
    write_marks(repo, ("src/app.ts", "knotty ( n )", 7.5))

    code, out, err = run(["hook-precommit"], repo, capsys)

    assert (code, err) == (6, "")
    assert "crapkit gate: 1 staged function(s) rose past their ratchet mark:" in out, out
    assert "ccn   8  src/app.ts:" in out and "knotty ( n )  mark 7.5000" in out, out
    assert "bring each one's ccn back to its mark or under it" in out, out


def test_a_marked_rise_whose_fix_was_never_staged_is_named_as_such(repo, capsys):
    add_knotty(repo)
    stage(repo, "src/app.ts")
    add_knotty(repo, "src/app.ts")
    write_marks(repo, ("src/app.ts", "knotty ( n )", 7.5))

    code, out, _ = run(["hook-precommit"], repo, capsys)

    assert code == 6
    assert "note: src/app.ts differs from the working tree" in out, out


def test_staged_source_no_scope_claims_is_named_and_not_gated(repo, capsys):
    (repo / "stray.ts").write_text("export function s(n: number): number { return n; }\n",
                                   encoding="utf-8")
    stage(repo, "stray.ts")

    code, _, err = run(["hook-precommit"], repo, capsys)

    assert code == 0
    assert "1 staged file(s) belong to no scope and were not gated: stray.ts" in err, err
    assert "add a [[scope]] claiming them" in err


def test_the_env_override_grants_the_commit_through_a_full_audit(repo, capsys, monkeypatch):
    """CRAPKIT_OVERRIDE_REASON is not a bypass: alert line, ratchet debt staged
    into the pending commit, and a snapshot record — all three or nothing."""
    add_knotty(repo)
    stage(repo, "src/app.ts")
    monkeypatch.setenv("CRAPKIT_OVERRIDE_REASON", "hotfix, ticket 41")

    code, out, _ = run(["hook-precommit"], repo, capsys)

    assert code == 0
    assert "override granted with full audit (hotfix, ticket 41)" in out, out
    assert "clear CRAPKIT_OVERRIDE_REASON now" in out
    assert "crapkit OVERRIDE (hotfix, ticket 41)" in (repo / "alerts.log").read_text(encoding="utf-8")
    assert "knotty" in (repo / MARKS).read_text(encoding="utf-8")
    assert MARKS in git(repo, "diff", "--cached", "--name-only")
    assert [r["kind"] for r in store_of(repo).list_runs()] == ["hook"]


CC_ONLY_SCOPE = """
[[scope]]
name = "cc"
paths = ["cc"]
languages = ["typescript"]
coverage_optional = true
"""


@pytest.mark.parametrize(("source", "mark"), [
    pytest.param("cc/rules.ts", 8.0, id="cc-only-scope-marks-ccn"),
    pytest.param("src/app.ts", 72.0, id="lane-scope-marks-crap-at-cov-0"),
])
def test_the_env_override_marks_the_crap_the_scope_scores(repo, capsys, monkeypatch, source, mark):
    """A cc-only scope scores CRAP = ccn, so its grant marks ccn. Marking
    ccn^2 + ccn there (72 at ccn 8) read the coverage no lane can measure as 0,
    and verify then pardoned the function until ccn 72. A scope a lane measures
    still marks the CRAP of an untested function: the hook reads a blob, and a
    blob carries no coverage."""
    from crapkit.ratchet import load_ratchet

    with open(repo / "crapkit.toml", "a", encoding="utf-8", newline="\n") as fh:
        fh.write(CC_ONLY_SCOPE)
    (repo / "cc").mkdir(exist_ok=True)
    (repo / "cc" / "rules.ts").touch()
    add_knotty(repo, source)
    stage(repo, "crapkit.toml", source)
    monkeypatch.setenv("CRAPKIT_OVERRIDE_REASON", "hotfix, ticket 42")

    code, out, err = run(["hook-precommit"], repo, capsys)

    assert code == 0, out + err
    marks = load_ratchet((repo / MARKS).read_text(encoding="utf-8"))
    assert [(e.path, e.long_name, e.crap) for e in marks] == [(source, "knotty ( n )", mark)]


# --- the receipt is spelled for the shell that ran the hook --------------------
#
# `unset` is a POSIX builtin. Printed on Windows it errors, the variable stays
# set, and the next commit is granted a full override for a brand new violating
# function with nobody typing a reason.

def test_the_posix_receipt_names_unset(capsys, monkeypatch):
    monkeypatch.setattr(config, "SHELL_IS_CMD", False)

    verifying._print_clear_the_reason()

    out = capsys.readouterr().out
    assert "`unset CRAPKIT_OVERRIDE_REASON`" in out, out
    assert "$env:" not in out


def test_the_windows_receipt_names_each_shell_git_runs_from_there(capsys, monkeypatch):
    """SHELL_IS_CMD knows the platform, not the shell the operator typed into,
    and the hook cannot tell either: git for Windows sets MSYSTEM and SHELL for
    it whether PowerShell or Git Bash started the commit. Git Bash, where most
    Windows users run git, clears it with `unset`, which the receipt left out."""
    monkeypatch.setattr(config, "SHELL_IS_CMD", True)

    verifying._print_clear_the_reason()

    out = capsys.readouterr().out
    assert "`unset CRAPKIT_OVERRIDE_REASON` in Git Bash" in out, out
    assert "`$env:CRAPKIT_OVERRIDE_REASON = $null` in PowerShell" in out, out
    assert "`set CRAPKIT_OVERRIDE_REASON=` in cmd.exe" in out, out


def test_the_receipt_says_an_exported_variable_is_cleared_where_it_was_set(capsys):
    """No shell command here clears a variable a CI job or a launcher exported,
    and that is the case where the grant repeats invisibly."""
    verifying._print_clear_the_reason()

    assert "clear it where it was set" in capsys.readouterr().out


# --- verify says what it did: the refused override and the marks file --------
#
# 0.5.0 item 3. A refused --override used to be exit 6 with no line naming why,
# and a green run rewrote the marks file on every pass, creating one to hold
# zero marks in a clean checkout and leaving a dirty one with nothing on the OK
# line to say what moved.

REFUSED_REGRESSION = ("override refused: 1 ratchet regression (src/app.ts plain ( x ) "
                      "0.1 -> 2.5) never qualifies for an override; "
                      "raise the mark by hand and commit it")
REFUSED_FAILURE = ("override refused: 1 new test failure (src/app.test.ts::renders) "
                   "never qualifies for an override; fix the failing test first")


def test_a_refused_override_says_why_on_stderr(baselined, capsys):
    """stderr, not stdout: `--json` prints one object, and the findings the run
    always printed stay where they were."""
    write_marks(baselined, ("src/app.ts", "plain ( x )", 0.1))

    code, out, err = run(["verify", "--reuse-artifacts", "--override", "please"],
                         _knotty(baselined), capsys)

    assert code == 6
    assert REFUSED_REGRESSION in err, err
    assert "override refused" not in out and "OVERRIDDEN" not in out, out


def test_a_refused_override_under_json_keeps_stdout_one_object(baselined, capsys):
    write_marks(baselined, ("src/app.ts", "plain ( x )", 0.1))

    code, out, err = run(["verify", "--reuse-artifacts", "--override", "please", "--json"],
                         _knotty(baselined), capsys)

    assert code == 6
    assert found(json.loads(out), "overridden") == []
    assert REFUSED_REGRESSION in err, err


def test_a_new_failure_refuses_the_override_and_names_the_test(baselined, capsys):
    _junit(baselined, failing=True)
    _results_artifact(baselined)

    code, _, err = run(["verify", "--reuse-artifacts", "--override", "please"],
                       _knotty(baselined), capsys)

    assert code == 6
    assert REFUSED_FAILURE in err, err


def test_both_refusal_causes_share_one_line(baselined, capsys):
    """One line, both causes: a run holding a regression and a new failure is
    refused once, and each cause names its own escape."""
    write_marks(baselined, ("src/app.ts", "plain ( x )", 0.1))
    _junit(baselined, failing=True)
    _results_artifact(baselined)

    code, _, err = run(["verify", "--reuse-artifacts", "--override", "please"],
                       _knotty(baselined), capsys)

    assert code == 6
    assert ("override refused: 1 ratchet regression (src/app.ts plain ( x ) 0.1 -> 2.5) "
            "and 1 new test failure (src/app.test.ts::renders) never qualify for an "
            "override; raise the mark by hand and commit it; fix the failing test first") in err, err
    assert err.count("override refused") == 1


def test_an_override_on_a_passing_run_says_nothing(baselined, capsys):
    """Nothing was refused, so there is nothing to say."""
    code, _, err = run(["verify", "--reuse-artifacts", "--override", "please"],
                       baselined, capsys)

    assert (code, err) == (0, "")


@pytest.fixture()
def marked_debt(repo, capsys):
    """A baseline whose committed tree holds `knotty` (ccn 8, half covered, CRAP
    16): a marked function still over the ceiling, so a mark on it has room to
    tighten while a mark on `plain` (CRAP 2.5) has only room to drop."""
    add_knotty(repo)
    commit_all(repo, "add knotty")
    seed_artifacts(repo)
    assert main(["coverage", "--reuse-artifacts", "--repo", str(repo)]) == 0
    capsys.readouterr()
    return repo


def test_a_green_run_that_moved_marks_says_so_and_asks_for_git_add(marked_debt, capsys):
    write_marks(marked_debt, ("src/app.ts", "knotty ( n )", 100.0),
                ("src/app.ts", "plain ( x )", 9.0), stamp=running_in(marked_debt))

    code, out, err = run(["verify", "--reuse-artifacts"], marked_debt, capsys)

    assert (code, err) == (0, "")
    assert (f"verify OK @ {head(marked_debt)[:11]} vs baseline {head(marked_debt)[:11]} "
            f"(0 changed files) ratchet: 1 dropped, 1 tightened -> git add {MARKS}") in out, out
    text = (marked_debt / MARKS).read_text(encoding="utf-8")
    assert "knotty ( n )\t16.0000" in text and "plain" not in text, text


def test_the_json_receipt_counts_what_the_tighten_did(marked_debt, capsys):
    write_marks(marked_debt, ("src/app.ts", "knotty ( n )", 100.0),
                ("src/app.ts", "plain ( x )", 9.0))

    _, out, _ = run(["verify", "--reuse-artifacts", "--json"], marked_debt, capsys)

    assert json.loads(out)["ratchet_changes"] == {"dropped": 1, "tightened": 1, "rekeyed": 0}


# A mark recorded before knotty's signature changed: it carries to `knotty ( n )`.
CARRIED_MARK = ("src/app.ts", "knotty ( n , m )", 100.0)


def test_a_green_run_re_keys_a_carried_mark_and_counts_it(marked_debt, capsys):
    write_marks(marked_debt, CARRIED_MARK, stamp=running_in(marked_debt), key_version=1)

    code, out, _ = run(["verify", "--reuse-artifacts"], marked_debt, capsys)

    assert code == 0
    assert out.splitlines()[0].endswith(f"ratchet: 0 dropped, 1 tightened, 1 re-keyed -> git add {MARKS}")
    text = (marked_debt / MARKS).read_text(encoding="utf-8")
    assert "knotty ( n )\t16.0000" in text and "knotty ( n , m )" not in text, text


@pytest.mark.parametrize("encoding, bom", [("utf-16-le", b"\xff\xfe"), ("utf-8", b"")])
def test_a_re_key_keeps_the_file_s_encoding_line_endings_and_stamp_lines(marked_debt, capsys, encoding, bom):
    text = dump_ratchet([RatchetEntry(*CARRIED_MARK)], file_name=MARKS, stamp=running_in(marked_debt),
                        key_version=1).replace("\n", "\r\n")
    (marked_debt / MARKS).write_bytes(bom + text.encode(encoding))

    code, _, _ = run(["verify", "--reuse-artifacts"], marked_debt, capsys)

    after = (marked_debt / MARKS).read_bytes()
    assert code == 0 and after.startswith(bom)
    written = after[len(bom):].decode(encoding)
    assert "knotty ( n )\t16.0000\r\n" in written and "knotty ( n , m )" not in written
    assert [line for line in written.split("\r\n") if line.startswith("#")] == [
        line for line in text.split("\r\n") if line.startswith("#")]


def test_a_marks_file_whose_key_identity_is_unproved_re_keys_nothing(marked_debt, capsys):
    """Key version 0 holds the carried mark under its own key. The same mark in
    a file whose key identity is proved re-keys, so the hold comes from the key
    version and not from a re-key that never runs."""
    write_marks(marked_debt, CARRIED_MARK, stamp=running_in(marked_debt))
    before = (marked_debt / MARKS).read_bytes()

    code, out, _ = run(["verify", "--reuse-artifacts", "--json"], marked_debt, capsys)

    assert (code, json.loads(out)["ratchet_changes"]) == (0, None)
    assert (marked_debt / MARKS).read_bytes() == before
    write_marks(marked_debt, CARRIED_MARK, stamp=running_in(marked_debt), key_version=1)
    _, proved, _ = run(["verify", "--reuse-artifacts", "--json"], marked_debt, capsys)
    assert json.loads(proved)["ratchet_changes"] == {"dropped": 0, "tightened": 1, "rekeyed": 1}


def test_a_green_run_with_nothing_to_move_leaves_the_marks_file_alone(marked_debt, capsys):
    """Written only when its text would change: a mark already at its measured
    value is not a tighten, and rewriting the file dirtied a clean checkout with
    a diff of nothing."""
    write_marks(marked_debt, ("src/app.ts", "knotty ( n )", 16.0), stamp=running_in(marked_debt),
                key_version=1)
    before = (marked_debt / MARKS).stat().st_mtime_ns

    code, out, err = run(["verify", "--reuse-artifacts", "--json"], marked_debt, capsys)

    assert (code, err) == (0, "")
    assert (marked_debt / MARKS).stat().st_mtime_ns == before, "the file was rewritten"
    assert json.loads(out)["ratchet_changes"] is None


def test_a_green_run_with_nothing_to_move_prints_no_ratchet_suffix(marked_debt, capsys):
    write_marks(marked_debt, ("src/app.ts", "knotty ( n )", 16.0), stamp=running_in(marked_debt),
                key_version=1)

    _, out, _ = run(["verify", "--reuse-artifacts"], marked_debt, capsys)

    assert "ratchet:" not in out and "git add" not in out, out


def test_a_single_number_file_this_crapkit_runs_converts_on_the_first_passing_verify(
        marked_debt, capsys, monkeypatch):
    """A 0.8.1 file whose one number this crapkit runs needs no reseed: the
    pass that moves no mark rewrites it with one stamp per scope and says
    `restamped`, and the next verify passes with no warning and no rewrite."""
    from crapkit.coverage_format import READER_VERSIONS

    monkeypatch.setitem(READER_VERSIONS, "istanbul", 1)
    write_marks(marked_debt, ("src/app.ts", "knotty ( n )", 16.0),
                stamp=single_number(ANALYSIS_VERSIONS["typescript"], running_in(marked_debt).lizard),
                key_version=1)

    code, out, err = run(["verify", "--reuse-artifacts"], marked_debt, capsys)

    assert code == 0, out + err
    assert f"ratchet: restamped -> git add {MARKS}" in out, out
    text = (marked_debt / MARKS).read_text(encoding="utf-8")
    assert read_stamp(text) == running_in(marked_debt), text
    assert "src/app.ts\tknotty ( n )\t16.0000\n" in text
    converted = (marked_debt / MARKS).read_bytes()
    code, out, err = run(["verify", "--reuse-artifacts"], marked_debt, capsys)
    assert (code, err) == (0, ""), out + err
    assert "ratchet:" not in out and (marked_debt / MARKS).read_bytes() == converted, out


def test_no_tighten_leaves_a_single_number_file_byte_identical(marked_debt, capsys, monkeypatch):
    """So a 0.8.x checkout that shares the file still reads it."""
    from crapkit.coverage_format import READER_VERSIONS

    monkeypatch.setitem(READER_VERSIONS, "istanbul", 1)
    write_marks(marked_debt, ("src/app.ts", "knotty ( n )", 16.0),
                stamp=single_number(ANALYSIS_VERSIONS["typescript"], running_in(marked_debt).lizard),
                key_version=1)
    before = (marked_debt / MARKS).read_bytes()

    code, out, err = run(["verify", "--reuse-artifacts", "--no-tighten"], marked_debt, capsys)

    assert code == 0, out + err
    assert (marked_debt / MARKS).read_bytes() == before
    assert "ratchet:" not in out, out


def _crlf_marks(repo, *entries: tuple[str, str, float]) -> bytes:
    """The marks file as a Windows checkout under core.autocrlf=true holds it."""
    data = dump_ratchet([RatchetEntry(*e) for e in entries], stamp=running_in(repo), key_version=1,
                        file_name=MARKS).replace("\n", "\r\n").encode("utf-8")
    (repo / MARKS).write_bytes(data)
    return data


def test_a_crlf_checkout_with_nothing_to_move_leaves_the_marks_file_alone(marked_debt, capsys):
    """Line endings are the checkout's, not the marks': a green run that moved no
    mark rewrote the file as LF and asked for a `git add` of a diff git showed as
    empty."""
    before = _crlf_marks(marked_debt, ("src/app.ts", "knotty ( n )", 16.0))

    code, out, err = run(["verify", "--reuse-artifacts", "--json"], marked_debt, capsys)

    assert (code, err) == (0, "")
    assert json.loads(out)["ratchet_changes"] is None
    assert (marked_debt / MARKS).read_bytes() == before, "the file was rewritten"


def test_a_crlf_checkout_keeps_its_line_endings_through_a_tighten(marked_debt, capsys):
    _crlf_marks(marked_debt, ("src/app.ts", "knotty ( n )", 100.0))

    code, out, err = run(["verify", "--reuse-artifacts"], marked_debt, capsys)

    assert (code, err) == (0, "")
    assert "ratchet: 0 dropped, 1 tightened" in out, out
    data = (marked_debt / MARKS).read_bytes()
    assert b"knotty ( n )\t16.0000\r\n" in data and data.count(b"\n") == data.count(b"\r\n"), data


def test_a_marks_file_written_before_stamping_is_restamped_and_says_so(marked_debt, capsys):
    """The one rewrite that moves no mark: a legacy file gains the stamp line.
    `0 dropped, 0 tightened` explained nothing about the dirty file it left."""
    write_marks(marked_debt, ("src/app.ts", "knotty ( n )", 16.0), stamp=MetricStamp.NONE)

    code, out, err = run(["verify", "--reuse-artifacts"], marked_debt, capsys)

    assert code == 0
    assert "carries no metric stamp" in err, err
    assert f"(0 changed files) ratchet: restamped -> git add {MARKS}" in out, out
    assert read_stamp((marked_debt / MARKS).read_text(encoding="utf-8")) == running_in(marked_debt)


def test_a_green_run_never_creates_a_marks_file_to_hold_zero_marks(baselined, capsys):
    """A clean CI checkout used to end with an untracked marks file holding a
    stamp, a header and no rows."""
    assert not (baselined / MARKS).exists()

    code, out, _ = run(["verify", "--reuse-artifacts"], baselined, capsys)

    assert code == 0
    assert not (baselined / MARKS).exists(), "verify created a marks file with no marks in it"
    assert "ratchet:" not in out, out


# --- standing debt no mark covers ---------------------------------------------
#
# Legacy debt is trend, not a blocker, until touched (test_verify.py). What that
# leaves is a function over its ceiling with no mark: the gate never looks at it
# and the ratchet has nothing to compare, so coverage rot on it passes unseen.
# A header-only marks file cannot say whether seed ran. verify counts it.

def _standing_debt(repo, capsys):
    """knotty committed BEFORE the baseline: over the ceiling, untouched by the
    diff verify will judge, and no marks file in sight."""
    add_knotty(repo)
    commit_all(repo, "knotty lands before the baseline")
    seed_artifacts(repo)
    assert main(["coverage", "--reuse-artifacts", "--repo", str(repo)]) == 0
    capsys.readouterr()
    return repo


def test_over_ceiling_functions_with_no_mark_are_counted_on_stderr(repo, capsys):
    code, out, err = run(["verify", "--reuse-artifacts", "--json"], _standing_debt(repo, capsys),
                         capsys)

    assert code == 0, err
    assert "warning: 1 function(s) over the ceiling carry no ratchet mark" in err, err
    assert "coverage loss included" in err and "ratchet seed" in err, err
    assert json.loads(out)["unmarked_over_target"] == 1


def test_the_standing_debt_line_names_the_functions_it_counts(repo, capsys):
    """A count alone sent the reader to `worklist` to find out which ones."""
    _, _, err = run(["verify", "--reuse-artifacts"], _standing_debt(repo, capsys), capsys)

    assert ("warning: 1 function(s) over the ceiling carry no ratchet mark "
            "(src/app.ts knotty ( n )), so a rise") in err, err


def test_past_three_unmarked_functions_the_debt_line_counts_the_rest(capsys):
    from crapkit.score import ScoredRow

    rows = [ScoredRow("src", f"src/{n}.ts", f"{n} ( )", 1, 9, 9, 9, 9, 9, 0, 0, 0.0,
                      "untested", 90.0, "decompose") for n in "abcd"]

    verifying._warn_standing_debt(rows)

    assert ("(src/a.ts a ( ), src/b.ts b ( ), src/c.ts c ( ) and 1 more), so a rise"
            in capsys.readouterr().err)


def test_a_mark_on_the_standing_debt_silences_the_count(repo, capsys):
    """The count reads the marks file the way the gate does, by ratchet key."""
    _standing_debt(repo, capsys)
    write_marks(repo, ("src/app.ts", "knotty ( n )", 16.0))

    code, out, err = run(["verify", "--reuse-artifacts", "--json"], repo, capsys)

    assert code == 0, err
    assert "carry no ratchet mark" not in err, err
    assert json.loads(out)["unmarked_over_target"] == 0


def test_a_clean_tree_owes_no_standing_debt_line(baselined, capsys):
    """Nothing over the ceiling, no marks file: silence, and a zero in the JSON.
    A header-only marks file is the correct state of a repo with no debt."""
    code, out, err = run(["verify", "--reuse-artifacts", "--json"], baselined, capsys)

    assert (code, err) == (0, "")
    assert json.loads(out)["unmarked_over_target"] == 0


def test_the_ok_line_names_the_failures_the_verdict_forgives():
    """`verify OK` printed beside three failing tests during the 0.7.2 release, and
    nothing on that line said so; the blocker surfaced only in the runs ledger."""
    from crapkit.cli import verifying

    assert verifying._forgiven_suffix({"forgiven_failures": []}) == ""
    assert verifying._forgiven_suffix({}) == ""
    one = verifying._forgiven_suffix({"forgiven_failures": ["tests.unit.test_a::test_b"]})
    assert one == " (1 unchanged failure forgiven, first tests.unit.test_a::test_b)"
    many = verifying._forgiven_suffix({"forgiven_failures": ["a::b", "c::d", "e::f"]})
    assert many == " (3 unchanged failures forgiven, first a::b)"
