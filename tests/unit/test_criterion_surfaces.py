"""next-item, brief and brief --batch surface `criterion` from stored verdicts.

Every expected criterion over `tests/fixtures/criterion/*` is read by hand from
the fixture artifact's own counters (branch > statement > invoked), with None
for untested, floored, excluded, no-lane and cc-only rows.
"""
from __future__ import annotations

import json
import shutil
import sqlite3
from contextlib import closing
import os
from pathlib import Path
import subprocess

from cli_inproc_repo import commit_all, git
from crapkit.cli import main
from crapkit.score import EXPORT_COLUMNS, ScoredRow
from crapkit.store import SnapshotStore

CRITERION_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "criterion"

# Hand-derived from each fixture artifact's counters:
# - py-branch/cov.json: decide has num_branches=2 (1 covered); linear has
#   num_branches=0, num_statements=2; inline_fn shares its def line (floored);
#   silent_fn is absent from cov.json; optional_fn is cc-only; unlaned_fn is no-lane.
# - py-statement/cov.json: branch_coverage=false; choose and plain carry statements only.
# - istanbul/coverage-final.json: branching has branchMap 0 (1/2); straight has
#   statements 3-4 only; empty has no branches/statements and f=1; line 15 holds two
#   arrow functions sharing one span (floored).
EXPECTED: dict[str, list[tuple[str, str, str | None]]] = {
    "py-branch": [
        ("src/py/branch.py", "decide", "branch"),
        ("src/py/branch.py", "linear", "statement"),
        ("src/py/branch.py", "inline_fn", None),
        ("src/py/silent.py", "silent_fn", None),
        ("src/cc_only/mod.py", "optional_fn", None),
        ("src/unlaned/mod.py", "unlaned_fn", None),
    ],
    "py-statement": [
        ("src/stmt.py", "choose", "statement"),
        ("src/stmt.py", "plain", "statement"),
    ],
    "istanbul": [
        ("src/sample.js", "branching", "branch"),
        ("src/sample.js", "straight", "statement"),
        ("src/sample.js", "empty", "invoked"),
        ("src/sample.js", "pairA", None),
        ("src/sample.js", "pairB", None),
    ],
}

_BASE_WRITE_COLS = (
    "start, end, ccn_std, ccn_mod, ccn, nloc, params, nesting, "
    "cov, flag, crap, remedy, cognitive, occurrence, inline_body"
)


def _fixture_repo(tmp_path: Path, name: str, *, target: int = 1) -> Path:
    dest = tmp_path / name
    shutil.copytree(CRITERION_FIXTURES / name, dest)
    toml = dest / "crapkit.toml"
    text = toml.read_text(encoding="utf-8").replace("target = 6", f"target = {target}\nworklist_floor = 1")
    toml.write_text(text, encoding="utf-8", newline="\n")
    git(dest, "init", "-q", "-b", "main")
    commit_all(dest, f"seed {name}")
    return dest


def _run_cli(repo: Path, capsys, *argv: str) -> tuple[int, str, str]:
    code = main([*argv, "--repo", str(repo)])
    cap = capsys.readouterr()
    return code, cap.out, cap.err


def _run_json(repo: Path, capsys, *argv: str) -> dict:
    code, out, err = _run_cli(repo, capsys, *argv)
    assert code == 0, (argv, err)
    return json.loads(out)


def _export_criteria(path: Path) -> dict[tuple[str, str, int, int], str | None]:
    lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if not ln.startswith("#")]
    header = lines[0].split("\t")
    assert header == list(EXPORT_COLUMNS)
    out: dict[tuple[str, str, int, int], str | None] = {}
    for line in lines[1:]:
        row = dict(zip(header, line.split("\t")))
        key = (row["path"], row["long_name"], int(row["start"]), int(row["occurrence"]))
        out[key] = row["criterion"] or None
    return out


def _scored_key(row: dict) -> tuple[str, str, int, int]:
    return (row["path"], row["long_name"], row["start"], row["occurrence"])


def _item_key(item: dict) -> tuple[str, str, int, int]:
    return (item["path"], item["function"], item["start"], item["occurrence"])


