"""step-coverage at its interface: `step_coverage.measure`, `step_coverage.render`
and `crapkit step-coverage`.

Each repo here measures with coverage.py itself: the template runs a driver
script under `coverage run --branch` and writes `coverage json`, the report the
lane's coverage.py format reads. The driver plays the suite: what it calls is
what a test calls.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from crapkit import step_coverage
from crapkit.cli import main
from crapkit.config import Config, load_config_text
from crapkit.errors import ConfigError, ToolError, UnreadableNameError
from name_bytes import ANY_BYTE_NAMES

PY = Path(sys.executable).as_posix()
COVERAGE = f'"{PY}" -m coverage'
ARTIFACT = ".crapkit/cov/py.json"
MEASURE = f"{COVERAGE} run --branch --source=pkg drive.py && {COVERAGE} json -q -o {ARTIFACT}"
UNSOURCED = f"{COVERAGE} run --branch drive.py && {COVERAGE} json -q -o {ARTIFACT}"

CALC = "def double(x):\n    return x * 2\n"
DRIVE = "import pkg.calc\n\npkg.calc.double(2)\n"
# Lines 3-14 once appended to CALC: the def on line 5, its body on 6-14. ccn 5.
GRADE = ("\n\ndef grade(score, curve):\n"
         "    if curve > 10:\n        curve = 10\n"
         "    if score + curve >= 90:\n        return 'A'\n"
         "    if score + curve >= 80:\n        return 'B'\n"
         "    if score < 0:\n        return '?'\n"
         "    return 'C'\n")
AMBIGUOUS = "const f = [(x: number) => x < 2, (y: number) => y];\n"
# The suite's own coverage arms every Python child; a lane opts its children out.
QUIET = 'env = { COVERAGE_PROCESS_CONFIG = "", COV_CORE_DATAFILE = "" }\n'


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=root,
                          check=True, capture_output=True, text=True).stdout


def config(template: str = MEASURE, *, lanes: str = "", extra: str = "") -> str:
    lane = lanes or ('[[lane]]\nname = "py"\n'
                     f"command = '{MEASURE}'\nartifact = \"{ARTIFACT}\"\nparser = \"coveragepy\"\n"
                     f'scopes = ["pkg"]\n{QUIET}')
    return ('[crapkit]\ntarget = 6\n\n'
            '[[scope]]\nname = "pkg"\npaths = ["pkg"]\nlanguages = ["python", "typescript"]\n\n'
            '[[scope]]\nname = "other"\npaths = ["other"]\nlanguages = ["python"]\n\n'
            f"{lane}\n{extra}[crapkit.step_coverage]\npkg = '{template}'\n")


def built(root: Path, text: str | None = None, *, top: Path | None = None) -> Path:
    """A committed repo: pkg/calc.py, the driver, other/x.py and crapkit.toml,
    at `root`, in the git repository at `top` (default: the root itself)."""
    tree = {"crapkit.toml": text or config(), "pkg/__init__.py": "", "pkg/calc.py": CALC,
            "drive.py": DRIVE, "other/x.py": "def x():\n    return 1\n"}
    for name, body in tree.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(body.encode("utf-8"))
    top = top or root
    git(top, "init", "-q", "-b", "main")
    git(top, "add", "-A")
    git(top, "commit", "-qm", "base")
    return root


@pytest.fixture
def repo(tmp_path, on_a_host) -> Path:
    return built(tmp_path / "repo")


def cfg_of(root: Path):
    return load_config_text((root / "crapkit.toml").read_text(encoding="utf-8"), root=root)


def append(root: Path, name: str, text: str) -> None:
    with open(root / name, "ab") as handle:
        handle.write(text.encode("utf-8"))


def answer_of(root: Path, files=()) -> step_coverage.StepAnswer:
    return step_coverage.measure(root, cfg_of(root), tuple(files))


# --- the rows ------------------------------------------------------------------

def test_an_untested_function_prints_its_ccn_cov_crap_unrun_lines_and_remedy(repo):
    append(repo, "pkg/calc.py", GRADE)

    answer = answer_of(repo)

    (row,) = answer.rows
    assert (row.path, row.function.split("(")[0].strip(), row.line) == ("pkg/calc.py", "grade", 5)
    assert (row.ccn, row.cov, row.crap, row.remedy) == (5, 0.0, 30.0, "add-tests")
    assert (row.loaded, row.uncovered_changed_lines) == (True, tuple(range(6, 15)))
    assert answer.scopes[0][:3] == ("pkg", "py", 0)
    text = step_coverage.render(answer)
    assert ("pkg/calc.py:5  grade( score , curve )  ccn 5  cov 0%  crap 30.0  add-tests; "
            "changed lines no test ran: 6,7,8,9,10,11,12,13,14") in text, text


def test_a_repo_that_ignores_its_crapkit_state_measures_the_step(repo):
    """init writes `.crapkit/` into .gitignore, so this is every adopted repo."""
    (repo / ".gitignore").write_bytes(b".crapkit/\n")
    git(repo, "add", ".gitignore")
    git(repo, "commit", "-qm", "ignore the state")
    (repo / ".crapkit").mkdir()
    append(repo, "pkg/calc.py", GRADE)

    (row,) = answer_of(repo).rows

    assert (row.path, row.crap) == ("pkg/calc.py", 30.0)


def test_a_call_moves_the_row_to_the_coverage_reported_and_the_lines_shrink(repo):
    append(repo, "pkg/calc.py", GRADE)
    append(repo, "drive.py", "pkg.calc.grade(95, 0)\n")

    (row,) = answer_of(repo).rows

    assert row.cov == 0.25 and row.crap < 30.0
    assert row.uncovered_changed_lines == (7, 10, 11, 12, 13, 14)


@pytest.mark.parametrize("template", [MEASURE, UNSOURCED], ids=["source", "no-source"])
def test_a_new_module_no_test_imports_says_so(tmp_path, on_a_host, template):
    """With `source`, coverage.py lists the module with every line missing; with
    none, it leaves the module out. Both read as no test loading it."""
    root = built(tmp_path / "repo", config(template))
    (root / "pkg/fresh.py").write_text("def helper(x):\n    if x:\n        return 1\n    return 2\n",
                                       encoding="utf-8")

    (row,) = answer_of(root).rows

    assert (row.path, row.loaded, row.crap) == ("pkg/fresh.py", False, 6.0)
    assert "no test loads this file" in step_coverage.render(answer_of(root))


def test_a_change_that_touches_no_function_answers_no_rows(repo):
    append(repo, "pkg/calc.py", "LIMIT = 3\n")

    answer = answer_of(repo)

    assert (answer.changed, answer.rows) == (1, ())
    assert "0 function(s) touched" in step_coverage.render(answer)


def test_an_empty_step_says_nothing_changed(repo):
    answer = answer_of(repo)

    assert (answer.changed, answer.rows, answer.scopes) == (0, (), ())
    assert step_coverage.render(answer) == "step-coverage: nothing changed since HEAD"


def test_a_file_lizard_cannot_read_is_listed_unread_with_its_reason(repo):
    append(repo, "pkg/calc.py", GRADE)
    (repo / "pkg/broken.ts").write_text(AMBIGUOUS, encoding="utf-8")

    answer = answer_of(repo)

    assert [item.path for item in answer.unread] == ["pkg/broken.ts"]
    assert answer.unread[0].reason
    assert "  unread pkg/broken.ts: " in step_coverage.render(answer)


def test_changed_files_in_untemplated_scopes_are_counted_in_one_line(repo):
    """tool.py sits at the root, where no scope owns it: it is no scope's file,
    so the line counts only the files of scopes that have no template."""
    append(repo, "pkg/calc.py", GRADE)
    append(repo, "other/x.py", "Y = 2\n")
    (repo / "other/y.py").write_text("Z = 1\n", encoding="utf-8")
    (repo / "tool.py").write_text("W = 3\n", encoding="utf-8")

    answer = answer_of(repo)

    assert (answer.changed, answer.untemplated) == (4, (("other", 2),))
    assert ("  not measured: 2 changed file(s) in scopes with no [crapkit.step_coverage] "
            "template: other (2)") in step_coverage.render(answer).splitlines()


def test_a_changed_file_no_scope_owns_is_not_counted_as_untemplated(repo):
    append(repo, "pkg/calc.py", GRADE)
    (repo / "tool.py").write_text("W = 3\n", encoding="utf-8")

    answer = answer_of(repo)

    assert (answer.changed, answer.untemplated) == (2, ())
    assert "not measured" not in step_coverage.render(answer)


def test_a_step_that_deletes_a_scope_file_answers_the_rest_and_says_nothing_of_it(repo, capsys):
    """The lent tree holds no deleted file: it has no function to score and no
    reason to be listed unread."""
    (repo / "pkg/old.py").write_text("def old(x):\n    return x\n", encoding="utf-8")
    git(repo, "add", "pkg/old.py")
    git(repo, "commit", "-qm", "old")
    (repo / "pkg/old.py").unlink()
    append(repo, "pkg/calc.py", GRADE)

    answer = answer_of(repo)
    code = main(["step-coverage", "--repo", str(repo)])

    assert (answer.changed, [row.path for row in answer.rows], answer.unread) == (2, ["pkg/calc.py"], ())
    assert code == 0 and "pkg/old.py" not in capsys.readouterr().out


# Exit 4 on a path the tree does not hold, as pytest refuses one.
HELD = "import pathlib, sys\nsys.exit(0 if all(map(pathlib.Path.is_file, map(pathlib.Path, sys.argv[1:]))) else 4)\n"


def files_repo(root: Path) -> Path:
    """A repo whose template takes {files} and fails on one the tree lacks,
    with pkg/old.py committed for the step to delete or rename."""
    built(root, config(f'"{PY}" held.py {{files}} && {MEASURE}'))
    (root / "held.py").write_text(HELD, encoding="utf-8")
    (root / "pkg/old.py").write_text("def old(x):\n    return x\n", encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "old")
    return root


@pytest.mark.parametrize(("moved_to", "paths"), [(None, ["pkg/calc.py"]),
                                                 ("pkg/new.py", ["pkg/calc.py", "pkg/new.py"])],
                         ids=["delete", "rename"])
def test_files_holds_only_the_paths_the_lent_tree_holds(tmp_path, on_a_host, moved_to, paths):
    root = files_repo(tmp_path / "repo")
    if moved_to:
        (root / "pkg/old.py").rename(root / moved_to)
    else:
        (root / "pkg/old.py").unlink()
    append(root, "pkg/calc.py", GRADE)

    answer = answer_of(root)

    assert answer.scopes[0].runner_exit == 0, answer.scopes[0].tail
    assert ([row.path for row in answer.rows], answer.unread) == (paths, ())


def test_a_step_that_only_deletes_runs_no_template_and_exits_0(tmp_path, on_a_host, capsys):
    root = files_repo(tmp_path / "repo")
    (root / "pkg/old.py").unlink()

    answer = answer_of(root)
    code = main(["step-coverage", "--repo", str(root)])

    assert (answer.changed, answer.rows, answer.scopes) == (1, (), ())
    assert code == 0 and "pkg/old.py" not in capsys.readouterr().out


def test_a_named_file_narrows_the_step_to_itself(repo):
    append(repo, "pkg/calc.py", GRADE)
    (repo / "pkg/more.py").write_text("def more(x):\n    return x\n", encoding="utf-8")

    answer = answer_of(repo, ["pkg/calc.py"])

    assert answer.changed == 1
    assert [row.path for row in answer.rows] == ["pkg/calc.py"]


def test_a_named_test_file_outside_every_scope_runs_the_template_and_gets_no_row(repo):
    """tests/ sits outside every scope, so the one template runs the named test
    file; the scan's rule gives it no scope, so none of its functions is a row."""
    append(repo, "pkg/calc.py", GRADE)
    (repo / "tests").mkdir()
    (repo / "tests/test_calc.py").write_text(
        "import pkg.calc\n\n\ndef test_grade_top():\n    assert pkg.calc.grade(95, 0) == 'A'\n",
        encoding="utf-8")

    answer = answer_of(repo, ["pkg/calc.py", "tests/test_calc.py"])

    assert (answer.changed, [run.scope for run in answer.scopes]) == (2, ["pkg"])
    assert [row.path for row in answer.rows] == ["pkg/calc.py"]
    assert "tests/test_calc.py" not in step_coverage.render(answer)


