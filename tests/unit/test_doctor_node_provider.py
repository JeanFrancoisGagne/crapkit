"""doctor FAILs a vitest lane whose node_modules holds no coverage provider.

vitest loads its coverage provider (@vitest/coverage-v8 or
@vitest/coverage-istanbul) from node_modules only when --coverage asks, so a
lane without one passed init and doctor and died on the first `crapkit
coverage` with exit 5 and vitest's MISSING DEPENDENCY. doctor now reads
node_modules the way Node resolves a package, starts no process, and FAILs the
lane with the install line pinned to the repo's vitest major. A lane whose
node_modules is missing, or holds no vitest, FAILs naming the install step.
init prints the same sentences as notes. A jest lane gets the install-step
FAIL alone: jest bundles its own istanbul, so no provider is owed.

The decision is `doctor.provider_findings`, pure; `admin._node_install` reads
the files; `admin._FIRST_RUN_PROBES` holds the vitest and jest rows both
commands run.
"""
from __future__ import annotations

import errno
import json
import sqlite3
import subprocess
from pathlib import Path
from types import MappingProxyType, SimpleNamespace

import pytest

from cli_inproc_repo import commit_all, repo, template_repo  # noqa: F401
from path_spellings import link_directory
from raw_git import checkout, commit, repository

from crapkit import lane_command, procs
from crapkit.cli import admin, main
from crapkit.config import Lane
from crapkit.doctor import (NO_LOCKFILE, PACKAGE_MANAGERS, VITEST_PACKAGES, VITEST_PROVIDERS, Finding,
                            NodeInstall, provider_findings)
from crapkit.invocation import _self
from crapkit.scaffold import npm_package

V8, ISTANBUL = VITEST_PROVIDERS


def _lane(name: str = "js", command: str = "npx vitest run --coverage", cwd: str = "") -> Lane:
    return Lane(name=name, command=command, artifact=f".crapkit/cov/{name}.json", parser="istanbul",
                scopes=("src",), cwd=cwd)


def _package(name: str, version: str | None) -> object:
    return npm_package({"name": name, **({} if version is None else {"version": version})})


def _install(*names: str, version: str | None = "5.0.1", modules=("node_modules",), pnp: bool = False,
             lockfile: str | None = "package-lock.json", package_dir: str = ".",
             unreadable=()) -> NodeInstall:
    """A NodeInstall holding each of `names` at `version`."""
    packages = MappingProxyType({name: _package(name, version) for name in names})
    return NodeInstall(pnp, tuple(modules), packages, lockfile, package_dir, tuple(unreadable))


PROVIDER_FAIL = ('lane \'js\' runs vitest 5.0.1 and no coverage provider is installed, so `crapkit '
                 'coverage` will exit 5 (MISSING DEPENDENCY) - run npm i -D "@vitest/coverage-v8@5" in '
                 'web, then `crapkit doctor`')
INSTALL_FAIL = ("lane 'js' runs vitest and no node_modules at or above web holds it, so `crapkit "
                "coverage` will exit 5 - run npm ci in web, then `crapkit doctor`")


# --- provider_findings: one row per variation -------------------------------------

@pytest.mark.parametrize("install, levels", [
    (_install("vitest", V8), []),
    (_install("vitest", ISTANBUL), []),
    (_install("vitest"), ["FAIL"]),
    (_install(modules=()), ["FAIL"]),
    (_install(), ["FAIL"]),
    (_install(modules=(), pnp=True), ["note"]),
    (_install("vitest", pnp=True), ["note"]),
], ids=["v8", "istanbul", "no-provider", "no-node-modules", "no-vitest", "pnp", "pnp-with-vitest"])
def test_each_install_gets_its_findings(install, levels):
    assert [f.level for f in provider_findings(_lane(), "vitest", install, False)] == levels


def test_no_provider_is_one_fail_quoting_the_install_line_at_the_vitest_major():
    (finding,) = provider_findings(_lane(), "vitest", _install("vitest", package_dir="web"), False)

    assert finding == Finding("FAIL", PROVIDER_FAIL)


@pytest.mark.parametrize("install", [_install(modules=(), package_dir="web"), _install(package_dir="web")],
                         ids=["no-node-modules", "no-vitest"])
def test_a_missing_vitest_is_the_install_step_fail_and_no_provider_line(install):
    lane = _lane(cwd="web")

    (finding,) = provider_findings(lane, "vitest", install, False)

    assert finding == Finding("FAIL", INSTALL_FAIL)
    assert "provider" not in finding.text


def test_the_install_step_fail_names_the_root_lane_dir_as_a_dot():
    (finding,) = provider_findings(_lane(), "vitest", _install(modules=()), False)

    assert "no node_modules at or above . holds it" in finding.text
    assert "run npm ci in ., then" in finding.text


def test_plug_n_play_is_one_note_and_no_alarm():
    (finding,) = provider_findings(_lane(), "vitest", _install(modules=(), pnp=True), False)

    assert finding.level == "note"
    assert ".pnp.cjs" in finding.text and "\n" not in finding.text


@pytest.mark.parametrize("toolchain", [None, "pytest", "go test"])
def test_a_lane_that_spells_no_node_runner_gets_no_finding(toolchain):
    """devDependencies alone name no runner here: the table hands such a lane
    no toolchain, and nothing is said about its node_modules. jest has a row
    of its own (mission-9-05)."""
    assert provider_findings(_lane(command="make cov"), toolchain, _install(modules=()), False) == ()


@pytest.mark.parametrize("install", [_install("vitest"), _install(modules=()), _install(),
                                     _install("vitest", unreadable=(("node_modules/x", "bad"),))],
                         ids=["no-provider", "no-node-modules", "no-vitest", "unreadable"])
def test_a_command_that_changes_directory_first_gets_one_note_and_no_fail(install):
    lane = _lane(command="cd web && npx vitest run --coverage")

    (finding,) = provider_findings(lane, "vitest", install, True)

    assert finding.level == "note"
    assert "doctor read node_modules from the lane's cwd" in finding.text
    assert "\n" not in finding.text


def test_a_changed_directory_over_a_healthy_install_says_nothing():
    assert provider_findings(_lane(), "vitest", _install("vitest", V8), True) == ()


@pytest.mark.parametrize("version", [None, "latest", "", "5", "workspace:*"])
def test_a_vitest_version_that_does_not_parse_still_fails_and_drops_the_pin(version):
    (finding,) = provider_findings(_lane(), "vitest", _install("vitest", version=version), False)

    assert finding.level == "FAIL"
    assert finding.text.startswith("lane 'js' runs vitest and no coverage provider is installed")
    assert 'run npm i -D "@vitest/coverage-v8" in .' in finding.text


