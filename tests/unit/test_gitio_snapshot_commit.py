"""gitio snapshots the working tree as a commit and leaves the checkout alone.

`crapkit step-coverage` measures the bytes a step left on disk while an agent
or a user is still in the middle of an edit. So the snapshot writes the
working tree into a commit whose parent is HEAD, and HEAD, the index, refs,
the reflog, the stash and the working tree read the same afterwards.
`tree_blobs` answers the blob id a tree holds for each path: the delivery rule
records those ids as the bytes it measured.

Real git processes on real repositories: what the snapshot must not move is
git's own state, so only git can say whether it moved.
"""
from __future__ import annotations

import hashlib
import os
import subprocess
import threading
from pathlib import Path

import pytest
from hang_guard import HANG_SECONDS
from name_bytes import stores_any_byte

from crapkit.diffparse import changed_ranges
from crapkit.errors import GitError
from crapkit.gitio import StepSnapshot, snapshot_commit, snapshot_patch, tree_blobs
from crapkit.lane_sources import record


def _git_bytes(repo: Path, *args: str, stdin: bytes | None = None) -> bytes:
    return subprocess.run(["git", "-c", "protocol.file.allow=always", *args], cwd=repo,
                          input=stdin, capture_output=True, timeout=HANG_SECONDS,
                          check=True).stdout


def _git(repo: Path, *args: str) -> str:
    return _git_bytes(repo, *args).decode("utf-8", "surrogateescape")


def _repo(root: Path, files: dict[str, bytes]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "core.autocrlf", "false")
    _git(root, "config", "user.name", "snapshot test")
    _git(root, "config", "user.email", "snapshot@example.test")
    _write(root, files)
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "init")
    return root


def _write(root: Path, files: dict[str, bytes]) -> None:
    for rel, data in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(data)


def _tree(repo: Path, tree: str) -> dict[bytes, tuple[str, str]]:
    """path bytes -> (mode, object id) for every entry of `tree`, from the top."""
    entries = {}
    for record_ in _git_bytes(repo, "ls-tree", "-r", "-z", "--full-tree", tree).split(b"\0"):
        if record_:
            meta, _, path = record_.partition(b"\t")
            mode, _, oid = meta.decode().split(" ")
            entries[path] = (mode, oid)
    return entries


def _blob(repo: Path, data: bytes) -> str:
    return _git(repo, "hash-object", "--stdin").strip() if not data else \
        _git_bytes(repo, "hash-object", "--stdin", stdin=data).decode().strip()


def _state(repo: Path) -> dict[str, bytes]:
    """Everything the snapshot promises to leave as it was."""
    index = Path(_git(repo, "rev-parse", "--path-format=absolute", "--git-path", "index").strip())
    return {
        "index": hashlib.sha256(index.read_bytes()).digest(),
        "head": _git_bytes(repo, "rev-parse", "HEAD"),
        "refs": _git_bytes(repo, "for-each-ref"),
        "stash": _git_bytes(repo, "stash", "list"),
        "reflog": _git_bytes(repo, "reflog", "-1"),
        "status": _git_bytes(repo, "status", "--porcelain=v2", "-z", "--ignored"),
    }


# A whole second well in the past, for a file and the index to share.
_STAMP = 1_700_000_000


def _edit_in_the_index_second(repo: Path, rel: str, staged: bytes, disk: bytes) -> None:
    """Stage `staged` at `rel`, then leave `disk`, the same size, on disk, the
    file and the index both stamped with one second. git reads that entry as
    racily clean and finds the edit only by comparing the content; a copy of
    the index stamped later would read it as clean by its stat alone."""
    assert len(staged) == len(disk)
    _git(repo, "config", "core.checkStat", "minimal")  # mtime seconds and size, on every OS
    _write(repo, {rel: staged})
    os.utime(repo / rel, (_STAMP, _STAMP))
    _git(repo, "add", "--", rel)
    _write(repo, {rel: disk})
    os.utime(repo / rel, (_STAMP, _STAMP))
    index = Path(_git(repo, "rev-parse", "--path-format=absolute", "--git-path", "index").strip())
    os.utime(index, (_STAMP, _STAMP))


def _utf16(text: str) -> bytes:
    return "\ufeff".encode("utf-16-le") + text.encode("utf-16-le")


def _private_files(root: Path) -> list[str]:
    folder = root / ".crapkit"
    return sorted(path.name for path in folder.iterdir()) if folder.is_dir() else []


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    return _repo(tmp_path / "repo", {
        "src/a.py": b"a = 1\nb = 2\nc = 3\n",
        "src/gone.py": b"gone = 1\n",
        "src/old.py": b"moved = 1\n",
        "tools/run.sh": b"echo run\n",
        ".gitignore": b"*.log\n",
    })