def test_the_first_lane_claiming_the_scope_supplies_the_spec_and_the_answer_names_it(tmp_path, on_a_host):
    lanes = "".join(f'[[lane]]\nname = "{name}"\ncommand = \'{MEASURE}\'\n'
                    f'artifact = ".crapkit/cov/{name}.json"\nparser = "coveragepy"\nscopes = ["pkg"]\n{QUIET}\n'
                    for name in ("first", "second"))
    template = MEASURE.replace(ARTIFACT, ".crapkit/cov/first.json")
    root = built(tmp_path / "repo", config(template, lanes=lanes))
    append(root, "pkg/calc.py", GRADE)

    answer = answer_of(root)

    assert [run.lane for run in answer.scopes] == ["first"]
    assert answer.rows[0].crap == 30.0
    assert "lane 'first'" in step_coverage.render(answer)


@pytest.mark.skipif(not hasattr(Config, "visible_lanes"),
                    reason="the held_out role arrives with lanes-visible-04; until it merges the "
                           "step reads cfg.lanes")
def test_a_held_out_lane_never_supplies_the_spec_and_is_never_named(tmp_path, on_a_host):
    lanes = (f'[[lane]]\nname = "hidden"\nrole = "held_out"\ncommand = \'{MEASURE}\'\n'
             f'artifact = ".crapkit/cov/hidden.json"\nparser = "coveragepy"\nscopes = ["pkg"]\n{QUIET}\n'
             f'[[lane]]\nname = "unit"\ncommand = \'{MEASURE}\'\n'
             f'artifact = ".crapkit/cov/unit.json"\nparser = "coveragepy"\nscopes = ["pkg"]\n{QUIET}\n')
    root = built(tmp_path / "repo", config(MEASURE.replace(ARTIFACT, ".crapkit/cov/unit.json"),
                                           lanes=lanes))
    append(root, "pkg/calc.py", GRADE)

    answer = answer_of(root)

    assert [run.lane for run in answer.scopes] == ["unit"]
    assert "hidden" not in step_coverage.render(answer)


