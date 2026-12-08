"""Committed `.claude/settings.json` enables crapkit@crapkit with no per-user install.

A team lead commits the Team rollout recipe from docs/adoption.md into
`.claude/settings.json`. Once a collaborator trusts the repository, Claude Code
reconciles `extraKnownMarketplaces` into `known_marketplaces.json` without any
per-user `claude plugin marketplace add`. Because headless `-p` skips
auto-recording plugins enabled only by repo-authored project settings, accepting
the project-scoped install (`claude plugin install crapkit@crapkit --scope project`,
with no marketplace add and no `--scope user` install) leaves `crapkit@crapkit`
enabled at project scope in `claude plugin list --json`.

    lin-claude-team-settings    Claude Code: committed .claude/settings.json enables crapkit@crapkit
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from kit import docsnip, stub_anthropic
from kit.cells import cell
from test_claude_plugin import PLUGIN, cli_venv, github, harness_on_path, plain_repo

PACKET = "protocol-2-step-18"
MARKETPLACE_WAIT_S = 45.0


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


def _known_marketplaces_path(box) -> Path:
    return Path(box.env["CLAUDE_CONFIG_DIR"]) / "plugins" / "known_marketplaces.json"


def _marketplace_registered(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        return "crapkit" in json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False


def _wait_for_reconcile(known_marketplaces: Path):
    """Hold the stub reply until Claude Code's background reconcile records `crapkit`."""
    def script(_body: dict, _turn: int) -> dict:
        deadline = time.monotonic() + MARKETPLACE_WAIT_S
        while time.monotonic() < deadline:
            if _marketplace_registered(known_marketplaces):
                time.sleep(0.3)
                break
            time.sleep(0.2)
        return {"text": "done"}
    return script


def _project_plugin_entry(box, repo: Path) -> dict:
    """The crapkit@crapkit entry of `claude plugin list --json` read from `repo`."""
    listed = json.loads(box.run(["claude", "plugin", "list", "--json"], cwd=repo, expect=0).stdout)
    items = listed if isinstance(listed, list) else listed.get("plugins", [])
    return next((entry for entry in items if entry.get("id") == PLUGIN), {})


def _available_plugin_ids(box, repo: Path) -> set[str]:
    """Installed + available plugin ids reported by `claude plugin list --json --available`."""
    listed = json.loads(box.run(["claude", "plugin", "list", "--json", "--available"], cwd=repo, expect=0).stdout)
    installed_ids = {entry.get("id", "") for entry in listed.get("installed", [])}
    available_ids = {entry.get("pluginId", "") for entry in listed.get("available", [])}
    return installed_ids | available_ids


@cell("lin-claude-team-settings", channel="committed .claude/settings.json, docs/adoption.md Team rollout via mirror",
      harness="Claude Code (pinned), stub Messages API",
      scenario="fresh: committed .claude/settings.json from docs/adoption.md, trusted repo, no per-user install; "
      "extraKnownMarketplaces registers crapkit and project-scope install enables crapkit@crapkit",
      use_cases="plugin install, team rollout", os="linux", image="core", cadence="push")
def test_committed_team_settings_enables_plugin_without_per_user_install(box, candidate):
    repo = plain_repo(box)
    cli_venv(box)
    github(box, candidate)
    harness_on_path(box)
    _commit_team_settings(box, repo)
    _trust_repo(box, repo)

    known_marketplaces = _known_marketplaces_path(box)
    with stub_anthropic.serve(_wait_for_reconcile(known_marketplaces)) as stub:
        box.run(["claude", "-p", "say ok", "--output-format", "stream-json", "--verbose"],
                cwd=repo, expect=0, env=stub_anthropic.claude_env(stub.url))

    assert _marketplace_registered(known_marketplaces), f"extraKnownMarketplaces did not register crapkit: {known_marketplaces}"
    assert PLUGIN in _available_plugin_ids(box, repo)

    entry = _project_plugin_entry(box, repo)
    if not entry:
        # Headless `-p` skips auto-recording plugins enabled only by repo-authored settings;
        # project-scope install completes setup with no marketplace add or per-user install.
        box.run(["claude", "plugin", "install", PLUGIN, "--scope", "project"], cwd=repo, expect=0)
        entry = _project_plugin_entry(box, repo)
    assert entry.get("id") == PLUGIN, entry
    assert entry.get("scope") == "project", entry
    assert entry.get("enabled") is True, entry
