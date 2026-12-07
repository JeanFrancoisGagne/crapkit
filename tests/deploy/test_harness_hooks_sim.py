"""lin-hooks-sim: the plugin's hooks/hooks.json through each harness's [hooks] rules.

A user who installs the crapkit plugin in a harness gets whatever that
harness makes of hooks/hooks.json: the handlers it registers, the fields it
keeps and the events it fires them on. Each cell takes the file from the
candidate's plugin, counts its handlers from the file itself, and works out
which handlers fire when the agent edits a Python function over its
ceiling. It then runs each command those handlers spawn, exactly as the
harness would build it, with the harness's own PostToolUse payload on stdin.

A cell fails when a spawn is a bare `crapkit` (a harness that drops `args`
runs crapkit's usage on every edit), when the harness reads the exit 2
the advisory uses as a reason to block the edit, or when the advisory never
reaches the place the harness hands text to its model: exit 2's stderr in
Claude Code, one JSON object on stdout with exit 0 in Cursor, VS Code and
Copilot CLI. BUGS names a harness whose cell fails on a known deploy bug.
"""
from __future__ import annotations

import json

import pytest

from kit import hooks_rules, profiles
from kit.cells import cell

PACKET = "deploy-harnesses"
EDITED = "calc/grade.py"
# A branch that takes grade() from ccn 8 to ccn 9, over the default ceiling of 6.
BREACH = ('    return "D"', '    if attempts > 5 and bonus:\n        return "E"\n    return "D"')
BUGS: dict[str, str] = {}


def params() -> list:
    return [pytest.param(key, id=key, marks=[pytest.mark.xfail(strict=True, reason=BUGS[key])] if key in BUGS else [])
            for key in profiles.keys()]


def breach(repo) -> None:
    source = repo / EDITED
    source.write_text(source.read_text(encoding="utf-8").replace(*BREACH), encoding="utf-8")


def problems(box, repo, profile, fired: list, *, tool: str = "Edit",
             session_id: str = "deploy-cell") -> list[str]:
    check_heard = not (tool == "Bash" and profile.key == "vscode-copilot")
    return [problem for argv, step in spawn_results(box, repo, profile, fired, tool=tool,
                                                    session_id=session_id).items()
            for problem in [*hooks_rules.problems(profile, list(argv), step.exit),
                            *(unheard(profile, step) if check_heard else quiet_terminal(profile, step))]]


def unheard(profile, step) -> list[str]:
    return [] if hooks_rules.heard(profile, step) else [
        f"{profile.name} never hears the advisory: exit {step.exit}, stdout {step.stdout[:80]!r}"]


def quiet_terminal(profile, step) -> list[str]:
    """VS Code's terminal tool reaches the hook because VS Code drops matchers;
    it must exit 0 silently without printing or blocking."""
    if step.exit == 0 and step.stdout == "" and step.stderr == "":
        return []
    return [f"{profile.name} terminal spawn spoke or failed: exit {step.exit}, "
            f"stdout {step.stdout[:80]!r}, stderr {step.stderr[:80]!r}"]


def quiet_session_start(profile, step) -> list[str]:
    """An importing harness's SessionStart spawn must exit 0 silently without printing or blocking."""
    if profile.key == "claude-code":
        if step.exit == 0 and step.stderr == "" and "crapkit:" in hooks_rules._hook_specific_context(step.stdout):
            return []
        return [f"{profile.name} SessionStart failed or missed notice: exit {step.exit}, stdout {step.stdout[:80]!r}"]
    if step.exit == 0 and step.stdout == "" and step.stderr == "":
        return []
    return [f"{profile.name} SessionStart spawn spoke or failed: exit {step.exit}, "
            f"stdout {step.stdout[:80]!r}, stderr {step.stderr[:80]!r}"]


def session_start_problems(box, repo, profile, fired: list, *, session_id: str = "deploy-cell-start") -> list[str]:
    payload = json.dumps(hooks_rules.payload(repo, tool="", profile=profile,
                                             event="SessionStart", session_id=session_id))
    found = []
    for argv in dict.fromkeys(tuple(hooks_rules.argv(profile, handler)) for handler in fired):
        step = box.run(list(argv), cwd=repo, input=payload, note=f"{profile.name} SessionStart hook spawn")
        found.extend(hooks_rules.problems(profile, list(argv), step.exit))
        found.extend(quiet_session_start(profile, step))
    return found


