"""The setup and upkeep commands: `init` (sniff the repo, write a starter
crapkit.toml and extend .gitignore), `doctor` (does crapkit.toml still describe
this repo: keys, scopes, lanes, tools, unmeasured directories, plus the --json
report and the --tune knob advice) and `watch` (poll tracked files and rescore
what moved)."""
from __future__ import annotations

import argparse
from contextvars import ContextVar
import os
import posixpath
import re
import sqlite3
import sys
from collections.abc import Callable
from functools import lru_cache, partial
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, NamedTuple

from .. import __version__, config
from .._package import upgraded_to
from ..config import load_config_text
from ..doctor import Finding
from ..errors import ConfigError, CrapkitError, GitError, ToolError
from ..gitio import _common_dir, _git, _git_dir, ls_files
from ..invocation import _self, quoted_path, shell_arg
from ..lane_command import (LaunchSpec, command_steps, expand_launchers, first_word, install_python,
                            is_python, launch_spec, lint, pytest_head, pytest_python, python_token,
                            refuse_lint, shell_segments)
from ..named import first_few
from ..programs import find, search_path
from ..repopath import typed_path
from ..rootfind import MAX_LEVELS, find_root
from ..store import SnapshotStore, StoreFault
from ..gitpaths import readable
from ..universe import overlapping_scope, path_matchers
from ..watch import Snapshot, poll, snapshot
from ._shared import (_command_root, _init_root, _load_repo_config, _print_json, _say_left_out,
                      _scan, repo_text)

if TYPE_CHECKING:
    from ..doctor import NodeInstall
    from ..scaffold import NpmPackage


def _is_file(path: Path) -> bool:
    """True when `path` is a regular file, False when missing or unreadable."""
    try:
        return path.is_file()
    except OSError:
        return False


def _is_dir(path: Path) -> bool:
    """True when `path` is a directory, False when missing or unreadable."""
    try:
        return path.is_dir()
    except OSError:
        return False


def _exists(path: Path) -> bool:
    """True when `path` exists, False when missing or unreadable."""
    try:
        return path.exists()
    except OSError:
        return False


def _present_lockfiles(root: Path) -> frozenset[str]:
    from ..scaffold import LOCKFILE_RUNNERS

    return frozenset(name for name, _ in LOCKFILE_RUNNERS if _is_file(root / name))


def _python_name() -> str:
    """The interpreter name a committed config can call. sys.executable is this
    machine's absolute path and would not survive the repo reaching anyone else.

    `py` comes last because it is the one name that does not travel: the Windows
    launcher exists nowhere else, so a committed `py -m pytest` fails every Unix
    collaborator's doctor. It is still better than the alternative it replaces.
    On Windows `python3` resolves only through the same WindowsApps alias that
    supplies `python`, so where the first name is missing the second is missing
    too, and writing it names an interpreter this very machine cannot run."""
    for name in ("python", "python3", "py"):
        if find(name):
            return name
    return "python3"


# Where a repo keeps the environment it means, and what a venv looks like from
# the outside: `pyvenv.cfg` is the file that makes a directory one, so a `venv/`
# package of somebody's sources is never mistaken for an interpreter.
_VENV_MARKER = "pyvenv.cfg"
_VENV_DIR_NAMES = (".venv", "venv")
_VENV_LAUNCHER = ("Scripts", "python.exe") if os.name == "nt" else ("bin", "python")


def _venv_dirs(root: Path, scopes: tuple[str, ...]) -> list[Path]:
    """The directories that may hold this repo's own environment: beside
    crapkit.toml first, then inside a scope, for a repo whose python sits one
    level down and keeps its venv down there with it."""
    return [root / name for name in _VENV_DIR_NAMES] + [root / s / ".venv" for s in scopes]


def _venv_launcher(venv: Path) -> Path | None:
    """The interpreter inside this venv, or None when the directory is not a
    venv or does not carry one."""
    if not _is_file(venv / _VENV_MARKER):
        return None
    launcher = venv.joinpath(*_VENV_LAUNCHER)
    return launcher if _is_file(launcher) else None


def _imports_pytest(launcher: Path) -> bool:
    """Does this environment carry the suite's own runner? An empty venv is not
    the environment the lane wants, and naming it would trade one broken lane
    for another. Asked through the same shell the lane runs under, with an
    absolute path, so the answer does not depend on where init was invoked.

    init already probes the interpreter it picks for pytest-cov, so asking the
    same interpreter one more question costs one more spawn and no new rule.
    """
    from ..procs import run_bounded

    probe = f'{_shell_quote(str(launcher))} -c "import pytest"'
    try:
        return run_bounded(probe, _PROBE_TIMEOUT_SECONDS) == 0
    except OSError:
        return False


def _committed_launcher(venv: Path, root: Path) -> str:
    r"""The launcher as a committed config spells it: the launcher token for
    this venv, repo-relative, so it travels the way an absolute path never
    could, to either OS.

    The OS's own spelling did not travel. Windows wrote `.venv\\Scripts\\python.exe`
    (cmd.exe reads an unquoted `/` as the end of the command name, and `\`
    opens an escape in a TOML basic string), which no Linux checkout has, and
    Linux wrote `.venv/bin/python`, which cmd.exe cannot start. The loader
    expands `{python:.venv}` into the launcher of the OS reading the file.
    """
    return python_token(venv.relative_to(root).as_posix())


def _repo_venv_python(root: Path, scopes: tuple[str, ...] = ()) -> str | None:
    """The repo's own virtualenv launcher, or None when it has none that can
    run the suite.

    A bare `python` is the shell's answer, not the repo's: a library whose
    `.venv` holds pytest, checked out on a machine whose PATH python holds
    none, got a lane naming that PATH python. init exited 0, doctor called the
    config clean, and the first `crapkit coverage` exited 5 on `No module named
    pytest` — with the right interpreter sitting in the tree the whole time.
    """
    for venv in _venv_dirs(root, scopes):
        launcher = _venv_launcher(venv)
        if launcher and _imports_pytest(launcher):
            return _committed_launcher(venv, root)
    return None


def _interpreter(root: Path, scopes: tuple[str, ...] = ()) -> str:
    """The python invocation a committed config can call.

    A lockfile at the root wins: `uv run python` and its siblings resolve to the
    environment the repo pins, while a bare `python` resolves to whichever venv
    the shell happens to have active — which in two worktrees of one branch is
    how a lane measures the OTHER checkout and scores this one untested.

    The manager only PREFIXES the name; which name it prefixes is still
    `_python_name`'s answer, so a Windows PATH carrying no `python` gets
    `uv run py` rather than a word the shell cannot start.

    With no lockfile, a virtualenv in the tree is the next best thing the repo
    says about its own environment, and the bare name is what is left when it
    says nothing at all.
    """
    from ..scaffold import lockfile_runner

    runner = lockfile_runner(_present_lockfiles(root))
    if runner:
        return f"{runner} {_python_name()}"
    return _repo_venv_python(root, scopes) or _bare_python()


def _bare_python() -> str:
    """The `{python}` token where the name it reads as on this OS resolves
    here, else `_python_name`'s answer.

    A bare name did not travel either: the `python` a Windows init wrote does
    not exist on an Ubuntu without python-is-python3, and the token reads as
    `python3` there. A machine where only another name resolves (`py` on
    Windows, `python` alone on POSIX) keeps that name, so the config still
    runs on the machine that wrote it."""
    token = python_token()
    return token if find(expand_launchers(token)) else _python_name()


def _present_markers(root: Path) -> frozenset[str]:
    """The repo-root files init detects a runner by: pytest's config files and
    every toolchain row's markers. Root only; a nested file is not read."""
    from ..scaffold import PYTEST_MARKERS
    from ..toolchain import MARKERS

    return frozenset(name for name in MARKERS.union(PYTEST_MARKERS) if _is_file(root / name))


def _marker_texts(root: Path) -> dict[str, str]:
    """The pytest config files this repo carries, by name. Presence of one picks
    the lane; `testpaths` inside it says whether one lane can measure them all."""
    from ..scaffold import PYTEST_MARKERS

    texts: dict[str, str] = {}
    for name in PYTEST_MARKERS:
        if not _is_file(root / name):
            continue
        try:
            texts[name] = config.pytest_config_text(name, (root / name).read_bytes())
        except OSError as exc:
            print(f"crapkit: init skipped {name}: {exc.strerror or exc}", file=sys.stderr)
    return texts



class PackageMap(NamedTuple):
    """Every tracked package.json doctor or init read, by the directory holding it
    ("" for the root), and the path of each one it could not read with the reason."""
    packages: dict
    unreadable: dict[str, str]


NO_PACKAGES = PackageMap({}, {})
_ACTIVE_PACKAGES: ContextVar[PackageMap] = ContextVar("_ACTIVE_PACKAGES", default=NO_PACKAGES)


def _package_json(root: Path, caller=None) -> dict:
    """Every tracked package.json, read once into scaffold.NpmPackage by
    `_read_package`, the one read, keyed by the directory holding it and "" for
    the root one. No other module parses the file.

    A monorepo names its test runner in the workspace that owns the tests. Read
    from the root alone, init bound the js lane to a root script that only
    chains the workspaces and produces no coverage of its own. A vendored
    node_modules is skipped: its packages describe somebody else's tests.

    `caller` is the reader that reads one file for its command, and says what a
    file it cannot read means there: init's by default, which stops on the root
    one and skips a nested one with a line; doctor's records it and goes on.
    """
    read = caller or _package_object
    found = {}
    for path in _package_files(root):
        package = read(root, path)
        if package is not None:
            found[path.rpartition("/")[0]] = package
    return found


def _package_files(root: Path) -> list[str]:
    return [path for path in ls_files(root) if _tracked_manifest(path) and _is_file(root / path)]


def _tracked_manifest(path: str) -> bool:
    """A tracked package.json outside node_modules. One under a directory whose
    name is not UTF-8 has no cwd a lane can spell; init named it left out."""
    return path.rpartition("/")[2] == "package.json" and "node_modules/" not in path and readable(path)


def _read_package(path: Path, what: str) -> NpmPackage:
    """The package.json at `path` as scaffold.NpmPackage, the only function that
    turns a path into a package. repotext's JSON kind reads the bytes: UTF-8, a
    byte-order mark read past as npm reads past it, one JSON object. A BOM used
    to cost the js lane in silence, one é ended init with a traceback after
    crapkit.toml was written, and a file that did not parse read as an empty
    one. Every refusal is a ConfigError naming `what`."""
    from .. import repotext
    from ..scaffold import npm_package

    try:
        return npm_package(repotext.repo_json(path, what))
    except OSError as exc:
        raise ConfigError(f"{what} cannot be read ({exc.strerror or exc})") from None


def _package_object(root: Path, rel: str) -> NpmPackage | None:
    """init's placement rule over `_read_package`. A root package.json init
    cannot read stops init before it writes anything: the lane comes from that
    file, and a lane read off a guess is worse than none. A nested one, a test
    fixture say, is skipped with one line naming it, and reads as None."""
    if "/" not in rel:
        try:
            return _read_package(root / rel, rel)
        except ConfigError as exc:
            raise ConfigError(f"init wrote no file: {exc}") from None
    try:
        return _read_package(root / rel, "it")
    except ConfigError as exc:
        print(f"crapkit: init skipped {rel}: {exc}", file=sys.stderr)
        return None

def _next_step(scopes: dict, lanes: tuple, markers: frozenset[str] = frozenset()) -> str:
    """What to run next, which is not the same sentence in all three cases.

    A repo whose every scope is cc-only was told to declare a lane per
    coverage command. It needs none: `init` just wrote `coverage_optional` for
    each scope, and `crapkit coverage` scores them from complexity alone. A
    commented lane init left for a detected toolchain is named, since
    uncommenting it is how such a scope becomes measured.
    """
    from ..scaffold import cc_only_scope, commented_lanes

    if lanes:
        return (f"detected {len(lanes)} lane(s) from this repo's own files: "
                f"{', '.join(lane.name for lane in lanes)} - next: run `{_self()} coverage`")
    if all(cc_only_scope(languages) for languages in scopes.values()):
        return ("every scope is cc-only (coverage_optional = true) and needs no lane"
                f"{_commented_note(commented_lanes(scopes, lanes, markers))} - next: run "
                f"`{_self()} coverage`")
    return ("next: declare a [[lane]] per coverage command (see the commented template), "
            f"then run `{_self()} coverage`")


def _commented_note(commented: tuple) -> str:
    """The clause naming the commented lanes init wrote, or "" for none."""
    if not commented:
        return ""
    names = ", ".join(f"{lane.stanza.name} ({lane.toolchain})" for lane in commented)
    return (f"; init left a commented lane for {names}: uncomment it to measure, see "
            "docs/upgrading.md#turning-a-cc-only-scope-into-a-measured-one")


def _print_init_summary(scopes: dict, lanes: tuple, package_json=None,
                        markers: frozenset[str] = frozenset()) -> None:
    print(f"wrote crapkit.toml with {len(scopes)} scope(s): {', '.join(scopes)}")
    print(_next_step(scopes, lanes, markers))


def _print_folds(paths: dict) -> None:
    """One line per scope init folded over several top-level packages, naming
    the way back: init never re-cuts a crapkit.toml it finds."""
    from ..scaffold import _scope_name

    for name, folded in paths.items():
        if len(folded) > 1 or _scope_name(folded[0]) != name:
            print(f"scope {name!r} takes {len(folded)} top-level {name} package(s); for one scope "
                  f"per package, delete crapkit.toml and run `{_self()} init --scopes per-package`")


def _no_scopes_reason(root: Path) -> str:
    """Why init found nothing to scope.

    crapkit reads `git ls-files`, so source nobody added is source it cannot see
    — and that is the common case on the first command a new user runs. Blaming
    the directory sends them to look in the one place that is already right.
    """
    from ..gitio import untracked_files
    from ..scaffold import source_candidates

    untracked = sorted(source_candidates(untracked_files(root)))
    if not untracked:
        return "no source files found to scope - is this the repo root?"
    return ("no tracked source files to scope - crapkit scores git-tracked files only; "
            f"run `git add` first ({len(untracked)} untracked source file(s) found: "
            f"{first_few(untracked)})")


_PROBE_TIMEOUT_SECONDS = 15
_CMD_COULD_NOT_RUN_IT = 9009
_SH_COULD_NOT_RUN_IT = (126, 127)  # not found, and found but not executable


def _could_not_run_it(returncode: int | None) -> bool:
    """Did the shell refuse to start the command, or did the command run and
    fail? cmd.exe exits 9009 for a name it could not start, and so does the
    Windows Store python alias a stock PATH carries with no Store app behind
    it. sh has no 9009 — it truncates an exit status to a byte — and answers
    127 for a name it cannot find, 126 for one it cannot execute."""
    if returncode is None:
        return False  # the deadline, which says nothing either way
    if config.SHELL_IS_CMD:
        return returncode == _CMD_COULD_NOT_RUN_IT
    return returncode in _SH_COULD_NOT_RUN_IT


@lru_cache(maxsize=None)
def _start_probe(word: str, spec: LaunchSpec) -> int | None:
    """The shell's exit code for this one word, or None when the question could
    not be put at all. `--version` and not the bare word: the probe must not do
    the lane's work by accident, and a lane starting with `pytest` would run
    the suite. A runner that rejects the flag still started, which is all this
    asks; only the shell's own could-not-run code answers no.

    Asked of the child the lane starts: from the lane's directory, with the
    lane's environment. Memoized on the word and that launch spec, which
    together are the whole question, so two lanes starting with `pnpm` from one
    directory under one environment cannot get different answers. Probe each
    distinct pair once, including when it returns None after OSError or the
    15 s deadline. Repeated lanes then share the answer without repeating a
    hung runner's timeout."""
    from ..procs import run_bounded

    try:
        return run_bounded(f"{_shell_quote(word)} --version", _PROBE_TIMEOUT_SECONDS,
                           **spec.popen_kwargs())
    except OSError:
        return None


def _dead_first_word(spec: LaunchSpec, command: str) -> tuple[str, int] | None:
    """The command's first word and the shell's verdict, when the shell cannot
    start it. None when it starts, and None when the word does not resolve
    where the lane's shell looks for it: that one is already its own finding,
    and running nothing proves nothing."""
    word = first_word(command)
    if not word or spec.resolve(word) is None:
        return None
    code = _start_probe(word, spec)
    return (word, code) if _could_not_run_it(code) else None


def _probe_answered_no(returncode: int) -> bool:
    """Did an interpreter run and say no, or did nothing run at all? cmd.exe
    exits 9009 for a command it could not start, and so does the Windows Store
    python alias that a stock PATH carries when no Store app is installed:
    which() finds that stub, and it answers nothing about pytest_cov. sh has no
    such code — it truncates an exit status to a byte — so this reads 9009 as
    an ordinary failure anywhere the lane's shell is not cmd.exe."""
    if config.SHELL_IS_CMD and returncode == _CMD_COULD_NOT_RUN_IT:
        return False
    return returncode != 0


def _pytest_cov_probe(spec: LaunchSpec, command: str) -> bool:
    """Can the interpreter this lane names import pytest_cov? The probe runs
    through the same shell as the lane, from the lane's directory and with its
    environment, so a bare `python` resolves to the one the lane will get (a
    .bat shim or a `[lane.env] PATH` entry included), not the one CreateProcess
    finds.
    True too when the probe cannot run — only a clean "no" earns the warning,
    and a missing interpreter is doctor's finding, not this one's. True as well
    when no python runs the suite, `uv run python -m pytest` included: nothing
    here can be asked."""
    from ..procs import run_bounded

    word = pytest_python(command)
    if word is None or spec.resolve(word) is None:
        return True
    probe = f'{_shell_quote(word)} -c "import pytest_cov"'
    try:
        # run_bounded: the interpreter is the shell's child, and run()'s timeout
        # kills the shell alone. The 15 bounded nothing and left one interpreter
        # running per timeout. None here is that deadline, and it is not an
        # answer about pytest_cov.
        code = run_bounded(probe, _PROBE_TIMEOUT_SECONDS, **spec.popen_kwargs())
    except OSError:
        return True
    return code is None or not _probe_answered_no(code)


def _shell_quote(word: str) -> str:
    """One word, quoted for the shell the lane runs under."""
    import shlex

    if os.name != "nt":
        return shlex.quote(word)
    return f'"{word}"' if " " in word else word


def _shell_label() -> str:
    return "cmd.exe" if config.SHELL_IS_CMD else "the shell"


