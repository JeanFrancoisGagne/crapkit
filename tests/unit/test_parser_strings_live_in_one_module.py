"""coverage_format is the one module that compares parser strings.

A lane's `parser` names its coverage format, and the format's producer: the
coveragepy adapter speaks for coverage.py whether pytest, `make cov` or a
script starts it. Runner facts read the toolchain table, producer facts read
the adapter `coverage_format.lane_format` hands back, so no other module asks
which parser a lane declared. These scans hold that line: a compare of
`parser` against a string, or of a format name against anything, fails outside
coverage_format.py, and every other read of `.parser` or spelling of a format
name is a place that writes the name out, listed below with its reason. The
format names are the keys of `coverage_format._FORMATS`, so a new reader's
name is guarded the day it joins the registry.

The scans read crapkit's source tree as written, the one kit.source_tree names:
in the calc mutation stage the imported package is mutmut's copy, which holds
every mutant's body beside the original.
"""
import ast
import shutil

import pytest

from accuracy.kit import source_tree
from crapkit import coverage_format

OWNER = "coverage_format.py"
FORMAT_NAMES = frozenset(coverage_format._FORMATS)

# Each read of a `.parser` attribute outside coverage_format.py: none compares it.
ALLOWED_READS = {
    ("cli/queue.py", "_packet_context"): "brief's versions block records the measuring lane's "
                                         "parser with its reader number; READER_VERSIONS is keyed by parser",
    ("cli/scoring.py", "_reader"): "rescore --coverage's refusal names the parser of each lane "
                                   "that reads the artifact another way",
    ("lanes.py", "_run_owned_lane"): "provenance: the run records the parser the lane declared",
    ("packet.py", "lane_record"): "the brief packet echoes the lane as crapkit.toml declares it",
    ("ratchet.py", "_coverage_mode"): "a run's scope stamp records each measuring lane's parser "
                                      "with its reader number; READER_VERSIONS is keyed by parser",
    ("scaffold.py", "_lane_stanza"): "init writes the parser into the config it generates",
    ("scaffold.py", "_live_lanes"): "init leaves out the commented template of each parser a "
                                    "lane it writes already uses; _TEMPLATES is keyed by parser",
}

# Each spelling of a format name outside coverage_format.py: none is compared.
ALLOWED_NAMES = {
    ("config_contract.py", "<module>"): "the config enum a lane's parser is checked against",
    ("ratchet.py", "<module>"): "SINGLE_NUMBER_PARSERS: the parsers 0.8.x read, each at the reader "
                                "number a single-number marks file stands for",
    ("scaffold.py", "<module>"): "init's commented templates, one per parser",
    ("scaffold.py", "_pytest_lane"): "init writes parser = coveragepy for the lane it detects",
    ("scaffold.py", "_js_routed_lane"): "init writes parser = istanbul for the lane it detects",
    ("scaffold.py", "_js_root_lane"): "init writes parser = istanbul for the lane it detects",
    ("toolchain.py", "<module>"): "the toolchain table: the format each runner's report is read in",
}