def test_criterion_surfaces_match_artifact_counters_and_export(tmp_path, capsys):
    for name, rows in EXPECTED.items():
        repo = _fixture_repo(tmp_path, name)
        code, _, err = _run_cli(repo, capsys, "coverage", "--reuse-artifacts", "--export", "scored.tsv")
        assert code == 0, (name, err)
        exported = _export_criteria(repo / "scored.tsv")
        by_key: dict[tuple[str, str, int, int], str | None] = {}

        for rel, fn_name, want in rows:
            brief = _run_json(repo, capsys, "brief", rel, fn_name, "--json")
            scored = brief["scored"]
            assert set(scored) == set(EXPORT_COLUMNS), (name, fn_name)
            assert len(scored) == 18
            key = _scored_key(scored)
            assert scored["criterion"] == want, (name, fn_name, scored)
            assert scored["criterion"] == exported[key], (name, fn_name)
            by_key[key] = want

        nxt = _run_json(repo, capsys, "next-item")
        assert nxt["empty"] is False, name
        item = nxt["item"]
        assert item["criterion"] == by_key[_item_key(item)] == exported[_item_key(item)]

        top = _run_json(repo, capsys, "next-item", "--top", "5")
        assert top["empty"] is False and top["items"], name
        for entry in top["items"]:
            key = _item_key(entry)
            assert entry["criterion"] == by_key[key] == exported[key], (name, entry)

        batch = _run_json(repo, capsys, "brief", "--batch", "3", "--json")
        assert batch["packets"], name
        for packet in batch["packets"]:
            scored = packet["scored"]
            key = _scored_key(scored)
            assert set(scored) == set(EXPORT_COLUMNS)
            assert scored["criterion"] == by_key[key] == exported[key], (name, scored)


def test_next_item_reports_invoked_and_cc_only_criterion(tmp_path, capsys):
    """An invoked-only function and a cc-only function over target both surface
    their criterion (invoked and null) on next-item and brief --batch."""
    root = tmp_path / "invoked-and-cc"
    (root / "src").mkdir(parents=True)
    (root / "opt").mkdir(parents=True)
    (root / "src" / "a.js").write_text("export function noop() {}\n", encoding="utf-8", newline="\n")
    (root / "opt" / "b.py").write_text("def opt(x):\n    if x:\n        return 1\n    return 0\n",
                                        encoding="utf-8", newline="\n")
    (root / "crapkit.toml").write_text(
        '[crapkit]\ntarget = 1\nworklist_floor = 1\n\n'
        '[[scope]]\nname = "js"\npaths = ["src"]\nlanguages = ["javascript"]\n\n'
        '[[scope]]\nname = "opt"\npaths = ["opt"]\nlanguages = ["python"]\ncoverage_optional = true\n\n'
        '[exclude]\nglobs = ["cov.json"]\n\n'
        '[[lane]]\nname = "js"\ncommand = "npx vitest run --coverage"\nartifact = "cov.json"\n'
        'parser = "istanbul"\nscopes = ["js"]\n',
        encoding="utf-8", newline="\n",
    )
    (root / "cov.json").write_text(json.dumps({
        "src/a.js": {
            "path": "src/a.js",
            "statementMap": {}, "s": {},
            "branchMap": {}, "b": {},
            "fnMap": {"0": {
                "name": "noop",
                "decl": {"start": {"line": 1, "column": 16}, "end": {"line": 1, "column": 20}},
                "loc": {"start": {"line": 1, "column": 23}, "end": {"line": 1, "column": 25}},
            }},
            "f": {"0": 0},
        },
    }), encoding="utf-8")
    git(root, "init", "-q", "-b", "main")
    commit_all(root, "seed")
    assert _run_cli(root, capsys, "coverage", "--reuse-artifacts")[0] == 0

    top = _run_json(root, capsys, "next-item", "--top", "5")
    by_path = {entry["path"]: entry for entry in top["items"]}
    assert by_path["src/a.js"]["criterion"] == "invoked"
    assert by_path["src/a.js"]["flag"] == "measured"
    assert by_path["opt/b.py"]["criterion"] is None
    assert by_path["opt/b.py"]["flag"] == "cc-only"


