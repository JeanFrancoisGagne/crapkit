"""crapkit's Kotlin reader: expression bodies, extension names and getter names.

Each shape is read through `analyze.analyze_source` on the drained chain, the
seam every command measures through. Hand counts follow NIST SP 500-235 sec.
4.1 (1 + binary decisions, a `when` arm each, its else excluded) and the
Kotlin language specification for names and spans. The last section pins
stock lizard 1.24.0 on the same shapes: when upstream fixes lizard #493 those
tests fail, and lizardkotlin retires.
"""
from __future__ import annotations

from pathlib import Path

import lizard
import lizard_languages
import pytest

from crapkit import lizardkotlin
from crapkit.analyze import analyze_source
from crapkit.lizardkotlin import CorrectedKotlinReader

PROBES = Path(__file__).resolve().parents[1] / "accuracy" / "analysis_oracles" / "probes"


def _probe(rel: str) -> str:
    return (PROBES / rel).read_text(encoding="utf-8")


def _rows(source: str, path: str = "app/A.kt") -> dict[str, tuple]:
    """Each row by bare name: (start, end, ccn_std, ccn)."""
    return {record.long_name.split(" ")[0]: (record.start, record.end, record.ccn_std, record.ccn)
            for record in analyze_source(path, source, note=False)}


# --- registration ----------------------------------------------------------------

@pytest.mark.parametrize("suffix", [".kt", ".kts", ".KT"])
def test_kotlin_suffixes_resolve_to_the_corrected_reader(suffix):
    assert lizard.get_reader_for(f"probe{suffix}") is CorrectedKotlinReader


def test_register_raises_when_lizard_resolves_something_else(monkeypatch):
    monkeypatch.setattr(lizard_languages, "KotlinReader", lizard_languages.KotlinReader)
    monkeypatch.setattr(lizardkotlin.lizard, "get_reader_for", lambda _: lizardkotlin._StockKotlinReader)

    with pytest.raises(RuntimeError, match="resolves '.kt' to KotlinReader"):
        lizardkotlin.register()


# --- expression bodies -------------------------------------------------------------

def test_a_one_line_and_a_multi_line_body_each_end_before_the_next_declaration():
    source = ("fun one(a: Int) = if (a > 0) 1 else 0\n"
              "fun many(xs: List<Int>) =\n"
              "    xs.filter { it > 0 }\n"
              "        .map { it * 2 }\n"
              "        .sum()\n"
              "\n"
              "fun after(a: Int): Int {\n"
              "    return a\n"
              "}\n")

    assert _rows(source) == {"one": (1, 1, 2, 2), "many": (2, 5, 1, 1), "after": (7, 9, 1, 1)}


def test_a_body_ends_at_the_brace_that_closes_its_class_and_at_the_end_of_the_file():
    source = ("class C {\n"
              "    fun inner(a: Int) = a ?: 0\n"
              "}\n"
              "fun last(a: Boolean) = a && true")

    assert _rows(source) == {"inner": (2, 2, 2, 2), "last": (4, 4, 2, 2)}


def test_a_lambda_a_try_expression_and_an_elvis_count_every_hand_decision():
    """Hand: catch 1, ?: 1, && 1, so ccn 4; the lambda reads `it` and opens no row."""
    source = ("fun parse(s: String?, xs: List<Int>) = try {\n"
              "    (s ?: \"0\").toInt() + xs.count { it > 0 && it < 9 }\n"
              "} catch (e: NumberFormatException) {\n"
              "    -1\n"
              "}\n"
              "\n"
              "fun next(): Int = 1\n")

    assert _rows(source) == {"parse": (1, 5, 4, 4), "next": (7, 7, 1, 1)}


def test_a_lambda_with_a_parameter_left_open_ends_with_its_body():
    """lizard opens `x ->` as an (anonymous) function and never closes it: both it and
    the body's function end on the body's last line, and the next fun gets its row."""
    source = ("fun inc(xs: List<Int>) = xs.map { x ->\n"
              "    if (x > 0) x else 0\n"
              "}\n"
              "\n"
              "fun next(a: Int) = if (a > 0) 1 else 0\n")

    assert _rows(source) == {"inc": (1, 3, 1, 1), "(anonymous)": (1, 3, 2, 2),
                             "next": (5, 5, 2, 2)}


