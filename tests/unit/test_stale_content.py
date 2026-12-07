"""Content-based `stale` semantics across every ranked payload and the report banner.

`stale` answers the content question beside `scored_changes`: true when at least
one file the run scored holds other bytes now than the run recorded, false when
none does, and null when crapkit cannot tell (git failed, or the run recorded no
content). Moving HEAD without changing scored bytes is never stale.
"""
from __future__ import annotations

import json
import random
import sqlite3
import subprocess
import sys
import zlib
from pathlib import Path

import pytest

import stale_tree
from crapkit import lane_sources
from crapkit.cli import main
from crapkit.errors import GitError
from hang_guard import HANG_SECONDS

FOUR_FILES = {
    f"src/{name}.ts": f"export function fn_{name}(x: number): number {{ return x + {i}; }}\n"
    for i, name in enumerate(("a", "b", "c", "d"), 1)
}
# High-ccn function (ccn 8 > target 6) so next-item and brief --batch both emit packets.
KNOTTY_TS = (
    stale_tree.APP_TS
    + "\nexport function knotty(a: number, b: number): number {\n"
    "  let n = 0;\n"
    "  if (a > 1) { n += 1; }\n"
    "  if (a > 2) { n += 2; }\n"
    "  if (a > 3) { n += 3; }\n"
    "  if (a > 4) { n += 4; }\n"
    "  if (b > 1) { n += 5; }\n"
    "  if (b > 2) { n += 6; }\n"
    "  if (b > 3) { n += 7; }\n"
    "  return n;\n"
    "}\n"
)


def _cli(root: Path, capsys, *argv: str) -> tuple[int, str, str]:
    code = main([*argv, "--repo", str(root)])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _json(root: Path, capsys, *argv: str) -> tuple[dict, str]:
    code, out, err = _cli(root, capsys, *argv)
    assert code == 0, err
    return json.loads(out), err


def _scored_repo(tmp_path: Path, capsys, *, gitcfg: dict | None = None,
                 extra: dict | None = None) -> Path:
    """A stale_tree repo with a real scored run in .crapkit/crap.sqlite."""
    root = stale_tree.build(tmp_path / "repo", app=KNOTTY_TS, gitcfg=gitcfg, extra=extra)
    code, out, err = _cli(root, capsys, "coverage")
    assert code == 0, out + err
    return root


def _all_payloads(root: Path, capsys) -> dict[str, tuple[dict, str]]:
    """Every ranked payload that carries `stale` and `scored_changes`."""
    return {
        "next-item": _json(root, capsys, "next-item"),
        "brief": _json(root, capsys, "brief", stale_tree.REL, "dispatch", "--json"),
        "brief --batch": _json(root, capsys, "brief", "--batch", "2", "--json"),
        "worklist": _json(root, capsys, "worklist", "--json"),
    }


def _assert_freshness(payloads: dict[str, tuple[dict, str]], *,
                      stale: bool | None, count: int | None) -> None:
    """Every payload agrees on `(stale, scored_changes)` and obeys the invariant."""
    expected_stale = None if count is None else (count > 0)
    assert stale is expected_stale
    for name, (doc, _err) in payloads.items():
        assert (doc["stale"], doc["scored_changes"]) == (stale, count), (name, doc)
        if name == "brief --batch":
            assert doc["packets"], "expected at least one packet in brief --batch"
            pkt = doc["packets"][0]
            assert (pkt["stale"], pkt["scored_changes"]) == (stale, count), pkt


def _hash_object_oracle(root: Path) -> list[str]:
    """Independent content oracle: `git hash-object --path` per recorded file."""
    conn = sqlite3.connect(root / ".crapkit" / "crap.sqlite")
    try:
        row = conn.execute(
            "SELECT blobs FROM run_sources ORDER BY run_id DESC LIMIT 1"
        ).fetchone()
    finally:
        conn.close()
    assert row is not None, "expected recorded run_sources"
    raw = zlib.decompress(row[0]).decode("utf-8") if isinstance(row[0], bytes) else row[0]
    recorded: dict[str, str] = json.loads(raw)
    moved: list[str] = []
    for rel, expected_blob in sorted(recorded.items()):
        target = root / rel
        if not target.is_file():
            moved.append(rel)
            continue
        done = subprocess.run(
            ["git", "hash-object", "--path", rel, str(target)],
            cwd=root, check=True, capture_output=True, text=True,
            encoding="utf-8", timeout=HANG_SECONDS,
        )
        if done.stdout.strip() != expected_blob:
            moved.append(rel)
    return moved


