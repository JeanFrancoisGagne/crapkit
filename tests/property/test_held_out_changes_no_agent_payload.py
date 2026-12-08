"""Property proof: a held-out lane changes no byte of any agent or step payload.

Extends lanes-visible-06's `AGENT_STEPS` table (`tests/e2e/test_held_out_lane_e2e.py`)
with every step and host-adapter surface:
- protocol-1 advisory (`claude-hook --protocol 1`)
- protocol-2 PostToolUse (Edit and Bash), SessionStart, and Stop (`claude-hook --protocol 2`)
- `crapkit step` text and JSON for `end`, `start`, and `stop` events
- MCP `initialize` instructions
- Codex (`codex-hook` for `apply_patch` and `Bash`) and Cursor (`postToolUse` Write and Shell)
- pi extension (`plugin/pi/crapkit.ts` via `tests/unit/test_pi_extension.py`'s stub)

For generated held-out lane configurations (varying covered lines, branches,
failing test names, failure messages, and lane names), every output in the
repo with the `role = "held_out"` lane measured by name is byte-identical to
the same repo without that lane.
"""
from __future__ import annotations

import importlib.util
import json
import os
import random
import shutil
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

TESTS_ROOT = Path(__file__).resolve().parents[1]
E2E_DIR = TESTS_ROOT / "e2e"
E2E_MODULE_PATH = E2E_DIR / "test_held_out_lane_e2e.py"
E2E_CONFTEST_PATH = E2E_DIR / "conftest.py"
PI_TEST_PATH = TESTS_ROOT / "unit" / "test_pi_extension.py"

# Replaces `g(y)` in place with an over-ceiling body (ccn 8 > 6) while keeping
# its exact signature `g( y )` so `step.run` overlays last-run coverage onto it.
# If a held-out run ever leaked into step coverage, `g`'s cov and crap would shift.
BREACH_SOURCE = (
    "def f(x):\n    if x:\n        return 1\n    return 2\n\n\n"
    "def g(y):\n"
    + "".join(f"    if y == {n}:\n        return {n}\n" for n in range(7))
    + "    return 4\n"
)

GEN_MAKE_COV = '''import json, sys

lane = sys.argv[1]
open("runs.log", "a", encoding="ascii").write(lane + "\\n")
spec = json.loads(open("measured.json", encoding="utf-8").read())[lane]
measured = spec["measured"]
functions = {
    name: {
        "start_line": hit[0][0] if hit[0] else hit[1][0],
        "executed_lines": hit[0],
        "missing_lines": hit[1],
        "summary": {
            "covered_lines": len(hit[0]),
            "num_statements": len(hit[0]) + len(hit[1]),
            "num_branches": 2,
            "covered_branches": hit[2],
        },
    }
    for name, hit in measured.items()
}
contexts = spec["contexts"]
lines = {
    key: sorted({n for hit in measured.values() for n in hit[at]})
    for at, key in ((0, "executed_lines"), (1, "missing_lines"))
}
report = {
    "meta": {"branch_coverage": True},
    "files": {"src/app.py": {"functions": functions, "contexts": contexts, **lines}},
}
open(f"cov-{lane}.json", "w", encoding="utf-8").write(json.dumps(report))
cases = []
for name, msg in spec["failures"]:
    cases.append(
        f'<testcase classname="tests.test_{lane}" name="{name}">'
        f'<failure message="{msg}"/></testcase>'
    )
cases.append(f'<testcase classname="tests.test_{lane}" name="test_open"/>')
open(f"junit-{lane}.xml", "w", encoding="utf-8").write(
    f'<testsuite tests="{len(cases)}" failures="{len(spec["failures"])}">'
    + "".join(cases)
    + "</testsuite>"
)
sys.exit(spec["exit_code"])
'''

_E2E_CACHE: Any = None
_PI_CACHE: Any = None
_PINNED_COMMIT_DATE = "2026-01-01T00:00:00Z"