def test_an_if_header_or_an_operator_at_a_line_end_carries_the_body_on():
    source = ("fun f(a: Int) =\n"
              "    if (a > 0)\n"
              "        1\n"
              "    else if (a < 0 &&\n"
              "        a > -9) -1\n"
              "    else 0\n"
              "val x = 1\n")

    assert _rows(source) == {"f": (1, 6, 4, 4)}


@pytest.mark.parametrize("expr", ["if (a > 0) 1 else if (a < 0) -1 else 0",
                                  "when { a > 0 -> 1\n a < 0 -> -1\n else -> 0 }",
                                  "(a.takeIf { it > 0 } ?: 0) + if (a > 9 || a < -9) 1 else 0"])
def test_rewriting_a_block_return_as_an_expression_body_keeps_its_ccn(expr):
    block = f"fun f(a: Int): Int {{\n    return {expr}\n}}\n"
    expression = f"fun f(a: Int): Int = {expr}\n"

    (blocked,) = analyze_source("app/A.kt", block)
    (bodied,) = analyze_source("app/A.kt", expression)

    assert (bodied.ccn_std, bodied.ccn_mod, bodied.cognitive) == (
        blocked.ccn_std, blocked.ccn_mod, blocked.cognitive)


def test_a_generic_extension_function_is_named_after_its_receiver_and_name():
    source = "fun <T> List<T>.second(): T = this[1]\nfun Int.twice() { }\n"

    assert _rows(source) == {"List.second": (1, 1, 1, 1), "Int.twice": (2, 2, 1, 1)}


def test_a_kts_scripts_top_level_statements_stay_outside_every_function():
    records = analyze_source("app/build.kts", _probe("kts/build.kts")
                             + "fun shout(s: String) = s.uppercase()\nprintln(shout(\"x\"))\n")

    assert [(record.long_name.split(" ")[0], record.start, record.end) for record in records] == [
        ("limit", 3, 8), ("label", 10, 16), ("shout", 19, 19)]


def _readings(source: str, path: str = "app/A.kt") -> dict[str, tuple]:
    """Each row by bare name: every column a body's end can move."""
    return {record.long_name.split(" ")[0]: (record.start, record.end, record.ccn_std, record.ccn,
                                             record.nloc, record.cognitive, record.nesting)
            for record in analyze_source(path, source, note=False)}


STATEMENTS = ["if (x > 0) {", "for (i in 0 until x) {", "while (x > 9) {"]


@pytest.mark.parametrize("statement", STATEMENTS)
def test_the_statement_after_a_local_expression_body_belongs_to_the_function_around_it(statement):
    """Hand: valid ccn 1; process ccn 2 (its own if, for or while) and nloc 7, as
    when valid is written with a block body."""
    expression = ("fun process(x: Int): Int {\n"
                  "    fun valid(v: Int) = v > 0\n"
                  f"    {statement}\n"
                  "        return 1\n"
                  "    }\n"
                  "    return 0\n"
                  "}\n")
    block = expression.replace("= v > 0", ": Boolean { return v > 0 }")

    rows = _readings(expression)

    assert (rows["valid"][2], rows["process"][2], rows["process"][4]) == (1, 2, 7)
    assert rows == _readings(block)


# lizard's tokenizer splits `)!!` and `]!!` into `!`, `!`, and `List<*>` into `<`, `*`, `>`.
LINE_ENDS = ["x?.toString()!!", "(x as Array<*>)[0]!!", "x is List<*>", "x as List<String>",
             "x as? Map<String, List<Int>>"]


@pytest.mark.parametrize("value", LINE_ENDS)
def test_a_body_ending_on_a_not_null_assertion_or_a_type_argument_ends_at_its_line_break(value):
    """Hand: pick ccn 1 on line 2; process ccn 2 (its if) and nloc 7, as with a block body."""
    expression = ("fun process(x: Any?): Int {\n"
                  f"    fun pick() = {value}\n"
                  "    if (pick() != null) {\n"
                  "        return 1\n"
                  "    }\n"
                  "    return 0\n"
                  "}\n")
    block = expression.replace(f"= {value}", f": Any? {{ return {value} }}")

    rows = _readings(expression)

    assert (rows["pick"][:4], rows["process"][2], rows["process"][4]) == ((2, 2, 1, 1), 2, 7)
    assert rows == _readings(block)


