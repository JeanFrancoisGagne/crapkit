"""A Ruby reader that lists endless methods and counts Ruby's decisions. Upstream:
lizard 1.24.0's RubyReader.

Endless methods
---------------
`def sign(x) = x > 0 ? 1 : 0` is a method whose body is the expression after its
`=`. lizard's state machine opened that body as a block and waited for an `end`
that never came, so outside a class the method had no row and its decisions
landed nowhere, and inside one its span ran on to the class's `end`. The body
now ends where Ruby ends the expression: before a `;`, before an `end` or a
bracket that closes the block around it, at the end of the file, or at a line
break with every bracket and block closed, unless the line ends on a token that
needs more (an operator, `=`, `,`, a keyword such as `and`) or the next line
starts with one that continues it (`.`, `&.`, `&&`, `||`). An `if`, `unless`,
`case`, `while`, `until`, `for` or `begin` that starts an expression in the body,
or a `do`, holds the body open until its `end`.

`def x=(v)` declares a setter, a block-bodied method: an `=` right after the name
and right before a `(` is read as stock lizard reads it. Accepted, not solved: an
endless method with no parameters whose expression starts with a `(`,
`def x = (1 + 2)`, reads as a setter too, since lizard's tokens drop the space
that tells the two apart.

lizard's counters charge each token's line and decision to the function open
when the token reaches them, ahead of the reader. So the reader's `preprocess`
ends a body before the token that ends it goes on, as crapkit.lizardkotlin does.

Decisions
---------
* `unless`, as a block and as a modifier, counts one, as `if` does.
* `ensure` counts nothing: its body runs on every path.
* each `in` arm of a `case ... in` counts one, as each `when` does: an `in` that
  starts a line or follows a `;`. The `in` of `for x in xs` stands mid-line.
* `case` and `until` open a block that their `end` closes, and a `while`, `until`
  or `for` header that ends at its line hands the next line's first token to the
  loop's body. lizard opened no block for `case` or `until`, and dropped that
  token, so an `if` there opened nothing: each `end` closed the method early.

Registration
------------
The same mechanism as crapkit.lizardkotlin: `register()` rebinds `RubyReader` in
the `lizard_languages` namespace and verifies it through `lizard.get_reader_for`.
analyze.py calls it at module scope. tests/unit/test_lizardruby.py pins stock
lizard's answer on each shape: when upstream fixes one, its pin fails, and that
correction retires; once every pin fails, this module goes.
"""
from __future__ import annotations

import re

from ._pygdefer import deferred_pygments

with deferred_pygments():  # lizard's Erlang reader would load pygments here
    import lizard
    import lizard_languages
    from lizard_languages.code_reader import CodeStateMachine
    from lizard_languages.ruby import MyToken as _RubyToken
    from lizard_languages.ruby import RubyReader as _StockRubyReader
    from lizard_languages.rubylike import RubylikeStateMachine
    from lizard_languages.script_language import ScriptLanguageMixIn

# Any filename picks the reader; the file is never opened.
_PROBE = "crapkit_registration_probe.rb"

# lizard's RubyReader token additions, run without its buggy js_style_regex_expression wrapper.
_RUBY_ADDITION = (
    r"|^\=begin|^\=end"
    r"|\%[qQrwiI]?\{(?:\\.|[^\}\\])*?\}"
    r"|\%[qQrwiI]?\[(?:\\.|[^\]\\])*?\]"
    r"|\%[qQrwiI]?\<(?:\\.|[^\>\\])*?\>"
    r"|\%[qQrwiI]?\((?:\\.|[^\>\\])*?\)"
    r"|\w+:"
    r"|\$\w+"
    r"|\.+"
    r"|:?\@{0,2}\w+\??\!?"
)
# Single-line Ruby `/regex/` literal with optional Ruby flags (`i`, `m`, `x`, `o`, encoding).
_REGEX_LITERAL = re.compile(r"/(?:\\.|[^/\\\n])*/[eimnosux]*")
# Tokens after which `/` names the division method rather than starting a regex literal.
_NO_REGEX_AFTER = frozenset({"def", "."})

_BRACKETS = {"(": 1, "[": 1, "{": 1, "${": 1, ")": -1, "]": -1, "}": -1}
# Keywords that change block depth unconditionally (except as method calls after `.`).
_WORD_DEPTH = {"end": -1, "do": 1, "case": 1, "for": 1, "begin": 1}
# Keywords that open a block when starting a statement or expression, not as trailing modifiers.
_MODIFIER_WORDS = frozenset({"if", "unless", "while", "until"})
# Keywords that end no operand: an expression goes on after each.
_NO_VALUE_WORDS = frozenset({"and", "or", "not", "if", "unless", "while", "until", "case",
                             "when", "in", "then", "else", "elsif", "do", "begin", "rescue",
                             "ensure", "return", "for", "def"})
