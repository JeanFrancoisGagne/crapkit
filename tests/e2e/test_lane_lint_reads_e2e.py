"""End-to-end: a lane command problem stops only coverage and verify.

A lane whose pytest command narrows a full-suite run used to stop every command
that loads crapkit.toml with exit 3, `crapkit mcp` included. Now coverage and
verify refuse it before any lane runs, doctor shows it as a FAIL row, and every
read answers as usual with one stderr line that points at doctor.
"""
import json
import subprocess
from pathlib import Path

import pytest

from conftest import run_cli

MOD = "def g(x):\n    return x or 0\n"
TEST = "from pylib.mod import g\n\n\ndef test_g():\n    assert g(0) == 0\n"
COV = "-q -p no:cacheprovider --cov=pylib --cov-branch --cov-report=json:.crapkit/cov/{name}.json"
SCOPE = '[crapkit]\ntarget = 6\n\n[[scope]]\nname = "py"\npaths = ["pylib"]\nlanguages = ["python"]\n'
NARROWS = ("lane 'bad': positional argument 'tests' narrows a full-suite coverage run; drop it, "
           "attach it to the flag it belongs to")
# The pointer spells crapkit the way this environment runs it (invocation._self).
POINTER = ("crapkit: a lane command has a problem that stops coverage and verify; `",
           " doctor` names it")


def _lane(name: str, command: str, extra: str = "") -> str:
    return (f'\n[[lane]]\nname = "{name}"\ncommand = "{command}"\n'
            f'artifact = ".crapkit/cov/{name}.json"\nparser = "coveragepy"\nscopes = ["py"]\n{extra}')


GOOD = _lane("good", f"python -m pytest {COV.format(name='good')}")
BAD = _lane("bad", f"python -m pytest tests {COV.format(name='bad')}")


def _commit(repo: Path) -> None:
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "-c", "commit.gpgsign=false",
                    "commit", "-q", "-m", "seed"], cwd=repo, check=True, capture_output=True)


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    """A repo measured once by its good lane, then given the bad lane."""
    repo = tmp_path / "app"
    (repo / "pylib").mkdir(parents=True)
    (repo / "tests").mkdir()
    (repo / "pylib" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "pylib" / "mod.py").write_text(MOD, encoding="utf-8")
    (repo / "tests" / "test_mod.py").write_text(TEST, encoding="utf-8")
    (repo / "crapkit.toml").write_text(SCOPE + GOOD, encoding="utf-8")
    (repo / ".gitignore").write_text(".crapkit/\n__pycache__/\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True, capture_output=True)
    _commit(repo)
    measured = run_cli(repo, "coverage", timeout=300)
    assert measured.returncode == 0, measured.stdout + measured.stderr
    (repo / "crapkit.toml").write_text(SCOPE + GOOD + BAD, encoding="utf-8")
    return repo


def _stderr_lines(result) -> list[str]:
    return [line for line in result.stderr.splitlines() if line.strip()]


def _pointed(result) -> bool:
    """stderr holds the one pointer line and nothing else."""
    lines = _stderr_lines(result)
    return len(lines) == 1 and lines[0].startswith(POINTER[0]) and lines[0].endswith(POINTER[1])


@pytest.mark.parametrize("argv", [
    ("worklist",), ("worklist", "--json"), ("trend",), ("next-item",), ("runs",),
    ("brief", "pylib/mod.py", "g"), ("explain", "pylib/mod.py", "g"),
    ("rescore", "--gate", "pylib/mod.py"),
])
def test_a_read_answers_with_one_pointer_line(repo: Path, argv):
    result = run_cli(repo, *argv)

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip(), "the read printed its usual answer"
    assert _pointed(result), result.stderr


def test_trend_prints_the_same_stdout_with_or_without_the_bad_lane(repo: Path):
    with_bad = run_cli(repo, "trend", "--json")
    (repo / "crapkit.toml").write_text(SCOPE + GOOD, encoding="utf-8")
    without = run_cli(repo, "trend", "--json")

    assert with_bad.stdout == without.stdout and without.stderr == ""


def test_coverage_refuses_before_any_lane_runs_and_names_the_fix(repo: Path):
    for log in (repo / ".crapkit").glob("lane-*.log"):
        log.unlink()

    result = run_cli(repo, "coverage", timeout=300)

    assert result.returncode == 3, result.stdout + result.stderr
    assert NARROWS in result.stderr and "full_suite = false" in result.stderr
    assert list((repo / ".crapkit").glob("lane-*.log")) == [], "no lane started"


def test_verify_refuses_before_any_lane_runs(repo: Path):
    result = run_cli(repo, "verify", timeout=300)

    assert result.returncode == 3, result.stdout + result.stderr
    assert NARROWS in result.stderr


def test_coverage_of_the_good_lane_runs_when_only_another_lane_is_bad(repo: Path):
    result = run_cli(repo, "coverage", "--lane", "good", timeout=300)

    assert result.returncode == 0, result.stdout + result.stderr


def test_doctor_rows_the_finding_and_still_probes_the_healthy_lane(repo: Path):
    result = run_cli(repo, "doctor")
    out = result.stdout.splitlines()

    assert result.returncode == 1, result.stdout + result.stderr
    assert [line for line in out if NARROWS in line][0].lstrip().startswith("FAIL")
    assert any("lane 'good'" in line and "pytest-cov" in line for line in out), result.stdout


def test_the_mcp_server_starts_and_answers_a_read(repo: Path):
    frames = "\n".join(json.dumps(frame) for frame in [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2025-06-18", "capabilities": {}}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
         "params": {"name": "list_worklist", "arguments": {}}},
    ]) + "\n"

    served = run_cli(repo, "mcp", "--repo", str(repo), stdin=frames)
    replies = {m["id"]: m["result"] for m in map(json.loads, served.stdout.strip().splitlines())}

    assert served.returncode == 0, served.stderr
    assert replies[2]["isError"] is False, replies[2]


