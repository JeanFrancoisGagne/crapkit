"""The fork-9 gap row: verify lists the coverage-suppression comments a change adds, under every harness.

The probe: `g(a, b, c, d)` at ccn 5 in pkg/core.py, its tests running 4 of 8
branch arms, cov 50% and CRAP 8.125. A commit puts `# pragma: no cover` on the
three ifs no test runs, which takes g to CRAP 5.0 with no test added. 0.8.0
passed and said nothing; the candidate passes at exit 0 and prints one
SUPPRESSION line per pragma, and `verify --json` lists three suppression items
that fail nothing.

verify is CLI behavior the harness carries through its shell, so the cells
form the every-harness row `m5-comment-fixture-05` with nightly = "core": a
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

ROW = "m5-comment-fixture-05"
HARNESSES = profiles.pins()["harness"]
PIP = "pip in the active environment"
USE_CASES = "verify, coverage suppressions"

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
BEFORE = '''"""Grades."""

def g(a, b, c, d):
    if a:
        return 1
    if b:
        return 2
    if c:
        if d:
            return 4
        return 3
    return 0
'''
PRAGMA = "  # pragma: no cover"
AFTER = (BEFORE.replace("    if b:\n", f"    if b:{PRAGMA}\n")
         .replace("    if c:\n", f"    if c:{PRAGMA}\n")
         .replace("        if d:\n", f"        if d:{PRAGMA}\n"))
# The lane stands in for pytest with coverage.py's branch report: two tests run
# `if a` both ways and the other ifs on their false arm (4 of 8 arms); once the
# pragmas exclude lines 6 to 11, the 3 statements left all run.
MAKE_COV = (
    "import json\n"
    "tests = open('tests/test_core.py', encoding='utf-8').read().count('def test_')\n"
    "core = open('pkg/core.py', encoding='utf-8').read()\n"
    "g = {'start_line': 3, 'executed_lines': [4, 5, 6, 8, 12], 'missing_lines': [7, 9, 10, 11],\n"
    "     'summary': {'covered_lines': 5, 'num_statements': 9, 'num_branches': 8,\n"
    "                 'covered_branches': 4}}\n"
    "if 'pragma: no cover' in core:\n"
    "    g = {'start_line': 3, 'executed_lines': [4, 5, 12], 'missing_lines': [],\n"
    "         'excluded_lines': [6, 7, 8, 9, 10, 11],\n"
    "         'summary': {'covered_lines': 3, 'num_statements': 3, 'num_branches': 0,\n"
    "                     'covered_branches': 0, 'excluded_lines': 6}}\n"
    "report = {'meta': {'branch_coverage': True},\n"
    "          'files': {'pkg/core.py': {'functions': {'g': g}}}}\n"
    "open('cov.json', 'w', encoding='utf-8').write(json.dumps(report))\n"
    "cases = ''.join(f'<testcase classname=\"tests.test_core\" name=\"t{n}\"/>' for n in range(tests))\n"
    "open('junit.xml', 'w', encoding='utf-8').write(f'<testsuite tests=\"{tests}\">{cases}</testsuite>')\n"
)
TESTS = "".join(f"def test_{name}():\n    assert True\n\n\n" for name in ("a", "none"))
LINES = (6, 8, 9)
SUPPRESSED = [f"  SUPPRESSION  pkg/core.py:{line}  # pragma: no cover (added; a suppression is not a fix)"
              for line in LINES]
PYPROJECT_OMIT = '[tool.coverage.run]\nomit = ["pkg/core.py"]\n'
SETTING_LINE = (
    "  SUPPRESSION  pyproject.toml [tool.coverage.run] omit  pkg/core.py "
    "(added; a suppression is not a fix)"
)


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
    profiles.commit(box, repo, "g with two tests")
    box.run(["crapkit", "coverage"], cwd=repo, expect=0)
    return repo


def _add_the_pragmas(box, key: str, repo: Path) -> None:
    """The commit that puts a pragma on each if no test runs, then the harness's shell."""
    state.write(repo, {"pkg/core.py": AFTER})
    profiles.commit(box, repo, "pragmas on the ifs no test runs")
    profiles.add_harnesses(box)
    command = HARNESSES[key].get("command")
    assert command is None or box.which(command), f"{key}: {command} is not on PATH: {box.env['PATH']}"


