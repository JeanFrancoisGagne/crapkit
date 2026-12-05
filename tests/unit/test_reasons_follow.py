"""`ReasonsFile.follow` and every marks writer keeping `crapkit-reasons.tsv` in step.

Covers:
- Hand table over `ReasonsFile.follow(prior_entries, written_entries, moves)`.
- Every marks writer at its command: prune (drop and `git mv` rename),
  `ratchet move OLD NEW`, `ratchet move --function`, `ratchet seed` (carried
  re-key and refused drop on coverage flip, with and without `--reason`),
  `verify` tighten (carried re-key and repaid drop), `verify --override`, and
  `hook-precommit` with `CRAPKIT_OVERRIDE_REASON` (new breach vs marked refusal).
- Absent sidecar rule: `follow` never creates `crapkit-reasons.tsv`.
- Two-branch `merge=union` followed by a write keeping both rows, sorted.
- Randomized writer-sequence property: sidecar keys stay a subset of marks keys.
"""
from __future__ import annotations

import codecs
import json
from pathlib import Path
import random
import subprocess
import sys

import pytest

from crapkit.cli import main
from crapkit.config import load_config_text
from crapkit.errors import ConfigError
from crapkit.ratchet import RatchetEntry, ScopeStamps, dump_ratchet, load_ratchet, running_stamp
from crapkit.ratchetfile import (REASONS_FILE, ReasonEntry, ReasonsFile, dump_reasons,
                                 reasons_path)
from crapkit.score import ScoredRow
from crapkit.store import SnapshotStore

MARKS = "crapkit-ratchet.tsv"
DATE = "2026-12-04"


def _m(path: str, name: str, crap: float = 20.0) -> RatchetEntry:
    return RatchetEntry(path, name, crap)


def _r(path: str, name: str, reason: str, crap: float = 20.0, date: str = DATE) -> ReasonEntry:
    return ReasonEntry(path, name, crap, reason, date)


# --- hand table over ReasonsFile.follow ---------------------------------------

FOLLOW_CASES = [
    pytest.param(
        [_m("a.py", "f( x )", 25.0)],
        [_m("a.py", "f( x )", 18.0)],
        (),
        [_r("a.py", "f( x )", "kept on tighten", 25.0)],
        [_r("a.py", "f( x )", "kept on tighten", 25.0)],
        id="tightened-key-kept-with-original-crap-and-date",
    ),
    pytest.param(
        [_m("a.py", "f( x )"), _m("a.py", "g( y )")],
        [_m("a.py", "f( x )")],
        (),
        [_r("a.py", "f( x )", "keep"), _r("a.py", "g( y )", "drop me")],
        [_r("a.py", "f( x )", "keep")],
        id="dropped-mark-drops-its-reason-row",
    ),
    pytest.param(
        [_m("a.py", "f( x )")],
        [_m("b.py", "f( x )")],
        [(("a.py", "f( x )"), ("b.py", "f( x )"))],
        [_r("a.py", "f( x )", "moved path")],
        [_r("b.py", "f( x )", "moved path")],
        id="explicit-path-move-repaths-row",
    ),
    pytest.param(
        [_m("old/a.py", "f( x )"), _m("old/sub/b.py", "g( y )")],
        [_m("new/a.py", "f( x )"), _m("new/sub/b.py", "g( y )")],
        {
            ("old/a.py", "f( x )"): ("new/a.py", "f( x )"),
            ("old/sub/b.py", "g( y )"): ("new/sub/b.py", "g( y )"),
        },
        [_r("old/a.py", "f( x )", "dir1"), _r("old/sub/b.py", "g( y )", "dir2")],
        [_r("new/a.py", "f( x )", "dir1"), _r("new/sub/b.py", "g( y )", "dir2")],
        id="explicit-directory-move-dict-repaths-all-rows",
    ),
    pytest.param(
        [_m("a.py", "old_fn( x )#2")],
        [_m("a.py", "new_fn( x , y )#2")],
        [(("a.py", "old_fn( x )#2"), ("a.py", "new_fn( x , y )#2"))],
        [_r("a.py", "old_fn( x )#2", "explicit twin rekey")],
        [_r("a.py", "new_fn( x , y )#2", "explicit twin rekey")],
        id="explicit-function-rekey-handles-name-change-and-twin",
    ),
    pytest.param(
        [_m("a.py", "f( x )")],
        [_m("a.py", "f( x , y )")],
        (),
        [_r("a.py", "f( x )", "carried via pair_moves")],
        [_r("a.py", "f( x , y )", "carried via pair_moves")],
        id="implicit-same-file-signature-carry-pairs-via-pair_moves",
    ),
    pytest.param(
        [_m("a.py", "f( x )")],
        [_m("a.py", "f( x , y )"), _m("a.py", "f( x , z )")],
        (),
        [_r("a.py", "f( x )", "ambiguous carry")],
        [],
        id="ambiguous-same-file-pair-moves-drops-instead-of-guessing",
    ),
    pytest.param(
        [_m("a.py", "f( x )")],
        [],
        [(("a.py", "f( x )"), ("a.py", "f( x , y )"))],
        [_r("a.py", "f( x )", "carried then repaid")],
        [],
        id="explicit-move-whose-target-left-marks-drops-row",
    ),
    pytest.param(
        [_m("a.py", "f( x )")],
        [_m("a.py", "f( x )")],
        [(("a.py", "f( x )"), ("a.py", "f( x , y )"))],
        [_r("a.py", "f( x )", "held carry stays")],
        [_r("a.py", "f( x )", "held carry stays")],
        id="held-carry-staying-at-old-key-keeps-old-row",
    ),
    pytest.param(
        [_m("a.py", "f( x )")],
        [_m("a.py", "f( x )")],
        (),
        [_r("a.py", "f( x )", "live"), _r("z.py", "ghost( )", "orphan")],
        [_r("a.py", "f( x )", "live")],
        id="orphan-row-absent-from-written-marks-is-dropped",
    ),
    pytest.param(
        [_m("a.py", "f( x )"), _m("b.py", "g( y )")],
        [_m("a.py", "f( x )"), _m("b.py", "g( y )")],
        (),
        [_r("b.py", "g( y )", "second"), _r("a.py", "f( x )", "first")],
        [_r("a.py", "f( x )", "first"), _r("b.py", "g( y )", "second")],
        id="unsorted-rows-are-sorted-by-path-and-long_name",
    ),
]


