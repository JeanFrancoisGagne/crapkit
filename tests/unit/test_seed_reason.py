"""`ratchet seed --reason TEXT` refusal, sidecar writes, and verify display.

Covers the refusal table over (reference commit's functions, run rows, prior
marks, flags), `--scope` and the cc-only-to-measured coverage flip, carried
functions, dirty-run pass-over and `--baseline ID`, invalid `--reason` values
(blank, whitespace, tab, newline), `--reason` refusal on non-seed actions,
`--help` phrase contract under colour-free COLUMNS=80, and verify's text and
JSON reason fields.
"""
from __future__ import annotations

import argparse
import subprocess
from pathlib import Path

import pytest

from crapkit import ratchet, verify
from crapkit.cli.parser import build_parser
from crapkit.cli.ratchet_cmds import cmd_ratchet
from crapkit.config import load_config_text
from crapkit.errors import ConfigError
from crapkit.ratchet import RatchetEntry, ScopeStamps, dump_ratchet, running_stamp
from crapkit.ratchetfile import REASONS_FILE, ReasonsFile, dump_reasons
from crapkit.score import ScoredRow
from crapkit.store import SnapshotStore
from crapkit.verify import AddedMark

MARKS = "crapkit-ratchet.tsv"
TWO_SCOPE_CONFIG = """[crapkit]
target = 6

[[scope]]
name = "api"
paths = ["api"]
languages = ["python"]

[[scope]]
name = "web"
paths = ["web"]
languages = ["typescript"]

[[lane]]
name = "py"
command = "python -c pass"
artifact = "coverage/py.json"
parser = "coveragepy"
scopes = ["api"]

[[lane]]
name = "ui"
command = "python -c pass"
artifact = "coverage/ui.json"
parser = "istanbul"
scopes = ["web"]
"""

SINGLE_CONFIG = """[crapkit]
target = 6

[[scope]]
name = "calc"
paths = ["calc"]
languages = ["python"]
coverage_optional = true
"""

LEGACY_PY = (
    "def legacy(x):\n"
    + "".join(f"    if x == {i}:\n        return {i}\n" for i in range(1, 8))
    + "    return 0\n"
)
FRESH_PY = (
    "def fresh(a, b):\n"
    + "".join(f"    if a == {i}:\n        return {i}\n" for i in range(1, 5))
    + "".join(f"    if b == {i}:\n        return {i + 4}\n" for i in range(1, 4))
    + "    return 0\n"
)
WEB_HELD_TS = (
    "export function render(x: number) {\n"
    + "".join(f"  if (x === {i}) return {i};\n" for i in range(1, 8))
    + "  return 0;\n}\n"
    "export function format(y: number) {\n"
    + "".join(f"  if (y === {i}) return {i};\n" for i in range(1, 8))
    + "  return 0;\n}\n"
)
WEB_NEW_TS = (
    "export function widget(a: number, b: number) {\n"
    + "".join(f"  if (a === {i}) return {i};\n" for i in range(1, 5))
    + "".join(f"  if (b === {i}) return {i + 4};\n" for i in range(1, 4))
    + "  return 0;\n}\n"
)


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


def _row(scope: str, path: str, name: str, crap: float, ccn: int = 8) -> ScoredRow:
    return ScoredRow(scope, path, name, 1, 10, ccn, ccn, ccn, 10, 1, 1, 0.0,
                     "measured", crap, "decompose", 0, 0)


def _tool_versions(stamp: ScopeStamps) -> dict:
    return {
        "lizard": stamp.lizard,
        "scope_stamps": {
            name: {"analysis": s.analysis, "coverage": s.coverage}
            for name, s in stamp.scopes.items()
        },
    }


def _store_run(repo: Path, commit: str, stamp: ScopeStamps, rows: list[ScoredRow], *,
               dirty: bool = False) -> int:
    (repo / ".crapkit").mkdir(exist_ok=True)
    store = SnapshotStore(repo / ".crapkit" / "crap.sqlite")
    return store.write_run(commit=commit, tool_versions=_tool_versions(stamp),
                           rows=rows, lanes={}, kind="coverage", dirty=dirty)


def _seed_args(repo: Path, *, reason: str | None = None, scope: str | None = None,
               baseline: int | None = None, action: str = "seed") -> argparse.Namespace:
    return argparse.Namespace(
        action=action, files=[], baseline=baseline, scope=scope, reason=reason,
        function=None, json=False, enforce=False, repo=str(repo),
    )


