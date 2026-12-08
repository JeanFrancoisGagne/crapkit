"""Unit tests for the pi host adapter (`plugin/pi/crapkit.ts`).

Runs the TypeScript extension under Node's built-in type stripping against a
stubbed oh-my-pi (`omp`) ExtensionAPI, verifying:
- Byte-for-byte parity with `crapkit.step.render_text` across every step golden
  and every step-coverage golden (advice, unjudged, silent, covered,
  step-coverage delivery states, and byte-cap truncation).
- Every field the extension reads from the step result is declared in
  `crapkit.agent_fields.PAYLOADS["step --json"]`.
- Delivery rule: holds the next model call in `context` up to 20 s,
  drops any answer that arrives after the next model call started or after the
  session left the tree (logged as dropped, never as delivered), and never logs
  delivered if `sendMessage` fails.
- Error handling: `crapkit` missing from PATH logs one line and continues;
  `crapkit step` exiting 3 logs the error line and sends nothing.
- Live subprocess seam: a repo with `crapkit.toml` delivers the steer packet on
  a breach edit and stays silent when unchanged; a repo with no `crapkit.toml`
  sends nothing and spawns zero `git` processes.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from crapkit import agent_fields, invocation, step
from hang_guard import HANG_SECONDS

ROOT = Path(__file__).resolve().parents[2]
EXTENSION = ROOT / "plugin" / "pi" / "crapkit.ts"
GOLDENS = ROOT / "tests" / "goldens" / "step"

_NODE_HARNESS = r"""
import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";
import { execFile } from "node:child_process";

const spec = JSON.parse(readFileSync(0, "utf8"));
const mod = await import(pathToFileURL(spec.extensionPath).href);
const factory = typeof mod.default === "function" ? mod.default : mod;

const handlers = new Map();
const sent = [];
const logs = [];
const execCalls = [];

function log(level, message) {
  logs.push({ level, message: String(message) });
}

function makeExec() {
  if (spec.mode === "real") {
    return (command, args, options = {}) => new Promise((resolve, reject) => {
      execCalls.push({ command, args, options: { cwd: options.cwd, timeout: options.timeout } });
      const cmd = command === "crapkit" && spec.crapkitCommand ? spec.crapkitCommand : command;
      const fullArgs = command === "crapkit" && spec.crapkitPrefixArgs
        ? [...spec.crapkitPrefixArgs, ...args]
        : args;
      execFile(
        cmd,
        fullArgs,
        {
          cwd: options.cwd,
          timeout: options.timeout,
          env: spec.env ? { ...process.env, ...spec.env } : process.env,
          windowsHide: true,
        },
        (err, stdout, stderr) => {
          if (err && err.code === "ENOENT") {
            reject(err);
            return;
          }
          const code = err ? (typeof err.code === "number" ? err.code : 1) : 0;
          resolve({ stdout: String(stdout ?? ""), stderr: String(stderr ?? ""), code, killed: Boolean(err?.killed) });
        },
      );
    });
  }
  const queue = [...(spec.execResponses || [])];
  return (command, args, options = {}) => {
    execCalls.push({ command, args, options: { cwd: options.cwd, timeout: options.timeout } });
    const next = queue.shift() || { stdout: "", stderr: "", code: 0, killed: false };
    if (next.defer) {
      return new Promise((resolve, reject) => {
        globalThis.__deferredExec.push({ resolve, reject, next });
      });
    }
    if (next.delayMs) {
      return new Promise((resolve, reject) => {
        setTimeout(() => {
          if (next.throwError) {
            const err = new Error(next.throwError.message);
            if (next.throwError.code) err.code = next.throwError.code;
            reject(err);
          } else {
            resolve({
              stdout: next.stdout ?? "",
              stderr: next.stderr ?? "",
              code: next.code ?? 0,
              killed: Boolean(next.killed),
            });
          }
        }, next.delayMs);
      });
    }
    if (next.throwError) {
      const err = new Error(next.throwError.message);
      if (next.throwError.code) err.code = next.throwError.code;
      return Promise.reject(err);
    }
    return Promise.resolve({
      stdout: next.stdout ?? "",
      stderr: next.stderr ?? "",
      code: next.code ?? 0,
      killed: Boolean(next.killed),
    });
  };
}

