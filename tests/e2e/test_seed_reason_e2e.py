"""End-to-end: `ratchet seed` refusal without `--reason`, sidecar write, verify/comment quoting,
independent lizard oracle over `git show`, closed stdin, first-seed quickstart compatibility,
and release.py ratchet step compatibility.
"""
from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import cli_runner, git_commit_all, git_init_repo
from hang_guard import HANG_SECONDS

ROOT = Path(__file__).resolve().parents[2]
COMMENT_BUILDER = ROOT / "tools" / "action" / "comment.py"

run_cli = cli_runner(timeout=600, encoding="utf-8", errors="replace",
                     env_extra={"CRAPKIT_OVERRIDE_REASON": None})

CONFIG = """[crapkit]
target = 6
alert_command = "python -c \\"import sys; sys.stdin.read()\\""

[[scope]]
name = "calc"
paths = ["calc"]
languages = ["python"]

[exclude]
globs = ["tests/**"]

[[lane]]
name = "py"
command = "python -m pytest -p no:cacheprovider -p no:randomly --cov=calc --cov-branch --cov-report=json:.crapkit/cov/py.json --junitxml=.crapkit/cov/py.xml"
artifact = ".crapkit/cov/py.json"
results_artifact = ".crapkit/cov/py.xml"
parser = "coveragepy"
scopes = ["calc"]
env = { COVERAGE_PROCESS_CONFIG = "", COV_CORE_DATAFILE = "" }
"""

CC_ONLY_CONFIG = """[crapkit]
target = 6

[[scope]]
name = "calc"
paths = ["calc"]
languages = ["python"]
coverage_optional = true
"""

LEGACY = "".join([
    "def legacy(x):\n",
    *[f"    if x == {i}:\n        return {i}\n" for i in range(1, 8)],
    "    return 0\n",
])

FRESH = "".join([
    "def fresh(a, b):\n",
    *[f"    if a == {i}:\n        return {i}\n" for i in range(1, 5)],
    *[f"    if b == {i}:\n        return {i + 4}\n" for i in range(1, 4)],
    "    return 0\n",
])

OK_FN = "def ok(x):\n    return x + 1\n"
TESTS = "from calc.base import ok\n\ndef test_ok():\n    assert ok(1) == 2\n"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", "-c", "commit.gpgsign=false", *args],
        cwd=repo, check=True, capture_output=True, text=True,
    ).stdout.strip()


def _load_comment():
    spec = importlib.util.spec_from_file_location("crapkit_action_comment_seed_reason", COMMENT_BUILDER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _init_repo(repo: Path, files: dict[str, str], config: str = CONFIG, *, seed_at_base: bool = True) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    for rel, text in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="\n")
    (repo / "crapkit.toml").write_text(config, encoding="utf-8", newline="\n")
    (repo / ".gitignore").write_text(".crapkit/\n__pycache__/\n.coverage\n", encoding="utf-8", newline="\n")
    git_init_repo(repo)
    git_commit_all(repo, "base")
    res = run_cli(repo, "coverage")
    assert res.returncode == 0, res.stdout + res.stderr
    if seed_at_base:
        seeded = run_cli(repo, "ratchet", "seed")
        assert seeded.returncode == 0, seeded.stdout + seeded.stderr
        assert "added 1, tightened 0" in seeded.stdout
        assert not (repo / "crapkit-reasons.tsv").exists()
        git_commit_all(repo, "seed baseline marks")
        res2 = run_cli(repo, "coverage")
        assert res2.returncode == 0, res2.stdout + res2.stderr


