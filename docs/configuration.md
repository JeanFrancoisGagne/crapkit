# crapkit.toml

`crapkit.toml` defines the project root, scopes and measurement commands. First time here?
Read [First run](first-run.md) first: three complete configs to start from. The root can sit
below the Git repository's top directory. `crapkit init` writes a starter; this page lists
every key. Use [Adoption](adoption.md) for scopes and test layout, [Coverage lanes](lanes.md) for runners.

Five dials carry almost every decision you will make. Everything else has a default you can
leave alone:

| Dial | Key | Decides |
|---|---|---|
| the CRAP ceiling | `[crapkit] target` | the highest CRAP a function may score, repo-wide or per scope |
| the floor | `[crapkit] worklist_floor` | how small a function has to be before the queue ignores it |
| what is scored at all | `[exclude] globs` | which files leave the corpus for good |
| what is measured | `[[lane]]` | which command produces coverage, and for which scopes |
| what an agent runs | `[crapkit.scoped_tests]` | the test command a packet hands back at step 4 of the loop |

Four tables hold them: `[crapkit]`, `[[scope]]`, `[[lane]]`, `[exclude]`.

[crapkit.schema.json](../crapkit.schema.json) is the machine authority, and
`crapkit doctor` rejects any key not on it, except two
[deprecated retention keys](#crapkit) it only warns about:

```
$ crapkit doctor
resources: up to 8 analysis worker(s) per pool, 8 shared slot(s); lane log limit 16777216 bytes per file
FAIL unknown key crapkit.churn_windo_months - crapkit ignores it (typo?); [crapkit] accepts these keys: alert_command, analysis_worker_budget, analysis_workers, ccn_goal, ccn_max, churn_window_months, coverage_goal, coverage_min, crap_goal, debt_max_age_months, diff_uncovered_max, log_max_bytes, max_parallel_lanes, mutation_command, mutation_timeout_seconds, mutation_workers, notes, ratchet_file, repayment_min_per_30d, scoped_tests, session_notice, step_coverage, stop_check, target, tighten_max_jump, worklist_floor, worklist_top
doctor: 1 problem(s)
```

The loader stays lenient so a config survives version skew: it ignores an unknown key at load
time, and only `doctor` fails on it. Every rejection the loader *does* make (a bad language,
an unknown parser, a lane naming an undeclared scope, a negative `timeout_seconds`) exits 3.

---

## File paths and root discovery

Without `--repo`, CLI commands find the nearest `crapkit.toml` at or above the
current directory. A `.git` entry stops the search. With `--repo PATH`, that path
names the exact project root; the flag belongs after the subcommand. A directory with
none refuses with exit 3 and a line that names `crapkit init`, `--repo`, and the
`crapkit.toml` files the checkout tracks, spelled from where you stand. `init` does
not search: it writes `crapkit.toml` into `--repo PATH` or the current directory,
each read by the rules below.

`hook-precommit` also looks down. Git runs a hook at the repository's top, so when
no `crapkit.toml` sits at or above it, the gate runs in each root below that owns a
staged file, nearest configuration winning, and prints paths from the top. Outside a
commit with nothing staged it runs in every root whose `crapkit.toml` git tracks.

Git names every tracked file one way: relative to the root, with `/` between
directories, in the letter case its index holds. crapkit reads each spelling below
as that one before it compares the path with a scope, a mark or a stored row.

| File argument | Meaning |
|---|---|
| Relative path with a discovered root | Relative to the current directory, then rebased to the project root. |
| Relative path with explicit `--repo` | Relative to the named project root. |
| Leading `./` | Dropped: `./src/a.py` is `src/a.py`. |
| Absolute source path | Accepted when it resolves inside the project root, reached through a symlink, a junction or a lower-case drive letter too. |
| Windows backslash | A directory separator on Windows; a literal filename character on POSIX. |
| Letter case | On a disk that ignores case (Windows NTFS, macOS APFS by default), `SRC/App.py` names the file git lists as `src/app.py`, and crapkit uses git's spelling. On a case-sensitive disk (Linux ext4) the case has to match. |
| Git Bash and WSL paths (Windows) | `/c/repo/src/a.py` from Git Bash or MSYS and `/mnt/c/repo/src/a.py` from WSL read as `C:\repo\src\a.py`, unless the current drive holds a literal `\c\repo`. This covers `--repo` too, for `init` as for every other command. |
| Extended-length and admin-share paths (Windows) | `\\?\C:\repo`, `\\?\UNC\localhost\C$\repo` and this machine's own `\\localhost\C$\repo` read as `C:\repo`. |
| Network share root (Windows) | A root on a network share, such as `\\server\share\repo` given to `--repo` or standing as the working directory, exits 3 before any lane starts and before `init` reads the tree. cmd.exe cannot start a command in a UNC directory and would run every lane in `C:\Windows`. The refusal ends with the command that fixes it, `Map the share to a drive letter (net use Z: \\server\share) and run crapkit from Z:\repo`. A root typed on a mapped drive keeps that letter, for the CLI and for an MCP call's `repo` alike. |
| Bytes that are not UTF-8 | The path resolves as the OS spelled it, so a checkout under a directory named in Latin-1 places its files like any other. When the root-relative name itself is not UTF-8 and a file exists under it, the command exits 3 naming the rename, since no row can key that name. With no file behind it, each such byte reads as U+FFFD and the command answers as it does for a missing file. |

    crapkit: src/caf\xe9.py is named in bytes that are not UTF-8, and crapkit reads every path as UTF-8: rename it (git mv) to a UTF-8 name

These rules apply to source arguments such as `brief`, `explain`, `rescore`,
`test-scoped`, `ratchet move`, `mutate --files` and `claims release`, and to
`next-item --exclude`, where a fragment drops a leading `./`, reads `\` as `/` on
Windows and ignores letter case where the disk does. The `claude-hook` exception
gets its root from its input payload, and reads the payload's `file_path` and `cwd`
by the same rules. [MCP tools](agent-json.md#mcp-server) pass their `path` and
`repo` to the same readers, so a relative path is relative to the server's
selected root.

A path in a CLI argument follows the rules of the OS it was typed on. A path
crapkit reads out of a file follows one rule everywhere, because the file may come
from the other OS: `crapkit.toml`, coverage reports and JUnit reports separate at `\`
on every OS. So a tracked file whose name holds `\`, which Linux and macOS allow, is
unsupported: a coverage report's key for it reads as a path with one more directory,
and the file scores untested. `crapkit doctor` names each such file in one WARN:

```
$ crapkit doctor
resources: up to 8 analysis worker(s) per pool, 8 shared slot(s); lane log limit 16777216 bytes per file
...
WARN 1 tracked file(s) hold \ in their name, which crapkit does not support: crapkit.toml, coverage reports and JUnit ids read \ as a directory separator, so such a file cannot be measured: src/pkg/we\ird.py; rename each without the \
```

`crapkit.toml` itself is committed and read on every OS, so each path it carries
drops a leading `./` and reads `\` as `/`. Scope `paths`, `[exclude] globs` and
`path_prefix` also drop a leading `/` and read from the root, and on a disk that
ignores case, scope paths, `path_prefix` and `inputs` take the case their
directories list. A scope path spelled absolutely (`/home/dev/repo/web`,
`/c/repo/web`, `/mnt/c/repo/web`, `\\server\share\web`, `//server/share/web`,
`C:/repo/web`) is refused at load with exit 3, with its relative spelling when it lands
in this checkout.

Tracked Git paths preserve whitespace and Unicode separators. crapkit reads every
path as UTF-8, because rows, marks and caches are keyed on it. A file whose name
Git reports in other bytes (a Latin-1 name made on Linux, which Git for Windows
keeps in the index as it was) has no key, so crapkit runs the scope assignment
itself (each scope's paths, its languages' extensions, its excludes) on the name,
and the answer decides what happens:

| The name | What crapkit does |
|---|---|
| A scope takes it: tracked, committed since the base, or staged | `inventory`, `coverage`, `verify`, `doctor`, `watch` and `hook-precommit` exit 3 with one line naming the path and `git mv`, before any lane runs, and print nothing else about it. Left out, it would be a source file no reader read, and the gate would pass it. `claude-hook` answers an edit to it, a Bash-written one included, with exit 2 and a two-line advisory naming the file and the rename. |
| No scope takes it: tracked or staged | Left out of the run. stderr names it once, the first five such names one by one and then a count of the rest, and the command keeps its own exit code. `inventory --json`, `coverage --json` and `verify --json` list it in `unreadable_names`. |
| It is untracked | A change like any other. A lane whose `inputs` hold it, or a lane with no `inputs` at all, reruns under `--reuse-unchanged`, and the rerun reason names the file. Nothing leaves it out, so no line names it. |

    crapkit: src/caf\xe9.py is in scope 'src', but git names it in bytes that are not UTF-8 and crapkit reads every path as UTF-8; a file a scope takes is refused, not left out, so no gate passes it unread: rename it (git mv) to a UTF-8 name
    crapkit: left out docs/r\xe9sum\xe9.txt: git names it in bytes that are not UTF-8, and crapkit reads every path as UTF-8; rename it (git mv) to have it read

A commit that adds, edits or removes such a name also counts as a change to a lane
whose `inputs` hold it, so `coverage --reuse-unchanged` reruns that lane.

On Linux, `git mv $'src/caf\xe9.py' src/café.py` renames such a file. Git for Windows
checks it out as `src/café.py` already, so there `git add -A` stages the rename.

