"""The wheelhouse lock and the image manifest.

    python tools/deploy/lock.py                  resolve pins.toml [wheelhouse] into wheelhouse.lock
    python tools/deploy/lock.py --check          the lock covers pins.toml; online, nothing newer on PyPI
                                                 except what an == pin in pyproject.toml holds
    python tools/deploy/lock.py --check --offline   the coverage half only
    python tools/deploy/lock.py fetch --os linux --arch x86_64 --dest /opt/wheelhouse
    python tools/deploy/lock.py --prune-cache [--idle-days 14]
    python tools/deploy/lock.py manifest --image crapkit-deploy:core [--image ...]
    python tools/deploy/lock.py manifest --check --image crapkit-deploy:core

image-manifest.lock holds one block per image, headed `# image: <tag>`. A
refresh replaces the blocks of the images it names and keeps the rest; a
check prints the diff between an image and its block and writes nothing. A
block is named crapkit-deploy:<image> whatever repository the image was
tagged under ($CRAPKIT_DEPLOY_REPO in run.py).

Resolution runs `uv pip compile` once per requirement set and wheelhouse row,
so environment markers are read for the target platform, not the host. Each
pinned name==version then takes its best wheel for the row from PyPI's JSON
API, with the URL and sha256 PyPI serves. `fetch` downloads exactly those files
and refuses any whose sha256 differs, which is how a Linux image and a Windows
toolchain get the same wheelhouse. Resolving needs uv, network and the
`packaging` module; fetching needs only the standard library.

`fetch` reads every file through the wheel cache, $CRAPKIT_DEPLOY_WHEEL_CACHE
or crapkit-deploy-wheels in the user cache directory, so a host downloads each
file once per lock change: a cached file whose bytes hash to its pinned sha256
is copied from there, a miss downloads once into the destination and is
then stored in the cache, and a file no lock row names leaves it. Two fetches at once on
one cache each download into their own destination. It prints `lock: fetched N, reused M`. A fetch that reads the
cache rewrites its last-read file, and --prune-cache removes the cache once
that file is older than --idle-days (default 14). deploy.yml keeps the cache
with actions/cache; a host that keeps one runs --prune-cache on a schedule.
run.py fetches an image's wheelhouse on the host the same way and passes it to
the Dockerfile's wheelhouse stage as the `wheels` build context.

The online check reads the repository's pyproject.toml. A project its
[project] dependencies pin with == is held on purpose: a newer release on PyPI
prints one line and counts no problem, and a lock at another version than the
pin is the problem. The offline check and `fetch` read no pyproject.toml.
"""
from __future__ import annotations

import argparse
import contextlib
import difflib
import hashlib
import http.client
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import time
import tomllib
import urllib.error
import urllib.request
from pathlib import Path

import pins as pinsfile

HERE = Path(__file__).resolve().parent
LOCK = HERE / "wheelhouse.lock"
MANIFEST = HERE / "image-manifest.lock"
PYPROJECT = HERE.parents[1] / "pyproject.toml"
PYPI = "https://pypi.org/pypi"
UV_PLATFORM = {("linux", "x86_64"): "x86_64-manylinux_2_28", ("linux", "aarch64"): "aarch64-manylinux_2_28",
               ("windows", "x86_64"): "x86_64-pc-windows-msvc", ("macos", "aarch64"): "aarch64-apple-darwin"}
# glibc 2.17 through trixie's 2.41, newest first; macOS 11 through 15.
PLATFORMS = {
    ("linux", "x86_64"): [f"manylinux_2_{m}_x86_64" for m in range(41, 16, -1)] + ["manylinux2014_x86_64"],
    ("linux", "aarch64"): [f"manylinux_2_{m}_aarch64" for m in range(41, 16, -1)] + ["manylinux2014_aarch64"],
    ("windows", "x86_64"): ["win_amd64"],
    ("macos", "aarch64"): [f"macosx_{v}_0_{a}" for v in range(15, 10, -1) for a in ("arm64", "universal2")],
}


# --- resolving -------------------------------------------------------------

def requirement_sets(pins: dict, newest: str) -> list[list[str]]:
    """One resolution per old release, the newest release, lizard, and each tool set."""
    wheelhouse = pins["wheelhouse"]
    releases = [*wheelhouse["crapkit"], newest]
    return ([[f"crapkit[py]=={version}"] for version in releases]
            + [[f"lizard=={wheelhouse['lizard']}"]] + [list(tools) for tools in wheelhouse["sets"]])


