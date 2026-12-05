"""The peers-3 gap row: deleting tests fails verify as a crossing, under every harness.

The probe: `band(x)` at ccn 4 in pkg/core.py, four tests run every branch arm,
CRAP 4.0 and no mark. A commit deletes three tests and touches no line of
`band`. The lane's coverage.py report then holds one of six branch arms run, so
`band` scores 4^2 x (5/6)^3 + 4 = 13.2593. 0.8.0 printed `lane 'py' runs 3
fewer tests` and passed; the candidate exits 7 with one CROSSED line, and
`verify --json` lists one crossing item.

verify is CLI behavior the harness carries through its shell, so the cells
form the every-harness row `m5-comment-fixture-03` with nightly = "core": a
nightly run keeps the 3 core-image harnesses and the release candidate runs
all 17 (MAP.toml [every_harness]).

Fresh: the candidate installed as the README's 60-second start installs it.
Upgrade: crapkit N-1 measures the repo, the guide's pip row upgrades it to the
candidate, and the candidate measures it once before the tests are deleted.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from kit import profiles, state, wheels
from kit.cells import cell

ROW = "m5-comment-fixture-03"
HARNESSES = profiles.pins()["harness"]
PIP = "pip in the active environment"
USE_CASES = "verify, crossings"

CONFIG = """[crapkit]
target = 6

[[scope]]
name = "py"
paths = ["pkg"]
languages = ["python"]

[exclude]
globs = ["make_cov.py", "tests/**"]

[[lane]]
name = "py"
command = "python make_cov.py"
artifact = "cov.json"
results_artifact = "junit.xml"
parser = "coveragepy"
scopes = ["py"]
full_suite = false
inputs = ["pkg", "tests", "make_cov.py"]
"""
CORE = '''"""A small band function."""

def band(x):
    if x < 0:
        return "neg"
    if x == 0:
        return "zero"
    if x < 10:
        return "small"
    return "big"
'''
# The lane stands in for pytest with coverage.py's branch report: every test
# file line `def test_` is one test, the first runs one arm, all four run six.
MAKE_COV = (
    "import json\n"
    "tests = open('tests/test_core.py', encoding='utf-8').read().count('def test_')\n"
    "every = tests >= 4\n"
    "summary = {'covered_lines': 7 if every else 2, 'num_statements': 7,\n"
    "           'num_branches': 6, 'covered_branches': 6 if every else 1}\n"
    "ran = list(range(4, 11)) if every else [4, 5]\n"
    "band = {'start_line': 3, 'executed_lines': ran,\n"
    "        'missing_lines': [n for n in range(4, 11) if n not in ran], 'summary': summary}\n"
    "report = {'meta': {'branch_coverage': True},\n"
    "          'files': {'pkg/core.py': {'functions': {'band': band}}}}\n"
    "open('cov.json', 'w', encoding='utf-8').write(json.dumps(report))\n"
    "cases = ''.join(f'<testcase classname=\"tests.test_core\" name=\"t{n}\"/>' for n in range(tests))\n"
    "open('junit.xml', 'w', encoding='utf-8').write(f'<testsuite tests=\"{tests}\">{cases}</testsuite>')\n"
)
KEPT = 'def test_neg():\n    assert True\n'
DROPPED = "".join(f"\n\ndef test_{name}():\n    assert True\n" for name in ("zero", "small", "big"))
CROSSED = ("  CROSSED crap 4.0 -> 13.3 ccn 4 cov 17% pkg/core.py:3 band( x ) "
           "(untouched; lane 'py' runs 3 fewer tests)")


def _marks(decorator) -> list:
    """The marks a decorator puts on a test. A lambda would not do: pytest
    reads one as a mark argument, not as the test."""
    def test():
        pass
    return decorator(test).pytestmark


def _harness_cells(prefix: str, scenario: str) -> list:
    """One parameter per pinned harness, each marked by @cell as a cell of the
    row, in the image pins.toml runs that harness in."""
    return [pytest.param(key, id=key, marks=_marks(cell(
        f"{prefix}-{key}", channel="pip venv", harness=key, scenario=scenario, use_cases=USE_CASES,
        os="linux", image=spec["image"], cadence="nightly", row=ROW, packet=ROW)))
        for key, spec in sorted(HARNESSES.items())]


def _measured_repo(box) -> Path:
    """The probe, committed and measured by the crapkit first on PATH."""
    repo = box.root / "repo"
    (repo / "pkg").mkdir(parents=True)
    (repo / "tests").mkdir()
    state.write(repo, {"crapkit.toml": CONFIG, ".gitignore": ".crapkit/\ncov.json\njunit.xml\n",
                       "pkg/__init__.py": "", "pkg/core.py": CORE, "make_cov.py": MAKE_COV,
                       "tests/test_core.py": KEPT + DROPPED})
    if profiles.in_container():
        profiles.allow_container_lane(repo)
    box.run(["git", "init", "-q", "-b", "main"], cwd=repo, expect=0)
    profiles.commit(box, repo, "band with four tests")
    box.run(["crapkit", "coverage"], cwd=repo, expect=0)
    return repo


def _drop_three_tests(box, key: str, repo: Path) -> None:
    """The commit that deletes three tests, then the harness's shell."""
    (repo / "tests" / "test_core.py").write_text(KEPT, encoding="utf-8")
    profiles.commit(box, repo, "drop three tests")
    profiles.add_harnesses(box)
    command = HARNESSES[key].get("command")
    assert command is None or box.which(command), f"{key}: {command} is not on PATH: {box.env['PATH']}"


def assert_verify_fails_the_crossing(box, repo: Path) -> None:
    """verify from the shell: exit 7 and the CROSSED line; --json: one
    crossing item at exit 7, overridable."""
    plain = box.script("crapkit verify", shell="sh", cwd=repo, expect=7)
    as_json = box.script("crapkit verify --json", shell="sh", cwd=repo, expect=7)
    (item,) = [i for i in json.loads(as_json.stdout)["findings"] if i["kind"] == "crossing"]

    assert CROSSED in plain.stdout.splitlines(), box.transcript.text()
    assert {key: item[key] for key in ("baseline_crap", "crap", "tests_dropped", "exit_code",
                                       "overridable")} == {
        "baseline_crap": 4.0, "crap": 13.2593, "tests_dropped": 3, "exit_code": 7,
        "overridable": True}, as_json.stdout


@pytest.mark.parametrize("key", _harness_cells(
    "lin-crossing", "fresh: README pip start; a commit that deletes three of band's four tests fails "
                    "verify at exit 7 with one CROSSED line and one crossing item"))
def test_crossing_fresh(box, templates, key):
    profiles.session_crapkit(box, templates)
    repo = _measured_repo(box)
    _drop_three_tests(box, key, repo)
    assert_verify_fails_the_crossing(box, repo)


@pytest.mark.parametrize("key", _harness_cells(
    "lin-up-crossing", "upgrade from N-1 by the guide's pip row: one coverage, then a commit that deletes "
                       "three of band's four tests fails verify at exit 7 with one CROSSED line"))
def test_crossing_upgrade(box, candidate, record_property, key):
    n1 = wheels.n_minus_1()
    record_property("n_minus_1", n1)
    state.pip_venv(box, "3.12")
    state.pip_install(box, f"crapkit=={n1}")
    repo = _measured_repo(box)
    state.upgrade_to(box, repo, candidate, state.upgrade_line(PIP))
    box.run(["crapkit", "coverage"], cwd=repo, expect=0, note="not a guide step: one coverage after upgrading")
    _drop_three_tests(box, key, repo)
    assert_verify_fails_the_crossing(box, repo)
