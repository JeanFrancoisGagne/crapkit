# crapkit

A per-function CRAP scorer: it reads the coverage artifact a repository's own test suite writes, inventories every function's complexity, joins the two into one score per function, ranks the worst by how often their files change, and gates new code against a committed record of accepted debt.

## Language

### The score

**CRAP**:
The per-function score, complexity squared times uncovered risk cubed plus complexity. The number every view exists to show.
_Avoid_: crap score, risk score, grade (a grade is a letter over a scope)

**Ceiling**:
The highest CRAP a function may carry before it is over; one per repository, overridable per scope. Since coverage can at best collapse CRAP to complexity, a ceiling is also a complexity limit.
_Avoid_: target (that is the configuration key that sets a ceiling, not the concept), threshold, limit

**Coverage**:
The share of a function's counters the suite ran, read from the artifact in branch, then statement, then invoked order; never measured by crapkit itself. A function with branches scores branch coverage, one with no branches falls back to the share of its statements that ran, and one with no statements to invoked-or-not: 1 if the suite called it, 0 if not. Python's `and` and `or` add to complexity, but coverage.py records no branch arc for them, so a short-circuit the suite never took leaves the share unchanged.

**Coverage verdict**:
One row's `cov`, `flag`, coverage reason (`branch`, `statement`, `invoked`, `silent-file`, `no-evidence` or `excluded`) and coverage floor (`shared-span`, `def-line` or none). Defined apart from Verdict, which is verify's outcome.

**Coverage criterion**:
Which counter the score used: `branch`, `statement` or `invoked`.

**Coverage floor**:
A row in a measured scope scored as uncovered because another function, or its own `def` statement, shares its lines.
_Avoid_: floor (that is worklist admission)

