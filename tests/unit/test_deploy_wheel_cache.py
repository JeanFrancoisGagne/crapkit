"""tools/deploy/lock.py's wheel cache.

`lock.fetch` reads every wheelhouse file through one cache directory, so a
deploy run downloads each file once per lock change instead of once per job:
a cached file whose bytes hash to the pinned sha256 is copied from the cache,
a miss downloads once and fills it, and a file no lock row names leaves it. A
fetch that reads the cache rewrites its last-read file, and
`lock.py --prune-cache --idle-days N` removes a cache nobody read for N days.
run.py fetches an image's wheelhouse on the host the same way and hands it to
the Dockerfile as a build context, so no image build downloads a wheel.
"""
import hashlib
import io
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

ROOT =Path(__file__).resolve().parents[2]
sys.path.append(str(ROOT / "tools" / "deploy"))

import lock  # noqa: E402
import pins as pinsfile  # noqa: E402
import run  # noqa: E402

PINS = pinsfile.load()
FILES = {"a-1-py3-none-any.whl": b"wheel a", "b-2-py3-none-any.whl": b"wheel b"}
DAY = 86400


def _lock(files=FILES, rows=("r",)):
    return {"file": [{"name": name, "url": f"https://files.example/{name}", "rows": list(rows),
                      "sha256": hashlib.sha256(raw).hexdigest()} for name, raw in files.items()]}


class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _opener(served=FILES):
    """An opener that serves each file's bytes by the name ending its URL and records every call."""
    calls = []

    def opener(url):
        calls.append(url.rsplit("/", 1)[1])
        return _Response(served[calls[-1]])
    return opener, calls


def _age(path: Path, days: float) -> None:
    then = time.time() - days * DAY
    os.utime(path, (then, then))


def test_two_fetches_into_two_empty_destinations_download_each_file_once(tmp_path, capsys):
    opener, calls = _opener()
    cache = tmp_path / "cache"

    lock.fetch(_lock(), {"r"}, tmp_path / "one", opener, cache=cache)
    second = lock.fetch(_lock(), {"r"}, tmp_path / "two", opener, cache=cache)

    assert sorted(calls) == sorted(FILES)
    assert {path.name: path.read_bytes() for path in second} == FILES
    assert capsys.readouterr().out.splitlines() == ["lock: fetched 2, reused 0", "lock: fetched 0, reused 2"]


def test_a_cache_file_whose_bytes_miss_its_sha256_is_downloaded_again_and_replaced(tmp_path, capsys):
    opener, calls = _opener()
    cache = tmp_path / "cache"
    lock.fetch(_lock(), {"r"}, tmp_path / "one", opener, cache=cache)
    (cache / "a-1-py3-none-any.whl").write_bytes(b"a torn download")

    lock.fetch(_lock(), {"r"}, tmp_path / "two", opener, cache=cache)

    assert sorted(calls) == sorted([*FILES, "a-1-py3-none-any.whl"])
    assert (cache / "a-1-py3-none-any.whl").read_bytes() == FILES["a-1-py3-none-any.whl"]
    assert (tmp_path / "two" / "a-1-py3-none-any.whl").read_bytes() == FILES["a-1-py3-none-any.whl"]
    assert capsys.readouterr().out.splitlines()[-1] == "lock: fetched 1, reused 1"


def test_a_cache_file_no_lock_row_names_is_removed_and_another_rows_file_stays(tmp_path):
    other = {"c-3-cp312-win_amd64.whl": b"wheel c"}
    full = {"file": _lock()["file"] + _lock(other, rows=("windows",))["file"]}
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "old-0.1-py3-none-any.whl").write_bytes(b"an older lock's wheel")
    (cache / "c-3-cp312-win_amd64.whl").write_bytes(b"wheel c")

    lock.fetch(full, {"r"}, tmp_path / "dest", _opener()[0], cache=cache)

    assert sorted(path.name for path in cache.iterdir()) == [
        "a-1-py3-none-any.whl", "b-2-py3-none-any.whl", "c-3-cp312-win_amd64.whl", "last-read"]
    assert sorted(path.name for path in (tmp_path / "dest").iterdir()) == sorted(FILES)


