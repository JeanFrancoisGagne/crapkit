"""Keep sibling expression arrows separate in lizard's TypeScript state machine.

The stock reader shares one function across comma-separated expression arrows.
Brackets need their own state, and a ternary colon must not start a type reader.
This extension replaces only a fresh reader instance's state before its first
token. It does not change installed code, reader registration, or token values.

An unparenthesized TypeScript arrow body can hold `<` as either a comparison
or a generic call's type-argument list. After an identifier, `)` or `]`, `<`
looks ahead to its matching `>` and applies TypeScript's expression rule: `(`,
a template literal, a token that cannot start an expression, or a line break
resolves it as type arguments, so commas and function types inside `<...>` stay
part of the arrow body; anything else reads `<` as a comparison. Generic arrow
parameter declarations still use the stock declaration reader.

Template literals are fixed in the source text instead, before any reader sees
it. The stock tokenizer reads a template as the regex `.*?` between two
backticks, so the first backtick inside one closes it: the opening backtick of a
template nested in `${...}`, or an escaped one in the text. It then counts every
brace inside a `${...}` to find its end, including one in a string or in a
nested template's text. Either way the reader sits inside a template until the
next backtick in the file, and every function after it is folded into the
enclosing one or dropped. `mask_templates` blanks exactly the characters that
mislead it, so the tokens that come out are the ones a flat template gives.
"""
from __future__ import annotations

import re
from collections import deque

from lizard_languages.javascript import JavaScriptReader
from lizard_languages.tsx import TSXReader
from lizard_languages.typescript import TypeScriptReader, TypeScriptStates

_ANGLE_DELTAS = {"<": 1, ">": -1}
_OPEN_BRACKET = {"(": 0, "[": 1, "{": 2, "${": 2}
_CLOSE_BRACKET = {")": 0, "]": 1, "}": 2}
_PREFIX_KEYWORDS = frozenset({
    "return", "throw", "yield", "await", "typeof", "void", "delete", "new",
    "in", "instanceof", "of", "case", "else", "do", "extends", "as", "satisfies",
})
_NOT_TYPE_TOKENS = frozenset({
    "&&", "||", "==", "!=", "===", "!==", "<=", ">=",
    "+=", "-=", "*=", "/=", "&=", "|=", "^=", "<<=", ">>=",
    "++", "--", "=", "+", "*", "/", "%", "^", "!", "~",
})
_FOLLOW_TYPE_ARGS = frozenset({
    "(", ",", ";", ")", "]", "}", ":", "?", ".", "=>",
    "&&", "||", "==", "!=", "===", "!==", "<=", ">=",
    "=", "+=", "-=", "*=", "/=", "&=", "|=", "^=", "<<=", ">>=",
    "*", "%", "^", "&", "|", "**",
    "as", "satisfies", "in", "instanceof",
})

# The readers that tokenize with TypeScriptReader's template regex and nothing
# ahead of it that can swallow a quote or a backtick. VueReader is left out: its
# tag token runs `.*?` up to the next `>`, across quotes and backticks alike.
_TEMPLATE_READERS = (TypeScriptReader, JavaScriptReader, TSXReader)

# The tokens of lizard's pattern that can hold a quote, a backtick or a slash: a
# block or line comment, a template, a string, a digit-separated number. No other
# token it reads can, so a search for these finds the template starts lizard
# finds. Each alternative opens on its own first character, which lets the search
# skip every other one; the lookbehind after a number's first digit is lizard's
# token boundary, since a digit after a word character is part of that word. A
# line comment ends at its line, as crapkit.lizardlinecomment has the tokenizer
# end it: a template on the line after `// C:\dir\` is code.
_LIZARD_SKIPS = re.compile(
    r"/\*.*?\*/|//[^\n]*|(?P<tick>`)|\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*?'"
    r"|\d(?<!\w\d)\d*'(?:\d+')*\d+|0(?<!\w0)x(?:[0-9A-Fa-f]+')+[0-9A-Fa-f]+"
    r"|0(?<!\w0)b(?:[01]+')+[01]+",
    re.S)
