"""How a lane starts and how its command reads: the directory and environment its
child gets, the step that runs pytest, and the python heading that step.

lanes.py starts the lane from these and names that python in its missing
pytest-cov hint; doctor resolves words and asks that python whether pytest-cov
imports. Both read the lane through lane_command, so the rules are pinned here
once rather than through either caller's privates.
"""
import os
from pathlib import Path

import pytest

from crapkit.config import Lane
from crapkit.lane_command import (first_word, is_python, launch_spec, pytest_head,
                                  pytest_python, pytest_step)


# --- only a python running pytest can be asked about pytest_cov ---------------
#
# The probe assumed the first word is an interpreter. `coverage run -m pytest
# --cov=pylib && coverage json` starts with `coverage`, so it shelled
# `coverage -c "import pytest_cov"`, read coverage's own argument error as a
# missing package, and printed the pip note where pytest_cov imports fine.

@pytest.mark.parametrize("command, python", [
    ("python -m pytest --cov", "python"),
    ("python3 -m pytest --cov", "python3"),
    ("py -3 -m pytest --cov", "py"),
    ("/usr/bin/python3.12 -m pytest --cov", "/usr/bin/python3.12"),
    ('"C:/Program Files/Python311/python.exe" -m pytest --cov', "C:/Program Files/Python311/python.exe"),
    ("npm run build && python -m pytest --cov", "python"),
    ("cd web && python -m pytest --cov=src", "python"),
    ("set X=1 && python -m pytest --cov=src", "python"),
    ("coverage run -m pytest --cov=pylib && coverage json", None),
    ("tox -e py311 -- --cov", None),  # no pytest on the line at all
    ("npx vitest run --coverage", None),
    ("uv run python -m pytest --cov", None),
    ("pytest --cov=src", None),
])
def test_only_a_python_heading_the_pytest_step_is_named(command, python):
    assert pytest_python(command) == python


def test_the_pytest_step_is_the_segment_holding_pytest():
    assert pytest_step("npm run build && python -m pytest --cov && coverage json") == \
        ["python", "-m", "pytest", "--cov"]
    assert pytest_step("npx vitest run --coverage") == []


@pytest.mark.parametrize("command, head", [
    ("cd pkg && uv run python -m pytest --cov", "uv"),
    ("coverage run -m pytest --cov=pylib", "coverage"),
    ("npx vitest run --coverage", "npx"),
])
def test_the_head_is_the_word_in_front_of_pytest_or_else_the_first_word(command, head):
    assert pytest_head(command) == head


def test_a_quoted_interpreter_path_is_one_first_word():
    assert first_word('"C:/Program Files/py/python.exe" -m pytest') == "C:/Program Files/py/python.exe"
    assert first_word("") == ""


@pytest.mark.parametrize("word, python", [
    ("python", True), ("python3", True), ("py", True), ("python3.12", True),
    ("C:/Program Files/Python311/python.exe", True), (".venv/bin/python", True),
    ("pytest", False), ("uv", False), ("coverage", False), ("pypy", False),
])
def test_a_python_is_named_by_the_last_segment_of_the_word(word, python):
    assert is_python(word) is python


# --- where the lane's child starts, and what it sees ---------------------------
#
# lanes.py starts the lane from `root / cwd` with `{**os.environ, **lane.env}`,
# and doctor used to rebuild each half by hand: the cwd three times, the PATH
# key rule once, in a mirror of the merge. The launch spec is the one copy.

def _lane(**fields) -> Lane:
    return Lane(name="be", command="runner --cov", artifact="cov.json",
                parser="coveragepy", scopes=("be",), **fields)


def test_the_child_starts_in_the_lanes_cwd_under_the_root(tmp_path):
    assert launch_spec(tmp_path, _lane(cwd="web")).cwd == tmp_path / "web"
    assert launch_spec(tmp_path, _lane()).cwd == tmp_path


def test_the_lanes_env_is_merged_over_the_process_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("CRAPKIT_SPEC_SET", "process")
    monkeypatch.setenv("CRAPKIT_SPEC_KEPT", "process")

    env = launch_spec(tmp_path, _lane(env=(("CRAPKIT_SPEC_SET", "lane"),))).child_env()

    assert (env["CRAPKIT_SPEC_SET"], env["CRAPKIT_SPEC_KEPT"]) == ("lane", "process")


def test_a_lane_that_adds_nothing_inherits_all_but_its_stdio_encoding(tmp_path):
    """test_lane_child_stdio.py says why a child's stdio is UTF-8."""
    assert launch_spec(tmp_path, _lane()).popen_kwargs() == {
        "cwd": tmp_path, "env": {**os.environ, "PYTHONIOENCODING": "utf-8"}}


