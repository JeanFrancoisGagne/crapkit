"""doctor's lane probe and init's first-run note pick each lane's probe from one
table, `admin._FIRST_RUN_PROBES`, keyed by the toolchain name doctor's runner
line prints.

Both used to share a one-runner filter, `_probed_lanes`, which kept the lanes
that spell `pytest --cov`. The table replaces it: a lane gets the probe of the
row its runner names, only where the runner word is spelled (in the command,
or in the package.json script `npm run X`, `pnpm X` or `yarn X` runs), and only
where the row wants it. The pytest row keeps the --cov condition, so the
pytest lanes it probes are exactly the lanes the old filter kept; `_oracle`
below is that filter's body as the merge base held it, plus the vitest row,
which probes every lane that spells vitest (mission-9-03), and the jest row,
which probes every lane that spells jest (mission-9-05).
"""
from __future__ import annotations

import re
import sys
from pathlib import Path
from types import MappingProxyType, SimpleNamespace

import pytest

from cli_inproc_repo import commit_all, repo, template_repo  # noqa: F401

from crapkit import config
from crapkit.cli import admin, main
from crapkit.config import Lane
from crapkit.doctor import Finding, NodeInstall
from crapkit.scaffold import npm_package
from crapkit.toolchain import TOOLCHAINS


def _oracle(lanes, packages: admin.PackageMap) -> list:
    """`_probed_lanes` as the merge base held it, `_spells_pytest_cov` inlined,
    and every lane that spells vitest or jest, which their rows probe."""
    def spells_pytest_cov(lane) -> bool:
        found = admin._lane_toolchain(lane, packages)
        return (found.name == "pytest" and found.spelled
                and "--cov" in admin._spelling_text(lane, found, packages))

    def spells_node_runner(lane) -> bool:
        found = admin._lane_toolchain(lane, packages)
        return found.name in ("vitest", "jest") and found.spelled

    return [lane for lane in lanes if spells_pytest_cov(lane) or spells_node_runner(lane)]


# Every lane command in test_doctor_lane_probe.py, test_init_probe.py and
# test_doctor_probes_the_lane_child.py, then the ticket's own forms. Paths stand
# in for the ones those files build at run time.
COMMANDS = (
    "python -m pytest --cov",
    "python -m pytest",
    "python -m pytest --cov=src",
    "coverage run -m pytest --cov=pylib && coverage json",
    "no-such-runner-7f3a --coverage",
    "no-such-runner-7f3a -m pytest --cov",
    "npx vitest run --coverage",
    "npx vitest run && npx jest",
    "npx jest",
    "npm run cov",
    "npm test",
    "make cov",
    "runcov",
    "uv run python -m pytest --cov",
    "cd pkg && uv run python -m pytest --cov",
    "uv sync && python -m pytest --cov=src",
    "python scripts/run_gone.py --cov",
    '"/home/user/py env/python" -m pytest --cov',
    f'"{sys.executable}" -m pytest --cov',
    f"{sys.executable} -m pytest --cov",
    "python -c pass",
    ".venv/bin/python -m pytest --cov=src",
    r".venv\Scripts\python.exe -m pytest --cov=src",
    "pnpm vitest run --coverage",
    "python -m pytest --cov=lib",
    "poetry run python -m pytest --cov",
    "pdm run python -m pytest --cov",
    "pipenv run python -m pytest --cov",
    "/no/such/7f3a/python -m pytest --cov",
    f'echo building && "{sys.executable}" -m pytest --cov',
    ".venv/bin/python -m pytest --cov",
    r".venv\Scripts\python.exe -m pytest --cov",
    "suite --cov",
    "suite.bat --cov",
    "npm run build && no-such-runner-anywhere vitest run --coverage",
    f'"{sys.executable}" -m pytest --cov && no-such-runner-anywhere report',
    f'("{sys.executable}" -m pytest --cov) > lane.log',
    f'"{sys.executable}" -m pytest --cov &2>err.log "{sys.executable}" -m coverage json',
    f'"{sys.executable}" -m pytest -k "tests/gone.py or x"',
    "coverage run -m pytest && coverage json",
    "uv run pytest --cov",
    "npm run test -- --coverage",
    "pnpm test -- --coverage",
    "yarn test --coverage",
    "node scripts/run-vitest.mjs",
    "npx vitest run --coverage",
    "npx jest --coverage",
    "npx vitest run --coverage && python -m pytest --cov",
    "npm run cov -- --cov",
)