@contextmanager
def _pinned_git_dates(date: str = _PINNED_COMMIT_DATE):
    """Pin GIT_AUTHOR_DATE and GIT_COMMITTER_DATE so paired repos share identical timestamps."""
    keys = ("GIT_AUTHOR_DATE", "GIT_COMMITTER_DATE")
    prev = {key: os.environ.get(key) for key in keys}
    for key in keys:
        os.environ[key] = date
    try:
        yield
    finally:
        for key, value in prev.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _ensure_sys_path() -> None:
    for entry in (str(TESTS_ROOT), str(E2E_DIR)):
        if entry not in sys.path:
            sys.path.insert(0, entry)


def _load_e2e():
    """Load `tests/e2e/test_held_out_lane_e2e.py` without clobbering `sys.modules['conftest']`."""
    global _E2E_CACHE
    if _E2E_CACHE is not None:
        return _E2E_CACHE
    _ensure_sys_path()
    c_spec = importlib.util.spec_from_file_location("_held_out_e2e_conftest", E2E_CONFTEST_PATH)
    c_mod = importlib.util.module_from_spec(c_spec)
    c_spec.loader.exec_module(c_mod)

    prev = sys.modules.get("conftest")
    sys.modules["conftest"] = c_mod
    try:
        spec = importlib.util.spec_from_file_location("_held_out_lane_e2e_mod", E2E_MODULE_PATH)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    finally:
        if prev is None:
            sys.modules.pop("conftest", None)
        else:
            sys.modules["conftest"] = prev
    _E2E_CACHE = mod
    return mod