def _strings(node: ast.AST) -> set[str]:
    """The string constants one compare operand spells, a tuple, list or set of
    them included."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return {node.value}
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return set().union(*map(_strings, node.elts))
    return set()


def _names_parser(node: ast.AST) -> bool:
    return (isinstance(node, ast.Name) and node.id == "parser") or (
        isinstance(node, ast.Attribute) and node.attr == "parser")


def _parser_compare(node: ast.Compare) -> bool:
    """`parser` against a string, or a format name against anything."""
    operands = [node.left, *node.comparators]
    spelled = set().union(*map(_strings, operands))
    return bool(spelled & FORMAT_NAMES) or (bool(spelled) and any(map(_names_parser, operands)))


class _Sites(ast.NodeVisitor):
    """Where one module compares, reads or spells a parser, by enclosing function."""

    def __init__(self):
        self.where = ["<module>"]
        self.compares: list[int] = []
        self.reads: set[str] = set()
        self.names: set[str] = set()

    def _inside(self, node):
        self.where.append(node.name)
        self.generic_visit(node)
        self.where.pop()

    visit_FunctionDef = visit_AsyncFunctionDef = _inside

    def visit_Compare(self, node):
        if _parser_compare(node):
            self.compares.append(node.lineno)
        self.generic_visit(node)

    def visit_Attribute(self, node):
        if node.attr == "parser" and isinstance(node.ctx, ast.Load):
            self.reads.add(self.where[-1])
        self.generic_visit(node)

    def visit_Constant(self, node):
        if node.value in FORMAT_NAMES:
            self.names.add(self.where[-1])


def _sites(text: str) -> _Sites:
    sites = _Sites()
    sites.visit(ast.parse(text))
    return sites


def _modules():
    src = source_tree.root()
    for path in sorted(src.rglob("*.py")):
        rel = path.relative_to(src).as_posix()
        if rel != OWNER:
            yield rel, _sites(path.read_text(encoding="utf-8"))


def _line_of(text: str, needle: str) -> int:
    return text.splitlines().index(needle) + 1


def test_no_module_but_coverage_format_compares_a_parser_string():
    found = [f"{rel}:{line}" for rel, sites in _modules() for line in sites.compares]

    assert found == []


def test_every_other_read_of_a_lanes_parser_writes_it_out():
    found = {(rel, where) for rel, sites in _modules() for where in sites.reads}

    assert found == set(ALLOWED_READS)


def test_every_other_spelling_of_a_format_name_writes_it_out():
    found = {(rel, where) for rel, sites in _modules() for where in sites.names}

    assert found == set(ALLOWED_NAMES)


def test_the_scans_read_the_tree_the_mutation_stage_names(tmp_path, monkeypatch):
    (tmp_path / "lanes.py").write_text("def pick(lane):\n    return lane.parser\n", encoding="utf-8")
    monkeypatch.setenv(source_tree.ENV, str(tmp_path))

    assert [(rel, sites.reads) for rel, sites in _modules()] == [("lanes.py", {"pick"})]


@pytest.mark.parametrize("compare", [
    'lane.parser == "coveragepy"',
    'lane.parser != "coveragepy"',
    'parser in ("istanbul", "lcov")',
    '"cobertura" == spec.parser',
    'fmt == "istanbul"',
    '"coveragepy" in names',
])
def test_the_scan_catches_each_shape_a_parser_test_takes(compare):
    assert _sites(f"def f():\n    return {compare}\n").compares == [2]


@pytest.mark.parametrize("name", sorted(coverage_format._FORMATS))
def test_every_registered_format_name_is_guarded(name):
    """A format name compared against anything but `parser` still fails."""
    assert _sites(f'def f(fmt):\n    return fmt == "{name}"\n').compares == [2]


PLANTED = [("lanes.py", '    return lane.parser == "jacoco"'),
           ("doctor.py", '    return parser in ("lcov", "cobertura")')]


@pytest.mark.parametrize(("module", "plant"), PLANTED, ids=[m for m, _ in PLANTED])
def test_a_compare_planted_in_a_scratch_copy_fails_the_guard_by_file_and_line(
        tmp_path, monkeypatch, module, plant):
    copy = tmp_path / "crapkit"
    shutil.copytree(source_tree.root(), copy, ignore=shutil.ignore_patterns("__pycache__"))
    target = copy / module
    text = target.read_text(encoding="utf-8") + f"\n\ndef _planted(lane, parser):\n{plant}\n"
    target.write_text(text, encoding="utf-8")
    monkeypatch.setenv(source_tree.ENV, str(copy))

    with pytest.raises(AssertionError) as failed:
        test_no_module_but_coverage_format_compares_a_parser_string()

    assert f"{module}:{_line_of(text, plant)}" in str(failed.value)


@pytest.mark.parametrize("compare", ['parser not in covered', 'lane.parser is None',
                                     'name == "py"'])
def test_the_scan_passes_compares_that_test_no_parser_string(compare):
    assert _sites(f"def f():\n    return {compare}\n").compares == []
