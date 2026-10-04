"""One freshness verdict per lane per command, and the limits its proof names.

lane_freshness.Freshness reads the stamp file once and answers every reader
from it: the `--reuse-artifacts` warning, the dark-line note, the report
banner and `--reuse-unchanged`. The reuse line names what the proof leaves
out, so an edit there (a gitignored file the suite reads, a tool outside the
repository, an inherited variable an inputs lane does not declare) is a
limit the reader was told about rather than a silent stale reuse.
"""
from __future__ import annotations

import re
import warnings
from pathlib import Path

import pytest

import stale_tree
from stale_tree import REL

INPUTS = ("src", "make_cov.py")


def _reuse_line(root: Path, capsys) -> str:
    from crapkit.cli.scoring import _run_lanes

    cfg = stale_tree.config(root)
    capsys.readouterr()
    _run_lanes(root, cfg.lanes, False, cfg.scope_paths, reuse_unchanged=True)
    return "\n".join(line for line in capsys.readouterr().err.splitlines() if "lane 'unit':" in line)


# --- one stamp read per command -------------------------------------------------

@pytest.fixture()
def stamp_reads(monkeypatch):
    """Every read of .crapkit/artifacts.json, through each module that asks."""
    import crapkit.lane_freshness as lane_freshness
    import crapkit.lane_stamps as lane_stamps
    import crapkit.lanes as lanes

    calls = []
    real = lane_stamps.read

    def counted(root):
        calls.append(root)
        return real(root)

    for module in (lane_stamps, lane_freshness, lanes):
        monkeypatch.setattr(module, "read", counted)
    return calls


def test_a_coverage_run_reads_the_stamps_once_and_once_more_to_merge_its_write(tmp_path, stamp_reads):
    from crapkit.cli.scoring import _run_lanes

    root = stale_tree.measure(stale_tree.build(tmp_path / "repo"))
    cfg = stale_tree.config(root)
    stamp_reads.clear()

    _run_lanes(root, cfg.lanes, False, cfg.scope_paths, reuse_unchanged=True)

    assert len(stamp_reads) == 1, "reuse decisions, the run and its stamp read one snapshot"
    _run_lanes(root, cfg.lanes, False, cfg.scope_paths)
    assert len(stamp_reads) == 3, "a run that stamps reads once to judge and once to merge"


def test_the_dark_line_readers_read_the_stamps_once(tmp_path, stamp_reads):
    from crapkit.uncovered import load_uncovered

    root = stale_tree.measure(stale_tree.build(tmp_path / "repo"))
    stamp_reads.clear()

    lines = load_uncovered(root, stale_tree.config(root))
    lines.note_for(REL)
    lines.in_span(REL, 1, 20)

    assert len(stamp_reads) == 1


# --- what the reuse line says it did not prove ----------------------------------

def _ignored_file_read(root: Path) -> None:
    stale_tree.write(root / "local.settings", "mode=b\n")


def _tool_outside(root: Path) -> None:
    """A tool the lane runs from outside the repository changed."""
    stale_tree.write(root.parent / "tool" / "version.txt", "2\n")


def _inherited_variable(monkeypatch) -> None:
    monkeypatch.setenv("CRAPKIT_FRESHNESS_TOOL", "b")


# (lane kind, what moved outside the proof): every row reuses, and says why it may
LIMITS = {
    "whole-tree/ignored-file-the-lane-reads": ((), _ignored_file_read),
    "whole-tree/tool-outside-tree-changes": ((), _tool_outside),
    "inputs/ignored-file-under-inputs": (INPUTS, lambda root: stale_tree.write(
        root / "src" / "local.settings", "mode=b\n")),
    "inputs/inherited-env-changes": (INPUTS, None),
}
LEAVES_OUT = {(): "its proof leaves out gitignored files and anything outside the repository",
              INPUTS: ("its proof leaves out gitignored files, files outside its inputs and "
                       "inherited environment variables")}