def test_the_prune_keeps_a_part_another_fetch_writes_and_removes_one_a_killed_fetch_left(tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "a-1-py3-none-any.whl.in-flight.part").write_bytes(b"a copy another fetch is writing")
    left = cache / "a-1-py3-none-any.whl.killed.part"
    left.write_bytes(b"a copy a killed fetch left")
    _age(left, 2 / 24)

    lock.fetch(_lock(), {"r"}, tmp_path / "dest", _opener()[0], cache=cache)

    assert sorted(path.name for path in cache.iterdir()) == [
        "a-1-py3-none-any.whl", "a-1-py3-none-any.whl.in-flight.part", "b-2-py3-none-any.whl", "last-read"]


@pytest.mark.parametrize("error", [PermissionError, FileNotFoundError])
def test_a_cached_file_another_fetch_holds_or_removed_first_stays_for_a_later_prune(tmp_path, monkeypatch, error):
    """Windows refuses to remove a file another process has open; on any OS a
    second prune can remove a file first. Neither stops this fetch."""
    cache = tmp_path / "cache"
    cache.mkdir()
    held = cache / "old-0.1-py3-none-any.whl"
    held.write_bytes(b"an older lock's wheel")
    unlink = Path.unlink

    def guarded(path, *args, **kwargs):
        if path == held:
            raise error(str(path))
        return unlink(path, *args, **kwargs)
    monkeypatch.setattr(Path, "unlink", guarded)

    kept = lock.fetch(_lock(), {"r"}, tmp_path / "dest", _opener()[0], cache=cache)

    assert {path.name: path.read_bytes() for path in kept} == FILES
    assert held.exists()


class _Slow(_Response):
    """A response that runs `during` at its second read, as a fetch that
    another process starts mid-download would."""

    def __init__(self, raw, during):
        super().__init__(raw)
        self.during, self.reads = during, 0

    def read(self, *args):
        self.reads += 1
        if self.reads == 2:
            self.during()
        return super().read(*args)


BIG = {"a-1-py3-none-any.whl": b"a" * (2 << 20)}  # over copyfileobj's 1 MiB block, so it reads twice


@pytest.mark.parametrize("second", [{"b-2-py3-none-any.whl": b"wheel b"}, BIG], ids=["another lock", "the same lock"])
def test_a_fetch_that_runs_while_another_downloads_on_one_cache_leaves_both_whole(tmp_path, second):
    """Each fetch downloads into its own destination and stores into the cache
    through a .part of its own, so the second fetch's prune and store never
    touch the first one's download."""
    cache = tmp_path / "cache"
    done = {}

    def run_second():
        done["two"] = lock.fetch(_lock(second), {"r"}, tmp_path / "two", _opener(second)[0], cache=cache)

    one = lock.fetch(_lock(BIG), {"r"}, tmp_path / "one", lambda url: _Slow(BIG[url.rsplit("/", 1)[1]], run_second),
                     cache=cache)

    assert {path.name: path.read_bytes() for path in one} == BIG
    assert {path.name: path.read_bytes() for path in done["two"]} == second
    assert sorted(path.name for path in cache.iterdir()) == sorted([*BIG, "last-read"])


def test_a_download_whose_bytes_miss_the_pinned_sha256_is_still_refused(tmp_path):
    opener, _ = _opener({name: b"not the pinned bytes" for name in FILES})
    cache = tmp_path / "cache"

    with pytest.raises(SystemExit, match="a-1-py3-none-any.whl does not match its pinned sha256"):
        lock.fetch(_lock(), {"r"}, tmp_path / "dest", opener, cache=cache)
    assert sorted(path.name for path in cache.iterdir()) == ["last-read"]
    assert list((tmp_path / "dest").iterdir()) == []


