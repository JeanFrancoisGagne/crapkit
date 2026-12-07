"""End-to-end: the TypeScript start on a vitest repo whose node_modules holds no
coverage provider.

Before 0.9.0 init and doctor both passed this repo and the first `crapkit
coverage` exited 5 with vitest's MISSING DEPENDENCY. Now init prints a note
naming the install line, doctor FAILs with the same sentence and exits 1, and
once the provider is in node_modules doctor is clean. A provider built for
another vitest major is a WARN: doctor exits 0, init notes it, and check_config
returns it in `warnings`. node_modules is written
as an install leaves it, untracked, and nothing here runs npm: the deploy cells
lin-uvtool-ts-quickstart and win-ts-quickstart run the real install offline.
A jest repo nobody installed gets the install-step FAIL alone, and
lin-jest-start runs doctor on either side of the real `npm ci`.

The lane init writes runs `npm run test -- ...`, and doctor FAILs a lane whose
runner does not resolve on PATH before it probes it, so the child's PATH starts
with an `npm` that answers `--version` and does nothing else.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

from conftest import cli_runner, git_commit_all, git_init_repo

LOCK = {"name": "calc", "lockfileVersion": 3, "requires": True, "packages": {}}
PACKAGE = {"name": "calc", "private": True, "type": "module", "scripts": {"test": "vitest run"},
           "devDependencies": {"vitest": "5.0.1"}}
# The sentence both commands print, with crapkit spelled whichever way this
# environment resolves it.
PROVIDER = re.compile(r"lane 'js' runs vitest 5\.0\.1 and no coverage provider is installed, so `(.+) coverage` "
                      r'will exit 5 \(MISSING DEPENDENCY\) - run npm i -D "@vitest/coverage-v8@5" in \., then '
                      r"`(.+) doctor`")
INSTALL = re.compile(r"lane 'js' runs vitest and no node_modules at or above \. holds it, so `.+ coverage` "
                     r"will exit 5 - run npm ci in \., then `.+ doctor`")


@pytest.fixture()
def npm_on_path(tmp_path: Path) -> dict:
    """A PATH whose first entry holds an `npm` that exits 0 for anything."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    if os.name == "nt":
        (bin_dir / "npm.cmd").write_text("@exit /b 0\r\n", encoding="utf-8")
    else:
        shim = bin_dir / "npm"
        shim.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        shim.chmod(0o755)
    return {"PATH": os.pathsep.join([str(bin_dir), os.environ.get("PATH", "")])}


@pytest.fixture()
def ts_repo(tmp_path: Path) -> Path:
    """A vitest-only repo shaped like the deploy kit's ts-vitest-only template."""
    (tmp_path / "calc").mkdir()
    repo = git_init_repo(tmp_path / "calc")
    files = {"package.json": json.dumps(PACKAGE, indent=2) + "\n",
             "package-lock.json": json.dumps(LOCK, indent=2) + "\n",
             "src/grade.ts": "export function grade(score: number): string {\n"
                             "  return score > 90 ? \"A\" : \"B\";\n}\n",
             ".gitignore": "node_modules/\n"}
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text, encoding="utf-8", newline="\n")
    git_commit_all(repo, "calc")
    return repo


def _install(repo: Path, name: str, version: str = "5.0.1") -> None:
    path = repo / "node_modules" / name / "package.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"name": name, "version": version}), encoding="utf-8")


def _matching(pattern: re.Pattern, lines: list[str], prefix: str) -> list[str]:
    return [line for line in lines if line.startswith(prefix) and pattern.fullmatch(line[len(prefix):])]


def test_init_notes_the_missing_provider_and_doctor_fails_on_it_until_it_is_installed(ts_repo, npm_on_path):
    run = cli_runner(env_extra=npm_on_path)
    _install(ts_repo, "vitest")

    init = run(ts_repo, "init")
    first = run(ts_repo, "doctor")
    report = json.loads(run(ts_repo, "doctor", "--json").stdout)
    _install(ts_repo, "@vitest/coverage-v8")
    clean = run(ts_repo, "doctor")

    assert init.returncode == 0, init.stdout + init.stderr
    (note,) = _matching(PROVIDER, init.stderr.splitlines(), "note: ")
    assert first.returncode == 1, first.stdout
    assert f"FAIL {note.removeprefix('note: ')}" in first.stdout.splitlines(), first.stdout
    assert note.removeprefix("note: ") in report["problems"]
    assert clean.returncode == 0, clean.stdout
    assert "coverage provider" not in clean.stdout


def test_a_repo_nobody_installed_fails_naming_the_install_step(ts_repo, npm_on_path):
    run = cli_runner(env_extra=npm_on_path)

    init = run(ts_repo, "init")
    doctor = run(ts_repo, "doctor")

    assert init.returncode == 0
    assert _matching(INSTALL, init.stderr.splitlines(), "note: "), init.stderr
    assert doctor.returncode == 1
    assert _matching(INSTALL, doctor.stdout.splitlines(), "FAIL "), doctor.stdout
    assert "coverage provider" not in doctor.stdout


