"""Scala as a cc-only language: `.scala` reads under lizard's ScalaReader, and
crapkit's modified count reads a `match`, a partial function and a `catch`'s
cases the way it reads a switch and Java's catch clauses.

Each shape goes through `analyze.analyze_source`, the seam every record passes.
"""
import pytest

from crapkit import analyze, mutate
from crapkit.analyze import analyze_source
from crapkit.config import SUPPORTED_LANGUAGES, Config, Scope, load_config_text
from crapkit.languages import LANGUAGE_EXTENSIONS
from crapkit.lizardcognitive import EndMarkerWord, mark_end_markers
from crapkit.scaffold import sniff_scopes
from crapkit.universe import scan_files

MATCH = """object M {
  def pick(n: Int): String = {
    n match {
      case 1 => "one"
      case 2 => "two"
      case _ => "many"
    }
  }
}
"""

PARTIAL = """object P {
  def lengths(xs: List[Any]): List[Int] = {
    xs.collect {
      case i: Int => i
      case s: String => s.length
    }
  }
}
"""

CATCH = """object C {
  def parse(s: String): Int = {
    try {
      s.toInt
    } catch {
      case e: NumberFormatException => 1
      case e: IllegalStateException => 2
      case e: RuntimeException => 3
    }
  }
}
"""

JAVA_CATCH = """class C {
  int parse(String s) {
    try {
      return Integer.parseInt(s);
    } catch (NumberFormatException e) {
      return 1;
    } catch (IllegalStateException e) {
      return 2;
    } catch (RuntimeException e) {
      return 3;
    }
  }
}
"""

FOUR_IFS = """object F {
  def deep(a: Boolean, b: Boolean, c: Boolean, d: Boolean): Int = {
    if (a) {
      if (b) {
        if (c) {
          if (d) {
            return 1
          }
        }
      }
    }
    0
  }
}
"""


def _one(path: str, code: str):
    records = analyze_source(path, code)
    assert len(records) == 1, records
    return records[0]


def _columns(record) -> tuple:
    return record.ccn_std, record.ccn_mod, record.ccn, record.cognitive, record.nesting


def test_a_three_case_match_counts_once_as_a_switch_does():
    assert _columns(_one("m.scala", MATCH)) == (4, 2, 2, 1, 1)


def test_a_partial_function_block_counts_once():
    record = _one("p.scala", PARTIAL)

    assert (record.ccn, record.cognitive, record.nesting) == (2, 1, 1)


def test_each_catch_case_is_a_decision_and_the_catch_word_is_none():
    scala, java = _one("c.scala", CATCH), _one("C.java", JAVA_CATCH)

    assert (scala.ccn_mod, scala.ccn) == (4, 4)
    assert scala.ccn == java.ccn == 4


def _arms(count: int) -> str:
    return "\n".join(f"      case {n} => {n}" for n in range(count))


def _match_with(arms: int) -> str:
    return f"object M {{\n  def f(n: Int): Int = {{\n    n match {{\n{_arms(arms)}\n    }}\n  }}\n}}\n"


def _catch_with(cases: int) -> str:
    handlers = "\n".join(f"      case e: E{n} => {n}" for n in range(cases))
    return ("object C {\n  def f(): Int = {\n    try {\n      g()\n    } catch {\n"
            f"{handlers}\n    }}\n  }}\n}}\n")


@pytest.mark.parametrize("arms", [1, 2, 5])
def test_one_more_match_arm_raises_ccn_std_and_leaves_ccn_mod(arms):
    fewer, more = _one("m.scala", _match_with(arms)), _one("m.scala", _match_with(arms + 1))

    assert (more.ccn_std - fewer.ccn_std, more.ccn_mod - fewer.ccn_mod) == (1, 0)
    assert more.ccn_mod == 2


@pytest.mark.parametrize("cases", [1, 2, 5])
def test_one_more_catch_case_raises_both_columns(cases):
    fewer, more = _one("c.scala", _catch_with(cases)), _one("c.scala", _catch_with(cases + 1))

    assert (more.ccn_std - fewer.ccn_std, more.ccn_mod - fewer.ccn_mod) == (1, 1)
    assert more.ccn_mod == cases + 2


def test_a_match_nested_in_a_case_arm_counts_once_more():
    flat = MATCH.replace('case 1 => "one"', 'case 1 => "one!"')
    nested = MATCH.replace('case 1 => "one"', 'case 1 => n match {\n        case 0 => "zero"\n'
                                              '        case _ => "one"\n      }')

    assert _one("m.scala", nested).ccn == _one("m.scala", flat).ccn + 1


def test_a_case_class_outside_any_function_moves_no_function():
    declared = "case class Point(x: Int, y: Int)\n\n" + MATCH + "\ncase object Origin\n"

    assert _columns(_one("m.scala", declared)) == _columns(_one("m.scala", MATCH))


def test_braceless_match_and_catch_cases_read_as_their_braced_twins():
    braceless = ("object B {\n  def f(n: Int): Int = {\n    n match\n      case 1 => 1\n"
                 "      case 2 => 2\n      case _ => 3\n  }\n\n  def g(s: String): Int = {\n"
                 "    try s.toInt\n    catch case e: NumberFormatException => 1\n  }\n}\n")
    f, g = analyze_source("b.scala", braceless)

    assert (f.ccn_mod, f.cognitive, g.ccn_mod) == (2, 1, 2)


def _body(lines: str) -> str:
    return f"object A {{\n  def f(n: Int, s: String): Int = {{\n{lines}  }}\n}}\n"


