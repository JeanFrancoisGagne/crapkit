"""`crapkit doctor --plugin-root PATH`: does this installed plugin match this CLI?

The plugin and the CLI ship apart. The plugin carries a `hooks.json` that spawns
`crapkit claude-hook --protocol 1`, and a machine whose CLI predates that
subcommand answers with an argparse usage dump on every edit. Nothing on either
side notices: the hook is registered, it runs, and its exit 2 is read as a
finding. This is the handshake that names the drift instead.

Two numbers are compared and nothing else: the manifest's `version` against the
running CLI's, and every `--protocol` the hook handlers name against the one
protocol this CLI answers. Agreement is silence, because a check that prints on
success is a check people stop reading.

The check never reads `crapkit.toml`. A plugin cache is not a repo, and the
question "is my plugin behind my CLI" has no repo in it.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from uvx_process import as_uvx

import crapkit
from crapkit.cli import admin, main
from crapkit.doctor import plugin_handshake

CLI = crapkit.__version__
REPO_PLUGIN = Path(__file__).resolve().parent.parent.parent / "plugin"
# A directory no machine has: doctor names the interpreter it finds beside the
# launcher, and the macOS runner's /usr/local/bin holds Homebrew's python3, so
# /usr/local/bin/crapkit printed `/usr/local/bin/python3 -m pip` there.
ON_PATH = "/crapkit-test-absent/bin/crapkit"
# The memoized original, held before the autouse stub replaces the name. Its
# `__wrapped__` is the uncached function, which is what the two probe tests below
# drive: they set a PATH of their own and a cached answer would ignore it.
RESOLVE = admin._spawned_cli


@pytest.fixture(autouse=True)
def _agreeing_path_crapkit(monkeypatch):
    """The `crapkit` the plugin will spawn, stubbed to agree with this module.

    `_spawned_cli` reads the real PATH and starts what it finds, so without this
    every case here would depend on which crapkit the developer's PATH happens
    to carry. The cache is cleared on both sides so no answer crosses a test
    boundary.
    """
    RESOLVE.cache_clear()
    monkeypatch.setattr(admin, "_spawned_cli", lambda: (ON_PATH, CLI))
    yield
    RESOLVE.cache_clear()


def _handler(protocol: str) -> dict:
    return {"type": "command", "command": "crapkit",
            "args": ["claude-hook", "--protocol", protocol],
            "timeout": 20, "statusMessage": "crapkit advisory",
            "async": True, "asyncRewake": True, "if": "Edit(*.py)"}


def _write(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = payload if isinstance(payload, str) else json.dumps(payload)
    path.write_text(text, encoding="utf-8")


def plugin(root: Path, *, version: str = CLI, protocol: str | None = "2",
           manifest: bool = True, name: str = "crapkit") -> Path:
    """A plugin tree shaped like an installed one: a manifest and a hooks file.

    `protocol=None` ships no hooks.json at all, which is a plugin that registers
    no advisory hook rather than one that registers a wrong protocol.
    """
    if manifest:
        _write(root / ".claude-plugin" / "plugin.json", {"name": name, "version": version})
    if protocol is not None:
        _write(root / "hooks" / "hooks.json",
               {"hooks": {"PostToolUse": [{"matcher": "Edit|Write|Bash",
                                           "hooks": [_handler(protocol)]}]}})
    return root


def check(root: Path, capsys) -> tuple[int, list[str], str]:
    """The subcommand at its public seam: exit code, stdout lines, stderr."""
    code = main(["doctor", "--plugin-root", str(root)])
    out = capsys.readouterr()
    return code, out.out.splitlines(), out.err


# --- agreement is silence -----------------------------------------------------

def test_a_plugin_that_matches_this_cli_prints_nothing(tmp_path, capsys):
    code, lines, err = check(plugin(tmp_path / "p"), capsys)

    assert (code, lines, err) == (0, [], "")


def test_the_plugin_this_repo_ships_matches_the_cli_it_ships_with(capsys):
    """The dogfood pin. `plugin/.claude-plugin/plugin.json` tracks pyproject and
    `plugin/hooks/hooks.json` names protocol 1; a release that moves one without
    the other is caught here rather than on somebody's machine."""
    code, lines, err = check(REPO_PLUGIN, capsys)

    assert (code, lines, err) == (0, [], "")


# --- the drift the handshake exists for ---------------------------------------

def test_a_version_gap_is_one_line_naming_both_numbers(tmp_path, capsys):
    """A reader holding one line has to be able to act on it, so the line says
    which two versions disagree, which side is behind, and the commands that
    move that side.

    A plugin behind the CLI is already installed, and `claude plugin install`
    on it only answers so (Claude Code 2.1.281): the same doctor line came back
    after it. The marketplace refresh and `claude plugin update` the README runs
    after an upgrade are what move it."""
    code, lines, err = check(plugin(tmp_path / "p", version="0.1.0"), capsys)

    assert (code, err) == (1, "")
    assert len(lines) == 1, lines
    assert "0.1.0" in lines[0] and CLI in lines[0], lines[0]
    assert "`claude plugin marketplace update crapkit`" in lines[0], lines[0]
    assert "`claude plugin update crapkit@crapkit --scope user`" in lines[0], lines[0]
    assert "claude plugin install" not in lines[0], lines[0]


def test_a_protocol_this_cli_does_not_answer_is_one_line(tmp_path, capsys):
    """`claude-hook --protocol 99` exits 0 silent by contract, so a plugin ahead
    of the CLI is a hook that runs on every edit and never says anything. The
    silence is correct and undiagnosable; this line is the diagnosis."""
    code, lines, err = check(plugin(tmp_path / "p", protocol="99"), capsys)

    assert (code, err) == (1, "")
    assert len(lines) == 1, lines
    assert "99" in lines[0] and "claude-hook" in lines[0], lines[0]


def test_two_faults_report_one_line_each(tmp_path, capsys):
    """Version and protocol are two different repairs. Folding them into one
    line would name neither."""
    code, lines, _ = check(plugin(tmp_path / "p", version="0.1.0", protocol="99"), capsys)

    assert code == 1
    assert len(lines) == 2, lines


