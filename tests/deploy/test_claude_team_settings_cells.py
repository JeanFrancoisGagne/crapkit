"""Committed `.claude/settings.json` enables crapkit@crapkit with no per-user install.

A team lead commits the Team rollout recipe from docs/adoption.md into
`.claude/settings.json`. Once a collaborator trusts the repository, Claude Code
lists `crapkit@crapkit` as enabled (`claude plugin list --json`) without any
per-user `claude plugin marketplace add` or `claude plugin install` step.

    lin-claude-team-settings    Claude Code: committed .claude/settings.json enables crapkit@crapkit
"""
from __future__ import annotations

import json
from pathlib import Path

from kit import docsnip, stub_anthropic
from kit.cells import cell
from test_claude_plugin import PLUGIN, cli_venv, github, harness_on_path, plain_repo

PACKET = "protocol-2-step-18"


def _trust_repo(box, repo: Path) -> None:
    """Record folder trust in $CLAUDE_CONFIG_DIR/.claude.json for `repo`."""
    state_path = Path(box.env["CLAUDE_CONFIG_DIR"]) / ".claude.json"
    data = json.loads(state_path.read_text(encoding="utf-8")) if state_path.is_file() else {}
    project = data.setdefault("projects", {}).setdefault(repo.as_posix(), {})
    project["hasTrustDialogAccepted"] = True
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _commit_team_settings(box, repo: Path) -> None:
    """Write docs/adoption.md's Team rollout JSON recipe into `.claude/settings.json` and commit it."""
    recipe = docsnip.fence("docs/adoption.md", "Team rollout").text
    settings = repo / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(recipe, encoding="utf-8", newline="\n")
    box.run(["git", "add", ".claude/settings.json"], cwd=repo, expect=0)
    box.run(["git", "commit", "-q", "-m", "add claude team settings"], cwd=repo,
            env=box.commit_env(), expect=0)


def _project_plugin_entry(box, repo: Path) -> dict:
    """The crapkit@crapkit entry of `claude plugin list --json` read from `repo`."""
    listed = json.loads(box.run(["claude", "plugin", "list", "--json"], cwd=repo, expect=0).stdout)
    items = listed if isinstance(listed, list) else listed.get("plugins", [])
    return next((entry for entry in items if entry.get("id") == PLUGIN), {})


@cell("lin-claude-team-settings", channel="committed .claude/settings.json, docs/adoption.md Team rollout via mirror",
      harness="Claude Code (pinned), stub Messages API",
      scenario="fresh: committed .claude/settings.json from docs/adoption.md, trusted repo, no per-user install; "
      "`claude plugin list --json` lists crapkit@crapkit as enabled",
      use_cases="plugin install, team rollout", os="linux", image="core", cadence="push")
def test_committed_team_settings_enables_plugin_without_per_user_install(box, candidate):
    repo = plain_repo(box)
    cli_venv(box)
    github(box, candidate)
    harness_on_path(box)
    _commit_team_settings(box, repo)
    _trust_repo(box, repo)

    with stub_anthropic.serve([{"text": "done"}]) as stub:
        box.run(["claude", "-p", "say ok", "--output-format", "stream-json", "--verbose"],
                cwd=repo, expect=0, env=stub_anthropic.claude_env(stub.url))

    entry = _project_plugin_entry(box, repo)
    assert entry.get("id") == PLUGIN, entry
    assert entry.get("enabled") is True, entry