def compile_set(row: dict, requirements: list[str]) -> list[tuple[str, str]]:
    """name==version pairs uv resolves for this row's interpreter and platform."""
    argv = ["uv", "pip", "compile", "--quiet", "--no-header", "--no-annotate", "--python-version",
            row["python"], "--python-platform", UV_PLATFORM[(row["os"], row["arch"])], "-"]
    out = subprocess.run(argv, input="\n".join(requirements), capture_output=True, text=True,
                         check=True).stdout
    return [tuple(line.split("==", 1)) for line in out.splitlines() if "==" in line]


# Python's own User-Agent gets a 403 from the Cursor agent's CDN; curl and any
# named client get the file.
USER_AGENT = "crapkit-deploy (tools/deploy)"


def urlopen(url: str):
    """urllib's urlopen under a User-Agent every pinned download host serves."""
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": USER_AGENT}))


def _json(url: str) -> dict:
    with urlopen(url) as response:
        return json.load(response)


def release_files(name: str, version: str, cache: dict) -> list[dict]:
    key = (name.lower(), version)
    if key not in cache:
        cache[key] = _json(f"{PYPI}/{name}/{version}/json")["urls"]
    return cache[key]


def supported_tags(row: dict) -> list:
    from packaging import tags
    version = tuple(int(part) for part in row["python"].split("."))
    platforms = PLATFORMS[(row["os"], row["arch"])]
    return [*tags.cpython_tags(version, platforms=platforms),
            *tags.compatible_tags(version, platforms=platforms)]


def _rank(filename: str, ranks: dict) -> int:
    from packaging.utils import parse_wheel_filename
    wheel_tags = parse_wheel_filename(filename)[3]
    return min((ranks[tag] for tag in wheel_tags if tag in ranks), default=len(ranks))


def _ranked_wheels(files: list[dict], ranks: dict) -> list[tuple]:
    return [(_rank(f["filename"], ranks), f["filename"], f) for f in files if f["filename"].endswith(".whl")]


def _sdist(files: list[dict]) -> dict | None:
    return next((f for f in files if f["packagetype"] == "sdist"), None)


def best_file(files: list[dict], ranks: dict) -> dict | None:
    """The row's most specific compatible wheel, or the sdist when no wheel fits."""
    fitting = sorted(item for item in _ranked_wheels(files, ranks) if item[0] < len(ranks))
    return fitting[0][2] if fitting else _sdist(files)


def _entry(chosen: dict, name: str, version: str) -> dict:
    return {"name": chosen["filename"], "project": name, "version": version,
            "url": chosen["url"], "sha256": chosen["digests"]["sha256"], "rows": []}


def _lock_one(row: dict, name: str, version: str, ranks: dict, cache: dict, files: dict) -> None:
    chosen = best_file(release_files(name, version, cache), ranks)
    if chosen is None:
        raise SystemExit(f"lock: {name}=={version} has no file for {row['name']}")
    entry = files.setdefault(chosen["filename"], _entry(chosen, name, version))
    if row["name"] not in entry["rows"]:
        entry["rows"].append(row["name"])


def lock_row(row: dict, sets: list[list[str]], cache: dict, files: dict) -> None:
    ranks = {tag: index for index, tag in enumerate(supported_tags(row))}
    for requirements in sets:
        for name, version in compile_set(row, requirements):
            _lock_one(row, name, version, ranks, cache, files)


def newest_release(project: str) -> str:
    return _json(f"{PYPI}/{project}/json")["info"]["version"]


def resolve(pins: dict) -> dict:
    newest = newest_release("crapkit")
    sets = requirement_sets(pins, newest)
    files, cache = {}, {}
    for row in pins["wheelhouse"]["row"]:
        lock_row(row, sets, cache, files)
    return {"newest": {"crapkit": newest, "lizard": pins["wheelhouse"]["lizard"]},
            "file": sorted(files.values(), key=lambda entry: entry["name"])}


# --- the lock file ----------------------------------------------------------

def _toml_value(value) -> str:
    return json.dumps(value) if not isinstance(value, list) else "[" + ", ".join(map(json.dumps, value)) + "]"


def dumps(lock: dict) -> str:
    lines = ["# Generated by tools/deploy/lock.py from pins.toml. Do not edit by hand.",
             "[newest]", *(f"{key} = {_toml_value(value)}" for key, value in lock["newest"].items())]
    for entry in lock["file"]:
        lines += ["", "[[file]]", *(f"{key} = {_toml_value(entry[key])}" for key in
                                   ("name", "project", "version", "url", "sha256", "rows"))]
    return "\n".join(lines) + "\n"


