"""Ruby enters the file universe as a cc-only language, opt-in per scope.

A scope lists `ruby` in its `languages` and its `.rb` files score cc-only.
crapkit's correction of lizard's RubyReader (lizardruby) finds the methods and
counts ccn; crapkit's cognitive pass reads the blocks, which close with `end`
rather than a brace (lizardcognitive._ruby_keywords). Each expected value below
is a hand count: ccn from NIST SP 500-235 sec. 4.1, cognitive and nesting from
Sonar's Cognitive Complexity v1.7. Where crapkit still reads ccn or a span
another way, the gap is named in rulings.tsv and pinned here.
"""
import csv
from pathlib import Path

import pytest

from crapkit import analyze, mutate
from crapkit.analyze import analyze_source
from crapkit.config import Config, Scope, load_config_text
from crapkit.universe import scan_files

PROBES = Path(__file__).resolve().parents[1] / "accuracy" / "analysis_oracles" / "probes"

RUBY_SCOPE = Scope(name="app", paths=("app",), languages=("ruby",))


def _rows(source: str) -> dict[str, tuple[int, int, int]]:
    """{method name: (ccn_std, cognitive, nesting)} for a Ruby source."""
    return {r.long_name.split(" ")[0]: (r.ccn_std, r.cognitive, r.nesting)
            for r in analyze_source("app/models/probe.rb", source)}


def _one(source: str) -> tuple[int, int, int]:
    (row,) = _rows(source).values()
    return row


# --- the config seam and the file universe ------------------------------------------

def test_a_scope_can_declare_ruby():
    cfg = load_config_text('[[scope]]\nname = "app"\npaths = ["app"]\n'
                           'languages = ["ruby"]\ncoverage_optional = true\n')

    assert cfg.scopes[0].languages == ("ruby",)
    assert cfg.coverage_optional_scopes == frozenset({"app"})


def test_rb_files_join_a_ruby_scope_and_stay_out_of_a_python_one():
    files = ["app/models/user.rb", "app/models/notes.md", "app/tools/sync.py"]
    python = Scope(name="app", paths=("app",), languages=("python",))

    assert scan_files(files, Config(scopes=(RUBY_SCOPE,))).by_scope == {
        "app": ["app/models/user.rb"]}
    assert scan_files(files, Config(scopes=(python,))).by_scope == {"app": ["app/tools/sync.py"]}


def test_ruby_enters_at_the_shared_first_number_and_moves_no_other():
    others = {language: number for language, number in analyze.ANALYSIS_VERSIONS.items()
              if language != "ruby"}

    assert analyze.ANALYSIS_VERSIONS["ruby"] == analyze.FIRST_ANALYSIS_VERSION
    assert all(number >= analyze.FIRST_ANALYSIS_VERSION for number in others.values())
    assert analyze.analysis_version_of("app/models/User.RB") == (("ruby", 13),)


def test_crapkit_mutate_refuses_ruby_by_name():
    language = mutate.mutation_language("app/models/user.rb")

    assert language == "ruby"
    assert "Ruby" in mutate.refusal(language)


# --- the end-closed block rule --------------------------------------------------------

# Two nested ifs, then a while holding an if: ccn 1 + 4 = 5; cognitive
# 1 + 2 + 1 + 2 = 6; the deepest structure sits in 1 other, depth 2.
NESTED = """def probe(a, b, c)
  if a
    if b
      puts 1
    end
  end
  while c
    if b
      puts 2
    end
  end
end
"""


def test_the_nested_probe_reads_the_hand_counts():
    assert _one(NESTED) == (5, 6, 2)


# `def self.x`: lizard names the method `self.x`, and its if pays 1.
SINGLETON = "class Clock\n  def self.tick(n)\n    if n > 0\n      n\n    end\n  end\nend\n"

