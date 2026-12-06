"""Mission 1's readers under every harness: an lcov lane gives a Rust repo, a
Cobertura lane a C++ repo, a JaCoCo lane a Java repo and a coverprofile lane a Go
module coverage-based CRAP.

The lcov cells (row `m1-readers-03`) measure a Rust crate whose lane copies a
committed tracefile into place: the crate and the tracefile cargo-llvm-cov
0.9.1 wrote for it, from tests/fixtures/coverage/lcov. Each runs fresh and
upgrade under each harness tools/deploy/pins.toml pins, in that harness's
image, and asks crapkit's MCP server what an agent in that harness's shell
gets: get_next_item and list_worklist name `untouched` with cov 0 and the
add-tests remedy. The row's nightly = "core" keeps the 3 core-image harnesses
nightly, and the release candidate runs all 17 (MAP.toml [every_harness]).

Fresh: the candidate installed as the README's 60-second start installs it.
Upgrade: crapkit N-1 measures the crate cc-only (it reads no lcov), the
guide's pip row upgrades it, and the config gains the lane.

Cell `lin-up-0.8.1-cc-only-rust` (no harness): 0.8.1 seeds a cc-only Rust
scope, the guide's pip row upgrades it, and verify passes with no conflict,
since a new reader moves no existing score. Once the config adds the lcov lane,
verify refuses with the one flip conflict naming the scope and its reseed.

The cobertura cells (row `m1-readers-05`) do the same over the C++ CMake repo
of tests/fixtures/coverage/cobertura and the report gcovr 7.2 wrote for it:
fresh and upgrade under every harness, `lin-up-0.8.1-cc-only-cpp` for the
0.8.1 cc-only upgrade and its flip, and `win-cobertura-absolute-source` on
Windows for a report whose <source> is the checkout in a lower-case drive
spelling, then through a junction.

The jacoco cells (row `m1-readers-06`) do the same over the Java repo of
tests/fixtures/coverage/jacoco and the report Gradle 8.10.2 wrote for it:
fresh and upgrade under every harness, and `lin-up-0.8.1-cc-only-java` for the
0.8.1 cc-only upgrade and its flip.

The coverprofile cells (row `m1-readers-07`) do the same over the Go module of
tests/fixtures/coverage/coverprofile and the profile Go 1.26.8 wrote for it:
fresh and upgrade under every harness, and `lin-up-0.8.1-cc-only-go` for the
0.8.1 cc-only upgrade, its flip and the scoped reseed that clears it.

The polyglot cells (row `m1-readers-09`) run the README's 60-second start
verbatim under every harness on a repo holding a pytest suite, a Go module, a
Gradle project and a Cargo crate, and read POLYGLOT_TRANSCRIPT's lines in what
each step prints: init's live pytest lane beside the commented go, gradle and
rust lanes, doctor's three notes, exit 0 at every step, and MCP check_config
with no problem.
"""
from __future__ import annotations

import json
from pathlib import Path
import re

import pytest

from kit import installers, profiles, repos, state, wheels
from kit.cells import cell
from kit.mcp_client import McpClient
from kit.state import output

PACKET = "m1-readers-03"
ROW = "m1-readers-03"
HARNESSES = profiles.pins()["harness"]
FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "coverage" / "lcov"
PIP = "pip in the active environment"
USE_CASES = "coverage, lcov lane, list_worklist, get_next_item"
OLD = state.source_version("0.8.1")

SCOPE = '[crapkit]\ntarget = 5\n\n[[scope]]\nname = "rust"\npaths = ["rust"]\nlanguages = ["rust"]\n{optional}\n'
LANE = ('[exclude]\nglobs = ["make_lcov.py"]\n\n'
        '[[lane]]\nname = "rust"\ncommand = "python make_lcov.py"\n'
        'artifact = ".crapkit/cov/lcov.info"\nparser = "lcov"\nscopes = ["rust"]\n')
CC_ONLY = SCOPE.format(optional="coverage_optional = true\n")
MEASURED = SCOPE.format(optional="") + LANE
# The lane's command: the committed tracefile copied to the artifact path.
MAKE_LCOV = ("from pathlib import Path\n"
             "Path('.crapkit/cov').mkdir(parents=True, exist_ok=True)\n"
             "Path('.crapkit/cov/lcov.info').write_bytes(Path('tracefile.lcov').read_bytes())\n")
# A ccn-8 function: over the ceiling cc-only, so a 0.8.1 seed marks it.
ROUTE = "pub fn route(code: i32) -> i32 {\n" + "".join(
    f"    if code == {n} {{\n        return {n};\n    }}\n" for n in range(1, 8)) + "    0\n}\n"


