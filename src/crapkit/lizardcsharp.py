"""A C# reader that scores switch expressions and property/indexer accessors.
Upstream: lizard 1.24.0's CSharpReader.

Stock lizard's CSharpReader has three gaps:

  * An expression-bodied switch-expression member (`int S(int x) => x switch { ... };`)
    confirms the function at `=>` without clearing lizard's `pending_function`, so the
    switch's `{` and `}` close the function early and the trailing `;` appends `*global*`,
    making the whole file unanalyzable.
  * A switch expression inside any member counts zero arms in `ccn_std`, so a three-arm
    switch expression reads ccn 1.
  * Property and indexer accessors (`get`, `set`, `init`) are not opened under their
    member, so an `if` inside a getter comes back as a function named `C::if`, and an
    expression-bodied property (`int P => x > 0 ? 1 : 0;`) gets no row.

Convention:
  * Each non-discard `=>` arm of a `switch` expression adds 1 to `ccn_std` (`_ =>` is
    free, matching NIST SP 500-235 sec. 4.1). `analyze._ModifiedDelta` asks `counts_prong`
    about the same `=>` and subtracts 1 per counted arm against the +1 it adds on `switch`,
    so `ccn_mod` and gated `ccn = min(ccn_std, ccn_mod)` count each switch expression once.
  * Property and indexer accessor bodies (`get`, `set`, `init`) record one row named after
    the member (`C::P`, `C::this [ int i]`) with the member's span; auto-properties
    (`{ get; set; }`) emit no row.

Registration follows crapkit.lizardkotlin: `register()` rebinds `CSharpReader` in
`lizard_languages` and verifies it through `lizard.get_reader_for`. analyze.py calls it at
module scope. tests/unit/test_lizardcsharp.py pins stock lizard's wrong answers so this
module retires when upstream fixes them.
"""
from __future__ import annotations

from ._pygdefer import deferred_pygments

with deferred_pygments():  # lizard's Erlang reader would load pygments here
    import lizard
    import lizard_languages
    from lizard_languages.clike import CLikeNestingStackStates
    from lizard_languages.code_reader import CodeStateMachine
    from lizard_languages.csharp import CSharpReader as _StockCSharpReader
    from lizard_languages.csharp import CSharpStates as _StockCSharpStates

# Any filename picks the reader; the file is never opened.
_PROBE = "crapkit_registration_probe.cs"

_BRACKETS = {"(": 1, "[": 1, "{": 1, ")": -1, "]": -1, "}": -1}
_INDEXER_OPEN = ("(", "<", "[")
_INDEXER_CLOSE = (")", ">", "]")
_ACCESSORS = frozenset({"get", "set", "init"})
_TYPE_HEADERS = frozenset({"namespace", "interface"})
_DISCARD = "_"
_NON_KEYWORD_BEFORE_SWITCH = frozenset({".", "@"})


class _SwitchFrame:
    """State of one open C# switch expression (`expr switch { pattern => body, ... }`)."""

    def __init__(self) -> None:
        self.depth = 0
        self.in_arm_body = False
        self.pattern_tokens = 0
        self.only_discard = False

    def counts_arrow(self) -> bool:
        """True when an incoming `=>` at this point is a non-discard arm arrow."""
        return not self.in_arm_body and self.depth == 0 and not self.only_discard

    def reset_arm(self) -> None:
        self.in_arm_body = False
        self.pattern_tokens = 0
        self.only_discard = False

    def record_pattern(self, token: str) -> None:
        self.pattern_tokens += 1
        self.only_discard = self.pattern_tokens == 1 and token == _DISCARD


