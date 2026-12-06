"""Record every coverage producer's artifact over the probes, or check that it still holds.

    python tests/accuracy/coverage_oracles/regenerate.py record [--producer NAME ...]
    python tests/accuracy/coverage_oracles/regenerate.py check [--producer NAME ...]

`record` runs each producer over a scratch copy of probes/ in both scenarios
(`call` drives every shape, `idle` only imports) and writes
recorded/<producer>/<scenario>.json in canonical form: keys and paths relative
to the probe root, the checkout root and the timestamp replaced, keys sorted.
Some producers write more files (lcov, coverage xml, JUnit), recorded beside it.

`check` runs them again into a temporary directory and compares each fresh
artifact with the committed one, never as raw bytes: once as per-function counts
(counts_table), once as crapkit's parsed FnCoverage (or its refusal of a
report without start_line), and once in canonical form.

Exit 0 when every producer matched, 1 when one differs, 3 on an infra miss
(node_modules not installed, no `uv`, no network for a venv), 4 when a native
producer's pinned toolchain is absent or at another version on this machine.

The committed recordings were made in the accuracy image (Linux, node 22.23.3,
CPython 3.12.14): node producers read CRAPKIT_ACCURACY_NODE_ROOT, or
tools/accuracy/node; Python producers each get a venv built by `uv` under
CRAPKIT_ACCURACY_PRODUCERS (default ~/.cache/crapkit-accuracy/producers). The two
lcov recordings were made in debian:trixie-slim with Debian's clang and llvm
19.1.7, rustc 1.99.1 and cargo-llvm-cov 0.9.1 on PATH; gcovr-7.2's Cobertura
and lcov, in the same image with Debian's g++ 14.2.0 and gcovr 7.2. The two
JaCoCo 0.8.12 recordings of the Java probe were made in gradle:8.10.2-jdk21
(OpenJDK 21.0.5) and maven:3.9.9-eclipse-temurin-21 (OpenJDK 21.0.7). The
three Go coverprofiles were made in golang:1.26.8-bookworm (go1.26.8), and
recorded/gocover-cobertura-1.5.0 holds gocover-cobertura 1.5.0's conversion of
the set run there, its <source> made relative (go) by hand.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
PROBES = HERE / "probes"
RECORDED = HERE / "recorded"
REPO = HERE.parents[2]
SCENARIOS = ("call", "idle")
FIXED_TIME = "1970-01-01T00:00:00"
ROOT_MARK = "<root>"


INFRA_MISSING = 3
TOOLCHAIN_MISSING = 4


class ProducerMissing(RuntimeError):
    """A producer cannot run on this machine (an infra miss: uv, node_modules, network)."""


class ToolchainMissing(ProducerMissing):
    """A native producer's pinned toolchain is absent or at another version on this machine."""


@dataclass(frozen=True)
class Producer:
    """One coverage tool. `steps` are argv templates run from the probe root:
    {py} the producer's interpreter, {node} node, {out} the scenario's output
    directory, {s} the scenario; a step ending `>`, path writes its stdout there.
    `files` maps a recorded suffix to the file a run leaves under {out}, the
    first one the artifact `check` compares. A native producer (kind `native`)
    runs only where each `versions` argv prints its pinned text."""
    name: str
    kind: str
    steps: tuple
    files: dict
    packages: tuple = ()
    env: dict = field(default_factory=dict)
    versions: tuple = ()


_COVERAGE_RUN = ("{py}", "-m", "coverage", "run", "--rcfile=py/coveragerc",
                 "--data-file={out}/.coverage", "py/drive.py", "{s}")


def _coverage_json(extra: tuple = ()) -> tuple:
    return ("{py}", "-m", "coverage", "json", "--rcfile=py/coveragerc",
            "--data-file={out}/.coverage", "-o", "{out}/artifact.json", *extra)


def _coveragepy(version: str) -> Producer:
    return Producer(f"coveragepy-{version}", "python", (_COVERAGE_RUN, _coverage_json()),
                    {".json": "artifact.json"}, (f"coverage=={version}",))


