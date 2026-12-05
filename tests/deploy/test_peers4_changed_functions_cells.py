"""The peers-4 gap row: verify lists each changed function's CRAP before and after, under every harness.

The probe: `band(x)` at ccn 4 in pkg/core.py, four tests run every branch arm,
CRAP 4.0. A commit edits band's last line and adds `half(x)` with a test. 0.8.0
passed and named no function; the candidate passes at exit 0 and prints one
CHANGED line per function, band `same` at 4.0 -> 4.0 and half `new` at
- -> 1.0, and `verify --json` lists the two as changed_function items that
fail nothing.

verify is CLI behavior the harness carries through its shell, so the cells
form the every-harness row `m5-comment-fixture-04` with nightly = "core": a
nightly run keeps the 3 core-image harnesses and the release candidate runs
all 17 (MAP.toml [every_harness]).

Fresh: the candidate installed as the README's 60-second start installs it.
Upgrade: crapkit N-1 measures the repo, the guide's pip row upgrades it to the
candidate, and the candidate measures it once before the change is committed.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from kit import profiles, state, wheels
from kit.cells import cell

ROW = "m5-comment-fixture-04"
HARNESSES = profiles.pins()["harness"]
PIP = "pip in the active environment"
USE_CASES = "verify, changed functions"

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
BEFORE = '''"""A small band function."""

def band(x):
    if x < 0:
        return "neg"
    if x == 0:
        return "zero"
    if x < 10:
        return "small"
    return "big"
'''
AFTER = BEFORE.replace('"big"', '"large"') + '''

def half(x):
    return x / 2
'''
# The lane stands in for pytest with coverage.py's branch report: every arm of
# band runs, and half's one line runs once pkg/core.py defines it.
MAKE_COV = (
    "import json\n"
    "tests = open('tests/test_core.py', encoding='utf-8').read().count('def test_')\n"
    "core = open('pkg/core.py', encoding='utf-8').read()\n"
    "band = {'start_line': 3, 'executed_lines': list(range(4, 11)), 'missing_lines': [],\n"
    "        'summary': {'covered_lines': 7, 'num_statements': 7, 'num_branches': 6,\n"
    "                    'covered_branches': 6}}\n"
    "functions = {'band': band}\n"
    "if 'def half' in core:\n"
    "    functions['half'] = {'start_line': 13, 'executed_lines': [14], 'missing_lines': [],\n"
    "                         'summary': {'covered_lines': 1, 'num_statements': 1,\n"
    "                                     'num_branches': 0, 'covered_branches': 0}}\n"
    "report = {'meta': {'branch_coverage': True},\n"
    "          'files': {'pkg/core.py': {'functions': functions}}}\n"
    "open('cov.json', 'w', encoding='utf-8').write(json.dumps(report))\n"
    "cases = ''.join(f'<testcase classname=\"tests.test_core\" name=\"t{n}\"/>' for n in range(tests))\n"
    "open('junit.xml', 'w', encoding='utf-8').write(f'<testsuite tests=\"{tests}\">{cases}</testsuite>')\n"
)
TESTS = "".join(f"def test_{name}():\n    assert True\n\n\n" for name in ("neg", "zero", "small", "big"))
CHANGED = ["  CHANGED  same     crap 4.0 -> 4.0  pkg/core.py:3  band( x )",
           "  CHANGED  new      crap - -> 1.0  pkg/core.py:13  half( x )"]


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
                       "pkg/__init__.py": "", "pkg/core.py": BEFORE, "make_cov.py": MAKE_COV,
                       "tests/test_core.py": TESTS})
    if profiles.in_container():
        profiles.allow_container_lane(repo)
    box.run(["git", "init", "-q", "-b", "main"], cwd=repo, expect=0)
    profiles.commit(box, repo, "band with four tests")
    box.run(["crapkit", "coverage"], cwd=repo, expect=0)
    return repo


def _change_band_and_add_half(box, key: str, repo: Path) -> None:
    """The commit that edits band and adds half with its test, then the harness's shell."""
    state.write(repo, {"pkg/core.py": AFTER,
                       "tests/test_core.py": TESTS + "def test_half():\n    assert True\n"})
    profiles.commit(box, repo, "band says large; half")
    profiles.add_harnesses(box)
    command = HARNESSES[key].get("command")
    assert command is None or box.which(command), f"{key}: {command} is not on PATH: {box.env['PATH']}"


def assert_verify_lists_the_changed_functions(box, repo: Path, baseline: int) -> None:
    """verify from the shell: exit 0 and one CHANGED line per function; --json:
    two changed_function items that fail nothing. The first verify advances the
    baseline, so both name the candidate's measured run to judge the same change."""
    plain = box.script(f"crapkit verify --baseline {baseline}", shell="sh", cwd=repo, expect=0)
    as_json = box.script(f"crapkit verify --baseline {baseline} --json", shell="sh", cwd=repo, expect=0)
    items = [i for i in json.loads(as_json.stdout)["findings"] if i["kind"] == "changed_function"]

    assert [line for line in plain.stdout.splitlines() if "CHANGED" in line] == CHANGED, (
        box.transcript.text())
    assert [(i["long_name"], i["baseline_crap"], i["fresh_crap"], i["status"], i["fails"])
            for i in items] == [("band( x )", 4.0, 4.0, "same", False),
                                ("half( x )", None, 1.0, "new", False)], as_json.stdout


@pytest.mark.parametrize("key", _harness_cells(
    "lin-changed", "fresh: README pip start; a commit that edits band and adds half passes verify "
                   "with one CHANGED line per function and two changed_function items"))
def test_changed_functions_fresh(box, templates, key):
    profiles.session_crapkit(box, templates)
    repo = _measured_repo(box)
    _change_band_and_add_half(box, key, repo)
    assert_verify_lists_the_changed_functions(box, repo, 1)


@pytest.mark.parametrize("key", _harness_cells(
    "lin-up-changed", "upgrade from N-1 by the guide's pip row: one coverage, then a commit that edits "
                      "band and adds half passes verify with one CHANGED line per function"))
def test_changed_functions_upgrade(box, candidate, record_property, key):
    n1 = wheels.n_minus_1()
    record_property("n_minus_1", n1)
    state.pip_venv(box, "3.12")
    state.pip_install(box, f"crapkit=={n1}")
    repo = _measured_repo(box)
    state.upgrade_to(box, repo, candidate, state.upgrade_line(PIP))
    box.run(["crapkit", "coverage"], cwd=repo, expect=0, note="not a guide step: one coverage after upgrading")
    _change_band_and_add_half(box, key, repo)
    assert_verify_lists_the_changed_functions(box, repo, 2)