def test_what_a_caller_adds_goes_over_the_lanes_own(tmp_path):
    """The flake retest hands its test ids to the command through the
    environment, on top of whatever the lane itself sets."""
    assert launch_spec(tmp_path, _lane(env=(("A", "lane"),))).child_env({"A": "retest"})["A"] == \
        "retest"
    assert launch_spec(tmp_path, _lane()).popen_kwargs({"B": "1"})["env"]["B"] == "1"


def test_lanes_with_one_cwd_and_env_share_one_spec(tmp_path):
    """What a probe memo keys on: two lanes whose children start the same way
    get one answer, and a different env is a different question."""
    first = launch_spec(tmp_path, _lane())
    second = launch_spec(tmp_path, Lane(name="ui", command="pnpm vitest", artifact="ui.json",
                                        parser="istanbul", scopes=("ui",)))

    assert first == second and hash(first) == hash(second)
    assert launch_spec(tmp_path, _lane(env=(("CI", "1"),))) != first


def test_only_windows_reads_a_mis_cased_key_as_the_path(tmp_path):
    """`Path` and `PATH` are one name to Windows and two to POSIX. The merge is
    a plain dict update, so on POSIX a lane declaring `Path` adds a second
    variable and really runs on the process PATH. Both branches on one machine,
    since a platform-gated assertion only exercises the half that machine runs."""
    spec = launch_spec(tmp_path, _lane(env=(("Path", "/opt/bin"),)))

    assert spec.path(windows=True) == "/opt/bin"
    assert spec.path(windows=False) is None


def test_the_exact_key_is_the_lanes_path_on_either_platform(tmp_path):
    spec = launch_spec(tmp_path, _lane(env=(("PATH", "/opt/bin"),)))

    assert spec.path(windows=True) == "/opt/bin"
    assert spec.path(windows=False) == "/opt/bin"


def test_a_lane_that_declares_no_path_leaves_the_process_one(tmp_path):
    assert launch_spec(tmp_path, _lane(env=(("CI", "1"),))).path() is None


def _runner_on(directory: Path) -> str:
    """An executable named the way this platform names one, and the word a lane
    would call it by."""
    directory.mkdir(parents=True, exist_ok=True)
    name = "suite.bat" if os.name == "nt" else "suite"
    runner = directory / name
    runner.write_text("", encoding="utf-8")
    runner.chmod(0o755)
    return name


def test_a_word_with_a_separator_resolves_from_the_lanes_cwd(tmp_path, monkeypatch):
    """The shell reads a path from the directory the lane runs in, and which()
    reads it from wherever this process stands."""
    repo = tmp_path / "repo"
    name = _runner_on(repo / "web" / "bin")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    word = os.path.join("bin", name)

    assert launch_spec(repo, _lane(cwd="web")).resolve(word) == str(repo / "web" / word)
    assert launch_spec(repo, _lane()).resolve(word) is None


def test_a_bare_name_resolves_on_the_lanes_own_path(tmp_path, monkeypatch):
    toolchain = tmp_path / "toolchain"
    name = _runner_on(toolchain)
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))

    found = launch_spec(tmp_path, _lane(env=(("PATH", str(toolchain)),))).resolve(name)

    assert found is not None and Path(found).parent == toolchain
    assert launch_spec(tmp_path, _lane()).resolve(name) is None


# --- where cmd.exe finds a bare word --------------------------------------------
#
# cmd.exe looks in the directory it starts in before it reads PATH, unless the
# child's environment sets NoDefaultCurrentDirectoryInExePath. which() on
# Windows looks in this process's directory instead, so a bare `runcov` beside
# the lane passed doctor from the root and FAILed it from src/pkg. `windows=True`
# runs cmd.exe's search on any host: it reads nothing but the file system.

_CMD_PATHEXT = ".COM;.EXE;.BAT;.CMD"


def _batch_file(directory: Path, stem: str) -> None:
    """`stem.BAT`, spelled the way PATHEXT spells the extension, so a
    case-sensitive file system finds it as cmd.exe would."""
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{stem}.BAT").write_text("@exit /b 0\n", encoding="utf-8")


@pytest.fixture
def cmd_env(tmp_path, monkeypatch):
    """A PATH holding nothing, the stock PATHEXT, and no opt-out of the
    directory search, whatever the machine running the test sets."""
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    monkeypatch.setenv("PATHEXT", _CMD_PATHEXT)
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    return empty


