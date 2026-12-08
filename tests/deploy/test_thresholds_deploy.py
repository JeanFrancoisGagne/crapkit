"""Multi-scope thresholds end-to-end deploy cells (Linux and Windows).

Installs the candidate wheel with `crapkit[py]`, loads the worked multi-scope
config from `docs/configuration.md` (`[crapkit]` defaults, strict `core`, looser
`legacy`, and `coverage_optional = true` `tools`), and verifies:

- `doctor` and `coverage --json` resolve per-scope limits, goals and cc-only
  skips cleanly (`by_scope` carries `coverage_pct` and `coverage_goal_met`).
- `worklist --json` ranks `tier == "limit"` strictly before `tier == "goal"`.
- `brief --json` and `brief` text expose active limits and goals in `gate_rule`.
- Touching only a goal-miss function in `core`, a function within `legacy`'s
  looser limits, and an untested function in `coverage_optional = true` `tools`
  exits 0 on `hook-precommit`, `rescore --gate`, and `verify --json`.
- Raising `core` coverage flips `coverage_goal_met` to true and steers `digest`.
- Touching a function breaching `core`'s `ccn_max` / `target` exits 6 on
  `hook-precommit`, `rescore --gate`, and `verify --json`.
"""
from __future__ import annotations

import json
from pathlib import Path

from kit import docsnip, installers
from kit.cells import cell

PACKET = "thresholds-04"
DOC_PAGE = "docs/configuration.md"
DOC_HEADING = "Multi-scope limits and goals"
USE_CASES = "multi-scope limits and goals, worklist, brief, digest, verify exit 6"

PYPROJECT_TOML = '[tool.pytest.ini_options]\npythonpath = ["."]\n'

CORE_ENGINE_PY = """def core_limit_ccn(x):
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
    return 0


def core_goal_miss(x):
    if x == 1:
        return 1
    if x == 2:
        return 2
    if x == 3:
        return 3
    if x == 4:
        return 4
    return 0


def core_cov_gap(x):
    if x == 1:
        return 10
    if x == 2:
        return 20
    if x == 3:
        return 30
    return 0
"""

LEGACY_OLD_PY = """def legacy_ok(x):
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
    return 0
"""

TOOLS_CLI_PY = """def tools_helper(x):
    if x == 1:
        return 1
    if x == 2:
        return 2
    return 0
"""

TEST_INITIAL_PY = """from core.engine import core_cov_gap, core_goal_miss, core_limit_ccn
from legacy.old import legacy_ok


def test_core_limit_ccn_all():
    for i in range(1, 8):
        core_limit_ccn(i)


def test_core_goal_miss_all():
    for i in range(1, 6):
        core_goal_miss(i)


def test_core_cov_gap_partial():
    assert core_cov_gap(1) == 10
    assert core_cov_gap(2) == 20
    assert core_cov_gap(4) == 0


def test_legacy_ok_all():
    for i in range(1, 9):
        legacy_ok(i)
"""

TEST_FULL_PY = TEST_INITIAL_PY + "\n\ndef test_core_cov_gap_third():\n    assert core_cov_gap(3) == 30\n"


def _doc_config() -> str:
    """The worked multi-scope TOML verbatim from docs/configuration.md."""
    return docsnip.fence(DOC_PAGE, DOC_HEADING, lang="toml").text


def _write_files(repo: Path, files: dict[str, str]) -> None:
    for rel, content in files.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")


def _init_multi_scope_repo(box) -> Path:
    repo = box.root / "multi-scope"
    repo.mkdir()
    box.run(["git", "init", "-q", "-b", "main"], cwd=repo, expect=0)
    _write_files(repo, {
        "pyproject.toml": PYPROJECT_TOML,
        "crapkit.toml": _doc_config(),
        "core/__init__.py": "",
        "core/engine.py": CORE_ENGINE_PY,
        "legacy/__init__.py": "",
        "legacy/old.py": LEGACY_OLD_PY,
        "tools/__init__.py": "",
        "tools/cli.py": TOOLS_CLI_PY,
        "tests/test_multi.py": TEST_INITIAL_PY,
    })
    installers.allow_containers_here(repo)
    installers.commit(box, repo, "initial multi-scope thresholds repo")
    return repo