def _marks(decorator) -> list:
    """The marks a decorator puts on a test. A lambda would not do: pytest
    reads one as a mark argument, not as the test."""
    def test():
        pass
    return decorator(test).pytestmark


def _harness_cells(prefix: str, scenario: str, row: str = ROW, use_cases: str = USE_CASES) -> list:
    """One parameter per pinned harness, each marked by @cell as a cell of the
    reader's row (the lcov one by default), in the image pins.toml runs that harness in."""
    return [pytest.param(key, id=key, marks=_marks(cell(
        f"{prefix}-{key}", channel="pip venv", harness=key, scenario=scenario, use_cases=use_cases,
        os="linux", image=spec["image"], cadence="nightly", row=row, packet=row)))
        for key, spec in sorted(HARNESSES.items())]


def _crate(box, config: str, extra: dict | None = None) -> Path:
    """The fixture crate under rust/, its committed tracefile and `config`,
    in a git repo."""
    repo = box.root / "repo"
    files = {f"rust/{name}": (FIXTURE / "rust" / name).read_text(encoding="utf-8")
             for name in ("Cargo.toml", "drive.rs", "shapes.rs")}
    files.update({"tracefile.lcov": (FIXTURE / "cargo-llvm-cov-0.9.1.lcov").read_text(encoding="utf-8"),
                  "make_lcov.py": MAKE_LCOV, ".gitignore": ".crapkit/\n", **(extra or {})})
    (repo / "rust").mkdir(parents=True)
    state.write(repo, files)
    _configure(repo, config)
    box.run(["git", "init", "-q", "-b", "main"], cwd=repo, expect=0)
    profiles.commit(box, repo, "a rust crate")
    return repo


def _configure(repo: Path, config: str) -> None:
    """crapkit.toml as `config`, a lane keyed for the container it runs in."""
    state.write(repo, {"crapkit.toml": config})
    if profiles.in_container():
        profiles.allow_container_lane(repo)


def _in_the_harness_shell(box, key: str) -> None:
    """The pinned harness CLIs on PATH, as their user has them; a harness with
    a command of its own must resolve to it."""
    profiles.add_harnesses(box)
    command = HARNESSES[key].get("command")
    assert command is None or box.which(command), f"{key}: {command} is not on PATH: {box.env['PATH']}"


def assert_the_agent_gets_cov_and_add_tests(box, repo: Path, path: str = "rust/shapes.rs",
                                            handle: str = "untouched") -> None:
    """crapkit coverage from the shell exits 0, and over MCP stdio
    get_next_item and list_worklist name `handle` at cov 0, add-tests."""
    box.script("crapkit coverage", shell="sh", cwd=repo, expect=0)
    with McpClient.in_box(box, ["crapkit", "mcp"], cwd=repo) as client:
        client.initialize()
        item = client.call("get_next_item", {})
        worklist = client.call("list_worklist", {"top": 50})

    assert not item["isError"] and not worklist["isError"], (item, worklist)
    picked = json.loads(item["content"][0]["text"])["item"]
    rows = {row["handle"]: row for row in json.loads(worklist["content"][0]["text"])["active"]}
    for row in (picked, rows[handle]):
        assert (row["path"], row["handle"], row["cov"], row["remedy"]) == (
            path, handle, 0.0, "add-tests"), box.transcript.text()


@pytest.mark.parametrize("key", _harness_cells(
    "lin-lcov", "fresh: README pip start; a Rust crate's lcov lane (cargo-llvm-cov 0.9.1 tracefile) measures "
                "it, and get_next_item and list_worklist show cov 0 and add-tests on untouched"))
def test_lcov_lane_fresh(box, templates, key):
    profiles.session_crapkit(box, templates)
    repo = _crate(box, MEASURED)
    _in_the_harness_shell(box, key)
    assert_the_agent_gets_cov_and_add_tests(box, repo)


@pytest.mark.parametrize("key", _harness_cells(
    "lin-up-lcov", "upgrade from N-1 by the guide's pip row: N-1 scores the crate cc-only, the config gains "
                   "an lcov lane, and get_next_item and list_worklist show cov 0 and add-tests"))
def test_lcov_lane_upgrade(box, candidate, record_property, key):
    n1 = wheels.n_minus_1()
    record_property("n_minus_1", n1)
    state.pip_venv(box, "3.12")
    state.pip_install(box, f"crapkit=={n1}")
    repo = _crate(box, CC_ONLY)
    box.run(["crapkit", "coverage"], cwd=repo, expect=0)
    state.upgrade_to(box, repo, candidate, state.upgrade_line(PIP))
    _configure(repo, MEASURED)
    profiles.commit(box, repo, "the rust scope gains an lcov lane")
    _in_the_harness_shell(box, key)
    assert_the_agent_gets_cov_and_add_tests(box, repo)


