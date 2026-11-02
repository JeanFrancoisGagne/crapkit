"""Shell commands whose completion includes cleanup of their descendants.

An owner registers each command before it runs any code. Windows starts the
command suspended and resumes it once its Job holds it; POSIX holds a launcher
at a start gate that execs the command after registration. Windows Jobs and
POSIX process groups retain ownership after the shell exits.
Completion, timeout and caller death stop the owned group before its resources
are released. POSIX commands must keep their inherited group; an explicit
setsid daemon is outside that ownership. Untimed commands have no deadline.
"""
from __future__ import annotations

import os
from contextlib import ExitStack, contextmanager, nullcontext, suppress
import json
import math
import re
import shlex
import subprocess
import sys
import tempfile
import time
from collections.abc import Mapping
from typing import IO, NamedTuple

from ._process_owner import CommandCancelled, close_input, helper_flags, kill_process_tree, own_processes
from .errors import ToolError
from .repotext import lenient

__all__ = ["Batch", "CommandCancelled", "NoProgress", "own_processes", "prepare_batches",
           "prepare_template", "run_bounded", "run_owned"]

# How often the progress watch looks at the stream. Small enough that the kill
# lands close to the deadline, large enough that watching a two-hour suite costs
# nothing measurable.
_TICK = 0.5

# Two of the watch's clock reads, one tick apart, that differ by more than this
# mean the machine slept between them. Windows' clock keeps counting through a
# sleep, and without this the first tick after a resume killed the lane for
# silence it never produced.
SUSPEND_GAP_SECONDS = 30


def prepare_template(template: str, values: dict[str, list[str]]) -> tuple[str, dict[str, str]]:
    """Render whole-argument placeholders and return required environment values.

    Windows percent substitutions carry caret-escaped CRT arguments without
    changing the command's expansion mode. Multiline arguments need delayed
    expansion, with static bangs protected from that extra pass. Quoting a
    placeholder in the template is optional; quoting belongs to this function.
    """
    values = {name: arguments for name, arguments in values.items() if '{' + name + '}' in template}
    delayed = _multiline_mode(template, values)
    environment, replacements = {}, {}
    for index, (name, arguments) in enumerate(values.items()):
        variable = f"CRAPKIT_LITERAL_{index}"
        replacements[name] = _literal_arguments(arguments, variable, environment, delayed)
    if delayed:
        environment[_BANG] = "!"
        template = template.replace("!", f"!{_BANG}!")
    template = _replace_placeholders(template, replacements)
    if delayed:
        template = f'cmd /D /V:ON /S /C "{template}"'
    return template, environment


# Only the delayed-expansion render defines this variable: a static `!` reads as it.
_BANG = "CRAPKIT_LITERAL_BANG"


def _has_newlines(values: dict[str, list[str]]) -> bool:
    return any("\n" in argument or "\r" in argument
               for arguments in values.values() for argument in arguments)


def _multiline_mode(template: str, values: dict[str, list[str]]) -> bool:
    if os.name != "nt" or not _has_newlines(values):
        return False
    if re.search(r"%[^%\r\n]+%", template):
        from .errors import ToolError
        raise ToolError("Windows templates cannot combine multiline arguments with percent "
                        "environment expansion; use a literal command path for this template")
    return True


def _literal_arguments(arguments: list[str], variable: str, environment: dict, delayed: bool) -> str:
    if not arguments:
        return ""
    if os.name == "nt":
        return _windows_arguments(arguments, variable, environment, delayed)
    return " ".join(shlex.quote(arg) for arg in arguments)


def _windows_arguments(arguments: list[str], variable: str, environment: dict, delayed: bool) -> str:
    raw = subprocess.list2cmdline(arguments)
    environment[variable] = raw if delayed else "".join("^" + char for char in raw)
    marker = "!" if delayed else "%"
    return f"{marker}{variable}{marker}"


def _replace_placeholders(template: str, replacements: dict[str, str]) -> str:
    if not replacements:
        return template
    names = "|".join(re.escape(name) for name in replacements)
    pattern = re.compile(r"(?P<quote>['\"]?)\{(?P<name>" + names + r")\}(?P=quote)")
    return pattern.sub(lambda match: replacements[match["name"]], template)


