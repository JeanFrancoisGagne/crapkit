"""docs/agent-json.md matches the declaration in crapkit.agent_fields.

Every declared key appears in its payload's section of docs/agent-json.md, and
every key a field table there lists is declared. This replaces the old
ADDED-only check (`test_the_agent_page_names_every_added_field`), covering
every declared field and catching drift in either direction.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import NamedTuple

from crapkit.agent_fields import ADDED, ERROR_OBJECT, FIELDS, PAYLOADS

ROOT = Path(__file__).resolve().parents[2]
DOC_PATH = ROOT / "docs" / "agent-json.md"
_FENCE = re.compile(r"^\s*(```|~~~)")
_SEP = re.compile(r"^\|\s*-+")


class _Table(NamedTuple):
    h2: str
    h3: str
    header: tuple[str, ...]
    rows: tuple[tuple[str, ...], ...]


def _read_page() -> str:
    return DOC_PATH.read_text(encoding="utf-8")


def _split_headings(text: str, prefix: str) -> dict[str, str]:
    """Split markdown into {heading: body} on lines starting with PREFIX outside code fences."""
    out: dict[str, str] = {}
    current = "" if prefix == "### " else None
    buf: list[str] = []
    fenced = False
    for line in text.splitlines():
        if _FENCE.match(line):
            fenced = not fenced
        if not fenced and line.startswith(prefix):
            if current is not None:
                out[current] = "\n".join(buf)
            current = line[len(prefix):].strip()
            buf = []
        elif current is not None:
            buf.append(line)
    if current is not None:
        out[current] = "\n".join(buf)
    return out


def _parse_tables(text: str) -> list[_Table]:
    """Every markdown table outside code fences with its enclosing H2 and H3 titles."""
    lines = text.splitlines()
    tables: list[_Table] = []
    h2 = h3 = ""
    fenced = False
    i = 0
    while i < len(lines):
        line = lines[i]
        if _FENCE.match(line):
            fenced = not fenced
            i += 1
            continue
        if not fenced and line.startswith("## "):
            h2, h3 = line[3:].strip(), ""
        elif not fenced and line.startswith("### "):
            h3 = line[4:].strip()
        elif not fenced and line.startswith("|") and i + 1 < len(lines) and _SEP.match(lines[i + 1]):
            header = tuple(c.strip() for c in line.strip().strip("|").split("|"))
            rows, i = _read_table_rows(lines, i + 2)
            tables.append(_Table(h2, h3, header, tuple(rows)))
            continue
        i += 1
    return tables


def _read_table_rows(lines: list[str], start: int) -> tuple[list[tuple[str, ...]], int]:
    rows: list[tuple[str, ...]] = []
    i = start
    while i < len(lines) and lines[i].startswith("|"):
        rows.append(tuple(c.strip() for c in lines[i].strip().strip("|").split("|")))
        i += 1
    return rows, i


def _other_payload_rows(h2_map: dict[str, str]) -> dict[str, str]:
    rows: dict[str, str] = {}
    for line in h2_map.get("Other payloads", "").splitlines():
        if line.startswith("| `"):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            rows[cells[0].strip("`")] = cells[1]
    return rows


def _inventory_paragraph(coverage_body: str) -> str:
    for paragraph in coverage_body.split("\n\n"):
        if "`inventory --json`" in paragraph:
            return paragraph
    return ""


def _irregular_sections(h2_map: dict[str, str], other_rows: dict[str, str]) -> dict[str, str]:
    """Sections whose heading or split does not follow the plain command-name convention."""
    doctor_h3 = _split_headings(h2_map["`doctor --json`"], "### ")
    return {
        ERROR_OBJECT: h2_map["Errors"],
        "brief --json": h2_map["`brief`"].split("\n### `--batch N`")[0],
        "brief --batch": h2_map["`brief`"],
        "worklist --json": h2_map["`worklist`"].split("\n### `--batches N`")[0],
        "worklist --batches --json": h2_map["`worklist`"],
        "inventory --json": _inventory_paragraph(h2_map["`coverage`"]),
        "claims release --json": h2_map["`claims`"],
        "doctor --json": doctor_h3[""],
        "clean --json": doctor_h3["`clean --json`"],
        "rescore --json": other_rows["rescore --json"].split("With `--gate`")[0],
        "rescore --gate --json": other_rows["rescore --json"],
        "explain --json": other_rows["explain"],
        "step --json": h2_map["Step result"],
    }


def _section_for(payload: str, h2_map: dict[str, str], other_rows: dict[str, str],
                 irregular: dict[str, str]) -> str | None:
    if payload in irregular:
        return irregular[payload]
    base = payload.removesuffix(" --json")
    for title in (f"`{payload}`", f"`{base}`"):
        if title in h2_map:
            return h2_map[title]
    for body in h2_map.values():
        h3_map = _split_headings(body, "### ")
        for title in (f"`{payload}`", f"`{base}`"):
            if title in h3_map:
                return h3_map[title]
    for key in (payload, base):
        if key in other_rows:
            return other_rows[key]
    return None


def _key_named_in(name: str, text: str) -> bool:
    """Whether NAME appears as a code-formatted key or JSON key in TEXT."""
    if f'"{name}"' in text:
        return True
    prose = re.sub(r"```[\s\S]*?```|~~~[\s\S]*?~~~", "", text)
    word = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])")
    return any(word.search(span) for span in re.findall(r"`([^`]+)`", prose))


def _envelope_keys(h2_map: dict[str, str]) -> set[str]:
    """Top-level keys present on every declared payload and documented in `The schema field`."""
    common = set.intersection(*(set(props) for props in PAYLOADS.values()))
    schema_sec = h2_map.get("The `schema` field", "")
    return {key for key in common if _key_named_in(key, schema_sec)}


def _declared_keys(payload: str, prefix: str = "") -> set[str]:
    out: set[str] = set()
    for field in FIELDS:
        if field.payload != payload or field.key.endswith(("[]", "*")):
            continue
        if not prefix:
            if "." not in field.key:
                out.add(field.key)
        elif field.key.startswith(prefix) and "." not in field.key[len(prefix):]:
            out.add(field.key[len(prefix):])
    return out


def _missing_section_keys(page: str) -> list[str]:
    h2_map = _split_headings(page, "## ")
    other_rows = _other_payload_rows(h2_map)
    irregular = _irregular_sections(h2_map, other_rows)
    envelope = _envelope_keys(h2_map)
    missing: list[str] = []
    for payload in PAYLOADS:
        section = _section_for(payload, h2_map, other_rows, irregular)
        if not section:
            missing.append(f"{payload}: no section in docs/agent-json.md")
            continue
        for field in FIELDS:
            if field.payload != payload or field.key.endswith(("[]", "*")):
                continue
            leaf = field.key.rsplit(".", 1)[-1].removesuffix("[]")
            if field.key in envelope:
                continue
            if not _key_named_in(leaf, section):
                missing.append(f"{payload} {field.key}")
    return sorted(missing)


def _cell_keys(cell: str) -> list[str]:
    return re.findall(r"`([A-Za-z0-9_]+)`", cell)


def _table_allowed_keys(table: _Table) -> set[str] | None:
    """The declared keys allowed in column 1 of TABLE, or None if not a field table."""
    if not table.header or table.header[0] not in ("Key", "Field"):
        return None
    specific = _specific_table_keys(table)
    if specific is not None:
        return specific
    base = table.h2.strip("`")
    for candidate in (base, f"{base} --json"):
        if candidate in PAYLOADS:
            return {f.key.rsplit(".", 1)[-1].removesuffix("[]")
                    for f in FIELDS if f.payload == candidate and not f.key.endswith(("[]", "*"))}
    return None


def _specific_table_keys(table: _Table) -> set[str] | None:
    key = (table.h2, table.h3, table.header[0])
    mapping = {
        ("`next-item`", "Envelope", "Key"): _declared_keys("next-item"),
        ("`next-item`", "`item` fields", "Field"): _declared_keys("next-item", "item."),
        ("`next-item`", "`reasons`, and the stop condition", "Key"): _declared_keys("next-item", "reasons."),
        ("`brief`", "What the session reads", "Key"): _declared_keys("brief --json"),
        ("`brief`", "`gate_rule`: what the edit is judged by", "Key"): _declared_keys("brief --json", "gate_rule."),
        ("`brief`", "`commands`: steps 3 to 5, already written", "Key"): _declared_keys("brief --json", "commands."),
        ("`brief`", "`regrowth`: did this get fixed before?", "Key"): _declared_keys("brief --json", "regrowth."),
        ("`brief`", "`coupling[]` and `duplication_twins[]`", "Key"): (
            _declared_keys("brief --json", "coupling[].")
            | _declared_keys("brief --json", "duplication_twins[].")),
        ("`brief`", "`--batch N`", "Key"): _declared_keys("brief --batch"),
        ("`worklist`", "", "Key"): _declared_keys("worklist --batches --json"),
        ("`verify`", "Verdict", "Key"): _declared_keys("verify --json"),
        ("`verify`", "Other verdict keys", "Key"): _declared_keys("verify --json"),
        ("`verify`", "Dirty attribution", "Key"): _declared_keys("verify --json") | {"dirty"},
        ("`verify`", "Receipt", "Key"): _declared_keys("verify --json"),
        ("`coverage`", "", "Key"): _declared_keys("coverage --json"),
        ("`coverage`", "A lane's line verdict", "Key"): _declared_keys("coverage --json", "lanes.*."),
        ("`doctor --json`", "", "Key"): _declared_keys("doctor --json"),
        ("`doctor --json`", "", "Field"): _declared_keys("doctor --json", "resources."),
        ("`doctor --json`", "`clean --json`", "Field"): _declared_keys("clean --json"),
        ("`ratchet report --json`", "", "Key"): _declared_keys("ratchet report --json"),
        ("Step result", "", "Key"): _declared_keys("step --json"),
        ("Step result", "`roots[]`", "Key"): _declared_keys("step --json", "roots[]."),
        ("Step result", "`files[]`", "Key"): _declared_keys("step --json", "roots[].files[]."),
        ("Step result", "`functions[]`", "Key"): _declared_keys("step --json", "roots[].functions[]."),
    }
    if key in mapping:
        return mapping[key]
    if key == ("`verify`", "The findings list", "Key"):
        return (_declared_keys("verify --json", "counts.") if len(table.rows) == 2
                else _declared_keys("verify --json", "findings[]."))
    return None


def _undeclared_table_keys(page: str) -> list[str]:
    extra: list[str] = []
    for table in _parse_tables(page):
        allowed = _table_allowed_keys(table)
        if allowed is None:
            continue
        for row in table.rows:
            for name in _cell_keys(row[0]):
                if name not in allowed:
                    extra.append(f"{table.h2} > {table.h3}: `{name}`")
    return sorted(extra)


def _complete_table_gaps(page: str) -> list[str]:
    """Check every complete field table lists every declared key of its object."""
    h2_map = _split_headings(page, "## ")
    envelope = _envelope_keys(h2_map)
    tables = _parse_tables(page)
    specs = (
        ("next-item envelope", [("`next-item`", "Envelope", "Key", None)],
         _declared_keys("next-item") - envelope),
        ("next-item item", [("`next-item`", "`item` fields", "Field", None)],
         _declared_keys("next-item", "item.")),
        ("next-item reasons", [("`next-item`", "`reasons`, and the stop condition", "Key", None)],
         _declared_keys("next-item", "reasons.")),
        ("brief top", [("`brief`", "What the session reads", "Key", None)],
         _declared_keys("brief --json") - envelope),
        ("brief gate_rule", [("`brief`", "`gate_rule`: what the edit is judged by", "Key", None)],
         _declared_keys("brief --json", "gate_rule.")),
        ("brief commands", [("`brief`", "`commands`: steps 3 to 5, already written", "Key", None)],
         _declared_keys("brief --json", "commands.")),
        ("brief regrowth", [("`brief`", "`regrowth`: did this get fixed before?", "Key", None)],
         _declared_keys("brief --json", "regrowth.")),
        ("brief --batch top", [("`brief`", "`--batch N`", "Key", None)],
         _declared_keys("brief --batch") - envelope),
        ("worklist top", [("`worklist`", "", "Key", None)],
         _declared_keys("worklist --batches --json") - envelope),
        ("verify top", [
            ("`verify`", "Verdict", "Key", None),
            ("`verify`", "Other verdict keys", "Key", None),
            ("`verify`", "Dirty attribution", "Key", None),
            ("`verify`", "Receipt", "Key", None)],
         _declared_keys("verify --json") - envelope - {"findings", "counts"}),
        ("verify counts", [("`verify`", "The findings list", "Key", 2)],
         _declared_keys("verify --json", "counts.")),
        ("coverage top", [("`coverage`", "", "Key", None)],
         _declared_keys("coverage --json") - envelope),
        ("lane line verdict", [("`coverage`", "A lane's line verdict", "Key", None)],
         {"fresh", "changed", "git_error", "state"}),
        ("doctor top", [("`doctor --json`", "", "Key", None)],
         _declared_keys("doctor --json") - envelope),
        ("ratchet report top", [("`ratchet report --json`", "", "Key", None)],
         _declared_keys("ratchet report --json") - envelope),
        ("step top", [("Step result", "", "Key", None)],
         _declared_keys("step --json") - envelope),
        ("step roots", [("Step result", "`roots[]`", "Key", None)],
         _declared_keys("step --json", "roots[].")),
        ("step files", [("Step result", "`files[]`", "Key", None)],
         _declared_keys("step --json", "roots[].files[].")),
        ("step functions", [("Step result", "`functions[]`", "Key", None)],
         _declared_keys("step --json", "roots[].functions[].")),
    )
    gaps: list[str] = []
    for label, refs, expected in specs:
        found = _collect_table_keys(tables, refs)
        for missing in sorted(expected - found):
            gaps.append(f"{label}: missing `{missing}`")
    return gaps


def _collect_table_keys(tables: list[_Table], refs: list[tuple]) -> set[str]:
    found: set[str] = set()
    for h2, h3, hdr, row_count in refs:
        matched = [t for t in tables if (t.h2, t.h3) == (h2, h3) and t.header[0] == hdr
                   and (row_count is None or len(t.rows) == row_count)]
        assert len(matched) == 1, f"expected 1 table for {(h2, h3, hdr, row_count)}, got {len(matched)}"
        for row in matched[0].rows:
            found.update(_cell_keys(row[0]))
    return found


def _verify_findings_table_drift(page: str) -> tuple[list[str], list[str]]:
    """Every declared `findings[].*` key appears in The findings list tables and vice versa."""
    tables = [t for t in _parse_tables(page) if (t.h2, t.h3) == ("`verify`", "The findings list")]
    common = {k for row in tables[0].rows for k in _cell_keys(row[0])}
    kinds = {row[0].strip("`") for row in tables[1].rows}
    own = {k for row in tables[1].rows for k in _cell_keys(row[1]) if k not in kinds}
    declared = _declared_keys("verify --json", "findings[].")
    return sorted(declared - (common | own)), sorted((common | own) - declared)


def test_every_declared_payload_has_a_section_in_agent_json_md():
    page = _read_page()
    h2_map = _split_headings(page, "## ")
    other_rows = _other_payload_rows(h2_map)
    irregular = _irregular_sections(h2_map, other_rows)

    missing = [p for p in PAYLOADS if not _section_for(p, h2_map, other_rows, irregular)]

    assert missing == []


def test_every_declared_key_appears_in_its_payloads_section():
    assert _missing_section_keys(_read_page()) == []


def test_every_field_table_lists_only_declared_keys():
    assert _undeclared_table_keys(_read_page()) == []


def test_every_complete_field_table_lists_every_declared_key():
    assert _complete_table_gaps(_read_page()) == []


def test_verify_findings_tables_match_declared_findings_keys():
    missing, extra = _verify_findings_table_drift(_read_page())

    assert (missing, extra) == ([], [])


def test_every_added_field_appears_in_its_payloads_section():
    """Subsumes the retired `test_the_agent_page_names_every_added_field` check."""
    page = _read_page()
    h2_map = _split_headings(page, "## ")
    other_rows = _other_payload_rows(h2_map)
    irregular = _irregular_sections(h2_map, other_rows)
    missing = [f"{f.payload} {f.key}" for f in ADDED
               if not _key_named_in(f.key.rsplit(".", 1)[-1].removesuffix("[]"),
                                    _section_for(f.payload, h2_map, other_rows, irregular) or "")]

    assert missing == []


def test_a_removed_table_row_fails_the_table_check():
    page = _read_page()
    planted = page.replace("| `skipped_no_lane` |", "| `removed_placeholder` |", 1)
    assert planted != page

    assert "next-item envelope: missing `skipped_no_lane`" in _complete_table_gaps(planted)
    assert "`next-item` > Envelope: `removed_placeholder`" in _undeclared_table_keys(planted)


def test_a_missing_section_key_fails_the_section_check():
    page = _read_page()
    planted = page.replace("`anchor_ts`", "`removed_anchor`")
    planted = planted.replace('"anchor_ts"', '"removed_anchor"')
    assert planted != page

    assert "ratchet report --json anchor_ts" in _missing_section_keys(planted)
