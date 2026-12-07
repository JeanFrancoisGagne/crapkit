"""Codex PostToolUse host adapter: translate one Codex hook payload into a
`StepEvent`, call `step.run`, and print the bounded step packet as Codex
`hookSpecificOutput.additionalContext` JSON on exit 0.

Module scope stays stdlib-only so unmeasured edits and ignored tools pay
nothing until a path reaches judging, and the catch-all turns any failure into
exit 0 and silence.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def cmd_codex_hook(args) -> int:
    """Entry point for `crapkit codex-hook`, wrapped in a silent exit-0 catch-all."""
    try:
        return _advise(sys.stdin)
    except Exception:  # noqa: BLE001 - the catch-all IS the contract
        return 0


def _advise(stream) -> int:
    """Read one Codex PostToolUse payload from `stream`, judge, and deliver."""
    payload = _payload(stream)
    return _deliver_context(_step_packet(payload))


def _payload(stream) -> dict:
    """Decode stdin as one JSON object; anything else reads as no event."""
    event = json.loads(stream.read())
    return event if isinstance(event, dict) else {}


def _apply_patch_files(payload: dict) -> list[str]:
    """Files written by a Codex `apply_patch` PostToolUse event, using claude_hook's reader."""
    if payload.get("hook_event_name") != "PostToolUse" or payload.get("tool_name") != "apply_patch":
        return []
    tool_input = payload.get("tool_input")
    patch = tool_input.get("command") if isinstance(tool_input, dict) else None
    if not isinstance(patch, str):
        return []
    from .claude_hook import _PATCHED

    return list(dict.fromkeys(_PATCHED.findall(patch)))


def _shell_event(payload: dict) -> bool:
    """Whether this is a Codex `PostToolUse` event for a `Bash` shell call."""
    if payload.get("hook_event_name") != "PostToolUse" or payload.get("tool_name") != "Bash":
        return False
    tool_input = payload.get("tool_input")
    return isinstance(tool_input, dict) and isinstance(tool_input.get("command"), str)


def _native_path(raw: str | None, stand: str | None = None) -> Path:
    """Resolve a payload path through repopath's typed entry on demand."""
    from ..repopath import typed_path

    return typed_path(raw or ".", stand or "")


def _event_cwd(payload: dict) -> Path:
    """The payload's `cwd` as a native path when given as a string, else the process cwd."""
    raw = payload.get("cwd")
    return _native_path(raw) if isinstance(raw, str) and raw else Path.cwd()


def _suffixes() -> frozenset[str]:
    """Lowercase file extensions crapkit measures."""
    from ..languages import LANGUAGE_EXTENSIONS

    return frozenset(ext.lower() for exts in LANGUAGE_EXTENSIONS.values() for ext in exts)


def _measured(payload: dict, edited: list[str]) -> list[Path]:
    """Edited paths that exist on disk and carry a suffix crapkit measures."""
    suffixes = _suffixes()
    cwd = payload.get("cwd")
    paths = dict.fromkeys(_native_path(p, cwd) for p in edited)
    return [path for path in paths if path.suffix.lower() in suffixes and path.exists()]


def _run_step(payload: dict):
    """Translate a Codex `apply_patch` or `Bash` event into a `StepEvent` and call `step.run`."""
    edited = _apply_patch_files(payload)
    if edited:
        paths = _measured(payload, edited)
        if not paths:
            return None
        from .. import step

        return step.run(step.StepEvent(
            kind="end",
            cwd=_event_cwd(payload),
            session=step.valid_session(payload.get("session_id")),
            paths=tuple(os.path.abspath(path) for path in paths),
        ))
    if not _shell_event(payload):
        return None
    from .. import step

    return step.run(step.StepEvent(
        kind="end",
        cwd=_event_cwd(payload),
        session=step.valid_session(payload.get("session_id")),
        paths=(),
        shell=True,
    ))


def _step_packet(payload: dict) -> str:
    """Rendered step packet text for this Codex event, or empty string when silent."""
    result = _run_step(payload)
    if result is None:
        return ""
    from .. import step

    return step.render_text(result)


def _deliver_context(text: str) -> int:
    """Print `text` in Codex's strict `PostToolUseCommandOutputWire` JSON on exit 0."""
    if not text:
        return 0
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": text}}))
    return 0
