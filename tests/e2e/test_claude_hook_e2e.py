"""Protocol 1: a recorded PostToolUse payload on stdin, an exit code and the
advisory out, on stderr or as one line of JSON on stdout.

Each golden under tests/goldens/claude_hook/ carries a payload shaped the way a
live PostToolUse event arrives from one harness (Claude Code unless the case
names Copilot CLI, Cursor or VS Code), the fixture repo it was recorded
against, and the verdict it must draw. The test builds the repo, spawns the
real subcommand, and diffs. Nothing here reaches into the module.

Two rules hold across every case, so they are asserted on every case:

- stdout is empty unless the golden records the JSON a harness reads there.
  Claude Code parses stdout JSON on exit 0, so its cases and Copilot CLI's
  print nothing there; Cursor and VS Code read exit 2 as a deny or a block, so
  theirs carry the advisory as one JSON object on exit 0.
- the process runs from a directory that is not the repo. The root comes from
  the edited file's own path, never from cwd and never from
  ${CLAUDE_PROJECT_DIR}, which stays at the session root while an edit follows a
  worktree.
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

import crapkit
from conftest import child_env, cli_runner
from name_bytes import ANY_BYTE_NAMES

# The hook is a process Claude Code starts per edit: stdin payload, start
# time and PYTHONPATH shims all need the real child.
run_cli = cli_runner(spawn=True)

PY = sys.executable
GOLDENS = Path(__file__).resolve().parent.parent / "goldens" / "claude_hook"
GOLDENS_P2 = Path(__file__).resolve().parent.parent / "goldens" / "claude_hook_p2"
STEP_GOLDENS = Path(__file__).resolve().parent.parent / "goldens" / "step"

# ccn 2, under the ceiling of 6: what the fixture repos commit.
CLEAN = "def grade(n):\n    if n > 1:\n        return n + 1\n    return n\n"
_BRANCHES = "".join(f"    if n == {i}:\n        n += {i}\n" for i in range(1, 8))
# ccn 8, over it. lizard names it `sprawl( n )` and spans it 1 to 16.
BREACH = f"def sprawl(n):\n{_BRANCHES}    return n\n"
# The same function with its parameter list left open: lizard reports 0 functions.
BROKEN = f"def sprawl(n:\n{_BRANCHES}    return n\n"
COMMENTED = f"{BREACH}\n\n# a note\n"
COMMENT_EDITED = f"{BREACH}\n\n# a different note\n"

TOML = """[crapkit]
target = 6