globalThis.__deferredExec = [];

const pi = {
  on(event, handler) {
    const list = handlers.get(event) ?? [];
    list.push(handler);
    handlers.set(event, list);
  },
  sendMessage(message, options) {
    if (spec.sendMessageThrows) {
      throw new Error(spec.sendMessageThrows);
    }
    sent.push({ message, options });
  },
  exec: makeExec(),
  logger: {
    info: (m) => log("info", m),
    warn: (m) => log("warn", m),
    error: (m) => log("error", m),
    debug: (m) => log("debug", m),
  },
};

await factory(pi);

async function emit(type, event, ctx) {
  const list = handlers.get(type) ?? [];
  let last;
  for (const fn of list) {
    last = await fn(event, ctx);
  }
  return last;
}

const baseCtx = {
  cwd: spec.cwd || process.cwd(),
  sessionManager: {
    getSessionId: () => spec.sessionId ?? "pi-session-1",
  },
  hasUI: false,
  ui: { notify: () => {} },
};

const timeline = [];
const background = [];

for (const action of spec.actions || []) {
  const ctx = {
    ...baseCtx,
    cwd: action.cwd || baseCtx.cwd,
    sessionManager: {
      getSessionId: () => (action.sessionId !== undefined ? action.sessionId : baseCtx.sessionManager.getSessionId()),
    },
  };
  if (action.kind === "emit") {
    const p = emit(action.type, action.event ?? { type: action.type }, ctx);
    if (action.fireAndForget) {
      background.push(p);
      await new Promise((r) => setTimeout(r, 10));
    } else {
      await p;
    }
    timeline.push(`emit:${action.type}`);
  } else if (action.kind === "resolve_deferred") {
    const item = globalThis.__deferredExec.shift();
    if (!item) throw new Error("no deferred exec to resolve");
    const next = item.next;
    item.resolve({
      stdout: next.stdout ?? "",
      stderr: next.stderr ?? "",
      code: next.code ?? 0,
      killed: Boolean(next.killed),
    });
    timeline.push("resolved_deferred");
  } else if (action.kind === "wait_background") {
    await Promise.all(background.splice(0));
    timeline.push("drained");
  }
}

