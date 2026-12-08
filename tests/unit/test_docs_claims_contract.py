"""The docs make claims a reader copies and runs. These pin the checkable ones.

A transcript nobody can reproduce, an install route pinned to a ref that does
not exist, a flag whose position is never shown: each one costs a reader a
failed command and a hunt. Every assertion here compares a documented string
against the code, the git history or the scaffolder that produces it.
"""
import json
import re
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

import pytest

from crapkit import invocation
from crapkit.config import Config
from crapkit.lane_command import python_token
from crapkit.churn import parse_git_log
from crapkit.cli.parser import build_parser
from crapkit.scaffold import (detect_lanes, gitignore_entries, live_lanes, npm_package,
                              starter_toml)
from crapkit.score import grade

ROOT = Path(__file__).resolve().parent.parent.parent
PY_SCOPES = {"calc": ("python",)}
JS_SCOPES = {"src": ("typescript",)}
# The package.json the TypeScript quickstart's repo carries: a `test` script and
# vitest in devDependencies is what makes it "a vitest repo".
TS_PACKAGE = npm_package({"scripts": {"test": "vitest run"},
                          "devDependencies": {"vitest": "^2.0.0"}})
# `N functions scored: 2 measured / 1 no-lane, 1 over ceiling 6, CRAP load 3.0, grade F`,
# zero buckets dropped, the ceiling labelled one way or the other.
_SUMMARY = re.compile(
    r"(\d+) functions scored(?:: ([^,]+))?, (\d+) over (?:ceiling \d+|their ceilings \([^)]*\)),"
    r" CRAP load [\d.]+, grade (\S+)")
_BUCKET = re.compile(r"(\d+) (measured|untested|excluded|no-lane|cc-only)")


@lru_cache(maxsize=None)
def _doc(name: str) -> str:
    """One read per page for the whole module. Every assertion below reaches for
    a page, most of them several times; uncached that is ~120 filesystem reads of
    the same six files. The page name is the only thing that invalidates it: the
    docs cannot change while the suite runs."""
    return (ROOT / name).read_text(encoding="utf-8")


def _section(text: str, heading: str) -> str:
    """The body under one heading, down to the next heading of the same depth."""
    lines = text.splitlines()
    assert heading in lines, f"the docs lost their {heading!r} heading"
    depth = heading.split(" ", 1)[0] + " "
    rest = lines[lines.index(heading) + 1:]
    end = next((i for i, ln in enumerate(rest) if ln.startswith(depth)), len(rest))
    return "\n".join(rest[:end])


def _table_row(text: str, first_cell: str) -> str:
    rows = [ln for ln in text.splitlines() if ln.startswith(f"| {first_cell} |")]
    assert len(rows) == 1, f"expected one row for {first_cell!r}, found {len(rows)}"
    return rows[0]


_TOML_BLOCK = re.compile(r"^```toml\n(.*?)^```", re.M | re.S)
_SCOPES_LINE = re.compile(r"^scopes = \[(.*)\]$", re.M)
_LANE_PAGES = ("README.md", "docs/lanes.md", "docs/configuration.md")


def _with_scopes(body: str) -> str:
    """A lane-only block, given the scopes it names. Half the examples on the
    lanes page show a `[[lane]]` alone, and the loader refuses a config with no
    scope — the language is irrelevant to what these assertions read."""
    if "[[scope]]" in body:
        return body
    named = {name.strip(' "') for line in _SCOPES_LINE.findall(body)
             for name in line.split(",")}
    return "".join(f'[[scope]]\nname = "{name}"\npaths = ["{name}"]\n'
                   f'languages = ["python"]\n\n' for name in sorted(named)) + body


def _lane_examples():
    """(page, config) for every fenced toml block in the docs that declares a lane."""
    from crapkit.config import load_config_text

    return [(page, load_config_text(_with_scopes(body))) for page in _LANE_PAGES
            for body in _TOML_BLOCK.findall(_doc(page)) if "[[lane]]" in body]


def test_every_lane_example_in_the_docs_comes_back_from_doctor_clean():
    """A reader copies one of these blocks into their own repo. Four istanbul
    examples and the lanes page's own opening lane declared no results_artifact,
    so the copy came back with a WARN the page never mentioned."""
    from crapkit.cli.admin import _doctor_results_artifacts
    from crapkit.doctor import artifact_litter, scope_top_dirs

    examples = _lane_examples()

    assert len(examples) >= 6, "the blocks stopped being found, so nothing is checked"
    for page, cfg in examples:
        assert [f.text for f in _doctor_results_artifacts(cfg)] == [], page
        assert artifact_litter(cfg.lanes, scope_top_dirs(cfg.scopes)) == (), page


def _py_lanes():
    """The lane init writes where no venv in the tree carries pytest: the
    `{python}` launcher token, which reads as this OS's python at load."""
    return detect_lanes(frozenset({"pyproject.toml"}), None, interpreter=python_token())


def _js_lanes():
    return detect_lanes(frozenset(), {"": TS_PACKAGE})


def test_the_precommit_rev_the_readme_prints_resolves_as_a_commit():
    """Route 3 is copy-pasted into .pre-commit-config.yaml, where `rev` is a git
    ref. A ref that does not exist fails at install time, not at gate time."""
    (rev,) = re.findall(r"^\s+rev: (\S+)", _doc("README.md"), re.M)
    resolved = subprocess.run(["git", "rev-parse", "--verify", f"{rev}^{{commit}}"],
                              cwd=ROOT, capture_output=True, text=True)
    assert resolved.returncode == 0, f"README pins rev {rev!r}, which resolves to nothing"


def test_the_install_section_shows_a_local_clone_install():
    """A reader who cloned the repo needs a printed install that works from the
    clone root; the old `pip install ./crapkit` form failed there (round 4)."""
    section = _section(_doc("README.md"), "## Install")
    assert "pip install ." in section
    assert "clone root" in section


def test_the_parser_takes_repo_only_after_the_subcommand():
    args = build_parser().parse_args(["worklist", "--repo", "/tmp/x"])
    assert args.repo == "/tmp/x"
    with pytest.raises(SystemExit) as exit_code:
        build_parser().parse_args(["--repo", "/tmp/x", "worklist"])
    assert exit_code.value.code == 2, "the intuitive order is an argparse usage error"


def test_the_subcommands_section_shows_where_repo_goes():
    section = _section(_doc("README.md"), "## Subcommands")
    assert "worklist --repo" in section, "no worked example of the flag's position"


def test_the_typescript_quickstart_starts_with_init():
    """The section is a runnable sequence. Its first crapkit call cannot be one
    that needs the config a later step writes."""
    calls = re.findall(r"^\$ crapkit (\S+)", _section(_doc("README.md"),
                                                      "## Quickstart: TypeScript"), re.M)
    assert calls[0] == "init", f"the TS quickstart opens with `crapkit {calls[0]}`"


def test_the_typescript_quickstart_shows_the_fix_that_earns_its_last_transcript():
    """Its closing transcript is grade A+. Something has to remove the debt
    between the first coverage line and that one."""
    section = _section(_doc("README.md"), "## Quickstart: TypeScript")
    assert re.search(r"^### \d+\. Fix it$", section, re.M), "no fix step, but a fixed score"


def test_the_python_quickstart_prints_the_gitignore_line_init_writes():
    entries = gitignore_entries(live_lanes(_py_lanes(), PY_SCOPES))
    assert f"added to .gitignore: {', '.join(entries)}" in _doc("README.md")


# The quickstart runs init on tools/demo/fixture: calc/ beside tests/, and a
# pyproject naming no testpaths, so the scoped-tests entry is the whole-suite
# form naming tests/. The README block has to be that repo's, not a bare call's.
DEMO_FILES = ("calc/__init__.py", "calc/grade.py", "calc/parse.py", "calc/report.py",
              "pyproject.toml", "tests/test_parse.py", "tests/test_report.py")


def test_the_python_quickstart_prints_the_config_init_writes():
    """Including the commented lane template, which is what the prose above the
    block promises init leaves behind. The demo repo carries no venv, so init
    names the interpreter with the launcher token wherever `{python}` resolves."""
    assert starter_toml(PY_SCOPES, _py_lanes(), interpreter=python_token(),
                        tracked=DEMO_FILES) in _doc("README.md")


def test_the_typescript_quickstart_prints_the_gitignore_line_init_writes():
    """One line, `.crapkit/`: a routed js lane leaves nothing else behind. A
    reader who sees a second entry here is reading a stale transcript."""
    entries = gitignore_entries(live_lanes(_js_lanes(), JS_SCOPES))
    assert f"added to .gitignore: {', '.join(entries)}" in _doc("README.md")


