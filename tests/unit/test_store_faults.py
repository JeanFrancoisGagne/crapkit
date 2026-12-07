"""A damaged or read-only store stops at exit 5 with one line that names it.

SnapshotStore opens one connection, and every statement, fetch and commit on
it turns SQLite's read-only and damaged result codes into a ToolError (exit 5,
kind `tool`): the store's path, its state, SQLite's own words and the fix. Any
other SQLite error passes through. A failed open closes its connection before
it raises, so the file can be moved aside at once, which Windows refuses while
a connection holds it. The three cache writes stay silent on a read-only store.
"""
from __future__ import annotations

import errno
import os
import stat
from contextlib import closing
from pathlib import Path

import pytest

from cli_inproc_repo import repo, template_repo  # noqa: F401
from crapkit.errors import ToolError
from crapkit.snapshot import InventoryRow
from crapkit.store import SnapshotStore
from test_hook_override_marked_rise import (STORE, STORE_FIX, WRITABLE, assert_no_part_granted,  # noqa: F401
                                            marked, mixed_grant, run)
from test_store_read_only import V076, older_store

RESTORE = "restore it from a backup, or move it aside so the next run starts a new one"
MALFORMED = "database disk image is malformed"
READONLY = "attempt to write a readonly database"

ROOT_WRITES = pytest.mark.skipif(os.name != "nt" and os.geteuid() == 0,
                                 reason="root on POSIX writes a file whose mode refuses writes")


def refusal(path: Path, state: str, words: str, fix: str) -> str:
    return f"the store {path.as_posix()} is {state} ({words}): {fix}"


def current_store(path: Path, rows: int = 0) -> Path:
    """A store holding one hook run with `rows` functions, as any earlier command leaves one."""
    inventory = [InventoryRow("src", f"src/m{n}.py", f"f{n}", 1, 9, 2, 2, 2, 8, 1, 1)
                 for n in range(rows)]
    with closing(SnapshotStore(path)) as store:
        store.write_run(commit="0" * 40, tool_versions={}, rows=inventory, kind="hook")
    return path


def cut_short(path: Path) -> None:
    path.write_bytes(path.read_bytes()[:3000])


def text_bytes(path: Path) -> None:
    path.write_bytes(b"x" * 8192)


@pytest.fixture()
def read_only():
    """Make a file read only (the read-only attribute on Windows, mode 0444 on
    POSIX), and writable again at teardown so the temp folder's removal can delete it."""
    made = []

    def spoil(path: Path) -> Path:
        path.chmod(stat.S_IREAD | stat.S_IRGRP | stat.S_IROTH)
        made.append(path)
        return path

    yield spoil
    for path in made:
        path.chmod(stat.S_IREAD | stat.S_IWRITE)


def opened_fault(path: Path) -> ToolError:
    with pytest.raises(ToolError) as caught:
        SnapshotStore(path)
    assert (caught.value.exit_code, caught.value.kind) == (5, "tool")
    return caught.value


@pytest.mark.parametrize(("spoil", "words"), [
    pytest.param(cut_short, MALFORMED, id="cut-short"),
    pytest.param(text_bytes, "file is not a database", id="text-bytes")])
def test_a_damaged_store_refuses_its_open_and_lets_the_file_go(tmp_path, spoil, words):
    path = current_store(tmp_path / "crap.sqlite")
    spoil(path)

    fault = opened_fault(path)

    assert str(fault) == refusal(path, "damaged", words, RESTORE)
    path.rename(tmp_path / "aside.sqlite")  # Windows refuses while a connection holds the file


@ROOT_WRITES
def test_a_read_only_store_reads_and_refuses_its_first_write(tmp_path, read_only):
    path = read_only(current_store(tmp_path / "crap.sqlite"))
    before = path.read_bytes()

    with closing(SnapshotStore(path)) as store:
        assert [run["kind"] for run in store.list_runs()] == ["hook"]
        with pytest.raises(ToolError) as caught:
            store.write_run(commit="1" * 40, tool_versions={}, rows=[], kind="hook")

    assert (caught.value.exit_code, caught.value.kind) == (5, "tool")
    assert str(caught.value) == refusal(path, "read only", READONLY, WRITABLE)
    assert path.read_bytes() == before


