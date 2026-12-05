"""Lane scope-reuse decisions, plus the small pure helpers that feed them.

Four seams, one theme: what counts as "still describes this code". The reuse
tests drive the real CLI over a real git repo so the decision is observed as
lane RERUNS, not as a return value; the rest call public functions directly.
Every fixture is built inline; nothing is read from the repo's own tests.
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from crapkit import config
from crapkit.churn import parse_git_log
from crapkit.config import load_config_text
from crapkit.errors import ConfigError
from crapkit.lane_command import refuse_lint
from crapkit.lanes import lane_reuse_commit, run_lane, write_stamps
from crapkit.repotext import lenient
from crapkit.scaffold import sniff_scopes

from conftest import cli_runner
from hang_guard import HANG_SECONDS

# Forward slashes survive TOML basic strings and cmd.exe alike.
PY = sys.executable.replace("\\", "/")

APP_TS = (
    "export function dispatch(kind: string): number {\n"
    "  if (kind === 'a') {\n"
    "    return 1;\n"
    "  }\n"
    "  return 2;\n"
    "}\n"
)

MAKE_COV = (
    '"""Stand-in for a real coverage run: writes an istanbul artifact for src/app.ts."""\n'
    "import json\n"
    "import os\n"
    "import pathlib\n"
    "root = os.getcwd()\n"
    'app = os.path.join(root, "src", "app.ts")\n'
    "artifact = {app: {\n"
    '    "path": app,\n'
    '    "fnMap": {"0": {"name": "dispatch", "decl": {"start": {"line": 1}},\n'
    '                    "loc": {"start": {"line": 1}, "end": {"line": 6}}}},\n'
    '    "f": {"0": 2},\n'
    '    "branchMap": {"0": {"loc": {"start": {"line": 2}},\n'
    '                        "locations": [{"start": {"line": 2}}, {"start": {"line": 3}}]}},\n'
    '    "b": {"0": [1, 0]},\n'
    "}}\n"
    'pathlib.Path(root, "coverage").mkdir(exist_ok=True)\n'
    'pathlib.Path(root, "coverage", "coverage-final.json").write_text(\n'
    '    json.dumps(artifact), encoding="utf-8")\n'
)

# The lane command counts its own executions, so a test can assert that
# --reuse-unchanged did or did not actually rerun the suite.
RUN_COUNTED = (
    "import subprocess\n"
    "import sys\n"
    'with open("runs.txt", "a", encoding="utf-8") as fh:\n'
    '    fh.write("run\\n")\n'
    'sys.exit(subprocess.run([sys.executable, "make_cov.py"]).returncode)\n'
)

CRAPKIT_TOML = f"""[crapkit]
target = 6

[[scope]]
name = "src"
paths = ["src"]
languages = ["typescript"]

[exclude]
globs = ["**/node_modules/**", "**/*.test.ts"]

[[lane]]
name = "unit"
command = '"{PY}" run_counted.py'
artifact = "coverage/coverage-final.json"
parser = "istanbul"
scopes = ["src"]
"""

SCOPE_PATHS = {"src": ("src",)}


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(["git", *args], cwd=repo, capture_output=True,
                         timeout=HANG_SECONDS, check=True)
    return lenient(res.stdout)


def _commit(repo: Path, message: str) -> str:
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD").strip()


_run_cli = cli_runner(timeout=300)


def _lane_runs(repo: Path) -> int:
    marker = repo / "runs.txt"
    return len(marker.read_text(encoding="utf-8").splitlines()) if marker.is_file() else 0


def _the_lane(repo: Path):
    """The repo's own lane, parsed through the public config seam."""
    return load_config_text((repo / "crapkit.toml").read_text(encoding="utf-8")).lanes[0]


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "mini"
    (root / "src").mkdir(parents=True)
    (root / "docs").mkdir()
    (root / "src" / "app.ts").write_text(APP_TS, encoding="utf-8")
    (root / "docs" / "notes.md").write_text("notes\n", encoding="utf-8")
    (root / "crapkit.toml").write_text(CRAPKIT_TOML, encoding="utf-8")
    (root / "make_cov.py").write_text(MAKE_COV, encoding="utf-8")
    (root / "run_counted.py").write_text(RUN_COUNTED, encoding="utf-8")
    # generated output stays untracked, so a later `git add -A` commits source only
    (root / ".gitignore").write_text(
        ".crapkit/\ncoverage/\nruns.txt\n__pycache__/\n", encoding="utf-8")
    _git(root, "init", "-q", "-b", "main")
    _commit(root, "init")
    return root


def _run_and_stamp(repo: Path, lane) -> None:
    """run_lane hands its stamp back instead of writing it; persisting is the
    caller's job, so that N lanes at once cannot lose each other's entry."""
    write_stamps(repo, {lane.artifact: run_lane(repo, lane).stamp})


def _touch_scope_file(repo: Path) -> None:
    app = repo / "src" / "app.ts"
    app.write_text(app.read_text(encoding="utf-8") + "\n// touched\n", encoding="utf-8")


# --- lane_reuse_commit: the reuse decision itself ----------------------------


def test_a_lane_that_never_ran_is_not_unchanged(repo: Path):
    assert lane_reuse_commit(repo, _the_lane(repo)) == ""


