"""The composite action at the repo root, pinned to the parser and the README.

A workflow file is never imported, so nothing else in this suite would notice a
run step spelling a subcommand the parser dropped or a flag it never had: the
consumer finds out when the job exits 2 on their pull request. These read
`action.yml` the way `test_cli_docs_contract.py` reads README's Subcommands
table, and they read the dogfood job that runs the action on this repo.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import NamedTuple
from urllib.parse import parse_qs, urlsplit

import pytest

from crapkit.cli.parser import build_parser
from crapkit.verify import FINDING_KINDS
from hang_guard import HANG_SECONDS

ROOT = Path(__file__).resolve().parent.parent.parent
ACTION = ROOT / "action.yml"
CI = ROOT / ".github" / "workflows" / "ci.yml"
BUILDER = ROOT / "tools" / "action" / "comment.py"
README_HEADING = "## The GitHub Action"

# A crapkit call and the long flags on its line. A call is what the shell
# reaches: the start of a line, or the far side of an operator. `echo "crapkit
# coverage exited $code"` is a log line and not an invocation, and reading it as
# one would make every step's own logging part of this contract.
_CALL = re.compile(r"(?:^|&&|\|\||[;|]|\$\()\s*crapkit\s+([a-z][a-z0-9-]*)([^\n]*)", re.M)
_FLAG = re.compile(r"(?<![\w-])(--[a-z][a-z0-9-]*)")

# An `exit` and the word after it, where the shell would read one. The two
# guards are the strings that surround it in this file: `exited $code`, which
# every step logs its status with, and `crapkit-verify.exit`, the file the
# verdict writes that code to. Reading either as an exit would put every step
# in the list of things that can fail the job.
_EXIT = re.compile(r"(?<![\w.-])exit\b(?:\s+(\S+))?")


@lru_cache(maxsize=None)
def _action() -> dict:
    yaml = pytest.importorskip("yaml")
    return yaml.safe_load(ACTION.read_text(encoding="utf-8"))


@lru_cache(maxsize=None)
def _ci() -> dict:
    yaml = pytest.importorskip("yaml")
    return yaml.safe_load(CI.read_text(encoding="utf-8"))


def _steps() -> list[dict]:
    return _action()["runs"]["steps"]


def _step_named(name: str) -> dict:
    step = next((s for s in _steps() if s.get("name") == name), None)
    assert step is not None, f"the action lost its {name!r} step"
    return step


def _run_bodies() -> list[str]:
    """Every `run:` block, comment lines dropped. What a step invokes is what
    the shell reaches, and a `#` line reaches nothing."""
    bodies = [step["run"] for step in _steps() if "run" in step]
    return ["\n".join(ln for ln in body.splitlines() if not ln.lstrip().startswith("#"))
            for body in bodies]


def _logical_lines(body: str) -> list[str]:
    """One entry per command the shell reads. A trailing backslash continues a
    line, so a `gh api` call spread over three physical lines is one command and
    its `|| code=$?` tail sits on the last of them."""
    lines, pending = [], ""
    for line in body.splitlines():
        pending += line.rstrip()
        if pending.endswith("\\"):
            pending = pending[:-1]
            continue
        lines.append(pending.strip())
        pending = ""
    if pending:
        lines.append(pending.strip())
    return lines


def _subcommands() -> dict:
    import argparse

    subs = [a for a in build_parser()._actions if isinstance(a, argparse._SubParsersAction)]
    return dict(subs[0].choices)


def _flags(name: str) -> set[str]:
    return {opt for action in _subcommands()[name]._actions for opt in action.option_strings}


def _until_next_section(rest: list[str]) -> list[str]:
    """Down to the next `## `, ignoring the ones inside a fence.

    The section quotes the rendered comment, and that comment is markdown with
    its own `## crapkit` heading. A reader that stops at the first `## ` stops
    four lines in, and every assertion below it passes on an empty body.
    """
    body, fenced = [], False
    for line in rest:
        if line.startswith("```"):
            fenced = not fenced
        if line.startswith("## ") and not fenced:
            break
        body.append(line)
    return body


@lru_cache(maxsize=None)
def _readme_section() -> str:
    lines = (ROOT / "README.md").read_text(encoding="utf-8").splitlines()
    assert README_HEADING in lines, f"README lost its {README_HEADING!r} heading"
    return "\n".join(_until_next_section(lines[lines.index(README_HEADING) + 1:]))


# --- the shape a runner will accept ------------------------------------------

def test_the_action_declares_the_keys_a_runner_requires():
    """`name`, `description` and `runs.using` are what GitHub reads before it
    runs anything; a file missing one fails the job with a parse error and no
    step output."""
    data = _action()

    assert data["name"]
    assert data["name"].lower() != "crapkit", (
        "the Marketplace refuses an action name that matches an existing user or "
        "organization, and a GitHub user named craPkit exists; the name has to say "
        "more than the project's")
    assert data["description"]
    assert data["runs"]["using"] == "composite"
    assert _steps(), "a composite action with no steps runs nothing"


def test_every_run_step_names_the_shell_it_runs_in():
    """A composite `run` step with no `shell` is a hard error on every runner,
    and the message names the file rather than the step."""
    for step in _steps():
        if "run" in step:
            assert step.get("shell") == "bash", f"{step.get('name')!r} declares no bash shell"


def test_the_action_lives_at_the_root_so_uses_needs_no_path():
    """`uses: JeanFrancoisGagne/crapkit@<tag>` resolves `action.yml` at the
    repository root and nowhere else."""
    assert ACTION.is_file()


# --- the inputs the README documents -----------------------------------------

def test_the_inputs_carry_the_defaults_the_readme_documents():
    inputs = _action()["inputs"]

    assert inputs["gate"]["default"] == "false"
    assert inputs["top"]["default"] == "5"
    assert inputs["python-version"]["default"] == "3.12"


def test_every_input_is_named_in_the_readme_section():
    section = _readme_section()

    for name in _action()["inputs"]:
        assert f"`{name}`" in section, f"the action takes {name} and the README never says so"


def test_every_input_the_readme_names_exists_on_the_action():
    """The other direction: a documented input a consumer sets is silently
    ignored, because `inputs.<name>` on an undeclared name is the empty
    string."""
    named = set(re.findall(r"`(gate|top|python-version|delta|working-directory)`", _readme_section()))

    assert named - set(_action()["inputs"]) == set()


# --- a crapkit root below the repository top -----------------------------------
#
# Every crapkit step ran at the workspace root. A monorepo whose crapkit.toml sits
# in packages/api got coverage exit 3 there and a failed gate on every pull
# request. tests/unit/test_action_monorepo.py runs the steps on such a repo;
# these pin the shape that makes it hold for a step added later.

_ROOTED = "${{ inputs.working-directory }}"


def test_the_working_directory_defaults_to_the_checkout_itself():
    """The default keeps every consumer whose crapkit.toml is at the top where
    it was."""
    assert _action()["inputs"]["working-directory"]["default"] == "."


def _reads_the_crapkit_root(step: dict) -> bool:
    """A step that runs crapkit, or lists the files the worklist is joined to."""
    body = step.get("run", "")
    return bool(_CALL.search(body)) or "git diff" in body


def test_every_step_that_reads_the_crapkit_root_runs_in_the_working_directory():
    rooted = [step["name"] for step in _steps() if _reads_the_crapkit_root(step)]
    stray = [name for name in rooted if _step_named(name).get("working-directory") != _ROOTED]

    assert len(rooted) == 5, rooted
    assert stray == [], f"these steps still run at the repository top: {stray}"


def test_the_steps_that_read_only_absolute_paths_stay_at_the_top():
    """The install, the state directory, the comment and the exit code read
    $GITHUB_ACTION_PATH and $CRAPKIT_STATE, which a working directory does not
    move; leaving them where they were keeps a typo in the input from also
    killing the steps that explain it."""
    moved = [step.get("name") for step in _steps() if "working-directory" in step
             and not _reads_the_crapkit_root(step)]

    assert moved == []


def test_the_base_run_scores_the_same_directory_inside_the_fork_point_worktree():
    body = _step_named("score the base commit")["run"]

    assert 'below="$(git rev-parse --show-prefix)"' in body
    assert 'crapkit coverage --repo "$base/$below"' in body
    assert 'cp "$base/$below.crapkit/crap.sqlite" .crapkit/crap.sqlite' in body


def test_the_changed_files_are_named_from_the_working_directory():
    """The worklist names a file from the crapkit root. A top-relative
    packages/api/calc/grade.py matched no row of it."""
    assert 'git diff --name-only "$BASE_SHA...HEAD" -z --relative >' in _step_named("the changed files")["run"]


# --- the pull request's own delta --------------------------------------------

def test_the_delta_input_is_on_by_default():
    """The verdict a reviewer wants is the one for the commits in front of them.
    A consumer who does not want the second lane run sets `delta: "false"`."""
    assert _action()["inputs"]["delta"]["default"] == "true"


def test_the_delta_step_only_runs_on_a_pull_request():
    """A push event has no base commit to score and no pull request to comment
    on, so the second lane run would buy nothing."""
    step = _step_named("score the base commit")

    assert "pull_request" in step["if"]
    assert "inputs.delta" in step["if"]


def test_the_delta_step_scores_the_base_sha_in_a_worktree_of_its_own():
    """Scoring the base commit in place would need a checkout that throws the
    pull request's own tree away. A detached worktree holds both at once."""
    body = _step_named("score the base commit")["run"]

    assert "git worktree add --detach" in body
    assert "BASE_SHA" in body
    assert "merge-base" in body, (
        "base.sha is the base branch's tip, not the fork point: a base branch that moved "
        "after the fork leaves verify with no run at or behind the diff basis")


def test_the_delta_step_leaves_its_run_in_the_store_the_verdict_reads():
    """Two runs in one store is what `--base` picks between: the base commit's
    run is the baseline, the checkout's run is what it judges. A run left in the
    worktree's own `.crapkit/` is invisible to the step that needs it."""
    body = _step_named("score the base commit")["run"]

    assert "crap.sqlite" in body, "the base run has to reach the checkout's store"


def test_the_verdict_measures_the_diff_from_the_base_commit():
    """`--base REF` moves the diff basis to merge-base(REF, HEAD), so the gate
    judges the functions the pull request changed rather than none of them."""
    body = _step_named("the verdict")["run"]

    assert "--base" in body
    assert "--base" in _flags("verify"), "crapkit verify takes no --base"


def test_the_verdict_still_runs_without_a_base_run_behind_it():
    """A shallow clone, a fork point git does not hold, a lane that failed on the
    base commit: the delta is best effort and the comment still has to land."""
    body = _step_named("the verdict")["run"]
    calls = [m.group(2) for m in _CALL.finditer(body) if m.group(1) == "verify"]

    assert len(calls) == 2, "one verify call with --base and one without"
    assert sum("--base" in tail for tail in calls) == 1


def test_the_readme_names_the_cost_of_the_delta_run():
    """Two lane runs on a pull request is the price, and a consumer whose suite
    is slow needs to read it before the bill arrives."""
    section = _readme_section()

    assert "two lane runs" in section
    assert 'delta: "false"' in section


# --- what the steps actually invoke ------------------------------------------

def test_every_crapkit_subcommand_the_steps_invoke_exists():
    called = {m.group(1) for body in _run_bodies() for m in _CALL.finditer(body)}

    assert called, "no run step calls crapkit; this contract lost its subject"
    assert called - set(_subcommands()) == set(), "the action calls a subcommand argparse drops"


def test_every_flag_the_steps_pass_exists_on_its_subcommand():
    for body in _run_bodies():
        for match in _CALL.finditer(body):
            name, tail = match.group(1), match.group(2)
            for flag in _FLAG.findall(tail):
                assert flag in _flags(name), f"crapkit {name} takes no {flag}"


def test_the_steps_read_json_rather_than_parsing_a_table():
    """Plain output is prose for a human and is free to be reworded; the JSON
    payloads carry a `schema` field for exactly this reader."""
    for body in _run_bodies():
        for match in _CALL.finditer(body):
            assert "--json" in match.group(2), f"crapkit {match.group(1)} runs without --json"


def test_the_action_installs_crapkit_from_its_own_checkout():
    """`github.action_path` is the ref the consumer pinned in `uses:`, so the
    crapkit that scores their tree is the one they asked for. A `pip install
    crapkit` here would score every consumer with whatever released last."""
    joined = "\n".join(_run_bodies())

    assert "pip install" in joined
    assert "GITHUB_ACTION_PATH" in joined, "the install must name the action's own checkout"
    assert 'pip install -e "$GITHUB_ACTION_PATH"' in joined, (
        "the install must be editable: a regular install replaces a consumer's editable "
        "install of the same package, and when that consumer is crapkit itself the lane's "
        "--cov=crapkit then measures site-packages, which the wrong-tree refusal rejects")


# --- the sticky comment ------------------------------------------------------

def test_the_marker_the_action_greps_for_is_the_one_the_builder_writes():
    """Two spellings of the marker is a comment per push instead of one comment
    edited in place, and nothing fails: the second run simply does not find the
    first run's comment."""
    marker = re.search(r'MARKER = "([^"]+)"', BUILDER.read_text(encoding="utf-8"))

    assert marker, "the builder declares no marker"
    assert marker.group(1) in ACTION.read_text(encoding="utf-8")


def test_the_section_reader_walks_past_a_heading_inside_a_fence():
    """Guards the reader above, which otherwise passes on an empty body."""
    body = ["intro", "```markdown", "## crapkit", "```", "tail", "## Next", "gone"]

    assert _until_next_section(body)[-1] == "tail"


def _whole_job_snippet() -> str:
    """The section's second yaml block: the whole job, not the four-line one.

    `permissions:` is what tells them apart, because only the job carries one.
    """
    blocks = re.findall(r"```yaml\n(.*?)```", _readme_section(), re.S)
    jobs = [block for block in blocks if "permissions:" in block]
    assert len(jobs) == 1, f"expected one whole-job snippet, found {len(jobs)}"
    return jobs[0]


def test_the_readme_job_sets_python_up_before_the_teams_own_install():
    """The action's own first step is `actions/setup-python`, so a job that pip
    installs before it installs into whatever interpreter the runner defaulted
    to, and the action then runs the lanes on another one. The dependencies are
    on the machine and the lane still cannot import them."""
    job = _whole_job_snippet()

    assert "actions/setup-python" in job, "the snippet sets no interpreter up"
    assert job.index("actions/setup-python") < job.index("pip install"), \
        "the pip install lands in an interpreter the lanes never run on"


def test_the_readme_states_the_permission_the_comment_needs():
    """Without it the `gh api` POST is a 403 on a job whose every other step
    passed."""
    assert "pull-requests: write" in _readme_section()


def test_the_post_step_opens_by_keeping_its_own_status():
    """`shell: bash` runs with -e, so the first command that fails takes the step
    and the job with it. The scoring steps open `code=0` and record what they got;
    this one posts the action's whole output and has the most to lose."""
    body = _step_named("post the comment")["run"]

    assert _logical_lines(body)[0] == "code=0"


def test_every_gh_api_call_records_its_status_rather_than_failing_the_step():
    """A pull request from a fork carries a read-only token, so the POST is a 403
    on a job whose scoring all passed. Bare, that 403 fails the job and the
    verdict the steps above computed is never explained anywhere."""
    for body in _run_bodies():
        for line in _logical_lines(body):
            if "gh api" in line:
                assert re.search(r"\|\| [a-z_]+=\$\?$", line), f"a gh api call can fail the step: {line}"


def test_only_the_exit_code_step_exits_on_a_status_it_chose():
    """The gate's own comment says `gate: true` is the only thing that fails this
    action. Any other step that exits non-zero, or exits on whatever status it
    last got, makes that sentence false. A regression guard, not the test that
    drove the post step's change: that step's only exit was already `exit 0`.
    A bare command failing under -e is the other way out, and the two tests
    above hold the `gh api` calls; the steps that run crapkit keep `code=0`."""
    exiting = [body for body in _run_bodies()
               if any(match.group(1) != "0" for match in _EXIT.finditer(body))]

    assert len(exiting) == 1, "a step other than the gate decides this action's exit code"
    assert exiting[0] in _step_named("the exit code")["run"]


def test_the_readme_states_the_fetch_depth_verify_needs():
    """`actions/checkout` clones one commit; verify reads the diff against the
    baseline's commit out of git and exits 4 without it."""
    assert "fetch-depth: 0" in _readme_section()


# --- crapkit runs the action on crapkit --------------------------------------

def test_the_dogfood_job_runs_the_action_from_this_checkout():
    """The action's only proof is a job that runs it. `uses: ./` takes the
    working copy, so a broken step fails on the pull request that broke it."""
    job = _ci()["jobs"]["dogfood"]
    uses = [step for step in job["steps"] if step.get("uses") == "./"]

    assert uses, "the dogfood job stopped running the action"
    assert uses[0].get("with", {}).get("gate") in (False, "false"), "crapkit's own job stays advisory"


def test_the_dogfood_job_names_delta_rather_than_taking_the_default():
    """crapkit's `py` lane spells `--cov=crapkit`, which the action's editable
    install of this checkout resolves to this checkout. A base worktree run
    would measure HEAD's source, `crapkit coverage` refuses that artifact, and
    the delta run costs a suite and buys nothing. The job says so out loud, so
    the default flipping does not quietly add eight minutes to every pull
    request."""
    job = _ci()["jobs"]["dogfood"]
    step = next(s for s in job["steps"] if s.get("uses") == "./")

    assert step["with"]["delta"] in (False, "false")


def test_the_dogfood_job_can_write_the_comment():
    assert _ci()["jobs"]["dogfood"]["permissions"]["pull-requests"] == "write"


# --- the comment the builder renders -----------------------------------------
#
# The action hands it three payload files and a changed-file list, so these hand
# it the same shapes. Nothing here reaches into a shell step.

@lru_cache(maxsize=None)
def _builder():
    """`tools/` is not a package: the action calls this file by path, and
    loading it the same way keeps the test on the code the runner runs."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("crapkit_action_comment", BUILDER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _read(command: str, payload, exit_code: int = 0):
    """A step's saved file as the comment reads it, through crapkit.payload.
    None stands for the empty file a failed or skipped step leaves."""
    from crapkit.payload import read_outcome, stamp

    argv = [command, "--json"]
    if payload is None:
        return read_outcome(argv, "", exit_code)
    doc = payload if "schema" in payload else {
        **payload, **stamp(argv, exit_code, isinstance(payload.get("error"), dict))}
    return read_outcome(argv, json.dumps(doc), exit_code)


# The verify keys 0.8.1 printed one list or number per kind under. The comment
# reads `findings` and `counts` instead, so it names none of these.
OLD_KEYS = ("gate_violations", "unread_files", "ratchet_regressions", "new_failures",
            "diff_uncovered", "diff_uncovered_count", "diff_uncovered_max", "overridden")


def _own(entry) -> dict:
    """An old list entry's fields as its findings item carries them."""
    return {"test": entry} if isinstance(entry, str) else entry


