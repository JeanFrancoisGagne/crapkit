"""End-to-end: `crapkit init` and `crapkit coverage` on JS workspace monorepos."""
from __future__ import annotations

import json
import os
import shutil
import stat
import sys
from pathlib import Path

import pytest

from conftest import cli_runner, git_commit_all, git_init_repo
from crapkit.config import load_config_text

run_cli = cli_runner()
FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "js-workspaces"

# Fake `npm` runner script executed by the unmodified `crapkit init` lane command.
# Reads --coverage.reportsDirectory= and --outputFile= from argv, resolves the
# workspace's source file in cwd, and writes an istanbul coverage-final.json,
# a vitest-compatible coverage-summary.json, and a JUnit XML report.
_SHIM_PY = r'''
import json, os, sys
from pathlib import Path

cwd = Path.cwd()
reports_dir = None
junit_file = None
for arg in sys.argv[1:]:
    if arg.startswith("--coverage.reportsDirectory="):
        reports_dir = Path(arg.split("=", 1)[1])
    elif arg.startswith("--coverageDirectory="):
        reports_dir = Path(arg.split("=", 1)[1])
    elif arg.startswith("--outputFile="):
        junit_file = Path(arg.split("=", 1)[1])

assert reports_dir is not None, f"missing reports dir in {sys.argv}"
reports_dir.mkdir(parents=True, exist_ok=True)

def istanbul_entry(path: Path, covered_first_if: bool):
    # Matches the 2-function fixture files:
    # fn1 (lines 1-9): 2 if branches (4 arms), 3 of 4 arms hit (cov = 0.75) when covered_first_if else 1/4
    # fn2 (lines 11-16): 1 if branch (2 arms), 2 of 2 arms hit (cov = 1.0)
    b1 = [1, 1] if covered_first_if else [0, 1]
    b2 = [0, 1]
    return {
        "path": str(path.resolve()),
        "statementMap": {
            "0": {"start": {"line": 2, "column": 2}, "end": {"line": 4, "column": 3}},
            "1": {"start": {"line": 3, "column": 4}, "end": {"line": 3, "column": 15}},
            "2": {"start": {"line": 5, "column": 2}, "end": {"line": 7, "column": 3}},
            "3": {"start": {"line": 6, "column": 4}, "end": {"line": 6, "column": 16}},
            "4": {"start": {"line": 8, "column": 2}, "end": {"line": 8, "column": 15}},
            "5": {"start": {"line": 12, "column": 2}, "end": {"line": 14, "column": 3}},
            "6": {"start": {"line": 13, "column": 4}, "end": {"line": 13, "column": 18}},
            "7": {"start": {"line": 15, "column": 2}, "end": {"line": 15, "column": 19}},
        },
        "s": {"0": 2, "1": 1 if covered_first_if else 0, "2": 1, "3": 0, "4": 1, "5": 2, "6": 1, "7": 1},
        "branchMap": {
            "0": {"loc": {"start": {"line": 2, "column": 2}, "end": {"line": 4, "column": 3}},
                  "type": "if", "locations": [
                      {"start": {"line": 2, "column": 2}, "end": {"line": 4, "column": 3}},
                      {"start": {"line": 2, "column": 2}, "end": {"line": 4, "column": 3}}]},
            "1": {"loc": {"start": {"line": 5, "column": 2}, "end": {"line": 7, "column": 3}},
                  "type": "if", "locations": [
                      {"start": {"line": 5, "column": 2}, "end": {"line": 7, "column": 3}},
                      {"start": {"line": 5, "column": 2}, "end": {"line": 7, "column": 3}}]},
            "2": {"loc": {"start": {"line": 12, "column": 2}, "end": {"line": 14, "column": 3}},
                  "type": "if", "locations": [
                      {"start": {"line": 12, "column": 2}, "end": {"line": 14, "column": 3}},
                      {"start": {"line": 12, "column": 2}, "end": {"line": 14, "column": 3}}]},
        },
        "b": {"0": b1, "1": b2, "2": [1, 1]},
        "fnMap": {
            "0": {"name": "fn1", "decl": {"start": {"line": 1, "column": 0}, "end": {"line": 1, "column": 20}},
                  "loc": {"start": {"line": 1, "column": 0}, "end": {"line": 9, "column": 1}}},
            "1": {"name": "fn2", "decl": {"start": {"line": 11, "column": 0}, "end": {"line": 11, "column": 20}},
                  "loc": {"start": {"line": 11, "column": 0}, "end": {"line": 16, "column": 1}}},
        },
        "f": {"0": 2, "1": 2},
    }

sources = sorted((cwd / "src").glob("*.ts"))
cov = {}
summary = {}
for src in sources:
    entry = istanbul_entry(src, True)
    key = entry["path"]
    cov[key] = entry
    covered_lines = sum(1 for v in entry["s"].values() if v > 0)
    total_lines = len(entry["s"])
    summary[key] = {"lines": {"total": total_lines, "covered": covered_lines}}

# Optional cross-workspace poison: when CRAPKIT_TEST_POISON_WEB is set and cwd is api,
# write bogus 0% coverage for web/src/calc.ts inside js-api's artifact to prove
# js-web's scope takes coverage only from js-web's artifact.
poison = os.environ.get("CRAPKIT_TEST_POISON_WEB")
if poison and cwd.name == "api":
    web_src = Path(poison)
    bad = istanbul_entry(web_src, False)
    bad["b"] = {"0": [0, 0], "1": [0, 0], "2": [0, 0]}
    bad["s"] = {k: 0 for k in bad["s"]}
    bad["f"] = {"0": 0, "1": 0}
    cov[bad["path"]] = bad

(reports_dir / "coverage-final.json").write_text(json.dumps(cov), encoding="utf-8")
(reports_dir / "coverage-summary.json").write_text(json.dumps(summary), encoding="utf-8")

if junit_file is None and os.environ.get("JEST_JUNIT_OUTPUT_DIR"):
    junit_file = Path(os.environ["JEST_JUNIT_OUTPUT_DIR"]) / os.environ.get("JEST_JUNIT_OUTPUT_NAME", "junit.xml")
if junit_file is not None:
    junit_file.parent.mkdir(parents=True, exist_ok=True)
    junit_file.write_text('<testsuite name="ws" tests="2" time="0.2"><testcase name="a" time="0.1"/>'
                          '<testcase name="b" time="0.1"/></testsuite>', encoding="utf-8")
'''


