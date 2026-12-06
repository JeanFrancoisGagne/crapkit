"""check_config names the provider findings under every pinned harness, fresh and upgrade.

Fresh (`lin-provider-<key>`): install crapkit with uv tool, prepare three repos
(vitest with no provider, vitest with a mismatched provider installed past ERESOLVE,
jest before npm ci), call check_config on all three in one harness session, run each
printed install line offline as printed, then verify a second session finds no node
finding in any of the three.

Upgrade (`lin-up-provider-<key>`): install crapkit N-1 with uv tool, verify
check_config returns empty problems on the vitest repo, upgrade with docs/upgrading.md's
uv tool row, verify check_config returns the provider FAIL with status "fail", and
verify docs/upgrading.md's 0.9.0 section names the change.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from kit import harness_call, installers, profiles, repos, state, wheels
from kit.cells import cell

PACKET = "mission-9-06"
ROW = "mission-9-06"
USE_CASES = "doctor: coverage provider"
OFFLINE_CI = ("npm", "ci", "--offline", "--ignore-scripts", "--no-audit", "--no-fund")
OFFLINE_INSTALL_ENV = {"npm_config_offline": "true", "npm_config_ignore_scripts": "true"}
NODE_TERMS = ("vitest", "jest", "coverage provider", "node_modules", "@vitest/coverage")


def _marks(decorator) -> list:
    """The marks a decorator attaches to a test function."""
    def test():
        pass
    return decorator(test).pytestmark


def _row_params(state_name: str, scenario: str) -> list:
    """One pytest.param per pinned harness for `state_name`, image and cadence from pins.toml."""
    return [pytest.param(row, id=row.harness, marks=_marks(cell(
        row.cell_id, channel="uv tool + harness MCP", harness=row.harness, scenario=scenario,
        use_cases=USE_CASES, os="linux", image=row.image, cadence=row.cadence,
        row=ROW, packet=PACKET)))
        for row in harness_call.rows(profiles.pins()) if row.state == state_name]


# --- repo setup --------------------------------------------------------------------------

def _fixture_pin(box, name: str) -> str:
    """The exact version npm-fixtures pins `name` at (alias spec gives version after last @)."""
    package = json.loads((Path(box.toolchain["npm_fixtures"]) / "package.json").read_text(encoding="utf-8"))
    return package["devDependencies"][name].rsplit("@", 1)[-1]


def _vitest_major(repo: Path) -> str:
    version = json.loads((repo / "package.json").read_text(encoding="utf-8"))["devDependencies"]["vitest"]
    return version.split(".")[0]


def _prepare_vitest(box, templates, name: str) -> Path:
    repo = repos.checkout(box, "ts-vitest-only", cache=templates, repo_name=name)
    box.run(list(OFFLINE_CI), cwd=repo, expect=0)
    box.run(["crapkit", "init"], cwd=repo, expect=0)
    return repo


def _prepare_mismatch(box, templates) -> Path:
    repo = repos.checkout(box, "ts-vitest-only", cache=templates, repo_name="vitest-mismatch")
    box.run(list(OFFLINE_CI), cwd=repo, expect=0)
    provider = _fixture_pin(box, "coverage-v8-4")
    box.run(["npm", "i", "-D", "--offline", "--legacy-peer-deps", "--ignore-scripts",
             "--no-audit", "--no-fund", f"@vitest/coverage-v8@{provider}"], cwd=repo, expect=0)
    box.run(["crapkit", "init"], cwd=repo, expect=0)
    return repo


def _prepare_jest(box, templates) -> Path:
    repo = repos.checkout(box, "jest", cache=templates, repo_name="jest-uninstalled")
    box.run(["crapkit", "init"], cwd=repo, expect=0)
    return repo


# --- assertions on check_config answers --------------------------------------------------

def _node_findings(lines: list[str]) -> list[str]:
    return [line for line in lines if any(term in line for term in NODE_TERMS)]


def _extract_command(finding: str) -> str:
    """The install command printed after ` - run ` and before ` in `."""
    return finding.split(" - run ", 1)[1].split(" in ", 1)[0]


def _assert_not_mcp_error(answer: harness_call.Answer) -> None:
    if answer.is_error is not None:
        assert answer.is_error is False, answer.text


def _assert_missing_provider(answer: harness_call.Answer, major: str) -> str:
    """Assert the provider FAIL for `major`, schema-2 status/exit/isError, and return its command."""
    assert isinstance(answer.payload, dict), answer.text
    _assert_not_mcp_error(answer)
    assert answer.payload["status"] == "fail" and answer.payload["exit"] == 1, answer.payload
    if answer.path == "cli":
        assert answer.exit_code == 1, answer
    spec = f'"@vitest/coverage-v8@{major}"'
    matches = [line for line in answer.payload["problems"]
               if "no coverage provider is installed" in line and spec in line]
    assert len(matches) == 1, f"expected provider FAIL for {spec} in {answer.payload['problems']}"
    return _extract_command(matches[0])


def _assert_mismatch(answer: harness_call.Answer, major: str) -> str:
    """Assert the major-mismatch WARN, clean problems, status ok, and return its command."""
    assert isinstance(answer.payload, dict), answer.text
    _assert_not_mcp_error(answer)
    assert answer.payload["status"] == "ok", answer.payload
    assert _node_findings(answer.payload["problems"]) == [], answer.payload["problems"]
    spec = f'"@vitest/coverage-v8@{major}"'
    matches = [line for line in answer.payload["warnings"]
               if "built for vitest" in line and spec in line]
    assert len(matches) == 1, f"expected mismatch WARN for {spec} in {answer.payload['warnings']}"
    return _extract_command(matches[0])


def _assert_jest_missing(answer: harness_call.Answer) -> str:
    """Assert the jest install-step FAIL naming `npm ci` is the only node problem."""
    assert isinstance(answer.payload, dict), answer.text
    _assert_not_mcp_error(answer)
    assert answer.payload["status"] == "fail" and answer.payload["exit"] == 1, answer.payload
    if answer.path == "cli":
        assert answer.exit_code == 1, answer
    node_problems = _node_findings(answer.payload["problems"])
    assert len(node_problems) == 1, answer.payload["problems"]
    assert "jest" in node_problems[0] and "npm ci" in node_problems[0], node_problems[0]
    return _extract_command(node_problems[0])


def _assert_clean_node(answer: harness_call.Answer) -> None:
    """Assert no node finding remains in problems or warnings after running the printed fix."""
    assert isinstance(answer.payload, dict), answer.text
    _assert_not_mcp_error(answer)
    assert answer.payload["status"] == "ok", answer.payload
    assert _node_findings(answer.payload["problems"]) == [], answer.payload["problems"]
    assert _node_findings(answer.payload["warnings"]) == [], answer.payload["warnings"]


def _check_cline_cut(answers: list[harness_call.Answer], record_property) -> None:
    """Compare each payload length with Cline's 8,000-character cut from profiles/cline.toml."""
    cut = profiles.load("cline").limits["output_tokens"] * 4
    record_property("cline_cut_chars", str(cut))
    assert all(len(answer.text) <= cut for answer in answers), (cut, [len(a.text) for a in answers])


