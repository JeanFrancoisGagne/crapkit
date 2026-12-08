"""`crapkit step-coverage`: the CLI edge of step_coverage. It places each FILE
argument the way every file argument is placed, prints the answer, and turns a
scope whose runner failed into exit 1, as `test-scoped` does."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ._shared import (_command_root, _load_repo_config, _print_json, _repo_relative,
                      _say_left_out_arguments, _stand)


def cmd_step_coverage(args: argparse.Namespace) -> int:
    from .. import step_coverage

    root = _command_root(args.repo)
    if args.last:
        return _last(root, args)
    cfg = _load_repo_config(root)
    answer = step_coverage.measure(root, cfg, _placed_files(args, root), deadline=args.deadline)
    _say_left_out_arguments(answer.left_out)
    if args.json:
        _print_json(answer.to_json())
    else:
        print(step_coverage.render(answer))
    if answer.delivery in ("dropped", "expired"):
        return 0
    return _failures(answer.scopes)


def _last(root: Path, args: argparse.Namespace) -> int:
    """Print the last recorded answer and its delivery state without running any test."""
    from .. import step_coverage

    delivery = step_coverage.last_answer(root)
    if args.json:
        _print_json(delivery.payload())
    else:
        print(step_coverage.render_delivery(delivery))
    return 0


def _placed_files(args: argparse.Namespace, root: Path) -> tuple[str, ...]:
    """Each FILE as git spells it under the root, placed the way every file
    argument is: read from the working directory when the root came from the
    walk."""
    cwd = _stand(args.repo)
    return tuple(_repo_relative(raw, root, cwd) for raw in args.files)


def _failures(scopes) -> int:
    """1 when a scope's runner exited nonzero: the runner's own code would
    collide with crapkit's 3 and 5."""
    failed = 0
    for run in scopes:
        if run.runner_exit != 0:
            _say_failed(run)
            failed = 1
    return failed


def _say_failed(run) -> None:
    """The runner's last lines, then the line naming the scope and its exit, as
    `test-scoped` words it."""
    said = f"crapkit: step coverage for scope {run.scope!r} failed (runner exit {run.runner_exit})"
    print("\n".join([*run.tail, said]), file=sys.stderr)