# The last character of a token that ends an operand, beside a word's: a closing
# bracket or a string's quote.
_OPERAND_TAIL = frozenset(")]}\"'`_")
# A line that starts with one of these continues the line above it. lizard's
# Ruby tokens split a safe call `&.` into `&` and `.`.
_CONTINUES = frozenset({".", "&", "&&", "||"})


def _ends_operand(token: str) -> bool:
    """Whether `token` can end an expression: a name, a number, a literal or a
    closing bracket, but no keyword that needs more and no operator. A method
    name may end in `?` or `!`; the ternary `?` alone ends nothing."""
    if token in _NO_VALUE_WORDS:
        return False
    if len(token) > 1 and (token[-1] in "?!" or token[0] in "/%"):
        return True
    return token[-1].isalnum() or token[-1] in _OPERAND_TAIL


def _starts_regex(last: str, after_dot: bool, spaced: bool) -> bool:
    """Whether `/` after `last` begins a regex literal rather than division,
    a `/` method name (`def /`, `self./`), or the `:/` symbol."""
    if after_dot or last in _NO_REGEX_AFTER:
        return False
    if last == ":" and not spaced:
        return False
    return not _ends_operand(last)


class _RubyLexer:
    """Ruby token stream with `/regex/` literals kept intact.

    Replaces lizard 1.24.0's `@js_style_regex_expression` wrapper, which missed
    `/` after whitespace and dropped the token following a matched regex.
    """

    def __init__(self, addition: str):
        self.addition = _RUBY_ADDITION + addition
        self.brackets: list[str] = []
        self.last = "\n"
        self.after_dot = False
        self.spaced = False

    def tokenize(self, source: str):
        while source:
            source = yield from self._scan(source)

    def _scan(self, source: str) -> str:
        tokens = ScriptLanguageMixIn.generate_common_tokens(source, self.addition, _RubyToken)
        for token in tokens:
            rest = yield from self._step(source, token)
            if rest is not None:
                return rest
        return ""

    def _step(self, source: str, token: _RubyToken):
        if token.startswith('"') and "#{" in token:
            return (yield from self._open_interp(source, token))
        if token.startswith("/"):
            rest = yield from self._read_regex(source, token)
            if rest is not None:
                return rest
        yield self._note(token)
        return self._track_brace(source, token)

    def _open_interp(self, source: str, token: _RubyToken):
        first, sep, _ = token.partition("#{")
        yield self._note(first + '"')
        yield self._note("${")
        self.brackets.append(sep)
        return source[token.begin + token.find(sep) + 2:]

    def _read_regex(self, source: str, token: _RubyToken):
        if token != "/" and not token.startswith("//"):
            return None
        if not _starts_regex(self.last, self.after_dot, self.spaced):
            return None
        match = _REGEX_LITERAL.match(source, token.begin)
        if match is None:
            return None
        yield self._note(match.group(0))
        return source[match.end():]

    def _track_brace(self, source: str, token: _RubyToken) -> str | None:
        if token == "{":
            self.brackets.append("{")
        elif token == "}" and self.brackets and self.brackets.pop() == "#{":
            return '"' + source[token.begin + 1:]
        return None

    def _note(self, token: str) -> str:
        if token == "\n":
            self.last, self.after_dot, self.spaced = "\n", False, False
        elif token.isspace() or token.startswith("#"):
            self.spaced = True
        else:
            self.after_dot = self.last == "."
            self.last, self.spaced = token, False
        return token


class _Endless:
    """Where an endless method's body stands: its function, depth and last token."""

    def __init__(self, fn, line: int):
        self.function = fn
        self.depth = 0
        self.last = "="
        self.ended = False
        self.line = line

    def ends_before(self, token: str, line: int) -> bool:
        if self.depth:
            return False
        if token == ";" or self._step(token, line) < 0:
            return True
        return line > self.line and self.ended and token not in _CONTINUES

    def read(self, token: str, line: int) -> None:
        self.depth += self._step(token, line)
        self.ended = _ends_operand(token) or (self.last == "." and token in _NO_VALUE_WORDS)
        self.last, self.line = token, line

    def _step(self, token: str, line: int) -> int:
        """What `token` does to the body's depth. After a `.` a word is a method."""
        if token in _BRACKETS:
            return _BRACKETS[token]
        if self.last == ".":
            return 0
        if token in _WORD_DEPTH:
            return _WORD_DEPTH[token]
        return int(token in _MODIFIER_WORDS and (line > self.line or not self.ended))


