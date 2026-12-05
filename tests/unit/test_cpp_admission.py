"""The C family enters as ONE language, `cpp`, on the reader lizard already ships.

A `c` label beside a `cpp` one is unimplementable, not merely unwanted. lizard
resolves every C and C++ suffix to a single `CLikeReader`, so the two labels
could never measure differently — and `.h` is the header both dialects use, so
no rule assigns it to one of them. One label, nine suffixes: lizard's six plus
`.hh`, `.hxx` and `.ipp` declared through `analyze._SUFFIX_READERS`.

Admission is the two constants Rust needed (`SUPPORTED_LANGUAGES`,
`LANGUAGE_EXTENSIONS`) plus the three header table entries: `CLikeReader` is
lizard's oldest and needs no correction. The measurement work was cognitive
complexity, where every C++ rvalue reference read as a logical `and`; see the
last section.
"""
import csv
import json
import subprocess
from pathlib import Path

import lizard
import pytest

from crapkit import analyze, lizardclike
from crapkit.analyze import ANALYSIS_VERSION, ANALYSIS_VERSIONS, analysis_version_of, analyze_source
from crapkit.cli.claude_hook import _suffixes as claude_hook_suffixes
from crapkit.config import SUPPORTED_LANGUAGES, Config, Scope, load_config_text
from crapkit.gitio import _binary_source_paths
from crapkit.mutate import file_mutants, mutation_language, refusal
from crapkit.scaffold import sniff_scopes, source_candidates
from crapkit.universe import LANGUAGE_EXTENSIONS, scan_files

ROOT = Path(__file__).resolve().parent.parent.parent

CPP_SCOPE = Scope(name="src", paths=("src",), languages=("cpp",))

# Five if/else-if links plus the base: ccn 6, hand-counted.
CLASSIFY = """int classify(int n) {
    if (n == 0) return 0;
    else if (n == 1) return 1;
    else if (n == 2) return 2;
    else if (n == 3) return 3;
    else if (n == 4) return 4;
    return 9;
}
"""
CLASSIFY_CCN = 6

# A header carries real code in C: an inline definition is not a declaration.
# Two ifs plus the base: ccn 3.
CLAMP_HEADER = """static inline int clamp(int v, int lo, int hi) {
    if (v < lo) return lo;
    if (v > hi) return hi;
    return v;
}
"""

# Three labelled arms plus `default`. Standard counts the three: ccn 4.
DISPATCH = """int dispatch(int n) {
    switch (n) {
        case 0: return 0;
        case 1: return 1;
        case 2: return 2;
        default: return 9;
    }
}
"""

# The 6-branch shape tests/unit/test_cognitive_reader_chain.py measures in
# Python, TypeScript, Swift and Kotlin, written in C++. ccn 6, cognitive 10.
PROBE = """int probe(int a, int b) {
    if (a > 0 && b > 0) {
        for (int i = 0; i < b; i++) {
            if (i == a) return i;
        }
    } else {
        while (b > 0) b--;
    }
    return 0;
}
"""


# Template header with ccn 6, cognitive 7, nloc 14:
# ccn: 1 + if + && + inner if + else if + else if = 6
# cognitive: if (+1) + && (+1) + inner if (+2 at depth 1) + else if (+1) + else if (+1) + else (+1) = 7
TEMPLATE_HEADER = """template <typename T>
T pick(T a, T b, bool flag) {
    if (a < b && flag) {
        if (a > 0) {
            return a;
        }
    } else if (a == b) {
        return b;
    } else if (b == 0) {
        return a;
    } else {
        return b;
    }
    return a;
}
"""

HEADER_PROBES = ROOT / "tests" / "accuracy" / "analysis_oracles" / "probes"


# --- the config seam ----------------------------------------------------------

def test_a_scope_can_declare_cpp():
    cfg = load_config_text(
        '[[scope]]\nname = "src"\npaths = ["src"]\nlanguages = ["cpp"]\n')

    assert cfg.scopes[0].languages == ("cpp",)


def test_a_cpp_scope_can_be_coverage_optional():
    """cc-only is the whole shape here: gcov and llvm-cov write neither of the
    two artifact formats crapkit parses."""
    cfg = load_config_text('[[scope]]\nname = "src"\npaths = ["src"]\n'
                           'languages = ["cpp"]\ncoverage_optional = true\n')

    assert cfg.coverage_optional_scopes == frozenset({"src"})


def test_there_is_no_second_label_for_c():
    """A `c` scope and a `cpp` scope would resolve to the same reader and score
    identically, and `.h` belongs to neither dialect alone. Rejecting the label
    says that once, at load time, instead of letting a user build a split
    crapkit cannot honour."""
    assert "c" not in SUPPORTED_LANGUAGES


# --- the file universe --------------------------------------------------------

