"""doctor WARNs on a pytest lane that `crapkit coverage` will refuse in a container.

The lane runner refuses a lane whose command spells pytest inside a container unless the lane
says `container_ok = true` (docs/lanes.md#containers), and exits 5. doctor never
looked, so a devcontainer, a Codespace, a Codex cloud task or a CI job in a
container passed doctor and then refused its first coverage run. doctor now
reads the same two triggers and names the lane, the trigger and the key. WARN,
never FAIL: the config is right, this machine is the question.
"""
from types import SimpleNamespace

import pytest

from cli_inproc_repo import repo, template_repo  # noqa: F401

from crapkit import lane_command
from crapkit.cli import admin, main
from crapkit.config import Lane
from crapkit.doctor import container_lane_findings
from crapkit.lane_command import container_marker
from crapkit.errors import ToolError


def lane(name: str, parser: str = "coveragepy", container_ok: bool = False,
         command: str = "python -m pytest") -> Lane:
    return Lane(name=name, command=command, artifact=f".crapkit/cov/{name}.json",
                parser=parser, scopes=("src",), container_ok=container_ok)


@pytest.mark.parametrize("environ, dockerenv, marker", [
    ({"CRAPKIT_INSIDE_CONTAINER": "1"}, False, "CRAPKIT_INSIDE_CONTAINER=1"),
    ({"CRAPKIT_INSIDE_CONTAINER": "1"}, True, "CRAPKIT_INSIDE_CONTAINER=1"),
    ({}, True, "/.dockerenv exists"),
    ({"CRAPKIT_INSIDE_CONTAINER": "0"}, True, "/.dockerenv exists"),
    ({"CRAPKIT_INSIDE_CONTAINER": "0"}, False, None),
    ({}, False, None),
])
def test_the_marker_names_the_trigger_a_user_can_check(environ, dockerenv, marker):
    assert container_marker(environ, dockerenv) == marker


@pytest.mark.parametrize("variable", [None, "0", "1"])
@pytest.mark.parametrize("dockerenv", [False, True])
@pytest.mark.parametrize("shape", [
    {}, {"container_ok": True}, {"parser": "istanbul"}, {"parser": "istanbul", "container_ok": True},
    {"command": "make cov"}, {"command": "npm run cov"},
])
def test_doctor_reads_a_container_exactly_where_the_lane_runner_refuses(monkeypatch, variable,
                                                                       dockerenv, shape):
    """One rule, read by both. If the runner and doctor drift, doctor passes a
    lane coverage refuses, or WARNs about one it runs."""
    environ = {} if variable is None else {"CRAPKIT_INSIDE_CONTAINER": variable}
    monkeypatch.delenv("CRAPKIT_INSIDE_CONTAINER", raising=False)
    for name, value in environ.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(lane_command, "Path", lambda text: SimpleNamespace(exists=lambda: dockerenv))

    refused = True
    try:
        shaped = lane("py", **shape)
        lane_command.refuse_container_python(shaped.command, shaped.container_ok, shaped.name)
    except ToolError:
        pass
    else:
        refused = False
    marker = container_marker(environ, dockerenv)
    assert refused == bool(container_lane_findings([lane("py", **shape)], marker))


def test_a_coveragepy_lane_warns_naming_the_lane_the_trigger_and_the_key():
    (finding,) = container_lane_findings([lane("py")], "/.dockerenv exists")

    assert finding.level == "WARN"
    assert finding.text == (
        "lane 'py' runs pytest and this is a container (/.dockerenv exists): "
        "`crapkit coverage` refuses it with exit 5; if the container is sized for the suite, "
        "set container_ok = true on the lane (docs/lanes.md#containers)")


def test_only_the_lanes_the_runner_would_refuse_are_named():
    """The command decides, not the parser: an istanbul lane running pytest is
    refused, and a coverage.py lane running `make cov` runs."""
    found = container_lane_findings(
        [lane("py"), lane("ok", container_ok=True), lane("js", parser="istanbul"), lane("b"),
         lane("make", command="make cov")],
        "CRAPKIT_INSIDE_CONTAINER=1")

    assert [f.text.split()[1] for f in found] == ["'py'", "'js'", "'b'"]


def test_doctor_names_pytest_on_an_istanbul_lane_it_warns_about(repo, monkeypatch, capsys):
    """An istanbul lane running pytest then vitest gets the WARN since the rule
    reads the command, and it runs no coverage.py: the line names the runner
    the rule read, true for every lane it reaches."""
    text = (repo / "crapkit.toml").read_text(encoding="utf-8")
    unit = 'name = "unit"\ncommand = "python -c pass"\n'
    both = 'name = "unit"\ncommand = "python -m pytest && npx vitest run --coverage"\n'
    (repo / "crapkit.toml").write_text(text.replace(unit, both), encoding="utf-8")
    monkeypatch.setenv("CRAPKIT_INSIDE_CONTAINER", "1")

    main(["doctor", "--repo", str(repo)])

    assert ("WARN lane 'unit' runs pytest and this is a container (CRAPKIT_INSIDE_CONTAINER=1): "
            "`crapkit coverage` refuses it with exit 5; if the container is sized for the suite, "
            "set container_ok = true on the lane (docs/lanes.md#containers)"
            ) in capsys.readouterr().out.splitlines()


def test_outside_a_container_nothing_is_said():
    assert container_lane_findings([lane("py")], None) == ()


def test_the_doctor_command_reads_this_process_environment(monkeypatch):
    cfg = SimpleNamespace(lanes=[lane("py")])
    monkeypatch.setenv("CRAPKIT_INSIDE_CONTAINER", "1")

    (finding,) = admin._doctor_container(cfg)
    assert "(CRAPKIT_INSIDE_CONTAINER=1)" in finding.text

    monkeypatch.setenv("CRAPKIT_INSIDE_CONTAINER", "0")
    monkeypatch.setattr(admin, "Path", lambda text: SimpleNamespace(exists=lambda: False))
    assert admin._doctor_container(cfg) == []


# --- the closing line counts the warnings above it -----------------------------
#
# In a container doctor printed the lane's WARN and then closed with "doctor: no
# problems found", the one line a reader skimming for the verdict reads, so the
# refusal the WARN predicts still came as a surprise.

@pytest.mark.parametrize("findings, closing", [
    ([], "doctor: no problems found"),
    ([("ok", "config keys all recognized")], "doctor: no problems found"),
    ([("WARN", "container")], "doctor: no problems found, 1 warning above"),
    ([("WARN", "a"), ("WARN", "b")], "doctor: no problems found, 2 warnings above"),
    ([("FAIL", "a")], "doctor: 1 problem(s)"),
    ([("FAIL", "a"), ("WARN", "b")], "doctor: 1 problem(s), 1 warning above"),
])
def test_the_closing_line_counts_the_warnings_above_it(capsys, findings, closing):
    from crapkit.doctor import Finding

    admin._print_findings([Finding(level, text) for level, text in findings])

    assert capsys.readouterr().out.splitlines()[-1] == closing


def test_a_container_run_closes_on_the_warning_it_printed(capsys):
    admin._print_findings(list(container_lane_findings([lane("py")], "/.dockerenv exists")))

    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("WARN lane 'py' runs pytest and this is a container"), lines
    assert lines[-1] == "doctor: no problems found, 1 warning above", lines