# --- the contract: nothing the user sees moves ----------------------------------------


def test_a_snapshot_leaves_head_index_refs_reflog_stash_and_status_as_they_were(repo):
    _write(repo, {"src/a.py": b"stashed\n"})
    _git(repo, "stash", "-q")
    _write(repo, {"src/a.py": b"a = 1\nb = 20\nc = 3\nd = 4\n", "src/new.py": b"new = 1\n",
                  "build.log": b"ignored\n"})
    _git(repo, "add", "src/new.py")
    before = _state(repo)

    snap = snapshot_commit(repo)

    assert _state(repo) == before
    assert _git(repo, "for-each-ref", "--contains", snap.commit) == ""
    assert isinstance(snap, StepSnapshot)
    assert snap.parent == before["head"].decode().strip()
    assert _git(repo, "rev-parse", f"{snap.commit}^{{tree}}").strip() == snap.tree
    assert _git(repo, "rev-parse", f"{snap.commit}^").strip() == snap.parent


def test_the_private_index_is_gone_after_a_normal_return(repo):
    (repo / ".crapkit").mkdir()
    (repo / ".crapkit" / "kept.txt").write_bytes(b"kept\n")

    snapshot_commit(repo)

    assert _private_files(repo) == ["kept.txt"]


def test_the_private_index_is_gone_after_a_git_error(repo):
    index = Path(_git(repo, "rev-parse", "--path-format=absolute", "--git-path", "index").strip())
    index.write_bytes(b"not an index")

    with pytest.raises(GitError):
        snapshot_commit(repo)

    assert _private_files(repo) == []


def test_an_unborn_head_raises_no_commit_yet(tmp_path):
    root = tmp_path / "empty"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    (root / "a.py").write_bytes(b"a = 1\n")

    with pytest.raises(GitError, match="no commit yet"):
        snapshot_commit(root)

    assert _private_files(root) == []


def test_the_snapshot_patch_gives_each_changed_paths_added_and_changed_lines(repo):
    _write(repo, {"src/a.py": b"a = 1\nb = 20\nc = 3\nd = 4\n", "src/new.py": b"x = 1\ny = 2\n"})

    snap = snapshot_commit(repo)

    assert changed_ranges(snapshot_patch(repo, snap)) == {"src/a.py": [(2, 2), (4, 4)],
                                                          "src/new.py": [(1, 2)]}


@pytest.mark.parametrize("after", ["kept", "edited", "deleted"])
def test_a_utf16_files_patch_lines_come_from_the_snapshot_not_the_disk(tmp_path, after):
    # U+4E0A holds a 0A byte in UTF-16, so git's line 5 is the text's line 4
    root = _repo(tmp_path / "utf16", {"a.ts": _utf16("class A {\n  s = '\u4e0a';\n  x = 1;\n}\n")})
    _write(root, {"a.ts": _utf16("class A {\n  s = '\u4e0a';\n  x = 1;\n  y = 2;\n}\n")})
    snap = snapshot_commit(root)
    if after == "edited":
        _write(root, {"a.ts": _utf16("class A {\n  s = 'a';\n  x = 1;\n  y = 2;\n}\n")})
    elif after == "deleted":
        (root / "a.ts").unlink()

    assert changed_ranges(snapshot_patch(root, snap)) == {"a.ts": [(4, 4)]}


def test_the_docstrings_state_what_the_snapshot_leaves_alone():
    for function in (snapshot_commit, tree_blobs):
        text = " ".join(function.__doc__.split())
        for word in ("HEAD", "the index", "refs", "the reflog", "the stash", "the working tree"):
            assert word in text, (function.__name__, word)


# --- what goes in ----------------------------------------------------------------------


def test_an_edited_tracked_file_goes_in(repo):
    _write(repo, {"src/a.py": b"edited\n"})

    snap = snapshot_commit(repo)

    assert _tree(repo, snap.tree)[b"src/a.py"][1] == _blob(repo, b"edited\n")
    assert snap.changed == ("src/a.py",)


def test_a_same_size_edit_in_the_second_the_index_was_written_goes_in(repo):
    _edit_in_the_index_second(repo, "src/a.py", b"a = 1\nb = 2\nc = 3\n", b"a = 1\nb = 9\nc = 3\n")

    snap = snapshot_commit(repo)

    assert _tree(repo, snap.tree)[b"src/a.py"][1] == _blob(repo, b"a = 1\nb = 9\nc = 3\n")
    assert snap.changed == ("src/a.py",)
    assert _git(repo, "diff", "--name-only") == "src/a.py\n"  # git's own read agrees


