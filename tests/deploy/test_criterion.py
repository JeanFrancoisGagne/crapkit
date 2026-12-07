"""Addendum A: coverage criterion and record fields on every harness, fresh and upgrade.

Four push cells drive the installed candidate on a three-lane repo (pytest with
--cov-branch, pytest without branch coverage, and vitest istanbul holding an
empty-body function):

- lin-criterion-fresh and win-criterion-fresh: start from `crapkit init` in an
  empty repo, run `crapkit coverage`, verify branch / statement / invoked on
  brief (text + JSON), next-item, worklist --json, coverage --export and every
  harness profile's MCP client (plus the TS SDK client for TS-SDK profiles),
  then enable the in-tree record-fields adapter via one `.pth` file in the
  cell's venv, re-run coverage, verify `fields` and the tail column, and verify
  stored values still read after removing the `.pth` file.
- lin-criterion-upgrade and win-criterion-upgrade: store one run under N-1
  (0.8.1), upgrade via pip to the candidate, verify brief's not-recorded note
  and `criterion: null` across every JSON surface and MCP client until one
  `crapkit coverage` names each criterion, then reinstall N-1 and verify
  `brief` and `worklist` open the upgraded store without migrating it.
"""
from __future__ import annotations

from contextlib import closing
import csv
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import tomllib

import pytest

from kit import installers, profiles, repos, sandbox, state, wheels
from kit.cells import cell
from kit.mcp_client import McpClient

PACKET = "criterion-13"
WINDOWS = os.name == "nt"
NODE_CLIENT = Path(__file__).resolve().parent / "kit" / "mcp_node_client.mjs"
ADAPTER_DIR = wheels.SRC / "tests" / "fixtures" / "record_fields"
DEPLOY_README = wheels.SRC / "tools" / "deploy" / "README.md"
PIP_EXTRA = "pip with the Python coverage extra"
FIELD_KEY = "crapkit_test.span_lines"
SPOKEN = ("2025-06-18", "2025-03-26", "2024-11-05")
NEWEST = SPOKEN[0]
COMMIT_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")

TARGETS = (
    ("py_branch/decide.py", "decide", "branch"),
    ("py_stmt/choose.py", "choose", "statement"),
    ("src/empty.ts", "empty", "invoked"),
)
EXPECTED = {(path, name): crit for path, name, crit in TARGETS}
EXPECTED_NULL = {(path, name): None for path, name, _ in TARGETS}

SCENARIOS = {
    "lin-criterion-fresh": (
        "fresh: init and coverage in three-lane repo (branch, statement, invoked); brief, next-item, "
        "worklist, export, all MCP profiles + TS SDKs, and record-fields .pth hook"
    ),
    "win-criterion-fresh": (
        "fresh: init and coverage in three-lane repo (branch, statement, invoked); brief, next-item, "
        "worklist, export, all Windows MCP profiles + TS SDKs, and record-fields .pth hook"
    ),
    "lin-criterion-upgrade": (
        "upgrade from N-1: 0.8.1 run shows not-recorded note and null criterion on every surface and "
        "MCP profile until coverage reruns; downgrade to 0.8.1 reads store with exit 0"
    ),
    "win-criterion-upgrade": (
        "upgrade from N-1: 0.8.1 run shows not-recorded note and null criterion on every surface and "
        "MCP profile until coverage reruns; downgrade to 0.8.1 reads store with exit 0"
    ),
}

JSON_TYPES = {
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
    "array": list,
    "object": dict,
    "null": type(None),
}

PY_LANES = (
    '[[lane]]\n'
    'name = "py-branch"\n'
    'command = "{python} -m pytest --cov=py_branch --cov-branch '
    '--cov-report=json:.crapkit/cov/py-branch.json --junitxml=.crapkit/cov/py-branch.xml"\n'
    'artifact = ".crapkit/cov/py-branch.json"\n'
    'results_artifact = ".crapkit/cov/py-branch.xml"\n'
    'parser = "coveragepy"\n'
    'env = { COVERAGE_FILE = ".crapkit/cov/.coverage.py-branch" }\n'
    'scopes = ["py_branch"]\n\n'
    '[[lane]]\n'
    'name = "py-stmt"\n'
    'command = "{python} -m pytest --cov=py_stmt '
    '--cov-report=json:.crapkit/cov/py-stmt.json --junitxml=.crapkit/cov/py-stmt.xml"\n'
    'artifact = ".crapkit/cov/py-stmt.json"\n'
    'results_artifact = ".crapkit/cov/py-stmt.xml"\n'
    'parser = "coveragepy"\n'
    'env = { COVERAGE_FILE = ".crapkit/cov/.coverage.py-stmt" }\n'
    'scopes = ["py_stmt"]\n\n'
)