def _coverage_reports() -> Producer:
    """7.16.1 again, with the lcov and xml reports of the same data file."""
    lcov = ("{py}", "-m", "coverage", "lcov", "--rcfile=py/coveragerc",
            "--data-file={out}/.coverage", "-o", "{out}/artifact.lcov")
    xml = ("{py}", "-m", "coverage", "xml", "--rcfile=py/coveragerc",
           "--data-file={out}/.coverage", "-o", "{out}/artifact.xml")
    return Producer("coveragepy-reports-7.16.1", "python", (_COVERAGE_RUN, _coverage_json(), lcov, xml),
                    {".json": "artifact.json", ".lcov": "artifact.lcov", ".xml": "artifact.xml"},
                    ("coverage==7.16.1",))


def _pytest_cov(version: str, pytest: str, extra: tuple = (), suffix: str = "",
                rc: str = "py/coveragerc") -> Producer:
    run = ("{py}", "-m", "pytest", "-p", "no:cacheprovider", "-q", "py/test_drive.py", "-k",
           "test_{s}", "--cov", f"--cov-config={rc}", "--cov-branch",
           "--cov-report=json:{out}/artifact.json", "--junitxml={out}/junit.xml",
           "-o", "junit_family=xunit2", *extra)
    return Producer(f"pytest-cov-{version}{suffix}", "python", (run,),
                    {".json": "artifact.json", "-junit.xml": "junit.xml"},
                    (f"pytest-cov=={version}", f"pytest=={pytest}", "coverage==7.16.1"))


def _vitest(provider: str) -> Producer:
    run = ("{node}", "node_modules/vitest/vitest.mjs", "run", "--config",
           "harness/vitest.config.mjs", "--root", ".")
    files = {".json": "coverage-final.json"}
    if provider == "istanbul":
        files[".lcov"] = "lcov.info"
    return Producer(f"vitest-{provider}-5.0.1", "node", (run,), files,
                    env={"PROBE_PROVIDER": provider, "PROBE_REPORTERS": ",".join(
                        ["json", "lcovonly"] if provider == "istanbul" else ["json"])})


def _jest(provider: str) -> Producer:
    run = ("{node}", "node_modules/jest/bin/jest.js", "--ci")
    return Producer(f"jest-{provider}-30.5.2", "node", (run,), {".json": "coverage-final.json"},
                    env={"PROBE_PROVIDER": provider})


_NYC = Producer("nyc-18.0.0", "node", (("{node}", "node_modules/nyc/bin/nyc.js", "--reporter=json",
                                         "--report-dir={out}", "--temp-dir={out}/.nyc",
                                         "--include=js/shapes.js", "{node}",
                                         "harness/run-node.cjs", "{s}"),),
                {".json": "coverage-final.json"})
# c8 writes istanbul JSON and lcov from one run, so accuracy check 3 compares the
# two readings of the same counts.
_C8 = Producer("c8-12.0.0", "node", (("{node}", "node_modules/c8/bin/c8.js", "--reporter=json",
                                       "--reporter=lcovonly", "--report-dir={out}",
                                       "--temp-directory={out}/.c8", "--include=mjs/shapes.mjs",
                                       "{node}", "harness/run-node.mjs", "{s}"),),
               {".json": "coverage-final.json", ".lcov": "lcov.info"})

# The lcov producers: cargo-llvm-cov over the Rust probe on stable rustc (line
# coverage only: branch coverage needs nightly), and clang's source-based
# coverage over the C++ probe, exported by llvm-cov.
CARGO_LLVM_COV = "0.9.1"
RUSTC = "1.99.1"
LLVM = "19.1.7"
_CARGO = Producer(f"cargo-llvm-cov-{CARGO_LLVM_COV}", "native",
                  (("cargo", "llvm-cov", "run", "--manifest-path", "rust/Cargo.toml", "--lcov",
                    "--output-path", "{out}/artifact.lcov", "--", "{s}"),),
                  {".lcov": "artifact.lcov"},
                  versions=((("cargo", "llvm-cov", "--version"), f"cargo-llvm-cov {CARGO_LLVM_COV}"),
                            (("rustc", "--version"), f"rustc {RUSTC}")))
_LLVM_COV = Producer(f"llvm-cov-{LLVM}", "native", (
    ("clang++", "-fprofile-instr-generate", "-fcoverage-mapping", "-O0", "-o", "{out}/drive",
     "cpp/drive.cpp", "cpp/shapes.cpp"),
    ("{out}/drive", "{s}"),
    ("llvm-profdata", "merge", "-sparse", "{out}/drive.profraw", "-o", "{out}/drive.profdata"),
    ("llvm-cov", "export", "-format=lcov", "-instr-profile={out}/drive.profdata", "{out}/drive",
     "cpp/shapes.cpp", ">", "{out}/artifact.lcov")),
    {".lcov": "artifact.lcov"}, env={"LLVM_PROFILE_FILE": "{out}/drive.profraw"},
    versions=((("clang++", "--version"), f"clang version {LLVM}"),
              (("llvm-cov", "--version"), f"LLVM version {LLVM}")))

