"""A coverage run on a dirty tree says so, and no verify, seed or prune takes it for HEAD's.

A run records HEAD's sha because git reads it. Before the `dirty` flag the sha
was the whole record, so a run that measured an uncommitted `fresh(a, b)` read
as a measurement of HEAD: it became the next baseline, seed signed its numbers,
and verify judged later diffs from bytes no commit holds. The flag comes from
the run's content record (the git blob id of every scored file as the run read
it) against HEAD's tree, so the rule is the blob id and never `git status`.

Each tree state below is also checked against git itself, with no crapkit code
in the way: `git ls-files --error-unmatch` (is the file tracked at all) and
`git diff --quiet HEAD` (does it differ from HEAD) over the files the run scored.
"""
from __future__ import annotations

from contextlib import closing
import json
import os
from pathlib import Path
import subprocess

import pytest

from crapkit.cli import main
from crapkit.store import (SnapshotStore, admit_baseline, dirty_note, passed_dirty,
                           pick_baseline, prune_keep_set)

TOML = """[crapkit]
target = 6

[[scope]]
name = "src"
paths = ["src"]
languages = ["python"]
coverage_optional = true
"""

APP = "def grade(score):\n    if score > 50:\n        return 'pass'\n    return 'fail'\n"
FRESH = "\n\ndef fresh(a, b):\n    if a > b:\n        return a\n    return b\n"


def git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com",
                           "-c", "commit.gpgsign=false", *args],
                          cwd=root, check=True, capture_output=True)


def write(path: Path, text: str, newline: str = "\n") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.replace("\n", newline).encode("utf-8"))


def make_repo(root: Path, *, autocrlf: str = "false", newline: str = "\n") -> Path:
    root.mkdir(parents=True)
    git(root, "init", "-q")
    git(root, "config", "core.autocrlf", autocrlf)
    write(root / "crapkit.toml", TOML, newline)
    write(root / "src" / "app.py", APP, newline)
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "seed")
    return root


@pytest.fixture()
def repo(tmp_path) -> Path:
    return make_repo(tmp_path / "repo")


def coverage(root: Path, capsys, *flags: str) -> tuple[int, str]:
    capsys.readouterr()
    code = main(["coverage", "--repo", str(root), *flags])
    return code, capsys.readouterr().out


def stored_runs(root: Path) -> list[dict]:
    with closing(SnapshotStore(root / ".crapkit" / "crap.sqlite")) as store:
        return store.list_runs()


def scored_paths(root: Path, run_id: int) -> list[str]:
    with closing(SnapshotStore(root / ".crapkit" / "crap.sqlite")) as store:
        return sorted(store.run_sources(run_id))


def git_says_dirty(root: Path, paths: list[str]) -> bool:
    """The independent oracle: a scored file git does not track, or one whose
    content differs from HEAD. The refresh first makes git's stat cache agree
    with the bytes, so a touched file reads as git's content answer."""
    subprocess.run(["git", "update-index", "-q", "--refresh"], cwd=root, capture_output=True)
    for path in paths:
        tracked = subprocess.run(["git", "ls-files", "--error-unmatch", "--", path],
                                 cwd=root, capture_output=True).returncode == 0
        differs = subprocess.run(["git", "diff", "--quiet", "HEAD", "--", path],
                                 cwd=root, capture_output=True).returncode != 0
        if not tracked or differs:
            return True
    return False


# --- the tree states ------------------------------------------------------------------------

def _clean(root: Path) -> None:
    pass


def _edited(root: Path) -> None:
    """The mission-5 probe: a new function, uncommitted."""
    with (root / "src" / "app.py").open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(FRESH)


def _staged(root: Path) -> None:
    _edited(root)
    git(root, "add", "src/app.py")


def _untracked(root: Path) -> None:
    """A new file in a scope that git does not track: the inventory scores the
    files git lists, so the run never reads it and its numbers hold none of it."""
    write(root / "src" / "extra.py", "def extra(x):\n    return x\n")


def _added(root: Path) -> None:
    """The same file once `git add` puts it in the index: scored, at a path
    HEAD's tree does not hold."""
    _untracked(root)
    git(root, "add", "src/extra.py")


def _touched(root: Path) -> None:
    """The same bytes with a new mtime: git's stat check calls it modified."""
    path = root / "src" / "app.py"
    path.write_bytes(path.read_bytes())
    later = path.stat().st_mtime + 120
    os.utime(path, (later, later))


def _unscored_only(root: Path) -> None:
    """What init leaves: an edited crapkit.toml and an untracked .gitignore."""
    write(root / "crapkit.toml", TOML + "\n# a note\n")
    write(root / ".gitignore", ".crapkit/\n")


