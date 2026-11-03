"""Reader survivors of the weekly mutation run that a valid source tells apart.

Each case names the survivors.tsv keys it kills: (function, sha256 of the
mutant's diff) in src/crapkit/lizardclike.py. A row is (long name, start, end,
ccn, cognitive, nesting, params).
"""
import pytest

from crapkit.analyze import analyze_source


def _rows(path: str, source: str) -> list[tuple]:
    records = analyze_source(path, source, note=False)
    assert not getattr(records, "reason", ""), records.reason
    return [(r.long_name, r.start, r.end, r.ccn_std, r.cognitive, r.nesting, r.params)
            for r in records]


# `struct point p{...}` declares p with a brace initializer: a class head holds at
# most one name, so the second name ends the head and the braces stay the
# function's, where `?` and `&&` each cost ccn 1 (ISO/IEC 14882:2020 [dcl.init.list]).
# A head that counts two names as fewer than two reads `{a ? 1 : 2, a && 1}` as a
# local class body, and the function loses both decisions:
#   _ClassHead._count_the_word 4eae35b6...: `self.names = self.word != "final"`
#   _ClassHead._count_the_word d86eb488...: `self.names -= self.word != "final"`
#   _ClassHead.reads 3a07ef46...: `if self._count_the_word() > 2:`
BRACE_INIT = "int f(int a) {\n  struct point p{a ? 1 : 2, a && 1};\n  return p.x;\n}\n"


def test_a_declaration_with_a_brace_initializer_keeps_its_decisions_in_the_function():
    assert _rows("p.cpp", BRACE_INIT) == [("f( int a)", 1, 4, 3, 2, 1, 1)]


@pytest.mark.parametrize("keyword", ["class", "union"])
def test_every_class_key_ends_its_head_at_a_second_name(keyword):
    source = BRACE_INIT.replace("struct", keyword)

    assert _rows("p.cpp", source) == [("f( int a)", 1, 4, 3, 2, 1, 1)]