def test_a_root_with_no_manifest_names_the_file_it_wanted(tmp_path, capsys):
    """Pointed at the wrong directory, doctor says which file was missing rather
    than reporting a version gap against a version nobody wrote."""
    code, lines, _ = check(plugin(tmp_path / "p", manifest=False), capsys)

    assert code == 1
    assert lines == [f"crapkit doctor: the plugin at {tmp_path / 'p'} has no "
                     ".claude-plugin/plugin.json, so it is no plugin root; name the plugin root or a "
                     "directory above it, or run `crapkit doctor --plugin-root` with no PATH to "
                     "check the installs Claude Code and Codex recorded."], lines


def test_a_plugin_with_no_hooks_file_registers_no_advisory_and_says_so(tmp_path, capsys):
    code, lines, _ = check(plugin(tmp_path / "p", protocol=None), capsys)

    assert code == 1
    assert len(lines) == 1 and "hooks/hooks.json" in lines[0], lines


@pytest.mark.parametrize("hooks", [
    {"hooks": []},
    {"hooks": None},
    {"hooks": {"PostToolUse": 1}},
    {"hooks": {"PostToolUse": None}},
    {"hooks": {"PostToolUse": [None]}},
    {"hooks": {"PostToolUse": [{"hooks": None}]}},
    {"hooks": {"PostToolUse": [{"hooks": [None]}]}},
    {"hooks": {"PostToolUse": [{"hooks": [{"args": None}]}]}},
    {"hooks": {"PostToolUse": [{"hooks": [{"args": "--protocol 1"}]}]}},
    {"hooks": {"PostToolUse": [{"hooks": [{"args": ["--protocol", []]}]}]}},
    [],
], ids=["hooks-a-list", "hooks-null", "event-a-number", "event-null", "matcher-null",
        "matcher-hooks-null", "handler-null", "args-null", "args-a-string",
        "args-holding-a-list", "top-level-list"])
def test_malformed_hook_shapes_report_the_file_without_crashing(tmp_path, capsys, hooks):
    root = plugin(tmp_path / "p")
    _write(root / "hooks" / "hooks.json", hooks)

    code, lines, err = check(root, capsys)

    assert code == 1
    assert len(lines) == 1 and "readable hooks/hooks.json" in lines[0]
    assert not err


# --- what it does not read ----------------------------------------------------

def test_the_handshake_runs_where_there_is_no_crapkit_toml(tmp_path, capsys, monkeypatch):
    """A plugin cache is not a repo. Loading the repo config first would exit 3
    on the config error of whatever directory the operator happened to be in."""
    elsewhere = tmp_path / "not-a-repo"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)

    code, lines, err = check(plugin(tmp_path / "p"), capsys)

    assert (code, lines, err) == (0, [], "")


def test_a_broken_repo_config_does_not_reach_the_handshake(tmp_path, capsys, monkeypatch):
    """The stronger form: a `crapkit.toml` that cannot parse sits in cwd, and the
    plugin check still answers about the plugin."""
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / "crapkit.toml").write_text("[crapkit\n", encoding="utf-8")
    monkeypatch.chdir(broken)

    code, lines, _ = check(plugin(tmp_path / "p", version="0.1.0"), capsys)

    assert code == 1
    assert len(lines) == 1 and "0.1.0" in lines[0], lines


# --- the comparison itself ----------------------------------------------------

def _lines(**kw) -> list[str]:
    args = {"where": "/plugins/crapkit", "version": "0.4.0", "cli_version": "0.4.0",
            "cli_where": ON_PATH, "protocols": ("1",), "supported": "1"}
    return plugin_handshake(**{**args, **kw})


def test_matching_input_produces_no_lines():
    assert _lines() == []


def test_a_handler_that_names_no_protocol_is_not_a_mismatch():
    """argparse defaults `--protocol` to 1, so a handler that omits the flag
    asks for exactly what this CLI answers. Reading the omission as a mismatch
    would print a line about a hook that works."""
    assert _lines(protocols=()) == []


def test_every_odd_protocol_appears_in_the_one_protocol_line():
    (line,) = _lines(protocols=("1", "2", "99", "2"))

    assert "2, 99" in line, line
    assert "99, 2" not in line, "the odd protocols are sorted, so the line never moves"


def test_a_missing_manifest_stops_the_comparison_it_cannot_make():
    """No manifest means no version to compare. Reporting a protocol gap under it
    would bury the one fact that explains both."""
    assert len(_lines(version=None, protocols=("99",))) == 1


@pytest.mark.parametrize("kw", [{"version": "0.1.0"}, {"protocols": None},
                                {"protocols": ("99",)}, {"version": None}])
def test_each_fault_alone_produces_exactly_one_line(kw):
    assert len(_lines(**kw)) == 1


# --- finding the plugin (#28) --------------------------------------------------
#
# Claude Code caches an install at cache/<marketplace>/<plugin>/<version>/ and
# keeps the old version beside the new one after an update. The newest is the
# one it runs, so that is the one checked, and the operator may point at any
# directory above it, or at nothing at all.

def test_a_directory_above_the_install_resolves_to_the_newest_version(tmp_path, capsys):
    cache = tmp_path / "cache" / "crapkit" / "crapkit"
    plugin(cache / "0.4.2", version="0.4.2")
    plugin(cache / CLI)

    code, lines, err = check(tmp_path / "cache", capsys)

    assert (code, err) == (0, "")
    assert lines == [f"crapkit doctor: checking {cache / CLI}"], lines


def test_a_root_the_operator_typed_is_judged_without_a_line_about_itself(tmp_path, capsys):
    """The search under a named directory reaches three levels, so a source
    checkout can win over an install and the reader would never know which tree
    the verdict came from. Naming the chosen root costs one line — but only when
    it was found rather than typed, or agreement stops being silence."""
    exact = plugin(tmp_path / "p")

    code, lines, err = check(exact, capsys)

    assert (code, lines, err) == (0, [], ""), "a typed root names itself"


