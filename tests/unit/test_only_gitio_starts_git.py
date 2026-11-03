"""Only gitio starts git.

gitio's one spawn pins git's configuration, finds git on PATH's absolute
entries and turns a failed run into GitError. A git process any other module
starts gets none of that, so this reads every module under src/crapkit and
names each call outside gitio.py whose first argument is a literal argv for
git: a list or tuple whose first item is "git", or git looked up by name
(`programs.require("git")`). There is no exception list.
"""
from __future__ import annotations

import ast
from pathlib import Path

import crapkit

SRC = Path(crapkit.__file__).parent
GITIO = SRC / "gitio.py"


def git_starts(source: str) -> list[int]:
    """The line of each call in `source` whose first argument is an argv for git."""
    calls = (node for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Call))
    return sorted(call.lineno for call in calls if call.args and _starts_git(call.args[0]))


def _starts_git(argument: ast.expr) -> bool:
    """A literal list or tuple whose first item is "git" or a lookup of it."""
    if not isinstance(argument, (ast.List, ast.Tuple)) or not argument.elts:
        return False
    first = argument.elts[0]
    if isinstance(first, ast.Call) and first.args:
        first = first.args[0]
    return isinstance(first, ast.Constant) and first.value == "git"


def _found(path: Path) -> list[str]:
    rel = path.relative_to(SRC.parent).as_posix()
    return [f"{rel}:{line}" for line in git_starts(path.read_text(encoding="utf-8"))]


def test_no_module_but_gitio_starts_git():
    modules = sorted(path for path in SRC.rglob("*.py") if path != GITIO)

    found = [where for path in modules for where in _found(path)]

    assert len(modules) > 100
    assert found == [], "git started outside gitio.py at " + ", ".join(found)


def test_a_git_run_planted_in_claude_hook_is_named():
    """The shape the hook's own git reads had before gitio answered them."""
    hook = (SRC / "cli" / "claude_hook.py").read_text(encoding="utf-8")
    planted = hook + '\n\ndef _planted(top):\n    return subprocess.run(["git", "status"], cwd=top)\n'

    assert git_starts(hook) == []
    assert git_starts(planted) == [hook.count("\n") + 4]


def test_each_shape_of_a_git_argv_is_named_once():
    source = ('subprocess.run(["git", "status"], executable=require("git"))\n'
              'subprocess.Popen(("git", *argv))\n'
              'run_owned([require("git"), "worktree", "prune"])\n'
              'subprocess.run(["python", "git"])\n'
              'GitError("git executable not found")\n'
              'require("git")\n')

    assert git_starts(source) == [1, 2, 3]
