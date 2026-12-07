"""Sonar-spec cognitive complexity through the REAL lizard pipeline.

Expected values derive from the Cognitive Complexity whitepaper rules:
+1 (+nesting) for if/ternary/switch/loops/catch-except, +1 flat for
else/elif (an else-if chain counts once per link), +1 per run of a boolean
operator and +1 per alternation, +1 for a labeled break/continue, +1 once
for direct recursion. Nesting rises inside block structures. try/finally
and case labels are free.
"""
from pathlib import Path

import pytest

from crapkit.analyze import analyze_one


def _cognitive(tmp_path: Path, name: str, source: str) -> dict[str, int]:
    p = tmp_path / name
    p.write_text(source, encoding="utf-8")
    _, records = analyze_one((str(p), name))
    return {r.long_name.split("(")[0].strip(): r.cognitive for r in records}


def test_simple_if_is_one(tmp_path):
    src = "export function f(a: number) {\n  if (a) { return 1; }\n  return 0;\n}\n"
    assert _cognitive(tmp_path, "a.ts", src)["f"] == 1


def test_sum_of_primes_is_seven(tmp_path):
    src = (
        "function sumOfPrimes(max: number): number {\n"
        "  let total = 0;\n"
        "  OUT: for (let i = 1; i <= max; ++i) {\n"      # +1
        "    for (let j = 2; j < i; ++j) {\n"            # +2
        "      if (i % j === 0) {\n"                     # +3
        "        continue OUT;\n"                        # +1
        "      }\n"
        "    }\n"
        "    total += i;\n"
        "  }\n"
        "  return total;\n"
        "}\n")
    assert _cognitive(tmp_path, "b.ts", src)["sumOfPrimes"] == 7


def test_switch_counts_once_whatever_the_case_count(tmp_path):
    src = (
        "function words(n: number): string {\n"
        "  switch (n) {\n"                               # +1
        "    case 1: return 'one';\n"
        "    case 2: return 'a couple';\n"
        "    default: return 'lots';\n"
        "  }\n"
        "}\n")
    assert _cognitive(tmp_path, "c.ts", src)["words"] == 1


def test_else_if_chain_counts_once_per_link(tmp_path):
    src = (
        "function grade(x: number): string {\n"
        "  if (x > 90) { return 'A'; }\n"                # +1
        "  else if (x > 80) { return 'B'; }\n"           # +1
        "  else { return 'C'; }\n"                       # +1
        "}\n")
    assert _cognitive(tmp_path, "d.ts", src)["grade"] == 3


def test_boolean_runs_and_alternations(tmp_path):
    src = (
        "function ok(a: boolean, b: boolean, c: boolean, d: boolean) {\n"
        "  if (a && b && c || d) { return 1; }\n"        # if +1, && run +1, || alternation +1
        "  return 0;\n"
        "}\n")
    assert _cognitive(tmp_path, "e.ts", src)["ok"] == 3


def test_ternary_and_recursion_in_typescript(tmp_path):
    src = (
        "export function demo(a: number, b: number): number {\n"
        "  if (a > 0 && b > 0 || a < -1) {\n"            # +1, +1, +1
        "    for (let i = 0; i < a; i++) {\n"            # +2
        "      b = a ? b + 1 : b - 1;\n"                 # +3 (ternary at nesting 2)
        "    }\n"
        "  } else if (a === 0) {\n"                      # +1
        "    b = 2;\n"
        "  }\n"
        "  return demo(b, a);\n"                         # +1 direct recursion, once
        "}\n")
    assert _cognitive(tmp_path, "f.ts", src)["demo"] == 10


def test_python_full_house(tmp_path):
    src = (
        "def clamp(a, b):\n"
        "    if a > 0 and b > 0 or a < -1:\n"            # +1, and +1, or +1
        "        for i in range(a):\n"                   # +2
        "            b = b + 1 if a else b - 1\n"        # +3 ternary expression
        "    elif a == 0:\n"                             # +1
        "        while b:\n"                             # +2
        "            b -= 1\n"
        "    return clamp(b, a)\n")                      # +1 recursion
    assert _cognitive(tmp_path, "g.py", src)["clamp"] == 12


