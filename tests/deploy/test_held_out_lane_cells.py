"""A held-out lane stays out of a bare coverage and runs by name, under every harness.

A repo declares lanes `unit` and `hidden`, and `hidden` carries
role = "held_out". From the harness's shell, a bare `crapkit coverage` runs
unit alone and names no hidden lane on stdout or stderr, and
`crapkit coverage --lane hidden --json` measures hidden into a run of kind
held_out whose `lanes` provenance holds hidden alone (lanes-visible-04).

coverage is CLI behavior the harness carries through its shell, so the cells
form one every-harness row with nightly = "core": a nightly run keeps the 3
core-image harnesses and the release candidate runs all 17 (MAP.toml
[every_harness]).

Fresh: the candidate installed as the README's 60-second start installs it.
Upgrade: crapkit N-1 measures the repo with no role, so its store and config
are 0.8.1's, the guide's pip row upgrades it to the candidate, and the role is
added after the upgrade.

The lanes-visible-05 row holds the agent readers to the same rule: after
`coverage --lane hidden`, get_function_brief and get_function_history name no
hidden lane, test id or line only hidden ran, check_config and list_runs
answer what they answered without hidden, and plain `crapkit doctor` in the
harness shell still lists hidden.

The lanes-visible-06 row is the property: all twelve MCP tools and one
claude-hook advisory answer the same with or without a held-out lane, under
every harness, so a nightly run keeps all 17 (nightly = "all").
"""
from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest

from kit import profiles, state, wheels
from kit.cells import cell
from kit.mcp_client import McpClient

PACKET = "lanes-visible-04"
ROW = "lanes-visible-04"
HARNESSES = profiles.pins()["harness"]
PIP = "pip in the active environment"
USE_CASES = "coverage, held-out lane"

CONFIG = """[crapkit]
target = 6

[[scope]]
name = "src"
paths = ["src"]
languages = ["python"]

[exclude]
globs = ["make_cov.py"]

[[lane]]
name = "unit"
command = "python make_cov.py unit"
artifact = "cov-unit.json"
parser = "coveragepy"
scopes = ["src"]
full_suite = false

[[lane]]
name = "hidden"
command = "python make_cov.py hidden"
artifact = "cov-hidden.json"
parser = "coveragepy"
scopes = ["src"]
full_suite = false
"""
ROLE = 'role = "held_out"\n'
# A coverage.py report for src/app.py, written by the lane itself so the lane
# needs no test runner; each run appends the lane's name to runs.log.
MAKE_COV = (
    "import json, sys\n"
    "lane = sys.argv[1]\n"
    "open('runs.log', 'a', encoding='ascii').write(lane + '\\n')\n"
    "report = {'meta': {'branch_coverage': True}, 'files': {'src/app.py': {'functions': {\n"
    "    'f': {'start_line': 1, 'executed_lines': [1, 2], 'missing_lines': [],\n"
    "          'summary': {'covered_lines': 2, 'num_statements': 2,\n"
    "                      'num_branches': 0, 'covered_branches': 0}}}}}}\n"
    "open('cov-' + lane + '.json', 'w', encoding='utf-8').write(json.dumps(report))\n"
)
SOURCE = "def f(x):\n    return x\n"


def _marks(decorator) -> list:
    """The marks a decorator puts on a test. A lambda would not do: pytest
    reads one as a mark argument, not as the test."""
    def test():
        pass
    return decorator(test).pytestmark


def _harness_cells(prefix: str, scenario: str) -> list:
    """One parameter per pinned harness, each marked by @cell as a cell of the
    row, in the image pins.toml runs that harness in."""
    return [pytest.param(key, id=key, marks=_marks(cell(
        f"{prefix}-{key}", channel="pip venv", harness=key, scenario=scenario, use_cases=USE_CASES,
        os="linux", image=spec["image"], cadence="nightly", row=ROW, packet=PACKET)))
        for key, spec in sorted(HARNESSES.items())]


def _container_config(config: str) -> str:
    """In a container, mark every [[lane]] with container_ok = true so N-1's
    and the candidate's container guards admit both unit and hidden."""
    if not profiles.in_container():
        return config
    return config.replace("[[lane]]\n", f"[[lane]]\n{profiles.CONTAINER_KEY}\n")


