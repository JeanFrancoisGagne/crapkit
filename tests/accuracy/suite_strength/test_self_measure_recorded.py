"""The self-measurement floor's rule on two recorded reports, and where its lane test runs.

The rule lives in test_self_measure_floor.py, beside the test that reads
crapkit's own py lane report. That test needs a measured report, so it runs
only where one exists: ci.yml's verdict job and the releasing machine. These
tests need none and run at the push tier.

- The two recorded reports under recorded/ are coverage.py JSON from
  tests/e2e/test_init_doctor_e2e.py at 8ec9449's parent and at 8ec9449, run
  under pytest-cov 7.1.0 (retro/probes/R97.py wrote both): the rule must pass
  the fix's report and name cmd_init and cmd_doctor in the parent's.
- No accuracy.yml cell of the release tier selects the lane test, and the
  releasing machine's `--local` run does.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path
import sys

from accuracy.suite_strength.test_self_measure_floor import (
    INIT_DOCTOR, RECORDED, entry_points, load, unmeasured)

REPO = Path(__file__).resolve().parents[3]
FLOOR = "tests/accuracy/suite_strength/test_self_measure_floor.py"
LANE_ROW = "self-measurement floor on the release lane"
# accuracy.yml's release mode: the oracle legs by shard on Linux (every shard on
# every Python they span, a superset of the matrix), both Windows cells with no
# shard, and the macOS corpus leg.
LINUX_PYTHONS = ("3.11", "3.12", "3.13", "3.14")
OTHER_CELLS = (("win32", "3.11", None), ("win32", "3.13", None), ("darwin", "3.12", "corpus"))


def _run_tool():
    spec = importlib.util.spec_from_file_location("accuracy_run_floor",
                                                  REPO / "tools" / "accuracy" / "run.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _init_doctor(entries: dict) -> dict:
    return {name: entries[name] for name in INIT_DOCTOR}


def test_the_fix_s_report_measures_init_and_doctor():
    """R97, at 8ec9449: the patch key makes coverage follow the CLI children."""
    entries = _init_doctor(entry_points(RECORDED / "r97-cli-8ec9449"))

    assert unmeasured(load(RECORDED / "r97-fix-py.json"), entries) == []


def test_the_parent_s_report_reads_init_and_doctor_unmeasured():
    """R97, at 8ec9449's parent: pytest-cov 7.1.0 measured no child at all."""
    entries = _init_doctor(entry_points(RECORDED / "r97-cli-8ec9449"))

    assert unmeasured(load(RECORDED / "r97-before-py.json"), entries) == list(INIT_DOCTOR)


def _release_cells(checks: list) -> list[tuple]:
    """(platform, python, shard) for every cell accuracy.yml's release mode runs."""
    shards = sorted({check.shard for check in checks})
    linux = [("linux", python, shard) for python in LINUX_PYTHONS for shard in shards]
    return linux + list(OTHER_CELLS)


def _floor_rows(selected: list) -> set[str]:
    return {check.name for check in selected if FLOOR in check.pytest}


def test_only_the_releasing_machine_runs_the_lane_floor():
    """accuracy.yml runs no py lane, so a CI cell that selected the lane test
    failed it on `no coverage report at`; the release tier's `--local` run
    follows `crapkit verify`, which writes the report."""
    run = _run_tool()
    checks = run.load_checks()
    in_ci = set().union(*(_floor_rows(run.selected(checks, "release", shard, platform, python=python))
                          for platform, python, shard in _release_cells(checks)))
    on_release = _floor_rows(run.selected(checks, "release", None, "linux", python="3.12", local=True))

    assert (in_ci, on_release) == (set(), {LANE_ROW})
