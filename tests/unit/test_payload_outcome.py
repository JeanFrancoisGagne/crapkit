"""crapkit.payload.read_outcome: one answer to "did this command fail?".

A caller hands the reader the argv, the stdout text and the exit code. The kind
comes from stdout alone; whether the command failed comes from the kind and the
command's row of verdict exits, which verify and `rescore --gate` read from the
tables that decide them. The MCP bridge is the reader's first caller, and every
tool result it answers stays as it was.
"""
import argparse
import dataclasses
import importlib
import importlib.util
import json
import re
import subprocess
from pathlib import Path

import pytest

from crapkit import mcp_server, payload as payload_mod, verify
from crapkit.cli import _shared, parser as cli_parser, scoring
from crapkit.cli.parser import build_parser
from crapkit.errors import ConfigError, CrapkitError, GitError, InternalCheckError, ToolError
from crapkit.payload import _VERDICT_EXITS, Outcome, _verdict_codes, read_outcome

ROOT = Path(__file__).resolve().parents[2]

VERIFY = ("verify", "--repo=/home/user/repo", "--json")
GATE = ("rescore", "--gate", "--repo=/home/user/repo", "--json", "--", "src/a.py")
WORKLIST = ("worklist", "--repo=/home/user/repo", "--json")
DOCTOR = ("doctor", "--repo=/home/user/repo", "--json")
BRIEF = ("brief", "--repo=/home/user/repo", "--json", "--", "src/a.py", "f")
NEXT_ITEM = ("next-item", "--repo=/home/user/repo")
RUNS_LIST = ("runs", "list", "--repo=/home/user/repo")

ERROR = {"kind": "config", "message": "no crapkit.toml at /home/user/repo",
         "unread_files": [{"dirty": False, "path": "src/caf\\xe9.py", "reason": "rename it"}]}
GATE_PAYLOAD = {"baseline_run": 1, "exit": 6, "functions": [], "schema": 2, "status": "fail",
                "gate": {"ok": False, "judged": 1, "breaches": [{"path": "src/a.py"}]}}
CLAIMED_GATE = {"baseline_run": 1, "exit": 3, "functions": [], "schema": 2, "status": "fail",
                "gate": {"ok": False, "judged": 0, "breaches": [],
                         "unread_files": [{"dirty": True, "path": "src/caf\\xe9.py"}]}}
VERIFY_OK = {"exit": 0, "findings": [], "ok": True, "schema": 2, "status": "ok"}
VERIFY_FAIL = {"exit": 6, "findings": [{"kind": "gate_violation", "exit_code": 6}],
               "ok": False, "schema": 2, "status": "fail"}
VERIFY_CLAIMED = {"exit": 3, "ok": False, "run_id": None, "schema": 2, "status": "fail",
                  "findings": [{"kind": "unreadable_name", "exit_code": 3,
                                "path": "src/caf\\xe9.py", "scope": "src"}]}
COVERAGE_PARTIAL = {"crap_load": 12.0, "exit": 5, "files": 1, "functions": 4, "grade": "B",
                    "lane_failures": {"ui": "lane failed"}, "over_target": 1,
                    "schema": 2, "status": "error"}
DOCTOR_FAIL = {"exit": 1, "problems": ["lane 'py' names no command"], "schema": 2,
               "status": "fail", "warnings": []}
ERROR_ENVELOPE = {"error": ERROR, "exit": 3, "schema": 2, "status": "error"}
SCHEMA1_PAYLOAD = {"ok": True, "findings": [], "schema": 1}
GATE_PROSE = ("rescore", "--gate", "--repo=/home/user/repo", "--", "src/a.py")
VERIFY_PROSE = ("verify", "--repo=/home/user/repo")


def _text(payload) -> str:
    return json.dumps(payload, sort_keys=True) + "\n"


