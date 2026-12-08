"""doctor WARNs on a coverage.py lane whose tests start a Python child coverage cannot see.

pytest-cov 7.0.0 dropped its own subprocess measurement and points at
coverage's patch system, so a test that runs `sys.executable -m pkg`, `-m` a
scored package or a console script leaves every function only the child runs
at 0%. doctor reads the coverage settings the lane's cwd holds, picked the way
coverage picks them, and only when they name no subprocess patch does it read
the tracked test files, each once. The WARN names the key for the file coverage
reads and crapkit's own coverage floor, read from the constant.

The decision is `doctor.subprocess_coverage_gaps`, pure, handed a reader;
`admin._doctor_subprocess_coverage` hands it the repo's files.
"""
from __future__ import annotations

import json
import subprocess
from collections import Counter
from pathlib import Path

import pytest

from crapkit.cli import admin, main
from crapkit.config import Lane
from crapkit.coverage_py import COVERAGE_FLOOR
from crapkit.doctor import Finding, SUBPROCESS_PATCH_FLOOR, subprocess_coverage_gaps

ROOT = Path(__file__).resolve().parent.parent.parent
PYTEST = "python -m pytest tests --cov=pkg --cov-report=json:.crapkit/cov/py.json"
SCOPES = {"pkg": ("pkg",)}
SETTINGS = (".coveragerc", ".coveragerc.toml", "setup.cfg", "tox.ini", "pyproject.toml")
PYPROJECT = '[project]\nname = "pkg"\nversion = "0.1.0"\n'
TOML_KEY = '\n[tool.coverage.run]\npatch = ["subprocess"]\n'
SYS_EXECUTABLE = ("import subprocess\nimport sys\n\n\ndef test_cli():\n"
                  "    subprocess.run(\n        [sys.executable,\n         \"-m\", \"pkg\"], check=True)\n")
NO_CHILD = ("import subprocess\n\nfrom pkg.core import grade\n\n\ndef test_grade():\n"
            "    assert grade(1) == 1\n    subprocess.run([\"git\", \"status\"], check=False)\n")


def _warn(test: str, how: str, config: str = "pyproject.toml",
          key: str = '[tool.coverage.run] patch = ["subprocess"]', name: str = "py") -> Finding:
    return Finding("WARN", (
        f"lane {name!r}: {test} starts a Python subprocess ({how}), and {config} holds no coverage "
        "patch naming subprocess, so pytest-cov 7 and later measure the parent alone and a function "
        f"only the child runs scores 0%; add `{key}` to {config} and install `{COVERAGE_FLOOR}`"))


def _warn_old(test: str, how: str, version: str, config: str = "pyproject.toml",
              key: str = '[tool.coverage.run] patch = ["subprocess"]', name: str = "py") -> Finding:
    return Finding("WARN", (
        f"lane {name!r}: {test} starts a Python subprocess ({how}), and {config} sets a coverage "
        f"patch naming subprocess, but installed coverage {version} is older than "
        f"{SUBPROCESS_PATCH_FLOOR} and ignores it, so a function only the child runs scores 0%; "
        f"keep `{key}` in {config} and install `{COVERAGE_FLOOR}`"))


class _Files:
    """A repo in memory that counts every read: the scan's only way to a file."""

    def __init__(self, files: dict[str, str | bytes]):
        self.files = files
        self.reads: Counter[str] = Counter()

    def __call__(self, path: str) -> bytes | None:
        self.reads[path] += 1
        data = self.files.get(path)
        return data.encode("utf-8") if isinstance(data, str) else data


def _lane(name: str = "py", command: str = PYTEST, parser: str = "coveragepy", cwd: str = "") -> Lane:
    return Lane(name=name, command=command, artifact=f".crapkit/cov/{name}.json", parser=parser,
                scopes=("pkg",), cwd=cwd)


def _repo(test: str | bytes = SYS_EXECUTABLE, **extra: str | bytes) -> dict[str, str | bytes]:
    return {"pyproject.toml": PYPROJECT, "pkg/__init__.py": "", "pkg/core.py": "def grade(x):\n    return x\n",
            "tests/test_cli.py": test, **extra}


def _gaps(files: dict, lanes=None, scope_paths=SCOPES, tracked=None,
          coverage_version=None) -> tuple[tuple[Finding, ...], _Files]:
    read = _Files(files)
    found = subprocess_coverage_gaps(lanes or (_lane(),), scope_paths, sorted(tracked or files), read,
                                     coverage_version=coverage_version)
    return found, read