def test_a_fresh_artifact_over_untouched_scopes_is_unchanged(repo: Path):
    lane = _the_lane(repo)
    _run_and_stamp(repo, lane)
    assert lane_reuse_commit(repo, lane) == _git(repo, "rev-parse", "HEAD").strip()


def test_a_deleted_artifact_is_never_unchanged(repo: Path):
    lane = _the_lane(repo)
    _run_and_stamp(repo, lane)
    (repo / lane.artifact).unlink()
    assert lane_reuse_commit(repo, lane) == ""


def test_an_uncommitted_edit_under_a_scope_makes_the_lane_changed(repo: Path):
    lane = _the_lane(repo)
    _run_and_stamp(repo, lane)
    _touch_scope_file(repo)
    assert lane_reuse_commit(repo, lane) == ""


def test_a_commit_after_the_stamp_makes_the_lane_changed(repo: Path):
    lane = _the_lane(repo)
    _run_and_stamp(repo, lane)
    _touch_scope_file(repo)
    _commit(repo, "touch src")
    assert lane_reuse_commit(repo, lane) == ""


def test_a_new_commit_outside_scopes_still_requires_measurement(repo: Path):
    lane = _the_lane(repo)
    _run_and_stamp(repo, lane)
    (repo / "docs" / "notes.md").write_text("edited\n", encoding="utf-8")
    _commit(repo, "docs only")
    assert lane_reuse_commit(repo, lane) == ""


def test_a_stamp_commit_that_left_history_is_not_unchanged(repo: Path):
    first = _git(repo, "rev-parse", "HEAD").strip()
    _touch_scope_file(repo)
    _commit(repo, "second")
    lane = _the_lane(repo)
    _run_and_stamp(repo, lane)
    _git(repo, "reset", "--hard", "-q", first)
    assert lane_reuse_commit(repo, lane) == ""


def test_without_git_the_lane_is_never_unchanged(repo: Path, monkeypatch):
    lane = _the_lane(repo)
    _run_and_stamp(repo, lane)
    monkeypatch.setenv("PATH", str(repo))
    assert lane_reuse_commit(repo, lane) == ""


# --- the same decision seen through `crapkit coverage --reuse-unchanged` -----


def test_cli_reuse_unchanged_skips_the_lane_when_nothing_moved(repo: Path):
    first = _run_cli(repo, "coverage", "--json")
    assert first.returncode == 0, first.stderr
    assert _lane_runs(repo) == 1

    second = _run_cli(repo, "coverage", "--reuse-unchanged", "--json")
    assert second.returncode == 0, second.stderr
    assert _lane_runs(repo) == 1, "untouched scopes must not rerun the lane"
    assert "reusing without rerun" in second.stderr
    assert json.loads(second.stdout)["functions"] == json.loads(first.stdout)["functions"]


def test_cli_reuse_unchanged_runs_a_lane_that_has_no_artifact_yet(repo: Path):
    res = _run_cli(repo, "coverage", "--reuse-unchanged", "--json")
    assert res.returncode == 0, res.stderr
    assert _lane_runs(repo) == 1, "with no stamp there is nothing to reuse"
    assert "reusing without rerun" not in res.stderr


def test_cli_reuse_unchanged_reruns_after_an_uncommitted_scope_edit(repo: Path):
    assert _run_cli(repo, "coverage", "--json").returncode == 0
    _touch_scope_file(repo)

    res = _run_cli(repo, "coverage", "--reuse-unchanged", "--json")
    assert res.returncode == 0, res.stderr
    assert _lane_runs(repo) == 2, "a working-tree edit under the scope must rerun the lane"
    assert "reusing without rerun" not in res.stderr


@pytest.mark.parametrize("rel", ["docs/notes.md", "run_counted.py", "crapkit.toml"])
@pytest.mark.parametrize("committed", [False, True])
def test_uncovered_lines_survive_other_input_changes_that_require_a_rerun(repo, rel, committed):
    assert _run_cli(repo, "coverage", "--json").returncode == 0
    path = repo / rel
    path.write_text(path.read_text(encoding="utf-8") + "\n# changed\n", encoding="utf-8")
    if committed:
        _commit(repo, "change measurement input")

    shown = _run_cli(repo, "brief", "src/app.ts", "dispatch", "--json")

    assert shown.returncode == 0, shown.stderr
    assert json.loads(shown.stdout)["uncovered_lines"] == [], "the artifact has no dark statements"
    assert _lane_runs(repo) == 1, "reading lines must not execute the lane"
    measured = _run_cli(repo, "coverage", "--reuse-unchanged", "--json")
    assert measured.returncode == 0, measured.stderr
    assert _lane_runs(repo) == 2, "display freshness must not authorize measurement reuse"


def test_uncovered_lines_survive_an_environment_change_that_requires_a_rerun(repo):
    assert _run_cli(repo, "coverage", "--json").returncode == 0
    environment = {"CRAPKIT_TEST_LINE_DISPLAY": "different"}

    shown = _run_cli(repo, "brief", "src/app.ts", "dispatch", "--json", env_extra=environment)

    assert shown.returncode == 0, shown.stderr
    assert json.loads(shown.stdout)["uncovered_lines"] == [], "the artifact has no dark statements"
    assert _lane_runs(repo) == 1
    measured = _run_cli(repo, "coverage", "--reuse-unchanged", "--json", env_extra=environment)
    assert measured.returncode == 0, measured.stderr
    assert _lane_runs(repo) == 2