# The outermost template's text: an escaped backtick or `\${` misleads lizard,
# any other escape does not.
_OUTER_TEXT = re.compile(r"(?P<hide>\\(?:`|\$\{))|\\.|(?P<close>`)|(?P<open>\$\{)", re.S)
# A nested template's text sits inside lizard's brace count, so every brace in it goes.
_NESTED_TEXT = re.compile(r"(?P<hide>\\.|[{}])|(?P<close>`)|(?P<open>\$\{)", re.S)
# The code inside `${...}`.
_CODE = re.compile(
    r"(?P<hide>/\*.*?\*/|//[^\n]*|\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*')"
    r"|(?P<open>`)|(?P<brace>\{)|(?P<shut>\})|(?P<slash>/)", re.S)
_DEPTH = {"brace": 1, "shut": -1}
_REGEX_LITERAL = re.compile(r"/(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\n\[])+/")
_BEFORE_REGEX = frozenset("(,=:[!&|?{};")
_MISLEADING = re.compile(r"[`{}]")

# Regular expression literal masking (ECMA-262 sec. 12.9.5). A regex literal is
# replaced by an equal-length double-quoted string before lizard tokenizes so
# `?`, `(?`, backticks, quotes, `//` and `/*` inside it never split as code.
_REGEX_KEYWORDS = frozenset({
    "return", "throw", "case", "delete", "void", "typeof", "yield", "await",
    "in", "instanceof", "of", "new", "else", "do", "default", "export", "extends",
})
_HEADER_KEYWORDS = frozenset({"if", "while", "for", "with"})
_REGEX_BEFORE_PUNCT = frozenset({
    "(", "[", "{", ",", ";", ":", "?", "=", "=>", "...",
    "&&", "||", "??", "??=", "|", "^", "&",
    "==", "!=", "===", "!==", "<=", ">=", "<<", ">>", ">>>",
    "+", "-", "*", "/", "%", "**", "!", "~",
    "+=", "-=", "*=", "/=", "%=", "**=", "<<=", ">>=", ">>>=",
    "&=", "^=", "|=", "&&=", "||=",
})
_REGEX_SCAN = re.compile(
    r"(?P<comment>/\*.*?\*/|//[^\n]*)"
    r"|(?P<lit>\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'|\d+(?:\.\d+)?)"
    r"|(?P<tick>`)"
    r"|(?P<word>[A-Za-z_$#]\w*)"
    r"|(?P<punct>\+\+|--|\?\?=|\?\?|\?\.|=>|\.\.\.|&&=|\|\|=|&&|\|\||===|!==|==|!=|<=|>=|>>>=|<<=|>>=|>>>|<<|>>|\*\*=|\*\*|[+\-*/%&|^!<>=]=|[^\s\w/])"
    r"|(?P<slash>/)",
    re.S,
)
_REGEX_BODY_FLAGS = re.compile(
    r"/(?:\\[^\n\r]|\[(?:\\[^\n\r]|[^\]\\\n\r])*\]|[^/\\\n\r\[])+/[a-zA-Z]*"
)
_TPL_SKIP = re.compile(r"\\.|(?P<close>`)|(?P<open>\$\{)", re.S)
_DECISION_OPERATORS = frozenset({"??", "??=", "?."})
_WORD_QUESTION = re.compile(r"\w+\?")


def reads_templates(reader) -> bool:
    """True for a reader class whose tokenizer `mask_templates` mirrors."""
    return reader in _TEMPLATE_READERS


