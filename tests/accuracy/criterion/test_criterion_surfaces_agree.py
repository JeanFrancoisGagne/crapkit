"""Cross-surface criterion agreement and oracle checks over the seed corpus.

Proves that every CLI surface, every row-bearing MCP tool, and the SQLite store
(read directly via sqlite3 with no crapkit import) report one criterion for each
function keyed by (path, handle), matching oracle.py's raw-artifact counts, and
that floored and unmeasured rows read null in JSON and empty in TSV everywhere.
"""
from __future__ import annotations

from pathlib import Path
import shutil
import sqlite3

import pytest

from accuracy.criterion import oracle
from accuracy.kit import closure, corpus_run, drive, repos, surfaces

pytestmark = pytest.mark.process

REPO = Path(__file__).resolve().parents[3]
FIXTURES = REPO / "tests" / "fixtures" / "criterion"
SEED_SCORED_GOLDEN = REPO / "tests" / "accuracy" / "kit" / "fixtures" / "seed-goldens" / "scored.tsv"
_CRITERIA = frozenset(oracle.CRITERIA)
_STORE_SQL = (
    "SELECT i.path, i.long_name, f.start, cr.name AS cov_reason "
    "FROM functions f "
    "JOIN identities i ON i.id = f.identity_id "
    "LEFT JOIN cov_reasons cr ON cr.id = f.cov_reason "
    "WHERE f.run_id = (SELECT MAX(id) FROM runs)"
)


def _rewrite_thresholds(toml_path: Path, target: int = 1, floor: int = 1) -> None:
    text = toml_path.read_text(encoding="utf-8")
    assert "target = 6" in text, f"unexpected target line in {toml_path}"
    updated = text.replace("target = 6", f"target = {target}\nworklist_floor = {floor}", 1)
    toml_path.write_text(updated, encoding="utf-8")


def _measure_tree(source: Path, dest: Path, *, reuse: bool = False) -> tuple[Path, str, list[dict], drive.Driver]:
    built = repos.build(repos.tree_spec(source), dest)
    driver = drive.Driver(built.root, date_now=corpus_run.DEFAULT_NOW, spawn=True)
    inv = driver.run("inventory")
    assert inv.code == 0, f"inventory failed ({inv.code}): {inv.stderr}"
    cov_args = ("coverage", "--reuse-artifacts", "--export", "scored.tsv") if reuse else (
        "coverage", "--export", "scored.tsv")
    cov = driver.run(*cov_args)
    assert cov.code == 0, f"coverage failed ({cov.code}): {cov.stdout}\n{cov.stderr}"
    tsv_text = (built.root / "scored.tsv").read_text(encoding="utf-8")
    _, rows = surfaces.read_tsv(tsv_text)
    return built.root, tsv_text, rows, driver


def _read_store_criteria(root: Path, roster: surfaces.Roster) -> dict[surfaces.Key, str | None]:
    uri = (root / ".crapkit" / "crap.sqlite").resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        conn.row_factory = sqlite3.Row
        rows = [dict(r) for r in conn.execute(_STORE_SQL)]
    finally:
        conn.close()
    found: dict[surfaces.Key, str | None] = {}
    for row in rows:
        key = roster.key(row["path"], row["long_name"], row["start"])
        reason = row["cov_reason"]
        found[key] = reason if reason in _CRITERIA else None
    return found


def _extract_json_criteria(view: surfaces.Surface, field: str = "criterion") -> dict[surfaces.Key, str | None]:
    result: dict[surfaces.Key, str | None] = {}
    for key, fields in view.items():
        assert field in fields, f"{key} missing {field!r} in {sorted(fields)}"
        value = fields[field]
        assert value is None or value in _CRITERIA, f"{key}: bad JSON criterion {value!r}"
        result[key] = value
    return result


