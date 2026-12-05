"""A new user's first hour: install crapkit the way the README says, then walk
the 60-second start and the two quickstarts on a repo of that shape.

Every command comes from the fence that prints it. Each step asserts its exit
code and the line the user acts on next: the pytest-cov hint init prints, the
container guard's refusal and the docs/lanes.md#containers rule that answers
it, the provider FAIL doctor gives a vitest repo and the install line it
prints, the verdict verify prints. A quickstart's printed lines are held to the
page's transcript by shape: numbers and commit ids vary, the words may not.
"""
from __future__ import annotations

import json
import os
import platform
import re
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from kit import docsnip, installers, repos, wheels
from kit.cells import cell
from kit.installers import README, Expect, readme_start, said, shape

PACKET = "deploy-channels"
WINDOWS = os.name == "nt"


# --- the 60-second start -------------------------------------------------------------

def pip_start(box, templates, candidate, python: str) -> dict[str, object]:
    install = installers.pip_venv(box, python)
    assert candidate.version in install.run(box, box.root, "--version").stdout
    repo = repos.checkout(box, "py-pytest", cache=templates)
    return readme_start(box, repo)


@cell("lin-pip-start-py311", channel="pip venv (wheelhouse + candidate)", harness="none (sh + git)",
      scenario="fresh: README 60-second start verbatim; container refusal at coverage, then docs/lanes.md#containers "
               "fix; worklist; seed", use_cases="60-second start, init, doctor, coverage, worklist, ratchet seed",
      os="linux", image="core", cadence="push")
def test_the_readme_start_on_311_meets_the_container_guard_and_its_documented_rule(box, templates, candidate):
    assert installers.in_container(), "a container cell: the guard is its scenario"
    pip_start(box, templates, candidate, "3.11")

    assert "container_ok = true" in (box.root / "py-pytest" / "crapkit.toml").read_text(encoding="utf-8")


@cell("lin-pip-start-py311", channel="pip venv", harness="none (sh + git)",
      scenario="fresh: doctor names the container guard before coverage refuses", use_cases="doctor",
      os="linux", image="core", cadence="push")
def test_doctor_warns_about_the_container_guard_before_coverage_refuses(box, templates, candidate):
    installers.pip_extra(box, "3.11")
    repo = repos.checkout(box, "py-pytest", cache=templates)
    box.run(["crapkit", "init"], cwd=repo, expect=0)
    doctor = box.run(["crapkit", "doctor"], cwd=repo, expect=0)
    box.run(["crapkit", "coverage"], cwd=repo, expect=5)

    assert [line for line in doctor.stdout.splitlines() if line.startswith("WARN") and "container_ok" in line]


@cell("lin-pip-start-py314", channel="pip venv", harness="none", scenario="fresh: same start on CPython 3.14",
      use_cases="60-second start", os="linux", image="core", cadence="push")
def test_the_readme_start_runs_on_314(box, templates, candidate):
    steps = pip_start(box, templates, candidate, "3.14")

    assert "3.14" in box.run(["python", "--version"], expect=0).stdout
    assert steps


@cell("lin-native-start", channel="pip venv", harness="none (bare runner)",
      scenario="fresh: lin-pip-start-py311 and Route 1 on a bare runner, no container_ok",
      use_cases="60-second start, commit gate", os="linux", image=None, cadence="push")
def test_the_readme_start_and_route_1_on_a_bare_runner(box, templates, candidate):
    if installers.in_container():
        pytest.skip("a bare-runner cell: `run.py --native` on ubuntu-24.04 runs it (deploy-linux-native)")
    pip_start(box, templates, candidate, "3.11")
    repo = box.root / "py-pytest"
    route_1(box, repo)

    assert "container_ok" not in (repo / "crapkit.toml").read_text(encoding="utf-8")


@cell("win-pip-start", channel="pip venv", harness="none (cmd.exe, PortableGit)",
      scenario="fresh: start verbatim, no container_ok, cp1252 console", use_cases="60-second start",
      os="windows", image=None, cadence="push")