def _dead_interpreter_note(name: str, word: str, code: int) -> str:
    """Nothing ran, so nothing about pytest-cov is worth saying. Name the word
    the lane starts with: that is the one thing the reader has to change."""
    fix = ("install Python from python.org, or point the lane at `py`"
           if config.SHELL_IS_CMD else "install it, or point the lane at an "
           "interpreter this machine has")
    return (f"note: lane {name!r} names `{word}`, and {_shell_label()} cannot run it "
            f"(exit {code}) - {fix}, then `{_self()} coverage`")


def _missing_pytest_cov_note(name: str, word: str, spec: LaunchSpec) -> str:
    """Name the interpreter the probe asked and where that word landed here.

    "this python" named nothing, and a machine has more than one. A repo whose
    own `.venv` carries pytest-cov still gets this note when the lane names the
    `python` a stock PATH answers with, and then installing a package is the
    wrong move: the reader has to be able to tell which of the two was asked.
    The install command names the same interpreter, so it lands in that
    interpreter's environment rather than whichever one the reader's shell has
    active; in a venv uv made, which holds no pip, it is `uv pip install
    --python WORD`. Where the word lands is read the way the lane's shell reads
    it, so a relative launcher names the same file from any directory doctor
    runs in, and the install command names that file (`install_python`)."""
    from ..launchers import pip_install

    resolved = spec.resolve(word) or word
    return (f"note: lane {name!r} names `{word}`, which resolves here to {resolved} and "
            f"cannot import pytest_cov - run "
            f"`{pip_install(resolved, 'pytest-cov', install_python(word, spec))}` in the "
            "environment the suite runs in "
            # Double quotes, not single: cmd.exe passes ' through as an
            # ordinary character and pip rejects the requirement. Double
            # quotes are the one form cmd, PowerShell, bash and zsh share,
            # and the bare form still breaks zsh's globbing.
            '(pip install "crapkit[py]" when that is crapkit\'s own environment), '
            f"then `{_self()} coverage`")


def _absent_manager(spec: LaunchSpec, command: str) -> str | None:
    """The environment manager heading this lane, when the PATH the lane runs
    on carries no such word. None when it resolves, and None when nothing
    manages the lane at all.

    A lockfile is a property of the REPO, so `init` writes `uv run python` off
    its presence alone — right for the repo, and unrunnable on a checkout whose
    owner installed the dependencies with pip. Nothing else catches it: the
    start check skips a word that does not resolve, and the pytest-cov probe
    refuses to provision an environment to ask a question about it.
    """
    from ..scaffold import LOCKFILE_RUNNERS

    managers = {runner.split()[0] for _, runner in LOCKFILE_RUNNERS}
    head = first_word(command)
    return head if head in managers and spec.resolve(head) is None else None


def _missing_manager_note(name: str, manager: str) -> str:
    return (f"note: lane {name!r} runs through `{manager}`, which this machine's PATH does "
            f"not carry - install {manager}, or point the lane's command in crapkit.toml at "
            f"an interpreter that resolves here, then `{_self()} coverage`")


def _lane_first_run_note(spec: LaunchSpec, lane) -> str | None:
    """What init owes this lane before the first `crapkit coverage`, or None
    when the lane will run. Three different gaps, and they are not the same
    sentence: a manager that is not installed never gets as far as a python, and
    an interpreter that never started answered nothing about pytest_cov, so
    `pip install pytest-cov` fixes neither."""
    manager = _absent_manager(spec, lane.command)
    if manager:
        return _missing_manager_note(lane.name, manager)
    dead = _dead_first_word(spec, lane.command)
    if dead:
        return _dead_interpreter_note(lane.name, *dead)
    word = pytest_python(lane.command)
    if word and not _pytest_cov_probe(spec, lane.command):
        return _missing_pytest_cov_note(lane.name, word, spec)
    return None


def _writes_cov(lane, found, packages: PackageMap) -> bool:
    """Only a pytest lane with --cov has a plugin to probe: --cov written where
    pytest is, in the lane's command or the package.json script it runs."""
    return "--cov" in _spelling_text(lane, found, packages)


def _spelling_text(lane, found, packages: PackageMap) -> str:
    """The text the runner word was read from: the lane's command, or the
    package.json script that names it, from the package infer read."""
    if found.script is None:
        return lane.command
    cwd_package, root_package = _lane_packages(packages, lane.cwd)
    return (cwd_package or root_package).scripts[found.script]


def _pytest_first_run_notes(root: Path, lane) -> list[str]:
    """The first-run trap, caught where it starts. The py lane shells out to
    `pytest --cov`, and the --cov flags come from pytest-cov — a package of the
    REPO's interpreter, so a crapkit dependency could only ever cover installs
    sharing the suite's venv. Say the fix now, instead of `coverage` exiting 5
    with a lane log the first run has to decode.

    Only a lane whose pytest segment starts with a python is probed at all. A
    lane an environment manager heads is not: `uv run` and its siblings create
    or sync the project environment before running anything, so probing one
    would provision an environment to ask a question about it. Such a lane
    still earns the two notes ahead of the probe, a manager PATH does not carry
    and a first word the shell cannot start.
    """
    note = _lane_first_run_note(launch_spec(root, lane), lane)
    return [note] if note else []


def _warn_first_run(root: Path, lanes: tuple, packages: PackageMap = NO_PACKAGES) -> None:
    """What init owes each lane before the first `crapkit coverage`, printed to
    stderr: the lines of the first-run probe the lane's runner row holds in
    _FIRST_RUN_PROBES. init hands in the packages it already read."""
    token = _ACTIVE_PACKAGES.set(packages)
    try:
        for lane, probe in _first_run_probes(lanes, packages):
            for line in probe.init(root, lane):
                print(line, file=sys.stderr)
    finally:
        _ACTIVE_PACKAGES.reset(token)


def _file_carries(path: Path, check) -> bool:
    """Whether `path` exists and its git-decoded text satisfies `check`."""
    from ..repotext import lenient

    return path.is_file() and check(lenient(path.read_bytes()))


def _ancestor_carries(root: Path, filename: str, check) -> bool:
    """Whether `filename` in an ancestor inside this repository already satisfies
    `check(text)`.

    git applies unanchored patterns in `.gitignore` and `.gitattributes` at every
    depth, and consults nothing above a repository's own `.git` entry.
    """
    if (root / ".git").exists():
        return False
    for directory in root.parents[:MAX_LEVELS]:
        if _file_carries(directory / filename, check):
            return True
        if (directory / ".git").exists():
            return False
    return False


def _has_store_ignore(text: str) -> bool:
    return bool({line.strip() for line in text.splitlines()} & {".crapkit/", ".crapkit"})


def _store_ignored_above(root: Path) -> bool:
    """Whether a .gitignore above the root already ignores the state directory."""
    return _ancestor_carries(root, ".gitignore", _has_store_ignore)


class _RepoFileStep(NamedTuple):
    """What init's append to a git-read dotfile did: the entries appended, or a
    UTF-16 notice naming the file and entries for the caller to print or refuse."""
    filename: str
    added: list[str]
    unreadable: str | None = None


def _extended_repo_bytes(raw: bytes, update) -> tuple[bytes, list[str]]:
    """`raw` with `update(current)`'s tail appended in `raw`'s own line ending.

    Lines are read past a UTF-8 BOM as git reads them; every byte already in
    `raw` stays untouched, and only the appended tail is newly encoded.
    """
    from ..repotext import lenient

    current = lenient(raw)
    text, added = update(current)
    newline = "\r\n" if b"\r\n" in raw else "\n"
    return raw + text[len(current):].replace("\n", newline).encode("utf-8"), added


def _unreadable_repo_file(filename: str, raw: bytes, entries: list[str]) -> str:
    from ..repotext import utf16_cause

    return (f"left {filename} as it was: it is UTF-16 (first bytes {raw[:2].hex(' ')}, "
            f"{utf16_cause(raw)}), which git cannot read; save it as UTF-8 "
            f"and add {', '.join(entries)}")


def _write_init_file(path: Path, data: bytes | str) -> None:
    """Write `data` to `path` for `init`, turning OS write failures into
    ToolError (exit 5) naming the file and cause."""
    try:
        if isinstance(data, bytes):
            path.write_bytes(data)
        else:
            path.write_text(data, encoding="utf-8", newline="\n")
    except OSError as exc:
        raise ToolError(f"cannot write {path.name}: {exc}") from exc


def _extend_repo_file(root: Path, filename: str, *, ancestor_check, update,
                      entries: list[str]) -> _RepoFileStep:
    """Append entries to a git-read dotfile (`filename`) as bytes.

    Writes nothing when an ancestor file already carries the entry, leaves a
    UTF-16 file untouched and names it, and keeps existing bytes and line endings.
    """
    from ..repotext import utf16_marked

    if _ancestor_carries(root, filename, ancestor_check):
        return _RepoFileStep(filename, [])
    path = root / filename
    raw = path.read_bytes() if path.is_file() else b""
    if utf16_marked(raw):
        return _RepoFileStep(filename, [], _unreadable_repo_file(filename, raw, entries))
    extended, added = _extended_repo_bytes(raw, update)
    if added:
        _write_init_file(path, extended)
    return _RepoFileStep(filename, added)


def _print_repo_file_step(step: _RepoFileStep) -> None:
    if step.unreadable:
        print(f"crapkit: {step.unreadable}", file=sys.stderr)
    if step.added:
        print(f"added to {step.filename}: {', '.join(step.added)}")


def _extend_gitignore(root: Path, lanes: tuple) -> _RepoFileStep:
    """Ignore crapkit's store and each lane's droppings in `.gitignore`."""
    from ..scaffold import gitignore_entries, gitignore_update

    return _extend_repo_file(
        root, ".gitignore",
        ancestor_check=_has_store_ignore,
        update=lambda current: gitignore_update(current, lanes),
        entries=gitignore_entries(lanes),
    )


def _extend_gitattributes(root: Path) -> _RepoFileStep:
    """Add `crapkit-reasons.tsv merge=union` to `.gitattributes`."""
    from ..scaffold import GITATTRIBUTES_LINE, gitattributes_update, has_gitattributes_line

    return _extend_repo_file(
        root, ".gitattributes",
        ancestor_check=has_gitattributes_line,
        update=gitattributes_update,
        entries=[GITATTRIBUTES_LINE],
    )


def _refuse_claimed_by_ancestor(root: Path) -> None:
    """A second crapkit.toml under a directory an ancestor's scope path already
    claims would be two configurations selecting the same files, one store
    each, with the nested one shadowing the root's for everything below it
    (ADR 0002: nearest wins). The walk starts at the root itself, so a `.git`
    entry there, a nested repository or a linked worktree, stops it and init
    proceeds; a root that is the repository top never walks past its own `.git`."""
    above = find_root(root)
    if above is None:
        return
    directory = root.relative_to(above).as_posix()
    cfg = _load_repo_config(above)
    scope = overlapping_scope(directory, path_matchers({s.name: s.paths for s in cfg.scopes}))
    if scope is not None:
        raise ConfigError(f"crapkit.toml at {above} already claims {directory} "
                          f"(scope {scope!r}); edit that configuration instead")


def _finished_steps(steps: tuple[_RepoFileStep, ...]) -> list[_RepoFileStep]:
    return [step for step in steps if step.added]


def _unreadable_messages(steps: tuple[_RepoFileStep, ...]) -> list[str]:
    return [step.unreadable for step in steps if step.unreadable]


def _print_finished_steps(steps: list[_RepoFileStep]) -> None:
    print("crapkit.toml was already there and init left it as it was; it finished the step "
          "an earlier run left undone")
    for step in steps:
        _print_repo_file_step(step)


def _finish_init(root: Path) -> int:
    """Finish missing `.gitignore` or `.gitattributes` entries beside an existing
    crapkit.toml, leaving crapkit.toml byte for byte."""
    steps = (_extend_gitignore(root, _load_repo_config(root).lanes),
             _extend_gitattributes(root))
    finished = _finished_steps(steps)
    if finished:
        _print_finished_steps(finished)
    unreadable = _unreadable_messages(steps)
    if unreadable:
        raise ConfigError("; ".join(unreadable))
    if not finished:
        raise ConfigError(f"crapkit.toml already exists in {root} - edit it instead")
    return 0


_SKILLS_RECORD = ".crapkit-skills.json"
_AGENTS_BLOCK_KEY = "AGENTS.md"


def _skill_sha256(data: bytes) -> str:
    import hashlib

    return hashlib.sha256(data).hexdigest()


def _checkout_skills() -> Path | None:
    """`plugin/skills` beside `src/crapkit` in an editable or source checkout."""
    package = Path(__file__).resolve().parents[1]
    skills = package.parent.parent / "plugin" / "skills"
    return skills if package.parent.name == "src" and skills.is_dir() else None


def _skills_source():
    """Packaged `_plugin/skills` via importlib.resources, else the checkout copy."""
    from importlib import resources

    packaged = resources.files("crapkit").joinpath("_plugin", "skills")
    if packaged.is_dir():
        return packaged
    checkout = _checkout_skills()
    if checkout is not None:
        return checkout
    raise ConfigError("packaged skills are missing from this crapkit install")


def _walk_resource(node, prefix: str) -> list[tuple[str, bytes]]:
    """Every file under a Traversable or Path, sorted by POSIX relative path."""
    items: list[tuple[str, bytes]] = []
    for child in sorted(node.iterdir(), key=lambda p: p.name):
        rel = f"{prefix}/{child.name}" if prefix else child.name
        if child.is_dir():
            items.extend(_walk_resource(child, rel))
        elif child.is_file():
            items.append((rel, child.read_bytes()))
    return items


def _packaged_skills() -> dict[str, bytes]:
    return dict(sorted(_walk_resource(_skills_source(), "")))


def _skills_target(root: Path, raw: str) -> Path:
    """Target directory for `--skills`: `.agents/skills` under root by default,
    or the named directory (repo-relative, home-expanded, or absolute)."""
    if not raw:
        return root / ".agents" / "skills"
    target = typed_path(os.path.expanduser(raw))
    return target if target.is_absolute() else (root / target).resolve()


def _display_skill_path(root: Path, path: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)


def _skill_io(label: str, action: Callable[[], object]):
    """Run one filesystem step for `--skills`, turning OSError into exit 3."""
    try:
        return action()
    except OSError as exc:
        raise ConfigError(f"cannot write skills to {label}: {exc.strerror or exc}") from None


def _probe_writable_dir(target: Path) -> None:
    """Verify `target` accepts new entries before writing any skill file."""
    import tempfile

    with tempfile.NamedTemporaryFile(dir=target, prefix=".crapkit-skills-", delete=True):
        pass


def _read_skills_record(record_path: Path, label: str) -> dict:
    from .. import repotext

    try:
        if not record_path.is_file():
            return {}
        return repotext.repo_json(record_path, label)
    except OSError as exc:
        raise ToolError(f"cannot read {label}: {exc.strerror or exc}") from None


def _read_existing_skill(dest: Path, label: str) -> bytes | None:
    """Read `dest` if present, refusing a directory and turning OSError into ToolError."""
    try:
        if not dest.exists():
            return None
        if dest.is_dir():
            raise ConfigError(f"cannot write skill file {label}: it is a directory")
        return dest.read_bytes()
    except OSError as exc:
        raise ToolError(f"cannot read {label}: {exc.strerror or exc}") from None


def _plan_skill_file(rel: str, want: bytes, target: Path, record: dict, overwrite: bool,
                     root: Path) -> tuple[str, str]:
    """Decide whether `target/rel` is unchanged (`keep`), safe to replace
    (`write`), or a user edit (`edited`)."""
    dest = target / rel
    label = _display_skill_path(root, dest)
    want_sha = _skill_sha256(want)
    have = _read_existing_skill(dest, label)
    if have is None:
        return ("write", want_sha)
    if have == want:
        return ("keep", want_sha)
    if overwrite or _skill_sha256(have) == record.get(rel):
        return ("write", want_sha)
    return ("edited", label)


def _plan_skills(packaged: dict[str, bytes], target: Path, record: dict, overwrite: bool,
                 root: Path) -> tuple[list[tuple[Path, bytes]], list[str], dict]:
    to_write: list[tuple[Path, bytes]] = []
    edited: list[str] = []
    updated = dict(record)
    for rel, data in packaged.items():
        status, value = _plan_skill_file(rel, data, target, record, overwrite, root)
        if status == "edited":
            edited.append(value)
        else:
            updated[rel] = value
            if status == "write":
                to_write.append((target / rel, data))
    return to_write, edited, updated


def _check_skills_target(target: Path, label: str) -> None:
    if target.exists() and not target.is_dir():
        raise ConfigError(f"cannot write skills to {label}: it is not a directory")


def _refuse_edited_skills(edited: list[str]) -> None:
    if edited:
        raise ConfigError(f"refused to overwrite edited skill file(s): {', '.join(edited)} "
                          "- pass --overwrite-skills to replace them")


def _in_repo(root: Path, target: Path) -> bool:
    try:
        target.relative_to(root)
    except ValueError:
        return False
    return True


def _skills_ceiling(root: Path) -> int:
    """Configured repo CRAP ceiling, or the default when no crapkit.toml sits at `root`."""
    if not (root / "crapkit.toml").is_file():
        return config.DEFAULT_TARGET
    return _load_repo_config(root).target


def _plan_agents_md(root: Path, target: Path, record: dict, overwrite: bool):
    """Plan the repo's AGENTS.md block when skills are installed inside `root`."""
    if not _in_repo(root, target):
        return None
    from .. import agents_block

    block = agents_block.render_block(_skills_ceiling(root), _display_skill_path(root, target))
    return agents_block.plan(root / _AGENTS_BLOCK_KEY, block, record.get(_AGENTS_BLOCK_KEY),
                             overwrite=overwrite, label=_AGENTS_BLOCK_KEY)


def _accept_agents_plan(agents_plan, updated: dict):
    """Record a planned AGENTS.md digest, refuse conflicts, and return a plan needing write."""
    if agents_plan is None:
        return None
    if agents_plan.status == "refused":
        raise ConfigError(agents_plan.reason)
    updated[_AGENTS_BLOCK_KEY] = agents_plan.sha256
    return agents_plan if agents_plan.status == "write" else None


def _preflight_agents_write(root: Path, agents_write) -> None:
    """Verify AGENTS.md is writable before creating or mutating any skill files."""
    if agents_write is None:
        return
    from .. import agents_block

    agents_block.check_writable(root / _AGENTS_BLOCK_KEY, label=_AGENTS_BLOCK_KEY)


def _write_agents_plan(root: Path, agents_write) -> list[Path]:
    if agents_write is None:
        return []
    from .. import agents_block

    dest = root / _AGENTS_BLOCK_KEY
    agents_block.write_planned(dest, agents_write, label=_AGENTS_BLOCK_KEY)
    return [dest]


