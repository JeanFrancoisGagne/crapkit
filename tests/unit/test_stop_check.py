"""Unit, differential, variation, accuracy and walkthrough tests for the stop check.

Covers:
- Loop safety: `stop_hook_active: true`, one block per session, second Stop silent.
- Differential against `rescore --gate --json`: clean, breach, unread, claimed non-UTF-8,
  marked rise (mission-3, both ccn > mark and stale CRAP > mark), carried mark (mission-4).
- 30 dirty files: 25 judged, omitted count of 5 named in Stop reason and step JSON.
- Variations: `stop_check = false`, protocol 1 Stop silence, importer Stop silence
  (Cursor, VS Code, Copilot CLI), missing/empty/needs-migration/unreadable store
  (judges with ccn bound, never migrates store), `crapkit step --event stop --json`,
  process spy proving no test suite or coverage runs.
- Accuracy: gate case table through `step.run(kind="stop")`, differential vs
  `rescore --gate --json`, and hand fixture.
- Demo-fixture walkthrough: leave a breach, stop, read block, fix, stop again.
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

import crapkit
from crapkit import invocation, step
from crapkit.cli import main
from crapkit.config import load_config_text
from crapkit.store import SnapshotStore
from name_bytes import ANY_BYTE_NAMES

ROOT = Path(__file__).resolve().parents[2]
DEMO_FIXTURE = ROOT / "tools" / "demo" / "fixture"

TOML = """[crapkit]
target = 6