@pytest.mark.parametrize(("prior", "written", "moves", "before_rows", "expected"), FOLLOW_CASES)
def test_follow_hand_table(tmp_path, prior, written, moves, before_rows, expected):
    path = tmp_path / REASONS_FILE
    raw_lines = ["path\tlong_name\tcrap\treason\tdate"] + [
        f"{r.path}\t{r.long_name}\t{r.crap:.4f}\t{r.reason}\t{r.date}" for r in before_rows
    ]
    path.write_text("\n".join(raw_lines) + "\n", encoding="utf-8", newline="\n")

    sidecar = ReasonsFile.read(path)
    sidecar.follow(prior, written, moves)

    assert ReasonsFile.read(path).entries == expected


def test_follow_never_creates_absent_sidecar(tmp_path):
    path = tmp_path / REASONS_FILE
    sidecar = ReasonsFile.read(path)

    changed = sidecar.follow([_m("a.py", "f( x )")], [_m("b.py", "f( x )")],
                             [(("a.py", "f( x )"), ("b.py", "f( x )"))])

    assert changed is False
    assert not path.exists()


def test_follow_no_change_is_byte_identical_and_normalizes_crlf_and_refuses_bad_bytes(tmp_path):
    path = tmp_path / REASONS_FILE
    row = _r("a.py", "f( x )", "stable")
    canonical = dump_reasons([row])
    path.write_bytes(canonical.encode("utf-8"))

    assert ReasonsFile.read(path).follow([_m("a.py", "f( x )")], [_m("a.py", "f( x )")]) is False
    assert path.read_bytes() == canonical.encode("utf-8")

    # CRLF + UTF-8 BOM normalizes to UTF-8 LF on follow.
    path.write_bytes(codecs.BOM_UTF8 + canonical.replace("\n", "\r\n").encode("utf-8"))
    assert ReasonsFile.read(path).follow([_m("a.py", "f( x )")], [_m("a.py", "f( x )")]) is True
    assert path.read_bytes() == canonical.encode("utf-8")

    # Unreadable byte refuses when rows change.
    bad = b"path\tlong_name\tcrap\treason\tdate\na.py\tf( x )\t20.0000\tcaf\xe9\t2026-12-04\n"
    path.write_bytes(bad)
    with pytest.raises(ConfigError, match="U\\+FFFD"):
        ReasonsFile.read(path).follow([_m("a.py", "f( x )")], [])
    assert path.read_bytes() == bad


# --- command-level fixtures ---------------------------------------------------

def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.test",
         "-c", "commit.gpgsign=false", *args],
        cwd=repo, check=True, capture_output=True, text=True,
    ).stdout.strip()


def _commit_all(repo: Path, msg: str) -> str:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", msg)
    return _git(repo, "rev-parse", "HEAD")


def _alert_cmd(repo: Path) -> str:
    log = repo / "alerts.log"
    return (f'"{sys.executable}" -c '
            f'"import sys,pathlib; pathlib.Path(r\'{log}\').open(\'a\').write(sys.stdin.read())"')


def _knotty(name: str, args: str = "x", branches: int = 7) -> str:
    body = "".join(f"    if {args.split(',')[0].strip()} == {i}:\n        return {i}\n"
                   for i in range(1, branches + 1))
    return f"def {name}({args}):\n{body}    return 0\n"


