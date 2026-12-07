"""Tree walk for Bash events and pathless `crapkit step` (ADR 0005).

Tests at the public seam (`step.run`, `step.render_text`, `crapkit step`,
`crapkit claude-hook`):
- No-git/no-lizard seam gate: Bash payload with no crapkit.toml at or above cwd
  (stopping at `.git`) starts zero git processes and imports no lizard.
- Config-location variations: config at cwd, config above cwd, config only below
  cwd (Bash silent, Edit advises), dual root + nested configs with distinct
  ceilings, and linked worktrees whose `.git` is a file.
- Multi-language Bash (TypeScript heredoc ccn 7 under protocol 2 and protocol 1).
- 30 changed files: 25 judged in sorted order, and the text names the other 5.
- Shell dedup and 12-second mtime window vs pathless turn events.
- Windows drive-letter and MSYS cwd spellings.
- Accuracy: Bash vs Edit verdict equality, and nearest-config ceiling equality
  with `rescore --gate` from that config root.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

import crapkit
from crapkit import gitio, invocation, step
from crapkit.cli import claude_hook, main

ROOT = Path(__file__).resolve().parents[2]
DEMO_FIXTURE = ROOT / "tools" / "demo" / "fixture"
PY = sys.executable

CLEAN_PY = "def grade(n):\n    if n > 1:\n        return n + 1\n    return n\n"
_PY_BRANCHES = "".join(f"    if n == {i}:\n        n += {i}\n" for i in range(1, 8))
BREACH_PY = f"def sprawl(n):\n{_PY_BRANCHES}    return n\n"

# TypeScript ccn 7 (6 ifs + 1 base): breaches ceiling 6 and ceiling 4.
TS_CCN7 = (
    "export function classify(n: number): number {\n"
    "  if (n === 1) { return 1; }\n"
    "  if (n === 2) { return 2; }\n"
    "  if (n === 3) { return 3; }\n"
    "  if (n === 4) { return 4; }\n"
    "  if (n === 5) { return 5; }\n"
    "  if (n === 6) { return 6; }\n"
    "  return 0;\n"
    "}\n"
)

# TypeScript ccn 5 (4 ifs + 1 base): breaches ceiling 4 (web), passes ceiling 6 (root).
TS_CCN5 = (
    "export function narrow(n: number): number {\n"
    "  if (n === 1) { return 1; }\n"
    "  if (n === 2) { return 2; }\n"
    "  if (n === 3) { return 3; }\n"
    "  if (n === 4) { return 4; }\n"
    "  return 0;\n"
    "}\n"
)

PY_TOML = '[crapkit]\ntarget = 6\n\n[[scope]]\nname = "calc"\npaths = ["calc"]\nlanguages = ["python"]\n'
TS_TOML = '[crapkit]\ntarget = 6\n\n[[scope]]\nname = "src"\npaths = ["src"]\nlanguages = ["typescript"]\n'
WEB_TOML_4 = '[crapkit]\ntarget = 4\n\n[[scope]]\nname = "web"\npaths = ["src"]\nlanguages = ["typescript"]\n'
LIB_TOML_6 = '[crapkit]\ntarget = 6\n\n[[scope]]\nname = "lib"\npaths = ["lib"]\nlanguages = ["python"]\n'


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True,
                         text=True, encoding="utf-8")
    return res.stdout


def _write(repo: Path, rel: str, text: str) -> Path:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def _commit(repo: Path, msg: str = "base") -> None:
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", msg)


def _init(repo: Path) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "core.autocrlf", "false")
    return repo


def _child_env() -> dict[str, str]:
    env = dict(os.environ)
    src = str(Path(crapkit.__file__).resolve().parent.parent)
    env["PYTHONPATH"] = os.pathsep.join(p for p in (src, env.get("PYTHONPATH", "")) if p)
    return env


def _bash_payload(cwd: Path | str, command: str = "cat > src/a.ts <<'EOF'\nEOF",
                  session: str | None = "sess-bash") -> dict:
    payload: dict = {
        "hook_event_name": "PostToolUse",
        "tool_name": "Bash",
        "cwd": str(cwd),
        "tool_input": {"command": command},
        "tool_response": {"stdout": "", "stderr": "", "interrupted": False},
    }
    if session is not None:
        payload["session_id"] = session
    return payload


def _edit_payload(cwd: Path | str, file_path: Path | str, session: str | None = "sess-bash") -> dict:
    payload: dict = {
        "hook_event_name": "PostToolUse",
        "tool_name": "Edit",
        "cwd": str(cwd),
        "tool_input": {"file_path": str(file_path)},
        "tool_response": {"filePath": str(file_path), "success": True},
    }
    if session is not None:
        payload["session_id"] = session
    return payload


def _run_hook_inproc(monkeypatch, capsys, payload: dict, protocol: str = "2") -> tuple[int, str, str]:
    import io

    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    code = main(["claude-hook", "--protocol", protocol])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _probe_no_spawn(argv: list[str], cwd: Path, stdin_text: str = "") -> dict:
    """Run `crapkit.cli.main(argv)` in a fresh interpreter recording spawns and imports."""
    script = (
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
        f"sys.stdin = io.StringIO({stdin_text!r})\n"
        "from crapkit.cli import main\n"
        "out, err = io.StringIO(), io.StringIO()\n"
        "with redirect_stdout(out), redirect_stderr(err):\n"
        f"    code = main({argv!r})\n"
        "print(json.dumps({'code': code, 'stdout': out.getvalue(), 'stderr': err.getvalue(),\n"
        "                  'spawns': len(spawns), 'lizard': 'lizard' in sys.modules,\n"
        "                  'gitio': 'crapkit.gitio' in sys.modules,\n"
        "                  'analyze': 'crapkit.analyze' in sys.modules}))\n"
    )
    done = subprocess.run([PY, "-c", script], cwd=cwd, capture_output=True, text=True,
                          encoding="utf-8", env=_child_env(), check=True)
    return json.loads(done.stdout.splitlines()[-1])


# --- Seam test: no crapkit.toml at or above cwd -> zero git, no lizard -------


@pytest.mark.parametrize("protocol", ["2", "1"])
def test_bash_without_config_starts_no_git_and_imports_no_lizard(tmp_path, protocol):
    """Seam gate: a Bash payload whose cwd has no crapkit.toml at or above it
    (stopping at `.git`, even when an outer parent carries a crapkit.toml)
    starts zero git processes and imports no lizard or gitio."""
    _write(tmp_path, "crapkit.toml", TS_TOML)
    repo = _init(tmp_path / "unmeasured")
    _write(repo, "src/a.ts", TS_CCN7)
    _commit(repo)
    _write(repo, "src/a.ts", TS_CCN7 + "\n// dirty\n")
    payload = json.dumps(_bash_payload(repo))

    probed = _probe_no_spawn(["claude-hook", "--protocol", protocol], tmp_path, payload)

    assert probed == {
        "code": 0, "stdout": "", "stderr": "",
        "spawns": 0, "lizard": False, "gitio": False, "analyze": False,
    }


def test_step_without_path_and_no_config_prints_nothing_and_starts_no_git(tmp_path):
    """`crapkit step` without `--path` in a repo with no crapkit.toml prints
    nothing, starts zero git processes, and imports no lizard."""
    repo = _init(tmp_path / "plain")
    _write(repo, "src/a.ts", TS_CCN7)
    _commit(repo)
    _write(repo, "src/b.ts", TS_CCN7)

    probed = _probe_no_spawn(["step", "--repo", str(repo)], tmp_path)

    assert probed == {
        "code": 0, "stdout": "", "stderr": "",
        "spawns": 0, "lizard": False, "gitio": False, "analyze": False,
    }


# --- Config-location variations (ADR 0005) ------------------------------------


def test_walk_config_at_cwd_advises_on_typescript_heredoc(tmp_path, monkeypatch, capsys):
    repo = _init(tmp_path / "repo")
    _write(repo, "crapkit.toml", TS_TOML)
    _write(repo, ".gitignore", ".crapkit/\n")
    _write(repo, "src/ok.ts", "export function ok(): number { return 1; }\n")
    _commit(repo)
    _write(repo, "src/a.ts", TS_CCN7)

    code, out, err = _run_hook_inproc(monkeypatch, capsys, _bash_payload(repo), protocol="2")

    assert (code, err) == (0, "")
    obj = json.loads(out)
    ctx = obj["additionalContext"]
    assert obj["hookSpecificOutput"] == {"hookEventName": "PostToolUse", "additionalContext": ctx}
    assert "crapkit advisory: 1 function(s) over ceiling 6 in src/a.ts" in ctx
    assert "ccn 7" in ctx and "classify ( n )" in ctx


def test_walk_config_above_cwd_advises_when_standing_in_subdir(tmp_path, monkeypatch, capsys):
    """A lead standing in `web/` under a repo-root crapkit.toml gets Bash advice."""
    repo = _init(tmp_path / "repo")
    _write(repo, "crapkit.toml",
           '[crapkit]\ntarget = 6\n\n[[scope]]\nname = "web"\npaths = ["web"]\nlanguages = ["typescript"]\n')
    _write(repo, ".gitignore", ".crapkit/\n")
    _write(repo, "web/ok.ts", "export function ok(): number { return 1; }\n")
    _commit(repo)
    _write(repo, "web/a.ts", TS_CCN7)

    code, out, err = _run_hook_inproc(monkeypatch, capsys, _bash_payload(repo / "web"), protocol="2")

    assert (code, err) == (0, "")
    ctx = json.loads(out)["additionalContext"]
    assert "crapkit advisory: 1 function(s) over ceiling 6 in web/a.ts" in ctx
    assert "classify ( n )" in ctx


@pytest.mark.parametrize("protocol", ["2", "1"])
def test_walk_config_only_below_cwd_is_silent_for_bash_while_edit_advises(tmp_path, monkeypatch, capsys, protocol):
    """ADR 0005 limit: web/crapkit.toml with cwd at the git top draws no Bash
    advisory (and starts no git), while an Edit to web/src/x.ts still advises."""
    repo = _init(tmp_path / "repo")
    _write(repo, "web/crapkit.toml", TS_TOML)
    _write(repo, ".gitignore", ".crapkit/\n")
    _write(repo, "web/src/ok.ts", "export function ok(): number { return 1; }\n")
    _commit(repo)
    written = _write(repo, "web/src/x.ts", TS_CCN7)

    probed = _probe_no_spawn(["claude-hook", "--protocol", protocol], tmp_path,
                             json.dumps(_bash_payload(repo)))
    assert probed["code"] == 0 and probed["stdout"] == "" and probed["stderr"] == ""
    assert probed["spawns"] == 0 and probed["lizard"] is False

    code, out, err = _run_hook_inproc(monkeypatch, capsys, _edit_payload(repo, written), protocol=protocol)
    if protocol == "2":
        assert (code, err) == (0, "")
        assert "src/x.ts" in json.loads(out)["additionalContext"]
    else:
        assert (code, out) == (2, "")
        assert "src/x.ts" in err


def test_walk_dual_root_and_nested_configs_judge_each_file_at_its_nearest_ceiling(tmp_path):
    """Root crapkit.toml (ceiling 6, lib/*.py) and web/crapkit.toml (ceiling 4,
    src/*.ts): web/src/a.ts (ccn 5) breaches web's ceiling 4, lib/b.py (ccn 8)
    breaches root's ceiling 6."""
    repo = _init(tmp_path / "repo")
    _write(repo, "crapkit.toml", LIB_TOML_6 + "coverage_optional = true\n")
    _write(repo, "web/crapkit.toml", WEB_TOML_4 + "coverage_optional = true\n")
    _write(repo, ".gitignore", ".crapkit/\n")
    _write(repo, "lib/ok.py", CLEAN_PY)
    _write(repo, "web/src/ok.ts", "export function ok(): number { return 1; }\n")
    _commit(repo)
    _write(repo, "lib/b.py", BREACH_PY)
    _write(repo, "web/src/a.ts", TS_CCN5)

    res = step.run(step.StepEvent("end", repo, "dual", (), shell=True))

    assert res.outcome == "advice"
    by_root = {Path(r.root).resolve(): r for r in res.roots}
    assert set(by_root) == {repo.resolve(), (repo / "web").resolve()}
    root_entry = by_root[repo.resolve()]
    web_entry = by_root[(repo / "web").resolve()]
    assert [(f.path, f.ceiling) for f in root_entry.files] == [("lib/b.py", 6)]
    assert [(fn.path, fn.ccn) for fn in root_entry.functions] == [("lib/b.py", 8)]
    assert [(f.path, f.ceiling) for f in web_entry.files] == [("src/a.ts", 4)]
    assert [(fn.path, fn.ccn) for fn in web_entry.functions] == [("src/a.ts", 5)]


def test_walk_linked_worktree_with_git_file_advises_and_unconfigured_worktree_stops(tmp_path, monkeypatch, capsys):
    """Linked worktree whose `.git` is a file: advises when it carries its own
    crapkit.toml, and stops at `.git` with zero git spawns when it does not."""
    main_repo = _init(tmp_path / "main")
    _write(main_repo, "crapkit.toml", TS_TOML)
    _write(main_repo, ".gitignore", ".crapkit/\n")
    _write(main_repo, "src/ok.ts", "export function ok(): number { return 1; }\n")
    _commit(main_repo)

    wt = tmp_path / "wt"
    _git(main_repo, "worktree", "add", "-q", str(wt))
    assert (wt / ".git").is_file()
    _write(wt, "src/a.ts", TS_CCN7)

    code, out, err = _run_hook_inproc(monkeypatch, capsys, _bash_payload(wt), protocol="2")
    assert (code, err) == (0, "")
    assert "src/a.ts" in json.loads(out)["additionalContext"]

    # Now remove crapkit.toml inside wt while parent dir holds one: `.git` file stops walk
    _write(tmp_path, "crapkit.toml", TS_TOML)
    (wt / "crapkit.toml").unlink()
    probed = _probe_no_spawn(["claude-hook", "--protocol", "2"], tmp_path,
                             json.dumps(_bash_payload(wt, session="wt-no-cfg")))
    assert probed["code"] == 0 and probed["stdout"] == "" and probed["spawns"] == 0


# --- protocol 1 multi-language Bash -------------------------------------------


def test_protocol_1_bash_judges_typescript_under_cwd_config(tmp_path, monkeypatch, capsys):
    repo = _init(tmp_path / "repo")
    _write(repo, "crapkit.toml", TS_TOML)
    _write(repo, "src/ok.ts", "export function ok(): number { return 1; }\n")
    _commit(repo)
    _write(repo, "src/a.ts", TS_CCN7)

    code, out, err = _run_hook_inproc(monkeypatch, capsys, _bash_payload(repo), protocol="1")

    assert (code, out) == (2, "")
    assert "crapkit advisory: 1 function(s) over ceiling 6 in src/a.ts" in err
    assert "classify ( n )" in err


# --- 30 changed files: 25 judged sorted, text names the other 5 ---------------


def test_thirty_changed_files_judges_25_sorted_and_names_the_other_5(tmp_path, monkeypatch, capsys):
    repo = _init(tmp_path / "repo")
    _write(repo, "crapkit.toml", PY_TOML)
    _write(repo, ".gitignore", ".crapkit/\n")
    _write(repo, "calc/base.py", CLEAN_PY)
    _commit(repo)
    for i in range(30):
        _write(repo, f"calc/f{i:02d}.py", BREACH_PY.replace("sprawl", f"sprawl_{i:02d}"))

    res = step.run(step.StepEvent("end", repo, None, (), shell=False))
    judged = [f.path for r in res.roots for f in r.files]

    assert len(judged) == 25
    assert judged == [f"calc/f{i:02d}.py" for i in range(25)]
    assert res.omitted_files == 5
    assert res.to_dict()["omitted_files"] == 5

    text = step.render_text(res)
    assert "5 more changed file(s) not judged" in text
    assert len(text.encode("utf-8")) <= step.CAP_BYTES

    # Protocol 2 and Protocol 1 through claude-hook also name the 5 omitted files
    code2, out2, err2 = _run_hook_inproc(monkeypatch, capsys, _bash_payload(repo, session=None), protocol="2")
    assert (code2, err2) == (0, "")
    assert "5 more changed file(s) not judged" in json.loads(out2)["additionalContext"]

    code1, out1, err1 = _run_hook_inproc(monkeypatch, capsys, _bash_payload(repo, session=None), protocol="1")
    assert (code1, out1) == (2, "")
    assert "5 more changed file(s) not judged" in err1


# --- Shell dedup and 12 s mtime window ----------------------------------------


def test_shell_event_after_edit_of_same_bytes_repeats_nothing_and_13s_old_file_is_skipped(
        tmp_path, monkeypatch, capsys):
    repo = _init(tmp_path / "repo")
    _write(repo, "crapkit.toml", TS_TOML)
    _write(repo, ".gitignore", ".crapkit/\n")
    _write(repo, "src/ok.ts", "export function ok(): number { return 1; }\n")
    _commit(repo)
    edited = _write(repo, "src/a.ts", TS_CCN7)

    # Edit advises and records bytes in session state
    c1, o1, e1 = _run_hook_inproc(monkeypatch, capsys, _edit_payload(repo, edited, session="q39"), protocol="2")
    assert c1 == 0 and e1 == "" and "src/a.ts" in json.loads(o1)["additionalContext"]

    # Immediate Bash call with same bytes repeats nothing
    c2, o2, e2 = _run_hook_inproc(monkeypatch, capsys, _bash_payload(repo, session="q39"), protocol="2")
    assert (c2, o2, e2) == (0, "", "")

    # Another file written 13 s ago is outside the 12 s shell window
    old_file = _write(repo, "src/old.ts", TS_CCN7.replace("classify", "staleFn"))
    past = time.time() - (step.FRESH_WINDOW_SECONDS + 1)
    os.utime(old_file, (past, past))
    c3, o3, e3 = _run_hook_inproc(monkeypatch, capsys, _bash_payload(repo, session="q39"), protocol="2")
    assert (c3, o3, e3) == (0, "", "")

    # But a pathless turn event (`crapkit step`, shell=False) DOES judge the 13 s old file
    turn = step.run(step.StepEvent("end", repo, None, (), shell=False))
    assert any(fn.path == "src/old.ts" for r in turn.roots for fn in r.functions)


# --- Turn hook on demo fixture ------------------------------------------------


def test_step_json_without_path_on_demo_fixture_judges_dirty_files(tmp_path, capsys):
    repo = tmp_path / "demo"
    shutil.copytree(DEMO_FIXTURE, repo)
    _write(repo, "crapkit.toml", PY_TOML)
    _write(repo, ".gitignore", ".crapkit/\n")
    _git(repo, "init", "-q", "-b", "main")
    _commit(repo)
    base = (repo / "calc" / "grade.py").read_text(encoding="utf-8")
    _write(repo, "calc/grade.py", base + "\n" + BREACH_PY)

    code = main(["step", "--json", "--session", "S", "--repo", str(repo)])
    out = capsys.readouterr()

    assert (code, out.err) == (0, "")
    doc = json.loads(out.out)
    assert (doc["schema"], doc["status"], doc["exit"], doc["outcome"], doc["session"], doc["step"]) == (
        2, "ok", 0, "advice", "S", 1)
    assert doc["roots"][0]["functions"][0]["handle"] == "sprawl( n )"


# --- Accuracy: Bash == Edit and nearest config ceiling == rescore --gate ------


def test_bash_event_draws_same_findings_as_edit_event(tmp_path):
    repo = _init(tmp_path / "repo")
    _write(repo, "crapkit.toml", TS_TOML)
    _write(repo, ".gitignore", ".crapkit/\n")
    _write(repo, "src/ok.ts", "export function ok(): number { return 1; }\n")
    _commit(repo)
    _write(repo, "src/a.ts", TS_CCN7)

    by_edit = step.run(step.StepEvent("end", repo, None, ("src/a.ts",), shell=False))
    by_bash = step.run(step.StepEvent("end", repo, None, (), shell=True))

    assert by_bash.to_dict() == by_edit.to_dict()


def test_nearest_config_ceiling_equals_rescore_gate_from_that_root(tmp_path, capsys):
    """Accuracy: each file's nearest config ceiling in the walk equals the
    ceiling `crapkit rescore --gate` uses when run from that config root."""
    repo = _init(tmp_path / "repo")
    _write(repo, "crapkit.toml", LIB_TOML_6 + "coverage_optional = true\n")
    _write(repo, "web/crapkit.toml", WEB_TOML_4 + "coverage_optional = true\n")
    _write(repo, ".gitignore", ".crapkit/\n")
    _write(repo, "lib/ok.py", CLEAN_PY)
    _write(repo, "web/src/ok.ts", "export function ok(): number { return 1; }\n")
    _commit(repo)
    for cfg_root in (repo, repo / "web"):
        assert main(["coverage", "--repo", str(cfg_root)]) == 0
        capsys.readouterr()
    _write(repo, "lib/b.py", BREACH_PY)
    _write(repo, "web/src/a.ts", TS_CCN5)

    walk = step.run(step.StepEvent("end", repo, None, (), shell=True))
    walk_ceilings = {
        (Path(r.root).resolve(), f.path): f.ceiling
        for r in walk.roots for f in r.files
    }

    for cfg_root, rel in ((repo, "lib/b.py"), (repo / "web", "src/a.ts")):
        code = main(["rescore", rel, "--gate", "--json", "--repo", str(cfg_root)])
        doc = json.loads(capsys.readouterr().out)
        assert code == 6
        gate_ceiling = doc["gate"]["breaches"][0]["ceiling"]
        assert walk_ceilings[(cfg_root.resolve(), rel)] == gate_ceiling


# --- Windows drive-letter and MSYS cwd spellings ------------------------------


def test_windows_drive_and_msys_cwd_spellings_advise_and_no_config_is_silent(tmp_path, monkeypatch, capsys):
    """Covers `win-claude-bash-fresh` behavior natively on Windows (and path
    translation logic cross-platform): drive-letter + backslash cwd and MSYS
    `/drive/...` cwd both advise on a ccn-7 TS heredoc write when crapkit.toml
    sits at or above cwd, and start zero git when none does."""
    from crapkit.repopath import native

    assert native("/c/Users/dev/repo", windows=True) == "C:/Users/dev/repo"
    assert native(r"C:\Users\dev\repo", windows=True) == r"C:\Users\dev\repo"

    repo = _init(tmp_path / "repo")
    _write(repo, "crapkit.toml", TS_TOML)
    _write(repo, ".gitignore", ".crapkit/\n")
    _write(repo, "src/ok.ts", "export function ok(): number { return 1; }\n")
    _commit(repo)
    _write(repo, "src/a.ts", TS_CCN7)

    spellings = [str(repo)]
    if os.name == "nt":
        drive = repo.drive.rstrip(":").lower()
        msys = f"/{drive}/" + repo.as_posix().split(":/", 1)[1]
        spellings.append(msys)

    for idx, cwd_spelling in enumerate(spellings):
        code, out, err = _run_hook_inproc(
            monkeypatch, capsys, _bash_payload(cwd_spelling, session=f"win-{idx}"), protocol="2")
        assert (code, err) == (0, "")
        assert "src/a.ts" in json.loads(out)["additionalContext"]

    # Without crapkit.toml: zero git spawns under both spellings
    plain = _init(tmp_path / "plain")
    _write(plain, "src/a.ts", TS_CCN7)
    _commit(plain)
    _write(plain, "src/a.ts", TS_CCN7 + "\n// edit\n")
    plain_spellings = [str(plain)]
    if os.name == "nt":
        drive = plain.drive.rstrip(":").lower()
        plain_spellings.append(f"/{drive}/" + plain.as_posix().split(":/", 1)[1])
    for cwd_spelling in plain_spellings:
        probed = _probe_no_spawn(["claude-hook", "--protocol", "2"], tmp_path,
                                 json.dumps(_bash_payload(cwd_spelling)))
        assert probed["code"] == 0 and probed["stdout"] == "" and probed["spawns"] == 0


# --- Edge cases for coverage --------------------------------------------------


def test_walk_edge_cases_deleted_missing_cwd_unconfigured_sibling_and_git_error(tmp_path, monkeypatch):
    # Missing cwd -> silent
    assert step.run(step.StepEvent("end", tmp_path / "gone", None, (), shell=True)).outcome == "silent"

    # Config at repo/web only, cwd is repo/web, sibling repo/other/x.py has no config -> ignored
    repo = _init(tmp_path / "nested_only")
    _write(repo, "web/crapkit.toml", TS_TOML)
    _write(repo, "web/src/ok.ts", "export function ok(): number { return 1; }\n")
    _write(repo, "other/del.py", CLEAN_PY)
    _commit(repo)
    (repo / "other" / "del.py").unlink()
    _write(repo, "other/unmeasured.py", BREACH_PY)
    _write(repo, "web/src/a.ts", TS_CCN7)

    res = step.run(step.StepEvent("end", repo / "web", None, (), shell=False))
    assert res.outcome == "advice"
    assert [f.path for r in res.roots for f in r.files] == ["src/a.ts"]
    assert "omitted_files" not in res.to_dict()

    # Deleted file under config root is skipped by walk
    (repo / "web" / "src" / "a.ts").unlink()
    assert step.run(step.StepEvent("end", repo / "web", None, (), shell=False)).outcome == "silent"

    # Unjudged packet with omitted_files > 0 includes the omitted count
    unjudged_doc = {
        "outcome": "unjudged", "coverage_source": "none", "store": None, "cap_bytes": 2000,
        "omitted_files": 5,
        "roots": [{"root": "/r", "files": [
            {"path": "a.py", "scope": "calc", "ceiling": 6, "state": "unread", "reason": "bad syntax"}
        ], "functions": []}],
    }
    rendered = step.render_text(unjudged_doc)
    assert "5 more changed file(s) not judged" in rendered
    assert len(rendered.encode("utf-8")) <= 2000

    # Git error during status_entries leaves walk silent
    monkeypatch.setattr(gitio, "status_entries", lambda root: (_ for _ in ()).throw(
        crapkit.errors.GitError("boom")))
    assert step.run(step.StepEvent("end", repo / "web", None, (), shell=False)).outcome == "silent"