[[scope]]
name = "calc"
paths = ["calc"]
languages = ["python"]
"""

CLEAN = "def grade(n):\n    if n > 1:\n        return n + 1\n    return n\n"
_BRANCHES = "".join(f"    if n == {i}:\n        n += {i}\n" for i in range(1, 8))
BREACH = f"def sprawl(n):\n{_BRANCHES}    return n\n"
SEVEN = BREACH.replace("    if n == 7:\n        n += 7\n", "")
BROKEN = "def cut(a,\n        b"


def _classify(sig: str, branches: int) -> str:
    return (f"def classify({sig}):\n"
            + "".join(f"    if a == {n}:\n        return {n}\n" for n in range(branches))
            + "    return b\n")


def _child_env(extra: dict[str, str | None] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    src = str(Path(crapkit.__file__).resolve().parent.parent)
    env["PYTHONPATH"] = os.pathsep.join(p for p in (src, env.get("PYTHONPATH", "")) if p)
    for key, val in (extra or {}).items():
        if val is None:
            env.pop(key, None)
        else:
            env[key] = val
    return env


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True,
                          text=True, encoding="utf-8")
    return done.stdout


def _write(repo: Path, rel: str, text: str) -> Path:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def _commit(repo: Path, msg: str = "base") -> None:
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", msg)


def _repo(root: Path, *, toml: str = TOML, source: str = CLEAN, edited: str | None = BREACH) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "core.autocrlf", "false")
    _write(root, "crapkit.toml", toml)
    _write(root, ".gitignore", ".crapkit/\n.coverage\n__pycache__/\n")
    _write(root, "calc/grade.py", source)
    _commit(root)
    if edited is not None:
        _write(root, "calc/grade.py", edited)
    return root


def _demo_repo_with_lane(repo: Path) -> Path:
    shutil.copytree(DEMO_FIXTURE, repo)
    _write(repo, ".gitignore", ".crapkit/\n.coverage\n__pycache__/\n")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "core.autocrlf", "false")
    py = sys.executable.replace("\\", "/")
    toml = (
        '[crapkit]\n'
        'target = 6\n\n'
        '[[scope]]\n'
        'name = "calc"\n'
        'paths = ["calc"]\n'
        'languages = ["python"]\n\n'
        '[[lane]]\n'
        'name = "py"\n'
        f'command = "{py} -m pytest -q --cov=calc --cov-branch --cov-report=json:.crapkit/cov/py.json"\n'
        'artifact = ".crapkit/cov/py.json"\n'
        'parser = "coveragepy"\n'
        'scopes = ["calc"]\n'
        'container_ok = true\n'
    )
    _write(repo, "crapkit.toml", toml)
    _commit(repo)
    return repo


def _claude_stop_payload(repo: Path, *, session_id: str = "stop-sess",
                         stop_hook_active: bool = False) -> dict:
    return {
        "session_id": session_id,
        "transcript_path": str(repo / ".claude" / "transcript.jsonl"),
        "cwd": str(repo),
        "permission_mode": "default",
        "hook_event_name": "Stop",
        "stop_hook_active": stop_hook_active,
    }


def _run_hook(payload: dict, cwd: Path, *, protocol: str = "2") -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "crapkit", "claude-hook", "--protocol", protocol],
        input=json.dumps(payload),
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=_child_env(),
        timeout=120,
    )


def _run_cli(repo: Path, *argv: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "crapkit", *argv, "--repo", str(repo)],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=_child_env(),
        timeout=120,
    )


# --- loop safety --------------------------------------------------------------


def test_stop_loop_safety_active_flag_and_blocks_at_most_once_per_session(tmp_path):
    repo = _repo(tmp_path / "loop")

    # stop_hook_active: true always goes through silently
    active = _run_hook(_claude_stop_payload(repo, session_id="S-loop", stop_hook_active=True), tmp_path)
    assert (active.returncode, active.stdout, active.stderr) == (0, "", "")

    # First Stop on a breaching tree blocks once with decision="block" and packet text
    first = _run_hook(_claude_stop_payload(repo, session_id="S-loop", stop_hook_active=False), tmp_path)
    assert (first.returncode, first.stderr) == (0, "")
    obj = json.loads(first.stdout)
    assert obj["decision"] == "block"
    assert "sprawl( n )" in obj["reason"]
    assert "packet:" in obj["reason"]

    # Step state records the block
    state_file = repo / ".crapkit" / "steps" / "S-loop.json"
    assert state_file.is_file()
    saved = json.loads(state_file.read_text(encoding="utf-8"))
    assert saved.get("stop_blocked") is True

    # Second Stop in the same session without stop_hook_active exits 0 silently
    second = _run_hook(_claude_stop_payload(repo, session_id="S-loop", stop_hook_active=False), tmp_path)
    assert (second.returncode, second.stdout, second.stderr) == (0, "", "")

    # An end edit after the block preserves stop_blocked=True in state
    _write(repo, "calc/grade.py", BREACH + "\n# touched\n")
    step.run(step.StepEvent("end", repo, "S-loop", ("calc/grade.py",)))
    third = _run_hook(_claude_stop_payload(repo, session_id="S-loop", stop_hook_active=False), tmp_path)
    assert (third.returncode, third.stdout, third.stderr) == (0, "", "")


def test_stop_blocks_even_after_post_tool_use_already_advised_same_ccn(tmp_path):
    """PostToolUse records ccn 8 in step state; Stop must still block when the
    breach remains on disk rather than suppressing it as history.status == 'same'."""
    repo = _repo(tmp_path / "after_edit")
    end_res = step.run(step.StepEvent("end", repo, "S-after", ("calc/grade.py",)))
    assert end_res.outcome == "advice"

    done = _run_hook(_claude_stop_payload(repo, session_id="S-after"), tmp_path)
    assert (done.returncode, done.stderr) == (0, "")
    obj = json.loads(done.stdout)
    assert obj["decision"] == "block"
    assert "sprawl( n )" in obj["reason"]


# --- differential against rescore --gate --json -------------------------------


def _setup_measured_tree(repo: Path, *, source: str = CLEAN, marks: str | None = None,
                         cc_only: bool = False) -> Path:
    toml = (
        '[crapkit]\ntarget = 6\n\n[[scope]]\nname = "calc"\npaths = ["calc"]\n'
        'languages = ["python"]\n'
    )
    if cc_only:
        toml += "coverage_optional = true\n"
    else:
        py = sys.executable.replace("\\", "/")
        toml += (
            '\n[[lane]]\nname = "py"\n'
            f'command = "{py} -m pytest -q --cov=calc --cov-branch --cov-report=json:.crapkit/cov/py.json"\n'
            'artifact = ".crapkit/cov/py.json"\nparser = "coveragepy"\nscopes = ["calc"]\ncontainer_ok = true\n'
        )
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "core.autocrlf", "false")
    _write(repo, "crapkit.toml", toml)
    _write(repo, ".gitignore", ".crapkit/\n.coverage\n__pycache__/\n")
    _write(repo, "calc/grade.py", source)
    if not cc_only:
        _write(repo, "tests/test_grade.py",
               "from calc.grade import *\n\ndef test_smoke():\n    assert True\n")
    if marks is not None:
        _write(repo, "crapkit-ratchet.tsv", marks)
    _commit(repo)
    cov = _run_cli(repo, "coverage")
    assert cov.returncode == 0, cov.stderr
    return repo


def _case_clean(repo: Path) -> tuple[str, list[str]]:
    _setup_measured_tree(repo, cc_only=True)
    return "pass", ["calc/grade.py"]


def _case_breach(repo: Path) -> tuple[str, list[str]]:
    _setup_measured_tree(repo, cc_only=True)
    _write(repo, "calc/grade.py", BREACH)
    return "block_breach", ["calc/grade.py"]


def _case_unread(repo: Path) -> tuple[str, list[str]]:
    _setup_measured_tree(repo, cc_only=True)
    _write(repo, "calc/grade.py", BROKEN)
    return "block_unread", ["calc/grade.py"]


def _case_non_utf8(repo: Path) -> tuple[str, list[str]]:
    _setup_measured_tree(repo, cc_only=True)
    bad = os.fsdecode(b"calc/caf\xe9.py")
    (repo / bad).write_text(BREACH, encoding="utf-8", newline="\n")
    return "block_non_utf8", [bad]


def _case_marked_rise(repo: Path) -> tuple[str, list[str]]:
    marks = "# crapkit-analysis=14 lizard=1.24.0\n# crapkit-keys=1\npath\tlong_name\tcrap\ncalc/grade.py\tsprawl( n )\t7.0000\n"
    _setup_measured_tree(repo, source=SEVEN, marks=marks, cc_only=True)
    _write(repo, "calc/grade.py", BREACH)
    return "block_marked_rise", ["calc/grade.py"]


def _case_carried_mark(repo: Path) -> tuple[str, list[str]]:
    marks = "# crapkit-analysis=14 lizard=1.24.0\n# crapkit-keys=1\npath\tlong_name\tcrap\ncalc/grade.py\tclassify( a , b )\t7.0000\n"
    _setup_measured_tree(repo, source=_classify("a, b", 6), marks=marks, cc_only=True)
    _write(repo, "calc/grade.py", _classify("a, b, c=None", 6))
    return "pass_carried", ["calc/grade.py"]


@pytest.mark.parametrize("builder", [
    pytest.param(_case_clean, id="clean"),
    pytest.param(_case_breach, id="one_breach"),
    pytest.param(_case_unread, id="one_unread"),
    pytest.param(_case_non_utf8, id="claimed_non_utf8", marks=[ANY_BYTE_NAMES]),
    pytest.param(_case_marked_rise, id="marked_rise"),
    pytest.param(_case_carried_mark, id="carried_mark"),
])
def test_stop_differential_against_rescore_gate_json(builder, tmp_path):
    """Stop verdict matches `rescore --gate --json` across all six trees."""
    repo = tmp_path / "diff"
    expected_kind, files = builder(repo)

    stop_done = _run_hook(_claude_stop_payload(repo, session_id="S-diff"), tmp_path)
    gate_done = _run_cli(repo, "rescore", *files, "--gate", "--json")

    assert (stop_done.returncode, stop_done.stderr) == (0, "")
    gate_doc = json.loads(gate_done.stdout)

    if expected_kind == "pass":
        assert stop_done.stdout == ""
        assert gate_done.returncode == 0 and gate_doc["gate"]["ok"] is True
    elif expected_kind == "pass_carried":
        assert stop_done.stdout == ""
        assert gate_done.returncode == 0 and gate_doc["gate"]["ok"] is True
        assert gate_doc["gate"]["carried"] and "carries the mark" in gate_done.stderr
    elif expected_kind == "block_breach":
        obj = json.loads(stop_done.stdout)
        assert obj["decision"] == "block" and "sprawl( n )" in obj["reason"]
        assert gate_done.returncode == 6 and gate_doc["gate"]["ok"] is False
        assert any(b["key_name"] == "sprawl( n )" for b in gate_doc["gate"]["breaches"])
    elif expected_kind == "block_unread":
        obj = json.loads(stop_done.stdout)
        assert obj["decision"] == "block" and "could not be judged:" in obj["reason"]
        assert "calc/grade.py" in obj["reason"]
        assert gate_done.returncode == 6 and gate_doc["gate"]["unread_files"]
    elif expected_kind == "block_non_utf8":
        obj = json.loads(stop_done.stdout)
        assert obj["decision"] == "block"
        assert "not UTF-8" in obj["reason"] and "rename it" in obj["reason"]
        assert gate_done.returncode == 3
        assert "not UTF-8" in gate_doc["error"]["message"] and "rename it" in gate_doc["error"]["message"]
    elif expected_kind == "block_marked_rise":
        obj = json.loads(stop_done.stdout)
        assert obj["decision"] == "block" and "7.0000" in obj["reason"]
        assert gate_done.returncode == 6 and gate_doc["gate"]["ok"] is False


def test_stop_uses_last_run_coverage_to_match_rescore_gate_on_marked_and_carried(tmp_path):
    """With a measured run in the store, Stop judges marked and carried functions
    over the last run's coverage just like `rescore --gate`."""
    repo = _demo_repo_with_lane(tmp_path / "cov_diff")
    # Add a partially covered function with ccn 8 (cov ~ 0.5 -> CRAP ~ 16.0).
    base_grade = (repo / "calc" / "grade.py").read_text(encoding="utf-8")
    fn_src = _classify("a, b", 7)
    _write(repo, "calc/grade.py", base_grade + "\n\n" + fn_src)
    _write(repo, "tests/test_classify.py",
           "from calc.grade import classify\n\ndef test_c():\n    assert classify(0, 1) == 0\n"
           "    assert classify(1, 1) == 1\n    assert classify(2, 1) == 2\n")
    _commit(repo, "add classify")
    cov = _run_cli(repo, "coverage")
    assert cov.returncode == 0, cov.stderr
    seed = _run_cli(repo, "ratchet", "seed", "--reason", "seed classify")
    assert seed.returncode == 0, seed.stderr

    # Read seeded mark for classify( a , b )
    marks_text = (repo / "crapkit-ratchet.tsv").read_text(encoding="utf-8")
    mark_val = float(next(ln.split("\t")[2] for ln in marks_text.splitlines() if "classify(" in ln))

    # 1. Signature edit keeping ccn 8: carried coverage -> CRAP == mark -> both PASS!
    _write(repo, "calc/grade.py", base_grade + "\n\n" + _classify("a, b, c=None", 7))
    stop_carry = _run_hook(_claude_stop_payload(repo, session_id="S-c1"), tmp_path)
    gate_carry = _run_cli(repo, "rescore", "calc/grade.py", "--gate", "--json")
    assert stop_carry.stdout == "" and gate_carry.returncode == 0, (stop_carry.stdout, gate_carry.stderr)

    # 2. Add a branch so stale CRAP > mark while ccn (9) <= mark: both BLOCK/EXIT 6!
    assert mark_val > 9.0
    _write(repo, "calc/grade.py", base_grade + "\n\n" + _classify("a, b", 8))
    stop_rise = _run_hook(_claude_stop_payload(repo, session_id="S-c2"), tmp_path)
    gate_rise = _run_cli(repo, "rescore", "calc/grade.py", "--gate", "--json")
    assert gate_rise.returncode == 6
    obj = json.loads(stop_rise.stdout)
    assert obj["decision"] == "block"
    assert f"{mark_val:.4f}" in obj["reason"]


