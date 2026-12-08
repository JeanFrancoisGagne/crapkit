"""Mission-4 on every harness: a signature edit keeps its mark, fresh and upgrade.

The probe is docs/ratchet.md's own: kit/repos.py's signature-carry template,
calc/grade.py's classify( a , b ) at ccn 7 marked 7.0000 in a cc-only scope at
ceiling 6. A signature-only edit carries the mark; a second edit to ccn 8
passes it. Each row runs the commands a user types, and every expected value
comes from mission-4's hand tables, never typed here.

    R1 harness  the probe passes rescore --gate, git commit, verify, check_gate and claude-hook; ccn 8 refuses
    R2 cli      CRAPKIT_OVERRIDE_REASON passes the ccn-8 commit; the marks file keeps its bytes, unstaged
    R3 harness  a twin refuses on every gate, naming both keys; the printed move ends it, the commit passes
    R4 cli      a passing verify re-keys the mark and says so; verify --json counts rekeyed 1
    R5 cli      ratchet move --function and back: the marks file's sha256 is unchanged
    R6 cli      the merge driver joins a re-key with a tighten, and a path move with a tighten
    R7 harness  a 400-day mark keeps its age across the re-key commit; report --enforce exits 1
    R8 cli      prune re-keys 1, seed adds nothing, git mv plus the edit prune follows 1 and re-keys 1
    R9 harness  brief and get_function_brief show the carried mark; list_worklist shows it

Per harness pins.toml pins, four cells in that harness's image: lin-m4-carry-
and lin-up-m4-carry-<harness> run the harness row (R1, R3, R7, R9), whose MCP
and claude-hook halves differ by harness, and lin-m4-carry-cli- and
lin-up-m4-carry-cli-<harness> run the cli row (R2, R4, R5, R6, R8), plain git
and CLI steps. The harness-less cells run every row's CLI half under the
pre-commit framework; the Windows cells run R1, R3, R5 and R6's CLI halves
under powershell.exe 5.1, pwsh and Git Bash. An upgrade cell makes each row's
copy with N-1 before the upgrade, so its rows read N-1's marks file and runs.
"""
from __future__ import annotations

import csv
import hashlib
import json
import re
import shlex
import tomllib
from dataclasses import dataclass
from pathlib import Path

import pytest

from kit import docsnip, gitmirror, gitsurf, hooks_rules, profiles, repos, sandbox, state, wheels, writers
from kit.cells import cell
from kit.mcp_client import McpClient
from kit.transcript import Step, Transcript
from test_override_commit import ALERT, set_alert

PACKET = "mission-4-09"
HARNESS_ROW = "mission-4-09/harness"
CLI_ROW = "mission-4-09/cli"
HARNESSES = profiles.pins()["harness"]
TEMPLATE = "signature-carry"
GRADE = "calc/grade.py"
MARKS = "crapkit-ratchet.tsv"
HEADING = "A signature change keeps its mark"
PIP = "pip in the active environment"
USE_CASES = "ratchet, signature carry"
HERE = Path(__file__).resolve().parent
PLUGIN = HERE.parents[1] / "plugin"
ACCURACY = HERE.parent / "accuracy"
TABLES = {**{name: ACCURACY / "mark_carry" / f"hand_{name}.tsv"
             for name in ("pardon", "changes", "merge", "prune_seed", "brief")},
          "burn_down": ACCURACY / "history_oracles" / "hand_burn_down.tsv"}

# The profile under tests/deploy/profiles each pinned harness speaks through.
PROFILE = {"claude-code": "claude-code", "codex": "codex", "cursor-agent": "cursor", "gemini-cli": "gemini-cli",
           "opencode": "opencode", "copilot-cli": "copilot-cli", "cline": "cline", "continue": "continue",
           "crush": "crush", "claude-agent-sdk": "claude-agent-sdk", "amp": "amp", "junie": "junie",
           "omp": "oh-my-pi", "goose": "goose", "aider": "aider", "vscode-test-electron": "vscode-copilot",
           "claude-agent-sdk-py": "claude-agent-sdk"}
# The harnesses whose hooks rules fire `crapkit claude-hook --protocol 2` on an
# edit (lin-hooks-sim): one JSON object on stdout with exit 0 for every hooked
# harness. Every other harness loads no hook that calls crapkit.
HOOKED = {"claude-code", "claude-agent-sdk", "claude-agent-sdk-py", "cursor-agent", "copilot-cli",
          "vscode-test-electron"}
NO_HOOK = "loads no hook that calls crapkit"
NO_MCP = "the kit gives it no MCP client profile"

# The hand-table cases each row reads its expected values from.
PROBE = "the probe: a signature edit at its carried mark"
RISEN = "the probe's second edit passes the carried mark"
TWIN = "twins left by the edit never carry"
REKEY = "the probe: a passing verify re-keys the carried mark at its value"
MERGE_KEY = "probe: ours re-keyed, theirs tightened"
MERGE_PATH = "a path move against a tighten"
PRUNE = "the probe: prune re-keys the carried mark at its recorded value"
SEED = "the probe: seed counts the carried function as marked"
RENAME = "a rename plus a signature edit: the mark follows, then re-keys"
BRIEF = "the probe: the signature edit before verify"
AGE_HISTORY = "BURN_MOVES"
REASON = "a hotfix that cannot wait"
DAY = 86400
CARRIED = re.compile(r"crapkit gate: \S+ (.+?) carries the mark (\S+) recorded for (.+?);")
MOVE = re.compile(r'crapkit ratchet move --function \S+ "[^"]+" "[^"]+"')


# --- the hand tables ---------------------------------------------------------------------

def hand(table: Path, case: str, key: str = "case") -> dict:
    """The one row of `table` whose `key` column is `case`, its \\t and \\n unescaped."""
    with table.open(encoding="utf-8", newline="") as handle:
        rows = [row for row in csv.DictReader(handle, delimiter="\t", quoting=csv.QUOTE_NONE) if row[key] == case]
    assert len(rows) == 1, f"{table.name}: {len(rows)} rows for {case!r}"
    return {name: value.replace("\\t", "\t").replace("\\n", "\n") for name, value in rows[0].items()}


def _pair(text: str) -> tuple[str, str]:
    """`key=value` as (key, value)."""
    key, _, value = text.rpartition("=")
    return key, value


def _counts(text: str) -> list[int]:
    return [int(part) for part in text.split(",")]


def _gate_exit(answer: str) -> int:
    """rescore --gate's exit for a hand answer: pass is 0, refuse and ambiguous 6."""
    return 0 if answer == "pass" else 6


def carry_sentence(tables: dict) -> str:
    """The carried line's words, from the probe's pardon row."""
    row = hand(tables["pardon"], PROBE)
    old, mark = _pair(row["marks"])
    return f"{row['asked']} carries the mark {mark} recorded for {old}"


def raised_ccn(tables: dict) -> str:
    return hand(tables["pardon"], RISEN)["ccn"]


def wanted_r1(tables: dict, mcp: bool, hook: bool) -> dict:
    """R1: the probe passes every gate with the carried line; ccn 8 refuses everywhere."""
    probe, risen = hand(tables["pardon"], PROBE), hand(tables["pardon"], RISEN)
    old, mark = _pair(probe["marks"])
    wanted = {"rescore --gate": _gate_exit(probe["answer"]), "carried line": carry_sentence(tables),
              "git commit": 0, "verify": 0, f"rescore --gate at ccn {risen['ccn']}": _gate_exit(risen["answer"]),
              f"git commit at ccn {risen['ccn']}": 1, f"carried line at ccn {risen['ccn']}": None}
    if mcp:
        wanted.update({"check_gate carried": [probe["asked"], old, float(mark)],
                       f"check_gate ok at ccn {risen['ccn']}": False})
    if hook:
        wanted.update({"claude-hook on the probe": "silent", f"claude-hook at ccn {risen['ccn']}": "advisory"})
    return wanted