def test_try_finally_free_catch_pays(tmp_path):
    src = (
        "def risky(x):\n"
        "    try:\n"                                     # 0
        "        if x:\n"                                # +2 (nested in try? no: try adds no nesting -> +1)
        "            return 1\n"
        "    except ValueError:\n"                       # +1
        "        return 2\n"
        "    finally:\n"                                 # 0
        "        print(x)\n")
    assert _cognitive(tmp_path, "h.py", src)["risky"] == 2


def test_flat_function_is_zero(tmp_path):
    src = "def add(a, b):\n    return a + b\n"
    assert _cognitive(tmp_path, "i.py", src)["add"] == 0


def test_comments_never_read_as_code(tmp_path):
    src = (
        "def quiet(x):\n"
        "    # if this or that and whatever else\n"
        "    if x:  # while unlikely\n"                  # +1 only
        "        return 1\n"
        "    return 0\n")
    assert _cognitive(tmp_path, "j.py", src)["quiet"] == 1


def test_ts_block_comment_with_keywords_is_free(tmp_path):
    src = (
        "function calm(x: number) {\n"
        "  /* if (x) { for (;;) {} } */\n"
        "  if (x) { return 1; }\n"                       # +1 only
        "  return 0;\n"
        "}\n")
    assert _cognitive(tmp_path, "k.ts", src)["calm"] == 1


# --- one nesting shape, every language crapkit measures cognitive for ----------
#
# The score of a shape is a property of the shape, not of how the language spells
# a block. Written per language these four ifs differ in punctuation and in
# nothing else, so every language must read the same 1 + 2 + 3 + 4 = 10. Shell read
# 4 until 0.4.5: `fi`, `done` and `esac` popped nothing, so its nesting never
# rose, and every deeply nested script looked flat.

_BRACED_IF4 = """%s f(%s) {
  if (a) {
    if (b) {
      if (c) {
        if (d) {
          return;
        }
      }
    }
  }
}
"""

_TS_PARAMS = "a: boolean, b: boolean, c: boolean, d: boolean"

NESTED_IF4 = {
    "a.py": (
        "def f(a, b, c, d):\n"
        "    if a:\n"
        "        if b:\n"
        "            if c:\n"
        "                if d:\n"
        "                    return\n"),
    "a.ts": _BRACED_IF4 % ("function", _TS_PARAMS),
    "a.tsx": _BRACED_IF4 % ("function", _TS_PARAMS),
    "a.js": _BRACED_IF4 % ("function", "a, b, c, d"),
    "a.vue": "<script>\n" + _BRACED_IF4 % ("function", "a, b, c, d") + "</script>\n",
    "a.cpp": _BRACED_IF4 % ("void", "bool a, bool b, bool c, bool d"),
    "a.m": _BRACED_IF4 % ("void", "int a, int b, int c, int d"),
    "a.java": ("class K {\n"
               + _BRACED_IF4 % ("void", "boolean a, boolean b, boolean c, boolean d")
               + "}\n"),
    "a.cs": ("class K {\n" + _BRACED_IF4 % ("void", "bool a, bool b, bool c, bool d") + "}\n"),
    "a.kt": _BRACED_IF4 % ("fun", "a: Boolean, b: Boolean, c: Boolean, d: Boolean"),
    "a.go": (
        "func f(a, b, c, d bool) {\n"
        "\tif a {\n\t\tif b {\n\t\t\tif c {\n\t\t\t\tif d {\n"
        "\t\t\t\t\treturn\n\t\t\t\t}\n\t\t\t}\n\t\t}\n\t}\n}\n"),
    "a.rs": (
        "fn f(a: bool, b: bool, c: bool, d: bool) {\n"
        "    if a {\n        if b {\n            if c {\n                if d {\n"
        "                    return;\n"
        "                }\n            }\n        }\n    }\n}\n"),
    "a.swift": (
        "func f(a: Bool, b: Bool, c: Bool, d: Bool) {\n"
        "    if a {\n        if b {\n            if c {\n                if d {\n"
        "                    return\n"
        "                }\n            }\n        }\n    }\n}\n"),
    "a.zig": (
        "fn f(a: bool, b: bool, c: bool, d: bool) void {\n"
        "    if (a) {\n        if (b) {\n            if (c) {\n                if (d) {\n"
        "                    return;\n"
        "                }\n            }\n        }\n    }\n}\n"),
    "a.php": "<?php\n" + _BRACED_IF4.replace("(a)", "($a)").replace("(b)", "($b)").replace(
        "(c)", "($c)").replace("(d)", "($d)") % ("function", "$a, $b, $c, $d"),
    "a.ps1": (
        "function f($a, $b, $c, $d) {\n"
        "  if ($a) {\n    if ($b) {\n      if ($c) {\n        if ($d) {\n"
        "          return\n        }\n      }\n    }\n  }\n}\n"),
    "a.sh": (
        "f() {\n"
        '  if [ -n "$1" ]; then\n'
        '    if [ -n "$2" ]; then\n'
        '      if [ -n "$3" ]; then\n'
        '        if [ -n "$4" ]; then\n'
        "          return\n"
        "        fi\n      fi\n    fi\n  fi\n}\n"),
    "a.rb": (
        "def f(a, b, c, d)\n"
        "  if a\n    if b\n      if c\n        if d\n"
        "          return\n"
        "        end\n      end\n    end\n  end\nend\n"),
    "a.lua": (
        "local function f(a, b, c, d)\n"
        "  if a then\n    if b then\n      if c then\n        if d then\n"
        "          return\n"
        "        end\n      end\n    end\n  end\nend\n"),
    "a.scala": ("object K {\n"
                + (_BRACED_IF4 % ("def", "a: Boolean, b: Boolean, c: Boolean, d: Boolean"))
                .replace(") {\n  if (a)", "): Unit = {\n  if (a)", 1)
                + "}\n"),
}


