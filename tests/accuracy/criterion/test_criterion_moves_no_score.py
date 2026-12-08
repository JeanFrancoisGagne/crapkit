"""Lane-order invariance, no-score-moved, version invariance and seed change control.

Proves that permuting seed lanes (including a third statement-only lane whose
ties with the branch lane must read `branch`) yields byte-identical exports,
that criterion-05..08 moved no seed score or analysis version, and that
seed-changes.tsv and seed-goldens.lock match the documented change control.
"""
from __future__ import annotations

import ast
import copy
import itertools
import json
from pathlib import Path
import shutil
import sqlite3

import pytest

import hang_guard
from accuracy.criterion import oracle
from accuracy.kit import closure, corpus_run, drive, goldens, repos, surfaces

pytestmark = pytest.mark.process

REPO = Path(__file__).resolve().parents[3]
SEED_GOLDENS = goldens.SEED_GOLDENS
MAIN_CHANGES = REPO / "tests" / "accuracy" / "change_control" / "CHANGES.tsv"
_BRANCH_SUMMARY_KEYS = (
    "num_branches", "num_partial_branches", "covered_branches",
    "missing_branches", "percent_branches_covered", "percent_branches_covered_display",
)


def _git(*args: str) -> bytes:
    done = hang_guard.run(["git", "-C", str(REPO), *args], cwd=REPO)
    assert done.returncode == 0, f"git {' '.join(args)} failed: {done.stderr.decode('utf-8', 'replace')}"
    return done.stdout


def _git_text(*args: str) -> str:
    return _git(*args).decode("utf-8")


def _strip_summary_branches(summary: dict) -> None:
    for key in _BRANCH_SUMMARY_KEYS:
        summary.pop(key, None)


def _strip_region_branches(region: dict) -> None:
    region.pop("executed_branches", None)
    region.pop("missing_branches", None)
    if isinstance(region.get("summary"), dict):
        _strip_summary_branches(region["summary"])


def _strip_branches(report: dict) -> dict:
    """Return a statement-only copy of a coverage.py JSON report."""
    out = copy.deepcopy(report)
    if isinstance(out.get("meta"), dict):
        out["meta"]["branch_coverage"] = False
    if isinstance(out.get("totals"), dict):
        _strip_summary_branches(out["totals"])
    for fdata in out.get("files", {}).values():
        _strip_region_branches(fdata)
        for group in ("functions", "classes"):
            for region in (fdata.get(group) or {}).values():
                _strip_region_branches(region)
    return out


def _split_toml_lanes(text: str) -> tuple[str, list[str]]:
    parts = text.split("\n[[lane]]\n")
    return parts[0], [f"[[lane]]\n{block.strip()}\n" for block in parts[1:]]


def _export_with_lanes(corpus_dir: Path, header: str, lane_blocks: tuple[str, ...], dest: Path) -> tuple[Path, bytes]:
    src = dest / "src"
    shutil.copytree(corpus_dir, src)
    (src / "crapkit.toml").write_text(header.rstrip() + "\n\n" + "\n".join(lane_blocks), encoding="utf-8")
    built = repos.build(repos.tree_spec(src), dest / "repo")
    driver = drive.Driver(built.root, date_now=corpus_run.DEFAULT_NOW, spawn=True)
    res = driver.run("coverage", "--export", "scored.tsv")
    assert res.code == 0, f"coverage failed ({res.code}): {res.stdout}\n{res.stderr}"
    return built.root, (built.root / "scored.tsv").read_bytes()


def lane_order_problems(exports: list[tuple[str, bytes]]) -> list[str]:
    """Every lane permutation whose exported bytes differ from the first permutation."""
    first_label, first_bytes = exports[0]
    return [
        f"order {label} differs from {first_label}"
        for label, data in exports[1:]
        if data != first_bytes
    ]


def test_seed_lane_permutations_produce_byte_identical_exports(tmp_path):
    toml_text = (corpus_run.SEED / "crapkit.toml").read_text(encoding="utf-8")
    header, blocks = _split_toml_lanes(toml_text)
    assert len(blocks) == 2

    exports: list[tuple[str, bytes]] = []
    for idx, perm in enumerate(itertools.permutations(range(len(blocks)))):
        ordered = tuple(blocks[i] for i in perm)
        _, raw = _export_with_lanes(corpus_run.SEED, header, ordered, tmp_path / f"perm-{idx}")
        exports.append((str(perm), raw))

    assert lane_order_problems(exports) == []
    assert exports[0][1].decode("utf-8") == (SEED_GOLDENS / "scored.tsv").read_text(encoding="utf-8")
    # Planted divergence makes lane_order_problems fail.
    bad = [exports[0], (exports[1][0], exports[1][1] + b"# diff\n")]
    assert lane_order_problems(bad) != []


