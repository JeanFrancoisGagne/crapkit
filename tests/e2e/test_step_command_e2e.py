"""End-to-end tests for `crapkit step`, its goldens, and its differentials.

Covers:
- Every golden under `tests/goldens/step/` run through `crapkit step --json`
  and `crapkit step` (plain text).
- Parametrized differential: for every golden matching a protocol-1 golden,
  `step.run`'s advisory functions equal what `claude-hook --protocol 1` names.
- Staged coherence: on each golden tree with the edit staged, `step.run`'s
  advisory functions match `hook-precommit`'s findings.
- Direct lizard ccn verification for every function named in the step goldens.
- CLI flags and edge cases: missing `--path` (exit 3), `--event start|stop`,
  no `crapkit.toml` (silent, no git spawn, no lizard import), unparseable
  `crapkit.toml` (exit 3 and schema 2 error envelope), `--help` text,
  byte-identical repeatability, and the demo-fixture walkthrough.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import lizard
import pytest

import crapkit
from conftest import child_env, cli_runner
from crapkit import step
from crapkit.keys import split_ordinal
from name_bytes import ANY_BYTE_NAMES
import test_claude_hook_e2e as ch

run_cli = cli_runner(spawn=True)
PY = sys.executable
ROOT = Path(__file__).resolve().parents[2]
GOLDENS = ROOT / "tests" / "goldens" / "step"
CLAUDE_GOLDENS = ROOT / "tests" / "goldens" / "claude_hook"
DEMO_FIXTURE = ROOT / "tools" / "demo" / "fixture"

TRUNCATED_PY = "def cut(a,\n        b"
PY_TOML = '[crapkit]\ntarget = 6\n\n[[scope]]\nname = "src"\npaths = ["src"]\nlanguages = ["python"]\n'
_ROW = re.compile(r"^  ccn (?:\S+ -> )?\s*\d+  \S+:\d+  (.+?)(?:  mark \d+\.\d{4}(?: \(carried from .+\))?)?$")


def _fx_git_failure(repo: Path) -> None:
    ch.measured(repo)
    (repo / ".git" / "index").write_bytes(b"DIRC garbage")


def _fx_unread_file(repo: Path) -> None:
    ch.init(repo)
    ch.write(repo, "crapkit.toml", PY_TOML)
    ch.write(repo, "src/cut.py", "def ok(x):\n    return x\n")
    ch.commit(repo)
    ch.write(repo, "src/cut.py", TRUNCATED_PY)


FIXTURES = {**ch.FIXTURES, "git_failure": _fx_git_failure, "unread_file": _fx_unread_file}
NEEDS = {"any_byte_names": ANY_BYTE_NAMES}


def _goldens() -> list[dict]:
    files = sorted(GOLDENS.glob("*.json"))
    assert files, f"no step goldens under {GOLDENS}"
    docs = [json.loads(p.read_text(encoding="utf-8")) for p in files]
    return [doc for doc in docs if "steps" not in doc]


CASES = _goldens()
PARAMS = [pytest.param(g, id=g["case"], marks=[NEEDS[g["needs"]]] if "needs" in g else [])
          for g in CASES]
DIFF_PARAMS = [pytest.param(g, id=g["case"], marks=[NEEDS[g["needs"]]] if "needs" in g else [])
               for g in CASES if "claude_hook_golden" in g]


def _child_overrides() -> dict:
    src = str(Path(crapkit.__file__).resolve().parent.parent)
    inherited = os.environ.get("PYTHONPATH", "")
    return {"PYTHONPATH": os.pathsep.join(p for p in (src, inherited) if p),
            "CRAPKIT_OVERRIDE_REASON": None}


def _built(golden: dict, tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    FIXTURES[golden["fixture"]](repo)
    return repo


def _normalize(doc: dict, repo: Path) -> dict:
    repo_posix = repo.resolve().as_posix()
    out = json.loads(json.dumps(doc))
    for item in out.get("roots", []):
        if item["root"] == repo_posix:
            item["root"] = "{REPO}"
        elif item["root"].startswith(repo_posix + "/"):
            item["root"] = "{REPO}" + item["root"][len(repo_posix):]
    return out


def _named(text: str) -> list[str]:
    return [m.group(1) for m in map(_ROW.match, text.splitlines()) if m]


def _step_argv(golden: dict, repo: Path, *extra: str) -> list[str]:
    ev = golden["event"]
    cwd = repo / ev["cwd_sub"] if ev.get("cwd_sub") else repo
    argv = ["step", "--event", ev["kind"], "--repo", str(cwd)]
    if ev.get("session") is not None:
        argv.extend(["--session", ev["session"]])
    for rel in ev["paths"]:
        argv.extend(["--path", rel])
    argv.extend(extra)
    return argv


# --- step goldens: JSON and text ----------------------------------------------


@pytest.mark.parametrize("golden", PARAMS)
def test_step_json_matches_golden(golden: dict, tmp_path):
    repo = _built(golden, tmp_path)
    done = run_cli(tmp_path, *_step_argv(golden, repo, "--json"), timeout=300,
                   encoding="utf-8", errors="replace", env_extra=_child_overrides())

    assert done.returncode == 0, done.stderr
    actual = _normalize(json.loads(done.stdout), repo)
    if golden["case"] == "git_failure":
        # Different git versions vary slightly in wording for corrupt index; assert git's fatal message
        assert actual["outcome"] == "unjudged"
        reason = actual["roots"][0]["files"][0]["reason"]
        assert reason.startswith("git diff HEAD -- calc/grade.py: fatal:")
        assert "index" in reason
        actual["roots"][0]["files"][0]["reason"] = golden["expect"]["roots"][0]["files"][0]["reason"]
    assert actual == golden["expect"], golden["why"]


@pytest.mark.parametrize("golden", PARAMS)
def test_step_text_is_silent_or_ascii_and_matches_outcome(golden: dict, tmp_path):
    repo = _built(golden, tmp_path)
    done = run_cli(tmp_path, *_step_argv(golden, repo), timeout=300,
                   encoding="utf-8", errors="replace", env_extra=_child_overrides())

    assert done.returncode == 0, done.stderr
    assert done.stdout.isascii(), done.stdout
    outcome = golden["expect"]["outcome"]
    if outcome == "silent":
        assert done.stdout == ""
    elif outcome == "advice":
        assert "crapkit advisory:" in done.stdout
        for root in golden["expect"]["roots"]:
            for fn in root["functions"]:
                if fn["finding"] != "carried":
                    assert fn["handle"] in done.stdout
    else:
        assert "could not be judged:" in done.stdout


# --- differential vs claude-hook protocol 1 -----------------------------------


@pytest.mark.parametrize("golden", DIFF_PARAMS)
def test_step_names_the_same_functions_as_claude_hook_protocol_1(golden: dict, tmp_path):
    """Parametrized differential: for every step golden matching a protocol-1 golden,
    step.run names the same advisory functions as claude-hook protocol 1."""
    repo_step = _built(golden, tmp_path / "step")
    repo_hook = _built(golden, tmp_path / "hook")
    p1 = json.loads((CLAUDE_GOLDENS / golden["claude_hook_golden"]).read_text(encoding="utf-8"))

    ev = golden["event"]
    step_res = step.run(step.StepEvent(ev["kind"], repo_step, ev.get("session"), tuple(ev["paths"])))
    hook_done = ch.run_hook(p1, repo_hook, tmp_path / "hook")

    step_funcs = sorted(
        split_ordinal(fn.handle)[0] if fn.finding == "over_ceiling" else fn.handle
        for r in step_res.roots for fn in r.functions if fn.finding != "carried"
    )
    hook_funcs = sorted(_named(hook_done.stderr))
    assert step_funcs == hook_funcs, (golden["case"], step_res, hook_done.stderr)
    if step_res.outcome == "silent":
        assert hook_done.returncode == 0 and hook_done.stderr == ""
    else:
        assert hook_done.returncode == 2


# --- differential vs hook-precommit on staged edits ---------------------------


COHERENCE_CASES = [
    g for g in CASES
    if g["case"] in {
        "scoped_breach", "comment_only_edit", "untracked_breach", "marked_breach",
        "marked_past_mark", "marked_rise", "marked_comment_edit", "carried_mark",
        "carried_rise", "twin_ambiguity",
    }
]


@pytest.mark.parametrize("golden", COHERENCE_CASES, ids=lambda g: g["case"])
def test_step_agrees_with_hook_precommit_when_edit_is_staged(golden: dict, tmp_path):
    """On each golden tree with the edit staged, step.run and hook-precommit name
    the same functions (breaches, marked rises and warnings)."""
    repo = _built(golden, tmp_path)
    ch.git(repo, "add", "-A")

    ev = golden["event"]
    step_res = step.run(step.StepEvent(ev["kind"], repo, ev.get("session"), tuple(ev["paths"])))
    gate_done = run_cli(repo, "hook-precommit", timeout=300, encoding="utf-8",
                        errors="replace", env_extra=_child_overrides())

    step_funcs = sorted(
        split_ordinal(fn.handle)[0] if fn.finding == "over_ceiling" else fn.handle
        for r in step_res.roots for fn in r.functions if fn.finding != "carried"
    )
    gate_funcs = sorted(_named(gate_done.stdout + "\n" + gate_done.stderr))
    assert step_funcs == gate_funcs, (golden["case"], step_funcs, gate_done.stdout, gate_done.stderr)


# --- direct lizard ccn hand-check on step goldens -----------------------------


@pytest.mark.parametrize("golden", [g for g in CASES if any(r["functions"] for r in g["expect"]["roots"])],
                         ids=lambda g: g["case"])
def test_step_golden_ccn_matches_lizard_directly(golden: dict, tmp_path):
    """Every function ccn in a step golden equals lizard run directly on the file."""
    repo = _built(golden, tmp_path)
    for r in golden["expect"]["roots"]:
        root_dir = Path(r["root"].replace("{REPO}", str(repo)))
        for fn in r["functions"]:
            source = (root_dir / fn["path"]).read_text(encoding="utf-8")
            analysis = lizard.analyze_file.analyze_source_code(fn["path"], source)
            by_line = {item.start_line: item.cyclomatic_complexity for item in analysis.function_list}
            assert fn["line"] in by_line, (golden["case"], fn, by_line)
            assert fn["ccn"] == by_line[fn["line"]], (golden["case"], fn, by_line)


# --- CLI behavior, errors, help, repeatability and demo walkthrough -----------


def test_step_without_path_is_silent_without_config_and_judges_dirty_files_with_config(tmp_path):
    """Turn-hook mode: `crapkit step` without `--path` exits 0 silent with no
    crapkit.toml, and judges dirty scored files when a config sits at or above cwd."""
    empty = tmp_path / "empty"
    empty.mkdir()
    plain = run_cli(empty, "step", timeout=300, encoding="utf-8",
                    errors="replace", env_extra=_child_overrides())
    assert (plain.returncode, plain.stdout, plain.stderr) == (0, "", "")

    as_json = run_cli(empty, "step", "--json", timeout=300, encoding="utf-8",
                      errors="replace", env_extra=_child_overrides())
    assert as_json.returncode == 0
    doc = json.loads(as_json.stdout)
    assert (doc["schema"], doc["status"], doc["exit"], doc["outcome"], doc["roots"]) == (
        2, "ok", 0, "silent", [])

    repo, base = _demo_repo(tmp_path / "demo_turn")
    ch.write(repo, "calc/grade.py", base + "\n" + ch.BREACH)
    turn = run_cli(repo, "step", "--json", "--session", "S", timeout=300,
                   encoding="utf-8", errors="replace", env_extra=_child_overrides())
    assert turn.returncode == 0, turn.stderr
    turn_doc = json.loads(turn.stdout)
    assert (turn_doc["outcome"], turn_doc["session"], turn_doc["step"]) == ("advice", "S", 1)
    assert turn_doc["roots"][0]["functions"][0]["handle"] == "sprawl( n )"


def test_step_unparseable_toml_exits_3_and_json_prints_error_envelope(tmp_path):
    repo = tmp_path / "bad"
    repo.mkdir()
    (repo / "crapkit.toml").write_text("[crapkit\nbroken = true\n", encoding="utf-8")
    (repo / "a.py").write_text("def f():\n    return 1\n", encoding="utf-8")

    plain = run_cli(repo, "step", "--path", "a.py", timeout=300, encoding="utf-8",
                    errors="replace", env_extra=_child_overrides())
    assert plain.returncode == 3 and "crapkit.toml" in plain.stderr and plain.stdout == ""

    as_json = run_cli(repo, "step", "--path", "a.py", "--json", timeout=300, encoding="utf-8",
                      errors="replace", env_extra=_child_overrides())
    assert as_json.returncode == 3
    doc = json.loads(as_json.stdout)
    assert (doc["schema"], doc["status"], doc["exit"], doc["error"]["kind"]) == (2, "error", 3, "config")
    assert "crapkit.toml" in doc["error"]["message"]


def test_step_no_toml_cli_prints_nothing_starts_no_git_and_imports_no_lizard(tmp_path):
    repo = tmp_path / "plain"
    repo.mkdir()
    ch.init(repo)
    ch.write(repo, "x.py", ch.BREACH)
    probe = (
        "import io, json, subprocess, sys\n"
        "from contextlib import redirect_stdout, redirect_stderr\n"
        "spawns = []\n"
        "orig_popen, orig_run = subprocess.Popen, subprocess.run\n"
        "def rec_popen(*a, **kw):\n"
        "    spawns.append(a[0])\n"
        "    return orig_popen(*a, **kw)\n"
        "def rec_run(*a, **kw):\n"
        "    spawns.append(a[0])\n"
        "    return orig_run(*a, **kw)\n"
        "subprocess.Popen, subprocess.run = rec_popen, rec_run\n"
        "from crapkit.cli import main\n"
        "out, err = io.StringIO(), io.StringIO()\n"
        "with redirect_stdout(out), redirect_stderr(err):\n"
        f"    code = main(['step', '--path', 'x.py', '--repo', {str(repo)!r}])\n"
        "print(json.dumps({'code': code, 'stdout': out.getvalue(), 'stderr': err.getvalue(), "
        "'spawns': len(spawns), 'lizard': 'lizard' in sys.modules}))\n"
    )
    done = subprocess.run([PY, "-c", probe], cwd=tmp_path, capture_output=True, text=True,
                          encoding="utf-8", env=child_env(_child_overrides()), check=True)

    assert json.loads(done.stdout.splitlines()[-1]) == {
        "code": 0, "stdout": "", "stderr": "", "spawns": 0, "lizard": False}


def test_step_help_names_mode_events_path_and_exits(tmp_path):
    done = run_cli(tmp_path, "step", "--help", timeout=300, encoding="utf-8",
                   errors="replace", env_extra=_child_overrides())

    assert done.returncode == 0
    text = " ".join(done.stdout.split())
    assert text.isascii()
    assert "Advisory: judges only the functions one agent step changed" in text
    assert "start opens a session" in text
    assert "end judges the functions the step changed" in text
    assert "stop closes a session" in text
    assert "(repo-relative or absolute; read from the working directory); without it, the step judges what changed in the tree" in text
    assert "Exit 0" in text and "2 a usage error" in text and "3 crapkit.toml" in text


def test_step_two_runs_print_identical_bytes(tmp_path):
    repo = tmp_path / "repo"
    ch.measured(repo)

    first = run_cli(repo, "step", "--path", "calc/grade.py", "--json", timeout=300,
                    encoding="utf-8", errors="replace", env_extra=_child_overrides())
    second = run_cli(repo, "step", "--path", "calc/grade.py", "--json", timeout=300,
                     encoding="utf-8", errors="replace", env_extra=_child_overrides())

    assert first.returncode == second.returncode == 0
    assert first.stdout == second.stdout


def _sprawl(branches: int, note: str = "") -> str:
    comment = f"    # {note}\n" if note else ""
    body = "".join(f"    if n == {i}:\n        n += {i}\n" for i in range(1, branches + 1))
    return f"def sprawl(n):\n{comment}{body}    return n\n"


def _demo_repo(path: Path) -> tuple[Path, str]:
    shutil.copytree(DEMO_FIXTURE, path)
    ch.write(path, "crapkit.toml", ch.TOML)
    ch.write(path, ".gitignore", ".crapkit/\n")
    ch.git(path, "init", "-q", "-b", "main")
    ch.commit(path)
    base = (path / "calc" / "grade.py").read_text(encoding="utf-8")
    return path, base


def test_session_3_steps_golden_json_text_and_stateless_agreement(tmp_path):
    """Golden 3-step session on the demo fixture: step 1 new (ccn 12), step 2
    changed (ccn 8, was 12 at step 1), step 3 back under (ccn 4, was 8 at step 2).
    Checks JSON exactness, lizard ccn agreement, stateless step equality, and
    plain-text single-print per measurement."""
    golden = json.loads((GOLDENS / "session_3_steps.json").read_text(encoding="utf-8"))
    repo_json, base = _demo_repo(tmp_path / "demo_json")
    repo_text, _ = _demo_repo(tmp_path / "demo_text")
    session = golden["session"]
    rel = golden["path"]

    printed_blocks: list[str] = []
    for item in golden["steps"]:
        source = base + "\n" + _sprawl(item["branches"])
        ch.write(repo_json, rel, source)
        ch.write(repo_text, rel, source)

        # JSON run with session
        done = run_cli(repo_json, "step", "--json", "--session", session, "--path", rel,
                       timeout=300, encoding="utf-8", errors="replace", env_extra=_child_overrides())
        assert done.returncode == 0, done.stderr
        actual = _normalize(json.loads(done.stdout), repo_json)
        assert actual == item["expect"], item["label"]

        # Direct lizard ccn hand-check
        analysis = lizard.analyze_file.analyze_source_code(rel, source)
        by_line = {fn.start_line: fn.cyclomatic_complexity for fn in analysis.function_list}
        fn_row = actual["roots"][0]["functions"][0]
        assert by_line[fn_row["line"]] == fn_row["ccn"]

        # Stateless step --json equality on active findings
        stateless = run_cli(repo_json, "step", "--json", "--path", rel,
                            timeout=300, encoding="utf-8", errors="replace", env_extra=_child_overrides())
        assert stateless.returncode == 0, stateless.stderr
        stateless_doc = json.loads(stateless.stdout)
        active_stateful = [
            (f["path"], f["line"], f["handle"], f["ccn"], f["finding"])
            for f in actual["roots"][0]["functions"] if f["finding"] != "back_under"
        ]
        active_stateless = [
            (f["path"], f["line"], f["handle"], f["ccn"], f["finding"])
            for f in stateless_doc["roots"][0]["functions"]
        ]
        assert active_stateful == active_stateless

        # Plain-text run with session
        text_done = run_cli(repo_text, "step", "--session", session, "--path", rel,
                            timeout=300, encoding="utf-8", errors="replace", env_extra=_child_overrides())
        assert text_done.returncode == 0, text_done.stderr
        assert text_done.stdout.isascii()
        if text_done.stdout.strip():
            printed_blocks.append(text_done.stdout)

    assert len(printed_blocks) == 3
    assert "new" in printed_blocks[0]
    assert "was 12 at step 1" in printed_blocks[1]
    assert "back under" in printed_blocks[2]
    loc = re.compile(r"calc/grade\.py:\d+")
    for block in printed_blocks:
        assert len(loc.findall(block)) == 1


def test_demo_fixture_walkthrough(tmp_path):
    """Onboarding walkthrough on tools/demo/fixture: edit calc/grade.py past the
    ceiling, run `crapkit step --path calc/grade.py` for the head line, add
    `--json` to read the function row, and confirm 5 edits leaving ccn unchanged
    produce 1 block through `crapkit step --session`, not 5."""
    repo, base = _demo_repo(tmp_path / "demo")
    ch.write(repo, "calc/grade.py", base + "\n" + ch.BREACH)

    text = run_cli(repo, "step", "--path", "calc/grade.py", timeout=300,
                   encoding="utf-8", errors="replace", env_extra=_child_overrides())
    assert text.returncode == 0, text.stderr
    assert text.stdout.splitlines()[0] == "crapkit advisory: 1 function(s) over ceiling 6 in calc/grade.py"

    as_json = run_cli(repo, "step", "--path", "calc/grade.py", "--json", timeout=300,
                      encoding="utf-8", errors="replace", env_extra=_child_overrides())
    assert as_json.returncode == 0, as_json.stderr
    doc = json.loads(as_json.stdout)
    assert doc["outcome"] == "advice"
    row = doc["roots"][0]["functions"][0]
    assert (row["path"], row["handle"], row["ccn"], row["finding"]) == (
        "calc/grade.py", "sprawl( n )", 8, "over_ceiling")

    # 5 edits leaving ccn unchanged print 1 block in session mode, not 5
    blocks = []
    for edit in range(1, 6):
        ch.write(repo, "calc/grade.py", base + "\n" + _sprawl(7, note=f"edit {edit}"))
        res = run_cli(repo, "step", "--session", "walkthrough", "--path", "calc/grade.py",
                      timeout=300, encoding="utf-8", errors="replace", env_extra=_child_overrides())
        assert res.returncode == 0, res.stderr
        if res.stdout.strip():
            blocks.append(res.stdout)
    assert len(blocks) == 1
    assert "crapkit advisory: 1 function(s) over ceiling 6 in calc/grade.py" in blocks[0]