def test_the_newest_is_decided_by_version_not_by_name_order(tmp_path, capsys):
    cache = tmp_path / "cache" / "m" / "crapkit"
    plugin(cache / "0.10.0", version="0.10.0")
    plugin(cache / "0.9.0", version="0.9.0")

    code, lines, _ = check(cache, capsys)

    assert code == 1 and len(lines) == 2, lines
    assert lines[0] == f"crapkit doctor: checking {cache / '0.10.0'}", lines[0]
    assert "0.10.0" in lines[1], lines[1]


def test_no_path_reads_claude_code_s_plugin_cache(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    root = plugin(tmp_path / "plugins" / "cache" / "crapkit" / "crapkit" / CLI)

    code = main(["doctor", "--plugin-root"])
    out = capsys.readouterr()

    assert (code, out.err) == (0, "")
    assert out.out.splitlines() == [f"crapkit doctor: checking {root}"], out.out


def test_no_path_honours_the_installer_s_record(tmp_path, capsys, monkeypatch):
    """installed_plugins.json names the install directory, so a record pointing
    outside the cache layout still resolves."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    root = plugin(tmp_path / "elsewhere" / "crapkit-plugin", version="0.1.0")
    _write(tmp_path / "plugins" / "installed_plugins.json",
           {"plugins": {"crapkit@crapkit": [{"installPath": str(root), "version": "0.1.0"}]}})

    code = main(["doctor", "--plugin-root"])
    lines = capsys.readouterr().out.splitlines()

    assert code == 1 and len(lines) == 2, lines
    assert lines[0] == f"crapkit doctor: checking {root}", lines[0]
    assert "0.1.0" in lines[1], lines[1]


def test_no_path_and_no_install_is_one_line_naming_where_it_looked(tmp_path, capsys,
                                                                   monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))

    code = main(["doctor", "--plugin-root"])
    lines = capsys.readouterr().out.splitlines()

    assert code == 1 and len(lines) == 1, lines
    assert lines[0] == (
        f"crapkit doctor: no installed crapkit plugin under {tmp_path / 'plugins'} or "
        f"{tmp_path / 'codex'}. Claude Code installs it with `claude plugin marketplace add "
        "JeanFrancoisGagne/crapkit --sparse .claude-plugin plugin`, then `claude plugin install "
        "crapkit@crapkit`; Codex with `codex plugin marketplace add "
        f"https://github.com/JeanFrancoisGagne/crapkit.git --ref v{CLI} --sparse .claude-plugin "
        "--sparse plugin`, then `codex plugin add crapkit@crapkit`. For a plugin kept anywhere "
        "else, pass --plugin-root PATH.")


def test_no_path_and_no_claude_code_install_checks_codex_s_cache(tmp_path, capsys, monkeypatch):
    """A Codex-only machine ran `doctor --plugin-root` and was told to install
    the plugin with Claude Code."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    root = plugin(tmp_path / "codex" / "plugins" / "cache" / "crapkit" / "crapkit" / CLI)

    code = main(["doctor", "--plugin-root"])
    out = capsys.readouterr()

    assert (code, out.err) == (0, "")
    assert out.out.splitlines() == [f"crapkit doctor: checking {root}"], out.out


def test_no_path_looks_under_the_user_home_without_home_variables(capsys, monkeypatch,
                                                                  without_home_variables):
    """With no CLAUDE_CONFIG_DIR and no USERPROFILE, `doctor --plugin-root` died
    on `RuntimeError: Could not determine home directory.` instead of looking
    where Claude Code keeps this user's plugins. The installs are stubbed away
    so the answer does not depend on what this machine has installed."""
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.setattr(admin, "_recorded_installs", lambda plugins: [])
    monkeypatch.setattr(admin, "_manifest_roots", lambda under: [])

    code = main(["doctor", "--plugin-root"])
    lines = capsys.readouterr().out.splitlines()

    assert code == 1 and len(lines) == 1, lines
    assert str(without_home_variables / ".claude" / "plugins") in lines[0], lines[0]
    assert str(without_home_variables / ".codex") in lines[0], lines[0]


def test_a_cache_shared_with_other_plugins_yields_crapkit_not_the_highest_version(tmp_path,
                                                                                    capsys):
    """A real cache holds every vendor's plugins. Picking the highest version
    across all of them checked security-guidance 2.0.6 against the crapkit CLI
    and prescribed reinstalling crapkit."""
    cache = tmp_path / "cache"
    plugin(cache / "official" / "security-guidance" / "2.0.6", name="security-guidance",
           version="2.0.6")
    root = plugin(cache / "crapkit" / "crapkit" / CLI)

    code, lines, err = check(cache, capsys)

    assert (code, err) == (0, "")
    assert lines == [f"crapkit doctor: checking {root}"], lines


@pytest.mark.parametrize("above", ["", "plugins", "plugins/cache", "plugins/cache/crapkit"])
def test_every_directory_above_the_install_in_claude_code_s_layout_reaches_it(tmp_path, capsys,
                                                                             above):
    """`~/.claude` and `~/.claude/plugins` sit five and four levels above the
    manifest; the search steps into `plugins` and `cache` first, which also
    keeps the marketplace clone beside the cache out of the answer."""
    root = plugin(tmp_path / "plugins" / "cache" / "crapkit" / "crapkit" / CLI)
    plugin(tmp_path / "plugins" / "marketplaces" / "crapkit" / "plugin", version="0.1.0")

    code, lines, err = check(tmp_path / above, capsys)

    assert (code, err) == (0, "")
    assert lines == [f"crapkit doctor: checking {root}"], lines


def test_a_path_with_no_manifest_anywhere_under_it_still_names_the_file(tmp_path, capsys):
    """The line for a wrong directory survives the search under it."""
    (tmp_path / "empty").mkdir()

    code, lines, _ = check(tmp_path / "empty", capsys)

    assert code == 1
    assert lines == [f"crapkit doctor: the plugin at {tmp_path / 'empty'} has no "
                     ".claude-plugin/plugin.json, so it is no plugin root; name the plugin root or a "
                     "directory above it, or run `crapkit doctor --plugin-root` with no PATH to "
                     "check the installs Claude Code and Codex recorded."], lines


# --- the CLI the hook will spawn, not the one this check runs in ---------------
#
# plugin/hooks/hooks.json names a bare `crapkit` on every PostToolUse entry and
# plugin/.mcp.json names it for the MCP server, so what the plugin starts is
# PATH's answer. Compared against this module's __version__ the handshake
# described its own process: run from a venv holding 0.4.11 beside a pipx copy
# at 0.1.0, it called the two versions equal while the hook spawned the older
# one, and run where PATH carries no crapkit at all it printed nothing.

def _crapkit_shim(directory: Path, version: str) -> None:
    """A `crapkit` on PATH that answers `--version` and nothing else, spelled
    the way this platform's shell can start one."""
    directory.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        (directory / "crapkit.bat").write_text(f"@echo crapkit {version}\n", encoding="utf-8")
        return
    shim = directory / "crapkit"
    shim.write_text(f'#!/bin/sh\necho "crapkit {version}"\n', encoding="utf-8")
    shim.chmod(0o755)


def test_the_version_compared_is_the_one_the_path_crapkit_answers(tmp_path, capsys,
                                                                  monkeypatch):
    """A venv crapkit beside an older pipx copy: the plugin matches the module
    running this check and still disagrees with the CLI the hook spawns."""
    monkeypatch.setattr(admin, "_spawned_cli", lambda: ("/opt/pipx/bin/crapkit", "0.1.0"))

    code, lines, _ = check(plugin(tmp_path / "p", version=CLI), capsys)

    assert code == 1 and len(lines) == 1, lines
    assert "0.1.0" in lines[0] and CLI in lines[0], lines[0]
    assert "/opt/pipx/bin/crapkit" in lines[0], "the line names which executable answered"


def test_no_crapkit_on_path_is_a_fail_naming_what_cannot_start(tmp_path, capsys,
                                                               monkeypatch):
    """pip into a project .venv is the usual install, and it puts the console
    script only in that venv's Scripts. Every edit then fires a command that
    cannot start and the MCP server never comes up, and this was the one command
    written to check the plugin against the CLI it will call."""
    monkeypatch.setattr(admin, "_spawned_cli", lambda: None)

    code, lines, _ = check(plugin(tmp_path / "p"), capsys)

    assert code == 1 and len(lines) == 1, lines
    assert "hooks/hooks.json" in lines[0] and ".mcp.json" in lines[0], lines[0]
    assert "PATH" in lines[0], lines[0]


def _launcher(directory: Path) -> Path:
    directory.mkdir(parents=True)
    launcher = directory / ("crapkit.exe" if os.name == "nt" else "crapkit")
    launcher.write_bytes(b"")
    return launcher


def test_no_crapkit_on_path_names_the_directory_that_holds_this_crapkits_launcher(tmp_path, capsys,
                                                                                 monkeypatch):
    """pip --user puts the launcher in ~/.local/bin or %APPDATA%\\Python\\PythonXY\\Scripts,
    which most PATHs lack, and the plugin then shows `Failed to connect`. The
    doctor a user runs by its full path, or as `python -m crapkit`, knows which
    directory its own launcher sits in, so the FAIL names it."""
    scripts = _launcher(tmp_path / "user" / "bin").parent
    monkeypatch.setattr(admin, "_spawned_cli", lambda: None)
    monkeypatch.setattr(admin, "_launcher_dirs", lambda: [tmp_path / "venv" / "bin", scripts])

    code, lines, _ = check(plugin(tmp_path / "p"), capsys)

    assert code == 1 and len(lines) == 1, lines
    assert lines[0].endswith(f"This crapkit's launcher is in {scripts}, which PATH does not list: add that "
                             "directory to PATH, then restart the agent."), lines[0]
    assert "(`pipx install crapkit`)" in lines[0], "the other way out stays on the line"


def test_no_launcher_beside_this_crapkit_leaves_the_fail_as_it_was(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(admin, "_spawned_cli", lambda: None)
    monkeypatch.setattr(admin, "_launcher_dirs", lambda: [tmp_path / "nothing-here"])

    code, lines, _ = check(plugin(tmp_path / "p"), capsys)

    assert code == 1 and lines[0].endswith("or point the plugin at the environment holding it."), lines[0]


def test_the_launcher_dirs_are_this_interpreters_scripts_then_the_user_schemes():
    import sysconfig

    user = sysconfig.get_preferred_scheme("user")

    assert admin._launcher_dirs() == [Path(sysconfig.get_path("scripts")),
                                      Path(sysconfig.get_path("scripts", user))]


def test_the_probe_reads_the_version_off_the_executable_it_found(tmp_path, monkeypatch):
    """The resolution itself, against a real shim: which() picks it up and the
    number comes back off its own `--version`, not out of this process."""
    _crapkit_shim(tmp_path / "bin", "9.9.9")
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))

    executable, version = RESOLVE.__wrapped__()

    assert Path(executable).parent == tmp_path / "bin", executable
    assert version == "9.9.9", version