# gcc's gcov counters over the C++ probe, written by gcovr as Cobertura and as
# lcov from one run: the gcno and gcda files land in {out}, so gcovr searches it.
GCOVR = "7.2"
GCC = "14.2.0"
_GCOVR = Producer(f"gcovr-{GCOVR}", "native", (
    ("g++", "--coverage", "-O0", "-o", "{out}/drive", "cpp/drive.cpp", "cpp/shapes.cpp"),
    ("{out}/drive", "{s}"),
    ("gcovr", "--root", ".", "--filter", "cpp/shapes.cpp", "--cobertura", "{out}/artifact.xml",
     "--lcov", "{out}/artifact.lcov", "{out}")),
    {".xml": "artifact.xml", ".lcov": "artifact.lcov"},
    versions=((("gcovr", "--version"), f"gcovr {GCOVR}"), (("g++", "--version"), f") {GCC}")))

# JaCoCo over the Java probe through Gradle and through Maven, XML and CSV from
# one run. Each scenario builds into {out}, since a build directory kept from
# the call run would hold its test results and its JaCoCo data.
JACOCO = "0.8.12"
_JACOCO_GOAL = f"org.jacoco:jacoco-maven-plugin:{JACOCO}"
_GRADLE = Producer(f"jacoco-{JACOCO}-gradle-8.10.2", "native", (
    ("gradle", "--no-daemon", "-q", "-p", "java", "-PprobeOut={out}/build", "test",
     "jacocoTestReport"),),
    {".xml": "build/reports/jacoco/test/jacocoTestReport.xml",
     ".csv": "build/reports/jacoco/test/jacocoTestReport.csv"},
    versions=((("gradle", "--version"), "Gradle 8.10.2"), (("java", "-version"), '"21.0.5"')))
_MAVEN = Producer(f"jacoco-{JACOCO}-maven-3.9.9", "native", (
    ("mvn", "-q", "-B", "-f", "java/pom.xml", "-DprobeOut={out}/target",
     f"{_JACOCO_GOAL}:prepare-agent", "test", f"{_JACOCO_GOAL}:report"),),
    {".xml": "target/site/jacoco/jacoco.xml", ".csv": "target/site/jacoco/jacoco.csv"},
    versions=((("mvn", "--version"), "Apache Maven 3.9.9"), (("java", "-version"), '"21.0.7"')))

# go test over the Go probe in each cover mode; -C runs it in the probe's module.
GO = "1.26.8"


def _go(mode: str) -> Producer:
    return Producer(f"go-{GO}-{mode}", "native", (
        ("go", "-C", "go", "test", f"-covermode={mode}", "-coverprofile={out}/artifact.out",
         "./..."),),
        {".out": "artifact.out"}, versions=((("go", "version"), f"go{GO} "),))


PRODUCERS = {producer.name: producer for producer in (
    _coveragepy("7.16.1"), _coveragepy("7.13.0"), _coveragepy("7.10.6"), _coverage_reports(),
    _pytest_cov("5.0.0", "8.3.5"), _pytest_cov("7.1.0", "9.1.1"),
    _pytest_cov("7.1.0", "9.1.1", ("--cov-context=test",), "-contexts", "py/coveragerc-contexts"),
    _vitest("v8"), _vitest("istanbul"), _jest("babel"), _jest("v8"), _NYC, _C8, _CARGO,
    _LLVM_COV, _GCOVR, _GRADLE, _MAVEN, _go("set"), _go("count"), _go("atomic"))}


# --- where the tools come from ----------------------------------------------------------------

def node_modules() -> Path:
    base = os.environ.get("CRAPKIT_ACCURACY_NODE_ROOT") or str(REPO / "tools" / "accuracy" / "node")
    found = Path(base) / "nightly" / "node_modules"
    if not (found / "vitest").is_dir():
        raise ProducerMissing(f"no nightly node_modules at {found}; run npm ci --prefix "
                              "tools/accuracy/node/nightly")
    return found


