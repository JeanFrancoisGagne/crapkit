"""crapkit's C# reader: switch expressions and property/indexer accessors.

Each shape is read through `analyze.analyze_source`, the seam every command
measures through. Hand counts follow NIST SP 500-235 sec. 4.1 (1 + binary
decisions, a switch expression arm each, `_` excluded; `ccn_mod` counts a whole
switch expression once, so `ccn = min(ccn_std, ccn_mod)` counts it once) and the
C# language specification for names and spans. The last section pins stock
lizard 1.24.0 on each corrected shape so this module retires when upstream fixes
them.
"""
from __future__ import annotations

from pathlib import Path

import lizard
import lizard_languages
import pytest
from lizard_languages.csharp import CSharpReader as _StockCSharpReader

from crapkit import analyze
from crapkit.analyze import UnanalyzableFile, analyze_source
from crapkit.cli import main

from cli_inproc_repo import commit_all, git

PROBES = Path(__file__).resolve().parents[1] / "accuracy" / "analysis_oracles" / "probes" / "cs"

CS_TOML = ('[crapkit]\ntarget = 6\n\n[[scope]]\nname = "app"\npaths = ["src"]\n'
           'languages = ["csharp"]\ncoverage_optional = true\n')


def _probe(name: str) -> str:
    return (PROBES / name).read_text(encoding="utf-8")


def _rows(source: str, path: str = "src/A.cs") -> dict[str, tuple]:
    """Each row by long_name: (start, end, ccn_std, ccn_mod, ccn)."""
    return {record.long_name: (record.start, record.end, record.ccn_std, record.ccn_mod, record.ccn)
            for record in analyze_source(path, source, note=False)}


def _stock_analyze(name: str, source: str):
    """Run stock lizard 1.24.0's CSharpReader directly, bypassing crapkit's rebind."""
    analyzer = lizard.FileAnalyzer(lizard.get_extensions([]))
    context = lizard.FileInfoBuilder(name)
    reader = _StockCSharpReader(context)
    tokens = reader.generate_tokens(source)
    for processor in analyzer.processors:
        tokens = processor(tokens, reader)
    for _ in reader(tokens, reader):
        pass
    return context.fileinfo.function_list


# --- registration ----------------------------------------------------------------

@pytest.mark.parametrize("suffix", [".cs", ".CS"])
def test_csharp_suffix_resolves_to_the_corrected_reader(suffix):
    from crapkit.lizardcsharp import CorrectedCSharpReader

    assert lizard.get_reader_for(f"probe{suffix}") is CorrectedCSharpReader


def test_register_raises_when_lizard_resolves_something_else(monkeypatch):
    from crapkit import lizardcsharp

    monkeypatch.setattr(lizard_languages, "CSharpReader", lizard_languages.CSharpReader)
    monkeypatch.setattr(lizardcsharp.lizard, "get_reader_for",
                        lambda _: lizardcsharp._StockCSharpReader)

    with pytest.raises(RuntimeError, match="resolves '.cs' to CSharpReader"):
        lizardcsharp.register()


# --- switch expressions ----------------------------------------------------------

def test_expression_bodied_switch_member_scores_beside_block_method():
    """GapSwitchMember: Sign has 2 non-discard arms + `_` (ccn_std 3, ccn_mod 2, ccn 2);
    Twice beside it scores ccn 1; the file is analyzable with no *global* row."""
    source = _probe("GapSwitchMember.cs")

    records = analyze._source_records("src/GapSwitchMember.cs", source)

    assert not isinstance(records, UnanalyzableFile)
    assert [(r.long_name, r.start, r.end, r.ccn_std, r.ccn_mod, r.ccn) for r in records] == [
        ("GapSwitchMember::Sign( int x)", 7, 12, 3, 2, 2),
        ("GapSwitchMember::Twice( int x)", 14, 17, 1, 1, 1),
    ]


def test_single_line_expression_bodied_switch_member_scores_ccn_2():
    source = ("public class C\n{\n"
              "    int S(int x) => x switch { 1 => 1, 2 => 2, _ => 0 };\n"
              "    int Other(int y) { if (y > 0) return y; return 0; }\n"
              "}\n")

    assert _rows(source) == {
        "C::S( int x)": (3, 3, 3, 2, 2),
        "C::Other( int y)": (4, 4, 2, 2, 2),
    }


