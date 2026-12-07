# crapkit next to the CRAP, complexity, coverage and mutation tools evaluators bring

Evaluators arrive with one of these already installed, so this page says what each tool
answers, the one place it is ahead of crapkit, and where the two overlap. crapkit's one
idea is the join: complexity and coverage multiplied into one per-function number,
`ccn^2 x (1 - cov)^3 + ccn`, ranked by churn and held down by a ratchet.

Checked on 2026-10-28. Each row was read that day from the tool's own README, docs or
registry page, and its last cell links the page its "ahead of crapkit" line came from.

| Tool | What it measures | What it gates | Installs |
| --- | --- | --- | --- |
| [crapkit](https://pypi.org/project/crapkit/) | CRAP per function, in each language [Languages](../README.md#languages) lists; coverage from the artifact your own test command writes (coverage.py JSON, istanbul JSON, lcov, Cobertura XML, JaCoCo XML or a Go coverprofile), where code the tests never reach counts as 0% ([Flags](../README.md#flags-why-a-coverage-number-is-missing)) | the functions a change touches, against the merge base ([What the verdict line covers](../README.md#what-the-verdict-line-covers)); staged complexity at commit, and ratchet marks that only fall ([The gate](../README.md#the-gate)) | `pip install crapkit`, `uvx crapkit` or `npx crapkit` ([Install](../README.md#install)); a plugin whose per-edit advisory reaches coding agents ([The Claude Code plugin](../README.md#the-claude-code-plugin)); an optional stdio MCP server ([Subcommands](../README.md#subcommands)) |

## Where the lines sit

A complexity rank alone calls a well-tested dispatcher and an untested one the same
problem; a coverage percent alone hides one untested `ccn 12` function inside a green
overall number. Each factor's tool is right about what it measures, and the risk lives in
the product of the two. crapkit gates that product, and it does not replace coverage.py:
it *reads* the report your own test command already
writes, in the same run.

## CRAP scorers

### Python

| Tool | What it measures | What it gates | Installs | Ahead of crapkit |
| --- | --- | --- | --- | --- |
| [crap4py](https://github.com/gabadi/crap4py) | the same CRAP formula per function, Python only, from an lcov file you pass it (crapkit reads the same lcov file); a port of crap4go and crap4clj, conventional threshold 30 | `--max-crap N` exits non-zero when any function scores above N (functions with no coverage data never trip it) | `uvx crap4py`, or `uv tool install crap4py` | runs on Python 3.10, where crapkit needs 3.11 ([PyPI](https://pypi.org/project/crap4py/)) |
| [crap4py (the crap4java port)](https://github.com/vabhzw17eg2qu4m9-bit/crap4py) | a second crap4py: CRAP per function from the standard library's `ast` and a coverage.py JSON report | `--threshold N` (default 8.0) exits 2 when the worst score is above N; `--changed` judges only git-changed files; separate gates for cognitive complexity, duplicated lines and mutation score | its README gives `pip install crap4py`, but PyPI's `crap4py` is the row above | zero runtime dependencies, where crapkit installs lizard, pygments and pathspec beside itself ([README](https://github.com/vabhzw17eg2qu4m9-bit/crap4py#readme)) |
| [pytest-crap](https://github.com/ChristianMurphy/pytest-crap) | CRAP per function from pytest-cov's line coverage, in tables by function, file and folder at the end of the run | nothing: `--crap-threshold` (default 30) marks functions at or above it as high-risk in the tables | `pip install pytest-crap`; `pytest --crap` turns it on | runs inside the pytest session you already have, so one flag adds the scores to the same run ([README](https://github.com/ChristianMurphy/pytest-crap#readme)) |
| [riskratchet](https://github.com/KayhanB21/riskratchet) | a 0 to 100 risk score per function from six weighted parts (coverage gap, complexity, branch gap, churn, public surface, sprawl), with CRAP beside it; Python, and TypeScript with an extra | `check` exits 1 on a regression against its `.riskratchet.json` baseline; `check --fail-above N` gates an absolute score with no baseline | `pip install riskratchet`, or `uvx riskratchet`; `riskratchet[typescript]` adds TypeScript | its score weighs a function's public surface and sprawl, which CRAP leaves out ([README](https://github.com/KayhanB21/riskratchet#readme)) |

### TypeScript and JavaScript

| Tool | What it measures | What it gates | Installs | Ahead of crapkit |
| --- | --- | --- | --- | --- |
| [fallow](https://github.com/fallow-rs/fallow) | TypeScript and JavaScript: `fallow health` gives cyclomatic and cognitive complexity and CRAP per function, from an Istanbul or raw V8 coverage file, or estimated from the module graph without one; also dead code, duplication and circular dependencies | `fallow health` exits 1 on a finding whose rule is `error` (`--max-crap` defaults to 30.0); `fallow audit` fails only on findings a change introduces | `npx fallow`, or `npm install --save-dev fallow` | reads raw V8 coverage (`NODE_V8_COVERAGE`) with no conversion step ([fallow health](https://fallow.tools/docs/cli/health/)) |
| [crap-typescript](https://github.com/fabian-barney/crap-typescript) | CRAP per TypeScript function, with coverage the lower of Istanbul statement and branch coverage; reuses `coverage/coverage-final.json` or runs Vitest or Jest | `--threshold N` (default 6.0) exits 2 when a score is above it; `--changed` judges changed files under `src/` | `npm install --save-dev @barney-media/crap-typescript`, plus a Vitest or Jest adapter package | needs no Python: an npm package with its own Vitest and Jest adapters, where crapkit's npm package needs uv on PATH ([README](https://github.com/fabian-barney/crap-typescript#readme)) |
| [crap-score](https://github.com/ahilke/js-crap-score) | CRAP per JavaScript and TypeScript function from an istanbul JSON report's statement coverage | nothing: its README gives 30 as a common guideline | `npx crap <coverage file>`, or `crap-score` as a Jest reporter | a Node API, `getCrapReport`, hands the scores to a JavaScript script, beside an HTML and a JSON report ([README](https://github.com/ahilke/js-crap-score#readme)) |
| [crap4ts](https://github.com/sebassdc/crap4ts) | CRAP per `.ts` function from Istanbul statement coverage; deletes stale coverage and runs Vitest or Jest itself | `--fail-on-crap N`, `--fail-on-complexity N` and `--fail-on-coverage-below N` exit 1 on a breach | `npm install -g @sebassdc/crap4ts`, then `crap4ts` | a coverage floor per function (`--fail-on-coverage-below`) beside the CRAP limit ([README](https://github.com/sebassdc/crap4ts#readme)) |

### Java, Go, C# and Rust

| Tool | What it measures | What it gates | Installs | Ahead of crapkit |
| --- | --- | --- | --- | --- |
| [crap4j](http://www.crap4j.org/) | the original CRAP metric, for Java: cyclomatic complexity and basis path coverage per method, from the JUnit tests it runs | nothing: a report, with 30 as the threshold for a crappy method | an Eclipse plugin or an Ant task; the current release is 1.1.6 | measures basis path coverage, where crapkit reads branch coverage ([FAQ](http://www.crap4j.org/faq.html)) |
| [crap4java](https://github.com/unclebob/crap4java) | CRAP per Java method from JaCoCo's instruction counters; deletes stale coverage and runs the JaCoCo goals through Maven | exits 2 when a score is above 8.0; `--changed` judges changed files under `src/` | build the jar with `mvn -DskipTests package`, then `java -jar` it from the project root | one command with no config file: it finds `src/`, runs JaCoCo through Maven and scores ([README](https://github.com/unclebob/crap4java#readme)) |
| [crap4go](https://github.com/unclebob/crap4go) | CRAP per Go function from a `go test -coverprofile` run it starts itself | nothing: risk bands only, with 30 and up as high | `go run github.com/unclebob/crap4go/cmd/crap4go@latest` | runs through `go run`, so a Go repo installs nothing beside Go ([README](https://github.com/unclebob/crap4go#readme)) |
| [go-crap](https://github.com/padiazg/go-crap) | CRAP per Go function: complexity from an AST walk adapted from gocyclo, coverage from `go test -cover` or a profile you pass | `--fail-above` exits 1 when a function is over `--threshold` (default 30); `--fail-regression` exits 1 on a rise against a baseline report | an install script, Homebrew, Docker, or `go build` | a function whose gremlins mutants survive is rescored as if its coverage were 0% (`--mutation-report`) ([README](https://github.com/padiazg/go-crap#readme)) |
| [crap4dotnet](https://github.com/7Factor/crap4dotnet) | CRAP per C# method: cyclomatic complexity from Roslyn's syntax tree, coverage from Cobertura XML | `analyze --threshold N` (default 30) exits 1 when a method is above it | `dotnet tool install -g Crap4DotNet` | parses C# with Roslyn, joins Cobertura XML coverage, and `diff` classifies each method between two reports as added, removed, new_crappy, fixed, regressed or improved ([README](https://github.com/7Factor/crap4dotnet#readme)) |
| [crap4csharp](https://github.com/microsoft/crap4csharp) | CRAP per C# member from Coverlet's Cobertura output; finds the test project and runs its coverage itself | exits 2 when a score is above 8.0; `--changed` judges changed files under `src/` | build it with `dotnet build -c Release`, run it with `dotnet run --project src/Crap4CSharp -c Release` | joins Coverlet Cobertura coverage for C#, and credits coverage of async methods, iterators, lambdas and local functions back to the source method ([README](https://github.com/microsoft/crap4csharp#readme)) |
| [cargo-crap](https://github.com/minikin/cargo-crap) | CRAP per Rust function: complexity from `syn`, coverage from the LCOV file `cargo-llvm-cov` or `cargo tarpaulin` writes | `--fail-above` or `--fail-regression` exits 1; on a pull request its Action scores the base commit, comments the delta and fails when a score rose | `cargo binstall cargo-crap`, `cargo install cargo-crap --locked`, the AUR, or the `minikin/cargo-crap@v1` Action | parses Rust with `syn`, where crapkit reads Rust with its own reader ([README](https://github.com/minikin/cargo-crap#readme)) |

### Several languages at once

| Tool | What it measures | What it gates | Installs | Ahead of crapkit |
| --- | --- | --- | --- | --- |
| [crapper](https://github.com/unclebob/crapper) | CRAP per function for Clojure, Java, Go, TypeScript, Rust and Python; runs each language's coverage tool, or reads the reports already on disk | `--changed` scores git additions and edits (crapkit: [`crapkit verify`](../README.md#what-the-verdict-line-covers) judges only the functions a change touches); `--threshold 30` exits 2 when the worst score is higher (crapkit: [`crapkit score --fail-above N`](../README.md#subcommands) exits 6); `--use-existing-coverage` reads reports already on disk (crapkit: [`crapkit score --coverage FILE`](../README.md#subcommands)) | clone it and run `./crapper`; the first run makes its `.venv` | reads Clojure, which crapkit does not, and writes `.metrics/crap.edn` on every successful run ([README](https://github.com/unclebob/crapper#readme)) |
| [claude-crap](https://github.com/ahernandez-developer/claude-crap) | a Claude Code plugin: CRAP, a technical debt ratio and A to E ratings, from tree-sitter complexity for TypeScript, JavaScript, Python, Java and C# and SARIF findings from scanners such as ESLint, Bandit and Semgrep | its Stop hook keeps a task from closing in `strict` mode (exit 2); `warn`, the default, shows the verdict and lets the task close | `npx claude-crap install`, or its own Claude Code marketplace | a PreToolUse hook blocks an edit before it lands (secrets, destructive Bash, path traversal), where crapkit's advisory runs after the edit ([README](https://github.com/ahernandez-developer/claude-crap#readme)) |

### Where crapkit overlaps the CRAP scorers

Every tool above computes crap4j's formula, so for one function with one complexity and
one coverage number they agree. They differ in where the coverage comes from, what a
function with no coverage data scores, what fails, and which languages they read.

crap4py is the closest neighbour by name and formula: Python only, an lcov file in, a
table out, and an optional `--max-crap` gate. crapkit reads the languages
[configuration.md lists](configuration.md#scope) through lizard, runs your own test command as a lane and joins its artifact in the same run, ranks
the result by churn, and holds it with a ratchet and the [gate surfaces](../README.md#the-gate). The other visible
difference is the default: crap4py quotes the conventional 30, and crapkit's `target`, the
CRAP ceiling, is 6. An untested `ccn 5` scores 30 and passes a ceiling of 30; a ceiling of
6 also caps ccn at 6, because coverage can at best bring CRAP down to ccn. Set
`target = 30` if you want the crap4j number; the ratchet makes that unnecessary for
adoption, since seeded debt is never a finding until it rises.

Coverage. crap4py, crap-score, cargo-crap, riskratchet and fallow read a coverage file you
already wrote, and fallow estimates one when there is none. crap-typescript, go-crap,
crap4dotnet, crapper and the second crap4py either read one or run the tests. pytest-crap,
crap4ts, crap4java, crap4go and crap4csharp run the suite themselves. crapkit's lane runs
your own test command and refuses an artifact an earlier run left behind.

No coverage data. crap4py, the second crap4py, crap4java and crap4csharp print N/A for
such a function, and crap4py's gate never fires on one. crapkit counts code the tests
never reach as 0% covered, so it scores as untested.

What fails. Most fail when one function passes a number: crap-typescript at 6.0 by
default, crap4java and crap4csharp at a fixed 8.0, the second crap4py at 8.0 by default,
crap4dotnet at 30, go-crap at 30 once `--fail-above` is set, and crap4py and crap4ts at
the N you pass. pytest-crap, crap-score and crap4go fail nothing. riskratchet, cargo-crap
and go-crap also fail on a score that rose against a saved baseline, the nearest any of
them comes to crapkit's ratchet. crapkit marks each function's debt at its seeded score,
fails a mark that rises, and carries a mark along when git renames its file; crapper's
README says a rename or move is a new entry there.

Agents. claude-crap is a Claude Code plugin whose PreToolUse hook can block an edit before
it lands and whose Stop hook can hold a task open. fallow's `fallow agent install` registers
its MCP server with the agents it finds, crap4ts installs an agent skill and crap4go ships
one. crapkit's advisory runs after each edit, its commit hook and `verify` are where it
blocks, and its MCP server answers any client.

Languages. crapkit reads every language [Languages](../README.md#languages) lists. crapper
reads six, claude-crap's complexity reader five and riskratchet two; every other scorer
here reads one language or one family. Clojure (crapper) is a language crapkit does not
read.

## Complexity tools

| Tool | What it measures | What it gates | Installs | Ahead of crapkit |
| --- | --- | --- | --- | --- |
| [radon](https://radon.readthedocs.io/) | cyclomatic complexity per function, method or class; maintainability index and raw metrics per file; Halstead per file, or per function with `-f` | nothing by itself | `pip install radon` | reads Jupyter notebooks (`--include-ipynb`), and reports maintainability index and Halstead metrics ([command line](https://radon.readthedocs.io/en/latest/commandline.html)) |
| [xenon](https://github.com/rubik/xenon) | radon's complexity ranks | CI fails past a chosen rank | `pip install xenon` | limits on the average complexity of the whole codebase (`--max-average`) and of each module (`--max-modules`), where crapkit judges each function ([README](https://github.com/rubik/xenon#readme)) |
| [wily](https://wily.readthedocs.io/) | complexity and maintainability across git history | `wily rank --threshold N` exits non-zero when the ranked metric's total (maintainability index by default) is below N; otherwise it reports trends | `pip install wily`, or conda | builds an index over every commit of a branch and graphs a metric across it (`wily graph`) ([docs](https://wily.readthedocs.io/en/latest/)) |

### Where crapkit overlaps the complexity tools

xenon is the closest neighbour in spirit, a threshold that fails CI. The differences are
the coverage term, the churn ranking, the ratchet (existing debt is marked and may only
shrink, so adoption never starts with a wall of red), and the agent surfaces: a
pre-commit hook, a GitHub Action that comments the verdict on the pull request, a
per-edit advisory in Claude Code, Cursor, GitHub Copilot CLI and VS Code (and the Claude
Agent SDK when it loads the plugin), and an MCP server any client can read.

radon and wily read the same Python tree crapkit reads, and crapkit's `ccn` is checked
against radon's on every push ([Checked against them](#checked-against-them)).

## Coverage gates

| Tool | What it measures | What it gates | Installs | Ahead of crapkit |
| --- | --- | --- | --- | --- |
| [coverage.py / pytest-cov](https://coverage.readthedocs.io/) | which lines and branches the suite executed | a total-percent floor (`--fail-under`) | `python3 -m pip install coverage`; `pip install pytest-cov` | it is the measurement crapkit reads: line and branch data, which test ran each line, and text, HTML, XML, LCOV and JSON reports ([docs](https://coverage.readthedocs.io/en/latest/)) |
| [diff-cover](https://github.com/Bachmann1234/diff_cover) | the percent of new or changed lines the tests cover, against `origin/main` by default (`--compare-branch` moves it), from Cobertura, Clover or JaCoCo XML, or LCov | `--fail-under N` exits non-zero below N | `pip install diff-cover` | reads any language's Cobertura, Clover, JaCoCo or LCov report, and `diff-quality` runs linters such as flake8, pylint and ruff on the same diff ([README](https://github.com/Bachmann1234/diff_cover#readme)) |
| [Codecov](https://about.codecov.io/) | hosted coverage: the project's total, and the patch coverage of the lines a pull request changes, from XML, JSON and TXT reports (Cobertura, JaCoCo, LCOV, Go and more) | the `codecov/project` and `codecov/patch` status checks fail below a target, or on a drop past a threshold | the Codecov CLI or the `codecov/codecov-action` GitHub Action, with a repository token | a hosted dashboard of project coverage and a coverage comment on each pull request ([quick start](https://docs.codecov.com/docs/quick-start)) |

### Where crapkit overlaps the coverage gates

coverage.py measures and crapkit reads: crapkit does not replace it. diff-cover and
Codecov's patch check judge the changed lines' coverage as one percent; crapkit judges
each changed function, so one untested `ccn 12` function fails while the diff's percent
stays green, and a well-tested dispatcher passes. `verify` can also cap the changed
lines that never ran ([configuration](configuration.md#crapkit)), so a team that wants
both gets both from one command.

## Platforms

| Tool | What it measures | What it gates | Installs | Ahead of crapkit |
| --- | --- | --- | --- | --- |
| [SonarQube](https://www.sonarsource.com/products/sonarqube/) | a multi-language platform: static analysis, duplication, coverage ingestion, quality gates | a quality gate on new code; the default asks for no new issues, reviewed security hotspots, 80% coverage and at most 3% duplication | SonarQube Server, self-hosted, or SonarQube Cloud, plus a scanner | 40+ languages, with bugs, vulnerabilities, security hotspots and secrets in the same report ([what SonarQube is](https://docs.sonarsource.com/what-is-sonarqube)) |
| [CodeScene](https://codescene.com/) | Code Health, a 1 to 10 score from 25+ factors such as Brain Method, Nested Complexity and Low Cohesion, ranked by hotspots | pull request gates that block a merge dropping Code Health below 9.5, and test-coverage thresholds per pull request | the CodeScene service, with a CLI for pipelines and an IDE extension | ranks debt by how the team works with the code, not only by how it looks ([Code Health](https://codescene.com/product/code-health)) |
| [qlty](https://github.com/qltysh/qlty) | lint, formatting, security, complexity, duplication and diff coverage, through 70+ static analysis tools for 40+ languages | `qlty check` findings in Git hooks before commit and push, and pull request statuses | the installer script from qlty.sh, or a Docker image | one CLI drives 70+ linters and analyzers across 40+ languages ([README](https://github.com/qltysh/qlty#readme)) |

### Where crapkit overlaps the platforms

SonarQube sits on the other side of a different line: a platform with a server,
projects, users and dashboards. If your organization runs one, crapkit does not replace
it: crapkit is one gate that runs in the repo, with nothing to host. CodeScene and qlty
sit on that side too. SonarQube's and CodeScene's gates hold code health and coverage as
separate conditions; crapkit's one condition is each function's CRAP, which needs both.

## Mutation tools

| Tool | What it measures | What it gates | Installs | Ahead of crapkit |
| --- | --- | --- | --- | --- |
| [mutmut](https://github.com/boxed/mutmut) | which mutants of Python code the test suite kills | nothing documented; `mutmut export-cicd-stats` writes the counts for CI | `pip install mutmut`, then `mutmut run`; on Windows, inside WSL | a run stops and restarts where it left off, and `mutmut browse` shows each survivor and retests it ([README](https://github.com/boxed/mutmut#readme)) |
| [Stryker](https://stryker-mutator.io/) | the share of mutants the tests kill: StrykerJS for JavaScript and TypeScript, Stryker.NET for C#, Stryker4s for Scala | `thresholds.break` exits 1 when the mutation score is below it (off by default) | `npm init stryker@latest`, then `npx stryker run` | `coverageAnalysis: "perTest"` runs only the tests that cover each mutant, and `--incremental` reuses the last run's results ([configuration](https://stryker-mutator.io/docs/stryker-js/configuration/)) |
| [PIT](https://pitest.org/) | mutation coverage of JVM code, with line coverage beside it | `mutationThreshold` and `coverageThreshold` fail the build below a percent | the `org.pitest:pitest-maven` plugin, Ant, or the command line | a mutation-score threshold that fails the build, and `withHistory` to speed up a repeated run ([Maven quick start](https://pitest.org/quickstart/maven/)) |

### Where crapkit overlaps the mutation tools

Coverage says a line ran; a mutant says whether a test noticed when it changed. crapkit's
[`mutate`](commands.md#mutate) is diff-scoped and small: it flips comparisons,
boundaries, boolean connectives and boolean literals on changed lines, runs
`mutation_command` once per mutant and lists the survivors. mutmut, Stryker and PIT are
full mutation tools for their languages, with runs that resume or reuse earlier results.
Run them beside crapkit: CRAP finds the functions with too little coverage for their
complexity, and a mutation run finds covered lines no test checks.

## Checked against them

crapkit's own numbers are checked against several of these tools on every push: its
`ccn` against radon's and mccabe's, its cognitive column against complexipy's, and its
coverage join against coverage.py's own line and branch data. Where crapkit reads a
construct differently on purpose, such as a Rust `match` gated per arm, a rulings row
says so and cites the line of the docs that states it. The
[accuracy suite](accuracy.md) lists every calculation, every check and every ruling.

## Using them together

Nothing here conflicts. radon and wily read the same tree crapkit reads; pytest-cov's
artifact is crapkit's input; a repo behind SonarQube can still ratchet its function-level
debt locally. A lane's istanbul `coverage-final.json` is the file `fallow health --coverage`
and `npx crap` read, so one test run can feed them too. The one integration worth naming:
crapkit's lane runs your exact test command, so whatever coverage configuration those
tools taught you to write keeps working unchanged.
