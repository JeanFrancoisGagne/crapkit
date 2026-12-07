"""The grown language map on every harness, fresh and upgrade (mission-2-14).

Upgrade cells (`lin-up-languages-0.8.1`, `win-up-languages-0.8.1`, pip and uv
tool): a repo seeded under 0.8.1 holds `.ts`, `.mts`, `.cpp`, `.hh` and `.php`
functions over the ceiling. After upgrading to the candidate, the walkthrough
in `docs/upgrading.md` runs verbatim (diffed against the page): `doctor` warns
on unlisted `.php` and on the moved `typescript` scope stamp, `ratchet seed`
restamps and signs `.mts` and `.hh` without `--reason` as held at baseline,
`verify` passes, `.php` stays opt-in, and adding `php` to a scope causes no
stamp conflict.

Fresh cells (row `mission-2-14`, one per pinned harness in `pins.toml`, nightly
= "core"): the README 60-second start on a Kotlin + C# repo and on a repo
holding `a.ts` and `b.mts`; every command exits 0 and worklist, next-item and
check_config name the new files.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from kit import docsnip, installers, profiles, repos, state
from kit.cells import cell
from kit.mcp_client import McpClient
from kit.state import output

PACKET = "mission-2-14"
ROW = "mission-2-14"
HARNESSES = profiles.pins()["harness"]
OLD = state.source_version("0.8.1")
UPGRADE_HEADING = "New languages and file extensions"
UPGRADE_ROWS = {
    "pip": "pip in the active environment",
    "uv-tool": "uv tool",
}
USE_CASES_UP = "upgrade guide, language map, ratchet seed"
USE_CASES_FRESH = "60-second start, language map, worklist, next-item, MCP"

UPGRADE_CONFIG = """[crapkit]
target = 6

[[scope]]
name = "web"
paths = ["web"]
languages = ["typescript"]
coverage_optional = true

[[scope]]
name = "native"
paths = ["native"]
languages = ["cpp"]
coverage_optional = true
"""
ROUTE_TS = """export function routeTs(a: number, b: number, c: number, d: number, e: number): number {
  if (a > 0) { return 1; }
  if (b > 0) { return 2; }
  if (c > 0) { return 3; }
  if (d > 0) { return 4; }
  if (e > 0) { return 5; }
  if (a + b > 10) { return 6; }
  return 0;
}
"""
ROUTE_MTS = ROUTE_TS.replace("routeTs", "routeMts")
ROUTE_CPP = """int routeCpp(int a, int b, int c, int d, int e) {
    if (a > 0) { return 1; }
    if (b > 0) { return 2; }
    if (c > 0) { return 3; }
    if (d > 0) { return 4; }
    if (e > 0) { return 5; }
    if (a + b > 10) { return 6; }
    return 0;
}
"""
ROUTE_HH = "inline " + ROUTE_CPP.replace("routeCpp", "routeHeader")
ROUTE_PHP = """<?php
function routePhp($a, $b, $c, $d, $e) {
    if ($a > 0) { return 1; }
    if ($b > 0) { return 2; }
    if ($c > 0) { return 3; }
    if ($d > 0) { return 4; }
    if ($e > 0) { return 5; }
    if ($a + $b > 10) { return 6; }
    return 0;
}
"""
ROUTER_KT = """package com.example

class Router {
    fun route(code: Int, force: Boolean): String {
        if (code == 1) { return "one" }
        if (code == 2) { return "two" }
        if (code == 3) { return "three" }
        if (code == 4 && force) { return "four" }
        if (code == 5 || force) { return "five" }
        if (code == 6) { return "six" }
        return ""
    }

    fun sign(n: Int) = if (n > 0) 1 else if (n < 0) -1 else 0
}
"""
INVOICE_CS = """public class Invoice
{
    public int RouteInvoice(int code, bool force)
    {
        if (code == 1) { return 1; }
        if (code == 2) { return 2; }
        if (code == 3) { return 3; }
        if (code == 4 && force) { return 4; }
        if (code == 5 || force) { return 5; }
        if (code == 6) { return 6; }
        return 0;
    }
}
"""
A_TEST_TS = """import { describe, expect, it } from "vitest";
import { routeTs } from "./a";