@cell("lin-up-0.8.1-cc-only-rust", channel="pip venv", harness="none",
      scenario="upgrade from 0.8.1 by the guide's pip row: a seeded cc-only Rust scope verifies with no "
               "conflict; once the config adds an lcov lane, verify names the flip once, exit 3",
      use_cases="upgrade guide, ratchet lifecycle, lcov lane", os="linux", image="core", cadence="nightly")
def test_lin_up_0_8_1_cc_only_rust(box, candidate):
    state.pip_venv(box, "3.12")
    state.pip_install(box, f"crapkit=={OLD}")
    repo = _crate(box, CC_ONLY, {"rust/route.rs": ROUTE})
    for step in (["coverage"], ["ratchet", "seed"]):
        box.run(["crapkit", *step], cwd=repo, expect=0)
    state.commit(box, repo, "seeded cc-only under 0.8.1")

    state.upgrade_to(box, repo, candidate, state.upgrade_line(PIP))
    box.run(["crapkit", "coverage"], cwd=repo, expect=0)
    state.verify(box, repo)

    _configure(repo, MEASURED)
    state.commit(box, repo, "the rust scope gains an lcov lane")
    box.run(["crapkit", "coverage"], cwd=repo, expect=0)
    refusal = output(box.run(["crapkit", "verify"], cwd=repo, expect=3))

    assert "rust was cc-only and is now measured by its lcov lane(s)" in refusal, box.transcript.text()
    assert refusal.count("ratchet seed --scope rust") == 1, box.transcript.text()


# --- m1-readers-05: a Cobertura lane over a C++ CMake repo --------------------------------------

COBERTURA_ROW = "m1-readers-05"
COBERTURA = Path(__file__).resolve().parents[1] / "fixtures" / "coverage" / "cobertura"
CPP_SOURCES = ("CMakeLists.txt", "src/shapes.cpp", "src/shapes.h", "tests/test_shapes.cpp")
COBERTURA_USE_CASES = "coverage, cobertura lane, list_worklist, get_next_item"
CPP_SCOPE = '[crapkit]\ntarget = {target}\n\n[[scope]]\nname = "cpp"\npaths = ["src"]\nlanguages = ["cpp"]\n{optional}\n'
CPP_LANE = ('[exclude]\nglobs = ["make_report.py", "tests/**"]\n\n'
            '[[lane]]\nname = "cpp"\ncommand = "python make_report.py"\n'
            'artifact = ".crapkit/cov/cpp.xml"\nparser = "cobertura"\nscopes = ["cpp"]\n')
# grade's ccn is 7: under a ceiling of 8 it owes tests, not a split, so its
# remedy is add-tests; under 5 the cc-only seed marks it.
CPP_MEASURED = CPP_SCOPE.format(target=8, optional="") + CPP_LANE
CPP_CC_ONLY_5 = CPP_SCOPE.format(target=5, optional="coverage_optional = true\n")
CPP_MEASURED_5 = CPP_SCOPE.format(target=5, optional="") + CPP_LANE
# The lane's command: the committed gcovr report copied to the artifact path.
MAKE_REPORT = ("from pathlib import Path\n"
               "Path('.crapkit/cov').mkdir(parents=True, exist_ok=True)\n"
               "Path('.crapkit/cov/cpp.xml').write_bytes(Path('report.xml').read_bytes())\n")


def _report(source: str) -> str:
    """The report gcovr 7.2 wrote through init's stanza, its `.` source respelled."""
    recorded = (COBERTURA / "gcovr-7.2-stanza.xml").read_text(encoding="utf-8")
    return recorded.replace("<source>.</source>", f"<source>{source}</source>")


def _cpp_repo(box, config: str) -> Path:
    """The CMake fixture repo, its committed gcovr report and `config`, in a git repo."""
    repo = box.root / "repo"
    files = {rel: (COBERTURA / "cmake-repo" / rel).read_text(encoding="utf-8") for rel in CPP_SOURCES}
    files.update({"report.xml": _report("."), "make_report.py": MAKE_REPORT, ".gitignore": ".crapkit/\n"})
    state.write(repo, files)
    _configure(repo, config)
    box.run(["git", "init", "-q", "-b", "main"], cwd=repo, expect=0)
    profiles.commit(box, repo, "a C++ repo")
    return repo


@pytest.mark.parametrize("key", _harness_cells(
    "lin-cobertura", "fresh: README pip start; a C++ CMake repo's cobertura lane (gcovr 7.2 report) "
                     "measures it, and get_next_item and list_worklist show cov 0 and add-tests on grade",
    row=COBERTURA_ROW, use_cases=COBERTURA_USE_CASES))
