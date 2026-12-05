"""Scored exports and portable baselines accept 16/17/18 columns plus named tails."""
from __future__ import annotations

from pathlib import Path

from cli_inproc_repo import (commit_all, git, repo, seed_artifacts,  # noqa: F401
                             template_repo)
import pytest

from crapkit.cli import main
from crapkit.keys import lookup
from crapkit.records import encode_record
from crapkit.score import (SCORED_COLUMNS, ScoredExport, ScoredRow, parse_scored_export,
                           parse_scored_row, parse_scored_tsv, scored_tsv_lines)
from crapkit.verify import PortableBaseline, parse_baseline_tsv

REPO_ROOT = Path(__file__).resolve().parents[2]
HEADER_16 = "\t".join(SCORED_COLUMNS[:16])
HEADER_17 = "\t".join(SCORED_COLUMNS)
HEADER_18 = "\t".join((*SCORED_COLUMNS, "criterion"))
STAMP = "# commit=abc1234def run_kind=coverage"

BASE_16 = ["src", "src/a.ts", "f( )", "1", "9", "8", "8", "8", "5", "1", "1",
           "0.5", "measured", "16.0", "add-tests", "3"]
BASE_17 = [*BASE_16, "2"]

ROW_16 = ScoredRow("src", "src/a.ts", "f( )", 1, 9, 8, 8, 8, 5, 1, 1,
                   0.5, "measured", 16.0, "add-tests", 3, 0, 0, None, None)
ROW_17 = ROW_16._replace(occurrence=2)


def _tsv(*lines: str) -> str:
    return "\n".join(lines) + "\n"


def _row_18(criterion: str) -> ScoredRow:
    return ROW_17._replace(cov_reason=criterion or None, cov_floor=None)


def _read_both(reader_name: str, body: str) -> tuple[list[ScoredRow], dict]:
    if reader_name == "parse_scored_export":
        parsed = parse_scored_export(body)
        assert isinstance(parsed, ScoredExport)
        return parsed.rows, parsed.fields
    parsed = parse_baseline_tsv(STAMP + "\n" + body)
    assert isinstance(parsed, PortableBaseline)
    assert (parsed.commit, parsed.kind) == ("abc1234def", "coverage")
    return parsed.rows, parsed.fields


ENCODED_18_FIELDS = [
    "src", "src/a\tb.py", "f( x\ny )", "1", "9", "8", "8", "8", "5", "1", "1",
    "0.5", "measured", "16.0", "add-tests", "3", "2", "statement",
]
ENCODED_18_ROW = ROW_17._replace(path="src/a\tb.py", long_name="f( x\ny )", cov_reason="statement")
ENCODED_TAIL_FIELDS = [*ENCODED_18_FIELDS, "core\tteam", "line1\nline2"]

SHAPE_CASES = [
    pytest.param(_tsv(HEADER_16, "\t".join(BASE_16)), [ROW_16], {}, id="16-with-header"),
    pytest.param(_tsv("\t".join(BASE_16)), [ROW_16], {}, id="16-no-header"),
    pytest.param(_tsv(HEADER_17, "\t".join(BASE_17)), [ROW_17], {}, id="17-with-header"),
    pytest.param(_tsv("\t".join(BASE_17)), [ROW_17], {}, id="17-no-header"),
    pytest.param(_tsv(HEADER_18, "\t".join([*BASE_17, "branch"])),
                 [_row_18("branch")], {}, id="18-branch-with-header"),
    pytest.param(_tsv("\t".join([*BASE_17, "branch"])),
                 [_row_18("branch")], {}, id="18-branch-no-header"),
    pytest.param(_tsv(HEADER_18, "\t".join([*BASE_17, "statement"])),
                 [_row_18("statement")], {}, id="18-statement-with-header"),
    pytest.param(_tsv("\t".join([*BASE_17, "invoked"])),
                 [_row_18("invoked")], {}, id="18-invoked-no-header"),
    pytest.param(_tsv(HEADER_18, "\t".join([*BASE_17, ""])),
                 [_row_18("")], {}, id="18-empty-with-header"),
    pytest.param(_tsv("\t".join([*BASE_17, ""])),
                 [_row_18("")], {}, id="18-empty-no-header"),
    pytest.param(
        _tsv(HEADER_18 + "\tacme.owner\tacme.tier_1",
             "\t".join([*BASE_17, "branch", "platform", "t1"])),
        [_row_18("branch")],
        {lookup(_row_18("branch")): {"acme.owner": "platform", "acme.tier_1": "t1"}},
        id="18-plus-two-tails",
    ),
    pytest.param(
        _tsv(HEADER_18, encode_record(ENCODED_18_FIELDS)),
        [ENCODED_18_ROW], {}, id="encoded-18-with-header",
    ),
    pytest.param(
        _tsv(encode_record(ENCODED_18_FIELDS)),
        [ENCODED_18_ROW], {}, id="encoded-18-no-header",
    ),
    pytest.param(
        _tsv(HEADER_18 + "\tacme.owner\tacme.note", encode_record(ENCODED_TAIL_FIELDS)),
        [ENCODED_18_ROW],
        {lookup(ENCODED_18_ROW): {"acme.owner": "core\tteam", "acme.note": "line1\nline2"}},
        id="encoded-18-plus-tails",
    ),
    pytest.param("", [], {}, id="empty-body"),
    pytest.param(_tsv(HEADER_18 + "\tacme.owner"), [], {}, id="header-only-with-tail"),
]