# Each shape nests one block in the first arm of another; hand ccn 4 both ways:
# two catch cases (+2) and a two-arm match (+1), or a three-arm match (+1) and
# a two-case catch (+2).
NESTED_BLOCKS = {
    "match-in-catch": (
        "    try s.toInt\n    catch\n      case e: NumberFormatException => s match\n"
        "        case \"\" => 0\n        case _ => 1\n      case e: RuntimeException => 2\n",
        "    try {\n      s.toInt\n    } catch {\n      case e: NumberFormatException => s match {\n"
        "        case \"\" => 0\n        case _ => 1\n      }\n      case e: RuntimeException => 2\n    }\n"),
    "catch-in-match": (
        "    n match\n      case 1 =>\n        try s.toInt\n        catch\n"
        "          case e: NumberFormatException => 0\n          case e: RuntimeException => 1\n"
        "      case 2 => 2\n      case _ => 3\n",
        "    n match {\n      case 1 =>\n        try {\n          s.toInt\n        } catch {\n"
        "          case e: NumberFormatException => 0\n          case e: RuntimeException => 1\n"
        "        }\n      case 2 => 2\n      case _ => 3\n    }\n"),
    # the `}` after the inner match's last arm closes that match and its own block
    "match-closed-by-a-brace": (
        "    try {\n      s.toInt\n    } catch {\n      case e: NumberFormatException => { s match\n"
        "          case \"\" => 0\n          case _ => 1 }\n      case e: RuntimeException => 2\n    }\n",
        "    try {\n      s.toInt\n    } catch {\n      case e: NumberFormatException => { s match {\n"
        "          case \"\" => 0\n          case _ => 1 } }\n      case e: RuntimeException => 2\n    }\n"),
}


@pytest.mark.parametrize("shape", sorted(NESTED_BLOCKS))
def test_a_block_nested_in_an_arm_without_braces_reads_as_its_braced_twin(shape):
    braceless, braced = (_one("a.scala", _body(lines)) for lines in NESTED_BLOCKS[shape])

    assert braceless.ccn == braced.ccn == 4


@pytest.mark.parametrize("declaration", ["case class P(x: Int)", "case object P"])
def test_a_case_class_first_in_a_block_opens_no_partial_function(declaration):
    first = _one("a.scala", _body(f"    {declaration}\n    if (n > 0) 1 else 0\n"))
    second = _one("a.scala", _body(f"    val k = 1\n    {declaration}\n    if (n > 0) 1 else k\n"))

    assert (first.ccn, first.cognitive) == (second.ccn, second.cognitive) == (2, 2)


def test_a_partial_function_passed_after_a_colon_reads_as_the_braced_one():
    colon = PARTIAL.replace("xs.collect {", "xs.collect:").replace("    }\n  }\n}", "  }\n}")

    assert _columns(_one("p.scala", colon)) == _columns(_one("p.scala", PARTIAL)) == (3, 2, 2, 1, 1)


def test_an_arm_takes_its_point_back_from_the_function_lizard_gave_it_to():
    # lizard ends a def whose body has no braces at the line break, inside the
    # `case` that follows it: the arm's ccn_std point and its -1 both stay in f.
    code = ("object A {\n  def f(n: Int) = n match\n    case 1 => 0\n    case _ => 1\n\n"
            "  def g(n: Int): Int = {\n    if (n > 0) 1 else 0\n  }\n}\n")
    f, g = analyze_source("a.scala", code)

    assert ((f.ccn_std, f.ccn_mod), (g.ccn_std, g.ccn_mod)) == ((2, 2), (2, 2))


def test_an_end_match_marker_opens_no_second_match():
    plain = _body("    n match\n      case 1 => 0\n      case _ => 1\n")
    marked = _one("a.scala", plain.replace("case _ => 1\n", "case _ => 1\n    end match\n"))

    assert (marked.ccn_mod, marked.ccn) == (_one("a.scala", plain).ccn_mod, 2)


# Spellings lizard's ScalaReader counts that decide nothing in Scala: `?` is a
# wildcard type, a method name or `???`; `do` follows a loop's own word; an end
# marker repeats its block's word; `switch` and `except` are names or an
# annotation. Hand ccn (NIST SP 500-235 sec. 4.1), cognitive and nesting (Sonar v1.7).
NO_DECISION = {
    "wildcard-types": ("    val m: Map[?, ?] = Map()\n    s.size + n\n", "s: List[?]", (1, 0, 0)),
    "symbolic-method": ("    a ? s\n", "a: Actor", (1, 0, 0)),
    "unimplemented": ("    ???\n", "", (1, 0, 0)),
    "for-do": ("    for x <- s do println(x)\n    n\n", "", (2, 1, 1)),
    "while-do": ("    var i = 0\n    while i < n do i += 1\n    i\n", "", (2, 1, 1)),
    "do-while": ("    var i = 0\n    do {\n      i += 1\n    } while (i < n)\n    i\n", "", (2, 1, 1)),
    "end-if": ("    if n > 0 then\n      1\n    else\n      0\n    end if\n", "", (2, 2, 1)),
    "end-if-then-a-comment": ("    if n > 0 then\n      1\n    else\n      0\n    end if // n > 0\n", "", (2, 2, 1)),
    "end-while": ("    var i = 0\n    while i < n do\n      i += 1\n    end while\n    i\n", "", (2, 1, 1)),
    "end-for": ("    for x <- s do\n      println(x)\n    end for\n    n\n", "", (2, 1, 1)),
    "switch-annotation": ("    (n: @switch) match {\n      case 1 => 1\n      case 2 => 2\n      case _ => 0\n"
                          "    }\n", "", (2, 1, 1)),
    "switch-name": ("    val switch = n > 0\n    if (switch) 1 else 0\n", "", (2, 2, 1)),
    "except-name": ("    val except = 1\n    if (n > except) 1 else 0\n", "", (2, 2, 1)),
    "switch-call": ("    val k = switch(n)\n    if (k > 0) 1 else 0\n", "", (2, 2, 1)),
}