def _independent_lizard_held(repo: Path, commit: str, paths: list[str]) -> set[tuple[str, str]]:
    """Independent oracle: run lizard in a subprocess over `git show <commit>:<path>`."""
    held: set[tuple[str, str]] = set()
    script = (
        "import json, sys, lizard\n"
        "path = sys.argv[1]\n"
        "src = sys.stdin.read()\n"
        "info = lizard.analyze_file.analyze_source_code(path, src)\n"
        "print(json.dumps([fn.long_name for fn in info.function_list]))\n"
    )
    for rel in paths:
        shown = subprocess.run(
            ["git", "show", f"{commit}:{rel}"],
            cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        if shown.returncode != 0:
            continue
        out = subprocess.run(
            [sys.executable, "-c", script, rel],
            input=shown.stdout, capture_output=True, text=True, check=True,
        )
        for long_name in json.loads(out.stdout):
            held.add((rel, long_name))
    return held


def _mark_keys(text: str) -> dict[tuple[str, str], float]:
    out: dict[tuple[str, str], float] = {}
    for line in text.splitlines():
        if not line.strip() or line.startswith("#") or line == "path\tlong_name\tcrap":
            continue
        p, name, crap = line.split("\t")
        out[(p, name)] = float(crap)
    return out


def test_probe_refuses_without_reason_then_writes_sidecar_and_quotes_in_verify_json_and_comment(tmp_path):
    """Mission-5 probe end-to-end, plus independent lizard oracle, marks-diff
    added count check, and sidecar-row check."""
    repo = tmp_path / "probe"
    _init_repo(repo, {
        "calc/__init__.py": "",
        "calc/base.py": OK_FN + "\n" + LEGACY,
        "tests/test_base.py": TESTS,
    })
    ref_commit = _git(repo, "log", "-1", "--format=%H", "--", "crapkit-ratchet.tsv")

    (repo / "calc" / "new.py").write_text(FRESH, encoding="utf-8", newline="\n")
    git_commit_all(repo, "add fresh")
    assert run_cli(repo, "coverage").returncode == 0

    marks_before = (repo / "crapkit-ratchet.tsv").read_bytes()
    refused = run_cli(repo, "ratchet", "seed")
    assert refused.returncode == 3, refused.stdout + refused.stderr
    assert "calc/new.py fresh( a , b ) 72.0" in refused.stderr
    assert "--reason TEXT" in refused.stderr
    assert (repo / "crapkit-ratchet.tsv").read_bytes() == marks_before
    assert not (repo / "crapkit-reasons.tsv").exists()

    # Independent lizard oracle confirms calc/new.py fresh( a , b ) was not held at ref_commit.
    oracle_held = _independent_lizard_held(repo, ref_commit, ["calc/base.py", "calc/new.py"])
    assert ("calc/base.py", "legacy( x )") in oracle_held
    assert ("calc/new.py", "fresh( a , b )") not in oracle_held

    reason = "spike, split in #12"
    seeded = run_cli(repo, "ratchet", "seed", "--reason", reason)
    assert seeded.returncode == 0, seeded.stdout + seeded.stderr
    assert "added 1, tightened 0" in seeded.stdout

    # Marks-file diff equals printed added count, and sidecar rows equal new-function marks written.
    before_marks = _mark_keys(marks_before.decode("utf-8"))
    after_marks = _mark_keys((repo / "crapkit-ratchet.tsv").read_text(encoding="utf-8"))
    added_keys = after_marks.keys() - before_marks.keys()
    assert len(added_keys) == 1
    m = re.search(r"added (\d+), tightened (\d+)", seeded.stdout)
    assert m and int(m.group(1)) == len(added_keys)

    sidecar_lines = (repo / "crapkit-reasons.tsv").read_text(encoding="utf-8").splitlines()
    assert sidecar_lines[0] == "path\tlong_name\tcrap\treason\tdate"
    assert len(sidecar_lines) == 2
    s_path, s_name, s_crap, s_reason, s_date = sidecar_lines[1].split("\t")
    assert {(s_path, s_name)} == (added_keys - oracle_held)
    assert float(s_crap) == 72.0
    assert s_reason == reason
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", s_date)

    git_commit_all(repo, "seed fresh with reason")
    cov_res = run_cli(repo, "coverage", "--json")
    assert cov_res.returncode == 0, cov_res.stdout + cov_res.stderr
    wl_res = run_cli(repo, "worklist", "--json")
    assert wl_res.returncode == 0, wl_res.stdout + wl_res.stderr

    text = run_cli(repo, "verify", "--baseline", "2", "--no-tighten")
    as_json = run_cli(repo, "verify", "--baseline", "2", "--no-tighten", "--json")
    assert text.returncode == 0 and as_json.returncode == 0, text.stdout + text.stderr
    assert f'  MARKED ON THIS BRANCH  calc/new.py  fresh( a , b ) 72.0 (new function)  "{reason}"' in text.stdout

    payload = json.loads(as_json.stdout)
    added = [i for i in payload["findings"] if i["kind"] == "added_mark"]
    assert len(added) == 1
    assert added[0]["reason"] == reason
    assert added[0]["held_at_baseline"] is False

    from crapkit.payload import read_outcome
    comment = _load_comment()
    rendered = comment.body(
        read_outcome(["coverage", "--json"], cov_res.stdout, cov_res.returncode),
        read_outcome(["verify", "--json"], as_json.stdout, as_json.returncode),
        read_outcome(["worklist", "--json"], wl_res.stdout, wl_res.returncode),
        ["calc/new.py", "calc/base.py"], 10,
    )
    assert f"reason `{reason}`" in rendered


def test_seed_with_closed_stdin_never_blocks_and_release_ratchet_step_passes_on_held_debt(tmp_path):
    """Closed stdin never blocks; release.py's ratchet step (seed then prune
    after a passing verify) passes when over-ceiling functions predate the
    marks file's newest commit."""
    repo = tmp_path / "release_like"
    _init_repo(repo, {"calc/base.py": LEGACY}, config=CC_ONLY_CONFIG)

    # Simulate release.py's verify -> seed -> prune sequence with no new over-ceiling function.
    v = run_cli(repo, "verify")
    assert v.returncode == 0, v.stdout + v.stderr
    s = run_cli(repo, "ratchet", "seed")
    assert s.returncode == 0, s.stdout + s.stderr
    p = run_cli(repo, "ratchet", "prune")
    assert p.returncode == 0, p.stdout + p.stderr
    assert not (repo / "crapkit-reasons.tsv").exists()

    # Now add a new function and verify closed stdin exits 3 immediately without blocking.
    (repo / "calc" / "new.py").write_text(FRESH, encoding="utf-8", newline="\n")
    git_commit_all(repo, "add fresh")
    assert run_cli(repo, "coverage").returncode == 0
    import os
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    proc = subprocess.run(
        [sys.executable, "-P", "-m", "crapkit", "ratchet", "seed"],
        cwd=repo, stdin=subprocess.DEVNULL, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=HANG_SECONDS, env=env,
    )
    assert proc.returncode == 3
    assert "calc/new.py fresh( a , b ) 8.0" in proc.stderr