def _load_pi_stub():
    """Load `tests/unit/test_pi_extension.py` so we reuse its Node stub directly."""
    global _PI_CACHE
    if _PI_CACHE is not None:
        return _PI_CACHE
    _ensure_sys_path()
    spec = importlib.util.spec_from_file_location("_pi_extension_stub_mod", PI_TEST_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    _PI_CACHE = mod
    return mod


def _build_generated_spec(
    lane_name: str,
    f_exec: list[int],
    g_exec: list[int],
    f_branches: int,
    g_branches: int,
    failures: list[tuple[str, str]],
) -> dict[str, Any]:
    f_miss = [n for n in (1, 2, 3, 4) if n not in f_exec]
    g_miss = [n for n in (7, 8, 9, 10) if n not in g_exec]
    ctx_line = str(g_exec[0] if g_exec else (f_exec[0] if f_exec else 8))
    hidden_contexts = {
        ctx_line: [f"tests/test_{lane_name}.py::{name}|run" for name, _ in failures]
    }
    return {
        "unit": {
            "measured": {
                "f": ([1, 2, 3, 4], [], 2),
                "g": ([], [7, 8, 9, 10], 0),
            },
            "contexts": {"2": ["tests/test_unit.py::test_open|run"]},
            "failures": [],
            "exit_code": 0,
        },
        lane_name: {
            "measured": {
                "f": (f_exec, f_miss, f_branches),
                "g": (g_exec, g_miss, g_branches),
            },
            "contexts": hidden_contexts,
            "failures": failures,
            "exit_code": 1 if failures else 0,
        },
    }


def _build_pair(
    base_dir: Path,
    lane_name: str,
    measured_spec: dict[str, Any],
) -> tuple[Path, Path, int]:
    """Build identical `held` and `plain` repos, run bare coverage on both, and run `--lane <lane_name>` on `held`."""
    e2e = _load_e2e()
    held_cfg = e2e.SCOPE + e2e.lane("unit") + e2e.lane(lane_name, role=True)
    plain_cfg = e2e.SCOPE + e2e.lane("unit")

    with _pinned_git_dates():
        held = e2e.build(base_dir / "held" / "repo", held_cfg)
        plain = e2e.build(base_dir / "plain" / "repo", plain_cfg)

        spec_text = json.dumps(measured_spec, sort_keys=True)
        for repo in (held, plain):
            (repo / "make_cov.py").write_text(GEN_MAKE_COV, encoding="utf-8")
            (repo / "measured.json").write_text(spec_text, encoding="utf-8")
            e2e.git_commit_all(repo, "configure generated lane data")

    e2e.coverage(plain)
    e2e.coverage(held)
    held_run = e2e.coverage(held, "--lane", lane_name, expect=0)
    assert held_run["kind"] == "held_out"
    assert list(held_run["lanes"]) == [lane_name]
    return held, plain, held_run["run_id"]


@contextmanager
def _breach_edit(repo: Path, rel: str):
    """Apply `BREACH_SOURCE` to `repo / rel`, then restore source and clean `.crapkit/steps`."""
    path = repo / rel
    original = path.read_text(encoding="utf-8")
    steps_dir = repo / ".crapkit" / "steps"
    path.write_text(BREACH_SOURCE, encoding="utf-8")
    try:
        yield path
    finally:
        path.write_text(original, encoding="utf-8")
        if steps_dir.exists():
            shutil.rmtree(steps_dir, ignore_errors=True)


def _run_step_edit(repo: Path, args: tuple) -> str:
    e2e = _load_e2e()
    rel, argv = args
    with _breach_edit(repo, rel):
        return e2e._cli_step(repo, argv)


def _run_p2_edit(repo: Path, args: tuple) -> str:
    e2e = _load_e2e()
    rel, session = args
    with _breach_edit(repo, rel) as path:
        event = {
            "hook_event_name": "PostToolUse",
            "tool_name": "Edit",
            "cwd": str(repo),
            "session_id": session,
            "tool_input": {"file_path": str(path)},
            "tool_response": {"ok": True},
        }
        return e2e._cli_step(repo, ("claude-hook", "--protocol", "2"), stdin=json.dumps(event))


def _run_p2_bash(repo: Path, args: tuple) -> str:
    e2e = _load_e2e()
    rel, session = args
    with _breach_edit(repo, rel):
        event = {
            "hook_event_name": "PostToolUse",
            "tool_name": "Bash",
            "cwd": str(repo),
            "session_id": session,
            "tool_input": {"command": f"python edit.py {rel}"},
            "tool_response": {"ok": True},
        }
        return e2e._cli_step(repo, ("claude-hook", "--protocol", "2"), stdin=json.dumps(event))


def _run_p2_start(repo: Path, args: tuple) -> str:
    e2e = _load_e2e()
    (session,) = args
    event = {
        "hook_event_name": "SessionStart",
        "source": "startup",
        "cwd": str(repo),
        "session_id": session,
    }
    return e2e._cli_step(repo, ("claude-hook", "--protocol", "2"), stdin=json.dumps(event))


def _run_p2_stop(repo: Path, args: tuple) -> str:
    e2e = _load_e2e()
    rel, session = args
    with _breach_edit(repo, rel):
        event = {
            "hook_event_name": "Stop",
            "cwd": str(repo),
            "session_id": session,
        }
        return e2e._cli_step(repo, ("claude-hook", "--protocol", "2"), stdin=json.dumps(event))


def _run_mcp_init(repo: Path, _args: tuple) -> str:
    from crapkit import mcp_server

    session = mcp_server._Session(repo, exact=True)
    params = {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "property-check", "version": "1.0"},
    }
    return json.dumps(mcp_server._initialize_result(params, session), sort_keys=True, indent=1)


def _run_codex_patch(repo: Path, args: tuple) -> str:
    e2e = _load_e2e()
    rel, session = args
    patch = f"*** Begin Patch\n*** Update File: {rel}\n@@\n*** End Patch\n"
    with _breach_edit(repo, rel):
        event = {
            "hook_event_name": "PostToolUse",
            "tool_name": "apply_patch",
            "cwd": str(repo),
            "session_id": session,
            "tool_input": {"command": patch},
            "tool_response": {"output": f"M {rel}\n"},
        }
        return e2e._cli_step(repo, ("codex-hook",), stdin=json.dumps(event))


def _run_codex_bash(repo: Path, args: tuple) -> str:
    e2e = _load_e2e()
    rel, session = args
    with _breach_edit(repo, rel):
        event = {
            "hook_event_name": "PostToolUse",
            "tool_name": "Bash",
            "cwd": str(repo),
            "session_id": session,
            "tool_input": {"command": f"python edit.py {rel}"},
            "tool_response": {"output": ""},
        }
        return e2e._cli_step(repo, ("codex-hook",), stdin=json.dumps(event))


