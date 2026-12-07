"""Guard that every pinned harness has fresh and upgrade schema 2 deploy cells.

Reads tools/deploy/pins.toml [harness.*], tests/deploy/MAP.toml [cell], and the
@cell decorators on test_schema2_harnesses.py and test_schema2_upgrade.py. Any
pinned harness row missing either cell, missing row = "schema-2-15", or placed
in the wrong image fails naming the row.

Also checks that the schema 2 assertion helpers reject planted wrong values: a
schema 1 payload, stale true on an unchanged tree, wrong status/exit/isError,
non-null grade or lane counts, no_verdict folded into killed, and legacy
analysis_version keys.
"""
from __future__ import annotations

import importlib
import tomllib
from pathlib import Path

import pytest

import test_schema2_harnesses as s2

pytestmark = pytest.mark.kit

PACKET = "schema-2-15"
ROW = "schema-2-15"
ROOT = Path(__file__).resolve().parents[2]
PINS_PATH = ROOT / "tools" / "deploy" / "pins.toml"
MAP_PATH = ROOT / "tests" / "deploy" / "MAP.toml"
FRESH_PREFIX = "lin-schema2-"
UPGRADE_PREFIX = "lin-up-schema2-"


def _load_toml(path: Path) -> dict:
    return tomllib.loads(path.read_text(encoding="utf-8"))


def _check_entry(key: str, kind: str, cell_id: str, image: str, cells: dict) -> list[str]:
    entry = cells.get(cell_id)
    if entry is None:
        return [f"{key}: missing {kind} schema 2 cell {cell_id}"]
    problems = []
    if entry.get("row") != ROW:
        problems.append(f"{key}: {cell_id} has row {entry.get('row')!r}, expected {ROW!r}")
    if entry.get("packet") != PACKET:
        problems.append(f"{key}: {cell_id} has packet {entry.get('packet')!r}, expected {PACKET!r}")
    if entry.get("image") != image:
        problems.append(f"{key}: {cell_id} has image {entry.get('image')!r}, expected {image!r}")
    return problems


def missing_map_cells(pins: dict, cells: dict) -> list[str]:
    """Each pinned [harness.*] row lacking a fresh or upgrade schema 2 MAP entry."""
    problems: list[str] = []
    for key, spec in sorted(pins.get("harness", {}).items()):
        image = spec["image"]
        problems.extend(_check_entry(key, "fresh", f"{FRESH_PREFIX}{key}", image, cells))
        problems.extend(_check_entry(key, "upgrade", f"{UPGRADE_PREFIX}{key}", image, cells))
    return problems


def _decorated_cell_ids(module_name: str, attr: str) -> dict[str, dict]:
    try:
        module = importlib.import_module(module_name)
    except ModuleNotFoundError:
        return {}
    fn = getattr(module, attr, None)
    if fn is None:
        return {}
    found: dict[str, dict] = {}
    for mark in getattr(fn, "pytestmark", ()):
        if mark.name != "parametrize":
            continue
        for param in mark.args[1]:
            for pmark in getattr(param, "marks", ()):
                if pmark.name == "deploy_cell":
                    found[pmark.kwargs["id"]] = dict(pmark.kwargs)
    return found


def missing_module_cells(pins: dict, fresh_cells: dict[str, dict], upgrade_cells: dict[str, dict]) -> list[str]:
    """Each pinned [harness.*] row lacking a @cell in the fresh or upgrade test module."""
    problems: list[str] = []
    for key, spec in sorted(pins.get("harness", {}).items()):
        image = spec["image"]
        problems.extend(_check_entry(key, "fresh", f"{FRESH_PREFIX}{key}", image, fresh_cells))
        problems.extend(_check_entry(key, "upgrade", f"{UPGRADE_PREFIX}{key}", image, upgrade_cells))
    return problems


