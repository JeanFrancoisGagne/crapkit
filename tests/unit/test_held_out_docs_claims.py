"""The held-out walkthrough in docs/lanes.md runs as written.

The repo is the walkthrough's crapkit.toml with each lane command swapped for a
script that writes the artifact that lane declares. Each step's `crapkit`
command runs in it once, in order. Every line a text block shows appears in
what its command printed, the commit sha masked, and a JSON block's keys hold
the values the command printed.
"""
from __future__ import annotations

import contextlib
import io
import json
import re
import subprocess
import textwrap
from pathlib import Path

import pytest

from crapkit.cli import main

ROOT = Path(__file__).resolve().parents[2]
_BLOCK = re.compile(r"^( *)```(\w+)\n(.*?)^\1```", re.DOTALL | re.MULTILINE)
_SHA = re.compile(r"@ [0-9a-f]{7,40}:")
_TYPO = "FAIL unknown key lane 'hidden'.<key>"
SOURCE = "def f(x):\n    if x:\n        return 1\n    return 2\n"
# unit runs lines 1, 2 and 4 and one branch of two; hidden runs every line.
STUB = '''import json, os, sys

lane = sys.argv[1]
ran = [1, 2, 3, 4] if lane == "hidden" else [1, 2, 4]
dark = [n for n in (1, 2, 3, 4) if n not in ran]
summary = {"covered_lines": len(ran), "num_statements": 4, "num_branches": 2,
           "covered_branches": 2 if lane == "hidden" else 1}
report = {"meta": {"branch_coverage": True}, "files": {"src/app.py": {
    "executed_lines": ran, "missing_lines": dark,
    "functions": {"f": {"start_line": 1, "executed_lines": ran, "missing_lines": dark, "summary": summary}}}}}
os.makedirs(".crapkit/cov", exist_ok=True)
open(".crapkit/cov/%s.json" % lane, "w", encoding="utf-8").write(json.dumps(report))
'''


def walkthrough() -> str:
    text = (ROOT / "docs" / "lanes.md").read_text(encoding="utf-8")
    start = text.index("## Held-out lanes")
    return text[start:text.index("\n---\n", start)]


def blocks(section: str) -> list[tuple[str, str]]:
    """Each fenced block as (language, body), its list indent removed."""
    return [(lang, textwrap.dedent(body)) for _, lang, body in _BLOCK.findall(section)]


def steps(section: str) -> list[tuple[str, str, str]]:
    """Each `sh` block's command with the block shown after it: (command, language, body)."""
    found = blocks(section)
    return [(body.strip(), *found[n + 1]) for n, (lang, body) in enumerate(found) if lang == "sh"]


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", *args], cwd=repo, check=True,
                   capture_output=True)


def run(repo: Path, command: str) -> str:
    """What `command` printed on stdout and stderr, run in process."""
    argv = command.split()
    assert argv[0] == "crapkit", command
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        main([*argv[1:], "--repo", str(repo)])
    return out.getvalue() + err.getvalue()


def build(root: Path, config: str) -> Path:
    """The walkthrough's repo: its crapkit.toml with each lane command swapped for the stub."""
    stub = root / "lane_stub.py"
    root.mkdir(parents=True, exist_ok=True)
    stub.write_text(STUB, encoding="utf-8")
    repo = root / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "app.py").write_text(SOURCE, encoding="utf-8")
    (repo / ".gitignore").write_text(".crapkit/\n", encoding="utf-8")
    swapped = re.sub(r'name = "(\w+)"\ncommand = ".*"', lambda m: (
        f'name = "{m[1]}"\ncommand = "python {stub.as_posix()} {m[1]}"'), config)
    (repo / "crapkit.toml").write_text(swapped, encoding="utf-8")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")
    return repo


@pytest.fixture(scope="module")
def printed(tmp_path_factory) -> dict[str, str]:
    """Each walkthrough command's output, run once each, in order."""
    section = walkthrough()
    config = next(body for lang, body in blocks(section) if lang == "toml")
    repo = build(tmp_path_factory.mktemp("walkthrough"), config)
    return {command: run(repo, command) for command, _, _ in steps(section)}


def _holds(printed, shown) -> bool:
    if isinstance(shown, dict):
        return isinstance(printed, dict) and all(k in printed and _holds(printed[k], v) for k, v in shown.items())
    return printed == shown


def misses(printed: dict[str, str], section: str) -> list[str]:
    """Each shown line or JSON block its command did not print."""
    found = []
    for command, lang, body in steps(section):
        out = printed[command]
        if lang == "json":
            payload = json.loads(out)
            found += [] if _holds(payload, json.loads(body)) else [f"{command}: {body.strip()}"]
            continue
        lines = set(_SHA.sub("@ <sha>:", out).splitlines())
        found += [f"{command}: {line}" for line in body.splitlines() if _SHA.sub("@ <sha>:", line) not in lines]
    return found


def test_the_walkthrough_shows_four_steps_in_order():
    section = walkthrough()

    assert [lang for lang, _ in blocks(section)][0] == "toml"
    assert [(command, lang) for command, lang, _ in steps(section)] == [
        ("crapkit doctor", "text"), ("crapkit coverage", "text"),
        ("crapkit coverage --lane hidden --json", "json")]


def test_each_command_prints_what_the_walkthrough_shows(printed):
    assert misses(printed, walkthrough()) == []


def test_the_agent_view_names_no_held_out_lane(printed):
    assert "hidden" not in printed["crapkit coverage"]


def test_a_changed_walkthrough_line_turns_the_check_red(printed):
    changed = walkthrough().replace("ok   2 lane(s) declared", "ok   3 lane(s) declared")
    changed = changed.replace('"run_id": 2', '"run_id": 3')

    assert misses(printed, changed) == ["crapkit doctor: ok   3 lane(s) declared",
                                       'crapkit coverage --lane hidden --json: ' + next(
                                           body.strip() for lang, body in blocks(changed) if lang == "json")]


def test_a_typo_key_in_the_held_out_lane_fails_plain_doctor_as_the_walkthrough_says(tmp_path):
    section = walkthrough()
    config = next(body for lang, body in blocks(section) if lang == "toml")
    repo = build(tmp_path, config.replace('role = "held_out"\n', 'role = "held_out"\ncomand_typo = "x"\n'))

    assert f"`{_TYPO}`" in section
    assert _TYPO.replace("<key>", "comand_typo") in run(repo, "crapkit doctor")