def _run_cursor_write(repo: Path, args: tuple) -> str:
    e2e = _load_e2e()
    rel, session = args
    with _breach_edit(repo, rel) as path:
        event = {
            "hook_event_name": "postToolUse",
            "tool_name": "Write",
            "cwd": str(repo),
            "conversation_id": session,
            "tool_input": {"file_path": str(path)},
        }
        return e2e._cli_step(repo, ("claude-hook", "--protocol", "2"), stdin=json.dumps(event))


def _run_cursor_shell(repo: Path, args: tuple) -> str:
    e2e = _load_e2e()
    rel, session = args
    with _breach_edit(repo, rel):
        event = {
            "hook_event_name": "postToolUse",
            "tool_name": "Shell",
            "cwd": str(repo),
            "conversation_id": session,
            "tool_input": {"command": f"python edit.py {rel}"},
        }
        return e2e._cli_step(repo, ("claude-hook", "--protocol", "2"), stdin=json.dumps(event))


def _extended_steps() -> tuple[list, dict]:
    """Extend lanes-visible-06's `AGENT_STEPS` with every step and host-adapter surface."""
    e2e = _load_e2e()
    AgentStep = e2e.AgentStep
    pre_write = [s for s in e2e.AGENT_STEPS if s.id not in ("verify", "bare coverage")]
    post_write = [s for s in e2e.AGENT_STEPS if s.id in ("verify", "bare coverage")]
    added = [
        AgentStep("p2 post-tool edit", "p2_edit", ("src/app.py", "prop-p2-edit")),
        AgentStep("p2 post-tool bash", "p2_bash", ("src/app.py", "prop-p2-bash")),
        AgentStep("p2 session-start", "p2_start", ("prop-p2-start",)),
        AgentStep("p2 stop", "p2_stop", ("src/app.py", "prop-p2-stop")),
        AgentStep("step end text", "step_edit", ("src/app.py", ("step", "--path", "src/app.py", "--session", "prop-step-end"))),
        AgentStep("step end json", "step_edit", ("src/app.py", ("step", "--path", "src/app.py", "--session", "prop-step-end-json", "--json"))),
        AgentStep("step start text", "cli", ("step", "--event", "start")),
        AgentStep("step start json", "cli", ("step", "--event", "start", "--json")),
        AgentStep("step stop text", "step_edit", ("src/app.py", ("step", "--event", "stop"))),
        AgentStep("step stop json", "step_edit", ("src/app.py", ("step", "--event", "stop", "--json"))),
        AgentStep("mcp initialize", "mcp_init", ()),
        AgentStep("codex apply_patch", "codex_patch", ("src/app.py", "prop-codex-patch")),
        AgentStep("codex bash", "codex_bash", ("src/app.py", "prop-codex-bash")),
        AgentStep("cursor write", "cursor_write", ("src/app.py", "prop-cursor-write")),
        AgentStep("cursor shell", "cursor_shell", ("src/app.py", "prop-cursor-shell")),
    ]
    runners = {
        **e2e.STEP_RUNNERS,
        "step_edit": _run_step_edit,
        "p2_edit": _run_p2_edit,
        "p2_bash": _run_p2_bash,
        "p2_start": _run_p2_start,
        "p2_stop": _run_p2_stop,
        "mcp_init": _run_mcp_init,
        "codex_patch": _run_codex_patch,
        "codex_bash": _run_codex_bash,
        "cursor_write": _run_cursor_write,
        "cursor_shell": _run_cursor_shell,
    }
    return [*pre_write, *added, *post_write], runners


def _run_extended_steps(repo: Path, steps=None) -> dict[str, str]:
    all_steps, runners = _extended_steps()
    chosen = all_steps if steps is None else steps
    return {step.id: runners[step.kind](repo, step.args) for step in chosen}


def _masked(repo: Path, text: str) -> str:
    e2e = _load_e2e()
    resolved = repo.resolve()
    for form in {
        str(resolved),
        resolved.as_posix(),
        json.dumps(str(resolved))[1:-1],
        os.path.abspath(repo),
        Path(os.path.abspath(repo)).as_posix(),
    }:
        text = text.replace(form, "<repo>")
    return e2e.masked(repo, text)


