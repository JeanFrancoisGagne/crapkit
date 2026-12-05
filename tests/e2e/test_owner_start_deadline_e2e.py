"""A measurement owner that never answers cannot hold an in-process call past its bound.

The in-process runner stops a call past its bound by raising in the call's
thread at its next Python instruction. While `coverage` waited for the owner's
first reply in a C `readline`, that thread ran none, so 30 s later faulthandler
ended the xdist worker and the session reported a crash. The wait now polls in
Python, so the bound lands, the owner's tree is killed, and the call fails its
own test. The deadline stays at its default 300 s: the runner's bound, cut to
5 s the way hang_guard says a test forces a miss, is what ends this call.
"""
import ctypes
import os
from pathlib import Path
import sys
import time

import pytest

import hang_guard
from conftest import git_commit_all, git_init_repo, run_cli
from crapkit import _process_owner as owner_module

BOUND = 5

TOML = """[crapkit]
target = 6

[[scope]]
name = "src"
paths = ["src"]
languages = ["python"]

[[lane]]
name = "py"
command = "python -c pass"
artifact = "cov.json"
parser = "coveragepy"
scopes = ["src"]
"""
# An owner that starts one child, names both pids, and never answers.
SILENT = (
    "import os, subprocess, sys, time\n"
    "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'])\n"
    "with open(sys.argv[1] + '.part', 'w') as out:\n"
    "    out.write(f'{os.getpid()} {child.pid}')\n"
    "os.replace(sys.argv[1] + '.part', sys.argv[1])\n"
    "time.sleep(600)\n"
)


def _alive(pid: int) -> bool:
    """Whether pid still runs; a Linux zombie, which a container's init may
    never reap, counts as gone."""
    if os.name == "nt":
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = wintypes.HANDLE
        handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        running = bool(handle) and kernel.WaitForSingleObject(wintypes.HANDLE(handle), 0) == 0x102
        kernel.CloseHandle(wintypes.HANDLE(handle))
        return running
    if not Path("/proc/self").is_dir():
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True
    try:
        return (Path("/proc") / str(pid) / "stat").read_bytes().rsplit(b")", 1)[1].split()[0] not in (b"Z", b"X")
    except OSError:
        return False


def test_coverage_waiting_on_a_silent_owner_fails_its_own_test_and_leaves_no_owner(tmp_path, monkeypatch):
    (tmp_path / "repo" / "src").mkdir(parents=True)
    repo = git_init_repo(tmp_path / "repo")
    (repo / "src" / "calc.py").write_text("def twice(x):\n    return 2 * x\n", encoding="utf-8")
    (repo / "crapkit.toml").write_text(TOML, encoding="utf-8")
    git_commit_all(repo, "init")
    pids = tmp_path / "owner.pids"
    monkeypatch.setattr(owner_module, "_guardian_command",
                        lambda options, package_root: [sys.executable, "-c", SILENT, str(pids)])

    started = time.monotonic()
    with monkeypatch.context() as bounded, pytest.raises(AssertionError) as missed:
        bounded.setattr(hang_guard, "HANG_SECONDS", BOUND)
        run_cli(repo, "coverage")
    took = time.monotonic() - started

    assert "'coverage'] finish within 5 s, so the call was stopped" in str(missed.value), missed.value
    assert took < BOUND + 1, f"the call took {took:.1f} s to stop at its {BOUND} s bound"
    owned = [int(pid) for pid in pids.read_text(encoding="utf-8").split()]
    hang_guard.wait_until(lambda: not any(map(_alive, owned)), what=f"owner processes {owned} to stop")