@pytest.mark.parametrize("committed", [False, True])
def test_uncovered_lines_are_withheld_after_source_changes(repo, committed):
    assert _run_cli(repo, "coverage", "--json").returncode == 0
    _touch_scope_file(repo)
    if committed:
        _commit(repo, "change source")

    shown = _run_cli(repo, "brief", "src/app.ts", "dispatch", "--json")

    assert shown.returncode == 0, shown.stderr
    packet = json.loads(shown.stdout)
    assert packet["uncovered_lines"] is None
    assert "src/app.ts changed since" in packet["uncovered_lines_note"], "the note names the file"
    assert "measured it" in packet["uncovered_lines_note"]
    assert _lane_runs(repo) == 1


def test_cli_reuse_unchanged_reruns_when_the_stamp_commit_left_history(repo: Path):
    first = _git(repo, "rev-parse", "HEAD").strip()
    _touch_scope_file(repo)
    _commit(repo, "second")
    assert _run_cli(repo, "coverage", "--json").returncode == 0
    _git(repo, "reset", "--hard", "-q", first)

    res = _run_cli(repo, "coverage", "--reuse-unchanged", "--json")
    assert res.returncode == 0, res.stderr
    assert _lane_runs(repo) == 2, "an artifact from a commit off the branch cannot be reused"


# --- sniff_scopes: which paths become scopes --------------------------------


@pytest.mark.parametrize("path", [
    "setup.py",                            # root-level loose file: no dir to name
    "README.md",
    ".venv/lib/site.py",                   # dot-dir
    ".github/workflows/ci.yml",
    "web/node_modules/left-pad/index.js",  # excluded tree
    "src/dist/bundle.js",
    "src/app.test.ts",                     # excluded test file
    "pylib/test_mod.py",
    "pylib/conftest.py",
    "tests/helpers/util.py",               # excluded test dir
    "docs/guide.md",                       # not a source language
])
def test_paths_that_never_become_scopes(path: str):
    assert sniff_scopes([path]) == {}


def test_scopes_group_by_top_level_dir_with_every_language_they_hold():
    files = ["src/app.ts", "src/util.py", "pylib/mod.py", "docs/guide.md", "setup.py"]
    assert sniff_scopes(files) == {"pylib": ("python",), "src": ("python", "typescript")}


# --- the runner refusals read the spelled runner, through the CLI ------------


def _with_command(repo: Path, command: str, parser: str = "istanbul") -> None:
    toml = repo / "crapkit.toml"
    text = toml.read_text(encoding="utf-8").replace(f"command = '\"{PY}\" run_counted.py'",
                                                     f"command = '{command}'")
    toml.write_text(text.replace('parser = "istanbul"', f'parser = "{parser}"'), encoding="utf-8")


def test_a_wrapped_js_command_loads_and_doctor_says_its_runner_is_unknown(repo: Path):
    """Before 0.9.0 the istanbul parser alone turned the vitest refusal on, and
    `npm run test -- --coverage src/app.test.ts` was refused at load. The
    command names no runner, so no runner refusal reads it."""
    _with_command(repo, "npm run test -- --coverage src/app.test.ts")

    res = _run_cli(repo, "doctor")

    assert res.returncode in (0, 1), res.stdout + res.stderr
    assert "file filter" not in res.stdout + res.stderr
    assert "lane 'unit': runner unknown" in res.stdout, res.stdout


def test_a_vitest_command_under_the_coveragepy_parser_is_a_doctor_fail(repo: Path):
    _with_command(repo, "npx vitest run --coverage src/app.ts", parser="coveragepy")

    res = _run_cli(repo, "doctor")

    assert res.returncode == 1, res.stdout + res.stderr
    assert "FAIL" in res.stdout and "file filter 'src/app.ts' combined with --coverage" in res.stdout


# --- coveragepy lane command validation -------------------------------------

COVPY = """[[scope]]
name = "py"
paths = ["pylib"]
languages = ["python"]

[[lane]]
name = "py"
command = {command}
artifact = "coverage-py.json"
parser = "coveragepy"
scopes = ["py"]
"""


def _toml_string(command: str) -> str:
    """A TOML string holding the command verbatim: literal when no single quote
    is in the way, else basic with its backslashes and double quotes escaped."""
    if "'" not in command:
        return f"'{command}'"
    return '"' + command.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _covpy_lane(command: str):
    """The lane, once config load and the lane lint coverage and verify run
    before any lane have both passed it."""
    lane = load_config_text(COVPY.format(command=_toml_string(command))).lanes[0]
    refuse_lint(None, [lane])
    return lane


def test_a_command_that_does_not_run_pytest_keeps_its_positional_arguments():
    command = "coverage run -m unittest discover pylib"
    assert _covpy_lane(command).command == command


def test_pytest_named_only_inside_another_token_is_not_a_pytest_run():
    command = "tox -e pytest-lane pylib"
    assert _covpy_lane(command).command == command


def test_flags_after_pytest_are_never_positional_filters():
    command = ("python -m pytest --cov=pylib --cov-branch "
               "--cov-report=json:coverage-py.json -q")
    assert _covpy_lane(command).command == command


def test_a_path_after_the_pytest_flags_still_narrows_a_full_suite_lane():
    with pytest.raises(ConfigError, match="narrows a full-suite"):
        _covpy_lane("python -m pytest --cov=pylib pylib/unit")