def _write_skills_batch(target: Path, target_label: str, to_write: list[tuple[Path, bytes]],
                        record_path: Path, updated: dict, root: Path,
                        agents_write=None) -> None:
    import json

    _preflight_agents_write(root, agents_write)
    _skill_io(target_label, lambda: target.mkdir(parents=True, exist_ok=True))
    _skill_io(target_label, lambda: _probe_writable_dir(target))
    for dest, data in to_write:
        dest_label = _display_skill_path(root, dest)
        _skill_io(dest_label, lambda d=dest: d.parent.mkdir(parents=True, exist_ok=True))
        _skill_io(dest_label, lambda d=dest, b=data: d.write_bytes(b))
    written = [dest for dest, _ in to_write] + _write_agents_plan(root, agents_write)
    payload = (json.dumps(updated, indent=2, sort_keys=True) + "\n").encode("utf-8")
    _skill_io(target_label, lambda: record_path.write_bytes(payload))
    for dest in written:
        print(f"wrote {_display_skill_path(root, dest)}")
    if not written:
        print("skills: nothing to do")


def _install_skills(root: Path, raw_dir: str, overwrite: bool) -> int:
    """Install the packaged skills under `raw_dir` (default `.agents/skills`)
    and write crapkit's block in AGENTS.md when `raw_dir` sits inside `root`."""
    packaged = _packaged_skills()
    target = _skills_target(root, raw_dir)
    target_label = _display_skill_path(root, target)
    _check_skills_target(target, target_label)
    record_path = target / _SKILLS_RECORD
    record = _read_skills_record(record_path, _display_skill_path(root, record_path))
    to_write, edited, updated = _plan_skills(packaged, target, record, overwrite, root)
    agents_plan = _plan_agents_md(root, target, record, overwrite)
    _refuse_edited_skills(edited)
    agents_write = _accept_agents_plan(agents_plan, updated)
    if not to_write and agents_write is None and updated == record:
        print("skills: nothing to do")
        return 0
    _write_skills_batch(target, target_label, to_write, record_path, updated, root,
                        agents_write=agents_write)
    return 0


def cmd_init(args: argparse.Namespace) -> int:
    """Every read comes first, so a file init cannot read stops it before it
    writes anything. Then `.gitignore` and `.gitattributes`, then crapkit.toml."""
    from ..scaffold import (cut_scopes, detect_lanes, live_lanes, pytest_testpaths,
                            sniff_scopes, source_candidates, starter_toml)

    root = _init_root(args.repo)  # init writes where the user stands; it adopts nothing
    if args.skills is not None:
        return _install_skills(root, args.skills, overwrite=args.overwrite_skills)
    if args.overwrite_skills:
        raise ConfigError("--overwrite-skills requires --skills")
    toml_path = root / "crapkit.toml"
    if toml_path.is_file():
        return _finish_init(root)
    _refuse_claimed_by_ancestor(root)
    files = _init_files(root)
    if not source_candidates(files):
        raise ConfigError(_no_scopes_reason(root))
    # A config whose lanes are all commented out scores every function no-lane,
    # so a fresh repo cannot rank anything until somebody hand-writes a lane.
    # The interpreter goes to both: a repo with no pytest marker file gets no
    # lane to read it back off, and its commented template is what the reader
    # uncomments. The tracked files and the package.json map go to the starter
    # too: they decide which scoped-test form each scope gets.
    packages = _package_json(root)
    tops = sniff_scopes(files, packages)
    interpreter = _interpreter(root, tuple(tops))
    markers = _present_markers(root)
    cut = cut_scopes(tops, args.scopes, packages)
    scopes = cut.languages
    lanes = detect_lanes(markers, packages, interpreter=interpreter)
    text = starter_toml(scopes, lanes, interpreter=interpreter,
                        testpaths=pytest_testpaths(_marker_texts(root)),
                        tracked=files, package_json=packages,
                        markers=markers, paths=cut.paths)
    # Self-check: never write a config crapkit cannot read back, nor a lane its
    # own lint fails. The probe asks the lanes as they load, with the launcher
    # token read for this OS.
    written = load_config_text(text)
    refuse_lint(root, written.lanes)
    gitignore = _extend_gitignore(root, live_lanes(lanes, scopes, cut.paths))
    gitattributes = _extend_gitattributes(root)
    _write_init_file(toml_path, text)
    _print_init_summary(scopes, lanes, packages, markers)
    _print_folds(cut.paths)
    _warn_first_run(root, written.lanes, PackageMap(packages, {}))
    _print_repo_file_step(gitignore)
    _print_repo_file_step(gitattributes)
    return 0


def _unknown_key_text(unknown) -> str:
    """Name the key AND the spellings its table accepts. A bare rejection makes
    the reader hunt for a key list the tool never printed anywhere."""
    from ..doctor import table_label, valid_keys

    noun = "keys" if unknown.table else "tables"
    return (f"unknown key {unknown.path} - crapkit ignores it (typo?); "
            f"{table_label(unknown.table)} accepts these {noun}: "
            f"{', '.join(valid_keys(unknown.table))}")


def _key_finding(unknown) -> Finding:
    """A key crapkit ignores: a WARN naming its replacement when crapkit once
    read it, else a FAIL listing the spellings its table accepts."""
    from ..config_contract import deprecation

    replacement = deprecation(unknown.path)
    if replacement is None:
        return Finding("FAIL", _unknown_key_text(unknown))
    return Finding("WARN", f"{unknown.path} is deprecated and ignored: {replacement}; delete the key")


def _doctor_keys(raw: dict, shown) -> list[Finding]:
    """Unknown and deprecated keys, linted over the [[lane]] tables of `shown`'s
    lanes alone: under --visible-only a typo in a held-out lane names nothing."""
    from ..doctor import unknown_key_findings

    names = {lane.name for lane in shown.lanes}
    linted = {**raw, "lane": [row for row in raw.get("lane", ()) if row.get("name") in names]}
    problems = [_key_finding(u) for u in unknown_key_findings(linted)]
    return problems or [Finding("ok", "config keys all recognized")]


def _listed_files(files: list[str], show: bool) -> list[Finding]:
    return [Finding("", f"       {f}") for f in files] if show else []


def _doctor_scope_files(files_by_scope: dict, cfg, show_files: bool) -> list[Finding]:
    out: list[Finding] = []
    for scope in cfg.scopes:
        files = files_by_scope.get(scope.name, [])
        # The quickstart publishes this line, so a one-file scope printing
        # "1 files" is the first crapkit output a new reader sees.
        noun = "file" if len(files) == 1 else "files"
        out.append(Finding("ok" if files else "FAIL",
                           f"scope {scope.name!r}: {len(files)} {noun}"))
        out += _listed_files(files, show_files)
    return out


def _doctor_unclaimed(unclaimed: tuple[str, ...], unlisted: tuple[Finding, ...]) -> list[Finding]:
    """Tracked source in a declared language that no scope path owns. It is
    analyzed by nothing and gated by nothing, and it says so nowhere else.

    The paths ride the finding itself rather than trailing it as loose lines, so
    the machine report names them too. The ok line needs `unlisted` empty as
    well: a file in a language no scope lists goes unscored the same way.
    """
    found = list(unlisted)
    if unclaimed:
        found.insert(0, Finding("FAIL", f"{len(unclaimed)} tracked file(s) match a scope language "
                                        f"but no scope path: {', '.join(unclaimed)} - add a [[scope]] "
                                        "claiming them, or an [exclude] glob (docs/configuration.md)"))
    return found or [Finding("ok", "every tracked source file belongs to a scope")]


def _covered_scope_names(cfg) -> set[str]:
    return {s for lane in cfg.lanes for s in lane.scopes} | cfg.coverage_optional_scopes


def _uncovered_scopes(cfg) -> list[str]:
    # A repo with no lanes at all is the inventory-only case the lane summary
    # already notes; coverage_optional scopes never need one.
    if not cfg.lanes:
        return []
    covered = _covered_scope_names(cfg)
    return [s.name for s in cfg.scopes if s.name not in covered]


def _doctor_uncovered(cfg) -> list[Finding]:
    return [Finding("FAIL", f"scope {name!r} is in no lane's scopes list - its functions "
                            "can only score no-lane (declare a lane, or "
                            "coverage_optional = true)")
            for name in _uncovered_scopes(cfg)]


def _doctor_held_out_scopes(shown) -> list[Finding]:
    """A note per scope that only held-out lanes in `shown` measure: allowed,
    and agents read its functions as no-lane. A view of the visible lanes holds
    no held-out lane, so it notes nothing."""
    held = _covered_scope_names(shown) - _covered_scope_names(shown._replace(lanes=shown.visible_lanes))
    return [Finding("note", f"scope {s.name!r} is measured only by held-out lanes, so agents "
                            "read its functions as no-lane")
            for s in shown.scopes if s.name in held]


def _doctor_oversized(oversized: tuple[tuple[str, int], ...]) -> list[Finding]:
    """Reported, never a failure: skipping the blob is what max_file_bytes asked for."""
    return [Finding("note", f"{path} ({size} bytes) skipped: over max_file_bytes")
            for path, size in oversized]


def _utf16_mark(path: Path) -> bytes:
    """The UTF-16 byte-order mark `path` opens with, or b"" for none."""
    from ..repotext import utf16_marked

    try:
        with path.open("rb") as fh:
            head = fh.read(2)
    except OSError:
        return b""
    return head if utf16_marked(head) else b""


def _doctor_utf16_sources(root: Path, by_scope: dict) -> list[Finding]:
    """A note, never a failure: crapkit scores a source that opens with a
    UTF-16 byte-order mark, and git diffs it as binary (`Binary files ...
    differ`). One note per byte order, since only the little-endian one is
    PowerShell 5.1's default. One file read of two bytes per scoped source."""
    from ..repotext import utf16_cause

    marked: dict[bytes, list[str]] = {}
    for path in sorted(f for files in by_scope.values() for f in files):
        marked.setdefault(_utf16_mark(root / path), []).append(path)
    marked.pop(b"", None)
    return [Finding("note", f"{len(paths)} source file(s) open with a UTF-16 byte-order mark, "
                            f"{utf16_cause(mark)}: {', '.join(paths)}. crapkit "
                            "scores them, but git diffs them as binary; save them as UTF-8 "
                            "(PowerShell: Set-Content -Encoding utf8) to diff them as text")
            for mark, paths in sorted(marked.items(), reverse=True)]


def _init_files(root: Path) -> list[str]:
    """The tracked files init sniffs scopes from. No scope exists yet to take
    an unreadable name, so each one is named left out and the config is still
    written; the first command that loads it decides the claim."""
    files = ls_files(root)
    _say_left_out(tuple(sorted({path for path in files if not readable(path)})))
    return [path for path in files if readable(path)]


def _doctor_scopes(root: Path, cfg, files: list[str], show_files: bool) -> list[Finding]:
    from ..doctor import unlisted_language_files

    universe = _scan(root, files, cfg)
    _say_left_out(universe.unreadable)
    return (_doctor_scope_files(universe.by_scope, cfg, show_files)
            + _doctor_unclaimed(universe.unclaimed, unlisted_language_files(files, cfg))
            + _doctor_uncovered(cfg)
            + _doctor_oversized(universe.oversized)
            + _doctor_utf16_sources(root, universe.by_scope))


def _lane_problem(root: Path, lane) -> str | None:
    if not _is_dir(launch_spec(root, lane).cwd):
        return f"lane {lane.name!r}: cwd {quoted_path(lane.cwd)} does not exist"
    return None


_SCRIPT_SUFFIXES = (".py", ".mjs", ".js", ".ts", ".ps1", ".sh")


def _missing_named_script(cwd: Path, tok: str) -> bool:
    if not tok.endswith(_SCRIPT_SUFFIXES) or tok.startswith("-") or "=" in tok:
        return False
    return not _is_file(cwd / tok)


def _segment_problems(name: str, spec: LaunchSpec, tokens: list[str]) -> list[str]:
    """One command's argv: its runner, looked up where the lane's shell looks
    for it, then the files it names. Nothing is executed.

    A runner the lane's own `[lane.env] PATH` supplies resolves, and a relative
    launcher resolves from the lane's cwd, whatever directory doctor started
    in: `mcp_server._run_cli` spawns `crapkit doctor --repo <repo>` with no cwd
    of its own, and asking from there failed every repo but the server's."""
    if not tokens:
        return []
    runner = ([f"lane {name!r}: executable {quoted_path(tokens[0])} does not resolve on PATH"]
              if spec.resolve(tokens[0]) is None else [])
    return runner + [f"lane {name!r}: command names {quoted_path(tok)}, which does not exist"
                     for tok in tokens[1:] if _missing_named_script(spec.cwd, tok)]


def _lane_command_problems(root: Path, lane) -> list[str]:
    """Config rot a lane would only reveal 40 minutes in: a runner that no
    longer resolves, a named script that left the repo.

    Read by the shell that will run the lane, one segment at a time. A
    whitespace split answered three questions wrong: it broke a quoted
    interpreter path at its space (`'"C:/Program'` resolves nowhere), it never
    looked past the first word, so a dead runner after `&&` passed doctor, and
    it read a quoted `-k "tests/gone.py or x"` as a test file the repo owes."""
    spec = launch_spec(root, lane)
    return [problem for segment in shell_segments(lane.command)
            for problem in _segment_problems(lane.name, spec, segment)]


def _lane_start_problem(root: Path, lane) -> str | None:
    """The rot which() cannot see: a first word that resolves and then will not
    run. %LOCALAPPDATA%\\Microsoft\\WindowsApps\\python.exe is the case — a stock
    Windows PATH carries that stub with no Store app behind it, which() finds
    it, and doctor cleared a repo whose only lane exits 9009 while `coverage`
    exited 5 on the same command. This one does start the runner, with
    --version, which is why it is not part of _lane_command_problems."""
    dead = _dead_first_word(launch_spec(root, lane), lane.command)
    if not dead:
        return None
    word, code = dead
    return (f"lane {lane.name!r}: {_shell_label()} cannot run {quoted_path(word)} (exit {code}) - "
            "the lane cannot start, so its scopes can only ever score no-lane")


_UPGRADE_ANCHOR = "docs/upgrading.md#turning-a-cc-only-scope-into-a-measured-one"


def _doctor_cc_only_readers(root: Path, cfg) -> list[Finding]:
    """A note per coverage_optional scope holding a language a registered reader
    measures and init writes no live lane for: that scope can become measured.
    A reader that needs a marker file counts only when the root holds one.
    A note, so doctor's exit code and `doctor --json` stay as they were."""
    from ..scaffold import LIVE_LANE_LANGUAGES
    from ..toolchain import detected, measurable_languages

    markers = _present_markers(root)
    readable = measurable_languages(markers) - LIVE_LANE_LANGUAGES
    present = frozenset(row.name for row in detected(markers))
    found = [(scope.name, _readable_languages(scope, readable)) for scope in cfg.scopes]
    return [Finding("note", _reader_note(name, languages, present))
            for name, languages in found if languages]


def _readable_languages(scope, readable: frozenset[str]) -> list[str]:
    """The languages of a coverage_optional scope that a reader can measure;
    none for a scope that opted into coverage."""
    if not scope.coverage_optional:
        return []
    return [language for language in scope.languages if language in readable]


def _reader_note(scope: str, languages: list[str], present: frozenset[str]) -> str:
    readers = "; ".join(f"{language} through {_language_readers(language, present)}"
                        for language in languages)
    return (f"scope {scope!r} is cc-only, and a reader can measure {readers}; "
            f"adding that lane and deleting coverage_optional measures it ({_UPGRADE_ANCHOR})")


def _language_readers(language: str, present: frozenset[str]) -> str:
    """Each parser and toolchain that measures `language`, the toolchain spelled
    as doctor's runner line spells it: the toolchains `present`, those whose
    marker the repo root holds, or every one when the root holds none."""
    from ..toolchain import readers

    every = readers(language)
    named = [(parser, name) for parser, name in every if name in present] or every
    return ", ".join(f'parser = "{parser}" from {name}' for parser, name in named)


def _doctor_lane_summary(cfg) -> Finding:
    """No lanes is a gap in most repos and the finished state in a cc-only one,
    where every scope declares coverage_optional and `coverage` runs anyway."""
    if cfg.lanes:
        return Finding("ok", f"{len(cfg.lanes)} lane(s) declared")
    if cfg.lane_less_scopes:
        return Finding("note", "no [[lane]] declared - inventory works; coverage needs one")
    return Finding("ok", "no [[lane]] declared: every scope is cc-only, so none is needed")


def _lane_problems_of(root: Path, lane) -> list[str]:
    return [p for p in (_lane_problem(root, lane), *_output_directories(root, lane),
                        *_lane_command_problems(root, lane),
                        _lane_start_problem(root, lane)) if p]


def _output_directories(root: Path, lane) -> list[str]:
    """A declared output that names a directory. The runner clears each declared
    path before an attempt and reads the one file there, so the lane fails every
    run, and doctor passed it."""
    outputs = (("artifact", lane.artifact), ("results_artifact", lane.results_artifact))
    return [f"lane {lane.name!r}: {key} {quoted_path(path)} names a directory, and a lane "
            "output is one file; point it at the report file the command writes inside it"
            for key, path in outputs if path and (root / path).is_dir()]


def _lane_findings(cfg, by_lane: list[tuple]) -> list[Finding]:
    return ([Finding("FAIL", p) for _, problems in by_lane for p in problems]
            or [_doctor_lane_summary(cfg)])


# --- the runner each lane runs ---------------------------------------------------
#
# Read from the lane's command, then the package.json script it runs, then
# devDependencies (toolchain.infer). The package map is read once per doctor and
# handed to both the text lines and `doctor --json`.


def _doctor_packages(root: Path) -> PackageMap:
    """The package map, read through the one reader with doctor as its caller:
    a file doctor cannot read is recorded, never fatal."""
    unreadable: dict[str, str] = {}

    def read(root: Path, rel: str) -> NpmPackage | None:
        try:
            return _read_package(root / rel, "it")
        except ConfigError as exc:
            unreadable[rel] = str(exc)
            return None

    return PackageMap(_package_json(root, read), unreadable)


def _upward(cwd: str) -> list[str]:
    """The lane's directory, then each directory above it, ending at the root ("")."""
    parts = [part for part in cwd.replace("\\", "/").split("/") if part not in ("", ".")]
    return ["/".join(parts[:end]) for end in range(len(parts), -1, -1)]


def _lane_packages(packages: PackageMap, cwd: str) -> tuple:
    """(the package at the lane's cwd or nearest above it, the root's). Both
    None when the nearest is one doctor could not read: the lane's runner is
    then read from its command alone."""
    unread = {rel.rpartition("/")[0] for rel in packages.unreadable}
    nearest = _nearest(cwd, {*packages.packages, *unread})
    if nearest is None or nearest in unread:
        return None, None
    return packages.packages[nearest], packages.packages.get("")