@pytest.mark.parametrize("row", sorted(LIMITS))
def test_a_reuse_names_what_its_proof_leaves_out(row, tmp_path, monkeypatch, capsys):
    """An ignored file, a tool outside the tree and an inherited variable: the
    change is outside the proof by design, and the line that reuses says so."""
    inputs, act = LIMITS[row]
    monkeypatch.setenv("CRAPKIT_FRESHNESS_TOOL", "a")
    root = stale_tree.measure(stale_tree.build(
        tmp_path / "repo", inputs=inputs, extra={"local.settings": "mode=a\n",
                                                 "src/local.settings": "mode=a\n"},
        ignore=".crapkit/\ncoverage/\nlocal.settings\n"))
    if act is None:
        _inherited_variable(monkeypatch)
    else:
        act(root)

    line = _reuse_line(root, capsys)

    assert "measurement inputs unchanged; reusing without rerun (artifact built at " in line, line
    assert line.endswith(LEAVES_OUT[inputs]), line


def test_a_same_size_edit_under_the_old_time_reuses_as_the_named_limit(tmp_path, capsys):
    """The proof trusts git's stat cache: a same-size edit whose old
    modification time was put back looks untouched to it (docs/lanes.md)."""
    root = stale_tree.EVENTS["same-size-one-tick"].prepare(tmp_path)

    assert "reusing without rerun" in _reuse_line(root, capsys)


# --- a stamp that holds no proof says why ------------------------------------------

@pytest.mark.parametrize("inputs", [(), INPUTS], ids=["whole-tree", "inputs"])
def test_a_stamp_measured_over_uncommitted_changes_names_them(inputs, tmp_path, capsys):
    root = stale_tree.build(tmp_path / "repo", inputs=inputs)
    stale_tree.write(root / "src" / "draft.ts", "export const d = 1;\n")
    stale_tree.measure(root)
    (root / "src" / "draft.ts").unlink()

    line = _reuse_line(root, capsys)

    assert line.endswith("rerunning: its stamp holds no proof: it was measured with 1 "
                         "uncommitted change(s): src/draft.ts"), line


def test_a_stamp_from_before_the_reason_was_recorded_keeps_the_old_sentence(tmp_path, capsys):
    from crapkit.lanes import write_stamps

    root = stale_tree.measure(stale_tree.build(tmp_path / "repo"))
    stamps = stale_tree.stamp(root)
    stamps["coverage/coverage-final.json"].update(proof="", proof_parts={})
    stamps["coverage/coverage-final.json"].pop("unproved", None)
    (root / ".crapkit" / "artifacts.json").unlink()
    write_stamps(root, stamps)

    assert _reuse_line(root, capsys).endswith(
        "its stamp holds no proof: it was measured with uncommitted changes, or by a crapkit "
        "that recorded none")


# --- the verdict for a stamp that records only a commit -------------------------------

def _legacy(root: Path, commit: str | None = None) -> Path:
    from crapkit.lanes import write_stamps

    stamps = stale_tree.stamp(root)
    entry = stamps["coverage/coverage-final.json"]
    entry.pop("blobs")
    if commit:
        entry["commit"] = commit
    (root / ".crapkit" / "artifacts.json").unlink()
    write_stamps(root, stamps)
    return root


def test_a_legacy_stamp_whose_commit_the_clone_lacks_says_git_cannot_answer(tmp_path):
    """A shallow CI clone with .crapkit/ restored: "not behind HEAD" was false,
    and the commit is simply not here."""
    from crapkit.lane_freshness import Freshness

    root = _legacy(stale_tree.measure(stale_tree.build(tmp_path / "repo")), "f" * 40)
    cfg = stale_tree.config(root)

    with Freshness(root, cfg.lanes, cfg.scope_paths) as fresh:
        why = fresh.lines(cfg.lanes[0])

    assert why == "git cannot say which files in its scopes changed since fffffffffff, which this clone does not hold"


