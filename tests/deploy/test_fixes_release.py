"""The release gate on the candidate a deploy run built.

candidate.py stamps the tree through release.py's SURFACES table, so the
stamped tree is what `release.py check` would see at release time. check has
to find the candidate's version on every surface, the Codex manifest among
them, and still refuse: no green release-cadence run of deploy.yml exists at
that commit, and gh cannot say otherwise from a sandbox.

check reads files and asks gh, nothing of git, so it reads the staged tree in
place. The cell used to copy that tree into a fresh repository first; on a
hosted Windows runner the copy's `git add -A` outlived the 120 s bound.
"""
from __future__ import annotations

import json

from kit.cells import cell

PACKET = "deploy-fixes"
SURFACE_FILES = ("pyproject.toml", "src/crapkit/__init__.py", "README.md",
                 "plugin/.claude-plugin/plugin.json", "plugin/.codex-plugin/plugin.json", "server.json")


def next_patch(version: str) -> str:
    major, minor, patch = (int(part) for part in version.split("."))
    return f"{major}.{minor}.{patch + 1}"


def _check_the_stamped_tree(box, candidate):
    tree = candidate.staged
    # Every cell shares the staged tree: no bytecode lands in it.
    step = box.run([box.toolchain.python("3.12"), "tools/release/release.py", "check",
                    next_patch(candidate.version), "--repo", str(tree)], cwd=tree,
                   env={"PYTHONDONTWRITEBYTECODE": "1"}, expect=1)
    lines = step.stdout.splitlines()
    codex = json.loads((tree / "plugin" / ".codex-plugin" / "plugin.json").read_text(encoding="utf-8"))
    post_tool = codex["hooks"]["hooks"]["PostToolUse"]

    assert codex["version"] == candidate.version
    assert [(entry["matcher"], [h["command"] for h in entry["hooks"]]) for entry in post_tool] == [
        ("apply_patch", ["crapkit codex-hook"]),
        ("Bash", ["crapkit codex-hook"]),
    ]
    assert [line for line in lines if line.startswith(SURFACE_FILES)] == [], "every surface agrees"
    (gate,) = [line for line in lines if line.startswith("deploy gate: ")]
    assert "gh" in gate, gate


@cell("lin-release-check-candidate", channel="tools/release/release.py on the stamped candidate",
      harness="none", scenario="release gate: check finds the candidate version on every surface, "
      "the Codex manifest included, and refuses with no green release-cadence deploy run",
      use_cases="release gate", os="linux", image="core", cadence="push", real_cli=False)
def test_release_check_sees_one_version_and_waits_for_the_deploy_suite(box, candidate):
    _check_the_stamped_tree(box, candidate)


@cell("win-release-check-candidate", channel="tools/release/release.py on the stamped candidate",
      harness="none", scenario="release gate: the Linux cell on Windows, where releases are cut",
      use_cases="release gate", os="windows", image=None, cadence="push", real_cli=False)
def test_on_windows_release_check_sees_one_version_and_waits_for_the_deploy_suite(box, candidate):
    _check_the_stamped_tree(box, candidate)
