"""A long placeholder list runs in batches that cmd.exe can hold.

cmd.exe drops a %VAR% whose expansion takes its line past 8,191 characters and
runs the command without it, exit 0. On Windows prepare_batches splits the list
so each rendered line stays under that bound once every variable in it expands,
the template's own included; everywhere else it keeps one render. The flake
retest and `crapkit test-scoped` run each batch.
"""
import json
import os
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from crapkit import lanes, procs
from crapkit.cli import main
from crapkit.config import Lane
from crapkit.errors import ToolError

WINDOWS = os.name == "nt"
CMD_LINE = 8191

# A variable a template names itself: its 1,000 characters are more than one
# id's share of a line, so a batch that leaves them out goes past the bound.
PAD = "p" * 1000

# Records each call's arguments, then writes a passing JUnit case for each id
# it was given. `-k A|B` names tests of one file; an id holding "hang" sleeps
# past the lane's deadline after its report is written, and "fail" exits 1.
# A `--pad=` argument only lengthens the line and is not recorded.
RECORD = """import json, sys, time
from xml.sax.saxutils import quoteattr
args = [arg for arg in sys.argv[1:] if not arg.startswith("--pad=")]
with open("calls.jsonl", "a", encoding="utf-8") as calls:
    calls.write(json.dumps(args) + "\\n")
ids = ["tests/test_k.py::" + name for name in args[1].split("|")] if args[:1] == ["-k"] else args
cases = "".join("<testcase classname=%s name=%s/>" % (quoteattr(i.split("::", 1)[0]),
                                                     quoteattr(i.split("::", 1)[-1])) for i in ids)
with open("junit.xml", "w", encoding="utf-8") as report:
    report.write('<testsuite tests="%d">%s</testsuite>' % (len(ids), cases))
if any("hang" in i for i in ids):
    time.sleep(60)
sys.exit(1 if any("fail" in i for i in ids) else 0)
"""


def _ids(count: int, marked: int | None = None) -> list[str]:
    """`count` sorted ids of 73 characters; the one at `marked` holds "hang"."""
    ids = [f"tests/unit/test_batch_{index:03d}.py::test_" for index in range(count)]
    ids = [f"{test}{'hang' if index == marked else 'case'}".ljust(73, "x") for index, test in enumerate(ids)]
    return sorted(ids)


def _recorder(root: Path, placeholders: str) -> str:
    (root / "record.py").write_text(RECORD, encoding="utf-8")
    return f'"{sys.executable}" record.py {placeholders}'


def _calls(root: Path) -> list[list[str]]:
    path = root / "calls.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def _lane(retest_command: str, timeout_seconds: int = 0, env: tuple = ()) -> Lane:
    return Lane(name="py", command="unused", artifact="cov.json", parser="istanbul", scopes=(),
                results_artifact="junit.xml", retest_command=retest_command,
                timeout_seconds=timeout_seconds, env=env)


def _expanded(command: str, variables: dict[str, str]) -> int:
    """The line's length once cmd.exe replaces each %NAME% or !NAME! that
    `variables` defines, matching names in any case. Only defined names match,
    so the scan goes on past an undefined one's first marker, as cmd.exe's does."""
    names = {key.upper(): value for key, value in variables.items()}
    defined = re.compile(r"([%!])(" + "|".join(map(re.escape, names)) + r")\1", re.IGNORECASE)
    return len(defined.sub(lambda match: names[match[2].upper()], command))


def _given(environment: dict[str, str]) -> list[str]:
    """The values a batch carries, read back from its caret-escaped variable."""
    return environment["CRAPKIT_LITERAL_0"][1::2].split(" ")


# --- the recording child, through cmd.exe -------------------------------------------

@pytest.mark.skipif(not WINDOWS, reason="cmd.exe's line limit exists only on Windows")
def test_400_ids_reach_a_recording_child_whole_across_batches_under_the_line_limit(tmp_path):
    ids = _ids(400)
    lane = _lane(_recorder(tmp_path, "{tests}"))

    passed = lanes.retest_lane(tmp_path, lane, set(ids))

    calls = _calls(tmp_path)
    assert [test for call in calls for test in call] == ids
    assert passed == set(ids)
    batches = procs.prepare_batches(lane.retest_command, "tests", ids, cwd=tmp_path, env=os.environ,
                                    render=lanes._retest_template)
    assert [batch.values for batch in batches] == calls
    assert len(batches) > 1
    assert max(_expanded(batch.command, batch.environment) for batch in batches) < CMD_LINE