class _SwitchExpressionStates(CodeStateMachine):
    """Count non-discard arms of C# switch expressions across every member kind.

    Runs beside CorrectedCSharpStates. `counts_next_arrow()` answers analyze._ModifiedDelta
    before this machine processes `=>`, so `ccn_std` and `modified_delta` stay symmetric.
    """

    def __init__(self, context) -> None:
        super().__init__(context)
        self._stack: list[_SwitchFrame] = []
        self._after_switch = False

    def counts_next_arrow(self) -> bool:
        """Whether the next `=>` token will be counted as a switch-expression arm."""
        return bool(self._stack) and self._stack[-1].counts_arrow()

    def _state_global(self, token: str) -> None:
        if self._consume_switch_open(token):
            return
        if token == "switch" and self.last_token not in _NON_KEYWORD_BEFORE_SWITCH:
            self._after_switch = True
            return
        if self._stack:
            self._step_frame(self._stack[-1], token)

    def _consume_switch_open(self, token: str) -> bool:
        if not self._after_switch:
            return False
        self._after_switch = False
        if token == "{":
            self._stack.append(_SwitchFrame())
            return True
        return False

    def _step_frame(self, frame: _SwitchFrame, token: str) -> None:
        if frame.depth == 0 and self._step_arm_boundary(frame, token):
            return
        frame.depth += _BRACKETS.get(token, 0)
        if not frame.in_arm_body:
            frame.record_pattern(token)

    def _step_arm_boundary(self, frame: _SwitchFrame, token: str) -> bool:
        if token == "}":
            self._stack.pop()
            return True
        if token == ",":
            frame.reset_arm()
            return True
        if token == "=>" and not frame.in_arm_body:
            self._finish_arm_pattern(frame)
            return True
        return False

    def _finish_arm_pattern(self, frame: _SwitchFrame) -> None:
        if not frame.only_discard:
            self.context.add_condition()
        frame.in_arm_body = True