**Coverage evidence**:
The line and branch hits an artifact reports without function records, which score attributes to inventory spans, each line and branch to the innermost span holding it. A span that owns evidence reads branch coverage when it owns a branch and statement coverage otherwise, never invoked-or-not.
_Avoid_: line coverage (the share of a function's lines that ran is one number read from the evidence, not the evidence)

**Unmeasured**:
A row no measurement stands behind: its scope has no lane (`no-lane`) or asks for none (`cc-only`), or rescore finds no row in the run for a function added or renamed since. It scores at coverage 0.0 all the same; payloads carry `unmeasured: true` beside that stand-in, and text says `not measured`.
_Avoid_: untested (an untested function was measured, and no test reached it)

**Risk**:
What ranks the worklist: complexity times recency-weighted churn. Not the CRAP score.

**Remedy**:
The one-word action attached to a scored row: `decompose`, `split-lines`, `add-tests` or `ok`. brief and next-item judge it against the ceiling crapkit.toml holds when they read the row; worklist prints the verdict the run stored.

### Naming a function

**Twin**:
One of several functions that one file gives the same long name. Each takes its own ratchet key: the first keeps the bare name, and later ones take `#2`, `#3` in file order. A bare twin name selects the worst twin.
_Avoid_: duplicate (a near-copy that shingles find)

**Handle**:
The short name a payload prints for a function: the bare identifier, `NAME#N` for a twin, or `(anonymous)#N` for a function lizard could not name. It survives an edit above the function; a start line does not.

### The corpus

**Scope**:
A named set of path prefixes and languages that shares one ceiling and one set of lanes.

**Lane**:
One configured test command that writes one coverage artifact for the scopes it lists.

**Visible lane**:
A lane without `role = "held_out"`. A bare `coverage` and every `verify` run the visible lanes, and agent readers read only what they measured.

**Held-out lane**:
A lane with `role = "held_out"`. It runs only by name, `coverage --lane NAME`, and no agent payload names it, its tests, the lines only it ran or its runs. Plain `doctor` lints and lists it; `doctor --visible-only`, which `check_config` sends, leaves it out. Its artifact, results file and lane log stay on disk.
_Avoid_: hidden lane, private lane (the key is `role`)

**Toolchain**:
The runner a lane's command runs, read from the command, else from the package.json script it runs, else from devDependencies. No config key names it. A runner named in the command or the script turns on runner-specific hints; only one named in the command turns on refusals. doctor prints all three, and "runner unknown" when none names one.
_Avoid_: parser (that is how crapkit reads the lane's artifact)

**Coverage provider**:
The package vitest loads to measure coverage, @vitest/coverage-v8 or @vitest/coverage-istanbul, built for one vitest major. doctor FAILs a vitest lane whose node_modules holds neither, and quotes the install line at the repo's vitest major.
_Avoid_: plugin, reporter

**Lane log**:
The file a lane's output streams to, `.crapkit/lane-<name>.log`, kept as the command wrote it, colour included. A refusal quotes its tail as plain text.

**Launcher token**:
`{python}` or `{python:DIR}` in a lane, scoped-tests, retest or mutation command: the python the command names, spelled so either OS can read the committed file. The loader reads it as `python` on Windows and `python3` elsewhere, or as the launcher inside the venv at DIR (`DIR\Scripts\python.exe`, `DIR/bin/python`). `init` writes it.
_Avoid_: placeholder (that is `{files}`, `{tests}` or `{names}`, filled in when the command runs)

**Inputs**:
The root-relative paths a lane declares its command reads. While none of them changed since the artifact's commit, `--reuse-unchanged` reuses the lane instead of rerunning it.
_Avoid_: dependencies, sources (a scope's paths are its sources)

**Artifact**:
The coverage file a lane writes and crapkit reads.
_Avoid_: report (a report is crapkit's own HTML page)

**Stamp**:
What a lane run records beside its artifact in `.crapkit/artifacts.json`: the commit, the reuse proof or why it did not hold, and the lane's content record. Read once per command.

**Content record**:
The git blob id of each file, the id `git add` would store, taken when a lane or a scored run read it. Freshness compares these ids with the tree; git's index answers for a file its stat cache calls unchanged, so a same-size edit under a restored modification time is a named limit. It holds on Windows, where the change time is the creation time, and under `core.trustctime=false`; on Linux and macOS git sees the edit once the change time moves a second past the one it recorded.
_Avoid_: digest, snapshot (a snapshot is a run in the store)

**Leftover**:
The artifact a lane's failed attempt left in place, which is the previous run's file. Reuse refuses it while it holds the same bytes.

**Exclude**:
A glob that removes files from the corpus before inventory.

**Suppression**:
A comment or config edit that tells a coverage tool to leave lines or files out of the count: coverage.py's `# pragma: no cover` and `no branch`, istanbul, c8 and v8 ignore comments, and edits to `omit`, `exclude_lines`, `exclude_also`, a lane's `--cov` words, or `crapkit.toml` `[exclude]` globs and scope `paths`. `verify` lists each one as a `SUPPRESSION` line and a `suppression` item in `findings`; the listing is a report, never a refusal, and moves no exit code.
_Avoid_: exclude (that word is crapkit's `[exclude]` globs, which drop whole files from the corpus)

**Unanalyzable file**:
A source file the analysis names on stderr and scores as zero functions, because lizard failed on it or a Python def in it was read no further than its signature. Every run tries it again. A gate refuses a changed one, because it judged none of its functions, and no override grants past it; the advisory hook names it after the edit, and doctor WARNs about each one the newest run could not read. JSON calls it an unread file.
_Avoid_: skipped file (nothing about it is silent)

**Unreadable name**:
A file name git gives in bytes that are not UTF-8, so no row, mark or cache can be keyed on it. git's listings hand it on as a value; the scope assignment judges it. When a scope takes the name, the command refuses with exit 3 and the `git mv` fix. Under `--json`, `verify` lists it as an `unreadable_name` item in `findings`, and any other command's error object lists it in `unread_files`, each item `{path, reason, dirty}` as `gate.unread_files` holds an unread file; `check_gate` returns that refusal as a verdict with `gate.ok` false and the name in `gate.unread_files`. Any other tracked or staged one is left out, named once on stderr and listed in `unreadable_names`; a `rescore` argument no scope takes is left out with one stderr line, and `check_gate` judges it 0. `explain`, `brief` and `ratchet move` answer for the one file they are handed, so they refuse such a name whether a scope takes it or not. An untracked one is a change to the lanes that read it. At a gate, a scope-taken one is the unreadable_name finding kind: exit 3, ahead of every other finding, and never granted by an override.
_Avoid_: unanalyzable file (lizard read that one)

### Runs

**Run**:
One scored snapshot: an inventory joined with the artifacts of the lanes that ran.

**Partial run**:
A run in which some declared lanes did not run; never a baseline.

**Held-out run**:
The run of kind `held_out` that `coverage --lane NAME` writes for a held-out lane: never a baseline, and no agent reader picks it. Plain `runs` lists it and `runs prune` deletes it; `runs --visible-only`, which `list_runs` sends, leaves it out. A run written before the lane had the role is a `coverage` run, and agents read it until a newer run replaces it and a prune deletes it.

**Positionless run**:
A stored run written before crapkit recorded where same-line functions sit. Its same-line twins cannot be told apart: a function's history leaves the run out, and a command that must read the twins from it, such as a seed, refuses and names the run.
_Avoid_: legacy run (`legacy` is the `runs` kind of a run stored before crapkit recorded run kinds)

**Fresh**:
Every file the run scored holds the bytes the run recorded (`stale` is `false` and `scored_changes` is `0`). Defined at run level, apart from Lane freshness verdict, which judges one lane's artifact.

**Stale**:
At least one file the run scored holds other bytes now than the run recorded, deleted files included (`stale` is `true` and `scored_changes` is above `0`). A moved HEAD with the same scored bytes is fresh; `stale` is `null` when crapkit cannot tell (git failed, or the run recorded no content). Defined at run level, apart from Lane freshness verdict, which judges one lane's artifact.
_Avoid_: out of date (say whether the run's scored files or a lane's artifact moved)

**Scored changes**:
How many files a run scored hold other content now than the run recorded, deleted files included; null when crapkit cannot compare. `0` is the only value that says the run's numbers describe the files on disk.

**Lane freshness verdict**:
Whether one lane's line numbers still hold: `fresh`, every file under its scopes that moved since its artifact measured them (`changed`), git's message when it could not say (`git_error`), and a `state` naming which answer it is. crapkit judges it once per command, after the run writes its stamps, and the `--reuse-artifacts` warning, `coverage --json` and `verify --json` print that one record. It asks about one lane's measured bytes, where Fresh, Stale and Scored changes ask about the run's scored files; it is not a Verdict, which is verify's outcome.
_Avoid_: lane staleness (say which files moved)

**Baseline**:
The trusted earlier run a verdict compares against.

**Newly scored**:
What the digest calls a function that the older run of its pair holds no row for, when that run scored no function in the function's scope: a scope added to crapkit.toml since then, say. The code may be years old; only its measurement is new.
_Avoid_: new (a new function sits in a scope both runs scored)

**Named baseline**:
A run that `--baseline ID` names for verify, ratchet seed or ratchet prune. It steps past the rule that a failed verify taints later runs, and nothing else: a failed verify, a hook run, a partial run or an inventory run is still refused.
_Avoid_: forced baseline, override baseline

**Verdict**:
The outcome of `verify`: the gate result, ratchet regressions and new test failures against the baseline. A lane whose declared junit `verify --reuse-artifacts` reused and could not read leaves no verdict: verify exits 5 and stores nothing.

**Finding kind**:
One row of verify's table of findings (`verify.FINDING_KINDS`): unreadable name, gate violation, ccn limit, coverage limit, unread file, ratchet regression, crossing, new failure, diff uncovered, overridden, carried, suppression, added mark and changed function, in that order. A row gives the kind's exit code, whether it fails the verdict, whether an override may grant it, and its text line, its item in the `findings` list `verify --json` prints and its SARIF result; no kind has a `--json` key of its own. The first failing kind present sets verify's exit: 3, then 6, 7, 8 and 9; overridden, carried, suppression, added mark and changed function are reports and fail nothing. Every printer, the dirty split and both override paths read the rows, so a new kind is one row and its detector.

**Unread file**:
The finding a gate makes for a changed Unanalyzable file: exit 6, after any gate violation, and never granted by an override, since no function in it was judged. The `UNREAD` line names it; `verify --json` lists it as an `unread_file` item in `findings`, and `rescore --gate --json` and `check_gate` list it in `gate.unread_files`.
_Avoid_: unreadable (that word is the name's)

**Unparsed junit**:
A junit a lane declares as its `results_artifact` that `verify --reuse-artifacts` reused and could not parse, so no test in it was checked. verify exits 5 and stores nothing; running it without `--reuse-artifacts` writes the junit again.
_Avoid_: unread file (that is a source file no reader could read)

**Forgiven failure**:
A test failure the fresh run and the baseline both have. It is not new, so it fails no verdict; the OK line counts it. When the baseline recorded no failure list for a lane, the newest trusted run at or behind it that did stands in for that lane.
_Avoid_: known failure, ignored failure

**Flake retry**:
verify's rerun of its new failures through a lane's `retest_command`, before it decides exit 8.

**Retried pass**:
A new test failure that passed its flake retry. It fails no verdict, the OK line and `retried_passes` name it, and a later verify never forgives it as a baseline failure.
_Avoid_: flaky failure, forgiven failure

**Gate**:
The rule that a new or changed function may not exceed its ceiling. One gate module holds it, with the touch, pardon, unread-file and unreadable-name rules, and four gate adapters call it, each mapping its findings to its own exits and lines: the pre-commit hook (`hook-precommit`), `rescore --gate` with the `check_gate` MCP tool over it, `verify` (which the Action runs) and `claude-hook`.

**Advisory**:
What `claude-hook` prints after an agent's edit lands: exit 2 and stderr naming each changed function over its ceiling, or naming a changed file it could not judge because no reader could read it or git could not report the change. It blocks nothing. After a `Bash` event it judges each file's bytes once per session.
_Avoid_: gate, block (the edit is already on disk)

### Debt

**Ratchet mark**:
A committed record that one function is allowed to sit at a known CRAP; it may only tighten. A mark follows its function through a signature edit inside its file when the old key has left the file and exactly one mark that left matches the function's bare name: that is a carried mark.
_Avoid_: exemption, baseline entry, whitelist

**Carried mark**:
The mark `keys.resolve` gives an unmarked function when its old key left the file, exactly one mark that left shares its bare name, and no other unmarked function holds that name. `rescore --gate`, `check_gate`, `verify` and both hooks pardon the function against it by the usual rule and print one line naming both keys, and `rescore --gate` reads its CRAP from the coverage the baseline run holds under the old key; twins, several such marks or several such functions refuse, naming each key and the `ratchet move --function` command.
_Avoid_: inherited mark, renamed mark

**Metric stamp**:
The rules each scope's marks were recorded under: one line per scope naming the analysis number of each of its languages and its coverage mode, beside the lizard version. This per-scope form is the only one crapkit writes. The single `crapkit-analysis=N lizard=X.Y.Z` line is the form 0.8.x wrote: crapkit still reads it, and a write that adds no number keeps it as it was. `ratchet seed` sets the stamp to the metric of the run it read, and verify refuses marks in a scope whose rules moved since they were recorded.
_Avoid_: version header

**Pardon**:
A ratchet mark lifting a gate breach, by one rule over the CRAP range each gate knows: an exact value for `verify`, the overlay bound for `rescore --gate`, ccn up to the untested CRAP for both hooks. A mark pardons while that range sits at or under it; a range whose low end passes it is a ratchet regression. A range across the mark passes, and both hooks warn when its ccn rose, since only coverage says which side the CRAP sits on.

**Ratchet regression**:
A marked function whose CRAP rose above its mark; never overridable.

**Crossing**:
An unmarked function no diff span touched that sat at or under its ceiling in the baseline run and is over it now, mostly because tests that ran it were deleted. verify fails it at exit 7, after a ratchet regression, and an override may grant it. It is not a ratchet regression: no mark judges it. A function an earlier trusted run of either commit already measured over its ceiling is a score that bounces, and verify names it on stderr instead.
_Avoid_: regression (that word is the marked kind's)

**Claim**:
A session's hold on a function it is refactoring, so two sessions do not take the same item.

**Override**:
A written reason attached to a verdict that accepts a gate violation once; recorded in the audit trail.

### The worklist

**Worklist**:
The ranked view of every admitted function: active rows first, dormant rows after.

**Floor**:
The minimum complexity for admission to the worklist.

**Hot promotion**:
Admission under the floor because the file changes often.

**Active / dormant**:
Active rows are ranked by risk; dormant rows have no recent churn.

**Churn window**:
The months of history churn reads (`churn_window_months`), counted back from HEAD's commit date, never from today's. A commit counts while its commit date is at or after the window's cutoff; its recency weight reads the author date. The cutoff is that many months before HEAD's commit date on the UTC calendar, the same instant in every time zone.
_Avoid_: floor for the window's start (Floor is worklist admission); call it the cutoff

**Shallow clone**:
A checkout that holds only part of its history (`git clone --depth N`, the `actions/checkout` default). Churn, mark ages and repayments count only the commits it holds, so worklist, next-item, brief and ratchet report carry `shallow: true` and print one line naming `fetch-depth: 0`, and `ratchet report --enforce` refuses to judge the debt policy there.

### Mutation

**Killed mutant**:
A mutant whose suite failed a test or ran past `mutation_timeout_seconds`. A timeout counts as killed and is reported apart, as `timed_out`.

**No verdict**:
A mutant whose suite ran no test (exit 5, pytest's "no tests collected"). No test judged it. It is counted as `no_verdict` outside `killed` and left out of the kill rate (`killed + survived + no_verdict = mutants`).
_Avoid_: a plain kill, for a suite that never ran a test

### What crapkit prints

**Next step**:
The command a refusal or note tells its reader to run next. It names `crapkit` when PATH finds this installation's console script, and otherwise the running interpreter spelled with forward slashes, so Git Bash, cmd.exe and PowerShell run it as printed. A segment of the interpreter path that holds a space is quoted on its own, so the line never opens with a quote; only cmd.exe loses one case, a venv in a spaced directory with no 8.3 short name (docs/adr/0003). The brief packet's `commands.*` say `crapkit`, or `uvx crapkit` when uvx ran the command that built the packet.

**Typed path**:
A path a message quotes back the way the reader typed it, in single quotes with one backslash where they typed one. A lane or scope name keeps its repr.

**Record field**:
A namespaced per-row value an installed extender registers, stored beside the run and never a core column.
_Avoid_: field alone, which names a JSON key

### Steering

**Step**:
One agent edit event judged through the gate module (`crapkit.step.run` and `crapkit step`). A step takes an event kind (`start`, `end` or `stop`), a working directory, an optional session id and edited paths, groups each path under its nearest `crapkit.toml`, skips unconfigured paths without starting git and mid-rebase roots, and returns a `StepResult` without blocking or writing a run.

**Step result**:
The structured answer `step.run` returns and `crapkit step --json` prints: `event`, `session`, `step`, `outcome` (`silent`, `advice` or `unjudged`), `coverage_source` (`last_run` or `none`), `store` (`null` or a `StoreUnavailable` reason), `cap_bytes` (`2000`), and `roots[]`, where each root holds its config `root`, its `files[]` (`path`, `scope`, `ceiling`, `state`, `reason`) and its `functions[]` (`path`, `line`, `handle`, `ccn`, `crap`, `cov`, `crap_bounds`, `finding`, `mark`, `base_ccn`, `carried_from`, `mark_ambiguity`, `history`).

**Session notice**:
The short notice (`crapkit.step.session_notice`, within 600 bytes) built from `crapkit.toml` alone with no store open and no git spawn: CRAP in words, each scope's ceiling from `Config.ceilings`, capped repo and scope `notes` (naming the omitted count and `crapkit brief` when cut), tests first, advisories follow edits, and (while `stop_check` is on) that one gate check runs at stop. Delivered synchronously at Claude Code `SessionStart` (with the plugin/CLI version-skew line appended when `$CLAUDE_PLUGIN_ROOT` disagrees with the CLI on `PATH`), in `crapkit step --event start`, and in `crapkit mcp` `initialize` instructions (without the version-skew line). Turned off with `session_notice = false` under `[crapkit]`.

**Stop check**:
The synchronous `Stop` gate check (`crapkit step --event stop` and Claude Code's `Stop` hook under protocol 2): reads dirty claimed files from `gitio.status_names` (sorted, capped at 25), judges them through `gate.judge` the way `rescore --gate` does over the last run's coverage via `SnapshotStore.read_only` (else the ccn-only bound, never migrating the store and running no test suite or coverage), and blocks a Claude Code stop at most once per session (`decision: "block"`, recorded in `.crapkit/steps/<session_id>.json`). `stop_hook_active: true`, a second stop in the same session, `stop_check = false` under `[crapkit]`, protocol 1, and every importing harness's stop payload stay silent on exit 0.

**Step packet**:
The bounded text `crapkit step` prints and `crapkit.step.render_text` renders purely from the step result JSON: the advisory head line, visible changed functions highest CRAP first (with last-run coverage or CRAP bounds and step history), the count of rows left out, the coverage source, the four-line recipe, and the exact UTF-8 byte length within `cap_bytes` (2,000 bytes). A harness that wants its own wording renders the step result JSON itself.

**Advisory**:
Mid-session feedback printed after an edit lands (`crapkit step` or `claude-hook`), naming changed functions over their ceiling, marked rises, or unjudged files. It blocks nothing; `hook-precommit` and `verify` remain the enforcement gates.
_Avoid_: gate, block (the edit is already on disk)

**Host adapter**:
A thin CLI layer that translates one agent host's hook payload into a `StepEvent`, calls `step.run`, and delivers the returned `StepResult` through that host's channel and exit code. Every host without an adapter calls `crapkit step` directly.
