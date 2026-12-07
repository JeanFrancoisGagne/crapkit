"""Schema 2 deploy cells on every pinned harness (fresh), MCP spec client, Action, and meaning rows.

Each pinned [harness.*] row in tools/deploy/pins.toml gets a fresh cell here
(and its upgrade pair in test_schema2_upgrade.py), tagged with row = "schema-2-15"
so nightly runs keep every harness (MAP.toml [every_harness]). Core-image cells
run on push; full-image and ci-image cells run nightly; release runs them all.

Every cell records the build it tested: commit sha and dirty flag from
`crapkit --version --json`, plus the candidate wheel and sdist sha256 digests
and their combined files digest.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

import pytest

import hang_guard
from kit import act, docsnip, gitmirror, hosts, profiles, state, wheels, writers
from kit.cells import cell
from kit.mcp_client import McpClient
from test_action_act import BREACH, build_consumer, logged_comment, posted_bodies, published
from test_agent_sdk import py_sdk, sdk_host, ts_status, wiring
from test_codex_plugin import CodexSession
from test_harness_real_cli import cursor_tools, omp_rpc

PACKET = "schema-2-15"
ROW = "schema-2-15"
HARNESSES = profiles.pins()["harness"]
STUB_HARNESSES = set(profiles.SESSIONS)
CLIENT_ARGS = {"gemini-cli": {"wait_for_previous": False}}
PROFILE_KEY = {
    "claude-code": "claude-code", "codex": "codex", "cursor-agent": "cursor",
    "gemini-cli": "gemini-cli", "opencode": "opencode", "copilot-cli": "copilot-cli",
    "cline": "cline", "continue": "continue", "crush": "crush",
    "claude-agent-sdk": "claude-agent-sdk", "amp": "amp", "junie": "junie",
    "omp": "oh-my-pi", "goose": "goose", "aider": "aider",
    "vscode-test-electron": "vscode-copilot", "claude-agent-sdk-py": "claude-agent-sdk",
}
USE_CASES = "schema 2, error envelope, MCP, Action"
PROTOCOL = "2025-06-18"
TOOLS = 12
ACTION_HARNESS = "act (pinned), self-hosted in the ci image"

# --- fixture sources -------------------------------------------------------------------

CLASSIFY_PY = (
    "def classify(x):\n"
    "    if x == 1:\n        return 'a'\n"
    "    if x == 2:\n        return 'b'\n"
    "    if x == 3:\n        return 'c'\n"
    "    if x == 4:\n        return 'd'\n"
    "    if x == 5:\n        return 'e'\n"
    "    if x == 6:\n        return 'f'\n"
    "    return 'other'\n"
)
TANGLED_PY = (
    "\n\ndef tangled(n):\n"
    + "".join(f"    if n == {i}:\n        return {i}\n" for i in range(8))
    + "    return -1\n"
)
MAKE_COV = (
    "import json\n"
    "report = {'meta': {'branch_coverage': True}, 'files': {'src/app.py': {'functions': {\n"
    "    'classify': {'start_line': 1, 'executed_lines': [1, 2, 3], 'missing_lines': list(range(4, 15)),\n"
    "                 'summary': {'covered_lines': 3, 'num_statements': 14,\n"
    "                             'num_branches': 12, 'covered_branches': 2}}}}}}\n"
    "open('cov.json', 'w', encoding='utf-8').write(json.dumps(report))\n"
)
CONFIG = (
    "[crapkit]\n"
    "target = 6\n\n"
    "[[scope]]\n"
    'name = "src"\n'
    'paths = ["src"]\n'
    'languages = ["python"]\n\n'
    "[exclude]\n"
    'globs = ["make_cov.py"]\n\n'
    "[[lane]]\n"
    'name = "unit"\n'
    'command = "python make_cov.py"\n'
    'artifact = "cov.json"\n'
    'parser = "coveragepy"\n'
    'scopes = ["src"]\n'
    "full_suite = false\n"
)
FAILING_CONFIG = CONFIG.replace('command = "python make_cov.py"', 'command = "python -c \\"import sys; sys.exit(1)\\""')
CC_ONLY_CONFIG = (
    "[crapkit]\n"
    "target = 6\n\n"
    "[[scope]]\n"
    'name = "src"\n'
    'paths = ["src"]\n'
    'languages = ["python"]\n'
    "coverage_optional = true\n"
)
UNMEASURED_CONFIG = (
    CONFIG
    + "\n[[scope]]\n"
    'name = "cc"\n'
    'paths = ["cc"]\n'
    'languages = ["python"]\n'
    "coverage_optional = true\n\n"
    "[[scope]]\n"
    'name = "orphan"\n'
    'paths = ["orphan"]\n'
    'languages = ["python"]\n'
)
THREE_MUT = (
    "def check(a, b):\n"
    "    if a > 0 and b == 1:\n"
    "        return True\n"
    "    return False\n"
)
MUT_EXIT5 = (
    "import sys\n"
    'src = open("three.py", encoding="utf-8").read()\n'
    'sys.exit(0 if ("a > 0" in src and "and" in src and "b == 1" in src) else 5)\n'
)
MUT_CONFIG = (
    "[crapkit]\n"
    "target = 6\n"
    'mutation_command = "python mut.py"\n'
    f"mutation_timeout_seconds = {hang_guard.HANG_SECONDS}\n\n"
    "[[scope]]\n"
    'name = "py"\n'
    'paths = ["three.py"]\n'
    'languages = ["python"]\n'
)


@dataclass(frozen=True)
class SuiteRepos:
    """The measured, unscored, failing-lane, breached and bad-config checkouts for one cell."""
    measured: Path
    unscored: Path
    failing: Path
    breached: Path
    bad_config: Path


# --- build metadata --------------------------------------------------------------------

def files_digest(artifacts: dict[str, str]) -> str:
    """sha256 over the sorted `<name> <sha256>` lines of the candidate's dist files."""
    lines = "\n".join(f"{name} {digest}" for name, digest in sorted(artifacts.items()))
    return hashlib.sha256(lines.encode("utf-8")).hexdigest()


