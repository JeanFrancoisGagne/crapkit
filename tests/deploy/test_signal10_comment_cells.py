"""Action comment cov and crap cells: the comment shows cov and crap per row, under every harness.

The probe: `band(x)` at ccn 4 (100% covered, CRAP 4.0) and `router(a, b, c, d, e)`
at ccn 7 (0% covered, CRAP 56.0) in pkg/core.py under `worklist_floor = 1`.
In the harness shell, `tools/action/comment.py` renders `coverage --json`,
`verify --json` and `worklist --json` into the 7-column Markdown table carrying
`cov` and `crap` (matching `crapkit worklist` text), renders `-` for null cov
and crap on an inventory-only worklist, and hides the table behind the gap line
when `--worklist-exit` is nonzero.

The comment renderer is CLI behavior the harness carries through its shell, so
the cells form the every-harness row `m5-comment-fixture-13` with
`nightly = "core"`: a nightly run keeps the 3 core-image harnesses and the
release candidate runs all 17 (MAP.toml [every_harness]).

Fresh: the candidate installed as the README's 60-second start installs it.
Upgrade: crapkit N-1 measures the repo, the guide's pip row upgrades it to the
candidate, and the candidate measures it once before rendering the comment.
"""
from __future__ import annotations

import json
import shlex
from pathlib import Path

import pytest

from kit import profiles, state, wheels
from kit.cells import cell

ROW = "m5-comment-fixture-13"
HARNESSES = profiles.pins()["harness"]
PIP = "pip in the active environment"
USE_CASES = "Action comment, worklist cov and crap"
COMMENT = wheels.SRC / "tools" / "action" / "comment.py"

CONFIG = """[crapkit]
target = 6
worklist_floor = 1

[[scope]]
name = "py"
paths = ["pkg"]
languages = ["python"]

[exclude]
globs = ["make_cov.py", "tests/**"]

[[lane]]
name = "py"
command = "python make_cov.py"
artifact = "cov.json"
results_artifact = "junit.xml"
parser = "coveragepy"
scopes = ["py"]
full_suite = false
inputs = ["pkg", "tests", "make_cov.py"]
"""
CORE = '''"""Comment table probe functions."""


def band(x):
    if x < 0:
        return "neg"
    if x == 0:
        return "zero"
    if x < 10:
        return "small"
    return "big"


def router(a, b, c, d, e):
    if a:
        return 1
    if b:
        return 2
    if c:
        return 3
    if d:
        return 4
    if e:
        return 5
    if a == b:
        return 6
    return 0
'''
MAKE_COV = (
    "import json\n"
    "band = {'start_line': 4, 'executed_lines': list(range(5, 12)), 'missing_lines': [],\n"
    "        'summary': {'covered_lines': 7, 'num_statements': 7, 'num_branches': 6,\n"
    "                    'covered_branches': 6}}\n"
    "router = {'start_line': 14, 'executed_lines': [], 'missing_lines': list(range(15, 28)),\n"
    "          'summary': {'covered_lines': 0, 'num_statements': 13, 'num_branches': 12,\n"
    "                      'covered_branches': 0}}\n"
    "report = {'meta': {'branch_coverage': True},\n"
    "          'files': {'pkg/core.py': {'functions': {'band': band, 'router': router}}}}\n"
    "open('cov.json', 'w', encoding='utf-8').write(json.dumps(report))\n"
    "open('junit.xml', 'w', encoding='utf-8').write("
    "'<testsuite tests=\"1\"><testcase classname=\"tests.test_core\" name=\"t0\"/></testsuite>')\n"
)
TESTS = "def test_band():\n    assert True\n"
HEADER = "| File | Function | ccn | cov | crap | risk | remedy |"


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
        os="linux", image=spec["image"], cadence="nightly", row=ROW, packet=ROW)))
        for key, spec in sorted(HARNESSES.items())]


def _measured_repo(box) -> Path:
    """The probe, committed and measured by the crapkit first on PATH."""
    repo = box.root / "repo"
    (repo / "pkg").mkdir(parents=True)
    (repo / "tests").mkdir()
    state.write(repo, {"crapkit.toml": CONFIG, ".gitignore": ".crapkit/\ncov.json\njunit.xml\n",
                       "pkg/__init__.py": "", "pkg/core.py": CORE, "make_cov.py": MAKE_COV,
                       "tests/test_core.py": TESTS})
    if profiles.in_container():
        profiles.allow_container_lane(repo)
    box.run(["git", "init", "-q", "-b", "main"], cwd=repo, expect=0)
    profiles.commit(box, repo, "band and router")
    box.run(["crapkit", "coverage"], cwd=repo, expect=0)
    return repo