# --- 30 dirty files cap -------------------------------------------------------


def test_stop_caps_at_25_dirty_files_and_names_the_other_5(tmp_path):
    repo = _repo(tmp_path / "thirty", edited=None)
    for i in range(30):
        _write(repo, f"calc/f{i:02d}.py", BREACH)

    res = step.run(step.StepEvent("stop", repo, "S-30"))
    assert len(res.roots) == 1
    assert len(res.roots[0].files) == 25
    assert res.omitted_files == 5
    assert [f.path for f in res.roots[0].files] == [f"calc/f{i:02d}.py" for i in range(25)]

    done = _run_hook(_claude_stop_payload(repo, session_id="S-30-hook"), tmp_path)
    assert (done.returncode, done.stderr) == (0, "")
    obj = json.loads(done.stdout)
    assert obj["decision"] == "block"
    assert "5 more changed file(s) not judged (cap 25)" in obj["reason"]


# --- variations: stop_check=false, protocol 1, importers, store states --------


def test_stop_check_false_silences_stop_and_drops_notice_stop_line(tmp_path):
    toml_off = TOML.replace("target = 6", "target = 6\nstop_check = false")
    repo = _repo(tmp_path / "off", toml=toml_off)

    done = _run_hook(_claude_stop_payload(repo, session_id="S-off"), tmp_path)
    assert (done.returncode, done.stdout, done.stderr) == (0, "", "")

    res = step.run(step.StepEvent("stop", repo, "S-off"))
    assert res.outcome == "silent" and res.roots == ()

    notice = step.session_notice(load_config_text(toml_off))
    assert "at stop" not in notice.lower()