# --- build identity ---------------------------------------------------------------------

def record_build(box, candidate, record_property) -> dict:
    """Record the build this cell tested from `crapkit --version --json`."""
    info = json.loads(box.run(["crapkit", "--version", "--json"], expect=0).stdout)
    assert info["version"] == candidate.version, info
    assert {"version", "commit", "dirty"} <= set(info), info
    assert info["commit"] is None or bool(COMMIT_RE.fullmatch(info["commit"])), info
    assert info["dirty"] is None or isinstance(info["dirty"], bool), info
    record_property("build_version", str(info["version"]))
    record_property("build_commit", "none" if info["commit"] is None else info["commit"])
    record_property("build_dirty", "none" if info["dirty"] is None else str(info["dirty"]))
    box.transcript.attach("build_identity", info)
    return info


# --- JSON Schema validation for MCP tool outputSchema -----------------------------------

def _allowed_types(spec: dict) -> tuple:
    kinds = spec.get("type")
    if kinds is None:
        return ()
    names = [kinds] if isinstance(kinds, str) else kinds
    return tuple(JSON_TYPES[kind] for kind in names)


def _matches_type(value: object, spec: dict) -> bool:
    kinds = _allowed_types(spec)
    if not kinds:
        return True
    return isinstance(value, kinds) and not (isinstance(value, bool) and bool not in kinds)


def _check_object(value: dict, schema: dict, path: str) -> list[str]:
    issues = [f"{path}: missing required key {key!r}" for key in schema.get("required", ()) if key not in value]
    declared = schema.get("properties", {})
    extra = schema.get("additionalProperties", True)
    for key, child in value.items():
        child_path = f"{path}.{key}"
        if key in declared:
            issues.extend(schema_mismatches(child, declared[key], child_path))
        elif extra is False:
            issues.append(f"{child_path}: not in outputSchema")
        elif isinstance(extra, dict):
            issues.extend(schema_mismatches(child, extra, child_path))
    return issues


def schema_mismatches(value: object, schema: dict, path: str = "$") -> list[str]:
    """Validate `value` against one MCP tool's declared JSON outputSchema."""
    if not _matches_type(value, schema):
        return [f"{path}: {type(value).__name__} is not {schema.get('type')!r}"]
    if "enum" in schema and value not in schema["enum"]:
        return [f"{path}: {value!r} is not in enum {schema['enum']!r}"]
    if isinstance(value, dict):
        return _check_object(value, schema, path)
    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        return [issue for idx, item in enumerate(value)
                for issue in schema_mismatches(item, schema["items"], f"{path}[{idx}]")]
    return []


# --- three-lane repo setup --------------------------------------------------------------

def _replace_py_lane(text: str) -> str:
    """Replace the single `py` lane `crapkit init` wrote with py-branch and py-stmt."""
    blocks = installers._lane_blocks(text)
    replaced, found = [], False
    for block in blocks:
        is_py = any(line.strip() == 'name = "py"' for line in block)
        if is_py and block[0].strip() == "[[lane]]":
            replaced.append(PY_LANES)
            found = True
        else:
            replaced.append("".join(block))
    assert found, f"crapkit init wrote no `py` lane:\n{text}"
    return "".join(replaced)


def configure_three_lanes(repo: Path) -> None:
    """Adapt the config `crapkit init` wrote into branch, statement-only, and istanbul lanes."""
    config = repo / "crapkit.toml"
    text = config.read_text(encoding="utf-8")
    parsed = tomllib.loads(text)
    scopes = {entry["name"] for entry in parsed.get("scope", ())}
    assert {"py_branch", "py_stmt", "src"} <= scopes, f"init missed scopes: {scopes}\n{text}"
    lanes = {entry["name"] for entry in parsed.get("lane", ())}
    assert {"py", "js"} <= lanes, f"init missed lanes: {lanes}\n{text}"
    updated = _replace_py_lane(text.replace("target = 6", "target = 1\nworklist_floor = 1", 1))
    config.write_text(updated, encoding="utf-8", newline="\n")
    installers.allow_containers_here(repo)


def prepare_repo(box, templates) -> Path:
    """Checkout the empty criterion repo, install npm packages offline, run init, and configure 3 lanes."""
    repo = repos.checkout(box, "criterion", cache=templates)
    assert not (repo / "crapkit.toml").exists()
    box.run(["npm", "ci", "--offline", "--ignore-scripts", "--no-audit", "--no-fund"],
            cwd=repo, expect=0, bound=sandbox.SLOW)
    box.run(["crapkit", "init"], cwd=repo, expect=0)
    configure_three_lanes(repo)
    installers.commit(box, repo, "adopt crapkit with three criterion lanes")
    return repo