@pytest.mark.skipif(not WINDOWS, reason="cmd.exe's line limit exists only on Windows")
def test_400_ids_reach_the_child_when_the_template_names_a_lane_variable(tmp_path):
    ids = _ids(400)
    lane = _lane(_recorder(tmp_path, "--pad=%crapkit_pad% {tests}"), env=(("CRAPKIT_PAD", PAD),))

    passed = lanes.retest_lane(tmp_path, lane, set(ids))

    assert [test for call in _calls(tmp_path) for test in call] == ids
    assert passed == set(ids)


def test_each_names_batch_carries_a_whole_alternation_and_together_they_cover_every_name(tmp_path):
    names = [f"test_{index:03d}_".ljust(44, "n") for index in range(120)]
    ids = {f"tests/test_k.py::{name}" for name in names}

    passed = lanes.retest_lane(tmp_path, _lane(_recorder(tmp_path, '-k "{names}"')), ids)

    calls = _calls(tmp_path)
    assert all(len(call) == 2 and call[0] == "-k" for call in calls), calls
    assert [name for call in calls for name in call[1].split("|")] == names
    assert passed == ids
    assert len(calls) > 1 if WINDOWS else len(calls) == 1


@pytest.mark.skipif(not WINDOWS, reason="only Windows runs a retest in batches")
def test_a_retest_batch_that_times_out_keeps_its_ids_failed_through_cmd(tmp_path):
    """The lane timeout is the product deadline under test: batch 2 sleeps past
    it, and the other two batches finish in well under a second."""
    ids = _ids(130, marked=70)
    lane = _lane(_recorder(tmp_path, "{tests}"), timeout_seconds=20)

    passed = lanes.retest_lane(tmp_path, lane, set(ids))

    calls = _calls(tmp_path)
    assert len(calls) == 3 and ids[70] in calls[1], [len(call) for call in calls]
    assert passed == set(calls[0]) | set(calls[2])


# --- the same batches with the runner faked, on every OS ----------------------------

def _three_batches(root: Path, monkeypatch) -> tuple[list[str], list, set[str]]:
    """130 ids in three Windows batches; the runner reports every id it got as
    passed, and the second batch's run times out after writing its report."""
    monkeypatch.setattr(procs, "os", SimpleNamespace(name="nt"))
    ids = _ids(130)
    batches = procs.prepare_batches("retest {tests}", "tests", ids, cwd=root, env={},
                                    render=lanes._retest_template)
    assert len(batches) == 3, [len(batch.values) for batch in batches]

    def run_bounded(command, deadline, *, stream, no_progress=None, owner=None, **kwargs):
        given = _given(kwargs["env"])
        cases = "".join(f'<testcase classname="{i.split("::")[0]}" name="{i.split("::")[1]}"/>' for i in given)
        (root / "junit.xml").write_text(f'<testsuite tests="{len(given)}">{cases}</testsuite>', encoding="utf-8")
        return None if given == batches[1].values else 0

    monkeypatch.setattr(lanes, "run_bounded", run_bounded)
    return ids, batches, lanes.retest_lane(root, _lane("retest {tests}"), set(ids))


def test_a_retest_batch_that_times_out_keeps_its_ids_failed_and_the_others_count(tmp_path, monkeypatch):
    ids, batches, passed = _three_batches(tmp_path, monkeypatch)

    assert passed == set(ids) - set(batches[1].values)
    assert passed >= set(batches[0].values) | set(batches[2].values)


def test_the_flake_log_names_each_batchs_id_count_and_no_literal_variable(tmp_path, monkeypatch):
    _, batches, _ = _three_batches(tmp_path, monkeypatch)

    log = (tmp_path / ".crapkit" / "lane-py.log").read_text(encoding="utf-8")
    for number, batch in enumerate(batches, 1):
        assert f"--- flake retest, batch {number} of 3: {len(batch.values)} ids ---" in log, log
    assert "%CRAPKIT_LITERAL_" not in log, log


def test_a_retest_batch_counts_the_lane_variable_its_template_names(tmp_path, monkeypatch):
    """The lane's env spells the name in one case and the template in another,
    as cmd.exe allows: each batch's line still stays under the bound."""
    monkeypatch.setattr(procs, "os", SimpleNamespace(name="nt"))
    runs = []
    monkeypatch.setattr(lanes, "run_bounded",
                        lambda command, deadline, **kwargs: runs.append((command, kwargs["env"])))
    ids = _ids(400)

    lanes.retest_lane(tmp_path, _lane("retest --pad=%crapkit_pad% {tests}", env=(("Crapkit_Pad", PAD),)), set(ids))

    assert [test for _, env in runs for test in _given(env)] == ids
    assert max(_expanded(command, env) for command, env in runs) < CMD_LINE


# --- crapkit test-scoped ------------------------------------------------------------

