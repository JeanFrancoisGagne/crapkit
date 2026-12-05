"""The hashed lock is CI's whole install contract.

Each test leg in `.github/workflows/ci.yml` (`test`, `plugin`, `dogfood`)
installs tools/accuracy/requirements-push.txt with its hashes checked, then
crapkit with no dependencies of its own. So the lock pins every package crapkit
and its dev extra name, and the dev extra ships every pytest plugin a committed
fixture lane spells a flag of.
"""
import re
import shlex
import tomllib
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
import yaml

ROOT = Path(__file__).resolve().parent.parent.parent
CI = ROOT / ".github" / "workflows" / "ci.yml"
PYPROJECT = ROOT / "pyproject.toml"
LOCK = "tools/accuracy/requirements-push.txt"
# The pair the accuracy-push job runs: the lock, then crapkit with no deps.
LOCKED_INSTALL = [f"python -m pip install --require-hashes --no-deps -r {LOCK}",
                  "python -m pip install --no-deps -e ."]
TEST_LEGS = ("test", "plugin", "dogfood")

# The pytest flags each plugin owns. A fixture lane that spells one of these
# needs that package present, or pytest rejects the argument and the lane
# writes no artifact.
PLUGIN_FLAGS = {"pytest-xdist": ("-n",), "pytest-cov": ("--cov",)}


def _dev_extra() -> list[str]:
    data = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    return data["project"]["optional-dependencies"]["dev"]


def _distribution(requirement: str) -> str:
    """The package name in a requirement string, without version or extras."""
    return re.split(r"[<>=!~\[ ]", requirement, maxsplit=1)[0].strip()


def _fixture_pytest_commands() -> list[str]:
    commands = []
    for config in sorted((ROOT / "tests" / "fixtures").rglob("crapkit.toml")):
        data = tomllib.loads(config.read_text(encoding="utf-8"))
        commands += [lane.get("command", "") for lane in data.get("lane", [])]
    return [command for command in commands if " -m pytest " in command]


def _needs(command: str, flag: str) -> bool:
    return any(token.startswith(flag) for token in command.split())


def _plugins_the_fixture_lanes_need() -> set[str]:
    commands = _fixture_pytest_commands()
    return {dist for dist, flags in PLUGIN_FLAGS.items()
            if any(_needs(command, flag) for command in commands for flag in flags)}


def test_dev_extra_ships_every_pytest_plugin_the_fixture_lanes_need():
    declared = {_distribution(req) for req in _dev_extra()}
    needed = _plugins_the_fixture_lanes_need()

    assert needed, "no committed fixture lane runs pytest; this contract lost its subject"
    assert needed <= declared, (
        f"fixture lanes need {sorted(needed - declared)} and CI installs the lock compiled "
        f"from the dev extra, so the lane dies on an unrecognized flag")


def _ci_lines() -> list[str]:
    return CI.read_text(encoding="utf-8").splitlines()


def _jobs() -> dict:
    return yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]


def _installs(job: dict) -> list[str]:
    return [step["run"] for step in job["steps"] if "pip install" in str(step.get("run", ""))]


def test_each_test_leg_installs_the_hashed_lock_then_crapkit_alone():
    jobs = _jobs()

    assert {name: _installs(jobs[name]) for name in TEST_LEGS} == dict.fromkeys(TEST_LEGS, LOCKED_INSTALL)


def _lock_the_test_legs_install() -> Path:
    jobs = _jobs()
    locks = {shlex.split(line)[-1] for name in TEST_LEGS for line in _installs(jobs[name]) if " -r " in line}

    assert len(locks) == 1, f"the test legs install {sorted(locks)}, not one lock"
    return ROOT / locks.pop()


def _pins(lock: Path) -> dict[str, str]:
    """Each package the lock pins, by its normalized name, with its version."""
    found = re.findall(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;\\]+)", lock.read_text(encoding="utf-8"), re.M)
    return {canonicalize_name(name): version for name, version in found}


def _unlocked(pyproject: Path, lock: Path) -> list[str]:
    """Each requirement of crapkit or its dev extra that the lock pins no
    version of, or pins a version the requirement refuses."""
    project = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]
    pins = _pins(lock)
    wanted = [Requirement(text) for text in project["dependencies"] + project["optional-dependencies"]["dev"]]
    return [str(req) for req in wanted if (version := pins.get(canonicalize_name(req.name))) is None
            or not req.specifier.contains(version, prereleases=True)]


def test_the_lock_the_test_legs_install_pins_every_dev_dependency():
    assert _unlocked(PYPROJECT, _lock_the_test_legs_install()) == [], (
        "the test legs install crapkit with --no-deps, so a package the lock lacks never "
        "arrives: recompile the lock with the command its header names")


def test_a_dev_dependency_the_lock_lacks_fails_here_before_ci(tmp_path):
    text = PYPROJECT.read_text(encoding="utf-8")
    planted = tmp_path / "pyproject.toml"
    planted.write_text(text.replace('\ndev = [', '\ndev = ["planted-plugin>=1", ', 1), encoding="utf-8")

    assert '\ndev = [' in text
    assert _unlocked(planted, ROOT / LOCK) == ["planted-plugin>=1"]


def test_ci_does_not_swallow_the_crapkit_gate_exit_code():
    gate = [line for line in _ci_lines() if "hook-precommit" in line]

    assert gate, "ci.yml stopped running the gate"
    for line in gate:
        assert "|| true" not in line, (
            f"{line.strip()!r} swallows the gate verdict, hiding a crash as "
            f"readily as a violation; the tree passes the gate today")
