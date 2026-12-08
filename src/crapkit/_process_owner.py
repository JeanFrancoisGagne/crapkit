"""Own command trees until they stop, and keep measurement locks until then.

`own_processes` yields an owner client. Windows without leases registers Jobs
in this process. Every other owner is a guardian: this module run as a script,
holding the locks and the registered trees. The caller keeps its stdin open.
EOF means normal release or a dead caller; both stop any commands still
registered before releasing the OS locks.

A caller asks `prepare` for a command's registration before spawning it and
hands that registration back to `register_then` unread. Requests to the
guardian are built and parsed here and nowhere else.
"""
from contextlib import ExitStack, contextmanager, nullcontext, suppress
import json
import os
from pathlib import Path
import queue
import signal
import subprocess
import sys
import threading
import time

from .errors import ToolError
from .locks import LockOpenError, exclusive_lock
from .programs import require

_OWN_GROUP = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
              if os.name == "nt" else {"start_new_session": True})

_PROC = Path("/proc")
# How long a guardian may take to hold its locks and say so, and how often the
# caller looks for that reply while it waits. The deadline ends a start that
# never answers, not a slow one: a guardian on a loaded Windows host answered
# after more than 60 s. A short poll leaves room for taskkill, which takes
# about 0.4 s on Windows, inside a caller's bound.
OWNER_START_SECONDS = 300
_POLL_SECONDS = 0.1
_OWNER_INPUTS = set()
_OWNER_INPUTS_LOCK = threading.RLock()


def _close_forked_inputs():
    # Raw close cannot flush a parent's pending protocol bytes into its owner.
    for stream in _OWNER_INPUTS:
        stream.close()
    _OWNER_INPUTS.clear()
    _OWNER_INPUTS_LOCK.release()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(before=_OWNER_INPUTS_LOCK.acquire,
                        after_in_parent=_OWNER_INPUTS_LOCK.release,
                        after_in_child=_close_forked_inputs)


def kill_process_tree(pid: int) -> None:
    """Kill a process and its descendants: taskkill /T on Windows, the group on POSIX."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], executable=_taskkill(),
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)
    else:
        try:
            os.killpg(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


def _taskkill() -> str:
    """The taskkill in the Windows system directory, which CreateProcess searched
    for a bare `taskkill` whatever PATH held, else the one PATH's absolute
    entries hold (programs.require). Never a copy in the working directory: a
    system directory Windows does not report joins to a relative name, which
    is refused."""
    path = os.path.join(_system_directory(), "taskkill.exe")
    if os.path.isabs(path) and os.path.isfile(path):
        return path
    return require("taskkill")


def _system_directory() -> str:
    """GetSystemDirectoryW's answer, or "" when it gives none."""
    import ctypes

    folder = ctypes.create_unicode_buffer(32768)
    ctypes.windll.kernel32.GetSystemDirectoryW(folder, len(folder))
    return folder.value


def command_registration(popen_kwargs):
    """A command's registration and the Popen kwargs that start it.

    POSIX names the command's family before spawn, so nested guardians can hold
    leases in it; registration creates it. Windows Jobs need no family.
    """
    if os.name == "nt":
        return None, popen_kwargs
    from ._process_family import command_environment
    family, environment = command_environment(popen_kwargs.get("env"))
    return family, {**popen_kwargs, "env": environment}


class CommandCancelled(Exception):
    """The command owner stopped this request and refuses further starts."""


class ProcessOwner:
    """Registers command trees and stops them; `cancel` stops all and refuses more.

    A subclass says where the trees live: `_send` delivers one request.
    `process` is the guardian, or None when the trees live in this process.
    """

    held = True
    process = None

    def __init__(self):
        self._requests = threading.Lock()
        self.cancelled = False

    def prepare(self, popen_kwargs):
        """The opaque registration for a command, and the kwargs that start it."""
        return command_registration(popen_kwargs)

    def register_then(self, pid, release, registration=None):
        """Register a gated process, then release it before cancellation can enter."""
        with self._requests:
            self.check_cancelled()
            self._send({"op": "add", "pid": pid, "family": registration})
            release()

    def stop(self, pid):
        """Stop the tree registered for pid, wait for it, and forget it."""
        with self._requests:
            self._send({"op": "remove", "pid": pid})

    def check_cancelled(self):
        if self.cancelled:
            raise CommandCancelled("command owner was cancelled")

    def cancel(self):
        """Stop registered trees and refuse starts, keeping resource leases held."""
        with self._requests:
            if not self.cancelled:
                self.cancelled = True
                self._send({"op": "cancel"})

    def check(self):
        """Raise when ownership ended before the caller could publish."""


