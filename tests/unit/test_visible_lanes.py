"""A lane with role = "held_out" runs only by name, into a run no agent reader picks.

`Config.visible_lanes` is every lane without that role, in declaration order. A
bare `coverage` and every `verify` run those lanes; `coverage --lane NAME` looks
NAME up among every lane and writes a run of kind held_out when NAME is held
out. Any other role value is refused at load, naming the lane, the key, the
value and the one value the schema allows.

Every agent-facing reader reads the visible lanes too: dark lines, the packet's
lane record, explain's test ids and the report banner. Plain `doctor` and `runs`
show every lane and run; `--visible-only`, which check_config and list_runs
send, leaves the held-out ones out.
"""
import ast
import json
import re
from pathlib import Path

import pytest

from cli_inproc_repo import commit_all, istanbul, repo, seed_artifacts, template_repo  # noqa: F401

from crapkit import config_contract
from crapkit.cli import main, reports
from crapkit.cli.parser import build_parser
from crapkit.config import Lane, load_config_text
from crapkit.errors import ConfigError
from crapkit.lane_freshness import proof_parts
from crapkit.mcp_server import TOOLS, build_argv
from crapkit.store import SnapshotStore, is_trusted
from crapkit.uncovered import load_uncovered, missing_by_path

SRC = Path(__file__).resolve().parents[2] / "src" / "crapkit"

SCOPE = '[[scope]]\nname = "src"\npaths = ["src"]\nlanguages = ["python"]\n'


def _lane(name: str, role: str | None = None) -> str:
    line = f'role = {role}\n' if role is not None else ""
    return (f'\n[[lane]]\nname = "{name}"\ncommand = "run"\nartifact = "{name}.json"\n'
            f'parser = "coveragepy"\nscopes = ["src"]\n{line}')


# --- the key at load ------------------------------------------------------------

@pytest.mark.parametrize("lanes, visible, every", [
    (_lane("unit"), ["unit"], ["unit"]),
    (_lane("unit") + _lane("hidden", '"held_out"'), ["unit"], ["unit", "hidden"]),
    (_lane("hidden", '"held_out"') + _lane("unit") + _lane("lint"), ["unit", "lint"],
     ["hidden", "unit", "lint"]),
], ids=["no-role", "held-out-left-out", "held-out-first-keeps-order"])
def test_visible_lanes_leave_out_every_held_out_lane_in_declaration_order(lanes, visible, every):
    cfg = load_config_text(SCOPE + lanes)

    assert [lane.name for lane in cfg.visible_lanes] == visible
    assert [lane.name for lane in cfg.lanes] == every


def test_a_lane_without_a_role_reads_as_the_empty_role():
    cfg = load_config_text(SCOPE + _lane("unit") + _lane("hidden", '"held_out"'))

    assert [lane.role for lane in cfg.lanes] == ["", "held_out"]


@pytest.mark.parametrize("value, shown", [('"hidden"', "'hidden'"), ("1", "1")], ids=["hidden", "one"])
def test_any_other_role_is_refused_naming_the_lane_key_value_and_the_allowed_value(value, shown):
    with pytest.raises(ConfigError) as refused:
        load_config_text(SCOPE + _lane("tests", value))

    assert refused.value.exit_code == 3
    assert str(refused.value) == f"crapkit.toml.lane 'tests'.role: unsupported value {shown}; expected ['held_out']"


def test_a_scope_only_held_out_lanes_measure_loads_and_owes_no_lane():
    """Question 2: such a scope is allowed; doctor names it, load does not refuse."""
    text = (SCOPE + '[[scope]]\nname = "extra"\npaths = ["extra"]\nlanguages = ["python"]\n'
            + _lane("unit") + _lane("hidden", '"held_out"').replace('scopes = ["src"]', 'scopes = ["src", "extra"]'))

    cfg = load_config_text(text)

    assert [lane.name for lane in cfg.visible_lanes] == ["unit"]
    assert cfg.lane_less_scopes == ()


# --- the reuse proof --------------------------------------------------------------