# The package.json beside the lanes: none, scripts naming each runner, and a
# devDependencies-only runner under scripts that name no runner of their own.
PACKAGES = {
    "none": {},
    "scripts": {"": npm_package({"scripts": {"test": "vitest run", "cov": "pytest --cov"}})},
    "pytest-test-script": {"": npm_package({"scripts": {"test": "pytest --cov", "cov": "pytest"}})},
    "jest-scripts": {"": npm_package({"scripts": {"test": "jest", "cov": "jest --coverage"}})},
    "devDependencies-only": {"": npm_package({"scripts": {"test": "react-scripts test", "cov": "node c.js"},
                                              "devDependencies": {"vitest": "1"}})},
}

DIALECTS = {"sh": False, "cmd": True}


def _lanes() -> tuple[Lane, ...]:
    return tuple(Lane(name=f"l{n}", command=command, artifact=f"l{n}.json", parser="coveragepy",
                      scopes=("pkg",)) for n, command in enumerate(COMMANDS))


def _map(name: str) -> admin.PackageMap:
    return admin.PackageMap(PACKAGES[name], {})


def _named(texts) -> list[str]:
    """The lane each finding or note names, in order, once each."""
    names = [re.match(r"(?:note: )?lane '([^']+)'", text).group(1) for text in texts]
    return list(dict.fromkeys(names))


@pytest.fixture
def quiet_probes(monkeypatch):
    """The real pytest, vitest and jest rows, with the two answers that would start an
    interpreter pinned and node_modules read as missing: every probed lane
    leaves a line naming it, and nothing spawns."""
    monkeypatch.setattr(admin, "_runner_report", lambda word, spec: (sys.executable, "8.3.3", "7.1.0", "7.16.0"))
    monkeypatch.setattr(admin, "_lane_first_run_note", lambda spec, lane: f"note: lane {lane.name!r} probed")
    monkeypatch.setattr(admin, "_node_install", lambda lane_dir, names, root: NodeInstall(
        False, (), MappingProxyType({}), None, "."))


def _doctor_probed(lanes, packages) -> list[str]:
    return _named(f.text for f in admin._doctor_lane_probes(Path.cwd(), lanes, packages))


def _init_probed(lanes, packages, capsys) -> list[str]:
    capsys.readouterr()
    admin._warn_first_run(Path.cwd(), lanes, packages)
    return _named(capsys.readouterr().err.splitlines())


# --- the dispatch probes exactly the lanes the old filter kept --------------------

@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize("packages", PACKAGES)
def test_the_dispatch_probes_exactly_the_lanes_the_old_filter_kept(monkeypatch, capsys, quiet_probes,
                                                                   dialect, packages):
    monkeypatch.setattr(config, "SHELL_IS_CMD", DIALECTS[dialect])
    lanes, package_map = _lanes(), _map(packages)
    expected = [lane.name for lane in _oracle(lanes, package_map)]

    assert expected and len(expected) < len(lanes), "the table has to hold probed and unprobed lanes"
    assert _doctor_probed(lanes, package_map) == expected
    assert _init_probed(lanes, package_map, capsys) == expected


# --- the row that runs is the toolchain doctor prints ------------------------------

def _recording_rows(monkeypatch) -> None:
    """One row per toolchain, wanting every lane, each saying its own name."""
    rows = {name: admin._FirstRunProbe(
        lambda lane, found, packages: True,
        lambda root, lane, name=name: [Finding("ok", f"lane {lane.name!r} row {name}")],
        lambda root, lane, name=name: [f"note: lane {lane.name!r} row {name}"])
        for name in TOOLCHAINS}
    monkeypatch.setattr(admin, "_FIRST_RUN_PROBES", rows)


def _rows_run(texts) -> dict[str, str]:
    return dict(re.match(r"(?:note: )?lane '([^']+)' row (.+)", text).groups() for text in texts)


