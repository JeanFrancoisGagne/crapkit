"""step-coverage is advisory: it writes no run and leaves the live tree alone,
and the MCP server and claude-hook never reach it.

The store, `.crapkit/cov/`, the lane logs and the marks file read the same
bytes after a step as before it, and so do HEAD, the index and `git status`,
also when the run is stopped while its template runs: SIGINT on POSIX,
CTRL_BREAK on Windows. The template's process tree stops with the run.
"""
from __future__ import annotations

import ctypes
import hashlib
import json
import os
import signal
import stat
import subprocess
import sys
from ctypes import wintypes
from pathlib import Path

import pytest

from crapkit.cli import main
from crapkit.errors import ToolError
from crapkit.locks import LockOpenError, exclusive_lock
from crapkit.logs import command_log
from crapkit.mcp_server import tool_listing
from crapkit.procs import own_processes
from hang_guard import CHILD_HOLD, exited, run, wait_for, wait_until

ROOT = Path(__file__).resolve().parents[2]
PY = Path(sys.executable).as_posix()
COVERAGE = f'"{PY}" -m coverage'
ARTIFACT = ".crapkit/cov/py.json"
MEASURE = f"{COVERAGE} run --branch --source=pkg drive.py && {COVERAGE} json -q -o {ARTIFACT}"
# The suite's own coverage arms every Python child; the lane opts its children out.
QUIET = 'env = { COVERAGE_PROCESS_CONFIG = "", COV_CORE_DATAFILE = "" }\n'
# ccn 7 and untested, so `ratchet seed` writes it a mark.
HEAVY = ("def heavy(a, b, c):\n" + "".join(f"    if a == {n}:\n        return {n}\n" for n in range(6))
         + "    return b or c\n")
GRADE = "\n\ndef grade(score):\n    if score > 90:\n        return 'A'\n    return 'B'\n"

# The tree a template leaves behind: the template waits on a grandchild that
# holds on for the hang bound, or exits and leaves that grandchild running.
HOLD = """import os, subprocess, sys, time
from pathlib import Path
events, mode = Path(sys.argv[1]), sys.argv[2]
def mark(name):
    (events / (name + ".part")).write_text(str(os.getpid()), encoding="utf-8")
    (events / (name + ".part")).replace(events / name)
if mode == "grandchild":
    mark("grandchild.pid")
    time.sleep(""" + CHILD_HOLD + """)
else:
    child = subprocess.Popen([sys.executable, __file__, str(events), "grandchild"])
    mark("template.pid")
    while not (events / "grandchild.pid").exists():
        time.sleep(0.02)
    if mode == "wait":
        child.wait()
"""


def git(root: Path, *args: str) -> bytes:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=root,
                          check=True, capture_output=True).stdout


def _config(template: str) -> str:
    return ('[crapkit]\ntarget = 6\n\n'
            '[[scope]]\nname = "pkg"\npaths = ["pkg"]\nlanguages = ["python"]\n\n'
            f"[[lane]]\nname = \"py\"\ncommand = '{MEASURE}'\nartifact = \"{ARTIFACT}\"\n"
            f'parser = "coveragepy"\nscopes = ["pkg"]\n{QUIET}\n'
            f"[crapkit.step_coverage]\npkg = '{template}'\n")


def _committed(root: Path, template: str = MEASURE) -> Path:
    """A committed repo that gitignores its state, as init leaves one."""
    tree = {"crapkit.toml": _config(template), ".gitignore": ".crapkit/\n.coverage\n__pycache__/\n",
            "pkg/__init__.py": "", "pkg/calc.py": "def double(x):\n    return x * 2\n",
            "pkg/heavy.py": HEAVY, "drive.py": "import pkg.calc\n\npkg.calc.double(2)\n"}
    for name, body in tree.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(body.encode("utf-8"))
    git(root, "init", "-q", "-b", "main")
    git(root, "add", "-A")
    git(root, "commit", "-qm", "base")
    return root


def _measured(root: Path, template: str = MEASURE) -> Path:
    """The committed repo after a coverage run and a ratchet seed: the store,
    the artifact, the lane log and the marks file all exist."""
    _committed(root, template)
    assert main(["coverage", "--repo", str(root)]) == 0
    assert main(["ratchet", "seed", "--repo", str(root)]) == 0
    return root


