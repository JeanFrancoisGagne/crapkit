"""Store side-table seam for extender record fields (`field_names`, `row_fields`)."""
from __future__ import annotations

import math
import sqlite3
import subprocess
import sys

import pytest

from crapkit.keys import lookup
from crapkit.score import ScoredRow
from crapkit.snapshot import InventoryRow
from crapkit.store import SnapshotStore


def _commits(db) -> int:
    """SQLite's file change counter at header offset 24: increments once per write commit."""
    return int.from_bytes(db.read_bytes()[24:28], "big")


def _sample_rows() -> list[ScoredRow]:
    return [
        ScoredRow("src", "src/a.py", "f( x )", 1, 5, 2, 2, 2, 5, 1, 1, 0.5, "measured", 2.5, "ok", 1, 1),
        ScoredRow("src", "src/a.py", "g( y )", 7, 10, 1, 1, 1, 4, 1, 0, 1.0, "measured", 1.0, "ok", 0, 1),
    ]


def _twin_rows() -> list[InventoryRow]:
    return [
        InventoryRow("src", "src/twins.py", "(anonymous)", 10, 10, 1, 1, 1, 1, 0, 0, 0, 1),
        InventoryRow("src", "src/twins.py", "(anonymous)", 10, 10, 1, 1, 1, 1, 0, 0, 0, 2),
    ]


def test_store_round_trip_is_exact_for_every_kind(tmp_path):
    store = SnapshotStore(tmp_path / "crap.sqlite")
    rows = _sample_rows()
    run_id = store.write_run(commit="c1", tool_versions={}, rows=rows, kind="coverage")
    k0, k1 = lookup(rows[0]), lookup(rows[1])
    tricky_str = "col1\tcol2\nline2 café 日本語 ☃"
    tricky_float = 0.1 + 0.2
    values = {
        k0: {
            "ext.n": 10**25,
            "ext.ratio": tricky_float,
            "ext.note": tricky_str,
            "ext.flag": True,
            "ext.missing": None,
        },
        k1: {
            "ext.n": -7,
            "ext.ratio": -0.0,
            "ext.note": "",
            "ext.flag": False,
            "ext.missing": None,
        },
    }
    kinds = {
        "ext.n": int,
        "ext.ratio": float,
        "ext.note": str,
        "ext.flag": bool,
        "ext.missing": str,
    }
    store.write_fields(run_id, values, kinds=kinds)

    got = store.read_fields(run_id)
    assert got == values
    assert type(got[k0]["ext.n"]) is int
    assert type(got[k0]["ext.ratio"]) is float
    assert repr(got[k0]["ext.ratio"]) == repr(tricky_float)
    assert math.copysign(1.0, got[k1]["ext.ratio"]) == -1.0
    assert type(got[k0]["ext.note"]) is str
    assert got[k0]["ext.note"] == tricky_str
    assert type(got[k0]["ext.flag"]) is bool and got[k0]["ext.flag"] is True
    assert type(got[k1]["ext.flag"]) is bool and got[k1]["ext.flag"] is False
    assert got[k0]["ext.missing"] is None
    assert got[k1]["ext.missing"] is None


def test_write_fields_without_explicit_kinds_infers_and_upgrades_all_null(tmp_path):
    store = SnapshotStore(tmp_path / "crap.sqlite")
    rows = _sample_rows()
    r1 = store.write_run(commit="c1", tool_versions={}, rows=rows, kind="coverage")
    r2 = store.write_run(commit="c2", tool_versions={}, rows=rows, kind="coverage")
    k0 = lookup(rows[0])

    store.write_fields(r1, {k0: {"ext.later": None, "ext.flag": False}})
    assert store.read_fields(r1) == {k0: {"ext.later": None, "ext.flag": False}}
    assert type(store.read_fields(r1)[k0]["ext.flag"]) is bool

    store.write_fields(r2, {k0: {"ext.later": 42, "ext.flag": True}})
    got2 = store.read_fields(r2)
    assert got2 == {k0: {"ext.later": 42, "ext.flag": True}}
    assert type(got2[k0]["ext.later"]) is int
    assert store.read_fields(r1)[k0]["ext.later"] is None


def test_twins_on_one_line_keep_separate_field_values(tmp_path):
    store = SnapshotStore(tmp_path / "crap.sqlite")
    rows = _twin_rows()
    run_id = store.write_run(commit="c1", tool_versions={}, rows=rows, kind="inventory")
    k1, k2 = lookup(rows[0]), lookup(rows[1])
    assert k1 != k2

    store.write_fields(run_id, {k1: {"ext.slot": 101}, k2: {"ext.slot": 202}})
    got = store.read_fields(run_id)
    assert got == {k1: {"ext.slot": 101}, k2: {"ext.slot": 202}}


