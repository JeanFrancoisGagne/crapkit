"""`crapkit help` answers for the top-level CLI and every registered subcommand.

Subcommand names are read directly from `build_parser()`'s subparser choices,
independent of `help`'s own topic lookup, so a newly added or unwired
subcommand collects its own case and fails if `crapkit help <sub>` stops
answering for it.
"""
from __future__ import annotations

import argparse
from pathlib import Path

import pytest

from conftest import cli_runner
from crapkit.cli.parser import build_parser

run_cli = cli_runner(encoding="utf-8", errors="replace")


def _registered_subcommands() -> list[str]:
    """Every subcommand name `build_parser()` registers, sorted for stable IDs."""
    (group,) = [
        action for action in build_parser()._actions
        if isinstance(action, argparse._SubParsersAction)
    ]
    return sorted(group.choices)


def test_bare_help_prints_top_level_usage(tmp_path: Path):
    res = run_cli(tmp_path, "help")

    assert res.returncode == 0, res.stderr
    assert res.stderr == "", res.stderr
    first_line = res.stdout.partition("\n")[0]
    assert first_line.startswith("usage: crapkit [-h]"), res.stdout


@pytest.mark.parametrize("subcommand", _registered_subcommands())
def test_help_answers_for_every_registered_subcommand(tmp_path: Path, subcommand: str):
    res = run_cli(tmp_path, "help", subcommand)

    assert res.returncode == 0, res.stderr
    assert res.stderr == "", res.stderr
    first_line = res.stdout.partition("\n")[0]
    assert first_line.startswith(f"usage: crapkit {subcommand} "), res.stdout
