"""Drive MCP tool calls through every harness pinned in tools/deploy/pins.toml.

Four paths cover the 17 pinned harnesses:
  model   headless harness turn against the scripted stub (profiles.SESSIONS)
  client  the harness's own MCP client API (`codex app-server`)
  sim     documented config + profiles.launch + McpClient at the profile's revision
  cli     `crapkit doctor --json` in the harness's sandbox env (Aider)
"""
from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from pathlib import Path

from kit import docsnip, profiles
from kit.mcp_client import McpClient


@dataclass(frozen=True)
class Route:
    """How one pins.toml harness carries a tool call."""
    profile: str
    path: str
    note: str = ""

    @property
    def label(self) -> str:
        return f"{self.path} ({self.note})" if self.note else self.path


@dataclass(frozen=True)
class Answer:
    """One tool call's answer: parsed payload (or raw text), isError where exposed, path name."""
    payload: dict | str
    is_error: bool | None
    path: str
    text: str = ""
    exit_code: int | None = None


@dataclass(frozen=True)
class Row:
    """One cell derived from tools/deploy/pins.toml's [harness.*] table."""
    cell_id: str
    harness: str
    state: str
    image: str
    cadence: str


PATHS: dict[str, Route] = {
    "claude-code": Route("claude-code", "model"),
    "codex": Route("codex", "client"),
    "cursor-agent": Route("cursor", "sim"),
    "omp": Route("oh-my-pi", "sim"),
    "opencode": Route("opencode", "model"),
    "copilot-cli": Route("copilot-cli", "model"),
    "cline": Route("cline", "model"),
    "continue": Route("continue", "model"),
    "crush": Route("crush", "model"),
    "goose": Route("goose", "model"),
    "junie": Route("junie", "model"),
    "gemini-cli": Route("gemini-cli", "model"),
    "amp": Route("amp", "sim"),
    "claude-agent-sdk": Route("claude-agent-sdk", "sim"),
    "claude-agent-sdk-py": Route("claude-agent-sdk", "sim", "borrows claude-agent-sdk"),
    "vscode-test-electron": Route("vscode-copilot", "sim"),
    "aider": Route("aider", "cli"),
}

# Keys a harness's own model adds to each call, which the harness forwards to crapkit.
CLIENT_ARGS: dict[str, dict] = {"gemini-cli": {"wait_for_previous": False}}
CLI_TOOLS: dict[str, tuple[str, ...]] = {"check_config": ("doctor", "--json")}


class AppServer(McpClient):
    """`codex app-server`: JSON-RPC over stdio, the same framing an MCP client uses."""

    def start_thread(self, cwd: Path) -> dict:
        self.request("initialize", {"clientInfo": {"name": "deploy-cell", "version": "1"}})
        self.notify("initialized")
        return self.request("thread/start", {"cwd": str(cwd)})["thread"]

    def call_tool(self, thread: str, tool: str, arguments: dict) -> dict:
        return self.request("mcpServer/tool/call",
                            {"server": "crapkit", "tool": tool, "threadId": thread, "arguments": arguments})


def path_label(harness: str) -> str:
    """The cell's `path` property: path name, plus any borrowed-profile note."""
    return PATHS[harness].label


def missing_paths(pins: dict) -> list[str]:
    """Pinned harness keys that PATHS lacks, sorted."""
    return sorted(set(pins["harness"]) - set(PATHS))


def rows(pins: dict) -> list[Row]:
    """Turn pins.toml's [harness.*] table into the fresh and upgrade cell rows."""
    found: list[Row] = []
    for harness, spec in pins["harness"].items():
        image = spec["image"]
        cadence = "push" if image == "core" else "nightly"
        found.append(Row(f"lin-provider-{harness}", harness, "fresh", image, cadence))
        found.append(Row(f"lin-up-provider-{harness}", harness, "upgrade", image, cadence))
    return found


def _join_content(content) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(part.get("text", "") for part in content or [] if isinstance(part, dict))


def _parsed_answer(text: str, *, is_error: bool | None, path: str,
                   exit_code: int | None = None, structured=None) -> Answer:
    parsed = structured if isinstance(structured, dict) else profiles.result_json(text)
    payload: dict | str = parsed if isinstance(parsed, dict) else text
    raw = text or (json.dumps(structured) if isinstance(structured, dict) else "")
    return Answer(payload=payload, is_error=is_error, path=path, text=raw, exit_code=exit_code)


def _mcp_answer(result: dict, path: str) -> Answer:
    text = _join_content(result.get("content"))
    return _parsed_answer(text, is_error=bool(result.get("isError", False)),
                          path=path, structured=result.get("structuredContent"))


def _content_blocks(item: dict) -> list[dict]:
    content = item.get("content")
    return [block for block in content if isinstance(block, dict)] if isinstance(content, list) else []


