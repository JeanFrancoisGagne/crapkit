"""`plugin/README.md` documents the plugin and keeps its events table pinned to hooks.json."""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PLUGIN = ROOT / "plugin"
README = PLUGIN / "README.md"
HOOKS = PLUGIN / "hooks" / "hooks.json"
CODEX_MANIFEST = PLUGIN / ".codex-plugin" / "plugin.json"


def _text() -> str:
    assert README.is_file(), "plugin/README.md does not exist"
    return README.read_text(encoding="utf-8")


def _rows_from_hooks_doc(data: dict) -> list[tuple[str, str, str, int, bool]]:
    rows = []
    for event, groups in data.get("hooks", {}).items():
        for group in groups:
            matcher = group.get("matcher", "")
            for handler in group.get("hooks", []):
                rows.append((
                    event,
                    matcher,
                    handler["command"],
                    handler["timeout"],
                    bool(handler.get("async", False)),
                ))
    return rows


def _hooks_rows() -> list[tuple[str, str, str, int, bool]]:
    """(event, matcher, command, timeout, async) for every handler in hooks.json and the Codex manifest."""
    claude = _rows_from_hooks_doc(json.loads(HOOKS.read_text(encoding="utf-8")))
    codex = _rows_from_hooks_doc(json.loads(CODEX_MANIFEST.read_text(encoding="utf-8")).get("hooks", {}))
    return claude + codex


def _table_rows(text: str) -> list[tuple[str, str, str, int, bool]]:
    """Every data row in the Events table of plugin/README.md."""
    section = text.split("## Hooks", 1)[1].split("\n## ", 1)[0]
    found = []
    for line in section.splitlines():
        if not line.startswith("|") or line.startswith("| Event ") or line.startswith("|---"):
            continue
        cells = [cell.strip().strip("`").replace("\\|", "|")
                 for cell in re.split(r"(?<!\\)\|", line.strip("|"))]
        if len(cells) >= 5:
            event, matcher, command, timeout_s, mode = cells[:5]
            timeout = int(re.search(r"\d+", timeout_s).group(0))
            found.append((event, matcher, command, timeout, "async" in mode.lower()))
    return found


def test_plugin_readme_exists_and_documents_install_and_doctor():
    text = _text()

    assert "claude plugin marketplace add JeanFrancoisGagne/crapkit --sparse .claude-plugin plugin" in text
    assert "claude plugin install crapkit@crapkit" in text
    assert "crapkit doctor --plugin-root" in text
    assert "timeout" in text.lower() and "20" in text
    assert "async" in text.lower()


def test_plugin_readme_events_table_matches_hooks_json_row_for_row():
    """Every hook handler in plugin/hooks/hooks.json has a matching row in
    plugin/README.md's Hooks table, so adding a hook block without a row fails."""
    assert _table_rows(_text()) == _hooks_rows()
