# Public names

crapkit is a command first. A small set of Python names is documented here for
library callers, and these are the names crapkit keeps stable. A name on this page
leaves only after one release as a warning shim, and the upgrade notes say what
replaces it.

## Lane freshness

`crapkit.lane_freshness` answers whether a lane's coverage artifact still describes the
tree. It replaces the three 0.8.x warning shims that 0.9.0 removed from `crapkit.lanes`;
[Upgrading to 0.9.0](upgrading.md#upgrading-to-090) maps each one to its replacement.

- `crapkit.lane_freshness.Freshness`: `Freshness(root, lanes, scope_paths)` holds every
  lane's freshness for one command. It reads the stamp file once for all the lanes and
  answers each lane once. Open it as a context,
  `with Freshness(root, lanes, scope_paths) as fresh:`, so the git reads it starts are
  collected when the block ends.
- `Freshness.lines(lane)`: the sentence saying why the lane's line numbers may be stale,
  or `""` when every file under the lane's scopes holds the bytes its run measured.
- `Freshness.line_verdict(lane)`: the same answer as a `LineVerdict` record, for a caller
  that wants a yes or no. `.line_verdict(lane).fresh` is `True` exactly where
  `lines(lane)` is `""`.
- `crapkit.lane_freshness.LineVerdict`: a named tuple of `fresh`, `changed`,
  `git_error`, `state` and `commit`. `fresh` is `True` when every file under the lane's
  scopes holds the measured bytes, `False` when one moved or no stamp vouches for the
  artifact, and `None` only when git could not answer, with git's message in
  `git_error`. `changed` lists the moved paths, sorted and relative to the root, `()`
  when fresh and `None` when no complete list is known. `state` names the answer, and
  `commit` is the stamp commit judged, `""` when no stamp vouches for the artifact.