def _rebase_unchanged(root: Path) -> Path:
    """Rebase a feature branch onto a new main commit touching only an unscored file."""
    stale_tree.git(root, "checkout", "-q", "-b", "feature")
    stale_tree.write(root / "FEATURE.md", "feature note\n")
    stale_tree.git(root, "add", "FEATURE.md")
    stale_tree.git(root, "commit", "-q", "-m", "feature note")
    stale_tree.git(root, "checkout", "-q", "main")
    stale_tree.write(root / "MAIN.md", "main note\n")
    stale_tree.git(root, "add", "MAIN.md")
    stale_tree.git(root, "commit", "-q", "-m", "main note")
    stale_tree.git(root, "checkout", "-q", "feature")
    stale_tree.git(root, "rebase", "-q", "main")
    return root


def _commit_unscored(root: Path) -> Path:
    stale_tree.write(root / "NOTES.md", "outside every scope\n")
    stale_tree.git(root, "add", "NOTES.md")
    stale_tree.git(root, "commit", "-q", "-m", "unscored only")
    return root


def _shallow_clone_unchanged(root: Path) -> Path:
    stale_tree.write(root / "README.md", "docs only\n")
    stale_tree.git(root, "add", "README.md")
    stale_tree.git(root, "commit", "-q", "-m", "second")
    return stale_tree.clone_with_state(root, root.parent / "clone", depth=1)


def _missing_run_commit(root: Path) -> Path:
    """Point the stored run's commit at a sha absent from the clone's object store."""
    conn = sqlite3.connect(root / ".crapkit" / "crap.sqlite")
    try:
        conn.execute("UPDATE runs SET commit_sha = ?", ("0" * 40,))
        conn.commit()
    finally:
        conn.close()
    return root


# --- not stale when scored bytes did not move ---------------------------------

@pytest.mark.parametrize("variation,act", [
    ("amend-message-only",
     lambda r: stale_tree.git(r, "commit", "-q", "--amend", "-m", "reworded") and None or r),
    ("rebase-scored-unchanged", _rebase_unchanged),
    ("unscored-file-commit", _commit_unscored),
    ("shallow-ci-clone", _shallow_clone_unchanged),
    ("run-commit-missing", _missing_run_commit),
])
def test_moved_head_with_unchanged_scored_bytes_is_not_stale(tmp_path, capsys, variation, act):
    root = act(_scored_repo(tmp_path, capsys))

    payloads = _all_payloads(root, capsys)

    assert _hash_object_oracle(root) == []
    _assert_freshness(payloads, stale=False, count=0)


# --- stale when scored bytes moved, fresh again on revert ---------------------

@pytest.mark.parametrize("mode", ["uncommitted-edit", "committed-edit", "deleted-file"])
def test_changed_or_deleted_scored_file_is_stale_and_revert_clears_it(tmp_path, capsys, mode):
    root = _scored_repo(tmp_path, capsys)
    if mode == "uncommitted-edit":
        stale_tree.write(root / stale_tree.REL, stale_tree.APP_TS + "\nexport const x = 1;\n")
    elif mode == "committed-edit":
        stale_tree.write(root / stale_tree.REL, stale_tree.APP_TS + "\nexport const x = 1;\n")
        stale_tree.git(root, "add", stale_tree.REL)
        stale_tree.git(root, "commit", "-q", "-m", "edit scored")
    else:
        (root / stale_tree.REL).unlink()

    assert _hash_object_oracle(root) == [stale_tree.REL]
    _assert_freshness(_all_payloads(root, capsys), stale=True, count=1)

    if mode != "committed-edit":
        stale_tree.git(root, "checkout", "--", stale_tree.REL)
        assert _hash_object_oracle(root) == []
        _assert_freshness(_all_payloads(root, capsys), stale=False, count=0)


def test_reverting_an_uncommitted_edit_the_run_measured_reads_stale(tmp_path, capsys):
    root = stale_tree.build(tmp_path / "repo", app=KNOTTY_TS)
    stale_tree.write(root / stale_tree.REL, "// extra\n" + KNOTTY_TS)
    assert _cli(root, capsys, "coverage")[0] == 0
    stale_tree.git(root, "checkout", "--", stale_tree.REL)

    assert _hash_object_oracle(root) == [stale_tree.REL]
    _assert_freshness(_all_payloads(root, capsys), stale=True, count=1)


# --- unknown: git failure and 0.8.0 unrecorded runs ---------------------------

