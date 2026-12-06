"""Every hand probe: crapkit's number for one function against a value worked
from an outside text before crapkit ran.

The probe files under probes/<lang>/ are measured once through the CLI
(conftest `probe_inventory`). Each probes.tsv row names a function, a metric
and the value its `source` column derives: the McCabe text in NIST SP 500-235,
the Sonar cognitive complexity paper, lizard's documented column definitions
or the language reference. A row whose `ruling` is set pins a recorded
difference instead (rulings.tsv): a definition crapkit documents, or a defect
that stays a strict xfail until it is fixed.

The grammar probes of the languages and suffixes 0.9.0 adds (oracles/
grammar_probes.py: probes/<dir>/oracle.tsv) are checked before crapkit reads
them: the tree-sitter counters (or, for .mts and .cts, the TypeScript
compiler) give each hand value, and stock lizard 1.24.0 gives it too unless
the row names the gap where lizard reads another value today. That is check 2
(the grammar oracle) for every calculation mission-2's language and
correction tickets change; each ticket brings check 1 and check 3 with it.
"""
import pytest

from accuracy.analysis_oracles import analysis_tables
from accuracy.analysis_oracles.oracles import grammar_probes as grammar
from accuracy.analysis_oracles.oracles import node_oracles, py_sonar
from accuracy.analysis_oracles.oracles import treesitter_counters as counters
from accuracy.analysis_oracles.test_lizard_tripwire import stock_rows
from accuracy.kit import oracles

pytestmark = pytest.mark.process
PROBES = analysis_tables.probes()


@pytest.mark.parametrize("probe", [pytest.param(probe, id=probe.key,
                                                marks=analysis_tables.marks(probe.ruling))
                                   for probe in PROBES])
def test_crapkit_matches_the_hand_value(probe, probe_inventory):
    actual = analysis_tables.value(probe_inventory, probe)

    analysis_tables.check(actual, probe.expected, probe.ruling)


def test_every_probe_file_is_named_by_a_probe():
    named = {probe.path for probe in PROBES} | {row.path for row in grammar.rows()}

    assert sorted(set(analysis_tables.probe_files()) - named) == []


# --- the grammar probes: hand, grammar oracle and stock lizard ---------------------------------

GRAMMAR = grammar.rows()
COMPILED = [row for row in GRAMMAR if row.path.endswith(grammar.COMPILER_SUFFIXES)]
TREESITTER = [row for row in GRAMMAR if row not in COMPILED]
RECORDED = [row for row in GRAMMAR if row.lizard]
# Each grammar 0.9.0 adds, with its equivalence probe and four-if function.
FOUR_DEEP = {"csharp": ("cs/Equivalence.cs", "FourDeep"), "kotlin": ("kt/Equivalence.kt", "fourDeep"),
             "ruby": ("rb/equivalence.rb", "four_deep"), "php": ("php/equivalence.php", "fourDeep"),
             "scala": ("scala/Equivalence.scala", "fourDeep"),
             "lua": ("lua/equivalence.lua", "four_deep")}
# The shapes mission-2-04 names (probed 2026-09-25), each with a probe where stock
# lizard reads another value than the hand count.
TICKET_GAPS = ("LZ-CS-GETTER-IF", "LZ-CS-SWITCH-IN-BLOCK", "LZ-CS-SWITCH-MEMBER",
               "LZ-KT-EXPRESSION-FUN", "LZ-KT-GETTER-NAME", "LZ-KT-GETTER-SPAN",
               "LZ-LUA-COLON-NAME", "LZ-LUA-END-BLOCKS", "LZ-PHP-MATCH-ONCE", "LZ-RB-END-BLOCKS",
               "LZ-RB-ENDLESS-CLASS", "LZ-RB-ENDLESS-TOP", "LZ-SCALA-CASE-ARMS",
               "LZ-SCALA-FUNCTION-VALUE", "LZ-SCALA-OPENING-LINE")


def _key(row) -> str:
    return row.key


@pytest.fixture(scope="module")
def treesitter_listing():
    files = analysis_tables.probe_files()
    return {path: grammar.treesitter_rows(path, files[path])
            for path in sorted({row.path for row in TREESITTER})}


@pytest.fixture(scope="module")
def compiler_listing(oracle, tmp_path_factory):
    oracle("typescript")
    files = analysis_tables.probe_files()
    work = tmp_path_factory.mktemp("esm-probes")
    paths = node_oracles.write({path: files[path] for path in {row.path for row in COMPILED}}, work)
    listed = node_oracles.functions(oracles.node_modules("push"), work, paths)
    return {path: [{"long_name": fn.name, "start": fn.start, "end": fn.end}
                   for fn in listed if fn.path == path] for path in paths}


@pytest.fixture(scope="module")
def lizard_listing(oracle):
    oracle("lizard")
    paths = sorted({row.path for row in RECORDED})
    listed = stock_rows(str(analysis_tables.PROBES), paths)
    return {path: [row for row in listed if row["path"] == path] for path in paths}


