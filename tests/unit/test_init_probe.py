"""init's pytest-cov probe: the first-run trap named before the first run.

The py lane shells out to `pytest --cov`, and those flags come from pytest-cov
— a package of the REPO's interpreter, which a dependency on crapkit could
never guarantee. Only a probe of the python the lane will actually run can say
whether the first `crapkit coverage` survives, and only a clean "no" may warn:
a probe that cannot run is doctor's finding (a dead interpreter), not this one's.
"""
import os
import shutil
import subprocess
import sys
import time
import types
import uuid
from pathlib import Path

import pytest

from crapkit import config, mutate_pool, procs
from crapkit.cli.admin import _lane_command_problems
from crapkit.cli import admin
from crapkit.config import Lane
from crapkit.lane_command import LaunchSpec, first_word, is_python
from crapkit.mutate import Mutant
from crapkit.scaffold import LaneSpec


@pytest.fixture(autouse=True)
def _forget_probed_words():
    """`admin._start_probe` is memoized on the first word and the launch spec,
    and every lane here starts the same way, from this directory. This file answers
    `python --version` differently per test: a shim exiting 0, one exiting 9009,
    one exiting 1. The cache outlives the test that filled it, so whichever shim
    ran first answered for every later test that reaches the real probe, and the
    per-test PATH the fixtures build was never asked. Three tests here failed
    that way under the default random order while the file passed under
    `-p no:randomly`.

    Cleared on both sides: before, so no answer another file left decides a test
    here, and after, so this file's shims never answer for the rest of the
    suite."""
    admin._start_probe.cache_clear()
    yield
    admin._start_probe.cache_clear()


def _lane(command: str, parser: str = "coveragepy") -> LaneSpec:
    return LaneSpec("py", command, ".crapkit/cov/py.json", parser, ("python",))


def _pytest_cov_probe(command: str) -> bool:
    """The probe, asked of a lane with no cwd and no env of its own under the
    directory this test runs in: what the probe asked before it took a spec."""
    return admin._pytest_cov_probe(LaunchSpec(Path.cwd()), command)


def _warn_missing_pytest_cov(lanes: tuple) -> None:
    admin._warn_first_run(Path.cwd(), lanes)


def test_the_probe_says_yes_where_pytest_cov_imports():
    assert _pytest_cov_probe(f"{sys.executable} -m pytest --cov") is True


def test_the_probe_says_no_where_the_import_fails(tmp_path, monkeypatch):
    shim = tmp_path / "pytest_cov.py"
    shim.write_text('raise ImportError("shimmed out")\n', encoding="utf-8")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    assert _pytest_cov_probe(f"{sys.executable} -m pytest --cov") is False


def _interpreter_shim(tmp_path, monkeypatch, exit_code: int) -> None:
    """A `python` first on PATH, which the shell resolves before the real one."""
    shim_dir = tmp_path / "shim"
    shim_dir.mkdir()
    if os.name == "nt":
        (shim_dir / "python.bat").write_text(f"@exit /b {exit_code}\n", encoding="utf-8")
    else:
        shim = shim_dir / "python"
        shim.write_text(f"#!/bin/sh\nexit {exit_code}\n", encoding="utf-8")
        shim.chmod(0o755)
    monkeypatch.setenv("PATH", os.pathsep.join([str(shim_dir), os.environ.get("PATH", "")]))


@pytest.mark.parametrize("exit_code, answer", [(1, False), (0, True)])
def test_a_bare_name_resolves_through_the_shell_the_lane_runs_under(
        tmp_path, monkeypatch, exit_code, answer):
    """init writes `python -m pytest --cov`, a bare name. The lane runs it under
    the shell, and the shell's PATH search (a .bat shim included) is the only
    resolution whose answer means anything for that lane."""
    _interpreter_shim(tmp_path, monkeypatch, exit_code)
    assert _pytest_cov_probe("python -m pytest --cov") is answer


def _name_only_on_path(tmp_path, monkeypatch, *names: str) -> None:
    """A PATH holding these interpreter names and nothing else. Never the
    machine's own PATH: the answer has to come from the fixture."""
    only = tmp_path / "onlypath"
    only.mkdir()
    for name in names:
        if os.name == "nt":
            (only / f"{name}.bat").write_text("@exit /b 0\n", encoding="utf-8")
        else:
            shim = only / name
            shim.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            shim.chmod(0o755)
    monkeypatch.setenv("PATH", str(only))


def test_the_interpreter_falls_back_to_the_windows_launcher(tmp_path, monkeypatch):
    """Where `python` does not resolve on Windows, `python3` does not either:
    both names come from the one WindowsApps alias. init used to write the
    python3 lane anyway, so the config named an interpreter that does not exist
    on the machine that wrote it and the first `crapkit coverage` exited 5.
    py.exe installs to C:\\Windows and is on PATH without Add to PATH ticked."""
    _name_only_on_path(tmp_path, monkeypatch, "py")
    assert admin._interpreter(tmp_path) == "py"


@pytest.mark.parametrize("present, chosen", [
    (("python", "python3", "py"), "{python}"),
    (("python3", "py"), "{python}" if os.name != "nt" else "python3"),
    (("python",), "{python}" if os.name == "nt" else "python"),
])
def test_the_launcher_is_the_last_resort_not_the_first_choice(
        tmp_path, monkeypatch, present, chosen):
    """`py` is Windows-only, and the config it writes gets committed. It may
    only be reached where no portable name resolves at all.

    Where the name the token reads as here resolves (`python` on Windows,
    `python3` elsewhere), init writes the token, which reads as the other OS's
    name there. Where only another name resolves, init writes that name, so the
    config still runs on the machine that wrote it."""
    _name_only_on_path(tmp_path, monkeypatch, *present)
    assert admin._interpreter(tmp_path) == chosen


@pytest.mark.skipif(os.name != "nt", reason="9009 is cmd.exe's own exit code")
def test_the_windows_store_python_alias_earns_no_pytest_cov_warning(tmp_path, monkeypatch):
    """%LOCALAPPDATA%\\Microsoft\\WindowsApps\\python.exe is on a stock Windows 11
    PATH, so which() finds a `python` even where none is installed. With no Store
    app behind it, that stub prints "Python was not found" and exits 9009. The
    lane has no interpreter at all, and `pip install pytest-cov` fixes none of it."""
    _interpreter_shim(tmp_path, monkeypatch, 9009)
    assert _pytest_cov_probe("python -m pytest --cov") is True