def test_cobertura_lane_fresh(box, templates, key):
    profiles.session_crapkit(box, templates)
    repo = _cpp_repo(box, CPP_MEASURED)
    _in_the_harness_shell(box, key)
    assert_the_agent_gets_cov_and_add_tests(box, repo, "src/shapes.cpp", "grade")


@pytest.mark.parametrize("key", _harness_cells(
    "lin-up-cobertura", "upgrade from N-1 by the guide's pip row: N-1 scores the C++ repo cc-only, the "
                        "config gains a cobertura lane, and get_next_item and list_worklist show cov 0 "
                        "and add-tests", row=COBERTURA_ROW, use_cases=COBERTURA_USE_CASES))
def test_cobertura_lane_upgrade(box, candidate, record_property, key):
    n1 = wheels.n_minus_1()
    record_property("n_minus_1", n1)
    state.pip_venv(box, "3.12")
    state.pip_install(box, f"crapkit=={n1}")
    repo = _cpp_repo(box, CPP_SCOPE.format(target=8, optional="coverage_optional = true\n"))
    box.run(["crapkit", "coverage"], cwd=repo, expect=0)
    state.upgrade_to(box, repo, candidate, state.upgrade_line(PIP))
    _configure(repo, CPP_MEASURED)
    profiles.commit(box, repo, "the cpp scope gains a cobertura lane")
    _in_the_harness_shell(box, key)
    assert_the_agent_gets_cov_and_add_tests(box, repo, "src/shapes.cpp", "grade")


@cell("lin-up-0.8.1-cc-only-cpp", channel="pip venv", harness="none",
      scenario="upgrade from 0.8.1 by the guide's pip row: a seeded cc-only C++ scope verifies with no "
               "conflict; once the config adds a cobertura lane, verify names the flip once, exit 3",
      use_cases="upgrade guide, ratchet lifecycle, cobertura lane", os="linux", image="core",
      cadence="nightly", packet=COBERTURA_ROW)
def test_lin_up_0_8_1_cc_only_cpp(box, candidate):
    state.pip_venv(box, "3.12")
    state.pip_install(box, f"crapkit=={OLD}")
    repo = _cpp_repo(box, CPP_CC_ONLY_5)
    for step in (["coverage"], ["ratchet", "seed"]):
        box.run(["crapkit", *step], cwd=repo, expect=0)
    state.commit(box, repo, "seeded cc-only under 0.8.1")

    state.upgrade_to(box, repo, candidate, state.upgrade_line(PIP))
    box.run(["crapkit", "coverage"], cwd=repo, expect=0)
    state.verify(box, repo)

    _configure(repo, CPP_MEASURED_5)
    state.commit(box, repo, "the cpp scope gains a cobertura lane")
    box.run(["crapkit", "coverage"], cwd=repo, expect=0)
    refusal = output(box.run(["crapkit", "verify"], cwd=repo, expect=3))

    assert "cpp was cc-only and is now measured by its cobertura lane(s)" in refusal, box.transcript.text()
    assert refusal.count("ratchet seed --scope cpp") == 1, box.transcript.text()


def _worklist_cov(box, repo: Path) -> dict:
    """crapkit coverage exits 0; {handle: cov} of worklist's active C++ rows."""
    box.run(["crapkit", "coverage"], cwd=repo, expect=0)
    ranked = json.loads(box.run(["crapkit", "worklist", "--json"], cwd=repo, expect=0).stdout)
    return {row["handle"]: row["cov"] for row in ranked["active"] if row["path"] == "src/shapes.cpp"}


@cell("win-cobertura-absolute-source", channel="pip venv", harness="none",
      scenario="fresh: a gcovr report whose <source> is the checkout's absolute Windows path, once in a "
               "lower-case drive spelling and once through a junction; coverage exits 0 and worklist "
               "shows cov for the C++ functions",
      use_cases="coverage, cobertura lane, worklist", os="windows", image=None, cadence="nightly",
      packet=COBERTURA_ROW)
def test_win_cobertura_absolute_source(box, templates):
    profiles.session_crapkit(box, templates)
    repo = _cpp_repo(box, CPP_MEASURED)
    link = box.root / "checkout-link"
    box.run(["cmd", "/c", "mklink", "/J", str(link), str(repo)], expect=0)
    spelled = str(repo)
    for source in (spelled[0].lower() + spelled[1:], str(link)):
        state.write(repo, {"report.xml": _report(source)})
        profiles.commit(box, repo, f"the report's source is {source}")

        assert _worklist_cov(box, repo) == {"grade": 0.0}, box.transcript.text()


# --- m1-readers-06: a JaCoCo lane over a Java repo -----------------------------------------------

