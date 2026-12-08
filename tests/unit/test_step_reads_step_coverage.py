"""Tests for `step` reading mission-6's last step-coverage answer without running it.

Covers every acceptance criterion of protocol-2-step-15:
- Delivery-state goldens (`fresh`, `fresh_unloaded`, `moved`, `unknown`, `expired`, `none`)
  under `tests/goldens/step/step_coverage/` (JSON and rendered packet text).
- Host adapter translate goldens carrying the coverage block: protocol-2 PostToolUse,
  Codex (`codex-hook`) and Cursor (`postToolUse`).
- Byte-identity without `[crapkit.step_coverage]` against protocol-2-step-05's goldens,
  plus import hygiene (no `step_coverage` import when no template is declared).
- Running 60 s measurement isolation + process spy: `step.run` returns inside the warm
  budget and starts no test runner.
- Moved, unknown, expired, none, unloaded, partial-scope, stop-event, multi-root, and
  `invocation._self` command-spelling variations.
- Demo-fixture onboarding walkthrough with `[crapkit.step_coverage]`.
- Three accuracy checks: equality with `step-coverage --json`, equality with full
  `crapkit coverage` on the same tree, and independent `coverage json` oracle check
  for executed and missing lines of the touched function.
"""
from __future__ import annotations

import gc
import io
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import crapkit
from crapkit import agent_fields, invocation, lane_sources, procs, step, step_coverage
from crapkit.cli import main
from crapkit.errors import GitError
from hang_guard import CHILD_HOLD, HANG_SECONDS, wait_for

ROOT = Path(__file__).resolve().parents[2]
STEP_GOLDENS = ROOT / "tests" / "goldens" / "step"
SC_GOLDENS = STEP_GOLDENS / "step_coverage"
P2_SC_GOLDEN = ROOT / "tests" / "goldens" / "claude_hook_p2" / "step_coverage" / "01_fresh_step_coverage.json"
CODEX_SC_GOLDEN = ROOT / "tests" / "goldens" / "hosts" / "codex" / "06_step_coverage_fresh.json"
CURSOR_SC_GOLDEN = ROOT / "tests" / "goldens" / "hosts" / "cursor" / "01_step_coverage_fresh.json"
DEMO_FIXTURE = ROOT / "tools" / "demo" / "fixture"

PY = Path(sys.executable).as_posix()
COVERAGE = f'"{PY}" -m coverage'
ARTIFACT = ".crapkit/cov/py.json"
MEASURE = (
    f"{COVERAGE} run --branch --source=calc -m pytest -q && "
    f"{COVERAGE} json -q -o {ARTIFACT}"
)
QUIET = 'env = { COVERAGE_PROCESS_CONFIG = "", COV_CORE_DATAFILE = "" }\n'

_BYTE_LINE = re.compile(r"^packet: (\d+) bytes \((\d+) left out, cap (\d+)\)$", re.MULTILINE)

CLEAN_GRADE = "def grade(n):\n    if n > 1:\n        return n + 1\n    return n\n"

# 7 branches -> ccn 8 > ceiling 6. Partial test calls sprawl(1), hitting branch 1 and missing 2..7.
SPRAWL_PARTIAL = (
    "def sprawl(n):\n"
    "    if n == 1:\n"
    "        return 10\n"
    "    if n == 2:\n"
    "        return 20\n"
    "    if n == 3:\n"
    "        return 30\n"
    "    if n == 4:\n"
    "        return 40\n"
    "    if n == 5:\n"
    "        return 50\n"
    "    if n == 6:\n"
    "        return 60\n"
    "    if n == 7:\n"
    "        return 70\n"
    "    return n\n"
)

TEST_SPRAWL = (
    "from calc.grade import sprawl\n\n"
    "def test_sprawl_one():\n"
    "    assert sprawl(1) == 10\n"
)

TEST_GRADE_BASE = (
    "from calc.grade import grade\n\n"
    "def test_grade_two():\n"
    "    assert grade(2) == 3\n"
)

# Slow measurement helper used to prove step.run never waits or starts a runner.
SLOW_GATE_SCRIPT = """import os, sys, time
from pathlib import Path
events = Path(sys.argv[1])
part = events / "started.part"
part.write_text("running", encoding="utf-8")
part.replace(events / "started")
until = time.monotonic() + """ + CHILD_HOLD + """
while time.monotonic() < until and not (events / "release").exists():
    time.sleep(0.05)
"""


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", "-c", "commit.gpgsign=false", *args],
        cwd=repo, check=True, capture_output=True, text=True, encoding="utf-8",
    )
    return res.stdout


def _write(repo: Path, rel: str, text: str) -> Path:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def _commit(repo: Path, msg: str = "base") -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", msg)


def _toml(template: str | None = MEASURE, *, extra_scope: bool = False) -> str:
    step_block = f"\n[crapkit.step_coverage]\ncalc = '{template}'\n" if template is not None else ""
    extra = (
        '\n[[scope]]\nname = "other"\npaths = ["other"]\nlanguages = ["python"]\n'
        if extra_scope else ""
    )
    return (
        '[crapkit]\ntarget = 6\n\n'
        '[[scope]]\nname = "calc"\npaths = ["calc"]\nlanguages = ["python"]\n'
        f"{extra}\n"
        '[[lane]]\nname = "py"\n'
        f"command = '{MEASURE}'\n"
        f'artifact = "{ARTIFACT}"\nparser = "coveragepy"\nscopes = ["calc"]\n'
        f"container_ok = true\n{QUIET}"
        f"{step_block}"
    )


def _build_repo(
    root: Path,
    *,
    template: str | None = MEASURE,
    with_last_run: bool = False,
    extra_scope: bool = False,
) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "core.autocrlf", "false")
    _write(root, "crapkit.toml", _toml(template, extra_scope=extra_scope))
    _write(root, ".gitignore", ".crapkit/\n.coverage\n__pycache__/\n.pytest_cache/\n")
    _write(root, "calc/__init__.py", "")
    _write(root, "calc/grade.py", CLEAN_GRADE)
    _write(root, "tests/test_grade.py", TEST_GRADE_BASE)
    if extra_scope:
        _write(root, "other/__init__.py", "")
        _write(root, "other/mod.py", "def ok(x):\n    return x\n")
    _commit(root, "base")
    if with_last_run:
        code = main(["coverage", "--repo", str(root)])
        assert code == 0
    return root


