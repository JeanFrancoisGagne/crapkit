"""Build the crapkit candidate a deploy run installs: the tree under test,
stamped with a version newer than every release in the wheelhouse.

    python tools/deploy/candidate.py --tree tree.tar --out DIR [--lock wheelhouse.lock]
        [--no-build | --prebuilt DIR]

Writes into DIR:

  staged/          tree.tar unpacked and stamped through tools/release/release.py
                   SURFACES, so README, pyproject, the plugin manifests and
                   server.json all name the candidate version. docsnip reads
                   the docs from here and gitmirror commits it as the release.
  dist/            the wheel and the sdist, built with the running interpreter
                   (`python -m build --no-isolation`, offline), or copied from
                   --prebuilt DIR. --no-build skips it.
  candidate.json   version, the release it follows, both artifact names (none
                   under --no-build), `source` (built or prebuilt), `artifacts`
                   (each file name in dist/ with its sha256), and hashes of the
                   staged sources and of their file list.

A tree whose version is not above the newest release in wheelhouse.lock is
stamped one patch past that release, so pip, uv and pipx always see the
candidate as the upgrade.

--prebuilt DIR installs a release's own files and builds nothing and stamps
nothing. DIR holds one wheel, one sdist and SHA256SUMS, one line per file in
sha256sum's form: 64 hex digits, a space, then a second space or `*`, then
the file name (a UTF-8 BOM and CRLF line ends read the same). Each file is
copied into dist/ and its copy's sha256 must match its line; SHA256SUMS must
name every file in DIR and nothing else; the wheel's file name and its METADATA
Version must both equal the staged tree's version, and that version must be
above the newest release, since files that are never stamped must already be
the upgrade. Any other DIR stops the run with exit 1 and a line naming the file
and both values.

source_hash names the staged bytes a deploy run installed. It does not key
the release's deploy record: a Windows checkout with core.autocrlf=true holds
CRLF on disk, so the 0.8.1 tag commit hashed to 2d2b705b there and to fedbb54a
on the runner. The record is keyed on the commit's git tree id instead.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tomllib
import types
import zipfile
from pathlib import Path

import export

HERE = Path(__file__).resolve().parent
SUMS = "SHA256SUMS"
# sha256sum's line: the digest, a space, then a space (text) or `*` (binary), then the name.
SUM_LINE = re.compile(r"([0-9a-fA-F]{64}) [ *](\S.*)")


class Refused(Exception):
    """A --prebuilt directory the kit will not install; the message names the file and both values."""


def version_tuple(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def next_patch(version: str) -> str:
    major, minor, patch = version_tuple(version)
    return f"{major}.{minor}.{patch + 1}"


def stamp_version(tree_version: str, newest_release: str) -> str:
    """The tree's own version when it is already past the newest release."""
    if version_tuple(tree_version) > version_tuple(newest_release):
        return tree_version
    return next_patch(newest_release)


def tree_version(root: Path) -> str:
    return tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]


def newest_release(lock: Path) -> str:
    return tomllib.loads(lock.read_text(encoding="utf-8"))["newest"]["crapkit"]


def extract(tree: Path, dest: Path) -> Path:
    dest.mkdir(parents=True)
    return export.unpack_tar(tree, dest)


def surfaces(root: Path) -> tuple:
    """release.py's SURFACES table, read from the tree under test itself. Its
    source runs in a bare module: an import writes __pycache__ bytecode into
    the staged tree, bytecode carries the staged path, and hashes() would then
    hash a file each out directory writes differently."""
    path = root / "tools/release/release.py"
    module = types.ModuleType("_deploy_release")
    module.__file__ = str(path)
    exec(compile(path.read_bytes(), str(path), "exec"), module.__dict__)
    return module.SURFACES


def _stamp_file(path: Path, patterns: list[str], old: str, new: str) -> bool:
    text = path.read_text(encoding="utf-8")
    stamped = text
    for pattern in patterns:
        stamped = stamped.replace(pattern.format(v=old), pattern.format(v=new))
    path.write_bytes(stamped.encode("utf-8"))
    return stamped != text


def stamp(root: Path, old: str, new: str) -> list[str]:
    """Rewrite every surface from `old` to `new`; the paths that changed."""
    by_path: dict[str, list[str]] = {}
    for surface in surfaces(root):
        by_path.setdefault(surface.path, []).append(surface.pattern)
    return [path for path, patterns in by_path.items()
            if (root / path).exists() and _stamp_file(root / path, patterns, old, new)]


