"""The cost numbers quoted in README.md and docs/adoption.md match the medians in
docs/notes/step-coverage-cost.tsv, with the row's machine and date in the same sentence.

A number quoted on a page with no matching TSV median, or without that row's machine
and date, fails here.
"""
from __future__ import annotations

import csv
import importlib.util
import io
import os
import re
import shutil
import statistics
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
TSV_PATH = ROOT / "docs" / "notes" / "step-coverage-cost.tsv"
MEASURE_SCRIPT = ROOT / "tools" / "testing" / "measure_step_cost.py"
REQUIRED_COLUMNS = ("repo", "commit", "crapkit_version", "machine", "date", "command", "seconds")
EXPECTED_REPOS = ("demo", "crapkit")
EXPECTED_COMMANDS = ("step-coverage-first", "step-coverage-warm", "verify")
PAGES = ("README.md", "docs/adoption.md")
SECTION_HEADING = "## Advanced: per-step coverage"
_FENCE = re.compile(r"^```.*?^```", re.M | re.S)
_TIMING = re.compile(r"\b(\d+\.\d+)\s+s\b")


def _load_rows(path: Path = TSV_PATH) -> list[dict[str, str]]:
    assert path.is_file(), f"missing cost TSV: {path}"
    with path.open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        assert tuple(reader.fieldnames or ()) == REQUIRED_COLUMNS, reader.fieldnames
        return list(reader)


def _medians(rows: list[dict[str, str]]) -> dict[tuple[str, str], tuple[str, str, str]]:
    """(repo, command) -> (formatted median seconds, machine, date)."""
    grouped: dict[tuple[str, str], list[dict[str, str]]] = {}
    for row in rows:
        grouped.setdefault((row["repo"], row["command"]), []).append(row)
    result = {}
    for key, group in grouped.items():
        machines = {r["machine"] for r in group}
        dates = {r["date"] for r in group}
        assert len(machines) == 1 and len(dates) == 1, (key, machines, dates)
        med = statistics.median(float(r["seconds"]) for r in group)
        result[key] = (f"{med:.2f}", next(iter(machines)), next(iter(dates)))
    return result


def _advanced_prose(text: str) -> str:
    """Prose inside `## Advanced: per-step coverage`, with fenced transcripts removed."""
    assert SECTION_HEADING in text, f"missing heading {SECTION_HEADING!r}"
    rest = text.split(SECTION_HEADING, 1)[1]
    end = re.search(r"\n## ", rest)
    section = rest[:end.start()] if end else rest
    return _FENCE.sub("", section)


def _sentences(prose: str) -> list[str]:
    """Paragraphs split into sentences on `. ` or newline boundaries."""
    collapsed = " ".join(prose.split())
    return re.split(r"(?<=\.)\s+", collapsed)


def check_page_cost_quotes(page_text: str, rows: list[dict[str, str]]) -> None:
    """Assert every timing quoted in the Advanced section matches a TSV median
    with its row's machine and date in the same sentence, and all 6 medians appear."""
    meds = _medians(rows)
    by_value: dict[str, list[tuple[str, str, str]]] = {}
    for (repo, command), (val, machine, date) in meds.items():
        by_value.setdefault(val, []).append((repo, machine, date))

    prose = _advanced_prose(page_text)
    found_values: list[str] = []
    for sentence in _sentences(prose):
        for match in _TIMING.finditer(sentence):
            val = match.group(1)
            assert val in by_value, f"quoted timing {val} s has no matching median in {TSV_PATH.name}"
            assert any(machine in sentence and date in sentence
                       for _, machine, date in by_value[val]), (
                f"sentence quoting {val} s must name its machine and date: {sentence!r}")
            found_values.append(val)

    for (repo, command), (val, _, _) in meds.items():
        assert val in found_values, f"missing median {val} s for {(repo, command)}"