@pytest.mark.parametrize("cmd_shell, answered", [(True, False), (False, True)])
def test_only_cmd_reads_9009_as_nothing_ran(monkeypatch, cmd_shell: bool, answered: bool):
    """cmd.exe returns 9009 for a command it could not run. sh has no such code
    (it truncates an exit status to a byte), so under sh 9009 is a real answer."""
    monkeypatch.setattr(config, "SHELL_IS_CMD", cmd_shell)
    assert admin._probe_answered_no(9009) is answered
    assert admin._probe_answered_no(1) is True, "an ordinary failure is still a clean no"
    assert admin._probe_answered_no(0) is False


def test_the_probe_quotes_an_interpreter_path_with_a_space():
    path = r"C:\Program Files\Python\python.exe" if os.name == "nt" else "/opt/py thon/bin/python"
    quoted = admin._shell_quote(path)
    assert quoted[0] == quoted[-1] and quoted[0] in "\"'" and path in quoted


def test_a_probe_that_cannot_run_says_yes():
    """A missing interpreter must not warn about pytest-cov: the message would
    name the wrong gap, and doctor already flags the executable itself. The
    name has to be a python, or the runner gate below answers first and this
    proves nothing about which()."""
    assert _pytest_cov_probe("/no/such/7f3a/python -m pytest --cov") is True


# --- only a python can be asked to import pytest_cov -------------------------
#
# Which python heads the pytest step is lane_command's rule, pinned in
# test_lane_command.py. These tests pin what the probe does with its answer.

def _recorded_probe(monkeypatch) -> list[str]:
    """Every command the probe hands the shell. Empty means it asked nothing."""
    from crapkit import procs

    seen: list[str] = []

    def record(command: str, timeout: float, **popen_kwargs) -> int:
        seen.append(command)
        return 0

    monkeypatch.setattr(procs, "run_bounded", record)
    return seen


def test_a_lane_that_runs_pytest_through_coverage_is_asked_nothing(monkeypatch):
    """`coverage -c "import pytest_cov"` is an argument error, not an answer
    about pytest-cov, and running it proves nothing either way."""
    seen = _recorded_probe(monkeypatch)

    assert _pytest_cov_probe("coverage run -m pytest --cov=pylib && coverage json") is True

    assert seen == [], seen


def test_the_probed_segment_is_the_one_that_runs_pytest(tmp_path, monkeypatch):
    """A build step in front of the suite does not move the interpreter. The
    first word answered for the whole line, so the segment holding pytest was
    never read."""
    shim = tmp_path / "pytest_cov.py"
    shim.write_text('raise ImportError("shimmed out")\n', encoding="utf-8")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))

    assert _pytest_cov_probe(f'echo building && "{sys.executable}" -m pytest --cov') is False


def test_a_coverage_run_lane_earns_no_pytest_cov_warning(capsys):
    """The whole defect, at init's own surface: the pip note fired on a machine
    whose pytest_cov imports, because coverage rejected the -c flag."""
    _warn_missing_pytest_cov((_lane("coverage run -m pytest --cov=pylib && coverage json"),))

    assert capsys.readouterr().err == ""


def test_a_probe_the_shell_itself_cannot_start_says_yes(monkeypatch):
    """The other half of "a probe that cannot run is doctor's finding". The
    which() gate answers for a missing interpreter; nothing answered for a shell
    that will not start, and shell=True builds `{COMSPEC} /c ...`, so a COMSPEC
    pointing at nothing makes CreateProcess raise before any interpreter runs."""
    if os.name != "nt":
        pytest.skip("COMSPEC is cmd.exe's; POSIX shell=True is a hardcoded /bin/sh")
    monkeypatch.setenv("COMSPEC", r"C:\no\such\shell-7f3a.exe")
    assert _pytest_cov_probe(f"{sys.executable} -m pytest --cov") is True


def test_a_probe_that_raises_oserror_says_yes(monkeypatch):
    """The COMSPEC route above is Windows-only, and CI reads coverage on Linux.
    This reaches the same two lines on either OS, at the raise itself."""
    import subprocess

    def boom(*args, **kwargs):
        raise OSError(2, "The system cannot find the file specified")

    monkeypatch.setattr(subprocess, "Popen", boom)
    assert _pytest_cov_probe(f"{sys.executable} -m pytest --cov") is True


def test_a_failing_probe_prints_both_install_commands(monkeypatch, capsys):
    """`python` resolves to whatever this machine's PATH holds, so its venv
    kind is pinned: a venv uv made gets `uv pip install --python` instead."""
    from crapkit import launchers
    monkeypatch.setattr(launchers, "_uv_made", lambda python: False)
    monkeypatch.setattr(admin, "_pytest_cov_probe", lambda spec, command: False)
    _warn_missing_pytest_cov((_lane("python -m pytest --cov"),))
    err = capsys.readouterr().err
    assert "pytest_cov" in err
    assert "pip install pytest-cov" in err and '"crapkit[py]"' in err, (
        "cmd.exe passes ' through as an ordinary character, so pip reads "
        "'crapkit[py]' quotes and all and rejects it as a requirement")


def test_a_passing_probe_prints_nothing(monkeypatch, capsys):
    monkeypatch.setattr(admin, "_pytest_cov_probe", lambda spec, command: True)
    _warn_missing_pytest_cov((_lane("python -m pytest --cov"),))
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("lane, said", [
    # The node probe, never the pytest-cov one: no node_modules here, so the
    # install-step note.
    (_lane("npx vitest run --coverage", parser="istanbul"),
     ["note: lane 'py' runs vitest and no node_modules at or above . holds it"]),
    (_lane("python -m pytest"), []),  # no --cov: nothing for pytest-cov to reject
], ids=["vitest", "pytest-no-cov"])
def test_only_a_cov_flagged_coveragepy_lane_is_probed(lane, said, monkeypatch, capsys, tmp_path):
    def boom(spec, command):
        raise AssertionError("this lane must not be probed")

    monkeypatch.setattr(admin, "_pytest_cov_probe", boom)
    monkeypatch.chdir(tmp_path)
    _warn_missing_pytest_cov((lane,))
    assert [line.split(", so ")[0] for line in capsys.readouterr().err.splitlines()] == said