def _fails(row, payload: dict, entries: list) -> bool:
    """A kind fails when it fires an exit and the payload holds it; an
    uncovered line only past the ceiling."""
    if row.exit is None or not entries:
        return False
    if row.exit != 9:
        return True
    ceiling = payload.get("diff_uncovered_max")
    return ceiling is not None and payload.get("diff_uncovered_count", 0) > ceiling


# Each kind's 0.8.1 list key, where it had one. The cases below are written
# that way, and _as_findings turns them into findings items.
OLD_KEY_OF = {"gate_violation": "gate_violations", "unread_file": "unread_files",
              "ratchet_regression": "ratchet_regressions", "new_failure": "new_failures",
              "diff_uncovered": "diff_uncovered", "overridden": "overridden"}


def _items_of(row, payload: dict) -> list[dict]:
    entries = payload.get(OLD_KEY_OF.get(row.kind)) or []
    fails = _fails(row, payload, entries)
    common = {"kind": row.kind, "fails": fails, "exit_code": row.exit if fails else None,
              "overridable": row.granted, "dirty": False, "rule": row.rule}
    return [{**common, **_own(entry)} for entry in entries]


def _as_findings(payload: dict) -> dict:
    """A payload written the 0.8.1 way, with one key per kind, as verify prints
    it now: `findings` in verify.FINDING_KINDS's order and `counts`, and none of
    the old keys. The cases below keep their 0.8.1 inputs, so each one shows
    the comment it renders is the one it rendered from those lists."""
    kept = {key: value for key, value in payload.items() if key not in OLD_KEYS}
    kept.setdefault("baseline_commit", "a" * 40)
    kept.setdefault("changed_paths", [])
    kept.setdefault("lanes_without_results", [])
    kept.setdefault("lanes_without_baseline_results", [])
    counts = {"diff_uncovered_count": payload.get("diff_uncovered_count", 0),
              "diff_uncovered_max": payload.get("diff_uncovered_max")}
    findings = [item for row in FINDING_KINDS for item in _items_of(row, payload)]
    return {**kept, "findings": findings, "counts": counts}


def _worklist() -> dict:
    return {"active": [
        {"path": "calc/grade.py", "start": 67, "function": "curve( scores )", "handle": "curve",
         "ccn": 11, "cov": None, "crap": None, "risk": 3.5, "remedy": "decompose", "ratchet_mark": None},
        {"path": "calc/report.py", "start": 4, "function": "render( rows )", "handle": "render",
         "ccn": 7, "cov": None, "crap": None, "risk": 0.5, "remedy": "add-tests", "ratchet_mark": None},
    ], "shallow": False}


def test_the_table_holds_only_the_changed_files():
    """A reviewer reads the rows their own diff is answerable for. The rest of
    the repository's debt is `crapkit worklist` in their own checkout."""
    picked = _builder().rows(_worklist(), ["calc/report.py"], 5)

    assert [row["path"] for row in picked] == ["calc/report.py"]


def test_no_changed_file_list_ranks_the_whole_repository():
    """A push event names no base commit and a shallow clone cannot diff against
    one. Ranking everything beats printing nothing."""
    picked = _builder().rows(_worklist(), [], 5)

    assert len(picked) == 2


def test_top_caps_the_rows_after_the_filter_not_before():
    """`crapkit worklist` ranks the repository; capping first would drop a
    changed file's own row for an untouched file that ranks above it."""
    picked = _builder().rows(_worklist(), ["calc/report.py"], 1)

    assert [row["path"] for row in picked] == ["calc/report.py"]


def _three_rows(tmp_path) -> Path:
    worklist = tmp_path / "worklist.json"
    worklist.write_text(json.dumps({"active": [
        {"path": f"calc/m{i}.py", "start": 1, "function": f"f{i}( x )", "handle": f"f{i}",
         "ccn": 9 - i, "cov": None, "crap": None, "risk": 1.0, "remedy": "decompose",
         "ratchet_mark": None} for i in range(3)],
        "shallow": False, "exit": 0, "schema": 2, "status": "ok"}),
        encoding="utf-8")
    return worklist


# The `top` input as a workflow hands it over: a string, "" when the expression
# it names is unset. The number is the rows the table shows out of three.
_TOPS = {"5": 3, "2": 2, " 5 ": 3, "": 3, "ten": 3, "five": 3, "5.0": 3, "-1": 3, "1" * 20: 3}


@pytest.mark.parametrize("top", list(_TOPS), ids=[repr(top) for top in _TOPS])
def test_the_top_input_renders_rows_whatever_string_the_workflow_hands_over(tmp_path, top, capsys):
    """`--top` was `type=int`: "", "ten" and "5.0" exited 2 in "build the
    comment", the composite stopped there, and the job failed with the gate off
    and no comment. "-1" sliced the last row off without a word."""
    out = tmp_path / "comment.md"

    code = _builder().main(["--worklist", str(_three_rows(tmp_path)), "--top", top, "--out", str(out)])

    assert code == 0
    assert out.read_text(encoding="utf-8").count("| `calc/m") == _TOPS[top]


@pytest.mark.parametrize("top", ["ten", "5.0", "-1"])
def test_a_top_that_is_not_a_row_count_is_named_in_a_warning(tmp_path, top, capsys):
    _builder().main(["--worklist", str(_three_rows(tmp_path)), "--top", top, "--out", str(tmp_path / "c.md")])

    assert capsys.readouterr().out == (
        f"::warning title=crapkit::input top is {top!r}, not a whole number of rows; the comment "
        f"shows 5. Set top to a number such as \"10\", or leave it out for 5.\n")


@pytest.mark.parametrize("top", ["5", "", " 5 "])
def test_a_row_count_or_an_empty_top_warns_about_nothing(tmp_path, top, capsys):
    _builder().main(["--worklist", str(_three_rows(tmp_path)), "--top", top, "--out", str(tmp_path / "c.md")])

    assert capsys.readouterr().out == ""


def test_a_changed_file_with_no_ranked_function_says_so():
    body = _builder().table([])

    assert "No ranked function" in body


def test_the_verdict_line_carries_the_exit_code_and_the_counts():
    verify = _as_findings({"ok": False, "run_id": 9, "baseline_run": 8, "changed_files": 1,
                           "gate_violations": [{"path": "calc/grade.py", "start": 1,
                                                "long_name": "f( )", "ccn": 9, "cov": 0.0,
                                                "crap": 90.0, "remedy": "decompose"}],
                           "ratchet_regressions": [], "new_failures": [], "diff_uncovered_count": 0})

    line = _builder().verdict_line(verify, 6)

    assert "exit 6" in line
    assert "1 gate violation," in line
    assert "0 ratchet regressions" in line


def test_a_verify_that_wrote_no_verdict_reports_its_exit_code():
    """A read command with no run behind it exits 1 and writes nothing to the
    redirect. The comment says which command failed and stays a comment."""
    line = _builder().verify_line(_read("verify", None, 1))

    assert "exited 1" in line
    assert "tooling" in line


def test_the_body_leads_with_the_marker():
    """A body GitHub truncates still has to be findable on the next push."""
    text = _builder().body(_read("coverage", None), _read("verify", None, 1), _read("worklist", None), [], 5)

    assert text.startswith(_builder().MARKER)


def test_the_request_body_is_json_so_no_shell_quotes_the_comment(tmp_path):
    """`gh api --input` takes a file. Building it here means backticks, quotes
    and newlines in a function's own name are json.dumps' problem."""
    import json

    out, body = tmp_path / "c.md", tmp_path / "c.json"
    _builder().main(["--out", str(out), "--json-out", str(body)])

    assert json.loads(body.read_text(encoding="utf-8"))["body"] == out.read_text(encoding="utf-8")


# --- a verdict with no base run is not a pass (spec item 4, decision 7) --------
#
# On a depth-1 clone the base step made no run, verify judged the checkout against
# its own run (an empty diff), and the comment said "verify passed" over a pull
# request that exits 6 at full depth. The base step now records why, the comment
# says what was judged, and gate: true fails the check when the base run was
# attempted and failed.

def test_the_base_step_records_a_reason_on_every_failure_path():
    """A shallow clone, a fork point older than crapkit.toml, a lane that fails
    there: each used to leave `crapkit base scoring exited N` in the log and
    nothing the comment could quote."""
    body = _step_named("score the base commit")["run"]

    assert "crapkit-base.reason" in body
    assert "is-shallow-repository" in body, "a depth-1 clone must be told apart from a rewrite"
    assert "shallow clone" in body and "fetch-depth: 0" in body
    assert "crapkit.toml at the fork point" in body
    assert "lane failed at the fork point" in body


def test_the_exit_step_fails_only_a_pull_request_whose_base_run_was_attempted_and_failed():
    """With `gate: true`, exit 1 when the base step ran on a pull request and
    made no run; a push or `delta: "false"` keeps verify's own code, because
    those are documented opt-ins and the comment renders the honest line."""
    step = _step_named("the exit code")
    env = " ".join(str(v) for v in step.get("env", {}).values())

    assert "pull_request" in env and "inputs.delta" in env, (
        "the step must know whether the base run was attempted")
    assert "crapkit-base.sha" in step["run"], "an attempted base run leaves its sha behind"
    assert re.search(r"(?<![\w.-])exit 1\b", step["run"])


def test_the_exit_step_asks_whether_the_base_run_was_attempted_in_the_base_steps_own_words():
    """ATTEMPTED is the base step's `if:` typed a second time. Edited alone, the
    gate exits 1 on a pull request whose base step never ran, or never exits 1
    on one that did."""
    assert _step_named("the exit code")["env"]["ATTEMPTED"] == _step_named("score the base commit")["if"]


_REASON = "shallow clone does not hold the fork point of 1234abc; set fetch-depth: 0 on the checkout"


def _bash() -> str:
    """The bash a runner's `shell: bash` step runs under, or a skip. On Windows
    the `bash` on PATH can be the WSL launcher under System32, which cannot
    read the files this test writes."""
    bash = shutil.which("bash")
    if os.name == "nt" and (bash is None or "system32" in bash.lower()):
        git = shutil.which("git")
        candidate = Path(git).parent.parent / "bin" / "bash.exe" if git else Path()
        bash = str(candidate) if candidate.is_file() else None
    if bash is None or "system32" in bash.lower():
        pytest.skip("no bash on PATH to run the step under")
    return bash


def _run_exit_step(tmp_path, gate: str, attempted: str, verify_exit: int, base_sha):
    """The exit step's body under `bash --noprofile --norc -eo pipefail`, which
    is what `shell: bash` means on a runner, over the files the earlier steps
    leave in RUNNER_TEMP: verify's exit always, the base step's sha when it
    made a run, its reason when it did not."""
    runner_temp = tmp_path / "runner-temp"
    runner_temp.mkdir()
    (runner_temp / "crapkit-verify.exit").write_text(f"{verify_exit}\n", encoding="utf-8")
    (runner_temp / "crapkit-base.reason").write_text(_REASON + "\n", encoding="utf-8")
    if base_sha is not None:
        (runner_temp / "crapkit-base.sha").write_text(base_sha + "\n", encoding="utf-8")
    script = tmp_path / "exit-step.sh"
    script.write_text(_step_named("the exit code")["run"], encoding="utf-8", newline="\n")
    env = {**os.environ, "GATE": gate, "ATTEMPTED": attempted, "CRAPKIT_STATE": runner_temp.as_posix()}
    return subprocess.run([_bash(), "--noprofile", "--norc", "-eo", "pipefail", script.as_posix()],
                          env=env, capture_output=True, text=True)


@pytest.mark.parametrize("gate, attempted, verify_exit, base_sha, expected", [
    ("true", "true", 0, None, 1),
    ("true", "true", 5, None, 1),
    ("true", "true", 0, "1234abc", 0),
    ("true", "true", 6, "1234abc", 6),
    ("true", "false", 0, None, 0),
    ("true", "false", 7, None, 7),
    ("false", "true", 0, None, 0),
])
def test_the_exit_step_run_under_bash_fails_only_an_attempted_base_run_that_was_not_made(
        tmp_path, gate, attempted, verify_exit, base_sha, expected):
    """Decision 7, run rather than read: exit 1 only when the base run was
    attempted (a pull request with delta on) and left no sha, whatever verify
    said; an attempted base run that was made, a push, `delta: "false"` and a
    gate that is off all keep the code verify wrote."""
    result = _run_exit_step(tmp_path, gate, attempted, verify_exit, base_sha)

    assert result.returncode == expected, result.stdout + result.stderr


def test_the_exit_steps_failure_prints_the_reason_the_base_step_wrote(tmp_path):
    result = _run_exit_step(tmp_path, "true", "true", 0, None)

    assert _REASON in result.stdout


def _two_commit_repo(repo: Path, fork_files: dict) -> str:
    """A repo whose first commit, the fork point, holds `fork_files`; HEAD is a
    second commit on top. Returns the fork point's sha."""
    def git(*args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.test", *args],
                              cwd=repo, check=True, capture_output=True, text=True).stdout.strip()
    repo.mkdir()
    git("init", "-q")
    for rel, text in {"README.md": "fork\n", **fork_files}.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text, encoding="utf-8", newline="\n")
    git("add", "-A")
    git("commit", "-qm", "fork point")
    fork = git("rev-parse", "HEAD")
    (repo / "README.md").write_text("head\n", encoding="utf-8")
    git("commit", "-qam", "head")
    return fork


def _run_base_step(tmp_path, shim_body: str, fork_files=None, env_extra=None) -> str:
    """The base step under bash with a `crapkit` on PATH running `shim_body`,
    in a repo whose fork point holds `fork_files`. Returns the reason it wrote."""
    base_sha = _two_commit_repo(tmp_path / "repo", fork_files or {})
    state, shim = tmp_path / "state", tmp_path / "bin"
    state.mkdir()
    shim.mkdir()
    (shim / "crapkit").write_text("#!/bin/sh\n" + shim_body, encoding="utf-8", newline="\n")
    (shim / "crapkit").chmod(0o755)
    script = tmp_path / "base-step.sh"
    script.write_text(_step_named("score the base commit")["run"], encoding="utf-8", newline="\n")
    env = {**os.environ, **(env_extra or {}), "CRAPKIT_STATE": state.as_posix(), "BASE_SHA": base_sha,
           "PATH": f"{shim}{os.pathsep}{os.environ['PATH']}"}
    subprocess.run([_bash(), "--noprofile", "--norc", "-eo", "pipefail", script.as_posix()],
                   cwd=tmp_path / "repo", env=env, capture_output=True, text=True, timeout=HANG_SECONDS)
    return (state / "crapkit-base.reason").read_text(encoding="utf-8").strip()


# What `crapkit coverage` at the fork point printed on stderr and exited with,
# and the words the reason must carry. A warning can come first: coverage.py's
# no-branch-data line is the first stderr line of the default CI lane, and the
# reason quoted it for a run whose other lane failed.
_BASE_FAILURES = {
    "warning-lane-then-failing-lane": (
        "crapkit: lane 'a-py': coverage.py report carries no branch data, so the coverage term is "
        "statement-based\ncrapkit: lane 'b-js' FAILED: lane 'b-js' produced no artifact at "
        "coverage/coverage-final.json (command exit 1)\n", 5, "lane 'b-js' FAILED"),
    "killed-with-no-stderr": ("", 137, "crapkit coverage exited 137 and printed nothing"),
    "no-crapkit-toml-at-the-fork-point": (
        "crapkit: no crapkit.toml at or above /tmp/base\n", 3, "no crapkit.toml at or above"),
    "lane-exits-1-with-no-artifact": (
        "crapkit: lane 'unit' FAILED: lane 'unit' produced no artifact at coverage/coverage-final.json "
        "(command exit 1)\n", 5, "lane 'unit' FAILED"),
    "an-empty-istanbul-artifact": (
        "crapkit: lane 'unit' FAILED: istanbul artifact is empty (zero files)\n", 5, "istanbul artifact is empty"),
    "a-key-of-the-wrong-type": (
        "crapkit: crapkit.toml: scope 'src'.languages must be array\n", 3, ".languages must be array"),
}


@pytest.mark.parametrize("name", list(_BASE_FAILURES))
def test_the_base_reason_quotes_the_line_that_names_the_failure(tmp_path, name):
    """The step quoted `head -n 1` of crapkit's stderr: a warning a passing lane
    printed first, or nothing at all when crapkit died silent. The comment and
    the failing gate then named the wrong lane, or no cause."""
    stderr, code, needle = _BASE_FAILURES[name]
    (tmp_path / "stderr.txt").write_text(stderr, encoding="utf-8", newline="\n")

    reason = _run_base_step(tmp_path, f"cat '{(tmp_path / 'stderr.txt').as_posix()}' >&2\nexit {code}\n")

    assert needle in reason, reason


_A_PY_LANE = """
[[scope]]
name = "py"
paths = ["pylib"]
languages = ["python"]

[[scope]]
name = "src"
paths = ["src"]
languages = ["typescript"]

[[lane]]
name = "a-py"
command = "python py.py"
artifact = "cov-py.json"
parser = "coveragepy"
scopes = ["py"]
# Writes a report and runs no suite, so it may run in the accuracy image.
container_ok = true

[[lane]]
name = "b-js"
command = "python fail.py"
artifact = "coverage/coverage-final.json"
parser = "istanbul"
scopes = ["src"]
"""

_NO_BRANCH_REPORT = (
    "import json\njson.dump({'meta': {'branch_coverage': False}, 'files': {'pylib/a.py': "
    "{'executed_lines': [1, 2], 'missing_lines': [], 'summary': {'num_statements': 2, "
    "'covered_lines': 2}, 'functions': {'f': {'executed_lines': [2], 'missing_lines': [], "
    "'summary': {'num_statements': 1, 'covered_lines': 1}, 'start_line': 1}}}}}, "
    "open('cov-py.json', 'w'))\n")


def test_the_base_reason_names_the_failed_lane_under_the_real_cli(tmp_path):
    """The same run through crapkit itself: lane a-py passes and warns about
    branch data, lane b-js fails. The reason names b-js."""
    files = {"crapkit.toml": _A_PY_LANE, "pylib/a.py": "def f():\n    return 1\n",
             "src/app.ts": "export function f(x: number) { return x > 0 ? 1 : 0; }\n",
             "fail.py": "import sys\nsys.exit(1)\n", "py.py": _NO_BRANCH_REPORT}
    python = Path(sys.executable).as_posix()

    reason = _run_base_step(tmp_path, f'exec "{python}" -m crapkit "$@"\n', files,
                            {"PYTHONPATH": str(ROOT / "src")})

    assert "lane 'b-js' FAILED" in reason, reason


_ONE_PY_LANE = """
[[scope]]
name = "py"
paths = ["pylib"]
languages = ["python"]

[[lane]]
name = "py"
# `&&`: the report exists only when the noise ran and exited 0.
command = "python noise.py && python report.py"
artifact = "cov-py.json"
parser = "coveragepy"
scopes = ["py"]
# Writes a report and runs no suite, so it may run in the accuracy image.
container_ok = true
"""