@pytest.mark.parametrize(("argv", "stdout", "code", "kind", "status", "failed"), [
    (VERIFY, _text(VERIFY_OK), 0, "payload", "ok", False),
    (VERIFY, _text(VERIFY_FAIL), 6, "payload", "fail", False),
    (("coverage", "--json"), _text(COVERAGE_PARTIAL), 5, "payload", "error", True),
    (BRIEF, _text(ERROR_ENVELOPE), 3, "error", "error", True),
    (VERIFY, "", 0, "nothing", None, False),
    (VERIFY, "", 1, "nothing", None, True),
    (VERIFY, "", 3, "nothing", None, True),
    (NEXT_ITEM, "nothing to do: every function is at or under its ceiling\n", 0, "prose", None, False),
    (GATE_PROSE, "  GATE  src/a.py:1 f  ccn 8\n", 6, "prose", None, False),
    (GATE_PROSE, "  GATE  boom\n", 5, "prose", None, True),
    (RUNS_LIST, "run   1 @ 2ffd9efede7 2026-10-05T01:08:54Z inventory verdict=-\n", 0, "prose", None, False),
    (GATE, _text(GATE_PAYLOAD), 6, "payload", "fail", False),
    (VERIFY, _text(VERIFY_CLAIMED), 3, "payload", "fail", False),
    (GATE, _text(CLAIMED_GATE), 3, "payload", "fail", False),
    (DOCTOR, _text(DOCTOR_FAIL), 1, "payload", "fail", False),
    (("doctor",), "FAIL lane 'py'\n", 1, "prose", None, False),
    (VERIFY, _text(SCHEMA1_PAYLOAD), 0, "error", "error", True),
    (VERIFY, _text(VERIFY_OK), 6, "error", "error", True),
    (("worklist", "--repo=/home/user/repo"), "", 1, "nothing", None, True),
], ids=[
    "ok-0", "verify-fail-6", "coverage-partial-5", "error-envelope-3",
    "blank-0", "blank-1", "blank-3", "next-item-prose", "gate-prose-6",
    "gate-prose-5", "runs-list-prose", "gate-6", "verify-claimed-3",
    "gate-claimed-3", "doctor-fail-1", "doctor-prose-1", "schema-1-refused", "exit-mismatch-refused",
    "worklist-text-blank-1",
])
def test_the_reader_maps_argv_stdout_and_exit_to_kind_status_and_failed(
    argv, stdout, code, kind, status, failed,
):
    outcome = read_outcome(argv, stdout, code)

    assert (outcome.kind, outcome.status, outcome.failed, outcome.exit_code) == (
        kind, status, failed, code)


def test_an_error_object_is_carried_whole():
    outcome = read_outcome(BRIEF, _text(ERROR_ENVELOPE), 3)

    assert outcome == Outcome(
        kind="error", failed=True, exit_code=3, payload=ERROR_ENVELOPE,
        error=ERROR, status="error",
    )


def test_a_payload_is_carried_and_names_no_error():
    outcome = read_outcome(GATE, _text(GATE_PAYLOAD), 6)

    assert (outcome.payload, outcome.error, outcome.status) == (GATE_PAYLOAD, None, "fail")


@pytest.mark.parametrize("stdout", ["", "  \r\n\n", "a sentence\n", "[1, 2]\n"])
def test_prose_and_nothing_carry_no_object(stdout):
    outcome = read_outcome(WORKLIST, stdout, 0)

    assert (outcome.payload, outcome.error, outcome.status) == (None, None, None)


def test_a_schema_1_payload_is_refused_by_name():
    outcome = read_outcome(VERIFY, _text(SCHEMA1_PAYLOAD), 0)

    assert (outcome.kind, outcome.status, outcome.failed) == ("error", "error", True)
    assert outcome.payload == SCHEMA1_PAYLOAD
    assert "schema 1" in outcome.error["message"]
    assert "crapkit before 0.9.0" in outcome.error["message"]