# Each `when` is a decision in ccn, the way crapkit reads each Rust match arm:
# 1 + 2 = 3. The case pays 1 in cognitive and holds one level; its arms and its
# `else` are free.
CASE = ("def size(n)\n  case n\n  when 0 then 'none'\n  when 1 then 'one'\n"
        "  else 'many'\n  end\nend\n")

# `elsif` pays a flat 1 at any depth: while 1, if 2, elsif 1, else 1; a `break`
# has no label to pay for. ccn: 1 + while, if, elsif.
ELSIF = ("def grade(xs)\n  while xs.any?\n    if xs.first > 9\n      xs.shift\n"
         "    elsif xs.first > 5\n      xs.pop\n    else\n      break\n    end\n  end\nend\n")

# begin is free and holds no level; rescue pays 1 like a catch and its body sits
# one level deeper, so its if pays 2; the else after it pays 1; ensure is free.
RESCUE = ("def load(path)\n  begin\n    read(path)\n  rescue IOError\n    if retry?\n"
          "      retry\n    end\n  else\n    1\n  ensure\n    close\n  end\nend\n")

# `&&` and `and` are one operator: if 1, one sequence 1. ccn counts each: 1 + 3.
LOGIC = "def ok(a, b, c)\n  if a && b and c\n    1\n  end\nend\n"

# A do block raises the nesting and is charged to the method: its if pays 2.
DO_BLOCK = ("def save_all(items)\n  items.each do |item|\n    if item.valid?\n"
            "      item.save\n    end\n  end\nend\n")

# A method that calls itself pays 1 once, beside its modifier if.
RECURSIVE = "def fact(n)\n  return 1 if n < 2\n  n * fact(n - 1)\nend\n"

# `case` has no modifier form: after `return` it opens a block, case 1, depth 1.
RETURN_CASE = "def go(k)\n  return case k\n  when 1 then 2\n  end\nend\n"


@pytest.mark.parametrize(("source", "counts"), [
    (SINGLETON, (2, 1, 1)),
    (CASE, (3, 1, 1)),
    (ELSIF, (4, 5, 2)),
    (LOGIC, (4, 2, 1)),
    (DO_BLOCK, (2, 2, 2)),
    (RECURSIVE, (2, 2, 0)),
    (RETURN_CASE, (2, 1, 1)),
], ids=["singleton", "case-when", "elsif", "and-words", "do-block", "recursion", "return-case"])
def test_each_hand_probe_reads_its_counts(source, counts):
    assert _one(source) == counts


LOOP_HEADERS = ["while q", "until q", "for y in q"]

# A loop header's `do` is a body word and opens nothing: loop 1, the block's if 2.
LOOP_DO = ("def watch(q)\n  {header} do\n    q = q.next\n  end\n"
           "  q.each do |x|\n    if x\n      1\n    end\n  end\nend\n")


@pytest.mark.parametrize("header", LOOP_HEADERS)
def test_a_loop_header_s_own_do_opens_no_block(header):
    assert _one(LOOP_DO.format(header=header)) == (3, 3, 2)


# A line break or a `;` ends a loop's header, so a `do` after it opens a block:
# loop 1, the block's if 1 + 2 = 3, depth 3. ccn: 1 + loop + if.
LOOP_THEN_DO = ("def go(q, xs)\n  {header}{gap}xs.each do |x|\n      if x\n        1\n"
                "      end\n    end\n  end\nend\n")


@pytest.mark.parametrize("gap", ["\n    ", "; ", " do "], ids=["line-break", "semicolon", "do"])
@pytest.mark.parametrize("header", LOOP_HEADERS)
def test_a_do_block_after_a_loop_header_s_end_raises_the_nesting(header, gap):
    assert _one(LOOP_THEN_DO.format(header=header, gap=gap)) == (3, 4, 3)


# A structure inside a loop's header leaves the header open, so the loop's own
# `do` still opens nothing: loop 1, the header's if 2, the if after the loop 1;
# depth 2. ccn: 1 + loop + if + if.
HEADER_STRUCTURE = ("def go(q, b)\n  {lead} if b then q.pop end do q.shift end\n"
                    "  if b\n    1\n  end\nend\n")