@pytest.mark.parametrize("inputs", [(), ("src",)], ids=["tree-proof", "inputs-proof"])
def test_the_role_rides_in_the_lane_table_digest_of_both_proof_kinds(tmp_path, inputs):
    (tmp_path / "crapkit.toml").write_text(SCOPE, encoding="utf-8")
    lane = Lane("hidden", "run", "hidden.json", "coveragepy", ("src",), inputs=inputs)

    plain = proof_parts(tmp_path, lane, "c0ffee")
    held = proof_parts(tmp_path, lane._replace(role="held_out"), "c0ffee")

    assert plain["kind"] == held["kind"] == ("inputs" if inputs else "tree")
    assert plain["lane"] != held["lane"]
    assert {k: v for k, v in plain.items() if k != "lane"} == {k: v for k, v in held.items() if k != "lane"}


# --- coverage and verify, in process over the template repo ------------------------

HIDDEN = '\n[[lane]]\nname = "hidden"\ncommand = "python -c pass"\nartifact = "coverage/hidden.json"\n' \
         'parser = "istanbul"\nscopes = ["src"]\nrole = "held_out"\n'


@pytest.fixture()
def held(repo):
    """The template's lanes unit (src) and ui (web), plus hidden (src), held out,
    with each lane's artifact in place for --reuse-artifacts."""
    with open(repo / "crapkit.toml", "a", encoding="utf-8", newline="\n") as fh:
        fh.write(HIDDEN)
    commit_all(repo, "hold out a lane")
    seed_artifacts(repo)
    istanbul(repo, "coverage/hidden.json", "src/app.ts", {"dispatch": (1, 13, 1), "plain": (13, 20, 2)})
    return repo


def run(argv: list[str], repo, capsys) -> tuple[int, str, str]:
    code = main([*argv, "--reuse-artifacts", "--repo", str(repo)])
    out = capsys.readouterr()
    return code, out.out, out.err


def stored(repo) -> list[dict]:
    return SnapshotStore(repo / ".crapkit" / "crap.sqlite").list_runs(held_out=True)


def test_bare_coverage_runs_the_visible_lanes_and_writes_a_trusted_coverage_run(held, capsys):
    code, out, err = run(["coverage", "--json"], held, capsys)

    summary = json.loads(out)
    assert code == 0, err
    assert (summary["kind"], sorted(summary["lanes"])) == ("coverage", ["ui", "unit"])
    assert "hidden" not in out + err
    assert is_trusted(stored(held)[-1])


def test_coverage_lane_hidden_writes_a_held_out_run_with_its_provenance(held, capsys):
    code, out, err = run(["coverage", "--lane", "hidden", "--json"], held, capsys)

    summary = json.loads(out)
    assert code == 0, err
    assert (summary["kind"], list(summary["lanes"])) == ("held_out", ["hidden"])
    assert [run["kind"] for run in stored(held)] == ["held_out"]
    assert SnapshotStore(held / ".crapkit" / "crap.sqlite").list_runs() == []


def test_the_held_out_run_text_opens_by_naming_the_lane_agents_never_read(held, capsys):
    code, out, _ = run(["coverage", "--lane", "hidden"], held, capsys)

    lines = out.splitlines()
    assert code == 0
    assert lines[0] == "held-out run (lane hidden; agents never read it)"
    assert lines[-1].endswith("runs lists it; no agent reader reads it")


def test_a_failing_held_out_lane_still_writes_a_held_out_run_and_exits_5(held, capsys):
    (held / "coverage" / "hidden.json").unlink()

    code, out, err = run(["coverage", "--lane", "hidden", "--json"], held, capsys)

    summary = json.loads(out)
    assert code == 5, err
    assert (summary["kind"], list(summary["lane_failures"])) == ("held_out", ["hidden"])
    assert [run["kind"] for run in stored(held)] == ["held_out"]


