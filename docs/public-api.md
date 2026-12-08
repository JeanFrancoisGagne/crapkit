# Public Python API

crapkit is a command-line tool first, and most of its modules are internal. The names on
this page are its public Python API: a small documented set that a wrapper or a script
can import and rely on. A name on this page leaves only after one release as a warning
shim: the release that retires it keeps it working and raises a `DeprecationWarning`
that names its replacement, and the release after that removes it. A name that is not
on this page can change or go in any release.

## Names

### `crapkit.payload.read_outcome`

`read_outcome(argv, stdout, exit_code) -> Outcome` reads what a crapkit command
answered and says whether it failed. `argv` is the command's arguments, the words after
`crapkit`, with each flag spelled in full; `stdout` is the text the command printed on
stdout; `exit_code` is its exit code. It reads nothing else, stderr included.

For a JSON object, `read_outcome` reads the schema 2 stamp (`schema`, `status` and
`exit`) directly from the payload instead of inferring failure from the exit code.
`failed` is true exactly when `status` is `"error"`. Two mismatches are refused as
`kind="error"`, `status="error"`, `failed=True` with a sentence in `error["message"]`:

- A JSON object whose `schema` is not `2` (for example `"schema 1 payload: crapkit before 0.9.0"`).
- A payload whose `exit` differs from the process `exit_code` (naming both numbers).

Prose and blank stdout carry no stamp, so for them the reader keeps the exit-code rule
over the verdict-exit table: `verify` exits 3 and 6 to 9 on a verdict, `rescore --gate`
exits 3 and 6, and `ratchet report --enforce` exits 1. Prose at one of those exits on a
non-`--json` command is an answer, not a failure. The MCP server and the GitHub Action
comment read every command result through this function.

### `crapkit.payload.Outcome`

A frozen dataclass with six fields:

| Field | Value |
|---|---|
| `kind` | One of the four kinds below (`payload`, `error`, `prose` or `nothing`). |
| `failed` | True when `status` is `"error"`, or for prose/nothing on a nonzero exit outside a non-`--json` command's verdict exits. False otherwise. |
| `exit_code` | The exit code the caller handed in. |
| `payload` | The JSON object stdout printed (the whole error document or refused object for `error`); None for `prose` and `nothing`. |
| `error` | The object under the document's `error` key for an error envelope, or a `{"kind": "schema", "message": ...}` dict when the stamp is refused; None for every other kind. |
| `status` | `"ok"`, `"fail"` or `"error"` for a JSON object (`"error"` on a refused stamp); None for `prose` and `nothing`. |

The kinds:

| `kind` | stdout held |
|---|---|
| `payload` | A valid schema 2 JSON object that is not an error envelope (`status` `"ok"`, `"fail"`, or a partial payload with `"error"` and no `error` object). |
| `error` | A schema 2 error envelope (`status: "error"` with an `error` object, [Errors](agent-json.md#errors)), or a JSON object refused for an unsupported `schema`, invalid stamp, or `exit` mismatch. |
| `prose` | Any other text, a JSON array and text that opens with `{` and does not parse included. |
| `nothing` | Blank text. A command that printed nothing wrote its refusal on stderr. |

Trailing blank lines and CRLF line ends do not change the kind.

## Lane freshness

`crapkit.lane_freshness` answers whether a lane's coverage artifact still describes the
tree. It replaces the three 0.8.x warning shims that 0.9.0 removed from `crapkit.lanes`;
[Library callers in 0.9.0](upgrading.md#library-callers-in-090) maps each one to its replacement.

### `crapkit.lane_freshness.Freshness`

`Freshness(root, lanes, scope_paths)` holds every lane's freshness for one command. It
reads the stamp file once for all the lanes and answers each lane once. Open it as a
context, `with Freshness(root, lanes, scope_paths) as fresh:`, so the git reads it
starts are collected when the block ends.

- `Freshness.lines(lane)`: the sentence saying why the lane's line numbers may be stale,
  or `""` when every file under the lane's scopes holds the bytes its run measured.
- `Freshness.line_verdict(lane)`: the same answer as a `LineVerdict` record, for a caller
  that wants a yes or no. `.line_verdict(lane).fresh` is `True` exactly where
  `lines(lane)` is `""`.

### `crapkit.lane_freshness.LineVerdict`

A named tuple of `fresh`, `changed`, `git_error`, `state` and `commit`. `fresh` is `True`
when every file under the lane's scopes holds the measured bytes, `False` when one moved
or no stamp vouches for the artifact, and `None` only when git could not answer, with
git's message in `git_error`. `changed` lists the moved paths, sorted and relative to the
root, `()` when fresh and `None` when no complete list is known. `state` names the
answer, and `commit` is the stamp commit judged, `""` when no stamp vouches for the
artifact.

## Record fields

`crapkit.record_fields` lets an installed Python distribution attach namespaced per-row
values to every function row stored by `crapkit inventory`, `crapkit coverage` and
`crapkit verify`, without modifying core or adding positional columns. Values are stored
beside the run in SQLite and appear as named tail columns in exports
([Portable records](portable-records.md#tail-columns)) and as a `fields` object on
`next-item`, `brief --json`, `brief --batch` and `worklist --json`
([Agent JSON](agent-json.md#item-fields)). Read commands never import extender code.

### `crapkit.record_fields.ENTRY_POINT_GROUP`

The `importlib.metadata` entry-point group name: `"crapkit.record_fields"`. Each entry
point in this group must resolve to a `RecordField` instance.

### `crapkit.record_fields.RecordField`

`RecordField(namespace, name, kind, compute)` is a `NamedTuple` declaring one per-row field:

| Field | Contract |
|---|---|
| `namespace` | Lowercase ASCII identifier matching `[a-z][a-z0-9_]*`. The `crapkit` namespace is reserved. |
| `name` | Lowercase ASCII identifier matching `[a-z][a-z0-9_]*`. Together they form `full_name` (`namespace.name`). |
| `kind` | One of `int`, `float`, `str` or `bool`. Type checks are exact (`bool` is not an `int`; an `int` for a `float` field widens to `float`). |
| `compute` | `compute(row, source)` returning a value of `kind` or `None`. `row` is the `InventoryRow` (for `inventory`) or `ScoredRow` (for `coverage` and `verify`); `source` is the function's source text (`str | None`), read once per file only when at least one field is registered. |

### `crapkit.record_fields.registered`

`registered() -> tuple[RecordField, ...]` discovers and validates all installed entry points
in `ENTRY_POINT_GROUP` once per process, sorted by `namespace.name`.

Failure rules:

- **Invalid entry point or name:** an entry point that fails to import, resolves to something
  other than `RecordField`, uses the reserved `crapkit` namespace, fails `[a-z][a-z0-9_]*`,
  or declares an unsupported `kind` prints one warning on stderr naming the entry point, its
  distribution and the fix, and is skipped. The command's exit code is unchanged.
- **Duplicate `namespace.name`:** two distributions declaring the same `namespace.name` are
  refused before any lane starts with exit 3 (`ConfigError`) and no traceback, naming both
  distributions and the fix (rename one field or uninstall one distribution).
- **Failing `compute` or wrong return type:** if `compute(row, source)` raises or returns a
  value outside `kind` (other than `None`), crapkit stores `null`, prints one stderr warning
  per field per run naming the field and the first failing function, and keeps the command's
  normal exit code.

### Worked adapter

Declare the entry point in `pyproject.toml`:

```toml
[project.entry-points."crapkit.record_fields"]
span_lines = "crapkit_test_fields:span_lines"
```

Export the `RecordField` from `crapkit_test_fields/__init__.py`:

```python
"""In-tree test adapter for the crapkit.record_fields entry-point seam."""
from __future__ import annotations

from crapkit.record_fields import RecordField


def _span_lines(row, _source: str | None) -> int:
    return row.end - row.start + 1


span_lines = RecordField(
    namespace="crapkit_test",
    name="span_lines",
    kind=int,
    compute=_span_lines,
)
```

Install the distribution into the environment running `crapkit` (for example `pip install -e .`).
The next `crapkit coverage` run computes `crapkit_test.span_lines` for every row, exports it
as a tail column, and surfaces `fields: {"crapkit_test.span_lines": ...}` in `brief --json`,
`next-item` and `worklist --json`. Without an installed extender, exports and payloads stay
byte-identical.

## Step packet

`crapkit.step.render_text` turns one step result JSON object into the bounded step packet
text. A harness that wants its own wording can render the step result JSON directly without
calling `render_text`.

### `crapkit.step.render_text`

`render_text(result) -> str` is pure over the step result JSON (`dict`, or a `StepResult`):
it opens no file, starts no process and reads no snapshot store. It returns `""` when
`outcome` is `"silent"`, orders visible changed functions highest CRAP first (omitting
`carried` rows and rows whose `history.status` is `"same"`), stops adding rows before the
UTF-8 text would pass `cap_bytes` (default `2000`), reports how many rows were left out,
prints its own exact UTF-8 byte length, and closes with the four-line recipe.

The step result JSON schema (`crapkit step --json`, [Step result](agent-json.md#step-result))
is part of the same contract:

- Top-level keys (beside the schema 2 envelope `schema`, `status`, `exit`): `event`,
  `session`, `step`, `outcome`, `coverage_source` (`"last_run"` or `"none"`), `store`
  (`null`, `"missing"`, `"needs-migration"` or `"unreadable"`), `cap_bytes` (`2000`), and
  `roots`.
- Each `roots[]` entry holds `root`, `files[]` (`path`, `scope`, `ceiling`, `state`,
  `reason`), and `functions[]` (`path`, `line`, `handle`, `ccn`, `crap`, `cov`,
  `crap_bounds`, `finding`, `mark`, `base_ccn`, `carried_from`, `mark_ambiguity`, `history`).
- `crap_bounds` is `{"low": L, "high": H}` when `crap` is `null` (no coverage for that
  function) and `null` when `crap` comes from the last trusted run. The JSON keeps every
  row; only rendered text is capped.