@pytest.mark.parametrize(("doc", "code", "snippets"), [
    ({"schema": 3, "status": "ok", "exit": 0}, 0, ("schema 3", "schema 2")),
    ({"status": "ok", "exit": 0}, 0, ("schema 2",)),
    ({"schema": True, "status": "ok", "exit": 0}, 0, ("schema 2",)),
    ({"schema": 2, "status": "bogus", "exit": 0}, 0, ("status", "bogus")),
    ({"schema": 2, "status": "ok", "exit": True}, 0, ("exit",)),
    ({"schema": 2, "status": "ok", "exit": 0}, 6, ("0", "6")),
], ids=["schema-3", "missing-schema", "bool-schema", "bad-status", "bool-exit", "exit-mismatch"])
def test_bad_stamps_and_exit_mismatches_are_refused(doc, code, snippets):
    outcome = read_outcome(VERIFY, _text(doc), code)

    assert (outcome.kind, outcome.status, outcome.failed, outcome.exit_code) == (
        "error", "error", True, code)
    assert outcome.payload == doc
    for snippet in snippets:
        assert snippet in outcome.error["message"]


def test_no_exit_code_rule_remains_for_json_objects():
    """A schema 2 payload with status fail at an exit its command row does not list reads as fail."""
    doc = {"exit": 42, "ok": False, "schema": 2, "status": "fail"}

    outcome = read_outcome(WORKLIST, _text(doc), 42)

    assert (outcome.kind, outcome.status, outcome.failed, outcome.exit_code) == (
        "payload", "fail", False, 42)


@pytest.mark.parametrize(("stdout", "kind", "status"), [
    ('[{"a": 1}]\n', "prose", None),
    ('{"gate": {"ok": fal\n', "prose", None),
    ('{"error": null, "exit": 0, "schema": 2, "status": "ok"}\n', "payload", "ok"),
    ('{"error": "a string", "exit": 0, "schema": 2, "status": "ok"}\n', "payload", "ok"),
    ('{"error": {"not": "an error"}, "exit": 0, "schema": 2, "status": "ok"}\n', "payload", "ok"),
    ('{"exit": 0, "gate": {"ok": true}, "schema": 2, "status": "ok"}\r\n', "payload", "ok"),
    ('{"exit": 0, "gate": {"ok": true}, "schema": 2, "status": "ok"}\n\n\n', "payload", "ok"),
    ('{"exit": 0, "gate": {"ok": true}, "schema": 2, "status": "ok"}\r\n\r\n', "payload", "ok"),
], ids=["array", "broken-object", "error-null", "error-string", "error-dict-on-ok",
        "crlf", "blank-lines", "crlf-blank-lines"])
def test_variations_read_by_what_stdout_holds(stdout, kind, status):
    outcome = read_outcome(GATE, stdout, 0)

    assert (outcome.kind, outcome.status, outcome.failed) == (kind, status, False)


@pytest.mark.parametrize(("stdout", "failed"), [
    ("not json", True), ("", True), ('[{"gate": {"ok": false}}]', True),
    (_text(GATE_PAYLOAD), False),
], ids=["prose", "nothing", "array", "payload"])
def test_a_verdict_exit_is_an_answer_only_when_it_carries_a_payload(stdout, failed):
    assert read_outcome(GATE, stdout, 6).failed is failed


# --- the verdict-exit table --------------------------------------------------

def test_verify_and_rescore_gate_read_their_rows_from_the_tables_that_decide_them():
    kinds = {row.exit for row in verify.FINDING_KINDS if row.exit is not None}

    assert _verdict_codes(VERIFY) == kinds == {3, 6, 7, 8, 9}
    assert _verdict_codes(GATE) == set(scoring.GATE_VERDICT_EXITS) == {3, 6}
    assert _verdict_codes(("ratchet", "report", "--enforce", "--json")) == {1}
    assert _verdict_codes(DOCTOR) == {1}
    assert _verdict_codes(("step-coverage", "--json")) == {1}


