"""pi (oh-my-pi) host adapter deploy cells, fresh and upgrade, in the core image.

Uses `hosts.prepare(box, "omp", ...)` on the core image:
- lin-pi-adapter-fresh: installs the candidate CLI, copies `crapkit.ts` from
  the installed wheel's `crapkit/_plugin/pi/crapkit.ts` into omp's user
  extensions directory (`$PI_CODING_AGENT_DIR/extensions/crapkit.ts`), and
  proves a breach edit delivers the step packet as a steer message, a turn that
  changed nothing sends nothing, and a directory with no `crapkit.toml` sends
  nothing with zero `git` spawns.
- lin-pi-adapter-upgrade: prepares N-1 CLI and N-1 oh-my-pi MCP config through
  `hosts.prepare(box, "omp", "upgrade")`, upgrades crapkit to the candidate,
  installs `crapkit.ts` from the upgraded wheel, and proves the same breach,
  unchanged-turn, and no-config/no-git invariants while keeping `mcp.json`.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from kit import gitmirror, hosts, profiles, state, wheels
from kit.cells import cell

PACKET = "protocol-2-step-13"
PIP = "pip in the active environment"
USE_CASES = "pi host adapter, fresh and upgrade"

TOML = '[crapkit]\ntarget = 6\n\n[[scope]]\nname = "calc"\npaths = ["calc"]\nlanguages = ["python"]\n'
CLEAN = "def ok(n):\n    return n + 1\n"
BREACH = ("def sprawl(n):\n"
          + "".join(f"    if n == {i}:\n        n += {i}\n" for i in range(1, 8))
          + "    return n\n")

_DRIVER = r"""
import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";
import { execFile } from "node:child_process";

const spec = JSON.parse(readFileSync(0, "utf8"));
const mod = await import(pathToFileURL(spec.extensionPath).href);
const factory = typeof mod.default === "function" ? mod.default : mod;

const handlers = new Map();
const sent = [];
const logs = [];

const pi = {
  on(event, handler) {
    const list = handlers.get(event) ?? [];
    list.push(handler);
    handlers.set(event, list);
  },
  sendMessage(message, options) {
    sent.push({ message, options });
  },
  exec(command, args, options = {}) {
    return new Promise((resolve, reject) => {
      execFile(command, args, { cwd: options.cwd, timeout: options.timeout }, (err, stdout, stderr) => {
        if (err && err.code === "ENOENT") {
          reject(err);
          return;
        }
        const code = err ? (typeof err.code === "number" ? err.code : 1) : 0;
        resolve({ stdout: String(stdout ?? ""), stderr: String(stderr ?? ""), code, killed: Boolean(err?.killed) });
      });
    });
  },
  logger: {
    info: (m) => logs.push({ level: "info", message: String(m) }),
    warn: (m) => logs.push({ level: "warn", message: String(m) }),
    error: (m) => logs.push({ level: "error", message: String(m) }),
  },
};

await factory(pi);

const ctx = {
  cwd: spec.cwd,
  sessionManager: { getSessionId: () => spec.sessionId },
  hasUI: false,
  ui: { notify: () => {} },
};

for (let i = 0; i < spec.turns; i += 1) {
  for (const fn of handlers.get("turn_end") ?? []) {
    await fn({ type: "turn_end", turnIndex: i, toolResults: [] }, ctx);
  }
}

process.stdout.write(JSON.stringify({ sent, logs }));
"""


def _repo(box, name: str = "pi-repo", *, configured: bool = True) -> Path:
    repo = box.root / name
    (repo / "calc").mkdir(parents=True, exist_ok=True)
    files = {"calc/grade.py": CLEAN}
    if configured:
        files["crapkit.toml"] = TOML
        files[".gitignore"] = ".crapkit/\n"
    state.write(repo, files)
    box.run(["git", "init", "-q", "-b", "main"], cwd=repo, expect=0)
    profiles.commit(box, repo, "base")
    return repo


def _install_extension_from_wheel(box, candidate) -> Path:
    """Copy `crapkit/_plugin/pi/crapkit.ts` from the installed package into omp's extensions dir."""
    probe = box.run(
        ["python", "-c", "import importlib.resources as r; print(r.files('crapkit') / '_plugin' / 'pi' / 'crapkit.ts')"],
        cwd=box.root, expect=0,
    )
    packaged = Path(probe.stdout.strip())
    assert packaged.is_file(), f"installed wheel lacks pi adapter: {packaged}"
    assert packaged.read_bytes() == (candidate.staged / "plugin" / "pi" / "crapkit.ts").read_bytes()

    ext_dir = Path(box.env["PI_CODING_AGENT_DIR"]) / "extensions"
    ext_dir.mkdir(parents=True, exist_ok=True)
    target = ext_dir / "crapkit.ts"
    target.write_bytes(packaged.read_bytes())
    return target


