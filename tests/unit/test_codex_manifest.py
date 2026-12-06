"""Codex plugin manifest checks, moved out of test_plugin_manifest.py unchanged."""
from __future__ import annotations

import json
import re
import tomllib
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
PLUGIN = "plugin"
PLUGIN_JSON = f"{PLUGIN}/.claude-plugin/plugin.json"
CODEX_JSON = f"{PLUGIN}/.codex-plugin/plugin.json"
ONBOARD_OPENAI_YAML = f"{PLUGIN}/skills/crapkit-onboard/agents/openai.yaml"
MCP_JSON = f"{PLUGIN}/.mcp.json"

_FLOOR = re.compile(r"\d+\.\d+\.\d+ or newer")
_SAME_RELEASE = "the same crapkit release as the plugin"


@lru_cache(maxsize=None)
def _doc(name: str) -> str:
    page = ROOT / name
    assert page.is_file(), f"{name} does not exist"
    return page.read_text(encoding="utf-8")


def _json(name: str) -> dict:
    return json.loads(_doc(name))


def test_the_codex_manifest_ships_the_release_version_and_no_hooks():
    """Codex reads .codex-plugin/plugin.json before .claude-plugin/plugin.json,
    and installs the plugin under the version it finds there. Without `hooks`
    it also loads hooks/hooks.json, whose Edit and Write events Codex never
    sends: it reports an edit as apply_patch patch text. A path there would only
    add to that default discovery; the empty object is the value that leaves it
    out. Measured on Codex 0.156.1: 50 hooks with no Codex manifest or one
    without the key, 0 with `"hooks": {}`, and 12 tools and 3 skills in every
    case."""
    codex, claude = _json(CODEX_JSON), _json(PLUGIN_JSON)
    pyproject = tomllib.loads(_doc("pyproject.toml"))

    assert codex["version"] == claude["version"] == pyproject["project"]["version"]
    assert codex["name"] == claude["name"] == "crapkit"
    assert codex["hooks"] == {}


def test_the_codex_manifest_points_at_the_skills_and_the_mcp_server_the_plugin_holds():
    codex = _json(CODEX_JSON)

    assert (ROOT / PLUGIN / codex["skills"] / "crapkit" / "SKILL.md").is_file()
    assert (ROOT / PLUGIN / codex["mcpServers"]).resolve() == (ROOT / MCP_JSON).resolve()


def test_the_codex_manifest_asks_for_the_cli_release_doctor_accepts():
    """Same rule as the Claude Code manifest: the MCP server and the skills run
    this release's commands, so an older CLI floor is a wrong pointer."""
    description = _json(CODEX_JSON)["description"]

    assert _SAME_RELEASE in description
    assert not _FLOOR.search(description)


def test_codex_offers_the_onboarding_skill_to_the_model():
    """A user asks for a CRAP gate before anyone names crapkit, so Codex lists
    crapkit-onboard to the model as Claude Code does. Codex reads the policy
    from agents/openai.yaml, not the SKILL.md frontmatter; the onboarding skill
    is the one skill that carries the file, and it pins the policy true."""
    import yaml

    policy = yaml.safe_load(_doc(ONBOARD_OPENAI_YAML))["policy"]
    assert policy == {"allow_implicit_invocation": True}
    others = sorted(p.relative_to(ROOT).as_posix()
                    for p in (ROOT / PLUGIN / "skills").glob("*/agents/openai.yaml"))
    assert others == [ONBOARD_OPENAI_YAML], "the other two skills take Codex's default, implicit"