def assert_build_identity(info: dict, artifacts: dict[str, str], expected_version: str) -> str:
    """Validate `--version --json` and candidate artifact digests; return files_digest."""
    assert (info.get("schema"), info.get("status"), info.get("exit")) == (2, "ok", 0), info
    assert info.get("version") == expected_version, info
    assert info.get("commit") is None or isinstance(info.get("commit"), str), info
    assert info.get("dirty") is None or isinstance(info.get("dirty"), bool), info
    assert artifacts and all(re.fullmatch(r"[0-9a-f]{64}", v) for v in artifacts.values()), artifacts
    return files_digest(artifacts)


def record_build(box, candidate, record_property, cwd: Path | None = None) -> dict:
    """Record the tested build's commit, dirty flag and artifact digests on JUnit and transcript."""
    step = box.run(["crapkit", "--version", "--json"], cwd=cwd or box.root, expect=0)
    info = json.loads(step.stdout)
    digest = assert_build_identity(info, candidate.artifacts, candidate.version)
    dirty = "none" if info["dirty"] is None else str(info["dirty"]).lower()
    record_property("build_version", str(info["version"]))
    record_property("build_commit", str(info["commit"] or "none"))
    record_property("build_dirty", dirty)
    record_property("artifact_digests", json.dumps(candidate.artifacts, sort_keys=True))
    record_property("files_digest", digest)
    meta = {"version": info["version"], "commit": info["commit"], "dirty": info["dirty"],
            "artifacts": dict(candidate.artifacts), "files_digest": digest}
    box.transcript.attach("build", meta)
    return meta


# --- pure schema 2 assertions ----------------------------------------------------------

def assert_schema2_ok(payload: dict, *, expect_stale: bool | None = None) -> None:
    """Success payload: schema 2, status ok, exit 0, and optional stale check."""
    assert payload.get("schema") == 2, payload
    assert payload.get("status") == "ok", payload
    assert payload.get("exit") == 0, payload
    if expect_stale is not None:
        assert payload.get("stale") is expect_stale, payload


def assert_all_lanes_failed(payload: dict, exit_code: int) -> None:
    """`coverage --json` with every lane failed: exit 5, status error, tool error message."""
    assert exit_code == 5, (exit_code, payload)
    assert (payload.get("schema"), payload.get("status"), payload.get("exit")) == (2, "error", 5), payload
    err = payload.get("error")
    assert isinstance(err, dict) and "exit" not in err, payload
    assert err.get("kind") == "tool", payload
    assert "every lane failed" in err.get("message", ""), payload


def assert_no_scored_run_next_item(result: dict) -> None:
    """`get_next_item` with no scored run: isError true naming the missing run."""
    assert result.get("isError") is True, result
    text = result["content"][0]["text"]
    assert "no scored run" in text or "no snapshot" in text, result
    doc = result.get("structuredContent")
    if doc is not None:
        assert_state_error_envelope(doc)


def assert_state_error_envelope(doc: dict) -> None:
    """Schema 2 state error envelope: schema 2, status error, exit 1, error.kind state."""
    assert (doc.get("schema"), doc.get("status"), doc.get("exit")) == (2, "error", 1), doc
    err = doc.get("error")
    assert isinstance(err, dict) and "exit" not in err, doc
    assert err.get("kind") == "state", doc
    assert "no scored run" in err.get("message", "") or "no snapshot" in err.get("message", ""), doc


def assert_no_scored_run_envelope(result: dict) -> None:
    """MCP `--json` tool with no scored run: isError true carrying the state error envelope."""
    assert result.get("isError") is True, result
    doc = result.get("structuredContent")
    assert isinstance(doc, dict), result
    assert_state_error_envelope(doc)


def assert_gate_breach_payload(doc: dict) -> None:
    """`rescore --gate --json` / `check_gate` breach payload: schema 2, status fail, exit 6."""
    assert (doc.get("schema"), doc.get("status"), doc.get("exit")) == (2, "fail", 6), doc
    assert doc.get("gate", {}).get("ok") is False and doc["gate"].get("breaches"), doc


def assert_gate_breach(result: dict) -> None:
    """MCP `check_gate` breach: isError false with status fail payload."""
    assert result.get("isError") is False, result
    assert_gate_breach_payload(result["structuredContent"])


def assert_config_fail_payload(doc: dict) -> None:
    """`doctor --json` / `check_config` FAIL finding payload: schema 2, status fail, exit 1."""
    assert (doc.get("schema"), doc.get("status"), doc.get("exit")) == (2, "fail", 1), doc
    assert doc.get("problems"), doc


def assert_config_fail(result: dict) -> None:
    """MCP `check_config` FAIL finding: isError false with status fail payload."""
    assert result.get("isError") is False, result
    assert_config_fail_payload(result["structuredContent"])


