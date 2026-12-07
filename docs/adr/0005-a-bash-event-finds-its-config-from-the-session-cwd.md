---
status: accepted
---

# A Bash event finds its config from the session cwd only

Before 0.9.0 the Claude Code plugin registered only `Edit|Write` and left `Bash` opt-in in user settings. Every Bash call ran `git rev-parse --show-toplevel` and `git status` even in repositories with no `crapkit.toml`, and judged `*.py` files only so the fallback stayed cheap.

In 0.9.0 the plugin widens its single PostToolUse handler from `Edit|Write` to `Edit|Write|Bash`, and both a Bash event and pathless `crapkit step` use one working-tree walk in `crapkit.step`:

1. Walk up from the session's `cwd` with `rootfind.find_root(cwd)`, stopping at the first `crapkit.toml` or at any `.git` entry (file or directory), the rule ADR 0002 already sets for commands.
2. When no `crapkit.toml` sits at or above `cwd`, exit 0 silently after those `stat` calls, with zero git spawns and no analysis imports.
3. When a `crapkit.toml` is found, run `git status --porcelain -z -uall` once, keep changed non-deleted files in every language `universe.LANGUAGE_EXTENSIONS` scores, judge each file under its own nearest config (`find_root(file.parent)`), sorted, at most 25 files, and name the count of any omitted files. A shell event keeps only files written within 12 seconds whose bytes this session has not already judged (`.crapkit/steps/`); pathless `crapkit step` is a turn event and judges every dirty scored file up to the 25-file cap.
4. Protocol 1 and protocol 2 share this cwd-only rule, so hand-registered protocol-1 Bash hooks follow the same walk and judge every scored language too.

ADR 0002 stands for every CLI command; pathless `crapkit step` adopts the same upward-from-`cwd` rule.

Alternatives we did not take:

- Walking up from each changed file before deciding whether the repository is measured. Learning which files changed requires spawning `git status` in every repository on the machine, including unmeasured repositories, which breaks the zero-git-spawn requirement for shipping `Bash` in the plugin.
- Searching below the repository top for nested `crapkit.toml` files without git. A filesystem walk descends `node_modules`, build output and large monorepos on every shell call and destroys the per-call latency budget.

Consequence and limit: a repository whose only `crapkit.toml` files sit below the session's `cwd` (for example, `web/crapkit.toml` when the session stands at the git top) receives no Bash advisory, including from a hand-registered protocol-1 hook. `Edit` and `Write` events still reach those nested configurations because they walk up from the edited file's own path. Standing inside `web/` (or adding a root `crapkit.toml`) brings Bash events in range.