def test_protocol_1_stop_payload_stays_silent(tmp_path):
    repo = _repo(tmp_path / "p1")
    done = _run_hook(_claude_stop_payload(repo, session_id="S-p1"), tmp_path, protocol="1")
    assert (done.returncode, done.stdout, done.stderr) == (0, "", "")


@pytest.mark.parametrize("harness,payload_fn", [
    ("cursor", lambda repo: {
        "conversation_id": "5b1c2d3e-4f50-6172-8394-a5b6c7d8e9f0",
        "generation_id": "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0",
        "hook_event_name": "stop",
        "cursor_version": "2026.09.23-86fc751",
        "workspace_roots": [str(repo)],
        "cwd": str(repo),
        "status": "completed",
        "loop_count": 0,
    }),
    ("vscode", lambda repo: {
        "timestamp": "2026-09-25T17:00:51.656Z",
        "hook_event_name": "Stop",
        "session_id": "6f8a1d2e-0b3c-4d5e-8f90-1a2b3c4d5e6f",
        "transcript_path": str(repo / ".transcript.jsonl"),
        "cwd": str(repo),
        "stop_hook_active": False,
    }),
    ("copilot", lambda repo: {
        "hook_event_name": "Stop",
        "timestamp": "2026-09-25T17:00:51.656Z",
        "cwd": str(repo),
        "reason": "complete",
    }),
])
def test_importers_stop_payloads_stay_silent_on_breaching_tree(tmp_path, harness, payload_fn):
    repo = _repo(tmp_path / f"imp_{harness}")

    # Confirm Claude Code blocks on this same tree
    claude = _run_hook(_claude_stop_payload(repo, session_id=f"S-claude-{harness}"), tmp_path)
    assert json.loads(claude.stdout)["decision"] == "block"

    # Importer payload must exit 0 with empty stdout and stderr
    imp = _run_hook(payload_fn(repo), tmp_path)
    assert (imp.returncode, imp.stdout, imp.stderr) == (0, "", "")