def test_the_readme_start_on_windows_needs_no_container_rule(box, templates, candidate):
    steps = pip_start(box, templates, candidate, "3.12")

    assert "container_ok" not in (box.root / "py-pytest" / "crapkit.toml").read_text(encoding="utf-8")
    assert all(line in steps for line in ("crapkit init", "crapkit coverage", "crapkit ratchet seed"))


# --- the Python quickstart -------------------------------------------------------------

PY_QUICK = "Quickstart: Python"
GRADE_FIXED = '''def _top(score, late):
    return "A" if score > 90 and not late else None


def _high(score, attempts):
    if score <= 80:
        return None
    return "B" if attempts < 3 else "C"


def _low(attempts, late, bonus):
    if bonus:
        return "C"
    return "F" if late and attempts > 2 else "D"


def grade(score, attempts, late, bonus):
    return _top(score, late) or _high(score, attempts) or _low(attempts, late, bonus)


def curve(scores, floor):
    return [max(score, floor) for score in scores]
'''
GRADE_TABLE = '''

import pytest


@pytest.mark.parametrize("args, letter", [
    ((95, 1, True, False), "B"), ((85, 5, False, False), "C"), ((50, 1, False, True), "C"),
    ((50, 3, True, False), "F"), ((50, 1, False, False), "D")])
def test_every_band(args, letter):
    assert grade(*args) == letter
'''


def quickstart_repo(box, templates) -> Path:
    """py-pytest cut to the quickstart's shape: calc/grade.py, tests/test_grade.py
    and a pyproject.toml naming no testpaths, nothing else, so init prints the
    page's own lines and writes the page's own crapkit.toml."""
    repo = repos.checkout(box, "py-pytest", cache=templates)
    pyproject = repo / "pyproject.toml"
    pyproject.write_text(pyproject.read_text(encoding="utf-8").replace('testpaths = ["tests"]\n', ""),
                         encoding="utf-8")
    box.run(["git", "rm", "-q", "calc/__init__.py", ".gitignore"], cwd=repo, expect=0)
    box.run(["git", "commit", "-q", "-m", "the quickstart's shape"], cwd=repo, env=box.commit_env(), expect=0)
    return repo


def _doc_step(heading: str, *, index: int = 0) -> tuple[str, str]:
    """The first (command, output) pair of the transcript fence in a step."""
    return docsnip.outputs(installers.section_fences(README, heading, index)[0])[0]


def _row(line: str) -> str:
    """A printed line by shape, a row cut after its `path:line`: the page's repo
    names its function classify, the fixture's is grade."""
    return re.sub(r"(\.(py|ts|js):<n>) .*$", r"\1", shape(line))


ROW = re.compile(r"\.(py|ts|js):<n>$")


def _held_to_the_page(step, printed: str) -> None:
    """Each line the page prints under a command, by shape, in what the command
    printed. A table row names a function the page's repo has and the fixture
    may not, so rows count only as present: the page prints some, so must we."""
    mine = {_row(line) for line in said(step).splitlines()}
    wanted = [_row(line) for line in printed.splitlines() if line.strip()]
    assert _missing(wanted, mine) == [], said(step)
    assert _has_row(mine) or not _has_row(wanted), said(step)


def _missing(wanted: list[str], mine: set[str]) -> list[str]:
    """Lines the page prints that the command did not, table rows aside."""
    return [line for line in wanted if line not in mine and not ROW.search(line)]


def _has_row(lines) -> bool:
    return any(ROW.search(line) for line in lines)


def _doctor_lines(text: str) -> list[str]:
    """doctor's lines without the machine's own: worker counts, the lane's interpreter and versions."""
    return [re.sub(r"-> \S+ \(.*\)$", "-> <python> (<versions>)", line) for line in text.splitlines()
            if line.strip() and not line.startswith("resources:")]


def _run_step(box, repo, heading: str, *, index: int = 0) -> list:
    """Every command of a step's transcript fence, each held to the lines printed under it."""
    steps = []
    for command, printed in docsnip.outputs(installers.section_fences(README, heading, index)[0]):
        steps.append(box.script(command, cwd=repo, expect=0, env=box.commit_env()))
        _held_to_the_page(steps[-1], printed)
    return steps