def _nearest(cwd: str, directories: set[str]) -> str | None:
    """The first of `directories` at or above the lane's cwd, or None."""
    return next((d for d in _upward(cwd) if d in directories), None)


def _lane_toolchain(lane, packages: PackageMap):
    from ..toolchain import infer

    cwd_package, root_package = _lane_packages(packages, lane.cwd)
    return infer(lane.command, cwd_package=cwd_package, root_package=root_package)


_READ_FROM = {"command": "named in its command",
              "script": 'named in package.json script "{script}"',
              "package.json": "package.json devDependencies; the command names no runner"}
# What "runner unknown" turns off. The lane lint and the container rule judge
# each segment of the command by the runner that segment names, so a lane that names
# two runners keeps its refusals and loses only the hints that need one runner.
_NONE_OFF = "runner-specific hints and refusals are off for it"
_TWO_OFF = ("runner-specific hints are off for it; the refusals still read each segment of its "
            "command by the runner that segment names")


def _runner_line(lane, found) -> Finding:
    """One line per lane: the runner and where crapkit read it, or why it
    cannot tell and what that turns off."""
    if found.name:
        where = _READ_FROM[found.source].format(script=found.script)
        return Finding("ok", f"lane {lane.name!r}: runs {found.name} ({where})")
    off = _TWO_OFF if found.words else _NONE_OFF
    return Finding("note", f"lane {lane.name!r}: runner unknown ({_unknown_runner(lane, found)}); {off}")


def _unknown_runner(lane, found) -> str:
    if found.words:
        return f"it runs more than one: {', '.join(found.words)}"
    return f"{lane.command} names none crapkit knows"


def _unreadable_packages(packages: PackageMap) -> list[Finding]:
    return [Finding("WARN", f"{rel}: {reason}; doctor read the runner of each lane under it "
                            "from the lane's command alone")
            for rel, reason in sorted(packages.unreadable.items())]


def _doctor_runners(cfg, packages: PackageMap) -> list[Finding]:
    """A WARN per package.json doctor cannot read, then the runner line of every lane."""
    return _unreadable_packages(packages) + [_runner_line(lane, _lane_toolchain(lane, packages))
                                             for lane in cfg.lanes]


def _doctor_lanes(root: Path, cfg, packages: PackageMap = NO_PACKAGES) -> list[Finding]:
    """The lane checks, then the probe of every lane that passed them. A lane
    with a problem of its own is not probed: the dead-interpreter FAIL already
    names the word, and init's note would say it again one line down."""
    by_lane = [(lane, _lane_problems_of(root, lane)) for lane in cfg.lanes]
    healthy = [lane for lane, problems in by_lane if not problems]
    return (_lane_findings(cfg, by_lane) + _doctor_results_artifacts(cfg, packages)
            + _lane_lint_findings(root, cfg.lanes)
            + _doctor_lane_probes(root, healthy, packages))


# The doctor level of each lane lint severity: a lane coverage and verify refuse
# FAILs, and one they run though crapkit could not read all of it WARNs.
_LINT_LEVELS = {"fail": "FAIL", "warn": "WARN"}


def _lane_lint_findings(root: Path, lanes) -> list[Finding]:
    """One row per lint finding of every lane doctor reads, in the sentence
    coverage and verify refuse or warn with. A script's runner comes from the
    package.json on disk, the file coverage reads, tracked or not, so the
    pointer a refusal prints always finds its row here. A lane with a finding
    is still probed: the lint judges what its command runs, the probe what
    starts it."""
    return [Finding(_LINT_LEVELS[finding.severity], finding.message) for lane in lanes
            for finding in lint(lane, root)]


# One probe answers three questions about the python a lane names: where the
# word lands, and which pytest and pytest-cov it carries. Printed on a clean
# doctor, because `no problems found` on a lane running the system python
# while the repo's own venv held the plugin is the report this came from.
_RUNNER_MARKER = "CRAPKIT_RUNNER_REPORT "
_VERSION_PROBE = ('-c "import sys, pytest, pytest_cov, coverage; '
                  f"print('{_RUNNER_MARKER}' + sys.executable, "
                  'pytest.__version__, pytest_cov.__version__, coverage.__version__)"')


def _runner_versions(report: str) -> tuple[str, str, str, str] | None:
    line = next((line[len(_RUNNER_MARKER):] for line in report.splitlines()
                 if line.startswith(_RUNNER_MARKER)), "")
    parts = line.rsplit(None, 3)
    return (parts[0], parts[1], parts[2], parts[3]) if len(parts) == 4 else None


@lru_cache(maxsize=None)
def _runner_report(word: str, spec: LaunchSpec) -> tuple[str, str, str, str] | None:
    """(executable, pytest, pytest-cov and coverage.py versions) the interpreter
    word answers through the lane's shell, from the lane's directory and with
    its environment, or None when it cannot say. Memoized on the word and the
    launch spec for the reason `_start_probe` is: one fact per child, however
    many lanes start it the same way. The path may hold spaces, so the three
    versions are split off the right. pytest-cov imports coverage, so asking
    for it costs no import the probe did not already pay."""
    from tempfile import TemporaryFile
    from ..procs import run_bounded
    from ..repotext import lenient

    try:
        with TemporaryFile() as output:
            code = run_bounded(f"{_shell_quote(word)} {_VERSION_PROBE}",
                               _PROBE_TIMEOUT_SECONDS, stream=output,
                               **spec.popen_kwargs({"PYTHONIOENCODING": "utf-8"}))
            output.seek(0)
            report = lenient(output.read())
    except OSError:
        return None
    return _runner_versions(report) if code == 0 else None


def _same_environment(a: str, b: str) -> bool:
    """Do two interpreter paths name one environment? Judged on the directory
    each executable sits in, never on the binary: on POSIX `python -m venv`
    symlinks bin/python to the base interpreter, so samefile on the two
    executables read a venv and its base as one python while a package
    installed in one stayed invisible to the other. `python` and `python3.12`
    beside each other in one bin are one install, symlink or not."""
    dir_a, dir_b = os.path.dirname(os.path.abspath(a)), os.path.dirname(os.path.abspath(b))
    try:
        return os.path.samefile(dir_a, dir_b)
    except OSError:
        return os.path.normcase(dir_a) == os.path.normcase(dir_b)


def _foreign_interpreter(name: str, executable: str) -> list[Finding]:
    """WARN when the lane's python is not the one running this doctor. A
    package installed in one is invisible to the other, which is how a lane
    ran the system python while the repo's venv held pytest-cov."""
    if _same_environment(executable, sys.executable):
        return []
    return [Finding("WARN", f"lane {name!r} runs {executable}, not the python running this "
                            f"doctor ({sys.executable}); a package installed in one is not "
                            "seen by the other")]


def _unprobed_lane_note(lane) -> Finding:
    """A lane no python heads names nothing doctor can ask: `uv run` and its
    siblings provision the environment they run in, and asking one would
    provision it to answer. Said out loud, because a lane that printed nothing
    read the same as one probed and found healthy."""
    return Finding("note", f"lane {lane.name!r} runs pytest through `{pytest_head(lane.command)}`, "
                           "which is not a python doctor can ask: interpreter and pytest-cov not "
                           f"probed, the first `{_self()} coverage` will say whether the plugin imports")


def _first_run_failure(spec: LaunchSpec, lane) -> list[Finding]:
    """init's first-run note as a FAIL, or nothing when a stub interpreter
    answered neither the version probe nor the import probe."""
    note = _lane_first_run_note(spec, lane)
    return [Finding("FAIL", note.removeprefix("note: "))] if note else []


def _lane_probe_findings(root: Path, lane) -> list[Finding]:
    """The interpreter and plugin versions a healthy lane resolves to, plus a
    FAIL when its coverage.py predates function regions and a WARN when that
    interpreter is foreign; init's first-run note as a FAIL when
    the interpreter cannot say; a note when no python heads the lane. The
    version report goes first: it imports pytest_cov on its way, so it answers
    the first-run question too, and a healthy lane costs one interpreter start
    instead of two."""
    word = pytest_python(lane.command)
    if word is None:
        return [_unprobed_lane_note(lane)]
    spec = launch_spec(root, lane)
    report = _runner_report(word, spec)
    if report is None:
        return _first_run_failure(spec, lane)
    executable, pytest_version, plugin_version, coverage_version = report
    resolved = Finding("ok", f"lane {lane.name!r}: {word} -> {executable} (pytest {pytest_version}, "
                             f"pytest-cov {plugin_version}, coverage {coverage_version})")
    return [resolved, *_coverage_floor(lane.name, executable, coverage_version),
            *_foreign_interpreter(lane.name, executable)]


def _coverage_floor(name: str, executable: str, version: str) -> tuple[Finding, ...]:
    """The FAIL for a lane whose coverage.py writes no function start lines, with
    the install line spelled for the interpreter that lane runs."""
    from ..coverage_py import REGIONS_FLOOR
    from ..doctor import coverage_floor_gap
    from ..launchers import pip_install

    upgrade = pip_install(executable, f'"coverage>={REGIONS_FLOOR}"', _shell_quote(executable))
    return coverage_floor_gap(name, executable, version, upgrade)


# --- the vitest and jest rows: what node_modules holds ---------------------------------
#
# Read the way Node resolves a package: the lane's directory, then each one
# above it to the filesystem root, the nearest node_modules holding a name
# winning. A .pnp.cjs ends the walk, since Plug'n'Play keeps no node_modules.
# Each package.json goes through `_read_package`, the one reader, and nothing
# here starts a process.


def _node_install(lane_dir: Path, names, root: Path) -> NodeInstall:
    """What node_modules hold for the lane at `lane_dir`, for each of `names`.
    pnpm's symlinks and Windows junctions are followed as Node follows them. A
    package.json that cannot be read is recorded with its reason and its
    package counts as absent, as a nested package.json init cannot read is skipped."""
    from ..doctor import NodeInstall

    here, top = Path(os.path.abspath(lane_dir)), Path(os.path.abspath(root))
    settled: dict = {}
    unreadable, modules = [], []
    pnp = False
    for directory in (here, *here.parents):
        if _is_file(directory / ".pnp.cjs"):
            pnp = True
            break
        unreadable += _settle(directory / "node_modules", names, top, settled, modules)
    in_repo = _up_to(here, top)
    return NodeInstall(pnp, tuple(modules), _found(settled),
                       _nearest_lockfile(_up_to(here, top, to_git=True)),
                       _package_dir(in_repo, top), tuple(unreadable))


def _settle(modules: Path, names, top: Path, settled: dict, read: list) -> list[tuple[str, str]]:
    """Read each name not yet settled whose package.json this node_modules
    holds into `settled`, None when it cannot be read; the unreadable ones
    come back with their reasons. `read` gains each node_modules met."""
    if not _is_dir(modules):
        return []
    read.append(_shown(top, modules))
    problems = []
    for name in names:
        path = modules / name / "package.json"
        if name in settled or not _is_file(path):
            continue
        try:
            settled[name] = _read_package(path, "it")
        except ConfigError as exc:
            settled[name] = None
            problems.append((_shown(top, path), str(exc)))
    return problems


def _found(settled: dict) -> MappingProxyType:
    return MappingProxyType({name: package for name, package in settled.items() if package})


def _up_to(here: Path, top: Path, *, to_git: bool = False) -> list[Path]:
    """The lane's directory and each one above it, up to `top`, or up to the
    enclosing git top when `to_git` is set."""
    chain = [here, *here.parents]
    if top not in chain:
        return [here]
    end = next((d for d in (top, *top.parents)[:MAX_LEVELS]
                if _exists(d / ".git")), top) if to_git else top
    return chain[:chain.index(end) + 1]


def _nearest_lockfile(directories: list[Path]) -> str | None:
    """The lockfile nearest the lane, read in PACKAGE_MANAGERS order within a directory."""
    from ..doctor import PACKAGE_MANAGERS

    return next((name for directory in directories for name in PACKAGE_MANAGERS
                 if _is_file(directory / name)), None)


def _package_dir(directories: list[Path], top: Path) -> str:
    """The repo-relative directory of the package.json nearest the lane, "." for the root."""
    nearest = next((directory for directory in directories
                    if _is_file(directory / "package.json")), top)
    return _shown(top, nearest)


# Words that move a shell to another directory before the next command runs.
_CHANGE_DIR_WORDS = frozenset({"cd", "pushd", "chdir"})


def _changes_dir(command: str) -> bool:
    """Does a `cd` segment come ahead of the command's last one? doctor reads
    node_modules from the lane's cwd, so such a lane gets a note, never a FAIL."""
    heads = [argv[0].lower() if config.SHELL_IS_CMD else argv[0] for argv in shell_segments(command)]
    return any(head in _CHANGE_DIR_WORDS for head in heads[:-1])


def _workspace_meta(packages: PackageMap, package_dir: str) -> tuple[bool, str | None]:
    if package_dir == "." or "" not in packages.packages:
        return False, None
    pkg = packages.packages.get(package_dir)
    return True, (pkg.name if pkg else None)


def _node_findings(root: Path, lane, toolchain: str) -> list[Finding]:
    """A node row's doctor side, read from what node_modules hold for the
    names doctor.NODE_RUNNERS gives the runner: vitest's provider FAIL, the
    install-step FAIL, or one note."""
    from ..doctor import NODE_RUNNERS, provider_findings

    install = _node_install(launch_spec(root, lane).cwd, NODE_RUNNERS[toolchain].packages, root)
    is_ws, name = _workspace_meta(_ACTIVE_PACKAGES.get(), install.package_dir)
    if is_ws:
        install = install._replace(workspace=True, workspace_name=name)
    return list(provider_findings(lane, toolchain, install, _changes_dir(lane.command),
                                  crapkit=_self()))


def _every_lane(lane, found, packages: PackageMap) -> bool:
    """A row that wants every lane spelling its runner."""
    return True


class _FirstRunProbe(NamedTuple):
    """One runner's first-run probe. `wanted(lane, found, packages)` says
    whether a lane that spells the runner has anything to probe;
    `doctor(root, lane)` is what doctor asks of it, as findings, and
    `init(root, lane)` the lines init prints to stderr for it."""
    wanted: Callable
    doctor: Callable
    init: Callable


def _node_probe(toolchain: str) -> _FirstRunProbe:
    """A node runner's row: every lane spelling it, doctor's findings read from
    node_modules, and init's the same lines, each as a note."""
    def doctor(root: Path, lane) -> list[Finding]:
        return _node_findings(root, lane, toolchain)

    def init(root: Path, lane) -> list[str]:
        return [f"note: {finding.text}" for finding in _node_findings(root, lane, toolchain)]

    return _FirstRunProbe(_every_lane, doctor, init)


# The first-run probe of each runner, keyed by the toolchain name doctor's
# per-lane runner line prints. A runner with no row here gets no probe: a new
# runner's check is one row, never a second lane filter. The functions named
# here look up what they call when they run, so a test that replaces
# `_lane_first_run_note` replaces it for both commands.
_FIRST_RUN_PROBES = MappingProxyType({
    "pytest": _FirstRunProbe(_writes_cov, _lane_probe_findings, _pytest_first_run_notes),
    "vitest": _node_probe("vitest"),
    "jest": _node_probe("jest"),
})


def _first_run_probes(lanes, packages: PackageMap) -> list[tuple]:
    """Each lane with the probe its runner's row holds, in lane order. The
    runner is the one doctor's toolchain line names, read once per lane. A row
    runs only where the runner word is spelled, in the command or the
    package.json script it runs, and where the row wants the lane: a runner
    devDependencies alone name, an unknown runner and a runner with no row get
    no probe."""
    picked = []
    for lane in lanes:
        found = _lane_toolchain(lane, packages)
        probe = _FIRST_RUN_PROBES.get(found.name) if found.spelled else None
        if probe is not None and probe.wanted(lane, found, packages):
            picked.append((lane, probe))
    return picked


def _doctor_lane_probes(root: Path, lanes, packages: PackageMap = NO_PACKAGES) -> list[Finding]:
    """init's first-run lane checks, asked again by doctor so a lane that will
    fail its first `crapkit coverage` fails doctor instead. The table
    (_FIRST_RUN_PROBES) picks each lane's probe by the runner the lane spells:
    a pytest lane with --cov gets the pytest-cov probe, and a lane no python
    heads names no python to ask and gets a note saying so. A lane whose
    runner has no row gets nothing."""
    token = _ACTIVE_PACKAGES.set(packages)
    try:
        return [finding for lane, probe in _first_run_probes(lanes, packages)
                for finding in probe.doctor(root, lane)]
    finally:
        _ACTIVE_PACKAGES.reset(token)


# The hint for a lane whose runner is not spelled, or whose runner's row carries
# none: which flags write a junit file is the runner's to say, so only the key
# is named.
_JUNIT_HINT = ("add the runner's junit reporter to the command and a results_artifact "
               "naming the file it writes")


def _doctor_results_artifacts(cfg, packages: PackageMap = NO_PACKAGES) -> list[Finding]:
    """WARN, never FAIL: the lane measures coverage exactly as it did. What it
    cannot do without a results file is feed the two checks that read one, the
    crashed-worker trust check and no-new-failures, and until now nothing said
    they were off (#26)."""
    return [Finding("WARN", f"lane {lane.name!r} declares no results_artifact: the "
                            "crashed-worker check and the no-new-failures check (exit 8) "
                            f"cannot run for it; {_junit_hint(lane, packages)}")
            for lane in cfg.lanes if not lane.results_artifact]


def _junit_hint(lane, packages: PackageMap) -> str:
    """The junit_hint of the runner the lane spells, in its command or the
    package.json script it runs; the generic hint when it spells none, or one
    whose row carries no hint. devDependencies alone name no flags."""
    from ..toolchain import TOOLCHAINS

    found = _lane_toolchain(lane, packages)
    hint = TOOLCHAINS[found.name].junit_hint if found.spelled else None
    return (hint or _JUNIT_HINT).format(name=lane.name)


def _doctor_artifact_litter(cfg) -> list[Finding]:
    """WARN, never FAIL: a lane writing at the repo root still measures what it
    always did. Failing here would break every consumer that adopted crapkit
    before its lanes wrote under .crapkit/, over tree hygiene."""
    from ..doctor import artifact_litter, scope_top_dirs

    return [Finding("WARN", f"lane {item.lane!r} writes {item.path} at the repo root - "
                            f"point it under .crapkit/ (for example .crapkit/cov/{item.lane}/) "
                            "to keep the tree clean")
            for item in artifact_litter(cfg.lanes, scope_top_dirs(cfg.scopes))]


