"""Lua enters the file universe as a cc-only language, opt-in per scope.

A scope lists `lua` in its `languages` and its `.lua` files score cc-only. lizard's
LuaReader finds the functions and counts ccn; crapkit's cognitive pass reads the
blocks, which close with `end` or `until` (lizardcognitive._lua_keywords). Each
expected value below is a hand count: ccn from NIST SP 500-235 sec. 4.1, cognitive
and nesting from Sonar's Cognitive Complexity v1.7.
"""
import csv
from pathlib import Path

import pytest

from crapkit import analyze, mutate
from crapkit.analyze import analyze_source
from crapkit.config import Config, Scope, load_config_text
from crapkit.doctor import unlisted_language_files
from crapkit.keys import key_name
from crapkit.universe import scan_files

PROBES = Path(__file__).resolve().parents[1] / "accuracy" / "analysis_oracles" / "probes"

LUA_SCOPE = Scope(name="plugin", paths=("lua",), languages=("lua",))


def _rows(source: str) -> dict[str, tuple[int, int, int]]:
    """{function name: (ccn_std, cognitive, nesting)} for a Lua source."""
    return {r.long_name.split(" ")[0]: (r.ccn_std, r.cognitive, r.nesting)
            for r in analyze_source("lua/probe/init.lua", source)}


def _one(source: str) -> tuple[int, int, int]:
    (row,) = _rows(source).values()
    return row


# --- the config seam, the file universe and doctor -----------------------------------

def test_a_scope_can_declare_lua():
    cfg = load_config_text('[[scope]]\nname = "plugin"\npaths = ["lua"]\n'
                           'languages = ["lua"]\ncoverage_optional = true\n')

    assert cfg.scopes[0].languages == ("lua",)
    assert cfg.coverage_optional_scopes == frozenset({"plugin"})


def test_lua_files_join_a_lua_scope_and_stay_out_of_a_python_one():
    files = ["lua/probe/init.lua", "lua/probe/README.md", "lua/tools/sync.py"]
    python = Scope(name="plugin", paths=("lua",), languages=("python",))

    assert scan_files(files, Config(scopes=(LUA_SCOPE,))).by_scope == {
        "plugin": ["lua/probe/init.lua"]}
    assert scan_files(files, Config(scopes=(python,))).by_scope == {
        "plugin": ["lua/tools/sync.py"]}


def test_doctor_names_lua_files_no_scope_lists():
    python = Scope(name="plugin", paths=("lua",), languages=("python",))

    (finding,) = unlisted_language_files(["lua/probe/init.lua", "lua/tools/sync.py"],
                                         Config(scopes=(python,)))

    assert finding.level == "WARN"
    assert ".lua 1 (lua/probe/init.lua)" in finding.text
    assert "add lua to a scope's languages" in finding.text
    assert unlisted_language_files(["lua/probe/init.lua"], Config(scopes=(LUA_SCOPE,))) == ()


def test_lua_enters_at_the_shared_first_number_and_moves_no_other():
    others = {language: number for language, number in analyze.ANALYSIS_VERSIONS.items()
              if language != "lua"}

    assert analyze.ANALYSIS_VERSIONS["lua"] == analyze.FIRST_ANALYSIS_VERSION
    assert set(others.values()) == {analyze.FIRST_ANALYSIS_VERSION}
    assert analyze.analysis_version_of("lua/probe/Init.LUA") == (("lua", 13),)


def test_crapkit_mutate_refuses_lua_by_name():
    language = mutate.mutation_language("lua/probe/init.lua")

    assert language == "lua"
    assert "Lua" in mutate.refusal(language)
    assert "~=" in mutate.refusal(language)


# --- the end-closed block rule --------------------------------------------------------

# Two nested ifs, then a while holding an if: ccn 1 + 4 = 5; cognitive
# 1 + 2 + 1 + 2 = 6; the deepest structure sits in 1 other, depth 2.
NESTED = """local function probe(a, b, c)
  if a then
    if b then
      print(1)
    end
  end
  while c do
    if b then
      print(2)
    end
  end
end
"""