def _scaffold(box, repo) -> None:
    command, printed = _doc_step("1. Scaffold the config")
    step = box.script(command, cwd=repo, expect=0)
    assert said(step).splitlines() == printed.splitlines()
    written = (repo / "crapkit.toml").read_text(encoding="utf-8")
    assert written.strip() == installers.section_fences(README, "1. Scaffold the config")[1].text.strip()


def _doctor_step(box, repo) -> None:
    command, printed = _doc_step("2. Check the config against the repo")
    step = box.script(command, cwd=repo, expect=0)
    assert _doctor_lines(said(step)) == _doctor_lines(printed)


def _next_item(box, repo) -> dict:
    command, printed = _doc_step("4. Take the top item")
    mine, page = json.loads(said(box.script(command, cwd=repo, expect=0))), json.loads(printed)
    assert sorted(mine) == sorted(page) and sorted(mine["item"]) == sorted(page["item"])
    return mine


@cell("lin-pyextra-quickstart-py313", channel="pip [py]", harness="none",
      scenario="fresh: Python quickstart steps 1-6; printed lines match page transcripts",
      use_cases="Python quickstart, next-item, verify", os="linux", image="core", cadence="push")
def test_the_python_quickstart_prints_what_the_page_prints(box, templates):
    installers.pip_extra(box, "3.13", heading=PY_QUICK)
    repo = quickstart_repo(box, templates)
    _scaffold(box, repo)
    installers.allow_containers_here(repo)
    _doctor_step(box, repo)
    _run_step(box, repo, "3. Score the repo, and read the queue")
    item = _next_item(box, repo)
    _run_step(box, repo, "5. Seed the ratchet")
    (repo / "calc" / "grade.py").write_text(GRADE_FIXED, encoding="utf-8")
    with (repo / "tests" / "test_grade.py").open("a", encoding="utf-8") as tests:
        tests.write(GRADE_TABLE)
    installers.commit(box, repo, "grade: split into bands")
    _run_step(box, repo, "6. Fix it and verify")
    box.script(installers.inline(README, "6. Fix it and verify", "git commit -am"), cwd=repo, expect=0,
               env=box.commit_env())
    done = json.loads(said(box.run(["crapkit", "next-item"], cwd=repo, expect=0)))

    assert item["item"]["path"] == "calc/grade.py" and item["item"]["remedy"] == "decompose"
    assert done["empty"] is True
    assert "calc/grade.py" not in (repo / "crapkit-ratchet.tsv").read_text(encoding="utf-8")


# --- the TypeScript quickstart ------------------------------------------------------------

TS_FIXED = '''function top(score: number, late: boolean): string | null {
  return score > 90 && !late ? "A" : null;
}

function high(score: number, attempts: number): string | null {
  if (score <= 80) return null;
  return attempts < 3 ? "B" : "C";
}

function low(attempts: number, late: boolean, bonus: boolean): string {
  if (bonus) return "C";
  return late && attempts > 2 ? "F" : "D";
}

export function grade(score: number, attempts: number, late: boolean, bonus: boolean): string {
  return top(score, late) ?? high(score, attempts) ?? low(attempts, late, bonus);
}
'''
TS_TABLE = '''import { describe, expect, it } from "vitest";
import { grade } from "./grade";

describe("grade", () => {
  it("gives an early high score an A", () => expect(grade(95, 1, false, false)).toBe("A"));
  it.each([
    [95, 1, true, false, "B"], [85, 5, false, false, "C"], [50, 1, false, true, "C"],
    [50, 3, true, false, "F"], [50, 1, false, false, "D"],
  ])("grade(%i, %i, %s, %s) is %s", (score, attempts, late, bonus, letter) =>
    expect(grade(score, attempts, late, bonus)).toBe(letter));
});
'''
TS_LANE_SPAN = "npm run test -- --coverage"
# The page prints the vitest version its own repo ran; the fixture's may differ.
VITEST_VERSION = re.compile(r"runs vitest \d+\.\d+\.\d+")
PROVIDER_STEP = "2. Install a coverage provider"


def _version_free(lines) -> list[str]:
    return [VITEST_VERSION.sub("runs vitest <version>", line) for line in lines]


