"""A same-quote nested f-string (PEP 701) reads as one literal, so the defs after it keep their rows.

Python 3.12 lets a replacement field hold a string in its f-string's own quote.
lizard 1.24.0's string pattern ends the literal at that inner quote and reads
on as string text, so the def that holds the literal swallows the lines after
it and every def in that span loses its row. crapkit.lizardpython ends each
f-string where PEP 701 ends it and leaves every other token as lizard reads it.
Every expected row was counted by hand; test_python_ast checks the shapes
against Python 3.12's ast.

test_stock_reader_still_drops_the_def_after_a_same_quote_fstring is the
retirement signal for this part of crapkit.lizardpython.
"""
import importlib.util
from pathlib import Path

import lizard
import lizard_languages
import lizard_languages.python as stock_python_module
import pytest
from lizard_languages.python import PythonReader as StockPythonReader

import crapkit
import crapkit.lizardpython as lizardpython_module
from accuracy.analysis_oracles import analysis_shapes
from crapkit.analyze import analyze_source
from crapkit.lizardpython import PythonSignatureReader, register

LITERAL = r"""f'"{name.replace('"', '""')}"'"""
SNIPPET = f'''def quote(name):
    return {LITERAL}

def column(spec):
    return f"{{spec['name']}}"

def after():
    return 1
'''
SNIPPET_ROWS = [("quote( name )", 1, 2, 1), ("column( spec )", 4, 5, 1), ("after( )", 7, 8, 1)]
# A def holding both quote characters: a literal read short pairs its stray
# quote with one of them and swallows this def.
AFTER = "\ndef after(spec):\n    return spec['name'] + spec[\"name\"]\n"


def _read(source: str) -> list[tuple]:
    return [(r.long_name, r.start, r.end, r.ccn) for r in analyze_source("fstrings.py", source)]


def _tokens(source: str) -> list[str]:
    return list(PythonSignatureReader.generate_tokens(source))


def _stock_tokens(source: str) -> list[str]:
    return list(StockPythonReader.generate_tokens(source))


def test_the_snippet_lists_every_def_at_ccn_1():
    assert _read(SNIPPET) == SNIPPET_ROWS


# The snippet's literal swapped for each spelling PEP 701 allows.
LITERALS = {
    "triple_single": r"""f'''{name + '''a'b''' + "'"}'''""",
    "triple_double": r'''f"""{name + """a"b""" + '"'}"""''',
    "rf": r"""rf'"{name.replace('"', '""')}"'""",
    "fr": r"""fr'"{name.replace('"', '""')}"'""",
    "FR": r"""FR'"{name.replace('"', '""')}"'""",
    "F": r"""F'"{name.replace('"', '""')}"'""",
    "format_spec": r"""f'{name.replace('"', '""'):>{len(name)}}'""",
    "doubled_braces": r"""f'{{"{name.replace('"', '""')}"}}'""",
    "nested_fstring": r"""f'{f'{name}' + "'"}'""",
    # The inner f-string's own field holds a string with a `}` or `:`, then
    # literal text that reads as code if that string ends the inner f-string.
    "nested_fstring_brace": r"""f'{f'{name['}']} and name'}'""",
    "nested_fstring_colon": r"""f'{f'{name[':']} or name'}'""",
    "escaped_quote": r"""f'\'{name.replace('"', '""')}'""",
    "raw_escaped_brace": r"""rf'\{name.replace('"', '""')}'""",
    "triple_quoted_field": r"""f'{name + '''"'''}'""",
    "prefixed_field": r"""f'{name + b'"'.decode() + r'\"'}'""",
    "comment_in_field": "f'{name.replace('\"', '\"\"')  # a \"quoted\" name\n        + name}'",
    # One quote in the comment: read as code, it opens a string the newline ends.
    "apostrophe_in_comment": "f'{name.replace('\"', '\"\"')  # the user's name\n        + name}'",
}


@pytest.mark.parametrize("literal", LITERALS.values(), ids=LITERALS)
def test_each_pep701_literal_keeps_the_defs_after_it(literal):
    rows = _read(SNIPPET.replace(LITERAL, literal))
    lines = literal.count("\n")

    assert rows == [("quote( name )", 1, 2 + lines, 1), ("column( spec )", 4 + lines, 5 + lines, 1),
                    ("after( )", 7 + lines, 8 + lines, 1)]


def test_a_module_level_literal_keeps_the_def_after_it():
    assert _read(f"HEADER = {LITERAL}\n" + AFTER) == [("after( spec )", 3, 4, 1)]


def test_a_branch_in_a_field_counts_as_it_does_without_a_same_quote_string():
    plain = 'def chosen(a, b, c):\n    return f"{a if b else c}"\n'
    same_quote = "def chosen(a, b, c):\n    return f'{a if b else c.replace('\"', '')}'\n"

    assert _read(plain) == [("chosen( a , b , c )", 1, 2, 2)]
    assert _read(same_quote + AFTER) == [("chosen( a , b , c )", 1, 2, 2), ("after( spec )", 4, 5, 1)]


