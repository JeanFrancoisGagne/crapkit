"""init appends `crapkit-reasons.tsv merge=union` to .gitattributes via the
same bytes rule it uses for .gitignore.

Covers:
- `scaffold.gitattributes_update` over empty, missing, present and multi-attr texts;
- `admin._extend_gitattributes` and `admin._extend_gitignore` sharing one bytes
  helper (CRLF preservation, cp1252 comments kept byte for byte, UTF-8 BOM,
  UTF-16 untouched and named on stderr, idempotence);
- ADR 0002 ancestor walk for `.gitattributes` stopping at `.git`;
- second `crapkit init` finishing a half-done setup (the 0.8.x upgrade path);
- `git check-attr merge` answering `union` for a sidecar in a subdirectory.
"""
import codecs
from pathlib import Path

import pytest

from raw_git import checkout, commit, git, repository

from crapkit.cli import admin
from crapkit.cli.parser import main
from crapkit.scaffold import GITATTRIBUTES_LINE, gitattributes_update, has_gitattributes_line

PY = b"def classify(x):\n    return 1 if x else 0\n"
ATTR_LINE = "crapkit-reasons.tsv merge=union"


def _repo(tmp_path: Path, files: dict[bytes, bytes] | None = None,
          config: dict[str, str] | None = None) -> Path:
    root = repository(tmp_path / "repo")
    commit(root, files={b"calc/grade.py": PY, **(files or {})})
    for key, value in (config or {}).items():
        git(root, "config", key, value)
    checkout(root)
    return root


def _init(root: Path, capsys):
    code = main(["init", "--repo", str(root)])
    return code, capsys.readouterr()


# --- scaffold.gitattributes_update -------------------------------------------

@pytest.mark.parametrize("current, expected_text, expected_added", [
    ("", f"# crapkit\n{ATTR_LINE}\n", [ATTR_LINE]),
    ("*.png binary\n", f"*.png binary\n\n# crapkit\n{ATTR_LINE}\n", [ATTR_LINE]),
    ("*.png binary", f"*.png binary\n\n# crapkit\n{ATTR_LINE}\n", [ATTR_LINE]),
    ("crapkit-ratchet.tsv merge=crapkit-ratchet\n*.sh text eol=lf\n",
     f"crapkit-ratchet.tsv merge=crapkit-ratchet\n*.sh text eol=lf\n\n# crapkit\n{ATTR_LINE}\n",
     [ATTR_LINE]),
    ("# crapkit-reasons.tsv merge=union\n",
     f"# crapkit-reasons.tsv merge=union\n\n# crapkit\n{ATTR_LINE}\n",
     [ATTR_LINE]),
    (f"{ATTR_LINE}\n", f"{ATTR_LINE}\n", []),
    ("crapkit-reasons.tsv   merge=union\n", "crapkit-reasons.tsv   merge=union\n", []),
    ("crapkit-reasons.tsv text merge=union\n", "crapkit-reasons.tsv text merge=union\n", []),
], ids=[
    "empty", "without-line-lf", "without-line-no-final-nl", "other-attributes",
    "commented-out", "already-present", "extra-spaces", "with-other-attr-on-same-line",
])
def test_gitattributes_update_handles_file_texts(current, expected_text, expected_added):
    text, added = gitattributes_update(current)

    assert text == expected_text
    assert added == expected_added
    assert GITATTRIBUTES_LINE == ATTR_LINE


def test_has_gitattributes_line_distinguishes_active_and_commented():
    assert has_gitattributes_line(f"{ATTR_LINE}\n") is True
    assert has_gitattributes_line("crapkit-reasons.tsv text merge=union\n") is True
    assert has_gitattributes_line("# crapkit-reasons.tsv merge=union\n") is False
    assert has_gitattributes_line("crapkit-ratchet.tsv merge=crapkit-ratchet\n") is False


# --- shared bytes seam for both .gitignore and .gitattributes ----------------

RAW_ATTRS = [
    ("ascii-lf", b"*.png binary\n"),
    ("crlf", b"*.png binary\r\n*.sh text eol=lf\r\n"),
    ("crlf-no-final-nl", b"*.png binary\r\n*.sh text eol=lf"),
    ("cp1252-comment-lf", b"# fichiers g\xe9n\xe9r\xe9s\n*.png binary\n"),
    ("cp1252-comment-crlf", b"# fichiers g\xe9n\xe9r\xe9s\r\n*.png binary\r\n"),
    ("utf8-bom", codecs.BOM_UTF8 + b"*.png binary\n"),
]