# --- surface assertions (pure, so kit tests can plant wrong values) ---------------------

def _bare_name(long_name: str) -> str:
    return long_name.split("(", 1)[0].strip()


def check_export(tsv_text: str, expected: dict[tuple[str, str], str | None], *,
                 field_key: str | None = None) -> list[str]:
    """Verify `coverage --export` criterion column and optional record-field tail column."""
    lines = [line for line in tsv_text.splitlines() if line and not line.startswith("#")]
    reader = csv.DictReader(io.StringIO("\n".join(lines)), delimiter="\t")
    fields = reader.fieldnames or []
    issues = []
    if "criterion" not in fields:
        return ["export: missing criterion column"]
    if field_key and (not fields or fields[-1] != field_key):
        issues.append(f"export: tail column is {fields[-1:]!r}, wanted {field_key!r}")
    rows = {(row["path"], _bare_name(row["long_name"])): row for row in reader}
    for key, want in expected.items():
        row = rows.get(key)
        if row is None:
            issues.append(f"export: missing row {key}")
            continue
        got = row["criterion"] or None
        if got != want:
            issues.append(f"export {key}: wanted criterion {want!r}, got {got!r}")
        if field_key:
            span = str(int(row["end"]) - int(row["start"]) + 1)
            if row.get(field_key) != span:
                issues.append(f"export {key}: wanted {field_key}={span!r}, got {row.get(field_key)!r}")
    return issues


def check_brief_json(path: str, name: str, payload: dict, want: str | None, *,
                     expect_field: bool = False) -> list[str]:
    """Verify one `brief --json` or `get_function_brief` payload."""
    issues = []
    scored = payload.get("scored") or {}
    if "criterion" not in scored:
        issues.append(f"brief --json {(path, name)}: missing 'criterion' key (wanted {want!r})")
    elif scored["criterion"] != want:
        issues.append(f"brief --json {(path, name)}: wanted criterion {want!r}, got {scored['criterion']!r}")
    if expect_field:
        span = int(scored["end"]) - int(scored["start"]) + 1
        fields = payload.get("fields")
        if fields != {FIELD_KEY: span}:
            issues.append(f"brief --json {(path, name)}: wanted fields {{{FIELD_KEY!r}: {span}}}, got {fields!r}")
    return issues


def check_brief_text(path: str, name: str, text: str, want: str | None, *,
                     legacy_run: int | None = None) -> list[str]:
    """Verify `brief` text names the criterion or prints the not-recorded note for `legacy_run`."""
    lines = text.splitlines()
    if len(lines) < 2:
        return [f"brief text {(path, name)}: expected at least 2 lines, got {text!r}"]
    second = lines[1]
    if want is not None:
        token = f"({want})"
        if token not in second or "criterion not recorded" in text:
            return [f"brief text {(path, name)}: wanted {token!r} in {second!r}"]
        return []
    note = f"(criterion not recorded: an older crapkit stored run {legacy_run};"
    if note not in second:
        return [f"brief text {(path, name)}: wanted {note!r} in {second!r}"]
    return []


def _check_entries(surface: str, entries: list[dict], expected: dict[tuple[str, str], str | None]) -> list[str]:
    by_key = {(entry["path"], _bare_name(entry["function"])): entry for entry in entries}
    issues = []
    for key, want in expected.items():
        entry = by_key.get(key)
        if entry is None:
            issues.append(f"{surface}: missing entry {key}")
        elif "criterion" not in entry:
            issues.append(f"{surface} {key}: missing 'criterion' key (wanted {want!r})")
        elif entry["criterion"] != want:
            issues.append(f"{surface} {key}: wanted criterion {want!r}, got {entry['criterion']!r}")
    return issues


def check_next_item(payload: dict, expected: dict[tuple[str, str], str | None]) -> list[str]:
    """Verify `next-item` (`item` or `--top` `items[]`) criteria."""
    if payload.get("empty"):
        return ["next-item: unexpectedly empty"]
    entries = payload["items"] if "items" in payload else [payload["item"]]
    if "items" in payload:
        return _check_entries("next-item --top", entries, expected)
    entry = entries[0]
    key = (entry["path"], _bare_name(entry["function"]))
    if key in expected:
        if "criterion" not in entry:
            return [f"next-item {key}: missing 'criterion' key (wanted {expected[key]!r})"]
        if entry["criterion"] != expected[key]:
            return [f"next-item {key}: wanted criterion {expected[key]!r}, got {entry['criterion']!r}"]
    return []