def quiet_stop(profile, step) -> list[str]:
    """An importing harness's Stop spawn must exit 0 silently without printing or blocking."""
    if profile.key == "claude-code":
        parsed = json.loads(step.stdout or "{}")
        if step.exit == 0 and step.stderr == "" and parsed.get("decision") == "block":
            return []
        return [f"{profile.name} Stop failed or did not block: exit {step.exit}, stdout {step.stdout[:80]!r}"]
    if step.exit == 0 and step.stdout == "" and step.stderr == "":
        return []
    return [f"{profile.name} Stop spawn spoke or failed: exit {step.exit}, "
            f"stdout {step.stdout[:80]!r}, stderr {step.stderr[:80]!r}"]


def stop_problems(box, repo, profile, fired: list, *, session_id: str = "deploy-cell-stop") -> list[str]:
    payload = json.dumps(hooks_rules.payload(repo, tool="", profile=profile,
                                             event="Stop", session_id=session_id))
    found = []
    for argv in dict.fromkeys(tuple(hooks_rules.argv(profile, handler)) for handler in fired):
        step = box.run(list(argv), cwd=repo, input=payload, note=f"{profile.name} Stop hook spawn")
        found.extend(hooks_rules.problems(profile, list(argv), step.exit))
        found.extend(quiet_stop(profile, step))
    return found


def record_hooks_evidence(record_property, profile) -> None:
    inferred = profile.inferred([f"hooks.{name}" for name in profile.hooks])
    record_property("evidence_inferred", ",".join(inferred) or "none")


def spawn_results(box, repo, profile, fired: list, *, tool: str = "Edit",
                  session_id: str = "deploy-cell") -> dict[tuple, object]:
    """Each distinct command the fired handlers spawn, run once with the
    harness's payload on stdin: argv -> the step."""
    payload = json.dumps(hooks_rules.payload(repo, EDITED, tool=tool, profile=profile, session_id=session_id))
    results = {}
    for argv in dict.fromkeys(tuple(hooks_rules.argv(profile, handler)) for handler in fired):
        results[argv] = box.run(list(argv), cwd=repo, input=payload, note=f"{profile.name} {tool} hook spawn")
    return results


@pytest.mark.parametrize("profile_key", params())
@cell("lin-hooks-sim", channel="plugin hooks.json through each [hooks] block", harness="27 profiles",
      scenario="fresh: fail on a bare `crapkit` spawn or a blocking exit 2, on Edit and Bash",
      use_cases="advisory hook portability",
      os="linux", image="core", cadence="push", real_cli=False)
def test_lin_hooks_sim(profile_key, box, templates, candidate, record_property):
    profile = profiles.load(profile_key)
    plugin = candidate.staged / "plugin"
    declared = hooks_rules.handlers(plugin)
    record_hooks_evidence(record_property, profile)
    assert declared and all(handler.event in hooks_rules.PLUGIN_EVENTS for handler in declared)

    repo = profiles.measured_repo(box, templates)
    breach(repo)
    fired = hooks_rules.fired(profile, plugin, tool="Edit", path=EDITED)
    box.transcript.note(f"{profile.name} registers {len(hooks_rules.registered(profile, plugin))} of "
                        f"{len(declared)} handlers; {len(fired)} fire on an Edit of {EDITED}")
    record_property("hook_spawns_per_edit", str(len(fired)))

    assert problems(box, repo, profile, fired) == []

    bash_fired = hooks_rules.fired(profile, plugin, tool="Bash", path="")
    box.transcript.note(f"{profile.name} fires {len(bash_fired)} handler(s) on a Bash call")
    record_property("hook_spawns_per_bash", str(len(bash_fired)))

    assert problems(box, repo, profile, bash_fired, tool="Bash", session_id="deploy-cell-bash") == []

    start_fired = hooks_rules.fired(profile, plugin, tool="", path="", event="SessionStart")
    box.transcript.note(f"{profile.name} fires {len(start_fired)} handler(s) on SessionStart")
    record_property("hook_spawns_per_session_start", str(len(start_fired)))

    assert session_start_problems(box, repo, profile, start_fired) == []

    stop_fired = hooks_rules.fired(profile, plugin, tool="", path="", event="Stop")
    box.transcript.note(f"{profile.name} fires {len(stop_fired)} handler(s) on Stop")
    record_property("hook_spawns_per_stop", str(len(stop_fired)))

    assert stop_problems(box, repo, profile, stop_fired) == []