def wanted_r2(tables: dict) -> dict:
    risen = hand(tables["pardon"], RISEN)
    return {f"git commit at ccn {risen['ccn']}": 1, "override commit": 0, "marks sha256 kept": True,
            "marks file in the commit": False}


def twin_keys(names: list[str]) -> list[str]:
    """Each function's ratchet key: the Nth function of one key name takes #N from the second on."""
    return [name if names[:index].count(name) == 0 else f"{name}#{names[:index].count(name) + 1}"
            for index, name in enumerate(names)]


def wanted_r3(tables: dict, mcp: bool, hook: bool) -> dict:
    """R3: twins refuse on every gate naming both keys; the printed move ends it."""
    twin = hand(tables["pardon"], TWIN)
    keys = sorted({_pair(twin["marks"])[0], *twin_keys(twin["functions"].split(" | "))})
    wanted = {"rescore --gate": _gate_exit(twin["answer"]), "keys named": keys, "git commit": 1,
              "git commit after the move": 0}
    if mcp:
        wanted["check_gate mark_ambiguity names"] = keys
    if hook:
        wanted["claude-hook"] = "advisory"
    return wanted


def wanted_r4(tables: dict) -> dict:
    row = hand(tables["changes"], REKEY)
    dropped, tightened, rekeyed = _counts(row["counts"])
    return {"verify": 0, "ok line": f"ratchet: {dropped} dropped, {tightened} tightened, {rekeyed} re-keyed -> "
            f"git add {MARKS}", "ratchet_changes": {"dropped": dropped, "tightened": tightened, "rekeyed": rekeyed},
            "marks": dict([_pair(row["updated"])]), "commit": 0}


def wanted_r5(tables: dict) -> dict:
    probe = hand(tables["pardon"], PROBE)
    _, mark = _pair(probe["marks"])
    return {"moved": {probe["asked"]: mark}, "sha256 after moving back": True}


def merged_rows(text: str) -> list[list[str]]:
    return [line.split("\t") for line in text.splitlines() if line and not line.startswith(("#", "path\t"))]


def wanted_r6(tables: dict) -> dict:
    return {case: merged_rows(hand(tables["merge"], case)["merged"]) for case in (MERGE_KEY, MERGE_PATH)}


def _age(oldest: str) -> int:
    """The first mark's age in a burn-down `oldest` cell: "src/a.py fa( x , y ) 400; ..."."""
    return int(oldest.split(";")[0].rsplit(" ", 1)[1])


def wanted_r7(tables: dict, mcp: bool) -> dict:
    age = _age(_burn(tables)["value"])
    wanted = {"age_days after the re-key": age, "report --enforce": 1}
    if mcp:
        wanted["get_ratchet_report age_days"] = age
    return wanted


def _burn(tables: dict) -> dict:
    """BURN_MOVES' oldest row: a re-key keeps the mark's age."""
    with tables["burn_down"].open(encoding="utf-8", newline="") as handle:
        rows = [row for row in csv.DictReader(handle, delimiter="\t", quoting=csv.QUOTE_NONE)
                if (row["history"], row["field"]) == (AGE_HISTORY, "oldest")]
    assert len(rows) == 1, rows
    return rows[0]


def _rekeyed(count: int) -> str:
    """crapkit names a re-key count only when it is above 0."""
    return f", re-keyed {count}" if count else ""


def _prune_line(counts: list[int]) -> str:
    """hand_prune_seed's counts are pruned, followed, re-keyed, added, tightened."""
    return f"pruned {counts[0]}, followed {counts[1]} rename(s){_rekeyed(counts[2])}"


def _seed_line(counts: list[int]) -> str:
    return f"added {counts[3]}, tightened {counts[4]}{_rekeyed(counts[2])}"


def wanted_r8(tables: dict) -> dict:
    prune, seed, rename = (_counts(hand(tables["prune_seed"], case)["counts"]) for case in (PRUNE, SEED, RENAME))
    return {"prune": _prune_line(prune), "seed": _seed_line(seed), "prune after git mv": _prune_line(rename)}


def wanted_r9(tables: dict, mcp: bool) -> dict:
    row = hand(tables["brief"], BRIEF)
    shown = [float(row["ratchet_mark"]), row["carried_from"]]
    wanted = {"brief --json": shown}
    if mcp:
        wanted.update({"get_function_brief": shown, "list_worklist": shown[0]})
    return wanted


def differences(seen: dict, wanted: dict) -> list[str]:
    """Each expected value a row did not see, named with what it saw."""
    return [f"{name}: wanted {value!r}, saw {seen.get(name, 'nothing')!r}"
            for name, value in wanted.items() if seen.get(name) != value]


# --- what a harness can observe ---------------------------------------------------------------

@dataclass(frozen=True)
class Surfaces:
    """The halves of a row this harness observes; `unobserved` names the rest and why."""
    key: str
    mcp: bool
    hook: bool

    @property
    def profile(self):
        return profiles.load(PROFILE[self.key])

    @property
    def unobserved(self) -> dict[str, str]:
        parts = {"claude-hook halves of R1 and R3": NO_HOOK} if not self.hook else {}
        return parts | ({"MCP halves of R1, R3, R7 and R9": NO_MCP} if not self.mcp else {})


def hook_fires(key: str) -> bool:
    """The harness's hooks rules fire the plugin's one handler on an Edit of calc/grade.py."""
    profile = profiles.load(PROFILE[key])
    fired = hooks_rules.fired(profile, PLUGIN, tool="Edit", path=GRADE)
    return [hooks_rules.argv(profile, handler) for handler in fired] == [["crapkit", "claude-hook", "--protocol", "2"]]


def surfaces(key: str | None) -> Surfaces:
    """None is a harness-less cell: CLI halves only."""
    if key is None:
        return Surfaces("none", mcp=False, hook=False)
    return Surfaces(key, mcp=profiles.load(PROFILE[key]).mcp, hook=hook_fires(key))


# The parts each list in the ticket lets a harness leave unobserved.
ALLOWED = {"claude-hook halves of R1 and R3": set(HARNESSES) - HOOKED,
           "MCP halves of R1, R3, R7 and R9": {"aider"}}


def unallowed(found: Surfaces) -> list[str]:
    """Parts recorded as not observable on a harness outside the ticket's list for that part."""
    return [part for part in found.unobserved if found.key not in ALLOWED[part]]


def record_unobserved(box, record_property, found: Surfaces) -> None:
    record_property("not_observable", json.dumps(found.unobserved, sort_keys=True))
    box.transcript.attach("not_observable", found.unobserved)
    assert unallowed(found) == [], f"{found.key}: not observable outside the ticket's list: {unallowed(found)}"


# --- the repo and its commands ----------------------------------------------------------------

def stage(box, repo: Path, text: str, relative: str = GRADE) -> None:
    (repo / relative).write_text(text, encoding="utf-8", newline="\n")
    box.run(["git", "add", relative], cwd=repo, expect=0)


def shell_text(command: str, shell: str) -> str:
    """PowerShell `-File` (both 5.1 and pwsh) exits 0 after a failing native
    command unless the script explicitly exits with `$LASTEXITCODE`."""
    return f"{command}\nexit $LASTEXITCODE" if shell in ("powershell", "pwsh") else command


def run_shell(box, command: str, *, shell: str = "sh", cwd=None, env: dict | None = None,
              expect: int | None = None):
    return box.script(shell_text(command, shell), shell=shell, cwd=cwd, env=env, expect=expect)