def test_third_statement_only_lane_permutations_are_byte_identical_and_ties_read_branch(tmp_path):
    seed3 = tmp_path / "seed3"
    shutil.copytree(corpus_run.SEED, seed3)
    py_report = json.loads((seed3 / "recorded" / "py.json").read_text(encoding="utf-8"))
    (seed3 / "recorded" / "py-stmt.json").write_text(
        json.dumps(_strip_branches(py_report), sort_keys=True), encoding="utf-8",
    )

    toml_text = (seed3 / "crapkit.toml").read_text(encoding="utf-8")
    header, blocks = _split_toml_lanes(toml_text)
    stmt_cmd = (
        'python -c "import os,shutil,sys,time;a=sys.argv[1:];'
        'p=list(zip(a[::2],a[1::2]));'
        "[os.makedirs(os.path.dirname(d) or '.',exist_ok=True) for s,d in p];"
        '[shutil.copyfile(s,d) for s,d in p];t=time.time_ns();'
        '[os.utime(d,ns=(t,t)) for s,d in p]" '
        'recorded/py-stmt.json .crapkit/cov/py-stmt.json'
    )
    stmt_block = (
        '[[lane]]\n'
        'name = "py_stmt"\n'
        f'command = {json.dumps(stmt_cmd)}\n'
        'artifact = ".crapkit/cov/py-stmt.json"\n'
        'parser = "coveragepy"\n'
        'scopes = ["py"]\n'
        'env = { COVERAGE_PROCESS_CONFIG = "", COV_CORE_DATAFILE = "" }\n'
        'container_ok = true\n'
    )
    all_blocks = [*blocks, stmt_block]
    assert len(all_blocks) == 3

    exports: list[tuple[str, bytes]] = []
    first_root: Path | None = None
    for idx, perm in enumerate(itertools.permutations(range(3))):
        ordered = tuple(all_blocks[i] for i in perm)
        root, raw = _export_with_lanes(seed3, header, ordered, tmp_path / f"perm3-{idx}")
        if first_root is None:
            first_root = root
        exports.append((str(perm), raw))

    assert len(exports) == 6
    assert lane_order_problems(exports) == []

    _, rows = surfaces.read_tsv(exports[0][1].decode("utf-8"))
    assert first_root is not None
    assert [r["criterion"] for r in rows] == oracle.expected_criterion(first_root, rows)

    roster = surfaces.Roster(rows)
    by_key = surfaces.from_tsv(exports[0][1].decode("utf-8"), roster)
    # Branch lane and statement lane tie on cov for total (1.0) and unused (0.0): branch wins.
    assert by_key[("src/py/calc.py", "total")]["criterion"] == "branch"
    assert by_key[("src/py/calc.py", "unused")]["criterion"] == "branch"
    # classify has higher statement cov (7/8 = 0.875) than branch cov (5/6 = 0.8333): statement wins.
    assert by_key[("src/py/calc.py", "classify")]["criterion"] == "statement"
    assert by_key[("src/py/calc.py", "valid")]["criterion"] == "statement"
    assert by_key[("src/py/calc.py", "twice")]["criterion"] == ""


# --- moves no score -------------------------------------------------------------------------

def _pre_criterion_05_rev() -> str:
    commits = [line.strip() for line in _git_text(
        "log", "--merges", "--grep=Ticket: criterion-05", "--format=%H",
    ).splitlines() if line.strip()]
    assert commits, "no merge commit whose Ticket trailer names criterion-05"
    return f"{commits[0]}^1"


def _scores_of_json(payload: dict, roster: surfaces.Roster) -> dict[surfaces.Key, tuple]:
    view = surfaces.from_json(payload, roster)
    return {key: (fields.get("crap"), fields.get("cov")) for key, fields in view.items()}


