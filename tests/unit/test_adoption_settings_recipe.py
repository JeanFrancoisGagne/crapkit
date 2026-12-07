"""Verify docs/adoption.md's Team rollout Claude Code settings recipe."""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ADOPTION = ROOT / "docs" / "adoption.md"
MARKETPLACE = ROOT / ".claude-plugin" / "marketplace.json"
README = ROOT / "README.md"
ONBOARD_SKILL = ROOT / "plugin" / "skills" / "crapkit-onboard" / "SKILL.md"


def _section(text: str, heading: str) -> str:
    match = re.search(rf"^## {re.escape(heading)}\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    assert match is not None, f"missing section ## {heading}"
    return match.group(1)


def _json_blocks(section: str) -> list[dict]:
    blocks = re.findall(r"^```json\n(.*?)^```", section, re.M | re.S)
    return [json.loads(block) for block in blocks]


def test_team_rollout_recipe_matches_marketplace_and_enables_plugin():
    adoption = ADOPTION.read_text(encoding="utf-8")
    section = _section(adoption, "Team rollout")
    blocks = _json_blocks(section)
    assert len(blocks) == 1, "Team rollout must contain one JSON settings recipe"
    recipe = blocks[0]

    marketplace = json.loads(MARKETPLACE.read_text(encoding="utf-8"))
    market_name = marketplace["name"]
    plugin_name = marketplace["plugins"][0]["name"]
    owner_url = marketplace["owner"]["url"].rstrip("/")
    owner = owner_url.rsplit("/", 1)[-1]
    slug = f"{owner}/{market_name}"

    extra = recipe["extraKnownMarketplaces"]
    assert market_name in extra
    assert extra[market_name] == {"source": {"source": "github", "repo": slug}}

    enabled = recipe["enabledPlugins"]
    assert enabled == {f"{plugin_name}@{market_name}": True}


def test_team_rollout_section_explains_file_keys_and_cli_install():
    section = _section(ADOPTION.read_text(encoding="utf-8"), "Team rollout")
    flat = " ".join(section.split())

    assert ".claude/settings.json" in flat
    assert "extraKnownMarketplaces" in flat
    assert "enabledPlugins" in flat
    assert "CLI" in flat or "crapkit" in flat
    assert "install" in flat.lower()


def test_readme_and_onboard_skill_point_to_team_rollout():
    readme = README.read_text(encoding="utf-8")
    plugin_section = _section(readme, "The Claude Code plugin")
    assert "adoption.md#team-rollout" in plugin_section

    skill = ONBOARD_SKILL.read_text(encoding="utf-8")
    assert "adoption.md#team-rollout" in skill or ".claude/settings.json" in skill