def check_worklist(payload: dict, expected: dict[tuple[str, str], str | None]) -> list[str]:
    """Verify `worklist --json` / `list_worklist` criteria across active rows."""
    return _check_entries("worklist", payload.get("active") or [], expected)


def check_mcp_payloads(profile_key: str, next_payload: dict, briefs: dict[tuple[str, str], dict],
                       worklist_payload: dict, expected: dict[tuple[str, str], str | None]) -> list[str]:
    """Verify criterion agreement across get_next_item, get_function_brief and list_worklist."""
    issues = check_next_item(next_payload, expected) + check_worklist(worklist_payload, expected)
    for (path, name), payload in briefs.items():
        issues.extend(check_brief_json(path, name, payload, expected[(path, name)]))
    return [f"{profile_key}: {issue}" for issue in issues]


# --- CLI verification -------------------------------------------------------------------

def _json_cli(box, repo: Path, *args: str) -> dict:
    return json.loads(box.run(["crapkit", *args], cwd=repo, expect=0).stdout)


def verify_cli_surfaces(box, repo: Path, expected: dict[tuple[str, str], str | None], *,
                        export_file: Path | None = None, legacy_run: int | None = None,
                        expect_field: bool = False) -> None:
    """Assert brief (text + JSON), next-item, worklist --json, and optional export match `expected`."""
    issues = []
    if export_file is not None:
        field_key = FIELD_KEY if expect_field else None
        issues.extend(check_export(export_file.read_text(encoding="utf-8"), expected, field_key=field_key))
    for path, name, _ in TARGETS:
        want = expected[(path, name)]
        brief_json = _json_cli(box, repo, "brief", path, name, "--json")
        issues.extend(check_brief_json(path, name, brief_json, want, expect_field=expect_field))
        brief_text = box.run(["crapkit", "brief", path, name], cwd=repo, expect=0).stdout
        issues.extend(check_brief_text(path, name, brief_text, want, legacy_run=legacy_run))
    issues.extend(check_next_item(_json_cli(box, repo, "next-item"), expected))
    issues.extend(check_next_item(_json_cli(box, repo, "next-item", "--top", "10"), expected))
    issues.extend(check_worklist(_json_cli(box, repo, "worklist", "--json"), expected))
    assert issues == [], "\n".join(issues)


# --- MCP verification across all harness profiles ---------------------------------------

def mcp_profiles(windows: bool = WINDOWS) -> list[profiles.Profile]:
    """Every MCP-capable harness profile runnable on this OS."""
    return [
        profile for profile in profiles.all_profiles()
        if profile.mcp and (not windows or profile.spawn["windows"] != "none")
    ]


def _discover(client: McpClient) -> dict:
    req_id = next(client.ids)
    client.send({
        "jsonrpc": "2.0",
        "id": req_id,
        "method": "server/discover",
        "params": {"_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28"}},
    })
    return client.reply(req_id)


def _handshake(client: McpClient, profile: profiles.Profile) -> dict:
    init = profile.initialize
    if init["discover_first"]:
        assert _discover(client)["error"]["code"] == -32601
    return client.initialize(init["protocol"], client=init["client_name"] or "sim")


def _tool_payload(result: dict, revision: str) -> dict:
    assert not result.get("isError"), result
    assert ("structuredContent" in result) == (revision == NEWEST), sorted(result)
    return json.loads(result["content"][0]["text"])


def _validate_result(tool_name: str, result: dict, revision: str,
                     tools: dict[str, dict], canonical: dict[str, dict]) -> dict:
    payload = _tool_payload(result, revision)
    schema = tools[tool_name].get("outputSchema") if revision == NEWEST else canonical[tool_name]
    assert schema, f"{tool_name} has no outputSchema"
    checked = result["structuredContent"] if revision == NEWEST else payload
    issues = schema_mismatches(checked, schema, tool_name)
    assert issues == [], "\n".join(issues)
    return payload


def _canonical_schemas(box, repo: Path) -> dict[str, dict]:
    """Read the 2025-06-18 outputSchemas once for validating older-revision clients' JSON text."""
    with McpClient.in_box(box, ["crapkit", "mcp"], cwd=repo) as client:
        client.initialize(NEWEST)
        return {tool["name"]: tool["outputSchema"] for tool in client.tools()}


