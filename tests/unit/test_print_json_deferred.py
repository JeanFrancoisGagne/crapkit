"""`--json` prints its one object after the command's exit code is known.

A command hands its payload to `_print_json`, which queues it; `cli.parser.main`
prints it once the command has returned or raised. These tests run main over a
synthetic command table, so each ending a command can reach is spelled out:
return 0, return nonzero, raise a CrapkitError before or after queuing, queue
twice, or die on KeyboardInterrupt.
"""
import argparse
import json

import pytest

from crapkit.cli import _shared, parser
from crapkit.cli._shared import SCHEMA_VERSION, _print_json
from crapkit.errors import CrapkitError, ToolError


def _table(func) -> argparse.ArgumentParser:
    """The parser main builds, holding the one command `cmd`."""
    top = argparse.ArgumentParser(prog="crapkit")
    sub = top.add_subparsers(dest="command", required=True)
    cmd = sub.add_parser("cmd")
    cmd.add_argument("--json", action="store_true")
    cmd.set_defaults(func=func)
    return top


@pytest.fixture()
def run(monkeypatch, capsys):
    """main over `cmd`, answering (exit code, stdout, stderr). It also records
    what stdout held when the command ended, which the deferral keeps empty,
    and checks that main left the holder empty."""
    seen: list[str] = []

    def go(command, *flags):
        def handler(args):
            try:
                return command(args)
            finally:
                seen.append(capsys.readouterr().out)

        monkeypatch.setattr(parser, "build_parser", lambda: _table(handler))
        try:
            code = parser.main(["cmd", *flags])
        finally:
            assert _shared._queued == [], "main empties the holder on every way out"
        out = capsys.readouterr()
        return code, out.out, out.err

    go.seen = seen
    return go


def _objects(out: str) -> list[dict]:
    return [json.loads(line) for line in out.splitlines()]


def _queues(payload: dict, code: int = 0):
    def command(args):
        _print_json(payload)
        return code
    return command


def test_a_queued_payload_prints_once_after_the_command_returns_0(run):
    code, out, _ = run(_queues({"answer": 42}), "--json")

    assert code == 0
    assert _objects(out) == [{"answer": 42, "exit": 0, "schema": SCHEMA_VERSION, "status": "ok"}]
    assert run.seen == [""], "nothing reached stdout while the command ran"


def test_a_nonzero_return_prints_the_payload_once_and_main_returns_the_code(run):
    code, out, _ = run(_queues({"findings": 3}, code=6), "--json")

    assert code == 6
    assert _objects(out) == [{"exit": 6, "findings": 3, "schema": SCHEMA_VERSION, "status": "error"}]
    assert run.seen == [""]


def test_a_raise_after_queuing_prints_only_the_error_object(run):
    def command(args):
        _print_json({"partial": True})
        raise ToolError("every lane failed")

    code, out, err = run(command, "--json")

    assert code == 5
    assert _objects(out) == [{"error": {"kind": "tool", "message": "every lane failed"},
                              "exit": 5, "schema": SCHEMA_VERSION, "status": "error"}]
    assert "crapkit: every lane failed" in err
    assert run.seen == [""]


def test_a_raise_before_queuing_prints_the_error_object(run):
    def command(args):
        raise CrapkitError("no snapshot")

    code, out, _ = run(command, "--json")

    assert code == 1
    assert _objects(out) == [{"error": {"kind": "state", "message": "no snapshot"},
                              "exit": 1, "schema": SCHEMA_VERSION, "status": "error"}]


def test_a_raise_without_json_prints_nothing_on_stdout(run):
    def command(args):
        raise ToolError("every lane failed")

    code, out, err = run(command)

    assert (code, out) == (5, "")
    assert "every lane failed" in err


def test_a_second_payload_in_one_command_fails_naming_both(run):
    def command(args):
        _print_json({"first": 1})
        _print_json({"second": 2})
        return 0

    with pytest.raises(RuntimeError) as caught:
        run(command, "--json")

    assert "{'first': 1}" in str(caught.value)
    assert "{'second': 2}" in str(caught.value)


def test_a_command_killed_by_keyboard_interrupt_prints_no_payload(run, capsys):
    def command(args):
        _print_json({"half": "done"})
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        run(command, "--json")

    assert run.seen == [""], "the payload never reached stdout"
    assert capsys.readouterr().out == ""


def test_a_second_main_never_prints_what_the_first_one_queued(run, capsys):
    """The first call queues and then dies on an error main does not catch; the
    second prints its own payload and nothing of the first."""
    def dies(args):
        _print_json({"first": "call"})
        raise RuntimeError("crash")

    with pytest.raises(RuntimeError):
        run(dies, "--json")
    assert capsys.readouterr().out == ""

    _, out, _ = run(_queues({"second": "call"}), "--json")

    assert _objects(out) == [{"exit": 0, "schema": SCHEMA_VERSION, "second": "call", "status": "ok"}]
    assert run.seen == ["", ""], "neither call printed while its command ran"


def test_text_output_prints_nothing_new(run):
    def command(args):
        print("run 1 @ abc: 2 functions")
        return 0

    code, out, _ = run(command)

    assert (code, run.seen, out) == (0, ["run 1 @ abc: 2 functions\n"], "")


def test_version_json_prints_its_one_object(capsys):
    """`--version --json` is answered before any command runs, and still prints."""
    assert parser.main(["--version", "--json"]) == 0

    (payload,) = _objects(capsys.readouterr().out)
    assert payload["schema"] == SCHEMA_VERSION and "version" in payload
    assert _shared._queued == []