def assert_stale_transition(after_amend: dict, after_edit: dict) -> None:
    """Message-only amend keeps stale false; uncommitted scored edit flips stale true."""
    assert_schema2_ok(after_amend, expect_stale=False)
    assert after_amend.get("scored_changes") == 0, after_amend
    assert_schema2_ok(after_edit, expect_stale=True)
    assert isinstance(after_edit.get("scored_changes"), int) and after_edit["scored_changes"] >= 1, after_edit


def assert_grade_null(payload: dict) -> None:
    """Run that judged no function prints grade null, never A+."""
    assert_schema2_ok(payload)
    assert payload.get("functions") == 0 and payload.get("grade") is None, payload


def assert_unmeasured_null(next_cc: dict, next_orphan: dict, brief_orphan: dict, wl_orphan: dict) -> None:
    """Unmeasured rows publish cov null and est_uncovered_paths null; no-lane skips next-item."""
    assert_schema2_ok(next_cc)
    item = next_cc["item"]
    assert (item["flag"], item["unmeasured"], item["cov"], item["est_uncovered_paths"]) == (
        "cc-only", True, None, None), next_cc
    assert_schema2_ok(next_orphan)
    assert (next_orphan["empty"], next_orphan["skipped_no_lane"]) == (True, 1), next_orphan
    assert_schema2_ok(brief_orphan)
    assert (brief_orphan["unmeasured"], brief_orphan["scored"]["cov"], brief_orphan["est_uncovered_paths"]) == (
        True, None, None), brief_orphan
    assert_schema2_ok(wl_orphan)
    row = wl_orphan["active"][0]
    assert (row["flag"], row["cov"]) == ("no-lane", None), wl_orphan


def assert_mutate_no_verdict(payload: dict) -> None:
    """`mutate --json` keeps exit-5 no_verdict outside killed."""
    assert_schema2_ok(payload)
    assert payload["no_verdict"] > 0 and payload["killed"] == 0, payload
    assert payload["killed"] + payload["survived"] + payload["no_verdict"] == payload["mutants"], payload


def assert_lane_counts_null(payload: dict, lane_name: str) -> None:
    """Lane without results_artifact publishes null test counts and digest."""
    assert_schema2_ok(payload)
    lane = payload["lanes"][lane_name]
    for field in ("tests_total", "tests_skipped", "failures", "results_artifact_sha256"):
        assert field in lane and lane[field] is None, (field, lane)


def assert_doctor_analysis_version(payload: dict) -> None:
    """`doctor --json` carries analysis_version = {languages, readers} and no legacy keys."""
    assert_schema2_ok(payload)
    av = payload.get("analysis_version")
    assert isinstance(av, dict) and set(av) == {"languages", "readers"}, payload
    assert isinstance(av["languages"], dict) and av["languages"], payload
    assert isinstance(av["readers"], dict) and av["readers"], payload
    assert "analysis_versions" not in payload and "reader_versions" not in payload, payload


def assert_comment_renders_findings(comment: str, breach_name: str) -> None:
    """Action comment renders verify's findings list with the breach."""
    assert "**verify failed, exit 6: complexity gate.**" in comment, comment
    assert breach_name in comment, comment


# --- fixture repo builders -------------------------------------------------------------

def _container_config(config: str) -> str:
    if not profiles.in_container():
        return config
    return config.replace("[[lane]]\n", f"[[lane]]\n{profiles.CONTAINER_KEY}\n")


def init_repo(box, name: str, config: str, files: dict[str, str]) -> Path:
    """Create and commit a fixture repo at `box.root / name`."""
    repo = box.root / name
    repo.mkdir(parents=True, exist_ok=True)
    state.write(repo, {"crapkit.toml": _container_config(config),
                       ".gitignore": ".crapkit/\ncov.json\n", **files})
    box.run(["git", "init", "-q", "-b", "main"], cwd=repo, expect=0)
    profiles.commit(box, repo, "base")
    return repo


def make_measured_repo(box, name: str = "repo", *, seed: bool = False) -> Path:
    """Create, measure, and optionally seed a repo with classify (ccn 7)."""
    repo = init_repo(box, name, CONFIG, {"src/app.py": CLASSIFY_PY, "make_cov.py": MAKE_COV})
    box.run(["crapkit", "coverage"], cwd=repo, expect=0)
    if seed:
        box.run(["crapkit", "ratchet", "seed"], cwd=repo, expect=0)
        profiles.commit(box, repo, "seed marks")
    return repo


def make_aux_repos(box, measured: Path) -> SuiteRepos:
    """Build the unscored, failing-lane, breached and bad-config repos beside `measured`."""
    unscored = init_repo(box, "unscored", CONFIG, {"src/app.py": CLASSIFY_PY, "make_cov.py": MAKE_COV})
    failing = init_repo(box, "failing", FAILING_CONFIG, {"src/app.py": CLASSIFY_PY, "make_cov.py": MAKE_COV})
    breached = box.root / "breached"
    shutil.copytree(measured, breached)
    (breached / "src" / "app.py").write_text(CLASSIFY_PY + TANGLED_PY, encoding="utf-8", newline="\n")
    bad_config = box.root / "bad-config"
    shutil.copytree(measured, bad_config)
    (bad_config / "stray.py").write_text("def stray():\n    return 1\n", encoding="utf-8", newline="\n")
    profiles.commit(box, bad_config, "add stray tracked python file")
    return SuiteRepos(measured, unscored, failing, breached, bad_config)


# --- driving crapkit through each harness route ----------------------------------------

