"""Step state under `.crapkit/steps/` and step-relative history.

Covers `step.StepState`, `step.valid_session`, `step.run` history transitions
(`new`, `changed`, `same`, `back_under`), the 20-step bound, 7-day idle session
pruning, session id validation, corrupt/newer-version state recovery, concurrent
writers on one session, 0.8.1 upgrade compatibility, unignored `.crapkit/`
status, `crapkit step` text formatting (each measurement printed once), and
removal of claude_hook's 14 legacy session-memory symbols.
"""
from __future__ import annotations

import concurrent.futures
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

from crapkit import step
from crapkit.cli import claude_hook, main

TOML = """[crapkit]
target = 6

[[scope]]
name = "calc"
paths = ["calc"]
languages = ["python"]
"""

CLEAN = "def grade(n):\n    if n > 1:\n        return n + 1\n    return n\n"

DELETED_HOOK_MEMORY_SYMBOLS = (
    "_Memory",
    "_memory",
    "_git_dir",
    "_named_git_dir",
    "_path_key",
    "_digest",
    "_record",
    "_prune",
    "_sessions",
    "_last_write",
    "_MEMORY_DIR",
    "_MEMORY_DAYS",
    "_SESSION_CHARS",
    "_SESSION_MAX",
)


def _fn(name: str, branches: int, note: str = "") -> str:
    """One Python function with hand-computable ccn = 1 + branches."""
    comment = f"    # {note}\n" if note else ""
    body = "".join(f"    if n == {i}:\n        n += {i}\n" for i in range(1, branches + 1))
    return f"def {name}(n):\n{comment}{body}    return n\n"


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True,
                          text=True, encoding="utf-8")
    return done.stdout


def _write(repo: Path, rel: str, text: str) -> Path:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def _repo(root: Path, *, gitignore: bool = True) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "core.autocrlf", "false")
    _write(root, "crapkit.toml", TOML)
    if gitignore:
        _write(root, ".gitignore", ".crapkit/\n")
    _write(root, "calc/grade.py", CLEAN)
    _git(root, "add", "-A")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "base")
    return root


# --- 3-step lifecycle and repeated-edit silence -------------------------------


def test_three_step_history_new_changed_back_under_then_silent(tmp_path):
    """Step 1 new (ccn 12), step 2 changed (ccn 8, was 12 at step 1), step 3
    back_under (ccn 4, was 8 at step 2), step 4 clean stays silent."""
    repo = _repo(tmp_path / "repo")

    _write(repo, "calc/grade.py", _fn("sprawl", 11))
    r1 = step.run(step.StepEvent("end", repo, "S", ("calc/grade.py",)))
    assert (r1.step, r1.outcome) == (1, "advice")
    fn1 = r1.roots[0].functions[0]
    assert (fn1.ccn, fn1.finding) == (12, "over_ceiling")
    assert (fn1.history.status, fn1.history.was) == ("new", None)

    _write(repo, "calc/grade.py", _fn("sprawl", 7))
    r2 = step.run(step.StepEvent("end", repo, "S", ("calc/grade.py",)))
    assert (r2.step, r2.outcome) == (2, "advice")
    fn2 = r2.roots[0].functions[0]
    assert (fn2.ccn, fn2.finding) == (8, "over_ceiling")
    assert fn2.history.status == "changed"
    assert (fn2.history.was.ccn, fn2.history.was.step) == (12, 1)

    _write(repo, "calc/grade.py", _fn("sprawl", 3))
    r3 = step.run(step.StepEvent("end", repo, "S", ("calc/grade.py",)))
    assert (r3.step, r3.outcome) == (3, "advice")
    fn3 = r3.roots[0].functions[0]
    assert (fn3.ccn, fn3.finding) == (4, "back_under")
    assert fn3.history.status == "back_under"
    assert (fn3.history.was.ccn, fn3.history.was.step) == (8, 2)

    _write(repo, "calc/grade.py", _fn("sprawl", 3, note="still clean"))
    r4 = step.run(step.StepEvent("end", repo, "S", ("calc/grade.py",)))
    assert (r4.step, r4.outcome, r4.roots[0].functions) == (4, "silent", ())