# The three transcripts the guard used to refuse (issues #19, #22). Every one is
# a flag's value written the space-separated way, which is how xdist, pytest's
# ini override and the plugin switch are written everywhere.
@pytest.mark.parametrize("command", [
    "python -m pytest --cov --cov-report=json:coverage-py.json -n 8",
    "python -m pytest -o timeout=300 -p no:randomly --cov=pylib",
    "python -m pytest -p no:randomly --cov=pylib",
    "python -m pytest -k smoke --cov=pylib",
    "python -m pytest -m unit --cov=pylib",
    "python -m pytest --deselect pylib/test_mod.py::test_slow --cov=pylib",
])
def test_a_space_separated_flag_value_is_not_a_positional_argument(command: str):
    assert _covpy_lane(command).command == command


def test_a_value_taking_flag_does_not_excuse_the_path_that_follows_its_value():
    with pytest.raises(ConfigError, match="narrows a full-suite"):
        _covpy_lane("python -m pytest -n 8 pylib/unit")


def test_a_quoted_marker_expression_is_one_flag_value_not_four_positionals():
    """The faro transcript: a whitespace split cut "not live and not perf" into
    five tokens and refused 'live' — an argument the shell never hands pytest.
    Double quotes are the portable spelling: sh and cmd.exe both read them."""
    command = ('python -m pytest -m "not live and not perf" --cov --cov-branch '
               "--cov-report=json:.crapkit/cov/py.json")
    assert _covpy_lane(command).command == command


def test_under_sh_a_single_quoted_marker_expression_is_one_value(monkeypatch):
    monkeypatch.setattr(config, "SHELL_IS_CMD", False)
    command = "python -m pytest -m 'not live and not perf' --cov=pylib"
    assert _covpy_lane(command).command == command


def test_under_cmd_a_single_quoted_marker_expression_is_refused_with_the_quote_hint(monkeypatch):
    """cmd.exe knows no quote but the double one: it hands pytest `'not`, `live`,
    `and`, `not`, `perf'`; pytest looks for a file called `perf'` and the lane
    writes no artifact. Reading the command like sh would accept that lane."""
    monkeypatch.setattr(config, "SHELL_IS_CMD", True)
    with pytest.raises(ConfigError, match="double quotes") as caught:
        _covpy_lane("python -m pytest -m 'not live and not perf' --cov=pylib")
    assert "'live'" in str(caught.value)


def test_under_cmd_a_backslash_path_is_still_a_narrowing_positional(monkeypatch):
    """POSIX shlex eats the backslash (`tests\\unit` -> `testsunit`), the token
    stops looking like a path, and a lane that really narrows sails through."""
    monkeypatch.setattr(config, "SHELL_IS_CMD", True)
    with pytest.raises(ConfigError, match="narrows a full-suite") as caught:
        _covpy_lane(r"python -m pytest -x tests\unit --cov=pylib")
    assert r"tests\unit" in str(caught.value), "the refusal names the token as written"


def test_a_step_chained_after_the_run_is_not_the_runner_arguments():
    """`&&` starts a new process, and the shell hands pytest only the words in
    its own segment. Reading the whole line flat refused `coverage run -m pytest
    && coverage json`, the standard workflow, naming the second command's own
    program as a positional pytest never sees."""
    assert _covpy_lane("python -m pytest --cov=pylib && echo done").command
    assert _covpy_lane("python -m pytest --cov=pylib & echo done").command
    assert _covpy_lane("python -m pytest --cov=pylib || echo failed").command
    assert _covpy_lane("python -m pytest --cov=pylib | tee run.log").command


def test_a_step_chained_before_the_run_still_leaves_the_run_checked():
    assert _covpy_lane("cd tests && python -m pytest --cov=pylib").command
    with pytest.raises(ConfigError, match="narrows a full-suite") as caught:
        _covpy_lane("cd tests && python -m pytest --cov=pylib pylib/unit")
    assert "'pylib/unit'" in str(caught.value)


def test_every_chained_segment_that_runs_pytest_is_checked():
    """Stopping at the first operator would hide a second run that really does
    narrow: both segments are pytest argv, so both are read."""
    with pytest.raises(ConfigError, match="narrows a full-suite") as caught:
        _covpy_lane("python -m pytest --cov=pylib && python -m pytest pylib/unit --cov-append")
    assert "'pylib/unit'" in str(caught.value)


def test_an_operator_inside_a_quoted_value_is_part_of_the_word():
    """`-k "a && b"` is one marker expression, not two commands."""
    assert _covpy_lane('python -m pytest -k "a && b" --cov=pylib').command


@pytest.mark.parametrize("shell_is_cmd", [True, False])
def test_a_quoted_operator_is_an_argument_and_starts_no_new_command(monkeypatch, shell_is_cmd):
    """`"&&"` reaches the program as the word `&&` (verified cmd.exe argv:
    ["--cov=pylib", "&&", "pylib/unit"]), so pytest really is handed
    pylib/unit. Reading the word as a separator put the path in a segment of
    its own, where nothing runs pytest, and the narrowing lane loaded."""
    monkeypatch.setattr(config, "SHELL_IS_CMD", shell_is_cmd)
    command = 'python -m pytest --cov=pylib "&&" pylib/unit'
    assert config.shell_segments(command) == \
        [["python", "-m", "pytest", "--cov=pylib", "&&", "pylib/unit"]]
    with pytest.raises(ConfigError, match="narrows a full-suite"):
        _covpy_lane(command)


