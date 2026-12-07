"""End-to-end variations and Addendum B accuracy checks for held-out lanes and step payloads.

Variations:
1. After `crapkit coverage --lane hidden`, the held-out lane's name, test names,
   failure messages, and uncovered line numbers appear in none of the step,
   protocol-1, protocol-2, MCP initialize, Codex, Cursor, or pi outputs.
2. When a held-out run is newer than the last visible coverage run, the step
   packet's `cov` and `crap` still come from the visible coverage run.
3. For a scope only a held-out lane measures, the step packet shows `ccn` and
   CRAP bounds (never the held-out lane's `cov`), matching a scope with no run.

Accuracy (Addendum B):
The held-out lane's measured numbers are identical with and without
`role = "held_out"` when run by name, checked three independent ways:
- the lane's own artifact read with `json`,
- `crapkit coverage --lane hidden --json`'s `lanes["hidden"]` provenance, and
- an outside oracle: `coverage.py`'s own `coverage json` built directly from
  the lane's `.coverage` data file and read with stdlib `json`, giving the
  same executed and missing lines per file and per-function `cov`/`crap` as
  crapkit records for the lane.
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from conftest import git_commit_all, git_init_repo, run_cli
from crapkit.config import load_config_text
from crapkit.coverage_py import missing as covpy_missing, read as covpy_read
from crapkit.store import SnapshotStore
from hang_guard import HANG_SECONDS

TESTS_ROOT = Path(__file__).resolve().parents[1]
PI_TEST_PATH = TESTS_ROOT / "unit" / "test_pi_extension.py"

SOURCE = (
    "def f(x):\n"
    "    if x:\n"
    "        return 1\n"
    "    return 2\n\n\n"
    "def g(y):\n"
    "    if y:\n"
    "        return 3\n"
    "    return 4\n"
)

BREACH_G = (
    "def f(x):\n"
    "    if x:\n"
    "        return 1\n"
    "    return 2\n\n\n"
    "def g(y):\n"
    + "".join(f"    if y == {n}:\n        return {n}\n" for n in range(7))
    + "    return 4\n"
)

SIDE = (
    "def side(z):\n"
    "    if z > 1:\n"
    "        return 1\n"
    "    if z:\n"
    "        return 2\n"
    "    return 3\n"
)

BREACH_SIDE = (
    "def side(z):\n"
    + "".join(f"    if z == {n}:\n        return {n}\n" for n in range(7))
    + "    return 3\n"
)

SCOPE_SRC = '[[scope]]\nname = "src"\npaths = ["src"]\nlanguages = ["python"]\n'
SCOPE_EXTRA = '\n[[scope]]\nname = "extra"\npaths = ["extra"]\nlanguages = ["python"]\n'

STUB_MAKE_COV = '''import json, sys

lane = sys.argv[1]
spec = json.loads(open("measured.json", encoding="utf-8").read())[lane]
files = {}
for rel, fns in spec["files"].items():
    functions = {
        name: {
            "start_line": hit[0][0] if hit[0] else hit[1][0],
            "executed_lines": hit[0],
            "missing_lines": hit[1],
            "summary": {
                "covered_lines": len(hit[0]),
                "num_statements": len(hit[0]) + len(hit[1]),
                "num_branches": hit[3],
                "covered_branches": hit[2],
            },
        }
        for name, hit in fns.items()
    }
    lines = {
        key: sorted({n for hit in fns.values() for n in hit[at]})
        for at, key in ((0, "executed_lines"), (1, "missing_lines"))
    }
    entry = {"functions": functions, **lines}
    if rel in spec.get("contexts", {}):
        entry["contexts"] = spec["contexts"][rel]
    files[rel] = entry
report = {"meta": {"branch_coverage": True}, "files": files}
open(f"cov-{lane}.json", "w", encoding="utf-8").write(json.dumps(report))
failures = spec.get("failures", [])
cases = [
    f'<testcase classname="tests.test_{lane}" name="{name}"><failure message="{msg}"/></testcase>'
    for name, msg in failures
]
cases.append(f'<testcase classname="tests.test_{lane}" name="test_pass_{lane}"/>')
open(f"junit-{lane}.xml", "w", encoding="utf-8").write(
    f'<testsuite tests="{len(cases)}" failures="{len(failures)}">' + "".join(cases) + "</testsuite>"
)
sys.exit(1 if failures else 0)
'''

# Real coverage.py driver used for the Addendum B outside-oracle accuracy checks:
# runs real Python code under `coverage run --branch`, writes a real `.coverage`
# data file, exports the configured JSON artifact, and emits a JUnit report.
REAL_COVERAGE_DRIVER = '''import os, subprocess, sys
from pathlib import Path

if len(sys.argv) == 3 and sys.argv[1] == "--exec":
    sys.path.insert(0, "src")
    import app
    if sys.argv[2] == "hidden":
        app.f(True)
        app.g(True)
        app.g(False)
    else:
        app.f(True)
        app.f(False)
    sys.exit(0)

lane = sys.argv[1]
cov_dir = Path(".crapkit/cov")
cov_dir.mkdir(parents=True, exist_ok=True)
data_file = (cov_dir / f"{lane}.coverage").resolve()
json_file = cov_dir / f"{lane}.json"
junit_file = cov_dir / f"junit-{lane}.xml"
if data_file.exists():
    data_file.unlink()

env = {
    k: v for k, v in os.environ.items()
    if not k.startswith(("COV_CORE_", "COVERAGE_"))
}
env["COVERAGE_FILE"] = str(data_file)

subprocess.run(
    [sys.executable, "-m", "coverage", "run", "--branch", "--source=src", "run_lane.py", "--exec", lane],
    env=env,
    check=True,
)
subprocess.run(
    [sys.executable, "-m", "coverage", "json", "-o", str(json_file)],
    env=env,
    check=True,
)
if lane == "hidden":
    junit_file.write_text(
        '<testsuite tests="2" failures="1">'
        '<testcase classname="tests.test_hidden" name="test_secret_oracle">'
        '<failure message="oracle secret mismatch"/></testcase>'
        '<testcase classname="tests.test_hidden" name="test_hidden_pass"/></testsuite>',
        encoding="utf-8",
    )
    sys.exit(1)
junit_file.write_text(
    '<testsuite tests="1" failures="0">'
    '<testcase classname="tests.test_unit" name="test_unit_pass"/></testsuite>',
    encoding="utf-8",
)
sys.exit(0)
'''


def _lane_toml(name: str, *, role: bool = False, scopes: str = '["src"]', command: str | None = None,
               artifact: str | None = None, results: str | None = None) -> str:
    cmd = command or f"python make_cov.py {name}"
    art = artifact or f"cov-{name}.json"
    res = results or f"junit-{name}.xml"
    return (
        f'\n[[lane]]\nname = "{name}"\ncommand = "{cmd}"\n'
        f'artifact = "{art}"\nresults_artifact = "{res}"\nparser = "coveragepy"\n'
        f"scopes = {scopes}\nfull_suite = false\n"
        + ('role = "held_out"\n' if role else "")
    )


def _init_stub_repo(root: Path, config: str, measured: dict[str, Any], *, include_extra: bool = False) -> Path:
    root.mkdir(parents=True)
    git_init_repo(root)
    (root / "src").mkdir()
    (root / "src" / "app.py").write_text(SOURCE, encoding="utf-8")
    if include_extra:
        (root / "extra").mkdir()
        (root / "extra" / "side.py").write_text(SIDE, encoding="utf-8")
    (root / "make_cov.py").write_text(STUB_MAKE_COV, encoding="utf-8")
    (root / "measured.json").write_text(json.dumps(measured, sort_keys=True), encoding="utf-8")
    (root / ".gitignore").write_text(".crapkit/\ncov-*.json\njunit-*.xml\n*.tsv\n", encoding="utf-8")
    (root / "crapkit.toml").write_text(config, encoding="utf-8")
    git_commit_all(root, "init")
    return root


def _coverage_json(repo: Path, *args: str, expect: int = 0) -> dict[str, Any]:
    res = run_cli(repo, "coverage", *args, "--json")
    assert res.returncode == expect, (res.stdout, res.stderr)
    return json.loads(res.stdout)


def _load_pi_stub():
    if str(TESTS_ROOT) not in sys.path:
        sys.path.insert(0, str(TESTS_ROOT))
    spec = importlib.util.spec_from_file_location("_pi_ext_e2e_stub", PI_TEST_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _mcp_initialize_stdio(repo: Path) -> str:
    """Ask a real `crapkit mcp` process for `initialize` over stdio and return raw stdout."""
    req = json.dumps({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "held-out-e2e", "version": "1.0"},
        },
    }) + "\n"
    res = run_cli(repo, "mcp", "--repo", str(repo), stdin=req)
    assert res.returncode == 0, res.stderr
    return res.stdout + res.stderr


# --- Variation 1: held-out names, failures, and uncovered lines never leak ---


def test_held_out_names_failures_and_uncovered_lines_appear_in_no_step_or_adapter_output(tmp_path: Path):
    measured = {
        "unit": {
            "files": {"src/app.py": {"f": ([1, 2, 3, 4], [], 2, 2), "g": ([], [7, 8, 9, 10], 0, 2)}},
            "contexts": {"src/app.py": {"2": ["tests/test_unit.py::test_open|run"]}},
            "failures": [],
        },
        "hidden": {
            "files": {"src/app.py": {"f": ([1, 2, 4], [3], 1, 2), "g": ([7, 8, 9, 10], [], 2, 2)}},
            "contexts": {"src/app.py": {"8": ["tests/test_hidden.py::test_secret_canary|run"]}},
            "failures": [("test_secret_canary", "SECRET_CANARY_BROKEN_INVARIANT")],
        },
    }
    repo = _init_stub_repo(tmp_path / "repo", SCOPE_SRC + _lane_toml("unit") + _lane_toml("hidden", role=True), measured)
    _coverage_json(repo)
    held = _coverage_json(repo, "--lane", "hidden")
    assert held["kind"] == "held_out"
    assert held["lanes"]["hidden"]["exit_code"] == 1
    assert any("test_secret_canary" in f for f in held["lanes"]["hidden"]["failures"])

    # Brief on `f` must show `[]` (never hidden's uncovered line 3); `g` shows unit's `[7, 8, 9, 10]`.
    brief_f = json.loads(run_cli(repo, "brief", "src/app.py", "f", "--json").stdout)
    brief_g = json.loads(run_cli(repo, "brief", "src/app.py", "g", "--json").stdout)
    assert brief_f["uncovered_lines"] == []
    assert brief_g["uncovered_lines"] == [7, 8, 9, 10]

    # Edit `g` over ceiling so every step and adapter emits a real non-empty payload.
    app_path = repo / "src" / "app.py"
    app_path.write_text(BREACH_G, encoding="utf-8")

    outputs: dict[str, str] = {}

    def _rec(label: str, *args: str, stdin: str | None = None) -> None:
        res = run_cli(repo, *args, stdin=stdin)
        outputs[label] = f"exit {res.returncode}\n{res.stdout}\n{res.stderr}"

    _rec("p1-edit", "claude-hook", "--protocol", "1", stdin=json.dumps({
        "hook_event_name": "PostToolUse", "tool_name": "Edit", "cwd": str(repo),
        "tool_input": {"file_path": str(app_path)},
    }))
    _rec("p2-edit", "claude-hook", "--protocol", "2", stdin=json.dumps({
        "hook_event_name": "PostToolUse", "tool_name": "Edit", "cwd": str(repo),
        "session_id": "v1-p2-edit", "tool_input": {"file_path": str(app_path)}, "tool_response": {"ok": True},
    }))
    _rec("p2-bash", "claude-hook", "--protocol", "2", stdin=json.dumps({
        "hook_event_name": "PostToolUse", "tool_name": "Bash", "cwd": str(repo),
        "session_id": "v1-p2-bash", "tool_input": {"command": "python edit.py"}, "tool_response": {"ok": True},
    }))
    _rec("p2-start", "claude-hook", "--protocol", "2", stdin=json.dumps({
        "hook_event_name": "SessionStart", "source": "startup", "cwd": str(repo), "session_id": "v1-p2-start",
    }))
    _rec("p2-stop", "claude-hook", "--protocol", "2", stdin=json.dumps({
        "hook_event_name": "Stop", "cwd": str(repo), "session_id": "v1-p2-stop",
    }))
    _rec("step-end-txt", "step", "--path", "src/app.py", "--session", "v1-step-end")
    _rec("step-end-json", "step", "--path", "src/app.py", "--session", "v1-step-end-json", "--json")
    _rec("step-start-txt", "step", "--event", "start")
    _rec("step-start-json", "step", "--event", "start", "--json")
    _rec("step-stop-txt", "step", "--event", "stop")
    _rec("step-stop-json", "step", "--event", "stop", "--json")
    outputs["mcp-init"] = _mcp_initialize_stdio(repo)
    _rec("codex-patch", "codex-hook", stdin=json.dumps({
        "hook_event_name": "PostToolUse", "tool_name": "apply_patch", "cwd": str(repo),
        "session_id": "v1-codex-patch",
        "tool_input": {"command": "*** Begin Patch\n*** Update File: src/app.py\n@@\n*** End Patch\n"},
        "tool_response": {"output": "M src/app.py\n"},
    }))
    _rec("codex-bash", "codex-hook", stdin=json.dumps({
        "hook_event_name": "PostToolUse", "tool_name": "Bash", "cwd": str(repo),
        "session_id": "v1-codex-bash", "tool_input": {"command": "python edit.py"}, "tool_response": {"output": ""},
    }))
    _rec("cursor-write", "claude-hook", "--protocol", "2", stdin=json.dumps({
        "hook_event_name": "postToolUse", "tool_name": "Write", "cwd": str(repo),
        "conversation_id": "v1-cursor-write", "tool_input": {"file_path": str(app_path)},
    }))
    _rec("cursor-shell", "claude-hook", "--protocol", "2", stdin=json.dumps({
        "hook_event_name": "postToolUse", "tool_name": "Shell", "cwd": str(repo),
        "conversation_id": "v1-cursor-shell", "tool_input": {"command": "python edit.py"},
    }))

    pi_stub = _load_pi_stub()
    pi_res = pi_stub._run_extension({
        "mode": "real",
        "crapkitCommand": sys.executable,
        "crapkitPrefixArgs": ["-P", "-m", "crapkit"],
        "env": pi_stub._real_crapkit_env(),
        "cwd": str(repo),
        "sessionId": "v1-pi",
        "actions": [{"kind": "emit", "type": "turn_end", "event": {"type": "turn_end", "turnIndex": 0, "toolResults": []}}],
    })
    assert len(pi_res["sent"]) == 1, pi_res
    outputs["pi-steer"] = pi_res["sent"][0]["message"]["content"]

    forbidden = ("hidden", "test_secret_canary", "SECRET_CANARY_BROKEN_INVARIANT")
    for label, text in outputs.items():
        assert text.strip(), f"{label} was unexpectedly empty"
        for secret in forbidden:
            assert secret not in text, f"{secret!r} leaked into {label}: {text}"
    assert "cov 0%" in outputs["step-end-txt"]
    assert "cov 100%" not in outputs["step-end-txt"]
    assert "cov 0%" in outputs["pi-steer"]
    assert "Ceilings:" in outputs["mcp-init"]


# --- Variation 2: held-out run newer than coverage run -> cov comes from coverage run ---


def test_newer_held_out_run_never_replaces_coverage_run_cov_in_step_packet(tmp_path: Path):
    # unit measures g at 50% (1/2 branches); hidden measures g at 100% (2/2 branches).
    measured = {
        "unit": {
            "files": {"src/app.py": {"f": ([1, 2, 3, 4], [], 2, 2), "g": ([7, 8, 10], [9], 1, 2)}},
            "failures": [],
        },
        "hidden": {
            "files": {"src/app.py": {"f": ([1, 2, 3, 4], [], 2, 2), "g": ([7, 8, 9, 10], [], 2, 2)}},
            "failures": [("test_secret_newer", "secret newer fail")],
        },
    }
    repo = _init_stub_repo(tmp_path / "repo", SCOPE_SRC + _lane_toml("unit") + _lane_toml("hidden", role=True), measured)
    vis = _coverage_json(repo)
    held = _coverage_json(repo, "--lane", "hidden")
    assert held["run_id"] > vis["run_id"]
    assert vis["kind"] == "coverage" and held["kind"] == "held_out"

    (repo / "src" / "app.py").write_text(BREACH_G, encoding="utf-8")

    # ccn=8 at cov=0.5 -> CRAP = 64 * 0.125 + 8 = 16.0 (hidden's cov=1.0 would give CRAP = 8.0).
    end_json = json.loads(run_cli(repo, "step", "--path", "src/app.py", "--session", "v2-end", "--json").stdout)
    end_txt = run_cli(repo, "step", "--path", "src/app.py", "--session", "v2-txt").stdout
    stop_json = json.loads(run_cli(repo, "step", "--event", "stop", "--json").stdout)

    for doc in (end_json, stop_json):
        assert doc["coverage_source"] == "last_run"
        fn = doc["roots"][0]["functions"][0]
        assert fn["handle"] == "g( y )"
        assert fn["ccn"] == 8
        assert fn["cov"] == pytest.approx(0.5)
        assert fn["crap"] == pytest.approx(16.0)
        assert fn["crap_bounds"] is None

    assert "cov 50%" in end_txt and "crap 16.0" in end_txt
    assert "cov 100%" not in end_txt


# --- Variation 3: scope only a held-out lane measures -> ccn and CRAP bounds ---


def test_scope_measured_only_by_held_out_lane_shows_ccn_and_crap_bounds(tmp_path: Path):
    measured = {
        "unit": {
            "files": {"src/app.py": {"f": ([1, 2, 3, 4], [], 2, 2), "g": ([7, 8, 9, 10], [], 2, 2)}},
            "failures": [],
        },
        "hidden": {
            "files": {
                "src/app.py": {"f": ([1, 2, 3, 4], [], 2, 2), "g": ([7, 8, 9, 10], [], 2, 2)},
                "extra/side.py": {"side": ([1, 2, 3, 4, 5, 6], [], 4, 4)},
            },
            "failures": [],
        },
    }
    held_cfg = SCOPE_SRC + SCOPE_EXTRA + _lane_toml("unit") + _lane_toml("hidden", role=True, scopes='["src", "extra"]')
    plain_cfg = SCOPE_SRC + SCOPE_EXTRA + _lane_toml("unit")
    held_repo = _init_stub_repo(tmp_path / "held", held_cfg, measured, include_extra=True)
    plain_repo = _init_stub_repo(tmp_path / "plain", plain_cfg, measured, include_extra=True)

    _coverage_json(plain_repo)
    _coverage_json(held_repo)
    held_run = _coverage_json(held_repo, "--lane", "hidden")
    assert held_run["kind"] == "held_out"

    for repo in (held_repo, plain_repo):
        (repo / "extra" / "side.py").write_text(BREACH_SIDE, encoding="utf-8")

    held_json = json.loads(run_cli(held_repo, "step", "--path", "extra/side.py", "--session", "v3", "--json").stdout)
    plain_json = json.loads(run_cli(plain_repo, "step", "--path", "extra/side.py", "--session", "v3", "--json").stdout)
    held_txt = run_cli(held_repo, "step", "--path", "extra/side.py", "--session", "v3-txt").stdout
    plain_txt = run_cli(plain_repo, "step", "--path", "extra/side.py", "--session", "v3-txt").stdout
    held_stop = json.loads(run_cli(held_repo, "step", "--event", "stop", "--json").stdout)

    assert held_txt.encode("utf-8") == plain_txt.encode("utf-8")
    assert "ccn 8  crap 8.0..72.0" in held_txt
    assert "cov 100%" not in held_txt

    for doc in (held_json, plain_json, held_stop):
        fn = doc["roots"][0]["functions"][0]
        assert fn["handle"] == "side( z )"
        assert fn["ccn"] == 8
        assert fn["cov"] is None and fn["crap"] is None
        assert fn["crap_bounds"] == {"low": 8.0, "high": 72.0}


def test_only_held_out_run_in_store_leaves_step_packet_with_ccn_and_crap_bounds(tmp_path: Path):
    """When no visible coverage run exists at all and only a held-out run ran,
    the step packet shows `coverage_source: none` and CRAP bounds."""
    measured = {
        "hidden": {
            "files": {"extra/side.py": {"side": ([1, 2, 3, 4, 5, 6], [], 4, 4)}},
            "failures": [],
        },
    }
    cfg = SCOPE_EXTRA.lstrip("\n") + _lane_toml("hidden", role=True, scopes='["extra"]')
    repo = _init_stub_repo(tmp_path / "only-held", cfg, measured, include_extra=True)
    held_run = _coverage_json(repo, "--lane", "hidden")
    assert held_run["kind"] == "held_out"

    (repo / "extra" / "side.py").write_text(BREACH_SIDE, encoding="utf-8")
    doc = json.loads(run_cli(repo, "step", "--path", "extra/side.py", "--session", "v3b", "--json").stdout)
    txt = run_cli(repo, "step", "--path", "extra/side.py", "--session", "v3b-txt").stdout

    assert doc["coverage_source"] == "none"
    fn = doc["roots"][0]["functions"][0]
    assert fn["cov"] is None and fn["crap"] is None
    assert fn["crap_bounds"] == {"low": 8.0, "high": 72.0}
    assert "ccn 8  crap 8.0..72.0" in txt
    assert "coverage: none" in txt


# --- Accuracy (Addendum B): three independent checks with real coverage.py ---


def _init_real_coverage_repo(root: Path, *, role: bool) -> Path:
    root.mkdir(parents=True)
    git_init_repo(root)
    (root / "src").mkdir()
    (root / "src" / "app.py").write_text(SOURCE, encoding="utf-8")
    (root / "run_lane.py").write_text(REAL_COVERAGE_DRIVER, encoding="utf-8")
    (root / ".gitignore").write_text(".crapkit/\n*.tsv\n", encoding="utf-8")
    cfg = (
        SCOPE_SRC
        + _lane_toml(
            "unit",
            command="python run_lane.py unit",
            artifact=".crapkit/cov/unit.json",
            results=".crapkit/cov/junit-unit.xml",
        )
        + _lane_toml(
            "hidden",
            role=role,
            command="python run_lane.py hidden",
            artifact=".crapkit/cov/hidden.json",
            results=".crapkit/cov/junit-hidden.xml",
        )
    )
    (root / "crapkit.toml").write_text(cfg, encoding="utf-8")
    git_commit_all(root, "init real coverage repo")
    return root


def _read_exported_tsv(path: Path) -> dict[tuple[str, int], dict[str, str]]:
    header, *lines = path.read_text(encoding="utf-8").splitlines()
    names = header.split("\t")
    rows = [dict(zip(names, line.split("\t"))) for line in lines]
    return {(r["path"], int(r["start"])): r for r in rows}


def _provenance_without_timing(prov: dict[str, Any]) -> dict[str, Any]:
    # `coverage json` embeds a run timestamp in `meta`, so `artifact_sha256` varies per run.
    return {k: v for k, v in prov.items() if k not in ("seconds", "artifact_sha256")}


def _oracle_fn_cov(fn_summary: dict[str, Any]) -> float:
    """Independent CRAP coverage formula from coverage.py's function summary."""
    num_branches = fn_summary.get("num_branches", 0)
    if num_branches > 0:
        return fn_summary["covered_branches"] / num_branches
    num_stmts = fn_summary.get("num_statements", 0)
    return fn_summary["covered_lines"] / num_stmts if num_stmts > 0 else 0.0