JACOCO_ROW = "m1-readers-06"
JACOCO = Path(__file__).resolve().parents[1] / "fixtures" / "coverage" / "jacoco"
JAVA_SOURCES = ("build.gradle", "pom.xml", "src/main/java/Greeter.java",
                "src/main/java/com/acme/Shapes.java", "src/test/java/com/acme/ShapesTest.java")
JACOCO_USE_CASES = "coverage, jacoco lane, list_worklist, get_next_item"
JAVA_SCOPE = ('[crapkit]\ntarget = {target}\n\n[[scope]]\nname = "java"\npaths = ["src/main/java"]\n'
              'languages = ["java"]\n{optional}\n')
JAVA_LANE = ('[exclude]\nglobs = ["make_report.py", "src/test/**"]\n\n'
             '[[lane]]\nname = "java-gradle"\ncommand = "python make_report.py"\n'
             'artifact = "build/reports/jacoco/test/jacocoTestReport.xml"\nparser = "jacoco"\n'
             'path_prefix = "src/main/java"\nscopes = ["java"]\n')
# grade's ccn is 8: under a ceiling of 8 it owes tests, not a split, so its
# remedy is add-tests; under 5 the cc-only seed marks it.
JAVA_MEASURED = JAVA_SCOPE.format(target=8, optional="") + JAVA_LANE
JAVA_CC_ONLY_5 = JAVA_SCOPE.format(target=5, optional="coverage_optional = true\n")
JAVA_MEASURED_5 = JAVA_SCOPE.format(target=5, optional="") + JAVA_LANE
# The lane's command: the committed Gradle report copied to the artifact path.
MAKE_JACOCO = ("from pathlib import Path\n"
               "out = Path('build/reports/jacoco/test')\n"
               "out.mkdir(parents=True, exist_ok=True)\n"
               "(out / 'jacocoTestReport.xml').write_bytes(Path('report.xml').read_bytes())\n")
JAVA_SHAPES = "src/main/java/com/acme/Shapes.java"


def _java_repo(box, config: str) -> Path:
    """The Java fixture repo, its committed Gradle JaCoCo report and `config`, in a git repo."""
    repo = box.root / "repo"
    files = {rel: (JACOCO / "java-repo" / rel).read_text(encoding="utf-8") for rel in JAVA_SOURCES}
    files.update({"report.xml": (JACOCO / "gradle-8.10.2.xml").read_text(encoding="utf-8"),
                  "make_report.py": MAKE_JACOCO, ".gitignore": "build/\n.crapkit/\n"})
    state.write(repo, files)
    _configure(repo, config)
    box.run(["git", "init", "-q", "-b", "main"], cwd=repo, expect=0)
    profiles.commit(box, repo, "a Java repo")
    return repo


@pytest.mark.parametrize("key", _harness_cells(
    "lin-jacoco", "fresh: README pip start; a Java repo's jacoco lane (a Gradle 8.10.2 JaCoCo report) "
                  "measures it, and get_next_item and list_worklist show cov 0 and add-tests on grade",
    row=JACOCO_ROW, use_cases=JACOCO_USE_CASES))
def test_jacoco_lane_fresh(box, templates, key):
    profiles.session_crapkit(box, templates)
    repo = _java_repo(box, JAVA_MEASURED)
    _in_the_harness_shell(box, key)
    assert_the_agent_gets_cov_and_add_tests(box, repo, JAVA_SHAPES, "Shapes::grade")


@pytest.mark.parametrize("key", _harness_cells(
    "lin-up-jacoco", "upgrade from N-1 by the guide's pip row: N-1 scores the Java repo cc-only, the "
                     "config gains a jacoco lane, and get_next_item and list_worklist show cov 0 "
                     "and add-tests", row=JACOCO_ROW, use_cases=JACOCO_USE_CASES))
def test_jacoco_lane_upgrade(box, candidate, record_property, key):
    n1 = wheels.n_minus_1()
    record_property("n_minus_1", n1)
    state.pip_venv(box, "3.12")
    state.pip_install(box, f"crapkit=={n1}")
    repo = _java_repo(box, JAVA_SCOPE.format(target=8, optional="coverage_optional = true\n"))
    box.run(["crapkit", "coverage"], cwd=repo, expect=0)
    state.upgrade_to(box, repo, candidate, state.upgrade_line(PIP))
    _configure(repo, JAVA_MEASURED)
    profiles.commit(box, repo, "the java scope gains a jacoco lane")
    _in_the_harness_shell(box, key)
    assert_the_agent_gets_cov_and_add_tests(box, repo, JAVA_SHAPES, "Shapes::grade")