def test_a_vitest_below_one_pins_major_and_minor():
    (finding,) = provider_findings(_lane(), "vitest", _install("vitest", version="0.34.6"), False)

    assert 'npm i -D "@vitest/coverage-v8@0.34"' in finding.text


@pytest.mark.parametrize("lockfile, add, install", [
    ("package-lock.json", "npm i -D", "npm ci"),
    (None, "npm i -D", "npm install"),
    ("pnpm-lock.yaml", "pnpm add -D", "pnpm install"),
    ("yarn.lock", "yarn add -D", "yarn install"),
    ("bun.lock", "bun add --dev", "bun install"),
    ("bun.lockb", "bun add --dev", "bun install"),
])
def test_the_lines_name_the_package_manager_the_lockfile_shows(lockfile, add, install):
    (provider,) = provider_findings(_lane(), "vitest", _install("vitest", lockfile=lockfile), False)
    (step,) = provider_findings(_lane(), "vitest", _install(lockfile=lockfile), False)

    assert f'run {add} "@vitest/coverage-v8@5" in .' in provider.text
    assert f"run {install} in ., then" in step.text
    assert PACKAGE_MANAGERS.get(lockfile, NO_LOCKFILE) == (add, install)


def test_an_unreadable_provider_is_one_warn_naming_the_file_and_counts_as_absent():
    unread = ("node_modules/@vitest/coverage-v8/package.json", "it is not UTF-8")

    found = provider_findings(_lane(), "vitest", _install("vitest", unreadable=(unread,)), False)

    assert [f.level for f in found] == ["WARN", "FAIL"]
    assert found[0].text.startswith("node_modules/@vitest/coverage-v8/package.json: it is not UTF-8")
    assert "no coverage provider is installed" in found[1].text


def test_the_lines_spell_crapkit_the_way_they_are_handed():
    (finding,) = provider_findings(_lane(), "vitest", _install("vitest"), False, crapkit="python -m crapkit")

    assert "`python -m crapkit coverage`" in finding.text and "`python -m crapkit doctor`" in finding.text


# --- a provider built for another vitest major (mission-9-04) -----------------------------
#
# A provider is built for one vitest major, one minor below 1.0. npm refuses
# the pair with ERESOLVE, so a user who forced past it, or who upgraded vitest
# and left the provider behind, learned of it from a failed coverage run.

def _pair(vitest, *, lockfile: str | None = "package-lock.json", package_dir: str = "web",
          **providers) -> NodeInstall:
    """A NodeInstall holding vitest at `vitest` and each provider at its own
    version, as npm_package reads package.json: `v8=` and `istanbul=`."""
    names = {"v8": V8, "istanbul": ISTANBUL}
    packages = {"vitest": npm_package({"name": "vitest", "version": vitest}),
                **{names[key]: npm_package({"name": names[key], "version": version})
                   for key, version in providers.items()}}
    return NodeInstall(False, ("node_modules",), MappingProxyType(packages), lockfile, package_dir)


MISMATCH_WARN = ("lane 'js': @vitest/coverage-v8 4.1.0 is built for vitest 4, and vitest here is 5.0.1 - "
                 'run npm i -D "@vitest/coverage-v8@5" in web')

PAIRS = [
    ("5.0.1", {"v8": "4.1.0"}, ["WARN"]),
    ("5.0.1", {"v8": "5.2.0"}, []),
    ("0.34.6", {"v8": "0.33.0"}, ["WARN"]),
    ("0.34.1", {"v8": "0.34.6"}, []),
    ("5.0.0-beta.1", {"v8": "5.0.1"}, []),
    ("5.0.1", {"v8": "5.0.1", "istanbul": "4.1.0"}, ["WARN"]),
    ("5.0.1", {"istanbul": "6.0.0"}, ["WARN"]),
]


@pytest.mark.parametrize("vitest, providers, levels", PAIRS,
                         ids=["5-with-4", "5-with-5", "0.34-with-0.33", "0.34-with-0.34", "beta-with-5",
                              "v8-ok-istanbul-4", "istanbul-ahead"])
def test_each_pair_gets_its_findings(vitest, providers, levels):
    assert [f.level for f in provider_findings(_lane(), "vitest", _pair(vitest, **providers), False)] == levels


def test_a_provider_from_another_major_is_one_warn_quoting_the_install_line_at_the_vitest_major():
    found = provider_findings(_lane(), "vitest", _pair("5.0.1", v8="4.1.0"), False)

    assert found == (Finding("WARN", MISMATCH_WARN),)


def test_below_one_the_warn_names_major_and_minor():
    (finding,) = provider_findings(_lane(), "vitest", _pair("0.34.6", v8="0.33.0"), False)

    assert "@vitest/coverage-v8 0.33.0 is built for vitest 0.33, and vitest here is 0.34.6" in finding.text
    assert finding.text.endswith('run npm i -D "@vitest/coverage-v8@0.34" in web')


def test_two_providers_warn_on_the_mismatched_one_only():
    (finding,) = provider_findings(_lane(), "vitest", _pair("5.0.1", v8="5.0.1", istanbul="4.1.0"), False)

    assert finding.text.startswith("lane 'js': @vitest/coverage-istanbul 4.1.0 is built for vitest 4")
    assert 'run npm i -D "@vitest/coverage-istanbul@5" in web' in finding.text
    assert "coverage-v8" not in finding.text


@pytest.mark.parametrize("vitest, provider", [
    ("5.0.1", None), ("5.0.1", 4), ("5.0.1", "latest"), ("5.0.1", "4"), ("5.0.1", "04.1.0"),
    (None, "4.1.0"), (5, "4.1.0"), ("latest", "4.1.0"), ("workspace:*", "4.1.0"),
], ids=["provider-none", "provider-number", "provider-tag", "provider-major-only", "provider-leading-zero",
        "vitest-none", "vitest-number", "vitest-tag", "vitest-workspace"])
def test_a_version_that_is_not_a_string_or_does_not_parse_gives_no_warn(vitest, provider):
    """npm_package keeps a version only when package.json holds a string."""
    assert provider_findings(_lane(), "vitest", _pair(vitest, v8=provider), False) == ()


def test_only_a_mismatched_provider_is_the_warn_and_no_fail():
    """A provider is present, so the no-provider FAIL is not owed."""
    assert [f.level for f in provider_findings(_lane(), "vitest", _pair("5.0.1", v8="4.1.0"), False)] == ["WARN"]