def _stream(text: str) -> list[str]:
    """One stream's lines as `said` reads them, blank lines dropped."""
    return [line for line in said(SimpleNamespace(stdout=text, stderr="")).splitlines() if line.strip()]


def _ts_scaffold(box, repo) -> str:
    """Step 1: init's lines as printed, its `note:` naming the missing provider
    on stderr and the rest on stdout, the lane the prose names, and the WARN
    doctor gives a scope with no scoped_tests template. Returns what init
    printed."""
    command, printed = docsnip.outputs(installers.section_fences(README, "1. Scaffold the config", 1)[0])[0]
    step = box.script(command, cwd=repo, expect=0)
    page = _version_free(printed.splitlines())
    assert _version_free(_stream(step.stdout)) == [line for line in page if not line.startswith("note: ")]
    assert _version_free(_stream(step.stderr)) == [line for line in page if line.startswith("note: ")]
    lane = installers.inline(README, "Quickstart: TypeScript", TS_LANE_SPAN)
    assert f'command = "{lane}"' in (repo / "crapkit.toml").read_text(encoding="utf-8")
    warn = installers.inline(README, "Quickstart: TypeScript", "scope 'src' has a lane but no")
    assert warn in said(box.run(["crapkit", "doctor"], cwd=repo, expect=1))
    return said(step)


def _fail_line(text: str) -> str:
    (line,) = [line for line in text.splitlines() if line.startswith("FAIL ")]
    return line


def _ts_provider(box, repo) -> None:
    """Step 2, past the exit-5 transcript the page shows first: doctor exits 1
    with the page's FAIL line at the fixture's vitest major; the install it
    prints runs offline as printed, under the shell this cell runs (sh, or
    cmd.exe on Windows); doctor then exits 0 and closes on the page's line, and
    nothing has written a store yet."""
    fences = installers.section_fences(README, PROVIDER_STEP)
    command, printed = docsnip.outputs(fences[1])[0]
    fail = _fail_line(said(box.script(command, cwd=repo, expect=1)))
    major = json.loads((repo / "package.json").read_text(encoding="utf-8"))["devDependencies"]["vitest"].split(".")[0]
    assert major == "5" and _version_free([fail]) == _version_free([_fail_line(printed)])
    install = fail.split(" - run ", 1)[1].split(" in ", 1)[0]
    assert install == f'npm i -D "@vitest/coverage-v8@{major}"'
    box.script(install, cwd=repo, expect=0, env={"npm_config_offline": "true"})
    assert fences[2].text.strip() == 'npm i -D "@vitest/coverage-v8@<your vitest major>"'
    command, printed = docsnip.outputs(fences[3])[0]
    clean = said(box.script(command, cwd=repo, expect=0))
    assert clean.splitlines()[-1] == printed.splitlines()[-1]
    assert not (repo / ".crapkit" / "crap.sqlite").exists()


def _ts_fix(box, repo) -> None:
    """Steps 5 and 6: the split passes rescore --gate, the table tests pass vitest."""
    (repo / "src" / "grade.ts").write_text(TS_FIXED, encoding="utf-8")
    _run_step(box, repo, "5. Fix it")
    (repo / "src" / "grade.test.ts").write_text(TS_TABLE, encoding="utf-8")
    _run_step(box, repo, "6. Cover the new pieces")


def ts_quickstart(box, templates) -> tuple[Path, list[str]]:
    """The TypeScript quickstart from step 1 to step 7 on a vitest-only repo
    whose node_modules the user already installed. Step 7 opens with the fix
    and its tests committed, so its coverage run measures the commit. Returns
    the repo, and what init and step 3's commands printed, in order."""
    repo = repos.checkout(box, "ts-vitest-only", cache=templates)
    box.run(["npm", "ci", "--offline", "--ignore-scripts", "--no-audit", "--no-fund"], cwd=repo, expect=0)
    printed = [_ts_scaffold(box, repo)]
    _ts_provider(box, repo)
    printed += [said(step) for step in _run_step(box, repo, "3. Score the repo")]
    _run_step(box, repo, "4. Seed the ratchet and commit")
    _ts_fix(box, repo)
    installers.commit(box, repo, "grade: split into pieces", "src/grade.ts", "src/grade.test.ts")
    _run_step(box, repo, "7. Verify")
    return repo, printed


