"""One reader for what a crapkit command answered: its stdout and its exit code.

A command run with `--json` prints one JSON object on stdout, and some commands
exit nonzero on a verdict they still print as a payload (verify's 6, `rescore
--gate`'s 3 and 6). `read_outcome` tells such a verdict from a failure, so the
MCP bridge and any wrapper read one answer instead of deciding on their own.
"""
from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

Kind = Literal["payload", "error", "prose", "nothing"]
Status = Literal["ok", "fail", "error"]

SCHEMA_VERSION = 2  # bumped whenever a --json field is removed or retyped


@dataclass(frozen=True)
class Outcome:
    """What one command answered.

    `kind` comes from stdout alone: `payload` for a JSON object, `error` for a
    JSON object whose `error` key holds an object, `prose` for any other text
    (a JSON array too), `nothing` for blank stdout. `failed` is true for an
    error object, and for a nonzero exit that is not one of the command's
    verdict exits carrying its payload. `payload` is the object stdout printed
    (the whole error document for `error`), None for prose and nothing;
    `error` is that document's error object, None for every other kind."""

    kind: Kind
    failed: bool
    exit_code: int
    payload: dict | None
    error: dict | None


def _verify_exits() -> frozenset[int]:
    """verify's verdict exits: the exit code of each finding kind that has one."""
    from . import verify

    return frozenset(row.exit for row in verify.FINDING_KINDS if row.exit is not None)


def _gate_exits() -> frozenset[int]:
    """rescore --gate's verdict exits: the codes the gate module maps its findings to."""
    from .cli import scoring

    return frozenset(scoring.GATE_VERDICT_EXITS)


def _enforce_exits() -> frozenset[int]:
    """The one hand-written row: `ratchet report --enforce` exits 1 on a breached
    debt policy, which is no finding kind (README, Exit 1 means one of three things)."""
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
    "coverage": _NO_ROW, "doctor": _NO_ROW, "duplication": _NO_ROW, "explain": _NO_ROW,
    "inventory": _NO_ROW, "mutate": _NO_ROW, "next-item": _NO_ROW, "overrides": _NO_ROW,
    "ratchet": (("report", "--enforce"), _enforce_exits),
    "rescore": (("--gate",), _gate_exits),
    "runs": _NO_ROW, "trend": _NO_ROW,
    "verify": ((), _verify_exits),
    "worklist": _NO_ROW,
}


def _verdict_codes(argv: Sequence[str]) -> frozenset[int]:
    """The exits the command `argv` names answers as a verdict. The command is
    the first word the table knows; words after `--` are values, never flags."""
    words = list(argv)
    words = words[:words.index("--")] if "--" in words else words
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
    """stdout's kind, and the object it printed when it printed one."""
    if not stdout.strip():
        return "nothing", None
    try:
        parsed = json.loads(stdout)
    except ValueError:
        return "prose", None
    if not isinstance(parsed, dict):
        return "prose", None
    return ("error" if isinstance(parsed.get("error"), dict) else "payload"), parsed


def read_outcome(argv: Sequence[str], stdout: str, exit_code: int) -> Outcome:
    """What a crapkit command answered, read from its arguments (the words after
    `crapkit`, flags spelled in full), its stdout and its exit code."""
    kind, document = _parsed(stdout)
    verdict = kind == "payload" and exit_code in _verdict_codes(argv)
    failed = kind == "error" or (exit_code != 0 and not verdict)
    error = document["error"] if kind == "error" else None
    return Outcome(kind=kind, failed=failed, exit_code=exit_code, payload=document, error=error)
