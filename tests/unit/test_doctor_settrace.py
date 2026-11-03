"""doctor warns when a coverage.py lane's test replaces the trace function.

coverage.py's C tracer measures through `sys.settrace` on CPython before 3.14.
A test that installs its own trace function and never hands the old one back
leaves every later test in its worker unmeasured, and the C tracer says
nothing. doctor reads each tracked test .py file of a coveragepy lane once,
parses only a file whose text holds `settrace`, and WARNs on a file that calls
`sys.settrace`, `threading.settrace` or `threading.settrace_all_threads` and
never calls `gettrace`. doctor's exit code does not move.
"""
from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from cli_inproc_repo import commit_all, repo, template_repo  # noqa: F401

from crapkit import doctor
from crapkit.cli import main
from crapkit.config import Lane

ROOT = Path(__file__).resolve().parents[2]

SYS_CALL = "import sys\n\n\ndef test_a():\n    sys.settrace(lambda *a: None)\n"
THREADING_CALL = "import threading\n\n\ndef test_a():\n    threading.settrace(lambda *a: None)\n"
ALL_THREADS_CALL = ("import threading\n\n\ndef test_a():\n"
                    "    threading.settrace_all_threads(lambda *a: None)\n")
SAVED = ("import sys\n\n\ndef test_a():\n    old = sys.gettrace()\n    try:\n"
         "        sys.settrace(lambda *a: None)\n    finally:\n        sys.settrace(old)\n")
IN_A_STRING = 'PLUGIN = """\nimport sys\nsys.settrace(lambda *a: None)\n"""\n\n\ndef test_a():\n    pass\n'
CLEAN = "def test_b():\n    assert True\n"

WHY = ("which replaces coverage.py's tracer, and the file never calls gettrace() to save it; "
       "save {save} before the call and pass it back in a `finally` or a fixture's teardown, "
       "or {lost} (coverage.py on CPython 3.14 and later measures through sys.monitoring by "
       "default and is not affected)")
REST = "the rest of the worker's tests go unmeasured"
THREADS = "the threads the rest of the worker's tests start go unmeasured"


def _lane(name: str = "py", parser: str = "coveragepy", cwd: str = "") -> Lane:
    return Lane(name=name, command="python -m pytest --cov", artifact="cov.json",
                parser=parser, scopes=("pkg",), cwd=cwd)


def _warns(files: dict[str, str], lanes=None) -> list[str]:
    found = doctor.trace_replacements(lanes or [_lane()], sorted(files), files.__getitem__)
    assert all(finding.level == "WARN" for finding in found)
    return [finding.text for finding in found]


def _line(test: str, line: int, call: str, save: str, lost: str, lane: str = "py") -> str:
    return f"lane {lane!r}: {test}:{line} calls {call}(), " + WHY.format(save=save, lost=lost)


@pytest.mark.parametrize("source, call, save, lost", [
    (SYS_CALL, "sys.settrace", "sys.gettrace()", REST),
    (THREADING_CALL, "threading.settrace", "threading.gettrace()", THREADS),
    (ALL_THREADS_CALL, "threading.settrace_all_threads", "sys.gettrace()", REST),
], ids=["sys", "threading", "all-threads"])
def test_a_test_that_installs_a_trace_function_gets_one_warn(source, call, save, lost):
    files = {"tests/test_a.py": source, "tests/test_b.py": CLEAN}

    assert _warns(files) == [_line("tests/test_a.py", 5, call, save, lost)]


def test_the_warn_names_the_first_call_in_the_file():
    source = SYS_CALL + "\n\ndef test_c():\n    sys.settrace(None)\n"

    assert _warns({"tests/test_a.py": source}) == [
        _line("tests/test_a.py", 5, "sys.settrace", "sys.gettrace()", REST)]


@pytest.mark.parametrize("source", [
    SAVED, THREADING_CALL + "\n\nOLD = threading.gettrace()\n",
], ids=["sys-gettrace", "threading-gettrace"])
def test_a_file_that_also_calls_gettrace_is_taken_to_restore_it(source):
    assert _warns({"tests/test_a.py": source}) == []


def test_a_lane_that_reads_no_coverage_py_report_gets_none():
    assert _warns({"tests/test_a.py": SYS_CALL}, [_lane(parser="istanbul")]) == []


def test_a_call_outside_a_test_file_gets_none():
    assert _warns({"pkg/tracer.py": SYS_CALL, "tests/test_b.py": CLEAN}) == []


def test_a_call_written_inside_a_string_gets_none():
    assert _warns({"tests/test_a.py": IN_A_STRING}) == []


