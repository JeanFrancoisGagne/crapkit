"""AGENTS.md's CRAP-42 example, pinned end to end on the demo fixture.

After a baseline `crapkit coverage`, adding `bucket(counts, low, high, invert, label)`
at ccn 6 with no test to calc/report.py passes `crapkit rescore --gate` (ccn 6 sits at
the ceiling of 6), is flagged by `crapkit step-coverage` at CRAP 42.0 with `add-tests`,
and fails `crapkit verify` with the GATE line AGENTS.md quotes. Adding a test for
`bucket` before `step-coverage` shows the covered score and passes `verify`.
"""
from __future__ import annotations

from fractions import Fraction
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

# ccn 6: base 1 + five decision points (if, if, elif, if, if). Appended to
# calc/report.py (35 lines), its def lands on line 38.
BUCKET = (
    "\n\ndef bucket(counts, low, high, invert, label):\n"
    "    if not counts:\n"
    "        return label + ': empty'\n"
    "    total = counts.get('low', 0) + counts.get('high', 0)\n"
    "    if total < low:\n"
    "        band = 'small'\n"
    "    elif total > high:\n"
    "        band = 'large'\n"
    "    else:\n"
    "        band = 'mid'\n"
    "    if invert:\n"
    "        band = 'not-' + band\n"
    "    if label:\n"
    "        return label + ': ' + band\n"
    "    return band\n"
)

BUCKET_TEST = (
    "\n\ndef test_bucket_covers_every_branch():\n"
    "    from calc.report import bucket\n"
    "    assert bucket({}, 1, 5, False, 'r') == 'r: empty'\n"
    "    assert bucket({'low': 0, 'high': 0}, 2, 5, False, 'r') == 'r: small'\n"
    "    assert bucket({'low': 3, 'high': 4}, 2, 5, True, 'r') == 'r: not-large'\n"
    "    assert bucket({'low': 2, 'high': 1}, 2, 5, False, '') == 'mid'\n"
)


def _exact_crap(ccn: int, cov: Fraction) -> Fraction:
    """m6-step-coverage-05's exact CRAP formula: ccn^2 * (1 - cov)^3 + ccn."""
    return Fraction(ccn * ccn) * (Fraction(1) - cov) ** 3 + Fraction(ccn)


def _append(repo: Path, rel: str, text: str) -> None:
    with open(repo / rel, "ab") as handle:
        handle.write(text.encode("utf-8"))


@pytest.fixture
def demo(tmp_path, on_a_host) -> Path:
    """Demo fixture after init, doctor and baseline coverage, with a coverage.py
    step-coverage template committed on top."""
    repo = tmp_path / "demo"
    shutil.copytree(FIXTURE, repo, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".crapkit",
                                                                 ".coverage", "crapkit.toml"))
    git_init_repo(repo)
    git(repo, "config", "core.autocrlf", "false")
    git_commit_all(repo, "demo")
    assert run_cli(repo, "init").returncode == 0
    config = (repo / "crapkit.toml").read_text(encoding="utf-8")
    lane = config.replace('scopes = ["calc"]\n', 'scopes = ["calc"]\n' + QUIET, 1)
    (repo / "crapkit.toml").write_text(f'{lane}\n[crapkit.step_coverage]\ncalc = "{TEMPLATE}"\n',
                                       encoding="utf-8")
    git_commit_all(repo, "crapkit")
    assert run_cli(repo, "coverage").returncode == 0
    return repo


def test_crap42_untested_bucket_passes_gate_flags_step_coverage_and_fails_verify(demo):
    """rescore --gate exits 0 at ccn 6, step-coverage flags bucket at CRAP 42.0
    with add-tests, verify fails with the GATE line, and AGENTS.md quotes both."""
    _append(demo, "calc/report.py", BUCKET)

    gate = run_cli(demo, "rescore", "calc/report.py", "--gate")
    assert gate.returncode == 0, gate.stdout + gate.stderr

    step = run_cli(demo, "step-coverage")
    assert step.returncode == 0, step.stdout + step.stderr

    expected_crap = float(_exact_crap(6, Fraction(0)))
    assert expected_crap == 42.0
    step_lines = [line for line in step.stdout.splitlines() if "bucket(" in line]
    assert len(step_lines) == 1, step.stdout
    step_line = step_lines[0]
    assert "calc/report.py:38" in step_line
    assert "bucket( counts , low , high , invert , label )" in step_line
    assert f"ccn 6  cov 0%  crap {expected_crap:.1f}  add-tests;" in step_line

    verdict = run_cli(demo, "verify")
    assert verdict.returncode == 6, verdict.stdout + verdict.stderr
    gate_lines = [line for line in verdict.stdout.splitlines() if "GATE" in line and "bucket(" in line]
    assert len(gate_lines) == 1, verdict.stdout
    gate_line = gate_lines[0]
    assert re.search(r"GATE\s+crap\s+42\.0\s+ccn\s+6\s+cov\s+0%\s+calc/report\.py:38\s+"
                     r"bucket\( counts , low , high , invert , label \)\s+-> add-tests\s+\[dirty\]",
                     gate_line), gate_line

    agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    assert gate_line.strip() in agents, f"AGENTS.md missing GATE line: {gate_line!r}"
    assert step_line.strip() in agents, f"AGENTS.md missing step-coverage line: {step_line!r}"


def test_crap42_covered_bucket_shows_covered_step_and_passes_verify(demo):
    """Adding a test for bucket before step-coverage shows the covered number
    and passes verify, so the example is not pinned to a single outcome."""
    _append(demo, "calc/report.py", BUCKET)
    _append(demo, "tests/test_report.py", BUCKET_TEST)

    gate = run_cli(demo, "rescore", "calc/report.py", "--gate")
    assert gate.returncode == 0, gate.stdout + gate.stderr

    step = run_cli(demo, "step-coverage")
    assert step.returncode == 0, step.stdout + step.stderr
    step_lines = [line for line in step.stdout.splitlines() if "bucket(" in line]
    assert len(step_lines) == 1, step.stdout
    assert "cov 100%  crap 6.0  ok; every changed line ran" in step_lines[0]

    verdict = run_cli(demo, "verify")
    assert verdict.returncode == 0, verdict.stdout + verdict.stderr
