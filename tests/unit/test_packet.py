"""The start-editing packet, assembled from values alone.

Every builder here takes data a caller already read and returns a dict, so the
shape an agent parses can be argued about without a repo, a store, a git spawn
or a lane. The wiring that feeds them lives in cli/queue.py and is measured in
test_brief_batch.py.
"""
import base64
import shlex
from types import SimpleNamespace

import pytest

from uvx_process import as_uvx

from crapkit import packet
from crapkit.score import ScoredRow


def row(name: str = "alpha( a , b )", *, start: int = 1, end: int = 20, ccn: int = 8,
        crap: float | None = None, remedy: str = "decompose",
        scope: str = "core", path: str = "core/alpha.py") -> ScoredRow:
    return ScoredRow(scope, path, name, start, end, ccn, ccn, ccn, 18, 2, 1, 0.5,
                     "measured", float(ccn * ccn) if crap is None else crap, remedy, 0)


# --- the whole file, not the one row brief kept -------------------------------

def test_every_scored_row_in_the_file_is_published():
    rows = [row(), row("helper( a )", start=22, end=25, ccn=2, remedy="ok")]

    assert packet.file_functions(rows) == [
        {"function": "alpha( a , b )", "start": 1, "end": 20, "ccn": 8,
         "crap": 64.0, "remedy": "decompose", "occurrence": 0},
        {"function": "helper( a )", "start": 22, "end": 25, "ccn": 2,
         "crap": 4.0, "remedy": "ok", "occurrence": 0},
    ]


def test_the_file_totals_count_against_each_rows_own_ceiling():
    rows = [row(), row("helper( a )", ccn=3, scope="tools")]

    totals = packet.file_totals(rows, {"core": 6, "tools": 20}, 6)

    assert totals == {"functions": 2, "over_target": 1, "crap_load": 73.0}, \
        "9 is under the tools ceiling of 20; 64 is over core's 6"


def test_a_scope_with_no_ceiling_of_its_own_takes_the_repo_target():
    assert packet.file_totals([row(scope="unlisted")], {}, 6)["over_target"] == 1


# --- the gate rule, spelled out -----------------------------------------------

def test_the_gate_rule_names_the_ceiling_the_mark_and_what_it_binds():
    rule = packet.gate_rule(ceiling=6, mark=72.0, mark_age_days=12, diff_uncovered_max=None)

    assert rule == {"ceiling": 6, "binds": packet.GATE_BINDS, "ratchet_mark": 72.0,
                    "mark_age_days": 12, "diff_uncovered_max": None,
                    "ccn_max": None, "coverage_min": None,
                    "crap_goal": None, "ccn_goal": None, "coverage_goal": None}
    assert "changed functions only" in packet.GATE_BINDS


def test_the_age_of_a_mark_is_measured_from_the_newest_commit_in_the_history():
    key = ("core/alpha.py", "alpha( a , b )")
    events = [(0, key, "added", 72.0), (5 * packet.DAY, ("x", "y"), "added", 9.0)]

    assert packet.mark_age_days(events, key) == 5


def test_a_repaid_mark_that_came_back_is_aged_from_its_return():
    key = ("core/alpha.py", "alpha( a , b )")
    events = [(0, key, "added", 72.0), (2 * packet.DAY, key, "dropped", 72.0),
              (3 * packet.DAY, key, "added", 80.0)]

    assert packet.mark_age_days(events, key) == 0


def test_a_key_no_commit_ever_marked_has_no_age():
    assert packet.mark_age_days([(0, ("a", "b"), "added", 1.0)], ("c", "d")) is None


def test_a_repaid_mark_has_no_age():
    key = ("a", "b")
    events = [(0, key, "added", 1.0), (packet.DAY, key, "dropped", 1.0)]

    assert packet.mark_age_days(events, key) is None


# --- the lane that measures this function -------------------------------------

LANE = SimpleNamespace(name="py", command="python -m pytest", artifact="cov.json",
                       parser="coveragepy", cwd="", env=(("CI", "1"),),
                       timeout_seconds=0, scopes=("core",))