@pytest.mark.parametrize("body", ["s.uppercase()", "System.getenv(s)!!", "s as Comparable<*>"])
@pytest.mark.parametrize("statement", ["if (args.isEmpty()) {", "while (args.isEmpty()) {"])
def test_a_kts_top_level_statement_after_an_expression_body_stays_outside_it(statement, body):
    source = f"fun shout(s: String) = {body}\n{statement}\n    println(\"none\")\n}}\n"

    assert _rows(source, "app/build.kts") == {"shout": (1, 1, 1, 1)}


def test_a_comparison_after_a_cast_still_carries_the_body_on():
    """`x as Int >` compares: the `>` closes no type argument, so the body goes on."""
    source = ("fun big(x: Any, a: Int) = x as Int >\n"
              "    a && a > 0\n"
              "fun next(a: Int) = if (a > 0) 1 else 0\n")

    assert _rows(source) == {"big": (1, 2, 2, 2), "next": (3, 3, 2, 2)}


def test_a_body_runs_on_through_lines_that_start_with_a_safe_call():
    """The tokenizer splits `?.` into `?` and `.`. Hand: the elvis is city's one
    decision, ccn 2, and the body ends on its fourth line."""
    source = ("fun city(u: User?) = u\n"
              "    ?.address\n"
              "    ?.city\n"
              "    ?: \"none\"\n"
              "\n"
              "fun next(): Int = 1\n")

    assert _rows(source) == {"city": (1, 4, 2, 2), "next": (6, 6, 1, 1)}


# --- accessors --------------------------------------------------------------------

def test_a_get_or_set_called_through_a_receiver_opens_no_accessor():
    source = ("fun f(m: Map<Int, Int>, s: MutableSet<Int>): Int {\n"
              "    val v = m.get(1) ?: 0\n"
              "    s?.set(v)\n"
              "    if (v > 0) {\n"
              "        return 1\n"
              "    }\n"
              "    return 0\n"
              "}\n")

    assert _rows(source) == {"f": (1, 8, 3, 3)}


def test_a_get_called_in_a_when_arm_opens_no_accessor():
    """Hand: the arm `1` and the elvis, so f's ccn 3."""
    source = ("fun f(m: Map<Int, Int>, x: Int): Int {\n"
              "    when (x) {\n"
              "        1 -> return m.get(1) ?: 0\n"
              "        else -> return 0\n"
              "    }\n"
              "}\n")

    assert _rows(source) == {"f": (1, 6, 3, 3)}


def test_a_getter_takes_its_propertys_name_when_the_type_holds_a_comma_or_a_receiver():
    """A comma inside `Map<String, Int>` and the receiver of `Int.isPositive` are
    not the property's name. Hand: each getter holds one decision, ccn 2."""
    source = ("class Stats(private val xs: List<Int>) {\n"
              "    val counts: Map<String, Int>\n"
              "        get() = if (xs.isEmpty()) emptyMap() else mapOf(\"n\" to xs.size)\n"
              "    val pair: Pair<Int, Int> get() = if (xs.isEmpty()) 0 to 0 else xs[0] to xs[1]\n"
              "    val Int.isPositive: Boolean get() = this > 0 && this < 100\n"
              "    val <T> List<T>.second: T get() = if (size > 1) this[1] else this[0]\n"
              "}\n")

    assert _rows(source) == {"counts": (3, 3, 2, 2), "pair": (4, 4, 2, 2),
                             "Int.isPositive": (5, 5, 2, 2), "List.second": (6, 6, 2, 2)}


def test_subjectless_when_expression_body_ends_at_its_own_closing_brace():
    """A subjectless `when { ... }` has no `(...)` header, so its closing `}`
    completes the expression body rather than swallowing the next declaration."""
    source = ("fun Int.sign() = when {\n"
              "    this > 0 -> 1\n"
              "    this < 0 -> -1\n"
              "    else -> 0\n"
              "}\n"
              "\n"
              "fun next(): Int = 1\n")

    assert _rows(source) == {"Int.sign": (1, 5, 3, 3), "next": (7, 7, 1, 1)}


