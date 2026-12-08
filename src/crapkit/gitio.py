"""Git shell layer: the tracked-file universe and the current commit.

The bytes a path held at a revision come from one read, `blobs_at`: one
`git cat-file --batch` for any number of paths, None where the revision
holds no blob there. `blob_at` answers one path through it.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import NamedTuple

from .diffparse import changed_ranges, rendered_ranges, text_line_ranges, utf16_line_spans
from .errors import GitError, ToolError
from .gitpaths import StatusRecord, nul_paths, porcelain_records, readable, split_record
from .programs import require
from .repotext import escaped, lenient, lenient_lines, utf16_marked

_OBJECT_NAME = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
_LOG_HEADER = re.compile(rb"^\0(-?\d+) ([0-9a-f]+)\n", re.MULTILINE)
_RAW_LINE = re.compile(rb"^(:+)([^\t\n]*)\t", re.MULTILINE)
_UNSHOWN = ""  # the after side of a commit `git log --raw` lists with no line
_NO_FILE = {"0" * 40, "0" * 64}  # the side of a commit that added or deleted the file
_LINE_LOG_HEADER = re.compile(rb"^\0([0-9a-f]{40}|[0-9a-f]{64})$", re.MULTILINE)
_MESSAGE_FORMAT = "--format=%h%x00%ad%x00%s%x00%b"

# Every path this module hands out is joined against root-relative rows, because
# `git ls-files` answers relative to the cwd. Diffs do not: git names their files
# relative to the repo TOP, so under a root one directory down (a monorepo
# member, a project nested in a worktree) `app/core/x.py` met rows saying
# `core/x.py` and every join missed — the commit gate passed a ccn 12 function,
# lane reuse read a changed scope as unchanged. One config flag on the process
# covers every diff command here, so a reader added later is right by default.
#
# core.quotePath answers the same question about spelling. On by default, it
# prints a path holding any byte over 0x7f as C-quoted octal text
# (`"src/b\303\252ta.py"`), which no `ls-files -z` row equals, so a dirty
# non-ASCII file fell out of every set built by intersecting the two: lane reuse
# republished a stale score and its scope read as unchanged. Off, status_names,
# diff_names_since, unstaged_paths, the churn window's log (churn_log, through
# _git_lines) and the `diff -U0` headers all spell the path the way ls-files
# does. git still quotes a path holding a double-quote or a control character
# whatever this says, which is why gitpaths.unquote_path stays for
# line-oriented history and diff headers.
#
# i18n.logOutputEncoding answers the same question about free text. A repo that
# sets i18n.commitEncoding or i18n.logOutputEncoding had its UTF-8 author names
# and subjects re-encoded into that encoding on the way out, so `José` reached
# the churn window as `Jos\xe9`. Pinned to UTF-8, git prints what a commit
# stored and re-encodes only a commit whose header names another encoding. A
# commit with no header that holds bytes that are not UTF-8 still comes out as
# written, and the readers below take those through repotext.lenient.
#
# diff.autoRefreshIndex answers whether a file changed at all. On by default,
# a worktree `git diff --name-only` checks each stat-dirty file's content
# through the repo's filters and drops the ones that still match. Off, it names
# every file whose mtime moved, so a `touch` read as an edit: lane staleness
# said "1 file(s) in its scopes changed", reuse refused a clean tree and verify
# counted the file dirty. On, a CRLF checkout under core.autocrlf=true still
# matches its LF blob, which a raw-bytes comparison would not.
#
# The three log settings hold every history read to git's own defaults.
# log.showSignature=true prints each signed commit's verification ahead of its
# record: explain --history read it as part of the commit's name, the churn
# window as a changed path, and the ratchet history as patch text. Off, a walk
# also runs no gpg or ssh-keygen per signed commit. log.follow=true follows a
# lone path across a rename, and git's --follow drops commits under --reverse,
# which the ratchet history reads with. log.showRoot=false prints no diff for
# the root commit, so its files got no churn from it and its ratchet marks
# never entered the report.
_RELATIVE = ("-c", "diff.relative=true", "-c", "core.quotePath=false",
             "-c", "i18n.logOutputEncoding=UTF-8",
             "-c", "diff.autoRefreshIndex=true",
             "-c", "log.showSignature=false", "-c", "log.follow=false", "-c", "log.showRoot=true")
# Parsed patches are a protocol, independent of display settings and converters.
_PATCH = ("-U0", "--no-renames", "--no-color", "--src-prefix=a/", "--dst-prefix=b/",
          "--no-ext-diff", "--no-textconv", "--inter-hunk-context=0",
          "--output-indicator-new=+", "--output-indicator-old=-", "--output-indicator-context= ")


# git translates the prefix that marks a failed step: under a French locale
# `error:` prints as `erreur :`. The merge-base reads tell a failed read from a
# plain "no" by that prefix, so they run with git's messages untranslated.
UNTRANSLATED = (("LC_ALL", "C"), ("LANGUAGE", "C"))


def _environment(*pinned: tuple[str, str]) -> dict[str, str]:
    """GIT_DIFF_OPTS overrides even explicit -U0; it is display state.
    `pinned` holds variables one read sets, such as UNTRANSLATED.

    GIT_OPTIONAL_LOCKS=0 is git's own spelling of `--no-optional-locks`, set on
    every process here because crapkit never wants an index write it did not
    ask for: `git status` and the other commands that honor it compare a
    stat-dirty file's content without writing the refreshed entry back to
    .git/index. On Windows that write-back made a sibling read that opened the
    index at the same moment fail with `index file open failed: Permission
    denied`. `git diff` (2.43) writes it back whatever this says, which is why
    the uncommitted set comes from `git status` (STATUS) and every patch read
    turns the stat refresh off (_PATCH_READ). A command that must lock the index
    (`add`, a worktree checkout) takes that lock anyway. The environment rather
    than the flag, so the subcommand stays the first word after the `-c` pairs.
    """
    environment = dict(os.environ)
    environment.pop("GIT_DIFF_OPTS", None)
    environment["GIT_OPTIONAL_LOCKS"] = "0"
    environment.update(pinned)
    return environment


def _git(root: Path, *args: str) -> str:
    return _run(root, (*_RELATIVE, *args), args)


def _git_unflagged(root: Path, *args: str) -> str:
    """A spawn carrying none of the -c flags this module injects.

    For the one read whose subject IS git's configuration: command-line config
    is config, so `-c diff.relative=true` came back out of `config --get
    diff.relative` as this repo's own setting.
    """
    return _run(root, args, args)


def _start_failure(error: FileNotFoundError, argv) -> GitError:
    """What a git start that raised FileNotFoundError says. Windows raises it
    with winerror 206 for a command line past 32,767 characters, which is no
    missing git: that one names the paths it carried after `--`."""
    if getattr(error, "winerror", None) != 206:
        return GitError("git executable not found")
    paths = argv[argv.index("--") + 1:] if "--" in argv else ()
    return GitError(f"git command line too long: {len(paths)} paths")


# Every git process here starts the file programs.require finds on PATH's
# absolute entries, never a `git.exe` the working directory holds, which Windows
# searches first for a bare name. subprocess takes it as `executable`, so argv[0]
# stays `git`; run_owned takes it as argv[0], since its POSIX launcher execs
# argv[0] itself. No git on any absolute entry raises FileNotFoundError, which
# each start names `git executable not found`, as it named a missing bare `git`
# (_start_failure).
def _spawn(root: Path, argv: tuple[str, ...], *, binary: bool = False,
           pinned: tuple[tuple[str, str], ...] = ()) -> subprocess.CompletedProcess:
    """One git process run to completion, whatever it exits with.

    Read as bytes and decoded here, never by subprocess: a text-mode read
    decodes in a reader thread on Windows, where a byte that is not UTF-8 killed
    the thread and handed the caller None for stdout. Text mode is for answers
    that are object names, words or filesystem paths (`rev-parse`, `config`):
    stdout keeps each byte that is not UTF-8 as the lone surrogate Python gives
    an OS path, so a directory named in Latin-1 on Linux still opens. stderr is
    only ever quoted in a message, so it reads through repotext.lenient."""
    try:
        res = subprocess.run(["git", *argv], executable=require("git"), cwd=root,
                             env=_environment(*pinned), capture_output=True)
    except FileNotFoundError as exc:
        raise _start_failure(exc, argv) from exc
    if binary:
        return res
    return subprocess.CompletedProcess(res.args, res.returncode,
                                       escaped(res.stdout), lenient(res.stderr))


def _run(root: Path, argv: tuple[str, ...], named: tuple[str, ...], *, binary: bool = False, pinned=()):
    """`named` is what the error says ran — the injected flags are crapkit's
    business, not the caller's. A binary read answers stdout as bytes, and the
    caller decides what they are."""
    res = _spawn(root, argv, binary=binary, pinned=pinned)
    if res.returncode != 0:
        error = lenient(res.stderr) if binary else res.stderr
        raise _failure(root, named, res.returncode, error)
    return res.stdout


def _git_text(root: Path, *args: str) -> str:
    """Free text as a commit or a blob stored it: author names, messages, patch
    lines. git re-encodes none of it for a commit with no encoding header, so
    bytes that are not UTF-8 read as U+FFFD instead of ending the command.
    Paths are not free text: _git_paths reads them. Read binary, so git's own
    line framing reaches the caller unconverted."""
    return lenient(_git_bytes(root, *args))


def _git_bytes(root: Path, *args: str) -> bytes:
    return _run(root, (*_RELATIVE, *args), args, binary=True)


_NOT_A_REPOSITORY = ("{root} is not a git repository, and no directory above it is one: crapkit "
                     "reads the files it scores and the commit it measures from git, so run it "
                     "inside a checkout, or run git init, git add and git commit here first")
_NO_COMMIT = ("the git repository at {root} has no commit yet: crapkit measures a commit, so "
              "make the first one (git add, then git commit) and run it again")


def _failure(root: Path, named: tuple[str, ...], returncode: int, reason: str) -> GitError:
    """What a failed git command tells the user: what the repository lacks when
    that is why it failed, else the command and git's own reason."""
    return GitError(_gap_behind(root, returncode)
                    or f"git {' '.join(named)} failed in {root}: {reason.strip()}")


def _gap_behind(root: Path, returncode: int) -> str | None:
    """The repository state behind a git exit, asked only when git died.

    128 is git's fatal exit and 129 its usage error, and a repository git cannot
    use ends every command in one of them: outside a repository `git diff`
    falls back to `--no-index` and prints 129 lines of usage for `--cached`.
    Exit 1 is an answer, such as `config --get` on an unset key or
    `--is-ancestor` saying no, so it costs no probe.
    """
    return _repository_gap(root) if returncode >= 128 else None