def _assert_byte_identical_payloads(
    held: Path,
    plain: Path,
    held_run_id: int,
    lane_name: str,
    failures: list[tuple[str, str]],
) -> None:
    e2e = _load_e2e()
    raw_held = _run_extended_steps(held)
    raw_plain = _run_extended_steps(plain)

    with_hidden = {step_id: _masked(held, out) for step_id, out in raw_held.items()}
    without = {step_id: _masked(plain, out) for step_id, out in raw_plain.items()}

    differ = [
        step_id
        for step_id in with_hidden
        if with_hidden[step_id].encode("utf-8") != without[step_id].encode("utf-8")
    ]
    assert differ == [], "\n\n".join(
        f"{step_id}\n{with_hidden[step_id]}\n=== without\n{without[step_id]}"
        for step_id in differ
    )

    # Non-vacuity: every step surface actually produced its real payload.
    assert "crapkit advisory:" in with_hidden["advisory"]
    assert '"additionalContext"' in with_hidden["p2 post-tool edit"]
    assert "cov 0%" in with_hidden["p2 post-tool edit"]
    assert "packet:" in with_hidden["p2 post-tool bash"]
    assert "Ceilings:" in with_hidden["p2 session-start"]
    assert '"decision": "block"' in with_hidden["p2 stop"]
    assert "packet:" in with_hidden["step end text"]
    assert '"coverage_source": "last_run"' in with_hidden["step end json"]
    assert "Ceilings:" in with_hidden["step start text"]
    assert '"notice":' in with_hidden["step start json"]
    assert "packet:" in with_hidden["step stop text"]
    assert '"outcome": "advice"' in with_hidden["step stop json"]
    assert '"instructions":' in with_hidden["mcp initialize"]
    assert "Ceilings:" in with_hidden["mcp initialize"]
    assert '"hookSpecificOutput"' in with_hidden["codex apply_patch"]
    assert "packet:" in with_hidden["codex bash"]
    assert '"additionalContext"' in with_hidden["cursor write"]
    assert "packet:" in with_hidden["cursor shell"]

    # Every one of lanes-visible-06's 29 steps (including all 12 MCP tools) stayed in the run.
    assert {s.id for s in e2e.AGENT_STEPS} <= set(with_hidden)
    mcp_steps = [s.id for s in e2e.AGENT_STEPS if s.kind == "mcp"]
    assert len(mcp_steps) == 12
    assert all('"isError": false' in with_hidden[sid] for sid in mcp_steps)

    # No raw output leaked the held-out lane name, its failing tests/messages, or its run id.
    for step_id, out in raw_held.items():
        assert lane_name not in out, f"lane name leaked in {step_id}: {out}"
        for test_name, msg in failures:
            assert test_name not in out, f"test name leaked in {step_id}: {out}"
            assert msg not in out, f"failure message leaked in {step_id}: {out}"
        for pattern in (e2e._RUN_KEY, e2e._RUN_WORD):
            assert held_run_id not in {int(m[2]) for m in pattern.finditer(out)}, (
                f"held-out run id {held_run_id} leaked in {step_id}"
            )


def test_random_held_out_lanes_change_no_byte_of_any_step_or_agent_payload(tmp_path: Path):
    """Deterministic multi-seed property check (runs on both CI OSes even without hypothesis)."""
    rng = random.Random(20261207)
    lane_names = ("hidden", "eval_private", "secret_suite")
    for trial in range(4):
        lane_name = lane_names[trial % len(lane_names)]
        f_exec = sorted(rng.sample([1, 2, 3, 4], k=rng.randint(1, 4)))
        g_exec = sorted(rng.sample([7, 8, 9, 10], k=rng.randint(1, 4)))
        f_branches = rng.randint(0, 2)
        g_branches = rng.randint(1, 2)
        failures = [
            (f"test_secret_{trial}_{idx}", f"secret_failure_{trial}_{idx}")
            for idx in range(rng.randint(1, 2))
        ]
        spec = _build_generated_spec(lane_name, f_exec, g_exec, f_branches, g_branches, failures)
        held, plain, held_run_id = _build_pair(tmp_path / f"seed-{trial}", lane_name, spec)
        _assert_byte_identical_payloads(held, plain, held_run_id, lane_name, failures)