def test_brief_text_names_criterion_and_keeps_bare_and_not_measured_forms(tmp_path, capsys):
    py_repo = _fixture_repo(tmp_path, "py-branch", target=6)
    assert _run_cli(py_repo, capsys, "coverage", "--reuse-artifacts")[0] == 0
    js_repo = _fixture_repo(tmp_path, "istanbul", target=6)
    assert _run_cli(js_repo, capsys, "coverage", "--reuse-artifacts")[0] == 0

    cases = [
        (py_repo, "src/py/branch.py", "decide", "  cov 50% (branch)  "),
        (py_repo, "src/py/branch.py", "linear", "  cov 100% (statement)  "),
        (js_repo, "src/sample.js", "empty", "  cov 100% (invoked)  "),
        (py_repo, "src/py/silent.py", "silent_fn", "  cov 0%  crap "),
        (py_repo, "src/py/branch.py", "inline_fn", "  cov 0%  crap "),
        (py_repo, "src/cc_only/mod.py", "optional_fn", "  cov not measured  crap "),
        (py_repo, "src/unlaned/mod.py", "unlaned_fn", "  cov not measured  crap "),
    ]
    for repo, rel, fn_name, expected in cases:
        code, out, err = _run_cli(repo, capsys, "brief", rel, fn_name)
        assert code == 0, err
        assert out.isascii(), out
        second = out.splitlines()[1]
        assert expected in second, (fn_name, second)


def test_pre_upgrade_store_shows_null_criterion_and_not_recorded_note_until_rerun(tmp_path, capsys):
    repo = _fixture_repo(tmp_path, "py-branch")
    assert _run_cli(repo, capsys, "coverage", "--reuse-artifacts")[0] == 0

    db = repo / ".crapkit" / "crap.sqlite"
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("ALTER TABLE functions DROP COLUMN cov_reason")
        conn.execute("ALTER TABLE functions DROP COLUMN cov_floor")
        conn.execute("DROP TABLE cov_reasons")
        conn.execute("DROP TABLE cov_floors")

    nxt = _run_json(repo, capsys, "next-item")
    assert nxt["item"]["flag"] == "measured" and nxt["item"]["criterion"] is None
    top = _run_json(repo, capsys, "next-item", "--top", "5")
    assert all(entry["criterion"] is None for entry in top["items"])

    brief = _run_json(repo, capsys, "brief", "src/py/branch.py", "decide", "--json")
    run_id = brief["run_id"]
    assert brief["scored"]["flag"] == "measured" and brief["scored"]["criterion"] is None

    batch = _run_json(repo, capsys, "brief", "--batch", "3", "--json")
    assert all(packet["scored"]["criterion"] is None for packet in batch["packets"])

    code, text, err = _run_cli(repo, capsys, "brief", "src/py/branch.py", "decide")
    assert code == 0 and text.isascii(), err
    want_note = (f"cov 50% (criterion not recorded: an older crapkit stored run {run_id}; "
                 "run crapkit coverage)")
    assert want_note in text.splitlines()[1], text

    # One coverage run records the criterion and clears the note.
    assert _run_cli(repo, capsys, "coverage", "--reuse-artifacts")[0] == 0
    brief_after = _run_json(repo, capsys, "brief", "src/py/branch.py", "decide", "--json")
    assert brief_after["scored"]["criterion"] == "branch"
    code, text_after, err = _run_cli(repo, capsys, "brief", "src/py/branch.py", "decide")
    assert code == 0, err
    assert "cov 50% (branch)" in text_after.splitlines()[1]
    assert "criterion not recorded" not in text_after


def test_08x_insert_into_upgraded_store_shows_null_criterion_and_not_recorded_note(tmp_path, capsys):
    repo = _fixture_repo(tmp_path, "py-branch")
    assert _run_cli(repo, capsys, "coverage", "--reuse-artifacts")[0] == 0

    db = repo / ".crapkit" / "crap.sqlite"
    store = SnapshotStore(db)
    try:
        commit = store.list_runs()[-1]["commit"]
        lanes_json = store._conn.execute("SELECT lanes FROM runs ORDER BY id DESC LIMIT 1").fetchone()[0]
        ident_id = store._conn.execute(
            "SELECT id FROM identities WHERE long_name = 'decide( x )'"
        ).fetchone()[0]
        measured_id = store._conn.execute("SELECT id FROM flags WHERE name = 'measured'").fetchone()[0]
        add_tests_id = store._conn.execute("SELECT id FROM remedies WHERE name = 'add-tests'").fetchone()[0]
        with store._conn:
            cur = store._conn.execute(
                "INSERT INTO runs (commit_sha, tool_versions, lanes, kind, dirty) "
                "VALUES (?, '{}', ?, 'coverage', 0)",
                (commit, lanes_json),
            )
            legacy_run = cur.lastrowid
            store._conn.execute(
                f"INSERT INTO functions (run_id, identity_id, {_BASE_WRITE_COLS}) "
                "VALUES (?, ?, 1, 4, 2, 2, 2, 4, 1, 1, 0.5, ?, 2.5, ?, 1, 1, 0)",
                (legacy_run, ident_id, measured_id, add_tests_id),
            )
    finally:
        store.close()

    nxt = _run_json(repo, capsys, "next-item")
    assert nxt["run_id"] == legacy_run
    assert nxt["item"]["flag"] == "measured" and nxt["item"]["criterion"] is None

    brief = _run_json(repo, capsys, "brief", "src/py/branch.py", "decide", "--json")
    assert brief["scored"]["flag"] == "measured" and brief["scored"]["criterion"] is None

    code, text, err = _run_cli(repo, capsys, "brief", "src/py/branch.py", "decide")
    assert code == 0 and text.isascii(), err
    want_note = (f"cov 50% (criterion not recorded: an older crapkit stored run {legacy_run}; "
                 "run crapkit coverage)")
    assert want_note in text.splitlines()[1], text