def test_an_empty_path_resolves_no_crapkit_at_all(tmp_path, monkeypatch):
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))

    assert RESOLVE.__wrapped__() is None


def _uvx_process(tmp_path: Path, monkeypatch) -> Path:
    """This process as `uvx crapkit` starts it, with uvx's launcher in the
    cached environment's bin. Returns that bin, which uv put first on this
    process's PATH and on no other."""
    own = as_uvx(tmp_path, monkeypatch)
    _crapkit_shim(own, CLI)
    return own


def test_the_launcher_uvx_put_on_this_process_path_is_no_crapkit_on_path(tmp_path,
                                                                         monkeypatch):
    """`uvx crapkit doctor --plugin-root` found its own cached launcher on the
    PATH uvx built for it, and passed with exit 0 on a machine whose shell had
    no crapkit. The hook starts from the PATH Claude Code hands it, which uvx
    never touched, so every edit fired a command that could not start."""
    monkeypatch.setenv("PATH", str(_uvx_process(tmp_path, monkeypatch)))

    assert RESOLVE.__wrapped__() is None


def test_under_uvx_the_crapkit_installed_beyond_the_cache_answers(tmp_path, monkeypatch):
    own = _uvx_process(tmp_path, monkeypatch)
    _crapkit_shim(tmp_path / "tools", "9.9.9")
    monkeypatch.setenv("PATH", os.pathsep.join([str(own), str(tmp_path / "tools")]))

    executable, version = RESOLVE.__wrapped__()

    assert Path(executable).parent == tmp_path / "tools", executable
    assert version == "9.9.9", version