def _apply_partial_sprawl(repo: Path) -> None:
    _write(repo, "calc/grade.py", CLEAN_GRADE + "\n\n" + SPRAWL_PARTIAL)
    _write(repo, "tests/test_grade.py", TEST_GRADE_BASE + "\n" + TEST_SPRAWL)


def _run_cli(repo: Path, capsys, *argv: str) -> tuple[int, str, str]:
    code = main([*argv, "--repo", str(repo)])
    out = capsys.readouterr()
    return code, out.out, out.err


def _normalize(doc: dict, repo: Path) -> dict:
    repo_posix = repo.resolve().as_posix()
    copy = json.loads(json.dumps(doc))
    for item in copy.get("roots", []):
        if item["root"] == repo_posix:
            item["root"] = "{REPO}"
    return copy


def _parse_footer(text: str) -> tuple[int, int, int]:
    match = _BYTE_LINE.search(text)
    assert match is not None, f"missing packet footer:\n{text}"
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def _prepare_delivery_state(repo: Path, state: str, monkeypatch) -> None:
    if state == "fresh":
        _apply_partial_sprawl(repo)
        assert main(["step-coverage", "--repo", str(repo)]) == 0
    elif state == "fresh_unloaded":
        _write(repo, "calc/unloaded.py", SPRAWL_PARTIAL)
        assert main(["step-coverage", "--repo", str(repo)]) == 0
    elif state == "moved":
        _apply_partial_sprawl(repo)
        assert main(["step-coverage", "--repo", str(repo)]) == 0
        # Edit calc/grade.py after measurement so bytes differ from recorded tree.
        cur = (repo / "calc" / "grade.py").read_text(encoding="utf-8")
        _write(repo, "calc/grade.py", cur + "# changed after measurement\n")
    elif state == "unknown":
        _apply_partial_sprawl(repo)
        assert main(["step-coverage", "--repo", str(repo)]) == 0

        def fail_moved(path, recorded, listed=(), within=()):
            raise GitError("fatal: simulated git failure")

        monkeypatch.setattr(lane_sources, "moved", fail_moved)
    elif state == "expired":
        _apply_partial_sprawl(repo)
        assert main(["step-coverage", "--repo", str(repo)]) == 0
        ans_path = repo / ".crapkit" / "step-coverage" / "answer.json"
        ans = json.loads(ans_path.read_text(encoding="utf-8"))
        ans["requested_at"] = (datetime.now(timezone.utc) - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        ans["deadline"] = 10
        ans_path.write_text(json.dumps(ans), encoding="utf-8")
    elif state == "none":
        _apply_partial_sprawl(repo)
    else:
        raise ValueError(state)


# --- 1. Delivery states & step goldens (fresh, unloaded, moved, unknown, expired, none) ---


@pytest.mark.parametrize(
    ("golden_stem", "state", "rel", "with_last_run"),
    [
        ("01_fresh", "fresh", "calc/grade.py", True),
        ("02_fresh_unloaded", "fresh_unloaded", "calc/unloaded.py", True),
        ("03_moved", "moved", "calc/grade.py", True),
        ("04_unknown", "unknown", "calc/grade.py", True),
        ("05_expired", "expired", "calc/grade.py", True),
        ("06_none", "none", "calc/grade.py", True),
    ],
)
def test_step_reads_delivery_state_and_matches_golden(
    tmp_path, capsys, monkeypatch, golden_stem, state, rel, with_last_run,
):
    monkeypatch.setattr(invocation, "_self", lambda: "crapkit")
    repo = _build_repo(tmp_path / golden_stem, with_last_run=with_last_run)
    _prepare_delivery_state(repo, state, monkeypatch)
    capsys.readouterr()

    code_j, out_j, err_j = _run_cli(repo, capsys, "step", "--path", rel, "--json")
    assert (code_j, err_j) == (0, "")
    actual_doc = _normalize(json.loads(out_j), repo)

    code_t, out_t, err_t = _run_cli(repo, capsys, "step", "--path", rel)
    assert (code_t, err_t) == (0, "")
    actual_txt = out_t.rstrip("\n")

    assert step.render_text(actual_doc) == actual_txt
    nbytes, _, cap = _parse_footer(actual_txt)
    assert nbytes == len(actual_txt.encode("utf-8")) <= cap

    # Core contract assertions per state:
    assert actual_doc["commands"] == {"step_coverage": "crapkit step-coverage"}
    fn = actual_doc["roots"][0]["functions"][0]
    if state in ("fresh", "fresh_unloaded"):
        assert actual_doc["coverage_source"] == "step"
        assert actual_doc["step_answer"] == {"state": "fresh"}
        assert "coverage: step" in actual_txt
        assert "coverage: last run" not in actual_txt
        assert fn["cov"] is not None and fn["crap"] is not None and fn["crap_bounds"] is None
        assert isinstance(fn["uncovered_changed_lines"], list)
        if state == "fresh":
            assert fn["loaded"] is True
            assert len(fn["uncovered_changed_lines"]) > 0
            assert "changed lines no test ran:" in actual_txt
            assert "no test loads this file" not in actual_txt
        else:
            assert fn["loaded"] is False
            assert fn["cov"] == 0.0
            assert "no test loads this file" in actual_txt
    else:
        assert actual_doc["coverage_source"] == "last_run"
        assert "coverage: last run" in actual_txt
        assert "crapkit step-coverage" in actual_txt
        assert "uncovered_changed_lines" not in fn
        assert "loaded" not in fn
        assert actual_doc["step_answer"]["state"] == state
        if state == "moved":
            assert actual_doc["step_answer"]["moved_files"] == ["calc/grade.py"]
            assert "earlier tree" in actual_txt
            assert "calc/grade.py" in actual_txt
            # Stale step cov must NOT leak; sprawl was absent from last_run so cov is None.
            assert fn["cov"] is None and fn["crap"] is None and fn["crap_bounds"] is not None
        elif state == "unknown":
            assert "simulated git failure" in actual_doc["step_answer"]["git_error"]
            assert "simulated git failure" in actual_txt

    # Compare against recorded golden files under tests/goldens/step/step_coverage/.
    golden_json = SC_GOLDENS / f"{golden_stem}.json"
    golden_txt = SC_GOLDENS / f"{golden_stem}.txt"
    assert golden_json.is_file(), f"missing golden {golden_json}"
    assert golden_txt.is_file(), f"missing golden {golden_txt}"
    assert actual_doc == json.loads(golden_json.read_text(encoding="utf-8"))
    assert actual_txt == golden_txt.read_text(encoding="utf-8").rstrip("\n")


# --- 2. Host adapter translate goldens carrying the coverage block -----------


def test_host_adapters_carry_step_coverage_block_matching_goldens(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(invocation, "_self", lambda: "crapkit")
    repo = _build_repo(tmp_path / "hosts", with_last_run=True)
    _apply_partial_sprawl(repo)
    assert main(["step-coverage", "--repo", str(repo)]) == 0
    capsys.readouterr()

    expected_packet = (SC_GOLDENS / "01_fresh.txt").read_text(encoding="utf-8").rstrip("\n")
    assert "coverage: step" in expected_packet
    assert "changed lines no test ran:" in expected_packet

    # (a) Protocol-2 PostToolUse (Claude Code)
    p2_golden = json.loads(P2_SC_GOLDEN.read_text(encoding="utf-8"))
    p2_stdin = json.dumps(p2_golden["payload"]).replace("{REPO}", str(repo).replace("\\", "\\\\"))
    monkeypatch.setattr(sys, "stdin", io.StringIO(p2_stdin))
    code = main(p2_golden["argv"])
    out = capsys.readouterr()
    assert (code, out.err) == (0, "")
    p2_obj = json.loads(out.out)
    assert p2_obj == p2_golden["expect"]["stdout"]
    assert p2_obj["additionalContext"] == expected_packet
    assert p2_obj["hookSpecificOutput"]["additionalContext"] == expected_packet

    # (b) Codex (`codex-hook`)
    codex_golden = json.loads(CODEX_SC_GOLDEN.read_text(encoding="utf-8"))
    codex_in = dict(codex_golden["payload"])
    codex_in["cwd"] = str(repo)
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(codex_in)))
    code = main(["codex-hook"])
    out = capsys.readouterr()
    assert (code, out.err) == (0, "")
    codex_obj = json.loads(out.out)
    assert set(codex_obj) == {"hookSpecificOutput"}
    assert codex_obj == codex_golden["expect"]["stdout"]
    assert codex_obj["hookSpecificOutput"]["additionalContext"] == expected_packet

    # (c) Cursor (`postToolUse` via `claude-hook --protocol 2`)
    cursor_golden = json.loads(CURSOR_SC_GOLDEN.read_text(encoding="utf-8"))
    cursor_stdin = json.dumps(cursor_golden["payload"]).replace("{REPO}", str(repo).replace("\\", "\\\\"))
    monkeypatch.setattr(sys, "stdin", io.StringIO(cursor_stdin))
    code = main(cursor_golden["argv"])
    out = capsys.readouterr()
    assert (code, out.err) == (0, "")
    cursor_obj = json.loads(out.out)
    assert cursor_obj == cursor_golden["expect"]["stdout"]
    assert cursor_obj["additionalContext"] == expected_packet
    assert cursor_obj["hookSpecificOutput"]["additionalContext"] == expected_packet


