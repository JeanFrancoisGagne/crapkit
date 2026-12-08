"""`crapkit init` writes one scope and one lane per JS workspace naming a runner."""
from __future__ import annotations

import json
from pathlib import Path
from types import MappingProxyType

import pytest

from raw_git import checkout, commit, repository

from crapkit.cli import admin, main
from crapkit.config import Lane, load_config_text
from crapkit.doctor import NodeInstall, provider_findings, suggest_knobs, tune_lines
from crapkit.scaffold import (cut_scopes, detect_lanes, npm_package, sniff_scopes, starter_toml)
from crapkit.universe import owning_scope, scope_matchers


def _pkg(**fields):
    return npm_package(fields)


VITEST = _pkg(name="@demo/ws", scripts={"test": "vitest run"}, devDependencies={"vitest": "^5.0.0"})
JEST = _pkg(name="@demo/api", scripts={"test": "jest"},
            devDependencies={"jest": "^30.0.0", "jest-junit": "^17.0.0"})
ROOT_WORKSPACES = _pkg(name="mono", private=True, scripts={"test": "npm test --workspaces"})


def test_js_workspace_lanes_replaces_singular_helper_and_names_each_workspace():
    from crapkit import scaffold

    assert not hasattr(scaffold, "_js_workspace_lane")
    assert not hasattr(admin, "_unrouted_workspaces_note")

    packages = {"": ROOT_WORKSPACES, "web": VITEST, "api": JEST}
    lanes = scaffold._js_workspace_lanes(packages)

    assert [lane.name for lane in lanes] == ["js-api", "js-web"]
    assert [(lane.cwd, lane.artifact, lane.results_artifact) for lane in lanes] == [
        ("api", ".crapkit/cov/js-api/coverage-final.json", ".crapkit/cov/js-api/junit.xml"),
        ("web", ".crapkit/cov/js-web/coverage-final.json", ".crapkit/cov/js-web/junit.xml"),
    ]
    assert "--coverageDirectory=../.crapkit/cov/js-api" in lanes[0].command
    assert "--coverage.reportsDirectory=../.crapkit/cov/js-web" in lanes[1].command


def test_detect_lanes_returns_every_workspace_lane():
    packages = {"": ROOT_WORKSPACES, "web": VITEST, "api": VITEST}
    lanes = detect_lanes(frozenset(), packages)

    assert [lane.name for lane in lanes] == ["js-api", "js-web"]
    assert [lane.cwd for lane in lanes] == ["api", "web"]


def test_root_naming_vitest_keeps_single_root_lane_byte_identical():
    root = _pkg(name="app", scripts={"test": "vitest run"}, devDependencies={"vitest": "^5.0.0"})
    files = ["package.json", "src/a.ts", "web/package.json", "web/src/b.ts"]
    single = starter_toml(sniff_scopes(["package.json", "src/a.ts"]),
                          detect_lanes(frozenset(), {"": root}),
                          tracked=["package.json", "src/a.ts"], package_json={"": root})
    with_nested = starter_toml(sniff_scopes(files, {"": root, "web": VITEST}),
                               detect_lanes(frozenset(), {"": root, "web": VITEST}),
                               tracked=files, package_json={"": root, "web": VITEST})
    cfg = load_config_text(with_nested)

    assert [lane.name for lane in cfg.lanes] == ["js"]
    assert cfg.lanes[0].cwd == ""
    assert cfg.lanes[0].artifact == ".crapkit/cov/js/coverage-final.json"
    assert 'name = "js"\n' in single


def test_sniff_and_cut_scopes_isolate_each_workspace_lane_to_its_own_scope():
    packages = {"": ROOT_WORKSPACES, "web": VITEST, "api": VITEST}
    files = ["package.json", "web/package.json", "web/src/a.ts", "api/package.json", "api/src/b.ts"]
    cut = cut_scopes(sniff_scopes(files, packages), None, packages)
    lanes = detect_lanes(frozenset(), packages)
    cfg = load_config_text(starter_toml(cut.languages, lanes, tracked=files,
                                        package_json=packages, paths=cut.paths))

    assert {s.name: s.paths for s in cfg.scopes} == {"api": ("api",), "web": ("web",)}
    assert {lane.name: (lane.cwd, lane.scopes) for lane in cfg.lanes} == {
        "js-api": ("api", ("api",)),
        "js-web": ("web", ("web",)),
    }