def test_its_text_form_names_the_failed_lane_after_the_opening(held, capsys):
    (held / "coverage" / "hidden.json").unlink()

    code, out, _ = run(["coverage", "--lane", "hidden"], held, capsys)

    assert code == 5
    assert out.splitlines()[0] == "held-out run (lane hidden; agents never read it)"
    assert "  lane 'hidden' FAILED: " in out


def test_a_visible_lane_by_name_stays_partial(held, capsys):
    code, out, _ = run(["coverage", "--lane", "unit", "--json"], held, capsys)

    assert code == 0
    assert json.loads(out)["kind"] == "partial"


def test_a_lane_name_no_lane_carries_is_refused(held, capsys):
    code, _, err = run(["coverage", "--lane", "ghost"], held, capsys)

    assert code == 3
    assert "no lane named 'ghost'" in err


def test_verify_runs_the_visible_lanes_and_never_the_held_out_one(held, capsys):
    assert run(["coverage"], held, capsys)[0] == 0
    (held / "coverage" / "hidden.json").unlink()

    code, out, err = run(["verify", "--json"], held, capsys)

    payload = json.loads(out)
    assert code == 0, err
    assert payload["findings"] == []
    assert "hidden" not in out + err


def test_the_no_baseline_line_names_only_the_visible_lanes_a_partial_run_went_without(held, capsys):
    assert run(["coverage", "--lane", "unit"], held, capsys)[0] == 0
    assert run(["coverage", "--lane", "hidden"], held, capsys)[0] == 0

    code, _, err = run(["verify"], held, capsys)

    assert code == 1
    assert "run 1 is partial, measured without lane ui (" in err, err


# --- agent-facing readers read the visible lanes ------------------------------------

def _config(repo):
    return load_config_text((repo / "crapkit.toml").read_text(encoding="utf-8"), root=repo)


def _write_config(repo, text: str, message: str) -> None:
    (repo / "crapkit.toml").write_text(text, encoding="utf-8", newline="\n")
    commit_all(repo, message)


def test_missing_by_path_keeps_dark_a_line_only_the_held_out_lane_ran(held):
    istanbul(held, "coverage/unit.json", "src/app.ts", {"dispatch": (1, 13, 2), "plain": (13, 20, 1)},
             dead=(7,))
    cfg = _config(held)

    with_hidden = missing_by_path(held, cfg)
    (held / "coverage" / "hidden.json").unlink()

    assert with_hidden["src/app.ts"] == {7}
    assert with_hidden == missing_by_path(held, cfg)


def test_brief_names_the_visible_lane_when_a_held_out_one_is_declared_first(repo, capsys):
    text = (repo / "crapkit.toml").read_text(encoding="utf-8")
    first = text.index("\n[[lane]]")
    hidden = HIDDEN.replace('command = "python -c pass"', 'command = "python hidden_suite.py"')
    _write_config(repo, text[:first] + hidden + text[first:], "hold out a lane, declared first")
    seed_artifacts(repo)
    istanbul(repo, "coverage/hidden.json", "src/app.ts", {"dispatch": (1, 13, 1), "plain": (13, 20, 2)})
    assert run(["coverage"], repo, capsys)[0] == 0

    lane = cli_json(["brief", "src/app.ts", "dispatch"], repo, capsys)["lane"]

    declared = _config(repo).lanes
    unit = next(lane for lane in declared if lane.name == "unit")
    assert declared[0].name == "hidden"
    assert (lane["name"], lane["command"], lane["cwd"], lane["env"]) == (
        "unit", unit.command, unit.cwd, dict(unit.env))


@pytest.mark.parametrize("module", ["packet.py", "score.py", "uncovered.py"])
def test_the_readers_handed_a_lane_list_never_read_the_role(module):
    assert re.search(r"\brole\b", (SRC / module).read_text(encoding="utf-8")) is None


# The reads this slot moved to cfg.visible_lanes. A `.lanes` attribute, or a
# getattr fallback spelling "lanes", inside one of them reads every declared lane.
MOVED = {"uncovered.py": ("_lane_artifacts", "lane_views", "_blackout", "load_uncovered"),
         "cli/queue.py": ("_packet_context",),
         "cli/reports.py": ("_contexts_for_path", "_report_lanes")}