def test_block_bodied_method_with_three_arm_switch_expression_scores_ccn_2():
    """GapSwitchInBlock: 3 non-discard arms + `_` -> ccn_std 4, ccn_mod 2, ccn 2."""
    records = analyze_source("src/GapSwitchInBlock.cs", _probe("GapSwitchInBlock.cs"))

    assert [(r.long_name, r.start, r.end, r.ccn_std, r.ccn_mod, r.ccn) for r in records] == [
        ("GapSwitchInBlock::Name( int n)", 6, 16, 4, 2, 2),
    ]


def test_switch_expression_with_when_guard_and_logical_operator():
    """2 non-discard arms + `&&` in guard + `_` -> ccn_std 4, ccn_mod 3, ccn 3."""
    source = ("public class C\n{\n"
              "    int Classify(int x) => x switch\n"
              "    {\n"
              "        int n when n > 10 => 2,\n"
              "        int n when n > 0 && n <= 10 => 1,\n"
              "        _ => 0,\n"
              "    };\n"
              "}\n")

    assert _rows(source) == {"C::Classify( int x)": (3, 8, 4, 3, 3)}


def test_nested_switch_expression_counts_both_switches_and_all_non_discard_arms():
    """Outer: 2 arms + `_`; inner: 2 arms + `_`. ccn_std = 1+2+2 = 5, ccn_mod = 1+1+1 = 3."""
    source = ("public class C\n{\n"
              "    int Pick(int x, int y) => x switch\n"
              "    {\n"
              "        1 => y switch { 1 => 10, 2 => 20, _ => 30 },\n"
              "        2 => 2,\n"
              "        _ => 0,\n"
              "    };\n"
              "}\n")

    assert _rows(source) == {"C::Pick( int x , int y)": (3, 8, 5, 3, 3)}


def test_switch_expression_with_property_patterns_and_trailing_code():
    """Braces and commas inside `{ Length: 0, ... }` do not close the switch or split arms;
    a ternary after the switch's closing `}` still belongs to the member."""
    source = ("public class C\n{\n"
              "    int Rank(string s) => (s switch\n"
              "    {\n"
              "        { Length: 0 } => 0,\n"
              "        { Length: > 5, Chars: _ } => 2,\n"
              "        _ => 1,\n"
              "    }) + (s == null ? 1 : 0);\n"
              "}\n")

    assert _rows(source) == {"C::Rank( string s)": (3, 8, 4, 3, 3)}


def test_lambda_inside_switch_arm_or_expression_member_is_not_counted_as_an_arm():
    source = ("public class C\n{\n"
              "    int Apply(int x, System.Func<int, int> fn) => x switch\n"
              "    {\n"
              "        1 => fn(x => x + 1),\n"
              "        _ => 0,\n"
              "    };\n"
              "    System.Func<int, int> Make() => a => { if (a > 0) return a; return 0; };\n"
              "}\n")

    assert _rows(source) == {
        "C::Apply( int x , System . Func<int,int> fn)": (3, 7, 2, 2, 2),
        "C::Make()": (8, 8, 2, 2, 2),
    }


# --- property and indexer accessors ----------------------------------------------

def test_property_getter_with_if_scores_one_row_named_after_property():
    """GapGetterIf: one row `C::Sign` spanning lines 8..18 at ccn 2; no `C::if` row."""
    records = analyze_source("src/GapGetterIf.cs", _probe("GapGetterIf.cs"))

    assert [(r.long_name, r.start, r.end, r.ccn_std, r.ccn_mod, r.ccn) for r in records] == [
        ("C::Sign", 8, 18, 2, 2, 2),
    ]


def test_property_set_and_init_accessors_score_under_property_name():
    source = ("public class C\n{\n"
              "    private int x;\n"
              "    public int Both\n"
              "    {\n"
              "        get { if (x > 0) return x; return 0; }\n"
              "        set { if (value >= 0) x = value; }\n"
              "    }\n"
              "    public int InitOnly\n"
              "    {\n"
              "        get => x;\n"
              "        init { if (value > 0) x = value; }\n"
              "    }\n"
              "    public int ExprAccessors\n"
              "    {\n"
              "        get => x > 0 ? 1 : 0;\n"
              "        set => x = value > 0 ? value : 0;\n"
              "    }\n"
              "}\n")

    assert _rows(source) == {
        "C::Both": (4, 8, 3, 3, 3),
        "C::InitOnly": (9, 13, 2, 2, 2),
        "C::ExprAccessors": (14, 18, 3, 3, 3),
    }


