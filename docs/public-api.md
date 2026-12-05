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

A nonzero exit is not always a failure. `verify` exits 3 and 6 to 9 on a verdict, and
`rescore --gate` exits 3 and 6 on one, and each prints its payload with the verdict
inside. `ratchet report --enforce` exits 1 when the debt policy is breached. Those exits
carrying a payload are answers, not failures. The codes for `verify` and `rescore --gate`
come from the tables that decide them, so a new finding kind needs no change in a
wrapper that calls this function. The MCP server reads every tool result through it.

### `crapkit.payload.Outcome`

A frozen dataclass with five fields:

| Field | Value |
|---|---|
| `kind` | What stdout held, read from stdout alone. One of the four kinds below. |
| `failed` | True for an error object, and for a nonzero exit that is not one of the command's verdict exits carrying its payload. False otherwise. |
| `exit_code` | The exit code the caller handed in. |
| `payload` | The JSON object stdout printed, the whole error document for an `error`; None for `prose` and `nothing`. |
| `error` | The object under the document's `error` key for an `error`; None for every other kind. |

The kinds:

| `kind` | stdout held |
|---|---|
| `payload` | A JSON object whose `error` key is absent or holds no object (`{"error": null}` is a payload). |
| `error` | A JSON object whose `error` key holds an object: the refusal a `--json` command prints ([Errors](agent-json.md#errors)). |
| `prose` | Any other text, a JSON array and text that opens with `{` and does not parse included. |
| `nothing` | Blank text. A command that printed nothing wrote its refusal on stderr. |

Trailing blank lines and CRLF line ends do not change the kind.

## Lane freshness

`crapkit.lane_freshness` answers whether a lane's coverage artifact still describes the
tree. It replaces the three 0.8.x warning shims that 0.9.0 removed from `crapkit.lanes`;
[Upgrading to 0.9.0](upgrading.md#upgrading-to-090) maps each one to its replacement.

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