# cmd.exe holds a line to 8,191 characters once each %VAR% is expanded, carets
# included. Past it, cmd drops the variable's text and runs the command without
# it, exit 0: the list vanishes and nothing says so.
CMD_LINE = 8191


class Batch(NamedTuple):
    """One run of a batched template: the values it carries and its render."""
    values: list[str]
    command: str
    environment: dict[str, str]


def prepare_batches(template: str, name: str, values: list[str], *, cwd: str | os.PathLike[str],
                    env: Mapping[str, str], render=None) -> list[Batch]:
    """Render `values` into `template` once per batch cmd.exe can hold.

    Off Windows every value goes in one batch, rendered as prepare_template
    renders it. On Windows each batch's line stays under CMD_LINE once cmd.exe,
    started in `cwd` with `env` plus the render's additions, expands it.
    `render(template, values)` returns the command and its additions, by default
    `{name}` alone through prepare_template. A value too long to run even alone
    raises ToolError naming `{name}` and its length.
    """
    render = render or (lambda text, chunk: prepare_template(text, {name: chunk}))
    whole, names = render(template, values), _cmd_names(cwd, env)
    if os.name != "nt" or _fits(whole, names):
        return [Batch(values, *whole)]
    batches, start = [], 0
    while start < len(values):
        batches.append(_first_batch(values[start:], lambda chunk: render(template, chunk), name, names))
        start += len(batches[-1].values)
    return batches


def _first_batch(values: list[str], render, name: str, names: dict[str, str]) -> Batch:
    """The longest run of leading values whose render cmd.exe holds."""
    def fits(stop: int) -> bool:
        return _fits(render(values[:stop]), names)

    if not fits(1):
        raise ToolError(f"one {{{name}}} value is {len(values[0]):,} characters, and with it alone "
                        f"the command expands past cmd.exe's {CMD_LINE:,}-character line, so "
                        f"Windows cannot run it: {values[0][:80]}")
    stop = _longest(fits, len(values))
    return Batch(values[:stop], *render(values[:stop]))


def _longest(fits, limit: int) -> int:
    """The largest stop in 1..limit that fits, given that 1 fits and that a
    longer run never fits where a shorter one does not. Galloping keeps each
    probe within twice the batch, so a long list costs no whole-list render."""
    good, step = 1, 1
    while good + step <= limit and fits(good + step):
        good, step = good + step, step * 2
    bad = min(good + step, limit + 1)
    while bad - good > 1:
        middle = (good + bad) // 2
        good, bad = (middle, bad) if fits(middle) else (good, middle)
    return good


def _cmd_names(cwd: str | os.PathLike[str], env: Mapping[str, str]) -> dict[str, str]:
    """The variables cmd.exe expands, keyed in upper case since it matches names
    in any case. %CD% is `cwd` unless `env` defines CD. Other dynamic names
    (%DATE%, %TIME%, %RANDOM%) count at their written length."""
    return {"CD": str(cwd), **{key.upper(): value for key, value in env.items()}}


def _fits(rendered: tuple[str, dict[str, str]], names: dict[str, str]) -> bool:
    """Whether the line stays under CMD_LINE once cmd.exe expands each variable
    in it, the render's additions over `names`: %NAME%, or !NAME! when the
    render turned delayed expansion on."""
    command, additions = rendered
    names = {**names, **{key.upper(): value for key, value in additions.items()}}
    return len(_expand(command, names, "!" if _BANG in additions else "%")) < CMD_LINE


def _expand(command: str, names: dict[str, str], marker: str) -> str:
    """`command` once each name between two markers that `names` defines becomes
    its value. As cmd.exe reads a command line, an undefined name stays as
    written and the scan resumes at its closing marker."""
    parts, start = [], 0
    while (opening := command.find(marker, start)) >= 0 and (closing := command.find(marker, opening + 1)) >= 0:
        value = names.get(command[opening + 1:closing].upper())
        if value is None:
            parts.append(command[start:closing])
            start = closing
        else:
            parts.append(command[start:opening] + value)
            start = closing + 1
    return "".join(parts) + command[start:]


class NoProgress(Exception):
    """The command was alive and silent for `seconds`, and its tree was killed.

    Only a caller that passed `no_progress` can see this. A total deadline still
    returns None, because the two say different things: one command ran too
    long, the other stopped doing anything at all.
    """

    def __init__(self, seconds: float) -> None:
        super().__init__(f"no output for {seconds:g}s")
        self.seconds = seconds


