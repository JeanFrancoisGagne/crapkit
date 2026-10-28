"""tools/accuracy/retro.py: the environment a replay child starts with.

A replay judges a bug at its before commit in the machine's locale encoding, so
PYTHONUTF8 and PYTHONIOENCODING never pass from the host to a pytest row's child
or a probe's. A row whose bug needs one sets it in its bugs.tsv env cell, which
reaches that row's child alone; a cell naming any other variable stays refused.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys

import pytest

REPO = Path(__file__).resolve().parents[3]
ENCODING = ("PYTHONUTF8", "PYTHONIOENCODING")


def _load():
    spec = importlib.util.spec_from_file_location("accuracy_retro_replay_env",
                                                  REPO / "tools" / "accuracy" / "retro.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


retro = _load()

# A stand-in probe: it writes the encoding variables its process sees into the tree it is handed.
SEEN = ("import json, os, sys\n"
        "from pathlib import Path\n"
        f"seen = {{name: os.environ.get(name) for name in {ENCODING!r}}}\n"
        "Path(sys.argv[1], 'seen.json').write_text(json.dumps(seen), encoding='utf-8')\n")
NONE_SET = {"PYTHONUTF8": None, "PYTHONIOENCODING": None}
UTF8_SET = {"PYTHONUTF8": "1", "PYTHONIOENCODING": None}


@pytest.fixture(autouse=True)
def utf8_host(monkeypatch):
    """A host whose user forces UTF-8 for every Python program."""
    monkeypatch.setenv("PYTHONUTF8", "1")
    monkeypatch.setenv("PYTHONIOENCODING", "utf-8")


@pytest.mark.parametrize("cell, expected", [("", NONE_SET), ("PYTHONUTF8=1", UTF8_SET)],
                         ids=["host-dropped", "cell-restores"])
def test_a_pytest_row_s_child_holds_only_the_encoding_its_cell_sets(tmp_path, cell, expected):
    env = retro._pytest_env(Path("py"), tmp_path / "o", "/old/src", cell)

    assert {name: env.get(name) for name in ENCODING} == expected


def test_a_probe_row_s_cell_reaches_its_own_probe_and_no_other(tmp_path, monkeypatch):
    """Rows replay one after another in one process: the cell R1 sets reaches R1's
    probe, and R2, whose cell is empty, runs in the locale encoding."""
    (tmp_path / "probes").mkdir()
    (tmp_path / "probes" / "RX.py").write_bytes(SEEN.encode())
    monkeypatch.setattr(retro, "RETRO", tmp_path)
    monkeypatch.setattr(retro, "worktree", lambda sha, site: _tree(tmp_path / sha))
    monkeypatch.setattr(retro, "build_venv", lambda tree, python, site, extra=(): Path(sys.executable))
    rows = [retro.Bug("R1", "", "a", "b", "RX.py", "PYTHONUTF8=1"), retro.Bug("R2", "", "c", "d", "RX.py")]

    seen = {bug.id: _probe_saw(bug, tmp_path) for bug in rows}

    assert seen == {"R1": UTF8_SET, "R2": NONE_SET}


@pytest.mark.parametrize("kind", ["pytest", "probe"])
def test_a_cell_naming_another_variable_is_still_refused(tmp_path, kind):
    """LC_ALL also moves the locale, but no row needs it yet: it stays outside SWITCHES."""
    replay = {"pytest": lambda: retro._pytest_env(Path("py"), tmp_path / "o", "", "LC_ALL=C"),
              "probe": lambda: retro.replay_probe(tmp_path / "RX.py", Path(sys.executable), tmp_path,
                                                  "LC_ALL=C")}

    with pytest.raises(retro.RetroError, match="env names LC_ALL"):
        replay[kind]()


def _tree(path: Path) -> Path:
    path.mkdir()
    return path


def _probe_saw(bug, tmp_path: Path) -> dict:
    records = retro._records(bug, bug.before, "3.12", retro.Site(work=tmp_path))
    assert records[0]["outcome"] == "passed", records
    return json.loads((tmp_path / bug.before / "seen.json").read_bytes())