# --- 3. Byte-identity without template + no step_coverage import -------------


def test_without_template_step_result_and_packet_are_byte_identical_to_p2s05_golden(
    tmp_path, capsys, monkeypatch,
):
    monkeypatch.setattr(invocation, "_self", lambda: "crapkit")
    repo = tmp_path / "no_template"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "core.autocrlf", "false")
    _write(repo, "crapkit.toml",
           '[crapkit]\ntarget = 6\n\n[[scope]]\nname = "calc"\npaths = ["calc"]\nlanguages = ["python"]\n')
    _write(repo, ".gitignore", ".crapkit/\n")
    _write(repo, "calc/grade.py", CLEAN_GRADE)
    _commit(repo)
    breach = "def sprawl(n):\n" + "".join(f"    if n == {i}:\n        n += {i}\n" for i in range(1, 8)) + "    return n\n"
    _write(repo, "calc/grade.py", breach)

    code_j, out_j, err_j = _run_cli(repo, capsys, "step", "--session", "sess-1", "--path", "calc/grade.py", "--json")
    assert (code_j, err_j) == (0, "")
    actual_doc = _normalize(json.loads(out_j), repo)
    expected_doc = json.loads((STEP_GOLDENS / "10_scoped_breach.json").read_text(encoding="utf-8"))["expect"]
    assert actual_doc == expected_doc
    assert "step_answer" not in actual_doc
    assert "commands" not in actual_doc

    # Fresh session for text packet parity.
    shutil.rmtree(repo / ".crapkit" / "steps", ignore_errors=True)
    code_t, out_t, err_t = _run_cli(repo, capsys, "step", "--session", "sess-1", "--path", "calc/grade.py")
    assert (code_t, err_t) == (0, "")
    expected_txt = (STEP_GOLDENS / "10_scoped_breach.txt").read_text(encoding="utf-8")
    assert out_t.rstrip("\n").encode("utf-8") == expected_txt.encode("utf-8")

    # Fresh subprocess confirms crapkit.step_coverage is never imported without a template.
    env = dict(os.environ)
    src = str(Path(crapkit.__file__).resolve().parent.parent)
    env["PYTHONPATH"] = os.pathsep.join(p for p in (src, env.get("PYTHONPATH", "")) if p)
    probe = (
        "import json, sys\n"
        "from pathlib import Path\n"
        "from crapkit import step\n"
        f"step.run(step.StepEvent('end', Path({str(repo)!r}), None, ('calc/grade.py',)))\n"
        "print(json.dumps('crapkit.step_coverage' in sys.modules))\n"
    )
    done = subprocess.run([sys.executable, "-c", probe], cwd=tmp_path, capture_output=True,
                          text=True, encoding="utf-8", env=env, check=True)
    assert json.loads(done.stdout.splitlines()[-1]) is False


# --- 4. 60 s running measurement + process spy (never starts or waits) -------


