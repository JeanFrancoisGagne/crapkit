"""A damaged or read-only .crapkit/crap.sqlite stops a command at exit 5 with one
`crapkit:` line naming the store and the fix, never a Python traceback.

A temporary repo, one `crapkit coverage`, then the store spoiled. Cut short, it
stops every command that opens it: rescore --gate, verify, coverage and
worklist, and check_gate through the MCP server, which answers the next request
after it. Read only (its folder writable), it stops the commands that write a
run, and the readers whose only writes are caches answer as they did before.
"""
from __future__ import annotations

import json
import os
import shutil
import stat
from pathlib import Path

import pytest

from conftest import cli_runner, git_commit_all, git_init_repo
from repo_templates import copy_of, template

run_cli = cli_runner(encoding="utf-8", errors="replace", env_extra={"CRAPKIT_OVERRIDE_REASON": None})

FIXTURE = Path(__file__).resolve().parent.parent / "fixtures" / "mini_repo"
CONFIG = """[crapkit]
target = 6

[[scope]]
name = "src"
paths = ["src"]
languages = ["typescript"]

[exclude]
globs = ["make_cov.py"]

[[lane]]
name = "unit"
command = "python make_cov.py"
artifact = "coverage/coverage-final.json"
parser = "istanbul"
scopes = ["src"]
env = { COVERAGE_PROCESS_CONFIG = "", COV_CORE_DATAFILE = "" }
"""
STORE = ".crapkit/crap.sqlite"
DAMAGED_FIX = "restore it from a backup, or move it aside so the next run starts a new one"
READ_ONLY_FIX = "make the store and its folder writable"
ROOT_WRITES = pytest.mark.skipif(os.name != "nt" and os.geteuid() == 0,
                                 reason="root on POSIX writes a file whose mode refuses writes")


def _build(repo: Path) -> None:
    (repo / "src").mkdir()
    shutil.copyfile(FIXTURE / "src" / "app.ts", repo / "src" / "app.ts")
    shutil.copyfile(FIXTURE / "make_cov.py", repo / "make_cov.py")
    (repo / "crapkit.toml").write_text(CONFIG, encoding="utf-8")
    (repo / ".gitignore").write_text(".crapkit/\ncoverage/\n", encoding="utf-8")
    git_init_repo(repo)
    git_commit_all(repo, "init")
    measured = run_cli(repo, "coverage")
    assert measured.returncode == 0, measured.stdout + measured.stderr


@pytest.fixture()
def measured(tmp_path: Path) -> Path:
    """A repo after one `crapkit coverage`."""
    return copy_of(template(tmp_path, "store-faults", _build), tmp_path / "repo")


@pytest.fixture()
def cut_short(measured: Path) -> Path:
    store = measured / STORE
    store.write_bytes(store.read_bytes()[:3000])
    return measured


@pytest.fixture()
def read_only(measured: Path):
    store = measured / STORE
    store.chmod(stat.S_IREAD)  # the read-only attribute on Windows, mode 0400 on POSIX
    yield measured
    store.chmod(stat.S_IREAD | stat.S_IWRITE)


def assert_store_line(proc, state: str, fix: str) -> None:
    """Exit 5, no traceback, and one `crapkit:` line that names the store, its state and the fix."""
    assert proc.returncode == 5, proc.stdout + proc.stderr
    assert "Traceback" not in proc.stderr, proc.stderr
    lines = [line for line in proc.stderr.splitlines() if line.startswith("crapkit:")]
    assert len(lines) == 1, proc.stderr
    assert STORE in lines[0] and f" is {state} (" in lines[0] and lines[0].endswith(fix), lines[0]


@pytest.mark.parametrize("argv", [
    pytest.param(("rescore", "src/app.ts", "--gate"), id="rescore-gate"),
    pytest.param(("verify",), id="verify"),
    pytest.param(("coverage",), id="coverage"),
    pytest.param(("worklist",), id="worklist")])
def test_a_cut_short_store_stops_the_command_at_exit_5_naming_it(cut_short, argv):
    assert_store_line(run_cli(cut_short, *argv), "damaged", DAMAGED_FIX)


def test_verify_json_prints_the_store_fault_as_the_error_object(cut_short):
    proc = run_cli(cut_short, "verify", "--json")

    payload = json.loads(proc.stdout)
    error = payload["error"]
    assert (proc.returncode, payload["exit"], payload["status"],
            error["kind"]) == (5, 5, "error", "tool"), proc.stdout
    assert STORE in error["message"] and "damaged" in error["message"], error


