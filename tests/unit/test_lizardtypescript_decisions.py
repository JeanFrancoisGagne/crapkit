"""TypeScript and JavaScript decision and regex counts.

Each `??`, `??=` and `?.` adds one to cyclomatic complexity and zero to
cognitive complexity (NIST SP 500-235 sec. 4.1; Sonar Cognitive Complexity v1.7,
Ignore shorthand). A regular expression literal reads as one token, so a `?`
or `(?` group inside it adds nothing to either column.
"""
from __future__ import annotations

import lizard
import pytest

from crapkit import lizardtypescript
from crapkit.analyze import analyze_source

SUFFIXES = (".ts", ".tsx", ".js", ".jsx")
ALL_SUFFIXES = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts")


def _row(suffix: str, code: str):
    rows = analyze_source(f"src/sample{suffix}", code, note=False)
    assert len(rows) == 1, (suffix, code, rows)
    return rows[0]


# --- shapes that were red on the fork point -----------------------------------

@pytest.mark.parametrize("suffix", ALL_SUFFIXES)
@pytest.mark.parametrize("code, expected_ccn", [
    ("function f(a, b) { return a ?? b; }\n", 2),
    ("function f(a, b) { return a??b; }\n", 2),
    ("function f(a, b) { a ??= b; return a; }\n", 2),
    ("function f(a, b) { a??=b; return a; }\n", 2),
], ids=["nullish", "nullish-tight", "nullish-assign", "nullish-assign-tight"])
def test_nullish_operators_count_once_in_ccn_and_zero_in_cognitive(suffix, code, expected_ccn):
    row = _row(suffix, code)
    assert (row.ccn_std, row.ccn_mod, row.ccn, row.cognitive, row.nesting) == (
        expected_ccn, expected_ccn, expected_ccn, 0, 0)


@pytest.mark.parametrize("suffix", ALL_SUFFIXES)
@pytest.mark.parametrize("code, expected_ccn", [
    ("function f(a) { return a?.x; }\n", 2),
    ("function f(g) { return g?.(); }\n", 2),
    ("function f(a, k) { return a?.[k]; }\n", 2),
    ("function f(a) { return a?.b?.c; }\n", 3),
    ("function f(a, k) { return a?.b?.(k)?.[0]?.d; }\n", 5),
], ids=["opt-prop", "opt-call", "opt-elem", "opt-chain2", "opt-chain4"])
def test_optional_chaining_counts_once_per_operator_and_zero_in_cognitive(
        suffix, code, expected_ccn):
    row = _row(suffix, code)
    assert (row.ccn_std, row.ccn_mod, row.ccn, row.cognitive, row.nesting) == (
        expected_ccn, expected_ccn, expected_ccn, 0, 0)


@pytest.mark.parametrize("suffix", ALL_SUFFIXES)
@pytest.mark.parametrize("code", [
    "function f(s) { return /(?=a)b/.test(s); }\n",
    r"function f(s) { return /(?<y>\d+)/.exec(s); }" + "\n",
    "function f(s) { return /(?:a)b/.test(s); }\n",
    "function f(s) { return /(?!a)b/.test(s); }\n",
    "function f(s) { return /(?<=a)b/.test(s); }\n",
    "function f(s) { return /(?<!a)b/.test(s); }\n",
    "function f(s) { return /a?b/.test(s); }\n",
    "function f(s) { return /a ?b/.test(s); }\n",
    r"function f(s) { return /a\/b?c/.test(s); }" + "\n",
    "function f(s) { return /a?b/u.test(s); }\n",
    r"function f(s) { return /https?:\/\//.test(s); }" + "\n",
    "function f(s) { return /[/*]?/.test(s); }\n",
], ids=["lookahead", "named", "noncap", "neg-lookahead", "lookbehind", "neg-lookbehind",
        "quantifier", "space-inside", "escaped-slash", "flag-u", "escaped-double-slash",
        "char-class-slash-star"])
def test_regex_literals_add_zero_to_ccn_and_cognitive(suffix, code):
    row = _row(suffix, code)
    assert (row.ccn_std, row.ccn_mod, row.ccn, row.cognitive, row.nesting) == (1, 1, 1, 0, 0)


# --- pins: green on both sides, catching double-count or dropped decisions ----

@pytest.mark.parametrize("suffix", ALL_SUFFIXES)
@pytest.mark.parametrize("code, expected_ccn", [
    ("function f(g) { return g()?.x; }\n", 2),
    ("function f(a) { return a[0]?.x; }\n", 2),
    ("function f(a, b) { return (a)?.b; }\n", 2),
    ("function f(a) { return a?.b ? 1 : 0; }\n", 3),
    ("function f(a) { return a ? a?.b : 0; }\n", 3),
    ("function f(a) { return a?.5:0; }\n", 2),
], ids=["after-call", "after-index", "after-paren", "chain-then-ternary", "ternary-then-chain",
        "ternary-decimal"])
