# The Action's comment, rendered from recorded payloads

The three payloads and the changed-file list recorded from a real 0.9.0 run on
the policy repo, then handed to `tools/action/comment.py`. `tests/unit/test_action_contract.py`
renders them and pins README's "What the comment looks like" fence to that render
byte for byte.

## What the recorded run holds

The baseline commit (`main`, run 1) scores `app/calc.py` (`normalize_tag()`,
ratchet-marked `legacy_router()`) and `app/tiers.py` (`score_tier()`, 100%
covered, CRAP 5.0) under `target = 6` and `diff_uncovered_max = 3`. The pull
request branch makes two commits on top of it:

1. Adds `parse_rule()` (ccn 7, 75% covered) and seeds its ratchet mark with
   `crapkit ratchet seed --reason "split rule parser in #42"`, writing
   `crapkit-ratchet.tsv` and `crapkit-reasons.tsv`.
2. Adds untested `route()` (ccn 8, 0% covered, CRAP 72.0), adds a
   `# pragma: no cover` comment in `normalize_tag()`, adds an `omit` entry in
   `pyproject.toml`, and removes the tests covering untouched `score_tier()` so
   it crosses ceiling 6.

## What each payload holds

- `coverage.json`: `crapkit coverage --json` on the pull request tip (5
  functions in 3 files, 4 over ceiling 6, CRAP load 119.77, grade F; run 3,
  with `"db"` normalized to `/home/runner/work/policy/policy/.crapkit/crap.sqlite`).
- `verify.json`: `crapkit verify --json --base main` (exit 6, run 2 against
  baseline 1). Its `findings` list holds one `gate_violation` (`route`), one
  `crossing` (`score_tier`, `tests_dropped: 1`), 18 `diff_uncovered` lines, two
  `suppression` items (one `# pragma: no cover` comment, one `pyproject.toml`
  `omit` setting), one `added_mark` (`parse_rule` with its reason), and three
  `changed_function` items, with `counts` beside them and none of 0.8.1's
  per-kind lists.
- `worklist.json`: `crapkit worklist --json` on run 3, carrying `cov` and
  `crap` for `route` (0%, 72.0), `parse_rule` (75%, 7.765625, marked on this
  branch), `legacy_router` (100%, 8.0, accepted debt), and `score_tier`.
- `changed.txt`: `git diff --name-only main...HEAD` (the five files the branch
  changed).

The render needs crapkit installed (`pip install -e .` in this checkout):
`comment.py` reads each payload through `crapkit.payload.read_outcome` with the exit
code its step recorded, so each file goes in with its exit code. Regenerate the fence
with:

    python tools/action/comment.py --coverage tests/fixtures/action_comment/coverage.json \
      --coverage-exit 0 --verify tests/fixtures/action_comment/verify.json --verify-exit 6 \
      --worklist tests/fixtures/action_comment/worklist.json --worklist-exit 0 \
      --changed tests/fixtures/action_comment/changed.txt --top 5 --out /tmp/comment.md
