"""The plugin is the distribution artifact: three skills, one hook, one MCP server.

Nothing in it is generated at install time, so drift between a manifest and the code
it points at ships silently to every machine that installed the plugin. Four pins
hold it: both manifests' version against pyproject, the one handler against its
recorded schema, the event set against the safety contract, and every skill link
against the blob URL, because `docs/lanes.md` resolves nowhere in the repo an agent
is actually working in.
"""
from __future__ import annotations

import json
import re
import shlex
import tomllib
from functools import lru_cache
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
PLUGIN = "plugin"
PLUGIN_JSON = f"{PLUGIN}/.claude-plugin/plugin.json"
MARKETPLACE_JSON = ".claude-plugin/marketplace.json"
HOOKS_JSON = f"{PLUGIN}/hooks/hooks.json"
MCP_JSON = f"{PLUGIN}/.mcp.json"
CRAPKIT_SKILL = f"{PLUGIN}/skills/crapkit/SKILL.md"
RECOVER_SKILL = f"{PLUGIN}/skills/crapkit-recover/SKILL.md"
ONBOARD_SKILL = f"{PLUGIN}/skills/crapkit-onboard/SKILL.md"
SKILLS = (CRAPKIT_SKILL, RECOVER_SKILL, ONBOARD_SKILL)

BLOB = "https://github.com/JeanFrancoisGagne/crapkit/blob/main/"
# The three tools the plugin registers: Edit and Write carry `tool_input.file_path`,
# and Bash carries `tool_input.command` (walked from the session cwd, ADR 0005).
# NotebookEdit names `notebook_path` and stays out on purpose.
TOOLS = ("Edit", "Write", "Bash")

# A page that lives in the crapkit repo and nowhere else: bare, it points an agent
# at a file the repo it is working in does not have.
_REPO_PAGE = re.compile(r"docs/[\w.-]+\.(?:md|html)|README\.md|AGENTS\.md")
_FLOOR = re.compile(r"\d+\.\d+\.\d+ or newer")
_SAME_RELEASE = "the same crapkit release as the plugin"
_LINK = re.compile(re.escape(BLOB) + r"([\w./-]+?)(?:#([\w-]+))?\)")
_HEADING = re.compile(r"^#{1,6} +(.+?)\s*$", re.MULTILINE)
_NOT_IN_SLUG = re.compile(r"[^\w\- ]")
_EXPLICIT_ANCHOR = re.compile(r'^<a id="([\w-]+)"></a>$', re.MULTILINE)


@lru_cache(maxsize=None)
def _doc(name: str) -> str:
    page = ROOT / name
    assert page.is_file(), f"{name} does not exist"
    return page.read_text(encoding="utf-8")


def _json(name: str) -> dict:
    return json.loads(_doc(name))


def _frontmatter(page: str) -> str:
    _, _, rest = _doc(page).partition("---\n")
    block, _, _ = rest.partition("\n---\n")
    assert block, f"{page} carries no frontmatter block"
    return block


def _field(page: str, key: str) -> str:
    (line,) = [ln for ln in _frontmatter(page).splitlines() if ln.startswith(f"{key}:")]
    return line.partition(":")[2].strip()


def _bare_repo_page_mentions(text: str) -> list[str]:
    """Every crapkit-repo page named without the blob URL in front of it."""
    return [m.group(0) for m in _REPO_PAGE.finditer(text)
            if not text[:m.start()].endswith(BLOB)]


# --- A1: the skill pages ------------------------------------------------------

def test_skill_links_absolute_and_descriptions_present():
    """A skill installs into ~/.claude or a plugin cache and is read from inside
    some other repo. `docs/ratchet.md` resolves there to nothing, so every repo
    page a skill names carries its full blob URL. And a skill with no description
    is a skill the model never reaches for."""
    bare = {(page, mention) for page in SKILLS
            for mention in _bare_repo_page_mentions(_doc(page))}
    assert bare == set(), "each names a crapkit repo page that does not exist where it runs"

    missing = [page for page in SKILLS if not _field(page, "description")]
    assert missing == [], "no description is no pointer"


def test_the_link_detector_sees_a_bare_reference_and_ignores_an_absolute_one():
    """Guards the test above, which passes on a detector that finds nothing."""
    assert _bare_repo_page_mentions("read `docs/lanes.md#timeouts` first") == ["docs/lanes.md"]
    assert _bare_repo_page_mentions(f"read [lanes]({BLOB}docs/lanes.md#timeouts)") == []
    assert _bare_repo_page_mentions("`README.md#exit-codes` owns it") == ["README.md"]


