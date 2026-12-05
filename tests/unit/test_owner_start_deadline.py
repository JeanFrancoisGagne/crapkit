"""The measurement owner's first reply has a deadline, and a missed one leaves no owner.

`own_processes` starts the owner and waits for its first reply, which says it
holds its locks. That wait had no bound: an owner that never answered held the
command in a C `readline`, where neither Ctrl-C nor a caller's own bound could
reach it. Now the wait ends at OWNER_START_SECONDS with an exit-5 line that
names owner.log, and any exception in the waiting thread kills the owner's tree
before it propagates.
"""
import ctypes
import os
from pathlib import Path
import sys
import threading
import time

import pytest

from crapkit import _process_owner as owner_module
from crapkit.errors import ToolError
from crapkit.procs import own_processes
from hang_guard import wait_until

# An owner that starts one child, names both pids, and never answers. The file
# appears whole or not at all, so the test never reads half a line.
_SILENT = (
    "import os, subprocess, sys, time\n"
    "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'])\n"
    "with open(sys.argv[1] + '.part', 'w') as out:\n"
    "    out.write(f'{os.getpid()} {child.pid}')\n"
    "os.replace(sys.argv[1] + '.part', sys.argv[1])\n"
    "time.sleep(600)\n"
)
# An owner that answers one poll late, then holds until its input closes.
_LATE = (
    "import sys, time\n"
    "time.sleep(1)\n"
    "print('{\"ok\": true, \"held\": true}', flush=True)\n"
    "sys.stdin.read()\n"
)


class _Interrupted(BaseException):
    """What Ctrl-C or a caller's bound raises in the thread that waits."""


def _swap_owner(monkeypatch, script: str, *args: str) -> None:
    monkeypatch.setattr(owner_module, "_guardian_command",
                        lambda options, package_root: [sys.executable, "-c", script, *args])


def _pids(path: Path) -> list[int]:
    return [int(pid) for pid in path.read_text(encoding="utf-8").split()]


def _alive(pid: int) -> bool:
    """Whether pid still runs. On Linux a zombie counts as gone: a container's
    init that never reaps keeps the killed child's entry, and a zombie holds
    no lock. macOS has no /proc, and launchd reaps orphans."""
    if os.name == "nt":
        return _windows_alive(pid)
    if not Path("/proc/self").is_dir():
        return _signalled(pid)
    try:
        record = (Path("/proc") / str(pid) / "stat").read_bytes()
    except OSError:
        return False
    return record.rsplit(b")", 1)[1].split()[0] not in (b"Z", b"X")


def _signalled(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _windows_alive(pid: int) -> bool:
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = wintypes.HANDLE
    handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not handle:
        return False
    try:
        return kernel.WaitForSingleObject(wintypes.HANDLE(handle), 0) == 0x102  # WAIT_TIMEOUT
    finally:
        kernel.CloseHandle(wintypes.HANDLE(handle))


def _all_gone(pids: list[int]) -> None:
    wait_until(lambda: not any(map(_alive, pids)), what=f"processes {pids} to stop")


def test_an_owner_that_never_answers_ends_the_command_with_exit_5_and_no_process_left(tmp_path, monkeypatch):
    pids = tmp_path / "owner.pids"
    _swap_owner(monkeypatch, _SILENT, str(pids))
    monkeypatch.setattr(owner_module, "OWNER_START_SECONDS", 2)
    lock = tmp_path / ".crapkit" / "measurement.lock"

    entered = time.monotonic()
    with pytest.raises(ToolError) as raised:
        with own_processes([lock]):
            pass
    took = time.monotonic() - entered

    assert took < 4, f"own_processes took {took:.1f} s to give up on a 2 s deadline"
    line = str(raised.value)
    assert line.startswith("measurement owner did not answer within 2 s of its start"), line
    assert line.endswith(f"; it wrote nothing to {tmp_path / '.crapkit' / 'owner.log'}"), line
    assert raised.value.exit_code == 5
    _all_gone(_pids(pids))


def test_a_caller_interrupted_while_it_waits_kills_the_owner_before_it_propagates(tmp_path, monkeypatch):
    """The release after the wait waits for the owner to exit, so an owner
    still alive there held the interrupted caller after all."""
    pids = tmp_path / "owner.pids"
    _swap_owner(monkeypatch, _SILENT, str(pids))
    waiting = threading.get_ident()
    interrupt = threading.Timer(1, ctypes.pythonapi.PyThreadState_SetAsyncExc,
                                (ctypes.c_ulong(waiting), ctypes.py_object(_Interrupted)))

    entered = time.monotonic()
    interrupt.start()
    try:
        with pytest.raises(_Interrupted):
            with own_processes([tmp_path / "measurement.lock"]):
                pass
    finally:
        interrupt.cancel()
    took = time.monotonic() - entered

    assert took < 3, f"the interrupt took {took:.1f} s to land"
    _all_gone(_pids(pids))


def test_a_reply_that_comes_after_a_poll_still_starts_the_owner(tmp_path, monkeypatch):
    _swap_owner(monkeypatch, _LATE)
    monkeypatch.setattr(owner_module, "OWNER_START_SECONDS", 30)

    with own_processes([tmp_path / "measurement.lock"]) as owner:
        assert owner.held is True
        process = owner.process

    assert process.returncode == 0


def test_the_guardian_runs_this_module_with_the_working_directory_off_its_path():
    command = owner_module._guardian_command({"paths": []}, "/opt/site-packages")

    bootstrap = command[-3]
    assert command == [sys.executable, "-P", *owner_module.helper_flags(), "-c", bootstrap,
                       "/opt/site-packages", '{"paths": []}']
    assert "runpy.run_module('crapkit._process_owner', run_name='__main__')" in bootstrap
