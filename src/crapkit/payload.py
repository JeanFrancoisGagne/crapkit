"""One reader for what a crapkit command answered: its stdout and its exit code.

Schema 2 JSON payloads carry their own `schema`, `status` and `exit` stamp.
`read_outcome` reads that stamp for JSON objects, refusing older schemas and
exit-code mismatches as errors, and keeps the verdict-exit table for prose
and blank stdout (and for `stamp`).
"""
from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

Kind = Literal["payload", "error", "prose", "nothing"]
Status = Literal["ok", "fail", "error"]

SCHEMA_VERSION = 2  # bumped whenever a --json field is removed or retyped
_VALID_STATUSES = frozenset({"ok", "fail", "error"})


@dataclass(frozen=True)
class Outcome:
    """What one command answered.

    `kind` is `payload`, `error`, `prose` or `nothing`. `status` is `ok`,
    `fail` or `error` for a JSON object and None for prose or nothing.
    `failed` is true when `status` is `error`, or on a nonzero prose/nothing
    exit outside the command's verdict exits. `payload` holds the parsed JSON
    object (None for prose/nothing); `error` holds the error dict for `error`
    and None otherwise."""

    kind: Kind
    failed: bool
    exit_code: int
    payload: dict | None
    error: dict | None
    status: Status | None = None


def _verify_exits() -> frozenset[int]:
    """verify's verdict exits: the exit code of each finding kind that has one."""
    from . import verify

    return frozenset(row.exit for row in verify.FINDING_KINDS if row.exit is not None)


def _gate_exits() -> frozenset[int]:
    """rescore --gate's verdict exits: the codes the gate module maps its findings to."""
    from .cli import scoring

    return frozenset(scoring.GATE_VERDICT_EXITS)


def _exit_one() -> frozenset[int]:
    """The exit-1 verdict rows: `doctor` FAIL findings, `ratchet report --enforce`
    breached debt policy, and `step-coverage` when a scope's runner exits nonzero."""
    return frozenset({1})


def _no_exits() -> frozenset[int]:
    return frozenset()


_NO_ROW = ((), _no_exits)

# Each command that takes --json (and next-item, which prints JSON without it),
# with the words its argv also holds for the row to apply and the exits that row
# answers as a verdict. verify and `rescore --gate` read their codes from the
# table that decides them, so a new finding kind needs no edit here.
_VERDICT_EXITS: dict[str, tuple[tuple[str, ...], Callable[[], frozenset[int]]]] = {
    "brief": _NO_ROW, "claims": _NO_ROW, "clean": _NO_ROW, "coupling": _NO_ROW,
    "coverage": _NO_ROW, "doctor": ((), _exit_one), "duplication": _NO_ROW, "explain": _NO_ROW,
    "inventory": _NO_ROW, "mutate": _NO_ROW, "next-item": _NO_ROW, "overrides": _NO_ROW,
    "ratchet": (("report", "--enforce"), _exit_one),
    "rescore": (("--gate",), _gate_exits),
    "runs": _NO_ROW, "step": _NO_ROW, "step-coverage": ((), _exit_one), "trend": _NO_ROW,
    "verify": ((), _verify_exits),
    "worklist": _NO_ROW,
}


def _command_words(argv: Sequence[str]) -> list[str]:
    """Words before `--`, where options and the subcommand name live."""
    words = list(argv)
    return words[:words.index("--")] if "--" in words else words


def _verdict_codes(argv: Sequence[str]) -> frozenset[int]:
    """The exits the command `argv` names answers as a verdict. The command is
    the first word the table knows; words after `--` are values, never flags."""
    words = _command_words(argv)
    command = next((word for word in words if word in _VERDICT_EXITS), "")
    needs, exits = _VERDICT_EXITS.get(command, _NO_ROW)
    return exits() if set(needs) <= set(words) else frozenset()


def _status(argv: Sequence[str], exit_code: int, raised: bool) -> Status:
    """Outcome status for one command's ending."""
    if raised:
        return "error"
    if exit_code == 0:
        return "ok"
    return "fail" if exit_code in _verdict_codes(argv) else "error"


def stamp(argv: Sequence[str], exit_code: int, raised: bool) -> dict:
    """The schema 2 envelope keys for one JSON payload."""
    return {"schema": SCHEMA_VERSION, "status": _status(argv, exit_code, raised), "exit": exit_code}


def _parsed(stdout: str) -> tuple[Kind, dict | None]:
    """stdout's kind before stamp checks: nothing, prose, or payload with its dict."""
    if not stdout.strip():
        return "nothing", None
    try:
        parsed = json.loads(stdout)
    except ValueError:
        return "prose", None
    if not isinstance(parsed, dict):
        return "prose", None
    return "payload", parsed


def _refusal(document: dict, exit_code: int, message: str) -> Outcome:
    """A JSON object whose stamp is missing, old, or disagrees with exit_code."""
    return Outcome(
        kind="error",
        failed=True,
        exit_code=exit_code,
        payload=document,
        error={"kind": "schema", "message": message},
        status="error",
    )


def _schema_error(document: dict) -> str | None:
    """Refusal sentence when `document` is not a schema 2 payload, else None."""
    schema = document.get("schema")
    if type(schema) is int:
        if schema == SCHEMA_VERSION:
            return None
        if schema < SCHEMA_VERSION:
            return f"schema {schema} payload: crapkit before 0.9.0"
        return f"schema {schema} payload: expected schema {SCHEMA_VERSION}"
    return f"schema {schema!r} payload: expected schema {SCHEMA_VERSION}"


def _stamp_error(document: dict, exit_code: int) -> str | None:
    """Refusal sentence when a schema 2 stamp is invalid or disagrees with exit_code."""
    schema_msg = _schema_error(document)
    if schema_msg is not None:
        return schema_msg
    status = document.get("status")
    if status not in _VALID_STATUSES:
        return f"schema {SCHEMA_VERSION} payload has invalid status {status!r}"
    payload_exit = document.get("exit")
    if type(payload_exit) is not int:
        return f"schema {SCHEMA_VERSION} payload has invalid exit {payload_exit!r}"
    if payload_exit != exit_code:
        return f"payload exit {payload_exit} differs from process exit {exit_code}"
    return None


def _from_object(document: dict, exit_code: int) -> Outcome:
    """Read one JSON object from its schema 2 stamp, never from the verdict table."""
    refusal = _stamp_error(document, exit_code)
    if refusal is not None:
        return _refusal(document, exit_code, refusal)
    status: Status = document["status"]
    err = document.get("error")
    if status == "error" and isinstance(err, dict):
        return Outcome(kind="error", failed=True, exit_code=exit_code,
                       payload=document, error=err, status=status)
    return Outcome(kind="payload", failed=status == "error", exit_code=exit_code,
                   payload=document, error=None, status=status)


def _from_text(argv: Sequence[str], kind: Kind, exit_code: int) -> Outcome:
    """Read prose or blank stdout, which carry no stamp, through the verdict table."""
    prose_verdict = (kind == "prose" and "--json" not in _command_words(argv)
                     and exit_code in _verdict_codes(argv))
    failed = exit_code != 0 and not prose_verdict
    return Outcome(kind=kind, failed=failed, exit_code=exit_code,
                   payload=None, error=None, status=None)


def read_outcome(argv: Sequence[str], stdout: str, exit_code: int) -> Outcome:
    """What a crapkit command answered, read from its arguments (the words after
    `crapkit`, flags spelled in full), its stdout and its exit code."""
    kind, document = _parsed(stdout)
    if document is not None:
        return _from_object(document, exit_code)
    return _from_text(argv, kind, exit_code)