def _slug(heading: str) -> str:
    """GitHub's anchor form: lowered, punctuation dropped, spaces hyphenated."""
    return _NOT_IN_SLUG.sub("", heading.lower()).replace(" ", "-")


@lru_cache(maxsize=None)
def _anchors(page: str) -> frozenset[str]:
    """Each heading's slug, and each id an `<a id>` sets: a renamed heading
    keeps its old anchor that way, so the links outside the repo still land."""
    text = _doc(page)
    return (frozenset(_slug(heading) for heading in _HEADING.findall(text))
            | frozenset(_EXPLICIT_ANCHOR.findall(text)))


def _link_is_broken(path: str, anchor: str) -> bool:
    """A link with no anchor only has to name a file that exists."""
    if not (ROOT / path).is_file():
        return True
    return bool(anchor) and anchor not in _anchors(path)


def test_every_skill_link_lands_on_a_page_and_heading_that_exist():
    """An absolute URL fails silently: it 404s in a browser the agent is not
    driving. Renaming a heading in docs/ has to break here instead."""
    broken = {(page, path, anchor) for page in SKILLS
              for path, anchor in _LINK.findall(_doc(page))
              if _link_is_broken(path, anchor)}
    assert broken == set(), "each link names a page or heading the repo does not hold"


def test_the_slug_rule_matches_the_headings_it_is_pointed_at():
    """Guards the test above: a slug rule that mangles every heading also passes
    it, because the anchors then match nothing and the set comprehension is
    filtered by `anchor and ...`."""
    assert (_slug("a lane that wrote no artifact: seven causes")
            == "a-lane-that-wrote-no-artifact-seven-causes")
    assert "exit-codes" in _anchors("README.md")
    assert "reportonfailure" in _anchors("docs/lanes.md")


def test_a_renamed_heading_keeps_its_old_anchor_through_an_explicit_id():
    """The commit-gate heading on the ratchet page was renamed in 0.9.0, and
    links from other pages and other sites name its 0.4.0 anchor. No heading
    slugs to that anchor now, so only the `<a id>` line above it can hold it."""
    old = "the-commit-gate-skips-marked-functions"
    headings = {_slug(heading) for heading in _HEADING.findall(_doc("docs/ratchet.md"))}

    assert old not in headings
    assert old in _anchors("docs/ratchet.md")
    assert not _link_is_broken("docs/ratchet.md", old)


_CODE = re.compile(r"^(```|~~~).*?^\1[^\n]*$|`+[^`\n]*`+", re.MULTILINE | re.DOTALL)
_MD_LINK = re.compile(r"\]\(([^)\s]+)\)")


def _unreleased(page: str) -> str:
    """CHANGELOG's top section: the one a release publishes next."""
    return _doc(page).split("\n## ", 2)[1]


def _link_target(page: str, url: str) -> tuple[str, str] | None:
    """(repo path, anchor) a link names, or None for another site's URL."""
    if url.startswith(BLOB):
        path, _, anchor = url[len(BLOB):].partition("#")
        return path, anchor
    if re.match(r"[a-z]+:", url):
        return None
    path, _, anchor = url.partition("#")
    base = (ROOT / page).parent
    return ((base / path).resolve().relative_to(ROOT.resolve()).as_posix() if path else page), anchor


def _broken_links(page: str, text: str) -> set[tuple[str, str]]:
    targets = [_link_target(page, url) for url in _MD_LINK.findall(_CODE.sub("", text))]
    return {(page, f"{path}#{anchor}") for path, anchor in filter(None, targets)
            if path.endswith(".md") and _link_is_broken(path, anchor)}


def test_every_link_in_the_docs_lands_on_a_page_and_heading_that_exist():
    """A page linked `#analysis-version-12`, a heading no release shipped, and
    only the skill pages had their anchors checked. Every Markdown page a user
    reads, and the CHANGELOG section a release publishes, gets the same check."""
    pages = sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / "docs").glob("*.md")) + ["README.md"]
    broken = set().union(*(_broken_links(page, _doc(page)) for page in pages),
                         _broken_links("CHANGELOG.md", _unreleased("CHANGELOG.md")))
    assert broken == set(), "each link names a page or heading the repo does not hold"