@pytest.mark.parametrize("reader_name", ["parse_scored_export", "parse_baseline_tsv"])
@pytest.mark.parametrize("body,expected_rows,expected_fields", SHAPE_CASES)
def test_readers_accept_every_scored_export_shape(reader_name, body, expected_rows, expected_fields):
    rows, fields = _read_both(reader_name, body)

    assert rows == expected_rows
    assert fields == expected_fields


def test_parse_scored_tsv_keeps_returning_rows_only():
    body = _tsv(HEADER_18 + "\tacme.owner", "\t".join([*BASE_17, "invoked", "core"]))

    assert parse_scored_tsv(body) == [_row_18("invoked")]


def test_seventeen_column_file_records_criterion_as_none_never_a_default():
    body = _tsv(HEADER_17, "\t".join(BASE_17))
    parsed = parse_scored_export(body)

    assert len(parsed.rows) == 1
    assert parsed.rows[0].cov_reason is None
    assert parsed.rows[0].cov_floor is None
    assert parsed.fields == {}


def test_portable_baseline_fields_defaults_to_empty_dict():
    baseline = PortableBaseline("abc1234def", "coverage", [])

    assert baseline.fields == {}


def test_parse_scored_row_accepts_eighteen_columns():
    assert parse_scored_row("\t".join([*BASE_17, "branch"])) == _row_18("branch")
    assert parse_scored_row("\t".join([*BASE_17, ""])) == _row_18("")


@pytest.fixture()
def verify_repo(repo, capsys):
    """A committed repo with pre-seeded artifacts ready for `verify --reuse-artifacts`."""
    seed_artifacts(repo)
    assert main(["coverage", "--reuse-artifacts", "--repo", str(repo)]) == 0
    capsys.readouterr()
    return repo


def _run_verify_baseline(verify_repo, capsys, name: str, content: str) -> tuple[int, str, str]:
    (verify_repo / name).write_text(content, encoding="utf-8", newline="\n")
    code = main(["verify", "--reuse-artifacts", "--baseline-tsv", name, "--repo", str(verify_repo)])
    out = capsys.readouterr()
    return code, out.out, out.err


def test_verify_baseline_tsv_accepts_eighteen_columns_and_tails(verify_repo, capsys):
    commit = git(verify_repo, "rev-parse", "HEAD").strip()
    content = _tsv(
        f"# commit={commit} run_kind=coverage",
        HEADER_18 + "\tacme.owner\tacme.tier",
        "\t".join([*BASE_17, "branch", "core", "1"]),
    )

    code, _, err = _run_verify_baseline(verify_repo, capsys, "good.tsv", content)

    assert code == 0, err
    assert "Traceback" not in err


def _baseline(body: str) -> str:
    return STAMP + "\n" + body