def _venv_python(venv: Path) -> Path:
    return venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def _uv(*args: str) -> None:
    if shutil.which("uv") is None:
        raise ProducerMissing("uv is not on PATH; it builds the Python producers' venvs")
    done = subprocess.run(["uv", *args], capture_output=True, text=True)
    if done.returncode != 0:
        raise ProducerMissing(f"uv {' '.join(args)} failed: {done.stderr.strip()[-400:]}")


def python_for(producer: Producer) -> Path:
    """The producer's own interpreter: a venv holding exactly its pinned packages.

    The venv counts as built only once its install finished and wrote the stamp:
    one whose install failed (no network) is cleared and built again, so a retry
    meets the same infra miss instead of a venv without its producer."""
    base = Path(os.environ.get("CRAPKIT_ACCURACY_PRODUCERS")
                or Path.home() / ".cache" / "crapkit-accuracy" / "producers")
    venv = base / f"{producer.name}-py{sys.version_info[0]}{sys.version_info[1]}"
    python, stamp = _venv_python(venv), venv / "producer-packages.txt"
    wanted = " ".join(producer.packages)
    if not (stamp.is_file() and stamp.read_text(encoding="utf-8") == wanted):
        _uv("venv", "--quiet", "--clear", "--python", sys.executable, str(venv))
        _uv("pip", "install", "--quiet", "--python", str(python), *producer.packages)
        stamp.write_text(wanted, encoding="utf-8")
    return python


# --- one run --------------------------------------------------------------------------------

def _link(target: Path, link: Path) -> None:
    """node_modules beside the probes: a junction on Windows, a symlink elsewhere."""
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                       check=True, capture_output=True)
    else:
        link.symlink_to(target, target_is_directory=True)


def stage(work: Path, producer: Producer) -> Path:
    """A scratch probe root: the probes, and for node producers node_modules and
    jest's config at the root (jest on Windows reads --config only there)."""
    root = work / "probes"
    shutil.copytree(PROBES, root)
    if producer.kind == "node":
        _link(node_modules(), root / "node_modules")
        shutil.copyfile(root / "harness" / "jest.config.cjs", root / "jest.config.cjs")
    return root


def _argv(step: tuple, values: dict) -> list[str]:
    return [part.format(**values) for part in step]


def _native(producer: Producer) -> str:
    """A native producer runs only at its pinned versions: another clang or rustc
    maps other lines, so its artifact would not be this recording's rerun.

    Resolves each command through shutil.which before subprocess.run so Windows
    batch wrappers like mvn.cmd run directly instead of raising WinError 2; any
    OSError from launching the resolved path reports the toolchain missing too."""
    for argv, pinned in producer.versions:
        found = shutil.which(argv[0])
        if found is None:
            raise ToolchainMissing(f"{argv[0]} is not on PATH; {producer.name} records with "
                                   f"{pinned.strip()!r}")
        try:
            done = subprocess.run([found, *argv[1:]], capture_output=True, text=True,
                                  encoding="utf-8", errors="replace")
        except OSError as error:
            raise ToolchainMissing(f"{argv[0]} could not run ({error}); {producer.name} records "
                                   f"with {pinned.strip()!r}") from error
        if pinned not in done.stdout + done.stderr:
            raise ToolchainMissing(f"{' '.join(argv)} does not print {pinned!r}; "
                                   f"{producer.name} records with it")
    return ""


TOOLS = {"node": lambda producer: shutil.which("node") or "node",
         "python": lambda producer: str(python_for(producer)), "native": _native}


def _tool(producer: Producer) -> str:
    return TOOLS[producer.kind](producer)


def _redirect(argv: list[str]) -> tuple[list[str], Path | None]:
    """(argv, the file its stdout goes to) for a step ending `>`, path."""
    if argv[-2:-1] == [">"]:
        return argv[:-2], Path(argv[-1])
    return argv, None