class _LocalOwner(ProcessOwner):
    """Without leases, caller-owned Jobs already survive caller failure safely.

    The kernel owns live Jobs through this process's handles, so `check` has
    nothing to confirm.
    """

    def __init__(self):
        super().__init__()
        self.children = {}

    def _send(self, request):
        _operation(self.children, request)


class _GuardianOwner(ProcessOwner):
    """The client of a guardian process that holds the locks and the trees."""

    def __init__(self, process, log=None):
        super().__init__()
        self.process = process
        self.log = log

    def first_reply(self) -> dict:
        """The guardian's first reply, sent once it holds its locks, waited for
        OWNER_START_SECONDS. A guardian that misses it, or a caller that raises
        while it waits, has its tree killed: the release that follows waits for
        the guardian to exit, and one that never answered never would."""
        try:
            line = _line_within(self.process.stdout, OWNER_START_SECONDS)
        except BaseException as error:
            kill_process_tree(self.process.pid)
            if isinstance(error, TimeoutError):
                raise ToolError(f"measurement owner did not answer within {OWNER_START_SECONDS} s "
                                f"of its start{self._said()}") from None
            raise
        return self._parsed(line)

    def receive(self) -> dict:
        return self._parsed(self.process.stdout.readline())

    def _parsed(self, line: str) -> dict:
        if not line:
            raise self._stopped("before confirming ownership")
        result = json.loads(line)
        if not result.get("ok"):
            message = result.get("error", "measurement owner refused the operation")
            if result.get("kind") == "lock_open":
                raise LockOpenError(message)
            raise ToolError(message)
        return result

    def _send(self, request):
        try:
            self.process.stdin.write(json.dumps(request) + "\n")
            self.process.stdin.flush()
            self.receive()
        except OSError as error:
            raise self._stopped("during command registration") from error

    def check(self) -> None:
        if self.process.poll() is not None:
            raise self._stopped("before publication")

    def _stopped(self, when: str) -> ToolError:
        """The exit-5 line for every way the guardian can vanish."""
        return ToolError(f"measurement owner stopped {when}{self._said()}")

    def _said(self) -> str:
        """The clause that ends each exit-5 line: the log the guardian's stderr
        went to and whether it wrote there."""
        return "" if self.log is None else self.log.said()


class _OwnerLog:
    """Where a guardian's stderr goes: appended to `_log_path`, and nowhere
    when that file cannot be opened, since an owner that cannot log still
    guards. Opened in append mode because owners of other commands on the
    same checkout write to it too."""

    def __init__(self, paths):
        try:
            self.path = _log_path(paths)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.stream = open(self.path, "ab")
        except (OSError, RuntimeError):
            self.stream = None
        self.start = self.stream.tell() if self.stream else 0

    def target(self):
        """What Popen takes as the guardian's stderr."""
        return self.stream or subprocess.DEVNULL

    def close(self) -> None:
        """The guardian holds its own descriptor once it has started."""
        if self.stream:
            self.stream.close()

    def said(self) -> str:
        """The clause that ends the exit-5 line. A killed guardian writes
        nothing, and an older owner's traceback above this one's start is not
        its cause."""
        if self.stream is None:
            return ""
        if _size(self.path) > self.start:
            return f"; its error is at the end of {self.path}"
        return f"; it wrote nothing to {self.path}"


def _log_path(paths) -> Path:
    """`owner.log` in the `.crapkit` directory nearest one of the owner's
    locks, which is the checkout it guards. An owner holding no lock there (a
    scoped test run, the MCP server, a probe) logs beside the measurement
    locks in the per-user cache."""
    states = (parent for path in paths for parent in Path(path).parents if parent.name == ".crapkit")
    state = next(states, None)
    return (state or Path.home() / ".cache" / "crapkit") / "owner.log"


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


@contextmanager
def _local_owner():
    owner = _LocalOwner()
    try:
        yield owner
    finally:
        owner.cancel()


