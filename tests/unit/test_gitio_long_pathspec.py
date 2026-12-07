"""Git reads that name many paths read the whole index once the list passes a bound.

Windows refuses a command line over 32,767 characters with WinError 206, which
Python raises as FileNotFoundError, and every git start read that as a missing
git. `ls-files` asked for the index blob of each file `git status` called
modified with all of their paths on one command line, so a tree with a few
hundred edited files at long paths stopped status_names and worktree_changes
with `git executable not found`.
"""
import subprocess
import sys
from itertools import chain
from pathlib import Path

import pytest

from crapkit import gitio, watch
from crapkit.errors import GitError
from hang_guard import HANG_SECONDS

# 400 paths of 100 characters each: 40,000 characters, past Windows' limit.
PATHS = [f"pkg/{'m' * 89}_{n:03d}.py" for n in range(400)]
ASKED = PATHS[:350]
FEW = PATHS[:3]


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, capture_output=True, timeout=HANG_SECONDS, check=True)


@pytest.fixture(scope="module")
def repo(tmp_path_factory) -> Path:
    """Every file committed with diff's binary attribute, then edited in the worktree."""
    root = tmp_path_factory.mktemp("long")
    (root / "pkg").mkdir()
    (root / ".gitattributes").write_bytes(b"*.py binary\n")
    for path in PATHS:
        (root / path).write_bytes(b"x = 1\n")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-q", "-m", "init")
    for path in PATHS:
        (root / path).write_bytes(b"x = 22\n")
    return root


@pytest.fixture()
def argvs(monkeypatch) -> list[list[str]]:
    """The argv of each git process gitio runs to its end."""
    seen, real = [], subprocess.run

    def run(argv, **kwargs):
        seen.append(argv)
        return real(argv, **kwargs)

    monkeypatch.setattr(gitio.subprocess, "run", run)
    return seen


def test_hundreds_of_modified_files_at_long_paths_answer_every_file(repo):
    assert gitio.status_names(repo) == PATHS
    assert gitio.worktree_changes(repo) == PATHS


READS = {
    "index_blobs": lambda root, paths: gitio.index_blobs(root, paths),
    "binary_source_paths": lambda root, paths: gitio._binary_source_paths(root, (), tuple(paths)),
    "new_sides": lambda root, paths: gitio._new_sides(root, ("--cached",), tuple(paths)),
}


@pytest.mark.parametrize("read", READS.values(), ids=READS)
def test_a_long_list_reads_the_whole_index_and_answers_only_the_paths_asked(repo, argvs, read):
    assert sorted(read(repo, ASKED)) == ASKED
    assert not set(ASKED) & set(chain.from_iterable(argvs))


@pytest.mark.parametrize("read", READS.values(), ids=READS)
def test_a_short_list_still_names_its_paths_on_the_command_line(repo, argvs, read):
    assert sorted(read(repo, FEW)) == FEW
    assert ["--", *FEW] in [argv[-4:] for argv in argvs]


def test_a_directory_past_the_bound_still_answers_the_files_under_it(repo):
    many = ["pkg", *(f"gone/{'d' * 95}{n:03d}" for n in range(200))]

    assert sorted(gitio.index_blobs(repo, many)) == PATHS


def test_no_paths_reads_the_whole_index_as_before(repo, argvs):
    assert sorted(gitio.index_blobs(repo)) == [".gitattributes", *PATHS]
    assert argvs[-1][-2:] == ["-z", "--"]


def test_watch_takes_the_bound_from_gitio():
    assert watch.git_reach is gitio.git_reach


def _too_long() -> FileNotFoundError:
    error = FileNotFoundError(2, "The filename or extension is too long")
    error.winerror = 206
    return error


@pytest.mark.parametrize("error, said", [
    (_too_long(), "git command line too long: 2 paths"),
    (FileNotFoundError(2, "No such file or directory"), "git executable not found"),
])
def test_a_command_line_windows_refuses_is_not_a_missing_git(monkeypatch, error, said):
    def refuse(*args, **kwargs):
        raise error

    monkeypatch.setattr(gitio.subprocess, "run", refuse)
    monkeypatch.setattr(gitio.subprocess, "Popen", refuse)

    for start in (lambda: gitio.index_blobs(Path("repo"), ("a.py", "b.py")),
                  lambda: gitio.start_read(Path("repo"), "ls-files", "--", "a.py", "b.py")):
        with pytest.raises(GitError) as raised:
            start()
        assert str(raised.value) == said


@pytest.mark.skipif(sys.platform != "win32", reason="only Windows caps a command line at 32,767 characters")
def test_windows_own_refusal_names_the_path_count(repo):
    with pytest.raises(GitError, match=r"^git command line too long: 400 paths$"):
        gitio._git_paths(repo, "ls-files", "-z", "--", *PATHS)
