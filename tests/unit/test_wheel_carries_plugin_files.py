"""The sdist and wheel carry `plugin/` under `crapkit/_plugin/`, byte-identical.

After release-bytes-18 the sdist ships no `setup.py`, so `StampedSdist` copies
`plugin/` into `src/crapkit/_plugin/` when the sdist is cut, and `MANIFEST.in`
grafts that tree so a wheel built from the sdist carries the exact same files
as package data.
"""
import importlib.util
import os
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

from cli_inproc_repo import commit_all, git
from hang_guard import HANG_SECONDS

ROOT = Path(__file__).resolve().parents[2]
PLUGIN = ROOT / "plugin"
_HOOK = "import sys, setuptools.build_meta as b; print(getattr(b, sys.argv[1])(sys.argv[2]))"
_EXTRACT = {"filter": "data"} if hasattr(tarfile, "data_filter") else {}


def _load_setup():
    spec = importlib.util.spec_from_file_location("_crapkit_setup_plugin", ROOT / "setup.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


setup = _load_setup()


def _tree_bytes(directory: Path) -> dict[str, bytes]:
    return {
        p.relative_to(directory).as_posix(): p.read_bytes()
        for p in sorted(directory.rglob("*"))
        if p.is_file()
    }


def _project_with_plugin(root: Path, extra_adapters: bool = False) -> Path:
    (root / "src" / "crapkit").mkdir(parents=True)
    (root / "src" / "crapkit" / "__init__.py").write_text('__version__ = "0.0.0"\n',
                                                          encoding="utf-8")
    for name in ("pyproject.toml", "README.md", "setup.py", "MANIFEST.in", ".gitignore"):
        shutil.copyfile(ROOT / name, root / name)
    shutil.copytree(PLUGIN, root / "plugin")
    if extra_adapters:
        cursor_dir = root / "plugin" / "cursor"
        cursor_dir.mkdir(exist_ok=True)
        cursor_hooks = cursor_dir / "hooks.json"
        if not cursor_hooks.exists():
            cursor_hooks.write_text('{"version": 1}\n', encoding="utf-8")
        pi_dir = root / "plugin" / "pi"
        pi_dir.mkdir(exist_ok=True)
        pi_ext = pi_dir / "crapkit.ts"
        if not pi_ext.exists():
            pi_ext.write_text("export default function () {}\n", encoding="utf-8")
    git(root, "init", "-q")
    commit_all(root, "a build")
    return root


def _built(tree: Path, hook: str, out: Path) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    done = subprocess.run([sys.executable, "-c", _HOOK, hook, str(out)], cwd=tree,
                          capture_output=True, text=True, timeout=HANG_SECONDS)
    assert done.returncode == 0, done.stderr
    return out / done.stdout.strip().splitlines()[-1]


def _sdist_files(sdist: Path) -> dict[str, bytes]:
    with tarfile.open(sdist) as archive:
        return {member.name.split("/", 1)[1]: archive.extractfile(member).read()
                for member in archive.getmembers() if member.isfile()}


def _wheel_plugin_files(wheel: Path) -> dict[str, bytes]:
    prefix = "crapkit/_plugin/"
    with zipfile.ZipFile(wheel) as archive:
        return {name[len(prefix):]: archive.read(name)
                for name in sorted(archive.namelist())
                if name.startswith(prefix) and not name.endswith("/")}


@pytest.fixture
def builds():
    pytest.importorskip("setuptools.command.bdist_wheel")


def test_copy_plugin_copies_every_plugin_file_and_drops_stale_ones(tmp_path):
    package = tmp_path / "lib" / "crapkit"
    stale = package / "_plugin" / "stale.txt"
    stale.parent.mkdir(parents=True)
    stale.write_text("old\n", encoding="utf-8")

    setup.copy_plugin(package, ROOT)

    assert not stale.exists()
    assert _tree_bytes(package / "_plugin") == _tree_bytes(PLUGIN)


def test_copy_plugin_without_plugin_dir_leaves_carried_copy(tmp_path):
    package = tmp_path / "lib" / "crapkit"
    carried = package / "_plugin" / "skills" / "crapkit" / "SKILL.md"
    carried.parent.mkdir(parents=True)
    carried.write_bytes(b"carried\n")

    setup.copy_plugin(package, tmp_path / "no-plugin-here")

    assert carried.read_bytes() == b"carried\n"


def test_manifest_grafts_plugin_after_stamp_line():
    lines = [line.strip() for line in (ROOT / "MANIFEST.in").read_text(encoding="utf-8").splitlines()
             if line.strip() and not line.strip().startswith("#")]

    assert "include src/crapkit/_build.json" in lines
    assert "graft src/crapkit/_plugin" in lines
    assert lines.index("graft src/crapkit/_plugin") > lines.index("include src/crapkit/_build.json")


def test_sdist_and_wheel_from_sdist_carry_plugin_files_byte_identical(tmp_path, builds):
    tree = _project_with_plugin(tmp_path / "checkout", extra_adapters=True)
    expected = _tree_bytes(tree / "plugin")

    sdist = _built(tree, "build_sdist", tmp_path / "sdist")
    sdist_entries = _sdist_files(sdist)
    assert "setup.py" not in sdist_entries
    sdist_plugin = {
        name.removeprefix("src/crapkit/_plugin/"): data
        for name, data in sdist_entries.items()
        if name.startswith("src/crapkit/_plugin/")
    }
    assert sdist_plugin == expected

    with tarfile.open(sdist) as archive:
        archive.extractall(tmp_path / "unpacked", **_EXTRACT)
    unpacked, = (tmp_path / "unpacked").iterdir()
    assert not (unpacked / "setup.py").exists()

    wheel = _built(unpacked, "build_wheel", tmp_path / "dist")
    assert _wheel_plugin_files(wheel) == expected


def test_wheel_built_in_checkout_carries_plugin_files_byte_identical(tmp_path, builds):
    tree = _project_with_plugin(tmp_path / "checkout")
    wheel = _built(tree, "build_wheel", tmp_path / "dist")

    assert _wheel_plugin_files(wheel) == _tree_bytes(PLUGIN)


def test_installed_wheel_runs_init_skills_via_importlib_resources(tmp_path, builds):
    """Unpack a wheel built from the real tree and run `crapkit init --skills`
    with only that unpacked wheel on PYTHONPATH (no checkout `plugin/` beside it)."""
    tree = tmp_path / "full_checkout"
    shutil.copytree(ROOT / "src", tree / "src")
    shutil.copytree(PLUGIN, tree / "plugin")
    for name in ("pyproject.toml", "README.md", "setup.py", "MANIFEST.in", ".gitignore"):
        shutil.copyfile(ROOT / name, tree / name)
    sdist = _built(tree, "build_sdist", tmp_path / "sdist")
    with tarfile.open(sdist) as archive:
        archive.extractall(tmp_path / "unpacked", **_EXTRACT)
    unpacked, = (tmp_path / "unpacked").iterdir()
    wheel = _built(unpacked, "build_wheel", tmp_path / "dist")

    site = tmp_path / "site"
    with zipfile.ZipFile(wheel) as archive:
        archive.extractall(site)
    repo = tmp_path / "consumer"
    repo.mkdir()
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env["PYTHONPATH"] = str(site)
    done = subprocess.run(
        [sys.executable, "-P", "-m", "crapkit", "init", "--skills", "--repo", str(repo)],
        cwd=repo, env=env, capture_output=True, text=True, timeout=HANG_SECONDS,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    for rel, data in _tree_bytes(PLUGIN / "skills").items():
        assert (repo / ".agents" / "skills" / rel).read_bytes() == data