def test_a_test_running_sys_executable_m_without_the_key_gets_one_warn_naming_key_and_floor():
    found, _read = _gaps(_repo())

    assert found == (_warn("tests/test_cli.py", "sys.executable -m"),)
    (finding,) = found
    assert '`[tool.coverage.run] patch = ["subprocess"]`' in finding.text
    assert f"`{COVERAGE_FLOOR}`" in finding.text
    assert finding.text.isascii() and "\n" not in finding.text


@pytest.mark.parametrize("files", [
    {"pyproject.toml": PYPROJECT + TOML_KEY},
    {".coveragerc": "[run]\npatch = subprocess\n"},
    {".coveragerc": "[coverage:run]\npatch =\n    _exit\n    subprocess\n"},
    {".coveragerc.toml": '[run]\npatch = ["subprocess"]\n'},
    {"setup.cfg": "[metadata]\nname = pkg\n\n[coverage:run]\npatch = subprocess, _exit\n"},
    {"tox.ini": "[coverage:run]\npatch = subprocess\n"},
    {"setup.cfg": "[metadata]\nname = pkg\n", "pyproject.toml": PYPROJECT + TOML_KEY},
], ids=["pyproject", "coveragerc", "coveragerc-lines", "coveragerc-toml", "setup-cfg", "tox-ini",
        "setup-cfg-without-coverage-passes-to-pyproject"])
def test_the_key_in_the_file_coverage_reads_silences_the_warn(files):
    found, _read = _gaps(_repo(**files))

    assert found == ()


def test_a_cov_config_file_takes_the_coveragerc_place():
    lane = _lane(command=f"{PYTEST} --cov-config=ci/coverage.cfg")

    found, read = _gaps(_repo(**{"ci/coverage.cfg": "[run]\npatch = subprocess\n"}), lanes=(lane,))

    assert found == ()
    assert ".coveragerc" not in read.reads


def test_a_coveragerc_without_the_key_shadows_the_key_in_pyproject():
    """coverage reads its own .coveragerc whenever one exists and stops there,
    so the pyproject key does nothing, and the WARN names the file it reads."""
    files = _repo(**{"pyproject.toml": PYPROJECT + TOML_KEY, ".coveragerc": "[run]\nbranch = true\n"})

    found, _read = _gaps(files)

    assert found == (_warn("tests/test_cli.py", "sys.executable -m", config=".coveragerc",
                           key="[coverage:run] patch = subprocess"),)


@pytest.mark.parametrize("pyproject", [
    PYPROJECT + '\n[tool.coverage.run]\npatch = ["_exit"]\n',
    PYPROJECT + '\n[tool.coverage.run]\nbranch = true\n',
    "[project\nname = ",
], ids=["another-patch", "no-patch-key", "unparseable"])
def test_settings_that_name_no_subprocess_patch_keep_the_warn(pyproject):
    found, _read = _gaps(_repo(**{"pyproject.toml": pyproject}))

    assert found == (_warn("tests/test_cli.py", "sys.executable -m"),)


def test_a_coveragerc_that_does_not_parse_reads_as_naming_no_patch():
    """coverage reads its own file whenever it exists; one with no section
    header holds no setting doctor can read, so the WARN names that file."""
    found, _read = _gaps(_repo(**{".coveragerc": "patch = subprocess\n",
                                  "pyproject.toml": PYPROJECT + TOML_KEY}))

    assert found == (_warn("tests/test_cli.py", "sys.executable -m", config=".coveragerc",
                           key="[coverage:run] patch = subprocess"),)


def test_a_test_running_a_console_script_by_name_gets_the_warn():
    pyproject = PYPROJECT + '\n[project.scripts]\ncalc = "pkg.cli:main"\n'
    test = "import subprocess\n\n\ndef test_help():\n    subprocess.run([\"calc\", \"--help\"], check=True)\n"

    found, _read = _gaps(_repo(test, **{"pyproject.toml": pyproject}))

    assert found == (_warn("tests/test_cli.py", "the console script calc"),)


def test_dash_m_naming_a_scored_package_gets_the_warn():
    test = "import subprocess\n\n\ndef test_cli():\n    subprocess.run(\"python -m pkg.cli --help\", shell=True)\n"

    found, _read = _gaps(_repo(test))

    assert found == (_warn("tests/test_cli.py", "-m pkg"),)


