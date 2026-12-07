"""Codex plugin manifest checks, moved out of test_plugin_manifest.py unchanged."""
from __future__ import annotations

import argparse
import json
import re
import shlex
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
_CODEX_HANDLER_FIELDS = frozenset({"type", "command", "timeout", "statusMessage", "async"})


@lru_cache(maxsize=None)
def _doc(name: str) -> str:
    page = ROOT / name
    assert page.is_file(), f"{name} does not exist"
    return page.read_text(encoding="utf-8")


def _json(name: str) -> dict:
    return json.loads(_doc(name))


def test_the_codex_manifest_ships_the_release_version_and_codex_hook_handlers():
    """Codex reads .codex-plugin/plugin.json before .claude-plugin/plugin.json,
    and installs the plugin under the version it finds there. Its inline `hooks`
    object (`HooksFile` shape: `{"hooks": {"PostToolUse": [...]}}`) registers
    crapkit's Codex adapter on `apply_patch` and `Bash` without falling back to
    `hooks/hooks.json`, using one command string with no `args` or `if`."""
    from crapkit.cli.parser import build_parser

    codex, claude = _json(CODEX_JSON), _json(PLUGIN_JSON)
    pyproject = tomllib.loads(_doc("pyproject.toml"))

    assert codex["version"] == claude["version"] == pyproject["project"]["version"]
    assert codex["name"] == claude["name"] == "crapkit"

    hooks_file = codex["hooks"]
    assert isinstance(hooks_file, dict) and set(hooks_file) <= {"description", "hooks"}
    events = hooks_file["hooks"]
    assert list(events) == ["PostToolUse"]
    groups = events["PostToolUse"]
    assert [group["matcher"] for group in groups] == ["apply_patch", "Bash"]

    subs = [a for a in build_parser()._actions if isinstance(a, argparse._SubParsersAction)]
    choices = set(subs[0].choices)
    for group in groups:
        (handler,) = group["hooks"]
        assert set(handler) <= _CODEX_HANDLER_FIELDS
        assert not {"args", "if", "asyncRewake"} & set(handler)
        assert handler["type"] == "command"
        assert handler["command"] == "crapkit codex-hook"
        assert shlex.split(handler["command"]) == ["crapkit", "codex-hook"]
        assert "codex-hook" in choices
        assert handler["timeout"] == 20
        assert handler["async"] is False


def test_the_codex_manifest_points_at_the_skills_and_the_mcp_server_the_plugin_holds():
    codex = _json(CODEX_JSON)

    assert (ROOT / PLUGIN / codex["skills"] / "crapkit" / "SKILL.md").is_file()
    assert (ROOT / PLUGIN / codex["mcpServers"]).resolve() == (ROOT / MCP_JSON).resolve()


def test_the_codex_manifest_asks_for_the_cli_release_doctor_accepts():
    """Same rule as the Claude Code manifest: the MCP server, hooks and skills
    run this release's commands, so an older CLI floor is a wrong pointer, and
    the description no longer claims `hooks` is empty on purpose."""
    description = _json(CODEX_JSON)["description"]

    assert _SAME_RELEASE in description
    assert not _FLOOR.search(description)
    assert "empty on purpose" not in description
    assert "apply_patch" in description and "Bash" in description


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