def test_under_cmd_a_caret_escaped_operator_is_an_argument(monkeypatch):
    """cmd.exe's `^&` escapes the operator and hands the program `&` (verified
    argv: ["--cov=pylib", "&", "pylib/unit"]). The caret is gone by the time the
    words are read, so the bare `&` looked like a separator."""
    monkeypatch.setattr(config, "SHELL_IS_CMD", True)
    command = "python -m pytest --cov=pylib ^& pylib/unit"
    assert config.shell_segments(command) == \
        [["python", "-m", "pytest", "--cov=pylib", "&", "pylib/unit"]]
    with pytest.raises(ConfigError, match="narrows a full-suite"):
        _covpy_lane(command)


@pytest.mark.parametrize("shell_is_cmd", [True, False])
@pytest.mark.parametrize("tail", ["> /dev/null", "2>&1 | tee run.log", "> run.log",
                                  "2>run.log", ">> run.log", "1> run.log"])
def test_a_redirection_is_the_shells_and_never_a_pytest_positional(monkeypatch, tail,
                                                                   shell_is_cmd):
    """The shell keeps the redirection and its target: verified cmd.exe argv for
    `--cov=src 2>&1` is ["--cov=src"], and for `--cov=src 2>nul tests/unit` it
    is ["--cov=src", "tests/unit"]. Reading `>` as a word refused the lane
    naming a positional pytest is never handed."""
    monkeypatch.setattr(config, "SHELL_IS_CMD", shell_is_cmd)
    assert _covpy_lane(f"python -m pytest --cov=pylib {tail}").command


@pytest.mark.parametrize("shell_is_cmd", [True, False])
def test_a_redirection_starts_no_new_command_and_hides_no_path(monkeypatch, shell_is_cmd):
    """`2>run.log pylib/unit` still hands pytest pylib/unit (verified cmd.exe
    argv: ["--cov=src", "tests/unit"]), so dropping the redirection must not
    end the segment the path sits in."""
    monkeypatch.setattr(config, "SHELL_IS_CMD", shell_is_cmd)
    for tail in ("2>run.log pylib/unit", "> run.log pylib/unit"):
        with pytest.raises(ConfigError, match="narrows a full-suite") as caught:
            _covpy_lane(f"python -m pytest --cov=pylib {tail}")
        assert "'pylib/unit'" in str(caught.value)


@pytest.mark.parametrize("shell_is_cmd", [True, False])
def test_a_quoted_redirection_is_an_argument_the_program_is_handed(monkeypatch,
                                                                   shell_is_cmd):
    """`">"` is text, not plumbing: the program gets the word."""
    monkeypatch.setattr(config, "SHELL_IS_CMD", shell_is_cmd)
    assert config.shell_segments('python -m pytest --cov=pylib -k ">"') == \
        [["python", "-m", "pytest", "--cov=pylib", "-k", ">"]]


def test_under_sh_a_semicolon_ends_the_command_it_sits_behind(monkeypatch):
    """sh runs `pytest --cov=pylib` and then `echo done`; pytest is handed
    neither word. shlex leaves the ';' glued to the word in front, so the next
    command's words landed in pytest's argv and the lane was refused naming
    'echo'. The mirror-image shape (`cd tests; pytest ...`) was accepted, which
    made the rule read as arbitrary."""
    monkeypatch.setattr(config, "SHELL_IS_CMD", False)
    assert _covpy_lane("python -m pytest --cov=pylib; echo done").command
    assert _covpy_lane("python -m pytest --cov=pylib ; echo done").command
    assert config.shell_segments("python -m pytest --cov=pylib; echo done") == \
        [["python", "-m", "pytest", "--cov=pylib"], ["echo", "done"]]
    with pytest.raises(ConfigError, match="narrows a full-suite") as caught:
        _covpy_lane("cd tests; python -m pytest --cov=pylib pylib/unit")
    assert "'pylib/unit'" in str(caught.value)


def test_under_cmd_a_semicolon_is_an_ordinary_character(monkeypatch):
    """cmd.exe has no ';' separator: verified argv for `--cov=src; echo done` is
    ["--cov=src;", "echo", "done"], so pytest really is handed 'echo' and the
    lane really does narrow."""
    monkeypatch.setattr(config, "SHELL_IS_CMD", True)
    assert config.shell_segments("python -m pytest --cov=pylib; echo done") == \
        [["python", "-m", "pytest", "--cov=pylib;", "echo", "done"]]
    with pytest.raises(ConfigError, match="narrows a full-suite") as caught:
        _covpy_lane("python -m pytest --cov=pylib; echo done")
    assert "'echo'" in str(caught.value)


def test_under_sh_a_quoted_semicolon_is_an_argument(monkeypatch):
    monkeypatch.setattr(config, "SHELL_IS_CMD", False)
    assert config.shell_segments("python -m pytest -k 'a;' --cov=pylib") == \
        [["python", "-m", "pytest", "-k", "a;", "--cov=pylib"]]