@pytest.mark.parametrize("lead", ["while", "until", "for y in"])
def test_a_structure_inside_a_loop_header_leaves_the_header_open(lead):
    assert _one(HEADER_STRUCTURE.format(lead=lead)) == (4, 4, 2)


# A structure right after a word in _RUBY_LEADS starts an expression of its own,
# so it opens a block that holds a level. then, if: if 1, the inner if 2. do: the
# block 0, its if 2. else, elsif: if 1, the link 1, the inner if 2. begin, ensure,
# not: if 1. and, or: the sequence 1, if 1. when: case 1, its if 2. ccn counts
# each unless and no ensure.
LEAD_PROBES = {
    "then": ("if a then if b then 1 end end", (3, 3, 2)),
    "do": ("xs.each do if b then 1 end end", (2, 2, 2)),
    "else": ("if a then 1 else if b then 2 end end", (3, 4, 2)),
    "elsif": ("if a then 1 elsif if b then a end then 2 end", (4, 4, 2)),
    "begin": ("x = begin if b then 1 end end", (2, 1, 1)),
    "ensure": ("begin\n    read(a)\n  ensure if b then close end\n  end", (2, 1, 1)),
    "and": ("a.ok? and if b then 1 end", (3, 2, 1)),
    "or": ("a.ok? or if b then 1 end", (3, 2, 1)),
    "not": ("p(not if b then a end)", (2, 1, 1)),
    "when": ("case a\n  when if b then 1 end then 2\n  end", (3, 3, 2)),
    "if": ("if if b then a end then 1 end", (3, 3, 2)),
    "unless": ("unless if b then a end then 1 end", (3, 3, 2)),
}


@pytest.mark.parametrize("lead", sorted(LEAD_PROBES))
def test_a_structure_after_a_lead_word_opens_a_block(lead):
    body, counts = LEAD_PROBES[lead]

    assert _one(f"def go(a, b, xs)\n  {body}\nend\n") == counts


# A keyword after a dot names a method, `r.begin` (Range#begin), and opens no
# block: if 1, if 1, depth 1; do 0, if 1, depth 1.
MEMBER_IN_IF = "def go(r, a, b)\n  if a\n    s = r.begin\n  end\n  if b\n    2\n  end\nend\n"
MEMBER_IN_DO = "def go(rs, b)\n  rs.each do |r|\n    s = r.begin\n  end\n  if b\n    2\n  end\nend\n"


@pytest.mark.parametrize(("source", "counts"), [
    (MEMBER_IN_IF, (3, 2, 1)),
    (MEMBER_IN_DO, (2, 1, 1)),
], ids=["in-if", "in-do"])
def test_a_keyword_after_a_dot_names_a_method_and_opens_no_block(source, counts):
    assert _one(source) == counts


# Ruby has no goto statement: `goto` is a method name (Watir's `browser.goto url`), so a
# call to it adds no decision and no cognitive increment: 1, 0, 0.
GOTO_CALLS = "def open(browser, url)\n  browser.goto url\n  browser.goto(url)\n  goto(url)\nend\n"


def test_goto_is_a_method_name_and_adds_nothing():
    assert _one(GOTO_CALLS) == (1, 0, 0)


def test_def_self_x_is_its_own_row():
    assert list(_rows(SINGLETON)) == ["self.tick"]


def test_a_case_reads_ccn_per_arm_in_both_ccn_columns():
    """Ruling 4a: `case/when` keeps lizard's per-arm reading in ccn_mod too, as
    crapkit's Rust reader keeps it for match arms (rulings.tsv AO-RB-CASE-ARMS)."""
    (row,) = analyze_source("app/models/size.rb", CASE)

    assert (row.ccn_std, row.ccn_mod, row.ccn) == (3, 3, 3)