@pytest.mark.parametrize("argv", [
    ("rescore", "--json", "--", "src/a.py"),
    ("rescore", "--json", "--", "--gate"),
    ("ratchet", "report", "--json"),
    ("ratchet", "seed", "--enforce"),
    ("worklist", "--json"),
    ("a-command-no-table-knows", "--json"),
    (),
], ids=["rescore-without-gate", "gate-as-a-path", "report-without-enforce", "enforce-on-seed",
        "worklist", "unknown", "empty"])
def test_every_other_command_has_no_verdict_exit(argv):
    assert _verdict_codes(argv) == frozenset()


def test_the_command_is_found_after_a_program_name():
    assert _verdict_codes(("crapkit", "rescore", "--gate", "--json")) == {3, 6}


def test_a_new_finding_kind_s_exit_is_a_verify_verdict_with_no_edit_here(monkeypatch):
    row = verify.FINDING_KINDS[1]._replace(kind="test_only", exit=42)
    prose = "FAIL  test_only\n"
    assert read_outcome(VERIFY_PROSE, prose, 42).failed is True

    monkeypatch.setattr(verify, "FINDING_KINDS", (*verify.FINDING_KINDS, row))

    assert read_outcome(VERIFY_PROSE, prose, 42).failed is False
    assert read_outcome(GATE_PROSE, prose, 42).failed is True
    assert payload_mod.stamp(VERIFY, 42, False)["status"] == "fail"


def _json_commands() -> set[str]:
    (sub,) = [a for a in build_parser()._actions if isinstance(a, argparse._SubParsersAction)]
    return {name for name, parser in sub.choices.items()
            if any("--json" in action.option_strings for action in parser._actions)}


def test_every_command_that_takes_json_has_a_row():
    commands = _json_commands()

    assert "verify" in commands and "rescore" in commands
    assert commands - set(_VERDICT_EXITS) == set()


def test_only_five_rows_answer_a_nonzero_exit():
    rows = {command for command, (_needs, exits) in _VERDICT_EXITS.items() if exits()}

    assert rows == {"verify", "rescore", "ratchet", "doctor", "step-coverage"}


# --- the README pins the three rows ------------------------------------------

def _section(text: str, heading: str) -> str:
    start = text.index(heading + "\n")
    end = re.search(r"\n#{1,3} ", text[start + len(heading):])
    return text[start:start + len(heading) + end.start()] if end else text[start:]


def _table(section: str) -> dict[str, str]:
    rows = [line.split("|")[1:-1] for line in section.splitlines() if line.startswith("| ")]
    return {cells[0].strip(): cells[1].strip() for cells in rows}


def test_the_readme_exit_tables_name_each_verdict_row():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    codes = _table(_section(readme, "## Exit codes"))
    exit_1 = _table(_section(readme, "### Exit 1 means one of three things"))
    first_of = re.search(r"`verify` reports the \*\*first\*\* of ([\d, ]+) that fires", readme)

    assert _verdict_codes(VERIFY) - {3} == {int(n) for n in first_of.group(1).split(",")}
    assert "a scoped file whose name is not UTF-8" in codes["3"]
    assert "`rescore --gate`" in codes["6"]
    assert "Also a verdict" in exit_1["`ratchet report --enforce`"]
    assert "verdict" in exit_1["`doctor`"]
    assert {str(code) for code in _verdict_codes(VERIFY) | _verdict_codes(GATE)} <= set(codes)


# --- the MCP bridge reads through it ------------------------------------------

def _repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "crapkit.toml").write_text('[[scope]]\nname = "src"\npaths = ["src"]\n', encoding="utf-8")
    return root


def _call(monkeypatch, tmp_path, name, arguments, code, stdout, stderr="") -> dict:
    monkeypatch.setattr(mcp_server, "run_owned",
                        lambda argv, **_: subprocess.CompletedProcess(argv, code, stdout, stderr))
    return mcp_server._call_tool(_repo(tmp_path), name, arguments)