def _report_script(branch: bool) -> str:
    """A lane that writes coverage.py's JSON for pylib/a.py, with branch data
    or without it (the default CI lane has no --cov-branch)."""
    counts = {"num_statements": 2, "covered_lines": 2, "num_branches": 0, "covered_branches": 0}
    report = {"meta": {"branch_coverage": branch}, "files": {"pylib/a.py": {
        "executed_lines": [1, 2], "missing_lines": [], "summary": counts,
        "functions": {"f": {"executed_lines": [2], "missing_lines": [], "summary": counts,
                            "start_line": 1}}}}}
    return f"open('cov-py.json', 'w').write({json.dumps(json.dumps(report))})\n"


# What the lane prints before it writes its report, and whether the report
# carries branch data. None of it may reach a --json payload.
_LANE_OUTPUT = {
    "json-looking-and-5000-character-lines": (
        "print('{\"ok\": false, \"run_id\": 99}')\nprint('[1, 2]')\nprint('x' * 5000)\n", True),
    "non-utf8-bytes-on-stdout-and-stderr": (
        "import sys\nsys.stdout.buffer.write(b'caf\\xe9 \\xff\\n')\n"
        "sys.stderr.buffer.write(b'caf\\xe9 \\xff\\n')\n", True),
    "a-report-without-branch-data": ("", False),
}

_THE_CHAIN = ("score the checkout", "the verdict", "the ranked worklist", "the changed files",
              "build the comment")


def _run_the_chain(tmp_path, files: dict) -> Path:
    """The action's scoring steps and the builder, in order, under bash, on a
    push event (no base run), with `crapkit` on PATH running this checkout.
    Returns the state directory the steps wrote."""
    _two_commit_repo(tmp_path / "repo", files)
    state, shim = tmp_path / "state", tmp_path / "bin"
    state.mkdir()
    shim.mkdir()
    python = Path(sys.executable)
    (shim / "crapkit").write_text(f'#!/bin/sh\nexec "{python.as_posix()}" -m crapkit "$@"\n',
                                  encoding="utf-8", newline="\n")
    (shim / "crapkit").chmod(0o755)
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "CRAPKIT_STATE": state.as_posix(), "TOP": "5",
           "BASE_SHA": "", "GITHUB_ACTION_PATH": ROOT.as_posix(),
           "PATH": os.pathsep.join([str(shim), str(python.parent), os.environ["PATH"]])}
    for name in _THE_CHAIN:
        script = tmp_path / (name.replace(" ", "-") + ".sh")
        script.write_text(_step_named(name)["run"], encoding="utf-8", newline="\n")
        done = subprocess.run([_bash(), "--noprofile", "--norc", "-eo", "pipefail", script.as_posix()],
                              cwd=tmp_path / "repo", env=env, capture_output=True, timeout=HANG_SECONDS)
        assert done.returncode == 0, f"{name}: {done.stdout!r} {done.stderr!r}"
    return state


@pytest.mark.parametrize("name", list(_LANE_OUTPUT))
def test_what_a_lane_prints_never_reaches_the_payloads_the_comment_reads(tmp_path, name):
    """The comment reads crapkit's --json stdout from three files. A lane that
    printed a JSON-looking line, a 5,000-character line or bytes that are not
    UTF-8 into one of them would turn a passing run into `wrote no run
    summary`, and a report without branch data only warns."""
    noise, branch = _LANE_OUTPUT[name]
    files = {"crapkit.toml": _ONE_PY_LANE, "pylib/a.py": "def f():\n    return 1\n",
             "noise.py": noise, "report.py": _report_script(branch)}

    state = _run_the_chain(tmp_path, files)

    payloads = [json.loads((state / f"crapkit-{kind}.json").read_bytes())
                for kind in ("coverage", "verify", "worklist")]
    assert all(isinstance(payload, dict) for payload in payloads), payloads
    assert (state / "crapkit-coverage.exit").read_text(encoding="utf-8").strip() == "0"
    comment = (state / "crapkit-comment.md").read_text(encoding="utf-8")
    assert comment.startswith(_builder().MARKER + "\n"), comment
    assert "1 function in 1 file" in comment and "wrote no run summary" not in comment, comment
    assert "### Worklist: the whole repository" in comment, comment
    assert json.loads((state / "crapkit-comment.json").read_bytes())["body"] == comment


@pytest.mark.parametrize("base, expected, logged", [
    ("the-fork-point", ["README.md"], "1 changed file(s): README.md"),
    ("", [], "no base commit on this event: the comment ranks the whole repository"),
    ("0123456789abcdef0123456789abcdef01234567", [],
     "the base diff 0123456789a...HEAD failed, so the comment ranks the whole repository: "),
], ids=["pull-request", "push-event", "base-not-in-a-shallow-clone"])
def test_the_changed_files_step_lists_the_diff_or_nothing(tmp_path, base, expected, logged):
    """base.sha renders "" on a push, and a shallow clone lacks the commit it
    names on a pull request. Either way the list is empty, the comment ranks
    the whole repository, the log says why, and the step exits 0."""
    fork = _two_commit_repo(tmp_path / "repo", {})
    state = tmp_path / "state"
    state.mkdir()
    script = tmp_path / "changed-files.sh"
    script.write_text(_step_named("the changed files")["run"], encoding="utf-8", newline="\n")
    env = {**os.environ, "CRAPKIT_STATE": state.as_posix(), "PYTHONPATH": str(ROOT / "src"),
           "GITHUB_ACTION_PATH": ROOT.as_posix(), "BASE_SHA": base.replace("the-fork-point", fork)}

    done = subprocess.run([_bash(), "--noprofile", "--norc", "-eo", "pipefail", script.as_posix()],
                          cwd=tmp_path / "repo", env=env, capture_output=True, text=True, timeout=HANG_SECONDS)

    listed = [name for name in (state / "crapkit-changed.txt").read_bytes().decode().split("\0") if name]
    assert (done.returncode, listed) == (0, expected), done.stderr
    assert done.stdout.strip().startswith(logged), done.stdout


def test_the_comment_step_hands_the_builder_the_base_files():
    """The renderer stays git-free: the sha and the reason reach it as files
    the base step wrote, the way the three payloads do."""
    body = _step_named("build the comment")["run"]
    line = next(ln for ln in _logical_lines(body) if "comment.py" in ln)

    assert "--base-sha" in line and "--base-reason" in line
    args = _builder()._parse(["--out", "x", "--base-sha", "s", "--base-reason", "r"])
    assert (args.base_sha, args.base_reason) == ("s", "r")


def _passing_old() -> dict:
    return {"ok": True, "run_id": 3, "baseline_run": 3, "changed_files": 0,
            "gate_violations": [], "ratchet_regressions": [], "new_failures": [],
            "diff_uncovered_count": 0}


def _passing_verify() -> dict:
    return _as_findings(_passing_old())


def test_a_passing_verdict_with_no_base_run_says_it_judged_no_changed_function():
    reason = "shallow clone does not hold the fork point of abc123; set fetch-depth: 0 on the checkout"

    line = _builder().verdict_line(_passing_verify(), 0, base_reason=reason)

    assert "verify judged no changed function" in line
    assert f"the base run was not made ({reason})" in line
    assert "verify passed" not in line


def test_a_passing_verdict_with_a_base_run_still_passes():
    line = _builder().verdict_line(_passing_verify(), 0, base_reason=None)

    assert line.startswith("**verify passed.**")


def test_a_failed_verdict_keeps_its_findings_whatever_the_base_reason():
    """The ratchet runs without a base, so exit 7 there is a finding and not a
    judgement of nothing."""
    verify = _as_findings({**_passing_old(), "ok": False, "ratchet_regressions": [
        {"path": "app/calc.py", "long_name": "f( )", "recorded": 10.0, "fresh_crap": 20.0}]})

    line = _builder().verdict_line(verify, 7, base_reason="no base commit")

    assert "verify failed" in line
    assert "judged no changed function" not in line


def _render(tmp_path, verify: dict, **files) -> str:
    """main() over a verify payload and the base files the action leaves;
    `sha=None` leaves that flag off, `sha=""` names a missing file."""
    import json

    payload = tmp_path / "verify.json"
    doc = verify if "schema" in verify else {**verify, "exit": 0, "schema": 2, "status": "ok"}
    payload.write_text(json.dumps(doc), encoding="utf-8")
    argv = ["--verify", str(payload), "--out", str(tmp_path / "c.md")]
    for flag, text in files.items():
        path = tmp_path / f"base.{flag}"
        if text:
            path.write_text(text, encoding="utf-8")
        argv += [f"--base-{flag}", str(path)]
    _builder().main(argv)
    return (tmp_path / "c.md").read_text(encoding="utf-8")


def test_main_reads_the_reason_the_base_step_wrote(tmp_path):
    text = _render(tmp_path, _passing_verify(), sha="", reason="lane failed at the fork point 1234abc: crapkit: lane 'py' FAILED: exited 1")

    assert "the base run was not made (lane failed at the fork point 1234abc: crapkit: lane 'py' FAILED: exited 1)" in text


def test_a_push_event_leaves_no_base_files_and_the_comment_says_no_base_commit(tmp_path):
    """The base step is skipped on a push and under delta: "false", so neither
    file exists; the honest line still names why nothing was judged."""
    text = _render(tmp_path, _passing_verify(), sha="", reason="")

    assert "the base run was not made (no base commit)" in text


def test_a_base_sha_on_disk_keeps_the_pass(tmp_path):
    text = _render(tmp_path, _passing_verify(), sha="1234abc" + chr(10), reason="")

    assert "**verify passed.**" in text


def test_a_render_without_the_base_flags_keeps_the_pass(tmp_path):
    """Three saved payloads and no base files is the README's own render route."""
    text = _render(tmp_path, _passing_verify())

    assert "**verify passed.**" in text


def test_the_readme_gate_row_names_the_base_run_precondition():
    """`gate: "true"` now fails a pull request whose base run was attempted and
    not made; a consumer reading the inputs table learns it there."""
    section = _readme_section()
    gate_row = next(ln for ln in section.splitlines() if ln.startswith("| `gate` |"))

    assert "base run" in gate_row
    assert "judged no changed function" in section


# --- no verdict over a failed measurement (spec item 7, Action half) -----------
#
# The verdict step ran verify whatever coverage had exited. On a persistent
# runner with `clean: false`, a lane that stopped writing its artifact was
# refused by coverage (exit 5) and then verify --reuse-artifacts read the old
# artifact, passed, and became the trusted baseline.

def test_the_checkout_step_records_coverages_exit_for_the_verdict_step():
    body = _step_named("score the checkout")["run"]

    assert "crapkit-coverage.exit" in body


def test_the_verdict_step_reads_coverages_exit_before_calling_verify():
    """Coverage's exit is the first thing the step reads; when it is non-zero
    that code becomes the verdict's and neither verify call runs."""
    body = _step_named("the verdict")["run"]
    lines = _logical_lines(body)
    first_read = next(i for i, ln in enumerate(lines) if "crapkit-coverage.exit" in ln)
    first_verify = next(i for i, ln in enumerate(lines) if _CALL.search(ln) and "verify" in ln)

    assert first_read < first_verify, "verify must not run before coverage's exit is read"
    assert "crapkit-verify.exit" in body


def test_the_comment_step_hands_the_builder_coverages_exit():
    body = _step_named("build the comment")["run"]
    line = next(ln for ln in _logical_lines(body) if "comment.py" in ln)

    assert "--coverage-exit" in line
    assert _builder()._parse(["--out", "x", "--coverage-exit", "5"]).coverage_exit == 5


def test_a_failed_coverage_yields_no_verdict_and_quotes_the_lane_failures_first_line():
    coverage = {"functions": 4, "files": 2, "lane_failures": {
        "py": "lane 'py' wrote no artifact on its last attempt; the .crapkit/cov/py.json on disk predates it\nsecond line"}}

    line = _builder().no_verdict_line(_read("coverage", coverage, 5))

    assert line.startswith("**no verdict: `crapkit coverage` exited 5 (")
    assert "lane 'py' failed: lane 'py' wrote no artifact on its last attempt" in line
    assert "second line" not in line
    assert "verify did not run" in line


def test_no_verdict_falls_back_to_the_job_log_when_coverage_printed_no_summary():
    """When every lane fails, coverage raises before any summary and the
    redirect target is empty; the lane names are only in the job log."""
    line = _builder().no_verdict_line(_read("coverage", None, 5))

    assert "exited 5" in line
    assert "job log" in line


def test_no_verdict_quotes_the_error_object_when_coverage_printed_one():
    """0.5.0's --json prints one error object when a crapkit error escapes."""
    coverage = {"error": {"kind": "tool", "message": "lizard is not importable\n"},
                "exit": 5, "schema": 2, "status": "error"}

    line = _builder().no_verdict_line(_read("coverage", coverage, 5))

    assert "(lizard is not importable)" in line


def test_every_lane_failing_points_at_the_job_log_not_above():
    """The CLI's `the errors are above` means stderr; nothing sits above the line
    in a pull request comment, and the lane errors are in the job log."""
    coverage = {"error": {"kind": "tool",
                          "message": "every lane failed (1 of 1); the errors are above\n"},
                "exit": 5, "schema": 2, "status": "error"}

    line = _builder().no_verdict_line(_read("coverage", coverage, 5))

    assert "(every lane failed (1 of 1); the lane errors are in the job log)" in line, line
    assert "above" not in line, line
    assert f"`({_builder().coverage_failure(_read('coverage', coverage, 5))})`" in " ".join(_readme_section().split()), \
        "the README quotes the line the builder prints"


def _refusal_without_config(directory: Path) -> dict:
    """What `coverage --json` prints in a directory with no crapkit.toml, the
    message taken from the CLI itself so the two cannot drift apart."""
    from crapkit.cli._shared import _load_repo_config
    from crapkit.errors import ConfigError

    with pytest.raises(ConfigError) as refused:
        _load_repo_config(directory)
    return {"error": {"kind": "config", "message": str(refused.value)},
            "exit": 3, "schema": 2, "status": "error"}


_WORKING_DIRECTORY_STEP = "set the action's `working-directory` input to the directory that holds crapkit.toml"


def test_no_crapkit_toml_in_the_checkout_names_the_input_that_moves_the_steps(tmp_path):
    """A monorepo job that leaves the input out ran coverage at the top and
    exited 3. The comment named the directory it looked in and no way out;
    a flag or a cd is no step a workflow author can take, the input is."""
    line = _builder().no_verdict_line(_read("coverage", _refusal_without_config(tmp_path), 3))

    assert line == (f"**no verdict: `crapkit coverage` exited 3 (no crapkit.toml at {tmp_path} - "
                    f"nothing to analyze; {_WORKING_DIRECTORY_STEP}); verify did not run.**")
    assert _WORKING_DIRECTORY_STEP in " ".join(_readme_section().split()),         "the README quotes the step the builder prints"


def test_the_body_renders_no_verdict_in_place_of_the_verify_line_when_coverage_failed():
    coverage = {"lane_failures": {"py": "lane 'py' wrote no artifact on its last attempt"}}

    text = _builder().body(_read("coverage", coverage, 5), _read("verify", None, 5),
                           _read("worklist", None), [], 5)

    assert "**no verdict: `crapkit coverage` exited 5" in text
    assert "wrote no verdict" not in text


def test_main_reads_coverages_exit_and_says_no_verdict(tmp_path):
    import json

    cov = tmp_path / "cov.json"
    cov.write_text(
        json.dumps({"exit": 5, "lane_failures": {"py": "lane 'py' wrote no artifact on its last attempt"},
                    "schema": 2, "status": "error"}),
        encoding="utf-8",
    )
    out = tmp_path / "c.md"
    _builder().main(["--coverage", str(cov), "--coverage-exit", "5", "--verify-exit", "5", "--out", str(out)])

    assert "no verdict: `crapkit coverage` exited 5 (lane 'py' failed:" in out.read_text(encoding="utf-8")


def test_the_readme_says_verify_is_skipped_when_coverage_fails():
    section = _readme_section()

    assert "no verdict" in section
    assert "verify did not run" in section


# --- the comment names the finding (spec item 10, comment side) ---------------
#
# On exit 6 the comment read "1 gate violation" over two identical-looking rows,
# the ratchet-marked legacy_router and the pull request's own route, while the
# verify payload already carried the path, function, ccn, cov and remedy; on
# exit 9 the ceiling and the uncovered lines were only in the job log.

def _failing_verify(**over) -> dict:
    """A failed verify, written as 0.8.1's per-kind lists and handed over as findings."""
    base = {"ok": False, "run_id": 3, "baseline_run": 1, "changed_files": 1,
            "gate_violations": [], "ratchet_regressions": [], "new_failures": [],
            "diff_uncovered": [], "diff_uncovered_count": 0, "diff_uncovered_max": None}
    return _as_findings({**base, **over})


def _violation() -> dict:
    return {"path": "app/calc.py", "start": 34, "long_name": "route( a , b , c , d )",
            "ccn": 8, "cov": 0.1, "crap": 54.656, "remedy": "decompose"}


def _lines(count: int) -> list[dict]:
    return [{"path": "app/calc.py", "line": 35 + n} for n in range(count)]


def test_the_verdict_names_the_rule_each_exit_code_stands_for():
    """Each label is the `rule` of the first item that fails with the exit."""
    line = _builder().verdict_line
    regression = {"path": "app/calc.py", "long_name": "f( )", "recorded": 1.0, "fresh_crap": 2.0}

    assert "exit 6: complexity gate" in line(_failing_verify(gate_violations=[_violation()]), 6)
    assert "exit 7: ratchet regressions" in line(_failing_verify(ratchet_regressions=[regression]), 7)
    assert "exit 8: new test failures" in line(_failing_verify(new_failures=["t::c0"]), 8)
    assert "exit 9: diff-coverage ceiling 3" in line(_failing_verify(
        diff_uncovered=_lines(4), diff_uncovered_count=4, diff_uncovered_max=3), 9)


def test_an_exit_no_failing_item_stands_for_reads_the_code_alone():
    """The label comes from an item, so no item names none: the comment holds
    no table of exit codes to fall back on."""
    assert _builder().verdict_line(_failing_verify(), 7).startswith("**verify failed, exit 7.** Run 3 ")


def test_lines_under_the_ceiling_label_no_exit():
    """An uncovered line fails only past diff_uncovered_max: at or under it the
    lines are listed and the exit (here the gate's) keeps its own label."""
    verify = _failing_verify(gate_violations=[_violation()], diff_uncovered=_lines(3),
                             diff_uncovered_count=3, diff_uncovered_max=3)

    assert _builder().verdict_line(verify, 6).splitlines()[0] == "**verify failed, exit 6: complexity gate.**"