def test_a_rescue_clause_pays_like_a_catch_and_nests_its_body():
    """Cognitive 1 + 2 + 1 = 4 and depth 2. ccn 1 + rescue + if = 3: `ensure`
    runs on every path and counts nothing (AO-RB-ENSURE)."""
    assert _one(RESCUE) == (3, 4, 2)


# Code after a begin/rescue/end or a do/rescue/end block sits at the depth the
# block started at: its `end` closes the rescue body's level with the block's
# own. begin: rescue 1, the trailing if 1, depth 1. do: rescue 2 inside the do's
# level, the trailing if 1, depth 2. ccn: 1 + rescue + if.
AFTER_BEGIN_RESCUE = "def go(a); begin; read(a); rescue IOError; log(a); end; if a; 1; end; end\n"
AFTER_BEGIN_RESCUE_LINES = ("def go(a)\n  begin\n    read(a)\n  rescue IOError\n    log(a)\n"
                            "  end\n  if a\n    1\n  end\nend\n")
AFTER_DO_RESCUE = ("def go(xs)\n  xs.each do |x|\n    read(x)\n  rescue IOError\n    log(x)\n"
                   "  end\n  if xs\n    1\n  end\nend\n")


@pytest.mark.parametrize(("source", "counts"), [
    (AFTER_BEGIN_RESCUE, (3, 2, 1)),
    (AFTER_BEGIN_RESCUE_LINES, (3, 2, 1)),
    (AFTER_DO_RESCUE, (3, 3, 2)),
], ids=["begin-rescue-one-line", "begin-rescue", "do-rescue"])
def test_the_end_of_a_rescue_block_closes_its_rescue_level(source, counts):
    assert _one(source) == counts


# `ensure` right after a rescue body ends that body's level, so the ensure body
# sits at the block's own depth. begin: rescue 1, the ensure's if 1, depth 1.
# do: rescue 2, the ensure's if 2, depth 2. ccn: 1 + rescue + if.
ENSURE_AFTER_BEGIN_RESCUE = ("def go(a)\n  begin\n    read(a)\n  rescue IOError\n    log(a)\n"
                             "  ensure\n    if a\n      close\n    end\n  end\nend\n")
ENSURE_AFTER_DO_RESCUE = ("def go(xs)\n  xs.each do |x|\n    read(x)\n  rescue IOError\n"
                          "    log(x)\n  ensure\n    if x\n      close\n    end\n  end\nend\n")


@pytest.mark.parametrize(("source", "counts"), [
    (ENSURE_AFTER_BEGIN_RESCUE, (3, 2, 1)),
    (ENSURE_AFTER_DO_RESCUE, (3, 4, 2)),
], ids=["begin-rescue-ensure", "do-rescue-ensure"])
def test_ensure_closes_the_rescue_body_before_it(source, counts):
    assert _one(source) == counts


# `else` right after a rescue body ends that body's level too, so the else body
# sits at the block's own depth. begin: rescue 1, else 1, the else's if 1, depth 1.
# do: rescue 2, else 1, the else's if 2, depth 2. ccn: 1 + rescue + if.
ELSE_AFTER_BEGIN_RESCUE = ("def go(a)\n  begin\n    read(a)\n  rescue IOError\n    log(a)\n"
                           "  else\n    if a\n      1\n    end\n  end\nend\n")
ELSE_AFTER_DO_RESCUE = ("def go(xs)\n  xs.each do |x|\n    read(x)\n  rescue IOError\n    log(x)\n"
                        "  else\n    if x\n      1\n    end\n  end\nend\n")


@pytest.mark.parametrize(("source", "counts"), [
    (ELSE_AFTER_BEGIN_RESCUE, (3, 3, 1)),
    (ELSE_AFTER_DO_RESCUE, (3, 5, 2)),
], ids=["begin-rescue-else", "do-rescue-else"])
def test_else_closes_the_rescue_body_before_it(source, counts):
    assert _one(source) == counts