def _drive_python_profile(profile: profiles.Profile, started: profiles.Launch, box, candidate,
                          expected: dict, canonical: dict[str, dict],
                          brief_targets: tuple[tuple[str, str], ...]) -> None:
    with McpClient(started.argv, cwd=started.cwd, env=started.env, transcript=box.transcript) as client:
        info = _handshake(client, profile)
        rev = info["protocolVersion"]
        assert info["serverInfo"] == {"name": "crapkit", "version": candidate.version}
        tools = {tool["name"]: tool for tool in client.tools()}
        next_payload = _validate_result("get_next_item", client.call("get_next_item", {"top": 10}),
                                        rev, tools, canonical)
        briefs = {
            (path, name): _validate_result("get_function_brief",
                                           client.call("get_function_brief", {"path": path, "name": name}),
                                           rev, tools, canonical)
            for path, name in brief_targets
        }
        wl_payload = _validate_result("list_worklist", client.call("list_worklist", {}),
                                      rev, tools, canonical)
    issues = check_mcp_payloads(profile.key, next_payload, briefs, wl_payload, expected)
    assert issues == [], "\n".join(issues)


def _node_call(profile: profiles.Profile, server, started: profiles.Launch, box, fixtures: Path,
               tool: str, arguments: dict, candidate) -> dict:
    env_mode = "default" if profile.spawn["env"] == "sdk-default" else "inherit"
    argv = [
        box.toolchain["node"], str(NODE_CLIENT),
        "--fixtures", str(fixtures),
        "--sdk", profile.initialize["sdk"],
        "--command", server.command,
        "--cwd", str(started.cwd),
        "--env", env_mode,
        "--call", tool,
        "--arguments", json.dumps(arguments),
    ]
    for arg in server.args:
        argv += ["--arg", arg]
    step = box.run(argv, env=None if env_mode == "default" else started.env, expect=0)
    out = json.loads(step.stdout)
    assert out["serverInfo"]["version"] == candidate.version
    assert not out["call"]["isError"], out["call"]
    return json.loads(out["call"]["content"][0]["text"])


def _drive_sdk_profile(profile: profiles.Profile, server, started: profiles.Launch, box,
                       fixtures: Path, candidate, expected: dict, brief_target: tuple[str, str],
                       canonical: dict[str, dict]) -> None:
    """Drive a TS-SDK profile through its exact pinned SDK alias (with the SDK's own AJV check)."""
    path, name = brief_target
    next_payload = _node_call(profile, server, started, box, fixtures, "get_next_item", {"top": 10}, candidate)
    brief_payload = _node_call(profile, server, started, box, fixtures,
                               "get_function_brief", {"path": path, "name": name}, candidate)
    wl_payload = _node_call(profile, server, started, box, fixtures, "list_worklist", {}, candidate)
    for tool_name, payload in (("get_next_item", next_payload), ("get_function_brief", brief_payload),
                               ("list_worklist", wl_payload)):
        assert schema_mismatches(payload, canonical[tool_name], tool_name) == []
    issues = check_mcp_payloads(f"{profile.key}[{profile.initialize['sdk']}]",
                                next_payload, {(path, name): brief_payload}, wl_payload, expected)
    assert issues == [], "\n".join(issues)


def verify_all_mcp_profiles(box, templates, repo: Path, candidate,
                            expected: dict[tuple[str, str], str | None]) -> None:
    """Every MCP profile (launched via kit.profiles.launch) and TS-SDK profile reads `expected`."""
    canonical = _canonical_schemas(box, repo)
    fixtures = profiles.sdk_fixtures(box, templates)
    all_targets = tuple((path, name) for path, name, _ in TARGETS)
    sdk_index = 0
    for idx, profile in enumerate(mcp_profiles()):
        server = profiles.parsed_doc(profile.key, repo)
        started = profiles.launch(profile, server, box, repo)
        brief_targets = all_targets if idx == 0 else (all_targets[idx % len(all_targets)],)
        _drive_python_profile(profile, started, box, candidate, expected, canonical, brief_targets)
        if profile.initialize["client"] == "ts-sdk":
            target = all_targets[sdk_index % len(all_targets)]
            sdk_index += 1
            _drive_sdk_profile(profile, server, started, box, fixtures, candidate, expected, target, canonical)


# --- record-fields hook (.pth) ----------------------------------------------------------

def venv_site_packages(box, venv_python: str) -> Path:
    code = "import sysconfig; print(sysconfig.get_path('purelib'))"
    return Path(box.run([venv_python, "-c", code], expect=0).stdout.strip())