def commit(box, repo: Path, message: str, shell: str = "sh", env: dict | None = None):
    return run_shell(box, f'git commit -q -m "{message}"', shell=shell, cwd=repo,
                     env={**box.commit_env(), **(env or {})})


def digest(repo: Path) -> str:
    return hashlib.sha256((repo / MARKS).read_bytes()).hexdigest()


def page_commands() -> list[str]:
    """The probe's commands as the page prints them: rescore --gate, then verify."""
    fence = docsnip.fence(gitsurf.RATCHET_DOC, HEADING, contains="--gate")
    return [command for command, _ in docsnip.outputs(fence)]


def carried(text: str) -> str | None:
    """The carried line's words, or None when no gate printed one."""
    found = CARRIED.search(text)
    return f"{found[1]} carries the mark {found[2]} recorded for {found[3]}" if found else None


def checkout(box, templates, name: str = TEMPLATE, days: int = 0) -> Path:
    """The probe checked out, its one commit `days` old, then measured and
    seeded by the crapkit on PATH: the gates hold a baseline run, and the marks
    file takes the form that release writes (seed adds no mark here)."""
    repo = repos.checkout(box, TEMPLATE, cache=templates, repo_name=name)
    if days:
        backdate(box, repo, days)
    box.run(["crapkit", "coverage"], cwd=repo, expect=0)
    box.run(["crapkit", "ratchet", "seed"], cwd=repo, expect=0)
    if box.run(["git", "status", "--porcelain", MARKS], cwd=repo, expect=0).stdout.strip():
        box.run(["git", "commit", "-q", "-m", "seed", MARKS], cwd=repo, env=box.commit_env(), expect=0)
    return repo


RUNS = ".crapkit/crap.sqlite"


def left_by(repo: Path) -> dict[str, str]:
    """The sha256 of the marks file and of the run store: the state a row reads."""
    return {name: hashlib.sha256((repo / name).read_bytes()).hexdigest() for name in (MARKS, RUNS)}


@dataclass
class Copies:
    """Each row's copy of the probe by name, `plan` giving its age in days.
    Fresh: checked out, measured and seeded by the candidate when the row asks.
    Upgrade: under_n1 makes every copy with N-1 before the upgrade, so each row
    reads the marks file and the runs N-1 left, no candidate step in between."""
    box: object
    templates: Path
    plan: dict[str, int]
    made: dict[str, tuple[Path, dict]] | None = None

    def under_n1(self) -> None:
        self.made = {}
        for name, days in self.plan.items():
            repo = checkout(self.box, self.templates, name, days)
            self.made[name] = (repo, left_by(repo))

    def __call__(self, name: str) -> Path:
        if self.made is None:
            return checkout(self.box, self.templates, name, self.plan[name])
        repo, kept = self.made.pop(name)
        assert left_by(repo) == kept, f"{name}: the marks or runs N-1 left moved before the row ran"
        return repo


def hook_step(box, found: Surfaces, repo: Path):
    payload = hooks_rules.payload(repo, GRADE, profile=found.profile)
    return box.run(["crapkit", "claude-hook", "--protocol", "2"], cwd=repo, input=json.dumps(payload))


def hook_verdict(box, found: Surfaces, repo: Path) -> str:
    """claude-hook's answer read in the harness's own protocol."""
    step = hook_step(box, found, repo)
    if step.exit == 0 and "crapkit advisory" not in step.stdout + step.stderr:
        return "silent"
    return "advisory" if hooks_rules.heard(found.profile, step) else f"unheard (exit {step.exit})"


NODE_CLIENT = HERE / "kit" / "mcp_node_client.mjs"


def _sdk_call(box, templates, profile, server, started, tool: str, arguments: dict) -> dict:
    """The tool called through the TypeScript SDK version the harness ships."""
    env_mode = "default" if profile.spawn["env"] == "sdk-default" else "inherit"
    argv = [box.toolchain["node"], str(NODE_CLIENT), "--fixtures", str(profiles.sdk_fixtures(box, templates)),
            "--sdk", profile.initialize["sdk"], "--command", server.command, "--cwd", str(started.cwd),
            "--env", env_mode, "--call", tool, "--arguments", json.dumps(arguments)]
    argv += [part for arg in server.args for part in ("--arg", arg)]
    step = box.run(argv, env=None if env_mode == "default" else started.env, expect=0)
    return json.loads(step.stdout)["call"]


def _without_toml_table(text: str, header: str) -> str:
    """`text` with `[header]` and any `[header.*]` subtable removed."""
    kept, skipping = [], False
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        if stripped.startswith("["):
            skipping = stripped == f"[{header}]" or stripped.startswith(f"[{header}.")
        if not skipping:
            kept.append(line)
    return "".join(kept).rstrip("\n") + "\n"


def configured_server(box, repo: Path, profile):
    """Write the harness's MCP config for `repo` idempotently so TOML configs
    such as codex's never declare `[mcp_servers.crapkit]` twice."""
    target = writers.target(profile, box, repo)
    if target.is_file() and target.suffix == ".toml":
        cleaned = _without_toml_table(target.read_text(encoding="utf-8"), "mcp_servers.crapkit")
        target.write_text(cleaned, encoding="utf-8", newline="\n")
    return profiles.doc_server(box, repo, profile.key)


def mcp_call(box, templates, found: Surfaces, repo: Path, tool: str, arguments: dict, server=None) -> dict:
    """The tool's payload, asked through the MCP client profile the kit gives the harness."""
    profile = found.profile
    server = server or configured_server(box, repo, profile)
    started = profiles.launch(profile, server, box, repo)
    if profile.initialize["client"] == "ts-sdk":
        result = _sdk_call(box, templates, profile, server, started, tool, arguments)
    else:
        with McpClient(started.argv, cwd=started.cwd, env=started.env, transcript=box.transcript) as client:
            client.initialize()
            result = client.call(tool, arguments)
    assert result["isError"] is False, result
    return json.loads(result["content"][0]["text"])


@dataclass
class Run:
    """One cell's repo, what its harness observes, and its shell."""
    box: object
    templates: Path
    repo: Path
    found: Surfaces
    shell: str = "sh"
    _server: object = None

    def gate(self, path: str = GRADE):
        return run_shell(self.box, f"{page_commands()[0].replace(GRADE, path)}", shell=self.shell, cwd=self.repo)

    def mcp(self, tool: str, arguments: dict) -> dict:
        if self._server is None:
            self._server = configured_server(self.box, self.repo, self.found.profile)
        return mcp_call(self.box, self.templates, self.found, self.repo, tool, arguments, server=self._server)


# --- R1 and R3: the harness row's gates -------------------------------------------------------

def observe_r1(run: Run) -> dict:
    box, repo = run.box, run.repo
    seen, ccn = {}, raised_ccn(TABLES)
    stage(box, repo, repos.CLASSIFY_SIGNED)
    gate = run.gate()
    seen.update({"rescore --gate": gate.exit, "carried line": carried(gate.stderr)})
    if run.found.mcp:
        item = run.mcp("check_gate", {"path": GRADE})["gate"]["carried"][0]
        seen["check_gate carried"] = [item["key_name"], item["carried_from"], item["mark"]]
    if run.found.hook:
        seen["claude-hook on the probe"] = hook_verdict(box, run.found, repo)
    seen.update(_raised(run, ccn))
    stage(box, repo, repos.CLASSIFY_SIGNED)
    seen["git commit"] = commit(box, repo, "classify takes c", run.shell).exit
    seen["verify"] = run_shell(box, page_commands()[1], shell=run.shell, cwd=repo).exit
    return seen