def _mcp_calls(repos_set: SuiteRepos) -> list[tuple[str, dict]]:
    return [
        ("get_next_item", {}),
        ("get_next_item", {"repo": str(repos_set.unscored)}),
        ("list_worklist", {"repo": str(repos_set.unscored)}),
        ("check_gate", {"repo": str(repos_set.breached), "path": "src/app.py"}),
        ("check_config", {"repo": str(repos_set.bad_config)}),
    ]


def assert_failing_lane_cli(box, failing: Path) -> None:
    """Every lane failed through the harness shell: exit 5, schema 2 error envelope."""
    step = box.script("crapkit coverage --json", shell="sh", cwd=failing, expect=5)
    assert_all_lanes_failed(json.loads(step.stdout), step.exit)


def assert_mcp_wire_calls(client: McpClient, repos_set: SuiteRepos, *, expect_stale: bool | None = None) -> None:
    """Drive the five schema 2 MCP reads over one open McpClient session."""
    ok_res = client.call("get_next_item", {})
    assert ok_res.get("isError") is False, ok_res
    assert_schema2_ok(ok_res["structuredContent"], expect_stale=expect_stale)

    assert_no_scored_run_next_item(client.call("get_next_item", {"repo": str(repos_set.unscored)}))
    assert_no_scored_run_envelope(client.call("list_worklist", {"repo": str(repos_set.unscored)}))
    assert_gate_breach(client.call("check_gate", {"repo": str(repos_set.breached), "path": "src/app.py"}))
    assert_config_fail(client.call("check_config", {"repo": str(repos_set.bad_config)}))


def _dict_or_none(value: object) -> dict | None:
    return value if isinstance(value, dict) else None


def _decode_embedded_json(text: str):
    """Decode the first JSON object or array embedded in `text`, or None."""
    positions = [pos for marker in ("{", "[") if (pos := text.find(marker)) >= 0]
    if not positions:
        return None
    try:
        return json.JSONDecoder().raw_decode(text[min(positions):])[0]
    except ValueError:
        return None


def _embedded_gemini_payload(error_text: str):
    """Parse the JSON payload inside a Gemini CLI MCP error string, or None."""
    _, sep, tail = error_text.partition("with response:")
    if sep:
        return _decode_embedded_json(tail)
    if "functionResponse" in error_text:
        return _decode_embedded_json(error_text)
    return None


def _first_content_text(content: object) -> str | None:
    if not isinstance(content, list) or not content:
        return None
    first = _dict_or_none(content[0])
    text = first.get("text") if first is not None else None
    return text if isinstance(text, str) else None


def _response_doc(response: object) -> dict | None:
    if not isinstance(response, dict):
        return None
    structured = _dict_or_none(response.get("structuredContent"))
    if structured is not None:
        return structured
    text = _first_content_text(response.get("content"))
    return _dict_or_none(profiles.result_json(text)) if text is not None else None


def _function_response_doc(entry: object) -> dict | None:
    if not isinstance(entry, dict):
        return None
    fn_resp = _dict_or_none(entry.get("functionResponse"))
    return _response_doc(fn_resp.get("response")) if fn_resp is not None else None


def _unwrap_gemini_error(doc: dict) -> list[dict]:
    """Unwrap Gemini CLI's `{"error": "... with response: [...]"}` MCP error wrapper."""
    error_text = doc.get("error")
    if not isinstance(error_text, str):
        return []
    payload = _embedded_gemini_payload(error_text)
    entries = payload if isinstance(payload, list) else [payload]
    return [inner for entry in entries if (inner := _function_response_doc(entry)) is not None]


def _expand_stub_doc(doc: dict) -> list[dict]:
    return _unwrap_gemini_error(doc) or [doc]


def _parsed_stub_results(results: list[str]) -> list[dict]:
    docs: list[dict] = []
    for text in results:
        doc = profiles.result_json(text)
        if isinstance(doc, dict):
            docs.extend(_expand_stub_doc(doc))
    return docs


def assert_stub_transcript(results: list[str], *, expect_stale: bool | None = None) -> None:
    """Verify every schema 2 success and failure answer arrived intact in the stub transcript."""
    assert any("no scored run" in text or "no snapshot" in text for text in results), results
    docs = _parsed_stub_results(results)
    ok_docs = [d for d in docs if d.get("status") == "ok" and "item" in d]
    err_docs = [d for d in docs if d.get("status") == "error" and isinstance(d.get("error"), dict)]
    gate_docs = [d for d in docs if d.get("status") == "fail" and "gate" in d]
    cfg_docs = [d for d in docs if d.get("status") == "fail" and "problems" in d]
    assert ok_docs, results
    assert_schema2_ok(ok_docs[0], expect_stale=expect_stale)
    assert err_docs, results
    assert_state_error_envelope(err_docs[0])
    assert gate_docs, results
    assert_gate_breach_payload(gate_docs[0])
    assert cfg_docs, results
    assert_config_fail_payload(cfg_docs[0])


def _drive_stub_harness(box, key: str, repos_set: SuiteRepos, *, expect_stale: bool | None = None) -> None:
    extra = CLIENT_ARGS.get(key, {})
    calls = [(tool, {**args, **extra}) for tool, args in _mcp_calls(repos_set)]
    script, bodies, _ = profiles.stub_session(box, repos_set.measured, key, calls)
    results = profiles.tool_results(bodies)
    box.transcript.attach("tool-results", results)
    assert len(script.called) == len(calls), (script.called, script.crapkit_tools())
    assert_stub_transcript(results, expect_stale=expect_stale)
    with McpClient.in_box(box, ["crapkit", "mcp"], cwd=repos_set.measured) as client:
        client.initialize(PROTOCOL)
        assert_mcp_wire_calls(client, repos_set, expect_stale=expect_stale)