def test_stop_with_no_store_or_needs_migration_store_uses_ccn_bound_and_never_migrates(tmp_path):
    # 1. No store at all
    repo_none = _repo(tmp_path / "no_store")
    res_none = step.run(step.StepEvent("stop", repo_none, "S-none"))
    assert res_none.outcome == "advice"
    assert res_none.coverage_source == "none"
    assert res_none.store == "missing"
    assert res_none.roots[0].functions[0].crap_bounds == step.StepBounds(low=8.0, high=72.0)
    assert not (repo_none / ".crapkit" / "crap.sqlite").exists()

    # 2. Store that needs migration: bytes stay identical
    repo_mig = _repo(tmp_path / "mig_store")
    db = repo_mig / ".crapkit" / "crap.sqlite"
    db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE runs (id INTEGER PRIMARY KEY, commit_sha TEXT)")
    conn.commit()
    conn.close()
    before = db.read_bytes()

    res_mig = step.run(step.StepEvent("stop", repo_mig, "S-mig"))
    assert db.read_bytes() == before
    assert res_mig.outcome == "advice"
    assert res_mig.coverage_source == "none"
    assert res_mig.store == "needs-migration"
    assert res_mig.roots[0].functions[0].crap_bounds == step.StepBounds(low=8.0, high=72.0)