[[scope]]
name = "calc"
paths = ["calc"]
languages = ["python"]
"""

MARK = ("# crapkit-analysis=5 lizard=1.24.0\n"
        "path\tlong_name\tcrap\n"
        "calc/grade.py\tsprawl( n )\t72.0000\n")
# ccn 7, one branch short of BREACH: what HEAD holds before a rise.
SEVEN = BREACH.replace("    if n == 7:\n        n += 7\n", "")
# BREACH with a comment inside the function, then that comment reworded.
NOTED = BREACH.replace("def sprawl(n):\n", "def sprawl(n):\n    # a note\n")
NOTE_EDITED = NOTED.replace("# a note", "# a different note")


def marks(value: str) -> str:
    """The marks file with one mark, `value`, on `sprawl( n )`."""
    return MARK.replace("72.0000", value)


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True,
                   text=True, encoding="utf-8")


def write(repo: Path, rel: str, text: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def commit(repo: Path) -> None:
    git(repo, "add", "-A")
    git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "base")


def init(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    git(repo, "init", "-q")


def measured(repo: Path, source: str = BREACH) -> None:
    """A repo crapkit measures, with the edit already landed on disk: the clean
    version is HEAD, the working tree holds `source`."""
    init(repo)
    write(repo, "crapkit.toml", TOML)
    write(repo, "calc/grade.py", CLEAN)
    commit(repo)
    write(repo, "calc/grade.py", source)


def fx_measured_breach(repo: Path) -> None:
    measured(repo)


def fx_broken_syntax(repo: Path) -> None:
    measured(repo, BROKEN)


def fx_no_toml(repo: Path) -> None:
    """A git repo with no crapkit.toml above the edited file."""
    init(repo)
    write(repo, "calc/grade.py", CLEAN)
    commit(repo)
    write(repo, "calc/grade.py", BREACH)


def fx_rebase_marker(repo: Path) -> None:
    measured(repo)
    write(repo, ".git/MERGE_HEAD", "0" * 40 + "\n")


def fx_worktree_git_file(repo: Path) -> None:
    """The parent checkout carries the toml; `wt/` is shaped like a linked
    worktree, with a `.git` FILE and no config of its own."""
    init(repo)
    write(repo, "crapkit.toml", TOML)
    write(repo, "calc/grade.py", CLEAN)
    commit(repo)
    write(repo, "wt/.git", f"gitdir: {repo.as_posix()}/.git/worktrees/wt\n")
    write(repo, "wt/calc/grade.py", BREACH)


def fx_unscoped_breach(repo: Path) -> None:
    init(repo)
    write(repo, "crapkit.toml", TOML)
    write(repo, "other/thing.py", CLEAN)
    commit(repo)
    write(repo, "other/thing.py", BREACH)


def fx_comment_only(repo: Path) -> None:
    init(repo)
    write(repo, "crapkit.toml", TOML)
    write(repo, "calc/grade.py", COMMENTED)
    commit(repo)
    write(repo, "calc/grade.py", COMMENT_EDITED)


def fx_untracked_breach(repo: Path) -> None:
    init(repo)
    write(repo, "crapkit.toml", TOML)
    write(repo, "calc/grade.py", CLEAN)
    commit(repo)
    write(repo, "calc/new.py", BREACH)


def fx_marked_breach(repo: Path) -> None:
    measured(repo)
    write(repo, "crapkit-ratchet.tsv", MARK)


def fx_marked_past_mark(repo: Path) -> None:
    """The measured_breach edit under a mark of 7.0: ccn 8 alone passes it."""
    measured(repo)
    write(repo, "crapkit-ratchet.tsv", marks("7.0000"))


def committed_marked(repo: Path, head: str, edited: str) -> None:
    """HEAD holds `head` and a mark of 10.0 on sprawl( n ); the working tree holds `edited`."""
    init(repo)
    write(repo, "crapkit.toml", TOML)
    write(repo, "crapkit-ratchet.tsv", marks("10.0000"))
    write(repo, "calc/grade.py", head)
    commit(repo)
    write(repo, "calc/grade.py", edited)


def fx_marked_rise(repo: Path) -> None:
    """ccn 7 at HEAD, 8 after the edit: the range 8 to 72 straddles 10.0."""
    committed_marked(repo, SEVEN, BREACH)


def fx_marked_comment_edit(repo: Path) -> None:
    """ccn 8 at HEAD and after the edit, which rewords a comment inside the function."""
    committed_marked(repo, NOTED, NOTE_EDITED)


def fx_bash_marked_rise(repo: Path) -> None:
    """The marked_past_mark tree, written just now, as a shell heredoc leaves it."""
    fx_marked_past_mark(repo)


def fx_measured_clean(repo: Path) -> None:
    """Everything committed: the tree a Bash command that wrote nothing leaves."""
    init(repo)
    write(repo, "crapkit.toml", TOML)
    write(repo, "calc/grade.py", CLEAN)
    commit(repo)


def fx_stale_breach(repo: Path) -> None:
    """The breach is dirty but OLD: written well before the command this event
    reports, which is what the mtime freshness window has to screen out."""
    measured(repo)
    stale = time.time() - 3600
    os.utime(repo / "calc" / "grade.py", (stale, stale))


def fx_unborn_staged_breach(repo: Path) -> None:
    """A new project after `git init` and `git add`: no commit yet."""
    init(repo)
    write(repo, "crapkit.toml", TOML)
    write(repo, "calc/grade.py", BREACH)
    git(repo, "add", "-A")


def fx_claimed_non_utf8_name(repo: Path) -> None:
    """Scope `src` takes src/caf\\xe9.py, a name in Latin-1 bytes that git
    names as it is stored. Only a file system that stores any byte holds it."""
    init(repo)
    write(repo, "crapkit.toml", TOML.replace('"calc"', '"src"'))
    write(repo, "src/grade.py", CLEAN)
    commit(repo)
    (repo / os.fsdecode(b"src/caf\xe9.py")).write_text(BREACH, encoding="utf-8", newline="\n")


def classify(signature: str, branches: int) -> str:
    """`def classify(SIGNATURE):` at ccn 1 + BRANCHES, 2 + 2 * BRANCHES lines long."""
    return (f"def classify({signature}):\n"
            + "".join(f"    if a == {n}:\n        return {n}\n" for n in range(branches)) + "    return b\n")


SIGNED = classify("a, b, c=None", 6)


def probed(repo: Path, edited: str) -> None:
    """The signature probe: a cc-only scope at ceiling 6 whose HEAD holds
    classify( a , b ) at ccn 7 under its seeded mark of 7.0000; the working
    tree holds `edited`."""
    init(repo)
    write(repo, "crapkit.toml", TOML + "coverage_optional = true\n")
    write(repo, "crapkit-ratchet.tsv", "# crapkit-analysis=5 lizard=1.24.0\n# crapkit-keys=1\n"
                                       "path\tlong_name\tcrap\n"
                                       "calc/grade.py\tclassify( a , b )\t7.0000\n")
    write(repo, "calc/grade.py", classify("a, b", 6))
    commit(repo)
    write(repo, "calc/grade.py", edited)


def fx_carried_mark(repo: Path) -> None:
    """Only the signature changed, so the mark carries to the new key."""
    probed(repo, SIGNED)


def fx_carried_rise(repo: Path) -> None:
    """The signature changed and a branch was added: ccn 8 against the carried 7.0."""
    probed(repo, classify("a, b, c=None", 7))


def fx_twin_ambiguity(repo: Path) -> None:
    """The edit left two functions with the new signature, so no mark carries."""
    probed(repo, f"{SIGNED}\n\n{SIGNED}")


# TypeScript ccn 7 (6 ifs + 1 base): breaches ceiling 6.
TS_CCN7 = (
    "export function classify(n: number): number {\n"
    "  if (n === 1) { return 1; }\n"
    "  if (n === 2) { return 2; }\n"
    "  if (n === 3) { return 3; }\n"
    "  if (n === 4) { return 4; }\n"
    "  if (n === 5) { return 5; }\n"
    "  if (n === 6) { return 6; }\n"
    "  return 0;\n"
    "}\n"
)
# TypeScript ccn 5 (4 ifs + 1 base): breaches ceiling 4 (web), passes ceiling 6.
TS_CCN5 = (
    "export function narrow(n: number): number {\n"
    "  if (n === 1) { return 1; }\n"
    "  if (n === 2) { return 2; }\n"
    "  if (n === 3) { return 3; }\n"
    "  if (n === 4) { return 4; }\n"
    "  return 0;\n"
    "}\n"
)
TS_TOML = '[crapkit]\ntarget = 6\n\n[[scope]]\nname = "src"\npaths = ["src"]\nlanguages = ["typescript"]\n'
WEB_TOML_4 = '[crapkit]\ntarget = 4\n\n[[scope]]\nname = "web"\npaths = ["src"]\nlanguages = ["typescript"]\n'
LIB_TOML_6 = '[crapkit]\ntarget = 6\n\n[[scope]]\nname = "lib"\npaths = ["lib"]\nlanguages = ["python"]\n'


def fx_walk_config_at_cwd(repo: Path) -> None:
    """crapkit.toml at repo root (TypeScript scope) with a ccn-7 heredoc write."""
    init(repo)
    write(repo, "crapkit.toml", TS_TOML)
    write(repo, ".gitignore", ".crapkit/\n")
    write(repo, "src/ok.ts", "export function ok(): number { return 1; }\n")
    commit(repo)
    write(repo, "src/a.ts", TS_CCN7)


def fx_walk_config_above_cwd(repo: Path) -> None:
    """crapkit.toml at repo root claiming web/; caller stands in web/."""
    init(repo)
    write(repo, "crapkit.toml",
          '[crapkit]\ntarget = 6\n\n[[scope]]\nname = "web"\npaths = ["web"]\nlanguages = ["typescript"]\n')
    write(repo, ".gitignore", ".crapkit/\n")
    write(repo, "web/ok.ts", "export function ok(): number { return 1; }\n")
    commit(repo)
    write(repo, "web/a.ts", TS_CCN7)


def fx_walk_config_only_below_cwd(repo: Path) -> None:
    """web/crapkit.toml only, no root config; Bash at repo top is silent while Edit advises."""
    init(repo)
    write(repo, "web/crapkit.toml", TS_TOML)
    write(repo, ".gitignore", ".crapkit/\n")
    write(repo, "web/src/ok.ts", "export function ok(): number { return 1; }\n")
    commit(repo)
    write(repo, "web/src/x.ts", TS_CCN7)


def fx_walk_root_and_nested_configs(repo: Path) -> None:
    """Root crapkit.toml (ceiling 6, lib/*.py) and web/crapkit.toml (ceiling 4, src/*.ts)."""
    init(repo)
    write(repo, "crapkit.toml", LIB_TOML_6)
    write(repo, "web/crapkit.toml", WEB_TOML_4)
    write(repo, ".gitignore", ".crapkit/\n")
    write(repo, "lib/ok.py", CLEAN)
    write(repo, "web/src/ok.ts", "export function ok(): number { return 1; }\n")
    commit(repo)
    write(repo, "lib/b.py", BREACH)
    write(repo, "web/src/a.ts", TS_CCN5)


def fx_walk_linked_worktree(repo: Path) -> None:
    """Real linked worktree at repo/wt (`.git` is a file) checked out from repo/main."""
    main_repo = repo / "main"
    init(main_repo)
    write(main_repo, "crapkit.toml", TS_TOML)
    write(main_repo, ".gitignore", ".crapkit/\n")
    write(main_repo, "src/ok.ts", "export function ok(): number { return 1; }\n")
    commit(main_repo)
    wt = repo / "wt"
    git(main_repo, "worktree", "add", "-q", str(wt))
    write(wt, "src/a.ts", TS_CCN7)


FIXTURES = {
    "carried_mark": fx_carried_mark,
    "carried_rise": fx_carried_rise,
    "twin_ambiguity": fx_twin_ambiguity,
    "measured_breach": fx_measured_breach,
    "broken_syntax": fx_broken_syntax,
    "no_toml": fx_no_toml,
    "rebase_marker": fx_rebase_marker,
    "worktree_git_file": fx_worktree_git_file,
    "unscoped_breach": fx_unscoped_breach,
    "comment_only": fx_comment_only,
    "untracked_breach": fx_untracked_breach,
    "marked_breach": fx_marked_breach,
    "marked_past_mark": fx_marked_past_mark,
    "marked_rise": fx_marked_rise,
    "marked_comment_edit": fx_marked_comment_edit,
    "bash_marked_rise": fx_bash_marked_rise,
    "measured_clean": fx_measured_clean,
    "stale_breach": fx_stale_breach,
    "unborn_staged_breach": fx_unborn_staged_breach,
    "claimed_non_utf8_name": fx_claimed_non_utf8_name,
    "walk_config_at_cwd": fx_walk_config_at_cwd,
    "walk_config_above_cwd": fx_walk_config_above_cwd,
    "walk_config_only_below_cwd": fx_walk_config_only_below_cwd,
    "walk_root_and_nested_configs": fx_walk_root_and_nested_configs,
    "walk_linked_worktree": fx_walk_linked_worktree,
}
# What a golden's `needs` asks of the machine: a name that is not UTF-8 is a
# file only where the file system stores any byte (not NTFS, not APFS).
NEEDS = {"any_byte_names": ANY_BYTE_NAMES}


def _goldens(directory: Path = GOLDENS) -> list[dict]:
    files = sorted(directory.glob("*.json"))
    assert files, f"no protocol goldens under {directory}"
    return [json.loads(p.read_text(encoding="utf-8")) for p in files]


CASES = _goldens(GOLDENS)
PARAMS = [pytest.param(g, id=g["case"], marks=[NEEDS[g["needs"]]] if "needs" in g else [])
          for g in CASES]
CASES_P2 = _goldens(GOLDENS_P2)
PARAMS_P2 = [pytest.param(g, id=g["case"], marks=[NEEDS[g["needs"]]] if "needs" in g else [])
             for g in CASES_P2]


def _resolved(value, repo: str):
    """`{REPO}` in a recorded payload, pointed at the repo this run built. The
    substitution happens after the JSON is parsed, so a Windows path's
    backslashes never have to survive an escape round trip."""
    if isinstance(value, str):
        return value.replace("{REPO}", repo)
    return _resolved_items(value, repo) if isinstance(value, (dict, list)) else value


def _resolved_items(value, repo: str):
    """A payload object or list with `{REPO}` resolved in every value under it:
    Cursor's `workspace_roots` is a list of paths."""
    if isinstance(value, dict):
        return {key: _resolved(item, repo) for key, item in value.items()}
    return [_resolved(item, repo) for item in value]


def _stdin_text(golden: dict, repo: str) -> str:
    """A recorded payload re-serialized, or the raw bytes a malformed case pins."""
    if "payload" in golden:
        return json.dumps(_resolved(golden["payload"], repo))
    return golden["stdin"].replace("{REPO}", repo)


def _child_overrides() -> dict:
    """The environment overrides that make a child import the crapkit this test imported, not an installed one."""
    src = str(Path(crapkit.__file__).resolve().parent.parent)
    inherited = os.environ.get("PYTHONPATH", "")
    return {"PYTHONPATH": os.pathsep.join(p for p in (src, inherited) if p),
            "CRAPKIT_OVERRIDE_REASON": None,
            "CLAUDE_PLUGIN_ROOT": None}


def run_hook(golden: dict, repo: Path, cwd: Path, *, env_extra=None) -> subprocess.CompletedProcess:
    return run_cli(cwd, *golden["argv"], stdin=_stdin_text(golden, str(repo)),
                   timeout=300, encoding="utf-8", errors="replace",
                   env_extra={**_child_overrides(), **(env_extra or {})})


def _built(golden: dict, tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    FIXTURES[golden["fixture"]](repo)
    return repo


@pytest.mark.parametrize("golden", PARAMS)
def test_the_recorded_payload_draws_the_recorded_verdict(golden: dict, tmp_path):
    done = run_hook(golden, _built(golden, tmp_path), tmp_path)

    assert done.stderr.splitlines() == golden["expect"]["stderr"], golden["why"]
    assert done.returncode == golden["expect"]["exit"], golden["why"]


@pytest.mark.parametrize("golden", PARAMS)
def test_stdout_carries_only_the_json_the_harness_reads(golden: dict, tmp_path):
    """Claude Code parses stdout JSON on exit 0, so a stray print there is a
    protocol break. The one thing stdout may carry is the single JSON object a
    Cursor or VS Code golden records."""
    done = run_hook(golden, _built(golden, tmp_path), tmp_path)

    expected = golden["expect"].get("stdout")
    if expected is None:
        assert done.stdout == ""
    else:
        assert done.stdout.count("\n") == 1 and json.loads(done.stdout) == expected


# --- import hygiene, and the store that is never opened ----------------------
#
# SnapshotStore.__init__ has no read-only path: it runs the schema script, seeds,
# and applies ALTER TABLE migrations, so a per-edit hook that touched a store
# would migrate it, and with two crapkit versions installed whichever fired first
# would rewrite the schema. It carries no busy timeout either, so a store the
# weekly job holds for ~56 minutes means an uncaught OperationalError and a
# multi-second stall PostToolUse shows nobody. These pin the module, not the
# behavior: an import added at module scope fails here before it can cost
# anything in the field.

_PROBE = ("import json, sys\n"
          "from crapkit.cli import main\n"
          "code = main(['claude-hook', '--protocol', sys.argv[1]])\n"
          "print(json.dumps({'code': code,\n"
          "                  'store': 'crapkit.store' in sys.modules,\n"
          "                  'lizard': 'lizard' in sys.modules,\n"
          "                  'analyze': 'crapkit.analyze' in sys.modules}))\n")


def _probe(repo: Path, rel: str, tmp_path: Path, protocol: str = "1") -> dict:
    """One run inside a fresh interpreter, reporting what it ended up holding."""
    payload = json.dumps({"hook_event_name": "PostToolUse", "tool_name": "Edit",
                          "cwd": str(repo), "tool_input": {"file_path": str(repo / rel)}})
    done = subprocess.run([PY, "-c", _PROBE, protocol], input=payload, cwd=tmp_path,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=300,
                          env=child_env(_child_overrides()))
    return json.loads(done.stdout.splitlines()[-1])


@pytest.mark.parametrize("protocol", ["1", "2"])
def test_a_no_toml_run_opens_no_store_and_imports_no_analysis_stack(tmp_path, protocol):
    """A stat on crapkit.toml is 0.058 ms and it comes before every crapkit
    import there is. Paying 38 ms of lizard for a repo crapkit does not measure
    is the store mistake again, cheaper."""
    repo = tmp_path / "repo"
    fx_no_toml(repo)

    assert _probe(repo, "calc/grade.py", tmp_path, protocol) == {
        "code": 0, "store": False, "lizard": False, "analyze": False}


def test_importing_the_hook_module_loads_no_gate_and_no_analysis(tmp_path):
    """The module scope stays stdlib-only: the gate module, step, the key and
    scope rules and lizard are imported inside the judging functions, so an edit
    in a repo crapkit never measures pays for none of them."""
    done = subprocess.run([PY, "-X", "importtime", "-c", "import crapkit.cli.claude_hook"], cwd=tmp_path,
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=300, env=child_env(_child_overrides()))
    imported = {line.rsplit("|", 1)[-1].strip() for line in done.stderr.splitlines() if "|" in line}

    assert done.returncode == 0, done.stderr
    assert "crapkit.cli.claude_hook" in imported, done.stderr
    assert imported & {"crapkit.gate", "crapkit.keys", "crapkit.universe", "crapkit.gitio", "crapkit.hook",
                       "crapkit.step", "lizard"} == set()


_STORE_PROBE = (
    "import json, sys\n"
    "import crapkit.store as _st\n"
    "counts = {'rw': 0, 'ro': 0}\n"
    "orig_init = _st.SnapshotStore.__init__\n"
    "orig_ro = _st.SnapshotStore.read_only.__func__\n"
    "def spy_init(self, *a, **kw):\n"
    "    counts['rw'] += 1\n"
    "    return orig_init(self, *a, **kw)\n"
    "def spy_ro(cls, *a, **kw):\n"
    "    counts['ro'] += 1\n"
    "    return orig_ro(cls, *a, **kw)\n"
    "_st.SnapshotStore.__init__ = spy_init\n"
    "_st.SnapshotStore.read_only = classmethod(spy_ro)\n"
    "from crapkit.cli import main\n"
    "code = main(['claude-hook', '--protocol', '1'])\n"
    "print(json.dumps({'code': code, 'rw': counts['rw'], 'ro': counts['ro'],\n"
    "                  'lizard': 'lizard' in sys.modules}))\n"
)


@pytest.mark.parametrize("fixture", [fx_measured_breach, fx_marked_past_mark, fx_marked_rise],
                         ids=["breach", "marked_past_mark", "marked_rise"])
def test_a_breach_run_opens_the_store_read_only_at_most_once_and_never_migrates_it(fixture, tmp_path):
    """A breach run opens the store read-only at most once and never migrates
    it: `SnapshotStore.__init__` is never called, and a legacy store's bytes
    stay identical."""
    import sqlite3

    repo = tmp_path / "repo"
    fixture(repo)
    db = repo / ".crapkit" / "crap.sqlite"
    db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE runs (id INTEGER PRIMARY KEY, commit_sha TEXT)")
    conn.commit()
    conn.close()
    before_bytes = db.read_bytes()

    payload = json.dumps({"hook_event_name": "PostToolUse", "tool_name": "Edit",
                          "cwd": str(repo), "tool_input": {"file_path": str(repo / "calc/grade.py")}})
    done = subprocess.run([PY, "-c", _STORE_PROBE], input=payload, cwd=tmp_path,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=300,
                          env=child_env(_child_overrides()))
    probed = json.loads(done.stdout.splitlines()[-1])

    assert probed["code"] == 2
    assert probed["lizard"] is True, "the analysis path did not actually run"
    assert probed["rw"] == 0, f"read-write SnapshotStore.__init__ was called: {probed}"
    assert probed["ro"] <= 1, f"SnapshotStore.read_only called more than once: {probed}"
    assert db.read_bytes() == before_bytes, "breach run modified a needs-migration store"


def _tree(repo: Path) -> dict:
    """Every file in the repo outside `.git` and `.crapkit/steps`, by content."""
    return {path.relative_to(repo).as_posix(): path.read_bytes()
            for path in sorted(repo.rglob("*"))
            if path.is_file()
            and ".git" not in path.relative_to(repo).parts
            and path.relative_to(repo).parts[:2] != (".crapkit", "steps")}


def _porcelain(repo: Path) -> str:
    return subprocess.run(["git", "status", "--porcelain"], cwd=repo, check=True,
                          capture_output=True, text=True, encoding="utf-8").stdout


@pytest.mark.parametrize("name", ["scoped_breach", "marked_past_mark", "marked_rise"])
def test_a_breach_run_leaves_the_repo_byte_identical(name, tmp_path):
    """Every tracked file and `git status --porcelain` output stay unchanged
    (when `.crapkit/` is gitignored), and writes land only under `.crapkit/steps/`."""
    golden = _case(name)
    repo = _built(golden, tmp_path)
    write(repo, ".gitignore", ".crapkit/\n")
    git(repo, "add", ".gitignore")
    git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "ignore")
    before_tree = _tree(repo)
    before_status = _porcelain(repo)

    done = run_hook(golden, repo, tmp_path)

    assert done.returncode == 2, "the run has to have done its work"
    assert _tree(repo) == before_tree
    assert _porcelain(repo) == before_status
    written = [p.relative_to(repo).as_posix() for p in sorted((repo / ".crapkit").rglob("*")) if p.is_file()]
    assert written and all(rel.startswith(".crapkit/steps/") for rel in written)
    assert not (repo / ".git" / "crapkit").exists()


def test_unignored_crapkit_shows_only_untracked_crapkit_dir(tmp_path):
    """A config root whose `.gitignore` does not list `.crapkit/` shows the same
    untracked `.crapkit/` that `crapkit coverage` leaves there, and nothing else."""
    golden = _case("scoped_breach")
    repo = _built(golden, tmp_path)
    before_status = _porcelain(repo)

    done = run_hook(golden, repo, tmp_path)

    assert done.returncode == 2
    assert _porcelain(repo) == before_status + "?? .crapkit/\n"


def test_protocol_1_repeats_identical_advisory_on_three_edits(tmp_path):
    """Under protocol 1, the same Edit payload sent 3 times prints 3 identical
    advisories (0.8.1's behavior, kept for one release)."""
    golden = _case("scoped_breach")
    repo = _built(golden, tmp_path)

    runs = [run_hook(golden, repo, tmp_path) for _ in range(3)]

    assert [r.returncode for r in runs] == [2, 2, 2]
    assert runs[0].stderr == runs[1].stderr == runs[2].stderr
    assert runs[0].stderr.splitlines() == golden["expect"]["stderr"]


def test_upgrade_from_081_leaves_git_dir_memory_unused_and_hook_succeeds(tmp_path):
    """An upgrade from 0.8.1 leaves `<git dir>/crapkit/claude-hook/` unused, and
    the first 0.9.0 hook run succeeds without failing on it."""
    golden = _case("scoped_breach")
    repo = _built(golden, tmp_path)
    legacy = repo / ".git" / "crapkit" / "claude-hook" / "6f8a1d2e-0b3c-4d5e-8f90-1a2b3c4d5e6f" / "old"
    legacy.parent.mkdir(parents=True)
    legacy.write_text("0" * 64, encoding="ascii")

    done = run_hook(golden, repo, tmp_path)

    assert done.returncode == 2
    assert legacy.read_text(encoding="ascii") == "0" * 64
    assert (repo / ".crapkit" / "steps" / "6f8a1d2e-0b3c-4d5e-8f90-1a2b3c4d5e6f.json").is_file()


def test_a_touch_after_a_bash_advisory_repeats_nothing_in_the_next_process(tmp_path):
    """Step state outlives the process that wrote it, under `.crapkit/steps/`:
    a second Bash event in the same session, after a touch that moved no byte,
    is silent, and tracked files stay byte-identical."""
    golden = _case("bash_written_breach")
    repo = _built(golden, tmp_path)
    before = _tree(repo)
    first = run_hook(golden, repo, tmp_path)
    grade = repo / "calc" / "grade.py"
    stale = time.time() - 60
    os.utime(grade, (stale, stale))
    os.utime(grade, None)

    again = run_hook(golden, repo, tmp_path)

    assert (first.returncode, again.returncode, again.stderr) == (2, 0, "")
    assert _tree(repo) == before
    assert (repo / ".crapkit" / "steps" / "6f8a1d2e-0b3c-4d5e-8f90-1a2b3c4d5e6f.json").is_file()
    assert not (repo / ".git" / "crapkit").exists()


# --- latency -----------------------------------------------------------------
#
# Two tiers. The hard one is an absolute wall-clock ceiling CI enforces on a
# machine whose speed nobody controls: it catches a hook that hangs, shells out
# per function, or opens the store.
#
# The strict one is the real budget, and it is measured ABOVE `python -c pass`
# rather than as an absolute. The design's own floor table is why: interpreter
# startup is 29.3 ms of a 40.4 ms no-toml run there, so an absolute number pins
# the machine's Python far more than it pins this code. Above the floor, the
# same numbers say what the code actually owns, and a module-level import added
# to claude_hook.py or a command family imported at parser-build time moves them
# immediately.

_STRICT = pytest.mark.skipif(os.environ.get("CRAPKIT_STRICT_TIMING") != "1",
                             reason="strict latency budget: set CRAPKIT_STRICT_TIMING=1")
# name -> (absolute hard ceiling, milliseconds allowed above the interpreter floor).
# marked_rise reads the marks file and the HEAD blob on top of the breach path,
# so it gets 50 ms more above the floor than scoped_breach.
BUDGETS = {"no_toml": (500.0, 40.0), "scoped_breach": (2000.0, 140.0), "marked_rise": (2000.0, 190.0)}
BUDGETS_P2_ONLY = {"session_start_no_toml": (500.0, 40.0)}
ALL_BUDGETS = {**BUDGETS, **BUDGETS_P2_ONLY}
BUDGET_CASES = [
    *((name, protocol) for name in sorted(BUDGETS) for protocol in ("1", "2")),
    *((name, "2") for name in sorted(BUDGETS_P2_ONLY)),
]


def _case(name: str, protocol: str = "1") -> dict:
    pool = CASES_P2 if protocol == "2" else CASES
    return next(g for g in pool if g["case"] == name)


def _best_ms(call, reps: int = 5) -> float:
    """Best of `reps` after one warming call. The fastest run is the one the
    machine was not doing something else during; a median carries whatever else
    the box was up to."""
    call()
    runs = []
    for _ in range(reps):
        start = time.perf_counter()
        call()
        runs.append((time.perf_counter() - start) * 1000)
    return min(runs)


def _warm_ms(name: str, tmp_path: Path, protocol: str = "1") -> float:
    golden = _case(name, protocol)
    repo = _built(golden, tmp_path)
    return _best_ms(lambda: run_hook(golden, repo, tmp_path, env_extra=_timing_overrides()))


def _timing_overrides() -> dict:
    """Measure shipped startup cost; golden cases separately collect coverage."""
    return {key: None for key in os.environ if key.startswith(("COVERAGE_", "COV_CORE_"))}


def _floor_ms() -> float:
    """What a spawned interpreter costs here before crapkit exists at all."""
    return _best_ms(lambda: subprocess.run([PY, "-c", "pass"], capture_output=True,
                                           timeout=300, env=child_env(_timing_overrides())))


# A box whose bare interpreter needs this long to start is busy with something
# else, and an absolute ceiling then measures that something: 666 ms against the
# 500 ms ceiling while another repository's coverage ran beside the suite. The
# design's floor is 29.3 ms. CI is never excused, since its runners are the
# machines the hard ceiling was written for.
_SATURATED_FLOOR_MS = 250.0


def _excuse_a_saturated_box() -> None:
    if os.environ.get("CI"):
        return
    floor = _floor_ms()
    if floor > _SATURATED_FLOOR_MS:
        pytest.skip(f"python -c pass took {floor:.0f} ms to start here against a design floor of "
                    "29.3 ms: this box is too busy to measure a wall-clock ceiling, and CI enforces it")


def _budget_miss(name: str, warm: float, hard: float, floor: float) -> str:
    """What a miss says: the warm figure, the ceiling, and the bare interpreter's
    start on the same box, so a reader can tell whether Python or the hook moved."""
    return (f"{name}: warm path {warm:.2f} ms against the {hard:.0f} ms ceiling; "
            f"python -c pass took {floor:.2f} ms here in the same test")


# Shared macOS CI runners (3 vCPUs under xdist) stretch interpreter+import wall
# time by ~1.5x over Linux/Windows; keep the 500 ms ceiling elsewhere and still
# catch hangs, store opens, or heavy-import regressions on macOS CI.
_MACOS_CI_MULTIPLIER = 1.5


def _ci_ceiling(hard: float) -> float:
    if os.environ.get("CI") and sys.platform == "darwin":
        return hard * _MACOS_CI_MULTIPLIER
    return hard


@pytest.mark.parametrize("name,protocol", BUDGET_CASES, ids=[f"{n}-p{p}" for n, p in BUDGET_CASES])
def test_the_warm_path_stays_inside_the_ci_budget(name: str, protocol: str, tmp_path):
    hard = _ci_ceiling(ALL_BUDGETS[name][0])
    _excuse_a_saturated_box()

    warm = _warm_ms(name, tmp_path, protocol)

    assert warm < hard, _budget_miss(name, warm, hard, _floor_ms())


def test_macos_ci_ceiling_adds_runner_margin_only_on_darwin_ci(monkeypatch):
    monkeypatch.setenv("CI", "true")
    monkeypatch.setattr(sys, "platform", "darwin")
    assert _ci_ceiling(500.0) == 750.0

    monkeypatch.setattr(sys, "platform", "linux")
    assert _ci_ceiling(500.0) == 500.0

    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(sys, "platform", "darwin")
    assert _ci_ceiling(500.0) == 500.0


def test_a_budget_miss_names_the_warm_figure_the_ceiling_and_the_floor():
    """A miss of 503.36 ms against 500 said only that, so nobody could tell a
    slow interpreter from a slow hook."""
    said = _budget_miss("no_toml", 503.36, 500.0, 41.5)

    assert ("503.36 ms" in said, "500 ms ceiling" in said, "python -c pass took 41.50 ms" in said) == (
        True, True, True)


def test_a_saturated_box_is_excused_from_the_wall_clock_ceiling(monkeypatch):
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(sys.modules[__name__], "_floor_ms", lambda: 600.0)

    with pytest.raises(pytest.skip.Exception, match="600 ms"):
        _excuse_a_saturated_box()


def test_ci_is_never_excused_from_the_wall_clock_ceiling(monkeypatch):
    monkeypatch.setenv("CI", "true")
    monkeypatch.setattr(sys.modules[__name__], "_floor_ms", lambda: 600.0)

    _excuse_a_saturated_box()


def test_a_quiet_box_is_held_to_the_wall_clock_ceiling(monkeypatch):
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.setattr(sys.modules[__name__], "_floor_ms", lambda: 31.0)

    _excuse_a_saturated_box()


@_STRICT
@pytest.mark.parametrize("name,protocol", BUDGET_CASES, ids=[f"{n}-p{p}" for n, p in BUDGET_CASES])
def test_the_warm_path_costs_little_more_than_starting_python(name: str, protocol: str, tmp_path):
    """no_toml and session_start_no_toml: a stdlib-only module scope and upward
    stat calls before any crapkit import, so an unmeasured repo pays for the
    interpreter and almost nothing else. scoped_breach: the scoped `git diff`
    started before the lizard import and finishing inside it, and the ratchet
    answered off the TSV's own lines rather than through 40,303 parsed entries.
    marked_rise: that path, plus the one `git cat-file --batch` that reads the
    HEAD blob.
    """
    _, allowed = ALL_BUDGETS[name]
    floor = _floor_ms()

    work = tmp_path / f"p{protocol}"
    work.mkdir()
    assert _warm_ms(name, work, protocol) - floor < allowed


# --- protocol 2: goldens, exit-0 context JSON, and 3-step session parity ------

def test_protocol_2_goldens_cover_every_protocol_1_golden():
    p1_names = sorted(p.name for p in GOLDENS.glob("*.json"))
    p2_names = sorted(p.name for p in GOLDENS_P2.glob("*.json"))

    assert set(p1_names) <= set(p2_names)


@pytest.mark.parametrize("golden", PARAMS_P2)
def test_protocol_2_golden_draws_exit_0_and_step_packet_json(golden: dict, tmp_path):
    """Every protocol-2 golden exits 0 (never 2); advice and unjudged cases print
    the two-key additionalContext JSON matching the step golden packet byte for byte,
    and silent/refusal cases print empty stdout."""
    done = run_hook(golden, _built(golden, tmp_path), tmp_path)

    assert done.returncode == 0, golden["why"]
    assert done.stderr.splitlines() == golden["expect"]["stderr"], golden["why"]
    expected = golden["expect"].get("stdout")
    if expected is None:
        assert done.stdout == "", golden["why"]
    else:
        assert done.stdout.count("\n") == 1, golden["why"]
        actual = json.loads(done.stdout)
        assert actual == expected, golden["why"]
        if "step_golden_txt" in golden:
            step_text = (STEP_GOLDENS / golden["step_golden_txt"]).read_text(encoding="utf-8").rstrip("\n")
            assert actual["additionalContext"] == step_text
            assert actual["hookSpecificOutput"]["additionalContext"] == step_text

def test_protocol_2_claude_code_breach_exits_0_with_step_packet_json_on_stdout(tmp_path):
    """Protocol 2 answers Claude Code on exit 0 with the two-key JSON object on
    stdout whose additionalContext matches `crapkit step`'s packet byte for byte."""
    p1 = _case("scoped_breach")
    repo_hook = _built(p1, tmp_path / "hook")
    repo_step = _built(p1, tmp_path / "step")
    p2 = {**p1, "argv": ["claude-hook", "--protocol", "2"]}

    done = run_hook(p2, repo_hook, tmp_path / "hook")
    step_done = run_cli(repo_step, "step", "--session", p1["payload"]["session_id"],
                        "--path", "calc/grade.py", timeout=300, encoding="utf-8",
                        errors="replace", env_extra=_child_overrides())

    assert (done.returncode, done.stderr) == (0, "")
    assert step_done.returncode == 0
    assert done.stdout.count("\n") == 1
    obj = json.loads(done.stdout)
    expected_text = step_done.stdout.rstrip("\n")
    assert obj == {
        "additionalContext": expected_text,
        "hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": expected_text},
    }


def test_protocol_2_three_step_session_matches_crapkit_step_session(tmp_path):
    """The 3-step session golden from protocol-2-step-04 sent through
    `claude-hook --protocol 2` produces the same three packets as `crapkit step --session`."""
    import shutil

    step_goldens = Path(__file__).resolve().parent.parent / "goldens" / "step"
    demo_fixture = Path(__file__).resolve().parent.parent.parent / "tools" / "demo" / "fixture"
    golden = json.loads((step_goldens / "session_3_steps.json").read_text(encoding="utf-8"))
    session = golden["session"]
    rel = golden["path"]

    def make_demo(dest: Path) -> tuple[Path, str]:
        shutil.copytree(demo_fixture, dest)
        write(dest, "crapkit.toml", TOML)
        write(dest, ".gitignore", ".crapkit/\n")
        git(dest, "init", "-q", "-b", "main")
        commit(dest)
        return dest, (dest / rel).read_text(encoding="utf-8")

    def sprawl(branches: int) -> str:
        body = "".join(f"    if n == {i}:\n        n += {i}\n" for i in range(1, branches + 1))
        return f"def sprawl(n):\n{body}    return n\n"

    repo_hook, base = make_demo(tmp_path / "hook_demo")
    repo_step, _ = make_demo(tmp_path / "step_demo")
    for item in golden["steps"]:
        source = base + "\n" + sprawl(item["branches"])
        write(repo_hook, rel, source)
        write(repo_step, rel, source)
        payload = {
            "session_id": session,
            "cwd": str(repo_hook),
            "hook_event_name": "PostToolUse",
            "tool_name": "Edit",
            "tool_input": {"file_path": str(repo_hook / rel)},
            "tool_response": {"filePath": str(repo_hook / rel), "success": True},
        }
        hook_done = run_cli(tmp_path, "claude-hook", "--protocol", "2",
                            stdin=json.dumps(payload), timeout=300, encoding="utf-8",
                            errors="replace", env_extra=_child_overrides())
        step_done = run_cli(repo_step, "step", "--session", session, "--path", rel,
                            timeout=300, encoding="utf-8", errors="replace",
                            env_extra=_child_overrides())

        assert (hook_done.returncode, hook_done.stderr) == (0, ""), item["label"]
        assert step_done.returncode == 0, item["label"]
        obj = json.loads(hook_done.stdout)
        expected_text = step_done.stdout.rstrip("\n")
        assert obj == {
            "additionalContext": expected_text,
            "hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": expected_text},
        }, item["label"]