def test_corrupt_git_index_reads_null_and_names_git_error_on_stderr(tmp_path, capsys):
    root = _scored_repo(tmp_path, capsys)
    (root / ".git" / "index").write_bytes(b"not an index\n")

    payloads = {
        "next-item": _json(root, capsys, "next-item"),
        "worklist": _json(root, capsys, "worklist", "--json"),
    }
    _assert_freshness(payloads, stale=None, count=None)
    for name, (_doc, err) in payloads.items():
        assert "git failed" in err and "index" in err, (name, err)
        assert "coverage --reuse-unchanged" in err, (name, err)

    code, _out, plain_err = _cli(root, capsys, "worklist")
    assert code == 0
    assert "git failed" in plain_err and "index" in plain_err
    assert "coverage --reuse-unchanged" in plain_err


def test_git_stub_failure_reads_null_and_names_git_error_on_stderr(tmp_path, capsys, monkeypatch):
    root = _scored_repo(tmp_path, capsys)

    def fail_moved(*args, **kwargs):
        raise GitError("git status failed: fatal: stubbed failure")

    monkeypatch.setattr(lane_sources, "moved", fail_moved)

    payloads = _all_payloads(root, capsys)
    _assert_freshness(payloads, stale=None, count=None)
    for name, (_doc, err) in payloads.items():
        assert "stubbed failure" in err, (name, err)
        assert "coverage --reuse-unchanged" in err, (name, err)


def test_unrecorded_080_run_reads_null_and_names_refresh_on_stderr(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["crapkit"])
    root = _scored_repo(tmp_path, capsys)
    conn = sqlite3.connect(root / ".crapkit" / "crap.sqlite")
    try:
        conn.execute("DELETE FROM run_sources")
        conn.commit()
    finally:
        conn.close()

    payloads = _all_payloads(root, capsys)
    _assert_freshness(payloads, stale=None, count=None)
    for name, (_doc, err) in payloads.items():
        assert "recorded no content" in err, (name, err)
        assert "crapkit coverage --reuse-unchanged" in err, (name, err)

    code, _out, plain_err = _cli(root, capsys, "worklist")
    assert code == 0
    assert "recorded no content" in plain_err
    assert "crapkit coverage --reuse-unchanged" in plain_err


# --- named limit: same-size edit under restored mtime -------------------------

def test_same_size_edit_under_restored_mtime_stays_not_stale(tmp_path, capsys):
    """Git's stat-cache fast path reads same-size + restored mtime as unchanged."""
    root = _scored_repo(tmp_path, capsys, gitcfg={"core.trustctime": "false"})
    stale_tree.EVENTS["same-size-one-tick"].act(root)

    _assert_freshness(_all_payloads(root, capsys), stale=False, count=0)


# --- warning and report banner: up to 3 files + refresh, no HEAD-moved --------

def test_warning_and_report_banner_name_up_to_three_files_and_drop_head_moved(
        tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["crapkit"])
    root = _scored_repo(tmp_path, capsys, extra=FOUR_FILES)
    # Move HEAD without changing scored files: both worklist and report stay quiet.
    stale_tree.git(root, "commit", "-q", "--amend", "-m", "reworded")

    code, _out, err = _cli(root, capsys, "worklist")
    assert code == 0 and err == "", err

    out_html = tmp_path / "quiet.html"
    assert _cli(root, capsys, "report", "--out", str(out_html))[0] == 0
    quiet_page = out_html.read_text(encoding="utf-8")
    assert 'class="banner fresh"' in quiet_page
    assert "sits on HEAD" not in quiet_page
    assert "HEAD has moved on" not in quiet_page

    # Edit four scored files: both warning and report banner name 3 + "and 1 more".
    for rel, text in FOUR_FILES.items():
        stale_tree.write(root / rel, text + "// changed\n")

    code, _out, warn_err = _cli(root, capsys, "worklist")
    assert code == 0
    assert "src/a.ts, src/b.ts, src/c.ts and 1 more" in warn_err, warn_err
    assert "crapkit coverage --reuse-unchanged" in warn_err, warn_err
    assert "HEAD has moved on" not in warn_err, warn_err

    loud_html = tmp_path / "loud.html"
    assert _cli(root, capsys, "report", "--out", str(loud_html))[0] == 0
    loud_page = loud_html.read_text(encoding="utf-8")
    assert 'class="banner stale"' in loud_page
    assert "src/a.ts, src/b.ts, src/c.ts and 1 more" in loud_page
    assert "crapkit coverage --reuse-unchanged" in loud_page
    assert "HEAD has moved on" not in loud_page


# --- onboarding walkthrough & Check 3 (refresh clears stale) ------------------