def _doctor_shared_coverage_data(cfg) -> list[Finding]:
    """WARN when lanes whose coverage.py data files one of them deletes and
    combines may run at once. A serial lane deletes the others' files before it
    starts and they are done with them, so max_parallel_lanes = 1 says nothing."""
    from ..doctor import shared_coverage_data, shared_data_words

    if cfg.max_parallel_lanes < 2:
        return []
    return [Finding("WARN", f"{what}, and max_parallel_lanes = {cfg.max_parallel_lanes} can "
                            "start them together, which can fail one lane and leave the run "
                            f"partial; {fix}")
            for what, fix in map(shared_data_words, shared_coverage_data(cfg.lanes))]


def _lizard_version() -> str | None:
    try:
        import lizard
    except ImportError:
        return None
    return getattr(lizard, "version", "?")


# A metadata requirement line naming lizard with no environment marker; group 1
# is its version specifier, empty for bare `lizard`.
_LIZARD_LINE = re.compile(r"^[ \t]*lizard[ \t]*((?:[<>=!~][^;\n]*)?)$",
                          re.IGNORECASE | re.MULTILINE)


def _lizard_requirement() -> str:
    """The lizard requirement the running crapkit's metadata declares, such as
    `lizard==1.24.0`. Bare `lizard` when no crapkit is installed (a source tree)
    or its metadata names no lizard."""
    from importlib.metadata import PackageNotFoundError, requires

    try:
        declared = "\n".join(requires("crapkit") or [])
    except PackageNotFoundError:
        declared = ""
    match = _LIZARD_LINE.search(declared)
    return "lizard" + match.group(1).replace(" ", "") if match else "lizard"


def _lizard_install(requirement: str) -> str:
    """The install line for `requirement` into the python running crapkit. A
    specifier is quoted: unquoted, the shell reads `>` as a redirect."""
    from ..launchers import pip_install

    word = requirement if requirement == "lizard" else f'"{requirement}"'
    return pip_install(sys.executable, word, _shell_quote(sys.executable))


def _doctor_tools() -> list[Finding]:
    """lizard's version, or a FAIL naming the install for the python running
    crapkit. `pip install lizard` landed in whatever environment the shell's pip
    belongs to, and a `uv tool install` of crapkit runs in a venv uv made, which
    holds no pip of its own. Both install the requirement crapkit declares, and an
    exact pin another installed lizard breaks is a WARN: counts move between
    lizard releases. Any other specifier is printed, not judged."""
    requirement = _lizard_requirement()
    version = _lizard_version()
    if version is None:
        return [Finding("FAIL", f"lizard is not importable by the python running crapkit "
                                f"({sys.executable}) - run `{_lizard_install(requirement)}`, "
                                "or reinstall crapkit")]
    pin = re.fullmatch(r"lizard==([^=*,]+)", requirement)
    if pin is None or pin.group(1) == version:
        return [Finding("ok", f"lizard {version}")]
    return [Finding("WARN", f"lizard {version} is installed; this crapkit requires {requirement} "
                            f"- run `{_lizard_install(requirement)}`")]


def _today_utc():
    """Today's date in UTC from the local clock, kept in one helper for tests."""
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).date()


def _doctor_release_age() -> list[Finding]:
    """One INFO finding naming this release's date and age from the build stamp
    and local clock, or [] for a build with no release date."""
    from ..doctor import release_age_finding
    from .parser import _build_identity, _version_number

    _commit, _dirty, _release, released = _build_identity()
    finding = release_age_finding(_version_number(), released, _today_utc())
    return [finding] if finding else []


def _store_path(root: Path) -> Path:
    return root / ".crapkit" / "crap.sqlite"


def _store_if_any(root: Path) -> SnapshotStore | None:
    """The store, or None when this repo has never run inventory. Doctor is the
    one command that must describe a repo with nothing recorded yet."""
    path = _store_path(root)
    return SnapshotStore(path) if path.is_file() else None


def _newest_coverage_run(store: SnapshotStore) -> dict | None:
    runs = [r for r in store.list_runs() if r["kind"] == "coverage"]
    return runs[-1] if runs else None


def _doctor_unmeasured(root: Path, cfg, files: list[str]) -> list[Finding]:
    """WARN, never FAIL: a directory whose functions are all untested while its
    tests exist is a lane that runs without measuring the code it covers.

    The store does the grouping. This used to build a hundred thousand
    sixteen-field rows to read three fields off each of them, then filter the
    coverage_optional scopes back out after reading them.
    """
    from ..doctor import unmeasured_directories

    try:
        store = _store_if_any(root)
        run = _newest_coverage_run(store) if store else None
        if run is None:
            return []
        counts = store.count_by_path(run["id"], flag="untested",
                                     skip_scopes=cfg.coverage_optional_scopes)
    except (StoreFault, sqlite3.Error, OSError) as exc:
        return [Finding("WARN", f".crapkit/crap.sqlite cannot be opened ({exc}); doctor skipped "
                                "store checks - restore or remove .crapkit/crap.sqlite, then "
                                f"run `{_self()} coverage`")]
    return [Finding("WARN", f"{g.directory}: {g.functions} function(s) all flagged untested "
                            f"while {g.example_test} exists - tests exist but no lane "
                            "measures them")
            for g in unmeasured_directories(counts, files)]


def _doctor_unread(root: Path, cfg, files: list[str]) -> list[Finding]:
    """WARN, never FAIL: each file the newest coverage run could not read and no
    reader can read now. The commit gate refuses it once staged, so the user
    meets it here and not at a refused commit. A file the run scored a
    function in was read, so only the files it scored nothing in are read
    again, and a file fixed since then is no longer named."""
    from ..merge import UNREAD_ADVICE

    scored = _newest_scored_paths(root)
    if scored is None:
        return []
    unread = _unread_now(root, sorted(_scoped_files(root, cfg, files) - scored))
    return [Finding("WARN", f"{path} could not be read, so the commit gate refuses it when "
                            f"staged: {why}; {UNREAD_ADVICE}")
            for path, why in sorted(unread.items())]


def _newest_scored_paths(root: Path) -> set[str] | None:
    """The paths the newest coverage run scored a function in; None with no such run."""
    try:
        store = _store_if_any(root)
        run = _newest_coverage_run(store) if store else None
        if run is None:
            return None
        return {path for path, *_ in store.count_by_path(run["id"], flag="untested")}
    except (StoreFault, sqlite3.Error, OSError):
        return None


def _scoped_files(root: Path, cfg, files: list[str]) -> set[str]:
    return {f for scoped in _scan(root, files, cfg).by_scope.values() for f in scoped}


def _unread_now(root: Path, paths: list[str]) -> dict[str, str]:
    """{path: the reader's reason} for each of `paths` no reader can read."""
    from ..analyze import analyze_source, read_source, unread_reasons

    present = [p for p in paths if (root / p).is_file()]
    return unread_reasons({p: analyze_source(p, read_source(str(root / p)), note=False)
                           for p in present})


def _hook_modes(root: Path) -> dict[str, str]:
    """Index modes of the files the repo's `core.hooksPath` points at.

    Empty when no hooks path is configured, when it points outside the worktree
    (an absolute path is a legitimate setup, and `git ls-files` refuses it with
    exit 128), and when nothing under it is tracked — the local `.git/hooks`
    route commits no files, so there is no bit to be wrong.
    """
    from ..errors import GitError
    from ..gitio import config_value, index_modes

    hooks_path = config_value(root, "core.hooksPath")
    if not hooks_path:
        return {}
    try:
        return index_modes(root, hooks_path)
    except GitError:
        return {}


def _doctor_hook_modes(root: Path) -> list[Finding]:
    """WARN, never FAIL: on Windows the bit is unreadable from the filesystem and
    the hook still runs, so a Windows author must not be blocked by it. On Linux
    and macOS git skips a 100644 hook without a word, which is how crapkit's own
    contributor gate armed nothing. The fix command quotes the path the way the
    reader's shell needs it, so a hooks directory with a space stays one path."""
    from ..doctor import non_executable_hooks

    return [Finding("WARN", f"{path} is not executable in the index - core.hooksPath "
                            "is set, so Unix clones silently skip it; fix with "
                            f"`git update-index --chmod=+x {shell_arg(path)}` and commit")
            for path in non_executable_hooks(_hook_modes(root))]


# The byte-order marks a Windows editor or shell puts in front of a script, and
# how the warning names each. git execs the file as-is, and no kernel or sh
# reads `\xef\xbb\xbf#!/bin/sh` as a shebang.
_LEADING_MARKS = (
    (b"\xef\xbb\xbf", "a UTF-8 byte-order mark (ef bb bf)"),
    (b"\xff\xfe", "a UTF-16 byte-order mark (ff fe, the PowerShell 5.1 Out-File default)"),
    (b"\xfe\xff", "a UTF-16 byte-order mark (fe ff)"),
)


def _hook_file(root: Path) -> str | None:
    """The pre-commit hook git would spawn for this checkout, spelled the way git
    spells it: under `core.hooksPath` when that is set, else the admin
    directory's `hooks/`, so a linked worktree lands on the right one. None
    outside a repository."""
    try:
        return _git(root, "rev-parse", "--git-path", "hooks/pre-commit").strip() or None
    except GitError:
        return None


def _leading_mark(path: Path) -> str | None:
    """What the file opens with when that is a byte-order mark, else None; a
    hook that is not there is not a finding."""
    try:
        head = path.read_bytes()[:3]
    except OSError:
        return None
    return next((what for sign, what in _LEADING_MARKS if head.startswith(sign)), None)


def _doctor_hook_encoding(root: Path) -> list[Finding]:
    """WARN on a pre-commit hook whose first bytes git cannot spawn.

    A Windows author who wrote the hook with `Out-File` got a BOM (or UTF-16)
    in front of the shebang, git said `cannot spawn .git/hooks/pre-commit` at
    the first commit and refused it without running the gate (git 2.43 for
    Windows), and doctor had passed the file. WARN, not FAIL: the config is
    fine, the file beside it is not.
    """
    named = _hook_file(root)
    mark = _leading_mark(root / named) if named else None
    if mark is None:
        return []
    return [Finding("WARN", f"{named} starts with {mark}, which git cannot spawn; rewrite "
                            "it as ASCII (PowerShell: Set-Content -Encoding ascii)")]


_CG_SIGNATURE = b"CGPH"
_BLOOM_CHUNK = b"BIDX"  # the changed-path Bloom filter index


def _object_info_dir(root: Path) -> Path | None:
    """Where the commit-graph lives, or None when there is no repository here.

    gitio finds the git directory the way git does — walking up to the first
    ancestor holding a .git, following a `gitdir:` pointer relative to its
    holder, and reading `commondir` so a linked worktree lands on the object
    store it shares. A private copy here looked at `root/.git` alone, so under a
    crapkit root one directory below the repo top it named a path that does not
    exist and the check went silent.
    """
    gitdir = _git_dir(root)
    return _common_dir(gitdir) / "objects" / "info" if gitdir else None


def _graph_files(info: Path | None) -> list[Path]:
    """Every commit-graph layer this repo has: the single file, or the layers a
    chain file names. `git maintenance` writes the chain, `gc` writes the file.
    No object store (no repository) means no layers."""
    if info is None:
        return []
    chain = info / "commit-graphs" / "commit-graph-chain"
    if not chain.is_file():
        single = info / "commit-graph"
        return [single] if single.is_file() else []
    return [info / "commit-graphs" / f"graph-{line}.graph"
            for line in chain.read_text(encoding="utf-8").split()]


def _graph_chunks(path: Path) -> frozenset | None:
    """The chunk ids one commit-graph declares, or None when it declares none we
    can trust. The header is signature, version, hash version, chunk count, base
    count; then a 12-byte table entry per chunk plus a terminator. The chunk
    bodies are never read, so this is one short read per layer.
    """
    try:
        with path.open("rb") as fh:
            head = fh.read(8)
            if len(head) < 8 or head[:4] != _CG_SIGNATURE:
                return None
            toc = fh.read((head[6] + 1) * 12)
    except OSError:
        return None
    return frozenset(toc[i:i + 4] for i in range(0, len(toc), 12))


def _bloomless_graphs(root: Path) -> list[Path]:
    """Commit-graph layers written without changed-path Bloom filters."""
    layers = [(path, _graph_chunks(path)) for path in _graph_files(_object_info_dir(root))]
    return [path for path, chunks in layers if chunks and _BLOOM_CHUNK not in chunks]


def _doctor_commit_graph(root: Path) -> list[Finding]:
    """WARN, never FAIL: a commit-graph carrying no changed-path Bloom filters.

    Every per-file history walk crapkit makes — churn, `brief`,
    `explain --history` — asks git which commits touched one path, and without
    the filters git opens every tree along the way: 1,147 ms against 194 ms on
    the flagship consumer's 72,470 commits. A repo with NO commit-graph is left
    alone; there is no shape to fix, and git decides when a history wants one.
    """
    if not _bloomless_graphs(root):
        return []
    return [Finding("WARN", "the commit-graph carries no changed-path Bloom filters, so every "
                            "per-file history walk (churn, brief, explain --history) opens "
                            "every tree it passes - fix with `git commit-graph write "
                            "--reachable --changed-paths`")]


_UTF8_NAMES = frozenset({"utf-8", "utf8"})


def _doctor_commit_encoding(root: Path) -> list[Finding]:
    """A note, never a failure: i18n.commitEncoding only labels a commit, it
    does not convert what the client typed. Git for Windows passes a message
    and a name as UTF-8, so under ISO-8859-1 git stores UTF-8 bytes labelled
    Latin-1, and every reader that asks for UTF-8, crapkit included, gets
    `José` back as `JosÃ©`: one author counted twice in churn."""
    from ..gitio import config_value

    value = config_value(root, "i18n.commitEncoding")
    if not value or value.lower() in _UTF8_NAMES:
        return []
    return [Finding("note", f"i18n.commitEncoding is {value}: git labels each new commit "
                            f"{value} and crapkit reads commits back as UTF-8, so a name or "
                            "subject a client wrote in UTF-8 (Git for Windows does) comes out "
                            f"garbled, its accented letters read as {value} characters, in "
                            "churn and history; unset it (git config --unset "
                            f"i18n.commitEncoding) unless this repo's clients write {value}")]


def _doctor_container(cfg) -> list[Finding]:
    """A pytest lane `crapkit coverage` refuses in this container (WARN)."""
    from ..doctor import container_lane_findings
    from ..lane_command import container_marker

    marker = container_marker(os.environ, Path("/.dockerenv").exists())
    return list(container_lane_findings(cfg.lanes, marker))


def _text_at(path: Path) -> str:
    from ..repotext import lenient

    try:
        return lenient(path.read_bytes())
    except OSError:
        return ""


def _doctor_trace_replaced(root: Path, cfg, files: list[str]) -> list[Finding]:
    """A coverage.py lane whose test installs a trace function and never saves
    the old one with gettrace (WARN). Each tracked test file is read once."""
    from ..doctor import trace_replacements

    return list(trace_replacements(cfg.lanes, files, lambda path: _text_at(root / path)))


def _hooks_path_setting(root: Path) -> tuple[str, str]:
    """(scope, value) of core.hooksPath, or ("", "") when unset."""
    try:
        answer = _git(root, "config", "--show-scope", "--get", "core.hooksPath")
    except GitError:
        return "", ""
    scope, _, value = answer.strip().partition("\t")
    return scope, value


def _absolute(root: Path, *rev_parse: str) -> Path:
    return Path(_git(root, "rev-parse", "--path-format=absolute", *rev_parse).strip()).resolve()


def _shown(top: Path, path: Path) -> str:
    """A path as a reader types it at the git top: relative when it sits under
    the top, which is also how git reads a relative core.hooksPath."""
    try:
        return path.relative_to(top).as_posix()
    except ValueError:
        return path.as_posix()


def _husky_delegate(effective: Path) -> Path:
    """husky 9 points core.hooksPath at .husky/_, and its stub there runs
    .husky/pre-commit, the file a user edits. Any other hook is its own."""
    return effective.parent.parent / effective.name if effective.parent.name == "_" else effective


def _hook_route(root: Path, top: Path):
    """The pre-commit file git spawns here, what it and husky's delegate say,
    and the core.hooksPath setting behind it. Raises GitError outside a
    repository."""
    from ..doctor import HookRoute

    effective = _absolute(root, "--git-path", "hooks/pre-commit")
    edit = _husky_delegate(effective)
    text = _text_at(effective) + (_text_at(edit) if edit != effective else "")
    return HookRoute(_shown(top, effective), text, _shown(top, edit), *_hooks_path_setting(root))


def _tracked_hooks(top: Path) -> list[str]:
    """Every committed file named pre-commit, as paths from the top."""
    listed = _git(top, "ls-files", "-z", "--", ":(glob)**/pre-commit")
    return [path for path in listed.split("\0") if path]


def _gate_hooks(root: Path, top: Path) -> tuple:
    """The repo's own .git/hooks/pre-commit and every committed pre-commit,
    each with the git config line that points git at its directory."""
    from ..doctor import GateHook

    default = _absolute(root, "--git-common-dir") / "hooks" / "pre-commit"
    local = GateHook(_shown(top, default), _text_at(default),
                     f"git config --local core.hooksPath {_shell_quote(_shown(top, default.parent))}")
    return (local, *(GateHook(path, _text_at(top / path),
                              f"git config core.hooksPath {_shell_quote(posixpath.dirname(path) or '.')}")
                     for path in _tracked_hooks(top)))


def _doctor_silent_gates(root: Path) -> list[Finding]:
    """A gate that is set up and never judges anything (WARN): a crapkit hook
    git is not sent to, and a pre-commit config naming the gate that nothing
    installed. pre-commit run in CI is a gate: outside a commit, with nothing
    staged, the hook judges every tracked file."""
    from ..doctor import skipped_gates

    try:
        top = _absolute(root, "--show-toplevel")
        route, hooks = _hook_route(root, top), _gate_hooks(root, top)
    except GitError:
        return []
    precommit = _text_at(top / ".pre-commit-config.yaml")
    return list(skipped_gates(route, hooks, framework="crapkit-gate" in precommit))


def _merge_attribute(root: Path, path: str) -> str:
    """The value of the merge attribute git gives `path`, "unspecified" when
    none. Raises GitError outside a repository."""
    answer = _git(root, "check-attr", "merge", "--", path)
    return answer.strip().rpartition(": ")[2] or "unspecified"


def _doctor_merge_driver(root: Path, cfg) -> list[Finding]:
    """The marks file routed to a merge driver this clone never defined (WARN)."""
    from ..doctor import undefined_merge_driver
    from ..gitio import config_value

    try:
        driver = _merge_attribute(root, cfg.ratchet_file)
    except GitError:
        return []
    return list(undefined_merge_driver(cfg.ratchet_file, driver,
                                       config_value(root, f"merge.{driver}.driver")))