def _repo(box, config: str, *, cov: str = MAKE_COV, source: str = SOURCE, name: str = "repo") -> Path:
    """The fixture repo with `config`, its lane script `cov` and src/app.py, committed."""
    repo = box.root / name
    (repo / "src").mkdir(parents=True)
    state.write(repo, {"crapkit.toml": _container_config(config),
                       ".gitignore": ".crapkit/\ncov-*.json\nruns.log\n",
                       "src/app.py": source, "make_cov.py": cov})
    box.run(["git", "init", "-q", "-b", "main"], cwd=repo, expect=0)
    profiles.commit(box, repo, "base")
    return repo


def _ran(repo: Path) -> list[str]:
    log = repo / "runs.log"
    return log.read_text(encoding="ascii").split() if log.is_file() else []


def _in_the_harness_shell(box, key: str) -> None:
    """The pinned harness CLIs on PATH, as their user has them; a harness with
    a command of its own must resolve to it."""
    profiles.add_harnesses(box)
    command = HARNESSES[key].get("command")
    assert command is None or box.which(command), f"{key}: {command} is not on PATH: {box.env['PATH']}"


def assert_hidden_runs_only_by_name(box, repo: Path) -> None:
    """A bare coverage runs unit and names no hidden lane; --lane hidden --json
    measures hidden into a held-out run."""
    before = _ran(repo)

    bare = box.script("crapkit coverage", shell="sh", cwd=repo, expect=0)
    after_bare = _ran(repo)
    held = box.script("crapkit coverage --lane hidden --json", shell="sh", cwd=repo, expect=0)
    printed = json.loads(held.stdout)

    assert "hidden" not in bare.stdout + bare.stderr, box.transcript.text()
    assert after_bare == [*before, "unit"], box.transcript.text()
    assert _ran(repo) == [*after_bare, "hidden"], box.transcript.text()
    assert (printed["kind"], list(printed["lanes"])) == ("held_out", ["hidden"]), held.stdout


def _add_the_role(box, repo: Path) -> None:
    (repo / "crapkit.toml").write_text(_container_config(CONFIG + ROLE), encoding="utf-8")
    profiles.commit(box, repo, "hold out the hidden lane")


def _fresh(box, templates, key) -> Path:
    """The README's start, the repo with the role, the harness's shell."""
    profiles.session_crapkit(box, templates)
    repo = _repo(box, CONFIG + ROLE)
    _in_the_harness_shell(box, key)
    return repo


def _upgraded(box, candidate, record_property, key) -> Path:
    """N-1 measures the repo with no role, the guide's pip row upgrades it,
    then the role is added and the harness's shell set up."""
    n1 = wheels.n_minus_1()
    record_property("n_minus_1", n1)
    state.pip_venv(box, "3.12")
    state.pip_install(box, f"crapkit=={n1}")
    repo = _repo(box, CONFIG)
    box.run(["crapkit", "coverage"], cwd=repo, expect=0)
    state.upgrade_to(box, repo, candidate, state.upgrade_line(PIP))
    _add_the_role(box, repo)
    _in_the_harness_shell(box, key)
    return repo


@pytest.mark.parametrize("key", _harness_cells(
    "lin-held-out", "fresh: README pip start; a bare coverage names no held-out lane and "
                    "coverage --lane hidden --json measures it into a held_out run"))
def test_held_out_lane_fresh(box, templates, key):
    assert_hidden_runs_only_by_name(box, _fresh(box, templates, key))


@pytest.mark.parametrize("key", _harness_cells(
    "lin-up-held-out", "upgrade from N-1 by the guide's pip row, then the role added: a bare coverage "
                       "names no held-out lane and coverage --lane hidden --json measures it"))
def test_held_out_lane_upgrade(box, candidate, record_property, key):
    assert_hidden_runs_only_by_name(box, _upgraded(box, candidate, record_property, key))


# --- lanes-visible-05: the agent readers show nothing of hidden ---------------------
#
# hidden runs every line of g and records test_secret against line 7; unit leaves
# g's body dark and records test_open against line 5. So brief's dark lines for g
# are unit's [6, 7, 8], and any read of hidden's artifact would empty them.