@pytest.mark.parametrize("shell_is_cmd", [True, False])
@pytest.mark.parametrize("operator", ["&&", "&", "||", "|"])
def test_an_operator_touching_a_word_still_ends_the_command(monkeypatch, operator, shell_is_cmd):
    """Both shells end the command at an unquoted `&&` whatever touches it
    (POSIX 2.3; verified cmd.exe argv for `--cov-report=json:py.json&& python -m
    coverage json`: pytest gets ["--cov-report=json:py.json"]). Splitting only
    at an operator that stands as its own word handed pytest `python`, `-m`,
    `coverage` and `json`, and the lane was refused naming python."""
    monkeypatch.setattr(config, "SHELL_IS_CMD", shell_is_cmd)
    assert _covpy_lane("python -m pytest --cov=pylib --cov-report=json:py.json"
                       f"{operator} python -m coverage json").command
    assert _covpy_lane(f"python -m pytest --cov=pylib{operator}python -m coverage json").command
    with pytest.raises(ConfigError, match="narrows a full-suite") as caught:
        _covpy_lane(f"python -m pytest --cov=pylib{operator}python -m pytest pylib/unit")
    assert "'pylib/unit'" in str(caught.value)


def test_under_sh_a_semicolon_touching_the_next_word_ends_the_command(monkeypatch):
    """`;echo done` is `;` and then `echo done` to sh (POSIX 2.3): an operator
    ends the word in front of it and starts the next one. Only a trailing `;`
    was split off, so `;echo` reached pytest's argv and the lane was refused."""
    monkeypatch.setattr(config, "SHELL_IS_CMD", False)
    assert _covpy_lane("python -m pytest --cov=pylib ;echo done").command
    assert config.shell_segments("python -m pytest --cov=pylib;echo done") == \
        [["python", "-m", "pytest", "--cov=pylib"], ["echo", "done"]]


@pytest.mark.parametrize("shell_is_cmd", [True, False])
@pytest.mark.parametrize("tail", ['>"lane.log"', '2>"lane err.log"', '>> "lane.log"'])
def test_a_redirection_with_a_quoted_target_is_the_shells(monkeypatch, tail, shell_is_cmd):
    """Quoting the target writes a file name with a space in it; the shell still
    takes the redirection and its target (POSIX 2.7; verified cmd.exe argv for
    `--cov=calc >"lane.log"`: ["--cov=calc"]). A quote touching the word marked
    the whole word as an argument, and the lane was refused naming '>lane.log'."""
    monkeypatch.setattr(config, "SHELL_IS_CMD", shell_is_cmd)
    assert _covpy_lane(f"python -m pytest --cov=pylib {tail}").command
    with pytest.raises(ConfigError, match="narrows a full-suite") as caught:
        _covpy_lane(f"python -m pytest --cov=pylib {tail} pylib/unit")
    assert "'pylib/unit'" in str(caught.value)


def test_under_sh_a_single_quoted_redirection_target_is_the_shells(monkeypatch):
    monkeypatch.setattr(config, "SHELL_IS_CMD", False)
    assert _covpy_lane("python -m pytest --cov=pylib >'lane.log'").command


@pytest.mark.parametrize("shell_is_cmd", [True, False])
def test_a_redirection_touching_the_word_before_it_leaves_that_word(monkeypatch, shell_is_cmd):
    """`pylib/unit>lane.log` hands pytest `pylib/unit` (verified cmd.exe argv:
    `tests>lane.log` -> ["tests"]), so the refusal names the path pytest gets."""
    monkeypatch.setattr(config, "SHELL_IS_CMD", shell_is_cmd)
    with pytest.raises(ConfigError, match="narrows a full-suite") as caught:
        _covpy_lane("python -m pytest --cov=pylib pylib/unit>lane.log")
    assert "'pylib/unit'" in str(caught.value)


def _covpy_lane_basic(command: str):
    """A TOML basic string, so the command can hold a line feed."""
    escaped = command.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    lane = load_config_text(COVPY.format(command=f'"{escaped}"')).lanes[0]
    refuse_lint(None, [lane])
    return lane


def test_under_sh_a_line_feed_ends_the_command(monkeypatch):
    """sh reads a line feed as it reads `;` (POSIX 2.9.3). Reading it as a blank
    handed pytest the next line's words, and the lane was refused naming echo."""
    monkeypatch.setattr(config, "SHELL_IS_CMD", False)
    assert _covpy_lane_basic("python -m pytest --cov=pylib\necho done").command
    assert config.shell_segments("pytest --cov\necho done") == [["pytest", "--cov"], ["echo", "done"]]


def test_under_sh_a_backslash_before_a_line_feed_joins_the_lines(monkeypatch):
    """POSIX 2.2.1: `\\` and the line feed behind it are removed, so the two
    lines are one command. Keeping the line feed wrote a word pytest never gets."""
    monkeypatch.setattr(config, "SHELL_IS_CMD", False)
    assert _covpy_lane_basic("python -m pytest \\\n  --cov=pylib").command
    assert config.shell_segments("pytest \\\n --cov") == [["pytest", "--cov"]]