def _printed_row(line: Finding) -> tuple[str, str | None]:
    """(lane, the row doctor's runner line says should run): the toolchain it
    prints when the runner word is spelled, None when it prints unknown or read
    the runner off devDependencies alone."""
    lane, rest = re.match(r"lane '([^']+)': (.*)", line.text).groups()
    printed = re.match(r"runs (.+?) \((.*)\)$", rest)
    if printed is None or "devDependencies" in printed.group(2):
        return lane, None
    return lane, printed.group(1)


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize("packages", PACKAGES)
def test_the_row_that_runs_is_the_toolchain_doctor_prints(monkeypatch, capsys, dialect, packages):
    monkeypatch.setattr(config, "SHELL_IS_CMD", DIALECTS[dialect])
    _recording_rows(monkeypatch)
    lanes, package_map = _lanes(), _map(packages)
    lines = admin._doctor_runners(SimpleNamespace(lanes=lanes), package_map)
    expected = {lane: row for lane, row in map(_printed_row, lines) if row is not None}

    assert expected and len(expected) < len(lanes), "some lane prints unknown or devDependencies"
    assert _rows_run(f.text for f in admin._doctor_lane_probes(Path.cwd(), lanes, package_map)) == expected
    admin._warn_first_run(Path.cwd(), lanes, package_map)
    assert _rows_run(capsys.readouterr().err.splitlines()) == expected


# --- the variations, through the real pytest row ---------------------------------

@pytest.mark.parametrize("command, probed", [
    ("python -m pytest --cov", True),
    ("python -m pytest", False),
    ("make cov", False),
    ("npx vitest run --coverage && python -m pytest --cov", False),
    ("npx vitest run --coverage", True),
    ("npx jest --coverage", True),
], ids=["pytest-cov", "pytest-no-cov", "make-cov", "two-runners", "vitest", "jest"])
def test_a_pytest_lane_with_cov_and_a_node_runner_lane_are_probed(capsys, quiet_probes, command, probed):
    """The vitest and jest rows probe every lane that spells their runner
    (mission-9-03, mission-9-05)."""
    lanes = (Lane(name="l", command=command, artifact="l.json", parser="istanbul", scopes=("pkg",)),)

    assert _doctor_probed(lanes, admin.NO_PACKAGES) == (["l"] if probed else [])
    assert _init_probed(lanes, admin.NO_PACKAGES, capsys) == (["l"] if probed else [])


def test_without_the_table_neither_command_has_a_lane_to_probe(monkeypatch, capsys, quiet_probes):
    """The deletion test: the table is the only lane choice both commands make."""
    monkeypatch.setattr(admin, "_FIRST_RUN_PROBES", {})
    lanes = (Lane(name="l", command="python -m pytest --cov", artifact="l.json", parser="coveragepy",
                  scopes=("pkg",)),)

    assert _doctor_probed(lanes, admin.NO_PACKAGES) == []
    assert _init_probed(lanes, admin.NO_PACKAGES, capsys) == []


# --- each package.json is read once per command ----------------------------------

def _count_reads(monkeypatch, root: Path) -> list[str]:
    real, reads = admin._read_package, []

    def counted(path: Path, what: str):
        reads.append(path.relative_to(root).as_posix())
        return real(path, what)

    monkeypatch.setattr(admin, "_read_package", counted)
    return reads


def _js_repo(root: Path) -> Path:
    """The in-process repo with a root package.json whose test script runs
    vitest, a nested one naming jest, and a pytest lane's marker file."""
    (root / "package.json").write_text('{"scripts": {"test": "vitest run"}, '
                                       '"devDependencies": {"vitest": "1"}}', encoding="utf-8")
    (root / "web" / "package.json").write_text('{"scripts": {"test": "jest"}}', encoding="utf-8")
    (root / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (root / "src" / "mod.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    commit_all(root, "packages")
    return root


def test_doctor_reads_each_package_json_once(repo, monkeypatch, capsys, quiet_probes):
    root = _js_repo(repo)
    reads = _count_reads(monkeypatch, root)

    main(["doctor", "--repo", str(root)])

    capsys.readouterr()
    assert sorted(reads) == ["package.json", "web/package.json"]


def test_init_reads_each_package_json_once(repo, monkeypatch, capsys, quiet_probes):
    root = _js_repo(repo)
    (root / "crapkit.toml").unlink()
    commit_all(root, "no config")
    reads = _count_reads(monkeypatch, root)

    assert main(["init", "--repo", str(root)]) == 0, capsys.readouterr().err

    capsys.readouterr()
    assert sorted(reads) == ["package.json", "web/package.json"]