def _kill_tree(proc: subprocess.Popen) -> None:
    """The shell and everything under it, then reap the shell."""
    kill_process_tree(proc.pid)
    proc.wait()


# How long a launcher whose input pipe is already dead gets to settle its exit
# code before the message has to say it is still running.
_LAUNCHER_SETTLE = 2.0

# The code a Windows process exits with when a DLL's initialisation fails,
# 0xC0000142. Seen at spawn on a loaded machine, before the process ran any
# code of its own.
_DLL_INIT_FAILED = 3221225794

# CREATE_NEW_PROCESS_GROUP | CREATE_SUSPENDED, spelled out so the Windows start
# can be driven on any platform.
_SUSPENDED_GROUP = 0x200 | 0x4


class _StartFailed(ToolError, OSError):
    """A start failed, so the exit code is no answer to read: a launcher died
    at its start gate, an owner refused the registration, or the command exited
    0xC0000142 because a process in it failed to start. A ToolError to the lane
    layer, which fails and retries that one lane. Still an OSError to the doctor
    and init probes, which read an OSError from run_bounded as a question that
    could not be put and answer with a finding."""


class CwdMissing(_StartFailed):
    """The start failed because the directory it was asked to start in is not
    one. A caller that knows where that directory came from adds the fix."""


def _run(command, streams, owner, kwargs, watch):
    """Start one owned command, wait for it and its cleanup, and return its code.

    `streams` are the command's stdout and stderr. `watch` is the deadline, the
    progress stream and the no-progress limit. None means the deadline passed.
    """
    with ExitStack() as stack:
        process = _entered(stack, _START(command, *streams, owner, kwargs), kwargs.get("cwd"))
        code = _complete_command(process, *watch, owner)
    _refuse_failed_start(code)
    return code


def _entered(stack: ExitStack, start, cwd):
    """The started process, or a start failure naming a cwd that is not a
    directory. Popen raised FileNotFoundError on POSIX and NotADirectoryError
    on Windows, which the lane layer does not read as a lane's failure, so a
    lane whose cwd named nothing ended `crapkit coverage` in a traceback, exit
    1. The cwd is read only once Popen has failed, so a start that works costs
    no extra stat."""
    try:
        return stack.enter_context(start)
    except (FileNotFoundError, NotADirectoryError) as error:
        _refuse_missing_cwd(cwd, error)
        raise


def _refuse_missing_cwd(cwd, error: OSError) -> None:
    if cwd is not None and not os.path.isdir(cwd):
        raise CwdMissing(f"cwd {cwd} is not a directory, so the command never ran") from error


@contextmanager
def _suspended(command, stdout, stderr, owner, kwargs):
    """Windows: the command starts suspended and runs no code, so it creates no
    child, until its owner holds it in a Job and resumes it.

    One window stays open. A caller killed after Popen and before its owner
    holds the command leaves the command suspended for good, holding every
    handle it inherited, where the launcher this replaced exited on stdin EOF.
    The local owner holds it once the Job assignment returns; a guardian holds
    it once the add request is written, and stops it on EOF even if the caller
    dies before the reply. The window includes any wait for the owner's request
    lock, which another thread can hold through a whole Job stop. Creating the
    process inside its Job, with PROC_THREAD_ATTRIBUTE_JOB_LIST through a raw
    CreateProcess, is the known way to close it.
    """
    registration, kwargs = owner.prepare(kwargs)
    process = subprocess.Popen(command, shell=isinstance(command, str), stdin=subprocess.DEVNULL,
                               stdout=stdout, stderr=stderr, creationflags=_SUSPENDED_GROUP,
                               **kwargs)
    _hand_over(process, owner, registration, (_resume, _unowned, _terminate))
    yield process


def _terminate(process):
    """TerminateProcess through the handle Popen holds, with no taskkill to spawn
    on a box that is already failing process starts. A command that never
    resumed has no children; one that did was registered, and the owner's stop
    ended its Job first."""
    process.kill()


def _resume(process):
    import ctypes
    _check_resumed(ctypes.WinDLL("ntdll").NtResumeProcess(ctypes.c_void_p(int(process._handle))))


