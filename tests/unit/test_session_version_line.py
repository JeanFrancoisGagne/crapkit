"""SessionStart version-skew notice (`doctor.session_version_line`).

When a session starts with the crapkit plugin at one plain release and the
`crapkit` binary on PATH at another, the notice carries one ASCII line naming
both versions, which side is behind, which CLI judges the edits, and the doctor
command that prints the upgrade steps. Equal, missing or non-plain versions
say nothing.
"""
from __future__ import annotations

import pytest

from crapkit.doctor import plugin_handshake, session_version_line

SKEW_PAIRS = [
    ("0.9.1", "0.9.0", "cli"),
    ("0.9.0", "0.9.1", "plugin"),
    ("0.10.0", "0.9.0", "cli"),
    ("0.9.0", "0.10.0", "plugin"),
    ("1.0.0", "0.9.9", "cli"),
    ("0.9.9", "1.0.0", "plugin"),
    ("0.4.4", "0.8.0", "plugin"),
    ("0.8.0", "0.4.4", "cli"),
    ("99.99.99", "99.99.98", "cli"),
    ("99.99.98", "99.99.99", "plugin"),
]


def _behind_side(line: str) -> str | None:
    if "The plugin is behind" in line:
        return "plugin"
    if "The CLI is behind" in line:
        return "cli"
    return None


def test_plugin_ahead_of_cli_names_both_versions_judge_and_doctor():
    line = session_version_line("0.9.1", "0.9.0")

    assert line == (
        "crapkit: the plugin is 0.9.1 and the crapkit on PATH is 0.9.0; "
        "0.9.0 judges these edits. The CLI is behind; "
        "run `crapkit doctor --plugin-root` for the upgrade command."
    )
    assert "\n" not in line


def test_plugin_behind_cli_has_the_same_shape():
    line = session_version_line("0.9.0", "0.9.1")

    assert line == (
        "crapkit: the plugin is 0.9.0 and the crapkit on PATH is 0.9.1; "
        "0.9.1 judges these edits. The plugin is behind; "
        "run `crapkit doctor --plugin-root` for the upgrade command."
    )
    assert "\n" not in line


@pytest.mark.parametrize(
    ("plugin_version", "cli_version"),
    [
        ("0.9.0", "0.9.0"),
        (None, "0.9.0"),
        ("", "0.9.0"),
        ("0.9.0rc1", "0.9.0"),
        ("0.9.0", "0.9.0rc1"),
        ("local", "0.9.0"),
        ("0.9.0", "local"),
        ("0.9.0", ""),
    ],
    ids=[
        "equal",
        "missing-plugin",
        "empty-plugin",
        "prerelease-plugin",
        "prerelease-cli",
        "local-plugin",
        "local-cli",
        "empty-cli",
    ],
)
def test_equal_missing_or_non_plain_versions_return_none(plugin_version, cli_version):
    assert session_version_line(plugin_version, cli_version) is None


@pytest.mark.parametrize(("plugin_version", "cli_version", "expected"), SKEW_PAIRS)
def test_behind_side_agrees_with_plugin_handshake(plugin_version, cli_version, expected):
    line = session_version_line(plugin_version, cli_version)
    (doctor_line,) = plugin_handshake(
        where="/plugins/crapkit",
        version=plugin_version,
        cli_version=cli_version,
        cli_where="/usr/local/bin/crapkit",
        protocols=("2",),
        supported=("1", "2"),
    )

    assert line is not None
    assert _behind_side(line) == expected
    assert _behind_side(line) == _behind_side(doctor_line)


@pytest.mark.parametrize(("plugin_version", "cli_version", "_expected"), SKEW_PAIRS)
def test_line_is_single_ascii_line_under_200_bytes(plugin_version, cli_version, _expected):
    line = session_version_line(plugin_version, cli_version)

    assert line is not None
    assert "\n" not in line
    assert line.isascii()
    assert len(line.encode("ascii")) < 200
