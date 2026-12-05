"""Code outside a short allowlist reads the visible lanes, never every lane.

Agent readers take `Config.visible_lanes`, which leaves out each lane with
role = "held_out". A read of `.lanes` off a Config (`cfg.lanes`,
`config.lanes`, `_load_repo_config(...).lanes`, `load_config_text(...).lanes`)
anywhere under src/crapkit is allowed only in the places that need every lane:
a whole file where the whole file may, else one named function.

The scans read crapkit's source tree as written, the one kit.source_tree names:
in the calc mutation stage the copy under mutants/ holds mutmut's trampolines
and mutant bodies beside the originals.
"""
from __future__ import annotations

import ast

import pytest

from accuracy.kit import source_tree

CONFIG_NAMES = frozenset({"cfg", "config"})
CONFIG_LOADERS = frozenset({"_load_repo_config", "load_config_text"})

# config.py defines the list; cli/admin.py is plain doctor's full lint and
# lists, and init, which write and check every declared lane.
WHOLE_FILES = frozenset({"config.py", "cli/admin.py"})
FUNCTIONS = frozenset({
    # Every lane's declared outputs stay out of the reuse proof's dirty set.
    ("lane_outputs.py", "configured_outputs"),
    # `coverage --lane NAME` looks a lane up by name, held-out ones included.
    ("cli/scoring.py", "_select_lanes"),
    # score's flags build a Config of one lane with no role.
    ("one_shot.py", "_refuse_wrong_tree"),
    ("one_shot.py", "scored_rows"),
    # The scope stamp names the parsers the config declares, so setting the
    # role on a lane moves no stamp.
    ("ratchet.py", "_coverage_mode"),
})


def _reads_a_config(node: ast.expr) -> bool:
    if isinstance(node, ast.Name):
        return node.id in CONFIG_NAMES
    if isinstance(node, ast.Call):
        func = node.func
        name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", None)
        return name in CONFIG_LOADERS
    return False


class _LaneReads(ast.NodeVisitor):
    """Each `.lanes` read off a Config, as (line, enclosing function or None)."""

    def __init__(self) -> None:
        self.found: list[tuple[int, str | None]] = []
        self._functions: list[str] = []

    def _function(self, node) -> None:
        self._functions.append(node.name)
        self.generic_visit(node)
        self._functions.pop()

    visit_FunctionDef = visit_AsyncFunctionDef = _function

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if node.attr == "lanes" and _reads_a_config(node.value):
            self.found.append((node.lineno, self._functions[0] if self._functions else None))
        self.generic_visit(node)


def lane_reads(rel: str, source: str) -> list[str]:
    """`rel:line in function` for each read of every lane `rel` may not make."""
    if rel in WHOLE_FILES:
        return []
    reads = _LaneReads()
    reads.visit(ast.parse(source))
    return [f"{rel}:{line} in {function}" for line, function in reads.found
            if (rel, function) not in FUNCTIONS]


def _sources() -> dict[str, str]:
    src = source_tree.root()
    return {path.relative_to(src).as_posix(): path.read_text(encoding="utf-8")
            for path in sorted(src.rglob("*.py"))}


def test_no_code_outside_the_allowlist_reads_every_lane():
    found = [read for rel, source in _sources().items() for read in lane_reads(rel, source)]

    assert found == [], "read cfg.visible_lanes instead: " + "; ".join(found)


@pytest.mark.parametrize("read", ["cfg.lanes", "config.lanes", "_load_repo_config(root).lanes",
                                  "load_config_text(text).lanes"])
def test_a_read_planted_in_queue_turns_the_scan_red(read):
    source = (source_tree.root() / "cli" / "queue.py").read_text(encoding="utf-8")
    planted = source + f"\n\ndef _planted(cfg, config, root, text):\n    return {read}\n"
    line = planted.count("\n", 0, planted.index("    return " + read)) + 1

    assert lane_reads("cli/queue.py", source) == []
    assert lane_reads("cli/queue.py", planted) == [f"cli/queue.py:{line} in _planted"]


def test_the_allowlisted_functions_still_read_every_lane():
    """An entry whose function no longer reads `.lanes` is a stale pardon."""
    sources = _sources()
    used = set()
    for rel, function in FUNCTIONS:
        reads = _LaneReads()
        reads.visit(ast.parse(sources[rel]))
        used |= {(rel, fn) for _, fn in reads.found if fn == function}

    assert used == FUNCTIONS


def test_the_scan_reads_the_tree_the_mutation_stage_names(tmp_path, monkeypatch):
    (tmp_path / "cli").mkdir()
    (tmp_path / "cli" / "scoring.py").write_text(
        "def _select_lanes(cfg):\n    return cfg.lanes\n", encoding="utf-8")
    (tmp_path / "cli" / "queue.py").write_text(
        "def list_queue(cfg):\n    return cfg.lanes\n", encoding="utf-8")
    monkeypatch.setenv(source_tree.ENV, str(tmp_path))

    assert list(_sources()) == ["cli/queue.py", "cli/scoring.py"]
    assert [read for rel, source in _sources().items()
            for read in lane_reads(rel, source)] == ["cli/queue.py:2 in list_queue"]
