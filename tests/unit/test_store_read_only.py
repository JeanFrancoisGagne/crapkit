"""SnapshotStore.read_only: a store opened to read and nothing else.

A reader that must never set up a store (the step packet prints last-run
coverage from inside a hook's time budget) opens it this way. It never creates,
migrates or locks the file, and when it cannot read the store it says why:
missing, needs-migration or unreadable.
"""
import shutil
import sqlite3
import subprocess
import sys
import textwrap
import time
import zlib
from contextlib import closing
from pathlib import Path

import pytest

import hang_guard
from cli_inproc_repo import git, repo, seed_artifacts, template_repo  # noqa: F401
from crapkit.cli import main
from crapkit.store import SnapshotStore, StoreUnavailable

# The tables crapkit 0.7.6 created, written out so the fixture cannot drift
# when the live DDL moves.
V076 = """
CREATE TABLE runs (id INTEGER PRIMARY KEY AUTOINCREMENT, commit_sha TEXT NOT NULL,
    tool_versions TEXT NOT NULL, lanes BLOB NOT NULL DEFAULT '{}',
    kind TEXT NOT NULL DEFAULT 'coverage', verdict_ok INTEGER,
    findings INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')));
CREATE TABLE identities (id INTEGER PRIMARY KEY, scope TEXT NOT NULL, path TEXT NOT NULL,
    long_name TEXT NOT NULL, UNIQUE(path, long_name, scope));
CREATE TABLE flags (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
CREATE TABLE remedies (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
CREATE TABLE functions (run_id INTEGER NOT NULL REFERENCES runs(id),
    identity_id INTEGER NOT NULL REFERENCES identities(id),
    start INTEGER NOT NULL, end INTEGER NOT NULL,
    ccn_std INTEGER NOT NULL, ccn_mod INTEGER NOT NULL, ccn INTEGER NOT NULL,
    nloc INTEGER NOT NULL, params INTEGER NOT NULL, nesting INTEGER NOT NULL,
    cov REAL, flag INTEGER, crap REAL, remedy INTEGER,
    cognitive INTEGER NOT NULL DEFAULT 0, occurrence INTEGER NOT NULL DEFAULT 0);
CREATE TABLE overrides (run_id INTEGER NOT NULL REFERENCES runs(id), path TEXT NOT NULL,
    long_name TEXT NOT NULL, crap REAL NOT NULL, reason TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')));
CREATE TABLE attempts (id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT NOT NULL,
    long_name TEXT NOT NULL, commit_sha TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    closed_at TEXT, handle TEXT, key_name TEXT, key_version INTEGER NOT NULL DEFAULT 0);
CREATE TABLE run_rollup (run_id INTEGER NOT NULL REFERENCES runs(id),
    ceiling_key TEXT NOT NULL, scope TEXT NOT NULL, functions INTEGER NOT NULL,
    over_target INTEGER NOT NULL, crap_load REAL NOT NULL,
    PRIMARY KEY (run_id, ceiling_key, scope)) WITHOUT ROWID;
CREATE INDEX idx_functions_run ON functions(run_id);
CREATE INDEX idx_functions_identity ON functions(identity_id, run_id);
CREATE INDEX idx_attempts_open ON attempts(closed_at);
CREATE INDEX idx_attempts_identity ON attempts(path, key_name);
INSERT INTO flags VALUES (1, 'measured'), (2, 'untested'), (3, 'no-lane'), (4, 'cc-only');
INSERT INTO remedies VALUES (1, 'ok'), (2, 'add-tests'), (3, 'decompose'), (4, 'split-lines');
"""

# What crapkit 0.8.1 adds when it opens a 0.7.6 store: the store an upgrade
# cell (lin-up-pip-0.7.6) leaves behind.
V081_UPGRADE = """
ALTER TABLE functions ADD COLUMN inline_body INTEGER NOT NULL DEFAULT 0;
CREATE TABLE run_collisions (run_id INTEGER NOT NULL REFERENCES runs(id),
    identity_id INTEGER NOT NULL, legacy INTEGER NOT NULL,
    PRIMARY KEY (run_id, identity_id)) WITHOUT ROWID;
CREATE TABLE run_sources (run_id INTEGER PRIMARY KEY REFERENCES runs(id), blobs BLOB NOT NULL);
CREATE TABLE lane_refusals (artifact TEXT PRIMARY KEY, sha256 TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))) WITHOUT ROWID;
CREATE TABLE twin_runs (run_id INTEGER PRIMARY KEY REFERENCES runs(id),
    min_lines INTEGER NOT NULL, shingle_format TEXT NOT NULL);
CREATE TABLE twin_functions (run_id INTEGER NOT NULL, fn INTEGER NOT NULL,
    identity_id INTEGER NOT NULL REFERENCES identities(id),
    start INTEGER NOT NULL, end INTEGER NOT NULL, nloc INTEGER NOT NULL,
    occurrence INTEGER NOT NULL, shingles INTEGER NOT NULL,
    PRIMARY KEY (run_id, fn)) WITHOUT ROWID;
CREATE TABLE twin_postings (run_id INTEGER NOT NULL, digest INTEGER NOT NULL, owners NOT NULL,
    PRIMARY KEY (run_id, digest)) WITHOUT ROWID;
INSERT INTO flags VALUES (5, 'excluded');
"""