@cell("lin-uvtool-ts-quickstart", channel="uv tool", harness="none (sh + node)",
      scenario="fresh: vitest-only repo; init notes and doctor FAILs the missing provider at major 5; the printed "
               "npm i -D line, offline; doctor exits 0; coverage, rescore --gate, verify", use_cases="TypeScript quickstart, istanbul coverage",
      os="linux", image="core", cadence="push")
def test_the_typescript_quickstart_from_a_uv_tool_install(box, templates, candidate):
    install = installers.uv_tool(box)
    repo, _ = ts_quickstart(box, templates)

    assert candidate.version in install.run(box, repo, "--version").stdout
    assert "src/grade.ts" not in (repo / "crapkit-ratchet.tsv").read_text(encoding="utf-8")


@cell("win-ts-quickstart", channel="uv tool", harness="node via cmd.exe", scenario="fresh: TS quickstart on Windows",
      use_cases="TypeScript quickstart", os="windows", image=None, cadence="nightly")
def test_the_typescript_quickstart_on_windows(box, templates, candidate):
    """uv copies crapkit.exe into its bin dir on Windows instead of linking it,
    and 0.8.1 took the copy for another install's: init told the reader to run
    `.../Scripts/python.exe -m crapkit coverage`, and coverage printed the same
    form for worklist. The copy starts this install's interpreter, so the next
    steps name the console script."""
    install = installers.uv_tool(box)
    repo, printed = ts_quickstart(box, templates)

    assert install.launcher.suffix == ".exe"
    assert "next: run `crapkit coverage`" in printed[0], printed[0]
    assert "-> next: crapkit worklist" in printed[1].splitlines(), printed[1]
    assert "src/grade.ts" not in (repo / "crapkit-ratchet.tsv").read_text(encoding="utf-8")


# --- a provider built for another vitest major ----------------------------------------

def _fixture_pin(box, name: str) -> str:
    """The exact version npm-fixtures pins `name` at; an alias's spec
    (npm:@vitest/coverage-v8@4.1.0) gives the version after its last @."""
    package = json.loads((Path(box.toolchain["npm_fixtures"]) / "package.json").read_text(encoding="utf-8"))
    return package["devDependencies"][name].rsplit("@", 1)[-1]


@cell("lin-ts-provider-mismatch", channel="pip venv", harness="none (sh + node)",
      scenario="fresh: vitest-only repo with a @vitest/coverage-v8 one major behind, installed offline past "
               "ERESOLVE with --legacy-peer-deps; doctor WARNs with the install line at vitest's major and exits 0; "
               "what coverage then does is recorded", use_cases="TypeScript quickstart, istanbul coverage",
      os="linux", image="core", cadence="push")
def test_a_provider_from_another_vitest_major_is_a_doctor_warn(box, templates, candidate, record_property):
    """npm refuses the pair with ERESOLVE; a user who forces past it, or who
    upgrades vitest and leaves the provider behind, gets doctor's WARN and the
    line that installs the provider at vitest's major, and doctor still exits 0."""
    installers.pip_venv(box, "3.12")
    vitest, provider = _fixture_pin(box, "vitest"), _fixture_pin(box, "coverage-v8-4")
    repo = repos.checkout(box, "ts-vitest-only", cache=templates)
    box.run(["npm", "ci", "--offline", "--ignore-scripts", "--no-audit", "--no-fund"], cwd=repo, expect=0)
    box.run(["npm", "i", "-D", "--offline", "--legacy-peer-deps", "--ignore-scripts", "--no-audit", "--no-fund",
             f"@vitest/coverage-v8@{provider}"], cwd=repo, expect=0)
    major, built = vitest.split(".")[0], provider.split(".")[0]
    line = (f"lane 'js': @vitest/coverage-v8 {provider} is built for vitest {built}, and vitest here is {vitest} "
            f'- run npm i -D "@vitest/coverage-v8@{major}" in .')

    init = box.run(["crapkit", "init"], cwd=repo, expect=0)
    doctor = box.run(["crapkit", "doctor"], cwd=repo, expect=0)
    coverage = box.run(["crapkit", "coverage"], cwd=repo, env=box.commit_env())

    assert built != major
    assert f"note: {line}" in init.stderr.splitlines(), said(init)
    assert f"WARN {line}" in said(doctor).splitlines(), said(doctor)
    first = (said(coverage).splitlines() or [""])[0]
    record_property("coverage_after_mismatch", f"exit {coverage.returncode}: {first}")