def _drive_codex(box, repos_set: SuiteRepos, *, add_server: bool, expect_stale: bool | None = None) -> None:
    if add_server:
        server = profiles.parsed_doc("codex", repos_set.measured)
        box.run(["codex", "mcp", "add", "crapkit", "--", *server.argv], cwd=repos_set.measured, expect=0)
    with CodexSession(box) as codex:
        thread = codex.thread(repos_set.measured)
        assert len(codex.tools(thread)) == TOOLS
        ok_res = codex.call(thread, "get_next_item", {})
        assert ok_res.get("isError") is False, ok_res
        assert_schema2_ok(ok_res["structuredContent"], expect_stale=expect_stale)
        assert_no_scored_run_next_item(codex.call(thread, "get_next_item", {"repo": str(repos_set.unscored)}))
        assert_no_scored_run_envelope(codex.call(thread, "list_worklist", {"repo": str(repos_set.unscored)}))
        assert_gate_breach(codex.call(thread, "check_gate",
                                      {"repo": str(repos_set.breached), "path": "src/app.py"}))
        assert_config_fail(codex.call(thread, "check_config", {"repo": str(repos_set.bad_config)}))


def _drive_profile_mcp(box, profile_key: str, server: writers.Server, repos_set: SuiteRepos, *,
                       expect_stale: bool | None = None) -> None:
    profile = profiles.load(profile_key)
    launch = profiles.launch(profile, server, box, repos_set.measured)
    with McpClient(launch.argv, cwd=launch.cwd, env=launch.env, transcript=box.transcript) as client:
        client.initialize(profile.initialize["protocol"])
        assert_mcp_wire_calls(client, repos_set, expect_stale=expect_stale)


def _drive_cursor(box, repos_set: SuiteRepos, *, write_config: bool, expect_stale: bool | None = None) -> None:
    server = profiles.doc_server(box, repos_set.measured, "cursor") if write_config else writers.parse(
        profiles.load("cursor"), hosts.config_path(box, "cursor-agent"))
    assert len(cursor_tools(box, repos_set.measured)) == TOOLS
    _drive_profile_mcp(box, "cursor", server, repos_set, expect_stale=expect_stale)


def _drive_omp(box, repos_set: SuiteRepos, *, write_config: bool, expect_stale: bool | None = None) -> None:
    server = profiles.doc_server(box, repos_set.measured, "oh-my-pi") if write_config else writers.parse(
        profiles.load("oh-my-pi"), hosts.config_path(box, "omp"))
    frames = omp_rpc(box, repos_set.measured, "/mcp test crapkit")
    output = next(frame["text"] for frame in frames if frame.get("type") == "command_output")
    assert re.match(r'Server "crapkit" connected \(\d+ tools\)', output), output
    _drive_profile_mcp(box, "oh-my-pi", server, repos_set, expect_stale=expect_stale)


def _drive_amp(box, repos_set: SuiteRepos, *, expect_stale: bool | None = None) -> None:
    server = profiles.doc_server(box, repos_set.measured, "amp")
    env = profiles.load("amp").real_cli["env"]
    status = box.run(["amp", "mcp", "doctor", "crapkit"], cwd=repos_set.measured, env=env).stdout
    assert re.search(r"crapkit \(.*\): connected \(\d+ tools:", status), status
    _drive_profile_mcp(box, "amp", server, repos_set, expect_stale=expect_stale)


def _drive_sdk(box, candidate, key: str, repos_set: SuiteRepos, *, expect_stale: bool | None = None) -> None:
    mcp_cfg = wiring(repos_set.measured)
    options_path = box.root / "sdk-options.json"
    kit_dir = Path(__file__).resolve().parent / "kit"
    if key == "claude-agent-sdk":
        servers = ts_status(box, repos_set.measured, {"mcpServers": mcp_cfg})
    else:
        options_path.write_text(json.dumps({"mcp_servers": mcp_cfg}), encoding="utf-8")
        step = box.run([str(py_sdk(box)), str(kit_dir / "sdk_status.py"), "--cwd", str(repos_set.measured),
                        "--options", str(options_path)], cwd=repos_set.measured, expect=0)
        servers = {s["name"]: s for s in json.loads(step.stdout)}
    assert (servers["crapkit"]["status"], len(servers["crapkit"]["tools"])) == ("connected", TOOLS), servers
    server = profiles.parsed_doc("claude-agent-sdk", repos_set.measured)
    _drive_profile_mcp(box, "claude-agent-sdk", server, repos_set, expect_stale=expect_stale)


def _drive_shell_aider(box, repos_set: SuiteRepos, *, expect_stale: bool | None = None) -> None:
    assert box.which("aider"), f"aider is not on PATH: {box.env['PATH']}"
    profiles.doc_server(box, repos_set.measured, "aider")
    ok_step = box.script("crapkit next-item", shell="sh", cwd=repos_set.measured, expect=0)
    assert_schema2_ok(json.loads(ok_step.stdout), expect_stale=expect_stale)
    unscored_nxt = box.script("crapkit next-item", shell="sh", cwd=repos_set.unscored, expect=1)
    assert unscored_nxt.stdout == "" and ("no scored run" in unscored_nxt.stderr or "no snapshot" in unscored_nxt.stderr)
    unscored_wl = box.script("crapkit worklist --json", shell="sh", cwd=repos_set.unscored, expect=1)
    assert_state_error_envelope(json.loads(unscored_wl.stdout))
    gate = box.script("crapkit rescore src/app.py --gate --json", shell="sh", cwd=repos_set.breached, expect=6)
    assert_gate_breach_payload(json.loads(gate.stdout))
    doc = box.script("crapkit doctor --json", shell="sh", cwd=repos_set.bad_config, expect=1)
    assert_config_fail_payload(json.loads(doc.stdout))