def test_nested_workspaces_each_get_their_own_scope_and_lane():
    packages = {"": ROOT_WORKSPACES, "packages/a": VITEST, "packages/b": VITEST}
    files = ["package.json", "packages/a/package.json", "packages/a/src/a.ts",
             "packages/b/package.json", "packages/b/src/b.ts"]
    cut = cut_scopes(sniff_scopes(files, packages), None, packages)
    lanes = detect_lanes(frozenset(), packages)
    cfg = load_config_text(starter_toml(cut.languages, lanes, tracked=files,
                                        package_json=packages, paths=cut.paths))

    assert {s.name: s.paths for s in cfg.scopes} == {
        "packages-a": ("packages/a",),
        "packages-b": ("packages/b",),
    }
    assert {lane.name: (lane.cwd, lane.scopes) for lane in cfg.lanes} == {
        "js-packages-a": ("packages/a", ("packages-a",)),
        "js-packages-b": ("packages/b", ("packages-b",)),
    }
    for lane in cfg.lanes:
        assert f"../../.crapkit/cov/{lane.name}" in lane.command
    assert dict(cfg.scoped_tests) == {
        "packages-a": "npm run test -w packages/a",
        "packages-b": "npm run test -w packages/b",
    }


def test_workspace_with_no_runner_gets_no_lane_or_own_scope_and_joins_root_scope():
    packages = {
        "": ROOT_WORKSPACES,
        "web": VITEST,
        "api": VITEST,
        "shared": _pkg(name="@demo/shared"),
    }
    files = ["package.json", "web/package.json", "web/src/a.ts",
             "api/package.json", "api/src/b.ts",
             "shared/package.json", "shared/src/util.ts"]
    cut = cut_scopes(sniff_scopes(files, packages), None, packages)
    lanes = detect_lanes(frozenset(), packages)
    cfg = load_config_text(starter_toml(cut.languages, lanes, tracked=files,
                                        package_json=packages, paths=cut.paths))

    assert [lane.name for lane in cfg.lanes] == ["js-api", "js-web"]
    assert {s.name: s.paths for s in cfg.scopes} == {
        "api": ("api",),
        "root": (".",),
        "web": ("web",),
    }
    matchers = scope_matchers(cfg.scopes)
    assert owning_scope("shared/src/util.ts", matchers) == "root"
    assert owning_scope("web/src/a.ts", matchers) == "web"
    assert owning_scope("api/src/b.ts", matchers) == "api"


def test_workspace_directory_with_a_space_produces_valid_toml_and_lane():
    packages = {"": ROOT_WORKSPACES, "web app": VITEST, "api svc": JEST}
    files = ["package.json", "web app/package.json", "web app/src/a.ts",
             "api svc/package.json", "api svc/src/b.ts"]
    cut = cut_scopes(sniff_scopes(files, packages), None, packages)
    lanes = detect_lanes(frozenset(), packages)
    cfg = load_config_text(starter_toml(cut.languages, lanes, tracked=files,
                                        package_json=packages, paths=cut.paths))

    assert {s.name: s.paths for s in cfg.scopes} == {
        "api-svc": ("api svc",),
        "web-app": ("web app",),
    }
    assert {lane.name: (lane.cwd, lane.scopes) for lane in cfg.lanes} == {
        "js-api-svc": ("api svc", ("api-svc",)),
        "js-web-app": ("web app", ("web-app",)),
    }
    assert dict(cfg.scoped_tests)["web-app"] == 'npm run test -w "web app"'


