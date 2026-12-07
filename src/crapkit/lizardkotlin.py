"""A Kotlin reader that lists expression-bodied functions and names getters after
their properties. Upstream: lizard 1.24.0's KotlinReader (lizard #493).

Expression bodies
-----------------
`fun sign(x: Int) = if (x > 0) 1 else 0` is a function whose body is the
expression after its `=`. lizard's KotlinStates opened that body as if it were
a brace block and waited for a `}` that never came, so the function had no row
and its decisions landed nowhere. The body now ends where Kotlin ends the
expression: before a `;`, before the bracket that closes the block around it,
at the end of the file, or at a line break with every bracket closed, unless
the line ends on a token that needs more (`=`, `&&`, `else`, the `)` of an
`if (...)`) or the next line starts with one that continues it (`.`, `?.`,
`?:`, `&&`, `else`, `catch`). The `>` that closes a type argument after `is` or
`as` (`x is List<*>`) and the not-null `!!` need nothing more. A body over
several lines runs up to the next declaration. A state machine of its own reads the body's tokens, so a `when`
counts its arms as in a block body.

lizard's counters charge each token's line, decision and cognitive step to the
function open when the token reaches them, ahead of the reader. So the reader's
`preprocess` ends a body before the token that ends it goes on: the `if` after
`fun valid(v: Int) = v > 0` is its parent's decision, and its line its parent's.

Names
-----
* `fun Int.sign()` and `fun <T> List<T>.second()` declare extension functions.
  lizard read the receiver type as the name and the `.` as the end of the
  declaration, so the function had no row. The name is now `Int.sign`.
* A property getter is named after its property: `val p: Int get() = ...`
  lists `p` where lizard listed `get`, so two getters in one class no longer
  key as `get` and `get#2`. An extension property's getter is `Int.p`, and a
  comma in the property's type (`Map<String, Int>`) is no name.
* `get` and `set` after `.`, `?.` or `::` are calls (`m.get(k)`), in a `when`
  arm too. lizard opened an accessor at each one.

Registration
------------
The same mechanism as lizardswift: `register()` rebinds `KotlinReader` in the
`lizard_languages` namespace and verifies it through `lizard.get_reader_for`.
analyze.py calls it at module scope. The reader still inherits lizard's
`SwiftReplaceLabel.preprocess`, which drains the token stream, so `.kt` and
`.kts` keep analyze.py's second extension chain. tests/unit/test_lizardkotlin.py
pins stock lizard's answer on each shape: when upstream fixes #493 it fails,
and this module retires.
"""
from __future__ import annotations

from ._pygdefer import deferred_pygments

with deferred_pygments():  # lizard's Erlang reader would load pygments here
    import lizard
    import lizard_languages
    from lizard_languages.code_reader import CodeStateMachine
    from lizard_languages.kotlin import KotlinReader as _StockKotlinReader
    from lizard_languages.kotlin import KotlinStates as _StockKotlinStates

# Any filename picks the reader; the file is never opened.
_PROBE = "crapkit_registration_probe.kt"

_BRACKETS = {"(": 1, "[": 1, "{": 1, ")": -1, "]": -1, "}": -1}
# A line that ends on one of these goes on to the next line. `!` is not one:
# lizard's tokenizer splits the not-null assertion in `f()!!` into `!` and `!`, so
# a line's last `!` ends an operand. A prefix `!` before a line break, which no
# formatter writes, ends the body early.
_NEEDS_MORE = frozenset({"=", "+", "-", "*", "/", "%", "&&", "||", "?:", ".", "::", "->", ",",
                         "==", "!=", "===", "!==", "<", ">", "<=", ">=", "..", "in", "is",
                         "as", "else", "try", "return", "throw", ":", "if", "when"})
# A type follows these. Its `>` closes a type argument (`x is List<*>`), not a comparison.
_TYPE_AFTER = frozenset({"is", "as", "as?"})
_ANGLES = {"<": 1, ">": -1}
# A line that starts with one of these continues the line above it. lizard's
# tokenizer splits a safe call `?.` into `?` and `.`, so `?` stands for it.
_CONTINUES = frozenset({".", "?", "?:", "&&", "||", "else", "catch", "finally", "as", "::"})
# The `(` after one of these opens a header: the expression goes on after its `)`.
_HEADERS = frozenset({"if", "when", "while", "for", "catch"})
# `?.get` reaches the reader as `?`, `.`, `get`, so `.` covers the safe call too.
_CALLED_THROUGH = frozenset({".", "::"})


class _Expression:
    """Where an expression body stands: its function, bracket depth and last token."""

    def __init__(self, states, fn, line: int):
        self.states = states        # reads the body's tokens as a block body's
        self.function = fn
        self.depth = 0
        self.headers: list[bool] = []  # per open bracket: whether it opened a header
        self.after_header = False
        self.type_angles: int | None = None  # `<` depth in the type after `is` or `as`
        self.last = "="
        self.line = line

    def ends_before(self, token: str, line: int) -> bool:
        if self.depth:
            return False
        if token == ";" or _BRACKETS.get(token) == -1:
            return True
        return line > self.line and self._complete() and token not in _CONTINUES

    def _complete(self) -> bool:
        closes_type = self.last == ">" and self.type_angles == 0
        return not self.after_header and (closes_type or self.last not in _NEEDS_MORE)

    def read(self, token: str, line: int) -> None:
        step = _BRACKETS.get(token, 0)
        if step == 1:
            self.headers.append(token == "(" and self.last in _HEADERS)
        self.after_header = step == -1 and self.headers.pop()
        self.depth += step
        if token in _TYPE_AFTER:
            self.type_angles = 0
        elif self.type_angles is not None:
            self.type_angles = _type_angles(self.type_angles, token)
        self.last, self.line = token, line
        self.states(token)


