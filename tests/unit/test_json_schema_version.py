"""Every --json payload carries a schema integer, so a wrapper that pinned an
old shape fails loudly on a renamed field instead of reading it as an empty
queue. One version for the whole surface: any removed or retyped field bumps it.
"""
import json

from crapkit.cli._shared import SCHEMA_VERSION, _print_json, flush_json


def _printed(payload: dict, capsys) -> str:
    """What stdout holds once main flushes the payload a command queued."""
    _print_json(payload)
    flush_json(0, False)
    return capsys.readouterr().out


def test_print_json_stamps_the_schema_version(capsys):
    payload = json.loads(_printed({"answer": 42}, capsys))
    assert payload == {"answer": 42, "schema": SCHEMA_VERSION}


def test_print_json_keeps_keys_sorted(capsys):
    out = _printed({"b": 1, "a": 2}, capsys)
    assert out.index('"a"') < out.index('"b"') < out.index('"schema"')


def test_the_version_is_a_positive_int():
    assert isinstance(SCHEMA_VERSION, int) and SCHEMA_VERSION >= 1