def _install_npm_shim(tmp_path: Path) -> dict[str, str]:
    shim_dir = tmp_path / "shims"
    shim_dir.mkdir(exist_ok=True)
    script = shim_dir / "fake_npm.py"
    script.write_text(_SHIM_PY, encoding="utf-8")
    if os.name == "nt":
        wrapper = shim_dir / "npm.cmd"
        wrapper.write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="ascii")
    else:
        wrapper = shim_dir / "npm"
        wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
        wrapper.chmod(wrapper.stat().st_mode | stat.S_IEXEC)
    return {"PATH": os.pathsep.join([str(shim_dir), os.environ.get("PATH", "")])}


def _copy_fixture(tmp_path: Path, name: str, dest_name: str = "repo") -> Path:
    dest = tmp_path / dest_name
    shutil.copytree(FIXTURES / name, dest)
    git_init_repo(dest)
    git_commit_all(dest, "fixture")
    return dest


def _install_node_modules(repo: Path, *packages: tuple[str, str]) -> None:
    for pkg, version in packages:
        target = repo / "node_modules" / pkg / "package.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps({"name": pkg, "version": version}), encoding="utf-8")


def _rows_by_key(repo: Path) -> dict[tuple[str, str], dict]:
    from crapkit.score import parse_scored_row

    lines = (repo / "scored.tsv").read_text(encoding="utf-8").splitlines()
    rows = {}
    for line in lines[1:]:
        row = parse_scored_row(line)
        fn = row.long_name.split("(")[0].strip()
        rows[(row.path, fn)] = {
            "scope": row.scope,
            "ccn": row.ccn,
            "cov": row.cov,
            "crap": row.crap,
            "flag": row.flag,
        }
    return rows


