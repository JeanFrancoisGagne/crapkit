"""End-to-end subprocess checks for per-scope ccn_max and coverage_min gate enforcement."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from conftest import cli_runner, git_commit_all, git_init_repo
from crapkit.store import SnapshotStore

run_cli = cli_runner(timeout=600, encoding="utf-8", errors="replace",
                     env_extra={"CRAPKIT_OVERRIDE_REASON": None})

MOD_PY = '''def steady(x):
    if x == 1:
        return 1
    if x == 2:
        return 2
    if x == 3:
        return 3
    return 0


def thin(x):
    if x > 0:
        return x
    return 0
'''

UTIL_PY = '''def helper(x):
    if x:
        return 1
    return 0
'''

TEST_PY = '''from pkg.mod import steady, thin


def test_steady_all():
    assert steady(1) == 1
    assert steady(2) == 2
    assert steady(3) == 3
    assert steady(4) == 0


def test_thin_half():
    assert thin(5) == 5
'''


def _config(*, ccn_max: int | None = None, coverage_min: float | None = None) -> str:
    extra = ""
    if ccn_max is not None:
        extra += f"ccn_max = {ccn_max}\n"
    if coverage_min is not None:
        extra += f"coverage_min = {coverage_min}\n"
    return (
        "[crapkit]\n"
        "target = 10\n"
        'alert_command = "python -c \\"import sys; sys.stdin.read()\\""\n'
        f"{extra}\n"
        "[[scope]]\n"
        'name = "pkg"\n'
        'paths = ["pkg"]\n'
        'languages = ["python"]\n\n'
        "[[scope]]\n"
        'name = "tools"\n'
        'paths = ["tools"]\n'
        'languages = ["python"]\n'
        "coverage_optional = true\n\n"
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


def _init_probe(repo: Path, *, ccn_max: int | None = None, coverage_min: float | None = None) -> None:
    (repo / "pkg").mkdir()
    (repo / "tools").mkdir()
    (repo / "tests").mkdir()
    (repo / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "tools" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "pkg" / "mod.py").write_text(MOD_PY, encoding="utf-8")
    (repo / "tools" / "util.py").write_text(UTIL_PY, encoding="utf-8")
    (repo / "tests" / "test_mod.py").write_text(TEST_PY, encoding="utf-8")
    (repo / "crapkit.toml").write_text(_config(ccn_max=ccn_max, coverage_min=coverage_min), encoding="utf-8")
    git_init_repo(repo)
    git_commit_all(repo, "initial")
    cov = run_cli(repo, "coverage")
    assert cov.returncode == 0, cov.stderr


def test_ccn_max_and_coverage_min_gate_refusals_sarif_and_overrides(tmp_path: Path):
    repo = tmp_path / "r"
    repo.mkdir()
    _init_probe(repo, ccn_max=3, coverage_min=90)

    # Untouched functions over ccn_max / below coverage_min are never refused.
    assert run_cli(repo, "verify").returncode == 0
    assert run_cli(repo, "rescore", "pkg/mod.py", "--gate").returncode == 0

    # Edit thin (ccn 2 <= 3, cov 50% < 90%) and tools/util.py (cc-only):
    # hook-precommit must pass (no coverage at commit), rescore --gate and verify must exit 6.
    mod = repo / "pkg" / "mod.py"
    mod.write_text(MOD_PY.replace("return x\n", "return x + 0\n"), encoding="utf-8")
    (repo / "tools" / "util.py").write_text(UTIL_PY.replace("return 1", "return 1 + 0"), encoding="utf-8")
    subprocess.run(["git", "add", "pkg/mod.py", "tools/util.py"], cwd=repo, check=True)

    hook_cov = run_cli(repo, "hook-precommit", env_extra={"GIT_INDEX_FILE": str(repo / ".git" / "index")})
    assert hook_cov.returncode == 0, hook_cov.stdout + hook_cov.stderr

    rg_cov = run_cli(repo, "rescore", "pkg/mod.py", "tools/util.py", "--gate")
    assert rg_cov.returncode == 6
    assert "thin" in rg_cov.stderr and "coverage_min" in rg_cov.stderr and "90" in rg_cov.stderr
    assert "helper" not in rg_cov.stderr

    # Now also touch steady (ccn 4 > ccn_max 3, full coverage -> CRAP 4.0 <= target 10).
    mod.write_text(MOD_PY.replace("return x\n", "return x + 0\n").replace("return 0\n\n\ndef thin",
                                                                          "return 0 + 0\n\n\ndef thin"),
                   encoding="utf-8")
    subprocess.run(["git", "add", "pkg/mod.py"], cwd=repo, check=True)

    hook_ccn = run_cli(repo, "hook-precommit", env_extra={"GIT_INDEX_FILE": str(repo / ".git" / "index")})
    assert hook_ccn.returncode == 6
    assert "steady" in hook_ccn.stdout and "ccn_max" in hook_ccn.stdout and "4" in hook_ccn.stdout

    # claude-hook emits exit 2 advisory on ccn_max.
    payload = json.dumps({"hook_event_name": "PostToolUse", "tool_name": "Edit",
                          "cwd": str(repo), "tool_input": {"file_path": str(mod)}})
    ch = subprocess.run([sys.executable, "-m", "crapkit", "claude-hook", "--protocol", "1"],
                        cwd=repo, input=payload, text=True, capture_output=True, check=False)
    assert ch.returncode == 2
    assert "steady" in ch.stderr and "ccn_max" in ch.stderr

    # rescore --gate exits 6 naming both.
    rg_both = run_cli(repo, "rescore", "pkg/mod.py", "--gate")
    assert rg_both.returncode == 6
    assert "steady" in rg_both.stderr and "thin" in rg_both.stderr

    # verify --json --sarif exits 6 with both finding kinds and SARIF rules.
    ver = run_cli(repo, "verify", "--json", "--sarif", "verify.sarif")
    assert ver.returncode == 6
    data = json.loads(ver.stdout)
    by_kind = {f["kind"]: f for f in data["findings"] if f["kind"] in ("ccn_limit", "coverage_limit")}
    assert set(by_kind) == {"ccn_limit", "coverage_limit"}
    assert by_kind["ccn_limit"]["exit_code"] == 6 and by_kind["ccn_limit"]["overridable"] is True
    assert by_kind["coverage_limit"]["exit_code"] == 6 and by_kind["coverage_limit"]["overridable"] is True
    sarif_doc = json.loads((repo / "verify.sarif").read_text(encoding="utf-8"))
    assert {r["ruleId"] for r in sarif_doc["runs"][0]["results"]} >= {
        "crapkit/ccn-limit", "crapkit/coverage-limit",
    }

    # verify --override grants both with audit rows.
    ov = run_cli(repo, "verify", "--override", "e2e approved exception", "--json")
    assert ov.returncode == 0, ov.stdout + ov.stderr
    ov_data = json.loads(ov.stdout)
    assert ov_data["ok"] is True
    store = SnapshotStore(repo / ".crapkit" / "crap.sqlite")
    assert len(store.read_overrides(ov_data["run_id"])) == 2

    # hook-precommit with CRAPKIT_OVERRIDE_REASON grants ccn_max with audit.
    hook_ov = run_cli(repo, "hook-precommit", env_extra={
        "GIT_INDEX_FILE": str(repo / ".git" / "index"),
        "CRAPKIT_OVERRIDE_REASON": "e2e hook exception",
    })
    assert hook_ov.returncode == 0, hook_ov.stdout + hook_ov.stderr
    assert "override granted with full audit" in hook_ov.stdout


def test_repo_without_limits_passes_unchanged(tmp_path: Path):
    repo = tmp_path / "r"
    repo.mkdir()
    _init_probe(repo)

    mod = repo / "pkg" / "mod.py"
    mod.write_text(MOD_PY.replace("return x\n", "return x + 0\n").replace("return 0\n\n\ndef thin",
                                                                          "return 0 + 0\n\n\ndef thin"),
                   encoding="utf-8")
    subprocess.run(["git", "add", "pkg/mod.py"], cwd=repo, check=True)

    assert run_cli(repo, "hook-precommit",
                   env_extra={"GIT_INDEX_FILE": str(repo / ".git" / "index")}).returncode == 0
    assert run_cli(repo, "rescore", "pkg/mod.py", "--gate").returncode == 0
    ver = run_cli(repo, "verify", "--json")
    assert ver.returncode == 0
    kinds = {f["kind"] for f in json.loads(ver.stdout)["findings"]}
    assert "ccn_limit" not in kinds and "coverage_limit" not in kinds