def _check_resumed(status):
    if status:
        raise OSError(f"NtResumeProcess refused the command: status 0x{status & 0xFFFFFFFF:08X}")


def _unowned(process, error: OSError):
    return _StartFailed(f"command could not start under its owner ({error}), so it never ran")


def _refuse_failed_start(code):
    """A process whose DLL initialisation failed exits 0xC0000142 before its own
    code runs. A shell exits with its last process's code, so work before that
    process may have run. The lane layer retries the command instead of reading
    a result."""
    if code == _DLL_INIT_FAILED:
        raise _StartFailed(f"command exited with code {code} (0xC0000142, "
                           "STATUS_DLL_INIT_FAILED): a process in it failed to start, "
                           "so the code is not the command's answer")


@contextmanager
def _launched(command, stdout, stderr, owner, kwargs):
    """POSIX: a launcher waits at its start gate until the owner registers it,
    then execs the command. A private file carries an exec OSError back here,
    so no exit code needs a sentinel and no unread pipe can block completion."""
    with tempfile.TemporaryFile() as errors:
        launcher_stderr, descriptor, merge, passed = _launch_options(errors, stderr)
        registration, kwargs = owner.prepare({**kwargs, **passed})
        # The base interpreter with startup hooks off starts nothing before its gate,
        # and execs the command's text in the bytes this process would (helper_flags).
        process = subprocess.Popen([getattr(sys, "_base_executable", sys.executable), *helper_flags(), "-I",
                                    "-S", "-c", _OWNED_LAUNCH, json.dumps([command, descriptor, merge])],
                                   stdin=subprocess.PIPE, stdout=stdout, stderr=launcher_stderr,
                                   start_new_session=True, **kwargs)
        _hand_over(process, owner, registration, (_release_launcher, _dead_launcher, _kill_group))
        yield process
        _raise_launch_error(errors)


def _kill_group(process):
    """A launcher's whole process group: it may have exec'd the command already."""
    kill_process_tree(process.pid)


def _launch_options(errors, stderr):
    """The launcher's stderr, the payload's error descriptor and merge flag, and
    the descriptor to pass. A merged command's launcher reports through its own
    stderr, the error file, and joins the command's stderr to stdout itself."""
    if stderr == subprocess.STDOUT:
        return errors, None, True, {}
    return stderr, errors.fileno(), False, {"pass_fds": (errors.fileno(),)}


_START = _suspended if os.name == "nt" else _launched


def _hand_over(process, owner, registration, start):
    """Register the gated process, then let it run; a failed hand-over kills it.

    `start` is how this start gate releases the process, the error a refused
    registration raises, and how the process dies when the hand-over fails.
    """
    release, refusal, kill = start
    try:
        _register(process, owner, registration, release, refusal)
    except BaseException:
        _abandon(process, owner, kill)
        raise


def _abandon(process, owner, kill):
    """Forget any registration the owner took, then kill and reap the process.
    The add may have succeeded before the release failed; an owner that cannot
    answer any more must not hide the start failure."""
    with suppress(ToolError, OSError):
        owner.stop(process.pid)
    kill(process)
    process.wait()
    close_input(process)


def _register(process, owner, registration, release, refusal):
    try:
        owner.register_then(process.pid, lambda: release(process), registration)
    except OSError as error:
        raise refusal(process, error) from error


def _release_launcher(process):
    process.stdin.write(b"go\n")
    process.stdin.flush()


def _dead_launcher(process, error: OSError):
    """The launcher exited before its start gate: the start line hit EPIPE, or
    registration failed at the OS level. Either is one lane's failure, which
    the lane layer retries, not a crash of the whole run.
    """
    try:
        code = process.wait(timeout=_LAUNCHER_SETTLE)
    except subprocess.TimeoutExpired:
        code = None
    return _StartFailed(f"command launcher {_launcher_fate(code, error)}, so the command never ran")


def _launcher_fate(code, error: OSError) -> str:
    if code is None:
        return (f"was still running {_LAUNCHER_SETTLE:g}s after its start gate failed "
                f"({error})")
    return f"exited with code {code} before its start gate"


