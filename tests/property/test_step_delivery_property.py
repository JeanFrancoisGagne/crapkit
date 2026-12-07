"""Property test for the step-coverage delivery rule (pilot 4 invariant).

Over arbitrary sequences of edit, revert, commit and measure on a git repo,
`step_coverage.last_answer` never reports `fresh` when any recorded file differs
from the working tree, and reports `fresh` whenever every recorded file still
holds its measured bytes within the deadline.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

hypothesis = pytest.importorskip("hypothesis")
from hypothesis import HealthCheck, given, settings, strategies as st

from crapkit import step_coverage
from crapkit.config import load_config_text

PY = Path(sys.executable).as_posix()
COVERAGE = f'"{PY}" -m coverage'
ARTIFACT = ".crapkit/cov/py.json"
MEASURE = f"{COVERAGE} run --branch --source=pkg drive.py && {COVERAGE} json -q -o {ARTIFACT}"
QUIET = 'env = { COVERAGE_PROCESS_CONFIG = "", COV_CORE_DATAFILE = "" }\n'

FILES = ("pkg/a.py", "pkg/b.py")
BASE = {
    "pkg/a.py": "def fn_a(x):\n    return x + 1\n",
    "pkg/b.py": "def fn_b(x):\n    return x + 2\n",
}


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t",
         "-c", "commit.gpgsign=false", *args],
        cwd=root, check=True, capture_output=True, text=True,
    ).stdout


def _make_repo(root: Path) -> Path:
    toml = (
        '[crapkit]\ntarget = 6\n\n'
        '[[scope]]\nname = "pkg"\npaths = ["pkg"]\nlanguages = ["python"]\n\n'
        '[[lane]]\nname = "py"\n'
        f"command = '{MEASURE}'\n"
        f'artifact = "{ARTIFACT}"\nparser = "coveragepy"\nscopes = ["pkg"]\n'
        f'container_ok = true\n{QUIET}\n'
        f"[crapkit.step_coverage]\npkg = '{MEASURE}'\n"
    )
    tree = {
        "crapkit.toml": toml,
        ".gitignore": ".crapkit/\n.coverage\n__pycache__/\n",
        "pkg/__init__.py": "",
        "drive.py": "import pkg.a, pkg.b\npkg.a.fn_a(1)\npkg.b.fn_b(1)\n",
        **BASE,
    }
    for rel, body in tree.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body.encode("utf-8"))
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "base")
    return root


def _disk_differs_from_recorded(root: Path) -> list[str]:
    answer_path = root / ".crapkit" / "step-coverage" / "answer.json"
    recorded: dict[str, str] = json.loads(answer_path.read_text(encoding="utf-8"))["recorded"]
    moved: list[str] = []
    for rel, expected in sorted(recorded.items()):
        target = root / rel
        if not target.is_file():
            moved.append(rel)
            continue
        blob = subprocess.run(
            ["git", "hash-object", f"--path={rel}", "--stdin"],
            cwd=root, input=target.read_bytes(), check=True, capture_output=True,
        ).stdout.decode("utf-8").strip()
        if blob != expected:
            moved.append(rel)
    return moved


_ACTION = st.one_of(
    st.tuples(st.just("edit"), st.sampled_from(FILES), st.integers(min_value=1, max_value=99)),
    st.tuples(st.just("revert"), st.sampled_from(FILES)),
    st.tuples(st.just("commit"),),
    st.tuples(st.just("measure"),),
)


@settings(max_examples=12, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(actions=st.lists(_ACTION, min_size=1, max_size=6))
def test_last_answer_never_reports_fresh_after_recorded_files_diverge(tmp_path_factory, actions):
    root = _make_repo(tmp_path_factory.mktemp("prop"))
    cfg = load_config_text((root / "crapkit.toml").read_text(encoding="utf-8"), root=root)
    measured = False

    for action in actions:
        kind = action[0]
        if kind == "edit":
            _, rel, value = action
            (root / rel).write_bytes(f"def fn(x):\n    return x + {value}\n".encode("utf-8"))
        elif kind == "revert":
            _, rel = action
            _git(root, "checkout", "HEAD", "--", rel)
        elif kind == "commit":
            _git(root, "add", "-A")
            status = _git(root, "status", "--porcelain")
            if status.strip():
                _git(root, "commit", "-qm", "step")
        elif kind == "measure":
            step_coverage.measure(root, cfg)
            measured = True

        delivery = step_coverage.last_answer(root)
        if not measured:
            assert delivery.state == "none"
            continue

        oracle_moved = _disk_differs_from_recorded(root)
        if oracle_moved:
            assert delivery.state != "fresh", (actions, oracle_moved, delivery)
            assert delivery.state == "moved"
            assert list(delivery.moved_files) == oracle_moved
        else:
            assert delivery.state == "fresh", (actions, delivery)
            assert delivery.moved_files == ()
