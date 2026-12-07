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

from lizard_languages.code_reader import CodeStateMachine
from lizard_languages.javascript import JavaScriptReader
from lizard_languages.tsx import TSXReader
from lizard_languages.typescript import TypeScriptReader, TypeScriptStates

_ANGLE_DELTAS = {"<": 1, ">": -1}
_DESTRUCTURE_DELTAS = {"{": 1, "[": 1, "}": -1, "]": -1}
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
_TYPE_QUESTION_TOKEN = "?type"
_COND_TYPE_OBJECT_PREV = frozenset({"extends", "&", "|", "=>", "readonly", "infer", "keyof"})
_COND_TYPE_STOP = frozenset({";", "=", ",", ":"})
_TYPE_OBJECT_OPENERS = frozenset({
    ":", "=", "|", "&", "?", _TYPE_QUESTION_TOKEN, "=>",
    "extends", "infer", "keyof", "readonly", "is", "asserts",
})
_TYPE_CONT_PREV = frozenset({
    "=", "|", "&", _TYPE_QUESTION_TOKEN, ":", "=>",
    "extends", "infer", "keyof", "readonly", "typeof", "unique",
    "new", "abstract", "is", "asserts", ",", "<",
})
_TYPE_CONT_NEXT = frozenset({
    "|", "&", _TYPE_QUESTION_TOKEN, ":", "=>", "extends", "[", "<", "is",
})
_TYPE_ALIAS_CONT_PREV = _TYPE_CONT_PREV | {"?"}
_TYPE_ALIAS_CONT_NEXT = _TYPE_CONT_NEXT | {"?"}
_STMT_KEYWORDS = frozenset({
    "if", "else", "for", "while", "do", "switch", "case", "default",
    "try", "catch", "finally", "return", "throw", "break", "continue",
    "var", "let", "const", "function", "class", "export", "import",
    "debugger", "with", "yield", "await",
})
_NOT_TYPE_DEPTH0 = frozenset({
    "&&", "||", "??", "??=", "?.", "==", "!=", "===", "!==", "<=", ">=",
    "+", "*", "/", "%", "**", "++", "--", "!", "~", "^",
    "+=", "-=", "*=", "/=", "%=", "**=", "&=", "|=", "^=", "<<=", ">>=", ">>>=",
    "&&=", "||=",
})
_TYPE_STOP_DEPTH0 = frozenset({";", ",", ")", "]", "}", "=", "?"}) | _STMT_KEYWORDS | _NOT_TYPE_DEPTH0
_EXPR_CONT_START = frozenset({"?", ":", "&&", "||", "??", ".", "?."})
_EXPR_CONT_END = frozenset({
    "?", ":", "&&", "||", "??", "+", "-", "*", "/", "%", "**",
    "==", "!=", "===", "!==", "<", "<=", ">=", "&", "|", "^",
    "<<", ">>", ">>>", ".", "?.", "as", "satisfies", "in", "instanceof",
})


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


def _is_cond_type_stop(tok: str, prev: str) -> bool:
    if tok in _COND_TYPE_STOP:
        return True
    return tok == "{" and prev not in _COND_TYPE_OBJECT_PREV


def _step_cond_depth(tok: str, angle: int, brackets: list[int]) -> int | None:
    if tok == "<":
        return angle + 1
    if tok == ">":
        return angle - 1 if angle > 0 else None
    return angle if _step_brackets(tok, brackets) else None


def _cond_depth0_outcome(tok: str, prev: str, angle: int, brackets: list[int]) -> int:
    """1 when TOK is the conditional-type `?`, -1 when the scan stops, 0 to continue."""
    if angle != 0 or any(brackets):
        return 0
    if tok == "?":
        return 1
    return -1 if _is_cond_type_stop(tok, prev) else 0


