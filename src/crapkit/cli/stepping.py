"""`crapkit step`: neutral CLI adapter over `crapkit.step` for any host's hook."""
from __future__ import annotations

import argparse
import os
from pathlib import Path

from ..errors import ConfigError


def cmd_step(args: argparse.Namespace) -> int:
    """Run one agent step and print the result as a step packet or JSON."""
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
    """Queue schema 2 JSON under `--json`, or print the step packet (nothing when silent)."""
    if as_json:
        from ._shared import _print_json

        _print_json(result.to_dict())
        return
    from .. import step

    text = step.render_text(result.to_dict())
    if text:
        print(text)