def _scanned_key_reads(source: str) -> set[tuple[str, str]]:
    """(receiver, key) for every `x.get("key")`, `x["key"]` and `_need(x, "key", ...)` in source."""
    import ast

    reads = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get":
            key, receiver = node.args[0] if node.args else None, node.func.value
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "_need":
            receiver, key = (node.args[0], node.args[1]) if len(node.args) >= 2 else (None, None)
        elif isinstance(node, ast.Subscript):
            key, receiver = node.slice, node.value
        else:
            continue
        if isinstance(key, ast.Constant) and isinstance(key.value, str) and receiver is not None:
            reads.add((ast.unparse(receiver), key.value))
    return reads


# The two places an old key's name is still read, each off its own object: the
# counts verify prints beside findings, and the error object's refused names.
_ALLOWED_READS = {("_counts(verify)", "diff_uncovered_count"), ("_counts(verify)", "diff_uncovered_max"),
                  ("error", "unread_files")}

# The old keys no 0.9.0 name reuses, so comment.py holds none of them as text.
# The read scan sees only a constant key, and a tuple of names read through a
# loop variable would pass it.
_GONE_KEYS = {"gate_violations", "ratchet_regressions", "new_failures"}


def _named_gone_keys(source: str) -> set[str]:
    """Every gone key that appears in source as a string constant."""
    import ast

    return {node.value for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Constant) and node.value in _GONE_KEYS}


def test_the_comment_reads_no_old_per_kind_key_off_the_verify_payload():
    """Every finding reaches the comment as a findings item, so a read of an old
    key would see a list 0.9.0 stops printing and render nothing for it."""
    source = BUILDER.read_text(encoding="utf-8")
    reads = _scanned_key_reads(source)

    old = {(receiver, key) for receiver, key in reads if key in OLD_KEYS}
    assert old == _ALLOWED_READS, sorted(old - _ALLOWED_READS)
    assert not _named_gone_keys(source), sorted(_named_gone_keys(source))


def test_the_scan_catches_a_read_of_an_old_key():
    planted = 'def f(verify):\n    return verify.get("gate_violations", []) + verify["overridden"]\n'
    looped = ('LISTS = ("gate_violations", "ratchet_regressions", "overridden")\n'
              'def f(verify):\n    return [verify.get(key) for key in LISTS]\n')

    assert _scanned_key_reads(planted) == {("verify", "gate_violations"), ("verify", "overridden")}
    assert _named_gone_keys(looped) == {"gate_violations", "ratchet_regressions"}


def test_the_verdict_prints_one_bullet_per_gate_violation():
    line = _builder().verdict_line(_failing_verify(gate_violations=[_violation()]), 6)

    assert "- gate: `app/calc.py:34` `route( a , b , c , d )` ccn 8, cov 10%, crap 54.7 -> decompose" in line


def test_the_verdict_prints_one_bullet_per_ratchet_regression():
    verify = _failing_verify(ratchet_regressions=[
        {"path": "app/calc.py", "long_name": "legacy_router( a , b , c , d , e )",
         "recorded": 72.0, "fresh_crap": 80.5}])

    line = _builder().verdict_line(verify, 7)

    assert "- ratchet: `app/calc.py` `legacy_router( a , b , c , d , e )` 72.0 -> 80.5 (recorded -> fresh)" in line


def test_the_verdict_prints_one_bullet_per_new_test_failure():
    line = _builder().verdict_line(_failing_verify(new_failures=["tests/test_calc.py::test_route"]), 8)

    assert "- new test failure: `tests/test_calc.py::test_route`" in line


_GITHUB_COMMENT_LIMIT = 65536


def _failures(count: int) -> list:
    return [f"tests/unit/test_module_{i}.py::test_a_case_whose_name_runs_long_{i}" for i in range(count)]


def _violations(count: int) -> list:
    return [{**_violation(), "start": i, "long_name": f"route_{i}( a , b , c , d )"} for i in range(count)]


def _regressions(count: int) -> list:
    return [{"path": f"app/m{i}.py", "long_name": f"f{i}( x )", "recorded": 8.0, "fresh_crap": 9.0}
            for i in range(count)]


# A finding kind with more entries than one comment can carry: the entries the
# verdict prints, and the line that counts the rest.
_FLOODS = {
    "10-new-failures": (dict(new_failures=_failures(10)), 8, 10, None),
    "1500-new-failures": (dict(new_failures=_failures(1500)), 8, 50,
                          "- and 1450 more new test failures; `crapkit verify` lists them all"),
    "1000-gate-violations": (dict(gate_violations=_violations(1000)), 6, 50,
                             "- and 950 more gate violations; `crapkit verify` lists them all"),
    "1000-ratchet-regressions": (dict(ratchet_regressions=_regressions(1000)), 7, 50,
                                 "- and 950 more ratchet regressions; `crapkit verify` lists them all"),
}


@pytest.mark.parametrize("name", list(_FLOODS))
def test_a_flood_of_findings_prints_fifty_of_a_kind_and_counts_the_rest(name):
    """Every entry was a bullet, and GitHub refuses a comment body over 65,536
    characters: 1,500 new failures made a 152,245-character body, the POST came
    back 422, and the pull request got no comment at all."""
    over, code, shown, rest = _FLOODS[name]

    text = _builder().body(_read("coverage", None), _read("verify", _failing_verify(**over), code),
                           _read("worklist", None), [], 5)

    assert len(text) <= _GITHUB_COMMENT_LIMIT
    assert len([ln for ln in text.splitlines() if ln.startswith("- ") and " more " not in ln]) == shown
    assert rest is None or rest in text


def test_a_body_over_githubs_limit_is_cut_below_it_and_says_so(tmp_path):
    """Long names and a large `top` still make a table GitHub refuses. The
    request body is cut at a line under the limit, in UTF-8 bytes so no count
    of a multibyte character can tip it over; the marker stays first, so the
    next push still edits this comment, and the markdown the step prints to
    the job log keeps every row."""
    worklist = tmp_path / "worklist.json"
    worklist.write_text(json.dumps({"active": [
        {"path": f"app/m{i}.py", "start": 1, "function": "é" * 300, "handle": f"e{i}",
         "ccn": 9, "cov": None, "crap": None, "risk": 1.0, "remedy": "decompose",
         "ratchet_mark": None} for i in range(1000)],
        "shallow": False, "exit": 0, "schema": 2, "status": "ok"}), encoding="utf-8")
    out, request = tmp_path / "c.md", tmp_path / "c.json"

    _builder().main(["--worklist", str(worklist), "--top", str(10 ** 20), "--out", str(out),
                     "--json-out", str(request)])

    sent = json.loads(request.read_text(encoding="utf-8"))["body"]
    assert len(sent.encode("utf-8")) <= _GITHUB_COMMENT_LIMIT
    assert sent.startswith(_builder().MARKER)
    assert sent.endswith("the comment stopped at GitHub's 65,536-character limit; the job log above "
                         "holds the whole text.\n")
    assert out.read_text(encoding="utf-8").count("| `app/m") == 1000


def test_a_flood_of_new_failures_posts_one_comment_github_accepts(tmp_path):
    """The whole route: main() writes the request body, the post step sends it,
    and the local API refuses a body over the limit with 422 as GitHub does."""
    verify = tmp_path / "verify.json"
    verify.write_text(
        json.dumps({**_failing_verify(new_failures=_failures(1500)),
                    "exit": 8, "schema": 2, "status": "fail"}),
        encoding="utf-8",
    )
    request = tmp_path / "request.json"
    _builder().main(["--verify", str(verify), "--verify-exit", "8", "--out", str(tmp_path / "c.md"),
                     "--json-out", str(request)])

    result, writes = _post_under_real_gh(tmp_path, [], request=request)

    assert writes == _POST_FRESH
    assert "posting the crapkit comment exited 0" in result.stdout, result.stdout + result.stderr


def test_the_verdict_lists_the_first_twenty_uncovered_changed_lines_grouped_per_file():
    uncovered = [{"path": "a.py", "line": n} for n in range(1, 16)] + \
                [{"path": "b.py", "line": n} for n in range(1, 11)]
    verify = _failing_verify(diff_uncovered=uncovered, diff_uncovered_count=25, diff_uncovered_max=3)

    line = _builder().verdict_line(verify, 9)

    assert "- uncovered lines in `a.py`: 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15" in line
    assert "- uncovered lines in `b.py`: 1, 2, 3, 4, 5" in line
    assert "- uncovered lines in `b.py`: 1, 2, 3, 4, 5, 6" not in line
    assert "- and 5 more uncovered changed lines" in line


def test_the_counts_line_stays_verbatim_below_the_bullets():
    verify = _failing_verify(gate_violations=[_violation()],
                             diff_uncovered=[{"path": "app/calc.py", "line": 35}], diff_uncovered_count=1)

    lines = _builder().verdict_line(verify, 6).splitlines()

    assert lines[0] == "**verify failed, exit 6: complexity gate.**"
    assert lines[-1] == ("Run 3 against baseline 1, 1 changed file: 1 gate violation, "
                         "0 ratchet regressions, 0 new test failures, 1 uncovered changed line.")
    assert [ln for ln in lines if ln.startswith("- ")] == [
        "- gate: `app/calc.py:34` `route( a , b , c , d )` ccn 8, cov 10%, crap 54.7 -> decompose",
        "- uncovered lines in `app/calc.py`: 35"]


def test_a_gate_violation_with_no_coverage_prints_a_dash():
    """An untested function's cov is null in the payload."""
    line = _builder().verdict_line(_failing_verify(gate_violations=[{**_violation(), "cov": None}]), 6)

    assert "cov -," in line


def test_a_changed_file_no_reader_could_read_gets_its_own_bullet():
    """Exit 6 with no gate violation to name: the bullet says which file and
    what to change, where the counts alone read 0 gate violations."""
    unread = {"path": "src/a.ts", "reason": "src/a.ts:12: arrow refused; wrap it", "dirty": False}

    line = _builder().verdict_line(_failing_verify(unread_files=[unread]), 6)

    assert ("- unread: `src/a.ts`, so the gate judged none of its functions: "
            "src/a.ts:12: arrow refused; wrap it") in line.splitlines(), line


@pytest.mark.parametrize(("gate", "unread", "counted"), [
    pytest.param(0, 1, "1 gate violation (1 unread file)", id="only-an-unread-file"),
    pytest.param(1, 2, "3 gate violations (2 unread files)", id="unread-files-beside-a-violation"),
    pytest.param(1, 0, "1 gate violation,", id="no-unread-file-reads-as-before"),
])
def test_the_counts_line_counts_an_unread_file_as_a_gate_violation(gate, unread, counted):
    """An unread file fails the gate, exit 6, like a function over the ceiling.
    The counts read `0 gate violations` under `verify failed, exit 6` for a
    verify whose only finding was one."""
    files = [{"path": f"src/{n}.ts", "reason": "arrow refused", "dirty": False} for n in range(unread)]
    verify = _failing_verify(gate_violations=[_violation()] * gate, unread_files=files)

    counts = _builder().verdict_line(verify, 6).splitlines()[-1]

    assert f"1 changed file: {counted}" in counts, counts


def test_the_readme_quotes_the_count_an_unread_file_gets():
    files = [{"path": "src/a.ts", "reason": "arrow refused", "dirty": False}]
    counts = _builder().verdict_line(_failing_verify(unread_files=files), 6).splitlines()[-1]
    quoted = "1 gate violation (1 unread file)"

    assert quoted in counts
    assert f"`{quoted}`" in _readme_section()


def test_a_marked_row_is_labelled_accepted_debt():
    marked = {"path": "app/calc.py", "start": 19, "function": "legacy_router( a , b , c , d , e )",
              "handle": "legacy_router", "ccn": 8, "cov": None, "crap": None,
              "risk": 4.0, "remedy": "decompose", "ratchet_mark": 72.0}
    fresh = {**marked, "start": 34, "function": "route( a , b , c , d )", "handle": "route",
             "ratchet_mark": None}

    text = _builder().table([marked, fresh])

    assert "| `legacy_router( a , b , c , d , e )` | 8 | - | - | 4.0 | decompose (accepted debt) |" in text
    assert "| `route( a , b , c , d )` | 8 | - | - | 4.0 | decompose |" in text


def test_a_row_without_the_mark_field_renders_as_before():
    """A 0.4.x worklist payload carries no ratchet_mark."""
    text = _builder().table(_worklist()["active"][:1])

    assert "accepted debt" not in text


def test_rows_named_by_a_finding_come_first_and_survive_the_cap():
    worklist = {"active": [
        {"path": "app/calc.py", "start": 19, "function": "legacy_router( a , b , c , d , e )"},
        {"path": "app/calc.py", "start": 34, "function": "route( a , b , c , d )"}]}
    named = {("app/calc.py", "route( a , b , c , d )")}

    picked = _builder().rows(worklist, ["app/calc.py"], 1, named)

    assert [row["function"] for row in picked] == ["route( a , b , c , d )"]


def test_the_findings_name_the_rows_the_table_lists_first():
    """Only failing items that carry a path and a long_name: an unread file and
    an uncovered line name a file only, and report-only items such as overridden
    functions do not crowd failing rows out of the capped table."""
    verify = _failing_verify(
        gate_violations=[_violation()],
        unread_files=[{"path": "src/a.ts", "reason": "arrow refused"}],
        ratchet_regressions=[{"path": "app/calc.py", "long_name": "legacy_router( a , b , c , d , e )",
                              "recorded": 72.0, "fresh_crap": 80.5}],
        overridden=[{"path": "app/other.py", "long_name": "f( )"}],
        diff_uncovered=_lines(1), diff_uncovered_count=1)

    assert _builder().named_by_findings(verify) == {
        ("app/calc.py", "route( a , b , c , d )"),
        ("app/calc.py", "legacy_router( a , b , c , d , e )")}
    assert _builder().named_by_findings(None) == set()


FIXTURES = ROOT / "tests" / "fixtures" / "action_comment"


def test_the_readme_comment_is_the_render_of_the_recorded_payloads(tmp_path):
    """comment.py promises the README fence is the byte-identical render of
    three saved payloads; the payloads live beside this test, so the fence is
    regenerated from a failing example and not written by hand."""
    out = tmp_path / "comment.md"
    _builder().main(["--coverage", str(FIXTURES / "coverage.json"), "--coverage-exit", "0",
                     "--verify", str(FIXTURES / "verify.json"), "--verify-exit", "6",
                     "--worklist", str(FIXTURES / "worklist.json"),
                     "--changed", str(FIXTURES / "changed.txt"), "--top", "5", "--out", str(out)])
    fence = re.search(r"```markdown\n(<!-- crapkit-action -->\n.*?)```", _readme_section(), re.S)

    assert fence, "the README section lost its rendered comment"
    assert fence.group(1) == out.read_text(encoding="utf-8")


def test_the_fixture_readme_s_command_regenerates_the_fence(tmp_path):
    """The command a maintainer copies passes every exit code, the worklist's
    included, and says crapkit must be installed for the render to import."""
    import shlex

    page = (FIXTURES / "README.md").read_text(encoding="utf-8")
    command = shlex.split(page.split("Regenerate the fence")[1].split("\n\n")[1].replace("\\\n", " "))
    argv = command[2:command.index("--out") + 1] + [str(tmp_path / "comment.md")]
    _builder().main([str(ROOT / arg) if arg.startswith("tests/") else arg for arg in argv])
    fence = re.search(r"```markdown\n(<!-- crapkit-action -->\n.*?)```", _readme_section(), re.S)

    assert "needs crapkit installed" in page
    assert command[command.index("--worklist-exit") + 1] == "0"
    assert command[:2] == ["python", "tools/action/comment.py"]
    assert fence.group(1) == (tmp_path / "comment.md").read_text(encoding="utf-8")


def _documented_verify_keys() -> set[str]:
    """The top-level keys of the `crapkit verify --json` sample in docs/agent-json.md,
    which test_cli_verifying_inproc.py holds to the keys verify prints."""
    page = (ROOT / "docs" / "agent-json.md").read_text(encoding="utf-8")
    sample = page.split("$ crapkit verify --json", 1)[1].split("```json", 1)[1]
    return set(json.loads(sample.split("```", 1)[0]))


def test_the_recorded_verify_payload_carries_every_key_verify_prints():
    """The README fence renders this payload. One recorded before verify gained
    `changed_paths` rendered the counts line with no file names, so the page
    showed a comment no current release writes. The old per-kind keys are left
    out: the comment reads `findings` and `counts` in their place."""
    recorded = set(json.loads((FIXTURES / "verify.json").read_text(encoding="utf-8")))
    wanted = _documented_verify_keys() - set(OLD_KEYS)

    assert wanted <= recorded, sorted(wanted - recorded)
    assert {"findings", "counts"} <= recorded
    assert not recorded & set(OLD_KEYS), sorted(recorded & set(OLD_KEYS))


def _recorded_verify() -> dict:
    return json.loads((FIXTURES / "verify.json").read_text(encoding="utf-8"))


def test_the_recorded_findings_name_the_function_the_old_lists_named():
    """The recorded findings carry failing route (gate violation) and score_tier
    (crossing); report-only parse_rule (added mark & changed) and normalize_tag
    (changed) have fails=False and are not prioritized."""
    assert _builder().named_by_findings(_recorded_verify()) == {
        ("app/calc.py", "route( a , b , c , d )"),
        ("app/tiers.py", "score_tier( a , b , c , d )"),
    }


# --- the counts line, checked three ways ----------------------------------------------

# Check 1, by hand: the items of each kind a findings list holds (and counts'
# diff_uncovered_count), and the counts line the comment closes with.
_KINDS_TO_COUNTS = [
    ({}, 0, "0 gate violations, 0 ratchet regressions, 0 new test failures, 0 uncovered changed lines"),
    ({"gate_violation": 1}, 0,
     "1 gate violation, 0 ratchet regressions, 0 new test failures, 0 uncovered changed lines"),
    ({"gate_violation": 2, "unread_file": 1}, 0,
     "3 gate violations (1 unread file), 0 ratchet regressions, 0 new test failures, "
     "0 uncovered changed lines"),
    ({"ratchet_regression": 2, "new_failure": 1}, 0,
     "0 gate violations, 2 ratchet regressions, 1 new test failure, 0 uncovered changed lines"),
    ({"diff_uncovered": 2}, 60,
     "0 gate violations, 0 ratchet regressions, 0 new test failures, 60 uncovered changed lines"),
    ({"unreadable_name": 2}, 0,
     "2 unreadable names, 0 gate violations, 0 ratchet regressions, 0 new test failures, "
     "0 uncovered changed lines"),
    ({"overridden": 3, "new_failure": 1}, 0,
     "0 gate violations, 0 ratchet regressions, 1 new test failure, 0 uncovered changed lines"),
]