def _every_lane_reads(fn: ast.FunctionDef) -> list[int]:
    return [node.lineno for node in ast.walk(fn)
            if (isinstance(node, ast.Attribute) and node.attr == "lanes")
            or (isinstance(node, ast.Constant) and node.value == "lanes")]


@pytest.mark.parametrize("module, names", sorted(MOVED.items()))
def test_no_agent_facing_reader_reads_every_declared_lane(module, names):
    tree = ast.parse((SRC / module).read_text(encoding="utf-8"))
    defs = {node.name: node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)}

    assert {name: _every_lane_reads(defs[name]) for name in names} == {name: [] for name in names}


def test_the_guard_finds_an_every_lane_read_and_a_getattr_fallback():
    tree = ast.parse("def f(cfg):\n    a = cfg.lanes\n    return getattr(cfg, 'lanes', a)\n")

    assert _every_lane_reads(tree.body[0]) == [2, 3]


@pytest.mark.parametrize("tool, argv", [
    ("check_config", ["doctor", "--visible-only", "--repo=R", "--json"]),
    ("list_runs", ["runs", "--visible-only", "--repo=R", "--json"]),
], ids=["check_config", "list_runs"])
def test_the_operator_tools_send_visible_only(tool, argv):
    assert build_argv(next(t for t in TOOLS if t["name"] == tool), {}, "R") == argv


def _contexts_report(test_id: str) -> dict:
    """A coverage.py report for src/b.py whose line 2 ran under `test_id`."""
    return {"meta": {"branch_coverage": True},
            "files": {"src/b.py": {"missing_lines": [3], "contexts": {"2": [f"{test_id}|run"]},
                                   "functions": {"f": {
                                       "start_line": 1, "executed_lines": [2], "missing_lines": [3],
                                       "summary": {"covered_lines": 1, "num_statements": 2,
                                                   "num_branches": 0, "covered_branches": 0}}}}}}


def test_explain_reads_test_ids_off_the_visible_lanes_only(tmp_path):
    for name, test_id in (("hidden", "tests/test_h.py::test_secret"), ("unit", "tests/test_a.py::test_open")):
        (tmp_path / f"{name}.json").write_text(json.dumps(_contexts_report(test_id)), encoding="utf-8")
    cfg = load_config_text(SCOPE + _lane("hidden", '"held_out"') + _lane("unit"))

    assert reports._contexts_for_path(tmp_path, cfg, "src/b.py") == {2: {"tests/test_a.py::test_open"}}


def test_the_uncovered_note_and_the_report_banner_name_no_held_out_lane_when_its_artifact_is_missing(held):
    (held / "coverage" / "hidden.json").unlink()
    cfg = _config(held)

    note, banner = load_uncovered(held, cfg).note, reports._report_lanes(held, cfg)

    assert [view["name"] for view in banner] == ["unit", "ui"]
    assert "hidden" not in note + json.dumps(banner)


def test_the_uncovered_note_and_the_report_banner_name_no_held_out_lane_when_its_artifact_is_stale(held, capsys):
    assert run(["coverage", "--lane", "hidden"], held, capsys)[0] == 0
    with open(held / "src" / "app.ts", "a", encoding="utf-8", newline="\n") as fh:
        fh.write("\nexport const later = 1;\n")
    cfg = _config(held)

    note, banner = load_uncovered(held, cfg).note, reports._report_lanes(held, cfg)

    assert [view["name"] for view in banner] == ["unit", "ui"]
    assert "hidden" not in note + json.dumps(banner)


# --- doctor and runs: every lane and run, or --visible-only ---------------------------

def cli_json(argv: list[str], repo, capsys) -> dict:
    code = main([*argv, "--repo", str(repo), "--json"])
    out = capsys.readouterr()
    assert code == 0, out.err
    return json.loads(out.out)


def doctor(repo, capsys, *flags: str) -> tuple[int, str]:
    code = main(["doctor", "--repo", str(repo), *flags])
    return code, capsys.readouterr().out


