"""The advisory hook judges an edit whatever the lane lint says of a lane.

The hook parses crapkit.toml on its own (`claude_hook._config`), not through
`cli._shared`. Config load no longer runs the lane lint, so a lane whose
`pytest tests` narrows a full-suite run (no `testpaths` names `tests`) leaves
the hook advising as it does beside a lane the lint passes; only coverage,
verify and doctor refuse that lane.
"""
import argparse
import io
import json
from pathlib import Path

import pytest

from crapkit.cli.claude_hook import cmd_claude_hook
from crapkit.config import load_config_text
from crapkit.errors import ConfigError
from crapkit.lane_command import refuse_lint

PYPROJECT = '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n'
TOML = """[crapkit]
target = 6

[[scope]]
name = "py"
paths = ["pylib"]
languages = ["python"]

[[lane]]
name = "py"
command = "python -m pytest tests -q --cov=pylib --cov-report=json:.crapkit/cov/py.json"
artifact = ".crapkit/cov/py.json"
parser = "coveragepy"
scopes = ["py"]
"""
# Seven ifs: ccn 8, over the ceiling of 6 the configuration sets.
SPRAWL = ("def sprawl(n):\n"
          + "".join(f"    if n > {i}:\n        return {i}\n" for i in range(1, 8))
          + "    return 0\n")


def _repo(root: Path, *, testpaths: bool) -> Path:
    """A measured repo with one edited, untracked file over the ceiling. No git
    is needed: the hook judges an untracked file in full."""
    (root / "pylib").mkdir()
    (root / "crapkit.toml").write_text(TOML, encoding="utf-8")
    if testpaths:
        (root / "pyproject.toml").write_text(PYPROJECT, encoding="utf-8")
    edited = root / "pylib" / "hot.py"
    edited.write_text(SPRAWL, encoding="utf-8")
    return edited


def _event(edited: Path) -> str:
    return json.dumps({"hook_event_name": "PostToolUse", "tool_name": "Edit",
                       "cwd": str(edited.parent),
                       "tool_input": {"file_path": str(edited)}})


def _hook(edited: Path, monkeypatch) -> int:
    monkeypatch.setattr("sys.stdin", io.StringIO(_event(edited)))
    return cmd_claude_hook(argparse.Namespace(protocol="1"))


def test_an_edit_beside_a_lane_naming_the_configured_testpaths_is_advised(
        tmp_path, monkeypatch, capsys):
    edited = _repo(tmp_path, testpaths=True)

    code = _hook(edited, monkeypatch)

    assert code == 2
    assert ("crapkit advisory: 1 function(s) over ceiling 6 in pylib/hot.py"
            in capsys.readouterr().err)


def test_the_lint_passes_the_lane_the_configured_testpaths_name(tmp_path):
    _repo(tmp_path, testpaths=True)

    refuse_lint(tmp_path, load_config_text(TOML, root=tmp_path).lanes)


def test_the_same_edit_is_advised_where_no_testpaths_names_the_positional(
        tmp_path, monkeypatch, capsys):
    """The control: with no `testpaths` the lint refuses the lane as narrowing,
    and the hook, which never lints, still advises on the edit."""
    edited = _repo(tmp_path, testpaths=False)

    code = _hook(edited, monkeypatch)

    assert code == 2
    assert ("crapkit advisory: 1 function(s) over ceiling 6 in pylib/hot.py"
            in capsys.readouterr().err)
    with pytest.raises(ConfigError, match="positional argument 'tests' narrows a full-suite"):
        refuse_lint(tmp_path, load_config_text(TOML, root=tmp_path).lanes)
