"""The four hosts an adapter cell drives, made ready in one call, fresh or
upgraded from the last release.

    mirror = gitmirror.make(box)
    host = hosts.prepare(box, "codex", "upgrade", mirror)
    box.run([host.command, "--version"], expect=0)

HOSTS are the pins.toml keys of Claude Code, Codex, the Cursor agent and
oh-my-pi, all four in the core image and in a native `toolchain.py --harness
core`. A state is one of two sandboxes inside that one image, so a crapkit
release rebuilds no image:

  fresh     the host's pinned CLI on PATH, its config as the sandbox wrote it
            (no crapkit in it), and no crapkit on PATH
  upgrade   crapkit N-1 (wheels.n_minus_1()) in a venv from the wheelhouse,
            first on PATH, and the host wired as N-1's own pages say, read
            from the mirror at N-1's tag:
              claude-code   README "The Claude Code plugin": marketplace add, install
              codex         README "Codex": marketplace add at the tag, plugin add
              cursor-agent  docs/harnesses.md "Cursor" in ~/.cursor/mcp.json,
                            then `cursor-agent mcp enable crapkit` in the repo
              omp           docs/harnesses.md "oh-my-pi" in ~/.omp/agent/mcp.json

Everything prepare writes lands under the sandbox's HOME or root. `repo` is
the repository an MCP config names after --repo (the sandbox root when unset).
Host.config is the host's file that names crapkit once it is wired.
"""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

from kit import docsnip, wheels, writers

HOSTS = ("claude-code", "codex", "cursor-agent", "omp")
STATES = ("fresh", "upgrade")
WINDOWS = os.name == "nt"
README = "README.md"
HARNESSES = "docs/harnesses.md"


@dataclass(frozen=True)
class Host:
    name: str
    state: str
    command: str
    config: Path


def _refuse(field: str, value: str, allowed: tuple[str, ...]) -> None:
    if value not in allowed:
        raise ValueError(f"hosts.prepare: {field} {value!r} is not one of {', '.join(allowed)}")


def command(name: str) -> str:
    """The command pins.toml gives the host."""
    pins = tomllib.loads((wheels.SRC / "tools" / "deploy" / "pins.toml").read_text(encoding="utf-8"))
    return pins["harness"][name]["command"]


def config_path(box, name: str) -> Path:
    """The file the host keeps crapkit's wiring in, under the sandbox HOME."""
    env = box.env
    return {"claude-code": Path(env["CLAUDE_CONFIG_DIR"]) / "settings.json",
            "codex": Path(env["CODEX_HOME"]) / "config.toml",
            "cursor-agent": box.home / ".cursor" / "mcp.json",
            "omp": Path(env["PI_CODING_AGENT_DIR"]) / "mcp.json"}[name]


def prepare(box, host: str, state: str, mirror=None, repo: Path | None = None) -> Host:
    """The host ready in `state`; see the module docstring for what each holds."""
    _refuse("host", host, HOSTS)
    _refuse("state", state, STATES)
    box.put_harnesses_on_path()
    ready = Host(host, state, command(host), config_path(box, host))
    _require(box, ready.command)
    if state == "fresh":
        _assert_fresh(box, ready)
    else:
        _upgrade(box, ready, mirror, Path(repo or box.root))
    return ready


def _require(box, program: str) -> None:
    if box.which(program) is None:
        raise AssertionError(f"hosts: no {program} on the sandbox PATH; {box.toolchain.source} lists harness_bin "
                             f"{box.toolchain.get('harness_bin', [])}, which the core image and a native "
                             "`python tools/deploy/toolchain.py --harness core` fill")


def _assert_fresh(box, host: Host) -> None:
    found = box.which("crapkit")
    wired = host.config.is_file() and "crapkit" in host.config.read_text(encoding="utf-8")
    if found or wired:
        raise AssertionError(f"hosts: a fresh {host.name} sandbox already holds crapkit: PATH {found}, "
                             f"config {host.config} names it: {wired}")


# --- the upgrade state ------------------------------------------------------------------

def _upgrade(box, host: Host, mirror, repo: Path) -> None:
    if mirror is None:
        raise ValueError("hosts.prepare: the upgrade state reads N-1's pages from the mirror; "
                         "pass gitmirror.make(box)")
    version = wheels.n_minus_1()
    install_cli(box, version)
    mirror.release_to(version)
    WIRES[host.name](box, host, old_page(box, mirror, version, PAGES[host.name]), repo)


def install_cli(box, version: str) -> Path:
    """crapkit `version` in a fresh venv from the wheelhouse, its scripts first on PATH."""
    venv = box.root / f"crapkit-{version}"
    box.run([box.toolchain.python("3.12"), "-m", "venv", str(venv)], expect=0)
    scripts = venv / ("Scripts" if WINDOWS else "bin")
    box.run([str(scripts / "python"), "-m", "pip", "install", "-q", f"crapkit=={version}"], expect=0)
    box.prepend_path(scripts)
    return scripts


def old_page(box, mirror, version: str, page: str) -> Path:
    """`page` as release `version` printed it, in a directory docsnip reads as its base."""
    base = box.root / f"pages-v{version}"
    (base / page).parent.mkdir(parents=True, exist_ok=True)
    (base / page).write_text(mirror.git("show", f"v{version}:{page}") + "\n", encoding="utf-8")
    return base


def _run_fence(box, base: Path, heading: str, holding: str, repo: Path) -> None:
    for line in docsnip.commands(docsnip.fence(README, heading, contains=holding, base=base)):
        box.script(line, cwd=repo, expect=0)


def _wire_claude_code(box, host: Host, base: Path, repo: Path) -> None:
    """Windows git writes the marketplace checkout past MAX_PATH from a sandbox HOME."""
    if WINDOWS:
        box.run(["git", "config", "--global", "core.longpaths", "true"], expect=0)
    _run_fence(box, base, "The Claude Code plugin", "claude plugin install", repo)


def _wire_codex(box, host: Host, base: Path, repo: Path) -> None:
    _run_fence(box, base, "Codex", "codex plugin marketplace add", repo)


def _write_config(host: Host, base: Path, heading: str, repo: Path) -> None:
    """The page's JSON block for `heading`, its repo filled in, merged into the host's config."""
    text = docsnip.fence(HARNESSES, heading, lang="json", base=base).text
    host.config.parent.mkdir(parents=True, exist_ok=True)
    host.config.write_text(writers.merged(host.config, writers.filled(text, repo)), encoding="utf-8", newline="\n")


def _wire_cursor(box, host: Host, base: Path, repo: Path) -> None:
    """The agent CLI loads a server only once `mcp enable` approves it for the repo."""
    _write_config(host, base, "Cursor", repo)
    box.run([host.command, "mcp", "enable", "crapkit"], cwd=repo, expect=0)


def _wire_omp(box, host: Host, base: Path, repo: Path) -> None:
    _write_config(host, base, "oh-my-pi", repo)


WIRES = {"claude-code": _wire_claude_code, "codex": _wire_codex, "cursor-agent": _wire_cursor, "omp": _wire_omp}
# The page of N-1 each host's wiring reads; docs/harnesses.md first shipped in 0.8.1.
PAGES = {"claude-code": README, "codex": README, "cursor-agent": HARNESSES, "omp": HARNESSES}
