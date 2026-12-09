"""CRAPKIT_OVERRIDE_REASON passes a marked refusal and keeps the mark.

hook-precommit in process over a small repo. A marked function whose staged
ccn passed its mark is refused; with a reason set the commit is granted
through the full audit (alert, store, marks file), the mark keeps its value
byte for byte, and the marks file is staged only when the grant wrote it. The
next verify still reports the rise as a ratchet regression: a mark only falls.
"""
from __future__ import annotations

import functools
import hashlib
import json
import os
import sqlite3
import stat

from cli_inproc_repo import add_knotty, commit_all, git, repo, seed_artifacts, template_repo  # noqa: F401

import pytest

from crapkit import gate
from crapkit.analyze import ANALYSIS_VERSIONS
from crapkit.cli import main, verifying
from lizard import version as LIZARD_VERSION
from crapkit.ratchetfile import RatchetFile
from crapkit.store import SnapshotStore

MARKS = "crapkit-ratchet.tsv"
REASON = "hotfix 412, decompose in the follow-up"
KNOTTY = "knotty ( n )"
LAST_IF = "  if (n > 7) { return 7; }\n"
ONE_MORE_IF = LAST_IF + "  if (n > 8) { return 8; }\n"
RISE_HEAD = "crapkit gate: 1 staged function(s) rose past their ratchet mark:"
RISE_FIX = "bring each one's ccn back to its mark or under it (a mark only falls, so no commit raises it)."
GRANTED = f"crapkit: override granted with full audit ({REASON})."
KEPT = "crapkit: 1 ratchet mark kept as it was (a mark only falls): {path} {name} {mark}"
CC_ONLY_SCOPE = """
[[scope]]
name = "cc"
paths = ["cc"]
languages = ["typescript"]
coverage_optional = true
"""
UNREAD_TS = "export const handlers = {\n  pick: (x: number) => x,\n};\n".encode("utf-16-le")
ENCODINGS = {
    "utf-8": lambda text: text.encode("utf-8"),
    "utf-16-le-bom": lambda text: b"\xff\xfe" + text.encode("utf-16-le"),
    "crlf": lambda text: text.replace("\n", "\r\n").encode("utf-8"),
}


def run(argv, repo, capsys) -> tuple[int, str, str]:
    code = main([*argv, "--repo", str(repo)])
    out = capsys.readouterr()
    return code, out.out, out.err


def marks_text(*rows: tuple[str, str, str]) -> str:
    """The marks file as crapkit writes it: stamp, key format, header, rows sorted."""
    lines = [f"# crapkit-analysis={ANALYSIS_VERSIONS['typescript']} lizard={LIZARD_VERSION}",
             "# crapkit-keys=1", "path\tlong_name\tcrap"]
    return "\n".join(lines + ["\t".join(row) for row in sorted(rows)]) + "\n"


def legacy_marks_text(*rows: tuple[str, str, str]) -> str:
    """A marks file a release before 0.8.1 wrote, then edited by hand: no
    key-format line, and each mark as typed (7.5, not 7.5000)."""
    lines = [f"# crapkit-analysis={ANALYSIS_VERSIONS['typescript']} lizard={LIZARD_VERSION}",
             "path\tlong_name\tcrap"]
    return "\n".join(lines + ["\t".join(row) for row in rows]) + "\n"


def committed(repo, *rows: tuple[str, str, str], encode=ENCODINGS["utf-8"], render=marks_text) -> bytes:
    """Commit the tree with `rows` as its marks file; return the file's bytes."""
    data = encode(render(*rows))
    (repo / MARKS).write_bytes(data)
    commit_all(repo, "marks")
    return data


def grow(repo, rel: str = "src/app.ts", twin: int = 1) -> int:
    """Stage one more branch in the `twin`th knotty of `rel`; return its first line."""
    path = repo / rel
    text = path.read_bytes().decode("utf-8")
    at = [i for i in range(len(text)) if text.startswith(LAST_IF, i)][twin - 1]
    path.write_bytes((text[:at] + ONE_MORE_IF + text[at + len(LAST_IF):]).encode("utf-8"))
    git(repo, "add", rel)
    starts = [n for n, line in enumerate(text.splitlines(), 1) if line.startswith("export function knotty")]
    return starts[twin - 1]


def add_scope_and_knotty(repo, source: str) -> None:
    """The cc-only scope in crapkit.toml, and a ccn-8 knotty in `source`."""
    with open(repo / "crapkit.toml", "a", encoding="utf-8", newline="\n") as fh:
        fh.write(CC_ONLY_SCOPE)
    (repo / source).parent.mkdir(exist_ok=True)
    add_knotty(repo, source)


def staged_names(repo) -> list[str]:
    return git(repo, "diff", "--cached", "--name-only").splitlines()


def runs_and_overrides(repo) -> list[tuple[str, list]]:
    """Each stored run's kind with its override rows; [] when no store exists."""
    path = repo / ".crapkit" / "crap.sqlite"
    if not path.exists():
        return []
    store = SnapshotStore(path)
    try:
        return [(run["kind"], store.read_overrides(run["id"])) for run in store.list_runs()]
    finally:
        store._conn.close()


def alerts(repo) -> list[str]:
    log = repo / "alerts.log"
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