def test_agents_walkthrough_edit_reads_stale_and_refresh_clears_it(tmp_path, capsys):
    root = _scored_repo(tmp_path, capsys)
    before, _ = _json(root, capsys, "next-item")
    assert (before["stale"], before["scored_changes"]) == (False, 0)

    stale_tree.write(root / stale_tree.REL,
                     stale_tree.APP_TS.replace('case "a": return 1;', 'case "a": return 11;'))
    mid, _ = _json(root, capsys, "next-item")
    assert (mid["stale"], mid["scored_changes"]) == (True, 1)
    assert mid["commands"]["refresh"] == "crapkit coverage --reuse-unchanged"

    code, out, err = _cli(root, capsys, "coverage", "--reuse-unchanged")
    assert code == 0, out + err

    after, _ = _json(root, capsys, "next-item")
    assert (after["stale"], after["scored_changes"]) == (False, 0)
    assert _hash_object_oracle(root) == []


# --- Check 2: freshness property test over random sequences -------------------

def test_random_edit_revert_amend_rebase_sequences_match_content_oracle(tmp_path, capsys):
    """Property check: over random edits, reverts, touches, unscored commits,
    amends, rebases, deletes and refreshes, `stale` and `scored_changes` always
    match the independent `git hash-object --path` content oracle."""
    root = _scored_repo(tmp_path, capsys, extra={"src/b.ts": FOUR_FILES["src/b.ts"]})
    rng = random.Random(20261206)
    originals = {
        stale_tree.REL: (root / stale_tree.REL).read_text(encoding="utf-8"),
        "src/b.ts": (root / "src/b.ts").read_text(encoding="utf-8"),
    }
    counter = 0

    for step in range(18):
        action = rng.choice((
            "edit", "revert", "touch", "commit_unscored",
            "amend_message", "rebase_unscored", "delete_b", "restore_b", "refresh",
        ))
        counter += 1
        if action == "edit":
            target = rng.choice(tuple(originals))
            stale_tree.write(root / target, originals[target] + f"// step {counter}\n")
        elif action == "revert":
            target = rng.choice(tuple(originals))
            stale_tree.write(root / target, originals[target])
        elif action == "touch":
            target = rng.choice(tuple(originals))
            if (root / target).is_file():
                stale_tree.age(root / target)
                stale_tree.touch(root / target)
        elif action == "commit_unscored":
            stale_tree.write(root / "NOTES.md", f"note {counter}\n")
            stale_tree.git(root, "add", "NOTES.md")
            stale_tree.git(root, "commit", "-q", "-m", f"note {counter}")
        elif action == "amend_message":
            stale_tree.git(root, "commit", "-q", "--amend", "-m", f"amend {counter}")
        elif action == "rebase_unscored":
            if (root / "src/b.ts").is_file() and all(
                (root / p).read_text(encoding="utf-8") == originals[p] for p in originals
            ):
                stale_tree.git(root, "checkout", "-q", "-B", f"side-{counter}")
                stale_tree.write(root / "SIDE.md", f"side {counter}\n")
                stale_tree.git(root, "add", "SIDE.md")
                stale_tree.git(root, "commit", "-q", "-m", f"side {counter}")
                stale_tree.git(root, "checkout", "-q", "main")
                stale_tree.write(root / "MAIN.md", f"main {counter}\n")
                stale_tree.git(root, "add", "MAIN.md")
                stale_tree.git(root, "commit", "-q", "-m", f"main {counter}")
                stale_tree.git(root, "checkout", "-q", f"side-{counter}")
                stale_tree.git(root, "rebase", "-q", "main")
                stale_tree.git(root, "checkout", "-q", "-B", "main")
        elif action == "delete_b":
            if (root / "src/b.ts").is_file():
                (root / "src/b.ts").unlink()
        elif action == "restore_b":
            stale_tree.write(root / "src/b.ts", originals["src/b.ts"])
        elif action == "refresh":
            if not (root / "src/b.ts").is_file():
                stale_tree.write(root / "src/b.ts", originals["src/b.ts"])
            assert _cli(root, capsys, "coverage", "--reuse-unchanged")[0] == 0

        expected = _hash_object_oracle(root)
        nxt, _ = _json(root, capsys, "next-item")
        wl, _ = _json(root, capsys, "worklist", "--json")
        for label, doc in (("next-item", nxt), ("worklist", wl)):
            assert doc["scored_changes"] == len(expected), (step, action, label, expected, doc)
            assert doc["stale"] is bool(expected), (step, action, label, expected, doc)
        if action == "refresh":
            assert nxt["stale"] is False and wl["stale"] is False