def mask_templates(code: str) -> str:
    """CODE with every character that misreads a template literal blanked.

    Blanked means a space in its place, so every line and column stays put. A
    nested template's backticks go, with every brace in its text; so do a
    backtick or brace inside a string, comment or regex literal in `${...}`, an
    escaped backtick, and the `{` of an escaped `\\${`. A template the file
    never closes is left as lizard reads it. A file with nothing to blank comes
    back as the same string.
    """
    if "`" not in code:
        return code
    mask = _TemplateMask(code)
    pos = 0
    while hit := _LIZARD_SKIPS.search(code, pos):
        pos = mask.after(hit)
    return mask.applied()


class _Unterminated(Exception):
    """The file ended inside a template or one of its expressions."""


class _TemplateMask:
    def __init__(self, code: str):
        self.code = code
        self.hidden: list[int] = []

    def after(self, hit) -> int:
        """Where lizard's next token starts once it has read HIT."""
        if hit.lastgroup != "tick":
            return hit.end()
        kept = len(self.hidden)
        try:
            return self.template(hit.end(), _OUTER_TEXT)
        except _Unterminated:
            del self.hidden[kept:]
            return len(self.code)

    def template(self, pos: int, text) -> int:
        """The index just past the backtick that closes the template open at POS."""
        while hit := text.search(self.code, pos):
            pos = hit.end()
            if hit.lastgroup == "close":
                return pos
            if hit.lastgroup == "open":
                pos = self.expression(pos)
            else:
                self._hide(hit.start(), pos)
        raise _Unterminated

    def expression(self, pos: int) -> int:
        """The index just past the `}` that closes the `${` before POS."""
        depth = 1
        while depth:
            hit = _CODE.search(self.code, pos)
            if hit is None:
                raise _Unterminated
            depth += _DEPTH.get(hit.lastgroup, 0)
            pos = self._code_step(hit)
        return pos

    def _code_step(self, hit) -> int:
        kind = hit.lastgroup
        if kind == "hide":
            self._hide(hit.start(), hit.end())
        elif kind == "open":
            return self._nested(hit.end())
        elif kind == "slash":
            return self._regex_or_division(hit.start())
        return hit.end()

    def _nested(self, pos: int) -> int:
        self.hidden.append(pos - 1)
        end = self.template(pos, _NESTED_TEXT)
        self.hidden.append(end - 1)
        return end

    def _regex_or_division(self, start: int) -> int:
        literal = _REGEX_LITERAL.match(self.code, start)
        if literal is None or not _regex_may_start(self.code, start):
            return start + 1
        self._hide(start, literal.end())
        return literal.end()

    def _hide(self, start: int, end: int) -> None:
        self.hidden.extend(m.start() for m in _MISLEADING.finditer(self.code, start, end))

    def applied(self) -> str:
        if not self.hidden:
            return self.code
        chars = list(self.code)
        for i in self.hidden:
            chars[i] = " "
        return "".join(chars)


def _regex_may_start(code: str, slash: int) -> bool:
    """A `/` after an operator or an opening bracket starts a regex literal.

    Only asked inside `${...}`, so the `{` of the `${` stops the walk back.
    """
    i = slash - 1
    while code[i].isspace():
        i -= 1
    return code[i] in _BEFORE_REGEX


def _can_start_regex(prev: str | None, code: str, start: int) -> bool:
    """True when `/` at START follows a token that permits a regex literal."""
    if prev is None:
        return True
    if prev == "}":
        return code[start + 1:start + 2] != ">"
    return prev in _REGEX_KEYWORDS or prev in _REGEX_BEFORE_PUNCT