def test_cost_tsv_has_five_runs_per_repo_and_command():
    rows = _load_rows()
    counts: dict[tuple[str, str], int] = {}
    for row in rows:
        key = (row["repo"], row["command"])
        counts[key] = counts.get(key, 0) + 1
        assert float(row["seconds"]) > 0, row
        assert row["commit"] and row["crapkit_version"] and row["machine"] and row["date"], row
    for repo in EXPECTED_REPOS:
        for command in EXPECTED_COMMANDS:
            assert counts.get((repo, command)) == 5, (repo, command, counts.get((repo, command)))


@pytest.mark.parametrize("page", PAGES)
def test_advanced_section_quotes_tsv_medians_with_machine_and_date(page: str):
    rows = _load_rows()
    check_page_cost_quotes((ROOT / page).read_text(encoding="utf-8"), rows)


def test_unmatched_page_number_fails_cost_quote_check():
    rows = [
        {"repo": repo, "commit": "abc1234", "crapkit_version": "0.9.0",
         "machine": "Linux x86_64, 4-core CPU, Python 3.12.0", "date": "2026-12-07",
         "command": cmd, "seconds": f"{idx + 1}.00"}
        for idx, (repo, cmd) in enumerate(
            (r, c) for r in EXPECTED_REPOS for c in EXPECTED_COMMANDS)
        for _ in range(5)
    ]
    bad_page = (
        f"{SECTION_HEADING}\n\n"
        "Measured on Linux x86_64, 4-core CPU, Python 3.12.0 on 2026-12-07: "
        "demo took 1.00 s, 2.00 s, 3.00 s; crapkit took 4.00 s, 5.00 s, 99.99 s.\n"
    )
    with pytest.raises(AssertionError, match="99.99 s"):
        check_page_cost_quotes(bad_page, rows)


def _measure_module():
    spec = importlib.util.spec_from_file_location("crapkit_measure_step_cost", MEASURE_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_apply_step_edit_preserves_lf_and_touches_one_line(tmp_path: Path):
    """_apply_step_edit must write LF newlines so Windows does not turn the whole
    LF-tracked file into CRLF and trip `crapkit verify` on untouched functions."""
    measure = _measure_module()
    repo = tmp_path / "demo"
    target = repo / "calc" / "report.py"
    target.parent.mkdir(parents=True)
    shutil.copyfile(ROOT / "tools" / "demo" / "fixture" / "calc" / "report.py", target)
    measure._git(repo, "init", "-q", "-b", "main")
    measure._git(repo, "config", "core.autocrlf", "false")
    measure._git(repo, "add", "-A")
    measure._git(repo, "commit", "-qm", "init")

    measure._apply_step_edit(repo, "calc/report.py", "probe-1")

    raw = target.read_bytes()
    assert b"\r\n" not in raw, "expected LF-only output after _apply_step_edit"
    assert b"    # bench: probe-1\n" in raw
    numstat = measure._git(repo, "diff", "--numstat", "--", "calc/report.py")
    assert numstat == "1\t0\tcalc/report.py", numstat


def test_measure_step_cost_demo_one_run_stdout():
    """Running measure_step_cost.py --only demo --runs 1 --out - exits 0 and emits
    3 valid TSV rows (step-coverage-first, step-coverage-warm, verify)."""
    env = dict(os.environ)
    src = str(ROOT / "src")
    env["PYTHONPATH"] = f"{src}{os.pathsep}{env['PYTHONPATH']}" if env.get("PYTHONPATH") else src
    proc = subprocess.run(
        [sys.executable, str(MEASURE_SCRIPT), "--repo", str(ROOT), "--commit", "HEAD",
         "--only", "demo", "--runs", "1", "--out", "-"],
        cwd=ROOT, env=env, text=True, capture_output=True, check=False,
    )
    assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    reader = csv.DictReader(io.StringIO(proc.stdout), delimiter="\t")
    assert tuple(reader.fieldnames or ()) == REQUIRED_COLUMNS, reader.fieldnames
    rows = list(reader)
    assert len(rows) == 3, rows
    assert [row["command"] for row in rows] == list(EXPECTED_COMMANDS), rows
    for row in rows:
        assert row["repo"] == "demo", row
        assert float(row["seconds"]) > 0, row
        assert row["commit"] and row["crapkit_version"] and row["machine"] and row["date"], row