class CorrectedCSharpStates(_StockCSharpStates):
    """lizard's CSharpStates with switch-safe expression bodies, properties and indexers."""

    def __init__(self, context) -> None:
        super().__init__(context)
        self._candidate_name = ""
        self._body_depth = 0
        self._has_accessor_body = False
        self._expect_accessor = False

    def try_new_function(self, name: str) -> None:
        self._candidate_name = name
        super().try_new_function(name)

    def _state_global(self, token: str) -> None:
        if token in _TYPE_HEADERS:
            self._state = self._state_type_header
        elif token == "enum":
            self._state = self._state_enum_header
        elif token == "=":
            self._start_initializer()
        else:
            super()._state_global(token)

    def _state_class_declaration(self, token: str) -> None:
        if token == ";":
            self._state = self._state_global
        elif token in ("class", "struct") and not self.class_name:
            return
        else:
            super()._state_class_declaration(token)

    def _state_type_header(self, token: str) -> None:
        if token in ("{", ";"):
            self._state = self._state_global

    def _state_enum_header(self, token: str) -> None:
        if token == "{":
            self._body_depth = 1
            self._state = self._state_skip_braces

    def _state_skip_braces(self, token: str) -> None:
        self._body_depth += (token == "{") - (token == "}")
        if self._body_depth == 0:
            self._state = self._state_global

    def _start_initializer(self) -> None:
        self._body_depth = 0
        self._state = self._state_initializer

    def _state_initializer(self, token: str) -> None:
        if self._body_depth == 0 and token == ";":
            self._state = self._state_global
        else:
            self._body_depth += _BRACKETS.get(token, 0)

    def _state_function(self, token: str) -> None:
        if token == "=>":
            self._enter_expression_body()
        elif token == "{":
            self._enter_property_body()
        elif token == "[" and self._candidate_name == "this":
            self._enter_indexer_params()
        elif token == "=":
            self._start_initializer()
        else:
            super()._state_function(token)

    def _state_dec_to_imp(self, token: str) -> None:
        if token == "=>":
            self._enter_expression_body()
        else:
            super()._state_dec_to_imp(token)

    def _enter_expression_body(self) -> None:
        # Clear pending_function so `{` inside an expression body (switch expression,
        # object initializer, lambda block) pushes BARE_NESTING instead of closing the
        # function early and letting the trailing `;` emit `*global*`.
        self.context.confirm_new_function()
        self.context.start_new_function_nesting(None)
        self._body_depth = 0
        self._state = self._state_expression_body

    def _state_expression_body(self, token: str) -> None:
        if token == ";" and self._body_depth == 0:
            self.context.end_of_function()
            self._state = self._state_global
        else:
            self._body_depth += _BRACKETS.get(token, 0)

    def _enter_property_body(self) -> None:
        self.context.confirm_new_function()
        self._body_depth = 1
        self._has_accessor_body = False
        self._expect_accessor = False
        self._state = self._state_property_body

    def _state_property_body(self, token: str) -> None:
        if self._body_depth == 1 and self._step_property_top(token):
            return
        self._body_depth += (token == "{") - (token == "}")

    def _close_property(self) -> None:
        # Auto-properties (`{ get; set; }`) have no accessor body and emit no row.
        if not self._has_accessor_body:
            self.context.forgive = True
        self._state = self._state_global

    def _step_property_top(self, token: str) -> bool:
        if token == "}":
            self._close_property()
            return True
        if token in _ACCESSORS:
            self._expect_accessor = True
            return True
        if not self._expect_accessor:
            return False
        return self._step_accessor_opener(token)

    def _step_accessor_opener(self, token: str) -> bool:
        self._expect_accessor = False
        if token == ";":
            return True
        if token in ("{", "=>"):
            self._has_accessor_body = True
        return False

    def _enter_indexer_params(self) -> None:
        # Space before `[` keeps `keys.bare_name` and `analysis_inventory.bare` at `this`.
        self.context.add_to_long_function_name(" [")
        self.bracket_stack = ["["]
        self._state = self._state_indexer_params

    def _state_indexer_params(self, token: str) -> None:
        if token in _INDEXER_OPEN:
            self.bracket_stack.append(token)
        elif token in _INDEXER_CLOSE:
            self.bracket_stack.pop()
            self.context.add_to_long_function_name(token)
            if not self.bracket_stack:
                self._state = self._state_indexer_to_imp
            return
        elif len(self.bracket_stack) == 1:
            self.context.parameter(token)
            return
        self.context.add_to_long_function_name(token)

    def _state_indexer_to_imp(self, token: str) -> None:
        if token == "{":
            self._enter_property_body()
        elif token == "=>":
            self._enter_expression_body()
        else:
            self.next(self._state_global, token)


class CorrectedCSharpReader(_StockCSharpReader):
    """lizard's CSharpReader with switch expressions and property/indexer accessors."""

    # pylint: disable=too-few-public-methods

    def __init__(self, context) -> None:
        super().__init__(context)
        self._switch_states = _SwitchExpressionStates(context)
        self.parallel_states = [
            CorrectedCSharpStates(context),
            CLikeNestingStackStates(context),
            self._switch_states,
        ]

    def counts_prong(self, _previous) -> bool:
        """Whether the incoming `=>` is a counted switch-expression arm."""
        return self._switch_states.counts_next_arrow()


def register() -> None:
    """Make lizard resolve `.cs` to CorrectedCSharpReader. Idempotent.

    Raises RuntimeError when the rebind does not reach lizard's own resolution.
    A C# file measured with the stock reader refuses expression-bodied switch
    members, drops switch-expression arms and misnames property-getter branches.
    """
    lizard_languages.CSharpReader = CorrectedCSharpReader
    resolved = lizard.get_reader_for(_PROBE)
    if resolved is not CorrectedCSharpReader:
        raise RuntimeError(_unregistered(resolved))


def _unregistered(resolved: type | None) -> str:
    name = getattr(resolved, "__name__", "no reader")
    return (f"crapkit.lizardcsharp.register() did not take: lizard resolves '.cs' to "
            f"{name}, not CorrectedCSharpReader. lizard {lizard.version} picks readers "
            f"some other way than lizard_languages.languages(); rewrite register() "
            f"against the new mechanism.")