class _RegexMask:
    def __init__(self, code: str):
        self.code = code
        self.spans: list[tuple[int, int]] = []
        self.paren_headers: list[bool] = []
        self.prev: str | None = None

    def scan(self, pos: int, in_expr: bool) -> int:
        depth = int(in_expr)
        while hit := _REGEX_SCAN.search(self.code, pos):
            pos, depth = self._step(hit, depth)
            if in_expr and depth == 0:
                return pos
        return len(self.code)

    def _step(self, hit, depth: int) -> tuple[int, int]:
        kind = hit.lastgroup
        if kind == "comment":
            return hit.end(), depth
        if kind == "lit":
            self.prev = "val"
            return hit.end(), depth
        if kind == "tick":
            return self._template(hit.end()), depth
        if kind == "word":
            self._word(hit.group())
            return hit.end(), depth
        if kind == "slash":
            return self._slash(hit.start()), depth
        return hit.end(), self._punct(hit.group(), depth)

    def _word(self, word: str) -> None:
        self.prev = "val" if self.prev in (".", "?.") else word

    def _punct(self, tok: str, depth: int) -> int:
        if tok in ("(", ")"):
            self._paren(tok)
            return depth
        self.prev = tok
        if tok == "{":
            return depth + 1
        return depth - 1 if tok == "}" and depth > 0 else depth

    def _paren(self, tok: str) -> None:
        if tok == "(":
            self.paren_headers.append(self.prev in _HEADER_KEYWORDS)
            self.prev = "("
            return
        header = self.paren_headers.pop() if self.paren_headers else False
        self.prev = ";" if header else ")"

    def _template(self, pos: int) -> int:
        while hit := _TPL_SKIP.search(self.code, pos):
            pos = hit.end()
            if hit.lastgroup == "close":
                self.prev = "val"
                return pos
            if hit.lastgroup == "open":
                self.prev = "{"
                pos = self.scan(pos, True)
        self.prev = "val"
        return len(self.code)

    def _slash(self, start: int) -> int:
        if _can_start_regex(self.prev, self.code, start):
            match = _REGEX_BODY_FLAGS.match(self.code, start)
            if match is not None:
                self.spans.append((start, match.end()))
                self.prev = "val"
                return match.end()
        self.prev = "/"
        return start + 1

    def applied(self) -> str:
        if not self.spans:
            return self.code
        parts: list[str] = []
        cursor = 0
        for start, end in self.spans:
            parts.append(self.code[cursor:start])
            parts.append('"' + "x" * (end - start - 2) + '"')
            cursor = end
        parts.append(self.code[cursor:])
        return "".join(parts)


def mask_regexes(code: str) -> str:
    """Replace each JS/TS regex literal with an equal-length string literal.

    Keeps every line and column intact so lizard reads regexes as one token
    without splitting on `?`, `(?`, backticks, quotes, `//`, or `/*`.
    """
    if "/" not in code:
        return code
    mask = _RegexMask(code)
    mask.scan(0, False)
    return mask.applied()


def uses_type_syntax(filename: str) -> bool:
    """The reader mode used by parsing and by analysis-cache identity."""
    return filename.lower().endswith((".ts", ".tsx", ".mts", ".cts"))


class _TokenBuffer:
    """Single-pass lookahead over a reader's token generator."""

    def __init__(self, tokens):
        self._source = iter(tokens)
        self._buf: deque[str] = deque()

    def pop(self) -> str:
        if self._buf:
            return self._buf.popleft()
        return next(self._source)

    def __iter__(self):
        while True:
            try:
                yield self.pop()
            except StopIteration:
                return

    def peek(self, index: int) -> str | None:
        """The token at INDEX ahead of the last yielded token, or None at EOF."""
        while len(self._buf) <= index:
            try:
                self._buf.append(next(self._source))
            except StopIteration:
                return None
        return self._buf[index]


def _starts_digit(token: str | None) -> bool:
    return bool(token) and token[0].isdigit()


def _take_nullish(buf: _TokenBuffer) -> str:
    buf.pop()
    if buf.peek(0) == "=":
        buf.pop()
        return "??="
    return "??"


def _with_prefix(prefix: str | None, op: str) -> tuple[str, ...]:
    return (prefix, op) if prefix else (op,)


