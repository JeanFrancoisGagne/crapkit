"""OS ownership excludes peers and ends when its process exits."""
import os
import signal
import subprocess
import sys

import pytest

from crapkit.errors import ToolError
from crapkit.locks import exclusive_lock
from hang_guard import communicate, exited


OWNER = """from pathlib import Path
import os, sys
from crapkit.locks import exclusive_lock
with exclusive_lock(Path(sys.argv[1]), label='fixture'):
    print(os.getpid(), flush=True)
    sys.stdin.readline()
"""


@pytest.fixture
def held(tmp_path):
    path = tmp_path / "owner.lock"
    process = subprocess.Popen([sys.executable, "-c", OWNER, str(path)],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True)
    try:
        holder = int(process.stdout.readline())
        assert holder > 0
        yield path, process, holder
    finally:
        communicate(process, "\n" if process.poll() is None else None)


def test_a_second_process_cannot_take_an_owned_file(held):
    path, process, _ = held
    with pytest.raises(ToolError, match="fixture already in use"):
        with exclusive_lock(path, label="fixture"):
            pytest.fail("a peer entered the owned operation")
    communicate(process, "\n")
    with exclusive_lock(path, label="fixture"):
        assert path.is_file()


def test_a_crashed_owner_releases_the_same_stable_lock_file(held):
    path, process, holder = held
    # A Windows venv launcher has a different PID from the Python lock holder.
    os.kill(holder, signal.SIGTERM)
    exited(process)
    with exclusive_lock(path, label="fixture"):
        assert path.is_file()


def test_independent_files_remain_independent(held, tmp_path):
    with exclusive_lock(tmp_path / "other.lock", label="other fixture"):
        assert held[1].poll() is None


def test_an_exception_releases_ownership(tmp_path):
    path = tmp_path / "owner.lock"
    with pytest.raises(ValueError, match="operation failed"):
        with exclusive_lock(path, label="fixture"):
            raise ValueError("operation failed")
    with exclusive_lock(path, label="fixture"):
        assert path.is_file()


def test_held_retries_replaced_lock_file_and_wraps_open_oserror(tmp_path, monkeypatch):
    from crapkit import locks
    from crapkit.locks import LockOpenError

    path = tmp_path / "retry.lock"
    seen = []

    def _names_once(owner, target):
        seen.append(target)
        return len(seen) > 1

    monkeypatch.setattr(locks, "_names", _names_once)
    with exclusive_lock(path, label="fixture"):
        assert len(seen) == 2

    directory = tmp_path / "dir.lock"
    directory.mkdir()
    with pytest.raises(LockOpenError, match="cannot open fixture lock"):
        with exclusive_lock(directory, label="fixture"):
            pass