def test_an_executable_that_cannot_run_has_no_observed_version(tmp_path):
    assert admin._probed_cli_version(str(tmp_path / "no-such-executable")) is None


def _failing_shim(directory: Path, says: str) -> str:
    """A `crapkit` on PATH that starts, prints, and exits nonzero — a stale shim,
    a broken entry point, an argparse usage dump."""
    directory.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        shim = directory / "crapkit.bat"
        shim.write_text(f"@echo {says}\n@exit /b 2\n", encoding="utf-8")
        return str(shim)
    shim = directory / "crapkit"
    shim.write_text(f'#!/bin/sh\necho "{says}"\nexit 2\n', encoding="utf-8")
    shim.chmod(0o755)
    return str(shim)


def test_an_executable_that_errors_is_not_read_for_a_version(tmp_path):
    """The last word of a traceback or a usage line is not a version number, and
    the gap line printed it as one: the reader was told the CLI reports a version
    nothing on the machine reports."""
    shim = _failing_shim(tmp_path / "bin", "usage: crapkit [-h] COMMAND")

    assert admin._probed_cli_version(shim) is None


def test_a_zero_exit_is_still_read_for_its_version(tmp_path):
    """The guard must not swallow the answer it exists to protect."""
    _crapkit_shim(tmp_path / "ok", "9.9.9")
    name = "crapkit.bat" if os.name == "nt" else "crapkit"

    assert admin._probed_cli_version(str(tmp_path / "ok" / name)) == "9.9.9"


# --- installed_plugins.json in every shape it arrives in -----------------------
#
# Claude Code writes V2, a list of installs per plugin id. An older Claude Code
# wrote V1, one object per id, and a newer one converts it only when it loads
# the file, so a config directory it has not loaded since still holds V1. Only
# the top level was type-checked, and V1 or a hand edit ended the command meant
# to diagnose the plugin in a traceback. A record naming a string installPath
# is honoured; any other entry records nothing and the cache scan decides.

def _records(recorded: str) -> dict:
    v2 = {"plugins": {"crapkit@crapkit": [{"installPath": recorded, "version": CLI}]}}
    return {
        "v2-list-of-installs": (v2, "recorded"),
        "v1-object-per-plugin": ({"version": 1, "plugins": {"crapkit@crapkit": {
            "installPath": recorded, "version": CLI}}}, "recorded"),
        "v1-object-without-installPath": ({"version": 1, "plugins": {"crapkit@crapkit": {
            "version": CLI}}}, "cache"),
        "plugins-null": ({"plugins": None}, "cache"),
        "plugins-a-list": ({"plugins": []}, "cache"),
        "plugins-absent": ({}, "cache"),
        "installs-null": ({"plugins": {"crapkit@crapkit": None}}, "cache"),
        "installs-empty-list": ({"plugins": {"crapkit@crapkit": []}}, "cache"),
        "install-entry-null": ({"plugins": {"crapkit@crapkit": [None]}}, "cache"),
        "install-entry-a-string": ({"plugins": {"crapkit@crapkit": [recorded]}}, "cache"),
        "installPath-null": ({"plugins": {"crapkit@crapkit": [{"installPath": None}]}}, "cache"),
        "installPath-a-number": ({"plugins": {"crapkit@crapkit": [{"installPath": 5}]}}, "cache"),
        "another-plugins-entry-malformed": ({"plugins": {"other@vendor": None, **v2["plugins"]}},
                                            "recorded"),
        "top-level-list": ([], "cache"),
        "not-json": ("{not json", "cache"),
        "empty-file": ("", "cache"),
        # Claude Code parses the file with Node's JSON.parse, which refuses a
        # byte-order mark, so it cannot follow the record either.
        "utf8-bom-before-v2": ("﻿" + json.dumps(v2), "cache"),
    }


@pytest.mark.parametrize("shape", list(_records("")))
def test_no_path_reads_every_shape_of_the_installer_s_record(tmp_path, capsys, monkeypatch, shape):
    """The config directory and the recorded install both sit under non-ASCII
    names, so every shape also runs the non-ASCII case. The recorded install is
    this CLI's version and the cached one is older, so the first line says which
    of the two the record led to."""
    config = tmp_path / "config-é"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    recorded = plugin(tmp_path / "elsewhere-ü" / "crapkit-plugin")
    cached = plugin(config / "plugins" / "cache" / "crapkit" / "crapkit" / "0.0.1", version="0.0.1")
    payload, expected = _records(str(recorded))[shape]
    _write(config / "plugins" / "installed_plugins.json", payload)

    code = main(["doctor", "--plugin-root"])
    out = capsys.readouterr()

    checked = recorded if expected == "recorded" else cached
    assert out.err == ""
    assert out.out.splitlines()[0] == f"crapkit doctor: checking {checked}"
    assert code == (0 if checked == recorded else 1)


# --- a manifest that parses and names no usable version -------------------------

# The repair doctor names for a plugin Claude Code installed at user scope.
CLAUDE_REINSTALL = ("reinstall it with `claude plugin uninstall crapkit@crapkit --scope user`, then "
                    "`claude plugin install crapkit@crapkit --scope user`, and restart Claude Code's "
                    "sessions")
#
# A plugin.json whose version is null, absent, a number or a list read as a
# missing plugin.json, or, where installs were ranked by version, ended the
# command in a TypeError.

@pytest.mark.parametrize("version", [None, 0.8, ["0", "8"], "absent"],
                         ids=["version-null", "version-a-number", "version-a-list", "version-absent"])