# One run of two scored functions, in the columns both versions share.
ONE_RUN = """
INSERT INTO identities VALUES (1, 'src', 'src/app.py', 'parse'), (2, 'src', 'src/app.py', 'emit');
INSERT INTO functions (run_id, identity_id, start, end, ccn_std, ccn_mod, ccn, nloc, params,
    nesting, cov, flag, crap, remedy) VALUES
    (1, 1, 1, 9, 4, 4, 4, 8, 1, 1, 0.5, 1, 5.0, 2), (1, 2, 11, 14, 1, 1, 1, 3, 0, 0, 1.0, 1, 1.0, 1);
"""


def older_store(path: Path, *shapes: str) -> Path:
    """A store in the shape `shapes` build, holding ONE_RUN."""
    conn = sqlite3.connect(path)
    for shape in shapes:
        conn.executescript(shape)
    conn.execute("INSERT INTO runs (commit_sha, tool_versions, lanes) VALUES ('c1', '{}', ?)",
                 (zlib.compress(b'{"unit": {}}'),))
    conn.executescript(ONE_RUN)
    conn.commit()
    conn.close()
    return path


def current_store(path: Path, commit: str = "known-tree") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(SnapshotStore(path)) as store:
        store.write_run(commit=commit, tool_versions={}, rows=[])
    return path


def on_disk(path: Path) -> tuple:
    """The file's bytes and mtime, and every name beside it."""
    return path.read_bytes(), path.stat().st_mtime_ns, sorted(p.name for p in path.parent.iterdir())


def reads(store: SnapshotStore, commit: str, path: str, name: str) -> dict:
    """The run list, the latest run's rows and one function's rows."""
    with closing(store):
        latest = store.latest_run(commit=commit)
        return {"runs": store.list_runs(), "rows": store.read_rows(latest),
                "scored": store.read_scored(latest), "file": store.read_scored_file(latest, path),
                "history": store.function_history(path, name)}


def unavailable(path) -> StoreUnavailable:
    with pytest.raises(StoreUnavailable) as caught:
        SnapshotStore.read_only(path)
    return caught.value


def test_a_current_store_reads_the_same_as_a_read_write_open(repo):
    seed_artifacts(repo)
    assert main(["coverage", "--reuse-artifacts", "--repo", str(repo)]) == 0
    head = git(repo, "rev-parse", "HEAD").strip()
    path = repo / ".crapkit" / "crap.sqlite"
    before = on_disk(path)

    read = reads(SnapshotStore.read_only(path), head, "src/app.ts", "dispatch ( kind )")

    assert on_disk(path) == before
    assert read["scored"] and read["history"]
    assert read == reads(SnapshotStore(path), head, "src/app.ts", "dispatch ( kind )")


def test_a_076_store_names_needs_migration_and_stays_as_it_was(tmp_path):
    path = older_store(tmp_path / "crap.sqlite", V076)
    before = on_disk(path)

    error = unavailable(path)

    assert error.reason == "needs-migration"
    assert str(path) in str(error)
    assert on_disk(path) == before


def test_a_store_an_081_upgrade_left_reads_or_names_needs_migration(tmp_path):
    path = older_store(tmp_path / "crap.sqlite", V076, V081_UPGRADE)
    copy = tmp_path / "copy" / "crap.sqlite"
    copy.parent.mkdir()
    shutil.copyfile(path, copy)
    before = on_disk(path)

    try:
        read = reads(SnapshotStore.read_only(path), "c1", "src/app.py", "parse")
    except StoreUnavailable as error:
        assert error.reason == "needs-migration"
    else:
        assert read["scored"] and read["history"]
        assert read == reads(SnapshotStore(copy), "c1", "src/app.py", "parse")
    assert on_disk(path) == before


def test_a_missing_store_is_named_missing_and_no_file_appears(tmp_path):
    path = tmp_path / "crap.sqlite"

    error = unavailable(path)

    assert error.reason == "missing"
    assert str(path) in str(error)
    assert list(tmp_path.iterdir()) == []


