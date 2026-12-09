"""Direct behavioral unit tests for core edge-case contracts across src/crapkit.

Covers boundary/error/rendering branches directly in-process so every core
module stays well under CRAP <= 6 without slow subprocess or hall-monitor bloat.
"""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
from unittest.mock import MagicMock

import pytest

from crapkit import diffparse, gitio, marks_history, mutate_pool, ratchet, score, step_coverage
from crapkit.cli import _shared, queue, ratchet_cmds, reports, verifying
from crapkit.coverage_py import _assign_arcs, _file_level_arcs
from crapkit.errors import GitError, ToolError
from crapkit.locks import LockOpenError
from crapkit.score import FileEvidence, FnCoverage
from crapkit.snapshot import InventoryRow
from crapkit.step_coverage import Delivery, ScopeRun, StepAnswer, StepRow, UnreadFile


def _git(repo: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "T",
        "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "T",
        "GIT_COMMITTER_EMAIL": "t@t",
    }
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True, env=env)
    return r.stdout.strip()


def _init_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q", "-b", "main")
    return repo


# --- step_coverage -----------------------------------------------------------------------

def test_step_coverage_answer_lock_retries_and_propagates(tmp_path, monkeypatch):
    # Success path
    with step_coverage._answer_lock(tmp_path):
        assert (tmp_path / ".crapkit" / "step-coverage").exists()

    # LockOpenError propagates immediately without retrying
    def raise_open(*args, **kwargs):
        raise LockOpenError("cannot open")

    monkeypatch.setattr(step_coverage, "exclusive_lock", raise_open)
    with pytest.raises(LockOpenError):
        with step_coverage._answer_lock(tmp_path):
            pass

    # ToolError retries until deadline expires then raises
    calls = 0

    def raise_busy(*args, **kwargs):
        nonlocal calls
        calls += 1
        raise ToolError("busy")

    monkeypatch.setattr(step_coverage, "exclusive_lock", raise_busy)
    monkeypatch.setattr(step_coverage, "_LOCK_WAIT", 0.02)
    with pytest.raises(ToolError, match="busy"):
        with step_coverage._answer_lock(tmp_path):
            pass
    assert calls >= 1


def test_step_coverage_check_dict_strings():
    assert step_coverage._check_dict_strings({"a": "1"}, "m") == {"a": "1"}
    with pytest.raises(ValueError, match="string map"):
        step_coverage._check_dict_strings(["not-a-dict"], "m")
    with pytest.raises(ValueError, match="string map"):
        step_coverage._check_dict_strings({"a": 123}, "m")


def test_step_coverage_read_stored_paths(tmp_path, capsys, monkeypatch):
    # Missing file -> None
    assert step_coverage._read_stored(tmp_path, warn=True) is None

    # Directory where answer.json should be -> non-regular -> None
    ans = step_coverage._answer_path(tmp_path)
    ans.mkdir(parents=True)
    assert step_coverage._read_stored(tmp_path, warn=True) is None
    ans.rmdir()

    # Corrupt JSON -> warns when warn=True, silent when warn=False
    ans.write_text("{not valid json", encoding="utf-8")
    assert step_coverage._read_stored(tmp_path, warn=True) is None
    assert "ignoring" in capsys.readouterr().err
    assert step_coverage._read_stored(tmp_path, warn=False) is None
    assert capsys.readouterr().err == ""

    # Generic OSError -> ToolError
    orig_stat = Path.stat

    def bad_stat(self, *args, **kwargs):
        if self == ans:
            raise PermissionError("denied")
        return orig_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", bad_stat)
    with pytest.raises(ToolError, match="cannot read step-coverage answer"):
        step_coverage._read_stored(tmp_path, warn=True)


def test_step_coverage_render_and_render_delivery():
    base = StepAnswer(
        changed=1,
        rows=(StepRow("src/a.py", "f()", 1, 2, 2.0, 1.0, (), True, "ok"),),
        unread=(UnreadFile("src/bad.py", "unreadable"),),
        scopes=(ScopeRun("src", "py", 0, 1.0),),
        untemplated=(("web", 1),),
        requested_at="2026-01-01T00:00:00Z",
        deadline=5.0,
        delivery="fresh",
    )
    assert "dropped" in step_coverage.render(base._replace(delivery="dropped"))
    assert "deadline 5 s" in step_coverage.render(base._replace(delivery="expired"))
    assert "delivery none" in step_coverage.render(base._replace(delivery="none"))
    rendered = step_coverage.render(base)
    assert "unread src/bad.py" in rendered

    assert "delivery none" in step_coverage.render_delivery(Delivery("none", None, (), None))
    assert "delivery expired" in step_coverage.render_delivery(Delivery("expired", base, (), None))
    assert "delivery expired" in step_coverage.render_delivery(Delivery("expired", None, (), None))
    fresh_txt = step_coverage.render_delivery(Delivery("fresh", base, (), None))
    assert "delivery: fresh" in fresh_txt
    moved_txt = step_coverage.render_delivery(Delivery("moved", base, ("src/a.py",), None))
    assert "delivery: fresh" not in moved_txt