@ROOT_WRITES
def test_a_read_only_store_in_an_older_shape_refuses_its_open_and_keeps_its_bytes(tmp_path, read_only):
    path = read_only(older_store(tmp_path / "crap.sqlite", V076))
    before = path.read_bytes()

    fault = opened_fault(path)

    assert str(fault) == refusal(path, "read only", READONLY, WRITABLE)
    assert path.read_bytes() == before


def test_a_folder_at_the_store_path_reads_as_read_only(tmp_path):
    """SQLite names it with an extended code (CANTOPEN_ISDIR); its primary code decides."""
    path = tmp_path / "crap.sqlite"
    path.mkdir()

    fault = opened_fault(path)

    assert str(fault) == refusal(path, "read only", "unable to open database file", WRITABLE)


def overwrite_page(path: Path, table: str, *, last_leaf: bool = False) -> None:
    """Fill one page of `table` with junk, leaving the schema readable: its
    root, or with `last_leaf` the leaf its interior root's right-most child
    pointer names (bytes 8-11 of the page header)."""
    import sqlite3

    with closing(sqlite3.connect(path)) as conn:
        size = conn.execute("PRAGMA page_size").fetchone()[0]
        page = conn.execute("SELECT rootpage FROM sqlite_master WHERE name = ?", (table,)).fetchone()[0]
    data = bytearray(path.read_bytes())
    if last_leaf:
        header = data[(page - 1) * size:(page - 1) * size + 12]
        assert header[0] == 0x05, "the table fits one page: add rows so its root is an interior page"
        page = int.from_bytes(header[8:12], "big")
    data[(page - 1) * size:page * size] = b"\xa5" * size
    path.write_bytes(bytes(data))


def test_a_read_that_reaches_an_overwritten_page_raises_the_damaged_fault(tmp_path):
    path = current_store(tmp_path / "crap.sqlite", rows=600)
    overwrite_page(path, "functions", last_leaf=True)

    with closing(SnapshotStore(path)) as store:
        run_id = store.list_runs()[0]["id"]
        with pytest.raises(ToolError) as caught:
            store.read_rows(run_id)

    assert str(caught.value) == refusal(path, "damaged", MALFORMED, RESTORE)


def test_a_damaged_page_still_stops_a_cache_write(tmp_path):
    """A cache write loses only to a write lock or a read-only store."""
    path = current_store(tmp_path / "crap.sqlite")
    overwrite_page(path, "run_collisions")

    with closing(SnapshotStore(path)) as store:
        with pytest.raises(ToolError) as caught:
            store._store_collisions([(store.list_runs()[0]["id"], 0, 0)])

    assert str(caught.value) == refusal(path, "damaged", MALFORMED, RESTORE)


class _Index:
    """The least a twin index gives _store_twins: one posting, no function rows."""
    min_lines = 5

    def owners(self) -> dict:
        return {7: [0, 1]}

    def functions(self) -> list:
        return []


@ROOT_WRITES
def test_the_three_cache_writes_stay_silent_on_a_read_only_store(tmp_path, read_only):
    path = read_only(current_store(tmp_path / "crap.sqlite"))
    before = path.read_bytes()

    with closing(SnapshotStore(path)) as store:
        run_id = store.list_runs()[0]["id"]
        store._store_collisions([(run_id, 0, 0)])
        store._store_rollup([(run_id, "6", "", 0, 0, 0.0)])
        store._store_twins(run_id, _Index())

    assert path.read_bytes() == before