# --- an interpreter that never ran is a note of its own ----------------------
#
# The shell's verdict is handed in rather than acted out: sh truncates an exit
# status to a byte, so a POSIX shim cannot answer 9009 at all (it comes back
# 49). The real shells answer for themselves in tests/e2e/test_init_doctor_e2e.

def _shell_says(monkeypatch, tmp_path, cmd_shell: bool, code: int) -> None:
    """A `python` that resolves on PATH, and a shell that answers `code`."""
    _interpreter_shim(tmp_path, monkeypatch, 0)
    monkeypatch.setattr(config, "SHELL_IS_CMD", cmd_shell)
    monkeypatch.setattr(admin, "_start_probe", lambda word, spec: code)


@pytest.mark.parametrize("cmd_shell, code", [(True, 9009), (False, 127), (False, 126)])
def test_an_interpreter_the_shell_cannot_start_earns_its_own_note(
        tmp_path, monkeypatch, capsys, cmd_shell, code):
    """9009 is not an answer about pytest_cov, so the pytest-cov note rightly
    stopped firing on it — and nothing took the warning over. init wrote a
    config whose only lane cannot start and said nothing at all."""
    _shell_says(monkeypatch, tmp_path, cmd_shell, code)

    _warn_missing_pytest_cov((_lane("python -m pytest --cov"),))

    err = capsys.readouterr().err
    assert "cannot run" in err and str(code) in err
    assert "`python`" in err, "the note has to name the word the lane starts with"
    assert "pytest_cov" not in err, "nothing ran: pip install pytest-cov fixes none of it"


def test_the_note_names_cmd_where_cmd_is_the_shell(tmp_path, monkeypatch, capsys):
    """The Windows Store alias is the whole case: `python` resolves, cmd runs
    the stub, and the fix is a real install or the `py` launcher."""
    _shell_says(monkeypatch, tmp_path, True, 9009)

    _warn_missing_pytest_cov((_lane("python -m pytest --cov"),))

    err = capsys.readouterr().err
    assert "cmd.exe cannot run" in err and "`py`" in err


def test_an_interpreter_that_ran_and_said_no_still_gets_the_pytest_cov_note(
        tmp_path, monkeypatch, capsys):
    """The other half: exit 1 IS an answer, and it is pytest-cov's."""
    _interpreter_shim(tmp_path, monkeypatch, 1)

    _warn_missing_pytest_cov((_lane("python -m pytest --cov"),))

    err = capsys.readouterr().err
    assert "pytest_cov" in err and "pip install pytest-cov" in err


def test_an_interpreter_that_works_is_still_silent(capsys):
    _warn_missing_pytest_cov((_lane(f'"{sys.executable}" -m pytest --cov'),))

    assert capsys.readouterr().err == ""

# --- a lane headed by an environment manager ---------------------------------
#
# `uv run python -m pytest` heads on `uv`, and `uv -c "import pytest_cov"` is not
# a python invocation at all: it exits non-zero and the probe would warn about
# pytest-cov on every uv repo. Probing the real thing is worse — `uv run` and its
# siblings CREATE or sync the project environment first, and init has no business
# provisioning one to ask a question about it. `lane_command.pytest_python` is
# what says no here: the pytest step starts on `uv`, and `uv` is not a python.

def _no_spawns(monkeypatch) -> None:
    def boom(*a, **k):
        raise AssertionError("init must not run the manager to ask a question")

    monkeypatch.setattr(procs, "run_bounded", boom)


@pytest.mark.parametrize("command", [
    "uv run python -m pytest --cov",
    "poetry run python -m pytest --cov",
    "pdm run python -m pytest --cov",
    "pipenv run python -m pytest --cov",
])
def test_a_manager_headed_lane_is_left_alone(command, monkeypatch):
    _no_spawns(monkeypatch)
    assert _pytest_cov_probe(command) is True


def test_a_managed_lane_prints_no_pytest_cov_warning(tmp_path, monkeypatch, capsys):
    _manager_shim(tmp_path, monkeypatch)
    _warn_missing_pytest_cov((_lane("uv run python -m pytest --cov"),))

    assert capsys.readouterr().err == ""


def test_a_manager_this_machine_does_not_have_is_named_at_init(
        tmp_path, monkeypatch, capsys):
    """The other half of the managed lane, and the one init had nothing to say
    about. A uv.lock a teammate committed, on a machine that installed the deps
    with pip: init writes `uv run python -m pytest --cov ...` off the lockfile
    alone and every check it owns waves it through — `_dead_first_word` skips a
    word that does not resolve at all, and the pytest-cov probe has no python to
    ask through `uv run`. init exited 0 pointing at `crapkit coverage`, and that
    run exited 5 on `'uv' is not recognized`."""
    _name_only_on_path(tmp_path, monkeypatch, "python")

    _warn_missing_pytest_cov((_lane("uv run python -m pytest --cov"),))

    err = capsys.readouterr().err
    assert "`uv`" in err, "the note has to name the word the lane starts with"
    assert "crapkit.toml" in err, "and where to change it"
    assert "pytest_cov" not in err, "nothing ran: pip install pytest-cov fixes none of it"


def _manager_shim(tmp_path, monkeypatch) -> list[str]:
    """A `uv` that resolves on PATH, and every spawn recorded rather than run."""
    _name_only_on_path(tmp_path, monkeypatch, "uv")
    seen: list[str] = []

    def record(command, *a, **k):
        seen.append(command)
        return 0

    monkeypatch.setattr(procs, "run_bounded", record)
    return seen


def test_doctor_asks_the_manager_for_its_version_not_for_an_import(tmp_path, monkeypatch):
    """The start check runs the line's own first word. For a managed lane that
    word is `uv`, and the only question it can answer is whether it starts."""
    seen = _manager_shim(tmp_path, monkeypatch)

    assert admin._dead_first_word(LaunchSpec(Path.cwd()), "uv run python -m pytest --cov") is None
    assert seen == ["uv --version"]


# --- the same probe, read by doctor ------------------------------------------

