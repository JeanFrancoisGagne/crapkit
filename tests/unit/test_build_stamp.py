"""The build writes the commit it was built from into the package.

`crapkit --version --json` answers a source checkout from git, but an installed
wheel has no checkout beside it, and every wheel printed commit null: a deploy
run's candidate, a `pip install git+URL` and a PyPI wheel could not be told
apart from another build that said the same version. setup.py's build_py and
sdist write crapkit/_build.json, and the reader in crapkit.cli.parser prints it.
The sdist ships no setup.py; MANIFEST.in carries its stamp into a wheel built from it.
"""
import importlib.util
import json
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

from cli_inproc_repo import commit_all, git
from hang_guard import HANG_SECONDS

from crapkit.cli import parser

ROOT = Path(__file__).resolve().parents[2]


def _load_setup():
    spec = importlib.util.spec_from_file_location("_crapkit_setup", ROOT / "setup.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


setup = _load_setup()


def _checkout(root: Path) -> str:
    (root / "src" / "crapkit").mkdir(parents=True)
    (root / "src" / "crapkit" / "__init__.py").write_text("", encoding="utf-8")
    (root / ".gitignore").write_text("build/\n", encoding="utf-8")
    (root / "pyproject.toml").write_text('[project]\nname = "crapkit"\nversion = "1.2.3"\n',
                                         encoding="utf-8")
    git(root, "init", "-q")
    commit_all(root, "a checkout")
    return git(root, "rev-parse", "HEAD").strip()


def test_the_build_writes_the_file_the_reader_reads():
    assert setup.STAMP == parser._BUILD_STAMP


def test_a_clean_checkout_stamps_its_commit(tmp_path):
    commit = _checkout(tmp_path)

    assert setup.checkout_stamp(tmp_path) == {"commit": commit, "dirty": False,
                                              "release": False}


def _commit_date(root: Path) -> str:
    from datetime import datetime, timezone

    raw = git(root, "show", "-s", "--format=%ct", "HEAD").strip()
    return datetime.fromtimestamp(int(raw), timezone.utc).strftime("%Y-%m-%d")


def test_a_clean_checkout_at_its_versions_tag_is_a_release(tmp_path):
    """The release script tags v<version> before it builds."""
    commit = _checkout(tmp_path)
    git(tmp_path, "tag", "v1.2.3")

    assert setup.checkout_stamp(tmp_path) == {"commit": commit, "dirty": False, "release": True,
                                              "released": _commit_date(tmp_path)}


def test_a_release_checkout_stamps_the_tagged_commits_utc_committer_date(tmp_path):
    """A late-evening local committer timestamp rolls over to the next UTC date."""
    (tmp_path / "src" / "crapkit").mkdir(parents=True)
    (tmp_path / "src" / "crapkit" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "crapkit"\nversion = "1.2.3"\n',
                                             encoding="utf-8")
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.email", "test@example.com")
    git(tmp_path, "config", "user.name", "Test")
    git(tmp_path, "add", "-A")
    env = {"GIT_AUTHOR_DATE": "2026-12-01T10:00:00+00:00",
           "GIT_COMMITTER_DATE": "2026-12-01T23:30:00-05:00"}
    subprocess.run(["git", "commit", "-q", "-m", "release"], cwd=tmp_path, check=True,
                   env={**__import__("os").environ, **env})
    git(tmp_path, "tag", "v1.2.3")

    stamp = setup.checkout_stamp(tmp_path)
    assert stamp["release"] is True
    assert stamp["released"] == "2026-12-02"


@pytest.mark.parametrize("tag, edit", [("v1.2.2", False), ("1.2.3", False), ("v1.2.3", True)])
def test_another_tag_or_a_dirty_tree_is_no_release(tmp_path, tag, edit):
    _checkout(tmp_path)
    git(tmp_path, "tag", tag)
    if edit:
        (tmp_path / "src" / "crapkit" / "__init__.py").write_text("X = 1\n", encoding="utf-8")

    stamp = setup.checkout_stamp(tmp_path)
    assert stamp["release"] is False
    assert "released" not in stamp


@pytest.mark.parametrize("pyproject", [None, "not toml [", "[tool]\n", "project = 1\n"])
def test_a_version_pyproject_does_not_give_is_none(tmp_path, pyproject):
    if pyproject is not None:
        (tmp_path / "pyproject.toml").write_text(pyproject, encoding="utf-8")

    assert setup.project_version(tmp_path) is None


@pytest.mark.parametrize("change", ["edited", "staged", "untracked"])
def test_a_checkout_holding_changes_stamps_dirty(tmp_path, change):
    _checkout(tmp_path)
    source = tmp_path / "src" / "crapkit" / ("new.py" if change == "untracked" else "__init__.py")
    source.write_text("X = 1\n", encoding="utf-8")
    if change == "staged":
        git(tmp_path, "add", "-A")

    assert setup.checkout_stamp(tmp_path)["dirty"] is True


def test_build_output_git_ignores_leaves_the_checkout_clean(tmp_path):
    _checkout(tmp_path)
    (tmp_path / "build" / "lib").mkdir(parents=True)
    (tmp_path / "build" / "lib" / "x.py").write_text("X = 1\n", encoding="utf-8")

    assert setup.checkout_stamp(tmp_path)["dirty"] is False


def test_a_tree_inside_another_repository_takes_no_stamp(tmp_path):
    """An exported tree unpacked inside some repository is not that repository's HEAD."""
    _checkout(tmp_path)
    tree = tmp_path / "staged"
    tree.mkdir()

    assert setup.checkout_stamp(tree) is None


def test_a_checkout_git_cannot_read_takes_no_stamp(tmp_path):
    git(tmp_path, "init", "-q")

    assert setup.checkout_stamp(tmp_path) is None


@pytest.mark.parametrize("failure", [FileNotFoundError("git"),
                                     subprocess.TimeoutExpired("git", 30)])
def test_no_git_or_a_hung_git_takes_no_stamp(tmp_path, monkeypatch, failure):
    _checkout(tmp_path)

    def refuse(*args, **kwargs):
        raise failure

    monkeypatch.setattr(setup.subprocess, "run", refuse)

    assert setup.checkout_stamp(tmp_path) is None


def test_the_stamp_written_is_the_one_the_reader_prints(tmp_path):
    commit = _checkout(tmp_path / "tree")
    package = tmp_path / "lib" / "crapkit"

    setup.write_stamp(package, setup.tree_stamp(tmp_path / "tree"))

    assert parser._stamped_identity(package) == (commit, False, False, None)


def _stamp(package: Path, stamp) -> None:
    package.mkdir(parents=True, exist_ok=True)
    (package / setup.STAMP).write_text(json.dumps(stamp), encoding="utf-8")


@pytest.mark.parametrize("release", [False, True])
def test_a_tree_with_no_git_carries_the_stamp_its_sdist_holds(tmp_path, release):
    carried = {"commit": "ab" * 20, "dirty": not release, "release": release}
    if release:
        carried["released"] = "2026-12-01"
    _stamp(tmp_path / "sdist" / "src" / "crapkit", carried)

    stamp = setup.tree_stamp(tmp_path / "sdist")
    setup.write_stamp(tmp_path / "lib" / "crapkit", stamp)

    assert stamp == carried
    assert parser._stamped_identity(tmp_path / "lib" / "crapkit") == (
        "ab" * 20, not release, release, "2026-12-01" if release else None)


@pytest.mark.parametrize("carried", [[], {"commit": "abc", "dirty": False, "release": False},
                                     {"commit": "ab" * 20, "release": False},
                                     {"commit": "ab" * 20, "dirty": False},
                                     {"commit": "ab" * 20, "dirty": False, "release": "yes"},
                                     {"commit": "ab" * 20, "dirty": False, "release": False,
                                      "released": "2026-12-01"},
                                     {"commit": "ab" * 20, "dirty": False, "release": True,
                                      "released": "2026-02-30"},
                                     {"commit": "ab" * 20, "dirty": False, "release": True,
                                      "released": "not-a-date"}])
def test_a_stamp_the_tree_cannot_vouch_for_is_removed(tmp_path, carried):
    """A build/lib reused from an earlier build must not keep that build's commit."""
    _stamp(tmp_path / "sdist" / "src" / "crapkit", carried)
    _stamp(tmp_path / "lib" / "crapkit", {"commit": "cd" * 20, "dirty": False, "release": False})
    stamp = setup.tree_stamp(tmp_path / "sdist")
    setup.write_stamp(tmp_path / "lib" / "crapkit", stamp)

    assert stamp is None
    assert not (tmp_path / "lib" / "crapkit" / setup.STAMP).exists()


# --- the real build ---------------------------------------------------------------
#
# setuptools runs setup.py beside crapkit's own pyproject.toml, as `python -m
# build`, pip and uv do. Skipped where setuptools cannot build a wheel.

_HOOK = "import sys, setuptools.build_meta as b; print(getattr(b, sys.argv[1])(sys.argv[2]))"
# tarfile's own filter where this Python has one (3.11.4 and later).
_EXTRACT = {"filter": "data"} if hasattr(tarfile, "data_filter") else {}


def _project(root: Path) -> Path:
    (root / "src" / "crapkit").mkdir(parents=True)
    (root / "src" / "crapkit" / "__init__.py").write_text('__version__ = "0.0.0"\n',
                                                          encoding="utf-8")
    for name in ("pyproject.toml", "README.md", "setup.py", "MANIFEST.in", ".gitignore"):
        shutil.copyfile(ROOT / name, root / name)
    return root


def _built(tree: Path, hook: str, out: Path) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    done = subprocess.run([sys.executable, "-c", _HOOK, hook, str(out)], cwd=tree,
                          capture_output=True, text=True, timeout=HANG_SECONDS)
    assert done.returncode == 0, done.stderr
    return out / done.stdout.strip().splitlines()[-1]


def _wheel_stamp(wheel: Path):
    with zipfile.ZipFile(wheel) as archive:
        name = f"crapkit/{setup.STAMP}"
        return json.loads(archive.read(name)) if name in archive.namelist() else None


@pytest.fixture
def builds():
    pytest.importorskip("setuptools.command.bdist_wheel")


def _committed(tree: Path) -> str:
    git(tree, "init", "-q")
    commit_all(tree, "a build")
    return git(tree, "rev-parse", "HEAD").strip()


def _sdist_files(sdist: Path) -> dict[str, bytes]:
    """Each file the sdist holds, keyed by its path under the sdist's top directory."""
    with tarfile.open(sdist) as archive:
        return {member.name.split("/", 1)[1]: archive.extractfile(member).read()
                for member in archive.getmembers() if member.isfile()}


@pytest.mark.parametrize("dirty", [False, True])
def test_the_sdist_holds_the_checkouts_stamp_and_no_build_script(tmp_path, builds, dirty):
    """Installing an sdist that ships setup.py runs it, and setup.py starts git.
    The sdist leaves it out and still names the commit git read in the checkout."""
    tree = _project(tmp_path / "checkout")
    commit = _committed(tree)
    if dirty:
        (tree / "src" / "crapkit" / "__init__.py").write_text("X = 1\n", encoding="utf-8")
    files = _sdist_files(_built(tree, "build_sdist", tmp_path / "sdist"))

    assert "setup.py" not in files
    assert json.loads(files[f"src/crapkit/{setup.STAMP}"]) == {
        "commit": commit, "dirty": dirty, "release": False}


def test_a_wheel_built_in_a_checkout_names_its_commit(tmp_path, builds):
    tree = _project(tmp_path / "checkout")
    commit = _committed(tree)

    assert _wheel_stamp(_built(tree, "build_wheel", tmp_path / "dist")) == {
        "commit": commit, "dirty": False, "release": False}


def test_a_release_wheel_built_from_the_sdist_names_the_checkouts_commit(tmp_path, builds):
    """`python -m build`, which the release script runs once the tag is cut,
    builds the wheel from the sdist, which has no .git and no setup.py: the
    stamp reaches the wheel as package data, through MANIFEST.in."""
    tree = _project(tmp_path / "checkout")
    commit = _committed(tree)
    git(tree, "tag", f"v{setup.project_version(tree)}")
    sdist = _built(tree, "build_sdist", tmp_path / "sdist")
    with tarfile.open(sdist) as archive:
        archive.extractall(tmp_path / "unpacked", **_EXTRACT)
    unpacked, = (tmp_path / "unpacked").iterdir()
    wheel = _built(unpacked, "build_wheel", tmp_path / "dist")

    assert not (unpacked / "setup.py").exists()
    assert _wheel_stamp(wheel) == {"commit": commit, "dirty": False, "release": True,
                                   "released": _commit_date(tree)}
    with zipfile.ZipFile(wheel) as archive:
        assert archive.read(f"crapkit/{setup.STAMP}") == _sdist_files(sdist)[
            f"src/crapkit/{setup.STAMP}"]


def test_a_wheel_built_with_no_checkout_at_hand_carries_no_stamp(tmp_path, builds):
    tree = _project(tmp_path / "export")

    assert _wheel_stamp(_built(tree, "build_wheel", tmp_path / "dist")) is None