def _find_cond_type_question(buf: _TokenBuffer) -> int | None:
    """Peek index of the conditional-type `?` following `extends`, or None."""
    angle, brackets, prev, index = 0, [0, 0, 0], "extends", 0
    while (step := _next_code(buf, index))[0] is not None:
        tok, next_idx, _ = step
        outcome = _cond_depth0_outcome(tok, prev, angle, brackets)
        if outcome:
            return next_idx - 1 if outcome > 0 else None
        angle = _step_cond_depth(tok, angle, brackets)
        if angle is None:
            return None
        prev, index = tok, next_idx
    return None


def _maybe_mark_cond_question(token: str, prev_code: str | None, buf: _TokenBuffer,
                              pos: int, marked: set[int]) -> None:
    if token != "extends" or prev_code in (".", "?."):
        return
    offset = _find_cond_type_question(buf)
    if offset is not None:
        marked.add(pos + 1 + offset)


def _neutralize_cond_type_questions(tokens):
    """Rewrite conditional-type `?` tokens so ccn and cognitive skip them."""
    buf = _TokenBuffer(tokens)
    marked: set[int] = set()
    prev_code: str | None = None
    for pos, token in enumerate(buf):
        if pos in marked:
            marked.discard(pos)
            prev_code = _TYPE_QUESTION_TOKEN
            yield _TYPE_QUESTION_TOKEN
            continue
        _maybe_mark_cond_question(token, prev_code, buf, pos, marked)
        if not _is_trivia(token):
            prev_code = token
        yield token


def _is_ident_start(token: str) -> bool:
    return bool(token) and (token[0].isalpha() or token[0] in ("_", "$", "#"))


def _is_single_generic_token(token: str) -> bool:
    return len(token) > 1 and token.startswith("<") and token.endswith(">")


class _TypeAnnotationStates(CodeStateMachine):
    """Read a TypeScript type annotation, including function and conditional types."""

    def __init__(self, context, *, allow_arrow_end: bool = False):
        super().__init__(context)
        self.saved_token: str | None = None
        self.allow_arrow_end = allow_arrow_end
        self.brackets = [0, 0, 0]
        self.angle = 0
        self.prev = ":"
        self.in_extends = False
        self.cond_depth = 0
        self.started = False

    def _stop(self, token: str) -> None:
        self.saved_token = token
        self.statemachine_return()

    def _stops_at_depth0(self, token: str) -> bool:
        if token in _TYPE_STOP_DEPTH0:
            return True
        if token in ("-", "{") and self.prev not in _TYPE_OBJECT_OPENERS:
            return True
        return self._stops_on_arrow(token) or self._stops_on_newline(token)

    def _stops_on_arrow(self, token: str) -> bool:
        if token == ":" and self.cond_depth == 0:
            return True
        return (token == "=>" and self.allow_arrow_end
                and not self.in_extends and self.cond_depth == 0)

    def _stops_on_newline(self, token: str) -> bool:
        if not (self.started and self.context.newline):
            return False
        return self.prev not in _TYPE_CONT_PREV and token not in _TYPE_CONT_NEXT

    def _update_cond(self, token: str) -> None:
        if token == "extends":
            self.in_extends = True
        elif token == _TYPE_QUESTION_TOKEN:
            self.in_extends = False
            self.cond_depth += 1
        elif token == ":" and self.cond_depth > 0:
            self.cond_depth -= 1

    def _state_global(self, token):
        if self.angle == 0 and not any(self.brackets):
            if self._stops_at_depth0(token):
                self._stop(token)
                return
            self._update_cond(token)
        if token == ">" and self.angle == 0:
            self._stop(token)
            return
        self.angle += _ANGLE_DELTAS.get(token, 0)
        _step_brackets(token, self.brackets)
        self.started = True
        self.prev = token


