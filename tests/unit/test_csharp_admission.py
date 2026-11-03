"""C# enters the file universe as a cc-only language, on lizard 1.24.0's CSharpReader.

`languages = ["csharp"]` claims `.cs`, and crapkit reads it with lizard's own
reader and no correction of its own. The shapes it reads right are pinned
here with their hand counts. Four shapes it reads wrong are pinned as lizard
reads them today, each a named limit in docs/configuration.md and a defect
row in tests/accuracy/analysis_oracles/rulings.tsv: an expression-bodied
switch member (the file is refused), a switch expression in a block (no arm
counts), a property getter's `if` (a row named `C::if`) and a `foreach`
(no decision).
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from crapkit import analyze, mutate
from crapkit.analyze import UnanalyzableFile, analyze_source
from crapkit.cli import main
from crapkit.config import Config, Scope, load_config_text
from crapkit.errors import ConfigError
from crapkit.languages import LANGUAGE_EXTENSIONS
from crapkit.scaffold import sniff_scopes
from crapkit.universe import scan_files

from cli_inproc_repo import commit_all, git

CS_SCOPE = Scope(name="app", paths=("src",), languages=("csharp",))
CS_TOML = ('[crapkit]\ntarget = 6\n\n[[scope]]\nname = "app"\npaths = ["src"]\n'
           'languages = ["csharp"]\ncoverage_optional = true\n')
GITIGNORE = ".crapkit/\n"


def _class(body: str, name: str = "C") -> str:
    return f"public class {name}\n{{\n{body}}}\n"


# --- the config seam ----------------------------------------------------------

def test_a_scope_can_declare_csharp():
    cfg = load_config_text('[[scope]]\nname = "app"\npaths = ["src"]\n'
                           'languages = ["csharp"]\ncoverage_optional = true\n')

    assert cfg.scopes[0].languages == ("csharp",)
    assert cfg.coverage_optional_scopes == frozenset({"app"})


def test_csharp_claims_the_cs_suffix_and_no_other():
    assert LANGUAGE_EXTENSIONS["csharp"] == (".cs",)


def test_a_language_crapkit_does_not_read_still_stops_the_load():
    with pytest.raises(ConfigError, match="no-such-language"):
        load_config_text('[[scope]]\nname = "app"\npaths = ["src"]\nlanguages = ["no-such-language"]\n')


# --- the file universe --------------------------------------------------------

def test_cs_files_join_a_csharp_scope():
    uni = scan_files(["src/Shop/Invoice.cs", "src/Shop/Shop.csproj", "src/notes.md"],
                     Config(scopes=(CS_SCOPE,)))

    assert uni.by_scope == {"app": ["src/Shop/Invoice.cs"]}


def test_init_sniffs_a_dotnet_project_directory_as_a_csharp_scope():
    assert sniff_scopes(["src/Shop/Invoice.cs", "src/Shop/Cart.cs"]) == {"src": ("csharp",)}


# --- the shapes lizard's reader reads right ------------------------------------

LOCAL = ("    int Outer(int n)\n    {\n        int Inner(int m)\n        {\n"
         "            if (m > 0)\n            {\n                return m;\n            }\n"
         "            return 0;\n        }\n        return Inner(n);\n    }\n")
ASYNC = ("    async Task<int> Fetch(int n)\n    {\n        if (n > 0)\n        {\n"
         "            await Task.Delay(n);\n        }\n        return n;\n    }\n")
RECORD = ("public record Point(int X, int Y)\n{\n    public int Quadrant()\n    {\n"
          "        if (X > 0 && Y > 0)\n        {\n            return 1;\n        }\n"
          "        return 0;\n    }\n}\n")
TOTAL = ("    int Total(int a)\n    {\n        if (a > 0)\n        {\n            return a;\n"
         "        }\n        return 0;\n    }\n")
SWITCH = ("    int Pick(int a)\n    {\n        switch (a)\n        {\n            case 1:\n"
          "                return 10;\n            case 2:\n                return 20;\n"
          "            default:\n                return 0;\n        }\n    }\n")

# (source, the one row's name, ccn_std, ccn_mod, ccn), each counted by hand from
# NIST SP 500-235 sec. 4.1; ccn_mod counts a switch once.
READS_RIGHT = {
    "expression-bodied": (_class("    int Sign(int x) => x > 0 ? 1 : 0;\n"),
                          "C::Sign( int x)", 2, 2, 2),
    "local-function": (_class(LOCAL), "C::Outer( int n)", 2, 2, 2),
    "async": ("using System.Threading.Tasks;\n\n" + _class(ASYNC), "C::Fetch( int n)", 2, 2, 2),
    "record": (RECORD, "Quadrant()", 3, 3, 3),
    "file-scoped-namespace": ("namespace Shop.Billing;\n\n" + _class(TOTAL),
                              "C::Total( int a)", 2, 2, 2),
    "namespaced-class": ("namespace Shop.Billing\n{\n" + _class(TOTAL) + "}\n",
                         "Shop.Billing::C::Total( int a)", 2, 2, 2),
    "switch-statement": (_class(SWITCH), "C::Pick( int a)", 3, 2, 2),
}


@pytest.mark.parametrize("shape", sorted(READS_RIGHT))
def test_a_shape_lizards_reader_reads_right_scores_its_hand_count(shape):
    source, name, ccn_std, ccn_mod, ccn = READS_RIGHT[shape]

    (record,) = analyze_source(f"src/{shape}.cs", source)

    assert (record.long_name, record.ccn_std, record.ccn_mod, record.ccn) == (
        name, ccn_std, ccn_mod, ccn)


def test_a_local_function_is_charged_to_the_method_that_holds_it():
    """No row for Inner: its `if` is a decision of Outer."""
    names = [record.long_name for record in analyze_source("src/L.cs", _class(LOCAL))]

    assert names == ["C::Outer( int n)"]


def test_one_added_if_raises_ccn_by_exactly_one():
    (before,) = analyze_source("src/C.cs", _class(TOTAL))
    added = TOTAL.replace("        return 0;\n", "        if (a < -5)\n        {\n"
                          "            return -1;\n        }\n        return 0;\n")
    (after,) = analyze_source("src/C.cs", _class(added))

    assert (after.ccn_std - before.ccn_std, after.ccn - before.ccn) == (1, 1)


# --- the four shapes it reads wrong, pinned as it reads them today ------------------

PROBES = Path(__file__).resolve().parents[1] / "accuracy" / "analysis_oracles" / "probes" / "cs"


def _probe(name: str) -> str:
    return (PROBES / name).read_text(encoding="utf-8")


def test_an_expression_bodied_switch_member_makes_the_file_unanalyzable():
    """Limit LZ-CS-SWITCH-MEMBER: lizard lists its `*global*` pseudo-function among
    the functions, so the whole file, Twice beside Sign included, scores zero rows."""
    refused = analyze._source_records("src/GapSwitchMember.cs", _probe("GapSwitchMember.cs"))

    assert isinstance(refused, UnanalyzableFile)
    assert analyze_source("src/GapSwitchMember.cs", _probe("GapSwitchMember.cs"),
                          note=False) == []


def test_a_switch_expression_in_a_block_counts_no_arm():
    """Limit LZ-CS-SWITCH-IN-BLOCK: three arms and a `_` default read ccn 1; by hand
    ccn_std is 4."""
    (record,) = analyze_source("src/GapSwitchInBlock.cs", _probe("GapSwitchInBlock.cs"))

    assert (record.long_name, record.ccn_std, record.ccn) == (
        "GapSwitchInBlock::Name( int n)", 1, 1)


def test_a_property_getters_if_comes_back_as_a_row_named_if():
    """Limit LZ-CS-GETTER-IF: no row named Sign; the getter's decision sits in a row
    named C::if at ccn 1, which by hand is Sign at ccn 2."""
    records = analyze_source("src/GapGetterIf.cs", _probe("GapGetterIf.cs"))

    assert [(record.long_name, record.ccn) for record in records] == [("C::if( x>0)", 1)]


def test_a_foreach_is_no_decision():
    """Limit LZ-CS-FOREACH: lizard's CSharpReader counts `for`, `while` and the
    `while` of a `do`, and no `foreach`, so Loops reads 4 where the hand count is 5."""
    loops = [record for record in analyze_source("src/Kinds.cs", _probe("Kinds.cs"))
             if record.long_name.startswith("Kinds::Loops(")]

    assert [(record.ccn_std, record.ccn) for record in loops] == [(4, 4)]


# --- a repo: the 60-second start, doctor and the commit gate --------------------

INVOICE = _class(TOTAL, name="Invoice")


@pytest.fixture()
def dotnet_repo(tmp_path: Path) -> Path:
    """A .NET-shaped repo: src/<Project>/*.cs under one cc-only csharp scope."""
    root = tmp_path / "repo"
    (root / "src" / "Shop").mkdir(parents=True)
    (root / "src" / "Shop" / "Invoice.cs").write_text(INVOICE, encoding="utf-8")
    (root / "src" / "Shop" / "Kinds.cs").write_text(_class(SWITCH), encoding="utf-8")
    (root / "crapkit.toml").write_text(CS_TOML, encoding="utf-8")
    (root / ".gitignore").write_text(GITIGNORE, encoding="utf-8")
    git(root, "init", "-q")
    commit_all(root, "init")
    return root


def test_the_60_second_start_runs_clean_on_a_csharp_only_repo(dotnet_repo, capsys):
    """doctor, coverage with no lane, ratchet seed, the adoption commit, verify."""
    repo = str(dotnet_repo)

    codes = [main(["doctor", "--repo", repo]), main(["coverage", "--repo", repo]),
             main(["ratchet", "seed", "--repo", repo])]
    commit_all(dotnet_repo, "adopt crapkit")
    codes.append(main(["verify", "--repo", repo]))
    out = capsys.readouterr()

    assert codes == [0, 0, 0, 0], out.out + out.err
    assert "could not be tokenized" not in out.err


def test_inventory_counts_both_files_and_both_methods_of_the_csharp_scope(dotnet_repo, capsys):
    assert main(["inventory", "--json", "--repo", str(dotnet_repo)]) == 0
    summary = json.loads(capsys.readouterr().out)

    assert (summary["files"], summary["functions"]) == (2, 2)


def test_the_commit_gate_refuses_a_staged_expression_bodied_switch_member(dotnet_repo, capsys):
    (dotnet_repo / "src" / "Shop" / "Sign.cs").write_text(_probe("GapSwitchMember.cs"),
                                                         encoding="utf-8")
    git(dotnet_repo, "add", "-A")

    code = main(["hook-precommit", "--repo", str(dotnet_repo)])
    out = capsys.readouterr()

    assert code == 6, out.out + out.err
    assert "src/Shop/Sign.cs" in out.out + out.err


# --- the measurements C# does not take yet ------------------------------------

def test_mutate_refuses_csharp_by_name():
    reason = mutate.UNMUTABLE["csharp"]

    assert "List<int>" in reason


def test_csharp_enters_at_the_first_analysis_number():
    assert analyze.ANALYSIS_VERSIONS["csharp"] == analyze.FIRST_ANALYSIS_VERSION
