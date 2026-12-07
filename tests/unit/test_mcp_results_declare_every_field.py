"""MCP tool result and schema behavior contracts.

Typed key, type and null checks for every payload and MCP outputSchema live in
tests/unit/test_agent_fields.py. This module keeps the MCP behavior checks:
ranked lane verdicts, check_gate on names that are not UTF-8, check_gate's
path-keyed ceilings map, the documented worklist example and the CHANGELOG note.
"""
import json
from pathlib import Path

import pytest

from cli_inproc_repo import (KNOTTY, add_knotty, commit_all, repo, seed_artifacts,  # noqa: F401
                             template_repo)

from crapkit import mcp_server
from crapkit.cli import main
from crapkit.gitpaths import readable
from name_bytes import NOT_UTF8_NAMES


@pytest.fixture()
def scored(repo, capsys):
    """knotty (ccn 8) measured, then edited again in the working tree so check_gate
    has a changed function over its ceiling to judge."""
    add_knotty(repo)
    commit_all(repo, "knotty")
    seed_artifacts(repo)
    assert main(["coverage", "--reuse-artifacts", "--repo", str(repo)]) == 0
    capsys.readouterr()
    with open(repo / "src" / "app.ts", "a", encoding="utf-8", newline="\n") as fh:
        fh.write(KNOTTY.replace("knotty", "knottier"))
    return repo


def _output_schema(name: str) -> dict:
    (entry,) = [t for t in mcp_server.tool_listing() if t["name"] == name]
    return entry["outputSchema"]


RANKED = [("list_worklist", {}), ("get_next_item", {}), ("get_next_item", {"top": 2}),
          ("get_function_brief", {"path": "src/app.ts", "name": "knotty"})]


@pytest.mark.parametrize(("name", "arguments"), RANKED, ids=lambda v: str(v))
def test_the_ranked_results_carry_each_lane_s_verdict_and_validate_against_their_schema(
        scored, name, arguments):
    """The edit after the run leaves every lane's verdict on the answer:
    `lanes` on list_worklist and get_next_item, the four keys on the brief's
    `lane`. A validating client accepts each answer whole; jsonschema comes
    with the accuracy extras, and test_agent_fields holds every key's types."""
    jsonschema = pytest.importorskip("jsonschema")

    result = mcp_server._call_tool(scored, name, arguments)["structuredContent"]
    schema = json.loads(json.dumps(_output_schema(name)))

    jsonschema.Draft202012Validator(schema).validate(result)
    verdicts = [result["lane"]] if name == "get_function_brief" else list(result["lanes"].values())
    assert verdicts and all({"fresh", "changed", "git_error", "state"} <= set(v) for v in verdicts)


def _check_gate_on(scored, name: str) -> dict:
    """check_gate's answer on a file written under NAME, a TypeScript body over its ceiling."""
    (scored / name).parent.mkdir(parents=True, exist_ok=True)
    (scored / name).write_text(KNOTTY, encoding="utf-8")
    return mcp_server._call_tool(scored, "check_gate", {"path": name})


@NOT_UTF8_NAMES
def test_check_gates_verdict_on_a_name_that_is_not_utf8_lists_the_escaped_path(scored):
    """The verdict on a file a scope takes: a POSIX name holding byte e9, or
    on NTFS a lone surrogate."""
    result = _check_gate_on(scored, "src/caf\udce9.ts")

    assert result["isError"] is False, result["content"][0]["text"][-600:]
    assert result["structuredContent"]["gate"]["unread_files"][0]["path"] == "src/caf\\xe9.ts"
    assert result["structuredContent"]["gate"]["unread_files"][0]["dirty"] is True


@NOT_UTF8_NAMES
def test_check_gates_verdict_on_a_name_that_is_not_utf8_carries_every_key_a_verdict_carries(scored):
    """The verdict held functions, schema and gate only, so a reader of
    baseline_run found no key on an isError false result, where every other
    check_gate answer carries one."""
    plain = mcp_server._call_tool(scored, "check_gate", {"path": "src/app.ts"})["structuredContent"]

    unread = _check_gate_on(scored, "src/caf\udce9.ts")["structuredContent"]

    assert sorted(unread) == sorted(plain)
    assert (unread["baseline_run"], unread["baseline_commit"], unread["note"]) == (
        plain["baseline_run"], plain["baseline_commit"], plain["note"])