READERS = "lanes-visible-05"
READERS_SOURCE = "def f(x):\n    return x\n\n\ndef g(y):\n    if y:\n        return 1\n    return 2\n"
READERS_COV = (
    "import json, sys\n"
    "lane = sys.argv[1]\n"
    "open('runs.log', 'a', encoding='ascii').write(lane + '\\n')\n"
    "dark = [] if lane == 'hidden' else [6, 7, 8]\n"
    "ran = [n for n in (1, 2, 5, 6, 7, 8) if n not in dark]\n"
    "def fn(start, lines):\n"
    "    hit = [n for n in lines if n in ran]\n"
    "    return {'start_line': start, 'executed_lines': hit,\n"
    "            'missing_lines': [n for n in lines if n not in hit],\n"
    "            'summary': {'covered_lines': len(hit), 'num_statements': len(lines),\n"
    "                        'num_branches': 0, 'covered_branches': 0}}\n"
    "test = ('7', 'test_secret') if lane == 'hidden' else ('5', 'test_open')\n"
    "report = {'meta': {'branch_coverage': True}, 'files': {'src/app.py': {\n"
    "    'executed_lines': ran, 'missing_lines': dark,\n"
    "    'contexts': {test[0]: ['tests/test_' + lane + '.py::' + test[1] + '|run']},\n"
    "    'functions': {'f': fn(1, [1, 2]), 'g': fn(5, [5, 6, 7, 8])}}}}\n"
    "open('cov-' + lane + '.json', 'w', encoding='utf-8').write(json.dumps(report))\n"
)
UNIT_ONLY = CONFIG.split('\n[[lane]]\nname = "hidden"')[0] + "\n"


def _readers_cells(prefix: str, scenario: str) -> list:
    """One parameter per pinned harness, each a cell of the lanes-visible-05 row."""
    return [pytest.param(key, id=key, marks=_marks(cell(
        f"{prefix}-{key}", channel="pip venv", harness=key, scenario=scenario,
        use_cases="brief, explain, doctor, runs, held-out lane", os="linux", image=spec["image"],
        cadence="nightly", row=READERS, packet=READERS)))
        for key, spec in sorted(HARNESSES.items())]


def _operator_answers(box, repo: Path) -> dict[str, str]:
    """check_config's and list_runs's answers over MCP stdio, as JSON text with
    the store's byte size zeroed: a held-out run adds rows."""
    with McpClient.in_box(box, ["crapkit", "mcp"], cwd=repo) as client:
        client.initialize()
        answers = {name: json.dumps(client.call(name, {}), sort_keys=True)
                   for name in ("check_config", "list_runs")}
    return {name: re.sub(r'size_bytes(\\*)": \d+', r'size_bytes\1": 0', text) for name, text in answers.items()}


def _reader_answers(box, repo: Path) -> tuple[dict, dict]:
    """get_function_brief and get_function_history on g, over MCP stdio."""
    with McpClient.in_box(box, ["crapkit", "mcp"], cwd=repo) as client:
        client.initialize()
        brief = client.call("get_function_brief", {"path": "src/app.py", "name": "g"})
        history = client.call("get_function_history",
                              {"path": "src/app.py", "name": "g", "tests": True, "history": True})
    return brief, history


def assert_agents_read_nothing_of_hidden(box, repo: Path) -> None:
    """Plain doctor in the harness shell lists hidden. After hidden measures g,
    check_config and list_runs answer what they answered with hidden dropped,
    and brief and history name no hidden lane, test id or line only it ran."""
    doctor = box.script("crapkit doctor", shell="sh", cwd=repo)
    box.script("crapkit coverage", shell="sh", cwd=repo, expect=0)
    declared = (repo / "crapkit.toml").read_text(encoding="utf-8")
    (repo / "crapkit.toml").write_text(_container_config(UNIT_ONLY), encoding="utf-8")
    without = _operator_answers(box, repo)
    (repo / "crapkit.toml").write_text(declared, encoding="utf-8")
    box.script("crapkit coverage --lane hidden --json", shell="sh", cwd=repo, expect=0)

    operator = _operator_answers(box, repo)
    brief, history = _reader_answers(box, repo)

    assert "lane 'hidden'" in doctor.stdout, box.transcript.text()
    assert operator == without, box.transcript.text()
    shown = json.dumps([brief, history])
    assert "hidden" not in shown and "test_secret" not in shown, shown
    assert brief["structuredContent"]["uncovered_lines"] == [6, 7, 8], brief