def test_the_warning_and_the_note_give_one_answer_for_a_legacy_stamp(tmp_path, capsys):
    """The warning ran no ancestry check and the note did, so after an amend
    one said nothing and the other called the lane stale."""
    from crapkit.lane_freshness import Freshness
    from crapkit.lanes import _warn_stale_artifact

    root = _legacy(stale_tree.measure(stale_tree.build(tmp_path / "repo")))
    stale_tree.git(root, "commit", "-q", "--amend", "-m", "amended")
    cfg = stale_tree.config(root)
    lane = cfg.lanes[0]

    with Freshness(root, cfg.lanes, cfg.scope_paths) as fresh:
        _warn_stale_artifact(None, lane, cfg.scope_paths, fresh)
        note = fresh.lines(lane)

    assert "which is not behind HEAD" in note
    assert note in capsys.readouterr().err


# --- the library shim ------------------------------------------------------------------

def test_lane_sources_unchanged_still_answers_and_warns_that_it_goes_in_0_9(tmp_path):
    from crapkit.lanes import lane_sources_unchanged

    root = stale_tree.measure(stale_tree.build(tmp_path / "repo"))
    cfg = stale_tree.config(root)

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        fresh = lane_sources_unchanged(root, cfg.lanes[0], cfg.scope_paths)
        stale_tree.write(root / REL, stale_tree.APP_TS + "// edited\n")
        moved = lane_sources_unchanged(root, cfg.lanes[0], cfg.scope_paths)

    assert (fresh, moved) == (True, False)
    assert [w.category for w in caught] == [DeprecationWarning, DeprecationWarning]
    assert "goes in 0.9" in str(caught[0].message)


def _staleness_read(root: Path, cfg, own_facts: bool):
    """0.8.0's calling pattern: the reads opened once for every lane, then
    handed to lane_sources_unchanged, with or without the caller's own facts."""
    from crapkit import lanes
    from crapkit.gitio import GitFacts

    git = GitFacts(root) if own_facts else None
    with lanes.staleness_reads(root, cfg.lanes, cfg.scope_paths, git) as facts:
        return lanes.lane_sources_unchanged(root, cfg.lanes[0], cfg.scope_paths, facts)


@pytest.mark.parametrize("own_facts", [False, True], ids=["reads-of-its-own", "callers-facts"])
def test_staleness_reads_still_serves_the_0_8_0_pattern_and_warns_that_it_goes_in_0_9(tmp_path, own_facts):
    root = stale_tree.measure(stale_tree.build(tmp_path / "repo"))
    cfg = stale_tree.config(root)

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        fresh = _staleness_read(root, cfg, own_facts)
        stale_tree.write(root / REL, stale_tree.APP_TS + "// edited\n")
        moved = _staleness_read(root, cfg, own_facts)

    shim = [str(w.message) for w in caught if "staleness_reads" in str(w.message)]
    assert (fresh, moved) == (True, False)
    assert len(shim) == 2 and "goes in 0.9" in shim[0]
    assert {w.category for w in caught} == {DeprecationWarning}


def test_the_lanes_page_quotes_the_reuse_line_a_lane_prints(tmp_path, capsys):
    page = (Path(__file__).resolve().parents[2] / "docs" / "lanes.md").read_text(encoding="utf-8")
    root = stale_tree.measure(stale_tree.build(tmp_path / "repo"))

    line = _reuse_line(root, capsys)
    tail = line.split("(artifact built at ", 1)[1].split(")", 1)[1]

    assert f"reusing without rerun (artifact built at 525a3276065){tail}\n" in page, line


# --- the line verdict as a record ------------------------------------------------------
#
# Each row: how the repo gets there, whether a stamp vouches for the artifact on
# disk, the LineVerdict fields (fresh, changed, state; git_error is set exactly
# for the git_error rows), and the sentence `lines` printed before the record
# existed. {c} stands for the stamp commit's first 11 characters, {e} for git's
# message.

ARTIFACT = "coverage/coverage-final.json"
ADDED = "src/added.ts"
GONE = "src/gone.ts"


