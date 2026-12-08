"""Unit tests for crapkit.agents_block: marker-bounded AGENTS.md block writer."""
from __future__ import annotations

import codecs
import hashlib
import os
import stat
from pathlib import Path

import pytest

from crapkit import agents_block
from crapkit.errors import ToolError

POSIX_MODES = pytest.mark.skipif(
    os.name == "nt" or os.geteuid() == 0,
    reason="POSIX file and folder modes restrict read/write only for a non-root POSIX user",
)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_render_block_names_gate_ceiling_commands_and_skills_dir():
    block = agents_block.render_block(12, ".agents/skills")

    assert block.isascii()
    assert "CRAP" in block
    assert "12" in block
    assert "crapkit next-item" in block
    assert "crapkit brief" in block
    assert "decompose" in block.lower()
    assert ".agents/skills" in block
    assert block.endswith("\n")


def test_write_creates_agents_md_holding_only_the_block(tmp_path):
    path = tmp_path / "AGENTS.md"
    block = agents_block.render_block(6, ".agents/skills")

    outcome = agents_block.write(path, block, recorded_sha=None)

    assert outcome.status == "written"
    assert outcome.sha256 == _sha256(block)
    assert outcome.reason == ""
    assert path.read_bytes() == (
        f"{agents_block.BEGIN_MARKER}\n{block}{agents_block.END_MARKER}\n"
    ).encode("utf-8")


def test_write_appends_after_one_blank_line_and_keeps_existing_bytes(tmp_path):
    path = tmp_path / "AGENTS.md"
    existing = b"# Team rules\n\nKeep PRs small.\n"
    path.write_bytes(existing)
    block = agents_block.render_block(6, ".agents/skills")

    outcome = agents_block.write(path, block, recorded_sha=None)

    assert outcome.status == "written"
    want = existing + b"\n" + (
        f"{agents_block.BEGIN_MARKER}\n{block}{agents_block.END_MARKER}\n"
    ).encode("utf-8")
    assert path.read_bytes() == want


def test_write_appends_to_file_without_final_newline(tmp_path):
    path = tmp_path / "AGENTS.md"
    existing = b"# Team rules\nKeep PRs small."
    path.write_bytes(existing)
    block = agents_block.render_block(6, ".agents/skills")

    outcome = agents_block.write(path, block, recorded_sha=None)

    assert outcome.status == "written"
    want = existing + b"\n\n" + (
        f"{agents_block.BEGIN_MARKER}\n{block}{agents_block.END_MARKER}\n"
    ).encode("utf-8")
    assert path.read_bytes() == want


def test_write_to_file_ending_with_blank_line_does_not_double_blank_lines(tmp_path):
    path = tmp_path / "AGENTS.md"
    existing = b"# Team rules\n\n"
    path.write_bytes(existing)
    block = agents_block.render_block(6, ".agents/skills")

    outcome = agents_block.write(path, block, recorded_sha=None)

    assert outcome.status == "written"
    assert path.read_bytes() == existing + (
        f"{agents_block.BEGIN_MARKER}\n{block}{agents_block.END_MARKER}\n"
    ).encode("utf-8")


def test_write_refuses_when_agents_md_is_a_directory(tmp_path):
    path = tmp_path / "AGENTS.md"
    path.mkdir()
    block = agents_block.render_block(6, ".agents/skills")

    outcome = agents_block.write(path, block, recorded_sha=None)

    assert outcome.status == "refused"
    assert "AGENTS.md" in outcome.reason
    assert "directory" in outcome.reason


def test_write_to_empty_file_writes_only_the_block(tmp_path):
    path = tmp_path / "AGENTS.md"
    path.write_bytes(b"")
    block = agents_block.render_block(6, ".agents/skills")

    outcome = agents_block.write(path, block, recorded_sha=None)

    assert outcome.status == "written"
    assert path.read_bytes() == (
        f"{agents_block.BEGIN_MARKER}\n{block}{agents_block.END_MARKER}\n"
    ).encode("utf-8")


def test_second_write_is_unchanged_and_leaves_file_byte_identical(tmp_path):
    path = tmp_path / "AGENTS.md"
    block = agents_block.render_block(6, ".agents/skills")
    first = agents_block.write(path, block, recorded_sha=None)
    before = path.read_bytes()

    second = agents_block.write(path, block, recorded_sha=first.sha256)

    assert second.status == "unchanged"
    assert second.sha256 == first.sha256
    assert path.read_bytes() == before


