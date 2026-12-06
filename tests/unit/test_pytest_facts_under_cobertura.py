"""A pytest lane keeps its runner facts whatever its parser, and only the
coveragepy format brings coverage.py's producer facts.

The runner facts follow the command (toolchain's spelled runner): the
container refusal, doctor's pytest-cov probe, the narrowing refusal under
full_suite and the junit hint. The data-file finding and the shard recipe
follow the format, so a pytest lane writing Cobertura has neither.
"""
import pytest

from crapkit import lane_command, lanes
from crapkit.cli.admin import NO_PACKAGES, _FIRST_RUN_PROBES, _first_run_probes, _junit_hint
from crapkit.config import load_config_text
from crapkit.doctor import _coverage_data_files
from crapkit.errors import ConfigError, ToolError
from crapkit.lane_command import refuse_lint

COMMAND = "python -m pytest --cov --cov-report=xml:.crapkit/cov/py.xml"
PARSERS = ["coveragepy", "cobertura"]


def _config(parser: str, command: str = COMMAND, extra: str = ""):
    return load_config_text(
        '[crapkit]\ntarget = 6\n\n[[scope]]\nname = "app"\npaths = ["app"]\n'
        'languages = ["python"]\n\n[[lane]]\nname = "py"\n'
        f'command = "{command}"\nartifact = ".crapkit/cov/py.xml"\nparser = "{parser}"\n'
        f'scopes = ["app"]\n{extra}')


@pytest.mark.parametrize("parser", PARSERS)
def test_the_container_refusal_fires_without_container_ok(parser, monkeypatch):
    (lane,) = _config(parser).lanes
    monkeypatch.setattr(lane_command, "_in_container", lambda: True)

    with pytest.raises(ToolError) as refused:
        lane_command.refuse_container_python(lane.command, lane.container_ok, lane.name)

    assert "runs the python suite, which is host-only" in str(refused.value)


@pytest.mark.parametrize("parser", PARSERS)
def test_doctor_probes_pytest_cov_for_the_lane(parser):
    cfg = _config(parser)

    assert _first_run_probes(cfg.lanes, NO_PACKAGES) == [(cfg.lanes[0], _FIRST_RUN_PROBES["pytest"])]


@pytest.mark.parametrize("parser", PARSERS)
def test_a_positional_narrowing_under_full_suite_exits_3(parser):
    cfg = _config(parser, command=COMMAND + " tests/unit")

    with pytest.raises(ConfigError) as refused:
        refuse_lint(None, cfg.lanes)

    narrows = "positional argument 'tests/unit' narrows a full-suite coverage run"
    assert refused.value.exit_code == 3 and narrows in str(refused.value)


@pytest.mark.parametrize("parser", PARSERS)
def test_the_junit_hint_names_junitxml(parser):
    (lane,) = _config(parser).lanes

    assert "--junitxml=" in _junit_hint(lane, NO_PACKAGES)


def test_only_the_coveragepy_format_brings_the_data_file_finding():
    """coverage.py's data file is a coveragepy fact; under cobertura doctor
    has no data file to compare, so it makes no finding."""
    assert _coverage_data_files(_config("coveragepy").lanes) != {}
    assert _coverage_data_files(_config("cobertura").lanes) == {}


def test_only_the_coveragepy_format_brings_the_shard_recipe(tmp_path):
    (tmp_path / ".coverage.host.1.abc").write_bytes(b"")

    assert "coverage combine" in lanes._shard_hint(tmp_path, _config("coveragepy").lanes[0])
    assert lanes._shard_hint(tmp_path, _config("cobertura").lanes[0]) == ""