def test_five_edits_same_ccn_print_once_in_step_text(tmp_path, capsys):
    """5 edits leaving one over-ceiling function's ccn unchanged produce 1
    printed block across `crapkit step --session`, not 5, and each step's JSON
    keeps the function with `same` history."""
    repo = _repo(tmp_path / "repo")
    blocks: list[str] = []
    for edit in range(1, 6):
        _write(repo, "calc/grade.py", _fn("sprawl", 7, note=f"edit {edit}"))
        code = main(["step", "--repo", str(repo), "--session", "S", "--path", "calc/grade.py"])
        out = capsys.readouterr().out
        assert code == 0
        if out.strip():
            blocks.append(out)

    assert len(blocks) == 1
    assert "crapkit advisory: 1 function(s) over ceiling 6 in calc/grade.py" in blocks[0]
    assert "new" in blocks[0]

    # One more same-ccn edit in JSON mode keeps the row with status == "same"
    _write(repo, "calc/grade.py", _fn("sprawl", 7, note="edit 6"))
    code = main(["step", "--repo", str(repo), "--session", "S", "--path", "calc/grade.py", "--json"])
    doc = json.loads(capsys.readouterr().out)
    assert code == 0
    assert (doc["step"], doc["outcome"]) == (6, "silent")
    fn = doc["roots"][0]["functions"][0]
    assert (fn["ccn"], fn["finding"], fn["history"]) == (
        8, "over_ceiling", {"status": "same", "was": {"ccn": 8, "step": 5}})


def test_step_text_marks_new_changed_back_under_and_each_location_once(tmp_path, capsys):
    """Across a session, each printed block marks `new`, `was 12 at step 1`, or
    `back under`, omits `same`, and never repeats a measurement."""
    repo = _repo(tmp_path / "repo")
    printed: list[str] = []
    for branches, note in [(11, "a"), (11, "b"), (7, "c"), (7, "d"), (3, "e"), (3, "f")]:
        _write(repo, "calc/grade.py", _fn("sprawl", branches, note=note))
        assert main(["step", "--repo", str(repo), "--session", "S", "--path", "calc/grade.py"]) == 0
        out = capsys.readouterr().out
        if out.strip():
            printed.append(out)

    assert len(printed) == 3
    assert "new" in printed[0]
    assert "was 12 at step 1" in printed[1] or "was 12 at step 2" in printed[1]
    assert "back under" in printed[2]
    loc = re.compile(r"calc/grade\.py:\d+")
    for block in printed:
        assert len(loc.findall(block)) == 1


# --- bounds: 20 steps, 7-day idle prune, session id rule ----------------------


def test_step_21_drops_step_1(tmp_path):
    """State keeps the last 20 steps in ascending step order: step 21 drops step 1."""
    repo = _repo(tmp_path / "repo")
    for n in range(1, 22):
        _write(repo, "calc/grade.py", _fn("sprawl", 7 + (n % 2), note=f"step {n}"))
        res = step.run(step.StepEvent("end", repo, "bounded", ("calc/grade.py",)))
        assert res.step == n

    state_file = repo / ".crapkit" / "steps" / "bounded.json"
    saved = json.loads(state_file.read_text(encoding="utf-8"))
    ordinals = [entry["step"] for entry in saved["steps"]]
    assert ordinals == list(range(2, 22))
    assert len(ordinals) == step.MAX_STEPS == 20