def _without_store_size(out: str) -> dict:
    """doctor --json with the store's byte size dropped: a held-out run adds rows."""
    report = json.loads(out)
    report["store"].pop("size_bytes")
    return report


def test_doctor_visible_only_equals_plain_doctor_without_the_held_out_lane(held, capsys):
    text = (held / "crapkit.toml").read_text(encoding="utf-8")
    assert run(["coverage"], held, capsys)[0] == 0
    (held / "crapkit.toml").write_text(text.replace(HIDDEN, ""), encoding="utf-8", newline="\n")
    plain = doctor(held, capsys), doctor(held, capsys, "--json")
    (held / "crapkit.toml").write_text(text, encoding="utf-8", newline="\n")
    assert run(["coverage", "--lane", "hidden"], held, capsys)[0] == 0

    visible = doctor(held, capsys, "--visible-only"), doctor(held, capsys, "--visible-only", "--json")

    assert visible[0] == plain[0]
    assert visible[1][0] == plain[1][0]
    assert _without_store_size(visible[1][1]) == _without_store_size(plain[1][1])
    assert "hidden" not in visible[0][1] + visible[1][1]
    assert "2 lane(s) declared" in visible[0][1]


def test_plain_doctor_lists_the_held_out_lane_and_its_newest_run(held, capsys):
    assert run(["coverage", "--lane", "hidden"], held, capsys)[0] == 0

    report = json.loads(doctor(held, capsys, "--json")[1])

    assert [lane["name"] for lane in report["lanes"]] == ["unit", "ui", "hidden"]
    assert (report["newest_run"]["kind"], report["newest_run"]["id"]) == ("held_out", 1)
    assert "3 lane(s) declared" in doctor(held, capsys)[1]


def test_plain_doctor_fails_a_broken_held_out_lane_that_visible_only_leaves_out(held, capsys):
    text = (held / "crapkit.toml").read_text(encoding="utf-8")
    broken = HIDDEN.replace('command = "python -c pass"', 'command = "no-such-runner-5e1d run"')
    _write_config(held, text.replace(HIDDEN, broken), "break the held-out lane")

    plain, visible = doctor(held, capsys), doctor(held, capsys, "--visible-only")

    assert plain[0] == 1 and "FAIL lane 'hidden': executable " in plain[1], plain[1]
    assert "hidden" not in visible[1]


def runs_json(repo, capsys, *flags: str) -> dict:
    return cli_json(["runs", *flags], repo, capsys)


def test_runs_visible_only_equals_runs_before_the_held_out_run_and_plain_runs_lists_it(held, capsys):
    assert run(["coverage"], held, capsys)[0] == 0
    before = runs_json(held, capsys)
    assert run(["coverage", "--lane", "hidden"], held, capsys)[0] == 0

    visible, every = runs_json(held, capsys, "--visible-only"), runs_json(held, capsys)

    assert visible == before
    assert [(r["kind"], r["lanes"]) for r in every["runs"]] == [("coverage", ["ui", "unit"]),
                                                                 ("held_out", ["hidden"])]


EXTRA = '\n[[scope]]\nname = "extra"\npaths = ["extra"]\nlanguages = ["typescript"]\n'
NO_LANE_NOTE = "note scope 'extra' is measured only by held-out lanes, so agents read its functions as no-lane"


def test_a_scope_only_held_out_lanes_measure_gets_one_note_from_plain_doctor_and_none_with_visible_only(
        repo, capsys):
    text = (repo / "crapkit.toml").read_text(encoding="utf-8")
    first = text.index("\n[[lane]]")
    (repo / "extra").mkdir()
    (repo / "extra" / "side.ts").write_text("export function side(n: number): number {\n  return n;\n}\n",
                                            encoding="utf-8", newline="\n")
    _write_config(repo, text[:first] + EXTRA + text[first:]
                  + HIDDEN.replace('scopes = ["src"]', 'scopes = ["src", "extra"]'), "extra scope")

    plain, visible = doctor(repo, capsys), doctor(repo, capsys, "--visible-only")

    assert [line for line in plain[1].splitlines() if "held-out" in line] == [NO_LANE_NOTE]
    assert "held-out" not in visible[1]
    assert "extra' is in no lane" not in plain[1] + visible[1]
    assert plain[0] == visible[0]