_OWNED_LAUNCH = """import json, os, sys
if sys.stdin.buffer.readline() != b'go\\n':
    raise SystemExit(1)
command, error_descriptor, merge = json.loads(sys.argv[1])
if isinstance(command, str):
    command = ['/bin/sh', '-c', command]
if error_descriptor is None:
    error_fd = os.dup(2)
else:
    error_fd = error_descriptor
os.set_inheritable(error_fd, False)
with os.fdopen(error_fd, 'w', encoding='utf-8') as errors:
    if merge:
        os.dup2(1, 2)
    try:
        with open(os.devnull, 'rb') as source:
            os.dup2(source.fileno(), 0)
        os.execvp(command[0], command)
    except OSError as error:
        # os.execv's error names no file; subprocess names the command it could not start.
        json.dump([error.errno, error.strerror, error.filename or command[0], None, error.filename2], errors)
raise SystemExit(1)
"""


def _stream_size(stream: IO | None) -> int:
    """Read the rotating log's monotonic byte count or an ordinary file's size."""
    if hasattr(stream, "progress_bytes"):
        return stream.progress_bytes
    try:
        return os.fstat(stream.fileno()).st_size
    except (AttributeError, OSError, ValueError):
        return -1


def _progress(stream: IO | None, size: int, since: float) -> tuple[int, float]:
    """The stream's size and the moment it last changed."""
    grown = _stream_size(stream)
    return (grown, time.monotonic()) if grown != size else (size, since)


def _skip_sleep(stream: IO, gap: float, now: float, since: float,
                limit: float) -> tuple[float, float]:
    """The silence start and the deadline with a sleep between two reads taken out.

    A gap over SUSPEND_GAP_SECONDS is time the command never had: silence starts
    again at `now`, the deadline moves out by the gap, and the stream gets one
    line that says so. Any shorter gap leaves both as they were.
    """
    if gap <= SUSPEND_GAP_SECONDS:
        return since, limit
    stream.write(f"\n[crapkit] the clock jumped {gap:.0f}s between two checks "
                 f"(the machine slept?); silence and deadline timers moved by {gap:.0f}s\n")
    stream.flush()
    return now, limit + gap


def _wait_watching(proc: subprocess.Popen, timeout: float | None, no_progress: float,
                   stream: IO) -> int | None:
    """Wait in ticks so a command that stops writing can be caught between them.

    A suite that hangs at 0% CPU never trips a total deadline the user did not
    set, and `timeout_seconds` defaults to none at all, so the run sat on it
    forever with nothing watching the log. The log IS the signal: it grows while
    the runner reports and stops when the runner does. The watch reads the clock
    once per tick, and `_skip_sleep` takes a sleep between two of those reads out
    of both bounds.
    """
    now = time.monotonic()
    limit = math.inf if timeout is None else now + timeout
    size, since = _stream_size(stream), now
    while True:
        try:
            return _wait_command(proc, _TICK)
        except subprocess.TimeoutExpired:
            size, since = _progress(stream, size, since)
        before, now = now, time.monotonic()
        since, limit = _skip_sleep(stream, now - before, now, since, limit)
        if now - since >= no_progress:
            raise NoProgress(no_progress)
        if now >= limit:
            return None


def run_bounded(command: str, timeout: float | None, *, stream: IO | None = None,
                no_progress: float | None = None, owner=None, **popen_kwargs) -> int | None:
    """The exit code, or None when the deadline expired and the tree was killed.
    A timeout of None is no deadline at all: the caller waits for the command.

    `no_progress` adds a second deadline on top of the first: the tree is killed
    and NoProgress raised when `stream` has not grown for that many seconds. It
    needs a stream whose size can be read, so it is ignored for DEVNULL and for
    a handle `os.fstat` refuses: there is nothing to measure in either, and an
    unchanging -1 would read as a stall on every command. Under that watch, a
    sleep of the machine counts against neither deadline and writes one text
    line into `stream`.

    Output goes to DEVNULL by default, never a pipe: nobody here reads it, and a
    pipe outlives the timeout - the drain has no deadline of its own, so the
    call would return when the grandchild holding the handles exits.

    `stream` takes stdout and stderr both. Use a real file or command_log's
    continuously drained pipe, whose progress counter survives rotation.
    Owned descendants stop before return, allowing the log reader to finish.
    An ordinary pipe without a reader can block the command and is unsupported.

    `owner` registers the command before launch. Its separate process keeps
    measurement locks until registered command trees stop after a caller crash.
    Without an owner, this call creates one for the command's lifetime. A root
    exit stops remaining descendants before returning, even without a deadline.

    On Windows an exit of 0xC0000142 raises the start failure, a ToolError that
    is also an OSError, after cleanup. Every other exit code, NTSTATUS codes
    included, comes back unchanged.
    """
    ownership = own_processes(()) if owner is None else nullcontext(owner)
    out = subprocess.DEVNULL if stream is None else stream
    with ownership as held:
        return _run(command, (out, subprocess.STDOUT), held, popen_kwargs,
                    (timeout, stream, no_progress))