def test_plug_n_play_gets_a_note_and_doctor_exits_0(ts_repo, npm_on_path):
    run = cli_runner(env_extra=npm_on_path)
    (ts_repo / ".pnp.cjs").write_text("", encoding="utf-8")
    assert run(ts_repo, "init").returncode == 0

    doctor = run(ts_repo, "doctor")
    report = json.loads(run(ts_repo, "doctor", "--json").stdout)

    assert doctor.returncode == 0, doctor.stdout
    assert [line for line in doctor.stdout.splitlines() if line.startswith("note lane 'js' runs vitest under")]
    assert [line for line in report["problems"] + report["warnings"] if "node_modules" in line] == []


def test_check_config_answers_the_provider_fail(ts_repo, npm_on_path):
    """The MCP side, over the stdio server a client spawns."""
    run = cli_runner(env_extra=npm_on_path)
    _install(ts_repo, "vitest")
    assert run(ts_repo, "init").returncode == 0

    reply = _check_config(ts_repo, npm_on_path)

    assert reply["isError"] is False, reply
    assert reply["structuredContent"]["status"] == "fail", reply
    problems = reply["structuredContent"]["problems"]
    assert [line for line in problems if PROVIDER.fullmatch(line)], problems


# A provider built for vitest 4 beside vitest 5.0.1, as `npm i --force` or
# `--legacy-peer-deps` leaves it (mission-9-04).
MISMATCH = re.compile(r"lane 'js': @vitest/coverage-v8 4\.1\.0 is built for vitest 4, and vitest here is 5\.0\.1 - "
                      r'run npm i -D "@vitest/coverage-v8@5" in \.')


def test_a_provider_from_another_major_is_a_warn_a_note_and_a_check_config_warning(ts_repo, npm_on_path):
    run = cli_runner(env_extra=npm_on_path)
    _install(ts_repo, "vitest")
    _install(ts_repo, "@vitest/coverage-v8", "4.1.0")

    init = run(ts_repo, "init")
    doctor = run(ts_repo, "doctor")
    report = json.loads(run(ts_repo, "doctor", "--json").stdout)
    reply = _check_config(ts_repo, npm_on_path)

    assert init.returncode == 0, init.stdout + init.stderr
    (note,) = _matching(MISMATCH, init.stderr.splitlines(), "note: ")
    line = note.removeprefix("note: ")
    assert doctor.returncode == 0, doctor.stdout
    assert f"WARN {line}" in doctor.stdout.splitlines(), doctor.stdout
    assert line in report["warnings"] and not [p for p in report["problems"] if "coverage" in p]
    assert reply["isError"] is False, reply
    assert line in json.loads(reply["content"][0]["text"])["warnings"]


# --- a jest repo nobody installed (mission-9-05) -----------------------------------------
#
# jest bundles its istanbul, so the jest row reads node_modules for jest alone:
# before the install step init notes it, doctor FAILs naming `npm ci`, and once
# jest is there doctor is clean.

JEST_PACKAGE = {"name": "calc", "private": True, "scripts": {"test": "jest"},
                "devDependencies": {"jest": "30.5.2"}}
JEST_INSTALL = re.compile(r"lane 'js' runs jest and no node_modules at or above \. holds it, so `.+ coverage` "
                          r"will exit 5 - run npm ci in \., then `.+ doctor`")


@pytest.fixture()
def jest_repo(ts_repo: Path) -> Path:
    """The same repo with jest in vitest's place, as the deploy kit's jest template holds it."""
    (ts_repo / "package.json").write_text(json.dumps(JEST_PACKAGE, indent=2) + "\n", encoding="utf-8",
                                          newline="\n")
    (ts_repo / "src" / "grade.ts").rename(ts_repo / "src" / "grade.js")
    git_commit_all(ts_repo, "jest")
    return ts_repo


def test_a_jest_repo_fails_doctor_naming_npm_ci_until_jest_is_installed(jest_repo, npm_on_path):
    run = cli_runner(env_extra=npm_on_path)

    init = run(jest_repo, "init")
    first = run(jest_repo, "doctor")
    report = json.loads(run(jest_repo, "doctor", "--json").stdout)
    _install(jest_repo, "jest", "30.5.2")
    clean = run(jest_repo, "doctor")

    assert init.returncode == 0, init.stdout + init.stderr
    assert "npm run test -- --coverage" in (jest_repo / "crapkit.toml").read_text(encoding="utf-8")
    (note,) = _matching(JEST_INSTALL, init.stderr.splitlines(), "note: ")
    line = note.removeprefix("note: ")
    assert first.returncode == 1, first.stdout
    assert f"FAIL {line}" in first.stdout.splitlines(), first.stdout
    assert line in report["problems"]
    assert clean.returncode == 0, clean.stdout
    assert "node_modules" not in clean.stdout and "provider" not in clean.stdout