def _measured(tmp_path: Path, **build_args) -> Path:
    return stale_tree.measure(stale_tree.build(tmp_path / "repo", **build_args))


def _no_git(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))


def _row_touch(tmp_path, monkeypatch):
    return stale_tree.EVENTS["touch"].prepare(tmp_path)


def _row_edit(tmp_path, monkeypatch):
    return stale_tree.EVENTS["content-change"].prepare(tmp_path)


def _row_delete_and_add(tmp_path, monkeypatch):
    root = _measured(tmp_path, extra={GONE: "export const gone = 1;\n"})
    (root / GONE).unlink()
    stale_tree.write(root / ADDED, "export const added = 1;\n")
    return root


def _row_crlf(tmp_path, monkeypatch):
    return stale_tree.EVENTS["crlf-autocrlf-true"].prepare(tmp_path)


def _row_legacy_untouched(tmp_path, monkeypatch):
    return _legacy(_measured(tmp_path))


def _row_legacy_edit(tmp_path, monkeypatch):
    root = _legacy(_measured(tmp_path))
    stale_tree.write(root / REL, stale_tree.APP_TS + "// edited\n")
    stale_tree.git(root, "commit", "-qam", "edit")
    return root


def _row_not_behind(tmp_path, monkeypatch):
    root = _legacy(_measured(tmp_path))
    stale_tree.git(root, "commit", "-q", "--amend", "-m", "amended")
    return root


def _row_commit_absent(tmp_path, monkeypatch):
    return _legacy(_measured(tmp_path), "f" * 40)


def _row_shallow_clone(tmp_path, monkeypatch):
    """A depth-1 clone one commit past the measured one, .crapkit/ restored."""
    root = _legacy(_measured(tmp_path))
    stale_tree.write(root / "README.md", "docs only\n")
    stale_tree.git(root, "add", "-A")
    stale_tree.git(root, "commit", "-q", "-m", "second")
    return stale_tree.clone_with_state(root, root.parent / "clone", depth=1)


def _row_no_artifact(tmp_path, monkeypatch):
    root = _measured(tmp_path)
    (root / ARTIFACT).unlink()
    return root


def _row_leftover(tmp_path, monkeypatch):
    from crapkit import lane_stamps

    root = _measured(tmp_path)
    lane = stale_tree.config(root).lanes[0]
    lane_stamps.write(root, lane_stamps.refusal_entry(lane_stamps.read(root), lane,
                                                      lane_stamps.file_sha256(root / ARTIFACT)))
    return root


def _row_no_stamp(tmp_path, monkeypatch):
    root = _measured(tmp_path)
    (root / ".crapkit" / "artifacts.json").unlink()
    return root


def _row_git_missing(tmp_path, monkeypatch):
    root = stale_tree.EVENTS["git-missing"].prepare(tmp_path)
    _no_git(tmp_path, monkeypatch)
    return root


def _row_legacy_git_missing(tmp_path, monkeypatch):
    root = _legacy(_measured(tmp_path))
    _no_git(tmp_path, monkeypatch)
    return root


_MOVED = "{n} file(s) in its scopes changed since it measured them ({names})"
_UNANSWERED = "git cannot say which files in its scopes changed since {since} ({e})"