def test_a_destination_that_holds_every_file_leaves_the_cache_untouched(tmp_path, capsys):
    """Nothing is read from the cache, so nothing stamps or prunes it: a test
    or a kept toolchain root never empties a cache another lock filled."""
    dest = tmp_path / "dest"
    lock.fetch(_lock(), {"r"}, dest, _opener()[0], cache=tmp_path / "filled")
    cache = tmp_path / "another"

    lock.fetch(_lock(), {"r"}, dest, opener=None, cache=cache)

    assert not cache.exists()
    assert capsys.readouterr().out.splitlines()[-1] == "lock: fetched 0, reused 2"


def test_a_fetch_that_reads_the_cache_rewrites_last_read(tmp_path):
    cache = tmp_path / "cache"
    lock.fetch(_lock(), {"r"}, tmp_path / "one", _opener()[0], cache=cache)
    _age(cache / "last-read", 15)

    lock.fetch(_lock(), {"r"}, tmp_path / "two", opener=None, cache=cache)

    assert time.time() - (cache / "last-read").stat().st_mtime < DAY


@pytest.mark.parametrize("days, kept", [(15, False), (13, True)])
def test_prune_cache_removes_a_cache_idle_past_the_limit_and_keeps_a_younger_one(tmp_path, monkeypatch, capsys,
                                                                                days, kept):
    cache = tmp_path / "cache"
    lock.fetch(_lock(), {"r"}, tmp_path / "dest", _opener()[0], cache=cache)
    _age(cache / "last-read", days)
    monkeypatch.setenv(lock.CACHE_ENV, str(cache))

    assert lock.main(["--prune-cache", "--idle-days", "14"]) == 0
    assert cache.exists() is kept
    assert capsys.readouterr().out.splitlines()[-1].startswith(f"lock: {'kept' if kept else 'removed'} {cache}")


def test_prune_cache_keeps_a_directory_no_fetch_stamped(tmp_path, monkeypatch, capsys):
    cache = tmp_path / "cache"
    cache.mkdir()
    monkeypatch.setenv(lock.CACHE_ENV, str(cache))

    assert lock.main(["--prune-cache"]) == 0
    assert cache.exists() and "no last-read" in capsys.readouterr().out


def test_the_cache_is_the_environments_directory_else_one_under_the_user_cache(tmp_path, monkeypatch):
    monkeypatch.setenv(lock.CACHE_ENV, str(tmp_path / "wheels"))
    assert lock.cache_dir() == tmp_path / "wheels"

    monkeypatch.delenv(lock.CACHE_ENV)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    expected = {"nt": tmp_path / "local"}.get(os.name) or tmp_path / "home" / (
        "Library/Caches" if sys.platform == "darwin" else ".cache")
    assert lock.cache_dir() == expected / "crapkit-deploy-wheels"