@contextmanager
def own_processes(paths, *, optional: bool = False, label: str = "measurement",
                  remove_on_release=()):
    """Keep leases until tree cleanup; lease-free Windows Jobs need no guardian.
    The files of the leases also named in `remove_on_release` go on release."""
    paths = tuple(paths)
    context = (_local_owner() if os.name == "nt" and not paths else
               _external_owner(paths, optional=optional, label=label,
                               remove_on_release=remove_on_release))
    with context as owner:
        yield owner


def helper_flags() -> tuple[str, ...]:
    """The interpreter options a helper crapkit starts takes, so it hands the OS
    the bytes this process would for the same text.

    A helper gets its command and its lease paths as text and spells them for
    the OS itself. Under a Latin-1 locale crapkit runs in UTF-8 mode (the
    restart cli.main makes), and a helper started without the flag spelled
    `café` as b"caf\\xe9": the command's argument named no file, and the owner
    locked a file beside the one this process meant. A lane's own command is
    not a helper and keeps the locale it was given."""
    return ("-X", "utf8") if sys.flags.utf8_mode else ()


def _line_within(stream, seconds: float) -> str:
    """One line of `stream`, as soon as it arrives, or TimeoutError after
    `seconds`. A daemon thread reads it, so this thread stays in Python and an
    exception raised in it (Ctrl-C, a caller's bound) lands within
    _POLL_SECONDS, where a thread blocked in readline runs no instruction."""
    lines = queue.SimpleQueue()
    threading.Thread(target=_put_line, args=(stream, lines), name="measurement owner reply",
                     daemon=True).start()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        with suppress(queue.Empty):
            return lines.get(timeout=_POLL_SECONDS)
    raise TimeoutError


def _put_line(stream, lines) -> None:
    lines.put(stream.readline())


def _guardian_command(options: dict, package_root: str) -> list[str]:
    """The guardian's argv: this module run as a script from `package_root`.
    -P: `-c` puts the working directory first on sys.path, where a repo's
    runpy.py or json.py ran inside the guardian."""
    bootstrap = ("import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); "
                 "runpy.run_module('crapkit._process_owner', run_name='__main__')")
    return [sys.executable, "-P", *helper_flags(), "-c", bootstrap, package_root, json.dumps(options)]


@contextmanager
def _external_owner(paths, *, optional: bool, label: str, remove_on_release):
    """Own measurement outputs across caller crashes and command cleanup."""
    options = {"paths": list(map(str, paths)), "optional": optional, "label": label,
               "remove_on_release": list(map(str, remove_on_release))}
    package_root = str(Path(__file__).resolve().parent.parent)
    log = _OwnerLog(paths)
    with _OWNER_INPUTS_LOCK:
        try:
            process = subprocess.Popen(_guardian_command(options, package_root),
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=log.target(), text=True, encoding="utf-8", **_OWN_GROUP)
        finally:
            log.close()
        raw_input = process.stdin.buffer.raw
        _OWNER_INPUTS.add(raw_input)
    owner = _GuardianOwner(process, log)
    try:
        owner.held = owner.first_reply()["held"]
        yield owner
        owner.check()
    finally:
        with _OWNER_INPUTS_LOCK:
            _OWNER_INPUTS.discard(raw_input)
            close_input(process)
        process.wait()
        process.stdout.close()


def close_input(process) -> None:
    """Close a child's input pipe when it has one. A child that already exited
    took its end of the pipe with it, and that close error is not ours."""
    if process.stdin is not None:
        with suppress(OSError):
            process.stdin.close()


def _reply(value: dict) -> None:
    print(json.dumps(value), flush=True)


class _ProcessGroup:
    def __init__(self, pid: int, family=None):
        self.pid = pid
        self.family = None if family is None else _family(family)

    def stop(self) -> None:
        completion = nullcontext() if self.family is None else self.family.stopping()
        with completion:
            self._stop_group()

    def _stop_group(self):
        kill_process_tree(self.pid)
        while _group_exists(self.pid) and _group_active(self.pid):
            time.sleep(.01)


def _family(path):
    from ._process_family import Family
    return Family(path)