def test_the_docs_link_check_skips_code_and_follows_relative_paths():
    """Guards the test above: `f[T](a)` in a code span is no link, and a
    relative link resolves against the page that holds it."""
    assert _broken_links("docs/upgrading.md", "`f[T](a):` [x](#no-such-heading)") == {
        ("docs/upgrading.md", "docs/upgrading.md#no-such-heading")}
    assert _broken_links("docs/upgrading.md", "[r](../README.md#exit-codes) [l](lanes.md)") == set()


def test_the_pytest_cause_in_the_recover_table_owns_the_pytest_section():
    """One row carried both providers and linked the vitest section alone. The
    agent that got there from a pytest lane read about @vitest/coverage-v8 and
    never saw that pytest-cov belongs to the interpreter the suite runs in."""
    rows = [line for line in _doc(RECOVER_SKILL).splitlines() if "pytest-cov" in line]

    assert rows, "the recover table stopped naming the pytest cause"
    for row in rows:
        assert f"{BLOB}docs/lanes.md#pytest)" in row, \
            f"the pytest cause links elsewhere: {row}"


def test_the_skill_pages_still_link_out_at_all():
    """Guards both link tests from the other side: a page that stopped naming any
    repo page passes the absolute-link test by saying nothing, and a link
    extractor that matches nothing passes the anchor test the same way."""
    counted = {page: len(_LINK.findall(_doc(page))) for page in SKILLS}
    assert min(counted.values()) >= 3, f"a skill page dropped its links: {counted}"
    assert sum(counted.values()) >= 13


def test_the_crapkit_description_quotes_both_strings_a_refused_commit_prints():
    """A description quoting a string nothing prints is a pointer that never fires.
    The two strings come out of two different files: the shell wrapper prints one,
    the gate itself prints the other, and an agent reading the terminal sees both."""
    from crapkit.cli import verifying

    described = _field(CRAPKIT_SKILL, "description")
    for text, quoted in ((_doc("git-hooks/pre-commit"), "commit blocked by the complexity gate"),
                         (Path(verifying.__file__).read_text(encoding="utf-8"),
                          "decompose before committing")):
        assert quoted in text, f"the gate reworded {quoted!r}"
        assert quoted in described, f"the description no longer quotes {quoted!r}"


def test_the_onboarding_skill_leads_with_the_marketplace_flow():
    """Copy-install is the fallback. The two marketplace lines come first, in
    order, or a human types the fallback and never gets the hook or the MCP
    server that only the plugin carries."""
    text = _doc(ONBOARD_SKILL)
    add = text.index("claude plugin marketplace add JeanFrancoisGagne/crapkit")
    install = text.index("claude plugin install crapkit@crapkit")
    copied = text.index("plugin/skills/")
    assert add < install < copied, "the fallback is printed before the flow it falls back from"


# --- A2: the manifests --------------------------------------------------------

def test_plugin_version_matches_pyproject():
    """One artifact, one version. A plugin.json that lags pyproject tells `doctor
    --plugin-root` the CLI is ahead when nothing moved."""
    pyproject = tomllib.loads(_doc("pyproject.toml"))
    assert _json(PLUGIN_JSON)["version"] == pyproject["project"]["version"]


def _cli_requirements() -> dict[str, str]:
    """Each manifest's description, which is where it names the CLI it spawns."""
    (listing,) = [p for p in _json(MARKETPLACE_JSON)["plugins"] if p["name"] == "crapkit"]
    return {PLUGIN_JSON: _json(PLUGIN_JSON)["description"],
            MARKETPLACE_JSON: listing["description"]}


def _drift(plugin_version: str, cli_version: str) -> list[str]:
    from crapkit.doctor import plugin_handshake

    return plugin_handshake(where="plugin", version=plugin_version, cli_version=cli_version,
                            cli_where="crapkit", protocols=("2",), supported=frozenset({"1", "2"}),
                            harness="claude", cli_upgrade="pip install --upgrade crapkit")


def test_both_manifests_ask_for_the_cli_release_doctor_accepts():
    """`doctor --plugin-root` reports any version gap between the plugin and the
    CLI as drift, and the skills run flags of their own release: the recover
    skill's `ratchet seed --baseline N` exits 2 on a 0.7.6 CLI. A manifest that
    names an older floor sends a user to a CLI the plugin cannot drive."""
    version = _json(PLUGIN_JSON)["version"]

    assert _json(PLUGIN_JSON)["name"] == "crapkit"
    assert _drift(version, "0.4.0") and not _drift(version, version)
    for name, description in _cli_requirements().items():
        assert not _FLOOR.search(description), f"{name} names an older CLI floor"
        assert _SAME_RELEASE in description, f"{name} no longer names the CLI it needs"
        assert "as context" in description, f"{name} does not say the advisory reaches the model as context"
        assert "Bash" in description, f"{name} does not name the Bash half"


