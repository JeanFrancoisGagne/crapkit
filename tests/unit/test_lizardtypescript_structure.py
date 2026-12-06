"""TypeScript and JavaScript function structure corrections.

Functions with return types, function-typed parameters, backtick regexes and
optional calls end on their own closing braces; later-line arrow bodies keep
their decisions and span to their body; generic function declarations list a
row; function and constructor types list no row; and a conditional type's `?`
adds nothing to cyclomatic or cognitive complexity.
"""
from __future__ import annotations

import lizard
import pytest

from crapkit import coverage_format
from crapkit.analyze import analyze_source
from crapkit.config import Lane
from crapkit.score import join_evidence, score_rows
from crapkit.snapshot import InventoryRow

JS_TS_SUFFIXES = (".ts", ".tsx", ".js", ".jsx")
TS_SUFFIXES = (".ts", ".tsx")


def _rows(suffix: str, code: str):
    return analyze_source(f"src/sample{suffix}", code, note=False)


def _summary(rows):
    return [(r.long_name.split(" (")[0], r.start, r.end, r.params, r.ccn_std, r.cognitive)
            for r in rows]


# --- later-line arrow bodies --------------------------------------------------

@pytest.mark.parametrize("suffix", JS_TS_SUFFIXES)
def test_later_line_arrow_variable_keeps_body_decisions_and_span(suffix):
    code = (
        "function outer() {\n"
        "  const f = (x) =>\n"
        "    x > 0 ? 1 : 2;\n"
        "  return f(1);\n"
        "}\n"
    )
    assert _summary(_rows(suffix, code)) == [
        ("f", 2, 3, 1, 2, 1),
        ("outer", 1, 5, 0, 1, 0),
    ]


@pytest.mark.parametrize("suffix", JS_TS_SUFFIXES)
def test_later_line_arrow_call_argument_keeps_body_decisions_and_span(suffix):
    code = (
        "export function outer(xs) {\n"
        "  return xs.map((x) =>\n"
        "    x ? 1 : 2);\n"
        "}\n"
    )
    assert _summary(_rows(suffix, code)) == [
        ("(anonymous)", 2, 3, 0, 2, 1),
        ("outer", 1, 4, 1, 1, 0),
    ]


# --- conditional types --------------------------------------------------------

@pytest.mark.parametrize("suffix", TS_SUFFIXES)
def test_conditional_type_in_method_return_adds_no_decision(suffix):
    code = (
        "class C {\n"
        "  m(x: string): string extends string ? 1 : 2 {\n"
        "    return 1;\n"
        "  }\n"
        "}\n"
    )
    assert _summary(_rows(suffix, code)) == [
        ("m", 2, 4, 1, 1, 0),
    ]


@pytest.mark.parametrize("suffix", TS_SUFFIXES)
def test_conditional_type_in_arrow_return_adds_no_decision(suffix):
    code = (
        "const f = (x: string): string extends string ? 1 : 2 => {\n"
        "  return 1;\n"
        "};\n"
    )
    assert _summary(_rows(suffix, code)) == [
        ("f", 1, 3, 1, 1, 0),
    ]


@pytest.mark.parametrize("suffix", TS_SUFFIXES)
def test_conditional_type_in_as_expression_adds_no_decision(suffix):
    code = (
        "export function narrow(v: unknown) {\n"
        "  const c = v as string extends keyof T ? X : Y;\n"
        "  return c;\n"
        "}\n"
    )
    assert _summary(_rows(suffix, code)) == [
        ("narrow", 1, 4, 1, 1, 0),
    ]


@pytest.mark.parametrize("suffix", TS_SUFFIXES)
def test_top_level_conditional_type_pin_lists_no_row_and_keeps_neighbor(suffix):
    code = (
        "type A<T> = T extends string ? X : Y;\n"
        "export function keep(x: number) {\n"
        "  return x ? 1 : 0;\n"
        "}\n"
    )
    assert _summary(_rows(suffix, code)) == [
        ("keep", 2, 4, 1, 2, 1),
    ]


# --- function and constructor types -------------------------------------------