JEST_NOT_INSTALLED = ("lane 'js' runs jest and no node_modules at or above . holds it, so `crapkit coverage` "
                      "will exit 5 - run npm ci in ., then `crapkit doctor`")


@cell("lin-jest-start", channel="pip venv", harness="none (node)",
      scenario="fresh: init's jest lane with jest-junit; before npm ci doctor exits 1 naming npm ci; npm ci, "
               "then the rest of the start: doctor exits 0, coverage, worklist", use_cases="istanbul coverage",
      os="linux", image="core", cadence="nightly")
def test_the_readme_start_on_a_jest_repo_writes_a_jest_junit_lane(box, templates, candidate):
    """The README start with doctor run before the install step: init notes the
    missing jest and doctor exits 1 naming `npm ci` (mission-9-05). After the
    install the start goes on as before, its own doctor exiting 0."""
    installers.pip_venv(box, "3.12")
    repo = repos.checkout(box, "jest", cache=templates)
    want = Expect(lane="js", row=r"src/grade\.js:\d+\s+grade \( score , attempts , late , bonus \)")
    init, *rest = [line for line in installers.fence_commands(README, installers.START)[1:]
                   if not line.startswith("cd ")]

    noted = installers.start_step(box, repo, init, want)
    refused = box.run(["crapkit", "doctor"], cwd=repo, expect=1)
    box.run(["npm", "ci", "--offline", "--ignore-scripts", "--no-audit", "--no-fund"], cwd=repo, expect=0)
    steps = {line: installers.start_step(box, repo, line, want) for line in rest}
    config = (repo / "crapkit.toml").read_text(encoding="utf-8")

    assert f"note: {JEST_NOT_INSTALLED}" in said(noted).splitlines(), said(noted)
    assert f"FAIL {JEST_NOT_INSTALLED}" in said(refused).splitlines(), said(refused)
    assert said(steps["crapkit verify"]).startswith("verify OK")
    assert "npm run test -- --coverage" in config and "--reporters=jest-junit" in config
    assert (repo / ".crapkit" / "cov").is_dir()


# --- Route 1, for the bare-runner start ------------------------------------------------

ROUTE_1 = "Route 1: `.git/hooks/pre-commit` (local, not committed)"
GATE_BREACH = '''

def breach(a, b, c, d):
    if a and b:
        return 1
    if b or c:
        return 2
    if c and d:
        return 3
    return 4 if a else 5
'''


def route_1(box, repo: Path) -> None:
    """README Route 1: the hook refuses a staged breach, then passes its fix."""
    box.script(docsnip.fence(README, ROUTE_1).text, cwd=repo, expect=0, note="README Route 1, the whole heredoc")
    grade = repo / "calc" / "grade.py"
    grade.write_text(grade.read_text(encoding="utf-8") + GATE_BREACH, encoding="utf-8")
    box.run(["git", "add", "calc/grade.py"], cwd=repo, expect=0)
    refused = box.run(["git", "commit", "-q", "-m", "add breach"], cwd=repo, env=box.commit_env(), expect=1)
    assert "crapkit gate: 1 staged function(s) exceed the CRAP ceiling of 6" in said(refused)
    grade.write_text(grade.read_text(encoding="utf-8").replace(GATE_BREACH, "\n\ndef fine(a):\n    return a\n"),
                     encoding="utf-8")
    box.run(["git", "add", "calc/grade.py"], cwd=repo, expect=0)
    box.run(["git", "commit", "-q", "-m", "add fine"], cwd=repo, env=box.commit_env(), expect=0)


# --- the interpreter a user already has ---------------------------------------------------

REFUSAL_WAYS = ("-m venv", "pipx install", "uv tool install")


def _answers_a_refusal(line: str) -> bool:
    return any(way in line for way in REFUSAL_WAYS)