STATES = {"clean": (_clean, False), "edited": (_edited, True), "staged": (_staged, True),
          "added": (_added, True), "untracked": (_untracked, False),
          "touched": (_touched, False),
          "unscored only": (_unscored_only, False)}


@pytest.mark.parametrize("state", list(STATES))
def test_the_run_records_dirty_as_git_reads_the_scored_files(repo, capsys, state):
    change, expected = STATES[state]
    change(repo)

    code, out = coverage(repo, capsys, "--json")

    run = stored_runs(repo)[-1]
    assert code == 0
    assert (json.loads(out)["dirty"], run["dirty"]) == (expected, expected)
    assert git_says_dirty(repo, scored_paths(repo, run["id"])) is expected


def test_a_crlf_checkout_under_autocrlf_with_no_edit_is_clean(tmp_path, capsys):
    """The content record hashes through git's clean filter, so the CRLF bytes
    on disk hold the LF blob HEAD holds. A touch sends the file through the hash
    rather than the index's cached id."""
    root = make_repo(tmp_path / "repo", autocrlf="true", newline="\r\n")
    _touched(root)

    code, out = coverage(root, capsys, "--json")

    assert (code, json.loads(out)["dirty"]) == (0, False)
    assert git_says_dirty(root, scored_paths(root, stored_runs(root)[-1]["id"])) is False


def test_the_run_line_says_dirty_only_on_a_dirty_run(repo, capsys):
    _, clean = coverage(repo, capsys)
    _edited(repo)
    _, dirty = coverage(repo, capsys)

    assert clean.startswith("run 1 @ ") and "dirty" not in clean.splitlines()[0]
    assert dirty.splitlines()[0].startswith("run 2 @ ")
    assert " (dirty: measured uncommitted edits): " in dirty.splitlines()[0]