def test_a_bare_word_in_the_lanes_cwd_resolves_wherever_this_process_stands(
        tmp_path, monkeypatch, cmd_env):
    repo = tmp_path / "repo"
    _batch_file(repo / "web", "runcov")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    spec = launch_spec(repo, _lane(cwd="web"))
    cmd_finds = str(repo / "web" / "runcov.BAT") if os.name == "nt" else None

    assert spec.resolve("runcov") == cmd_finds
    assert spec.resolve("runcov", windows=True) == str(repo / "web" / "runcov.BAT")


def test_a_bare_word_in_this_processs_directory_does_not_resolve(tmp_path, monkeypatch, cmd_env):
    """The empty and `.` PATH entries are cmd.exe's to read against the
    directory the lane starts in, not this one."""
    _batch_file(tmp_path / "doctor-cwd", "runcov")
    monkeypatch.chdir(tmp_path / "doctor-cwd")
    monkeypatch.setenv("PATH", ";".join(["", ".", str(cmd_env)]))
    (tmp_path / "repo").mkdir()
    spec = launch_spec(tmp_path / "repo", _lane())

    assert spec.resolve("runcov") is None
    assert spec.resolve("runcov", windows=True) is None


@pytest.mark.parametrize("declared_by", ["lane", "process"])
def test_no_default_current_directory_leaves_the_lanes_cwd_unsearched(
        tmp_path, monkeypatch, cmd_env, declared_by):
    _batch_file(tmp_path, "runcov")
    opt_out = ("NoDefaultCurrentDirectoryInExePath", "1")
    if declared_by == "process":
        monkeypatch.setenv(*opt_out)
    spec = launch_spec(tmp_path, _lane(env=(opt_out,) if declared_by == "lane" else ()))

    assert spec.resolve("runcov", windows=True) is None
    assert launch_spec(tmp_path, _lane()).resolve("runcov", windows=True) == \
        (None if declared_by == "process" else str(tmp_path / "runcov.BAT"))


def test_cmd_tries_each_pathext_extension_on_each_path_entry(tmp_path, cmd_env):
    toolchain = tmp_path / "toolchain"
    _batch_file(toolchain, "runcov")
    (tmp_path / "repo").mkdir()
    spec = launch_spec(tmp_path / "repo", _lane(env=(("Path", f'"{toolchain}"'),)))

    assert spec.resolve("runcov", windows=True) == str(toolchain / "runcov.BAT")
    assert spec.resolve("runcov.BAT", windows=True) == str(toolchain / "runcov.BAT")
    assert spec.resolve("runcov.exe", windows=True) is None


def test_a_child_environment_without_pathext_gets_cmds_default(tmp_path, monkeypatch, cmd_env):
    _batch_file(tmp_path, "runcov")
    monkeypatch.delenv("PATHEXT")

    assert launch_spec(tmp_path, _lane()).resolve("runcov", windows=True) == \
        str(tmp_path / "runcov.BAT")


def test_sh_reads_a_bare_name_from_path_alone(tmp_path, monkeypatch, cmd_env):
    """`windows=False` is sh's search: the lane's PATH, never its directory."""
    toolchain = tmp_path / "toolchain"
    name = _runner_on(toolchain)
    _runner_on(tmp_path)
    monkeypatch.chdir(cmd_env)

    found = launch_spec(tmp_path, _lane(env=(("PATH", str(toolchain)),))).resolve(name, windows=False)

    assert found is not None and Path(found).parent == toolchain
    assert launch_spec(tmp_path, _lane()).resolve(name, windows=False) is None


def test_a_relative_path_entry_is_read_from_the_lanes_cwd(tmp_path, cmd_env):
    repo = tmp_path / "repo"
    _batch_file(repo / "web" / "bin", "runcov")
    spec = launch_spec(repo, _lane(cwd="web", env=(("PATH", "bin"),
                                                   ("NoDefaultCurrentDirectoryInExePath", "1"))))

    assert spec.resolve("runcov", windows=True) == str(repo / "web" / "bin" / "runcov.BAT")


# --- the lane lint: what config load refuses in a lane's command ----------------
#
# One table from (parser, full_suite, command, dialect, the lane directory's
# pytest testpaths) to findings. The dialect is named per row, so both readings
# run on every CI leg. Each refusal is spelled out in full here: the sentences
# are the ones config load raised before the lint moved, byte for byte.

_QUOTE_HINT = " (cmd.exe does not treat ' as a quote: write the value in double quotes)"