def _anthropic_blocks(body: dict) -> list[dict]:
    messages = body.get("messages") or []
    return [block for item in messages if isinstance(item, dict)
            for block in _content_blocks(item) if block.get("type") == "tool_result"]


def _anthropic_entries(bodies: list[dict]) -> list[tuple[str, bool]]:
    """Ordered (text, is_error) pairs keyed by tool_use_id so identical replies stay distinct."""
    seen: dict[str, tuple[str, bool]] = {}
    for body in bodies:
        for index, block in enumerate(_anthropic_blocks(body)):
            key = block.get("tool_use_id") or f"idx-{index}"
            seen[key] = (_join_content(block.get("content")), bool(block.get("is_error", False)))
    return list(seen.values())


def _openai_item_entry(item: dict) -> tuple[str, str] | None:
    if item.get("role") == "tool" and item.get("tool_call_id"):
        return item["tool_call_id"], _join_content(item.get("content"))
    if item.get("type") == "function_call_output" and item.get("call_id"):
        return item["call_id"], _join_content(item.get("output"))
    return None


def _body_dict_items(body: dict) -> list[dict]:
    items = body.get("messages") or body.get("input") or []
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []


def _openai_entries(bodies: list[dict]) -> list[tuple[str, None]]:
    """Ordered (text, None) pairs keyed by call id so identical replies stay distinct."""
    seen: dict[str, str] = {}
    for body in bodies:
        for item in _body_dict_items(body):
            entry = _openai_item_entry(item)
            if entry is not None:
                seen[entry[0]] = entry[1]
    return [(text, None) for text in seen.values()]


def _gemini_output(response) -> str:
    output = response.get("output") if isinstance(response, dict) else None
    return output if isinstance(output, str) else json.dumps(response)


def _gemini_parts(item: dict) -> list[str]:
    parts = item.get("parts") or []
    return [_gemini_output(part["functionResponse"].get("response"))
            for part in parts if isinstance(part, dict) and "functionResponse" in part]


def _gemini_body_outputs(body: dict) -> list[str]:
    contents = body.get("contents") or []
    return [output for item in contents if isinstance(item, dict) for output in _gemini_parts(item)]


def _gemini_entries(bodies: list[dict]) -> list[tuple[str, None]]:
    best = max((_gemini_body_outputs(body) for body in bodies), key=len, default=[])
    return [(text, None) for text in best]


def _model_entries(kind: str, bodies: list[dict]) -> list[tuple[str, bool | None]]:
    if kind == "anthropic":
        return _anthropic_entries(bodies)
    entries = _gemini_entries(bodies) if kind == "gemini" else _openai_entries(bodies)
    return entries or [(text, None) for text in profiles.tool_results(bodies)]


def _clear_claude_local(box, repo: Path) -> None:
    """Remove an earlier local crapkit registration so a second session in the same box adds cleanly."""
    config_dir = box.env.get("CLAUDE_CONFIG_DIR")
    if config_dir and (Path(config_dir) / ".claude.json").is_file():
        box.run(["claude", "mcp", "remove", "-s", "local", "crapkit"], cwd=repo)


def _clear_copilot_mcp_cache(box) -> None:
    """Disable Copilot CLI's MCP tool snapshot cache and drop any cached snapshot before a session.

    After `uv tool upgrade` changes crapkit's tools/list output, a cached snapshot from the
    pre-upgrade session makes Copilot reject tool calls with 'MCP snapshot changed while
    verifying cached tools'. Keep COPILOT_CACHE_HOME/pkg intact.
    """
    box.env["COPILOT_MCP_TOOL_CACHE"] = "false"
    cache_home = box.env.get("COPILOT_CACHE_HOME")
    if cache_home:
        shutil.rmtree(Path(cache_home) / "mcp-tools", ignore_errors=True)


def _call_model(box, harness: str, route: Route, repo: Path, calls: list[tuple[str, dict]]) -> list[Answer]:
    if harness == "claude-code":
        _clear_claude_local(box, repo)
    elif harness == "copilot-cli":
        _clear_copilot_mcp_cache(box)
    prepared = [(tool, {**arguments, **CLIENT_ARGS.get(harness, {})}) for tool, arguments in calls]
    kind = profiles.SESSIONS[route.profile][0]
    script, bodies, _ = profiles.stub_session(box, repo, route.profile, prepared)
    assert len(script.called) == len(calls), (script.called, script.crapkit_tools())
    entries = _model_entries(kind, bodies)
    assert len(entries) == len(calls), (len(entries), len(calls), entries)
    return [_parsed_answer(text, is_error=flag, path=route.path) for text, flag in entries]


def _call_client(box, _harness: str, route: Route, repo: Path, calls: list[tuple[str, dict]]) -> list[Answer]:
    server = profiles.parsed_doc(route.profile, repo)
    box.run(["codex", "mcp", "add", "crapkit", "--", *server.argv], cwd=repo, expect=0)
    with AppServer.in_box(box, ["codex", "app-server"], cwd=repo) as app:
        thread = app.start_thread(repo)["id"]
        return [_mcp_answer(app.call_tool(thread, tool, arguments), route.path) for tool, arguments in calls]