def pep668_fallback() -> str:
    """What the README's Install section says to run when pip refuses with
    externally-managed-environment: a fence line or a code span naming a venv,
    pipx or uv tool, in a section that names the refusal at all. The pipx and
    uv tool spans in 'A repo that is not Python' answer another question."""
    prose = " ".join(installers.section_prose(README, "Install"))
    if "externally-managed" not in prose:
        raise docsnip.DocSnipError("README.md > Install: the refusal `externally-managed-environment` is not named")
    return next(line for line in _install_lines() if _answers_a_refusal(line))


def _install_lines() -> list[str]:
    """Every fence line, then every code span, of the README's Install section."""
    fenced = [line for block in installers.section_fences(README, "Install") for line in docsnip.commands(block)]
    return [*fenced, *installers.spans(README, "Install")]


@cell("lin-sys-python-start", channel="system pip (Debian python3, EXTERNALLY-MANAGED)", harness="none",
      scenario="fresh: README `pip install crapkit` verbatim; assert PEP 668 refusal line", use_cases="install",
      os="linux", image="core", cadence="push")
def test_the_system_pip_refuses_the_readme_line_with_pep_668(box):
    python = box.toolchain["system_python"]
    assert installers.marker(box, python).exists(), "Debian marks its python3 externally managed"
    refused = installers.system_pip(box)

    assert refused.exit == 1
    assert "error: externally-managed-environment" in said(refused)
    assert box.which("crapkit") is None


@cell("lin-sys-python-start", channel="system pip (Debian python3, EXTERNALLY-MANAGED)", harness="none",
      scenario="fresh: after the PEP 668 refusal, the README fallback runs", use_cases="install",
      os="linux", image="core", cadence="push")
def test_after_the_pep_668_refusal_the_readme_fallback_installs_crapkit(box, candidate):
    installers.system_pip(box)
    fallback = pep668_fallback()
    box.prepend_path(box.home / ".local" / "bin")
    step = box.script(f"{fallback}\ncrapkit --version\n", cwd=box.root, expect=0)

    assert f"crapkit {candidate.version}" in said(step)


def _older_than_311(box):
    install = installers.pip_venv(box, "3.10", expect=1)
    assert "3.10" in install.output and "'>=3.11'" in install.output
    return install


@cell("lin-pip-old-python", channel="pip", harness="none",
      scenario="fresh: Python 3.10 gets no matching distribution; uvx picks an interpreter that can",
      use_cases="install", os="linux", image="core", cadence="nightly")
def test_python_310_is_refused_and_uvx_runs_crapkit_on_a_newer_python(box, candidate):
    _older_than_311(box)
    version = installers.uvx(box).steps[0]

    assert f"crapkit {candidate.version}" in said(version)


@cell("lin-pip-old-python", channel="pip", harness="none",
      scenario="fresh: the README sends a Python 3.10 user to uvx", use_cases="install",
      os="linux", image="core", cadence="nightly")
def test_the_readme_sends_a_python_310_user_to_uvx(box):
    _older_than_311(box)
    sentences = re.split(r"(?<=\.)\s+", " ".join(installers.section_prose(README, "Install")))

    assert [sentence for sentence in sentences if "3.11" in sentence and "uvx" in sentence]


@cell("lin-py315-start", channel="pip venv", harness="none", scenario="fresh: start on 3.15 pre-release; non-blocking",
      use_cases="60-second start", os="linux", image="core", cadence="weekly", nonblocking=True)
def test_the_readme_start_on_the_315_prerelease(box, templates, candidate):
    if "3.15" not in box.toolchain.pythons():
        pytest.skip("no CPython 3.15 in this toolchain: the images hold the prerelease and native toolchains "
                    "leave it out; run it in an image with "
                    "`python tools/deploy/run.py --cadence weekly --cell lin-py315-start`")
    pip_start(box, templates, candidate, "3.15")


@cell("lin-arm64", channel="pip venv", harness="none", scenario="fresh: push start and Route 1 on arm64; non-blocking",
      use_cases="start, gate", os="linux", image="cells", cadence="weekly", nonblocking=True)
