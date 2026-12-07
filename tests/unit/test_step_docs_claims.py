"""docs/adoption.md's "Any other host" section runs as written and names real fields."""
from __future__ import annotations

import json
import re
import shlex
import subprocess
from pathlib import Path

from crapkit.cli import main

ROOT = Path(__file__).resolve().parents[2]
ADOPTION = ROOT / "docs" / "adoption.md"
TOML = '[crapkit]\ntarget = 6\n\n[[scope]]\nname = "calc"\npaths = ["calc"]\nlanguages = ["python"]\n'
CLEAN = "def grade(n):\n    return n\n"
BREACH = ("def sprawl(n):\n"
          + "".join(f"    if n == {i}:\n        n += {i}\n" for i in range(1, 8))
          + "    return n\n")


def _section(heading: str) -> str:
    text = ADOPTION.read_text(encoding="utf-8")
    marker = f"## {heading}\n"
    assert marker in text, f"{ADOPTION} is missing {marker!r}"
    rest = text.split(marker, 1)[1]
    return rest.split("\n## ", 1)[0]


def _command_line(section: str) -> str:
    fences = re.findall(r"```[^\n]*\n(.*?)```", section, re.S)
    for fence in fences:
        for line in fence.splitlines():
            stripped = line.strip()
            if stripped.startswith("crapkit step "):
                return stripped
    raise AssertionError("Any other host section does not contain a `crapkit step ...` command")


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)


def test_any_other_host_section_command_runs_and_prints_every_field_it_names(tmp_path, capsys, monkeypatch):
    section = _section("Any other host")
    cmd = _command_line(section)
    assert "crapkit step --json --path FILE --session ID" in section
    assert "exit 0" in section.lower()

    repo = tmp_path / "repo"
    (repo / "calc").mkdir(parents=True)
    (repo / "crapkit.toml").write_text(TOML, encoding="utf-8")
    (repo / "calc" / "grade.py").write_text(CLEAN, encoding="utf-8")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "base")
    (repo / "calc" / "grade.py").write_text(BREACH, encoding="utf-8")

    filled = cmd.replace("FILE", "calc/grade.py").replace("ID", "session-1")
    argv = shlex.split(filled)[1:]  # drop leading `crapkit`
    monkeypatch.chdir(repo)
    code = main(argv)
    doc = json.loads(capsys.readouterr().out)

    assert code == 0
    assert (doc["schema"], doc["status"], doc["exit"]) == (2, "ok", 0)
    assert doc["outcome"] == "advice"
    assert doc["session"] == "session-1"
    root = doc["roots"][0]
    fn = root["functions"][0]
    file_entry = root["files"][0]

    for top_key in ("outcome", "roots", "session", "event"):
        assert (f"`{top_key}`" in section or f"`{top_key}[]`" in section) and top_key in doc
    for root_key in ("root", "files", "functions"):
        assert (f"`{root_key}`" in section or f"`{root_key}[]`" in section) and root_key in root
    for file_key in ("path", "scope", "ceiling", "state", "reason"):
        assert f"`{file_key}`" in section and file_key in file_entry
    for fn_key in ("path", "line", "handle", "ccn", "finding", "mark", "base_ccn", "carried_from"):
        assert f"`{fn_key}`" in section and fn_key in fn


def test_any_other_host_section_turn_hook_form_runs_without_path(tmp_path, capsys, monkeypatch):
    """docs/adoption.md's "Any other host" section also documents the turn-hook
    form (`crapkit step --json --session ID` without `--path`) and it runs on a
    dirty repo as written."""
    section = _section("Any other host")
    turn_cmd = "crapkit step --json --session ID"
    assert turn_cmd in section

    repo = tmp_path / "repo"
    (repo / "calc").mkdir(parents=True)
    (repo / "crapkit.toml").write_text(TOML, encoding="utf-8")
    (repo / "calc" / "grade.py").write_text(CLEAN, encoding="utf-8")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "base")
    (repo / "calc" / "grade.py").write_text(BREACH, encoding="utf-8")

    argv = shlex.split(turn_cmd.replace("ID", "turn-1"))[1:]
    monkeypatch.chdir(repo)
    code = main(argv)
    doc = json.loads(capsys.readouterr().out)

    assert code == 0
    assert (doc["schema"], doc["status"], doc["exit"], doc["outcome"], doc["session"]) == (
        2, "ok", 0, "advice", "turn-1")
    assert doc["roots"][0]["functions"][0]["path"] == "calc/grade.py"