def test_running_60s_measurement_does_not_block_step_and_starts_no_runner(tmp_path, monkeypatch):
    monkeypatch.setattr(invocation, "_self", lambda: "crapkit")
    events = tmp_path / "events"
    events.mkdir()
    script = tmp_path / "slow_gate.py"
    script.write_text(SLOW_GATE_SCRIPT, encoding="utf-8")
    slow_tpl = f'"{PY}" "{script.as_posix()}" "{events.as_posix()}"'
    repo = _build_repo(tmp_path / "slow_repo", template=slow_tpl, with_last_run=False)
    _apply_partial_sprawl(repo)

    from crapkit.config import load_config_text
    cfg = load_config_text((repo / "crapkit.toml").read_text(encoding="utf-8"), root=repo)

    errors: list[BaseException] = []

    def bg_measure() -> None:
        try:
            step_coverage.measure(repo, cfg, deadline=60)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    worker = threading.Thread(target=bg_measure, daemon=True)
    worker.start()
    try:
        wait_for(events / "started")

        # Spy on both procs.run_owned and subprocess.Popen while step.run executes.
        owned_calls: list[object] = []
        spawned: list[list[str]] = []
        real_popen = subprocess.Popen

        def spy_run_owned(*args, **kwargs):
            owned_calls.append(args)
            raise AssertionError("step.run must never call procs.run_owned")

        def spy_popen(args, *pargs, **kwargs):
            cmd = [str(a) for a in args] if isinstance(args, (list, tuple)) else [str(args)]
            spawned.append(cmd)
            return real_popen(args, *pargs, **kwargs)

        monkeypatch.setattr(procs, "run_owned", spy_run_owned)
        monkeypatch.setattr(subprocess, "Popen", spy_popen)

        t0 = time.monotonic()
        result = step.run(step.StepEvent("end", repo, "s-slow", ("calc/grade.py",)))
        elapsed = time.monotonic() - t0

        assert elapsed < 5.0, f"step.run took {elapsed:.2f}s while measurement was running"
        assert owned_calls == []
        for cmd in spawned:
            joined = " ".join(cmd).lower()
            assert "pytest" not in joined and "coverage" not in joined and "slow_gate" not in joined, cmd
        assert result.outcome == "advice"
        assert result.coverage_source == "none"
        assert result.step_answer == step.StepAnswerState(state="none")
        assert result.commands == {"step_coverage": "crapkit step-coverage"}
    finally:
        (events / "release").write_text("go", encoding="utf-8")
        worker.join(timeout=HANG_SECONDS)
    assert not worker.is_alive()


# --- 5. invocation._self command spelling & variations -----------------------


@pytest.mark.parametrize("spelling", [
    "crapkit",
    "uvx crapkit",
    "/opt/venv/bin/python -P -m crapkit",
])
def test_commands_step_coverage_uses_invocation_self_spelling(tmp_path, monkeypatch, spelling):
    monkeypatch.setattr(invocation, "_self", lambda: spelling)
    repo = _build_repo(tmp_path / "spell", with_last_run=False)
    _apply_partial_sprawl(repo)

    result = step.run(step.StepEvent("end", repo, "s1", ("calc/grade.py",)))
    doc = result.to_dict()
    text = step.render_text(doc)

    expected_cmd = f"{spelling} step-coverage"
    assert doc["commands"] == {"step_coverage": expected_cmd}
    assert expected_cmd in text