await Promise.all(background);
process.stdout.write(JSON.stringify({ sent, logs, execCalls, timeline }));
"""


def _node_argv(script: str) -> list[str]:
    node = shutil.which("node")
    assert node is not None, "node is required to run plugin/pi/crapkit.ts unit tests"
    return [node, "--input-type=module", "-e", script]


def _run_extension(spec: dict[str, Any]) -> dict[str, Any]:
    assert EXTENSION.is_file(), f"missing pi extension at {EXTENSION}"
    payload = {**spec, "extensionPath": str(EXTENSION)}
    done = subprocess.run(
        _node_argv(_NODE_HARNESS),
        cwd=ROOT,
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        timeout=HANG_SECONDS,
    )
    assert done.returncode == 0, f"node harness failed (exit {done.returncode}):\n{done.stdout}\n{done.stderr}"
    return json.loads(done.stdout)


def _step_golden_pairs() -> list:
    pairs = []
    for json_path in sorted(GOLDENS.glob("*.json")):
        doc = json.loads(json_path.read_text(encoding="utf-8"))
        if "steps" in doc:
            for item in doc["steps"]:
                txt_path = GOLDENS / f"{json_path.stem}_{item['label']}.txt"
                pairs.append(pytest.param(item["expect"], txt_path, id=f"{json_path.stem}:{item['label']}"))
        else:
            txt_path = json_path.with_suffix(".txt")
            pairs.append(pytest.param(doc["expect"], txt_path, id=json_path.stem))
    sc_paths = sorted((GOLDENS / "step_coverage").glob("*.json"))
    assert sc_paths
    for json_path in sc_paths:
        doc = json.loads(json_path.read_text(encoding="utf-8"))
        expect = doc["expect"] if "expect" in doc else doc
        txt_path = json_path.with_suffix(".txt")
        pairs.append(pytest.param(expect, txt_path, id=f"step_coverage/{json_path.stem}"))
    assert pairs
    return pairs


# --- Interface tests: byte-for-byte parity with step.render_text -------------


@pytest.mark.parametrize(("expect_doc", "txt_path"), _step_golden_pairs())
def test_pi_extension_matches_step_golden_render_text_byte_for_byte(expect_doc, txt_path, monkeypatch):
    monkeypatch.setattr(invocation, "_self", lambda: "crapkit")
    expected_text = step.render_text(expect_doc)
    assert expected_text == txt_path.read_text(encoding="utf-8")

    result = _run_extension({
        "cwd": "/home/user/repo",
        "sessionId": "golden-session",
        "execResponses": [{"stdout": json.dumps(expect_doc), "stderr": "", "code": 0, "killed": False}],
        "actions": [
            {"kind": "emit", "type": "turn_end", "event": {"type": "turn_end", "turnIndex": 0, "toolResults": []}},
        ],
    })

    assert len(result["execCalls"]) == 1
    call = result["execCalls"][0]
    assert call["command"] == "crapkit"
    assert call["args"] == ["step", "--json", "--session", "golden-session"]
    assert call["options"]["cwd"] == "/home/user/repo"
    assert call["options"]["timeout"] == 20_000

    if expect_doc["outcome"] in ("advice", "unjudged") and expected_text:
        assert len(result["sent"]) == 1, result
        msg = result["sent"][0]
        assert msg["options"] == {"deliverAs": "steer"}
        assert msg["message"]["customType"] == "crapkit"
        assert msg["message"]["content"] == expected_text
        assert msg["message"]["display"] is True
        assert any("delivered" in entry["message"].lower() for entry in result["logs"])
        assert not any("dropped" in entry["message"].lower() for entry in result["logs"])
    else:
        assert result["sent"] == [], result


def test_pi_extension_matches_render_text_on_covered_and_truncated_packets(monkeypatch):
    monkeypatch.setattr(invocation, "_self", lambda: "crapkit")
    covered_doc = {
        "schema": 2, "status": "ok", "exit": 0, "event": "end", "session": "s-cov",
        "step": 1, "outcome": "advice", "coverage_source": "last_run", "store": None, "cap_bytes": 2000,
        "roots": [{
            "root": "/home/user/repo",
            "files": [{"path": "calc/grade.py", "scope": "calc", "ceiling": 6, "state": "judged", "reason": None}],
            "functions": [
                {
                    "path": "calc/grade.py", "line": 4, "handle": "classify( n )", "ccn": 10,
                    "crap": 22.5, "cov": 0.5, "crap_bounds": None, "finding": "over_ceiling",
                    "mark": None, "base_ccn": None, "carried_from": None, "mark_ambiguity": None,
                    "history": {"status": "new", "was": None},
                },
                {
                    "path": "calc/grade.py", "line": 40, "handle": "fresh( n )", "ccn": 8,
                    "crap": None, "cov": None, "crap_bounds": {"low": 8.0, "high": 72.0}, "finding": "over_ceiling",
                    "mark": None, "base_ccn": None, "carried_from": None, "mark_ambiguity": None,
                    "history": {"status": "new", "was": None},
                },
            ],
        }],
    }
    truncated_fns = [
        {
            "path": f"calc/mod_{i:02d}.py", "line": i + 1, "handle": f"very_long_handler_name_{i:02d}( a , b )",
            "ccn": 10 + i, "crap": None, "cov": None,
            "crap_bounds": {"low": float(10 + i), "high": float((10 + i) ** 2 + (10 + i))},
            "finding": "over_ceiling", "mark": None, "base_ccn": None, "carried_from": None,
            "mark_ambiguity": None, "history": {"status": "new", "was": None},
        }
        for i in range(40)
    ]
    truncated_doc = {
        "schema": 2, "status": "ok", "exit": 0, "event": "end", "session": "s-trunc",
        "step": 1, "outcome": "advice", "coverage_source": "none", "store": "needs-migration", "cap_bytes": 2000,
        "roots": [{
            "root": "/home/user/repo",
            "files": [{"path": fn["path"], "scope": "calc", "ceiling": 6, "state": "judged", "reason": None}
                      for fn in truncated_fns],
            "functions": truncated_fns,
        }],
    }
    for doc in (covered_doc, truncated_doc):
        expected = step.render_text(doc)
        res = _run_extension({
            "cwd": "/home/user/repo",
            "sessionId": doc["session"],
            "execResponses": [{"stdout": json.dumps(doc), "stderr": "", "code": 0, "killed": False}],
            "actions": [
                {"kind": "emit", "type": "turn_end", "event": {"type": "turn_end", "turnIndex": 0, "toolResults": []}},
            ],
        })
        assert len(res["sent"]) == 1
        assert res["sent"][0]["message"]["content"] == expected


def test_pi_extension_matches_render_text_on_step_coverage_edge_cases(monkeypatch):
    monkeypatch.setattr(invocation, "_self", lambda: "crapkit")
    partial_step_doc = {
        "schema": 2, "status": "ok", "exit": 0, "event": "end", "session": "s-sc-partial",
        "step": 1, "outcome": "advice", "coverage_source": "step", "store": None, "cap_bytes": 2000,
        "step_answer": {"state": "fresh"},
        "commands": {"step_coverage": "crapkit step-coverage"},
        "roots": [{
            "root": "/home/user/repo",
            "files": [{"path": "calc/grade.py", "scope": "calc", "ceiling": 6, "state": "judged", "reason": None}],
            "functions": [
                {
                    "path": "calc/grade.py", "line": 4, "handle": "unloaded_only( n )", "ccn": 8,
                    "crap": 72.0, "cov": 0.0, "crap_bounds": None, "finding": "over_ceiling",
                    "mark": None, "base_ccn": None, "carried_from": None, "mark_ambiguity": None,
                    "history": {"status": "new", "was": None},
                    "loaded": False, "uncovered_changed_lines": [],
                },
                {
                    "path": "calc/grade.py", "line": 40, "handle": "absent_from_step( n )", "ccn": 8,
                    "crap": None, "cov": None, "crap_bounds": {"low": 8.0, "high": 72.0}, "finding": "over_ceiling",
                    "mark": None, "base_ccn": None, "carried_from": None, "mark_ambiguity": None,
                    "history": {"status": "new", "was": None},
                },
            ],
        }],
    }
    moved_many_doc = {
        "schema": 2, "status": "ok", "exit": 0, "event": "end", "session": "s-sc-moved",
        "step": 1, "outcome": "advice", "coverage_source": "none", "store": None, "cap_bytes": 2000,
        "step_answer": {"state": "moved", "moved_files": ["a.py", "b.py", "c.py", "d.py", "e.py"]},
        "commands": {"step_coverage": "uvx crapkit step-coverage"},
        "roots": [{
            "root": "/home/user/repo",
            "files": [{"path": "a.py", "scope": "calc", "ceiling": 6, "state": "judged", "reason": None}],
            "functions": [{
                "path": "a.py", "line": 1, "handle": "sprawl( n )", "ccn": 8,
                "crap": None, "cov": None, "crap_bounds": {"low": 8.0, "high": 72.0}, "finding": "over_ceiling",
                "mark": None, "base_ccn": None, "carried_from": None, "mark_ambiguity": None,
                "history": {"status": "new", "was": None},
            }],
        }],
    }
    long_err_doc = {
        **moved_many_doc,
        "session": "s-sc-longerr",
        "step_answer": {"state": "unknown", "git_error": "fatal: " + ("x" * 200)},
    }
    for doc in (partial_step_doc, moved_many_doc, long_err_doc):
        expected = step.render_text(doc)
        res = _run_extension({
            "cwd": "/home/user/repo",
            "sessionId": doc["session"],
            "execResponses": [{"stdout": json.dumps(doc), "stderr": "", "code": 0, "killed": False}],
            "actions": [
                {"kind": "emit", "type": "turn_end", "event": {"type": "turn_end", "turnIndex": 0, "toolResults": []}},
            ],
        })
        assert len(res["sent"]) == 1
        assert res["sent"][0]["message"]["content"] == expected


def test_pi_extension_matches_render_text_when_omitted_files_is_positive(monkeypatch):
    monkeypatch.setattr(invocation, "_self", lambda: "crapkit")
    advice_omitted = {
        "schema": 2, "status": "ok", "exit": 0, "event": "end", "session": "s-omit-adv",
        "step": 1, "outcome": "advice", "coverage_source": "none", "store": None, "cap_bytes": 2000,
        "omitted_files": 5,
        "roots": [{
            "root": "/home/user/repo",
            "files": [{"path": "calc/grade.py", "scope": "calc", "ceiling": 6, "state": "judged", "reason": None}],
            "functions": [{
                "path": "calc/grade.py", "line": 1, "handle": "sprawl( n )", "ccn": 8,
                "crap": None, "cov": None, "crap_bounds": {"low": 8.0, "high": 72.0}, "finding": "over_ceiling",
                "mark": None, "base_ccn": None, "carried_from": None, "mark_ambiguity": None,
                "history": {"status": "new", "was": None},
            }],
        }],
    }
    unjudged_omitted = {
        "schema": 2, "status": "ok", "exit": 0, "event": "end", "session": "s-omit-unj",
        "step": None, "outcome": "unjudged", "coverage_source": "none", "store": None, "cap_bytes": 2000,
        "omitted_files": 7,
        "roots": [{
            "root": "/home/user/repo",
            "files": [{"path": "calc/bad.py", "scope": "calc", "ceiling": 6, "state": "unread",
                       "reason": "syntax error at line 1"}],
            "functions": [],
        }],
    }
    for doc in (advice_omitted, unjudged_omitted):
        expected = step.render_text(doc)
        assert f"files: {doc['omitted_files']} more changed file(s) not judged (cap 25)" in expected
        res = _run_extension({
            "cwd": "/home/user/repo",
            "sessionId": doc["session"],
            "execResponses": [{"stdout": json.dumps(doc), "stderr": "", "code": 0, "killed": False}],
            "actions": [
                {"kind": "emit", "type": "turn_end", "event": {"type": "turn_end", "turnIndex": 0, "toolResults": []}},
            ],
        })
        assert len(res["sent"]) == 1
        assert res["sent"][0]["message"]["content"] == expected


# --- Grep contract: every step result field read is in agent_fields ----------


def _declared_step_fields() -> dict[str, set[str]]:
    payload = agent_fields.PAYLOADS["step --json"]
    root_props = payload["roots"]["items"]["properties"]
    file_props = root_props["files"]["items"]["properties"]
    fn_props = root_props["functions"]["items"]["properties"]
    bounds_props = fn_props["crap_bounds"]["properties"]
    history_props = fn_props["history"]["properties"]
    was_props = history_props["was"]["properties"]
    answer_props = payload["step_answer"]["properties"]
    commands_props = payload["commands"]["properties"]
    return {
        "StepResult": set(payload),
        "StepRoot": set(root_props),
        "StepFile": set(file_props),
        "StepFunction": set(fn_props),
        "StepBounds": set(bounds_props),
        "StepHistory": set(history_props),
        "StepWas": set(was_props),
        "StepAnswer": set(answer_props),
        "StepCommands": set(commands_props),
    }


def _extract_interface_fields(source: str, interface_name: str) -> set[str]:
    match = re.search(rf"interface\s+{re.escape(interface_name)}\s*\{{([^}}]*)\}}", source, re.S)
    assert match is not None, f"missing interface {interface_name} in {EXTENSION.name}"
    return set(re.findall(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\??\s*:", match.group(1), re.M))


def _grep_result_property_reads(source: str) -> dict[str, set[str]]:
    """Grep property reads on typed step-result variables in `plugin/pi/crapkit.ts`."""
    var_to_type = {
        "doc": "StepResult",
        "stepDoc": "StepResult",
        "root": "StepRoot",
        "file": "StepFile",
        "fn": "StepFunction",
        "bounds": "StepBounds",
        "hist": "StepHistory",
        "was": "StepWas",
        "answer": "StepAnswer",
        "commands": "StepCommands",
    }
    found: dict[str, set[str]] = {name: set() for name in _declared_step_fields()}
    for var, schema_name in var_to_type.items():
        for prop in re.findall(rf"\b{var}\??\.([A-Za-z_][A-Za-z0-9_]*)\b", source):
            found[schema_name].add(prop)
    return found


def test_every_step_result_field_the_extension_reads_is_declared_in_agent_fields():
    source = EXTENSION.read_text(encoding="utf-8")
    declared = _declared_step_fields()
    for iface, allowed in declared.items():
        fields = _extract_interface_fields(source, iface)
        assert fields, f"{iface} declares no fields"
        assert fields <= allowed, f"{iface} reads undeclared step fields: {sorted(fields - allowed)}"

    grepped = _grep_result_property_reads(source)
    assert grepped["StepResult"] >= {"outcome", "roots"}
    assert grepped["StepFunction"] >= {"path", "line", "handle", "ccn", "finding"}
    for schema_name, read_fields in grepped.items():
        unknown = read_fields - declared[schema_name]
        assert not unknown, f"extension reads undeclared {schema_name} fields: {sorted(unknown)}"


def test_step_field_grep_detector_catches_an_undeclared_field():
    synthetic = "const x = doc.undeclared_secret_key + fn.ccn;"
    grepped = _grep_result_property_reads(synthetic)
    declared = _declared_step_fields()
    assert "undeclared_secret_key" in (grepped["StepResult"] - declared["StepResult"])


# --- Variations: delivery rule, missing CLI, exit 3, no-toml no-git ----------


def _breach_golden_json() -> str:
    doc = json.loads((GOLDENS / "10_scoped_breach.json").read_text(encoding="utf-8"))["expect"]
    return json.dumps(doc)


@pytest.mark.parametrize("interrupt_event", ["before_provider_request", "turn_start", "session_switch"])
def test_late_answer_after_next_model_call_or_tree_leave_is_dropped_and_logged(interrupt_event):
    res = _run_extension({
        "cwd": "/home/user/repo",
        "sessionId": "late-session",
        "execResponses": [{"stdout": _breach_golden_json(), "stderr": "", "code": 0, "killed": False, "defer": True}],
        "actions": [
            {"kind": "emit", "type": "turn_end", "event": {"type": "turn_end", "turnIndex": 0, "toolResults": []},
             "fireAndForget": True},
            {"kind": "emit", "type": interrupt_event, "event": {"type": interrupt_event}},
            {"kind": "resolve_deferred"},
            {"kind": "wait_background"},
        ],
    })

    assert res["sent"] == [], res
    assert any("dropped" in entry["message"].lower() for entry in res["logs"]), res["logs"]
    assert not any("delivered" in entry["message"].lower() for entry in res["logs"]), res["logs"]


def test_context_holds_next_model_call_until_step_answer_arrives():
    res = _run_extension({
        "cwd": "/home/user/repo",
        "sessionId": "hold-session",
        "execResponses": [{"stdout": _breach_golden_json(), "stderr": "", "code": 0, "killed": False, "delayMs": 60}],
        "actions": [
            {"kind": "emit", "type": "turn_end", "event": {"type": "turn_end", "turnIndex": 0, "toolResults": []},
             "fireAndForget": True},
            {"kind": "emit", "type": "context", "event": {"type": "context", "messages": []}},
            {"kind": "emit", "type": "before_provider_request", "event": {"type": "before_provider_request"}},
        ],
    })

    assert len(res["sent"]) == 1, res
    assert res["sent"][0]["options"] == {"deliverAs": "steer"}
    assert any("delivered" in entry["message"].lower() for entry in res["logs"]), res["logs"]


def test_send_message_failure_never_logs_delivered():
    res = _run_extension({
        "cwd": "/home/user/repo",
        "sessionId": "fail-send",
        "sendMessageThrows": "stream closed",
        "execResponses": [{"stdout": _breach_golden_json(), "stderr": "", "code": 0, "killed": False}],
        "actions": [
            {"kind": "emit", "type": "turn_end", "event": {"type": "turn_end", "turnIndex": 0, "toolResults": []}},
        ],
    })

    assert res["sent"] == []
    assert not any("delivered" in entry["message"].lower() for entry in res["logs"]), res["logs"]
    assert any("stream closed" in entry["message"] for entry in res["logs"]), res["logs"]


@pytest.mark.parametrize("exec_response", [
    {"throwError": {"message": "spawn crapkit ENOENT", "code": "ENOENT"}},
    {"stdout": "", "stderr": "crapkit: command not found\n", "code": 127, "killed": False},
])
def test_crapkit_missing_from_path_logs_one_line_and_continues(exec_response):
    res = _run_extension({
        "cwd": "/home/user/repo",
        "sessionId": "missing-cli",
        "execResponses": [exec_response],
        "actions": [
            {"kind": "emit", "type": "turn_end", "event": {"type": "turn_end", "turnIndex": 0, "toolResults": []}},
        ],
    })

    assert res["sent"] == []
    assert len(res["logs"]) == 1, res["logs"]
    assert "\n" not in res["logs"][0]["message"]
    assert "crapkit" in res["logs"][0]["message"].lower()


@pytest.mark.parametrize(("stdout", "stderr", "expected_fragment"), [
    (
        json.dumps({"schema": 2, "status": "error", "exit": 3,
                    "error": {"kind": "config", "message": "crapkit.toml: invalid TOML at line 1"}}),
        "crapkit: crapkit.toml: invalid TOML at line 1\n",
        "invalid TOML at line 1",
    ),
    (
        json.dumps({"schema": 2, "status": "error", "exit": 3,
                    "error": {"kind": "config", "message": "crapkit.toml: unknown key 'bogus'"}}),
        "",
        "unknown key 'bogus'",
    ),
])
def test_crapkit_step_exit_3_logs_error_line_and_sends_nothing(stdout, stderr, expected_fragment):
    res = _run_extension({
        "cwd": "/home/user/repo",
        "sessionId": "bad-toml",
        "execResponses": [{"stdout": stdout, "stderr": stderr, "code": 3, "killed": False}],
        "actions": [
            {"kind": "emit", "type": "turn_end", "event": {"type": "turn_end", "turnIndex": 0, "toolResults": []}},
        ],
    })

    assert res["sent"] == []
    assert len(res["logs"]) == 1, res["logs"]
    assert expected_fragment in res["logs"][0]["message"]
    assert not any("delivered" in entry["message"].lower() for entry in res["logs"])


# --- Live subprocess seam: real `crapkit step --json` under Node -------------


def _git(repo: Path, *args: str) -> None:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test User",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test User",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    done = subprocess.run(["git", *args], cwd=repo, env=env, capture_output=True, text=True, timeout=HANG_SECONDS)
    assert done.returncode == 0, done.stdout + done.stderr


def _real_crapkit_env() -> dict[str, str]:
    src = str(ROOT / "src")
    existing = os.environ.get("PYTHONPATH", "")
    return {"PYTHONPATH": f"{src}{os.pathsep}{existing}" if existing else src}


def test_live_extension_delivers_on_breach_and_stays_silent_when_unchanged(tmp_path):
    repo = tmp_path / "measured"
    (repo / "calc").mkdir(parents=True)
    (repo / "crapkit.toml").write_text(
        '[crapkit]\ntarget = 6\n\n[[scope]]\nname = "calc"\npaths = ["calc"]\nlanguages = ["python"]\n',
        encoding="utf-8",
    )
    (repo / ".gitignore").write_text(".crapkit/\n", encoding="utf-8")
    (repo / "calc" / "grade.py").write_text("def ok(n):\n    return n + 1\n", encoding="utf-8")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")

    breach = "def sprawl(n):\n" + "".join(f"    if n == {i}:\n        n += {i}\n" for i in range(1, 8)) + "    return n\n"
    (repo / "calc" / "grade.py").write_text(breach, encoding="utf-8")

    res = _run_extension({
        "mode": "real",
        "crapkitCommand": sys.executable,
        "crapkitPrefixArgs": ["-P", "-m", "crapkit"],
        "env": _real_crapkit_env(),
        "cwd": str(repo),
        "sessionId": "live-pi-1",
        "actions": [
            {"kind": "emit", "type": "turn_end", "event": {"type": "turn_end", "turnIndex": 0, "toolResults": []}},
            {"kind": "emit", "type": "turn_end", "event": {"type": "turn_end", "turnIndex": 1, "toolResults": []}},
        ],
    })

    assert len(res["sent"]) == 1, res
    content = res["sent"][0]["message"]["content"]
    assert res["sent"][0]["options"] == {"deliverAs": "steer"}
    assert "crapkit advisory: 1 function(s) over ceiling 6 in calc/grade.py" in content
    assert "ccn 8" in content and "sprawl(" in content and "packet:" in content


def test_live_extension_in_dir_without_config_sends_nothing_and_spawns_no_git(tmp_path):
    plain = tmp_path / "no-config"
    (plain / "calc").mkdir(parents=True)
    breach = "def sprawl(n):\n" + "".join(f"    if n == {i}:\n        n += {i}\n" for i in range(1, 8)) + "    return n\n"
    (plain / "calc" / "grade.py").write_text(breach, encoding="utf-8")
    _git(plain, "init", "-q", "-b", "main")

    canary_dir = tmp_path / "canary-bin"
    canary_dir.mkdir()
    marker = tmp_path / "git-spawned.txt"
    if os.name == "nt":
        (canary_dir / "git.cmd").write_text(f'@echo spawned > "{marker}"\r\n@exit /b 99\r\n', encoding="ascii")
    else:
        shim = canary_dir / "git"
        shim.write_text(f"#!/bin/sh\necho spawned > '{marker}'\nexit 99\n", encoding="ascii")
        shim.chmod(0o755)

    env = _real_crapkit_env()
    env["PATH"] = f"{canary_dir}{os.pathsep}{os.environ.get('PATH', '')}"

    res = _run_extension({
        "mode": "real",
        "crapkitCommand": sys.executable,
        "crapkitPrefixArgs": ["-P", "-m", "crapkit"],
        "env": env,
        "cwd": str(plain),
        "sessionId": "live-pi-no-toml",
        "actions": [
            {"kind": "emit", "type": "turn_end", "event": {"type": "turn_end", "turnIndex": 0, "toolResults": []}},
        ],
    })

    assert res["sent"] == [], res
    assert not marker.exists(), "pi extension spawned git in a directory with no crapkit.toml"