def clear_lines(capsys) -> list[str]:
    """The two clear-the-reason lines, as the receipt prints them on this platform."""
    verifying._print_clear_the_reason()
    return capsys.readouterr().out.splitlines()


@pytest.fixture()
def marked(repo, monkeypatch):
    """knotty (ccn 8) committed under the mark 7.3333, the reason set."""
    add_knotty(repo)
    monkeypatch.setenv("CRAPKIT_OVERRIDE_REASON", REASON)
    monkeypatch.delenv("GIT_INDEX_FILE", raising=False)
    return repo


# --- the grant ---------------------------------------------------------------------









# --- variations ----------------------------------------------------------------------

def assert_nothing_granted(repo, before: bytes) -> None:
    """No alert line, no stored run, the marks file untouched and not staged."""
    assert alerts(repo) == []
    assert runs_and_overrides(repo) == []
    assert (repo / MARKS).read_bytes() == before
    assert MARKS not in staged_names(repo)












FORMATS = {"current": (marks_text, "7.3333"), "pre-0.8.1": (legacy_marks_text, "7.5")}


def as_committed(repo, render, mark: str) -> bytes:
    """The marks committed, nothing left beside the index."""
    return committed(repo, ("src/app.ts", KNOTTY, mark), render=render)


def edited_beside_the_index(repo, render, mark: str) -> bytes:
    """The marks committed, then one more row written and left unstaged."""
    committed(repo, ("src/app.ts", KNOTTY, mark), render=render)
    data = render(("src/app.ts", KNOTTY, mark), ("src/app.ts", "dispatch ( kind )", "56.0000")).encode("utf-8")
    (repo / MARKS).write_bytes(data)
    return data


def never_tracked(repo, render, mark: str) -> bytes:
    """knotty committed with no marks file, then a marks file git never tracked."""
    commit_all(repo, "knotty")
    data = render(("src/app.ts", KNOTTY, mark)).encode("utf-8")
    (repo / MARKS).write_bytes(data)
    return data








# --- a store the grant cannot write -------------------------------------------------

STORE = ".crapkit/crap.sqlite"


def read_only(repo, monkeypatch) -> None:
    # On Windows os.chmod sets the file's read-only attribute, on POSIX its mode.
    stored(repo).chmod(stat.S_IREAD)


def cut_short(repo, monkeypatch) -> None:
    path = stored(repo)
    path.write_bytes(path.read_bytes()[:3000])


def not_sqlite(repo, monkeypatch) -> None:
    stored(repo).write_bytes(b"x" * 8192)


def read_only_folder(repo, monkeypatch) -> None:
    """A .crapkit folder that holds no store and takes no new file."""
    (repo / ".crapkit").mkdir()
    (repo / ".crapkit").chmod(stat.S_IREAD | stat.S_IEXEC)


def read_only_root(repo, monkeypatch) -> None:
    """A root that holds no .crapkit folder and takes no new one."""
    repo.chmod(stat.S_IREAD | stat.S_IEXEC)


def perm_refused(repo, monkeypatch) -> None:
    """SQLITE_PERM comes from a lock call the OS refused with EPERM, which no
    test can set up, so SQLite's open raises it here as SQLite would."""
    def refuse(*args, **kwargs):
        exc = sqlite3.OperationalError("access permission denied")
        exc.sqlite_errorcode = sqlite3.SQLITE_PERM
        raise exc

    monkeypatch.setattr(sqlite3, "connect", refuse)


def writable_again(repo) -> None:
    """Undo a spoil's modes, so the asserts and the temp folder's removal can write."""
    for path in (repo, repo / ".crapkit", repo / STORE):
        if path.exists():
            path.chmod(stat.S_IRWXU if path.is_dir() else stat.S_IREAD | stat.S_IWRITE)


def stored(repo):
    """A store holding one run, as any earlier command leaves one."""
    path = repo / STORE
    path.parent.mkdir(exist_ok=True)
    store = SnapshotStore(path)
    store.write_run(commit="0" * 40, tool_versions={}, rows=[], kind="hook")
    store.close()
    return path


def mixed_grant(repo) -> bytes:
    """A marked rise beside a new breach, staged: a grant would add a mark and
    stage the marks file. Returns the marks file's bytes."""
    before = committed(repo, ("src/app.ts", KNOTTY, "7.3333"))
    grow(repo)
    add_scope_and_knotty(repo, "src/fresh.ts")
    git(repo, "add", "crapkit.toml", "src/fresh.ts")
    return before


def assert_no_part_granted(repo, before: bytes) -> None:
    """No alert line, the marks file unwritten and unstaged."""
    assert alerts(repo) == []
    assert (repo / MARKS).read_bytes() == before
    assert MARKS not in staged_names(repo)


ROOT_WRITES = pytest.mark.skipif(os.name != "nt" and os.geteuid() == 0,
                                 reason="root on POSIX writes a file whose mode refuses writes")
FOLDER_MODES = pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0,
                                  reason="only a POSIX folder's mode refuses a new entry, and not to root")
STORE_FIX = "the override records its audit there, so nothing was granted; {fix}, then commit again"
WRITABLE = "make the store and its folder writable"
RESTORE = "restore it from a backup, or move it aside so the next run starts a new one"