@cell("lin-up-0.8.1-cc-only-java", channel="pip venv", harness="none",
      scenario="upgrade from 0.8.1 by the guide's pip row: a seeded cc-only Java scope verifies with no "
               "conflict; once the config adds a jacoco lane, verify names the flip once, exit 3",
      use_cases="upgrade guide, ratchet lifecycle, jacoco lane", os="linux", image="core",
      cadence="nightly", packet=JACOCO_ROW)
def test_lin_up_0_8_1_cc_only_java(box, candidate):
    state.pip_venv(box, "3.12")
    state.pip_install(box, f"crapkit=={OLD}")
    repo = _java_repo(box, JAVA_CC_ONLY_5)
    for step in (["coverage"], ["ratchet", "seed"]):
        box.run(["crapkit", *step], cwd=repo, expect=0)
    state.commit(box, repo, "seeded cc-only under 0.8.1")

    state.upgrade_to(box, repo, candidate, state.upgrade_line(PIP))
    box.run(["crapkit", "coverage"], cwd=repo, expect=0)
    state.verify(box, repo)

    _configure(repo, JAVA_MEASURED_5)
    state.commit(box, repo, "the java scope gains a jacoco lane")
    box.run(["crapkit", "coverage"], cwd=repo, expect=0)
    refusal = output(box.run(["crapkit", "verify"], cwd=repo, expect=3))

    assert "java was cc-only and is now measured by its jacoco lane(s)" in refusal, box.transcript.text()
    assert refusal.count("ratchet seed --scope java") == 1, box.transcript.text()


# --- m1-readers-07: a coverprofile lane over a Go module ---------------------------------------

GO_ROW = "m1-readers-07"
COVERPROFILE = Path(__file__).resolve().parents[1] / "fixtures" / "coverage" / "coverprofile"
GO_SOURCES = ("go.mod", "shapes.go", "shapes_test.go", "internal/calc/calc.go",
              "internal/calc/calc_test.go")
GO_USE_CASES = "coverage, coverprofile lane, list_worklist, get_next_item"
GO_SCOPE = ('[crapkit]\ntarget = {target}\n\n[exclude]\nglobs = ["make_profile.py", "**/*_test.go"]\n\n'
            '[[scope]]\nname = "cmd"\npaths = ["."]\nlanguages = ["go"]\n{optional}\n')
GO_LANE = ('[[lane]]\nname = "go"\ncommand = "python make_profile.py"\n'
           'artifact = ".crapkit/cov/go.out"\nparser = "coverprofile"\nscopes = ["cmd"]\n')
# Unused (ccn 2) and Mul (ccn 3) run in no test: under a ceiling of 4 they owe
# tests, not a split, so their remedy is add-tests; under 2 the cc-only seed
# marks Classify, SumPositive and Mul at their ccn.
GO_MEASURED = GO_SCOPE.format(target=4, optional="") + GO_LANE
GO_CC_ONLY_2 = GO_SCOPE.format(target=2, optional="coverage_optional = true\n")
GO_MEASURED_2 = GO_SCOPE.format(target=2, optional="") + GO_LANE
# The lane's command: the committed Go 1.26.8 profile copied to the artifact path.
MAKE_PROFILE = ("from pathlib import Path\n"
                "Path('.crapkit/cov').mkdir(parents=True, exist_ok=True)\n"
                "Path('.crapkit/cov/go.out').write_bytes(Path('profile.out').read_bytes())\n")


def _go_repo(box, config: str) -> Path:
    """The Go fixture module, its committed profile and `config`, in a git repo."""
    repo = box.root / "repo"
    files = {rel: (COVERPROFILE / "go-repo" / rel).read_text(encoding="utf-8")
             for rel in GO_SOURCES}
    files.update({"profile.out": (COVERPROFILE / "go-1.26.8-set.out").read_text(encoding="utf-8"),
                  "make_profile.py": MAKE_PROFILE, ".gitignore": ".crapkit/\n"})
    (repo / "internal" / "calc").mkdir(parents=True)
    state.write(repo, files)
    _configure(repo, config)
    box.run(["git", "init", "-q", "-b", "main"], cwd=repo, expect=0)
    profiles.commit(box, repo, "a Go module")
    return repo


@pytest.mark.parametrize("key", _harness_cells(
    "lin-coverprofile", "fresh: README pip start; a Go module's coverprofile lane (a Go 1.26.8 "
                        "profile) measures it, and get_next_item and list_worklist show cov 0 and "
                        "add-tests on Mul", row=GO_ROW, use_cases=GO_USE_CASES))
def test_coverprofile_lane_fresh(box, templates, key):
    profiles.session_crapkit(box, templates)
    repo = _go_repo(box, GO_MEASURED)
    _in_the_harness_shell(box, key)
    assert_the_agent_gets_cov_and_add_tests(box, repo, "internal/calc/calc.go", "Mul")