def test_the_plugin_ships_the_three_skills_the_repo_holds():
    found = sorted(p.parent.name for p in (ROOT / PLUGIN / "skills").glob("*/SKILL.md"))
    assert found == ["crapkit", "crapkit-onboard", "crapkit-recover"]


def test_the_plugin_tree_holds_no_python():
    """`source: ./plugin` copies this tree into the plugin cache. A .py in it is a
    fifth crapkit source tree that never executes, and crapkit's own unscoped-source
    warning fires on it at every commit."""
    assert sorted((ROOT / PLUGIN).rglob("*.py")) == []


# --- the hook: one handler, its whole invocation in `command` ------------------

HANDLER_GOLDEN = Path(__file__).resolve().parent.parent / "goldens" / "plugin" / "hooks_handler_schema.json"


@lru_cache(maxsize=None)
def _recorded_handler() -> dict:
    """The handler schema, held in one file outside the manifest it describes.

    Claude Code ignores a field it does not recognise instead of refusing it, so
    a misspelled `async` ships a sync hook silently, and `asyncRewake: true`
    puts Claude Code in exit-2 wake mode and silently drops exit-0
    `additionalContext` JSON. The golden is what the handler fields are pinned
    against.
    """
    golden = json.loads(HANDLER_GOLDEN.read_text(encoding="utf-8"))
    assert golden["source"] in ("design-doc", "live-capture"), \
        "a schema golden with no provenance is a guess nobody can date"
    return golden["handler"]


def test_the_recorded_schema_spells_both_async_fields_the_way_the_harness_reads_them():
    """Sync handlers run strictly serially, so a snake_case guess here is a
    3.6 s pause on a 19-edit batch; `asyncRewake: true` puts Claude Code in
    exit-2 wake mode and silently drops exit-0 `additionalContext` JSON, so
    protocol 2 sets `async: true` alone without `asyncRewake`."""
    handler = _recorded_handler()

    assert {k for k in handler if "async" in k.lower()} == {"async"}
    assert handler["async"] is True
    assert "asyncRewake" not in handler


def test_hooks_json_is_the_recorded_handler_once_on_edit_write_and_bash():
    """One handler for Edit, Write and Bash, one synchronous SessionStart handler,
    and one synchronous Stop handler. Keeping a single PostToolUse handler avoids
    doubling spawns in VS Code, which drops matchers and runs every handler on every
    tool call; the file-type screen lives in `claude-hook` and `step`."""
    assert _json(HOOKS_JSON) == {"hooks": {
        "PostToolUse": [{"matcher": "|".join(TOOLS), "hooks": [_recorded_handler()]}],
        "SessionStart": [{"hooks": [{
            "type": "command",
            "command": "crapkit claude-hook --protocol 2",
            "timeout": 20,
            "statusMessage": "crapkit session notice",
        }]}],
        "Stop": [{"hooks": [{
            "type": "command",
            "command": "crapkit claude-hook --protocol 2",
            "timeout": 20,
            "statusMessage": "crapkit stop check",
        }]}],
    }}


def test_bash_matcher_requires_the_no_git_no_lizard_seam_test():
    """No-git/no-lizard gate: hooks.json may register Bash only while the seam
    test proving that a Bash call without crapkit.toml starts zero git processes
    and imports no lizard exists and is not marked skipped."""
    import ast

    matchers = {entry["matcher"] for entry in _json(HOOKS_JSON)["hooks"]["PostToolUse"]}
    if not any("Bash" in m.split("|") for m in matchers):
        return
    seam_file = ROOT / "tests" / "unit" / "test_step_tree_walk.py"
    assert seam_file.is_file(), (
        "No-git/no-lizard seam test module tests/unit/test_step_tree_walk.py is missing"
    )
    tree = ast.parse(seam_file.read_text(encoding="utf-8"))
    found = [node for node in tree.body
             if isinstance(node, ast.FunctionDef)
             and node.name == "test_bash_without_config_starts_no_git_and_imports_no_lizard"]
    assert len(found) == 1, (
        "No-git/no-lizard seam test is missing from tests/unit/test_step_tree_walk.py"
    )
    decorators = [ast.unparse(dec) for dec in found[0].decorator_list]
    assert not any("skip" in dec.lower() for dec in decorators), (
        f"No-git/no-lizard seam test must not be skipped: {decorators}"
    )