def _run_fix_line(box, repo: Path, command: str) -> None:
    step = box.script(command, cwd=repo, expect=0, env=OFFLINE_INSTALL_ENV,
                      note=f"printed doctor fix: {command}")
    assert "ERESOLVE" not in step.stdout + step.stderr, step.text()


def _run_fixes(box, targets: tuple[Path, ...], fixes: tuple[str, ...]) -> None:
    for repo, command in zip(targets, fixes, strict=True):
        _run_fix_line(box, repo, command)


def _assert_all_clean(answers: list[harness_call.Answer]) -> None:
    for answer in answers:
        _assert_clean_node(answer)


# --- the 34 cells ------------------------------------------------------------------------

@pytest.mark.parametrize("row", _row_params(
    "fresh",
    "fresh: uv tool install; check_config reports vitest missing provider FAIL, mismatch WARN, and jest "
    "npm ci FAIL; printed lines run offline with no ERESOLVE; second session finds no node finding",
))
def test_provider_fresh(row: harness_call.Row, box, templates, record_property):
    installers.uv_tool(box)
    profiles.add_harnesses(box)
    targets = (_prepare_vitest(box, templates, "vitest-missing"),
               _prepare_mismatch(box, templates),
               _prepare_jest(box, templates))
    major = _vitest_major(targets[0])
    calls = [("check_config", {"repo": str(repo)}) for repo in targets]

    first = harness_call.call_tools(box, row.harness, targets[0], calls)
    record_property("path", harness_call.path_label(row.harness))
    record_property("payload_chars", ",".join(str(len(answer.text)) for answer in first))
    box.transcript.attach("session1-tool-results", [answer.text for answer in first])
    if row.harness == "cline":
        _check_cline_cut(first, record_property)

    fixes = (_assert_missing_provider(first[0], major),
             _assert_mismatch(first[1], major),
             _assert_jest_missing(first[2]))
    _run_fixes(box, targets, fixes)

    second = harness_call.call_tools(box, row.harness, targets[0], calls)
    box.transcript.attach("session2-tool-results", [answer.text for answer in second])
    _assert_all_clean(second)


@pytest.mark.parametrize("row", _row_params(
    "upgrade",
    "upgrade from N-1 via docs/upgrading.md uv tool row: check_config moves from empty problems to "
    "provider FAIL with status fail, and docs/upgrading.md 0.9.0 section names the change",
))
def test_provider_upgrade(row: harness_call.Row, box, templates, candidate, record_property):
    n1 = wheels.n_minus_1()
    record_property("n_minus_1", n1)
    state.uv_tool_install(box, version=n1)
    profiles.add_harnesses(box)
    vitest_repo = _prepare_vitest(box, templates, "vitest-upgrade")
    major = _vitest_major(vitest_repo)
    call = [("check_config", {"repo": str(vitest_repo)})]

    before = harness_call.call_tools(box, row.harness, vitest_repo, call)[0]
    box.transcript.attach("before-upgrade-tool-results", [before.text])
    assert isinstance(before.payload, dict) and before.payload["problems"] == [], before
    _assert_not_mcp_error(before)
    if before.path == "cli":
        assert before.exit_code == 0, before

    box.script(state.upgrade_command("uv tool upgrade"), cwd=vitest_repo, expect=0)
    assert candidate.version in box.run(["crapkit", "--version"], cwd=vitest_repo, expect=0).stdout

    after = harness_call.call_tools(box, row.harness, vitest_repo, call)[0]
    record_property("path", harness_call.path_label(row.harness))
    record_property("payload_chars", f"{len(before.text)},{len(after.text)}")
    box.transcript.attach("after-upgrade-tool-results", [after.text])
    if row.harness == "cline":
        _check_cline_cut([after], record_property)
    _assert_missing_provider(after, major)
    assert len(harness_call.upgrading_provider_paragraphs()) == 1