@pytest.mark.skipif(not hasattr(Config, "visible_lanes"),
                    reason="the held_out role arrives with lanes-visible-04")
def test_a_scope_only_a_held_out_lane_claims_refuses_without_naming_it(tmp_path, on_a_host):
    lanes = (f'[[lane]]\nname = "hidden"\nrole = "held_out"\ncommand = \'{MEASURE}\'\n'
             f'artifact = "{ARTIFACT}"\nparser = "coveragepy"\nscopes = ["pkg"]\n{QUIET}\n')
    root = built(tmp_path / "repo", config(lanes=lanes))
    append(root, "pkg/calc.py", GRADE)

    with pytest.raises(ConfigError, match="no lane claims it") as refused:
        answer_of(root)
    assert "hidden" not in str(refused.value)


def test_a_config_root_below_the_git_top_runs_at_its_place_in_the_lent_tree(tmp_path, on_a_host):
    top = tmp_path / "mono"
    root = built(top / "member", top=top)
    append(root, "pkg/calc.py", GRADE)

    (row,) = answer_of(root).rows

    assert (row.path, row.crap) == ("pkg/calc.py", 30.0)


# Exit 0 only in the child the lane's launch spec starts: its [lane.env] pair,
# UTF-8 stdio whatever the caller set, its cwd, and {files} spelled from there.
CHECK = ("import os, pathlib, sys\n"
         "env = os.environ\n"
         "ok = (env.get('STEP_MARK') == 'from-the-lane' and env.get('PYTHONIOENCODING') == 'utf-8'\n"
         "      and pathlib.Path.cwd().name == 'pkg' and sys.argv[1:] == ['calc.py'])\n"
         "sys.exit(0 if ok else 9)\n")