def _init_repo(tmp_path: Path, files: dict[str, str], config: str = SINGLE_CONFIG) -> tuple[Path, object, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    for rel, content in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8", newline="\n")
    (repo / "crapkit.toml").write_text(config, encoding="utf-8", newline="\n")
    (repo / ".gitignore").write_text(".crapkit/\n", encoding="utf-8", newline="\n")
    _git(repo, "init", "-q", "-b", "main")
    sha = _commit_all(repo, "init")
    return repo, load_config_text(config, root=repo), sha


# --- hand table over (reference commit, run rows, prior marks, flags) ---

@pytest.mark.parametrize("case, commit_marks, prior_entries, add_files, run_rows, reason, expect_refused, expect_sidecar", [
    pytest.param(
        "first-seed-no-committed-marks-file",
        False, [], {},
        [_row("calc", "calc/new.py", "fresh( a , b )", 72.0)],
        None, [], [],
        id="no-committed-marks-all-held",
    ),
    pytest.param(
        "held-function-at-reference-commit-needs-no-reason",
        True, [], {},
        [_row("calc", "calc/base.py", "legacy( x )", 8.0)],
        None, [], [],
        id="held-function-no-reason",
    ),
    pytest.param(
        "new-function-without-reason-refuses",
        True, [RatchetEntry("calc/base.py", "legacy( x )", 8.0)],
        {"calc/new.py": FRESH_PY},
        [_row("calc", "calc/base.py", "legacy( x )", 8.0),
         _row("calc", "calc/new.py", "fresh( a , b )", 72.0)],
        None,
        ["calc/new.py fresh( a , b ) 72.0"],
        [],
        id="new-function-refused",
    ),
    pytest.param(
        "new-function-with-reason-writes-sidecar-only-for-new",
        True, [],
        {"calc/new.py": FRESH_PY},
        [_row("calc", "calc/base.py", "legacy( x )", 8.0),
         _row("calc", "calc/new.py", "fresh( a , b )", 72.0)],
        "spike, split in #12",
        [],
        [("calc/new.py", "fresh( a , b )", 72.0, "spike, split in #12")],
        id="new-and-held-with-reason-writes-new-only",
    ),
    pytest.param(
        "carried-signature-edit-does-not-refuse",
        True, [RatchetEntry("calc/base.py", "legacy( x )", 8.0)],
        {"calc/base.py": LEGACY_PY.replace("def legacy(x):", "def legacy(x, y=0):")},
        [_row("calc", "calc/base.py", "legacy( x , y = 0 )", 8.0)],
        None, [], [],
        id="carried-function-not-refused",
    ),
])
def test_seed_reason_table(tmp_path, capsys, case, commit_marks, prior_entries, add_files,
                           run_rows, reason, expect_refused, expect_sidecar):
    repo, cfg, sha = _init_repo(tmp_path, {"calc/base.py": LEGACY_PY})
    stamp = running_stamp(cfg)
    if commit_marks:
        marks_text = dump_ratchet(prior_entries, stamp=stamp, key_version=1, file_name=MARKS)
        (repo / MARKS).write_text(marks_text, encoding="utf-8", newline="\n")
        sha = _commit_all(repo, "commit marks")
    if add_files:
        for rel, content in add_files.items():
            p = repo / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8", newline="\n")
        sha = _commit_all(repo, "branch edit")
    _store_run(repo, sha, stamp, run_rows)
    marks_before = (repo / MARKS).read_bytes() if (repo / MARKS).exists() else None
    reasons_before = (repo / REASONS_FILE).read_bytes() if (repo / REASONS_FILE).exists() else None

    if expect_refused:
        with pytest.raises(ConfigError) as exc_info:
            cmd_ratchet(_seed_args(repo, reason=reason))
        msg = str(exc_info.value)
        for line in expect_refused:
            assert line in msg
        assert "--reason TEXT" in msg
        assert ((repo / MARKS).read_bytes() if (repo / MARKS).exists() else None) == marks_before
        assert ((repo / REASONS_FILE).read_bytes() if (repo / REASONS_FILE).exists() else None) == reasons_before
    else:
        assert cmd_ratchet(_seed_args(repo, reason=reason)) == 0
        if expect_sidecar:
            rows = ReasonsFile.read(repo / REASONS_FILE).entries
            assert [(r.path, r.long_name, r.crap, r.reason) for r in rows] == expect_sidecar
            assert all(len(r.date) == 10 and r.date[4] == "-" and r.date[7] == "-" for r in rows)
        else:
            assert not (repo / REASONS_FILE).exists()


def test_seed_scope_web_refuses_new_without_reason_and_keeps_api_byte_identical(tmp_path):
    repo, cfg, _ = _init_repo(tmp_path, {"api/a.py": LEGACY_PY, "web/ui.ts": WEB_HELD_TS},
                              config=TWO_SCOPE_CONFIG)
    stamp = running_stamp(cfg)
    api_mark = RatchetEntry("api/a.py", "legacy( x )", 72.0)
    web_mark = RatchetEntry("web/ui.ts", "render", 40.0)
    # Give api an older analysis number in the marks file to prove api's stamp line stays byte-identical.
    api_older = ScopeStamps(
        stamp.lizard,
        {
            "api": stamp.scopes["api"]._replace(
                analysis={"python": stamp.scopes["api"].analysis["python"] - 1}
            ),
            "web": stamp.scopes["web"],
        },
    )
    marks_text = dump_ratchet([api_mark, web_mark], stamp=api_older, key_version=1, file_name=MARKS)
    (repo / MARKS).write_text(marks_text, encoding="utf-8", newline="\n")
    _commit_all(repo, "commit marks")

    (repo / "web" / "new.ts").write_text(WEB_NEW_TS, encoding="utf-8", newline="\n")
    sha = _commit_all(repo, "add web widget")
    rows = [
        _row("api", "api/a.py", "legacy( x )", 50.0),
        _row("web", "web/ui.ts", "render", 40.0),
        _row("web", "web/new.ts", "widget", 72.0),
    ]
    _store_run(repo, sha, stamp, rows)
    before_bytes = (repo / MARKS).read_bytes()

    with pytest.raises(ConfigError) as exc_info:
        cmd_ratchet(_seed_args(repo, scope="web"))
    assert "web/new.ts widget 72.0" in str(exc_info.value)
    assert "--reason TEXT" in str(exc_info.value)
    assert (repo / MARKS).read_bytes() == before_bytes
    assert not (repo / REASONS_FILE).exists()

    assert cmd_ratchet(_seed_args(repo, scope="web", reason="ui prototype")) == 0
    after_lines = (repo / MARKS).read_text(encoding="utf-8").splitlines()
    before_lines = before_bytes.decode("utf-8").splitlines()
    # api's stamp line and mark line are byte-identical
    api_stamp_before = next(ln for ln in before_lines if ln.startswith("#scope\tapi\t"))
    api_stamp_after = next(ln for ln in after_lines if ln.startswith("#scope\tapi\t"))
    assert api_stamp_after == api_stamp_before
    assert "api/a.py\tlegacy( x )\t72.0000" in after_lines
    assert "web/new.ts\twidget\t72.0000" in after_lines

    reason_rows = ReasonsFile.read(repo / REASONS_FILE).entries
    assert [(r.path, r.long_name, r.crap, r.reason) for r in reason_rows] == [
        ("web/new.ts", "widget", 72.0, "ui prototype"),
    ]


def test_coverage_flip_raises_held_marks_and_requires_reason_only_for_new_function(tmp_path, capsys):
    repo, cfg, _ = _init_repo(tmp_path, {"api/a.py": LEGACY_PY, "web/ui.ts": WEB_HELD_TS},
                              config=TWO_SCOPE_CONFIG)
    stamp = running_stamp(cfg)
    # Recorded marks had web as cc-only; now web flips to istanbul measured.
    cc_only_stamp = ScopeStamps(
        stamp.lizard,
        {"api": stamp.scopes["api"], "web": stamp.scopes["web"]._replace(coverage="cc-only")},
    )
    prior = [
        RatchetEntry("api/a.py", "legacy( x )", 72.0),
        RatchetEntry("web/ui.ts", "format", 8.0),
        RatchetEntry("web/ui.ts", "render", 8.0),
    ]
    (repo / MARKS).write_text(dump_ratchet(prior, stamp=cc_only_stamp, key_version=1, file_name=MARKS),
                              encoding="utf-8", newline="\n")
    _commit_all(repo, "commit cc-only marks")

    (repo / "web" / "new.ts").write_text(WEB_NEW_TS, encoding="utf-8", newline="\n")
    sha = _commit_all(repo, "add new web widget")
    rows = [
        _row("api", "api/a.py", "legacy( x )", 72.0),
        _row("web", "web/ui.ts", "format", 24.0),
        _row("web", "web/ui.ts", "render", 32.0),
        _row("web", "web/new.ts", "widget", 72.0),
    ]
    _store_run(repo, sha, stamp, rows)
    before = (repo / MARKS).read_bytes()

    with pytest.raises(ConfigError) as exc_info:
        cmd_ratchet(_seed_args(repo, scope="web"))
    msg = str(exc_info.value)
    assert "web/new.ts widget 72.0" in msg
    assert "render" not in msg and "format" not in msg
    assert (repo / MARKS).read_bytes() == before
    assert not (repo / REASONS_FILE).exists()

    assert cmd_ratchet(_seed_args(repo, scope="web", reason="flip + new widget")) == 0
    out = capsys.readouterr().out
    assert "raised 2" in out
    assert "added 1, tightened 0" in out
    entries = { (e.path, e.long_name): e.crap for e in ratchet.load_ratchet((repo / MARKS).read_text(encoding="utf-8")) }
    assert entries[("web/ui.ts", "format")] == 24.0
    assert entries[("web/ui.ts", "render")] == 32.0
    assert entries[("web/new.ts", "widget")] == 72.0
    reason_rows = ReasonsFile.read(repo / REASONS_FILE).entries
    assert [(r.path, r.long_name, r.crap, r.reason) for r in reason_rows] == [
        ("web/new.ts", "widget", 72.0, "flip + new widget"),
    ]


def test_dirty_run_is_passed_over_and_baseline_id_reaches_reason_refusal(tmp_path, capsys):
    repo, cfg, sha = _init_repo(tmp_path, {"calc/base.py": LEGACY_PY})
    stamp = running_stamp(cfg)
    prior = [RatchetEntry("calc/base.py", "legacy( x )", 8.0)]
    (repo / MARKS).write_text(dump_ratchet(prior, stamp=stamp, key_version=1, file_name=MARKS),
                              encoding="utf-8", newline="\n")
    sha = _commit_all(repo, "commit marks")
    clean_id = _store_run(repo, sha, stamp, [_row("calc", "calc/base.py", "legacy( x )", 8.0)], dirty=False)
    # Uncommitted new file measured by a dirty run
    (repo / "calc" / "new.py").write_text(FRESH_PY, encoding="utf-8", newline="\n")
    dirty_id = _store_run(
        repo, sha, stamp,
        [_row("calc", "calc/base.py", "legacy( x )", 8.0),
         _row("calc", "calc/new.py", "fresh( a , b )", 72.0)],
        dirty=True,
    )

    # Plain seed passes over the dirty run and names it on stderr; clean run adds nothing.
    assert cmd_ratchet(_seed_args(repo)) == 0
    captured = capsys.readouterr()
    assert f"run {dirty_id} measured uncommitted edits" in captured.err
    assert f"vs run {clean_id}" in captured.out

    # --baseline ID naming the dirty run reaches the --reason refusal.
    with pytest.raises(ConfigError) as exc_info:
        cmd_ratchet(_seed_args(repo, baseline=dirty_id))
    assert "calc/new.py fresh( a , b ) 72.0" in str(exc_info.value)
    assert "--reason TEXT" in str(exc_info.value)


@pytest.mark.parametrize("bad_reason, expected_fragment", [
    ("", "blank"),
    ("   ", "blank"),
    ("a\tb", "tab"),
    ("line1\nline2", "newline"),
    ("line1\r\nline2", "newline"),
])
def test_invalid_reason_exits_3_before_any_write(tmp_path, bad_reason, expected_fragment):
    repo, cfg, sha = _init_repo(tmp_path, {"calc/base.py": LEGACY_PY})
    stamp = running_stamp(cfg)
    _store_run(repo, sha, stamp, [_row("calc", "calc/base.py", "legacy( x )", 8.0)])

    with pytest.raises(ConfigError) as exc_info:
        cmd_ratchet(_seed_args(repo, reason=bad_reason))
    assert expected_fragment in str(exc_info.value).lower()
    assert not (repo / MARKS).exists()
    assert not (repo / REASONS_FILE).exists()


@pytest.mark.parametrize("action", ["prune", "merge", "move", "report"])
def test_reason_refused_on_non_seed_actions_naming_seed(tmp_path, action):
    with pytest.raises(ConfigError) as exc_info:
        cmd_ratchet(_seed_args(tmp_path, action=action, reason="why"))
    msg = str(exc_info.value)
    assert "--reason" in msg
    assert "only seed does" in msg


def test_ratchet_help_names_reason_flag_under_colour_free_columns_80():
    """Phrase assertion under tests/conftest.py's colour-free COLUMNS=80."""
    parser = build_parser()
    subs = [a for a in parser._actions if isinstance(a, argparse._SubParsersAction)]
    help_text = subs[0].choices["ratchet"].format_help()
    flat = " ".join(help_text.split())

    assert "\x1b[" not in help_text
    assert "--reason TEXT" in flat
    assert "seed only:" in flat
    assert "verify and the pull-request comment show it" in flat


def test_verify_added_marks_quotes_reason_in_text_and_json():
    found = verify.added_marks(
        {},
        {("calc/new.py", "fresh( a , b )"): 72.0, ("calc/old.py", "legacy( x )"): 8.0},
        [],
        {("calc/old.py", "legacy( x )")},
        reasons={("calc/new.py", "fresh( a , b )"): "spike, split in #12"},
    )
    assert found == [
        AddedMark("calc/new.py", "fresh( a , b )", "fresh( a , b )", 72.0, False, "spike, split in #12", False),
        AddedMark("calc/old.py", "legacy( x )", "legacy( x )", 8.0, True, None, False),
    ]

    verdict = verify.Verdict.passing()._replace(added_marks=tuple(found))
    lines = verify.text_lines(verdict)
    assert lines == [
        '  MARKED ON THIS BRANCH  calc/new.py  fresh( a , b ) 72.0 (new function)  "spike, split in #12"',
        "  MARKED ON THIS BRANCH  calc/old.py  legacy( x ) 8.0 (held at the baseline commit)",
    ]
    items = verify.finding_items(verdict)
    assert [i["reason"] for i in items] == ["spike, split in #12", None]


def test_new_seed_marks_handles_untracked_and_no_additions():
    existing = [RatchetEntry("calc/a.py", "legacy( x )", 10.0)]
    fresh = [_row("calc", "calc/a.py", "legacy( x )", 10.0),
             _row("calc", "calc/new.py", "fresh( a , b )", 72.0)]
    seeded = [*existing, RatchetEntry("calc/new.py", "fresh( a , b )", 72.0)]

    # With no committed marks file (held=None), every function counts as held.
    assert ratchet.new_seed_marks(existing, seeded, fresh, None) == []
    # When seed adds no new marks beyond prior, nothing needs a reason.
    assert ratchet.new_seed_marks(existing, existing, fresh, set()) == []
    # With a committed marks file, only unheld newly added marks are returned.
    assert ratchet.new_seed_marks(existing, seeded, fresh, {("calc/a.py", "legacy( x )")}) == [
        RatchetEntry("calc/new.py", "fresh( a , b )", 72.0),
    ]


def test_read_reasons_falls_back_to_committed_blob_and_ignores_git_error(tmp_path, monkeypatch):
    from crapkit.cli.verifying import _read_reasons
    from crapkit.errors import GitError
    from crapkit import gitio

    repo, _cfg, _sha = _init_repo(tmp_path, {"calc/base.py": LEGACY_PY})
    sidecar_text = dump_reasons([
        ReasonsFile.committed(
            repo / REASONS_FILE,
            b"path\tlong_name\tcrap\treason\tdate\ncalc/new.py\tfresh( a , b )\t72.0000\tcommitted why\t2026-12-04\n",
        ).entries[0]
    ])
    (repo / REASONS_FILE).write_text(sidecar_text, encoding="utf-8", newline="\n")
    committed_sha = _commit_all(repo, "commit reasons")
    (repo / REASONS_FILE).unlink()

    # Working tree lacks sidecar: falls back to the committed stand-in's blob.
    assert _read_reasons(repo, MARKS, committed_sha) == {
        ("calc/new.py", "fresh( a , b )"): "committed why",
    }

    # When blob_at raises GitError, _read_reasons returns an empty map instead of failing verify.
    monkeypatch.setattr(gitio, "blob_at", lambda *_a, **_kw: (_ for _ in ()).throw(GitError("missing")))
    assert _read_reasons(repo, MARKS, committed_sha) == {}


def test_stamp_conflict_scopes_returns_running_scopes_for_whole_file_refusal():
    running = ScopeStamps(
        "1.24.0",
        {
            "api": ratchet.ScopeStamp({"python": 13}, {"coveragepy": 1}),
            "web": ratchet.ScopeStamp({"typescript": 13}, {"istanbul": 1}),
        },
    )

    # Whole-file refusal against a per-scope running stamp restamps every running scope.
    unreadable = ratchet.MetricStamp.parse("crapkit-analysis=unknown")
    whole = ratchet.stamp_conflict(unreadable, running, frozenset({"api"}))
    assert whole is not None
    assert whole.whole is True
    assert whole.refuses is True
    assert whole.moved == ()
    assert whole.scopes == frozenset({"api", "web"})

    # Whole-file refusal with a non-per-scope running stamp has no scope names.
    old_single = ratchet.MetricStamp.parse("crapkit-analysis=12 lizard=1.24.0")
    new_single = ratchet.MetricStamp.parse("crapkit-analysis=13 lizard=1.24.0")
    single = ratchet.stamp_conflict(old_single, new_single)
    assert single is not None
    assert single.whole is True
    assert single.refuses is True
    assert single.moved == ()
    assert single.scopes == frozenset()

    # Per-scope conflict restamps only the moved scopes.
    older_web = ScopeStamps(
        "1.24.0",
        {
            "api": running.scopes["api"],
            "web": ratchet.ScopeStamp({"typescript": 12}, {"istanbul": 1}),
        },
    )
    scoped = ratchet.stamp_conflict(older_web, running, frozenset({"api", "web"}))
    assert scoped is not None
    assert scoped.whole is False
    assert scoped.refuses is True
    assert scoped.scopes == frozenset({"web"})


MALFORMED_REASONS = (
    "path\tlong_name\tcrap\treason\tdate\n"
    "malformed_only_two\tcolumns\n"
)


@pytest.mark.parametrize("writer", ["move", "move-function", "seed", "prune", "verify-tighten"])
def test_malformed_reasons_refuses_exit_3_before_publishing_marks(tmp_path, writer, monkeypatch):
    """Every marks writer validates crapkit-reasons.tsv before publishing
    crapkit-ratchet.tsv: a malformed sidecar exits 3 with marks_changed=False."""
    from crapkit.cli import main

    monkeypatch.delenv("CRAPKIT_OVERRIDE_REASON", raising=False)
    repo, cfg, sha = _init_repo(tmp_path, {"calc/base.py": LEGACY_PY})
    stamp = running_stamp(cfg)
    prior = [RatchetEntry("calc/base.py", "legacy( x )", 12.0)]
    (repo / MARKS).write_text(dump_ratchet(prior, stamp=stamp, key_version=1, file_name=MARKS),
                              encoding="utf-8", newline="\n")
    (repo / REASONS_FILE).write_text(MALFORMED_REASONS, encoding="utf-8", newline="\n")
    sha = _commit_all(repo, "marks and malformed reasons")

    if writer == "move":
        argv = ["ratchet", "move", "calc/base.py", "calc/moved.py"]
    elif writer == "move-function":
        (repo / "calc" / "base.py").write_text(
            LEGACY_PY.replace("def legacy(x):", "def renamed(x):"),
            encoding="utf-8", newline="\n",
        )
        argv = ["ratchet", "move", "--function", "calc/base.py", "legacy( x )", "renamed"]
    elif writer == "seed":
        _store_run(repo, sha, stamp, [_row("calc", "calc/base.py", "legacy( x )", 8.0)])
        argv = ["ratchet", "seed"]
    elif writer == "prune":
        _store_run(repo, sha, stamp, [])
        argv = ["ratchet", "prune"]
    else:
        _store_run(repo, sha, stamp, [_row("calc", "calc/base.py", "legacy( x )", 12.0)])
        (repo / "calc" / "base.py").write_text("def legacy(x):\n    return x\n",
                                               encoding="utf-8", newline="\n")
        _commit_all(repo, "repay legacy so verify tightens")
        argv = ["verify"]

    marks_before = (repo / MARKS).read_bytes()
    reasons_before = (repo / REASONS_FILE).read_bytes()

    code = main([*argv, "--repo", str(repo)])

    assert code == 3
    assert (repo / MARKS).read_bytes() == marks_before
    assert (repo / REASONS_FILE).read_bytes() == reasons_before