def test_the_nested_probe_reads_the_hand_counts():
    assert _one(NESTED) == (5, 6, 2)


# `function M.bar()`: lizard names it `M.bar`, and its if pays 1.
DOT_FORM = "local M = {}\nfunction M.bar(x)\n  if x then\n    return 1\n  end\n  return 0\nend\n"

# `repeat ... until`: repeat pays 1 and holds a level until `until`; the if in it
# pays 2. ccn: 1 + if + until.
REPEAT = ("local function drain(q)\n  repeat\n    if q.head then\n      q.head = nil\n"
          "    end\n  until q.empty\n  return q\nend\n")

# `elseif` pays a flat 1 at any depth: while 1, if 2, elseif 1, else 1; `break`
# takes no label. ccn: 1 + while, if, elseif.
ELSEIF = ("local function grade(n)\n  while n > 0 do\n    if n > 9 then\n      n = n - 9\n"
          "    elseif n > 5 then\n      n = n - 5\n    else\n      break\n    end\n  end\n"
          "  return n\nend\n")

# `and` then `or`: if 1, two sequences 2. ccn counts each: 1 + 3.
AND_OR = "local function ok(a, b, c)\n  if a and b or c then\n    return 1\n  end\nend\n"

# A standalone `do ... end` raises the nesting and pays nothing: its if pays 2.
DO_BLOCK = ("local function scoped(a)\n  do\n    local t = a\n    if t then\n      return t\n"
            "    end\n  end\nend\n")

# A `for` and a `while` pay at the depth outside them; their `do` holds the
# level: for 1, while 2, if 3, depth 3. ccn: 1 + for + while + if.
LOOPS = ("local function scan(xs)\n  for _, x in ipairs(xs) do\n    while x > 0 do\n"
         "      if x == 5 then\n        return x\n      end\n      x = x - 1\n    end\n"
         "  end\nend\n")

# A comment holding keywords counts nothing.
COMMENTED = ("local function quiet(a)\n  -- if a then while a do end end\n"
             "  --[[ for i = 1, 2 do end ]]\n  if a then\n    return 1\n  end\nend\n")

# Same-line `break end`: `break` takes no label, so `end` right after it pays 0.
SAME_LINE_BREAK = (
    "local function stop(xs) for _, x in ipairs(xs) do if x == 0 then break end end end\n"
)

# A table constructor inside a logical-operator sequence keeps its own run and
# hands the outer `and` run back on `}`: if 1, outer `and` 1, inner `or` 1.
TABLE_IN_RUN = (
    "local function pick(a, b, c) if a and { x = b or c } and b then return 1 end end\n"
)

# Colon method calls keep a logical-operator sequence intact (`:` is method
# dispatch, not a ternary or dict separator), and a parenthesized receiver
# `(b and c):ok()` starts its own sequence.
COLON_AND = (
    "local function all_ok(a, b, c)\n  if a:ok() and b:ok() and c:ok() then return 1 end\nend\n"
)
COLON_OR = (
    "local function any_ok(a, b, c)\n  if a:ok() or b:ok() or c:ok() then return 1 end\nend\n"
)
COLON_GROUP = (
    "local function grouped_call(a, b, c, d)\n"
    "  if a and (b and c):ok() and d then return 1 end\nend\n"
)

# Lua's `~=` binds tighter than `and`/`or` on either side of a group, and
# `elseif` introduces a plain group like `if`/`elif`.
NEQ_LEFT_GROUP = (
    "local function neq_left(a, b, c, d)\n  if a and (b and c) ~= d then return 1 end\nend\n"
)
NEQ_RIGHT_GROUP = (
    "local function neq_right(a, b, c, d)\n  if a and d ~= (b and c) then return 1 end\nend\n"
)
ELSEIF_GROUP = (
    "local function branch(x, a, b, c)\n  if x then return 1\n"
    "  elseif (a and b) and c then return 2\n  end\nend\n"
)