def _doctor_marks_stamp(root: Path, cfg) -> list[Finding]:
    """The marks file verify refuses for its metric stamp. Right after an
    upgrade that moves the analysis version, verify exits 3 before any lane
    runs, and doctor said `no problems found`.

    Marks an older metric stamped WARN: the upgrade guide runs doctor first
    and resolves its failures before it measures, reviews and re-seeds, so a
    FAIL stopped the guide at its first step and sent the user to re-seed
    before the review. Marks a newer crapkit or lizard stamped FAIL, since
    only an upgrade of this install clears them, and so does a marks file
    crapkit cannot read, which stops verify too."""
    from ..ratchetfile import RatchetFile
    from .verifying import verify_stamp_conflict

    try:
        marks = RatchetFile.read(root / cfg.ratchet_file)
        conflict = verify_stamp_conflict(marks, cfg)
    except (ToolError, ConfigError) as exc:
        return [Finding("FAIL", str(exc))]
    if not (conflict and conflict.refuses):
        return []
    level = "FAIL" if conflict.newer else "WARN"
    refusal = conflict.refusal(cfg.ratchet_file)
    return [Finding(level, f"`{_self()} verify` refuses {cfg.ratchet_file} at exit 3: {refusal}")]


def _doctor_findings(root: Path, cfg, raw: dict, files: list[str],
                     show_files: bool, packages: PackageMap, shown) -> list[Finding]:
    """Every finding. `shown` is the config whose lanes doctor lints and lists,
    key lint included, cfg itself unless --visible-only; scope coverage and the
    declared outputs still read every lane of cfg."""
    named = [f for f in files if readable(f)]
    return (_doctor_keys(raw, shown)
            + _doctor_scopes(root, cfg, files, show_files)
            + _doctor_held_out_scopes(shown)
            + _doctor_path_names(cfg, raw, files)
            + _doctor_lanes(root, shown, packages)
            + _doctor_runners(shown, packages)
            + _doctor_cc_only_readers(root, cfg)
            + _doctor_subprocess_coverage(root, shown, named)
            + _doctor_inputs(root, shown.lanes)
            + _doctor_stamps(root, shown.lanes, cfg.lanes)
            + _doctor_artifact_litter(shown)
            + _doctor_shared_coverage_data(shown)
            + _doctor_trace_replaced(root, shown, named)
            + _doctor_hook_modes(root)
            + _doctor_hook_encoding(root)
            + _doctor_commit_graph(root)
            + _doctor_commit_encoding(root)
            + _doctor_container(shown)
            + _doctor_silent_gates(root)
            + _doctor_merge_driver(root, cfg)
            + _doctor_marks_stamp(root, cfg)
            + _doctor_launchers()
            + _doctor_tools()
            + _doctor_release_age()
            + _doctor_scoped_tests(shown, named)
            + _doctor_unmeasured(root, cfg, named)
            + _doctor_unread(root, cfg, named))


_COVERAGE_VERSION_MARKER = "CRAPKIT_COVERAGE_VERSION "
_COVERAGE_VERSION_PROBE = (
    '-c "import coverage; '
    f"print('{_COVERAGE_VERSION_MARKER}' + coverage.__version__)\""
)


def _coverage_version_line(report: str) -> str | None:
    line = next((line[len(_COVERAGE_VERSION_MARKER):].strip() for line in report.splitlines()
                 if line.startswith(_COVERAGE_VERSION_MARKER)), "")
    return line or None


@lru_cache(maxsize=None)
def _coverage_only_version(word: str, spec: LaunchSpec) -> str | None:
    """coverage.py's version from `word` without importing pytest_cov, for a
    `python -m coverage` lane that never runs pytest-cov."""
    from tempfile import TemporaryFile
    from ..procs import run_bounded
    from ..repotext import lenient

    try:
        with TemporaryFile() as output:
            code = run_bounded(f"{_shell_quote(word)} {_COVERAGE_VERSION_PROBE}",
                               _PROBE_TIMEOUT_SECONDS, stream=output,
                               **spec.popen_kwargs({"PYTHONIOENCODING": "utf-8"}))
            output.seek(0)
            report = lenient(output.read())
    except OSError:
        return None
    return _coverage_version_line(report) if code == 0 else None


def _is_coverage_step(step) -> bool:
    return bool(step.words) and is_python(step.words[0]) and "coverage" in step.words[1:]


def _coverage_python(command: str) -> str | None:
    """The python heading the pytest or coverage step of `command`, or None."""
    word = pytest_python(command)
    if word is not None:
        return word
    return next((step.words[0] for step in command_steps(command).steps if _is_coverage_step(step)), None)


def _probed_coverage_version(word: str, spec: LaunchSpec, command: str) -> str | None:
    if pytest_python(command) is not None:
        report = _runner_report(word, spec)
        if report is not None:
            return report[3]
        if "--cov" in command:
            return None
    return _coverage_only_version(word, spec)


def _lane_coverage_version(root: Path, lane) -> str | None:
    """Installed coverage.py version for a python-headed lane, reusing
    `_runner_report`'s cache when pytest runs and probing coverage directly
    only for lanes without `--cov`."""
    word = _coverage_python(lane.command)
    spec = launch_spec(root, lane) if word is not None else None
    if spec is None or not _is_dir(spec.cwd):
        return None
    return _probed_coverage_version(word, spec, lane.command)


def _doctor_subprocess_coverage(root: Path, cfg, files: list[str]) -> list[Finding]:
    """A coverage.py lane whose tests start a Python child coverage cannot see
    (WARN). The lane's coverage settings are read first, and the tracked test
    files only when those name no subprocess patch or installed coverage
    predates 7.10.6."""
    from ..doctor import subprocess_coverage_gaps

    return list(subprocess_coverage_gaps(cfg.lanes, cfg.scope_paths, files, partial(_bytes_or_none, root),
                                         coverage_version=partial(_lane_coverage_version, root)))


def _bytes_or_none(root: Path, path: str) -> bytes | None:
    """A repo-relative file's bytes, None when it cannot be opened."""
    try:
        return (root / path).read_bytes()
    except OSError:
        return None


def _written_globs(raw: dict, cfg) -> tuple[tuple[str, str], ...]:
    """Each [exclude] glob as crapkit.toml holds it, paired with the glob the
    loader reads, leaving out init's default set: those guard trees a repo may
    never track, and matching nothing is them doing their job."""
    from ..scaffold import DEFAULT_EXCLUDES

    written = raw.get("exclude", {}).get("globs", ())
    return tuple((glob, read) for glob, read in zip(written, cfg.exclude_globs)
                 if read not in DEFAULT_EXCLUDES)


def _doctor_path_names(cfg, raw: dict, files: list[str]) -> list[Finding]:
    """An [exclude] glob that matches no tracked file, and a tracked name
    holding `\\` (both WARN)."""
    from ..doctor import backslash_names, unmatched_globs

    return [*unmatched_globs(_written_globs(raw, cfg), files), *backslash_names(files)]


def _doctor_inputs(root: Path, lanes) -> list[Finding]:
    """A lane `inputs` entry that matches no file git sees (FAIL). One git read
    narrowed to the entries, and none when no lane declares inputs."""
    from ..doctor import unmatched_inputs
    from ..lane_changes import visible_paths

    entries = sorted({entry for lane in lanes for entry in lane.inputs})
    return list(unmatched_inputs(lanes, visible_paths(root, entries)))


def _doctor_scoped_tests(cfg, files: list[str]) -> list[Finding]:
    """The scope a lane measures with no template (WARN), and the {files}
    template on a scope that holds no test file (FAIL), in [crapkit.scoped_tests]
    and [crapkit.step_coverage] alike. A scope with no step_coverage template
    gets no WARN: that mode is off unless written."""
    from ..doctor import files_template_gaps, scoped_test_gaps

    return (list(scoped_test_gaps(cfg.lanes, cfg.scoped_tests))
            + list(files_template_gaps(cfg.scoped_tests, cfg.scope_paths, files))
            + list(files_template_gaps(cfg.step_coverage, cfg.scope_paths, files,
                                       "step_coverage", "crapkit step-coverage")))


def _at_level(findings: list[Finding], level: str) -> list[str]:
    return [f.text for f in findings if f.level == level]


def _version_report() -> dict:
    import platform

    return {"crapkit": __version__, "lizard": _lizard_version(),
            "python": platform.python_version()}


def _store_report(root: Path) -> dict:
    path = _store_path(root)
    try:
        present = path.is_file()
        size = path.stat().st_size if present else 0
    except OSError:
        present, size = False, 0
    return {"path": ".crapkit/crap.sqlite", "present": present, "size_bytes": size}


def _newest_run_report(root: Path, held_out: bool = True) -> dict | None:
    try:
        store = _store_if_any(root)
        runs = store.list_runs(held_out=held_out) if store else []
    except (StoreFault, sqlite3.Error, OSError):
        return None
    if not runs:
        return None
    return {"id": runs[-1]["id"], "kind": runs[-1]["kind"],
            "verdict_ok": runs[-1]["verdict_ok"]}


def _lane_report(root: Path, lane, stamps, packages: PackageMap = NO_PACKAGES) -> dict:
    """One `lanes[]` item of doctor --json. With no package map the toolchain
    is read from the lane's command alone."""
    from ..lanes import lane_seconds

    stamp = stamps.entry(lane.artifact)
    found = _lane_toolchain(lane, packages)
    return {"artifact": lane.artifact,
            "artifact_present": _is_file(root / lane.artifact),
            "commit": stamp.get("commit"),
            "name": lane.name,
            "refusal": _lane_refusal(lane, stamps),
            "seconds": lane_seconds(root, stamps.raw, lane),
            "toolchain": {"name": found.name, "source": found.source}}


def _lane_reports(root: Path, cfg, packages: PackageMap) -> list[dict]:
    from ..lane_stamps import read

    stamps = read(root)
    return [_lane_report(root, lane, stamps, packages) for lane in cfg.lanes]


def _lane_refusal(lane, stamps) -> str | None:
    """Why --reuse-artifacts refuses the lane's artifact, or None when it would
    score it. It is the question reuse itself asks (lane_stamps.Stamps.refusal),
    so both give one answer for a leftover, touched or not, and for an artifact
    whose record crapkit cannot read. An artifact on disk used to read as the
    lane's healthy output even when its last attempt wrote nothing."""
    cause = stamps.refusal(lane.artifact).cause(lane.artifact)
    if not cause:
        return None
    return f"{cause}; --reuse-artifacts will not score it until a run of the lane writes it again"


def _unreadable_stamp_note(key: str, writers: dict[str, str]) -> str:
    """`writers` maps each declared lane's artifact to the lane's name. A run
    merges its stamps over the file and rewrites only the keys its lanes own,
    so an entry no lane declares stays until someone deletes it."""
    writer = writers.get(key)
    fix = (f"lane {writer!r} replaces it on its next successful run, or delete the entry"
           if writer else "no declared lane writes this key, so delete the entry")
    from ..lane_stamps import STAMPS_FILE

    return (f"{STAMPS_FILE}: the entry for {key!r} is not an object, so crapkit "
            f"reads it as no stamp (no commit, no duration) and `--reuse-artifacts` refuses the "
            f"lane while it stands; {fix}")


def _doctor_stamps(root: Path, lanes, declared=()) -> list[Finding]:
    """WARN, never FAIL: every reader already takes a mangled entry, or a file
    it cannot read, as no stamp. Named anyway, because the file is hand-edited
    and the reader has to find the line doctor skipped. A refused leftover is a
    WARN too: the lane's next run clears it. An entry a `declared` lane left
    out of `lanes` writes is neither named nor called orphaned."""
    from ..lane_stamps import read

    stamps = read(root)
    if stamps.unreadable:
        return [Finding("WARN", _unreadable_stamps_file_note(stamps.unreadable))]
    writers = {lane.artifact: lane.name for lane in lanes}
    unseen = {lane.artifact for lane in declared} - writers.keys()
    mangled = [Finding("WARN", _unreadable_stamp_note(key, writers)) for key in stamps.mangled()
               if key not in unseen]
    return mangled + _refusal_findings(lanes, stamps)


def _refusal_findings(lanes, stamps) -> list[Finding]:
    """One WARN per lane whose artifact --reuse-artifacts refuses."""
    refusals = ((lane, _lane_refusal(lane, stamps)) for lane in lanes)
    return [Finding("WARN", f"lane {lane.name!r}: {refusal}") for lane, refusal in refusals
            if refusal]


def _unreadable_stamps_file_note(fault: str) -> str:
    from ..lane_stamps import STAMPS_FILE

    return (f"{STAMPS_FILE} cannot be read ({fault}), so crapkit reads it as no stamps: "
            "--reuse-unchanged reruns every lane and --reuse-artifacts refuses every lane's "
            "artifact, since it cannot tell a failed attempt's leftover; the next lane run "
            "writes the file again, or delete it")


def _doctor_report(root: Path, cfg, findings: list[Finding], packages: PackageMap,
                   held_out: bool = True) -> dict:
    """Everything a wrapper needs to tell lane rot from a stale artifact without
    parsing prose: versions, store, newest run, per-lane stamps, findings."""
    from ..analyze import ANALYSIS_VERSIONS
    from ..coverage_format import READER_VERSIONS

    return {"analysis_version": {"languages": dict(ANALYSIS_VERSIONS),
                                 "readers": dict(READER_VERSIONS)},
            "lanes": _lane_reports(root, cfg, packages),
            "newest_run": _newest_run_report(root, held_out),
            "problems": _at_level(findings, "FAIL"),
            "resources": _resource_policy(cfg),
            "store": _store_report(root),
            "versions": _version_report(),
            "warnings": _at_level(findings, "WARN")}


def _resource_policy(cfg) -> dict:
    from ..resources import resource_status
    return {**resource_status(analysis_workers=cfg.analysis_workers,
                              worker_budget=cfg.analysis_worker_budget),
            "log_max_bytes": cfg.log_max_bytes,
            # Deprecated: crapkit applies no test evidence retention; its
            # development runner does. Zero disables a limit, and none applies.
            "test_retention_days": 0,
            "test_retention_count": 0}


def _doctor_verdict(findings: list[Finding]) -> str:
    """The closing line, with the WARN count: a container's lane WARN closed
    on a bare "no problems found", the one line a skimming reader reads."""
    problems, warnings = len(_at_level(findings, "FAIL")), len(_at_level(findings, "WARN"))
    verdict = f"doctor: {problems} problem(s)" if problems else "doctor: no problems found"
    if not warnings:
        return verdict
    return f"{verdict}, {warnings} warning{'s' if warnings > 1 else ''} above"


def _print_findings(findings: list[Finding]) -> None:
    for f in findings:
        print(f"{f.level:<4} {f.text}" if f.level else f.text)
    print(_doctor_verdict(findings))


def _emit_doctor(root: Path, cfg, findings: list[Finding], as_json: bool,
                 packages: PackageMap, held_out: bool = True) -> None:
    if as_json:
        _print_json(_doctor_report(root, cfg, findings, packages, held_out))
        return
    policy = _resource_policy(cfg)
    print(f"resources: up to {policy['pool_worker_limit']} analysis worker(s) per pool, "
          f"{policy['shared_pool_limit']} shared slot(s); "
          f"lane log limit {policy['log_max_bytes']} bytes per file")
    _print_findings(findings)


def _lane_durations(root: Path, cfg) -> tuple[tuple[float, ...], tuple[str, ...]]:
    """The durations on disk, and the names of the lanes that left none. A lane
    with no cost signal is named, never summed as 0 and never dropped unsaid. Each lane's
    cost is read the way the start order reads it (lanes.lane_seconds)."""
    from ..lanes import lane_seconds, read_stamps

    stamps = read_stamps(root)
    known, unknown = [], []
    for lane in cfg.lanes:
        seconds = lane_seconds(root, stamps, lane)
        if seconds is None:
            unknown.append(lane.name)
        else:
            known.append(seconds)
    return tuple(known), tuple(unknown)


def _doctor_tune(root: Path, cfg, declared=()) -> int:
    """Advisory only: knob lines from this machine's cpu count and whatever lane
    durations are already on disk. Nothing is written and nothing is executed."""
    from ..doctor import shared_coverage_data, suggest_knobs, tune_lines
    from ..resources import available_cpus

    for finding in _doctor_stamps(root, cfg.lanes, declared):
        print(f"{finding.level} {finding.text}", file=sys.stderr)
    cpus, _ = available_cpus()
    knobs = suggest_knobs(cpus=cpus, lanes=len(cfg.lanes), shared=shared_coverage_data(cfg.lanes))
    durations, unmeasured = _lane_durations(root, cfg)
    for line in tune_lines(cpus=cpus, knobs=knobs, durations=durations, unmeasured=unmeasured):
        print(line)
    return 0


def _plugin_json(path: Path) -> dict | None:
    """One JSON object off an installed plugin, or None.

    Missing, unreadable, half-written and not an object all read the same,
    because doctor's job here is to name the file rather than to raise inside
    it. A plugin cache is written by an installer this process does not
    control.

    Read the way Claude Code reads it, since that is the reader this check
    answers for: a byte that is not UTF-8 as U+FFFD, and a byte-order mark as
    the JSON error it is to Node (`claude plugin validate` refuses one). A
    strict read called a manifest Claude Code loads missing.
    """
    import json

    from ..repotext import plain_utf8

    try:
        value = json.loads(plain_utf8(path.read_bytes()))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _hook_handlers(hooks: dict) -> list[dict]:
    """Every command handler in a hooks.json, flat across events and matchers."""
    return [handler for event in hooks.get("hooks", {}).values()
            for matcher in event for handler in matcher.get("hooks", [])]


def _handler_words(handler: dict) -> list[str]:
    """The words one handler starts: its `args` in exec form, else its
    `command` split the way the shell that runs a shell-form hook splits it.
    Raises ValueError on a shape no harness could run."""
    import shlex

    words = handler["args"] if "args" in handler else shlex.split(handler.get("command", ""))
    if not isinstance(words, list) or any(not isinstance(word, str) for word in words):
        raise ValueError("hook args must be a list of strings")
    return words


def _named_protocol(handler: dict) -> str | None:
    """The `--protocol` value one handler spawns crapkit with, or None.

    Read off `args` in exec form and off the command string in shell form,
    spelled `--protocol N` or `--protocol=N` as argparse takes either. Paired
    off the word list rather than indexed past the flag: a handler whose words
    end at `--protocol` is malformed, and reading it must not raise.
    """
    words = _handler_words(handler)
    inline = next((word.partition("=")[2] for word in words if word.startswith("--protocol=")), None)
    return inline or dict(zip(words, words[1:])).get("--protocol")