def _one(tmp_path: Path, name: str, source: str) -> int:
    """The cognitive score of the one function the file defines.

    Unpacked rather than looked up by name: every reader spells the long_name
    differently (`f()`, `f ( a , b )`, `K::f( boolean a )`), and a fixture that
    stopped reporting exactly one function would be a defect this must not hide.
    """
    path = tmp_path / name
    path.write_text(source, encoding="utf-8")
    _, records = analyze_one((str(path), name))
    (record,) = records
    return record.cognitive


@pytest.mark.parametrize("name", sorted(NESTED_IF4))
def test_four_deep_nesting_reads_ten_in_every_language(tmp_path, name):
    assert _one(tmp_path, name, NESTED_IF4[name]) == 10


# Nested loops across the three block models crapkit reads: indent (python),
# brace (typescript, powershell) and word (shell, ruby, lua). 1 + 2 + 3. Ruby's first
# loop spells its body word `do`, which opens no block of its own; Lua's loop pays at
# its keyword and its `do` holds the level the body sits in. Shell read 5 until
# 0.4.5, because `do` was charged as a structure of its own on top of the loop
# keyword that opened it, and that over-count masked half of the flat nesting.
NESTED_LOOPS = {
    "b.py": (
        "def g(xs, ys):\n"
        "    for x in xs:\n"
        "        for y in ys:\n"
        "            if x == y:\n"
        "                return x\n"),
    "b.ts": (
        "function g(xs: number[], ys: number[]) {\n"
        "  for (const x of xs) {\n"
        "    for (const y of ys) {\n"
        "      if (x === y) {\n"
        "        return x;\n"
        "      }\n    }\n  }\n}\n"),
    "b.ps1": (
        "function g($xs, $ys) {\n"
        "  foreach ($x in $xs) {\n"
        "    foreach ($y in $ys) {\n"
        "      if ($x -eq $y) {\n"
        "        return $x\n"
        "      }\n    }\n  }\n}\n"),
    "b.sh": (
        "g() {\n"
        "  for x in $1; do\n"
        "    for y in $2; do\n"
        '      if [ "$x" = "$y" ]; then\n'
        "        return 0\n"
        "      fi\n    done\n  done\n}\n"),
    "b.rb": (
        "def g(xs, ys)\n"
        "  for x in xs do\n"
        "    for y in ys\n"
        "      if x == y\n"
        "        return x\n"
        "      end\n    end\n  end\nend\n"),
    "b.lua": (
        "local function g(xs, ys)\n"
        "  for _, x in ipairs(xs) do\n"
        "    for _, y in ipairs(ys) do\n"
        "      if x == y then\n"
        "        return x\n"
        "      end\n    end\n  end\nend\n"),
}


@pytest.mark.parametrize("name", sorted(NESTED_LOOPS))
def test_nested_loops_read_six_in_every_block_model(tmp_path, name):
    assert _one(tmp_path, name, NESTED_LOOPS[name]) == 6