@pytest.mark.parametrize("shape", sorted(NO_DECISION))
def test_a_spelling_that_decides_nothing_in_scala_costs_nothing(shape):
    lines, extra, hand = NO_DECISION[shape]
    params = f"n: Int, {extra}" if extra else "n: Int, s: List[Int]"
    code = f"object A {{\n  def f({params}): Int = {{\n{lines}  }}\n}}\n"
    record = _one("a.scala", code)

    assert (record.ccn, record.cognitive, record.nesting) == hand


# A Scala 3 end marker is `end` and one word that together make up a whole line
# (Scala 3 reference, Optional Braces). Anywhere else `end` is a name, and the
# word after it decides what it decides after `last`: each shape pins the ccn,
# cognitive and nesting its `last` twin reads.
END_AS_NAME = {
    "member-ending-a-line": ("    val e = r.end\n    if (e > n) 1 else 0\n", (2, 2, 1)),
    "member-before-match": ("    r.end match {\n      case 0 => 0\n      case 1 => 1\n      case _ => 2\n"
                            "    }\n", (2, 1, 1)),
    "member-before-a-guard": ("    (for (i <- 0 until r.end if i > n) yield i).size\n", (3, 2, 1)),
    "name-opening-a-wrapped-line": ("    (for (i <- 0 until\n      end if i > n) yield i).size\n", (3, 2, 1)),
}


@pytest.mark.parametrize("shape", sorted(END_AS_NAME))
def test_a_name_spelled_end_leaves_the_word_after_it_its_decision(shape):
    lines, reading = END_AS_NAME[shape]
    named, twin = (_one("a.scala", f"object A {{\n  def f(n: Int, r: Range, end: Int): Int = {{\n{body}  }}\n}}\n")
                   for body in (lines, lines.replace("end", "last")))

    assert (named.ccn, named.cognitive, named.nesting) == (twin.ccn, twin.cognitive, twin.nesting) == reading


def test_a_line_held_for_its_end_marker_lets_every_token_through_in_order():
    # `end match {` holds a third word; the last line ends the file with no line break.
    tokens = ["end", " ", "if", "\n", "end", " ", "match", " ", "{", "\n", "end", " ", "for"]
    out = list(mark_end_markers(iter(tokens)))

    assert out == tokens
    assert [i for i, token in enumerate(out) if isinstance(token, EndMarkerWord)] == [2, 12]


# A `{` after `for` holds generators, and a generator may open with `case`
# (Scala 3 Syntax Summary: Generator ::= ['case'] Pattern1 '<-' Expr): a pattern,
# no partial function. Each layout reads as its twin with no `case`, at the hand
# ccn, cognitive and nesting (NIST SP 500-235 sec. 4.1, Sonar v1.7).
FOR_CASE = {
    "one-line": ("    (for { case (a, b) <- s.zip(s) } yield a).size\n", (2, 1, 1)),
    "multi-line": ("    val r = for {\n      case (a, b) <- s.zip(s)\n      c <- s\n    } yield a + c\n"
                   "    if (n > 0) r.size else 0\n", (3, 3, 1)),
}


@pytest.mark.parametrize("shape", sorted(FOR_CASE))
def test_a_case_generator_in_a_braced_for_opens_no_partial_function(shape):
    lines, hand = FOR_CASE[shape]
    generator, twin = (_one("a.scala", _body(text)) for text in (lines, lines.replace("case ", "")))

    assert (generator.ccn, generator.cognitive, generator.nesting) == hand
    assert (twin.ccn, twin.cognitive, twin.nesting) == hand


# A `for` `case` generator ends its pattern at `<-` (split by ScalaReader into
# `<` and `-`), so structures after the generator or in its yield body keep
# their nesting and read as the plain-generator twin. Hand (NIST SP 500-235,
# Sonar v1.7): 3 nested ifs after a for -> ccn 5, cog 7, nest 3; 2 nested
# if-elses inside yield -> ccn 4, cog 8, nest 3.
FOR_CASE_AFTER = {
    "bare-do-then-ifs": (
        "    for case (a, b) <- s.zip(s) do println(a)\n"
        "    if (n > 0) {\n      if (n > 1) {\n        if (n > 2) return 1\n      }\n    }\n    0\n",
        (5, 7, 3)),
    "bare-yield-ifs": (
        "    val r = for\n      case (a, b) <- s.zip(s)\n    yield\n"
        "      if a > 0 then\n        if b > 0 then 1 else 2\n      else 0\n    r.size\n",
        (4, 8, 3)),
    "braced-yield-ifs": (
        "    val r = for {\n      case (a, b) <- s.zip(s)\n    } yield {\n"
        "      if (a > 0) {\n        if (b > 0) 1 else 2\n      } else 0\n    }\n    r.size\n",
        (4, 8, 3)),
    "paren-then-ifs": (
        "    val r = for (case (a, b) <- s.zip(s)) yield a\n"
        "    if (n > 0) {\n      if (n > 1) {\n        if (n > 2) return 1\n      }\n    }\n    r.size\n",
        (5, 7, 3)),
}


@pytest.mark.parametrize("shape", sorted(FOR_CASE_AFTER))
def test_a_for_case_generator_ends_its_pattern_before_later_structures(shape):
    lines, hand = FOR_CASE_AFTER[shape]
    generator, twin = (_one("a.scala", _body(text)) for text in (lines, lines.replace("case ", "")))

    assert (generator.ccn, generator.cognitive, generator.nesting) == hand
    assert (twin.ccn, twin.cognitive, twin.nesting) == hand