def test_the_lane_record_is_published_verbatim():
    assert packet.lane_record(LANE) == {
        "name": "py", "command": "python -m pytest", "artifact": "cov.json",
        "parser": "coveragepy", "cwd": "", "env": {"CI": "1"}, "timeout_seconds": 0}


def test_no_lane_is_null_rather_than_an_empty_record():
    assert packet.lane_record(None) is None


def test_the_lane_is_the_first_one_claiming_the_scope():
    other = SimpleNamespace(name="js", scopes=("web",))

    assert packet.lane_for("core", [other, LANE]) is LANE
    assert packet.lane_for("web", [other, LANE]) is other
    assert packet.lane_for("nobody", [other, LANE]) is None
    assert packet.lane_for(None, [other, LANE]) is None


# --- the commands an agent runs next ------------------------------------------

def test_the_commands_carry_the_path_and_the_function_filled_in():
    out = packet.commands("core/alpha.py", True)

    assert out == {
        "gate": "crapkit rescore core/alpha.py --gate",
        "scoped_tests": 'crapkit test-scoped core/alpha.py',
        "step_coverage": None,
        "verify": "crapkit verify",
        # a second `brief` re-reads the snapshot that is already stale, so the
        # field that answers `stale: true` has to be the one that writes a run
        "refresh": "crapkit coverage --reuse-unchanged",
        "refresh_writes_run": True,
    }


@pytest.mark.parametrize("step, expected", [
    (False, None),
    (True, "crapkit step-coverage core/alpha.py"),
])
def test_step_coverage_command_follows_step_flag_and_keeps_other_commands_identical(step, expected):
    before = {
        "gate": "crapkit rescore core/alpha.py --gate",
        "scoped_tests": "crapkit test-scoped core/alpha.py",
        "verify": "crapkit verify",
        "refresh": "crapkit coverage --reuse-unchanged",
        "refresh_writes_run": True,
    }
    out = packet.commands("core/alpha.py", True, step=step)

    assert out["step_coverage"] == expected
    assert "step_coverage_note" not in out
    assert {k: v for k, v in out.items() if k != "step_coverage"} == before


@pytest.mark.parametrize("os_name, path, expected", [
    ("posix", "src/a b.py", 'crapkit step-coverage "src/a b.py"'),
    ("nt", "src/a b.py", 'crapkit step-coverage "src/a b.py"'),
    ("posix", "-x.py", 'crapkit step-coverage -- "-x.py"'),
    ("nt", "-x.py", 'crapkit step-coverage -- "-x.py"'),
    ("posix", "pkg/c\u00e9.py", 'crapkit step-coverage "pkg/c\u00e9.py"'),
    ("nt", "pkg/c\u00e9.py", 'crapkit step-coverage "pkg/c\u00e9.py"'),
    ("posix", "src/$id.py", "crapkit step-coverage 'src/$id.py'"),
    ("posix", "src/%VAR%.py", "crapkit step-coverage src/%VAR%.py"),
])
def test_step_coverage_command_quotes_special_paths_through_console_command(
        monkeypatch, os_name, path, expected):
    monkeypatch.setattr(packet, "os", SimpleNamespace(name=os_name))

    assert packet.commands(path, False, step=True)["step_coverage"] == expected


@pytest.mark.parametrize("path", ["src/%VAR%.py", "src/$id.py"])
def test_step_coverage_command_uses_windows_encoded_form_for_expansion_chars(monkeypatch, path):
    monkeypatch.setattr(packet, "os", SimpleNamespace(name="nt"))
    encoded = packet.commands(path, False, step=True)["step_coverage"]

    assert encoded.startswith(packet.ENCODED_PREFIX)
    script = base64.b64decode(encoded.removeprefix(packet.ENCODED_PREFIX)).decode("utf-16le")
    assert script == (
        "$command = Get-Command crapkit -CommandType Application -TotalCount 1 -ErrorAction Stop; "
        f"$LASTEXITCODE = 1; & $command.Source 'step-coverage' '{path}'; exit $LASTEXITCODE"
    )