def _group_exists(pid: int) -> bool:
    """Whether the kernel still knows the group. Only ESRCH says it is gone:
    Darwin answers EPERM when the only member left is the unreaped leader, and
    a group whose members the caller may not signal answers EPERM everywhere,
    so _group_active decides both."""
    try:
        os.killpg(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


def _proc_group_member(path: Path, pid: str) -> bool:
    """Read as bytes: the name in parentheses is whatever the process set,
    cut at 15 bytes, and only the ASCII fields after it are read."""
    try:
        fields = path.read_bytes().rsplit(b")", 1)[1].split()
    except (OSError, IndexError):
        return False
    return fields[2] == pid.encode() and fields[0] not in (b"Z", b"X")


def _proc_stat_records() -> list[Path]:
    """Each /proc/<pid>/stat, named from one listing of /proc and never
    statted: Python 3.11's glob stats each record it names, and a process that
    exits in between answers ESRCH, which pathlib raised, so a lane stopped
    while any process on the host exited failed with `[Errno 3] No such
    process`. `_proc_group_member` reads a record that is gone as no member."""
    return [_PROC / name / "stat" for name in os.listdir(_PROC) if name.isdigit()]


def _group_active(pid: int) -> bool:
    """Wait for descriptor closure; zombies cannot keep writing or own locks.
    ps is spelled where macOS and the BSDs ship it, since the caller's PATH
    may hold no ps."""
    if sys.platform.startswith("linux"):
        return any(_proc_group_member(path, str(pid)) for path in _proc_stat_records())
    return _ps_group_active(pid)


def _ps_group_active(pid: int) -> bool:
    """`_group_active` where no /proc holds the table: one `ps` listing."""
    result = subprocess.run(["/bin/ps", "-A", "-o", "pgid=", "-o", "stat="],
                            capture_output=True, text=True, check=True)
    return any(group == str(pid) and not state.startswith("Z")
               for group, state in (line.split() for line in result.stdout.splitlines()))


def _command_tree(pid, family):
    if os.name == "nt":
        from ._windows_job import Job
        return Job(pid)
    return _ProcessGroup(pid, family)


def _stop_children(children: dict) -> None:
    for child in children.values():
        child.stop()
    children.clear()


def _operation(children, request):
    operation = request["op"]
    if operation == "add":
        children[request["pid"]] = _command_tree(request["pid"], request["family"])
    elif operation == "cancel":
        _stop_children(children)
    else:
        _stop_child(children.pop(request["pid"], None))


def _stop_child(child):
    if child is not None:
        child.stop()


def _serve() -> None:
    children = {}
    try:
        for line in sys.stdin:
            _operation(children, json.loads(line))
            _reply({"ok": True})
    finally:
        _stop_children(children)


@contextmanager
def _resources(paths, label, optional, remove_on_release):
    removable = set(remove_on_release)
    with ExitStack() as stack:
        held = True
        try:
            for path in paths:
                stack.enter_context(exclusive_lock(Path(path), label=label,
                                                   remove_on_release=path in removable))
        except LockOpenError:
            raise
        except ToolError:
            if not optional:
                raise
            stack.close()
            held = False
        yield held


def main(options: dict) -> None:
    from ._process_family import ancestor_leases
    try:
        with ancestor_leases(), _resources(**options) as held:
            _reply({"ok": True, "held": held})
            _serve()
    except LockOpenError as error:
        _reply({"error": str(error), "kind": "lock_open"})
    except (OSError, ToolError) as error:
        _reply({"error": str(error)})


def _utf8_channel() -> None:
    """The channel is UTF-8 JSON lines whatever the environment says. This
    child inherits the caller's environment, and PYTHONIOENCODING=utf-8-sig
    opened its first reply with a byte-order mark while utf-16 and utf-32 wrote
    bytes the caller's UTF-8 reader could not parse, so `coverage` exited 1
    before a lane ran. Nothing has been read or written yet, so both streams
    can still change codec."""
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")


def _logged_main(argv: list[str]) -> None:
    """Run the guardian. An error it did not expect goes to its stderr, which
    the caller points at owner.log, under a dated line naming this process:
    owners of several commands append to one log."""
    try:
        main(json.loads(argv[1]))
    except Exception:
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        print(f"{stamp} measurement owner {os.getpid()} stopped:", file=sys.stderr, flush=True)
        raise


if __name__ == "__main__":
    _utf8_channel()
    _logged_main(sys.argv)