def _files(root: Path) -> list[tuple[str, Path]]:
    """Each file under root with its POSIX name relative to root, in str order
    of that name. A sort of Path objects folds case on Windows alone, and the
    release hashes on Windows the tree deploy.yml's scope job hashes on Linux."""
    named = ((path.relative_to(root).as_posix(), path) for path in root.rglob("*") if path.is_file())
    return sorted(named, key=lambda item: item[0])


def hashes(root: Path) -> dict[str, str]:
    """sha256 of the staged sources (paths and bytes) and of the file list alone."""
    sources, listing = hashlib.sha256(), hashlib.sha256()
    for relative, path in _files(root):
        name = relative.encode("utf-8")
        listing.update(name + b"\0")
        sources.update(name + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    return {"source_hash": sources.hexdigest(), "file_list_hash": listing.hexdigest()}


def build(root: Path, dist: Path, python: str = sys.executable) -> list[Path]:
    argv = [python, "-m", "build", "--no-isolation", "--sdist", "--wheel", "--outdir", str(dist), str(root)]
    subprocess.run(argv, check=True, capture_output=True)
    return sorted(dist.iterdir())


def _artifact(built: list[Path], suffix: str) -> str:
    return next(path.name for path in built if path.name.endswith(suffix))


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _artifacts(dist: Path) -> dict[str, str]:
    """Each file in dist with its sha256: the bytes the cells install."""
    return {path.name: _digest(path) for path in sorted(dist.iterdir())}


def _staged(tree: Path, out: Path, lock: Path) -> tuple[Path, str, str]:
    """The tree unpacked under out/staged, its own version and the newest release."""
    staged = extract(tree, out / "staged")
    return staged, tree_version(staged), newest_release(lock)


def stage(tree: Path, out: Path, lock: Path) -> dict:
    """Unpack and stamp the tree under out/staged: the record, less its artifacts."""
    staged, base, newest = _staged(tree, out, lock)
    version = stamp_version(base, newest)
    changed = stamp(staged, base, version) if version != base else []
    return {"version": version, "tree_version": base, "newest_release": newest,
            "stamped": changed, **hashes(staged)}


def stage_as_is(tree: Path, out: Path, lock: Path) -> dict:
    """Unpack the tree unstamped, for files built before the run. Files cannot be
    stamped, so the tree must already be past the newest release."""
    staged, base, newest = _staged(tree, out, lock)
    if stamp_version(base, newest) != base:
        raise Refused(f"the staged tree is crapkit {base}, not above wheelhouse.lock's newest release "
                      f"{newest}: pre-built files are never stamped, so pip would not see them as an upgrade")
    return {"version": base, "tree_version": base, "newest_release": newest, "stamped": [], **hashes(staged)}


# --- --prebuilt DIR ------------------------------------------------------------------

def _sum_line(number: int, line: str) -> tuple[str, str]:
    match = SUM_LINE.fullmatch(line)
    if match is None:
        raise Refused(f"{SUMS} line {number} is not a 64-hex sha256 and a file name: {line!r}")
    return match.group(2), match.group(1).lower()


def read_sums(directory: Path) -> dict[str, str]:
    """SHA256SUMS as file name -> sha256, read as UTF-8 past a BOM, with LF or CRLF line ends."""
    path = directory / SUMS
    if not path.is_file():
        raise Refused(f"{directory} holds no {SUMS}")
    lines = path.read_bytes().decode("utf-8-sig").splitlines()
    return dict(_sum_line(number, line) for number, line in enumerate(lines, 1) if line.strip())


def _same_names(directory: Path, sums: dict[str, str]) -> None:
    """SHA256SUMS names every file in the directory, and nothing else."""
    held = {path.name for path in directory.iterdir()} - {SUMS}
    lacking, extra = sorted(set(sums) - held), sorted(held - set(sums))
    if lacking:
        raise Refused(f"{SUMS} names {', '.join(lacking)}, which {directory} lacks")
    if extra:
        raise Refused(f"{directory} holds {', '.join(extra)}, which {SUMS} does not name")


def _one_of_each(directory: Path, sums: dict[str, str]) -> tuple[str, str]:
    """The wheel's and the sdist's names, when those are all SHA256SUMS names."""
    wheels = [name for name in sums if name.endswith(".whl")]
    sdists = [name for name in sums if name.endswith(".tar.gz")]
    if (len(wheels), len(sdists), len(sums)) != (1, 1, 2):
        raise Refused(f"{directory} must hold one wheel and one sdist; {SUMS} names {', '.join(sorted(sums))}")
    return wheels[0], sdists[0]


def _copy_checked(directory: Path, dist: Path, sums: dict[str, str]) -> None:
    """Copy each file into dist and hold the copy's sha256 to its SHA256SUMS line."""
    dist.mkdir(parents=True)
    for name, expected in sorted(sums.items()):
        observed = _digest(Path(shutil.copyfile(directory / name, dist / name)))
        if observed != expected:
            raise Refused(f"{name}: {SUMS} says {expected}, the file hashes to {observed}")


def _metadata(wheel: Path) -> str:
    """The wheel's top-level *.dist-info/METADATA, or "" when it has none or is not a zip."""
    try:
        with zipfile.ZipFile(wheel) as archive:
            names = [name for name in archive.namelist() if re.fullmatch(r"[^/]+\.dist-info/METADATA", name)]
            return archive.read(names[0]).decode("utf-8") if names else ""
    except zipfile.BadZipFile:
        return ""


def wheel_version(wheel: Path) -> str:
    """The version the wheel's file name and its METADATA both give."""
    named = (wheel.name.split("-") + ["", ""])[1]
    found = re.search(r"^Version: *(\S+)", _metadata(wheel), re.M)
    if found is None:
        raise Refused(f"{wheel.name} holds no readable METADATA Version")
    if found.group(1) != named:
        raise Refused(f"{wheel.name}: its file name says {named}, its METADATA says Version {found.group(1)}")
    return named


def _prebuilt(directory: Path, dist: Path) -> dict:
    """Install a release's files into dist: SHA256SUMS read, each copy's sha256 checked."""
    sums = read_sums(directory)
    _same_names(directory, sums)
    wheel, sdist = _one_of_each(directory, sums)
    _copy_checked(directory, dist, sums)
    return {"wheel": wheel, "sdist": sdist, "source": "prebuilt", "artifacts": dict(sorted(sums.items()))}


def _install_prebuilt(tree: Path, out: Path, lock: Path, directory: Path) -> dict:
    record = stage_as_is(tree, out, lock)
    files = _prebuilt(directory, out / "dist")
    version = wheel_version(out / "dist" / files["wheel"])
    if version != record["version"]:
        raise Refused(f"{files['wheel']} is crapkit {version}, but the staged tree's pyproject.toml says "
                      f"{record['version']}")
    return {**record, **files}


def _build_into(record: dict, out: Path, python: str) -> dict:
    built = build(out / "staged", out / "dist", python)
    return {**record, "wheel": _artifact(built, ".whl"), "sdist": _artifact(built, ".tar.gz"),
            "source": "built", "artifacts": _artifacts(out / "dist")}


def candidate(tree: Path, out: Path, lock: Path, python: str = sys.executable,
              build_dist: bool = True, prebuilt: Path | None = None) -> dict:
    """Write out/candidate.json. With prebuilt, install that directory's files
    and build and stamp nothing; Refused names what does not match."""
    if prebuilt is not None:
        record = _install_prebuilt(tree, out, lock, prebuilt)
    else:
        record = stage(tree, out, lock)
        record = _build_into(record, out, python) if build_dist else record
    (out / "candidate.json").write_text(json.dumps(record, indent=2, sort_keys=True) + "\n",
                                        encoding="utf-8")
    return record


def summary(record: dict) -> str:
    if "wheel" not in record:
        return f"candidate: crapkit {record['version']} (not built; source_hash {record['source_hash']})"
    if record["source"] == "prebuilt":
        return (f"candidate: crapkit {record['version']} (pre-built {record['wheel']}, {record['sdist']}; "
                f"each sha256 matches {SUMS})")
    return f"candidate: crapkit {record['version']} ({record['wheel']}, {record['sdist']})"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tree", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--lock", type=Path, default=HERE / "wheelhouse.lock")
    what = parser.add_mutually_exclusive_group()
    what.add_argument("--no-build", action="store_true",
                      help="stage and hash the tree only; candidate.json names no artifact")
    what.add_argument("--prebuilt", type=Path, metavar="DIR",
                      help="install DIR's wheel and sdist, checked against its SHA256SUMS; build and stamp nothing")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        record = candidate(args.tree, args.out, args.lock, build_dist=not args.no_build, prebuilt=args.prebuilt)
    except Refused as refusal:
        print(f"candidate: refused: {refusal}", file=sys.stderr)
        return 1
    print(summary(record))
    return 0


if __name__ == "__main__":
    sys.exit(main())