def test_write_preserves_crlf_line_endings_on_append_and_replace(tmp_path):
    path = tmp_path / "AGENTS.md"
    existing = b"# Team rules\r\nUse tests.\r\n"
    path.write_bytes(existing)
    block6 = agents_block.render_block(6, ".agents/skills")

    first = agents_block.write(path, block6, recorded_sha=None)
    assert first.status == "written"
    raw = path.read_bytes()
    assert b"\r\n" in raw
    assert b"\n" not in raw.replace(b"\r\n", b"")
    assert raw.startswith(existing + b"\r\n")

    second = agents_block.write(path, block6, recorded_sha=first.sha256)
    assert second.status == "unchanged"
    assert path.read_bytes() == raw

    block10 = agents_block.render_block(10, ".agents/skills")
    third = agents_block.write(path, block10, recorded_sha=first.sha256)
    assert third.status == "written"
    replaced = path.read_bytes()
    assert b"\n" not in replaced.replace(b"\r\n", b"")
    assert replaced.startswith(existing + b"\r\n")
    assert b"10" in replaced


def test_write_preserves_utf8_bom_and_text_outside_markers(tmp_path):
    path = tmp_path / "AGENTS.md"
    prefix = codecs.BOM_UTF8 + "# R\u00e8gles\n".encode("utf-8")
    path.write_bytes(prefix)
    block6 = agents_block.render_block(6, ".agents/skills")

    first = agents_block.write(path, block6, recorded_sha=None)
    assert first.status == "written"
    with_tail = path.read_bytes() + b"\n## Custom footer\nDo not touch.\n"
    path.write_bytes(with_tail)

    second = agents_block.write(path, block6, recorded_sha=first.sha256)
    assert second.status == "unchanged"
    assert path.read_bytes() == with_tail

    block9 = agents_block.render_block(9, ".agents/skills")
    third = agents_block.write(path, block9, recorded_sha=first.sha256)
    assert third.status == "written"
    updated = path.read_bytes()
    assert updated.startswith(prefix)
    assert updated.endswith(b"\n## Custom footer\nDo not touch.\n")
    assert b"9" in updated


def test_user_edit_between_markers_is_refused_unless_overwrite(tmp_path):
    path = tmp_path / "AGENTS.md"
    block = agents_block.render_block(6, ".agents/skills")
    first = agents_block.write(path, block, recorded_sha=None)
    edited_bytes = (
        f"# Header\n\n{agents_block.BEGIN_MARKER}\nmy custom text\n{agents_block.END_MARKER}\n# Footer\n"
    ).encode("utf-8")
    path.write_bytes(edited_bytes)

    refused = agents_block.write(path, block, recorded_sha=first.sha256)
    assert refused.status == "refused"
    assert "AGENTS.md" in refused.reason
    assert "--overwrite-skills" in refused.reason
    assert refused.reason.isascii()
    assert path.read_bytes() == edited_bytes

    forced = agents_block.write(path, block, recorded_sha=first.sha256, overwrite=True)
    assert forced.status == "written"
    assert forced.sha256 == _sha256(block)
    assert path.read_bytes() == (
        f"# Header\n\n{agents_block.BEGIN_MARKER}\n{block}{agents_block.END_MARKER}\n# Footer\n"
    ).encode("utf-8")


@pytest.mark.parametrize("raw", [
    b"# notes \xff\xfe bad utf8\n",
    codecs.BOM_UTF16_LE + "# notes\n".encode("utf-16-le"),
])
def test_non_utf8_file_is_refused_by_name_and_untouched(tmp_path, raw):
    path = tmp_path / "AGENTS.md"
    path.write_bytes(raw)
    block = agents_block.render_block(6, ".agents/skills")

    outcome = agents_block.write(path, block, recorded_sha=None)

    assert outcome.status == "refused"
    assert "AGENTS.md" in outcome.reason
    assert "UTF-8" in outcome.reason
    assert outcome.reason.isascii()
    assert path.read_bytes() == raw


