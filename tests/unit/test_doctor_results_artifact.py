"""A lane with no `results_artifact` gets a doctor WARN (#26).

Two of verify's checks read the lane's junit: the crashed-worker trust check
("a run nobody finished is not a measurement") and no-new-failures (exit 8).
A lane that declares no results file never reaches either, and nothing said
so: doctor reported no problems for a configuration in which a dead xdist
worker still yielded a full, trusted baseline. WARN, never FAIL: the lane still
measures coverage exactly as it did. The hint follows the runner the lane
spells, in its command or the package.json script it runs, never its parser.
"""
from pathlib import Path
from types import SimpleNamespace

import pytest

from crapkit import procs
from crapkit.cli import admin
from crapkit.cli.admin import _doctor_lanes
from crapkit.config import Lane
from crapkit.lane_command import launch_spec
from crapkit.scaffold import npm_package


@pytest.fixture(autouse=True)
def probe_that_started(monkeypatch):
    """Every finding here is about the results file, none of it about whether
    this machine can start `python`. `_doctor_lanes` asks anyway, through
    `_lane_start_problem` -> `admin._start_probe`, which is an lru_cache keyed
    on the first word and the launch spec, and these lanes all start from the
    same directory, so any test in the process that shims a `python` onto PATH
    answers that word for every test after it. That is how
    three tests here failed in the combined lane run and passed alone: they read
    a FAIL naming a dead interpreter where the ok summary belongs.

    The answer is pinned to 0, the shell started it. Yields the real cached
    function so a test can fill it and prove it is not consulted, and clears it
    on both sides so this file neither reads nor leaves an answer."""
    real = admin._start_probe
    real.cache_clear()
    monkeypatch.setattr(admin, "_start_probe", lambda word, spec: 0)
    yield real
    real.cache_clear()


def lane(name: str, parser: str, results_artifact: str = "", command: str = "python -m pytest") -> Lane:
    return Lane(name=name, command=command, artifact=f".crapkit/cov/{name}.json",
                parser=parser, scopes=("src",), results_artifact=results_artifact)


def findings(*lanes: Lane, root: Path = Path("."), packages=admin.NO_PACKAGES) -> list[tuple[str, str]]:
    cfg = SimpleNamespace(lanes=list(lanes), lane_less_scopes=[])
    return [(f.level, f.text) for f in _doctor_lanes(root, cfg, packages)]


def test_a_pytest_lane_without_a_results_file_warns_and_names_what_is_off():
    (summary, warn) = findings(lane("py", "coveragepy"))

    assert summary == ("ok", "1 lane(s) declared")
    assert warn[0] == "WARN"
    assert warn[1].startswith("lane 'py' declares no results_artifact"), warn[1]
    assert "crashed-worker" in warn[1] and "exit 8" in warn[1], warn[1]


def test_the_pytest_hint_is_the_two_lines_that_fix_it():
    (_, warn) = findings(lane("py", "coveragepy"))

    assert "--junitxml=.crapkit/cov/junit-py.xml" in warn[1], warn[1]
    assert 'results_artifact = ".crapkit/cov/junit-py.xml"' in warn[1], warn[1]


def test_a_vitest_lane_gets_a_reporter_hint_instead(tmp_path):
    """Three findings: the summary, this WARN, and the vitest row's install-step
    FAIL, since tmp_path holds no node_modules (mission-9-03)."""
    (_, warn, fail) = findings(lane("js", "istanbul", command="npx vitest run --coverage"), root=tmp_path)

    assert warn[1].startswith("lane 'js' declares no results_artifact"), warn[1]
    assert "--reporter=junit --outputFile=.crapkit/cov/js/junit.xml" in warn[1], warn[1]
    assert "--junitxml" not in warn[1], warn[1]
    assert fail[0] == "FAIL" and fail[1].startswith("lane 'js' runs vitest and no node_modules"), fail


def test_the_hint_follows_the_runner_not_the_parser():
    """An istanbul lane that runs pytest is told pytest's flag."""
    (_, warn) = findings(lane("js", "istanbul"))

    assert "--junitxml=.crapkit/cov/junit-js.xml" in warn[1], warn[1]


def test_a_runner_its_package_json_script_names_gets_that_runner_s_hint():
    """The jest row's install-step FAIL rides along, since no node_modules
    holds jest here (mission-9-05), so the hint is picked by its text."""
    packages = admin.PackageMap({"": npm_package({"scripts": {"cov": "jest --coverage"}})}, {})

    found = findings(lane("js", "istanbul", command="npm run cov"), packages=packages)
    warn = [text for level, text in found if "declares no results_artifact" in text]

    assert len(warn) == 1, found
    assert "--reporters=jest-junit" in warn[0], warn[0]


def test_a_lane_that_spells_no_runner_gets_the_one_generic_hint():
    (_, warn) = findings(lane("js", "istanbul", command="make cov"))

    assert warn[1].endswith("add the runner's junit reporter to the command and a "
                            "results_artifact naming the file it writes"), warn[1]


def test_a_lane_that_declares_one_is_left_alone():
    assert findings(lane("py", "coveragepy", ".crapkit/cov/junit-py.xml")) == \
        [("ok", "1 lane(s) declared")]


def test_a_probe_answer_another_test_cached_never_reaches_these_findings(
        probe_that_started, monkeypatch):
    """The isolation the three assertions above depend on, asserted once.

    tests/unit/test_init_probe.py puts a `python` on PATH that exits 9009 and
    asks the probe about it. Before both files cleared the cache, that answer
    outlived its test and `findings()` reported a lane whose interpreter cannot
    start, for a lane running the same python this suite runs under.

    Fills the real cache the same way and reads the ok summary through it."""
    monkeypatch.setattr(procs, "run_bounded", lambda command, timeout, **popen_kwargs: 9009)
    spec = launch_spec(Path("."), lane("py", "coveragepy"))
    assert probe_that_started("python", spec) == 9009, "the poison has to land on the key read"

    assert findings(lane("py", "coveragepy", "junit-py.xml")) == \
        [("ok", "1 lane(s) declared")]


def test_one_line_per_lane_missing_it():
    levels = [level for level, _ in findings(lane("a", "coveragepy"), lane("b", "istanbul"),
                                             lane("c", "coveragepy", "c.xml"))]

    assert levels == ["ok", "WARN", "WARN"]