def _commit_at(repo: Path, message: str, iso_date: str) -> None:
    env = {**os.environ, "GIT_AUTHOR_DATE": iso_date, "GIT_COMMITTER_DATE": iso_date,
           "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "t@example.com",
           "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "t@example.com"}
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True, env=env)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", message], check=True, env=env)


def test_worklist_batches_and_explain_carry_criterion_matching_export(tmp_path, capsys):
    for name, rows in EXPECTED.items():
        repo = _fixture_repo(tmp_path, name)
        code, _, err = _run_cli(repo, capsys, "coverage", "--reuse-artifacts", "--export", "scored.tsv")
        assert code == 0, (name, err)
        exported = _export_criteria(repo / "scored.tsv")

        wl = _run_json(repo, capsys, "worklist", "--json")
        assert wl["active"], name
        by_fn = {(e["path"], e["function"].split("(")[0].strip()): e for e in wl["active"]}
        for rel, fn_name, want in rows:
            entry = by_fn[(rel, fn_name)]
            key = _item_key(entry)
            assert entry["criterion"] == want == exported[key], (name, fn_name, entry)

        batched = _run_json(repo, capsys, "worklist", "--batches", "2", "--json")
        batch_entries = [e for b in batched["batches"] for e in b["entries"]]
        assert len(batch_entries) == len(wl["active"]), name
        for entry in batch_entries:
            key = _item_key(entry)
            assert entry["criterion"] == exported[key], (name, entry)

        for rel, fn_name, want in rows:
            exp = _run_json(repo, capsys, "explain", rel, fn_name, "--json")
            assert len(exp["functions"]) == 1, (name, fn_name)
            hist = exp["functions"][0]["history"]
            assert hist, (name, fn_name)
            assert hist[-1]["criterion"] == want, (name, fn_name, hist[-1])
            entry = by_fn[(rel, fn_name)]
            assert hist[-1]["criterion"] == entry["criterion"] == exported[_item_key(entry)]


def test_worklist_dormant_top_carries_criterion(tmp_path, capsys):
    dest = tmp_path / "dormant-py"
    shutil.copytree(CRITERION_FIXTURES / "py-branch", dest)
    toml = dest / "crapkit.toml"
    toml.write_text(
        toml.read_text(encoding="utf-8").replace("target = 6", "target = 1\nworklist_floor = 1"),
        encoding="utf-8", newline="\n",
    )
    git(dest, "init", "-q", "-b", "main")
    _commit_at(dest, "old fixture", "2020-01-01T00:00:00Z")
    (dest / "NOTE.txt").write_text("bump head date\n", encoding="utf-8", newline="\n")
    _commit_at(dest, "recent unrelated", "2026-01-01T00:00:00Z")

    assert _run_cli(dest, capsys, "coverage", "--reuse-artifacts", "--export", "scored.tsv")[0] == 0
    exported = _export_criteria(dest / "scored.tsv")
    wl = _run_json(dest, capsys, "worklist", "--json")
    assert wl["active"] == [] and wl["dormant_top"], wl
    by_fn = {(e["path"], e["function"].split("(")[0].strip()): e for e in wl["dormant_top"]}
    for rel, fn_name, want in EXPECTED["py-branch"]:
        entry = by_fn[(rel, fn_name)]
        assert entry["criterion"] == want == exported[_item_key(entry)], (fn_name, entry)