def _frame(msg_id: int, method: str, params: dict) -> str:
    return json.dumps({"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params})


def test_check_gate_answers_the_store_fault_and_the_server_answers_the_next_request(cut_short):
    frames = [_frame(1, "initialize", {"protocolVersion": "2024-11-05", "capabilities": {}}),
              _frame(2, "tools/call", {"name": "check_gate", "arguments": {"path": "src/app.ts"}}),
              _frame(3, "tools/list", {})]

    proc = run_cli(cut_short, "mcp", stdin="\n".join(frames) + "\n")

    replies = {reply["id"]: reply for reply in map(json.loads, proc.stdout.splitlines())}
    gate = replies[2]["result"]
    message = json.loads(gate["content"][0]["text"])["error"]["message"]
    assert gate["isError"] is True and STORE in message and "damaged" in message, gate
    assert any(tool["name"] == "check_gate" for tool in replies[3]["result"]["tools"])


@ROOT_WRITES
@pytest.mark.parametrize("argv", [pytest.param(("coverage",), id="coverage"),
                                  pytest.param(("verify",), id="verify")])
def test_a_read_only_store_stops_the_commands_that_write_a_run(read_only, argv):
    before = (read_only / STORE).read_bytes()

    assert_store_line(run_cli(read_only, *argv), "read only", READ_ONLY_FIX)
    assert (read_only / STORE).read_bytes() == before


# What each reader exits on a read-only store before this change: its only
# writes are caches it may lose.
READERS_EXIT = {("trend",): 0, ("ratchet", "report"): 0, ("rescore", "src/app.ts", "--gate"): 0}


@ROOT_WRITES
@pytest.mark.parametrize("argv", list(READERS_EXIT), ids=lambda argv: "-".join(argv))
def test_a_read_only_store_leaves_the_readers_answering(read_only, argv):
    proc = run_cli(read_only, *argv)

    assert proc.returncode == READERS_EXIT[argv], proc.stdout + proc.stderr
    assert "Traceback" not in proc.stderr, proc.stderr


@pytest.fixture()
def read_only_tree(measured: Path):
    """A measured repo with `[crapkit.step_coverage]` configured, its analysis
    cache invalidated so commands rewrite it, and every file and folder chmod
    a-w on POSIX (restored at teardown)."""
    cfg_path = measured / "crapkit.toml"
    cfg_path.write_text(
        cfg_path.read_text(encoding="utf-8")
        + '\n[crapkit.step_coverage]\nsrc = "python make_cov.py"\n',
        encoding="utf-8",
    )
    git_commit_all(measured, "step-coverage template")
    (measured / ".crapkit" / "cache.json").write_text('{"entries": {}, "fp": "stale"}', encoding="utf-8")
    paths = [measured, *measured.rglob("*")]
    modes = {p: stat.S_IMODE(p.stat().st_mode) for p in paths}
    for p in reversed(paths):
        p.chmod(modes[p] & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
    try:
        yield measured
    finally:
        for p in paths:
            p.chmod(modes[p])


@ROOT_WRITES
@pytest.mark.skipif(os.name == "nt", reason="POSIX chmod -R a-w read-only tree check")
@pytest.mark.parametrize("argv", [
    pytest.param(("inventory",), id="inventory"),
    pytest.param(("coverage", "--reuse-artifacts"), id="coverage"),
    pytest.param(("verify",), id="verify"),
    pytest.param(("rescore", "src/app.ts", "--gate"), id="rescore-gate"),
    pytest.param(("rescore", "src/app.ts", "--coverage", "coverage/coverage-final.json", "--gate"),
                 id="rescore-coverage-gate"),
    pytest.param(("step-coverage", "--json"), id="step-coverage-json"),
])
def test_a_read_only_tree_never_prints_a_traceback(read_only_tree, argv):
    proc = run_cli(read_only_tree, *argv)

    assert "Traceback" not in proc.stderr, proc.stderr
    assert "Traceback" not in proc.stdout, proc.stdout
    if argv == ("step-coverage", "--json"):
        payload = json.loads(proc.stdout)
        assert (proc.returncode, payload["exit"], payload["status"]) == (5, 5, "error"), proc.stdout
        assert payload["error"]["kind"] in {"tool", "git"}, payload
    elif argv[0] in {"inventory", "coverage", "verify"}:
        assert proc.returncode == 5, proc.stdout + proc.stderr
        assert any(line.startswith("crapkit:") for line in proc.stderr.splitlines()), proc.stderr
    else:
        assert proc.returncode in {0, 5}, proc.stdout + proc.stderr


@ROOT_WRITES
def test_a_read_only_cache_file_stops_inventory_at_exit_5_with_no_traceback(measured):
    cache = measured / ".crapkit" / "cache.json"
    cache.write_text('{"entries": {}, "fp": "stale"}', encoding="utf-8")
    cache.chmod(stat.S_IREAD)
    try:
        proc = run_cli(measured, "inventory")
    finally:
        cache.chmod(stat.S_IREAD | stat.S_IWRITE)

    assert proc.returncode == 5, proc.stdout + proc.stderr
    assert "Traceback" not in proc.stderr, proc.stderr
    assert ".crapkit/cache.json" in proc.stderr, proc.stderr