def test_indexer_accessors_score_under_indexer_with_parameter_count():
    source = ("public class C\n{\n"
              "    private int[] items;\n"
              "    public int this[int i]\n"
              "    {\n"
              "        get { if (i > 0) return items[i]; return 0; }\n"
              "        set { if (i > 0 && value > 0) items[i] = value; }\n"
              "    }\n"
              "    public int this[string key] => key != null ? 1 : 0;\n"
              "    public extern int this[long id];\n"
              "}\n")

    records = analyze_source("src/Idx.cs", source)

    assert [(r.long_name, r.start, r.end, r.params, r.ccn_std, r.ccn) for r in records] == [
        ("C::this [ int i]", 4, 8, 1, 4, 4),
        ("C::this [ string key]", 9, 9, 1, 2, 2),
    ]


def test_auto_properties_give_no_row_and_expression_bodied_getter_keeps_ccn_2():
    source = ("public class C\n{\n"
              "    private int x;\n"
              "    public int Auto { get; set; }\n"
              "    public int ReadOnly { get; }\n"
              "    public int InitAuto { get; init; } = 1;\n"
              "    public int PrivSet { get; private set; }\n"
              "    public int P => x > 0 ? 1 : 0;\n"
              "    public int S => x switch { 1 => 1, 2 => 2, _ => 0 };\n"
              "}\n")

    assert _rows(source) == {
        "C::P": (8, 8, 2, 2, 2),
        "C::S": (9, 9, 3, 2, 2),
    }


def test_namespaces_interfaces_enums_and_field_initializers_do_not_open_property_rows():
    source = ("namespace Shop.Billing\n{\n"
              "    public enum Status { Open = 1, Closed = 2 }\n"
              "    public record Pair(int A, int B);\n"
              "    public record struct Tag(int Id) { public int Label => Id > 0 ? 1 : 0; }\n"
              "    public interface IPricer { int Total { get; } int Eval(int x); }\n"
              "    public class Pricer : IPricer\n    {\n"
              "        private readonly System.Func<int, int> fn = x => x > 0 ? 1 : 0;\n"
              "        private readonly int[] vals = new int[] { 1, 2, 3 };\n"
              "        public int Total { get { if (vals.Length > 0) return vals[0]; return 0; } }\n"
              "        public int this[System.Collections.Generic.List<int> ks] => ks.Count > 0 ? ks[0] : 0;\n"
              "        public int Eval(int x) { return fn(x); }\n"
              "    }\n"
              "}\n")

    assert _rows(source) == {
        "Shop.Billing::Label": (5, 5, 2, 2, 2),
        "Shop.Billing::Pricer::Total": (11, 11, 2, 2, 2),
        "Shop.Billing::Pricer::this [ System . Collections . Generic . List<int> ks]": (12, 12, 2, 2, 2),
        "Shop.Billing::Pricer::Eval( int x)": (13, 13, 1, 1, 1),
    }


# --- metamorphic invariants ------------------------------------------------------

def test_adding_a_switch_expression_arm_raises_ccn_std_by_one_and_keeps_ccn():
    two = ("public class C\n{\n"
           "    int S(int x) => x switch { 1 => 1, 2 => 2, _ => 0 };\n"
           "}\n")
    three = ("public class C\n{\n"
             "    int S(int x) => x switch { 1 => 1, 2 => 2, 3 => 3, _ => 0 };\n"
             "}\n")

    (before,) = analyze_source("src/M.cs", two)
    (after,) = analyze_source("src/M.cs", three)

    assert (after.ccn_std - before.ccn_std, after.ccn - before.ccn) == (1, 0)


def test_adding_an_if_in_a_getter_raises_ccn_by_one():
    one = ("public class C\n{\n    private int x;\n"
           "    public int P { get { if (x > 0) return 1; return 0; } }\n}\n")
    two = ("public class C\n{\n    private int x;\n"
           "    public int P { get { if (x > 0) return 1; if (x < 0) return -1; return 0; } }\n}\n")

    (before,) = analyze_source("src/G.cs", one)
    (after,) = analyze_source("src/G.cs", two)

    assert (after.ccn_std - before.ccn_std, after.ccn - before.ccn) == (1, 1)