def test_a_deleted_file_goes_in(repo):
    (repo / "src/gone.py").unlink()

    snap = snapshot_commit(repo)

    assert b"src/gone.py" not in _tree(repo, snap.tree)
    assert snap.changed == ("src/gone.py",)


def test_a_rename_goes_in(repo):
    (repo / "src/old.py").rename(repo / "src/renamed.py")

    snap = snapshot_commit(repo)
    tree = _tree(repo, snap.tree)

    assert tree[b"src/renamed.py"][1] == _blob(repo, b"moved = 1\n")
    assert b"src/old.py" not in tree
    assert snap.changed == ("src/old.py", "src/renamed.py")


def test_an_untracked_file_goes_in(repo):
    _write(repo, {"src/fresh.py": b"fresh = 1\n"})

    snap = snapshot_commit(repo)

    assert _tree(repo, snap.tree)[b"src/fresh.py"][1] == _blob(repo, b"fresh = 1\n")
    assert snap.changed == ("src/fresh.py",)


def test_an_exec_bit_change_goes_in(repo):
    os.chmod(repo / "tools/run.sh", 0o755)
    _git(repo, "update-index", "--chmod=+x", "tools/run.sh")  # Windows keeps the bit in the index alone

    snap = snapshot_commit(repo)

    assert _tree(repo, snap.tree)[b"tools/run.sh"][0] == "100755"
    assert snap.changed == ("tools/run.sh",)


def test_an_ignored_file_stays_out(repo):
    _write(repo, {"build.log": b"ignored\n"})

    snap = snapshot_commit(repo)

    assert snap.tree == _git(repo, "rev-parse", "HEAD^{tree}").strip()
    assert snap.changed == ()


def test_crapkit_state_gitignore_does_not_cover_stays_out(repo):
    _write(repo, {".crapkit/cov/py.json": b"{}\n"})
    assert "?? .crapkit/" in _git(repo, "status", "--porcelain")

    snap = snapshot_commit(repo)

    assert snap.tree == _git(repo, "rev-parse", "HEAD^{tree}").strip()
    assert snap.changed == ()


@pytest.mark.parametrize("member", ["", "app/"], ids=["at-the-top", "below-the-top"])
def test_crapkit_state_gitignore_covers_stays_out_and_the_step_goes_in(tmp_path, member):
    """init gitignores `.crapkit/`, so this is every initialized repo: git add
    refuses an exclude pathspec that spells an ignored directory."""
    top = _repo(tmp_path / "repo", {".gitignore": b".crapkit/\n", f"{member}x.py": b"x = 1\n"})
    _write(top, {f"{member}x.py": b"x = 2\n", f"{member}.crapkit/cov/py.json": b"{}\n"})
    assert "!! " + f"{member}.crapkit/" in _git(top, "status", "--porcelain", "--ignored")

    snap = snapshot_commit(top / member)

    assert _tree(top, snap.tree)[f"{member}x.py".encode()][1] == _blob(top, b"x = 2\n")
    assert not [path for path in _tree(top, snap.tree) if b".crapkit" in path]
    assert snap.changed == ("x.py",)


def test_a_detached_head_is_the_parent(repo):
    _git(repo, "checkout", "-q", "--detach")
    _write(repo, {"src/a.py": b"detached\n"})
    head = _git(repo, "rev-parse", "HEAD").strip()

    snap = snapshot_commit(repo)

    assert snap.parent == head
    assert _git(repo, "rev-parse", "HEAD").strip() == head
    assert _git(repo, "status", "--porcelain").startswith(" M src/a.py")


def test_a_linked_worktree_snapshots_its_own_tree_and_index(repo, tmp_path):
    linked = tmp_path / "linked"
    _git(repo, "worktree", "add", "-q", "--detach", str(linked))
    _write(linked, {"src/a.py": b"in the linked tree\n"})
    main_before, linked_before = _state(repo), _state(linked)

    snap = snapshot_commit(linked)

    assert _tree(repo, snap.tree)[b"src/a.py"][1] == _blob(repo, b"in the linked tree\n")
    assert (_state(repo), _state(linked)) == (main_before, linked_before)
    assert snap.changed == ("src/a.py",)


