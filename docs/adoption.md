# Adoption

Use this page to choose scopes, connect tests and seed existing debt. The
[Python](../README.md#quickstart-python) and
[TypeScript](../README.md#quickstart-typescript) quickstarts show the commands in
order. Existing installations should start with [Upgrading](upgrading.md).

## Evaluate with one command before `init`

When your CI already writes a coverage file, score it before you write any config:
`uvx crapkit score src --coverage lcov.info --fail-above 30 --junit crapkit.xml`. It prints
CRAP per function for the git-tracked source under `src`, worst first, and exits 6 when a
function scores above 30. It reads lcov, coverage.py JSON, istanbul JSON, Cobertura XML,
JaCoCo XML and Go coverprofiles with no `--format`, and writes
nothing under the repo but `crapkit.xml`: a JUnit report with one test case per function,
failed when it scores above 30, which GitLab, Jenkins and Azure Pipelines show as test
results. Run `crapkit init` once the numbers say crapkit is worth wiring in.

## Cut fewer, broader scopes first

A scope is a ceiling plus a language set, not a package. One scope per language per
top-level tree is the right opening move, even in a repo with twenty packages.

Every scope needs a lane or `coverage_optional = true`; otherwise `doctor` fails.
One lane can measure several scopes, so ten scopes do not require ten commands.
Each measured scope also needs a `scoped_tests` template for the edit loop. Start
with the scope boundaries your coverage commands and test routing can support.

`crapkit init` writes one scope per top-level source directory until a language has more
than N = 12 of them. Past that it writes one scope for the language, named after it, whose
`paths` list each of those directories. Three repos set N, the smallest count that folds the
first and neither of the others:

| Repo | Top-level packages | Scopes `init` writes |
|---|---|---|
| a layered repo, one python package per layer | 100 | 1 (`python`) |
| a python library | 3 | 3 |
| a python monorepo | 12 | 12 |

`crapkit init --scopes per-package` keeps one scope per directory at any count, and
`--scopes per-language` folds at any count. A directory holding a workspace whose
`package.json` names its own test runner keeps its own scope in every layout, since a lane
runs there. Over an existing `crapkit.toml`, `init` changes no scope.

Splitting later is cheap. Ratchet marks are keyed by path and function name with no scope
in the key, so re-cutting scopes leaves every recorded mark exactly where it was. Start
coarse, and split a scope the day you actually want a different ceiling or a different test
command for part of it.

When you do split, a nested scope wins over the scope that contains it. Declare `src` and
then `src/web`, and every file under `src/web` belongs to `src/web`: for scoring, for lane
reuse, for `test-scoped` routing, and for the ceiling `crapkit brief` hands an agent.

## Exclude, lane, or coverage_optional

Three ways to stop a file reading as untested debt, and they are not interchangeable.

| Choice | For | What it costs |
|---|---|---|
| `[exclude] globs` | generated, vendored, minified, build output | the code leaves the corpus completely and never scores again |
| a new `[[lane]]` | code you would test if a runner were wired to it | one command and one artifact path to keep true |
| `coverage_optional = true` | code no test can reach (entry points, deploy scripts, generated shims), and any scope whose runner writes none of the six coverage formats crapkit reads | the scope still scores on complexity, and `remedy` narrows to `ok` or `decompose` |

The wrong pick in either direction is expensive. Excluding real code hides its debt
permanently and silently, and nothing ever reports what you excluded. Setting
`coverage_optional` on testable code turns every `add-tests` verdict in that scope into `ok`.
Prefer the lane whenever a runner could plausibly reach the code.

Sometimes none can. crapkit reads six coverage formats, and Zig has none of them, so a Zig
scope has no lane to prefer; neither has a shell or PowerShell scope unless kcov or Pester
writes a report for it. There `coverage_optional` is the honest answer, not a shortcut, and
`crapkit init` already wrote it: every scope init writes no live lane for comes out of
`init` carrying the key. When init detects a toolchain at the repo root that writes one of
the formats, such as cargo llvm-cov, Gradle or go test, it leaves that lane commented in
`crapkit.toml`: uncomment it and delete the key to measure the scope. What is left for you
is the first reason: code no test can reach, such as entry points and deploy scripts. See
[lanes.md](lanes.md#which-languages-a-lane-can-measure).

## What to do about `no_lane_over_target`

`reasons.no_lane_over_target` above zero in `crapkit next-item` blocks the stop condition:
rows the queue cannot hand out are over their ceiling anyway. Three real answers, in order:

1. **Declare the `[[lane]]`.** The default. The rows are measurable and nobody wired them.
2. **Set `coverage_optional`** on the scope, when no test can reach that code by design.
3. **Exclude it**, only when the files should not be scored at all.

`crapkit next-item --exclude FRAG` is not on that list. It is a session flag, so the count
goes to zero for you and the next session sees the rows again.

## `scoped_tests` belongs between doctor and coverage

The quickstarts run `crapkit init`, then `crapkit doctor`, then `crapkit coverage`. Fill in
the `[crapkit.scoped_tests]` table between the last two. `init` already wrote an entry per
scope, each under one comment line naming the form it chose: `{files}` where the scope's
own paths hold a test file, the whole-suite form where they do not (naming the repo's test
directory unless pytest's `testpaths` already collects it), a workspace's own
`npm run test -w <dir>`, or the runner's related-tests mode. Live where the repo's own
files prove the command and commented everywhere else, so uncommenting is usually the
whole job. `doctor` then repeats `init`'s lane probe for each lane that runs `pytest --cov`,
in its command or in the package.json script it runs: it names the interpreter and the
pytest and pytest-cov versions the lane resolves to, fails a lane whose python cannot import
pytest-cov, and prints a `note` for a lane an environment manager heads (`uv run python -m
pytest`), which it does not probe. It fails a `{files}` template on a scope holding no test
file, and WARNs on a coverage.py lane whose tracked tests start a Python subprocess
(`sys.executable -m`, `-m` a scored package, or a `[project.scripts]` name) while the
coverage settings it reads carry no `patch = ["subprocess"]`: under pytest-cov 7 a function
only the child runs scores 0%.

Every python line it wrote names one launcher, the lockfile's where the repo has one:
`uv run python -m pytest ...` on a `uv.lock` repo, in the lane command, in the entries
here, and in the commented `[[lane]]` template. Step 3 measuring one environment while
step 4 tests another is the bug that rule exists to prevent, so keep the prefix on any
line you write by hand.

Skip it and nothing breaks loudly, which is the hazard. A repo with lanes and no templates
scores fine, doctor reports the gap as a warning, and every packet `crapkit brief` builds
hands back `commands.scoped_tests: null`. Step 4 of the burn-down loop then quietly does not
exist for any agent that ever works this repo.

## The two-templated-scopes trap

A `{files}` template on a scope whose tests live outside its `paths` is what springs it.
`init` no longer writes one there and `doctor` fails one it finds, but a hand-written
config can still carry it. A test file that lives outside every scope's `paths`, under a
`test`, `tests` or `__tests__` directory, routes to the single scope that declares a
template. With two templated scopes there is no single
owner, and `crapkit test-scoped tests/test_stats.py` exits 3. Naming a source file instead
routes fine and then hands the runner a source path to collect tests from: no tests ran,
runner exit 5, crapkit exit 1.

The way out is the whole-suite form. A template with no `{files}` placeholder runs exactly
as written, so the scope runs its own suite whichever of its files you name:

```toml
[crapkit.scoped_tests]
calc = "uv run python -m pytest tests/test_grade.py -q -p no:cacheprovider"
util = "uv run python -m pytest tests/test_stats.py -q -p no:cacheprovider"
```

`uv run` there is the launcher, not decoration: this repo carries a `uv.lock`, so that
is the prefix `init` wrote on its lane command and on every line of this table. A repo
with no lockfile names no launcher, and the same two lines start at `python`.

Keep `{files}` only for a scope whose tests live under its own `paths`, where narrowing to
the files you named is what you want.

## The first verify taints the baseline

An early `crapkit verify` can fail on pre-existing debt that no ratchet marks cover.
A failed verify then prevents later coverage runs from silently replacing its
baseline: subsequent runs print `run N is not the baseline: verify run M FAILED ...`
and compare against an older trusted run when one exists.

Prevent it by seeding first. `crapkit ratchet seed` records today's over-target functions as
accepted debt, so the first verify judges your edit rather than the repo's history.

Once it has happened, two escapes, both legitimate:

- Fix the findings the older baseline still shows, then run `crapkit verify` again.
- Accept the newer run by name: `crapkit verify --baseline N`, a visible act somebody can
  audit later.

`crapkit runs list` prints `verdict=-` on runs that rendered no verdict. See
[The trusted baseline](../README.md#the-trusted-baseline).

Since 0.4.5 the same failure also blocks `crapkit ratchet seed` and `crapkit ratchet prune`,
which used to take the newest trusted run and would happily sign marks off a `coverage` run
made after the failure. They now walk back with `verify` and say what they stepped over: the
failed verify and the newer run behind it (`skipped failed verify run 2 and the newer run
3`), with the `--baseline` that reads the newer run. If the failure stands in front of every
trusted run there is, both refuse and say a fresh `coverage` would be refused the same way.
That is the case you hit by running `verify` before seeding, so seed first
([ratchet.md](ratchet.md#seed-and-prune-pick-the-run-verify-picks)).

## Planning a campaign

Once the repo is seeded and green, somebody has to decide how many sessions run at once and
what that costs. The facts a plan needs, in the order it meets them. The timings come from
the 31,459-file repo the 0.4.5 performance work was refereed against.

**Two fan-outs, and the two N count different things.** `crapkit brief --batch N` emits one
packet per queue item, top N, and the orchestrator hands one packet to one session: its N is
a packet count. `crapkit worklist --batches N` cuts the active list into at most N groups
that share no file, and each group is one agent's territory: its N is an agent count.
Disjoint file sets are what make the resulting diffs merge, so the batches are the shape to
reach for once a session does more than one function.

The packets do not deal themselves one per batch, because the two commands rank
differently: `worklist` ranks by risk, which is ccn times recency-weighted churn, and the
queue behind `brief --batch` ranks by CRAP. On a six-file fixture repo:

```
$ crapkit worklist --batches 3
batch 1: 6 items in 3 files: calc/charlie.py, calc/delta.py, calc/foxtrot.py
batch 2: 2 items in 1 files: calc/alpha.py
batch 3: 4 items in 2 files: calc/bravo.py, calc/echo.py
```

`crapkit brief --batch 3` on that same run returned packets for `calc/alpha.py`,
`calc/echo.py` and `calc/bravo.py`: batch 2 once, batch 3 twice, batch 1 never. So an agent
holding a batch briefs its own rows. Every `batches[].entries[]` row carries `path` and
`function`, which are the two arguments `brief` takes, so the session runs one
`crapkit brief PATH "FUNCTION"` per item it picks up.

**One `brief --batch N` per wave, never N `brief` calls**, when it is the orchestrator
dealing packets. The batch call reads the store, the churn log and the ratchet file once,
and since 0.4.5 it shingles the repo once for the whole batch instead of once per packet. A
batch of 5 went from 11.8 s to 5.2 s, output byte-identical. That saving is the
orchestrator's; a session briefing the handful of items in its own batch pays a cold start
either way. Twins are the exception: the store keeps the run's shingle index, so only a
brief that finds none stored shingles the repo.

**The coupling cache is per checkout, and the first run in each pays for it.** Ranked
co-change pairs live in `.crapkit/coupling-cache-v2.json`, which `init` already gitignores
along with the rest of `.crapkit/`. Warm, `coupling` costs 0.11 s instead of 1.05 s and
`worklist --batches` 62% less. A fleet of ten worktrees is ten cold runs, once each. Passing
`--min-support` or `--min-confidence` off their defaults bypasses the cache every time, so
keep the fleet on the defaults unless somebody is investigating.

**Every mutation worker uses a kept worktree**, including the default of one.
Budget one checkout per worker and reclaim the pool with `crapkit mutate --drop-pool`.
See [mutation worktrees](configuration.md#mutation-worktrees) for preparation,
concurrent runs and cleanup.

**`trend` and `report` write.** Both fill a per-run rollup table on first read, which is what
takes `trend` from 4.58 s to 0.04 s. A session holding a checkout it must not write to should
not be the one running them, though the write is best effort and neither command fails when
it cannot land.

Nothing skips `verify`, so budget one full run per session that finishes an item. Caching a
verdict on HEAD plus the dirty file names was measured for 0.4.5 and rejected: that key
cannot see a second edit to a file that was already dirty, and a gate that misses one edit is
worse than a slow gate.

Upgrade before sessions fan out. Measure once, review any function-identity changes,
and commit the resulting ratchet changes on the shared starting branch. The
[upgrade guide](upgrading.md) separates metric restamping from identity mapping;
a blanket seed cannot establish which callback an old mark belongs to.

## Put repo traps in `notes`

Every repo teaches its agents something that no config key expresses: a module that must
stay importable without side effects, a generated file that looks hand-written, a helper
everything already imports. Put it in `[crapkit] notes` for the repo, or in a `[[scope]]`'s
own `notes` when it binds one tree only.

`crapkit brief` carries both into every packet, so the trap arrives with the work instead of
living in a commit message nobody reads. Keys are documented in
[configuration.md](configuration.md).

## Install the agent surface last

Wire the harness after the CLI, which its MCP server and hook run. It can go in before the
repo has a `crapkit.toml`: there the hook stays silent, and an agent asked to add a CRAP gate
loads the `crapkit-onboard` skill, which runs `crapkit init`, `crapkit doctor` and the first
`crapkit coverage`. The `crapkit` skill takes over once the repo scores.

**Claude Code users install the plugin.** One artifact, versioned against the CLI:

```
claude plugin marketplace add JeanFrancoisGagne/crapkit --sparse .claude-plugin plugin
claude plugin install crapkit@crapkit
```

`--sparse` checks out the two small directories the plugin ships from, where a clone of
the whole repository can outrun Claude Code's 120-second clone timeout.

It carries three skills, the read-side MCP server, an advisory PostToolUse hook that names
functions an edit pushed over their ceiling, a synchronous SessionStart notice, and a
synchronous Stop check that runs the gate over the dirty tree and blocks a Claude Code stop
at most once per session on a refusal (`stop_check = false` turns it off). The commit gate
remains the commit-time enforcement point. Cursor imports the plugin Claude Code installed in the
same home, or users without Claude Code can copy `plugin/cursor/hooks.json` into
`.cursor/hooks.json` (also carried in the installed package). GitHub Copilot CLI installs it with `copilot plugin marketplace add
JeanFrancoisGagne/crapkit` and `copilot plugin install crapkit@crapkit`, and VS Code loads
it once you add it as an agent plugin ([harnesses](harnesses.md#vs-code-with-github-copilot)).
In all three the hook hands the advisory to the model as added context. After a CLI
upgrade, `crapkit doctor --plugin-root PATH` compares the two and exits 0 when they agree.
When it found the install under PATH rather than at it, it first prints `crapkit doctor:
checking ROOT`, naming the install it read.

The plugin registers that one async hook on `Edit|Write|Bash`, so shell writes in every
scored language receive the same step packet without any settings edit. A `Bash` event walks
up from the session directory for `crapkit.toml` ([ADR 0005](adr/0005-a-bash-event-finds-its-config-from-the-session-cwd.md)),
starting no git process when none sits at or above it; a repo whose only `crapkit.toml` sits
below the session directory gets no `Bash` advisory, while `Edit` and `Write` still reach it.
`doctor --plugin-root` also flags any leftover hand-registered `Bash` entry in your Claude
settings files as a duplicate to remove.

Codex users can install the three skills, MCP server, and Codex hook adapter through its own plugin manager,
Codex 0.131.0 or newer:

```
codex plugin marketplace add https://github.com/JeanFrancoisGagne/crapkit.git --ref v0.9.0 --sparse .claude-plugin --sparse plugin
codex plugin add crapkit@crapkit
```

The plugin's Codex manifest registers `crapkit codex-hook` on `PostToolUse` for `apply_patch`
and `Bash` so edits and shell writes send the step packet to the model as context on exit 0
([README: Codex](../README.md#codex)). `--ref` pins the marketplace to the release's tag.
Without it the marketplace follows main, and Codex reinstalls the plugin from main at its
next start once main moves, ahead of the CLI. After a CLI upgrade, follow
[plugin and MCP client updates](upgrading.md#plugin-and-mcp-clients): Claude Code
refreshes its marketplace and updates the plugin; a Codex marketplace added at a tag
stays there, so it is removed and added at the new tag before the plugin is installed
again. The listing that checks it takes `--json` from Codex 0.137.0. Then start a fresh
client session.

Every other agent takes the MCP server from its own config file, and
[Wiring crapkit into your agent](harnesses.md) has the block to paste for each one:

| Harness | What it gets |
|---|---|
| Claude Code | the plugin: three skills, the MCP server, the `SessionStart` notice, the advisory `PostToolUse` hook (`Edit`, `Write` and `Bash`), and the once-per-session `Stop` check (`stop_check = false` turns it off) |
| Codex | the plugin: three skills, the MCP server (with the session notice in MCP `initialize` instructions), and the Codex hook adapter (`apply_patch` and `Bash`), or `crapkit init --skills` into `.agents/skills` (or `crapkit init --skills "$CODEX_HOME/skills"`) |
| Continue | `crapkit mcp` from [its config](harnesses.md#continue) (session notice in `initialize` instructions), and the skills with `crapkit init --skills .continue/skills` (or `.claude/skills` or `~/.continue/skills`) |
| Zed | `crapkit mcp` from [its config](harnesses.md#zed) (session notice in `initialize` instructions), and the skills with `crapkit init --skills ~/.agents/skills` |
| Cursor | standalone hook file (`plugin/cursor/hooks.json` copied into `.cursor/hooks.json`), or the advisory hook imported from an installed Claude Code plugin; `crapkit mcp` from [its config](harnesses.md#cursor) for the tools and the session notice in `initialize` instructions; `crapkit init --skills` installs the three skills into `.agents/skills` |
| GitHub Copilot CLI, VS Code | the advisory hook, from the Claude Code plugin they load; `crapkit mcp` from its config ([GitHub Copilot CLI](harnesses.md#github-copilot-cli), [VS Code](harnesses.md#vs-code-with-github-copilot)) for the tools and the session notice in `initialize` instructions; `crapkit init --skills` installs the three skills into `.agents/skills` |
| pi | the pi adapter (`plugin/pi/crapkit.ts`, [README: pi](../README.md#pi)); `crapkit mcp` from [its config](harnesses.md#oh-my-pi) (session notice in `initialize` instructions); `crapkit init --skills` installs the three skills into `.agents/skills` |
| Gemini CLI | `crapkit mcp` from [its config](harnesses.md#gemini-cli) (session notice in `initialize` instructions), and the skills with `crapkit init --skills ~/.gemini/skills` |
| every other MCP client | `crapkit mcp` as a stdio server, from [its section](harnesses.md): twelve read-side tools and the repo's session notice in `initialize` instructions (off with `session_notice = false`), no skills, no hook; calls can write caches and store metadata |
| Aider | `crapkit rescore --gate` as its [lint command](harnesses.md#aider) |
| an agent-evaluation harness | its private suite declared as a lane with `role = "held_out"` and run by name, `crapkit coverage --lane NAME --json`; the agent it scores never sees the lane or its runs ([Held-out lanes](lanes.md#held-out-lanes)) |
| anything else | the pre-commit hook and CI, which are git and shell and need no harness at all |

A runtime with a skills directory but no marketplace runs `crapkit init --skills` (into
`.agents/skills` by default, or `crapkit init --skills DIR` to install `plugin/skills/*`
into its directory) and gets the skills alone: `~/.claude/skills` for Claude Code,
`$CODEX_HOME/skills` (`~/.codex/skills` by default) for Codex, `~/.gemini/skills` for
Gemini CLI. Each lists
`crapkit-onboard` to the model with the other two, and its description keeps it to a repo
with no `crapkit.toml`; in Gemini CLI, `gemini skills disable crapkit-onboard --scope user`
takes it out once the repo is adopted. Each agent reads its own MCP key and fields, and one agent's block starts
nothing in another's, without an error: [Wiring crapkit into your agent](harnesses.md)
gives the block for each of 27. The server's contract is in
[agent-json.md](agent-json.md#mcp-server).

## Team rollout

A team lead can turn the Claude Code plugin on once for every collaborator and cloud session
by committing `.claude/settings.json` at the repository root:

```json
{
  "extraKnownMarketplaces": {
    "crapkit": {
      "source": {
        "source": "github",
        "repo": "JeanFrancoisGagne/crapkit"
      }
    }
  },
  "enabledPlugins": {
    "crapkit@crapkit": true
  }
}
```

- `extraKnownMarketplaces` registers the `crapkit` marketplace from GitHub
  (`JeanFrancoisGagne/crapkit`) when someone opens and trusts the repository, without a
  per-user marketplace add.
- `enabledPlugins` turns `crapkit@crapkit` on once the repository is trusted, so local and
  cloud sessions load the three skills, the MCP server and the advisory hook automatically.

Each collaborator or cloud container still installs the `crapkit` CLI on `PATH`, because the
plugin's MCP server and PostToolUse hook run that CLI. For agents that read repository skills
and `AGENTS.md` instead of a Claude Code plugin, run `crapkit init --skills` once and commit
`.agents/skills/` and the `<!-- crapkit:begin -->` block in `AGENTS.md`.

## Any other host

Any editor, runner or agent harness with an edit or turn hook can get per-step complexity
advice without a dedicated adapter by calling the neutral `crapkit step` command:

```
crapkit step --json --path FILE --session ID
```

For a turn hook that knows no edited paths, omit `--path`:

```
crapkit step --json --session ID
```

Without `--path`, `crapkit step` walks up from the working directory for `crapkit.toml`
(stopping at `.git`, [ADR 0005](adr/0005-a-bash-event-finds-its-config-from-the-session-cwd.md)),
starts no git process when none sits above it, and otherwise judges every dirty scored-language
file under its own nearest config (sorted, 25 at most, naming the count of any omitted files).

`crapkit step` prints the verdict on exit 0 without enforcing a block itself, and writes no
run to the repository or snapshot store. Pass `--event stop --json` to get the same dirty-tree
gate verdict that Claude Code's `Stop` check uses. Exit 0 means crapkit answered (advice,
unjudged or silent); exit 2 is a usage error, and exit 3 means `crapkit.toml` could not be read
(printing the schema 2 error envelope under `--json`).

Parse stdout as one JSON object carrying `schema`, `status`, `exit`, `event`, `session`,
`outcome` and `roots`:

- Read `outcome`: `"silent"` means nothing to say (including files under no `crapkit.toml`,
  unscoped files, deleted files, mid-rebase trees, and pardoned functions); `"advice"` means
  one or more changed functions need attention; `"unjudged"` means a changed file could not
  be read or diffed.
- Walk `roots[]`. Each entry gives its config directory (`root`), its `files[]` (`path`,
  `scope`, `ceiling`, `state`, `reason`) and its `functions[]` (`path`, `line`, `handle`,
  `ccn`, `finding`, `mark`, `base_ccn`, `carried_from`, `mark_ambiguity`).
- On `"advice"`, show each entry in `functions[]` whose `finding` is `"over_ceiling"`,
  `"marked_rise"` or `"unproven_rise"`. A `"carried"` entry records a signature edit
  pardoned through its carried mark.
- On `"unjudged"`, show each entry in `files[]` whose `state` is `"unread"` or
  `"unreadable_name"` along with its `reason`.

Without `--json`, `crapkit step --path FILE` prints plain ASCII lines when `outcome` is
`"advice"` or `"unjudged"`, and prints nothing when `outcome` is `"silent"`. Full schema
reference: [Step result](agent-json.md#step-result).

## Advanced: per-step coverage

Per-step coverage (`crapkit step-coverage`) is an advanced, opt-in mode that measures the
functions your working tree changed before `crapkit verify` runs. It stays off unless you
write a `[crapkit.step_coverage]` table in `crapkit.toml`: `init` never writes it, `doctor`
never asks for it, and no default flip is planned. It writes no run to `.crapkit/crap.sqlite`
and never becomes a baseline. Pilots did not show uncovered-lines feedback helping agents
finish debt items faster, so keep it off unless your workflow specifically wants mid-step
coverage numbers. See
[configuration.md](configuration.md#advanced-per-step-coverage) for the worked config and
[lanes.md](lanes.md#a-step-run-is-never-a-baseline) for isolation, `--last` delivery states
and pool mechanics.

In a repository without `[crapkit.step_coverage]`, the command exits 3 and names the table:

```
$ crapkit step-coverage
crapkit: none of the 1 changed file(s) is in a scope with a [crapkit.step_coverage] template; add one for the scope you changed under [crapkit.step_coverage], or let verify judge the step
```

With `[crapkit.step_coverage]` configured on the demo fixture, adding an untested ccn-5
function (`band_of`) to `calc/report.py` prints its CRAP score and uncovered changed lines:

```
$ crapkit step-coverage
step-coverage: 1 changed file(s), 1 function(s) touched (advisory, writes no run)
  scope 'calc': lane 'py', runner exit 0, 0.9s
  calc/report.py:38  band_of( score , curve )  ccn 5  cov 0%  crap 30.0  add-tests; changed lines no test ran: 39,40,41,42,43,44,45,46,47
```

Adding a new module (`calc/fresh.py`) that no test imports marks it `no test loads this file`:

```
$ crapkit step-coverage
step-coverage: 2 changed file(s), 2 function(s) touched (advisory, writes no run)
  scope 'calc': lane 'py', runner exit 0, 0.9s
  calc/fresh.py:1  fresh( x )  ccn 2  cov 0%  crap 6.0  ok; no test loads this file; changed lines no test ran: 1,2,3,4
  calc/report.py:38  band_of( score , curve )  ccn 5  cov 0%  crap 30.0  add-tests; changed lines no test ran: 39,40,41,42,43,44,45,46,47
```

Editing a measured file after that run marks the saved answer `moved` when `--last` reads it
without re-running tests:

```
$ crapkit step-coverage --last
step-coverage: 2 changed file(s), 2 function(s) touched (advisory, writes no run)
  scope 'calc': lane 'py', runner exit 0, 0.9s
  calc/fresh.py:1  fresh( x )  ccn 2  cov 0%  crap 6.0  ok; no test loads this file; changed lines no test ran: 1,2,3,4
  calc/report.py:38  band_of( score , curve )  ccn 5  cov 0%  crap 30.0  add-tests; changed lines no test ran: 39,40,41,42,43,44,45,46,47
  delivery: moved (calc/report.py)
```

Measured on AMD Ryzen 9 9950X 16-Core Processor (32 cores), Linux x86_64, Python 3.12.14 on
2026-12-07 (five runs each at commit `32720d034d94` via `tools/testing/measure_step_cost.py`;
raw runs in [notes/step-coverage-cost.tsv](notes/step-coverage-cost.tsv)): on the demo fixture,
`crapkit step-coverage` median wall time was 0.47 s on a first lend and 0.44 s warm next to
0.42 s for a full `crapkit verify`; on crapkit's own repository (in a scratch clone with
`[crapkit.step_coverage]` added there), `crapkit step-coverage` median wall time was 518.29 s
on a first lend and 546.85 s warm next to 766.30 s for a full `crapkit verify`.