@pytest.mark.parametrize("row", TREESITTER, ids=_key)
def test_the_grammar_oracle_gives_the_hand_value(row, treesitter_listing):
    found = grammar.lookup(treesitter_listing[row.path], row.function)

    assert grammar.value(found, row.metric) == row.expected


@pytest.mark.parametrize("row", COMPILED, ids=_key)
def test_the_typescript_compiler_gives_the_hand_span(row, compiler_listing):
    found = grammar.lookup(compiler_listing[row.path], row.function)

    assert grammar.value(found, row.metric) == row.expected


@pytest.mark.parametrize("row", RECORDED, ids=_key)
def test_stock_lizard_reads_what_the_row_records(row, lizard_listing):
    actual = grammar.value(grammar.lookup(lizard_listing[row.path], row.function), row.metric)

    assert actual == row.lizard, (
        f"stock lizard now reads {actual}: if {row.gap or 'the row'} is fixed upstream, retire "
        "the gap and its rulings row")


def test_a_row_with_no_gap_reads_the_hand_value_in_lizard_too():
    assert [row.key for row in RECORDED if not row.gap and row.lizard != row.expected] == []


def test_every_gap_has_a_probe_where_lizard_reads_another_value():
    differing = {row.gap for row in RECORDED if row.gap and row.lizard != row.expected}
    named = {row.gap for row in GRAMMAR if row.gap}

    assert sorted((set(TICKET_GAPS) | named) - differing) == []


@pytest.mark.parametrize("language", sorted(FOUR_DEEP))
def test_one_probe_per_new_language_agrees_three_ways_on_ccn(language):
    """The equivalence probe: its header states the hand ccn, and every ccn_std row
    records stock lizard's reading with no gap (the oracle side is checked above)."""
    path = FOUR_DEEP[language][0]
    ccn = [row for row in GRAMMAR if row.path == path and row.metric == "ccn_std"]
    header = analysis_tables.probe_files()[path].decode("utf-8").splitlines()[:3]

    assert any("Hand ccn" in line for line in header)
    assert len(ccn) == 4
    assert [row.key for row in ccn if row.gap or row.lizard != row.expected] == []


def _hand_spans(path: str) -> list:
    spans: dict = {}
    for row in GRAMMAR:
        if row.path == path and row.metric in ("start", "end") and row.expected != "missing":
            spans.setdefault(row.function, {})[row.metric] = int(row.expected)
    return sorted((name, span["start"], span["end"]) for name, span in spans.items())


def _listed_spans(listed: list) -> list:
    return sorted((row["long_name"], row["start"], row["end"]) for row in listed)


def test_every_function_the_grammar_oracle_lists_has_its_hand_name_and_span(treesitter_listing):
    assert {path: _listed_spans(listed) for path, listed in treesitter_listing.items()} == {
        path: _hand_spans(path) for path in treesitter_listing}


def test_every_function_the_compiler_lists_has_its_hand_name_and_span(compiler_listing):
    assert {path: _listed_spans(listed) for path, listed in compiler_listing.items()} == {
        path: _hand_spans(path) for path in compiler_listing}


def _kinds(language: str) -> tuple[set, set]:
    """(every node kind, every short-circuit operator) in the language's probe files."""
    spec, kinds, operators = counters.SPECS[language], set(), set()
    for path, data in analysis_tables.probe_files().items():
        if counters.language_of(path) == language:
            stack = [counters.parse(language, data).root_node]
            while stack:
                node = stack.pop()
                kinds.add(counters.kind(node, spec))
                operators.add(counters.operator(node, spec, data))
                stack.extend(node.children)
    return kinds, operators


def _counted(spec) -> set:
    return (spec.ifs | spec.else_ifs | spec.loops | spec.switches | spec.cases | spec.catches
            | spec.ternaries | spec.guards | spec.coalescing | spec.early_returns | spec.modifiers)


@pytest.mark.parametrize("language", sorted(FOUR_DEEP))
def test_each_grammar_meets_every_decision_kind_its_counter_counts(language):
    """A grammar upgrade that renames a node fails here: every node kind and
    operator the counter counts appears in the language's probe files."""
    spec = counters.SPECS[language]
    kinds, operators = _kinds(language)

    assert sorted(_counted(spec) - kinds) == []
    assert sorted(spec.logical - operators) == []


def test_the_four_if_shape_reads_cognitive_10_and_depth_4_in_every_new_grammar_and_python(
        treesitter_listing):
    source = analysis_tables.probe_files()["py/equivalence.py"].decode("utf-8")
    python = py_sonar.count(next(fn for fn in py_sonar.functions(source) if fn.name == "four_deep"))
    found = {language: grammar.lookup(treesitter_listing[path], name)
             for language, (path, name) in FOUR_DEEP.items()}

    assert (python.cognitive, python.depth) == (10, 4)
    assert {language: (grammar.value(rows, "cognitive"), grammar.value(rows, "nesting"))
            for language, rows in found.items()} == {language: ("10", "4") for language in FOUR_DEEP}