def test_check_gate_at_exit_6_answers_its_payload(monkeypatch, tmp_path):
    result = _call(monkeypatch, tmp_path, "check_gate", {"path": "src/a.py"}, 6, _text(GATE_PAYLOAD))

    assert result["isError"] is False
    assert result["structuredContent"] == GATE_PAYLOAD


def test_check_gate_at_exit_3_with_a_claimed_name_answers_its_verdict(monkeypatch, tmp_path):
    result = _call(monkeypatch, tmp_path, "check_gate", {"path": "src/a.py"}, 3, _text(CLAIMED_GATE))

    assert result["isError"] is False
    assert result["structuredContent"] == CLAIMED_GATE


def test_check_config_at_exit_1_with_problems_answers_its_payload(monkeypatch, tmp_path):
    result = _call(monkeypatch, tmp_path, "check_config", {}, 1, _text(DOCTOR_FAIL))

    assert result["isError"] is False
    assert result["structuredContent"] == DOCTOR_FAIL


def test_check_config_with_warn_at_exit_0_answers_ok(monkeypatch, tmp_path):
    warn = {"exit": 0, "problems": [], "schema": 2, "status": "ok",
            "warnings": ["1 tracked file(s) are in a language no scope lists"]}

    result = _call(monkeypatch, tmp_path, "check_config", {}, 0, _text(warn))

    assert result["isError"] is False
    assert result["structuredContent"] == warn


@pytest.mark.parametrize(("name", "arguments", "code"), [
    ("check_gate", {"path": "src/a.py"}, 3), ("list_worklist", {}, 1),
    ("get_trend", {}, 0), ("check_config", {}, 3),
])
def test_an_error_object_from_any_tool_is_an_error_with_structured_content(
    monkeypatch, tmp_path, name, arguments, code,
):
    doc = {"error": ERROR, "exit": code, "schema": 2, "status": "error"}
    stdout = _text(doc)

    result = _call(monkeypatch, tmp_path, name, arguments, code, stdout)

    assert result == {"content": [{"type": "text", "text": stdout}], "isError": True,
                      "structuredContent": doc}


def test_every_structured_content_validates_against_its_output_schema(monkeypatch, tmp_path):
    """Payloads, verdicts (check_gate breach, check_config FAIL) and error envelopes
    all validate against the serving tool's outputSchema."""
    jsonschema = pytest.importorskip("jsonschema")

    schemas = {entry["name"]: json.loads(json.dumps(entry["outputSchema"]))
               for entry in mcp_server.tool_listing()}
    cases = [
        ("check_gate", {"path": "src/a.py"}, 6, GATE_PAYLOAD, False),
        ("check_config", {}, 1, DOCTOR_FAIL, False),
        ("check_config", {}, 3, {"error": {"kind": "config", "message": "bad toml"},
                                 "exit": 3, "schema": 2, "status": "error"}, True),
        ("list_worklist", {}, 1, {"error": {"kind": "state", "message": "no scored run"},
                                  "exit": 1, "schema": 2, "status": "error"}, True),
    ]
    for i, (name, arguments, code, payload, is_error) in enumerate(cases):
        case_dir = tmp_path / f"case-{i}"
        case_dir.mkdir()
        result = _call(monkeypatch, case_dir, name, arguments, code, _text(payload))
        assert result["isError"] is is_error, (name, result)
        assert result["structuredContent"] == payload, (name, result)
        jsonschema.Draft202012Validator(schemas[name]).validate(result["structuredContent"])


def test_get_next_item_prose_at_exit_0_is_text_only(monkeypatch, tmp_path):
    prose = "nothing to do: every function is at or under its ceiling\n"

    result = _call(monkeypatch, tmp_path, "get_next_item", {}, 0, prose)

    assert result == {"content": [{"type": "text", "text": prose}], "isError": False}


def test_blank_stdout_at_exit_1_answers_the_stderr_text(monkeypatch, tmp_path):
    line = "crapkit: no scored run in /home/user/repo - run `crapkit coverage` first"

    result = _call(monkeypatch, tmp_path, "list_worklist", {}, 1, "", "\x1b[31m" + line + "\x1b[0m")

    assert result == {"content": [{"type": "text", "text": line}], "isError": True}