@pytest.mark.parametrize("before", [row[1] for row in RAW_ATTRS], ids=[row[0] for row in RAW_ATTRS])
def test_extend_gitattributes_preserves_bytes_and_line_endings(tmp_path: Path, before: bytes):
    (tmp_path / ".git").mkdir()
    path = tmp_path / ".gitattributes"
    path.write_bytes(before)
    newline = b"\r\n" if b"\r\n" in before else b"\n"

    step = admin._extend_gitattributes(tmp_path)

    after = path.read_bytes()
    tail = after[len(before):]
    assert step.filename == ".gitattributes"
    assert step.added == [ATTR_LINE]
    assert step.unreadable is None
    assert after.startswith(before)
    assert tail.replace(newline, b"\n").endswith(f"# crapkit\n{ATTR_LINE}\n".encode())
    assert tail.count(b"\n") == tail.count(newline)


@pytest.mark.parametrize("before", [
    b"crapkit-reasons.tsv merge=union\n",
    b"crapkit-reasons.tsv merge=union\r\n",
    codecs.BOM_UTF8 + b"crapkit-reasons.tsv merge=union\n",
    b"# caf\xe9\ncrapkit-reasons.tsv text merge=union\n",
], ids=["lf", "crlf", "utf8-bom", "cp1252-and-other-attr"])
def test_extend_gitattributes_is_idempotent_on_present_line(tmp_path: Path, before: bytes):
    (tmp_path / ".git").mkdir()
    path = tmp_path / ".gitattributes"
    path.write_bytes(before)

    step = admin._extend_gitattributes(tmp_path)

    assert step.added == []
    assert step.unreadable is None
    assert path.read_bytes() == before


@pytest.mark.parametrize("filename, call", [
    (".gitignore", lambda r: admin._extend_gitignore(r, ())),
    (".gitattributes", lambda r: admin._extend_gitattributes(r)),
], ids=["gitignore", "gitattributes"])
def test_both_dotfiles_share_one_bytes_seam(tmp_path: Path, filename: str, call):
    """Both callers go through the same bytes rule on CRLF + cp1252 input."""
    (tmp_path / ".git").mkdir()
    before = b"# caf\xe9\r\nother\r\n"
    (tmp_path / filename).write_bytes(before)

    step = call(tmp_path)

    after = (tmp_path / filename).read_bytes()
    assert step.filename == filename
    assert step.added
    assert after.startswith(before)
    assert b"\r\n" in after[len(before):]
    assert b"\n" not in after[len(before):].replace(b"\r\n", b"")


UTF16_FILES = [
    ("*.png binary\n".encode("utf-16"), "the PowerShell 5.1 Out-File default"),
    (codecs.BOM_UTF16_BE + "*.png binary\n".encode("utf-16-be"), "big-endian"),
]


@pytest.mark.parametrize("before, cause", UTF16_FILES, ids=["utf16-le", "utf16-be"])
def test_init_leaves_utf16_gitattributes_alone_and_names_it(tmp_path: Path, capsys, before, cause):
    root = _repo(tmp_path, {b".gitattributes": before})

    code, out = _init(root, capsys)

    assert code == 0
    assert (root / ".gitattributes").read_bytes() == before
    assert (root / "crapkit.toml").is_file()
    assert (f"crapkit: left .gitattributes as it was: it is UTF-16 "
            f"(first bytes {before[:2].hex(' ')}, {cause}), which git cannot read; "
            f"save it as UTF-8 and add {ATTR_LINE}") in out.err
    assert "added to .gitattributes" not in out.out


# --- ancestor walk (ADR 0002) ------------------------------------------------

def test_nested_init_skips_gitattributes_when_ancestor_carries_the_line(tmp_path: Path):
    (tmp_path / ".git").mkdir()
    (tmp_path / ".gitattributes").write_bytes(codecs.BOM_UTF8 + f"{ATTR_LINE}\r\n".encode())
    nested = tmp_path / "web"
    nested.mkdir()

    step = admin._extend_gitattributes(nested)

    assert step.added == []
    assert step.unreadable is None
    assert not (nested / ".gitattributes").exists()