# --- cli/queue.py _print_claims ----------------------------------------------------------

def test_print_claims_text_and_json(capsys, monkeypatch):
    claims = [{
        "created_at": "2026-01-01T00:00:00Z",
        "commit": "abcdef1234567890",
        "path": "src/a.py",
        "long_name": "f()",
        "key_name": "f()",
        "key_version": 2,
    }]
    seen: list[dict] = []
    monkeypatch.setattr(queue, "_print_json", seen.append)
    queue._print_claims(True, claims)
    assert seen == [{"claims": [{
        "created_at": "2026-01-01T00:00:00Z",
        "commit": "abcdef1234567890",
        "path": "src/a.py",
        "long_name": "f()",
    }], "open": 1}]

    queue._print_claims(False, claims)
    out = capsys.readouterr().out
    assert "1 open claim(s)" in out and "abcdef12345" in out


# --- cli/ratchet_cmds.py helpers ---------------------------------------------------------

def test_ratchet_cmds_nothing_behind_head():
    # No runs at all -> no trusted run
    assert "coverage" in ratchet_cmds._nothing_behind_head([])
    # Dirty run behind head
    dirty_run = {
        "id": 1, "commit": "a" * 40, "status": "passed", "dirty": 1,
        "coverage_mode": "measured", "kind": "coverage",
    }
    msg_dirty = ratchet_cmds._nothing_behind_head([dirty_run])
    assert "uncommitted" in msg_dirty or "dirty" in msg_dirty or "1" in msg_dirty
    # Trusted run on another branch
    trusted_run = {
        "id": 2, "commit": "b" * 40, "status": "passed", "dirty": 0,
        "coverage_mode": "measured", "kind": "coverage",
    }
    msg_other = ratchet_cmds._nothing_behind_head([trusted_run])
    assert "run 2" in msg_other and "bbbbbbbbbbb" in msg_other