def _normalize_question(buf: _TokenBuffer, prefix: str | None) -> tuple[str, ...]:
    """Combine `??`, `??=` and `?.` into single operator tokens ahead of lizard."""
    nxt = buf.peek(0)
    if nxt == "?":
        return _with_prefix(prefix, _take_nullish(buf))
    if nxt == ".":
        if not _starts_digit(buf.peek(1)):
            buf.pop()
            return _with_prefix(prefix, "?.")
        return _with_prefix(prefix, "?")
    return (prefix + "?",) if prefix else ("?",)


def _normalize_decisions(tokens):
    """Yield TOKENS with `??`, `??=` and `?.` normalized across TS/JS/TSX readers."""
    buf = _TokenBuffer(tokens)
    for token in buf:
        if token == "?":
            yield from _normalize_question(buf, None)
        elif token.endswith("?") and _WORD_QUESTION.fullmatch(token):
            yield from _normalize_question(buf, token[:-1])
        else:
            yield token


def _is_trivia(token: str) -> bool:
    return token.isspace() or token.startswith(("//", "/*"))


def _next_code(stream: _TokenBuffer, index: int) -> tuple[str | None, int, bool]:
    """Return (token, next_index, saw_newline) skipping whitespace and comments."""
    saw_newline = False
    while (token := stream.peek(index)) is not None:
        index += 1
        if _is_trivia(token):
            saw_newline = saw_newline or ("\n" in token)
            continue
        return token, index, saw_newline
    return None, index, saw_newline


def _can_precede_type_args(token: str | None) -> bool:
    if not token or token in _PREFIX_KEYWORDS:
        return False
    return token in (")", "]") or token[0].isalpha() or token[0] in ("_", "$", "#")


def _can_follow_type_args(token: str | None, after_newline: bool) -> bool:
    if token is None or token in _FOLLOW_TYPE_ARGS or token.startswith("`"):
        return True
    return after_newline and token not in ("<", ">")


def _invalid_type_token(token: str, prev: str, brace_depth: int) -> bool:
    if token in _NOT_TYPE_TOKENS or token.startswith("</"):
        return True
    if token == ";":
        return brace_depth == 0
    return token == "=>" and prev != ")"


def _step_brackets(token: str, brackets: list[int]) -> bool:
    if token in _OPEN_BRACKET:
        brackets[_OPEN_BRACKET[token]] += 1
        return True
    slot = _CLOSE_BRACKET.get(token)
    if slot is None:
        return True
    if brackets[slot] == 0:
        return False
    brackets[slot] -= 1
    return True


def _close_type_arguments(stream: _TokenBuffer, index: int, brackets: list[int]) -> bool:
    if any(brackets):
        return False
    token, _, after_newline = _next_code(stream, index)
    return _can_follow_type_args(token, after_newline)


def _is_type_argument_list(stream: _TokenBuffer) -> bool:
    """True when the `<` just yielded closes a valid TypeScript type-argument list."""
    angle, brackets, prev, index = 1, [0, 0, 0], "<", 0
    while (step := _next_code(stream, index))[0] is not None:
        token, index, _ = step
        angle += _ANGLE_DELTAS.get(token, 0)
        if angle == 0:
            return _close_type_arguments(stream, index, brackets)
        if not _step_brackets(token, brackets) or _invalid_type_token(token, prev, brackets[2]):
            return False
        prev = token
    return False