def test_the_typescript_quickstart_prints_the_lane_init_writes():
    """Both halves: the command, whose reportsDirectory flag is the mechanism the
    section explains, and the artifact path the failure transcript names."""
    (lane,) = _js_lanes()
    readme = _doc("README.md")
    assert lane.command in readme
    assert lane.artifact in readme


def _stop_sections() -> tuple[str, str]:
    return (_section(_doc("AGENTS.md"), "## The termination rule"),
            _section(_doc("docs/agent-json.md"), "### `reasons`, and the stop condition"))


def test_the_stop_condition_reads_the_same_in_agents_and_agent_json():
    """Two files tell an agent when to stop looping, and the rule has three
    clauses. A queue that hands back nothing is a finished burn-down only when no
    claim is hiding a row and no lane-less scope is holding debt."""
    for section in _stop_sections():
        assert "empty" in section
        assert "skipped_claimed" in section
        assert "no_lane_over_target" in section


def test_the_all_ok_count_does_not_carry_a_stop_instruction_of_its_own():
    """It used to end in a bolded "The work is done. Stop looping.", which fired
    while a ccn-9 no-lane function sat over its ceiling."""
    rule, _ = _stop_sections()

    paragraph = next(p for p in rule.split("\n\n")
                     if "all_remaining_at_or_under_target: N" in p)

    assert "stop" not in paragraph.lower(), "one stop instruction, with every clause on it"


def test_the_json_pages_stop_sentence_carries_every_clause():
    _, stop = _stop_sections()

    paragraph = next(p for p in stop.split("\n\n") if "stop condition" in p)

    assert "skipped_claimed" in paragraph and "no_lane_over_target" in paragraph


def test_the_below_floor_move_says_an_over_ceiling_row_is_never_stuck_there():
    row = _table_row(_section(_doc("AGENTS.md"), "## The termination rule"), "`below_floor`")
    assert "over ceiling" in row, "the move cell must say why ignoring these rows is safe"
    assert "over target" not in row, "ceiling is the concept; target is the config key"


def test_the_untested_note_sends_an_agent_to_write_a_test():
    """`uncovered_lines: null` on a clean tree is normally flag untested: no test
    imports the file, so no artifact ever mentions it. Committing changes nothing."""
    payloads = _section(_doc("AGENTS.md"), "## Picking an item")
    assert "untested" in payloads
    assert "first test" in payloads


def test_the_multi_scope_recipe_is_a_template_with_no_files_placeholder():
    """With several templated scopes, a test file outside every scope routes
    nowhere and a source file collects no tests. A template that names its own
    suite is the way out."""
    step = _section(_doc("AGENTS.md"), "## 4. Run the owning scope's tests")
    templates = re.findall(r"^    \w+ = \"(.+)\"$", step, re.M)
    assert templates, "step 5 shows no scoped_tests template at all"
    assert any("{files}" not in t for t in templates)


def test_no_doc_still_calls_a_files_less_template_a_config_error():
    row = _table_row(_doc("docs/configuration.md"), "`scoped_tests`")
    assert "config error" not in row
    assert "whole suite" in row


def test_a_one_timestamp_log_counts_each_commit_once():
    """What the README says about a one-commit repo: with no range to weight
    against each commit counts once, so risk is ccn times one. Age is not the
    input; position in the log is, and commits minutes apart already rank."""
    minute = 60
    same = parse_git_log(_git_log([1_787_000_000] * 3))["util/stats.py"]
    apart = parse_git_log(_git_log([1_787_000_000 + n * minute for n in (0, 12, 25)]))
    assert same.weight == 3.0
    assert apart["util/stats.py"].weight > 0.5, "commits minutes apart already rank"


def _git_log(stamps: list[int]) -> str:
    """One `git log --format=%x01%an%x02%at --name-only` block per commit."""
    return "".join(f"\x01ann\x02{ts}\nutil/stats.py\n" for ts in stamps)


@pytest.mark.parametrize("page", ["README.md", "AGENTS.md", "docs/lanes.md",
                                  "docs/ratchet.md", "docs/agent-json.md"])
def test_every_coverage_summary_in_the_docs_adds_up(page: str):
    """A pasted summary line is arithmetic: the printed buckets sum to the corpus and
    the letter follows from the over-ceiling share of the judged functions, which on
    a partial run leaves the unmeasured scopes' no-lane rows out. A hand-edited
    number breaks one."""
    lines = _doc(page).splitlines()
    for n, line in enumerate(lines):
        m = _SUMMARY.search(line)
        if not m:
            continue
        total, buckets, over, letter = m.groups()
        counts = {word: int(k) for k, word in _BUCKET.findall(buckets or "")}
        assert sum(counts.values()) == int(total), f"{page}: buckets sum to {counts}, not {total}"
        partial = n > 0 and lines[n - 1].startswith("partial run (")
        judged = int(total) - (counts.get("no-lane", 0) if partial else 0)
        assert grade(int(over), judged) == letter, f"{page}: {over}/{judged} is not {letter}"


# --- the gate a reader installs from Route 1 ---------------------------------

def _route_one() -> str:
    return _section(_doc("README.md"), "### Route 1: `.git/hooks/pre-commit` (local, not committed)")


def test_route_one_carries_a_powershell_form_that_writes_no_byte_order_mark():
    """`Out-File` under PowerShell 5.1 writes UTF-16, and git answers `cannot spawn
    .git/hooks/pre-commit`. The form the page prints has to be the one that
    writes plain bytes, with the launcher's path quoted and forward-slashed so
    git's sh can exec it. The launcher, not `python`: a pipx or uv tool install
    has no python that imports crapkit."""
    block = _route_one()
    powershell = block[block.index("```powershell"):]

    assert "Set-Content" in powershell and "-Encoding ascii" in powershell, block
    assert "Out-File" not in powershell, "the form that writes the mark must not be the recipe"
    assert "-replace '\\\\', '/'" in powershell, "the launcher path is forward-slashed"
    assert "exec '$crapkit' hook-precommit" in powershell, "quoted, as sh reads it"
    assert "cannot spawn" in block, "the failure the form avoids is named"


def test_route_one_powershell_stops_when_no_crapkit_is_on_path():
    """Without -ErrorAction Stop, Get-Command only writes an error: the block
    goes on and writes `exec '' hook-precommit`, and every commit then fails on
    a hook that names nothing."""
    block = _route_one()
    powershell = block[block.index("```powershell"):]

    assert "(Get-Command crapkit -ErrorAction Stop).Source" in powershell


def test_route_one_says_which_powershell_writes_the_mark():
    """Measured: Windows PowerShell 5.1 writes UTF-16 behind a mark from `>` and
    `Out-File`, and a UTF-8 mark from `Out-File -Encoding utf8`; PowerShell 7.6
    writes no mark from any of the three. The page said `Out-File` and `>` write
    one, which a pwsh 7 reader can check and find false."""
    block = " ".join(_route_one().split())

    assert "Windows PowerShell 5.1" in block and "PowerShell 7 writes no mark" in block, block


def test_the_gate_section_says_a_set_hooks_path_moves_every_hook():
    """A global `core.hooksPath`, or the one husky writes, makes git skip
    `.git/hooks`: Route 1 then armed nothing, and husky set the path back over
    Route 2's on the next `npm install`."""
    section = " ".join(_section(_doc("README.md"), "## The gate").split())

    assert "git config core.hooksPath" in section
    assert "`.husky/pre-commit`" in section, "husky repos add the line to husky's own hook"


# The lines README's hook body is made of, as a block writes each one. Decision
# (f): the crapkit launcher first, then uvx, so a pipx, uv tool or uvx install
# reaches the gate. `exec python -m crapkit` alone refused every commit on a
# machine whose PATH has no `python` (Debian, Ubuntu) and on every pipx or uv
# tool install, whose interpreter is not the one on PATH.
HOOK_BODY = ("command -v crapkit >/dev/null 2>&1 && exec crapkit hook-precommit",
             "command -v uvx >/dev/null 2>&1 && exec uvx crapkit hook-precommit",
             "exec python -P -m crapkit hook-precommit")
FENCE_NAMES = {"sh": "sh", "powershell": "PowerShell", "yaml": "YAML"}


def _route_blocks() -> dict[str, list[tuple[str, bool]]]:
    """Each README route's fenced blocks, by route number: the fence language,
    and whether the block writes both lines of the hook body."""
    gate = _section(_doc("README.md"), "## The gate")
    return {number: [(lang, all(line in block for line in HOOK_BODY))
                     for lang, block in re.findall(r"^```(\w+)\n(.*?)^```$", body, re.M | re.S)]
            for number, body in re.findall(r"^### Route (\d):[^\n]*\n(.*?)(?=^### |\Z)", gate, re.M | re.S)}


