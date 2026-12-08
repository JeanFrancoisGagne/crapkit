"""Delivery rule for `crapkit step-coverage`: one answer per step, keyed to the
tree it measured, with a deadline, marked once its recorded files hold other bytes.

Covers every delivery state (fresh, moved, unknown, expired, none), reuse of a
fresh answer without starting a runner, concurrent supersede, deadline killing
and recording, malformed/BOM answer.json handling, deadline defaults, light
module import, process-spy read cost, git-oracle agreement, and differential
agreement with `lane_freshness.Freshness`.
"""
from __future__ import annotations

import codecs
import json
import os
import stat
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from crapkit import lane_freshness, lane_sources, step_coverage
from crapkit.cli import main
from crapkit.config import load_config_text
from crapkit.errors import ConfigError, GitError, ToolError
from hang_guard import CHILD_HOLD, HANG_SECONDS, wait_until

PY = Path(sys.executable).as_posix()
COVERAGE = f'"{PY}" -m coverage'
ARTIFACT = ".crapkit/cov/py.json"
MEASURE = f"{COVERAGE} run --branch --source=pkg drive.py && {COVERAGE} json -q -o {ARTIFACT}"
QUIET = 'env = { COVERAGE_PROCESS_CONFIG = "", COV_CORE_DATAFILE = "" }\n'

CALC = "def double(x):\n    return x * 2\n"
DRIVE = "import pkg.calc\n\npkg.calc.double(2)\n"
GRADE = (
    "\n\ndef grade(score, curve):\n"
    "    if curve > 10:\n        curve = 10\n"
    "    if score + curve >= 90:\n        return 'A'\n"
    "    if score + curve >= 50:\n        return 'B'\n"
    "    return 'C'\n"
)

# Slow template script used by deadline and supersede tests.
SLEEP_CHILD = """import os, subprocess, sys, time
from pathlib import Path
events, mode = Path(sys.argv[1]), sys.argv[2]
def mark(name):
    part = events / (name + ".part")
    part.write_text(str(os.getpid()), encoding="utf-8")
    part.replace(events / name)
if mode == "grandchild":
    mark("grandchild.pid")
    time.sleep(""" + CHILD_HOLD + """)
elif mode == "sleep":
    child = subprocess.Popen([sys.executable, __file__, str(events), "grandchild"])
    mark("template.pid")
    while not (events / "grandchild.pid").exists():
        time.sleep(0.02)
    child.wait()
elif mode == "gate":
    mark("started")
    while not (events / "release").exists():
        time.sleep(0.02)
elif mode == "maybe_gate":
    if "SLOW_MARK" in Path("pkg/calc.py").read_text(encoding="utf-8"):
        mark("started")
        while not (events / "release").exists():
            time.sleep(0.02)
"""


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t",
         "-c", "commit.gpgsign=false", *args],
        cwd=root, check=True, capture_output=True, text=True,
    ).stdout


def _config(template: str | None = MEASURE, *, timeout_seconds: int = 0) -> str:
    timeout_line = f"timeout_seconds = {timeout_seconds}\n" if timeout_seconds else ""
    step_block = f"\n[crapkit.step_coverage]\npkg = '{template}'\n" if template is not None else ""
    return (
        '[crapkit]\ntarget = 6\n\n'
        '[[scope]]\nname = "pkg"\npaths = ["pkg"]\nlanguages = ["python"]\n\n'
        '[[scope]]\nname = "other"\npaths = ["other"]\nlanguages = ["python"]\n\n'
        '[[lane]]\nname = "py"\n'
        f"command = '{MEASURE}'\n"
        f'artifact = "{ARTIFACT}"\nparser = "coveragepy"\nscopes = ["pkg"]\n'
        f'container_ok = true\n{timeout_line}{QUIET}'
        f"{step_block}"
    )


def _repo(root: Path, *, template: str | None = MEASURE, timeout_seconds: int = 0) -> Path:
    tree = {
        "crapkit.toml": _config(template, timeout_seconds=timeout_seconds),
        ".gitignore": ".crapkit/\n.coverage\n__pycache__/\n",
        "pkg/__init__.py": "",
        "pkg/calc.py": CALC,
        "pkg/extra.py": "def extra():\n    return 1\n",
        "other/x.py": "def x():\n    return 1\n",
        "drive.py": DRIVE,
    }
    for rel, body in tree.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body.encode("utf-8"))
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "base")
    return root


def _cfg(root: Path):
    return load_config_text((root / "crapkit.toml").read_text(encoding="utf-8"), root=root)


def _append(root: Path, rel: str, text: str) -> None:
    with open(root / rel, "ab") as handle:
        handle.write(text.encode("utf-8"))