def test_a_write_through_the_handle_raises_operational_error(tmp_path):
    path = current_store(tmp_path / "crap.sqlite")
    before = on_disk(path)

    with closing(SnapshotStore.read_only(path)) as store:
        with pytest.raises(sqlite3.OperationalError):
            store.write_run(commit="another-tree", tool_versions={}, rows=[])

    assert on_disk(path) == before


def test_a_text_file_is_unreadable_and_the_sentence_names_the_path(tmp_path):
    path = tmp_path / "crap.sqlite"
    path.write_bytes(b"this is not a crapkit store\n" * 40)

    error = unavailable(path)

    assert error.reason == "unreadable"
    assert str(path) in str(error)
    assert len(str(error).splitlines()) == 1


def test_a_folder_at_the_store_path_is_unreadable(tmp_path):
    path = tmp_path / "crap.sqlite"
    path.mkdir()

    assert unavailable(path).reason == "unreadable"


# Another crapkit process mid-write: it holds the lock BEGIN takes until the
# test writes a line to its stdin.
WRITER = textwrap.dedent("""
    import sqlite3, sys
    conn = sqlite3.connect(sys.argv[1], isolation_level=None)
    conn.execute(f"BEGIN {sys.argv[2]}")
    conn.execute("INSERT INTO runs (commit_sha, tool_versions) VALUES ('other', '{}')")
    print("holding", flush=True)
    sys.stdin.readline()
    conn.execute("ROLLBACK")
""")


def timed_open(path: Path | str):
    """What a read-only open answers (the run commits, or the reason it gives)
    and the seconds it took."""
    started = time.monotonic()
    try:
        with closing(SnapshotStore.read_only(path)) as store:
            answer = [run["commit"] for run in store.list_runs()]
    except StoreUnavailable as error:
        answer = error.reason
    return answer, time.monotonic() - started


# IMMEDIATE leaves readers in; EXCLUSIVE shuts them out until it ends.
@pytest.mark.parametrize(("begin", "answer"), [("IMMEDIATE", ["known-tree"]),
                                               ("EXCLUSIVE", "unreadable")])
def test_a_writer_holding_the_store_never_holds_the_reader_a_second(tmp_path, begin, answer):
    path = current_store(tmp_path / "crap.sqlite")
    writer = subprocess.Popen([sys.executable, "-S", "-c", WRITER, str(path), begin], text=True,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        assert hang_guard.next_line(writer) == "holding\n"
        got, seconds = timed_open(path)
        writer.stdin.write("\n")
        writer.stdin.flush()
        assert hang_guard.exited(writer) == 0
    finally:
        writer.kill()
        writer.communicate()
    assert got == answer
    assert seconds < 1


# Each name breaks a URI that is not quoted: a space, `#` (a fragment), `?` (a
# query), `%41` (an escape for "A") and letters outside ASCII.
NAMES = ["with space", "hash#mark", pytest.param("ask?mark", marks=pytest.mark.skipif(
    sys.platform == "win32", reason="Windows file names cannot hold ?")), "per%41cent", "ünïcödé 日本"]


@pytest.mark.parametrize("name", NAMES)
def test_the_uri_opens_the_file_the_path_names(tmp_path, name):
    path = current_store(tmp_path / name / f"{name}.sqlite", commit=name)
    decoy = name.replace("%41", "A")
    if decoy != name:  # a store where an unquoted %41 would lead
        current_store(tmp_path / decoy / f"{decoy}.sqlite", commit="decoy")

    answer, _seconds = timed_open(path)

    assert answer == [name]


def test_a_relative_path_opens_from_the_working_folder(tmp_path, monkeypatch):
    current_store(tmp_path / "sub dir" / "crap.sqlite")
    monkeypatch.chdir(tmp_path)

    # backslashes on Windows, slashes elsewhere
    answer, _seconds = timed_open(str(Path("sub dir") / "crap.sqlite"))

    assert answer == ["known-tree"]


@pytest.mark.skipif(sys.platform != "win32", reason="UNC shares are a Windows path form")
def test_a_store_on_a_unc_share_opens(tmp_path):
    path = current_store(tmp_path / "share dir" / "crap.sqlite")
    # the same file through the drive's administrative share
    unc = Path(f"\\\\localhost\\{path.drive[0]}$" + str(path)[len(path.drive):])
    if not unc.exists():
        pytest.skip(f"no administrative share reaches {path.drive}")

    answer, _seconds = timed_open(unc)

    assert answer == ["known-tree"]
