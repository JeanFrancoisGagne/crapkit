"""Export writers stream instead of building the whole document.

The exports are a determinism contract, so each test here pins the new file's
bytes against the list-and-join implementation it replaced. LF endings are part
of that contract: the writers must not inherit the host's line separator.
"""
import json
from pathlib import Path
import shutil

from cli_inproc_repo import commit_all, git
from crapkit.cli import main
from crapkit.cli._shared import _emit_findings, _write_tsv
from crapkit.cli.scoring import _export_scored
from crapkit.merge import FunctionRecord
from crapkit.sarif import over_target_results, sarif_document
from crapkit.score import (EXPORT_COLUMNS, SCORED_COLUMNS, ScoredRow, criterion, export_values,
                           parse_scored_export, parse_scored_tsv, scored_tsv_lines)
from crapkit.snapshot import INVENTORY_COLUMNS, InventoryRow, build_inventory_rows, tsv_lines
from crapkit.store import SnapshotStore
from crapkit.verify import baseline_tsv_lines, parse_baseline_tsv

CRITERION_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "criterion"


def rec(i: int) -> FunctionRecord:
    return FunctionRecord(f"src/f{i}.ts", f"f{i}( x )", i, i + 8, i + 1, i, i, 8, 1, 2)


def scored(i: int) -> ScoredRow:
    return ScoredRow("src", f"src/f{i}.ts", f"f{i}( )", i, i + 8, 8, 8, 8,
                     5, 1, 1, 0.0, "measured", 72.0, "decompose")


def _legacy_inventory_tsv(rows) -> str:
    """snapshot.export_tsv as it stood before the streaming rewrite, over the
    columns the export has carried since: every field through occurrence."""
    lines = ["\t".join(INVENTORY_COLUMNS)]
    for r in rows:
        lines.append("\t".join(str(v) for v in r[:len(INVENTORY_COLUMNS)]))
    return "\n".join(lines) + "\n"


def _legacy_scored_tsv(rows) -> str:
    """Exported scored TSV over the 18 export columns (SCORED_COLUMNS + criterion)."""
    header = "\t".join(EXPORT_COLUMNS) if rows else ""
    lines = [header] + ["\t".join("" if v is None else str(v) for v in export_values(r)) for r in rows]
    return "\n".join(lines) + "\n"


def test_inventory_export_bytes_match_the_list_and_join_version(tmp_path):
    rows = build_inventory_rows({"src": [rec(i) for i in range(1, 40)]})
    out = tmp_path / "inv.tsv"
    _write_tsv(out, tsv_lines(rows))
    assert out.read_bytes() == _legacy_inventory_tsv(rows).encode("utf-8")


def test_inventory_export_of_no_rows_is_a_bare_header(tmp_path):
    out = tmp_path / "inv.tsv"
    _write_tsv(out, tsv_lines([]))
    assert out.read_bytes() == _legacy_inventory_tsv([]).encode("utf-8")


def test_exports_write_lf_on_every_host(tmp_path):
    out = tmp_path / "inv.tsv"
    _write_tsv(out, tsv_lines(build_inventory_rows({"src": [rec(1)]})))
    assert b"\r\n" not in out.read_bytes(), "an export must not carry the host's line separator"


def test_tsv_lines_streams_one_row_at_a_time():
    consumed = []

    def rows():
        for i in range(1, 4):
            consumed.append(i)
            yield InventoryRow("src", f"src/f{i}.ts", "f( )", i, i + 1, 7, 5, 5, 8, 1, 2)

    lines = tsv_lines(rows())
    assert next(lines).startswith("scope\t")
    assert consumed == [], "the header must not pull a single row"
    next(lines)
    assert consumed == [1], "one row in, one line out; the document is never a list"


def test_scored_export_bytes_match_the_list_and_join_version(tmp_path):
    rows = [scored(i) for i in range(1, 40)]
    _export_scored(tmp_path, "scored.tsv", rows)
    assert (tmp_path / "scored.tsv").read_bytes() == _legacy_scored_tsv(rows).encode("utf-8")


def test_scored_export_of_no_rows_keeps_its_empty_header_line(tmp_path):
    _export_scored(tmp_path, "scored.tsv", [])
    assert (tmp_path / "scored.tsv").read_bytes() == b"\n"