def _body_routes(routes: dict[str, list[tuple[str, bool]]]) -> set[str]:
    return {number for number, blocks in routes.items() if any(writes for _, writes in blocks)}


def _forms_without_the_body(routes: dict[str, list[tuple[str, bool]]]) -> set[str]:
    """The blocks, in routes that write the hook body, that write something else."""
    return {f"Route {number}'s {FENCE_NAMES[lang]} form"
            for number in _body_routes(routes) for lang, writes in routes[number] if not writes}


def test_the_gate_section_names_the_routes_that_write_the_hook_body():
    """The section said every route below writes the same hook body. Route 1's
    PowerShell form bakes in the launcher's path instead, Route 3 hands `crapkit
    hook-precommit` to the pre-commit framework, and Route 4 gates in CI with no
    hook: the sentence names the routes whose blocks write the body, and the
    section names each form in them that does not."""
    routes = _route_blocks()
    intro = " ".join(_section(_doc("README.md"), "## The gate").split("\n### Route 1")[0].split())
    claim = next((s for s in re.split(r"(?<=\.)\s+", intro) if "hook body" in s), "")

    assert set(re.findall(r"Route (\d)", claim)) == _body_routes(routes), claim
    assert _forms_without_the_body(routes) <= set(re.findall(r"Route \d's \w+ form", intro)), intro


def test_route_one_says_git_refuses_the_commit_a_marked_hook_cannot_spawn():
    """Measured on git 2.43.0.windows.1: a hook starting with a UTF-8 or UTF-16
    byte-order mark fails `git commit` with exit 1 and HEAD unchanged. The page
    said git let the commit through."""
    block = " ".join(_route_one().split())

    assert "lets it through" not in block
    assert "refuses every commit" in block, block


# --- the gate a reader installs from Route 2 ---------------------------------

def _route_two() -> str:
    return _section(_doc("README.md"), "### Route 2: a committed hooks directory")


def test_route_two_marks_the_hook_executable_before_the_commit_that_carries_it():
    """Run in the printed order, the old block left HEAD at 100644: `--chmod`
    writes the index, and the commit had already happened."""
    block = _route_two()
    order = [block.index(cmd) for cmd in
             ("git add ", "git update-index --chmod=+x githooks/pre-commit",
              'git commit -m "add crapkit gate hook"', "git config core.hooksPath githooks")]

    assert order == sorted(order), "the printed order has to be a working order"


def test_route_two_pins_the_hooks_line_endings():
    """A shebang line ending in CR is a bad-interpreter error on Linux and
    macOS, and Windows' default `core.autocrlf` produces one."""
    assert "githooks/pre-commit text eol=lf" in _route_two()


def test_route_two_creates_the_directory_it_writes_into():
    """`.git/hooks/` already exists, so Route 1 works without a mkdir. Route 2's
    directory does not, and the block was copy-pasteable only in Route 1's repo."""
    block = _route_two()
    assert "mkdir -p githooks" in block
    assert block.index("mkdir -p githooks") < block.index("githooks/pre-commit <<")
    assert all(line in block for line in HOOK_BODY), "no script body to write"


# --- one hook body on every page that writes one ------------------------------

def _handbook_hook() -> str:
    """The script the handbook's printf writes, with printf's \\n expanded."""
    import html

    page = html.unescape(_doc("docs/handbook.html"))
    (line,) = [ln for ln in page.splitlines() if ln.startswith("printf '#!/bin/sh")]
    return line.split("'")[1].replace("\\n", "\n")


@pytest.mark.parametrize("written", [
    pytest.param(_route_one, id="route-1"),
    pytest.param(_route_two, id="route-2"),
    pytest.param(_handbook_hook, id="handbook"),
])
def test_every_printed_sh_hook_calls_the_crapkit_launcher_first(written):
    assert "#!/bin/sh\n" + "".join(f"{line}\n" for line in HOOK_BODY) in written()


def test_the_gate_section_names_the_order_the_hook_tries():
    gate = " ".join(_section(_doc("README.md"), "## The gate").split())

    assert "the `crapkit` command" in gate
    assert "then `uvx crapkit`, then `python -P -m crapkit`" in gate


# What each line of the hook body runs, as the prose names it.
BODY_LAUNCHERS = {"crapkit hook-precommit": "`crapkit`", "uvx crapkit": "`uvx`", "python -P -m crapkit": "`python`"}


def test_every_line_of_the_hook_body_has_a_launcher_the_prose_names():
    assert all(any(run in line for run in BODY_LAUNCHERS) for line in HOOK_BODY)


def test_the_gate_section_names_every_launcher_where_it_says_git_refuses_every_commit():
    """With uv installed, the uvx line runs the gate, so a PATH with no
    `crapkit` command and no `python` that imports it still commits through
    the gate. The sentence that says git refuses every commit named only
    those two."""
    intro = " ".join(_section(_doc("README.md"), "## The gate").split("\n### Route 1")[0].split())
    (refusal,) = [s for s in re.split(r"(?<=\.)\s+", intro) if "refuses every commit" in s]

    assert [name for name in BODY_LAUNCHERS.values() if name not in refusal] == [], refusal


def test_the_handbook_callout_names_every_line_the_hook_tries():
    """The Enforcement callout told a reader the hook runs `crapkit`, then
    `python -m crapkit`; the block above it writes a uvx line between them."""
    import html

    page = _doc("docs/handbook.html")
    section = page.split("<h3>Enforcement: seed the ratchet, then arm the hook</h3>", 1)[1].split("<h3", 1)[0]
    callout = " ".join(html.unescape(re.sub(r"<[^>]+>", "", section.split('class="callout', 1)[1])).split())

    assert [run for run in BODY_LAUNCHERS if run.split(" hook")[0] not in callout] == [], callout


def test_the_install_section_says_what_to_run_when_pip_refuses():
    """PEP 668 Pythons (Debian 12, Ubuntu 23.04+, Homebrew, uv) refuse the
    Install line with externally-managed-environment. The section names the
    refusal and routes that need no --break-system-packages."""
    refuses = _section(_doc("README.md"), "### When pip refuses")

    assert "error: externally-managed-environment" in refuses
    for line in ("pipx install crapkit", "uv tool install crapkit", "pipx ensurepath", "uv tool update-shell"):
        assert line in refuses, line


# --- the full-suite rule -----------------------------------------------------

def _full_suite_refusal(command: str) -> str:
    """The guard's own words for one lane command, or "" when it allows it:
    the lint coverage and verify run before any lane."""
    from crapkit.config import load_config_text
    from crapkit.errors import ConfigError
    from crapkit.lane_command import refuse_lint

    toml = ('[[scope]]\nname = "py"\npaths = ["pylib"]\nlanguages = ["python"]\n'
            f'[[lane]]\nname = "py"\ncommand = "{command}"\n'
            'artifact = "cov.json"\nparser = "coveragepy"\nscopes = ["py"]\n')
    try:
        refuse_lint(None, load_config_text(toml).lanes)
    except ConfigError as exc:
        return str(exc)
    return ""


def test_the_lanes_page_prints_the_full_suite_refusal_the_guard_produces():
    """Both transcripts under the rule are captured output. Reword the refusal
    and this pins the page to the new text instead of leaving a reader chasing
    a remedy the tool no longer offers."""
    page = _doc("docs/lanes.md")
    printed = _full_suite_refusal("python -m pytest -q pylib/unit")

    assert printed, "the guard stopped refusing the command the page prints"
    assert printed.replace("'py'", "'api'").replace("'pylib/unit'", "'api'") in page
    assert printed in page, "the -q transcript goes stale silently"


@pytest.mark.parametrize("command", ["python -m pytest -n 8",
                                     "python -m pytest -o timeout=300",
                                     "python -m pytest -p no:randomly",
                                     "python -m pytest --deselect tests/test_x.py::test_slow"])
def test_every_flag_value_the_lanes_page_calls_allowed_is_allowed(command: str):
    """The page lists four commands as passing the guard. Each one runs here."""
    assert command.split("pytest ", 1)[1] in _doc("docs/lanes.md")
    assert _full_suite_refusal(command) == ""


@pytest.mark.parametrize("flag_and_value", ["--config vitest.ci.ts",
                                            "--exclude src/legacy.cjs",
                                            "--reporter ./tools/my-reporter.ts"])
