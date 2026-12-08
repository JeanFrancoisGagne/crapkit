"""Analysis shell: run lizard once over explicit file lists and read both ccn columns off it.

Lizard is always fed explicit files, never directories: its own walker descends
nested node_modules (measured hang on the first consumer repo).
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from contextlib import nullcontext
from pathlib import Path

from ._pygdefer import deferred_pygments

with deferred_pygments():  # lizard's Erlang reader would load pygments here
    import lizard
    from lizard_languages import get_reader_for as _lizard_reader_for
    from lizard_languages.python import PythonReader as _PythonReader
    from lizard_languages.typescript import TypeScriptReader as _TypeScriptReader

    from .lizardclike import CLikeReader as _CLikeReader
    from .lizardclike import register as _register_clike
    from .lizardcsharp import register as _register_csharp
    from .lizardgolike import register as _register_golike
    from .lizardjava import register as _register_java
    from .lizardkotlin import register as _register_kotlin
    from .lizardlinecomment import register as _register_line_comments
    from .lizardlua import register as _register_lua
    from .lizardpowershell import register as _register_powershell
    from .lizardpython import register as _register_python
    from .lizardruby import register as _register_ruby
    from .lizardrust import register as _register_rust
    from .lizardshell import register as _register_shell
    from .lizardswift import register as _register_swift
    from .lizardtypescript import LizardExtension as _TypeScriptExpressions
    from .lizardtypescript import mask_regexes, mask_templates, reads_templates, uses_type_syntax

from .cache import partition_by_cache, updated_cache
from .errors import InternalCheckError, ToolError
from .invariants import check_record
from .languages import LANGUAGE_EXTENSIONS
from .repotext import source_chars, unmarked_utf16
from .lizardcognitive import EndMarkerWord, continues_condition, mark_end_markers
from .lizardcognitive import LizardExtension as _Cognitive
from .merge import FunctionRecord, UnanalyzableFile
from .keys import bare_name

# lizard picks a reader by extension off a hardcoded list, and none of these is
# on it: `.rs` resolves to a reader that counts no `match` arm (lizard #494),
# `.py` to one that ends a def inside a signature that runs past its first `)`
# (crapkit #72), `.go` and `.zig` to one that reads a function type as a
# function, the C family's suffixes to readers that leave out unnamed and
# array parameters and every Objective-C argument, `.java` to one that hides
# the methods after an annotated local variable, `.swift` to one that reads
# `super.init(...)`, `r.get()` and `#fileID` as declarations and hides the
# functions after them, `.kt` and `.kts` to one that lists no expression-bodied
# function (lizard #493), `.rb` to one that lists no endless method and counts
# no `unless`, `.lua` to one that names every colon method after its table,
# `.cs` to one that refuses expression-bodied switch members, drops
# switch-expression arms and misnames property-getter branches, and
# `.sh` and `.ps1` resolve to nothing at all, which lizard answers with
# CLikeReader rather than a failure. In lizard's Java, Swift and
# JavaScript-family readers a `//` comment runs on into the next line after
# a backslash, as only C's does. All thirteen registrations belong HERE, at the
# module scope of the module a ProcessPoolExecutor child imports, or spawned
# workers measure with the readers lizard shipped and report plausible wrong
# numbers.
#
# lizardshell and lizardpowershell already register themselves on import, and
# lizardrust, lizardpython, lizardgolike, lizardclike, lizardjava, lizardswift,
# lizardkotlin, lizardruby, lizardlua, lizardcsharp and lizardlinecomment
# deliberately do not
# (rebinding a name in another package's namespace is not something an import
# should do quietly). Calling all thirteen keeps the wiring readable in one place
# and costs nothing: each is idempotent. lizardlinecomment goes last: its probe
# then checks the Java and Swift readers that lizardjava and lizardswift put in
# place, which inherit the comment rule from lizard's.
_register_rust()
_register_shell()
_register_powershell()
_register_python()
_register_golike()
_register_clike()
_register_java()
_register_swift()
_register_kotlin()
_register_ruby()
_register_lua()
_register_csharp()
_register_line_comments()

_POOL_THRESHOLD = 16

# From 0.9.0 the analysis numbers live in two tables: ANALYSIS_VERSIONS below,
# one per language, and coverage_format.READER_VERSIONS, one per coverage
# reader. A change that moves what crapkit reads (merge rules, extension set,
# record extraction, a coverage reader) raises the number of each language or
# reader it moves, and ANALYSIS_VERSION, the tables' revision, by one, in the
# same change. A new language enters at FIRST_ANALYSIS_VERSION and a new reader
# at FIRST_READER_VERSION, and neither raises anything: no existing function's
# score moves. The analysis cache keys each file on its own language's number,
# so a raise of the go number re-reads the Go files and serves the rest. All
# three are literals: tools/accuracy/change_control.py reads them with
# ast.literal_eval and imports no crapkit.
#
# ANALYSIS_VERSION is the tables' revision and no stamp source: the run record,
# the JSON version blocks, `--version --json` and change control read it, and
# no metric stamp is built from it. Through 0.8.1 the single number below was
# the whole rule and every marks file's one stamp, and its history follows.
# Version 13, 0.8.1's one bump, carries N22's coveragepy reader change:
# a coverage.py function region starts at the start_line the report writes.
# Version 14 raises python to 14: the Python reader ends an f-string where PEP 701
# ends it, so a same-quote nested f-string no longer hides the defs after it.
# Version 15 raises typescript, tsx and javascript to 14: `??`, `??=` and `?.`
# each count once in ccn and 0 in cognitive, and regex literals read as one token.
# Version 16 raises typescript, tsx and javascript to 15: functions end on their
# closing braces, later-line arrow bodies keep their decisions, generic
# declarations get a row, function/constructor types list no row, and a
# conditional type's `?` adds nothing to ccn or cognitive.
# Version 17 raises every coverage reader in READER_VERSIONS to 2: a function
# measured by several lanes scores the statements and branch arcs they ran
# together (exact for coverage.py and istanbul; per-line maximum for readers
# that keep no arcs), floored at the best single lane.
ANALYSIS_VERSION = 17
# 13: 0.8.1's one bump from 11; 12 was an unreleased step. The
#                       nesting column reads crapkit's cognitive pass in every
#                       language, and that pass charges each language's own structures,
#                       bodies with no braces included. The C family and Java read on
#                       readers that list the functions lizard hid and count every
#                       declared parameter; Swift, shell and PowerShell read their own
#                       syntax, PowerShell keywords in any case; and a `#` keeps the
#                       rest of a Rust line. CRAP cubes 1 - cov with two products, not
#                       pow, so every platform computes the same score. The Rust, Go and
#                       Zig readers read their own syntax: signatures, empty closures,
#                       let-else, function types, switch prongs and select. A `//`
#                       comment ends at its line outside C, C++ and Objective-C, a
#                       comment counts one line per LF, and the shell reader ends a
#                       heredoc line at LF only. An istanbul counter counts for the
#                       function whose span or body holds it by line and column, on the
#                       reader's lines, and a function its lane was told to leave out
#                       scores crap = ccn under the flag excluded. A coverage.py function
#                       region starts at the start_line the report writes, and a report
#                       without one is refused: coverage 7.6 to 7.13.0 write none, and
#                       the start read off the body gave a nested function its
#                       encloser's coverage. A source that opens with a UTF-16
#                       byte-order mark is scored, where it read as empty, and an
#                       identifier holding one of the five bytes cp1252 leaves undefined
#                       keeps its name (0x81 reads as U+0181), where it keyed as U+FFFD,
#                       `(anonymous)` or C's `if( x)` at ccn 1.
# 11: A Python def is named by its name token and names each enclosing def once.
#                       A Python def whose body sits on its colon line is listed and ends
#                       with that logical line, so the lines after it go back to its
#                       parent and a later def no longer carries its name. A file that
#                       ends inside a def's signature is refused under either reader.
#                       The cognitive pass starts a Python body after the colon that
#                       ends the signature, not at the def's first newline, so a body
#                       on the colon line counts toward cognitive and nesting and a
#                       signature's continuation lines no longer do. Measured over
#                       5,746 stdlib, site-packages and application files: 19 of
#                       123,320 rows move cognitive, 2 of them nesting too.
#                       A record marks a def whose body starts on its colon's line
#                       (inline_body); the cache's own `cache=5` drops records
#                       read before the mark existed. A JavaScript-family
#                       template literal ends at its own closing backtick; the
#                       cache's `cache=6` drops records read before that.
# 10: separate sibling JavaScript/TypeScript expression arrows.
# 9: a Python row's nesting is the depth the cognitive
#                          pass measured, not lizard's ND count of structures,
#                          so every cached .py record carries a count under the
#                          depth's name (a flat seven-`if` function read 7).
#                          The pass also reads a Python token's owner after
#                          lizard has, so the first token of the line that
#                          dedents out of a function is no longer charged to
#                          it: `cognitive` moves too for an outer function
#                          resuming after a nested `def`, for a last function
#                          followed by a module-level `if __name__`, and for
#                          one called at import right after its `def` (read as
#                          recursion). Measured on crapkit's own tree: 6 of
#                          5,258 rows. Python is the only language whose
#                          stored values move; ccn is untouched everywhere.
#                       8: shell blocks nest. `fi`, `done` and `esac` close what
#                          `if`, a loop keyword or `case` opened, `do`/`then`/`in`
#                          are free, and a bare `break` is not a labeled one, so
#                          every cached .sh and .bash record carries a cognitive
#                          score measured flat. Shell is the only language whose
#                          stored values move; ccn is untouched everywhere,
#                          shell included.
#                       7: a Rust `match` is a cognitive condition (+1 and the
#                          nesting it sits in), so every cached .rs record
#                          carries a cognitive score measured without it. Rust
#                          is the only language whose stored values move; ccn is
#                          untouched in every language, Rust included.
#                       6: five more C-family extension sets and .ps1/.psm1 are
#                          admitted, a C++ rvalue reference is no longer a
#                          cognitive condition, and source bytes decode utf-8
#                          then cp1252 instead of by machine locale

FIRST_ANALYSIS_VERSION = 13
# One number per key of languages.LANGUAGE_EXTENSIONS (tests/unit/test_analysis_versions.py
# holds the two equal and pins the values).
ANALYSIS_VERSIONS = {
    "typescript": 15,
    "tsx": 15,
    "javascript": 15,
    "python": 14,
    "swift": 13,
    "go": 13,
    "rust": 13,
    "shell": 13,
    "cpp": 13,
    "objectivec": 13,
    "vue": 13,
    "java": 13,
    "zig": 13,
    "powershell": 13,
    "csharp": 13,
    "php": 13,
    "kotlin": 13,
    "ruby": 13,
    "lua": 13,
    "scala": 13,
}

# The tokens the modified rule reacts to: lizard's three, Go's `select`, and the
# `=>` of a Zig switch prong. Membership is checked before anything else runs,
# so the common token pays one frozenset lookup.
_SWITCH_TOKENS = frozenset({"switch", "match", "case", "select", "=>"})

# The readers of the languages crapkit admits that have no `switch` statement.
# lizard's modified extension adds 1 for every `switch` token whatever the
# language, so a Python parameter or a Rust method named `switch` read as a
# block: `def pick(switch): return switch` scored ccn_mod 3. Exact class names,
# the discriminator lizardcognitive uses for the same reason.
_NO_SWITCH_READERS = frozenset({"PythonReader", "PythonSignatureReader", "RustReader",
                                "CorrectedRustReader", "ShellReader",
                                "RubyReader", "CorrectedRubyReader",
                                "LuaReader", "CorrectedLuaReader",
                                "KotlinReader", "CorrectedKotlinReader"})


def _switch_delta(token: str, reader, previous) -> int:
    """+1 for a switch-like block opener, -1 for one of its arms.

    `match` and `case` are soft keywords in Python: the same spelling is an
    identifier elsewhere, so the reader's own flags decide, exactly as lizard's
    modified extension decides; Scala goes through _ScalaCaseBlocks instead.
    `switch` is a name in the languages that have no switch statement. `select`
    is Go's switch over channel operations, a
    loop in shell and a name in most languages, so it opens a switch only for
    a reader that sets `_keyword_select`. A `=>` is an arm only for a reader that
    counted it in ccn_std, which `previous`, the token before it, decides.
    A reader whose switch arms carry no `case` sets `_modified_switch = False`,
    since no arm would take the opener's point back: PowerShell counts its
    arms by position.
    """
    if token == "case":
        return -int("case" in reader.conditions or getattr(reader, "_keyword_case", False))
    if token == "=>":
        return -_counted_prong(reader, previous)
    if token == "switch":
        return _opens_switch(reader)
    return int(getattr(reader, "_keyword_" + token, False))


def _counted_prong(reader, previous) -> int:
    """1 when the reader counted this `=>` as a prong in ccn_std (crapkit.lizardgolike)."""
    counts = getattr(reader, "counts_prong", None)
    return int(counts is not None and counts(previous))


def _opens_switch(reader) -> int:
    """1 when `switch` adds the point its arms each take back: not in a language
    with no switch statement, nor in one whose arms carry no `case`."""
    return int(type(reader).__name__ not in _NO_SWITCH_READERS
               and getattr(reader, "_modified_switch", True))


class _ModifiedDelta:
    """ccn_mod minus ccn_std, counted inside the standard pass.

    lizard's modified extension does one thing: add_condition(+1) on a
    switch/match opener and add_condition(-1) on each arm. It filters no tokens
    and reads nothing else, so the two columns differ by that sum and by nothing
    else, which made the second full tokenization of every file pure waste.
    """

    FUNCTION_INFO = {"modified_delta": {"caption": " Mod "}}

    def __call__(self, tokens, reader):
        if type(reader).__name__ in _CASE_BLOCK_READERS:
            yield from tokens  # _ScalaCaseBlocks counts Scala's delta ahead of lizard
            return
        context = reader.context
        previous = None
        for token in tokens:
            if token in _SWITCH_TOKENS:
                fn = context.current_function
                delta = _switch_delta(token, reader, previous)
                fn.modified_delta = getattr(fn, "modified_delta", 0) + delta
            previous = token
            yield token


# Scala's `case` arms sit in three blocks: a `match`'s, a partial function's (a
# `{` or a line-ending `:` whose first token is `case`) and a `catch`'s. lizard's
# ScalaReader counts every `case` and the `catch` word in ccn_std. Exact class
# names, as above.
_CASE_BLOCK_READERS = frozenset({"ScalaReader"})
_CASE_OWNERS = {"match": "match", "catch": "catch"}  # the word before a `{` -> what owns its arms
# A for's enumerators hold generators, and one may open with `case` (Scala 3
# Syntax Summary: Generator ::= ['case'] Pattern1 '<-' Expr): a pattern, no arm,
# whatever block the for sits in. They stand in a `{...}`, in a `(...)` or bare.
_BRACE_OWNERS = {**_CASE_OWNERS, "for": "for"}
# lizard's ScalaReader also counts `?` as a ternary and `do` as a decision. Scala
# has neither: `?` is a wildcard type, a method name or a third of `???`, and `do`
# follows the `while` or `for` that already paid (Scala 2's `do {} while`, too).
_WORD_DELTA = {"match": 1, "catch": -1, "?": -1, "do": -1}
# After Scala 3's `end`, a word only names the block it closes: `end match` opens
# none, and `end if`, `end while` and `end for` give back lizard's point.
_END_DELTA = {"if": -1, "while": -1, "for": -1}
_ARM_DELTA = {"match": -1, "catch": 0, "for": -1, "while": -1, None: -1}
_ENUMERATOR_ENDS = frozenset({"do", "yield"})  # end a for's bare enumerators
_HEADER_OWNERS = {"for": _ENUMERATOR_ENDS, "while": frozenset({"do"})}
_DECLARES = frozenset({"class", "object"})  # `case class P`: a type, no arm


class _ScalaCaseBlocks:
    """ccn_mod minus ccn_std for a Scala file, counted where the layout is still
    in the stream: ahead of lizard's `preprocessing`, which drops whitespace.
    Scala 3 ends a `match` or `catch` that has no braces by indentation alone.
    No extension between here and the reader holds a token back, so the function
    current at a token is the one `_ModifiedDelta` would have charged. The end
    markers it marks on the way in are read here and by the cognitive pass."""

    def __call__(self, tokens, reader):
        if type(reader).__name__ not in _CASE_BLOCK_READERS:
            yield from tokens
            return
        blocks = _CaseBlocks(reader.context)
        for token in mark_end_markers(tokens):
            blocks.step(token)
            yield token


class _CaseBlocks:
    """One Scala file's `case` blocks, read token by token with their columns.

    A `match` and a partial function are switches: the block counts once (+1)
    and each arm takes its point back (-1). A `catch`'s cases are its handlers,
    each one decision, and the `catch` word gives its point back. `case class`
    and `case object` take back lizard's point. Each delta goes to the function
    current when its token arrived, where lizard put that token's ccn_std point.
    `blocks` holds an [owner, arms' column, open `(`s] per open block; a
    brace's or a parenthesis's has no column. A for's enumerators are a block
    too, owned by "for", so a `case` among them is a pattern in a catch as well.
    """

    __slots__ = ("context", "blocks", "column", "line_start", "previous",
                 "pending", "parens", "header", "closed")

    def __init__(self, context) -> None:
        self.context = context
        self.blocks: list[list] = []
        self.column = 0  # where the next token starts on its line
        self.line_start = True
        self.previous = None  # the last token that is not whitespace or a comment
        self.pending = None  # (the token before a `case`, its column, its function) until the next token
        self.parens = 0  # open `(`s: a block opened inside a pair ends at its `)`
        self.header = None  # (kind, column) after `for` or `while` until its next token
        self.closed = None  # "for" or "while" when `)` or `}` just closed its header

    def step(self, token: str) -> None:
        """Charge what `token` settles. Whitespace and comments only move the column."""
        if token.isspace() or token.startswith(("//", "/*")):
            self.line_start = self.line_start or "\n" in token
            self._move(token)
            return
        self._settle(token)
        if self.line_start:
            self._outdent(token)
        _charge(self.context.current_function, self._own(token))
        self.previous, self.line_start = token, False
        self._move(token)

    def _move(self, token: str) -> None:
        cut = token.rfind("\n")
        self.column = self.column + len(token) if cut < 0 else len(token) - cut - 1

    def _settle(self, token: str) -> None:
        """Charge the pending `case`, which is an arm unless a type's name follows it."""
        if self.pending is None:
            return
        before, column, fn = self.pending
        self.pending = None
        _charge(fn, -1 if token in _DECLARES else self._arm(before, column))

    def _arm(self, before: str, column: int) -> int:
        opened = self._open(before, column)
        return opened + _ARM_DELTA[self.blocks[-1][0] if self.blocks else None]

    def _open(self, before: str, column: int) -> int:
        """Open the block an arm starts, if it starts one: 1 for a partial
        function's, which no word paid for."""
        if before in _CASE_OWNERS:  # Scala 3: `match` or `catch` with no brace
            self.blocks.append([before, column, self.parens])
            return 0
        if before == ":":  # a partial function passed with no brace, `xs.collect:`
            self.blocks.append(["match", column, self.parens])
            return 1
        if before == "{" and self.blocks[-1][0] is None:
            self.blocks[-1][0] = "match"
            return 1
        return 0

    def _outdent(self, token: str) -> None:
        """A line's first token closes the blocks without braces whose column it
        leaves, by `_leaves`."""
        blocks = self.blocks
        while blocks and _leaves(blocks[-1], self.column, token):
            blocks.pop()

    def _own(self, token: str) -> int:
        """Open or close what `token` opens or closes; return the point it gives or takes."""
        closed, self.closed = self.closed, None
        self._continue_header(token, closed)
        if isinstance(token, EndMarkerWord):
            return _END_DELTA.get(token, 0)
        self._step_token(token, closed)
        return _WORD_DELTA.get(token, 0)

    def _continue_header(self, token: str, closed: str | None) -> None:
        if self.header is not None:
            self._enumerators(token)
        elif _reopens_while(closed, token):
            self.blocks.append(["while", self.column, self.parens])

    def _step_token(self, token: str, closed: str | None) -> None:
        if token in _ENUMERATOR_ENDS:
            self._yield(token, closed)
            return
        step = _STEPS.get(token)
        if step is not None:
            step(self)

    def _enumerators(self, token: str) -> None:
        """The token after a `for` or `while` says where its header stands: in
        the `(` it opens, up to that pair's `)`; in a `{`, which `_brace` gives
        to a `for`; or bare up to its `do` or `yield`."""
        kind, column = self.header
        self.header = None
        if token == "(":
            self.blocks.append([kind, None, self.parens + 1])
        elif kind != "for" or token != "{":
            self.blocks.append([kind, min(column, self.column), self.parens])

    def _brace(self) -> None:
        self.blocks.append([_BRACE_OWNERS.get(self.previous), None, self.parens])

    def _close(self) -> None:
        """A `}` closes the blocks without braces inside it, then its own."""
        blocks = self.blocks
        while blocks and blocks[-1][1] is not None:
            blocks.pop()
        if blocks and blocks.pop()[0] == "for":
            self.closed = "for"

    def _paren(self) -> None:
        self.parens += 1

    def _unparen(self) -> None:
        """A `)` closes the blocks opened inside its pair: a for's or while's
        header, or a `match` with no braces passed as an argument."""
        self.parens = max(self.parens - 1, 0)
        blocks, popped = self.blocks, None
        while blocks and blocks[-1][2] > self.parens:
            popped = blocks.pop()
        if _closed_header(popped):
            self.closed = popped[0]

    def _case(self) -> None:
        self.pending = (self.previous, self.column, self.context.current_function)

    def _for(self) -> None:
        self.header = ("for", self.column)

    def _while(self) -> None:
        self.header = ("while", self.column)

    def _yield(self, token: str, closed: str | None) -> None:
        """A `do` or `yield` ends the bare header it follows; one right after a
        closed `for (...)`, `for {...}` or `while (...)` belongs to that header,
        not an enclosing bare `for`."""
        if token in _HEADER_OWNERS.get(closed, ()):
            return
        blocks = self.blocks
        if blocks and _ends_bare_header(blocks[-1], self.parens, token):
            blocks.pop()


# What a token opens or closes in _CaseBlocks; every other token only charges.
_STEPS = {"{": _CaseBlocks._brace, "}": _CaseBlocks._close, "(": _CaseBlocks._paren,
          ")": _CaseBlocks._unparen, "case": _CaseBlocks._case,
          "for": _CaseBlocks._for, "while": _CaseBlocks._while}


def _reopens_while(closed: str | None, token: str) -> bool:
    """In Scala 3 `while (a) && (b) do ...`, an operator after `)` continues
    the bare while condition rather than starting its body."""
    return closed == "while" and continues_condition(token)


def _closed_header(block) -> bool:
    """True for a parenthesized `for (...)` or `while (...)` header closed by `)`."""
    return block is not None and block[1] is None and block[0] in _HEADER_OWNERS


def _ends_bare_header(block: list, parens: int, token: str) -> bool:
    """Whether `token` (`do` or `yield`) closes bare header `block` at `parens`."""
    owner, arms, opened = block
    return arms is not None and opened == parens and token in _HEADER_OWNERS.get(owner, ())


def _charge(fn, delta: int) -> None:
    if delta:
        fn.modified_delta = getattr(fn, "modified_delta", 0) + delta


def _leaves(block: list, column: int, token: str) -> bool:
    """Whether a line starting at `column` with `token` ends `block`. A brace's
    block (no column) ends only at its `}`. At a match's or catch's column only
    another `case` stays in. Bare enumerators or while conditions stand at one
    column, so only a line left of it ends them unless `token` is their end."""
    owner, arms, _ = block
    if arms is None or column > arms:
        return False
    ends = _HEADER_OWNERS.get(owner)
    if ends is not None:
        return column < arms and token not in ends
    return column < arms or token != "case"


class _ReaderLookahead:
    """Hand the reader each raw token before any extension counts it.

    lizard's extensions see a token before the reader's state machine does, so a
    reader that learns from a token that the function it opened was never one
    (a Go or Zig function type: crapkit.lizardgolike) learns it after that
    token's condition, nesting and line went to the wrong function. A reader
    with a `peek` method gets the token here first, newlines and comments
    included. Every other reader pays one attribute read per file.
    """

    def __call__(self, tokens, reader):
        peek = getattr(reader, "peek", None)
        if peek is None:
            yield from tokens
            return
        for token in tokens:
            peek(token)
            yield token


class _CreationOrder:
    """Keep declaration order when nested functions finish before their parents."""

    def __call__(self, tokens, reader):
        context = reader.context
        original = context.try_new_function
        sequence = 0

        def create(name):
            nonlocal sequence
            original(name)
            sequence += 1
            context.current_function.crapkit_creation = sequence

        context.try_new_function = create
        try:
            yield from tokens
        finally:
            context.try_new_function = original


# --- a Python def no reader finished (#72) -----------------------------------------
#
# lizard 1.24.0's PythonReader ended a def inside its own signature when the
# signature ran past its first `)`: a return annotation opened on the def line,
# or a line break after a default such as `()`. The def read as two lines at ccn
# 1 whatever its body held and passed every gate on that reading.
# crapkit.lizardpython reads those signatures to the body's colon. Measured on
# 6,866 stdlib, site-packages and consumer files: all 59 defs lizard cut off read
# their full span, and of the defs lizard read whole only the 20 nested inside a
# cut-off def changed, each gaining its parent's name as a prefix (one of them
# also scores 1 lower on cognitive).
#
# This check stays as the net under that reader. A def read to its body has a
# `:` at bracket depth 0 with a token after it; one cut off in its signature has
# not. A def the reader still cannot finish is refused, never scored at ccn 1.
#
# The net counts from the `def` keyword, a token no reader renames, so where it
# starts does not depend on how the reader names the def. It has to hold under
# lizard's stock reader too, which is what runs once crapkit.lizardpython
# retires: that reader names a PEP 695 def after the `]` or `:` before its `(`,
# so a count started at the function's first token began at depth -1 or on a
# colon.
#
# A file that ends inside a signature leaves that def pending, and lizard lists
# a pending def only when an enclosing def is popped at the end of the file. A
# nested one was refused that way; a top-level one, or a method, was never
# listed, and the file scored as if the def were not there. The net lists the
# def whose signature is still open when the tokens run out.
_DEPTH_CHANGE = {"(": 1, "[": 1, "{": 1, ")": -1, "]": -1, "}": -1}


class _DefSignatures:
    """One file's walk from each `def` keyword to its body colon.

    `depth` is None between signatures and counts the brackets open since the
    `def` inside one. The function current at the depth-0 colon has reached
    its body only if it also owns the next token: one the reader cut off has
    ended by then, and the token belongs to its parent.

    `crapkit_body` turns False on a function first seen inside a signature
    and True once its body is reached. A function already read to its body
    keeps True when the rest of a cut-off child's signature is charged to it.
    A function some other reader produced never gets the attribute, which is
    what keeps `_unread_defs` to Python.

    `crapkit_inline_body` is True on a def whose first body token sits on the
    colon's line, or behind a backslash that joins the colon's line to the
    next: coverage.py reads such a body as the `def` statement itself
    (FunctionRecord.inline_body).

    `signature_owner` is the last def current at a signature token. A file
    that ends before that signature's colon leaves its def pending, and lizard
    lists a pending def only when an enclosing def is popped at the end of the
    file. `finish` lists it, so the net names it either way. The stock reader
    charges the rest of a top-level def's cut-off signature to the file's
    global pseudo function, which is no def and never becomes the owner: the
    def it cut off is listed already, and the net names that one.

    `bodied` holds each def current at a body colon. A reader that never ends
    one leaves it off lizard's list, with no row for `_unread_defs` to judge:
    the stock reader does it to a def whose body sits on its colon line, and
    crapkit's reader did it to every def from a bracketed default on under
    lizard 1.24.2 (lizardpython, "Defaults that open a bracket"). `ended`
    holds each function lizard ended, listed or not: a `#lizard forgive`
    comment has lizard end a def and leave it off the list, which is lizard's
    call and no reader's failure.
    """

    def __init__(self, context):
        self.context = context
        self.depth = None
        self.colon_owner = None
        self.colon_line = 0
        self.signature_owner = None
        self.bodied = []
        self.ended = []
        _note_ends(context, self.ended)

    def step(self, token: str) -> None:
        fn = self.context.current_function
        if self.colon_owner is not None:
            self._settle_colon(fn, token)
        if self.depth is not None:
            self._signature(fn, token)
        elif token == "def":
            self.depth, self.signature_owner = 0, None

    def finish(self) -> None:
        """List each def lizard did not, unread: the one the file ended inside
        of its signature, else each one past its body colon that lizard never ended.

        In a file that ends inside a signature, lizard's end-of-file pops end
        that pending def in its parent's place, so the parent is never ended
        although it was read; the def the file ended in already refuses the file.
        """
        listed = self.context.fileinfo.function_list
        if self.depth is not None:
            if self.signature_owner is not None and self.signature_owner not in listed:
                listed.append(self.signature_owner)
            return
        for fn in self._never_ended(listed):
            fn.crapkit_body = False
            listed.append(fn)

    def _never_ended(self, listed: list) -> list:
        """The defs in `bodied` lizard neither ended nor listed, each once, in file order."""
        seen = {id(fn) for fn in [*self.ended, *listed, self.context.global_pseudo_function]}
        stranded = {}
        for fn in self.bodied:
            if id(fn) not in seen:
                stranded[id(fn)] = fn
        return list(stranded.values())

    def _settle_colon(self, fn, token: str) -> None:
        if fn is self.colon_owner:
            fn.crapkit_body = True
            fn.crapkit_inline_body = token == "\\\n" or self.context.current_line == self.colon_line
        self.colon_owner = None

    def _signature(self, fn, token: str) -> None:
        # A parent the stock reader hands the rest of a cut-off signature to
        # was read to its body already, and keeps that.
        fn.crapkit_body = getattr(fn, "crapkit_body", False)
        if fn is not self.context.global_pseudo_function:
            self.signature_owner = fn
        if token == ":" and self.depth == 0:
            self.colon_owner, self.depth = fn, None
            self.colon_line = self.context.current_line
            self.bodied.append(fn)
        else:
            self.depth += _DEPTH_CHANGE.get(token, 0)


def _note_ends(context, ended: list) -> None:
    """Append each function lizard ends to `ended`, whether lizard lists it or not.

    lizard's FileInfoBuilder ends a function only in `end_of_function`, which
    it calls on itself, so a wrapper bound to this one file's builder sees each end.
    """
    end = context.end_of_function

    def end_of_function():
        ended.append(context.current_function)
        end()

    context.end_of_function = end_of_function


class _PythonBodies:
    """Mark every Python function whose body lizard reached.

    Reads a token's owner after lizard has, the way the cognitive pass does:
    the name token is what creates the function, and the line that ends one
    was charged to its parent by `preprocess`, upstream of here, before the
    token arrived. Sits behind `line_counter`, so no whitespace or newline
    token reaches it and any token after the body colon is body. The cognitive
    pass starts a body at that same token but keeps its own count
    (lizardcognitive._signature_token): it sits ahead of `preprocess`, whose
    soft-keyword lookahead hands it the tokens of a `match` line before they
    reach here.
    """

    def __call__(self, tokens, reader):
        if not isinstance(reader, _PythonReader):
            yield from tokens
            return
        signatures = _DefSignatures(reader.context)
        for token in tokens:
            yield token
            signatures.step(token)
        signatures.finish()  # after lizard's own end-of-file pops, which run upstream


# Where str.splitlines ends a line and the source does not. decode_source has
# already turned every CR into an LF, so LF is the only line end left.
_NOT_LINE_ENDS = dict.fromkeys(map(ord, "\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029"), " ")


class _LineEndComments:
    """What lizard's comment_counter asks of a reader, with a comment's
    characters that str.splitlines breaks at, and the source does not, read
    as spaces.

    comment_counter charges a comment one line per str.splitlines line. A
    comment holding a form feed, a \\x1c or a U+2028 pushed every function
    below it down a line, and a span pushed onto the next function joined that
    function's coverage. Code tokens count LF alone; now comments do too.
    """

    __slots__ = ("_reader",)

    def __init__(self, reader) -> None:
        self._reader = reader

    @property
    def context(self):
        return self._reader.context

    def get_comment_from_token(self, token):
        comment = self._reader.get_comment_from_token(token)
        return comment if comment is None else comment.translate(_NOT_LINE_ENDS)


def _comment_counter(tokens, reader):
    return lizard.comment_counter(tokens, _LineEndComments(reader))


def _chain(cognitive_index: int) -> list:
    """lizard's standard extensions with cognitive spliced in at one index.

    Index 0 puts cognitive ahead of lizard's own `preprocessing`, which is where
    it has to sit for Python: `preprocessing` strips the whitespace tokens the
    python indent rules read, and behind it a 6-branch function scores 6 instead
    of 10. The delta comes last either way, where the modified pass used to sit.
    lizard's comment_counter goes behind `_LineEndComments`; `index` raises on a
    lizard that no longer lists it.

    lizard's ND extension is not in it: the `nesting` column is the depth the
    cognitive pass measures (see lizardcognitive), and ND's own count read
    three nested loops as 2 and a Go condition with three operators as 4.
    """
    extensions = lizard.get_extensions([])
    extensions[extensions.index(lizard.comment_counter)] = _comment_counter
    extensions.insert(cognitive_index, _Cognitive())
    return [_TypeScriptExpressions(), _ReaderLookahead(), _ScalaCaseBlocks(), *extensions, _ModifiedDelta(),
            _PythonBodies(), _CreationOrder()]


# Two chains, built once per process each, not once per file: 14k files paid 14k
# chain builds. Every extension keeps its state in the generator frame __call__
# opens, so one chain serves every file of its kind.
_EXTENSIONS = _chain(0)
_PREPROCESSED_EXTENSIONS = _chain(1)

# lizard's SwiftReplaceLabel.preprocess RETURNS a list where the other seven
# preprocessors YIELD: it runs list() over its input, so every extension AHEAD of
# `preprocessing` is drained to exhaustion before lizard has split the file into
# functions. An extension at index 0 counts the whole file against one
# placeholder FunctionInfo, and every real function comes out at 0. SwiftReader
# and KotlinReader are the only two of lizard's 27 readers that inherit that
# preprocessor, so only these suffixes take the second chain.
_DRAINED_READER_SUFFIXES = (".swift", ".kt", ".kts")


def _extensions_for(rel_path: str) -> list:
    if rel_path.lower().endswith(_DRAINED_READER_SUFFIXES):
        return _PREPROCESSED_EXTENSIONS
    return _EXTENSIONS


def _parameter_count(fn) -> int:
    """The count a crapkit reader kept (lizardclike's `crapkit_params`), else one
    per parameter name lizard read."""
    count = getattr(fn, "crapkit_params", None)
    return len(fn.parameters) if count is None else count


def _record(rel_path: str, fn, occurrence: int = 0) -> FunctionRecord:
    """One function's numbers, checked against their documented bounds before
    anything can store them (`invariants.check_record`)."""
    std = fn.cyclomatic_complexity
    mod = std + (getattr(fn, "modified_delta", 0) or 0)
    record = FunctionRecord(
        path=rel_path,
        long_name=fn.long_name,
        start=fn.start_line,
        end=fn.end_line,
        ccn_std=std,
        ccn_mod=mod,
        ccn=min(std, mod),
        nloc=fn.nloc,
        params=_parameter_count(fn),
        nesting=getattr(fn, "cognitive_nesting", 0) or 0,
        cognitive=getattr(fn, "cognitive_complexity", 0) or 0,
        occurrence=occurrence,
        inline_body=int(getattr(fn, "crapkit_inline_body", False)),
    )
    check_record(record)
    return record


# How many colliding names one warning prints before it stops. A generated file
# can hold hundreds; the point is that the file needs looking at, not the list.
_NAMES_SHOWN = 5


def _colliding_names(records: list[FunctionRecord]) -> list[str]:
    """Names this file gives to more than one function, in first-seen order.

    Anonymous functions are exempt from the line. lizard calls every one of them
    `(anonymous)`, so a file with two arrow callbacks collides by construction
    and the line would name nothing anyone could act on. They take the same
    ordinal keys as any other twin; `keys.handles` already addresses them as
    `(anonymous)#N`.
    """
    seen: set[str] = set()
    colliding: dict[str, None] = {}
    for record in records:
        if bare_name(record.long_name) and record.long_name in seen:
            colliding[record.long_name] = None
        seen.add(record.long_name)
    return list(colliding)


def _note_twin_keys(rel_path: str, records: list[FunctionRecord]) -> None:
    """One stderr line for a file that gives one name to more than one function.

    Information, not a warning. Until 0.4.2 it was the second: a mark keyed on
    (path, long_name) meant one twin owned the key and the rest were neither
    marked nor gated, which is the loss this announced. `keys` ends that by
    giving each twin its own ordinal, so the line now says what a reader will
    see in `crapkit-ratchet.tsv` and nothing is lost.

    Still printed, because a `#2` appearing in a committed marks file is
    otherwise unexplained. C makes the shape ordinary — both arms of an `#ifdef`
    fork are textually present — and so does Python, whose method long_names
    carry no class.

    Printed by the parent process only. A pool worker's stderr is its own,
    unreconfigured stream (#31), so workers return records and stay silent.
    """
    names = _colliding_names(records)
    if not names:
        return
    print(f"crapkit: {rel_path} defines {_listed(names)} more than once; each one takes "
          f"its own ratchet key - the first as written, later ones suffixed #2, #3 in "
          f"file order", file=sys.stderr)


# How many files one batch's twin-key notes name before counting the rest, the
# cap _note_unanalyzable keeps. The first run after an analysis version bump
# analyzes every file again, and on a large consumer repo that printed 1,021
# notes over the lane progress lines.
_TWIN_FILES_NAMED = 5


def _note_twin_files(fresh: dict[str, list[FunctionRecord]]) -> None:
    """The twin-key note for the first five such files in path order, then one
    line counting the rest."""
    noted = [path for path, records in sorted(fresh.items()) if _colliding_names(records)]
    for path in noted[:_TWIN_FILES_NAMED]:
        _note_twin_keys(path, fresh[path])
    if len(noted) > _TWIN_FILES_NAMED:
        print(f"crapkit: ... and {len(noted) - _TWIN_FILES_NAMED} more file(s) define a name "
              f"more than once", file=sys.stderr)


def _listed(names: list[str]) -> str:
    if len(names) <= _NAMES_SHOWN:
        return ", ".join(names)
    return f"{', '.join(names[:_NAMES_SHOWN])} and {len(names) - _NAMES_SHOWN} more name(s)"


def _file_records(rel_path: str, functions) -> list[FunctionRecord]:
    """Pure, and silent: this runs inside pool workers, whose stderr is not the
    parent's. The twin-key note is the caller's to print."""
    counts, occurrences = {}, {}
    for fn in sorted(functions, key=lambda fn: fn.crapkit_creation):
        counts[fn.start_line] = counts.get(fn.start_line, 0) + 1
        occurrences[id(fn)] = counts[fn.start_line]
    return [_record(rel_path, fn, occurrences[id(fn)]) for fn in functions]


def _unread_defs(functions) -> list:
    """The Python functions `_PythonBodies` never saw a body token for."""
    return [fn for fn in functions if getattr(fn, "crapkit_body", True) is False]


def _unread_reason(rel_path: str, unread: list) -> str:
    named = ", ".join(f"{rel_path}:{fn.start_line} {fn.long_name}" for fn in unread)
    return (f"{rel_path}: the Python reader reached no body for {len(unread)} def(s): {named}; "
            f"a def read no further than its signature would score ccn 1 whatever its body "
            f"holds, so the file is not scored. Check that the file parses (a signature cut "
            f"off at the end of the file reads this way); if it does, report the signature at "
            f"https://github.com/JeanFrancoisGagne/crapkit/issues")


def _unmarked_reason(rel_path: str, order: str) -> str:
    return (f"{rel_path}: the file reads as {order} with no byte-order mark (a NUL at every "
            f"other byte), and the scorer reads UTF-16 only behind its mark, so the file is not "
            f"scored. Save it as UTF-8, or as UTF-16 with its byte-order mark")


def _trusted_records(rel_path: str, analysis) -> list[FunctionRecord]:
    """Records for a file that was read, every function of it to its body.

    A file with a def the reader never finished takes the unanalyzable road,
    named on every run and scored as zero functions, not a ccn-1 reading of
    that def: scoring it would pass the gate on a number that means nothing,
    and ending the run over one file is what 0.7.1 stopped (_note_unanalyzable).
    Every such def in the file is named at once. So does a file `_Analyzer`
    did not read because it is UTF-16 with no byte-order mark.
    """
    order = getattr(analysis, "crapkit_unmarked", None)
    if order:
        return UnanalyzableFile(_unmarked_reason(rel_path, order))
    unread = _unread_defs(analysis.function_list)
    if unread:
        return UnanalyzableFile(_unread_reason(rel_path, unread))
    return _file_records(rel_path, analysis.function_list)


# --- how a source file's bytes become text -------------------------------------
#
# lizard opens a source file with `io.open(path, 'r')` and no encoding, so the
# MACHINE'S LOCALE decides what a repo scores. Measured on one function,
# `function Write-Café`, written once as UTF-8 and once as cp1252, read on a
# cp1252 interpreter and on a UTF-8 one:
#
#     source     cp1252 reader        utf-8 reader
#     utf-8      no function at all   Write-Café
#     cp1252     Write-Café           Write-Caf
#
# The empty cell is not a rounding error: `é` arrives as `Ã` plus `©`, the `©`
# is no word character, and the declaration stops being one. The ratchet keys on
# path::long_name, so those are three different rows for one commit, and a
# Windows developer and a Linux CI cannot see each other's baseline.
#
# utf-8 first, cp1252 second. That is the whole rule and it is fixed rather
# than environmental: all four cells above read `Write-Café`. The fallback is
# cp1252 rather than latin-1 because Windows PowerShell 5.1 writes cp1252, and
# because latin-1 decodes every byte and so can never say it was wrong.
#
# cp1252 leaves five bytes undefined: 0x81, 0x8D, 0x8F, 0x90 and 0x9D. A cp932,
# cp936 or cp1251 source holds them inside identifiers, and read as U+FFFD, no
# word character, the identifier split in two: `function Write-Caf\x81` scored
# no function, and a Python `def caf\x81(x)` scored one named `\ufffd( x )`.
# Each reads as the letter U+01NN instead, NN the byte (0x81 is `Ɓ`), so the
# identifier stays one token and names the function. No cp1252 file can spell
# those five letters, so no name read here collides with one the file wrote.
#
# UTF-16 is read when a byte-order mark says so, which is how `Out-File` and
# the ISE write it. Decoded as cp1252 it was NUL-separated text that scored no
# function with nothing said, and the pre-commit gate passed a ccn-8 function
# in it that it refused in UTF-8. No mark can name a function in such a file,
# since none was ever scored, so reading it moves no recorded number.
#
# UTF-16 with no mark cannot be told from other bytes by a decode, and read as
# UTF-8 or cp1252 it is the same NUL-separated text. `repotext.unmarked_utf16`
# names it from those NULs, and `_Analyzer` hands such a file to no reader: it
# is an unread file, which every gate fails on, naming it. Read as text, such
# a file scored no function in any language but Objective-C, whose reader made
# one garbled row out of the NULs, so no function a developer wrote moves and
# the analysis version stays.
#
# repotext.source_chars holds the rule; this block is why it is the rule.


def decode_source(raw: bytes) -> str:
    """Source bytes as text, decoded by content rather than by machine locale.

    The single rule for every path into lizard: a file on disk, and a staged
    blob the pre-commit gate never writes down. Those two must agree or the
    gate judges different content than the inventory scores.

    Line endings are normalized the way `io.open(path, 'r')` normalized them,
    because that is what lizard did and every recorded line number and NLOC in
    every cache depends on it: a lone `\\r` left in the stream is one more
    whitespace token, not one more line.
    """
    return source_chars(raw).replace("\r\n", "\n").replace("\r", "\n")


def read_source(path: str) -> str:
    return decode_source(Path(path).read_bytes())


def _install_decoder() -> None:
    """Point lizard's own file read at `read_source`. Idempotent.

    A rebind rather than a replacement for `FileAnalyzer.__call__`, so lizard
    keeps the IOError branch that answers a file deleted mid-run with an empty
    result instead of a traceback, and keeps reading each file exactly once.
    `lizard.py` binds `auto_read` into its own module namespace at import, and
    `FileAnalyzer.__call__` resolves it there on every call.

    Raises when that name is gone, which is what a lizard release that reads
    source some other way would look like. Loud beats an attribute nobody
    reads and a decode that silently went back to the locale's.
    """
    if not hasattr(lizard, "auto_read"):
        raise RuntimeError(
            f"crapkit.analyze._install_decoder() found no lizard.auto_read to "
            f"rebind: lizard {lizard.version} reads source some other way. "
            f"Rewrite this against the new mechanism; leaving it undone makes "
            f"every non-ASCII file score by the machine's locale.")
    lizard.auto_read = read_source


# The reader for each suffix crapkit maps itself, consulted before lizard's
# lookup: a lowercased suffix (".hh") to a lizard reader class. lizard picks a
# reader only for a suffix some reader's `ext` declares and answers any other
# with CLikeReader, silently. `languages.LANGUAGE_EXTENSIONS` says which
# suffixes a language claims; a claimed suffix no lizard reader declares gets
# its entry here, and an entry is a claim crapkit makes and tests like a reader:
# test_reader_registration holds every claimed suffix to a declared reader. The
# reader also keys the analysis cache (`_analysis_key`), so an entry that moves
# an admitted suffix to another reader misses the records the old one wrote.
_SUFFIX_READERS: dict[str, type] = {
    ".hh": _CLikeReader,
    ".hxx": _CLikeReader,
    ".ipp": _CLikeReader,
    ".mts": _TypeScriptReader,
    ".cts": _TypeScriptReader,
}


def _reader_for(path: str):
    """crapkit's table first, then lizard's lookup, on one alias of the path.

    Lizard's extension regex cannot cross LF; only its selector needs an alias.
    File reads, parser context and returned records retain the original path.
    The reader class also owns cache identity, so prior fallback rows miss.
    """
    alias = path.replace("\n", "\ufffd")
    _, dot, suffix = alias.rpartition(".")
    return _SUFFIX_READERS.get(dot + suffix.lower()) or _lizard_reader_for(alias)


_install_decoder()
lizard.get_reader_for = _reader_for


class _Analyzer(lizard.FileAnalyzer):
    """lizard's FileAnalyzer, handing a JavaScript-family reader its source with
    the template-literal characters its tokenizer misreads blanked.

    Every path into lizard comes through here: a file on disk
    (`FileAnalyzer.__call__` reads it and calls this method), a staged blob and
    a verified worker input. Text that is UTF-16 with no byte-order mark goes
    to no reader: the result carries its byte order for `_trusted_records`.
    """

    def analyze_source_code(self, filename, code):
        order = unmarked_utf16(code)
        if order:
            return _unread_utf16(filename, order)
        if reads_templates(lizard.get_reader_for(filename)):
            code = mask_templates(mask_regexes(code))
        return super().analyze_source_code(filename, code)


def _unread_utf16(filename: str, order: str):
    """lizard's result for a file it read no function from, marked with the
    byte order of the UTF-16 it holds with no byte-order mark."""
    info = lizard.FileInformation(filename, 0, [])
    info.crapkit_unmarked = order
    return info


def analyze_one(args: tuple[str, str]) -> tuple[str, list[FunctionRecord]]:
    abs_path, rel_path = args
    try:
        analysis = _Analyzer(_extensions_for(rel_path))(abs_path)
        return rel_path, _trusted_records(rel_path, analysis)
    except InternalCheckError:
        raise  # crapkit's own number broke its bound: a stop, never a refused file
    except Exception as exc:  # loud and counted, never fatal: see _note_unanalyzable
        return rel_path, UnanalyzableFile(f"lizard failed on {rel_path}: {exc}")


def analyze_source(rel_path: str, code: str, *, note: bool = True) -> list[FunctionRecord]:
    """The records analyze_one would produce for a file holding `code`.

    analyze_source_code is what FileAnalyzer.__call__ runs once it has read the
    file, so nothing about the analysis depends on whether the source arrived
    from the disk or from a git blob the caller already holds; rel_path picks
    the language, and with it the extension chain, exactly as the path on disk did.
    NOTE=False leaves an unreadable file unannounced, for a caller that reads a
    half-typed edit on purpose.
    """
    records = _source_records(rel_path, code)
    if isinstance(records, UnanalyzableFile):
        if note:
            _note_unanalyzable({rel_path: records})
        return records
    _note_twin_keys(rel_path, records)
    return records


def analyze_sources(sources: dict[str, str]) -> dict[str, list[FunctionRecord]]:
    """analyze_source over a batch of (rel_path -> code), noted once for the batch.

    The hook reads a commit's staged blobs through this. Noted one file at a
    time, two refused files printed two `1 file(s) could not be tokenized` counts
    and every file with twins took a line, where the pooled arm prints one count
    and names five files: the same commit read two ways either side of the pool
    threshold.
    """
    fresh = {rel_path: _source_records(rel_path, code) for rel_path, code in sources.items()}
    _note_batch(fresh)
    return fresh


def _source_records(rel_path: str, code: str) -> list[FunctionRecord]:
    """The records for `code` read as `rel_path`, or its refusal; silent."""
    try:
        analyzer = _Analyzer(_extensions_for(rel_path))
        analysis = analyzer.analyze_source_code(rel_path, code)
        return _trusted_records(rel_path, analysis)
    except InternalCheckError:
        raise
    except Exception as exc:  # per-file, exactly as in analyze_one; the hook keeps going
        return UnanalyzableFile(f"lizard failed on {rel_path}: {exc}")


def content_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fingerprint() -> str:
    """cache=10: each entry's key names the analysis number of its file's
    language, and the fingerprint names no analysis number, so a raise of one
    language's number re-reads that language's files alone, and a new crapkit
    version still drops every record. A cache=9 entry was keyed under the one
    ANALYSIS_VERSION.
    cache=9: a UTF-16 file with no byte-order mark is an unread file, where a
    cache=8 record holds it as no function and a warm run would keep it silent.
    cache=8: a byte cp1252 leaves undefined reads as a letter, where a cache=7
    record read U+FFFD and split the identifier holding it. cache=7: a UTF-16
    file with a byte-order mark is decoded as UTF-16, where a cache=6 record
    holds it as no function. cache=6: a JavaScript-family template literal ends
    at its own closing backtick, which a cache=5 record's reader did not do;
    cache=5 added inline_body."""
    from . import __version__
    return f"crapkit={__version__};lizard={lizard.version};cache=10"


def analysis_version_of(rel_path: str) -> tuple[tuple[str, int], ...]:
    """The (language, number) pair of every language that claims the path's
    suffix, sorted: one pair as a rule, none for a suffix no language claims.
    The suffix folds case, as lizard's reader pick and a scope's match do."""
    lowered = rel_path.lower()
    return tuple(sorted((language, ANALYSIS_VERSIONS[language])
                        for language, suffixes in LANGUAGE_EXTENSIONS.items()
                        if lowered.endswith(suffixes)))


def _analysis_key(path: str, digest: str) -> str:
    """Bytes are reusable only under the same reader, extension chain and
    analysis number of each language that claims the path."""
    reader = lizard.get_reader_for(path) or lizard.get_reader_for("fallback.c")
    chain = int(_extensions_for(path) is _PREPROCESSED_EXTENSIONS)
    numbers = ",".join(f"{language}-analysis={number}"
                       for language, number in analysis_version_of(path))
    return (f"{reader.__module__}.{reader.__qualname__}:{chain}:{int(uses_type_syntax(path))}:"
            f"{numbers}:{digest}")


_CACHED_TYPES = (str, str) + (int,) * (len(FunctionRecord._fields) - 2)


def _cached_record(values) -> FunctionRecord:
    if not isinstance(values, list) or len(values) != len(_CACHED_TYPES):
        raise ValueError("cached function fields must be a record list")
    if any(type(value) is not expected for value, expected in zip(values, _CACHED_TYPES)):
        raise ValueError("cached function fields have invalid types")
    return _in_range(FunctionRecord(*values))


def _in_range(record: FunctionRecord) -> FunctionRecord:
    if record.occurrence < 0:
        raise ValueError("cached function occurrence must be nonnegative")
    if record.inline_body not in (0, 1):
        raise ValueError("cached function inline_body must be 0 or 1")
    return record


def _cached_rows(rows) -> list[FunctionRecord]:
    if not isinstance(rows, list):
        raise ValueError("cached functions must be a list")
    return [_cached_record(values) for values in rows]


def _drained_records(entries: dict) -> dict[str, list[FunctionRecord]]:
    """Turn parsed rows into records, freeing each row list as it is consumed.

    A comprehension over `entries` would hold the whole parsed list-of-lists
    alongside the records built from it; on a large corpus that doubling is tens
    of MB for no reason. Draining leaves the caller's parsed dict empty, which is
    fine: nothing reads it afterwards.
    """
    if not isinstance(entries, dict):
        raise ValueError("cached entries must be an object")
    records: dict[str, list[FunctionRecord]] = {}
    while entries:
        h, rows = entries.popitem()
        records[h] = _cached_rows(rows)
    return records


def load_cache(path: Path) -> dict:
    """A cache is disposable: corrupt or truncated content reads as cold, never as a crash.

    save_cache is not atomic, so a killed process can leave a torn file; the
    cache keys on raw bytes, so cross-machine line-ending settings just miss.
    """
    if not path.is_file():
        return {}
    try:
        with path.open(encoding="utf-8") as fh:
            raw = json.load(fh)
        return {"fp": raw.get("fp"), "entries": _drained_records(raw.get("entries", {}))}
    except (OSError, TypeError, ValueError, AttributeError):
        return {}


def save_cache(path: Path, cache: dict, *, prior: dict | None = None) -> None:
    """Rewrite the cache file, unless `prior` says the bytes would not move.

    Callers hand back what load_cache gave them. A fully-warm run rebuilds an
    entry map equal to the one already on disk, and serializing it is the most
    expensive thing such a run does; equal maps serialize identically because
    the dump sorts its keys.
    """
    if cache == prior:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8", newline="") as fh:
            _write_entries(fh, cache["entries"])
            fh.write(f", {json.dumps('fp')}: {json.dumps(cache['fp'])}}}")
    except OSError as exc:
        raise ToolError(
            f"cannot write cache {path.as_posix()} ({exc.strerror or exc}): "
            "make the cache and its folder writable"
        ) from exc


def _write_entries(fh, entries: dict) -> None:
    """The `entries` object, one entry serialized at a time.

    Byte-for-byte what json.dumps(document, sort_keys=True) wrote: keys sorted,
    the two-character separators json uses by default, and `entries` ahead of
    `fp` because sorted keys put it there. Building the document first meant the
    rebuilt lists, the whole 18.6 MB string and its encoding were all live at
    once; this way one entry is.
    """
    fh.write('{"entries": {')
    lead = ""
    for h in sorted(entries):
        fh.write(f"{lead}{json.dumps(h)}: {json.dumps([list(r) for r in entries[h]])}")
        lead = ", "
    fh.write("}")


_STAMPS_NAME = "stat-stamps.json"

# A stamp is only recorded once the file has held still this long. Windows moves
# a file time on a ~15 ms clock tick, so two writes inside one tick can land on
# one mtime; a file written moments ago is not evidence that it is unchanged.
_STAMP_SETTLE_NS = 2_000_000_000


def _stamps_path(root: Path) -> Path:
    return root / ".crapkit" / _STAMPS_NAME


def _load_stamps(path: Path) -> dict:
    """rel path -> [mtime_ns, size, content hash], or nothing at all.

    An index of what the last run saw. Disposable exactly like the analysis
    cache: unreadable, torn, or written by another format reads as no index,
    which costs a full hashing pass and never a wrong answer.
    """
    try:
        with path.open(encoding="utf-8") as fh:
            raw = json.load(fh)
        return _stamp_entries(raw["stamps"]) if raw.get("v") == 1 else {}
    except (json.JSONDecodeError, OSError, TypeError, ValueError, KeyError, AttributeError):
        return {}


def _valid_stamp(stamp) -> bool:
    if not isinstance(stamp, list) or len(stamp) != 3:
        return False
    return (type(stamp[0]) is int and type(stamp[1]) is int
            and isinstance(stamp[2], str))


def _stamp_entries(stamps) -> dict:
    if not isinstance(stamps, dict):
        return {}
    return {path: stamp for path, stamp in stamps.items()
            if isinstance(path, str) and _valid_stamp(stamp)}


def _save_stamps(path: Path, stamps: dict, prior: dict) -> None:
    if stamps == prior:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"v": 1, "stamps": stamps}, sort_keys=True), encoding="utf-8")
    except OSError:
        pass  # an index nobody can write is a slower run, never a failed one


