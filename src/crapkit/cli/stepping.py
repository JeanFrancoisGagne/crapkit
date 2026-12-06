"""`crapkit step`: neutral CLI adapter over `crapkit.step` for any host's hook."""
from __future__ import annotations

import argparse
import os
from pathlib import Path

from ..errors import ConfigError


def cmd_step(args: argparse.Namespace) -> int:
    """Run one agent step and print the result as text or JSON."""
    from .. import step

    paths = tuple(args.path or ())
    if args.event == "end" and not paths:
        raise ConfigError("step requires --path for an end event; pass --path P for each edited file")
    event = step.StepEvent(kind=args.event, cwd=_step_cwd(args.repo),
                           session=args.session, paths=paths)
    result = step.run(event)
    _emit_step(result, args.json)
    return 0


def _step_cwd(repo: str | None) -> Path:
    """Working directory for placing relative `--path` arguments."""
    from ..repopath import on_a_share, typed_path

    raw = os.getcwd() if repo is None else os.path.expanduser(repo)
    path = typed_path(raw)
    if on_a_share(path):
        return Path(os.path.abspath(path))
    resolved = path.resolve()
    return Path(os.path.abspath(path)) if on_a_share(resolved) else resolved


def _emit_step(result, as_json: bool) -> None:
    """Queue schema 2 JSON under `--json`, or print plain text (nothing when silent)."""
    if as_json:
        from ._shared import _print_json

        _print_json(result.to_dict())
        return
    text = _format_text(result)
    if text:
        print(text)


def _format_text(result) -> str:
    """Plain text view of one `StepResult`; empty when `outcome` is silent."""
    if result.outcome == "silent":
        return ""
    lines = [line for root in result.roots for line in _root_lines(root)]
    return "\n".join(lines)


def _root_lines(root) -> list[str]:
    """Text lines for one config root: function findings, then unjudged files."""
    ceilings = {item.path: item.ceiling for item in root.files}
    lines: list[str] = []
    lines.extend(_over_lines(root.functions, ceilings))
    lines.extend(_marked_lines(root.functions, "marked_rise",
                               "rose past their ratchet mark", _plain_ccn))
    lines.extend(_marked_lines(root.functions, "unproven_rise",
                               "rose in ccn and may pass their ratchet mark", _rise_ccn))
    lines.extend(_back_under_lines(root.functions))
    lines.extend(_unjudged_lines(root.files))
    return lines


def _by_path(functions, finding: str) -> list[tuple[str, list]]:
    """Group printable functions of one finding kind by path, omitting `same` rows."""
    grouped: dict[str, list] = {}
    for fn in functions:
        if fn.finding == finding and fn.history.status != "same":
            grouped.setdefault(fn.path, []).append(fn)
    return list(grouped.items())


def _history_tag(fn) -> str:
    """Short history marker for one row: `new`, `was N at step K`, or `back under`."""
    status, was = fn.history.status, fn.history.was
    if was is None:
        return "  new" if status == "new" else ""
    if status == "back_under":
        return f"  back under (was {was.ccn} at step {was.step})"
    return f"  was {was.ccn} at step {was.step}"


def _over_lines(functions, ceilings: dict[str, int | None]) -> list[str]:
    from ..step import head_line

    lines: list[str] = []
    for path, items in _by_path(functions, "over_ceiling"):
        ceiling = ceilings.get(path) or 0
        lines.append(f"{head_line(len(items), ceiling)} in {path}")
        for fn in items:
            lines.append(f"  ccn {fn.ccn}  {fn.path}:{fn.line}  {fn.handle}{_history_tag(fn)}")
            if fn.mark_ambiguity is not None:
                lines.append(f"    {fn.mark_ambiguity}")
    return lines


def _marked_lines(functions, finding: str, phrase: str, ccn_of) -> list[str]:
    lines: list[str] = []
    for path, items in _by_path(functions, finding):
        lines.append(f"crapkit advisory: {len(items)} marked function(s) {phrase} in {path}")
        for fn in items:
            carried = "" if fn.carried_from is None else f" (carried from {fn.carried_from})"
            lines.append(f"  ccn {ccn_of(fn)}  {fn.path}:{fn.line}  {fn.handle}  "
                         f"mark {fn.mark:.4f}{carried}{_history_tag(fn)}")
    return lines


def _back_under_lines(functions) -> list[str]:
    lines: list[str] = []
    for path, items in _by_path(functions, "back_under"):
        lines.append(f"crapkit advisory: {len(items)} function(s) back under ceiling in {path}")
        for fn in items:
            lines.append(f"  ccn {fn.ccn}  {fn.path}:{fn.line}  {fn.handle}{_history_tag(fn)}")
    return lines


def _plain_ccn(fn) -> str:
    return str(fn.ccn)


def _rise_ccn(fn) -> str:
    before = "new" if fn.base_ccn is None else fn.base_ccn
    return f"{before} -> {fn.ccn}"


def _unjudged_lines(files) -> list[str]:
    return [f"crapkit advisory: {item.path} could not be judged: {item.reason}"
            for item in files if item.state in ("unread", "unreadable_name")]
