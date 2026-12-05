"""End-to-end: verify lists the coverage-suppression comments a change adds.

The probe: `g(a, b, c, d)` at ccn 5. Two tests run `if a` both ways and the
other three ifs only on their false arm, so coverage.py's branch report gives
4 of 8 arms, cov 50% and CRAP 8.125. One commit puts `# pragma: no cover` on
the three ifs the tests skip, which takes g to cov 100% and CRAP 5.0 with no
test added, and adds a docs page that quotes the pragma. verify passes at exit
0, lists the three pragmas at their lines and not the page's line, and its
findings items fail nothing.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import cli_runner, git_commit_all, git_init_repo

run_cli = cli_runner(timeout=600, encoding="utf-8", errors="replace",
                     env_extra={"CRAPKIT_OVERRIDE_REASON": None})

CONFIG = """[crapkit]
target = 6
alert_command = "python -c \\"import sys; sys.stdin.read()\\""

[[scope]]
name = "pkg"
paths = ["pkg"]
languages = ["python"]

[exclude]
globs = ["tests/**"]

[[lane]]
name = "py"
command = "python -m pytest -p no:cacheprovider -p no:randomly --cov=pkg --cov-branch --cov-report=json:.crapkit/cov/py.json --junitxml=.crapkit/cov/py.xml"
artifact = ".crapkit/cov/py.json"
results_artifact = ".crapkit/cov/py.xml"
parser = "coveragepy"
scopes = ["pkg"]
env = { COVERAGE_PROCESS_CONFIG = "", COV_CORE_DATAFILE = "" }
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
TESTS = ('from pkg.core import g\n\n\n'
         'def test_a():\n    assert g(1, 0, 0, 0) == 1\n\n\n'
         'def test_none():\n    assert g(0, 0, 0, 0) == 0\n')
PAGE = "# Notes\n\nWrite `# pragma: no cover` only on a line no test can reach.\n"
CORE = "pkg/core.py"
LINES = (6, 8, 9)