def test_optional_chain_pins_and_ternary_boundaries(suffix, code, expected_ccn):
    row = _row(suffix, code)
    assert row.ccn_std == expected_ccn
    assert row.ccn == expected_ccn


def test_mask_regexes_handles_templates_comments_properties_and_unclosed_slashes():
    assert lizardtypescript.mask_regexes("const x = 1;\n") == "const x = 1;\n"
    # comment before regex preserves regex-preceding token
    assert lizardtypescript.mask_regexes("return /* c */ /a?b/g;\n") == 'return /* c */ "xxxx";\n'
    # regex inside template interpolation and nested braces
    tpl = "const s = `a ${ { k: /a?b/ }.k }`;\n"
    assert lizardtypescript.mask_regexes(tpl) == 'const s = `a ${ { k: "xxx" }.k }`;\n'
    # unterminated template exits cleanly
    unterm = "const s = `unterminated /a?b/;\n"
    assert lizardtypescript.mask_regexes(unterm) == unterm
    # property named like a keyword followed by division is not a regex
    prop_div = "const v = obj.return / 2 / 3;\n"
    assert lizardtypescript.mask_regexes(prop_div) == prop_div
    # stray slash without closing slash on the same line is left as division
    unclosed = "const v = a + /\nb;\n"
    assert lizardtypescript.mask_regexes(unclosed) == unclosed
    # block close before regex masks it; block close before JSX `/>` does not
    after_block = "if (x) {} /a?b/.test(s);\n"
    assert lizardtypescript.mask_regexes(after_block) == 'if (x) {} "xxx".test(s);\n'
    jsx_close = "<A a={x} /> + <B b={x} />;\n"
    assert lizardtypescript.mask_regexes(jsx_close) == jsx_close
    # regex at start of file
    assert lizardtypescript.mask_regexes("/a?b/.test(s);\n") == '"xxx".test(s);\n'
    # extra closing paren does not crash
    assert lizardtypescript.mask_regexes("a) / b / c;\n") == "a) / b / c;\n"


@pytest.mark.parametrize("suffix", SUFFIXES)
def test_optional_call_and_element_keep_function_open_to_closing_brace(suffix):
    code = (
        "function callAll(a, k) {\n"
        "  a?.();\n"
        "  a?.[k];\n"
        "  return 1;\n"
        "}\n"
        "function after(x) {\n"
        "  return x;\n"
        "}\n"
    )
    rows = analyze_source(f"src/opt{suffix}", code, note=False)
    assert [(r.long_name.split(" (")[0], r.start, r.end, r.ccn_std, r.cognitive) for r in rows] == [
        ("callAll", 1, 5, 3, 0),
        ("after", 6, 8, 1, 0),
    ]


@pytest.mark.parametrize("suffix", SUFFIXES)
def test_regex_with_backticks_quotes_and_if_header_keeps_following_functions(suffix):
    code = (
        "function a(s) {\n"
        "  const r1 = /`/;\n"
        "  const r2 = /\"/;\n"
        "  const r3 = /'/;\n"
        "  if (s) /(?=a)b/.test(s);\n"
        "  return r1.test(s) || r2.test(s) || r3.test(s);\n"
        "}\n"
        "function b(s) {\n"
        "  return /`/.test(s) && /\"/.test(s) && /'/.test(s);\n"
        "}\n"
    )
    rows = analyze_source(f"src/re{suffix}", code, note=False)
    assert [(r.long_name.split(" (")[0], r.start, r.end, r.ccn_std, r.cognitive) for r in rows] == [
        ("a", 1, 7, 4, 2),
        ("b", 8, 10, 3, 1),
    ]


@pytest.mark.parametrize("suffix", SUFFIXES)
def test_division_expressions_and_jsx_tags_are_not_masked_as_regexes(suffix):
    code = (
        "function calc(a, b, c, f) {\n"
        "  const x = a / b / c;\n"
        "  const y = f() / b / c;\n"
        "  const z = a[0] / b / c;\n"
        "  const w = a++ / b / c;\n"
        "  return a ? x + y : z + w;\n"
        "}\n"
    )
    row = _row(suffix, code)
    assert (row.ccn_std, row.cognitive) == (2, 1)


@pytest.mark.parametrize("suffix", (".tsx", ".jsx"))
def test_jsx_self_closing_and_closing_tags_stay_intact(suffix):
    code = (
        "function View(x, ok) {\n"
        "  return <div><A a={x} />{ok ? <span>yes</span> : <span>no</span>}<B b={x} /></div>;\n"
        "}\n"
    )
    row = _row(suffix, code)
    assert (row.ccn_std, row.cognitive) == (2, 1)