def _raised(run: Run, ccn: str) -> dict:
    """The second edit, to ccn 8: every gate refuses it with no carried line."""
    box, repo = run.box, run.repo
    stage(box, repo, repos.CLASSIFY_RAISED)
    gate = run.gate()
    seen = {f"rescore --gate at ccn {ccn}": gate.exit, f"carried line at ccn {ccn}": carried(gate.stderr),
            f"git commit at ccn {ccn}": commit(box, repo, "classify grows", run.shell).exit}
    if run.found.mcp:
        seen[f"check_gate ok at ccn {ccn}"] = run.mcp("check_gate", {"path": GRADE})["gate"]["ok"]
    if run.found.hook:
        seen[f"claude-hook at ccn {ccn}"] = hook_verdict(box, run.found, repo)
    return seen


def keys_in(text: str) -> list[str]:
    """The keys a refusal names in quotes, the move's included."""
    return sorted(set(re.findall(r'"(classify\([^"]*)"', text)))


def observe_r3(run: Run) -> dict:
    box, repo = run.box, run.repo
    stage(box, repo, repos.CLASSIFY_TWINS)
    gate = run.gate()
    refused = commit(box, repo, "a twin", run.shell)
    seen = {"rescore --gate": gate.exit, "keys named": keys_in(gate.stdout + gate.stderr), "git commit": refused.exit}
    if run.found.mcp:
        breaches = run.mcp("check_gate", {"path": GRADE})["gate"]["breaches"]
        seen["check_gate mark_ambiguity names"] = keys_in(" ".join(b.get("mark_ambiguity") or "" for b in breaches))
    if run.found.hook:
        seen["claude-hook"] = hook_verdict(box, run.found, repo)
    run_shell(box, MOVE.search(refused.stdout + refused.stderr)[0], shell=run.shell, cwd=repo, expect=0)
    box.run(["git", "add", MARKS], cwd=repo, expect=0)
    seen["git commit after the move"] = commit(box, repo, "a twin, its mark moved", run.shell).exit
    return seen


# --- the cli row ------------------------------------------------------------------------------

def observe_r2(run: Run) -> dict:
    box, repo = run.box, run.repo
    set_alert(box, repo, ALERT)
    ccn = raised_ccn(TABLES)
    stage(box, repo, repos.CLASSIFY_RAISED)
    before = digest(repo)
    refused = commit(box, repo, "classify grows", run.shell)
    granted = commit(box, repo, "classify grows", run.shell, env={"CRAPKIT_OVERRIDE_REASON": REASON})
    files = box.run(["git", "show", "--name-only", "--format=", "HEAD"], cwd=repo, expect=0).stdout.split()
    return {f"git commit at ccn {ccn}": refused.exit, "override commit": granted.exit,
            "marks sha256 kept": digest(repo) == before, "marks file in the commit": MARKS in files}


def verify_json(box, repo: Path) -> dict:
    return json.loads(box.run(["crapkit", "verify", "--json"], cwd=repo, expect=0).stdout)


def observe_r4(run: Run) -> dict:
    """verify re-keys; the receipt's counts come from a second verify on the
    marks file put back, then the re-key commits."""
    box, repo = run.box, run.repo
    stage(box, repo, repos.CLASSIFY_SIGNED)
    commit(box, repo, "classify takes c", run.shell)
    verified = run_shell(box, page_commands()[1], shell=run.shell, cwd=repo)
    ok = next((line.strip() for line in verified.stdout.splitlines() if "re-keyed" in line), None)
    box.run(["git", "checkout", "--", MARKS], cwd=repo, expect=0)
    changes = verify_json(box, repo)["ratchet_changes"]
    box.run(["git", "add", MARKS], cwd=repo, expect=0)
    landed = commit(box, repo, "re-key classify's mark", run.shell)
    marks = {row[1]: row[2] for row in merged_rows((repo / MARKS).read_text(encoding="utf-8"))}
    return {"verify": verified.exit, "ok line": ok and ok[ok.index("ratchet:"):], "ratchet_changes": changes,
            "marks": marks, "commit": landed.exit}


def move_line(path: str, old: str, new: str) -> str:
    return f'crapkit ratchet move --function {path} "{old}" "{new}"'


def typed_move(path: str, old: str, new: str) -> str:
    """The move as a user types it, the path quoted so Git Bash keeps a backslash."""
    return f'crapkit ratchet move --function "{path}" "{old}" "{new}"'


def observe_r5(run: Run, path: str = GRADE) -> dict:
    """The signature edit, the move to its key, the edit undone, the move back.
    `path` is how the user types the file: Windows cells type calc\\grade.py."""
    box, repo = run.box, run.repo
    before = digest(repo)
    old, new = repos_keys()
    stage(box, repo, repos.CLASSIFY_SIGNED)
    run_shell(box, typed_move(path, old, new), shell=run.shell, cwd=repo, expect=0)
    moved = {row[1]: row[2] for row in merged_rows((repo / MARKS).read_text(encoding="utf-8"))}
    stage(box, repo, repos.CLASSIFY_PY)
    run_shell(box, typed_move(path, new, old), shell=run.shell, cwd=repo, expect=0)
    return {"moved": moved, "sha256 after moving back": digest(repo) == before}


def repos_keys() -> tuple[str, str]:
    """The probe's old and new keys, from its pardon row."""
    row = hand(TABLES["pardon"], PROBE)
    return _pair(row["marks"])[0], row["asked"]


def _commit_marks(box, repo: Path, text: str, message: str) -> None:
    """The marks file's rows set to the hand row's `text`, its stamp lines
    kept, committed. Fixture setup, so the armed hook does not judge it; the
    commit is empty when the rows already match, as the seeded probe's do."""
    stamps = [line for line in (repo / MARKS).read_text(encoding="utf-8").splitlines(keepends=True)
              if line.startswith("#")]
    (repo / MARKS).write_text("".join(stamps) + text, encoding="utf-8", newline="\n")
    box.run(["git", "commit", "-q", "--no-verify", "--allow-empty", "-am", message], cwd=repo,
            env=box.commit_env(), expect=0)


def _branch_marks(box, repo: Path, branch: str, base: str, text: str, moves: dict[str, str]) -> None:
    """`branch` from `base` with the marks rows `text`, each file moved as `moves` says."""
    box.run(["git", "checkout", "-q", "-b", branch, base], cwd=repo, expect=0)
    for source, target in moves.items():
        box.run(["git", "mv", source, target], cwd=repo, expect=0)
    _commit_marks(box, repo, text, branch)


def merge_case(run: Run, case: str) -> list[list[str]]:
    """The hand row's base on main, ours and theirs on two branches from it,
    theirs merged into ours through the installed driver."""
    box, repo = run.box, run.repo
    row = hand(TABLES["merge"], case)
    slug = re.sub(r"\W+", "-", case).strip("-")
    moves = {GRADE: "calc/grading.py"} if "calc/grading.py" in row["ours"] else {}
    box.run(["git", "checkout", "-q", "main"], cwd=repo, expect=0)
    _commit_marks(box, repo, row["base"], f"base-{slug}")
    _branch_marks(box, repo, f"theirs-{slug}", "main", row["theirs"], {})
    _branch_marks(box, repo, f"ours-{slug}", "main", row["ours"], moves)
    merged = gitsurf.merge(box, repo, f"theirs-{slug}")
    assert merged.exit == 0, merged.stdout + merged.stderr
    return merged_rows((repo / MARKS).read_text(encoding="utf-8"))


def observe_r6(run: Run) -> dict:
    gitsurf.configure_driver(run.box, run.repo, shell=run.shell)
    gitsurf.commit_attribute(run.box, run.repo)
    return {case: merge_case(run, case) for case in (MERGE_KEY, MERGE_PATH)}