# lizard ends each method at the `end` of its `x = if` block (AO-RB-ASSIGN-IF), so
# the method's own `end` and m2's method-level rescue reach the block rule with
# only the method body open. That `end` closes nothing, and both methods keep
# their rows: 1 + if in ccn, the if 1 in cognitive, depth 1.
ASSIGN_IF_THEN_METHOD_RESCUE = ("def m1(k)\n  x = if k\n    2\n  end\n  k\nend\n\n"
                                "def m2(k)\n  x = if k\n    2\n  end\n  k\nrescue IOError\n  0\nend\n")


def test_an_end_after_a_method_lizard_ended_early_closes_nothing():
    assert _rows(ASSIGN_IF_THEN_METHOD_RESCUE) == {"m1": (2, 1, 1), "m2": (2, 1, 1)}


# A case holds its method open to the method's own `end`, so m2's method-level
# rescue is m2's: 1 + when + rescue in ccn, case 1 and rescue 1 in cognitive.
CASE_THEN_METHOD_RESCUE = ("def m1(k)\n  case k\n  when 1 then 2\n  end\n  k\nend\n\n"
                           "def m2(k)\n  case k\n  when 1 then 2\n  end\n  k\nrescue IOError\n  0\nend\n")


def test_a_case_holds_its_method_open_to_the_method_s_own_end():
    assert _rows(CASE_THEN_METHOD_RESCUE) == {"m1": (2, 1, 1), "m2": (3, 2, 1)}


# Modifiers, each +1 and the current nesting, no block: if, unless, until.
MODIFIERS = ("def trim(a, b)\n  return 0 if a.nil?\n  return 1 unless b\n"
             "  a -= 1 until a < 9\n  a\nend\n")


def test_modifier_if_unless_and_until_each_pay_one_and_open_nothing():
    _, cognitive, nesting = _one(MODIFIERS)

    assert (cognitive, nesting) == (3, 0)


def test_modifier_if_and_until_each_add_one_to_ccn():
    without_unless = MODIFIERS.replace("  return 1 unless b\n", "")

    assert _one(without_unless)[0] == 3


def test_modifier_unless_adds_one_to_ccn():
    """AO-RB-UNLESS, fixed by lizardruby."""
    assert _one(MODIFIERS)[0] == 4


# A modifier inside a loop pays the loop's nesting and leaves the depth as it
# was: while 1, modifier if 2, then an if at method level 1, not 2.
DRAIN = ("def drain(q)\n  while q.any?\n    q.pop if q.last.nil?\n    q.shift\n  end\n"
         "  if q.empty?\n    return 0\n  end\n  1\nend\n")


def test_a_modifier_in_a_loop_leaves_the_depth_after_it_unchanged():
    assert _one(DRAIN) == (4, 4, 1)


# The token before a modifier ends an expression: its last character is a letter,
# a digit, `_`, a closing bracket or quote, or a method name's `?` or `!`. The
# modifier pays 1 and opens nothing, so the if after it pays 1 at depth 1.
AFTER_AN_EXPRESSION = "def go(x, y)\n  {expr} if y\n  if x\n    2\n  end\nend\n"


@pytest.mark.parametrize("expr", [
    "return x", "return x_", "puts(x)", "puts x[0]", "h = {}", 'return "none"',
    "return 'none'", "`ls`", "return x.valid?", "x.save!",
], ids=["word", "underscore", "paren", "bracket", "brace", "dquote", "squote", "backtick",
        "question", "bang"])
def test_a_modifier_after_each_way_an_expression_ends_opens_no_block(expr):
    assert _one(AFTER_AN_EXPRESSION.format(expr=expr)) == (3, 2, 1)


# A modifier rescue pays 1 and the nesting it sits in, and opens nothing: in a
# do block 1 + 1 = 2; in an if, if 1 and rescue 1 + 1 = 3; depth 1 both.
RESCUE_MODIFIER_IN_DO = "def go(xs)\n  xs.each do |x|\n    Integer(x) rescue 0\n  end\nend\n"
RESCUE_MODIFIER_IN_IF = "def go(x)\n  if x\n    Integer(x) rescue 0\n  end\nend\n"