def test_dash_m_naming_nothing_the_scopes_score_gets_no_warn():
    test = ("import subprocess\n\n\ndef test_tools():\n"
            "    subprocess.run([\"python\", \"-m\", \"pip\", \"list\"])\n"
            "    subprocess.run([\"pytest\", \"-m\", \"slow\"])\n")

    found, _read = _gaps(_repo(test))

    assert found == ()


def test_a_test_that_starts_no_python_subprocess_gets_no_warn():
    found, _read = _gaps(_repo(NO_CHILD))

    assert found == ()


def test_a_lane_whose_parser_is_not_coveragepy_gets_no_warn_and_reads_nothing():
    found, read = _gaps(_repo(), lanes=(_lane(name="js", parser="istanbul"),))

    assert found == ()
    assert read.reads == Counter()


def test_the_scan_opens_each_tracked_test_file_once_and_nothing_but_the_coverage_settings():
    files = _repo(NO_CHILD, **{"tests/test_other.py": NO_CHILD, "tests/conftest.py": "",
                               "tests/data/table.json": "{}", "README.md": "sys.executable -m pkg\n",
                               "tools/run.py": "import sys\nsys.executable, '-m', 'pkg'\n"})

    found, read = _gaps(files, lanes=(_lane(), _lane(name="py-slow")))

    tests = {"tests/conftest.py", "tests/test_cli.py", "tests/test_other.py"}
    assert found == ()
    assert set(read.reads) == tests | set(SETTINGS)
    assert set(read.reads.values()) == {1}


def test_settings_that_carry_the_key_mean_no_test_file_is_opened():
    found, read = _gaps(_repo(**{"pyproject.toml": PYPROJECT + TOML_KEY}))

    assert found == ()
    assert set(read.reads) <= set(SETTINGS)


def test_a_lane_with_a_cwd_reads_its_settings_and_tests_there_alone():
    files = {"svc/pyproject.toml": PYPROJECT, "svc/pkg/core.py": "", "svc/tests/test_cli.py": SYS_EXECUTABLE,
             "web/tests/test_cli.py": SYS_EXECUTABLE, "pyproject.toml": PYPROJECT + TOML_KEY}

    found, read = _gaps(files, lanes=(_lane(cwd="svc"),), scope_paths={"pkg": ("svc/pkg",)})

    assert found == (_warn("svc/tests/test_cli.py", "sys.executable -m", config="svc/pyproject.toml"),)
    assert "web/tests/test_cli.py" not in read.reads
    assert "pyproject.toml" not in read.reads


def test_a_test_file_that_is_not_utf8_is_read_leniently():
    found, _read = _gaps(_repo(b"# caf\xe9\nimport subprocess, sys\nsubprocess.run([sys.executable, '-m', 'pkg'])\n"))

    assert found == (_warn("tests/test_cli.py", "sys.executable -m"),)


def test_a_tracked_test_file_the_reader_cannot_open_is_passed_over():
    files = _repo(NO_CHILD)

    found, _read = _gaps(files, tracked=[*files, "tests/test_gone.py"])

    assert found == ()


@pytest.mark.parametrize("version", ["7.9.0", "7.10.0", "7.10.5"])
def test_patched_settings_still_warn_when_installed_coverage_predates_7_10_6(version):
    found, _read = _gaps(_repo(**{"pyproject.toml": PYPROJECT + TOML_KEY}),
                         coverage_version=lambda lane: version)

    assert found == (_warn_old("tests/test_cli.py", "sys.executable -m", version),)
    (finding,) = found
    assert SUBPROCESS_PATCH_FLOOR in finding.text
    assert f"`{COVERAGE_FLOOR}`" in finding.text
    assert finding.text.isascii() and "\n" not in finding.text


@pytest.mark.parametrize("version", ["7.10.6", "7.13.1", "7.16.1", "unknown", None])
def test_patched_settings_at_or_past_7_10_6_stay_silent_and_open_no_test_file(version):
    found, read = _gaps(_repo(**{"pyproject.toml": PYPROJECT + TOML_KEY}),
                        coverage_version=lambda lane: version)

    assert found == ()
    assert set(read.reads) <= set(SETTINGS)


def test_old_installed_coverage_stays_silent_when_no_test_spawns_a_python_child():
    found, _read = _gaps(_repo(NO_CHILD, **{"pyproject.toml": PYPROJECT + TOML_KEY}),
                         coverage_version=lambda lane: "7.9.0")

    assert found == ()


def test_unpatched_settings_skip_coverage_version_lookup_and_keep_the_missing_patch_warn():
    called = []
    found, _read = _gaps(_repo(), coverage_version=lambda lane: called.append(lane) or "7.9.0")

    assert found == (_warn("tests/test_cli.py", "sys.executable -m"),)
    assert called == []