`init` has no scopes to assign with yet, so it prints the warning and writes the
config; the first command that loads that config refuses a name a scope takes.

Scope-prefix normalization below applies to configuration strings, not to the
filenames Git reports.
Output flags (`--export`, `--sarif`, `--emit-baseline` and `report --out`) are
project-relative; an absolute output path selects a destination outside the project.
Those flags, `verify --baseline-tsv`, `inventory --db`, `doctor --plugin-root` and the
`CLAUDE_CONFIG_DIR` and `CRAPKIT_RESOURCE_DIR` variables read a Git Bash, WSL,
extended-length or admin-share path as the drive it names, by the rows above. A
relative `inventory --db` path is read from the working directory.

On Linux and other POSIX systems Python hands a path to the OS in the locale's
encoding. Under a locale that is not UTF-8 (`LANG=en_US.ISO-8859-1`), `pkg/café.py`
would go out as `pkg/caf\xe9.py`, a file that does not exist. So `crapkit` (the
console script and `python -m crapkit`) starts itself again once with `python -X
utf8` when the filesystem encoding is not UTF-8 and UTF-8 mode is off, before it
reads stdin, and every path it opens is spelled in UTF-8. Its own helper processes,
the POSIX start gate that runs each command and the measurement owner that holds its
outputs, start in UTF-8 mode with it, so an MCP tool reaches `pkg/café.py` as well. It
sets the flag and not `PYTHONUTF8`, so lane and mutation commands keep the environment
you gave them. `-X utf8=0` turns the restart off. Windows and macOS always spell paths
in UTF-8.

Under such a locale a Python lane's child still spells paths in the locale's
encoding, so its coverage.py names `pkg/café.py` as `pkg/cafÃ©.py`. crapkit reads
such a key back through the locale's encoding when `pkg/café.py` exists and
`pkg/cafÃ©.py` does not, so the file's functions read as measured, as they do under
a UTF-8 locale. `PYTHONUTF8 = "1"` in the lane's `env` has the child write UTF-8
names in the first place.