def _history_criterion(payload: dict, roster: surfaces.Roster) -> tuple[surfaces.Key, str | None]:
    assert len(payload["functions"]) == 1, payload
    fn = payload["functions"][0]
    newest = max(fn["history"], key=lambda entry: entry["run_id"])
    assert newest["kind"] == "coverage", newest
    assert "criterion" in newest, newest
    key = roster.key(payload["path"], fn["long_name"])
    return key, newest["criterion"]


def _cli_json_checked(driver: drive.Driver, *args: str) -> dict:
    res = driver.run(*args)
    assert res.code == 0, f"{args}: exit {res.code}\n{res.stdout}\n{res.stderr}"
    return res.json()


def _mcp_checked(result: dict, label: str) -> dict:
    assert not result.get("isError"), f"{label}: MCP error {result}"
    body = result.get("structuredContent", {})
    assert "truncated" not in body, f"{label}: MCP payload truncated {body['truncated']}"
    return body


def _collect_cli_views(
    driver: drive.Driver,
    tsv_text: str,
    roster: surfaces.Roster,
    keys: list[surfaces.Key],
    paths: list[str],
    *,
    expect_all_in_queue: bool,
) -> dict[str, dict[surfaces.Key, str | None]]:
    tsv_surface = surfaces.from_tsv(tsv_text, roster)
    tsv_criteria = {
        key: (fields["criterion"] if fields["criterion"] != "" else None)
        for key, fields in tsv_surface.items()
    }
    next_payload = _cli_json_checked(driver, "next-item", "--top", "50")
    batch_payload = _cli_json_checked(driver, "brief", "--batch", "50")
    wl_payload = _cli_json_checked(driver, "worklist", "--json")
    gate_payload = _cli_json_checked(driver, "rescore", *paths, "--gate", "--json")

    briefs: dict[surfaces.Key, str | None] = {}
    explains: dict[surfaces.Key, str | None] = {}
    for path, handle in keys:
        b_view = surfaces.from_json(_cli_json_checked(driver, "brief", path, handle, "--json"), roster)
        briefs.update(_extract_json_criteria(b_view, "scored.criterion"))
        e_key, e_val = _history_criterion(_cli_json_checked(driver, "explain", path, handle, "--json"), roster)
        explains[e_key] = e_val

    views = {
        "export TSV": tsv_criteria,
        "next-item --top": _extract_json_criteria(surfaces.from_json(next_payload, roster)),
        "brief --json": briefs,
        "brief --batch": _extract_json_criteria(surfaces.from_json(batch_payload, roster), "scored.criterion"),
        "worklist --json": _extract_json_criteria(surfaces.from_json(wl_payload, roster)),
        "explain --json": explains,
        "rescore --gate --json": _extract_json_criteria(surfaces.from_json(gate_payload, roster)),
    }
    if expect_all_in_queue:
        assert set(views["next-item --top"]) == set(keys)
        assert set(views["brief --batch"]) == set(keys)
    return views