@pytest.mark.parametrize("pad", ["", "--pad=%crapkit_pad% "])
@pytest.mark.parametrize("failing", [False, True])
def test_test_scoped_hands_300_files_to_the_runner_and_stops_at_a_failing_batch(tmp_path, monkeypatch, failing,
                                                                                pad):
    monkeypatch.setenv("CRAPKIT_PAD", PAD)
    files = sorted(f"src/a_{'fail' if failing and index == 0 else 'pass'}_module_with_a_long_name_{index:03d}.py"
                   for index in range(300))
    (tmp_path / "src").mkdir()
    for name in files:
        (tmp_path / name).write_text("def f():\n    return 1\n", encoding="utf-8")
    template = _recorder(tmp_path, pad + "{files}")
    (tmp_path / "crapkit.toml").write_text(
        f"[crapkit]\ntarget=6\n[crapkit.scoped_tests]\nsrc = {template!r}\n"
        '[[scope]]\nname="src"\npaths=["src"]\nlanguages=["python"]\n', encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    code = main(["test-scoped", *files, "--repo", str(tmp_path)])

    calls = _calls(tmp_path)
    assert code == (1 if failing else 0)
    assert calls[0][0] == files[0] and (len(calls) == 1 if failing else sum(calls, []) == files), calls
    batches = [batch.values for batch in procs.prepare_batches(template, "files", files, cwd=tmp_path,
                                                                env=os.environ)]
    assert calls == (batches[:1] if failing else batches)
    assert len(batches) > 1 if WINDOWS else len(batches) == 1


def test_test_scoped_counts_the_environment_variable_its_template_names(tmp_path, monkeypatch):
    monkeypatch.setattr(procs, "os", SimpleNamespace(name="nt"))
    monkeypatch.setenv("CRAPKIT_PAD", PAD)
    runs = []

    def run_owned(command, *, cwd, env, owner):
        runs.append((command, env))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(procs, "run_owned", run_owned)
    files = [f"src/module_with_a_long_name_{index:03d}.py" for index in range(300)]
    (tmp_path / "crapkit.toml").write_text(
        '[crapkit]\ntarget=6\n[crapkit.scoped_tests]\nsrc = "runner --pad=%Crapkit_Pad% {files}"\n'
        '[[scope]]\nname="src"\npaths=["src"]\nlanguages=["python"]\n', encoding="utf-8")

    assert main(["test-scoped", *files, "--repo", str(tmp_path)]) == 0

    assert [name for _, env in runs for name in _given(env)] == files
    assert max(_expanded(command, env) for command, env in runs) < CMD_LINE


# --- the bound and the render off Windows --------------------------------------------

@pytest.mark.parametrize("template, values, variables", [
    pytest.param("%cd%\\runner {tests}", _ids(400), {}, id="the directory as %CD%"),
    pytest.param("runner {tests}", [f"line one\nline {index:03d}".ljust(73, "x") for index in range(400)], {},
                 id="delayed expansion"),
    pytest.param("%CD%\\runner {tests}", _ids(400), {"cd": "e" * 3000}, id="an environment CD over the directory"),
    pytest.param("runner --x=%no_such_name%crapkit_pad% {tests}", _ids(400), {"CRAPKIT_PAD": PAD},
                 id="an undefined name, then a defined one sharing its closing percent"),
])
def test_each_windows_batch_counts_every_variable_cmd_expands(monkeypatch, template, values, variables):
    monkeypatch.setattr(procs, "os", SimpleNamespace(name="nt"))
    cwd = Path("C:/" + "d" * 2000)

    batches = procs.prepare_batches(template, "tests", values, cwd=cwd, env=variables)

    assert [value for batch in batches for value in batch.values] == values
    assert max(_expanded(batch.command, {"CD": str(cwd), **variables, **batch.environment})
               for batch in batches) < CMD_LINE


def test_one_value_too_long_for_cmd_even_alone_is_refused_with_its_placeholder_and_length(monkeypatch):
    monkeypatch.setattr(procs, "os", SimpleNamespace(name="nt"))

    with pytest.raises(ToolError) as refused:
        procs.prepare_batches("runner {tests}", "tests", ["short", "x" * 9000], cwd=Path("C:/repo"), env={})

    assert "{tests}" in str(refused.value) and "9,000 characters" in str(refused.value), refused.value


def test_off_windows_the_render_stays_one_run_byte_for_byte(monkeypatch):
    monkeypatch.setattr(procs, "os", SimpleNamespace(name="posix"))
    ids = _ids(400)

    assert procs.prepare_batches("runner {files}", "files", ["a b", "it's"], cwd=Path("/repo"), env={}) == [
        (["a b", "it's"], "runner 'a b' 'it'\"'\"'s'", {})]
    assert procs.prepare_batches("runner {tests}", "tests", ids, cwd=Path("/repo"), env={"PAD": PAD},
                                 render=lanes._retest_template) == [(ids, "runner " + " ".join(ids), {})]