COUNTED = {"pruned": r"pruned \d+, followed \d+ rename\(s\)", "added": r"added \d+, tightened \d+"}


def prune_seed_line(step, prefix: str) -> str | None:
    """The counts of a prune or seed line, its re-key count included."""
    found = re.search(rf"({COUNTED[prefix]}(?:, re-keyed \d+)?)", step.stdout + step.stderr)
    return found[1] if found else None


def observe_r8(run: Run) -> dict:
    """The rename commit is fixture setup: the gate carries no mark across a
    path move, so the armed hook would refuse it and leave prune no rename."""
    box, repo = run.box, run.repo
    base = box.run(["git", "rev-parse", "HEAD"], cwd=repo, expect=0).stdout.strip()
    stage(box, repo, repos.CLASSIFY_SIGNED)
    commit(box, repo, "classify takes c", run.shell)
    box.run(["crapkit", "coverage"], cwd=repo, expect=0)
    seed = run_shell(box, "crapkit ratchet seed", shell=run.shell, cwd=repo, expect=0)
    prune = run_shell(box, "crapkit ratchet prune", shell=run.shell, cwd=repo, expect=0)
    box.run(["git", "reset", "-q", "--hard", base], cwd=repo, expect=0)
    box.run(["git", "mv", GRADE, "calc/grading.py"], cwd=repo, expect=0)
    stage(box, repo, repos.CLASSIFY_SIGNED, "calc/grading.py")
    box.run(["git", "commit", "-q", "--no-verify", "-m", "grade.py is grading.py, classify takes c"], cwd=repo,
            env=box.commit_env(), expect=0)
    box.run(["crapkit", "coverage"], cwd=repo, expect=0)
    renamed = run_shell(box, "crapkit ratchet prune", shell=run.shell, cwd=repo, expect=0)
    return {"prune": prune_seed_line(prune, "pruned"), "seed": prune_seed_line(seed, "added"),
            "prune after git mv": prune_seed_line(renamed, "pruned")}


# --- R7 and R9: the harness row's history and briefs ------------------------------------------

def backdate(box, repo: Path, days: int) -> None:
    """The template's one commit, which brought the mark in, moved `days` back."""
    when = box.run(["git", "log", "-1", "--format=%ct"], cwd=repo, expect=0).stdout.strip()
    stamp = f"@{int(when) - days * DAY} +0000"
    env = {**box.commit_env(), "GIT_COMMITTER_DATE": stamp}
    box.run(["git", "commit", "-q", "--amend", "--no-edit", f"--date={stamp}"], cwd=repo, env=env, expect=0)


def age_of(report: dict, key: str) -> int | None:
    return next((item["age_days"] for item in report["oldest"] if item["long_name"] == key), None)


def observe_r7(run: Run) -> dict:
    """On a probe whose mark came in `age` days ago (checkout's `days`)."""
    box, repo = run.box, run.repo
    stage(box, repo, repos.CLASSIFY_SIGNED)
    commit(box, repo, "classify takes c", run.shell)
    box.run(["crapkit", "verify"], cwd=repo, expect=0)
    box.run(["git", "add", MARKS], cwd=repo, expect=0)
    commit(box, repo, "re-key classify's mark", run.shell)
    _, new = repos_keys()
    report = json.loads(box.run(["crapkit", "ratchet", "report", "--json"], cwd=repo, expect=0).stdout)
    config = repo / "crapkit.toml"
    aged = config.read_text(encoding="utf-8").replace("target = 6\n", "target = 6\ndebt_max_age_months = 12\n")
    config.write_text(aged, encoding="utf-8", newline="\n")
    seen = {"age_days after the re-key": age_of(report, new),
            "report --enforce": run_shell(box, "crapkit ratchet report --enforce", shell=run.shell, cwd=repo).exit}
    if run.found.mcp:
        seen["get_ratchet_report age_days"] = age_of(run.mcp("get_ratchet_report", {}), new)
    return seen


def shown(payload: dict) -> list:
    return [payload.get("ratchet_mark"), payload.get("carried_from")]


def observe_r9(run: Run) -> dict:
    box, repo = run.box, run.repo
    _, new = repos_keys()
    stage(box, repo, repos.CLASSIFY_SIGNED)
    commit(box, repo, "classify takes c", run.shell)
    box.run(["crapkit", "coverage"], cwd=repo, expect=0)
    brief = run_shell(box, f'crapkit brief {GRADE} "{new}" --json', shell=run.shell, cwd=repo, expect=0)
    seen = {"brief --json": shown(json.loads(brief.stdout))}
    if run.found.mcp:
        seen["get_function_brief"] = shown(run.mcp("get_function_brief", {"path": GRADE, "name": new}))
        listed = run.mcp("list_worklist", {})
        rows = [*listed.get("active", []), *listed.get("items", [])]
        seen["list_worklist"] = next((row["ratchet_mark"] for row in rows if row.get("function") == new), None)
    return seen


# --- the rows run in order --------------------------------------------------------------------

def assert_row(name: str, seen: dict, wanted: dict) -> None:
    assert differences(seen, wanted) == [], f"{name}: {differences(seen, wanted)}"


def harness_plan() -> dict[str, int]:
    """The harness row's copies; R7's mark came in the burn-down table's age ago."""
    age = wanted_r7(TABLES, False)["age_days after the re-key"]
    return {"r1": 0, "r3": 0, "r7": age, "r9": 0}


CLI_PLAN = dict.fromkeys(("r2", "r4", "r5", "r6", "r8"), 0)


def route1(box):
    """README Route 1 armed in each copy."""
    return lambda repo: gitsurf.route1(box, repo)


def reseed_if_moved(box, repo: Path, candidate, *, shell: str = "sh", commit_marks: bool = True) -> None:
    """When the candidate moved a metric version past N-1's stamp, prove
    verify's exit-3 refusal naming each moved metric, then run the documented
    recovery (`coverage`, `ratchet prune`, `ratchet seed --scope calc`)."""
    if candidate is None:
        return
    moves = state.expected_stamp_moves(repo, candidate)
    if not moves:
        return
    refusal = run_shell(box, "crapkit verify", shell=shell, cwd=repo, expect=3)
    printed = state.output(refusal)
    for move in moves:
        assert move in printed, printed
    for command in ("crapkit coverage", "crapkit ratchet prune", "crapkit ratchet seed --scope calc"):
        run_shell(box, command, shell=shell, cwd=repo, expect=0)
    if commit_marks:
        box.run(["git", "add", MARKS], cwd=repo, expect=0)
        assert commit(box, repo, "reseed marks after upgrade", shell=shell).exit == 0


def harness_rows(box, found: Surfaces, copies: Copies, arm, candidate=None) -> None:
    """R1, R3, R7 and R9, each on its own copy of the probe, its gate armed by `arm`."""
    def run(name: str) -> Run:
        repo = copies(name)
        arm(repo)
        if name in ("r1", "r7"):
            reseed_if_moved(box, repo, candidate)
        return Run(box, copies.templates, repo, found)
    assert_row("R1", observe_r1(run("r1")), wanted_r1(TABLES, found.mcp, found.hook))
    assert_row("R3", observe_r3(run("r3")), wanted_r3(TABLES, found.mcp, found.hook))
    assert_row("R7", observe_r7(run("r7")), wanted_r7(TABLES, found.mcp))
    assert_row("R9", observe_r9(run("r9")), wanted_r9(TABLES, found.mcp))


