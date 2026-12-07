"""Case-insensitive language dispatch in `mutate.mutation_language`.

Uppercase or mixed-case suffixes must map to the same language label as their
lowercase forms so unmutable languages stay refused and C++ headers keep C++
operator protection instead of silently falling back to the TypeScript table.
"""
from __future__ import annotations

import pytest

from crapkit.errors import ToolError
from crapkit.mutate import UNMUTABLE, file_mutants, mutation_language, refusal


@pytest.mark.parametrize(("rel_path", "expected_lang"), [
    ("src/A.LUA", "lua"),
    ("src/A.Lua", "lua"),
    ("src/A.PHP", "php"),
    ("src/A.CS", "csharp"),
    ("src/A.KT", "kotlin"),
    ("src/A.KTS", "kotlin"),
    ("src/A.RB", "ruby"),
    ("src/A.SCALA", "scala"),
])
def test_uppercase_unmutable_suffixes_resolve_and_refuse(rel_path, expected_lang):
    language = mutation_language(rel_path)

    assert language == expected_lang
    assert language in UNMUTABLE
    assert refusal(language) is not None
    with pytest.raises(ToolError, match=f"does not mutate {expected_lang}"):
        file_mutants("x == 1\n", {1}, language)


@pytest.mark.parametrize("rel_path", [
    "src/X.HH",
    "src/X.HXX",
    "src/X.IPP",
    "src/X.Hh",
])
def test_uppercase_cpp_header_suffixes_keep_cpp_operator_protection(rel_path):
    language = mutation_language(rel_path)
    source = (
        "struct S {\n"
        "  auto operator<=>(const S&) const = default;\n"
        "  bool operator<(const S& other) const;\n"
        "  void take(S&& other);\n"
        "};\n"
    )

    assert language == "cpp"
    assert file_mutants(source, None, language) == []