class CorrectedRubyStates(RubylikeStateMachine):
    """lizard's Ruby state machine, with endless methods and the `case` and loop blocks."""

    def __init__(self, context):
        super().__init__(context)
        self.endless = None

    def _state_global(self, token):
        if token == "case" and self.last_token != ".":
            self.sub_state(self.statemachine_clone())
        elif token == "until":
            if self.is_newline():
                self.next(self._for_while)
        else:
            super()._state_global(token)

    def _for_while(self, token):
        """The loop's body opens at its `do`, or at a line break with the next
        line's first token, which is the body's own."""
        if token == "do":
            self.next(self._state_global)
            self.sub_state(self.statemachine_clone())
        elif self.is_newline():
            self.next(self._state_global)
            self.sub_state(self.statemachine_clone(), None, token)

    def _def_continue(self, token):
        """An `=` after the parameter list opens an endless body. After a bare
        name it may name a setter instead; the token after it tells."""
        if token != "=":
            super()._def_continue(token)
        elif self.last_token == ")":
            self._open_endless()
        else:
            self.next(self._name_equals)

    def _name_equals(self, token):
        if token == "(":
            super()._def_continue("=")
            return
        self._open_endless()
        self._endless_body(token)

    def _open_endless(self):
        self.endless = _Endless(self.context.current_function, self.context.current_line)
        self.next(self._endless_body)

    def _endless_body(self, token):
        """Read a body token. The reader's preprocess ends the body (end_body_before)."""
        self.endless.read(token, self.context.current_line)

    def end_body_before(self, token, line):
        """End the open endless body that `token` ends, in this machine or the
        innermost one it hands tokens to. Called before lizard's counters read
        `token`."""
        if self.endless is None:
            inner = self._state
            if isinstance(inner, CorrectedRubyStates):
                inner.end_body_before(token, line)
        elif self.endless.ends_before(token, line):
            self._end_endless()

    def _end_endless(self):
        body = self.endless
        body.function.end_line = body.line
        self.context.end_of_function()
        self.endless = None
        self.next(self._state_global)

    def statemachine_before_return(self):
        """The end of the file ends an endless body still open."""
        if self.endless is not None:
            self._end_endless()


class PatternArms(CodeStateMachine):
    """One decision per `in` arm of a `case ... in`: an `in` that starts a line or
    follows a `;`. Runs beside CorrectedRubyStates and reports through the same
    `context.add_condition()` hook lizard's condition counter uses."""

    def _state_global(self, token):
        if token == "in" and (self.context.newline or self.last_token == ";"):
            self.context.add_condition()


class CorrectedRubyReader(_StockRubyReader):
    """lizard's RubyReader on CorrectedRubyStates, counting `unless` and each `in`
    arm and leaving `ensure` out."""

    # pylint: disable=too-few-public-methods
    _control_flow_keywords = (_StockRubyReader._control_flow_keywords | {"unless"}) - {"ensure"}

    def __init__(self, context):
        super().__init__(context)
        self.parallel_states = [CorrectedRubyStates(context), PatternArms(context)]

    @staticmethod
    def generate_tokens(source_code, addition="", token_class=None):
        """Ruby tokens with `/regex/` literals combined accurately."""
        return _RubyLexer(addition).tokenize(source_code)

    def preprocess(self, tokens):
        """lizard's default preprocess, ending each endless body before its
        ending token goes on. Every counter sits behind preprocess, and the
        newline before this token has reached the line counter, so
        `context.current_line` is this token's line."""
        states = self.parallel_states[0]
        for token in tokens:
            if token == "\n":
                yield token
            elif not token.isspace():
                if self.get_comment_from_token(token) is None:
                    states.end_body_before(token, self.context.current_line)
                yield token


def register() -> None:
    """Make lizard resolve `.rb` to CorrectedRubyReader. Idempotent.

    Raises RuntimeError when the rebind does not reach lizard's own resolution. A
    Ruby file measured with the defective reader hides every endless method from
    the gate.
    """
    lizard_languages.RubyReader = CorrectedRubyReader
    resolved = lizard.get_reader_for(_PROBE)
    if resolved is not CorrectedRubyReader:
        raise RuntimeError(_unregistered(resolved))


def _unregistered(resolved: type | None) -> str:
    name = getattr(resolved, "__name__", "no reader")
    return (f"crapkit.lizardruby.register() did not take: lizard resolves '.rb' to "
            f"{name}, not CorrectedRubyReader. lizard {lizard.version} picks readers "
            f"some other way than lizard_languages.languages(); rewrite register() "
            f"against the new mechanism.")