def _collect_mcp_views(
    driver: drive.Driver,
    roster: surfaces.Roster,
    keys: list[surfaces.Key],
    paths: list[str],
    scopes: list[str],
) -> dict[str, dict[surfaces.Key, str | None]]:
    calls: list[tuple[str, dict]] = [("get_next_item", {"top": 50, "scope": [s]}) for s in scopes]
    calls += [("list_worklist", {"top": 50, "scope": [s]}) for s in scopes]
    calls += [("get_function_brief", {"path": p, "name": h}) for p, h in keys]
    calls += [("get_function_history", {"path": p, "name": h}) for p, h in keys]
    calls += [("check_gate", {"path": p}) for p in paths]
    replies = driver.mcp(calls)

    idx = 0
    next_items: dict[surfaces.Key, str | None] = {}
    for scope in scopes:
        _mcp_checked(replies[idx], f"get_next_item[{scope}]")
        next_items.update(_extract_json_criteria(surfaces.mcp_result(replies[idx], roster)))
        idx += 1

    wl_items: dict[surfaces.Key, str | None] = {}
    for scope in scopes:
        _mcp_checked(replies[idx], f"list_worklist[{scope}]")
        wl_items.update(_extract_json_criteria(surfaces.mcp_result(replies[idx], roster)))
        idx += 1

    briefs: dict[surfaces.Key, str | None] = {}
    for key in keys:
        _mcp_checked(replies[idx], f"get_function_brief[{key}]")
        briefs.update(_extract_json_criteria(surfaces.mcp_result(replies[idx], roster), "scored.criterion"))
        idx += 1

    histories: dict[surfaces.Key, str | None] = {}
    for key in keys:
        body = _mcp_checked(replies[idx], f"get_function_history[{key}]")
        h_key, h_val = _history_criterion(body, roster)
        histories[h_key] = h_val
        idx += 1

    gates: dict[surfaces.Key, str | None] = {}
    for path in paths:
        _mcp_checked(replies[idx], f"check_gate[{path}]")
        gates.update(_extract_json_criteria(surfaces.mcp_result(replies[idx], roster)))
        idx += 1

    return {
        "mcp get_next_item": next_items,
        "mcp list_worklist": wl_items,
        "mcp get_function_brief": briefs,
        "mcp get_function_history": histories,
        "mcp check_gate": gates,
    }


def surface_disagreements(
    views: dict[str, dict[surfaces.Key, str | None]],
    expected: dict[surfaces.Key, str | None],
    *,
    partial_surfaces: frozenset[str] = frozenset(),
) -> list[str]:
    """Every mismatch between any surface view and the oracle's expected criterion map."""
    problems: list[str] = []
    for name, view in sorted(views.items()):
        wanted_keys = set(view) if name in partial_surfaces else set(expected)
        missing = sorted(wanted_keys - set(view))
        extra = sorted(set(view) - set(expected))
        problems.extend(f"{name}: missing {key}" for key in missing)
        problems.extend(f"{name}: unexpected {key}" for key in extra)
        for key in sorted(wanted_keys & set(view)):
            if view[key] != expected[key] or type(view[key]) is not type(expected[key]):
                problems.append(f"{name} {key}: got {view[key]!r}, expected {expected[key]!r}")
    return problems


@pytest.fixture(scope="module")
def measured_seed(tmp_path_factory):
    work = tmp_path_factory.mktemp("criterion-seed-surfaces")
    src_copy = work / "seed-src"
    shutil.copytree(corpus_run.SEED, src_copy)
    _rewrite_thresholds(src_copy / "crapkit.toml", target=1, floor=1)
    root, tsv_text, rows, driver = _measure_tree(src_copy, work / "repo", reuse=False)
    roster = surfaces.Roster(rows)
    oracle_vals = oracle.expected_criterion(root, rows)
    expected = {
        roster.key(row["path"], row["long_name"], row["start"]): (val if val else None)
        for row, val in zip(rows, oracle_vals)
    }
    keys = sorted(expected)
    paths = sorted({row["path"] for row in rows})
    scopes = sorted({row["scope"] for row in rows})
    views = _collect_cli_views(driver, tsv_text, roster, keys, paths, expect_all_in_queue=True)
    views.update(_collect_mcp_views(driver, roster, keys, paths, scopes))
    views["store"] = _read_store_criteria(root, roster)
    return tsv_text, rows, roster, expected, views