def test_a_mismatch_under_a_cd_is_the_cd_note():
    lane = _lane(command="cd web && npx vitest run --coverage")

    (finding,) = provider_findings(lane, "vitest", _pair("5.0.1", v8="4.1.0"), True)

    assert finding.level == "note"
    assert "doctor read node_modules from the lane's cwd" in finding.text


@pytest.mark.parametrize("lockfile, add", [(None, "npm i -D"), ("pnpm-lock.yaml", "pnpm add -D"),
                                           ("yarn.lock", "yarn add -D"), ("bun.lock", "bun add --dev")])
def test_the_warn_names_the_package_manager_the_lockfile_shows(lockfile, add):
    (finding,) = provider_findings(_lane(), "vitest", _pair("5.0.1", lockfile=lockfile, package_dir=".",
                                                             v8="4.1.0"), False)

    assert finding.text.endswith(f'- run {add} "@vitest/coverage-v8@5" in .')


def test_the_warn_trims_the_versions_it_quotes():
    (finding,) = provider_findings(_lane(), "vitest", _pair(" 5.0.1 ", v8=" 4.1.0\n"), False)

    assert finding == Finding("WARN", MISMATCH_WARN)


# --- _node_install: real trees -------------------------------------------------------

def _write_package(directory: Path, name: str, version: str = "5.0.1") -> Path:
    path = directory / "node_modules" / name / "package.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"name": name, "version": version}), encoding="utf-8")
    return path


def test_the_provider_in_the_lane_directory_is_found(tmp_path):
    _write_package(tmp_path, "vitest")
    _write_package(tmp_path, V8)

    install = admin._node_install(tmp_path, VITEST_PACKAGES, tmp_path)

    assert sorted(install.packages) == ["@vitest/coverage-v8", "vitest"]
    assert install.packages["vitest"].version == "5.0.1"
    assert install.node_modules == ("node_modules",) and not install.pnp


def test_a_provider_hoisted_to_the_repo_root_is_found_from_a_nested_lane(tmp_path):
    web = tmp_path / "packages" / "web"
    web.mkdir(parents=True)
    (web / "package.json").write_text("{}", encoding="utf-8")
    (tmp_path / "pnpm-lock.yaml").write_text("", encoding="utf-8")
    _write_package(tmp_path, "vitest")
    _write_package(tmp_path, V8)

    install = admin._node_install(web, VITEST_PACKAGES, tmp_path)

    assert sorted(install.packages) == ["@vitest/coverage-v8", "vitest"]
    assert install.package_dir == "packages/web"
    assert install.lockfile == "pnpm-lock.yaml"


def test_the_nearest_node_modules_holding_a_name_wins(tmp_path):
    web = tmp_path / "web"
    _write_package(tmp_path, "vitest", "4.1.0")
    _write_package(web, "vitest", "5.0.1")

    install = admin._node_install(web, VITEST_PACKAGES, tmp_path)

    assert install.packages["vitest"].version == "5.0.1"
    assert install.node_modules == ("web/node_modules", "node_modules")


def _pnpm_layout(root: Path, link) -> None:
    """node_modules/@vitest/coverage-v8 as pnpm lays it: a link into the store
    under node_modules/.pnpm."""
    _write_package(root, "vitest")
    store = root / "node_modules" / ".pnpm" / "@vitest+coverage-v8@5.0.1" / "node_modules" / V8
    store.mkdir(parents=True)
    (store / "package.json").write_text(json.dumps({"name": V8, "version": "5.0.1"}), encoding="utf-8")
    (root / "node_modules" / "@vitest").mkdir(exist_ok=True)
    link(root / "node_modules" / V8, store)


def test_a_pnpm_symlink_into_the_store_resolves(tmp_path):
    def symlink(link: Path, target: Path) -> None:
        try:
            link.symlink_to(target, target_is_directory=True)
        except OSError as exc:  # Windows without the symlink privilege
            pytest.skip(f"this account cannot make a symlink: {exc}")

    _pnpm_layout(tmp_path, symlink)

    assert V8 in admin._node_install(tmp_path, VITEST_PACKAGES, tmp_path).packages


def test_the_pnpm_layout_built_with_a_junction_resolves(tmp_path):
    """A junction on Windows, which needs no privilege; a symlink elsewhere."""
    _pnpm_layout(tmp_path, link_directory)

    assert V8 in admin._node_install(tmp_path, VITEST_PACKAGES, tmp_path).packages


def test_a_utf16_provider_package_json_is_one_warn_naming_it_and_the_provider_is_absent(tmp_path):
    _write_package(tmp_path, "vitest")
    path = _write_package(tmp_path, V8)
    path.write_bytes("\ufeff{}".encode("utf-16-le"))

    install = admin._node_install(tmp_path, VITEST_PACKAGES, tmp_path)
    found = provider_findings(_lane(), "vitest", install, False)

    assert V8 not in install.packages
    (warn,) = [f for f in found if f.level == "WARN"]
    assert warn.text.startswith("node_modules/@vitest/coverage-v8/package.json: ")
    assert [f.level for f in found] == ["WARN", "FAIL"]


def test_an_unreadable_name_is_settled_where_it_was_met(tmp_path):
    """The nearest copy decides, as Node's resolution would load it: a copy
    further up is not read in its place."""
    web = tmp_path / "web"
    _write_package(web, V8).write_bytes(b"not json")
    _write_package(tmp_path, V8)

    install = admin._node_install(web, VITEST_PACKAGES, tmp_path)

    assert V8 not in install.packages
    assert [path for path, _ in install.unreadable] == ["web/node_modules/@vitest/coverage-v8/package.json"]


def test_a_pnp_cjs_above_the_lane_stops_the_walk(tmp_path):
    repo, web = tmp_path / "repo", tmp_path / "repo" / "web"
    web.mkdir(parents=True)
    (repo / ".pnp.cjs").write_text("", encoding="utf-8")
    _write_package(tmp_path, "vitest")

    install = admin._node_install(web, VITEST_PACKAGES, repo)

    assert install.pnp is True
    assert install.node_modules == () and dict(install.packages) == {}


def test_no_package_json_and_no_lockfile_read_as_the_root_and_npm(tmp_path):
    install = admin._node_install(tmp_path, VITEST_PACKAGES, tmp_path)

    assert (install.package_dir, install.lockfile) == (".", None)


def test_a_lane_directory_outside_the_root_reads_its_own_directory_only_for_the_lockfile(tmp_path):
    outside, root = tmp_path / "elsewhere", tmp_path / "repo"
    outside.mkdir()
    root.mkdir()
    (tmp_path / "yarn.lock").write_text("", encoding="utf-8")

    assert admin._node_install(outside, VITEST_PACKAGES, root).lockfile is None