def _simple(name: str, args: str = "x") -> str:
    return f"def {name}({args}):\n    return {args.split(',')[0].strip()}\n"


def _tool_versions(stamp: ScopeStamps) -> dict:
    return {
        "lizard": stamp.lizard,
        "scope_stamps": {
            name: {"analysis": s.analysis, "coverage": s.coverage}
            for name, s in stamp.scopes.items()
        },
    }


def _make_cc_repo(tmp_path: Path, files: dict[str, str], *, with_alert: bool = False) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    alert = f"alert_command = {json.dumps(_alert_cmd(repo))}\n" if with_alert else ""
    (repo / "crapkit.toml").write_text(
        f"[crapkit]\ntarget = 6\n{alert}\n"
        '[[scope]]\nname = "calc"\npaths = ["calc"]\n'
        'languages = ["python"]\ncoverage_optional = true\n',
        encoding="utf-8", newline="\n",
    )
    (repo / ".gitignore").write_text(".crapkit/\nalerts.log\n", encoding="utf-8", newline="\n")
    for rel, src in files.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(src, encoding="utf-8", newline="\n")
    _commit_all(repo, "init")
    return repo


def _record_run(repo: Path, commit: str, rows: list[ScoredRow]) -> int:
    cfg = load_config_text((repo / "crapkit.toml").read_text(encoding="utf-8"))
    stamp = running_stamp(cfg)
    (repo / ".crapkit").mkdir(exist_ok=True)
    store = SnapshotStore(repo / ".crapkit" / "crap.sqlite")
    try:
        return store.write_run(commit=commit, tool_versions=_tool_versions(stamp),
                               rows=rows, lanes={"calc": {"ok": True}}, kind="coverage")
    finally:
        store._conn.close()


def _row(path: str, name: str, crap: float, ccn: int = 8,
         *, start: int = 1, end: int = 10) -> ScoredRow:
    return ScoredRow("calc", path, name, start, end, ccn, ccn, ccn, 10, 1, 1, 0.0,
                     "measured", crap, "decompose", 0, 0)


def _write_marks(repo: Path, entries: list[RatchetEntry]) -> None:
    cfg = load_config_text((repo / "crapkit.toml").read_text(encoding="utf-8"))
    (repo / MARKS).write_text(
        dump_ratchet(entries, stamp=running_stamp(cfg), key_version=1, file_name=MARKS),
        encoding="utf-8", newline="\n",
    )


def _write_reasons(repo: Path, rows: list[ReasonEntry]) -> None:
    (repo / REASONS_FILE).write_text(dump_reasons(rows), encoding="utf-8", newline="\n")


def _run_cli(repo: Path, *args: str) -> int:
    return main([*args, "--repo", str(repo)])


# --- writer 1: prune (drop and git mv rename) ---------------------------------

def test_prune_drops_missing_row_repaths_git_mv_and_respects_absent_sidecar(tmp_path):
    repo = _make_cc_repo(tmp_path, {
        "calc/keep.py": _knotty("keep"),
        "calc/gone.py": _knotty("gone"),
    })
    first = _git(repo, "rev-parse", "HEAD")
    _record_run(repo, first, [
        _row("calc/keep.py", "keep( x )", 8.0),
        _row("calc/gone.py", "gone( x )", 8.0),
    ])
    _write_marks(repo, [_m("calc/keep.py", "keep( x )", 8.0), _m("calc/gone.py", "gone( x )", 8.0)])
    _write_reasons(repo, [
        _r("calc/keep.py", "keep( x )", "renamed debt", 8.0),
        _r("calc/gone.py", "gone( x )", "deleted debt", 8.0),
    ])
    _commit_all(repo, "marks and reasons")

    _git(repo, "mv", "calc/keep.py", "calc/moved.py")
    (repo / "calc/gone.py").unlink()
    second = _commit_all(repo, "rename keep and delete gone")
    _record_run(repo, second, [_row("calc/moved.py", "keep( x )", 8.0)])

    assert _run_cli(repo, "ratchet", "prune") == 0
    assert load_ratchet((repo / MARKS).read_text(encoding="utf-8")) == [_m("calc/moved.py", "keep( x )", 8.0)]
    assert ReasonsFile.read(repo / REASONS_FILE).entries == [
        _r("calc/moved.py", "keep( x )", "renamed debt", 8.0),
    ]

    # Prune on a repo with no sidecar leaves it absent.
    (repo / REASONS_FILE).unlink()
    assert _run_cli(repo, "ratchet", "prune") == 0
    assert not (repo / REASONS_FILE).exists()


# --- writer 2: ratchet move OLD NEW -------------------------------------------