def _in_the_harness_shell(box, key: str) -> None:
    """The pinned harness CLIs on PATH, as their user has them; a harness with
    a command of its own must resolve to it."""
    profiles.add_harnesses(box)
    command = HARNESSES[key].get("command")
    assert command is None or box.which(command), f"{key}: {command} is not on PATH: {box.env['PATH']}"


def _render(box, repo: Path, cov: Path, ver: Path, wl: Path, out: Path, *, wl_exit: int = 0) -> str:
    cmd = " ".join(shlex.quote(part) for part in [
        "python", str(COMMENT), "--coverage", str(cov), "--coverage-exit", "0",
        "--verify", str(ver), "--verify-exit", "0", "--worklist", str(wl),
        "--worklist-exit", str(wl_exit), "--top", "5", "--out", str(out),
    ])
    box.script(cmd, shell="sh", cwd=repo, expect=0)
    return out.read_text(encoding="utf-8")


def assert_comment_shows_cov_and_crap_cells(box, repo: Path) -> None:
    """The 7-column table renders cov and crap matching worklist text, `-` for
    null on an inventory-only payload, and a gap line on nonzero worklist exit."""
    artifacts = box.root / "artifacts"
    artifacts.mkdir()
    cov_path = artifacts / "coverage.json"
    ver_path = artifacts / "verify.json"
    wl_path = artifacts / "worklist.json"
    cov_path.write_text(box.script("crapkit coverage --json", shell="sh", cwd=repo, expect=0).stdout,
                        encoding="utf-8")
    ver_path.write_text(box.script("crapkit verify --json", shell="sh", cwd=repo, expect=0).stdout,
                        encoding="utf-8")
    wl_raw = box.script("crapkit worklist --json", shell="sh", cwd=repo, expect=0).stdout
    wl_path.write_text(wl_raw, encoding="utf-8")
    wl_text = box.script("crapkit worklist", shell="sh", cwd=repo, expect=0).stdout

    rendered = _render(box, repo, cov_path, ver_path, wl_path, artifacts / "comment.md")
    assert HEADER in rendered, box.transcript.text()
    assert "| `pkg/core.py:14` | `router( a , b , c , d , e )` | 7 | 0% | 56.0 |" in rendered, rendered
    assert "| `pkg/core.py:4` | `band( x )` | 4 | 100% | 4.0 |" in rendered, rendered
    assert "crap    56.0  cov   0%" in wl_text and "crap     4.0  cov 100%" in wl_text, wl_text

    null_wl = artifacts / "null_worklist.json"
    rows = json.loads(wl_raw)
    rows["active"] = [{**entry, "cov": None, "crap": None} for entry in rows["active"]]
    null_wl.write_text(json.dumps(rows), encoding="utf-8")
    null_rendered = _render(box, repo, cov_path, ver_path, null_wl, artifacts / "null.md")
    assert "| `pkg/core.py:14` | `router( a , b , c , d , e )` | 7 | - | - |" in null_rendered, null_rendered

    failed_wl = artifacts / "failed_worklist.json"
    failed_rows = {**json.loads(wl_raw), "status": "error", "exit": 1}
    failed_wl.write_text(json.dumps(failed_rows), encoding="utf-8")
    failed = _render(box, repo, cov_path, ver_path, failed_wl, artifacts / "failed.md", wl_exit=1)
    assert "`crapkit worklist` exited 1, so its ranking is not shown" in failed, failed
    assert HEADER not in failed, failed


@pytest.mark.parametrize("key", _harness_cells(
    "lin-comment-cells", "fresh: README pip start; comment renders 7-column table with cov and crap "
                         "matching worklist text, dashes for null, and gap on nonzero worklist exit"))
def test_signal10_comment_cells_fresh(box, templates, key):
    profiles.session_crapkit(box, templates)
    repo = _measured_repo(box)
    _in_the_harness_shell(box, key)
    assert_comment_shows_cov_and_crap_cells(box, repo)


@pytest.mark.parametrize("key", _harness_cells(
    "lin-up-comment-cells", "upgrade from N-1 by the guide's pip row: one coverage, then comment "
                            "renders 7-column table with cov and crap, dashes for null, and gap on fail"))
def test_signal10_comment_cells_upgrade(box, candidate, record_property, key):
    n1 = wheels.n_minus_1()
    record_property("n_minus_1", n1)
    state.pip_venv(box, "3.12")
    state.pip_install(box, f"crapkit=={n1}")
    repo = _measured_repo(box)
    state.upgrade_to(box, repo, candidate, state.upgrade_line(PIP))
    box.run(["crapkit", "coverage"], cwd=repo, expect=0, note="not a guide step: one coverage after upgrading")
    _in_the_harness_shell(box, key)
    assert_comment_shows_cov_and_crap_cells(box, repo)