def test_step_coverage_command_runs_through_uvx_when_built_under_uvx(tmp_path, monkeypatch):
    as_uvx(tmp_path, monkeypatch)
    monkeypatch.setattr(packet, "os", SimpleNamespace(name="posix"))

    out = packet.commands("core/alpha.py", True, step=True)

    assert out["step_coverage"] == "uvx crapkit step-coverage core/alpha.py"


def test_an_unconfigured_scoped_test_command_is_null_and_says_why():
    out = packet.commands("core/alpha.py", False,
                          note="no [crapkit.scoped_tests] template for scope 'core'")

    assert out["scoped_tests"] is None
    assert out["scoped_tests_note"] == "no [crapkit.scoped_tests] template for scope 'core'"


def test_a_configured_command_carries_no_note():
    assert "scoped_tests_note" not in packet.commands("a.py", True)


def test_posix_commands_keep_each_path_in_one_argument(monkeypatch):
    monkeypatch.setattr(packet, "os", SimpleNamespace(name="posix"))
    path = "-a'b\\c\nd.py"
    commands = packet.commands(path, True)
    assert shlex.split(commands["scoped_tests"]) == ["crapkit", "test-scoped", "--", path]
    assert shlex.split(commands["gate"]) == ["crapkit", "rescore", "--gate", "--", path]


def test_windows_commands_quote_shell_operators_and_hide_expansion_text(monkeypatch):
    monkeypatch.setattr(packet, "os", SimpleNamespace(name="nt"))
    assert packet.commands("src/a & b.py", True)["gate"] == 'crapkit rescore "src/a & b.py" --gate'
    encoded = packet.commands("src/a'%VAR%.py", True)["scoped_tests"]
    prefix = "powershell -NoProfile -NonInteractive -EncodedCommand "
    assert encoded.startswith(prefix)
    script = base64.b64decode(encoded.removeprefix(prefix)).decode("utf-16le")
    assert script == ("$command = Get-Command crapkit -CommandType Application -TotalCount 1 -ErrorAction Stop; "
                      "$LASTEXITCODE = 1; & $command.Source 'test-scoped' 'src/a''%VAR%.py'; exit $LASTEXITCODE")


def test_windows_commands_print_a_long_flag_bare_and_quote_the_stop_parsing_token(monkeypatch):
    """The MCP server's `truncated.full` spells a tool's argv, flags included:
    `--top 50` reads as written in both shells, and `--%` would stop
    PowerShell from parsing the rest."""
    monkeypatch.setattr(packet, "os", SimpleNamespace(name="nt"))
    assert (packet.console_command(["worklist", "--top", "50", "--json", "--repo", "C:\\r"])
            == "crapkit worklist --top 50 --json --repo C:\\r")
    assert packet.console_command(["worklist", "--%"]).startswith(
        "powershell -NoProfile -NonInteractive -EncodedCommand ")


def test_windows_commands_escape_a_double_quote_for_powershell_to_pass_on(monkeypatch):
    """Windows PowerShell 5.1 escapes no quote inside a native argument, so the
    script carries the C runtime's escapes: a backslash before the quote, and
    the two backslashes before the closing quote doubled to four."""
    monkeypatch.setattr(packet, "os", SimpleNamespace(name="nt"))
    encoded = packet.console_command(["explain", "src/cls.py", 'g( s = "a\\\\" )'])
    prefix = "powershell -NoProfile -NonInteractive -EncodedCommand "
    assert encoded.startswith(prefix)
    script = base64.b64decode(encoded.removeprefix(prefix)).decode("utf-16le")
    assert script.endswith(r"""& $command.Source 'explain' 'src/cls.py' 'g( s = \"a\\\\\" )'; """
                           "exit $LASTEXITCODE")