def test_crapkit_step_event_stop_json_returns_advice_when_it_would_block(tmp_path, capsys):
    repo = _repo(tmp_path / "step_stop")
    code = main(["step", "--event", "stop", "--repo", str(repo), "--json"])
    doc = json.loads(capsys.readouterr().out)

    assert code == 0
    assert (doc["schema"], doc["status"], doc["exit"], doc["event"], doc["outcome"]) == (
        2, "ok", 0, "stop", "advice")
    assert doc["roots"][0]["functions"][0]["handle"] == "sprawl( n )"


def test_stop_process_spy_runs_no_test_suite_and_no_coverage(tmp_path):
    repo = _repo(tmp_path / "spy")
    probe = (
        "import io, json, subprocess, sys\n"
        "from contextlib import redirect_stdout\n"
        "spawns = []\n"
        "orig_popen, orig_run = subprocess.Popen, subprocess.run\n"
        "def rec_popen(argv, *a, **kw):\n"
        "    spawns.append(list(argv) if isinstance(argv, (list, tuple)) else [str(argv)])\n"
        "    return orig_popen(argv, *a, **kw)\n"
        "def rec_run(argv, *a, **kw):\n"
        "    spawns.append(list(argv) if isinstance(argv, (list, tuple)) else [str(argv)])\n"
        "    return orig_run(argv, *a, **kw)\n"
        "subprocess.Popen, subprocess.run = rec_popen, rec_run\n"
        "from crapkit.cli import main\n"
        "buf = io.StringIO()\n"
        "with redirect_stdout(buf):\n"
        "    code = main(['claude-hook', '--protocol', '2'])\n"
        "print(json.dumps({'code': code, 'out': buf.getvalue(), 'spawns': spawns}))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", probe],
        input=json.dumps(_claude_stop_payload(repo, session_id="S-spy")),
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=_child_env(),
        check=True,
        timeout=120,
    )
    info = json.loads(done.stdout.splitlines()[-1])
    assert info["code"] == 0
    assert json.loads(info["out"])["decision"] == "block"
    assert info["spawns"], "expected git calls to read dirty tree"
    for argv in info["spawns"]:
        cmd = " ".join(argv).lower()
        assert Path(argv[0]).stem.lower() == "git", f"unexpected non-git spawn: {argv}"
        assert "pytest" not in cmd and "coverage" not in cmd and "verify" not in cmd


