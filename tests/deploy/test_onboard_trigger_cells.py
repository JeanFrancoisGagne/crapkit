"""The onboarding skill reaches the model before anyone names crapkit.

A user asks an agent for a CRAP gate in a repo with no crapkit.toml. Each cell
installs the plugin the way the README says, fresh or over 0.8.1, and reads
the first request the harness sends a stub model: crapkit-onboard is in it,
with the description that names that request.

    lin-onboard-trigger-claude   Claude Code: system/init lists the skill, and the request carries it
    lin-onboard-trigger-codex    Codex: the first Responses request carries the skill

Claude Code's system/init lists a skill whatever its frontmatter says (2.1.310
listed a disable-model-invocation skill there too), and Codex's skills/list
carries no invocation policy, so each cell reads the request body as well.
"""
from __future__ import annotations

import json
from pathlib import Path

from kit import stub_anthropic
from kit.cells import cell
from test_claude_plugin import (CLAUDE, cli_venv, github, harness_on_path, install_old_plugin, page_lines,
                                plain_repo, run_lines, upgrade_both, upgrade_cli)
from test_codex_plugin import codex_version, install, install_old, run_guide
from test_fixes_plugins import _skills_in_the_first_request

PACKET = "protocol-2-step-17"
RELEASE = "0.8.1"
REQUEST = "add a CRAP gate to this repo"
# Only the onboarding description holds this phrase, and the request does not.
DESCRIBED = "check_crap"


# --- Claude Code ------------------------------------------------------------------------

def claude_turn(box, repo: Path) -> tuple[dict, str]:
    """One `claude -p` turn asking for a CRAP gate against the Messages stub:
    the system/init event, and every request body as one text."""
    with stub_anthropic.serve([{"text": "done"}]) as stub:
        step = box.run(["claude", "-p", REQUEST, "--output-format", "stream-json", "--verbose"], cwd=repo,
                       expect=0, env=stub_anthropic.claude_env(stub.url))
    events = [json.loads(line) for line in step.stdout.splitlines() if line.strip()]
    init = next(event for event in events if (event.get("type"), event.get("subtype")) == ("system", "init"))
    return init, json.dumps(stub.bodies())


def assert_claude_offers_onboard(init: dict, body: str) -> None:
    assert "crapkit:crapkit-onboard" in init["skills"]
    assert "crapkit-onboard" in body and DESCRIBED in body


@cell("lin-onboard-trigger-claude", channel="Claude marketplace, README lines via the mirror",
      harness="Claude Code (pinned), stub Messages API", scenario="fresh: plugin in a repo with no crapkit.toml; "
      "`claude -p` asks for a CRAP gate; system/init and the request list crapkit-onboard",
      use_cases="skills, onboarding", os="linux", image="core", cadence="push")
def test_claude_code_offers_the_onboarding_skill_on_a_fresh_install(box, candidate):
    repo = plain_repo(box)
    cli_venv(box)
    github(box, candidate)
    harness_on_path(box)
    run_lines(box, page_lines(CLAUDE), cwd=repo)

    assert_claude_offers_onboard(*claude_turn(box, repo))


@cell("lin-onboard-trigger-claude", channel="Claude marketplace", harness="Claude Code (pinned), stub Messages API",
      scenario="upgrade from 0.8.1: CLI first, the README update lines; system/init and the request list "
      "crapkit-onboard", use_cases="skills, onboarding, plugin upgrade", os="linux", image="core", cadence="push")
def test_claude_code_offers_the_onboarding_skill_after_an_upgrade(box, candidate):
    repo = plain_repo(box)
    mirror = install_old_plugin(box, RELEASE, repo)
    upgrade_both(box, mirror, candidate, repo)

    assert_claude_offers_onboard(*claude_turn(box, repo))


# --- Codex ------------------------------------------------------------------------------

def assert_codex_offers_onboard(body: str) -> None:
    assert "crapkit:crapkit-onboard" in body and DESCRIBED in body


@cell("lin-onboard-trigger-codex", channel="Codex marketplace, README lines via the mirror",
      harness="Codex (pinned), stub Responses API", scenario="fresh: plugin in a repo with no crapkit.toml; "
      "the first request lists crapkit:crapkit-onboard with its description",
      use_cases="skills, onboarding", os="linux", image="core", cadence="push")
def test_codex_offers_the_onboarding_skill_on_a_fresh_install(box, candidate):
    repo = plain_repo(box)
    cli_venv(box)
    install(box, candidate.staged, candidate.version, repo)

    assert_codex_offers_onboard(_skills_in_the_first_request(box, repo))


@cell("lin-onboard-trigger-codex", channel="Codex marketplace", harness="Codex (pinned), stub Responses API",
      scenario="upgrade from 0.8.1: CLI first, the docs/upgrading.md Codex lines; the first request lists "
      "crapkit:crapkit-onboard", use_cases="skills, onboarding, Codex plugin upgrade", os="linux", image="core",
      cadence="push")
def test_codex_offers_the_onboarding_skill_after_an_upgrade(box, candidate):
    repo = plain_repo(box)
    mirror = install_old(box, RELEASE, repo)
    mirror.publish(candidate.staged, candidate.version)
    upgrade_cli(box)
    run_guide(box, repo)

    assert codex_version(box) == candidate.version
    assert_codex_offers_onboard(_skills_in_the_first_request(box, repo))
