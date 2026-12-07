"""Mutant generation from language tokens and changed source lines.

Corpus-scoped too: `partition_by_corpus` puts the diff's file list through
the predicate scoring uses before a mutant is placed, so a test file never
grows one.

Diff-scoped by design: mutating a whole repo is a research project, mutating
the lines a change touched is a review step. Operators flip comparisons,
boolean connectives, and boolean literals. Language lexers exclude identifiers,
strings, comments and markup while retaining code inside template expressions.

The language decides the table, and two languages have no table at all. Shell
and PowerShell both spell redirection with the same `<` and `>` this module
treats as comparisons, so both are refused rather than mutated — see
`UNMUTABLE` for the measurement.
"""
from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from itertools import accumulate
import re
from typing import NamedTuple

from .errors import ToolError
from .sourcelines import line_end, source_lines
from .universe import LANGUAGE_EXTENSIONS, assign_files


class Mutant(NamedTuple):
    path: str
    line: int          # 1-indexed
    original: str      # the whole original line
    mutated: str       # the whole mutated line
    op: str            # "a -> b"


# source token -> mutation targets. Negation flips plus boundary shifts —
# the boundary mutant (> vs >=) is the one an off-by-one test hole misses.
# Word operators retain their historical display spelling in this table. Zig
# compares like C but joins with `and` and `or`: its `||` merges error sets and
# it has no `&&`, so the C-family table flipped `A || B` to `A && B`, which does
# not compile.
_COMPARISONS = {"==": ("!=",), "!=": ("==",), "<=": ("<", ">"), ">=": (">", "<"),
                "<": ("<=", ">="), ">": (">=", "<=")}
_OPS = {
    "python": {**_COMPARISONS,
               " and ": (" or ",), " or ": (" and ",), "True": ("False",), "False": ("True",)},
    "typescript": {"===": ("!==",), "!==": ("===",), **_COMPARISONS,
                   "&&": ("||",), "||": ("&&",), "true": ("false",), "false": ("true",)},
    "zig": {**_COMPARISONS, "and": ("or",), "or": ("and",), "true": ("false",), "false": ("true",)},
}
# a short token matching INSIDE one of these is not that operator (== in ===,
# > in => arrows, < in <=, < in a Swift half-open range): skip the occurrence
# entirely. `0..<b` mutated to `0..<=b` does not compile, so the mutant dies on
# the compiler and reads as killed by a test that never ran.
_PROTECT = ("===", "!==", "==", "!=", "<=", ">=", "=>", "->", "..<", "...")

# Keep lexer selection aligned with the source languages the corpus admits.
_LANGUAGE_BY_SUFFIX = {suffix: language for language, suffixes in LANGUAGE_EXTENSIONS.items()
                       for suffix in suffixes}
_SHARED_LEXEMES = re.compile(r"\w+|===|!==|==|!=|<=|>=|<<=?|>>=?|&&|\|\||->|=>|\.\.<|\.\.\.|[<>]")
# Operators a language lexes as one token where the shared alternatives would
# split them and leave a piece that reads as a comparison. A mutant of that
# piece does not compile, so the compiler kills it and the run counts a kill no
# test made: Go's channel arrow (`ch <- v` grew `ch <=- v`), the unsigned shift
# (`a >>> b` grew `a >><= b`), C++'s three-way comparison and brace digraphs
# (`a <=> b` grew `a <> b`), and Swift, which reads any run of operator
# characters as one operator (`x |> f` grew `x |>= f`). Each entry belongs to
# its languages alone: in C, Java and TypeScript `a<-1` is `a < -1`. The
# decrement `--` runs the other way: split, it left `->` in `n-->0`, which is
# `n-- > 0`, and the loop bound grew no mutant at all.
_WHOLE_TOKENS = {"go": r"<-", "cpp": r"<=>|<%|%>|--", "objectivec": r"<=>|<%|%>|--",
                 "swift": r"[-/=+!*%<>&|^~?]{2,}",
                 **dict.fromkeys(("javascript", "typescript", "tsx", "vue", "java"), r">>>=?|--")}
_LEXEMES = {language: re.compile(f"{whole}|{_SHARED_LEXEMES.pattern}")
            for language, whole in _WHOLE_TOKENS.items()}