@pytest.mark.parametrize("key", _harness_cells(
    "lin-up-coverprofile", "upgrade from N-1 by the guide's pip row: N-1 scores the Go module "
                           "cc-only, the config gains a coverprofile lane, and get_next_item and "
                           "list_worklist show cov 0 and add-tests", row=GO_ROW,
    use_cases=GO_USE_CASES))
def test_coverprofile_lane_upgrade(box, candidate, record_property, key):
    n1 = wheels.n_minus_1()
    record_property("n_minus_1", n1)
    state.pip_venv(box, "3.12")
    state.pip_install(box, f"crapkit=={n1}")
    repo = _go_repo(box, GO_SCOPE.format(target=4, optional="coverage_optional = true\n"))
    box.run(["crapkit", "coverage"], cwd=repo, expect=0)
    state.upgrade_to(box, repo, candidate, state.upgrade_line(PIP))
    _configure(repo, GO_MEASURED)
    profiles.commit(box, repo, "the cmd scope gains a coverprofile lane")
    _in_the_harness_shell(box, key)
    assert_the_agent_gets_cov_and_add_tests(box, repo, "internal/calc/calc.go", "Mul")


@cell("lin-up-0.8.1-cc-only-go", channel="pip venv", harness="none",
      scenario="upgrade from 0.8.1 by the guide's pip row: a seeded cc-only Go scope verifies with no "
               "conflict; once the config adds a coverprofile lane, verify names the flip once, exit 3, "
               "and `ratchet seed --scope cmd` clears it",
      use_cases="upgrade guide, ratchet lifecycle, coverprofile lane", os="linux", image="core",
      cadence="nightly", packet=GO_ROW)
def test_lin_up_0_8_1_cc_only_go(box, candidate):
    state.pip_venv(box, "3.12")
    state.pip_install(box, f"crapkit=={OLD}")
    repo = _go_repo(box, GO_CC_ONLY_2)
    for step in (["coverage"], ["ratchet", "seed"]):
        box.run(["crapkit", *step], cwd=repo, expect=0)
    state.commit(box, repo, "seeded cc-only under 0.8.1")

    state.upgrade_to(box, repo, candidate, state.upgrade_line(PIP))
    box.run(["crapkit", "coverage"], cwd=repo, expect=0)
    state.verify(box, repo)

    _configure(repo, GO_MEASURED_2)
    state.commit(box, repo, "the cmd scope gains a coverprofile lane")
    box.run(["crapkit", "coverage"], cwd=repo, expect=0)
    refusal = output(box.run(["crapkit", "verify"], cwd=repo, expect=3))

    assert "cmd was cc-only and is now measured by its coverprofile lane(s)" in refusal, box.transcript.text()
    assert refusal.count("ratchet seed --scope cmd") == 1, box.transcript.text()
    box.run(["crapkit", "ratchet", "seed", "--scope", "cmd"], cwd=repo, expect=0)
    state.verify(box, repo)


# --- m1-readers-09: the README's 60-second start on a polyglot repo -------------------------------