def _readers_fresh(box, templates, key) -> Path:
    profiles.session_crapkit(box, templates)
    repo = _repo(box, CONFIG + ROLE, cov=READERS_COV, source=READERS_SOURCE)
    _in_the_harness_shell(box, key)
    return repo


def _readers_upgraded(box, candidate, record_property, key) -> Path:
    """N-1 measures the repo with unit alone, the guide's pip row upgrades it,
    then hidden is declared held out and the harness's shell set up."""
    n1 = wheels.n_minus_1()
    record_property("n_minus_1", n1)
    state.pip_venv(box, "3.12")
    state.pip_install(box, f"crapkit=={n1}")
    repo = _repo(box, UNIT_ONLY, cov=READERS_COV, source=READERS_SOURCE)
    box.run(["crapkit", "coverage"], cwd=repo, expect=0)
    state.upgrade_to(box, repo, candidate, state.upgrade_line(PIP))
    (repo / "crapkit.toml").write_text(_container_config(CONFIG + ROLE), encoding="utf-8")
    profiles.commit(box, repo, "declare the held-out lane")
    _in_the_harness_shell(box, key)
    return repo


@pytest.mark.parametrize("key", _readers_cells(
    "lin-held-out-readers", "fresh: README pip start; brief and history name nothing of the held-out lane, "
                            "check_config and list_runs answer as without it, plain doctor lists it"))
def test_held_out_lane_readers_fresh(box, templates, key):
    assert_agents_read_nothing_of_hidden(box, _readers_fresh(box, templates, key))


@pytest.mark.parametrize("key", _readers_cells(
    "lin-up-held-out-readers", "upgrade from N-1 by the guide's pip row, then a held-out lane declared: brief "
                               "and history name nothing of it, check_config and list_runs answer as without it"))
def test_held_out_lane_readers_upgrade(box, candidate, record_property, key):
    assert_agents_read_nothing_of_hidden(box, _readers_upgraded(box, candidate, record_property, key))


# --- lanes-visible-06: no agent answer changes when a held-out lane joins ------------
#
# Two repos from the readers template, one with hidden held out and one without
# hidden. Both run a bare coverage, and the first runs the harness step. Then each
# answers the twelve MCP tools over stdio and one claude-hook advisory, and the
# answers match once the repo path, timestamps, run ids and commit shas are masked.

PROPERTY = "lanes-visible-06"
TOOL_CALLS = (
    ("get_next_item", {}), ("list_worklist", {}), ("list_runs", {}), ("get_trend", {}),
    ("get_function_brief", {"path": "src/app.py", "name": "g"}),
    ("get_function_history", {"path": "src/app.py", "name": "g", "tests": True, "history": True}),
    ("check_config", {}), ("list_coupled_files", {}), ("list_duplicate_functions", {}),
    ("get_ratchet_report", {}), ("check_gate", {"path": "src/app.py"}), ("list_claims", {}),
)
# Eight decisions over the default ceiling, so the edit draws an advisory.
KNOT = "\n\ndef knot(a):\n" + "".join(f"    if a == {n}:\n        return {n}\n" for n in range(8)) \
    + "    return a\n"
_TIME = re.compile(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:?\d\d)?")
_DURATION_KEY = re.compile(r'("[a-z_]*(?:seconds|duration|elapsed|_ms|_s)\\*"): -?\d+(?:\.\d+)?')
_RUN_ID = re.compile(r'("(?:run_id|baseline_run|id)\\*": |\brun #?)(\d+)\b')
_SHA = re.compile(r"\b[0-9a-f]{7,40}\b")


def _property_cells(prefix: str, scenario: str) -> list:
    """One parameter per pinned harness, each a cell of the lanes-visible-06 row."""
    return [pytest.param(key, id=key, marks=_marks(cell(
        f"{prefix}-{key}", channel="pip venv", harness=key, scenario=scenario,
        use_cases="every MCP tool, claude-hook, coverage, held-out lane", os="linux", image=spec["image"],
        cadence="nightly", row=PROPERTY, packet=PROPERTY)))
        for key, spec in sorted(HARNESSES.items())]