def _kinds_payload(kinds: dict, uncovered: int) -> dict:
    items = [{"kind": kind, "fails": kind not in ("overridden", "carried"),
              "exit_code": None, "rule": kind,
              "path": f"src/{kind}{n}.py", "start": 1, "long_name": f"f{n}( )",
              "ccn": 8, "cov": 0.0, "crap": 72.0, "reason": "bad",
              "recorded": 1.0, "fresh_crap": 2.0, "test": f"t::{n}", "line": n}
             for kind, count in kinds.items() for n in range(count)]
    return {"ok": False, "run_id": 3, "baseline_run": 1, "baseline_commit": "a" * 40,
            "changed_files": 1, "changed_paths": [], "findings": items,
            "counts": {"diff_uncovered_count": uncovered, "diff_uncovered_max": None},
            "lanes_without_results": [], "lanes_without_baseline_results": []}


@pytest.mark.parametrize("kinds, uncovered, counted", _KINDS_TO_COUNTS,
                         ids=["+".join(kinds) or "none" for kinds, _, _ in _KINDS_TO_COUNTS])
def test_the_counts_line_counts_the_items_of_each_kind(kinds, uncovered, counted):
    counts = _builder().verdict_line(_kinds_payload(kinds, uncovered), 6).splitlines()[-1]

    assert counts.endswith(f"Run 3 against baseline 1, 1 changed file: {counted}."), counts


def _counted(count: int, noun: str) -> str:
    return f"{count} {noun}" + ("" if count == 1 else "s")


def test_the_recorded_counts_are_the_lengths_of_its_findings_per_kind():
    """Check 2: the fence's counts line, rebuilt here from len() per kind over
    the payload's findings, with no line of comment.py."""
    verify = _recorded_verify()
    per_kind = {}
    for item in verify["findings"]:
        per_kind[item["kind"]] = per_kind.get(item["kind"], 0) + 1
    gate = per_kind.get("gate_violation", 0) + per_kind.get("unread_file", 0)
    expected = ", ".join([_counted(gate, "gate violation"),
                          _counted(per_kind.get("ratchet_regression", 0), "ratchet regression"),
                          _counted(per_kind.get("new_failure", 0), "new test failure"),
                          _counted(verify["counts"]["diff_uncovered_count"], "uncovered changed line")])
    fence = _readme_section().split("```markdown\n", 1)[1].split("```", 1)[0]

    assert per_kind == {
        "gate_violation": 1,
        "crossing": 1,
        "diff_uncovered": 18,
        "suppression": 2,
        "added_mark": 1,
        "changed_function": 3,
    }
    assert (
        "Run 2 against baseline 1, 5 changed files (`app/calc.py`, `crapkit-ratchet.tsv`, "
        f"`crapkit-reasons.tsv` and 2 more): {expected}.\n"
    ) in fence


def test_the_readme_fence_names_the_file_behind_verify_s_count():
    fence = _readme_section().split("```markdown\n", 1)[1].split("```", 1)[0]

    assert (
        "Run 2 against baseline 1, 5 changed files (`app/calc.py`, `crapkit-ratchet.tsv`, "
        "`crapkit-reasons.tsv` and 2 more): 1 gate violation"
    ) in fence


# --- the scored line quotes the ceilings and a lane failure (spec item 11) -----

def _coverage(**over) -> dict:
    base = {"functions": 12, "files": 3, "over_target": 2, "crap_load": 45.2, "grade": "B",
            "ceilings": {"default": 6}, "empty_scopes": {}, "lane_failures": {}}
    return {**base, **over}


def test_the_scored_line_quotes_the_ceiling_the_count_is_judged_against():
    line = _builder().scored_line

    assert "2 over ceiling 6," in line(_coverage(ceilings={"default": 6}))
    assert "2 over their ceilings (6; reports 12, util 4)," in line(
        _coverage(ceilings={"default": 6, "reports": 12, "util": 4}))


def test_a_payload_without_ceilings_names_no_number():
    """A payload missing `ceilings` refuses naming the field instead of falling back."""
    sample = _coverage()
    del sample["ceilings"]
    line = _builder().scored_line(sample)

    assert "ceilings" in line and "coverage --json" in line
    assert "over the ceiling" not in line


def test_the_scored_line_quotes_the_first_line_of_a_lane_failure():
    coverage = _coverage(lane_failures={"js": "lane 'js' wrote no artifact on its last attempt\n  full log: x"})

    line = _builder().scored_line(coverage)

    assert line.endswith("grade B; lane 'js' failed: lane 'js' wrote no artifact on its last attempt.")
    assert "full log" not in line


@pytest.mark.parametrize("files, why", [(0, "it claims no file"),
                                        (2, "no reader could read its 2 files")])
def test_the_scored_line_names_a_scope_that_scored_no_function(files, why):
    """A scope that scored nothing adds nothing over the ceiling, so the line
    says no grade and names what went unscored."""
    coverage = _coverage(functions=0, over_target=0, crap_load=0, grade=None,
                         empty_scopes={"src": files})

    line = _builder().scored_line(coverage)

    assert line.endswith(
        f"no grade (nothing scored); scope `src` scored no function: {why}."), line
    assert "grade None" not in line and "grade ?" not in line, line


def test_scored_line_prints_no_grade_when_nothing_was_scored():
    sample = _coverage(functions=0, files=0, over_target=0, crap_load=0, grade=None)
    line = _builder().scored_line(sample)

    assert line == "0 functions in 0 files, 0 over ceiling 6, CRAP load 0, no grade (nothing scored)."
    assert "grade None" not in line and "grade ?" not in line
    del sample["grade"]
    refused = _builder().scored_line(sample)
    assert "grade" in refused and "coverage --json" in refused


def test_the_scored_line_quotes_the_error_message_when_coverage_died_under_json():
    """0.5.0's --json prints one error object on stdout when a crapkit error
    escapes, so the sentence that names the fix reaches the comment."""
    coverage = {"error": {"kind": "tool", "message": "lane 'py' cannot import pytest-cov; pip install pytest-cov\n"},
                "exit": 5, "schema": 2, "status": "error"}

    line = _builder().coverage_line(_read("coverage", coverage, 5))

    assert line == "`crapkit coverage` exited 5: lane 'py' cannot import pytest-cov; pip install pytest-cov."


def test_a_verify_error_object_is_quoted_and_never_counted():
    """0.5.0's `verify --json` prints one error object when a crapkit error
    escapes (a missing baseline commit, exit 4). Read as a verdict it would
    count nothing over "Run None against baseline None"."""
    message = ("baseline commit a74260f321f is not an ancestor of HEAD in this shallow clone, "
               "which does not hold it; set fetch-depth: 0 on the checkout or run git fetch --unshallow")
    verify = {"error": {"kind": "git", "message": message + "\n"},
              "exit": 4, "schema": 2, "status": "error"}

    line = _builder().verify_line(_read("verify", verify, 4))

    assert line == f"**`crapkit verify` exited 4 and wrote no verdict: {message}.**"



# --- test results a verdict could not judge -------------------------------------

def test_a_pass_names_the_lanes_whose_failures_went_unchecked():
    """`verify passed` beside a lane that recorded no test results read as a
    suite that failed nothing, when nothing checked it."""
    verify = {**_failing_verify(), "ok": True, "lanes_without_results": ["py"]}

    line = _builder().verdict_line(verify, 0)

    assert line == ("**verify passed.** Run 3 against baseline 1, 1 changed file. New test "
                    "failures went unchecked in lane `py`: it recorded no test results.")


def test_a_pass_with_every_lane_checked_reads_as_before():
    verify = {**_failing_verify(), "ok": True, "lanes_without_results": []}

    assert _builder().verdict_line(verify, 0) ==         "**verify passed.** Run 3 against baseline 1, 1 changed file."


def test_a_failure_the_baseline_could_not_judge_says_it_may_predate_the_change():
    """The fork point's lane declared no results_artifact, so a test that
    failed there too counts as new; the comment must not pin it on the PR."""
    verify = _failing_verify(new_failures=["t::c0"], lanes_without_baseline_results=["py"])

    line = _builder().verdict_line(verify, 8)

    assert "- new test failure: `t::c0`" in line
    assert ("- lane `py`: the baseline recorded no failure list, so its new failures may "
            "predate this change") in line, line


def test_a_file_baseline_is_named_by_its_commit_not_as_none():
    verify = {**_failing_verify(), "ok": True, "baseline_run": None,
              "baseline_commit": "abc1234def5678"}

    line = _builder().verdict_line(verify, 0)

    assert "None" not in line, line
    assert "Run 3 against the baseline file at abc1234def5, 1 changed file." in line, line



# --- a payload the Action never got ---------------------------------------------

def test_no_summary_at_all_blames_a_crash_and_not_every_lane():
    """Since 0.5.0 a run whose every lane failed prints an error object, so an
    empty payload means crapkit printed nothing: it crashed or was killed."""
    line = _builder().no_verdict_line(_read("coverage", None, 1))

    assert "every lane failed" not in line, line
    assert line == ("**no verdict: `crapkit coverage` exited 1 (it printed no run summary, so "
                    "it crashed or was killed before scoring; its error is in the job log); "
                    "verify did not run.**")


def test_a_worklist_error_object_is_quoted_and_not_read_as_an_empty_ranking():
    """`crapkit worklist --json` with no run to read prints an error object and
    exits 1; the comment said no function in the changed files ranked."""
    worklist = {"error": {"exit": 1, "kind": "state",
                          "message": "no snapshot in /repo/.crapkit/crap.sqlite: run "
                                     "`crapkit coverage` first\n"}}

    text = _builder().body(_read("coverage", None), _read("verify", None, 1),
                           _read("worklist", worklist, 1), ["src/a.py"], 5)

    assert "No ranked function" not in text, text
    assert ("`crapkit worklist` exited 1: no snapshot in /repo/.crapkit/crap.sqlite: run "
            "`crapkit coverage` first.") in text, text


def test_a_worklist_that_printed_nothing_says_so_and_ranks_no_top_zero():
    text = _builder().body(_read("coverage", None), _read("verify", None, 1), _read("worklist", None), [], 5)

    assert "No ranked function" not in text and "top 0" not in text, text
    assert "\n### Worklist: the whole repository\n" in text, text
    assert "`crapkit worklist` printed no ranking; its error is in the job log." in text, text


def test_a_worklist_that_ran_and_ranks_nothing_in_the_diff_still_says_so():
    text = _builder().body(_read("coverage", None), _read("verify", None, 1), _read("worklist", _worklist()),
                           ["docs/readme.md"], 5)

    assert "No ranked function in these files." in text, text


# --- each saved file read through crapkit.payload ---------------------------------

def _rendered(tmp_path, coverage, verify, worklist, *, coverage_exit=0, verify_exit=0,
              worklist_exit=None) -> list[str]:
    """The lines main renders from three saved files holding these texts. A
    text given as None leaves no file: the step that writes it was skipped."""
    argv = ["--out", str(tmp_path / "c.md"), "--coverage-exit", str(coverage_exit),
            "--verify-exit", str(verify_exit)]
    for name, text in (("coverage", coverage), ("verify", verify), ("worklist", worklist)):
        if text is not None:
            (tmp_path / f"{name}.json").write_text(text, encoding="utf-8")
        argv += [f"--{name}", str(tmp_path / f"{name}.json")]
    if worklist_exit is not None:
        argv += ["--worklist-exit", str(worklist_exit)]
    assert _builder().main(argv) == 0
    return (tmp_path / "c.md").read_text(encoding="utf-8").splitlines()


def _error_text(exit_code: int, message: str) -> str:
    return json.dumps({"error": {"kind": "tool", "message": message + "\n"},
                       "exit": exit_code, "schema": 2, "status": "error"})


_SUMMARY = json.dumps({"functions": 1, "files": 1, "over_target": 0, "crap_load": 1.0, "grade": "A",
                       "ceilings": {"default": 6}, "empty_scopes": {}, "lane_failures": {},
                       "exit": 0, "schema": 2, "status": "ok"})
_PASSED = json.dumps({"ok": True, "run_id": 2, "baseline_run": 1, "baseline_commit": "a" * 40,
                      "changed_files": 0, "changed_paths": [], "findings": [],
                      "counts": {"diff_uncovered_count": 0, "diff_uncovered_max": None},
                      "lanes_without_results": [], "lanes_without_baseline_results": [],
                      "exit": 0, "schema": 2, "status": "ok"})
_RANKED_BODY = {"active": [{"path": "a.py", "start": 1, "function": "f( )", "handle": "f",
                            "ccn": 9, "cov": None, "crap": None, "risk": 3.0,
                            "remedy": "decompose", "ratchet_mark": None}],
                "shallow": False}
_RANKED = json.dumps({**_RANKED_BODY, "exit": 0, "schema": 2, "status": "ok"})
_RANKED_ERROR = json.dumps({**_RANKED_BODY, "exit": 1, "schema": 2, "status": "error"})
_ROW = "| `a.py:1` | `f( )` | 9 | - | - | 3.0 | decompose |"
_NO_RANKING = "`crapkit worklist` printed no ranking; its error is in the job log."
_NOT_SHOWN = "`crapkit worklist` exited 1, so its ranking is not shown; its error is in the job log."


@pytest.mark.parametrize("coverage, scored, why", [
    ("", "`crapkit coverage` wrote no run summary.",
     "it printed no run summary, so it crashed or was killed before scoring; its error is in the job log"),
    (_error_text(5, "lizard is not importable"), "`crapkit coverage` exited 5: lizard is not importable.",
     "lizard is not importable"),
    (_error_text(5, "every lane failed (1 of 1); the errors are above"),
     "`crapkit coverage` exited 5: every lane failed (1 of 1); the errors are above.",
     "every lane failed (1 of 1); the lane errors are in the job log"),
], ids=["empty-after-a-crash", "error-object", "every-lane-failed"])
def test_a_failed_coverage_renders_its_sentence_from_saved_files(tmp_path, coverage, scored, why):
    """The verify file stays empty: the verdict step writes nothing after a
    failed coverage and records coverage's code as its own."""
    lines = _rendered(tmp_path, coverage, "", _RANKED, coverage_exit=5, verify_exit=5)

    assert lines[4:7] == [scored, "", f"**no verdict: `crapkit coverage` exited 5 ({why}); verify did not run.**"]
    assert not [line for line in lines if "wrote no verdict" in line], lines


@pytest.mark.parametrize("text", [None, "", '{"functions": 1, "fil', "Traceback (most recent call last):"],
                         ids=["missing", "empty", "truncated-json", "prose"])
def test_a_missing_empty_truncated_or_prose_file_reads_as_nothing_never_a_traceback(tmp_path, text):
    lines = _rendered(tmp_path, text, text, text, verify_exit=4, worklist_exit=0)

    assert (lines[4], lines[6], lines[-1]) == (
        "`crapkit coverage` wrote no run summary.",
        "**`crapkit verify` exited 4 and wrote no verdict.** Read the job log: this is tooling, not a score.",
        _NO_RANKING)


@pytest.mark.parametrize("worklist, gap", [
    (_error_text(1, "no snapshot in /repo/.crapkit/crap.sqlite: run `crapkit coverage` first"),
     "`crapkit worklist` exited 1: no snapshot in /repo/.crapkit/crap.sqlite: run `crapkit coverage` first."),
    ("", _NO_RANKING),
    (_RANKED_ERROR, _NOT_SHOWN),
], ids=["error-object", "empty-file", "ranking"])
def test_a_worklist_at_exit_1_says_why_it_shows_no_ranking(tmp_path, worklist, gap):
    lines = _rendered(tmp_path, _SUMMARY, _PASSED, worklist, worklist_exit=1)

    assert lines[-3:] == ["### Worklist: the whole repository", "", gap], lines


@pytest.mark.parametrize("worklist_exit, payload, last", [
    (None, _RANKED, _ROW), (0, _RANKED, _ROW), (1, _RANKED_ERROR, _NOT_SHOWN),
], ids=["flag-left-out", "exit-0", "exit-1"])
def test_one_worklist_payload_is_a_table_at_exit_0_and_a_gap_at_exit_1(tmp_path, worklist_exit, payload, last):
    """The saved-payload route passes no --worklist-exit, which reads as 0."""
    assert _rendered(tmp_path, _SUMMARY, _PASSED, payload, worklist_exit=worklist_exit)[-1] == last


def test_a_baseline_file_verdict_names_its_commit_from_saved_files(tmp_path):
    """`verify --baseline-tsv` measures against a file, so baseline_run is null."""
    verify = json.dumps({"ok": True, "run_id": 3, "baseline_run": None, "baseline_commit": "abc1234def5678",
                         "changed_files": 1, "changed_paths": [], "findings": [],
                         "counts": {"diff_uncovered_count": 0, "diff_uncovered_max": None},
                         "lanes_without_results": [], "lanes_without_baseline_results": [],
                         "exit": 0, "schema": 2, "status": "ok"})

    lines = _rendered(tmp_path, _SUMMARY, verify, _RANKED)

    assert lines[6] == "**verify passed.** Run 3 against the baseline file at abc1234def5, 1 changed file."
    assert not [line for line in lines if "baseline None" in line], lines


_CLAIMED = {"ok": False, "run_id": None, "baseline_run": 1, "baseline_commit": "a" * 40,
            "changed_files": 0, "changed_paths": [],
            "counts": {"diff_uncovered_count": 0, "diff_uncovered_max": None},
            "lanes_without_results": [], "lanes_without_baseline_results": [],
            "findings": [{"kind": "unreadable_name", "fails": True, "exit_code": 3, "rule": "unreadable name",
                          "path": "src/caf\\xe9.py", "scope": "src", "reason": "rename it (git mv)"}]}


def test_a_claimed_name_at_exit_3_is_a_verdict_with_its_bullet(tmp_path):
    """The payload reader reads verify's exit 3 beside a payload as a verdict,
    since the unreadable_name row of verify.FINDING_KINDS exits 3."""
    verify = json.dumps({**_CLAIMED, "exit": 3, "schema": 2, "status": "fail"})
    lines = _rendered(tmp_path, _SUMMARY, verify, _RANKED, verify_exit=3)

    assert lines[6:9] == ["**verify failed, exit 3: unreadable name.**", "",
                          "- unreadable name: `src/caf\\xe9.py`: rename it (git mv)"], lines


def test_a_verify_payload_beside_an_exit_no_finding_kind_has_is_no_verdict(tmp_path):
    """No finding kind exits 1, so a payload printed beside it comes from a
    verify that failed, and the reviewer never reads it as a verdict."""
    verify = json.dumps({**_CLAIMED, "exit": 1, "schema": 2, "status": "error"})
    lines = _rendered(tmp_path, _SUMMARY, verify, _RANKED, verify_exit=1)

    assert lines[6] == ("**`crapkit verify` exited 1 and wrote no verdict.** Read the job log: this is "
                        "tooling, not a score.")


def test_the_builder_reads_no_error_key_of_its_own():
    """crapkit.payload decides what an error object is; a second check here
    would be a private copy of that rule."""
    source = BUILDER.read_text(encoding="utf-8")

    assert not re.findall(r"""(?:\.get\(|\[)\s*["']error["']""", source)
    assert "from crapkit.payload import Outcome, read_outcome" in source