@pytest.mark.parametrize("os_name", ["posix", "nt"])
def test_an_argument_every_shell_reads_in_double_quotes_prints_one_form_on_both_oses(
        monkeypatch, os_name):
    """A line made on Linux is pasted into cmd.exe too, which reads `'` as part
    of the argument: sh, bash, PowerShell and cmd.exe all read these double
    quotes literally."""
    monkeypatch.setattr(packet, "os", SimpleNamespace(name=os_name))

    assert packet.console_command(["explain", "pkg/cé.py", "accent"]) == 'crapkit explain "pkg/cé.py" accent'
    assert packet.commands("src/a b.py", True)["gate"] == 'crapkit rescore "src/a b.py" --gate'
    assert packet.commands("-a.py", True)["gate"] == 'crapkit rescore --gate -- "-a.py"'


def test_an_argument_sh_rewrites_in_double_quotes_keeps_the_posix_form(monkeypatch):
    monkeypatch.setattr(packet, "os", SimpleNamespace(name="posix"))

    assert (packet.console_command(["explain", "app/users.$id.tsx", "loader( )"])
            == "crapkit explain 'app/users.$id.tsx' 'loader( )'")
    assert packet.console_command(["explain", "", "a\tb"]) == "crapkit explain '' 'a\tb'"


def test_a_backslash_path_stays_bare_on_windows(monkeypatch):
    monkeypatch.setattr(packet, "os", SimpleNamespace(name="nt"))

    assert packet.console_command(["rescore", "src\\a.py", "--gate"]) == "crapkit rescore src\\a.py --gate"


def test_a_typographic_double_quote_takes_the_encoded_form_on_windows(monkeypatch):
    """PowerShell ends a double-quoted string at a typographic quote."""
    monkeypatch.setattr(packet, "os", SimpleNamespace(name="nt"))

    for quote in "“”„":
        command = packet.console_command(["explain", "src/a.py", f"f( s = {quote}x )"])
        assert command.startswith(packet.ENCODED_PREFIX), command


def test_a_packet_built_under_uvx_runs_every_command_through_uvx(tmp_path, monkeypatch):
    """uvx puts no `crapkit` on PATH. A packet a uvx run built handed its agent
    four commands, and the agent's shell answered each with 127."""
    as_uvx(tmp_path, monkeypatch)
    monkeypatch.setattr(packet, "os", SimpleNamespace(name="posix"))

    out = packet.commands("core/alpha.py", True)

    assert out["gate"] == "uvx crapkit rescore core/alpha.py --gate"
    assert out["scoped_tests"] == "uvx crapkit test-scoped core/alpha.py"
    assert out["verify"] == "uvx crapkit verify"
    assert out["refresh"] == "uvx crapkit coverage --reuse-unchanged"


def test_a_windows_packet_under_uvx_starts_uvx_and_hands_it_crapkit(tmp_path, monkeypatch):
    as_uvx(tmp_path, monkeypatch)
    monkeypatch.setattr(packet, "os", SimpleNamespace(name="nt"))

    assert packet.commands("src/a & b.py", True)["gate"] == 'uvx crapkit rescore "src/a & b.py" --gate'
    encoded = packet.commands("src/a'%VAR%.py", True)["scoped_tests"]
    script = base64.b64decode(encoded.removeprefix(packet.ENCODED_PREFIX)).decode("utf-16le")
    assert script == ("$command = Get-Command uvx -CommandType Application -TotalCount 1 -ErrorAction Stop; "
                      "$LASTEXITCODE = 1; & $command.Source 'crapkit' 'test-scoped' 'src/a''%VAR%.py'; "
                      "exit $LASTEXITCODE")


# --- regrowth: complexity that came back --------------------------------------

def hist(*ccns: int) -> list[dict]:
    return [{"run_id": i, "ccn": c} for i, c in enumerate(ccns, 1)]


def test_a_function_that_fell_and_rose_again_is_regrown():
    out = packet.regrowth(hist(12, 5, 9))

    assert out == {"regrown": True, "history": [[1, 12], [2, 5], [3, 9]]}