def test_ratchet_move_repaths_reason_rows_and_never_creates_absent_sidecar(tmp_path):
    repo = _make_cc_repo(tmp_path, {"calc/a.py": _knotty("alpha"), "calc/sub/b.py": _knotty("beta")})
    _write_marks(repo, [_m("calc/a.py", "alpha( x )", 8.0), _m("calc/sub/b.py", "beta( x )", 9.0)])
    _write_reasons(repo, [
        _r("calc/a.py", "alpha( x )", "alpha debt", 8.0),
        _r("calc/sub/b.py", "beta( x )", "beta debt", 9.0),
    ])

    assert _run_cli(repo, "ratchet", "move", "calc/a.py", "calc/renamed.py") == 0
    assert ReasonsFile.read(repo / REASONS_FILE).entries == [
        _r("calc/renamed.py", "alpha( x )", "alpha debt", 8.0),
        _r("calc/sub/b.py", "beta( x )", "beta debt", 9.0),
    ]

    assert _run_cli(repo, "ratchet", "move", "calc/", "core/") == 0
    assert ReasonsFile.read(repo / REASONS_FILE).entries == [
        _r("core/renamed.py", "alpha( x )", "alpha debt", 8.0),
        _r("core/sub/b.py", "beta( x )", "beta debt", 9.0),
    ]

    # Without a sidecar, ratchet move leaves it absent.
    (repo / REASONS_FILE).unlink()
    assert _run_cli(repo, "ratchet", "move", "core/renamed.py", "core/final.py") == 0
    assert not (repo / REASONS_FILE).exists()


# --- writer 3: ratchet move --function ----------------------------------------

def test_ratchet_move_function_rekeys_reason_row_and_never_creates_absent_sidecar(tmp_path):
    repo = _make_cc_repo(tmp_path, {"calc/a.py": _knotty("alpha", "x, y=1")})
    _write_marks(repo, [_m("calc/a.py", "alpha( x )", 8.0)])
    _write_reasons(repo, [_r("calc/a.py", "alpha( x )", "signature debt", 8.0)])

    assert _run_cli(repo, "ratchet", "move", "--function", "calc/a.py", "alpha( x )", "alpha") == 0
    assert ReasonsFile.read(repo / REASONS_FILE).entries == [
        _r("calc/a.py", "alpha( x , y = 1 )", "signature debt", 8.0),
    ]

    # Without a sidecar, ratchet move --function leaves it absent.
    (repo / REASONS_FILE).unlink()
    (repo / "calc/a.py").write_text(_knotty("renamed", "x, y=1"), encoding="utf-8", newline="\n")
    assert _run_cli(repo, "ratchet", "move", "--function", "calc/a.py",
                    "alpha( x , y = 1 )", "renamed") == 0
    assert not (repo / REASONS_FILE).exists()


# --- writer 4: verify tighten (re-key carried mark and drop repaid mark) ------

def test_verify_tighten_rekeys_carried_row_drops_repaid_row_and_skips_absent_sidecar(tmp_path, monkeypatch):
    monkeypatch.delenv("CRAPKIT_OVERRIDE_REASON", raising=False)
    repo = _make_cc_repo(tmp_path, {
        "calc/a.py": _knotty("carry_me", "x"),
        "calc/b.py": _knotty("repay_me", "x"),
    })
    _write_marks(repo, [
        _m("calc/a.py", "carry_me( x )", 9.0),
        _m("calc/b.py", "repay_me( x )", 8.0),
    ])
    _write_reasons(repo, [
        _r("calc/a.py", "carry_me( x )", "carried reason", 9.0),
        _r("calc/b.py", "repay_me( x )", "repaid reason", 8.0),
    ])
    _commit_all(repo, "marks and reasons")
    assert _run_cli(repo, "coverage") == 0

    # Edit carry_me's signature (still over ceiling) and repay repay_me (under ceiling).
    (repo / "calc/a.py").write_text(_knotty("carry_me", "x, flag=False"), encoding="utf-8", newline="\n")
    (repo / "calc/b.py").write_text(_simple("repay_me", "x"), encoding="utf-8", newline="\n")
    _commit_all(repo, "carry signature and repay")

    assert _run_cli(repo, "verify") == 0
    assert load_ratchet((repo / MARKS).read_text(encoding="utf-8")) == [
        _m("calc/a.py", "carry_me( x , flag = False )", 8.0),
    ]
    assert ReasonsFile.read(repo / REASONS_FILE).entries == [
        _r("calc/a.py", "carry_me( x , flag = False )", "carried reason", 9.0),
    ]

    # Tighten with no sidecar leaves it absent.
    (repo / REASONS_FILE).unlink()
    (repo / "calc/a.py").write_text(_simple("carry_me", "x, flag=False"), encoding="utf-8", newline="\n")
    _commit_all(repo, "repay remaining")
    assert _run_cli(repo, "verify") == 0
    assert not (repo / REASONS_FILE).exists()


# --- writer 5: verify --override REASON ---------------------------------------

