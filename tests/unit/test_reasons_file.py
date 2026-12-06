"""`ratchetfile.ReasonsFile`: read, render, merge and publish for `crapkit-reasons.tsv`.

The sidecar sits beside the marks file, decodes through `repotext.marks_text`
(UTF-8 with BOM stripped, UTF-16 by BOM, else U+FFFD), sorts rows by
`(path, long_name)`, round-trips non-ASCII reasons as UTF-8, leaves an
unchanged UTF-8 LF file byte-identical, and normalizes a CRLF or UTF-16 BOM
file to UTF-8 LF on its next write.
"""
from __future__ import annotations

import codecs
from pathlib import Path

import pytest

from crapkit.errors import ConfigError, ToolError
from crapkit.ratchet import RatchetEntry
from crapkit.ratchetfile import REASONS_FILE, ReasonEntry, ReasonsFile, dump_reasons, reasons_path


def test_reasons_file_constant_and_path(tmp_path):
    assert REASONS_FILE == "crapkit-reasons.tsv"
    assert reasons_path(tmp_path / "crapkit-ratchet.tsv") == tmp_path / "crapkit-reasons.tsv"
    assert reasons_path(tmp_path / "meta" / "marks.tsv") == tmp_path / "meta" / "crapkit-reasons.tsv"


def test_missing_sidecar_reads_empty(tmp_path):
    loaded = ReasonsFile.read(tmp_path / REASONS_FILE)

    assert loaded.text is None
    assert loaded.sha256 is None
    assert loaded.blank is True
    assert loaded.entries == []
    assert loaded.reasons_map() == {}


def test_render_sorts_by_path_then_key_name_and_round_trips_non_ascii(tmp_path):
    rows = [
        ReasonEntry("calc/z.py", "zeta( x )", 42.5, "héllo — spike #12", "2026-12-04"),
        ReasonEntry("calc/a.py", "dup( x )#2", 18.25, "second twin", "2026-12-04"),
        ReasonEntry("calc/a.py", "dup( x )", 18.0, "first twin, 日本語", "2026-12-04"),
    ]
    text = dump_reasons(rows)
    lines = text.splitlines()

    assert lines[0] == "path\tlong_name\tcrap\treason\tdate"
    assert lines[1:] == [
        "calc/a.py\tdup( x )\t18.0000\tfirst twin, 日本語\t2026-12-04",
        "calc/a.py\tdup( x )#2\t18.2500\tsecond twin\t2026-12-04",
        "calc/z.py\tzeta( x )\t42.5000\théllo — spike #12\t2026-12-04",
    ]

    path = tmp_path / REASONS_FILE
    sidecar = ReasonsFile.read(path)
    assert sidecar.publish(text) is True
    assert path.read_bytes() == text.encode("utf-8")

    reread = ReasonsFile.read(path)
    assert reread.entries == sorted(rows, key=lambda r: (r.path, r.long_name))
    assert reread.reasons_map() == {
        ("calc/a.py", "dup( x )"): "first twin, 日本語",
        ("calc/a.py", "dup( x )#2"): "second twin",
        ("calc/z.py", "zeta( x )"): "héllo — spike #12",
    }


def test_rewriting_unchanged_sidecar_is_byte_identical_and_no_op(tmp_path):
    path = tmp_path / REASONS_FILE
    row = ReasonEntry("calc/new.py", "fresh( a , b )", 72.0, "spike, split in #12", "2026-12-04")
    text = dump_reasons([row])
    assert ReasonsFile.read(path).publish(text) is True
    before_bytes = path.read_bytes()

    again = ReasonsFile.read(path)
    assert again.publish(dump_reasons([row])) is False
    assert path.read_bytes() == before_bytes