# The same generators in a catch case, where every other `case` is a handler and
# keeps its point: the generator's `case` is still a pattern, in a for with
# parentheses, braces or none, first or after a `;`, under a catch with braces or
# without. Hand ccn: one catch case and the for, 3; a second catch case, 4.
CAUGHT_FOR_CASE = {
    "parentheses": ("    try s.toInt catch {\n      case e: Exception => (for (case (a, b) <- s.zip(s)) yield a).size\n"
                    "    }\n", 3),
    "parentheses-braceless-catch": ("    try s.toInt\n    catch\n"
                                    "      case e: Exception => (for (case (a, b) <- s.zip(s)) yield a).size\n", 3),
    "parentheses-after-a-semicolon": ("    try s.toInt catch {\n"
                                      "      case e: Exception => (for (x <- s; case (a, b) <- s.zip(s)) yield a).size\n"
                                      "    }\n", 3),
    "parentheses-second-catch-case": ("    try s.toInt catch {\n      case e: NumberFormatException => 0\n"
                                      "      case e: Exception => (for (case (a, b) <- s.zip(s)) yield a).size\n"
                                      "    }\n", 4),
    "braces": ("    try s.toInt catch {\n      case e: Exception => (for { case (a, b) <- s.zip(s) } yield a).size\n"
               "    }\n", 3),
    "bare": ("    try s.toInt catch {\n      case e: Exception =>\n        for case (a, b) <- s.zip(s) do println(a)\n"
             "        0\n    }\n", 3),
    "bare-braceless-catch": ("    try s.toInt\n    catch\n      case e: Exception =>\n"
                             "        for case (a, b) <- s.zip(s) do println(a)\n        0\n", 3),
    "bare-after-a-semicolon": ("    try s.toInt\n    catch\n      case e: Exception =>\n"
                               "        for x <- s; case (a, b) <- s.zip(s) do println(a)\n        0\n", 3),
    "bare-on-indented-lines": ("    try s.toInt\n    catch\n      case e: Exception =>\n        val r = for\n"
                               "          x <- s\n          case (a, b) <- s.zip(s)\n        yield a\n        r.size\n", 3),
    # every bare enumerator stands at one column, so a plain one or a guard
    # before the `case` line keeps the for's block open; a guard adds its +1
    "bare-on-three-lines": ("    try s.toInt\n    catch\n      case e: Exception =>\n        val r = for\n"
                            "          x <- s\n          y <- s\n          case (a, b) <- s.zip(s)\n        yield a\n"
                            "        r.size\n", 3),
    "bare-on-three-lines-braced-catch": ("    try s.toInt catch {\n      case e: Exception =>\n        val r = for\n"
                                         "          x <- s\n          y <- s\n          case (a, b) <- s.zip(s)\n"
                                         "        yield a\n        r.size\n    }\n", 3),
    "bare-guard-then-case": ("    try s.toInt\n    catch\n      case e: Exception =>\n        val r = for\n"
                             "          x <- s\n          if x > 0\n          case (a, b) <- s.zip(s)\n        yield a\n"
                             "        r.size\n", 4),
    "bare-case-plain-case": ("    try s.toInt\n    catch\n      case e: Exception =>\n        val r = for\n"
                             "          case (a, b) <- s.zip(s)\n          x <- s\n          case (c, d) <- s.zip(s)\n"
                             "        yield a\n        r.size\n", 3),
    # an inner for's `yield`, at its own `for`'s column or outdented to its
    # generator's line, ends only the inner enumerators: two fors and one catch case
    "bare-yield-at-its-for-column": ("    try s.toInt\n    catch\n      case e: Exception =>\n        val r = for\n"
                                     "          x <- for\n                 y <- s\n               yield y\n"
                                     "          case (a, b) <- s.zip(s)\n        yield a\n        r.size\n", 4),
    "bare-yield-under-its-generator": ("    try s.toInt\n    catch\n      case e: Exception =>\n        val r = for\n"
                                       "          x <- s\n          y <- for\n            z <- s\n          yield z\n"
                                       "          case (a, b) <- s.zip(s)\n        yield a\n        r.size\n", 4),
    # the for's `do` line ends its enumerators, and the next catch case is a handler
    "bare-then-a-second-catch-case": ("    try s.toInt\n    catch\n      case e: NumberFormatException =>\n        for\n"
                                      "          case (a, b) <- s.zip(s)\n        do println(a)\n        0\n"
                                      "      case e: Exception => 2\n", 4),
    # a for in another for's generator: two fors and one catch case
    "bare-in-a-generator": ("    try s.toInt catch {\n      case e: Exception =>\n"
                            "        for x <- (for case (a, b) <- s.zip(s) yield a) do println(x)\n        0\n    }\n", 4),
    # an inner braced/parenthesized for or while-do inside an outer for's
    # enumerators keeps the outer for's block open across its own yield or do
    "bare-inner-braced-for": ("    try s.toInt\n    catch\n      case e: Exception =>\n        val r = for\n"
                              "          x <- for { y <- s } yield y\n          case (a, b) <- s.zip(s)\n"
                              "        yield a\n        r.size\n", 4),
    "bare-inner-paren-for": ("    try s.toInt\n    catch\n      case e: Exception =>\n        val r = for\n"
                             "          x <- for (y <- s) yield y\n          case (a, b) <- s.zip(s)\n"
                             "        yield a\n        r.size\n", 4),
    "bare-inner-while-do": ("    try s.toInt\n    catch\n      case e: Exception =>\n        var i = 0\n"
                            "        val r = for\n          x <- s\n          _ = while i < 1 do i += 1\n"
                            "          case (a, b) <- s.zip(s)\n        yield a\n        r.size\n", 4),
    "bare-inner-paren-while-do": ("    try s.toInt\n    catch\n      case e: Exception =>\n        var i = 0\n"
                                  "        val r = for\n          x <- s\n          _ = while (i < 1) do i += 1\n"
                                  "          case (a, b) <- s.zip(s)\n        yield a\n        r.size\n", 4),
    "bare-inner-compound-while-do": ("    try s.toInt\n    catch\n      case e: Exception =>\n        var i = 0\n"
                                     "        val r = for\n          x <- s\n"
                                     "          _ = while (i < 1) && (i >= 0) do i += 1\n"
                                     "          case (a, b) <- s.zip(s)\n        yield a\n        r.size\n", 5),
    "braced-inner-paren-for": ("    try s.toInt catch {\n      case e: Exception =>\n        val r = for {\n"
                               "          x <- for (y <- s) yield y\n          case (a, b) <- s.zip(s)\n"
                               "        } yield a\n        r.size\n    }\n", 4),
    "paren-inner-braced-for": ("    try s.toInt catch {\n      case e: Exception =>\n"
                               "        (for (x <- for { y <- s } yield y; case (a, b) <- s.zip(s)) yield a).size\n"
                               "    }\n", 4),
}


