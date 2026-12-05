"""Schema 2 register contract: every entry in agent_fields.CHANGED_IN_2 has a
matching row in docs/upgrading.md's 0.9.0 section, both inside the slot blocks
and after build-map-07 collapses them."""
from __future__ import annotations

import re
from pathlib import Path

from crapkit.agent_fields import CHANGED_IN_2, ERROR_OBJECT, PAYLOADS

ROOT = Path(__file__).resolve().parents[2]
UPGRADING = ROOT / "docs" / "upgrading.md"
_SLOT_COMMENT = re.compile(r"<!--\s*/?0\.9\.0:[^>]+-->\n?")


def _section_090(text: str) -> str:
    """The `## Upgrading to 0.9.0` section up to the next level-2 heading."""
    start = text.index("## Upgrading to 0.9.0\n")
    rest = text[start + len("## Upgrading to 0.9.0\n"):]
    end = re.search(r"^## ", rest, flags=re.MULTILINE)
    return rest[:end.start()] if end else rest


def _table_rows(section: str) -> list[str]:
    return [line for line in section.splitlines() if line.startswith("| ") and not line.startswith("|---")]


def _missing_keys(section: str) -> list[str]:
    rows = _table_rows(section)
    return [entry.key for entry in CHANGED_IN_2
            if not any(f"`{entry.key}`" in row for row in rows)]


def test_changed_in_2_names_valid_payloads_and_schema2_envelope_entries():
    assert CHANGED_IN_2
    for entry in CHANGED_IN_2:
        assert entry.payload == "*" or entry.payload in PAYLOADS, entry
        assert entry.key and entry.summary, entry
    keys = {(entry.payload, entry.key) for entry in CHANGED_IN_2}
    assert {("*", "schema"), ("*", "status"), ("*", "exit"), (ERROR_OBJECT, "error.exit")} <= keys


def test_every_changed_in_2_entry_has_an_upgrading_row_in_slot_blocks_and_after_collapse():
    text = UPGRADING.read_text(encoding="utf-8")
    section = _section_090(text)
    collapsed = _SLOT_COMMENT.sub("", section)

    assert _missing_keys(section) == []
    assert _missing_keys(collapsed) == []