def _narrows(tok: str, hint: str = "") -> tuple[str, str]:
    return ("fail",
            f"lane 'py': positional argument '{tok}' narrows a full-suite coverage run; "
            f"drop it, attach it to the flag it belongs to (-n8, --numprocesses=8), "
            f"or set full_suite = false deliberately{hint}; a suite whose "
            f"testpaths cannot be collected in one process needs one lane per testpath, "
            f"each with full_suite = false and its own artifact")


def _filters(tok: str) -> tuple[str, str]:
    return ("fail",
            f"lane 'py': file filter '{tok}' combined with --coverage silently narrows "
            f"the coverage include set; drop the filter or use a dedicated config")


def _cannot_split(step: str) -> tuple[str, str]:
    return ("warn",
            f"lane 'py': sh cannot split the script in `{step}`, since a quote or an escape in it "
            "never closes, so crapkit reads nothing inside it: the full-suite guard, the pytest-cov "
            "probe and the coverage data-file check all pass it unjudged; fix its quoting")


SH, CMD = False, True
LINT_TABLE = [
    # (parser, full_suite, command, dialect, testpaths, findings)
    ("coveragepy", True, "python -m pytest tests/unit --cov=app", SH, None, [_narrows("tests/unit")]),
    ("coveragepy", True, "python -m pytest --cov=app", SH, None, []),
    ("coveragepy", True, "pytest --cov=app -n 8", SH, None, []),
    ("coveragepy", True, "pytest --cov=app -n8", SH, None, []),
    ("coveragepy", True, "pytest --cov=app --numprocesses=8", SH, None, []),
    ("coveragepy", True, "pytest tests --cov=app", SH, ["tests"], []),
    ("coveragepy", True, "pytest ./tests/ --cov=app", SH, ["tests"], []),
    ("coveragepy", True, "pytest tests --cov=app", SH, ["tests", "integration"], [_narrows("tests")]),
    ("coveragepy", True, "pytest tests extra --cov=app", SH, ["tests"], [_narrows("extra")]),
    ("coveragepy", True, "pytest --cov=app && pytest tests/e2e --cov-append", SH, None,
     [_narrows("tests/e2e")]),
    ("coveragepy", True, "pytest --cov=app & pytest tests/e2e --cov-append", CMD, None,
     [_narrows("tests/e2e")]),
    ("coveragepy", True, "bash -c 'pytest tests/unit --cov=app'", SH, None, [_narrows("tests/unit")]),
    ("coveragepy", True, "bash -c \"pytest 'tests --cov=app\"", SH, None,
     [_cannot_split("bash -c \"pytest 'tests --cov=app\"")]),
    ("coveragepy", True, "pytest --cov -m 'not live'", SH, None, []),
    ("coveragepy", True, "pytest --cov -m 'not live'", CMD, None, [_narrows("live'", _QUOTE_HINT)]),
    ("coveragepy", False, "python -m pytest tests/unit --cov=app", SH, None, []),
    ("coveragepy", False, "python -m pytest tests/unit --cov=app", CMD, ["tests"], []),
    ("istanbul", True, "npx vitest run --coverage src/a.test.ts", SH, None, [_filters("src/a.test.ts")]),
    ("istanbul", True, "npx vitest run --coverage src/a.test.ts", CMD, None, [_filters("src/a.test.ts")]),
    ("istanbul", True, "npx vitest run --coverage --config x.ts", SH, None, []),
    ("istanbul", True, "npx vitest run src/a.test.ts", SH, None, []),
    ("istanbul", False, "npm run build && npx vitest run --coverage src/a.ts", SH, None,
     [_filters("src/a.ts")]),
    ("istanbul", True, "node scripts/run-vitest.mjs run --coverage src/a.test.ts", SH, None,
     [_filters("src/a.test.ts")]),
    # The runner a step spells decides, never the lane's parser.
    ("istanbul", True, "pytest tests/unit --cov=app", SH, None, [_narrows("tests/unit")]),
    ("coveragepy", False, "npx vitest run --coverage src/a.test.ts", SH, None,
     [_filters("src/a.test.ts")]),
    ("coveragepy", True, "python -m pytest -- tests", SH, None, [_narrows("tests")]),
    ("coveragepy", True, "python -m pytest -- tests", CMD, None, [_narrows("tests")]),
    ("coveragepy", True, "python -m pytest --cov=app -- tests", SH, None, [_narrows("tests")]),
    ("coveragepy", True, "python -m pytest --cov=app -- tests/unit", SH, None, [_narrows("tests/unit")]),
    ("coveragepy", True, "npm test -- tests/unit", SH, None, []),
]


def _lint_lane(parser: str, full_suite: bool, command: str) -> Lane:
    return Lane(name="py", command=command, artifact="cov.json", parser=parser,
                scopes=("src",), full_suite=full_suite)