class _TypeAliasStates(CodeStateMachine):
    """Skip a TypeScript `type Name<...> = ...` declaration, single- or multi-line."""

    def __init__(self, context):
        super().__init__(context)
        self.saved_token: str | None = None
        self.aborted_name = False
        self.phase = 0
        self.angle = 0
        self.brackets = [0, 0, 0]
        self.prev = ""

    def _exit(self, token: str | None = None) -> None:
        self.saved_token = token
        self.statemachine_return()

    def _state_global(self, token):
        if self.phase == 0:
            self._phase_name(token)
        elif self.phase == 1:
            self._phase_head(token)
        elif self.phase == 2:
            self._phase_body(token)
        else:
            self._phase_generics(token)

    def _phase_name(self, token: str) -> None:
        if _is_ident_start(token):
            self.phase = 1
        else:
            self.aborted_name = True
            self._exit(token)

    def _phase_head(self, token: str) -> None:
        if token == "<":
            self.angle = 1
            self.phase = 3
        elif _is_single_generic_token(token):
            return
        elif token == "=":
            self.phase = 2
            self.prev = "="
        elif token == ";":
            self._exit()
        else:
            self._exit(token)

    def _phase_generics(self, token: str) -> None:
        self.angle += _ANGLE_DELTAS.get(token, 0)
        if self.angle == 0:
            self.phase = 1

    def _stops_body(self, token: str) -> bool:
        if token in ("}",) or token in _STMT_KEYWORDS:
            return True
        return (self.context.newline and self.prev not in _TYPE_ALIAS_CONT_PREV
                and token not in _TYPE_ALIAS_CONT_NEXT)

    def _phase_body(self, token: str) -> None:
        if self.angle == 0 and not any(self.brackets):
            if token == ";":
                self._exit()
                return
            if self._stops_body(token):
                self._exit(token)
                return
        self.angle = max(0, self.angle + _ANGLE_DELTAS.get(token, 0))
        _step_brackets(token, self.brackets)
        self.prev = token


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
        self._dec_in_type = False
        self._dec_skip_fn_type = False
        self._dec_brackets = [0, 0, 0]
        self._dec_angle = 0
        self._dec_destructure = 0
        self._is_arrow_candidate = True
        self.in_class_body = False
        self._expecting_class_body = False
        self._in_case_label = False
        self._after_case_colon = False

    def __call__(self, token, reader=None):
        if self._state(token):
            self.next(self.saved_state)
            cb = self.callback
            self.callback = None
            if cb:
                cb()
        self.last_token = token
        self.last_line = self.context.current_line
        if self.to_exit:
            return True

    def sub_state(self, state, callback=None, token=None):
        if isinstance(state, ExpressionStates):
            state.array_expression = self.child_array
            state.stream = self.stream
            state.in_arrow_expr = (self.expression_body or self.in_arrow_expr) and not state.as_object
        return super().sub_state(state, callback, token)

    def read_object(self):
        in_class = self._expecting_class_body
        self._expecting_class_body = False

        def callback():
            self.next(self._state_global)

        object_reader = self.__class__(self.context)
        object_reader.as_object = True
        object_reader.in_class_body = in_class
        object_reader._static_seen = self._static_seen
        object_reader._async_seen = self._async_seen
        self.sub_state(object_reader, callback)
        self._static_seen = False
        self._async_seen = False

    def _start_arrow(self) -> None:
        if not self.started_function:
            self._push_function_to_stack()
        self.function_name = ""
        self._async_seen = False
        self._static_seen = False
        self._state = self._arrow_function

    def _handle_arrow_operator(self) -> None:
        if self.expression_body:
            child = self.__class__(self.context)
            child.expression_child = True
            self.next(self._state_global)
            self.sub_state(child, self._pop_function_from_stack)
            child._start_arrow()
        else:
            self._start_arrow()

    def _arrow_function(self, token):
        self.expression_body = token != "{"
        newline = self.context.newline
        if self.expression_body:
            self.context.newline = False
        try:
            super()._arrow_function(token)
        finally:
            self.context.newline = newline

    def _pop_function_from_stack(self):
        if self.expression_body and self.started_function:
            fn = self.context.current_function
            if self.context.newline and self.context.current_line > self.last_line:
                fn.nloc = max(1, fn.nloc - 1)
            fn.end_line = max(fn.start_line, self.last_line)
        super()._pop_function_from_stack()
        self.expression_body = False
        self._type_arg_depth = 0

    def _function(self, token):
        if token == "<":
            self._consume_generic_type_params(self._function)
            return
        super()._function(token)

    def _consume_generic_type_params(self, return_state=None):
        target = return_state or self._state_global
        depth = 1

        def consume(token):
            nonlocal depth
            depth += _ANGLE_DELTAS.get(token, 0)
            if depth == 0:
                self.next(target)

        self.next(consume)

    def _exits_dec_fn_type(self, token: str) -> bool:
        if self._dec_angle != 0 or any(self._dec_brackets):
            return False
        if token == ">" and getattr(self, "_generic_depth_in_dec", 0) > 0:
            self._dec_skip_fn_type = False
            return True
        if token in (",", "=", ")"):
            self._dec_in_type = False
            self._dec_skip_fn_type = False
            return True
        return False

    def _consume_dec_type(self, token: str) -> bool:
        if not self._dec_skip_fn_type:
            return self._enter_or_exit_dec_type(token)
        if self._exits_dec_fn_type(token):
            return False
        self._dec_angle = max(0, self._dec_angle + _ANGLE_DELTAS.get(token, 0))
        _step_brackets(token, self._dec_brackets)
        return True

    def _enter_or_exit_dec_type(self, token: str) -> bool:
        if token == "(":
            self._dec_skip_fn_type = True
            self._dec_brackets = [1, 0, 0]
            self._dec_angle = 0
            return True
        if token in (",", "=", ")") and not getattr(self, "_generic_depth_in_dec", 0):
            self._dec_in_type = False
        return False

    def _track_dec_structure(self, token: str) -> bool:
        if token == "(":
            self._dec_skip_fn_type = False
            self._dec_brackets = [0, 0, 0]
            self._dec_angle = 0
            self._dec_destructure = 0
            return False
        self._dec_destructure = max(0, self._dec_destructure + _DESTRUCTURE_DELTAS.get(token, 0))
        if token == ":" and self.typed and self._dec_destructure == 0:
            self._dec_in_type = True
            return True
        return False

    def _dec(self, token):
        if self._dec_in_type:
            if self._consume_dec_type(token):
                return
        elif self._track_dec_structure(token):
            return
        super()._dec(token)

    def _expecting_func_opening_bracket(self, token):
        if token == ":" and self.typed:
            self._state = self._state_global
            self._consume_type_annotation(allow_arrow_end=self._is_arrow_candidate)
            return
        super()._expecting_func_opening_bracket(token)

    def _consume_type_annotation(self, *, allow_arrow_end: bool = False):
        type_states = _TypeAnnotationStates(self.context, allow_arrow_end=allow_arrow_end)

        def callback():
            if type_states.saved_token:
                self(type_states.saved_token)

        self.sub_state(type_states, callback)

    def _consume_type_alias(self) -> None:
        alias_states = _TypeAliasStates(self.context)

        def callback():
            if alias_states.aborted_name:
                self.last_tokens = "type"
            if alias_states.saved_token:
                self(alias_states.saved_token)

        self.sub_state(alias_states, callback)

    def _keeps_expression_open(self, token: str) -> bool:
        if not self.expression_body:
            return False
        return (self.array_expression or token in _EXPR_CONT_START
                or self.last_token in _EXPR_CONT_END)

    def _state_global(self, token):
        self.child_array = token == "[" or (self.array_expression and token != "{")
        newline = self.context.newline
        if self._keeps_expression_open(token):
            self.context.newline = False
        try:
            self._global_token(token)
        finally:
            self.context.newline = newline

    def _case_block_token(self, token: str) -> bool:
        if not self._after_case_colon:
            return False
        self._after_case_colon = False
        if token == "{" and not self.started_function:
            self.sub_state(self.__class__(self.context))
            return True
        return False

    def _prefix_global_token(self, token: str) -> bool:
        if self._case_block_token(token):
            return True
        if self._type_arg_token(token) or self._ts_syntax_token(token):
            return True
        if token == "?.":
            self._optional_chain_token()
            return True
        if token == "=>":
            self._handle_arrow_operator()
            return True
        return False

    def _global_token(self, token):
        if self._prefix_global_token(token):
            return
        self._separate_comma(token)
        if self._end_nested_expression(token):
            return
        if self._ternary_token(token) or self._colon_token(token) or self._square_token(token):
            return
        self._track_declaration_kind(token)
        super()._state_global(token)

    def _starts_as_type(self, token: str) -> bool:
        if token not in ("as", "satisfies") or self._prev_token in (".", "?."):
            return False
        nxt, _, _ = _next_code(self.stream, 0)
        return nxt != "const"

    def _ts_syntax_token(self, token: str) -> bool:
        if not self.typed:
            return False
        if token == "type" and not self.as_object:
            self._consume_type_alias()
            return True
        if self._starts_as_type(token):
            self._consume_type_annotation(allow_arrow_end=False)
            return True
        return False

    def _object_colon_token(self, token: str) -> bool:
        if self.in_class_body and self.typed and not self._in_prop_value:
            self._consume_type_annotation(allow_arrow_end=False)
            self._prev_token = token
            return True
        return False

    def _colon_token(self, token: str) -> bool:
        if token != ":":
            return False
        if self._in_case_label:
            self._in_case_label = False
            self._after_case_colon = True
            self._remember_operator(token)
            return True
        if self.as_object:
            return self._object_colon_token(token)
        if not self.typed:
            self._remember_operator(token)
            return True
        self._consume_type_annotation(allow_arrow_end=(self.last_token == ")"))
        self._prev_token = token
        return True

    def _track_scope_markers(self, token: str) -> None:
        if self._prev_token not in (".", "?."):
            if token == "class":
                self._expecting_class_body = True
            elif token in ("case", "default") and not self.as_object:
                self._in_case_label = True
        if token == ";":
            self._expecting_class_body = False

    def _track_declaration_kind(self, token: str) -> None:
        self._track_scope_markers(token)
        if token == "function":
            self._is_arrow_candidate = False
        elif token == "(":
            self._is_arrow_candidate = (
                not self.as_object or self.last_tokens == "=" or self._in_prop_value)

    def _optional_chain_token(self) -> None:
        self.last_tokens += "?."
        self._prev_token = "."
        nxt, _, _ = _next_code(self.stream, 0)
        if nxt not in ("(", "["):
            self._state = self._field

    def _in_typed_expression(self) -> bool:
        return self.typed and (self.expression_body or self.in_arrow_expr)

    def _can_scan_type_args(self) -> bool:
        if not self.typed:
            return False
        return self._in_typed_expression() or not self.as_object or self._in_prop_value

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
        if self.as_object and self._in_typed_expression():
            self._remember_operator(token)
            return True
        return False

    def _type_arg_token(self, token: str) -> bool:
        if self._type_arg_depth:
            self._consume_type_arg(token)
            return True
        if token == "<" and self._can_scan_type_args():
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
        normalized = _normalize_decisions(tokens)
        if uses_type_syntax(reader.context.fileinfo.filename):
            normalized = _neutralize_cond_type_questions(normalized)
        stream = _TokenBuffer(normalized)
        reader.parallel_states = [ExpressionStates(reader.context, stream)
                                  if type(state) is TypeScriptStates else state
                                  for state in reader.parallel_states]
        yield from stream