def test_mask_regexes_preserves_lines_columns_and_leaves_plain_code_unchanged():
    plain = "function f(a, b) { return a + b; }\n"
    assert lizardtypescript.mask_regexes(plain) is plain
    code = "function f(s) {\n  return /(?=a)b/u.test(s);\n}\n"
    masked = lizardtypescript.mask_regexes(code)
    assert len(masked) == len(code)
    assert [i for i, c in enumerate(masked) if c == "\n"] == [
        i for i, c in enumerate(code) if c == "\n"]


# --- metamorphic checks (class N check 3) -------------------------------------

@pytest.mark.parametrize("suffix", SUFFIXES)
@pytest.mark.parametrize("base, extended", [
    ("function f(a) { return a.b; }\n", "function f(a) { return a?.b; }\n"),
    ("function f(a) { return a?.b; }\n", "function f(a) { return a?.b?.c; }\n"),
    ("function f(g) { return g(); }\n", "function f(g) { return g?.(); }\n"),
    ("function f(a, k) { return a[k]; }\n", "function f(a, k) { return a?.[k]; }\n"),
])
def test_metamorphic_adding_one_optional_chain_adds_exactly_one_ccn(suffix, base, extended):
    before = _row(suffix, base)
    after = _row(suffix, extended)
    assert after.ccn_std == before.ccn_std + 1
    assert after.ccn_mod == before.ccn_mod + 1
    assert after.cognitive == before.cognitive


@pytest.mark.parametrize("suffix", SUFFIXES)
@pytest.mark.parametrize("pattern", [
    "/(?=a)b/",
    r"/(?<y>\d+)/",
    "/(?:a)b/",
    "/(?!a)b/",
    "/(?<=a)b/",
    "/(?<!a)b/",
    "/a?b/",
    "/a ?b/u",
])
def test_metamorphic_wrapping_regex_in_variable_changes_no_count(suffix, pattern):
    inline = _row(suffix, f"function f(s) {{ return {pattern}.test(s); }}\n")
    bound = _row(suffix, f"function f(s) {{\n  const re = {pattern};\n  return re.test(s);\n}}\n")
    assert (bound.ccn_std, bound.ccn_mod, bound.ccn, bound.cognitive, bound.nesting) == (
        inline.ccn_std, inline.ccn_mod, inline.ccn, inline.cognitive, inline.nesting)


# --- stock lizard 1.24.0 pin --------------------------------------------------

def _stock_ccn(suffix: str, code: str) -> int:
    analyzer = lizard.FileAnalyzer(lizard.get_extensions([]))
    fns = analyzer.analyze_source_code(f"stock{suffix}", code).function_list
    assert len(fns) == 1, (suffix, code, fns)
    return fns[0].cyclomatic_complexity


@pytest.mark.parametrize("suffix, code, stock_ccn", [
    (".ts", "function f(a, b) { return a ?? b; }\n", 3),
    (".ts", "function f(a, b) { a ??= b; return a; }\n", 3),
    (".ts", "function f(a) { return a?.x; }\n", 1),
    (".ts", "function f(g) { return g?.(); }\n", 1),
    (".ts", "function f(a) { return a?.b?.c; }\n", 1),
    (".ts", "function f(g) { return g()?.x; }\n", 2),
    (".ts", "function f(a) { return a[0]?.x; }\n", 2),
    (".ts", "function f(s) { return /(?=a)b/.test(s); }\n", 2),
    (".ts", r"function f(s) { return /(?<y>\d+)/.exec(s); }" + "\n", 2),
    (".ts", "function f(s) { return /(?:a)b/.test(s); }\n", 2),
    (".ts", "function f(s) { return /(?!a)b/.test(s); }\n", 2),
    (".ts", "function f(s) { return /(?<=a)b/.test(s); }\n", 2),
    (".ts", "function f(s) { return /(?<!a)b/.test(s); }\n", 2),
    (".ts", "function f(s) { return /a?b/.test(s); }\n", 1),
    (".tsx", "function f(a, b) { return a ?? b; }\n", 3),
    (".tsx", "function f(a) { return a?.x; }\n", 2),
    (".tsx", "function f(s) { return /a?b/.test(s); }\n", 2),
    (".js", "function f(a, b) { return a ?? b; }\n", 3),
    (".js", "function f(a) { return a?.x; }\n", 1),
    (".js", "function f(s) { return /(?=a)b/.test(s); }\n", 2),
    (".jsx", "function f(a, b) { return a ?? b; }\n", 3),
    (".jsx", "function f(a) { return a?.x; }\n", 2),
    (".jsx", "function f(s) { return /a?b/.test(s); }\n", 2),
])
def test_stock_lizard_124_decision_counts_are_pinned(suffix, code, stock_ccn):
    assert _stock_ccn(suffix, code) == stock_ccn
