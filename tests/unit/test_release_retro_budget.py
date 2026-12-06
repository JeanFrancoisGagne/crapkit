"""check refuses a retro ledger the release cells cannot replay in time.

The accuracy release run's oracles leg (suite-strength, 3.12) runs `retro.py
release`, which replays every stale ledger row: one whose recorded digest no
longer matches its check's code. The accuracy release run of 2026-10-05 replayed
173 rows in 1619 s, about 9.4 s a row, and that leg's bound at release is 115
minutes. Nothing before the dispatch counted the stale rows: the ledger is
recorded by hand (`retro.py adopt`, `run --record`) and nothing checked it.

`check VERSION` now asks `retro.py stale` in a child process, as the accuracy
stage asks `retro.py needs-bundle`, and prints one problem line when it lists
more rows than RETRO_STALE_BUDGET. A retro.py that cannot answer is a problem
line too, never a pass.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from test_release_tool import _tree, release

VERSION = "0.5.2"


def _ready(monkeypatch):
    """A machine every other check line passes on."""
    monkeypatch.setattr(release, "preflight", lambda: [])
    monkeypatch.setattr(release, "deploy_preflight", lambda root: [])


def _retro(root: Path, body: str) -> Path:
    script = root / "tools" / "accuracy" / "retro.py"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(body, encoding="utf-8")
    return root


def _stale_lister(root: Path, rows: int) -> Path:
    """A retro.py whose `stale` lists `rows` rows and whose other actions fail."""
    return _retro(root, (
        "import sys\n"
        "assert sys.argv[1:] == ['stale'], sys.argv\n"
        f"for n in range({rows}):\n"
        "    print(f'R{n:02d}\\ttests/accuracy/x/test_x.py::test_{n}')\n"))


def _check(root: Path, capsys) -> tuple[int, list[str]]:
    code = release.main(["check", VERSION, "--repo", str(root)])
    return code, capsys.readouterr().out.splitlines()


def test_the_budget_carries_room_for_a_slow_runner():
    """Half of what the 115-minute leg fits once its setup and other checks (about
    5 min) are out: (115 - 5) min * 60 / 9.4 s is about 702 rows."""
    fits = (release.RETRO_BOUND_MINUTES - 5) * 60 / 9.4
    assert release.RETRO_STALE_BUDGET == int(fits / 2) == 351


def test_one_row_past_the_budget_stops_check(tmp_path, monkeypatch, capsys):
    root = _stale_lister(_tree(tmp_path), release.RETRO_STALE_BUDGET + 1)
    _ready(monkeypatch)

    code, lines = _check(root, capsys)

    assert code == 1
    (line,) = lines
    assert line.startswith("retro ledger: `retro.py stale` lists 352 rows, more than "
                           "RETRO_STALE_BUDGET 351;")
    for named in ("115-minute bound", "about 9.4 s a row", "retro.py adopt --env-key", "retro-verdicts-linux",
                  "retro-verdicts-windows", "retro.py run", "--record", "CRAPKIT_RETRO_BUNDLE",
                  "tests/accuracy/suite_strength/retro/ledger.tsv", "before stage 1"):
        assert named in line


def test_a_ledger_inside_the_budget_adds_no_line(tmp_path, monkeypatch, capsys):
    root = _stale_lister(_tree(tmp_path), release.RETRO_STALE_BUDGET)
    _ready(monkeypatch)

    assert _check(root, capsys) == (0, [f"ok: every surface at 0.5.1, {VERSION} next"])


def test_a_retro_that_cannot_answer_is_a_problem_never_a_pass(tmp_path, monkeypatch, capsys):
    root = _retro(_tree(tmp_path), "import sys\nprint('R01\\tt.py::a')\nsys.exit('bugs.tsv: no such file')\n")
    _ready(monkeypatch)

    code, lines = _check(root, capsys)

    assert code == 1
    assert lines == ["retro ledger: `retro.py stale` exited 1: bugs.tsv: no such file; the release "
                     "cannot know how many rows its oracles leg replays"]


def test_a_tree_without_retro_asks_nothing(tmp_path, monkeypatch, capsys):
    """Trees that predate the retro kit release as before."""
    _ready(monkeypatch)

    def no_child(*args, **kwargs):
        raise AssertionError(f"check started {args}")
    monkeypatch.setattr(release.subprocess, "run", no_child)

    assert _check(_tree(tmp_path), capsys) == (0, [f"ok: every surface at 0.5.1, {VERSION} next"])


def test_the_readme_quotes_the_line_check_prints():
    readme = Path(release.__file__).with_name("README.md").read_text(encoding="utf-8")
    preflight = readme.split("## Preflight", 1)[1].split("\n## ", 1)[0]

    assert release._retro_problem(400)[0] in preflight
    assert "retro.py adopt --env-key KEY" in preflight


@pytest.mark.parametrize("rows", [0, 3])
def test_the_count_is_the_listed_rows_only(tmp_path, rows):
    root = _stale_lister(tmp_path, rows)
    (root / "tools" / "accuracy" / "retro.py").write_text(
        (root / "tools" / "accuracy" / "retro.py").read_text(encoding="utf-8") + "print()\n",
        encoding="utf-8")

    assert release.stale_rows(root) == rows