def test_a_manifest_with_no_version_string_says_so(tmp_path, capsys, version):
    root = plugin(tmp_path / "p")
    manifest = {"name": "crapkit"} if version == "absent" else {"name": "crapkit", "version": version}
    _write(root / ".claude-plugin" / "plugin.json", manifest)

    code, lines, err = check(root, capsys)

    assert (code, err) == (1, "")
    assert lines == [f"crapkit doctor: the plugin at {root} has a .claude-plugin/plugin.json with no "
                     f"version string, so it has no version to compare; {CLAUDE_REINSTALL}."], lines


@pytest.mark.parametrize("manifest", ["{not json", "[]", "\"crapkit\""],
                         ids=["not-json", "top-level-list", "top-level-string"])
def test_a_manifest_that_is_not_an_object_names_the_file_it_found(tmp_path, capsys, manifest):
    """`doctor` reports; it does not raise. A half-written plugin.json in a
    plugin cache must not end this command in a traceback, and must not read
    as a missing file either, since the file is there to repair."""
    root = plugin(tmp_path / "p")
    _write(root / ".claude-plugin" / "plugin.json", manifest)

    code, lines, err = check(root, capsys)

    assert (code, err) == (1, "")
    assert lines == [f"crapkit doctor: the plugin at {root} has a .claude-plugin/plugin.json that is "
                     f"not a JSON object, so it has no version to compare; {CLAUDE_REINSTALL}."], lines


def test_a_manifest_whose_name_is_null_is_still_checked_by_version(tmp_path, capsys):
    root = plugin(tmp_path / "p")
    _write(root / ".claude-plugin" / "plugin.json", {"name": None, "version": CLI})

    assert check(root, capsys) == (0, [], "")


@pytest.mark.parametrize("version", [0.9, ["0", "9"], None], ids=["a-number", "a-list", "null"])
def test_ranking_installs_passes_over_a_version_that_is_not_a_string(tmp_path, capsys, version):
    cache = tmp_path / "cache" / "crapkit" / "crapkit"
    good = plugin(cache / CLI)
    odd = plugin(cache / "odd")
    _write(odd / ".claude-plugin" / "plugin.json", {"name": "crapkit", "version": version})

    code, lines, err = check(tmp_path / "cache", capsys)

    assert (code, err) == (0, "")
    assert lines == [f"crapkit doctor: checking {good}"], lines


# --- the repair the gap line names ------------------------------------------------
#
# One fixed line named `claude plugin install crapkit@crapkit` and `pip install -U
# crapkit` for every gap. Over an older install the first prints "already
# installed" and moves nothing; the second reaches no uv tool or pipx install; and
# a plugin Codex installed got two commands a Codex-only machine does not have.

def _gap(tmp_path: Path, capsys, *, version: str, under: str = "p") -> str:
    code, lines, err = check(plugin(tmp_path / under, version=version), capsys)
    assert (code, err, len(lines)) == (1, "", 1), lines
    return lines[0]


def _head(where: Path, version: str) -> str:
    return (f"crapkit doctor: the plugin at {where} is version {version}, and the crapkit its "
            f"hooks spawn ({ON_PATH}) is {CLI}.")


def test_a_claude_code_plugin_behind_the_cli_names_the_update_lines(tmp_path, capsys):
    line = _gap(tmp_path, capsys, version="0.0.1")

    assert line == (_head(tmp_path / "p", "0.0.1") + " The plugin is behind; update it with "
                    "`claude plugin marketplace update crapkit`, then `claude plugin update "
                    "crapkit@crapkit --scope user`, and restart Claude Code's sessions.")


def test_a_cli_behind_the_plugin_names_the_upgrade_for_the_installer_that_owns_it(tmp_path, capsys,
                                                                                   monkeypatch):
    launcher = tmp_path / "share" / "uv" / "tools" / "crapkit" / "bin" / "crapkit"
    launcher.parent.mkdir(parents=True)
    launcher.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setattr(admin, "_spawned_cli", lambda: (str(launcher), CLI))

    code, lines, _ = check(plugin(tmp_path / "p", version="99.0.0"), capsys)

    assert code == 1
    assert lines == [f"crapkit doctor: the plugin at {tmp_path / 'p'} is version 99.0.0, and the "
                     f"crapkit its hooks spawn ({launcher}) is {CLI}. The CLI is behind; upgrade "
                     "it with `uv tool upgrade crapkit`."], lines


CODEX_CACHE = Path(".codex") / "plugins" / "cache" / "crapkit" / "crapkit"


def test_a_codex_plugin_behind_the_cli_names_codex_s_refresh_and_no_claude_command(tmp_path, capsys):
    line = _gap(tmp_path, capsys, version="0.0.1", under=str(CODEX_CACHE / "0.0.1"))

    assert line == (_head(tmp_path / CODEX_CACHE / "0.0.1", "0.0.1") + " The plugin is behind; "
                    "update it with `codex plugin marketplace remove crapkit`, then `codex plugin "
                    "marketplace add https://github.com/JeanFrancoisGagne/crapkit.git --ref "
                    f"v{CLI} --sparse .claude-plugin --sparse plugin`, then `codex plugin add "
                    "crapkit@crapkit`, and start a new Codex task.")


def test_a_codex_plugin_behind_with_protocol_1_omits_claude_protocol_2_note(tmp_path, capsys):
    """A 0.7.6 Codex cache still carries hooks/hooks.json with `--protocol 1`,
    but Codex runs `.codex-plugin/plugin.json`'s hooks; doctor must emit only
    the Codex version-gap line and no `--protocol 2` deprecation note."""
    import re

    root = plugin(tmp_path / CODEX_CACHE / "0.7.6", version="0.7.6", protocol="1")
    code, lines, err = check(root, capsys)

    assert (code, err) == (1, "")
    assert len(lines) == 1, lines
    assert "--protocol 2" not in lines[0], lines[0]
    repairs = re.findall(r"`([^`]+)`", lines[0].split("The plugin is behind; update it", 1)[-1])
    assert repairs and all(command.startswith("codex ") for command in repairs), repairs