def test_runs_list_carries_the_flag_and_marks_the_clean_run_baseline(repo, capsys):
    coverage(repo, capsys)
    _edited(repo)
    coverage(repo, capsys)

    capsys.readouterr()
    assert main(["runs", "list", "--repo", str(repo), "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)["runs"]
    assert main(["runs", "list", "--repo", str(repo)]) == 0
    lines = capsys.readouterr().out.splitlines()

    assert [(r["id"], r["dirty"], r["baseline"]) for r in listed] == [(1, False, True),
                                                                      (2, True, False)]
    assert lines[0].endswith("  baseline") and lines[1].endswith("  dirty")


def test_a_run_with_no_content_record_or_a_commit_git_cannot_list_reads_clean(repo):
    """The flag only ever passes a run over, so what git cannot answer is clean."""
    from crapkit.cli.scoring import _measured_uncommitted

    record = {"src/app.py": "0" * 40}

    assert _measured_uncommitted(repo, "HEAD", None) is False
    assert _measured_uncommitted(repo, "HEAD", record) is True
    assert _measured_uncommitted(repo, "f" * 40, record) is False


# --- verify, seed and prune pass a dirty run over -----------------------------------------

def call(capsys, *argv: str) -> tuple[int, str, str]:
    capsys.readouterr()
    code = main(list(argv))
    said = capsys.readouterr()
    return code, said.out, said.err


def named(stderr: str, run_id: int) -> list[str]:
    return [line for line in stderr.splitlines() if f"run {run_id} measured uncommitted edits" in line]


@pytest.fixture()
def probed(repo, capsys) -> Path:
    """Run 1 measured HEAD; run 2 measured an uncommitted fresh(a, b) on top of it."""
    coverage(repo, capsys)
    _edited(repo)
    coverage(repo, capsys)
    return repo


def test_verify_measures_against_the_clean_run_and_names_the_dirty_one(probed, capsys):
    code, out, err = call(capsys, "verify", "--json", "--no-tighten", "--repo", str(probed))

    assert (code, json.loads(out)["baseline_run"]) == (0, 1), out + err
    assert len(named(err, 2)) == 1 and named(err, 2)[0].startswith("warning: run 2 measured"), err
    assert stored_runs(probed)[-1]["dirty"] is True, "the verify measured the edit too"


def test_verify_base_passes_over_the_dirty_run_at_the_fork_point(probed, capsys):
    head = git(probed, "rev-parse", "HEAD").stdout.decode().strip()

    code, out, err = call(capsys, "verify", "--base", head, "--json", "--no-tighten",
                          "--repo", str(probed))

    assert (code, json.loads(out)["baseline_run"]) == (0, 1), out + err
    assert len(named(err, 2)) == 1, err


def test_seed_and_prune_read_the_run_verify_reads(probed, capsys):
    seeded = call(capsys, "ratchet", "seed", "--repo", str(probed))
    pruned = call(capsys, "ratchet", "prune", "--repo", str(probed))
    by_name = call(capsys, "ratchet", "seed", "--baseline", "2", "--repo", str(probed))

    for code, out, err in (seeded, pruned):
        assert code == 0 and " vs run 1 (" in out and len(named(err, 2)) == 1, out + err
    assert by_name[0] == 0 and " vs run 2 (" in by_name[1] and named(by_name[2], 2) == []


def test_a_store_whose_only_trusted_run_is_dirty_refuses_and_names_it(repo, capsys):
    _edited(repo)
    coverage(repo, capsys)

    verified = call(capsys, "verify", "--repo", str(repo))
    seeded = call(capsys, "ratchet", "seed", "--repo", str(repo))
    head = git(repo, "rev-parse", "HEAD").stdout.decode().strip()
    based = call(capsys, "verify", "--base", head, "--repo", str(repo))

    for code, _, err in (verified, seeded, based):
        assert code == 1 and "run 1 measured uncommitted edits" in err, err
        assert "no clean run is left to use" in err and "`--baseline 1`" in err, err


def test_verify_base_with_no_run_behind_the_fork_point_says_so(repo, capsys):
    """The fork point is the parent of the only run's commit: nothing is behind it."""
    fork = git(repo, "rev-parse", "HEAD").stdout.decode().strip()
    write(repo / "src" / "later.py", "def later(x):\n    return x\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "later")
    coverage(repo, capsys)

    code, _, err = call(capsys, "verify", "--base", fork, "--repo", str(repo))

    assert code == 1 and f"no trusted scored run at or behind {fork[:11]}" in err, err


# --- the pick -------------------------------------------------------------------------------

def _run(rid: int, kind: str = "coverage", ok: bool | None = None, *, dirty: bool = False,
         findings: int = 0, lanes=("py",)) -> dict:
    return {"id": rid, "kind": kind, "verdict_ok": ok, "dirty": dirty, "findings": findings,
            "commit": f"{rid:02d}" * 20, "lanes": dict.fromkeys(lanes, {}), "tool_versions": {}}


CLEAN1, CLEAN3 = _run(1), _run(3)
DIRTY1, DIRTY2, DIRTY3, DIRTY4 = (_run(n, dirty=True) for n in (1, 2, 3, 4))
FAILED2 = _run(2, "verify", False, findings=1)
PASSED_DIRTY2 = _run(2, "verify", True, dirty=True)
PARTIAL2, PARTIAL3 = _run(2, "partial"), _run(3, "partial")

USING_1 = f"using run 1 @ {'01' * 5}0 instead"
# (runs, the run picked, the taint rule's skipped and blocker, the dirty warning or None)
PICKS = {
    "clean": ([CLEAN1], 1, None, None, None),
    "dirty over clean": ([CLEAN1, DIRTY2], 1, None, None,
                         f"run 2 measured uncommitted edits, so it is not the baseline - {USING_1}"),
    "only dirty": ([DIRTY1], None, None, None,
                   "run 1 measured uncommitted edits, so it is not the baseline - no clean run is "
                   "left to use"),
    "clean over dirty": ([DIRTY1, _run(2)], 2, None, None, None),
    "failed verify": ([CLEAN1, FAILED2, CLEAN3], 1, 3, 2, None),
    # the taint rule runs first: the dirty run a failure stands in front of is
    # the run the taint warning names, beside the dirty warning
    "failed verify then dirty": ([CLEAN1, FAILED2, DIRTY3], 1, 3, 2,
                                 f"run 3 measured uncommitted edits, so it is not the baseline - "
                                 f"{USING_1}"),
    "partial": ([CLEAN1, PARTIAL2], 1, None, None, None),
    "dirty then partial": ([CLEAN1, DIRTY2, PARTIAL3], 1, None, None,
                           f"run 2 measured uncommitted edits, so it is not the baseline - {USING_1}"),
    "two dirty": ([CLEAN1, PASSED_DIRTY2, DIRTY3], 1, None, None,
                  f"runs 2, 3 measured uncommitted edits, so they are not the baseline - {USING_1}"),
    "a dirty passing verify still clears a failure": ([CLEAN1, FAILED2, _run(3, "verify", True,
                                                                             dirty=True),
                                                       _run(4)], 4, None, None, None),
    "failed, clean, dirty": ([CLEAN1, FAILED2, CLEAN3, DIRTY4], 1, 4, 2,
                             f"run 4 measured uncommitted edits, so it is not the baseline - "
                             f"{USING_1}"),
    "a dirty passing verify answers the failure in front of the clean run":
        ([CLEAN1, FAILED2, CLEAN3, _run(4, "verify", True, dirty=True)], 3, None, None,
         f"run 4 measured uncommitted edits, so it is not the baseline - using run 3 @ "
         f"{'03' * 5}0 instead"),
}


@pytest.mark.parametrize("case", list(PICKS))
def test_pick_baseline_passes_over_a_dirty_run_and_names_it(case):
    runs, picked, skipped, blocker, warning = PICKS[case]

    pick = pick_baseline(runs)
    passed = passed_dirty(runs, pick.run)

    assert tuple(r["id"] if r else None for r in pick) == (picked, skipped, blocker)
    if warning is None:
        assert passed == []
        return
    note = dirty_note(passed, pick.run)
    assert note.startswith(warning)
    assert note.endswith(f"pass `--baseline {passed[-1]['id']}` to use run "
                         f"{passed[-1]['id']} deliberately.")


def test_a_dirty_run_on_history_head_does_not_hold_is_not_named():
    runs = [CLEAN1, DIRTY2, DIRTY3]
    behind = lambda run: run["id"] != 3  # noqa: E731

    pick = pick_baseline(runs, behind)

    assert pick.run["id"] == 1
    assert [r["id"] for r in passed_dirty(runs, pick.run, behind)] == [2]


def test_a_dirty_passing_verify_off_head_s_history_answers_nothing():
    runs = [CLEAN1, FAILED2, CLEAN3, _run(4, "verify", True, dirty=True)]
    behind = lambda run: run["id"] != 4  # noqa: E731

    pick = pick_baseline(runs, behind)

    assert tuple(r["id"] if r else None for r in pick) == (1, 3, 2)


def test_seed_is_pinned_only_by_a_failure_no_verify_answered():
    """[clean, failed verify, dirty passing verify]: the pick reads run 1 for
    the dirt, and verify run 3 answered run 2, so no failure pins seed there."""
    from crapkit.cli.ratchet_cmds import _pinning_verify

    answered = [CLEAN1, FAILED2, _run(3, "verify", True, dirty=True)]
    standing = [CLEAN1, FAILED2]

    assert _pinning_verify(pick_baseline(answered), answered) is None
    assert _pinning_verify(pick_baseline(standing), standing)["id"] == 2


def test_baseline_id_admits_a_dirty_run():
    assert admit_baseline([CLEAN1, DIRTY2], 2, none_trusted="none")["id"] == 2


def test_a_prune_keeps_the_dirty_runs_the_warning_names():
    runs = [CLEAN1, DIRTY2, DIRTY3, DIRTY4, _run(5, "inventory", lanes=())]

    assert prune_keep_set(runs, set(), keep=1) == {1, 2, 3, 4, 5}


# --- the store ------------------------------------------------------------------------------

def test_a_store_written_before_the_column_opens_and_reads_clean(tmp_path):
    path = tmp_path / "crap.sqlite"
    store = SnapshotStore(path)
    with closing(store._conn):
        store.write_run(commit="c1", tool_versions={}, rows=[], kind="coverage")
        store._conn.execute("ALTER TABLE runs DROP COLUMN dirty")
        store._conn.commit()

    with closing(SnapshotStore(path)) as reopened:
        later = reopened.write_run(commit="c2", tool_versions={}, rows=[], dirty=True)
        assert [(r["id"], r["dirty"]) for r in reopened.list_runs()] == [(1, False), (later, True)]


def test_an_older_crapkit_writes_and_reads_a_store_this_one_wrote(tmp_path):
    """0.8.1 names its columns on insert and on select, so the column it does
    not know takes its default and stays out of its reads."""
    path = tmp_path / "crap.sqlite"
    with closing(SnapshotStore(path)) as store:
        store.write_run(commit="c1", tool_versions={}, rows=[], dirty=True)
        store._conn.execute("INSERT INTO runs (commit_sha, tool_versions, lanes, kind) "
                            "VALUES ('c2', '{}', '{}', 'coverage')")
        store._conn.commit()
        old_read = store._conn.execute(
            "SELECT id, commit_sha, tool_versions, lanes, kind, verdict_ok, findings, created_at "
            "FROM runs ORDER BY id").fetchall()

    with closing(SnapshotStore(path)) as store:
        assert [(r["id"], r["dirty"]) for r in store.list_runs()] == [(1, True), (2, False)]
    assert [row[:2] for row in old_read] == [(1, "c1"), (2, "c2")]