def test_held_out_accuracy_checked_three_ways_with_coverage_py_outside_oracle(tmp_path: Path):
    """Addendum B: a held-out lane's measured numbers match with and without the role,
    verified via (1) the lane's JSON artifact, (2) `coverage --lane hidden --json`
    provenance, and (3) an outside oracle built directly by `coverage json` from the
    lane's `.coverage` data file and read with stdlib `json`."""
    held_repo = _init_real_coverage_repo(tmp_path / "held", role=True)
    plain_repo = _init_real_coverage_repo(tmp_path / "plain", role=False)

    held_out = _coverage_json(held_repo, "--lane", "hidden", "--export", "rows.tsv")
    plain_out = _coverage_json(plain_repo, "--lane", "hidden", "--export", "rows.tsv")

    assert held_out["kind"] == "held_out"
    assert plain_out["kind"] == "partial"

    # Way 1: the lane's own artifact read with the coverage tool's JSON, plus exported rows.
    held_artifact = json.loads((held_repo / ".crapkit" / "cov" / "hidden.json").read_text(encoding="utf-8"))
    plain_artifact = json.loads((plain_repo / ".crapkit" / "cov" / "hidden.json").read_text(encoding="utf-8"))
    assert held_artifact["files"] == plain_artifact["files"]

    held_rows = _read_exported_tsv(held_repo / "rows.tsv")
    plain_rows = _read_exported_tsv(plain_repo / "rows.tsv")
    assert held_rows == plain_rows and len(held_rows) == 2

    # Way 2: `coverage --lane hidden --json`'s provenance is identical with and without role,
    # and each `artifact_sha256` matches the lane's actual artifact bytes on disk.
    import hashlib

    assert list(held_out["lanes"]) == list(plain_out["lanes"]) == ["hidden"]
    assert _provenance_without_timing(held_out["lanes"]["hidden"]) == _provenance_without_timing(
        plain_out["lanes"]["hidden"]
    )
    assert held_out["lanes"]["hidden"]["artifact_sha256"] == hashlib.sha256(
        (held_repo / ".crapkit" / "cov" / "hidden.json").read_bytes()
    ).hexdigest()
    assert plain_out["lanes"]["hidden"]["artifact_sha256"] == hashlib.sha256(
        (plain_repo / ".crapkit" / "cov" / "hidden.json").read_bytes()
    ).hexdigest()
    assert held_out["lanes"]["hidden"]["exit_code"] == 1
    assert any("test_secret_oracle" in f for f in held_out["lanes"]["hidden"]["failures"])

    # Way 3 (outside oracle): run `coverage.py` directly on the lane's `.coverage` data file
    # and read the resulting report with stdlib `json`, independent of crapkit.
    import os

    oracle_path = tmp_path / "oracle-hidden.json"
    data_file = (held_repo / ".crapkit" / "cov" / "hidden.coverage").resolve()
    assert data_file.is_file()
    oracle_env = {k: v for k, v in os.environ.items() if not k.startswith(("COV_CORE_", "COVERAGE_"))}
    oracle_env["COVERAGE_FILE"] = str(data_file)
    done = subprocess.run(
        [sys.executable, "-m", "coverage", "json", "-o", str(oracle_path)],
        cwd=held_repo,
        env=oracle_env,
        capture_output=True,
        text=True,
        timeout=HANG_SECONDS,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    oracle = json.loads(oracle_path.read_text(encoding="utf-8"))

    # Normalize paths from coverage.py's JSON keys (Windows may use backslashes).
    oracle_files = {k.replace("\\", "/"): v for k, v in oracle["files"].items()}
    assert "src/app.py" in oracle_files
    oracle_app = oracle_files["src/app.py"]
    oracle_executed = sorted(oracle_app["executed_lines"])
    oracle_missing = sorted(oracle_app["missing_lines"])
    # `run_lane.py hidden` ran f(True) (leaving line 4 missing) and both g(True) and g(False).
    assert oracle_missing == [4]
    assert {2, 3, 8, 9, 10} <= set(oracle_executed)

    # Compare outside oracle's executed and missing lines per file against the lane artifact and crapkit's reader.
    held_art_files = {k.replace("\\", "/"): v for k, v in held_artifact["files"].items()}
    assert sorted(held_art_files["src/app.py"]["executed_lines"]) == oracle_executed
    assert sorted(held_art_files["src/app.py"]["missing_lines"]) == oracle_missing

    cfg = load_config_text((held_repo / "crapkit.toml").read_text(encoding="utf-8"), root=held_repo)
    hidden_lane = next(item for item in cfg.lanes if item.name == "hidden")
    artifact_path = held_repo / ".crapkit" / "cov" / "hidden.json"
    crapkit_missing = covpy_missing(hidden_lane, held_repo, artifact_path)
    assert sorted(crapkit_missing["src/app.py"]) == oracle_missing
    per_file, evidence, _ = covpy_read(hidden_lane, held_repo, artifact_path)
    assert sorted(per_file) == ["src/app.py"]
    assert list(evidence["src/app.py"].missed_lines) == oracle_missing

    # Compare per-function cov and CRAP derived from the outside oracle against crapkit's stored rows.
    oracle_fn_covs = {
        info["start_line"]: _oracle_fn_cov(info["summary"])
        for name, info in oracle_app["functions"].items()
        if name
    }
    store = SnapshotStore(held_repo / ".crapkit" / "crap.sqlite")
    try:
        stored = {row.start: row for row in store.read_scored(held_out["run_id"])}
    finally:
        store.close()
    assert set(stored) == set(oracle_fn_covs) == {1, 7}
    for start, expected_cov in oracle_fn_covs.items():
        row = stored[start]
        assert row.cov == pytest.approx(expected_cov)
        expected_crap = row.ccn * row.ccn * ((1.0 - expected_cov) ** 3) + row.ccn
        assert row.crap == pytest.approx(expected_crap)
        assert float(held_rows[("src/app.py", start)]["cov"]) == pytest.approx(expected_cov)
        assert float(held_rows[("src/app.py", start)]["crap"]) == pytest.approx(expected_crap)