def test_a_function_that_only_ever_grew_is_not_regrown():
    assert packet.regrowth(hist(3, 6, 9))["regrown"] is False


def test_a_function_that_only_ever_fell_is_not_regrown():
    assert packet.regrowth(hist(12, 6, 3))["regrown"] is False


def test_one_run_of_history_is_not_a_trajectory():
    assert packet.regrowth(hist(12)) == {"regrown": False, "history": [[1, 12]]}


# --- params: the signature, parsed --------------------------------------------

def test_python_params_split_on_the_comma_and_drop_the_default():
    assert packet.params("f( a , b = 1 , c : int = 2 )") == [
        {"name": "a", "type": None}, {"name": "b", "type": None},
        {"name": "c", "type": "int"}]


def test_a_star_arg_keeps_its_star_and_loses_the_space_lizard_printed():
    assert packet.params("f( * args , ** kw )") == [
        {"name": "*args", "type": None}, {"name": "**kw", "type": None}]


def test_a_typescript_signature_reads_the_name_first_and_the_type_after():
    assert packet.params("dispatch ( a , b Record , c )") == [
        {"name": "a", "type": None}, {"name": "b", "type": "Record"},
        {"name": "c", "type": None}]


def test_an_empty_parameter_list_parses_to_nothing():
    assert packet.params("f( )") == []


def test_an_anonymous_function_still_has_its_parameter_list_read():
    """lizard names it `(anonymous) ( z )`, so the FIRST `(` is part of the name."""
    assert packet.params("(anonymous) ( z )") == [{"name": "z", "type": None}]
    assert packet.params("(anonymous) ( )") == []


def test_a_name_with_no_parentheses_is_unparseable_rather_than_a_guess():
    assert packet.params("f") == []
    assert packet.params("") == []


def test_a_nested_generic_is_one_parameter():
    assert packet.params("f( a Map<string , number> , b )") == [
        {"name": "a", "type": "Map<string , number>"}, {"name": "b", "type": None}]


# --- neighbours: the two lists gain one field each ----------------------------

RANKED = [{"files": ["core/alpha.py", "tests/test_alpha.py"], "support": 6, "confidence": 1.0},
          {"files": ["core/beta.py", "core/alpha.py"], "support": 5, "confidence": 0.8},
          {"files": ["core/beta.py", "core/gamma.py"], "support": 9, "confidence": 0.9}]


def test_coupling_keeps_its_fields_and_says_which_partner_is_a_test():
    out = packet.coupling_partners(RANKED, "core/alpha.py", lambda p: p.startswith("tests/"))

    assert out == [
        {"path": "tests/test_alpha.py", "support": 6, "confidence": 1.0, "is_test": True},
        {"path": "core/beta.py", "support": 5, "confidence": 0.8, "is_test": False}]


def test_coupling_ranks_before_it_cuts():
    out = packet.coupling_partners(RANKED, "core/alpha.py", lambda p: False, top=1)

    assert [p["path"] for p in out] == ["tests/test_alpha.py"]


@pytest.mark.parametrize("partner, is_test", [
    ("tests/test_alpha.py", True), ("core/Tests/AlphaTests.swift", True),
    ("core/alpha_test.go", True), ("core/alpha_test.py", True), ("core/alpha.spec.ts", True),
    ("core/test_deploy.sh", False), ("core/beta.py", False)])
def test_a_coupled_partner_is_a_test_by_the_rule_init_and_doctor_read(partner, is_test):
    """docs/agent-json.md: `is_test` says the partner is a test file. brief read a
    name rule of its own, which missed the Go and pytest `_test` suffix that the
    default exclude globs drop, and called core/test_deploy.sh a test while the
    scored corpus scores it as source."""
    from crapkit.cli.queue import _brief_coupling

    ranked = [{"files": ["core/alpha.py", partner], "support": 6, "confidence": 1.0}]

    assert _brief_coupling(ranked, "core/alpha.py")[0]["is_test"] is is_test


