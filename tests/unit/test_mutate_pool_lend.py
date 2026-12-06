"""The mutate pool lends one worktree at a commit the caller names.

`crapkit step-coverage` runs a scope's tests outside the live checkout, at a
snapshot commit no ref points to. The lend takes the pool's first kept tree when
the pool's lock is free and a temporary tree when a mutate run holds it, and it
never shrinks the pool.

Real git and a real suite here: what is under test is which commit a tree holds
and which trees a lend leaves alone, and a fake add would hold any commit the
test asked for. Every test goes through `lend_tree` and `run_mutants`.
"""
import hashlib
import re
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from crapkit import mutate_pool
from crapkit.errors import ToolError
from crapkit.mutate import file_mutants
from crapkit.mutate_pool import MutantVerdict, lend_tree, pool_dir, recover_temporary, run_mutants
from hang_guard import HANG_SECONDS

SOURCE = "def enabled():\n    return True\n"
RUNNER = ("from pathlib import Path\nimport m\n"
          "Path('artifacts').mkdir(exist_ok=True)\n"
          "Path('artifacts/run.txt').write_text('residue')\n"
          "assert m.enabled()\n")


def git(repo: Path, *args: str, check: bool = True) -> str:
    res = subprocess.run(["git", *args], cwd=repo, check=check, capture_output=True,
                         text=True, encoding="utf-8")
    return res.stdout


def commit(repo: Path, message: str) -> str:
    git(repo, "add", "-A")
    git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD").strip()


def head_of(tree: Path) -> str:
    return git(tree, "rev-parse", "HEAD").strip()


def listed(repo: Path) -> list[Path]:
    return sorted(Path(ln[len("worktree "):]).resolve()
                  for ln in git(repo, "worktree", "list", "--porcelain").splitlines()
                  if ln.startswith("worktree "))


def contents(tree: Path) -> dict[str, bytes]:
    """Every file in the tree bar git's own admin pointer."""
    return {p.relative_to(tree).as_posix(): p.read_bytes()
            for p in sorted(tree.rglob("*")) if p.is_file() and p.name != ".git"}


def make_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "m.py").write_text(SOURCE, encoding="utf-8")
    (root / "runner.py").write_text(RUNNER, encoding="utf-8")
    (root / ".gitignore").write_text(".crapkit/\nartifacts/\n", encoding="utf-8")
    git(root, "init", "-q", "-b", "main")
    commit(root, "one")
    return root


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    return make_repo(tmp_path / "repo")


def cfg(workers: int):
    return SimpleNamespace(mutation_workers=workers, mutation_timeout_seconds=HANG_SECONDS,
                           mutation_command=f'"{sys.executable}" runner.py')


def mutants(count: int) -> list:
    """`count` copies of one mutant the runner kills: `return True` made false."""
    mutant = file_mutants(SOURCE, None, "python")[0]._replace(path="m.py")
    return [mutant] * count


def mutate(repo: Path, workers: int, report=lambda *a: None) -> list:
    return run_mutants(repo, cfg(workers), mutants(workers), report)


def pool_tree(repo: Path, index: int) -> Path:
    return pool_dir(repo) / f"w{index}"


# --- a lend takes w0 and nothing else ------------------------------------------

def test_a_lend_takes_w0_at_the_commit_and_leaves_the_rest_of_a_four_tree_pool_alone(repo):
    (repo / "fixture.txt").write_text("seeded into every worker", encoding="utf-8")
    assert mutate(repo, 4) == [MutantVerdict.KILLED] * 4
    kept = {i: contents(pool_tree(repo, i)) for i in (1, 2, 3)}
    assert all("artifacts/run.txt" in files for files in kept.values()), "the run left residue"
    (repo / "fixture.txt").unlink()
    (repo / "m.py").write_text("def enabled():\n    return 2\n", encoding="utf-8")
    later = commit(repo, "two")

    with lend_tree(repo, later) as tree:
        assert tree == pool_tree(repo, 0)
        assert head_of(tree) == later
        assert contents(tree) == {".gitignore": (repo / ".gitignore").read_bytes(),
                                  "m.py": (repo / "m.py").read_bytes(),
                                  "runner.py": (repo / "runner.py").read_bytes()}
        assert {i: contents(pool_tree(repo, i)) for i in (1, 2, 3)} == kept

    assert {i: contents(pool_tree(repo, i)) for i in (1, 2, 3)} == kept, "a lend never trims"
    assert tree.is_dir(), "the lent tree goes back to the pool"