def drive_harness(box, candidate, key: str, repos_set: SuiteRepos, *,
                  is_upgrade: bool = False, expect_stale: bool | None = None) -> None:
    """Drive every schema 2 success and failure check through `key`'s native kit route."""
    assert_failing_lane_cli(box, repos_set.failing)
    if key in STUB_HARNESSES:
        _drive_stub_harness(box, key, repos_set, expect_stale=expect_stale)
    elif key == "codex":
        _drive_codex(box, repos_set, add_server=not is_upgrade, expect_stale=expect_stale)
    elif key == "cursor-agent":
        _drive_cursor(box, repos_set, write_config=not is_upgrade, expect_stale=expect_stale)
    elif key == "omp":
        _drive_omp(box, repos_set, write_config=not is_upgrade, expect_stale=expect_stale)
    elif key == "amp":
        _drive_amp(box, repos_set, expect_stale=expect_stale)
    elif key in ("claude-agent-sdk", "claude-agent-sdk-py"):
        _drive_sdk(box, candidate, key, repos_set, expect_stale=expect_stale)
    elif key == "vscode-test-electron":
        server = profiles.doc_server(box, repos_set.measured, "vscode-copilot")
        _drive_profile_mcp(box, "vscode-copilot", server, repos_set, expect_stale=expect_stale)
    elif key == "aider":
        _drive_shell_aider(box, repos_set, expect_stale=expect_stale)
    else:
        raise AssertionError(f"no schema 2 route configured for pinned harness {key!r}")


# --- cell parametrization helpers ------------------------------------------------------

def _marks(decorator) -> list:
    def test():
        pass
    return decorator(test).pytestmark


def harness_cadence(key: str) -> str:
    """Core-image harnesses run on push; full-image harnesses run nightly."""
    return "push" if HARNESSES[key]["image"] == "core" else "nightly"


def harness_cells(prefix: str, scenario: str) -> list:
    """One @cell parameter per pinned [harness.*] row, tagged with row = 'schema-2-15'."""
    return [pytest.param(key, id=key, marks=_marks(cell(
        f"{prefix}-{key}",
        channel="host fixture (kit/hosts.py)" if key in hosts.HOSTS else "pip venv + harness",
        harness=key, scenario=scenario, use_cases=USE_CASES,
        os="linux", image=HARNESSES[key]["image"], cadence=harness_cadence(key),
        row=ROW, packet=PACKET)))
        for key in sorted(HARNESSES)]


# --- 1. per-harness fresh cells (row = "schema-2-15") ----------------------------------

@pytest.mark.parametrize("key", harness_cells(
    "lin-schema2",
    "fresh: schema 2 ok, all-lanes-failed error, unscored error envelope, gate breach fail, config fail"))
def test_schema2_harness_fresh(box, templates, candidate, record_property, key):
    if key in hosts.HOSTS:
        repo = init_repo(box, "repo", CONFIG, {"src/app.py": CLASSIFY_PY, "make_cov.py": MAKE_COV})
        hosts.prepare(box, key, "fresh", repo=repo)
        profiles.session_crapkit(box, templates)
        box.run(["crapkit", "coverage"], cwd=repo, expect=0)
    else:
        profiles.session_crapkit(box, templates)
        profiles.add_harnesses(box)
        repo = make_measured_repo(box)
    record_build(box, candidate, record_property, cwd=repo)
    repos_set = make_aux_repos(box, repo)
    drive_harness(box, candidate, key, repos_set, is_upgrade=False, expect_stale=False)


# --- 2. MCP spec client fresh cell -----------------------------------------------------

@cell("lin-schema2-mcp-client", channel="pip venv `crapkit mcp`", harness="spec client 2025-06-18",
      scenario="fresh: MCP spec client reads schema 2 ok, unscored isError + state envelope, gate/config fail",
      use_cases=USE_CASES, os="linux", image="core", cadence="push", packet=PACKET)
def test_schema2_mcp_client_fresh(box, templates, candidate, record_property):
    profiles.session_crapkit(box, templates)
    repo = make_measured_repo(box)
    record_build(box, candidate, record_property, cwd=repo)
    repos_set = make_aux_repos(box, repo)
    assert_failing_lane_cli(box, repos_set.failing)
    with McpClient.in_box(box, ["crapkit", "mcp"], cwd=repo) as client:
        info = client.initialize(PROTOCOL)
        assert info["protocolVersion"] == PROTOCOL and info["serverInfo"]["version"] == candidate.version
        assert_mcp_wire_calls(client, repos_set, expect_stale=False)


# --- 3. Action under act fresh cell ----------------------------------------------------

@cell("gha-act-schema2-fresh", channel="Action under act, README job", harness=ACTION_HARNESS,
      scenario="fresh: Action under act reads schema 2 gate breach verdict and failed-lane error without empty pass",
      use_cases=USE_CASES, os="linux", image="ci", cadence="nightly", packet=PACKET)
