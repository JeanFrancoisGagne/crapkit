"""Independent oracle checks on `criterion` for lcov, Cobertura, JaCoCo and Go.

Runs `crapkit coverage --reuse-artifacts --export` as a subprocess over each
new format fixture under tests/fixtures/criterion and compares every row's
criterion with oracle.py's raw-count answer from counts_table. Also checks
cross-format agreement between istanbul JSON and lcov from one c8 run. Reaches
no crapkit module through static imports.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from accuracy.criterion import oracle
from accuracy.kit import closure, drive, repos, surfaces

pytestmark = pytest.mark.process

REPO = Path(__file__).resolve().parents[3]
FIXTURES = REPO / "tests" / "fixtures" / "criterion"
FORMAT_FIXTURES = ("lcov", "cobertura", "jacoco", "gocover")
PROBES = REPO / "tests" / "accuracy" / "coverage_oracles" / "probes"
RECORDED = REPO / "tests" / "accuracy" / "coverage_oracles" / "recorded"
C8_RECORDED = RECORDED / "c8-12.0.0"
C8_PROBE = "mjs/shapes.mjs"

# In c8-12.0.0/idle, `const arrow = (value) => value * 2;` on line 60 sits on
# the same line as its outer binding statement. istanbul's column spans exclude
# that statement (giving `invoked`), while lcov is line-based and attributes
# `DA:60,1` to the arrow's span (giving `statement`). Matches C8_FINDINGS in
# coverage_oracles/test_ground_truth.py.
C8_IDLE_COLUMN_PARTED = {("mjs/shapes.mjs", "arrow ( value )", "60"): ("invoked", "statement")}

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


def _run_js_lane(dest: Path, parser: str, source_rel: str, source_bytes: bytes,
                 artifact_name: str, artifact_bytes: bytes) -> dict[tuple[str, str, str], str]:
    scope_dir = source_rel.split("/", 1)[0]
    toml = (
        '[crapkit]\ntarget = 6\n\n[[scope]]\nname = "js"\n'
        f'paths = ["{scope_dir}"]\nlanguages = ["javascript"]\n\n'
        f'[exclude]\nglobs = ["{artifact_name}"]\n\n[[lane]]\nname = "{parser}"\n'
        f'command = "c8 node test.js"\nartifact = "{artifact_name}"\n'
        f'parser = "{parser}"\nscopes = ["js"]\n'
    )
    built = repos.build(repos.Spec(steps=(repos.Commit(files={
        "crapkit.toml": toml,
        source_rel: source_bytes,
        artifact_name: artifact_bytes,
    }),)), dest)
    driver = drive.Driver(built.root, spawn=True)
    result = driver.run("coverage", "--reuse-artifacts", "--export", "scored.tsv")
    assert result.code == 0, f"{parser}: exit {result.code}\n{result.stdout}\n{result.stderr}"
    _, rows = surfaces.read_tsv((built.root / "scored.tsv").read_text(encoding="utf-8"))
    return {(row["path"], row["long_name"], row["start"]): row["criterion"] for row in rows}


def _store_criterion(reason: str | None) -> str:
    return reason if reason in oracle.CRITERIA else ""


@pytest.mark.parametrize("name", FORMAT_FIXTURES)
def test_format_fixture_exported_criterion_matches_counts_table_oracle(tmp_path, name):
    root, rows, driver = _run_fixture(name, tmp_path)
    assert rows, f"{name} scored no rows"
    assert "criterion" in rows[0], f"{name}: scored.tsv lacks criterion column"

    actual = [row["criterion"] for row in rows]
    expected = oracle.expected_criterion(root, rows)
    assert actual == expected, f"{name}: {list(zip(rows, actual, expected))}"

    if name == "gocover":
        assert set(actual) == {"statement"}, (name, set(actual))
    else:
        assert set(actual) == {"branch", "statement"}, (name, set(actual))

    stored = driver.store(_STORE_CRITERIA_SQL)
    by_key = {
        (r["scope"], r["path"], r["long_name"], str(r["start"]), str(r["end"]), str(r["occurrence"])):
            _store_criterion(r["reason"])
        for r in stored
    }
    assert len(stored) == len(rows), name
    for row in rows:
        key = (row["scope"], row["path"], row["long_name"],
               row["start"], row["end"], row["occurrence"])
        assert row["criterion"] == by_key[key], (name, key, row["criterion"], by_key[key])


@pytest.mark.parametrize("scenario", ("call", "idle"))
def test_c8_istanbul_and_lcov_agree_on_criterion(tmp_path, scenario):
    """Cross-format check over one c8 12.0.0 run of the JS probe: wherever both
    give a criterion (outside the line-60 arrow binding column/line split in
    idle), istanbul JSON and lcov report the exact same criterion."""
    probe_bytes = (PROBES / C8_PROBE).read_bytes()
    ist = _run_js_lane(tmp_path / "ist", "istanbul", C8_PROBE, probe_bytes,
                       f"{scenario}.json", (C8_RECORDED / f"{scenario}.json").read_bytes())
    lcov = _run_js_lane(tmp_path / "lcov", "lcov", C8_PROBE, probe_bytes,
                        f"{scenario}.lcov", (C8_RECORDED / f"{scenario}.lcov").read_bytes())

    assert set(ist) == set(lcov) and ist
    parted = {key: (ist[key], lcov[key]) for key in ist if ist[key] != lcov[key]}
    expected_parted = C8_IDLE_COLUMN_PARTED if scenario == "idle" else {}
    assert parted == expected_parted, (scenario, parted)


def test_istanbul_invoked_row_has_no_criterion_through_lcov(tmp_path):
    """A function with no statements or branches on its lines reads `invoked`
    through istanbul JSON and has no criterion ('') through lcov (FN/FNDA give
    no evidence), while functions with branches or statements agree."""
    sample_dir = FIXTURES / "istanbul"
    sample_bytes = (sample_dir / "src" / "sample.js").read_bytes()
    ist_bytes = (sample_dir / "coverage-final.json").read_bytes()
    lcov_bytes = (
        "TN:\n"
        "SF:src/sample.js\n"
        "FN:1,branching\nFN:8,straight\nFN:13,empty\n"
        "FNDA:1,branching\nFNDA:1,straight\nFNDA:1,empty\n"
        "DA:2,1\nDA:3,1\nDA:5,0\nDA:9,1\nDA:10,1\n"
        "BRDA:2,0,0,1\nBRDA:2,0,1,0\n"
        "end_of_record\n"
    ).encode("utf-8")

    ist = _run_js_lane(tmp_path / "ist", "istanbul", "src/sample.js", sample_bytes,
                       "coverage-final.json", ist_bytes)
    lcov = _run_js_lane(tmp_path / "lcov", "lcov", "src/sample.js", sample_bytes,
                        "cov.lcov", lcov_bytes)

    assert set(ist) == set(lcov)
    invoked_keys = [key for key, value in ist.items() if value == "invoked"]
    assert invoked_keys == [("src/sample.js", "empty ( )", "13")]
    for key in invoked_keys:
        assert lcov[key] == "", (key, lcov[key])
    for key in ist:
        if ist[key] and lcov[key]:
            assert ist[key] == lcov[key], (key, ist[key], lcov[key])


def test_formats_oracle_reaches_no_crapkit_module():
    assert closure.crapkit_reach(Path(__file__)) == []
    assert closure.crapkit_reach(Path(oracle.__file__)) == []