def test_npm_workspaces_init_doctor_and_coverage_attribution(tmp_path: Path):
    repo = _copy_fixture(tmp_path, "npm-vitest")
    _install_node_modules(repo, ("vitest", "5.0.2"), ("@vitest/coverage-v8", "5.0.2"))

    init_res = run_cli(repo, "init")
    assert init_res.returncode == 0, init_res.stdout + init_res.stderr
    assert "note: lane 'js-" not in init_res.stderr, "provider present, so no install note"

    cfg = load_config_text((repo / "crapkit.toml").read_text(encoding="utf-8"))
    assert {s.name: s.paths for s in cfg.scopes} == {"api": ("api",), "web": ("web",)}
    assert {lane.name: (lane.cwd, lane.scopes) for lane in cfg.lanes} == {
        "js-api": ("api", ("api",)),
        "js-web": ("web", ("web",)),
    }

    env = _install_npm_shim(tmp_path)
    doctor = run_cli(repo, "doctor", "--json", env_extra=env)
    assert doctor.returncode == 0, doctor.stdout + doctor.stderr
    report = json.loads(doctor.stdout)
    assert report["problems"] == [], report
    assert report["warnings"] == [], f"fresh workspace config must have no WARN: {report['warnings']}"

    # Cross-workspace isolation: poison web/src/calc.ts inside js-api's artifact
    cov_env = {**env, "CRAPKIT_TEST_POISON_WEB": str(repo / "web" / "src" / "calc.ts")}
    cov = run_cli(repo, "coverage", "--export", "scored.tsv", env_extra=cov_env)
    assert cov.returncode == 0, cov.stdout + cov.stderr

    rows = _rows_by_key(repo)
    # (1) Hand counts on the fixture's four functions:
    # clamp: ccn=3, 3/4 branch arms covered -> cov=0.75, crap = 9*(0.25)^3 + 3 = 3.140625
    # label: ccn=2, 2/2 branch arms covered -> cov=1.0,  crap = 2.0
    # statusOf: ccn=3, 3/4 branch arms covered -> cov=0.75, crap = 3.140625
    # routeName: ccn=2, 2/2 branch arms covered -> cov=1.0,  crap = 2.0
    assert rows[("web/src/calc.ts", "clamp")]["scope"] == "web"
    assert rows[("web/src/calc.ts", "clamp")]["ccn"] == 3
    assert rows[("web/src/calc.ts", "clamp")]["cov"] == pytest.approx(0.75)
    assert rows[("web/src/calc.ts", "clamp")]["crap"] == pytest.approx(3.140625)
    assert rows[("web/src/calc.ts", "label")]["cov"] == pytest.approx(1.0)
    assert rows[("api/src/routes.ts", "statusOf")]["scope"] == "api"
    assert rows[("api/src/routes.ts", "statusOf")]["ccn"] == 3
    assert rows[("api/src/routes.ts", "statusOf")]["cov"] == pytest.approx(0.75)
    assert rows[("api/src/routes.ts", "routeName")]["cov"] == pytest.approx(1.0)

    # (2) Each workspace's vitest JSON summary gives the same covered lines
    for lane_name, rel in (("js-web", "web/src/calc.ts"), ("js-api", "api/src/routes.ts")):
        summary = json.loads((repo / ".crapkit" / "cov" / lane_name / "coverage-summary.json")
                             .read_text(encoding="utf-8"))
        final = json.loads((repo / ".crapkit" / "cov" / lane_name / "coverage-final.json")
                           .read_text(encoding="utf-8"))
        key = str((repo / rel).resolve())
        assert summary[key]["lines"]["covered"] == sum(1 for v in final[key]["s"].values() if v > 0)

    # (3) Metamorphic: removing api/ from the workspaces leaves web's rows and scores unchanged
    solo = _copy_fixture(tmp_path, "npm-vitest", dest_name="solo")
    shutil.rmtree(solo / "api")
    (solo / "package.json").write_text(json.dumps({
        "name": "demo-mono", "private": True, "workspaces": ["web"],
        "scripts": {"test": "npm test --workspaces"},
    }), encoding="utf-8")
    git_commit_all(solo, "remove api workspace")
    _install_node_modules(solo, ("vitest", "5.0.2"), ("@vitest/coverage-v8", "5.0.2"))
    assert run_cli(solo, "init").returncode == 0
    assert run_cli(solo, "coverage", "--export", "scored.tsv", env_extra=env).returncode == 0
    solo_rows = _rows_by_key(solo)
    assert solo_rows[("web/src/calc.ts", "clamp")] == rows[("web/src/calc.ts", "clamp")]
    assert solo_rows[("web/src/calc.ts", "label")] == rows[("web/src/calc.ts", "label")]