def _run_extension(box, ext_path: Path, cwd: Path, *, session_id: str, turns: int = 1, env: dict | None = None) -> dict:
    spec = json.dumps({"extensionPath": str(ext_path), "cwd": str(cwd), "sessionId": session_id, "turns": turns})
    step = box.run([box.toolchain["node"], "--input-type=module", "-e", _DRIVER],
                   cwd=cwd, input=spec, env=env, expect=0)
    return json.loads(step.stdout)


def _assert_adapter_behavior(box, ext_path: Path, repo: Path, *, prefix: str) -> None:
    state.write(repo, {"calc/grade.py": BREACH})
    result = _run_extension(box, ext_path, repo, session_id=f"{prefix}-breach", turns=2)
    assert len(result["sent"]) == 1, result
    msg = result["sent"][0]
    assert msg["options"] == {"deliverAs": "steer"}
    assert "crapkit advisory: 1 function(s) over ceiling 6 in calc/grade.py" in msg["message"]["content"]
    assert "ccn 8" in msg["message"]["content"] and "sprawl(" in msg["message"]["content"]
    assert "packet:" in msg["message"]["content"]

    plain = _repo(box, name=f"{prefix}-plain", configured=False)
    state.write(plain, {"calc/grade.py": BREACH})
    canary_bin = box.root / f"{prefix}-no-git"
    canary_bin.mkdir(parents=True, exist_ok=True)
    marker = box.root / f"{prefix}-git-ran.txt"
    shim = canary_bin / "git"
    shim.write_text(f"#!/bin/sh\necho spawned > '{marker}'\nexit 99\n", encoding="utf-8")
    shim.chmod(0o755)
    env = {"PATH": f"{canary_bin}{os.pathsep}{box.env['PATH']}"}
    silent = _run_extension(box, ext_path, plain, session_id=f"{prefix}-plain", turns=1, env=env)
    assert silent["sent"] == [], silent
    assert not marker.exists(), "pi adapter spawned git in a directory with no crapkit.toml"


@cell("lin-pi-adapter-fresh", channel="wheel package data", harness="oh-my-pi",
      scenario="fresh: omp in core image with crapkit.ts delivers steer packet on breach, silent on unchanged and no-toml (zero git)",
      use_cases=USE_CASES, os="linux", image="core", cadence="push")
def test_pi_adapter_fresh(box, candidate, templates):
    host = hosts.prepare(box, "omp", "fresh")
    assert "18.3.0" in box.run([host.command, "--version"], expect=0).stdout
    profiles.session_crapkit(box, templates)
    ext_path = _install_extension_from_wheel(box, candidate)
    repo = _repo(box, "pi-fresh-repo")
    _assert_adapter_behavior(box, ext_path, repo, prefix="pi-fresh")


@cell("lin-pi-adapter-upgrade", channel="wheel package data", harness="oh-my-pi",
      scenario="upgrade: N-1 omp MCP install upgraded to candidate CLI + crapkit.ts delivers steer packet and keeps mcp.json",
      use_cases=USE_CASES, os="linux", image="core", cadence="push")
def test_pi_adapter_upgrade(box, candidate):
    mirror = gitmirror.make(box)
    repo = _repo(box, "pi-upgrade-repo")
    host = hosts.prepare(box, "omp", "upgrade", mirror=mirror, repo=repo)
    assert wheels.n_minus_1() in box.run(["crapkit", "--version"], expect=0).stdout
    assert host.config.is_file() and "crapkit" in host.config.read_text(encoding="utf-8")

    state.upgrade_to(box, box.root, candidate, state.upgrade_line(PIP))
    assert candidate.version in box.run(["crapkit", "--version"], expect=0).stdout
    ext_path = _install_extension_from_wheel(box, candidate)
    _assert_adapter_behavior(box, ext_path, repo, prefix="pi-upgrade")
    assert "crapkit" in host.config.read_text(encoding="utf-8")