def _mangled_keys(report: str) -> dict[str, str]:
    """doctor --json's note on each stamp entry that is not an object, by its key."""
    notes = (w for w in json.loads(report)["warnings"]
             if w.startswith(".crapkit/artifacts.json: the entry for "))
    return {note.split("'")[1]: note for note in notes}


def test_a_mangled_stamp_entry_of_the_held_out_lane_is_named_by_plain_doctor_only(held, capsys):
    """A run rewrites only its own lanes' entries, so hidden's entry waits for
    hidden: plain doctor says so, and --visible-only names it nowhere, not even
    as an entry no declared lane writes."""
    stamps = held / ".crapkit" / "artifacts.json"
    stamps.parent.mkdir(exist_ok=True)
    stamps.write_text(json.dumps({"coverage/hidden.json": 1, "coverage/unit.json": 1}), encoding="utf-8")

    plain, (code, visible) = doctor(held, capsys, "--json")[1], doctor(held, capsys, "--visible-only", "--json")

    named = _mangled_keys(plain)
    assert sorted(named) == ["coverage/hidden.json", "coverage/unit.json"]
    assert "lane 'hidden' replaces it on its next successful run" in named["coverage/hidden.json"]
    assert list(_mangled_keys(visible)) == ["coverage/unit.json"]
    assert code == 0 and "hidden" not in visible


def _unmatched_input(repo, text: str) -> str:
    return text.replace(HIDDEN, HIDDEN + 'inputs = ["nope"]\n')


def _shared_data_file(repo, text: str) -> str:
    """Two held-out coverage.py lanes on the default .coverage, run in parallel."""
    py = HIDDEN.replace('parser = "istanbul"', 'parser = "coveragepy"')
    parallel = text.replace("[crapkit]\n", "[crapkit]\nmax_parallel_lanes = 2\n")
    return parallel.replace(HIDDEN, py + py.replace("hidden", "hidden-b"))


def _pytest_lane(repo, text: str) -> str:
    return text.replace(HIDDEN, HIDDEN.replace('"python -c pass"', '"python -m pytest -q"'))


def _untemplated_scope(repo, text: str) -> str:
    """Scope extra, with a file, measured by hidden alone and given no template."""
    (repo / "extra").mkdir()
    (repo / "extra" / "side.ts").write_text("export const side = 1;\n", encoding="utf-8", newline="\n")
    first = text.index("\n[[lane]]")
    scoped = text[:first] + EXTRA + text[first:]
    return scoped.replace(HIDDEN, HIDDEN.replace('scopes = ["src"]', 'scopes = ["src", "extra"]'))


def _unknown_key(repo, text: str) -> str:
    return text.replace(HIDDEN, HIDDEN + 'comand_typo = "x"\n')


# No [[lane]] key is deprecated today, so the lint test plants this one in
# every case; only the deprecated-key edit writes it.
RETIRED = "lane 'hidden'.retired_key"


def _deprecated_key(repo, text: str) -> str:
    return text.replace(HIDDEN, HIDDEN + "retired_key = 1\n")


# Each lint doctor runs over a lane's own settings, failed by the held-out lane
# alone: the config edit, and the start of the finding plain doctor prints.
LANE_LINTS = {
    "inputs": (_unmatched_input, "lane 'hidden': inputs entry 'nope' matches no file"),
    "shared-coverage-data": (_shared_data_file,
                             "lanes 'hidden', 'hidden-b' write coverage.py data files"),
    "container": (_pytest_lane, "lane 'hidden' runs pytest and this is a container"),
    "scoped-tests": (_untemplated_scope, "scope 'extra' has a lane but no [crapkit.scoped_tests]"),
    "unknown-key": (_unknown_key, "unknown key lane 'hidden'.comand_typo"),
    "deprecated-key": (_deprecated_key, f"{RETIRED} is deprecated and ignored"),
}