def verify_record_fields_hook(box, repo: Path, venv_python: str) -> None:
    """Enable the in-tree adapter via one `.pth` file, run coverage, then remove `.pth` and re-read."""
    assert ADAPTER_DIR.is_dir(), f"missing in-tree adapter at {ADAPTER_DIR}"
    pth = venv_site_packages(box, venv_python) / "crapkit_test_fields.pth"
    pth.write_text(f"{ADAPTER_DIR}\n", encoding="utf-8", newline="\n")
    try:
        export_file = repo / "scored-fields.tsv"
        box.run(["crapkit", "coverage", "--export", str(export_file)], cwd=repo, expect=0)
        verify_cli_surfaces(box, repo, EXPECTED, export_file=export_file, expect_field=True)
    finally:
        pth.unlink(missing_ok=True)
    for path, name, want in TARGETS:
        brief_json = _json_cli(box, repo, "brief", path, name, "--json")
        assert check_brief_json(path, name, brief_json, want, expect_field=True) == []


# --- downgrade store verification -------------------------------------------------------

def store_schema_signature(db: Path) -> tuple[set[str], set[str], int]:
    """Table names, `functions` columns, and run count of `.crapkit/crap.sqlite`."""
    with closing(sqlite3.connect(db)) as conn:
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        columns = {row[1] for row in conn.execute("PRAGMA table_info(functions)")}
        runs = int(conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0])
    return tables, columns, runs


def verify_downgrade_read(box, repo: Path, n1: str) -> None:
    """Reinstall N-1 and verify `brief` and `worklist` read the upgraded store without migrating it."""
    db = repo / ".crapkit" / "crap.sqlite"
    before = store_schema_signature(db)
    assert "cov_reasons" in before[0] and "cov_reason" in before[1], before
    state.pip_install(box, f"crapkit[py]=={n1}")
    assert n1 in box.run(["crapkit", "--version"], expect=0).stdout
    for path, name, _ in TARGETS:
        box.run(["crapkit", "brief", path, name], cwd=repo, expect=0)
    box.run(["crapkit", "worklist"], cwd=repo, expect=0)
    assert store_schema_signature(db) == before


# --- fresh & upgrade cell runners -------------------------------------------------------

def run_fresh(box, templates, candidate, record_property) -> None:
    install = installers.pip_extra(box, "3.12")
    record_build(box, candidate, record_property)
    repo = prepare_repo(box, templates)
    export_file = repo / "scored.tsv"
    box.run(["crapkit", "coverage", "--export", str(export_file)], cwd=repo, expect=0)
    verify_cli_surfaces(box, repo, EXPECTED, export_file=export_file)
    verify_all_mcp_profiles(box, templates, repo, candidate, EXPECTED)
    verify_record_fields_hook(box, repo, install.interpreter)


def run_upgrade(box, templates, candidate, record_property) -> None:
    n1 = wheels.n_minus_1()
    record_property("n_minus_1", n1)
    state.pip_venv(box, "3.12")
    state.pip_install(box, f"crapkit[py]=={n1}")
    assert n1 in box.run(["crapkit", "--version"], expect=0).stdout
    repo = prepare_repo(box, templates)
    box.run(["crapkit", "coverage"], cwd=repo, expect=0)
    runs = _json_cli(box, repo, "runs", "--json")["runs"]
    legacy_run = runs[-1]["id"]

    state.run_line(box, repo, state.upgrade_line(PIP_EXTRA))
    record_build(box, candidate, record_property)
    verify_cli_surfaces(box, repo, EXPECTED_NULL, legacy_run=legacy_run)
    verify_all_mcp_profiles(box, templates, repo, candidate, EXPECTED_NULL)

    export_file = repo / "scored-after.tsv"
    box.run(["crapkit", "coverage", "--export", str(export_file)], cwd=repo, expect=0)
    verify_cli_surfaces(box, repo, EXPECTED, export_file=export_file)
    verify_all_mcp_profiles(box, templates, repo, candidate, EXPECTED)
    verify_downgrade_read(box, repo, n1)


# --- the four deploy cells --------------------------------------------------------------

@cell("lin-criterion-fresh", channel="pip [py] + npm", harness="26 MCP profiles",
      scenario=SCENARIOS["lin-criterion-fresh"], use_cases="criterion, record fields, MCP clients",
      os="linux", image="core", cadence="push", real_cli=False)
def test_lin_criterion_fresh(box, templates, candidate, record_property):
    run_fresh(box, templates, candidate, record_property)


@cell("win-criterion-fresh", channel="pip [py] + npm", harness="25 MCP profiles",
      scenario=SCENARIOS["win-criterion-fresh"], use_cases="criterion, record fields, MCP clients",
      os="windows", image=None, cadence="push", real_cli=False)
def test_win_criterion_fresh(box, templates, candidate, record_property):
    run_fresh(box, templates, candidate, record_property)


@cell("lin-criterion-upgrade", channel="pip [py] + npm", harness="26 MCP profiles",
      scenario=SCENARIOS["lin-criterion-upgrade"], use_cases="criterion, upgrade, downgrade, MCP clients",
      os="linux", image="core", cadence="push", real_cli=False)