def test_the_template_starts_as_the_lane_starts_its_command(tmp_path, on_a_host, monkeypatch):
    lanes = ('[[lane]]\nname = "py"\ncwd = "pkg"\n'
             f"command = '{MEASURE}'\nartifact = \"{ARTIFACT}\"\nparser = \"coveragepy\"\n"
             'scopes = ["pkg"]\nenv = { STEP_MARK = "from-the-lane", COVERAGE_PROCESS_CONFIG = "", '
             'COV_CORE_DATAFILE = "" }\n')
    root = built(tmp_path / "repo", config(f'"{PY}" ../check.py {{files}} && cd .. && {MEASURE}',
                                           lanes=lanes))
    (root / "check.py").write_text(CHECK, encoding="utf-8")
    git(root, "add", "check.py")
    git(root, "commit", "-qm", "check")
    monkeypatch.setenv("PYTHONIOENCODING", "cp1252")
    append(root, "pkg/calc.py", GRADE)

    answer = answer_of(root)

    assert answer.scopes[0].runner_exit == 0, answer.scopes[0].tail
    assert [row.crap for row in answer.rows] == [30.0]


# --- the refusals, exit 3 ----------------------------------------------------------

def test_an_unborn_head_refuses(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "crapkit.toml").write_text(config(), encoding="utf-8")
    git(root, "init", "-q")

    with pytest.raises(ConfigError, match="has no commit yet"):
        answer_of(root)


