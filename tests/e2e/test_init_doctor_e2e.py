"""End-to-end: `crapkit init` sniffs a starter config; `crapkit doctor` checks that
config and repo still agree; `crapkit ratchet seed/prune` manage marks first-class."""
from contextlib import contextmanager
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import cli_runner, install_for_pytest_cov, repo_warns

# PYTHONPATH shims reach only a new interpreter, so this file keeps the child.
run_cli = cli_runner(spawn=True)

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
# doctor's runner line for the js lane init writes over a package whose test
# script runs vitest.
SCRIPT_LINE = "ok   lane 'js': runs vitest (named in package.json script \"test\")"


def _git_commit_all(repo: Path, message: str) -> None:
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t",
                    "commit", "-q", "-m", message], cwd=repo, check=True, capture_output=True)


@pytest.fixture()
def bare_repo(tmp_path: Path) -> Path:
    """A source tree with NO crapkit.toml: what init has to work with."""
    repo = tmp_path / "bare"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "app.ts").write_text("export function f(a: number) { return a ? 1 : 2; }\n",
                                         encoding="utf-8")
    (repo / "pylib").mkdir()
    (repo / "pylib" / "mod.py").write_text("def g(x):\n    return x or 0\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True, capture_output=True)
    _git_commit_all(repo, "init")
    return repo


def test_init_sniffs_scopes_and_writes_a_parseable_config(bare_repo: Path):
    res = run_cli(bare_repo, "init")
    assert res.returncode == 0, res.stderr
    from crapkit.config import load_config_text
    cfg = load_config_text((bare_repo / "crapkit.toml").read_text(encoding="utf-8"))
    by_name = {s.name: s for s in cfg.scopes}
    assert by_name["src"].languages == ("typescript",)
    assert by_name["pylib"].languages == ("python",)
    assert any("node_modules" in g for g in cfg.exclude_globs)
    assert "lane" in res.stdout.lower(), "init must say lanes still need writing"


def test_init_refuses_to_clobber_an_existing_config(bare_repo: Path):
    assert run_cli(bare_repo, "init").returncode == 0
    res = run_cli(bare_repo, "init")
    assert res.returncode == 3
    assert "already exists" in res.stderr


def _bare_git_repo(tmp_path: Path, name: str) -> Path:
    repo = tmp_path / name
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True, capture_output=True)
    return repo


@pytest.mark.parametrize("names, named", [
    (["app/m.py", "app/n.py"], "2 untracked source file(s) found: app/m.py, app/n.py"),
    (["lib/e.ts", "app/b.py", "app/a.py", "lib/d.ts", "app/c.py"],
     "5 untracked source file(s) found: app/a.py, app/b.py, app/c.py and 2 more"),
], ids=["two", "five"])
def test_init_blames_untracked_source_and_names_it(tmp_path: Path, names, named):
    """crapkit reads `git ls-files`, so source nobody added is source it cannot
    see. Blaming the directory sends a first-time user to the wrong place, and
    a count alone leaves them to find the files git has not been told about."""
    repo = _bare_git_repo(tmp_path, "untracked")
    for name in names:
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text("def g(x):\n    return x or 0\n", encoding="utf-8")

    res = run_cli(repo, "init")

    assert res.returncode == 3
    assert "git-tracked" in res.stderr and "git add" in res.stderr
    assert f"({named})" in res.stderr
    assert "is this the repo root" not in res.stderr