describe("routeTs", () => {
  it("routes positive a", () => expect(routeTs(1, 0, 0, 0, 0)).toBe(1));
});
"""


def _marks(decorator) -> list:
    """The marks a decorator puts on a test."""
    def test():
        pass
    return decorator(test).pytestmark


def _harness_cells(prefix: str, scenario: str) -> list:
    """One parameter per pinned harness, tagged with row mission-2-14."""
    return [pytest.param(key, id=key, marks=_marks(cell(
        f"{prefix}-{key}", channel="pip venv", harness=key, scenario=scenario,
        use_cases=USE_CASES_FRESH, os="linux", image=spec["image"],
        cadence="nightly", row=ROW, packet=PACKET)))
        for key, spec in sorted(HARNESSES.items())]


def _install_0_8_1(box, channel: str) -> None:
    """Install crapkit 0.8.1 via pip or uv tool, offline."""
    if channel == "pip":
        state.pip_venv(box, "3.12")
        state.pip_install(box, f"crapkit=={OLD}")
    else:
        state.uv_tool_install(box, OLD)
    assert OLD in box.run(["crapkit", "--version"], expect=0).stdout


def _upgrade_repo(box) -> Path:
    """A repo seeded under 0.8.1 holding .ts, .mts, .cpp, .hh and .php over ceiling."""
    repo = box.root / "upgrade-langs"
    repo.mkdir()
    state.write(repo, {
        ".gitignore": ".crapkit/\n",
        "crapkit.toml": UPGRADE_CONFIG,
        "web/base.ts": ROUTE_TS,
        "web/esm.mts": ROUTE_MTS,
        "native/core.cpp": ROUTE_CPP,
        "native/bounds.hh": ROUTE_HH,
        "web/route.php": ROUTE_PHP,
    })
    box.run(["git", "init", "-q", "-b", "main"], cwd=repo, expect=0)
    state.commit(box, repo, "initial files under 0.8.1")
    box.run(["crapkit", "coverage"], cwd=repo, expect=0)
    box.run(["crapkit", "ratchet", "seed"], cwd=repo, expect=0)
    seeded = (repo / "crapkit-ratchet.tsv").read_text(encoding="utf-8")
    assert "web/base.ts\t" in seeded and "native/core.cpp\t" in seeded, seeded
    assert "web/esm.mts" not in seeded and "native/bounds.hh" not in seeded and "web/route.php" not in seeded
    state.commit(box, repo, "seed under 0.8.1")
    box.run(["crapkit", "coverage"], cwd=repo, expect=0)
    return repo


def _mark_map(repo: Path) -> dict[tuple[str, str], str]:
    """(path, long_name) -> recorded mark string from crapkit-ratchet.tsv."""
    rows = state.mark_rows(repo)
    return {(parts[0], parts[1]): parts[2] for parts in (row.split("\t") for row in rows)}


def _run_walkthrough(box, repo: Path) -> tuple[list[str], list[tuple[str, object]]]:
    """Run docs/upgrading.md's mission-2 walkthrough commands verbatim."""
    page_commands = docsnip.commands(docsnip.fence(state.GUIDE, UPGRADE_HEADING, lang="sh"))
    ran: list[str] = []
    steps: list[tuple[str, object]] = []
    for line in page_commands:
        step = state.run_line(box, repo, line, expect=0)
        ran.append(line)
        steps.append((line, step))
    assert ran == page_commands, (ran, page_commands)
    return page_commands, steps


def _check_walkthrough_outputs(box, repo: Path, candidate, steps: list[tuple[str, object]], before: dict) -> None:
    """Assert doctor WARN on .php and the moved typescript scope stamp, seed without
    --reason, added_mark held_at_baseline=True on .mts/.hh only, and unchanged existing marks."""
    doctor_out = output(steps[0][1])
    assert "WARN" in doctor_out and "web/route.php" in doctor_out and "php" in doctor_out, box.transcript.text()
    ts_new = state.analysis_version(candidate, "typescript")
    assert f"typescript analysis 13 to {ts_new}" in doctor_out, box.transcript.text()

    verifies = [step for line, step in steps if line == "crapkit verify"]
    assert len(verifies) == 1, box.transcript.text()
    verify_step = verifies[0]

    assert not (repo / "crapkit-reasons.tsv").exists(), box.transcript.text()
    assert "carry no ratchet mark" not in verify_step.stderr, verify_step.stderr
    verify_out = output(verify_step)
    assert "MARKED ON THIS BRANCH" in verify_out and "(held at the baseline commit)" in verify_out, verify_out
    assert "web/esm.mts" in verify_out and "native/bounds.hh" in verify_out, verify_out
    assert "web/route.php" not in verify_out, verify_out

    payload = json.loads(box.run(["crapkit", "verify", "--json", "--no-tighten"], cwd=repo, expect=0).stdout)
    assert payload["ok"] is True and payload["unmarked_over_target"] == 0, payload
    added = {(item["path"], item["held_at_baseline"], item["reason"])
             for item in payload["findings"] if item["kind"] == "added_mark"}
    assert added == {("web/esm.mts", True, None), ("native/bounds.hh", True, None)}, added

    after = _mark_map(repo)
    for key, value in before.items():
        assert after.get(key) == value, (key, value, after.get(key))
    assert all(path != "web/route.php" for path, _ in after), after