def score_move_problems(
    base_scored: str,
    cur_scored: str,
    base_next: dict,
    cur_next: dict,
    base_wl: dict,
    cur_wl: dict,
) -> list[str]:
    """Compare first 17 scored columns and next-item/worklist crap+cov against pre-criterion-05."""
    problems: list[str] = []
    _, base_rows = surfaces.read_tsv(base_scored)
    _, cur_rows = surfaces.read_tsv(cur_scored)
    base_cols = list(base_rows[0].keys()) if base_rows else []
    cur_cols = list(cur_rows[0].keys()) if cur_rows else []
    if len(base_cols) != 17:
        problems.append(f"expected 17 base columns, got {len(base_cols)}")
    if cur_cols != [*base_cols, "criterion"]:
        problems.append(f"current columns {cur_cols} != base 17 + ['criterion']")
    if len(base_rows) != len(cur_rows):
        problems.append(f"row count moved: {len(base_rows)} -> {len(cur_rows)}")
    for idx, (old, new) in enumerate(zip(base_rows, cur_rows), start=1):
        for col in base_cols:
            if old.get(col) != new.get(col):
                problems.append(f"scored.tsv row {idx} col {col}: {old.get(col)!r} -> {new.get(col)!r}")

    roster = surfaces.Roster(base_rows)
    if _scores_of_json(base_next, roster) != _scores_of_json(cur_next, roster):
        problems.append("next-item.json crap/cov moved")
    if _scores_of_json(base_wl, roster) != _scores_of_json(cur_wl, roster):
        problems.append("worklist.json crap/cov moved")
    return problems


def test_criterion_moves_no_seed_score_or_first_17_columns():
    base_rev = _pre_criterion_05_rev()
    prefix = "tests/accuracy/kit/fixtures/seed-goldens"
    base_scored = _git_text("show", f"{base_rev}:{prefix}/scored.tsv")
    base_next = json.loads(_git_text("show", f"{base_rev}:{prefix}/next-item.json"))
    base_wl = json.loads(_git_text("show", f"{base_rev}:{prefix}/worklist.json"))

    cur_scored = (SEED_GOLDENS / "scored.tsv").read_text(encoding="utf-8")
    cur_next = json.loads((SEED_GOLDENS / "next-item.json").read_text(encoding="utf-8"))
    cur_wl = json.loads((SEED_GOLDENS / "worklist.json").read_text(encoding="utf-8"))

    assert score_move_problems(base_scored, cur_scored, base_next, cur_next, base_wl, cur_wl) == []

    # Planted wrong value in worklist.json and scored.tsv must fail.
    bad_wl = copy.deepcopy(cur_wl)
    bad_wl["active"][0]["crap"] = 999.0
    assert score_move_problems(base_scored, cur_scored, base_next, cur_next, base_wl, bad_wl) == [
        "worklist.json crap/cov moved",
    ]
    bad_scored = cur_scored.replace("\t5.1157407407407405\t", "\t9.0\t", 1)
    assert any("col crap" in p for p in score_move_problems(
        base_scored, bad_scored, base_next, cur_next, base_wl, cur_wl))


# --- version invariance ---------------------------------------------------------------------

def _literal_from_bytes(source: bytes, name: str):
    for node in ast.parse(source).body:
        targets = [getattr(t, "id", "") for t in getattr(node, "targets", [])]
        if name in targets:
            return ast.literal_eval(node.value)
    return None


def _cat_files(specs: list[str]) -> dict[str, bytes]:
    """Read many <rev>:<path> blobs in one `git cat-file --batch` call."""
    done = hang_guard.run(
        ["git", "-C", str(REPO), "cat-file", "--batch"],
        cwd=REPO,
        input=("\n".join(specs) + "\n").encode("utf-8"),
    )
    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
    data = done.stdout
    pos = 0
    out: dict[str, bytes] = {}
    for spec in specs:
        nl = data.index(b"\n", pos)
        header = data[pos:nl].decode("utf-8")
        pos = nl + 1
        assert not header.endswith(" missing"), f"missing git object: {spec}"
        size = int(header.rsplit(" ", 1)[1])
        out[spec] = data[pos:pos + size]
        pos += size + 1  # trailing LF
    return out


def _numbers_from_blobs(analyze_bytes: bytes, cov_bytes: bytes) -> goldens.Numbers:
    return goldens.Numbers(
        int(_literal_from_bytes(analyze_bytes, "ANALYSIS_VERSION") or 0),
        _literal_from_bytes(analyze_bytes, goldens.LANGUAGES) or {},
        _literal_from_bytes(cov_bytes, goldens.READERS) or {},
    )