def _step(producer: Producer, scenario: str, argv: list[str], root: Path, env: dict) -> None:
    argv, stdout = _redirect(argv)
    if producer.kind == "native" and not Path(argv[0]).is_absolute():
        argv = [shutil.which(argv[0]) or argv[0], *argv[1:]]
    done = subprocess.run(argv, cwd=root, env=env, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    if done.returncode != 0:
        raise RuntimeError(f"{producer.name} {scenario}: {' '.join(argv)} exited "
                           f"{done.returncode}:\n{done.stdout[-2000:]}\n{done.stderr[-2000:]}")
    if stdout:
        stdout.write_text(done.stdout, encoding="utf-8")


def run(producer: Producer, root: Path, scenario: str, out: Path) -> Path:
    """Run one scenario; `out` holds what it wrote."""
    out.mkdir(parents=True, exist_ok=True)
    tool = _tool(producer)
    values = {"py": tool, "node": tool, "out": out.as_posix(), "s": scenario}
    env = {**os.environ, **{key: value.format(**values) for key, value in producer.env.items()},
           "PROBE_SCENARIO": scenario, "PROBE_OUT": out.as_posix()}
    for step in producer.steps:
        _step(producer, scenario, _argv(step, values), root, env)
    return out


# --- canonical form -----------------------------------------------------------------------------

def _rooted(text: str, root: str) -> str:
    return text.replace("\\", "/").replace(root.replace("\\", "/").rstrip("/") + "/", "")


def _istanbul_file(data: dict, root: str) -> dict:
    kept = {key: value for key, value in data.items() if key not in ("inputSourceMap", "hash")}
    kept["path"] = _rooted(kept.get("path", ""), root)
    return kept


def canonical(artifact: dict, root: str) -> dict:
    """Keys and paths relative to the probe root, the volatile fields fixed."""
    if "meta" in artifact and "files" in artifact:
        meta = {**artifact["meta"], "timestamp": FIXED_TIME}
        files = {_rooted(key, root): value for key, value in artifact["files"].items()}
        return {**artifact, "meta": meta, "files": files}
    return {_rooted(key, root): _istanbul_file(value, root) for key, value in artifact.items()}


_VOLATILE_ATTRIBUTES = re.compile(r'\b(timestamp|time|hostname)="[^"]*"')
# JaCoCo's session: the host name and a random id, the start and dump times.
_SESSIONINFO = re.compile(r"<sessioninfo [^>]*/>")


def canonical_text(text: str, root: str) -> str:
    """lcov, xml and JUnit: the root marked, times and the host name fixed."""
    posix = root.replace("\\", "/").rstrip("/")
    marked = text.replace(root, ROOT_MARK).replace(posix, ROOT_MARK).replace("\r\n", "\n")
    marked = _SESSIONINFO.sub('<sessioninfo id="0" start="0" dump="0"/>', marked)
    return _VOLATILE_ATTRIBUTES.sub(lambda match: f'{match.group(1)}="0"', marked)


def _recorded_bytes(suffix: str, produced: Path, root: Path) -> bytes:
    if suffix == ".json":
        artifact = canonical(json.loads(produced.read_bytes()), str(root))
        return (json.dumps(artifact, sort_keys=True, indent=1) + "\n").encode()
    text = canonical_text(produced.read_bytes().decode("utf-8"), str(root))
    # cargo-llvm-cov and llvm-cov key each SF by its absolute path: kept
    # relative to the probe root, as coverage.py and vitest write theirs.
    return text.replace(f"SF:{ROOT_MARK}/", "SF:").encode()


def record_one(producer: Producer, root: Path, scenario: str, out: Path, dest: Path) -> None:
    run(producer, root, scenario, out)
    dest.mkdir(parents=True, exist_ok=True)
    for suffix, name in producer.files.items():
        dest.joinpath(scenario + suffix).write_bytes(_recorded_bytes(suffix, out / name, root))


# --- checking a fresh run against the committed one ---------------------------------------

def _counts(path: Path) -> list:
    import counts_table
    if _text_reader(path) == "jacoco":
        return counts_table.jacoco_sourcefiles(path.read_bytes())
    if path.suffix == ".xml":
        return list(counts_table.cobertura_classes(path.read_bytes()))
    if path.suffix == ".out":
        return sorted(counts_table.coverprofile_lines(path.read_text(encoding="utf-8")).items())
    if path.suffix == ".lcov":
        text = path.read_text(encoding="utf-8")
        return [sorted(counts_table.lcov_lines(text).items()),
                sorted(counts_table.lcov_files(text).items())]
    artifact = json.loads(path.read_bytes())
    if "files" in artifact:
        return sorted(counts_table.coveragepy_rows(artifact), key=repr)
    return sorted(counts_table.istanbul_rows(artifact, "line"), key=repr)


def _fn_coverage(path: Path, kind: str) -> dict | str:
    """crapkit's reading, loaded at run time: an expected value here never comes from it.

    A report crapkit refuses (coverage.py before 7.13.1 writes no start_line,
    ruling CO-B2) reads as the refusal's text with the artifact's own path cut,
    so two runs that crapkit refuses for the same reason read the same."""
    import importlib
    errors = importlib.import_module("crapkit.errors")
    try:
        return _parse(path, kind)
    except errors.ToolError as refused:
        return str(refused).replace(str(path), "<artifact>")


# A coverprofile read here has no go.mod beside it, so crapkit's reading of
# either run is the same refusal; counts_table's lines carry that check.
TEXT_READERS = {".lcov": "lcov", ".xml": "cobertura", ".out": "coverprofile"}
# JaCoCo writes this DOCTYPE at the head of every XML report; Cobertura never does.
JACOCO_DOCTYPE = b"-//JACOCO//DTD Report"


def _text_reader(path: Path) -> str | None:
    """The crapkit reader of a text recording, None for JSON."""
    if path.suffix == ".xml" and JACOCO_DOCTYPE in path.read_bytes()[:256]:
        return "jacoco"
    return TEXT_READERS.get(path.suffix)


def _parse(path: Path, kind: str) -> dict:
    import importlib
    parser = _text_reader(path)
    if parser:
        lane = importlib.import_module("crapkit.config").Lane(
            name=parser, command="x", artifact=path.name, parser=parser, scopes=("probes",))
        reader = importlib.import_module("crapkit.coverage_format").lane_format(lane)
        return reader.read(lane, path.parent, path)[1]
    if kind == "python":
        reader = importlib.import_module("crapkit.coverage_py")
        return reader.parse_coveragepy_both_file(path, path_prefix="")[0]
    reader = importlib.import_module("crapkit.coverage_istanbul")
    return reader.parse_istanbul_both_file(path, repo_root="")[0]


def differences(producer: Producer, fresh: Path, committed: Path) -> list[str]:
    """What changed between two recordings of one scenario, as three readings."""
    if not committed.is_file():
        return [f"{committed} is not recorded yet; run regenerate.py record"]
    found = []
    if _counts(fresh) != _counts(committed):
        found.append(f"{committed.name}: per-function counts differ")
    if _fn_coverage(fresh, producer.kind) != _fn_coverage(committed, producer.kind):
        found.append(f"{committed.name}: crapkit's parsed FnCoverage differs")
    if _canonical_form(fresh) != _canonical_form(committed):
        found.append(f"{committed.name}: the canonical artifact differs")
    return found


def _canonical_form(path: Path):
    """A JSON artifact as its value, a text one (lcov) as its bytes."""
    return json.loads(path.read_bytes()) if path.suffix == ".json" else path.read_bytes()


def check_one(producer: Producer, root: Path, scenario: str, out: Path) -> list[str]:
    fresh = out / "canonical"
    record_one(producer, root, scenario, out, fresh)
    name = scenario + next(iter(producer.files))
    return [f"{producer.name}: {line}"
            for line in differences(producer, fresh / name, RECORDED / producer.name / name)]


def _each(names: list[str], act) -> list[str]:
    """Each producer in a scratch root spelled as its real path: jest reports files
    by realpath, and a temp directory reached through a short name (a GitHub
    Windows runner's TEMP) or a link would otherwise stay in every key."""
    problems = []
    for name in names:
        producer = PRODUCERS[name]
        with tempfile.TemporaryDirectory(prefix="probe-") as scratch:
            work = Path(scratch).resolve()
            root = stage(work, producer)
            for scenario in SCENARIOS:
                problems += act(producer, root, scenario, work / f"out-{scenario}") or []
    return problems


def _record(producer: Producer, root: Path, scenario: str, out: Path) -> None:
    record_one(producer, root, scenario, out, RECORDED / producer.name)


ACTIONS = {"record": _record, "check": check_one}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("action", choices=("record", "check"))
    parser.add_argument("--producer", action="append", choices=sorted(PRODUCERS))
    args = parser.parse_args(argv)
    sys.path.append(str(HERE))
    try:
        problems = _each(args.producer or sorted(PRODUCERS), ACTIONS[args.action])
    except ToolchainMissing as missing:
        print(f"regenerate: {missing}", file=sys.stderr)
        return TOOLCHAIN_MISSING
    except ProducerMissing as missing:
        print(f"regenerate: {missing}", file=sys.stderr)
        return INFRA_MISSING
    print("\n".join(problems) or f"regenerate: {args.action} ok", file=sys.stderr)
    return int(bool(problems))


if __name__ == "__main__":
    sys.exit(main())