def test_no_tool_entry_carries_verdict_exits():
    assert [tool["name"] for tool in mcp_server.TOOLS if "verdict_exits" in tool] == []


# --- docs ----------------------------------------------------------------------

def _page(name: str) -> str:
    return (ROOT / "docs" / name).read_text(encoding="utf-8")


def _listed_names(page: str) -> list[str]:
    return re.findall(r"^### `(crapkit(?:\.\w+)+)`", page, flags=re.MULTILINE)


def test_every_name_the_public_api_page_lists_imports_from_the_package():
    names = _listed_names(_page("public-api.md"))

    assert {"crapkit.payload.read_outcome", "crapkit.payload.Outcome",
            "crapkit.lane_freshness.Freshness",
            "crapkit.lane_freshness.LineVerdict"} <= set(names)
    for name in names:
        module, attribute = name.rsplit(".", 1)
        assert hasattr(importlib.import_module(module), attribute), name


def test_the_public_api_page_names_each_field_and_each_kind():
    page = _page("public-api.md")
    entry = _section(page, "### `crapkit.payload.Outcome`")
    reader = _section(page, "### `crapkit.payload.read_outcome`")

    for field in (f.name for f in dataclasses.fields(Outcome)):
        assert f"`{field}`" in entry, field
    for kind in ("payload", "error", "prose", "nothing"):
        assert f"`{kind}`" in entry, kind
    assert "crapkit before 0.9.0" in reader
    assert "`exit`" in reader and "`status`" in reader


def test_the_errors_section_sends_a_wrapper_to_the_reader_with_one_example_per_kind():
    errors = _section(_page("agent-json.md"), "## Errors")

    assert "crapkit.payload.read_outcome" in errors
    assert "`status`" in errors
    for kind in ("payload", "error", "prose", "nothing"):
        assert f'kind="{kind}"' in errors, kind


def test_no_errors_example_reads_prose_or_nothing_from_a_json_argv():
    """Under --json every refusal prints an error object on stdout, so a row whose
    stdout is prose or blank can only come from a command run without it."""
    errors = _section(_page("agent-json.md"), "## Errors")
    rows = [line.split("|")[1:-1] for line in errors.splitlines()
            if line.startswith("| ") and 'kind="' in line]
    plain = [cells[0] for cells in rows if re.search(r'kind="(prose|nothing)"', cells[3])]

    assert plain, "the Errors table lost its prose and nothing rows"
    assert [argv for argv in plain if "--json" in argv] == []


# --- schema 2 stamp and error envelope via cli.parser.main -------------------

_PARTIAL_COVERAGE = {"functions": 4, "files": 1, "over_target": 1, "crap_load": 12.0,
                     "grade": "B", "lane_failures": {"ui": "lane failed"}}


def _driven_main(monkeypatch, capsys, argv: list[str], handler) -> tuple[int, str, str]:
    """Run cli.parser.main with a stubbed handler on the real command parser."""
    real_build = cli_parser.build_parser

    def stub_parser():
        top = real_build()
        (sub,) = [a for a in top._actions if isinstance(a, argparse._SubParsersAction)]
        sub.choices[argv[0]].set_defaults(func=handler)
        return top

    monkeypatch.setattr(cli_parser, "build_parser", stub_parser)
    code = cli_parser.main(argv)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _returning(body: dict, exit_code: int):
    def handler(_args):
        _shared._print_json(body)
        return exit_code
    return handler


def _raising(exc: CrapkitError):
    def handler(_args):
        raise exc
    return handler


