"""The run freshness verdict every payload about a scored run carries.

`stale` and `scored_changes` both answer the content question, and one function
answers both for next-item, brief, brief --batch, worklist and the report page,
so no two payloads can disagree about one run. These pin the verdict itself, the
stderr lines printed from it, and what a run that recorded no content reads as:
null, with the refresh beside it.
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from crapkit import lane_sources
from crapkit.cli import queue
from crapkit.cli.queue import RunFreshness, _freshness_warnings, run_freshness
from crapkit.errors import GitError
from crapkit.invocation import _self
from hand_scored_repo import make_repo, run, scored, write_run

REFRESH = {"refresh": "crapkit coverage --reuse-unchanged"}
LATEST = {"id": 4, "commit": "abc123def4567890"}


def _store(record: dict | None) -> SimpleNamespace:
    return SimpleNamespace(run_sources=lambda run_id: record)


def _tree(tmp_path: Path, files: dict[str, str]) -> Path:
    """A committed repo holding FILES."""
    return make_repo(tmp_path / "repo", files=files)


# --- the verdict ---------------------------------------------------------------

def test_an_edited_scored_file_is_stale_and_counted(tmp_path):
    root = _tree(tmp_path, {"src/a.py": "a = 1\n", "src/b.py": "b = 1\n"})
    record = lane_sources.record(root, ["src/a.py", "src/b.py"])
    (root / "src" / "b.py").write_text("b = 2\n", encoding="utf-8")

    fresh = run_freshness(root, _store(record), LATEST)

    assert fresh == RunFreshness(["src/b.py"])
    assert fresh.fields() == {"stale": True, "scored_changes": 1}


def test_unchanged_content_is_not_stale_regardless_of_run_commit(tmp_path):
    root = _tree(tmp_path, {"src/a.py": "a = 1\n"})
    record = lane_sources.record(root, ["src/a.py"])

    fresh = run_freshness(root, _store(record), {"id": 4, "commit": "f" * 40})

    assert fresh.fields() == {"stale": False, "scored_changes": 0}


def test_a_deleted_scored_file_counts_as_changed(tmp_path):
    root = _tree(tmp_path, {"src/a.py": "a = 1\n"})
    record = lane_sources.record(root, ["src/a.py"])
    (root / "src" / "a.py").unlink()

    fresh = run_freshness(root, _store(record), LATEST)
    assert fresh.changed == ["src/a.py"]
    assert fresh.stale is True


def test_a_run_that_recorded_no_content_reads_null(tmp_path):
    assert run_freshness(tmp_path, _store(None), LATEST).fields() == {
        "stale": None, "scored_changes": None}


def test_a_git_failure_reads_null_and_carries_git_s_error(tmp_path, monkeypatch):
    """A failed read is neither "changed" nor "unchanged": both stale and the
    count are null, as for a run that recorded nothing, and the error rides with it."""
    root = _tree(tmp_path, {"src/a.py": "a = 1\n"})
    record = lane_sources.record(root, ["src/a.py"])

    def refuse(*args, **kwargs):
        raise GitError("git diff failed: fatal: index file corrupt")

    monkeypatch.setattr(lane_sources, "moved", refuse)
    fresh = run_freshness(root, _store(record), LATEST)

    assert fresh.fields() == {"stale": None, "scored_changes": None}
    assert fresh.unread == "git diff failed: fatal: index file corrupt"


def test_the_envelope_adds_the_refresh_the_packet_spells():
    from crapkit.packet import commands

    envelope = RunFreshness([]).envelope()

    assert envelope == {"stale": False, "scored_changes": 0, "commands": REFRESH}
    assert envelope["commands"]["refresh"] == commands("a.py", False)["refresh"]


# --- the plain worklist's stderr lines -------------------------------------------

@pytest.mark.parametrize("fresh,expected", [
    (RunFreshness([]), []),
    (RunFreshness(None),
     ["warning: cannot tell which files changed since run 4 scored them, "
      "because the run recorded no content"]),
    (RunFreshness(["src/a.py"]),
     ["warning: 1 file(s) changed since run 4 scored them: src/a.py"]),
    (RunFreshness(["src/a.py", "src/b.py"]),
     ["warning: 2 file(s) changed since run 4 scored them: src/a.py, src/b.py"]),
], ids=["fresh", "no-record", "one-changed", "two-changed"])
def test_each_way_the_run_went_stale_gets_its_own_line(fresh, expected):
    lines = _freshness_warnings(fresh, LATEST)

    assert [line.split(" - ")[0] for line in lines] == expected
    assert all(line.endswith("coverage --reuse-unchanged`") for line in lines), lines


def test_a_git_failure_gets_a_line_quoting_git_instead_of_silence():
    fresh = RunFreshness(None, "git diff failed: fatal: index file corrupt")

    assert _freshness_warnings(fresh, LATEST) == [
        "warning: cannot tell which files changed since run 4 scored them, because git "
        "failed: git diff failed: fatal: index file corrupt - fix what git reports, then "
        f"rerun `{_self()} coverage --reuse-unchanged`"]


def test_an_inventory_run_skips_the_unrecorded_content_warning():
    assert _freshness_warnings(RunFreshness(None), {**LATEST, "kind": "inventory"}) == []


# --- every payload, off a run that recorded no content ---------------------------

@pytest.fixture()
def unrecorded(tmp_path: Path) -> Path:
    """A run written straight into the store, as crapkit 0.8.0 wrote every run:
    rows and a commit, no content record."""
    root = make_repo(tmp_path / "repo")
    write_run(root, [scored("parse( text , sep )", 1, 20, ccn=9, cov=0.0, crap=90.0,
                            remedy="decompose")])
    return root


def _payload(root: Path, capsys, *argv: str) -> dict:
    code, out, err = run(root, capsys, *argv)
    assert code == 0, err
    return json.loads(out)


def test_every_payload_says_null_and_names_the_refresh_for_an_unrecorded_run(unrecorded, capsys):
    payloads = {"next-item": _payload(unrecorded, capsys, "next-item"),
                "brief --batch": _payload(unrecorded, capsys, "brief", "--batch", "1"),
                "worklist": _payload(unrecorded, capsys, "worklist", "--json")}
    packet = _payload(unrecorded, capsys, "brief", "src/app.py", "parse", "--json")

    assert {name: (p["stale"], p["scored_changes"], p["commands"]) for name, p in payloads.items()} == \
        dict.fromkeys(payloads, (None, None, REFRESH))
    assert packet["stale"] is None and packet["scored_changes"] is None
    assert packet["commands"]["refresh"] == REFRESH["refresh"]


def test_an_unrecorded_run_warns_that_it_recorded_no_content(unrecorded, capsys):
    code, _out, err = run(unrecorded, capsys, "worklist")

    assert code == 0, err
    assert "recorded no content" in err and "coverage --reuse-unchanged" in err


def test_a_batch_reads_the_record_once_for_every_packet(unrecorded, capsys, monkeypatch):
    write_run(unrecorded, [scored("parse( text , sep )", 1, 20, ccn=9, cov=0.0, crap=90.0,
                                  remedy="decompose"),
                           scored("split( text )", 22, 40, ccn=8, cov=0.0, crap=72.0,
                                  remedy="decompose")])
    calls: list = []
    real = queue.run_freshness
    monkeypatch.setattr(queue, "run_freshness", lambda *a: calls.append(a) or real(*a))

    out = _payload(unrecorded, capsys, "brief", "--batch", "2")

    assert len(out["packets"]) == 2
    assert len(calls) == 1, "one verdict per batch, not one per packet"