@pytest.mark.parametrize("shape", sorted(CAUGHT_FOR_CASE))
def test_a_case_generator_in_a_catch_case_is_no_handler(shape):
    lines, hand = CAUGHT_FOR_CASE[shape]
    generator, twin = (_one("a.scala", _body(text)) for text in (lines, lines.replace("case (", "(")))

    assert generator.ccn == twin.ccn == hand
    assert (generator.cognitive, generator.nesting) == (twin.cognitive, twin.nesting)


# An inner for's yield or while's do inside an outer braced for must not pop
# the outer for's `{` block, or the outer `}` pops the enclosing `catch` and
# drops the next catch handler's point. Hand ccn: two catch cases + two loops = 5;
# a plain `{ ... }` block before a bare for's yield closes only itself (ccn 4).
NESTED_FOR_TWO_CATCHES = {
    "braced-for-inner-paren-for": (
        "    try {\n      s.size\n    } catch {\n      case _: IllegalArgumentException =>\n"
        "        val r = for {\n          x <- for (y <- s) yield y\n        } yield x\n        r.size\n"
        "      case _: RuntimeException => 0\n    }\n", 5),
    "braced-for-inner-braced-for": (
        "    try {\n      s.size\n    } catch {\n      case _: IllegalArgumentException =>\n"
        "        val r = for {\n          x <- for { y <- s } yield y\n        } yield x\n        r.size\n"
        "      case _: RuntimeException => 0\n    }\n", 5),
    "braced-for-inner-while-do": (
        "    try {\n      s.size\n    } catch {\n      case _: IllegalArgumentException =>\n"
        "        var i = 0\n        val r = for {\n          x <- s\n"
        "          _ = while i < 1 do i += 1\n        } yield x\n        r.size\n"
        "      case _: RuntimeException => 0\n    }\n", 5),
    "bare-for-inner-plain-block": (
        "    try {\n      s.size\n    } catch {\n      case _: IllegalArgumentException =>\n"
        "        val r = for\n          x <- {\n            val t = s\n            t\n          }\n"
        "        yield x\n        r.size\n      case _: RuntimeException => 0\n    }\n", 4),
}


@pytest.mark.parametrize("shape", sorted(NESTED_FOR_TWO_CATCHES))
def test_an_inner_loop_yield_or_do_leaves_the_enclosing_catch_open(shape):
    lines, hand = NESTED_FOR_TWO_CATCHES[shape]
    code = f"object A {{\n  def f(s: List[Int]): Int = {{\n{lines}  }}\n}}\n"

    assert _one("a.scala", code).ccn == hand


# A for's enumerators end at its `)` or its `do`, so the next catch case on the
# same line is a handler again: two catch cases and the for, ccn 4.
@pytest.mark.parametrize("loop", ["for (x <- s) println(x)", "for x <- s do println(x)"])
def test_a_catch_case_after_a_for_on_its_line_stays_a_handler(loop):
    lines = f"    try s.toInt catch {{ case e: NumberFormatException => {loop}; 0; case e: Exception => 1 }}\n"

    assert _one("a.scala", _body(lines)).ccn == 4


def test_a_match_after_a_period_reads_as_a_plain_match():
    # Scala 3 reference, Match Expressions: `match` may follow a period.
    plain = _body("    n match {\n      case 1 => 1\n      case _ => 2\n    }\n")

    assert _columns(_one("a.scala", plain.replace("n match", "n.match"))) == (3, 2, 2, 1, 1)
    assert _columns(_one("a.scala", plain)) == (3, 2, 2, 1, 1)