def test_the_next_mutate_resets_the_tree_a_lend_left_dirty(repo):
    with lend_tree(repo, head_of(repo)) as tree:
        (tree / "m.py").write_text("def enabled():\n    return False\n", encoding="utf-8")
        (tree / "left.txt").write_text("residue", encoding="utf-8")

    assert mutate(repo, 1) == [MutantVerdict.KILLED]
    assert not (pool_tree(repo, 0) / "left.txt").exists()


# --- the pool is busy ----------------------------------------------------------

def test_a_lend_while_a_mutate_run_holds_the_pool_gets_a_temporary_tree(repo):
    head = head_of(repo)
    lent: list = []

    def lend_while_running(*_):
        with lend_tree(repo, head) as tree:
            lent.append((tree, head_of(tree), tree.is_dir()))

    assert mutate(repo, 1, lend_while_running) == [MutantVerdict.KILLED]

    [(tree, held, existed)] = lent
    assert (held, existed) == (head, True)
    assert pool_dir(repo) not in tree.parents
    assert repo / ".crapkit" / "mutate-tmp" in tree.parents
    assert not tree.exists()
    assert recover_temporary(repo, dry_run=True) == []
    assert listed(repo) == sorted([repo.resolve(), pool_tree(repo, 0).resolve()])


def test_two_lends_at_once_get_w0_and_a_temporary_tree_and_leave_no_stray_entry(repo):
    head = head_of(repo)
    both_inside = threading.Barrier(2, timeout=HANG_SECONDS)
    lent, failed = [], []

    def lend():
        try:
            with lend_tree(repo, head) as tree:
                lent.append((tree, head_of(tree)))
                both_inside.wait()
        except BaseException as error:  # the assertion below names it
            failed.append(error)

    threads = [threading.Thread(target=lend) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(HANG_SECONDS)

    assert failed == []
    assert sorted(held for _, held in lent) == [head, head]
    pooled = [tree for tree, _ in lent if tree == pool_tree(repo, 0)]
    temporary = [tree for tree, _ in lent if pool_dir(repo) not in tree.parents]
    assert (len(pooled), len(temporary)) == (1, 1)
    assert not temporary[0].exists()
    assert recover_temporary(repo, dry_run=True) == []
    assert listed(repo) == sorted([repo.resolve(), pool_tree(repo, 0).resolve()])


# --- the commit a lend names ---------------------------------------------------

def test_a_commit_no_ref_points_to_is_lent(repo):
    blob = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=repo, check=True,
                          capture_output=True, input=b"snapshot bytes").stdout.decode().strip()
    listing = git(repo, "ls-tree", "HEAD") + f"100644 blob {blob}\tsnap.txt\n"
    tree_id = subprocess.run(["git", "mktree"], cwd=repo, check=True, capture_output=True,
                             input=listing.encode()).stdout.decode().strip()
    dangling = git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit-tree", tree_id,
                   "-p", "HEAD", "-m", "snapshot").strip()
    assert git(repo, "for-each-ref", "--points-at", dangling) == ""

    with lend_tree(repo, dangling) as tree:
        assert head_of(tree) == dangling
        assert (tree / "snap.txt").read_bytes() == b"snapshot bytes"

    assert git(repo, "for-each-ref", "--points-at", dangling) == ""


def live_state(repo: Path) -> dict:
    return {"index": hashlib.sha256((repo / ".git" / "index").read_bytes()).hexdigest(),
            "head": git(repo, "rev-parse", "HEAD"),
            "refs": git(repo, "for-each-ref"),
            "stash": git(repo, "stash", "list"),
            "reflog": git(repo, "reflog", "-1"),
            "status": git(repo, "status", "--porcelain=v2", "-z", "--ignored"),
            "files": {rel: (repo / rel).read_bytes()
                      for rel in ("m.py", "staged.txt", "untracked.txt")}}