@pytest.mark.parametrize("cmd_shell, code, refused", [
    (True, 9009, True), (True, 127, False), (True, 1, False),
    (False, 127, True), (False, 126, True), (False, 9009, False), (False, 1, False),
])
def test_only_the_shells_own_code_means_it_never_ran_the_command(
        monkeypatch, cmd_shell, code, refused):
    """cmd.exe exits 9009 for a name it could not start; sh has no such code
    and answers 127 (not found) or 126 (not executable). Anything else is the
    command's own exit, and the command ran."""
    monkeypatch.setattr(config, "SHELL_IS_CMD", cmd_shell)
    assert admin._could_not_run_it(code) is refused


def test_a_deadline_says_nothing_about_whether_it_started():
    assert admin._could_not_run_it(None) is False


def test_doctor_fails_a_lane_whose_first_word_will_not_start(tmp_path, monkeypatch):
    """which() finds the Windows Store alias, so doctor cleared a repo whose
    only lane exits 9009 while `crapkit coverage` exited 5 on that same word."""
    _shell_says(monkeypatch, tmp_path, True, 9009)

    problem = admin._lane_start_problem(Path.cwd(), _lane("python -m pytest --cov"))

    assert problem and "'python'" in problem and "9009" in problem


def test_doctor_says_nothing_about_a_lane_that_starts():
    assert admin._lane_start_problem(Path.cwd(), _lane(f'"{sys.executable}" -m pytest --cov')) is None


def test_doctor_leaves_an_unresolvable_runner_to_the_path_check(monkeypatch):
    """A first word that is on no PATH is already its own finding, and running
    nothing would prove nothing: one gap, one line."""
    monkeypatch.setattr(config, "SHELL_IS_CMD", os.name == "nt")
    assert admin._lane_start_problem(Path.cwd(), _lane("no-such-runner-7f3a --coverage")) is None


def test_lanes_sharing_a_first_word_are_probed_once(tmp_path, monkeypatch):
    """The probe asks the same word the same question once per LANE, and the
    answer cannot differ between two lanes that start the same way: one cwd,
    one env. On a config declaring 14 lanes over 2 distinct first words that
    was 14 shells started to learn 2 things, and doctor spent 5.6 of its 6.9
    seconds waiting on them. A repo with N lanes over K distinct first words
    owes K spawns."""
    _name_only_on_path(tmp_path, monkeypatch, "python", "pnpm")
    monkeypatch.setattr(config, "SHELL_IS_CMD", True)
    probed = []

    def counted(command, timeout, **popen_kwargs):
        probed.append(command)
        return 9009

    monkeypatch.setattr(procs, "run_bounded", counted)
    admin._start_probe.cache_clear()

    problems = [admin._lane_start_problem(
                    tmp_path, Lane(name=name, command=command, artifact="cov.json",
                         parser="coveragepy", scopes=("py",)))
                for name, command in (("py", "python -m pytest --cov"),
                                      ("py2", "python -m pytest --cov=lib"),
                                      ("js", "pnpm vitest run --coverage"))]

    assert probed == ["python --version", "pnpm --version"]
    assert [p.split(":")[0] for p in problems] == ["lane 'py'", "lane 'py2'", "lane 'js'"]
    assert all("9009" in p for p in problems)


# --- and doctor reads the command with the lexer that will run it ------------
#
# The lane check split the command on whitespace while the rest of the tree
# reads it with config.shell_words. Three wrong answers came out of that one
# split: a quoted interpreter path, a runner after `&&`, and a quoted -k value.

def _doctor_lane(command: str, cwd: str = "") -> Lane:
    return Lane(name="py", command=command, artifact="cov.json",
                parser="coveragepy", scopes=("py",), cwd=cwd)


def _python_at_a_spaced_path(tmp_path) -> str:
    """A real interpreter under a directory whose name holds a space. copy()
    carries the executable bit, so which() answers for it on POSIX too."""
    home = tmp_path / "spacey dir"
    home.mkdir()
    target = home / os.path.basename(sys.executable)
    shutil.copy(sys.executable, target)
    return target.as_posix()


def test_doctor_reads_a_quoted_interpreter_path_as_one_word(tmp_path):
    """The reported shape: an absolute python under Program Files. The split
    named '"C:/Program', which resolves nowhere, so doctor failed a lane whose
    interpreter is installed, on disk and resolvable by which()."""
    path = _python_at_a_spaced_path(tmp_path)
    assert shutil.which(path), "the fixture interpreter has to resolve"

    problems = _lane_command_problems(tmp_path, _doctor_lane(f'"{path}" -m pytest --cov'))

    assert problems == []


def test_doctor_flags_a_missing_runner_in_a_chained_segment(tmp_path):
    """Only the first word was checked, so a lane chaining a second command
    passed doctor and died at the second step 40 minutes in."""
    command = "npm run build && no-such-runner-anywhere vitest run --coverage"

    problems = _lane_command_problems(tmp_path, _doctor_lane(command))

    assert [p for p in problems if "no-such-runner-anywhere" in p], problems


def test_doctor_names_one_missing_runner_per_segment(tmp_path):
    """A first segment that resolves leaves exactly the second one's finding."""
    command = f'"{sys.executable}" -m pytest --cov && no-such-runner-anywhere report'

    problems = _lane_command_problems(tmp_path, _doctor_lane(command))

    assert problems == ["lane 'py': executable 'no-such-runner-anywhere' "
                        "does not resolve on PATH"]


@pytest.mark.parametrize("shape", ['("{py}" -m pytest --cov) > lane.log',
                                   '"{py}" -m pytest --cov &2>err.log "{py}" -m coverage json'])
def test_doctor_under_cmd_names_the_program_cmd_exe_starts(tmp_path, monkeypatch, shape):
    """cmd.exe starts python in a block's `(python ...)` and after `&2>err.log`,
    where the 2 is a handle because `&` stands before it (verified argv). Doctor
    read `(C:/.../python` and `2` as runners and failed a lane that runs."""
    monkeypatch.setattr(config, "SHELL_IS_CMD", True)
    command = shape.format(py=sys.executable)

    assert _lane_command_problems(tmp_path, _doctor_lane(command)) == []


def test_doctor_says_nothing_about_a_test_path_inside_a_quoted_value(tmp_path):
    """-k "tests/gone.py or x" is one argument to pytest, not a file the repo
    owes. The split read '"tests/gone.py' as a named script and doctor failed a
    lane that runs."""
    command = f'"{sys.executable}" -m pytest -k "tests/gone.py or x"'

    assert _lane_command_problems(tmp_path, _doctor_lane(command)) == []