def _discover(client: McpClient) -> None:
    request_id = next(client.ids)
    client.send({"jsonrpc": "2.0", "id": request_id, "method": "server/discover",
                 "params": {"_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28"}}})
    client.reply(request_id)


def _call_sim(box, _harness: str, route: Route, repo: Path, calls: list[tuple[str, dict]]) -> list[Answer]:
    profile = profiles.load(route.profile)
    server = profiles.doc_server(box, repo, route.profile)
    started = profiles.launch(profile, server, box, repo)
    box.transcript.note(f"{route.profile} ({started.rule}): {started.argv} in {started.cwd}")
    init = profile.initialize
    with McpClient(started.argv, cwd=started.cwd, env=started.env, transcript=box.transcript) as client:
        if init["discover_first"]:
            _discover(client)
        client.initialize(init["protocol"], client=init["client_name"] or "crapkit-deploy-kit")
        return [_mcp_answer(client.call(tool, arguments), route.path) for tool, arguments in calls]


def _call_cli(box, _harness: str, route: Route, repo: Path, calls: list[tuple[str, dict]]) -> list[Answer]:
    profile = profiles.load(route.profile)
    server = profiles.doc_server(box, repo, route.profile)
    env = profiles.launch_env(profile, server, box)
    answers: list[Answer] = []
    for tool, arguments in calls:
        target = Path(arguments["repo"]) if arguments.get("repo") else repo
        step = box.run(["crapkit", *CLI_TOOLS[tool]], cwd=target, env=env)
        answers.append(_parsed_answer(step.stdout, is_error=None, path=route.path, exit_code=step.exit))
    return answers


_DRIVERS = {"model": _call_model, "client": _call_client, "sim": _call_sim, "cli": _call_cli}


def call_tools(box, harness: str, repo: Path, calls: list[tuple[str, dict]]) -> list[Answer]:
    """Run `calls` of (tool, arguments) through `harness` wired to `repo`."""
    route = PATHS[harness]
    return _DRIVERS[route.path](box, harness, route, repo, calls)


def _transitive_deps(packages: dict[str, dict], root_key: str) -> set[str]:
    """Every dependency reachable from `root_key` in a package-lock.json packages map."""
    found: set[str] = set()
    queue = list(packages.get(root_key, {}).get("dependencies", ()))
    while queue:
        name = queue.pop()
        if name not in found:
            found.add(name)
            queue.extend(packages.get(f"node_modules/{name}", {}).get("dependencies", ()))
    return found


def install_mismatched_provider(box, templates, repo: Path, alias: str = "coverage-v8-4") -> str:
    """Install the pre-locked `alias` (@vitest/coverage-v8 from another major) into `repo` offline.

    `npm i -D --offline @vitest/coverage-v8@4.1.0` asks the cache for transitive packuments
    like @vitest/utils that only `npm ci` (tarballs only) cached in the image. Copy the
    already-installed package and its missing transitive deps from npm-fixtures instead, and
    record the version in package.json so doctor, coverage, and the printed `npm i -D` fix
    all see a real installed provider.
    """
    fixtures = profiles.sdk_fixtures(box, templates)
    lock = json.loads((fixtures / "package-lock.json").read_text(encoding="utf-8"))
    source = fixtures / "node_modules" / alias
    provider = json.loads((source / "package.json").read_text(encoding="utf-8"))["version"]
    node_modules = repo / "node_modules"
    shutil.copytree(source, node_modules / "@vitest" / "coverage-v8", dirs_exist_ok=True)
    for dep in sorted(_transitive_deps(lock["packages"], f"node_modules/{alias}")):
        src = fixtures / "node_modules" / Path(*dep.split("/"))
        dst = node_modules / Path(*dep.split("/"))
        if src.is_dir() and not dst.exists():
            shutil.copytree(src, dst)
    pkg_path = repo / "package.json"
    pkg = json.loads(pkg_path.read_text(encoding="utf-8"))
    pkg.setdefault("devDependencies", {})["@vitest/coverage-v8"] = provider
    pkg_path.write_text(json.dumps(pkg, indent=2) + "\n", encoding="utf-8")
    return provider


def upgrading_provider_paragraphs(base: Path | None = None) -> list[str]:
    """Paragraphs in docs/upgrading.md's 0.9.0 sections naming @vitest/coverage-v8 and doctor's exit 1."""
    text = ((base or docsnip.root()) / "docs" / "upgrading.md").read_text(encoding="utf-8")
    section = text.split("\n## 0.8.1 to 0.9.0, in order\n", 1)[1].split("\n## 0.8.0 to 0.8.1, in order\n", 1)[0]
    return [part for part in section.split("\n\n")
            if "@vitest/coverage-v8" in part and "exits 1 where 0.8.x exited 0" in part]