def version_invariance_problems(
    commit_pairs: list[tuple[str, goldens.Numbers, goldens.Numbers]],
    moves: list[goldens.Move],
    numbers: goldens.Numbers,
    extensions: dict[str, tuple[str, ...]],
    lanes: list[dict],
) -> list[str]:
    """Every criterion commit that changed an analysis/reader number, plus any unraised move."""
    problems = [
        f"{sha[:10]} moved numbers: {before} -> {after}"
        for sha, before, after in commit_pairs
        if before != after
    ]
    problems.extend(goldens.unraised(moves, numbers, numbers, extensions, lanes, goldens.SEED_FIX))
    return problems


def test_criterion_commits_bump_no_analysis_version_and_unraised_passes(tmp_path):
    commits = [line.strip() for line in _git_text(
        "log", "--grep=Ticket: criterion-", "--format=%H",
    ).splitlines() if line.strip()]
    assert commits, "expected criterion-* commits in history"

    revs = sorted({r for sha in commits for r in (sha, f"{sha}^1")})
    analyze_path = goldens.HOMES[goldens.LANGUAGES]
    cov_path = goldens.HOMES[goldens.READERS]
    specs = [f"{rev}:{path}" for rev in revs for path in (analyze_path, cov_path)]
    blobs = _cat_files(specs)
    by_rev = {rev: _numbers_from_blobs(blobs[f"{rev}:{analyze_path}"], blobs[f"{rev}:{cov_path}"])
              for rev in revs}
    commit_pairs = [(sha, by_rev[f"{sha}^1"], by_rev[sha]) for sha in commits]

    base_rev = _pre_criterion_05_rev()
    base_scored = _git_text("show", f"{base_rev}:tests/accuracy/kit/fixtures/seed-goldens/scored.tsv")
    cur_scored = (SEED_GOLDENS / "scored.tsv").read_text(encoding="utf-8")
    moves = goldens.table_moves("tests/accuracy/kit/fixtures/seed-goldens/scored.tsv", base_scored, cur_scored)
    assert moves and {m.column for m in moves} == {"criterion"}

    cur_numbers = _numbers_from_blobs((REPO / analyze_path).read_bytes(), (REPO / cov_path).read_bytes())
    extensions = _literal_from_bytes((REPO / "src" / "crapkit" / "languages.py").read_bytes(), "LANGUAGE_EXTENSIONS")
    lanes = goldens.lanes_of((corpus_run.SEED / "crapkit.toml").read_text(encoding="utf-8"))

    assert version_invariance_problems(commit_pairs, moves, cur_numbers, extensions, lanes) == []

    # Check the seed run's scope metric stamps match the unbumped numbers.
    run = corpus_run.measure(corpus_run.SEED, tmp_path / "seed")
    uri = (run.root / ".crapkit" / "crap.sqlite").resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        tv = json.loads(conn.execute(
            "SELECT tool_versions FROM runs WHERE id = (SELECT MAX(id) FROM runs)",
        ).fetchone()[0])
    finally:
        conn.close()
    assert tv["scope_stamps"] == {
        "py": {"analysis": {"python": cur_numbers.languages["python"]},
               "coverage": {"coveragepy": cur_numbers.readers["coveragepy"]}},
        "ts": {"analysis": {"typescript": cur_numbers.languages["typescript"]},
               "coverage": {"istanbul": cur_numbers.readers["istanbul"]}},
    }

    # Planted wrong values: a version bump in a criterion commit or a moved cov cell without a bump fails.
    bumped = goldens.Numbers(cur_numbers.revision + 1, cur_numbers.languages, cur_numbers.readers)
    assert version_invariance_problems(
        [("deadbeef0000", cur_numbers, bumped)], moves, cur_numbers, extensions, lanes,
    ) != []
    cov_move = [goldens.Move("seed-goldens/scored.tsv", "src/py/calc.py", "py", "cov")]
    assert version_invariance_problems([], cov_move, cur_numbers, extensions, lanes) != []


# --- change control -------------------------------------------------------------------------

def _valid_worklist_change(got_id: str, changes: dict[str, dict]) -> bool:
    """worklist.json stays at K24 or a later non-criterion feature row that moved no score."""
    if got_id == "K24":
        return True
    order = list(changes)
    if got_id not in changes or "K24" not in changes or order.index(got_id) <= order.index("K24"):
        return False
    row = changes[got_id]
    reason = row["reason"].lower()
    return (
        row["kind"] == "feature"
        and row["calcs"] != "coverage criterion"
        and "criterion" not in reason
        and not row["analysis_version"]
        and not row["lizard_version"]
        and "worklist" in reason
        and ("no score moved" in reason or "no seed score moved" in reason)
    )