def _exec_form(root: Path) -> bool:
    """Does any of the plugin's hooks pass `args`? Only those reach crapkit
    through a field Claude Code below 2.1.139 drops."""
    hooks = _plugin_json(root / "hooks" / "hooks.json")
    try:
        return any("args" in handler for handler in _hook_handlers(hooks))
    except (AttributeError, TypeError):
        return False


def _hook_protocols(root: Path) -> tuple[str, ...] | None:
    """Every protocol the plugin's hooks name, or None for unreadable hooks.
    The empty tuple is the third state: a hooks file naming no protocol,
    which argparse defaults to the supported one."""
    hooks = _plugin_json(root / "hooks" / "hooks.json")
    if not isinstance(hooks, dict):
        return None
    try:
        named = [_named_protocol(handler) for handler in _hook_handlers(hooks)]
    except (AttributeError, TypeError, ValueError):
        return None
    return tuple(dict.fromkeys(p for p in named if p is not None))


_CLAUDE_MANIFEST = ".claude-plugin/plugin.json"
_CODEX_MANIFEST = ".codex-plugin/plugin.json"


def _manifest_value(path: Path, field: str) -> str | None:
    manifest = _plugin_json(path)
    return manifest.get(field) if isinstance(manifest, dict) else None


def _version_from(path: Path) -> str | None:
    """The manifest's version when it is a string, else None."""
    version = _manifest_value(path, "version")
    return version if isinstance(version, str) and version else None


def _fault_from(path: Path) -> str:
    """Why a manifest gives no version: missing, not-an-object, or unversioned."""
    if not path.is_file():
        return "missing"
    return "unversioned" if isinstance(_plugin_json(path), dict) else "not-an-object"


def _manifest_field(root: Path, field: str) -> str | None:
    return _manifest_value(root / _CLAUDE_MANIFEST, field)


def _manifest_version(root: Path) -> str | None:
    """The manifest's version when it is a string, else None: a number or a
    list there ranks no install and matches no CLI, and ranking by it raised."""
    path = root / _CLAUDE_MANIFEST
    if not path.is_file() and (root / _CODEX_MANIFEST).is_file():
        path = root / _CODEX_MANIFEST
    return _version_from(path)


def _manifest_fault(root: Path) -> str:
    """Why the manifest gives no version, in doctor.plugin_handshake's words:
    no file, a file that is not a JSON object, or an object with no version."""
    return _fault_from(root / _CLAUDE_MANIFEST)


def _protocols_from_hooks(hooks: dict) -> tuple[str, ...] | None:
    """Named `--protocol` values from a hooks dict, or None when malformed."""
    try:
        named = [_named_protocol(handler) for handler in _hook_handlers(hooks)]
    except (AttributeError, TypeError, ValueError):
        return None
    return tuple(p for p in named if p is not None)


def _codex_hook_protocols(root: Path) -> tuple[str, ...] | None:
    """Protocols named by inline hooks in `.codex-plugin/plugin.json`, or None if malformed."""
    manifest = _plugin_json(root / _CODEX_MANIFEST)
    if not isinstance(manifest, dict) or "hooks" not in manifest:
        return ()
    hooks = manifest["hooks"]
    return _protocols_from_hooks(hooks) if isinstance(hooks, dict) else None


# Claude Code keeps an install at <config>/plugins/cache/<marketplace>/<plugin>/
# <version>/. From any directory an operator would name, stepping into `plugins`
# and `cache` when they exist puts the manifest at most three levels down. The
# marketplace clones beside the cache are sources, not the plugin Claude Code
# runs, and the other vendors' plugins sharing the cache are never the answer.
_LAYOUT_HOPS = ("plugins", "cache")
_CACHE_DEPTHS = ("*", "*/*", "*/*/*")


def _cache_under(under: Path) -> Path:
    """`under`, stepped into Claude Code's plugin cache when it sits above one."""
    for hop in _LAYOUT_HOPS:
        if (under / hop).is_dir():
            under = under / hop
    return under


def _install_name(root: Path) -> str | None:
    return _manifest_field(root, "name") or _manifest_value(root / _CODEX_MANIFEST, "name")


def _crapkit_installs(cache: Path) -> list[Path]:
    """Every install up to three levels under `cache` whose manifest is named
    crapkit. The other vendors' plugins sharing the cache are never the answer."""
    roots = dict.fromkeys(
        m.parent.parent for depth in _CACHE_DEPTHS
        for rel in (_CLAUDE_MANIFEST, _CODEX_MANIFEST)
        for m in cache.glob(f"{depth}/{rel}")
    )
    return [r for r in roots if _install_name(r) == "crapkit"]


def _manifest_roots(under: Path) -> list[Path]:
    """crapkit plugin roots at or below `under`: the directory itself when it
    holds a manifest, else the installs under the cache it sits above (#28)."""
    if (under / _CLAUDE_MANIFEST).is_file() or (under / _CODEX_MANIFEST).is_file():
        return [under]
    return _crapkit_installs(_cache_under(under))


def _version_key(version: str | None) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", version or ""))


def _newest_root(roots: list[Path]) -> Path | None:
    """The install with the highest manifest version. An update leaves the old
    version beside the new one in the cache, and the old one is not the
    plugin Claude Code runs."""
    return max(roots, key=lambda r: (_version_key(_manifest_version(r)), str(r)), default=None)


def _plugins_dir() -> Path:
    """Where Claude Code keeps plugins: under CLAUDE_CONFIG_DIR, else ~/.claude."""
    from ..userhome import user_home

    base = os.environ.get("CLAUDE_CONFIG_DIR")
    return (typed_path(base) if base else user_home() / ".claude") / "plugins"


def _plugin_entries(recorded) -> dict:
    """installed_plugins.json's `plugins` object, or {} for any other shape."""
    entries = recorded.get("plugins") if isinstance(recorded, dict) else None
    return entries if isinstance(entries, dict) else {}


def _install_path(entry) -> str:
    path = entry.get("installPath") if isinstance(entry, dict) else None
    return path if isinstance(path, str) else ""


def _listed_installs(installs) -> list:
    """The installs one plugin id records. Claude Code writes V2, a list of
    installs; an older one wrote V1, one object, and a newer one converts it
    only when it loads the file."""
    return installs if isinstance(installs, list) else [installs]


def _crapkit_install_lists(recorded) -> list:
    return [installs for key, installs in _plugin_entries(recorded).items()
            if key.startswith("crapkit@")]


def _crapkit_records(recorded) -> list[dict]:
    """Every install installed_plugins.json records for crapkit, V1 or V2; an
    entry that is not an object records nothing."""
    return [e for installs in _crapkit_install_lists(recorded) for e in _listed_installs(installs)
            if isinstance(e, dict)]


def _recorded_roots(recorded) -> list[Path]:
    """Install directories installed_plugins.json records for crapkit.

    An entry of any shape but a string installPath records nothing, and the
    cache scan beside this still finds the install: V1 and hand-edited files
    ended the command meant to diagnose the plugin in a traceback."""
    return [Path(path) for path in map(_install_path, _crapkit_records(recorded)) if path]

def _newest_first(root: Path) -> tuple:
    return _version_key(_manifest_version(root)), str(root)


def _recorded_installs(plugins: Path) -> list[Path]:
    """Every install installed_plugins.json records that is still on disk,
    newest version first. Each is a plugin some session runs: a user install
    made at one version and a project install made at a later one are two
    cache directories, and both run."""
    recorded = _recorded_roots(_plugin_json(plugins / "installed_plugins.json"))
    live = [r for r in dict.fromkeys(recorded) if (r / ".claude-plugin" / "plugin.json").is_file()]
    return sorted(live, key=_newest_first, reverse=True)


def _newest(roots: list[Path]) -> list[Path]:
    newest = _newest_root(roots)
    return [newest] if newest else []


def _codex_home() -> Path:
    """Where Codex keeps its state: CODEX_HOME, else ~/.codex."""
    from ..userhome import user_home

    base = os.environ.get("CODEX_HOME")
    return Path(base) if base else user_home() / ".codex"


class _Found(NamedTuple):
    """A plugin root to check, and why a root the search found is that one."""
    root: Path
    why: str = ""


class _PluginRoots(NamedTuple):
    """The plugin roots to check, none when none was found, and where they
    were looked for."""
    roots: tuple[_Found, ...]
    looked_in: str


_IN_PLACE = " (Claude Code loads a plugin from a local directory marketplace in place)"


def _resolve_plugin_root(arg: str) -> _PluginRoots:
    """The plugin roots to check, and where they were looked for.

    An explicit PATH resolves to the newest install at or under it, or to
    itself when it holds no manifest, so the handshake names the missing file
    at the path the operator typed. With none, every install Claude Code
    recorded, else the newest in its cache, else the newest in Codex's.
    """
    if not arg:
        return _default_plugin_root()
    under = typed_path(arg)
    return _PluginRoots((_Found(_newest_root(_manifest_roots(under)) or under),), str(under))


def _where_it_loads(root: Path) -> _Found:
    """The copy Claude Code runs for the install at `root`. It runs a plugin
    from a marketplace added as a local directory in place, so for that one it
    is the directory, not its cache copy."""
    listed = _marketplace_copy(root)
    return _Found(listed[1], _IN_PLACE) if listed and listed[0] == "directory" else _Found(root)


def _default_plugin_root() -> _PluginRoots:
    """Every install Claude Code recorded; the newest in its cache when no
    record names one on disk; else the newest in Codex's cache. A cached
    version no record names is one `claude plugin update` left behind, and no
    session runs it."""
    plugins, codex = _plugins_dir(), _codex_home()
    found = (_recorded_installs(plugins) or _newest(_manifest_roots(plugins))
             or _newest(_manifest_roots(codex)))
    return _PluginRoots(tuple(dict.fromkeys(map(_where_it_loads, found))), f"{plugins} or {codex}")


def _claude_plugins_of(root: Path) -> Path | None:
    """The plugins directory an install at <plugins>/cache/<marketplace>/
    <plugin>/<version> sits in, else None."""
    parents = root.parents
    if len(parents) < 4 or parents[2].name != "cache" or parents[3].name != "plugins":
        return None
    return parents[3]


def _listed_plugins(clone: Path) -> list[dict]:
    listing = _plugin_json(clone / ".claude-plugin" / "marketplace.json")
    listed = listing.get("plugins", []) if isinstance(listing, dict) else []
    return [entry for entry in listed if isinstance(entry, dict)] if isinstance(listed, list) else []


def _listed_source(clone: Path, name: str) -> str | None:
    """The relative source the marketplace at `clone` lists for plugin `name`."""
    source = next((p.get("source") for p in _listed_plugins(clone) if p.get("name") == name), None)
    return source if isinstance(source, str) else None


def _marketplace_entry(root: Path) -> dict:
    """known_marketplaces.json's record of the marketplace an install came from."""
    plugins = _claude_plugins_of(root)
    known = _plugin_json(plugins / "known_marketplaces.json") if plugins else None
    entry = known.get(root.parents[1].name) if isinstance(known, dict) else None
    return entry if isinstance(entry, dict) else {}


def _marketplace_copy(root: Path) -> tuple[str, Path] | None:
    """(the marketplace's source kind, its own copy of this plugin) for an
    install in Claude Code's cache, else None."""
    entry = _marketplace_entry(root)
    clone = entry.get("installLocation")
    source = _listed_source(Path(clone), root.parent.name) if isinstance(clone, str) and clone else None
    kind = entry.get("source", {}).get("source", "") if isinstance(entry.get("source"), dict) else ""
    return (kind, Path(clone) / source) if source else None


def _directory_entry(entry) -> bool:
    source = entry.get("source") if isinstance(entry, dict) else None
    return isinstance(source, dict) and source.get("source") == "directory"         and isinstance(entry.get("installLocation"), str)


def _directory_marketplaces() -> list[Path]:
    """Every marketplace known_marketplaces.json records as a local directory."""
    known = _plugin_json(_plugins_dir() / "known_marketplaces.json")
    entries = known.values() if isinstance(known, dict) else ()
    return [Path(entry["installLocation"]) for entry in entries if _directory_entry(entry)]


def _same_directory(a: Path, b: Path) -> bool:
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def _git_commands(marketplace: Path, root: Path) -> tuple[str | None, str | None]:
    """The commands that update a marketplace directory that is a git checkout
    and restore a file of the plugin at `root` inside it; none for a directory
    that is no checkout."""
    if not (marketplace / ".git").exists():
        return None, None
    return (f"git -C {_shell_quote(str(marketplace))} pull",
            f"git -C {_shell_quote(str(root))} checkout --")


def _in_place(root: Path):
    """The local directory marketplace whose crapkit plugin is `root`, which
    Claude Code loads in place, or None."""
    from ..doctor import InPlace

    for marketplace in _directory_marketplaces():
        source = _listed_source(marketplace, "crapkit")
        if source and _same_directory(marketplace / source, root):
            return InPlace(str(marketplace), *_git_commands(marketplace, root))
    return None


def _probed_cli_version(executable: str) -> str | None:
    """The launcher's declared version, or None when it cannot answer.

    Read as bytes and decoded here: on Windows a text-mode read decodes in
    subprocess's reader thread, so a byte that is not UTF-8 printed that
    thread's traceback into doctor's stderr and never reached an except."""
    import subprocess

    from ..repotext import lenient

    try:
        done = _asked_version(executable)
    except (OSError, subprocess.SubprocessError):
        return None
    return _declared_version(lenient(done.stdout or done.stderr)) if done.returncode == 0 else None


# Windows' own spelling is case-blind; os.environ keeps its keys upper-case there,
# so this spelling replaces the caller's rather than sitting beside it.
_NO_CWD_SEARCH = {"NODEFAULTCURRENTDIRECTORYINEXEPATH": "1"}


def _asked_version(executable: str):
    """`executable --version`, run from the executable's own folder with cmd.exe's
    search of its current directory off. A launcher may start its interpreter by
    bare name: npm's shim for a JS bin runs `node` through cmd.exe, which looks
    in its current directory first, and a `#!/usr/bin/env node` script has env
    read an empty PATH entry as that directory. Run from where crapkit stood, a
    `node.bat` planted in the repo answered doctor's probe."""
    import subprocess

    return subprocess.run([executable, "--version"], capture_output=True, timeout=_PROBE_TIMEOUT_SECONDS,
                          cwd=os.path.dirname(executable), env={**os.environ, **_NO_CWD_SEARCH})


def _declared_version(answer: str) -> str | None:
    """The version in `crapkit X.Y.Z`. One holding U+FFFD, a byte that was not
    UTF-8, is no version: printed, it named a CLI nothing on the machine is."""
    words = answer.split()
    readable = len(words) == 2 and words[0] == "crapkit" and "\ufffd" not in words[1]
    return words[1] if readable else None


def _path_launchers() -> list[str]:
    """Every crapkit launcher on this PATH's absolute entries, in order, less
    any environment a one-command runner (uvx, `uv run --with`, `pipx run`)
    built, which that runner put on doctor's PATH and nothing else on the
    machine inherits. A relative entry names the working directory, and a
    launcher found there is a planted file doctor must neither name nor run."""
    from ..launchers import path_launchers

    return path_launchers(os.pathsep.join(search_path()))


@lru_cache(maxsize=None)
def _launcher_report(path: str) -> tuple[tuple[str, str | None], ...]:
    """(launcher, version) for every launcher when PATH holds more than one,
    else (). Memoized on PATH: one machine fact, and a version costs a spawn."""
    found = _path_launchers()
    return tuple((launcher, _probed_cli_version(launcher)) for launcher in found) \
        if len(found) > 1 else ()


def _doctor_launchers() -> list[Finding]:
    """Two or more crapkit launchers on PATH: a WARN naming each with its
    version, or a note while they agree."""
    from ..doctor import launcher_skew

    return list(launcher_skew(_launcher_report(os.environ.get("PATH", ""))))


@lru_cache(maxsize=None)
def _spawned_cli() -> tuple[str, str | None] | None:
    """The console script the plugin actually starts and the version it answers,
    or None when PATH carries no `crapkit` at all.

    `plugin/hooks/hooks.json` names a bare `crapkit` on all 48 PostToolUse
    entries and `plugin/.mcp.json` names it for the MCP server, so the CLI the
    plugin will call is PATH's answer, never the module this handshake runs in.
    Compared against `__version__` the check described its own process twice
    over: inside a project `.venv` with no `crapkit` on PATH it printed nothing
    and exited 0 while every edit fired a command that cannot start, and beside
    an older pipx copy it called the two versions equal while the hook spawned
    the older one. Under uvx it found the launcher uvx had put on its own PATH
    and on no other, and passed a plugin whose hooks could not start: PATH is
    read without this process's own cached environment.

    Under uvx, `uv run --with` or `pipx run` the PATH doctor inherits starts with
    the environments that runner built for this one command. The plugin's hooks
    never see them, so they are left out: `uvx crapkit doctor --plugin-root`
    found crapkit there and passed while `claude mcp list` failed with ENOENT,
    and `uv run --with crapkit` did the same from uv's builds-v0 bucket.

    Memoized because the answer is one machine fact and `doctor --plugin-root`
    would otherwise spawn it once per call.
    """
    found = _path_launchers()
    return (found[0], _probed_cli_version(found[0])) if found else None


def _launcher_dirs() -> list[Path]:
    """Where this interpreter puts a console script: its own scheme's scripts
    directory (a venv's bin or Scripts), then the user scheme's, which is where
    `pip install --user` writes (~/.local/bin, %APPDATA%\\Python\\PythonXY\\Scripts)."""
    import sysconfig

    user = sysconfig.get_preferred_scheme("user")
    return [Path(sysconfig.get_path("scripts")), Path(sysconfig.get_path("scripts", user))]


def _unlisted_launcher() -> Path | None:
    """The directory holding this crapkit's own launcher. Asked only once PATH
    answered no `crapkit`, so PATH does not list it."""
    name = "crapkit.exe" if os.name == "nt" else "crapkit"
    return next((directory for directory in _launcher_dirs() if (directory / name).is_file()), None)


