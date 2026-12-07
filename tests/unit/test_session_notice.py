"""Unit, contract, variation and accuracy tests for the session notice.

Covers `step.session_notice`, `step.run` with `kind="start"`, Claude Code's
SessionStart translation in `claude_hook`, version-skew line appending from
`$CLAUDE_PLUGIN_ROOT/.claude-plugin/plugin.json`, and ceiling accuracy against
`Config.ceiling_of`, `Config.ceilings` and a two-scope fixture.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import crapkit
from crapkit import step
from crapkit.cli import claude_hook, main
from crapkit.config import load_config_text
from crapkit.doctor import session_version_line
from crapkit.store import SnapshotStore

TOML_BASE = """[crapkit]
target = 6

[[scope]]
name = "calc"
paths = ["calc"]
languages = ["python"]
"""

TOML_TWO_SCOPES = """[crapkit]
target = 6
notes = ["Keep helpers under ceiling 6."]

[[scope]]
name = "core"
paths = ["core"]
languages = ["python"]

[[scope]]
name = "legacy"
paths = ["legacy"]
languages = ["python"]
target = 10
notes = ["Legacy module ratchets down from 10."]
"""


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


def _write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    return path


def _run_claude_hook(payload: dict, cwd: Path, *, env_extra: dict[str, str | None] | None = None):
    return subprocess.run(
        [sys.executable, "-m", "crapkit", "claude-hook", "--protocol", "2"],
        input=json.dumps(payload),
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=_child_env(env_extra),
        timeout=120,
    )


# --- session_notice: content, byte cap, notes truncation, stop_check ----------


def test_session_notice_on_40_long_notes_caps_at_600_bytes_and_names_cut_and_brief():
    notes = ", ".join(json.dumps(f"Operational trap #{i:02d}: " + ("x" * 60)) for i in range(40))
    cfg = load_config_text(f"[crapkit]\ntarget = 6\nnotes = [{notes}]\n\n"
                           '[[scope]]\nname = "src"\npaths = ["src"]\nlanguages = ["python"]\n')

    notice = step.session_notice(cfg)

    assert len(notice.encode("utf-8")) <= 600, len(notice.encode("utf-8"))
    assert "omitted" in notice.lower() or "cut" in notice.lower(), notice
    assert "brief" in notice.lower(), notice
    # Every note is > 80 bytes so well over 30 of the 40 must be omitted.
    assert any(str(n) in notice for n in range(30, 41)), notice


def test_session_notice_carries_crap_in_words_ceilings_tests_first_advisories_and_no_stop_line():
    cfg = load_config_text(TOML_TWO_SCOPES)

    notice = step.session_notice(cfg)
    low = notice.lower()

    assert len(notice.encode("utf-8")) <= 600
    assert "crap" in low and "complexity" in low and "coverage" in low
    assert "default 6" in notice and "legacy 10" in notice
    assert "tests" in low and "first" in low
    assert "advisor" in low and "edit" in low
    assert "Keep helpers under ceiling 6." in notice
    assert "Legacy module ratchets down from 10." in notice
    assert "at stop" not in low


def test_session_notice_includes_stop_line_only_when_stop_check_is_on():
    base = load_config_text(TOML_BASE)
    with_stop = SimpleNamespace(ceilings=base.ceilings, notes=(), scope_notes={}, stop_check=True)
    without_stop = SimpleNamespace(ceilings=base.ceilings, notes=(), scope_notes={}, stop_check=False)

    on_text = step.session_notice(with_stop)
    off_text = step.session_notice(without_stop)

    assert "stop" in on_text.lower()
    assert "stop" not in off_text.lower()
    assert len(on_text.encode("utf-8")) <= 600


def test_session_notice_on_many_scopes_still_fits_within_600_bytes():
    scopes = "".join(
        f'[[scope]]\nname = "very_long_scope_name_{i:02d}"\npaths = ["s{i}"]\n'
        f'languages = ["python"]\ntarget = {7 + i}\n\n'
        for i in range(40)
    )
    cfg = load_config_text("[crapkit]\ntarget = 6\n\n" + scopes)

    notice = step.session_notice(cfg)

    assert len(notice.encode("utf-8")) <= 600


# --- isolation: no store open, no git spawn, no lizard import -----------------


def test_session_start_opens_no_store_starts_no_git_and_imports_no_lizard(tmp_path):
    repo = tmp_path / "repo"
    _write(repo, "crapkit.toml", TOML_TWO_SCOPES)
    payload = {
        "session_id": "sess-iso",
        "transcript_path": str(repo / ".claude/transcript.jsonl"),
        "cwd": str(repo),
        "hook_event_name": "SessionStart",
        "source": "startup",
    }
    probe = (
        "import io, json, subprocess, sys\n"
        "from contextlib import redirect_stdout\n"
        "import crapkit.store as _st\n"
        "counts = {'rw': 0, 'ro': 0, 'spawns': 0}\n"
        "orig_init = _st.SnapshotStore.__init__\n"
        "orig_ro = _st.SnapshotStore.read_only.__func__\n"
        "orig_popen, orig_run = subprocess.Popen, subprocess.run\n"
        "def spy_init(self, *a, **kw):\n"
        "    counts['rw'] += 1\n"
        "    return orig_init(self, *a, **kw)\n"
        "def spy_ro(cls, *a, **kw):\n"
        "    counts['ro'] += 1\n"
        "    return orig_ro(cls, *a, **kw)\n"
        "def spy_popen(*a, **kw):\n"
        "    counts['spawns'] += 1\n"
        "    return orig_popen(*a, **kw)\n"
        "def spy_run(*a, **kw):\n"
        "    counts['spawns'] += 1\n"
        "    return orig_run(*a, **kw)\n"
        "_st.SnapshotStore.__init__ = spy_init\n"
        "_st.SnapshotStore.read_only = classmethod(spy_ro)\n"
        "subprocess.Popen, subprocess.run = spy_popen, spy_run\n"
        "from crapkit.cli import main\n"
        "buf = io.StringIO()\n"
        "with redirect_stdout(buf):\n"
        "    code = main(['claude-hook', '--protocol', '2'])\n"
        "print(json.dumps({'code': code, 'out': buf.getvalue(), 'rw': counts['rw'], "
        "'ro': counts['ro'], 'spawns': counts['spawns'], 'lizard': 'lizard' in sys.modules}))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", probe],
        input=json.dumps(payload),
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=_child_env({"CLAUDE_PLUGIN_ROOT": None}),
        check=True,
        timeout=120,
    )
    info = json.loads(done.stdout.splitlines()[-1])

    assert info["code"] == 0
    assert (info["rw"], info["ro"], info["spawns"], info["lizard"]) == (0, 0, 0, False)
    parsed = json.loads(info["out"])
    assert parsed["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    assert parsed["hookSpecificOutput"]["additionalContext"] == step.session_notice(
        load_config_text(TOML_TWO_SCOPES)
    )


# --- variations: session_notice=false, sources, version skew, step --event start ---


def test_session_notice_false_silences_session_start_and_step_start(tmp_path, capsys):
    repo = tmp_path / "repo"
    _write(repo, "crapkit.toml", TOML_BASE.replace("target = 6", "target = 6\nsession_notice = false"))
    payload = {
        "session_id": "sess-off",
        "transcript_path": str(repo / ".claude/transcript.jsonl"),
        "cwd": str(repo),
        "hook_event_name": "SessionStart",
        "source": "startup",
    }

    done = _run_claude_hook(payload, tmp_path, env_extra={"CLAUDE_PLUGIN_ROOT": None})
    assert (done.returncode, done.stdout, done.stderr) == (0, "", "")

    code = main(["step", "--event", "start", "--repo", str(repo), "--json"])
    out = json.loads(capsys.readouterr().out)
    assert code == 0 and out["event"] == "start" and out["notice"] is None

    code_plain = main(["step", "--event", "start", "--repo", str(repo)])
    assert code_plain == 0 and capsys.readouterr().out == ""


@pytest.mark.parametrize("source", ["startup", "resume", "clear", "compact"])
def test_session_start_answers_same_notice_for_every_claude_source(tmp_path, source):
    repo = tmp_path / "repo"
    _write(repo, "crapkit.toml", TOML_BASE)
    expected = step.session_notice(load_config_text(TOML_BASE))
    payload = {
        "session_id": f"sess-{source}",
        "transcript_path": str(repo / ".claude/transcript.jsonl"),
        "cwd": str(repo),
        "hook_event_name": "SessionStart",
        "source": source,
    }

    done = _run_claude_hook(payload, tmp_path, env_extra={"CLAUDE_PLUGIN_ROOT": None})

    assert (done.returncode, done.stderr) == (0, "")
    assert json.loads(done.stdout) == {
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": expected,
        }
    }


def _next_minor(version: str) -> str:
    parts = [int(p) for p in version.split(".")[:3]]
    return f"{parts[0]}.{parts[1]}.{parts[2] + 1}"


def test_session_start_appends_version_line_only_on_skew_and_when_notice_is_on(tmp_path):
    repo = tmp_path / "repo"
    _write(repo, "crapkit.toml", TOML_BASE)
    ahead_root = tmp_path / "plugin-ahead"
    ahead_ver = _next_minor(crapkit.__version__)
    _write(ahead_root, ".claude-plugin/plugin.json", json.dumps({"name": "crapkit", "version": ahead_ver}))
    same_root = tmp_path / "plugin-same"
    _write(same_root, ".claude-plugin/plugin.json", json.dumps({"name": "crapkit", "version": crapkit.__version__}))
    payload = {
        "session_id": "sess-skew",
        "transcript_path": str(repo / ".claude/transcript.jsonl"),
        "cwd": str(repo),
        "hook_event_name": "SessionStart",
        "source": "startup",
    }
    expected_notice = step.session_notice(load_config_text(TOML_BASE))
    expected_line = session_version_line(ahead_ver, crapkit.__version__)
    assert expected_line is not None

    # Ahead plugin -> notice + version line
    ahead = _run_claude_hook(payload, tmp_path, env_extra={"CLAUDE_PLUGIN_ROOT": str(ahead_root)})
    assert ahead.returncode == 0 and ahead.stderr == ""
    ctx_ahead = json.loads(ahead.stdout)["hookSpecificOutput"]["additionalContext"]
    assert ctx_ahead == f"{expected_notice}\n{expected_line}"

    # Equal versions -> no version line
    same = _run_claude_hook(payload, tmp_path, env_extra={"CLAUDE_PLUGIN_ROOT": str(same_root)})
    assert json.loads(same.stdout)["hookSpecificOutput"]["additionalContext"] == expected_notice

    # CLAUDE_PLUGIN_ROOT unset -> no version line
    unset = _run_claude_hook(payload, tmp_path, env_extra={"CLAUDE_PLUGIN_ROOT": None})
    assert json.loads(unset.stdout)["hookSpecificOutput"]["additionalContext"] == expected_notice

    # session_notice = false with ahead plugin -> empty stdout, no version line
    off_repo = tmp_path / "off-repo"
    _write(off_repo, "crapkit.toml", TOML_BASE.replace("target = 6", "target = 6\nsession_notice = false"))
    off_payload = {**payload, "cwd": str(off_repo)}
    off = _run_claude_hook(off_payload, tmp_path, env_extra={"CLAUDE_PLUGIN_ROOT": str(ahead_root)})
    assert (off.returncode, off.stdout, off.stderr) == (0, "", "")


def test_crapkit_step_event_start_json_and_text_print_the_notice(tmp_path, capsys):
    repo = tmp_path / "repo"
    _write(repo, "crapkit.toml", TOML_TWO_SCOPES)
    expected = step.session_notice(load_config_text(TOML_TWO_SCOPES))

    code_json = main(["step", "--event", "start", "--repo", str(repo), "--json"])
    doc = json.loads(capsys.readouterr().out)
    assert code_json == 0
    assert (doc["schema"], doc["status"], doc["exit"], doc["event"]) == (2, "ok", 0, "start")
    assert doc["notice"] == expected

    code_text = main(["step", "--event", "start", "--repo", str(repo)])
    text = capsys.readouterr().out.rstrip("\n")
    assert code_text == 0 and text == expected


# --- accuracy: ceilings shown against Config.ceiling_of, inventory/doctor, hand fixture ---


def test_notice_ceilings_match_config_ceiling_of_coverage_and_hand_fixture(tmp_path, capsys):
    two_scopes_cc = (
        '[crapkit]\ntarget = 6\nnotes = ["Keep helpers under ceiling 6."]\n\n'
        '[[scope]]\nname = "core"\npaths = ["core"]\nlanguages = ["python"]\ncoverage_optional = true\n\n'
        '[[scope]]\nname = "legacy"\npaths = ["legacy"]\nlanguages = ["python"]\n'
        'target = 10\ncoverage_optional = true\nnotes = ["Legacy module ratchets down from 10."]\n'
    )
    repo = tmp_path / "hand"
    _write(repo, "crapkit.toml", two_scopes_cc)
    _write(repo, "core/a.py", "def ok(x):\n    return x\n")
    _write(repo, "legacy/b.py", "def old(x):\n    return x\n")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "init"],
                   cwd=repo, check=True)

    cfg = load_config_text(two_scopes_cc)
    notice = step.session_notice(cfg)

    # 1. Config.ceiling_of per scope
    assert cfg.ceiling_of("core") == 6
    assert cfg.ceiling_of("legacy") == 10
    assert cfg.ceilings == {"default": 6, "legacy": 10}
    assert "default 6" in notice and "legacy 10" in notice

    # 2. doctor accepts session_notice without unknown-key warnings, and coverage --json reports the same ceilings
    doc_code = main(["doctor", "--repo", str(repo), "--json"])
    doc_out = json.loads(capsys.readouterr().out)
    assert doc_code == 0 and not any("session_notice" in w for w in doc_out["warnings"])

    cov_code = main(["coverage", "--repo", str(repo), "--json"])
    cov_out = json.loads(capsys.readouterr().out)
    assert cov_code == 0
    assert cov_out["ceilings"] == cfg.ceilings
    for scope_name, ceiling in cov_out["ceilings"].items():
        assert f"{scope_name} {ceiling}" in notice


def test_session_notice_handles_single_oversized_note_and_missing_cwd(tmp_path):
    huge = "x" * 520
    cfg = load_config_text(f'[crapkit]\ntarget = 6\nnotes = ["{huge}"]\n\n'
                           '[[scope]]\nname = "src"\npaths = ["src"]\nlanguages = ["python"]\n')
    notice = step.session_notice(cfg)
    assert len(notice.encode("utf-8")) <= 600
    assert "Notes: 1 note(s) omitted; `crapkit brief` shows them." in notice

    missing_res = step.run(step.StepEvent("start", tmp_path / "no-such-dir", "sess-missing"))
    assert missing_res.notice is None and step.render_text(missing_res) == ""


def test_session_start_ignores_missing_or_corrupt_plugin_manifest(tmp_path, monkeypatch, capsys):
    repo = tmp_path / "repo"
    _write(repo, "crapkit.toml", TOML_BASE)
    expected = step.session_notice(load_config_text(TOML_BASE))
    payload = json.dumps({
        "session_id": "sess-bad-manifest",
        "transcript_path": str(repo / ".claude/transcript.jsonl"),
        "cwd": str(repo),
        "hook_event_name": "SessionStart",
        "source": "startup",
    })
    for label, setup in (
        ("missing", lambda d: d.mkdir(parents=True)),
        ("corrupt", lambda d: _write(d, ".claude-plugin/plugin.json", "{not-json")),
        ("non-string", lambda d: _write(d, ".claude-plugin/plugin.json", '{"version": 123}')),
    ):
        root = tmp_path / f"plugin-{label}"
        setup(root)
        monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", str(root))
        import io
        monkeypatch.setattr(sys, "stdin", io.StringIO(payload))
        rc = claude_hook.cmd_claude_hook(SimpleNamespace(protocol="2"))
        out = capsys.readouterr().out
        assert rc == 0
        assert json.loads(out) == {
            "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": expected}
        }