def test_git_add_alone_is_enough_to_make_the_same_repo_scopeable(tmp_path: Path):
    repo = _bare_git_repo(tmp_path, "addable")
    (repo / "app").mkdir()
    (repo / "app" / "m.py").write_text("def g(x):\n    return x or 0\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)

    res = run_cli(repo, "init")

    assert res.returncode == 0, res.stderr
    assert "1 scope(s): app" in res.stdout


def test_a_repo_with_no_source_at_all_still_blames_the_directory(tmp_path: Path):
    repo = _bare_git_repo(tmp_path, "docsonly")
    (repo / "notes.md").write_text("hi\n", encoding="utf-8")

    res = run_cli(repo, "init")

    assert res.returncode == 3
    assert "is this the repo root" in res.stderr


@pytest.fixture()
def pytest_repo(tmp_path: Path) -> Path:
    """A python repo with a pytest marker: init writes the py lane for it."""
    repo = _bare_git_repo(tmp_path, "pyrepo")
    (repo / "pylib").mkdir()
    (repo / "pylib" / "mod.py").write_text("def g(x):\n    return x or 0\n", encoding="utf-8")
    (repo / "pyproject.toml").write_text('[project]\nname = "pyrepo"\n', encoding="utf-8")
    _git_commit_all(repo, "init")
    return repo


def _without_pytest_cov(tmp_path: Path) -> dict:
    """Environment overrides whose python cannot import pytest_cov: a PYTHONPATH
    shim shadows the package, the same trick fixtures/shims plays on lizard."""
    shim_dir = tmp_path / "no-cov-shim"
    shim_dir.mkdir()
    (shim_dir / "pytest_cov.py").write_text(
        'raise ImportError("shimmed out for the init probe test")\n', encoding="utf-8")
    inherited = os.environ.get("PYTHONPATH", "")
    return {"PYTHONPATH": os.pathsep.join(p for p in (str(shim_dir), inherited) if p)}


def test_init_warns_when_the_lanes_python_lacks_pytest_cov(pytest_repo: Path, tmp_path: Path):
    """The first-run trap, caught at init instead of forty minutes into the
    first `crapkit coverage`: the py lane runs `pytest --cov`, and those flags
    come from pytest-cov — a package of the REPO's interpreter, which a
    dependency on crapkit itself could never guarantee."""
    res = run_cli(pytest_repo, "init", env_extra=_without_pytest_cov(tmp_path))
    assert res.returncode == 0, res.stderr
    (note,) = [line for line in res.stderr.splitlines() if "pytest_cov" in line]
    assert install_for_pytest_cov(note) in note, note
    assert '"crapkit[py]"' in res.stderr, (
        "the extra is the same-venv shortcut, and double quotes are the one form "
        "cmd.exe, PowerShell, bash and zsh all read the same way")
    assert (pytest_repo / "crapkit.toml").is_file(), "a warning must not stop the scaffold"


def test_init_does_not_probe_a_lane_it_did_not_write(tmp_path: Path):
    """A TypeScript-only repo whose pyproject.toml only holds ruff config: the
    py lane is detected, has no scope, and goes back to being a template. Its
    probe must not tell the reader to install pytest-cov for a suite init never
    wrote a lane for."""
    repo = _bare_git_repo(tmp_path, "tsonly")
    (repo / "src").mkdir()
    (repo / "src" / "app.ts").write_text("export function f(a: number) { return a ? 1 : 2; }\n",
                                         encoding="utf-8")
    (repo / "pyproject.toml").write_text("[tool.ruff]\nline-length = 100\n", encoding="utf-8")
    _git_commit_all(repo, "init")
    res = run_cli(repo, "init", env_extra=_without_pytest_cov(tmp_path))
    assert res.returncode == 0, res.stderr
    assert "pytest_cov" not in res.stderr, "no lane was written for that python"


_DEAD_EXIT = 9009 if os.name == "nt" else 127
# The name init's `{python}` token reads as on this OS, and so the word the
# lane starts: `python` on Windows, `python3` elsewhere.
_DEAD_WORD = "python" if os.name == "nt" else "python3"


def _with_a_python_that_will_not_run(tmp_path: Path) -> dict:
    """Environment overrides whose `python` resolves and then refuses to run: the Windows
    Store alias in %LOCALAPPDATA%\\Microsoft\\WindowsApps that a stock Windows 11
    PATH carries with no Store app behind it. Prepended, not swapped in, so git
    still resolves — the shim is the only answer that comes from the fixture."""
    shim_dir = tmp_path / "dead-python"
    shim_dir.mkdir()
    if os.name == "nt":
        (shim_dir / "python.bat").write_text(f"@exit /b {_DEAD_EXIT}\n", encoding="utf-8")
    else:
        shim = shim_dir / _DEAD_WORD
        shim.write_text(f"#!/bin/sh\nexit {_DEAD_EXIT}\n", encoding="utf-8")
        shim.chmod(0o755)
    return {"PATH": os.pathsep.join([str(shim_dir), os.environ["PATH"]])}


def test_init_says_when_the_shell_cannot_run_the_lanes_interpreter(
        pytest_repo: Path, tmp_path: Path):
    """9009 is not an answer about pytest_cov, so that note rightly stopped
    firing on it — and nothing replaced it. The reader got a committed config
    whose only lane cannot start, and init printed not one word about it."""
    res = run_cli(pytest_repo, "init",
                  env_extra=_with_a_python_that_will_not_run(tmp_path))

    assert res.returncode == 0, res.stderr
    assert "cannot run it" in res.stderr and str(_DEAD_EXIT) in res.stderr
    assert f"`{_DEAD_WORD}`" in res.stderr, "the note has to name the word the lane starts with"
    assert "pytest_cov" not in res.stderr, "nothing ran: pytest-cov is not the gap"
    assert (pytest_repo / "crapkit.toml").is_file(), "a note must not stop the scaffold"


def test_doctor_fails_a_lane_whose_first_word_will_not_run(
        pytest_repo: Path, tmp_path: Path):
    """Doctor asked which() whether the lane's runner resolves and never
    whether it starts, so the repo above — one lane, exit 9009, coverage
    exiting 5 — was reported as "1 lane(s) declared" and "no problems found"."""
    dead = _with_a_python_that_will_not_run(tmp_path)
    assert run_cli(pytest_repo, "init", env_extra=dead).returncode == 0

    res = run_cli(pytest_repo, "doctor", env_extra=dead)

    assert res.returncode == 1, res.stdout
    assert "cannot run" in res.stdout and str(_DEAD_EXIT) in res.stdout
    assert f"'{_DEAD_WORD}'" in res.stdout, "name the word that has to change"
    assert "no problems found" not in res.stdout


def test_doctor_passes_a_lane_whose_interpreter_really_runs(pytest_repo: Path):
    """The other half: an interpreter that starts is not a finding, and the
    check must not turn every working repo's doctor red."""
    assert run_cli(pytest_repo, "init").returncode == 0

    res = run_cli(pytest_repo, "doctor")

    assert "cannot run" not in res.stdout, res.stdout
    assert res.returncode == 0, res.stdout


def test_doctor_names_the_runner_of_the_pytest_lane_init_wrote(pytest_repo: Path):
    """Onboarding: the lane init writes for a python repo spells pytest."""
    assert run_cli(pytest_repo, "init").returncode == 0

    res = run_cli(pytest_repo, "doctor")

    lines = res.stdout.splitlines()
    assert "ok   lane 'py': runs pytest (named in its command)" in lines, res.stdout


def test_a_hand_edited_narrowing_lane_is_a_doctor_fail_and_worklist_still_answers(pytest_repo):
    """The walkthrough: init, then a lane hand-edited to run one directory.
    doctor shows the FAIL row where config load used to exit 3, and the
    queue still answers, with one line on stderr that points at doctor."""
    assert run_cli(pytest_repo, "init").returncode == 0
    assert run_cli(pytest_repo, "inventory").returncode == 0
    toml = pytest_repo / "crapkit.toml"
    text = toml.read_text(encoding="utf-8")
    toml.write_text(text.replace(" -m pytest ", " -m pytest pylib ", 1), encoding="utf-8")

    doctor = run_cli(pytest_repo, "doctor")
    worklist = run_cli(pytest_repo, "worklist")

    assert doctor.returncode == 1, doctor.stdout + doctor.stderr
    assert [line for line in doctor.stdout.splitlines() if line.startswith("FAIL lane 'py': "
            "positional argument 'pylib' narrows a full-suite coverage run")], doctor.stdout
    assert worklist.returncode == 0 and worklist.stdout.strip(), worklist.stderr
    assert [line for line in worklist.stderr.splitlines() if "doctor" in line] == [
        worklist.stderr.strip()], worklist.stderr


def test_init_stays_quiet_when_pytest_cov_is_importable(pytest_repo: Path):
    res = run_cli(pytest_repo, "init")
    assert res.returncode == 0, res.stderr
    assert "pytest_cov" not in res.stderr, "no warning when the probe answers yes"


def test_init_ignores_its_own_store_in_the_consumers_gitignore(bare_repo: Path):
    res = run_cli(bare_repo, "init")

    assert res.returncode == 0, res.stderr
    assert ".crapkit/" in (bare_repo / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "added to .gitignore" in res.stdout and ".crapkit/" in res.stdout


def test_the_gitignore_covers_what_the_lanes_init_wrote_will_drop(bare_repo: Path):
    """The lane's own artifact needs no entry any more — it lands under the
    already-ignored .crapkit/. What the pytest runner drops elsewhere does."""
    (bare_repo / "pyproject.toml").write_text("[project]\nname = \"x\"\n", encoding="utf-8")
    _git_commit_all(bare_repo, "add pyproject")

    res = run_cli(bare_repo, "init")

    assert res.returncode == 0, res.stderr
    ignored = (bare_repo / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert [ln for ln in ignored if not ln.startswith("#")] == [".crapkit/", ".coverage",
                                                                "__pycache__/"], res.stdout


def test_running_the_lane_init_scaffolded_leaves_git_status_empty(tmp_path: Path):
    """The class this closes: a consumer adopts crapkit, runs the lane it was
    handed, and its root grows a coverage file per lane. Real pytest, real
    coverage report, real `git status`."""
    repo = _bare_git_repo(tmp_path, "clean")
    (repo / "calc").mkdir()
    (repo / "calc" / "grade.py").write_text("def classify(n):\n    return 1 if n else 0\n",
                                            encoding="utf-8")
    (repo / "tests").mkdir()
    (repo / "tests" / "test_grade.py").write_text(
        "from calc.grade import classify\n\n\ndef test_classify():\n    assert classify(1) == 1\n",
        encoding="utf-8")
    (repo / "pyproject.toml").write_text('[project]\nname = "demo"\nversion = "0.1.0"\n',
                                         encoding="utf-8")
    _git_commit_all(repo, "sources")
    assert run_cli(repo, "init").returncode == 0
    _git_commit_all(repo, "adopt crapkit")

    res = run_cli(repo, "coverage")

    assert res.returncode == 0, res.stdout + res.stderr
    assert (repo / ".crapkit" / "cov" / "py.json").is_file()
    status = subprocess.run(["git", "status", "--porcelain"], cwd=repo,
                            check=True, capture_output=True, text=True).stdout
    assert status.strip() == "", status


def test_init_appends_to_an_existing_gitignore_and_keeps_what_was_there(bare_repo: Path):
    (bare_repo / ".gitignore").write_text("node_modules/\n", encoding="utf-8")
    _git_commit_all(bare_repo, "ignore node_modules")

    assert run_cli(bare_repo, "init").returncode == 0

    text = (bare_repo / ".gitignore").read_text(encoding="utf-8")
    assert text.startswith("node_modules/\n")
    assert ".crapkit/" in text.splitlines()


def test_git_never_sees_the_store_init_just_ignored(bare_repo: Path):
    """The whole point of the entries: crapkit's own writes must not show up as
    untracked files in the consumer's next `git status`."""
    assert run_cli(bare_repo, "init").returncode == 0
    _git_commit_all(bare_repo, "adopt crapkit")
    (bare_repo / ".crapkit").mkdir(exist_ok=True)
    (bare_repo / ".crapkit" / "cache.json").write_text("{}", encoding="utf-8")

    status = subprocess.run(["git", "status", "--porcelain"], cwd=bare_repo,
                            check=True, capture_output=True, text=True).stdout

    assert status.strip() == "", status


def test_version_names_the_program_that_produced_the_number(tmp_path: Path):
    res = run_cli(tmp_path, "--version")

    assert res.returncode == 0, res.stderr
    assert re.fullmatch(r"crapkit \d+\.\d+\.\d+", res.stdout.strip()), res.stdout


def test_doctor_passes_on_a_healthy_config(bare_repo: Path):
    assert run_cli(bare_repo, "init").returncode == 0
    res = run_cli(bare_repo, "doctor")
    assert res.returncode == 0, res.stdout + res.stderr
    assert "ok" in res.stdout


def _node_modules(repo: Path, *names: str) -> None:
    """node_modules as an install leaves it, untracked: each name at 2.1.9."""
    for name in names:
        path = repo / "node_modules" / name / "package.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"name": name, "version": "2.1.9"}), encoding="utf-8")


@pytest.fixture()
def vitest_repo(tmp_path: Path) -> Path:
    """A JS repo naming exactly one runner, which is what lets init route both
    of that runner's output files under .crapkit/. Its node_modules holds vitest
    and its coverage provider, so the vitest row has nothing to say."""
    repo = _bare_git_repo(tmp_path, "vitest")
    (repo / "src").mkdir()
    (repo / "src" / "app.ts").write_text("export function f(a: number) { return a ? 1 : 2; }\n",
                                         encoding="utf-8")
    (repo / "package.json").write_text(
        json.dumps({"scripts": {"test": "vitest run"}, "devDependencies": {"vitest": "^2.0.0"}}),
        encoding="utf-8")
    _git_commit_all(repo, "init")
    _node_modules(repo, "vitest", "@vitest/coverage-v8")
    return repo


def test_init_notes_a_vitest_lane_with_no_coverage_provider_and_exits_0(vitest_repo: Path):
    """The provider is the step that stopped most TypeScript first runs: init
    prints doctor's sentence as a note on stderr, after the summary on stdout,
    and still exits 0 (mission-9-03)."""
    shutil.rmtree(vitest_repo / "node_modules" / "@vitest")

    res = run_cli(vitest_repo, "init")

    assert res.returncode == 0, res.stdout + res.stderr
    assert res.stdout.startswith("wrote crapkit.toml"), res.stdout
    notes = [line for line in res.stderr.splitlines() if line.startswith("note: lane 'js' runs vitest 2.1.9")]
    assert len(notes) == 1, res.stderr
    assert ('coverage` will exit 5 (MISSING DEPENDENCY) - run npm i -D "@vitest/coverage-v8@2" in ., then `'
            in notes[0]), notes[0]


def test_init_on_a_vitest_repo_writes_a_lane_doctor_does_not_warn_about(vitest_repo: Path):
    """init wrote a JS lane with no results_artifact, so the first thing doctor
    said about a config init had just written was that its lane cannot run the
    crashed-worker check or no-new-failures. vitest ships the junit reporter, so
    the flags cost the reader nothing. The scoped_tests WARN is the one that
    stays: only the repo knows that command."""
    assert run_cli(vitest_repo, "init").returncode == 0

    res = run_cli(vitest_repo, "doctor")

    assert res.returncode == 0, res.stdout + res.stderr
    assert "results_artifact" not in res.stdout, res.stdout
    assert repo_warns(res.stdout) == [
        line for line in res.stdout.splitlines() if "scoped_tests" in line]


def test_doctor_reads_the_vitest_lane_init_wrote_from_its_test_script(vitest_repo: Path):
    """init writes `npm run test -- ...` for a package with a test script; the
    runner is read from the script that runs, in the text line and in --json."""
    assert run_cli(vitest_repo, "init").returncode == 0

    text = run_cli(vitest_repo, "doctor")
    report = json.loads(run_cli(vitest_repo, "doctor", "--json").stdout)

    assert SCRIPT_LINE in text.stdout.splitlines(), text.stdout
    assert [lane["toolchain"] for lane in report["lanes"]] == [
        {"name": "vitest", "source": "script"}]


def test_the_vitest_lane_init_writes_still_parses_under_the_lane_guard(vitest_repo: Path):
    """The istanbul command validator refuses a file filter beside --coverage,
    and `--outputFile=.crapkit/cov/js/junit.xml` must not read as one. Loading
    the config is what runs that guard."""
    from crapkit.config import load_config_text

    assert run_cli(vitest_repo, "init").returncode == 0

    cfg = load_config_text((vitest_repo / "crapkit.toml").read_text(encoding="utf-8"))

    (lane,) = cfg.lanes
    assert lane.results_artifact == ".crapkit/cov/js/junit.xml"
    assert lane.command.endswith("--reporter=default --reporter=junit "
                                 "--outputFile=.crapkit/cov/js/junit.xml"), lane.command


def test_doctor_flags_unknown_keys_with_their_names(bare_repo: Path):
    assert run_cli(bare_repo, "init").returncode == 0
    with open(bare_repo / "crapkit.toml", "a", encoding="utf-8") as f:
        f.write('\n[[scope]]\nname = "typo"\npaths = ["src"]\nlanguages = ["typescript"]\ntarrget = 5\n')
    res = run_cli(bare_repo, "doctor")
    assert res.returncode == 1, res.stdout + res.stderr
    assert "tarrget" in res.stdout


def test_doctor_names_the_keys_the_table_would_have_accepted(bare_repo: Path):
    assert run_cli(bare_repo, "init").returncode == 0
    toml = bare_repo / "crapkit.toml"
    toml.write_text(toml.read_text(encoding="utf-8").replace(
        "target = 6", "target = 6\nchurn_windo_months = 3"), encoding="utf-8")

    res = run_cli(bare_repo, "doctor")

    assert res.returncode == 1, res.stdout + res.stderr
    assert "churn_windo_months" in res.stdout
    assert "[crapkit] accepts these keys:" in res.stdout
    assert "churn_window_months" in res.stdout, "the real spelling rides the rejection"


def test_doctor_flags_a_scope_that_matches_no_files(bare_repo: Path):
    assert run_cli(bare_repo, "init").returncode == 0
    with open(bare_repo / "crapkit.toml", "a", encoding="utf-8") as f:
        f.write('\n[[scope]]\nname = "ghost"\npaths = ["nonexistent"]\nlanguages = ["python"]\n')
    res = run_cli(bare_repo, "doctor")
    assert res.returncode == 1, res.stdout + res.stderr
    assert "ghost" in res.stdout and "0 files" in res.stdout


def test_doctor_flags_a_lane_whose_cwd_is_missing(bare_repo: Path):
    assert run_cli(bare_repo, "init").returncode == 0
    with open(bare_repo / "crapkit.toml", "a", encoding="utf-8") as f:
        f.write('\n[[lane]]\nname = "unit"\ncommand = "npx vitest run --coverage"\n'
                'artifact = "coverage/coverage-final.json"\nparser = "istanbul"\n'
                'scopes = ["src"]\ncwd = "nowhere"\n')
    res = run_cli(bare_repo, "doctor")
    assert res.returncode == 1, res.stdout + res.stderr
    assert "nowhere" in res.stdout


def _add_globs(repo: Path, *globs: str) -> None:
    """Append globs to the [exclude] list init wrote, in TOML literal strings,
    so a backslash reaches the loader as typed."""
    path = repo / "crapkit.toml"
    added = "".join(f"  '{glob}',\n" for glob in globs)
    path.write_text(path.read_text(encoding="utf-8").replace("globs = [\n", f"globs = [\n{added}", 1),
                    encoding="utf-8")


def test_doctor_warns_on_an_exclude_glob_that_matches_no_tracked_file(bare_repo: Path):
    """A typo in a glob excluded nothing, silently: the generated files stayed
    scored and doctor printed `no problems found`. The glob is quoted as the
    file holds it; a backslash glob that matches is read as git's spelling and
    says nothing, and neither do init's own defaults."""
    (bare_repo / "src" / "gen").mkdir()
    (bare_repo / "src" / "gen" / "client.ts").write_text("export const c = 1;\n", encoding="utf-8")
    _git_commit_all(bare_repo, "generated client")
    assert run_cli(bare_repo, "init").returncode == 0
    _add_globs(bare_repo, "src\\gen\\**", "src/gne/**", "pylib\\gen\\")

    res = run_cli(bare_repo, "doctor")
    report = json.loads(run_cli(bare_repo, "doctor", "--json").stdout)

    assert res.returncode == 0, res.stdout + res.stderr
    warned = _starting(res.stdout.splitlines(), "WARN [exclude] glob")
    assert warned == [
        "WARN [exclude] glob 'src/gne/**' matches no tracked file, so it excludes nothing; "
        "fix the path or delete the glob",
        "WARN [exclude] glob 'pylib\\\\gen\\\\' matches no tracked file (read as 'pylib/gen/**'), "
        "so it excludes nothing; fix the path or delete the glob"], res.stdout
    assert "doctor: no problems found" in res.stdout, "a WARN never fails doctor"
    assert _starting(report["warnings"], "[exclude]") == [line[5:] for line in warned]


def _starting(lines: list[str], prefix: str) -> list[str]:
    return [line for line in lines if line.startswith(prefix)]


@pytest.mark.skipif(os.name == "nt", reason="a Windows checkout cannot hold a name with \\")
def test_doctor_names_a_tracked_file_whose_name_holds_a_backslash(bare_repo: Path):
    """Legal on POSIX, and read as a directory separator by every file crapkit
    reads a path out of, so the file cannot be measured."""
    (bare_repo / "pylib" / "we\\ird.py").write_text("def w():\n    return 1\n", encoding="utf-8")
    _git_commit_all(bare_repo, "a backslash name")
    assert run_cli(bare_repo, "init").returncode == 0

    res = run_cli(bare_repo, "doctor")

    (line,) = [ln for ln in res.stdout.splitlines() if "hold \\ in their name" in ln]
    assert line.startswith("WARN 1 tracked file(s) hold \\ in their name"), line
    assert line.endswith(": pylib/we\\ird.py; rename each without the \\"), line


def test_doctor_show_files_lists_scope_members(bare_repo: Path):
    assert run_cli(bare_repo, "init").returncode == 0
    res = run_cli(bare_repo, "doctor", "--show-files")
    assert "src/app.ts" in res.stdout


@pytest.fixture()
def tight_repo(tmp_path: Path) -> Path:
    """mini_repo sources with target = 1 and only the hermetic unit lane, so its
    real functions all sit over the ceiling and seed has something to mark."""
    repo = tmp_path / "tight"
    shutil.copytree(FIXTURES / "mini_repo", repo)
    (repo / "crapkit.toml").write_text(
        '[crapkit]\ntarget = 1\n\n'
        '[[scope]]\nname = "src"\npaths = ["src"]\nlanguages = ["typescript"]\n\n'
        '[exclude]\nglobs = ["**/node_modules/**", "**/*.test.ts"]\n\n'
        '[[lane]]\nname = "unit"\ncommand = "python make_cov.py"\n'
        'artifact = "coverage/coverage-final.json"\nparser = "istanbul"\nscopes = ["src"]\n',
        encoding="utf-8")
    (repo / ".gitignore").write_text(".crapkit/\ncoverage/\n__pycache__/\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True, capture_output=True)
    _git_commit_all(repo, "init")
    return repo


def test_ratchet_report_burn_down_from_history(tight_repo: Path):
    assert run_cli(tight_repo, "coverage", "--json").returncode == 0
    assert run_cli(tight_repo, "ratchet", "seed").returncode == 0
    # mark rows only: the file opens with a metric stamp comment, then the header
    marks = len([ln for ln in (tight_repo / "crapkit-ratchet.tsv").read_text(
        encoding="utf-8").strip().splitlines() if not ln.startswith(("#", "path\t"))])
    assert marks >= 1
    _git_commit_all(tight_repo, "seed the debt")

    (tight_repo / "src" / "app.ts").unlink()
    _git_commit_all(tight_repo, "drop app.ts")
    assert run_cli(tight_repo, "coverage", "--json").returncode == 0
    assert run_cli(tight_repo, "ratchet", "prune").returncode == 0
    _git_commit_all(tight_repo, "repay the debt")

    res = run_cli(tight_repo, "ratchet", "report", "--json")
    assert res.returncode == 0, res.stderr
    rep = json.loads(res.stdout)
    assert rep["open"] == 0
    assert rep["dropped_total"] == marks
    assert rep["dropped_last_30d"] == marks, "both commits land inside the trailing window"


def test_ratchet_report_enforce_flags_stalled_repayment(tight_repo: Path):
    assert run_cli(tight_repo, "coverage", "--json").returncode == 0
    assert run_cli(tight_repo, "ratchet", "seed").returncode == 0
    _git_commit_all(tight_repo, "seed the debt")
    toml = (tight_repo / "crapkit.toml").read_text(encoding="utf-8")
    (tight_repo / "crapkit.toml").write_text(
        toml.replace("target = 1", "target = 1\nrepayment_min_per_30d = 1"), encoding="utf-8")

    res = run_cli(tight_repo, "ratchet", "report", "--enforce")
    assert res.returncode == 1, res.stdout + res.stderr
    assert "POLICY" in res.stdout and "stalled" in res.stdout

    plain = run_cli(tight_repo, "ratchet", "report")
    assert plain.returncode == 0, "without --enforce the report only informs"


def test_ratchet_merge_driver_contract(tmp_path: Path):
    """git calls the driver as `crapkit ratchet merge %O %A %B` and expects the
    result in %A — with no crapkit.toml in sight (git temp dirs have none)."""
    header = "path\tlong_name\tcrap\n"
    base, ours, theirs = tmp_path / "b.tsv", tmp_path / "o.tsv", tmp_path / "t.tsv"
    base.write_text(header + "src/a.ts\tf( )\t50.0000\n", encoding="utf-8")
    ours.write_text(header + "src/a.ts\tf( )\t30.0000\n", encoding="utf-8")
    theirs.write_text(header + "src/a.ts\tf( )\t20.0000\n", encoding="utf-8")
    res = run_cli(tmp_path, "ratchet", "merge", str(base), str(ours), str(theirs))
    assert res.returncode == 0, res.stderr
    assert "20.0000" in ours.read_text(encoding="utf-8")


def test_sarif_export_and_github_annotations(tight_repo: Path):
    res = run_cli(tight_repo, "coverage", "--sarif", "out.sarif", "--github")
    assert res.returncode == 0, res.stderr
    doc = json.loads((tight_repo / "out.sarif").read_text(encoding="utf-8"))
    assert doc["version"] == "2.1.0"
    results = doc["runs"][0]["results"]
    uris = {r["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] for r in results}
    assert "src/app.ts" in uris, "target 1 puts the fixture functions over the ceiling"
    assert all(r["ruleId"] == "crapkit/over-target" for r in results)
    assert "::warning file=src/app.ts,line=" in res.stdout


def test_ratchet_seed_then_prune_lifecycle(tight_repo: Path):
    assert run_cli(tight_repo, "coverage", "--json").returncode == 0

    seeded = run_cli(tight_repo, "ratchet", "seed")
    assert seeded.returncode == 0, seeded.stderr
    ratchet_path = tight_repo / "crapkit-ratchet.tsv"
    first = ratchet_path.read_text(encoding="utf-8")
    assert len(first.strip().splitlines()) > 1, "seed must write marks for over-target functions"

    again = run_cli(tight_repo, "ratchet", "seed")
    assert again.returncode == 0
    assert ratchet_path.read_text(encoding="utf-8") == first, "re-seeding must change nothing"
    assert "added 0" in again.stdout

    (tight_repo / "src" / "app.ts").unlink()
    _git_commit_all(tight_repo, "drop app.ts")
    assert run_cli(tight_repo, "coverage", "--json").returncode == 0

    pruned = run_cli(tight_repo, "ratchet", "prune")
    assert pruned.returncode == 0, pruned.stderr
    remaining = [ln for ln in ratchet_path.read_text(encoding="utf-8").strip().splitlines()
                 if not ln.startswith("#")]  # the metric stamp survives an emptied ratchet
    assert remaining == ["path\tlong_name\tcrap"]
    assert "pruned" in pruned.stdout


# --- the environment the scaffolded lane binds to -----------------------------

@pytest.fixture()
def locked_repo(tmp_path: Path) -> Path:
    """A pytest project that pins its environment with uv, which is the shape
    two worktrees of one branch are usually checked out in."""
    repo = tmp_path / "locked"
    (repo / "pylib").mkdir(parents=True)
    (repo / "pylib" / "mod.py").write_text("def g(x):\n    return x or 0\n", encoding="utf-8")
    (repo / "pyproject.toml").write_text('[project]\nname = "faro"\n', encoding="utf-8")
    (repo / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True, capture_output=True)
    _git_commit_all(repo, "init")
    return repo


def test_init_binds_the_lane_to_the_environment_the_lockfile_pins(locked_repo: Path):
    """A bare `python` binds to whatever venv the shell has active. Run in one
    worktree with another worktree's venv active, that lane measures the other
    checkout — and when the two APIs agree it does so silently."""
    res = run_cli(locked_repo, "init")
    assert res.returncode == 0, res.stderr

    from crapkit.config import load_config_text
    cfg = load_config_text((locked_repo / "crapkit.toml").read_text(encoding="utf-8"))
    (lane,) = cfg.lanes
    assert lane.command.startswith("uv run python -m pytest ")
    assert dict(cfg.scoped_tests)["pylib"].startswith("uv run python -m pytest ")


def test_the_same_project_without_a_lockfile_keeps_the_bare_interpreter(locked_repo: Path):
    (locked_repo / "uv.lock").unlink()
    _git_commit_all(locked_repo, "drop the lockfile")

    assert run_cli(locked_repo, "init").returncode == 0

    from crapkit.config import load_config_text
    cfg = load_config_text((locked_repo / "crapkit.toml").read_text(encoding="utf-8"))
    # Any of the three names init falls back through, `py` included: which one
    # resolves is the machine's answer, and only the manager prefix is gone.
    assert re.match(r"(python3?|py) -m pytest ", cfg.lanes[0].command)


@pytest.fixture()
def unmarked_locked_repo(tmp_path: Path) -> Path:
    """uv pins the environment, and no pytest marker file names the runner, so
    init writes the coveragepy lane as a commented template rather than live."""
    repo = tmp_path / "unmarked"
    (repo / "pylib").mkdir(parents=True)
    (repo / "pylib" / "mod.py").write_text("def g(x):\n    return x or 0\n", encoding="utf-8")
    (repo / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True, capture_output=True)
    _git_commit_all(repo, "init")
    return repo


def test_the_commented_lane_template_names_the_python_the_lockfile_pins(
        unmarked_locked_repo: Path):
    """The template is the command a reader uncomments. Written with a bare
    `python` on a uv repo it hands them the environment bug init exists to
    avoid, one uncomment later."""
    assert run_cli(unmarked_locked_repo, "init").returncode == 0

    text = (unmarked_locked_repo / "crapkit.toml").read_text(encoding="utf-8")

    assert '# command = "uv run python -m pytest --cov' in text
    assert '# pylib = "uv run python -m pytest -q' in text, \
        "the commented scoped-tests entry reads the same launcher"


def test_without_a_lockfile_the_commented_template_keeps_the_bare_interpreter(
        unmarked_locked_repo: Path):
    (unmarked_locked_repo / "uv.lock").unlink()
    _git_commit_all(unmarked_locked_repo, "drop the lockfile")

    assert run_cli(unmarked_locked_repo, "init").returncode == 0

    text = (unmarked_locked_repo / "crapkit.toml").read_text(encoding="utf-8")

    assert re.search(r'# command = "(\{python\}|python3?|py) -m pytest --cov', text), text


# --- the virtualenv the repo carries ------------------------------------------
#
# A library whose own .venv holds pytest, checked out where the PATH python holds
# none: init wrote `python -m pytest --cov`, doctor called that config clean, and
# `crapkit coverage` exited 5 on "No module named pytest" with the right
# interpreter sitting in the tree the whole time.

_VENV_LAUNCHER = r".venv\Scripts\python.exe" if os.name == "nt" else ".venv/bin/python"


def _repo_venv(repo: Path) -> None:
    """A real virtualenv in the repo, with pytest importable through it.

    `--without-pip` keeps it under a second, and a stub on its own path answers
    the import: what this test is about is which interpreter init names, not
    what a package installer does.
    """
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(repo / ".venv")],
                   check=True, capture_output=True)
    (site,) = (repo / ".venv").glob("**/site-packages")
    for module in ("pytest.py", "pytest_cov.py"):
        (site / module).write_text("", encoding="utf-8")


def test_init_binds_the_lane_to_the_venv_the_repo_carries(pytest_repo: Path):
    """The lane and step 4 both, because a lane measuring one environment while
    the scoped tests run in another is the same bug one command later."""
    _repo_venv(pytest_repo)

    res = run_cli(pytest_repo, "init")

    assert res.returncode == 0, res.stderr
    from crapkit.config import load_config_text
    cfg = load_config_text((pytest_repo / "crapkit.toml").read_text(encoding="utf-8"))
    (lane,) = cfg.lanes
    assert lane.command.startswith(f"{_VENV_LAUNCHER} -m pytest "), lane.command
    assert dict(cfg.scoped_tests)["pylib"].startswith(f"{_VENV_LAUNCHER} -m pytest ")
    assert "pytest_cov" not in res.stderr, "the venv carries the plugin: nothing to say"


def test_doctor_clears_the_venv_lane_init_just_wrote(pytest_repo: Path):
    """The config init writes has to survive its own doctor. This one names a
    path rather than a bare word, and doctor both resolves it and starts it.

    Asked twice, from two directories. `--repo` is how every caller that is not
    a shell reaches doctor — `mcp_server._run_cli` spawns
    `crapkit doctor --repo <repo>` with no cwd of its own — and a relative
    launcher read against the caller's directory instead of the repo's failed
    that call on every repo but the one the caller happened to be sitting in.
    """
    _repo_venv(pytest_repo)
    assert run_cli(pytest_repo, "init").returncode == 0

    inside = run_cli(pytest_repo, "doctor")
    outside = run_cli(pytest_repo.parent, "doctor", "--repo", str(pytest_repo))

    for res in (inside, outside):
        assert res.returncode == 0, res.stdout
        assert "does not resolve" not in res.stdout and "cannot run" not in res.stdout


def test_a_venv_without_pytest_leaves_the_bare_name_alone(pytest_repo: Path):
    """An empty environment is not the one the lane wants. Naming it would
    trade a lane that runs the wrong python for one that runs no pytest."""
    subprocess.run([sys.executable, "-m", "venv", "--without-pip",
                    str(pytest_repo / ".venv")], check=True, capture_output=True)

    assert run_cli(pytest_repo, "init").returncode == 0

    from crapkit.config import load_config_text
    cfg = load_config_text((pytest_repo / "crapkit.toml").read_text(encoding="utf-8"))
    assert re.match(r"(python3?|py) -m pytest ", cfg.lanes[0].command), cfg.lanes[0].command
# --- what init leaves outside every scope -------------------------------------
#
# init refuses to build a scope out of a root-level loose file or a
# dot-directory, and the excludes it wrote missed both, so doctor came back with
# a FAIL on files init itself had walked past: a root conftest.py, a .github
# helper, and a vendored tree the root form of `**/vendor/**` never reached.

@pytest.fixture()
def scattered_repo(tmp_path: Path) -> Path:
    """A python repo carrying a root conftest.py, a .github helper and a
    vendored tree, each written in a language one of its scopes declares."""
    repo = _bare_git_repo(tmp_path, "scattered")
    (repo / "pylib").mkdir()
    (repo / "pylib" / "mod.py").write_text("def g(x):\n    return x or 0\n", encoding="utf-8")
    (repo / "pyproject.toml").write_text('[project]\nname = "scattered"\n', encoding="utf-8")
    (repo / "conftest.py").write_text("import sys\n", encoding="utf-8")
    (repo / ".github" / "workflows").mkdir(parents=True)
    (repo / ".github" / "workflows" / "gen.py").write_text("def gen():\n    return 1\n",
                                                           encoding="utf-8")
    (repo / "vendor").mkdir()
    (repo / "vendor" / "lib.py").write_text("def v():\n    return 1\n", encoding="utf-8")
    _git_commit_all(repo, "init")
    return repo


def test_init_scopes_only_the_source_and_doctor_agrees_with_it(scattered_repo: Path):
    res = run_cli(scattered_repo, "init")
    assert res.returncode == 0, res.stderr
    assert "1 scope(s): pylib" in res.stdout, res.stdout

    doctor = run_cli(scattered_repo, "doctor")

    assert doctor.returncode == 0, doctor.stdout + doctor.stderr
    assert "no scope path" not in doctor.stdout, doctor.stdout


def test_a_repo_root_vendor_tree_never_becomes_a_lane_less_scope(scattered_repo: Path):
    """The scope doctor FAILed: init made one out of vendor/, and no lane
    measured it."""
    assert run_cli(scattered_repo, "init").returncode == 0

    config = (scattered_repo / "crapkit.toml").read_text(encoding="utf-8")

    assert 'name = "vendor"' not in config, config


# --- a workspace repo names its runner one level down -------------------------

@pytest.fixture()
def workspace_repo(tmp_path: Path) -> Path:
    """A monorepo whose root test script only chains the workspaces': vitest
    lives in web/, and so does the only package.json that names it."""
    repo = _bare_git_repo(tmp_path, "workspace")
    (repo / "web" / "src").mkdir(parents=True)
    (repo / "web" / "src" / "app.ts").write_text(
        "export function f(a: number) { return a ? 1 : 2; }\n", encoding="utf-8")
    (repo / "package.json").write_text(
        json.dumps({"private": True, "workspaces": ["web"],
                    "scripts": {"test": "npm run --workspaces test"}}), encoding="utf-8")
    (repo / "web" / "package.json").write_text(
        json.dumps({"name": "web", "scripts": {"test": "vitest run"},
                    "devDependencies": {"vitest": "^2.0.0"}}), encoding="utf-8")
    _git_commit_all(repo, "init")
    return repo


def test_init_runs_the_js_lane_where_the_runner_lives(workspace_repo: Path):
    from crapkit.config import load_config_text

    assert run_cli(workspace_repo, "init").returncode == 0

    cfg = load_config_text((workspace_repo / "crapkit.toml").read_text(encoding="utf-8"))

    (lane,) = cfg.lanes
    assert lane.name == "js-web"
    assert lane.cwd == "web"
    assert "--coverage.reportsDirectory=../.crapkit/cov/js-web" in lane.command
    assert lane.artifact == ".crapkit/cov/js-web/coverage-final.json", "resolved from the root"
    assert lane.results_artifact == ".crapkit/cov/js-web/junit.xml"


def test_the_workspace_lane_reads_its_runner_from_the_package_in_its_cwd(workspace_repo: Path):
    """The root's test script only chains the workspaces; web/'s runs vitest."""
    assert run_cli(workspace_repo, "init").returncode == 0

    res = run_cli(workspace_repo, "doctor")

    assert 'ok   lane \'js-web\': runs vitest (named in package.json script "test")' in res.stdout.splitlines(), res.stdout


def test_doctor_has_nothing_to_say_about_the_workspace_lane(workspace_repo: Path):
    """Both WARNs the reporter got on this shape: no results_artifact, and a
    coverage report written at the repo root. The workspace's packages are
    hoisted to the root's node_modules, vitest and its provider among them."""
    assert run_cli(workspace_repo, "init").returncode == 0
    _node_modules(workspace_repo, "vitest", "@vitest/coverage-v8")

    res = run_cli(workspace_repo, "doctor")

    assert res.returncode == 0, res.stdout + res.stderr
    assert "results_artifact" not in res.stdout, res.stdout
    assert "at the repo root" not in res.stdout, res.stdout
# --- a repo whose pytest.ini names more than one testpath ---------------------

def test_init_writes_the_per_testpath_lanes_a_suite_that_cannot_collect_needs(tmp_path: Path):
    """The reported repo: four testpaths, and collecting them in one process
    dies on a conftest registered twice. The full-suite lane init writes cannot
    run there, and the only opt-out the refusal used to name measures one
    testpath and drops the rest. init now writes the multi-lane fallback beside
    the lane, commented out, and what it wrote loads when uncommented."""
    repo = tmp_path / "multi"
    (repo / "pylib").mkdir(parents=True)
    (repo / "pylib" / "mod.py").write_text("def g(x):\n    return x or 0\n", encoding="utf-8")
    (repo / "pytest.ini").write_text("[pytest]\ntestpaths = conform pylib\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True, capture_output=True)
    _git_commit_all(repo, "init")

    assert run_cli(repo, "init").returncode == 0

    text = (repo / "crapkit.toml").read_text(encoding="utf-8")
    assert '# name = "py-conform"' in text
    assert '# name = "py-pylib"' in text
    assert text.count("# full_suite = false") == 2
    assert run_cli(repo, "doctor").returncode == 0, "the config init wrote still checks out"


# --- files and settings init and doctor did not write -------------------------

_PS1 = "function Get-A {\n  param($x)\n  if ($x) { 1 } else { 2 }\n}\n"
_CONFIG = ('[crapkit]\ntarget = 6\n\n[[scope]]\nname = "src"\npaths = ["src"]\n'
           'languages = ["powershell"]\ncoverage_optional = true\n')


def _doctor_repo(tmp_path: Path, name: str, source: bytes) -> Path:
    repo = _bare_git_repo(tmp_path, name)
    (repo / "src").mkdir()
    (repo / "src" / "a.ps1").write_bytes(source)
    (repo / "src" / "b.ps1").write_bytes(_PS1.replace("Get-A", "Get-B").encode())
    (repo / "crapkit.toml").write_text(_CONFIG, encoding="utf-8")
    _git_commit_all(repo, "init")
    return repo


def _notes(stdout: str) -> list[str]:
    return [line for line in stdout.splitlines() if line.startswith("note ")]


SOURCES = [
    # id, the bytes of src/a.ps1, how doctor's UTF-16 note names the mark (None: no note).
    # Out-File writes the little-endian mark, never the big-endian one.
    ("utf16-le", _PS1.encode("utf-16"), "the PowerShell 5.1 Out-File default"),
    ("utf16-be", b"\xfe\xff" + _PS1.encode("utf-16-be"), "big-endian"),
    ("utf8", _PS1.encode(), None),
    ("utf8-bom", b"\xef\xbb\xbf" + _PS1.encode(), None),
    ("cp1252", _PS1.replace("Get-A", "Get-Caf\xe9").encode("cp1252"), None),
]


@pytest.mark.parametrize("source, noted", [row[1:] for row in SOURCES], ids=[row[0] for row in SOURCES])
def test_doctor_notes_a_utf16_source_and_keeps_its_exit_code(tmp_path: Path, source, noted):
    """crapkit scores a UTF-16 source, and git diffs it as binary. doctor says
    so once, as a note, which never moves the exit code."""
    control = run_cli(_doctor_repo(tmp_path, "control", _PS1.encode()), "doctor")

    res = run_cli(_doctor_repo(tmp_path, "subject", source), "doctor")

    assert res.returncode == control.returncode == 0, res.stdout + res.stderr
    utf16 = [note for note in _notes(res.stdout) if "UTF-16" in note]
    assert utf16 == ([f"note 1 source file(s) open with a UTF-16 byte-order mark, {noted}: "
                      "src/a.ps1. crapkit scores them, but git diffs them as binary; save them "
                      "as UTF-8 (PowerShell: Set-Content -Encoding utf8) to diff them as text"]
                     if noted else [])


ENCODINGS = [
    # id, i18n.commitEncoding, whether doctor notes it
    ("unset", None, False),
    ("utf-8", "UTF-8", False),
    ("utf8-lower", "utf8", False),
    ("iso-8859-1", "ISO-8859-1", True),
    ("gbk", "gbk", True),
]


@pytest.mark.parametrize("value, noted", [row[1:] for row in ENCODINGS], ids=[row[0] for row in ENCODINGS])
def test_doctor_notes_a_commit_encoding_that_is_not_utf8(tmp_path: Path, value, noted):
    """Git for Windows passes a message and a name as UTF-8, and under
    i18n.commitEncoding=ISO-8859-1 git stores those bytes labelled Latin-1,
    so every reader that asks for UTF-8, crapkit included, gets José back as
    JosÃ©."""
    repo = _doctor_repo(tmp_path, "repo", _PS1.encode())
    if value:
        subprocess.run(["git", "config", "i18n.commitEncoding", value], cwd=repo, check=True)

    res = run_cli(repo, "doctor")

    assert res.returncode == 0, res.stdout + res.stderr
    encoding = [note for note in _notes(res.stdout) if "i18n.commitEncoding" in note]
    assert encoding == ([f"note i18n.commitEncoding is {value}: git labels each new commit "
                         f"{value} and crapkit reads commits back as UTF-8, so a name or "
                         "subject a client wrote in UTF-8 (Git for Windows does) comes out "
                         f"garbled, its accented letters read as {value} characters, in "
                         "churn and history; unset it (git config --unset "
                         f"i18n.commitEncoding) unless this repo's clients write {value}"]
                        if noted else [])


INIT_FILES = [
    # id, file, bytes, env, the exit code and the stderr line init must end with
    ("utf16-package-json", "package.json", '{"name": "d"}\n'.encode("utf-16"), {}, 3,
     "crapkit: init wrote no file: package.json is not UTF-8 (first bytes ff fe = UTF-16, "
     "the PowerShell 5.1 Out-File default); save it as UTF-8"),
    ("utf16-package-json-force-color", "package.json", '{"name": "d"}\n'.encode("utf-16"),
     {"FORCE_COLOR": "1"}, 3,
     "crapkit: init wrote no file: package.json is not UTF-8 (first bytes ff fe = UTF-16, "
     "the PowerShell 5.1 Out-File default); save it as UTF-8"),
    ("utf16-gitignore-force-color", ".gitignore", "build/\n".encode("utf-16"),
     {"FORCE_COLOR": "1"}, 0,
     "crapkit: left .gitignore as it was: it is UTF-16 (first bytes ff fe, the PowerShell 5.1 "
     "Out-File default), which git cannot read; save it as UTF-8 and add .crapkit/"),
    ("utf16-gitattributes-force-color", ".gitattributes", "*.png binary\n".encode("utf-16"),
     {"FORCE_COLOR": "1"}, 0,
     "crapkit: left .gitattributes as it was: it is UTF-16 (first bytes ff fe, the PowerShell 5.1 "
     "Out-File default), which git cannot read; save it as UTF-8 and add "
     "crapkit-reasons.tsv merge=union"),
    ("utf8-bom-gitignore-force-color", ".gitignore", b"\xef\xbb\xbfbuild/\n",
     {"FORCE_COLOR": "1"}, 0, ""),
    ("utf8-gitignore", ".gitignore", b"build/\n", {}, 0, ""),
]


@pytest.mark.parametrize("name, body, env, code, last", [row[1:] for row in INIT_FILES],
                         ids=[row[0] for row in INIT_FILES])
def test_init_ends_in_a_sentence_never_a_traceback(tmp_path: Path, name, body, env, code, last):
    """A UTF-16 .gitignore or package.json ended init in a traceback at exit 1,
    which Python 3.13 and later colour under FORCE_COLOR, and the .gitignore
    one came after crapkit.toml was written. Spawned, so the interpreter reads
    FORCE_COLOR as it starts."""
    repo = _bare_git_repo(tmp_path, "repo")
    (repo / "src").mkdir()
    (repo / "src" / "app.ts").write_text("export function f(a: number) { return a ? 1 : 2; }\n",
                                         encoding="utf-8")
    (repo / name).write_bytes(body)
    _git_commit_all(repo, "init")

    res = run_cli(repo, "init", env_extra=env)

    assert res.returncode == code, res.stderr
    assert "Traceback" not in res.stderr and "\x1b[" not in res.stderr, res.stderr
    assert (res.stderr.splitlines() or [""])[-1] == last
    assert (repo / "crapkit.toml").is_file() is (code == 0)


# init on a package.json whose fields are null: npm reads such a file, and init
# ended in a TypeError before it wrote crapkit.toml.

_NULL_FIELDS = {
    "scripts-null": ({"package.json": {"scripts": None, "devDependencies": {"vitest": "^2"}}},
                     "npx vitest run --coverage ", ""),
    "devDependencies-null": ({"package.json": {"scripts": {"test": "vitest run"},
                                               "devDependencies": None}},
                             "npm run test -- --coverage", ""),
    "workspace-devDependencies-null": (
        {"package.json": {"scripts": {"test": "npm run --workspaces test"}},
         "web/package.json": {"devDependencies": None}},
        "npm run test -- --coverage", ""),
    # Not a null: the control that a UTF-8 file with non-ASCII text reads as it did.
    "utf8-non-ascii-description": ({"package.json": {"description": "café 世界",
                                                     "scripts": {"test": "vitest run"}}},
                                   "npm run test -- --coverage", ""),
}


@pytest.mark.parametrize("shape", list(_NULL_FIELDS))
def test_init_reads_a_package_json_whose_fields_are_null(tmp_path: Path, shape: str):
    from crapkit.config import load_config_text

    files, command, cwd = _NULL_FIELDS[shape]
    repo = _bare_git_repo(tmp_path, "nulls")
    (repo / "src").mkdir()
    (repo / "src" / "app.ts").write_text("export function f(a: number) { return a ? 1 : 2; }\n",
                                         encoding="utf-8")
    for name, payload in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    _git_commit_all(repo, "init")

    res = run_cli(repo, "init")

    assert res.returncode == 0, res.stdout + res.stderr
    (lane,) = load_config_text((repo / "crapkit.toml").read_text(encoding="utf-8")).lanes
    assert lane.command.startswith(command), lane.command
    assert lane.cwd == cwd


def test_init_adds_reasons_union_line_to_gitattributes_and_git_check_attr_sees_it(bare_repo: Path):
    """Fresh init writes `crapkit-reasons.tsv merge=union` to `.gitattributes`,
    and `git check-attr merge` reports `union` for root and nested sidecar paths."""
    res = run_cli(bare_repo, "init")

    assert res.returncode == 0, res.stderr
    assert "added to .gitattributes: crapkit-reasons.tsv merge=union" in res.stdout
    lines = (bare_repo / ".gitattributes").read_text(encoding="utf-8").splitlines()
    assert "crapkit-reasons.tsv merge=union" in lines
    for rel in ("crapkit-reasons.tsv", "debt/sub/crapkit-reasons.tsv"):
        attr = subprocess.run(["git", "check-attr", "merge", "--", rel], cwd=bare_repo,
                              check=True, capture_output=True, text=True).stdout.strip()
        assert attr.endswith(": merge: union"), attr


def test_second_init_upgrades_pre_090_repo_with_only_gitattributes(bare_repo: Path):
    """A repo initialized before 0.9.0 has crapkit.toml and .gitignore but no
    .gitattributes; a second `crapkit init` leaves both untouched and adds only
    the missing union line."""
    assert run_cli(bare_repo, "init").returncode == 0
    toml_before = (bare_repo / "crapkit.toml").read_bytes()
    ignore_before = (bare_repo / ".gitignore").read_bytes()
    (bare_repo / ".gitattributes").unlink()

    res = run_cli(bare_repo, "init")

    assert res.returncode == 0, res.stderr
    assert (bare_repo / "crapkit.toml").read_bytes() == toml_before
    assert (bare_repo / ".gitignore").read_bytes() == ignore_before
    assert "added to .gitattributes: crapkit-reasons.tsv merge=union" in res.stdout
    assert "added to .gitignore" not in res.stdout
    assert "crapkit-reasons.tsv merge=union" in (bare_repo / ".gitattributes").read_text(encoding="utf-8")


@contextmanager
def _read_only_dir(folder: Path):
    """Make `folder` unwritable on POSIX (chmod 0555) or Windows (NTFS icacls
    deny-write), and always restore it so tmp_path teardown succeeds."""
    if sys.platform == "win32":
        user = subprocess.run(["whoami"], capture_output=True, text=True, check=True).stdout.strip()
        # (AD,WD) denies adding files and subfolders without denying SYNCHRONIZE,
        # which Windows SetCurrentDirectoryW needs when cwd is the read-only tree.
        subprocess.run(["icacls", str(folder), "/deny", f"{user}:(AD,WD)"],
                       check=True, capture_output=True)
        try:
            yield
        finally:
            subprocess.run(["icacls", str(folder), "/remove:d", user],
                           check=True, capture_output=True)
    else:
        folder.chmod(0o555)
        try:
            yield
        finally:
            folder.chmod(0o755)


def test_init_refuses_to_write_when_emitted_lane_fails_lint(pytest_repo: Path, monkeypatch):
    """init's self-check calls refuse_lint on the lanes it is about to write:
    a lane failing lane_command.lint exits 3 and writes no crapkit.toml,
    .gitignore or .gitattributes."""
    from crapkit import scaffold

    real_starter = scaffold.starter_toml

    def narrowing_starter(*args, **kwargs):
        text = real_starter(*args, **kwargs)
        narrowed = text.replace(" -m pytest ", " -m pytest tests ", 1)
        assert narrowed != text
        return narrowed

    monkeypatch.setattr(scaffold, "starter_toml", narrowing_starter)

    res = run_cli(pytest_repo, "init", spawn=False)

    assert res.returncode == 3, res.stdout + res.stderr
    assert "lane 'py': positional argument 'tests' narrows a full-suite coverage run" in res.stderr
    for name in ("crapkit.toml", ".gitignore", ".gitattributes"):
        assert not (pytest_repo / name).exists(), f"{name} must not be written when lint refuses"


@pytest.mark.skipif(sys.platform != "win32" and getattr(os, "geteuid", lambda: 1)() == 0,
                    reason="root bypasses POSIX permissions")
@pytest.mark.parametrize("case, expected_file", [
    ("read-only-dir", ".gitignore"),
    ("read-only-gitignore", ".gitignore"),
    ("read-only-dir-dotfiles-ready", "crapkit.toml"),
], ids=["dir", "gitignore", "toml"])
def test_init_stops_with_tool_error_on_read_only_repo(bare_repo: Path, case: str, expected_file: str):
    """On a read-only repo or dotfile, init stops cleanly at exit 5 naming the
    file and OS cause instead of dying with an uncaught PermissionError traceback."""
    if case == "read-only-dir-dotfiles-ready":
        (bare_repo / ".gitignore").write_text(".crapkit/\n", encoding="utf-8")
        (bare_repo / ".gitattributes").write_text("crapkit-reasons.tsv merge=union\n", encoding="utf-8")
        _git_commit_all(bare_repo, "dotfiles")
    elif case == "read-only-gitignore":
        (bare_repo / ".gitignore").write_text("build/\n", encoding="utf-8")
        _git_commit_all(bare_repo, "gitignore")

    if case == "read-only-gitignore":
        target = bare_repo / ".gitignore"
        target.chmod(0o444)
        try:
            res = run_cli(bare_repo, "init")
        finally:
            target.chmod(0o644)
    else:
        with _read_only_dir(bare_repo):
            res = run_cli(bare_repo, "init")

    assert res.returncode == 5, res.stdout + res.stderr
    assert "Traceback" not in res.stderr, res.stderr
    assert f"cannot write {expected_file}:" in res.stderr, res.stderr
    assert not (bare_repo / "crapkit.toml").exists()


def test_doctor_tune_visible_only_hides_held_out_lanes_conflicts_stamps_and_durations(tmp_path: Path):
    """doctor --tune --visible-only must omit held-out lanes from lane counts,
    shared coverage-data warnings, unmeasured names, durations, and mangled stamp
    warnings, while plain doctor --tune still includes them."""
    scope = '[[scope]]\nname = "src"\npaths = ["src"]\nlanguages = ["python"]\n'
    unit = ('\n[[lane]]\nname = "unit"\ncommand = "python -m pytest --cov=src"\n'
            'artifact = ".crapkit/cov/unit.json"\nparser = "coveragepy"\nscopes = ["src"]\n')
    hidden = ('\n[[lane]]\nname = "hidden"\ncommand = "python -m pytest --cov=src"\n'
              'artifact = ".crapkit/cov/hidden.json"\nparser = "coveragepy"\n'
              'scopes = ["src"]\nrole = "held_out"\n')
    hidden_timed = ('\n[[lane]]\nname = "hidden_timed"\ncommand = "python -m pytest --cov=src"\n'
                    'artifact = ".crapkit/cov/hidden_timed.json"\nparser = "coveragepy"\n'
                    'scopes = ["src"]\nenv = { COVERAGE_FILE = ".coverage.ht" }\n'
                    'role = "held_out"\n')
    stamps_with = json.dumps({
        ".crapkit/cov/unit.json": {"commit": "a" * 40, "lane": "unit", "seconds": 4.0},
        ".crapkit/cov/hidden.json": "mangled-not-a-dict",
        ".crapkit/cov/hidden_timed.json": {"commit": "a" * 40, "lane": "hidden_timed", "seconds": 99.0},
    })
    stamps_without = json.dumps({
        ".crapkit/cov/unit.json": {"commit": "a" * 40, "lane": "unit", "seconds": 4.0},
    })

    def _make(name: str, config: str, stamps_json: str) -> Path:
        repo = _bare_git_repo(tmp_path, name)
        (repo / "src").mkdir()
        (repo / "src" / "app.py").write_text("def f(x):\n    return x or 0\n", encoding="utf-8")
        (repo / "crapkit.toml").write_text(config, encoding="utf-8")
        (repo / ".gitignore").write_text(".crapkit/\n", encoding="utf-8")
        _git_commit_all(repo, "init")
        (repo / ".crapkit").mkdir()
        (repo / ".crapkit" / "artifacts.json").write_text(stamps_json, encoding="utf-8")
        return repo

    with_hidden = _make("with_hidden", scope + unit + hidden + hidden_timed, stamps_with)
    without = _make("without", scope + unit, stamps_without)

    visible_only = run_cli(with_hidden, "doctor", "--tune", "--visible-only")
    plain_without = run_cli(without, "doctor", "--tune")
    plain_with = run_cli(with_hidden, "doctor", "--tune")

    assert visible_only.returncode == 0, visible_only.stderr
    assert visible_only.stdout == plain_without.stdout
    assert visible_only.stderr == plain_without.stderr == ""
    assert "hidden" not in visible_only.stdout + visible_only.stderr
    assert "4.0s" in visible_only.stdout and "103.0s" not in visible_only.stdout
    assert "hidden" in plain_with.stdout and "hidden" in plain_with.stderr
    assert "103.0s" in plain_with.stdout