def _repository_gap(root: Path) -> str | None:
    """What stops git from answering anything in `root`, or None when nothing does.

    One `rev-parse --verify --quiet HEAD` tells the states apart: 0 is a
    repository with a commit, 1 a repository with no commit yet, and 128 a
    directory git opens no repository in. There a `.git` on the walk up means
    git found one and refused it, the `safe.directory` ownership check among
    others, and git's own message names the fix. Read as bytes: that message
    is in git's locale, and a failure path must not fail on its decoding.
    """
    probe = _spawn(root, ("rev-parse", "--verify", "--quiet", "HEAD"), binary=True)
    if probe.returncode == 0:
        return None
    if probe.returncode == 1:
        return _NO_COMMIT.format(root=root)
    if _git_dir(root) is None:
        return _NOT_A_REPOSITORY.format(root=root)
    reason = lenient(probe.stderr).strip()
    return f"git cannot open the repository at {root}: {reason}"


def _git_paths(root: Path, *args: str) -> list[str]:
    """NUL path records, each name that is not UTF-8 in its surrogateescape
    spelling (gitpaths.nul_paths): the caller decides what such a name means."""
    return nul_paths(_git_bytes(root, *args))


def _git_lines(root: Path, *args: str) -> Iterator[str]:
    """Same contract as _git, streamed: the caller sees one line at a time.

    A failing command yields nothing and raises at the end of iteration, so the
    consumer never mistakes an empty stream for an empty history.

    Undecodable bytes read as U+FFFD. git prints an author name as the commit
    stored it unless the commit names its encoding, so one commit written in
    Latin-1 inside the churn window stopped every command that reads churn with
    a UnicodeDecodeError. The laid-down copy of the log decodes the same way, so
    a walk and a read of the copy hand out the same lines.

    Lines end at LF alone, as they do in that copy. Universal newlines also
    ended one at a CR inside an author name, which cut the header off its dates.
    """
    try:
        proc = subprocess.Popen(["git", *_RELATIVE, *args], executable=require("git"), cwd=root,
                                env=_environment(), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except FileNotFoundError as exc:
        raise _start_failure(exc, args) from exc
    with proc:
        yield from lenient_lines(proc.stdout)
        stderr = lenient(proc.stderr.read())
    if proc.returncode != 0:
        raise _failure(root, args, proc.returncode, stderr)


def stage_path(root: Path, rel_path: str) -> None:
    """git add one path — the hook override's ratchet debt must land IN the commit."""
    _git(root, "add", "--", rel_path)


def ls_files(root: Path) -> list[str]:
    return _git_paths(root, "ls-files", "-z")


def staged_names(root: Path) -> list[str]:
    """The paths the index changes against HEAD, relative to `root`."""
    return _diff_names(root, "--cached")


def tracked_configs(root: Path) -> list[str]:
    """Every crapkit.toml the checkout around `root` tracks or has staged, spelled
    from `root` (`../api/crapkit.toml`); [] outside a repository."""
    if not root.is_dir():
        return []
    res = _spawn(root, ("ls-files", "-z", "--", ":(top,glob)**/crapkit.toml"))
    return _nul_records(res.stdout) if res.returncode == 0 else []


def _nul_records(out: str) -> list[str]:
    return [record for record in out.split("\0") if record]


def tracked_named(root: Path, name: str) -> list[str]:
    """Every tracked file called `name` at or below root, root-relative. It
    reads the index alone, so it costs no walk of the working tree."""
    return _git_paths(root, "ls-files", "-z", "--", f":(glob)**/{name}")


def untracked_files(root: Path) -> list[str]:
    """Paths `git add` would pick up: untracked and not ignored.

    git applies the ignore rules, so a build directory never reads as source
    somebody forgot to add.
    """
    return _git_paths(root, "ls-files", "--others", "--exclude-standard", "-z")


def config_value(root: Path, key: str) -> str:
    """One `git config` value, or "" when it is unset.

    `git config --get` exits 1 on an unset key, which is an answer rather than a
    failure — every caller here asks about a setting the repo need not have.

    Unflagged, because this reads configuration and `-c diff.relative=true` is
    configuration: through _git, a repo that never set diff.relative answered
    `true` and one that set it to `false` answered `true` as well.
    """
    try:
        return _git_unflagged(root, "config", "--get", key).strip()
    except GitError:
        return ""


def index_modes(root: Path, pathspec: str) -> dict[str, str]:
    """path -> index mode for everything git tracks under `pathspec`.

    `git ls-files -s` is the only place the executable bit is readable on
    Windows, where the filesystem has no such bit and the working copy always
    looks 0644.
    """
    modes = {}
    for record in _git_bytes(root, "ls-files", "-s", "-z", "--", pathspec).split(b"\0"):
        meta, path = split_record(record, 1)
        if path and readable(path):  # git runs hooks by ASCII names; no other name is one
            modes[path] = meta.split(" ", 1)[0]
    return modes


def staged_diff(root: Path) -> str:
    # --no-renames: a renamed file becomes delete+add, so a rename stays a
    # touched file and its functions still face the gate (and the old ratchet
    # entry's drop is matched by fresh gating at the new path).
    return _read_source_patch(root, "--cached")


def unstaged_paths(root: Path) -> set[str]:
    """Tracked files whose working-tree content differs from the index: the
    status records whose second letter is set and is not `?`, untracked.

    git decides it, through its own filters. Comparing a staged blob to the
    file's raw bytes reads every file as different under `core.autocrlf=true`,
    git-for-windows' installer default, because the blob holds LF and the
    checkout holds CRLF by design.
    """
    return _unstaged(_status(root))


# --ignore-submodules=none: a `.gitmodules` entry with `ignore = dirty` hides
# an edit inside the submodule from a plain `git diff`, and lane reuse then
# republished a lane whose tests read that submodule.
_NAME_DIFF = ("diff", "--name-only", "--no-renames", "--ignore-submodules=none", "-z")


def _diff_names(root: Path, *args: str) -> list[str]:
    """One `git diff --name-only` answer with exact root-relative paths."""
    return _git_paths(root, *_NAME_DIFF, *args)


def diff_since(root: Path, commit: str) -> str:
    return _read_source_patch(root, commit)


def diff_names_since(root: Path, commit: str) -> list[str]:
    """Files with committed changes between a commit and HEAD."""
    return _diff_names(root, commit, "HEAD")


def _rename_pairs(fields: list[str]) -> dict[str, str]:
    """Walk `--name-status -z` records: a status field, then one path — two for R and C.

    Consuming one path per record would read a rename's destination as the next
    record's status and shift every entry after it.
    """
    pairs: dict[str, str] = {}
    i = 0
    while i < len(fields) and fields[i]:
        status = fields[i]
        paths = 2 if status[0] in ("R", "C") else 1
        if status[0] == "R":
            pairs[fields[i + 1]] = fields[i + 2]
        i += 1 + paths
    return pairs


def renamed_paths(root: Path, since: str, *, similarity: int = 50) -> dict[str, str]:
    """old path -> new path for files git reads as renamed between `since` and HEAD.

    Tree-to-tree, not a walk of history: a rename here is content similarity
    between the two endpoints, so widening the window costs nothing extra and
    cannot invent a pairing git does not already see. Copies are excluded — the
    source still exists, so nothing about it moved. Under diff.relative git
    reports a rename that crosses INTO the crapkit root from above as an `A`,
    so only renames wholly inside the root pair up here; a mark on a file moved
    in from above the root reads as new.
    """
    fields = nul_paths(_git_bytes(root, "diff", "--name-status", f"-M{similarity}", "-z", since, "HEAD"))
    # A name that is not UTF-8 keys no mark, so a rename to or from one pairs with nothing.
    return {old: new for old, new in _rename_pairs(fields).items() if readable(old) and readable(new)}


def status_names(root: Path) -> list[str]:
    """Files with uncommitted changes under `root`: staged, unstaged, or never added.

    Untracked files are in the set because lane reuse reads it: a test file that
    exists and git has never seen still makes that lane's coverage stale. The
    dirty-file set verify builds from this only ever meets tracked rows, so the
    wider answer cannot relabel a finding there. So are the edits git status
    never compares (`hidden_edits`).
    """
    return sorted({*(path for _, path in _status(root)), *hidden_edits(root)})


# Which files changed is `git status`'s question. A worktree `git diff` answers
# it from the index's stat cache: with diff.autoRefreshIndex off it named every
# file whose mtime moved, so a `touch` or a copied checkout read as an edit, and
# with it on it compares the content and then writes the refreshed index over
# .git/index, whatever GIT_OPTIONAL_LOCKS says. crapkit starts its lane reads at
# once, and on Windows a read that opened the index during that rename failed
# with "index file open failed: Permission denied". `git --no-optional-locks
# status` compares content whatever diff.autoRefreshIndex says and writes
# nothing. -uall names each untracked file, as `ls-files --others` does, and
# --no-renames keeps one path per record.
STATUS = ("--no-optional-locks", "status", "--porcelain", "-z", "-uall", "--no-renames",
          "--ignore-submodules=none")
# porcelain names every path from the repo top, whatever the cwd and
# status.relativePaths say; this read answers the part of each name above the root.
SHOW_PREFIX = ("rev-parse", "--show-prefix")


def status_records(out: str, prefix: str) -> list[tuple[str, str]]:
    """(the two status letters, the path from the root) for each `XY path`
    record of `git status --porcelain -z` run under a root whose `rev-parse
    --show-prefix` answer is `prefix`. The status pathspec keeps every record
    under that prefix."""
    cut = 3 + len(prefix.removesuffix("\n"))
    return [(record[:2], record[cut:]) for record in out.split("\0") if record]


def status_entries(root: Path) -> list[StatusRecord]:
    """Each changed or untracked file in the checkout around `root`: its two
    status letters and its path from the worktree top, whatever directory
    `root` is. -uall names each file of a new directory, and a rename or copy
    is one record naming the new path (gitpaths.porcelain_records). A failed
    read raises GitError rather than answering an empty list."""
    return porcelain_records(_git_bytes(root, "--no-optional-locks", "status", "--porcelain", "-z", "-uall"))


def is_tracked(root: Path, path: str) -> bool:
    """Whether the index lists `path`, one literal name relative to `root`:
    `src/[ab]/mod.py` never matches a tracked `src/a/mod.py`. A failed read
    raises GitError rather than answering False."""
    return bool(_git_bytes(root, "--literal-pathspecs", "ls-files", "-z", "--", path))


def _status(root: Path, paths: tuple[str, ...] = ()) -> list[tuple[str, str]]:
    """The status records under `paths` (the root when none), each path named
    from the root and each name that is not UTF-8 in its surrogateescape
    spelling (gitpaths.repo_path), once `compared` has read their content."""
    out = _git_bytes(root, "--literal-pathspecs", *STATUS, "--", *(paths or (".",)))
    return compared(root, status_records(escaped(out), _show_prefix(root)))


def compared(root: Path, records: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """The status records once each file status calls modified in the
    worktree has been hashed through the repo's filters.

    status compares a stat-dirty file's content only while its size matches
    the index, and calls a file whose size moved modified without reading it.
    CRLF bytes written over an LF blob under core.autocrlf=input are such a
    file, and `git add` stores them as the same blob: lane reuse reran the
    lane, verify called the finding dirty and the hook asked for a re-stage.
    A file whose bytes hash to the index's blob loses its worktree letter,
    and a record left with no letter is dropped."""
    same = _index_bytes(root, records)
    settled = [_settled(record, same) for record in records]
    return [record for record in settled if record[0] != "  "]


def _settled(record: tuple[str, str], same: set[str]) -> tuple[str, str]:
    """The record without its worktree letter when its file is in `same`."""
    letters, path = record
    return (letters[0] + " ", path) if path in same else record


def _index_bytes(root: Path, records: list[tuple[str, str]]) -> set[str]:
    """The regular files status calls modified in the worktree whose bytes on
    disk hash to the blob the index holds. A symlink or a submodule keeps
    git's answer."""
    files = [path for letters, path in records if letters[1] == "M" and _regular(root / path)]
    return set(files) - set(_moved(root, files))


def _regular(path: Path) -> bool:
    return path.is_file() and not path.is_symlink()


def _unstaged(records: list[tuple[str, str]]) -> set[str]:
    """The records whose second letter is set and is not `?`, untracked."""
    return {path for letters, path in records if letters[1] not in " ?"}


def hidden_edits(root: Path, *paths: str) -> list[str]:
    """Tracked files flagged skip-worktree or assume-unchanged whose bytes on
    disk hold other content than the index, under `paths` (all when none).

    `git diff` and `git status` never compare such a file, so an edit to one
    was invisible: lane reuse republished coverage its tests no longer earn,
    verify called the finding committed, and `mutate` judged every mutant with
    the index's copy of the test. A flagged file that is not on disk (outside a
    sparse checkout's cone) is not an edit. git hashes the disk bytes through
    the repo's filters, so a CRLF checkout still matches its LF blob.
    """
    return flagged_edits(root, _git_paths(root, "--literal-pathspecs", *FLAGS, "--", *paths))


# `ls-files -v` tags a skip-worktree file `S` and an assume-unchanged one in
# lowercase.
FLAGS = ("ls-files", "-v", "-z")


def flagged_edits(root: Path, records: list[str]) -> list[str]:
    """The files among `ls-files -v` records (FLAGS) that are flagged, on disk,
    and hold other content than the index: hidden_edits once the listing is
    read, for a caller that started it beside its other reads."""
    return _moved(root, _on_disk(root, _flagged(records)))


def _moved(root: Path, paths: list[str]) -> list[str]:
    """The files among `paths` whose bytes on disk, hashed through the repo's
    filters (worktree_blobs), are not the blob the index holds."""
    if not paths:
        return []
    index = index_blobs(root, paths)
    return [path for path, blob in worktree_blobs(root, paths).items() if blob != index.get(path)]


def worktree_changes(root: Path, paths: tuple[str, ...] = ()) -> list[str]:
    """Tracked files under `paths` (all when none) whose content on disk differs
    from the index: the unstaged status records, which git decides by content
    through the repo's filters and without writing .git/index (STATUS), plus
    the flagged files it never compares (`hidden_edits`). A deleted file is in
    it, and so is a submodule whose checkout moved or holds an edit."""
    return sorted({*_unstaged(_status(root, tuple(paths))), *hidden_edits(root, *paths)})


def _on_disk(root: Path, paths: list[str]) -> list[str]:
    """The files present in the checkout."""
    return [path for path in paths if (root / path).is_file()]


def _flagged(records: list[str]) -> list[str]:
    """The paths of the flagged records."""
    return [record[2:] for record in records if record[:1] == "S" or record[:1].islower()]


def index_blobs(root: Path, paths=()) -> dict[str, str]:
    """path -> the object id the index holds for each tracked path under `paths`
    (all when none), from `mode id stage<TAB>path` records: a blob id for a
    file, the checked-out commit for a submodule."""
    blobs = {}
    for record in _git_paths(root, "--literal-pathspecs", "ls-files", "-s", "-z", "--", *git_reach(paths)):
        meta, _, path = record.partition("\t")
        blobs[path] = meta.split(" ")[1]
    return {path: blobs[path] for path in _reached(blobs, paths)}


# Pathspec characters a git read may carry. Windows caps a whole command line
# at 32,767 characters and refuses a longer one (_start_failure), so a list past
# this bound reads the whole index and keeps the paths it asked for (_reached).
_PATHSPEC_CHARS = 16_000


def git_reach(paths) -> tuple[str, ...]:
    """The pathspecs a git read over `paths` takes: the paths themselves while
    they fit on a command line, none (the whole index) past that."""
    fits = sum(len(path) + 3 for path in paths) <= _PATHSPEC_CHARS
    return tuple(paths) if fits else ()


def _reached(found, paths) -> list[str]:
    """The paths among `found`, git's answer over git_reach(paths), that
    `paths` names: every one when git read the pathspecs itself or none were
    given, else each one whose path or a directory above it is in `paths`, as a
    literal pathspec names it."""
    if git_reach(paths) or not paths:
        return list(found)
    asked = {path.rstrip("/") for path in paths}
    return [path for path in found if _named(path, asked)]


def _named(path: str, asked: set[str]) -> bool:
    """Whether `path` or a directory above it is in `asked`."""
    parts = path.split("/")
    return any("/".join(parts[:end]) in asked for end in range(1, len(parts) + 1))


def worktree_blobs(root: Path, paths) -> dict[str, str]:
    """path -> the blob id `git add` would give each file on disk, through the
    repo's filters: one process for every name that can ride hash-object's
    line-framed stdin, and one each for any other name (`_rides_stdin_paths`).

    hash-object reads a `--stdin-paths` name from the checkout's top, not from
    the cwd as it reads a file argument, so under a root one directory down (a
    monorepo member) each name carries the root's prefix. Without it every
    edited file there came back `could not open`, and each lane read "git
    cannot say" where it should have named the file."""
    paths = list(paths)
    prefix = _show_prefix(root) if paths else ""
    framed = [path for path in paths if _rides_stdin_paths(prefix + path)]
    blobs = _hashed(root, prefix, framed)
    return {**blobs, **_hashed_alone(root, set(paths) - blobs.keys())}


def _show_prefix(root: Path) -> str:
    """The root's path below the checkout's top, ending in `/`, or "" at the top."""
    return _git(root, "rev-parse", "--show-prefix").removesuffix("\n")


def _hashed(root: Path, prefix: str, paths: list[str]) -> dict[str, str]:
    """Each name goes out as its own bytes: a name that is not UTF-8 arrives in
    its surrogateescape spelling, which strict UTF-8 refuses to encode, as a
    file argument's encoding does not."""
    if not paths:
        return {}
    read = _Started(root, ("hash-object", "--stdin-paths"), stdin=True)
    out = read.result("".join(f"{prefix}{path}\n" for path in paths).encode("utf-8", "surrogateescape"))
    return dict(zip(paths, out.decode("utf-8").split()))


def _rides_stdin_paths(line: str) -> bool:
    """Whether `line` reaches hash-object's `--stdin-paths` as written. git
    reads one name per line and C-unquotes a line that starts with a double
    quote: `"a".ts` at the checkout top came back as the blob of the file `a`,
    and `"d` failed the whole request as badly quoted."""
    return not (_line_paths([line]) or line.startswith('"'))


def _hashed_alone(root: Path, paths) -> dict[str, str]:
    """Names that cannot ride `--stdin-paths`, each hashed as a file argument,
    which git reads from the cwd as written."""
    return {path: _Started(root, ("hash-object", "--", path), stdin=False).result().decode("utf-8").strip()
            for path in sorted(paths)}


def has_commit(root: Path, commit: str) -> bool:
    """Whether this clone holds the commit: a shallow clone or a rewritten and
    collected history does not. Raises GitError when git cannot answer.

    `rev-parse --verify --quiet` exits 1 for a name that resolves to no commit
    and 128 when git itself fails (not a repository, a corrupt object).
    `cat-file -e` exits 128 for both, so a git failure read as "not held" and
    a reader sent the operator after a fetch that could not help."""
    argv = ("rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}")
    res = _spawn(root, argv)
    if res.returncode not in (0, 1):
        raise GitError(f"git {' '.join(argv)} failed in {root}: {res.stderr.strip()}")
    return res.returncode == 0


_SHALLOW_FIX = ("this shallow clone does not hold every commit: set fetch-depth: 0 on the "
                "checkout or run git fetch --unshallow")


def shallow_warning(counts: str) -> str:
    """The one stderr line a reader of commit history prints in a shallow clone:
    what it counted, and the fetch that brings the rest of the history in. Churn,
    mark ages and repayments are counts of commits, and a depth-1 clone holds
    one, so the numbers read as every file changed once and every mark new."""
    return f"warning: {counts} read only the commits this clone holds; {_SHALLOW_FIX}"


def shallow_refusal(judgement: str) -> GitError:
    """The refusal a verdict over commit history gives in a shallow clone."""
    return GitError(f"{judgement}; {_SHALLOW_FIX}")


def merge_base(root: Path, ref: str) -> str:
    """The commit REF and HEAD forked from — a branch's real diff basis, which
    is what a mid-branch run's own commit is not.

    A refusal says why. git exits 1 with no error line (_reports_failure) when
    the two share no commit it holds: unrelated histories, or a shallow clone
    whose boundary cuts the fork off. It also exits 1, printing `error: Could
    not read <sha>`, when a commit on the way cannot be read. A shallow clone is
    the default CI checkout, so there every refusal also names the fetch that
    brings the missing history in.
    """
    res = _spawn(root, (*_RELATIVE, "merge-base", ref, "HEAD"), pinned=UNTRANSLATED)
    if res.returncode != 0:
        raise GitError(_gap_behind(root, res.returncode)
                       or _merge_base_refusal(root, ref, res) + shallow_fix(root))
    return res.stdout.strip()


def _merge_base_refusal(root: Path, ref: str, res: subprocess.CompletedProcess) -> str:
    reason = res.stderr.strip()
    if res.returncode == 1 and not _reports_failure(reason):
        return f"no merge base between {ref} and HEAD in {root}"
    return f"git merge-base {ref} HEAD failed in {root}: {reason}"


def shallow_fix(root: Path) -> str:
    """The fetch advice in a shallow clone; "" in a full one, and "" when git
    cannot say, so the merge-base reason is the one the refusal keeps."""
    try:
        shallow = is_shallow(root)
    except GitError:
        return ""
    return f"; {_SHALLOW_FIX}" if shallow else ""


def ancestry(root: Path, commit: str, other: str = "HEAD") -> bool | None:
    """True when `commit` is at or behind `other`, False when git says it is
    not, None when git cannot tell: a commit this clone does not hold, or a
    repository git cannot read (`is_ancestor` names which). git counts a commit
    as its own ancestor, which is what "at or behind" needs; it exits 1 for no
    and 128 when it cannot read a commit.

    A read that failed is no answer, and raises GitError by ancestry_answer's
    rule: git also exits 1 when a commit on its walk cannot be read, and 128
    for a ref it cannot resolve. It runs with git's words untranslated, so the
    `error:` that marks such a read is git's own in every locale."""
    argv = ("merge-base", "--is-ancestor", commit, other)
    res = _spawn(root, argv, binary=True, pinned=UNTRANSLATED)
    said = lenient(res.stderr)
    return _ancestry(root, commit, res.returncode, said,
                     f"git {' '.join(argv)} failed in {root}: {said.strip()}")


def is_ancestor(root: Path, commit: str, other: str = "HEAD") -> bool:
    """True only when git proves `commit` is at or behind `other`."""
    return proven_ancestor(root, ancestry(root, commit, other))


def proven_ancestor(root: Path, answer: bool | None) -> bool:
    """`answer` as a yes or no. A commit this clone does not hold is a no,
    which verify then blames on a shallow clone or a rebase. A repository with
    no commit at all, or one git cannot open, is not a no: it raises what the
    repository lacks, where verify used to blame a rebase for it."""
    if answer is None:
        gap = _repository_gap(root)
        if gap:
            raise GitError(gap)
    return answer is True


def branches_containing(root: Path, commit: str) -> list[str]:
    """The local branches whose history holds `commit`, by short name; [] when
    none does or git does not know the commit. Tells a run made on another
    branch from one whose commit a rebase or an amend left on no branch."""
    res = _spawn(root, ("branch", "--contains", commit, "--format=%(refname:short)"))
    return res.stdout.split() if res.returncode == 0 else []


def ancestry_answer(root: Path, commit: str, code: int, said: str, failure: str) -> bool:
    """`merge-base --is-ancestor`'s answer, from its exit code and `said`, its
    stderr. Exit 0 is yes. Exit 1 is no unless git printed an `error:` or
    `fatal:` line, the rule merge_base reads its exit 1 by: git also exits 1,
    printing `error: Could not read <sha>`, when a commit on its walk back from
    HEAD cannot be read. Trace output and warnings print beside a plain no.
    Exit 128 comes both from a commit this clone does not hold, which is not
    behind HEAD, and from a read that failed; `rev-parse --verify --quiet`
    tells the two apart.

    A read that failed is no answer at all and raises GitError with `failure`.
    Read as "no", it told next-item that the stamp commit was not behind HEAD,
    or that files in a lane's scopes changed, on a tree nobody touched."""
    return _ancestry(root, commit, code, said, failure) is True


def _ancestry(root: Path, commit: str, code: int, said: str, failure: str) -> bool | None:
    """ancestry_answer's rule, None where this clone does not hold `commit` or
    git cannot open the repository (proven_ancestor names which)."""
    if code == 0:
        return True
    if not _failed_read(root, commit, code, said):
        return False if code == 1 else None
    raise GitError(failure)


def _failed_read(root: Path, commit: str, code: int, said: str) -> bool:
    """Exit 1 with an `error:` or `fatal:` line, or a fatal exit while the
    repository opens and holds `commit`."""
    if code == 1:
        return _reports_failure(said)
    return _repository_gap(root) is None and has_commit(root, commit)


def _reports_failure(said: str) -> bool:
    """Whether git's stderr holds a line that starts with `error:` or `fatal:`.
    Trace output (GIT_TRACE) and warnings print beside a plain answer too, and
    taken as a failure they turned an amended history's "no" into a failed
    read. The reads that ask run with UNTRANSLATED, so the prefix is git's own
    word whatever the user's locale."""
    return any(line.startswith(("error:", "fatal:")) for line in said.splitlines())


def commit_time(root: Path, commit: str) -> int:
    """`commit`'s commit date, in Unix seconds. rev-list, which no `log.*`
    setting reaches, prints a `commit <sha>` line and then the date."""
    stamp = _git(root, "rev-list", "-1", "--format=%ct", commit).strip().rpartition("\n")[2]
    if not stamp.isdigit():
        raise GitError(f"git rev-list named no commit date for {commit} in {root}")
    return int(stamp)


def is_shallow(root: Path) -> bool:
    """True when this checkout is a depth-limited clone: one that does not hold
    every commit its history names. The ancestor check reads it to blame the
    right thing, since a commit a shallow clone never fetched is not one a
    rebase rewrote. `rev-parse` answers with the word `true` or `false`."""
    return _git(root, "rev-parse", "--is-shallow-repository").strip() == "true"


def shallow_checkout(root: Path) -> bool:
    """is_shallow, read straight out of .git: git marks a depth-limited clone
    with a `shallow` file in its common directory and deletes it on `fetch
    --unshallow`, and `rev-parse --is-shallow-repository` answers from that file.

    worklist, next-item, brief and ratchet report ask on every call, and an
    empty next-item queue starts no git process at all; a spawn costs ~20 ms on
    Windows. With no .git above root, git is asked, as head_commit asks it.
    """
    gitdir = _git_dir(root)
    if gitdir is None:
        return is_shallow(root)
    return (_common_dir(gitdir) / "shallow").is_file()


def blob_at(root: Path, commit: str, rel_path: str) -> bytes | None:
    """The bytes `rel_path` (relative to `root`) held at `commit`, or None when
    that commit holds no such file. A commit this clone does not hold, or any
    other git failure, raises GitError: it is not a commit without the file.
    One path's answer from `blobs_at`."""
    return blobs_at(root, commit, [rel_path])[rel_path]


def blobs_at(root: Path, revision: str, paths) -> dict[str, bytes | None]:
    """path -> the bytes each root-relative path held at `revision`, or None
    where the revision holds no blob there: the path is absent, a tree or a
    submodule. `HEAD` on an unborn branch answers None for every path.

    One `git cat-file --batch` process asks for the revision's own commit
    first and then each `<revision>:./<path>`, so "missing" for a path never
    stands for a missing revision: a revision the clone does not hold (an
    unknown name, a commit a shallow clone cut off) raises GitError, and so
    does a failed spawn. The `./` spelling reads each name from the cwd, which
    a nested crapkit root needs. A name holding a line break cannot ride the
    line-framed stdin and costs one `cat-file blob` of its own. No paths start
    no process."""
    paths = list(paths)
    if not paths:
        return {}
    blobs = _framed_at(root, revision, paths)
    return {path: blobs[path] if path in blobs else _blob_alone(root, revision, path)
            for path in paths}


# One `cat-file --batch` answer header: `<oid> <type> <size>`. Anything else on
# the line (`<request> missing`, `<request> ambiguous`) is a request git found
# no object for, and no body follows it.
_BATCH_HEADER = re.compile(rb"(?:[0-9a-f]{40}|[0-9a-f]{64}) ([a-z]+) ([0-9]+)")


def _framed_at(root: Path, revision: str, paths: list[str]) -> dict[str, bytes | None]:
    """The answers for every name that rides the batch's stdin, after the
    revision's own presence; every path's None at an unborn HEAD."""
    framed = [path for path in paths if not _line_paths([path])]
    stream = _batch_stream(root, _revision_requests(revision, framed))
    kind, _, pos = _batch_record(stream, 0)
    if kind is None:
        return _without_revision(root, revision, paths)
    return _blob_records(stream, pos, framed)


def _revision_requests(revision: str, paths: list[str]) -> bytes:
    """The revision's commit, then `<revision>:./<path>` per path, one per
    line. A name that is not UTF-8 goes out as its own bytes."""
    lines = [f"{revision}^{{commit}}", *(f"{revision}:./{path}" for path in paths)]
    return "".join(f"{line}\n" for line in lines).encode("utf-8", "surrogateescape")


def _batch_record(stream: bytes, pos: int) -> tuple[bytes | None, bytes, int]:
    """(object type, body, next position) for the record at `pos`, sliced by
    its declared size; (None, b"", next) for a request git found nothing for."""
    end = stream.index(b"\n", pos)
    found = _BATCH_HEADER.fullmatch(stream, pos, end)
    if found is None:
        return None, b"", end + 1
    body_at, size = end + 1, int(found[2])
    return found[1], stream[body_at:body_at + size], body_at + size + 1


def _blob_records(stream: bytes, pos: int, paths: list[str]) -> dict[str, bytes | None]:
    """One answer per path from `pos` on: the bytes of a blob, else None."""
    blobs: dict[str, bytes | None] = {}
    for path in paths:
        kind, body, pos = _batch_record(stream, pos)
        blobs[path] = body if kind == b"blob" else None
    return blobs


def _without_revision(root: Path, revision: str, paths: list[str]) -> dict[str, None]:
    """A revision the batch found no commit for: None for every path at an
    unborn HEAD, else GitError."""
    if revision == "HEAD" and _unborn(root):
        return dict.fromkeys(paths)
    raise GitError(f"git cat-file --batch: {revision} names no commit this clone holds in {root}")


def _unborn(root: Path) -> bool:
    """Whether HEAD names a branch with no commit yet: `rev-parse --verify
    --quiet` exits 1 for a HEAD that resolves to nothing, 128 when git fails."""
    probe = _spawn(root, ("rev-parse", "--verify", "--quiet", "HEAD"), binary=True)
    return probe.returncode == 1


def _blob_alone(root: Path, revision: str, path: str) -> bytes | None:
    """One line-bearing name's bytes, or None. The batch already proved the
    revision held, so a failed read is a path that holds no blob there."""
    read = _spawn(root, ("cat-file", "blob", f"{revision}:./{path}"), binary=True)
    return read.stdout if read.returncode == 0 else None


def _batch_stream(root: Path, requests: bytes) -> bytes:
    try:
        res = subprocess.run(["git", "cat-file", "--batch"], executable=require("git"), cwd=root,
                             env=_environment(), input=requests, capture_output=True)
    except FileNotFoundError as exc:
        raise _start_failure(exc, ("cat-file", "--batch")) from exc
    if res.returncode != 0:
        raise _failure(root, ("cat-file", "--batch"), res.returncode, lenient(res.stderr))
    return res.stdout


def _framed_blob(stream: bytes, pos: int) -> tuple[bytes, int]:
    """One record: `<oid> blob <size>` header line, exactly size bytes, then LF.

    Sliced by the declared byte count, never split on newlines — blobs are
    binary. A path absent from the index gets a `<request> missing` line and a
    zero exit, so the absent case is detected here, not from a return code.
    """
    end = stream.index(b"\n", pos)
    header = lenient(stream[pos:end])
    if header.endswith(" missing"):
        raise GitError(f"git cat-file --batch: {header[:-len(' missing')]} is not in the index")
    body_at = end + 1
    size = int(header.rsplit(" ", 1)[1])
    return stream[body_at:body_at + size], body_at + size + 1


def _framed_blobs(stream: bytes, rel_paths: list[str]) -> dict[str, bytes]:
    """The batch answer split back into one blob per requested path, in order."""
    blobs: dict[str, bytes] = {}
    pos = 0
    for rel in rel_paths:
        blobs[rel], pos = _framed_blob(stream, pos)
    return blobs


def staged_blobs(root: Path, rel_paths: list[str]) -> dict[str, bytes]:
    """Every staged blob from one `git cat-file --batch` process.

    One `git show` per path costs ~22ms of process spawn each and dominates the
    hook; batching makes the fetch flat in file count.
    """
    if not rel_paths:
        return {}
    if _line_paths(rel_paths):
        return _individual_blobs(root, rel_paths)
    return _framed_blobs(_batch_stream(root, _batch_requests(rel_paths)), rel_paths)


def _line_paths(paths: list[str]) -> bool:
    return any("\n" in path or "\r" in path for path in paths)


def _individual_blobs(root: Path, paths: list[str]) -> dict[str, bytes]:
    """Line-bearing names cannot use line-framed requests on older Git versions."""
    return {path: _Started(root, ("show", f":./{path}"), stdin=False).result()
            for path in paths}


def _batch_requests(rel_paths: list[str]) -> bytes:
    """`:./<path>` per line: `git cat-file` reads a bare `:<path>` from the repo
    TOP whatever the cwd is, so a root-relative name asked for that way is
    `is not in the index` under a nested root. The `./` is gitrevisions' own
    spelling for cwd-relative and is a no-op at the top."""
    return "".join(f":./{rel}\n" for rel in rel_paths).encode("utf-8")


class _Started:
    """A git process started now and read later.

    communicate() writes the request and reads the answer in one call, so a
    request stream larger than a pipe buffer cannot deadlock against the child's
    own output. The answer is bytes: every caller reads a patch, a blob or NUL
    records, and decides how those decode.
    """

    def __init__(self, root: Path, args: tuple[str, ...], *, stdin: bool,
                 pinned: tuple[tuple[str, str], ...] = ()) -> None:
        self._args, self._root = args, root
        self.stderr = ""
        try:
            self._proc = subprocess.Popen(
                ["git", *_RELATIVE, *args], executable=require("git"), cwd=root, env=_environment(*pinned),
                stdin=subprocess.PIPE if stdin else subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        except FileNotFoundError as exc:
            raise _start_failure(exc, args) from exc

    @property
    def returncode(self) -> int | None:
        """The exit code once the read was collected, else None."""
        return self._proc.returncode

    def result(self, payload=None) -> bytes:
        """The answer; a non-zero exit raises GitError and leaves what git said
        in `stderr`, for the one read whose exit code is itself the answer."""
        out, err = self._proc.communicate(payload)
        if self._proc.returncode != 0:
            self.stderr = lenient(err)
            raise _failure(self._root, self._args, self._proc.returncode, self.stderr)
        return out

    def close(self) -> None:
        """Shut down a process nothing ever read. A process already read to the
        end has a return code, and closing that one is nothing at all."""
        if self._proc.returncode is None:
            self._proc.kill()
            self._proc.communicate()


def start_read(root: Path, *args: str, pinned: tuple[tuple[str, str], ...] = ()) -> _Started:
    """One git read with no stdin, started now and collected later with
    `.result()`, which answers bytes or raises GitError. `pinned` as for
    _environment."""
    return _Started(root, args, stdin=False, pinned=pinned)


# Only a patch carries line numbers, so verify, rescore, mutate and the advisory
# hook read one with `git diff`. Against the worktree that diff refreshes the stat
# cache of a file whose bytes did not change and writes the index back, whatever
# GIT_OPTIONAL_LOCKS says: the rewrite STATUS exists to avoid, here beside
# crapkit's own reads and the agent's git commands. With the refresh off git
# still compares the content, prints no patch for that file and writes nothing.
_PATCH_READ = ("-c", "diff.autoRefreshIndex=false", "--literal-pathspecs", "diff")


def _source_diff_args(basis: tuple[str, ...], paths: tuple[str, ...], *,
                      force_text: bool = False) -> tuple[str, ...]:
    # Source body bytes need no character decoding to count hunk lines.
    text = ("--text",) if force_text else ()
    return (*_PATCH_READ, *basis, *_PATCH, *text, "--", *paths)


def _binary_source_path(record: bytes, extensions: tuple[str, ...]) -> str | None:
    counts, path = split_record(record, 2)
    if counts == "-\t-" and path and path.endswith(extensions):
        return path
    return None


def _binary_source_paths(root: Path, basis: tuple[str, ...],
                         asked: tuple[str, ...]) -> tuple[str, ...]:
    """The source files under `asked` (all when none) git summarized as binary.
    With the stat refresh off, numstat also names a touched file whose bytes did
    not change; its forced --text patch is empty, so the patch is the same."""
    from .universe import LANGUAGE_EXTENSIONS

    extensions = tuple(ext for group in LANGUAGE_EXTENSIONS.values() for ext in group)
    paths = git_reach(asked)
    records = _git_bytes(root, *_PATCH_READ, *basis, "--numstat", "-z",
                         "--no-renames", "--no-ext-diff", "--no-textconv", "--", *paths).split(b"\0")
    found = [path for record in records if (path := _binary_source_path(record, extensions))]
    return tuple(_reached(found, asked))


class SourcePatch:
    """A parsed source patch, started before analysis imports need its answer.

    Ordinary patches cost one process. A binary display attribute can hide an
    analyzable source file, so only a binary summary triggers exact NUL metadata
    and a forced patch for supported source paths. PNG/ZIP payloads stay binary.

    UTF-8 surrogateescape preserves opaque body bytes, including admitted cp1252
    source. It does not replace bytes or relax path decoding: a header or NUL
    record keeps a name that is not UTF-8 in its surrogateescape spelling
    (gitpaths), and every other path keeps its exact spelling.
    """

    def __init__(self, root: Path, *basis: str, paths: tuple[str, ...] = ()) -> None:
        self._root, self._basis, self._paths = root, basis, paths
        self._read = _Started(root, _source_diff_args(basis, paths), stdin=False)

    def result(self) -> str:
        patch = escaped(self._read.result())
        if "\nBinary files " not in patch:
            return patch
        paths = _binary_source_paths(self._root, self._basis, self._paths)
        return patch + _forced_patch(self._root, self._basis, paths) if paths else patch

    def close(self) -> None:
        self._read.close()


def _forced_patch(root: Path, basis: tuple[str, ...], paths: tuple[str, ...]) -> str:
    """The `--text` patch of the source paths git summarized as binary. A UTF-16
    one among them gets its ranges on its text lines: git counts a line at every
    0A byte, and a character such as 上 (U+4E0A) holds one."""
    utf16 = {path: raw for path, raw in _new_sides(root, basis, paths).items() if utf16_marked(raw)}
    plain = tuple(path for path in paths if path not in utf16)
    return _text_patch(root, basis, plain) + _utf16_patch(root, basis, utf16)


def _new_sides(root: Path, basis: tuple[str, ...], paths: tuple[str, ...]) -> dict[str, bytes]:
    """What each path holds on the new side of the diff `basis` names: the
    index under --cached, the second revision when `basis` names two, else
    the working tree. A path that side does not hold, a deletion, has no
    entry."""
    if "--cached" in basis:
        listed = _git_paths(root, "--literal-pathspecs", "ls-files", "-z", "--", *git_reach(paths))
        return staged_blobs(root, _reached(listed, paths))
    if len(basis) == 2:
        ids = tree_blobs(root, basis[1], paths)
        blobs = object_blobs(root, sorted(set(ids.values())))
        return {path: blobs[oid] for path, oid in ids.items()}
    return {path: (root / path).read_bytes() for path in paths if (root / path).is_file()}


def _text_patch(root: Path, basis: tuple[str, ...], paths: tuple[str, ...]) -> str:
    if not paths:
        return ""
    return escaped(_git_bytes(root, *_source_diff_args(basis, paths, force_text=True)))


def _utf16_patch(root: Path, basis: tuple[str, ...], sides: dict[str, bytes]) -> str:
    """The UTF-16 files' ranges, git's lines moved onto text lines and rendered
    back as a patch (diffparse), so every reader of the patch sees text lines."""
    found = changed_ranges(_text_patch(root, basis, tuple(sides)))
    return rendered_ranges({path: text_line_ranges(ranges, utf16_line_spans(sides[path]))
                            for path, ranges in found.items() if path in sides})


def _read_source_patch(root: Path, *basis: str) -> str:
    read = SourcePatch(root, *basis)
    try:
        return read.result()
    finally:
        read.close()


class GitReads:
    """Where the pre-commit gate's staged bytes come from: one git process each,
    spawned at the moment the gate asks for it."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def staged_diff(self) -> str:
        return staged_diff(self.root)

    def staged_blobs(self, rel_paths: list[str]) -> dict[str, bytes]:
        return staged_blobs(self.root, rel_paths)

    def tracked(self) -> list[str]:
        return ls_files(self.root)


class _StartedReads:
    """The same two answers, from processes that are already running.

    The gate cannot use either one until lizard is imported, and that import
    costs more than both spawns together, so the spawns belong underneath it.
    """

    def __init__(self, root: Path, base: str | None = None) -> None:
        self._root = root
        # The revision the staged diff is taken against, which the gate reads
        # each function's base ccn at (blobs_at).
        self.basis = merge_base(root, base) if base is not None else "HEAD"
        basis = (self.basis,) if base is not None else ()
        self._diff = SourcePatch(root, "--cached", *basis)
        self._batch = _Started(root, ("cat-file", "--batch"), stdin=True)

    def staged_diff(self) -> str:
        return self._diff.result()

    def staged_blobs(self, rel_paths: list[str]) -> dict[str, bytes]:
        if not rel_paths:
            return {}
        if _line_paths(rel_paths):
            return _individual_blobs(self._root, rel_paths)
        stream = self._batch.result(_batch_requests(rel_paths))
        return _framed_blobs(stream, rel_paths)

    def tracked(self) -> list[str]:
        """Only asked when nothing is staged outside a commit, so not started early."""
        return ls_files(self._root)

    def close(self) -> None:
        self._diff.close()
        self._batch.close()


@contextmanager
def staged_reads(root: Path, base: str | None = None):
    """The gate's two git reads, started before the caller needs either.

    Both processes are shut down on the way out, whichever of them the caller got
    around to reading: a commit with nothing staged never asks for a blob, and a
    machine with no lizard never asks for anything at all.
    """
    reads = _StartedReads(root, base)
    try:
        yield reads
    finally:
        reads.close()


class PatchRows(NamedTuple):
    """The rows one commit's -U0 patch took out of a file (`gone`) and put in
    (`came`), in patch order, each as its bytes without the LF. `old_top`
    says `gone` opens with the old file's line 1, `new_top` that `came`
    opens with the new file's."""
    gone: tuple[bytes, ...]
    came: tuple[bytes, ...]
    old_top: bool
    new_top: bool


class FileRevision(NamedTuple):
    """One commit that touched a file, as `file_revisions` reads it.

    `blob` names the blob the commit left, None where it deleted the file.
    `base` names the blob it changed, None where it created the file and for
    a merge: git shows a merge's change against no one parent. `rows` is the
    commit's patch, None where git printed no rows to carry a revision
    through: a merge, a created or deleted file, a binary patch, a patch
    with a NUL (a UTF-16 revision printed as text). `data` and
    `before` are the bytes of `blob` and `base` where they were read whole,
    else None.
    """
    commit: str
    time: int
    data: bytes | None
    before: bytes | None
    merge: bool
    blob: str | None
    base: str | None
    rows: PatchRows | None


def file_revisions(root: Path, rel_path: str, rev_range: str | None = None) -> list[FileRevision]:
    """Each commit in `rev_range` that touched one file, oldest first, with
    its patch rows and object ids; all of HEAD's history when `rev_range` is
    None. The time is the author date.

    One `git log -p -U0 --raw` stream names each commit's ids and prints its
    patch. One `git cat-file --batch` reads whole only the blobs the rows
    cannot stand for: each revision with no rows, and the base of a revision
    whose base is not the blob the revision listed before it left (the first
    of a range, a commit on a second branch). On Windows a batch of every
    blob cost 1.2 to 1.6 s per `ratchet report` on 40,303 marks in 200
    revisions in pipe transport alone. Bytes are handed out as stored: the
    caller decides how a revision reads.

    No --follow: rename detection cost 0.6s of a 1.14s `ratchet report` on a
    72k-commit history and found nothing. The cost is real, since --follow also
    gives up the commit-graph path filtering the plain log gets (measured on a
    30k-commit synthetic: 0.436s vs 0.257s, same events either way). So the log
    of a renamed file starts at the rename, where the file reads as created;
    `commit_renames` names the old path, and `marks_history` goes on from there.

    A failed read raises GitError, and in a shallow clone it names the fetch
    that brings the rest in: a commit the clone does not hold is not a history
    that never touched the file.
    """
    try:
        listed = _revision_sides(root, rel_path, rev_range)
        wanted = _whole_reads(listed)
        blobs = object_blobs(root, sorted({oid for pair in wanted for oid in pair if oid}))
    except GitError as exc:
        raise GitError(f"{exc}{shallow_fix(root)}") from exc
    return [revision._replace(before=blobs.get(base), data=blobs.get(blob))
            for revision, (base, blob) in zip(listed, wanted)]


def _whole_reads(listed: list[FileRevision]) -> list[tuple[str | None, str | None]]:
    """(base, blob) to read whole per revision, None for a side its rows or
    the revision before it answer."""
    wanted, previous = [], None
    for revision in listed:
        base = None if revision.merge or revision.base == previous else revision.base
        wanted.append((base, revision.blob if revision.rows is None else None))
        previous = revision.blob
    return wanted


def _revision_sides(root: Path, rel_path: str, rev_range: str | None) -> list[FileRevision]:
    """Each commit's ids and rows, oldest first, no bytes read yet. A commit
    with no --raw line keeps the blob the commit before it left.

    A path may hold U+0001, the old separator, so each record opens with a
    NUL: only a physical header line starts with the NUL timestamp marker, and
    raw LF framing keeps a CR in a legacy field from making one. Every patch
    line opens with its indicator, so no row starts with that NUL either."""
    out = _git_bytes(root, "--literal-pathspecs", "log", "--reverse", "--format=%x00%at %H",
                     "-p", "--raw", "--cc", "--no-abbrev", *_PATCH,
                     *([rev_range] if rev_range else []), "--", rel_path)
    revisions, previous = [], None
    for stamp, commit, body in _log_entries(out):
        base, blob, merge = _raw_sides(body)
        blob = previous if blob == _UNSHOWN else blob
        rows = None if merge or None in (base, blob) else _patch_rows(body)
        revisions.append(FileRevision(commit, stamp, None, None, merge, blob, base, rows))
        previous = blob
    return revisions


_HUNK = re.compile(rb"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", re.MULTILINE)
_BINARY = re.compile(rb"^Binary files .* differ$", re.MULTILINE)


def _patch_rows(body: bytes) -> PatchRows | None:
    """One commit's rows off its -U0 patch, None for a binary patch or one
    with a NUL: a bare `diff` attribute prints a UTF-16 revision as text,
    and its rows, split at each 0x0A byte, do not decode one by one.

    Rows are counted off each hunk header, never told apart by their first
    character alone: a row `-- a/x` prints as `--- a/x`, which a header also
    starts with. A `\\ No newline at end of file` line belongs to the row
    before it."""
    if b"\0" in body or _BINARY.search(body):
        return None
    gone: list[bytes] = []
    came: list[bytes] = []
    lines = iter(body.split(b"\n"))
    for line in lines:
        hunk = _HUNK.match(line)
        if hunk:
            _take_hunk(lines, hunk, gone, came)
    return PatchRows(tuple(gone), tuple(came), *_tops(_HUNK.search(body)))


def _take_hunk(lines, hunk: re.Match, gone: list[bytes], came: list[bytes]) -> None:
    """The hunk's rows onto `gone` and `came`."""
    old, new = _count(hunk[2]), _count(hunk[4])
    while old or new:
        line = next(lines)
        if line[:1] == b"-":
            gone.append(line[1:])
            old -= 1
        elif line[:1] == b"+":
            came.append(line[1:])
            new -= 1


def _tops(first: re.Match | None) -> tuple[bool, bool]:
    """Whether the first hunk takes out the old line 1 and puts in the new
    one. Only the first hunk can: hunks come in file order. `-0,0` and
    `+0,0` name the line an insertion or a deletion follows, not a row."""
    if first is None:
        return False, False
    return (first[1] == b"1" and _count(first[2]) > 0,
            first[3] == b"1" and _count(first[4]) > 0)


def _count(spelled: bytes | None) -> int:
    """A hunk side's line count: git leaves out `,1`."""
    return 1 if spelled is None else int(spelled)


def _raw_sides(body: bytes) -> tuple[str | None, str | None, bool]:
    """(before id, after id, merge) off one commit's --raw line. A merge's
    combined line opens with one colon per parent and names each parent's id,
    then its own. An all-zero id is a side without the file (None). A commit
    the log lists with no line changed nothing git shows (after _UNSHOWN)."""
    line = _RAW_LINE.search(body)
    if line is None:
        return None, _UNSHOWN, True
    ids = [_present(token.decode()) for token in line[2].split() if len(token) in (40, 64)]
    merge = len(line[1]) > 1
    return (None if merge else ids[0]), ids[-1], merge


def _present(oid: str) -> str | None:
    return None if oid in _NO_FILE else oid


def object_blobs(root: Path, ids: list[str]) -> dict[str, bytes]:
    """Each object id's bytes, all from one `git cat-file --batch`; {} for
    none. Blobs named by object id; blobs_at reads them by path."""
    if not ids:
        return {}
    return _framed_blobs(_batch_stream(root, "".join(f"{oid}\n" for oid in ids).encode()), ids)


def commit_renames(root: Path, commit: str) -> dict[str, str]:
    """old path -> new path for each file one commit renamed, relative to root.

    One commit's diff, with rename detection on for it alone. A commit with no
    parent (the first commit, or a shallow clone's boundary) renamed nothing.
    """
    fields = _git_paths(root, "diff-tree", "-r", "-M", "--relative", "--name-status",
                        "--no-commit-id", "-z", commit)
    return _rename_pairs(fields)


def line_commits(root: Path, rel_path: str, start: int, end: int, limit: int) -> list[str]:
    """The full names of the newest `limit` commits that changed lines
    start..end of one file (`git log -L`), newest first.

    The walk names commits and nothing else. -L prints each commit's hunks after
    its header in the file's own bytes, and -s drops them only on a git that
    honors it with -L. A hunk line starts with its +, - or space indicator, so a
    whole line that is NUL and an object name can only be a header.
    """
    out = _git_bytes(root, "log", f"-L{start},{end}:{rel_path}", "-s", "--format=%x00%H",
                     f"--max-count={limit}")
    return [name.decode("ascii") for name in _LINE_LOG_HEADER.findall(out)]


def commit_messages(root: Path, names: list[str]) -> list[tuple[str, ...]]:
    """(abbreviated name, author date as YYYY-MM-DD, subject, body) per named
    commit, in the order named. Subject and body are git's %s and %b.

    A commit message can hold any byte but NUL, so NUL ends every field and -z
    ends every record: a body line of \\x01 or \\x02, a \\r, a form feed or a
    missing final newline stays text. Asked for as UTF-8 whatever the repo's
    i18n.logOutputEncoding says, and decoded field by field.
    """
    if not names:
        return []
    out = _git_bytes(root, "log", "--no-walk=unsorted", "-z", "--date=short", "--encoding=UTF-8",
                     _MESSAGE_FORMAT, *names, "--")
    fields = [lenient(field) for field in out.split(b"\0")]
    return [tuple(fields[i:i + 4]) for i in range(0, len(fields) - 1, 4)]


def _log_entries(out: bytes) -> list[tuple[int, str, bytes]]:
    """(timestamp, commit, patch bytes) per `%x00%at %H` header, in log order."""
    entries = []
    head, start = None, 0
    for header in _LOG_HEADER.finditer(out):
        if head is not None:
            entries.append(_log_entry(head, out[start:header.start()]))
        head, start = header, header.end()
    if head is not None:
        entries.append(_log_entry(head, out[start:]))
    elif out:
        raise GitError("Git patch history has no timestamp header")
    return entries


def _log_entry(header: re.Match, patch: bytes) -> tuple[int, str, bytes]:
    return int(header[1]), header[2].decode(), patch


# core.longpaths on the worktree calls, and on those alone. On a 31,459-file
# repo every one of four parallel `worktree add` calls died "Filename too long"
# without it — git deleted its own half-built checkout each time, so four adds
# cost 40 s and produced nothing — and `worktree remove` then failed the same
# way on a tree that DID materialize, leaving the directory behind and only the
# admin entry pruned. The limit is Windows' 260 characters, reached by any base
# plus the repo's own deepest path, and the setting is git's switch to the
# long-path API. Every other platform ignores it.
_LONGPATHS = ("-c", "core.longpaths=true")


def _worktree_git(root: Path, *args: str, owner=None) -> str:
    if owner is None:
        return _git(root, *args)
    from .procs import run_owned
    try:
        result = run_owned([require("git"), *_RELATIVE, *args], cwd=root, env=_environment(),
                           capture_output=True, owner=owner)
    except FileNotFoundError as error:
        raise _start_failure(error, args) from error
    if result.returncode != 0:
        raise _failure(root, args, result.returncode, result.stderr)
    return result.stdout


def worktree_add(root: Path, path: Path, *, owner=None) -> None:
    """A detached checkout of HEAD at `path`: a second working tree that shares
    the object store, so a worker can edit files without touching the real one.

    Retried once, because git's add starts by enumerating the existing
    worktrees/* admin entries and reading each one's commondir (`git worktree
    list` alone dies the same way, rc 128). An entry a peer add is still
    building kills the reader whether that commondir is missing or exists at
    zero bytes; the same absence on a settled entry is ignored. Both errnos come
    up (`No error` from strerror(0) on the zero-byte read, `No such file or
    directory` on the missing one), so the guard reads the admin path instead,
    and reads it as two fragments because that path is named against the git
    dir, which is `.git` only in a plain clone. Nothing to clean up first: an
    add that dies in the scan leaves neither the target directory nor an entry.
    """
    try:
        _worktree_git(root, *_LONGPATHS, "worktree", "add", "--detach", str(path), owner=owner)
        return
    except GitError as first:
        message = str(first)
        if "worktrees/" not in message or "commondir" not in message:
            raise
    time.sleep(0.05)
    _worktree_git(root, *_LONGPATHS, "worktree", "add", "--detach", str(path), owner=owner)


def worktree_remove(root: Path, path: Path, *, owner=None) -> None:
    """Teardown. --force because the worker's tree is dirty by construction, and
    it never raises: a cleanup error must not mask the failure that caused it.
    `prune` is the fallback that drops the admin entry a stuck directory leaves.
    Parallel removes survive the same admin-entry enumeration that kills a
    parallel add (0 failures in 320 concurrent removes measured), so no retry.
    An owned git that failed to start raises a ToolError, and falls back too."""
    try:
        _worktree_git(root, *_LONGPATHS, "worktree", "remove", "--force", str(path), owner=owner)
    except (GitError, ToolError):
        shutil.rmtree(path, ignore_errors=True)
        _prune_quietly(root, owner=owner)


def worktree_reset(tree: Path, commit: str, *, owner=None) -> None:
    """A worktree back to `commit`, content and all, without a fresh checkout.
    30.6 s of `worktree add` on a 31,459-file tree against 0.46 s here.

    `commit` is a sha the CALLER read from the repository it cares about, never
    the literal HEAD: HEAD inside a linked worktree is that worktree's own
    detached head, which is the commit it was created at. A pool kept across a
    commit would restore the old content under a run that believes it is
    mutating the new one. Naming the sha also means a reused tree needs no
    stale-state check: whatever it held, it holds `commit` afterwards.

    `checkout --force <sha>` rather than the pathspec form `-- .`, because a
    file the new commit DELETED stays on disk and in the index under a pathspec
    checkout, and the tree's own head keeps pointing at the old commit. Both
    forms cost the same (0.44 s against 0.61 s for four 31,459-file trees,
    best of 5 with 4,000 untracked artifact files planted first).

    Then clean: checkout restores tracked files and leaves every artifact the
    last suite wrote. -x because an ignored one (a stale coverage file, a
    node_modules) is what the next suite reads, -d for directories, -ff to
    descend into a checkout something left nested inside.

    The guard is not a courtesy. Both commands find their repository by walking
    UP from the cwd, and a caller keeping worktrees inside the repo (the mutate
    pool lives at `.crapkit/mutate-pool/`) hands this a directory whose `.git`
    pointer a killed run may have taken with it. Without the guard, `checkout
    --force` and `clean -xdff` would find the MAIN repository and run there:
    every uncommitted line and every untracked file gone, from a function whose
    job is to tidy a scratch tree.
    """
    if not (tree / ".git").exists():
        raise GitError(f"{tree} is not a git worktree")
    _worktree_git(tree, *_LONGPATHS, "checkout", "--force", commit, owner=owner)
    _worktree_git(tree, *_LONGPATHS, "clean", "-xdff", owner=owner)


def _prune_quietly(root: Path, *, owner=None) -> None:
    try:
        _worktree_git(root, "worktree", "prune", owner=owner)
    except (GitError, ToolError):
        pass


def _git_dir(root: Path) -> Path | None:
    """The admin directory for `root`, found the way git finds it: walk up to
    the first ancestor holding a .git, and read that one.

    A crapkit root one directory below the repo top is the layout PR #23 added
    support for, and looking only at `root/.git` made the HEAD fast path miss
    every one of them — a spawn each, for a string sitting in a file two
    directories up. The first .git found ends the walk whatever it holds, so a
    submodule stops at its own and never answers with the superproject's HEAD.
    """
    for base in [root, *root.parents]:
        if (base / ".git").exists():
            return _git_dir_at(base)
    return None


def _git_dir_at(base: Path) -> Path | None:
    """.git is a directory in a normal clone and a `gitdir:` pointer in a linked
    worktree or a submodule. A relative pointer is relative to the directory
    holding the file — `gitdir: ../../.git/modules/sub` joined anywhere else
    misses."""
    dot = base / ".git"
    if dot.is_dir():
        return dot
    text = _file_text(dot)
    if not text.startswith("gitdir:"):
        return None
    named = Path(text[len("gitdir:"):].strip())
    return named if named.is_absolute() else (base / named)


def _file_text(path: Path) -> str:
    """A ref file's content, or "" when it is not there or not readable.

    Unreadable is an answer here, not a failure: every caller's fallback is the
    git process, which is what read the file correctly in the first place.
    """
    try:
        return path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return ""


def _sha_or_none(text: str) -> str | None:
    """Object names only: 40 hex for sha1 repos, 64 for sha256 ones."""
    return text if _OBJECT_NAME.fullmatch(text) else None


def _packed_sha(gitdir: Path, ref: str) -> str | None:
    """The ref's line in packed-refs, where `git pack-refs` puts it once the
    loose file is gone. `^`-prefixed lines are peeled tags and never a match."""
    for line in _file_text(gitdir / "packed-refs").splitlines():
        sha, _, name = line.partition(" ")
        if name.strip() == ref:
            return _sha_or_none(sha)
    return None


def _common_dir(gitdir: Path) -> Path:
    """A linked worktree keeps HEAD in its own admin directory and shares
    refs/heads with the repository it was made from."""
    common = _file_text(gitdir / "commondir")
    return (gitdir / common).resolve() if common else gitdir


def _ref_sha(gitdir: Path, ref: str) -> str | None:
    loose = _sha_or_none(_file_text(gitdir / ref))
    if loose:
        return loose
    shared = _common_dir(gitdir)
    return _sha_or_none(_file_text(shared / ref)) or _packed_sha(shared, ref)


def head_from_refs(root: Path) -> str | None:
    """HEAD read straight out of .git, or None meaning "ask git".

    Every command opens by asking where HEAD is, and the answer is a 40-character
    string in a file: on Windows the spawn that fetches it costs ~20ms. Anything
    unexpected — a symref chain, a ref this does not find, a torn write — returns
    None rather than a guess, and the caller pays for the process instead.
    """
    gitdir = _git_dir(root)
    if gitdir is None:
        return None
    head = _file_text(gitdir / "HEAD")
    if not head.startswith("ref: "):
        return _sha_or_none(head)  # detached: HEAD holds the object name itself
    return _ref_sha(gitdir, head[len("ref: "):].strip())


def head_resolves(root: Path) -> bool:
    """Whether HEAD names a commit. The refs answer when they can: a commit name
    (head_from_refs) or a branch with no commit yet (_unborn_branch). Otherwise
    `rev-parse --verify --quiet HEAD` does, and any exit but 0 is no commit:
    before the first commit, or where git opens no repository."""
    if head_from_refs(root):
        return True
    if _unborn_branch(root):
        return False
    return _spawn(root, ("rev-parse", "--verify", "--quiet", "HEAD"), binary=True).returncode == 0


def _unborn_branch(root: Path) -> bool:
    """Whether HEAD names a branch no loose ref file and no packed-refs line
    holds. Only a repository that keeps its refs in files can prove it: a
    reftable one keeps them elsewhere, and a ref file that is there but holds
    no commit name proves nothing either, nor does a packed-refs it cannot read."""
    gitdir = _git_dir(root)
    head = _file_text(gitdir / "HEAD") if gitdir else ""
    if not head.startswith("ref: "):
        return False
    ref, shared = head[len("ref: "):].strip(), _common_dir(gitdir)
    held = (gitdir / ref, shared / ref, shared / "reftable")
    return not any(path.exists() for path in held) and not _packed_may_hold(shared / "packed-refs", ref)


def _packed_may_hold(path: Path, ref: str) -> bool:
    """Whether packed-refs may hold `ref`: its bytes name it, or the file is
    there and cannot be read. Bytes, because one tag name that is not UTF-8
    makes the whole file fail to decode while the branch's line is still in it."""
    try:
        return ref.encode() in path.read_bytes()
    except FileNotFoundError:
        return False
    except OSError:
        return True


def head_commit(root: Path) -> str:
    fast = head_from_refs(root)
    if fast:
        return fast
    out = _git(root, "rev-parse", "HEAD").strip()
    if not out:
        raise GitError(f"no HEAD commit in {root}")
    return out


def worktree_root(root: Path) -> Path:
    """The checkout containing root, including a linked or nested worktree."""
    return Path(_git_unflagged(root, "rev-parse", "--show-toplevel").strip()).resolve()


class GitFacts:
    """One command's answers to the three questions every lane asks.

    HEAD, the dirty-file set and a diff against a stamp commit are the same for
    every lane in a run, but each lane used to pay its own `git` spawn for all
    three. Build one of these per command and pass it down.

    Asking once also FIXES the answer at the moment the run started, which is
    what the reuse decision wants: a lane command writes into the working tree,
    so a later lane re-asking git would judge itself against another lane's
    output. Errors are not memoized — GitError propagates on every call, so a
    non-git sandbox keeps behaving like one.

    Parallel lanes share one of these, so the lazy fills take a lock: the first
    caller pays the spawn and the rest wait for its answer instead of racing to
    ask git the same question again.
    """

    def __init__(self, root: Path) -> None:
        self.root = root
        self._lock = threading.Lock()
        self._head: str | None = None
        self._status: tuple[str, ...] | None = None
        self._diffs: dict[str, tuple[str, ...]] = {}
        self._ancestry: dict[tuple[str, str], bool | None] = {}
        self._shallow: bool | None = None
        self._tracked: tuple[str, ...] | None = None

    def tracked_files(self) -> tuple[str, ...]:
        """`ls_files`, asked once: verify's claimed-name scan and the
        inventory both read the tracked files, and one git start costs about
        15 ms on Windows."""
        with self._lock:
            if self._tracked is None:
                self._tracked = tuple(ls_files(self.root))
            return self._tracked

    def head_commit(self) -> str:
        with self._lock:
            if self._head is None:
                self._head = head_commit(self.root)
            return self._head

    def status_names(self) -> tuple[str, ...]:
        with self._lock:
            if self._status is None:
                self._status = tuple(status_names(self.root))
            return self._status

    def diff_names_since(self, commit: str) -> tuple[str, ...]:
        with self._lock:
            if commit not in self._diffs:
                self._diffs[commit] = tuple(diff_names_since(self.root, commit))
            return self._diffs[commit]

    def is_ancestor(self, commit: str, other: str = "HEAD") -> bool:
        """True only when git proves `commit` is at or behind `other`; raises
        what the repository lacks as the module's `is_ancestor` does."""
        return proven_ancestor(self.root, self.ancestry(commit, other))

    def ancestry(self, commit: str, other: str = "HEAD") -> bool | None:
        """`ancestry`, memoized per (commit, other) the way the diffs are: verify
        asks about the same commit once per lane, once per open claim and once
        for the baseline, and history does not move under a running command."""
        with self._lock:
            key = (commit, other)
            if key not in self._ancestry:
                self._ancestry[key] = ancestry(self.root, commit, other)
            return self._ancestry[key]

    def branches_containing(self, commit: str) -> list[str]:
        """Not memoized: only a refusal asks, once."""
        return branches_containing(self.root, commit)

    def is_shallow(self) -> bool:
        """Asked once: a clone does not deepen under a running command."""
        with self._lock:
            if self._shallow is None:
                self._shallow = is_shallow(self.root)
            return self._shallow


class StepSnapshot(NamedTuple):
    """The working tree written as a commit: `commit`, its `tree`, its
    `parent` (HEAD when it was taken) and `changed`, the root-relative paths
    that differ from the parent, in git's spelling (gitpaths)."""
    commit: str
    tree: str
    parent: str
    changed: tuple[str, ...]


# A fixed identity in the environment, so no user.name, user.email or
# user.useConfigOnly setting can block the commit or change its id.
_SNAPSHOT_IDENTITY = ("crapkit", "crapkit@localhost")
_SNAPSHOT_MESSAGE = "crapkit step snapshot"
# The config root's own state, never part of a snapshot. The private index
# lives there too, so the add never stages it.
_STATE_DIR = ".crapkit"
# git add refuses, with exit 1, a pathspec whose literal prefix names an ignored
# path, :(exclude) included, and init gitignores `.crapkit/`. `[.]` gives the
# pattern no literal prefix, and its `*` matches every file below at any depth.
_STATE_EXCLUDE = ":(exclude)[.]crapkit/*"
# The add reads pathspec magic, whatever the caller's environment asks for.
_MAGIC_PATHSPECS = (("GIT_LITERAL_PATHSPECS", "0"),)


def snapshot_commit(root: Path) -> StepSnapshot:
    """The working tree as it stands, written as a commit whose parent is HEAD.

    Tracked edits, deletions, mode changes and untracked files git does not
    ignore go in; the config root's `.crapkit/` never does. A skip-worktree
    file keeps its index id. git stages through a private index file under
    `.crapkit/`, a new name per call, removed on return and on error. The
    commit carries a fixed crapkit identity and HEAD's committer date, with
    signing off, so the same working tree gives the same tree id.

    HEAD, the index, refs, the reflog, the stash and the working tree are left
    as they were: no ref names the snapshot commit. An unborn HEAD raises
    GitError naming "no commit yet".
    """
    parent, date = _head_and_date(root)
    tree = _snapshot_tree(root)
    commit = _snapshot_git(root, _identity(date), "commit-tree", "--no-gpg-sign", "-p", parent,
                           "-m", _SNAPSHOT_MESSAGE, tree)
    return StepSnapshot(commit, tree, parent, tuple(_diff_names(root, parent, commit)))


def _head_and_date(root: Path) -> tuple[str, str]:
    """HEAD's object name and its committer date as git's raw `<seconds> <zone>`."""
    head, _, date = _git(root, "log", "-1", "--format=%H %cd", "--date=raw", "HEAD", "--").strip().partition(" ")
    return head, date


def _identity(date: str) -> tuple[tuple[str, str], ...]:
    name, email = _SNAPSHOT_IDENTITY
    return tuple((f"GIT_{role}_{field}", value) for role in ("AUTHOR", "COMMITTER")
                 for field, value in (("NAME", name), ("EMAIL", email), ("DATE", date)))


def _snapshot_tree(root: Path) -> str:
    """The tree `git add -A` stages over a copy of the real index, written
    through a private index file that is gone again when this returns."""
    index = _private_index(root)
    try:
        _seed_index(root, index)
        pinned = (("GIT_INDEX_FILE", str(index)), *_MAGIC_PATHSPECS)
        _snapshot_git(root, pinned, "add", "-A", "--", ":(top)", _STATE_EXCLUDE)
        return _snapshot_git(root, pinned, "write-tree")
    finally:
        try:
            index.unlink(missing_ok=True)
        except OSError:
            pass


def _private_index(root: Path) -> Path:
    """A fresh index path under the config root's state directory, absolute
    because git reads GIT_INDEX_FILE after moving to the checkout's top."""
    folder = Path(os.path.abspath(root / _STATE_DIR))
    try:
        folder.mkdir(exist_ok=True)
    except OSError as exc:
        raise ToolError(
            f"cannot create snapshot index directory {folder.as_posix()} ({exc.strerror or exc}): "
            "make .crapkit and its folder writable"
        ) from exc
    return folder / f"snapshot-{os.getpid()}-{os.urandom(8).hex()}.index"


def _seed_index(root: Path, index: Path) -> None:
    """The real index's entries and flags in the private file, and its mtime:
    git reads an entry whose file changed in the second the index was written
    as racily clean and compares its content, and a copy stamped now would
    let a same-size edit from that second pass as clean. With no real index
    the add starts from an empty one, which still stages every file."""
    real = root / _git(root, "rev-parse", "--git-path", "index").strip()
    if real.is_file():
        try:
            shutil.copy2(real, index)
        except OSError as exc:
            raise ToolError(
                f"cannot write snapshot index {index.as_posix()} ({exc.strerror or exc}): "
                "make .crapkit and its folder writable"
            ) from exc


def _snapshot_git(root: Path, pinned: tuple[tuple[str, str], ...], *args: str) -> str:
    return _run(root, (*_RELATIVE, *args), args, pinned=pinned).strip()


def snapshot_patch(root: Path, snapshot: StepSnapshot) -> str:
    """The parent-to-snapshot patch in the _PATCH form diffparse reads. A
    UTF-16 file's lines come from the snapshot's bytes, never the disk's."""
    return _read_source_patch(root, snapshot.parent, snapshot.commit)


def tree_blobs(root: Path, tree: str, paths) -> dict[str, str]:
    """path -> the blob id `tree` holds for each root-relative path, from one
    `cat-file --batch-check` over `<tree>:./<path>` names; a name holding a
    line break is read on its own. A path the tree lacks, or that names a tree
    or a submodule there, is left out. A `tree` that is no tree raises GitError.

    It only reads objects: HEAD, the index, refs, the reflog, the stash and
    the working tree are left as they were."""
    paths = list(paths)
    framed = [path for path in paths if not _line_paths([path])]
    blobs = _framed_tree_blobs(root, tree, framed)
    for path in set(paths) - set(framed):
        blobs.update(_lone_blob(root, tree, path))
    return blobs


def _framed_tree_blobs(root: Path, tree: str, paths: list[str]) -> dict[str, str]:
    """tree_blobs for names that ride a request line, the tree itself asked
    first so a name that is no tree is a refusal, never an empty answer."""
    answers = _checked_objects(root, [f"{tree}^{{tree}}", *(f"{tree}:./{path}" for path in paths)])
    if answers[0][1] != "tree":
        raise GitError(f"git holds no tree {tree} in {root}")
    return {path: oid for path, (oid, kind) in zip(paths, answers[1:]) if kind == "blob"}


def _checked_objects(root: Path, names: list[str]) -> list[tuple[str, str]]:
    """(object id, type) per name, in order; ("", "missing") for a name git
    cannot resolve, whose answer line starts with the name, never an id."""
    read = _Started(root, ("cat-file", "--batch-check=%(objectname) %(objecttype)"), stdin=True)
    out = read.result("".join(f"{name}\n" for name in names).encode("utf-8", "surrogateescape"))
    return [_object_kind(line) for line in escaped(out).split("\n")[:len(names)]]


def _object_kind(line: str) -> tuple[str, str]:
    oid, _, kind = line.partition(" ")
    return (oid, kind) if _OBJECT_NAME.fullmatch(oid) else ("", "missing")


def _lone_blob(root: Path, tree: str, path: str) -> dict[str, str]:
    """One line-bearing name's blob id, from its `ls-tree` record, which
    carries the name as an argument instead of a request line."""
    listed = _git_paths(root, "--literal-pathspecs", "ls-tree", "-z", tree, "--", path)
    meta = listed[0].partition("\t")[0].split(" ") if listed else []
    return {path: meta[2]} if meta[1:2] == ["blob"] else {}