@NOT_UTF8_NAMES
def test_check_gate_never_hands_a_name_that_is_not_utf8_to_the_cli(scored, monkeypatch):
    """A uv-built venv's launcher on Windows hands a lone surrogate on argv to the child as
    U+FFFD, so the child looked up src/caf\ufffd.ts, a file nobody named, and
    answered isError true with `does not exist`. The server decides the
    verdict itself, and no word it spawns holds the name."""
    spawned = []
    real = mcp_server.run_owned
    monkeypatch.setattr(mcp_server, "run_owned",
                        lambda argv, **kw: spawned.append(argv) or real(argv, **kw))

    result = _check_gate_on(scored, "src/caf\udce9.ts")

    assert result["isError"] is False, result["content"][0]["text"][-600:]
    assert [word for argv in spawned for word in argv if not readable(word)] == []


def test_the_changelog_names_the_windows_python_that_read_the_name_as_ufffd():
    """Only a uv-built venv's launcher hands the CLI a lone surrogate as one
    U+FFFD. Under a plain CPython, pipx or `python -m venv` install on Windows,
    0.8.0 answered with the same traceback it gave on Linux, so a line saying
    every Windows install got `does not exist` names a symptom most never saw."""
    changelog = (Path(__file__).resolve().parents[2] / "CHANGELOG.md").read_text(encoding="utf-8")
    start = changelog.index("\n## 0.8.1 ")
    detail = (Path(__file__).resolve().parents[2] / "docs/releases/0.8.1.md").read_text(encoding="utf-8")
    release = " ".join((changelog[start:changelog.index("\n## ", start + 1)] + detail).split())

    assert "On Windows it answered `isError: true`" not in release
    assert ("Under a uv-built venv on Windows, whose launcher hands the CLI such a name as "
            r"one U+FFFD, it answered `isError: true` with `src/caf\ufffd.ts does not exist`"
            ) in release


@pytest.mark.parametrize("name", ["docs/caf\udce9.md", "tools/caf\udce9.ts"],
                         ids=["no-scope-language", "outside-every-scope-path"])
@NOT_UTF8_NAMES
def test_check_gate_judges_a_name_no_scope_takes_as_any_unscoped_file(scored, name):
    """A name no scope takes is skipped, not refused. The server failed the
    gate on any existing name that is not UTF-8, scoped or not."""
    result = _check_gate_on(scored, name)

    assert result["isError"] is False, result["content"][0]["text"][-600:]
    gate = result["structuredContent"]["gate"]
    assert (gate["ok"], gate["judged"], gate["breaches"], gate["unread_files"]) == (True, 0, [], [])


def test_check_gate_ceilings_map_a_path_to_an_integer():
    ceilings = _output_schema("check_gate")["properties"]["gate"]["properties"]["ceilings"]

    assert ceilings["additionalProperties"] == {"type": "integer"}


def _documented_worklist_entry() -> dict:
    page = (Path(__file__).resolve().parents[2] / "docs" / "agent-json.md").read_text(
        encoding="utf-8")
    section = page.split("\n## `worklist`\n", 1)[1].split("\n## ", 1)[0]
    return json.loads(section.split("```json\n", 1)[1].split("```", 1)[0])["active"][0]


def test_the_worklist_example_shows_every_field_an_entry_carries(scored, capsys):
    assert main(["worklist", "--json", "--repo", str(scored)]) == 0
    entry = json.loads(capsys.readouterr().out)["active"][0]

    assert set(_documented_worklist_entry()) == set(entry)


def test_check_config_and_get_function_brief_validate_analysis_version_tables(scored):
    from crapkit.analyze import ANALYSIS_VERSIONS
    from crapkit.coverage_format import READER_VERSIONS

    jsonschema = pytest.importorskip("jsonschema")
    doctor = mcp_server._call_tool(scored, "check_config", {})["structuredContent"]
    brief = mcp_server._call_tool(
        scored, "get_function_brief", {"path": "src/app.ts", "name": "knotty"}
    )["structuredContent"]

    for name, result in (("check_config", doctor), ("get_function_brief", brief)):
        schema = json.loads(json.dumps(_output_schema(name)))
        jsonschema.Draft202012Validator(schema).validate(result)

    assert doctor["analysis_version"] == {
        "languages": dict(ANALYSIS_VERSIONS), "readers": dict(READER_VERSIONS)}
    assert "analysis_versions" not in doctor and "reader_versions" not in doctor
    assert brief["versions"]["analysis_version"] == {
        "languages": {"typescript": ANALYSIS_VERSIONS["typescript"]},
        "readers": {"istanbul": READER_VERSIONS["istanbul"]}}
    assert "analysis_versions" not in brief["versions"]
    assert "reader_versions" not in brief["versions"]