def test_read_fields_on_run_without_fields_returns_empty(tmp_path):
    store = SnapshotStore(tmp_path / "crap.sqlite")
    run_id = store.write_run(commit="c1", tool_versions={}, rows=_sample_rows(), kind="coverage")
    assert store.read_fields(run_id) == {}
    # Empty value maps or rows with empty field maps write nothing.
    store.write_fields(run_id, {})
    store.write_fields(run_id, {lookup(_sample_rows()[0]): {}})
    assert store.read_fields(run_id) == {}


def test_write_fields_rejects_unsupported_value_type_and_accepts_string_kinds(tmp_path):
    store = SnapshotStore(tmp_path / "crap.sqlite")
    rows = _sample_rows()
    run_id = store.write_run(commit="c1", tool_versions={}, rows=rows, kind="coverage")
    k0 = lookup(rows[0])
    with pytest.raises(ValueError, match="unsupported record field value type"):
        store.write_fields(run_id, {k0: {"ext.bad": [1, 2]}})
    store.write_fields(run_id, {k0: {"ext.count": 5}}, kinds={"ext.count": "int"})
    assert store.read_fields(run_id) == {k0: {"ext.count": 5}}


def test_prune_runs_deletes_pruned_and_orphan_row_fields(tmp_path):
    db = tmp_path / "crap.sqlite"
    store = SnapshotStore(db)
    rows = _sample_rows()
    k0 = lookup(rows[0])
    r1 = store.write_run(commit="c1", tool_versions={}, rows=rows, lanes={"u": {}}, kind="coverage")
    r2 = store.write_run(commit="c2", tool_versions={}, rows=rows, lanes={"u": {}}, kind="coverage")
    r3 = store.write_run(commit="c3", tool_versions={}, rows=rows, lanes={"u": {}}, kind="coverage")
    for rid, val in ((r1, 1), (r2, 2), (r3, 3)):
        store.write_fields(rid, {k0: {"ext.seq": val}})

    # Simulate a 0.8.x prune that deleted r1 from runs/functions without touching row_fields.
    conn = sqlite3.connect(db)
    conn.execute("DELETE FROM functions WHERE run_id = ?", (r1,))
    conn.execute("DELETE FROM runs WHERE id = ?", (r1,))
    conn.commit()
    conn.close()

    # Prune r2 while keeping r3; r2's row_fields AND r1's orphan row_fields must both vanish.
    deleted = store.prune_runs({r3})
    assert deleted == 1
    conn = sqlite3.connect(db)
    remaining_runs = {rid for (rid,) in conn.execute("SELECT DISTINCT run_id FROM row_fields")}
    conn.close()
    assert remaining_runs == {r3}
    assert store.read_fields(r3) == {k0: {"ext.seq": 3}}
    assert store.read_fields(r2) == {}
    assert store.read_fields(r1) == {}


def test_prune_runs_removes_orphans_even_when_no_run_is_doomed(tmp_path):
    db = tmp_path / "crap.sqlite"
    store = SnapshotStore(db)
    rows = _sample_rows()
    k0 = lookup(rows[0])
    r1 = store.write_run(commit="c1", tool_versions={}, rows=rows, lanes={"u": {}}, kind="coverage")
    r2 = store.write_run(commit="c2", tool_versions={}, rows=rows, lanes={"u": {}}, kind="coverage")
    store.write_fields(r1, {k0: {"ext.seq": 1}})
    store.write_fields(r2, {k0: {"ext.seq": 2}})

    conn = sqlite3.connect(db)
    conn.execute("DELETE FROM functions WHERE run_id = ?", (r1,))
    conn.execute("DELETE FROM runs WHERE id = ?", (r1,))
    conn.commit()
    conn.close()

    assert store.prune_runs({r2}) == 0
    conn = sqlite3.connect(db)
    orphan_count = conn.execute("SELECT COUNT(*) FROM row_fields WHERE run_id = ?", (r1,)).fetchone()[0]
    conn.close()
    assert orphan_count == 0
    assert store.read_fields(r2) == {k0: {"ext.seq": 2}}


def test_base_tree_store_upgrades_in_one_prepare_and_stays_08x_current(tmp_path):
    db = tmp_path / "crap.sqlite"
    store = SnapshotStore(db)
    rows = _sample_rows()
    run_id = store.write_run(commit="c1", tool_versions={}, rows=rows, kind="coverage")
    store.close()

    # Drop the two new tables to recreate the base-tree schema shape.
    conn = sqlite3.connect(db)
    conn.execute("DROP TABLE row_fields")
    conn.execute("DROP TABLE field_names")
    conn.commit()
    base_objects = {name for (name,) in conn.execute("SELECT name FROM sqlite_master")}
    conn.close()
    assert "field_names" not in base_objects and "row_fields" not in base_objects

    commits_before = _commits(db)
    upgraded = SnapshotStore(db)
    assert _commits(db) == commits_before + 1, "upgrade must create both tables in one _prepare commit"
    assert upgraded.read_scored(run_id) == rows
    upgraded.close()

    commits_after_upgrade = _commits(db)
    reopened = SnapshotStore(db)
    assert reopened._current() is True
    assert _commits(db) == commits_after_upgrade, "second open must write nothing"
    reopened.close()

    # The base tree's _current() rule checks required objects <= store objects.
    conn = sqlite3.connect(db)
    upgraded_objects = {name for (name,) in conn.execute("SELECT name FROM sqlite_master")}
    conn.close()
    assert {"field_names", "row_fields"} <= upgraded_objects
    assert base_objects <= upgraded_objects, "0.8.x/base _current() subset rule must hold"