# --- and a launcher the repo carries is read from where the lane runs --------
#
# which() reads a relative first word against the PROCESS cwd. Now that init
# writes `.venv\Scripts\python.exe` into the lane, that made doctor's answer
# depend on the directory doctor was invoked from, and the lane never runs
# there: lanes.py starts it with cwd=root/lane.cwd.

def _launcher_under(cwd: Path, *parts: str) -> str:
    """A committed launcher's two halves: the file on disk under the directory
    the lane runs in, and the relative word the lane names it by."""
    launcher = cwd.joinpath(*parts)
    launcher.parent.mkdir(parents=True, exist_ok=True)
    launcher.write_text("", encoding="utf-8")
    return os.sep.join(parts)


def test_a_launcher_the_repo_carries_resolves_from_any_directory(tmp_path, monkeypatch):
    """The lane init just wrote, checked from outside the repo. which() found
    no `.venv\\Scripts\\python.exe` under the directory doctor happened to
    start in, so `crapkit doctor --repo <path>` failed a config that runs — and
    mcp_server._run_cli spawns exactly that call with no cwd=, so the MCP
    doctor tool answered every repo but the server's own with a false FAIL."""
    repo = tmp_path / "repo"
    repo.mkdir()
    word = _launcher_under(repo, ".venv", *admin._VENV_LAUNCHER)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)

    problems = _lane_command_problems(repo, _doctor_lane(f"{word} -m pytest --cov"))

    assert problems == []


def test_a_launcher_the_repo_does_not_carry_is_still_a_problem(tmp_path, monkeypatch):
    """The other half: reading the word from the lane's directory must not turn
    into reading it nowhere. A config naming a venv this checkout never built
    still fails doctor, which is the finding that sends the reader to
    `python -m venv`."""
    repo = tmp_path / "repo"
    repo.mkdir()
    word = os.sep.join((".venv", *admin._VENV_LAUNCHER))
    monkeypatch.chdir(tmp_path)

    problems = _lane_command_problems(repo, _doctor_lane(f"{word} -m pytest --cov"))

    # The word is quoted as the config spells it, one backslash each on Windows.
    assert problems == [f"lane 'py': executable '{word}' does not resolve on PATH"]


def test_a_launcher_is_read_from_the_directory_the_lane_runs_in(tmp_path, monkeypatch):
    """A lane with a cwd names its launcher from that cwd, not from the repo
    root, because that is where lanes.py starts it. Spelled with the separator
    a hand-written config may carry, which is the other half of the check."""
    repo = tmp_path / "repo"
    (repo / "web").mkdir(parents=True)
    _launcher_under(repo / "web", ".venv", *admin._VENV_LAUNCHER)
    word = "/".join((".venv", *admin._VENV_LAUNCHER))
    monkeypatch.chdir(tmp_path)

    lane = _doctor_lane(f"{word} -m pytest --cov", cwd="web")

    assert _lane_command_problems(repo, lane) == []


# --- bound timeout and cleanup after the fixture is ready -------------------
# Process creation and interpreter startup precede the command's timeout.
# The lifecycle cases below measure from the real wait, then require that the
# timeout stopped the sleeper before its normal completion marker.
_TIMEOUT = 2
_CEILING = 5


def _sleeping_interpreter(tmp_path, monkeypatch, command: str) -> None:
    """A `python` first on PATH that outlives the probe's timeout. It does not
    exec, so the shell stays between the probe and the sleeper: killing the
    shell leaves the sleeper holding whatever the shell handed it."""
    shim_dir = tmp_path / "slow"
    shim_dir.mkdir()
    if os.name == "nt":
        (shim_dir / "python.bat").write_text(f"@echo off\n{command}\n", encoding="utf-8")
    else:
        shim = shim_dir / "python"
        shim.write_text(f"#!/bin/sh\n{command}\n", encoding="utf-8")
        shim.chmod(0o755)
    monkeypatch.setenv("PATH", os.pathsep.join([str(shim_dir), os.environ.get("PATH", "")]))


# --- and the deadline has to kill the tree, not just the shell ---------------
#
# The shell is the child; the program it started is a grandchild. Killing the
# shell returns the wall clock to the caller and leaves the program running
# with nothing waiting on it: `mutate` scored the mutant killed and left its
# suite running, one per mutant, all of them at once on the default path.

_ORPHAN_SLEEP = 30      # long enough that a survivor is unmistakable
_ORPHAN_POLL = 3.0


def _process_lister() -> str:
    return "powershell" if os.name == "nt" else "ps"


_COUNT_PYTHON = ("Get-CimInstance Win32_Process | "
                 "Where-Object { $_.Name -eq 'python.exe' -and $_.CommandLine -like '*%s*' } "
                 "| Measure-Object | Select-Object -ExpandProperty Count")


def _alive(token: str) -> bool:
    """Is a process whose command line holds this token still running? The
    Windows query filters on python.exe, so the PowerShell being asked - whose
    own command line carries the token - is not counted as the answer."""
    import subprocess

    if os.name == "nt":
        out = subprocess.run(["powershell", "-NoProfile", "-Command", _COUNT_PYTHON % token],
                             capture_output=True, text=True)
        return out.stdout.strip() not in ("", "0")
    out = subprocess.run(["ps", "-eo", "args"], capture_output=True, text=True)
    return token in out.stdout


def _gone(token: str) -> bool:
    """Nothing is running that token, giving a dying tree a moment to go."""
    deadline = time.time() + _ORPHAN_POLL
    while time.time() < deadline:
        if not _alive(token):
            return True
        time.sleep(0.2)
    return not _alive(token)


def _long_sleeper(tmp_path, startup_delay=0) -> tuple:
    """A command that reports it started and then outlives any timeout. Run
    through the shell, so the interpreter is the shell's child: the orphan.

    The script name is unique per test because the question is asked of the
    whole machine: a second checkout running this same suite answers a shared
    command line, and the test would read someone else's sleeper as a leak.
    """
    script = tmp_path / f"orphan_{uuid.uuid4().hex}.py"
    script.write_text("import pathlib, time\n"
                      f"time.sleep({startup_delay})\n"
                      "pathlib.Path(__file__).with_suffix('.started').touch()\n"
                      f"time.sleep({_ORPHAN_SLEEP})\n"
                      "pathlib.Path(__file__).with_suffix('.finished').touch()\n", encoding="utf-8")
    return f'"{sys.executable}" "{script}"', script.name, script.with_suffix(".started")