# Dot-form methods finalize their qualified name at the header's `)`: calling
# table `M(x)` is not recursion, while `M.fact(n - 1)` and `M.sub.fact(n - 1)` are.
DOT_TABLE_CALL = "local M = {}\nfunction M.foo(x)\n  return M(x)\nend\n"
DOT_RECURSION = (
    "local M = {}\nfunction M.fact(n)\n  if n <= 1 then return 1 end\n"
    "  return n * M.fact(n - 1)\nend\n"
)
DOT_DEEP_RECURSION = (
    "local M = { sub = {} }\nfunction M.sub.fact(n)\n  if n <= 1 then return 1 end\n"
    "  return n * M.sub.fact(n - 1)\nend\n"
)
LOCAL_RECURSION = (
    "local function fact(n)\n  if n <= 1 then return 1 end\n"
    "  return n * fact(n - 1)\nend\n"
)

# Line (`--`) and block (`--[[ ... ]]`) comments must never read as code tokens:
# they leave logical-operator runs, pending groups, `not`, and recursion intact.
COMMENT_EOL_AND = (
    "local function f(a, b, c)\n  if a and -- note\n    b and c then return 1 end\nend\n"
)
COMMENT_MID_AND = (
    "local function f(a, b, c)\n  if a and\n    -- note\n    b and c then return 1 end\nend\n"
)
COMMENT_BEFORE_NEQ = (
    "local function f(a, b, c, d)\n  if a and (b and c) -- note\n"
    "    ~= d then return 1 end\nend\n"
)
COMMENT_AFTER_NOT = (
    "local function f(a, b, c)\n  if a and not --[[ note ]] (b and c) then return 1 end\nend\n"
)
COMMENT_BEFORE_RECURSION = (
    "local function fact(n)\n  if n <= 1 then return 1 end\n"
    "  return fact -- rec\n    (n - 1)\nend\n"
)

# Single-line Lua block and clause words end the preceding logical-operator run,
# so two same-operator sequences on one line never merge into one.
ONE_LINE_IF_THEN = "local function f(a, b, c, d)\n  if a and b then return c and d end\nend\n"
ONE_LINE_IF_IF = (
    "local function f(a, b, c, d)\n  if a and b then if c and d then return 1 end end\nend\n"
)
ONE_LINE_IF_ELSEIF = (
    "local function f(a, b, c, d)\n"
    "  if a and b then return 1 elseif c and d then return 2 end\nend\n"
)
ONE_LINE_IF_ELSE = (
    "local function f(a, b, c, d)\n"
    "  if a and b then return 1 else return c and d end\nend\n"
)
ONE_LINE_WHILE_DO = "local function f(a, b, c, d)\n  while a and b do x = c and d end\nend\n"
ONE_LINE_REPEAT_UNTIL = "local function f(a, b, c, d)\n  repeat x = a and b until c and d\nend\n"
ONE_LINE_IF_END_IF = (
    "local function f(a, b, c, d)\n"
    "  if a and b then x = 1 end if c and d then x = 2 end\nend\n"
)
ONE_LINE_TWO_LOCALS = (
    "local function f(a, b, c, d)\n"
    "  local x = a and b local y = c and d\n  return x, y\nend\n"
)

# Dot-form table functions define a field on the table, not a bare binding, so
# a bare call to the same name calls a local or global function, not itself.
DOT_BARE_CALL = (
    "local format = string.format\nlocal M = {}\n"
    "function M.format(x)\n  return format(x)\nend\n"
)
DOT_DEEP_BARE_CALL = (
    "local format = string.format\nlocal M = { sub = {} }\n"
    "function M.sub.format(x)\n  return format(x)\nend\n"
)

# Colon dispatch checks its receiver like `.`: calling `other:fact` is not
# recursion, while `self:fact` and `M:fact` are.
OTHER_COLON_IN_LOCAL = (
    "local function fact(n)\n  if n <= 1 then return 1 end\n"
    "  return other:fact(n - 1)\nend\n"
)
OTHER_COLON_IN_DOT = (
    "local M = {}\nfunction M.fact(n)\n  if n <= 1 then return 1 end\n"
    "  return other:fact(n - 1)\nend\n"
)