@pytest.mark.parametrize("suffix", TS_SUFFIXES)
@pytest.mark.parametrize("type_decl, after_start", [
    (
        "type R<T> = T extends (\n"
        "  a: number\n"
        ") => infer U\n"
        "  ? U\n"
        "  : never;\n",
        6,
    ),
    (
        "type B<T> = T extends string\n"
        "  ? (a: T) => void\n"
        "  : never;\n",
        4,
    ),
    (
        "export type Parse = <T>(\n"
        "  a: T,\n"
        ") => T;\n",
        4,
    ),
    (
        "export type Make = new (\n"
        "  a: number,\n"
        ") => T;\n",
        4,
    ),
], ids=["cond-check-fn", "cond-branch-fn", "fn-type-alias", "ctor-type-alias"])
def test_multiline_function_and_constructor_type_aliases_list_no_row(
        suffix, type_decl, after_start):
    code = (
        type_decl
        + "export function after(x: number): number {\n"
        + "  return x > 0 ? 1 : 0;\n"
        + "}\n"
    )
    assert _summary(_rows(suffix, code)) == [
        ("after", after_start, after_start + 2, 1, 2, 1),
    ]


@pytest.mark.parametrize("suffix", TS_SUFFIXES)
def test_function_with_conditional_function_return_type_ends_on_brace(suffix):
    code = (
        "function k(x: Foo): Foo extends (a: number) => infer U ? U : never {\n"
        "  return x;\n"
        "}\n"
        "function after(y: number): number {\n"
        "  return y ? 1 : 0;\n"
        "}\n"
    )
    assert _summary(_rows(suffix, code)) == [
        ("k", 1, 3, 1, 1, 0),
        ("after", 4, 6, 1, 2, 1),
    ]


@pytest.mark.parametrize("suffix", TS_SUFFIXES)
def test_method_with_multiline_conditional_function_return_type_ends_on_brace(suffix):
    code = (
        "class Impl {\n"
        "  implement(f: F): R extends X\n"
        "    ? (...a: A) => R\n"
        "    : O {\n"
        "    return f as any;\n"
        "  }\n"
        "  after(x: number): number {\n"
        "    return x ? 1 : 0;\n"
        "  }\n"
        "}\n"
    )
    assert _summary(_rows(suffix, code)) == [
        ("implement", 2, 6, 1, 1, 0),
        ("after", 7, 9, 1, 2, 1),
    ]


@pytest.mark.parametrize("suffix", TS_SUFFIXES)
def test_function_type_annotating_arrow_variable_gives_one_row(suffix):
    code = (
        "export const parse: (e: E) => P = (e) => {\n"
        "  if (e) {\n"
        "    return 1;\n"
        "  }\n"
        "  return 0;\n"
        "};\n"
        "export function after(x: number): number {\n"
        "  return x;\n"
        "}\n"
    )
    assert _summary(_rows(suffix, code)) == [
        ("parse", 1, 6, 1, 2, 1),
        ("after", 7, 9, 1, 1, 0),
    ]


@pytest.mark.parametrize("suffix", TS_SUFFIXES)
def test_function_type_in_arrow_parameter_keeps_encloser_and_arrow_spans(suffix):
    code = (
        "export const wrap = () => {\n"
        "  const e = (d: (q: number) => number) => {\n"
        "    if (d) {\n"
        "      return 1;\n"
        "    }\n"
        "    return 0;\n"
        "  };\n"
        "  return e;\n"
        "};\n"
        "export function after(x: number): number {\n"
        "  return x;\n"
        "}\n"
    )
    assert _summary(_rows(suffix, code)) == [
        ("e", 2, 7, 1, 2, 1),
        ("wrap", 1, 9, 0, 1, 0),
        ("after", 10, 12, 1, 1, 0),
    ]


@pytest.mark.parametrize("suffix", TS_SUFFIXES)
def test_one_line_function_types_pin_lists_no_row(suffix):
    code = (
        "type R<T> = T extends (a: number) => infer U ? U : never;\n"
        "type Parse = <T>(a: T) => T;\n"
        "type Make = new () => T;\n"
    )
    assert _rows(suffix, code) == []


@pytest.mark.parametrize("suffix", TS_SUFFIXES)
def test_type_annotation_stops_at_comparison_and_truncated_extends_at_eof(suffix):
    assert _rows(suffix, "type Incomplete = A extends B\n") == []
    code = (
        "function cmp(x: unknown) {\n"
        "  return x as number > 1;\n"
        "}\n"
    )
    assert _summary(_rows(suffix, code)) == [("cmp", 1, 3, 1, 1, 0)]


# --- spans and generic declarations -------------------------------------------