def test_the_readme_start_and_route_1_on_arm64(box, templates, candidate):
    if platform.machine().lower() not in ("aarch64", "arm64"):
        pytest.skip(f"an arm64 cell on {platform.machine()}: run it in the arm64 image (under QEMU on an x86_64 "
                    "host) with `python tools/deploy/run.py --image cells-arm64 --cadence weekly --cell lin-arm64`")
    pip_start(box, templates, candidate, "3.12")
    route_1(box, box.root / "py-pytest")


@cell("lin-online-pypi", channel="PyPI", harness="none", scenario="fresh: latest release start; lizard resolved "
      "equals stamp", use_cases="start, uvx", os="linux", image="core", cadence="weekly+published", online=True)
def test_the_readme_start_from_pypi_resolves_the_lizard_the_stamp_names(box, templates):
    box.env.update(installers.online_env(box))
    install = installers.pip_venv(box, "3.12")
    release = install.run(box, box.root, "--version").stdout.split()[-1]
    repo = repos.checkout(box, "py-pytest", cache=templates)
    readme_start(box, repo)
    lizard = box.run(["python", "-m", "pip", "show", "lizard"], expect=0).stdout
    stamp = (repo / "crapkit-ratchet.tsv").read_text(encoding="utf-8").splitlines()[0]

    assert wheels._key(release) >= wheels._key(wheels.n_minus_1())
    assert f"lizard={re.search(r'^Version: (.+)$', lizard, re.M)[1]}" in stamp


# --- Windows: a PATH with only the py launcher ----------------------------------------------

def _holds_python(directory: str) -> bool:
    return any((Path(directory) / name).exists() for name in ("python.exe", "python3.exe"))


def _only_py(box, templates):
    """crapkit from a venv holding pytest-cov, with no python or python3 anywhere
    on PATH and `py` answering. py.exe finds interpreters through the registry,
    which would reach this machine's own Pythons, so `py` here is a cmd stub
    that runs the venv's python: the lane init writes runs through it."""
    install = installers.pip_extra(box, "3.12")
    bindir = box.root / "only-py"
    bindir.mkdir()
    shutil.copy2(install.launcher, bindir / install.launcher.name)
    (bindir / "py.cmd").write_text(f'@"{install.path_entry / "python.exe"}" %*\n', encoding="utf-8")
    box.env["PATH"] = os.pathsep.join([str(bindir), *(d for d in box.path_dirs() if not _holds_python(d))])
    return repos.checkout(box, "py-pytest", cache=templates)


@cell("win-py-only-path", channel="py.exe only", harness="none", scenario="fresh: init and doctor with only `py` "
      "on PATH", use_cases="init", os="windows", image=None, cadence="nightly")
def test_init_writes_py_when_py_is_the_only_launcher_on_path(box, templates):
    repo = _only_py(box, templates)
    init = box.run(["crapkit", "init"], cwd=repo, expect=0)
    doctor = box.run(["crapkit", "doctor"], cwd=repo, expect=0)
    coverage = box.run(["crapkit", "coverage"], cwd=repo, expect=0)

    assert 'command = "py -m pytest' in (repo / "crapkit.toml").read_text(encoding="utf-8")
    assert "pytest_cov" not in said(init)
    assert "ok   lane 'py': py -> " in doctor.stdout
    assert "-> next: crapkit worklist" in coverage.stdout


@cell("win-py-only-path", channel="stub python.exe exiting 9009", harness="none", scenario="fresh: init and doctor "
      "when cmd.exe cannot start python", use_cases="init", os="windows", image=None, cadence="nightly")
def test_init_and_doctor_name_a_python_cmd_cannot_start(box, templates):
    repo = _only_py(box, templates)
    dead = box.root / "store-alias"
    dead.mkdir()
    (dead / "python.bat").write_text("@exit /b 9009\n", encoding="utf-8")
    box.prepend_path(dead)
    init = box.run(["crapkit", "init"], cwd=repo, expect=0)
    doctor = box.run(["crapkit", "doctor"], cwd=repo, expect=1)

    assert "cannot run it" in said(init) and "9009" in said(init) and "pytest_cov" not in said(init)
    assert "cannot run" in doctor.stdout and "'python'" in doctor.stdout
    assert "no problems found" not in doctor.stdout