# Scala 3 ends a body with no braces where its lines outdent (Scala 3 reference,
# Optional Braces), so a structure on a line indented inside it nests there, as
# it does in the braced twin. Hand ccn, cognitive and nesting (Sonar v1.7 B2).
INDENTED_BODIES = {
    "if-then": ("    if n > 0 then\n      if n > 1 then\n        println(1)\n    n\n",
                "    if (n > 0) {\n      if (n > 1) {\n        println(1)\n      }\n    }\n    n\n", (3, 3, 2)),
    "while-do": ("    var i = 0\n    while i < n do\n      if i > 2 then\n        println(i)\n      i += 1\n    i\n",
                 "    var i = 0\n    while (i < n) {\n      if (i > 2) {\n        println(i)\n      }\n      i += 1\n"
                 "    }\n    i\n", (3, 3, 2)),
    "for-do": ("    for x <- s do\n      if x > 2 then\n        println(x)\n    n\n",
               "    for (x <- s) {\n      if (x > 2) {\n        println(x)\n      }\n    }\n    n\n", (3, 3, 2)),
    "if-else-pairs": ("    if n > 0 then\n      if n > 1 then\n        1\n      else\n        2\n    else\n      0\n",
                      "    if (n > 0) {\n      if (n > 1) {\n        1\n      } else {\n        2\n      }\n"
                      "    } else {\n      0\n    }\n", (3, 5, 2)),
    "else-of-the-outer-if": ("    if n > 0 then\n      if n > 1 then\n        println(1)\n    else\n      println(2)\n    n\n",
                             "    if (n > 0) {\n      if (n > 1) {\n        println(1)\n      }\n    } else {\n"
                             "      println(2)\n    }\n    n\n", (3, 4, 2)),
    "back-in-the-outer-body": ("    if n > 0 then\n      if n > 1 then\n        println(1)\n      if n > 2 then\n"
                               "        println(2)\n    n\n",
                               "    if (n > 0) {\n      if (n > 1) {\n        println(1)\n      }\n      if (n > 2) {\n"
                               "        println(2)\n      }\n    }\n    n\n", (4, 5, 2)),
    "later-match-arm": ("    n match\n      case 1 => 0\n      case 2 =>\n        if (n > 0) 1 else 2\n      case _ => 3\n",
                        "    n match {\n      case 1 => 0\n      case 2 =>\n        if (n > 0) 1 else 2\n"
                        "      case _ => 3\n    }\n", (3, 4, 2)),
    "later-partial-function-arm": ("    s.collect:\n      case 'a' => 0\n      case 'b' =>\n        if (n > 0) 1 else 2\n"
                                   "    n\n",
                                   "    s.collect {\n      case 'a' => 0\n      case 'b' =>\n        if (n > 0) 1 else 2\n"
                                   "    }\n    n\n", (3, 4, 2)),
}


# A for's enumerators are its header, in parentheses, in braces or up to `do`
# or `yield`, so a guard pays +1 at the for's level, as the header's condition
# of a C for does; the body after `yield` nests. Hand: ccn 3 or 4, cognitive 2
# or 5, nesting 1 or 2.
FOR_GUARDS = {
    "parentheses": ("    val r = for (x <- s if x > 0) yield x\n    r.size\n", (3, 2, 1)),
    "braces": ("    val r = for {\n      x <- s\n      if x > 0\n    } yield x\n    r.size\n", (3, 2, 1)),
    "indented": ("    val r = for\n      x <- s\n      if x > 0\n    yield x\n    r.size\n", (3, 2, 1)),
    "one-line-do": ("    for x <- s if x > 0 do\n      if x > 1 then println(x)\n    n\n", (4, 4, 2)),
    "indented-yield-body": ("    val r = for\n      x <- s\n      if x > 0\n    yield\n      if x > 1 then 1 else 2\n"
                            "    r.size\n", (4, 5, 2)),
    "braced-body": ("    for {\n      x <- s\n      if x > 0\n    } {\n      if (x > 1) println(x)\n    }\n    n\n",
                    (4, 4, 2)),
}


@pytest.mark.parametrize("shape", sorted(FOR_GUARDS))
def test_a_for_guard_sits_at_the_for_level_and_its_body_nests(shape):
    lines, hand = FOR_GUARDS[shape]
    record = _one("a.scala", _body(lines))

    assert (record.ccn, record.cognitive, record.nesting) == hand


# An inner loop with `yield` or `do` inside an outer bare for's enumerators
# must not start the outer for's body early; any guard after it still pays at
# the outer for's level, matching the braced twin and hand counts.
BARE_FOR_INNER_LOOP_GUARDS = {
    "inner-paren-for": (
        "    val r = for\n      x <- for (y <- s) yield y\n      if x > 0\n"
        "    yield if n > 0 then x else 0\n    r.size\n",
        "    val r = for {\n      x <- for (y <- s) yield y\n      if x > 0\n"
        "    } yield { if (n > 0) x else 0 }\n    r.size\n",
        (5, 6, 2)),
    "inner-braced-for": (
        "    val r = for\n      x <- for { y <- s } yield y\n      if x > 0\n"
        "    yield if n > 0 then x else 0\n    r.size\n",
        "    val r = for {\n      x <- for { y <- s } yield y\n      if x > 0\n"
        "    } yield { if (n > 0) x else 0 }\n    r.size\n",
        (5, 6, 2)),
    "inner-bare-while-do": (
        "    var i = 0\n    val r = for\n      x <- s\n      _ = while i < 1 do i += 1\n"
        "      if x > 0\n    yield if n > 0 then x else 0\n    r.size\n",
        "    var i = 0\n    val r = for {\n      x <- s\n      _ = while (i < 1) { i += 1 }\n"
        "      if x > 0\n    } yield { if (n > 0) x else 0 }\n    r.size\n",
        (5, 6, 2)),
    "inner-paren-while-do": (
        "    var i = 0\n    val r = for\n      x <- s\n      _ = while (i < 1) do i += 1\n"
        "      if x > 0\n    yield if n > 0 then x else 0\n    r.size\n",
        "    var i = 0\n    val r = for {\n      x <- s\n      _ = while (i < 1) { i += 1 }\n"
        "      if x > 0\n    } yield { if (n > 0) x else 0 }\n    r.size\n",
        (5, 6, 2)),
    "inner-compound-while-do": (
        "    var i = 0\n    val r = for\n      x <- s\n      _ = while (i < 1) && (i >= 0) do i += 1\n"
        "      if x > 0\n    yield if n > 0 then x else 0\n    r.size\n",
        "    var i = 0\n    val r = for {\n      x <- s\n      _ = while ((i < 1) && (i >= 0)) { i += 1 }\n"
        "      if x > 0\n    } yield { if (n > 0) x else 0 }\n    r.size\n",
        (6, 7, 2)),
}