def cli_rows(box, copies: Copies, arm, candidate=None) -> None:
    """R2, R4, R5, R6 and R8, each on its own copy of the probe, its gate armed by `arm`."""
    def run(name: str) -> Run:
        repo = copies(name)
        arm(repo)
        if name == "r4":
            reseed_if_moved(box, repo, candidate)
        return Run(box, copies.templates, repo, surfaces(None))
    assert_row("R2", observe_r2(run("r2")), wanted_r2(TABLES))
    assert_row("R4", observe_r4(run("r4")), wanted_r4(TABLES))
    assert_row("R5", observe_r5(run("r5")), wanted_r5(TABLES))
    assert_row("R6", observe_r6(run("r6")), wanted_r6(TABLES))
    assert_row("R8", observe_r8(run("r8")), wanted_r8(TABLES))


# --- fresh and upgrade ------------------------------------------------------------------------

def in_the_harness_shell(box, key: str) -> None:
    """The pinned harness CLIs on PATH, as their user has them."""
    profiles.add_harnesses(box)
    command = HARNESSES[key].get("command")
    assert command is None or box.which(command), f"{key}: {command} is not on PATH: {box.env['PATH']}"


def fresh(box, key: str) -> None:
    """The README's install line, read off the page, into a fresh venv."""
    gitsurf.pip_venv(box)
    in_the_harness_shell(box, key)


def upgraded(box, templates, candidate, record_property, key: str | None, plan: dict[str, int]) -> Copies:
    """N-1 adopts and seeds the probe and each row's copy in `plan`, its hook
    refuses the probe edit; the guide's offline upgrade keeps the marks file's
    bytes, and the same staged edit then commits with the carried line."""
    n1 = wheels.n_minus_1()
    record_property("n_minus_1", n1)
    state.pip_venv(box, "3.12")
    state.pip_install(box, f"crapkit=={n1}")
    copies = Copies(box, templates, plan)
    copies.under_n1()
    repo = checkout(box, templates, "upgrade")
    gitsurf.route1(box, repo)
    before = digest(repo)
    stage(box, repo, repos.CLASSIFY_SIGNED)
    refused = commit(box, repo, "classify takes c")
    state.upgrade_to(box, repo, candidate, state.upgrade_line(PIP))
    landed = commit(box, repo, "classify takes c")
    assert (refused.exit, digest(repo) == before) == (1, True), refused.stderr
    assert (landed.exit, carried(landed.stderr)) == (0, carry_sentence(TABLES)), landed.stderr
    if key:
        in_the_harness_shell(box, key)
    return copies


def teammate(box, templates, candidate, record_property, plan: dict[str, int]) -> Copies:
    """R4's teammate: a clone on N-1, measured before the signature edit,
    refuses the carried function until the re-key commit lands, then passes it
    (docs/upgrading.md's mission-4 block)."""
    copies = upgraded(box, templates, candidate, record_property, None, plan)
    origin = box.root / "upgrade"
    clone = box.root / "teammate"
    box.run(["git", "clone", "-q", str(origin), str(clone)], expect=0)
    old_crapkit = profiles.install_crapkit(box, box.root / "teammate-venv", spec=f"crapkit[py]=={wheels.n_minus_1()}")
    box.run(["git", "checkout", "-q", "HEAD~1"], cwd=clone, expect=0)
    box.run([str(old_crapkit), "coverage"], cwd=clone, expect=0)
    box.run(["git", "checkout", "-q", "main"], cwd=clone, expect=0)
    touched = repos.CLASSIFY_SIGNED.replace("return b\n", "# teammate edit\n    return b\n")
    (clone / GRADE).write_text(touched, encoding="utf-8", newline="\n")
    before = box.run([str(old_crapkit), "rescore", GRADE, "--gate"], cwd=clone)
    reseed_if_moved(box, origin, candidate, commit_marks=False)
    box.run(["crapkit", "verify"], cwd=origin, expect=0)
    box.run(["git", "add", MARKS], cwd=origin, expect=0)
    commit(box, origin, "re-key classify's mark")
    box.run(["git", "pull", "-q", "--ff-only"], cwd=clone, expect=0)
    after = box.run([str(old_crapkit), "rescore", GRADE, "--gate"], cwd=clone)
    assert (before.exit, after.exit) == (6, 0), before.stderr + after.stderr
    assert "1 changed function(s) judged" in after.stdout, after.stdout
    return copies


# --- the cells --------------------------------------------------------------------------------

def _marks(decorator) -> list:
    """The marks a decorator puts on a test. A lambda would not do: pytest
    reads one as a mark argument, not as the test."""
    def test():
        pass
    return decorator(test).pytestmark


def harness_cells(prefix: str, row: str, scenario: str) -> list:
    """One parameter per pinned harness, each a cell of `row` in the image pins.toml runs it in."""
    return [pytest.param(key, id=key, marks=_marks(cell(
        f"{prefix}-{key}", channel="pip venv", harness=key, scenario=scenario, use_cases=USE_CASES,
        os="linux", image=spec["image"], cadence="nightly", row=row)))
        for key, spec in sorted(HARNESSES.items())]


@pytest.mark.parametrize("key", harness_cells(
    "lin-m4-carry", HARNESS_ROW, "fresh: README pip start, the probe; R1, R3, R7 and R9 through the harness's "
                                 "shell, its MCP client profile and its claude-hook protocol"))
def test_m4_carry_harness_fresh(box, templates, record_property, key):
    found = surfaces(key)
    record_unobserved(box, record_property, found)
    fresh(box, key)
    harness_rows(box, found, Copies(box, templates, harness_plan()), route1(box))


@pytest.mark.parametrize("key", harness_cells(
    "lin-up-m4-carry", HARNESS_ROW, "upgrade from N-1: its hook refuses the probe edit; after the offline upgrade "
                                    "the marks keep their bytes and the edit commits; R1, R3, R7 and R9"))
def test_m4_carry_harness_upgrade(box, templates, candidate, record_property, key):
    found = surfaces(key)
    record_unobserved(box, record_property, found)
    copies = upgraded(box, templates, candidate, record_property, key, harness_plan())
    harness_rows(box, found, copies, route1(box), candidate=candidate)


@pytest.mark.parametrize("key", harness_cells(
    "lin-m4-carry-cli", CLI_ROW, "fresh: README pip start, the probe; R2, R4, R5, R6 and R8 in the harness's "
                                 "shell"))
def test_m4_carry_cli_fresh(box, templates, record_property, key):
    record_unobserved(box, record_property, surfaces(key))
    fresh(box, key)
    cli_rows(box, Copies(box, templates, CLI_PLAN), route1(box))


@pytest.mark.parametrize("key", harness_cells(
    "lin-up-m4-carry-cli", CLI_ROW, "upgrade from N-1, then R2, R4 with its N-1 teammate clone, R5, R6 and R8 "
                                    "in the harness's shell"))
def test_m4_carry_cli_upgrade(box, templates, candidate, record_property, key):
    record_unobserved(box, record_property, surfaces(key))
    copies = teammate(box, templates, candidate, record_property, CLI_PLAN)
    in_the_harness_shell(box, key)
    cli_rows(box, copies, route1(box), candidate=candidate)


def precommit(box, candidate):
    """README Route 3 armed in each copy: the config at the mirror's newest tag, the candidate's."""
    gitmirror.make(box).publish(candidate.staged, candidate.version)

    def arm(repo: Path) -> None:
        assert gitsurf.precommit_config(box, repo) == f"v{candidate.version}"
        gitsurf.precommit_install(box, repo)
    return arm


def precommit_rows(box, copies: Copies, candidate) -> None:
    """Every row's CLI half, each commit through README Route 3's pre-commit framework."""
    arm = precommit(box, candidate)
    harness_rows(box, surfaces(None), copies, arm, candidate=candidate)
    cli_rows(box, copies, arm, candidate=candidate)