def test_every_vitest_option_value_the_lanes_page_calls_allowed_is_allowed(flag_and_value: str):
    """Same claim on the istanbul side: a source path that is an option's value
    is not the file filter the coverage guard refuses."""
    from crapkit.config import load_config_text
    from crapkit.lane_command import refuse_lint

    assert flag_and_value in _doc("docs/lanes.md")
    toml = ('[[scope]]\nname = "src"\npaths = ["src"]\nlanguages = ["javascript"]\n'
            '[[lane]]\nname = "unit"\n'
            f'command = "vitest run --coverage {flag_and_value}"\n'
            'artifact = "cov.json"\nparser = "istanbul"\nscopes = ["src"]\n')

    refuse_lint(None, load_config_text(toml).lanes)


# --- a lane command problem stops only coverage and verify -------------------
#
# Config load no longer reads a lane's command. Each page that lists exit 3 or
# shows the refusal says which commands refuse, and that the reads answer.

_LINT_CLAIMS = {
    "README.md": ["(`coverage` and `verify` only, before any lane runs: `doctor` FAILs it, and "
                  "every read answers with one stderr line that points at `doctor`)"],
    "docs/lanes.md": ["`coverage` and `verify` refuse a lane command that narrows its run with "
                      "exit 3 before any\nlane runs",
                      "`crapkit: a lane command has a problem that stops coverage and verify; "
                      "`crapkit doctor` names it`"],
    "docs/agent-json.md": ["A lane command that narrows its run is this for `coverage` and "
                           "`verify` alone, before any lane runs",
                           "A lane command problem stops neither the server nor its reads"],
    "plugin/skills/crapkit-recover/SKILL.md": [
        "a lane command the guard refuses (`coverage` and `verify` only; reads answer with one "
        "stderr line pointing at `crapkit doctor`, which FAILs the lane)",
        "Exit 3 fires before any lane runs"],
    "docs/handbook.html": ["for <code>coverage</code> and <code>verify</code> alone a lane "
                           "command that narrows its run"],
    "docs/upgrading.md": ["A CI step that relied\non `worklist` exiting 3 for a bad lane now runs "
                          "`crapkit doctor`"],
}


@pytest.mark.parametrize("page", sorted(_LINT_CLAIMS))
def test_each_page_says_a_lane_command_problem_stops_only_coverage_and_verify(page):
    text = _doc(page)

    assert [claim for claim in _LINT_CLAIMS[page] if claim not in text] == []


def test_the_pages_pointer_is_the_line_a_read_prints(tmp_path, capsys):
    from crapkit import config
    from crapkit.cli._shared import _lane_lint_pointer

    lane = config.Lane("py", "python -m pytest tests", "cov.json", "coveragepy", ("py",))
    _lane_lint_pointer(tmp_path, config.Config(lanes=(lane,)))
    printed = capsys.readouterr().err.strip()
    spelled = printed.split("`")[1].removesuffix(" doctor")

    assert printed.replace(f"`{spelled} doctor`", "`crapkit doctor`") in _doc("docs/lanes.md")


# --- the trusted baseline ----------------------------------------------------

def test_the_readme_prints_the_taint_warning_the_code_produces():
    """The subsection quotes a captured warning. Reword the message and this
    pins the doc to the new text rather than leaving a transcript nobody can
    reproduce."""
    from crapkit.cli.verifying import _taint_note
    from crapkit.store import BaselinePick

    pick = BaselinePick(run={"id": 1, "commit": "88012a148f6d0a1b2c3d4e5f60718293a4b5c6d7"},
                        skipped={"id": 3}, blocker={"id": 2, "findings": 1})

    assert f"warning: {_taint_note(pick)}" in _doc("README.md")


def test_the_60_second_start_prints_the_first_commit_refusal_git_reads_raise():
    """The start quotes what `coverage` says in a repo with no commit; before
    this it said git's own "ambiguous argument 'HEAD'"."""
    from crapkit.gitio import _NO_COMMIT

    start = _section(_doc("README.md"), "## The 60-second start")

    assert f"crapkit: {_NO_COMMIT.format(root='/repo')}\n" in start


def test_the_ratchet_page_prints_the_refusal_seed_raises_on_an_untrusted_store(tmp_path,
                                                                              monkeypatch):
    """docs/ratchet.md quotes the refusal a store with no trusted run produces.

    The page's session is `$ crapkit ratchet seed`, so the refusal it quotes is
    the one a console-script run prints. The message names `crapkit` only when
    PATH resolves it to this interpreter's console script, which a checkout run
    through PYTHONPATH has not got.
    """
    from crapkit.cli.ratchet_cmds import _latest_full_run
    from crapkit.errors import CrapkitError
    from crapkit.snapshot import InventoryRow
    from crapkit.store import SnapshotStore

    monkeypatch.setattr(invocation, "_runs_here", lambda found: True)
    store = SnapshotStore(tmp_path / "crap.sqlite")
    store.write_run(commit="a" * 40, tool_versions={},
                    rows=[InventoryRow("src", "src/a.py", "f( )", 1, 9, 7, 5, 5, 8, 1, 2)],
                    kind="inventory")
    with pytest.raises(CrapkitError) as exc:
        _latest_full_run(store)

    assert f"crapkit: {exc.value}" in _doc("docs/ratchet.md")


def test_the_ratchet_page_prints_the_skip_clause_the_seed_line_appends():
    from crapkit.cli.ratchet_cmds import _skip_note

    assert _skip_note([{"id": 2}]) in _doc("docs/ratchet.md")
    assert _skip_note([]) == "", "the ordinary line stays as it was"


def test_the_lanes_page_prints_the_crashed_worker_refusal_the_parser_raises():
    """The lane transcript is a captured refusal. Reword the message and this
    pins the page to the new text instead of leaving a line nobody reproduces."""
    from crapkit.errors import ToolError
    from crapkit.junitparse import suite_summary

    crashed = (ROOT / "tests" / "fixtures" / "recorded"
               / "junit_xdist_worker_crash.xml").read_text(encoding="utf-8")
    with pytest.raises(ToolError) as exc:
        suite_summary(crashed)

    assert f"crapkit: lane 'py' FAILED: {exc.value}" in _doc("docs/lanes.md")


_ROOT = Path("/repo")


def _read(lane, paths, root: Path) -> tuple:
    """(measured keys, the reader's record of unplaced keys) for a coverage.py
    report keying these paths, read against `root`."""
    import tempfile

    from crapkit import coverage_py

    region = {"start_line": 1, "executed_lines": [1], "missing_lines": [],
              "summary": {"covered_lines": 1, "num_statements": 1,
                          "num_branches": 0, "covered_branches": 0}}
    report = {"meta": {"branch_coverage": True},
              "files": {path: {"missing_lines": [], "functions": {"f": region}}
                        for path in paths}}
    unplaced: dict = {}
    with tempfile.TemporaryDirectory() as scratch:
        artifact = Path(scratch) / "py.json"
        artifact.write_text(json.dumps(report), encoding="utf-8")
        per_file, _, _ = coverage_py.read(lane, root, artifact, unplaced=unplaced)
    return per_file, unplaced


def _judged(paths, root: Path = _ROOT) -> tuple:
    """(refusal or None, stderr) for a lane whose scopes declare `src` and whose
    artifact measured these paths, read and judged against `root`."""
    import io
    from contextlib import redirect_stderr

    from crapkit.config import Lane
    from crapkit.errors import ToolError
    from crapkit.lanes import _judge_artifact_scope

    lane = Lane(name="py", command="true", artifact=".crapkit/cov/py.json",
                parser="coveragepy", scopes=("src",))
    coverage, unplaced = _read(lane, paths, root)
    err = io.StringIO()
    try:
        with redirect_stderr(err):
            _judge_artifact_scope(lane, coverage, {"src": ("src",)}, root, unplaced)
    except ToolError as raised:
        return raised, err.getvalue()
    return None, err.getvalue()


_OTHER_TREE = ("/other/checkout/src/faro/core.py", "/other/checkout/src/faro/util.py",
               "/other/checkout/src/faro/widgets.py")


def test_the_lanes_page_prints_the_wrong_tree_refusal_the_lane_raises():
    """Both halves of the exit-5 refusal are captured output, not paraphrase.
    The page shipped a transcript written before the message settled: it said
    "does not describe this checkout" and "Set path_prefix on the lane", neither
    of which the lane emits."""
    refusal, _ = _judged(_OTHER_TREE)

    assert f"crapkit: lane 'py' FAILED: {refusal}" in _doc("docs/lanes.md")


_ABSOLUTE_IN_TREE = ("/repo/src/faro/core.py", "/repo/src/faro/util.py")


