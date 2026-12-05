"""The accuracy suite reads each released crapkit wheel from its wheelhouse.

tools/accuracy/wheel_diff.py resolves `crapkit==VERSION` from the wheelhouse
first and fetches from PyPI only a wheel it lacks. A process that resolved a
release prints `wheelhouse: fetched N, reused M (DIR)` for each wheelhouse when
it ends, so a CI log shows its downloads, and `--prune-cache --idle-days N`
removes a wheelhouse no run has read for N days.
"""
from collections import Counter, defaultdict
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import zipfile

import pytest

# wheel_diff imports the accuracy kit, which needs the accuracy-push extra;
# an install of the dev extra alone skips this file.
pytest.importorskip("html5lib")
pytest.importorskip("filelock")

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "tools" / "accuracy" / "wheel_diff.py"
DAY = 86400


def _load():
    spec = importlib.util.spec_from_file_location("wheel_diff_cache_test", TOOL)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


wheel_diff = _load()


@pytest.fixture(autouse=True)
def _own_tally(monkeypatch):
    """Each test counts into a tally of its own, so this process's exit line
    reports nothing the tests resolved."""
    monkeypatch.setattr(wheel_diff, "TALLY", defaultdict(Counter), raising=False)


class _Answer:
    def __init__(self, data: bytes):
        self.data = data

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self) -> bytes:
        return self.data


def _pypi(monkeypatch, *versions: str) -> list:
    """urlopen answering PyPI's JSON and each wheel's bytes from memory; the URLs asked, in order."""
    asked, answers = [], {}
    for version in versions:
        data = f"wheel {version}".encode()
        entry = {"packagetype": "bdist_wheel", "filename": f"crapkit-{version}-py3-none-any.whl",
                 "url": f"https://files.invalid/{version}.whl",
                 "digests": {"sha256": hashlib.sha256(data).hexdigest()}}
        answers[wheel_diff.PYPI.format(version=version)] = json.dumps({"urls": [entry]}).encode()
        answers[entry["url"]] = data

    def urlopen(url, timeout):
        asked.append(url)
        return _Answer(answers[url])

    monkeypatch.setattr(wheel_diff.urllib.request, "urlopen", urlopen)
    return asked


def _offline(url, timeout):
    raise AssertionError(f"no network call expected, asked {url}")


def test_a_release_the_wheelhouse_holds_resolves_with_no_network_call(monkeypatch, tmp_path):
    kept = tmp_path / "crapkit-0.7.6-py3-none-any.whl"
    kept.write_bytes(b"wheel 0.7.6")
    monkeypatch.setattr(wheel_diff.urllib.request, "urlopen", _offline)

    assert wheel_diff.resolve("crapkit==0.7.6", tmp_path) == kept


def test_a_missing_wheel_is_fetched_once_across_two_calls(monkeypatch, tmp_path):
    asked = _pypi(monkeypatch, "0.7.6")
    house = tmp_path / "wheelhouse"

    first = wheel_diff.download("0.7.6", house)
    again = wheel_diff.download("0.7.6", house)

    assert first == again == house / "crapkit-0.7.6-py3-none-any.whl"
    assert first.read_bytes() == b"wheel 0.7.6"
    assert asked.count("https://files.invalid/0.7.6.whl") == 1


def test_a_run_counts_what_it_fetched_and_what_it_reused_per_wheelhouse(monkeypatch, tmp_path, capsys):
    asked = _pypi(monkeypatch, "0.7.6")
    house, scratch = tmp_path / "a-wheelhouse", tmp_path / "b-scratch"
    house.mkdir()
    (house / "crapkit-0.8.0-py3-none-any.whl").write_bytes(b"wheel 0.8.0")
    started = time.time() - 1

    for spec in ("crapkit==0.8.0", "crapkit==0.7.6", "crapkit==0.7.6"):
        wheel_diff.resolve(spec, house)
    wheel_diff.resolve("crapkit==0.7.6", scratch)
    wheel_diff._report_tally()

    assert capsys.readouterr().err.splitlines() == [f"wheelhouse: fetched 1, reused 2 ({house})",
                                                    f"wheelhouse: fetched 1, reused 0 ({scratch})"]
    assert asked.count("https://files.invalid/0.7.6.whl") == 2
    assert (house / "last-read").stat().st_mtime >= started


def test_a_run_prints_its_line_when_it_ends(tmp_path):
    """Two releases the wheelhouse holds, neither a crapkit wheel: the run stops
    at the unpack check (exit 3) and still prints what it fetched and reused."""
    house = tmp_path / "wheelhouse"
    house.mkdir()
    for version in ("0.8.0", "0.8.1"):
        with zipfile.ZipFile(house / f"crapkit-{version}-py3-none-any.whl", "w") as wheel:
            wheel.writestr("README", "no crapkit inside")

    done = subprocess.run([sys.executable, str(TOOL), "diff", "--base-wheel", "crapkit==0.8.0",
                           "--candidate-wheel", "crapkit==0.8.1", "--wheelhouse", str(house)],
                          cwd=tmp_path, capture_output=True, text=True, timeout=120)

    assert done.returncode == 3, done.stderr
    assert done.stderr.splitlines()[-1] == f"wheelhouse: fetched 0, reused 2 ({house})"


def _read_ago(root: Path, days: int) -> Path:
    house = root / "wheelhouse"
    house.mkdir()
    (house / "crapkit-0.7.6-py3-none-any.whl").write_bytes(b"wheel 0.7.6")
    stamp = house / "last-read"
    stamp.write_bytes(b"")
    when = time.time() - days * DAY
    os.utime(stamp, (when, when))
    return house


@pytest.mark.parametrize("days, line", [(15, "wheelhouse: removed {house}, idle 15 days"),
                                        (1, "wheelhouse: kept {house}, read 1 day(s) ago")])
def test_prune_cache_removes_a_wheelhouse_no_run_read_for_14_days(monkeypatch, tmp_path, capsys,
                                                                    days, line):
    house = _read_ago(tmp_path, days)
    monkeypatch.setenv(wheel_diff.WHEELHOUSE_ENV, str(house))

    assert wheel_diff.main(["--prune-cache", "--idle-days", "14"]) == 0
    assert house.exists() == (days < 14)
    assert capsys.readouterr().out.splitlines() == [line.format(house=house)]


def test_prune_cache_ages_a_wheelhouse_no_run_stamped_by_its_directory(tmp_path):
    """A wheelhouse filled before runs wrote last-read still ages out, and a host
    with no wheelhouse has nothing to remove."""
    house = _read_ago(tmp_path, 15)
    (house / "last-read").unlink()
    when = time.time() - 15 * DAY
    os.utime(house, (when, when))

    assert wheel_diff.prune(house, 14) == f"wheelhouse: removed {house}, idle 15 days"
    assert not house.exists()
    assert wheel_diff.prune(house, 14) == f"wheelhouse: none at {house}"