def test_a_named_file_whose_scope_has_no_template_refuses_naming_the_table(repo):
    with pytest.raises(ConfigError, match=r"no \[crapkit\.step_coverage\] template for scope 'other'"):
        answer_of(repo, ["other/x.py"])


def test_a_step_no_templated_scope_owns_refuses_naming_the_table(repo):
    append(repo, "other/x.py", "Y = 2\n")

    with pytest.raises(ConfigError, match=r"none of the 1 changed file\(s\) is in a scope with a "
                                          r"\[crapkit\.step_coverage\] template"):
        answer_of(repo)


def test_a_templated_scope_no_lane_claims_refuses_naming_the_scope(tmp_path, on_a_host):
    root = built(tmp_path / "repo", config(extra="").replace("pkg = '", "other = 'x'\npkg = '"))
    append(root, "other/x.py", "Y = 2\n")

    with pytest.raises(ConfigError) as refused:
        answer_of(root)
    assert str(refused.value) == (
        "scope 'other' has a [crapkit.step_coverage] template and no lane claims it; a [[lane]] "
        "claiming 'other' supplies the artifact path and format the template writes, so add the "
        "scope to one")


def test_a_pytest_template_in_a_container_takes_the_lane_runner_s_sentence(tmp_path, monkeypatch):
    root = built(tmp_path / "repo", config(f'"{PY}" -m pytest --cov'))
    append(root, "pkg/calc.py", GRADE)
    monkeypatch.setenv("CRAPKIT_INSIDE_CONTAINER", "1")

    with pytest.raises(ConfigError) as refused:
        answer_of(root)
    assert str(refused.value) == (
        "lane 'py' runs the python suite, which is host-only (container runs OOM); set "
        "container_ok = true only if this environment truly differs")


@ANY_BYTE_NAMES
def test_a_claimed_name_that_is_not_utf8_refuses_with_the_rename_sentence(repo):
    (repo / os.fsdecode(b"pkg/caf\xe9.py")).write_bytes(b"X = 1\n")

    with pytest.raises(UnreadableNameError, match=r"rename it \(git mv\) to a UTF-8 name"):
        answer_of(repo)


@ANY_BYTE_NAMES
def test_an_unclaimed_name_that_is_not_utf8_is_left_out_with_one_warning(repo, capsys):
    append(repo, "pkg/calc.py", GRADE)
    (repo / os.fsdecode(b"caf\xe9.txt")).write_bytes(b"x\n")

    answer = answer_of(repo)
    code = main(["step-coverage", "--repo", str(repo)])

    assert answer.left_out == (os.fsdecode(b"caf\xe9.txt"),)
    assert answer.rows[0].crap == 30.0
    out, err = capsys.readouterr()
    assert code == 0 and "pkg/calc.py:5  grade( score , curve )" in out
    (warned,) = err.splitlines()
    assert warned.startswith("crapkit: left out ") and "its name is not UTF-8 and no scope takes it" in warned


# --- the runner's exits -------------------------------------------------------------

def test_a_template_that_exits_0_and_writes_no_artifact_names_the_path(tmp_path, on_a_host):
    root = built(tmp_path / "repo", config(f'"{PY}" -c pass'))
    append(root, "pkg/calc.py", GRADE)

    with pytest.raises(ToolError, match=r"exited 0 and wrote no artifact at \.crapkit/cov/py\.json"):
        answer_of(root)