def test_under_sh_a_comment_is_no_argument(monkeypatch):
    """A `#` that starts a word starts a comment to the end of the line (POSIX
    2.3 rule 9); one inside a word is text."""
    monkeypatch.setattr(config, "SHELL_IS_CMD", False)
    assert _covpy_lane("python -m pytest --cov=pylib # the whole suite").command
    assert config.shell_segments("pytest -k a#b --cov #x\necho") == \
        [["pytest", "-k", "a#b", "--cov"], ["echo"]]
    assert config.shell_segments("pytest -k a\\;#b;#x") == [["pytest", "-k", "a;#b"]]
    assert config.shell_segments("pytest -k a#\\\nb") == [["pytest", "-k", "a#b"]]


def test_the_refusal_names_the_narrowing_path_not_a_word_from_the_next_command(monkeypatch):
    monkeypatch.setattr(config, "SHELL_IS_CMD", True)
    with pytest.raises(ConfigError, match="narrows a full-suite") as caught:
        _covpy_lane(r"python -m pytest -x tests\unit --cov=pylib && echo x")
    assert r"'tests\unit'" in str(caught.value)
    assert "echo" not in str(caught.value)


def test_under_cmd_a_caret_escaped_quote_holds_the_flag_value_together(monkeypatch):
    """cmd.exe hands pytest `-k` and `not slow`. Keeping the caret in the token
    split the value and refused the lane, naming 'slow^"', two pieces of shell
    syntax glued together and nothing the operator can drop."""
    monkeypatch.setattr(config, "SHELL_IS_CMD", True)
    command = 'python -m pytest --cov=pylib -k ^"not slow^"'
    assert _covpy_lane(command).command == command


def test_under_cmd_a_caret_escaped_quote_opens_no_run_for_cmd_exe(monkeypatch):
    """cmd.exe hands the program the quote in `^"` but opens no quoted run for
    itself, so the `&` behind it starts a second pytest (verified cmd.exe argv:
    ["-k", "x "], then ["pylib/unit"]). Reading one -k value let a lane whose
    second run narrows load as full-suite coverage."""
    monkeypatch.setattr(config, "SHELL_IS_CMD", True)
    with pytest.raises(ConfigError, match="narrows a full-suite") as caught:
        _covpy_lane('python -m pytest --cov=pylib -k ^"x & python -m pytest pylib/unit^"')
    assert "'pylib/unit'" in str(caught.value)


def test_under_cmd_a_backslash_quote_stays_inside_the_runners_quoted_run(monkeypatch):
    """The program reads its command line with the C runtime's rules, where `\\"`
    is a quote inside the run: `-k "a\\" tests \\"b"` hands pytest the one value
    `a" tests "b` (verified python argv). Ending the run there refused 'tests'."""
    monkeypatch.setattr(config, "SHELL_IS_CMD", True)
    assert _covpy_lane('python -m pytest -k "a\\" tests \\"b" --cov=pylib').command
    assert config.shell_words('pytest -k "a\\\\" tests', cmd=True) == ["pytest", "-k", "a\\", "tests"]


def test_under_cmd_a_quote_that_never_closes_runs_to_the_end_of_the_line(monkeypatch):
    """cmd.exe refuses no unclosed quote: the run takes the rest of the line, and
    the program reads it the same way (verified argv for `"unclosed a b`:
    ["unclosed a b"]). The whitespace fallback refused 'pylib/unit', which pytest
    gets inside the -k value."""
    monkeypatch.setattr(config, "SHELL_IS_CMD", True)
    assert _covpy_lane('python -m pytest --cov=pylib -k "unclosed pylib/unit').command


def test_under_cmd_only_the_first_line_runs(monkeypatch):
    """cmd.exe stops at a line feed (verified: `rec a<LF>rec b` starts one rec,
    with ["a"]), so the second line's words reach no program."""
    monkeypatch.setattr(config, "SHELL_IS_CMD", True)
    assert _covpy_lane_basic("python -m pytest --cov=pylib\npython -m pytest pylib/unit").command


@pytest.mark.parametrize("tail", [">lane.log;2>&1", ">lane.log,2>err.log", ">lane.log , 2>&1",
                                  ">lane.log=2>&1", '>"lane.log";2>&1'])
def test_under_cmd_delimiters_between_two_redirections_reach_no_program(monkeypatch, tail):
    """cmd.exe drops the `;`, `,`, `=` and blanks that stand between one
    redirection and the next (verified argv for `--cov=calc >lane.log;2>&1`:
    ["--cov=calc"]). Reading them as text handed pytest a `;` and refused a
    lane that runs the whole suite."""
    monkeypatch.setattr(config, "SHELL_IS_CMD", True)
    command = f"python -m pytest --cov=pylib --cov-report=json:.crapkit/cov/py.json {tail}"
    assert _covpy_lane(command).command == command
    with pytest.raises(ConfigError, match="narrows a full-suite") as caught:
        _covpy_lane(f"{command} pylib/unit")
    assert "'pylib/unit'" in str(caught.value)


def test_under_cmd_a_block_hands_on_the_commands_inside_it(monkeypatch):
    """A `(` where a command starts opens a block, and the `)` that closes it
    ends the command in front of it (verified argv for `(rec a && rec b)`:
    ["a"], then ["b"]). Reading the parentheses as text refused `)` as a
    positional, and named `pylib/unit)` where pytest gets `pylib/unit`."""
    monkeypatch.setattr(config, "SHELL_IS_CMD", True)
    assert _covpy_lane("(python -m pytest --cov=pylib ) > lane.log 2>&1").command
    with pytest.raises(ConfigError, match="narrows a full-suite") as caught:
        _covpy_lane("(python -m pytest --cov=pylib & python -m pytest pylib/unit)")
    assert "'pylib/unit'" in str(caught.value)