def test_every_c_family_source_joins_its_scope():
    files = ["src/a.c", "src/b.cc", "src/c.cpp", "src/d.cxx", "src/e.h", "src/f.hpp",
             "src/g.hh", "src/h.hxx", "src/i.ipp"]

    uni = scan_files([*files, "src/notes.md"], Config(scopes=(CPP_SCOPE,)))

    assert uni.by_scope == {"src": sorted(files)}


# That each claimed suffix resolves to a reader declaring it, never to lizard's
# CLikeReader fallback, is one test for every language:
# test_reader_registration.test_every_admitted_suffix_resolves_to_a_reader_that_declares_it.


def test_hh_hxx_ipp_and_uppercase_hh_are_claimed_and_resolved():
    files = ["src/a.hh", "src/b.hxx", "src/c.ipp", "src/X.HH"]

    uni = scan_files(files, Config(scopes=(CPP_SCOPE,)))

    assert uni.by_scope == {"src": sorted(files)}
    assert uni.unclaimed == ()
    assert lizard.get_reader_for("src/X.HH") is lizardclike.CLikeReader
    (record,) = analyze_source("src/X.HH", CLAMP_HEADER)
    assert (record.long_name, record.ccn) == ("clamp( int v , int lo , int hi)", 3)


def test_objective_c_sources_are_not_claimed_by_a_cpp_scope():
    """`.m` and `.mm` belong to `ObjCReader`, which is a different reader with
    different rules; a cpp scope that swallowed them would measure them with the
    wrong one."""
    uni = scan_files(["src/a.m", "src/b.mm"], Config(scopes=(CPP_SCOPE,)))

    assert uni.by_scope == {"src": []}


def test_init_sniffs_a_c_directory_as_a_cpp_scope():
    assert sniff_scopes(["src/main.c", "src/util.h"]) == {"src": ("cpp",)}


def test_init_sniffs_a_hh_directory_as_a_cpp_scope():
    assert sniff_scopes(["src/a.hh", "src/b.hh"]) == {"src": ("cpp",)}
    assert source_candidates(["src/a.hh", "src/b.hxx", "src/c.ipp"]) == [
        "src/a.hh", "src/b.hxx", "src/c.ipp"]


def test_init_proposes_c_sources_and_headers_alike():
    assert source_candidates(["src/main.c", "src/util.h"]) == ["src/main.c", "src/util.h"]


def test_mutate_routes_hh_to_c_family_with_cpp_angle_rule():
    assert [mutation_language(f"src/a{ext}") for ext in (".hh", ".hxx", ".ipp")] == [
        "cpp", "cpp", "cpp"]
    assert refusal("cpp") is None
    src = ("inline bool ok(std::vector<int> v, long n) {\n"
           "    return static_cast<int>(n) < 10 && !v.empty();\n"
           "}\n")

    mutants = file_mutants(src, {1, 2}, mutation_language("src/a.hh"))

    assert [m.line for m in mutants] == [2, 2, 2]
    assert {m.op for m in mutants} == {"< -> <=", "< -> >=", "&& -> ||"}


def test_git_binary_diff_probe_includes_hh_hxx_and_ipp(tmp_path):
    def git(*args):
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True,
                       capture_output=True, text=True)

    git("init", "-q")
    git("config", "user.email", "test@example.com")
    git("config", "user.name", "Test")
    (tmp_path / ".gitattributes").write_text("*.hh binary\n*.hxx binary\n*.ipp binary\n",
                                             encoding="utf-8", newline="\n")
    src = tmp_path / "src"
    src.mkdir()
    for name in ("a.hh", "b.hxx", "c.ipp"):
        (src / name).write_text("inline int f() { return 1; }\n", encoding="utf-8", newline="\n")
    git("add", ".")
    git("commit", "-q", "-m", "init")
    for name in ("a.hh", "b.hxx", "c.ipp"):
        (src / name).write_text("inline int f() { return 2; }\n", encoding="utf-8", newline="\n")

    found = _binary_source_paths(tmp_path, ("HEAD",), ())

    assert sorted(found) == ["src/a.hh", "src/b.hxx", "src/c.ipp"]


def test_analysis_version_of_new_headers_matches_cpp_without_bump():
    expected = (("cpp", ANALYSIS_VERSIONS["cpp"]),)
    assert ANALYSIS_VERSIONS["cpp"] == 13
    for path in ("x.hh", "x.hxx", "x.ipp", "src/X.HH"):
        assert analysis_version_of(path) == expected


def test_claude_hook_suffixes_include_hh_hxx_and_ipp():
    assert {".hh", ".hxx", ".ipp"} <= claude_hook_suffixes()


# --- the measurement ----------------------------------------------------------