def _check_php_opt_in(box, repo: Path) -> None:
    """Unchanged scopes show no stamp conflict; adding php to web shows none either
    and prints web/route.php as unmarked over the ceiling."""
    state.commit(box, repo, "commit per-scope marks with new extensions")
    box.run(["crapkit", "coverage"], cwd=repo, expect=0)
    box.run(["crapkit", "verify"], cwd=repo, expect=0)

    state.rewrite(repo / "crapkit.toml", lambda text: text.replace('["typescript"]', '["typescript", "php"]', 1))
    state.commit(box, repo, "opt php into web scope")
    doctor = output(box.run(["crapkit", "doctor"], cwd=repo, expect=0))
    assert "web/route.php" not in doctor, doctor
    box.run(["crapkit", "coverage"], cwd=repo, expect=0)
    verified = box.run(["crapkit", "verify"], cwd=repo, expect=0)
    assert "carry no ratchet mark" in verified.stderr and "web/route.php" in verified.stderr, box.transcript.text()


def _run_upgrade_languages_cell(box, candidate, channel: str) -> None:
    _install_0_8_1(box, channel)
    repo = _upgrade_repo(box)
    before = _mark_map(repo)
    state.upgrade_to(box, repo, candidate, state.upgrade_line(UPGRADE_ROWS[channel]))
    _, steps = _run_walkthrough(box, repo)
    _check_walkthrough_outputs(box, repo, candidate, steps, before)
    _check_php_opt_in(box, repo)


@cell("lin-up-languages-0.8.1", channel="pip venv, uv tool", harness="none",
      scenario="upgrade from 0.8.1 via pip and uv tool: docs/upgrading.md walkthrough verbatim; "
               "doctor warns on .php and moved typescript stamp; .mts and .hh seed without --reason "
               "as held at baseline; .php stays opt-in and opts in with no stamp conflict",
      use_cases=USE_CASES_UP, os="linux", image="core", cadence="nightly")
@pytest.mark.parametrize("channel", ["pip", "uv-tool"])
def test_lin_up_languages_0_8_1(box, candidate, channel):
    _run_upgrade_languages_cell(box, candidate, channel)


@cell("win-up-languages-0.8.1", channel="pip venv, uv tool", harness="cmd.exe",
      scenario="upgrade from 0.8.1 on Windows via pip and uv tool: docs/upgrading.md walkthrough verbatim; "
               "doctor warns on .php and moved typescript stamp; .mts and .hh seed without --reason "
               "as held at baseline; .php stays opt-in and opts in with no stamp conflict",
      use_cases=USE_CASES_UP, os="windows", image=None, cadence="nightly")
@pytest.mark.parametrize("channel", ["pip", "uv-tool"])
def test_win_up_languages_0_8_1(box, candidate, channel):
    _run_upgrade_languages_cell(box, candidate, channel)


def _in_the_harness_shell(box, key: str) -> None:
    """Put pinned harnesses on PATH and check this harness's command resolves."""
    profiles.add_harnesses(box)
    command = HARNESSES[key].get("command")
    assert command is None or box.which(command), f"{key}: {command} is not on PATH: {box.env['PATH']}"


def _run_readme_60s_start(box, repo: Path) -> None:
    """Run the README 60-second start commands verbatim after install; each exits 0."""
    steps = {}
    for line in installers.fence_commands(installers.README, installers.START)[1:]:
        if not line.startswith("cd "):
            steps[line] = box.script(line, shell="sh", cwd=repo, expect=0, env=box.commit_env())
    assert installers.said(steps["crapkit verify"]).startswith("verify OK"), box.transcript.text()