# Source PEP 701 ends no literal in: each reads as lizard reads it.
UNENDED = {
    "file_ends_in_the_literal": r"""x = f'{d['k']}""",
    "file_ends_in_a_field": r"""x = f'{d['k']""",
    "newline_in_a_single_quoted_literal": "x = f'{d['k']} a\nb'\ny = 'c'\n",
    "newline_in_a_field_string": "x = f'{d['a\nb']}'\ny = 'c'\n",
    "own_quote_in_the_format_spec": r"""x = f'{d['k']:'}'""" + "\ny = 'c'\n",
    "comment_runs_to_the_end": r"""x = f'{d['k'] # c""",
    "stray_closing_bracket": r"""x = f'{d['k'])}'""" + "\ny = 'c'\n",
}


@pytest.mark.parametrize("source", UNENDED.values(), ids=UNENDED)
def test_a_literal_pep701_cannot_end_tokenizes_as_lizard_tokenizes_it(source):
    assert _tokens(source) == _stock_tokens(source)


def test_stock_reader_still_drops_the_def_after_a_same_quote_fstring():
    """lizard 1.24.0's answer on the snippet, pinned: `quote` swallows `column`.
    Fails the day lizard ends the literal where PEP 701 does."""
    lizard_languages.PythonReader = StockPythonReader
    try:
        stock = lizard.analyze_file.analyze_source_code("snippet.py", SNIPPET).function_list
    finally:
        register()
    assert [(f.name, f.start_line, f.end_line) for f in stock] == [("quote", 1, 5), ("after", 7, 8)], (
        "lizard now reads the PEP 701 snippet whole: retire the f-string correction "
        "in crapkit.lizardpython")


# --- pins: source with no same-quote f-string reads as before ----------------------------

SOURCES = sorted(Path(crapkit.__file__).resolve().parent.rglob("*.py"))
OTHER_SHAPES = {name: source for name, source in analysis_shapes.PY_SHAPES.items()
                if name not in analysis_shapes.PEP701_SHAPES}


def test_every_crapkit_source_tokenizes_as_lizard_tokenizes_it():
    """crapkit runs on 3.11, so no file of its own holds a same-quote f-string."""
    texts = {path.name: path.read_text(encoding="utf-8") for path in SOURCES}

    assert len(texts) > 100
    assert [name for name, text in texts.items() if _tokens(text) != _stock_tokens(text)] == []


@pytest.mark.parametrize("name", sorted(OTHER_SHAPES))
def test_a_shape_with_no_same_quote_fstring_reads_the_rows_it_read(name, monkeypatch):
    """The rows under lizard's own tokenizer are the rows before the correction."""
    corrected = analyze_source("shape.py", OTHER_SHAPES[name])
    monkeypatch.setattr(PythonSignatureReader, "generate_tokens",
                        StockPythonReader.__dict__["generate_tokens"])

    assert analyze_source("shape.py", OTHER_SHAPES[name]) == corrected


# --- the metamorphic relation over the PEP 701 shapes -------------------------------------

@pytest.mark.parametrize("name", sorted(analysis_shapes.PEP701_SHAPES))
def test_the_other_quote_inside_a_field_moves_no_row(name):
    shape, twin = analysis_shapes.PEP701_SHAPES[name], analysis_shapes.PEP701_TWINS[name]

    assert twin != shape
    assert analyze_source("shape.py", twin) == analyze_source("shape.py", shape)


def test_lizardpython_loads_without_private_py_triple_quote_from_lizard(monkeypatch):
    """lizardpython defines its triple-quoted string pattern locally so newer
    lizard releases that drop private _PY_TRIPLE_QUOTE still load and tokenize
    identically to lizard 1.24.0."""
    if hasattr(stock_python_module, "_PY_TRIPLE_QUOTE"):
        assert lizardpython_module._PY_TRIPLE_QUOTE == stock_python_module._PY_TRIPLE_QUOTE
    triple = 'def doc(name):\n    """a ""triple"" doc"""\n    return f\'\'\'{name + \'\'\'a\'b\'\'\'}\'\'\'\n'
    with monkeypatch.context() as scoped:
        scoped.delattr(stock_python_module, "_PY_TRIPLE_QUOTE", raising=False)
        spec = importlib.util.spec_from_file_location(
            "crapkit._lizardpython_no_private_probe", lizardpython_module.__file__)
        assert spec is not None and spec.loader is not None
        loaded = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(loaded)
        assert list(loaded._pep701_tokens(SNIPPET, "", None)) == list(
            lizardpython_module._pep701_tokens(SNIPPET, "", None))
        assert list(loaded._pep701_tokens(triple, "", None)) == list(
            lizardpython_module._pep701_tokens(triple, "", None))

    assert list(loaded.PythonSignatureReader.generate_tokens(SNIPPET)) == _tokens(SNIPPET)
    assert list(loaded.PythonSignatureReader.generate_tokens(triple)) == _tokens(triple)