@pytest.fixture()
def suppressed(tmp_path: Path) -> Path:
    """The probe measured once, then the pragma commit."""
    repo = tmp_path / "probe"
    (repo / "pkg").mkdir(parents=True)
    (repo / "tests").mkdir()
    (repo / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (repo / CORE).write_text(BEFORE, encoding="utf-8")
    (repo / "tests" / "test_core.py").write_text(TESTS, encoding="utf-8")
    (repo / "crapkit.toml").write_text(CONFIG, encoding="utf-8")
    (repo / ".gitignore").write_text(".crapkit/\n__pycache__/\n.coverage\n", encoding="utf-8")
    git_init_repo(repo)
    git_commit_all(repo, "grades")
    done = run_cli(repo, "coverage")
    assert done.returncode == 0, done.stdout + done.stderr
    (repo / CORE).write_text(AFTER, encoding="utf-8")
    (repo / "docs").mkdir()
    (repo / "docs" / "notes.md").write_text(PAGE, encoding="utf-8")
    git_commit_all(repo, "pragmas on the ifs no test runs")
    return repo


def test_three_pragmas_take_g_from_8_1_to_5_0_and_verify_lists_each_one(suppressed):
    # The first pass advances the baseline to its own run; --baseline 1 keeps
    # the second judging the same change.
    text = run_cli(suppressed, "verify", "--baseline", "1")
    as_json = run_cli(suppressed, "verify", "--baseline", "1", "--json")

    assert text.returncode == 0 and as_json.returncode == 0, text.stdout + text.stderr
    assert [line for line in text.stdout.splitlines() if "SUPPRESSION" in line] == [
        f"  SUPPRESSION  {CORE}:{line}  # pragma: no cover (added; a suppression is not a fix)"
        for line in LINES]
    assert f"  CHANGED  improved crap 8.125 -> 5.0  {CORE}:3  g( a , b , c , d )" in text.stdout
    payload = json.loads(as_json.stdout)
    items = [item for item in payload["findings"] if item["kind"] == "suppression"]
    assert [(i["path"], i["line"], i["marker"], i["setting"]) for i in items] == [
        (CORE, line, "# pragma: no cover", None) for line in LINES]
    assert {(i["fails"], i["exit_code"], i["overridable"], i["dirty"]) for i in items} == {
        (False, None, False, False)}
    assert payload["ok"] is True and (payload["committed_findings"], payload["dirty_findings"]) == (0, 0)


def test_an_uncommitted_pragma_lists_dirty_and_still_fails_nothing(suppressed):
    (suppressed / CORE).write_text(AFTER.replace("    if a:\n", f"    if a:{PRAGMA}\n"), encoding="utf-8")

    done = run_cli(suppressed, "verify", "--baseline", "1", "--json")

    payload = json.loads(done.stdout)
    items = [item for item in payload["findings"] if item["kind"] == "suppression"]
    assert done.returncode == 0, done.stdout + done.stderr
    assert [(i["line"], i["dirty"]) for i in items] == [(4, True), *((line, True) for line in LINES)]
    assert (payload["committed_findings"], payload["dirty_findings"]) == (0, 0)


def test_settings_edits_list_in_verify_json_and_action_comment(tmp_path):
    """Editing pyproject.toml exclude_lines and crapkit.toml [exclude] globs
    surfaces the same suppression items in verify text, verify --json and the
    Action comment, without changing exit or ok."""
    import importlib.util

    repo = tmp_path / "settings_probe"
    (repo / "pkg").mkdir(parents=True)
    (repo / "tests").mkdir()
    (repo / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (repo / CORE).write_text(BEFORE, encoding="utf-8")
    (repo / "tests" / "test_core.py").write_text(TESTS, encoding="utf-8")
    (repo / "crapkit.toml").write_text(CONFIG, encoding="utf-8")
    (repo / "pyproject.toml").write_text('[project]\nname = "probe"\n', encoding="utf-8")
    (repo / ".gitignore").write_text(".crapkit/\n__pycache__/\n.coverage\n", encoding="utf-8")
    git_init_repo(repo)
    git_commit_all(repo, "base")
    assert run_cli(repo, "coverage").returncode == 0

    (repo / "pyproject.toml").write_text(
        '[project]\nname = "probe"\n[tool.coverage.report]\nexclude_lines = ["pragma: no cover", "if b:"]\n',
        encoding="utf-8")
    (repo / "crapkit.toml").write_text(
        CONFIG.replace('globs = ["tests/**"]', 'globs = ["tests/**", "pkg/skip.py"]'),
        encoding="utf-8")
    git_commit_all(repo, "widen coverage excludes")

    text = run_cli(repo, "verify", "--baseline", "1")
    as_json = run_cli(repo, "verify", "--baseline", "1", "--json")

    assert text.returncode == 0 and as_json.returncode == 0, text.stdout + text.stderr
    assert [line for line in text.stdout.splitlines() if "SUPPRESSION" in line] == [
        "  SUPPRESSION  crapkit.toml [exclude] globs  tests/**, pkg/skip.py (changed; a suppression is not a fix)",
        "  SUPPRESSION  pyproject.toml [tool.coverage.report] exclude_lines  pragma: no cover, if b: (added; a suppression is not a fix)",
    ]
    payload = json.loads(as_json.stdout)
    items = [item for item in payload["findings"] if item["kind"] == "suppression"]
    assert [(i["path"], i["line"], i["marker"], i["setting"], i["text"], i["fails"]) for i in items] == [
        ("crapkit.toml", None, "changed", "crapkit.toml [exclude] globs", "tests/**, pkg/skip.py", False),
        ("pyproject.toml", None, "added", "pyproject.toml [tool.coverage.report] exclude_lines",
         "pragma: no cover, if b:", False),
    ]
    assert payload["ok"] is True

    builder_path = Path(__file__).resolve().parents[2] / "tools" / "action" / "comment.py"
    spec = importlib.util.spec_from_file_location("crapkit_action_comment_e2e_settings", builder_path)
    comment = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(comment)
    rendered = comment.verdict_line(payload, 0)
    assert rendered.startswith("**verify passed.**")
    assert "crapkit.toml [exclude] globs" in rendered
    assert "pyproject.toml [tool.coverage.report] exclude_lines" in rendered