@cell("lin-signature-carry", channel="pip venv", harness="git 2.47, pre-commit",
      scenario="fresh: README pip start; every row's CLI half, each commit through the pre-commit framework",
      use_cases=USE_CASES, os="linux", image="cells", cadence="push")
def test_signature_carry_fresh(box, templates, candidate):
    gitsurf.pip_venv(box)
    precommit_rows(box, Copies(box, templates, {**harness_plan(), **CLI_PLAN}), candidate)


@cell("lin-up-signature-carry-n1", channel="pip venv", harness="git 2.47, pre-commit",
      scenario="upgrade from N-1: its hook refuses the probe edit, the upgrade keeps the marks' bytes and the edit "
               "commits; every row's CLI half after it on copies N-1 seeded",
      use_cases=USE_CASES, os="linux", image="cells", cadence="push")
def test_signature_carry_upgrade(box, templates, candidate, record_property):
    copies = teammate(box, templates, candidate, record_property, {**harness_plan(), **CLI_PLAN})
    precommit_rows(box, copies, candidate)


WINDOWS_SHELLS = ("powershell", "pwsh", "bash")
WINDOWS_PLAN = {f"{shell}-{name}": 0 for shell in WINDOWS_SHELLS for name in ("r1", "r3", "r5", "r6")}


def shell_run(box, copies: Copies, shell: str, name: str, candidate=None) -> Run:
    """A copy of the probe with README Route 1 pasted into `shell`."""
    repo = copies(f"{shell}-{name}")
    gitsurf.route1(box, repo, shell=shell)
    if name == "r1":
        reseed_if_moved(box, repo, candidate, shell=shell)
    return Run(box, copies.templates, repo, surfaces(None), shell)


def windows_rows(box, copies: Copies, candidate=None) -> None:
    """R1, R3, R5 (calc\\grade.py typed with a backslash) and R6 under each Windows shell."""
    for shell in WINDOWS_SHELLS:
        assert_row(f"R1 {shell}", observe_r1(shell_run(box, copies, shell, "r1", candidate)),
                   wanted_r1(TABLES, False, False))
        assert_row(f"R3 {shell}", observe_r3(shell_run(box, copies, shell, "r3")), wanted_r3(TABLES, False, False))
        assert_row(f"R5 {shell}", observe_r5(shell_run(box, copies, shell, "r5"), GRADE.replace("/", "\\")),
                   wanted_r5(TABLES))
        assert_row(f"R6 {shell}", observe_r6(shell_run(box, copies, shell, "r6")), wanted_r6(TABLES))


@cell("win-m4-carry", channel="pip venv, Route 1", harness="PortableGit, powershell.exe 5.1, pwsh, Git Bash",
      scenario="fresh: README pip start; R1, R3, R5 and R6's CLI halves in each shell, R5 typing calc\\grade.py",
      use_cases=USE_CASES, os="windows", image=None, cadence="push")
def test_m4_carry_windows_fresh(box, templates):
    gitsurf.pip_venv(box)
    windows_rows(box, Copies(box, templates, WINDOWS_PLAN))


@cell("win-up-m4-carry", channel="pip venv, Route 1", harness="PortableGit, powershell.exe 5.1, pwsh, Git Bash",
      scenario="upgrade from N-1: the win-m4-carry rows after the offline upgrade, on copies N-1 seeded",
      use_cases=USE_CASES, os="windows", image=None, cadence="push")
def test_m4_carry_windows_upgrade(box, templates, candidate, record_property):
    copies = upgraded(box, templates, candidate, record_property, None, WINDOWS_PLAN)
    windows_rows(box, copies, candidate=candidate)


# --- the kit's own checks: no harness skips mission-4, and each row's check can fail ----------

CELL_PREFIXES = ("lin-m4-carry", "lin-up-m4-carry", "lin-m4-carry-cli", "lin-up-m4-carry-cli")


@pytest.mark.kit
def test_every_pinned_harness_has_its_four_cells():
    """A harness pins.toml adds later gets mission-4's cells, or this fails naming it."""
    collected = {mark.kwargs["id"] for test in (test_m4_carry_harness_fresh, test_m4_carry_harness_upgrade,
                                                test_m4_carry_cli_fresh, test_m4_carry_cli_upgrade)
                 for param in test.pytestmark[0].args[1] for mark in param.marks if mark.name == "deploy_cell"}
    wanted = {f"{prefix}-{key}" for prefix in CELL_PREFIXES for key in profiles.pins()["harness"]}

    assert sorted(wanted - collected) == [] and len(collected) == 4 * len(HARNESSES)


@pytest.mark.kit
def test_the_profiles_name_exactly_the_harnesses_the_ticket_lets_skip_a_part():
    """hooks/hooks.json read through each profile fires claude-hook on the six
    harnesses the ticket lists, and only aider has no MCP client profile."""
    found = {key: surfaces(key) for key in HARNESSES}

    assert sorted(PROFILE) == sorted(HARNESSES)
    assert {key for key, each in found.items() if each.hook} == HOOKED
    assert {key for key, each in found.items() if not each.mcp} == ALLOWED["MCP halves of R1, R3, R7 and R9"]
    assert [unallowed(each) for each in found.values() if unallowed(each)] == []


@pytest.mark.kit
def test_a_part_recorded_unobservable_outside_the_list_is_caught():
    assert unallowed(Surfaces("claude-code", mcp=True, hook=False)) == ["claude-hook halves of R1 and R3"]
    assert unallowed(Surfaces("codex", mcp=False, hook=False)) == ["MCP halves of R1, R3, R7 and R9"]


@pytest.mark.kit
def test_the_probe_s_commands_come_from_the_page():
    rescore, verify = page_commands()

    assert rescore == f"crapkit rescore {GRADE} --gate" and verify == "crapkit verify"


@pytest.mark.kit
def test_the_template_is_the_probe_the_tables_describe():
    old, new = repos_keys()

    assert f"{GRADE}\t{old}\t{_pair(hand(TABLES['pardon'], PROBE)['marks'])[1]}" in repos.SIGNATURE_CARRY_MARKS
    assert repos.CLASSIFY_PY.startswith("def classify(a, b):") and new == "classify( a , b , c = None )"


# Each row with the value a planted table changes (the carried mark, a count,
# the merged value or the age; VERIFICATION.md section 2, class C) and the
# words the red row must name.
PLANTS = {
    "R1": ("pardon", PROBE, "marks", "7.0000", "7.5000", "7.5000", lambda t: wanted_r1(t, True, True)),
    "R2": ("pardon", RISEN, "ccn", "8", "9", "ccn 9", wanted_r2),
    "R3": ("pardon", TWIN, "functions", "classify( a , b , c = None )", "classify( z )", "classify( z )",
           lambda t: wanted_r3(t, True, True)),
    "R4": ("changes", REKEY, "counts", "0,0,1", "0,0,2", "2 re-keyed", wanted_r4),
    "R5": ("pardon", PROBE, "marks", "7.0000", "6.0000", "6.0000", wanted_r5),
    "R6": ("merge", MERGE_KEY, "merged", "6.0000", "6.5000", "6.5000", wanted_r6),
    "R7": ("burn_down", AGE_HISTORY, "value", " 400;", " 300;", "wanted 300", lambda t: wanted_r7(t, True)),
    "R8": ("prune_seed", PRUNE, "counts", "0,0,1,0,0", "0,0,2,0,0", "re-keyed 2", wanted_r8),
    "R9": ("brief", BRIEF, "ratchet_mark", "7.0", "6.5", "6.5", lambda t: wanted_r9(t, True)),
}


