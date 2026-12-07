"""packet.rejudged: one stored row, judged again against a ceiling.

The shared-span half is the one a stored run cannot always answer. A row the run
judged `add-tests` or `split-lines` already says whether another function
declares its lines; a row it judged `ok` or `decompose` does not, and only that
row may cost a read of its file. The rows below score CRAP = ccn^2 x
(1 - cov)^3 + ccn by hand. They span two lines, since a one-line Python def is
split-lines on its own (test_packet_rejudges_a_one_line_def.py).
"""
from contextlib import closing

import pytest

from crapkit import packet
from crapkit.score import ScoredRow, cov_floor_for
from crapkit.store import SnapshotStore


def row(name: str, *, ccn: int = 2, crap: float = 6.0, remedy: str = "ok",
        flag: str = "untested", scope: str = "src", start: int = 30, end: int = 31,
        occurrence: int = 1, inline_body: int = 0,
        cov_reason: str | None = None, cov_floor: str | None = None) -> ScoredRow:
    return ScoredRow(scope, "src/app.py", name, start, end, ccn, ccn, ccn, 1, 0, 0,
                     0.0, flag, crap, remedy, 0, occurrence, inline_body, cov_reason, cov_floor)


def refuse(path):
    raise AssertionError(f"the stored verdict answers this; nothing may read {path}")


def test_a_row_the_run_judged_split_lines_keeps_it_without_a_file_read():
    split = row("left( )", remedy="split-lines")

    assert packet.rejudged(split, 4, refuse).remedy == "split-lines"


def test_a_row_the_run_judged_add_tests_keeps_it_without_a_file_read():
    alone = row("lean( )", ccn=3, crap=4.125, remedy="add-tests", flag="measured")

    assert packet.rejudged(alone, 4, refuse).remedy == "add-tests"


def test_an_unchanged_verdict_hands_back_the_row_it_was_given():
    kept = row("mid( )", ccn=5, crap=5.025, remedy="ok", flag="measured")

    assert packet.rejudged(kept, 6, refuse) is kept


def test_a_neighbour_on_the_same_lines_makes_an_ok_row_split_lines():
    left, right = row("left( )"), row("right( )")

    assert packet.rejudged(left, 4, lambda path: [left, right]).remedy == "split-lines"


def test_a_row_alone_on_its_lines_is_told_to_add_tests():
    left = row("left( )")
    below = row("below( )", start=32, end=33)

    assert packet.rejudged(left, 4, lambda path: [left, below]).remedy == "add-tests"


def test_the_same_function_under_a_second_scope_is_not_a_neighbour():
    here, there = row("left( )"), row("left( )", scope="web")

    assert packet.rejudged(here, 4, lambda path: [here, there]).remedy == "add-tests"


def test_a_no_lane_row_is_never_told_to_split_lines():
    """Scoring leaves a row no artifact joins out of the shared-span check: its
    cov is 0 for want of a lane, not because two functions share the lines."""
    left, right = row("left( )", flag="no-lane"), row("right( )", flag="no-lane")

    assert packet.rejudged(left, 4, lambda path: [left, right]).remedy == "add-tests"


def test_a_no_lane_neighbour_does_not_make_the_span_shared():
    left, right = row("left( )"), row("right( )", flag="no-lane")

    assert packet.rejudged(left, 4, lambda path: [left, right]).remedy == "add-tests"


@pytest.mark.parametrize("cov_reason,cov_floor,flag,stored_remedy,expected", [
    ("no-evidence", "shared-span", "untested", "ok", "split-lines"),
    ("no-evidence", "def-line", "untested", "ok", "split-lines"),
    ("silent-file", "def-line", "untested", "ok", "split-lines"),
    ("silent-file", "shared-span", "untested", "decompose", "split-lines"),
    ("branch", None, "measured", "ok", "add-tests"),
    ("statement", None, "measured", "decompose", "add-tests"),
    ("no-evidence", None, "untested", "ok", "add-tests"),
    ("no-evidence", None, "no-lane", "ok", "add-tests"),
])
def test_a_stored_verdict_rejudges_without_calling_rows_of(
    cov_reason, cov_floor, flag, stored_remedy, expected
):
    """A run this crapkit stored carries cov_reason and cov_floor, so rejudging
    reads the stored floor directly and never calls rows_of."""
    calls: list[str] = []

    def counting_rows_of(path: str):
        calls.append(path)
        return []

    stored = row("fn( )", ccn=2, crap=6.0, remedy=stored_remedy, flag=flag,
                 cov_reason=cov_reason, cov_floor=cov_floor)
    assert packet.rejudged(stored, 4, counting_rows_of).remedy == expected
    assert calls == []


def test_pre_upgrade_run_rejudges_one_line_def_and_shared_span_through_cov_floor_for(tmp_path):
    """A run stored before 0.9.0 has NULL cov_reason and cov_floor. cov_floor_for
    derives both the def-line and shared-span floors from the stored rows."""
    one = row("one( x )", ccn=1, crap=2.0, remedy="ok", start=10, end=10)
    left = row("left( )", ccn=2, crap=6.0, remedy="ok", start=30, end=31, occurrence=1)
    right = row("right( )", ccn=2, crap=6.0, remedy="ok", start=30, end=31, occurrence=2)
    alone = row("alone( )", ccn=2, crap=6.0, remedy="ok", start=40, end=42)

    db = tmp_path / "state.sqlite"
    store = SnapshotStore(db)
    with closing(store._conn):
        run_id = store.write_run(commit="c1", tool_versions={}, rows=[one, left, right, alone])
        store._conn.execute("ALTER TABLE functions DROP COLUMN cov_reason")
        store._conn.execute("ALTER TABLE functions DROP COLUMN cov_floor")
        store._conn.commit()

    upgraded = SnapshotStore(db)
    with closing(upgraded._conn):
        file_rows = upgraded.read_scored_file(run_id, "src/app.py")
        by_name = {r.long_name: r for r in file_rows}
        assert all(r.cov_reason is None and r.cov_floor is None for r in file_rows)

        assert cov_floor_for(by_name["one( x )"], refuse) == "def-line"
        assert cov_floor_for(by_name["left( )"], lambda _p: file_rows) == "shared-span"
        assert cov_floor_for(by_name["alone( )"], lambda _p: file_rows) is None

        assert packet.rejudged(by_name["one( x )"], 1, refuse).remedy == "split-lines"
        assert packet.rejudged(by_name["left( )"], 4, lambda _p: file_rows).remedy == "split-lines"
        assert packet.rejudged(by_name["right( )"], 4, lambda _p: file_rows).remedy == "split-lines"
        assert packet.rejudged(by_name["alone( )"], 4, lambda _p: file_rows).remedy == "add-tests"


def test_cov_floor_for_legacy_shortcuts_and_edges():
    """Pre-0.9.0 rows skip rows_of when flag, remedy or def-line settles the floor."""
    assert cov_floor_for(row("nl( )", flag="no-lane"), refuse) is None
    assert cov_floor_for(row("cc( )", flag="cc-only"), refuse) is None
    assert cov_floor_for(row("at( )", remedy="add-tests"), refuse) is None
    assert cov_floor_for(row("sl( )", remedy="split-lines"), refuse) == "shared-span"
    assert cov_floor_for(row("ib( )", inline_body=1), refuse) == "def-line"
    stored_none = row("st( )", cov_reason="statement", cov_floor=None)
    assert cov_floor_for(stored_none, refuse) is None
    stored_shared = row("sh( )", cov_reason="no-evidence", cov_floor="shared-span")
    assert cov_floor_for(stored_shared, refuse) == "shared-span"