def _check_agent_payloads(box, repo: Path, expected_paths: set[str], *, expect_lanes: bool) -> None:
    """worklist, next-item, doctor --show-files and MCP tools name `expected_paths`."""
    wl = json.loads(box.script("crapkit worklist --json", shell="sh", cwd=repo, expect=0).stdout)
    ni = json.loads(box.script("crapkit next-item", shell="sh", cwd=repo, expect=0).stdout)
    shown = box.script("crapkit doctor --show-files", shell="sh", cwd=repo, expect=0).stdout
    assert expected_paths <= {item["path"] for item in wl["active"]}, wl
    assert ni["item"]["path"] in expected_paths, ni
    for path in expected_paths:
        assert path in shown, shown

    with McpClient.in_box(box, ["crapkit", "mcp"], cwd=repo) as client:
        client.initialize()
        mcp_wl = client.call("list_worklist", {})["structuredContent"]
        mcp_ni = client.call("get_next_item", {})["structuredContent"]
        mcp_cfg = client.call("check_config", {})["structuredContent"]
    assert expected_paths <= {item["path"] for item in mcp_wl["active"]}, mcp_wl
    assert mcp_ni["item"]["path"] in expected_paths, mcp_ni
    assert mcp_cfg["problems"] == [], mcp_cfg
    assert mcp_cfg["newest_run"]["verdict_ok"] is True, mcp_cfg
    if expect_lanes:
        assert mcp_cfg["lanes"], mcp_cfg
    else:
        assert mcp_cfg["warnings"] == [], mcp_cfg


def _kotlin_csharp_repo(box) -> Path:
    """A Kotlin + C# repo with over-ceiling functions in both languages."""
    repo = box.root / "kt-cs"
    repo.mkdir()
    state.write(repo, {
        "app/src/main/kotlin/Router.kt": ROUTER_KT,
        "app/build.gradle.kts": 'plugins {\n    kotlin("jvm")\n}\n',
        "svc/Billing/Invoice.cs": INVOICE_CS,
    })
    box.run(["git", "init", "-q", "-b", "main"], cwd=repo, expect=0)
    profiles.commit(box, repo, "kotlin and csharp")
    return repo


def _ts_mts_repo(box, templates) -> Path:
    """A vitest TypeScript repo holding src/a.ts and src/b.mts with coverage ready."""
    repo = repos.checkout(box, "ts-vitest-only", cache=templates)
    (repo / "src" / "grade.ts").unlink()
    (repo / "src" / "grade.test.ts").unlink()
    state.write(repo, {"src/a.ts": ROUTE_TS, "src/b.mts": ROUTE_MTS, "src/a.test.ts": A_TEST_TS})
    box.run(["npm", "ci", "--offline", "--ignore-scripts", "--no-audit", "--no-fund"], cwd=repo, expect=0)
    major = json.loads((repo / "package.json").read_text(encoding="utf-8"))["devDependencies"]["vitest"].split(".")[0]
    box.run(["npm", "i", "-D", f"@vitest/coverage-v8@{major}", "--offline", "--ignore-scripts",
             "--no-audit", "--no-fund"], cwd=repo, expect=0)
    profiles.commit(box, repo, "a.ts and b.mts with vitest coverage")
    return repo


@pytest.mark.parametrize("key", _harness_cells(
    "lin-languages-fresh", "fresh: README 60-second start on Kotlin+C# and a.ts+b.mts repos; "
                           "every command exits 0 and worklist, next-item and check_config name the new files"))
def test_languages_fresh(box, templates, key):
    profiles.session_crapkit(box, templates)
    _in_the_harness_shell(box, key)

    kt_cs = _kotlin_csharp_repo(box)
    _run_readme_60s_start(box, kt_cs)
    _check_agent_payloads(box, kt_cs, {"app/src/main/kotlin/Router.kt", "svc/Billing/Invoice.cs"},
                          expect_lanes=False)

    ts_mts = _ts_mts_repo(box, templates)
    _run_readme_60s_start(box, ts_mts)
    _check_agent_payloads(box, ts_mts, {"src/a.ts", "src/b.mts"}, expect_lanes=True)