def test_the_lanes_page_prints_the_absolute_in_tree_refusal_the_lane_raises():
    """The verdict the page did not have. Absolute paths under this very root
    used to be quoted under "describes a different tree", with advice about
    venvs and path_prefix that has nothing to do with the cause."""
    refusal, _ = _judged(_ABSOLUTE_IN_TREE)

    assert f"crapkit: lane 'py' FAILED: {refusal}" in _doc("docs/lanes.md")


def test_the_lanes_page_prints_the_in_tree_warning_too():
    """The other verdict. A page that shows only the refusal reads as if any
    zero overlap fails the lane, and the greenfield case is the common one."""
    refusal, err = _judged(("tests/test_core.py",))

    assert refusal is None, "in-tree paths warn and score on"
    assert err.strip() in _doc("docs/lanes.md")


_SUBDIR_SHAPE = "faro/core.py"
_RECOVER_SECTION = ('## "measured N file(s), none of them under the paths its scopes '
                    'declare"')


def test_the_recover_skill_files_each_path_shape_under_the_verdict_it_gets():
    """The skill filed both shapes under one heading reading "A different exit-5
    refusal". An agent handed a green run with a stderr note went hunting for a
    lane failure that never happened; one handed a real exit 5 worked the first
    row and set `path_prefix`, which cannot rebase an absolute path at all."""
    refusal, _ = _judged(_OTHER_TREE)
    warned, err = _judged((_SUBDIR_SHAPE,))
    assert refusal is not None and warned is None, "the code's two verdicts"

    section = _section(_doc("plugin/skills/crapkit-recover/SKILL.md"), _RECOVER_SECTION)
    rows = [line for line in section.splitlines() if line.startswith("| ")]

    subdir = [line for line in rows if _SUBDIR_SHAPE in line]
    assert subdir, "the shape a reader arrives with is still in the table"
    assert all("exit 5" not in line for line in subdir), "that shape never exits 5"
    assert all("warning" in line for line in subdir)

    outside = [line for line in rows if "absolute" in line]
    assert outside and all("exit 5" in line for line in outside)

    assert "will score untested" in err and "will score untested" in section,         "the warning's own words, so a reader can search for what they saw"


def _stale_lane(root: Path, moved: tuple) -> tuple:
    """(lane, scope paths, git, recorded blob ids) for the pages' `py` lane: its
    run measured calc/grade.py and calc/hot.py at 525a3276065, and the files in
    `moved` hold other bytes now. That commit is not in this repo, so only the
    blob ids the stamp recorded are judged."""
    from types import SimpleNamespace

    from crapkit.config import Lane
    from crapkit.lane_sources import record
    from crapkit.lanes import write_stamps

    lane = Lane(name="py", command="true", artifact=".crapkit/cov/py.json",
                parser="coveragepy", scopes=("calc",))
    (root / ".crapkit" / "cov").mkdir(parents=True)
    (root / lane.artifact).write_text("{}", encoding="utf-8")
    (root / "calc").mkdir()
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    for name in ("calc/grade.py", "calc/hot.py"):
        (root / name).write_text("def f():\n    return 1\n", encoding="utf-8")
    recorded = {name: "0" * 40 if name in moved else blob
                for name, blob in record(root, ["calc/grade.py", "calc/hot.py"]).items()}
    write_stamps(root, {lane.artifact: {"commit": "525a3276065" + "0" * 29, "lane": "py",
                                        "blobs": recorded}})
    git = SimpleNamespace(root=root)
    return lane, {"calc": ("calc",)}, git, recorded


def test_the_lanes_page_prints_the_reuse_warning_the_lane_writes(tmp_path, capsys, monkeypatch):
    """The `--reuse-artifacts` transcript is the lane's own warning. The page
    quoted one that counted the changed files and named none of them."""
    from crapkit.lanes import _warn_stale_artifact

    monkeypatch.setattr(sys, "argv", ["crapkit"])
    lane, scopes, git, _ = _stale_lane(tmp_path, ("calc/grade.py", "calc/hot.py"))
    _warn_stale_artifact(git, lane, scopes)

    warning = capsys.readouterr().err.strip()
    assert warning and warning in _doc("docs/lanes.md")


def test_the_agent_json_page_prints_the_stale_note_the_reader_writes(tmp_path, monkeypatch):
    """The `measured` example of `uncovered_lines_note` is the note a file whose
    bytes moved gets. It said "files in its scopes changed" whatever the cause
    and named none."""
    from crapkit.lane_freshness import Freshness
    from crapkit.uncovered import MissingLines

    monkeypatch.setattr(sys, "argv", ["crapkit"])
    lane, scopes, _, _ = _stale_lane(tmp_path, ("calc/grade.py",))
    lines = MissingLines({}, "", Freshness(tmp_path, (lane,), scopes))
    note = lines.note_for("calc/grade.py")

    assert note and json.dumps(note, ensure_ascii=False) in _doc("docs/agent-json.md")
    assert lines.moved("calc/hot.py") == "", "a file whose bytes did not move keeps its lines"


def test_the_lanes_page_quotes_the_drop_threshold_the_code_warns_at():
    from crapkit.lane_results import SUITE_DROP_FRACTION, suite_drops

    assert f"**{SUITE_DROP_FRACTION:.0%}**" in _doc("docs/lanes.md")
    previous = [{"kind": "coverage", "lanes": {"py": {"tests_total": 20}}}]
    (note,) = suite_drops(lambda: previous, {"py": {"tests_total": 12}})
    assert f"crapkit: {note}" in _doc("docs/lanes.md")


def test_the_trusted_baseline_subsection_carries_every_clause():
    section = _section(_doc("README.md"), "### The trusted baseline")

    assert "verdict=-" in section, "the marker `runs list` prints goes unexplained"
    assert "--baseline 3" in section, "the deliberate-acceptance escape"
    assert "baseline" in _section(_doc("README.md"), "## Subcommands")


# --- two views, one run ------------------------------------------------------

def test_no_page_still_calls_the_two_views_one_queue():
    """worklist ranks by risk and lists rows next-item never offers; next-item
    ranks by crap. Four sentences used to say they were the same queue."""
    for page in ("README.md", "AGENTS.md", "docs/agent-json.md"):
        text = " ".join(_doc(page).lower().split())
        assert "the same queue" not in text, page
        assert "ranks the same set" not in text, page
        assert "never disagree" not in text, page


def test_both_pages_state_next_items_ordering_rule():
    for page, heading in (("README.md", "## Subcommands"),
                          ("docs/agent-json.md", "## `next-item`")):
        assert "crap` descending" in _section(_doc(page), heading), page


def test_the_readme_names_the_markers_the_worklist_row_prints():
    from crapkit.cli.queue import _row_marker

    assert [_row_marker(_marked(f, r)) for f, r in
            (("measured", "ok"), ("no-lane", "decompose"), ("measured", "add-tests"),
             (None, None))] == ["  ok", "  no-lane", "", ""]
    risk = _section(_doc("README.md"), "### Risk: what ranks the worklist")
    assert any(ln.startswith("  risk") and ln.endswith("  ok") for ln in risk.splitlines()), \
        "the captured transcript no longer shows the marker the prose explains"


def _marked(flag, remedy):
    from crapkit.worklist import WorklistEntry

    return WorklistEntry("util", "util/stats.py", "spread( values , cap )", 13, 21,
                         4, 4, 9, 5, 1, 1.08, 4.3, flag, remedy)


def test_the_typescript_quickstart_covers_the_split_before_it_verifies():
    """Step 5 ends at `rescore --gate` exit 0, which judges complexity alone.
    Run straight from there into verify and it exits 6: three of the new
    functions have no test behind them yet."""
    steps = [title for _, title in re.findall(
        r"^### (\d+)\. (.+)$", _section(_doc("README.md"), "## Quickstart: TypeScript"), re.M)]

    assert steps.index("Fix it") + 1 == steps.index("Cover the new pieces")
    assert steps.index("Cover the new pieces") + 1 == steps.index("Verify")


def test_the_test_writing_step_names_a_command_that_runs_the_suite():
    step = _section(_doc("README.md"), "### 6. Cover the new pieces")
    assert "npx vitest run" in step


def test_both_agent_surfaces_say_the_scope_and_exclude_flags_repeat():
    """The MCP tool types `exclude` as an array, so a reader who only sees the
    singular CLI flag concludes repetition is an MCP-only affordance."""
    table = _section(_doc("README.md"), "## Subcommands")
    assert "`--scope NAME` (repeatable)" in table
    assert "`--exclude FRAG` (repeatable)" in table
    assert "(repeatable)" in _section(_doc("AGENTS.md"), "## Picking an item")