def test_lin_criterion_upgrade(box, templates, candidate, record_property):
    run_upgrade(box, templates, candidate, record_property)


@cell("win-criterion-upgrade", channel="pip [py] + npm", harness="25 MCP profiles",
      scenario=SCENARIOS["win-criterion-upgrade"], use_cases="criterion, upgrade, downgrade, MCP clients",
      os="windows", image=None, cadence="push", real_cli=False)
def test_win_criterion_upgrade(box, templates, candidate, record_property):
    run_upgrade(box, templates, candidate, record_property)


# --- kit checks: repo template, planted wrong values, README, schemas -------------------

@pytest.mark.kit
def test_criterion_template_builds_a_three_lane_repo_without_config(box, templates):
    repo = repos.checkout(box, "criterion", cache=templates)

    assert (repo / "py_branch" / "decide.py").is_file()
    assert (repo / "py_stmt" / "choose.py").is_file()
    assert (repo / "src" / "empty.ts").is_file()
    assert (repo / "package-lock.json").is_file()
    assert not (repo / "crapkit.toml").exists()


@pytest.mark.kit
def test_deploy_readme_lists_all_four_criterion_cells_with_their_scenarios():
    text = DEPLOY_README.read_text(encoding="utf-8")

    for cell_id, scenario in SCENARIOS.items():
        assert f"`{cell_id}`" in text, f"tools/deploy/README.md lacks {cell_id}"
        assert scenario in text, f"tools/deploy/README.md lacks scenario for {cell_id}"


@pytest.mark.kit
def test_surface_checks_pass_expected_and_fail_on_planted_wrong_criterion():
    tsv = (
        "scope\tpath\tlong_name\tstart\tend\tcriterion\tcrapkit_test.span_lines\n"
        "py_branch\tpy_branch/decide.py\tdecide( x , y )\t1\t6\tbranch\t6\n"
        "py_stmt\tpy_stmt/choose.py\tchoose( x , y )\t1\t6\tstatement\t6\n"
        "src\tsrc/empty.ts\tempty( )\t1\t1\tinvoked\t1\n"
    )
    assert check_export(tsv, EXPECTED, field_key=FIELD_KEY) == []
    assert check_export(tsv.replace("\tbranch\t", "\tstatement\t"), EXPECTED, field_key=FIELD_KEY)
    assert check_export(tsv.replace("\t6\n", "\t9\n", 1), EXPECTED, field_key=FIELD_KEY)

    brief = {"scored": {"start": 1, "end": 6, "criterion": "branch"}, "fields": {FIELD_KEY: 6}}
    assert check_brief_json("py_branch/decide.py", "decide", brief, "branch", expect_field=True) == []
    assert check_brief_json("py_branch/decide.py", "decide", {**brief, "scored": {**brief["scored"], "criterion": "statement"}}, "branch")
    assert check_brief_json("py_branch/decide.py", "decide", {**brief, "fields": {FIELD_KEY: 99}}, "branch", expect_field=True)

    text_ok = "py_branch/decide.py:1  decide( x , y )\n  ccn 3  cov 50% (branch)  crap 4.1 vs ceiling 1\n"
    assert check_brief_text("py_branch/decide.py", "decide", text_ok, "branch") == []
    assert check_brief_text("py_branch/decide.py", "decide", text_ok.replace("(branch)", "(statement)"), "branch")

    text_old = "py_branch/decide.py:1  decide( x , y )\n  ccn 3  cov 50% (criterion not recorded: an older crapkit stored run 1; run crapkit coverage)\n"
    assert check_brief_text("py_branch/decide.py", "decide", text_old, None, legacy_run=1) == []
    assert check_brief_text("py_branch/decide.py", "decide", text_old, None, legacy_run=2)

    entries = [
        {"path": "py_branch/decide.py", "function": "decide( x , y )", "criterion": "branch"},
        {"path": "py_stmt/choose.py", "function": "choose( x , y )", "criterion": "statement"},
        {"path": "src/empty.ts", "function": "empty( )", "criterion": "invoked"},
    ]
    assert check_next_item({"empty": False, "items": entries}, EXPECTED) == []
    assert check_worklist({"active": entries}, EXPECTED) == []
    planted = [entries[0], entries[1], {**entries[2], "criterion": "statement"}]
    assert check_next_item({"empty": False, "items": planted}, EXPECTED)
    assert check_worklist({"active": planted}, EXPECTED)

    # Omitted 'criterion' key must fail even when want is None (EXPECTED_NULL).
    null_entries = [{**e, "criterion": None} for e in entries]
    omitted_entries = [{k: v for k, v in e.items() if k != "criterion"} for e in entries]
    assert check_brief_json("py_branch/decide.py", "decide", {"scored": {"criterion": None}}, None) == []
    assert check_brief_json("py_branch/decide.py", "decide", {"scored": {}}, None)
    assert check_worklist({"active": null_entries}, EXPECTED_NULL) == []
    assert check_worklist({"active": omitted_entries}, EXPECTED_NULL)
    assert check_next_item({"empty": False, "item": null_entries[0]}, EXPECTED_NULL) == []
    assert check_next_item({"empty": False, "item": omitted_entries[0]}, EXPECTED_NULL)