def test_the_handler_carries_its_whole_invocation_in_the_one_field_every_reader_keeps():
    """Codex, Cursor, Copilot CLI and VS Code keep `command` and drop `args`
    and `if`, and so did Claude Code before 2.1.139. A shell-form command line
    is the one form that reaches all of them whole
    (tests/unit/test_plugin_hook_readers.py replays each one)."""
    handler = _recorded_handler()

    assert not {"args", "if"} & set(handler)
    assert shlex.split(handler["command"])[0] == "crapkit"


def _committed_handlers() -> list[dict]:
    """Every handler the committed hooks.json registers, flat."""
    return [handler for event in _json(HOOKS_JSON)["hooks"].values()
            for matcher in event for handler in matcher["hooks"]]


def _spawned_subcommand(handler: dict) -> str:
    """What `crapkit <this>` a handler runs: the first word after the program
    that is not a flag."""
    return next(arg for arg in shlex.split(handler["command"])[1:] if not arg.startswith("-"))


def test_hooks_json_subcommands_exist_in_parser():
    """The pin that would have caught `claude-hook` shipping ahead of the CLI.

    The plugin and the CLI are released apart, and a handler naming a subcommand
    argparse does not have exits 2 with a usage dump, on every matching edit, on
    every machine that installed the plugin. Nothing on either side notices: the
    hook is registered, it runs, and PostToolUse reads its exit 2 as a finding.
    """
    import argparse

    from crapkit.cli.parser import build_parser

    subs = [a for a in build_parser()._actions if isinstance(a, argparse._SubParsersAction)]
    spawned = {_spawned_subcommand(h) for h in _committed_handlers()}

    assert spawned - set(subs[0].choices) == set(), \
        "hooks.json spawns a subcommand this CLI has no parser for"


def test_the_subcommand_reader_finds_the_one_the_hook_actually_spawns():
    """Guards the test above: an empty set is a subset of everything, and a
    reader that returned the `--protocol` value instead would pass it too."""
    assert {_spawned_subcommand(h) for h in _committed_handlers()} == {"claude-hook"}
    assert _spawned_subcommand({"command": "crapkit claude-hook --protocol 2"}) == "claude-hook"


def test_the_plugin_registers_post_tool_use_session_start_and_stop():
    """Exact event list pinned by contract: PostToolUse for edit/shell advisories,
    SessionStart for the session notice, and Stop for the dirty-tree gate check."""
    assert list(_json(HOOKS_JSON)["hooks"]) == ["PostToolUse", "SessionStart", "Stop"]


def _event_handlers(event: str) -> list[dict]:
    return [handler for group in _json(HOOKS_JSON)["hooks"][event] for handler in group["hooks"]]


@pytest.mark.parametrize("event,is_async", [
    ("PostToolUse", True),
    ("SessionStart", False),
    ("Stop", False),
])
def test_every_handler_stays_async_bare_exe_and_bounded(event: str, is_async: bool):
    """PostToolUse stays async so edits never wait; SessionStart and Stop are
    synchronous so the notice lands before the first edit and Stop can block once.
    Every handler spawns the bare console script under a 20 s timeout."""
    handlers = _event_handlers(event)
    assert len(handlers) == 1
    handler = handlers[0]
    assert handler["command"] == "crapkit claude-hook --protocol 2"
    assert handler["timeout"] == 20
    assert bool(handler.get("async", False)) is is_async
    # `asyncRewake: true` puts Claude Code in exit-2 wake mode and silently drops
    # exit-0 `additionalContext` JSON, so protocol 2 must never set it.
    assert "asyncRewake" not in handler
    assert not {"args", "if"} & set(handler)


# --- the MCP server -----------------------------------------------------------

def test_the_mcp_manifest_runs_the_subcommand_the_parser_defines():
    """`.mcp.json` lives under plugin/ so it never lands in project scope, where
    it would raise a scope conflict for anyone developing crapkit itself. It spawns
    the console script for the same reason the hook handlers do: bare `python` on
    Windows resolves to the WindowsApps stub and to venvs without crapkit, which
    makes a dead MCP server with no visible error."""
    import argparse

    from crapkit.cli.parser import build_parser

    servers = _json(MCP_JSON)["mcpServers"]
    assert servers == {"crapkit": {"command": "crapkit", "args": ["mcp"]}}

    subs = [a for a in build_parser()._actions if isinstance(a, argparse._SubParsersAction)]
    assert "mcp" in subs[0].choices, "the manifest launches a subcommand argparse dropped"