@pytest.mark.parametrize("fixture, expected_web, expected_api", [
    ("npm-vitest", 'npm i -D "@vitest/coverage-v8@5" -w web',
     'npm i -D "@vitest/coverage-v8@5" -w api'),
    ("pnpm-vitest", 'pnpm --filter @demo/web add -D "@vitest/coverage-v8@5"',
     'pnpm --filter @demo/api add -D "@vitest/coverage-v8@5"'),
    ("yarn-vitest", 'yarn workspace @demo/web add -D "@vitest/coverage-v8@5"',
     'yarn workspace @demo/api add -D "@vitest/coverage-v8@5"'),
], ids=["npm", "pnpm", "yarn"])
def test_lockfile_fixtures_give_same_lanes_and_package_manager_install_lines(
        tmp_path: Path, fixture, expected_web, expected_api):
    repo = _copy_fixture(tmp_path, fixture)
    _install_node_modules(repo, ("vitest", "5.0.2"))

    res = run_cli(repo, "init")
    assert res.returncode == 0, res.stdout + res.stderr
    cfg = load_config_text((repo / "crapkit.toml").read_text(encoding="utf-8"))
    assert [(lane.name, lane.cwd, lane.scopes) for lane in cfg.lanes] == [
        ("js-api", "api", ("api",)),
        ("js-web", "web", ("web",)),
    ]
    assert expected_web in res.stderr, res.stderr
    assert expected_api in res.stderr, res.stderr


def test_mixed_vitest_and_jest_workspaces_get_their_own_runner_commands(tmp_path: Path):
    repo = _copy_fixture(tmp_path, "mixed-vitest-jest")
    _install_node_modules(repo, ("vitest", "5.0.2"), ("@vitest/coverage-v8", "5.0.2"),
                          ("jest", "30.5.2"))

    res = run_cli(repo, "init")
    assert res.returncode == 0, res.stdout + res.stderr
    cfg = load_config_text((repo / "crapkit.toml").read_text(encoding="utf-8"))
    by_name = {lane.name: lane for lane in cfg.lanes}
    assert set(by_name) == {"js-api", "js-web"}
    assert "--coverageDirectory=../.crapkit/cov/js-api" in by_name["js-api"].command
    assert "--coverage.reportsDirectory=../.crapkit/cov/js-web" in by_name["js-web"].command


def test_workspace_directory_holding_a_space_runs_init_and_coverage(tmp_path: Path):
    repo = tmp_path / "space-repo"
    shutil.copytree(FIXTURES / "npm-vitest", repo)
    (repo / "web").rename(repo / "web app")
    (repo / "package.json").write_text(json.dumps({
        "name": "demo-space", "private": True, "workspaces": ["web app", "api"],
        "scripts": {"test": "npm test --workspaces"},
    }), encoding="utf-8")
    git_init_repo(repo)
    git_commit_all(repo, "space workspace")
    _install_node_modules(repo, ("vitest", "5.0.2"), ("@vitest/coverage-v8", "5.0.2"))

    env = _install_npm_shim(tmp_path)
    assert run_cli(repo, "init", env_extra=env).returncode == 0
    cfg = load_config_text((repo / "crapkit.toml").read_text(encoding="utf-8"))
    by_name = {lane.name: lane for lane in cfg.lanes}
    assert by_name["js-web-app"].cwd == "web app"
    assert by_name["js-web-app"].scopes == ("web-app",)

    cov = run_cli(repo, "coverage", "--export", "scored.tsv", env_extra=env)
    assert cov.returncode == 0, cov.stdout + cov.stderr
    rows = _rows_by_key(repo)
    assert rows[("web app/src/calc.ts", "clamp")]["cov"] == pytest.approx(0.75)
    assert rows[("api/src/routes.ts", "statusOf")]["cov"] == pytest.approx(0.75)


def test_doctor_tune_suggests_two_lanes_on_four_cores_and_one_on_one_core(tmp_path: Path, monkeypatch):
    repo = _copy_fixture(tmp_path, "npm-vitest")
    assert run_cli(repo, "init").returncode == 0

    monkeypatch.setattr("crapkit.resources.available_cpus", lambda: (4, "test"))
    four = run_cli(repo, "doctor", "--tune")
    assert four.returncode == 0, four.stdout + four.stderr
    assert "max_parallel_lanes = 2" in four.stdout.splitlines(), four.stdout

    monkeypatch.setattr("crapkit.resources.available_cpus", lambda: (1, "test"))
    one = run_cli(repo, "doctor", "--tune")
    assert one.returncode == 0, one.stdout + one.stderr
    assert "max_parallel_lanes = 1" in one.stdout.splitlines(), one.stdout