def test_a_twin_the_dup_module_did_not_flag_is_not_contained():
    twins = [{"path": "x.py", "similarity": 0.9}, {"path": "y.py", "similarity": 1.0,
                                                   "contained": True}]

    assert packet.with_contained(twins) == [
        {"path": "x.py", "similarity": 0.9, "contained": False},
        {"path": "y.py", "similarity": 1.0, "contained": True}]


# --- notes and versions -------------------------------------------------------

def test_notes_are_null_until_the_config_carries_them():
    assert packet.notes(SimpleNamespace(), SimpleNamespace()) == {"repo": None, "scope": None}


def test_notes_are_read_off_whichever_object_carries_them():
    cfg = SimpleNamespace(notes="repo rule")
    scope = SimpleNamespace(notes="scope rule")

    assert packet.notes(cfg, scope) == {"repo": "repo rule", "scope": "scope rule"}


def test_a_row_in_no_declared_scope_still_reports_the_repo_note():
    assert packet.notes(SimpleNamespace(notes="repo rule"), None) == \
        {"repo": "repo rule", "scope": None}


def test_the_versions_block_adds_the_narrowed_analysis_version_to_doctors():
    from crapkit.analyze import ANALYSIS_VERSIONS
    from crapkit.coverage_format import READER_VERSIONS

    tools = {"crapkit": "0.1.0", "lizard": "1.24.0", "python": "3.13.0"}
    py_out = packet.versions_block(tools, "core/alpha.py", "coveragepy")
    ts_out = packet.versions_block(tools, "src/app.ts", "istanbul")
    no_lane = packet.versions_block(tools, "core/alpha.py", None)

    assert py_out == {**tools, "analysis_version": {
        "languages": {"python": ANALYSIS_VERSIONS["python"]},
        "readers": {"coveragepy": READER_VERSIONS["coveragepy"]}}}
    assert ts_out == {**tools, "analysis_version": {
        "languages": {"typescript": ANALYSIS_VERSIONS["typescript"]},
        "readers": {"istanbul": READER_VERSIONS["istanbul"]}}}
    assert no_lane == {**tools, "analysis_version": {
        "languages": {"python": ANALYSIS_VERSIONS["python"]},
        "readers": {}}}


def test_the_versions_block_lists_both_languages_for_a_shared_header_suffix(monkeypatch):
    import crapkit.analyze as analyze
    from crapkit.languages import LANGUAGE_EXTENSIONS

    monkeypatch.setitem(LANGUAGE_EXTENSIONS, "objectivec", (".m", ".mm", ".h"))
    tools = {"crapkit": "0.1.0", "lizard": "1.24.0", "python": "3.13.0"}

    out = packet.versions_block(tools, "include/api.h", None)

    assert out["analysis_version"] == {
        "languages": dict(analyze.analysis_version_of("include/api.h")),
        "readers": {}}
    assert set(out["analysis_version"]["languages"]) == {"cpp", "objectivec"}


# --- source: the function's own text ------------------------------------------

TEXT = "def alpha(a):\n    return a\n\n\ndef beta(b):\n    return b\n"


def test_the_source_is_the_span_the_row_names():
    assert packet.function_source(TEXT, 5, 6) == "def beta(b):\n    return b"


def test_a_file_that_was_never_read_has_no_source():
    assert packet.function_source(None, 1, 2) is None


def test_scope_notes_come_from_the_configs_own_table():
    """The config stores per-scope notes in cfg.scope_notes, not on the Scope
    record: the packet must read the table, whatever object names the scope."""
    from types import SimpleNamespace

    from crapkit.packet import notes

    cfg = SimpleNamespace(notes=("housewide",),
                          scope_notes={"src": ("trap one", "trap two")})
    scope = SimpleNamespace(name="src", notes=None)

    assert notes(cfg, scope) == {"repo": ["housewide"],
                                 "scope": ["trap one", "trap two"]}