@pytest.mark.parametrize("suffix", TS_SUFFIXES)
def test_return_type_function_ends_on_closing_brace(suffix):
    code = (
        "function a(x: number): number {\n"
        "  return x + 1;\n"
        "}\n"
        "function b(y: number): number {\n"
        "  return y + 2;\n"
        "}\n"
    )
    rows = _rows(suffix, code)
    assert _summary(rows) == [
        ("a", 1, 3, 1, 1, 0),
        ("b", 4, 6, 1, 1, 0),
    ]
    assert [r.nloc for r in rows] == [3, 3]


@pytest.mark.parametrize("suffix", TS_SUFFIXES)
def test_function_typed_parameter_ends_on_closing_brace_with_both_params(suffix):
    code = (
        "export function apply(cb: (x: number) => number, v: number): number {\n"
        "  return cb(v);\n"
        "}\n"
        "\n"
        "export function afterApply(): number {\n"
        "  return 2;\n"
        "}\n"
    )
    assert _summary(_rows(suffix, code)) == [
        ("apply", 1, 3, 2, 1, 0),
        ("afterApply", 5, 7, 0, 1, 0),
    ]


@pytest.mark.parametrize("suffix", TS_SUFFIXES)
def test_backtick_regex_function_ends_on_closing_brace_and_keeps_follower(suffix):
    code = (
        "export function hasTick(s: string): boolean {\n"
        "  return /`/.test(s);\n"
        "}\n"
        "\n"
        "export function afterRegex(): number {\n"
        "  return 3;\n"
        "}\n"
    )
    assert _summary(_rows(suffix, code)) == [
        ("hasTick", 1, 3, 1, 1, 0),
        ("afterRegex", 5, 7, 0, 1, 0),
    ]


@pytest.mark.parametrize("suffix", JS_TS_SUFFIXES)
def test_optional_call_ends_on_brace_and_keeps_nested_and_following_functions(suffix):
    code = (
        "export function callIfSet(a) {\n"
        "  a?.();\n"
        "  function inner() { return 1; }\n"
        "  return inner();\n"
        "}\n"
        "export function afterCall() {\n"
        "  return 2;\n"
        "}\n"
    )
    assert _summary(_rows(suffix, code)) == [
        ("inner", 3, 3, 0, 1, 0),
        ("callIfSet", 1, 5, 1, 2, 0),
        ("afterCall", 6, 8, 0, 1, 0),
    ]


def test_generic_function_declaration_gets_row_in_ts_and_tsx():
    ts_code = "function f<T>(x: T) { return x; }\n"
    tsx_code = "function f<T,>(x: T) { return x; }\n"
    assert _summary(_rows(".ts", ts_code)) == [("f", 1, 1, 1, 1, 0)]
    assert _summary(_rows(".tsx", tsx_code)) == [("f", 1, 1, 1, 1, 0)]


def test_lcov_join_gives_first_adjacent_typed_function_no_covered_line(tmp_path):
    """Hitting only the second adjacent typed function leaves the first at 0%."""
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    code = (
        "export function first(x: number): number {\n"
        "  return x + 1;\n"
        "}\n"
        "export function second(y: number): number {\n"
        "  return y + 2;\n"
        "}\n"
    )
    (src_dir / "pair.ts").write_text(code, encoding="utf-8")
    analyzed = analyze_source("src/pair.ts", code, note=False)
    inventory = [
        InventoryRow("src", r.path, r.long_name, r.start, r.end,
                     r.ccn_std, r.ccn_mod, r.ccn, r.nloc, r.params, r.nesting, r.cognitive)
        for r in analyzed
    ]
    lcov_text = (
        "SF:src/pair.ts\n"
        "DA:1,0\n"
        "DA:2,0\n"
        "DA:4,1\n"
        "DA:5,1\n"
        "end_of_record\n"
    )
    artifact = tmp_path / "lcov.info"
    artifact.write_text(lcov_text, encoding="utf-8")
    lane = Lane(name="ts", command="vitest", artifact="lcov.info", parser="lcov", scopes=("src",))
    _, evidence, _ = coverage_format.lane_format(lane).read(lane, tmp_path, artifact)
    joined = {"src/pair.ts": join_evidence(inventory, evidence["src/pair.ts"])}
    scored = score_rows(inventory, joined, lane_scopes={"src"}, target=6)
    by_name = {s.long_name.split(" (")[0]: s for s in scored}
    assert by_name["first"].cov == 0.0
    assert by_name["second"].cov == 1.0


