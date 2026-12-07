"""Lent worktree links: node_modules linked in during a lend and removed after.

Every test goes through `lend_tree`, `run_mutants`, `drop_pool` and
`recover_temporary`. A sentinel file in the live `node_modules` survives every
lifecycle path: repeated lends, errors and KeyboardInterrupt, a process killed
mid-lend followed by `run_mutants` or `drop_pool`, and a temporary tree taken
while a mutate run holds the pool lock followed by teardown or recovery.
"""
from __future__ import annotations

import os
import stat
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from crapkit.errors import ToolError
from crapkit.mutate import file_mutants
from crapkit.mutate_pool import (
    MutantVerdict,
    drop_pool,
    lend_tree,
    pool_dir,
    recover_temporary,
    run_mutants,
)
from hang_guard import HANG_SECONDS

SOURCE = "def enabled():\n    return True\n"
RUNNER = "import m\nassert m.enabled()\n"
SENTINEL_REL = Path("pkg") / "sentinel.txt"
SENTINEL_TEXT = "live-node-modules-sentinel\n"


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


def make_repo(root: Path, *, gitignore: str = ".crapkit/\nnode_modules/\nweb/node_modules/\n") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "m.py").write_text(SOURCE, encoding="utf-8")
    (root / "runner.py").write_text(RUNNER, encoding="utf-8")
    (root / ".gitignore").write_text(gitignore, encoding="utf-8")
    git(root, "init", "-q", "-b", "main")
    commit(root, "base")
    return root


def plant_node_modules(base: Path, rel: str = "node_modules", text: str = SENTINEL_TEXT) -> Path:
    sentinel = base / rel / SENTINEL_REL
    sentinel.parent.mkdir(parents=True, exist_ok=True)
    sentinel.write_text(text, encoding="utf-8")
    return sentinel


def cfg(workers: int = 1):
    return SimpleNamespace(mutation_workers=workers, mutation_timeout_seconds=HANG_SECONDS,
                           mutation_command=f'"{sys.executable}" runner.py')


def mutants(count: int = 1) -> list:
    mutant = file_mutants(SOURCE, None, "python")[0]._replace(path="m.py")
    return [mutant] * count


def mutate(repo: Path, workers: int = 1, report=lambda *a: None) -> list:
    return run_mutants(repo, cfg(workers), mutants(workers), report)


def is_os_link(path: Path) -> bool:
    info = path.lstat()
    if os.name == "nt":
        return bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    return stat.S_ISLNK(info.st_mode)


def link_record(tree: Path) -> Path:
    return tree.with_name(tree.name + ".links")


def assert_clean_after(tree: Path, rel: str = "node_modules") -> None:
    assert not os.path.lexists(tree / rel), f"link left behind at {tree / rel}"
    record = link_record(tree)
    assert not record.exists() or record.read_text(encoding="utf-8").strip() in ("", "[]")
    status = git(tree, "status", "--porcelain", "--ignored")
    assert rel not in status, f"git status still mentions {rel}: {status!r}"