def _masked(box, repo: Path, text: str) -> str:
    """`text` with the repo path, timestamps and durations masked, run ids
    renumbered by position among the runs agents read and shas by position in
    history."""
    runs = json.loads(box.run(["crapkit", "runs", "--visible-only", "--json"], cwd=repo, expect=0).stdout)
    positions = {run["id"]: n for n, run in enumerate(runs["runs"])}
    commits = box.run(["git", "rev-list", "--all"], cwd=repo, expect=0).stdout.split()
    for form in {str(repo), repo.as_posix(), json.dumps(str(repo))[1:-1]}:
        text = text.replace(form, "<repo>")
    text = _DURATION_KEY.sub(r"\1: 0", _TIME.sub("<time>", text))
    text = re.sub(r'(size_bytes\\*"): \d+', r"\1: 0", text)
    text = _RUN_ID.sub(lambda m: m[1] + (f"<id{positions[int(m[2])]}>" if int(m[2]) in positions else m[2]), text)
    return _SHA.sub(lambda m: next((f"<commit {n}>" for n, sha in enumerate(commits) if sha.startswith(m[0])),
                                   m[0]), text)


def _advisory(box, repo: Path) -> str:
    """The claude-hook's answer to one edit that adds `knot`; the file goes back after."""
    path = repo / "src" / "app.py"
    source = path.read_text(encoding="utf-8")
    path.write_text(source + KNOT, encoding="utf-8")
    event = {"hook_event_name": "PostToolUse", "tool_name": "Edit", "cwd": str(repo),
             "tool_input": {"file_path": str(path)}}
    try:
        hook = box.run(["crapkit", "claude-hook", "--protocol", "1"], cwd=repo, input=json.dumps(event))
    finally:
        path.write_text(source, encoding="utf-8")
    return f"exit {hook.exit}\n{hook.stdout}\n--- stderr\n{hook.stderr}"


def _agent_answers(box, repo: Path) -> dict[str, str]:
    with McpClient.in_box(box, ["crapkit", "mcp"], cwd=repo) as client:
        client.initialize()
        answers = {name: json.dumps(client.call(name, dict(arguments)), sort_keys=True)
                   for name, arguments in TOOL_CALLS}
    answers["advisory"] = _advisory(box, repo)
    return {name: _masked(box, repo, text) for name, text in answers.items()}


def assert_no_agent_answer_changes(box, held: Path, plain: Path) -> None:
    """The harness step measures hidden into a held-out run; then every tool and
    the advisory answer in `held` what they answer in `plain`."""
    for repo in (plain, held):
        box.script("crapkit coverage", shell="sh", cwd=repo, expect=0)
    step = box.script("crapkit coverage --lane hidden --json", shell="sh", cwd=held, expect=0)
    printed = json.loads(step.stdout)

    with_hidden, without = _agent_answers(box, held), _agent_answers(box, plain)

    assert (printed["kind"], list(printed["lanes"])) == ("held_out", ["hidden"]), step.stdout
    differ = {name: (with_hidden[name], without[name]) for name in with_hidden if with_hidden[name] != without[name]}
    assert differ == {}, box.transcript.text()
    assert "crapkit advisory:" in with_hidden["advisory"], with_hidden["advisory"]


def _property_fresh(box, templates, key) -> tuple[Path, Path]:
    profiles.session_crapkit(box, templates)
    held = _repo(box, CONFIG + ROLE, cov=READERS_COV, source=READERS_SOURCE, name="held")
    plain = _repo(box, UNIT_ONLY, cov=READERS_COV, source=READERS_SOURCE, name="plain")
    _in_the_harness_shell(box, key)
    return held, plain


