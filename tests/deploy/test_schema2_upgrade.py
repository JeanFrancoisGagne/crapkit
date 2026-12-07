"""Schema 2 upgrade deploy cells on every pinned harness, MCP spec client, and Action under act.

Each pinned [harness.*] row in tools/deploy/pins.toml gets an upgrade cell here
(matching its fresh cell in test_schema2_harnesses.py), tagged with
row = "schema-2-15" (MAP.toml [every_harness]). Core-image harnesses
(claude-code, codex, cursor-agent, omp) are wired through kit/hosts.py, as in
the host adapter cells, so upgrade installation follows one path.

Each upgrade cell installs N-1 (0.8.1) from kit.wheels, measures a store and
seeds marks, upgrades to the candidate, verifies the first next-item after
upgrade reads stale false on the unchanged tree, and runs the full schema 2
success and failure reads.
"""
from __future__ import annotations

import pytest

from kit import act, gitmirror, hosts, profiles, state, wheels
from kit.cells import cell
from kit.mcp_client import McpClient
from test_action_act import (BREACH, build_consumer, land_on_main, logged_comment, posted_bodies,
                             upgrade_steps)
from test_schema2_harnesses import (ACTION_HARNESS, CLASSIFY_PY, CONFIG, MAKE_COV, PACKET, PROTOCOL,
                                    USE_CASES, assert_comment_renders_findings,
                                    assert_failing_lane_cli, assert_mcp_wire_calls, drive_harness,
                                    harness_cells, init_repo, make_aux_repos, make_measured_repo,
                                    record_build)

PIP = "pip in the active environment"


def _prepare_core_upgrade(box, candidate, record_property, key: str):
    """Wire a core-image host via kit.hosts.prepare('upgrade'), measure & seed under N-1, upgrade."""
    n1 = wheels.n_minus_1()
    record_property("n_minus_1", n1)
    repo = init_repo(box, "repo", CONFIG, {"src/app.py": CLASSIFY_PY, "make_cov.py": MAKE_COV})
    mirror = gitmirror.make(box)
    hosts.prepare(box, key, "upgrade", mirror, repo=repo)
    box.run(["crapkit", "coverage"], cwd=repo, expect=0)
    box.run(["crapkit", "ratchet", "seed"], cwd=repo, expect=0)
    profiles.commit(box, repo, "seed marks under N-1")
    state.upgrade_to(box, repo, candidate, state.upgrade_line(PIP))
    mirror.publish(candidate.staged, candidate.version)
    return repo


def _prepare_pip_upgrade(box, candidate, record_property):
    """Install N-1 into a venv, measure & seed a repo, then upgrade to candidate."""
    n1 = wheels.n_minus_1()
    record_property("n_minus_1", n1)
    state.pip_venv(box, "3.12")
    state.pip_install(box, f"crapkit=={n1}")
    repo = make_measured_repo(box, seed=True)
    state.upgrade_to(box, repo, candidate, state.upgrade_line(PIP))
    return repo


# --- 1. per-harness upgrade cells (row = "schema-2-15") --------------------------------

@pytest.mark.parametrize("key", harness_cells(
    "lin-up-schema2",
    "upgrade from N-1: seed marks, upgrade to candidate, first next-item stale false, schema 2 success and failures"))
def test_schema2_harness_upgrade(box, candidate, record_property, key):
    if key in hosts.HOSTS:
        repo = _prepare_core_upgrade(box, candidate, record_property, key)
    else:
        repo = _prepare_pip_upgrade(box, candidate, record_property)
        profiles.add_harnesses(box)
    record_build(box, candidate, record_property, cwd=repo)
    repos_set = make_aux_repos(box, repo)
    drive_harness(box, candidate, key, repos_set, is_upgrade=True, expect_stale=False)


# --- 2. MCP spec client upgrade cell ---------------------------------------------------

@cell("lin-up-schema2-mcp-client", channel="pip venv `crapkit mcp`", harness="spec client 2025-06-18",
      scenario="upgrade from N-1: MCP spec client reads stale false on unchanged tree, schema 2 success and failures",
      use_cases=USE_CASES, os="linux", image="core", cadence="push", packet=PACKET)
def test_schema2_mcp_client_upgrade(box, candidate, record_property):
    repo = _prepare_pip_upgrade(box, candidate, record_property)
    record_build(box, candidate, record_property, cwd=repo)
    repos_set = make_aux_repos(box, repo)
    assert_failing_lane_cli(box, repos_set.failing)
    with McpClient.in_box(box, ["crapkit", "mcp"], cwd=repo) as client:
        info = client.initialize(PROTOCOL)
        assert info["protocolVersion"] == PROTOCOL and info["serverInfo"]["version"] == candidate.version
        assert_mcp_wire_calls(client, repos_set, expect_stale=False)


# --- 3. Action under act upgrade cell --------------------------------------------------

@cell("gha-act-schema2-upgrade", channel="Action pin moved under act", harness=ACTION_HARNESS,
      scenario="upgrade from N-1: @vN-1 then @vcandidate carries store, refuses old stamp, then schema 2 verdict",
      use_cases=USE_CASES, os="linux", image="ci", cadence="nightly", packet=PACKET)
def test_schema2_action_act_upgrade(box, templates, candidate, record_property):
    n1 = wheels.n_minus_1()
    record_property("n_minus_1", n1)
    profiles.session_crapkit(box, templates)
    record_build(box, candidate, record_property)
    runner = act.Runner.make(box)
    root, built = build_consumer(box, candidate, "--container-ok", seed=f"crapkit=={n1}")
    mirror = gitmirror.make(box)
    old_ref = runner.release(mirror, n1)
    mirror.publish(candidate.staged, candidate.version)
    new_ref = runner.release(mirror, candidate.version)

    moved = runner.run(root, act.upgrade_job(old_ref, new_ref, gate="true", delta="false"), act.push(built))
    _, after_move = moved.log.split(f"Run Main {new_ref}", 1)
    assert "crapkit verify" in after_move, after_move

    upgraded = land_on_main(box, root, lambda: upgrade_steps(box, root, candidate),
                            "ratchet: re-seed after upgrade")
    verdict = runner.run(root, act.crapkit_job(new_ref, gate="true"), act.pull_request(upgraded))
    runner.check(verdict, "--event", "pull_request", "--post", "posted", "--gate-code", "6",
                 "--function", BREACH, "--comment-has", "**verify failed, exit 6: complexity gate.**")
    body = logged_comment(verdict)
    assert_comment_renders_findings(body, BREACH)
    assert posted_bodies(runner) == [body]