def test_the_worklist_step_records_its_exit_and_the_comment_step_hands_it_over():
    ranked = _step_named("the ranked worklist")["run"]
    line = next(ln for ln in _logical_lines(_step_named("build the comment")["run"]) if "comment.py" in ln)

    assert 'echo "$code" > "$CRAPKIT_STATE/crapkit-worklist.exit"' in ranked
    assert '--worklist-exit "$(cat "$CRAPKIT_STATE/crapkit-worklist.exit")"' in line
    assert _builder()._parse(["--out", "x", "--worklist-exit", "1"]).worklist_exit == 1
    assert _builder()._parse(["--out", "x"]).worklist_exit == 0


def test_the_builders_help_lists_the_worklist_exit_and_its_default(capsys):
    with pytest.raises(SystemExit):
        _builder()._parse(["--help"])

    assert ("--worklist-exit WORKLIST_EXIT worklist's exit code (default 0); non-zero means its "
            "ranking is not shown") in " ".join(capsys.readouterr().out.split())


# --- a ranking read off a shallow clone -----------------------------------------

SHALLOW_LINE = ("warning: churn counts read only the commits this clone holds; this shallow "
                "clone does not hold every commit: set fetch-depth: 0 on the checkout or run "
                "git fetch --unshallow")


@pytest.mark.parametrize("payload, said", [
    ({"shallow": True}, True),
    ({"shallow": False}, False),
])
def test_the_table_repeats_the_shallow_clone_line_above_the_ranking(payload, said):
    """`risk` is ccn times churn, and a depth-1 checkout counts one commit per
    file: the ranking inverts and the job log is the only place worklist said
    so."""
    text = _builder().body(_read("coverage", None), _read("verify", None),
                           _read("worklist", {**_worklist(), **payload}), [], 5)

    assert text.count(SHALLOW_LINE) == (1 if said else 0), text
    if said:
        assert text.index(SHALLOW_LINE) < text.index("| File | Function |"), text


def test_the_comment_line_is_the_one_worklist_prints():
    from crapkit.gitio import shallow_warning

    assert SHALLOW_LINE == shallow_warning("churn counts")


# --- the pin the README hands the consumer ------------------------------------

_USES_PIN = re.compile(r"JeanFrancoisGagne/crapkit@v([0-9]+[.][0-9]+[.][0-9]+)")


def test_the_readme_pins_uses_to_the_release_it_documents():
    """`uses:` resolves action.yml at the tag it names, so a README that kept an
    older pin hands every new consumer an older action. The 0.4.9 and 0.4.10
    READMEs both said `@v0.4.8`: the release bump touched `crapkit X.Y.Z` and
    `rev: vX.Y.Z` and nothing else, and no test read the third pin."""
    from crapkit import __version__

    pins = set(_USES_PIN.findall((ROOT / "README.md").read_text(encoding="utf-8")))

    assert pins, "the README no longer shows a uses: pin"
    assert pins == {__version__}, f"README pins {sorted(pins)}, this release is {__version__}"


def _run_post_step(tmp_path, head_repo: str, gh_exit: int, pr: str = "7"):
    """The post step under bash, with a `gh` on PATH that appends its arguments
    to gh-calls.txt, prints an error and exits `gh_exit`, the way a bad token or
    a missing permission answers."""
    state = tmp_path / "state"
    state.mkdir(parents=True)
    (state / "crapkit-comment.json").write_text("{}", encoding="utf-8")
    shim = tmp_path / "bin"
    shim.mkdir()
    calls = (tmp_path / "gh-calls.txt").as_posix()
    (shim / "gh").write_text(f"#!/bin/sh\necho \"$*\" >> '{calls}'\n"
                             f"echo 'gh: Bad credentials (HTTP 401)' >&2\nexit {gh_exit}\n",
                             encoding="utf-8", newline="\n")
    (shim / "gh").chmod(0o755)
    script = tmp_path / "post-step.sh"
    script.write_text(_step_named("post the comment")["run"], encoding="utf-8", newline="\n")
    env = {**os.environ, "PATH": f"{shim}{os.pathsep}{os.environ['PATH']}",
           "CRAPKIT_STATE": state.as_posix(), "GH_TOKEN": "x", "PR": pr,
           "REPO": "owner/repo", "HEAD_REPO": head_repo}
    return subprocess.run([_bash(), "--noprofile", "--norc", "-eo", "pipefail", script.as_posix()],
                          env=env, capture_output=True, text=True)


def test_a_failed_post_blames_the_fork_token_only_on_a_fork(tmp_path):
    """Every nonzero gh exit read `a fork pull request's token cannot write
    comments`: bad credentials, a missing gh and a same-repo job without
    pull-requests: write were all told they came from a fork."""
    fork = _run_post_step(tmp_path / "fork", "someone/repo", 1)
    same = _run_post_step(tmp_path / "same", "owner/repo", 1)

    assert "a fork pull request's token cannot write comments" in fork.stdout, fork.stdout
    assert "fork" not in same.stdout, same.stdout
    assert "posting the crapkit comment exited 1: gh's own error is above" in same.stdout, \
        same.stdout


def test_a_pull_request_whose_fork_was_deleted_blames_the_fork_token(tmp_path):
    """GitHub sends `head.repo: null` once the fork is deleted, and the
    expression renders it as "". Only a fork pull request runs with that
    read-only token, so the fork line is the right one."""
    result = _run_post_step(tmp_path, "", 1)

    assert "posting the crapkit comment exited 1: a fork pull request's token cannot write comments" \
        in result.stdout, result.stdout
    assert result.returncode == 0, result.stderr
    calls = (tmp_path / "gh-calls.txt").read_text(encoding="utf-8").splitlines()
    assert [("--paginate" in call, "--method POST" in call) for call in calls] == \
        [(True, False), (True, False), (False, True)], calls


def test_a_push_event_calls_no_gh_and_says_why(tmp_path):
    """A push event carries no pull_request, so PR renders as "", and a
    lookup under `issues//comments` would only put a 404 in the log."""
    result = _run_post_step(tmp_path, "", 0, pr="")

    assert result.stdout.strip() == "no pull request on this event: the comment above was not posted"
    assert result.returncode == 0, result.stderr
    assert not (tmp_path / "gh-calls.txt").exists()


def test_the_post_step_reads_the_head_repository_off_the_event():
    env = _step_named("post the comment")["env"]

    assert env["HEAD_REPO"] == "${{ github.event.pull_request.head.repo.full_name }}"


# --- the lookup, run under gh's own jq ----------------------------------------

_MARK = "<!-- crapkit-action -->\n## crapkit\nthe previous push"


def _c(ident: int, body="looks good") -> dict:
    return {"id": ident, "user": {"login": "reviewer"}, "body": body}


_MARKED = _c(2, _MARK)
_POST_FRESH = ["POST /repos/owner/repo/issues/7/comments"]


def _edit(ident: int) -> list:
    return [f"PATCH /repos/owner/repo/issues/comments/{ident}"]


_EDIT_IN_PLACE = _edit(2)


class _FailsOnce(NamedTuple):
    """A page that answers `status` to its first request and `comments` to
    every request after it: a transient 502 or rate limit."""
    status: int
    comments: list


class _CommentsApi(BaseHTTPRequestHandler):
    """The two endpoints the post step calls: the pull request's comment list,
    served one page per request from `server.pages` after `server.delay`
    seconds, and the writes, recorded in `server.writes` as `METHOD path`. A
    page is a list of comments, the HTTP status it fails with every time, or a
    `_FailsOnce`. Each GET's page number goes to `server.gets`, so the page-1
    count is the number of times the step listed the thread."""

    def do_GET(self):
        threading.Event().wait(self.server.delay)
        url = urlsplit(self.path)
        page = int(parse_qs(url.query).get("page", ["1"])[0])
        self.server.gets.append(page)
        answer = self.server.pages[page - 1]
        if isinstance(answer, _FailsOnce):
            answer = answer.status if self.server.gets.count(page) == 1 else answer.comments
        if isinstance(answer, int):
            self._answer(answer, {"message": f"fake {answer}", "documentation_url": "https://docs.github.com/rest"})
            return
        self._answer(200, answer, self._next(url.path, page))

    def _next(self, path: str, page: int) -> dict:
        if page >= len(self.server.pages):
            return {}
        return {"Link": f'<http://api.github.localhost{path}?page={page + 1}>; rel="next"'}

    def do_PATCH(self):
        self._write(200)

    def do_POST(self):
        self._write(201)

    def _write(self, status: int):
        sent = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        if len(sent.get("body", "")) > 65536:
            self._answer(422, {"message": "Validation Failed", "errors": [{"code": "too_long"}]})
            return
        self.server.writes.append(f"{self.command} {urlsplit(self.path).path}")
        self._answer(status, {"id": 99})

    def _answer(self, status: int, payload, headers=None):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def _env_routing_gh_to(port: int) -> dict:
    """gh sends a `github.localhost` host's calls over plain http, so
    HTTP_PROXY routes them to the local API. Every other proxy variable goes:
    a `no_proxy=localhost` on the machine would send them past it."""
    env = {key: value for key, value in os.environ.items() if not key.lower().endswith("_proxy")}
    env.update(HTTP_PROXY=f"http://127.0.0.1:{port}", GH_HOST="github.localhost", GH_TOKEN="x")
    return env


def _comments_api(pages: list, delay: float, gets) -> ThreadingHTTPServer:
    """A _CommentsApi serving `pages` on a free local port, running. Its GETs
    go to `gets` when the caller hands a list over."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _CommentsApi)
    server.pages, server.writes, server.delay = pages, [], delay
    server.gets = [] if gets is None else gets
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def _post_under_real_gh(tmp_path, comments: list, *, pages=None, delay: float = 0.0, request=None,
                        gets=None) -> tuple:
    """The post step under bash with the `gh` on PATH, whose built-in jq runs the
    lookup, against a local API that lists `comments` on pull request 7 (or
    serves `pages` one per request, the way GitHub pages a long thread), and
    refuses a body over 65,536 characters with a 422 as GitHub does. The step
    sends `request`, or a marker-only body. Returns the step's result and the
    writes the API accepted; `gets`, when given, receives each GET's page."""
    if shutil.which("gh") is None:
        pytest.skip("needs gh on PATH, which the ubuntu-latest and windows-latest runners carry")
    state = tmp_path / "state"
    state.mkdir()
    sent = request.read_text(encoding="utf-8") if request else '{"body": "<!-- crapkit-action -->"}'
    (state / "crapkit-comment.json").write_text(sent, encoding="utf-8")
    script = tmp_path / "post-step.sh"
    script.write_text(_step_named("post the comment")["run"], encoding="utf-8", newline="\n")
    server = _comments_api(pages or [comments], delay, gets)
    env = {**_env_routing_gh_to(server.server_address[1]), "GH_CONFIG_DIR": str(tmp_path / "gh"),
           "CRAPKIT_STATE": state.as_posix(), "PR": "7", "REPO": "owner/repo", "HEAD_REPO": "owner/repo"}
    try:
        result = subprocess.run([_bash(), "--noprofile", "--norc", "-eo", "pipefail", script.as_posix()],
                                env=env, capture_output=True, text=True, encoding="utf-8",
                                errors="replace", timeout=HANG_SECONDS)
    finally:
        server.shutdown()
        server.server_close()
    return result, server.writes


def test_the_lookup_edits_the_marked_comment_in_place(tmp_path):
    result, writes = _post_under_real_gh(tmp_path, [{"id": 1, "body": "looks good"}, _MARKED])

    assert writes == _EDIT_IN_PLACE, result.stdout + result.stderr


@pytest.mark.parametrize("comments", [
    [{"id": 1, "body": None}, _MARKED],
    [{"id": 1}, _MARKED],
    [_MARKED, {"id": 3, "body": None}],
], ids=["null-body-before", "no-body-key", "null-body-after"])
def test_a_comment_with_no_body_does_not_hide_the_marked_one(tmp_path, comments):
    """The API schema does not require an issue comment's `body`. `contains` on
    null is an error in gh's jq as in jq 1.7, so one such comment anywhere in the
    list made gh exit 1, the lookup came back empty, and the step posted a second
    crapkit comment instead of editing the first."""
    result, writes = _post_under_real_gh(tmp_path, comments)

    assert writes == _EDIT_IN_PLACE, result.stdout + result.stderr


# Every shape a comment thread takes, one page per list: the body's state, the
# list's state, where the marked comment sits and which page fails. The write
# is the contract: PATCH the comment the marker opens, POST when there is none,
# and never a URL built from anything but a comment id. A listing that fails
# before it reaches the marked comment is _LISTING_FAILS below.
_THREADS = {
    "body-number": ([[_c(1, 5), _MARKED]], _EDIT_IN_PLACE),
    "body-empty-string": ([[_c(1, ""), _MARKED]], _EDIT_IN_PLACE),
    "body-non-ascii": ([[_c(1, "café 世界 \U0001f600"), _MARKED]], _EDIT_IN_PLACE),
    "body-300-kB": ([[_c(1, "x" * 300_000), _MARKED]], _EDIT_IN_PLACE),
    "no-comment": ([[]], _POST_FRESH),
    "one-item-the-marked-one": ([[_MARKED]], _EDIT_IN_PLACE),
    "one-item-another-comment": ([[_c(1)]], _POST_FRESH),
    "no-marker-on-the-page": ([[_c(1), _c(3)]], _POST_FRESH),
    "marker-on-page-2": ([[_c(1), _c(3)], [_c(4), _c(5, _MARK)]], _edit(5)),
    "marker-on-page-3-of-3": ([[_c(1)], [_c(3)], [_c(9, _MARK)]], _edit(9)),
    "null-body-on-page-1-marker-on-page-2": ([[_c(1, None), _c(3)], [_c(5, _MARK)]], _edit(5)),
    "absent-body-on-page-1-marker-on-page-2": ([[{"id": 1}, _c(3)], [_c(5, _MARK)]], _edit(5)),
    "marker-on-page-1-null-body-on-page-2": ([[_MARKED, _c(3)], [_c(4, None)]], _EDIT_IN_PLACE),
    "a-quote-of-the-marker-before-the-marked-comment": ([[_c(1, "> " + _MARK + "\nwhy red?"), _MARKED]],
                                                        _EDIT_IN_PLACE),
    "marker-on-page-1-and-page-2-fails": ([[_MARKED], 502], _EDIT_IN_PLACE),
}

# A listing that fails before it reaches the marked comment, one page per list,
# the failing page as a _FailsOnce, and the write the step owes once a second
# listing gets through.
_LISTING_FAILS = {
    "page-1-fails-502": ([_FailsOnce(502, [_c(1)]), [_MARKED]], _EDIT_IN_PLACE),
    "page-1-rate-limited-403": ([_FailsOnce(403, [_c(1)]), [_MARKED]], _EDIT_IN_PLACE),
    "the-only-page-403": ([_FailsOnce(403, [])], _POST_FRESH),
    "marker-on-page-2-and-page-2-fails": ([[_c(1)], _FailsOnce(502, [_c(5, _MARK)])], _edit(5)),
    "page-2-fails-marker-on-page-3": ([[_c(1)], _FailsOnce(502, [_c(3)]), [_c(30, _MARK)]], _edit(30)),
}


def _failing_every_time(pages: list) -> list:
    return [page.status if isinstance(page, _FailsOnce) else page for page in pages]


@pytest.mark.parametrize("name", list(_THREADS))
def test_every_thread_shape_gets_one_write_to_the_right_place(tmp_path, name):
    """gh's jq errors on a string operation over a body that is not a string,
    and on an error page gh prints GitHub's JSON on stdout and exits 1: the step
    took that JSON as the comment id and PATCHed
    `issues/comments/{"message": ...}`. A lookup that failed before it saw the
    marked comment posts a fresh one, which is what its log line says."""
    pages, expected = _THREADS[name]

    result, writes = _post_under_real_gh(tmp_path, [], pages=pages)

    assert writes == expected, result.stdout + result.stderr


@pytest.mark.parametrize("name", [name for name, (_, writes) in _THREADS.items() if writes != _POST_FRESH])
def test_the_log_never_says_posting_a_fresh_one_before_an_edit(tmp_path, name):
    """A lookup that found the comment and then failed on a later page said
    `posting a fresh one` and PATCHed: the log contradicted the write."""
    pages, _ = _THREADS[name]

    result, _ = _post_under_real_gh(tmp_path, [], pages=pages)

    assert "posting a fresh one" not in result.stdout, result.stdout


@pytest.mark.parametrize("name", list(_LISTING_FAILS))
def test_a_listing_that_fails_once_is_listed_again_before_anything_is_posted(tmp_path, name):
    """A lookup that failed before it saw the marked comment posted a fresh one
    at once, so one transient 502 left the pull request with two crapkit
    comments. The step now lists the thread a second time and edits the
    comment that listing finds."""
    pages, expected = _LISTING_FAILS[name]
    gets = []

    result, writes = _post_under_real_gh(tmp_path, [], pages=pages, gets=gets)

    assert (gets.count(1), writes) == (2, expected), result.stdout + result.stderr
    assert "failed twice" not in result.stdout, result.stdout


@pytest.mark.parametrize("name", list(_LISTING_FAILS))
def test_a_listing_that_fails_twice_posts_a_fresh_comment_and_says_so(tmp_path, name):
    """A lasting error still puts this push's verdict on the pull request: a
    stale verdict misleads a reviewer more than a second comment does."""
    gets = []

    result, writes = _post_under_real_gh(tmp_path, [], pages=_failing_every_time(_LISTING_FAILS[name][0]),
                                         gets=gets)

    assert (gets.count(1), writes) == (2, _POST_FRESH), result.stdout + result.stderr
    assert "listing the comments failed twice before it found a crapkit comment" in result.stdout, \
        result.stdout


def test_the_readme_says_the_step_lists_once_more_before_it_posts_fresh():
    section = " ".join(_readme_section().split())

    assert "When it found none, it lists the comments once more before it posts fresh" in section
    assert "the job log says the listing failed twice" in section


def test_a_listing_that_fails_after_the_marked_comment_edits_it_without_listing_again(tmp_path):
    gets = []

    result, writes = _post_under_real_gh(tmp_path, [], pages=_THREADS["marker-on-page-1-and-page-2-fails"][0],
                                         gets=gets)

    assert (gets.count(1), writes) == (1, _EDIT_IN_PLACE), result.stdout + result.stderr
    assert "after it found comment 2: editing that one" in result.stdout, result.stdout


def test_marked_comments_on_two_pages_edit_the_first_and_log_no_failure(tmp_path):
    """The reported bug left threads with a crapkit comment on two pages. `head
    -n 1` closed the pipe after the first id, gh died writing the second (SIGPIPE
    on Linux, a closed pipe on Windows), and the log said the lookup exited 141
    and a fresh comment was coming before the step PATCHed. Each page answers
    after a quarter second, the latency that made it fail every time."""
    result, writes = _post_under_real_gh(tmp_path, [], pages=[[_MARKED], [_c(7, _MARK)]], delay=0.25)

    assert writes == _EDIT_IN_PLACE, result.stdout + result.stderr
    assert "looking the existing comment up exited" not in result.stdout, result.stdout