def test_idle_session_pruned_when_another_session_writes(tmp_path):
    """A session file idle past 7 days is pruned when another session writes;
    a recent session stays."""
    repo = _repo(tmp_path / "repo")
    steps_dir = repo / ".crapkit" / "steps"
    steps_dir.mkdir(parents=True)
    idle = steps_dir / "old-session.json"
    recent = steps_dir / "recent-session.json"
    idle.write_text('{"version": 1, "session": "old-session", "files": {}, "steps": []}', encoding="utf-8")
    recent.write_text('{"version": 1, "session": "recent-session", "files": {}, "steps": []}', encoding="utf-8")
    past = time.time() - (step.STATE_DAYS + 1) * 86400
    os.utime(idle, (past, past))

    _write(repo, "calc/grade.py", _fn("sprawl", 7))
    step.run(step.StepEvent("end", repo, "active-session", ("calc/grade.py",)))

    remaining = sorted(p.name for p in steps_dir.iterdir())
    assert remaining == ["active-session.json", "recent-session.json"]


@pytest.mark.parametrize("bad_id", [
    None,
    "",
    "has space",
    "x" * 129,
    "../escape",
    "a/b",
    "a\\b",
    "bad:colon",
], ids=["none", "empty", "space", "129-chars", "dot-dot", "slash", "backslash", "colon"])
def test_invalid_session_id_gets_no_state_and_first_step_answer(tmp_path, bad_id):
    """An id outside `[A-Za-z0-9_-]{1,128}` creates no state file and always
    answers as a first step (`step=None`, `status='new'`, `was=None`)."""
    repo = _repo(tmp_path / "repo")
    _write(repo, "calc/grade.py", _fn("sprawl", 7))

    first = step.run(step.StepEvent("end", repo, bad_id, ("calc/grade.py",)))
    second = step.run(step.StepEvent("end", repo, bad_id, ("calc/grade.py",)))

    assert not (repo / ".crapkit" / "steps").exists()
    for res in (first, second):
        assert (res.step, res.session, res.outcome) == (None, bad_id, "advice")
        fn = res.roots[0].functions[0]
        assert (fn.history.status, fn.history.was) == ("new", None)


def test_session_id_at_128_chars_is_valid(tmp_path):
    """Boundary: 128 valid characters is accepted and persisted."""
    repo = _repo(tmp_path / "repo")
    _write(repo, "calc/grade.py", _fn("sprawl", 7))
    sid = "A" * 128

    r1 = step.run(step.StepEvent("end", repo, sid, ("calc/grade.py",)))
    r2 = step.run(step.StepEvent("end", repo, sid, ("calc/grade.py",)))

    assert (r1.step, r2.step) == (1, 2)
    assert (repo / ".crapkit" / "steps" / f"{sid}.json").is_file()


# --- corrupt / newer version / concurrency / upgrade / git status -------------


@pytest.mark.parametrize("bad_bytes", [
    b"not valid json {{{",
    b"",
    b"\xff\xfe\x00",
    json.dumps({"version": 99, "session": "S", "files": {}, "steps": []}).encode("utf-8"),
    json.dumps(["a", "list"]).encode("utf-8"),
    json.dumps({"version": 1, "files": "bad", "steps": "bad"}).encode("utf-8"),
    json.dumps({"version": 1, "files": {}, "steps": ["not-a-dict"]}).encode("utf-8"),
    json.dumps({"version": 1, "files": {}, "steps": [{"step": 0, "paths": [], "functions": []}]}).encode("utf-8"),
    json.dumps({"version": 1, "files": {}, "steps": [{"step": 1, "paths": [], "functions": ["bad"]}]}).encode("utf-8"),
], ids=["not-json", "empty", "binary", "newer-version", "wrong-root-type", "wrong-field-types",
        "bad-step-entry", "bad-step-num", "bad-fn-entry"])
def test_corrupt_or_newer_state_file_is_replaced_cleanly_as_first_step(tmp_path, bad_bytes):
    """A state file that is not JSON or was written by a newer crapkit causes no
    traceback, answers as step 1 (`new`), and is replaced by fresh valid state."""
    repo = _repo(tmp_path / "repo")
    state_file = repo / ".crapkit" / "steps" / "S.json"
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_bytes(bad_bytes)
    _write(repo, "calc/grade.py", _fn("sprawl", 7))

    res = step.run(step.StepEvent("end", repo, "S", ("calc/grade.py",)))

    assert (res.step, res.outcome) == (1, "advice")
    fn = res.roots[0].functions[0]
    assert (fn.history.status, fn.history.was) == ("new", None)
    reloaded = json.loads(state_file.read_text(encoding="utf-8"))
    assert reloaded["version"] == step.STATE_VERSION
    assert [entry["step"] for entry in reloaded["steps"]] == [1]