def test_pre_upgrade_store_worklist_and_explain_show_null_criterion_until_rerun(tmp_path, capsys):
    repo = _fixture_repo(tmp_path, "py-branch")
    assert _run_cli(repo, capsys, "coverage", "--reuse-artifacts")[0] == 0

    db = repo / ".crapkit" / "crap.sqlite"
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("ALTER TABLE functions DROP COLUMN cov_reason")
        conn.execute("ALTER TABLE functions DROP COLUMN cov_floor")
        conn.execute("DROP TABLE cov_reasons")
        conn.execute("DROP TABLE cov_floors")

    wl_before = _run_json(repo, capsys, "worklist", "--json")
    assert wl_before["active"] and all(e["criterion"] is None for e in wl_before["active"])

    exp_before = _run_json(repo, capsys, "explain", "src/py/branch.py", "decide", "--json")
    assert [h["criterion"] for h in exp_before["functions"][0]["history"]] == [None]

    assert _run_cli(repo, capsys, "coverage", "--reuse-artifacts")[0] == 0
    wl_after = _run_json(repo, capsys, "worklist", "--json")
    by_fn = {(e["path"], e["function"].split("(")[0].strip()): e["criterion"] for e in wl_after["active"]}
    for rel, fn_name, want in EXPECTED["py-branch"]:
        assert by_fn[(rel, fn_name)] == want

    exp_after = _run_json(repo, capsys, "explain", "src/py/branch.py", "decide", "--json")
    assert [h["criterion"] for h in exp_after["functions"][0]["history"]] == [None, "branch"]


def test_same_line_twins_with_different_criteria_stay_separate_on_worklist_and_explain(tmp_path, capsys):
    repo = tmp_path / "same-line-twins"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "a.js").write_text("const x = [() => 1, () => 2];\n", encoding="utf-8", newline="\n")
    (repo / "crapkit.toml").write_text(
        '[crapkit]\ntarget = 6\nworklist_floor = 1\n\n'
        '[[scope]]\nname = "src"\npaths = ["src"]\nlanguages = ["javascript"]\n',
        encoding="utf-8", newline="\n",
    )
    git(repo, "init", "-q", "-b", "main")
    commit_all(repo, "seed")
    (repo / ".crapkit").mkdir()
    store = SnapshotStore(repo / ".crapkit" / "crap.sqlite")
    try:
        commit = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
        rows = [
            ScoredRow("src", "src/a.js", "(anonymous)", 1, 1, 7, 7, 7, 1, 0, 0,
                      0.5, "measured", 13.125, "decompose", 0, 1, False, "branch", None),
            ScoredRow("src", "src/a.js", "(anonymous)", 1, 1, 7, 7, 7, 1, 0, 0,
                      0.5, "measured", 13.125, "decompose", 0, 2, False, "statement", None),
        ]
        run_id = store.write_run(commit=commit, tool_versions={}, rows=rows, lanes={"js": {}}, kind="coverage")
        marks = store.read_marks(run_id)
        assert marks.scores[("src/a.js", "(anonymous)", 1, 1)] == (13.125, 0.5, "branch")
        assert marks.scores[("src/a.js", "(anonymous)", 1, 2)] == (13.125, 0.5, "statement")
    finally:
        store.close()

    wl = _run_json(repo, capsys, "worklist", "--json")
    by_occ = {e["occurrence"]: e["criterion"] for e in wl["active"]}
    assert by_occ == {1: "branch", 2: "statement"}

    exp1 = _run_json(repo, capsys, "explain", "src/a.js", "(anonymous)#1", "--json")
    exp2 = _run_json(repo, capsys, "explain", "src/a.js", "(anonymous)#2", "--json")
    assert exp1["functions"][0]["history"][-1]["criterion"] == "branch"
    assert exp2["functions"][0]["history"][-1]["criterion"] == "statement"


def test_brief_regrowth_ignores_criterion_key(tmp_path, capsys):
    repo = _fixture_repo(tmp_path, "py-branch")
    assert _run_cli(repo, capsys, "coverage", "--reuse-artifacts")[0] == 0
    brief = _run_json(repo, capsys, "brief", "src/py/branch.py", "decide", "--json")
    assert set(brief["regrowth"]) == {"regrown", "history"}
    assert all(len(pair) == 2 for pair in brief["regrowth"]["history"])
