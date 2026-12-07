"""The build writes the commit it was built from into crapkit/_build.json.

An installed wheel has no checkout for `crapkit --version --json` to ask, so a
build in a git checkout stamps the commit, whether the checkout held changes,
and whether it is a release. A tree with no .git and no stamp builds with none.
MANIFEST.in leaves this file out of the sdist, so installing the sdist runs no
build script; the sdist's stamp reaches its wheel as package data.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STAMP = "_build.json"
PLUGIN = "_plugin"
_COMMIT = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_RELEASED = re.compile(r"\d{4}-\d{2}-\d{2}")
_GIT_SECONDS = 30


def _git(root: Path, *args: str) -> str:
    done = subprocess.run(("git", "--no-optional-locks", *args), cwd=root, capture_output=True,
                          check=True, timeout=_GIT_SECONDS)
    return done.stdout.decode("utf-8", "replace")


def _is_released_date(value: object) -> bool:
    if not isinstance(value, str) or not _RELEASED.fullmatch(value):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def _committer_date(root: Path) -> str:
    raw = _git(root, "show", "-s", "--format=%ct", "HEAD").strip()
    return datetime.fromtimestamp(int(raw), timezone.utc).strftime("%Y-%m-%d")


def stamp_of(commit: object, dirty: object, release: object,
             released: object = None) -> dict | None:
    """{"commit", "dirty", "release"} (plus "released" on a release build when
    valid) when commit is a full sha and the flags are booleans, else None."""
    if not (isinstance(commit, str) and _COMMIT.fullmatch(commit) and isinstance(dirty, bool)
            and isinstance(release, bool)):
        return None
    stamp = {"commit": commit, "dirty": dirty, "release": release}
    if released is None:
        return stamp
    if not release or not _is_released_date(released):
        return None
    return {**stamp, "released": released}


def checkout_stamp(root: Path) -> dict | None:
    """The commit the checkout at `root` is at, whether it holds changes that
    commit does not (staged or unstaged edits, or a file git neither tracks nor
    ignores), whether it is a release (a clean checkout whose HEAD carries the
    tag v<version>, as the release script's build is), and the tagged commit's
    UTC committer date when it is. None when root is not the top of a checkout
    or when git cannot read it."""
    if not (root / ".git").exists():
        return None
    try:
        commit = _git(root, "rev-parse", "HEAD").strip()
        changes = _git(root, "status", "--porcelain", "--untracked-files=normal")
        tags = _git(root, "tag", "--points-at", "HEAD").split()
        dirty = bool(changes.strip())
        release = not dirty and f"v{project_version(root)}" in tags
        released = _committer_date(root) if release else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return stamp_of(commit, dirty, release, released)


def project_version(root: Path) -> str | None:
    """pyproject.toml's [project] version, or None when it cannot be read."""
    import tomllib

    try:
        project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        return str(project["version"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def carried_stamp(package: Path) -> dict | None:
    """The stamp the package of a tree with no checkout already holds. MANIFEST.in
    copies it in as package data, so build_py rewrites it instead of dropping it."""
    try:
        found = json.loads((package / STAMP).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(found, dict):
        return None
    return stamp_of(found.get("commit"), found.get("dirty"), found.get("release"),
                    found.get("released"))


def tree_stamp(root: Path = ROOT) -> dict | None:
    """The stamp for the tree at `root`: its checkout's, else the one it carries.

    Read before the command writes anything: sdist makes its release tree inside
    the checkout, and that untracked directory would read as a dirty checkout."""
    return checkout_stamp(root) or carried_stamp(root / "src" / "crapkit")


def write_stamp(package: Path, stamp: dict | None) -> None:
    """Write `stamp` into the built `package`, or remove a stale one when there is
    no stamp to give: a build/lib reused from an earlier build keeps its files."""
    target = package / STAMP
    if stamp is None:
        target.unlink(missing_ok=True)
        return
    package.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(stamp, sort_keys=True) + "\n", encoding="utf-8")


def copy_plugin(package: Path, root: Path = ROOT) -> None:
    """Copy `root/plugin` into `package/_plugin`, replacing any stale copy from
    an earlier build. A tree with no `plugin/` directory leaves any carried copy
    as it is."""
    source = root / "plugin"
    if not source.is_dir():
        return
    target = package / PLUGIN
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(source, target)


def commands() -> dict:
    """build_py and sdist, each writing the stamp and plugin copy into what it
    builds. An editable install gets neither: it runs from the checkout."""
    from setuptools.command.build_py import build_py
    from setuptools.command.sdist import sdist

    class StampedBuildPy(build_py):
        def run(self):
            stamp = tree_stamp()
            super().run()
            if not getattr(self, "editable_mode", False):
                package = Path(self.build_lib) / "crapkit"
                write_stamp(package, stamp)
                copy_plugin(package)

    class StampedSdist(sdist):
        def make_release_tree(self, base_dir, files):
            stamp = tree_stamp()
            super().make_release_tree(base_dir, files)
            package = Path(base_dir) / "src" / "crapkit"
            write_stamp(package, stamp)
            copy_plugin(package)

    return {"build_py": StampedBuildPy, "sdist": StampedSdist}


# setuptools runs this file as __main__; tests/unit/test_build_stamp.py imports it.
if __name__ == "__main__":
    from setuptools import setup

    setup(cmdclass=commands())