def test_ratchet_cmds_renames_oldest_unseen_note(tmp_path, capsys):
    repo = _init_repo(tmp_path)
    (repo / "a.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    _git(repo, "add", "a.py")
    _git(repo, "commit", "-q", "-m", "init")
    c1 = _git(repo, "rev-parse", "HEAD")

    # _oldest_held finds commit in clone and caches duplicate commit checks
    runs = [
        {"id": 1, "commit": "0" * 40},
        {"id": 2, "commit": "0" * 40},
        {"id": 3, "commit": c1},
    ]
    assert ratchet_cmds._oldest_held(repo, runs) == {"id": 3, "commit": c1}
    assert ratchet_cmds._oldest_held(repo, runs[:2]) is None

    # _unseen identifies files absent from ls-files and anchor diff
    assert ratchet_cmds._unseen(repo, {"id": 3, "commit": c1}, ["a.py", "gone.py"]) == ["gone.py"]
    assert ratchet_cmds._unseen(repo, None, ["a.py", "gone.py"]) == ["gone.py"]

    # _refuse_unseen_renames: no-op when missing is None or left empty; raises GitError otherwise
    no_miss = ratchet_cmds._Renames({}, {"id": 3, "commit": c1}, None)
    ratchet_cmds._refuse_unseen_renames(repo, no_miss, ["gone.py"])
    with_miss = ratchet_cmds._Renames({}, {"id": 3, "commit": c1}, {"id": 1, "commit": "0" * 40})
    ratchet_cmds._refuse_unseen_renames(repo, with_miss, [])
    with pytest.raises(GitError, match="not in this clone"):
        ratchet_cmds._refuse_unseen_renames(repo, with_miss, ["gone.py"])

    # _note_window prints stderr for missing+no-anchor and missing+anchor, silent when missing=None
    ratchet_cmds._note_window(no_miss)
    assert capsys.readouterr().err == ""
    ratchet_cmds._note_window(ratchet_cmds._Renames({}, None, {"id": 1, "commit": "0" * 40}))
    assert "no rename was followed" in capsys.readouterr().err
    ratchet_cmds._note_window(with_miss)
    assert "run 3" in capsys.readouterr().err

    # _prune_renames: valid commit, missing commit fallback, and non-git dir note
    res_ok = ratchet_cmds._prune_renames(repo, [{"id": 3, "commit": c1}])
    assert res_ok.missing is None
    res_miss = ratchet_cmds._prune_renames(repo, runs)
    assert res_miss.missing["id"] == 1 and res_miss.anchor["id"] == 3
    non_git = tmp_path / "plain"
    non_git.mkdir()
    res_plain = ratchet_cmds._prune_renames(non_git, [{"id": 1, "commit": c1}])
    assert res_plain.pairs == {}
    assert "not a git work tree" in capsys.readouterr().err


# --- cli/verifying.py helpers ------------------------------------------------------------

def test_verifying_unjudged_line_and_marks_moved():
    prov = {"py": {"failures": ["t1", "t2"], "results_recorded": True}}
    s1 = verifying._unjudged_line("py", {"file": "base.json"}, prov, ["t1"])
    assert "base.json" in s1 and "1 new failure " in s1
    s2 = verifying._unjudged_line("py", {}, prov, ["t1", "t2"])
    assert "no trusted run" in s2 and "2 new failures" in s2

    assert verifying._marks_moved({"dropped": 2, "tightened": 1, "rekeyed": 0}) == "2 dropped, 1 tightened"
    assert verifying._marks_moved({"dropped": 0, "tightened": 0, "rekeyed": 1}) == "0 dropped, 0 tightened, 1 re-keyed"
    assert verifying._marks_moved({"dropped": 0, "tightened": 0, "rekeyed": 0}) == "restamped"


# --- coverage_py.py file-level arcs ------------------------------------------------------

def test_coverage_py_file_level_arcs():
    assert _file_level_arcs("a.py", {"executed_branches": [[2, 3]]}, []) == []
    fns = [FnCoverage("f", 1, 10, 2, 0, 1, 0, True)]
    assert _file_level_arcs("a.py", {}, fns) == []
    arcs = _file_level_arcs(
        "a.py",
        {"executed_branches": [[2, 3], [99, 100]], "missing_branches": [[4, 5]]},
        fns,
    )
    assert any(a[3] is True for a in arcs) and any(a[3] is False for a in arcs)
    assert _assign_arcs({}, [(1, 2)], True) == []


# --- diffparse.py _utf16_git_span --------------------------------------------------------

def test_diffparse_utf16_git_span():
    spans = [(1, 2), (2, 4), (5, 5)]
    assert diffparse._utf16_git_span(spans, 2, 4) == (1, 2)
    assert diffparse._utf16_git_span(spans, 5, 5) == (3, 3)


# --- marks_history.py helpers ------------------------------------------------------------

def test_marks_history_held_functions_and_check_range(tmp_path):
    repo = _init_repo(tmp_path)
    (repo / "m.py").write_text("def alpha(x):\n    return x + 1\n", encoding="utf-8")
    _git(repo, "add", "m.py")
    _git(repo, "commit", "-q", "-m", "c1")
    c1 = _git(repo, "rev-parse", "HEAD")

    assert marks_history.held_functions(repo, c1, []) == set()
    held = marks_history.held_functions(repo, c1, ["m.py", "missing.py"])
    assert any(p == "m.py" for p, _ in held)

    # Valid range passes; non-ancestor range raises GitError
    marks_history._check_range(repo, f"{c1}..HEAD")
    marks_history._check_range(repo, "HEAD")
    _git(repo, "checkout", "-q", "-b", "side")
    (repo / "s.py").write_text("def beta():\n    return 2\n", encoding="utf-8")
    _git(repo, "add", "s.py")
    _git(repo, "commit", "-q", "-m", "side")
    c_side = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-q", "main")
    with pytest.raises(GitError, match="not an ancestor"):
        marks_history._check_range(repo, f"{c_side}..HEAD")


def test_marks_history_carried_edge_cases():
    walker = marks_history._RevisionReader(Path("."), "crapkit-ratchet.tsv")
    before_dup = marks_history._Read("b1", {}, 1, False, None)
    rows_same = marks_history.PatchRows(gone=(), came=(), old_top=1, new_top=1)
    assert walker._carried(before_dup, "b2", rows_same) is None
    before_ok = marks_history._Read("b1", {("a.py", "f()"): 10.0}, 1, True, None)
    assert walker._carried(before_ok, "b2", marks_history.PatchRows(gone=(), came=(), old_top=1, new_top=2)) is None
    # Adding an already-held key causes _carry to return None
    dup_came = marks_history.PatchRows(gone=(), came=(b"a.py\tf()\t10.0",), old_top=False, new_top=False)
    assert walker._carried(before_ok, "b2", dup_came) is None


# --- mutate_pool.py helpers --------------------------------------------------------------

def test_mutate_pool_trim_throwaway_and_fan_out(tmp_path, monkeypatch):
    # _trim_pool drops surplus w* dirs and raises if any survive
    base = tmp_path / "pool"
    base.mkdir()
    keep = base / "w0"
    extra = base / "w1"
    keep.mkdir()
    extra.mkdir()
    monkeypatch.setattr(mutate_pool, "_drop", lambda root, b, paths, owner: [p.rmdir() for p in paths])
    mutate_pool._trim_pool(tmp_path, base, [keep], owner=MagicMock())
    assert not extra.exists()

    extra.mkdir()
    monkeypatch.setattr(mutate_pool, "_drop", lambda root, b, paths, owner: None)
    with pytest.raises(ToolError, match="surplus"):
        mutate_pool._trim_pool(tmp_path, base, [keep], owner=MagicMock())

    # _throwaway yields trees and tears down unless cancelled (then recovers)
    repo = _init_repo(tmp_path / "t")
    (repo / "a.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", "a.py")
    _git(repo, "commit", "-q", "-m", "init")
    head = _git(repo, "rev-parse", "HEAD")
    with mutate_pool._throwaway(repo, 1, head) as (trees, owner):
        assert len(trees) == 1 and trees[0].is_dir()
    assert not trees[0].exists()

    recovered: list[Path] = []
    monkeypatch.setattr(mutate_pool, "_recover_temporary", lambda r, b, dry: recovered.append(b))
    with mutate_pool._throwaway(repo, 1, head) as (trees2, owner2):
        owner2.cancel()
    assert len(recovered) == 1 and recovered[0].is_dir()

    # _fan_out success + error cancellation path
    monkeypatch.setattr(mutate_pool, "_run_shard", lambda tree, cfg, shard, report, owner, cancelled: shard)
    owner_ok = MagicMock()
    assert mutate_pool._fan_out(None, [tmp_path], [[(0, "m")]], None, owner_ok) == [(0, "m")]

    def boom(*args):
        raise RuntimeError("worker crash")

    monkeypatch.setattr(mutate_pool, "_run_shard", boom)
    owner_err = MagicMock()
    with pytest.raises(RuntimeError, match="worker crash"):
        mutate_pool._fan_out(None, [tmp_path], [[(0, "m")]], None, owner_err)
    owner_err.cancel.assert_called_once()


# --- cli/_shared.py, cli/reports.py, gitio.py, ratchet.py, score.py ---------------------

def test_emit_findings_sarif_and_github(tmp_path, capsys):
    res = {
        "ruleId": "crap-limit",
        "level": "error",
        "message": {"text": "f() exceeds CRAP ceiling"},
        "locations": [{
            "physicalLocation": {
                "artifactLocation": {"uri": "src/a.py"},
                "region": {"startLine": 1},
            }
        }],
    }
    _shared._emit_findings(tmp_path, None, False, [])
    _shared._emit_findings(tmp_path, "out.sarif", True, [res])
    assert (tmp_path / "out.sarif").is_file()
    assert "::error" in capsys.readouterr().out


def test_reports_head_span_gitio_raw_sides_ratchet_stamp_and_join_evidence():
    # _head_span: all new lines -> None; mapped lines -> (lo, hi)
    hunks = [reports._Hunk(old=1, old_count=0, new=1, new_count=3)]
    assert reports._head_span(hunks, 1, 3) is None
    assert reports._head_span([], 2, 5) == (2, 5)

    # gitio._raw_sides: unshown, normal diff, and merge combined line
    assert gitio._raw_sides(b"no raw line here") == (None, gitio._UNSHOWN, True)
    h1, h2 = "1" * 40, "2" * 40
    assert gitio._raw_sides(f":100644 100644 {h1} {h2} M\ta.py\n".encode()) == (h1, h2, False)
    assert gitio._raw_sides(f"::100644 100644 100644 {h1} {h1} {h2} MM\ta.py\n".encode()) == (None, h2, True)

    # ratchet._scoped_file_stamp: single, scoped, and mixed
    stamp_single, err = ratchet._scoped_file_stamp("# crapkit-analysis=15\n", (1, "crapkit-analysis=15"))
    assert err is None and stamp_single is not None
    scopes_head = "crapkit-stamp=2 lizard=1.24.0: crapkit-ratchet.tsv holds one stamp per scope, which crapkit 0.9.0 or later reads"
    mixed_text = f"# crapkit-analysis=15\n# {scopes_head}\n"
    _, err_mixed = ratchet._scoped_file_stamp(mixed_text, (1, "crapkit-analysis=15"))
    assert err_mixed is not None
    scoped_text = f"# {scopes_head}\n# crapkit-scope src: crapkit-analysis=15\n"
    _, err_scoped = ratchet._scoped_file_stamp(scoped_text, (1, scopes_head))
    assert err_scoped is None

    # score.join_evidence: hit_lines None -> []; non-empty -> joined coverage
    row = InventoryRow("src", "src/a.py", "f()", 1, 5, 2, 2, 2, 4, 0, 1)
    assert score.join_evidence([row], FileEvidence(None, None, ())) == []
    joined = score.join_evidence([row], FileEvidence(frozenset({2, 3}), frozenset({4}), ((3, 2, 1),)))
    assert len(joined) == 1 and joined[0].statements_covered == 2 and joined[0].statements_total == 3