def test_check_config_returns_the_jest_install_step_in_problems(jest_repo, npm_on_path):
    """A doctor FAIL answers isError false with status fail and structuredContent."""
    run = cli_runner(env_extra=npm_on_path)
    assert run(jest_repo, "init").returncode == 0

    reply = _check_config(jest_repo, npm_on_path)

    assert reply["isError"] is False, reply
    assert reply["structuredContent"]["status"] == "fail", reply
    problems = reply["structuredContent"]["problems"]
    assert [line for line in problems if JEST_INSTALL.fullmatch(line)], problems


# --- POSIX chmod 000 degraded permissions (mission-9-03) ---------------------------------

NON_ROOT_POSIX = os.name != "nt" and getattr(os, "geteuid", lambda: 0)() != 0


@pytest.mark.skipif(not NON_ROOT_POSIX, reason="requires non-root POSIX chmod 000")
@pytest.mark.parametrize("blocked_rel, pattern", [
    ("node_modules", INSTALL),
    ("node_modules/@vitest", PROVIDER),
], ids=["chmod-000-node-modules", "chmod-000-at-vitest"])
def test_chmod_000_node_modules_does_not_crash_init_doctor_or_mcp(ts_repo, npm_on_path,
                                                                  blocked_rel, pattern):
    run = cli_runner(env_extra=npm_on_path)
    _install(ts_repo, "vitest")
    _install(ts_repo, "@vitest/coverage-v8")
    blocked = ts_repo / blocked_rel
    blocked.chmod(0o000)
    try:
        init = run(ts_repo, "init")
        doctor = run(ts_repo, "doctor")
        doctor_json = run(ts_repo, "doctor", "--json")
        reply = _check_config(ts_repo, npm_on_path)
    finally:
        blocked.chmod(0o755)

    assert init.returncode == 0, init.stdout + init.stderr
    assert _matching(pattern, init.stderr.splitlines(), "note: "), init.stderr
    assert doctor.returncode == 1, doctor.stdout + doctor.stderr
    assert _matching(pattern, doctor.stdout.splitlines(), "FAIL "), doctor.stdout
    assert "Traceback" not in doctor.stderr
    assert doctor_json.returncode == 1, doctor_json.stdout + doctor_json.stderr
    report = json.loads(doctor_json.stdout)
    assert [line for line in report["problems"] if pattern.fullmatch(line)], report
    assert reply["isError"] is False, reply
    assert reply["structuredContent"]["status"] == "fail", reply
    problems = reply["structuredContent"]["problems"]
    assert [line for line in problems if pattern.fullmatch(line)], problems


@pytest.mark.skipif(not NON_ROOT_POSIX, reason="requires non-root POSIX chmod 000")
def test_chmod_000_root_package_json_does_not_crash_doctor_or_mcp(ts_repo, npm_on_path):
    run = cli_runner(env_extra=npm_on_path)
    _install(ts_repo, "vitest")
    _install(ts_repo, "@vitest/coverage-v8")
    assert run(ts_repo, "init").returncode == 0

    pkg = ts_repo / "package.json"
    pkg.chmod(0o000)
    try:
        doctor = run(ts_repo, "doctor")
        doctor_json = run(ts_repo, "doctor", "--json")
        reply = _check_config(ts_repo, npm_on_path)
    finally:
        pkg.chmod(0o644)

    assert doctor.returncode == 0, doctor.stdout + doctor.stderr
    assert "WARN package.json: it cannot be read (Permission denied)" in doctor.stdout
    assert "Traceback" not in doctor.stderr
    assert doctor_json.returncode == 0, doctor_json.stdout + doctor_json.stderr
    report = json.loads(doctor_json.stdout)
    assert any("package.json: it cannot be read (Permission denied)" in line
               for line in report["warnings"]), report
    assert reply["isError"] is False, reply
    assert reply["structuredContent"]["status"] == "ok", reply
    assert any("package.json: it cannot be read (Permission denied)" in line
               for line in reply["structuredContent"]["warnings"]), reply


def _check_config(repo: Path, env: dict) -> dict:
    from conftest import run_cli

    requests = [{"jsonrpc": "2.0", "id": 0, "method": "initialize",
                 "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                            "clientInfo": {"name": "t", "version": "0"}}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                 "params": {"name": "check_config", "arguments": {}}}]
    done = run_cli(repo, "mcp", stdin="".join(json.dumps(r) + "\n" for r in requests),
                   env_extra=env, encoding="utf-8")
    replies = {m.get("id"): m for m in map(json.loads, done.stdout.splitlines()) if "id" in m}
    return replies[1]["result"]