def test_a_fetch_with_no_cache_given_reads_the_environments_directory(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv(lock.CACHE_ENV, str(tmp_path / "wheels"))

    lock.fetch(_lock(), {"r"}, tmp_path / "dest", _opener()[0])

    assert sorted(path.name for path in (tmp_path / "wheels").iterdir()) == sorted([*FILES, "last-read"])


# --- the image build's wheelhouse ---------------------------------------------------

def _build(monkeypatch, tmp_path, image, code=0):
    """run.build(image) with docker stood in and lock.fetch recorded. Returns
    the fetches, each build argv, and what the wheels folder held during each build."""
    stand_ins = {"unchanged": lambda *a: False, "choose_builder": lambda *a: "b", "disk_usage": lambda: "",
                 "emulation_problem": lambda pins, image: None, "unpack": lambda tag: None,
                 "image_size": lambda tag: 1}
    for name, stand_in in stand_ins.items():
        monkeypatch.setattr(run, name, stand_in)
    fetches, builds, held = [], [], []

    def fetch(lock_data, rows, dest, *args, **kwargs):
        fetches.append((rows, dest))
        dest.mkdir(parents=True)
        (dest / "w-1-py3-none-any.whl").write_bytes(b"w")
        return [dest / "w-1-py3-none-any.whl"]

    def docker(argv, stdout=None, **kwargs):
        builds.append(argv)
        held.append(sorted(path.name for path in fetches[-1][1].iterdir()))
        return subprocess.CompletedProcess(argv, code)
    monkeypatch.setattr(run.lock, "fetch", fetch)
    monkeypatch.setattr(run.subprocess, "run", docker)
    run.build(PINS, image, "local", False, tmp_path)
    return fetches, builds, held


@pytest.mark.parametrize("image, arch", [("core", "x86_64"), ("cells-arm64", "aarch64")])
def test_an_image_build_takes_the_wheelhouse_the_host_fetched_as_a_build_context(monkeypatch, tmp_path,
                                                                                  image, arch):
    wheels = tmp_path / f"wheels-{arch}"

    fetches, builds, held = _build(monkeypatch, tmp_path, image)

    assert fetches == [(lock.row_names(PINS, "linux", arch), wheels)]
    assert f"--build-context={run.WHEELS_CONTEXT}={wheels}" in builds[0]
    assert held == [["w-1-py3-none-any.whl"]]
    assert not wheels.exists()


def test_a_failed_build_still_removes_the_wheels_it_fetched(monkeypatch, tmp_path):
    """<out> is the job's artifact, so a wheelhouse left there would upload with it."""
    with pytest.raises(SystemExit, match="building core exited 1"):
        _build(monkeypatch, tmp_path, "core", code=1)

    assert not (tmp_path / "wheels-x86_64").exists()


def test_an_unchanged_image_fetches_no_wheel(monkeypatch, tmp_path):
    monkeypatch.setattr(run, "image_label", lambda tag: run.inputs_fingerprint(PINS, "core"))
    monkeypatch.setattr(run, "image_size", lambda tag: 1)
    monkeypatch.setattr(run.lock, "fetch", lambda *a, **k: pytest.fail("an unchanged image fetched wheels"))

    assert run.build(PINS, "core", "local", False, tmp_path)["skipped"] == "inputs unchanged"


def test_the_dockerfile_copies_from_no_context_but_the_wheelhouse_run_passes_and_downloads_nothing():
    text = run.DOCKERFILE.read_text(encoding="utf-8")
    stages = set(re.findall(r"^FROM \S+ AS (\S+)", text, re.MULTILINE))
    sources = set(re.findall(r"^COPY --from=(\S+)", text, re.MULTILINE))
    wheelhouse = text.split(" AS wheelhouse\n", 1)[1].split("\nFROM ", 1)[0]

    assert sources - stages == {run.WHEELS_CONTEXT}
    assert f"COPY --from={run.WHEELS_CONTEXT} " in wheelhouse and "lock.py" not in wheelhouse


# --- the workflows' wheel cache -----------------------------------------------------

WHEELS_KEY = "deploy-wheels-${{ runner.os }}-${{ runner.arch }}-"


def _image_jobs():
    """Each job of ci.yml and deploy.yml that sets up buildx, so builds an image."""
    for workflow in ("ci.yml", "deploy.yml"):
        jobs = yaml.safe_load((ROOT / ".github" / "workflows" / workflow).read_text(encoding="utf-8"))["jobs"]
        for name, job in jobs.items():
            if any(step.get("uses", "").startswith("docker/setup-buildx-action@") for step in job["steps"]):
                yield pytest.param(job["steps"], id=f"{workflow}:{name}")


@pytest.mark.parametrize("steps", list(_image_jobs()))
def test_every_job_that_builds_an_image_restores_the_wheel_cache_before_it_builds(steps):
    """run.py fetches an image's wheelhouse on the runner, and a gha build cache
    keeps no stage, so a job with no wheel cache downloads every file each run."""
    caches = [index for index, step in enumerate(steps)
              if step.get("uses", "").startswith("actions/cache@") and step["with"]["key"].startswith(WHEELS_KEY)]
    builds = [index for index, step in enumerate(steps) if "tools/deploy/run.py" in step.get("run", "")]

    assert caches and builds and caches[0] < builds[0]
    assert steps[caches[0]]["with"] == {"path": "~/.cache/crapkit-deploy-wheels",
                                        "key": WHEELS_KEY + "${{ hashFiles('tools/deploy/wheelhouse.lock') }}",
                                        "restore-keys": WHEELS_KEY}