@pytest.mark.parametrize("content, expected_lines", [
    (
        f"# Notes\n{agents_block.END_MARKER}\nhello\n{agents_block.BEGIN_MARKER}\n",
        ("2", "4"),
    ),
    (
        f"{agents_block.BEGIN_MARKER}\na\n{agents_block.BEGIN_MARKER}\nb\n{agents_block.END_MARKER}\n",
        ("1", "3"),
    ),
    (
        f"{agents_block.BEGIN_MARKER}\na\n{agents_block.END_MARKER}\nb\n{agents_block.END_MARKER}\n",
        ("3", "5"),
    ),
    (
        f"# Notes\n{agents_block.BEGIN_MARKER}\na\n",
        ("2",),
    ),
    (
        f"# Notes\n{agents_block.END_MARKER}\n",
        ("2",),
    ),
    (
        f"{agents_block.BEGIN_MARKER} {agents_block.END_MARKER}\n",
        ("1",),
    ),
    (
        f"prefix {agents_block.BEGIN_MARKER}\na\n{agents_block.END_MARKER}\n",
        ("1",),
    ),
    (
        f"{agents_block.BEGIN_MARKER}\na\n{agents_block.END_MARKER} suffix\n",
        ("3",),
    ),
])
def test_malformed_markers_refuse_naming_line_numbers_and_write_nothing(
        tmp_path, content, expected_lines):
    path = tmp_path / "AGENTS.md"
    raw = content.encode("utf-8")
    path.write_bytes(raw)
    block = agents_block.render_block(6, ".agents/skills")

    outcome = agents_block.write(path, block, recorded_sha=None)

    assert outcome.status == "refused"
    assert "AGENTS.md" in outcome.reason
    assert outcome.reason.isascii()
    for line_no in expected_lines:
        assert line_no in outcome.reason
    assert path.read_bytes() == raw


def test_repo_path_with_space_and_non_ascii_letters(tmp_path):
    repo = tmp_path / "mon projet caf\u00e9"
    repo.mkdir()
    path = repo / "AGENTS.md"
    block = agents_block.render_block(6, ".agents/skills")

    first = agents_block.write(path, block, recorded_sha=None)
    assert first.status == "written"
    second = agents_block.write(path, block, recorded_sha=first.sha256)
    assert second.status == "unchanged"


def test_check_writable_leaves_existing_file_and_parent_untouched(tmp_path):
    missing = tmp_path / "AGENTS.md"
    agents_block.check_writable(missing)
    assert list(tmp_path.iterdir()) == []

    existing = tmp_path / "AGENTS.md"
    existing.write_bytes(b"# Keep\n")
    agents_block.check_writable(existing)
    assert existing.read_bytes() == b"# Keep\n"


@POSIX_MODES
def test_unreadable_file_raises_tool_error_on_plan_and_write_posix(tmp_path):
    path = tmp_path / "AGENTS.md"
    original = b"# Notes\n"
    path.write_bytes(original)
    block = agents_block.render_block(6, ".agents/skills")
    path.chmod(0)
    try:
        with pytest.raises(ToolError) as plan_exc:
            agents_block.plan(path, block)
        assert "AGENTS.md" in str(plan_exc.value)
        assert str(plan_exc.value).isascii()

        with pytest.raises(ToolError) as write_exc:
            agents_block.write(path, block)
        assert "AGENTS.md" in str(write_exc.value)
        assert str(write_exc.value).isascii()
    finally:
        path.chmod(stat.S_IRUSR | stat.S_IWUSR)

    assert path.read_bytes() == original


@POSIX_MODES
def test_read_only_file_raises_tool_error_on_check_and_write_posix(tmp_path):
    path = tmp_path / "AGENTS.md"
    original = b"# Notes\n"
    path.write_bytes(original)
    block = agents_block.render_block(6, ".agents/skills")
    path.chmod(stat.S_IREAD)
    try:
        with pytest.raises(ToolError) as check_exc:
            agents_block.check_writable(path)
        assert "AGENTS.md" in str(check_exc.value)
        assert str(check_exc.value).isascii()

        with pytest.raises(ToolError) as write_exc:
            agents_block.write(path, block)
        assert "AGENTS.md" in str(write_exc.value)
        assert str(write_exc.value).isascii()
    finally:
        path.chmod(stat.S_IRUSR | stat.S_IWUSR)

    assert path.read_bytes() == original


@POSIX_MODES
def test_missing_file_in_read_only_dir_raises_tool_error_posix(tmp_path):
    locked = tmp_path / "locked"
    locked.mkdir()
    path = locked / "AGENTS.md"
    block = agents_block.render_block(6, ".agents/skills")
    locked.chmod(stat.S_IREAD | stat.S_IEXEC)
    try:
        with pytest.raises(ToolError) as check_exc:
            agents_block.check_writable(path)
        assert "AGENTS.md" in str(check_exc.value)

        with pytest.raises(ToolError) as write_exc:
            agents_block.write(path, block)
        assert "AGENTS.md" in str(write_exc.value)
    finally:
        locked.chmod(stat.S_IRWXU)

    assert not path.exists()
