"""`crapkit init --skills` installs the three packaged skills into `.agents/skills`
(or a named DIR), records each file's sha256 in `.crapkit-skills.json`, and
refuses to overwrite a skill file the user edited without `--overwrite-skills`.
"""
import hashlib
import json
import os
import shutil
import stat
from pathlib import Path

import pytest

from cli_inproc_repo import commit_all, git
from crapkit import agents_block
from crapkit.cli import admin
from crapkit.cli.parser import main
from crapkit.errors import ToolError

ROOT = Path(__file__).resolve().parents[2]
PLUGIN_SKILLS = ROOT / "plugin" / "skills"
RECORD = ".crapkit-skills.json"

FOLDER_MODES = pytest.mark.skipif(
    os.name == "nt" or os.geteuid() == 0,
    reason="only a POSIX folder's mode refuses a new entry, and not to root",
)


def _skill_files() -> dict[str, bytes]:
    return {
        p.relative_to(PLUGIN_SKILLS).as_posix(): p.read_bytes()
        for p in sorted(PLUGIN_SKILLS.rglob("*"))
        if p.is_file()
    }


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _py_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "calc").mkdir()
    (root / "calc" / "math.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    git(root, "init", "-q")
    commit_all(root, "initial")
    return root


def _run(argv: list[str], capsys) -> tuple[int, str, str]:
    code = main(argv)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_init_skills_installs_the_three_skills_and_leaves_config_identical(tmp_path, capsys):
    repo = _py_repo(tmp_path / "repo")
    assert _run(["init", "--repo", str(repo)], capsys)[0] == 0
    toml_before = (repo / "crapkit.toml").read_bytes()
    gitignore_before = (repo / ".gitignore").read_bytes()

    code, out, err = _run(["init", "--skills", "--repo", str(repo)], capsys)

    assert code == 0, err
    assert err == ""
    assert out.isascii()
    assert (repo / "crapkit.toml").read_bytes() == toml_before
    assert (repo / ".gitignore").read_bytes() == gitignore_before
    expected = _skill_files()
    skills_dir = repo / ".agents" / "skills"
    assert sorted(p.name for p in skills_dir.iterdir() if p.is_dir()) == [
        "crapkit", "crapkit-onboard", "crapkit-recover",
    ]
    for rel, data in expected.items():
        assert (skills_dir / rel).read_bytes() == data
        assert f".agents/skills/{rel}" in out
    assert "wrote AGENTS.md" in out
    expected_block = agents_block.render_block(6, ".agents/skills")
    assert (repo / "AGENTS.md").read_bytes() == (
        f"{agents_block.BEGIN_MARKER}\n{expected_block}{agents_block.END_MARKER}\n"
    ).encode("utf-8")
    record = json.loads((skills_dir / RECORD).read_text(encoding="utf-8"))
    assert record == {
        **{rel: _sha256(data) for rel, data in expected.items()},
        "AGENTS.md": agents_block.block_sha256(expected_block),
    }


def test_second_run_prints_nothing_to_do_and_leaves_files_identical(tmp_path, capsys):
    repo = _py_repo(tmp_path / "repo")
    assert _run(["init", "--skills", "--repo", str(repo)], capsys)[0] == 0
    skills_dir = repo / ".agents" / "skills"
    before = {p.relative_to(skills_dir).as_posix(): p.read_bytes()
              for p in sorted(skills_dir.rglob("*")) if p.is_file()}
    agents_before = (repo / "AGENTS.md").read_bytes()

    code, out, err = _run(["init", "--skills", "--repo", str(repo)], capsys)

    assert code == 0, err
    assert err == ""
    assert out == "skills: nothing to do\n"
    after = {p.relative_to(skills_dir).as_posix(): p.read_bytes()
             for p in sorted(skills_dir.rglob("*")) if p.is_file()}
    assert after == before
    assert (repo / "AGENTS.md").read_bytes() == agents_before


def test_matching_files_with_missing_record_rebuilds_record_and_prints_nothing_to_do(
        tmp_path, capsys):
    repo = _py_repo(tmp_path / "repo")
    assert _run(["init", "--skills", "--repo", str(repo)], capsys)[0] == 0
    record_path = repo / ".agents" / "skills" / RECORD
    expected = record_path.read_bytes()
    record_path.unlink()

    code, out, err = _run(["init", "--skills", "--repo", str(repo)], capsys)

    assert code == 0, err
    assert out == "skills: nothing to do\n"
    assert record_path.read_bytes() == expected


def test_edited_skill_file_is_refused_and_overwrite_replaces_it(tmp_path, capsys):
    repo = _py_repo(tmp_path / "repo")
    assert _run(["init", "--skills", "--repo", str(repo)], capsys)[0] == 0
    edited = repo / ".agents" / "skills" / "crapkit" / "SKILL.md"
    user_bytes = b"# my custom skill notes\n"
    edited.write_bytes(user_bytes)
    record_before = (repo / ".agents" / "skills" / RECORD).read_bytes()

    code, out, err = _run(["init", "--skills", "--repo", str(repo)], capsys)

    assert code == 3
    assert out == ""
    assert ".agents/skills/crapkit/SKILL.md" in err
    assert "--overwrite-skills" in err
    assert err.isascii()
    assert edited.read_bytes() == user_bytes
    assert (repo / ".agents" / "skills" / RECORD).read_bytes() == record_before

    code, out, err = _run(["init", "--skills", "--overwrite-skills", "--repo", str(repo)], capsys)

    assert code == 0, err
    assert err == ""
    assert edited.read_bytes() == _skill_files()["crapkit/SKILL.md"]
    assert ".agents/skills/crapkit/SKILL.md" in out
    record = json.loads((repo / ".agents" / "skills" / RECORD).read_text(encoding="utf-8"))
    assert record["crapkit/SKILL.md"] == _sha256(_skill_files()["crapkit/SKILL.md"])


def test_older_crapkit_copy_matching_record_is_replaced_without_flag(tmp_path, capsys):
    repo = _py_repo(tmp_path / "repo")
    assert _run(["init", "--skills", "--repo", str(repo)], capsys)[0] == 0
    target = repo / ".agents" / "skills" / "crapkit-recover" / "SKILL.md"
    older = b"# older packaged crapkit-recover skill\n"
    target.write_bytes(older)
    record_path = repo / ".agents" / "skills" / RECORD
    record = json.loads(record_path.read_text(encoding="utf-8"))
    record["crapkit-recover/SKILL.md"] = _sha256(older)
    record_path.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    code, out, err = _run(["init", "--skills", "--repo", str(repo)], capsys)

    assert code == 0, err
    assert err == ""
    assert target.read_bytes() == _skill_files()["crapkit-recover/SKILL.md"]
    assert ".agents/skills/crapkit-recover/SKILL.md" in out
    updated = json.loads(record_path.read_text(encoding="utf-8"))
    assert updated["crapkit-recover/SKILL.md"] == _sha256(_skill_files()["crapkit-recover/SKILL.md"])


def test_skills_dir_writes_inside_and_outside_repo(tmp_path, capsys):
    repo = _py_repo(tmp_path / "repo")
    outside = tmp_path / "outside-skills"

    code, out, err = _run(["init", "--skills", ".continue/skills", "--repo", str(repo)], capsys)
    assert code == 0, err
    assert ".continue/skills/crapkit/SKILL.md" in out
    assert (repo / ".continue" / "skills" / "crapkit" / "SKILL.md").read_bytes() == (
        _skill_files()["crapkit/SKILL.md"]
    )

    code, out, err = _run(["init", "--skills", str(outside), "--repo", str(repo)], capsys)
    assert code == 0, err
    assert str(outside / "crapkit" / "SKILL.md") in out
    for rel, data in _skill_files().items():
        assert (outside / rel).read_bytes() == data
    assert (outside / RECORD).is_file()


def test_repo_path_with_space_and_non_ascii_letters(tmp_path, capsys):
    repo = _py_repo(tmp_path / "mon projet caf\u00e9")
    assert _run(["init", "--repo", str(repo)], capsys)[0] == 0
    toml_before = (repo / "crapkit.toml").read_bytes()
    gitignore_before = (repo / ".gitignore").read_bytes()

    code, out, err = _run(["init", "--skills", "--repo", str(repo)], capsys)
    assert code == 0, err
    assert out.isascii()
    assert (repo / "crapkit.toml").read_bytes() == toml_before
    assert (repo / ".gitignore").read_bytes() == gitignore_before
    for rel, data in _skill_files().items():
        assert (repo / ".agents" / "skills" / rel).read_bytes() == data
    assert (repo / "AGENTS.md").is_file()
    agents_before = (repo / "AGENTS.md").read_bytes()

    code, out, err = _run(["init", "--skills", "--repo", str(repo)], capsys)
    assert code == 0, err
    assert out == "skills: nothing to do\n"
    assert (repo / "AGENTS.md").read_bytes() == agents_before


@FOLDER_MODES
def test_read_only_target_directory_exits_3_posix(tmp_path, capsys):
    repo = _py_repo(tmp_path / "repo")
    target = tmp_path / "locked-skills"
    target.mkdir()
    target.chmod(stat.S_IREAD | stat.S_IEXEC)
    try:
        code, out, err = _run(["init", "--skills", str(target), "--repo", str(repo)], capsys)
    finally:
        target.chmod(stat.S_IRWXU)

    assert code == 3
    assert out == ""
    assert str(target) in err
    assert list(target.iterdir()) == []


def test_read_only_target_directory_leaves_nothing_half_written(tmp_path, capsys, monkeypatch):
    repo = _py_repo(tmp_path / "repo")
    target = tmp_path / "locked-skills"
    target.mkdir()

    def refuse(*args, **kwargs):
        raise PermissionError("read-only directory")

    monkeypatch.setattr(admin, "_probe_writable_dir", refuse)

    code, out, err = _run(["init", "--skills", str(target), "--repo", str(repo)], capsys)

    assert code == 3
    assert out == ""
    assert str(target) in err
    assert list(target.iterdir()) == []


def test_target_that_is_a_file_or_has_directory_collision_exits_3(tmp_path, capsys):
    repo = _py_repo(tmp_path / "repo")
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("file\n", encoding="utf-8")

    code, _, err = _run(["init", "--skills", str(blocker), "--repo", str(repo)], capsys)
    assert code == 3
    assert str(blocker) in err

    skills_dir = repo / ".agents" / "skills"
    (skills_dir / "crapkit" / "SKILL.md").mkdir(parents=True)
    code, _, err = _run(["init", "--skills", "--repo", str(repo)], capsys)
    assert code == 3
    assert ".agents/skills/crapkit/SKILL.md" in err


def test_overwrite_skills_without_skills_is_refused(tmp_path, capsys):
    repo = _py_repo(tmp_path / "repo")

    code, out, err = _run(["init", "--overwrite-skills", "--repo", str(repo)], capsys)

    assert code == 3
    assert out == ""
    assert "--skills" in err
    assert not (repo / "crapkit.toml").exists()


def test_packaged_skills_load_from_importlib_resources_without_checkout(tmp_path, capsys, monkeypatch):
    import importlib.resources

    fake_pkg = tmp_path / "installed_pkg"
    shutil.copytree(PLUGIN_SKILLS, fake_pkg / "_plugin" / "skills")
    monkeypatch.setattr(importlib.resources, "files", lambda name: fake_pkg)
    monkeypatch.setattr(admin, "_checkout_skills", lambda: None)

    repo = _py_repo(tmp_path / "repo")
    code, out, err = _run(["init", "--skills", "--repo", str(repo)], capsys)

    assert code == 0, err
    assert ".agents/skills/crapkit/SKILL.md" in out
    assert (repo / ".agents" / "skills" / "crapkit" / "SKILL.md").read_bytes() == (
        _skill_files()["crapkit/SKILL.md"]
    )


def test_missing_packaged_skills_exits_3(tmp_path, capsys, monkeypatch):
    import importlib.resources

    empty_pkg = tmp_path / "empty_pkg"
    empty_pkg.mkdir()
    monkeypatch.setattr(importlib.resources, "files", lambda name: empty_pkg)
    monkeypatch.setattr(admin, "_checkout_skills", lambda: None)

    repo = _py_repo(tmp_path / "repo")
    code, _, err = _run(["init", "--skills", "--repo", str(repo)], capsys)

    assert code == 3
    assert "packaged skills" in err


def test_editable_checkout_falls_back_to_repo_plugin_skills(tmp_path, capsys, monkeypatch):
    import importlib.resources

    empty_pkg = tmp_path / "empty_pkg"
    empty_pkg.mkdir()
    checkout = tmp_path / "checkout"
    fake_admin = checkout / "src" / "crapkit" / "cli" / "admin.py"
    fake_admin.parent.mkdir(parents=True)
    fake_admin.write_text("", encoding="utf-8")
    shutil.copytree(PLUGIN_SKILLS, checkout / "plugin" / "skills")
    monkeypatch.setattr(importlib.resources, "files", lambda name: empty_pkg)
    monkeypatch.setattr(admin, "__file__", str(fake_admin))

    repo = _py_repo(tmp_path / "repo")
    code, out, err = _run(["init", "--skills", "--repo", str(repo)], capsys)

    assert code == 0, err
    assert ".agents/skills/crapkit/SKILL.md" in out
    assert (repo / ".agents" / "skills" / "crapkit" / "SKILL.md").read_bytes() == (
        _skill_files()["crapkit/SKILL.md"]
    )
    # Outside a src/ layout, _checkout_skills returns None.
    other = tmp_path / "site" / "crapkit" / "cli" / "admin.py"
    other.parent.mkdir(parents=True)
    other.write_text("", encoding="utf-8")
    monkeypatch.setattr(admin, "__file__", str(other))
    assert admin._checkout_skills() is None


def test_init_help_names_skills_flags_and_exit_codes(capsys):
    with pytest.raises(SystemExit) as stop:
        main(["init", "--help"])
    assert stop.value.code == 0
    text = " ".join(capsys.readouterr().out.split())

    assert text.isascii()
    assert "--skills [DIR]" in text
    assert ".agents/skills by default" in text
    assert "AGENTS.md" in text
    assert "--overwrite-skills" in text
    assert "exit 0" in text.lower()
    assert "exit 3" in text.lower()


def test_walkthrough_init_then_init_skills_on_demo_fixture(tmp_path, capsys):
    repo = tmp_path / "demo"
    shutil.copytree(ROOT / "tools" / "demo" / "fixture", repo)
    (repo / "AGENTS.md").write_text("# Demo repo\n\nExisting project instructions.\n", encoding="utf-8")
    git(repo, "init", "-q")
    commit_all(repo, "demo fixture")

    assert _run(["init", "--repo", str(repo)], capsys)[0] == 0
    toml_before = (repo / "crapkit.toml").read_bytes()
    gitignore_before = (repo / ".gitignore").read_bytes()

    code, out, err = _run(["init", "--skills", "--repo", str(repo)], capsys)

    assert code == 0, err
    assert (repo / "crapkit.toml").read_bytes() == toml_before
    assert (repo / ".gitignore").read_bytes() == gitignore_before
    assert sorted(p.name for p in (repo / ".agents" / "skills").iterdir() if p.is_dir()) == [
        "crapkit", "crapkit-onboard", "crapkit-recover",
    ]
    assert ".agents/skills/crapkit/SKILL.md" in out
    assert "wrote AGENTS.md" in out

    diff = git(repo, "diff", "--", "AGENTS.md")
    added = [line[1:] for line in diff.splitlines() if line.startswith("+") and not line.startswith("+++")]
    removed = [line[1:] for line in diff.splitlines() if line.startswith("-") and not line.startswith("---")]
    assert removed == []
    expected_block = agents_block.render_block(6, ".agents/skills").splitlines()
    assert added == ["", agents_block.BEGIN_MARKER, *expected_block, agents_block.END_MARKER]


def test_init_skills_reads_ceiling_from_crapkit_toml_and_updates_when_ceiling_moves(tmp_path, capsys):
    repo = _py_repo(tmp_path / "repo")
    assert _run(["init", "--repo", str(repo)], capsys)[0] == 0
    toml_path = repo / "crapkit.toml"
    toml_path.write_text(toml_path.read_text(encoding="utf-8").replace("target = 6", "target = 15", 1),
                         encoding="utf-8")

    code, out, err = _run(["init", "--skills", "--repo", str(repo)], capsys)
    assert code == 0, err
    assert "15" in (repo / "AGENTS.md").read_text(encoding="utf-8")

    toml_path.write_text(toml_path.read_text(encoding="utf-8").replace("target = 15", "target = 9", 1),
                         encoding="utf-8")
    code, out, err = _run(["init", "--skills", "--repo", str(repo)], capsys)
    assert code == 0, err
    assert "wrote AGENTS.md" in out
    assert "9" in (repo / "AGENTS.md").read_text(encoding="utf-8")


def test_edited_agents_md_between_markers_refuses_and_overwrite_replaces(tmp_path, capsys):
    repo = _py_repo(tmp_path / "repo")
    (repo / "AGENTS.md").write_text("# Header\n\nKeep me.\n", encoding="utf-8")
    assert _run(["init", "--skills", "--repo", str(repo)], capsys)[0] == 0

    agents_path = repo / "AGENTS.md"
    # Editing outside markers is never refused.
    with_footer = agents_path.read_bytes() + b"\n## Extra\nOutside edit.\n"
    agents_path.write_bytes(with_footer)
    code, out, err = _run(["init", "--skills", "--repo", str(repo)], capsys)
    assert code == 0, err
    assert out == "skills: nothing to do\n"
    assert agents_path.read_bytes() == with_footer

    # Editing inside markers is refused with exit 3 and writes nothing.
    edited = (
        f"# Header\n\nKeep me.\n\n{agents_block.BEGIN_MARKER}\ncustom edit\n"
        f"{agents_block.END_MARKER}\n\n## Extra\nOutside edit.\n"
    ).encode("utf-8")
    agents_path.write_bytes(edited)
    record_before = (repo / ".agents" / "skills" / RECORD).read_bytes()

    code, out, err = _run(["init", "--skills", "--repo", str(repo)], capsys)
    assert code == 3
    assert out == ""
    assert "AGENTS.md" in err
    assert "--overwrite-skills" in err
    assert err.isascii()
    assert agents_path.read_bytes() == edited
    assert (repo / ".agents" / "skills" / RECORD).read_bytes() == record_before

    # With --overwrite-skills, only the block is replaced and record updates.
    code, out, err = _run(["init", "--skills", "--overwrite-skills", "--repo", str(repo)], capsys)
    assert code == 0, err
    assert "wrote AGENTS.md" in out
    expected_block = agents_block.render_block(6, ".agents/skills")
    assert agents_path.read_bytes() == (
        f"# Header\n\nKeep me.\n\n{agents_block.BEGIN_MARKER}\n{expected_block}"
        f"{agents_block.END_MARKER}\n\n## Extra\nOutside edit.\n"
    ).encode("utf-8")
    record = json.loads((repo / ".agents" / "skills" / RECORD).read_text(encoding="utf-8"))
    assert record["AGENTS.md"] == agents_block.block_sha256(expected_block)


def test_init_skills_refuses_non_utf8_and_bad_markers_without_writing_skills(tmp_path, capsys):
    repo_utf = _py_repo(tmp_path / "nonutf")
    bad_bytes = b"# header \xff\xfe\n"
    (repo_utf / "AGENTS.md").write_bytes(bad_bytes)

    code, out, err = _run(["init", "--skills", "--repo", str(repo_utf)], capsys)
    assert code == 3
    assert out == ""
    assert "AGENTS.md" in err
    assert "UTF-8" in err
    assert (repo_utf / "AGENTS.md").read_bytes() == bad_bytes
    assert not (repo_utf / ".agents").exists()

    repo_mark = _py_repo(tmp_path / "badmark")
    bad_markers = f"{agents_block.END_MARKER}\nbody\n{agents_block.BEGIN_MARKER}\n".encode("utf-8")
    (repo_mark / "AGENTS.md").write_bytes(bad_markers)

    code, out, err = _run(["init", "--skills", "--repo", str(repo_mark)], capsys)
    assert code == 3
    assert out == ""
    assert "AGENTS.md" in err
    assert "1" in err and "3" in err
    assert (repo_mark / "AGENTS.md").read_bytes() == bad_markers
    assert not (repo_mark / ".agents").exists()


def test_unwritable_agents_md_leaves_no_half_written_skills(tmp_path, capsys, monkeypatch):
    repo = _py_repo(tmp_path / "repo")
    (repo / "AGENTS.md").write_text("# Team rules\n", encoding="utf-8")

    def refuse(path, *, label="AGENTS.md"):
        raise ToolError(f"cannot write {label}: read-only")

    monkeypatch.setattr(agents_block, "check_writable", refuse)

    code, out, err = _run(["init", "--skills", "--repo", str(repo)], capsys)
    assert code == 5
    assert out == ""
    assert "AGENTS.md" in err
    assert "Traceback" not in err
    assert not (repo / ".agents").exists()

    skills_dir = repo / ".agents" / "skills"
    skills_dir.mkdir(parents=True)
    code, out, err = _run(["init", "--skills", "--repo", str(repo)], capsys)
    assert code == 5
    assert out == ""
    assert "AGENTS.md" in err
    assert list(skills_dir.iterdir()) == []


@FOLDER_MODES
def test_unreadable_agents_md_exits_5_without_writing_skills_posix(tmp_path, capsys):
    repo = _py_repo(tmp_path / "repo")
    agents = repo / "AGENTS.md"
    original = b"# Team rules\n"
    agents.write_bytes(original)
    agents.chmod(0)
    try:
        code, out, err = _run(["init", "--skills", "--repo", str(repo)], capsys)
    finally:
        agents.chmod(stat.S_IRUSR | stat.S_IWUSR)

    assert code == 5
    assert out == ""
    assert "AGENTS.md" in err
    assert "Traceback" not in err
    assert err.isascii()
    assert agents.read_bytes() == original
    assert not (repo / ".agents").exists()


@FOLDER_MODES
def test_read_only_agents_md_exits_5_without_writing_skills_posix(tmp_path, capsys):
    # Pre-existing writable .agents/skills must not be half-written without .crapkit-skills.json.
    repo = _py_repo(tmp_path / "ro-file")
    skills_dir = repo / ".agents" / "skills"
    skills_dir.mkdir(parents=True)
    agents = repo / "AGENTS.md"
    original = b"# Team rules\n"
    agents.write_bytes(original)
    agents.chmod(stat.S_IREAD)
    try:
        code, out, err = _run(["init", "--skills", "--repo", str(repo)], capsys)
    finally:
        agents.chmod(stat.S_IRUSR | stat.S_IWUSR)

    assert code == 5
    assert out == ""
    assert "AGENTS.md" in err
    assert "Traceback" not in err
    assert err.isascii()
    assert agents.read_bytes() == original
    assert list(skills_dir.iterdir()) == []

    # Missing AGENTS.md inside a read-only repo root also refuses before writing skills.
    repo_dir = _py_repo(tmp_path / "ro-root")
    skills_dir2 = repo_dir / ".agents" / "skills"
    skills_dir2.mkdir(parents=True)
    repo_dir.chmod(stat.S_IREAD | stat.S_IEXEC)
    try:
        code, out, err = _run(["init", "--skills", "--repo", str(repo_dir)], capsys)
    finally:
        repo_dir.chmod(stat.S_IRWXU)

    assert code == 5
    assert out == ""
    assert "AGENTS.md" in err
    assert list(skills_dir2.iterdir()) == []

    # An already up-to-date read-only AGENTS.md succeeds with nothing to do.
    repo_ok = _py_repo(tmp_path / "ro-uptodate")
    assert _run(["init", "--skills", "--repo", str(repo_ok)], capsys)[0] == 0
    agents_ok = repo_ok / "AGENTS.md"
    agents_ok.chmod(stat.S_IREAD)
    try:
        code, out, err = _run(["init", "--skills", "--repo", str(repo_ok)], capsys)
    finally:
        agents_ok.chmod(stat.S_IRUSR | stat.S_IWUSR)

    assert code == 0, err
    assert out == "skills: nothing to do\n"


@FOLDER_MODES
def test_unreadable_skill_file_and_record_exit_5_posix(tmp_path, capsys):
    repo = _py_repo(tmp_path / "repo")
    assert _run(["init", "--skills", "--repo", str(repo)], capsys)[0] == 0
    skill = repo / ".agents" / "skills" / "crapkit" / "SKILL.md"
    skill.chmod(0)
    try:
        code, out, err = _run(["init", "--skills", "--repo", str(repo)], capsys)
    finally:
        skill.chmod(stat.S_IRUSR | stat.S_IWUSR)

    assert code == 5
    assert out == ""
    assert ".agents/skills/crapkit/SKILL.md" in err
    assert "Traceback" not in err
    assert err.isascii()

    record = repo / ".agents" / "skills" / RECORD
    record.chmod(0)
    try:
        code, out, err = _run(["init", "--skills", "--repo", str(repo)], capsys)
    finally:
        record.chmod(stat.S_IRUSR | stat.S_IWUSR)

    assert code == 5
    assert out == ""
    assert RECORD in err
    assert "Traceback" not in err
    assert err.isascii()