def test_one_reader_serves_every_suffix_in_the_family():
    """The fact that makes a c/cpp split unimplementable, pinned as a fact."""
    readers = {lizard.get_reader_for(f"a{ext}").__name__
               for ext in LANGUAGE_EXTENSIONS["cpp"]}

    assert readers == {"CLikeReader"}


def test_template_header_scores_identically_across_hpp_hh_hxx_and_ipp():
    """Metamorphic check: the same template bytes give identical records under
    .hpp and the three declared header suffixes, each mapped to CLikeReader."""
    for ext in (".hh", ".hxx", ".ipp"):
        assert analyze._SUFFIX_READERS.get(ext) is lizardclike.CLikeReader

    base = analyze_source("src/pick.hpp", TEMPLATE_HEADER)
    assert len(base) == 1
    assert (base[0].ccn, base[0].cognitive, base[0].nloc) == (6, 7, 14)

    for ext in (".hh", ".hxx", ".ipp"):
        got = analyze_source(f"src/pick{ext}", TEMPLATE_HEADER)
        assert [r._replace(path="") for r in got] == [r._replace(path="") for r in base]


@pytest.mark.parametrize("folder,filename", [
    ("hh", "clamp.hh"), ("hxx", "range.hxx"), ("ipp", "count.ipp")])
def test_header_probes_match_hand_and_treesitter_oracle(folder, filename):
    """Hand-counted values from mission-2-04's oracle.tsv match crapkit on all
    three suffixes; clamp.hh's nloc is hand-counted too, and clamp.hh matches
    .hpp byte for byte (nested ternary follows AO-COG-TERNARY-NEST)."""
    probe_dir = HEADER_PROBES / folder
    code = (probe_dir / filename).read_text(encoding="utf-8")
    measured = analyze_source(f"{folder}/{filename}", code)
    hpp = analyze_source(f"{folder}/{Path(filename).stem}.hpp", code)
    assert [r._replace(path="") for r in measured] == [r._replace(path="") for r in hpp]
    records = {r.long_name.split("(")[0].strip().split("::")[-1]: r for r in measured}
    with (probe_dir / "oracle.tsv").open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle, delimiter="\t"):
            record = records[row["function"]]
            if row["id"] == "clamp-sign" and row["metric"] in ("cognitive", "nesting"):
                continue  # nested ternary: recorded under AO-COG-TERNARY-NEST across C++
            assert str(getattr(record, row["metric"])) == row["expected"], (row["id"], row["metric"])
    if folder == "hh":
        assert (records["clamp"].nloc, records["sign"].nloc) == (9, 3)


def test_crapkit_reads_the_hand_counted_ccn_off_a_c_file():
    (record,) = analyze_source("src/classify.c", CLASSIFY)

    assert record.ccn == CLASSIFY_CCN


def test_a_header_is_measured_like_any_other_translation_unit():
    """The reason `.h` is claimed at all: C puts `static inline` bodies in
    headers, and a header dropped from the corpus drops that code with it."""
    (record,) = analyze_source("src/clamp.h", CLAMP_HEADER)

    assert (record.long_name, record.ccn) == ("clamp( int v , int lo , int hi)", 3)


def test_a_switch_scores_on_the_modified_column_exactly_as_it_does_in_typescript():
    """crapkit takes min(ccn_std, ccn_mod), and lizard's modified rule refunds
    every `case` and charges one for the `switch`. A three-arm dispatch reads 2,
    not 4 — the same answer the same shape gets in TypeScript today. Nothing
    about admitting C changes that policy; this pins that it did not."""
    (record,) = analyze_source("src/dispatch.c", DISPATCH)

    assert (record.ccn_std, record.ccn_mod, record.ccn) == (4, 2, 2)


def test_cpp_takes_the_standard_chain_with_cognitive_at_index_zero():
    """`CLikeReader` does not inherit the Swift preprocessor that drains the
    token stream ahead of index 0, so a 0 here would mean the family needs the
    second chain. 10 under the Sonar spec: if +1, && +1, for +2, inner if +3,
    else +1, while +2."""
    (record,) = analyze_source("src/probe.cpp", PROBE)

    assert (record.cognitive, record.ccn) == (10, 6)


# --- the surfaces that publish the language set -------------------------------

def test_the_schema_language_enum_carries_cpp():
    schema = json.loads((ROOT / "crapkit.schema.json").read_text(encoding="utf-8"))
    enum = schema["properties"]["scope"]["items"]["properties"]["languages"]["items"]["enum"]

    assert "cpp" in enum


def test_analysis_version_invalidates_records_measured_before_the_rvalue_fix():
    """Every C++ record cached at version 5 carries a cognitive score inflated by
    one per rvalue-reference parameter, and the cache keys on content plus this
    fingerprint."""
    assert ANALYSIS_VERSION > 5