def test_verify_override_writes_reason_row_and_creates_sidecar_when_absent(tmp_path, monkeypatch):
    monkeypatch.delenv("CRAPKIT_OVERRIDE_REASON", raising=False)
    repo = _make_cc_repo(tmp_path, {"calc/a.py": _simple("ok")}, with_alert=True)
    assert _run_cli(repo, "coverage") == 0

    (repo / "calc/a.py").write_text(_simple("ok") + "\n" + _knotty("hotfix"), encoding="utf-8", newline="\n")
    _commit_all(repo, "hotfix breach")
    assert not (repo / REASONS_FILE).exists()

    assert _run_cli(repo, "verify", "--override", "emergency hotfix #412") == 0
    rows = ReasonsFile.read(repo / REASONS_FILE).entries
    assert [(r.path, r.long_name, r.crap, r.reason) for r in rows] == [
        ("calc/a.py", "hotfix( x )", 8.0, "emergency hotfix #412"),
    ]


# --- writer 6: hook-precommit CRAPKIT_OVERRIDE_REASON -------------------------

def test_hook_override_writes_and_stages_sidecar_while_marked_refusal_leaves_both_alone(tmp_path, monkeypatch):
    repo = _make_cc_repo(tmp_path, {"calc/a.py": _simple("ok")}, with_alert=True)
    monkeypatch.delenv("GIT_INDEX_FILE", raising=False)
    monkeypatch.setenv("CRAPKIT_OVERRIDE_REASON", "hook hotfix #99")

    # 1. New breach creates crapkit-reasons.tsv and stages both files.
    (repo / "calc/a.py").write_text(_knotty("hotfix", branches=7), encoding="utf-8", newline="\n")
    _git(repo, "add", "calc/a.py")
    assert _run_cli(repo, "hook-precommit") == 0

    staged = set(_git(repo, "diff", "--cached", "--name-only").splitlines())
    assert MARKS in staged
    assert REASONS_FILE in staged
    rows = ReasonsFile.read(repo / REASONS_FILE).entries
    assert [(r.path, r.long_name, r.crap, r.reason) for r in rows] == [
        ("calc/a.py", "hotfix( x )", 8.0, "hook hotfix #99"),
    ]

    _commit_all(repo, "commit granted breach")

    # 2. Marked refusal (function already marked at 8.0, grown to ccn 9): leaves both untouched & unstaged.
    marks_before = (repo / MARKS).read_bytes()
    reasons_before = (repo / REASONS_FILE).read_bytes()
    (repo / "calc/a.py").write_text(_knotty("hotfix", branches=8), encoding="utf-8", newline="\n")
    _git(repo, "add", "calc/a.py")
    monkeypatch.setenv("CRAPKIT_OVERRIDE_REASON", "marked refusal reason")

    assert _run_cli(repo, "hook-precommit") == 0
    staged_after = set(_git(repo, "diff", "--cached", "--name-only").splitlines())
    assert MARKS not in staged_after
    assert REASONS_FILE not in staged_after
    assert (repo / MARKS).read_bytes() == marks_before
    assert (repo / REASONS_FILE).read_bytes() == reasons_before


# --- writer 7: ratchet seed (re-key carried mark & drop refused mark) ---------

def _make_measured_repo(tmp_path: Path, files: dict[str, str]) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "crapkit.toml").write_text(
        '[crapkit]\ntarget = 6\n\n'
        '[[scope]]\nname = "calc"\npaths = ["calc"]\nlanguages = ["python"]\n\n'
        '[[lane]]\nname = "py"\ncommand = "python -c pass"\n'
        'artifact = "coverage/py.json"\nparser = "coveragepy"\nscopes = ["calc"]\n',
        encoding="utf-8", newline="\n",
    )
    (repo / ".gitignore").write_text(".crapkit/\n", encoding="utf-8", newline="\n")
    for rel, src in files.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(src, encoding="utf-8", newline="\n")
    _commit_all(repo, "init")
    return repo


def _write_cc_only_marks(repo: Path, entries: list[RatchetEntry]) -> None:
    cfg = load_config_text((repo / "crapkit.toml").read_text(encoding="utf-8"))
    stamp = running_stamp(cfg)
    cc_only = ScopeStamps(
        stamp.lizard,
        {"calc": stamp.scopes["calc"]._replace(coverage="cc-only")},
    )
    (repo / MARKS).write_text(
        dump_ratchet(entries, stamp=cc_only, key_version=1, file_name=MARKS),
        encoding="utf-8", newline="\n",
    )