# --- the cd note ----------------------------------------------------------------------

@pytest.mark.parametrize("command, changes", [
    ("cd web && npx vitest run --coverage", True),
    ("pushd web && npx vitest run --coverage", True),
    ("npx vitest run --coverage", False),
    ("npm run build && npx vitest run --coverage", False),
    ("npx vitest run --coverage && cd ..", False),
])
def test_a_cd_ahead_of_the_last_segment_changes_directory(command, changes):
    assert admin._changes_dir(command) is changes


# --- which lanes reach the check: real package.json files ---------------------------------
#
# vitest counts as spelled in the command, in the stem of a script node runs, or in the
# package.json script `npm run X`, `pnpm X` or `yarn X` runs, three scripts deep.

SCRIPTS = {
    "test": "vitest run",
    "cov": "npm run unit",
    "unit": "vitest run --coverage",
    "a": "npm run b", "b": "npm run c", "c": "npm run d", "d": "vitest run --coverage",
    "plain": "node build.js",
}


def _vitest_without_provider(root: Path, package: dict) -> admin.PackageMap:
    """`root` with a package.json holding `package`, read through the one
    reader, and a node_modules holding vitest and no provider."""
    (root / "package.json").write_text(json.dumps(package), encoding="utf-8")
    _write_package(root, "vitest")
    return admin.PackageMap({"": admin._read_package(root / "package.json", "it")}, {})


@pytest.mark.parametrize("command", [
    "pnpm test -- --coverage",
    "yarn test --coverage",
    "npm run cov",
    "node scripts/run-vitest.mjs",
    "npm run test -- --coverage",
], ids=["pnpm-test", "yarn-test", "two-hops", "script-stem", "init-quickstart"])
def test_a_lane_that_spells_vitest_gets_the_provider_fail(tmp_path, command):
    packages = _vitest_without_provider(tmp_path, {"scripts": SCRIPTS})

    findings = admin._doctor_lane_probes(tmp_path, [_lane(command=command)], packages)

    assert [f.level for f in findings] == ["FAIL"]
    assert findings[0].text.startswith("lane 'js' runs vitest 5.0.1 and no coverage provider is installed")


@pytest.mark.parametrize("command, package", [
    ("npm run a", {"scripts": SCRIPTS}),
    ("make cov", {"scripts": SCRIPTS}),
    ("npm run plain", {"scripts": SCRIPTS, "devDependencies": {"vitest": "5.0.1"}}),
], ids=["four-hops", "make", "devDependencies-only"])
def test_a_lane_that_spells_no_vitest_gets_no_node_finding(tmp_path, command, package):
    packages = _vitest_without_provider(tmp_path, package)

    assert admin._doctor_lane_probes(tmp_path, [_lane(command=command)], packages) == []


def test_three_script_hops_still_reach_vitest(tmp_path):
    scripts = {"a": "npm run b", "b": "npm run c", "c": "vitest run --coverage"}
    packages = _vitest_without_provider(tmp_path, {"scripts": scripts})

    assert [f.level for f in admin._doctor_lane_probes(tmp_path, [_lane(command="npm run a")], packages)] \
        == ["FAIL"]


def test_two_vitest_lanes_over_one_node_modules_fail_once_each(tmp_path):
    packages = _vitest_without_provider(tmp_path, {"scripts": SCRIPTS})
    lanes = [_lane("unit", "npx vitest run --coverage"), _lane("ui", "npm run test -- --coverage")]

    findings = admin._doctor_lane_probes(tmp_path, lanes, packages)

    assert [(f.level, f.text.split(" runs ")[0]) for f in findings] == [
        ("FAIL", "lane 'unit'"), ("FAIL", "lane 'ui'")]


def test_a_vitest_lane_never_reaches_the_pytest_note(tmp_path, monkeypatch):
    def boom(spec, lane):
        raise AssertionError("a vitest lane has no python to probe")

    monkeypatch.setattr(admin, "_lane_first_run_note", boom)

    assert [f.level for f in admin._doctor_lane_probes(tmp_path, [_lane()])] == ["FAIL"]


def test_the_lines_spell_crapkit_by_the_self_rule(tmp_path):
    (finding,) = admin._doctor_lane_probes(tmp_path, [_lane()])

    assert f"`{_self()} coverage` will exit 5" in finding.text
    assert finding.text.endswith(f"then `{_self()} doctor`")


# --- init prints the same sentences as notes -------------------------------------------

def test_init_prints_each_finding_as_a_note(tmp_path, capsys):
    packages = _vitest_without_provider(tmp_path, {"scripts": SCRIPTS})
    lane = _lane(command="npm run test -- --coverage")

    admin._warn_first_run(tmp_path, (lane,), packages)
    (finding,) = admin._doctor_lane_probes(tmp_path, [lane], packages)

    assert capsys.readouterr().err.splitlines() == [f"note: {finding.text}"]


def test_init_stays_quiet_once_the_provider_is_installed(tmp_path, capsys):
    packages = _vitest_without_provider(tmp_path, {"scripts": SCRIPTS})
    _write_package(tmp_path, V8)

    admin._warn_first_run(tmp_path, (_lane(),), packages)

    assert capsys.readouterr().err == ""


# --- no spawn ----------------------------------------------------------------------------

FIXTURES = {
    "no-provider": lambda root: _write_package(root, "vitest"),
    "provider": lambda root: (_write_package(root, "vitest"), _write_package(root, V8)),
    "no-node-modules": lambda root: None,
    "no-vitest": lambda root: (root / "node_modules").mkdir(),
    "pnp": lambda root: (root / ".pnp.cjs").write_text("", encoding="utf-8"),
    "pnpm": lambda root: _pnpm_layout(root, link_directory),
    "unreadable": lambda root: (_write_package(root, "vitest"), _write_package(root, V8).write_bytes(b"\xff")),
}


@pytest.mark.parametrize("fixture", FIXTURES)
@pytest.mark.parametrize("command", ["npx vitest run --coverage", "cd web && npx vitest run --coverage"])
def test_the_node_probe_starts_no_process(tmp_path, monkeypatch, capsys, fixture, command):
    def refuse(*args, **kwargs):
        raise AssertionError("the node probe must start no process")

    monkeypatch.setattr(procs, "run_bounded", refuse)
    monkeypatch.setattr(subprocess, "Popen", refuse)
    FIXTURES[fixture](tmp_path)

    admin._doctor_lane_probes(tmp_path, [_lane(command=command)])
    admin._warn_first_run(tmp_path, (_lane(command=command),))
    capsys.readouterr()


# --- doctor's exit, --json and the notes it keeps to its text -----------------------------