def test_a_lend_leaves_the_live_checkouts_files_index_and_head_as_they_were(repo):
    first = head_of(repo)
    (repo / "m.py").write_text("def enabled():\n    return 3\n", encoding="utf-8")
    commit(repo, "two")
    with lend_tree(repo, first):
        pass  # the pool and its lock exist before the state is read
    (repo / "m.py").write_text("def enabled():\n    return 4  # mine\n", encoding="utf-8")
    (repo / "staged.txt").write_text("staged", encoding="utf-8")
    git(repo, "add", "staged.txt")
    (repo / "untracked.txt").write_text("untracked", encoding="utf-8")
    before = live_state(repo)

    with lend_tree(repo, first) as tree:
        (tree / "m.py").write_text("def enabled():\n    return 5\n", encoding="utf-8")
        (tree / "lent.txt").write_text("lent", encoding="utf-8")

    assert live_state(repo) == before


# --- what an interrupt leaves --------------------------------------------------

def test_an_interrupt_inside_a_lend_leaves_a_pool_the_next_mutate_re_prepares(repo):
    assert mutate(repo, 2) == [MutantVerdict.KILLED] * 2

    with pytest.raises(KeyboardInterrupt):
        with lend_tree(repo, head_of(repo)) as tree:
            (tree / "m.py").write_text("def enabled(:\n", encoding="utf-8")
            raise KeyboardInterrupt

    assert mutate(repo, 2) == [MutantVerdict.KILLED] * 2
    assert (pool_tree(repo, 0) / "m.py").read_text(encoding="utf-8").replace("\r\n", "\n") == SOURCE
    assert recover_temporary(repo, dry_run=True) == []


# --- the HEAD the snapshot read ------------------------------------------------

@pytest.mark.parametrize("kept", [False, True], ids=["fresh-pool", "kept-pool"])
def test_a_head_that_moves_after_the_snapshot_stocks_the_pool_at_the_snapshots_sha(
        repo, monkeypatch, kept):
    """The pool stocks at the sha `_input_snapshot` read, never at a second read
    of HEAD; the refusal after the stock still catches the move."""
    if kept:
        assert mutate(repo, 2) == [MutantVerdict.KILLED] * 2
    real, read = mutate_pool._input_snapshot, []

    def snapshot_then_commit(*args):
        head, files = real(*args)
        read.append(head)
        (repo / "m.py").write_text("def enabled():\n    return 9\n", encoding="utf-8")
        commit(repo, "moved")
        return head, files

    monkeypatch.setattr(mutate_pool, "_input_snapshot", snapshot_then_commit)

    with pytest.raises(ToolError, match=re.escape(
            "HEAD changed while preparing mutation workers; rerun mutate")):
        mutate(repo, 2)

    assert read and head_of(repo) != read[0]
    assert [head_of(pool_tree(repo, i)) for i in (0, 1)] == [read[0]] * 2


# --- the Windows leg -----------------------------------------------------------

def test_a_lend_checks_out_a_path_past_max_path_under_the_pool(tmp_path):
    """The pool's directory adds 24 characters to every path, so a file at 250
    characters in the live checkout lands past Windows' 260 in the lent tree.
    git checks it out only under core.longpaths, which every pool call passes,
    and reads it back only under the same setting."""
    root = tmp_path / "lp"
    room = 250 - len(str(root)) - 1
    if room < 80:
        pytest.skip(f"the temp root {root} leaves no room for a deep path")
    parts = []
    while room - 51 > 30:
        parts.append("d" * 50)
        room -= 51
    rel = Path(*parts, "f" * (room - 4) + ".txt")
    make_repo(root)
    (root / rel).parent.mkdir(parents=True)
    (root / rel).write_text("deep", encoding="utf-8")
    head = commit(root, "deep")
    assert len(str(root / rel)) == 250
    assert len(str(pool_dir(root) / "w0" / rel)) > 260

    with lend_tree(root, head) as tree:
        assert head_of(tree) == head
        assert git(tree, "-c", "core.longpaths=true", "status", "--porcelain") == ""
        assert rel.as_posix() in git(tree, "ls-files").splitlines()