@pytest.mark.parametrize("lockfile, workspace_name, package_dir, expected_cmd", [
    ("package-lock.json", "@demo/web", "web", 'npm i -D "@vitest/coverage-v8@5" -w web'),
    (None, "@demo/web", "web", 'npm i -D "@vitest/coverage-v8@5" -w web'),
    ("package-lock.json", "@demo/web", "web app", 'npm i -D "@vitest/coverage-v8@5" -w "web app"'),
    ("pnpm-lock.yaml", "@demo/web", "web", 'pnpm --filter @demo/web add -D "@vitest/coverage-v8@5"'),
    ("yarn.lock", "@demo/web", "web", 'yarn workspace @demo/web add -D "@vitest/coverage-v8@5"'),
], ids=["npm", "no-lockfile", "npm-space", "pnpm", "yarn"])
def test_provider_install_line_spells_workspace_command_per_package_manager(
        lockfile, workspace_name, package_dir, expected_cmd):
    lane = Lane("js-web", "npm run test -- --coverage", ".crapkit/cov/js-web/coverage-final.json",
                "istanbul", ("web",), cwd=package_dir)
    install = NodeInstall(False, ("node_modules",),
                          MappingProxyType({"vitest": _pkg(name="vitest", version="5.0.1")}),
                          lockfile, package_dir, workspace_name=workspace_name, workspace=True)
    (finding,) = provider_findings(lane, "vitest", install, False)

    assert finding.level == "FAIL"
    assert f"run {expected_cmd}, then" in finding.text


def test_non_workspace_subdirectory_keeps_in_dir_install_command():
    lane = Lane("js", "npx vitest run --coverage", ".crapkit/cov/js/coverage-final.json",
                "istanbul", ("web",), cwd="web")
    install = NodeInstall(False, ("node_modules",),
                          MappingProxyType({"vitest": _pkg(name="vitest", version="5.0.1")}),
                          "package-lock.json", "web")
    (finding,) = provider_findings(lane, "vitest", install, False)

    assert 'run npm i -D "@vitest/coverage-v8@5" in web, then' in finding.text


def test_each_workspace_package_json_is_read_once_per_init(tmp_path: Path, monkeypatch, capsys):
    root = repository(tmp_path / "repo")
    commit(root, files={
        b"package.json": json.dumps({"private": True, "workspaces": ["web", "api"],
                                     "scripts": {"test": "npm test --workspaces"}}).encode(),
        b"web/package.json": json.dumps({"name": "@demo/web", "scripts": {"test": "vitest run"},
                                         "devDependencies": {"vitest": "^5.0.0"}}).encode(),
        b"api/package.json": json.dumps({"name": "@demo/api", "scripts": {"test": "vitest run"},
                                         "devDependencies": {"vitest": "^5.0.0"}}).encode(),
        b"web/src/calc.ts": b"export const a = (x: number) => (x ? 1 : 2);\n",
        b"api/src/routes.ts": b"export const b = (x: number) => (x ? 2 : 1);\n",
    })
    checkout(root)
    (root / "node_modules" / "vitest").mkdir(parents=True)
    (root / "node_modules" / "vitest" / "package.json").write_text(
        json.dumps({"name": "vitest", "version": "5.0.1"}), encoding="utf-8")

    reads: list[Path] = []
    real_read = admin._read_package

    def spy(path: Path, what: str):
        reads.append(path.resolve())
        return real_read(path, what)

    monkeypatch.setattr(admin, "_read_package", spy)
    assert main(["init", "--repo", str(root)]) == 0
    capsys.readouterr()

    for rel in ("package.json", "web/package.json", "api/package.json"):
        assert reads.count((root / rel).resolve()) == 1, f"{rel} read {reads}"
    cfg = load_config_text((root / "crapkit.toml").read_text(encoding="utf-8"))
    assert [lane.name for lane in cfg.lanes] == ["js-api", "js-web"]


def test_doctor_tune_suggests_workspace_lane_count_when_cores_allow():
    assert suggest_knobs(cpus=4, lanes=2).max_parallel_lanes == 2
    assert suggest_knobs(cpus=1, lanes=2).max_parallel_lanes == 1
    lines_four = tune_lines(cpus=4, knobs=suggest_knobs(cpus=4, lanes=2), durations=())
    lines_one = tune_lines(cpus=1, knobs=suggest_knobs(cpus=1, lanes=2), durations=())

    assert "max_parallel_lanes = 2" in lines_four
    assert "max_parallel_lanes = 1" in lines_one