def _stat_of(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def _unmoved(stat: tuple[int, int] | None, prior) -> bool:
    """True when this file's stat is exactly what it was when we hashed it."""
    return bool(prior) and stat is not None and stat[0] == prior[0] and stat[1] == prior[1]


def _stamp(fresh: dict, rel: str, stat: tuple[int, int] | None, digest: str, now: int) -> None:
    if stat is not None and now - stat[0] >= _STAMP_SETTLE_NS:
        fresh[rel] = [stat[0], stat[1], digest]


def _path_hash(path: Path, prior) -> tuple[str, tuple[int, int] | None]:
    stat = _stat_of(path)
    if _unmoved(stat, prior):
        return prior[2], stat
    digest = content_hash(path)
    return digest, stat if stat == _stat_of(path) else None


def _hash_paths(root: Path, rel_paths: list[str], stamps: dict) -> tuple[dict[str, str], dict]:
    """Content hash per path, plus the stat index the next run should keep.

    The cache identity includes the content hash; (mtime_ns, size) only decides
    whether that hash has to be recomputed. A file that has not moved
    since the run that hashed it keeps that hash without being opened, which is
    the difference between reading 14k files and stat-ing them.

    Its one blind spot: content rewritten to the same length under a deliberately
    restored mtime (cp -p, rsync -t, tar -x, touch -r), or a symlink re-pointed
    to a same-size target carrying the same mtime, since stat follows the link.
    Any real write moves the mtime, and a write too close to the last one is
    refused a stamp, so the next genuine change corrects it. `watch` has the
    same limit. Closing it means reading every file on every run; 0.9.0
    measured that cost against this index and kept the stat check, with no fix
    version, and tests/unit/test_analyze_warm_path.py pins both cases as the
    named limit.
    """
    now = time.time_ns()
    hashes: dict[str, str] = {}
    fresh: dict = {}
    for rel in rel_paths:
        hashes[rel], stat = _path_hash(root / rel, stamps.get(rel))
        _stamp(fresh, rel, stat, hashes[rel], now)
    return hashes, fresh


def _kept_stamps(prior: dict, fresh: dict, visited: set) -> dict:
    """Paths this run looked at are described by this run alone: a file too
    recently written to stamp must not keep an older run's stamp. Paths it never
    looked at keep theirs, or a rescore of four files would blind the next
    inventory of fourteen thousand."""
    kept = {rel: stamp for rel, stamp in prior.items() if rel not in visited}
    kept.update(fresh)
    return kept


def _restamped(hits: dict[str, list[FunctionRecord]]) -> dict[str, list[FunctionRecord]]:
    # An entry keys on reader and content; re-stamp the path so a moved file cannot
    # carry its old location into the snapshot. Almost nothing moves between two
    # runs, and rebuilding 140k namedtuples to write back the path they already
    # hold is the most expensive thing a fully-warm run does.
    return {path: _rows_for(path, rows) for path, rows in hits.items()}


def _rows_for(path: str, rows: list[FunctionRecord]) -> list[FunctionRecord]:
    """One entry's rows all carry one path, because analyze_one stamps every
    record it emits with the single path it was handed. The first row answers
    for all of them.

    An empty list comes back as it went in: there is no path to re-key, and
    rebuilding it drops the UnanalyzableFile a refusal travels in, which is what
    keeps that file out of the cache and names it again on the next run.
    """
    if not rows or rows[0].path == path:
        return rows
    return [r._replace(path=path) for r in rows]


def _analyze_verified(job: tuple[str, str, str]) -> tuple[str, list[FunctionRecord]]:
    """Read one worker-owned input, verify its identity, then parse those bytes."""
    absolute, relative, expected = job
    try:
        raw = Path(absolute).read_bytes()
    except OSError as exc:
        raise ToolError(f"{relative}: source cannot be read; rerun analysis: {exc}") from exc
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ToolError(f"{relative}: source changed during analysis; rerun analysis")
    try:
        analyzer = _Analyzer(_extensions_for(relative))
        analysis = analyzer.analyze_source_code(relative, decode_source(raw))
        return relative, _trusted_records(relative, analysis)
    except InternalCheckError:
        raise
    except Exception as exc:  # a parse refusal, unlike the read and hash above, is per-file
        return relative, UnanalyzableFile(f"lizard failed on {relative}: {exc}")


def _job_inputs(jobs: list, hashes: dict[str, str] | None):
    if hashes is None:
        return analyze_one, jobs
    return _analyze_verified, [(absolute, relative, hashes[relative]) for absolute, relative in jobs]


def analyze_jobs(
    jobs: list[tuple[str, str]],
    *,
    workers: int | None = None,
    pool_threshold: int = _POOL_THRESHOLD,
    chunksize: int = 32,
    hashes: dict[str, str] | None = None,
    worker_budget: int = 0,
    notes: bool = True,
) -> dict[str, list[FunctionRecord]]:
    """Run lizard over (abs_path, rel_path) jobs, pooled once there are enough.

    The two knobs exist because the inventory and the pre-commit hook sit at
    different scales: an inventory feeds thousands of files and wants fat
    chunks, a hook feeds a commit's worth and needs each job dealt to a
    different worker (a chunksize above the job count leaves one worker doing
    all of them, serially, after paying for the pool). NOTES=False leaves the
    twin-key and refusal notes to a caller that notes more paths than these jobs.
    """
    worker, inputs = _job_inputs(jobs, hashes)
    with _pool_for(jobs, pool_threshold, workers, worker_budget, chunksize) as pool:
        rows = pool.map(worker, inputs, chunksize=chunksize) if pool else map(worker, inputs)
        fresh = dict(rows)
    # The parent says things; a worker only measures. A spawned child's stderr
    # never saw `_reconfigure_streams`, so a note printed from analyze_one
    # reached a UTF-8 reader in the legacy codepage on Windows (#31).
    if notes:
        _note_batch(fresh)
    return fresh


def _note_batch(fresh: dict[str, list[FunctionRecord]]) -> None:
    """A batch's notes, printed once for the whole batch: the twin-key notes
    for five files at most, then one count over every refusal."""
    _note_twin_files(fresh)
    _note_unanalyzable(fresh)


_UNANALYZABLE_NAMED = 5


def unread_reasons(records_by_path: dict[str, list[FunctionRecord]]) -> dict[str, str]:
    """{path: the reader's reason} for every file no reader could read.

    A run scores such a file as zero functions and goes on. A gate must not:
    zero records read as nothing over the ceiling, so a gate that judged the
    file would pass every function in it unread.
    """
    return {path: rows.reason for path, rows in records_by_path.items()
            if isinstance(rows, UnanalyzableFile)}


def _note_unanalyzable(fresh: dict[str, list[FunctionRecord]]) -> None:
    """Name the files no reader could tokenize, and let the run continue.

    Through 0.7.0 the first refusal in a corpus raised, so one ambiguous arrow
    among 21,327 files failed `coverage`, which left the ratchet unseeded, which
    refused every commit in the repo in every language. Refusing an ambiguous
    arrow is specified, tested behaviour; ending the run over it was not. The
    file is now scored as zero functions, which is what an unreadable file
    honestly holds, and stays uncached so every run names it again.
    """
    refused = sorted(unread_reasons(fresh).items())
    if not refused:
        return
    print(f"crapkit: {len(refused)} file(s) could not be tokenized; "
          f"each is scored as zero functions and stays unranked, "
          f"and the commit gate refuses these files when staged:", file=sys.stderr)
    for path, reason in refused[:_UNANALYZABLE_NAMED]:
        print(f"crapkit:   {reason}", file=sys.stderr)
    if len(refused) > _UNANALYZABLE_NAMED:
        print(f"crapkit:   ... and {len(refused) - _UNANALYZABLE_NAMED} more", file=sys.stderr)


def _pool_for(jobs: list, threshold: int, workers, worker_budget: int, chunksize: int):
    if len(jobs) < threshold or workers == 1:
        return nullcontext(None)
    if chunksize < 1:
        raise ValueError("chunksize must be >=1.")
    chunks = (len(jobs) + chunksize - 1) // chunksize
    if chunks <= 1:
        return nullcontext(None)
    requested = _requested_workers(workers, chunks, jobs)
    if requested == 1:
        return nullcontext(None)
    from ._analysis_pool import analysis_pool
    return analysis_pool(workers=requested, worker_budget=worker_budget)


def _requested_workers(workers, chunks: int, jobs: list) -> int:
    if workers:
        return min(workers, chunks)
    from .resources import DEFAULT_SOURCE_BYTES_PER_WORKER, default_chunks_per_worker
    quantum = default_chunks_per_worker()
    requested = (chunks + quantum - 1) // quantum
    if quantum > 1:
        work = _source_bytes(jobs)
        requested = max(requested, (work + DEFAULT_SOURCE_BYTES_PER_WORKER - 1) // DEFAULT_SOURCE_BYTES_PER_WORKER)
    return max(1, min(requested, chunks))


def _source_bytes(jobs: list) -> int:
    return sum(_job_size(path) for path, _ in jobs)


def _job_size(path: str) -> int:
    try:
        return os.stat(path).st_size
    except OSError:
        return 0  # The reader retains responsibility for its exact path refusal.


def _miss_origins(misses: list[str], identities: dict[str, str]) -> dict[str, str]:
    """Each cold path's first equivalent reader/content input, in path order."""
    origins: dict[str, str] = {}
    return {path: origins.setdefault(identities[path], path) for path in misses}


def _refused_copies(origins: dict[str, str], parsed: dict) -> list[str]:
    """The paths whose bytes a refused origin shares.

    A refusal's reason names the path it was read under, and it travels with
    no rows to re-stamp, so a copy handed the origin's refusal was named as the
    origin, and two refused files printed as one. Each copy is read again under
    its own path. Refusals are rare; a vendored tree of copies costs one parse
    per copy, which is what a refused file costs anyway.
    """
    return [path for path, origin in origins.items()
            if path != origin and isinstance(parsed[origin], UnanalyzableFile)]


def _analyze_misses(root: Path, misses: list[str], identities: dict, hashes: dict,
                    workers, worker_budget: int) -> dict:
    def parse(paths) -> dict:
        jobs = [(str(root / path), path) for path in paths]
        return analyze_jobs(jobs, workers=workers, hashes=hashes, worker_budget=worker_budget,
                            notes=False)

    origins = _miss_origins(misses, identities)
    parsed = parse(dict.fromkeys(origins.values()))
    copies = _refused_copies(origins, parsed)
    parsed.update(parse(copies))
    origins.update(zip(copies, copies))
    records = {path: _rows_for(path, parsed[origin]) for path, origin in origins.items()}
    _note_batch(records)
    return records


def analyze_files(
    root: Path, rel_paths: list[str], *, cache: dict, workers: int | None = None,
    worker_budget: int = 0,
) -> tuple[dict[str, list[FunctionRecord]], int, dict]:
    fp = fingerprint()
    stamps_path = _stamps_path(root)
    prior_stamps = _load_stamps(stamps_path)
    hashes, fresh_stamps = _hash_paths(root, rel_paths, prior_stamps)
    kept = _kept_stamps(prior_stamps, fresh_stamps, set(rel_paths))
    _save_stamps(stamps_path, kept, prior_stamps)
    identities = {rel: _analysis_key(rel, digest) for rel, digest in hashes.items()}
    hits, misses = partition_by_cache(identities, cache, fingerprint=fp)
    hits = _restamped(hits)

    fresh = _analyze_misses(root, misses, identities, hashes, workers, worker_budget)

    all_records = {**hits, **fresh}
    new_cache = updated_cache(identities, all_records, fingerprint=fp)
    return all_records, len(hits), new_cache