def test_moved_answer_keeps_last_run_cov_not_stale_step_cov(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(invocation, "_self", lambda: "crapkit")
    repo = _build_repo(tmp_path / "moved_cov", with_last_run=False)
    # Commit sprawl with 0% coverage, run full coverage (records cov 0.0 in store).
    _write(repo, "calc/grade.py", CLEAN_GRADE + "\n\n" + SPRAWL_PARTIAL)
    _commit(repo, "commit untested sprawl")
    assert main(["coverage", "--repo", str(repo)]) == 0
    capsys.readouterr()

    # Add a test that covers branch 1 of sprawl and touch inside sprawl so step-coverage measures > 0%.
    _write(repo, "tests/test_grade.py", TEST_GRADE_BASE + "\n" + TEST_SPRAWL)
    cur = (repo / "calc" / "grade.py").read_text(encoding="utf-8")
    edited = cur.replace("    if n == 7:\n", "    # step edit\n    if n == 7:\n", 1)
    _write(repo, "calc/grade.py", edited)
    ans_code, ans_out, _ = _run_cli(repo, capsys, "step-coverage", "--json")
    assert ans_code == 0
    step_cov = json.loads(ans_out)["functions"][0]["cov"]
    assert step_cov > 0.0

    # Fresh step shows step_cov (> 0.0).
    fresh = step.run(step.StepEvent("end", repo, None, ("calc/grade.py",)))
    assert fresh.coverage_source == "step"
    assert fresh.roots[0].functions[0].cov == step_cov

    # Edit calc/grade.py again: answer is moved -> step.run MUST revert to last_run (cov 0.0).
    _write(repo, "calc/grade.py", edited.replace("    # step edit\n", "    # second edit\n", 1))
    moved = step.run(step.StepEvent("end", repo, None, ("calc/grade.py",)))
    moved_fn = moved.roots[0].functions[0]
    assert moved.coverage_source == "last_run"
    assert moved.step_answer == step.StepAnswerState(state="moved", moved_files=("calc/grade.py",))
    assert moved_fn.cov == 0.0
    assert moved_fn.uncovered_changed_lines is None
    assert moved_fn.loaded is None


def test_partial_scope_fresh_answer_and_stop_event_and_tail_bounds(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(invocation, "_self", lambda: "crapkit")
    repo = _build_repo(tmp_path / "mixed_scopes", with_last_run=False, extra_scope=True)
    _apply_partial_sprawl(repo)
    _write(repo, "other/mod.py", SPRAWL_PARTIAL)
    assert main(["step-coverage", "--repo", str(repo)]) == 0
    capsys.readouterr()

    # Step touches both templated calc/grade.py (measured) and untemplated other/mod.py (bounds).
    res = step.run(step.StepEvent("end", repo, "s-mix", ("calc/grade.py", "other/mod.py")))
    doc = res.to_dict()
    text = step.render_text(doc)
    assert doc["coverage_source"] == "step"
    assert "coverage: step (functions absent from it show CRAP bounds)" in text

    # Stop event also reads the fresh step answer.
    stop_res = step.run(step.StepEvent("stop", repo, None))
    assert stop_res.coverage_source == "step"
    assert stop_res.step_answer == step.StepAnswerState(state="fresh")
    assert stop_res.commands == {"step_coverage": "crapkit step-coverage"}

    # Fresh answer whose files don't cover a separately edited file falls back to last_run / none.
    res_other_only = step.run(step.StepEvent("end", repo, None, ("other/mod.py",)))
    assert res_other_only.coverage_source == "none"
    assert res_other_only.step_answer == step.StepAnswerState(state="fresh")
    assert "crapkit step-coverage" in step.render_text(res_other_only)

    # Render_text bounds long moved_files (> 3) and long git_error under cap_bytes.
    many_moved = {
        **doc,
        "coverage_source": "last_run",
        "step_answer": {"state": "moved", "moved_files": [f"pkg/f_{i}.py" for i in range(10)]},
    }
    moved_txt = step.render_text(many_moved)
    assert "and 7 more" in moved_txt
    assert _parse_footer(moved_txt)[0] == len(moved_txt.encode("utf-8")) <= 2000

    long_err = {
        **doc,
        "coverage_source": "last_run",
        "step_answer": {"state": "unknown", "git_error": "fatal: " + "x" * 500},
    }
    err_txt = step.render_text(long_err)
    assert _parse_footer(err_txt)[0] == len(err_txt.encode("utf-8")) <= 2000

    # Stop event when a recorded file changed marks step_answer moved and falls back.
    _write(repo, "other/mod.py", SPRAWL_PARTIAL + "# extra\n")
    stop_moved = step.run(step.StepEvent("stop", repo, None))
    assert stop_moved.step_answer == step.StepAnswerState(state="moved", moved_files=("other/mod.py",))
    assert stop_moved.coverage_source == "none"

    # Silent step with fresh answer returns coverage_source "none" cleanly.
    repo_clean = _build_repo(tmp_path / "clean_fresh", with_last_run=False)
    _write(repo_clean, "calc/grade.py", CLEAN_GRADE + "# comment only\n")
    assert main(["step-coverage", "--repo", str(repo_clean)]) == 0
    capsys.readouterr()
    clean_res = step.run(step.StepEvent("end", repo_clean, None, ("calc/grade.py",)))
    assert clean_res.outcome == "silent" and clean_res.coverage_source == "none"
    assert clean_res.step_answer == step.StepAnswerState(state="fresh")

    # Stop event with fresh answer that matches no stop findings keeps fallback.
    repo_unmatched_stop = _build_repo(tmp_path / "unmatched_stop", with_last_run=False, extra_scope=True)
    _write(repo_unmatched_stop, "calc/grade.py", CLEAN_GRADE + "# comment only\n")
    assert main(["step-coverage", "--repo", str(repo_unmatched_stop)]) == 0
    capsys.readouterr()
    _write(repo_unmatched_stop, "other/mod.py", SPRAWL_PARTIAL)
    stop_unmatched = step.run(step.StepEvent("stop", repo_unmatched_stop, None))
    assert stop_unmatched.coverage_source == "none"
    assert stop_unmatched.step_answer == step.StepAnswerState(state="fresh")

    # Multi-root step combining a templated root and a non-templated root.
    repo_plain = _build_repo(tmp_path / "plain_root", template=None, with_last_run=False)
    _apply_partial_sprawl(repo_plain)
    multi = step.run(step.StepEvent(
        "end", tmp_path, None,
        (str(repo / "calc" / "grade.py"), str(repo_plain / "calc" / "grade.py")),
    ))
    assert multi.step_answer is not None and multi.commands == {"step_coverage": "crapkit step-coverage"}

    # Pure render_text edge: loaded=False with empty uncovered_changed_lines, and empty moved_files.
    edge_unloaded = {
        **doc,
        "roots": [{
            **doc["roots"][0],
            "functions": [{
                **doc["roots"][0]["functions"][0],
                "loaded": False,
                "uncovered_changed_lines": [],
            }],
        }],
    }
    assert "    no test loads this file\n" in step.render_text(edge_unloaded)
    empty_moved = {**doc, "coverage_source": "last_run", "step_answer": {"state": "moved", "moved_files": []}}
    assert "earlier tree (run `crapkit step-coverage`)" in step.render_text(empty_moved)


def test_step_json_payloads_with_mission_6_match_agent_fields_schema(tmp_path, capsys, monkeypatch):
    """Every key printed by `step --json` with mission-6 on is declared in `agent_fields.PAYLOADS`."""
    monkeypatch.setattr(invocation, "_self", lambda: "crapkit")
    declared = {f.key: f for f in agent_fields.FIELDS if f.payload == "step --json"}

    def walk(obj, prefix=""):
        if isinstance(obj, dict):
            for k, v in obj.items():
                key = f"{prefix}.{k}" if prefix else k
                yield key, v
                yield from walk(v, key)
        elif isinstance(obj, list):
            for item in obj:
                yield f"{prefix}[]", item
                yield from walk(item, f"{prefix}[]")

    for state in ("fresh", "fresh_unloaded", "moved", "unknown", "expired", "none"):
        repo = _build_repo(tmp_path / f"schema_{state}", with_last_run=True)
        _prepare_delivery_state(repo, state, monkeypatch)
        capsys.readouterr()
        rel = "calc/unloaded.py" if state == "fresh_unloaded" else "calc/grade.py"
        code, out, err = _run_cli(repo, capsys, "step", "--path", rel, "--json")
        assert (code, err) == (0, "")
        doc = json.loads(out)
        for key, value in walk(doc):
            assert key in declared, f"undeclared key {key!r} in state={state}"
            types = declared[key].types
            ok = (
                (value is None and "null" in types)
                or (isinstance(value, bool) and "boolean" in types)
                or (type(value) is int and ("integer" in types or "number" in types))
                or (isinstance(value, float) and "number" in types)
                or (isinstance(value, str) and "string" in types)
                or (isinstance(value, list) and "array" in types)
                or (isinstance(value, dict) and "object" in types)
            )
            assert ok, f"type mismatch for {key}={value!r}, expected {types}"


# --- 6. Onboarding walkthrough on demo fixture with [crapkit.step_coverage] --


def test_demo_fixture_walkthrough_with_step_coverage_template(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(invocation, "_self", lambda: "crapkit")
    repo = tmp_path / "demo_m6"
    shutil.copytree(DEMO_FIXTURE, repo)
    _write(repo, ".gitignore", ".crapkit/\n.coverage\n__pycache__/\n.pytest_cache/\n")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "core.autocrlf", "false")
    _write(repo, "crapkit.toml", _toml(MEASURE))
    _commit(repo, "base")

    # Add a breaching function with a partial test, measure step-coverage, then inspect packet.
    base_grade = (repo / "calc" / "grade.py").read_text(encoding="utf-8")
    _write(repo, "calc/grade.py", base_grade + "\n\n" + SPRAWL_PARTIAL)
    _write(repo, "tests/test_sprawl.py", TEST_SPRAWL)

    code, _, err = _run_cli(repo, capsys, "step-coverage")
    assert code == 0, err

    code, fresh_packet, err = _run_cli(repo, capsys, "step", "--path", "calc/grade.py")
    assert code == 0, err
    assert "coverage: step" in fresh_packet
    assert "changed lines no test ran:" in fresh_packet
    assert "cov " in fresh_packet and "%" in fresh_packet

    # Edit calc/grade.py -> packet marks the step answer as for an earlier tree.
    _write(repo, "calc/grade.py", base_grade + "\n\n" + SPRAWL_PARTIAL + "# post-measure edit\n")
    code, moved_packet, err = _run_cli(repo, capsys, "step", "--path", "calc/grade.py")
    assert code == 0, err
    assert "earlier tree" in moved_packet
    assert "calc/grade.py" in moved_packet
    assert "crapkit step-coverage" in moved_packet


# --- 7. Accuracy: three independent checks (answer, full coverage, coverage.py JSON) ---


def test_step_coverage_accuracy_matches_answer_full_coverage_and_coveragepy_oracle(
    tmp_path, capsys, monkeypatch,
):
    """Three checks on the same tree:
    1. step.run cov and crap equal `step-coverage --json`'s row;
    2. step.run cov and crap equal a full `crapkit coverage` run on the same tree;
    3. `coverage json` run independently on the same tree reports the exact same
       executed and missing lines inside the touched function.
    """
    monkeypatch.setattr(invocation, "_self", lambda: "crapkit")
    repo = _build_repo(tmp_path / "accuracy", with_last_run=False)
    _apply_partial_sprawl(repo)

    # Check 1: step-coverage --json vs step.run
    code, sc_out, err = _run_cli(repo, capsys, "step-coverage", "--json")
    assert code == 0, err
    sc_row = next(r for r in json.loads(sc_out)["functions"] if r["function"] == "sprawl( n )")

    step_res = step.run(step.StepEvent("end", repo, None, ("calc/grade.py",)))
    step_fn = next(fn for fn in step_res.roots[0].functions if fn.handle == "sprawl( n )")

    assert step_res.coverage_source == "step"
    assert step_fn.cov == sc_row["cov"]
    assert step_fn.crap == sc_row["crap"]
    assert list(step_fn.uncovered_changed_lines) == sc_row["uncovered_changed_lines"]
    assert step_fn.loaded is True

    # Check 2: full `crapkit coverage` on the exact same tree
    code, _, err = _run_cli(repo, capsys, "coverage")
    assert code == 0, err
    code, brief_out, err = _run_cli(repo, capsys, "brief", "calc/grade.py", "sprawl( n )", "--json")
    assert code == 0, err
    brief_scored = json.loads(brief_out)["scored"]

    assert step_fn.cov == brief_scored["cov"]
    assert step_fn.crap == brief_scored["crap"]

    # Check 3: independent coverage.py oracle (`coverage run` + `coverage json`, read with json)
    oracle_json = tmp_path / "oracle.json"
    env = {**os.environ, "COVERAGE_PROCESS_CONFIG": "", "COV_CORE_DATAFILE": ""}
    subprocess.run(
        [sys.executable, "-m", "coverage", "run", "--branch", "--source=calc", "-m", "pytest", "-q"],
        cwd=repo, check=True, capture_output=True, text=True, env=env,
    )
    subprocess.run(
        [sys.executable, "-m", "coverage", "json", "-q", "-o", str(oracle_json)],
        cwd=repo, check=True, capture_output=True, text=True, env=env,
    )
    oracle = json.loads(oracle_json.read_text(encoding="utf-8"))
    grade_entry = next(
        val for key, val in oracle["files"].items()
        if key.replace("\\", "/").endswith("calc/grade.py")
    )
    sprawl_oracle = grade_entry["functions"]["sprawl"]
    # Every line of sprawl is new (changed since HEAD), so missing_lines in coverage.py's
    # function report equals step_fn.uncovered_changed_lines, and executed_lines is disjoint.
    oracle_missing = sorted(sprawl_oracle["missing_lines"])
    oracle_executed = sorted(sprawl_oracle["executed_lines"])
    assert list(step_fn.uncovered_changed_lines) == oracle_missing
    assert set(step_fn.uncovered_changed_lines).isdisjoint(oracle_executed)
    assert len(oracle_executed) > 0 and len(oracle_missing) > 0


# --- 8. Fresh step-coverage re-judges ratchet marks before classifying -------


def _claude_stop_run(repo: Path, capsys, monkeypatch, session_id: str) -> tuple[int, str, str]:
    payload = {
        "session_id": session_id,
        "transcript_path": str(repo / ".claude" / "transcript.jsonl"),
        "cwd": str(repo),
        "permission_mode": "default",
        "hook_event_name": "Stop",
        "stop_hook_active": False,
    }
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    code = main(["claude-hook", "--protocol", "2"])
    out = capsys.readouterr()
    return code, out.out, out.err


def _read_mark(repo: Path, prefix: str) -> float:
    text = (repo / "crapkit-ratchet.tsv").read_text(encoding="utf-8")
    return float(next(ln.split("\t")[2] for ln in text.splitlines() if prefix in ln))


def test_fresh_step_coverage_bringing_marked_function_under_mark_clears_stop_and_end(
    tmp_path, capsys, monkeypatch,
):
    monkeypatch.setattr(invocation, "_self", lambda: "crapkit")
    repo = _build_repo(tmp_path / "under_mark", with_last_run=False)
    _apply_partial_sprawl(repo)
    _commit(repo, "commit partial sprawl")
    assert main(["coverage", "--repo", str(repo)]) == 0
    assert main(["ratchet", "seed", "--reason", "seed sprawl", "--repo", str(repo)]) == 0
    capsys.readouterr()
    mark = _read_mark(repo, "sprawl(")
    assert mark > 9.0

    # Add an 8th branch (ccn 8 -> 9): stale last-run coverage pushes CRAP over mark.
    sprawl_nine = SPRAWL_PARTIAL.replace(
        "    return n\n",
        "    if n == 8:\n        return 80\n    return n\n",
    )
    _write(repo, "calc/grade.py", CLEAN_GRADE + "\n\n" + sprawl_nine)

    # Before fresh step-coverage: Stop blocks and End advises unproven_rise.
    stop_before = step.run(step.StepEvent("stop", repo, None))
    assert stop_before.outcome == "advice"
    assert stop_before.coverage_source == "last_run"
    assert stop_before.roots[0].functions[0].finding == "marked_rise"

    code, out, err = _claude_stop_run(repo, capsys, monkeypatch, "s-before-under")
    assert (code, err) == (0, "")
    assert json.loads(out)["decision"] == "block"

    end_before = step.run(step.StepEvent("end", repo, "s-recover", ("calc/grade.py",)))
    assert end_before.outcome == "advice"
    assert end_before.roots[0].functions[0].finding == "unproven_rise"

    # Cover every branch of sprawl (cov = 1.0 -> crap = 9.0 <= mark) and run step-coverage.
    full_test = (
        TEST_GRADE_BASE
        + "\nfrom calc.grade import sprawl\n\n"
        + "def test_sprawl_all():\n"
        + "".join(f"    assert sprawl({i}) == {i * 10}\n" for i in range(1, 9))
        + "    assert sprawl(99) == 99\n"
    )
    _write(repo, "tests/test_grade.py", full_test)
    assert main(["step-coverage", "--repo", str(repo)]) == 0
    capsys.readouterr()

    # After fresh step-coverage: Stop is silent (no false-positive block) and End clears.
    stop_after = step.run(step.StepEvent("stop", repo, None))
    assert stop_after.outcome == "silent"
    assert stop_after.roots[0].functions == ()
    assert stop_after.coverage_source == "step"
    assert stop_after.step_answer == step.StepAnswerState(state="fresh")

    code, out, err = _claude_stop_run(repo, capsys, monkeypatch, "s-after-under")
    assert (code, out, err) == (0, "", "")

    end_after = step.run(step.StepEvent("end", repo, None, ("calc/grade.py",)))
    assert end_after.outcome == "silent"
    assert end_after.roots[0].functions == ()
    assert end_after.coverage_source == "step"

    # Session history reports back_under carrying the fresh step-coverage numbers.
    end_sess = step.run(step.StepEvent("end", repo, "s-recover", ("calc/grade.py",)))
    assert end_sess.outcome == "advice"
    assert end_sess.coverage_source == "step"
    fn_back = end_sess.roots[0].functions[0]
    assert fn_back.finding == "back_under"
    assert fn_back.cov == 1.0 and fn_back.crap == 9.0 and fn_back.crap_bounds is None
    assert fn_back.loaded is True

    # Without a snapshot store, fresh step-coverage still pardons cleanly on Stop.
    (repo / ".crapkit" / "crap.sqlite").unlink()
    stop_nostore = step.run(step.StepEvent("stop", repo, None))
    assert stop_nostore.outcome == "silent"
    assert stop_nostore.roots[0].functions == ()
    assert stop_nostore.coverage_source == "step"
    assert stop_nostore.store is None


def test_fresh_step_coverage_dropping_marked_function_past_mark_triggers_stop_and_end(
    tmp_path, capsys, monkeypatch,
):
    monkeypatch.setattr(invocation, "_self", lambda: "crapkit")
    repo = _build_repo(tmp_path / "past_mark", with_last_run=False)
    high_test = (
        TEST_GRADE_BASE
        + "\nfrom calc.grade import sprawl\n\n"
        + "def test_sprawl_most():\n"
        + "".join(f"    assert sprawl({i}) == {i * 10}\n" for i in range(1, 6))
    )
    _write(repo, "calc/grade.py", CLEAN_GRADE + "\n\n" + SPRAWL_PARTIAL)
    _write(repo, "tests/test_grade.py", high_test)
    _commit(repo, "commit well-tested sprawl")
    assert main(["coverage", "--repo", str(repo)]) == 0
    assert main(["ratchet", "seed", "--reason", "seed sprawl", "--repo", str(repo)]) == 0
    capsys.readouterr()
    mark = _read_mark(repo, "sprawl(")
    assert 8.0 < mark < 72.0

    # Touch inside sprawl keeping ccn == 8, and drop tests so real coverage falls to 0% (crap 72.0 > mark).
    touched_sprawl = SPRAWL_PARTIAL.replace("    if n == 7:\n", "    # edit\n    if n == 7:\n", 1)
    _write(repo, "calc/grade.py", CLEAN_GRADE + "\n\n" + touched_sprawl)
    _write(repo, "tests/test_grade.py", TEST_GRADE_BASE)

    # Before fresh step-coverage: last-run still shows high coverage and ccn did not rise -> silent.
    assert step.run(step.StepEvent("stop", repo, None)).outcome == "silent"
    code, out, err = _claude_stop_run(repo, capsys, monkeypatch, "s-before-past")
    assert (code, out, err) == (0, "", "")
    assert step.run(step.StepEvent("end", repo, None, ("calc/grade.py",))).outcome == "silent"

    # Measure real step-coverage (cov == 0.0, crap == 72.0 > mark).
    assert main(["step-coverage", "--repo", str(repo)]) == 0
    capsys.readouterr()

    # After fresh step-coverage: Stop blocks and End reports a proven marked_rise.
    stop_after = step.run(step.StepEvent("stop", repo, None))
    assert stop_after.outcome == "advice"
    assert stop_after.coverage_source == "step"
    assert stop_after.step_answer == step.StepAnswerState(state="fresh")
    stop_fn = stop_after.roots[0].functions[0]
    assert stop_fn.finding == "marked_rise"
    assert stop_fn.cov == 0.0 and stop_fn.crap == 72.0 and stop_fn.crap_bounds is None
    assert stop_fn.mark == pytest.approx(mark)
    assert stop_fn.loaded is True

    code, out, err = _claude_stop_run(repo, capsys, monkeypatch, "s-after-past")
    assert (code, err) == (0, "")
    obj = json.loads(out)
    assert obj["decision"] == "block"
    assert "sprawl( n )" in obj["reason"]
    assert f"{mark:.4f}" in obj["reason"]
    assert "coverage: step" in obj["reason"]

    end_after = step.run(step.StepEvent("end", repo, None, ("calc/grade.py",)))
    assert end_after.outcome == "advice"
    assert end_after.coverage_source == "step"
    end_fn = end_after.roots[0].functions[0]
    assert end_fn.finding == "marked_rise"
    assert end_fn.base_ccn is None
    assert end_fn.cov == 0.0 and end_fn.crap == 72.0 and end_fn.crap_bounds is None
    assert end_fn.mark == pytest.approx(mark)

    # Without a snapshot store, fresh step-coverage still triggers Stop block on marked_rise.
    (repo / ".crapkit" / "crap.sqlite").unlink()
    stop_nostore = step.run(step.StepEvent("stop", repo, None))
    assert stop_nostore.outcome == "advice"
    assert stop_nostore.coverage_source == "step"
    assert stop_nostore.store is None
    assert stop_nostore.roots[0].functions[0].finding == "marked_rise"
    assert stop_nostore.roots[0].functions[0].crap == 72.0


def test_fresh_step_coverage_judges_carried_mark_before_classifying_stop_and_end(
    tmp_path, capsys, monkeypatch,
):
    monkeypatch.setattr(invocation, "_self", lambda: "crapkit")
    repo = _build_repo(tmp_path / "carried_mark", with_last_run=False)
    _apply_partial_sprawl(repo)
    _commit(repo, "commit partial sprawl")
    assert main(["coverage", "--repo", str(repo)]) == 0
    assert main(["ratchet", "seed", "--reason", "seed sprawl", "--repo", str(repo)]) == 0
    capsys.readouterr()
    mark = _read_mark(repo, "sprawl(")
    assert 8.0 < mark < 72.0

    # Rename signature (carried mark) and cover all branches -> carried pardon, Stop silent.
    renamed = SPRAWL_PARTIAL.replace("def sprawl(n):", "def sprawl(n, extra=0):")
    full_test = (
        TEST_GRADE_BASE
        + "\nfrom calc.grade import sprawl\n\n"
        + "def test_sprawl_all():\n"
        + "".join(f"    assert sprawl({i}) == {i * 10}\n" for i in range(1, 8))
        + "    assert sprawl(99) == 99\n"
    )
    _write(repo, "calc/grade.py", CLEAN_GRADE + "\n\n" + renamed)
    _write(repo, "tests/test_grade.py", full_test)
    assert main(["step-coverage", "--repo", str(repo)]) == 0
    capsys.readouterr()

    stop_ok = step.run(step.StepEvent("stop", repo, None))
    assert stop_ok.outcome == "silent" and stop_ok.coverage_source == "step"
    assert stop_ok.roots[0].functions[0].finding == "carried"
    assert stop_ok.roots[0].functions[0].carried_from == "sprawl( n )"
    assert stop_ok.roots[0].functions[0].crap == 8.0

    end_ok = step.run(step.StepEvent("end", repo, None, ("calc/grade.py",)))
    assert end_ok.outcome == "silent" and end_ok.coverage_source == "step"
    assert end_ok.roots[0].functions[0].finding == "carried"
    assert end_ok.roots[0].functions[0].carried_from == "sprawl( n )"

    # Drop tests so carried function exceeds mark (crap 72.0 > mark) -> Stop blocks & End advises.
    _write(repo, "tests/test_grade.py", TEST_GRADE_BASE)
    assert main(["step-coverage", "--repo", str(repo)]) == 0
    capsys.readouterr()

    stop_bad = step.run(step.StepEvent("stop", repo, None))
    assert stop_bad.outcome == "advice" and stop_bad.coverage_source == "step"
    assert stop_bad.roots[0].functions[0].finding == "marked_rise"
    assert stop_bad.roots[0].functions[0].carried_from == "sprawl( n )"
    assert stop_bad.roots[0].functions[0].crap == 72.0

    end_bad = step.run(step.StepEvent("end", repo, None, ("calc/grade.py",)))
    assert end_bad.outcome == "advice" and end_bad.coverage_source == "step"
    assert end_bad.roots[0].functions[0].finding == "marked_rise"
    assert end_bad.roots[0].functions[0].carried_from == "sprawl( n )"
    assert end_bad.roots[0].functions[0].crap == 72.0


def test_coverage_and_ratchet_seed_close_snapshot_store_without_gc(tmp_path, capsys):
    """CLI commands close SnapshotStore deterministically so Windows can unlink
    `.crapkit/crap.sqlite` immediately even with cyclic GC disabled."""
    repo = _build_repo(tmp_path / "deterministic_close", with_last_run=False)
    _apply_partial_sprawl(repo)
    _commit(repo, "commit partial sprawl")
    was_enabled = gc.isenabled()
    gc.disable()
    try:
        assert main(["inventory", "--repo", str(repo)]) == 0
        assert main(["coverage", "--repo", str(repo)]) == 0
        assert main(["ratchet", "seed", "--reason", "seed sprawl", "--repo", str(repo)]) == 0
        assert main(["rescore", "calc/grade.py", "--repo", str(repo)]) == 0
        capsys.readouterr()
        db_path = repo / ".crapkit" / "crap.sqlite"
        assert db_path.is_file()
        db_path.unlink()
        assert not db_path.exists()
    finally:
        if was_enabled:
            gc.enable()