def test_seed_corpus_criterion_agrees_on_every_surface_and_matches_oracle(measured_seed):
    tsv_text, rows, roster, expected, views = measured_seed
    assert len(rows) == 9
    assert len(views) == 13

    # Lowering target/worklist_floor leaves every seed criterion equal to the golden export.
    _, golden_rows = surfaces.read_tsv(SEED_SCORED_GOLDEN.read_text(encoding="utf-8"))
    golden_criteria = {
        roster.key(r["path"], r["long_name"], r["start"]): (r["criterion"] or None)
        for r in golden_rows
    }
    assert expected == golden_criteria

    assert surface_disagreements(views, expected) == []

    # Check raw TSV empty cell and raw JSON/store null on the floored seed row (twice).
    tsv_surface = surfaces.from_tsv(tsv_text, roster)
    floored_key = ("src/py/calc.py", "twice")
    assert tsv_surface[floored_key]["criterion"] == ""
    assert expected[floored_key] is None
    assert {name: view[floored_key] for name, view in views.items()} == {name: None for name in views}
    assert set(expected.values()) == {"branch", "statement", None}


def test_unmeasured_and_floored_rows_are_null_in_json_and_empty_in_tsv_on_every_surface(tmp_path):
    src_copy = tmp_path / "py-branch-src"
    shutil.copytree(FIXTURES / "py-branch", src_copy)
    _rewrite_thresholds(src_copy / "crapkit.toml", target=1, floor=1)
    # Give cc_only a branch (ccn=2 > target=1) so it enters next-item and brief --batch too.
    (src_copy / "src" / "cc_only" / "mod.py").write_text(
        "def optional_fn(x):\n    if x:\n        return 1\n    return 0\n",
        encoding="utf-8",
    )
    root, tsv_text, rows, driver = _measure_tree(src_copy, tmp_path / "repo", reuse=True)
    roster = surfaces.Roster(rows)
    oracle_vals = oracle.expected_criterion(root, rows)
    expected = {
        roster.key(row["path"], row["long_name"], row["start"]): (val if val else None)
        for row, val in zip(rows, oracle_vals)
    }
    keys = sorted(expected)
    paths = sorted({row["path"] for row in rows})
    scopes = sorted({row["scope"] for row in rows})

    views = _collect_cli_views(driver, tsv_text, roster, keys, paths, expect_all_in_queue=False)
    views.update(_collect_mcp_views(driver, roster, keys, paths, scopes))
    views["store"] = _read_store_criteria(root, roster)

    # Queue surfaces skip no-lane rows by design; all other surfaces carry every row.
    queue_surfaces = frozenset({"next-item --top", "brief --batch", "mcp get_next_item"})
    assert surface_disagreements(views, expected, partial_surfaces=queue_surfaces) == []

    tsv_surface = surfaces.from_tsv(tsv_text, roster)
    null_keys = {
        ("src/py/branch.py", "inline_fn"),     # floored one-line def
        ("src/py/silent.py", "silent_fn"),     # silent/untested
        ("src/cc_only/mod.py", "optional_fn"), # cc-only unmeasured
        ("src/unlaned/mod.py", "unlaned_fn"),  # no-lane unmeasured
    }
    assert null_keys.issubset(set(expected))
    for key in sorted(null_keys):
        assert tsv_surface[key]["criterion"] == "", key
        assert expected[key] is None, key
        for name, view in views.items():
            if key in view:
                assert view[key] is None, (name, key, view[key])
    # Floored, silent and cc-only rows also appear in queue surfaces with criterion null.
    for q_name in queue_surfaces:
        for key in (("src/py/branch.py", "inline_fn"), ("src/cc_only/mod.py", "optional_fn")):
            assert key in views[q_name], (q_name, key)
            assert views[q_name][key] is None, (q_name, key)


def test_agreement_check_fails_on_planted_wrong_surface_criterion(measured_seed):
    _, _, _, expected, views = measured_seed
    planted = {name: dict(view) for name, view in views.items()}
    target_key = ("src/py/calc.py", "classify")
    planted["mcp check_gate"][target_key] = "statement"

    problems = surface_disagreements(planted, expected)

    assert len(problems) == 1
    assert "mcp check_gate" in problems[0]
    assert "classify" in problems[0]


def test_criterion_surfaces_agree_reaches_no_crapkit_module():
    assert closure.crapkit_reach(Path(__file__)) == []