def test_the_codex_refresh_adds_the_marketplace_the_way_the_readme_does(tmp_path, capsys):
    """A Codex marketplace added at a release tag stays at it, so `codex plugin
    marketplace upgrade` moves nothing; the refresh adds it again at the CLI's
    tag with the README's own line."""
    codex_add = "codex plugin marketplace add https://github.com/JeanFrancoisGagne/crapkit.git"
    line = _gap(tmp_path, capsys, version="0.0.1", under=str(CODEX_CACHE / "0.0.1"))
    readme_line = f"{codex_add} --ref v{CLI} --sparse .claude-plugin --sparse plugin"

    assert f"`{readme_line}`" in line, line
    assert "marketplace upgrade" not in line, line


def test_a_codex_plugin_ahead_of_the_cli_names_no_claude_command(tmp_path, capsys):
    line = _gap(tmp_path, capsys, version="99.0.0", under=str(CODEX_CACHE / "99.0.0"))

    assert "claude" not in line
    assert line.endswith("The CLI is behind; upgrade it with `python -P -m pip install --upgrade crapkit`.")


def test_a_plugin_under_codex_home_is_codex_s_wherever_that_is(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "agents"))

    line = _gap(tmp_path, capsys, version="0.0.1", under="agents/plugins/cache/crapkit/crapkit/0.0.1")

    assert "`codex plugin marketplace remove crapkit`" in line and "`claude " not in line


@pytest.mark.parametrize("version", ["0.9.0.dev3", "0.8.1+local", "1.0.0rc1"])
def test_versions_that_do_not_order_plainly_name_both_repairs(tmp_path, capsys, version):
    line = _gap(tmp_path, capsys, version=version)

    assert line == (_head(tmp_path / "p", version) + " Update whichever is behind: the plugin "
                    "with `claude plugin marketplace update crapkit`, then `claude plugin update "
                    "crapkit@crapkit --scope user`; the CLI with `python -P -m pip install --upgrade "
                    "crapkit`.")


# --- what --help promises ------------------------------------------------------------------

def _doctor_help(capsys) -> str:
    with pytest.raises(SystemExit):
        main(["doctor", "--help"])
    return " ".join(capsys.readouterr().out.split())


def test_the_help_says_where_a_bare_plugin_root_looks_and_what_it_names(capsys):
    """The help said "the newest crapkit install in Claude Code's plugin cache"
    after doctor learned to check a local directory marketplace in place and to
    fall back to Codex's cache, and it named no repairs."""
    text = _doctor_help(capsys)

    assert "check an installed crapkit plugin, Claude Code's or Codex's," in text
    assert ("with no PATH, every install Claude Code recorded, one per scope and version (a "
            "local directory marketplace is checked in that directory, where Claude Code loads "
            "it), else the newest in Claude Code's plugin cache, else the newest in Codex's") in text
    assert "each line names the command that closes it" in text


def test_the_help_says_what_an_agreeing_check_prints(tmp_path, capsys):
    """The help said "silent when they agree", and a root doctor found under
    the PATH given, rather than the root itself, printed `crapkit doctor:
    checking ROOT` on agreement."""
    cache = tmp_path / "cache" / "crapkit" / "crapkit"
    plugin(cache / CLI)

    code, lines, _ = check(tmp_path / "cache", capsys)
    text = _doctor_help(capsys)

    assert (code, lines) == (0, [f"crapkit doctor: checking {cache / CLI}"])
    assert "silent when they agree" not in text
    assert ("exit 0 when they agree, after naming a root it found under PATH rather than the "
            "root PATH named") in text


# --- protocol 2, protocol 1 sunset, and duplicate settings entries ------------

def test_protocol_2_plugin_over_protocol_1_only_cli_names_both():
    (line,) = _lines(protocols=("2",), supported=frozenset({"1"}))

    assert "hook protocol 2" in line and "answers 1" in line, line
    assert "The CLI is behind" in line, line