def spawn_killed_lend(repo: Path, head: str, links: tuple[str, ...]) -> Path:
    """Start a child process that enters `lend_tree(..., links=links)`, wait until
    it reports the lent tree path, then kill it so its finally block never runs."""
    script = (
        "import sys\n"
        "from pathlib import Path\n"
        "from crapkit.mutate_pool import lend_tree\n"
        f"with lend_tree(Path({str(repo)!r}), {head!r}, links={links!r}) as tree:\n"
        "    print(tree, flush=True)\n"
        "    sys.stdin.read()\n"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", script],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        line = proc.stdout.readline().strip()
        assert line, proc.stderr.read()
        tree = Path(line)
        assert is_os_link(tree / links[0])
        assert link_record(tree).is_file()
    finally:
        proc.kill()
        proc.wait(timeout=HANG_SECONDS)
    return tree


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    return make_repo(tmp_path / "repo")


# --- normal lends, repeats, errors and interrupts --------------------------------


def test_two_lends_in_a_row_link_and_unlink_while_sentinel_survives(repo):
    sentinel = plant_node_modules(repo)
    head = head_of(repo)

    for _ in range(2):
        with lend_tree(repo, head, links=("node_modules",)) as tree:
            lent_nm = tree / "node_modules"
            assert is_os_link(lent_nm)
            assert (lent_nm / SENTINEL_REL).read_text(encoding="utf-8") == SENTINEL_TEXT
            assert link_record(tree).is_file()
        assert_clean_after(tree)
        assert sentinel.read_text(encoding="utf-8") == SENTINEL_TEXT


@pytest.mark.parametrize("exc_type", [RuntimeError, KeyboardInterrupt], ids=["error", "interrupt"])
def test_leaving_lend_via_error_or_interrupt_removes_link_and_keeps_sentinel(repo, exc_type):
    sentinel = plant_node_modules(repo)
    head = head_of(repo)
    seen: list[Path] = []

    with pytest.raises(exc_type):
        with lend_tree(repo, head, links=("node_modules",)) as tree:
            seen.append(tree)
            assert is_os_link(tree / "node_modules")
            raise exc_type("stop")

    assert_clean_after(seen[0])
    assert sentinel.read_text(encoding="utf-8") == SENTINEL_TEXT


def test_lend_links_nested_package_node_modules(repo):
    (repo / "web").mkdir()
    (repo / "web" / "package.json").write_text('{"name":"web"}\n', encoding="utf-8")
    head = commit(repo, "add web")
    sentinel = plant_node_modules(repo, "web/node_modules")

    with lend_tree(repo, head, links=("web/node_modules",)) as tree:
        lent_nm = tree / "web" / "node_modules"
        assert is_os_link(lent_nm)
        assert (lent_nm / SENTINEL_REL).read_text(encoding="utf-8") == SENTINEL_TEXT

    assert_clean_after(tree, "web/node_modules")
    assert sentinel.read_text(encoding="utf-8") == SENTINEL_TEXT


def test_missing_live_node_modules_creates_no_link_or_record(repo):
    head = head_of(repo)

    with lend_tree(repo, head, links=("node_modules",)) as tree:
        assert not os.path.lexists(tree / "node_modules")
        assert not link_record(tree).exists()

    assert_clean_after(tree)


# --- killed lend recovery via run_mutants and drop_pool -------------------------


def test_killed_lend_then_mutate_unlinks_before_reset_and_keeps_sentinel(repo):
    sentinel = plant_node_modules(repo)
    head = head_of(repo)

    tree = spawn_killed_lend(repo, head, ("node_modules",))
    assert tree == pool_dir(repo) / "w0"
    assert is_os_link(tree / "node_modules")
    assert link_record(tree).is_file()

    assert mutate(repo, 1) == [MutantVerdict.KILLED]

    assert_clean_after(tree)
    assert sentinel.read_text(encoding="utf-8") == SENTINEL_TEXT


def test_killed_lend_then_drop_pool_unlinks_before_remove_and_keeps_sentinel(repo):
    sentinel = plant_node_modules(repo)
    head = head_of(repo)

    tree = spawn_killed_lend(repo, head, ("node_modules",))
    assert is_os_link(tree / "node_modules")
    assert link_record(tree).is_file()

    dropped = drop_pool(repo)

    assert tree in dropped
    assert not pool_dir(repo).exists()
    assert sentinel.read_text(encoding="utf-8") == SENTINEL_TEXT


# --- temporary tree while pool lock is held -------------------------------------


def test_lend_on_temporary_tree_tears_down_and_keeps_sentinel(repo):
    sentinel = plant_node_modules(repo)
    head = head_of(repo)
    lent: list[Path] = []

    def lend_while_busy(*_):
        with lend_tree(repo, head, links=("node_modules",)) as tree:
            lent.append(tree)
            assert is_os_link(tree / "node_modules")
            assert (tree / "node_modules" / SENTINEL_REL).read_text(encoding="utf-8") == SENTINEL_TEXT

    assert mutate(repo, 1, lend_while_busy) == [MutantVerdict.KILLED]

    (temp_tree,) = lent
    assert pool_dir(repo) not in temp_tree.parents
    assert not temp_tree.exists()
    assert recover_temporary(repo, dry_run=True) == []
    assert sentinel.read_text(encoding="utf-8") == SENTINEL_TEXT


def test_killed_lend_on_temporary_tree_recovers_and_keeps_sentinel(repo):
    sentinel = plant_node_modules(repo)
    head = head_of(repo)

    with lend_tree(repo, head) as pooled:
        assert pooled == pool_dir(repo) / "w0"
        temp_tree = spawn_killed_lend(repo, head, ("node_modules",))
        assert pool_dir(repo) not in temp_tree.parents
        assert is_os_link(temp_tree / "node_modules")
        assert link_record(temp_tree).is_file()

    recovered = recover_temporary(repo)

    assert [item.status for item in recovered] == ["recovered"]
    assert not temp_tree.exists()
    assert sentinel.read_text(encoding="utf-8") == SENTINEL_TEXT


# --- variations: tracked dir, symlinked live node_modules, real dir replaced ----


def test_tracked_node_modules_is_never_linked_or_removed(tmp_path):
    repo = make_repo(tmp_path / "repo", gitignore=".crapkit/\n")
    tracked = repo / "node_modules" / "junk" / "dep.ts"
    tracked.parent.mkdir(parents=True)
    tracked.write_text("export const x = 1;\n", encoding="utf-8")
    head = commit(repo, "track node_modules")

    with lend_tree(repo, head, links=("node_modules",)) as tree:
        lent_nm = tree / "node_modules"
        assert lent_nm.is_dir() and not is_os_link(lent_nm)
        assert (lent_nm / "junk" / "dep.ts").read_text(encoding="utf-8") == "export const x = 1;\n"
        assert not link_record(tree).exists()

    assert (tree / "node_modules" / "junk" / "dep.ts").read_text(encoding="utf-8") == "export const x = 1;\n"
    assert tracked.read_text(encoding="utf-8") == "export const x = 1;\n"
    assert git(repo, "status", "--porcelain") == ""


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink layout (pnpm/workspace)")
def test_symlinked_live_node_modules_points_at_live_path_and_leaves_both_alone(tmp_path):
    repo = make_repo(tmp_path / "repo")
    store = tmp_path / "store" / "nm"
    sentinel = store / SENTINEL_REL
    sentinel.parent.mkdir(parents=True)
    sentinel.write_text(SENTINEL_TEXT, encoding="utf-8")
    live_link = repo / "node_modules"
    os.symlink(store, live_link, target_is_directory=True)
    head = head_of(repo)

    with lend_tree(repo, head, links=("node_modules",)) as tree:
        lent_nm = tree / "node_modules"
        assert lent_nm.is_symlink()
        assert os.readlink(lent_nm) == os.path.abspath(live_link)
        assert (lent_nm / SENTINEL_REL).read_text(encoding="utf-8") == SENTINEL_TEXT

    assert_clean_after(tree)
    assert live_link.is_symlink()
    assert Path(os.readlink(live_link)) == store
    assert sentinel.read_text(encoding="utf-8") == SENTINEL_TEXT


def test_recorded_path_replaced_by_real_directory_raises_tool_error_and_keeps_sentinel(repo):
    live_sentinel = plant_node_modules(repo)
    head = head_of(repo)
    created: list[Path] = []

    with pytest.raises(ToolError, match="node_modules"):
        with lend_tree(repo, head, links=("node_modules",)) as tree:
            created.append(tree)
            lent_nm = tree / "node_modules"
            assert is_os_link(lent_nm)
            if os.name == "nt":
                os.rmdir(lent_nm)
            else:
                os.unlink(lent_nm)
            lent_nm.mkdir()
            (lent_nm / "local.txt").write_text("installed-here", encoding="utf-8")

    lent_nm = created[0] / "node_modules"
    assert lent_nm.is_dir() and not is_os_link(lent_nm)
    assert (lent_nm / "local.txt").read_text(encoding="utf-8") == "installed-here"
    assert live_sentinel.read_text(encoding="utf-8") == SENTINEL_TEXT

    with pytest.raises(ToolError, match="node_modules"):
        drop_pool(repo)
    assert (lent_nm / "local.txt").read_text(encoding="utf-8") == "installed-here"
    assert live_sentinel.read_text(encoding="utf-8") == SENTINEL_TEXT


def test_missing_recorded_link_at_cleanup_is_skipped_and_record_cleared(repo):
    sentinel = plant_node_modules(repo)
    head = head_of(repo)

    with lend_tree(repo, head, links=("node_modules",)) as tree:
        lent_nm = tree / "node_modules"
        assert is_os_link(lent_nm)
        if os.name == "nt":
            os.rmdir(lent_nm)
        else:
            os.unlink(lent_nm)

    assert_clean_after(tree)
    assert sentinel.read_text(encoding="utf-8") == SENTINEL_TEXT


@pytest.mark.parametrize("bad", ["../escape", ".", "/abs/node_modules"])
def test_invalid_link_path_raises_tool_error(repo, bad):
    head = head_of(repo)

    with pytest.raises(ToolError, match="relative subdirectory"):
        with lend_tree(repo, head, links=(bad,)):
            pass
