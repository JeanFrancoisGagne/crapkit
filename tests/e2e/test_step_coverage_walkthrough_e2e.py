"""Walkthrough e2e for the README and docs/adoption.md Advanced sections.

Pins every step shown in the "Advanced: per-step coverage" walkthrough:
1. A repo without `[crapkit.step_coverage]` exits 3 naming `[crapkit.step_coverage]`.
2. Adding an untested ccn-5 function to calc/report.py prints cov 0% with changed lines.
3. Adding a new module calc/fresh.py that no test imports prints `no test loads this file`.
4. Editing a measured file makes `crapkit step-coverage --last` report `moved`.
And checks that README.md and docs/adoption.md quote the exact CLI lines produced here.
"""
from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest

from conftest import git, git_commit_all, git_init_repo, run_cli

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tools" / "demo" / "fixture"
ARTIFACT = ".crapkit/cov/py.json"
QUIET = 'env = { COVERAGE_PROCESS_CONFIG = "", COV_CORE_DATAFILE = "" }\n'
SUITE = "{python} -m pytest tests -q -p no:cacheprovider --cov --cov-branch"
TEMPLATE = f"{SUITE} --cov-report=json:{ARTIFACT}"

# ccn 5: base 1 + four ifs. Appended to calc/report.py (35 lines), def lands on line 38.
BAND = (
    "\n\ndef band_of(score, curve):\n"
    "    if curve > 10:\n"
    "        curve = 10\n"
    "    if score + curve >= 90:\n"
    "        return 'top'\n"
    "    if score + curve >= 50:\n"
    "        return 'middle'\n"
    "    if score < 0:\n"
    "        return 'invalid'\n"
    "    return 'bottom'\n"
)

FRESH = "def fresh(x):\n    if x:\n        return 1\n    return 2\n"

_SECONDS = re.compile(r"\b\d+\.\d+s\b")


def _append(repo: Path, rel: str, text: str) -> None:
    with open(repo / rel, "ab") as handle:
        handle.write(text.encode("utf-8"))


def _norm_seconds(text: str) -> str:
    return _SECONDS.sub("<N.N>s", text)


def _advanced_section(rel: str) -> str:
    text = (ROOT / rel).read_text(encoding="utf-8")
    heading = "## Advanced: per-step coverage"
    assert heading in text, f"{rel} missing {heading!r}"
    rest = text.split(heading, 1)[1]
    end = re.search(r"\n## ", rest)
    return rest[:end.start()] if end else rest


@pytest.fixture
def demo_untemplated(tmp_path, on_a_host) -> Path:
    """Demo fixture after init, doctor and coverage, with NO [crapkit.step_coverage]."""
    repo = tmp_path / "demo"
    shutil.copytree(FIXTURE, repo, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".crapkit",
                                                                 ".coverage", "crapkit.toml"))
    git_init_repo(repo)
    git(repo, "config", "core.autocrlf", "false")
    git_commit_all(repo, "demo")
    for cmd in (("init",), ("doctor",), ("coverage",)):
        res = run_cli(repo, *cmd)
        assert res.returncode == 0, (cmd, res.stdout, res.stderr)
        assert not re.search(r"step[-_]coverage", res.stdout + res.stderr), (cmd, res.stdout, res.stderr)
    config = (repo / "crapkit.toml").read_text(encoding="utf-8")
    lane = config.replace('scopes = ["calc"]\n', 'scopes = ["calc"]\n' + QUIET, 1)
    (repo / "crapkit.toml").write_text(lane, encoding="utf-8")
    git_commit_all(repo, "crapkit")
    return repo


def test_walkthrough_without_template_exits_3_and_docs_quote_the_refusal(demo_untemplated):
    """Without [crapkit.step_coverage], step-coverage exits 3 naming the table,
    and README.md and docs/adoption.md quote that exact sentence."""
    _append(demo_untemplated, "calc/report.py", BAND)

    refused = run_cli(demo_untemplated, "step-coverage")
    assert refused.returncode == 3, refused.stdout + refused.stderr
    err_line = refused.stderr.strip()
    assert "[crapkit.step_coverage]" in err_line, err_line

    for page in ("README.md", "docs/adoption.md"):
        section = _advanced_section(page)
        assert err_line in section, f"{page} missing no-template refusal: {err_line!r}"


def test_walkthrough_steps_match_the_advanced_sections(demo_untemplated):
    """Run the full walkthrough (untested ccn-5 function, unimported module,
    moved --last) and verify README.md and docs/adoption.md quote its outputs."""
    cfg_path = demo_untemplated / "crapkit.toml"
    cfg_path.write_text(cfg_path.read_text(encoding="utf-8")
                        + f'\n[crapkit.step_coverage]\ncalc = "{TEMPLATE}"\n',
                        encoding="utf-8")
    git_commit_all(demo_untemplated, "enable step-coverage")

    # Step 1: add an untested ccn-5 function to calc/report.py
    _append(demo_untemplated, "calc/report.py", BAND)
    step1 = run_cli(demo_untemplated, "step-coverage")
    assert step1.returncode == 0, step1.stdout + step1.stderr
    assert "band_of( score , curve )  ccn 5  cov 0%  crap 30.0  add-tests; changed lines no test ran:" in step1.stdout

    # Step 2: add a new module no test imports
    (demo_untemplated / "calc/fresh.py").write_text(FRESH, encoding="utf-8")
    step2 = run_cli(demo_untemplated, "step-coverage")
    assert step2.returncode == 0, step2.stdout + step2.stderr
    fresh_lines = [line for line in step2.stdout.splitlines() if "calc/fresh.py:" in line]
    assert len(fresh_lines) == 1, step2.stdout
    assert "no test loads this file" in fresh_lines[0]

    # Step 3: edit a measured file and ask --last
    _append(demo_untemplated, "calc/report.py", "# edited\n")
    last = run_cli(demo_untemplated, "step-coverage", "--last")
    assert last.returncode == 0, last.stdout + last.stderr
    assert "  delivery: moved (calc/report.py)" in last.stdout

    for page in ("README.md", "docs/adoption.md"):
        norm_section = _norm_seconds(_advanced_section(page))
        for block in (step1.stdout.strip(), fresh_lines[0].strip(), "  delivery: moved (calc/report.py)"):
            assert _norm_seconds(block) in norm_section, f"{page} missing walkthrough text:\n{block}"