def test_protocol_1_plugin_over_090_cli_prints_kept_one_release_line(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.chdir(tmp_path)

    code, lines, err = check(plugin(tmp_path / "p", protocol="1"), capsys)

    assert (code, err) == (0, "")
    assert len(lines) == 1, lines
    assert "protocol 1" in lines[0] and "kept for one minor release" in lines[0], lines[0]
    assert "--protocol 2" in lines[0], lines[0]


def test_protocol_2_plugin_over_090_cli_prints_nothing(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.chdir(tmp_path)

    code, lines, err = check(plugin(tmp_path / "p", protocol="2"), capsys)

    assert (code, lines, err) == (0, [], "")


def test_hand_registered_overlapping_settings_hook_is_named_as_duplicate(tmp_path, capsys, monkeypatch):
    config = tmp_path / "claude"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    monkeypatch.chdir(tmp_path)
    settings = config / "settings.json"
    _write(settings, {
        "hooks": {
            "PostToolUse": [
                {"matcher": "Edit", "hooks": [{"type": "command", "command": "crapkit claude-hook --protocol 1"}]},
                {"matcher": "NotebookEdit", "hooks": [{"type": "command", "command": "crapkit claude-hook --protocol 2"}]},
            ]
        }
    })

    code, lines, err = check(plugin(tmp_path / "p", protocol="2"), capsys)

    assert (code, err) == (1, "")
    assert len(lines) == 1, lines
    assert str(settings) in lines[0] and "duplicate" in lines[0] and "Edit" in lines[0], lines[0]
    assert "NotebookEdit" not in lines[0], lines[0]


def test_hand_registered_bash_snippet_from_08x_readme_is_named_as_duplicate(tmp_path, capsys, monkeypatch):
    """The 0.8.x README's hand-registered Bash snippet now overlaps the shipped
    plugin's Edit|Write|Bash matcher, so `doctor --plugin-root` flags it."""
    config = tmp_path / "claude"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    monkeypatch.chdir(tmp_path)
    settings = config / "settings.json"
    _write(settings, {
        "hooks": {
            "PostToolUse": [
                {
                    "matcher": "Bash",
                    "hooks": [{"type": "command", "command": "crapkit claude-hook --protocol 1", "timeout": 20}],
                }
            ]
        }
    })

    code, lines, err = check(REPO_PLUGIN, capsys)

    assert (code, err) == (1, "")
    assert len(lines) == 1, lines
    assert str(settings) in lines[0] and "duplicate" in lines[0] and "(Bash)" in lines[0], lines[0]
    assert "Edit|Write|Bash" in lines[0], lines[0]


def test_hand_registered_project_settings_overlapping_hook_is_named_as_duplicate(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    project = tmp_path / "proj"
    project.mkdir()
    monkeypatch.chdir(project)
    settings = project / ".claude" / "settings.local.json"
    _write(settings, {
        "hooks": {
            "PostToolUse": [
                {"matcher": "Write", "hooks": [{"type": "command", "command": "crapkit claude-hook --protocol 2"}]},
            ]
        }
    })

    code, lines, err = check(plugin(tmp_path / "p", protocol="2"), capsys)

    assert (code, err) == (1, "")
    assert len(lines) == 1, lines
    assert str(settings) in lines[0] and "duplicate" in lines[0] and "Write" in lines[0], lines[0]


def test_wildcard_settings_matcher_counts_as_duplicate_and_bad_entries_do_not_crash(
        tmp_path, capsys, monkeypatch):
    config = tmp_path / "claude"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    monkeypatch.chdir(tmp_path)
    settings = config / "settings.json"
    _write(settings, {
        "hooks": {
            "PostToolUse": [
                {"matcher": "Edit", "hooks": [{"type": "command", "command": '"unterminated'}]},
                {"matcher": "[unclosed", "hooks": [{"type": "command", "command": "crapkit claude-hook --protocol 2"}]},
                {"matcher": "*", "hooks": [{"type": "command", "command": "crapkit claude-hook --protocol 2"}]},
            ]
        }
    })

    code, lines, err = check(plugin(tmp_path / "p", protocol="2"), capsys)

    assert (code, err) == (1, "")
    assert len(lines) == 1, lines
    assert str(settings) in lines[0] and "duplicate" in lines[0] and "(*)" in lines[0], lines[0]


def test_non_numeric_supported_protocol_names_both_repairs():
    (line,) = _lines(protocols=("2",), supported="beta")

    assert "Update whichever is behind" in line, line


# --- Codex manifest checks beside the Claude manifest -------------------------


def _codex_hooks(command: str = "crapkit codex-hook") -> dict:
    return {
        "hooks": {
            "PostToolUse": [
                {"matcher": "apply_patch", "hooks": [{"type": "command", "command": command, "timeout": 20}]},
                {"matcher": "Bash", "hooks": [{"type": "command", "command": command, "timeout": 20}]},
            ]
        }
    }


def test_doctor_names_a_codex_manifest_version_gap_even_when_claude_manifest_agrees(tmp_path, capsys):
    root = plugin(tmp_path / CODEX_CACHE / CLI, version=CLI)
    _write(root / ".codex-plugin" / "plugin.json",
           {"name": "crapkit", "version": "0.1.0", "hooks": _codex_hooks()})

    code, lines, err = check(root, capsys)

    assert (code, err) == (1, "")
    assert len(lines) == 1, lines
    assert "0.1.0" in lines[0] and CLI in lines[0], lines[0]
    assert "`codex plugin marketplace remove crapkit`" in lines[0], lines[0]


def test_doctor_checks_a_codex_only_plugin_root_and_names_version_or_protocol_gaps(tmp_path, capsys):
    ok_root = tmp_path / CODEX_CACHE / CLI
    _write(ok_root / ".codex-plugin" / "plugin.json",
           {"name": "crapkit", "version": CLI, "hooks": _codex_hooks()})

    assert check(ok_root, capsys) == (0, [], "")

    bad_proto = tmp_path / CODEX_CACHE / "bad-proto"
    _write(bad_proto / ".codex-plugin" / "plugin.json",
           {"name": "crapkit", "version": CLI, "hooks": _codex_hooks("crapkit codex-hook --protocol 99")})
    code, lines, err = check(bad_proto, capsys)

    assert (code, err) == (1, "")
    assert len(lines) == 1 and "99" in lines[0], lines

    bad_hooks = tmp_path / CODEX_CACHE / "bad-hooks"
    _write(bad_hooks / ".codex-plugin" / "plugin.json",
           {"name": "crapkit", "version": CLI, "hooks": "not-an-object"})
    code, lines, err = check(bad_hooks, capsys)

    assert (code, err) == (1, "")
    assert len(lines) == 1 and ".codex-plugin/plugin.json" in lines[0], lines

    bad_inner = tmp_path / CODEX_CACHE / "bad-inner"
    _write(bad_inner / ".codex-plugin" / "plugin.json",
           {"name": "crapkit", "version": CLI, "hooks": {"hooks": []}})
    code, lines, err = check(bad_inner, capsys)

    assert (code, err) == (1, "")
    assert len(lines) == 1 and ".codex-plugin/plugin.json" in lines[0], lines

    no_hooks_key = tmp_path / CODEX_CACHE / "no-hooks-key"
    _write(no_hooks_key / ".codex-plugin" / "plugin.json", {"name": "crapkit", "version": CLI})
    assert check(no_hooks_key, capsys) == (0, [], "")

    no_ver = tmp_path / CODEX_CACHE / "no-ver"
    _write(no_ver / ".codex-plugin" / "plugin.json", {"name": "crapkit", "hooks": _codex_hooks()})
    code, lines, err = check(no_ver, capsys)

    assert (code, err) == (1, "")
    assert len(lines) == 1 and ".codex-plugin/plugin.json" in lines[0], lines


def test_no_path_finds_a_codex_only_install_under_codex_home(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    root = tmp_path / "codex" / "plugins" / "cache" / "crapkit" / "crapkit" / CLI
    _write(root / ".codex-plugin" / "plugin.json",
           {"name": "crapkit", "version": CLI, "hooks": _codex_hooks()})

    code = main(["doctor", "--plugin-root"])
    out = capsys.readouterr()

    assert (code, out.err) == (0, "")
    assert out.out.splitlines() == [f"crapkit doctor: checking {root}"], out.out