_NO_LISTER = shutil.which(_process_lister()) is None


@pytest.mark.skipif(_NO_LISTER, reason="no process list to ask on this machine")
@pytest.mark.parametrize("startup_delay", [0, _TIMEOUT + 1], ids=["ready", "delayed"])
def test_a_timed_out_mutant_takes_its_whole_process_tree_with_it(tmp_path, monkeypatch, startup_delay):
    """The timeout says the mutant is dead. A mutation command still running
    after that is a whole test suite the run stopped counting on: sixteen
    mutants on one worker put sixteen of them on the machine at once."""
    command, token, started = _long_sleeper(tmp_path, startup_delay)
    (tmp_path / "m.py").write_text("flag = True\n", encoding="utf-8")
    cfg = types.SimpleNamespace(mutation_command=command, mutation_timeout_seconds=_TIMEOUT)
    mutant = Mutant("m.py", 1, "flag = True", "flag = False", "True -> False")

    observed = _timeout_after_start(monkeypatch, started)
    assert mutate_pool.run_one(tmp_path, cfg, mutant) is mutate_pool.MutantVerdict.TIMED_OUT
    assert time.perf_counter() - observed["start"] < _CEILING
    assert observed["timed_out"] == [_TIMEOUT]
    assert started.is_file(), "the command never started: this proved nothing"
    assert not started.with_suffix(".finished").exists(), "the suite ran to normal completion"
    assert _gone(token), "the mutation command outlived the timeout that killed it"
    assert (tmp_path / "m.py").read_text(encoding="utf-8") == "flag = True\n"


def _timeout_after_start(monkeypatch, started):
    """Establish the cleanup fixture before starting its unchanged deadline."""
    original = procs._wait_command
    observed = {"timed_out": []}

    def wait(process, timeout):
        deadline = time.monotonic() + _ORPHAN_SLEEP
        while not started.is_file() and time.monotonic() < deadline:
            assert process.poll() is None, "the launcher exited before fixture startup"
            time.sleep(0.01)
        assert started.is_file(), "the interpreter never became ready for cleanup"
        assert process.poll() is None
        assert timeout == _TIMEOUT
        observed["start"] = time.perf_counter()
        try:
            return original(process, timeout)
        except subprocess.TimeoutExpired as exc:
            observed["timed_out"].append(exc.timeout)
            raise

    monkeypatch.setattr(procs, "_wait_command", wait)
    return observed


@pytest.mark.skipif(_NO_LISTER, reason="no process list to ask on this machine")
@pytest.mark.parametrize("startup_delay", [0, _TIMEOUT + 1], ids=["ready", "delayed"])
def test_the_probe_kills_the_interpreter_it_stopped_waiting_for(tmp_path, monkeypatch, startup_delay):
    """Same leak on init's side: one interpreter per timed-out probe, left
    running under an init that already printed its summary and returned."""
    command, token, started = _long_sleeper(tmp_path, startup_delay)
    _sleeping_interpreter(tmp_path, monkeypatch, command)
    monkeypatch.setattr(admin, "_PROBE_TIMEOUT_SECONDS", _TIMEOUT)
    observed = _timeout_after_start(monkeypatch, started)

    assert _pytest_cov_probe("python -m pytest --cov") is True
    assert time.perf_counter() - observed["start"] < _CEILING
    assert observed["timed_out"] == [_TIMEOUT], "cleanup must follow the real probe timeout"
    assert started.is_file(), "the interpreter never started: this proved nothing"
    assert not started.with_suffix(".finished").exists(), "the interpreter ran to normal completion"
    assert _gone(token), "the probe left its interpreter running"


def test_a_named_script_that_left_the_repo_is_a_problem(tmp_path):
    """The rot doctor exists for: the lane still names scripts/run_gone.py and
    the file is gone. Named, not executed."""
    problems = _lane_command_problems(tmp_path, _doctor_lane(f"{sys.executable} scripts/run_gone.py --cov"))
    assert problems == [f"lane 'py': command names 'scripts/run_gone.py', which does not exist"]


def test_an_empty_segment_names_no_problem(tmp_path):
    """A trailing operator leaves an empty segment; there is no runner in it
    to resolve and nothing it names."""
    from crapkit.cli import admin
    from crapkit.lane_command import LaunchSpec

    assert admin._segment_problems("py", LaunchSpec(tmp_path), []) == []

# --- which interpreter init writes into the config ---------------------------

def _repo(tmp_path, *names: str):
    for name in names:
        (tmp_path / name).write_text("", encoding="utf-8")
    return tmp_path


def test_a_lockfile_makes_init_write_the_managers_own_python(tmp_path):
    assert admin._interpreter(_repo(tmp_path, "uv.lock")) == "uv run python"
    assert admin._interpreter(_repo(tmp_path, "poetry.lock")) == "uv run python", \
        "first match wins, and uv.lock is still there"


def test_without_a_lockfile_the_name_that_resolves_is_the_one_written(tmp_path):
    assert admin._interpreter(_repo(tmp_path, "Cargo.lock")) in ("{python}", "python", "python3")


def test_the_interpreter_written_is_a_name_and_never_a_path(tmp_path, monkeypatch):
    """Both halves of the no-lockfile fallback. The assertion beside this one
    (`in ("python", "python3")`) passes on either, so a refactor to
    `shutil.which("python") or "python3"` — which returns THIS machine's
    absolute path, the thing the docstring forbids — would keep the suite
    green while init committed that path into a shared crapkit.toml."""
    monkeypatch.setattr(admin, "find", lambda name: None)
    assert admin._interpreter(tmp_path) == "python3"

    monkeypatch.setattr(admin, "find", lambda name: "/usr/bin/" + name)
    assert admin._interpreter(tmp_path) == "{python}"


def test_the_manager_prefixes_the_name_the_fallback_chose(tmp_path, monkeypatch):
    """The prefix and the name are two answers, not one. On a Windows PATH that
    carries only the launcher, a managed repo gets `uv run py` — writing
    `uv run python` there would name a word neither the manager nor the shell
    can start."""
    _name_only_on_path(tmp_path, monkeypatch, "py")

    assert admin._interpreter(_repo(tmp_path, "uv.lock")) == "uv run py"