def test_a_config_root_below_the_git_top_names_paths_from_the_root(tmp_path):
    top = _repo(tmp_path / "mono", {"app/core/x.py": b"x = 1\n", "other/y.py": b"y = 1\n"})
    member = top / "app"
    _write(top, {"app/core/x.py": b"x = 2\n", "other/y.py": b"y = 2\n",
                 "app/.crapkit/state.json": b"{}\n"})

    snap = snapshot_commit(member)
    tree = _tree(top, snap.tree)

    assert tree[b"app/core/x.py"][1] == _blob(top, b"x = 2\n")
    assert tree[b"other/y.py"][1] == _blob(top, b"y = 2\n")
    assert b"app/.crapkit/state.json" not in tree
    assert snap.changed == ("core/x.py",)
    assert tree_blobs(member, snap.tree, ["core/x.py"]) == {"core/x.py": _blob(top, b"x = 2\n")}
    assert changed_ranges(snapshot_patch(member, snap)) == {"core/x.py": [(1, 1)]}


def test_a_path_with_a_space(repo):
    _write(repo, {"src/with space.py": b"s = 1\n"})

    snap = snapshot_commit(repo)

    assert snap.changed == ("src/with space.py",)
    assert tree_blobs(repo, snap.tree, ["src/with space.py"]) == {
        "src/with space.py": _blob(repo, b"s = 1\n")}


def test_a_path_starting_with_a_dash(repo):
    _write(repo, {"-dash.py": b"d = 1\n"})

    snap = snapshot_commit(repo)

    assert snap.changed == ("-dash.py",)
    assert tree_blobs(repo, snap.tree, ["-dash.py"]) == {"-dash.py": _blob(repo, b"d = 1\n")}


def test_a_submodule_gitlink_is_its_checked_out_commit(repo, tmp_path):
    library = _repo(tmp_path / "library", {"lib.py": b"lib = 1\n"})
    _git(repo, "submodule", "add", "-q", str(library), "vendor/lib")
    _git(repo, "commit", "-q", "-m", "submodule")
    sub = repo / "vendor/lib"
    _git(sub, "config", "user.name", "t")
    _git(sub, "config", "user.email", "t@t")
    _write(sub, {"lib.py": b"lib = 2\n"})
    _git(sub, "commit", "-q", "-am", "moved")

    snap = snapshot_commit(repo)

    checked_out = _git(sub, "rev-parse", "HEAD").strip()
    assert _tree(repo, snap.tree)[b"vendor/lib"] == ("160000", checked_out)
    assert snap.changed == ("vendor/lib",)
    assert tree_blobs(repo, snap.tree, ["vendor/lib", "vendor/lib/lib.py"]) == {}


def test_a_skip_worktree_file_keeps_its_index_id(repo):
    _git(repo, "update-index", "--skip-worktree", "src/a.py")
    _write(repo, {"src/a.py": b"hidden edit\n"})
    index_id = _git(repo, "ls-files", "-s", "src/a.py").split()[1]

    snap = snapshot_commit(repo)

    assert _tree(repo, snap.tree)[b"src/a.py"][1] == index_id
    assert snap.changed == ()


def test_the_disk_bytes_win_over_a_staged_version(repo):
    _edit_in_the_index_second(repo, "src/a.py", b"staged!\n", b"ondisk!\n")

    snap = snapshot_commit(repo)

    assert tree_blobs(repo, snap.tree, ["src/a.py"]) == {"src/a.py": _blob(repo, b"ondisk!\n")}
    assert _git(repo, "diff", "--cached", "--name-only").strip() == "src/a.py"


def test_no_identity_and_signing_on_neither_block_nor_start_gpg(repo, tmp_path, monkeypatch):
    empty = tmp_path / "empty.gitconfig"
    empty.write_bytes(b"")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for name in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL",
                 "EMAIL"):
        monkeypatch.delenv(name, raising=False)
    _git(repo, "config", "--unset", "user.name")
    _git(repo, "config", "--unset", "user.email")
    _git(repo, "config", "user.useConfigOnly", "true")
    _git(repo, "config", "commit.gpgSign", "true")
    _git(repo, "config", "gpg.program", str(tmp_path / "no-such-gpg"))  # started, it fails the commit
    _write(repo, {"src/a.py": b"unsigned\n"})

    snap = snapshot_commit(repo)

    raw = _git(repo, "cat-file", "commit", snap.commit)
    assert "gpgsig" not in raw
    head_date = _git(repo, "log", "-1", "--format=%cd", "--date=raw", "HEAD").strip()
    assert f"committer crapkit <crapkit@localhost> {head_date}" in raw