def _check_initial_coverage_and_steering(box, repo: Path) -> None:
    box.run(["crapkit", "doctor", "--json"], cwd=repo, expect=0)
    cov = json.loads(box.run(["crapkit", "coverage", "--json"], cwd=repo, expect=0).stdout)
    by_scope = cov["by_scope"]
    assert by_scope["core"]["ccn_max"] == 6
    assert by_scope["core"]["coverage_min"] == 80.0
    assert by_scope["core"]["crap_goal"] == 4.0
    assert by_scope["core"]["ccn_goal"] == 4
    assert by_scope["core"]["coverage_goal"] == 95.0
    assert by_scope["core"]["coverage_goal_met"] is False
    assert by_scope["legacy"]["ccn_max"] == 18
    assert by_scope["legacy"]["coverage_min"] == 40.0
    assert by_scope["tools"]["ccn_max"] == 12
    assert by_scope["tools"]["coverage_min"] is None
    assert by_scope["tools"]["coverage_goal"] is None
    assert by_scope["tools"]["coverage_goal_met"] is None

    wl = json.loads(box.run(["crapkit", "worklist", "--json"], cwd=repo, expect=0).stdout)
    active = wl["active"]
    limit_idx = [i for i, row in enumerate(active) if row["tier"] == "limit"]
    goal_idx = [i for i, row in enumerate(active) if row["tier"] == "goal"]
    assert limit_idx and goal_idx and max(limit_idx) < min(goal_idx), active
    assert any(row["function"].startswith("core_limit_ccn") and row["tier"] == "limit" for row in active)
    assert any(row["function"].startswith("core_goal_miss") and row["tier"] == "goal" for row in active)

    brief_doc = json.loads(
        box.run(["crapkit", "brief", "core/engine.py", "core_goal_miss", "--json"], cwd=repo, expect=0).stdout
    )
    gate_rule = brief_doc["gate_rule"]
    assert (gate_rule["ceiling"], gate_rule["ccn_max"], gate_rule["coverage_min"]) == (6, 6, 80.0)
    assert (gate_rule["crap_goal"], gate_rule["ccn_goal"], gate_rule["coverage_goal"]) == (4.0, 4, 95.0)
    brief_txt = box.run(["crapkit", "brief", "core/engine.py", "core_goal_miss"], cwd=repo, expect=0).stdout
    assert "ccn_max" in brief_txt and "crap_goal" in brief_txt and "coverage_goal" in brief_txt


def _check_goal_miss_exits_zero_and_digest_steers(box, repo: Path) -> None:
    core_path = repo / "core" / "engine.py"
    legacy_path = repo / "legacy" / "old.py"
    tools_path = repo / "tools" / "cli.py"
    core_path.write_text(CORE_ENGINE_PY.replace("return 4\n    return 0", "return 4 + 0\n    return 0", 1),
                         encoding="utf-8", newline="\n")
    legacy_path.write_text(LEGACY_OLD_PY.replace("return 7\n", "return 7 + 0\n", 1), encoding="utf-8", newline="\n")
    tools_path.write_text(TOOLS_CLI_PY.replace("return 2\n", "return 2 + 0\n", 1), encoding="utf-8", newline="\n")
    box.run(["git", "add", "core/engine.py", "legacy/old.py", "tools/cli.py"], cwd=repo, expect=0)

    box.run(["crapkit", "hook-precommit"], cwd=repo, expect=0)
    box.run(["crapkit", "rescore", "core/engine.py", "legacy/old.py", "tools/cli.py", "--gate"], cwd=repo, expect=0)
    ver = json.loads(box.run(["crapkit", "verify", "--json"], cwd=repo, expect=0).stdout)
    assert (ver["status"], ver["exit"], ver["ok"]) == ("ok", 0, True)

    (repo / "tests" / "test_multi.py").write_text(TEST_FULL_PY, encoding="utf-8", newline="\n")
    installers.commit(box, repo, "cover remaining core_cov_gap branch")
    cov2 = json.loads(box.run(["crapkit", "coverage", "--json"], cwd=repo, expect=0).stdout)
    assert cov2["by_scope"]["core"]["coverage_goal_met"] is True
    digest = box.run(["crapkit", "digest"], cwd=repo, expect=0).stdout
    assert "scope core:" in digest and "coverage_goal 95%" in digest and "coverage_goal_met: true" in digest


def _check_limit_breach_exits_six(box, repo: Path) -> None:
    core_path = repo / "core" / "engine.py"
    text = core_path.read_text(encoding="utf-8")
    core_path.write_text(text.replace("return 6\n", "return 6 + 0\n", 1), encoding="utf-8", newline="\n")
    box.run(["git", "add", "core/engine.py"], cwd=repo, expect=0)

    box.run(["crapkit", "hook-precommit"], cwd=repo, expect=6)
    box.run(["crapkit", "rescore", "core/engine.py", "--gate"], cwd=repo, expect=6)
    ver = json.loads(box.run(["crapkit", "verify", "--json"], cwd=repo, expect=6).stdout)
    assert (ver["status"], ver["exit"], ver["ok"]) == ("fail", 6, False)
    kinds = {finding["kind"] for finding in ver["findings"]}
    assert "ccn_limit" in kinds, ver["findings"]


def _run_multi_scope(box, candidate) -> None:
    install = installers.pip_extra(box, "3.12")
    assert candidate.version in install.run(box, box.root, "--version").stdout
    repo = _init_multi_scope_repo(box)
    _check_initial_coverage_and_steering(box, repo)
    _check_goal_miss_exits_zero_and_digest_steers(box, repo)
    _check_limit_breach_exits_six(box, repo)


@cell("lin-thresholds-multi-scope", channel="pip [py]", harness="none",
      scenario="fresh: worked multi-scope thresholds config; limit breach exits 6, goal miss exits 0",
      use_cases=USE_CASES, os="linux", image="core", cadence="push", packet=PACKET)
def test_thresholds_multi_scope_linux(box, candidate):
    _run_multi_scope(box, candidate)


@cell("win-thresholds-multi-scope", channel="pip [py]", harness="none",
      scenario="fresh: worked multi-scope thresholds config on Windows; limit breach exits 6, goal miss exits 0",
      use_cases=USE_CASES, os="windows", image=None, cadence="push", packet=PACKET)
def test_thresholds_multi_scope_windows(box, candidate):
    _run_multi_scope(box, candidate)