def test_schema2_action_act_fresh(box, templates, candidate, record_property):
    profiles.session_crapkit(box, templates)
    record_build(box, candidate, record_property)
    runner = act.Runner.make(box)
    root, built = build_consumer(box, candidate, "--container-ok")
    ref = published(box, candidate, runner)

    breach = runner.run(root, act.crapkit_job(ref, gate="true"), act.pull_request(built))
    runner.check(breach, "--event", "pull_request", "--post", "posted", "--gate-code", "6",
                 "--function", BREACH, "--comment-has", "**verify failed, exit 6: complexity gate.**")
    assert posted_bodies(runner) == [logged_comment(breach)]

    failed_lane = runner.run(root, act.crapkit_job(ref, install=False, gate="true"), act.pull_request(built))
    runner.check(failed_lane, "--event", "pull_request", "--post", "posted", "--gate", "base",
                 "--comment-has", "**no verdict: `crapkit coverage` exited 5")


# --- 4. Meaning-row cells (once each) --------------------------------------------------

@cell("lin-schema2-stale", channel="pip venv", harness="none",
      scenario="fresh: stale false after message-only amend and true after uncommitted scored edit",
      use_cases="schema 2, stale", os="linux", image="core", cadence="push", packet=PACKET)
def test_schema2_meaning_stale(box, templates, candidate, record_property):
    profiles.session_crapkit(box, templates)
    repo = make_measured_repo(box)
    record_build(box, candidate, record_property, cwd=repo)

    box.run(["git", "commit", "--amend", "--no-edit", "-m", "message-only amend"],
            cwd=repo, env=box.commit_env(), expect=0)
    after_amend = json.loads(box.run(["crapkit", "next-item"], cwd=repo, expect=0).stdout)
    (repo / "src" / "app.py").write_text(CLASSIFY_PY + "\n# uncommitted edit\n", encoding="utf-8", newline="\n")
    after_edit = json.loads(box.run(["crapkit", "next-item"], cwd=repo, expect=0).stdout)

    assert_stale_transition(after_amend, after_edit)


@cell("lin-schema2-grade-null", channel="pip venv", harness="none",
      scenario="fresh: grade null in coverage --json after source directory is renamed away from scope",
      use_cases="schema 2, grade", os="linux", image="core", cadence="push", packet=PACKET)
def test_schema2_meaning_grade_null(box, templates, candidate, record_property):
    profiles.session_crapkit(box, templates)
    repo = init_repo(box, "renamed", CC_ONLY_CONFIG, {"src/app.py": CLASSIFY_PY})
    record_build(box, candidate, record_property, cwd=repo)
    box.run(["git", "mv", "src", "moved"], cwd=repo, expect=0)
    profiles.commit(box, repo, "rename source directory")

    cov = json.loads(box.run(["crapkit", "coverage", "--json"], cwd=repo, expect=0).stdout)
    assert_grade_null(cov)


@cell("lin-schema2-unmeasured-null", channel="pip venv", harness="none",
      scenario="fresh: cov and est_uncovered_paths null on unmeasured rows (cc-only in next-item, no-lane in brief/worklist)",
      use_cases="schema 2, unmeasured", os="linux", image="core", cadence="push", packet=PACKET)
def test_schema2_meaning_unmeasured_null(box, templates, candidate, record_property):
    profiles.session_crapkit(box, templates)
    repo = init_repo(box, "unmeasured", UNMEASURED_CONFIG,
                     {"src/app.py": CLASSIFY_PY, "make_cov.py": MAKE_COV,
                      "cc/mod.py": CLASSIFY_PY, "orphan/mod.py": CLASSIFY_PY})
    record_build(box, candidate, record_property, cwd=repo)
    box.run(["crapkit", "coverage"], cwd=repo, expect=0)

    with McpClient.in_box(box, ["crapkit", "mcp"], cwd=repo) as client:
        client.initialize(PROTOCOL)
        next_cc = client.call("get_next_item", {"scope": ["cc"]})["structuredContent"]
        next_orphan = client.call("get_next_item", {"scope": ["orphan"]})["structuredContent"]
        brief_orphan = client.call("get_function_brief",
                                   {"path": "orphan/mod.py", "name": "classify"})["structuredContent"]
        wl_orphan = client.call("list_worklist", {"scope": ["orphan"]})["structuredContent"]

    assert_unmeasured_null(next_cc, next_orphan, brief_orphan, wl_orphan)


@cell("lin-schema2-mutate-no-verdict", channel="pip venv", harness="none",
      scenario="fresh: mutate --json reports exit-5 no_verdict outside killed",
      use_cases="schema 2, mutate", os="linux", image="core", cadence="push", packet=PACKET)
def test_schema2_meaning_mutate_no_verdict(box, templates, candidate, record_property):
    profiles.session_crapkit(box, templates)
    repo = init_repo(box, "mut", MUT_CONFIG, {"three.py": THREE_MUT, "mut.py": MUT_EXIT5})
    record_build(box, candidate, record_property, cwd=repo)

    out = json.loads(box.run(["crapkit", "mutate", "--files", "three.py", "--max-mutants", "3", "--json"],
                             cwd=repo, expect=0).stdout)
    assert_mutate_no_verdict(out)


@cell("lin-schema2-lane-counts-null", channel="pip venv", harness="none",
      scenario="fresh: lane test counts and results_artifact_sha256 null when no results artifact is declared",
      use_cases="schema 2, lane counts", os="linux", image="core", cadence="push", packet=PACKET)