POLYGLOT_ROW = "m1-readers-09"
POLYGLOT_USE_CASES = "60-second start, init, doctor, coverage, worklist, ratchet seed, verify, check_config"
# Beside py-pytest's suite: a Go module, a Gradle project and a Cargo workspace,
# each marked at the repo root, so init leaves each one's lane commented.
POLYGLOT = {
    "go.mod": "module example.com/polyglot\n\ngo 1.26\n",
    "go/sign.go": ("package sign\n\nfunc Sign(n int) int {\n\tif n > 0 {\n\t\treturn 1\n\t}\n"
                   "\tif n < 0 {\n\t\treturn -1\n\t}\n\treturn 0\n}\n"),
    "build.gradle": "plugins {\n    id 'java'\n    id 'jacoco'\n}\n\nsourceSets.main.java.srcDirs = ['java']\n",
    "java/Sign.java": ("public class Sign {\n    public static int sign(int n) {\n        if (n > 0) {\n"
                       "            return 1;\n        }\n        return n < 0 ? -1 : 0;\n    }\n}\n"),
    "Cargo.toml": '[workspace]\nmembers = ["rust"]\n',
    "rust/Cargo.toml": '[package]\nname = "sign"\nversion = "0.1.0"\nedition = "2021"\n',
    "rust/src/lib.rs": ("pub fn sign(n: i32) -> i32 {\n    if n > 0 {\n        return 1;\n    }\n"
                        "    if n < 0 {\n        return -1;\n    }\n    0\n}\n"),
}
# The start on that repo, recorded with this checkout's crapkit: `...` stands for
# lines that name the machine, <sha> for a commit id and <n> for a run number.
POLYGLOT_TRANSCRIPT = """\
$ crapkit init
wrote crapkit.toml with 4 scope(s): calc, go, java, rust
detected 1 lane(s) from this repo's own files: py - next: run `crapkit coverage`
added to .gitignore: .crapkit/, .coverage
added to .gitattributes: crapkit-reasons.tsv merge=union
$ crapkit doctor
...
ok   scope 'calc': 2 files
ok   scope 'go': 1 file
ok   scope 'java': 1 file
ok   scope 'rust': 1 file
ok   every tracked source file belongs to a scope
ok   1 lane(s) declared
...
note scope 'go' is cc-only, and a reader can measure go through parser = "coverprofile" from go test; \
adding that lane and deleting coverage_optional measures it \
(docs/upgrading.md#turning-a-cc-only-scope-into-a-measured-one)
note scope 'java' is cc-only, and a reader can measure java through parser = "jacoco" from gradle; \
adding that lane and deleting coverage_optional measures it \
(docs/upgrading.md#turning-a-cc-only-scope-into-a-measured-one)
note scope 'rust' is cc-only, and a reader can measure rust through parser = "lcov" from cargo llvm-cov; \
adding that lane and deleting coverage_optional measures it \
(docs/upgrading.md#turning-a-cc-only-scope-into-a-measured-one)
ok   lizard 1.24.0
...
$ crapkit coverage
...
-> next: crapkit worklist
$ crapkit worklist
...
-> next: crapkit ratchet seed
$ crapkit ratchet seed
crapkit-ratchet.tsv: added 1, tightened 0 - 1 mark(s) vs run <n> (<sha>)
-> next: commit crapkit-ratchet.tsv, then run `crapkit verify`
$ git add crapkit.toml crapkit-ratchet.tsv .gitignore .gitattributes
$ git commit -m "adopt crapkit"
$ crapkit verify
verify OK @ <sha> vs baseline <sha> (4 changed files)
  changed files: .gitattributes, .gitignore, crapkit-ratchet.tsv and 1 more
"""
# What init wrote: the live pytest lane, then the commented rust, gradle and go lanes.
POLYGLOT_LANES = ('parser = "coveragepy"\nscopes = ["calc"]\n',
                  '# parser = "lcov"\n# scopes = ["rust"]\n',
                  '# parser = "jacoco"\n# path_prefix = "src/main/java"\n# scopes = ["java"]\n',
                  '# parser = "coverprofile"\n# scopes = ["go"]\n')


def _transcript_lines() -> list[re.Pattern]:
    """Each printed line of POLYGLOT_TRANSCRIPT as a pattern; commands and elisions drop out."""
    kept = [line for line in POLYGLOT_TRANSCRIPT.splitlines() if not line.startswith(("$ ", "..."))]
    return [re.compile(re.escape(line).replace("<sha>", "[0-9a-f]{11}").replace("<n>", r"\d+"))
            for line in kept]


def _polyglot_repo(box, templates) -> Path:
    repo = repos.checkout(box, "py-pytest", cache=templates)
    (repo / "go").mkdir()
    (repo / "java").mkdir()
    (repo / "rust" / "src").mkdir(parents=True)
    state.write(repo, POLYGLOT)
    profiles.commit(box, repo, "a Go module, a Gradle project and a Cargo crate beside the suite")
    return repo


def _printed(steps: dict) -> str:
    """Every line the start printed, each step's output in order."""
    return "\n".join(installers.said(step) for step in steps.values())


@pytest.mark.parametrize("key", _harness_cells(
    "lin-polyglot", "fresh: README 60-second start verbatim on a polyglot repo (pytest, go.mod, Gradle, "
                    "Cargo.toml): init writes the live pytest lane and commented go, gradle and rust lanes, "
                    "doctor notes the three cc-only scopes, every step exits 0, and check_config reports no "
                    "problem", row=POLYGLOT_ROW, use_cases=POLYGLOT_USE_CASES))
def test_the_readme_start_on_a_polyglot_repo(box, templates, key):
    profiles.session_crapkit(box, templates)
    repo = _polyglot_repo(box, templates)
    _in_the_harness_shell(box, key)
    printed = _printed(installers.readme_start(box, repo))
    with McpClient.in_box(box, ["crapkit", "mcp"], cwd=repo) as client:
        client.initialize()
        checked = client.call("check_config", {})

    lines = printed.splitlines()
    missing = [wanted.pattern for wanted in _transcript_lines()
               if not any(wanted.fullmatch(line) for line in lines)]
    assert missing == [], box.transcript.text()
    config = (repo / "crapkit.toml").read_text(encoding="utf-8")
    assert [lane for lane in POLYGLOT_LANES if lane not in config] == [], config
    assert not checked["isError"], checked
    assert json.loads(checked["content"][0]["text"])["problems"] == [], checked