def _step(root: Path) -> None:
    """An edit, a staged file, an untracked file and an ignored one."""
    with open(root / "pkg/calc.py", "ab") as handle:
        handle.write(GRADE.encode("utf-8"))
    (root / "pkg/staged.py").write_text("STAGED = 1\n", encoding="utf-8")
    git(root, "add", "pkg/staged.py")
    (root / "notes.txt").write_text("untracked\n", encoding="utf-8")
    (root / ".coverage").write_bytes(b"ignored\n")


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _live(root: Path) -> dict:
    """What the user sees of the checkout."""
    index = Path(git(root, "rev-parse", "--path-format=absolute", "--git-path", "index").decode().strip())
    return {"head": git(root, "rev-parse", "HEAD"), "index": _sha(index),
            "status": git(root, "status", "--porcelain=v2", "-z", "--ignored")}


def _kept(root: Path, capsys) -> dict:
    """What a run would write: the store's runs, the artifacts, the lane logs
    and the marks file, byte for byte."""
    state = root / ".crapkit"
    files = [*state.joinpath("cov").rglob("*"), *state.glob("lane-*.log"), root / "crapkit-ratchet.tsv"]
    capsys.readouterr()
    assert main(["runs", "--repo", str(root), "--json"]) == 0
    runs = json.loads(capsys.readouterr().out)["runs"]
    return {"runs": runs, "count": len(runs), "max_id": max(run["id"] for run in runs),
            "files": {path.relative_to(root).as_posix(): _sha(path) for path in files if path.is_file()}}


# --- it writes nothing --------------------------------------------------------------

def test_a_step_writes_no_run_and_moves_no_artifact_log_or_mark(tmp_path, capsys):
    root = _measured(tmp_path / "repo")
    _step(root)
    before = _kept(root, capsys)
    assert {"crapkit-ratchet.tsv", ARTIFACT, ".crapkit/lane-py.log"} <= set(before["files"])

    code = main(["step-coverage", "--repo", str(root)])

    assert code == 0
    assert "pkg/calc.py:5  grade( score )  ccn 2  cov 0%" in capsys.readouterr().out
    assert _kept(root, capsys) == before


def test_a_step_leaves_head_the_index_and_the_status_as_they_were(tmp_path, capsys):
    root = _measured(tmp_path / "repo")
    _step(root)
    before = _live(root)

    assert main(["step-coverage", "--repo", str(root)]) == 0
    assert _live(root) == before


# --- a stopped run ------------------------------------------------------------------

def _running(pid: int) -> bool:
    """Is the process still running? A zombie has stopped."""
    if os.name == "nt":
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.restype = wintypes.HANDLE
        handle = kernel.OpenProcess(0x100000, False, pid)  # SYNCHRONIZE
        if not handle:
            return False
        try:
            return kernel.WaitForSingleObject(wintypes.HANDLE(handle), 0) == 0x102  # WAIT_TIMEOUT
        finally:
            kernel.CloseHandle(wintypes.HANDLE(handle))
    if not Path("/proc/self").is_dir():
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True
    try:
        record = (Path("/proc") / str(pid) / "stat").read_bytes()
        fields = record.rsplit(b")", 1)[1].split()
    except (OSError, IndexError):
        return False
    return bool(fields) and fields[0] not in (b"Z", b"X")


def _pids(events: Path) -> list[int]:
    return [int((events / name).read_text(encoding="utf-8")) for name in ("template.pid", "grandchild.pid")]


def _holding(tmp_path: Path, mode: str) -> tuple[Path, Path]:
    """A measured repo whose template starts HOLD in `mode` first, and the
    folder the tree reports its process ids in."""
    events = tmp_path / "events"
    events.mkdir()
    (events / "hold.py").write_text(HOLD, encoding="utf-8")
    template = f'"{PY}" "{(events / "hold.py").as_posix()}" "{events.as_posix()}" {mode} && {MEASURE}'
    root = _measured(tmp_path / "repo", template)
    (events / "template.pid").unlink(missing_ok=True)
    (events / "grandchild.pid").unlink(missing_ok=True)
    return root, events


def _all_stopped(pids: list[int]) -> None:
    wait_until(lambda: not any(map(_running, pids)), what=f"processes {pids} to stop")


def test_a_grandchild_the_template_leaves_running_stops_with_the_run(tmp_path, capsys):
    root, events = _holding(tmp_path, "leave")
    _step(root)

    assert main(["step-coverage", "--repo", str(root)]) == 0
    _all_stopped(_pids(events))


# A new process group on Windows, which CTRL_BREAK_EVENT addresses by the leader's id.
_GROUP = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {}
_STOP = signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGINT


def test_a_run_stopped_mid_template_leaves_the_tree_and_no_process_behind(tmp_path):
    root, events = _holding(tmp_path, "wait")
    _step(root)
    before = _live(root)
    log = tmp_path / "step.log"

    with log.open("wb") as stream:
        command = subprocess.Popen([sys.executable, "-m", "crapkit", "step-coverage", "--repo", str(root)],
                                   stdout=stream, stderr=stream, **_GROUP)
        wait_for(events / "grandchild.pid", command, log=log)
        command.send_signal(_STOP)
        exited(command, log=log)

    _all_stopped(_pids(events))
    assert _live(root) == before


# --- the MCP server and claude-hook never reach it --------------------------------------

TWELVE = ["check_config", "check_gate", "get_function_brief", "get_function_history", "get_next_item",
          "get_ratchet_report", "get_trend", "list_claims", "list_coupled_files",
          "list_duplicate_functions", "list_runs", "list_worklist"]


def test_the_mcp_server_lists_the_same_twelve_tools_and_its_instructions_name_no_step(tmp_path):
    root = _committed(tmp_path / "repo")
    frames = [{"jsonrpc": "2.0", "id": 1, "method": "initialize",
               "params": {"protocolVersion": "2025-06-18", "capabilities": {}}}]
    done = run([sys.executable, "-m", "crapkit", "mcp", "--repo", str(root)],
               input="".join(json.dumps(frame) + "\n" for frame in frames), text=True,
               encoding="utf-8")
    instructions = json.loads(done.stdout.splitlines()[0])["result"]["instructions"]

    assert sorted(tool["name"] for tool in tool_listing()) == TWELVE
    assert "step" not in " ".join(tool["name"] for tool in tool_listing())
    assert "step-coverage" not in instructions and "step_coverage" not in instructions


@pytest.mark.parametrize("path", ["src/crapkit/mcp_server.py", "src/crapkit/cli/claude_hook.py",
                                  "plugin/hooks/hooks.json"])
def test_the_server_and_the_hook_never_name_step_coverage(path):
    assert "step_coverage" not in (ROOT / path).read_text(encoding="utf-8")


def _imported(module: str) -> set[str]:
    """Every module `python -X importtime -c "import <module>"` loads."""
    done = run([sys.executable, "-X", "importtime", "-c", f"import {module}"], text=True,
               encoding="utf-8")
    assert done.returncode == 0, done.stderr
    return {line.rsplit("|", 1)[-1].strip() for line in done.stderr.splitlines()
            if line.startswith("import time:")}


@pytest.mark.parametrize("module", ["crapkit.mcp_server", "crapkit.cli.claude_hook"])
def test_the_server_and_the_hook_load_neither_step_coverage_nor_the_pool(module):
    loaded = _imported(module)

    assert module in loaded
    assert not {"crapkit.step_coverage", "crapkit.cli.step_coverage", "crapkit.mutate_pool"} & loaded


# --- lock open propagation, unreadable step-coverage dir, previous log rotation ---

def _assert_schema2_tool_error(argv: list[str], capsys, *, expected_in_msg: str | None = None,
                               expected_in_err: str | None = None) -> dict:
    code = main(argv)
    captured = capsys.readouterr()
    assert code == 5, (argv, captured.out, captured.err)
    assert "Traceback" not in captured.err
    assert "Traceback" not in captured.out
    doc = json.loads(captured.out)
    assert doc["schema"] == 2
    assert doc["status"] == "error"
    assert doc["exit"] == 5
    assert doc["error"]["kind"] == "tool"
    if expected_in_msg is not None:
        assert expected_in_msg in doc["error"]["message"], doc
    if expected_in_err is not None:
        assert expected_in_err in captured.err, captured.err
    return doc


def test_optional_own_processes_propagates_lock_open_error_and_keeps_contention_false(tmp_path):
    obstructed = tmp_path / "blocked.lock"
    obstructed.mkdir()
    with pytest.raises(LockOpenError, match="blocked.lock"):
        with own_processes([obstructed], optional=True, label="optional lock"):
            pytest.fail("unopenable lock must not yield")

    if os.name == "nt" or os.geteuid() != 0:
        readonly = tmp_path / "readonly.lock"
        readonly.write_bytes(b"")
        readonly.chmod(stat.S_IREAD)
        try:
            with pytest.raises(LockOpenError, match="readonly.lock"):
                with own_processes([readonly], optional=True, label="readonly lock"):
                    pytest.fail("read-only lock must not yield")
        finally:
            readonly.chmod(stat.S_IREAD | stat.S_IWRITE)

    contended = tmp_path / "contended.lock"
    with exclusive_lock(contended, label="other holder"):
        with own_processes([contended], optional=True, label="contended lock") as owner:
            assert owner.held is False


