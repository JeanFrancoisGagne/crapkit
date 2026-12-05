"""A measurement's output lock files go when its owner releases them, so the
per-user measurements folder holds only the locks of measurements running now.
A held lock, the checkout's measurement.lock and every other caller's lock
file stay."""
from contextlib import ExitStack
import os
from pathlib import Path
import subprocess
import sys

import pytest

import crapkit
from crapkit import locks
from crapkit.config import Lane
from crapkit.errors import ToolError
from crapkit.lanes import _output_lock, measurement_owner
from crapkit.locks import exclusive_lock
from crapkit.procs import own_processes
from hang_guard import communicate, next_line

LANE = Lane(name="unit", command="unused", artifact="coverage.json", parser="coveragepy", scopes=())


@pytest.fixture
def measurements(tmp_path, monkeypatch) -> Path:
    """The measurements folder under a home in tmp_path: Path.home() reads
    HOME on POSIX and USERPROFILE on Windows."""
    home = tmp_path / "home"
    home.mkdir()
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    return home / ".cache" / "crapkit" / "measurements"


def _files(folder: Path) -> set[Path]:
    return {path for path in folder.rglob("*") if path.is_file()}


def test_each_release_removes_the_output_locks_it_took(tmp_path, measurements):
    for index in range(50):
        checkout = tmp_path / f"checkout-{index}"
        checkout.mkdir()
        with measurement_owner(checkout, [LANE]):
            assert _files(measurements) == {_output_lock(checkout / "coverage.json")}
        assert _files(measurements) == set(), f"after exit {index + 1}"
        assert (checkout / ".crapkit" / "measurement.lock").is_file()


def test_a_held_lock_stays_through_every_refusal(tmp_path, measurements):
    lock = _output_lock(tmp_path / "coverage.json")
    with measurement_owner(tmp_path, [LANE]):
        for _ in range(2):
            with pytest.raises(ToolError, match="already in use"):
                with measurement_owner(tmp_path, [LANE]):
                    pass
            assert lock.is_file()
        with pytest.raises(ToolError, match="already in use"):
            with exclusive_lock(lock, label="output", remove_on_release=True):
                pass
        assert lock.is_file()


def test_lock_files_other_callers_hold_stay_after_release(tmp_path):
    lease = tmp_path / ".crapkit" / "mutate-leases" / "run.lock"
    with own_processes([lease], label="temporary mutation worktrees"):
        pass
    with exclusive_lock(tmp_path / "pool.lock", label="pool"):
        pass
    assert lease.is_file() and (tmp_path / "pool.lock").is_file()


@pytest.mark.skipif(os.name == "nt", reason="Windows refuses to remove a file a process has open")
@pytest.mark.parametrize("replaced", [False, True], ids=["removed", "replaced"])
def test_a_lock_on_a_file_removed_before_it_was_taken_is_taken_again(tmp_path, monkeypatch, replaced):
    """A holder that removes its file on release can do so between a peer's
    open and that peer's lock, and a third process can create a new file there.
    The peer must end on the file the path names, so the next peer refuses."""
    path = tmp_path / "output.lock"
    take = locks._lock
    taken = []

    def remove_before_the_first_lock(owner, held):
        if held and not taken:
            path.unlink()
            if replaced:
                path.touch()
        take(owner, held)
        if held:
            taken.append(owner)

    monkeypatch.setattr(locks, "_lock", remove_before_the_first_lock)
    with exclusive_lock(path, label="output"):
        with pytest.raises(ToolError, match="already in use"):
            with exclusive_lock(path, label="output"):
                pass
        assert os.path.samestat(os.fstat(taken[-1].fileno()), os.stat(path))


def test_a_peer_that_locks_during_a_release_keeps_a_file_the_path_names(tmp_path, monkeypatch):
    """A peer can take the lock between the holder's unlock and its close. On
    POSIX the holder removed the name before its unlock, so the peer locks a new
    file; on Windows the holder's removal fails while the peer has the file
    open. Either way the path names the peer's file and the next peer refuses."""
    path = tmp_path / "output.lock"
    lock = locks._lock
    peer_took = []
    with ExitStack() as peer:
        def a_peer_locks_after_the_unlock(owner, held):
            lock(owner, held)
            if not held and not peer_took:
                peer_took.append(path)
                peer.enter_context(exclusive_lock(path, label="peer"))

        with exclusive_lock(path, label="output", remove_on_release=True):
            monkeypatch.setattr(locks, "_lock", a_peer_locks_after_the_unlock)
        assert peer_took
        with pytest.raises(ToolError, match="already in use"):
            with exclusive_lock(path, label="output"):
                pass
        assert path.is_file()


# Opens the lock file once told to, while the holder still holds it, then takes
# the lock once told again. argv: the directory holding crapkit, the lock file.
_OPEN_THEN_LOCK = """
import sys
sys.path.insert(0, sys.argv[1])
from crapkit.locks import _lock
sys.stdin.readline()
with open(sys.argv[2], "a+b") as owner:
    print("open", flush=True)
    sys.stdin.readline()
    _lock(owner, True)
    print("locked", flush=True)
    sys.stdin.readline()
"""


def _go_on(peer) -> str:
    peer.stdin.write("\n")
    peer.stdin.flush()
    return next_line(peer).strip()


@pytest.mark.skipif(os.name != "nt", reason="POSIX removes a file a process has open")
def test_a_file_another_process_has_open_stays_for_it(tmp_path):
    path = tmp_path / "output.lock"
    package_root = str(Path(crapkit.__file__).resolve().parent.parent)
    peer = subprocess.Popen([sys.executable, "-c", _OPEN_THEN_LOCK, package_root, str(path)],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        with exclusive_lock(path, label="output", remove_on_release=True):
            assert _go_on(peer) == "open"
        assert path.is_file()
        assert _go_on(peer) == "locked"
    finally:
        communicate(peer, "\n")
    assert peer.returncode == 0
