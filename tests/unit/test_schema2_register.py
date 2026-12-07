"""Schema 2 register, scan and skill contracts.

1. `agent_fields.CHANGED_IN_2` holds the full list of schema 2 changes of
   meaning, and every entry has a row in `docs/upgrading.md`'s 0.9.0 section
   with its old meaning, new meaning and what a reader changes, both inside the
   slot blocks and after build-map-07 collapses them.
2. No live page in README.md, AGENTS.md, docs/ or plugin/ still promises
   schema 1 or tells a reader to detect failure by testing for an `error` key.
3. The three plugin skills read `status` first wherever they call `--json` or
   an MCP tool.
4. Full JSON payload examples in README.md, AGENTS.md, docs/lanes.md and
   docs/agent-json.md carry the schema 2 envelope (`schema: 2`, `status`,
   `exit`) and schema 2 fields.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from crapkit.agent_fields import CHANGED_IN_2, ERROR_OBJECT, PAYLOADS, VERSION

ROOT = Path(__file__).resolve().parents[2]
UPGRADING = ROOT / "docs" / "upgrading.md"
_SLOT_COMMENT = re.compile(r"<!--\s*/?0\.9\.0:[^>]+-->\n?")

# Full schema 2 change-of-meaning register across every payload.
EXPECTED_CHANGED_IN_2: frozenset[tuple[str, str]] = frozenset({
    ("*", "schema"),
    ("*", "status"),
    ("*", "exit"),
    (ERROR_OBJECT, "error.exit"),
    ("doctor --json", "problems"),
    ("coverage --json", "grade"),
    ("*", "cov"),
    ("next-item", "est_uncovered_paths"),
    ("brief --json", "est_uncovered_paths"),
    ("*", "remedy"),
    ("mutate --json", "killed"),
    ("mutate --json", "no_verdict"),
    ("next-item", "stale"),
    ("brief --json", "stale"),
    ("brief --batch", "stale"),
    ("worklist --json", "stale"),
    ("worklist --batches --json", "stale"),
    ("doctor --json", "analysis_version"),
    ("brief --json", "analysis_version"),
    ("brief --batch", "analysis_version"),
    (VERSION, "analysis_version"),
    ("coverage --json", "lanes.*.tests_total"),
    ("coverage --json", "lanes.*.tests_skipped"),
    ("coverage --json", "lanes.*.failures"),
    ("coverage --json", "lanes.*.results_artifact_sha256"),
    ("doctor --json", "lanes[].seconds"),
    ("verify --json", "findings"),
})

# Historical paths excluded from the live schema-1 and error-key scans:
# - docs/architecture/: dated architectural evidence bundles.
# - docs/releases/: dated release notes for earlier versions.
# - docs/specs/2026-09-03-release-0.5.0.md: historical 0.5.0 release spec.
_HISTORY_PREFIXES = ("docs/architecture/", "docs/releases/")
_HISTORY_FILES = frozenset({"docs/specs/2026-09-03-release-0.5.0.md"})
# ADR 0004 states the schema-1 problem in its opening sentence before defining schema 2.
_ERROR_KEY_HISTORY_FILES = _HISTORY_FILES | frozenset({
    "docs/adr/0004-json-payloads-stamp-their-outcome.md",
})

_SCHEMA_1_RE = re.compile(r'schema: ?1|"schema": 1|`schema` 1|schema pinned at 1')
_ERROR_KEY_FAILURE_RE = re.compile(
    r"(?:test|check|look|inspect|branch|infer|detect)\w*[^.\n]{0,60}"
    r"(?:presence of (?:an? )?)?(?:top-level )?`?error`? key"
    r"|`?error`? key to (?:detect|tell|check|infer) fail"
    r"|a FAIL exits 1 and answers its JSON text with `isError: true` and no `structuredContent`",
    re.I,
)
_NEGATED_ERROR_KEY_RE = re.compile(
    r"\b(?:never|not|instead of|rather than|stopped)\b[^.\n]{0,40}(?:presence of|inferring|testing for)",
    re.I,
)


def _section_090(text: str) -> str:
    """The `## Upgrading to 0.9.0` section up to the next level-2 heading."""
    start = text.index("## Upgrading to 0.9.0\n")
    rest = text[start + len("## Upgrading to 0.9.0\n"):]
    end = re.search(r"^## ", rest, flags=re.MULTILINE)
    return rest[:end.start()] if end else rest


def _table_rows(section: str) -> list[str]:
    return [line for line in section.splitlines()
            if line.startswith("| ") and not line.startswith("|---")]


def _missing_keys(section: str) -> list[str]:
    rows = _table_rows(section)
    return [entry.key for entry in CHANGED_IN_2
            if not any(f"`{entry.key}`" in row for row in rows)]


def _schema2_table_rows(section: str) -> list[list[str]]:
    """Data rows of the `### JSON schema 2` four-column migration table."""
    after = section.split("### JSON schema 2\n", 1)[1]
    end = re.search(r"^### ", after, flags=re.MULTILINE)
    block = after[:end.start()] if end else after
    rows = [line for line in block.splitlines() if line.startswith("| ")]
    assert rows and rows[0].count("|") == 5, rows[:2]
    return [[cell.strip() for cell in row.strip("|").split("|")] for row in rows[1:]
            if not row.startswith("|---")]


def _live_doc_files() -> list[tuple[str, Path]]:
    """Every file under README.md, AGENTS.md, docs/ and plugin/ outside history."""
    candidates = [ROOT / "README.md", ROOT / "AGENTS.md",
                  *sorted((ROOT / "docs").rglob("*")),
                  *sorted((ROOT / "plugin").rglob("*"))]
    found = []
    for path in candidates:
        if not path.is_file():
            continue
        rel = path.relative_to(ROOT).as_posix()
        if rel.startswith(_HISTORY_PREFIXES) or rel in _HISTORY_FILES:
            continue
        found.append((rel, path))
    return found


def _live_lines(rel: str, text: str) -> list[tuple[int, str]]:
    """Lines of a doc file excluding dated release sections of docs/upgrading.md."""
    lines = list(enumerate(text.splitlines(), 1))
    if rel != "docs/upgrading.md":
        return lines
    out = []
    for lineno, line in lines:
        if line.startswith("## ") and line != "## Upgrading to 0.9.0":
            break
        out.append((lineno, line))
    return out


def _schema1_hits() -> list[str]:
    hits = []
    for rel, path in _live_doc_files():
        text = path.read_text(encoding="utf-8", errors="replace")
        for lineno, line in _live_lines(rel, text):
            if _SCHEMA_1_RE.search(line):
                hits.append(f"{rel}:{lineno}: {line.strip()}")
    return hits


def _error_key_failure_line(line: str) -> bool:
    return bool(_ERROR_KEY_FAILURE_RE.search(line)) and not bool(_NEGATED_ERROR_KEY_RE.search(line))


def _error_key_hits() -> list[str]:
    hits = []
    for rel, path in _live_doc_files():
        if rel in _ERROR_KEY_HISTORY_FILES:
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for lineno, line in _live_lines(rel, text):
            if _error_key_failure_line(line):
                hits.append(f"{rel}:{lineno}: {line.strip()}")
    return hits


def test_changed_in_2_holds_full_schema2_list_and_valid_payloads():
    assert CHANGED_IN_2
    for entry in CHANGED_IN_2:
        assert entry.payload == "*" or entry.payload in PAYLOADS, entry
        assert entry.key and entry.summary, entry
    keys = {(entry.payload, entry.key) for entry in CHANGED_IN_2}
    assert keys == EXPECTED_CHANGED_IN_2


def test_every_changed_in_2_entry_has_an_upgrading_row_in_slot_blocks_and_after_collapse():
    text = UPGRADING.read_text(encoding="utf-8")
    section = _section_090(text)
    collapsed = _SLOT_COMMENT.sub("", section)

    assert _missing_keys(section) == []
    assert _missing_keys(collapsed) == []

    for body in (section, collapsed):
        rows = _schema2_table_rows(body)
        assert rows
        for cells in rows:
            assert len(cells) == 4 and all(cells), cells
        for entry in CHANGED_IN_2:
            matching = [cells for cells in rows if f"`{entry.key}`" in cells[0]]
            assert matching, f"{entry.key} missing from JSON schema 2 table"


def test_no_live_doc_or_skill_promises_schema_1():
    assert _schema1_hits() == []


def test_no_live_doc_or_skill_tells_readers_to_detect_failure_by_an_error_key():
    assert _error_key_failure_line("Test for an `error` key to detect failure.")
    assert _error_key_failure_line("Check the top-level `error` key to tell whether it failed.")
    assert not _error_key_failure_line("Read `status`, never the presence of `error`.")
    assert _error_key_hits() == []


def test_plugin_skills_read_status_first():
    crapkit_skill = (ROOT / "plugin/skills/crapkit/SKILL.md").read_text(encoding="utf-8")
    recover_skill = (ROOT / "plugin/skills/crapkit-recover/SKILL.md").read_text(encoding="utf-8")
    onboard_skill = (ROOT / "plugin/skills/crapkit-onboard/SKILL.md").read_text(encoding="utf-8")

    # crapkit skill: reads status first on brief and next-item, and reflects schema 2 stale.
    assert "`status`" in crapkit_skill
    assert "status` first" in crapkit_skill.lower() or "read `status` first" in crapkit_skill.lower()
    assert "says only that HEAD moved past the run's commit" not in crapkit_skill

    # crapkit-recover skill: exit table reads the schema 2 envelope's status and error.kind.
    assert "`status`" in recover_skill
    assert "`error.kind`" in recover_skill

    # crapkit-onboard skill: reads status first and states check_config FAIL is status fail, isError false.
    assert "`status`" in onboard_skill
    assert "check_config" in onboard_skill
    assert "`isError` `false`" in onboard_skill or "`isError: false`" in onboard_skill


def test_docs_json_examples_carry_schema2_envelope_and_nullable_lane_keys():
    agent_json = (ROOT / "docs/agent-json.md").read_text(encoding="utf-8")
    for block in re.findall(r"```json\n(.*?)```", agent_json, flags=re.S):
        if '"schema"' not in block:
            continue
        doc = json.loads(block)
        assert doc["schema"] == 2, block[:120]
        assert doc["status"] in ("ok", "fail", "error"), block[:120]
        assert type(doc["exit"]) is int, block[:120]

    # coverage --json example carries the four nullable lane result keys.
    cov_block = agent_json.split("$ crapkit coverage --json\n```\n\n```json\n", 1)[1].split("```", 1)[0]
    cov_doc = json.loads(cov_block)
    lane_keys = {"tests_total", "tests_skipped", "failures", "results_artifact_sha256"}
    assert lane_keys <= set(cov_doc["lanes"]["py"]), cov_doc["lanes"]["py"]

    # AGENTS.md next-item and claims examples carry schema 2 plus current fields.
    agents = (ROOT / "AGENTS.md").read_text(encoding="utf-8")
    next_samples = [json.loads(line.strip()) for line in agents.splitlines()
                    if line.strip().startswith('{"comm')]
    assert len(next_samples) == 2
    for sample in next_samples:
        assert (sample["schema"], sample["status"], sample["exit"]) == (2, "ok", 0)
        assert "lanes" in sample
    claims_line = next(line.strip() for line in agents.splitlines()
                       if line.strip().startswith('{"claims":'))
    claims_doc = json.loads(claims_line)
    assert (claims_doc["schema"], claims_doc["status"], claims_doc["exit"]) == (2, "ok", 0)
    assert "handle" in claims_doc["claims"][0]

    # docs/lanes.md held-out walkthrough JSON carries schema 2 envelope.
    lanes_md = (ROOT / "docs/lanes.md").read_text(encoding="utf-8")
    held_block = lanes_md.split("crapkit coverage --lane hidden --json\n", 1)[1]
    held_json = re.search(r"```json\n(.*?)```", held_block, flags=re.S).group(1)
    held_doc = json.loads(held_json)
    assert (held_doc["schema"], held_doc["status"], held_doc["exit"]) == (2, "ok", 0)