# `..` string concatenation binds tighter than `and`/`or` on either side of a group.
CONCAT_RIGHT_GROUP = (
    "local function f(a, b, c, d)\n  if a and d .. (b and c) then return 1 end\nend\n"
)


@pytest.mark.parametrize(("source", "counts"), [
    (DOT_FORM, (2, 1, 1)),
    (REPEAT, (3, 3, 2)),
    (ELSEIF, (4, 5, 2)),
    (AND_OR, (4, 3, 1)),
    (DO_BLOCK, (2, 2, 2)),
    (LOOPS, (4, 6, 3)),
    (COMMENTED, (2, 1, 1)),
    (SAME_LINE_BREAK, (3, 3, 2)),
    (TABLE_IN_RUN, (5, 3, 1)),
    (COLON_AND, (4, 2, 1)),
    (COLON_OR, (4, 2, 1)),
    (COLON_GROUP, (5, 3, 1)),
    (NEQ_LEFT_GROUP, (4, 3, 1)),
    (NEQ_RIGHT_GROUP, (4, 3, 1)),
    (ELSEIF_GROUP, (5, 3, 1)),
    (DOT_TABLE_CALL, (1, 0, 0)),
    (DOT_RECURSION, (2, 2, 1)),
    (DOT_DEEP_RECURSION, (2, 2, 1)),
    (LOCAL_RECURSION, (2, 2, 1)),
    (COMMENT_EOL_AND, (4, 2, 1)),
    (COMMENT_MID_AND, (4, 2, 1)),
    (COMMENT_BEFORE_NEQ, (4, 3, 1)),
    (COMMENT_AFTER_NOT, (4, 3, 1)),
    (COMMENT_BEFORE_RECURSION, (2, 2, 1)),
    (ONE_LINE_IF_THEN, (4, 3, 1)),
    (ONE_LINE_IF_IF, (5, 5, 2)),
    (ONE_LINE_IF_ELSEIF, (5, 4, 1)),
    (ONE_LINE_IF_ELSE, (4, 4, 1)),
    (ONE_LINE_WHILE_DO, (4, 3, 1)),
    (ONE_LINE_REPEAT_UNTIL, (4, 3, 1)),
    (ONE_LINE_IF_END_IF, (5, 4, 1)),
    (ONE_LINE_TWO_LOCALS, (3, 2, 0)),
    (DOT_BARE_CALL, (1, 0, 0)),
    (DOT_DEEP_BARE_CALL, (1, 0, 0)),
    (OTHER_COLON_IN_LOCAL, (2, 1, 1)),
    (OTHER_COLON_IN_DOT, (2, 1, 1)),
    (CONCAT_RIGHT_GROUP, (4, 3, 1)),
], ids=["dot-form", "repeat-until", "elseif", "and-or", "do-block", "loops", "comment",
        "same-line-break", "table-in-run", "colon-and", "colon-or", "colon-group",
        "neq-left-group", "neq-right-group", "elseif-group", "dot-table-call",
        "dot-recursion", "dot-deep-recursion", "local-recursion",
        "comment-eol-and", "comment-mid-and", "comment-before-neq", "comment-after-not",
        "comment-before-recursion", "one-line-if-then", "one-line-if-if",
        "one-line-if-elseif", "one-line-if-else", "one-line-while-do",
        "one-line-repeat-until", "one-line-if-end-if", "one-line-two-locals",
        "dot-bare-call", "dot-deep-bare-call", "other-colon-in-local",
        "other-colon-in-dot", "concat-right-group"])
def test_each_hand_probe_reads_its_counts(source, counts):
    assert _one(source) == counts


def test_colon_dispatch_recursion_checks_its_receiver():
    """`self:fact` and `M:fact` reach `M.fact` and charge recursion; `other:fact` does not."""
    self_rec = ("local M = {}\nfunction M.fact(self, n)\n  if n <= 1 then return 1 end\n"
                "  return self:fact(n - 1)\nend\n")
    table_rec = ("local M = {}\nfunction M.fact(self, n)\n  if n <= 1 then return 1 end\n"
                 "  return M:fact(n - 1)\nend\n")

    assert _one(self_rec) == (2, 2, 1)
    assert _one(table_rec) == (2, 2, 1)
    assert _one(OTHER_COLON_IN_DOT) == (2, 1, 1)