def test_ratchet_seed_rekeys_carried_reason_and_skips_absent_sidecar(tmp_path, capsys):
    repo = _make_cc_repo(tmp_path, {"calc/a.py": _knotty("carry_me", "x", branches=8)})
    _write_marks(repo, [_m("calc/a.py", "carry_me( x )", 9.0)])
    _write_reasons(repo, [_r("calc/a.py", "carry_me( x )", "carried seed debt", 9.0)])
    _commit_all(repo, "marks and reasons")

    # Signature change + lower CRAP causes ratchet seed to tighten and re-key the carried mark.
    (repo / "calc/a.py").write_text(_knotty("carry_me", "x, flag=False", branches=7),
                                    encoding="utf-8", newline="\n")
    sha = _commit_all(repo, "rename signature and lower ccn")
    _record_run(repo, sha, [_row("calc/a.py", "carry_me( x , flag = False )", 8.0, ccn=8)])

    assert _run_cli(repo, "ratchet", "seed") == 0
    out = capsys.readouterr().out
    assert f"commit {MARKS} and {REASONS_FILE}" in out

    marks = load_ratchet((repo / MARKS).read_text(encoding="utf-8"))
    assert marks == [_m("calc/a.py", "carry_me( x , flag = False )", 8.0)]
    reasons = ReasonsFile.read(repo / REASONS_FILE).entries
    assert reasons == [_r("calc/a.py", "carry_me( x , flag = False )", "carried seed debt", 9.0)]
    assert {(r.path, r.long_name) for r in reasons} <= {(m.path, m.long_name) for m in marks}

    # Without a sidecar, ratchet seed re-keying leaves crapkit-reasons.tsv absent.
    (repo / REASONS_FILE).unlink()
    (repo / "calc/a.py").write_text(_knotty("carry_me", "x, flag=False, mode=1", branches=6),
                                    encoding="utf-8", newline="\n")
    sha2 = _commit_all(repo, "second signature edit")
    _record_run(repo, sha2, [_row("calc/a.py", "carry_me( x , flag = False , mode = 1 )", 7.0, ccn=7)])
    assert _run_cli(repo, "ratchet", "seed") == 0
    assert not (repo / REASONS_FILE).exists()


def test_ratchet_seed_coverage_flip_drops_refused_reason_with_no_new_marks(tmp_path):
    repo = _make_measured_repo(tmp_path, {
        "calc/ambig.py": _knotty("ambig", "x"),
        "calc/keep.py": _knotty("keep", "x"),
    })
    _write_cc_only_marks(repo, [
        _m("calc/ambig.py", "ambig( x )", 8.0),
        _m("calc/keep.py", "keep( x )", 8.0),
    ])
    _write_reasons(repo, [
        _r("calc/ambig.py", "ambig( x )", "refused debt", 8.0),
        _r("calc/keep.py", "keep( x )", "kept debt", 8.0),
    ])
    _commit_all(repo, "cc-only marks and reasons")

    # Coverage flip: ambig splits into two under-ceiling twins (refused -> dropped),
    # while keep rises under measured coverage; no new marks require --reason.
    (repo / "calc/ambig.py").write_text(
        _simple("ambig", "x, y=1") + "\n" + _simple("ambig", "x, y=1"),
        encoding="utf-8", newline="\n",
    )
    sha = _commit_all(repo, "twins under ceiling")
    _record_run(repo, sha, [
        _row("calc/ambig.py", "ambig( x , y = 1 )", 2.0, ccn=1, start=1, end=3),
        _row("calc/ambig.py", "ambig( x , y = 1 )", 2.0, ccn=1, start=4, end=6),
        _row("calc/keep.py", "keep( x )", 12.0, ccn=8, start=1, end=10),
    ])

    assert _run_cli(repo, "ratchet", "seed") == 0
    marks = load_ratchet((repo / MARKS).read_text(encoding="utf-8"))
    assert marks == [_m("calc/keep.py", "keep( x )", 12.0)]
    reasons = ReasonsFile.read(repo / REASONS_FILE).entries
    assert reasons == [_r("calc/keep.py", "keep( x )", "kept debt", 8.0)]
    assert {(r.path, r.long_name) for r in reasons} <= {(m.path, m.long_name) for m in marks}