def _lookup_filter() -> str:
    """The --jq program the post step hands gh, as the step spells it."""
    found = re.search(r"--jq '([^']+)'", _step_named("post the comment")["run"])
    assert found, "the post step no longer passes gh a --jq filter"
    return found.group(1)


_ENGINE_PAGES = {
    "body-null": ([{"id": 1, "body": None}, _MARKED], "2"),
    "body-absent": ([{"id": 1}, _MARKED], "2"),
    "body-number": ([{"id": 1, "body": 5}, _MARKED], "2"),
    "body-empty": ([{"id": 1, "body": ""}, _MARKED], "2"),
    "list-empty": ([], ""),
    "quoted-marker": ([{"id": 1, "body": "> " + _MARK}], ""),
}


@pytest.mark.parametrize("engine", ["jq", "gojq", "jq-1.6"])
@pytest.mark.parametrize("page", list(_ENGINE_PAGES))
def test_the_lookup_filter_holds_under_every_jq_engine(engine, page):
    """gh runs the filter in its built-in gojq; jq 1.6 and 1.7.1 fail `contains`
    on null the same way, so the filter is held to all three. Each engine runs
    where it is on PATH: jq 1.7.1 on every CI runner image, and gojq and jq 1.6
    on the Linux jobs, whose ci.yml step puts both there."""
    binary = shutil.which(engine)
    if binary is None:
        pytest.skip(f"needs {engine} on PATH; every Linux CI job carries all three engines")
    comments, expected = _ENGINE_PAGES[page]

    done = subprocess.run([binary, "-r", _lookup_filter()], input=json.dumps(comments),
                          capture_output=True, text=True, timeout=HANG_SECONDS)

    assert (done.returncode, done.stdout.strip()) == (0, expected), done.stderr


# --- the changed files, named, and a base diff that failed --------------------
#
# The comment said "1 changed file" and named none, and a base diff git refused
# (a depth-1 checkout lacks the base commit) left an empty list that read as
# "the pull request changed nothing", logged as "0 changed file(s)".

@pytest.mark.parametrize("paths, named", [
    (["src/app.ts"], "1 changed file (`src/app.ts`)"),
    (["a.py", "b.py", "c.py", "d.py", "e.py"],
     "5 changed files (`a.py`, `b.py`, `c.py` and 2 more)"),
])
def test_the_verdict_names_up_to_three_of_the_changed_files_verify_listed(paths, named):
    verify = {**_passing_verify(), "changed_files": len(paths), "changed_paths": paths}

    line = _builder().verdict_line(verify, 0)

    assert f"against baseline 3, {named}." in line, line


def test_the_counts_line_of_a_failure_names_the_changed_files_too():
    verify = _failing_verify(gate_violations=[_violation()], changed_paths=["app/calc.py"])

    lines = _builder().verdict_line(verify, 6).splitlines()

    assert lines[-1].startswith("Run 3 against baseline 1, 1 changed file (`app/calc.py`): "), lines


def test_a_verify_payload_without_changed_paths_renders_the_count_alone():
    """Empty `changed_paths` renders the count alone; missing `changed_paths` refuses."""
    line = _builder().verdict_line({**_passing_verify(), "changed_files": 1, "changed_paths": []}, 0)

    assert line.endswith("1 changed file."), line
    missing = {**_passing_verify(), "changed_files": 1}
    del missing["changed_paths"]
    refused = _builder().verdict_line(missing, 0)
    assert "changed_paths" in refused and "verify --json" in refused, refused


def test_a_path_with_a_backtick_or_a_line_break_stays_inside_its_code_span():
    verify = {**_passing_verify(), "changed_files": 1, "changed_paths": ["a`b\nc.py"]}

    line = _builder().verdict_line(verify, 0)

    assert r"(`a\u0060b\nc.py`)" in line and "\n" not in line, line


_GIT_ERROR = "fatal: Invalid symmetric difference expression 1234abc...HEAD"


def test_a_failed_base_diff_says_why_the_whole_repository_is_ranked():
    text = _builder().body(_read("coverage", None), _read("verify", _passing_verify()),
                           _read("worklist", _worklist()), [], 5, changed_error=_GIT_ERROR + "\n")
    lines = text.splitlines()
    heading = lines.index("### Worklist: the whole repository, top 2")

    assert lines[heading + 2] == (
        f"The base diff failed (`{_GIT_ERROR}`), so the rows rank the whole repository, not "
        "this pull request's files. A shallow clone lacks the base commit: `fetch-depth: 0` "
        "on `actions/checkout` brings it."), text


def test_a_base_diff_that_ran_adds_no_note():
    text = _builder().body(_read("coverage", None), _read("verify", _passing_verify()),
                           _read("worklist", _worklist()), ["calc/report.py"], 5)

    assert "The base diff failed" not in text


def test_main_reads_the_error_the_changed_files_step_wrote(tmp_path):
    error = tmp_path / "changed.error"
    error.write_text(_GIT_ERROR + "\n", encoding="utf-8")
    empty = tmp_path / "changed.txt"
    empty.write_bytes(b"")

    _builder().main(["--changed-z", str(empty), "--changed-error", str(error),
                     "--out", str(tmp_path / "c.md")])

    assert f"The base diff failed (`{_GIT_ERROR}`)" in (tmp_path / "c.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("contents", [None, ""])
def test_no_error_file_or_an_empty_one_adds_no_note(tmp_path, contents):
    """The step empties the file when git answered; a render from saved payloads
    passes no flag at all."""
    argv = ["--out", str(tmp_path / "c.md")]
    if contents is not None:
        (tmp_path / "e").write_text(contents, encoding="utf-8")
        argv += ["--changed-error", str(tmp_path / "e")]

    _builder().main(argv)

    assert "The base diff failed" not in (tmp_path / "c.md").read_text(encoding="utf-8")


def test_the_comment_step_hands_the_builder_the_base_diffs_error():
    body = _step_named("build the comment")["run"]
    line = next(ln for ln in _logical_lines(body) if "comment.py" in ln)

    assert '--changed-error "$CRAPKIT_STATE/crapkit-changed.error"' in line


# The changed-files step logged its count with a bash counter that copied the
# first-three rule. It now asks the builder, which runs under the same python.

@pytest.mark.parametrize("paths, logged", [
    ([], "0 changed file(s)"),
    (["src/app.ts"], "1 changed file(s): src/app.ts"),
    (["a.py", "b.py", "c.py"], "3 changed file(s): a.py, b.py, c.py"),
    (["a.py", "b.py", "c.py", "d.py", "e.py"], "5 changed file(s): a.py, b.py, c.py and 2 more"),
])
def test_the_changed_line_mode_prints_the_step_log_and_writes_nothing(tmp_path, capsys, paths, logged):
    listed = tmp_path / "changed.txt"
    listed.write_bytes("".join(f"{path}\0" for path in paths).encode("utf-8"))

    assert _builder().main(["--changed-z", str(listed), "--changed-line"]) == 0

    assert capsys.readouterr().out == logged + "\n"
    assert [path.name for path in tmp_path.iterdir()] == ["changed.txt"]


def test_a_render_without_out_is_refused(capsys):
    with pytest.raises(SystemExit) as refused:
        _builder().main([])

    assert refused.value.code == 2
    assert "--out is required to render the comment" in capsys.readouterr().err


def test_the_changed_files_step_logs_the_builders_line():
    body = _step_named("the changed files")["run"]
    line = next(ln for ln in _logical_lines(body) if "comment.py" in ln)

    assert line.strip() == ('python "$GITHUB_ACTION_PATH/tools/action/comment.py" '
                            '--changed-z "$changed" --changed-line')


# --- crossings: the generic bullet builder ------------------------------------------------

def _crossing_item(n: int = 0) -> dict:
    return {"kind": "crossing", "fails": True, "exit_code": 7, "overridable": True, "dirty": False,
            "rule": "ceiling crossings", "path": "pkg/core.py", "long_name": f"band{n}( x )",
            "key_name": f"band{n}( x )", "start": 3 + n, "baseline_crap": 4.0, "crap": 13.2593,
            "ccn": 4, "cov": 0.25, "tests_dropped": 3}


def _crossing_verify(*items: dict) -> dict:
    return {"ok": False, "run_id": 3, "baseline_run": 1, "baseline_commit": "a" * 40,
            "changed_files": 1, "changed_paths": ["tests/test_core.py"], "findings": list(items),
            "counts": {"diff_uncovered_count": 0, "diff_uncovered_max": None},
            "lanes_without_results": [], "lanes_without_baseline_results": []}


def test_a_crossing_only_exit_7_reads_ceiling_crossings_with_one_generic_bullet():
    lines = _builder().verdict_line(_crossing_verify(_crossing_item()), 7).splitlines()

    assert lines[0] == "**verify failed, exit 7: ceiling crossings.**"
    assert [line for line in lines if line.startswith("- ")] == [
        "- ceiling crossings: `pkg/core.py` `band0( x )`: key_name `band0( x )`, start 3, "
        "baseline_crap 4.0, crap 13.2593, ccn 4, cov 0.25, tests_dropped 3"]


def test_a_ratchet_regression_beside_a_crossing_still_names_the_regression():
    regression = {"kind": "ratchet_regression", "fails": True, "exit_code": 7, "overridable": False,
                  "dirty": False, "rule": "ratchet regressions", "path": "lib/m.py",
                  "long_name": "g( y )", "recorded": 4.0, "fresh_crap": 9.0, "carried_from": None}

    line = _builder().verdict_line(_crossing_verify(regression, _crossing_item()), 7)

    assert line.startswith("**verify failed, exit 7: ratchet regressions.**")
    assert "- ceiling crossings: `pkg/core.py` `band0( x )`" in line


def test_25_crossings_show_20_bullets_and_the_rest_counted():
    lines = _builder().verdict_line(_crossing_verify(*map(_crossing_item, range(25))), 7).splitlines()
    bullets = [line for line in lines if line.startswith("- ")]

    assert len(bullets) == 21 and bullets[-1] == "- and 5 more ceiling crossings"
    assert bullets[19].startswith("- ceiling crossings: `pkg/core.py` `band19( x )`")


def test_a_generic_bullet_quotes_text_and_places_a_line_or_a_bare_file():
    builder = _builder()
    odd = {"kind": "later", "rule": "later | rule", "path": "a`b.py", "line": 9, "why": "x|y"}

    assert builder._generic_bullet(odd) == r"- later \| rule: `a\u0060b.py:9`: why `x\|y`"
    assert builder._generic_bullet({"kind": "later", "rule": "r", "path": "a.py"}) == "- r: `a.py`"


def test_crossing_functions_sort_first_in_the_table():
    worklist = {"active": [{"path": "pkg/core.py", "function": "other( )", "start": 1},
                           {"path": "pkg/core.py", "function": "band0( x )", "start": 3}]}
    named = _builder().named_by_findings(_crossing_verify(_crossing_item()))

    picked = _builder().rows(worklist, ["pkg/core.py"], 2, named)

    assert [row["function"] for row in picked] == ["band0( x )", "other( )"]


# --- changed functions: report-only items through the generic builder ---------------------

def _changed_item(n: int = 0, baseline: float | None = 3.0, status: str = "worse") -> dict:
    return {"baseline_crap": baseline, "dirty": False, "exit_code": None, "fails": False,
            "fresh_crap": 5.8, "key_name": f"route{n}( a )", "kind": "changed_function",
            "long_name": f"route{n}( a )", "overridable": False, "path": "app/calc.py",
            "rule": "changed functions", "start": 40 + n, "status": status}


def _passed(*items: dict) -> dict:
    return {**_crossing_verify(*items), "ok": True}


def test_a_passing_verify_lists_each_changed_function_under_its_line():
    lines = _builder().verdict_line(_passed(_changed_item(), _changed_item(1, None, "new")), 0)

    assert lines.splitlines() == [
        "**verify passed.** Run 3 against baseline 1, 1 changed file (`tests/test_core.py`).", "",
        "- changed functions: `app/calc.py` `route0( a )`: baseline_crap 3.0, fresh_crap 5.8, "
        "key_name `route0( a )`, start 40, status `worse`",
        "- changed functions: `app/calc.py` `route1( a )`: baseline_crap null, fresh_crap 5.8, "
        "key_name `route1( a )`, start 41, status `new`"]


def test_a_failing_verify_lists_its_changed_functions_after_every_failing_bullet():
    lines = _builder().verdict_line(_crossing_verify(_crossing_item(), _changed_item()), 7).splitlines()
    bullets = [line for line in lines if line.startswith("- ")]

    assert [bullet.split(":", 1)[0] for bullet in bullets] == ["- ceiling crossings", "- changed functions"]
    assert lines[-1].startswith("Run 3 against baseline 1")


def test_60_changed_functions_show_20_bullets_and_the_rest_counted():
    lines = _builder().verdict_line(_passed(*map(_changed_item, range(60))), 0).splitlines()
    bullets = [line for line in lines if line.startswith("- ")]

    assert len(bullets) == 21 and bullets[-1] == "- and 40 more changed functions"


def test_a_report_only_item_never_turns_a_failure_into_its_rule_phrase():
    lines = _builder().verdict_line(_crossing_verify(_changed_item(), _crossing_item()), 7)

    assert lines.startswith("**verify failed, exit 7: ceiling crossings.**")


def test_no_function_in_the_builder_names_the_changed_function_kind():
    assert "changed_function" not in (ROOT / "tools" / "action" / "comment.py").read_text(encoding="utf-8")


# --- added marks: row label and generic bullets -------------------------------------------

def _added_mark_item(path: str = "calc/new.py", name: str = "fresh( a , b )",
                     key_name: str | None = None, mark: float = 72.0,
                     held: bool = False, reason: str | None = None) -> dict:
    return {"dirty": False, "exit_code": None, "fails": False, "held_at_baseline": held,
            "key_name": key_name or name, "kind": "added_mark", "long_name": name, "mark": mark,
            "overridable": False, "path": path, "reason": reason,
            "rule": "marks added on this branch"}


def test_comment_labels_added_mark_row_marked_on_this_branch_and_legacy_accepted_debt():
    """On a synthetic payload: the added mark's row reads `(marked on this branch)`,
    a legacy marked row reads `(accepted debt)`, and each added mark gets one bullet
    from the generic builder."""
    from crapkit.payload import Outcome

    coverage = Outcome("payload", False, 0, {"functions": 2, "files": 2, "over_target": 2,
                                             "ceilings": {"default": 6}, "crap_load": 144.0,
                                             "grade": "F", "empty_scopes": {}, "lane_failures": {}}, None)
    verify = Outcome("payload", False, 0, _passed(_added_mark_item()), None)
    worklist = Outcome("payload", False, 0, {"active": [
        {"path": "calc/new.py", "start": 1, "function": "fresh( a , b )", "handle": "fresh",
         "ccn": 8, "cov": None, "crap": None, "risk": 8.0, "remedy": "decompose", "ratchet_mark": 72.0},
        {"path": "calc/old.py", "start": 1, "function": "legacy( x )", "handle": "legacy",
         "ccn": 8, "cov": None, "crap": None, "risk": 8.0, "remedy": "decompose", "ratchet_mark": 72.0},
    ], "shallow": False}, None)

    rendered = _builder().body(coverage, verify, worklist, ["calc/new.py", "calc/old.py"], 5)

    assert ("- marks added on this branch: `calc/new.py` `fresh( a , b )`: "
            "held_at_baseline false, key_name `fresh( a , b )`, mark 72.0, reason null") in rendered
    assert "| `fresh( a , b )` | 8 | - | - | 8.0 | decompose (marked on this branch) |" in rendered
    assert "| `legacy( x )` | 8 | - | - | 8.0 | decompose (accepted debt) |" in rendered


def test_comment_labels_only_the_added_twin_marked_on_this_branch():
    """When twin #1 is legacy debt and twin #2 is added on this branch, only twin #2
    gets `(marked on this branch)` and twin #1 keeps `(accepted debt)`."""
    from crapkit.payload import Outcome

    coverage = Outcome("payload", False, 0, {"functions": 2, "files": 1, "over_target": 2,
                                             "ceilings": {"default": 6}, "crap_load": 144.0,
                                             "grade": "F", "empty_scopes": {}, "lane_failures": {}}, None)
    verify = Outcome("payload", False, 0, _passed(_added_mark_item("calc/t.py", "dup( x )", "dup( x )#2")),
                     None)
    worklist = Outcome("payload", False, 0, {"active": [
        {"path": "calc/t.py", "start": 1, "function": "dup( x )", "handle": "dup",
         "ccn": 8, "cov": None, "crap": None, "risk": 8.0, "remedy": "decompose", "ratchet_mark": 72.0},
        {"path": "calc/t.py", "start": 20, "function": "dup( x )", "handle": "dup#2",
         "ccn": 8, "cov": None, "crap": None, "risk": 8.0, "remedy": "decompose", "ratchet_mark": 72.0},
    ], "shallow": False}, None)

    rendered = _builder().body(coverage, verify, worklist, ["calc/t.py"], 5)

    assert "| `calc/t.py:1` | `dup( x )` | 8 | - | - | 8.0 | decompose (accepted debt) |" in rendered
    assert "| `calc/t.py:20` | `dup( x )` | 8 | - | - | 8.0 | decompose (marked on this branch) |" in rendered


def test_comment_generic_bullet_quotes_added_mark_reason_through_cell_text():
    """The generic builder quotes `reason` on an `added_mark` item through
    `_cell_text` (escaping pipes and backticks) with no per-kind branch."""
    lines = _builder().verdict_line(
        _passed(_added_mark_item(reason="spike | `hot` path, split in #12")), 0
    )
    assert (
        "- marks added on this branch: `calc/new.py` `fresh( a , b )`: "
        "held_at_baseline false, key_name `fresh( a , b )`, mark 72.0, "
        "reason `spike \\| \\u0060hot\\u0060 path, split in #12`"
    ) in lines


# --- cov and crap columns in the comment's worklist table -----------------------------

def test_the_worklist_table_shows_cov_and_crap_columns_and_dashes_for_null():
    """The table carries ccn, cov, crap, risk and remedy, and a row with null
    or missing cov and crap renders `-` in both cells."""
    rows = [
        {"path": "a.py", "start": 1, "function": "zero( x )", "handle": "zero", "ccn": 8, "cov": 0.0,
         "crap": 72.0, "risk": 4.0, "remedy": "decompose", "ratchet_mark": None},
        {"path": "a.py", "start": 20, "function": "full( x )", "handle": "full", "ccn": 1, "cov": 1.0,
         "crap": 1.0, "risk": 0.5, "remedy": "ok", "ratchet_mark": None},
        {"path": "a.py", "start": 30, "function": "part( x )", "handle": "part", "ccn": 8, "cov": 2 / 3,
         "crap": 10.3704, "risk": 4.0, "remedy": "decompose", "ratchet_mark": None},
        {"path": "a.py", "start": 50, "function": "huge( x )", "handle": "huge", "ccn": 32, "cov": 0.0,
         "crap": 1056.0, "risk": 16.0, "remedy": "decompose", "ratchet_mark": None},
        {"path": "a.py", "start": 90, "function": "unscored( x )", "handle": "unscored", "ccn": 7,
         "cov": None, "crap": None, "risk": 3.5, "remedy": None, "ratchet_mark": None},
    ]

    lines = _builder().table(rows).splitlines()

    assert lines == [
        "| File | Function | ccn | cov | crap | risk | remedy |",
        "|---|---|---:|---:|---:|---:|---|",
        "| `a.py:1` | `zero( x )` | 8 | 0% | 72.0 | 4.0 | decompose |",
        "| `a.py:20` | `full( x )` | 1 | 100% | 1.0 | 0.5 | ok |",
        "| `a.py:30` | `part( x )` | 8 | 67% | 10.4 | 4.0 | decompose |",
        "| `a.py:50` | `huge( x )` | 32 | 0% | 1056.0 | 16.0 | decompose |",
        "| `a.py:90` | `unscored( x )` | 7 | - | - | 3.5 | - |",
    ]


def test_displayed_cov_and_crap_match_worklist_json_and_worklist_text_and_null_dash(tmp_path):
    """Accuracy checks: displayed cov and crap match (1) worklist JSON rounded
    by _percent/_crap, (2) `crapkit worklist` plain text for the same rows at
    0%, 100%, a fraction, 1.0 and >1000, and (3) `-` for null on an inventory run."""
    repo = tmp_path / "repo"
    (repo / "app").mkdir(parents=True)
    (repo / "tests").mkdir()
    branches_32 = "".join(f"    if x == {i}:\n        return {i}\n" for i in range(1, 32))
    (repo / "app" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "app" / "calc.py").write_text(
        "def leaf(x):\n"
        "    return x + 1\n\n"
        "def half(a, b, c):\n"
        "    if a:\n"
        "        return 1\n"
        "    if b:\n"
        "        return 2\n"
        "    if c:\n"
        "        return 3\n"
        "    return 0\n\n"
        f"def giant(x):\n{branches_32}    return 0\n",
        encoding="utf-8",
        newline="\n",
    )
    (repo / "tests" / "test_calc.py").write_text(
        "from app.calc import half, leaf\n\n"
        "def test_leaf():\n    assert leaf(1) == 2\n\n"
        "def test_half():\n    assert half(True, False, False) == 1\n"
        "    assert half(False, False, False) == 0\n",
        encoding="utf-8",
        newline="\n",
    )
    (repo / "crapkit.toml").write_text(
        "[crapkit]\ntarget = 6\nworklist_floor = 1\n\n"
        "[[scope]]\nname = \"app\"\npaths = [\"app\"]\nlanguages = [\"python\"]\n\n"
        "[[lane]]\nname = \"py\"\n"
        f"command = \"{sys.executable.replace(chr(92), '/')} -m pytest -q --cov=app --cov-branch --cov-report=json:cov.json\"\n"
        "artifact = \"cov.json\"\nparser = \"coveragepy\"\nscopes = [\"app\"]\n"
        "container_ok = true\n",
        encoding="utf-8",
        newline="\n",
    )
    for args in (("init", "-q", "-b", "main"), ("add", "-A"), ("commit", "-qm", "init")):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.test", *args],
                       cwd=repo, check=True, capture_output=True, text=True)

    def run_cli(*args):
        return subprocess.run([sys.executable, "-m", "crapkit", *args],
                              cwd=repo, check=True, capture_output=True, text=True).stdout

    run_cli("coverage")
    wl_json = json.loads(run_cli("worklist", "--json"))
    wl_text = run_cli("worklist")
    wl_file = tmp_path / "worklist.json"
    wl_file.write_text(json.dumps(wl_json), encoding="utf-8")
    out = tmp_path / "comment.md"
    assert _builder().main(["--worklist", str(wl_file), "--worklist-exit", "0", "--top", "10",
                            "--out", str(out)]) == 0
    comment_lines = out.read_text(encoding="utf-8").splitlines()
    table_rows = {}
    for line in comment_lines:
        if line.startswith("| `app/calc.py:"):
            parts = [cell.strip() for cell in line.strip("|").split("|")]
            table_rows[parts[1].strip("`")] = {"cov": parts[3], "crap": parts[4]}
    text_rows = {}
    row_re = re.compile(r"crap\s+(\S+)\s+cov\s+(\S+)\s+\d+c/\d+a\s+app/calc\.py:\d+\s+(.+?)(?:\s{2}(?:ok|no-lane))?$")
    for line in wl_text.splitlines():
        m = row_re.search(line)
        if m:
            text_rows[m.group(3).strip()] = {"crap": m.group(1), "cov": m.group(2)}

    assert set(table_rows) == {"leaf( x )", "half( a , b , c )", "giant( x )"}
    for entry in wl_json["active"]:
        fn = entry["function"]
        assert table_rows[fn]["cov"] == _builder()._percent(entry["cov"])
        assert table_rows[fn]["crap"] == _builder()._crap(entry["crap"])
        assert table_rows[fn] == text_rows[fn]
    assert table_rows["leaf( x )"] == {"cov": "100%", "crap": "1.0"}
    assert table_rows["giant( x )"]["cov"] == "0%" and float(table_rows["giant( x )"]["crap"]) > 1000
    assert table_rows["half( a , b , c )"]["cov"] not in {"0%", "100%", "-"}

    # Inventory-only run: cov and crap are null in JSON and `-` in both worklist text and comment.
    shutil.rmtree(repo / ".crapkit")
    run_cli("inventory")
    inv_json = json.loads(run_cli("worklist", "--json"))
    inv_text = run_cli("worklist")
    inv_file = tmp_path / "inv_worklist.json"
    inv_file.write_text(json.dumps(inv_json), encoding="utf-8")
    inv_out = tmp_path / "inv_comment.md"
    assert _builder().main(["--worklist", str(inv_file), "--worklist-exit", "0", "--top", "10",
                            "--out", str(inv_out)]) == 0
    for line in inv_out.read_text(encoding="utf-8").splitlines():
        if line.startswith("| `app/calc.py:"):
            parts = [cell.strip() for cell in line.strip("|").split("|")]
            assert (parts[3], parts[4]) == ("-", "-")
    assert "crap       -  cov    -" in inv_text