# name: (build, vouched, fresh, changed, state, sentence)
VERDICTS = {
    "same-bytes-touch": (_row_touch, True, True, (), "fresh", ""),
    "one-file-edit": (_row_edit, True, False, (REL,), "changed", _MOVED.format(n=1, names=REL)),
    "delete-and-add": (_row_delete_and_add, True, False, (ADDED, GONE), "changed",
                       _MOVED.format(n=2, names=f"{ADDED}, {GONE}")),
    "untouched-crlf-autocrlf-true": (_row_crlf, True, True, (), "fresh", ""),
    "legacy-untouched": (_row_legacy_untouched, True, True, (), "fresh", ""),
    "legacy-committed-edit": (_row_legacy_edit, True, False, (REL,), "legacy_changed",
                              "1 file(s) in its scopes changed since {c} (src/app.ts), "
                              "uncommitted edits included"),
    "legacy-not-behind": (_row_not_behind, True, False, None, "not_behind",
                          "its artifact was built at {c}, which is not behind HEAD"),
    "legacy-commit-absent": (_row_commit_absent, True, False, None, "commit_absent",
                             "git cannot say which files in its scopes changed since {c}, which "
                             "this clone does not hold"),
    "legacy-shallow-clone": (_row_shallow_clone, True, False, None, "commit_absent",
                             "git cannot say which files in its scopes changed since {c}, which "
                             "this clone does not hold; this shallow clone does not hold every "
                             "commit: set fetch-depth: 0 on the checkout or run git fetch "
                             "--unshallow"),
    "no-artifact": (_row_no_artifact, False, False, None, "no_artifact", f"no artifact at {ARTIFACT}"),
    "refused-leftover": (_row_leftover, False, False, None, "refused",
                         f"its last attempt wrote no artifact, and the {ARTIFACT} on disk predates it"),
    "no-stamp": (_row_no_stamp, False, False, None, "unstamped",
                 f"no stamp records the commit {ARTIFACT} was built at"),
    "git-missing": (_row_git_missing, True, None, None, "git_error",
                    _UNANSWERED.format(since="it measured them", e="{e}")),
    "legacy-git-missing": (_row_legacy_git_missing, True, None, None, "git_error",
                           _UNANSWERED.format(since="{c}", e="{e}")),
}
UNLISTED = {"git_error", "no_artifact", "refused", "unstamped", "not_behind", "commit_absent"}


def _stamped_commit(root: Path) -> str:
    return stale_tree.stamp(root)[ARTIFACT]["commit"]


def _golden(template: str, commit: str) -> re.Pattern:
    """The sentence a row printed before the record, {e} standing for git's message."""
    text = re.escape(template.replace("{c}", commit[:11]))
    return re.compile(text.replace(re.escape("{e}"), "(?P<e>.+)"))


def _file_note_golden(name: str, sentence: str, crapkit: str) -> str:
    """`file_note(src/app.ts)`: only a stamp that records blob ids answers per file."""
    if name == "one-file-edit":
        return (f"lane 'unit': {REL} changed since {ARTIFACT} measured it, so its line numbers "
                f"there are stale - rerun `{crapkit} coverage` to measure it again")
    if name == "git-missing":
        error = _golden(VERDICTS[name][-1], "").fullmatch(sentence).group("e")
        return (f"lane 'unit': git cannot say whether {REL} changed since {ARTIFACT} measured it "
                f"({error}), so its line numbers there are withheld - rerun `{crapkit} coverage` "
                "once git answers")
    return ""


@pytest.mark.parametrize("name", sorted(VERDICTS))
def test_each_sentence_is_the_one_printed_before_the_record(name, tmp_path, monkeypatch):
    """The golden: `lines`, `warning`, the uncovered-lines note and `file_note`
    say, byte for byte, what they said when the sentence was the verdict."""
    from crapkit.invocation import _self
    from crapkit.lane_freshness import Freshness
    from crapkit.uncovered import _artifact_state

    build, vouched, _fresh, _changed, _state, template = VERDICTS[name]
    root = build(tmp_path, monkeypatch)
    commit = _stamped_commit(root) if vouched else ""
    cfg = stale_tree.config(root)
    lane = cfg.lanes[0]

    with Freshness(root, cfg.lanes, cfg.scope_paths) as fresh:
        sentence, warning = fresh.lines(lane), fresh.warning(lane)
        note, banner = fresh.file_note(REL), _artifact_state(root, lane, fresh)

    assert _golden(template, commit).fullmatch(sentence), sentence
    assert warning == (sentence if vouched else "")
    stale = (f"lane 'unit': {sentence}, so the line numbers in {ARTIFACT} are stale - rerun "
             f"`{_self()} coverage` to measure the tree as it is")
    assert banner == (f"lane 'unit': no artifact at {ARTIFACT}" if name == "no-artifact"
                      else stale if sentence else "")
    assert note == _file_note_golden(name, sentence, _self()), note