def test_ratchet_seed_with_reason_follows_rekeyed_and_dropped_marks_together(tmp_path):
    repo = _make_measured_repo(tmp_path, {
        "calc/carry.py": _knotty("carry_fn", "x"),
        "calc/refused.py": _knotty("ambig", "x"),
    })
    _write_cc_only_marks(repo, [
        _m("calc/carry.py", "carry_fn( x )", 8.0),
        _m("calc/refused.py", "ambig( x )", 8.0),
    ])
    _write_reasons(repo, [
        _r("calc/carry.py", "carry_fn( x )", "original carried reason", 8.0),
        _r("calc/refused.py", "ambig( x )", "original refused reason", 8.0),
    ])
    _commit_all(repo, "cc-only marks and reasons")

    # Coverage flip with:
    # 1. carry_fn re-keyed via signature change + rise,
    # 2. ambig refused and dropped (replaced by two over-ceiling twins),
    # 3. brand_new added in a new file -> requires --reason and exercises follow_merged.
    (repo / "calc/carry.py").write_text(_knotty("carry_fn", "x, y=1"), encoding="utf-8", newline="\n")
    (repo / "calc/refused.py").write_text(
        _knotty("ambig", "x, y=1") + "\n" + _knotty("ambig", "x, y=1"),
        encoding="utf-8", newline="\n",
    )
    (repo / "calc/fresh.py").write_text(_knotty("brand_new", "x"), encoding="utf-8", newline="\n")
    sha = _commit_all(repo, "flip plus carry, twins, and brand_new")
    _record_run(repo, sha, [
        _row("calc/carry.py", "carry_fn( x , y = 1 )", 16.0, ccn=8, start=1, end=10),
        _row("calc/refused.py", "ambig( x , y = 1 )", 20.0, ccn=8, start=1, end=10),
        _row("calc/refused.py", "ambig( x , y = 1 )", 20.0, ccn=8, start=12, end=22),
        _row("calc/fresh.py", "brand_new( x )", 30.0, ccn=8, start=1, end=10),
    ])

    assert _run_cli(repo, "ratchet", "seed", "--reason", "flip and new debt") == 0
    marks = load_ratchet((repo / MARKS).read_text(encoding="utf-8"))
    mark_keys = {(m.path, m.long_name) for m in marks}
    assert mark_keys == {
        ("calc/carry.py", "carry_fn( x , y = 1 )"),
        ("calc/fresh.py", "brand_new( x )"),
        ("calc/refused.py", "ambig( x , y = 1 )"),
        ("calc/refused.py", "ambig( x , y = 1 )#2"),
    }

    reasons = ReasonsFile.read(repo / REASONS_FILE).entries
    reason_keys = {(r.path, r.long_name) for r in reasons}
    assert reason_keys <= mark_keys
    assert ("calc/carry.py", "carry_fn( x )") not in reason_keys
    assert ("calc/refused.py", "ambig( x )") not in reason_keys
    assert [(r.path, r.long_name, r.crap, r.reason) for r in reasons] == [
        ("calc/carry.py", "carry_fn( x , y = 1 )", 8.0, "original carried reason"),
        ("calc/fresh.py", "brand_new( x )", 30.0, "flip and new debt"),
        ("calc/refused.py", "ambig( x , y = 1 )", 20.0, "flip and new debt"),
        ("calc/refused.py", "ambig( x , y = 1 )#2", 20.0, "flip and new debt"),
    ]
    assert reasons[0].date == DATE


# --- merge=union + next write sorts both rows ---------------------------------

def test_two_branches_merge_union_keeps_both_reasons_and_next_write_sorts_them(tmp_path):
    repo = _make_cc_repo(tmp_path, {"calc/base.py": _simple("base")})
    (repo / ".gitattributes").write_text(
        f"{REASONS_FILE} merge=union\n", encoding="utf-8", newline="\n",
    )
    _write_marks(repo, [])
    _commit_all(repo, "seed empty marks and attributes")

    # Branch B adds z.py (sorts AFTER a.py) with a reason.
    _git(repo, "checkout", "-q", "-b", "branch-b")
    (repo / "calc/z.py").write_text(_knotty("zeta"), encoding="utf-8", newline="\n")
    _commit_all(repo, "add zeta")
    assert _run_cli(repo, "coverage") == 0
    assert _run_cli(repo, "ratchet", "seed", "--reason", "zeta reason") == 0
    _commit_all(repo, "seed zeta")

    # Main adds a.py (sorts BEFORE z.py) with a reason.
    _git(repo, "checkout", "-q", "main")
    (repo / "calc/a.py").write_text(_knotty("alpha"), encoding="utf-8", newline="\n")
    _commit_all(repo, "add alpha")
    assert _run_cli(repo, "coverage") == 0
    assert _run_cli(repo, "ratchet", "seed", "--reason", "alpha reason") == 0
    _commit_all(repo, "seed alpha")

    # Merge branch-b into main: git merge=union merges the sidecar without conflict;
    # combine the marks file so both marks are present, then run the next write.
    _git(repo, "checkout", "-q", "branch-b")
    merge = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.test",
         "-c", "commit.gpgsign=false", "merge", "--no-commit", "main"],
        cwd=repo, capture_output=True, text=True,
    )
    # Even if crapkit-ratchet.tsv conflicted without a custom merge driver, crapkit-reasons.tsv merged cleanly.
    unmerged = set(_git(repo, "diff", "--name-only", "--diff-filter=U").splitlines())
    assert REASONS_FILE not in unmerged, merge.stderr
    _write_marks(repo, [_m("calc/a.py", "alpha( x )", 8.0), _m("calc/z.py", "zeta( x )", 8.0)])
    _git(repo, "add", MARKS, REASONS_FILE)
    _git(repo, "commit", "-q", "-m", "merged both")

    # Confirm both rows survived the merge (in branch-b then main order, i.e. unsorted before next write).
    raw_before = (repo / REASONS_FILE).read_text(encoding="utf-8")
    assert "zeta reason" in raw_before and "alpha reason" in raw_before
    assert raw_before.index("zeta reason") < raw_before.index("alpha reason")

    # Next write (prune) keeps both rows and sorts the sidecar by (path, long_name).
    assert _run_cli(repo, "coverage") == 0
    assert _run_cli(repo, "ratchet", "prune") == 0
    final_rows = ReasonsFile.read(repo / REASONS_FILE).entries
    assert [(r.path, r.long_name, r.reason) for r in final_rows] == [
        ("calc/a.py", "alpha( x )", "alpha reason"),
        ("calc/z.py", "zeta( x )", "zeta reason"),
    ]


