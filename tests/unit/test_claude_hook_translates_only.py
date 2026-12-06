"""Guard test: `claude_hook.py` translates payloads and prints protocol 1 only.

Judging rules (root search, config load, scope choice, source analysis, diff,
gate judging, marks fetch) live behind `crapkit.step`. This test parses
`src/crapkit/cli/claude_hook.py` and fails if any forbidden judging module is
imported or any forbidden judging helper is called, while leaving `repotext`
allowed for payload reading.
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from crapkit import keys, merge
from crapkit.cli import claude_hook

ROOT = Path(__file__).resolve().parents[2]
CLAUDE_HOOK = ROOT / "src" / "crapkit" / "cli" / "claude_hook.py"

FORBIDDEN_MODULES = frozenset({
    "gate",
    "analyze",
    "config",
    "rootfind",
    "universe",
    "keys",
    "ratchetfile",
    "hook",
    "score",
    "diffparse",
    "merge",
})

FORBIDDEN_CALLS = frozenset({
    "find_root",
    "file_ceilings",
    "analyze_source",
    "judge",
})

DELETED_LADDER_NAMES = (
    "_judge_paths",
    "_judge_path",
    "_advise_command",
    "_repo_root",
    "_sequencing",
    "_judge",
    "_read",
    "_refused_name",
    "_claimed_lines",
    "_check_advisory",
    "_config",
    "_scoped",
    "_diff_proc",
    "_records",
    "_Unknown",
    "_changed",
    "_without_diff",
    "_git_said",
    "_empty_diff",
    "_answer",
    "_base_ccn",
    "_scope_name",
    "_change",
    "_worded",
    "_BREACH_KINDS",
    "_records_of",
    "_unread_advisory",
    "_unjudged_lines",
    "_marks_for",
    "_file_lines",
    "_carries",
    "_names",
    "_proved_entries",
    "_advisory_lines",
    "_over_lines",
    "_with_ambiguity",
    "_past_mark_lines",
    "_rise_lines",
    "_ccn_rise",
    "_marked_lines",
    "_SEQUENCING_MARKERS",
)


def _crapkit_module_part(name: str) -> str | None:
    """Return the direct `crapkit.<mod>` name when `name` names a crapkit module."""
    parts = name.split(".")
    if parts[0] == "crapkit" and len(parts) >= 2:
        return parts[1]
    return None


def _import_violations(tree: ast.AST) -> list[str]:
    """Return descriptions of every forbidden module import in `tree`."""
    hits: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                mod = _crapkit_module_part(alias.name)
                if mod in FORBIDDEN_MODULES:
                    hits.append(f"L{node.lineno}: import {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            hits.extend(_from_import_violations(node))
    return hits


def _from_import_violations(node: ast.ImportFrom) -> list[str]:
    """Check one `from ... import ...` node against `FORBIDDEN_MODULES`."""
    hits: list[str] = []
    module = node.module or ""
    if node.level > 0:
        head = module.split(".")[0] if module else ""
        if head in FORBIDDEN_MODULES:
            hits.append(f"L{node.lineno}: from {'.' * node.level}{module} import ...")
        elif not module:
            for alias in node.names:
                if alias.name in FORBIDDEN_MODULES:
                    hits.append(f"L{node.lineno}: from {'.' * node.level} import {alias.name}")
    else:
        mod = _crapkit_module_part(module)
        if mod in FORBIDDEN_MODULES:
            hits.append(f"L{node.lineno}: from {module} import ...")
        elif module == "crapkit":
            for alias in node.names:
                if alias.name in FORBIDDEN_MODULES:
                    hits.append(f"L{node.lineno}: from crapkit import {alias.name}")
    return hits


def _call_violations(tree: ast.AST) -> list[str]:
    """Return descriptions of every forbidden judging call in `tree`."""
    hits: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None
        if name in FORBIDDEN_CALLS:
            hits.append(f"L{node.lineno}: call {name}()")
    return hits


def find_judging_violations(source: str) -> list[str]:
    """Parse `source` and return every forbidden import or judging call."""
    tree = ast.parse(source)
    return [*_import_violations(tree), *_call_violations(tree)]


def test_claude_hook_imports_and_calls_no_judging_code():
    """`src/crapkit/cli/claude_hook.py` imports no judging module and calls no judging helper."""
    source = CLAUDE_HOOK.read_text(encoding="utf-8")

    assert find_judging_violations(source) == []


@pytest.mark.parametrize("planted", [
    "import crapkit.gate\n",
    "from crapkit.gate import judge\n",
    "from crapkit import analyze\n",
    "from .. import config\n",
    "from ..rootfind import find_root\n",
    "from ..universe import assign_files\n",
    "from ..keys import split_ordinal\n",
    "from ..ratchetfile import RatchetFile\n",
    "from ..hook import ccn_at\n",
    "from ..score import crap_score\n",
    "from ..diffparse import worktree_ranges\n",
    "from ..merge import UNREAD_ADVICE\n",
    "def f():\n    from ..gate import ChangedFile\n",
    "def f():\n    find_root(p)\n",
    "def f():\n    file_ceilings(cfg)\n",
    "def f():\n    analyze_source(rel, text)\n",
    "def f():\n    gate.judge(files, ceil, marks)\n",
])
def test_planting_a_judging_import_or_call_turns_the_guard_red(planted: str):
    """Planting any forbidden import or call inside claude_hook.py is caught."""
    source = CLAUDE_HOOK.read_text(encoding="utf-8") + "\n" + planted

    assert find_judging_violations(source) != []


def test_repotext_import_remains_allowed():
    """`repotext` stays allowed because reading the payload may go through its protocol kind."""
    sample = "from ..repotext import repo_text\nfrom crapkit.repotext import marks_text\nimport crapkit.repotext\n"

    assert find_judging_violations(sample) == []


def test_deleted_ladder_symbols_are_absent_from_claude_hook():
    """Every deleted judging-ladder symbol is gone from `claude_hook.py`."""
    source = CLAUDE_HOOK.read_text(encoding="utf-8")
    tree = ast.parse(source)
    defined = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            defined.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    defined.add(target.id)

    leftovers = [name for name in DELETED_LADDER_NAMES if name in defined or hasattr(claude_hook, name)]
    assert leftovers == []


def test_unread_advice_matches_merge_without_importing_merge():
    """The unread closing advice stays equal to `merge.UNREAD_ADVICE`."""
    assert claude_hook._UNREAD_ADVICE == merge.UNREAD_ADVICE


@pytest.mark.parametrize("handle", [
    "sprawl( n )",
    "sprawl( n )#1",
    "sprawl( n )#2",
    "sprawl( n )#12",
    "sprawl( n )#0",
    "op#( a )",
    "(anonymous)#3",
])
def test_bare_name_matches_keys_split_ordinal(handle: str):
    """Ordinal stripping in `_bare_name` matches `keys.split_ordinal` without importing `keys`."""
    assert claude_hook._bare_name(handle) == keys.split_ordinal(handle)[0]
