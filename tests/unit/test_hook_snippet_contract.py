"""Hook matcher snippets in the docs agree with `plugin/hooks/hooks.json`.

The shipped plugin registers one handler on `Edit|Write|Bash`, so README.md and
the crapkit-onboard skill no longer carry a hand-registered Bash snippet.
`docs/agent-json.md` shows the shipped `Edit|Write|Bash` entry, and
`CHANGELOG.md`'s 0.4.7 section preserves the historical Bash-only snippet at
protocol 1 for upgraders.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PAGES = ("docs/agent-json.md", "CHANGELOG.md")
NO_SNIPPET_PAGES = ("README.md", "plugin/skills/crapkit-onboard/SKILL.md")
MANIFEST = "plugin/hooks/hooks.json"
# CHANGELOG.md's 0.4.7 upgrade note is historical shipped release text; 0.4.7
# shipped with protocol 1 and a separate Bash snippet before 0.9.0 widened the
# plugin's own handler to Edit|Write|Bash at protocol 2.
HISTORICAL_COMMANDS = {"CHANGELOG.md": "crapkit claude-hook --protocol 1"}
HISTORICAL_MATCHERS = {"CHANGELOG.md": "Bash"}

# The changelog's copy sits inside a list item, so the fence is indented and the
# closing fence carries the same indent. JSON ignores that whitespace.
_FENCE = re.compile(r"^(?P<indent>[ \t]*)```json[ \t]*\n(?P<body>.*?)\n(?P=indent)```",
                    re.MULTILINE | re.DOTALL)


def _read(name: str) -> str:
    page = ROOT / name
    assert page.is_file(), f"{name} does not exist"
    return page.read_text(encoding="utf-8")


def matcher_snippets(page: str) -> list[str]:
    """Every fenced json block on one page that registers a matcher."""
    blocks = (found.group("body") for found in _FENCE.finditer(_read(page)))
    return [block for block in blocks if '"matcher"' in block]


SNIPPETS = [(page, number, block)
            for page in PAGES
            for number, block in enumerate(matcher_snippets(page), start=1)]
IDS = [f"{page}#{number}" for page, number, _ in SNIPPETS]


def _only(items: list, what: str):
    assert len(items) == 1, f"expected one {what}, got {len(items)}"
    return items[0]


def shipped_hook() -> tuple[str, int]:
    """The command line and timeout every entry in the shipped manifest runs."""
    manifest = json.loads(_read(MANIFEST))
    entries = manifest["hooks"]["PostToolUse"]
    hooks = [hook for entry in entries for hook in entry["hooks"]]
    commands = {" ".join([hook["command"], *hook.get("args", ())]) for hook in hooks}
    timeouts = {hook["timeout"] for hook in hooks}
    return _only(sorted(commands), "command"), _only(sorted(timeouts), "timeout")


def test_every_page_that_documents_the_hook_snippet_carries_one_and_readme_dropped_bash():
    """An extraction that quietly matches nothing would pass every case below;
    README and crapkit-onboard carry no hand-registered Bash snippet."""
    assert [page for page, _, _ in SNIPPETS] == list(PAGES)
    for page in NO_SNIPPET_PAGES:
        assert '"matcher": "Bash"' not in _read(page), page


@pytest.mark.parametrize(("page", "number", "block"), SNIPPETS, ids=IDS)
def test_the_snippet_registers_one_posttooluse_entry(page, number, block):
    settings = json.loads(block)

    assert list(settings) == ["hooks"]
    assert list(settings["hooks"]) == ["PostToolUse"]
    entry = _only(settings["hooks"]["PostToolUse"], "PostToolUse entry")
    assert entry["matcher"] == HISTORICAL_MATCHERS.get(page, "Edit|Write|Bash")
    assert sorted(entry) == ["hooks", "matcher"]


@pytest.mark.parametrize(("page", "number", "block"), SNIPPETS, ids=IDS)
def test_the_snippet_runs_what_the_shipped_manifest_runs(page, number, block):
    command, timeout = shipped_hook()
    entry = _only(json.loads(block)["hooks"]["PostToolUse"], "PostToolUse entry")

    hook = _only(entry["hooks"], "hook")
    assert hook["type"] == "command"
    assert hook["command"] == HISTORICAL_COMMANDS.get(page, command)
    assert hook["timeout"] == timeout


def test_the_shipped_manifest_registers_edit_write_and_bash():
    """The shipped plugin registers Edit|Write|Bash in one handler."""
    manifest = json.loads(_read(MANIFEST))
    matchers = {entry["matcher"] for entry in manifest["hooks"]["PostToolUse"]}

    assert matchers == {"Edit|Write|Bash"}