def test_nested_repo_ignores_parent_gitattributes_across_git_boundary(tmp_path: Path):
    (tmp_path / ".gitattributes").write_text(f"{ATTR_LINE}\n", encoding="utf-8")
    nested = tmp_path / "subrepo"
    (nested / ".git").mkdir(parents=True)

    step = admin._extend_gitattributes(nested)

    assert step.added == [ATTR_LINE]
    assert (nested / ".gitattributes").read_text(encoding="utf-8") == f"# crapkit\n{ATTR_LINE}\n"


def test_ancestor_without_the_line_writes_nested_gitattributes(tmp_path: Path):
    (tmp_path / ".git").mkdir()
    (tmp_path / ".gitattributes").write_text("*.png binary\n", encoding="utf-8")
    nested = tmp_path / "web"
    nested.mkdir()

    step = admin._extend_gitattributes(nested)

    assert step.added == [ATTR_LINE]
    assert (nested / ".gitattributes").read_text(encoding="utf-8") == f"# crapkit\n{ATTR_LINE}\n"


# --- fresh init, second init (upgrade path), and git check-attr oracle -------

def test_fresh_init_writes_and_prints_gitattributes_line(tmp_path: Path, capsys):
    root = _repo(tmp_path)

    code, out = _init(root, capsys)

    assert code == 0, out.err
    assert (root / ".gitattributes").read_text(encoding="utf-8") == f"# crapkit\n{ATTR_LINE}\n"
    assert f"added to .gitattributes: {ATTR_LINE}\n" in out.out


def test_second_init_adds_only_missing_gitattributes_line(tmp_path: Path, capsys):
    """Upgrade path from pre-0.9.0: crapkit.toml and .gitignore already exist,
    .gitattributes does not."""
    root = _repo(tmp_path)
    assert _init(root, capsys)[0] == 0
    toml_before = (root / "crapkit.toml").read_bytes()
    ignore_before = (root / ".gitignore").read_bytes()
    (root / ".gitattributes").unlink()

    code, out = _init(root, capsys)

    assert code == 0, out.err
    assert (root / "crapkit.toml").read_bytes() == toml_before
    assert (root / ".gitignore").read_bytes() == ignore_before
    assert (root / ".gitattributes").read_text(encoding="utf-8") == f"# crapkit\n{ATTR_LINE}\n"
    assert out.out == ("crapkit.toml was already there and init left it as it was; "
                       "it finished the step an earlier run left undone\n"
                       f"added to .gitattributes: {ATTR_LINE}\n")


def test_second_init_over_utf16_gitattributes_refuses_naming_it(tmp_path: Path, capsys):
    root = _repo(tmp_path)
    assert _init(root, capsys)[0] == 0
    before = "*.png binary\n".encode("utf-16")
    (root / ".gitattributes").write_bytes(before)

    code, out = _init(root, capsys)

    assert code == 3
    assert (root / ".gitattributes").read_bytes() == before
    assert ("crapkit: left .gitattributes as it was: it is UTF-16 "
            "(first bytes ff fe, the PowerShell 5.1 Out-File default), which git cannot read; "
            f"save it as UTF-8 and add {ATTR_LINE}\n") == out.err


def test_second_init_finishes_gitignore_and_refuses_utf16_gitattributes(tmp_path: Path, capsys):
    root = _repo(tmp_path)
    assert _init(root, capsys)[0] == 0
    (root / ".gitignore").unlink()
    before = "*.png binary\n".encode("utf-16")
    (root / ".gitattributes").write_bytes(before)

    code, out = _init(root, capsys)

    assert code == 3
    assert (root / ".gitignore").read_bytes() == b"# crapkit\n.crapkit/\n"
    assert "added to .gitignore: .crapkit/\n" in out.out
    assert "left .gitattributes as it was: it is UTF-16" in out.err


def test_git_check_attr_reports_union_for_subdirectory_ratchet_sidecar(tmp_path: Path, capsys):
    """A configured ratchet_file in a subdirectory places crapkit-reasons.tsv
    beside it; the unanchored line in root .gitattributes matches it."""
    root = _repo(tmp_path)
    assert _init(root, capsys)[0] == 0

    for rel in ("crapkit-reasons.tsv", "debt/crapkit-reasons.tsv", "a/b/crapkit-reasons.tsv"):
        out = git(root, "check-attr", "merge", "--", rel).decode("utf-8").strip()
        assert out.endswith(": merge: union"), out