# A connective opens an operand in two languages: Rust's `||` is a closure with
# no parameters and its `&&` borrows twice (`&&x`, `x: &&str`), and C++'s `&&`
# declares an rvalue reference (`auto&& x`, `int&& y`). A binary one follows an
# operand, which ends in a name, a literal or one of these: `)`, `]`, `}`, a
# template's `>` (`is_same_v<T, U> && ok`), Rust's `x?` and `.await`, C++'s
# `this`, and a postfix `++` or `--` (`while (n-- && ok)`). Rust's `x as bool`
# ends in a type; a C++ type keyword before `&&` declares a reference.
_PREFIX_CONNECTIVES = frozenset({"rust", "cpp", "objectivec"})
_OPERAND_ENDS = frozenset({")", "]", "}", ">", "?", "+", "-", "this", "await"})
# A C++ reference also follows a name, the type's (`Foo&& other`,
# `std::vector<int>&& v`), so the token before cannot tell it from `a && b`. The
# layout can: clang-format hugs a reference to its type (`Foo&& x`) or to its
# name (`Foo &&x`) and spaces a connective on both sides, and a connective needs
# a right operand, which `)`, `,`, `>`, `;`, `=` and a pack's `... args` cannot
# start (`Foo(Foo&&)`, `static_cast<T&&>(x)`, `Args&&... args`). A fold,
# `(ts && ...)`, joins operands and keeps its mutant. C files share the `cpp`
# label, so a C `ok&& ready` loses its mutant too: a missed mutant in a layout
# clang-format never writes, never a kill no test made.
_REFERENCE_LANGUAGES = frozenset({"cpp", "objectivec"})
_REFERENCES = re.compile(r"(?<=[\w>])&&(?=\s)|(?<=\s)&&(?=\w)|&&(?=\s*(?:[),>;=\]}]|\.\.\.\s*\w))")
# A C++ cast names its target type in angles, so `static_cast<T&&>` holds no comparison.
_CASTS = frozenset({"static_cast", "dynamic_cast", "const_cast", "reinterpret_cast"})
# The keyword before a declared operator's own name: `bool operator<(...)` and
# Swift's `static func <` name the operator they define and compare nothing.
_OPERATOR_NAMERS = {"cpp": "operator", "objectivec": "operator", "swift": "func"}
_SYNTAX = re.compile(r"\w+|::|->|=>|<=|>=|==|!=|&&|\|\||<<|\.\.<|\.\.\.|[^\s]")
_TYPE_ARGUMENTS = re.compile(r"(?:[\w\s:,.?*\[\]'<>]|&(?!&))+")
_ANGLE_LANGUAGES = {"typescript", "tsx", "vue", "cpp", "rust", "java", "swift", "objectivec"}
_TYPE_CONTEXT = {":", "::", "->", "as", "new", "class", "struct", "interface", "type",
                 "fn", "function", "impl", "typedef", "using", "extends", "implements"}

# Languages this module refuses, with the reason a user reads. Shell's `<` and
# `>` are redirections: on a 9-line function 8 of 11 mutants flipped one
# (`echo "$n" > out.txt` became `>= out.txt`, `cat a >> log` became `>=>`), which
# is either a syntax error the runner scores as a kill or a write to a file
# named `=`. Shell's real comparisons are `-eq`/`-gt`/`-lt` and this table
# carries none of them, so refusing costs nothing that ever worked.
UNMUTABLE = {
    "shell": "'<' and '>' are redirections in shell, not comparisons, and its "
             "comparisons ('-eq', '-gt', '-lt') are no part of crapkit's operator table",
    "powershell": "'<' and '>' are redirections in PowerShell, not comparisons, and its "
                  "comparisons ('-eq', '-gt', '-lt') are no part of crapkit's operator "
                  "table; '-and'/'-or' are its boolean connectives and are not either",
    # C# is not in _ANGLE_LANGUAGES, and no accuracy check covers a C# mutant yet.
    "csharp": "a generic argument list such as 'List<int>' would be mutated as a "
              "comparison, and no accuracy check covers a C# mutant yet",
    # No accuracy check covers a PHP mutant, and the table has no checked rows for
    # PHP's own operators.
    "php": "crapkit's operator table has no checked rows for PHP's '<=>', '===', '!==' "
           "or '.' concatenation, and no accuracy check covers a PHP mutant yet",
    # Kotlin is not in _ANGLE_LANGUAGES, and no accuracy check covers a Kotlin mutant yet.
    "kotlin": "a generic argument list such as 'List<Int>' would be mutated as a "
              "comparison, and no accuracy check covers a Kotlin mutant yet",
    "ruby": "crapkit's operator table has no checked rows for Ruby's '<=>', '===', "
            "'unless', 'and' or 'or', and no accuracy check covers Ruby mutants",
    # The table's '!=' mutant does not parse as Lua, and the runner would score
    # that syntax error as a kill.
    "lua": "Lua spells not-equal '~=', so the operator table's '!=' mutant is a syntax "
           "error the runner would score as a kill, and no accuracy check covers a Lua "
           "mutant",
    "scala": "crapkit's operator table has no checked rows for Scala's '<-', '=>' or "
             "symbolic method names, and no accuracy packet covers a Scala mutant",
}