def test_hypothesis_held_out_lane_changes_no_byte_of_any_step_or_agent_payload(tmp_path: Path):
    """Hypothesis property test over generated held-out lanes, failing tests, and covered lines."""
    hypothesis = pytest.importorskip("hypothesis")
    st = hypothesis.strategies

    alpha = st.text(alphabet="abcdefghijklmnopqrstuvwxyz", min_size=4, max_size=10)
    failure_st = st.tuples(
        alpha.map(lambda s: f"test_secret_{s}"),
        alpha.map(lambda s: f"secret_msg_{s}"),
    )
    counter = [0]

    @hypothesis.settings(max_examples=6, deadline=None, derandomize=True, database=None)
    @hypothesis.given(
        lane_name=st.sampled_from(["hidden", "eval_suite", "private_gate"]),
        f_exec=st.lists(st.sampled_from([1, 2, 3, 4]), min_size=1, max_size=4, unique=True).map(sorted),
        g_exec=st.lists(st.sampled_from([7, 8, 9, 10]), min_size=1, max_size=4, unique=True).map(sorted),
        f_branches=st.integers(min_value=0, max_value=2),
        g_branches=st.integers(min_value=0, max_value=2),
        failures=st.lists(failure_st, min_size=1, max_size=3, unique_by=lambda pair: pair[0]),
    )
    def check(lane_name, f_exec, g_exec, f_branches, g_branches, failures):
        counter[0] += 1
        spec = _build_generated_spec(lane_name, f_exec, g_exec, f_branches, g_branches, failures)
        held, plain, held_run_id = _build_pair(tmp_path / f"hyp-{counter[0]}", lane_name, spec)
        _assert_byte_identical_payloads(held, plain, held_run_id, lane_name, failures)

    check()


def test_pi_extension_steer_text_is_byte_identical_with_and_without_held_out_lane(tmp_path: Path):
    """The pi extension's steer text through `tests/unit/test_pi_extension.py`'s stub
    is byte-identical with and without the held-out lane."""
    pi_stub = _load_pi_stub()
    spec = _build_generated_spec(
        "hidden",
        f_exec=[1, 2, 4],
        g_exec=[7, 8, 9, 10],
        f_branches=1,
        g_branches=2,
        failures=[("test_secret_pi", "secret_pi_failure")],
    )
    held, plain, _ = _build_pair(tmp_path / "pi", "hidden", spec)

    def _run_pi(repo: Path) -> str:
        with _breach_edit(repo, "src/app.py"):
            res = pi_stub._run_extension({
                "mode": "real",
                "crapkitCommand": sys.executable,
                "crapkitPrefixArgs": ["-P", "-m", "crapkit"],
                "env": pi_stub._real_crapkit_env(),
                "cwd": str(repo),
                "sessionId": "pi-held-out-parity",
                "actions": [
                    {
                        "kind": "emit",
                        "type": "turn_end",
                        "event": {"type": "turn_end", "turnIndex": 0, "toolResults": []},
                    },
                ],
            })
        assert len(res["sent"]) == 1, res
        msg = res["sent"][0]
        assert msg["options"] == {"deliverAs": "steer"}
        assert msg["message"]["customType"] == "crapkit"
        return msg["message"]["content"]

    with_hidden = _run_pi(held)
    without = _run_pi(plain)

    assert with_hidden.encode("utf-8") == without.encode("utf-8")
    assert "crapkit advisory:" in with_hidden
    assert "cov 0%" in with_hidden
    assert "packet:" in with_hidden
    assert "hidden" not in with_hidden
    assert "test_secret_pi" not in with_hidden