def _type_angles(depth: int, token: str) -> int | None:
    """The `<` depth inside a type after `token`, or None once the type has ended.

    Outside its type arguments a type holds names, `.` and `?` only, so a `>` there
    is a comparison (`x as Int > 3`).
    """
    if depth or token == "<":
        return depth + _ANGLES.get(token, 0)
    return 0 if _is_name(token) or token in (".", "?") else None


def _is_name(token: str) -> bool:
    return token[:1].isalpha() or token[:1] in ("_", "`")


class CorrectedKotlinStates(_StockKotlinStates):
    """lizard's KotlinStates, with expression bodies, extension names and getter names."""

    def __init__(self, context, in_when_cases=False):
        super().__init__(context, in_when_cases)
        self.property_name = None
        self.body = None

    def _state_global(self, token):
        if token in ("get", "set") and self.last_token in _CALLED_THROUGH:
            return
        if token == "get" and self.property_name:
            self.context.push_new_function(self.property_name)
            self._state = self._expect_function_impl
        elif token in ("val", "var"):
            self.property_name = ""
            self._state = self._property_name
        else:
            super()._state_global(token)

    def _property_name(self, token):
        """Read the declared name, `p` or `Int.p`, skipping type parameters and arguments."""
        if token == "<":
            self.next(self._property_type_arguments, token)
        elif self._extends_property_name(token):
            self.property_name += token
        else:
            self._state = self._state_global
            self._state_global(token)

    def _extends_property_name(self, token) -> bool:
        """A word after `val` or a `.`, else a `.` after a word."""
        if self.property_name[-1:] in ("", "."):
            return _is_name(token)
        return token == "."

    @CodeStateMachine.read_inside_brackets_then("<>", "_property_name")
    def _property_type_arguments(self, _token):
        pass

    def _when_cases(self, token):
        """lizard's, with this class reading the arms, so `m.get(k)` in an arm is a call."""
        if token == "{":
            self.sub_state(CorrectedKotlinStates(self.context, in_when_cases=True), self._end_when)

    def _end_when(self):
        self.context.add_condition(inc=-1)  # lizard's count: one decision per arm, else excluded
        self.next(self._state_global)

    def end_body_before(self, token, line):
        """End the open expression body that `token` ends, outermost first.

        Called before lizard's counters read `token`, along the path the reader
        hands it down: through each nested state machine and each open body.
        """
        if self.body is None:
            inner = self._state
            if isinstance(inner, CorrectedKotlinStates):
                inner.end_body_before(token, line)
        elif self.body.ends_before(token, line):
            self._end_expression()
        else:
            self.body.states.end_body_before(token, line)

    def _expect_function_dec(self, token):
        """A `.` after the name makes the name so far an extension's receiver."""
        if token == ".":
            self.context.add_to_function_name(token)
            self._state = self._function_name
        else:
            super()._expect_function_dec(token)

    def _expect_function_impl(self, token):
        if token != "=":
            super()._expect_function_impl(token)
            return
        self.body = _Expression(self.statemachine_clone(), self.context.current_function,
                                self.context.current_line)
        self._state = self._expression_body

    def _expression_body(self, token):
        """Read a body token. The reader's preprocess ends the body (end_body_before)."""
        self.body.read(token, self.context.current_line)

    def _end_expression(self):
        """End the body's function at its last token, and any function its body left open.

        A lambda with `x ->` opens a function that lizard closes only at a `{` it never
        sees, so it can still be open here: it ends on the body's last line too.
        """
        body, context = self.body, self.context
        while context.current_function is not body.function and context.stacked_functions:
            context.current_function.end_line = body.line
            context.end_of_function()
        body.function.end_line = body.line
        context.end_of_function()
        self.body = None
        self._state = self._state_global

    def statemachine_before_return(self):
        """The end of the file ends an expression body still open."""
        if self.body is not None:
            self._end_expression()


class CorrectedKotlinReader(_StockKotlinReader):
    """lizard's KotlinReader, on CorrectedKotlinStates."""

    # pylint: disable=too-few-public-methods

    def __init__(self, context):
        super().__init__(context)
        self.parallel_states = [CorrectedKotlinStates(context)]

    def preprocess(self, tokens):
        """lizard's preprocess, ending each expression body before its ending token goes on.

        Every counter sits behind preprocess, and the reader has read the token before
        this one, so `context.current_line` is this token's line.
        """
        states = self.parallel_states[0]
        for token in super().preprocess(tokens):
            if not token.isspace() and self.get_comment_from_token(token) is None:
                states.end_body_before(token, self.context.current_line)
            yield token


def register() -> None:
    """Make lizard resolve `.kt` and `.kts` to CorrectedKotlinReader. Idempotent.

    Raises RuntimeError when the rebind does not reach lizard's own resolution. A
    Kotlin file measured with the defective reader hides every expression-bodied
    function from the gate.
    """
    lizard_languages.KotlinReader = CorrectedKotlinReader
    resolved = lizard.get_reader_for(_PROBE)
    if resolved is not CorrectedKotlinReader:
        raise RuntimeError(_unregistered(resolved))


def _unregistered(resolved: type | None) -> str:
    name = getattr(resolved, "__name__", "no reader")
    return (f"crapkit.lizardkotlin.register() did not take: lizard resolves '.kt' to "
            f"{name}, not CorrectedKotlinReader. lizard {lizard.version} picks readers "
            f"some other way than lizard_languages.languages(); rewrite register() "
            f"against the new mechanism.")