def _vitest_repo(repo: Path, command: str) -> Path:
    """The in-process repo with one lane running `command`."""
    text = (repo / "crapkit.toml").read_text(encoding="utf-8")
    (repo / "crapkit.toml").write_text(text.replace('command = "python -c pass"', f'command = "{command}"', 1),
                                       encoding="utf-8")
    return repo


@pytest.fixture
def healthy_lanes(monkeypatch):
    """Every lane passes the checks that run before the probes: the runner
    words these lanes name need not be on this machine's PATH."""
    monkeypatch.setattr(admin, "_lane_problems_of", lambda root, lane: [])


def _doctor(repo: Path, capsys, *flags: str) -> tuple[int, str]:
    code = main(["doctor", *flags, "--repo", str(repo)])
    return code, capsys.readouterr().out


def test_doctor_exits_1_on_the_provider_fail_and_json_carries_it_in_problems(repo, capsys, healthy_lanes):
    _vitest_repo(repo, "npx vitest run --coverage")
    _write_package(repo, "vitest")

    code, text = _doctor(repo, capsys)
    json_code, report = _doctor(repo, capsys, "--json")
    payload = json.loads(report)

    assert code == 1 and json_code == 1
    provider = [line for line in payload["problems"] if "no coverage provider is installed" in line]
    assert provider and f"FAIL {provider[0]}" in text.splitlines()


def test_doctor_exits_1_on_the_install_step_fail(repo, capsys, healthy_lanes):
    _vitest_repo(repo, "npx vitest run --coverage")

    code, report = _doctor(repo, capsys, "--json")

    assert code == 1
    assert any("no node_modules at or above . holds it" in line for line in json.loads(report)["problems"])


@pytest.mark.parametrize("command, setup", [
    ("npx vitest run --coverage", lambda repo: (repo / ".pnp.cjs").write_text("", encoding="utf-8")),
    ("cd src && npx vitest run --coverage", lambda repo: None),
], ids=["pnp", "cd"])
def test_the_pnp_and_cd_notes_print_in_the_text_and_reach_no_json_list(repo, capsys, healthy_lanes,
                                                                         command, setup):
    _vitest_repo(repo, command)
    setup(repo)

    code, text = _doctor(repo, capsys)
    _, report = _doctor(repo, capsys, "--json")
    payload = json.loads(report)

    assert code == 0, text
    assert [line for line in text.splitlines() if line.startswith("note lane 'unit' runs vitest")], text
    assert [line for line in payload["problems"] + payload["warnings"] if "node_modules" in line] == []


def test_the_provider_installed_doctor_has_no_node_line(repo, capsys, healthy_lanes):
    _vitest_repo(repo, "npx vitest run --coverage")
    _write_package(repo, "vitest")
    _write_package(repo, V8)

    code, text = _doctor(repo, capsys)

    assert code == 0, text
    assert "node_modules" not in text and "coverage provider" not in text


def test_doctor_reads_no_node_package_for_a_lane_spelling_no_vitest(repo, capsys, healthy_lanes, monkeypatch):
    """The ui lane keeps `python -c pass`, the unit lane spells nothing either:
    neither reads node_modules."""
    calls = []
    monkeypatch.setattr(admin, "_node_install", lambda *args: calls.append(args))

    _doctor(repo, capsys)

    assert calls == []


def test_the_unreadable_provider_warn_reaches_json_warnings(repo, capsys, healthy_lanes):
    _vitest_repo(repo, "npx vitest run --coverage")
    _write_package(repo, "vitest")
    _write_package(repo, V8).write_bytes("\ufeff{}".encode("utf-16-le"))

    _, report = _doctor(repo, capsys, "--json")
    payload = json.loads(report)

    assert [line for line in payload["warnings"]
            if line.startswith("node_modules/@vitest/coverage-v8/package.json: ")]
    assert [line for line in payload["problems"] if "no coverage provider is installed" in line]


def test_the_major_mismatch_warn_leaves_doctor_at_0_and_reaches_json_warnings(repo, capsys, healthy_lanes):
    _vitest_repo(repo, "npx vitest run --coverage")
    _write_package(repo, "vitest", "5.0.1")
    _write_package(repo, V8, "4.1.0")

    code, text = _doctor(repo, capsys)
    json_code, report = _doctor(repo, capsys, "--json")
    payload = json.loads(report)

    assert (code, json_code) == (0, 0), text
    (warn,) = [line for line in payload["warnings"] if "is built for vitest 4" in line]
    assert warn.startswith("lane 'unit': @vitest/coverage-v8 4.1.0 is built for vitest 4, and vitest here is 5.0.1")
    assert f"WARN {warn}" in text.splitlines()
    assert [line for line in payload["problems"] if "coverage-v8" in line] == []


def test_init_prints_the_major_mismatch_as_a_note(tmp_path, capsys):
    packages = _vitest_without_provider(tmp_path, {"scripts": SCRIPTS})
    _write_package(tmp_path, V8, "4.1.0")
    lane = _lane(command="npm run test -- --coverage")

    admin._warn_first_run(tmp_path, (lane,), packages)

    assert capsys.readouterr().err.splitlines() == [
        "note: lane 'js': @vitest/coverage-v8 4.1.0 is built for vitest 4, and vitest here is 5.0.1 - "
        'run npm i -D "@vitest/coverage-v8@5" in .']


def test_the_doctor_payload_gains_no_key(repo, capsys, healthy_lanes):
    _, before = _doctor(repo, capsys, "--json")
    _vitest_repo(repo, "npx vitest run --coverage")
    _, after = _doctor(repo, capsys, "--json")

    assert sorted(json.loads(after)) == sorted(json.loads(before))


def test_a_namespace_lane_reads_like_a_config_lane(tmp_path):
    """init hands the first-run probe the lanes it wrote; their cwd and
    command are all the vitest row reads."""
    lane = SimpleNamespace(name="js", command="npx vitest run", cwd="", env=())

    (finding,) = admin._node_findings(tmp_path, lane, "vitest")

    assert finding.level == "FAIL" and "no node_modules at or above ." in finding.text


# --- the jest row (mission-9-05) ----------------------------------------------------------
#
# jest bundles istanbul, so a jest lane is read for jest alone: no node_modules,
# or one holding no jest, is the install-step FAIL a vitest lane gets, and no
# provider is ever owed.

JEST_FAIL = ("lane 'js' runs jest and no node_modules at or above web holds it, so `crapkit coverage` "
             "will exit 5 - run npm ci in web, then `crapkit doctor`")