@pytest.mark.parametrize(
    ("argv", "body", "exc", "code", "status", "error_kind"),
    [
        (["coverage", "--json"], {"functions": 2, "grade": "A"}, None, 0, "ok", None),
        (["coverage", "--json"], _PARTIAL_COVERAGE, None, 5, "error", None),
        (["coverage", "--json"], None, ToolError("every lane failed (2 of 2)"), 5, "error", "tool"),
        (["verify", "--json"], {"ok": True, "findings": []}, None, 0, "ok", None),
        (["verify", "--json"], {"ok": False, "findings": []}, None, 6, "fail", None),
        (["verify", "--json"], {"ok": False, "findings": []}, None, 7, "fail", None),
        (["verify", "--json"], {"ok": False, "findings": []}, None, 8, "fail", None),
        (["verify", "--json"], {"ok": False, "findings": []}, None, 9, "fail", None),
        (["verify", "--json"], {"ok": False, "run_id": None, "findings": [{"kind": "unreadable_name"}]},
         None, 3, "fail", None),
        (["verify", "--json"], None, ConfigError("crapkit.toml: parse error"), 3, "error", "config"),
        (["verify", "--json"], {"ok": False, "findings": []}, None, 5, "error", None),
        (["rescore", "src/a.py", "--gate", "--json"], {"gate": {"ok": True}}, None, 0, "ok", None),
        (["rescore", "src/a.py", "--gate", "--json"], {"gate": {"ok": False}}, None, 6, "fail", None),
        (["rescore", "src/a.py", "--gate", "--json"], {"gate": {"ok": False, "unread_files": []}},
         None, 3, "fail", None),
        (["ratchet", "report", "--enforce", "--json"], {"open_marks": 0}, None, 0, "ok", None),
        (["ratchet", "report", "--enforce", "--json"], {"open_marks": 2}, None, 1, "fail", None),
        (["doctor", "--json"], {"problems": [], "warnings": []}, None, 0, "ok", None),
        (["doctor", "--json"], {"problems": ["broken lane"], "warnings": []}, None, 1, "fail", None),
        (["doctor", "--json"], None, ConfigError("no crapkit.toml"), 3, "error", "config"),
    ],
    ids=[
        "coverage-0", "coverage-partial-5", "coverage-raised-5",
        "verify-0", "verify-6", "verify-7", "verify-8", "verify-9",
        "verify-claimed-3", "verify-config-raised-3", "verify-5",
        "gate-0", "gate-6", "gate-claimed-3",
        "ratchet-enforce-0", "ratchet-enforce-1",
        "doctor-0", "doctor-1", "doctor-no-config-3",
    ],
)
def test_main_stamps_status_and_exit_from_command_outcome(
    monkeypatch, capsys, argv, body, exc, code, status, error_kind,
):
    handler = _raising(exc) if exc is not None else _returning(body, code)
    got_code, out, _ = _driven_main(monkeypatch, capsys, argv, handler)
    doc = json.loads(out)

    assert (got_code, doc["schema"], doc["status"], doc["exit"]) == (code, 2, status, code)
    outcome = read_outcome(argv, out, got_code)
    expected_kind = "error" if error_kind is not None else "payload"
    assert (outcome.kind, outcome.status, outcome.failed, outcome.exit_code) == (
        expected_kind, status, status == "error", code)
    if error_kind is None:
        assert "error" not in doc
        assert outcome.error is None
        for key, value in body.items():
            assert doc[key] == value
    else:
        assert doc["error"]["kind"] == error_kind
        assert doc["error"]["message"] == str(exc)
        assert "exit" not in doc["error"]
        assert outcome.error == doc["error"]


@pytest.mark.parametrize(("exc", "expected_code", "expected_kind"), [
    (CrapkitError("no snapshot"), 1, "state"),
    (ConfigError("bad config"), 3, "config"),
    (GitError("git failed"), 4, "git"),
    (ToolError("lane died"), 5, "tool"),
    (InternalCheckError("bound broken"), 5, "internal"),
], ids=["state-1", "config-3", "git-4", "tool-5", "internal-5"])
def test_every_crapkit_error_subclass_prints_schema2_envelope_without_error_exit(
    monkeypatch, capsys, exc, expected_code, expected_kind,
):
    code, out, _ = _driven_main(monkeypatch, capsys, ["worklist", "--json"], _raising(exc))
    doc = json.loads(out)

    assert code == expected_code
    assert doc == {"schema": 2, "status": "error", "exit": expected_code,
                   "error": {"kind": expected_kind, "message": str(exc)}}