def test_a_leaked_step_payload_turns_the_step_property_red(tmp_path: Path, monkeypatch):
    """Sensitivity check: if `step.render_text` leaked a held-out value on `held`, the comparison catches it."""
    from crapkit import step

    spec = _build_generated_spec(
        "hidden",
        f_exec=[1, 2, 4],
        g_exec=[7, 8, 9, 10],
        f_branches=1,
        g_branches=2,
        failures=[("test_secret_sens", "secret_sens_failure")],
    )
    held, plain, _ = _build_pair(tmp_path / "sens", "hidden", spec)

    real_render = step.render_text

    def leaky_render(result):
        text = real_render(result)
        doc = result.to_dict() if hasattr(result, "to_dict") else result
        roots = doc.get("roots", ())
        if roots and Path(roots[0]["root"]).resolve() == held.resolve():
            return text + "\n# leak: hidden"
        return text

    monkeypatch.setattr(step, "render_text", leaky_render)
    all_steps, _ = _extended_steps()
    target = [s for s in all_steps if s.id == "p2 post-tool edit"]

    with_hidden = _masked(held, _run_extended_steps(held, target)["p2 post-tool edit"])
    without = _masked(plain, _run_extended_steps(plain, target)["p2 post-tool edit"])
    assert with_hidden.encode("utf-8") != without.encode("utf-8")


def test_held_out_lane_with_mission_6_on_changes_no_byte_of_step_result(tmp_path: Path):
    """With `[crapkit.step_coverage]` configured, a held-out lane and its runs change no byte
    of `crapkit step` JSON or text (for both fresh and moved step answers)."""
    e2e = _load_e2e()
    spec = _build_generated_spec(
        "hidden",
        f_exec=[1, 2, 3, 4],
        g_exec=[7, 8, 9, 10],
        f_branches=2,
        g_branches=2,
        failures=[("test_secret_m6", "secret_m6_failure")],
    )
    step_block = (
        '\n[crapkit.step_coverage]\n'
        f'src = "{Path(sys.executable).as_posix()} make_cov.py unit"\n'
    )
    held_cfg = e2e.SCOPE + e2e.lane("unit") + e2e.lane("hidden", role=True) + step_block
    plain_cfg = e2e.SCOPE + e2e.lane("unit") + step_block

    with _pinned_git_dates():
        held = e2e.build(tmp_path / "m6" / "held" / "repo", held_cfg)
        plain = e2e.build(tmp_path / "m6" / "plain" / "repo", plain_cfg)
        spec_text = json.dumps(spec, sort_keys=True)
        for repo in (held, plain):
            (repo / "make_cov.py").write_text(GEN_MAKE_COV, encoding="utf-8")
            (repo / "measured.json").write_text(spec_text, encoding="utf-8")
            e2e.git_commit_all(repo, "configure mission-6 and generated lane data")

    e2e.coverage(plain)
    e2e.coverage(held)
    held_run = e2e.coverage(held, "--lane", "hidden", expect=0)
    assert held_run["kind"] == "held_out"

    for repo in (held, plain):
        (repo / "src" / "app.py").write_text(BREACH_SOURCE, encoding="utf-8")
        e2e._cli_step(repo, ("step-coverage",))

    # Fresh step answer: JSON and text must be byte-identical across held and plain.
    for argv in (
        ("step", "--path", "src/app.py", "--json"),
        ("step", "--path", "src/app.py"),
    ):
        raw_held = e2e._cli_step(held, argv)
        raw_plain = e2e._cli_step(plain, argv)
        assert _masked(held, raw_held).encode("utf-8") == _masked(plain, raw_plain).encode("utf-8")
        assert "hidden" not in raw_held and "test_secret_m6" not in raw_held
    assert '"coverage_source": "step"' in e2e._cli_step(held, ("step", "--path", "src/app.py", "--json"))
    assert "coverage: step" in e2e._cli_step(held, ("step", "--path", "src/app.py"))

    # Moved step answer: JSON and text stay byte-identical and keep last-run coverage (no held-out leak).
    for repo in (held, plain):
        (repo / "src" / "app.py").write_text(BREACH_SOURCE + "# moved\n", encoding="utf-8")
    for argv in (
        ("step", "--path", "src/app.py", "--json"),
        ("step", "--path", "src/app.py"),
    ):
        raw_held = e2e._cli_step(held, argv)
        raw_plain = e2e._cli_step(plain, argv)
        assert _masked(held, raw_held).encode("utf-8") == _masked(plain, raw_plain).encode("utf-8")
        assert "hidden" not in raw_held and "test_secret_m6" not in raw_held
    moved_json = e2e._cli_step(held, ("step", "--path", "src/app.py", "--json"))
    assert '"state": "moved"' in moved_json and '"coverage_source": "last_run"' in moved_json