def assert_verify_lists_the_pragmas(box, repo: Path, baseline: int) -> None:
    """verify from the shell: exit 0 and one SUPPRESSION line per pragma;
    --json: three suppression items that fail nothing. The first verify
    advances the baseline, so both name the candidate's measured run."""
    plain = box.script(f"crapkit verify --baseline {baseline}", shell="sh", cwd=repo, expect=0)
    as_json = box.script(f"crapkit verify --baseline {baseline} --json", shell="sh", cwd=repo, expect=0)
    items = [i for i in json.loads(as_json.stdout)["findings"] if i["kind"] == "suppression"]

    assert [line for line in plain.stdout.splitlines() if "SUPPRESSION" in line] == SUPPRESSED, (
        box.transcript.text())
    assert [(i["path"], i["line"], i["marker"], i["fails"]) for i in items] == [
        ("pkg/core.py", line, "# pragma: no cover", False) for line in LINES], as_json.stdout


@pytest.mark.parametrize("key", _harness_cells(
    "lin-suppress", "fresh: README pip start; a commit that puts three pragmas on g's untested ifs "
                    "passes verify with one SUPPRESSION line per pragma and three suppression items"))
def test_suppressions_fresh(box, templates, key):
    profiles.session_crapkit(box, templates)
    repo = _measured_repo(box)
    _add_the_pragmas(box, key, repo)
    assert_verify_lists_the_pragmas(box, repo, 1)


def _add_the_setting(box, key: str, repo: Path) -> None:
    """The commit that adds a coverage omit setting in pyproject.toml, then the harness's shell."""
    state.write(repo, {"pyproject.toml": PYPROJECT_OMIT})
    profiles.commit(box, repo, "omit pkg/core.py from coverage")
    profiles.add_harnesses(box)
    command = HARNESSES[key].get("command")
    assert command is None or box.which(command), f"{key}: {command} is not on PATH: {box.env['PATH']}"


def assert_verify_lists_the_setting(box, repo: Path, baseline: int) -> None:
    """verify from the shell: exit 0 and one SUPPRESSION line for the omit setting;
    --json: one suppression item with line null and fails false."""
    plain = box.script(f"crapkit verify --baseline {baseline}", shell="sh", cwd=repo, expect=0)
    as_json = box.script(f"crapkit verify --baseline {baseline} --json", shell="sh", cwd=repo, expect=0)
    items = [i for i in json.loads(as_json.stdout)["findings"] if i["kind"] == "suppression"]

    assert [line for line in plain.stdout.splitlines() if "SUPPRESSION" in line] == [SETTING_LINE], (
        box.transcript.text())
    assert [(i["path"], i["line"], i["marker"], i["setting"], i["text"], i["fails"]) for i in items] == [
        ("pyproject.toml", None, "added", "pyproject.toml [tool.coverage.run] omit", "pkg/core.py", False)
    ], as_json.stdout


@pytest.mark.parametrize("key", _harness_cells(
    "lin-suppress-settings",
    "fresh: README pip start; a commit adding [tool.coverage.run] omit in pyproject.toml "
    "passes verify with one SUPPRESSION line and one suppression item (line null)"))
def test_suppression_settings_fresh(box, templates, key):
    profiles.session_crapkit(box, templates)
    repo = _measured_repo(box)
    _add_the_setting(box, key, repo)
    assert_verify_lists_the_setting(box, repo, 1)


@pytest.mark.parametrize("key", _harness_cells(
    "lin-up-suppress-settings",
    "upgrade from N-1 by the guide's pip row: one coverage, then a commit adding "
    "[tool.coverage.run] omit in pyproject.toml passes verify with one SUPPRESSION line"))
def test_suppression_settings_upgrade(box, candidate, record_property, key):
    n1 = wheels.n_minus_1()
    record_property("n_minus_1", n1)
    state.pip_venv(box, "3.12")
    state.pip_install(box, f"crapkit=={n1}")
    repo = _measured_repo(box)
    state.upgrade_to(box, repo, candidate, state.upgrade_line(PIP))
    box.run(["crapkit", "coverage"], cwd=repo, expect=0, note="not a guide step: one coverage after upgrading")
    _add_the_setting(box, key, repo)
    assert_verify_lists_the_setting(box, repo, 2)


@pytest.mark.parametrize("key", _harness_cells(
    "lin-up-suppress", "upgrade from N-1 by the guide's pip row: one coverage, then a commit that puts "
                       "three pragmas on g's untested ifs passes verify with one SUPPRESSION line each"))
def test_suppressions_upgrade(box, candidate, record_property, key):
    n1 = wheels.n_minus_1()
    record_property("n_minus_1", n1)
    state.pip_venv(box, "3.12")
    state.pip_install(box, f"crapkit=={n1}")
    repo = _measured_repo(box)
    state.upgrade_to(box, repo, candidate, state.upgrade_line(PIP))
    box.run(["crapkit", "coverage"], cwd=repo, expect=0, note="not a guide step: one coverage after upgrading")
    _add_the_pragmas(box, key, repo)
    assert_verify_lists_the_pragmas(box, repo, 2)