def test_concat_binds_tighter_on_both_sides_of_a_group():
    left = "local function f(a, b, c, d)\n  if a and (b and c) .. d then return 1 end\nend\n"

    assert _one(left) == (4, 3, 1)
    assert _one(CONCAT_RIGHT_GROUP) == (4, 3, 1)


def test_function_m_dot_bar_keeps_its_own_name():
    assert list(_rows(DOT_FORM)) == ["M.bar"]


# A field-assigned function: lizard names it after the field, `x`.
FIELD = "local M = {}\nM.x = function(y)\n  if y then\n    return 1\n  end\nend\nreturn M\n"


def test_a_field_assigned_function_is_named_after_its_field():
    assert _rows(FIELD) == {"x": (2, 1, 1)}


# An anonymous function passed as an argument is its own row, charged apart from
# its caller as in JavaScript: its if pays 1, and the caller's if after it pays 1,
# not 2. The caller's two `and` sequences after it each pay 1.
ARGUMENT = """local function each(xs, a, b, c, d)
  table.sort(xs, function(p, q)
    if p then
      return true
    end
    return false
  end)
  if a and b then
    return 1
  end
  if c and d then
    return 2
  end
end
"""


def test_an_anonymous_argument_is_its_own_row_and_leaves_its_caller_s_depth():
    assert _rows(ARGUMENT) == {"each": (5, 4, 1), "(anonymous)": (2, 1, 1)}


# A nested `local function` is its own row too, and the outer if pays 1.
INNER = ("local function outer(a)\n  local function inner(b)\n    if b then\n      return 1\n"
         "    end\n  end\n  if a then\n    return inner(a)\n  end\nend\n")


def test_a_nested_local_function_is_its_own_row():
    assert _rows(INNER) == {"outer": (2, 1, 1), "inner": (2, 1, 1)}


# A function lizard leaves inside its row, here in a loop's header, which
# lizard's LuaReader skips to the `do`: the function raises the nesting for what
# it holds, so its if pays 1 + 1, and the loop's body sits one level in.
# while 1, if 2, the body's if 2: cognitive 5, depth 2. ccn: 1 + while + if + if.
HEADER_FUNCTION = ("local function wait(q, a)\n"
                   "  while q.poll(function(v) if v then return v end end) do\n"
                   "    if a then\n      q = nil\n    end\n  end\nend\n")


def test_a_function_lizard_keeps_in_its_row_raises_the_nesting():
    assert _rows(HEADER_FUNCTION) == {"wait": (4, 5, 2)}


# --- the named limit: lizard names a colon method after its table -----------------------

COLON = PROBES / "lua" / "gap_method_names.lua"


def test_colon_methods_are_named_after_their_table_and_keyed_in_file_order(capsys):
    """LZ-LUA-COLON-NAME: `T:foo` and `T:bar` both read `T`; crapkit keys them `T`
    and `T#2` and prints its twin note. The dot form keeps its name (above)."""
    rows = analyze_source("lua/probe/methods.lua", COLON.read_text(encoding="utf-8"))

    assert [(r.long_name, r.start, r.ccn_std) for r in rows] == [("T", 5, 2), ("T", 10, 2)]
    assert [key_name(r.long_name, ordinal) for ordinal, r in enumerate(rows, 1)] == ["T", "T#2"]
    assert "defines T more than once" in capsys.readouterr().err


# --- check 1: crapkit against every hand value of mission-2-04's grammar probes ---------

# The file whose functions lizard names after their table (LZ-LUA-COLON-NAME), so
# crapkit finds none of them by its own name; the test above pins that file.
NAMED_LIMIT = COLON.name
METRICS = ("start", "end", "ccn_std", "ccn_mod", "cognitive", "nesting")


def _oracle_rows() -> list[dict]:
    with (PROBES / "lua" / "oracle.tsv").open(encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh, delimiter="\t"))