@pytest.mark.kit
def test_schema_mismatches_checks_nested_criterion_enum_and_fields():
    schema = {
        "type": "object",
        "required": ["scored"],
        "properties": {
            "scored": {
                "type": "object",
                "properties": {"criterion": {"type": ["string", "null"], "enum": ["branch", "statement", "invoked", None]}},
                "additionalProperties": False,
            },
            "fields": {"type": "object", "additionalProperties": {"type": ["integer", "number", "string", "boolean", "null"]}},
        },
        "additionalProperties": False,
    }
    assert schema_mismatches({"scored": {"criterion": "branch"}, "fields": {FIELD_KEY: 6}}, schema) == []
    assert schema_mismatches({"scored": {"criterion": None}}, schema) == []
    assert schema_mismatches({"scored": {"criterion": "line"}}, schema)
    assert schema_mismatches({"scored": {"criterion": "branch"}, "unexpected": 1}, schema)


@pytest.mark.kit
def test_mcp_profiles_covers_every_mcp_harness_on_linux_and_windows():
    linux_keys = {p.key for p in mcp_profiles(windows=False)}
    win_keys = {p.key for p in mcp_profiles(windows=True)}

    assert "aider" not in linux_keys
    assert "copilot-cloud-agent" in linux_keys and "copilot-cloud-agent" not in win_keys
    assert len(linux_keys) == 26 and len(win_keys) == 25


@pytest.mark.kit
def test_configure_three_lanes_splits_py_and_sets_target_and_floor(tmp_path):
    init_toml = (
        '[crapkit]\ntarget = 6\n\n'
        '[[scope]]\nname = "py_branch"\npaths = ["py_branch"]\nlanguages = ["python"]\n\n'
        '[[scope]]\nname = "py_stmt"\npaths = ["py_stmt"]\nlanguages = ["python"]\n\n'
        '[[scope]]\nname = "src"\npaths = ["src"]\nlanguages = ["typescript"]\n\n'
        '[[lane]]\nname = "py"\ncommand = "{python} -m pytest --cov --cov-branch"\n'
        'artifact = ".crapkit/cov/py.json"\nparser = "coveragepy"\nscopes = ["py_branch", "py_stmt"]\n\n'
        '[[lane]]\nname = "js"\ncommand = "npm run test -- --coverage"\n'
        'artifact = ".crapkit/cov/js/coverage-final.json"\nparser = "istanbul"\nscopes = ["src"]\n'
    )
    (tmp_path / "crapkit.toml").write_text(init_toml, encoding="utf-8", newline="\n")
    configure_three_lanes(tmp_path)
    parsed = tomllib.loads((tmp_path / "crapkit.toml").read_text(encoding="utf-8"))

    assert parsed["crapkit"]["target"] == 1 and parsed["crapkit"]["worklist_floor"] == 1
    lanes = {lane["name"]: lane for lane in parsed["lane"]}
    assert sorted(lanes) == ["js", "py-branch", "py-stmt"]
    assert "--cov-branch" in lanes["py-branch"]["command"]
    assert "--cov-branch" not in lanes["py-stmt"]["command"]
    assert lanes["py-branch"]["env"]["COVERAGE_FILE"] != lanes["py-stmt"]["env"]["COVERAGE_FILE"]


@pytest.mark.kit
def test_store_schema_signature_reads_tables_columns_and_runs(tmp_path):
    db = tmp_path / "crap.sqlite"
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("CREATE TABLE runs (id INTEGER PRIMARY KEY)")
        conn.execute("CREATE TABLE cov_reasons (id INTEGER PRIMARY KEY, name TEXT)")
        conn.execute("CREATE TABLE functions (run_id INTEGER, cov_reason INTEGER)")
        conn.execute("INSERT INTO runs (id) VALUES (1), (2)")

    tables, columns, runs = store_schema_signature(db)
    assert {"runs", "cov_reasons", "functions"} <= tables
    assert {"run_id", "cov_reason"} == columns and runs == 2