def test_subjectless_when_with_nested_braces_and_getter_and_subject_bearing_when():
    """Nested braces in a subjectless `when`, a getter with a subjectless `when`,
    and a subject-bearing `when (x)` whose `{` sits on the next line all end cleanly."""
    source = ("fun grade(score: Int, bonus: Boolean) = when {\n"
              "    score >= 90 -> {\n"
              "        if (bonus) \"A+\" else \"A\"\n"
              "    }\n"
              "    score >= 80 -> \"B\"\n"
              "    else -> \"C\"\n"
              "}\n"
              "\n"
              "fun passed(score: Int) = score >= 60\n"
              "\n"
              "fun label(x: Int) = when (x)\n"
              "{\n"
              "    1 -> \"one\"\n"
              "    else -> \"other\"\n"
              "}\n"
              "\n"
              "val Int.tag: String\n"
              "    get() = when {\n"
              "        this > 0 -> \"pos\"\n"
              "        else -> \"nonpos\"\n"
              "    }\n"
              "\n"
              "fun tail(): Int = 0\n")

    assert _rows(source) == {
        "grade": (1, 7, 4, 4),
        "passed": (9, 9, 1, 1),
        "label": (11, 15, 2, 2),
        "Int.tag": (18, 21, 2, 2),
        "tail": (23, 23, 1, 1),
    }


@pytest.mark.parametrize(("path", "source"), [
    ("app/pick.rb", "def pick(switch)\n  switch\nend\n"),
    ("app/pick.lua", "function pick(switch)\n  return switch\nend\n"),
    ("app/Pick.kt", "fun pick(switch: Int): Int {\n  return switch\n}\n"),
])
def test_a_parameter_named_switch_does_not_inflate_ccn_mod(path, source):
    """Ruby, Lua and Kotlin have no `switch` statement: an identifier spelled
    `switch` must leave ccn_mod equal to ccn_std (1, not 3)."""
    (record,) = analyze_source(path, source, note=False)

    assert (record.ccn_std, record.ccn_mod, record.ccn) == (1, 1, 1)


@pytest.mark.parametrize("name", ["switch", "goto", "foreach", "except"])
def test_non_kotlin_keywords_as_identifiers_have_zero_cognitive_and_nesting(name):
    source = f"fun pick({name}: Int): Int {{\n  return {name}\n}}\n"
    (record,) = analyze_source("app/Pick.kt", source, note=False)

    assert (record.cognitive, record.nesting) == (0, 0)


def test_if_after_switch_identifier_reads_cognitive_and_nesting_one():
    source = ("fun pick(switch: Int): Int {\n"
              "  if (switch > 0) {\n"
              "    return switch\n"
              "  }\n"
              "  return 0\n"
              "}\n")
    (record,) = analyze_source("app/Pick.kt", source, note=False)

    assert (record.cognitive, record.nesting) == (1, 1)


# --- stock lizard 1.24.0 on the corrected shapes ---------------------------------------

RETIRE = "stock lizard reads this shape now: if lizard #493 is fixed, retire lizardkotlin"


@pytest.fixture
def stock(monkeypatch):
    """Stock lizard's rows: lizard's own KotlinReader, no crapkit extension."""
    monkeypatch.setattr(lizard_languages, "KotlinReader", lizardkotlin._StockKotlinReader)

    def rows(rel: str) -> list[tuple]:
        info = lizard.analyze_file.analyze_source_code(f"app/{Path(rel).name}", _probe(rel))
        return [(fn.name, fn.start_line, fn.end_line) for fn in info.function_list]
    return rows


def test_stock_lizard_still_lists_no_expression_bodied_function(stock):
    assert stock("kt/GapExpressionFun.kt") == [], RETIRE


def test_stock_lizard_still_names_both_getters_get_and_runs_the_first_on(stock):
    assert stock("kt/GapGetters.kt") == [("get", 9, 14), ("get", 6, 15)], RETIRE