@pytest.mark.parametrize("kind", ["crlf", "utf8-bom", "utf16-le", "utf16-be"])
def test_crlf_and_bom_sidecars_read_and_next_write_normalizes_to_utf8_lf(tmp_path, kind):
    path = tmp_path / REASONS_FILE
    row = ReasonEntry("calc/new.py", "fresh( a , b )", 72.0, "café spike", "2026-12-04")
    canonical = dump_reasons([row])
    if kind == "crlf":
        raw = canonical.replace("\n", "\r\n").encode("utf-8")
    elif kind == "utf8-bom":
        raw = codecs.BOM_UTF8 + canonical.encode("utf-8")
    elif kind == "utf16-le":
        raw = codecs.BOM_UTF16_LE + canonical.replace("\n", "\r\n").encode("utf-16-le")
    else:
        raw = codecs.BOM_UTF16_BE + canonical.replace("\n", "\r\n").encode("utf-16-be")
    path.write_bytes(raw)

    loaded = ReasonsFile.read(path)
    assert loaded.entries == [row]
    assert loaded.reasons_map() == {("calc/new.py", "fresh( a , b )"): "café spike"}

    # Next write (even with the same rows) turns CRLF / UTF-16 BOM into plain UTF-8 with LF.
    assert loaded.publish(dump_reasons(loaded.entries)) is True
    written = path.read_bytes()
    assert written == canonical.encode("utf-8")
    assert b"\r\n" not in written
    assert not written.startswith((codecs.BOM_UTF8, codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE))


def test_merged_preserves_existing_rows_updates_matching_key_and_sorts(tmp_path):
    path = tmp_path / REASONS_FILE
    existing = [
        ReasonEntry("calc/z.py", "old_z( x )", 20.0, "earlier debt", "2026-12-01"),
        ReasonEntry("calc/a.py", "a( x )", 15.0, "old reason", "2026-12-01"),
    ]
    ReasonsFile.read(path).publish(dump_reasons(existing))

    loaded = ReasonsFile.read(path)
    text = loaded.merged(
        [RatchetEntry("calc/a.py", "a( x )", 14.0), RatchetEntry("calc/m.py", "mid( x )", 30.0)],
        "updated reason",
        "2026-12-04",
    )
    assert loaded.publish(text) is True

    final = ReasonsFile.read(path).entries
    assert final == [
        ReasonEntry("calc/a.py", "a( x )", 14.0, "updated reason", "2026-12-04"),
        ReasonEntry("calc/m.py", "mid( x )", 30.0, "updated reason", "2026-12-04"),
        ReasonEntry("calc/z.py", "old_z( x )", 20.0, "earlier debt", "2026-12-01"),
    ]


def test_publish_refuses_concurrent_change_and_unreadable_bytes(tmp_path):
    path = tmp_path / REASONS_FILE
    first = dump_reasons([ReasonEntry("calc/a.py", "a( x )", 10.0, "first", "2026-12-04")])
    ReasonsFile.read(path).publish(first)

    stale = ReasonsFile.read(path)
    other = dump_reasons([ReasonEntry("calc/b.py", "b( x )", 11.0, "other", "2026-12-04")])
    ReasonsFile.read(path).publish(other)
    with pytest.raises(ConfigError, match="changed during the command"):
        stale.publish(dump_reasons([ReasonEntry("calc/c.py", "c( x )", 12.0, "mine", "2026-12-04")]))
    assert path.read_bytes() == other.encode("utf-8")

    # Unreadable non-UTF-8 byte: read-only map decodes U+FFFD, write refuses leaving bytes intact.
    bad = b"path\tlong_name\tcrap\treason\tdate\ncalc/a.py\ta( x )\t10.0000\tcaf\xe9\t2026-12-04\n"
    path.write_bytes(bad)
    loaded = ReasonsFile.read(path)
    assert loaded.reasons_map() == {("calc/a.py", "a( x )"): "caf\ufffd"}
    with pytest.raises(ConfigError, match="U\\+FFFD"):
        loaded.publish(first)
    assert path.read_bytes() == bad