REFUSAL_CASES = [
    pytest.param(
        _baseline(_tsv(HEADER_17, "\t".join(BASE_16))),
        "line 3", "column 17", "16 fields",
        id="header-row-count-short",
    ),
    pytest.param(
        _baseline(_tsv(HEADER_17, "\t".join([*BASE_17, "branch"]))),
        "line 3", "column 18", "18 fields",
        id="header-row-count-long",
    ),
    pytest.param(
        _baseline(_tsv(HEADER_18 + "\tacme.owner\tacme.tier", "\t".join([*BASE_17, "branch"]))),
        "line 3", "column 19", "18 fields",
        id="header-with-tails-row-short",
    ),
    pytest.param(
        _baseline(_tsv(HEADER_18, "\t".join([*BASE_17, "line"]))),
        "line 3", "column 18", "'line'",
        id="bad-criterion-line",
    ),
    pytest.param(
        _baseline(_tsv(HEADER_18, "\t".join([*BASE_17, "silent-file"]))),
        "line 3", "column 18", "'silent-file'",
        id="bad-criterion-unmeasured-reason",
    ),
    pytest.param(
        _baseline(_tsv(HEADER_18, "\t".join([*BASE_17, "BRANCH"]))),
        "line 3", "column 18", "'BRANCH'",
        id="bad-criterion-uppercase",
    ),
    pytest.param(
        _baseline(_tsv(HEADER_18 + "\towner", "\t".join([*BASE_17, "branch", "x"]))),
        "line 2", "column 19", "'owner'",
        id="tail-no-dot",
    ),
    pytest.param(
        _baseline(_tsv(HEADER_18 + "\ta.b.c", "\t".join([*BASE_17, "branch", "x"]))),
        "line 2", "column 19", "'a.b.c'",
        id="tail-two-dots",
    ),
    pytest.param(
        _baseline(_tsv(HEADER_18 + "\tAcme.owner", "\t".join([*BASE_17, "branch", "x"]))),
        "line 2", "column 19", "'Acme.owner'",
        id="tail-uppercase-namespace",
    ),
    pytest.param(
        _baseline(_tsv(HEADER_18 + "\tacme.Owner", "\t".join([*BASE_17, "branch", "x"]))),
        "line 2", "column 19", "'acme.Owner'",
        id="tail-uppercase-name",
    ),
    pytest.param(
        _baseline(_tsv(HEADER_18 + "\t1a.owner", "\t".join([*BASE_17, "branch", "x"]))),
        "line 2", "column 19", "'1a.owner'",
        id="tail-digit-start",
    ),
    pytest.param(
        _baseline(_tsv(HEADER_18 + "\tacme._owner", "\t".join([*BASE_17, "branch", "x"]))),
        "line 2", "column 19", "'acme._owner'",
        id="tail-underscore-start",
    ),
    pytest.param(
        _baseline(_tsv(HEADER_18 + "\tacme.owner-1", "\t".join([*BASE_17, "branch", "x"]))),
        "line 2", "column 19", "'acme.owner-1'",
        id="tail-hyphen",
    ),
    pytest.param(
        _baseline(_tsv(HEADER_18 + "\tcrapkit.owner", "\t".join([*BASE_17, "branch", "x"]))),
        "line 2", "column 19", "'crapkit.owner'",
        id="tail-reserved-crapkit-namespace",
    ),
    pytest.param(
        _baseline(_tsv(HEADER_18 + "\tacme.owner\tacme.owner",
                       "\t".join([*BASE_17, "branch", "x", "y"]))),
        "line 2", "column 20", "'acme.owner'",
        id="tail-duplicate-name",
    ),
    pytest.param(
        _baseline(_tsv("\t".join([*BASE_17, "branch", "extra"]))),
        "line 2", "column 19", "19 fields",
        id="tails-without-header-raw",
    ),
    pytest.param(
        _baseline(_tsv(encode_record([*ENCODED_18_FIELDS, "extra"]))),
        "line 2", "column 19", "19 fields",
        id="tails-without-header-encoded",
    ),
    pytest.param(
        _baseline(_tsv(HEADER_16 + "\twrong", "\t".join(BASE_17))),
        "line 2", "column 17", "'wrong'",
        id="header-bad-col-17",
    ),
    pytest.param(
        _baseline(_tsv(HEADER_17 + "\tacme.owner", "\t".join([*BASE_17, "x"]))),
        "line 2", "column 18", "'acme.owner'",
        id="header-tail-without-criterion",
    ),
    pytest.param(
        _baseline(_tsv("src\tsrc/a.ts\tf( )")),
        "line 2", "column 4", "3 fields",
        id="headerless-too-short",
    ),
    pytest.param(
        _baseline(_tsv(HEADER_17, "\t".join([*BASE_16, "bad"]))),
        "line 3", "column 17", "'bad'",
        id="invalid-int-field",
    ),
    pytest.param(
        _baseline(_tsv(HEADER_17, "\t".join([*BASE_16, "-1"]))),
        "line 3", "column 17", "-1",
        id="negative-occurrence",
    ),
    pytest.param(
        _baseline(_tsv("@crapkit-record-v2\t[\"a\"]")),
        "line 2", "column 1", "@crapkit-record-v2",
        id="bad-record-encoding",
    ),
]


@pytest.mark.parametrize("content,line_tag,col_tag,found_tag", REFUSAL_CASES)
def test_verify_baseline_tsv_refuses_malformed_files_with_exit_3(
    verify_repo, capsys, content, line_tag, col_tag, found_tag
):
    code, out, err = _run_verify_baseline(verify_repo, capsys, "bad.tsv", content)

    assert code == 3, (code, out, err)
    assert "Traceback" not in err and "Traceback" not in out
    assert "bad.tsv" in err, err
    assert line_tag in err, err
    assert col_tag in err, err
    assert found_tag in err, err
    assert ";" in err, err


@pytest.mark.parametrize("rel", [
    "tests/accuracy/corpus_goldens/goldens/small/scored.tsv",
    "tests/accuracy/kit/fixtures/seed-goldens/scored.tsv",
])
def test_corpus_scored_tsv_golden_reads_and_reemits_identical_bytes(rel):
    raw = (REPO_ROOT / rel).read_text(encoding="utf-8")
    parsed = parse_scored_export(raw)

    assert parsed.fields == {}
    assert all(row.cov_floor is None for row in parsed.rows)
    assert any(row.cov_reason in ("branch", "statement", "invoked") for row in parsed.rows)
    assert "".join(scored_tsv_lines(parsed.rows)) == raw
