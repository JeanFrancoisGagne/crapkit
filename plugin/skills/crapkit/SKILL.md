---
name: crapkit
description: "Work one crapkit debt item end to end: the packet that replaces reading the file, the ceiling the edit is judged against, the verdict that clears the commit. Use when the session already names crapkit (crapkit.toml, .crapkit/, crapkit-ratchet.tsv, a CRAP score, `crapkit next-item`, `crapkit brief`), when the user asks to burn down debt or lower complexity in a repo crapkit measures, when a commit is refused with \"crapkit: commit blocked by the complexity gate\", \"crapkit gate: N staged function(s) exceed the CRAP ceiling\" or \"decompose before committing\", or when an edit draws the mid-session advisory \"crapkit advisory: N function(s) over ceiling C\". Not for eslint, husky, or any other pre-commit gate."
---

# Working a crapkit item

One item at a time. The packet carries the file so you never open it, `gate_rule.ceiling` is
the number the edit is judged against, and `crapkit verify` is the only authoritative
verdict. Every link below points at the crapkit repo on GitHub, because the repo this
session works in does not hold those pages.

## What answers each moment

| Moment | What answers it |
|---|---|
| At session start | The short session notice (within 600 bytes, delivered at Claude Code `SessionStart`, in `crapkit mcp` `initialize` instructions, or via `crapkit step --event start`): CRAP in words, each scope's ceiling, capped repo/scope notes, tests first, and that advisories follow edits (`session_notice = false` turns it off) |
| Before opening the file | `crapkit brief PATH NAME --json`, or the MCP `get_function_brief` tool where the server is registered. Read `status` first (`"ok"` to proceed, `"error"` to route to `crapkit-recover`, never read an error envelope as an empty packet). A `carried_from` value means the mark followed the function through a signature edit: it is the function's own debt, and a passing `crapkit verify` re-keys it |
| Which house rules bind here | `notes.repo` and `notes.scope` in the packet |
| An advisory fired on the edit you just made | Decompose that function now, not at the commit wall, or sign it as new debt with `crapkit ratchet seed --reason TEXT` (which the pull request shows its reviewer). The edit landed and nothing was blocked, but the gate refuses the same function later |
| A step packet printed from `crapkit step` | Rows sit highest CRAP first with last-run coverage (or CRAP bounds when no run covers the function) and step history (`new`, `was N at step K`, `back under`), within the 2,000-byte limit with omitted rows counted. Follow its recipe: make failing tests pass first, decompose functions over their Ceiling, pass `crapkit ratchet seed --reason TEXT` for new debt, and add no assertion-free tests, one-line wrappers or weakened tests |
| An advisory says a file could not be read | No function in it was judged, and the commit gate refuses the file once staged. Change what the `UNREAD` line's reason names, or list the file under `[exclude]` |
| An advisory says a marked function rose past its ratchet mark | The marked block: its ccn alone puts its CRAP above the mark at any coverage, and the commit gate refuses it. Decompose until the ccn sits at or under the mark; the mark does not rise |
| An advisory says a marked function rose in ccn and may pass its ratchet mark | The warn block: the commit will go through with a warn, and `crapkit verify` judges the mark with coverage. Add tests that run the new branches, or decompose, before `verify` runs |
| An advisory fired after a Bash command, not an edit | The same verdict, read off the working tree. See [After a shell write](#after-a-shell-write) |
| Before committing | `crapkit rescore FILE --gate` |
| The gate says a staged function rose past its ratchet mark | The commit is refused: its ccn alone puts its CRAP above the mark at any coverage. Bring the ccn back to the mark or under it; the mark does not rise |
| The gate says a staged marked function rose in ccn and may pass its ratchet mark | The commit went through, but the higher ccn may have taken its CRAP past the mark, and `crapkit verify` judges that with coverage. Add tests that run the new branches, or decompose, before `verify` runs |
| The gate says a staged function carries the mark recorded for another key | A signature edit renamed the function, and the mark its old key held counts for it: the count line counts it, and a rise names the old key as `(carried from OLD)`. The line names the move: a passing `crapkit verify` re-keys the mark, or run the `crapkit ratchet move --function` command it prints |
| Where does new code go | `crapkit worklist --top N`, `crapkit coupling`, `crapkit duplication` |
| Active limits vs steering goals | `gate_rule` in `crapkit brief PATH NAME --json` (`ceiling`, `ccn_max`, `coverage_min`, `crap_goal`, `ccn_goal`, `coverage_goal`) and `tier` / `tier_reason` in `crapkit worklist --json` and `crapkit next-item`. `tier: "limit"` items breach enforceable limits (exit 6 on the gate); `tier: "goal"` items steer optional burn-down and never fail any gate |
| Which branches need tests | `uncovered_lines` and `est_uncovered_paths` in the packet |
| Running the owning scope's tests | `commands.scoped_tests`, run verbatim, never retyped |
| Optional step coverage (advanced) | `commands.step_coverage` (`crapkit step-coverage FILE`), run verbatim when non-null to measure the step before `verify`; off unless the repo wrote `[crapkit.step_coverage]` |
| Before a PR | `crapkit verify --reuse-artifacts`, or `crapkit verify --base REF` |
| Seeding standing or accepted debt | `crapkit ratchet seed` on a first seed or legacy functions; once a marks file is committed, adding a mark on a new function requires `crapkit ratchet seed --reason TEXT` (recorded in `crapkit-reasons.tsv` and quoted by `verify` and the PR comment) |
| verify prints a `SUPPRESSION` line | The change adds a coverage-suppression comment (`# pragma: no cover`, an istanbul, c8 or v8 ignore). It fails nothing, but the score it lowers is not a fix: write the test that runs those lines, or keep the comment only on a line no test can reach |
| Did the last refactor hold | `crapkit explain PATH NAME`, and the packet's `regrowth` |
| What this session changed | `crapkit digest` |
| Handing the state to a human who will not run a command | `crapkit report`, which writes `.crapkit/report.html` and prints the path |
| Boy-scout scan of the file | `file_functions` and `file_totals` in the packet |
| A lane command crapkit refuses on Windows | Write the value in double quotes. cmd.exe does not treat `'` as a quote, so a single-quoted value reaches the runner one word per space and the guard reads a positional |
| `crapkit doctor` WARNs that a lane declares no `results_artifact` | Coverage is measured either way. Two checks go dark for that lane's scopes until it names a junit file: the crashed-worker trust check, and exit 8, the no-new-failures check |
| `crapkit doctor` notes that a reader can measure a cc-only scope | Adding the lane is the repo owner's call: uncomment the lane init left, delete `coverage_optional`, then `crapkit ratchet seed --scope NAME`. Until then the remedy stays `decompose` |
| `trend` or `report` writing in a checkout you meant to keep read-only | Both fill a per-run rollup cache in the store. `commands.refresh_writes_run` marks a new coverage run; it does not promise that the other packet commands leave the filesystem unchanged |
| `mutate` left worktrees behind | Every worker uses a kept worktree, including the default of one. `crapkit mutate --drop-pool` reclaims them. See [mutation worktrees](https://github.com/JeanFrancoisGagne/crapkit/blob/main/docs/configuration.md#mutation-worktrees) for preparation, concurrent runs and cleanup |

Field semantics live in [docs: the brief payload](https://github.com/JeanFrancoisGagne/crapkit/blob/main/docs/agent-json.md#brief);
the five-step loop lives in [AGENTS: the packet](https://github.com/JeanFrancoisGagne/crapkit/blob/main/AGENTS.md#1-the-packet).

## After a shell write

The shipped plugin registers `Edit|Write|Bash` in one async handler, so source written through
a shell heredoc or a `python - <<PY` block draws the same step packet as an Edit, in every
scored language. A `Bash` PostToolUse event carries the command and never a file path, so it
walks up from the session directory for `crapkit.toml` (stopping at `.git`; with none, it
starts no git process and stays silent). When a `crapkit.toml` is found, it reads the working
tree once (`git status`) and judges the dirty or untracked scored-language files whose mtime
lands inside a 12-second window, sorted, at most 25 of them (naming the count of any omitted
files), each under its own nearest `crapkit.toml`. Scope, sequencing, ratchet marks and the
untracked rule mean what they already meant, and nothing is blocked. Under protocol 2 the
bounded step packet arrives as context on exit 0; under protocol 1 it arrives on stderr at
exit 2.

A repository whose only `crapkit.toml` sits below the session directory gets no Bash advisory
(while Edit and Write still reach it because they walk up from the edited file). A clean tree,
a file older than the window, or a shell call with no `crapkit.toml` at or above the session
directory all stay silent, so what an advisory names here is source written seconds ago, never
the tree's standing debt.

The hook remembers, per session, the bytes each advisory judged under `.crapkit/steps/`, so a
touch, a same-bytes rewrite or a test run after your edit does not repeat an advisory you
already heard. New bytes are judged again. Source that lands with an old mtime (a command that
ran longer than the window, `cp -p`, `mv`, an unpacked archive) is never judged here; the commit
gate catches it.

An advisory that says `<file> could not be read` or `git could not report what changed in
<file>` judged nothing in that file. It is not a pass: fix what its second line quotes, the
reader's reason or git's error, before you trust silence from the hook on that file.

## Two fields decide whether a number is worth reading

On every `--json` command (`crapkit brief --json`, `crapkit next-item`) and every MCP tool
(`get_function_brief`, `get_next_item`), read `status` first: `"ok"` means the command
answered, `"fail"` means a verdict payload, and `"error"` means the command failed (read
`error.kind` and `error.message` and route to `crapkit-recover`; never take an error
envelope for an empty queue or empty packet). On a nonzero exit from `crapkit next-item`,
stdout is empty and stderr holds the reason.

Once `status` is `"ok"`, read `scored_changes` and `uncovered_lines_note` first.
`scored_changes` counts the files the run scored whose content changed since, your own
uncommitted edits included. Anything but `0`, `null` included, means run `commands.refresh`
before anything else. `stale` agrees with `scored_changes` (`true` when a scored file's
content changed, `false` when none did, `null` when unknown: an amend with no byte moved
stays `false`, and an uncommitted edit sets `stale: true`).
Before you trust a line number, read `lanes.<name>.fresh` on `next-item` and `worklist
--json`, or `lane.fresh` on `brief --json`: `false` lists the moved files in `changed`, and
their uncovered lines are withheld until `commands.refresh` runs.
The loop is done when `crapkit next-item` says `status: "ok"` and `empty: true` with
`scored_changes: 0`, `skipped_claimed` absent and `reasons.no_lane_over_target` 0. `uncovered_lines: null`
means no artifact named lines for this file, and `flag` says which case you are in:

- `untested`: write the first test at the public seam, then `crapkit coverage`. The lines appear. The exception is `remedy: split-lines`: another function shares the source lines, or a Python def's body starts on the line its signature ends, so no test moves the score. Put each definition on its own lines, and such a def's body on its own line after the signature, first.
- `measured`: the file's bytes changed since a lane measured it. Rerun `crapkit coverage`; committing changes nothing.
- `cc-only`: the scope sets `coverage_optional`, so only decompose clears it. Every scope init writes no live lane for lands here (init writes live lanes for pytest, Vitest and Jest). When a reader can measure the scope's language, the note names its parser and lanes.md recipe.
- `no-lane`: no lane measures this scope, so no test run can name lines. Declare a `[[lane]]` for it, or set `coverage_optional` when no test can reach it. `next-item` never hands one out; `brief` can.

An `uncovered_lines` of `[]` means the artifact answered and nothing is dark. An `excluded`
function also reads `[]`: its artifact was told to leave it out, so `crap` is `ccn` and
only decompose moves it.

Read `criterion` beside `cov` on `next-item`, `brief --json`, `get_next_item` and
`get_function_brief`. `criterion: statement` means the artifact measured no branch in the
function, so 100% there says every line ran, not every path; `criterion: invoked` means it
measured neither branches nor statements. `criterion: null` beside `flag: measured` means an
older crapkit stored the run, so run `commands.refresh` to record it.

Read `tier` and `tier_reason` on `crapkit worklist --json` and `crapkit next-item`, and check
`gate_rule` in `crapkit brief PATH NAME --json` (`ceiling`, `ccn_max`, `coverage_min`,
`crap_goal`, `ccn_goal`, `coverage_goal`). Items with `tier: "limit"` breach an active limit
and rank strictly ahead of `tier: "goal"` items. Never confuse a `tier: "goal"` item with a
gate failure: goals never fail `hook-precommit`, `claude-hook`, `rescore --gate` or `verify`.

## Decompose: subtract first

A dead branch deleted drops ccn for free and needs no new name. Then extract private
helpers, picking names `file_functions` shows the file does not hold yet. Over the ceiling
and unsure where the cut goes: read [cuts.md](cuts.md).

One function that is a whole command handler rather than one decision is a redesign, not a
split. Say so and stop.

## With tdd

The packet supplies what `tdd` otherwise asks a user for. `params`, `file_functions` and the
module's exports are the pre-agreed seam. `gate_rule.ceiling` is the pre-agreed scope.
Everything else about writing the test first comes from `tdd`.

## One packet per function you actually edit

A packet is large and mostly source text. Trajectory questions (did this fall and come back,
when did it get worse, which commits touched it) go to `crapkit explain PATH NAME`, which
answers them far cheaper.

## Where a repo trap goes

A trap you learn about the repo goes into its `crapkit.toml` `notes`, repo-wide or under the
owning scope, where every future packet carries it. Keys are documented in
[docs: configuration](https://github.com/JeanFrancoisGagne/crapkit/blob/main/docs/configuration.md).
This file stays repo-free.

## Naming an anonymous function

The packet's `handle` field is the stable form: `(anonymous)#N` names the Nth anonymous
function in the file, counted by start line. `crapkit brief` and `crapkit claims` both take
it. The function's start line is the fallback handle.

## Routing

- A command refused (exit 3 to 9, a lane with no artifact, a ratchet conflict), or printed a line that reads like a refusal and is not: the `crapkit-recover` skill.
- An unattended or multi-phase run: `show-me-your-work`, with `verify`'s `run_id` in the evidence cell.
