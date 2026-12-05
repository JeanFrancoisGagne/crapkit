"""lock.py --check holds a release pyproject.toml pins with ==.

The online drift check names a crapkit or lizard on PyPI newer than the lock's
[newest] table, so the wheelhouse gets refreshed. A project pyproject.toml pins
with == is held there on purpose: a newer release prints one line and counts no
problem, and a lock at another version than the pin is the problem. Each test
stands in for PyPI with a `newest` callable and writes its own pyproject.toml.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.append(str(ROOT / "tools" / "deploy"))

import lock  # noqa: E402


def _pyproject(tmp_path: Path, *dependencies: str) -> Path:
    path = tmp_path / "pyproject.toml"
    listed = ", ".join(json.dumps(dependency) for dependency in dependencies)
    path.write_text(f'[project]\nname = "crapkit"\ndependencies = [{listed}]\n', encoding="utf-8")
    return path


def test_an_exact_pin_holds_a_newer_release_and_says_so(tmp_path, capsys):
    data = {"newest": {"crapkit": "0.8.1", "lizard": "1.24.0"}}
    index = {"crapkit": "0.8.1", "lizard": "1.24.3"}

    problems = lock.drift_problems(data, newest=index.get, pyproject=_pyproject(tmp_path, "lizard==1.24.0"))

    assert problems == []
    assert capsys.readouterr().err == "lock: lizard 1.24.3 is on PyPI; pyproject.toml holds 1.24.0\n"


def test_a_range_pin_still_drifts_on_a_newer_release(tmp_path, capsys):
    data = {"newest": {"crapkit": "0.8.1", "lizard": "1.24.0"}}
    index = {"crapkit": "0.8.1", "lizard": "1.24.3"}

    problems = lock.drift_problems(data, newest=index.get,
                                   pyproject=_pyproject(tmp_path, "lizard>=1.24.0,<1.25"))

    assert problems == ["lizard 1.24.3 is on PyPI; the lock names 1.24.0"]
    assert capsys.readouterr().err == ""


def test_a_lock_off_the_exact_pin_names_both_versions(tmp_path, capsys):
    data = {"newest": {"crapkit": "0.8.1", "lizard": "1.24.1"}}
    index = {"crapkit": "0.8.1", "lizard": "1.24.3"}

    problems = lock.drift_problems(data, newest=index.get, pyproject=_pyproject(tmp_path, "lizard==1.24.0"))

    assert problems == ["lizard: pyproject.toml holds 1.24.0; the lock names 1.24.1"]
    assert capsys.readouterr().err == ""


def test_a_newer_crapkit_drifts_as_its_own_pyproject_lists_no_crapkit(tmp_path):
    data = {"newest": {"crapkit": "0.8.1", "lizard": "1.24.0"}}
    index = {"crapkit": "0.8.2", "lizard": "1.24.0"}

    problems = lock.drift_problems(data, newest=index.get, pyproject=_pyproject(tmp_path, "lizard==1.24.0"))

    assert problems == ["crapkit 0.8.2 is on PyPI; the lock names 0.8.1"]


def test_the_offline_check_reads_no_pyproject(tmp_path):
    pins = {"wheelhouse": {"crapkit": ["0.7.6"], "lizard": "1.24.0", "row": [{"name": "r1"}]}}
    data = {"newest": {"crapkit": "0.8.0", "lizard": "1.24.0"},
            "file": [{"project": "crapkit", "version": "0.8.0", "rows": ["r1"]},
                     {"project": "lizard", "version": "1.24.0", "rows": ["r1"]}]}

    problems = lock.check(pins, data, offline=True, pyproject=tmp_path / "pyproject.toml")

    assert problems == lock.coverage_problems(pins, data) == ["r1: no crapkit==0.7.6"]