def test_a_read_only_mount_stops_the_grant_as_a_read_only_store(marked, capsys, monkeypatch):
    """A .crapkit folder a read-only mount refuses (EROFS, no PermissionError)
    leaves SQLite to refuse the store, and the grant stops before any part."""
    before = mixed_grant(marked)
    assert not (marked / ".crapkit").exists()
    made = Path.mkdir

    def refuse(self, *args, **kwargs):
        if self.name == ".crapkit":
            raise OSError(errno.EROFS, "Read-only file system", str(self))
        return made(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", refuse)
    code, out, err = run(["hook-precommit"], marked, capsys)

    assert code == 5, out + err
    cause = "is read only (unable to open database file)"
    assert err.splitlines()[-1] == f"crapkit: the store {STORE} {cause}: {STORE_FIX.format(fix=WRITABLE)}"
    assert_no_part_granted(marked, before)


@ROOT_WRITES
def test_save_cache_on_a_read_only_file_raises_tool_error(tmp_path, read_only):
    from crapkit.analyze import save_cache

    cache_path = tmp_path / ".crapkit" / "cache.json"
    cache_path.parent.mkdir()
    cache_path.write_text('{"entries": {}, "fp": "old"}', encoding="utf-8")
    read_only(cache_path)

    with pytest.raises(ToolError) as caught:
        save_cache(cache_path, {"fp": "new", "entries": {}})

    assert (caught.value.exit_code, caught.value.kind) == (5, "tool")
    assert cache_path.as_posix() in str(caught.value)
    assert "writable" in str(caught.value)


def test_save_cache_on_a_read_only_mount_raises_tool_error(tmp_path, monkeypatch):
    from crapkit.analyze import save_cache

    cache_path = tmp_path / ".crapkit" / "cache.json"
    made = Path.mkdir

    def refuse(self, *args, **kwargs):
        if self.name == ".crapkit":
            raise OSError(errno.EROFS, "Read-only file system", str(self))
        return made(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", refuse)
    with pytest.raises(ToolError) as caught:
        save_cache(cache_path, {"fp": "new", "entries": {}})

    assert (caught.value.exit_code, caught.value.kind) == (5, "tool")
    assert cache_path.as_posix() in str(caught.value)


@ROOT_WRITES
@pytest.mark.skipif(os.name == "nt", reason="POSIX directory mode 0555 refuses file creation")
def test_snapshot_commit_on_a_read_only_state_dir_raises_tool_error(repo):
    from crapkit.gitio import snapshot_commit

    state_dir = repo / ".crapkit"
    state_dir.mkdir(exist_ok=True)
    state_dir.chmod(0o555)
    try:
        with pytest.raises(ToolError) as caught:
            snapshot_commit(repo)
    finally:
        state_dir.chmod(0o755)

    assert (caught.value.exit_code, caught.value.kind) == (5, "tool")
    assert ".crapkit/snapshot-" in str(caught.value)
    assert "writable" in str(caught.value)


def test_snapshot_private_index_and_seed_translate_os_errors_to_tool_error(repo, monkeypatch):
    import shutil
    from crapkit import gitio

    made = Path.mkdir

    def refuse_mkdir(self, *args, **kwargs):
        if self.name == ".crapkit":
            raise OSError(errno.EROFS, "Read-only file system", str(self))
        return made(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", refuse_mkdir)
    with pytest.raises(ToolError) as caught:
        gitio.snapshot_commit(repo)
    assert (caught.value.exit_code, caught.value.kind) == (5, "tool")
    assert ".crapkit" in str(caught.value)

    monkeypatch.setattr(Path, "mkdir", made)
    (repo / ".crapkit").mkdir(exist_ok=True)

    def refuse_copy(src, dst, *args, **kwargs):
        raise PermissionError(errno.EACCES, "Permission denied", str(dst))

    monkeypatch.setattr(shutil, "copy2", refuse_copy)
    with pytest.raises(ToolError) as caught:
        gitio.snapshot_commit(repo)
    assert (caught.value.exit_code, caught.value.kind) == (5, "tool")
    assert ".crapkit/snapshot-" in str(caught.value)
