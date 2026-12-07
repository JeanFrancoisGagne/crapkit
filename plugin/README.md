# crapkit plugin

The crapkit plugin ships three skills (`crapkit`, `crapkit-recover`, `crapkit-onboard`), the
read-side MCP server (`crapkit mcp`), the advisory `PostToolUse` hook on `Edit`, `Write` and
`Bash` that hands the bounded step packet to the model as context on exit 0 whenever an edit
or shell write pushes a function over its ceiling, a synchronous `SessionStart` hook that
delivers a short session notice (within 600 bytes) before the first edit, and a synchronous
`Stop` hook that runs the gate over the dirty tree and blocks a Claude Code stop at most once
per session when `rescore --gate` would refuse it.

## Install

Install through the Claude Code marketplace once per user (requires the `crapkit` console
script on `PATH` at the same release as the plugin):

```sh
claude plugin marketplace add JeanFrancoisGagne/crapkit --sparse .claude-plugin plugin
claude plugin install crapkit@crapkit
```

After upgrading the `crapkit` CLI, refresh the marketplace and update the installed plugin,
then restart running Claude Code sessions:

```sh
claude plugin marketplace update crapkit
claude plugin update crapkit@crapkit --scope user
crapkit doctor --plugin-root
```

## Hooks

`hooks/hooks.json` registers shell-form handlers for Claude Code, Cursor, GitHub Copilot CLI and
VS Code, while `.codex-plugin/plugin.json` registers Codex's own `PostToolUse` handlers inline so
Codex loads `crapkit codex-hook` instead of `hooks/hooks.json`. In `hooks/hooks.json`, `PostToolUse`
is async so no edit waits on it; `SessionStart` and `Stop` are synchronous so the notice lands
before the first edit and `Stop` can block once. Every handler carries a 20-second timeout.

| Event | Matcher | Command | Timeout | Mode |
|---|---|---|---|---|
| `PostToolUse` | `Edit\|Write\|Bash` | `crapkit claude-hook --protocol 2` | 20 s | async |
| `SessionStart` |  | `crapkit claude-hook --protocol 2` | 20 s | sync |
| `Stop` |  | `crapkit claude-hook --protocol 2` | 20 s | sync |
| `PostToolUse` | `apply_patch` | `crapkit codex-hook` | 20 s | sync |
| `PostToolUse` | `Bash` | `crapkit codex-hook` | 20 s | sync |

One `PostToolUse` handler covers `Edit`, `Write` and `Bash` in `hooks/hooks.json`: keeping a single
handler avoids doubling spawns in VS Code, which drops matchers and runs every plugin hook on every
tool call. In Codex, `.codex-plugin/plugin.json` registers `crapkit codex-hook` on `apply_patch`
(edits and added files) and `Bash` (shell calls), returning the bounded step packet in
`hookSpecificOutput.additionalContext` on exit 0. On a `Bash` event, both adapters walk up from the
session directory for `crapkit.toml` (ADR 0005) and start no git process when none sits at or above
it. Protocol 2 in `claude-hook` delivers the bounded step packet on exit 0 as JSON
(`additionalContext` and `hookSpecificOutput.additionalContext`), and exits 0 with empty stdout
when silent. Protocol 1 remains accepted for one minor release for hand-registered hooks.

On Claude Code's `SessionStart`, protocol 2 delivers the short session notice (within 600 bytes,
read from `crapkit.toml` alone with no store open or git spawn) as
`hookSpecificOutput.additionalContext` (`hookEventName`: `"SessionStart"`), appending the
version-skew line when `$CLAUDE_PLUGIN_ROOT/.claude-plugin/plugin.json` disagrees with the
`crapkit` on `PATH`. Set `session_notice = false` under `[crapkit]` to turn it off. Importing
harnesses' start payloads (`sessionStart` in Cursor, and VS Code's and Copilot CLI's start
payloads) exit 0 with empty stdout.

On Claude Code's `Stop`, protocol 2 checks the dirty claimed files from `git status` (sorted,
capped at 25) through `gate.judge` the way `rescore --gate` does (read-only store overlay or
ccn-only bound, with no test suite or coverage run). On a refusal it exits 0 with
`{"decision": "block", "reason": "<step packet>"}` at most once per session and records the
block in `.crapkit/steps/<session_id>.json`. A second `Stop`, `stop_hook_active: true`,
`stop_check = false` under `[crapkit]`, protocol 1, and every importing harness's stop payload
(Cursor's `stop`, VS Code's and Copilot CLI's `Stop`) exit 0 with empty stdout.

## Checking an install with `crapkit doctor --plugin-root`

Run `crapkit doctor --plugin-root` (or pass a specific plugin directory) to verify the installed
plugin against the `crapkit` executable on `PATH`:

- Compares the plugin manifest version against the spawned CLI version and prints the update or
  upgrade commands when they drift.
- Checks every `--protocol` in `hooks/hooks.json`: accepts protocols 1 and 2, notes protocol-1
  entries as kept for one minor release, and flags a protocol the installed CLI does not answer
  (such as a 0.9.0 protocol-2 plugin over a 0.8.x CLI).
- Checks Claude settings files (`settings.json` and `settings.local.json`) for hand-registered
  `crapkit claude-hook` entries whose matcher overlaps a matcher this plugin already registers,
  so one edit does not run the hook twice.

## Host hook files

For harnesses that do not load Claude Code plugins directly, `plugin/` (and the installed wheel
under `crapkit/_plugin/`) also ships standalone hook files:

| Host | File | Copy to | Event | Command |
|---|---|---|---|---|
| Cursor | `plugin/cursor/hooks.json` | `.cursor/hooks.json` | `postToolUse` | `crapkit claude-hook --protocol 2` |

## Host adapters

| Harness | File | Event | Command | Delivery |
|---|---|---|---|---|
| pi (oh-my-pi) | `pi/crapkit.ts` | `turn_end` (held in `context` up to 20 s) | `crapkit step --json --session ID` | Steer message (`deliverAs: "steer"`), dropped if the next model call already started |
