# crapkit for agents

crapkit scores every function as CRAP = ccn^2 x (1 - cov)^3 + ccn and refuses to let
that score get worse. This file is the working contract for agents. Command, config
and output reference lives in [README.md](README.md); this file does not repeat it.

Two audiences, two sections. Read the one that matches the repo you are in:

- **[Burning down debt in your repo](#burning-down-debt-in-your-repo)**: you are an
  agent working in a repo that has crapkit wired up.
- **[Contributing to crapkit](#contributing-to-crapkit)**: you are changing crapkit
  itself.

Every command below runs as `crapkit <sub>` (console script) or
`python -P -m crapkit <sub>`. Every subcommand takes `--repo PATH`; without it the root is the
nearest `crapkit.toml` at or above the working directory
(docs/adr/0002-configuration-is-found-upward-nearest-wins.md), except `claude-hook`, which
reads its root from the hook payload on stdin. A leading `~` in PATH is your home directory
even where no shell expands it: cmd.exe, or an MCP client's `args`.

---

# Burning down debt in your repo

The loop is five steps, and the first one is a payload. Run them in order, one item at a
time.

    crapkit brief PATH "FUNCTION" --json    # 1. the packet
    <edit>                                  # 2. decompose or add tests
    <commands.gate>                         # 3. gate the edit
    <commands.scoped_tests>                 # 4. the owning scope's tests
    <commands.verify>                       # 5. the verdict

Steps 3 to 5 are strings the packet hands you. `commands.gate`, `commands.scoped_tests`
and `commands.verify` come back filled in for this file and this scope; run them as
given rather than retyping them, which is how a lane flag or a scope's own test template
gets dropped. They are spelled as the console script (`crapkit rescore PATH --gate`),
which is the spelling that resolves from an activated venv on Windows: bare `python`
there can reach the WindowsApps stub or the base interpreter the venv wraps. A packet
built under uvx spells them `uvx crapkit ...`, because uvx puts no `crapkit` on PATH.

`commands.refresh` is the fourth string: it creates a `coverage` run.
Automatic reuse requires the same clean HEAD and unchanged configuration,
environment, crapkit version and coverage/JUnit bytes, or, for a lane that lists its `inputs`, no
change under those paths, its lane table or its `env` since the artifact's commit;
every other lane reruns. That is what
`stale: true` (or `null`) and a `scored_changes` other than `0` ask for. Nothing else answers
them: `stale` clears to `false` and `scored_changes` falls to `0` together only when a run
records the content on disk now. `commands.refresh_writes_run: true` marks that ledger write.
The other commands can still write caches or test artifacts; the field does not
promise filesystem read-only execution.

`PATH` and `FUNCTION` come from `crapkit next-item --claim`, or from one entry of a
`crapkit brief --batch N --json` an orchestrator already ran.

Read commands need a run in the store and exit 1 with the command that makes one when
there is none (`next-item` and `brief` say `no scored run in <root> - run \`crapkit
coverage\` first`; `worklist` says `no run with rows`, and every one of them says
`no snapshot` when `.crapkit/crap.sqlite` does not exist). Run what the message names,
then retry.

## 1. The packet

    crapkit brief calc/grade.py "curve( scores , mode , floor , ceiling , skip_none )" --json

One call, and the session holds everything the edit needs. Do not open the file first,
do not grep for callers, do not run `git log`: the payload already carries the
function's own text, every function in the file, the churn, the coupled files, the
twins, the ceiling the edit is judged against, and the commands for steps 3 to 5. Read
the packet, then edit. Field-by-field semantics live in
[docs/agent-json.md](docs/agent-json.md#brief); these are the ones that change what you
do next.

| Field | What you do with it |
|---|---|
| `source` | the function's own text, `start` to `end`. Edit from this, not from a fresh read |
| `handle` | the name to pass back to `brief`, `explain` and `claims release`. It survives your own edit; `start` does not |
| `remedy` | `decompose`, `split-lines`, `add-tests`, `run-coverage` or `ok`, at the top level: the same verdict `next-item` prints |
| `est_splits`, `est_uncovered_paths` | the same two budget numbers `next-item` prints, out of the same code; `est_uncovered_paths` is `null` when nothing measured the row (`est_splits` keeps its value) |
| `params` | its parameters in order, each `{name, type}`, so a new test can call it without opening the file |
| `notes` | the repo's and the scope's house rules, carried in from crapkit.toml |
| `gate_rule` | `ceiling` is the number step 3 judges ccn against; `binds` is the gate's scope rule as one fixed sentence: print it, do not branch on it |
| `ratchet_mark`, `carried_from` | the mark the gate judges this function by, also `gate_rule.ratchet_mark`. A `carried_from` key means a signature edit carried the mark from that key: it is your debt, not new debt, and a passing verify re-keys it |
| `commands` | the literal strings for steps 3, 4 and 5 (including `step_coverage` when configured), plus `refresh` and `refresh_writes_run` |
| `scored_changes` | how many files the run scored hold other content now, your own edits included. Anything but `0`, `null` included: run `commands.refresh` before trusting `cov` or `source` |
| `stale` | `true` when at least one file the run scored holds other content now, `false` when none does, `null` when crapkit cannot tell (git failed or the run recorded no content); always agrees with `scored_changes` |
| `file_functions`, `file_totals` | the siblings an extracted helper lands beside, and the file's rollup |
| `regrowth` | `regrown: true` says an earlier decomposition of this function did not hold |
| `attempts` | every claim already taken on it, oldest first. Not empty: read `regrowth.history` before repeating their split |
| `coupling` | files that keep landing in the same commits: edit them in this session or not at all. `is_test: true` marks a test file, by directory or by runner naming convention |
| `duplication_twins` | near-duplicates. `contained: true` means one already fits inside the other, so one can call the other |
| `uncovered_lines` | the exact lines to cover, same null-vs-`[]` contract as next-item |

### Naming the function

`NAME` takes five forms and they all resolve to the same row:

- the long name next-item printed, passed verbatim
- the bare identifier (`curve`)
- the function's start line (`67`)
- the ordinal handle on a function with no name (`"(anonymous)#2"`)
- the twin selector on a name one file gives to several functions (`"__post_init__#2"`)

Exact first: a NAME that IS a function's long name or bare identifier resolves to that
function alone, even when other names contain it: `route` is `route`, never
`route_chain`. A NAME that names no function falls back to a substring search, so a
half-remembered fragment still finds what holds it. `brief` and `explain` run the same
rule on the same string, and both read a start line or an `(anonymous)#N` handle off the
newest trusted run: a failed verify taken after it holds other positions. When that run
dropped the file, `brief` refuses it and `explain` reads the newest trusted run that
still holds it.

A name that two functions answer to exits 1 and lists the candidates. Pass the long
name or the start line instead:

    crapkit: 'render' in calc/report.py is ambiguous - candidates: render( counts , width , header , sort_desc ), render( self , rows )

A function lizard could not name shows as `(anonymous)` in every payload, and every
anonymous function in one file prints that same string. Its `handle` is the ordinal
form: `(anonymous)#2` is the file's second anonymous function counting from the top,
whatever line it sits on. Prefer it over the start line, which your own edit moves:
extract a helper above line 41 and `crapkit brief calc/report.py 41 --json` opens
something else, while `"(anonymous)#2"` still opens the callback you claimed. `brief`,
`explain` and `claims release` all take it. An ordinal past the end exits 1 and lists
the handles the file does hold:

    crapkit: no (anonymous)#5 in calc/report.py in the latest scored run - it holds: (anonymous)#1, (anonymous)#2

One file can also give one name to several NAMED functions: several dataclasses each
with a `__post_init__`, both arms of an `#ifdef` fork. A bare name resolves to the worst
of them, which is the one the queue ranks, in `brief`, `explain` and
`get_function_history` alike. `NAME#2` selects the second in file order and
`NAME#3` the third, the same ordinals the ratchet keys their marks on, so the mark in a
packet is the mark on the function that packet opened. An ordinal past the last twin
exits 1:

    crapkit: no __post_init__#5 in calc/iso_cost.py in the latest scored run - it holds 2 function(s) named '__post_init__'

### One call for a batch of packets

    crapkit brief --batch 5 --json

`{"schema": 2, "status": ..., "exit": ..., "run_id": ..., "commit": ..., "stale": ..., "scored_changes": ..., "commands": {"refresh": ...}, "packets": [...]}`: the top N
of the queue as N packets, `crap` descending, built from one read of the store, the
churn log and the ratchet file. Hand one packet to one session. A function another
session holds under `next-item --claim` is skipped, as `next-item` skips it, and the
envelope then carries `skipped_claimed`, the count of rows a claim hid.

## 2. Do the work

Everything here reads off the packet: `remedy` says which branch you are on, `source` is
what you are editing, `gate_rule.ceiling` is the number to land under.

- `remedy: decompose`: extract helpers until every piece sits at or under `target`.
  Comprehension `for`/`if`, ternaries, and `and`/`or` all count toward ccn. Exactly the
  target passes, one over does not. `file_functions` is what the file already holds, so
  a new helper does not collide with a name that is there. Run the scope's tests before
  the first extraction and after each one, and give each helper a decision of its own: a
  helper that only forwards its arguments moves the number and leaves the risk where it
  was.
- `remedy: add-tests`: write the failing test first, at the public seam, then cover the
  lines `uncovered_lines` names. `params` gives the call signature. Each test asserts
  what the lines it runs decide; a test that only runs them raises coverage and catches
  nothing.
- `remedy: split-lines`: another function shares this one's source lines, so coverage
  cannot tell them apart and the score stays at uncovered whatever you test. Put each
  definition on its own lines, then `crapkit coverage`. The next run says whether tests
  are still owed. A Python def whose body starts on the line its signature ends gets
  the same remedy under a coverage.py lane: coverage.py reads that body as the `def`
  statement, which runs at import, so it cannot see a call. That covers a one-line
  def and a body on the last line of a signature that spans several lines. Move the
  body to its own line after the signature.
- New file: `rescore --gate` gates it in full (every function, with an `untracked`
  warning on stderr) because git diff cannot scope it. `git add` it so later runs judge
  only your edits; the pre-commit hook only ever sees staged content.
- A pragma or an omit edit is not a fix. `# pragma: no cover`, an `istanbul`, `c8` or
  `v8` ignore comment, or a path added to coverage's omit list takes lines out of the
  count, so the score drops and no test runs them. verify lists each suppression
  comment the change adds as a `SUPPRESSION` line, and the reviewer reads it there.
  Use one only for a line no test can reach, such as `if TYPE_CHECKING:`.

## 3. Gate the edit

    crapkit rescore calc/grade.py --gate      # commands.gate, verbatim

Prints the rescored table on stdout (`--json` for one object), violations on stderr:

    crapkit gate: 1 rescored function(s) exceed the CRAP ceiling of 6:
      GATE  crap    132.0  ccn  11 cov 0%  calc/grade.py:54  curve( scores , mode , floor , ceiling , skip_none )  -> decompose

Three rules decide what it judges:

- **Scope**: only functions whose text changed against HEAD, index included. Untouched
  legacy functions in the same file are not judged.
- **Metric**: ccn against the file's scope ceiling, coverage ignored. Same question the
  pre-commit hook asks.
- **Pardon**: a function carrying a ratchet mark it has not exceeded passes. Push it
  past its mark and it fails here, ahead of verify's exit 6. The commit hook sees no
  coverage and refuses it only once its staged ccn alone passes the mark, so
  `rescore --gate` still fails first. Verify keeps exit 7 for a mark that rose in a
  function the diff never touched.
  A function whose signature changed passes while exactly one mark in its file shares
  its bare name and its CRAP stays at or under that mark: stderr prints one
  `crapkit gate: ... carries the mark ...` line. Twins, or several candidates for the
  name, exit 6 and print the `crapkit ratchet move --function` command that ends it.
  The marks file is read only when a changed function is over its ceiling, so a clean
  gate never reports a marks file it cannot parse; the next gate that breaches does.

| Exit | Meaning | Next action |
|---|---|---|
| 0 | every changed function is at or under its ceiling | go to step 4 |
| 6 | the listed functions are over, or an `UNREAD` line names a changed file no reader could read | decompose them, or change what the unread file's reason names; rerun |

Exit 0 is not a verify. `rescore` overlays fresh complexity on the last run's stale
coverage and writes no run, so a new function at exactly the ceiling with no tests
passes here and still fails verify on CRAP. In a repo that turned per-step coverage on
with `[crapkit.step_coverage]`, `crapkit step-coverage` flags that function with
`add-tests` between the gate and verify; in a repo without `[crapkit.step_coverage]`,
nothing measures coverage between the two.

`--coverage PATH` closes that gap before verify. Run the tests you choose for your
change with the lane's own coverage flags, then hand their artifact over:

    crapkit rescore calc/grade.py --coverage scoped.json --gate

The parser of the lane that measures the file's scope reads the artifact, and the
gate then judges CRAP against the ceiling, as verify does, with the same selection
and the same pardon. It needs no run in the store. Part of the suite covers no more
than the whole, so the CRAP here is an upper bound on verify's: a function this
passes cannot fail verify on coverage. Choosing the tests stays with you. A function
whose only covering test sits outside your selection reads over the ceiling, a false
alarm and never a missed failure: widen the selection, not the ceiling.

## 4. Run the owning scope's tests

    crapkit test-scoped calc/grade.py   # commands.scoped_tests, verbatim

`commands.scoped_tests` calls `crapkit test-scoped` with the packet's literal file.
That command selects the owning scope's `[crapkit.scoped_tests]` template and runs
it from the project root with the inherited environment. Packet commands quote
special filenames for the host shell; run the string verbatim. The exit codes
below apply to both packet commands and direct `test-scoped` calls.

`commands.scoped_tests` is `null` when this scope declares no template, and then there
is no step 4 to run: go to step 5. `crapkit doctor` warns about every scope a lane
measures with no template behind it, which is the gap to close.

In a repo that turned per-step coverage on (`[crapkit.step_coverage]`), the packet also
carries `commands.step_coverage` (`crapkit step-coverage FILE`), quoted the same way: run
it verbatim to measure the step before `verify`. It is `null` (with no note key) when the
scope declares no template. While the measured files keep those bytes, the step packet
(`crapkit step` and the host hooks) shows that step's coverage (`coverage: step`, each
function's `cov`, and its uncovered changed lines or `no test loads this file`) without
running a measurement itself; once a measured file changes, or when no current answer
exists, the step packet keeps last-run coverage and names `crapkit step-coverage`.

This needs one template per scope in crapkit.toml. `crapkit init` writes the block at the
end of the file, one entry per scope it found under a comment line naming the form it
chose (`{files}` only where the scope's own paths hold a test file, the whole-suite form
otherwise): live for a scope whose runner a detected lane already proves, commented for
the rest, so uncommenting is usually the whole job.
Every python line it writes names one launcher, the commented lane template included, so
on a repo whose lockfile pins uv what you uncomment reads `uv run python -m pytest ...`
and binds to the environment the repo pins:

    [crapkit.scoped_tests]
    # calc: no test file under calc/, so the whole suite runs, from tests/
    calc = "python -m pytest tests -q -p no:cacheprovider"

- Key is the `name` of a `[[scope]]`. Value is a shell command.
- crapkit routes each file you name to the scope whose `paths` entry matches deepest,
  substitutes `{files}` with that scope's files (each double-quoted, in the order you
  passed them), and runs one command per scope, scopes in name order.
- A file only routes if it sits under a scope's `paths`, or in a test directory (next
  section). Keep test files inside a scope path if you want to name them here;
  `[exclude] globs` still keeps them out of scoring.

### Several scopes, tests in a top-level tests/

A test file outside every scope routes to the single scope that declares a template. With
two templated scopes there is no single owner and `crapkit test-scoped tests/test_stats.py`
exits 3. A test file here is one under a `test`, `tests` or `__tests__` directory, in any
case, the directories the scored corpus drops on its own. A test name is not enough:
`tools/test_helper.py` outside every scope and every test directory is source no scope
claims, and naming it exits 3. Naming a source file routes fine, and then `{files}` hands pytest a source path to
collect tests from: no tests ran, runner exit 5, crapkit exit 1.

Drop `{files}` for those scopes. A template without it runs exactly as written, so the
scope runs its whole suite whichever of its files you name:

    [crapkit.scoped_tests]
    calc = "python -m pytest tests/test_grade.py -q -p no:cacheprovider"
    util = "python -m pytest tests/test_stats.py -q -p no:cacheprovider"

`crapkit test-scoped util/stats.py` then runs util's suite, and naming files from both
scopes runs both commands, scopes in name order. Use `{files}` when a scope's tests live
under its own `paths` and you want only the files you named to run.

| Exit | Meaning | Next action |
|---|---|---|
| 0 | every scope's runner passed | go to step 5 |
| 1 | a runner failed (crapkit remaps the runner's own code so it cannot collide with 3/5/6/7/8) | fix the test or the code |
| 3 | config: a file under no scope, or a scope with no template | fix crapkit.toml |

## 5. Verify

    crapkit verify                            # commands.verify, verbatim

Runs every lane, scores the working tree, and judges it against the trusted baseline.
This is the slow step and the only authoritative one.

| Exit | Verdict | Next action |
|---|---|---|
| 0 | pass | baseline advanced, ratchet tightened, finished claims released. Commit |
| 5 | a lane produced no artifact, one that measured a different tree, or one that measured this tree and reported it in absolute paths; or, under `--reuse-artifacts`, a lane whose declared `results_artifact` is missing or unreadable | tooling, not your code. For the first two, read the lane log the message names and fix the lane command in crapkit.toml. The third names the runner's own switch instead, `relative_files = true` under `[tool.coverage.run]` for coverage.py or the reporter's `cwd`/`root` option for istanbul, because the lane command is fine and only the spelling of the paths is not. For the junit, rerun `commands.verify` as given: it runs the lanes and writes the file. No run was stored, so nothing passed |
| 6 | gate: a touched function is over its ceiling on CRAP and above any ratchet mark it carries, or a changed file no reader could read (`UNREAD`) | decompose it, or cover it; for `UNREAD`, change what the reason names |
| 7 | ratchet: a recorded score got worse; or a crossing (`CROSSED`): an unmarked function no line of the diff touched went over its ceiling, most often because tests that ran it were deleted | restore that function below its mark; for a crossing, restore the deleted tests first, and only a human accepts the drop with `--override` or `ratchet seed` |
| 8 | a test that passed in the baseline fails now | fix the test or the code |
| 9 | more uncovered changed lines than `diff_uncovered_max` | cover the changed lines |

Exit 8 with `warning: lane 'py': no trusted run at or behind the baseline recorded which
of its tests failed` means the baseline cannot tell your failure from an old one: the lane
declared no `results_artifact` when the baseline ran. verify counts it as new anyway. Check
whether the test fails at the baseline commit before you change code for it.

One verdict per run, in that order: 6 beats 7 beats 8, and 9 fires only when nothing
else did. A run that exits non-zero never becomes a baseline and never tightens the
ratchet, exit 9 included, and neither does any run taken after it until some verify
passes. A `coverage` run on the refused tree would otherwise become the baseline and
retire the finding. verify prints the run it refused and the two ways past it: fix the
findings, or pass `--baseline ID` to accept the newer run deliberately.

`--baseline ID` naming a run that exists and still cannot serve says which run it is,
why, and which runs can:

    crapkit: run 1 is an inventory run (no coverage was measured) and cannot serve as a baseline; trusted runs: 2; pass `--baseline 2` for the newest

The other reasons that line gives are a failed verify, a hook run and a partial run (a
lane subset, or a lane that failed).

The lines verify prints, one per finding kind, collected here from separate runs:

    verify OK @ f6e9bde18a7 vs baseline f6e9bde18a7 (1 changed files)
      changed files: calc/grade.py
    crapkit: lane 'py' FAILED: lane 'py' produced no artifact at .crapkit/cov/py.json (command exit 4); lane log: /repo/.crapkit/lane-py.log; last output: ...
    verify FAILED @ 3a45b8a9b6c vs baseline 03d9cac1397 (1 changed files)
      changed files: calc/report.py
      GATE  crap     42.0  ccn   6 cov 0%  calc/report.py:38  bucket( counts , low , high , invert , label )  -> add-tests  [dirty]
      RATCHET  calc/report.py  spread( counts , low , high , invert , label , pad ): 8.0 -> 72.0
      NEW FAILURE  tests.test_curve::test_normalized  [dirty]
      findings: 1 committed / 0 dirty (uncommitted edits and untracked files)
    diff coverage: 3 uncovered changed line(s) over the ceiling 0

That GATE line is the difference between step 3 and step 5: ccn 6 sits at the ceiling,
so `rescore --gate` passes it, and CRAP 42 at 0% coverage still fails verify. In a repo
without `[crapkit.step_coverage]`, nothing measures coverage between step 3 and step 5.
In a repo that wrote `[crapkit.step_coverage]`, `crapkit step-coverage` flags `bucket`
before verify runs:

    calc/report.py:38  bucket( counts , low , high , invert , label )  ccn 6  cov 0%  crap 42.0  add-tests; changed lines no test ran: 39,40,41,42,43,44,45,47,48,49,50,51,52

Findings tagged `[dirty]` come from uncommitted edits and untracked files, and the
summary line splits them. In a shared checkout, dirty findings may not be yours.

<a id="the-advisory-hook"></a>
## What the hooks tell you

With the Claude Code plugin installed, `crapkit claude-hook --protocol 2` runs on three
events: `SessionStart` (synchronous, delivering the short session notice), `PostToolUse`
(async, after every `Edit`, `Write` or `Bash` call, delivering the bounded step packet within
2,000 bytes as added context on exit 0 via one JSON object on stdout carrying top-level
`additionalContext` and `hookSpecificOutput.additionalContext`), and `Stop` (synchronous,
checking the dirty tree before a Claude Code turn ends). Every harness that loads the plugin
(Claude Code, Cursor, Copilot CLI and VS Code) receives that same exit-0 JSON object on
`PostToolUse`, and silence is exit 0 with empty stdout; no protocol-2 answer exits 2. Unjudged
edits, unread refusals and the rename sentence for a non-UTF-8 claimed name ride in
`additionalContext` too.

On Claude Code's `Stop`, protocol 2 reads the dirty claimed files from `git status` (sorted,
capped at 25, naming the count of any omitted files) and judges them through `gate.judge` the
way `crapkit rescore --gate` does: fresh ccn over the last run's coverage read through
`SnapshotStore.read_only`, or the ccn-only bound when no store or run exists (never migrating
the store, and running no test suite or coverage). When the gate refuses the dirty tree (an
over-ceiling breach, a marked rise, an unread file, or a claimed non-UTF-8 name), `Stop`
answers exit 0 with `{"decision": "block", "reason": "<step packet>"}` at most once per
session and records the block in `.crapkit/steps/<session_id>.json`. A second `Stop` in the
same session, any payload with `stop_hook_active: true`, any repo with `stop_check = false`
under `[crapkit]`, and every other importing harness's stop payload (Cursor's `stop`, VS Code's
and Copilot CLI's `Stop`) exit 0 with empty stdout. Other hosts can run
`crapkit step --event stop --json` to get the same verdict (`outcome` `"advice"` on breaches
or marked rises, `"unjudged"` on unread or non-UTF-8 files, `"silent"` when clean or disabled).

Protocol 1 (`--protocol 1`, kept for one minor release for hand-registered hooks) writes
three lines to stderr with exit 2 in Claude Code (and the same lines as added context on exit
0 in Cursor, Copilot CLI and VS Code):

    crapkit advisory: 1 function(s) over ceiling 6 in calc/grade.py (the edit landed; nothing was blocked)
      ccn 9  calc/grade.py:67  curve( scores , mode , floor , ceiling , skip_none )
    the commit gate enforces this; decompose it, or sign it as new debt with crapkit ratchet seed --reason TEXT, which the pull request shows its reviewer

Nothing was blocked; the hook writes bounded step state under `.crapkit/steps/` and nothing else. Read it as the earliest warning
that step 3 will fail, not as a rejected edit. A repo with no `crapkit.toml` never hears
from the hook at all. Before the repo's first commit there is no HEAD to diff against, so
every function in the edited file counts as changed.

A function the ratchet marks is held to its mark the way the commit gate holds it. Your
file has no coverage, so its CRAP is a range from its ccn up to its untested CRAP. While
that range sits at or under the mark, the hook says nothing. A ccn past the mark is past
it at any coverage, and the commit gate will refuse it, so the hook prints the marked
block:

    crapkit advisory: 1 marked function(s) rose past their ratchet mark in calc/parse.py (the edit landed; nothing was blocked)
      ccn 8  calc/parse.py:16  read_row( line , cols )  mark 7.3333
    the commit gate refuses a ccn past its mark, and a mark only falls: bring the ccn back to its mark or under it

Decompose until the ccn sits at or under the mark; no seed raises it. A mark that carried through a signature edit keeps the advisory silent the same way, and an advisory that names twins or several candidates asks for the `ratchet move --function` command it prints, not a new mark. A range across the
mark whose ccn rose since HEAD may have passed it. The commit goes through with a warn,
and the hook prints the warn block, with the ccn at HEAD (`new` for none) and now:

    crapkit advisory: 1 marked function(s) rose in ccn and may pass their ratchet mark in calc/grade.py (the edit landed; nothing was blocked)
      ccn 10 -> 12  calc/grade.py:1  classify( score , attempts , late )  mark 110.0000
    `crapkit verify` judges the mark with coverage: add tests that run the new branches, or decompose

Add tests that run the new branches before step 5, or decompose. A comment edit, or a
ccn that fell, stays silent.

The same exit 2 comes with a different head line when the hook could not judge the edit.
An edit that leaves a file no reader can read (a TypeScript arrow body the reader refuses,
a Python def cut off at its signature) gets the same three-line shape, opening
`crapkit advisory: src/a.ts could not be read, so no function in it was judged`, then an
`UNREAD` line with the reader's reason and the fix: change what the reason names, or list
the file under `[exclude] globs`. The commit gate refuses that file once staged, so fix it
before you commit. `crapkit advisory: git could not report what changed in calc/grade.py,
so no function in it was judged (the edit landed; nothing was blocked)` quotes git's error
instead, a corrupt index for one. Neither is a clean verdict, and no function was checked.

An edit event names its file. A `Bash` event names none, so the hook reads the working
tree instead: the dirty or untracked `*.py` files whose mtime falls inside a 12-second
window, 25 at most, each judged exactly the way an edited file is. Write source through a
heredoc and you still get the advice. The hook records the bytes each judgement read, per
session, in bounded step state under `.crapkit/steps/`, and skips a file whose bytes it already
judged, so a `touch`, a same-bytes rewrite or a test run after an edit does not repeat an
advisory. Four things make it silent: a clean tree, a file whose mtime is older than the
window, a file this session already judged at these bytes, and a shell whose cwd is
outside any git repo. A file moved or copied in with its old mtime (`mv`, `cp -p`, an
unpacked archive) is never judged here, and neither is one a long command wrote well
before it returned. It judges `*.py` and nothing else; every other language stays the
commit gate's business.

That fallback fires only where a `Bash` matcher is registered, which the shipped plugin
does not do; [README.md](README.md#the-claude-code-plugin) has the snippet and the cost.
Silence from a Bash call is never evidence that a file is clean.

## When a lane will not start

Exit 5 says a lane produced no artifact. The first question is whether the command could
run at all, and `crapkit doctor` answers it. doctor reads each lane command with the
shell that will run it, sh on POSIX and cmd.exe on Windows, and FAILs a lane whose first
word will not start:

    FAIL lane 'py': cmd.exe cannot run 'python' (exit 9009) - the lane cannot start, so its scopes can only ever score no-lane

9009 is cmd.exe saying it could not start that name. The usual cause is the Store
`python.exe` alias a stock Windows PATH carries with no Store app behind it: it resolves,
so anything that only looks at PATH clears it. Point the lane at a python that runs.

Quote lane values with double quotes. cmd.exe does not treat `'` as a quote, so a
single-quoted value reaches the runner one word per space, and the guard refuses the lane
with that as the reason:

    crapkit: lane 'py': positional argument 'slow'' narrows a full-suite coverage run; drop it, attach it to the flag it belongs to (-n8, --numprocesses=8), or set full_suite = false deliberately (cmd.exe does not treat ' as a quote: write the value in double quotes); a suite whose testpaths cannot be collected in one process needs one lane per testpath, each with full_suite = false and its own artifact

A chained command is read one argv per `&&`, `||`, `&` and `|` segment, and every segment
that runs the runner is checked, so a narrowing flag after the operator is refused too.
doctor reads a lane the same way: a quoted interpreter path stays one word, and the runner
of every segment is checked for resolving on PATH. Starting a runner is the narrower
check: doctor starts the line's own first word, once per distinct word. A runner after
`&&` that resolves and then refuses to run clears doctor and fails the lane.

doctor also stops at the lane command. A lane written as `npm run test -- --coverage ...`
is checked as far as `npm`, never the runner the package script names, so a package
listing `vitest` in `devDependencies` with no `node_modules` on disk passes doctor and
then fails the lane with `'vitest' is not recognized` in the log tail. That is a missing
install, not a misconfigured lane.

doctor also WARNs on every lane that names no `results_artifact`. The WARN names the lane
and the junit hint of the runner its command spells (the toolchain table's row), or the
generic hint when it spells none:

    WARN lane 'py' declares no results_artifact: the crashed-worker check and the no-new-failures check (exit 8) cannot run for it; add --junitxml=.crapkit/cov/junit-py.xml to the command and results_artifact = ".crapkit/cov/junit-py.xml" to the lane

Coverage is measured either way. What the lane cannot do without a results file is feed
the two checks that read one, so exit 8 can never fire for its scopes and nothing else
would have said so. `crapkit init` writes both on the lanes it detects.

When the lane did start and failed anyway, the refusal names `lane log: <path>` and quotes
the end of that log, with the reason hoisted in front when the end does not carry one.
Those hoisted lines come from the last attempt only. A lane with `retries` set appends
every attempt to the same `.crapkit/lane-<name>.log`, and the final one starts after the
last whole `--- attempt N ---` line, so the reason a superseded attempt died for is never
stood in front of the attempt that actually failed. The message names no attempt number.
Open the log the path names and read down from its last retained banner. Logs rotate
at `log_max_bytes`, retaining the current file and one `.1` backup; an earlier
banner may have rotated out. Set the limit to `0` when complete output is required.

## When crapkit's root sits below the git top

`--repo` may name a directory below the repository's top. Every git spawn runs with
`diff.relative=true` and `core.quotePath=false`, so scored rows, churn, the commit gate,
verify's changed files, lane reuse, `mutate`'s targets and the advisory hook all join on
root-relative, unquoted paths. They used to join two spellings, which is why a dirty file
with a non-ASCII name was invisible to lane reuse: git quoted the name and `ls-files` did
not.

A staged file above the crapkit root is outside the diff by design, and the gate does not
name it. `.git` is found by walking up from the root, so the HEAD fast path fires down
here too. The commit hook needs no `--repo`: git runs it at the top, and with no
`crapkit.toml` there the gate runs in each root below that owns a staged file.

## Which scope owns a file

One predicate answers that, and it answers for scoring, `test-scoped` routing, lane reuse
and the packet alike: the deepest declared scope `paths` entry wins. Three of those used
to answer separately, and `brief` could hand you a function's lane and test command from
one scope and its ceiling from another.

If `crapkit.toml` declares nested scopes (`src` and `src/web`), files may move between
scopes on the next scan, and the per-scope rollups and ceilings move with them. A config
with no nested scopes sees no change. A scope path naming a file rather than a directory
(`paths = ["core/hot.py"]`) owns that file, and editing it marks that scope's lane
changed.

## Picking an item

Where a packet's `PATH` and `FUNCTION` come from when no orchestrator handed you one.

    crapkit next-item --claim

`next-item` always prints one JSON object on stdout and has no `--json` flag. One real
payload, one line, sorted keys:

    {"commands": {"refresh": "crapkit coverage --reuse-unchanged"}, "commit": "f6e9bde18a7b4a4d4a0610c16b0526bd9aefc6c6", "empty": false, "exit": 0, "item": {"authors": 1, "ccn": 11, "ccn_std": 11, "cognitive": 15, "commits": 6, "cov": 0.0, "crap": 132.0, "end": 84, "est_splits": 2, "est_uncovered_paths": 11, "flag": "measured", "function": "curve( scores , mode , floor , ceiling , skip_none )", "handle": "curve", "nesting": 3, "nloc": 17, "occurrence": 1, "path": "calc/grade.py", "remedy": "decompose", "scope": "calc", "start": 67, "target": 6, "uncovered_lines": [69, 70, 71, 72, 73, 74, 75, 76, 77, 78, 79, 80, 81, 82, 83, 84], "unmeasured": false}, "lanes": {"py": {"changed": [], "fresh": true, "git_error": null, "state": "fresh"}}, "run_id": 5, "schema": 2, "scored_changes": 0, "shallow": false, "skipped_no_lane": 0, "stale": false, "status": "ok"}

Act on these fields:

| Field | Use it for |
|---|---|
| `remedy` | `decompose` splits the function, `split-lines` moves it off a line it shares with another function or with its own `def`, `add-tests` covers it, `run-coverage` measures an unmeasured row a coverage run would cover, `ok` needs nothing |
| `est_splits` | pieces a decomposition needs: `0` when `ccn <= target`, else `ceil(ccn / target)` |
| `est_uncovered_paths` | decision paths no test walks: `(1 - cov) * ccn` rounded half to even, so 2.5 reads 2 and 3.5 reads 4; `null` when nothing measured the row |
| `uncovered_lines` | the exact line numbers to cover |
| `target` | the scope's ceiling; ccn above it cannot be saved by coverage |
| `function` | pass verbatim to `brief` and `claims release` |
| `handle` | the shorter name form, and the one to use on a function printed as `(anonymous)`: `(anonymous)#2` names a position in the file, so it outlives your own edit |
| `start` | the other name form `brief` takes; a line number, so an edit above it invalidates it |
| `scored_changes` | how many files the run scored hold other content now, your own uncommitted edits included. Anything but `0`, `null` included, means run `commands.refresh` before acting on `cov` or the span; `null` means the run recorded no content (crapkit 0.8.0 and older) or git could not read the tree to compare |
| `stale` | `true` when at least one file the run scored holds other content now than the run recorded (deleted files included), `false` when none does, `null` when crapkit cannot compare (the run recorded no content or git failed, with a stderr line naming the cause and `commands.refresh`). Always agrees with `scored_changes`: a moved HEAD with unchanged scored bytes is `false`, and an uncommitted edit is `true` |
| `unmeasured` | `true` means no measurement stands behind `cov` (`flag` `cc-only`, `no-lane`, or a scope whose lane failed or `--lane` left out), so `cov` and `est_uncovered_paths` are `null`, and `brief`'s text prints `not measured`. A test does not move `no-lane` or `cc-only` rows: a `no-lane` scope needs a lane, and a `cc-only` scope has none by design |
| `shallow` | on the envelope: `true` means the checkout is a shallow clone, so `commits`, `authors` and churn count only the commits it holds (one per file at depth 1), and stderr names the fix, `set fetch-depth: 0 on the checkout or run git fetch --unshallow` |

`uncovered_lines: null` with a sibling `uncovered_lines_note` means no artifact could name
line numbers for that file. The note names which case, and `flag` is the same answer in one
word:

- `flag: "untested"`: no test imports the file, so no artifact ever mentions it and its
  whole span is dark. The move is to write the first test at the public seam and rerun
  `crapkit coverage`; the lines then appear. Committing changes nothing here, and neither
  does verify. This is the common case on a clean tree.
- `flag: "measured"`: a lane did measure this file, but the file's bytes changed since,
  usually by your own edit. Rerun `crapkit coverage`. Committing changes nothing here,
  and a touch, a mode bit, an amend or a rebase never withholds the lines: the lane's
  stamp holds the git blob id of each file it measured, and only another blob counts. Every
  other file keeps its lines.
- `flag: "cc-only"`: the scope sets `coverage_optional = true`, so no artifact was ever
  going to name lines for it. Nothing clears this one, and nothing should: `crap` is `ccn`
  and the only remedy is `decompose`. When the note names a reader (`parser = "lcov"` and
  a lanes.md recipe), adding that lane is a config change for the repo's owner, followed by
  `crapkit ratchet seed --scope NAME`; an agent's remedy stays `decompose`.

`[]` means the artifact answered and nothing is dark. The note is prose and may be
reworded; `flag` is the contract. `flag: "excluded"` comes with `[]`: the lane's coverage
tool was told to leave the function out (`# pragma: no cover`, `istanbul ignore next`), so
`crap` is `ccn` and the only remedy is `decompose`.

`--top N` replaces `item{}` with `items[]`. `--exclude FRAG` (repeatable) skips items whose
path or function name contains FRAG. `--scope NAME` (repeatable) restricts to the named
configured scopes, matched exactly rather than as a substring.

## The termination rule

**Stop looping when all four of these hold in one bare `crapkit next-item`, and not
before:**

    empty                        true
    skipped_claimed              0, or absent
    reasons.no_lane_over_target  0, or absent
    scored_changes               0

    {"commands": {"refresh": "crapkit coverage --reuse-unchanged"}, "commit": "8d10c13303dfd9ef4172d9f736582ff4ffa96e60", "empty": true, "exit": 0, "lanes": {"py": {"changed": [], "fresh": true, "git_error": null, "state": "fresh"}}, "reasons": {"all_remaining_at_or_under_target": 4, "below_floor": 1, "churn_window_months": 12, "excluded_by_flag": 0, "no_churn_in_window": 0, "no_lane": 0, "no_lane_over_target": 0}, "run_id": 3, "schema": 2, "scored_changes": 0, "shallow": false, "skipped_no_lane": 0, "stale": false, "status": "ok"}

That payload is a finished burn-down (`status: "ok"`). `empty: true` on its own is not: it says the queue
has nothing to hand out, and three things stop it handing out work that still exists. A
claim hides a row from every session, yours included. A `no-lane` row never reaches this
queue, because its unmeasured `cov: null` is a tooling gap rather than a testing one, and
`no_lane_over_target` counts how many of those rows are over their ceiling anyway. Either
count non-zero means work is left somewhere the queue cannot reach. `crapkit worklist` does
rank those rows, marked `no-lane`, so the gap stays visible somewhere. And the queue ranks
the run, not the tree: `scored_changes` counts the files the run scored whose content
changed since, your own last edit included. Anything but `0`, `null` included, means run
`commands.refresh` and ask again. `stale: false` and `scored_changes: 0` now agree: both
judge the scored files' content, so a moved HEAD with unchanged bytes stays `false` and an
uncommitted edit sets `stale: true`.

The two read the same run, the newest trusted one, so where they disagree it is about
ranking and never about which snapshot each is describing. `ratchet seed` and `prune` pick
their run by the same rule `verify` uses, so neither signs marks off a run verify refused.
They print which run they took and which they passed over:

    crapkit-ratchet.tsv: added 1, tightened 0 - 1 mark(s) vs run 3 (86fb0cc6bce), skipped failed verify run 4

`--baseline ID` names the run instead, as it does for verify, and is refused for the same
reasons. When a failed verify stands in front of a newer trusted run, the line names that
run and the flag that reads it.

The `worklist_floor` is not part of the judgement: a function under the floor whose CRAP
is over its ceiling is queued like any other, so an empty queue is never the floor hiding
debt.

`reasons` says which ending you got. `all_remaining_at_or_under_target: N` means N
candidates passed every filter and all N sit at or under their ceiling with `remedy: ok`;
handing those rows back is what makes a burn-down run forever. Without that key, a filter
emptied the queue rather than the work being finished:

| Key | What it counts | Your move |
|---|---|---|
| `below_floor` | ccn under `worklist_floor` (default 5) | nothing: a row over ceiling is queued whatever its ccn, so every row counted here is at or under its ceiling |
| `no_lane` | scored rows no lane covers | wiring gap: `crapkit doctor` names the scope, then declare a `[[lane]]` for it |
| `no_lane_over_target` | of those, the ones over their ceiling | the same wiring gap, now blocking the stop condition: declare the lane, or set `coverage_optional` if the scope is meant to go unmeasured |
| `no_churn_in_window` | file has no commits inside `churn_window_months` | nothing, cold code; `crapkit worklist` lists it as dormant when you want to look |
| `excluded_by_flag` | your own `--exclude` | drop the flag to see them |
| `skipped_claimed` (sibling of `reasons`) | items an open claim hides, possibly your own | `crapkit claims` to see them, `claims release` to hand one back |

Check termination with a bare `crapkit next-item`. Under `--exclude` or `--scope`,
`all_remaining_at_or_under_target` describes the filtered slice only, and both it and
the filter counts can appear in the same payload.

## Claims

A claim hides one function from every session's `next-item`, including yours. Take one
when another session might be working the same repo.

    crapkit next-item --claim          # claims exactly the items it hands out
    crapkit claims                     # list them
    crapkit claims release calc/report.py "spread( counts , low , high , invert , label , pad )"
    crapkit claims release --all

Release takes either the bare identifier or the long name next-item printed. `claims`
prints one line per claim, `claims --json` one object:

    1 open claim(s)
      2026-08-23T01:43:36Z  2bac6bded4d  calc/report.py  spread( counts , low , high , invert , label , pad )

    {"claims": [{"commit": "2bac6bded4d9853f5749017a6b897a7f942437fa", "created_at": "2026-08-23T01:43:36Z", "handle": "spread", "id": 4, "long_name": "spread( counts , low , high , invert , label , pad )", "path": "calc/report.py"}], "exit": 0, "open": 1, "schema": 2, "status": "ok"}

Two things close a claim for you: `verify` releases it once the function sits at or
under its ceiling, or once the commit you claimed at leaves the history. Everything
else you hand back with `claims release`. A `next-item` call whose queue a claim thinned
says so with `skipped_claimed: N`.

Hand a claim back before you abandon an item. An unreleased claim on the worst function
in the repo hides it from every future queue until someone finishes the work.

## Multi-agent sessions

    crapkit worklist --batches 3 --json

`--batches N` adds a `batches[]` key to the normal worklist payload (`active[]`,
`dormant_top[]`, `floor`, `run_id` and the rest stay). Each batch is
`{"files": [...], "entries": [...]}`. Plain output prints one line per batch:

    batch 1: 2 items in 1 files: calc/report.py
    batch 2: 4 items in 1 files: calc/grade.py

Rules the split guarantees:

- Batches share no file. A file is indivisible, and files that keep changing together
  stay in the same batch.
- You may get fewer than N batches. Empty ones are dropped.
- The split is a pure function of the store and the git history: same tree, same
  batches, so every agent can compute the same cut.

Give one batch to one agent, each in its own worktree or branch. Disjoint file sets are
what make the resulting diffs merge: two agents decomposing different functions in one
file produce overlapping hunks no matter how the queue was ranked.

    crapkit brief --batch 3 --json

is the other half of the same move: one call returns N ready packets instead of N
`brief` calls, so every session starts at step 1 with no further reads.

The committed ratchet file is the one file every batch writes. Register
`crapkit ratchet merge` as its git merge driver (README) so parallel branches merge
marks instead of hand-resolving them, which is how a mark silently rises.

## The MCP server

    crapkit mcp --repo /abs/path/to/repo

Stdio JSON-RPC, newline-delimited, no SDK dependency. Client config, in the `mcpServers`
form Claude Code and Cursor read:

    {
      "mcpServers": {
        "crapkit": {
          "command": "crapkit",
          "args": ["mcp", "--repo", "/abs/path/to/repo"]
        }
      }
    }

Other agents take other keys and fields: OpenCode, Amp and VS Code ignore this block
without an error, and a headless Gemini CLI or Qwen Code calls none of the tools without
`"trust": true`.
[docs/harnesses.md](docs/harnesses.md) gives the block for each agent.

`--repo` names an exact root, as on every subcommand; without it the server walks up from
where it started, and a tool's optional `repo` argument overrides the root per call and is
walked the same way (ADR 0002). A server started in its plugin's install directory (the
client's `PLUGIN_ROOT`, `COPILOT_PLUGIN_ROOT` or `CLAUDE_PLUGIN_ROOT`) never walks up from
there, and one whose start serves nothing asks a client that declares `roots` for its
workspace folders and serves the first one a `crapkit.toml` claims: VS Code starts
user-level servers in the home directory and plugin servers in the plugin directory.
After those folders comes the `cwd` GitHub Copilot CLI records for the session in
`$COPILOT_HOME/session-state/$COPILOT_AGENT_SESSION_ID/workspace.yaml`, since Copilot
starts plugin servers in the install directory and declares no roots. A `--repo` start
never asks and never falls back.
`initialize` negotiates the protocol revision (a client's `2025-06-18`, `2025-03-26` or
`2024-11-05` is echoed back; anything else is answered with `2025-06-18`) and reports
server name `crapkit`.

Twelve tools, every one the CLI command's `--json` form:

| Tool | Arguments | Returns |
|---|---|---|
| `list_worklist` | `top` (int), `scope` (array of strings: one declared scope name per element, each becoming its own `--scope`) | JSON |
| `get_next_item` | `top` (int), `exclude` (array of strings: one fragment per element, each becoming its own `--exclude`), `scope` (array of strings, as on `list_worklist`) | JSON text |
| `get_function_brief` | `path`, `name` | JSON |
| `get_function_history` | `path`, `name`, `history` (bool: adds `commits`), `tests` (bool: adds `tests`) | JSON |
| `list_runs` | none | JSON |
| `get_trend` | none | JSON (`trend --json`: per-run totals) |
| `check_config` | none | JSON (the `doctor --json` report) |
| `list_coupled_files` | `min_support`, `min_confidence` | JSON |
| `list_duplicate_functions` | `similarity` | JSON |
| `get_ratchet_report` | none | JSON |
| `list_claims` | none | JSON (`claims list --json`) |
| `check_gate` | `path` | JSON: `rescore PATH --gate --json`, whose `gate` block says whether the edited file clears `rescore --gate`, which is stricter than the commit hook: a ratchet mark pardons only while the function's CRAP is at or under it, and the hook refuses a marked function only once its staged ccn alone passes the mark; `ok` false on a breach or on a changed file no reader could read (`gate.unread_files`), exit 6, answered as a result, not a tool error |

Arguments are checked against the served schema before the CLI spawns. `tools/list`
carries `required` from each tool's positionals, and a missing positional, an undeclared
key or a wrong type answers a tool result with `isError` true, naming the MCP tool rather
than the CLI command behind it (`get_function_brief needs name (see inputSchema.required)`),
not a `-32602` protocol error; ADR 0001 under `docs/adr/` says why. A string argument, or
an array item, that holds U+0000 gets the same kind of answer
(`path must not hold a NUL character (U+0000)`), since no file name or process argument
can carry one. `arguments` sent as a
list, a string or a number get the same kind of answer, naming the JSON type they came as
(`arguments must be an object (got a number)`), since MCP takes them by name; only null
or absent `arguments` read as `{}`. `params` that
are not an object on `tools/call` or `initialize` name no tool, so they answer `-32602` with
no result (`params must be an object naming the tool and its arguments (got an array)`) and
the session reads on; null or absent `params` read as `{}`. `wait_for_previous`,
which Gemini CLI adds to every call for its own scheduler, is dropped rather than refused.
`ping` answers `{}`.
An exception escaping the server answers `-32603` and the loop continues. A frame that is
not one JSON object gets no reply, and the server reads the next line. After a
`pip install -U` under a running server, every call answers a tool result that names both
versions and says to restart the server, instead of loading the new files into the old
process.
`structuredContent` rides beside the text on every JSON reply when the client
negotiated `2025-06-18`, error envelopes included; a client on an older revision gets the
text alone, and text-only refusals (argument checks and the no-config pointer) carry no
`structuredContent`. An answer over 7,500 characters loses the end of its largest lists,
then of its strings, then of its objects, at any depth (`gate.breaches` counts as a field),
and carries `truncated` with what each kept and the CLI command that prints it whole. All
12 tools follow one `isError` rule: `isError` is true only when `status` is `"error"` (or
the command printed no JSON). Verdict exits answer `isError: false` with `status: "fail"`
and `structuredContent`: `check_config` on a `doctor` FAIL finding (exit 1, findings in
`problems`), and `check_gate` on a breach or unread file (exit 6, or exit 3 for a
non-UTF-8 path, `gate.ok` false). Error exits (`status: "error"`, such as exit 1 with no
scored run yet, or exits 3, 4 and 5) stay tool errors with `isError: true` and the schema 2
error envelope in `structuredContent`.

The tools inspect scores and source without running test suites or editing source files.
Calls can write caches, initialize or migrate the snapshot store, and fill rollups.
`get_next_item` takes no claim; `check_gate` runs `rescore` and records no verification run.
`list_claims` lists existing claims. Claim acquisition and release stay in the CLI,
along with coverage runs, verification, ratchet changes and mutations.

`brief`, `worklist` and `coupling` fill the ranked-pairs cache under `.crapkit/` on a cold
run. The store fills missing per-run rollups when `trend` or `report` asks for them.
`commands.refresh_writes_run` distinguishes a new coverage run from these cache writes.

---

# Contributing to crapkit

## Setup

    python -m pip install --require-hashes --no-deps -r tools/accuracy/requirements-push.txt
    python -m pip install --no-deps -e .
    npm ci --prefix tools/accuracy/node/push
    git config core.hooksPath git-hooks
    git config merge.crapkit-ratchet.driver "python -P -m crapkit ratchet merge %O %A %B"

The two pip lines are the install CI's test jobs run: the hashed lock of the dev and
accuracy-push extras, then crapkit with no dependencies of its own, so a new release of
a dev dependency changes no test run until the lock is recompiled. To try the newest
releases instead:

    pip install -e ".[dev,accuracy-push]"

The driver line makes git merge `crapkit-ratchet.tsv` through `crapkit ratchet merge`,
so a land or a worktree merge combines the marks instead of leaving a conflict for a
hand to resolve.

The Node tools under `tools/accuracy/node/push` are what the pre-push checks of a
JavaScript or TypeScript calculation and `change_control.py declare` run.

The dev extra ships `pytest`, `pytest-cov`, `pytest-xdist`, `coverage`, `PyYAML` and
`Pillow`. None of them is a convenience: PyYAML reads the workflow files the CI tests
check, and Pillow renders the demo the demo tests build.

`coverage>=7.13.1` is the oldest coverage whose report the coverage.py reader takes (it
writes `start_line`), and it clears 7.10.6, the floor the
`[tool.coverage.run] patch = ["subprocess"]` key needs. The key stays although tests/e2e
now runs most CLI calls inside the pytest worker, where they are measured like any test.
The files that bind `cli_runner(spawn=True)`, and every
Python child crapkit starts, run in processes of their own and are measured only through
that patch. pytest-cov 7.0.0 dropped its own subprocess measurement, and without the
patch what only they reach reads 0% with nothing said. An older coverage warns about the
key and ignores it, so the floor is the half that keeps the warning from being the whole
story. Measured on `tests/e2e/test_init_doctor_e2e.py`: `cli/admin.py` scores 0/498
statements without it under pytest-cov 7.1.0, 317/498 with it under 7.1.0 and 6.3.0 alike.

xdist is not a convenience either. `tests/fixtures/mini_repo` declares a lane that shells
out to `pytest ... -n 0`, and `tests/fixtures/mini_repo_xdist` keeps `pytest ... -n 2` for the one
test in `test_inventory_e2e.py` about xdist fragments combining. pytest rejects `-n`
without xdist, `-n 0` included, so either lane dies on an unrecognized `-n` and fails the
e2e tests that assert it exited 0. CI's test jobs install the lock compiled from this extra and
nothing else, so a pytest plugin a committed fixture lane needs belongs in it, and in the lock.

The `core.hooksPath` line arms the complexity gate on commits and change control on pushes.
Without it your commits pass locally and get rejected in review. The `accuracy-push`
extra holds the pinned oracles change control and the calculation-accuracy suite read
(docs/accuracy.md); without it the pre-push hook stops and prints the install line.

## Tests

<!-- generated:test-schedule -->
```sh
python tools/testing/run.py
python -m pytest tests/unit -p no:randomly -n 4 --dist worksteal
python -m pytest tests/e2e -n 8 -p no:randomly --dist worksteal
```
<!-- /generated:test-schedule -->

`[tool.pytest.ini_options]` in pyproject.toml sets `testpaths = ["tests"]` and
`addopts = "-q --tb=short -p no:cacheprovider"`. The shared runner owns the
four-worker unit and eight-worker CLI schedule used by development, CI and self-verification.
Use `--unit-workers 1` on the shared runner to reproduce a unit failure serially.
Use `--coverage` to combine both suites' branch coverage, test contexts and JUnit
results. Either suite failing makes the runner fail. Use `--suite unit` or
`--suite e2e` to run one session, the way each Windows CI job does.

The deploy suite under `tests/deploy` installs crapkit the way a user does, through each
channel and harness, fresh and upgraded. A bare `pytest` leaves it uncollected. It runs
through one entry point, which builds the pinned images (or reuses them), exports this
tree into them and runs the cells with no network:

```sh
python tools/deploy/run.py --packet deploy-kit          # the kit's own tests, in crapkit-deploy:core
python tools/deploy/run.py --cell lin-pip-start-py311   # one cell
python tools/deploy/run.py --cadence push               # what ci.yml's two deploy-linux parts run between them
python tools/deploy/run.py --native --os windows        # Windows or macOS, after tools/deploy/toolchain.py
```

ci.yml runs the push set in `deploy-linux`, `deploy-linux-native`, `deploy-windows` and
`deploy-action`. deploy.yml runs the nightly, weekly, release and published sets: the
nightly and weekly on their schedule on main, any set on a dispatch, and none on a pull
request. accuracy.yml runs its tiers the same way. To run a set on a branch, dispatch it:
`gh workflow run deploy.yml --ref <branch> -f cadence=nightly` for the deploy cells,
`gh workflow run accuracy.yml --ref <branch> -f mode=nightly` for the accuracy suite's
nightly tier. Before a release, push HEAD (the commit stage 1 will bump), dispatch the
release set with `gh workflow run deploy.yml --ref main -f cadence=release` and wait for it to
pass: `python tools/release/release.py check VERSION` refuses until a release-cadence run
at HEAD is green. `tests/deploy/MAP.toml` maps every documented install command, channel,
harness and upgrade source to its cells, and `tests/unit/test_deploy_map.py` fails on a
doc fence the map does not cover. A new `@cell` goes into the map with its packet, cadence, os and image,
and into a run that selects it; `tests/unit/test_deploy_map.py` and
`tests/unit/test_deploy_workflows.py` name each cell missing from either.
`tools/deploy/README.md` is the full guide.

A change to anything crapkit computes, a score, a label, a ranking or a pass/fail,
also runs the calculation-accuracy suite: `python tools/accuracy/run.py --tier push -n 4`
(docs/accuracy.md has every tier). A fix to a calculation needs the rows
[docs/accuracy.md: past bugs](docs/accuracy.md#past-bugs) names; a change that moves a
golden declares itself with
`python tools/accuracy/change_control.py declare`, and the pre-push hook refuses the push
until it does, printing the command.

`tests/unit` covers pure seams, and that now includes `cli/verifying.py` and
`cli/scoring.py`, driven in process rather than through a subprocess. `tests/e2e` drives
the CLI against real git repos in tmp dirs and asserts through the CLI only. Every call
goes through `run_cli` in `tests/e2e/conftest.py`. Bind your file's contract once at the
top with `cli_runner(...)` rather than writing another `subprocess.run`; before that file
there were 42 copies of those four lines, 23 of them different, with nothing to say which
differences were deliberate. Each e2e command injects its own git identity, so no global
git config is required.

`run_cli` runs the command inside the pytest worker, which saves an interpreter start per
call; `tests/e2e/cli_in_process.py` says what of the child it rebuilds and what it puts
back. A file whose assertions need the process itself binds `cli_runner(spawn=True)`: a
signal, a killed child, the console script, the child's own stdio decoding, environment
the interpreter reads only as it starts (PYTHONPATH, PYTHONIOENCODING, PYTHONUTF8 and the
other PYTHON* variables), calls made at once, a repo big enough for the analysis pool (an
in-process call that reaches it refuses), or a patch on crapkit's own modules that is
live while `run_cli` runs. TMPDIR, TEMP and TMP work in process, because the runner
clears tempfile's cached directory for the call. These files do:

| File | What needs the process |
|---|---|
| `test_encoding_e2e.py` | the child's stdio encoding under a legacy code page |
| `test_mcp_e2e.py`, `test_mcp_no_config.py`, `test_mcp_without_home_e2e.py` | the MCP server as a stdio process; any `mcp` call spawns, since the server reads a real stdin descriptor |
| `test_claude_hook_e2e.py` | the hook as Claude Code starts it: stdin payload, start time, PYTHONPATH shims |
| `test_inventory_e2e.py`, `test_hook_prefetch_e2e.py`, `test_init_doctor_e2e.py`, `test_init_scoped_tests_e2e.py`, `test_ratchet_stamp_e2e.py`, `test_advisory_gate_coherence_e2e.py`, `test_absent_state_fixed_by_other_classes_e2e.py` | PYTHONPATH set through `env_extra` |
| `test_claim_competition_e2e.py` | sessions racing for claims, three at once |
| `test_cpp_family_admission_e2e.py`, `test_polyglot_admission_e2e.py` | repos big enough for the analysis pool, which forks its caller on Linux |
| `test_verify_git_dedupe_e2e.py` | a counter patched onto `gitio` while `run_cli` builds the repo |
| `test_latin1_locale_paths_e2e.py` | the locale the interpreter reads as it starts, and the `-X utf8` restart a Latin-1 one causes |
| `test_outputs_hold_across_seed_and_tz.py` | PYTHONHASHSEED, PYTHONUTF8 and LANG, which the interpreter reads only as it starts |

Two files start their processes without the runner.
`test_verify_reads_stores_older_crapkits_wrote_e2e.py` runs older releases, taken from
`git archive`, through PYTHONPATH, and `test_action_fork_point_without_results_e2e.py` runs
the Action's step bodies under bash, whose steps start crapkit themselves.

Every test-side wait on a child goes through `tests/hang_guard.py`, whose one bound,
`HANG_SECONDS` (120), replaces a guess per call site: verify run 103 failed six tests on a
correct tree, each a 5 to 30 s bound that a saturated machine outlasted. A guard wait
returns the moment its state appears, so the bound costs a passing test nothing, and on a
miss it kills the child and reports what the child printed. A child script written from a
template spells `CHILD_WAIT` where it waits and `CHILD_HOLD` where it holds a lock until
the test releases it. `run_cli` and `mcp_stdio.run` wait the bound unless a call names
another. A hold outlasts the longest chain of waits a test starts after it.
`tests/unit/test_one_hang_bound.py` refuses a wait bound spelled as a number, and
`tests/unit/test_loaded_machine_waits.py` refuses a CLI, lane or mutation deadline under
the bound unless a test is about it.

A fixture that builds a measured repo builds it once per worker through
`tests/e2e/repo_templates.py` and hands each test a copy. A test that asserts what a first
run does gets a fresh build. A copy's lane artifacts still key files by the build's
staging dir, which is gone, so a test that reads dark lines or reuses artifacts runs
`coverage` in its copy first, or builds fresh.

Every coverage reader in `coverage_format._FORMATS` passes one conformance suite,
`tests/unit/test_coverage_reader_contract.py`, through its `read()`. A new reader adds
its field rows to `FIELDS` and its minimal-artifact builder in
`tests/unit/coverage_fields.py`: one row per field it reads, with the field's type,
whether it is required and what the reader makes of it when it is absent. The suite
drops and retypes each field in turn, and fails naming a format that has no rows.
Rules that tie two fields together, such as covered at most total or a count without
its partner, stay in the reader's own test file.

## Where code goes

`src/crapkit/` is the pure core: analysis, scoring, the store, git, the ratchet, the
report renderers. One module per concern, and none of them knows about argparse.

Shared rules belong to these modules:

| Module | What it answers |
|---|---|
| `universe.py` | which scope owns a path. `owning_scope` is the only predicate, and the deepest declared `paths` entry wins. `scan_files` judges an unreadable name: refused when a scope takes it, else listed in `Universe.unreadable` for the command to name once (`left_out_lines`) |
| `languages.py` | which file types crapkit measures, as suffixes per language. It imports nothing, so `claude-hook` screens an edited file against it before reading any config |
| `config_contract.py` | which configuration shapes, keys and enum values are valid. Runtime admission, doctor and the generated editor schema share this vocabulary |
| `procs.py` | how an owned command starts, is waited on and is bounded. `run_owned` and `run_bounded` stop descendants before returning or releasing leases |
| `_process_owner.py` | who holds registered command trees. `own_processes` yields the in-process or guardian owner; `prepare` names a command's registration before spawn and `register_then` takes it back unread; the owner's stderr goes to the `owner.log` `_log_path` names; `helper_flags` starts crapkit's own helper interpreters (the owner, the POSIX start gate) in this process's UTF-8 mode, and a lane's command never gets it |
| `_package.py` | whether the package on disk is still the one this process imported. `upgraded_to` names the version an upgrade left there; the MCP server and `watch` import it at start and ask before loading anything else |
| `resources.py` | how cold analysis pools share a nonblocking worker budget; cached and small calls skip pool coordination |
| `userhome.py` | where the user's home is. `user_home` reads the environment, then the profile folder Windows reports; every cache, lock or plugin path under the home starts from it |
| `logs.py` | how active command output drains into bounded rotating logs without hiding progress |
| `lanes.py` | which measurement outputs a command owns. `measurement_owner` holds resolved artifacts, logs and stamps through execution and parsing, with a helper process retaining locks until surviving commands stop |
| `lane_command.py` | how a lane's command reads and how its child starts. `shell_words` and `shell_segments` read the line the way the shell that runs it reads it; `command_steps` also reads the script of a `bash -c` or `sh -c` step with sh's rules and marks one sh cannot split; `launch_spec` gives the cwd and merged env that the lane run, the flake retest and doctor's probes all start from; `pytest_python` names the python heading the pytest step, for the missing pytest-cov hint and doctor's probe alike; `child_environment` builds every lane, flake-retest and mutation child's environment; `expand_launchers` reads the launcher token (`{python}`, `{python:DIR}`) for this OS, and config calls it once as it builds the Lane; `lint` owns the lane lint, the pytest positional that narrows a full-suite lane and the vitest file filter beside `--coverage`, and answers `LaneLint` findings (fail or warn), of which config load raises the first fail |
| `toolchain.py` | which runner a lane runs and what that runner needs. `TOOLCHAINS` holds one `Toolchain` row per runner, keyed by its name: the words that spell it in a command, the devDependency that names it, and the command, report flags, junit reporter, junit hint and scoped-tests template init writes for it. These are the runner facts: init, the runner refusals, the container guard and doctor's runner probes read them for the runner a command spells (`infer`, `step_runner`, `command_spells`), never off a lane's `parser`. At module scope it imports the standard library only: config and lane_command import it at module scope, so its readers import `config.SHELL_IS_CMD`, lane_command's tokenizer and `is_python` where they are called. It never imports a cli module |
| `coverage_format.py` | which adapter reads a lane's artifact, looked up once from its `parser` (`lane_format`) among the six in `_FORMATS`: `coverage_py`, `coverage_istanbul`, `coverage_lcov`, `coverage_cobertura`, `coverage_jacoco` and `coverage_gocover`. A seventh reader brings its module, its `_FORMATS` and `READER_VERSIONS` entries, the lane `parser` enum value and a regenerated `crapkit.schema.json`, its field-table rows and builder in `tests/unit/coverage_fields.py`, toolchain rows, reader-version stamp rows, oracle probes, recordings with their `ground_table` entries and a `counts_table` reader, a deploy cell, and its README, handbook, configuration.md and lanes.md rows; the module docstring lists them. It also owns the producer facts that hold whatever runner starts the producer: `data_file` (where the lane's data file lands, for doctor's shared data-file finding), `SHARD_GLOB` and `COMBINE_RECIPE` (the shards a killed parallel run leaves and the commands that combine them, for the missing-artifact refusal) and `DROPPINGS` (what a run leaves in the tree, for init's .gitignore). A format without one leaves it empty. No other module compares parser strings, and `tests/unit/test_parser_strings_live_in_one_module.py` fails on one that does |
| `repopath.py` | which file git names by a path that did not come from git. One entry per source: `typed` and `typed_path` for a path a person or agent typed (arguments, `--repo`, writer flags, hook payloads), `declared` for one crapkit.toml holds, `Reported` for one a runner wrote, `fragment` for a piece to match. `place` is the one placing rule for an absolute path: the root-relative path, or the `Unplaced` reason (`ANOTHER_TREE`, `UNOPENABLE`); `inside` answers it as the path or None, and `Reported.unplaced` records each key the reported entry left unplaced with its reason |
| `lane_results.py` | which run's record of a lane's test results a comparison reads. `read_results` parses a lane's record into `LaneResults`, where a lane with no junit this run has no count and no failure list (None), never 0 tests or no failures, and a list a verify older than 0.8.0 stored is not trusted; a comparison reads the run it compares against, else the newest run behind it that recorded one, else says it cannot compare. verify's baseline and coverage's `suite_drops` both walk it. No other module reads `failures`, `tests_total` or `tests_skipped` off a lane record, and `tests/unit/test_lane_results.py` fails on one that does |
| `marks_history.py` | what the marks file held in the past: the history `ratchet report` and `brief` read mark ages off, followed back through every `git mv` of the marks file, and the newest committed marks verify judges a missing or emptied marks file against. A git read under it that fails raises `GitError`; none answers an empty history |
| `agent_fields.py` | every field of every agent JSON payload (each `--json` command's, `next-item`'s, `brief --batch`'s, `--version --json` and the error object), declared once: its payload, key, JSON types (null among them only where it may be null) and meaning. `ADDED` names the fields a release adds, and `CHANGED_IN_2` registers each schema 2 change of meaning. The MCP tools serve `output_schema(payload)` as their outputSchema, and `tests/unit/test_agent_fields.py` prints every payload and checks it, the MCP schemas and docs/agent-json.md against them |
| `ratchetfile.py` | which ratchet bytes a command admitted. Every writer publishes from that captured input under a short lock and refuses an intervening edit |
| `gitpaths.py` | how Git path records become repository paths, preserving whitespace and Unicode separators. A name that is not UTF-8 comes back in its surrogateescape spelling and `readable` tells it apart; each reader decides what it means, and nothing here prints |
| `repotext.py` | how bytes crapkit did not write become text. One named kind per source: a file the repository owns (`repo_text`, refused by the byte), JSON (`repo_json`, and `JsonStream` for a coverage artifact read a chunk at a time), the marks file, git's free text and a runner's output (`lenient`), bytes handed back to git (`escaped`), a plugin's JSON as Claude Code reads it, source files and OS text. `tests/unit/test_decode_guard.py` fails on a decode policy spelled anywhere else |
| `lane_sources.py` | the content record: the git blob id each file under a lane's scopes held when its artifact measured it. `record` is the one rule: git's index gives the id of a file git status calls unchanged, and `gitio.worktree_blobs` hashes the rest through the repo's filters with one `git hash-object --stdin-paths`, each name prefixed with the root's path below the checkout's top (`git rev-parse --show-prefix`), because git reads a `--stdin-paths` name from the top and not from the cwd. The stamp keeps it as `blobs` and every staleness reader compares it, so commit history never decides. The index fast path trusts git's stat cache, so a same-size edit under a restored modification time keeps the old id, a named limit. It holds on Windows, where the change time is the creation time, and under `core.trustctime=false`; on Linux and macOS git sees the edit once the change time moves a second past the one it recorded |
| `lane_stamps.py` | what `.crapkit/artifacts.json` says, read once per command into explicit states (absent, unreadable, mangled, legacy, recorded). `read(root).refusal(artifact)` is the one refusal query: a reader that decides whether the artifact on disk may be scored asks it and nothing else, and quotes its `cause`. No other module parses the file. Writes replace the file in one step and copy each refusal into the snapshot store |
| `lane_freshness.py` | whether a lane's measurement still describes the tree. `Freshness` reads the stamp file once per command and gives each lane one verdict: its line numbers, per file for a stamp with blob ids (`file_note`), and whether `--reuse-unchanged` may reuse it (`reuse`). The `--reuse-artifacts` warning, the dark-line note, the report banner and reuse render that verdict and decide nothing of their own. `proof_parts` is the one proof builder for both lane kinds |
| `lane_outputs.py` | which declared files an attempt wrote. `owned` moves a lane's declared outputs under `.crapkit/aside/` before its attempts and puts a leftover back only where no attempt wrote one; its sha256 is what a refusal records. `put_back` returns what an attempt that never finished left there, and `lanes.measurement_owner` calls it once the lock is held |
| `named.py` | how a message names a list of files or functions: `first_few` gives the first three in the caller's order and a count of the rest. The GitHub Action's comment builder (`tools/action/comment.py`) calls it too, for its verdict line and for the changed-files step's log line, and `tests/unit/test_named_lists.py` fails on a copy in src, tools or `action.yml` |
| `sourcelines.py` | where a source's lines end: LF, CRLF and a lone CR, as the scores number them. Split source text with `source_lines`; `str.splitlines` also ends a line at a form feed and seven other characters. `line_starts` numbers a text by the reader's rule or by `LF_ONLY` and `ECMASCRIPT`, the rules git and the JavaScript coverage producers use |
| `istanbul_lines.py` | which of the reader's lines an istanbul record's positions sit on. `on_reader_lines` runs on every record before attribution; a file with a lone CR, U+2028 or U+2029 is read and renumbered from the rule its producer used |
| `score.py` | the coverage join: which coverage record scores a function. It owns `FnCoverage`, the record every coverage reader hands the join; `coverage_count`, which admits a producer's count as a nonnegative whole number or refuses it; and `span_owners`, the innermost-span rule that gives each position to the innermost span holding it. It also owns the coverage evidence join: `join_evidence` gives each line and branch of a `FileEvidence` (what an artifact without function records reports) to the innermost inventory span holding it and builds one `FnCoverage` per span that owns evidence, and `score_rows(evidence_by_path=...)` adds those records to the candidates it selects from, so a reader without function records writes no attribution of its own. `score` decides each row's coverage verdict (`cov`, `flag`, `cov_reason` and `cov_floor`) and the store keeps it; no reader rebuilds it. It imports no coverage adapter: the istanbul and coverage.py readers import these from it |
| `diffparse.py` | which lines a diff changed, on the lines a function span or a coverage report numbers. git ends a line at LF only and the reader also ends one at a lone CR, so `worktree_ranges` (a diff against the working tree) and `reader_ranges` (any other new side, such as the staged blobs) place each range by the new side's bytes. `changed_ranges` alone answers in git's numbers, and `git_span` turns a function's span into git's numbers before it goes to git |
| `coupling_cache.py` | which files keep landing in the same commits. `coupling`, `brief` and `worklist --batches` all read this one door, and it caches the ranked pairs in `.crapkit/coupling-cache-v2.json` beside the churn caches |
| `record_fields.py` | which extender fields a run stores; discovery by entry point, compute at the three run writes, read back by name with no extender import |

`store.py` gained a `run_rollup` table: one row per run per scope, filled the first time
something asks and pruned with its run. `trend` and `report` read it instead of
rescanning every scored row of every run, which makes both of them writers. The fill is
best effort, because two crapkit processes on one store can collide on it: losing the
cache is a cost, losing the command is a bug.
`history_totals` reads metadata and totals from one snapshot, then fills missing
rollups after that read ends. Override audits and pruning take the same write
transaction rule so retention cannot delete a run receiving an audit.

`src/crapkit/cli/` is the command layer. `cli/__init__.py`
exports only `main` and loads the parser when called. The parser names each handler's
family and imports that family only when dispatching its command. Import helpers from
their owning modules; there is no second export registry to maintain.

| Family | Subcommands |
|---|---|
| `parser.py` | `main` and the argparse tree; owns no subcommand itself |
| `scoring.py` | `inventory`, `coverage`, `rescore` |
| `verifying.py` | `verify`, `hook-precommit`, `test-scoped` |
| `queue.py` | `worklist`, `next-item`, `brief`, `claims` |
| `reports.py` | `runs`, `trend`, `digest`, `explain`, `overrides`, `report` |
| `ratchet_cmds.py` | `ratchet` |
| `analyses.py` | `duplication`, `coupling`, `mutate`, `mcp` |
| `admin.py` | `init`, `doctor`, `watch` |
| `maintenance.py` | `clean` |
| `claude_hook.py` | `claude-hook` |
| `_shared.py` | helpers more than one family reads |

`claude_hook.py` carries two rules the other families do not, and both are load-bearing.
Its module scope imports stdlib only, because every edit on the machine pays for it. And
it never opens the snapshot store. Opening an older store can still migrate it, and
a per-edit hook has no reason to read or change snapshot state. The hook writes bounded
step state under `.crapkit/steps/` and nothing else.

Eleven reader modules sit beside the core. `analyze.py` imports each one, all but
`lizardcognitive.py` inside its `deferred_pygments()` block:

| Module | What it does |
|---|---|
| `lizardcognitive.py` | Sonar-spec cognitive complexity as a lizard token-stream extension, so every language pays the same rules with no second parse |
| `lizardrust.py` | reads Rust where lizard's reader reads C: `match` arms (lizard #494), signatures, `\|\|` or `&&` with no operand, let-else, a `for` that is no loop, bodiless signatures, parameter commas and patterns, the nesting keyword set; it also ends a `//` comment at its line |
| `lizardlinecomment.py` | ends a `//` comment at its line in lizard's Java, Swift and JavaScript-family readers, where lizard spliced the next line after a trailing backslash as only C does; Go, Zig and Rust take its `LINE_COMMENT` in their own tokenizers |
| `lizardpython.py` | reads a Python def's signature to its body colon, where lizard ended some defs inside their signature (crapkit #72) |
| `lizardgolike.py` | Go and Zig readers that end a signature where the language does, so a function type opens no function, a result type's braces are not the body, and a parameter's own type holds no parameters; `peek` sees each raw token before any counter (`analyze._ReaderLookahead`) |
| `lizardclike.py` | C, C++ and Objective-C readers under lizard's own class names. They count every declared parameter, list the functions after a `<` comparison that lizard read as a template bracket, keep an attribute, a braced trailing return type or an instance-variable block from naming or inventing a function, list the members of a class defined inside a function, and respell the `&&` of a C++ reference so no counter reads it as a logical and |
| `lizardjava.py` | a Java reader under lizard's own class name. It reads an annotation's arguments to their own `)`, keeps the token after a bare annotation, reads enum constant bodies, interface-field anonymous classes and annotation element defaults, counts every declared parameter, and names a method nested in a method once |
| `lizardshell.py` | a shell reader, because lizard ships none and answers `.sh` with `CLikeReader` instead of an error |
| `lizardpowershell.py` | a PowerShell reader, same reason, plus a cp1252 decode fallback |
| `lizardswift.py` | reads a Swift name as a name: `super.init(...)`, `r.get()`, `Socket(protocol: p)`, `return type` and `#fileID` open no function and drop no brace, a failable `init?` is listed, a raw identifier (`` `a b` ``) is one name, and a closure after a comma keeps its brace |
| `lizardkotlin.py` | reads a Kotlin expression body as the function's body up to the expression's end (lizard #493), names an extension function `Int.sign` and a property getter after its property, and reads `m.get(k)` as a call, not an accessor |
| `lizardtypescript.py` | separates JavaScript and TypeScript expression arrows at commas and preserves their source spans; refuses unresolved TypeScript angle syntax; blanks the template-literal characters lizard's tokenizer misreads, such as a nested template's backticks, before a JavaScript-family reader sees the file |

Registration belongs at that module scope and nowhere else. A `ProcessPoolExecutor` child
imports `analyze.py`, so a reader registered anywhere later leaves spawned workers
measuring with the readers lizard shipped and reporting plausible wrong numbers.

Unused `discover.py` was removed. Live configuration discovery remains in `rootfind.py`.
Reference implementations for analyzer and coverage comparisons live in test support,
not in the installed package.

## Standing rules

Six rules the suite cannot fully police. Break one and the failure surfaces somewhere
else, usually later, usually as a plausible wrong number.

- **Every function you add or edit sits at or under its scope's `target` in this repo's
  own `crapkit.toml`: 6 for `src` and `tools`, 5 for `tools/accuracy`.** The pre-commit
  gate refuses the rest; the section below says what a refusal means.
- **Register a new command once, in the parser.** Import helpers directly from their
  owning family module. Keep `crapkit.cli.main` as the public process entry point.
- **Change what a metric measures and raise the number of each language or coverage
  reader the change moves, and `ANALYSIS_VERSION` by one, in the same change.** The
  numbers live in `ANALYSIS_VERSIONS` in `analyze.py`, one per language, and
  `READER_VERSIONS` in `coverage_format.py`, one per coverage reader; `ANALYSIS_VERSION`
  is their revision. A new language enters at 13 (`FIRST_ANALYSIS_VERSION`) and a new
  reader at 1 (`FIRST_READER_VERSION`), and neither raises a number. The analysis cache
  keys each file on its language's number, so a Go fix re-reads the Go files alone. The
  ratchet stamps every marks file with the version that produced it, and `verify` refuses
  to weigh fresh scores against marks another version signed. 0.4.5 bumped it to 8,
  because shell blocks now nest. Without the raise nothing refuses, and 40k marks are
  quietly compared against numbers they never described. Update the pinned literal in
  `tests/unit/test_analysis_versions.py`, then re-measure `GOLDEN_RECORDS`
  in `tests/unit/test_analysis_cache_identity.py` on every Python the CI runs and set
  `GOLDEN_ANALYSIS_VERSION` to the new version; a test fails until you do. Declare the
  change too: `python tools/accuracy/change_control.py declare` appends the
  `metric-digests.tsv` row for the new version, and the pre-push hook refuses the push
  until it does.
- **Read a lane command with `lane_command.command_steps`, `shell_words` or
  `shell_segments`, never `str.split()`.** A whitespace split breaks a quoted interpreter
  path at its space and reads `-k "not slow"` as three positionals. They read the command
  the way the shell that will run it reads it, sh on POSIX and cmd.exe on Windows
  (`config.SHELL_IS_CMD` says which), and `command_steps` then reads a `bash -c` or
  `sh -c` payload with sh's rules. The full-suite guard, doctor's pytest-cov probe and
  data-file check, and the lanes hint all read `command_steps`.
- **Own commands that can time out or be cancelled through `procs.run_owned`.**
  `run_bounded` is the shell-command adapter. Windows Jobs and POSIX process groups
  cover descendants; guardians retain protected leases until cleanup finishes.
  Keep artifact and checkout leases around the owned command so a cancelled suite
  cannot keep writing after another caller acquires its resources.
- **Ask `universe.owning_scope` which scope owns a path.** Ownership was decided three
  ways once, and `brief` handed out a function's lane and test command from one scope and
  its ceiling from another.

## Tests first

Write the failing test at the public seam before the fix. New behavior lands with a test
that fails on the parent commit. A bug fix lands with the test that reproduces it.

## The cc <= 6 gate

Every function you add or edit must sit at or under its scope's `target` in this repo's
own `crapkit.toml`: 6 for `src` and `tools`, 5 for `tools/accuracy`. The pre-commit hook
runs `python -P -m crapkit hook-precommit` over the staged blobs:

    crapkit gate: 1 staged function(s) exceed the CRAP ceiling of 6 (with no coverage known, CRAP is at least ccn):
      ccn   7  calc/report.py:39  tally( rows , low , high , invert , label , pad , strict )
    decompose before committing (coverage cannot save a function above the target).

Exit 6 blocks the commit. Decompose until every touched function passes. A refusal is
design feedback, not a threshold to widen.

The hook pardons a function the committed ratchet already carries a mark for, and
reports the count on stderr. Touching signed debt does not refuse the commit; `crapkit
verify` is what fails a mark that rises.

One pardon, over the CRAP range each gate knows. A mark pardons a function while that
range sits at or under it. `crapkit verify` knows the exact CRAP and `crapkit rescore
--gate` the fresh ccn over the last run's coverage. Both hooks read a blob or a working
tree with no coverage, so their range runs from the ccn up to the untested CRAP: a ccn
past the mark is refused at the commit, and a range across it passes, with a warn when
its ccn rose. So an edit that pushes signed debt past its mark by coverage alone still
commits, and verify then refuses it with exit 6. Exit 7 stays for a mark that rose in a
function the diff never touched.

`CRAPKIT_OVERRIDE_REASON` is a human granting audited debt (alert, ratchet entry and
snapshot record, all three or nothing). On a marked function whose ccn passed its mark it
passes the commit and keeps the mark, so `crapkit verify` still fails the rise. Leave it alone.

## Determinism is the product

- Marks only fall. `ratchet seed` admits new debt, `prune` drops gone code, `merge` is
  the git driver. None of them raises a mark.
- No wall clock in scoring paths. The churn window ends at HEAD's commit date, and churn
  weights and burn-down ages anchor on the newest commit in the log, so a fixed tree
  reports byte-identically. `git log --since=N.months.ago` reads today's date: cut a
  window with `--since=@<seconds> +0000` at a cutoff computed from a commit's date
  (git 2.43 for Windows wraps a `--max-age` past 2038).
- JSON is sorted-keys and carries no timestamps in rows.
- The same bytes on every OS and Python. `tests/goldens/machine_outputs/` holds the 17
  outputs a program reads (`tests/e2e/test_machine_outputs_match_on_every_os.py`), and
  `tests/goldens/help_words.txt` the words of every help screen
  (`tests/unit/test_suite_pins_colour_and_width.py`); every CI leg reads the same copies.
  Rewrite them with `CRAPKIT_WRITE_GOLDENS=1` for a change every OS makes, and commit the
  diff with it. A row that fails on one OS only is the bug the copies exist to catch.

## The docs are pinned to the code

`tests/unit/test_cli_docs_contract.py` diffs README's `## Subcommands` table against the
argparse parser in both directions. Add, rename or drop a subcommand and you update that
table in the same commit, or the suite fails.

`test_docs_claims_contract.py` and `test_handle_docs_contract.py` go further: a transcript
quoted in the docs is compared against the string the code emits, and a documented field
name against the payload that carries it. Reword a message and the page that quotes it
fails, not a reader.

## crapkit scores itself

`crapkit.toml` and `crapkit-ratchet.tsv` at the repo root are live.

    python -P -m crapkit coverage
    python -P -m crapkit verify

must stay green on your branch.