def test_the_lockfiles_init_reads_are_the_ones_it_looks_for(tmp_path):
    _repo(tmp_path, "pdm.lock", "package-lock.json")

    assert admin._present_lockfiles(tmp_path) == frozenset({"pdm.lock"})


# --- the virtualenv the repo carries -----------------------------------------
#
# `python -m pytest` binds to whatever venv the shell has active. A library
# whose own .venv holds pytest, on a machine whose PATH python holds none, got
# a lane naming that PATH python: init exited 0, doctor called the config
# clean, and the first `crapkit coverage` exited 5 on "No module named pytest".

_VENV_WORD = "{python:.venv}"


def _fake_venv(root, *parts: str):
    """A directory that looks like a virtualenv: the `pyvenv.cfg` marker and a
    launcher where this OS keeps it. The launcher is an empty file, because
    whether it imports pytest is the probe's answer and every test here hands
    that in."""
    venv = root.joinpath(*parts)
    bindir = venv / ("Scripts" if os.name == "nt" else "bin")
    bindir.mkdir(parents=True)
    (venv / "pyvenv.cfg").write_text("home = /usr\n", encoding="utf-8")
    (bindir / ("python.exe" if os.name == "nt" else "python")).write_text("", encoding="utf-8")
    return venv


def _pytest_imports(monkeypatch, answer: bool) -> None:
    monkeypatch.setattr(admin, "_imports_pytest", lambda launcher: answer)


def test_the_repos_own_venv_is_the_interpreter_the_lane_gets(tmp_path, monkeypatch):
    _fake_venv(tmp_path, ".venv")
    _pytest_imports(monkeypatch, True)

    assert admin._repo_venv_python(tmp_path) == _VENV_WORD


def test_a_venv_directory_without_the_marker_is_not_a_venv(tmp_path, monkeypatch):
    """`venv/` is also an ordinary package name. pyvenv.cfg is what makes the
    directory an environment, and without it the launcher is somebody's source
    file."""
    (tmp_path / "venv" / ("Scripts" if os.name == "nt" else "bin")).mkdir(parents=True)
    _pytest_imports(monkeypatch, True)

    assert admin._repo_venv_python(tmp_path) is None


def test_a_venv_that_cannot_import_pytest_is_refused(tmp_path, monkeypatch):
    """An environment without the suite's runner is not the environment the
    lane wants, and naming it would trade one broken lane for another."""
    _fake_venv(tmp_path, ".venv")
    _pytest_imports(monkeypatch, False)

    assert admin._repo_venv_python(tmp_path) is None


def test_a_scopes_own_venv_counts_too(tmp_path, monkeypatch):
    """A repo whose python sits one level down keeps its venv down there with
    it. init already sniffed the scopes, so the answer costs nothing."""
    _fake_venv(tmp_path, "api", ".venv")
    _pytest_imports(monkeypatch, True)

    assert admin._repo_venv_python(tmp_path) is None, "not a candidate without the scope"
    word = admin._repo_venv_python(tmp_path, ("api",))
    assert word == "{python:api/.venv}"


def test_the_root_venv_wins_over_a_scopes(tmp_path, monkeypatch):
    _fake_venv(tmp_path, ".venv")
    _fake_venv(tmp_path, "api", ".venv")
    _pytest_imports(monkeypatch, True)

    assert admin._repo_venv_python(tmp_path, ("api",)) == _VENV_WORD