def test_type_edge_cases_class_fields_as_exprs_type_keyword_and_labels():
    """Cover class field function types, as/satisfies boundaries, type keyword uses,
    extends non-conditional forms, generic param types, and JS/TS labels."""
    ts_code = (
        "import type Foo from './foo';\n"
        "export type { Foo };\n"
        "type Single = string\n"
        "type AliasEmpty;\n"
        "type Generic<T> = T extends { a: number } ? { b: number } : -1;\n"
        "type LocalEnd = () => void\n"
        "class Base { m(x: number) { return x ? 1 : 2; } }\n"
        "class Child extends Base {\n"
        "  cb: (x: number) => number = (x) => x + 1;\n"
        "  plain: number\n"
        "  run(m: Map<string, (a: number) => void>, { a: x }: { a: number }, opt = 1): { v: number } {\n"
        "    const type = 1;\n"
        "    const c = (x as number) + 1;\n"
        "    const d = x as const;\n"
        "    const e = x as number - 1;\n"
        "    const f = x as boolean ? 1 : 2;\n"
        "    const g = x > 0 ? x as number : 0;\n"
        "    const h = make<(a: number) => string>(1);\n"
        "    switch (x) {\n"
        "      case 1: return { v: type + c + e + f + g };\n"
        "      default: return { v: d ? 1 : 0 };\n"
        "    }\n"
        "  }\n"
        "}\n"
        "function genericConstraint<T extends string>(x: T) {\n"
        "  return x ? 1 : 2;\n"
        "}\n"
        "function innerAlias() {\n"
        "  type Inner = (x: number) => number\n"
        "  return 1;\n"
        "}\n"
        "function objPropExtends(o: { extends: boolean }) {\n"
        "  return o.extends ? 1 : 2;\n"
        "}\n"
    )
    rows = _rows(".ts", ts_code)
    by_name = {r.long_name.split(" (")[0]: (r.start, r.end, r.ccn_std, r.cognitive) for r in rows}
    assert by_name["m"] == (7, 7, 2, 1)
    assert by_name["cb"] == (9, 9, 1, 0)
    assert by_name["run"] == (11, 23, 5, 5)
    assert by_name["genericConstraint"] == (25, 27, 2, 1)
    assert by_name["innerAlias"] == (28, 31, 1, 0)
    assert by_name["objPropExtends"] == (32, 34, 2, 1)

    js_code = (
        "function labeled(xs) {\n"
        "  outer: for (const x of xs) {\n"
        "    if (x) break outer;\n"
        "  }\n"
        "  return 0;\n"
        "}\n"
    )
    assert _summary(_rows(".js", js_code)) == [("labeled", 1, 6, 1, 3, 4)]

    # Arrow with conditional return type + multi-line expression body
    arrow_cond = (
        "const fn = (x: Foo): Foo extends (a: number) => infer U ? U : never =>\n"
        "  x > 0\n"
        "    ? 1\n"
        "    : 2;\n"
    )
    assert _summary(_rows(".ts", arrow_cond)) == [("fn", 1, 4, 1, 2, 1)]

    # Switch case block statement and object literal property named `default`
    case_and_default = (
        "function dispatch(kind: string, x: number) {\n"
        "  switch (kind) {\n"
        "    case 'a': {\n"
        "      const cfg = { default: () => ({ v: x }) };\n"
        "      merge(x ? helper(x) : 0);\n"
        "      return cfg.default();\n"
        "    }\n"
        "    default:\n"
        "      return null;\n"
        "  }\n"
        "}\n"
    )
    assert _summary(_rows(".ts", case_and_default)) == [
        ("default", 4, 4, 0, 1, 0),
        ("dispatch", 1, 11, 2, 3, 3),
    ]


# --- metamorphic checks (class N check 3) -------------------------------------

@pytest.mark.parametrize("suffix", JS_TS_SUFFIXES)
def test_metamorphic_moving_arrow_body_to_arrow_line_keeps_counts(suffix):
    below = (
        "function outer() {\n"
        "  const f = (x) =>\n"
        "    x > 0 ? 1 : 2;\n"
        "  return f(1);\n"
        "}\n"
    )
    same = (
        "function outer() {\n"
        "  const f = (x) => x > 0 ? 1 : 2;\n"
        "  return f(1);\n"
        "}\n"
    )
    r_below = [(r.long_name, r.params, r.ccn_std, r.ccn_mod, r.cognitive, r.nesting)
               for r in _rows(suffix, below)]
    r_same = [(r.long_name, r.params, r.ccn_std, r.ccn_mod, r.cognitive, r.nesting)
              for r in _rows(suffix, same)]
    assert r_below == r_same