# --- one formula, three places -----------------------------------------------

def test_est_splits_reads_the_same_in_both_agent_pages():
    formula = "`0` when `ccn <= target`, else `ceil(ccn / target)`"

    assert formula in _doc("AGENTS.md")
    assert formula in _doc("docs/agent-json.md")


def test_est_splits_in_the_tool_matches_the_formula_both_pages_print():
    """AGENTS.md printed a bare `ceil(ccn / target)`, which is 1 for every row at
    or under its ceiling. The payload answers 0 for all of them."""
    assert [_payload_splits(ccn) for ccn in (1, 6, 7, 13)] == [0, 0, 2, 3]


def _payload_splits(ccn: int) -> int:
    
    from crapkit.cli.queue import _next_item_payload
    from crapkit.score import ScoredRow
    from crapkit.uncovered import MissingLines
    from crapkit.worklist import admission

    row = ScoredRow("calc", "calc/grade.py", "f( )", 1, 9, ccn, ccn, ccn, 8, 0, 1,
                    0.0, "measured", float(ccn), "decompose")
    payload = _next_item_payload(row, admission({}, 5),
                                 Config(target=6),
                                 MissingLines({}, "no lanes here"))
    return payload["est_splits"]


# --- the stale-artifact move -------------------------------------------------

def test_no_page_says_committing_alone_clears_a_stale_artifact():
    """It does not: nothing rereads the artifact until a run does, and the
    staleness is about the file's bytes, which a commit leaves as they are. The
    runtime note has always said to rerun; the prose on both pages did not."""
    for page in ("AGENTS.md", "docs/agent-json.md"):
        text = " ".join(_doc(page).lower().split())
        assert "rerun `crapkit coverage`. committing changes nothing" in text, \
            f"{page} never names the working move"
        assert "committing (or the verify at the end of the loop) clears it" not in text


# --- the MCP argument a client validates against -----------------------------

def test_both_pages_type_the_mcp_exclude_argument_the_way_the_server_serves_it():
    from crapkit.mcp_server import tool_listing

    (served,) = [t for t in tool_listing() if t["name"] == "get_next_item"]
    assert served["inputSchema"]["properties"]["exclude"]["type"] == "array"
    for page in ("AGENTS.md", "docs/agent-json.md"):
        row = _table_row(_doc(page), "`get_next_item`")
        assert "array of strings" in row, f"{page} still types exclude as one string"


# --- setup steps a contributor follows ---------------------------------------

def _commands(text: str, heading: str) -> list[str]:
    """The command lines under one heading. AGENTS.md indents its blocks by four
    spaces, which is what tells a command from the prose around it."""
    return [ln.strip() for ln in _section(text, heading).splitlines()
            if ln.startswith("    ") and ln.strip()]


def test_contributing_setup_carries_every_step_agents_calls_mandatory():
    steps = _commands(_doc("AGENTS.md"), "## Setup")
    contributing = _doc("CONTRIBUTING.md")

    assert steps, "AGENTS.md lost its Setup commands"
    for step in steps:
        assert step in contributing, f"CONTRIBUTING.md is missing {step!r}"


# --- the start-editing packet ------------------------------------------------
#
# `brief --json` is step one of the burn-down loop: an agent reads the payload
# instead of exploring the repo. A field the page never names is a field nobody
# reads, which puts the agent straight back into grep.

PACKET_FIELDS = ("source", "params", "notes", "file_functions", "file_totals",
                 "gate_rule", "lane", "stale", "versions", "commands", "attempts",
                 "regrowth")
GATE_RULE_KEYS = ("ceiling", "binds", "ratchet_mark", "mark_age_days",
                  "diff_uncovered_max")
COMMAND_KEYS = ("gate", "scoped_tests", "verify", "refresh")
ROW_SUBFIELDS = ("is_test", "contained")


def _brief_page() -> str:
    return _section(_doc("docs/agent-json.md"), "## `brief`")


def _brief_sub(heading: str) -> str:
    """A subsection of the brief section. Narrowed to it first: `_section` stops
    at the next heading of the same depth, and the page's next `###` after
    `--batch N` sits under `worklist`."""
    return _section(_brief_page(), heading)


def _cells(text: str) -> list[str]:
    """The first cell of every table row in a chunk of markdown."""
    return [ln.split("|")[1].strip() for ln in text.splitlines() if ln.startswith("| `")]


def _subcommand_row(name: str) -> str:
    rows = [ln for ln in _section(_doc("README.md"), "## Subcommands").splitlines()
            if ln.startswith(f"| `{name}")]
    assert len(rows) == 1, f"expected one Subcommands row for {name!r}, found {len(rows)}"
    return rows[0]


@pytest.mark.parametrize("field", PACKET_FIELDS + ROW_SUBFIELDS)
def test_the_json_page_gives_every_packet_field_a_row_of_its_own(field: str):
    """Not a bare field list: each one is a documented row with its meaning."""
    assert any(f"`{field}`" in cell for cell in _cells(_brief_page())), \
        f"docs/agent-json.md's brief section documents no `{field}`"


@pytest.mark.parametrize("key", GATE_RULE_KEYS + COMMAND_KEYS)
def test_the_json_page_documents_every_nested_packet_key(key: str):
    assert f"`{key}`" in _brief_page(), f"the brief section never names `{key}`"


def test_the_batch_call_documents_its_envelope():
    """One call, N packets, one run. A caller that cannot see `packets` in the
    envelope parses the single-function shape and gets a KeyError."""
    section = _brief_sub("### `--batch N`")
    for key in ("schema", "run_id", "commit", "stale", "packets"):
        assert key in section, f"the --batch section never names {key!r}"


def test_the_batch_call_says_it_reads_the_store_once():
    """The reason to prefer it over N `brief` calls."""
    assert "once" in _brief_sub("### `--batch N`")


# --- the name forms `brief` resolves -----------------------------------------

def test_no_page_still_says_brief_cannot_resolve_an_anonymous_function():
    """It can, since NAME takes the function's start line. The old line sent an
    agent away from the one command that would have answered."""
    for page in ("AGENTS.md", "README.md", "docs/agent-json.md"):
        text = " ".join(_doc(page).lower().split())
        assert "cannot resolve" not in text, page


def test_every_agent_page_names_the_start_line_as_a_name_form():
    for page in ("AGENTS.md", "README.md", "docs/agent-json.md"):
        assert "start line" in _doc(page), page


def test_agents_tells_a_session_how_to_open_an_anonymous_function():
    section = _section(_doc("AGENTS.md"), "## 1. The packet")
    assert "(anonymous)" in section
    assert "start line" in section


# --- the loop opens on the packet --------------------------------------------

def _loop_block() -> list[str]:
    """The command block above the first numbered step of the burn-down section."""
    body = _section(_doc("AGENTS.md"), "# Burning down debt in your repo")
    head = body.split("\n## ")[0]
    return [ln.strip() for ln in head.splitlines() if ln.startswith("    ") and ln.strip()]


def test_the_burn_down_loop_opens_on_the_packet():
    """Step one is a payload, not repo exploration."""
    first = _loop_block()[0]
    assert first.startswith("crapkit brief "), f"the loop still opens on {first!r}"
    assert "--json" in first, "step one is the packet, so it is a --json call"


def test_the_loop_runs_the_commands_the_packet_carries():
    """Steps 3 to 5 are strings the payload fills in for this file and this
    scope. Retyped by hand they lose the lane flag or the scoped_tests template."""
    block = "\n".join(_loop_block())
    for key in ("gate", "scoped_tests", "verify"):
        assert f"commands.{key}" in block, f"the loop retypes step `{key}`"


def _loop_intro() -> str:
    """Everything above the first numbered step, block included."""
    return _section(_doc("AGENTS.md"),
                    "# Burning down debt in your repo").split("\n## ")[0]


def test_the_loop_says_where_its_two_arguments_come_from():
    intro = _loop_intro()
    assert "next-item --claim" in intro, "nothing says where PATH and FUNCTION come from"
    assert "--batch" in intro, "an orchestrator-fed packet is the other source"


# --- fields the other read commands gained -----------------------------------

def test_the_json_page_documents_next_items_stale_field():
    assert "`stale`" in _section(_doc("docs/agent-json.md"), "### Envelope")


def test_the_other_payloads_row_gives_explain_a_json_form():
    row = _table_row(_section(_doc("docs/agent-json.md"), "## Other payloads"), "`explain`")
    assert "Never JSON" not in row, "explain has a --json form now"
    assert "--json" in row
    assert "body" in row, "`--history` commits carry their message body"