def seed_change_control_problems(
    changes: dict[str, dict],
    lock: dict[str, tuple[str, str]],
    lock_errors: list[str],
    next_item: dict,
    main_changes: dict[str, dict],
) -> list[str]:
    """Validate criterion rows in seed-changes.tsv, seed-goldens.lock, and C229 for empty next-item."""
    problems = list(lock_errors)
    crit_rows = [row for row in changes.values()
                 if row["calcs"] == "coverage criterion" or "criterion" in row["reason"].lower()]
    ids = [row["id"] for row in crit_rows]
    if ids != ["K23", "K24"]:
        problems.append(f"expected criterion seed-changes rows ['K23', 'K24'], got {ids}")
    for row in crit_rows:
        if row["kind"] != "feature":
            problems.append(f"{row['id']}: kind {row['kind']!r} != 'feature'")
        if row["calcs"] != "coverage criterion":
            problems.append(f"{row['id']}: calcs {row['calcs']!r} != 'coverage criterion'")
        if row["analysis_version"] or row["lizard_version"]:
            problems.append(f"{row['id']}: expected empty analysis/lizard versions")
        reason = row["reason"].lower()
        if "criterion" not in reason or "no score moved" not in reason:
            problems.append(f"{row['id']}: reason must name criterion and 'no score moved'")

    expected_links = {
        "tests/accuracy/kit/fixtures/seed-goldens/scored.tsv": "K23",
        "tests/accuracy/kit/fixtures/seed-goldens/next-item.json": "K15",
    }
    for rel, want_id in expected_links.items():
        got_id = lock.get(rel, ("", ""))[1]
        if got_id != want_id:
            problems.append(f"{rel}: lock change {got_id!r} != {want_id!r}")
    wl_rel = "tests/accuracy/kit/fixtures/seed-goldens/worklist.json"
    wl_id = lock.get(wl_rel, ("", ""))[1]
    if not _valid_worklist_change(wl_id, changes):
        problems.append(f"{wl_rel}: lock change {wl_id!r} is neither 'K24' nor a later non-criterion no-score feature")
    if next_item.get("empty") is not True:
        problems.append("seed-goldens/next-item.json must hold empty: true (no criterion-06 seed change)")
    c229 = main_changes.get("C229")
    if c229 is None or c229.get("kind") != "feature" or "criterion" not in c229.get("reason", "").lower():
        problems.append("CHANGES.tsv must record C229 feature change for criterion-06")
    return problems


def test_seed_change_control_records_criterion_rows_and_lock_matches():
    changes = goldens.read_changes(goldens.SEED_CHANGES)
    lock = goldens.read_lock(goldens.SEED_LOCK)
    lock_errors = goldens.check(goldens.SEED_LOCK, REPO, goldens.SEED_PATTERNS, changes, goldens.SEED_FIX)
    next_item = json.loads((SEED_GOLDENS / "next-item.json").read_text(encoding="utf-8"))
    main_changes = goldens.read_changes(MAIN_CHANGES)

    assert seed_change_control_problems(changes, lock, lock_errors, next_item, main_changes) == []

    # Planted extra criterion row in seed-changes.tsv must fail.
    extra = dict(changes)
    extra["K99"] = {
        "id": "K99", "date": "2026-12-06", "kind": "feature", "calcs": "coverage criterion",
        "analysis_version": "", "lizard_version": "", "changelog": "",
        "reason": "extra criterion row, no score moved", "analysis_versions": "", "reader_versions": "",
    }
    problems = seed_change_control_problems(extra, lock, lock_errors, next_item, main_changes)
    assert any("K99" in p for p in problems)

    # Planted unrecorded or pre-K24 lock change on worklist.json must fail.
    wl_rel = "tests/accuracy/kit/fixtures/seed-goldens/worklist.json"
    bad_lock = dict(lock)
    bad_lock[wl_rel] = (lock[wl_rel][0], "K999")
    assert any("K999" in p for p in seed_change_control_problems(changes, bad_lock, lock_errors, next_item, main_changes))
    old_lock = dict(lock)
    old_lock[wl_rel] = (lock[wl_rel][0], "K15")
    assert any("K15" in p for p in seed_change_control_problems(changes, old_lock, lock_errors, next_item, main_changes))


def test_criterion_moves_no_score_reaches_no_crapkit_module():
    assert closure.crapkit_reach(Path(__file__)) == []
