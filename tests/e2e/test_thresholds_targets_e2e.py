"""End-to-end tests for steering worklist, next-item, brief, digest, report, and MCP with goals."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from conftest import cli_runner, git_commit_all, git_init_repo
from crapkit import mcp_server
from crapkit.store import SnapshotStore

run_cli = cli_runner(timeout=600, encoding="utf-8", errors="replace",
                     env_extra={"CRAPKIT_OVERRIDE_REASON": None})

MOD_PY = '''def limit_breach(x):
    if x == 1:
        return 1
    if x == 2:
        return 2
    if x == 3:
        return 3
    if x == 4:
        return 4
    if x == 5:
        return 5
    if x == 6:
        return 6
    if x == 7:
        return 7
    if x == 8:
        return 8
    if x == 9:
        return 9
    if x == 10:
        return 10
    return 0


def goal_miss(x):
    if x == 1:
        return 1
    if x == 2:
        return 2
    if x == 3:
        return 3
    return 0


def tiny_gap(x):
    if x > 0:
        return x
    return 0
'''

TEST_LOW_PY = '''from pkg.mod import goal_miss, limit_breach, tiny_gap


def test_limit_breach_partial():
    assert limit_breach(1) == 1


def test_goal_miss_full():
    assert goal_miss(1) == 1
    assert goal_miss(2) == 2
    assert goal_miss(3) == 3
    assert goal_miss(4) == 0


def test_tiny_gap_half():
    assert tiny_gap(5) == 5
'''

TEST_HIGH_PY = '''from pkg.mod import goal_miss, limit_breach, tiny_gap


def test_limit_breach_full():
    for i in range(1, 12):
        limit_breach(i)


def test_goal_miss_full():
    for i in range(1, 5):
        goal_miss(i)


def test_tiny_gap_full():
    assert tiny_gap(5) == 5
    assert tiny_gap(-1) == 0
'''


def _toml(*, crap_goal: float | None = None, ccn_goal: int | None = None,
          coverage_goal: float | None = None, ccn_max: int | None = None,
          coverage_min: float | None = None) -> str:
    extra = ""
    if ccn_max is not None:
        extra += f"ccn_max = {ccn_max}\n"
    if coverage_min is not None:
        extra += f"coverage_min = {coverage_min}\n"
    if crap_goal is not None:
        extra += f"crap_goal = {crap_goal}\n"
    if ccn_goal is not None:
        extra += f"ccn_goal = {ccn_goal}\n"
    if coverage_goal is not None:
        extra += f"coverage_goal = {coverage_goal}\n"
    return (
        "[crapkit]\n"
        "target = 10\n"
        "worklist_floor = 5\n\n"
        "[[scope]]\n"
        'name = "pkg"\n'
        'paths = ["pkg"]\n'
        'languages = ["python"]\n'
        f"{extra}\n"
        "[exclude]\n"
        'globs = ["tests/**"]\n\n'
        "[[lane]]\n"
        'name = "py"\n'
        'command = "python -m pytest -p no:cacheprovider -p no:randomly --cov=pkg --cov-branch '
        '--cov-report=json:.crapkit/cov/py.json --junitxml=.crapkit/cov/py.xml"\n'
        'artifact = ".crapkit/cov/py.json"\n'
        'results_artifact = ".crapkit/cov/py.xml"\n'
        'parser = "coveragepy"\n'
        'scopes = ["pkg"]\n'
        'env = { COVERAGE_PROCESS_CONFIG = "", COV_CORE_DATAFILE = "" }\n'
    )


def _init_repo(repo: Path, toml: str, mod_py: str = MOD_PY, test_py: str = TEST_LOW_PY) -> None:
    (repo / "pkg").mkdir(parents=True)
    (repo / "tests").mkdir(parents=True)
    (repo / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "pkg" / "mod.py").write_text(mod_py, encoding="utf-8")
    (repo / "tests" / "test_mod.py").write_text(test_py, encoding="utf-8")
    (repo / "crapkit.toml").write_text(toml, encoding="utf-8")
    git_init_repo(repo)
    git_commit_all(repo, "initial")


def test_limit_before_goal_in_worklist_next_item_brief_and_mcp_with_zero_gate_exit(tmp_path: Path):
    jsonschema = pytest.importorskip("jsonschema")
    repo = tmp_path / "repo"
    _init_repo(repo, _toml(ccn_max=10, coverage_min=50, crap_goal=3.5, ccn_goal=3, coverage_goal=95))

    cov = run_cli(repo, "coverage", "--json")
    assert cov.returncode == 0, cov.stderr
    cov_doc = json.loads(cov.stdout)
    pkg_scope = cov_doc["by_scope"]["pkg"]
    assert pkg_scope["ccn_max"] == 10
    assert pkg_scope["coverage_min"] == 50.0
    assert pkg_scope["crap_goal"] == 3.5
    assert pkg_scope["ccn_goal"] == 3
    assert pkg_scope["coverage_goal"] == 95.0
    assert pkg_scope["coverage_goal_met"] is False
    assert isinstance(pkg_scope["coverage_pct"], float)

    wl = run_cli(repo, "worklist", "--json")
    assert wl.returncode == 0, wl.stderr
    wl_doc = json.loads(wl.stdout)
    active = wl_doc["active"]
    limit_indices = [i for i, e in enumerate(active) if e["tier"] == "limit"]
    goal_indices = [i for i, e in enumerate(active) if e["tier"] == "goal"]
    assert limit_indices and goal_indices
    assert max(limit_indices) < min(goal_indices)
    assert any(e["function"].startswith("goal_miss") and e["tier"] == "goal" for e in active)

    ni = run_cli(repo, "next-item", "--top", "3")
    assert ni.returncode == 0, ni.stderr
    ni_doc = json.loads(ni.stdout)
    tiers = [item["tier"] for item in ni_doc["items"]]
    assert tiers[0] == "limit" and "goal" in tiers
    assert max(i for i, t in enumerate(tiers) if t == "limit") < min(
        i for i, t in enumerate(tiers) if t == "goal")

    brief_json = run_cli(repo, "brief", "pkg/mod.py", "goal_miss", "--json")
    assert brief_json.returncode == 0, brief_json.stderr
    brief_doc = json.loads(brief_json.stdout)
    assert brief_doc["gate_rule"]["ceiling"] == 10
    assert brief_doc["gate_rule"]["ccn_max"] == 10
    assert brief_doc["gate_rule"]["coverage_min"] == 50.0
    assert brief_doc["gate_rule"]["crap_goal"] == 3.5
    assert brief_doc["gate_rule"]["ccn_goal"] == 3
    assert brief_doc["gate_rule"]["coverage_goal"] == 95.0

    brief_txt = run_cli(repo, "brief", "pkg/mod.py", "goal_miss")
    assert brief_txt.returncode == 0, brief_txt.stderr
    assert "ccn_max" in brief_txt.stdout and "crap_goal" in brief_txt.stdout
    assert "coverage_goal" in brief_txt.stdout

    schemas = {t["name"]: t["outputSchema"] for t in mcp_server.tool_listing()}
    for tool_name, args in (
        ("list_worklist", {}),
        ("get_next_item", {"top": 3}),
        ("get_function_brief", {"path": "pkg/mod.py", "name": "goal_miss"}),
        ("get_trend", {}),
    ):
        res = mcp_server._call_tool(repo, tool_name, args)
        assert res["isError"] is False, (tool_name, res)
        jsonschema.Draft202012Validator(json.loads(json.dumps(schemas[tool_name]))).validate(
            res["structuredContent"])

    # Verify SQLite schema version did not bump.
    store = SnapshotStore(repo / ".crapkit" / "crap.sqlite")
    assert store._conn.execute("PRAGMA user_version").fetchone()[0] == 0


def test_goal_only_misses_never_fail_gates_and_coverage_goal_flips_in_digest_and_report(tmp_path: Path):
    mod_clean = '''def goal_miss(x):
    if x == 1:
        return 1
    if x == 2:
        return 2
    if x == 3:
        return 3
    return 0


def tiny_gap(x):
    if x > 0:
        return x
    return 0
'''
    test_low = '''from pkg.mod import goal_miss, tiny_gap


def test_goal_miss_full():
    assert goal_miss(1) == 1
    assert goal_miss(2) == 2
    assert goal_miss(3) == 3
    assert goal_miss(4) == 0


def test_tiny_gap_half():
    assert tiny_gap(5) == 5
'''
    test_high = '''from pkg.mod import goal_miss, tiny_gap


def test_goal_miss_full():
    for i in range(1, 5):
        goal_miss(i)


def test_tiny_gap_full():
    assert tiny_gap(5) == 5
    assert tiny_gap(-1) == 0
'''
    repo = tmp_path / "goals-only"
    _init_repo(repo, _toml(crap_goal=3.0, ccn_goal=3, coverage_goal=95.0), mod_clean, test_low)

    assert run_cli(repo, "coverage").returncode == 0

    # Modify a function that passes hard limits (target=10) while still missing goals.
    (repo / "pkg" / "mod.py").write_text(mod_clean + "\n# touch\n", encoding="utf-8")
    assert run_cli(repo, "rescore", "pkg/mod.py", "--gate").returncode == 0
    assert run_cli(repo, "hook-precommit").returncode == 0
    assert run_cli(repo, "verify").returncode == 0
    assert run_cli(repo, "doctor").returncode == 0

    # Commit a change that lowers coverage slightly so run 1 -> run 2 digests with coverage_goal_met: false.
    (repo / "pkg" / "mod.py").write_text(
        mod_clean + "\ndef extra_gap(y):\n    if y:\n        return 1\n    return 0\n",
        encoding="utf-8",
    )
    git_commit_all(repo, "add under-covered function")
    assert run_cli(repo, "coverage").returncode == 0

    dig_low = run_cli(repo, "digest")
    assert dig_low.returncode == 0, dig_low.stderr
    assert "coverage_goal_met: false" in dig_low.stdout, dig_low.stdout

    rep_low = run_cli(repo, "report", "--out", "report-low.html")
    assert rep_low.returncode == 0, rep_low.stderr
    html_low = (repo / "report-low.html").read_text(encoding="utf-8")
    assert "coverage_goal_met: false" in html_low

    # Now cover all functions so aggregate scope coverage meets coverage_goal = 95%.
    (repo / "tests" / "test_mod.py").write_text(
        test_high + "\nfrom pkg.mod import extra_gap\n\ndef test_extra():\n    assert extra_gap(1) == 1\n"
        "    assert extra_gap(0) == 0\n",
        encoding="utf-8",
    )
    git_commit_all(repo, "meet coverage goal")
    cov_high = run_cli(repo, "coverage", "--json")
    assert cov_high.returncode == 0, cov_high.stderr
    assert json.loads(cov_high.stdout)["by_scope"]["pkg"]["coverage_goal_met"] is True

    dig_high = run_cli(repo, "digest")
    assert dig_high.returncode == 0, dig_high.stderr
    assert "coverage_goal_met: true" in dig_high.stdout, dig_high.stdout

    rep_high = run_cli(repo, "report", "--out", "report-high.html")
    assert rep_high.returncode == 0, rep_high.stderr
    html_high = (repo / "report-high.html").read_text(encoding="utf-8")
    assert "coverage_goal_met: true" in html_high


def test_brief_json_returns_null_thresholds_when_unconfigured(tmp_path: Path):
    repo = tmp_path / "defaults"
    _init_repo(repo, _toml())
    assert run_cli(repo, "coverage").returncode == 0

    res = run_cli(repo, "brief", "pkg/mod.py", "goal_miss", "--json")
    assert res.returncode == 0, res.stderr
    gate = json.loads(res.stdout)["gate_rule"]
    for key in ("ccn_max", "coverage_min", "crap_goal", "ccn_goal", "coverage_goal"):
        assert key in gate and gate[key] is None