# --- demo-fixture walkthrough -------------------------------------------------


def test_demo_fixture_walkthrough_breach_stop_block_fix_stop_pass(tmp_path):
    """Demo-fixture walkthrough: leave a breach, let the session stop, read the
    block, fix it, stop again."""
    repo = _demo_repo_with_lane(tmp_path / "walkthrough")
    grade_path = repo / "calc" / "grade.py"
    clean_text = grade_path.read_text(encoding="utf-8")

    # 1. Leave a breach on calc/grade.py
    _write(repo, "calc/grade.py", clean_text + "\n\n" + BREACH)

    # 2. Let the session stop -> blocked with the step packet naming sprawl( n )
    blocked = _run_hook(_claude_stop_payload(repo, session_id="walkthrough-1"), tmp_path)
    assert (blocked.returncode, blocked.stderr) == (0, "")
    obj = json.loads(blocked.stdout)
    assert obj["decision"] == "block"
    assert "sprawl( n )" in obj["reason"]
    assert "crapkit advisory:" in obj["reason"]

    # 3. Fix the breach (restore clean function under ceiling)
    _write(repo, "calc/grade.py", clean_text + "\n\ndef helper(n):\n    return n + 1\n")

    # 4. Stop again -> passes cleanly (both in same session and in a fresh session)
    after_same = _run_hook(_claude_stop_payload(repo, session_id="walkthrough-1"), tmp_path)
    assert (after_same.returncode, after_same.stdout, after_same.stderr) == (0, "", "")

    after_fresh = _run_hook(_claude_stop_payload(repo, session_id="walkthrough-2"), tmp_path)
    assert (after_fresh.returncode, after_fresh.stdout, after_fresh.stderr) == (0, "", "")


# --- edge coverage and gate case table accuracy -------------------------------


def test_stop_edge_paths_no_config_empty_store_git_errors_and_state_validation(tmp_path, monkeypatch):
    """Covers no-config silence, empty store ccn-only fallback, gitio/SourcePatch
    errors, invalid session in record_stop_block, and corrupt stop_blocked field."""
    from crapkit import gitio
    from crapkit.errors import GitError

    # 1. No crapkit.toml at or above cwd -> silent, no error
    plain = tmp_path / "no_toml"
    plain.mkdir()
    res_plain = step.run(step.StepEvent("stop", plain, "S-none"))
    assert res_plain.outcome == "silent" and res_plain.roots == ()

    # 2. Invalid session in record_stop_block is a safe no-op
    step.record_stop_block(res_plain, "bad session id")
    assert step.stop_already_blocked(plain, "bad session id") is False

    # 3. Corrupt non-boolean stop_blocked in state JSON resets cleanly
    repo = _repo(tmp_path / "edge")
    st = step.StepState(repo, "S-corrupt")
    st.path.parent.mkdir(parents=True, exist_ok=True)
    st.path.write_text('{"version": 1, "session": "S-corrupt", "files": {}, "steps": [], "stop_blocked": "yes"}',
                       encoding="utf-8")
    assert st.stop_blocked() is False

    # 4. Empty store (0 runs) falls back to ccn-only bound without migrating
    db = repo / ".crapkit" / "crap.sqlite"
    db.parent.mkdir(parents=True, exist_ok=True)
    SnapshotStore(db).close()
    res_empty = step.run(step.StepEvent("stop", repo, "S-empty"))
    assert res_empty.outcome == "advice" and res_empty.coverage_source == "none" and res_empty.store is None
    assert res_empty.roots[0].functions[0].crap_bounds == step.StepBounds(low=8.0, high=72.0)

    # 5. SourcePatch raising GitError -> unread file quoting git
    monkeypatch.setattr(gitio, "SourcePatch",
                        lambda *a, **kw: (_ for _ in ()).throw(GitError(f"git diff failed in {repo}: fatal: boom")))
    res_sp = step.run(step.StepEvent("stop", repo, "S-sp"))
    assert res_sp.outcome == "unjudged"
    assert "git diff HEAD -- calc/grade.py: fatal: boom" in res_sp.roots[0].files[0].reason

    # 6. gitio.status_names raising GitError -> silent
    monkeypatch.setattr(gitio, "status_names",
                        lambda root: (_ for _ in ()).throw(GitError("git status failed")))
    res_st = step.run(step.StepEvent("stop", repo, "S-st"))
    assert res_st.outcome == "silent" and res_st.roots == ()


