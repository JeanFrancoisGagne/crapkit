"""`crapkit init` never writes `[crapkit.step_coverage]`, live or commented.

Per-step coverage is an advanced mode a repo turns on by writing the table
itself. init writes `[crapkit.scoped_tests]` for every scope, so a
step_coverage stub beside it would be one comment away from on for everyone.
These run init on the demo's python package, on tests/fixtures/mini_repo with
its crapkit.toml removed, and on a vitest package.
"""
import shutil
import subprocess
from pathlib import Path

import pytest

from crapkit.cli.parser import main
from crapkit.config import load_config_text

ROOT = Path(__file__).resolve().parents[2]

_NODE = {
    "src/app.js": "export function f(x) {\n  if (x) { return 1; }\n  return 2;\n}\n",
    "package.json": '{\n  "name": "demo",\n  "scripts": {"test": "vitest run"},\n'
                    '  "devDependencies": {"vitest": "^2.0.0"}\n}\n',
}


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def _committed(root: Path) -> Path:
    _git(root, "init", "-q")
    _git(root, "config", "core.autocrlf", "false")
    _git(root, "add", "-A")
    _git(root, "-c", "user.email=t@example.com", "-c", "user.name=t", "-c", "commit.gpgsign=false",
         "commit", "-q", "-m", "init")
    return root


def _copied(source: Path, root: Path) -> Path:
    shutil.copytree(source, root, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".crapkit",
                                                                ".coverage", "crapkit.toml"))
    return _committed(root)


def _node(root: Path) -> Path:
    for name, text in _NODE.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    return _committed(root)


_FIXTURES = {
    "demo": lambda root: _copied(ROOT / "tools" / "demo" / "fixture", root),
    "mini_repo": lambda root: _copied(ROOT / "tests" / "fixtures" / "mini_repo", root),
    "node": _node,
}


@pytest.mark.parametrize("fixture", _FIXTURES)
def test_init_writes_no_step_coverage_line(fixture, tmp_path, capsys):
    root = _FIXTURES[fixture](tmp_path / "repo")

    assert main(["init", "--repo", str(root)]) == 0
    out = capsys.readouterr().out
    text = (root / "crapkit.toml").read_text(encoding="utf-8")

    assert "step_coverage" not in text, text
    assert "step-coverage" not in text + out
    assert "[crapkit.scoped_tests]" in text, "the neighbouring table init writes, live or commented"
    assert load_config_text(text).step_coverage == ()