def test_the_venv_beats_a_bare_name_and_loses_to_a_lockfile(tmp_path, monkeypatch):
    """The lockfile is the repo saying which environment is right, and its
    manager's `run` already binds to one. The venv answers the case where the
    repo said nothing and a bare `python` picked the shell's."""
    _fake_venv(tmp_path, ".venv")
    _pytest_imports(monkeypatch, True)

    assert admin._interpreter(tmp_path) == _VENV_WORD

    (tmp_path / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    assert admin._interpreter(tmp_path) == "uv run python"


def test_a_repo_with_no_venv_still_gets_a_bare_name(tmp_path):
    assert admin._interpreter(tmp_path) in ("{python}", "python", "python3", "py")


def test_the_venv_word_survives_the_config_it_is_written_into(tmp_path, monkeypatch):
    r"""crapkit.toml is TOML, where `\` is a string escape, and cmd.exe reads an
    unquoted `/` as the end of the command name. The token holds neither, and
    the config loader hands back the launcher that runs on the OS reading it."""
    from crapkit.config import load_config_text

    _fake_venv(tmp_path, ".venv")
    _pytest_imports(monkeypatch, True)
    word = admin._repo_venv_python(tmp_path)

    (lane,) = load_config_text(
        "[[scope]]\nname = 'pkg'\npaths = ['pkg']\nlanguages = ['python']\n"
        f'[[lane]]\nname = "py"\ncommand = "{word} -m pytest --cov"\n'
        'artifact = "cov.json"\nparser = "coveragepy"\nscopes = ["pkg"]\n').lanes

    launcher = os.sep.join((".venv", *admin._VENV_LAUNCHER))
    assert lane.command == f"{launcher} -m pytest --cov", lane.command
    assert is_python(first_word(lane.command)), "the probe has to read it as a python"


@pytest.mark.parametrize("layout", [("Scripts", "python.exe"), ("bin", "python")])
def test_the_venv_word_is_the_same_whichever_os_writes_it(tmp_path, monkeypatch, layout):
    r"""init on Windows and init on Linux commit one line, and each OS reads it
    as its own launcher. The Windows author's `.venv\Scripts\python.exe`
    failed every lane of a Linux checkout that carried its own .venv, and the
    Linux author's `.venv/bin/python` failed on Windows."""
    from crapkit.lane_command import expand_launchers

    monkeypatch.setattr(admin, "_VENV_LAUNCHER", layout)
    venv = tmp_path / ".venv"
    (venv / layout[0]).mkdir(parents=True)
    (venv / "pyvenv.cfg").write_text("home = /usr\n", encoding="utf-8")
    (venv / layout[0] / layout[1]).write_text("", encoding="utf-8")
    _pytest_imports(monkeypatch, True)

    word = admin._repo_venv_python(tmp_path)

    assert word == "{python:.venv}"
    assert expand_launchers(word, windows=True) == ".venv\\Scripts\\python.exe"
    assert expand_launchers(word, windows=False) == ".venv/bin/python"


def test_the_pytest_import_probe_asks_a_real_interpreter():
    assert admin._imports_pytest(Path(sys.executable)) is True


def test_the_pytest_cov_note_names_the_python_it_asked(tmp_path, monkeypatch, capsys):
    """"this python" named nothing. A repo whose own .venv carries pytest-cov
    can still get this note for the `python` a stock PATH answers with, and
    installing a package is then the wrong move: the reader has to be able to
    tell which of the two was asked."""
    _interpreter_shim(tmp_path, monkeypatch, 1)

    _warn_missing_pytest_cov((_lane("python -m pytest --cov"),))

    err = capsys.readouterr().err
    assert "`python`" in err, "the word the lane names"
    assert str(tmp_path) in err, "and where that word resolves on this machine"
    assert "python -P -m pip install pytest-cov" in err, "an install bound to that interpreter"
    assert '"crapkit[py]"' in err


def test_the_install_line_names_the_file_a_lane_path_resolves_to(tmp_path):
    r"""init writes a repo's venv as `.venv\Scripts\python.exe` on Windows, and
    the note's install line carried that word as written: Git Bash ran it as
    `.venvScriptspython.exe`, and from any directory but the lane's no shell
    found it. The note still names the word the lane names."""
    from crapkit.invocation import interpreter_word

    python = tmp_path / ".venv" / "Scripts" / "python.exe"
    python.parent.mkdir(parents=True)
    python.write_bytes(b"")
    word = str(Path(".venv", "Scripts", "python.exe"))

    note = admin._missing_pytest_cov_note("py", word, LaunchSpec(tmp_path))

    assert f"names `{word}`" in note
    assert f"run `{interpreter_word(str(python))} -P -m pip install pytest-cov`" in note


# --- and a runner the LANE's own environment supplies -------------------------
#
# lanes.py starts the lane with {**os.environ, **lane.env}, so a lane that ships
# its own toolchain through [lane.env] PATH runs a runner crapkit's own process
# cannot see. which() was asked with the process environment, so doctor FAILed
# that lane at exit 1 — a red CI check and a README-documented FAIL for a lane
# that works. The lane's cwd was already threaded through this check; its env
# was not.

def _runner_on(directory: Path) -> str:
    """An executable named the way this platform names one, and the word a lane
    would call it by."""
    directory.mkdir(parents=True, exist_ok=True)
    name = "suite.bat" if os.name == "nt" else "suite"
    runner = directory / name
    runner.write_text("", encoding="utf-8")
    runner.chmod(0o755)
    return name


def test_a_runner_the_lanes_own_env_supplies_is_not_a_missing_runner(tmp_path, monkeypatch):
    toolchain = tmp_path / "toolchain"
    word = _runner_on(toolchain)
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    lane = Lane(name="be", command=f"{word} --cov", artifact="cov.json",
                parser="coveragepy", scopes=("be",), env=(("PATH", str(toolchain)),))

    assert _lane_command_problems(tmp_path, lane) == []


def test_a_lane_env_path_replaces_the_process_path_it_is_merged_over(tmp_path, monkeypatch):
    """The other half. `{**os.environ, **lane.env}` means the lane's PATH wins
    outright, so a runner only the PROCESS PATH carries is still a FAIL: reading
    the lane's environment must not turn into reading both."""
    toolchain = tmp_path / "toolchain"
    word = _runner_on(toolchain)
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(toolchain))
    lane = Lane(name="be", command=f"{word} --cov", artifact="cov.json",
                parser="coveragepy", scopes=("be",), env=(("PATH", str(empty)),))

    assert _lane_command_problems(tmp_path, lane) == [
        f"lane 'be': executable {word!r} does not resolve on PATH"]


def test_a_lane_that_declares_no_path_still_asks_the_process_one(tmp_path, monkeypatch):
    """A lane with an env table that says nothing about PATH must keep the
    answer it always had, or every lane setting one unrelated variable breaks."""
    toolchain = tmp_path / "toolchain"
    word = _runner_on(toolchain)
    monkeypatch.setenv("PATH", str(toolchain))
    lane = Lane(name="be", command=f"{word} --cov", artifact="cov.json",
                parser="coveragepy", scopes=("be",), env=(("CI", "1"),))

    assert _lane_command_problems(tmp_path, lane) == []


def test_a_mis_cased_path_key_is_read_the_way_the_child_will_read_it(tmp_path, monkeypatch):
    """`Path` and `PATH` are one name to Windows and two to POSIX, and doctor has
    to answer whichever one the lane's child process will. lanes.py merges
    `{**os.environ, **lane.env}`, so on POSIX a lane declaring `Path` leaves the
    process `PATH` in place and really runs on it: reading the mis-cased key
    there would FAIL a runner that resolves, which is the false FAIL this whole
    check was written to remove."""
    toolchain = tmp_path / "toolchain"
    word = _runner_on(toolchain)
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    lane = Lane(name="be", command=f"{word} --cov", artifact="cov.json",
                parser="coveragepy", scopes=("be",), env=(("Path", str(toolchain)),))

    problems = _lane_command_problems(tmp_path, lane)

    if os.name == "nt":
        assert problems == [], "cmd.exe starts the runner off the lane's own Path"
    else:
        assert problems == [
            f"lane 'be': executable {word!r} does not resolve on PATH"], (
            "POSIX reads PATH alone, so the lane runs on the process PATH here")


# Which key names the PATH on which platform is the launch spec's rule, pinned
# in test_lane_command.py; these tests pin the doctor finding it decides.

def test_a_mis_cased_path_key_does_not_hide_the_process_path_from_posix(tmp_path,
                                                                        monkeypatch):
    """The other side of the same merge: on POSIX the runner the PROCESS PATH
    carries is the one the lane starts, whatever `Path` says. On Windows the
    lane's own value wins and that runner is out of reach."""
    toolchain = tmp_path / "toolchain"
    word = _runner_on(toolchain)
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(toolchain))
    lane = Lane(name="be", command=f"{word} --cov", artifact="cov.json",
                parser="coveragepy", scopes=("be",), env=(("Path", str(empty)),))

    problems = _lane_command_problems(tmp_path, lane)

    if os.name == "nt":
        assert problems == [
            f"lane 'be': executable {word!r} does not resolve on PATH"]
    else:
        assert problems == []