def test_stop_gate_case_table_accuracy(tmp_path):
    """Gate module case table through `step.run(kind='stop')`: over_ceiling,
    pardoned, marked_rise, unproven_rise, carried, unread."""
    # over_ceiling
    r_over = _repo(tmp_path / "gt_over")
    assert step.run(step.StepEvent("stop", r_over, None)).roots[0].functions[0].finding == "over_ceiling"

    # pardoned
    r_pardon = _repo(tmp_path / "gt_pardon")
    _write(r_pardon, "crapkit-ratchet.tsv",
           "# crapkit-analysis=14 lizard=1.24.0\n# crapkit-keys=1\npath\tlong_name\tcrap\ncalc/grade.py\tsprawl( n )\t72.0000\n")
    res_p = step.run(step.StepEvent("stop", r_pardon, None))
    assert res_p.outcome == "silent" and res_p.roots[0].functions == ()

    # marked_rise
    r_mr = _repo(tmp_path / "gt_mr")
    _write(r_mr, "crapkit-ratchet.tsv",
           "# crapkit-analysis=14 lizard=1.24.0\n# crapkit-keys=1\npath\tlong_name\tcrap\ncalc/grade.py\tsprawl( n )\t7.0000\n")
    assert step.run(step.StepEvent("stop", r_mr, None)).roots[0].functions[0].finding == "marked_rise"

    # unproven_rise (no store, ccn 7 -> 8 under mark 10.0)
    r_ur = _repo(tmp_path / "gt_ur", source=SEVEN, edited=None)
    _write(r_ur, "crapkit-ratchet.tsv",
           "# crapkit-analysis=14 lizard=1.24.0\n# crapkit-keys=1\npath\tlong_name\tcrap\ncalc/grade.py\tsprawl( n )\t10.0000\n")
    _commit(r_ur, "seed")
    _write(r_ur, "calc/grade.py", BREACH)
    fn_ur = step.run(step.StepEvent("stop", r_ur, None)).roots[0].functions[0]
    assert (fn_ur.finding, fn_ur.base_ccn, fn_ur.ccn) == ("unproven_rise", 7, 8)

    # carried
    r_c = _repo(tmp_path / "gt_carry", toml=TOML + "coverage_optional = true\n",
                source=_classify("a, b", 6), edited=None)
    _write(r_c, "crapkit-ratchet.tsv",
           "# crapkit-analysis=14 lizard=1.24.0\n# crapkit-keys=1\npath\tlong_name\tcrap\ncalc/grade.py\tclassify( a , b )\t7.0000\n")
    _commit(r_c, "seed carry")
    _write(r_c, "calc/grade.py", _classify("a, b, c=None", 6))
    res_c = step.run(step.StepEvent("stop", r_c, None))
    assert res_c.outcome == "silent" and res_c.roots[0].functions[0].finding == "carried"

    # unread
    r_un = _repo(tmp_path / "gt_unread", edited=BROKEN)
    res_un = step.run(step.StepEvent("stop", r_un, None))
    assert res_un.outcome == "unjudged" and res_un.roots[0].files[0].state == "unread"
