"""Every --json payload carries schema 2, status and exit, so a wrapper that pinned
an old shape fails loudly on a renamed field instead of reading it as an empty
queue. One version for the whole surface: any removed or retyped field bumps it.
"""
import json

from crapkit import payload as payload_mod
from crapkit.cli._shared import SCHEMA_VERSION, _print_json, flush_json


def _printed(payload: dict, capsys, exit_code: int = 0, raised: bool = False,
             argv: tuple[str, ...] = ()) -> str:
    """What stdout holds once main flushes the payload a command queued."""
    _print_json(payload)
    flush_json(exit_code, raised, argv)
    return capsys.readouterr().out


def test_print_json_stamps_the_schema_version_status_and_exit(capsys):
    payload = json.loads(_printed({"answer": 42}, capsys))
    assert payload == {"answer": 42, "exit": 0, "schema": 2, "status": "ok"}


def test_print_json_keeps_keys_sorted(capsys):
    out = _printed({"b": 1, "a": 2}, capsys)
    assert out.index('"a"') < out.index('"b"') < out.index('"exit"') < out.index('"schema"') < out.index('"status"')


def test_the_version_is_2_and_shared_imports_payload_schema_version():
    assert SCHEMA_VERSION == 2
    assert SCHEMA_VERSION is payload_mod.SCHEMA_VERSION