def test_malformed_row_refuses_strict_entries_but_salvages_read_only_map(tmp_path):
    path = tmp_path / REASONS_FILE
    path.write_text(
        "path\tlong_name\tcrap\treason\tdate\n"
        "bad_row_only_two\tcolumns\n"
        "calc/new.py\tfresh( a , b )\t72.0000\tkept reason\t2026-12-04\n",
        encoding="utf-8",
        newline="\n",
    )
    loaded = ReasonsFile.read(path)
    assert loaded.reasons_map() == {("calc/new.py", "fresh( a , b )"): "kept reason"}
    with pytest.raises(ConfigError, match="unreadable reasons file"):
        _ = loaded.entries


def test_unreadable_record_non_finite_mark_committed_and_publish_oserror(tmp_path, monkeypatch):
    # Unsupported portable record encoding triggers decode_record ValueError.
    bad_rec = tmp_path / "bad_rec.tsv"
    bad_rec.write_text(
        "path\tlong_name\tcrap\treason\tdate\n"
        "@crapkit-record-v99\t[]\n",
        encoding="utf-8",
        newline="\n",
    )
    with pytest.raises(ConfigError, match="unreadable record"):
        _ = ReasonsFile.read(bad_rec).entries

    # Non-finite and non-numeric marks trigger _finite_reason_mark / _read_reason_row errors.
    for bad_mark in ("nan", "inf", "not-a-number"):
        p = tmp_path / f"bad_{bad_mark}.tsv"
        p.write_text(
            f"path\tlong_name\tcrap\treason\tdate\ncalc/a.py\tf()\t{bad_mark}\twhy\t2026-12-04\n",
            encoding="utf-8",
            newline="\n",
        )
        with pytest.raises(ConfigError, match="unreadable mark"):
            _ = ReasonsFile.read(p).entries

    # ReasonsFile.committed decodes a committed blob for read-only lookups.
    row = ReasonEntry("calc/new.py", "fresh( a , b )", 72.0, "from git blob", "2026-12-04")
    blob = dump_reasons([row]).encode("utf-8")
    committed = ReasonsFile.committed(tmp_path / REASONS_FILE, blob)
    assert committed.reasons_map() == {("calc/new.py", "fresh( a , b )"): "from git blob"}

    # An OSError during lock/publish becomes ToolError.
    import crapkit.ratchetfile as rf_mod
    from contextlib import contextmanager

    @contextmanager
    def _boom(*_a, **_kw):
        raise OSError("disk full")
        yield  # pragma: no cover

    monkeypatch.setattr(rf_mod, "exclusive_lock", _boom)
    with pytest.raises(ToolError, match="cannot publish reasons"):
        ReasonsFile.read(tmp_path / REASONS_FILE).publish(dump_reasons([row]))


def test_follow_text_validates_before_publish_and_none_publish_is_noop(tmp_path):
    path = tmp_path / REASONS_FILE
    absent = ReasonsFile.read(path)
    assert absent.follow_text([RatchetEntry("a.py", "f( x )", 10.0)], []) is None
    assert absent.publish(None) is False
    assert not path.exists()

    # Malformed row refuses in follow_text before any publish runs.
    path.write_text("path\tlong_name\tcrap\treason\tdate\nbad\trow\n", encoding="utf-8", newline="\n")
    with pytest.raises(ConfigError, match="unreadable reasons file"):
        ReasonsFile.read(path).follow_text([RatchetEntry("a.py", "f( x )", 10.0)], [])

    # Unreadable non-UTF-8 byte refuses in follow_text when rows change.
    bad = b"path\tlong_name\tcrap\treason\tdate\na.py\tf( x )\t10.0000\tcaf\xe9\t2026-12-04\n"
    path.write_bytes(bad)
    with pytest.raises(ConfigError, match="U\\+FFFD"):
        ReasonsFile.read(path).follow_text([RatchetEntry("a.py", "f( x )", 10.0)], [])
    assert path.read_bytes() == bad

