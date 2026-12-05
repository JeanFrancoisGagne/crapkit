"""`[crapkit.step_coverage]`: one coverage template per scope, off unless written.

The table sits next to `[crapkit.scoped_tests]` and is read the same way: scope
name to command template, launcher tokens expanded, sorted by scope. Nothing
turns it on: an absent table is an empty tuple, doctor raises no WARN for a
scope without a template, and configs written by 0.8.0 and 0.8.1 load with it
empty. The one doctor line it adds is the FAIL scoped_tests already has: a
`{files}` template on a scope whose paths hold no test file.
"""
import json
import tomllib

import pytest

from cli_inproc_repo import repo, template_repo  # noqa: F401

from crapkit import mcp_server
from crapkit.cli import admin, main
from crapkit.config import load_config_text
from crapkit.doctor import files_template_gaps, unknown_key_findings
from crapkit.errors import ConfigError
from crapkit.lane_command import expand_launchers

SCOPES = """
[[scope]]
name = "api"
paths = ["api"]
languages = ["python"]

[[scope]]
name = "web"
paths = ["web"]
languages = ["typescript"]
"""


def _with_table(body: str) -> str:
    return "[crapkit.step_coverage]\n" + body + SCOPES


# --- the table, as load_config_text reads it --------------------------------------

def test_no_table_leaves_step_coverage_empty():
    assert load_config_text(SCOPES).step_coverage == ()


def test_one_scope_reads_its_template():
    cfg = load_config_text(_with_table('api = "python -m pytest --cov {files}"\n'))

    assert cfg.step_coverage == (("api", "python -m pytest --cov {files}"),)


def test_two_scopes_come_out_sorted_by_scope_name():
    cfg = load_config_text(_with_table('web = "npx vitest run --coverage"\napi = "python -m pytest --cov"\n'))

    assert cfg.step_coverage == (("api", "python -m pytest --cov"), ("web", "npx vitest run --coverage"))


def test_the_launcher_token_is_expanded_as_scoped_tests_expands_it():
    template = "{python} -m pytest --cov"

    cfg = load_config_text("[crapkit.scoped_tests]\napi = \"" + template + "\"\n"
                           + _with_table('api = "' + template + '"\n'))

    assert cfg.step_coverage == (("api", expand_launchers(template)),)
    assert cfg.step_coverage == cfg.scoped_tests


def test_a_value_that_is_not_a_string_is_refused_naming_the_file_the_key_and_the_value():
    with pytest.raises(ConfigError) as caught:
        load_config_text(_with_table("api = 3\n"))

    message = str(caught.value)
    assert "crapkit.toml" in message and "step_coverage.api" in message, message
    assert "must be string, got 3" in message, message


def test_a_template_for_a_scope_the_config_does_not_declare_loads_as_written():
    """The same as scoped_tests today: routing sends no file to a scope nobody
    declared, so the entry is inert, not an error."""
    cfg = load_config_text(_with_table('ghost = "python -m pytest --cov"\n'))

    assert cfg.step_coverage == (("ghost", "python -m pytest --cov"),)
    assert "ghost" not in cfg.scope_paths


# --- doctor's FAIL for {files} on a scope holding no test file --------------------

_SCOPED_TESTS_FAIL_081 = (
    "scope 'pkg' template names {files} but no test file lives under pkg: "
    "`crapkit test-scoped` would hand the runner source paths to collect from and find "
    "no tests (runner exit 5, crapkit exit 1); drop {files} so the template runs the "
    "whole suite, or point it at the tests")


def test_the_scoped_tests_fail_is_byte_identical_to_0_8_1():
    (gap,) = files_template_gaps((("pkg", "python -m pytest {files} -q"),),
                                 {"pkg": ("pkg",)}, ["pkg/x.py", "tests/test_x.py"])

    assert gap == ("FAIL", _SCOPED_TESTS_FAIL_081)


def test_a_step_coverage_files_template_fails_naming_the_table_and_the_command():
    (gap,) = files_template_gaps((("pkg", "python -m pytest --cov {files}"),),
                                 {"pkg": ("pkg",)}, ["pkg/x.py", "tests/test_x.py"],
                                 "step_coverage", "crapkit step-coverage")

    assert gap.level == "FAIL"
    assert gap.text == _SCOPED_TESTS_FAIL_081.replace(
        "'pkg' template", "'pkg' [crapkit.step_coverage] template").replace(
        "`crapkit test-scoped`", "`crapkit step-coverage`")


def _cfg(table: str):
    return load_config_text("[crapkit.step_coverage]\n" + table + SCOPES)


def test_doctor_runs_the_check_over_both_tables():
    cfg = load_config_text("[crapkit.scoped_tests]\napi = \"python -m pytest {files}\"\n"
                           + _with_table('web = "npx vitest run --coverage {files}"\n'))

    gaps = admin._doctor_scoped_tests(cfg, ["api/a.py", "web/w.ts", "tests/test_a.py"])
    fails = [f.text for f in gaps if f.level == "FAIL"]

    assert len(fails) == 2, fails
    assert fails[0].startswith("scope 'api' template names {files}")
    assert fails[1].startswith("scope 'web' [crapkit.step_coverage] template names {files}")
    assert "`crapkit step-coverage`" in fails[1]


def test_a_step_coverage_template_on_a_scope_holding_its_tests_adds_nothing():
    cfg = _cfg('api = "python -m pytest --cov {files}"\n')

    assert admin._doctor_scoped_tests(cfg, ["api/a.py", "api/test_a.py"]) == []