A checkout under a directory whose name is not UTF-8, or on a host whose name is
not, works for every crapkit command: both names are hashed as the bytes the OS
holds. coverage.py does not: its combine step fails under such a directory or host
name, so a pytest-cov lane there fails at exit 5, and the failure line names the
directory or the host name and the rename ([lanes](lanes.md#a-killed-run-leaves-its-coverage-shards-behind)).
Rename the directory or the host to UTF-8.

Parsed source diffs use crapkit's own Git settings. Display preferences, external
diff commands and textconv do not change attribution. History reads do the same:
`log.showSignature`, `log.follow` and `log.showRoot` change nothing in churn,
`explain --history` or `ratchet report`, and a signed history walks without a
signature check per commit. A supported source file
marked binary by Git attributes receives a text fallback; ordinary binary files
remain outside source decoding. Source text is read as UTF-16 when the file opens
with a UTF-16 byte-order mark (what PowerShell 5.1's `Out-File` and the ISE write),
else as UTF-8, else as cp1252. A file with no byte-order mark that holds a NUL in at
least half the even or odd positions of its first 8,000 characters is UTF-16 all the
same; crapkit reads no function from it, and every gate fails on it as an unread file,
naming it. Save it as UTF-8, or as UTF-16 behind its mark. Each of the five bytes
cp1252 leaves undefined (0x81, 0x8D, 0x8F, 0x90, 0x9D) reads as the letter U+01NN, NN
the byte (0x81 reads as `Ɓ`), so an identifier that holds one stays one name and the
file scores as its UTF-8 twin does. No cp1252 file can spell those five letters, so no
name read this way collides with one a file wrote.
Inventory, the pre-commit gate, the advisory hook and `brief --json`'s `source` all
read it that way. `mutate` writes a mutant back in the file's own encoding and
changes no byte outside the mutated line. git's text fallback for a UTF-16 file
counts a line at every 0A byte, and a character such as 上 (U+4E0A) holds one, so
crapkit moves each changed range onto the text lines the scorer counts: an edit
lands on the function it is in, whatever characters sit above it.
A line ends at LF, CRLF or a lone CR, as Python and coverage.py read source. git's diff ends a line at LF only, so
the commit gate, `rescore --gate`, `verify`, `mutate` and the advisory hook place each
changed line by the bytes of the file it changed, and a new file saved with CR-only
line ends has every function in it judged. `explain --history` hands `git log -L` the
function's span in git's lines. A form feed, or any other character
Python's `str.splitlines` also splits at, ends no line: `brief`, `mutate` and
`duplication` count lines the way the scores do, and so does the shell reader's
heredoc stripper. An istanbul lane's line numbers are placed the same way, since
`@vitest/coverage-v8` ends a JavaScript line at LF only and Babel also ends one at
U+2028 and U+2029; [the istanbul parser](lanes.md#what-the-istanbul-parser-reads)
says how.

## `[crapkit]`

| Key | Type | Default | What it does |
|---|---|---|---|
| `target` | int >= 1 | `6` | The repo-wide CRAP ceiling: the highest CRAP a function may score. At 6 it also caps ccn at 6, because coverage can at best bring CRAP down to ccn; the commit hook, which has no coverage, refuses a function whose ccn alone exceeds it. A `[[scope]]` may override it. Drives the gate, the `remedy` column, the ratchet drop threshold and every over-target count. |
| `churn_window_months` | int >= 1 | `12` | How far back `git log` is read for churn weighting, coupling and the worklist rank, counted back from HEAD's commit date, never from today. The months are counted on the UTC calendar, whatever `TZ` says, so a CI runner and a laptop cut the same window; a day the earlier month lacks rolls into the next, as git rolls it (6 months before Aug 31 is Mar 3). A commit counts when its commit date is at or after that instant. |
| `worklist_floor` | int >= 1 | `5` | Minimum ccn for queue admission, in `worklist` and `next-item` alike. Printed in the worklist header as `floor ccn>=5`. It has no CLI flag. Two rules reach under it: files whose churn weight is in the top 10% are promoted down to ccn 3, and a function scoring over its ceiling is admitted whatever its ccn. |
| `worklist_top` | int >= 1 | `50` | Cap on the worklist active list. `worklist --top N` overrides it per call. |
| `ratchet_file` | string | `"crapkit-ratchet.tsv"` | The committed marks file, repo-relative. `\` separates directories on every OS and a leading `./` is dropped, so `gates\ratchet.tsv` written on Windows and `./gates/ratchet.tsv` both open `gates/ratchet.tsv` on Linux. |
| `alert_command` | string | `""` | A shell command that receives a digest or override body on **stdin**, as UTF-8 with LF line ends on every OS. `digest --alert` uses it, and an override refuses to grant without it. Never interpolated into the shell string. It runs under sh, and under cmd.exe on Windows, which has no `cat`. To append each alert to a log: `alert_command = "cat >> .crapkit/alerts.log"` under sh, `alert_command = 'findstr "^" >> .crapkit/alerts.log'` on Windows. When it exits non-zero, an override grants nothing, `digest --alert` exits 5 after printing the digest, and each refusal quotes the last 300 characters the command printed as plain text, with escape codes removed and line ends read as LF. It quotes stderr when stderr holds text once the escape codes are gone, else stdout. |
| `scoped_tests` | table | none | Written as its own table, `[crapkit.scoped_tests]`, mapping scope name to a command template. `test-scoped` fills `{files}` with the quoted file list; a template with no `{files}` runs as written, which is how a scope runs its whole suite when its tests live outside its own `paths`. `init` picks the form per scope from the tracked files: `{files}` only where the scope's own paths hold a test file; the whole-suite form otherwise, naming the repo's test directory unless pytest's `testpaths` already collects it; `npm run test -w <dir>` for an npm workspace with a test script; and the runner's related-tests mode (`npx vitest related --run {files}`, `npx jest --findRelatedTests {files}`) for a root JavaScript scope, keyed by what package.json names. One comment line above each entry says which form it chose. It is also step 4 of the burn-down loop and `brief`'s `commands.scoped_tests`, so **doctor warns** about a scope a lane measures with no template behind it (`null` there leaves a session with nothing to run between the gate and verify) and **doctor fails** a `{files}` template on a scope that holds no test file, since that template hands the runner a source path and collects nothing. |
| `step_coverage` | table | none | Written as its own table, `[crapkit.step_coverage]`, mapping scope name to a coverage command template for `crapkit step-coverage`. **Off unless written**: `init` never writes it and doctor never asks for it. See [per-step coverage](#advanced-per-step-coverage). |
| `notes` | array of string | `[]` | House rules for this repo, in the config rather than in a file an agent has to find. `brief` carries them into the packet as `notes`, repo-wide lines first, then the scope's own. crapkit never parses them. |
| `mutation_command` | string | `""` | The suite run once per mutant. A nonzero exit means the mutant was killed, except exit 5, pytest's code for a run that collected no test: no test judged that mutant, so it gets **no verdict**. Its progress line says `no verdict: the suite ran no test (exit 5)`: it sits outside `killed` and outside the mutation rate (`killed` + `survived` + `no_verdict` = `mutants`), the summary names how many ran no test, and `--json` counts it as `no_verdict`. The command is also run **once against the unmutated tree** before the first mutant and must exit 0 there: without that baseline a command that cannot start here killed every mutant and scored 100%. `mutate` refuses to run without it. Shell and PowerShell files in the diff are skipped and named on stderr: `<` and `>` are redirections in both, so their mutants would be noise. So is every file outside the scored corpus (a test file, an excluded path, a file over `max_file_bytes`, a file no scope claims): `mutate` never mutates a test, and a diff with nothing left says `nothing to mutate` at exit 0 without running the command. |
| `mutation_timeout_seconds` | int >= 1 | `300` | Per-mutant timeout. Expiry counts as killed and is reported apart: the progress line says `timed out, counted killed`, the summary says how many of the killed timed out, and `--json` counts them as `timed_out`, a count inside `killed`. The kill takes the suite's whole process tree, so a looping mutant does not outlive the run that gave up on it. At the default cap of 100 mutants this bounds one `mutate` run at over 8 hours, so lower it for a slow suite. |
| `mutation_workers` | int >= 1 | `1` | Mutants run at once. Every worker uses a kept detached Git worktree, including one. See [mutation worktrees](#mutation-worktrees) for preparation, concurrent runs and cleanup. |
| `diff_uncovered_max` | int >= 0 | absent | Ceiling on changed lines that never ran. **Absent means warn only**: `verify` still prints `warning: N changed line(s) have no coverage` on stderr and lists the first 20, but exits 0. Set it and a breach exits 9. A changed file no lane artifact mentions, such as a new module no test imports, counts every line of its functions (flag `untested`); its lines outside any function do not count, because no artifact says which of them are statements. |
| `debt_max_age_months` | int >= 0 | absent | `ratchet report --enforce` flags open marks older than this (counted at 30 days per month). |
| `repayment_min_per_30d` | int >= 0 | absent | `ratchet report --enforce` flags a burn-down that repaid fewer marks than this in the last 30 days while debt is open. |
| `max_parallel_lanes` | int >= 1 | `1` | Lanes running at once. `1` is strictly serial. See [lanes.md](lanes.md#running-lanes-in-parallel). |
| `analysis_workers` | int >= 0 | `0` | Requested analysis pool ceiling. `0` sizes pools automatically to balance startup cost and available work, within the process-visible CPU limit. Small or cached passes remain serial. Runnable chunks and the shared budget can admit fewer workers. |
| `analysis_worker_budget` | int >= 0 | `0` | Shared pool slot ceiling for crapkit processes running as the same user on this host. `0` uses available CPUs. Admission never waits: a busy pool gives up slots, falling back to the calling process when none are free. See [resource policies](resources.md). |
| `log_max_bytes` | int >= 0 | `16777216` | Maximum bytes in each current and previous lane log, 16 MiB by default. Rotation keeps recent output and preserves no-progress accounting. `0` retains unlimited direct logs. |
| `tighten_max_jump` | number >= 1 | `2.0` | How far a function's CRAP may move between two runs of the **same commit** and still tighten its mark. Past this factor, `verify` holds the mark and prints one `NO TIGHTEN` line on stderr naming the function and both values. One commit measured twice cannot have improved, so a jump that size is the measurement talking, not the code. See [ratchet.md](ratchet.md#damping-a-measurement-that-bounces). |
| `ccn_max` | int >= 1 | absent | Repo-wide maximum cyclomatic complexity per function; fails the gate at exit 6 like `target` when set, off when absent. A `[[scope]]` may override it. |
| `coverage_min` | number 0..100 | absent | Repo-wide minimum line/branch coverage percentage per function (`0` to `100`); fails the gate at exit 6 like `target` when set, off when absent. Ignored for `coverage_optional = true` scopes. A `[[scope]]` may override it. |
| `crap_goal` | number >= 1 | absent | Repo-wide steering CRAP goal per function; never fails any gate, off when absent. Must not exceed `target` for any scope. A `[[scope]]` may override it. |
| `ccn_goal` | int >= 1 | absent | Repo-wide steering cyclomatic complexity goal per function; never fails any gate, off when absent. Must not exceed `ccn_max` when `ccn_max` is set. A `[[scope]]` may override it. |
| `coverage_goal` | number 0..100 | absent | Repo-wide steering coverage percentage goal per scope (`0` to `100`); never fails any gate, off when absent. Ignored for `coverage_optional = true` scopes. Must not be below `coverage_min` when `coverage_min` is set. A `[[scope]]` may override it. |
| `session_notice` | bool | `true` | Emit the short session notice (within 600 bytes, read from `crapkit.toml` alone) at Claude Code `SessionStart` and in `crapkit mcp` `initialize` instructions: CRAP in words, each scope's ceiling, capped repo/scope notes, tests first, advisories follow edits, and (while `stop_check` is on) that one gate check runs at stop. Set `session_notice = false` to turn it off. |
| `stop_check` | bool | `true` | Run the gate over the dirty tree (up to 25 claimed files from `git status`, read-only store overlay or ccn-only bound) on Claude Code `Stop` and block at most once per session on a refusal. Set `stop_check = false` to turn it off and drop the stop line from the session notice. |

`test_retention_days` and `test_retention_count` are deprecated and ignored. Only
crapkit's own development runner writes test evidence, so retention moved to it:
`tools/testing/run.py --retention-days N --retention-count N`. A config that
still sets either key loads, and `doctor` prints one WARN per key naming its
flag. Delete them.

### Mutation worktrees

Every mutation worker runs in a detached Git worktree, including the default of one.
crapkit re-prepares each worker at the current HEAD, then replays dirty, untracked
and deleted inputs before running the unmutated baseline and the mutants.

The kept pool lives at `.crapkit/mutate-pool/w0..wN` and remains between runs.
On reuse, crapkit removes surplus worker directories under the pool's exclusive
lease, so reducing `mutation_workers` also reduces retained checkouts.
`crapkit mutate --drop-pool` removes the kept pool and exits.

A concurrent run that finds the pool locked uses private worktrees under
`.crapkit/mutate-tmp` and removes them when finished. Each new temporary run
records its repository identity and holds a stable operating-system lease.
Startup recovery and `crapkit clean` remove only recognized, abandoned runs;
active or unproved paths stay intact. Old system-temp checkouts from releases
before 0.7.1 lack that ownership proof and are not removed automatically.
Results retain mutant order at every worker count.

Mutation refuses symlink or Windows reparse components in captured inputs and
worker paths. Worker writes also refuse files with multiple hard links, including
a path the suite replaced before restoration. Use private regular files for
mutation inputs. Commands finish only after their owned descendants stop; see
[command cleanup](lanes.md#the-kill-takes-the-whole-process-tree) for platform scope.

### The debt policy

`--enforce` is inert unless at least one of `debt_max_age_months` and
`repayment_min_per_30d` is set. With neither, `ratchet report --json` reports
`"policy_violations": null` and the flag can never fire. See
[ratchet.md](ratchet.md#the-debt-policy).

---

## `[[scope]]`

An array of tables. One scope per group of directories that share a ceiling and a set of
languages. Every tracked source file in a declared language must belong to a scope, or
`doctor` fails with `N tracked file(s) match a scope language but no scope path`.

Use `paths = ["."]` to claim the repo root, including loose source files. A deeper
declared path takes precedence over this root scope. Language and exclude rules
still apply.

| Key | Type | Required | Default | What it does |
|---|---|---|---|---|
| `name` | string | yes | | The scope's id. Lanes reference it, `--scope` filters on it (exact, not substring; a name no scope declares is a configuration error, exit 3, naming the declared scopes). |
| `paths` | array of string, min 1 | yes | | Repo-relative path prefixes the scope claims. A bare path also matches that exact file, so `paths = ["core/hot.py"]` claims one file and editing it marks that scope's lane changed. The **deepest** declared path wins when two claim the same file; see [Scope matching](#scope-matching). Written the way git writes one: a leading `./`, a leading or trailing `/` and a `\` separator are all normalized away, so `./src`, `src\` and `src` are one path. A path holding `..` or a drive letter is refused, because no tracked file can match it. |
| `languages` | array, min 1 | yes | | One or more of `typescript`, `tsx`, `javascript`, `python`, `swift`, `go`, `rust`, `shell`, `powershell`, `cpp`, `objectivec`, `vue`, `java`, `zig`, `csharp`, `php`, `kotlin`, `ruby`, `lua`, `scala`. A file joins the scope only when both its path prefix and its extension match. |
| `target` | int >= 1 | no | the repo `target` | This scope's CRAP ceiling, with the same rule as the repo `target`. One repo, different ceilings: strict on new code, tolerant on a legacy tree. |
| `coverage_optional` | bool | no | `false` | Code no test can reach, or a scope init writes no live lane for. See below. |
| `notes` | array of string | no | `[]` | House rules for this scope alone. They follow the repo-wide `[crapkit] notes` into every packet `brief` builds for a function this scope owns. |
| `ccn_max` | int >= 1 | no | the repo `ccn_max` | Per-scope maximum cyclomatic complexity per function; fails the gate at exit 6 like `target` when set. |
| `coverage_min` | number 0..100 | no | the repo `coverage_min` | Per-scope minimum line/branch coverage percentage per function (`0` to `100`); fails the gate at exit 6 like `target` when set. Refused at load (exit 3) when `coverage_optional = true`. |
| `crap_goal` | number >= 1 | no | the repo `crap_goal` | Per-scope steering CRAP goal per function; never fails any gate. Refused at load (exit 3) when above the scope's `target`. |
| `ccn_goal` | int >= 1 | no | the repo `ccn_goal` | Per-scope steering cyclomatic complexity goal per function; never fails any gate. Refused at load (exit 3) when above the scope's `ccn_max`. |
| `coverage_goal` | number 0..100 | no | the repo `coverage_goal` | Per-scope steering coverage percentage goal per scope (`0` to `100`); never fails any gate. Refused at load (exit 3) when `coverage_optional = true` or below the scope's `coverage_min`. |

Twenty languages, six coverage formats. A lane's `parser` names the format its runner
writes, and each serves these languages:

- `coveragepy`, coverage.py's JSON report: Python.
- `istanbul`, istanbul's `coverage-final.json`: JavaScript, TypeScript, TSX and Vue.
- `lcov`, an lcov tracefile: Rust, C, C++, Swift and Objective-C, and JavaScript through Bun, Deno or c8.
- `cobertura`, a Cobertura XML report: C and C++ through gcovr.
- `jacoco`, a JaCoCo XML report: Java through Gradle or Maven.
- `coverprofile`, the profile `go test -coverprofile` writes: Go.

A scope whose runner writes none of them, such as a Zig scope, scores complexity alone and
declares `coverage_optional = true`. See
[lanes.md](lanes.md#which-languages-a-lane-can-measure).

Extensions per language:

| Language | Extensions |
|---|---|
| `typescript` | `.ts`, `.mts`, `.cts` |
| `tsx` | `.tsx` |
| `javascript` | `.js`, `.jsx`, `.mjs`, `.cjs` |
| `python` | `.py` |
| `swift` | `.swift` |
| `go` | `.go` |
| `rust` | `.rs` |
| `shell` | `.sh`, `.bash` |
| `powershell` | `.ps1`, `.psm1` |
| `cpp` | `.c`, `.cc`, `.cpp`, `.cxx`, `.h`, `.hpp`, `.hh`, `.hxx`, `.ipp` |
| `objectivec` | `.m`, `.mm` |
| `vue` | `.vue` |
| `java` | `.java` |
| `zig` | `.zig` |
| `csharp` | `.cs` |
| `php` | `.php` |
| `kotlin` | `.kt`, `.kts` |
| `ruby` | `.rb` |
| `lua` | `.lua` |
| `scala` | `.scala` |

### Per-language gotchas

Read the ones you are about to point a scope at. Skip the rest.

**`shell` and `powershell` report functions only.** Statements outside any function land in
lizard's `*global*` pseudo-function, exactly like Python module-level code. A script that is
one long top-level sequence reports nothing. That is the answer, not a parse failure.
A shell `?` is a glob character and costs nothing, except inside `(( ))` and `$(( ))`,
where bash reads C: there `a ? b : c` counts one in `ccn` and `cognitive`, and the `;;`
of `for ((;;))` is no case arm.

**`powershell` counts one point per `switch` arm**, the way `case` is counted in C, and
`default` is free. The arms cost the same in `ccn_mod`, so the gate reads a twelve-arm
switch as 13, not 2. Keywords count in any case, as PowerShell reads them: `If (` is an
`if` and `Default` is the free arm. A keyword word that is a command, an argument or a
member is no keyword in any case: `$xs | foreach { }` is the ForEach-Object alias and
`git switch main` runs git, so neither costs anything, and a hashtable key such as
`@{ if = 1 }` is a key. `-and`, `-or` and `-xor` in a command's arguments are that
command's parameters, as PowerShell reads them: `if (Test-Path $a -or $b)` hands `-or`
to Test-Path, which fails at run time, so only the `if` counts. Write
`(Test-Path $a) -or $b` for the operator.

**`powershell` gives a class's methods no row.** Their decisions count toward no function,
not toward the function that declares the class, so nothing gates a method's complexity.
Move logic you want gated into a function.

**`shell` reads a keyword only where a command starts**, as the shell does. `echo done`,
`state=done`, `[ "$s" = done ]`, `m[for]=3`, `arr=(if done)`, `echo $(date) done` and a
case pattern such as `done)` cost nothing.

**Pester test files need a glob of your own.** Pester names them `Foo.Tests.ps1`, beside the
source they test, and no default exclude claims that spelling. `**/*.test.*` does not match
`.Tests.ps1`, and crapkit will not invent a glob that deletes production files from repos
naming scripts that way. One line does it:

```toml
[exclude]
globs = ["**/*.Tests.ps1"]
```

One form is enough: a leading `**/` [matches zero or more directories](#exclude), so the
glob reaches a repo-root `Deploy.Tests.ps1` as well as `scripts/Deploy.Tests.ps1`.
PowerShell repos keep scripts at the root more often than most, which is why that matters.

**`cpp` is the whole C family, C included.** There is no separate `c` label. crapkit routes
all nine suffixes (lizard's six plus `.hh`, `.hxx` and `.ipp`) to one reader, so two labels
could never measure differently, and `.h` is the header both dialects share. Existing `cpp`
scopes score `.hh`, `.hxx` and `.ipp` by default with no config change; run `crapkit coverage`
then `crapkit ratchet seed` after upgrading to sign any baseline header functions over target.

Two more things before you point a scope at C code:

- Both arms of an `#ifdef` fork are textually present, so a platform shim defines the same
  function twice in one file. Each arm takes its own ratchet key (the first as written,
  later ones suffixed `#2`, `#3` in file order), so both are marked and both are gated.
  `analyze` prints one stderr line naming any file this happens in. See
  [Twins](ratchet.md#twins-one-name-several-functions).
- A `&&` before a function's opening brace declares an rvalue reference, not a decision, and
  costs no cognitive complexity. The rule covers `objectivec` too, because `.mm` is
  Objective-C++ and carries C++ move semantics. A `&&` inside a default argument is the one
  case it reads wrong; lizard's cyclomatic column drops the whole parameter list anyway, so
  the two columns agree about it.

**`vue` scores the `<script>` block.** Template directives (`v-if`, `v-else-if`, `v-for`) are
HTML attributes to lizard and contribute nothing, so a component whose branching lives in its
template reports only what its methods do.

**`zig` counts each `switch` prong but the default**, the way C counts each `case` but
`default`: `else =>` and `_ =>` are free, and `1, 2 =>` is one prong. The modified column
reads the switch once, as it does a C `switch`. A Go `select` is Go's switch over channel
operations and reads once there too. `try`, the `?` of an optional and the `||` that merges
error sets decide nothing and cost nothing in `cognitive`; `try` and `?` open no `nesting`
level either.

**`ruby` reads blocks that close with `end`.** `if`, `unless`, `while`, `until`, `for` and
`case` cost one point and the nesting they sit in, and hold a level until their `end`. A
`do ... end` block holds a level and costs nothing, and a `{ ... }` block reads at the level
around it. `begin` holds no level; a `rescue` clause costs what a `catch` costs and nests its
body. After an expression on its line, `if`, `unless`, `while`, `until` and `rescue` are
modifiers, `return 0 unless ok`: one point and the nesting, and no level. `elsif` costs a
flat point. `case` counts each `when` in `ccn` and `ccn_mod`, the way crapkit counts each
Rust `match` arm, so a three-`when` `case` gates at 4; its `else` is free, and in
`cognitive` the `case` costs one point. crapkit's correction of lizard's Ruby reader lists
an endless method, `def f(x) = expr`, as one function that ends with its expression, counts
`unless` and each `in` arm of a `case ... in` in `ccn`, leaves `ensure` out, and holds a
method open through a `case` or `until` block and through a loop whose next line opens a
block. lizard's reader still reads some Ruby another way:

- `define_method(:name) do ... end` gets no row: lizard reads a method only from `def`.
- A method ends at the `end` of an `if` that gives a value, `x = if a ... end`, and on a
  line that calls a method named `end`, `s = r.end`. What follows counts toward no row.
- A modifier inside a one-line block, `xs.each { |x| puts x if x }` or its `do ... end`
  form, leaves the method with no row outside a class. Inside a class, the method's span
  runs to the class's `end`.
- `def x = (expr)`, an endless method with no parameters whose expression opens with `(`,
  reads as a setter, `def x=(v)`, so its span runs on over the methods after it.

**`lua` reads blocks that close with `end`, and a `repeat` with `until`.** `if`, `while`,
`for` and `repeat` cost one point and the nesting they sit in. An `if` and a `repeat` hold a
level from their keyword, a loop from its `do`, so a loop's header sits at the depth outside
it. A standalone `do ... end` block holds a level and costs nothing. `elseif` and `else` cost
a flat point. A nested function, an anonymous one passed as an argument included, is a row of
its own, as in JavaScript. crapkit's correction of lizard's Lua reader keeps each colon
method's own name (`M:foo`, `A.B:m`), so `function M:foo()` and `function M:bar()` score
under their own keys and marks stay on their methods when the two trade places. Every `ccn`
equals stock lizard's, and a test pins stock lizard's answer so the correction retires when
upstream fixes it. lizard 1.24.0 still names one Lua form another way:

- A function assigned to a field, `M.x = function(y) ... end`, is named after the field, `x`.

**`scala` reads a `match` once, as a `switch`.** lizard counts each `case` arm in `ccn_std`,
and the modified column reads the whole `match` as one decision, so a three-case `match`
gates at `ccn` 2. A partial function, `xs.collect { case ... }` or `xs.collect:` over
indented cases, is a `match` without the word and reads once too; so does a `{ case (a, b)
=> ... }` that only takes a tuple apart. A `catch` block's cases are its handlers: each is
one decision and the word `catch` is none, so a `try` with three catch cases gates at 4, as
Java's `try` with three `catch` clauses does. Scala 3's `match` and `catch` with no braces
read in `ccn` as their braced twins and end where their lines outdent, a `case class` or
`case object` is no arm, and an end marker (`end match` or `end if` alone on its line)
adds nothing. lizard counts a `?` as a ternary and a `do` as a decision, and Scala has
neither: `List[?]`, `actor ? msg` and `???` decide nothing, and the `do` of `while c do` or
`for x <- xs do` follows a loop that already paid, so `ccn` gives each point back. In
`cognitive` a `match` or a partial function costs +1 and its nesting, and a `catch` costs
that once for all its cases, where Java pays once per `catch` clause; `switch`, `except`,
`do` and `?` are names, an annotation (`@switch`) or the words above, and cost nothing. A
body with no braces, after `then`, `do`, `else` or a `match`, holds every line indented
inside it, so a structure there nests as it does in the braced twin, and a line that starts
with `then`, `else`, `do`, `catch`, `finally` or `yield` goes on with the statement above
it. `n.match` is a `match`. A case guard, `case x if x > 0 =>`, is its pattern's condition:
it costs +1 and its nesting, as an `if` there would, and holds no level, so the arm after
its `=>` nests as an unguarded arm does. A `for`'s enumerators are its header, so a guard
among them costs +1 at the `for`'s level, and the `case` that opens a generator, in braces,
parentheses or none, is a pattern, no arm, in a catch case too. `ccn_std` stays lizard's count, every
`case` arm, end marker word, `?` and `do` included. Named limits, each from lizard's Scala reader:
a function value, `val f = (x: Int) => ...`, lands in no row, as a top-level lambda in
Python does, and so does a `def` with no parameter list, `def size: Int = ...`, which
scores once it is written `def size(): Int`. A `def` written on its object's opening line,
`object A { def f = ...`, gets its row and its `ccn`, but ends one line late (formatters
put members on lines of their own). Every `def` ends at the first token after the line
break that follows its body, so `end` and `nloc` run to the next `def`. A `def` whose body
has no braces keeps only what its `=` line holds, so a body that starts on the next line
reads `ccn` 1 and `cognitive` 0: write a body that decides anything in braces. A Scala 2
`do`-`while` loop pays once in `cognitive`, at its `while`, and a structure in its body reads
one nesting level shallower (Scala 3 drops `do`-`while`).

**`rust`, `shell` and `powershell` run on crapkit's own readers.** lizard has neither a shell
nor a PowerShell reader, and its Rust reader scores a 7-arm `match` as ccn 2 (filed upstream
as lizard #494), so crapkit counts each non-wildcard arm the way C counts a `case`. Where
lizard reads a Rust token as the C token of the same spelling, crapkit reads it as Rust: a
signature decides nothing, so a `where` clause, a `?Sized` bound and a `for<'a>` binder
add nothing to ccn; a `for<'a>` binder or the `for` of `impl Trait for Type` is no loop
in a function's body either; a `||` or `&&` with no operand before it (`move || n`,
`|&&x|`) is no operator in any column; and a let-else is one decision. A signature that
ends in `;`, such
as a trait's required method or a foreign function, is no function, and neither is a `fn`
pointer type, `Vec<fn(i32) -> bool>` included. A comma inside a parameter's type or
pattern parts no parameters, and a parameter that binds a pattern, `[a, b]: [u8; 2]`,
counts once. crapkit also reads a Rust `#` as Rust does: lizard took `#[inline] fn f() {` on
one line for a C preprocessor line and listed no function, and lost the code after a raw
string (`r#"..."#`) or a raw identifier (`r#type`). Each correction retires the day upstream
fixes its defect.

**`go` and `zig` run on subclasses of lizard's readers.** lizard reads a function type as a
function: after `var hooks []func()` the next Go function had no row, and a local `var cb
func(int) error` took the enclosing function's next `if` block as its own body. crapkit ends
a signature where the language does: at its body's `{`, at a `,` `;` `=` or closing bracket
that belongs to the code around it, at a Go line break where the spec inserts a semicolon,
and at a Zig `fn (`, which is always a type. A result type's braces (`struct{ a int }`,
`error{Oops}!u8`) are not the body, and a parameter of function type, `f func(int, string)
error`, counts once. A `func` right after `]` is an element type, so `[]func(){f, g}` is a
literal and lists no function. The `type` of a Go type switch, `switch v.(type) {`, declares
no type, so the switch's `}` no longer ends the function around it. Each `\\` line of a Zig
multiline string is text. A Zig name written
as a string, `fn @"weird name"(x: i32)`, names its function, and its handle is the whole
`@"weird name"`. The Zig reader also counts switch prongs, as the paragraph above says.

The cognitive column charges a Rust `match` like a `switch`: +1 plus the nesting it sits
in, arms free. The two columns therefore say different things about one block on purpose.
The 7-arm match above is ccn 7 and cognitive 1: seven ways through it, one decision to
read. A Python match statement costs the same. `match` is a soft keyword there, so the
rule reads the statement, not the word: `match = re.match(p, s)` costs nothing. A guard
on an arm or a case (`x if x < 0 =>`, `case int() if v < 0:`) costs what an `if` one
level inside the match costs: +2 in a match at the top of a function. Rust keeps its own
set in both reported columns too:
`loop` is charged as a loop and opens a nesting level, `?` is neither an increment nor
a level (an early return, or the relaxed bound in `?Sized`), and `catch`, `switch`,
`foreach`, `case` and `def` are names. The nesting column reads the same pass, so the
`for` of a `for<'a>` binder, and of a trait implemented inside a function, opens no
level there either.

**A `//` comment ends at its line, except in `cpp` and `objectivec`.** That holds even when
the comment ends in a backslash (`// C:\dir\`). lizard read such a comment on into the next
line in every language, as the C preprocessor splices lines, so that line counted as
comment: a function whose signature sat there had no row, and one whose `if` sat there
ended at that `if`'s `}`. crapkit ends the comment at its line in `go`, `zig`, `java`,
`javascript`, `typescript`, `tsx`, `vue`, `swift` and `rust`. C, C++ and Objective-C keep
the splice, because their preprocessor joins the lines before it reads any comment.

**`cpp`, `objectivec` and `java` run on lizard's readers with crapkit's fixes on top.** A
file none of the fixes touches reads exactly as lizard reads it. lizard hid every function
after some constructs: a `<` comparison in a default template argument, a C++20
requires-clause, a Java annotated local variable or an enum constant with a body. It named
rows after an attribute, `int run(int a) __attribute__((cold))`, a macro,
`STRINGLIB(find)(const char *s)`, or a return type, `int (*get(int k))(int)`, and it
counted neither an unnamed parameter, `f(int*, char)`, nor an array, `f(int a[4])`.
crapkit lists, names and counts them. The
[upgrading notes](upgrading.md#c-c-objective-c-and-java-rows) list
every row that moved.

**`swift` runs on crapkit's own reader too.** lizard's Swift reader took `super.init(...)`,
`r.get()`, `Socket(protocol: p)`, `return type` and `#fileID` for a declaration or a
preprocessor line, so it hid the functions after them and stretched the one holding them
over its neighbours. crapkit reads each as the name or literal it is, and lists a function
named by a raw identifier (``func `keeps onboarding if offline`()``, as Swift Testing names
tests) under that name, backticks included. It also counts Swift decisions the way the
McCabe text does: each `a ?? b` is one, and so is each `?` of an optional chain (`a?.b`,
`f()?.g`, `c?()`), which adds to `ccn` only, as `?.` does in TypeScript. The `case` of
`if case`, a keyword argument label such as `func value(for name: String)`, and an
optional mark (`(any Error)?`, `[Int]?`, `Int?.self`, and `Empty?.none` or
`Int?.some(1)`, which name a member of the optional type) are none. A conditional
operator's `?`, which Swift writes with spaces on both sides, still counts. The
expression in a string interpolation, `\( )`, is code and counts like any other; the text
around it, a multi-line string's included, is not.

**`csharp` runs on crapkit's correction of lizard's CSharpReader.** Methods,
expression-bodied members (`int Sign(int x) => x > 0 ? 1 : 0;` is ccn 2), switch
expressions in both expression-bodied and block-bodied members (each non-discard arm
adds 1 to `ccn_std` and `_` is free, while `ccn_mod` and gated `ccn` count the whole
switch expression once), property and indexer accessors (`get`, `set` and `init` score
under the member's name and span, while auto-properties `{ get; set; }` give no row),
local functions (charged to the method that holds them), async methods, records,
file-scoped and block namespaces and `switch` statements read right. One named limit
remains:

- A `foreach` is no decision: a method with a `for`, a `foreach`, a `while` and a `do`
  reads ccn 4 where the McCabe count is 5. A `for` over an index counts.

The `nesting` column, which the gate does not read, takes an `if` whose body has no
braces, `if (a == 1) n++;`, as opening no level. C# takes no coverage lane yet (cc-only) and `crapkit mutate` refuses it by name: a generic
argument list such as `List<int>` would read as a comparison.

**`php` runs on lizard's PHPReader, and three things read short.** Methods (`A::m`),
static methods, functions, `switch` (counted once in `ccn`, as in Java) and a PHP 8
`match` (once in `ccn`, and +1 in `cognitive` as a switch) read right, and a closure or
an arrow function inside a method is charged to that method. These three do not:

- Code outside any function lands in no row, a top-level `$f = fn($x) => ...` included:
  the module-level limit Python has. Put logic you want scored in a function or a method.
- `and`, `or` and `??` add nothing to `ccn`, where `&&` and `||` add one each. Write
  `&&` and `||` where the count matters.
- `params` reads 1 for any non-empty parameter list. The gate does not read `params`.

PHP takes no coverage lane yet (cc-only), and `crapkit mutate` refuses it by name: its
operator table has no checked rows for `<=>`, `===`, `!==` or `.` concatenation.
`languages = ["php"]` is opt-in per scope; a config that lists no php scores no `.php`
file, and `crapkit doctor` names those files with the fix.

**`kotlin` runs on crapkit's correction of lizard's KotlinReader (lizard #493).**
Block-bodied and expression-bodied functions, extension and generic functions, `for`,
`while`, `do`, `catch`, `&&`, `||` and the elvis operator `?:` read their McCabe count,
in `.kt` files and `.kts` scripts alike. An expression body, `fun sign(x: Int) = if
(x > 0) 1 else if (x < 0) -1 else 0`, ends where its expression ends, before the next
declaration or statement; its decisions are charged to it: ccn 3, as its block twin reads.
An extension function is listed under its receiver, `Int.sign` for `fun Int.sign()`, and
an extension property's getter as `Int.p`. A getter is named after its property, `p` for
`val p: Int get() = ...`, with a span of its own; `m.get(k)` opens no getter. A `when`
counts each arm in `ccn`, its `else` excluded, where a Java `switch` counts once: `when
(a) { 1 -> ...; 2 -> ...; else -> ... }` reads ccn 3, and +1 in `cognitive`. Code at the
top level of a `.kts` script lands in no row, the module-level limit Python has.

The `nesting` column, which the gate does not read, takes a `when` as opening no level,
where a Java `switch` opens one. Kotlin takes no coverage lane yet (cc-only), and
`crapkit mutate` refuses it by name: a generic argument list such as `List<Int>` would
read as a comparison.
`languages = ["kotlin"]` is opt-in per scope; a config that lists no kotlin scores no
`.kt` or `.kts` file, and `crapkit doctor` names those files with the fix. `crapkit init`
excludes `**/*.gradle.kts`, so Gradle build scripts stay out of a kotlin scope.

### Scope matching

**The deepest declared path wins.** Paths are tried longest first, and the first whose path
prefix **and** extension both match owns the file. Declaration order breaks a tie between
two paths of the same length and decides nothing else. A prefix-only match does not stop the
search, so two scopes sharing a prefix but declaring different languages do not black-hole
each other's files.

Depth is a property of the path, not the scope, so a scope declaring both `src` and
`packages/web/src` claims a file under each at its own depth.

Declaring `src` first and `src/hot` second, `src/hot` still gets its file:

```
$ crapkit doctor
resources: up to 8 analysis worker(s) per pool, 8 shared slot(s); lane log limit 16777216 bytes per file
ok   config keys all recognized
ok   scope 'src': 1 file
ok   scope 'hot': 1 file
ok   every tracked source file belongs to a scope
```

The scored corpus, `test-scoped`, lane reuse and `brief` share this ownership rule.
After changing nested scopes, run `crapkit doctor --show-files` and check the
per-scope file lists before measuring them.

A scope claims only the extensions of the languages it lists, so a tracked file in a
language no scope lists is scored by nothing. `doctor` names those files in one WARN, by
extension with a count and the first five paths, and says which languages to add. It
leaves out what the scan leaves out: test and dot-directories, `[exclude]` globs, the
trees `init` excludes by default and names that are not UTF-8. The exit code stays 0,
and the `every tracked source file belongs to a scope` line prints only when no such
file is left:

```
WARN 2 tracked file(s) are in a language no scope lists, so nothing scores them: .ts 1 (web/a.ts), .go 1 (tools/g.go); add typescript, go to a scope's languages = [...] (docs/configuration.md#scope)
```

A file in a listed language that no scope path owns stays the FAIL above it,
`tracked file(s) match a scope language but no scope path`.

### `coverage_optional = true`

Two reasons to set it. Either no test can reach the code (entry points, deploy scripts,
generated shims), or no lane measures it yet (Go, Rust, Swift, C and the rest).

`crapkit init` writes the key for the second reason on its own: a scope init writes no live
lane for gets it (init writes live lanes for pytest, Vitest and Jest), a scope holding one
language such a lane measures does not. When a repo-root file shows a toolchain whose report
crapkit reads (`Cargo.toml` for cargo llvm-cov, Bun, Deno), init also leaves that
toolchain's lane commented; uncommenting it and deleting this key measures the scope
([upgrading.md](upgrading.md#turning-a-cc-only-scope-into-a-measured-one)). The first
reason is yours to declare, because only you know a test cannot reach the code.

Four effects:

- crapkit flags every function in the scope `cc-only` and scores it `crap = ccn`, skipping
  the formula. Feeding them `cov = 0` would say `add-tests` about code no test can reach.
- `remedy` narrows to `ok` or `decompose`.
- The scope needs no lane. Without this key, a lane-less scope is a `doctor` FAIL.
- doctor's unmeasured-directory check skips the scope.

```
$ crapkit rescore scripts/deploy.py --json
{"functions": [{"ccn": 5, "cov": 0.0, "crap": 5.0, "flag": "cc-only", "remedy": "ok", ...}], ...}
```

---

## `[[lane]]`

An array of tables. One lane per coverage command. Full recipes in [lanes.md](lanes.md).
No key names the lane's runner: crapkit reads it from the command, the package.json
script the command runs, or devDependencies, and `doctor` prints it per lane
([How crapkit reads a lane's runner](lanes.md#how-crapkit-reads-a-lanes-runner)).

| Key | Type | Required | Default | What it does |
|---|---|---|---|---|
| `name` | string | yes | | The lane's id. Names its log at `.crapkit/lane-<name>.log` and `coverage --lane`. Since the log is a file, the loader refuses on every OS, exit 3, a name Windows cannot use as a file name: one holding `<`, `>`, `:`, `"`, `/`, `\`, `\|`, `?`, `*` or a control character, a device name (`CON`, `PRN`, `AUX`, `NUL`, `CONIN$`, `CONOUT$`, or `COM` or `LPT` and a digit, 0 to 9, `¹`, `²` or `³`, with or without an extension, such as `nul.txt`), a name that ends in a dot or a space, and an empty name. Two lanes whose names differ only in case are refused too, since Windows and macOS give them one log file. |
| `command` | string | yes | | Run through the shell, cwd at the repo root unless `cwd` says otherwise. Its exit code is recorded, not enforced: a suite with known failures still writes a valid artifact. crapkit reads it with the shell that will run it, sh on POSIX and cmd.exe on Windows, and so does `doctor`. That reading covers quoting, carets, backslashes, `&&` segments, blocks, redirections, `;`, line breaks and comments: [How a lane command is read](lanes.md#how-a-lane-command-is-read). A `{python}` or `{python:DIR}` token names the interpreter so one committed line runs on every OS: [The launcher token](#the-launcher-token). |
| `artifact` | string | yes | | Repo-relative path to the coverage file the command writes. Its absence after the command (and its retries) is the failure. Two lanes may not share an artifact path. Point it under `.crapkit/cov/`, which `init` already gitignores; `doctor` warns about a lane writing at the repo root. `\` separates directories on every OS and a leading `./` is dropped, here and in `results_artifact`. See [Where artifacts live](lanes.md#where-artifacts-live). |
| `parser` | `istanbul` \| `coveragepy` \| `lcov` \| `cobertura` \| `jacoco` \| `coverprofile` | yes | | How to read the artifact. |
| `scopes` | array of string | yes | | Which scopes this lane's coverage speaks for. A scope in no lane's list can only score `no-lane`. |
| `cwd` | string | no | repo root | Repo-relative working directory for the command. `\` separates directories on every OS and a leading `./` is dropped, so `backend\` written on Windows is `backend/` on Linux. `doctor` fails when it does not exist. `coverage` fails such a lane without starting the command, `lane 'py' FAILED: cwd <path> is not a directory, so the command never ran; fix cwd = 'nope' for this lane in crapkit.toml, or create that directory`, and exits 5 when no lane is left. |
| `path_prefix` | string | no | `""` | Prefix joined onto the relative keys of coverage.py and lcov artifacts, and onto the relative `<source>` roots of a Cobertura report, for a suite run from a subdirectory. JaCoCo reads it as the source root its package paths sit under (`src/main/java`), since a JaCoCo report records none. Read like a scope path: `api\`, `./api/`, `.\api\` and `/api/` all read `api/`, `.` reads as no prefix, and on a disk that ignores case `API/` takes the case the directory lists. The coveragepy, lcov, cobertura and jacoco readers read it; the istanbul reader never does, and neither does the coverprofile reader: a Go coverprofile's keys are import paths, which the go.mod at the lane's `cwd` places. It only ever prepends, so it cannot rebase a path the runner wrote absolutely, which is the runner's own switch instead ([The same tree, spelled absolutely](lanes.md#the-same-tree-spelled-absolutely)). |
| `env` | table of string | no | `{}` | Extra environment for the command, merged over the inherited environment. Use it to cap a runner that sizes its own worker pool from free memory, and to hand a junit reporter its output path when the reporter reads no path off the command line (`jest-junit` is one). Every lane gets it, so raising `max_parallel_lanes` without one lets N lanes each claim the whole box. crapkit adds `PYTHONIOENCODING=utf-8` unless this table sets it ([why](lanes.md#a-python-child-writes-its-log-in-utf-8)). A `PATH` here **replaces** the inherited one for that lane, and `doctor` looks for the lane's runner on it, so a lane that ships its own toolchain is checked the way it runs. |
| `inputs` | array of string | no | `[]` | Root-relative paths the command reads: its source, tests, fixtures and runner config. With them, `--reuse-unchanged` reuses the lane while this clone holds the commit its artifact was built at, no committed, staged, unstaged or untracked change touches these paths between that commit's tree and the working tree (a lane's declared `artifact` or `results_artifact`, and an untracked file the lane's own run wrote, are not such changes), the artifact bytes still match, this lane's own table, `env` included, is the one it was measured with, and so is the crapkit version. The check compares trees, so a message-only amend or a rebase that leaves these paths as they were reruns nothing. Gitignored files under these paths, other `crapkit.toml` settings and environment variables the lane does not set are outside that proof, and the line that reuses the lane says so. Without `inputs` a lane is reused only at the same clean HEAD. Entries are literal paths, no globs: an entry holding `*` or `?`, or one that is absolute or climbs out of the root, is a config error. An entry that matches no tracked file, and no untracked file outside `.gitignore`, such as a misspelled directory, still loads, but reuse can see no change through it, so `doctor` fails on it. A file the command reads that the list leaves out is never checked, so an edit to it reuses a stale artifact. See [Reusing artifacts](lanes.md#reusing-artifacts). |
| `full_suite` | bool | no | `true` | `false` permits a positional argument in a pytest coverage command. At `true`, a positional is a config error: subset coverage under a suite with cross-file pollution is run-order dependent. A flag's value is not a positional (`-n 8`, `-o timeout=300`, `-p no:randomly` all pass), and the command is read by the shell that will run it, one argv per `&&`, `\|\|`, `&` or `\|` segment, blank beside the operator or not, with every segment that runs pytest checked. On cmd.exe a `;` starts nothing, so `pytest --cov; echo done` hands pytest `echo` and is refused; write the second command after `&&`. Use double quotes for values, since cmd.exe does not treat `'` as a quote. A positional that names a testpaths entry in another letter case, on a disk that ignores case, names that entry. Set it false deliberately for a genuinely scoped suite. |
| `container_ok` | bool | no | `false` | Lets a lane whose command names pytest run inside a container, whatever its `parser`. Without it such a lane refuses with exit 5 whenever `/.dockerenv` exists or `CRAPKIT_INSIDE_CONTAINER=1`. The guard reads the command alone, never a package.json script, so `make cov` and `npm test` run ([Containers](lanes.md#containers)). |
| `results_artifact` | string | no | `""` | A JUnit XML report, under `.crapkit/cov/` for the same reason as `artifact`. Two checks read it and neither runs without it: no-new-failures (`verify` exit 8) and the crashed-worker trust check, plus the suite-shrink warning. `doctor` WARNs on a `coveragepy` or `istanbul` lane that declares none, naming both, and `crapkit init` writes it on the lanes it detects. Declared but missing is exit 5, so the check can never pass vacuously, and so is a report saying the run never finished ([a crashed xdist worker or a session error](lanes.md#a-junit-that-says-the-run-did-not-finish)). Under `--reuse-artifacts` both of those are one warning instead, and the lane records no test counts: there the operator is reading a report off disk, which can be the junit of a run whose coverage was salvaged by hand. |
| `timeout_seconds` | int >= 0 | no | `0` | crapkit kills the command past this. The kill takes the whole process tree, not just the shell, and crapkit waits for it, so no orphan suite keeps running after the lane fails. `0` means no crapkit-owned timeout. |
| `no_progress_seconds` | int >= 0 | no | `0` | crapkit kills the command when its log has not grown for this many seconds. `timeout_seconds` has to be longer than your slowest honest run, so it cannot cut a suite that hangs early without cutting the slow ones too; this one measures output instead. Set it above the longest quiet stretch the runner has, since a silent build step before the tests looks the same as a hang. `0` means no progress watch. See [lanes.md](lanes.md#a-suite-that-stops-making-progress). |
| `retries` | int >= 0 | no | `0` | Reruns after a timeout or a missing artifact. Each attempt appends to the lane log under an `--- attempt N ---` header, and a failure message hoists its cause out of the last attempt alone, so the attempts before it are readable only in the log the message names. |
| `retest_command` | string | no | `""` | Rerun template for newly failed tests, before exit 8 is decided. See [lanes.md](lanes.md#flake-retest). |
| `role` | `held_out` | no | none | `held_out` keeps the lane out of the lanes agents see. A bare `coverage` and every `verify` run the other lanes only, so neither a verdict nor a run an agent reads includes it. `coverage --lane NAME` runs it by name into a run of kind `held_out`, which `crapkit runs` lists and no other command reads; `--json` prints its `lanes` provenance, failures included, and a lane that fails still writes that run and exits 5. Any other value is a config error, exit 3. A scope only held-out lanes measure still loads, and a bare run scores its functions `no-lane`. The role is part of the lane's table, so toggling it reruns the lane once under `--reuse-unchanged`. |

### The launcher token

A committed `crapkit.toml` runs on every OS its collaborators use, and the path to a
venv's python differs between them. A lane naming `.venv\Scripts\python.exe` fails on
Linux, and one naming `.venv/bin/python` fails under cmd.exe. The loader replaces a
launcher token with the spelling of the OS reading the file:

| Token | Windows | Linux and macOS |
|---|---|---|
| `{python}` | `python` | `python3` |
| `{python:.venv}` | `.venv\Scripts\python.exe` | `.venv/bin/python` |
| `{python:api/.venv}` | `api\.venv\Scripts\python.exe` | `api/.venv/bin/python` |

`DIR` is the venv directory, written with `/`, and the shell reads it from the lane's
`cwd` like any other path in the command. The token works in a lane's `command` and
`retest_command`, in `[crapkit.scoped_tests]` templates beside `{files}`, and in
`mutation_command`. The replacement happens at load, so the full-suite guard,
`doctor`'s interpreter probe and every run read the command the shell will run.
Text that only looks like the token, such as `{PYTHON}` or `{python:}`, stays as
written.

`crapkit init` writes `{python:DIR}` for a venv it finds in the tree and `{python}`
where no venv carries pytest. A machine where that name does not resolve keeps the
name that does, such as `py` on a Windows PATH with only the launcher. A lane behind
a lockfile's manager keeps `uv run python` and its siblings, since the manager picks
the interpreter. See [lanes.md](lanes.md#the-interpreter-a-lane-binds-to).

---

## `[exclude]`

| Key | Type | Default | What it does |
|---|---|---|---|
| `globs` | array of string | `[]` | Paths matching any glob leave the corpus. Each glob matches the **whole** repo-relative path, case-insensitively, and a leading `**/` matches zero or more directories, so one glob covers the repo root and every nested copy. |
| `max_file_bytes` | int >= 0 | absent (no limit) | Files larger than this leave the corpus entirely, minified blobs included. `doctor` reports each one as a `note`, never a FAIL, and the count surfaces as `skipped_max_bytes` in `inventory --json` and `coverage --json`. |

A glob is read the way a scope path is, so a config written on either OS excludes the
same files on both:

- `\` separates directories on every OS: `src\gen\**` reads `src/gen/**`, and
  `**\gen\**` reads `**/gen/**`.
- A leading `./` or `/` is dropped: `./src/gen/**` and `/src/gen/**` read
  `src/gen/**`, from the root and never from the filesystem's.
- A trailing `/` names the directory's contents, as in .gitignore: `src/gen/` reads
  `src/gen/**`.

`crapkit doctor` WARNs on each glob that matches no tracked file and quotes it as
written, with the spelling the loader reads when that differs. Such a glob excludes
nothing, so the files it was meant for stay scored. The globs `init` writes by default
are left out, since they guard trees a repo may never track.

```
$ crapkit doctor
resources: up to 8 analysis worker(s) per pool, 8 shared slot(s); lane log limit 16777216 bytes per file
...
WARN [exclude] glob './src/gen/**' matches no tracked file (read as 'src/gen/**'), so it excludes nothing; fix the path or delete the glob
```

Test directories are excluded **unconditionally**, before `globs` is consulted: any path
component matching `test`, `tests` or `__tests__`, case-insensitively. You do not need a
glob for them, and you cannot glob your way back in.

Dot-directories go the same way, and for the same reason: any path with a component that
opens on a dot leaves the corpus before `globs` is read, `.github/workflows/gen.py` and
`.cursor/skills/skill.py` alike. `init` refuses to build a scope out of one, so a file in
there had nothing that could own it and came back from `doctor` as a tracked file matching
a scope language with no scope path. A dot *file* is not a dot directory and stays in.

A leading `**/` matches zero or more directories, so `**/dist/**` matches a repo-root
`dist/bundle.js` and `web/dist/bundle.js` alike, and never `src/distro/x.py`. Write each
pattern once; a root form such as `dist/**` is still read the way fnmatch reads it (the
root only), so a hand-written one keeps matching what it matched.

`crapkit init` writes this default set, one glob per line:

```toml
[exclude]
# A leading **/ matches zero or more directories, so each glob below reaches the
# repo root and every nested copy. Test directories leave the corpus on their own.
globs = [
  "**/node_modules/**",
  "**/dist/**",
  "**/build/**",
  "**/vendor/**",
  "**/generated/**",
  "**/__generated__/**",
  "**/*.generated.*",
  "**/*.test.*",
  "**/*.spec.*",
  "**/test_*.py",
  "**/*_test.py",
  "**/conftest.py",
  "**/*_test.go",
  "**/*.config.ts",
  "**/*.config.js",
  "**/*.config.mts",
  "**/*.config.cts",
  "**/*.gradle.kts",
]
```

The three `generated` entries keep generated clients and schemas out of the queue: a
generated tree scores like anyone else's debt, and on one monorepo a generated client at
CRAP 90 was the first `next-item`. The four `*.config.*` entries keep runner config files
(`vitest.config.ts` and friends) out of the unclaimed-file doctor check, and `**/*.gradle.kts` keeps Gradle build scripts
out of a kotlin scope: `app/build.gradle.kts` is build configuration. `hook-precommit`
and `claude-hook` apply the same globs the scored corpus does, so a file the list excludes
is gated by neither.

**If your committed config carries only the nested form, its next scan moves files.**
Before 0.5.0 `**/dist/**` left a repo-root `dist/` in the corpus; it now excludes it, and
the same goes for a root `conftest.py` under `**/conftest.py` or a root `*.test.*` file
under `**/*.test.*`. Ratchet marks on a function that leaves the corpus are held, not
dropped. Run `crapkit doctor` after upgrading and read the per-scope file counts.

```
$ crapkit doctor
resources: up to 8 analysis worker(s) per pool, 8 shared slot(s); lane log limit 16777216 bytes per file
...
note app/core.py (181 bytes) skipped: over max_file_bytes
...
```

---

## Tuning the parallelism knobs

`doctor --tune` reads this machine's cpu count and whatever lane durations are already
recorded in `.crapkit/artifacts.json`, or, for a lane with none, the time its
`results_artifact` JUnit report claims, and prints paste-ready lines. It writes nothing
and runs nothing:

```
$ crapkit doctor --tune
# doctor --tune: suggestions for 24 cpu(s); nothing was written
[crapkit]
max_parallel_lanes = 1
analysis_workers = 23
mutation_workers = 6
# lane cost: 1.2s serial -> ~1.2s across 1 lane slot(s)
```

The cost line needs at least one lane duration. With none it says so and the suggestion
comes from the cpu count alone. Its estimate assumes the order a parallel run starts lanes
in, longest first, and the two read each lane's duration the same way. A lane's duration is the one `crapkit coverage`
recorded the last time it ran the lane, else the `time` attributes of the lane's
`results_artifact`. A lane with neither, a stamp with no usable `seconds` or a junit
report that is missing, unreadable (not UTF-8, or not XML) or carries no `time` is an
unknown cost, not a cost of 0, and stops neither command: the sum leaves it out, both numbers become lower bounds, and the line names it. For
lanes of 100 s, unknown and 30 s:

```
# lane cost: 130.0s serial -> ~100.0s across 3 lane slot(s) for 2 of 3 lanes; cost unknown for 'b', which recorded no duration yet (crapkit coverage records one when it runs a lane)
```

The suggestion never proposes more lane slots
than there are lanes, and it stays at 1 while one `coveragepy` lane deletes and combines
another's coverage.py data files, as a lane left on `.coverage` does to a lane on
`.coverage.b` in the same directory: a `# held at 1:` line names them and the `COVERAGE_FILE`
each lane needs ([lanes.md](lanes.md#running-lanes-in-parallel)).

---

## A worked config

```toml
[crapkit]
target = 6
churn_window_months = 12
notes = ["parse errors surface at the CLI boundary, never below it"]
diff_uncovered_max = 0
debt_max_age_months = 6
repayment_min_per_30d = 1
max_parallel_lanes = 2
mutation_command = "python -m pytest -q -x"

[crapkit.scoped_tests]
api = "python -m pytest tests/api -q {files}"
web = "npx vitest run {files}"

[[scope]]
name = "api"
paths = ["api"]
languages = ["python"]

[[scope]]
name = "web"
paths = ["web/src"]
languages = ["typescript", "tsx"]

[[scope]]
name = "legacy"
paths = ["legacy"]
languages = ["python"]
target = 12
notes = ["no new files here: extract into api/ instead"]

[[scope]]
name = "bin"
paths = ["bin"]
languages = ["python"]
coverage_optional = true

[[lane]]
name = "api"
command = "python -m pytest api --cov=api --cov-branch --cov-report=json:.crapkit/cov/py.json --junitxml=.crapkit/cov/junit-api.xml"
artifact = ".crapkit/cov/py.json"
results_artifact = ".crapkit/cov/junit-api.xml"
parser = "coveragepy"
scopes = ["api", "legacy"]
full_suite = false
timeout_seconds = 1800
retries = 1
retest_command = "python -m pytest --junitxml=.crapkit/cov/junit-api.xml -q -k \"{names}\""

[[lane]]
name = "web"
command = "npm run test -- --coverage --coverage.reportsDirectory=../.crapkit/cov/js --coverage.reportOnFailure --reporter=default --reporter=junit --outputFile=../.crapkit/cov/js/junit.xml"
artifact = ".crapkit/cov/js/coverage-final.json"
results_artifact = ".crapkit/cov/js/junit.xml"
parser = "istanbul"
scopes = ["web"]
cwd = "web"
env = { NODE_OPTIONS = "--max-old-space-size=4096" }

[exclude]
globs = ["**/node_modules/**", "**/dist/**", "**/*.generated.ts"]
max_file_bytes = 400000
```

### Multi-scope limits and goals

Combine repo-wide `[crapkit]` defaults with stricter per-scope limits and goals on active
code, looser limits on legacy code, and a `coverage_optional = true` scope for scripts or
entry points that no coverage lane measures:

```toml
[crapkit]
target = 10
ccn_max = 12
coverage_min = 60
crap_goal = 6
ccn_goal = 8
coverage_goal = 80

[[scope]]
name = "core"
paths = ["core"]
languages = ["python"]
target = 6
ccn_max = 6
coverage_min = 80
crap_goal = 4
ccn_goal = 4
coverage_goal = 95

[[scope]]
name = "legacy"
paths = ["legacy"]
languages = ["python"]
target = 20
ccn_max = 18
coverage_min = 40
crap_goal = 10
ccn_goal = 10
coverage_goal = 70

[[scope]]
name = "tools"
paths = ["tools"]
languages = ["python"]
coverage_optional = true

[[lane]]
name = "py"
command = "{python} -m pytest --cov=core --cov=legacy --cov-branch --cov-report=json:.crapkit/cov/py.json --junitxml=.crapkit/cov/py.xml"
artifact = ".crapkit/cov/py.json"
results_artifact = ".crapkit/cov/py.xml"
parser = "coveragepy"
scopes = ["core", "legacy"]
```

Repo-wide `coverage_min` and `coverage_goal` automatically skip `coverage_optional = true`
scopes such as `tools`, because a `cc-only` scope has no coverage lane and no measured
coverage percentage to compare against. Complexity and CRAP settings (`target`, `ccn_max`,
`crap_goal`, `ccn_goal`) still apply to `tools` using `crap = ccn`. Setting `coverage_min`
or `coverage_goal` directly on a `coverage_optional = true` scope is refused at load with
exit 3, as is any contradictory goal (`crap_goal > target`, `ccn_goal > ccn_max`, or
`coverage_goal < coverage_min`).

## Advanced: per-step coverage

`[crapkit.step_coverage]` maps a scope name to one command template that runs
that scope's tests with coverage on. `crapkit step-coverage` runs it to score
the functions a step changed before `verify` does. The mode is off unless you
write the table: `init` never writes it, live or commented, a new or upgraded
config has none, and doctor raises no WARN for a scope without one.

The template must write the artifact of the first `[[lane]]` that claims the
scope, at that lane's `artifact` path and in that lane's `parser` format.
crapkit reads it with that lane's parser, `cwd`, `path_prefix` and `env`, so a
scope no lane claims cannot use the mode. `{files}` is optional: written, it
takes the step's changed files in that scope, each quoted, as in
`scoped_tests`. Doctor fails a `{files}` template on a scope whose paths hold
no test file, as it does for `scoped_tests`. A template with no `{files}` runs
as written.

A worked config for a coverage.py scope whose tests live under `tests/`:

```toml
[[scope]]
name = "pkg"
paths = ["pkg"]
languages = ["python"]

[[lane]]
name = "py"
command = "{python} -m pytest --cov --cov-branch --cov-report=json:.crapkit/cov/py.json --junitxml=.crapkit/cov/junit-py.xml"
artifact = ".crapkit/cov/py.json"
results_artifact = ".crapkit/cov/junit-py.xml"
parser = "coveragepy"
scopes = ["pkg"]

[crapkit.step_coverage]
pkg = "{python} -m pytest tests -q -p no:cacheprovider --cov --cov-branch --cov-report=json:.crapkit/cov/py.json"
```

The `py` lane is the first lane claiming `pkg`, so the template writes
coverage.py JSON to `.crapkit/cov/py.json`, the lane's own artifact. It names
no `{files}`, because `pkg/` holds no test file.