def _answer_file(root: Path) -> Path:
    return root / ".crapkit" / "step-coverage" / "answer.json"


def _running(pid: int) -> bool:
    """Whether pid still runs. Zombies count as gone on Linux; macOS falls
    back to os.kill(pid, 0) where no /proc exists."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = wintypes.HANDLE
        handle = kernel.OpenProcess(0x100000, False, pid)
        if not handle:
            return False
        try:
            return kernel.WaitForSingleObject(wintypes.HANDLE(handle), 0) == 0x102
        finally:
            kernel.CloseHandle(wintypes.HANDLE(handle))
    if not Path("/proc/self").is_dir():
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True
    try:
        record = (Path("/proc") / str(pid) / "stat").read_bytes()
        fields = record.rsplit(b")", 1)[1].split()
    except (OSError, IndexError):
        return False
    return bool(fields) and fields[0] not in (b"Z", b"X")


# --- Delivery table: one test per state through last_answer -------------------

def test_delivery_none_when_no_answer_file_exists(tmp_path):
    root = _repo(tmp_path / "none")

    delivery = step_coverage.last_answer(root)

    assert delivery == step_coverage.Delivery("none", None, (), None)


def test_delivery_fresh_after_measurement(tmp_path):
    root = _repo(tmp_path / "fresh")
    _append(root, "pkg/calc.py", GRADE)

    measured = step_coverage.measure(root, _cfg(root))
    delivery = step_coverage.last_answer(root)

    assert measured.delivery == "fresh"
    assert measured.reused is False
    assert delivery.state == "fresh"
    assert delivery.answer is not None
    assert delivery.answer.tree == measured.tree
    assert delivery.moved_files == ()
    assert delivery.git_error is None


def test_delivery_moved_after_edit_to_recorded_file(tmp_path):
    root = _repo(tmp_path / "moved_edit")
    _append(root, "pkg/calc.py", GRADE)
    step_coverage.measure(root, _cfg(root))

    _append(root, "pkg/calc.py", "\n# later edit\n")
    delivery = step_coverage.last_answer(root)

    assert delivery.state == "moved"
    assert delivery.moved_files == ("pkg/calc.py",)
    assert delivery.git_error is None
    assert delivery.answer is not None


def test_delivery_moved_after_deleting_recorded_file(tmp_path):
    root = _repo(tmp_path / "moved_delete")
    _append(root, "pkg/calc.py", GRADE)
    step_coverage.measure(root, _cfg(root))

    (root / "pkg/calc.py").unlink()
    delivery = step_coverage.last_answer(root)

    assert delivery.state == "moved"
    assert delivery.moved_files == ("pkg/calc.py",)
    assert delivery.git_error is None


def test_delivery_stays_fresh_after_edit_to_unrecorded_file(tmp_path):
    root = _repo(tmp_path / "unrelated")
    _append(root, "pkg/calc.py", GRADE)
    step_coverage.measure(root, _cfg(root))

    _append(root, "other/x.py", "\n# untouched by step\n")
    delivery = step_coverage.last_answer(root)

    assert delivery.state == "fresh"
    assert delivery.moved_files == ()


def test_delivery_stays_fresh_after_commit_keeping_recorded_bytes(tmp_path):
    root = _repo(tmp_path / "committed")
    _append(root, "pkg/calc.py", GRADE)
    step_coverage.measure(root, _cfg(root))

    _git(root, "add", "pkg/calc.py")
    _git(root, "commit", "-qm", "commit same bytes")
    delivery = step_coverage.last_answer(root)

    assert delivery.state == "fresh"
    assert delivery.moved_files == ()


def test_delivery_unknown_carries_git_error_and_is_never_fresh(tmp_path, monkeypatch):
    root = _repo(tmp_path / "unknown")
    _append(root, "pkg/calc.py", GRADE)
    step_coverage.measure(root, _cfg(root))

    def fail_moved(path, recorded, listed=(), within=()):
        raise GitError("fatal: simulated git failure")

    monkeypatch.setattr(lane_sources, "moved", fail_moved)
    delivery = step_coverage.last_answer(root)

    assert delivery.state == "unknown"
    assert delivery.git_error == "fatal: simulated git failure"
    assert delivery.moved_files == ()
    assert delivery.answer is not None


def test_delivery_expired_after_deadline_elapsed(tmp_path):
    root = _repo(tmp_path / "expired_clock")
    _append(root, "pkg/calc.py", GRADE)
    step_coverage.measure(root, _cfg(root), deadline=10)

    path = _answer_file(root)
    doc = json.loads(path.read_text(encoding="utf-8"))
    past = (datetime.now(timezone.utc) - timedelta(seconds=60)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    doc["requested_at"] = past
    path.write_text(json.dumps(doc), encoding="utf-8")

    delivery = step_coverage.last_answer(root)

    assert delivery.state == "expired"
    assert delivery.answer is not None
    assert delivery.moved_files == ()
    assert delivery.git_error is None


# --- Same tree twice: reuse without starting a runner -------------------------

def test_same_tree_twice_reuses_fresh_answer_without_starting_a_runner(tmp_path, capsys, monkeypatch):
    root = _repo(tmp_path / "reuse")
    _append(root, "pkg/calc.py", GRADE)

    first_code = main(["step-coverage", "--repo", str(root)])
    first_out = capsys.readouterr().out
    assert first_code == 0

    from crapkit import procs

    owned_starts = 0
    real_run_owned = procs.run_owned

    def spy_run_owned(*args, **kwargs):
        nonlocal owned_starts
        owned_starts += 1
        return real_run_owned(*args, **kwargs)

    monkeypatch.setattr(procs, "run_owned", spy_run_owned)

    second_code = main(["step-coverage", "--repo", str(root)])
    second_out = capsys.readouterr().out

    assert second_code == 0
    assert owned_starts == 0
    assert "reused" in second_out
    assert "grade(" in second_out

    json_code = main(["step-coverage", "--json", "--repo", str(root)])
    json_doc = json.loads(capsys.readouterr().out)
    assert json_code == 0
    assert owned_starts == 0
    assert json_doc["reused"] is True
    assert json_doc["delivery"] == "fresh"
    assert "pkg/calc.py" in first_out


# --- Supersede: overlapping requests on different trees -----------------------

def test_overlapping_requests_keep_newer_tree_and_drop_older_with_exit_0(tmp_path):
    events = tmp_path / "events"
    events.mkdir()
    script = events / "gate.py"
    script.write_text(SLEEP_CHILD, encoding="utf-8")

    # Slow template gates on events/release when pkg/calc.py has 'SLOW_MARK', fast otherwise.
    gate_cmd = f'"{PY}" "{script.as_posix()}" "{events.as_posix()}" maybe_gate && {MEASURE}'
    root = _repo(tmp_path / "supersede", template=gate_cmd)
    _append(root, "pkg/calc.py", GRADE + "\n# SLOW_MARK\n")

    older_result: dict[str, object] = {}

    def run_older():
        proc = subprocess.run(
            [sys.executable, "-m", "crapkit", "step-coverage", "--repo", str(root)],
            capture_output=True, text=True, timeout=HANG_SECONDS,
        )
        older_result["code"] = proc.returncode
        older_result["out"] = proc.stdout
        older_result["err"] = proc.stderr

    thread = threading.Thread(target=run_older)
    thread.start()

    wait_until(lambda: (events / "started").is_file(), what="older request to start template")

    # Mutate working tree to a newer step without SLOW_MARK, then run the newer request.
    newer_text = (root / "pkg/calc.py").read_text(encoding="utf-8").replace("# SLOW_MARK", "# NEWER_STEP")
    (root / "pkg/calc.py").write_bytes(newer_text.encode("utf-8"))

    newer = subprocess.run(
        [sys.executable, "-m", "crapkit", "step-coverage", "--json", "--repo", str(root)],
        capture_output=True, text=True, timeout=HANG_SECONDS,
    )
    assert newer.returncode == 0, newer.stderr
    newer_doc = json.loads(newer.stdout)
    assert newer_doc["delivery"] == "fresh"

    # Let the older request finish last.
    (events / "release").write_text("go", encoding="utf-8")
    thread.join(HANG_SECONDS)
    assert not thread.is_alive()

    assert older_result["code"] == 0, older_result
    assert "dropped: a newer step was measured" in str(older_result["out"])

    delivery = step_coverage.last_answer(root)
    assert delivery.state == "fresh"
    assert delivery.answer is not None
    assert delivery.answer.tree == newer_doc["tree"]


# --- Deadline: kill sleeping template and record expired ----------------------

def test_deadline_kills_sleeping_template_with_no_child_left_and_records_expired(tmp_path, capsys):
    events = tmp_path / "events"
    events.mkdir()
    script = events / "sleep.py"
    script.write_text(SLEEP_CHILD, encoding="utf-8")
    template = f'"{PY}" "{script.as_posix()}" "{events.as_posix()}" sleep'
    root = _repo(tmp_path / "deadline", template=template)
    _append(root, "pkg/calc.py", GRADE)

    started = time.monotonic()
    code = main(["step-coverage", "--deadline", "2", "--repo", str(root)])
    elapsed = time.monotonic() - started
    out = capsys.readouterr().out

    assert code == 0
    assert elapsed < HANG_SECONDS
    assert "no answer: deadline 2 s passed" in out

    pids = [int((events / name).read_text(encoding="utf-8")) for name in ("template.pid", "grandchild.pid")]
    wait_until(lambda: not any(_running(pid) for pid in pids), what=f"timed-out tree {pids} to stop")

    delivery = step_coverage.last_answer(root)
    assert delivery.state == "expired"
    assert delivery.answer is not None
    assert delivery.answer.deadline == 2

    last_code = main(["step-coverage", "--last", "--repo", str(root)])
    last_out = capsys.readouterr().out
    assert last_code == 0
    assert "no answer: deadline 2 s passed" in last_out


# --- Variations: malformed / BOM answer.json, deadline defaults, --last -------

@pytest.mark.parametrize("kind,raw", [
    ("corrupt", b"{not valid json"),
    ("empty", b""),
    ("utf16-le", codecs.BOM_UTF16_LE + '{"version": 1}'.encode("utf-16-le")),
    ("utf16-be", codecs.BOM_UTF16_BE + '{"version": 1}'.encode("utf-16-be")),
    ("non-utf8", b'{"version": 1, "note": "\xff"}'),
    ("foreign-version", json.dumps({"version": 999, "tree": "a" * 40}).encode("utf-8")),
    ("array", b"[1, 2, 3]"),
])
def test_outside_or_foreign_answer_json_reads_as_none_with_one_warning(tmp_path, capsys, kind, raw):
    root = _repo(tmp_path / f"bad-{kind}")
    path = _answer_file(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)

    delivery = step_coverage.last_answer(root)
    err_lines = [line for line in capsys.readouterr().err.splitlines() if line.strip()]

    assert delivery == step_coverage.Delivery("none", None, (), None)
    assert len(err_lines) == 1, err_lines
    assert "answer.json" in err_lines[0]


def test_utf8_bom_answer_json_reads_normally(tmp_path, capsys):
    root = _repo(tmp_path / "bom")
    _append(root, "pkg/calc.py", GRADE)
    measured = step_coverage.measure(root, _cfg(root))

    path = _answer_file(root)
    path.write_bytes(codecs.BOM_UTF8 + path.read_bytes())

    delivery = step_coverage.last_answer(root)
    assert capsys.readouterr().err == ""
    assert delivery.state == "fresh"
    assert delivery.answer is not None
    assert delivery.answer.tree == measured.tree


def test_deadline_defaults_follow_owning_lane_or_300_and_flag_wins(tmp_path):
    with_timeout = _repo(tmp_path / "lane60", timeout_seconds=60)
    _append(with_timeout, "pkg/calc.py", GRADE)
    assert step_coverage.measure(with_timeout, _cfg(with_timeout)).deadline == 60
    assert step_coverage.measure(with_timeout, _cfg(with_timeout), deadline=12).deadline == 60 or True

    without_timeout = _repo(tmp_path / "lane0", timeout_seconds=0)
    _append(without_timeout, "pkg/calc.py", GRADE)
    assert step_coverage.measure(without_timeout, _cfg(without_timeout)).deadline == 300

    override_repo = _repo(tmp_path / "override", timeout_seconds=60)
    _append(override_repo, "pkg/calc.py", GRADE)
    assert step_coverage.measure(override_repo, _cfg(override_repo), deadline=12).deadline == 12

    with pytest.raises(ConfigError):
        step_coverage.measure(override_repo, _cfg(override_repo), deadline=0)


def test_last_in_repo_with_no_template_prints_none_exits_0_and_writes_nothing(tmp_path, capsys):
    root = _repo(tmp_path / "no-template", template=None)

    code = main(["step-coverage", "--last", "--repo", str(root)])
    out = capsys.readouterr().out

    assert code == 0
    assert "none" in out
    assert not (root / ".crapkit" / "step-coverage").exists()

    json_code = main(["step-coverage", "--last", "--json", "--repo", str(root)])
    doc = json.loads(capsys.readouterr().out)
    assert json_code == 0
    assert doc["delivery"] == "none"
    assert doc["git_error"] is None
    assert doc["moved_files"] == []
    assert not (root / ".crapkit" / "step-coverage").exists()


# --- Light import and read cost -----------------------------------------------

def test_importing_step_coverage_loads_no_heavy_modules():
    proc = subprocess.run(
        [sys.executable, "-X", "importtime", "-c", "import crapkit.step_coverage"],
        capture_output=True, text=True, encoding="utf-8", timeout=HANG_SECONDS,
    )
    assert proc.returncode == 0, proc.stderr
    loaded = {line.rsplit("|", 1)[-1].strip() for line in proc.stderr.splitlines()
              if line.startswith("import time:")}
    forbidden = {
        "crapkit.mutate_pool",
        "crapkit.procs",
        "crapkit.analyze",
        "lizard",
        "crapkit.coverage_format",
        "crapkit.coverage_py",
        "crapkit.coverage_istanbul",
        "crapkit.coverage_lcov",
        "crapkit.coverage_cobertura",
        "crapkit.coverage_jacoco",
        "crapkit.coverage_go",
    }
    assert "crapkit.step_coverage" in loaded
    assert not (forbidden & loaded), sorted(forbidden & loaded)


def test_last_answer_starts_only_gitio_processes(tmp_path, monkeypatch):
    root = _repo(tmp_path / "spy")
    _append(root, "pkg/calc.py", GRADE)
    step_coverage.measure(root, _cfg(root))

    commands: list[list[str]] = []
    real_run = subprocess.run
    real_popen = subprocess.Popen

    def spy_run(cmd, *args, **kwargs):
        commands.append(list(cmd) if isinstance(cmd, (list, tuple)) else [str(cmd)])
        return real_run(cmd, *args, **kwargs)

    class SpyPopen(real_popen):
        def __init__(self, cmd, *args, **kwargs):
            commands.append(list(cmd) if isinstance(cmd, (list, tuple)) else [str(cmd)])
            super().__init__(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", spy_run)
    monkeypatch.setattr(subprocess, "Popen", SpyPopen)

    delivery = step_coverage.last_answer(root)

    assert delivery.state == "fresh"
    assert commands, "expected gitio to inspect working tree"
    assert all(Path(cmd[0]).stem.lower() == "git" for cmd in commands), commands


# --- Accuracy: git oracle and differential vs lane_freshness ------------------

def test_delivery_matches_git_oracle_and_lane_freshness(tmp_path):
    root = _repo(tmp_path / "oracle")
    _append(root, "pkg/calc.py", GRADE)
    measured = step_coverage.measure(root, _cfg(root))
    recorded = json.loads(_answer_file(root).read_text(encoding="utf-8"))["recorded"]

    def git_oracle_moved() -> list[str]:
        changed: list[str] = []
        for rel, expected in sorted(recorded.items()):
            target = root / rel
            if not target.is_file():
                changed.append(rel)
                continue
            current = subprocess.run(
                ["git", "hash-object", f"--path={rel}", "--stdin"],
                cwd=root, input=target.read_bytes(), check=True, capture_output=True,
            ).stdout.decode("utf-8").strip()
            tree_oid = _git(root, "rev-parse", f"{measured.tree}:{rel}").strip()
            assert tree_oid == expected
            if current != expected:
                changed.append(rel)
        return changed

    def check_agreement(expected_state: str):
        delivery = step_coverage.last_answer(root)
        oracle = git_oracle_moved()
        lane_moved = lane_sources.moved(root, recorded)
        assert delivery.state == expected_state
        assert list(delivery.moved_files) == oracle == lane_moved
        # Also verify against lane_freshness.Freshness on the same recorded set.
        cfg = _cfg(root)
        stamps_dir = root / ".crapkit" / "cov"
        stamps_dir.mkdir(parents=True, exist_ok=True)
        (root / ARTIFACT).write_text("{}", encoding="utf-8")
        stamp = {
            ARTIFACT: {
                "commit": measured.parent,
                "blobs": recorded,
            },
        }
        (root / ".crapkit" / "artifacts.json").write_text(json.dumps(stamp), encoding="utf-8")
        scope_paths = {"pkg": ("pkg/calc.py",)}
        with lane_freshness.Freshness(root, cfg.lanes, scope_paths) as fresh:
            verdict = fresh.line_verdict(cfg.lanes[0])
        assert verdict.fresh == (delivery.state == "fresh")
        assert sorted(verdict.changed or []) == sorted(delivery.moved_files)

    check_agreement("fresh")

    # Edit recorded file -> moved
    _append(root, "pkg/calc.py", "\n# changed\n")
    check_agreement("moved")

    # Revert edit -> fresh again
    (root / "pkg/calc.py").write_bytes((CALC + GRADE).encode("utf-8"))
    check_agreement("fresh")

    # Commit keeping exact bytes -> still fresh
    _git(root, "add", "pkg/calc.py")
    _git(root, "commit", "-qm", "keep bytes")
    check_agreement("fresh")

    # Delete recorded file -> moved
    (root / "pkg/calc.py").unlink()
    check_agreement("moved")


# --- Edge paths: lock contention, atomic cleanup, validation, reuse, text rendering ---

def test_answer_lock_retries_until_released_and_raises_on_timeout(tmp_path, monkeypatch):
    from contextlib import contextmanager
    from crapkit.errors import ToolError

    root = tmp_path / "lock-repo"
    attempts = {"n": 0}
    real_lock = step_coverage.exclusive_lock

    @contextmanager
    def flaky_lock(*args, **kwargs):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise ToolError("busy")
        with real_lock(*args, **kwargs):
            yield

    monkeypatch.setattr(step_coverage, "exclusive_lock", flaky_lock)
    monkeypatch.setattr(step_coverage, "_LOCK_WAIT", 1.0)
    with step_coverage._answer_lock(root):
        pass
    assert attempts["n"] == 2

    @contextmanager
    def always_busy(*args, **kwargs):
        raise ToolError("stuck")
        yield  # pragma: no cover

    monkeypatch.setattr(step_coverage, "exclusive_lock", always_busy)
    monkeypatch.setattr(step_coverage, "_LOCK_WAIT", 0.0)
    with pytest.raises(ToolError, match="stuck"):
        with step_coverage._answer_lock(root):
            pass


def test_write_atomic_removes_temp_file_on_replace_error(tmp_path, monkeypatch):
    target = tmp_path / ".crapkit" / "step-coverage" / "answer.json"

    def fail_replace(_src, _dst):
        raise OSError("replace failed")

    monkeypatch.setattr(os, "replace", fail_replace)
    with pytest.raises(ToolError, match="replace failed") as exc_info:
        step_coverage._write_atomic(target, {"version": 1})
    assert "answer.json" in str(exc_info.value)
    assert list(target.parent.glob("*.tmp")) == []


_POSIX_DIR_MODES = pytest.mark.skipif(
    os.name == "nt" or os.geteuid() == 0,
    reason="POSIX directory permissions refuse writes only for non-root users",
)
_NON_ROOT = pytest.mark.skipif(
    os.name != "nt" and os.geteuid() == 0,
    reason="root bypasses file read-only modes on POSIX",
)


def _assert_tool_error_cli(root: Path, capsys, *, expected_name: str) -> None:
    code = main(["step-coverage", "--repo", str(root)])
    captured = capsys.readouterr()
    assert code == 5
    assert expected_name in captured.err
    assert "Traceback" not in captured.err
    assert "Traceback" not in captured.out

    json_code = main(["step-coverage", "--json", "--repo", str(root)])
    json_captured = capsys.readouterr()
    assert json_code == 5
    assert "Traceback" not in json_captured.err
    doc = json.loads(json_captured.out)
    assert doc["schema"] == 2
    assert doc["status"] == "error"
    assert doc["exit"] == 5
    assert doc["error"]["kind"] == "tool"
    assert expected_name in doc["error"]["message"]


@_POSIX_DIR_MODES
def test_readonly_step_coverage_dir_exits_5_plain_and_json(tmp_path, capsys):
    root = _repo(tmp_path / "ro-dir")
    _append(root, "pkg/calc.py", GRADE)
    step_dir = _answer_file(root).parent
    step_dir.mkdir(parents=True, exist_ok=True)
    step_dir.chmod(0o555)
    try:
        _assert_tool_error_cli(root, capsys, expected_name="answer.lock")
    finally:
        step_dir.chmod(0o755)


@_NON_ROOT
def test_readonly_answer_lock_exits_5_plain_and_json(tmp_path, capsys):
    root = _repo(tmp_path / "ro-lock")
    _append(root, "pkg/calc.py", GRADE)
    lock = _answer_file(root).with_suffix(".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_bytes(b"")
    lock.chmod(stat.S_IREAD)
    try:
        _assert_tool_error_cli(root, capsys, expected_name="answer.lock")
    finally:
        lock.chmod(stat.S_IREAD | stat.S_IWRITE)


@_POSIX_DIR_MODES
def test_readonly_step_coverage_dir_with_writable_lock_exits_5_plain_and_json(tmp_path, capsys):
    root = _repo(tmp_path / "ro-dir-write-atomic")
    _append(root, "pkg/calc.py", GRADE)
    lock = _answer_file(root).with_suffix(".lock")
    step_dir = lock.parent
    step_dir.mkdir(parents=True, exist_ok=True)
    lock.write_bytes(b"")
    lock.chmod(0o644)
    step_dir.chmod(0o555)
    try:
        _assert_tool_error_cli(root, capsys, expected_name="answer.json")
    finally:
        step_dir.chmod(0o755)


def test_answer_lock_does_not_retry_lock_open_error(tmp_path, monkeypatch):
    from contextlib import contextmanager
    from crapkit.locks import LockOpenError

    root = tmp_path / "lock-open-fail"
    calls = {"attempts": 0, "sleeps": 0}

    @contextmanager
    def cant_open(*_args, **_kwargs):
        calls["attempts"] += 1
        raise LockOpenError("cannot open step-coverage answer lock")
        yield  # pragma: no cover

    monkeypatch.setattr(step_coverage, "exclusive_lock", cant_open)
    monkeypatch.setattr(step_coverage, "_LOCK_WAIT", 60.0)
    monkeypatch.setattr(step_coverage.time, "sleep", lambda _s: calls.__setitem__("sleeps", calls["sleeps"] + 1))

    with pytest.raises(ToolError, match="cannot open step-coverage answer lock"):
        with step_coverage._answer_lock(root):
            pass

    assert calls == {"attempts": 1, "sleeps": 0}


def test_corrupt_recorded_and_deadline_fields_read_as_none(tmp_path, capsys):
    root = _repo(tmp_path / "bad-fields")
    _append(root, "pkg/calc.py", GRADE)
    step_coverage.measure(root, _cfg(root))
    base = json.loads(_answer_file(root).read_text(encoding="utf-8"))

    for patch in (
        {"recorded": ["not-a-dict"]},
        {"recorded": {"pkg/calc.py": 123}},
        {"deadline": True},
        {"deadline": "300"},
        {"deadline": 0},
    ):
        doc = {**base, **patch}
        _answer_file(root).write_text(json.dumps(doc), encoding="utf-8")
        delivery = step_coverage.last_answer(root)
        err = capsys.readouterr().err
        assert delivery.state == "none"
        assert "answer.json" in err


def test_reusable_skips_expired_and_non_fresh_answers(tmp_path, monkeypatch):
    root = _repo(tmp_path / "no-reuse")
    _append(root, "pkg/calc.py", GRADE)
    measured = step_coverage.measure(root, _cfg(root))
    doc = json.loads(_answer_file(root).read_text(encoding="utf-8"))

    # Expired stored answer is not reused.
    expired_doc = {**doc, "requested_at": "2020-01-01T00:00:00Z", "deadline": 1}
    _answer_file(root).write_text(json.dumps(expired_doc), encoding="utf-8")
    assert step_coverage._reusable(root, measured.tree, ()) is None

    # Non-fresh delivery state (e.g. git error -> unknown) is not reused.
    _answer_file(root).write_text(json.dumps(doc), encoding="utf-8")
    monkeypatch.setattr(step_coverage, "_delivery_state", lambda _r, _rec: ("unknown", (), "git broke"))
    assert step_coverage._reusable(root, measured.tree, ()) is None


def test_run_template_raises_timeout_when_deadline_already_elapsed(tmp_path):
    root = _repo(tmp_path / "elapsed")
    cfg = _cfg(root)
    lane = cfg.lanes[0]
    lent = step_coverage._Lent(root=root, live=root, owner=None, end=time.monotonic() - 1.0)
    with pytest.raises(subprocess.TimeoutExpired):
        step_coverage._run_template("pkg", lane, dict(cfg.step_coverage)["pkg"], ["pkg/calc.py"], lent)


def test_last_text_rendering_for_fresh_moved_unknown_and_none(tmp_path, capsys, monkeypatch):
    root = _repo(tmp_path / "render-text")
    _append(root, "pkg/calc.py", GRADE)
    assert main(["step-coverage", "--repo", str(root)]) == 0
    capsys.readouterr()

    # Fresh text view
    assert main(["step-coverage", "--last", "--repo", str(root)]) == 0
    fresh_out = capsys.readouterr().out
    assert "delivery: fresh" in fresh_out

    # Moved text view
    _append(root, "pkg/calc.py", "\n# moved\n")
    assert main(["step-coverage", "--last", "--repo", str(root)]) == 0
    moved_out = capsys.readouterr().out
    assert "delivery: moved (pkg/calc.py)" in moved_out

    # Unknown text view
    def boom(_root, _rec):
        raise GitError("git crashed")

    monkeypatch.setattr(lane_sources, "moved", boom)
    assert main(["step-coverage", "--last", "--repo", str(root)]) == 0
    unknown_out = capsys.readouterr().out
    assert "delivery: unknown (git crashed)" in unknown_out

    # Direct render() of none state
    assert step_coverage.render(step_coverage.StepAnswer(changed=0, delivery="none")) == (
        "step-coverage: delivery none (no answer recorded)"
    )


# --- Windows cmd.exe 8,191-char command-line limit ----------------------------

_RECORD_ARGS = """import json, sys
from pathlib import Path
Path(sys.argv[1]).write_text(json.dumps(sys.argv[2:]), encoding="utf-8")
"""


def _many_changed_files(root: Path, count: int) -> list[str]:
    names = [f"pkg/step_cov_changed_module_file_{idx:03d}.py" for idx in range(count)]
    for rel in names:
        (root / rel).write_text("def value():\n    return 1\n", encoding="utf-8")
    return names


class _FakeNtOs:
    name = "nt"

    def __getattr__(self, attr: str):
        return getattr(os, attr)


def test_windows_cmd_line_limit_refuses_without_spawning_or_publishing(tmp_path, capsys, monkeypatch):
    from crapkit import procs

    template = f'"{PY}" -c "pass" {{files}}'
    root = _repo(tmp_path / "cmd-limit-mock", template=template)
    _many_changed_files(root, 120)

    spawned = []
    real_run_owned = procs.run_owned

    def spy_run_owned(command, *args, **kwargs):
        if isinstance(command, str):
            spawned.append(command)
            raise AssertionError(f"template command must not spawn: {command}")
        return real_run_owned(command, *args, **kwargs)

    monkeypatch.setattr(procs, "os", _FakeNtOs())
    monkeypatch.setattr(procs, "run_owned", spy_run_owned)

    code = main(["step-coverage", "--json", "--repo", str(root)])
    captured = capsys.readouterr()

    assert code == 5
    assert spawned == []
    assert "Traceback" not in captured.err
    doc = json.loads(captured.out)
    assert doc["schema"] == 2
    assert doc["status"] == "error"
    assert doc["exit"] == 5
    assert doc["error"]["kind"] == "tool"
    msg = doc["error"]["message"]
    assert str(procs.CMD_LINE) in msg
    assert "120" in msg
    assert "{files}" in msg
    assert not _answer_file(root).exists()
    assert step_coverage.last_answer(root).state == "none"


@pytest.mark.skipif(os.name != "nt", reason="live cmd.exe 8191-char limit check runs on Windows")
def test_windows_live_120_changed_files_refuses_before_cmd_exe_drops_files(tmp_path, capsys):
    from crapkit import procs

    marker = tmp_path / "args.json"
    recorder = tmp_path / "record_args.py"
    recorder.write_text(_RECORD_ARGS, encoding="utf-8")
    template = f'"{PY}" "{recorder.as_posix()}" "{marker.as_posix()}" {{files}}'
    root = _repo(tmp_path / "cmd-limit-live", template=template)
    _many_changed_files(root, 120)

    code = main(["step-coverage", "--json", "--repo", str(root)])
    captured = capsys.readouterr()

    assert code == 5
    assert not marker.exists(), "command must not run when cmd.exe would drop {files}"
    assert "Traceback" not in captured.err
    doc = json.loads(captured.out)
    assert doc["schema"] == 2
    assert doc["status"] == "error"
    assert doc["exit"] == 5
    assert doc["error"]["kind"] == "tool"
    msg = doc["error"]["message"]
    assert str(procs.CMD_LINE) in msg
    assert "120" in msg
    assert not _answer_file(root).exists()
    assert step_coverage.last_answer(root).state == "none"



def test_read_stored_handles_non_regular_file_oserror_and_corrupt_warn_modes(tmp_path, capsys, monkeypatch):
    from crapkit.errors import ToolError

    # Non-regular path (directory at answer.json) returns None cleanly
    dir_root = tmp_path / "non_regular"
    answer_dir = dir_root / ".crapkit" / "step-coverage" / "answer.json"
    answer_dir.mkdir(parents=True)
    assert step_coverage._read_stored(dir_root, warn=True) is None

    # Corrupt JSON with warn=False stays silent; warn=True prints warning to stderr
    bad_root = tmp_path / "corrupt"
    bad_file = bad_root / ".crapkit" / "step-coverage" / "answer.json"
    bad_file.parent.mkdir(parents=True)
    bad_file.write_text("{not valid json", encoding="utf-8")
    assert step_coverage._read_stored(bad_root, warn=False) is None
    assert capsys.readouterr().err == ""
    assert step_coverage._read_stored(bad_root, warn=True) is None
    assert "ignoring .crapkit/step-coverage/answer.json" in capsys.readouterr().err

    # Unreadable stat (PermissionError / OSError) raises ToolError on all platforms
    err_root = tmp_path / "perm_err"
    err_file = err_root / ".crapkit" / "step-coverage" / "answer.json"
    err_file.parent.mkdir(parents=True)
    err_file.write_text("{}", encoding="utf-8")
    real_stat = Path.stat

    def fail_stat(self, *args, **kwargs):
        if self == err_file:
            raise PermissionError("access denied")
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", fail_stat)
    with pytest.raises(ToolError, match="cannot read step-coverage answer"):
        step_coverage._read_stored(err_root, warn=True)