def read(path: Path = LOCK) -> dict:
    return tomllib.loads(path.read_text(encoding="utf-8"))


# --- checking ---------------------------------------------------------------

def _row_projects(lock: dict, row: str) -> set[tuple[str, str]]:
    return {(entry["project"].lower(), entry["version"]) for entry in lock["file"] if row in entry["rows"]}


def coverage_problems(pins: dict, lock: dict) -> list[str]:
    """Every row holds every pinned crapkit release, the newest one and lizard."""
    wanted = [("crapkit", version) for version in [*pins["wheelhouse"]["crapkit"], lock["newest"]["crapkit"]]]
    wanted.append(("lizard", pins["wheelhouse"]["lizard"]))
    problems = []
    for row in pins["wheelhouse"]["row"]:
        held = _row_projects(lock, row["name"])
        problems += [f"{row['name']}: no {name}=={version}" for name, version in wanted
                     if (name, version) not in held]
    return problems


# A bare name==version. A range, a wildcard, a second specifier, extras or a
# marker is no exact pin here, so that project drifts as an unpinned one does.
EXACT_PIN = re.compile(r"([A-Za-z0-9._-]+)\s*==\s*([A-Za-z0-9.!+_-]+)")


def exact_pins(pyproject: Path) -> dict[str, str]:
    """project -> version for each [project] dependency pinned with ==."""
    dependencies = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["dependencies"]
    pinned = (EXACT_PIN.fullmatch(dependency) for dependency in dependencies)
    return {match[1].lower(): match[2] for match in pinned if match}


def _say(line: str) -> None:
    print(f"lock: {line}", file=sys.stderr)


def _pinned_drift(project: str, locked: str, released: str, pin: str) -> list[str]:
    """An == pin holds its project: a lock at another version is the problem,
    and a newer release on PyPI is only said, so the news still shows."""
    if locked != pin:
        return [f"{project}: pyproject.toml holds {pin}; the lock names {locked}"]
    if released != pin:
        _say(f"{project} {released} is on PyPI; pyproject.toml holds {pin}")
    return []


def drift_problems(lock: dict, newest=newest_release, pyproject: Path = PYPROJECT) -> list[str]:
    """A newer crapkit or lizard on PyPI than the lock names, save a project
    pyproject.toml pins with ==, which _pinned_drift judges."""
    held = exact_pins(pyproject)
    problems = []
    for project, locked in lock["newest"].items():
        released = newest(project)
        if project in held:
            problems += _pinned_drift(project, locked, released, held[project])
        elif released != locked:
            problems.append(f"{project} {released} is on PyPI; the lock names {locked}")
    return problems


def check(pins: dict, lock: dict, offline: bool, pyproject: Path = PYPROJECT) -> list[str]:
    problems = coverage_problems(pins, lock)
    return problems if offline else problems + drift_problems(lock, pyproject=pyproject)


# --- fetching ---------------------------------------------------------------

def row_names(pins: dict, os_name: str, arch: str) -> set[str]:
    return {row["name"] for row in pins["wheelhouse"]["row"] if (row["os"], row["arch"]) == (os_name, arch)}


def select(lock: dict, rows: set[str]) -> list[dict]:
    return [entry for entry in lock["file"] if rows.intersection(entry["rows"])]


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


# A deploy image job failed its build when one TLS connection to PyPI dropped
# mid-download; a second request clears that. Waits between the 3 attempts.
FETCH_WAITS = (2, 5)
TRANSIENT_ERRORS = (urllib.error.URLError, ConnectionError, TimeoutError, ssl.SSLEOFError, http.client.IncompleteRead)
wait = time.sleep


def transient(error: BaseException) -> bool:
    """A download error a second request can clear: a dropped or timed-out
    connection (a TLS EOF raises SSLEOFError bare when it comes mid-body), or an
    HTTP 429 or 5xx. A 404 or 403 answers the same again."""
    if isinstance(error, urllib.error.HTTPError):
        return error.code == 429 or error.code >= 500
    return isinstance(error, TRANSIENT_ERRORS)


def download(url: str, partial: Path, opener=urlopen) -> None:
    """url's bytes into partial, written from the start on each attempt."""
    for pause in (*FETCH_WAITS, None):
        try:
            with opener(url) as response, partial.open("wb") as out:
                shutil.copyfileobj(response, out, 1 << 20)
            return
        except (OSError, http.client.HTTPException) as error:
            if pause is None or not transient(error):
                raise
        wait(pause)


def _holds(path: Path, entry: dict) -> bool:
    return path.exists() and sha256(path) == entry["sha256"]