def test_schema2_meaning_lane_counts_null(box, templates, candidate, record_property):
    profiles.session_crapkit(box, templates)
    repo = init_repo(box, "no-junit", CONFIG, {"src/app.py": CLASSIFY_PY, "make_cov.py": MAKE_COV})
    record_build(box, candidate, record_property, cwd=repo)

    cov = json.loads(box.run(["crapkit", "coverage", "--json"], cwd=repo, expect=0).stdout)
    assert_lane_counts_null(cov, "unit")


@cell("lin-schema2-doctor-analysis-version", channel="pip venv", harness="none",
      scenario="fresh: doctor --json carries analysis_version = {languages, readers} and no legacy keys",
      use_cases="schema 2, doctor", os="linux", image="core", cadence="push", packet=PACKET)
def test_schema2_meaning_doctor_analysis_version(box, templates, candidate, record_property):
    profiles.session_crapkit(box, templates)
    repo = make_measured_repo(box)
    record_build(box, candidate, record_property, cwd=repo)

    doc = json.loads(box.run(["crapkit", "doctor", "--json"], cwd=repo, expect=0).stdout)
    assert_doctor_analysis_version(doc)


@cell("gha-act-schema2-findings-comment", channel="Action under act, README job", harness=ACTION_HARNESS,
      scenario="fresh: verify findings list rendered in the Action pull-request comment",
      use_cases="schema 2, Action comment", os="linux", image="ci", cadence="nightly", packet=PACKET)
def test_schema2_meaning_findings_in_action_comment(box, templates, candidate, record_property):
    profiles.session_crapkit(box, templates)
    record_build(box, candidate, record_property)
    runner = act.Runner.make(box)
    root, built = build_consumer(box, candidate, "--container-ok")
    ref = published(box, candidate, runner)

    result = runner.run(root, act.crapkit_job(ref, gate="true"), act.pull_request(built))
    runner.check(result, "--event", "pull_request", "--post", "posted", "--gate-code", "6",
                 "--function", BREACH, "--comment-has", "**verify failed, exit 6: complexity gate.**")
    body = logged_comment(result)
    assert_comment_renders_findings(body, BREACH)
    assert posted_bodies(runner) == [body]


# --- 5. Pure-Python kit checks for stub transcript parsing -----------------------------

def _gemini_error_wrapper(response_payload: object, *, prefix: str = (
        "MCP tool 'list_worklist' reported tool error for function call: "
        '{"name":"list_worklist","args":{"repo":"/repo"}} with response: ')) -> str:
    return json.dumps({"error": f"{prefix}{json.dumps(response_payload)}"})


@pytest.mark.kit
def test_parsed_stub_results_unwraps_gemini_function_response_errors():
    """Gemini CLI wraps MCP isError results in `{"error": "... with response: [...]"}`."""
    state_err = {
        "schema": 2, "status": "error", "exit": 1,
        "error": {"kind": "state", "message": "no scored run in repo"},
    }
    via_structured = _gemini_error_wrapper([{
        "functionResponse": {
            "name": "list_worklist",
            "response": {
                "content": [{"type": "text", "text": json.dumps(state_err)}],
                "structuredContent": state_err,
                "isError": True,
            },
        },
    }])
    via_content_text = _gemini_error_wrapper([{
        "functionResponse": {
            "name": "list_worklist",
            "response": {
                "content": [{"type": "text", "text": json.dumps(state_err)}],
                "isError": True,
            },
        },
    }])
    via_single_dict = _gemini_error_wrapper({
        "functionResponse": {
            "name": "list_worklist",
            "response": {"structuredContent": state_err, "isError": True},
        },
    })
    via_bare_fn_resp = json.dumps({"error": json.dumps([{
        "functionResponse": {
            "name": "list_worklist",
            "response": {"structuredContent": state_err, "isError": True},
        },
    }])})
    plain_text_fn_resp = _gemini_error_wrapper([{
        "functionResponse": {
            "name": "get_next_item",
            "response": {"content": [{"type": "text", "text": "no scored run"}], "isError": True},
        },
    }])
    plain_err = json.dumps({"error": "plain tool failure without json"})
    malformed_err = json.dumps({"error": "MCP tool failed with response: [{broken"})
    missing_fn_resp = _gemini_error_wrapper([{"other": 1}, "not-a-dict", None])
    direct_err = json.dumps(state_err)
    ok_doc = {"schema": 2, "status": "ok", "exit": 0, "stale": False, "item": {"name": "classify"}}
    gate_doc = {"schema": 2, "status": "fail", "exit": 6, "gate": {"ok": False, "breaches": [{"name": "tangled"}]}}
    cfg_doc = {"schema": 2, "status": "fail", "exit": 1, "problems": ["untracked scope"]}

    assert _parsed_stub_results([via_structured]) == [state_err]
    assert _parsed_stub_results([via_content_text]) == [state_err]
    assert _parsed_stub_results([via_single_dict]) == [state_err]
    assert _parsed_stub_results([via_bare_fn_resp]) == [state_err]
    assert _parsed_stub_results([direct_err]) == [state_err]
    assert _parsed_stub_results([plain_text_fn_resp]) == [json.loads(plain_text_fn_resp)]
    assert _parsed_stub_results([plain_err]) == [{"error": "plain tool failure without json"}]
    assert _parsed_stub_results([malformed_err]) == [{"error": "MCP tool failed with response: [{broken"}]
    assert _parsed_stub_results([missing_fn_resp]) == [json.loads(missing_fn_resp)]
    assert_stub_transcript([json.dumps(ok_doc), via_structured, json.dumps(gate_doc), json.dumps(cfg_doc)],
                           expect_stale=False)