def _no_crapkit_on_path() -> str:
    """The FAIL for a machine where nothing the plugin declares can start. It
    names both files that spawn the bare name, because the reader is about to
    look for a plugin problem and the problem is an install location. Under a
    one-command runner it names the environment that runner's tool built, the
    one crapkit this process did find, and the install that stays. Otherwise it
    names the directory this crapkit's launcher sits in when there is one; under
    a runner that directory is the runner's own environment, which the tool
    deletes or rebuilds, so it is never named there."""
    from ..launchers import ephemeral_runner, install_line

    builder = ephemeral_runner(sys.prefix)
    if builder:
        return (f"crapkit doctor: FAIL no `crapkit` on PATH outside the environment {builder} "
                f"built for this one command ({sys.prefix}), and the plugin's hooks never "
                "inherit that one: its hooks/hooks.json and .mcp.json both spawn the bare name, "
                "so every PostToolUse edit fires a command that cannot start and the MCP server "
                "never comes up. Install crapkit where the hook's PATH can see it "
                f"({install_line(builder)}), then run this check again.")
    found = _unlisted_launcher()
    where = (f" This crapkit's launcher is in {found}, which PATH does not list: add that "
             "directory to PATH, then restart the agent.") if found else ""
    return ("crapkit doctor: FAIL no `crapkit` on PATH - the plugin's hooks/hooks.json and "
            ".mcp.json both spawn that bare name, so every PostToolUse edit fires a command "
            "that cannot start and the MCP server never comes up. Install it where the "
            "PATH the hook inherits can see it (`pipx install crapkit`), or point the "
            "plugin at the environment holding it." + where)


# The README's install lines: Claude Code's sparse, Codex's also pinned to the
# tag of this CLI's release, since an unpinned Codex marketplace follows main
# and moves the plugin past the CLI at the next Codex start.
_INSTALL_PLUGIN = (
    "Claude Code installs it with `claude plugin marketplace add JeanFrancoisGagne/crapkit "
    "--sparse .claude-plugin plugin`, then `claude plugin install crapkit@crapkit`; Codex with "
    "`{codex_add}`, then `codex plugin add crapkit@crapkit`. For a plugin kept anywhere else, "
    "pass --plugin-root PATH."
)


def _install_plugin() -> str:
    from ..doctor import CODEX_MARKETPLACE_ADD

    return _INSTALL_PLUGIN.format(codex_add=CODEX_MARKETPLACE_ADD.format(version=__version__))


def _name_found_root(found: _Found, looked_in: str) -> None:
    """A root the search found, not one the operator typed: the glob reaches
    three levels under the named directory, so a source checkout can win over an
    install. Naming it is how the reader knows which tree the verdict is about.
    """
    if str(found.root) != looked_in:
        print(f"crapkit doctor: checking {found.root}{found.why}")


@lru_cache(maxsize=None)
def _claude_code_version() -> tuple[str, str] | None:
    """The `claude` on PATH's absolute entries and what its `--version`
    printed, or None when they hold none or it cannot answer. Memoized: one
    machine fact."""
    import subprocess

    from ..repotext import lenient

    executable = find("claude")
    if executable is None:
        return None
    try:
        done = _asked_version(executable)
    except (OSError, subprocess.SubprocessError):
        return None
    return executable, lenient(done.stdout).strip()


def _claude_code_drops_args(root: Path) -> bool:
    """Would a Claude Code below the floor drop this install's hook args? Only
    for an install Claude Code runs (Codex runs none of its hooks) whose hooks
    pass any: a shell-form hook runs as written."""
    from ..doctor import plugin_harness

    return plugin_harness(str(root), os.environ.get("CODEX_HOME")) == "claude" and _exec_form(root)


def _claude_code_floor(root: Path) -> list[str]:
    """The line for a Claude Code on PATH too old to pass the plugin's hook
    args, when this install's hooks depend on them."""
    from ..doctor import claude_code_floor_gap

    found = _claude_code_version() if _claude_code_drops_args(root) else None
    line = claude_code_floor_gap(*found) if found else None
    return [line] if line else []


def _doctor_plugin(plugin_root: str) -> int:
    """`--plugin-root [PATH]`: the installed plugin against this CLI.

    No repo is read. The plugin cache is not a repo, and an operator asking
    whether their plugin is behind their CLI is rarely standing in one. PATH
    is the plugin root or any directory above it, ~/.claude included; empty
    means Claude Code's own plugin directory (#28).

    `PROTOCOL` comes from the hook module itself, so the number doctor promises
    and the number `claude-hook` accepts cannot drift apart. The version comes
    from the `crapkit` on PATH, because that bare name is what the plugin's
    hooks and its MCP server spawn — see `_spawned_cli`.
    """
    found = _resolve_plugin_root(plugin_root)
    if not found.roots:
        print(f"crapkit doctor: no installed crapkit plugin under {found.looked_in}. {_install_plugin()}")
        return 1
    for each in found.roots:
        _name_found_root(each, found.looked_in)
    return _print_problems(_spawn_failure() or _roots_lines(found.roots))


def _roots_lines(roots: tuple[_Found, ...]) -> list[str]:
    """Every root's disagreements, each once: the Claude Code floor is one
    machine fact, whichever install it came up under."""
    return list(dict.fromkeys(line for each in roots for line in _plugin_lines(each.root)))


def _is_plugin_note(line: str) -> bool:
    return line.startswith("crapkit doctor: note:")


def _print_problems(lines: list[str]) -> int:
    for line in lines:
        print(line)
    return 1 if any(not _is_plugin_note(line) for line in lines) else 0


def _spawn_failure() -> list[str]:
    """The FAIL for a `crapkit` the plugin cannot start or that answers no
    version, else nothing: there is no CLI to compare the plugin with."""
    spawned = _spawned_cli()
    if spawned is None:
        return [_no_crapkit_on_path()]
    executable, cli_version = spawned
    if cli_version is None:
        from ..launchers import reinstall_command

        return [f"crapkit doctor: FAIL {executable} gave no readable answer to `crapkit --version`. "
                f"Reinstall the crapkit it belongs to with "
                f"`{reinstall_command(executable, _shell_quote)}`, then run this check again."]
    return []


def _is_claude_hook_handler(handler: dict) -> bool:
    """Whether `handler` invokes `crapkit claude-hook`."""
    try:
        words = _handler_words(handler)
    except (AttributeError, TypeError, ValueError):
        return False
    return "claude-hook" in words


def _group_matches(handlers: list, only_claude_hook: bool) -> bool:
    valid = [h for h in handlers if isinstance(h, dict)]
    if not only_claude_hook:
        return bool(valid)
    return any(_is_claude_hook_handler(h) for h in valid)


def _entry_from_group(event: str, group, only_claude_hook: bool):
    from ..doctor import HookEntry

    if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
        return None
    if not _group_matches(group["hooks"], only_claude_hook):
        return None
    matcher = group.get("matcher", "")
    return HookEntry(event, matcher if isinstance(matcher, str) else "")


def _event_hook_entries(event: str, groups, only_claude_hook: bool) -> list:
    if not isinstance(groups, list):
        return []
    return [entry for group in groups
            if (entry := _entry_from_group(event, group, only_claude_hook)) is not None]


def _hooks_entries(hooks: dict | None, *, only_claude_hook: bool = False) -> tuple:
    """Unique `(event, matcher)` HookEntry items from a hooks JSON object."""
    if not isinstance(hooks, dict) or not isinstance(hooks.get("hooks"), dict):
        return ()
    entries = [entry for event, groups in hooks["hooks"].items()
               for entry in _event_hook_entries(event, groups, only_claude_hook)]
    return tuple(dict.fromkeys(entries))


def _settings_dirs(root: Path) -> list[Path]:
    project_dirs = [Path(scope.project) / ".claude" for scope in _install_scopes(root) if scope.project]
    return [_plugins_dir().parent, Path.cwd() / ".claude", *project_dirs]


def _unique_existing_files(candidates: list[Path]) -> list[Path]:
    seen: set[str] = set()
    files: list[Path] = []
    for path in candidates:
        key = os.path.normcase(os.path.realpath(path))
        if path.is_file() and key not in seen:
            seen.add(key)
            files.append(path)
    return files


def _claude_settings_files(root: Path) -> list[Path]:
    """Claude settings files to inspect for hand-registered hooks, deduplicated."""
    return _unique_existing_files(
        [directory / name for directory in _settings_dirs(root) for name in ("settings.json", "settings.local.json")]
    )


def _duplicate_settings_hooks(root: Path) -> list[str]:
    """One line per hand-registered `crapkit claude-hook` entry in Claude settings
    files whose matcher overlaps a matcher the plugin registers."""
    from ..doctor import duplicate_settings_hooks, plugin_harness

    if plugin_harness(str(root), os.environ.get("CODEX_HOME")) != "claude":
        return []
    plugin_entries = _hooks_entries(_plugin_json(root / "hooks" / "hooks.json"))
    if not plugin_entries:
        return []
    lines: list[str] = []
    for path in _claude_settings_files(root):
        entries = _hooks_entries(_plugin_json(path), only_claude_hook=True)
        lines.extend(duplicate_settings_hooks(str(path), entries, plugin_entries))
    return lines


def _codex_manifest_lines(root: Path, executable: str, cli_version: str, harness: str) -> list[str]:
    """Version or protocol gaps in `.codex-plugin/plugin.json` when present."""
    from ..doctor import plugin_handshake
    from ..launchers import upgrade_command
    from .claude_hook import PROTOCOLS

    path = root / _CODEX_MANIFEST
    if not path.is_file():
        return []
    lines = plugin_handshake(where=str(root), version=_version_from(path), cli_version=cli_version,
                             cli_where=executable, protocols=_codex_hook_protocols(root),
                             supported=PROTOCOLS, harness=harness,
                             cli_upgrade=upgrade_command(executable, _shell_quote),
                             scopes=_install_scopes(root), in_place=_in_place(root),
                             manifest_fault=_fault_from(path))
    return [line.replace(_CLAUDE_MANIFEST, _CODEX_MANIFEST).replace("hooks/hooks.json", _CODEX_MANIFEST)
            for line in lines]


def _plugin_lines(root: Path) -> list[str]:
    """Every disagreement between the plugin at `root` and the crapkit its
    hooks spawn, each repair spelled for the harness that installed the plugin,
    each scope that holds it, and the installer that owns the launcher; then an
    install whose files the marketplace has moved past at one version, the
    Claude Code floor, and duplicate hand-registered settings hooks."""
    from ..doctor import plugin_handshake, plugin_harness
    from ..launchers import upgrade_command
    from .claude_hook import PROTOCOLS

    executable, cli_version = _spawned_cli()
    harness = plugin_harness(str(root), os.environ.get("CODEX_HOME"))
    claude_present = (root / _CLAUDE_MANIFEST).is_file()
    codex_lines = _codex_manifest_lines(root, executable, cli_version,
                                        harness if claude_present else "codex")
    if not claude_present and (root / _CODEX_MANIFEST).is_file():
        return codex_lines
    handshake = plugin_handshake(where=str(root), version=_manifest_version(root),
                                 cli_version=cli_version, cli_where=executable,
                                 protocols=_hook_protocols(root), supported=PROTOCOLS,
                                 harness=harness,
                                 cli_upgrade=upgrade_command(executable, _shell_quote),
                                 scopes=_install_scopes(root), in_place=_in_place(root),
                                 manifest_fault=_manifest_fault(root))
    combined = list(dict.fromkeys(handshake + codex_lines))
    return combined + _stale_copy(root) + _claude_code_floor(root) + _duplicate_settings_hooks(root)


def _same_bytes(a: Path, b: Path) -> bool:
    try:
        return a.read_bytes() == b.read_bytes()
    except OSError:
        return False


def _differing_files(source: Path, install: Path) -> tuple[str, ...]:
    """The marketplace copy's files the install lacks or holds other bytes
    for, sorted. Files only the install holds are Claude Code's own (.in_use)."""
    files = (path.relative_to(source) for path in source.rglob("*") if path.is_file())
    return tuple(sorted(rel.as_posix() for rel in files if not _same_bytes(source / rel, install / rel)))


def _scope_of(record: dict):
    """The scope one installed_plugins.json record names, with its project
    directory when it has one, or None for a record naming no scope."""
    from ..doctor import InstallScope

    scope, project = record.get("scope"), record.get("projectPath")
    if not isinstance(scope, str):
        return None
    return InstallScope(scope, project if isinstance(project, str) and project else None)


def _install_scopes(root: Path) -> tuple:
    """Every scope installed_plugins.json records this install under, in its
    order. Claude Code keeps one cache directory per version, so a user install
    and project installs of one version share it. Empty for an install no
    record names, or one outside Claude Code's cache."""
    plugins = _claude_plugins_of(root)
    recorded = _plugin_json(plugins / "installed_plugins.json") if plugins else None
    same = (e for e in _crapkit_records(recorded)
            if os.path.normcase(str(e.get("installPath", ""))) == os.path.normcase(str(root)))
    return tuple(filter(None, map(_scope_of, same)))


def _stale_copy(root: Path) -> list[str]:
    """The line for a Claude Code install whose files differ from its
    marketplace's copy at one version. A local directory marketplace loads in
    place, so its cache copy is never the one that runs."""
    from ..doctor import stale_copy

    listed = _marketplace_copy(root)
    if listed is None or listed[0] == "directory":
        return []
    source = listed[1]
    line = stale_copy(where=str(root), version=_manifest_version(root), source=str(source),
                      source_version=_manifest_version(source), scopes=_install_scopes(root),
                      differing=_differing_files(source, root))
    return [line] if line else []


def cmd_doctor(args: argparse.Namespace) -> int:
    import tomllib

    if args.plugin_root is not None:
        return _doctor_plugin(args.plugin_root)
    root = _command_root(args.repo)
    cfg = _load_repo_config(root)  # a config that does not parse already exits 3 here
    # --visible-only lints and lists what agents read (check_config sends it);
    # plain doctor keeps every lane and run, held-out ones included.
    shown = cfg._replace(lanes=cfg.visible_lanes) if args.visible_only else cfg
    if args.tune:
        return _doctor_tune(root, shown, cfg.lanes)
    raw = tomllib.loads(repo_text(root / "crapkit.toml", "crapkit.toml"))
    packages = _doctor_packages(root)  # read once, for the text lines and --json alike
    findings = _doctor_findings(root, cfg, raw, ls_files(root), args.show_files, packages, shown)
    _emit_doctor(root, shown, findings, args.json, packages, held_out=not args.visible_only)
    return 1 if _at_level(findings, "FAIL") else 0


def _refuse_upgraded() -> None:
    """A rescore after `pip install -U` would import the new release's modules
    into this process, and the watcher died with a traceback from inside them:
    stop and name the restart instead."""
    installed = upgraded_to()
    if installed:
        raise CrapkitError(f"crapkit was upgraded from {__version__} to {installed} while "
                           f"`crapkit watch` ran, and this process still runs {__version__}'s "
                           "code, which cannot load the new files; restart `crapkit watch`")


def _watch_rescore(root: Path, moved: list[str]) -> None:
    _refuse_upgraded()
    from ..procs import run_owned

    present = [f for f in moved if (root / f).is_file()]
    if not present:
        return
    # flush: watch output exists to be tailed live; a block-buffered pipe sits silent
    print(f"--- changed: {', '.join(moved)}", flush=True)
    # a subprocess so a half-saved syntax error can never kill the watcher.
    # PYTHONSAFEPATH=1: `-m` puts this working directory, the watched repo's
    # root, first on sys.path, where a crapkit.py ran in place of crapkit. A
    # rescore starts no configured command, so the variable reaches none.
    run_owned([sys.executable, "-m", "crapkit", "rescore", *present, "--repo", str(root)],
              env={**os.environ, "PYTHONSAFEPATH": "1"})


def _watched_files(root: Path, cfg) -> list[str]:
    """Every file a scope claims, tracked or not yet added, ignored ones left
    out, flat: the whole subject of one poll. Listed again each poll, so a
    file created in a scope while the watch runs is rescored too. The first
    poll's scan names the unreadable names it left out (cmd_watch). Raises
    GitError."""
    return _flat(_watched_scan(root, cfg))


def _watched_scan(root: Path, cfg):
    """The scan of every file under the declared scope paths: git looks for new
    files there only, since over the whole tree of a 33k-file repo that search
    took 0.88 s a poll, under its scopes 0.27 s. A claimed name that is not
    UTF-8 is refused and an unclaimed one is left out, as at every scan."""
    from ..lane_changes import visible_paths

    declared = tuple(dict.fromkeys(path for scope in cfg.scopes for path in scope.paths))
    return _scan(root, list(visible_paths(root, declared)), cfg)


def _flat(universe) -> list[str]:
    return [f for files in universe.by_scope.values() for f in files]


class _Watching(NamedTuple):
    """What one poll hands the next: the files it listed, what it saw, and
    the git error its listing hit, "" when git listed them."""
    files: list[str]
    seen: Snapshot
    fault: str


def _relisted(root: Path, cfg, state: _Watching) -> tuple[list[str], str]:
    """This poll's files. When git cannot list them, the last poll's files, and
    the error named on the first poll that hits it, not on every one after."""
    try:
        return _watched_files(root, cfg), ""
    except GitError as exc:
        fault = str(exc)
    if fault != state.fault:
        print(f"crapkit watch: could not list the files your scopes claim ({fault}); "
              "fix what git reports. Until git lists them, each poll reads the last list "
              "and asks git again", flush=True)
    return state.files, fault


def _watch_cycles(cycles: int | None):
    """The poll counter: `cycles` polls, or an endless one when nothing bounds it.

    Unbounded is the default; the caller must explicitly supervise or detach a
    persistent watcher. A bound is what lets the loop be driven
    to a known end — by a test, or by a caller that wants one sweep and its exit
    code rather than a process to kill.
    """
    from itertools import count

    return count() if cycles is None else range(cycles)


def _watch_banner(watched: int, interval: float, cycles: int | None) -> str:
    """The first line, naming how this run ends. Telling an operator to press
    ctrl-c on a `--cycles 3` run describes a loop that is not the one running.
    `watched` counts every file a scope claims, untracked ones included."""
    stop = "ctrl-c to stop" if cycles is None else f"{cycles} poll(s) then stop"
    return f"watching {watched} file(s) in scope every {interval}s - {stop}"


def _watch_cycle(root: Path, cfg, state: _Watching, interval: float) -> _Watching:
    """One poll: wait, list the files again, rescore whatever holds new bytes;
    what the next poll starts from out."""
    import time

    time.sleep(interval)
    files, fault = _relisted(root, cfg, state)
    seen, moved = poll(root, files, state.seen)
    if moved:
        _watch_rescore(root, moved)
    return _Watching(files, seen, fault)


def cmd_watch(args: argparse.Namespace) -> int:
    root = _command_root(args.repo)
    cfg = _load_repo_config(root)
    universe = _watched_scan(root, cfg)
    _say_left_out(universe.unreadable)
    files = _flat(universe)
    state = _Watching(files, snapshot(root, files), "")
    print(_watch_banner(len(state.seen.mtimes), args.interval, args.cycles), flush=True)
    try:
        for _ in _watch_cycles(args.cycles):
            state = _watch_cycle(root, cfg, state, args.interval)
    except KeyboardInterrupt:
        pass
    return 0