def test_a_test_file_that_does_not_parse_gets_none():
    assert _warns({"tests/test_a.py": SYS_CALL + "def broken(:\n"}) == []


def test_each_coverage_py_lane_names_its_own_test_files():
    files = {"api/tests/test_a.py": SYS_CALL, "web/tests/test_a.py": SYS_CALL}
    lanes = [_lane("api", cwd="api"), _lane("web", cwd="web")]

    assert _warns(files, lanes) == [
        _line("api/tests/test_a.py", 5, "sys.settrace", "sys.gettrace()", REST, lane="api"),
        _line("web/tests/test_a.py", 5, "sys.settrace", "sys.gettrace()", REST, lane="web")]


@pytest.mark.parametrize("cwd", ["api", "api/"])
def test_a_lane_cwd_with_a_trailing_slash_names_its_test_files(cwd):
    """config.py keeps a declared cwd's trailing slash: `./api/` reads as `api/`."""
    files = {"api/tests/test_a.py": SYS_CALL, "web/tests/test_a.py": SYS_CALL}

    assert _warns(files, [_lane("api", cwd=cwd)]) == [
        _line("api/tests/test_a.py", 5, "sys.settrace", "sys.gettrace()", REST, lane="api")]


def test_each_test_file_is_read_once_and_only_one_holding_settrace_is_parsed(monkeypatch):
    """Two lanes over one tree, a non-test file and a test file outside .py:
    each tracked test .py file is read once, nothing else is read, and only
    the file whose text holds `settrace` reaches the parser."""
    files = {"tests/test_a.py": SYS_CALL, "tests/test_b.py": CLEAN, "tests/data.json": "{}",
             "pkg/mod.py": SYS_CALL}
    reads, parsed = [], []
    real_parse = ast.parse

    def read(path: str) -> str:
        reads.append(path)
        return files[path]

    def parse(source, *args, **kwargs):
        parsed.append(source)
        return real_parse(source, *args, **kwargs)

    monkeypatch.setattr(ast, "parse", parse)
    found = doctor.trace_replacements([_lane("one"), _lane("two")], sorted(files), read)

    assert [finding.text.split(":", 1)[0] for finding in found] == ["lane 'one'", "lane 'two'"]
    assert sorted(reads) == ["tests/test_a.py", "tests/test_b.py"]
    assert parsed == [SYS_CALL]


def test_the_scan_names_no_crapkit_test_file():
    """crapkit's own tests write a tracer into a child session's plugin as a
    string, and name settrace in strings here; none of it is a call."""
    def text(path: str) -> str:
        return (ROOT / path).read_text(encoding="utf-8", errors="replace")

    tests = sorted(path.relative_to(ROOT).as_posix() for path in (ROOT / "tests").rglob("*.py"))
    holding = [path for path in tests if "settrace" in text(path)]

    found = doctor.trace_replacements([_lane()], tests, text)

    assert "tests/e2e/test_a_hung_in_process_call_fails_its_test.py" in holding
    assert [finding.text for finding in found] == []


# --- through `crapkit doctor --json` ----------------------------------------------

PY_LANE = """
[[scope]]
name = "pkg"
paths = ["pkg"]
languages = ["python"]

[[lane]]
name = "py"
command = "python -c pass"
artifact = "coverage/py.json"
parser = "coveragepy"
scopes = ["pkg"]
"""


def _doctor(root: Path, capsys) -> tuple[int, list[str]]:
    code = main(["doctor", "--json", "--repo", str(root)])
    payload = json.loads(capsys.readouterr().out)
    return code, [text for text in payload["warnings"] if "coverage.py's tracer" in text]


def _python_repo(root: Path, test: str) -> Path:
    (root / "pkg").mkdir()
    (root / "pkg" / "mod.py").write_text("def f(x):\n    return x\n", encoding="utf-8")
    (root / "tests").mkdir()
    (root / "tests" / "test_a.py").write_text(test, encoding="utf-8")
    with (root / "crapkit.toml").open("a", encoding="utf-8") as handle:
        handle.write(PY_LANE)
    commit_all(root, "a python lane")
    return root


def test_doctor_json_carries_the_warn_and_keeps_its_exit_code(repo, capsys):
    root = _python_repo(repo, CLEAN)
    clean_code, clean_warns = _doctor(root, capsys)
    (root / "tests" / "test_a.py").write_text(SYS_CALL, encoding="utf-8")
    commit_all(root, "a test that replaces the trace function")

    code, warns = _doctor(root, capsys)

    assert clean_warns == []
    assert code == clean_code
    assert warns == [_line("tests/test_a.py", 5, "sys.settrace", "sys.gettrace()", REST)]
