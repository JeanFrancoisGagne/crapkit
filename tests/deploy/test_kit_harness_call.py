"""Kit tests for kit/harness_call.py and its moved helpers."""
from __future__ import annotations

import copy
import json
import os
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from kit import docsnip, harness_call, profiles, sandbox, state, wheels
from kit.transcript import Step, Transcript

pytestmark = pytest.mark.kit

DEPLOY = Path(__file__).resolve().parent
WINDOWS = os.name == "nt"


# --- PATHS and rows against tools/deploy/pins.toml ---------------------------------------

def test_paths_name_every_pinned_harness_and_catch_a_new_key():
    pins = profiles.pins()
    expected = set(pins["harness"])

    assert set(harness_call.PATHS) == expected
    assert harness_call.missing_paths(pins) == []
    extra = copy.deepcopy(pins)
    extra["harness"]["new-harness"] = {"image": "full", "version": "1.0.0"}
    assert harness_call.missing_paths(extra) == ["new-harness"]


def _keys_for(path_name: str) -> set[str]:
    return {key for key, route in harness_call.PATHS.items() if route.path == path_name}


def test_model_sim_and_cli_routes_hold_to_profiles():
    assert _keys_for("model") == set(profiles.SESSIONS)
    assert _keys_for("cli") == {"aider"}
    assert profiles.load("aider").initialize["client"] == "none"
    missing = [key for key, route in harness_call.PATHS.items()
               if key != "aider" and not (profiles.PROFILES / f"{route.profile}.toml").is_file()]
    assert missing == []
    label = harness_call.path_label("claude-agent-sdk-py")
    assert "claude-agent-sdk" in label
    assert label.startswith("sim")


def _omp_rows(pins: dict) -> list[tuple[str, str, str, str]]:
    return [(row.cell_id, row.state, row.image, row.cadence)
            for row in harness_call.rows(pins) if row.harness == "omp"]


def test_rows_follow_pins_image_and_cadence_including_omp_move():
    pins = copy.deepcopy(profiles.pins())
    pins["harness"]["omp"]["image"] = "core"
    assert _omp_rows(pins) == [
        ("lin-provider-omp", "fresh", "core", "push"),
        ("lin-up-provider-omp", "upgrade", "core", "push"),
    ]

    pins["harness"]["omp"]["image"] = "full"
    assert _omp_rows(pins) == [
        ("lin-provider-omp", "fresh", "full", "nightly"),
        ("lin-up-provider-omp", "upgrade", "full", "nightly"),
    ]

    live = harness_call.rows(profiles.pins())
    assert len(live) == 2 * len(profiles.pins()["harness"])
    assert all((row.cadence == "push") == (row.image == "core") for row in live)


# --- moved helpers: AppServer and upgrade_command ----------------------------------------

def _matches_under_deploy(pattern: str) -> list[str]:
    compiled = re.compile(pattern, re.M)
    found = []
    for path in sorted(DEPLOY.rglob("*.py")):
        if compiled.search(path.read_text(encoding="utf-8")):
            found.append(path.relative_to(DEPLOY).as_posix())
    return found


def test_app_server_and_upgrade_command_live_only_in_kit():
    import test_harness_real_cli

    assert _matches_under_deploy(r"^class AppServer\b") == ["kit/harness_call.py"]
    assert _matches_under_deploy(r"^def upgrade_command\b") == ["kit/state.py"]
    assert test_harness_real_cli.AppServer is harness_call.AppServer


# --- sim path against the candidate (and no-config pointer) ------------------------------