@pytest.mark.parametrize("parser, full_suite, command, cmd, testpaths, findings", LINT_TABLE)
def test_the_lane_lint_answers_findings(tmp_path, parser, full_suite, command, cmd, testpaths,
                                        findings):
    from crapkit.lane_command import LaneLint, lint
    if testpaths is not None:
        (tmp_path / "pytest.ini").write_text(f"[pytest]\ntestpaths = {' '.join(testpaths)}\n",
                                             encoding="utf-8")

    found = lint(_lint_lane(parser, full_suite, command), tmp_path, cmd=cmd)

    assert found == tuple(LaneLint("py", severity, message) for severity, message in findings)


def test_without_a_root_a_positional_is_judged_from_the_command_alone(tmp_path):
    from crapkit.lane_command import lint
    (tmp_path / "pytest.ini").write_text("[pytest]\ntestpaths = tests\n", encoding="utf-8")

    found = lint(_lint_lane("coveragepy", True, "pytest tests --cov=app"), None, cmd=SH)

    assert [(f.severity, f.message) for f in found] == [_narrows("tests")]


def test_the_lint_reads_the_testpaths_where_the_lane_runs(tmp_path):
    (tmp_path / "backend").mkdir()
    (tmp_path / "backend" / "pytest.ini").write_text("[pytest]\ntestpaths = tests\n",
                                                     encoding="utf-8")
    from crapkit.lane_command import lint

    at_root = lint(_lint_lane("coveragepy", True, "pytest tests --cov=app"), tmp_path, cmd=SH)
    in_backend = lint(_lint_lane("coveragepy", True, "pytest tests --cov=app")._replace(cwd="backend"),
                      tmp_path, cmd=SH)

    assert [f.severity for f in at_root] == ["fail"]
    assert in_backend == ()


def test_the_refusal_sentences_live_in_lane_command_alone():
    src = Path(__file__).resolve().parents[2] / "src"
    holders = {phrase: sorted(path.relative_to(src).as_posix() for path in src.rglob("*.py")
                              if phrase in path.read_text(encoding="utf-8"))
               for phrase in ("narrows a full-suite coverage run", "silently narrows")}

    assert holders == {"narrows a full-suite coverage run": ["crapkit/lane_command.py"],
                       "silently narrows": ["crapkit/lane_command.py"]}


@pytest.mark.parametrize("module", ["crapkit.lane_command", "crapkit.config"])
def test_each_module_imports_first_in_a_fresh_interpreter(module):
    import subprocess
    import sys

    from hang_guard import HANG_SECONDS

    done = subprocess.run([sys.executable, "-c", f"import {module}"], capture_output=True,
                          text=True, timeout=HANG_SECONDS)

    assert done.returncode == 0, done.stderr


def test_npm_script_running_pytest_checks_positionals_after_dashdash(tmp_path):
    """POSIX/npm `--` is an argument separator, not a flag taking a value:
    `npm run py -- tests` must be caught while `npm run py -- -n 8` stays valid."""
    import json
    from crapkit.lane_command import LaneLint, lint

    (tmp_path / "package.json").write_text(
        json.dumps({"scripts": {"py": "pytest --cov=app"}}), encoding="utf-8")

    narrowed = lint(_lint_lane("coveragepy", True, "npm run py -- tests"), tmp_path, cmd=SH)
    parallel = lint(_lint_lane("coveragepy", True, "npm run py -- -n 8"), tmp_path, cmd=SH)

    assert narrowed == (LaneLint("py", *_narrows("tests")),)
    assert parallel == ()


def test_held_out_walkthrough_toml_in_docs_lanes_passes_lane_lint():
    """The held-out walkthrough TOML in docs/lanes.md declares scoped pytest
    lanes that must pass lane_command.lint as written."""
    import re
    import textwrap
    from crapkit.config import load_config_text
    from crapkit.lane_command import lint

    text = (Path(__file__).resolve().parents[2] / "docs" / "lanes.md").read_text(encoding="utf-8")
    start = text.index("### The harness author's walkthrough")
    section = text[start:text.index("\n---\n", start)]
    match = re.search(r"^( *)```toml\n(.*?)^\1```", section, re.DOTALL | re.MULTILINE)
    assert match is not None
    cfg = load_config_text(textwrap.dedent(match.group(2)))

    assert [lane.name for lane in cfg.lanes] == ["unit", "hidden"]
    assert [(lane.name, lint(lane, None)) for lane in cfg.lanes] == [("unit", ()), ("hidden", ())]
