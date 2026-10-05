"""The mission-5 gap row: a coverage run over an uncommitted edit is never the baseline, under every harness.

The mission-5 probe: `crapkit coverage` on a tree holding a new, uncommitted
`fresh(a, b)` recorded HEAD's sha and nothing more, so the run passed for a
measurement of HEAD, and verify measured against it. Since 0.9.0 the run
records `dirty` (m5-comment-fixture-07): its run line says so, `runs list
--json` carries it, and verify passes it over to the newest clean run with one
warning that names it.

The row runs fresh and upgrade under each harness tools/deploy/pins.toml pins,
in that harness's image, from the harness's shell. It is CLI behavior the
harness carries through its shell, so the row is tagged nightly = "core": a
nightly run keeps the 3 core-image harnesses and the release candidate runs
all 17 (MAP.toml [every_harness]). m5-comment-fixture-08 and -09 add the
row's other cells.

Fresh: the candidate installed as the README's 60-second start installs it,
one cc-only scope committed and measured (run 1, clean), then the edit.
Upgrade: crapkit N-1 measures the repo, the guide's pip row upgrades it to the
candidate, the candidate measures it once (run 2, clean), then the edit. N-1's
run reads clean under the candidate.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from kit import profiles, state, wheels
from kit.cells import cell

PACKET = "m5-comment-fixture-07"
ROW = "m5-comment-fixture-07"
HARNESSES = profiles.pins()["harness"]
PIP = "pip in the active environment"
USE_CASES = "coverage with no lane (cc only), verify"

CONFIG = """[crapkit]
target = 6

[[scope]]
name = "src"
paths = ["src"]
languages = ["python"]
coverage_optional = true
"""
SOURCE = "def grade(score):\n    if score > 50:\n        return 'pass'\n    return 'fail'\n"
FRESH = "\n\ndef fresh(a, b):\n    if a > b:\n        return a\n    return b\n"
DIRTY_TAG = "(dirty: measured uncommitted edits)"


def _marks(decorator) -> list:
    """The marks a decorator puts on a test. A lambda would not do: pytest
    reads one as a mark argument, not as the test."""
    def test():
        pass
    return decorator(test).pytestmark


def _harness_cells(prefix: str, scenario: str) -> list:
    """One parameter per pinned harness, each marked by @cell as a cell of the
    row, in the image pins.toml runs that harness in."""
    return [pytest.param(key, id=key, marks=_marks(cell(
        f"{prefix}-{key}", channel="pip venv", harness=key, scenario=scenario, use_cases=USE_CASES,
        os="linux", image=spec["image"], cadence="nightly", row=ROW, packet=PACKET)))
        for key, spec in sorted(HARNESSES.items())]


def _measured_repo(box) -> Path:
    """One cc-only scope, committed and measured by the crapkit first on PATH."""
    repo = box.root / "repo"
    (repo / "src").mkdir(parents=True)
    state.write(repo, {"crapkit.toml": CONFIG, ".gitignore": ".crapkit/\n", "src/app.py": SOURCE})
    box.run(["git", "init", "-q", "-b", "main"], cwd=repo, expect=0)
    profiles.commit(box, repo, "base")
    box.run(["crapkit", "coverage"], cwd=repo, expect=0)
    return repo


def _in_the_harness_shell(box, key: str) -> None:
    """The pinned harness CLIs on PATH, as their user has them; a harness with
    a command of its own must resolve to it."""
    profiles.add_harnesses(box)
    command = HARNESSES[key].get("command")
    assert command is None or box.which(command), f"{key}: {command} is not on PATH: {box.env['PATH']}"


def assert_the_dirty_run_is_passed_over(box, repo: Path, clean: int) -> None:
    """An uncommitted fresh(a, b), then coverage, runs list and verify from the
    shell: the run says dirty, and verify measures against run `clean` with one
    warning that names the dirty run and the --baseline that reads it."""
    with (repo / "src" / "app.py").open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(FRESH)
    dirty = clean + 1

    covered = box.script("crapkit coverage", shell="sh", cwd=repo, expect=0)
    listed = json.loads(box.script("crapkit runs list --json", shell="sh", cwd=repo, expect=0).stdout)
    verified = box.script("crapkit verify --json --no-tighten", shell="sh", cwd=repo, expect=0)
    named = [line for line in verified.stderr.splitlines()
             if f"run {dirty} measured uncommitted edits" in line]

    assert covered.stdout.splitlines()[0].startswith(f"run {dirty} @ "), box.transcript.text()
    assert DIRTY_TAG in covered.stdout.splitlines()[0], box.transcript.text()
    assert [(r["id"], r["dirty"], r["baseline"]) for r in listed["runs"]][-2:] == \
        [(clean, False, True), (dirty, True, False)], box.transcript.text()
    assert json.loads(verified.stdout)["baseline_run"] == clean, box.transcript.text()
    assert len(named) == 1 and f"pass `--baseline {dirty}` to use run {dirty} deliberately" in named[0], \
        box.transcript.text()


def _fresh(box, templates, key) -> Path:
    """The README's start, a measured repo, the harness's shell."""
    profiles.session_crapkit(box, templates)
    repo = _measured_repo(box)
    _in_the_harness_shell(box, key)
    return repo


def _upgraded(box, candidate, record_property, key) -> Path:
    """N-1 measures the repo, the guide's pip row upgrades it, one coverage,
    then the harness's shell. N-1's run reads clean under the candidate."""
    n1 = wheels.n_minus_1()
    record_property("n_minus_1", n1)
    state.pip_venv(box, "3.12")
    state.pip_install(box, f"crapkit=={n1}")
    repo = _measured_repo(box)
    state.upgrade_to(box, repo, candidate, state.upgrade_line(PIP))
    box.run(["crapkit", "coverage"], cwd=repo, expect=0, note="not a guide step: one coverage after upgrading")
    _in_the_harness_shell(box, key)
    listed = json.loads(box.script("crapkit runs list --json", shell="sh", cwd=repo, expect=0).stdout)
    assert [(r["id"], r["dirty"]) for r in listed["runs"]] == [(1, False), (2, False)], box.transcript.text()
    return repo


@pytest.mark.parametrize("key", _harness_cells(
    "lin-dirty-run", "fresh: README pip start; coverage over an uncommitted fresh(a, b) says dirty, runs list "
                     "carries it, and verify measures against run 1 with one warning naming run 2"))
def test_dirty_run_fresh(box, templates, key):
    assert_the_dirty_run_is_passed_over(box, _fresh(box, templates, key), clean=1)


@pytest.mark.parametrize("key", _harness_cells(
    "lin-up-dirty-run", "upgrade from N-1 by the guide's pip row: N-1's run reads clean, one coverage, then "
                        "coverage over an uncommitted fresh(a, b) says dirty and verify measures against run 2"))
def test_dirty_run_upgrade(box, candidate, record_property, key):
    assert_the_dirty_run_is_passed_over(box, _upgraded(box, candidate, record_property, key), clean=2)