# Why a path in the diff grew no mutants, said beside the refusal reasons above
# because it is the same kind of sentence: a measurement crapkit declined.
OUTSIDE_CORPUS = "outside the scored corpus (scopes, excludes, test files, max_file_bytes)"


def partition_by_corpus(targets: dict, cfg, *, size_of=None) -> tuple[dict, list[str]]:
    """The targets scoring would score, and the paths it would not.

    One predicate, `universe.assign_files`, the call `coverage` makes over
    `git ls-files`: scopes by path and language, the exclude globs, the byte
    ceiling, the test-file cut. A mutant in a test measures nothing (on one
    review run 6 of 9 mutants landed in tests/test_tax.py and the survivor was
    an assertion), so a test file in the diff, or named by `--files`, comes back
    in the outside list instead of growing mutants. Kept targets keep the
    caller's order; the outside list is sorted. `size_of` is injected the way
    `scan_files` takes it, so this stays pure.
    """
    admitted = set().union(*assign_files(sorted(targets), cfg, size_of=size_of).values())
    kept = {rel: lines for rel, lines in targets.items() if rel in admitted}
    return kept, sorted(set(targets) - admitted)


def mutation_language(rel_path: str) -> str:
    """The language whose operator table this path's mutants come from.

    Everything unnamed answers `typescript`, which is what the C-family table is.
    Swift, Go and Vue spell their operators that way, and C, C++, Objective-C and
    Java are where the spelling came from — none of them needs a table of its own,
    and a table per label would be four copies to drift apart. Zig takes its own
    table: its connectives are `and` and `or`.
    """
    low = rel_path.lower()
    for suffix, language in _LANGUAGE_BY_SUFFIX.items():
        if low.endswith(suffix):
            return language
    return "typescript"


def refusal(language: str) -> str | None:
    """Why crapkit will not mutate this language, or None when it will."""
    return UNMUTABLE.get(language)


def _covered_by_longer(mask: str, at: int, token: str, inside: frozenset = frozenset()) -> bool:
    """A longer operator in `mask` holds `token`, unless that operator starts at
    an offset in `inside`, the middle of a token lexed whole: `->` in `n-->0`
    starts inside `--`, so its `>` is a comparison."""
    return any(mask.startswith(p, start) and start not in inside
               for p in _PROTECT if len(p) > len(token)
               for start in range(max(0, at - len(p) + 1), at + 1))


def _line_mutations(line: str, tokens: list, ops: dict) -> list[tuple[str, str]]:
    """Mutate whole code tokens, in the existing operator-table order."""
    inside = frozenset(at + 1 for at, token in tokens if token == "--")
    return [mutant for source, targets in ops.items()
            for mutant in _source_mutations(line, tokens, source, targets, inside)]


def _source_mutations(line: str, tokens: list, source: str, targets: tuple,
                      inside: frozenset) -> list[tuple[str, str]]:
    return [(line[:at] + target + line[at + len(source):], f"{source.strip()} -> {target.strip()}")
            for at, token in tokens if token == source and not _covered_by_longer(line, at, source, inside)
            for target in targets]


def file_mutants(text: str, changed_lines: set[int] | None, language: str) -> list[Mutant]:
    """Every mutant for this text, or a ToolError for a language in `UNMUTABLE`.

    Loud, not empty: a wrong mutant comes back as a survivor or a kill, and both
    read as a measurement. The caller decides whether to skip the file or stop.
    """
    reason = refusal(language)
    if reason:
        raise ToolError(f"crapkit does not mutate {language}: {reason}")
    return _mutants(text, changed_lines, language)