JEST_PNP = ("lane 'js' runs jest under Yarn Plug'n'Play (a .pnp.cjs at or above .), which keeps no "
            "node_modules for doctor to read: jest install not checked")


def _jest_lane(command: str = "npx jest --coverage", cwd: str = "") -> Lane:
    return _lane(command=command, cwd=cwd)


@pytest.mark.parametrize("install, levels", [
    (_install("jest", version="30.5.2"), []),
    (_install(modules=()), ["FAIL"]),
    (_install(), ["FAIL"]),
    (_install("vitest", *VITEST_PROVIDERS), ["FAIL"]),
    (_install(modules=(), pnp=True), ["note"]),
    (_install("jest", pnp=True), ["note"]),
], ids=["jest-30.5.2", "no-node-modules", "no-jest", "vitest-not-jest", "pnp", "pnp-with-jest"])
def test_each_jest_install_gets_its_findings(install, levels):
    assert [f.level for f in provider_findings(_jest_lane(), "jest", install, False)] == levels


def test_a_jest_lane_with_no_vitest_package_installed_gets_no_provider_finding():
    """The rule under test: jest brings its own istanbul."""
    install = _install("jest", version="30.5.2")

    assert not set(VITEST_PACKAGES) & set(install.packages)
    assert provider_findings(_jest_lane(), "jest", install, False) == ()


@pytest.mark.parametrize("install", [_install(modules=(), package_dir="web"), _install(package_dir="web")],
                         ids=["no-node-modules", "no-jest"])
def test_a_missing_jest_is_the_install_step_fail_quoted_verbatim(install):
    (finding,) = provider_findings(_jest_lane(cwd="web"), "jest", install, False)

    assert finding == Finding("FAIL", JEST_FAIL)
    assert "provider" not in finding.text


@pytest.mark.parametrize("lockfile, install", [
    ("package-lock.json", "npm ci"),
    ("npm-shrinkwrap.json", "npm ci"),
    (None, "npm install"),
    ("pnpm-lock.yaml", "pnpm install"),
    ("yarn.lock", "yarn install"),
    ("bun.lock", "bun install"),
    ("bun.lockb", "bun install"),
])
def test_the_jest_install_step_names_the_package_manager_the_lockfile_shows(lockfile, install):
    (step,) = provider_findings(_jest_lane(), "jest", _install(lockfile=lockfile), False)

    assert step.level == "FAIL"
    assert f"run {install} in ., then" in step.text


def test_a_jest_lane_under_plug_n_play_is_one_note_naming_jest():
    (finding,) = provider_findings(_jest_lane(), "jest", _install(modules=(), pnp=True), False)

    assert finding == Finding("note", JEST_PNP)


@pytest.mark.parametrize("install", [_install(modules=()), _install(),
                                     _install(unreadable=(("node_modules/jest/package.json", "bad"),))],
                         ids=["no-node-modules", "no-jest", "unreadable"])
def test_a_jest_command_that_changes_directory_first_gets_one_note_and_no_fail(install):
    lane = _jest_lane(command="cd web && npx jest --coverage")

    (finding,) = provider_findings(lane, "jest", install, True)

    assert finding.level == "note"
    assert finding.text.startswith("lane 'js' runs jest after a cd, and doctor read node_modules")
    assert finding.text.endswith("jest install not checked there")


def test_an_unreadable_jest_package_json_is_a_warn_and_jest_counts_as_absent():
    unread = ("node_modules/jest/package.json", "it is not UTF-8")

    found = provider_findings(_jest_lane(), "jest", _install(unreadable=(unread,)), False)

    assert [f.level for f in found] == ["WARN", "FAIL"]
    assert found[0].text.startswith("node_modules/jest/package.json: it is not UTF-8")


def test_a_lane_naming_both_runners_in_dev_dependencies_only_is_unknown_and_gets_nothing(tmp_path):
    """The toolchain table answers unknown, so neither row runs."""
    package = {"scripts": {"plain": "node build.js"}, "devDependencies": {"jest": "30.5.2", "vitest": "5.0.1"}}
    (tmp_path / "package.json").write_text(json.dumps(package), encoding="utf-8")
    packages = admin.PackageMap({"": admin._read_package(tmp_path / "package.json", "it")}, {})
    lane = _jest_lane(command="npm run plain")

    assert admin._lane_toolchain(lane, packages).name is None
    assert provider_findings(lane, None, _install(modules=()), False) == ()
    assert admin._doctor_lane_probes(tmp_path, [lane], packages) == []


JEST_SCRIPTS = {
    "test": "jest",
    "a": "npm run b", "b": "npm run c", "c": "npm run d", "d": "jest --coverage",
}


def _jest_repo(root: Path) -> admin.PackageMap:
    """`root` with a package.json whose scripts run jest, an npm lockfile, and
    no node_modules."""
    (root / "package.json").write_text(json.dumps({"scripts": JEST_SCRIPTS}), encoding="utf-8")
    (root / "package-lock.json").write_text("{}", encoding="utf-8")
    return admin.PackageMap({"": admin._read_package(root / "package.json", "it")}, {})


@pytest.mark.parametrize("command", [
    "pnpm test",
    "yarn test",
    "node scripts/run-jest.mjs",
    "npm run test -- --coverage",
    "npx jest --coverage",
], ids=["pnpm-test", "yarn-test", "script-stem", "init-lane", "command"])
def test_a_lane_that_spells_jest_with_no_node_modules_gets_the_install_step_fail(tmp_path, command):
    packages = _jest_repo(tmp_path)

    findings = admin._doctor_lane_probes(tmp_path, [_jest_lane(command=command)], packages)

    assert findings == [Finding("FAIL", f"lane 'js' runs jest and no node_modules at or above . holds it, so "
                                        f"`{_self()} coverage` will exit 5 - run npm ci in ., then "
                                        f"`{_self()} doctor`")]


def test_four_script_hops_before_jest_get_no_finding(tmp_path):
    packages = _jest_repo(tmp_path)

    assert admin._doctor_lane_probes(tmp_path, [_jest_lane(command="npm run a")], packages) == []


def test_an_installed_jest_gets_no_finding_through_the_probe(tmp_path):
    packages = _jest_repo(tmp_path)
    _write_package(tmp_path, "jest", "30.5.2")

    assert admin._node_install(tmp_path, ("jest",), tmp_path).packages["jest"].version == "30.5.2"
    assert admin._doctor_lane_probes(tmp_path, [_jest_lane(command="npm run test -- --coverage")],
                                     packages) == []