OVER = "def g(x):\n" + "".join(f"    if x > {i}:\n        return {i}\n" for i in range(7)) + "    return x\n"


def test_the_claude_hook_advisory_still_judges_an_edit(repo: Path):
    source = repo / "pylib" / "mod.py"
    source.write_text(OVER, encoding="utf-8")
    payload = json.dumps({"hook_event_name": "PostToolUse", "tool_name": "Edit", "cwd": str(repo),
                          "tool_input": {"file_path": str(source)}})

    advised = run_cli(repo, "claude-hook", "--protocol", "1", stdin=payload)

    assert advised.returncode == 2 and "crapkit advisory:" in advised.stderr, advised.stderr


# --- a held-out lane with a problem ---------------------------------------------


def test_a_broken_held_out_lane_stops_only_its_own_run_and_plain_doctor(repo: Path):
    hidden = _lane("hidden", f"python -m pytest tests {COV.format(name='hidden')}",
                   'role = "held_out"\n')
    (repo / "crapkit.toml").write_text(SCOPE + GOOD + hidden, encoding="utf-8")

    named = run_cli(repo, "coverage", "--lane", "hidden", timeout=300)
    doctor = run_cli(repo, "doctor")
    bare = run_cli(repo, "coverage", timeout=300)
    verify = run_cli(repo, "verify", timeout=300)
    read = run_cli(repo, "worklist")

    assert named.returncode == 3 and "lane 'hidden': positional argument 'tests'" in named.stderr
    assert doctor.returncode == 1 and "lane 'hidden': positional argument 'tests'" in doctor.stdout
    assert bare.returncode == 0 and "hidden" not in bare.stdout + bare.stderr
    assert verify.returncode != 3 and "hidden" not in verify.stdout + verify.stderr, verify.stderr
    assert read.returncode == 0 and "hidden" not in read.stdout + read.stderr
    assert _stderr_lines(read) == []


# --- a runner named in the package.json script the lane runs -------------------


def test_a_script_that_runs_vitest_draws_the_file_filter_refusal(repo: Path):
    # untracked: doctor reads the file on disk, as coverage's refusal does
    (repo / "package.json").write_text(json.dumps({"scripts": {"test": "vitest"}}), encoding="utf-8")
    js =('\n[[lane]]\nname = "js"\ncommand = "npm run test -- --coverage src/foo.test.ts"\n'
          'artifact = ".crapkit/cov/js.json"\nparser = "istanbul"\nscopes = ["py"]\n')
    (repo / "crapkit.toml").write_text(SCOPE + GOOD + js, encoding="utf-8")
    refusal = "lane 'js': file filter 'src/foo.test.ts' combined with --coverage silently narrows"

    coverage = run_cli(repo, "coverage", timeout=300)
    doctor = run_cli(repo, "doctor")
    read = run_cli(repo, "worklist")

    assert coverage.returncode == 3 and refusal in coverage.stderr, coverage.stderr
    assert any(line.lstrip().startswith("FAIL") and refusal in line
               for line in doctor.stdout.splitlines()), doctor.stdout
    assert read.returncode == 0 and _pointed(read), read.stderr


@pytest.mark.parametrize("command", [
    "python -m pytest -- tests",
    "npm run py -- tests",
], ids=["pytest-dashdash", "npm-script-dashdash"])
def test_dashdash_does_not_hide_a_narrowing_pytest_positional(repo: Path, command: str):
    """`--` ends options (or separates npm script arguments) and must not swallow
    a bare positional like `tests`."""
    (repo / "package.json").write_text(json.dumps({"scripts": {"py": "pytest"}}), encoding="utf-8")
    bad = _lane("bad", command)
    (repo / "crapkit.toml").write_text(SCOPE + GOOD + bad, encoding="utf-8")

    cov = run_cli(repo, "coverage", timeout=300)
    doc = run_cli(repo, "doctor")

    assert cov.returncode == 3 and NARROWS in cov.stderr, cov.stderr
    assert doc.returncode == 1
    assert any(line.lstrip().startswith("FAIL") and NARROWS in line
               for line in doc.stdout.splitlines()), doc.stdout


# --- structural errors still stop every command ---------------------------------


@pytest.mark.parametrize("broken", [
    pytest.param(GOOD.replace('scopes = ["py"]', 'scopes = ["nope"]'), id="undeclared scope"),
    pytest.param(GOOD + GOOD, id="duplicate lane name"),
    pytest.param(GOOD + GOOD.replace('name = "good"', 'name = "twin"'), id="shared artifact"),
    pytest.param(GOOD + 'inputs = ["pylib/*.py"]\n', id="inputs glob"),
])
@pytest.mark.parametrize("command", ["worklist", "doctor", "coverage"])
def test_a_structural_error_still_exits_3_in_every_command(repo: Path, broken, command):
    (repo / "crapkit.toml").write_text(SCOPE + broken, encoding="utf-8")

    result = run_cli(repo, command, timeout=300)

    assert result.returncode == 3, result.stdout + result.stderr


# --- --help ----------------------------------------------------------------------


@pytest.mark.parametrize("command, phrase", [
    ("doctor", "It checks every lane's command"),
    ("coverage", "exits 3 on one that narrows the run, naming the lane, the token and the fix"),
    ("verify", "exits 3 on one that narrows the run, naming the lane, the token and the fix"),
])
def test_the_help_names_the_lane_check(tmp_path: Path, command, phrase):
    shown = run_cli(tmp_path, command, "--help")

    assert phrase in " ".join(shown.stdout.split()), shown.stdout