def _measured() -> dict[tuple[str, str], object]:
    found = {}
    for path in sorted((PROBES / "lua").glob("*.lua")):
        for r in analyze_source(f"probes/{path.name}", path.read_text(encoding="utf-8")):
            found[(path.name, r.long_name.split(" ")[0].split(".")[-1])] = r
    return found


@pytest.mark.parametrize("metric", METRICS)
def test_crapkit_reads_every_hand_value_the_grammar_probes_record(metric):
    measured = _measured()
    rows = [row for row in _oracle_rows() if row["metric"] == metric and row["file"] != NAMED_LIMIT]

    assert len(rows) == 12
    assert [(row["id"], getattr(measured[(row["file"], row["function"])], metric))
            for row in rows if str(getattr(measured[(row["file"], row["function"])], metric))
            != row["expected"]] == []


def test_ccn_std_equals_stock_lizard_on_every_lua_row():
    """Every Lua ccn row the probes record stock lizard's reading for: crapkit
    reads lizard's own LuaReader, so the two agree on each function it finds."""
    measured = _measured()
    rows = [row for row in _oracle_rows() if row["metric"] == "ccn_std"
            and row["lizard"] not in ("", "missing")]

    assert len(rows) == 12
    assert [row["id"] for row in rows
            if str(measured[(row["file"], row["function"])].ccn_std) != row["lizard"]] == []


def test_ccn_mod_equals_ccn_std_on_every_lua_row():
    assert [key for key, r in _measured().items() if r.ccn_mod != r.ccn_std] == []


# --- the equivalence shape against Python ----------------------------------------------

COLUMNS = ("ccn_std", "ccn_mod", "ccn", "params", "cognitive", "nesting")


def _shape_columns(name: str) -> dict[str, tuple]:
    path = PROBES / name
    return {r.long_name.split("(")[0].split(" ")[0]: tuple(getattr(r, c) for c in COLUMNS)
            for r in analyze_source(name, path.read_text(encoding="utf-8"))}


def test_every_column_of_the_equivalence_shape_equals_python_s_reading():
    """nloc and the spans differ by the `end` lines Lua writes and Python does
    not (rulings.tsv AO-LUA-END-LINES); every other column agrees."""
    assert _shape_columns("lua/equivalence.lua") == _shape_columns("py/equivalence.py")


# --- check 3: metamorphic --------------------------------------------------------------

BODIES = {
    "flat": "x = 1\n",
    "if": "if a then\n  x = 1\nend\n",
    "loop-if": "while a do\n  if b then\n    x = 1\n  end\nend\n",
    "for-if": "for i = 1, 3 do\n  if b then\n    x = i\n  end\nend\n",
    "repeat-if": "repeat\n  if b then\n    x = 1\n  end\nuntil a\n",
    "do-if": "do\n  if b then\n    x = 1\n  end\nend\n",
    "elseif": "if a then\n  x = 1\nelseif b then\n  x = 2\nelse\n  x = 3\nend\n",
}
# Structures inside each body that pay a nesting increment.
NESTED_PAYERS = {"flat": 0, "if": 1, "loop-if": 2, "for-if": 2, "repeat-if": 2, "do-if": 1,
                 "elseif": 1}


def _function(body: str) -> str:
    return ("local function m(a, b)\n  local x\n"
            + "".join(f"  {line}\n" for line in body.splitlines()) + "  return x\nend\n")


def _wrapped(body: str) -> str:
    return "if b then\n" + "".join(f"  {line}\n" for line in body.splitlines()) + "end\n"


@pytest.mark.parametrize("kind", sorted(BODIES))
def test_wrapping_a_body_in_one_more_if(kind):
    """Cognitive rises by 1 plus each structure inside that pays nesting, the
    depth by 1, and ccn by exactly 1."""
    ccn, cognitive, nesting = _one(_function(BODIES[kind]))
    wrapped = _one(_function(_wrapped(BODIES[kind])))

    assert wrapped == (ccn + 1, cognitive + 1 + NESTED_PAYERS[kind], nesting + 1)