def test_the_jest_row_reads_jest_alone(tmp_path, monkeypatch):
    calls = []
    real = admin._node_install

    def recorded(lane_dir, names, root):
        calls.append(tuple(names))
        return real(lane_dir, names, root)

    monkeypatch.setattr(admin, "_node_install", recorded)

    admin._doctor_lane_probes(tmp_path, [_jest_lane()])

    assert calls == [("jest",)]


def test_init_prints_the_jest_install_step_as_a_note(tmp_path, capsys):
    packages = _jest_repo(tmp_path)
    lane = _jest_lane(command="npm run test -- --coverage")

    admin._warn_first_run(tmp_path, (lane,), packages)
    (finding,) = admin._doctor_lane_probes(tmp_path, [lane], packages)

    assert capsys.readouterr().err.splitlines() == [f"note: {finding.text}"]
    assert finding.text.startswith("lane 'js' runs jest and no node_modules at or above . holds it")


def test_doctor_exits_1_on_the_jest_install_step_fail_and_json_carries_it(repo, capsys, healthy_lanes):
    _vitest_repo(repo, "npx jest --coverage")

    code, text = _doctor(repo, capsys)
    json_code, report = _doctor(repo, capsys, "--json")
    problems = [line for line in json.loads(report)["problems"] if " runs jest and no node_modules" in line]

    assert (code, json_code) == (1, 1), text
    assert problems[0].startswith("lane 'unit' runs jest and no node_modules at or above . holds it")
    assert f"FAIL {problems[0]}" in text.splitlines()


def test_doctor_is_clean_once_jest_is_installed(repo, capsys, healthy_lanes):
    _vitest_repo(repo, "npx jest --coverage")
    _write_package(repo, "jest", "30.5.2")

    code, text = _doctor(repo, capsys)

    assert code == 0, text
    assert "node_modules" not in text


# --- monorepo lockfile resolution at git top ---------------------------------------------

@pytest.mark.parametrize("lockfile, add, install", [
    ("pnpm-lock.yaml", "pnpm add -D", "pnpm install"),
    ("yarn.lock", "yarn add -D", "yarn install"),
    ("bun.lock", "bun add --dev", "bun install"),
    ("package-lock.json", "npm i -D", "npm ci"),
])
def test_a_monorepo_subdir_finds_the_lockfile_at_git_top(tmp_path, lockfile, add, install):
    (tmp_path / ".git").mkdir()
    (tmp_path / lockfile).write_text("", encoding="utf-8")
    _write_package(tmp_path, "vitest")
    web = tmp_path / "packages" / "web"
    api = tmp_path / "packages" / "api"
    web.mkdir(parents=True)
    api.mkdir(parents=True)
    (web / "package.json").write_text("{}", encoding="utf-8")
    (api / "package.json").write_text("{}", encoding="utf-8")

    web_install = admin._node_install(web, VITEST_PACKAGES, web)
    api_install = admin._node_install(api, ("jest",), api)
    (web_finding,) = provider_findings(_lane(), "vitest", web_install, False)
    (api_finding,) = provider_findings(_jest_lane(), "jest", api_install, False)

    assert web_install.lockfile == lockfile and web_install.package_dir == "."
    assert api_install.lockfile == lockfile and api_install.package_dir == "."
    assert f'run {add} "@vitest/coverage-v8@5" in .' in web_finding.text
    assert f"run {install} in ." in api_finding.text


def test_the_lockfile_walk_stops_at_a_git_file_and_prefers_a_nearer_lockfile(tmp_path):
    (tmp_path / "yarn.lock").write_text("", encoding="utf-8")
    worktree = tmp_path / "wt"
    web = worktree / "packages" / "web"
    web.mkdir(parents=True)
    (worktree / ".git").write_text("gitdir: ../.git/worktrees/wt\n", encoding="utf-8")
    (worktree / "pnpm-lock.yaml").write_text("", encoding="utf-8")

    assert admin._node_install(web, VITEST_PACKAGES, web).lockfile == "pnpm-lock.yaml"

    (web / "bun.lock").write_text("", encoding="utf-8")
    assert admin._node_install(web, VITEST_PACKAGES, web).lockfile == "bun.lock"

    (web / "bun.lock").unlink()
    (worktree / "pnpm-lock.yaml").unlink()
    assert admin._node_install(web, VITEST_PACKAGES, web).lockfile is None


def test_init_and_doctor_in_a_pnpm_monorepo_subdir_name_pnpm_commands(tmp_path, capsys,
                                                                     healthy_lanes):
    root = repository(tmp_path / "mono")
    js = b"export function f(x) {\n  if (x) { return 1; }\n  return 2;\n}\n"
    web_pkg = b'{"name": "web", "scripts": {"test": "vitest run"}}\n'
    api_pkg = b'{"name": "api", "scripts": {"test": "jest"}}\n'
    commit(root, files={
        b"pnpm-lock.yaml": b"lockfileVersion: '9.0'\n",
        b"packages/web/package.json": web_pkg,
        b"packages/web/src/app.js": js,
        b"packages/api/package.json": api_pkg,
        b"packages/api/src/app.js": js,
    })
    checkout(root)
    _write_package(root, "vitest", "5.0.1")

    web, api = root / "packages" / "web", root / "packages" / "api"
    assert main(["init", "--repo", str(web)]) == 0
    web_init_err = capsys.readouterr().err
    assert 'run pnpm add -D "@vitest/coverage-v8@5" in .' in web_init_err

    code, web_report = _doctor(web, capsys, "--json")
    assert code == 1
    assert any('run pnpm add -D "@vitest/coverage-v8@5" in .' in line
               for line in json.loads(web_report)["problems"])

    assert main(["init", "--repo", str(api)]) == 0
    api_init_err = capsys.readouterr().err
    assert "run pnpm install in ." in api_init_err

    code, api_report = _doctor(api, capsys, "--json")
    assert code == 1
    assert any("run pnpm install in ." in line for line in json.loads(api_report)["problems"])


# --- degraded inputs: unreadable package.json and broken sqlite store --------------------

def test_permission_error_on_provider_package_json_warns_without_crashing(repo, capsys,
                                                                          healthy_lanes,
                                                                          monkeypatch):
    _vitest_repo(repo, "npx vitest run --coverage")
    _write_package(repo, "vitest", "5.0.1")
    blocked = _write_package(repo, V8, "5.0.1")
    real_read_bytes = Path.read_bytes

    def deny(self):
        if self == blocked:
            raise PermissionError(errno.EACCES, "Permission denied", str(self))
        return real_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", deny)

    admin._warn_first_run(repo, (_lane(),))
    init_err = capsys.readouterr().err
    assert "node_modules/@vitest/coverage-v8/package.json: it cannot be read (Permission denied)" in init_err
    assert "no coverage provider is installed" in init_err

    code, text = _doctor(repo, capsys)
    json_code, report = _doctor(repo, capsys, "--json")
    payload = json.loads(report)

    assert (code, json_code) == (1, 1), text
    assert any("node_modules/@vitest/coverage-v8/package.json: it cannot be read (Permission denied)"
               in line for line in payload["warnings"])
    assert any("no coverage provider is installed" in line for line in payload["problems"])