def test_parallel_writers_on_one_session_never_leave_a_torn_file(tmp_path):
    """Two concurrent writers on one session leave a complete valid JSON file
    (old or new state, never torn) and no stray temp files."""
    repo = _repo(tmp_path / "repo")
    state_a = step.StepState(repo, "race")
    state_b = step.StepState(repo, "race")
    payload_a = {"version": step.STATE_VERSION, "session": "race",
                 "files": {"calc/grade.py": "a" * 64},
                 "steps": [{"step": i, "paths": ["calc/grade.py"], "functions": []} for i in range(1, 15)]}
    payload_b = {"version": step.STATE_VERSION, "session": "race",
                 "files": {"calc/grade.py": "b" * 64},
                 "steps": [{"step": i, "paths": ["calc/grade.py"], "functions": []} for i in range(1, 20)]}

    def writer(st: step.StepState, doc: dict) -> None:
        for _ in range(25):
            st.save(doc)

    state_a.save(payload_a)
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(writer, state_a, payload_a)
        f2 = pool.submit(writer, state_b, payload_b)
        for _ in range(30):
            raw = step._read_state_bytes(state_a.path)
            assert raw is not None
            parsed = json.loads(raw)
            assert parsed in (payload_a, payload_b)
            assert state_a.load() in (payload_a, payload_b)
        f1.result()
        f2.result()

    final = json.loads(state_a.path.read_text(encoding="utf-8"))
    assert final in (payload_a, payload_b)
    leftover_tmps = [p.name for p in state_a.path.parent.iterdir() if p.suffix != ".json"]
    assert leftover_tmps == []


def test_upgrade_from_081_leaves_git_dir_memory_unused(tmp_path):
    """A pre-existing 0.8.1 `.git/crapkit/claude-hook/` directory is left
    untouched and does not break the first 0.9.0 step."""
    repo = _repo(tmp_path / "repo")
    legacy = repo / ".git" / "crapkit" / "claude-hook" / "S" / "deadbeef"
    legacy.parent.mkdir(parents=True)
    legacy.write_text("0" * 64, encoding="ascii")
    _write(repo, "calc/grade.py", _fn("sprawl", 7))

    res = step.run(step.StepEvent("end", repo, "S", ("calc/grade.py",)))

    assert (res.step, res.outcome) == (1, "advice")
    assert legacy.read_text(encoding="ascii") == "0" * 64
    assert (repo / ".crapkit" / "steps" / "S.json").is_file()


def test_unignored_crapkit_dir_shows_only_untracked_crapkit_in_git_status(tmp_path):
    """A config root whose `.gitignore` does not list `.crapkit/` shows only
    the same untracked `.crapkit/` that `crapkit coverage` leaves there."""
    repo = _repo(tmp_path / "repo", gitignore=False)
    _write(repo, "calc/grade.py", _fn("sprawl", 7))
    before = _git(repo, "status", "--porcelain")

    step.run(step.StepEvent("end", repo, "S", ("calc/grade.py",)))
    after = _git(repo, "status", "--porcelain")

    assert before == " M calc/grade.py\n"
    assert after == " M calc/grade.py\n?? .crapkit/\n"