# --- the key changes no WARN, and a missing template adds none --------------------

STEP_TABLE = '[crapkit.step_coverage]\nsrc = "python -c pass"\n\n'


def _doctor(root, capsys, *argv: str) -> tuple[int, str]:
    code = main(["doctor", *argv, "--repo", str(root)])
    return code, capsys.readouterr().out


def _write_step_table(root, table: str = STEP_TABLE) -> None:
    path = root / "crapkit.toml"
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("[[scope]]\n", table + "[[scope]]\n", 1), encoding="utf-8")


def _warn_lines(out: str) -> list[str]:
    return [line for line in out.splitlines() if line.startswith("WARN ")]


def test_doctor_prints_the_same_warns_with_and_without_the_key(repo, capsys):
    """The repo measures web with a lane and writes no step_coverage template
    for it: the mode is off unless written, so that stays silent, unlike a
    missing scoped_tests template."""
    code_without, without = _doctor(repo, capsys)
    _, json_without = _doctor(repo, capsys, "--json")
    _write_step_table(repo)
    code_with, with_key = _doctor(repo, capsys)
    _, json_with = _doctor(repo, capsys, "--json")

    assert _warn_lines(with_key) == _warn_lines(without)
    assert json.loads(json_with)["warnings"] == json.loads(json_without)["warnings"]
    assert json.loads(json_with)["problems"] == json.loads(json_without)["problems"]
    assert code_with == code_without
    assert "step_coverage" not in with_key + json_with


def test_doctor_fails_a_step_coverage_files_template_on_a_scope_with_no_test_file(repo, capsys):
    _write_step_table(repo, '[crapkit.step_coverage]\nsrc = "python -m pytest --cov {files}"\n\n')

    code, out = _doctor(repo, capsys)

    assert code == 1
    assert ("FAIL scope 'src' [crapkit.step_coverage] template names {files} but no test file "
            "lives under src: `crapkit step-coverage` would hand the runner") in out, out


def test_check_config_names_no_unknown_key_for_the_table(repo):
    result = mcp_server._call_tool(repo, "check_config", {})
    _write_step_table(repo)
    with_key = mcp_server._call_tool(repo, "check_config", {})

    assert with_key["isError"] is False, with_key["content"][0]["text"][-800:]
    report, before = with_key["structuredContent"], result["structuredContent"]
    assert not [p for p in report["problems"] if "unknown key" in p], report["problems"]
    assert report["problems"] == before["problems"]
    assert report["warnings"] == before["warnings"]


# --- configs 0.8.0 and 0.8.1 wrote load with the mode off -------------------------
#
# What each release's `crapkit init` wrote on tools/demo/fixture (a python package
# with tests under tests/), comments dropped and the exclude list cut short. 0.8.1
# spells the interpreter with the launcher token.

_INIT_080 = """[crapkit]
target = 6

[[scope]]
name = "calc"
paths = ["calc"]
languages = ["python"]

[exclude]
globs = [
  "**/node_modules/**",
  "**/dist/**",
  "**/test_*.py",
  "**/conftest.py",
]

[[lane]]
name = "py"
command = "python -m pytest --cov --cov-branch --cov-report=json:.crapkit/cov/py.json --junitxml=.crapkit/cov/junit-py.xml --continue-on-collection-errors"
artifact = ".crapkit/cov/py.json"
results_artifact = ".crapkit/cov/junit-py.xml"
parser = "coveragepy"
scopes = ["calc"]

[crapkit.scoped_tests]
calc = "python -m pytest tests -q -p no:cacheprovider"
"""

_INIT_081 = _INIT_080.replace('"python -m pytest', '"{python} -m pytest')


@pytest.mark.parametrize("text", [_INIT_080, _INIT_081], ids=["0.8.0", "0.8.1"])
def test_an_older_config_loads_with_step_coverage_off_and_no_unknown_key(text):
    cfg = load_config_text(text)

    assert cfg.step_coverage == ()
    assert cfg.scoped_tests == (("calc", expand_launchers(
        text.split('calc = "', 1)[1].split('"', 1)[0])),)
    assert unknown_key_findings(tomllib.loads(text)) == []


def test_the_table_is_a_known_key_to_doctor():
    assert unknown_key_findings(tomllib.loads(_with_table('api = "x"\n'))) == []


# --- the page that documents the key ----------------------------------------------

def _section() -> str:
    from pathlib import Path

    page = (Path(__file__).resolve().parents[2] / "docs" / "configuration.md").read_text(encoding="utf-8")
    return page.split("\n## Advanced: per-step coverage\n", 1)[1].split("\n## ", 1)[0]


def test_the_docs_say_off_unless_written_and_what_the_template_must_write():
    text = " ".join(_section().split())

    assert "off unless you write the table" in text
    assert "`init` never writes it" in text
    assert "must write the artifact of the first `[[lane]]` that claims the scope" in text
    assert "`{files}` is optional" in text


def test_the_worked_config_writes_its_lane_s_coverage_py_artifact():
    """The template must land where the first lane claiming the scope reads its
    artifact, in that lane's format, or step-coverage has nothing to parse."""
    body = _section().split("```toml\n", 1)[1].split("```", 1)[0]
    cfg = load_config_text(body)

    ((scope, template),) = cfg.step_coverage
    lane = next(lane for lane in cfg.lanes if scope in lane.scopes)
    assert lane.parser == "coveragepy"
    assert f"--cov-report=json:{lane.artifact}" in template