def _code_tokens(text: str, language: str):
    """Pygments ships with lizard and keeps language-specific string/comment state."""
    from pygments.lexers import get_lexer_by_name
    aliases = {"cpp": "c++", "objectivec": "objective-c"}
    lexed = list(get_lexer_by_name(aliases.get(language, language)).get_tokens_unprocessed(text))
    mask, syntax = _code_masks(text, lexed, language)
    protected, ambiguous = _type_angles(syntax, lexed, language)
    protected |= _not_operations(lexed, language) | _references(text, language)
    lexemes = _LEXEMES.get(language, _SHARED_LEXEMES)
    tokens = ((match.start(), match.group()) for match in lexemes.finditer(mask)
              if match.start() not in protected)
    return tokens, ambiguous


def _not_operations(lexed: list, language: str) -> set:
    """Offsets where a table spelling names an operator or opens an operand."""
    tokens = _significant_tokens(lexed)
    namer = _OPERATOR_NAMERS.get(language)
    return {at for (at, _, value), (_, kind, before) in zip(tokens, [(0, None, "")] + tokens)
            if before == namer or _opens_an_operand(value, kind, before, language)}


def _references(text: str, language: str) -> set:
    """Offsets of a C++ `&&` laid out as a reference, not a connective."""
    if language not in _REFERENCE_LANGUAGES:
        return set()
    return {match.start() for match in _REFERENCES.finditer(text)}


def _significant_tokens(lexed: list) -> list:
    from pygments.token import Comment

    return [(at, kind, value) for at, kind, value in lexed
            if value.strip() and kind not in Comment]


def _opens_an_operand(value: str, kind, before: str, language: str) -> bool:
    """A `&&` or `||` with no operand on its left. `kind` and `before` are
    the token ahead of `value`."""
    if language not in _PREFIX_CONNECTIVES or value[:1] not in ("&", "|"):
        return False
    return not _ends_an_operand(kind, before, language)


def _ends_an_operand(kind, value: str, language: str) -> bool:
    from pygments.token import Keyword, Literal, Name

    families = (Name, Literal, Keyword.Constant, *((Keyword.Type,) if language == "rust" else ()))
    return value in _OPERAND_ENDS or any(kind in family for family in families)


def _code_masks(text: str, lexed: list, language: str) -> tuple[str, str]:
    mask, syntax = [" "] * len(text), [" "] * len(text)
    for at, kind, value in lexed:
        if _code_kind(kind, value, language):
            mask[at:at + len(value)] = value
        if _syntax_kind(kind):
            syntax[at:at + len(value)] = value
    return "".join(mask), "".join(syntax)


def _syntax_kind(kind) -> bool:
    from pygments.token import Keyword, Name, Number, Operator, Punctuation

    return any(kind in category for category in (Keyword, Name, Number, Operator, Punctuation))


def _syntax_depths(syntax: str) -> list:
    depth, tokens = 0, []
    for match in _SYNTAX.finditer(syntax):
        word = match.group()
        depth += {"(": 1, "[": 1, "{": 1}.get(word, 0)
        tokens.append((match.start(), word, depth))
        depth -= {")": 1, "]": 1, "}": 1}.get(word, 0)
    return tokens


def _close_angle(stack: list, index: int, tokens: list):
    depth = tokens[index][2]
    while stack and tokens[stack[-1]][2] > depth:
        stack.pop()
    if stack and tokens[stack[-1]][2] == depth:
        return stack.pop(), index
    return None


def _angle_pairs(tokens: list):
    stack = []
    for index, (_, word, depth) in enumerate(tokens):
        if word in (";", "{", "}"):
            _discard_angles(stack, tokens, depth)
        if word == "<":
            stack.append(index)
        elif word == ">":
            pair = _close_angle(stack, index, tokens)
            if pair is not None:
                yield pair


def _discard_angles(stack: list, tokens: list, depth: int) -> None:
    stack[:] = [index for index in stack if tokens[index][2] < depth]


def _type_prefix(tokens: list, start: int, typed: set) -> bool:
    if start and tokens[start - 1][0] in typed:
        return True
    if start >= 2 and tokens[start - 2][1] in _TYPE_CONTEXT:
        return True
    return False