@pytest.mark.parametrize("shape", sorted(BARE_FOR_INNER_LOOP_GUARDS))
def test_an_inner_loop_in_bare_enumerators_keeps_a_following_guard_at_the_for_level(shape):
    bare, braced, hand = BARE_FOR_INNER_LOOP_GUARDS[shape]
    records = [_one("a.scala", f"object A {{\n  def f(s: List[Int], n: Int): Int = {{\n{lines}  }}\n}}\n")
               for lines in (bare, braced)]

    assert [(r.ccn, r.cognitive, r.nesting) for r in records] == [hand, hand]


# A case guard is its pattern's condition, as a for guard is its header's: it
# pays +1 and its nesting and holds no level, so the arm after its `=>` sits at
# the arm's own level. Hand (NIST SP 500-235 sec. 4.1, Sonar v1.7 B1-B3): ccn 4,
# cognitive 6 (the block 1, the guard 2, the if in the arm 2, its else 1),
# nesting 2, as Rust's guarded arm reads.
CASE_GUARDS = {
    "braced-match": "    n match {\n      case x if x > 0 => if (s.isEmpty) 1 else 2\n      case _ => 0\n    }\n",
    "braceless-match": "    n match\n      case x if x > 0 => if (s.isEmpty) 1 else 2\n      case _ => 0\n",
    "arm-on-its-own-line": "    n match\n      case x if x > 0 =>\n        if (s.isEmpty) 1 else 2\n      case _ => 0\n",
    "negative-bound": "    n match {\n      case x if x < -1 => if (s.isEmpty) 1 else 2\n      case _ => 0\n    }\n",
    "partial-function": "    s.toList.collect {\n      case c if c > 'a' => if (n > 0) 1 else 2\n    }.size\n",
}
RS_GUARD = ("fn f(n: i32, k: i32) -> i32 {\n    match n {\n        x if x > 0 => if k > 0 { 1 } else { 2 },\n"
            "        _ => 0,\n    }\n}\n")


@pytest.mark.parametrize("shape", sorted(CASE_GUARDS))
def test_a_case_guard_pays_at_its_arm_level_and_nests_nothing(shape):
    record = _one("a.scala", _body(CASE_GUARDS[shape]))
    rust = _one("a.rs", RS_GUARD)

    assert (record.ccn, record.cognitive, record.nesting) == (4, 6, 2)
    assert (rust.cognitive, rust.nesting) == (6, 2)


# Scala 3's optional braces read `then`, `else`, `do`, `catch`, `finally` and
# `yield` at a line's start as going on with the statement before (Scala 3
# reference, Optional Braces), so each keeps the body of the structure it
# continues open, as the braced twin's block does.
LEADING_WORDS = {
    "then": ("    if n > 0\n    then\n      if n > 1 then 1 else 2\n    else 0\n",
             "    if (n > 0) {\n      if (n > 1) 1 else 2\n    } else 0\n"),
    "else": ("    if n > 0 then 1\n    else\n      println(n)\n      if n > 1 then 2 else 3\n",
             "    if (n > 0) 1\n    else {\n      println(n)\n      if (n > 1) 2 else 3\n    }\n"),
    "do": ("    var i = 0\n    while i < n\n    do\n      if i > 2 then println(i)\n      i += 1\n    i\n",
           "    var i = 0\n    while (i < n) {\n      if (i > 2) println(i)\n      i += 1\n    }\n    i\n"),
    "catch": ("    try\n      s.toInt\n    catch\n      case e: Exception => if (n > 1) 3 else 4\n",
              "    try {\n      s.toInt\n    } catch {\n      case e: Exception => if (n > 1) 3 else 4\n    }\n"),
    "finally": ("    try\n      s.toInt\n    finally\n      if n > 1 then println(n)\n",
                "    try {\n      s.toInt\n    } finally {\n      if (n > 1) println(n)\n    }\n"),
    "yield": ("    val r = for x <- s.toList\n    yield\n      if x > 'a' then 1 else 2\n    r.size\n",
              "    val r = for (x <- s.toList) yield {\n      if (x > 'a') 1 else 2\n    }\n    r.size\n"),
}


@pytest.mark.parametrize("word", sorted(LEADING_WORDS))
def test_a_word_that_goes_on_at_a_line_start_keeps_the_body_open(word):
    braceless, braced = (_one("a.scala", _body(lines)) for lines in LEADING_WORDS[word])

    assert _columns(braceless)[2:] == _columns(braced)[2:]


def test_a_then_on_its_own_line_keeps_the_if_body_open():
    # Hand: ccn 3 (two ifs), cognitive 5 (the if 1, the if inside it 2, two elses 2), nesting 2.
    record = _one("a.scala", _body(LEADING_WORDS["then"][0]))

    assert (record.ccn, record.cognitive, record.nesting) == (3, 5, 2)