def test_sarif_file_bytes_are_the_c_encoders_own_bytes(tmp_path):
    """indent=1 forced json.dump onto the pure-Python encoder, which cost 718 ms
    on 36,767 findings. The document is compact now: the same document decoded,
    written by the C encoder, and still deterministic."""
    results = over_target_results([scored(i) for i in range(1, 20)], {"src": 6}, 6)
    _emit_findings(tmp_path, "out.sarif", False, results)
    expected = json.dumps(sarif_document(results), sort_keys=True)
    assert (tmp_path / "out.sarif").read_bytes() == expected.encode("utf-8")


def test_sarif_file_decodes_to_the_document_the_builder_returns(tmp_path):
    results = over_target_results([scored(i) for i in range(1, 20)], {"src": 6}, 6)
    _emit_findings(tmp_path, "out.sarif", False, results)
    doc = json.loads((tmp_path / "out.sarif").read_text(encoding="utf-8"))
    assert doc == sarif_document(results)


def test_sarif_file_stays_parseable_and_carries_every_result(tmp_path):
    results = over_target_results([scored(i) for i in range(1, 20)], {"src": 6}, 6)
    _emit_findings(tmp_path, "out.sarif", False, results)
    doc = json.loads((tmp_path / "out.sarif").read_text(encoding="utf-8"))
    assert len(doc["runs"][0]["results"]) == len(results) == 19


# --- the scored export's column contract -----------------------------------
# A fixed format template is faster than a per-row str() genexp (179 -> 116 ms
# on 140,922 rows) and can silently emit the wrong number of columns, which the
# genexp could not. These pin the arity and the round trip that depends on it.

def _awkward_rows():
    """Values that print differently than they look: repeating and exponent
    floats, a negative, a zero, and a name carrying non-ASCII."""
    return [
        ScoredRow("src", "src/a.ts", "f( x )", 1, 9, 8, 8, 8, 5, 1, 1,
                  1 / 3, "measured", 8.0 + 1e-05, "add-tests", 12, cov_reason="branch"),
        ScoredRow("ui", "ui/b.ts", "ünïcode( ☃ )", 40, 40, 1, 1, 1, 0, 0, -1,
                  1.0, "measured", 1.0, "ok", 0, cov_reason="statement"),
        ScoredRow("py", "scripts/c.py", "(anonymous)", 7, 700, 99, 99, 99, 500, 12, 9,
                  0.0, "no-lane", 970398.0, "decompose", 0, cov_reason=None),
    ]


def test_the_scored_export_emits_one_column_per_field():
    """Eighteen columns: SCORED_COLUMNS plus criterion."""
    lines = list(scored_tsv_lines(_awkward_rows()))
    assert lines[0].rstrip("\n").split("\t") == [*SCORED_COLUMNS, "criterion"] == list(EXPORT_COLUMNS)
    for line in lines[1:]:
        assert len(line.rstrip("\n").split("\t")) == len(EXPORT_COLUMNS)


def test_export_values_matches_export_columns_with_none_when_unrecorded():
    measured = ScoredRow("src", "src/a.py", "f( )", 1, 3, 2, 2, 2, 3, 0, 0,
                         0.5, "measured", 2.5, "ok", 1, 1, cov_reason="invoked")
    unmeasured = measured._replace(cov=0.0, flag="untested", cov_reason="silent-file")
    legacy = measured._replace(cov_reason=None)

    assert dict(zip(EXPORT_COLUMNS, export_values(measured)))["criterion"] == "invoked"
    assert export_values(unmeasured)[-1] is None
    assert export_values(legacy)[-1] is None


def test_the_scored_export_round_trips_through_its_own_parser():
    rows = _awkward_rows()
    text = "".join(scored_tsv_lines(rows))
    parsed = parse_scored_export(text)
    assert parsed.rows == rows
    assert parsed.fields == {}
    assert [criterion(r) for r in parsed.rows] == ["branch", "statement", None]
    assert "".join(scored_tsv_lines(parsed.rows)) == text


def test_the_scored_export_bytes_do_not_move_for_awkward_values(tmp_path):
    rows = _awkward_rows()
    _write_tsv(tmp_path / "scored.tsv", scored_tsv_lines(rows))
    assert (tmp_path / "scored.tsv").read_bytes() == _legacy_scored_tsv(rows).encode("utf-8")