def test_a_failed_runner_keeps_its_rows_when_it_wrote_its_artifact(tmp_path, on_a_host, capsys):
    root = built(tmp_path / "repo", config(f'{MEASURE} && "{PY}" -c "raise SystemExit(3)"'))
    append(root, "pkg/calc.py", GRADE)

    code = main(["step-coverage", "--repo", str(root)])

    out, err = capsys.readouterr()
    assert code == 1
    assert "crapkit: step coverage for scope 'pkg' failed (runner exit 3)" in err.splitlines()
    assert "pkg/calc.py:5  grade( score , curve )" in out


def test_a_failed_runner_with_no_artifact_answers_no_rows(tmp_path, on_a_host):
    root = built(tmp_path / "repo", config(f'"{PY}" -c "raise SystemExit(2)"'))
    append(root, "pkg/calc.py", GRADE)

    answer = answer_of(root)

    assert (answer.scopes[0].runner_exit, answer.rows) == (2, ())


@pytest.mark.parametrize("prefix", ["", "pkg"])
def test_an_artifact_of_the_live_checkout_is_refused(tmp_path, on_a_host, prefix):
    """The suite imported the live tree, as an editable install of it does.
    A lane with path_prefix, whose report spells absolute keys into the live
    checkout, reaches the same refusal."""
    live = (tmp_path / "repo").resolve()
    template = (f"{COVERAGE} run --branch --source={live.as_posix()}/pkg {live.as_posix()}/drive.py "
                f"&& {COVERAGE} json -q -o {ARTIFACT}")
    lanes = ('[[lane]]\nname = "py"\n'
             f"command = '{MEASURE}'\nartifact = \"{ARTIFACT}\"\nparser = \"coveragepy\"\n"
             f'scopes = ["pkg"]\npath_prefix = "{prefix}"\n{QUIET}')
    root = built(live, config(template, lanes=lanes if prefix else ""))
    append(root, "pkg/calc.py", GRADE)

    with pytest.raises(ToolError, match="the tests loaded the live checkout, not the step's snapshot"):
        answer_of(root)


# --- the command ---------------------------------------------------------------------

def test_a_file_named_from_below_the_root_with_dot_slash_measures_the_same_file(repo, monkeypatch, capsys):
    append(repo, "pkg/calc.py", GRADE)
    main(["step-coverage", "--repo", str(repo), "pkg/calc.py"])
    named = [line for line in capsys.readouterr().out.splitlines() if line.startswith("  pkg/")]
    monkeypatch.chdir(repo / "pkg")

    code = main(["step-coverage", "./calc.py"])

    assert code == 0
    assert [line for line in capsys.readouterr().out.splitlines() if line.startswith("  pkg/")] == named


def test_an_abbreviated_subcommand_is_no_subcommand(capsys):
    with pytest.raises(SystemExit) as stopped:
        main(["step-cov"])

    assert stopped.value.code == 2
    assert "invalid choice: 'step-cov'" in capsys.readouterr().err


# --- the text ------------------------------------------------------------------------

def test_render_prints_one_line_per_row_with_each_field():
    answer = step_coverage.StepAnswer(
        changed=2,
        rows=(step_coverage.StepRow("a.py", "f( x )", 3, 4, 20.0, 0.25, (4, 6), True, "add-tests"),
              step_coverage.StepRow("b.py", "g( )", 1, 1, 2.0, 0.0, (), False, "ok"),
              step_coverage.StepRow("c.py", "h( )", 9, 2, 2.0, 1.0, (), True, "ok")),
        scopes=(step_coverage.ScopeRun("s", "py", 0, 1.25),))

    assert step_coverage.render(answer).splitlines() == [
        "step-coverage: 2 changed file(s), 3 function(s) touched (advisory, writes no run)",
        "  scope 's': lane 'py', runner exit 0, 1.2s",
        "  a.py:3  f( x )  ccn 4  cov 25%  crap 20.0  add-tests; changed lines no test ran: 4,6",
        "  b.py:1  g( )  ccn 1  cov 0%  crap 2.0  ok; no test loads this file",
        "  c.py:9  h( )  ccn 2  cov 100%  crap 2.0  ok; every changed line ran",
    ]


def test_render_prints_ascii_only():
    answer = step_coverage.StepAnswer(changed=1, untemplated=(("web", 1),))

    assert step_coverage.render(answer).isascii()