def planted(tmp_path: Path, table: str, case: str, column: str, old: str, new: str) -> dict:
    """A copy of the tables whose `table` row `case` has `old` replaced by `new` in `column`."""
    source = TABLES[table]
    lines = source.read_text(encoding="utf-8").splitlines(keepends=True)
    header = lines[0].rstrip("\n").split("\t")
    index = header.index(column)

    def plant(line: str) -> str:
        cells = line.rstrip("\n").split("\t")
        if case not in cells[:2] or old not in cells[index]:
            return line
        cells[index] = cells[index].replace(old, new, 1)
        return "\t".join(cells) + "\n"
    copy = tmp_path / source.name
    copy.write_text("".join(map(plant, lines)), encoding="utf-8", newline="")
    assert copy.read_text(encoding="utf-8") != source.read_text(encoding="utf-8"), f"{case}: nothing planted"
    return {**TABLES, table: copy}


@pytest.mark.kit
@pytest.mark.parametrize("row", sorted(PLANTS))
def test_each_row_turns_red_on_a_planted_value_and_names_it(tmp_path, row):
    """The row's expected values read off a planted table differ from what a
    run that matched the true table saw, and the difference names the value."""
    table, case, column, old, new, named, wanted = PLANTS[row]
    seen = wanted(TABLES)

    found = differences(seen, wanted(planted(tmp_path, table, case, column, old, new)))

    assert differences(seen, wanted(TABLES)) == []
    assert any(named in line for line in found), found


@pytest.mark.kit
def test_the_tables_read_twice_give_the_same_expected_values():
    """--repeat 2's offline half: the expected values do not depend on a run."""
    first = [wanted(TABLES) for *_, wanted in PLANTS.values()]

    assert first == [wanted(TABLES) for *_, wanted in PLANTS.values()]


@pytest.mark.kit
def test_a_carried_line_reads_back_as_the_sentence_the_table_gives():
    line = (f"crapkit gate: {GRADE} {carry_sentence(TABLES)}; a passing verify re-keys it, or run "
            f"{move_line(GRADE, *repos_keys())}")

    assert carried(line) == carry_sentence(TABLES)
    assert MOVE.search(line)[0] == move_line(GRADE, *repos_keys())
    assert keys_in(line) == sorted(repos_keys())


@pytest.mark.kit
def test_configured_server_replaces_codex_toml_table_instead_of_duplicating(box):
    profile = profiles.load("codex")
    first, second = box.root / "r1", box.root / "r3"
    configured_server(box, first, profile)
    configured_server(box, first, profile)
    server = configured_server(box, second, profile)
    parsed = tomllib.loads((box.home / ".codex" / "config.toml").read_text(encoding="utf-8"))

    assert parsed["check_for_update_on_startup"] is False
    assert server.args == ["mcp", "--repo", second.as_posix()]
    assert parsed["mcp_servers"]["crapkit"]["args"] == server.args


@pytest.mark.kit
def test_shell_text_propagates_lastexitcode_for_powershell_shells():
    command = f"crapkit rescore {GRADE} --gate"

    assert [shell_text(command, shell) for shell in ("powershell", "pwsh")] == [f"{command}\nexit $LASTEXITCODE"] * 2
    assert [shell_text(command, shell) for shell in ("bash", "sh")] == [command] * 2


# --- an upgrade row reads the state N-1 left --------------------------------------------------

ONE_STAMP = "# crapkit-analysis="
PER_SCOPE = "# crapkit-stamp=2 lizard=1.24.0\n#scope\tcalc\tanalysis python=13; coverage cc-only\n"


@dataclass
class StubBox:
    """A deploy sandbox whose `crapkit` calls `release` in-process while git
    runs inside the real sandbox."""
    inner: sandbox.Sandbox
    release: object

    @property
    def root(self) -> Path:
        return self.inner.root

    def commit_env(self) -> dict:
        return self.inner.commit_env()

    def run(self, argv: list[str], cwd=None, env=None, expect=None, **kwargs):
        if argv[0] == "crapkit":
            self.release(argv[1:], Path(cwd))
            step = Step(argv, str(cwd or self.root), 0, "", "", 0.0)
            assert expect is None or step.exit == expect, (argv, step)
            return step
        return self.inner.run(argv, cwd=cwd, env=env, expect=expect, **kwargs)

    def script(self, line: str, cwd=None, env=None, expect=None, **kwargs):
        return self.run(shlex.split(line), cwd=cwd, env=env, expect=expect, **kwargs)


def stub_box(where: Path, toolchain) -> StubBox:
    return StubBox(sandbox.make(where / "box", Transcript("stub"), toolchain=toolchain), stub_n1)


def ran(repo: Path, release: str) -> None:
    (repo / RUNS).parent.mkdir(exist_ok=True)
    (repo / RUNS).write_text(f"a run {release} wrote\n", encoding="utf-8")


def stub_n1(argv: list[str], repo: Path) -> None:
    """N-1: coverage writes its run; seed leaves the one-stamp file it reads as it is."""
    if argv == ["coverage"]:
        ran(repo, "N-1")


def per_scope(text: str) -> str:
    return "".join(PER_SCOPE if line.startswith(ONE_STAMP) else line for line in text.splitlines(keepends=True))


def stub_candidate(misreads: bool):
    """The candidate as R5 calls it: coverage writes a run, seed writes the
    per-scope stamp, a move renames one key. `misreads` plants a defect only
    N-1's state reaches: a move that takes the one-stamp line for none."""
    def release(argv: list[str], repo: Path) -> None:
        text = (repo / MARKS).read_text(encoding="utf-8")
        if argv == ["coverage"]:
            ran(repo, "the candidate")
        elif argv == ["ratchet", "seed"] or misreads:
            text = per_scope(text)
        if argv[:3] == ["ratchet", "move", "--function"]:
            path, old, new = argv[3:]
            text = text.replace(f"{path}\t{old}\t", f"{path}\t{new}\t")
        (repo / MARKS).write_bytes(text.encode("utf-8"))
    return release


def r5_after_the_upgrade(where: Path, toolchain, templates: Path, made_by_n1: bool, misreads: bool) -> list[str]:
    """R5's differences on a copy N-1 made before the upgrade, or on one the
    candidate checks out and seeds after it."""
    box = stub_box(where, toolchain)
    copies = Copies(box, templates, {"r5": 0})
    if made_by_n1:
        copies.under_n1()
    box.release = stub_candidate(misreads)
    return differences(observe_r5(Run(box, copies.templates, copies("r5"), surfaces(None))), wanted_r5(TABLES))


@pytest.mark.kit
def test_a_candidate_that_misreads_the_marks_n1_left_turns_the_upgrade_row_red(tmp_path, toolchain, templates):
    """An upgrade row's copy keeps N-1's one-stamp marks file, so a candidate
    that misreads that line fails R5 naming the value; a copy the candidate
    seeded after the upgrade hides the defect."""
    assert r5_after_the_upgrade(tmp_path / "planted", toolchain, templates, True, misreads=True) == [
        "sha256 after moving back: wanted True, saw False"]
    assert r5_after_the_upgrade(tmp_path / "sound", toolchain, templates, True, misreads=False) == []
    assert r5_after_the_upgrade(tmp_path / "reseeded", toolchain, templates, False, misreads=True) == []


@pytest.mark.kit
def test_a_copy_whose_n1_state_moved_before_its_row_is_refused(box, templates):
    copies = Copies(StubBox(box, stub_n1), templates, {"r5": 0})
    copies.under_n1()
    (copies.made["r5"][0] / MARKS).write_text("moved\n", encoding="utf-8")

    with pytest.raises(AssertionError, match="r5: the marks or runs N-1 left moved"):
        copies("r5")