# --- property test: random writer sequences keep sidecar keys <= marks keys ---

@pytest.mark.parametrize("seed", list(range(25)))
def test_random_writer_sequences_keep_sidecar_keys_subset_of_marks_keys(tmp_path, seed):
    rng = random.Random(seed)
    marks_path = tmp_path / MARKS
    sidecar_path = reasons_path(marks_path)
    marks: dict[tuple[str, str], RatchetEntry] = {}
    counter = 0

    for step in range(25):
        action = rng.choice(["seed_reason", "add_no_reason", "drop", "repath",
                             "rekey_explicit", "rekey_implicit", "tighten", "merge_union"])
        prior = list(marks.values())

        if action == "seed_reason" or not marks:
            counter += 1
            key = (f"pkg/m{rng.randint(1, 4)}.py", f"fn{counter}( x )")
            entry = _m(key[0], key[1], round(rng.uniform(7.0, 50.0), 4))
            marks[key] = entry
            written = sorted(marks.values(), key=lambda e: (e.path, e.long_name))
            sidecar = ReasonsFile.read(sidecar_path)
            sidecar.publish(sidecar.merged([entry], f"reason {step}", DATE))
        elif action == "add_no_reason":
            counter += 1
            key = (f"pkg/m{rng.randint(1, 4)}.py", f"held{counter}( x )")
            marks[key] = _m(key[0], key[1], round(rng.uniform(7.0, 50.0), 4))
            written = sorted(marks.values(), key=lambda e: (e.path, e.long_name))
            ReasonsFile.read(sidecar_path).follow(prior, written)
        elif action == "drop":
            victim = rng.choice(sorted(marks))
            marks.pop(victim)
            written = sorted(marks.values(), key=lambda e: (e.path, e.long_name))
            ReasonsFile.read(sidecar_path).follow(prior, written)
        elif action == "repath":
            old_key = rng.choice(sorted(marks))
            new_path = f"pkg/moved{counter}.py"
            counter += 1
            new_key = (new_path, old_key[1])
            if new_key not in marks:
                entry = marks.pop(old_key)
                marks[new_key] = entry._replace(path=new_path)
                written = sorted(marks.values(), key=lambda e: (e.path, e.long_name))
                ReasonsFile.read(sidecar_path).follow(prior, written, [(old_key, new_key)])
        elif action == "rekey_explicit":
            old_key = rng.choice(sorted(marks))
            counter += 1
            new_name = f"renamed{counter}( x , y )"
            new_key = (old_key[0], new_name)
            entry = marks.pop(old_key)
            marks[new_key] = entry._replace(long_name=new_name)
            written = sorted(marks.values(), key=lambda e: (e.path, e.long_name))
            ReasonsFile.read(sidecar_path).follow(prior, written, [(old_key, new_key)])
        elif action == "rekey_implicit":
            old_key = rng.choice(sorted(marks))
            bare = old_key[1].split("(")[0]
            counter += 1
            new_name = f"{bare}( x , p{counter} )"
            new_key = (old_key[0], new_name)
            entry = marks.pop(old_key)
            marks[new_key] = entry._replace(long_name=new_name)
            written = sorted(marks.values(), key=lambda e: (e.path, e.long_name))
            ReasonsFile.read(sidecar_path).follow(prior, written)
        elif action == "tighten":
            target_key = rng.choice(sorted(marks))
            if rng.random() < 0.5:
                marks.pop(target_key)
            else:
                e = marks[target_key]
                marks[target_key] = e._replace(crap=max(6.5, round(e.crap - 1.0, 4)))
            written = sorted(marks.values(), key=lambda e: (e.path, e.long_name))
            ReasonsFile.read(sidecar_path).follow(prior, written)
        else:
            # Simulate a merge=union duplicate/unsorted line followed by a follow write.
            if sidecar_path.exists():
                existing = sidecar_path.read_text(encoding="utf-8")
                extra = f"pkg/orphan.py\tghost{step}( )\t9.0000\tstale\t{DATE}\n"
                sidecar_path.write_text(existing + extra, encoding="utf-8", newline="\n")
            written = sorted(marks.values(), key=lambda e: (e.path, e.long_name))
            ReasonsFile.read(sidecar_path).follow(prior, written)

        if sidecar_path.exists():
            rows = ReasonsFile.read(sidecar_path).entries
            sidecar_keys = [(r.path, r.long_name) for r in rows]
            assert set(sidecar_keys) <= set(marks.keys())
            assert sidecar_keys == sorted(sidecar_keys)