class ExpressionStates(TypeScriptStates):
    def __init__(self, context, stream: _TokenBuffer | None = None):
        super().__init__(context)
        self.ternaries = 0
        self.expression_body = False
        self.expression_child = False
        self.array_expression = False
        self.child_array = False
        self.last_line = 0
        self.typed = uses_type_syntax(context.fileinfo.filename)
        self.stream = stream
        self.in_arrow_expr = False
        self._type_arg_depth = 0

    def __call__(self, token, reader=None):
        answer = super().__call__(token, reader)
        self.last_line = self.context.current_line
        return answer

    def sub_state(self, state, callback=None, token=None):
        if isinstance(state, ExpressionStates):
            state.array_expression = self.child_array
            state.stream = self.stream
            state.in_arrow_expr = (self.expression_body or self.in_arrow_expr) and not state.as_object
        return super().sub_state(state, callback, token)

    def _arrow_function(self, token):
        if self.expression_body:
            child = self.__class__(self.context)
            child.expression_child = True
            self.next(self._state_global)
            self.sub_state(child, self._pop_function_from_stack)
            child._arrow_function(token)
        else:
            self.expression_body = token != "{"
            super()._arrow_function(token)

    def _pop_function_from_stack(self):
        if self.expression_body and self.started_function:
            fn = self.context.current_function
            fn.end_line = max(fn.start_line, self.last_line)
        super()._pop_function_from_stack()
        self.expression_body = False
        self._type_arg_depth = 0

    def _state_global(self, token):
        self.child_array = token == "[" or (self.array_expression and token != "{")
        newline = self.context.newline
        if self.expression_body and self.array_expression:
            self.context.newline = False
        try:
            self._global_token(token)
        finally:
            self.context.newline = newline

    def _global_token(self, token):
        if self._type_arg_token(token):
            return
        if token == "?.":
            self._optional_chain_token()
            return
        self._separate_comma(token)
        if self._end_nested_expression(token):
            return
        if self._ternary_token(token) or self._square_token(token):
            return
        super()._state_global(token)

    def _optional_chain_token(self) -> None:
        self.last_tokens += "?."
        self._prev_token = "."
        nxt, _, _ = _next_code(self.stream, 0)
        if nxt not in ("(", "["):
            self._state = self._field

    def _in_typed_expression(self) -> bool:
        return self.typed and (self.expression_body or self.in_arrow_expr)

    def _remember_operator(self, token: str) -> None:
        self.last_tokens = token
        if self._prev_token not in ("new", "."):
            self._prev_token = token

    def _consume_type_arg(self, token: str) -> None:
        self._type_arg_depth += _ANGLE_DELTAS.get(token, 0)
        if self._type_arg_depth == 0:
            self._remember_operator(token)

    def _open_type_args(self, token: str) -> bool:
        if _can_precede_type_args(self.last_token) and _is_type_argument_list(self.stream):
            self._type_arg_depth = 1
            return True
        if self.as_object:
            self._remember_operator(token)
            return True
        return False

    def _type_arg_token(self, token: str) -> bool:
        if self._type_arg_depth:
            self._consume_type_arg(token)
            return True
        if token == "<" and self._in_typed_expression():
            return self._open_type_args(token)
        return False

    def _separate_comma(self, token):
        if token != "," or not self.started_function:
            return
        if not self.expression_child:
            self._pop_function_from_stack()
            self.function_name = ""

    def _end_nested_expression(self, token):
        if self.expression_child and token in (",", ";"):
            self.statemachine_return()
            return True
        return False

    def _ternary_token(self, token):
        if token == "?":
            self.ternaries += 1
        elif token == ":" and self.ternaries:
            self.ternaries -= 1
            return True
        return False

    def _square_token(self, token):
        if token == "]":
            self.statemachine_return()
            return True
        if token != "[" or self._computed_property():
            return False
        self.function_name = ""
        self.sub_state(self.__class__(self.context))
        return True

    def _computed_property(self):
        return self.as_object and self._prev_token != "=" and not self._in_prop_value


class LizardExtension:
    def __call__(self, tokens, reader):
        if not any(type(state) is TypeScriptStates for state in reader.parallel_states):
            yield from tokens
            return
        reader.conditions.update(_DECISION_OPERATORS)
        stream = _TokenBuffer(_normalize_decisions(tokens))
        reader.parallel_states = [ExpressionStates(reader.context, stream)
                                  if type(state) is TypeScriptStates else state
                                  for state in reader.parallel_states]
        yield from stream
