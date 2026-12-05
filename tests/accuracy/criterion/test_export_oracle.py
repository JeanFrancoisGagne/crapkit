"""Independent oracle checks on the exported `criterion` column.

Runs `crapkit coverage --export` as a subprocess over tests/fixtures/criterion
and the seed corpus, compares every row's criterion with oracle.py's raw-count
answer, and verifies agreement with the snapshot store. Reaches no crapkit
module through static imports.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from accuracy.criterion import oracle
from accuracy.kit import closure, corpus_run, drive, repos, surfaces

pytestmark = pytest.mark.process

REPO = Path(__file__).resolve().parents[3]
FIXTURES = REPO / "tests" / "fixtures" / "criterion"
FIXTURE_NAMES = ("py-branch", "py-statement", "istanbul")
_STORE_CRITERIA_SQL = (
    "SELECT i.scope, i.path, i.long_name, f.start, f.end, f.occurrence, cr.name AS reason "
    "FROM functions f "
    "JOIN identities i ON i.id = f.identity_id "
    "LEFT JOIN cov_reasons cr ON cr.id = f.cov_reason "
    "WHERE f.run_id = (SELECT MAX(id) FROM runs)"
)


def _run_fixture(name: str, dest: Path) -> tuple[Path, list[dict], drive.Driver]:
    built = repos.build(repos.tree_spec(FIXTURES / name), dest / name)
    driver = drive.Driver(built.root, spawn=True)
    result = driver.run("coverage", "--reuse-artifacts", "--export", "scored.tsv")
    assert result.code == 0, f"{name}: exit {result.code}\n{result.stdout}\n{result.stderr}"
    _, rows = surfaces.read_tsv((built.root / "scored.tsv").read_text(encoding="utf-8"))
    return built.root, rows, driver


def _run_seed(dest: Path) -> tuple[Path, list[dict], drive.Driver]:
    run = corpus_run.measure(corpus_run.SEED, dest / "seed")
    _, rows = surfaces.read_tsv(run.output("scored.tsv"))
    return run.root, rows, drive.Driver(run.root, spawn=True)


def test_exported_criterion_matches_artifact_counts(tmp_path):
    seen: set[str] = set()
    for name in FIXTURE_NAMES:
        root, rows, _ = _run_fixture(name, tmp_path)
        assert rows, f"{name} scored no rows"
        assert "criterion" in rows[0], f"{name}: scored.tsv lacks criterion column"
        actual = [row["criterion"] for row in rows]
        expected = oracle.expected_criterion(root, rows)
        assert actual == expected, f"{name}: {list(zip(rows, actual, expected))}"
        seen.update(actual)

    seed_root, seed_rows, _ = _run_seed(tmp_path)
    assert seed_rows
    assert "criterion" in seed_rows[0]
    seed_actual = [row["criterion"] for row in seed_rows]
    seed_expected = oracle.expected_criterion(seed_root, seed_rows)
    assert seed_actual == seed_expected
    seen.update(seed_actual)
    assert seen == {"branch", "statement", "invoked", ""}


def _store_criterion(reason: str | None) -> str:
    return reason if reason in oracle.CRITERIA else ""


def test_exported_criterion_agrees_with_store(tmp_path):
    runs = [_run_fixture(name, tmp_path) for name in FIXTURE_NAMES]
    runs.append(_run_seed(tmp_path))
    for root, rows, driver in runs:
        stored = driver.store(_STORE_CRITERIA_SQL)
        by_key = {
            (r["scope"], r["path"], r["long_name"], str(r["start"]), str(r["end"]), str(r["occurrence"])):
                _store_criterion(r["reason"])
            for r in stored
        }
        assert len(stored) == len(rows), root.name
        for row in rows:
            key = (row["scope"], row["path"], row["long_name"],
                   row["start"], row["end"], row["occurrence"])
            assert row["criterion"] == by_key[key], (root.name, key, row["criterion"], by_key[key])


def test_criterion_packet_reaches_no_crapkit_module():
    assert closure.crapkit_reach(Path(__file__)) == []
    assert closure.crapkit_reach(Path(oracle.__file__)) == []