def run_owned(command: str | list[str], timeout: float | None = None, *, owner=None,
              capture_output: bool = False, cwd=None, env=None) -> subprocess.CompletedProcess:
    """Run literal argv or a shell string until the command and descendants stop.

    Input is DEVNULL. Output is inherited unless capture_output requests separate
    stdout/stderr strings, UTF-8 with each other byte read as U+FFFD. Background descendants stop with their command;
    callers wanting a persistent service must launch that service separately.
    TimeoutExpired and CommandCancelled are raised only after tree cleanup. So
    is the start failure, a ToolError that is also an OSError, which a Windows
    exit of 0xC0000142 raises; every other exit code, NTSTATUS codes included,
    comes back unchanged as the returncode.
    """
    ownership = own_processes(()) if owner is None else nullcontext(owner)
    with ownership as held, ExitStack() as stack:
        output = _capture_streams(stack, capture_output)
        code = _run(command, output, held, {"cwd": cwd, "env": env}, (timeout, None, None))
        if code is None:
            raise subprocess.TimeoutExpired(command, timeout)
        return subprocess.CompletedProcess(command, code, *map(_captured_text, output))


def _capture_streams(stack, capture):
    if not capture:
        return None, None
    return tuple(stack.enter_context(tempfile.TemporaryFile()) for _ in range(2))


def _captured_text(stream):
    """What an owned command printed. crapkit only shows or matches it, and git
    quotes a subject or a file name as stored: `HEAD is now at <sha> <subject>`
    from a worktree add, with a Latin-1 subject, ended `mutate` here."""
    if stream is None:
        return None
    stream.seek(0)
    return lenient(stream.read()).replace("\r\n", "\n")


def _raise_launch_error(errors):
    errors.seek(0)
    payload = errors.read()
    if not payload:
        return
    try:
        arguments = json.loads(payload)
    except (ValueError, UnicodeDecodeError) as error:
        raise ToolError("command launcher failed: " + lenient(payload)) from error
    raise OSError(*arguments)


def _complete_command(proc, timeout, stream, no_progress, owner):
    try:
        return _wait_bounded(proc, timeout, no_progress, stream)
    finally:
        close_input(proc)
        try:
            owner.stop(proc.pid)
        except BaseException:
            _kill_tree(proc)
            raise
        proc.wait()
        owner.check_cancelled()


def _wait_bounded(proc, timeout, no_progress, stream) -> int | None:
    if no_progress and stream is not None and _stream_size(stream) != -1:
        return _wait_watching(proc, timeout, no_progress, stream)
    try:
        return _wait_command(proc, timeout)
    except subprocess.TimeoutExpired:
        return None


def _exit_status(status) -> int:
    return status.si_status if status.si_code == os.CLD_EXITED else -status.si_status


def _wait_command(proc, timeout):
    """Leave a POSIX group leader unreaped until group cleanup confirms exit. A
    Python with no os.waitid (Windows, python.org's macOS builds before 3.13)
    reaps the leader here, and group cleanup finds its members by group id."""
    if not hasattr(os, "waitid"):
        return proc.wait(timeout=timeout)
    options = os.WEXITED | os.WNOWAIT
    if timeout is None:
        return _exit_status(os.waitid(os.P_PID, proc.pid, options))
    deadline = time.monotonic() + timeout
    while True:
        status = os.waitid(os.P_PID, proc.pid, options | os.WNOHANG)
        if status is not None:
            return _exit_status(status)
        if time.monotonic() >= deadline:
            raise subprocess.TimeoutExpired(proc.args, timeout)
        time.sleep(min(.01, max(0, deadline - time.monotonic())))