def test_digest_is_the_only_never_json_command_left():
    section = _section(_doc("docs/agent-json.md"), "## Other payloads")
    assert "Never JSON" in _table_row(section, "`digest`")
    assert section.count("Never JSON") == 1


# --- config keys the packet reads --------------------------------------------

def test_the_config_page_documents_notes_at_both_levels():
    """Repo-wide house rules and scope-local ones. `brief` carries both into the
    packet, so an undocumented key is guidance no session ever sees."""
    page = _doc("docs/configuration.md")
    for heading in ("## `[crapkit]`", "## `[[scope]]`"):
        row = _table_row(_section(page, heading), "`notes`")
        assert "brief" in row, f"{heading}: nothing says the packet carries them"


def test_both_surfaces_warn_about_a_lane_with_no_scoped_tests_template():
    """Step 4 of the loop is `commands.scoped_tests`, which is null without a
    template. doctor is where that gap gets named."""
    assert "scoped_tests" in _subcommand_row("doctor")
    assert "doctor warns" in _table_row(_doc("docs/configuration.md"), "`scoped_tests`")


def test_the_doctor_transcript_lists_the_keys_doctor_accepts():
    """The page prints a captured FAIL whose tail is the accepted spellings. A
    key added to the loader and not to that line reads as rejected."""
    from crapkit.doctor import valid_keys

    assert f"[crapkit] accepts these keys: {', '.join(valid_keys('crapkit'))}" \
        in _doc("docs/configuration.md")


# --- a crapkit root below the git top ----------------------------------------

_LANES_LINK = re.compile(r"docs/lanes\.md#([\w-]+)")
_HEADING = re.compile(r"^#{1,6} +(.+?)\s*$", re.M)


def _lane_anchors() -> set[str]:
    """GitHub's anchor form for every heading on the lanes page."""
    return {re.sub(r"[^\w\- ]", "", head.lower()).replace(" ", "-")
            for head in _HEADING.findall(_doc("docs/lanes.md"))}


def test_the_quickstart_pointer_links_the_lanes_sections_it_names():
    """It sent readers to lanes.md "for jest, pytest, monorepo and per-package
    recipes" with no anchor, and lanes.md had neither a monorepo heading nor a
    per-package one. Two of the four names led nowhere."""
    (pointer,) = [para for para in _doc("README.md").split("\n\n")
                  if "istanbul `coverage-final.json` works" in para]
    linked = set(_LANES_LINK.findall(pointer))

    assert linked, "the pointer names sections in prose and links none of them"
    assert linked <= _lane_anchors(), f"lanes.md holds no {linked - _lane_anchors()}"


def test_the_lanes_page_documents_a_root_below_the_git_top():
    """0.4.4 made the churn log root-relative, so a crapkit.toml one directory
    down scores and joins churn. CHANGELOG.md was the only page that said so,
    and nobody reads a changelog to answer a how-do-I question."""
    section = _section(_doc("docs/lanes.md"), "## A crapkit root below the repo top")

    assert build_parser().parse_args(["worklist", "--repo", "packages/api"]).repo \
        == "packages/api", "the flag the section prints moved"
    assert "crapkit worklist --repo packages/api" in section
    assert "churn" in section, "the root-relative half is the whole fix"


# `help` prints strings the parser already holds and opens nothing, so it is not
# a subcommand that reads a repo without a way to name one.
_READS_NO_REPO = {"help"}


def _without_repo() -> list[str]:
    """Subcommands that read a repo and are given no --repo."""
    import argparse

    subs = [a for a in build_parser()._actions if isinstance(a, argparse._SubParsersAction)]
    return sorted(name for name, sub in subs[0].choices.items()
                  if name not in _READS_NO_REPO
                  and "--repo" not in {opt for act in sub._actions for opt in act.option_strings})


def test_the_root_section_names_the_subcommands_without_repo():
    """The section said "every subcommand that reads a repo takes it". The host
    hook adapters (`claude-hook`, `codex-hook`) take no --repo and walk up from
    the edited file or session cwd to find crapkit.toml."""
    section = _section(_doc("docs/lanes.md"), "## A crapkit root below the repo top")
    subcommands_intro = _section(_doc("README.md"), "## Subcommands").split("\n```", 1)[0]

    assert _without_repo() == ["claude-hook", "codex-hook"], (
        "the exceptions the section names moved"
    )
    for name in ("claude-hook", "codex-hook"):
        assert name in section
        assert name in subcommands_intro
    assert "every subcommand that reads a repo takes it" not in section


_CAUSE_HEADING = re.compile(r"^## a lane that wrote no artifact: (\w+) causes$", re.M)
_COUNT_WORDS = {"three": 3, "four": 4, "five": 5, "six": 6, "seven": 7}


def test_the_handbook_counts_the_no_artifact_causes_the_skill_lists():
    """Two published surfaces of one list. Splitting the coverage-provider row
    into a vitest one and a pytest one made it five in the recover skill and
    left the handbook telling readers to look for four. The heading dropped the
    quoted string when a lane that rewrote nothing got its own row: that failure
    prints "wrote no artifact this run" and would have routed nowhere."""
    skill = _doc("plugin/skills/crapkit-recover/SKILL.md")
    (word,) = _CAUSE_HEADING.findall(skill)
    table = _section(skill, f"## a lane that wrote no artifact: {word} causes").splitlines()
    rows = [ln for ln in table if ln.startswith("| ")]

    assert len(rows) - 1 == _COUNT_WORDS[word], "the skill's own heading and table disagree"
    handbook = _doc("docs/handbook.html")
    assert f"The {word} classic causes" in handbook
    assert f"{word.capitalize()} root causes" in handbook, "the exit-5 row counts them too"


def test_the_handbook_transcripts_use_the_ascii_separator():
    """The handbook is hand-written, so a transcript pasted from an older build
    brings the em dash back. These two are `init`'s next step and the worklist
    header, two of the six lines a shell captures."""
    handbook = _doc("docs/handbook.html")

    assert "— next: run" not in handbook, "init's next step reads ` - next: run`"
    assert ") — 4 of 4 active" not in handbook, "the worklist header reads `) - 4 of 4 active`"
    assert " - next: run `crapkit coverage`" in handbook
    assert ") - 4 of 4 active (worklist_top 50), 0 dormant" in handbook


# Workflow 3's repo: Python, TypeScript, Rust and shell, one top directory each.
POLYGLOT_SCOPES = {"api": ("python",), "infra": ("rust",), "ops": ("shell",), "ui": ("typescript",)}


def _handbook_pre(heading: str) -> str:
    """The first <pre> under one of the handbook's h3 headings, as a reader sees it."""
    import html

    after = _doc("docs/handbook.html").split(f"<h3>{heading}</h3>", 1)[1]
    return html.unescape(re.search(r"<pre><code>(.*?)</code></pre>", after, re.S).group(1))


def _printed_under(transcript: str, command: str) -> list[str]:
    """The lines a transcript prints under `$ command`, down to the next prompt."""
    body = transcript.split(f"$ {command}\n", 1)[1]
    return body.split("\n$ ", 1)[0].strip().splitlines()


def test_the_polyglot_workflow_prints_the_doctor_verdict_init_leaves():
    """Workflow 3 showed doctor FAILing `infra` and `ops` as scopes in no lane's
    list, and told the reader to settle the fork. init writes `coverage_optional
    = true` on a scope no coverage parser reads, so doctor has nothing to fail
    and the reader went looking for two lines that never print. The same config
    gets one WARN on every machine, a lane scope with no [crapkit.scoped_tests]
    template, and doctor's closing line counts it."""
    from crapkit.cli.admin import _doctor_uncovered, _doctor_verdict
    from crapkit.config import load_config_text
    from crapkit.doctor import scoped_test_gaps

    lanes = live_lanes(detect_lanes(frozenset({"pyproject.toml"}), {"": TS_PACKAGE}), POLYGLOT_SCOPES)
    cfg = load_config_text(starter_toml(POLYGLOT_SCOPES, lanes))
    findings = _doctor_uncovered(cfg) + list(scoped_test_gaps(cfg.lanes, cfg.scoped_tests))
    printed = _printed_under(_handbook_pre("3 · Day one on a polyglot repo"), "crapkit doctor")

    assert ([line for line in printed if line.startswith(("FAIL", "WARN"))]
            == [f"{finding.level} {finding.text}" for finding in findings])
    assert printed[-1] == _doctor_verdict(findings)


