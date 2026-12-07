"""Deploy cells: `crapkit init` and `crapkit coverage` on JS workspace monorepos.

    lin-init-js-workspaces      fresh: init + coverage on the npm workspaces fixture in full image
    lin-up-init-js-workspaces   upgrade from 0.8.1: existing root-lane config stays untouched until asked
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

from kit import installers, repos, state
from kit.cells import cell

PACKET = "protocol-2-step-20"
RELEASE = "0.8.1"
PIP = "pip in the active environment"
FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "js-workspaces" / "npm-vitest"


def _workspace_repo(box, templates: Path, name: str) -> Path:
    """Copy the npm-vitest workspaces fixture into `box.root / name`, git-commit
    it, and symlink the image's pre-installed vitest + coverage provider."""
    repo = box.root / name
    shutil.copytree(FIXTURE, repo)
    box.run(["git", "init", "-q"], cwd=repo, expect=0)
    box.run(["git", "config", "user.email", "dev@example.com"], cwd=repo, expect=0)
    box.run(["git", "config", "user.name", "Dev"], cwd=repo, expect=0)
    installers.commit(box, repo, "fixture")
    fixtures = repos.npm_fixtures(box, templates)
    (repo / "node_modules").symlink_to(fixtures / "node_modules", target_is_directory=True)
    return repo


@cell("lin-init-js-workspaces", channel="pip venv, offline npm-fixtures",
      harness="crapkit CLI", scenario="fresh: init and coverage on npm workspaces fixture",
      use_cases="init: js workspaces, coverage: per-workspace lanes",
      os="linux", image="full", cadence="nightly")
def test_init_and_coverage_measure_both_js_workspaces(box, templates):
    installers.pip_venv(box, "3.12")
    repo = _workspace_repo(box, templates, "js-workspaces")

    init = box.run(["crapkit", "init"], cwd=repo, expect=0)
    assert "js-api" in init.stdout and "js-web" in init.stdout, init.stdout

    doctor = box.run(["crapkit", "doctor", "--json"], cwd=repo, expect=0)
    report = json.loads(doctor.stdout)
    assert report["problems"] == [] and report["warnings"] == [], report

    cov = box.run(["crapkit", "coverage", "--json"], cwd=repo, expect=0)
    payload = json.loads(cov.stdout)
    assert set(payload["by_scope"]) == {"api", "web"}, payload["by_scope"]
    assert payload["measured"] == 4, payload


@cell("lin-up-init-js-workspaces", channel="pip venv, upgrade from 0.8.1",
      harness="crapkit CLI", scenario="upgrade from 0.8.1: 0.8.1 root config stays until asked",
      use_cases="init: js workspaces, upgrade", os="linux", image="full", cadence="nightly")
def test_upgrade_leaves_081_root_lane_config_until_reinitialized(box, templates, candidate):
    version = state.source_version(RELEASE)
    state.pip_venv(box, "3.12")
    state.pip_install(box, f"crapkit=={version}")
    assert version in box.run(["crapkit", "--version"], expect=0).stdout
    repo = _workspace_repo(box, templates, "js-workspaces-upgrade")

    box.run(["crapkit", "init"], cwd=repo, expect=0)
    before = (repo / "crapkit.toml").read_bytes()
    assert b'name = "js"' in before and b'name = "js-web"' not in before

    state.upgrade_to(box, repo, candidate, state.upgrade_line(PIP))
    again = box.run(["crapkit", "init"], cwd=repo)
    assert again.exit in (0, 3), again.stderr
    assert (repo / "crapkit.toml").read_bytes() == before, "upgrade must leave existing config alone"

    (repo / "crapkit.toml").unlink()
    box.run(["crapkit", "init"], cwd=repo, expect=0)
    after = (repo / "crapkit.toml").read_text(encoding="utf-8")
    assert 'name = "js-api"' in after and 'name = "js-web"' in after
