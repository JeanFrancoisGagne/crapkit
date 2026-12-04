"""crapkit's Ruby reader: endless methods, `unless`, `ensure`, `case ... in` arms,
and the blocks lizard closed early.

Each shape is read through `analyze.analyze_source`, the seam every command
measures through. Hand counts follow NIST SP 500-235 sec. 4.1 (1 + binary
decisions, a `when` or `in` arm each, its else excluded) and the Ruby reference
(doc/syntax/methods.rdoc) for spans. The last section pins stock lizard 1.24.0
on the same shapes: when upstream fixes one, its pin fails, and that correction
retires from lizardruby.
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

import lizard
import lizard_languages
import pytest

from crapkit import lizardruby
from crapkit.analyze import analyze_source
from crapkit.cli import main
from crapkit.lizardruby import CorrectedRubyReader

from cli_inproc_repo import commit_all, git

PROBES = Path(__file__).resolve().parents[1] / "accuracy" / "analysis_oracles" / "probes"


def _probe(name: str) -> str:
    return (PROBES / "rb" / name).read_text(encoding="utf-8")


def _rows(source: str, path: str = "app/models/probe.rb") -> dict[str, tuple]:
    """Each row by bare name: (start, end, ccn_std)."""
    return {record.long_name.split(" ")[0]: (record.start, record.end, record.ccn_std)
            for record in analyze_source(path, source, note=False)}


# --- registration --------------------------------------------------------------------

@pytest.mark.parametrize("suffix", [".rb", ".RB"])
def test_ruby_suffixes_resolve_to_the_corrected_reader(suffix):
    assert lizard.get_reader_for(f"probe{suffix}") is CorrectedRubyReader


def test_register_raises_when_lizard_resolves_something_else(monkeypatch):
    monkeypatch.setattr(lizard_languages, "RubyReader", lizard_languages.RubyReader)
    monkeypatch.setattr(lizardruby.lizard, "get_reader_for", lambda _: lizardruby._StockRubyReader)

    with pytest.raises(RuntimeError, match="resolves '.rb' to RubyReader"):
        lizardruby.register()


# --- endless methods -------------------------------------------------------------------

SIGN = "def sign(x) = x > 0 ? 1 : (x < 0 ? -1 : 0)\n"
LAST_AFTER_BLOCK = "def size(n)\n  n + 1\nend\n\ndef sign(x) = x > 0 ? 1 : 0\n"


def test_an_endless_method_alone_is_one_row_at_ccn_3():
    assert _rows(SIGN) == {"sign": (1, 1, 3)}


def test_an_endless_method_last_in_a_file_after_a_block_method_is_its_own_row():
    assert _rows(LAST_AFTER_BLOCK) == {"size": (1, 3, 1), "sign": (5, 5, 2)}


def test_an_endless_method_in_a_class_ends_on_its_own_line():
    assert _rows(_probe("gap_endless_class.rb")) == {"sign": (5, 5, 2), "after": (7, 9, 1)}


def test_the_top_level_probe_reads_its_hand_row():
    assert _rows(_probe("gap_endless_top.rb")) == {"sign": (3, 3, 2)}


SINGLETONS = ("class Clock\n  def self.now = Time.now\n"
              "  def self.tick(n) = n > 0 ? n : 0\nend\n")
MULTI_LINE = ("def label(n) =\n  if n > 10 then 'big'\n  elsif n > 0 then 'small'\n"
              "  else 'none'\n  end\ndef after = 1\n")
CHAINED = "def total(xs) = xs\n  .select { |x| x > 0 }\n  .sum\ndef after = 1\n"
OPERATOR_AT_LINE_END = "def both(a, b) = a &&\n  b\ndef after = 1\n"
KEYWORD_AT_LINE_END = "def both(a, b) = a and\n  b\ndef after = 1\n"
PREDICATE_END = "def blank?(s) = s.empty?\ndef after = 1\n"
INTERP_TWO = 'def greet(x, y) = "#{x ? 1 : 0} #{y ? 2 : 3}"\n'
INTERP_PLUS = 'def greet(x, y) = "hi #{x ? 1 : 0}" + (y ? "!" : "")\n'
INTERP_MULTILINE = 'def greet(x) = "hi #{\n  x > 0 ? 1 : 0\n}"\ndef after = 1\n'
INTERP_MODIFIER = 'def greet(x, y) = "hi #{x}" if y\ndef after = 1\n'
BEGIN_NESTED_IF = ("def f(x) = begin\n  y = x + 1\n  if y > 0\n    y\n  end\n"
                   "  y * 2 if y > 10\nend\n")
DO_NESTED_IF = ("def f(xs) = xs.map do |v|\n  y = v + 1\n  if y > 0\n    y\n  end\n"
                "  y * 2 if y > 10\nend\n")
RESCUE_NESTED_IF = ("def load(x) = begin\n  read(x)\nrescue IOError\n  if x\n"
                    "    1\n  end\nend\ndef after = 1\n")
BEGIN_NESTED_CASE = ("def f(x) = begin\n  y = x + 1\n  case y\n  when 1 then 1\n"
                     "  end\n  y * 2 unless y > 10\nend\ndef after = 1\n")
DOT_KEYWORD_CLASS = ("class Span\n  def lo(r) = r.begin\n  def after(x)\n"
                     "    x ? 1 : 0\n  end\nend\n")
DOT_KEYWORD_TOP = "def lo(r) = r.begin\ndef after(x) = x ? 1 : 0\n"
SAFE_DOT_KEYWORD = "def lo(r) = r&.begin\ndef after(x) = x ? 1 : 0\n"
DOT_KEYWORD_MODIFIER = "def lo(r, x) = r.begin if x\ndef after = 1\n"
PERCENT_ANGLE_W = "def f = %w<a b>\ndef g(x) = x ? 1 : 0\n"
PERCENT_ANGLE_Q = "def f = %q<hello>\ndef g(x) = x ? 1 : 0\n"
PERCENT_ANGLE_R = "def f = %r<foo|bar>\ndef g(x) = x ? 1 : 0\n"
MODULO_AT_LINE_END = "def f(x) = x %\n  2\ndef g = 1\n"
REGEX_AFTER_SPACE = ("def valid?(s) = s =~ /\\A\\w+\\z/\ndef check(x)\n"
                     "  if x > 0\n    1\n  end\nend\n")
REGEX_IN_PARENS = ("def email_ok?(s) = s.match?(/\\A[^@]+@[^@]+\\z/i)\n"
                   "def active? = @active\ndef promote(x)\n"
                   "  if x > 0\n    1\n  end\nend\n")
REGEX_AFTER_EQUALS = "def f=/a|b/\ndef g(x)\n  if x\n    1\n  end\nend\n"
REGEX_IN_CLASS = ("class User\n  def valid?(s) = s =~ /\\A\\w+\\z/\n"
                  "  def email_ok?(s) = s.match?(/\\A[^@]+@[^@]+\\z/i)\n"
                  "  def promote(x)\n    if x > 0\n      1\n    end\n  end\nend\n")
REGEX_SPACE_AND_HASH = "def f(s) = s.match?(/foo # bar/)\ndef g(x) = x ? 1 : 0\n"
REGEX_ESCAPED_SLASH = "def f(s) = s =~ /a\\/b/\ndef g(x) = x ? 1 : 0\n"
REGEX_DECISION_TOKENS = "def f(s) = s =~ /a?b||c/\ndef g = 1\n"
REGEX_EMPTY = "def f(s) = s.match?(//)\ndef g(x) = x ? 1 : 0\n"
REGEX_TERNARY = "def f(x) = x ? /a/ : /b/\ndef g = 1\n"
REGEX_INTERP = 'def f(s) = "#{s =~ /a}/}"\ndef g(x) = x ? 1 : 0\n'
DIV_TWO = "def f(a, b, c) = a / b / c\ndef g = 1\n"
DIV_AT_LINE_END = "def f(a, b) = a /\n  b\ndef g = 1\n"
DIV_AFTER_DOT_KEYWORD = "def f(r) = r.begin / 2\ndef g = 1\n"
DIV_METHOD_NAME = "def /(s) = @x / s\ndef g(x) = x ? 1 : 0\n"
DIV_SYMBOL = "def f(xs) = xs.reduce(:/)\ndef g(x) = x ? 1 : 0\n"
DIV_ASSIGN = "def f(x) = x /= 2\ndef g = 1\n"
UNCLOSED_SLASH_IN_DOC = "=begin\n= /\n=end\ndef f(s) = s =~ /ok/ # done\ndef g = 1\n"


@pytest.mark.parametrize(("source", "rows"), [
    ("def one = 1\n", {"one": (1, 1, 1)}),
    ("def parse(s) = Integer(s) rescue 0\n", {"parse": (1, 1, 2)}),
    (SINGLETONS, {"self.now": (2, 2, 1), "self.tick": (3, 3, 2)}),
    (MULTI_LINE, {"label": (1, 5, 3), "after": (6, 6, 1)}),
    (CHAINED, {"total": (1, 3, 1), "after": (4, 4, 1)}),
    (OPERATOR_AT_LINE_END, {"both": (1, 2, 2), "after": (3, 3, 1)}),
    (KEYWORD_AT_LINE_END, {"both": (1, 2, 2), "after": (3, 3, 1)}),
    (PREDICATE_END, {"blank?": (1, 1, 1), "after": (2, 2, 1)}),
    ("class A; def f = 1; def g(x) = x ? 1 : 2; end\n", {"f": (1, 1, 1), "g": (1, 1, 2)}),
    (INTERP_TWO, {"greet": (1, 1, 3)}),
    (INTERP_PLUS, {"greet": (1, 1, 3)}),
    (INTERP_MULTILINE, {"greet": (1, 3, 2), "after": (4, 4, 1)}),
    (INTERP_MODIFIER, {"greet": (1, 1, 2), "after": (2, 2, 1)}),
    (BEGIN_NESTED_IF, {"f": (1, 7, 3)}),
    (DO_NESTED_IF, {"f": (1, 7, 3)}),
    (RESCUE_NESTED_IF, {"load": (1, 7, 3), "after": (8, 8, 1)}),
    (BEGIN_NESTED_CASE, {"f": (1, 7, 3), "after": (8, 8, 1)}),
    (DOT_KEYWORD_CLASS, {"lo": (2, 2, 1), "after": (3, 5, 2)}),
    (DOT_KEYWORD_TOP, {"lo": (1, 1, 1), "after": (2, 2, 2)}),
    (SAFE_DOT_KEYWORD, {"lo": (1, 1, 1), "after": (2, 2, 2)}),
    (DOT_KEYWORD_MODIFIER, {"lo": (1, 1, 2), "after": (2, 2, 1)}),
    (PERCENT_ANGLE_W, {"f": (1, 1, 1), "g": (2, 2, 2)}),
    (PERCENT_ANGLE_Q, {"f": (1, 1, 1), "g": (2, 2, 2)}),
    (PERCENT_ANGLE_R, {"f": (1, 1, 1), "g": (2, 2, 2)}),
    (MODULO_AT_LINE_END, {"f": (1, 2, 1), "g": (3, 3, 1)}),
    (REGEX_AFTER_SPACE, {"valid?": (1, 1, 1), "check": (2, 6, 2)}),
    (REGEX_IN_PARENS, {"email_ok?": (1, 1, 1), "active?": (2, 2, 1), "promote": (3, 7, 2)}),
    (REGEX_AFTER_EQUALS, {"f": (1, 1, 1), "g": (2, 6, 2)}),
    (REGEX_IN_CLASS, {"valid?": (2, 2, 1), "email_ok?": (3, 3, 1), "promote": (4, 8, 2)}),
    (REGEX_SPACE_AND_HASH, {"f": (1, 1, 1), "g": (2, 2, 2)}),
    (REGEX_ESCAPED_SLASH, {"f": (1, 1, 1), "g": (2, 2, 2)}),
    (REGEX_DECISION_TOKENS, {"f": (1, 1, 1), "g": (2, 2, 1)}),
    (REGEX_EMPTY, {"f": (1, 1, 1), "g": (2, 2, 2)}),
    (REGEX_TERNARY, {"f": (1, 1, 2), "g": (2, 2, 1)}),
    (REGEX_INTERP, {"f": (1, 1, 1), "g": (2, 2, 2)}),
    (DIV_TWO, {"f": (1, 1, 1), "g": (2, 2, 1)}),
    (DIV_AT_LINE_END, {"f": (1, 2, 1), "g": (3, 3, 1)}),
    (DIV_AFTER_DOT_KEYWORD, {"f": (1, 1, 1), "g": (2, 2, 1)}),
    (DIV_METHOD_NAME, {"/": (1, 1, 1), "g": (2, 2, 2)}),
    (DIV_SYMBOL, {"f": (1, 1, 1), "g": (2, 2, 2)}),
    (DIV_ASSIGN, {"f": (1, 1, 1), "g": (2, 2, 1)}),
    (UNCLOSED_SLASH_IN_DOC, {"f": (4, 4, 1), "g": (5, 5, 1)}),
], ids=["no-parameters", "rescue-modifier", "singleton", "multi-line-if", "leading-dot",
        "trailing-operator", "trailing-keyword", "predicate-call", "semicolons",
        "interp-two", "interp-plus", "interp-multiline", "interp-modifier",
        "begin-nested-if", "do-nested-if", "rescue-nested-if", "begin-nested-case",
        "dot-keyword-class", "dot-keyword-top", "safe-dot-keyword", "dot-keyword-modifier",
        "percent-angle-w", "percent-angle-q", "percent-angle-r", "trailing-modulo",
        "regex-after-space", "regex-in-parens", "regex-after-equals", "regex-in-class",
        "regex-space-and-hash", "regex-escaped-slash", "regex-decision-tokens", "regex-empty",
        "regex-ternary", "regex-interp", "div-two", "div-at-line-end", "div-after-dot-keyword",
        "div-method-name", "div-symbol", "div-assign", "unclosed-slash-in-doc"])
def test_each_endless_shape_reads_its_hand_row(source, rows):
    assert _rows(source) == rows


def test_a_setter_keeps_its_block_body():
    source = "class Box\n  def size=(v)\n    @size = v if v\n  end\nend\n"

    assert _rows(source) == {"size": (2, 4, 2)}


@pytest.mark.parametrize("expr", ["x > 0 ? 1 : 0", "x && y || z", "Integer(x) rescue 0",
                                  "x.nil? ? 0 : (y ? 1 : 2)"])
def test_rewriting_a_block_method_as_an_endless_one_keeps_its_ccn(expr):
    block = f"def f(x, y, z)\n  {expr}\nend\n"
    endless = f"def f(x, y, z) = {expr}\n"

    assert _rows(endless)["f"][2] == _rows(block)["f"][2]


# --- decisions and blocks ----------------------------------------------------------------

def test_unless_counts_as_a_block_and_as_a_modifier():
    rows = _rows(_probe("gaps_shapes.rb"))

    assert (rows["negated"][2], rows["trailing"][2]) == (3, 5)


def test_each_in_arm_of_a_pattern_match_counts_one():
    assert _rows(_probe("gaps_shapes.rb"))["matched"] == (23, 29, 3)


def test_a_for_loop_s_in_counts_nothing():
    assert _rows("def go(xs)\n  for x in xs\n    p x\n  end\nend\n") == {"go": (1, 5, 2)}


def test_ensure_counts_nothing():
    source = ("def load(path)\n  begin\n    read(path)\n  rescue IOError\n    retry\n"
              "  ensure\n    close\n  end\nend\n")

    assert _rows(source) == {"load": (1, 9, 2)}


def test_a_case_and_an_until_block_hold_the_method_open_to_its_own_end():
    rows = _rows(_probe("gaps_shapes.rb"))

    assert (rows["until_loop"], _rows(_probe("kinds.rb"))["cases"]) == ((16, 21, 2), (33, 39, 3))


LOOP_THEN_IF = ("def drain(q)\n  {header}\n    if q.last\n      q.pop\n    end\n  end\n"
                "  if q.empty?\n    0\n  end\nend\n")


@pytest.mark.parametrize("header", ["while q.any?", "until q.empty?", "for y in q"])
def test_a_block_on_the_line_after_a_loop_header_holds_the_method_open(header):
    assert _rows(LOOP_THEN_IF.format(header=header)) == {"drain": (1, 10, 4)}


def test_the_mixed_end_blocks_probe_ends_on_its_own_end():
    assert _rows(_probe("gap_end_blocks.rb"))["mixed"][:2] == (17, 30)


# The gaps lizardruby corrects in ccn_std; every other probe row reads as lizard.
CORRECTED_CCN = {"LZ-RB-UNLESS", "LZ-RB-CASE-IN", "LZ-RB-ENDLESS-TOP"}


def _stock_ccn_rows() -> list[tuple]:
    """(file, function, stock lizard's ccn_std) for each ccn_std row of
    probes/rb/oracle.tsv outside the corrected shapes."""
    with (PROBES / "rb" / "oracle.tsv").open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle, delimiter="\t"))
    return [(row["file"], row["function"], row["lizard"]) for row in rows
            if row["metric"] == "ccn_std" and row["gap"] not in CORRECTED_CCN]


def test_every_probe_outside_the_corrected_shapes_reads_stock_lizard_s_ccn():
    """oracle.tsv names `def self.build` as `build`, the name the grammar gives."""
    expected = _stock_ccn_rows()
    measured = {name: {fn.split(".")[-1]: str(row[2]) for fn, row in _rows(_probe(name)).items()}
                for name in {file for file, _, _ in expected}}

    assert len(expected) > 15
    assert [(file, fn, ccn) for file, fn, ccn in expected
            if measured[file].get(fn, "missing") != ccn] == []


# --- the walkthrough: a Ruby 3 model written with endless methods ---------------------------

RB_TOML = ('[crapkit]\ntarget = 6\n\n[[scope]]\nname = "app"\npaths = ["app"]\n'
           'languages = ["ruby"]\ncoverage_optional = true\n')
# grade's chained ternaries hold six decisions (ccn 7, over target).
GRADE_RB = ("class Score\n  def grade(s) = s > 90 ? 'A' : s > 80 ? 'B' : s > 70 ? 'C' :\n"
            "    s > 60 ? 'D' : s > 50 ? 'E' : s > 40 ? 'F' : 'G'\n\n"
            "  def passed?(s) = s > 50\nend\n")


def test_next_item_names_an_endless_method(tmp_path, capsys):
    """Before the correction, grade had no row and next-item had nothing to name."""
    repo = tmp_path / "repo"
    for rel, text in {"crapkit.toml": RB_TOML, ".gitignore": ".crapkit/\n",
                      "app/models/score.rb": GRADE_RB}.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text, encoding="utf-8", newline="\n")
    git(repo, "init", "-q")
    commit_all(repo, "init")
    assert main(["coverage", "--repo", str(repo)]) == 0
    capsys.readouterr()

    assert main(["next-item", "--repo", str(repo)]) == 0
    item = json.loads(capsys.readouterr().out)["item"]

    assert (item["function"].split(" ")[0], item["ccn"]) == ("grade", 7)


# --- stock lizard 1.24.0 on the corrected shapes -------------------------------------------

RETIRE = "stock lizard reads this shape now: retire its correction from lizardruby"


@pytest.fixture
def stock(monkeypatch):
    """Stock lizard's rows: lizard's own RubyReader, no crapkit extension."""
    monkeypatch.setattr(lizard_languages, "RubyReader", lizardruby._StockRubyReader)

    def rows(source: str) -> list[tuple]:
        info = lizard.analyze_file.analyze_source_code("app/models/probe.rb", source)
        return [(fn.name, fn.start_line, fn.end_line, fn.cyclomatic_complexity)
                for fn in info.function_list]
    return rows


def test_stock_lizard_still_lists_no_endless_method(stock):
    assert (stock(SIGN), stock(LAST_AFTER_BLOCK)) == ([], [("size", 1, 3, 1)]), RETIRE


def test_stock_lizard_still_runs_an_endless_method_on_to_its_class_s_end(stock):
    assert stock(_probe("gap_endless_class.rb")) == [("after", 7, 9, 1), ("sign", 5, 10, 2)], RETIRE


def test_stock_lizard_still_counts_no_unless_and_no_in_arm(stock):
    rows = {name: ccn for name, _, _, ccn in stock(_probe("gaps_shapes.rb"))}

    assert (rows["negated"], rows["matched"], rows["trailing"]) == (1, 1, 4), RETIRE


def test_stock_lizard_still_counts_ensure(stock):
    source = ("def load(path)\n  begin\n    read(path)\n  rescue IOError\n    retry\n"
              "  ensure\n    close\n  end\nend\n")

    assert stock(source) == [("load", 1, 9, 3)], RETIRE


def test_stock_lizard_still_ends_a_method_at_its_case_until_or_loop_body_block(stock):
    until_loop = [row for row in stock(_probe("gaps_shapes.rb")) if row[0] == "until_loop"]
    drains = [stock(LOOP_THEN_IF.format(header=h)) for h in ("while q.any?", "for y in q")]

    assert until_loop == [("until_loop", 16, 19, 2)], RETIRE
    assert drains == [[("drain", 1, 6, 3)], [("drain", 1, 6, 3)]], RETIRE
