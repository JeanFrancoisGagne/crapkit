"""A lane with role = "held_out" runs only by name, into a run no agent reader picks.

`Config.visible_lanes` is every lane without that role, in declaration order. A
bare `coverage` and every `verify` run those lanes; `coverage --lane NAME` looks
NAME up among every lane and writes a run of kind held_out when NAME is held
out. Any other role value is refused at load, naming the lane, the key, the
value and the one value the schema allows.
"""
import json
import re

import pytest

from cli_inproc_repo import commit_all, istanbul, repo, seed_artifacts, template_repo  # noqa: F401

from crapkit.cli import main
from crapkit.cli.parser import build_parser
from crapkit.config import Lane, load_config_text
from crapkit.errors import ConfigError
from crapkit.lane_freshness import proof_parts
from crapkit.store import SnapshotStore, is_trusted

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


# --- the every-harness row's collection ------------------------------------------------

def _row_items(cadence: str) -> set[str]:
    """The row's items in run.py's Linux full-image collection at this cadence."""
    from test_deploy_run import collected

    return {test for test in collected(f"--deploy-cadence={cadence}", cadence=cadence, image="full")
            if "test_held_out_lane_cells.py::" in test}


def test_a_nightly_collection_keeps_only_the_rows_core_image_items_and_a_release_one_keeps_all():
    import tomllib
    from pathlib import Path

    pins = Path(__file__).resolve().parents[2] / "tools" / "deploy" / "pins.toml"
    harnesses = tomllib.loads(pins.read_text(encoding="utf-8"))["harness"]
    core = {key for key, spec in harnesses.items() if spec["image"] == "core"}

    release, nightly = _row_items("release"), _row_items("nightly")

    assert len(release) == 2 * len(harnesses)
    assert nightly == {test for test in release if test.split("[")[1].rstrip("]") in core}
    assert len(nightly) == 2 * len(core) == 6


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