def test_doctor_warns_cleanly_on_a_corrupt_store(repo, capsys, healthy_lanes):
    store = repo / ".crapkit" / "crap.sqlite"
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_bytes(b"not a sqlite database\n")

    code, text = _doctor(repo, capsys)
    json_code, report = _doctor(repo, capsys, "--json")
    payload = json.loads(report)

    assert (code, json_code) == (0, 0), text
    store_warns = [line for line in payload["warnings"] if ".crapkit/crap.sqlite cannot be opened" in line]
    assert len(store_warns) == 1
    assert f"WARN {store_warns[0]}" in text.splitlines()
    assert payload["newest_run"] is None
    assert payload["store"]["present"] is True
    assert payload["store"]["size_bytes"] > 0


def test_doctor_warns_cleanly_on_a_readonly_zero_byte_store(repo, capsys, healthy_lanes,
                                                            monkeypatch):
    store = repo / ".crapkit" / "crap.sqlite"
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_bytes(b"")

    def readonly(_path):
        raise sqlite3.OperationalError("attempt to write a readonly database")

    monkeypatch.setattr(admin, "SnapshotStore", readonly)

    code, text = _doctor(repo, capsys)
    json_code, report = _doctor(repo, capsys, "--json")
    payload = json.loads(report)

    assert (code, json_code) == (0, 0), text
    store_warns = [line for line in payload["warnings"]
                   if ".crapkit/crap.sqlite cannot be opened (attempt to write a readonly database)" in line]
    assert len(store_warns) == 1
    assert f"WARN {store_warns[0]}" in text.splitlines()
    assert payload["newest_run"] is None
    assert payload["store"] == {"path": ".crapkit/crap.sqlite", "present": True, "size_bytes": 0}


@pytest.mark.parametrize("blocked_rel, expected", [
    ("node_modules", "no node_modules at or above . holds it"),
    ("node_modules/@vitest", "no coverage provider is installed"),
], ids=["unsearchable-node-modules", "unsearchable-at-vitest"])
def test_permission_error_from_is_file_on_node_modules_does_not_crash(repo, capsys, healthy_lanes,
                                                                      monkeypatch, blocked_rel,
                                                                      expected):
    _vitest_repo(repo, "npx vitest run --coverage")
    _write_package(repo, "vitest", "5.0.1")
    _write_package(repo, V8, "5.0.1")
    blocked = (repo / blocked_rel).resolve()
    real_is_file = Path.is_file

    def deny(self):
        resolved = self.resolve()
        if resolved != blocked and blocked in resolved.parents:
            raise PermissionError(errno.EACCES, "Permission denied", str(self))
        return real_is_file(self)

    monkeypatch.setattr(Path, "is_file", deny)

    admin._warn_first_run(repo, (_lane(),))
    assert expected in capsys.readouterr().err

    code, text = _doctor(repo, capsys)
    json_code, report = _doctor(repo, capsys, "--json")
    payload = json.loads(report)

    assert (code, json_code) == (1, 1), text
    assert any(expected in line for line in payload["problems"])
    assert any(line.startswith("FAIL ") and expected in line for line in text.splitlines())


def test_permission_error_in_node_install_helpers_does_not_crash(tmp_path, monkeypatch):
    web = tmp_path / "packages" / "web"
    web.mkdir(parents=True)
    blocked = tmp_path.resolve()
    real_is_file = Path.is_file
    real_is_dir = Path.is_dir
    real_exists = Path.exists

    def deny_file(self):
        if self.parent.resolve() == blocked and self.name in (".pnp.cjs", "package-lock.json",
                                                              "pnpm-lock.yaml", "package.json"):
            raise PermissionError(errno.EACCES, "Permission denied", str(self))
        return real_is_file(self)

    def deny_dir(self):
        if self.parent.resolve() == blocked and self.name == "node_modules":
            raise PermissionError(errno.EACCES, "Permission denied", str(self))
        return real_is_dir(self)

    def deny_exists(self):
        if self.parent.resolve() == blocked and self.name == ".git":
            raise PermissionError(errno.EACCES, "Permission denied", str(self))
        return real_exists(self)

    monkeypatch.setattr(Path, "is_file", deny_file)
    monkeypatch.setattr(Path, "is_dir", deny_dir)
    monkeypatch.setattr(Path, "exists", deny_exists)

    install = admin._node_install(web, VITEST_PACKAGES, web)

    assert install.pnp is False
    assert install.packages == {}


def test_permission_error_on_root_package_json_does_not_crash_doctor_or_lane_lint(
        repo, capsys, healthy_lanes, monkeypatch):
    _vitest_repo(repo, "npm run test -- --coverage")
    pkg = repo / "package.json"
    pkg.write_text(json.dumps({"name": "demo", "scripts": {"test": "vitest run"}}), encoding="utf-8")
    commit_all(repo, "add package.json")
    _write_package(repo, "vitest", "5.0.1")
    _write_package(repo, V8, "5.0.1")
    blocked = pkg.resolve()
    real_read_bytes = Path.read_bytes

    def deny(self):
        if self.resolve() == blocked:
            raise PermissionError(errno.EACCES, "Permission denied", str(self))
        return real_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", deny)

    assert lane_command._package_at(repo) is None
    assert lane_command.lint(_lane(command="npm run test -- --coverage"), repo) == ()

    code, text = _doctor(repo, capsys)
    json_code, report = _doctor(repo, capsys, "--json")
    payload = json.loads(report)

    assert (code, json_code) == (0, 0), text
    warns = [line for line in payload["warnings"]
             if "package.json: it cannot be read (Permission denied)" in line]
    assert len(warns) == 1
    assert f"WARN {warns[0]}" in text.splitlines()


def test_permission_error_from_is_file_in_lane_command_returns_none(tmp_path, monkeypatch):
    real_is_file = Path.is_file

    def deny(self):
        if self.name == "package.json":
            raise PermissionError(errno.EACCES, "Permission denied", str(self))
        return real_is_file(self)

    monkeypatch.setattr(Path, "is_file", deny)

    assert lane_command._is_file(tmp_path / "package.json") is False
    assert lane_command._nearest_package_dir(tmp_path, "") is None
    assert lane_command._package_at(tmp_path) is None