# "two FAILs", "The one <code>WARN</code>": a count of doctor lines in running prose.
_COUNTED_LINES = re.compile(r"\b(one|two|three|four|five)\s+(FAIL|WARN)s?\b")
_SMALL_COUNTS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5}


def _handbook_prose_after_pre(heading: str) -> str:
    """The paragraphs under one of the handbook's h3 headings, after its first
    <pre> and before the next heading, with the markup taken out."""
    import html

    section = _doc("docs/handbook.html").split(f"<h3>{heading}</h3>", 1)[1].split("<h3>", 1)[0]
    return html.unescape(re.sub(r"<[^>]+>", "", section.split("</code></pre>", 1)[1]))


def test_the_polyglot_workflow_s_prose_counts_the_lines_its_doctor_prints():
    """The paragraphs under workflow 3 count the FAIL and WARN lines its doctor
    transcript prints. A merge that keeps an older paragraph beside a newer
    transcript tells the reader to "read those two FAILs" under a doctor block
    that prints none, and drops the paragraph on the WARN the block does print."""
    from collections import Counter

    heading = "3 · Day one on a polyglot repo"
    printed = _printed_under(_handbook_pre(heading), "crapkit doctor")
    shown = Counter(line.split()[0] for line in printed if line.startswith(("FAIL", "WARN")))
    counted = {(level, _SMALL_COUNTS[word])
               for word, level in _COUNTED_LINES.findall(_handbook_prose_after_pre(heading))}

    assert counted == set(shown.items()), "the prose counts doctor lines the transcript does not print"


# --- the README rows an agent picks a command from ---------------------------

def test_the_brief_row_documents_the_packet_and_its_batch_form():
    row = _subcommand_row("brief")
    for token in ("--batch", "packets", "start line", "source"):
        assert token in row, f"the brief row never mentions {token!r}"


def test_the_next_item_row_documents_stale():
    assert "stale" in _subcommand_row("next-item")


def test_the_explain_row_documents_its_json_form():
    row = _subcommand_row("explain")
    assert "--json" in row
    assert "body" in row


def test_the_changelog_records_the_packet_release():
    unreleased = _doc("CHANGELOG.md")
    assert "### The start-editing packet" in unreleased
    for token in ("brief --batch", "explain --json", "notes"):
        assert token in unreleased, f"the packet entry never mentions {token!r}"


# --- skills a Codex user loads -------------------------------------------------

# Codex installs the same plugin and loads these two skills, and an agent runs a
# skill's commands as written. A bare `claude plugin install` in one of them sent
# a Codex agent to a CLI its user may not have. Every `claude` command now sits
# in a paragraph, block or table row that says it is Claude Code's, beside the
# Codex command that does the same.
PLUGIN_SKILLS = ("plugin/skills/crapkit-onboard/SKILL.md", "plugin/skills/crapkit-recover/SKILL.md")
CLAUDE_COMMAND = re.compile(r"(?:^|`)claude (?:plugin|mcp) ", re.M)


def _units(text: str) -> list[str]:
    """Paragraphs and fences, with each table row a unit of its own."""
    units: list[str] = []
    for block in re.split(r"\n\s*\n", text):
        rows = block.splitlines()
        units += rows if rows and all(row.startswith("|") for row in rows) else [block]
    return units


def unlabelled_claude_calls(text: str) -> list[str]:
    """Units that show a `claude plugin` or `claude mcp` call with no 'Claude
    Code' in them or in the unit just before them."""
    units = _units(text)
    return [unit for before, unit in zip(["", *units], units)
            if CLAUDE_COMMAND.search(unit) and "Claude Code" not in before + unit]


def test_the_label_check_flags_a_bare_claude_call_and_passes_a_labelled_one():
    assert unlabelled_claude_calls("Install it:\n\n```\nclaude plugin install crapkit@crapkit\n```")
    assert unlabelled_claude_calls("Wire it:\n\n```\nclaude mcp add crapkit -- crapkit mcp\n```")
    assert not unlabelled_claude_calls("In Claude Code:\n\n```\nclaude plugin install crapkit@crapkit\n```")
    assert not unlabelled_claude_calls("| x | in Claude Code `claude plugin install crapkit@crapkit` |")
    assert not unlabelled_claude_calls("exit 2 from `crapkit claude-hook`")


@pytest.mark.parametrize("page", PLUGIN_SKILLS)
def test_no_skill_shows_a_codex_user_a_claude_command_as_theirs(page):
    text = _doc(page)

    assert unlabelled_claude_calls(text) == []
    assert "codex plugin add crapkit@crapkit" in text, "the Codex equivalent sits beside it"


# --- a Python older than the floor -------------------------------------------

def test_readme_install_sends_an_older_python_to_uvx():
    """pip on Python 3.10 finds no release; the line that says so names the way out."""
    install = " ".join(_section(_doc("README.md"), "## Install").split())
    sentences = [s for s in install.split(". ") if "3.11" in s and "uvx crapkit" in s]

    assert sentences, "README Install never tells a Python 3.10 user that uvx runs crapkit"


# --- one read per page -------------------------------------------------------

def test_each_doc_page_is_read_from_disk_once(monkeypatch):
    """Pins the `_doc` cache. Without it every assertion above pays a fresh read
    of the same page, and the key is the page name, so two pages are two reads."""
    _doc.cache_clear()
    reads: list[str] = []
    real = Path.read_text
    monkeypatch.setattr(Path, "read_text",
                        lambda self, **kw: (reads.append(self.name), real(self, **kw))[1])

    for _ in range(3):
        _doc("README.md")
        _doc("AGENTS.md")

    assert reads == ["README.md", "AGENTS.md"]
    _doc.cache_clear()


def test_the_agent_json_page_prints_the_worklist_warnings_the_queue_writes(monkeypatch):
    """The plain worklist's two content warnings, as the page quotes them, with
    git's own words standing in for the error git gives."""
    from crapkit.cli.queue import RunFreshness, _freshness_warnings

    monkeypatch.setattr(sys, "argv", ["crapkit"])
    latest = {"id": 4, "commit": "c" * 40}
    changed = _freshness_warnings(RunFreshness(["calc/grade.py", "calc/report.py"]), latest)
    unread = _freshness_warnings(RunFreshness(None, "<git's error>"), latest)
    unrecorded = _freshness_warnings(RunFreshness(None), latest)

    for line in changed + unread + unrecorded:
        assert f"\n{line}\n" in _doc("docs/agent-json.md"), line


# --- advanced per-step coverage docs -----------------------------------------

@pytest.mark.parametrize("page", ("README.md", "docs/adoption.md"))
def test_advanced_step_coverage_section_states_opt_in_policy_and_links(page):
    """Both README and docs/adoption.md present per-step coverage as an advanced,
    opt-in mode with no planned default flip, no baseline write, the pilot result
    and links to configuration.md and lanes.md."""
    section = _section(_doc(page), "## Advanced: per-step coverage")
    low = " ".join(section.lower().split())

    assert "[crapkit.step_coverage]" in section
    assert "no default flip" in low
    assert "writes no run" in low and "baseline" in low
    assert "pilot" in low and "uncovered-lines" in low
    assert "configuration.md#advanced-per-step-coverage" in section
    assert "lanes.md#a-step-run-is-never-a-baseline" in section


def test_agents_md_steps_3_and_5_name_step_coverage_and_keep_without_template_rule():
    agents = _doc("AGENTS.md")
    step3 = _section(agents, "## 3. Gate the edit")
    step5 = _section(agents, "## 5. Verify")

    assert "Exit 0 is not a verify." in step3
    assert "crapkit step-coverage" in step3
    assert "[crapkit.step_coverage]" in step3
    assert "crapkit step-coverage" in step5
    assert "[crapkit.step_coverage]" in step5
    assert "bucket( counts , low , high , invert , label )" in step5


def test_handbook_phase_2_and_skill_mark_step_coverage_optional_advanced():
    handbook = _doc("docs/handbook.html")
    phase2 = handbook[handbook.index("phase 2"):handbook.index("phase 3")]
    assert "step-coverage" in phase2 and "advanced" in phase2.lower()
    assert phase2.index("gate") < phase2.index("step-coverage") < phase2.index("scoped tests")

    skill = _doc("plugin/skills/crapkit/SKILL.md")
    low = " ".join(skill.lower().split())
    assert "step-coverage" in low or "commands.step_coverage" in low
    assert "advanced" in low and "[crapkit.step_coverage]" in skill


def test_readme_60_second_start_does_not_mention_step_coverage():
    start = _section(_doc("README.md"), "## The 60-second start").lower()
    assert "step-coverage" not in start and "step_coverage" not in start

