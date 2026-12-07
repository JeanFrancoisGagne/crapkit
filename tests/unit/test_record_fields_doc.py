"""Doc contract for crapkit.record_fields, tail columns and agent JSON `fields`."""
from __future__ import annotations

from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2]
PUBLIC_API = ROOT / "docs" / "public-api.md"
PORTABLE_RECORDS = ROOT / "docs" / "portable-records.md"
AGENT_JSON = ROOT / "docs" / "agent-json.md"
FIXTURE_INIT = ROOT / "tests" / "fixtures" / "record_fields" / "crapkit_test_fields" / "__init__.py"
FIXTURE_EP = (ROOT / "tests" / "fixtures" / "record_fields"
              / "crapkit_test_fields-0.1.dist-info" / "entry_points.txt")


def _fenced_blocks(text: str, lang: str) -> list[str]:
    pattern = re.compile(rf"```{re.escape(lang)}\n(.*?)```", re.DOTALL)
    return [m.group(1) for m in pattern.finditer(text)]


def test_public_api_documents_record_fields_and_matches_fixture():
    page = PUBLIC_API.read_text(encoding="utf-8")

    for token in (
        "crapkit.record_fields",
        "RecordField",
        "ENTRY_POINT_GROUP",
        "registered",
        "`int`",
        "`float`",
        "`str`",
        "`bool`",
        "[a-z][a-z0-9_]*",
        "`crapkit`",
        "null",
        "exit 3",
    ):
        assert token in page, f"docs/public-api.md missing {token!r}"

    py_blocks = _fenced_blocks(page, "python")
    fixture_code = FIXTURE_INIT.read_text(encoding="utf-8")
    assert fixture_code in py_blocks, (
        "docs/public-api.md worked adapter Python block must match "
        "tests/fixtures/record_fields/crapkit_test_fields/__init__.py verbatim"
    )

    toml_blocks = _fenced_blocks(page, "toml")
    ep_line = FIXTURE_EP.read_text(encoding="utf-8").splitlines()[1].strip()
    ep_name, _, ep_target = ep_line.partition("=")
    assert any(
        'project.entry-points."crapkit.record_fields"' in block
        and ep_name.strip() in block
        and ep_target.strip() in block
        for block in toml_blocks
    ), "docs/public-api.md must include a pyproject.toml entry-points table for the fixture adapter"


def test_portable_records_describes_tail_columns():
    page = PORTABLE_RECORDS.read_text(encoding="utf-8")

    for token in (
        "criterion",
        "occurrence",
        "namespace.name",
        "empty",
        "header",
        "verify --emit-baseline",
        "inventory --export",
        "coverage --export",
    ):
        assert token in page, f"docs/portable-records.md missing {token!r}"
    assert "after `occurrence`" in page or "after `criterion`" in page


def test_agent_json_describes_fields_on_next_item_brief_and_worklist():
    page = AGENT_JSON.read_text(encoding="utf-8")

    next_section = page.split("\n## `next-item`\n", 1)[1].split("\n## ", 1)[0]
    brief_section = page.split("\n## `brief`\n", 1)[1].split("\n## ", 1)[0]
    worklist_section = page.split("\n## `worklist`\n", 1)[1].split("\n## ", 1)[0]

    for label, section in (("next-item", next_section), ("brief", brief_section), ("worklist", worklist_section)):
        assert "`fields`" in section, f"docs/agent-json.md {label} section missing `fields`"
        assert "namespace.name" in section, f"docs/agent-json.md {label} section missing namespace.name"