def _fixture_repo(tmp_path: Path, name: str) -> Path:
    dest = tmp_path / name
    shutil.copytree(CRITERION_FIXTURES / name, dest)
    git(dest, "init", "-q", "-b", "main")
    commit_all(dest, f"seed {name}")
    return dest


def _tsv_rows(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    lines = [line for line in path.read_text(encoding="utf-8").splitlines() if not line.startswith("#")]
    header = lines[0].split("\t")
    return header, [dict(zip(header, line.split("\t"))) for line in lines[1:]]


def test_coverage_export_writes_criterion_per_fallback_and_agrees_with_store(tmp_path, capsys):
    expected_by_fixture = {
        "py-branch": {
            "decide": "branch",
            "linear": "statement",
            "inline_fn": "",
            "silent_fn": "",
            "optional_fn": "",
            "unlaned_fn": "",
        },
        "py-statement": {
            "choose": "statement",
            "plain": "statement",
        },
        "istanbul": {
            "branching": "branch",
            "straight": "statement",
            "empty": "invoked",
        },
    }
    for name, expected in expected_by_fixture.items():
        repo = _fixture_repo(tmp_path, name)
        code = main(["coverage", "--reuse-artifacts", "--export", "scored.tsv", "--repo", str(repo)])
        capsys.readouterr()
        assert code == 0, name

        header, rows = _tsv_rows(repo / "scored.tsv")
        assert header == list(EXPORT_COLUMNS)
        by_name = {row["long_name"].split("(")[0].strip(): row["criterion"] for row in rows}
        for fn_name, want in expected.items():
            assert by_name[fn_name] == want, (name, fn_name, by_name)
        if name == "istanbul":
            shared_rows = [row for row in rows if row["start"] == "15"]
            assert len(shared_rows) == 2
            assert [row["criterion"] for row in shared_rows] == ["", ""]

        store = SnapshotStore(repo / ".crapkit" / "crap.sqlite")
        run_id = store.list_runs()[-1]["id"]
        stored = store.read_scored(run_id)
        store._conn.close()
        assert [(r.path, r.long_name, r.start, r.occurrence, criterion(r) or "") for r in stored] == [
            (r["path"], r["long_name"], int(r["start"]), int(r["occurrence"]), r["criterion"])
            for r in rows
        ]


def test_verify_emit_baseline_writes_eighteen_columns_after_stamp(tmp_path, capsys):
    repo = _fixture_repo(tmp_path, "istanbul")
    assert main(["coverage", "--reuse-artifacts", "--export", "scored.tsv", "--repo", str(repo)]) == 0
    capsys.readouterr()
    code = main(["verify", "--reuse-artifacts", "--emit-baseline", "base.tsv", "--repo", str(repo)])
    capsys.readouterr()
    assert code == 0

    raw = (repo / "base.tsv").read_text(encoding="utf-8")
    stamp, _, body = raw.partition("\n")
    assert stamp.startswith("# commit=")
    assert body == (repo / "scored.tsv").read_text(encoding="utf-8")
    parsed = parse_baseline_tsv(raw)
    assert "".join(baseline_tsv_lines(parsed.commit, parsed.kind, parsed.rows, parsed.lanes)) == raw


def test_reemitting_a_seventeen_column_baseline_leaves_criterion_empty():
    header_17 = "\t".join(SCORED_COLUMNS)
    row_17 = "src\tsrc/a.py\tf( )\t1\t5\t2\t2\t2\t5\t0\t0\t1.0\tmeasured\t2.0\tok\t1\t1"
    legacy = f"# commit=abc1234def run_kind=coverage\n{header_17}\n{row_17}\n"

    parsed = parse_baseline_tsv(legacy)
    reemitted = "".join(baseline_tsv_lines(parsed.commit, parsed.kind, parsed.rows))
    lines = reemitted.splitlines()
    assert lines[1].split("\t") == list(EXPORT_COLUMNS)
    assert lines[2].split("\t") == [*row_17.split("\t"), ""]
    assert parse_baseline_tsv(reemitted).rows == parsed.rows