@pytest.mark.skipif(not stores_any_byte(), reason="this file system stores no name that is not UTF-8")
def test_a_name_that_is_not_utf8_survives_the_round_trip(repo):
    name = os.fsdecode(b"src/caf\xe9.py")
    with open(os.fsencode(repo / "src") + b"/caf\xe9.py", "wb") as handle:
        handle.write(b"cafe = 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "latin-1 name")
    with open(os.fsencode(repo / "src") + b"/caf\xe9.py", "wb") as handle:
        handle.write(b"cafe = 2\n")

    snap = snapshot_commit(repo)

    listed = set(_git_bytes(repo, "ls-files", "-z").split(b"\0")) - {b""}
    assert set(_tree(repo, snap.tree)) == listed
    assert snap.changed == (name,)
    assert tree_blobs(repo, snap.tree, [name]) == {name: _blob(repo, b"cafe = 2\n")}


def test_the_same_working_tree_gives_the_same_tree_twice(repo):
    _write(repo, {"src/a.py": b"twice\n", "src/fresh.py": b"fresh\n"})

    first, second = snapshot_commit(repo), snapshot_commit(repo)

    assert first.tree == second.tree
    assert first.changed == second.changed


def test_concurrent_snapshots_use_their_own_index_and_see_none_of_the_others(repo):
    _write(repo, {"src/a.py": b"concurrent\n", "src/fresh.py": b"fresh\n"})
    alone = snapshot_commit(repo)
    trees: list[str] = []
    errors: list[BaseException] = []

    def take() -> None:
        try:
            trees.append(snapshot_commit(repo).tree)
        except BaseException as exc:  # a thread's failure must reach the assert
            errors.append(exc)

    threads = [threading.Thread(target=take) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(HANG_SECONDS)

    assert errors == []
    assert trees == [alone.tree] * 4
    assert not any(path.startswith(b".crapkit") for path in _tree(repo, alone.tree))
    assert _private_files(repo) == []


# --- tree_blobs ------------------------------------------------------------------------


def test_tree_blobs_leaves_out_a_missing_path_and_a_directory(repo):
    snap = snapshot_commit(repo)

    assert tree_blobs(repo, snap.tree, ["src/a.py", "src", "src/nope.py"]) == {
        "src/a.py": _blob(repo, b"a = 1\nb = 2\nc = 3\n")}
    assert tree_blobs(repo, snap.tree, []) == {}


def test_tree_blobs_reads_a_name_holding_a_line_break_one_path_at_a_time(repo):
    blob = _blob(repo, b"odd\n")
    _git_bytes(repo, "hash-object", "-w", "--stdin", stdin=b"odd\n")
    src = _git(repo, "rev-parse", "HEAD:src").strip()
    entries = [f"100644 blob {blob}\ta\nb.py", f"100644 blob {blob}\tplain.py", f"040000 tree {src}\tc\rd"]
    tree = _git_bytes(repo, "mktree", "-z", stdin="".join(f"{entry}\x00" for entry in entries).encode())
    tree = tree.decode().strip()

    assert tree_blobs(repo, tree, ["a\nb.py", "plain.py", "c\rd", "gone\n.py"]) == {
        "a\nb.py": blob, "plain.py": blob}


def test_tree_blobs_refuses_an_object_that_is_not_a_tree(repo):
    head = _git(repo, "rev-parse", "HEAD:src/a.py").strip()

    with pytest.raises(GitError, match="no tree"):
        tree_blobs(repo, head, ["src/a.py"])


# --- accuracy: the three content checks agree --------------------------------------------


def test_under_autocrlf_tree_blobs_record_and_hash_object_agree(tmp_path):
    root = _repo(tmp_path / "crlf", {"src/a.py": b"a = 1\n", "src/b.py": b"b = 1\n"})
    _git(root, "config", "core.autocrlf", "true")
    _write(root, {"src/a.py": b"a = 2\r\nb = 3\r\n", "src/new.py": b"n = 1\r\n"})
    (root / "src/b.py").unlink()

    snap = snapshot_commit(root)
    present = [path for path in snap.changed if (root / path).is_file()]

    assert snap.changed == ("src/a.py", "src/b.py", "src/new.py")
    hashed = {path: _git_bytes(root, "hash-object", f"--path={path}", "--stdin",
                               stdin=(root / path).read_bytes()).decode().strip() for path in present}
    assert tree_blobs(root, snap.tree, snap.changed) == record(root, present) == hashed
    assert hashed["src/a.py"] == _blob(root, b"a = 2\nb = 3\n")