# A structure whose body has no braces ends with its statement. The pass kept it
# waiting for a `{` past its `;`, so the next block of any kind (a bare block,
# `synchronized`, `@autoreleasepool`, a lambda's body) read as the guard's body
# and charged every structure inside it one level of nesting too many. Each
# function holds a guard (+1) and one `if` at nesting 0 (+1): Sonar v1.7 App. B.
GUARD_THEN_BLOCK = {
    "sync.java": ("class K {\n  void f(Object o, boolean a, boolean b) {\n    if (a) return;\n"
                  "    synchronized (o) {\n      if (b) {\n        go();\n      }\n    }\n  }\n}\n"),
    "pool.m": ("void f(int a, int b) {\n    if (a) return;\n    @autoreleasepool {\n"
               "        if (b) {\n            go();\n        }\n    }\n}\n"),
    "bare.c": ("void f(int a, int b) {\n    if (a) return;\n    {\n        if (b) {\n"
               "            go();\n        }\n    }\n}\n"),
    "lambda.java": ("class K {\n  void f(java.util.List<Integer> xs, boolean a) {\n"
                    "    if (a) return;\n    xs.forEach(x -> {\n      if (x > 0) {\n"
                    "        go(x);\n      }\n    });\n  }\n}\n"),
    "lambda.cpp": ("void f(std::vector<int> v, int a) {\n    if (a) return;\n"
                   "    std::for_each(v.begin(), v.end(), [&](int x) {\n        if (x) {\n"
                   "            go(x);\n        }\n    });\n}\n"),
}


@pytest.mark.parametrize("name", sorted(GUARD_THEN_BLOCK))
def test_a_braceless_guard_leaves_no_level_open_for_the_next_block(tmp_path, name):
    assert _one(tmp_path, name, GUARD_THEN_BLOCK[name]) == 2


@pytest.mark.parametrize(("name", "source", "expected"), [
    ("colon_self.lua",
     "function M:walk(n)\n  if n <= 0 then return 0 end\n  return self:walk(n - 1)\nend\n",
     2),
    ("colon_table.lua",
     "function M:walk(n)\n  if n <= 0 then return 0 end\n  return M:walk(n - 1)\nend\n",
     2),
    ("nested_colon_self.lua",
     "function A.B:walk(n)\n  if n <= 0 then return 0 end\n  return self:walk(n - 1)\nend\n",
     2),
    ("nested_colon_table.lua",
     "function A.B:walk(n)\n  if n <= 0 then return 0 end\n  return A.B:walk(n - 1)\nend\n",
     2),
    ("colon_other_receiver.lua",
     "function M:walk(n)\n  if n <= 0 then return 0 end\n  return other:walk(n - 1)\nend\n",
     1),
    ("colon_bare_call.lua",
     "function M:walk(n)\n  if n <= 0 then return 0 end\n  return walk(n - 1)\nend\n",
     1),
    ("objc_selector.m",
     ("@implementation Box\n"
      "- (int)walk:(int)n to:(int)m {\n"
      "  if (n <= 0) return m;\n"
      "  return [self walk:n - 1 to:m];\n"
      "}\n"
      "@end\n"),
     2),
    ("objc_other_selector.m",
     ("@implementation Box\n"
      "- (int)walk:(int)n to:(int)m {\n"
      "  if (n <= 0) return m;\n"
      "  return [self walk:n - 1];\n"
      "}\n"
      "@end\n"),
     1),
])
def test_lua_colon_method_recursion_and_objc_selector_preservation(tmp_path, name, source, expected):
    assert _one(tmp_path, name, source) == expected


@pytest.mark.parametrize(("name", "source", "expected"), [
    ("expr_fact.kt",
     "fun fact(n: Int): Int = if (n <= 1) 1 else n * fact(n - 1)\n",
     3),
    ("expr_default_param.kt",
     "fun fact(n: Int = 1): Int = if (n <= 1) 1 else n * fact(n - 1)\n",
     3),
    ("expr_in_class.kt",
     "class Math {\n  fun fact(n: Int): Int = if (n <= 1) 1 else n * fact(n - 1)\n}\n",
     3),
    ("block_default_param_not_body.kt",
     "fun fact(n: Int = fact(0)): Int {\n  return n\n}\n",
     0),
])
def test_kotlin_expression_body_direct_recursion(tmp_path, name, source, expected):
    assert _one(tmp_path, name, source) == expected