@pytest.mark.parametrize("suffix", TS_SUFFIXES)
def test_metamorphic_appending_function_moves_no_earlier_row(suffix):
    base = (
        "export function a(x: number): number {\n"
        "  return x + 1;\n"
        "}\n"
    )
    appended = (
        base
        + "\nexport function b(y: number): number {\n"
        + "  return y + 2;\n"
        + "}\n"
    )
    r_base = _summary(_rows(suffix, base))
    r_appended = _summary(_rows(suffix, appended))
    assert r_appended[:len(r_base)] == r_base


def test_newline_terminated_expression_arrow_keeps_nloc_within_span():
    code = (
        "export const inst = (x: number) => a < b, c >\n"
        "d;\n"
        "export const later = (x: number) =>\n"
        "  x > 0 ? 1 : 2\n"
        "const next = 1;\n"
    )
    rows = _rows(".ts", code)
    assert [(r.long_name.split(" (")[0], r.start, r.end, r.nloc, r.ccn) for r in rows] == [
        ("inst", 1, 1, 1, 1),
        ("later", 3, 4, 2, 2),
    ]


# --- stock lizard 1.24.0 pin --------------------------------------------------

def _stock(suffix: str, code: str):
    analyzer = lizard.FileAnalyzer(lizard.get_extensions([]))
    fns = analyzer.analyze_source_code(f"stock{suffix}", code).function_list
    return [(f.long_name.split(" (")[0], f.start_line, f.end_line,
             len(f.parameters), f.cyclomatic_complexity) for f in fns]


def test_stock_lizard_1_24_0_structure_answers_are_pinned():
    """Pin stock lizard 1.24.0 on each corrected shape so an upstream fix shows up."""
    # Later-line arrow: body's `?` leaks to outer (ccn 2).
    assert _stock(".ts", "function outer() {\n  const f = (x) =>\n    x > 0 ? 1 : 2;\n  return f(1);\n}\n") == [
        ("f", 2, 3, 1, 1), ("outer", 1, 5, 0, 2)]
    # Conditional type `?` counts in ccn.
    assert _stock(".ts", "export function narrow(v: unknown) {\n  const c = v as string extends keyof T ? X : Y;\n  return c;\n}\n") == [
        ("narrow", 1, 4, 1, 2)]
    # Multi-line conditional type holding function type emits an anonymous row.
    assert _stock(".ts", "type R<T> = T extends (\n  a: number\n) => infer U\n  ? U\n  : never;\n") == [
        ("(anonymous)", 3, 4, 0, 2)]
    # Multi-line function and constructor type aliases emit an anonymous row.
    assert _stock(".ts", "export type Parse = <T>(\n  a: T,\n) => T;\n") == [("(anonymous)", 3, 3, 0, 1)]
    assert _stock(".ts", "export type Make = new (\n  a: number,\n) => T;\n") == [("(anonymous)", 3, 3, 0, 1)]
    # Function-type variable annotation loses the name `parse` in stock lizard.
    assert _stock(".ts", "export const parse: (e: E) => P = (e) => {\n  if (e) {\n    return 1;\n  }\n  return 0;\n};\n") == [
        ("(anonymous)", 1, 6, 1, 2)]
    # Function type in arrow param ends wrap on line 2 and splits e.
    assert _stock(".ts", "export const wrap = () => {\n  const e = (d: (q: number) => number) => {\n    if (d) {\n      return 1;\n    }\n    return 0;\n  };\n  return e;\n};\n") == [
        ("e", 2, 2, 1, 1), ("wrap", 1, 2, 0, 1), ("(anonymous)", 2, 7, 0, 2)]
    # Return-type function ends on next function's start line.
    assert _stock(".ts", "function a(x: number): number {\n  return x + 1;\n}\nfunction b(y: number): number {\n  return y + 2;\n}\n") == [
        ("a", 1, 4, 1, 1), ("b", 4, 6, 1, 1)]
    # Function-typed parameter ends function early with 1 param.
    assert _stock(".ts", "export function apply(cb: (x: number) => number, v: number): number {\n  return cb(v);\n}\n") == [
        ("apply", 1, 1, 1, 1)]
    # Generic function declaration gets no row.
    assert _stock(".ts", "function f<T>(x: T) { return x; }\n") == []
    assert _stock(".tsx", "function f<T,>(x: T) { return x; }\n") == []