def _write_launcher(bin_dir: Path) -> None:
    """A crapkit console shim pointing at this tree's src/ when no deploy toolchain is active."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    src = str(wheels.SRC / "src")
    if WINDOWS:
        body = f'@set "PYTHONPATH={src}"\r\n@"{sys.executable}" -m crapkit %*\r\n'
        (bin_dir / "crapkit.cmd").write_text(body, encoding="utf-8", newline="")
    else:
        body = f"#!/bin/sh\nPYTHONPATH={src!r} exec {sys.executable!r} -m crapkit \"$@\"\n"
        launcher = bin_dir / "crapkit"
        launcher.write_text(body, encoding="utf-8", newline="\n")
        launcher.chmod(0o755)


def _sim_box(tmp_path: Path, request, monkeypatch):
    """The real deploy sandbox when CRAPKIT_DEPLOY_TOOLCHAIN is set, else a local Sandbox on this tree."""
    if os.environ.get("CRAPKIT_DEPLOY_TOOLCHAIN"):
        box = request.getfixturevalue("box")
        profiles.session_crapkit(box, request.getfixturevalue("templates"))
        return box
    monkeypatch.setattr(docsnip, "root", lambda: wheels.SRC)
    root = tmp_path / "sim-box"
    home, tmp_dir, bin_dir = root / "home", root / "tmp", root / "bin"
    for directory in (home, tmp_dir, bin_dir):
        directory.mkdir(parents=True)
    (home / ".gitconfig").write_text(sandbox.gitconfig(), encoding="utf-8")
    _write_launcher(bin_dir)
    env = dict(os.environ)
    env.update(HOME=str(home), USERPROFILE=str(home), TMP=str(tmp_dir), TEMP=str(tmp_dir), TMPDIR=str(tmp_dir))
    env["PATH"] = os.pathsep.join([str(bin_dir), env.get("PATH", "")])
    return sandbox.Sandbox(root=root, env=env, toolchain=sandbox.Toolchain({}, root), transcript=Transcript("kit-sim"))


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _init_git(box, root: Path) -> Path:
    box.run(["git", "init", "-q", "-b", "main"], cwd=root, expect=0)
    profiles.commit(box, root, "base")
    return root


def _vitest_repo(box, root: Path, provider_version: str | None = None) -> Path:
    """A committed vitest repo with crapkit.toml and node_modules/vitest (plus an optional provider)."""
    root.mkdir(parents=True, exist_ok=True)
    _write_json(root / "package.json", {
        "name": "calc", "private": True, "scripts": {"test": "vitest run"},
        "devDependencies": {"vitest": "5.0.2"},
    })
    (root / "package-lock.json").write_text("{}\n", encoding="utf-8")
    (root / ".gitignore").write_text("node_modules/\n.crapkit/\n", encoding="utf-8")
    _write_json(root / "node_modules" / "vitest" / "package.json", {"name": "vitest", "version": "5.0.2"})
    if provider_version is not None:
        _write_json(root / "node_modules" / "@vitest" / "coverage-v8" / "package.json",
                    {"name": "@vitest/coverage-v8", "version": provider_version})
    (root / "src").mkdir(exist_ok=True)
    (root / "src" / "grade.ts").write_text("export function grade(x: number) { return x; }\n", encoding="utf-8")
    (root / "crapkit.toml").write_text(
        '[crapkit]\ntarget = 6\n\n[[scope]]\nname = "src"\npaths = ["src"]\nlanguages = ["typescript"]\n\n'
        '[[lane]]\nname = "js"\ncommand = "npm run test -- --coverage"\n'
        'artifact = "coverage/coverage-final.json"\nparser = "istanbul"\nscopes = ["src"]\n',
        encoding="utf-8",
    )
    return _init_git(box, root)


def _jest_repo(box, root: Path) -> Path:
    """A committed jest repo with crapkit.toml and no node_modules yet."""
    root.mkdir(parents=True, exist_ok=True)
    _write_json(root / "package.json", {
        "name": "calc", "private": True, "scripts": {"test": "jest"},
        "devDependencies": {"jest": "30.5.2"},
    })
    (root / "package-lock.json").write_text("{}\n", encoding="utf-8")
    (root / ".gitignore").write_text("node_modules/\n.crapkit/\n", encoding="utf-8")
    (root / "src").mkdir(exist_ok=True)
    (root / "src" / "grade.js").write_text("function grade(x) { return x; }\nmodule.exports = { grade };\n",
                                           encoding="utf-8")
    (root / "crapkit.toml").write_text(
        '[crapkit]\ntarget = 6\n\n[[scope]]\nname = "src"\npaths = ["src"]\nlanguages = ["javascript"]\n\n'
        '[[lane]]\nname = "js"\ncommand = "npm run test -- --coverage"\n'
        'artifact = "coverage/coverage-final.json"\nparser = "istanbul"\nscopes = ["src"]\n',
        encoding="utf-8",
    )
    return _init_git(box, root)


def test_call_tools_on_sim_path_returns_check_config_payload_and_no_config_pointer(tmp_path, request, monkeypatch):
    box = _sim_box(tmp_path, request, monkeypatch)
    missing = _vitest_repo(box, box.root / "vitest-missing")
    mismatch = _vitest_repo(box, box.root / "vitest-mismatch", provider_version="4.1.0")
    jest = _jest_repo(box, box.root / "jest-missing")
    unadopted = box.root / "no-config"
    unadopted.mkdir()

    answers = harness_call.call_tools(box, "cursor-agent", missing, [
        ("check_config", {"repo": str(missing)}),
        ("check_config", {"repo": str(mismatch)}),
        ("check_config", {"repo": str(jest)}),
        ("check_config", {"repo": str(unadopted)}),
    ])

    assert [answer.path for answer in answers] == ["sim"] * 4
    assert (answers[0].is_error, answers[0].payload["status"], answers[0].payload["exit"]) == (False, "fail", 1)
    assert any('"@vitest/coverage-v8@5"' in line for line in answers[0].payload["problems"])
    assert (answers[1].is_error, answers[1].payload["status"]) == (False, "ok")
    assert any("built for vitest 4" in line for line in answers[1].payload["warnings"])
    assert (answers[2].is_error, answers[2].payload["status"], answers[2].payload["exit"]) == (False, "fail", 1)
    assert any("npm ci" in line for line in answers[2].payload["problems"])
    assert answers[3].is_error is True
    assert "no crapkit.toml" in answers[3].text


# --- model and cli path extraction -------------------------------------------------------

def test_model_path_keeps_anthropic_is_error_and_duplicate_identical_results(tmp_path, monkeypatch):
    clean = json.dumps({"status": "ok", "exit": 0, "problems": [], "warnings": []})
    fail = json.dumps({"status": "fail", "exit": 1, "problems": ["missing"], "warnings": []})
    bodies = [
        {"messages": [{"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "toolu_0", "content": fail, "is_error": False},
        ]}]},
        {"messages": [{"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "toolu_0", "content": fail, "is_error": False},
            {"type": "tool_result", "tool_use_id": "toolu_1", "content": clean},
            {"type": "tool_result", "tool_use_id": "toolu_2", "content": clean, "is_error": True},
        ]}]},
    ]
    script = SimpleNamespace(called=["mcp__crapkit__check_config"] * 3, crapkit_tools=lambda: ["mcp__crapkit__check_config"])
    monkeypatch.setattr(profiles, "stub_session", lambda *args, **kwargs: (script, bodies, None))
    box = SimpleNamespace(env={"CLAUDE_CONFIG_DIR": str(tmp_path / ".claude")}, transcript=Transcript("anthropic"))

    answers = harness_call.call_tools(box, "claude-code", tmp_path, [
        ("check_config", {"repo": "a"}), ("check_config", {"repo": "b"}), ("check_config", {"repo": "c"}),
    ])

    assert [answer.is_error for answer in answers] == [False, False, True]
    assert [answer.payload["status"] for answer in answers] == ["fail", "ok", "ok"]
    assert all(answer.path == "model" for answer in answers)


def test_model_path_keeps_openai_duplicate_results_and_adds_gemini_client_args(tmp_path, monkeypatch):
    clean = json.dumps({"status": "ok", "exit": 0, "problems": [], "warnings": []})
    seen_calls = []

    def fake_session(box, repo, key, calls, watch=None):
        seen_calls.append((key, calls))
        script = SimpleNamespace(called=["crapkit__check_config"] * len(calls), crapkit_tools=lambda: ["crapkit__check_config"])
        if key == "gemini-cli":
            bodies = [{"contents": [{"role": "user", "parts": [
                {"functionResponse": {"name": "crapkit__check_config", "response": {"output": clean}}},
                {"functionResponse": {"name": "crapkit__check_config", "response": {"output": clean}}},
            ]}]}]
        else:
            bodies = [{"messages": [
                {"role": "tool", "tool_call_id": "call_0", "content": clean},
                {"role": "tool", "tool_call_id": "call_1", "content": clean},
            ]}]
        return script, bodies, None

    monkeypatch.setattr(profiles, "stub_session", fake_session)
    box = SimpleNamespace(env={}, transcript=Transcript("openai-gemini"))

    openai_ans = harness_call.call_tools(box, "opencode", tmp_path, [("check_config", {"repo": "a"}), ("check_config", {"repo": "b"})])
    gemini_ans = harness_call.call_tools(box, "gemini-cli", tmp_path, [("check_config", {"repo": "a"}), ("check_config", {"repo": "b"})])

    assert [(a.is_error, a.payload["status"]) for a in openai_ans] == [(None, "ok"), (None, "ok")]
    assert [(a.is_error, a.payload["status"]) for a in gemini_ans] == [(None, "ok"), (None, "ok")]
    assert seen_calls[1][1] == [("check_config", {"repo": "a", "wait_for_previous": False}),
                                ("check_config", {"repo": "b", "wait_for_previous": False})]


def test_cli_path_runs_doctor_json_and_records_exit_code(tmp_path, monkeypatch):
    monkeypatch.setattr(docsnip, "root", lambda: wheels.SRC)
    payload = {"status": "fail", "exit": 1, "problems": ["lane 'js' runs vitest 5.0.2"], "warnings": []}
    ran = []

    def fake_run(argv, *, cwd=None, env=None, **kwargs):
        ran.append((argv, cwd, env))
        return Step(argv, str(cwd), 1, json.dumps(payload) + "\n", "", 0.1)

    box = SimpleNamespace(root=tmp_path, home=tmp_path / "home", env={"PATH": "/bin"},
                          transcript=Transcript("cli"), run=fake_run)
    box.home.mkdir()
    target = tmp_path / "repo"
    target.mkdir()

    answers = harness_call.call_tools(box, "aider", target, [("check_config", {"repo": str(target)})])

    assert len(answers) == 1
    assert answers[0].path == "cli" and answers[0].is_error is None and answers[0].exit_code == 1
    assert answers[0].payload == payload
    assert ran[0][0] == ["crapkit", "doctor", "--json"] and ran[0][1] == target


def test_upgrading_guide_has_uv_tool_row_and_provider_paragraph(monkeypatch):
    monkeypatch.setattr(docsnip, "root", lambda: wheels.SRC)

    assert state.upgrade_command("uv tool upgrade") == "uv tool upgrade crapkit"
    assert len(harness_call.upgrading_provider_paragraphs()) == 1


def test_provider_cell_assertions_catch_a_one_character_edit_and_cline_cut(tmp_path, request, monkeypatch):
    import test_harness_ts_provider as provider_cells

    box = _sim_box(tmp_path, request, monkeypatch)
    missing = _vitest_repo(box, box.root / "vitest-missing")
    mismatch = _vitest_repo(box, box.root / "vitest-mismatch", provider_version="4.1.0")
    jest = _jest_repo(box, box.root / "jest-missing")
    clean = _vitest_repo(box, box.root / "vitest-clean", provider_version="5.0.2")

    answers = harness_call.call_tools(box, "cursor-agent", missing, [
        ("check_config", {"repo": str(repo)}) for repo in (missing, mismatch, jest, clean)
    ])

    assert provider_cells._assert_missing_provider(answers[0], "5") == 'npm i -D "@vitest/coverage-v8@5"'
    assert provider_cells._assert_mismatch(answers[1], "5") == 'npm i -D "@vitest/coverage-v8@5"'
    assert provider_cells._assert_jest_missing(answers[2]) == "npm ci"
    provider_cells._assert_clean_node(answers[3])

    # Planted wrong value: one character altered in the provider FAIL line fails naming the line.
    tampered = copy.deepcopy(answers[0].payload)
    tampered["problems"] = [line.replace("@vitest/coverage-v8@5", "@vitest/coverage-v8@4")
                            for line in tampered["problems"]]
    wrong = harness_call.Answer(tampered, False, "sim", json.dumps(tampered))
    with pytest.raises(AssertionError, match=r"@vitest/coverage-v8@4"):
        provider_cells._assert_missing_provider(wrong, "5")

    recorded = {}
    provider_cells._check_cline_cut([answers[0]], lambda k, v: recorded.__setitem__(k, v))
    assert recorded["cline_cut_chars"] == "8000"
    over_cut = harness_call.Answer(answers[0].payload, False, "model", "x" * 8001)
    with pytest.raises(AssertionError, match="8000"):
        provider_cells._check_cline_cut([over_cut], lambda k, v: None)


def test_copilot_model_call_disables_and_clears_mcp_tool_cache_keeping_pkg(tmp_path, monkeypatch):
    cache_home = tmp_path / "copilot-cache"
    pkg_marker = cache_home / "pkg" / "binary"
    pkg_marker.parent.mkdir(parents=True)
    pkg_marker.write_text("keep", encoding="utf-8")
    stale = cache_home / "mcp-tools" / "crapkit.json"
    stale.parent.mkdir(parents=True)
    stale.write_text('{"tools": []}', encoding="utf-8")

    clean = json.dumps({"status": "ok", "exit": 0, "problems": [], "warnings": []})
    seen_env = {}

    def fake_session(box, repo, key, calls, watch=None):
        seen_env.update(box.env)
        assert not (cache_home / "mcp-tools").exists()
        assert pkg_marker.is_file()
        script = SimpleNamespace(called=["crapkit-check_config"], crapkit_tools=lambda: ["crapkit-check_config"])
        bodies = [{"messages": [{"role": "tool", "tool_call_id": "call_0", "content": clean}]}]
        return script, bodies, None

    monkeypatch.setattr(profiles, "stub_session", fake_session)
    box = SimpleNamespace(env={"COPILOT_CACHE_HOME": str(cache_home)}, transcript=Transcript("copilot"))

    answers = harness_call.call_tools(box, "copilot-cli", tmp_path, [("check_config", {"repo": "a"})])

    assert seen_env["COPILOT_MCP_TOOL_CACHE"] == "false"
    assert len(answers) == 1 and answers[0].payload["status"] == "ok"


def test_install_mismatched_provider_copies_alias_and_missing_transitive_deps(tmp_path, monkeypatch):
    fixtures = tmp_path / "npm-fixtures"
    _write_json(fixtures / "package-lock.json", {
        "packages": {
            "node_modules/coverage-v8-4": {"dependencies": {"@vitest/utils": "4.1.0", "tinyrainbow": "^3.0.3"}},
            "node_modules/@vitest/utils": {"dependencies": {"@vitest/pretty-format": "4.1.0"}},
            "node_modules/@vitest/pretty-format": {},
            "node_modules/tinyrainbow": {},
        }
    })
    _write_json(fixtures / "node_modules" / "coverage-v8-4" / "package.json",
                {"name": "@vitest/coverage-v8", "version": "4.1.0"})
    _write_json(fixtures / "node_modules" / "@vitest" / "utils" / "package.json",
                {"name": "@vitest/utils", "version": "4.1.0"})
    _write_json(fixtures / "node_modules" / "@vitest" / "pretty-format" / "package.json",
                {"name": "@vitest/pretty-format", "version": "4.1.0"})
    _write_json(fixtures / "node_modules" / "tinyrainbow" / "package.json",
                {"name": "tinyrainbow", "version": "3.0.3"})

    repo = tmp_path / "repo"
    _write_json(repo / "package.json", {"name": "calc", "devDependencies": {"vitest": "5.0.2"}})
    _write_json(repo / "node_modules" / "tinyrainbow" / "package.json",
                {"name": "tinyrainbow", "version": "3.9.9"})

    monkeypatch.setattr(profiles, "sdk_fixtures", lambda box, cache: fixtures)

    version = harness_call.install_mismatched_provider(None, None, repo)

    assert version == "4.1.0"
    assert json.loads((repo / "node_modules" / "@vitest" / "coverage-v8" / "package.json").read_text(encoding="utf-8"))["version"] == "4.1.0"
    assert (repo / "node_modules" / "@vitest" / "utils" / "package.json").is_file()
    assert (repo / "node_modules" / "@vitest" / "pretty-format" / "package.json").is_file()
    assert json.loads((repo / "node_modules" / "tinyrainbow" / "package.json").read_text(encoding="utf-8"))["version"] == "3.9.9"
    assert json.loads((repo / "package.json").read_text(encoding="utf-8"))["devDependencies"]["@vitest/coverage-v8"] == "4.1.0"