def test_doctor_warns_when_patch_is_set_but_lanes_coverage_predates_7_10_6(py_repo, monkeypatch, capsys):
    with (py_repo / "pyproject.toml").open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(TOML_KEY)
    monkeypatch.setattr(admin, "_runner_report",
                        lambda word, spec: (str(py_repo / "py"), "8.3.3", "7.1.0", "7.9.0"))

    code = main(["doctor", "--json", "--repo", str(py_repo)])

    report = json.loads(capsys.readouterr().out)
    assert code == 0
    assert _warn_old("tests/test_cli.py", "sys.executable -m", "7.9.0").text in report["warnings"]
    assert report["problems"] == []


def test_doctor_is_silent_once_patch_is_set_and_coverage_meets_7_10_6(py_repo, monkeypatch, capsys):
    with (py_repo / "pyproject.toml").open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(TOML_KEY)
    monkeypatch.setattr(admin, "_runner_report",
                        lambda word, spec: (str(py_repo / "py"), "8.3.3", "7.1.0", "7.10.6"))

    code = main(["doctor", "--json", "--repo", str(py_repo)])

    report = json.loads(capsys.readouterr().out)
    assert code == 0
    assert [w for w in report["warnings"] if "starts a Python subprocess" in w] == []


def test_doctor_probes_coverage_directly_for_coverage_run_lane_without_pytest_cov(
        py_repo, monkeypatch, capsys):
    with (py_repo / "pyproject.toml").open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(TOML_KEY)
    monkeypatch.setattr(admin, "_runner_report", lambda word, spec: None)
    monkeypatch.setattr(admin, "_coverage_only_version", lambda word, spec: "7.10.5")

    code = main(["doctor", "--json", "--repo", str(py_repo)])

    report = json.loads(capsys.readouterr().out)
    assert code == 0
    assert _warn_old("tests/test_cli.py", "sys.executable -m", "7.10.5").text in report["warnings"]


# --- doctor itself: the plain line, --json and a file gone from the worktree ----------

CONFIG = """[crapkit]
target = 6

[[scope]]
name = "pkg"
paths = ["pkg"]
languages = ["python"]

[crapkit.scoped_tests]
pkg = "python -m pytest tests"

[[lane]]
name = "py"
command = "python -m coverage run -m pytest"
artifact = ".crapkit/cov/py.json"
results_artifact = ".crapkit/cov/junit-py.xml"
parser = "coveragepy"
scopes = ["pkg"]
"""