@pytest.mark.parametrize("edit, finding", LANE_LINTS.values(), ids=list(LANE_LINTS))
def test_plain_doctor_lints_the_held_out_lane_and_visible_only_lints_none_of_it(
        held, capsys, monkeypatch, edit, finding):
    # Every case runs as inside a container; only a lane that runs pytest notices.
    monkeypatch.setenv("CRAPKIT_INSIDE_CONTAINER", "1")
    monkeypatch.setitem(config_contract._DEPRECATED, RETIRED, "a stand-in replacement")
    text = (held / "crapkit.toml").read_text(encoding="utf-8")
    _write_config(held, edit(held, text), "break the held-out lane")

    plain, visible = doctor(held, capsys, "--json"), doctor(held, capsys, "--visible-only", "--json")

    report = json.loads(plain[1])
    assert [line for line in report["problems"] + report["warnings"] if line.startswith(finding)]
    assert visible[0] == 0, visible[1]
    assert finding not in visible[1] and "hidden" not in visible[1]


# --- the every-harness row's collection ------------------------------------------------

# Each row's tests in tests/deploy/test_held_out_lane_cells.py.
ROW_TESTS = {"lanes-visible-04": ("test_held_out_lane_fresh", "test_held_out_lane_upgrade"),
             "lanes-visible-05": ("test_held_out_lane_readers_fresh", "test_held_out_lane_readers_upgrade")}


def _row_items(cadence: str, row: str) -> set[str]:
    """The row's items in run.py's Linux full-image collection at this cadence."""
    from test_deploy_run import collected

    return {test for test in collected(f"--deploy-cadence={cadence}", cadence=cadence, image="full")
            if "test_held_out_lane_cells.py::" in test
            and test.split("::", 1)[1].split("[")[0] in ROW_TESTS[row]}


@pytest.mark.parametrize("row", sorted(ROW_TESTS))
def test_a_nightly_collection_keeps_only_the_rows_core_image_items_and_a_release_one_keeps_all(row):
    import tomllib

    pins = Path(__file__).resolve().parents[2] / "tools" / "deploy" / "pins.toml"
    harnesses = tomllib.loads(pins.read_text(encoding="utf-8"))["harness"]
    core = {key for key, spec in harnesses.items() if spec["image"] == "core"}

    release, nightly = _row_items("release", row), _row_items("nightly", row)

    assert len(release) == 2 * len(harnesses)
    assert nightly == {test for test in release if test.split("[")[1].rstrip("]") in core}
    assert len(nightly) == 2 * len(core) == 8


# --- --help ------------------------------------------------------------------------

def _help(name: str) -> str:
    """One subcommand's help as argparse formats it under the suite's COLUMNS=80,
    a word a wrap split at its hyphen joined again, and whitespace runs read as one."""
    sub = next(action for action in build_parser()._actions if hasattr(action, "choices")
               and isinstance(action.choices, dict))
    text = re.sub(r"-\n\s*", "-", sub.choices[name].format_help())
    return " ".join(text.split())


def test_coverage_help_says_lane_defaults_to_the_lanes_without_the_held_out_role():
    shown = _help("coverage")

    assert 'default: every lane without role = "held_out"' in shown
    assert "a held-out lane runs only by name, into a run agents never read" in shown


def test_verify_help_says_it_runs_the_visible_lanes():
    assert 'runs the visible lanes, every lane without role = "held_out"' in _help("verify")


@pytest.mark.parametrize("name, words", [
    ("doctor", '--visible-only leave out lanes with role = "held_out" and held-out runs'),
    ("runs", '--visible-only list: leave out held-out runs, the runs of lanes with role = "held_out"'),
], ids=["doctor", "runs"])
def test_doctor_and_runs_help_name_visible_only_and_the_tools_that_send_it(name, words):
    shown = _help(name)

    assert words in shown
    assert "the MCP tools check_config and list_runs send it" in shown