def test_export_tail_helpers_and_writers_cover_every_kind():
    from crapkit.keys import lookup
    from crapkit.score import ScoredRow, parse_scored_export, scored_tsv_lines
    from crapkit.snapshot import (INVENTORY_COLUMNS, InventoryRow, format_tail_value,
                                  tail_cells, tail_field_names, tsv_lines)
    from crapkit.verify import baseline_tsv_lines, parse_baseline_tsv

    assert tail_field_names(None) == ()
    assert tail_field_names({}) == ()
    assert [format_tail_value(v) for v in (None, True, False, 1.25, 7, "a\tb")] == [
        "", "true", "false", "1.25", "7", "a\tb",
    ]

    inv = InventoryRow("core", "src/a.py", "f( x )", 1, 5, 2, 2, 2, 4, 1, 1, 1, 1)
    row = ScoredRow("core", "src/a.py", "f( x )", 1, 5, 2, 2, 2, 4, 1, 1,
                    0.5, "measured", 2.5, "ok", 1, 1, 0, "branch", None)
    assert tail_cells(row, None, ()) == ()

    fields = {
        lookup(row): {
            "acme.z_text": "line1\nline2",
            "acme.a_bool": True,
            "acme.b_false": False,
            "acme.c_float": 0.5,
            "acme.d_int": 5,
            "acme.e_null": None,
        }
    }
    names = ("acme.a_bool", "acme.b_false", "acme.c_float", "acme.d_int", "acme.e_null", "acme.z_text")
    assert tail_field_names(fields) == names

    inv_text = "".join(tsv_lines([inv], fields))
    assert inv_text.splitlines()[0].split("\t") == [*INVENTORY_COLUMNS, *names]
    assert inv_text.splitlines()[1].startswith("@crapkit-record-v1\t")

    scored_text = "".join(scored_tsv_lines([row], fields))
    parsed = parse_scored_export(scored_text)
    assert parsed.fields[lookup(row)] == {
        "acme.a_bool": "true",
        "acme.b_false": "false",
        "acme.c_float": "0.5",
        "acme.d_int": "5",
        "acme.e_null": "",
        "acme.z_text": "line1\nline2",
    }

    base_text = "".join(baseline_tsv_lines("a" * 40, "coverage", [row], None, fields))
    pb = parse_baseline_tsv(base_text)
    assert pb.fields == parsed.fields
    assert "".join(baseline_tsv_lines(pb.commit, pb.kind, pb.rows, pb.lanes, pb.fields)) == base_text


def test_cli_exports_and_emit_baseline_inproc_with_record_fields(tmp_path: Path, monkeypatch, capsys):
    import shutil
    from cli_inproc_repo import commit_all, git
    from crapkit import record_fields
    from crapkit.cli import main
    from crapkit.cli.verifying import _baseline_fields
    from crapkit.record_fields import RecordField
    from crapkit.store import SnapshotStore
    from crapkit.verify import parse_baseline_tsv

    dest = tmp_path / "repo"
    shutil.copytree(ROOT / "tests" / "fixtures" / "criterion" / "py-branch", dest)
    toml = dest / "crapkit.toml"
    text = toml.read_text(encoding="utf-8").replace(
        'name = "unlaned"\npaths = ["src/unlaned"]\nlanguages = ["python"]',
        'name = "unlaned"\npaths = ["src/unlaned"]\nlanguages = ["python"]\ncoverage_optional = true',
    )
    toml.write_text(text, encoding="utf-8", newline="\n")
    git(dest, "init", "-q", "-b", "main")
    commit_all(dest, "seed")

    span = RecordField("acme", "span", int, lambda r, _s: r.end - r.start + 1)
    monkeypatch.setattr(record_fields, "registered", lambda: (span,))

    assert main(["inventory", "--export", "inv.tsv", "--repo", str(dest)]) == 0
    assert main(["coverage", "--reuse-artifacts", "--export", "cov.tsv", "--repo", str(dest)]) == 0
    assert main(["verify", "--reuse-artifacts", "--emit-baseline", "b1.tsv", "--repo", str(dest)]) == 0
    assert main(["verify", "--reuse-artifacts", "--baseline-tsv", "b1.tsv",
                 "--emit-baseline", "b2.tsv", "--repo", str(dest)]) == 0
    capsys.readouterr()

    assert (dest / "b1.tsv").read_bytes() == (dest / "b2.tsv").read_bytes()
    assert (dest / "inv.tsv").read_text(encoding="utf-8").splitlines()[0].endswith("\tacme.span")
    assert (dest / "cov.tsv").read_text(encoding="utf-8").splitlines()[0].endswith("\tacme.span")
    assert parse_baseline_tsv((dest / "b1.tsv").read_text(encoding="utf-8")).fields

    store = SnapshotStore(dest / ".crapkit" / "crap.sqlite")
    assert _baseline_fields(store, {"id": None}) == {}