@pytest.mark.parametrize("name", sorted(VERDICTS))
def test_each_verdict_is_a_record_the_sentence_renders_from(name, tmp_path, monkeypatch):
    from crapkit.lane_freshness import Freshness, LineVerdict

    build, vouched, fresh_now, changed, state, template = VERDICTS[name]
    root = build(tmp_path, monkeypatch)
    commit = _stamped_commit(root) if vouched else ""
    cfg = stale_tree.config(root)
    lane = cfg.lanes[0]

    with Freshness(root, cfg.lanes, cfg.scope_paths) as fresh:
        verdict = fresh.line_verdict(lane)
        sentence = fresh.lines(lane)

    assert isinstance(verdict, LineVerdict)
    assert (verdict.fresh, verdict.changed, verdict.state, verdict.commit) == (
        fresh_now, changed, state, commit)
    assert (verdict.git_error is not None) is (state == "git_error")
    if verdict.git_error is not None:
        assert _golden(template, commit).fullmatch(sentence).group("e") == verdict.git_error
    assert (sentence == "") is (verdict.fresh is True)


def test_one_rule_holds_across_the_whole_table():
    """fresh is None only when git could not answer, and then git_error holds
    git's message (the row test above); changed is None whenever no complete
    list is known, and () exactly when the lane is fresh."""
    for name, (_build, _vouched, fresh_now, changed, state, _template) in VERDICTS.items():
        assert (fresh_now is None) is (state == "git_error"), name
        assert (changed is None) is (state in UNLISTED), name
        assert (changed == ()) is (fresh_now is True), name


# --- one set of reads ------------------------------------------------------------------

class _CountingFacts:
    """A GitFacts that counts the diff reads a legacy stamp's verdict makes."""

    def __init__(self, root: Path) -> None:
        from crapkit.gitio import GitFacts

        self.real = GitFacts(root)
        self.root = root
        self.diffs = 0

    def diff_names_since(self, commit: str):
        self.diffs += 1
        return self.real.diff_names_since(commit)

    def __getattr__(self, name):
        return getattr(self.real, name)


def _every_reader(fresh, lane) -> None:
    for _ in range(2):
        fresh.lines(lane)
        fresh.line_verdict(lane)
        fresh.warning(lane)
        fresh.file_note(REL)


def test_a_legacy_lane_reads_git_s_diff_once_for_every_reader(tmp_path, monkeypatch):
    from crapkit.lane_freshness import Freshness

    root = _row_legacy_edit(tmp_path, monkeypatch)
    cfg = stale_tree.config(root)
    git = _CountingFacts(root)

    with Freshness(root, cfg.lanes, cfg.scope_paths, git=git) as fresh:
        _every_reader(fresh, cfg.lanes[0])

    assert git.diffs == 1


def test_a_recorded_lane_reads_blob_ids_once_for_every_reader(tmp_path, monkeypatch):
    import crapkit.lane_freshness as lane_freshness
    import crapkit.lane_sources as lane_sources
    from crapkit.lane_freshness import Freshness

    root = _row_edit(tmp_path, monkeypatch)
    cfg = stale_tree.config(root)
    reads = []
    real = lane_sources.record

    def counted(*args, **kwargs):
        reads.append(args[1])
        return real(*args, **kwargs)

    monkeypatch.setattr(lane_sources, "record", counted)
    monkeypatch.setattr(lane_freshness, "record", counted, raising=False)
    with Freshness(root, cfg.lanes, cfg.scope_paths) as fresh:
        _every_reader(fresh, cfg.lanes[0])

    assert len(reads) == 1


# --- every path in the record, three in the sentence ------------------------------------