def test_doctor_no_config_and_coverage_all_lanes_failed_stamp_error(tmp_path, capsys):
    """Neither refusal can be read as an empty success."""
    code = cli_parser.main(["doctor", "--json", "--repo", str(tmp_path)])
    doc = json.loads(capsys.readouterr().out)
    assert (code, doc["schema"], doc["status"], doc["exit"], doc["error"]["kind"]) == (
        3, 2, "error", 3, "config")
    assert "exit" not in doc["error"]

    (tmp_path / "cov").mkdir()
    repo = _repo(tmp_path / "cov")
    (repo / "crapkit.toml").write_text(
        '[[scope]]\nname = "src"\npaths = ["src"]\nlanguages = ["python"]\n'
        '[[lane]]\nname = "py"\nscopes = ["src"]\ncommand = "python -c pass"\n'
        'artifact = "cov.json"\nparser = "coveragepy"\n',
        encoding="utf-8",
    )
    (repo / "src").mkdir()
    (repo / "src" / "a.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=repo, check=True)
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)

    code = cli_parser.main(["coverage", "--reuse-artifacts", "--json", "--repo", str(repo)])
    doc = json.loads(capsys.readouterr().out)
    assert (code, doc["schema"], doc["status"], doc["exit"], doc["error"]["kind"]) == (
        5, 2, "error", 5, "tool")
    assert "exit" not in doc["error"]


@pytest.mark.parametrize("argv", [
    ["worklist"],
    ["mcp"],
    ["claude-hook"],
], ids=["plain-worklist", "mcp", "claude-hook"])
def test_non_json_mcp_and_claude_hook_print_nothing_new_on_stdout(monkeypatch, capsys, argv):
    code, out, _ = _driven_main(monkeypatch, capsys, argv, lambda _args: 0)

    assert (code, out) == (0, "")


def test_stamp_reads_a_test_row_added_to_verdict_exits_with_no_edit_to_stamp(monkeypatch):
    assert payload_mod.stamp(["probe", "--json"], 42, False) == {
        "schema": 2, "status": "error", "exit": 42}

    monkeypatch.setattr(payload_mod, "_VERDICT_EXITS",
                        {**_VERDICT_EXITS, "probe": ((), lambda: frozenset({42}))})

    assert payload_mod.stamp(["probe", "--json"], 42, False) == {
        "schema": 2, "status": "fail", "exit": 42}
    assert payload_mod.stamp(["probe", "--json"], 42, True) == {
        "schema": 2, "status": "error", "exit": 42}
    assert payload_mod.stamp(["probe", "--json"], 0, False) == {
        "schema": 2, "status": "ok", "exit": 0}


def test_action_comment_renders_exit_from_schema2_error_envelope_without_error_exit():
    spec = importlib.util.spec_from_file_location(
        "crapkit_action_comment_schema2", ROOT / "tools" / "action" / "comment.py",
    )
    comment = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(comment)

    coverage_doc = {"schema": 2, "status": "error", "exit": 5,
                    "error": {"kind": "tool", "message": "every lane failed (2 of 2)\ndetail"}}
    worklist_doc = {"schema": 2, "status": "error", "exit": 1,
                    "error": {"kind": "state", "message": "no scored run\ndetail"}}
    coverage = read_outcome(["coverage", "--json"], _text(coverage_doc), 5)
    worklist = read_outcome(["worklist", "--json"], _text(worklist_doc), 1)

    assert "exit" not in coverage.error
    assert "exit" not in worklist.error
    assert comment.coverage_line(coverage) == "`crapkit coverage` exited 5: every lane failed (2 of 2)."
    assert comment.worklist_gap(worklist) == "`crapkit worklist` exited 1: no scored run."