def test_the_readme_fence_shows_every_kind_and_the_new_columns():
    """The recorded README example carries the 7-column header, a branch-added
    mark with its reason, a legacy mark, a crossing, changed functions and both
    suppression kinds (comment marker and settings edit)."""
    fence = _readme_section().split("```markdown\n", 1)[1].split("```", 1)[0]

    assert "| File | Function | ccn | cov | crap | risk | remedy |" in fence
    assert "(marked on this branch)" in fence
    assert "(accepted debt)" in fence
    assert "- marks added on this branch:" in fence and "reason `" in fence
    assert "- ceiling crossings:" in fence
    assert "- changed functions:" in fence
    assert "- coverage suppressions:" in fence
    assert "marker `" in fence and "setting `" in fence
    assert ":None" not in fence
    assert "| `app/tiers.py:4` | `score_tier( a , b , c , d )` |" in fence


def test_place_renders_bare_path_when_line_is_none():
    """Setting-edit suppressions carry line=None; _place renders `path`, never `path:None`."""
    item = {"kind": "suppression", "fails": False, "exit_code": None, "overridable": False,
            "dirty": False, "rule": "coverage suppressions", "path": "pyproject.toml",
            "line": None, "marker": "added",
            "setting": "pyproject.toml [tool.coverage.run] omit", "text": "app/generated.py"}

    bullet = _builder()._generic_bullet(item)

    assert bullet == (
        "- coverage suppressions: `pyproject.toml`: marker `added`, "
        "setting `pyproject.toml [tool.coverage.run] omit`, text `app/generated.py`"
    )
    assert ":None" not in bullet


def test_report_only_findings_do_not_crowd_failing_rows_out_of_capped_table():
    """Report-only changed_function and added_mark items (fails=False) are not
    returned by named_by_findings and never push failing gate_violation or
    crossing rows out of a capped worklist table."""
    gate = {"kind": "gate_violation", "fails": True, "exit_code": 6, "overridable": True,
            "dirty": False, "rule": "complexity gate", "path": "app/calc.py",
            "long_name": "bad_gate( x )", "start": 40, "ccn": 8, "cov": 0.0,
            "crap": 72.0, "remedy": "decompose"}
    verify = _crossing_verify(
        gate,
        _crossing_item(0),
        _changed_item(0),
        _changed_item(1),
        _added_mark_item("app/calc.py", "marked_fn( a )"),
    )
    worklist = {"active": [
        {"path": "app/calc.py", "start": 10, "function": "route0( a )", "risk": 9.0},
        {"path": "app/calc.py", "start": 20, "function": "route1( a )", "risk": 8.0},
        {"path": "app/calc.py", "start": 30, "function": "marked_fn( a )", "risk": 7.0},
        {"path": "app/calc.py", "start": 40, "function": "bad_gate( x )", "risk": 2.0},
        {"path": "pkg/core.py", "start": 3, "function": "band0( x )", "risk": 0.0},
    ]}

    named = _builder().named_by_findings(verify)
    picked = _builder().rows(worklist, ["app/calc.py", "pkg/core.py"], 2, named)

    assert named == {("app/calc.py", "bad_gate( x )"), ("pkg/core.py", "band0( x )")}
    assert [(row["path"], row["function"]) for row in picked] == [
        ("app/calc.py", "bad_gate( x )"),
        ("pkg/core.py", "band0( x )"),
    ]


def test_rows_keep_failing_findings_whose_file_is_outside_changed():
    """An untouched crossing or ratchet regression in a file outside the diff
    stays in the worklist table ahead of non-failing diff rows, while other
    untouched files stay excluded."""
    worklist = {"active": [
        {"path": "app/untouched.py", "start": 1, "function": "unrelated( )", "risk": 10.0},
        {"path": "app/calc.py", "start": 10, "function": "legacy( x )", "risk": 7.0},
        {"path": "app/calc.py", "start": 44, "function": "route( x )", "risk": 5.0},
        {"path": "app/tiers.py", "start": 4, "function": "score_tier( x )", "risk": 0.0},
    ]}
    named = {("app/calc.py", "route( x )"), ("app/tiers.py", "score_tier( x )")}

    picked = _builder().rows(worklist, ["app/calc.py"], 5, named)

    assert [(row["path"], row["function"]) for row in picked] == [
        ("app/calc.py", "route( x )"),
        ("app/tiers.py", "score_tier( x )"),
        ("app/calc.py", "legacy( x )"),
    ]


def test_rows_show_outside_diff_crossing_even_when_changed_files_have_no_rows():
    """A test-only PR that triggers an untouched crossing still lists the
    crossing function in the worklist table instead of returning empty."""
    worklist = {"active": [
        {"path": "app/tiers.py", "start": 4, "function": "score_tier( x )", "risk": 0.0},
        {"path": "app/other.py", "start": 1, "function": "other( x )", "risk": 9.0},
    ]}
    named = {("app/tiers.py", "score_tier( x )")}

    picked = _builder().rows(worklist, ["tests/test_tiers.py"], 5, named)

    assert [(row["path"], row["function"]) for row in picked] == [
        ("app/tiers.py", "score_tier( x )"),
    ]


@pytest.mark.parametrize("drop_key", [
    "functions", "files", "over_target", "crap_load", "grade", "ceilings", "empty_scopes", "lane_failures",
])
def test_coverage_missing_declared_field_prints_refusal_naming_field_and_payload(drop_key):
    sample = {
        "functions": 5, "files": 2, "over_target": 1, "crap_load": 12.5,
        "grade": "B", "ceilings": {"default": 6}, "empty_scopes": {}, "lane_failures": {},
    }
    del sample[drop_key]

    line = _builder().scored_line(sample)

    assert drop_key in line and "coverage --json" in line, line
    assert "0 function" not in line and "over the ceiling" not in line, line


@pytest.mark.parametrize("drop_key, expect_name", [
    ("ok", "ok"),
    ("run_id", "run_id"),
    ("baseline_run", "baseline_run"),
    ("changed_files", "changed_files"),
    ("changed_paths", "changed_paths"),
    ("findings", "findings"),
    ("counts", "counts"),
    ("lanes_without_results", "lanes_without_results"),
])
def test_verify_missing_declared_field_prints_refusal_naming_field_and_payload(drop_key, expect_name):
    sample = {
        "ok": False, "run_id": 3, "baseline_run": 1, "baseline_commit": "a" * 40,
        "changed_files": 1, "changed_paths": ["src/a.py"], "findings": [],
        "counts": {"diff_uncovered_count": 0, "diff_uncovered_max": None},
        "lanes_without_results": [], "lanes_without_baseline_results": [],
    }
    del sample[drop_key]

    line = _builder().verdict_line(sample, 6)

    assert expect_name in line and "verify --json" in line, line
    assert "0 gate violation" not in line and "0 uncovered" not in line and "?" not in line, line


def test_verify_missing_baseline_commit_prints_refusal_instead_of_question_mark():
    sample = {
        "ok": True, "run_id": 3, "baseline_run": None,
        "changed_files": 0, "changed_paths": [], "findings": [],
        "counts": {"diff_uncovered_count": 0, "diff_uncovered_max": None},
        "lanes_without_results": [], "lanes_without_baseline_results": [],
    }

    line = _builder().verdict_line(sample, 0)

    assert "baseline_commit" in line and "verify --json" in line, line
    assert "?" not in line, line


def _valid_coverage_outcome():
    return _read("coverage", {
        "functions": 2, "files": 1, "over_target": 1, "crap_load": 10.0,
        "grade": "B", "ceilings": {"default": 6}, "empty_scopes": {}, "lane_failures": {},
    })


def _valid_verify_payload(**overrides) -> dict:
    return {
        "ok": True, "run_id": 3, "baseline_run": 1, "baseline_commit": "a" * 40,
        "changed_files": 1, "changed_paths": ["calc/new.py"], "findings": [],
        "counts": {"diff_uncovered_count": 0, "diff_uncovered_max": None},
        "lanes_without_results": [], "lanes_without_baseline_results": [],
        **overrides,
    }


def _marked_worklist_outcome():
    return _read("worklist", {
        "active": [{
            "path": "calc/new.py", "start": 10, "function": "fresh( a , b )", "handle": "fresh",
            "ccn": 9, "cov": 0.0, "crap": 90.0, "risk": 2.0, "remedy": "decompose",
            "ratchet_mark": "10",
        }],
        "shallow": False,
    })


def test_body_refuses_added_mark_missing_key_name_instead_of_printing_passed_and_accepted_debt():
    """Swallowing _MissingField in _verify_sets printed verify passed and mislabeled the row."""
    verify = _read("verify", _valid_verify_payload(findings=[
        {"kind": "added_mark", "fails": False, "rule": "added mark", "path": "calc/new.py"},
    ]))

    text = _builder().body(_valid_coverage_outcome(), verify, _marked_worklist_outcome(),
                           ["calc/new.py"], 5)

    assert "findings[].key_name" in text and "verify --json" in text, text
    assert "**verify passed.**" not in text, text
    assert "accepted debt" not in text, text


def test_body_refuses_verify_missing_findings_even_when_base_reason_is_set():
    """With base_reason set, verdict_line skips findings, so body must still refuse missing findings."""
    payload = _valid_verify_payload()
    del payload["findings"]
    verify = _read("verify", payload)

    text = _builder().body(_valid_coverage_outcome(), verify, _marked_worklist_outcome(),
                           ["calc/new.py"], 5, base_reason="shallow clone")

    assert "findings" in text and "verify --json" in text, text
    assert "verify judged no changed function" not in text, text
    assert "accepted debt" not in text, text


def test_body_refuses_verify_finding_missing_fails_flag():
    """A gate_violation missing fails is caught by named_by_findings and must refuse, not fall back."""
    verify = _read("verify", _valid_verify_payload(ok=False, findings=[{
        "kind": "gate_violation", "exit_code": 6, "overridable": True, "dirty": False,
        "rule": "complexity gate", "path": "calc/new.py", "start": 10,
        "long_name": "fresh( a , b )", "ccn": 9, "cov": 0.0, "crap": 90.0, "remedy": "decompose",
    }]), 6)

    text = _builder().body(_valid_coverage_outcome(), verify, _marked_worklist_outcome(),
                           ["calc/new.py"], 5)

    assert "findings[].fails" in text and "verify --json" in text, text
    assert "**verify failed" not in text, text


@pytest.mark.parametrize("drop_key", ["active", "shallow"])
def test_worklist_missing_top_level_field_prints_refusal_naming_field_and_payload(drop_key):
    sample = _worklist()
    del sample[drop_key]

    text = _builder().body(_valid_coverage_outcome(), _read("verify", _valid_verify_payload()),
                           _read("worklist", sample), ["calc/grade.py"], 5)

    assert drop_key in text and "worklist --json" in text, text
    assert "| File |" not in text and "No ranked function" not in text, text
    assert "calc/grade.py" not in text, text


@pytest.mark.parametrize("drop_key", [
    "path", "start", "function", "handle", "ccn", "cov", "crap", "risk", "remedy", "ratchet_mark",
])
def test_worklist_row_missing_declared_field_prints_refusal_naming_field_and_payload(drop_key):
    row = dict(_worklist()["active"][0])
    del row[drop_key]

    rendered_table = _builder().table([row])
    assert f"active[].{drop_key}" in rendered_table and "worklist --json" in rendered_table, rendered_table
    assert "| `" not in rendered_table and rendered_table != "0" and "?" not in rendered_table, rendered_table

    rendered_body = _builder().body(
        _valid_coverage_outcome(), _read("verify", _valid_verify_payload()),
        _read("worklist", {"active": [row], "shallow": False}), [], 5)
    assert f"active[].{drop_key}" in rendered_body and "worklist --json" in rendered_body, rendered_body
    assert "| `" not in rendered_body, rendered_body


def test_comment_has_no_declared_field_get_with_zero_question_or_empty_default():
    """No declared field read in comment.py falls back to 0, '?', (), [] or {}."""
    import ast

    tree = ast.parse(BUILDER.read_text(encoding="utf-8"))
    offenders = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "get" and len(node.args) >= 2):
            default = node.args[1]
            if (isinstance(default, ast.Constant) and default.value in (0, "?")) or (
                    isinstance(default, (ast.Tuple, ast.List, ast.Dict)) and not getattr(default, "elts", getattr(default, "keys", None))):
                offenders.append((node.lineno, ast.unparse(node)))

    assert offenders == [], offenders



