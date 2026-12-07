"""gitio answers the git questions claude-hook asks, through its one spawn.

`status_entries` is the Bash fallback's read of the working tree, `is_tracked`
tells an untracked file from an unchanged one when a diff comes back empty, and
`head_resolves` says whether a failed diff had a commit to diff against. Real
git, each repo made byte for byte by raw_git.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from crapkit import gitio
from crapkit.errors import GitError
from crapkit.gitpaths import readable
from name_bytes import ANY_BYTE_NAMES
from raw_git import checkout, commit, git, repository

POSIX = pytest.mark.skipif(os.name == "nt", reason="`*` and `\\` are not file name characters on NTFS")
LINES = b"".join(b"line_%d = %d\n" % (i, i) for i in range(20))


def _committed(root: Path, files: dict[bytes, bytes]) -> Path:
    repository(root)
    commit(root, files=files)
    checkout(root)
    return root


def _write(root: Path, rel: str, body: bytes = b"x = 1\n") -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)


# --- status_entries ------------------------------------------------------------

def _renamed(root: Path) -> None:
    git(root, "mv", "a.py", "b.py")


def _renamed_in_worktree(root: Path) -> None:
    """The index still holds a.py; the intent-to-add b.py puts the rename in
    the Y column: ` R b.py\\0a.py\\0`."""
    (root / "a.py").rename(root / "b.py")
    git(root, "add", "-N", "b.py")


def _copied(root: Path) -> None:
    """git status reports a copy when status.renames says copies and the
    source changed in the same set."""
    git(root, "config", "status.renames", "copies")
    _write(root, "c.py", LINES)
    _write(root, "a.py", LINES + b"extra = 1\n")
    git(root, "add", "-A")


def _deleted(root: Path) -> None:
    git(root, "rm", "-q", "a.py")
    (root / "keep.py").unlink()


def _new_directory(root: Path) -> None:
    _write(root, "pkg/a.py")
    _write(root, "pkg/sub/b.py")


STATUS_ROWS = {
    "rename": (_renamed, [("R ", "b.py")]),
    "worktree-rename": (_renamed_in_worktree, [(" R", "b.py")]),
    "copy": (_copied, [("M ", "a.py"), ("C ", "c.py")]),
    "non-ascii": (lambda root: _write(root, "src/café/李.py"), [("??", "src/café/李.py")]),
    "new-directory": (_new_directory, [("??", "pkg/a.py"), ("??", "pkg/sub/b.py")]),
    "deletion": (_deleted, [("D ", "a.py"), (" D", "keep.py")]),
    "untracked": (lambda root: _write(root, "new.py"), [("??", "new.py")]),
}


@pytest.mark.parametrize("row", sorted(STATUS_ROWS))
def test_each_record_names_one_changed_file(row, tmp_path):
    """A rename or copy record carries its old path in a second field: read
    whole, the old path never shows up as a record of its own."""
    root = _committed(tmp_path / "repo", {b"a.py": LINES, b"keep.py": b"k = 1\n"})
    change, expected = STATUS_ROWS[row]
    change(root)

    assert gitio.status_entries(root) == expected


def test_records_name_paths_from_the_worktree_top_whatever_directory_asks(tmp_path):
    root = _committed(tmp_path / "repo", {b"a.py": LINES})
    _write(root, "calc/deep/new.py")

    assert gitio.status_entries(root / "calc" / "deep") == [("??", "calc/deep/new.py")]


@ANY_BYTE_NAMES
def test_a_name_that_is_not_utf8_keeps_its_bytes(tmp_path):
    """The hook's claimed-name check reads these bytes: U+FFFD would name no
    file on disk and pass a breach in silence."""
    root = _committed(tmp_path / "repo", {b"a.py": LINES})
    (Path(os.fsdecode(os.fsencode(root) + b"/caf\xe9.py"))).write_bytes(b"x = 1\n")

    ((status, path),) = gitio.status_entries(root)

    assert (status, os.fsencode(path), readable(path)) == ("??", b"caf\xe9.py", False)


def _corrupt(root: Path) -> Path:
    (root / ".git" / "index").write_bytes(b"DIRC garbage")
    return root


def test_a_corrupt_index_raises_with_gits_words(tmp_path):
    root = _corrupt(_committed(tmp_path / "repo", {b"a.py": LINES}))

    with pytest.raises(GitError, match=r"status --porcelain -z -uall failed in .*: (fatal|error): .*index"):
        gitio.status_entries(root)


# --- is_tracked ------------------------------------------------------------------

TRACKED = pytest.mark.parametrize("tracked, new", [
    ("src/a/mod.py", "src/[ab]/mod.py"),
    pytest.param("src/x/mod.py", "src/*/mod.py", marks=POSIX),
    pytest.param("src/weird.py", "src/we\\ird.py", marks=POSIX),
], ids=["brackets", "star", "backslash"])


@TRACKED
def test_a_name_git_would_read_as_a_pattern_names_one_file(tracked, new, tmp_path):
    root = _committed(tmp_path / "repo", {tracked.encode(): b"x = 1\n"})
    _write(root, new)

    assert (gitio.is_tracked(root, tracked), gitio.is_tracked(root, new)) == (True, False)


def test_a_corrupt_index_never_reads_as_untracked(tmp_path):
    root = _corrupt(_committed(tmp_path / "repo", {b"a.py": LINES}))

    with pytest.raises(GitError, match=r"ls-files -z -- a\.py failed in .*: (fatal|error): .*index"):
        gitio.is_tracked(root, "a.py")


# --- head_resolves ---------------------------------------------------------------

@pytest.fixture()
def started(monkeypatch) -> list:
    """The argv of each process started from here."""
    argvs = []

    class Recorded(subprocess.Popen):
        def __init__(self, args, *rest, **kwargs):
            argvs.append(args)
            super().__init__(args, *rest, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", Recorded)
    return argvs


def test_an_unborn_head_is_read_off_the_refs_with_no_spawn(tmp_path, started):
    root = repository(tmp_path / "repo")
    _write(root, "a.py")
    git(root, "add", "-A")
    started.clear()

    assert (gitio.head_resolves(root), started) == (False, [])


def test_a_committed_head_is_read_off_the_refs_with_no_spawn(tmp_path, started):
    root = _committed(tmp_path / "repo", {b"a.py": LINES})
    started.clear()

    assert (gitio.head_resolves(root), started) == (True, [])


def test_a_branch_the_refs_cannot_place_is_asked_of_git(tmp_path, started):
    """A loose ref holding a symref is not a commit name, and its file is
    there, so the refs prove nothing either way."""
    root = _committed(tmp_path / "repo", {b"a.py": LINES})
    git(root, "symbolic-ref", "refs/heads/alias", "refs/heads/main")
    git(root, "symbolic-ref", "HEAD", "refs/heads/alias")
    started.clear()

    assert gitio.head_resolves(root) is True
    assert [argv[1:] for argv in started] == [["rev-parse", "--verify", "--quiet", "HEAD"]]


def test_packed_refs_holding_a_name_that_is_not_utf8_never_prove_an_unborn_head(tmp_path, started):
    """`git pack-refs` moves the branch into packed-refs beside a tag whose
    name is not UTF-8. The branch's line is still there, so git is asked
    rather than the commit read as missing."""
    root = _committed(tmp_path / "repo", {b"a.py": LINES})
    sha = git(root, "rev-parse", "HEAD").strip()
    git(root, "pack-refs", "--all")
    with open(root / ".git" / "packed-refs", "ab") as packed:
        packed.write(sha + b" refs/tags/caf\xe9\n")
    started.clear()

    assert gitio.head_resolves(root) is True
    assert [argv[1:] for argv in started] == [["rev-parse", "--verify", "--quiet", "HEAD"]]


def test_a_packed_refs_that_cannot_be_opened_is_asked_of_git(tmp_path, started):
    """A packed-refs that is there and cannot be read may hold the branch, so
    it proves nothing either way."""
    root = repository(tmp_path / "repo")
    (root / ".git" / "packed-refs").mkdir()
    started.clear()

    assert gitio.head_resolves(root) is False
    assert [argv[1:] for argv in started] == [["rev-parse", "--verify", "--quiet", "HEAD"]]


def _reftable_by_hand(root: Path) -> bool:
    """What a reftable repository shows a reader of ref files: HEAD names
    `refs/heads/.invalid` and a `reftable` directory sits beside it. With no
    `extensions.refStorage`, every git reads the files format and finds no
    commit."""
    repository(root)
    (root / ".git" / "HEAD").write_bytes(b"ref: refs/heads/.invalid\n")
    (root / ".git" / "reftable").mkdir()
    return False


def _reftable_by_git(root: Path) -> bool:
    """A reftable repository with one commit on main."""
    made = subprocess.run(["git", "init", "-q", "--ref-format=reftable", str(root)], capture_output=True)
    if made.returncode:
        pytest.skip("git before 2.45 cannot make a reftable repository")
    git(root, "symbolic-ref", "HEAD", "refs/heads/main")
    commit(root)
    return True


@pytest.mark.parametrize("layout", [_reftable_by_hand, _reftable_by_git], ids=["by-hand", "git-init"])
def test_a_reftable_repository_is_asked_of_git(layout, tmp_path, started):
    """A reftable repository keeps its refs in tables, so no ref file and no
    packed-refs line for HEAD's branch proves nothing: git answers."""
    has_commit = layout(tmp_path / "repo")
    started.clear()

    assert gitio.head_resolves(tmp_path / "repo") is has_commit
    assert [argv[1:] for argv in started] == [["rev-parse", "--verify", "--quiet", "HEAD"]]


def test_a_directory_no_repository_holds_has_no_head(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    (tmp_path / "plain").mkdir()

    assert gitio.head_resolves(tmp_path / "plain") is False