# A Scala 3 `finally` closes the braceless `catch` it follows without closing an
# enclosing structure or an outer `catch` holding an inner `try ... finally`.
# Hand (crapkit charges one catch block +1, Sonar v1.7 nesting): each braceless
# shape matches its braced twin.
CATCH_FINALLY = {
    "one-if": (
        "    try\n      s.toInt\n    catch\n      case e: NumberFormatException => 1\n"
        "      case e: RuntimeException => 2\n    finally\n      if (n > 0) println(n)\n",
        "    try {\n      s.toInt\n    } catch {\n      case e: NumberFormatException => 1\n"
        "      case e: RuntimeException => 2\n    } finally {\n      if (n > 0) println(n)\n    }\n",
        (4, 2, 1)),
    "two-nested-ifs": (
        "    try\n      s.toInt\n    catch\n      case e: NumberFormatException => 1\n"
        "      case e: RuntimeException => 2\n    finally\n      if n > 0 then\n        if n > 1 then println(n)\n",
        "    try {\n      s.toInt\n    } catch {\n      case e: NumberFormatException => 1\n"
        "      case e: RuntimeException => 2\n    } finally {\n      if (n > 0) {\n"
        "        if (n > 1) println(n)\n      }\n    }\n",
        (5, 4, 2)),
    "inside-braceless-if": (
        "    if n > 0 then\n      try\n        s.toInt\n      catch\n        case e: Exception => 1\n"
        "      finally\n        if n > 1 then println(n)\n    0\n",
        "    if (n > 0) {\n      try {\n        s.toInt\n      } catch {\n        case e: Exception => 1\n"
        "      } finally {\n        if (n > 1) println(n)\n      }\n    }\n    0\n",
        (4, 5, 2)),
    "same-line-if-try-catch-finally": (
        "    if n > 0 then try\n      s.toInt\n    catch\n      case e: Exception => 1\n"
        "    finally\n      if n > 1 then println(n)\n    0\n",
        "    if (n > 0) {\n      try {\n        s.toInt\n      } catch {\n        case e: Exception => 1\n"
        "      } finally {\n        if (n > 1) println(n)\n      }\n    }\n    0\n",
        (4, 5, 2)),
    "inner-try-finally-in-catch": (
        "    try\n      s.toInt\n    catch\n      case e: Exception =>\n        try\n          n\n"
        "        finally\n          if n > 0 then println(n)\n",
        "    try {\n      s.toInt\n    } catch {\n      case e: Exception =>\n        try {\n          n\n"
        "        } finally {\n          if (n > 0) println(n)\n        }\n    }\n",
        (3, 3, 2)),
    "inner-try-catch-finally-in-catch": (
        "    try\n      s.toInt\n    catch\n      case e: NumberFormatException =>\n        try\n          n\n"
        "        catch\n          case e2: Exception => 0\n        finally\n          if n > 0 then println(n)\n",
        "    try {\n      s.toInt\n    } catch {\n      case e: NumberFormatException =>\n        try {\n          n\n"
        "        } catch {\n          case e2: Exception => 0\n        } finally {\n"
        "          if (n > 0) println(n)\n        }\n    }\n",
        (4, 5, 2)),
    "single-line": (
        "    try s.toInt catch case e: Exception => if n > 0 then 1 else 2 finally if n > 1 then println(n)\n",
        "    try { s.toInt } catch { case e: Exception => if (n > 0) 1 else 2 } finally { if (n > 1) println(n) }\n",
        (4, 5, 2)),
}


@pytest.mark.parametrize("shape", sorted(CATCH_FINALLY))
def test_a_finally_closes_a_braceless_catch_without_dropping_enclosing_nesting(shape):
    braceless, braced, hand = CATCH_FINALLY[shape]
    records = [_one("a.scala", _body(lines)) for lines in (braceless, braced)]

    assert [(r.ccn, r.cognitive, r.nesting) for r in records] == [hand, hand]


@pytest.mark.parametrize("shape", sorted(INDENTED_BODIES))
def test_a_structure_in_a_body_without_braces_nests_as_in_its_braced_twin(shape):
    braceless, braced, hand = INDENTED_BODIES[shape]
    records = [_one("a.scala", _body(lines)) for lines in (braceless, braced)]

    assert [(r.ccn, r.cognitive, r.nesting) for r in records] == [hand, hand]


PY_MATCH = ("def pick(n):\n    match n:\n        case 1:\n            return 'one'\n"
            "        case 2:\n            return 'two'\n        case _:\n            return 'many'\n")
RS_MATCH = "fn pick(n: i32) -> i32 {\n    match n {\n        1 => 10,\n        2 => 20,\n        _ => 0,\n    }\n}\n"


@pytest.mark.parametrize("path, code, columns", [
    ("a.py", PY_MATCH, (4, 2, 2, 1, 1)),
    ("a.rs", RS_MATCH, (3, 3, 3, 1, 1)),
], ids=["python", "rust"])
def test_python_and_rust_match_read_as_before_scala_joined(path, code, columns):
    assert _columns(_one(path, code)) == columns


def test_four_nested_ifs_read_cognitive_10_as_in_every_language():
    record = _one("f.scala", FOUR_IFS)

    assert (record.ccn, record.cognitive, record.nesting) == (5, 10, 4)


def test_scala_is_admitted_at_the_first_analysis_number_and_nothing_else_moves():
    assert LANGUAGE_EXTENSIONS["scala"] == (".scala",)
    assert "scala" in SUPPORTED_LANGUAGES
    assert analyze.ANALYSIS_VERSIONS["scala"] == analyze.FIRST_ANALYSIS_VERSION
    assert all(number >= analyze.FIRST_ANALYSIS_VERSION
               for language, number in analyze.ANALYSIS_VERSIONS.items()
               if language != "scala")


def test_a_scope_listing_scala_loads():
    cfg = load_config_text('[[scope]]\nname = "app"\npaths = ["src/main/scala"]\n'
                           'languages = ["scala"]\ncoverage_optional = true\n')

    assert [scope.languages for scope in cfg.scopes] == [("scala",)]


SBT = ["build.sbt", "src/main/scala/shop/Cart.scala", "src/main/scala/shop/Price.scala",
       "src/test/scala/shop/CartSpec.scala"]


def test_init_sniffs_an_sbt_layout_as_a_scala_scope_and_leaves_its_tests_out():
    scope = Scope(name="main", paths=("src/main/scala",), languages=("scala",))

    assert sniff_scopes(SBT[:3]) == {"src": ("scala",)}
    assert scan_files(SBT, Config(scopes=(scope,))).by_scope == {
        "main": ["src/main/scala/shop/Cart.scala", "src/main/scala/shop/Price.scala"]}


def test_mutate_refuses_scala_by_name():
    assert mutate.mutation_language("src/main/scala/A.scala") == "scala"
    assert "Scala" in mutate.refusal("scala")