def fetch_one(entry: dict, dest: Path, opener=urlopen) -> Path:
    """Download one lock entry into dest, or keep a file already holding its bytes."""
    target = dest / entry["name"]
    if _holds(target, entry):
        return target
    dest.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(target.suffix + ".part")
    download(entry["url"], partial, opener)
    if sha256(partial) != entry["sha256"]:
        partial.unlink()
        raise SystemExit(f"lock: {entry['name']} does not match its pinned sha256")
    return partial.replace(target)


# --- the wheel cache ------------------------------------------------------------

CACHE_ENV = "CRAPKIT_DEPLOY_WHEEL_CACHE"
LAST_READ = "last-read"


def user_cache() -> Path:
    """The OS's per-user cache directory, the one toolchain.py's root sits in."""
    if os.name == "nt":
        return Path(os.environ["LOCALAPPDATA"])
    return Path.home() / ("Library/Caches" if sys.platform == "darwin" else ".cache")


def cache_dir() -> Path:
    """$CRAPKIT_DEPLOY_WHEEL_CACHE, else crapkit-deploy-wheels in the user cache directory."""
    return Path(os.environ.get(CACHE_ENV) or user_cache() / "crapkit-deploy-wheels")


# A .part in the cache younger than this is another fetch's copy in flight;
# an older one is what a killed fetch left, and the prune removes it.
PART_IDLE = 3600


def _store(path: Path, cache: Path) -> None:
    """Copy a verified download into the cache through this process's own .part,
    so a fetch running at the same time never writes into it."""
    partial = cache / f"{path.name}.{os.getpid()}.part"
    shutil.copyfile(path, partial)
    partial.replace(cache / path.name)


def _copy_through_cache(entry: dict, dest: Path, cache: Path, opener) -> bool:
    """Put entry's file in dest from the cache, else download it into dest and
    store it in the cache; True when it downloaded. Copying before hashing
    reads the cached file once, so another fetch's prune that removes it
    between a check and a copy costs a download, never a crash."""
    target = dest / entry["name"]
    with contextlib.suppress(FileNotFoundError):
        shutil.copyfile(cache / entry["name"], target)
    if _holds(target, entry):
        return False
    _store(fetch_one(entry, dest, opener), cache)
    return True


def _in_flight(path: Path) -> bool:
    return path.suffix == ".part" and time.time() - path.stat().st_mtime < PART_IDLE


def _prune(cache: Path, names: set[str]) -> None:
    """Remove each cached file whose name is not in names, except another
    fetch's .part in flight. A file another fetch holds open (Windows refuses to remove it)
    or removed first stays for a later prune."""
    for path in cache.iterdir():
        with contextlib.suppress(FileNotFoundError, PermissionError):
            if path.name not in names and not _in_flight(path):
                path.unlink()


def _from_cache(lock: dict, entries: list[dict], dest: Path, cache: Path | None, opener) -> int:
    """Put entries' files in dest through the cache, stamp its last-read and
    drop each cached file no lock row names; the number downloaded."""
    cache = cache or cache_dir()
    cache.mkdir(parents=True, exist_ok=True)
    (cache / LAST_READ).write_text(time.strftime("%Y-%m-%dT%H:%M:%SZ\n", time.gmtime()), encoding="utf-8")
    fetched = sum(_copy_through_cache(entry, dest, cache, opener) for entry in entries)
    _prune(cache, {LAST_READ, *(entry["name"] for entry in lock["file"])})
    return fetched


def fetch(lock: dict, rows: set[str], dest: Path, opener=urlopen, *, cache: Path | None = None) -> list[Path]:
    """dest holds exactly the rows' files, read through the wheel cache
    (cache_dir() unless given): a wheel an older lock named is removed, or pip
    would still find it. A dest that already holds every file leaves the
    cache unread, so nothing stamps or prunes it."""
    dest.mkdir(parents=True, exist_ok=True)
    entries = select(lock, rows)
    kept = [dest / entry["name"] for entry in entries]
    missing = [entry for entry, path in zip(entries, kept) if not _holds(path, entry)]
    fetched = _from_cache(lock, missing, dest, cache, opener) if missing else 0
    for stale in set(dest.iterdir()) - set(kept):
        stale.unlink()
    print(f"lock: fetched {fetched}, reused {len(entries) - fetched}")
    return kept