def _angle_kind(syntax: str, tokens: list, start: int, end: int, typed: set, language: str) -> str:
    if _type_prefix(tokens, start, typed):
        return "type"
    inside = syntax[tokens[start][0] + 1:tokens[end][0]]
    if not _TYPE_ARGUMENTS.fullmatch(inside):
        return "comparison"
    if any(at in typed for at, _, _ in tokens[start:end]):
        return "type"
    return "type" if _java_type_tail(tokens, end, language) else "ambiguous"


def _java_type_tail(tokens: list, end: int, language: str) -> bool:
    if language != "java" or end + 1 >= len(tokens):
        return False
    return bool(re.fullmatch(r"\w+", tokens[end + 1][1]))


def _type_angles(syntax: str, lexed: list, language: str) -> tuple[set, set]:
    protected, ambiguous = set(), set()
    if language not in _ANGLE_LANGUAGES:
        return protected, ambiguous
    typed = _typed_offsets(lexed)
    tokens = _syntax_depths(syntax)
    for start, end in _angle_pairs(tokens):
        kind = _angle_kind(syntax, tokens, start, end, typed, language)
        _record_angles(tokens, start, end, kind, protected, ambiguous)
    return protected, ambiguous - protected


def _typed_offsets(lexed: list) -> set:
    """Tokens whose next `<` opens type arguments: a type, a builtin, a C++ cast."""
    from pygments.token import Keyword, Name

    return {at for at, kind, value in lexed
            if kind in Keyword.Type or kind in Name.Builtin or value in _CASTS}


def _record_angles(tokens: list, start: int, end: int, kind: str, protected: set, ambiguous: set) -> None:
    if kind == "type":
        protected.update(at for at, word, depth in tokens[start:end + 1]
                         if word in ("<", ">") and depth == tokens[start][2])
    if kind == "ambiguous":
        ambiguous.update((tokens[start][0], tokens[end][0]))


def _code_kind(kind, value: str, language: str) -> bool:
    from pygments.token import Keyword, Name, Operator, Punctuation

    if kind in Punctuation:
        return _operator_punctuation(value, language)
    return kind in Keyword or kind in Name.Builtin or kind in Operator


def _operator_punctuation(value: str, language: str) -> bool:
    """Pygments calls every Go operator punctuation, and Swift's `=`, so without
    this `a == b` and `a === b` grew no mutant in Swift. Only the `=` joins: a
    Swift `<` before a name is punctuation too, and there it opens a generic's
    angles as often as it compares (`Foo<Bar>`, `a<b`)."""
    return language == "go" or (language == "swift" and value == "=")


def _line_starts(text: str) -> list[int]:
    """The offset each line starts at, on the lines the diff's ranges number."""
    return list(accumulate((len(line) for line in source_lines(text, keepends=True)), initial=0))


def _tokens_by_line(text: str, language: str, changed: set[int] | None) -> dict:
    starts = _line_starts(text)
    by_line = defaultdict(list)
    tokens, ambiguous = _code_tokens(text, language)
    for at, token in tokens:
        line = bisect_right(starts, at)
        if changed is None or line in changed:
            if at in ambiguous:
                raise ToolError(f"ambiguous {language} angle syntax on line {line}: "
                                "cannot distinguish type arguments from comparisons")
            by_line[line].append((at - starts[line - 1], token))
    return by_line


def _mutants(text: str, changed_lines: set[int] | None, language: str) -> list[Mutant]:
    ops = {key.strip(): tuple(value.strip() for value in values)
           for key, values in _OPS.get(language, _OPS["typescript"]).items()}
    lines = source_lines(text)
    return [Mutant("", number, lines[number - 1], mutated, op)
            for number, tokens in sorted(_tokens_by_line(text, language, changed_lines).items())
            for mutated, op in _line_mutations(lines[number - 1], tokens, ops)]


def apply_mutant(text: str, mutant: Mutant) -> str:
    """`text` with the mutated line in place of line `mutant.line`. The line
    keeps its own ending (CRLF, CR, LF or none): rebuilt as LF, it changed a
    byte of a CRLF file outside what the mutant mutates."""
    lines = source_lines(text, keepends=True)
    lines[mutant.line - 1] = mutant.mutated + line_end(lines[mutant.line - 1])
    return "".join(lines)