@pytest.mark.parametrize(("source", "counts"), [
    (RESCUE_MODIFIER_IN_DO, (2, 2, 1)),
    (RESCUE_MODIFIER_IN_IF, (3, 3, 1)),
], ids=["in-do", "in-if"])
def test_a_modifier_rescue_pays_the_nesting_it_sits_in(source, counts):
    assert _one(source) == counts


# Ruby has no labels: the word after `break` is the value it hands out, so the
# jump pays nothing. The do block holds a level, and each modifier if pays 2.
BREAK_VALUE = ("def first_big(xs)\n  xs.each do |x|\n    next if x < 0\n"
               "    break x if x > 9\n  end\nend\n")


def test_a_break_with_a_value_pays_nothing():
    assert _one(BREAK_VALUE) == (3, 4, 1)


# --- endless methods, read by lizardruby (AO-RB-ENDLESS-TOP, AO-RB-ENDLESS-CLASS) -------

def test_an_endless_def_outside_a_class_is_its_own_row():
    """1 + the ternary: ccn 2; the ternary pays 1 at depth 1."""
    assert _rows("def sign(x) = x > 0 ? 1 : 0\n") == {"sign": (2, 1, 1)}


def test_an_endless_def_in_a_class_spans_its_own_line():
    source = (PROBES / "rb" / "gap_endless_class.rb").read_text(encoding="utf-8")
    spans = {r.long_name.split(" ")[0]: (r.start, r.end)
             for r in analyze_source("app/models/gauge.rb", source)}

    assert spans == {"sign": (5, 5), "after": (7, 9)}


# --- named limits: crapkit's reading today, pinned until a correction lands ------------


def test_define_method_at_class_level_lands_in_no_row():
    """AO-RB-DEFINE-METHOD: lizard reads a method only from `def`."""
    source = ("class Flags\n  define_method(:on?) do\n    if @state\n      true\n"
              "    end\n  end\n\n  def off?\n    !on?\n  end\nend\n")

    assert list(_rows(source)) == ["off?"]


def _spans(name: str) -> dict[str, tuple[int, int, int]]:
    """{method name: (start, end, ccn_std)} for one rb probe file."""
    source = (PROBES / "rb" / name).read_text(encoding="utf-8")
    return {r.long_name.split(" ")[0]: (r.start, r.end, r.ccn_std)
            for r in analyze_source(f"app/models/{name}", source)}


def test_a_modifier_in_a_one_line_block_outside_a_class_lands_in_no_row():
    """LZ-RB-BLOCK-MODIFIER: `xs.each { |x| puts x if x }` and its do form."""
    assert _spans("gap_block_modifier_top.rb") == {}


def test_a_modifier_in_a_one_line_block_in_a_class_spans_to_the_class_end():
    """LZ-RB-BLOCK-MODIFIER: braced and blocked end at lines 7 and 17 by hand."""
    assert _spans("gap_block_modifier.rb") == {
        "braced": (5, 12, 2), "after_braced": (9, 11, 1),
        "blocked": (15, 22, 2), "after_blocked": (19, 21, 1)}


def test_an_assigned_if_and_a_member_named_end_end_the_method_early():
    """LZ-RB-ASSIGN-IF: chosen ends at its `x = if a` block's end, line 9, so the
    later if counts toward no row: ccn 2 where the hand count is 3. LZ-RB-MEMBER-END:
    upper ends at `s = r.end`, line 16: ccn 1 where the hand count is 2."""
    assert _spans("gaps_spans.rb") == {"chosen": (4, 9, 2), "upper": (15, 16, 1)}


# --- check 1: crapkit against every hand value of mission-2-04's grammar probes ---------