def test_every_pinned_harness_has_fresh_and_upgrade_schema2_cells():
    pins = _load_toml(PINS_PATH)
    data = _load_toml(MAP_PATH)
    map_problems = missing_map_cells(pins, data.get("cell", {}))
    fresh = _decorated_cell_ids("test_schema2_harnesses", "test_schema2_harness_fresh")
    upgrade = _decorated_cell_ids("test_schema2_upgrade", "test_schema2_harness_upgrade")
    module_problems = missing_module_cells(pins, fresh, upgrade)

    assert map_problems == [], "\n".join(map_problems)
    assert module_problems == [], "\n".join(module_problems)


def test_guard_fails_naming_a_harness_row_missing_fresh_or_upgrade_cell():
    pins = _load_toml(PINS_PATH)
    cells = dict(_load_toml(MAP_PATH).get("cell", {}))
    pins = {**pins, "harness": {**pins["harness"], "planted-cli": {"image": "full", "version": "1.0.0"}}}

    both = missing_map_cells(pins, cells)
    assert any("planted-cli: missing fresh schema 2 cell lin-schema2-planted-cli" in line for line in both)
    assert any("planted-cli: missing upgrade schema 2 cell lin-up-schema2-planted-cli" in line for line in both)

    fresh_only = {**cells, "lin-schema2-planted-cli": {
        "packet": PACKET, "cadence": "nightly", "os": "linux", "image": "full", "row": ROW}}
    only_up = [line for line in missing_map_cells(pins, fresh_only) if "planted-cli" in line]
    assert only_up == ["planted-cli: missing upgrade schema 2 cell lin-up-schema2-planted-cli"]

    both_present = {**fresh_only, "lin-up-schema2-planted-cli": {
        "packet": PACKET, "cadence": "nightly", "os": "linux", "image": "full", "row": ROW}}
    assert [line for line in missing_map_cells(pins, both_present) if "planted-cli" in line] == []


def test_schema2_assertions_reject_schema1_and_stale_true_on_unchanged_tree():
    with pytest.raises(AssertionError):
        s2.assert_schema2_ok({"schema": 1, "status": "ok", "exit": 0})
    with pytest.raises(AssertionError):
        s2.assert_schema2_ok({"schema": 2, "status": "ok", "exit": 0, "stale": True}, expect_stale=False)
    s2.assert_schema2_ok({"schema": 2, "status": "ok", "exit": 0, "stale": False}, expect_stale=False)


def test_schema2_failure_assertions_reject_planted_wrong_envelopes():
    with pytest.raises(AssertionError):
        s2.assert_all_lanes_failed({"schema": 2, "status": "ok", "exit": 0}, 0)
    with pytest.raises(AssertionError):
        s2.assert_no_scored_run_envelope({"isError": False, "structuredContent": {"schema": 2, "status": "ok", "exit": 0}})
    with pytest.raises(AssertionError):
        s2.assert_gate_breach({"isError": True, "structuredContent": {"schema": 2, "status": "fail", "exit": 6,
                                                                      "gate": {"ok": False, "breaches": [{}]}}})
    with pytest.raises(AssertionError):
        s2.assert_config_fail({"isError": True, "structuredContent": {"schema": 2, "status": "fail", "exit": 1,
                                                                      "problems": ["fail"]}})


def test_schema2_meaning_assertions_reject_planted_wrong_values():
    with pytest.raises(AssertionError):
        s2.assert_grade_null({"schema": 2, "status": "ok", "exit": 0, "functions": 0, "grade": "A+"})
    with pytest.raises(AssertionError):
        s2.assert_mutate_no_verdict({"schema": 2, "status": "ok", "exit": 0,
                                     "mutants": 3, "killed": 3, "survived": 0, "no_verdict": 0})
    with pytest.raises(AssertionError):
        s2.assert_lane_counts_null({"schema": 2, "status": "ok", "exit": 0, "lanes": {"unit": {
            "tests_total": 0, "tests_skipped": 0, "failures": 0, "results_artifact_sha256": None}}}, "unit")
    with pytest.raises(AssertionError):
        s2.assert_doctor_analysis_version({"schema": 2, "status": "ok", "exit": 0,
                                           "analysis_version": {"languages": {"python": 14}, "readers": {"lcov": 1}},
                                           "analysis_versions": {"python": 14}})