def test_under_cmd_a_quoted_path_inside_a_flag_value_is_not_a_positional(monkeypatch):
    """cmd.exe hands pytest `--cov-report=json:a b\\py.json`, one argument, so the
    lane runs. Reading the quote as a word boundary refused it and named
    'b\\py.json"', a token that is no argument the operator wrote."""
    monkeypatch.setattr(config, "SHELL_IS_CMD", True)
    command = r'python -m pytest --cov --cov-report=json:"a b\py.json"'
    assert _covpy_lane(command).command == command


def test_under_cmd_a_mid_token_quote_in_a_real_positional_is_named_as_written(monkeypatch):
    """The refusal has to name the argument pytest gets, not a fragment of the
    line: `tests/"a b"/test_x.py` is the one path `tests/a b/test_x.py`."""
    monkeypatch.setattr(config, "SHELL_IS_CMD", True)
    with pytest.raises(ConfigError, match="narrows a full-suite") as caught:
        _covpy_lane('python -m pytest --cov=pylib tests/"a b"/test_x.py')
    assert "'tests/a b/test_x.py'" in str(caught.value)


@pytest.mark.parametrize("shell_is_cmd", [True, False])
@pytest.mark.parametrize("flag", ["-k", "-p"])
def test_an_empty_quoted_value_leaves_the_path_behind_it_positional(monkeypatch, flag, shell_is_cmd):
    """Both shells hand pytest the empty argument `""` wrote (verified cmd.exe
    argv: `-k "" tests/unit` -> ["-k", "", "tests/unit"]). Dropping it let `-k`
    read `pylib/unit` as its value, and the lane that really narrows loaded."""
    monkeypatch.setattr(config, "SHELL_IS_CMD", shell_is_cmd)
    with pytest.raises(ConfigError, match="narrows a full-suite") as caught:
        _covpy_lane(f'python -m pytest --cov=pylib {flag} "" pylib/unit')
    assert "'pylib/unit'" in str(caught.value)


def test_a_quoted_positional_path_still_narrows_a_full_suite_lane():
    with pytest.raises(ConfigError, match="narrows a full-suite"):
        _covpy_lane("python -m pytest 'pylib/sub dir' --cov=pylib")


def test_an_unbalanced_quote_falls_back_to_the_whitespace_read():
    """sh refuses a quote that never closes; the lint still runs, reading the
    quote as an ordinary character, rather than crashing config load."""
    with pytest.raises(ConfigError, match="narrows a full-suite"):
        _covpy_lane("python -m pytest pylib/unit --cov 'unclosed")


def test_an_unknown_flag_swallows_a_word_but_never_a_path():
    """A plugin flag crapkit has never heard of takes its value the same way, so
    a word after one is that value. A path is the one token that outranks it."""
    assert _covpy_lane("python -m pytest --dist loadscope").command
    with pytest.raises(ConfigError, match="narrows a full-suite"):
        _covpy_lane("python -m pytest -q pylib/unit")


def test_the_refusal_names_every_remedy_it_has():
    """Dropping the token is the wrong fix when it really is a flag's value, and
    the first message offered nothing else. `-n8` / `--numprocesses=8` is the
    edit that keeps the command working and satisfies the guard. The last clause
    is for the suite that cannot collect its testpaths in one process: it has no
    full-suite command to write, and taking `full_suite = false` on one narrowed
    lane leaves its other testpaths unmeasured with nothing saying so."""
    with pytest.raises(ConfigError) as caught:
        _covpy_lane("python -m pytest pylib/unit")
    assert str(caught.value) == (
        "lane 'py': positional argument 'pylib/unit' narrows a full-suite coverage run; "
        "drop it, attach it to the flag it belongs to (-n8, --numprocesses=8), "
        "or set full_suite = false deliberately; a suite whose testpaths cannot be "
        "collected in one process needs one lane per testpath, each with "
        "full_suite = false and its own artifact")


# --- parse_git_log: malformed and mixed logs --------------------------------


def test_paths_before_the_first_author_line_belong_to_no_commit():
    log = ("src/orphan.ts\n"
           "   \n"
           "\x01alice\x021700000000\n"
           "src/real.ts\n\n")
    assert set(parse_git_log(log)) == {"src/real.ts"}


def test_a_non_numeric_timestamp_degrades_to_the_commit_count():
    churn = parse_git_log("\x01alice\x02last tuesday\nsrc/a.ts\n")
    assert churn["src/a.ts"].commits == 1
    assert churn["src/a.ts"].authors == 1
    assert churn["src/a.ts"].weight == 1.0


def test_in_a_half_timestamped_log_only_stamped_files_get_a_time_weight():
    """Two stamps give the log a range; the file on the older one weighs less
    than a commit count, and the unstamped file falls back to its count."""
    log = ("\x01alice\x021700000000\nsrc/hot.ts\n\n"
           "\x01alice\x021700009000\nsrc/newer.ts\n\n"
           "\x01bob\nsrc/cold.ts\n")
    churn = parse_git_log(log)
    assert churn["src/cold.ts"].weight == 1.0, "no stamp: fall back to the commit count"
    assert churn["src/hot.ts"].weight < 1.0, "the oldest stamp in a spread weighs less than a count"