def test_unreadable_step_coverage_is_file_exits_5_with_schema2_json(tmp_path, capsys, monkeypatch):
    root = _committed(tmp_path / "perm-monkeypatch")
    _step(root)
    real_stat = Path.stat

    def deny_answer(self: Path, *args, **kwargs):
        if self.name == "answer.json" and self.parent.name == "step-coverage":
            raise PermissionError(13, "Permission denied", str(self))
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", deny_answer)

    _assert_schema2_tool_error(["step-coverage", "--last", "--json", "--repo", str(root)],
                               capsys, expected_in_msg="answer.json")
    _assert_schema2_tool_error(["step", "--event", "stop", "--json", "--repo", str(root)],
                               capsys, expected_in_msg="answer.json")


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0,
                    reason="POSIX chmod 000 directory permissions require non-root POSIX")
def test_chmod_000_step_coverage_dir_exits_5_with_schema2_json(tmp_path, capsys):
    root = _committed(tmp_path / "chmod-000")
    _step(root)
    step_dir = root / ".crapkit" / "step-coverage"
    step_dir.mkdir(parents=True, exist_ok=True)
    step_dir.chmod(0o000)
    try:
        _assert_schema2_tool_error(["step-coverage", "--last", "--json", "--repo", str(root)],
                                   capsys, expected_in_msg="answer.json")
        _assert_schema2_tool_error(["step", "--event", "stop", "--json", "--repo", str(root)],
                                   capsys, expected_in_msg="answer.json")
    finally:
        step_dir.chmod(0o755)


def test_previous_log_obstructing_dir_exits_5_with_schema2_json(tmp_path, capsys):
    root = _committed(tmp_path / "prev-dir")
    assert main(["coverage", "--repo", str(root)]) == 0
    capsys.readouterr()

    log_path = root / ".crapkit" / "lane-py.log"
    prev_path = root / ".crapkit" / "lane-py.previous.log"
    prev_path.mkdir()

    with pytest.raises(ToolError, match="lane-py.previous.log"):
        with command_log(log_path, keep_previous=True):
            pass

    _assert_schema2_tool_error(["coverage", "--json", "--repo", str(root)],
                               capsys, expected_in_err="lane-py.previous.log")


def test_previous_log_permission_error_exits_5_with_schema2_json(tmp_path, capsys, monkeypatch):
    root = _committed(tmp_path / "prev-perm")
    assert main(["coverage", "--repo", str(root)]) == 0
    capsys.readouterr()

    log_path = root / ".crapkit" / "lane-py.log"
    real_replace = os.replace

    def deny_previous(src, dst):
        if Path(dst).name == "lane-py.previous.log":
            raise PermissionError(13, "Permission denied", str(src), None, str(dst))
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", deny_previous)

    with pytest.raises(ToolError, match="lane-py.previous.log"):
        with command_log(log_path, keep_previous=True):
            pass

    _assert_schema2_tool_error(["coverage", "--json", "--repo", str(root)],
                               capsys, expected_in_err="lane-py.previous.log")


@pytest.mark.skipif(os.name != "nt",
                    reason="Windows read-only and open-handle refusal on os.replace")
def test_previous_log_readonly_and_open_on_windows_exits_5_with_schema2_json(tmp_path, capsys):
    root = _committed(tmp_path / "prev-win")
    assert main(["coverage", "--repo", str(root)]) == 0
    assert main(["coverage", "--repo", str(root)]) == 0
    capsys.readouterr()

    log_path = root / ".crapkit" / "lane-py.log"
    prev_path = root / ".crapkit" / "lane-py.previous.log"
    assert prev_path.is_file()

    prev_path.chmod(stat.S_IREAD)
    try:
        with pytest.raises(ToolError, match="lane-py.previous.log"):
            with command_log(log_path, keep_previous=True):
                pass
        _assert_schema2_tool_error(["coverage", "--json", "--repo", str(root)],
                                   capsys, expected_in_err="lane-py.previous.log")
    finally:
        prev_path.chmod(stat.S_IREAD | stat.S_IWRITE)

    with prev_path.open("rb"):
        with pytest.raises(ToolError, match="lane-py.previous.log"):
            with command_log(log_path, keep_previous=True):
                pass
        _assert_schema2_tool_error(["coverage", "--json", "--repo", str(root)],
                                   capsys, expected_in_err="lane-py.previous.log")