@pytest.fixture()
def py_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    files = {**_repo(), "tests/test_gone.py": NO_CHILD, "crapkit.toml": CONFIG, ".gitignore": ".crapkit/\n"}
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text, encoding="utf-8", newline="\n")
    git = ["git", "-c", "user.email=t@example.com", "-c", "user.name=t", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run([*git, "commit", "-q", "-m", "init"], cwd=repo, check=True)
    (repo / "tests" / "test_gone.py").unlink()
    return repo


def test_doctor_prints_the_warn_and_exits_0(py_repo, capsys):
    code = main(["doctor", "--repo", str(py_repo)])

    printed = capsys.readouterr()
    out = printed.out.splitlines()
    assert code == 0, printed.out + printed.err
    assert [line for line in out if "starts a Python subprocess" in line] == [
        f"WARN {_warn('tests/test_cli.py', 'sys.executable -m').text}"]


def test_doctor_json_carries_the_finding_in_warnings(py_repo, capsys):
    code = main(["doctor", "--json", "--repo", str(py_repo)])

    report = json.loads(capsys.readouterr().out)
    assert code == 0
    assert _warn("tests/test_cli.py", "sys.executable -m").text in report["warnings"]
    assert report["problems"] == []


# --- the pages that name the WARN and its fix --------------------------------------------

def _page(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _readme_doctor_row() -> str:
    (row,) = [line for line in _page("README.md").splitlines() if line.startswith("| `doctor [")]
    return row


def _between(text: str, start: str, end: str) -> str:
    return text[text.index(start):text.index(end, text.index(start))]


@pytest.mark.parametrize("text", [
    pytest.param(lambda: _readme_doctor_row(), id="readme-doctor-row"),
    pytest.param(lambda: _between(_page("README.md"), "## Quickstart: Python", "### 1. Scaffold"),
                 id="readme-python-quickstart"),
    pytest.param(lambda: _between(_page("docs/lanes.md"), "### A suite that spawns subprocesses",
                                  "**Prefer `--cov=<module>`"), id="lanes-subprocess-section"),
    pytest.param(lambda: _between(_page("plugin/skills/crapkit-recover/SKILL.md"),
                                  "## Lines that are not failures", "## By exit code"), id="recover-skill"),
])
def test_each_page_names_the_warning_its_fix_and_the_floor(text):
    body = text()

    assert "doctor" in body and ("WARN" in body or "warns" in body)
    assert "subprocess" in body and 'patch = ["subprocess"]' in body
    assert COVERAGE_FLOOR in body


def test_the_adoption_page_says_which_lanes_doctor_probes_and_names_the_warning():
    paragraph = _between(_page("docs/adoption.md"), "`doctor` then repeats", "\n\n")

    assert "each lane that runs `pytest --cov`" in paragraph
    assert "each coverage.py lane" not in paragraph
    assert 'patch = ["subprocess"]' in paragraph


def test_the_agent_json_warnings_row_names_the_finding():
    (row,) = [line for line in _page("docs/agent-json.md").splitlines() if line.startswith("| `warnings` |")]

    assert "starts a Python subprocess" in row
    assert 'patch = ["subprocess"]' in row


def test_the_changelog_line_sits_in_the_090_release_notes():
    detail = _page("docs/releases/0.9.0.md")
    changelog = _page("CHANGELOG.md").split("\n## 0.9.0 ", 1)[1].split("\n## ", 1)[0]

    assert ("doctor warns when a coverage.py lane's tests start Python subprocesses that coverage "
            'cannot see, and names `patch = ["subprocess"]` (#71).') in detail
    assert 'patch = ["subprocess"]' in changelog and "#71" in changelog



# --- coverage.py version probing helpers -------------------------------------------------

def test_coverage_version_line_parses_marker_and_ignores_missing_or_blank():
    from crapkit.cli.admin import _COVERAGE_VERSION_MARKER, _coverage_version_line

    assert _coverage_version_line(f"noise\n{_COVERAGE_VERSION_MARKER} 7.13.1 \n") == "7.13.1"
    assert _coverage_version_line(f"{_COVERAGE_VERSION_MARKER}   \n") is None
    assert _coverage_version_line("nothing matching here\n") is None


def test_is_coverage_step_and_coverage_python_handle_python_m_coverage_lanes():
    from crapkit.cli.admin import _coverage_python, _is_coverage_step
    from crapkit.lane_command import command_steps

    assert _coverage_python("python -m coverage run -m pytest") == "python"
    assert _coverage_python("pytest --cov=pkg") is None
    assert _coverage_python("npm test") is None
    assert all(not _is_coverage_step(step) for step in command_steps("npm test").steps)
    assert any(_is_coverage_step(step) for step in command_steps("python -m coverage run -m pytest").steps)


def test_coverage_only_version_probes_python_and_handles_nonzero_and_oserror(tmp_path, monkeypatch):
    import sys
    import coverage
    from crapkit import procs
    from crapkit.cli.admin import _coverage_only_version, _lane_coverage_version, _probed_coverage_version
    from crapkit.config import Lane
    from crapkit.lane_command import LaunchSpec

    _coverage_only_version.cache_clear()
    spec = LaunchSpec(cwd=tmp_path, env=())
    assert _coverage_only_version(sys.executable, spec) == coverage.__version__

    # Non-zero exit code returns None
    monkeypatch.setattr(procs, "run_bounded", lambda *a, **kw: 1)
    _coverage_only_version.cache_clear()
    assert _coverage_only_version(sys.executable, spec) is None

    # OSError while spawning returns None
    def raise_oserror(*a, **kw):
        raise OSError("cannot spawn")

    monkeypatch.setattr(procs, "run_bounded", raise_oserror)
    _coverage_only_version.cache_clear()
    assert _coverage_only_version(sys.executable, spec) is None

    # _probed_coverage_version returns None for --cov lane when _runner_report is None
    from crapkit.cli import admin
    monkeypatch.setattr(admin, "_runner_report", lambda word, s: None)
    assert _probed_coverage_version(sys.executable, spec, f"{sys.executable} -m pytest --cov=pkg") is None
    lane = Lane(name="py", command=f"{sys.executable} -m coverage run -m pytest",
                artifact="cov.json", parser="coveragepy", scopes=("pkg",))
    assert _lane_coverage_version(tmp_path, lane) is None
    _coverage_only_version.cache_clear()