def test_moving_a_getters_body_into_a_method_keeps_ccn_unchanged():
    getter = ("public class C\n{\n    private int x;\n"
              "    public int Sign\n    {\n        get\n        {\n"
              "            if (x > 0) return 1;\n"
              "            if (x < 0) return -1;\n"
              "            return 0;\n        }\n    }\n}\n")
    method = ("public class C\n{\n    private int x;\n"
              "    public int Sign()\n    {\n"
              "        if (x > 0) return 1;\n"
              "        if (x < 0) return -1;\n"
              "        return 0;\n    }\n}\n")

    (as_prop,) = analyze_source("src/P.cs", getter)
    (as_method,) = analyze_source("src/M.cs", method)

    assert (as_prop.ccn_std, as_prop.ccn_mod, as_prop.ccn) == (
        as_method.ccn_std, as_method.ccn_mod, as_method.ccn)


# --- hook-precommit on staged switch-expression files ----------------------------

def _repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "src" / "Shop").mkdir(parents=True)
    (root / "crapkit.toml").write_text(CS_TOML, encoding="utf-8")
    (root / ".gitignore").write_text(".crapkit/\n", encoding="utf-8")
    git(root, "init", "-q")
    commit_all(root, "init")
    return root


def test_hook_precommit_passes_staged_switch_expression_file_under_ceiling(tmp_path, capsys):
    root = _repo(tmp_path)
    (root / "src" / "Shop" / "Sign.cs").write_text(_probe("GapSwitchMember.cs"), encoding="utf-8")
    git(root, "add", "-A")

    code = main(["hook-precommit", "--repo", str(root)])
    out = capsys.readouterr()

    assert code == 0, out.out + out.err
    assert "could not be read" not in out.out + out.err


def test_hook_precommit_judges_over_ceiling_switch_expression_by_ccn_not_unanalyzable(tmp_path, capsys):
    root = _repo(tmp_path)
    over = ("public class Heavy\n{\n"
            "    int Decide(int x, bool a, bool b, bool c, bool d, bool e, bool f) => x switch\n"
            "    {\n"
            "        1 when a && b && c && d && e && f => 1,\n"
            "        2 => 2,\n"
            "        _ => 0,\n"
            "    };\n"
            "}\n")
    (root / "src" / "Shop" / "Heavy.cs").write_text(over, encoding="utf-8")
    git(root, "add", "-A")

    code = main(["hook-precommit", "--repo", str(root)])
    out = capsys.readouterr()
    text = out.out + out.err

    assert code == 6, text
    assert "Heavy::Decide" in text
    assert "could not be read" not in text
    assert "*global*" not in text


# --- uncorrected shapes match stock lizard's ccn_std -----------------------------

@pytest.mark.parametrize("filename", ["Equivalence.cs", "Kinds.cs"])
def test_uncorrected_probes_match_stock_lizard_ccn_std(filename):
    source = _probe(filename)
    stock = {fn.long_name: fn.cyclomatic_complexity for fn in _stock_analyze(filename, source)}
    mine = {r.long_name: r.ccn_std for r in analyze_source(f"src/{filename}", source)}

    assert mine == stock


# --- upstream retirement pins (fail when lizard fixes each defect) ---------------

def test_stock_lizard_still_lists_global_on_expression_bodied_switch_member():
    """Retirement pin: fails when upstream lizard fixes expression-bodied switch members."""
    fns = _stock_analyze("GapSwitchMember.cs", _probe("GapSwitchMember.cs"))

    assert "*global*" in [fn.name for fn in fns]


def test_stock_lizard_still_counts_no_arm_on_block_switch_expression():
    """Retirement pin: fails when upstream lizard counts switch expression arms."""
    (fn,) = _stock_analyze("GapSwitchInBlock.cs", _probe("GapSwitchInBlock.cs"))

    assert fn.cyclomatic_complexity == 1


def test_stock_lizard_still_reports_property_getter_if_as_row_named_if():
    """Retirement pin: fails when upstream lizard records property accessor bodies."""
    fns = _stock_analyze("GapGetterIf.cs", _probe("GapGetterIf.cs"))

    assert [(fn.long_name, fn.cyclomatic_complexity) for fn in fns] == [("C::if( x>0)", 1)]