def test_changed_holds_every_path_and_the_sentence_names_three(tmp_path):
    from crapkit.lane_freshness import Freshness

    names = [f"src/m{i}.ts" for i in range(1, 6)]
    root = _measured(tmp_path, extra={name: "export const m = 1;\n" for name in names})
    for name in names + [REL]:
        stale_tree.write(root / name, "export const edited = 2;\n")
    cfg = stale_tree.config(root)

    with Freshness(root, cfg.lanes, cfg.scope_paths) as fresh:
        verdict, sentence = fresh.line_verdict(cfg.lanes[0]), fresh.lines(cfg.lanes[0])

    assert verdict.changed == tuple(sorted(names + [REL]))
    assert sentence == _MOVED.format(n=6, names="src/app.ts, src/m1.ts, src/m2.ts and 3 more")


# --- accuracy: three independent checks on a 12-edit fixture ----------------------------

EDITED = tuple(f"src/e{i:02}.ts" for i in range(1, 7))
DELETED = tuple(f"src/d{i:02}.ts" for i in range(1, 4))
NEW = tuple(f"src/n{i:02}.ts" for i in range(1, 4))


def _twelve_edits(tmp_path: Path) -> Path:
    """Six edited files, three deleted, three added: twelve edits under the scope."""
    root = _measured(tmp_path, extra={name: f"export const v = '{name}';\n"
                                      for name in EDITED + DELETED})
    for name in EDITED:
        stale_tree.write(root / name, f"export const v = '{name} edited';\n")
    for name in DELETED:
        (root / name).unlink()
    for name in NEW:
        stale_tree.write(root / name, f"export const n = '{name}';\n")
    return root


def _hash_object_oracle(root: Path, recorded: dict) -> tuple[str, ...]:
    """The scope files whose `git hash-object` id, through git's filters,
    differs from the recorded one: a file gone has no id, a new one no record."""
    listed = stale_tree.git(root, "ls-files", "--cached", "--others", "--exclude-standard",
                            "--", "src").split()
    now = {name: stale_tree.git(root, "hash-object", "--path", name, name).strip()
           for name in {*recorded, *listed} if (root / name).is_file()}
    return tuple(sorted(name for name in {*recorded, *now} if recorded.get(name) != now.get(name)))


def _verdict_and_sentence(root: Path):
    from crapkit.lane_freshness import Freshness

    cfg = stale_tree.config(root)
    with Freshness(root, cfg.lanes, cfg.scope_paths) as fresh:
        return fresh.line_verdict(cfg.lanes[0]), fresh.lines(cfg.lanes[0])


def test_changed_is_exactly_the_files_whose_hash_object_id_moved(tmp_path):
    root = _twelve_edits(tmp_path)
    recorded = stale_tree.stamp(root)[ARTIFACT]["blobs"]

    verdict, _ = _verdict_and_sentence(root)

    assert len(verdict.changed) == 12
    assert verdict.changed == _hash_object_oracle(root, recorded)


def test_on_committed_edits_changed_is_git_s_diff_from_the_stamp_commit(tmp_path):
    root = _twelve_edits(tmp_path)
    stale_tree.git(root, "add", "-A")
    stale_tree.git(root, "commit", "-q", "-m", "twelve edits")
    commit = _stamped_commit(root)

    verdict, _ = _verdict_and_sentence(root)
    diff = stale_tree.git(root, "diff", "--name-only", "--no-renames", commit, "HEAD", "--", "src")

    assert verdict.changed == tuple(sorted(diff.split()))


def test_the_sentence_counts_changed_and_names_its_first_three(tmp_path):
    root = _twelve_edits(tmp_path)

    verdict, sentence = _verdict_and_sentence(root)
    count, names = re.fullmatch(r"(\d+) file\(s\) in its scopes changed since it measured them "
                                r"\((.+) and \d+ more\)", sentence).groups()

    assert int(count) == len(verdict.changed)
    assert names.split(", ") == list(verdict.changed[:3])