def test_read_fields_needs_no_adapter_in_a_fresh_process(tmp_path):
    db = tmp_path / "crap.sqlite"
    store = SnapshotStore(db)
    rows = _sample_rows()
    run_id = store.write_run(commit="c1", tool_versions={}, rows=rows, kind="coverage")
    k0 = lookup(rows[0])
    store.write_fields(run_id, {k0: {"nonexistent_ext.flag": True, "nonexistent_ext.n": 9}})
    store.close()

    code = (
        "import json, sys; "
        "from crapkit.store import SnapshotStore; "
        "s = SnapshotStore(sys.argv[1]); "
        "data = {str(k): v for k, v in s.read_fields(int(sys.argv[2])).items()}; "
        "print(json.dumps(data, sort_keys=True))"
    )
    proc = subprocess.run([sys.executable, "-P", "-c", code, str(db), str(run_id)],
                          capture_output=True, text=True, check=True)
    assert proc.stdout.strip() == (
        f'{{"{k0}": {{"nonexistent_ext.flag": true, "nonexistent_ext.n": 9}}}}'
    )


def test_field_kind_change_across_runs_preserves_prior_and_new_types(tmp_path):
    store = SnapshotStore(tmp_path / "crap.sqlite")
    rows = _sample_rows()
    k0, k1 = lookup(rows[0]), lookup(rows[1])
    r1 = store.write_run(commit="c1", tool_versions={}, rows=rows, kind="coverage")
    r2 = store.write_run(commit="c2", tool_versions={}, rows=rows, kind="coverage")
    r3 = store.write_run(commit="c3", tool_versions={}, rows=rows, kind="coverage")

    # Run 1: initial scalar kinds.
    store.write_fields(
        r1,
        {
            k0: {"ext.i2s": 42, "ext.b2i": True, "ext.s2i": "hello"},
            k1: {"ext.i2s": -7, "ext.b2i": False, "ext.s2i": "123"},
        },
        kinds={"ext.i2s": int, "ext.b2i": bool, "ext.s2i": str},
    )

    # Run 2: every field changes kind across runs (int->str, bool->int, str->int).
    store.write_fields(
        r2,
        {
            k0: {"ext.i2s": "forty-two", "ext.b2i": 42, "ext.s2i": 99},
            k1: {"ext.i2s": "7", "ext.b2i": 1, "ext.s2i": 0},
        },
        kinds={"ext.i2s": str, "ext.b2i": int, "ext.s2i": int},
    )

    # Run 3: further values (including None and -0.0) after widening to json keep exact types.
    store.write_fields(
        r3,
        {
            k0: {"ext.i2s": None, "ext.b2i": -0.0, "ext.s2i": False},
        },
        kinds={"ext.i2s": str, "ext.b2i": float, "ext.s2i": bool},
    )

    got1 = store.read_fields(r1)
    assert got1 == {
        k0: {"ext.i2s": 42, "ext.b2i": True, "ext.s2i": "hello"},
        k1: {"ext.i2s": -7, "ext.b2i": False, "ext.s2i": "123"},
    }
    assert type(got1[k0]["ext.i2s"]) is int
    assert type(got1[k0]["ext.b2i"]) is bool and got1[k0]["ext.b2i"] is True
    assert type(got1[k1]["ext.b2i"]) is bool and got1[k1]["ext.b2i"] is False
    assert type(got1[k0]["ext.s2i"]) is str and type(got1[k1]["ext.s2i"]) is str

    got2 = store.read_fields(r2)
    assert got2 == {
        k0: {"ext.i2s": "forty-two", "ext.b2i": 42, "ext.s2i": 99},
        k1: {"ext.i2s": "7", "ext.b2i": 1, "ext.s2i": 0},
    }
    assert type(got2[k0]["ext.i2s"]) is str and type(got2[k1]["ext.i2s"]) is str
    assert type(got2[k0]["ext.b2i"]) is int and type(got2[k1]["ext.b2i"]) is int
    assert type(got2[k0]["ext.s2i"]) is int and type(got2[k1]["ext.s2i"]) is int

    got3 = store.read_fields(r3)
    assert got3[k0]["ext.i2s"] is None
    assert type(got3[k0]["ext.b2i"]) is float and math.copysign(1.0, got3[k0]["ext.b2i"]) == -1.0
    assert type(got3[k0]["ext.s2i"]) is bool and got3[k0]["ext.s2i"] is False
