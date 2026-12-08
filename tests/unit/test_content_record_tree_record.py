"""Content record over a snapshot tree: `lane_sources.tree_record`.

Checks `lane_sources.tree_record(root, tree, paths)` against `lane_sources.record`
over the same bytes on disk and against git's own content oracle
(`git hash-object --path` and `git rev-parse <tree>:<path>`), covering CRLF under
`core.autocrlf=true`, an expanded `$Id$` ident file, and a submodule.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from crapkit import gitio, lane_sources
from crapkit.errors import GitError


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t",
         "-c", "commit.gpgsign=false", "-c", "protocol.file.allow=always", *args],
        cwd=root, check=True, capture_output=True, text=True,
    ).stdout


def _git_bytes(root: Path, *args: str, stdin: bytes | None = None) -> bytes:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t",
         "-c", "commit.gpgsign=false", *args],
        cwd=root, input=stdin, check=True, capture_output=True,
    ).stdout


def _repo(root: Path, files: dict[str, bytes], gitcfg: dict[str, str] | None = None) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q", "-b", "main")
    for key, value in (gitcfg or {}).items():
        _git(root, "config", key, value)
    for rel, body in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(body)
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "init")
    return root


def _hash_object_oracle(root: Path, paths: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for rel in paths:
        target = root / rel
        if target.is_file():
            oid = _git_bytes(root, "hash-object", f"--path={rel}", "--stdin",
                             stdin=target.read_bytes()).decode("utf-8").strip()
            out[rel] = oid
    return out


def _rev_parse_oracle(root: Path, tree: str, paths: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for rel in paths:
        res = subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", f"{tree}:{rel}"],
            cwd=root, capture_output=True, text=True,
        )
        if res.returncode == 0:
            oid = res.stdout.strip()
            kind = _git(root, "cat-file", "-t", oid).strip()
            if kind == "blob":
                out[rel] = oid
    return out


def test_tree_record_matches_record_and_git_oracle_under_autocrlf(tmp_path):
    root = _repo(tmp_path / "crlf", {"src/a.py": b"a = 1\n", "src/b.py": b"b = 1\n"},
                 {"core.autocrlf": "true"})
    (root / "src/a.py").write_bytes(b"a = 2\r\nb = 3\r\n")
    (root / "src/new.py").write_bytes(b"n = 1\r\n")
    (root / "src/b.py").unlink()

    snap = gitio.snapshot_commit(root)
    paths = list(snap.changed)

    got = lane_sources.tree_record(root, snap.tree, paths)
    assert got == lane_sources.record(root, paths)
    assert got == _hash_object_oracle(root, paths)
    assert got == _rev_parse_oracle(root, snap.tree, paths)


def test_tree_record_matches_record_for_expanded_ident_file(tmp_path):
    root = _repo(tmp_path / "ident", {
        ".gitattributes": b"*.py ident\n",
        "src/a.py": b"# $Id$\nx = 1\n",
    })
    (root / "src/a.py").unlink()
    _git(root, "checkout", "--", "src/a.py")
    assert b"$Id: " in (root / "src/a.py").read_bytes()

    (root / "src/a.py").write_bytes((root / "src/a.py").read_bytes() + b"y = 2\n")
    snap = gitio.snapshot_commit(root)

    got = lane_sources.tree_record(root, snap.tree, ["src/a.py"])
    assert got == lane_sources.record(root, ["src/a.py"])
    assert got == _hash_object_oracle(root, ["src/a.py"])
    assert got == _rev_parse_oracle(root, snap.tree, ["src/a.py"])


def test_tree_record_matches_record_for_a_changed_submodule_and_regular_file(tmp_path):
    lib = _repo(tmp_path / "library", {"lib.py": b"v = 1\n"})
    root = _repo(tmp_path / "super", {"src/a.py": b"a = 1\n"})
    _git(root, "submodule", "add", "-q", str(lib), "vendor/lib")
    _git(root, "commit", "-qm", "add submodule")

    sub = root / "vendor/lib"
    (sub / "lib.py").write_bytes(b"v = 2\n")
    _git(sub, "commit", "-qam", "bump submodule")
    (root / "src/a.py").write_bytes(b"a = 2\n")

    snap = gitio.snapshot_commit(root)
    paths = list(snap.changed)
    assert set(paths) == {"src/a.py", "vendor/lib"}

    got = lane_sources.tree_record(root, snap.tree, paths)
    assert got == lane_sources.record(root, paths)
    assert got == _hash_object_oracle(root, paths)


def test_tree_record_leaves_out_missing_paths_and_refuses_non_tree(tmp_path):
    root = _repo(tmp_path / "edge", {"src/a.py": b"a = 1\n"})
    snap = gitio.snapshot_commit(root)

    assert lane_sources.tree_record(root, snap.tree, ["src/a.py", "src", "src/missing.py"]) == {
        "src/a.py": _rev_parse_oracle(root, snap.tree, ["src/a.py"])["src/a.py"],
    }
    assert lane_sources.tree_record(root, snap.tree, []) == {}

    blob = _git(root, "rev-parse", "HEAD:src/a.py").strip()
    with pytest.raises(GitError):
        lane_sources.tree_record(root, blob, ["src/a.py"])