def prune_cache(cache: Path, idle_days: int) -> str:
    """Remove the cache once its last-read file is older than idle_days; what happened, in one line."""
    marker = cache / LAST_READ
    if not marker.exists():
        return f"no {LAST_READ} in {cache}; nothing removed"
    idle = (time.time() - marker.stat().st_mtime) / 86400
    if idle <= idle_days:
        return f"kept {cache}: last read {idle:.1f} days ago, within {idle_days}"
    shutil.rmtree(cache)
    return f"removed {cache}: last read {idle:.1f} days ago, over {idle_days}"


# --- the image manifest -------------------------------------------------------

def manifest(image: str) -> str:
    """What `entry.sh manifest` prints inside `image`, offline: tool versions,
    dpkg-query -W, npm ls per prefix, the runner's pip freeze and the sha256 of
    every wheel and fetched binary."""
    argv = ["docker", "run", "--rm", "--network", "none", *pinsfile.platform_flags(image), image, "manifest"]
    # UTF-8 whatever this host's code page is, so Windows records what Linux does.
    return subprocess.run(argv, capture_output=True, check=True).stdout.decode("utf-8")


MANIFEST_HEADER = "# image: "


def manifest_blocks(text: str) -> dict[str, str]:
    """image-manifest.lock as image tag -> the manifest recorded for it."""
    blocks, name = {}, None
    for line in text.splitlines(keepends=True):
        if line.startswith(MANIFEST_HEADER):
            name = line[len(MANIFEST_HEADER):].strip()
            blocks[name] = ""
        elif name is not None:
            blocks[name] += line
    return blocks


def manifest_text(blocks: dict[str, str]) -> str:
    return "".join(f"{MANIFEST_HEADER}{name}\n{body}" for name, body in sorted(blocks.items()))


def manifest_diff(image: str, recorded: str, built: str) -> list[str]:
    return list(difflib.unified_diff(recorded.splitlines(), built.splitlines(), f"image-manifest.lock [{image}]",
                                     image, lineterm=""))


def _recorded(path: Path) -> dict[str, str]:
    return manifest_blocks(path.read_text(encoding="utf-8")) if path.exists() else {}


def block_name(tag: str) -> str:
    """The manifest block an image tag records into: <any repo>:core -> crapkit-deploy:core."""
    return "crapkit-deploy:" + tag.rsplit(":", 1)[1]


def _check_manifest(recorded: dict[str, str], built: dict[str, str]) -> int:
    diff = [line for image, text in built.items() for line in manifest_diff(image, recorded.get(image, ""), text)]
    print("\n".join(diff), file=sys.stderr)
    return 1 if diff else 0


def _do_manifest(args) -> int:
    recorded = _recorded(args.manifest)
    built = {block_name(image): manifest(image) for image in args.image or ["crapkit-deploy:core"]}
    if args.check:
        return _check_manifest(recorded, built)
    args.manifest.write_text(manifest_text({**recorded, **built}), encoding="utf-8", newline="\n")
    return 0


# --- command line ------------------------------------------------------------

def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("action", nargs="?", default="lock", choices=["lock", "fetch", "manifest"])
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--os", dest="os_name", default="linux")
    parser.add_argument("--arch", default="x86_64")
    parser.add_argument("--dest", type=Path)
    parser.add_argument("--image", action="append", help="manifest: an image tag (repeatable; default core)")
    parser.add_argument("--pins", type=Path, default=pinsfile.PINS)
    parser.add_argument("--lock", type=Path, default=LOCK)
    parser.add_argument("--manifest", type=Path, default=MANIFEST)
    parser.add_argument("--prune-cache", action="store_true",
                        help="remove the wheel cache when no fetch read it for --idle-days")
    parser.add_argument("--idle-days", type=int, default=14)
    return parser


def _report(problems: list[str]) -> int:
    for problem in problems:
        _say(problem)
    print("lock: OK" if not problems else f"lock: {len(problems)} problem(s)")
    return 1 if problems else 0


def _do_fetch(args, pins: dict) -> int:
    fetch(read(args.lock), row_names(pins, args.os_name, args.arch), args.dest)
    return 0


def _do_lock(args, pins: dict) -> int:
    if args.check:
        return _report(check(pins, read(args.lock), args.offline))
    args.lock.write_text(dumps(resolve(pins)), encoding="utf-8", newline="\n")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.prune_cache:
        print(f"lock: {prune_cache(cache_dir(), args.idle_days)}")
        return 0
    pins = pinsfile.load(args.pins)
    if args.action == "fetch":
        return _do_fetch(args, pins)
    if args.action == "manifest":
        return _do_manifest(args)
    return _do_lock(args, pins)


if __name__ == "__main__":
    sys.exit(main())