# The ccn rows where crapkit still reads another value, named in rulings.tsv: two
# methods lizard's state machine ends before a later decision. The other span gaps
# move no ccn row crapkit measures, and are not checked here.
LIZARD_CCN_GAPS = {"LZ-RB-ASSIGN-IF", "LZ-RB-MEMBER-END"}


def _oracle_rows() -> list[dict]:
    with (PROBES / "rb" / "oracle.tsv").open(encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh, delimiter="\t"))


def _measured() -> dict[tuple[str, str], object]:
    found = {}
    for path in sorted((PROBES / "rb").glob("*.rb")):
        for r in analyze_source(f"probes/{path.name}", path.read_text(encoding="utf-8")):
            found[(path.name, r.long_name.split(" ")[0])] = r
    return found


@pytest.mark.parametrize("metric", ["cognitive", "nesting", "ccn_std"])
def test_crapkit_reads_every_hand_value_the_grammar_probes_record(metric):
    measured = _measured()
    rows = [row for row in _oracle_rows() if row["metric"] == metric
            and (row["file"], row["function"]) in measured and row["gap"] not in LIZARD_CCN_GAPS]

    assert len(rows) > 15
    assert [(row["id"], getattr(measured[(row["file"], row["function"])], metric))
            for row in rows if str(getattr(measured[(row["file"], row["function"])], metric))
            != row["expected"]] == []


def test_ccn_mod_equals_ccn_std_on_every_ruby_row():
    assert [key for key, r in _measured().items() if r.ccn_mod != r.ccn_std] == []


# --- the equivalence shape against Python ----------------------------------------------

COLUMNS = ("ccn_std", "ccn_mod", "ccn", "params", "cognitive", "nesting")


def _shape_columns(name: str) -> dict[str, tuple]:
    path = PROBES / name
    return {r.long_name.split("(")[0].split(" ")[0]: tuple(getattr(r, c) for c in COLUMNS)
            for r in analyze_source(name, path.read_text(encoding="utf-8"))}


def test_every_column_of_the_equivalence_shape_equals_python_s_reading():
    """nloc and the spans differ by the `end` lines Ruby writes and Python does
    not (rulings.tsv AO-RB-END-LINES); every other column agrees."""
    assert _shape_columns("rb/equivalence.rb") == _shape_columns("py/equivalence.py")


# --- check 3: metamorphic --------------------------------------------------------------

BODIES = {
    "flat": "x = 1\n",
    "if": "if a\n  x = 1\nend\n",
    "loop-if": "while a\n  if b\n    x = 1\n  end\nend\n",
    "modifier": "x = 1 if a\n",
    "do-if": "xs.each do |v|\n  if v\n    x = 1\n  end\nend\n",
    "rescue": "begin\n  x = 1\nrescue IOError\n  if b\n    x = 2\n  end\nend\n",
    "case": "case a\nwhen 1 then x = 1\nelse x = 2\nend\n",
    "rescue-modifier": "x = Integer(a) rescue 0\n",
}
# Structures inside each body that pay a nesting increment.
NESTED_PAYERS = {"flat": 0, "if": 1, "loop-if": 2, "modifier": 1, "do-if": 1, "rescue": 2, "case": 1,
                 "rescue-modifier": 1}


def _method(body: str) -> str:
    return "def m(a, b, xs)\n" + "".join(f"  {line}\n" for line in body.splitlines()) + "end\n"


def _wrapped(body: str) -> str:
    return "if b\n" + "".join(f"  {line}\n" for line in body.splitlines()) + "end\n"


@pytest.mark.parametrize("kind", sorted(BODIES))
def test_wrapping_a_body_in_one_more_if(kind):
    """Cognitive rises by 1 plus each structure inside that pays nesting, the
    depth by 1, and ccn by exactly 1."""
    ccn, cognitive, nesting = _one(_method(BODIES[kind]))
    wrapped = _one(_method(_wrapped(BODIES[kind])))

    assert wrapped == (ccn + 1, cognitive + 1 + NESTED_PAYERS[kind], nesting + 1)