def test_content_digests_do_not_order_steps_and_multi_file_isolation(tmp_path):
    """Reverting bytes still increments step ordinals; editing a second file
    does not falsely mark the first file's breach as back_under."""
    repo = _repo(tmp_path / "repo")
    _write(repo, "calc/other.py", CLEAN)
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "other")

    src_12 = _fn("sprawl", 11)
    src_8 = _fn("sprawl", 7)
    _write(repo, "calc/grade.py", src_12)
    r1 = step.run(step.StepEvent("end", repo, "S", ("calc/grade.py",)))

    # Step 2 touches a different file: grade.py must not emit back_under
    _write(repo, "calc/other.py", _fn("helper", 7))
    r2 = step.run(step.StepEvent("end", repo, "S", ("calc/other.py",)))
    assert r2.step == 2
    assert [fn.path for fn in r2.roots[0].functions] == ["calc/other.py"]

    # Step 3 changes grade.py to ccn 8 -> compares against step 1
    _write(repo, "calc/grade.py", src_8)
    r3 = step.run(step.StepEvent("end", repo, "S", ("calc/grade.py",)))
    assert r3.step == 3
    fn3 = r3.roots[0].functions[0]
    assert (fn3.history.status, fn3.history.was.ccn, fn3.history.was.step) == ("changed", 12, 1)

    # Step 4 reverts grade.py back to the exact bytes of step 1 -> ordinal still advances to 4
    _write(repo, "calc/grade.py", src_12)
    r4 = step.run(step.StepEvent("end", repo, "S", ("calc/grade.py",)))
    assert r4.step == 4
    fn4 = r4.roots[0].functions[0]
    assert (fn4.history.status, fn4.history.was.ccn, fn4.history.was.step) == ("changed", 8, 3)


def test_deleted_claude_hook_session_memory_symbols_are_absent():
    """All 14 legacy session-memory symbols are removed from `claude_hook.py`."""
    present = [name for name in DELETED_HOOK_MEMORY_SYMBOLS if hasattr(claude_hook, name)]
    assert present == []


def test_state_io_retries_and_unreadable_paths_degrade_cleanly(tmp_path, monkeypatch):
    """Transient OS errors retry then succeed or fall back cleanly without crashing."""
    repo = _repo(tmp_path / "repo")
    target = tmp_path / "state.json"
    target.write_bytes(b"ok")

    # _read_state_bytes: transient OSError then success, and exhausted retries -> None
    orig_read = Path.read_bytes
    calls = [0]

    def flaky_read(self):
        calls[0] += 1
        if calls[0] == 1:
            raise PermissionError("busy")
        return orig_read(self)

    monkeypatch.setattr(Path, "read_bytes", flaky_read)
    assert step._read_state_bytes(target, retries=2) == b"ok"

    monkeypatch.setattr(Path, "read_bytes", lambda self: (_ for _ in ()).throw(PermissionError("locked")))
    assert step._read_state_bytes(target, retries=1) is None
    monkeypatch.setattr(Path, "read_bytes", orig_read)

    # _replace_with_retry: transient OSError then success, and exhausted retries cleans up tmp
    tmp_ok = tmp_path / "a.tmp"
    tmp_ok.write_bytes(b"new")
    orig_replace = os.replace
    rep_calls = [0]

    def flaky_replace(src, dst):
        rep_calls[0] += 1
        if rep_calls[0] == 1:
            raise PermissionError("busy")
        return orig_replace(src, dst)

    monkeypatch.setattr(os, "replace", flaky_replace)
    assert step._replace_with_retry(tmp_ok, target, retries=2) is True
    assert target.read_bytes() == b"new"

    tmp_fail = tmp_path / "b.tmp"
    tmp_fail.write_bytes(b"drop")
    monkeypatch.setattr(os, "replace", lambda src, dst: (_ for _ in ()).throw(PermissionError("locked")))
    assert step._replace_with_retry(tmp_fail, target, retries=1) is False
    assert not tmp_fail.exists()
    monkeypatch.setattr(os, "replace", orig_replace)

    # _unlink_quiet ignores missing path
    step._unlink_quiet(tmp_path / "already-gone.tmp")

    # _path_bytes_judged returns False when path inside a config root cannot be read
    missing_in_repo = repo / "calc" / "missing.py"
    assert step.StepState.reader("S").judged(missing_in_repo) is False

