"""A Lua reader that keeps colon-method names (`Table:method`). Upstream: lizard
1.24.0's LuaReader.

Stock lizard inherits RubylikeStateMachine._def_continue, which appends `.` and
the field name to a dot method (`function M.foo()`) and treats any other token
as the body's start. On `function M:foo(a)` it stopped at `:`, named every
method of the table `M`, and dropped its parameter list. Adding `:` beside `.`
gives `function M:foo()` the name `M:foo` and `function A.B:m()` the name
`A.B:m`; every ccn equals stock lizard's.

Registration follows crapkit.lizardruby: `register()` rebinds `LuaReader` in
`lizard_languages` and verifies it through `lizard.get_reader_for`. analyze.py
calls it at module scope. tests/unit/test_lizardlua.py pins stock lizard's
answer so this module retires when upstream fixes it.
"""
from __future__ import annotations

from ._pygdefer import deferred_pygments

with deferred_pygments():  # lizard's Erlang reader would load pygments here
    import lizard
    import lizard_languages
    from lizard_languages.lua import LuaReader as _StockLuaReader
    from lizard_languages.lua import LuaStateMachine

# Any filename picks the reader; the file is never opened.
_PROBE = "crapkit_registration_probe.lua"


class CorrectedLuaStates(LuaStateMachine):
    """lizard's Lua state machine, keeping a colon method's own name (`Table:method`)."""

    def _def_continue(self, token):
        if token == ":":
            self.context.add_to_function_name(token)
            self.next(self._def_class_method)
        else:
            super()._def_continue(token)


class CorrectedLuaReader(_StockLuaReader):
    """lizard's LuaReader on CorrectedLuaStates: colon methods keep their names, same ccn."""

    # pylint: disable=too-few-public-methods

    def __init__(self, context):
        super().__init__(context)
        self.parallel_states = [CorrectedLuaStates(context)]


def register() -> None:
    """Make lizard resolve `.lua` to CorrectedLuaReader. Idempotent.

    Raises RuntimeError when the rebind does not reach lizard's own resolution.
    A Lua file measured with the stock reader names every colon method after its
    table and keys them by file order.
    """
    lizard_languages.LuaReader = CorrectedLuaReader
    resolved = lizard.get_reader_for(_PROBE)
    if resolved is not CorrectedLuaReader:
        raise RuntimeError(_unregistered(resolved))


def _unregistered(resolved: type | None) -> str:
    name = getattr(resolved, "__name__", "no reader")
    return (f"crapkit.lizardlua.register() did not take: lizard resolves '.lua' to "
            f"{name}, not CorrectedLuaReader. lizard {lizard.version} picks readers "
            f"some other way than lizard_languages.languages(); rewrite register() "
            f"against the new mechanism.")