def _property_upgraded(box, candidate, record_property, key) -> tuple[Path, Path]:
    """N-1 measures both repos with unit alone, the guide's pip row upgrades
    them, then one repo declares hidden held out and the other commits an
    edit of its own, so both histories hold the same number of commits."""
    n1 = wheels.n_minus_1()
    record_property("n_minus_1", n1)
    state.pip_venv(box, "3.12")
    state.pip_install(box, f"crapkit=={n1}")
    held, plain = (_repo(box, UNIT_ONLY, cov=READERS_COV, source=READERS_SOURCE, name=name)
                   for name in ("held", "plain"))
    for repo in (held, plain):
        box.run(["crapkit", "coverage"], cwd=repo, expect=0)
    state.upgrade_to(box, held, candidate, state.upgrade_line(PIP))
    for repo, config in ((held, CONFIG + ROLE), (plain, UNIT_ONLY + "# no held-out lane\n")):
        (repo / "crapkit.toml").write_text(_container_config(config), encoding="utf-8")
        profiles.commit(box, repo, "after the upgrade")
    _in_the_harness_shell(box, key)
    return held, plain


@pytest.mark.parametrize("key", _property_cells(
    "lin-held-out-property", "fresh: README pip start; with a held-out lane measured by name, every MCP tool "
                             "and the claude-hook advisory answer as in the same repo without the lane"))
def test_held_out_lane_property_fresh(box, templates, key):
    assert_no_agent_answer_changes(box, *_property_fresh(box, templates, key))


@pytest.mark.parametrize("key", _property_cells(
    "lin-up-held-out-property", "upgrade from N-1 by the guide's pip row, then a held-out lane declared: every "
                                "MCP tool and the claude-hook advisory answer as in the same repo without it"))
def test_held_out_lane_property_upgrade(box, candidate, record_property, key):
    assert_no_agent_answer_changes(box, *_property_upgraded(box, candidate, record_property, key))


@pytest.mark.kit
def test_held_out_repo_and_role_mark_every_lane_container_ok(tmp_path, monkeypatch):
    """In a container, every declared lane carries container_ok = true before
    and after _add_the_role rewrites crapkit.toml; outside one, none does."""
    box = SimpleNamespace(root=tmp_path, run=lambda *args, **kwargs: None)
    monkeypatch.setattr(profiles, "commit", lambda *args, **kwargs: None)

    monkeypatch.setattr(profiles, "in_container", lambda: True)
    repo = _repo(box, CONFIG, name="in-container")
    before = tomllib.loads((repo / "crapkit.toml").read_text(encoding="utf-8"))["lane"]
    assert [(lane["name"], lane.get("container_ok")) for lane in before] == [("unit", True), ("hidden", True)]

    _add_the_role(box, repo)
    after = tomllib.loads((repo / "crapkit.toml").read_text(encoding="utf-8"))["lane"]
    assert [(lane["name"], lane.get("container_ok"), lane.get("role")) for lane in after] == [
        ("unit", True, None), ("hidden", True, "held_out")]

    monkeypatch.setattr(profiles, "in_container", lambda: False)
    host = _repo(box, CONFIG, name="on-host")
    on_host = tomllib.loads((host / "crapkit.toml").read_text(encoding="utf-8"))["lane"]
    assert [(lane["name"], lane.get("container_ok")) for lane in on_host] == [("unit", None), ("hidden", None)]


@pytest.mark.kit
def test_masked_zeros_lane_seconds_in_check_config_payload(tmp_path):
    """_masked zeros numeric seconds in both structuredContent and content text
    so held vs plain runs differing by 0.1s still compare equal."""
    def fake_run(argv, **_kwargs):
        return SimpleNamespace(stdout='{"runs": []}' if argv[0] == "crapkit" else "")

    box = SimpleNamespace(run=fake_run)

    def answer(seconds: float) -> str:
        payload = {"lanes": [{"name": "unit", "seconds": seconds}, {"name": "other", "seconds": None}]}
        return json.dumps({"content": [{"type": "text", "text": json.dumps(payload, sort_keys=True) + "\n"}],
                           "isError": False, "structuredContent": payload}, sort_keys=True)

    masked_a, masked_b = _masked(box, tmp_path, answer(0.1)), _masked(box, tmp_path, answer(0.2))
    assert masked_a == masked_b
    assert '"seconds": 0' in masked_a and '"seconds": null' in masked_a
    assert "0.1" not in masked_a and "0.2" not in masked_b
