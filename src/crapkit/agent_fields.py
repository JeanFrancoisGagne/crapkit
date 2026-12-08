"""Every field of every agent JSON payload, each declared once.

A payload is the object one command prints on stdout: a `--json` command's,
`next-item`'s, and the error object any `--json` command prints when it dies.
PAYLOADS holds each one as the JSON schema properties of that object: every key,
its JSON types (`null` among them only where it may be null) and one line saying
what it means. The MCP tools serve these objects as their outputSchema, so a
tool and the command it runs describe a field one way. FIELDS lists the same
declarations one row per field: dots into objects, `[]` into the items of an
array, `*` for any key of a map.

JSON schema 2 stamps every payload with `schema` (2), `status` (`ok`, `fail` or
`error`) and `exit` (the process exit code), and puts error details under
`error` (`kind`, `message`, optional `unread_files`) when a command raises.
ADDED names each field added since 0.8.0; CHANGED_IN_2 registers each change of
meaning in schema 2 with its docs/upgrading.md explanation.
"""
from __future__ import annotations

from typing import Iterator, NamedTuple

from .score import CRITERIA as _CRITERIA, FLAGS as _FLAGS

# The MCP tool that returns each payload, for the payloads a tool returns.
MCP_TOOLS = {"worklist --json": "list_worklist", "next-item": "get_next_item",
             "brief --json": "get_function_brief", "ratchet report --json": "get_ratchet_report",
             "rescore --gate --json": "check_gate", "doctor --json": "check_config",
             "runs --json": "list_runs", "trend --json": "get_trend",
             "explain --json": "get_function_history", "coupling --json": "list_coupled_files",
             "duplication --json": "list_duplicate_functions", "claims --json": "list_claims"}


_EMPTY_SCOPES = ("each declared scope that claims no file, or whose every file no reader could "
                 "read, and how many files it claims (0 when it claims none); a scope whose "
                 "readable files hold no function is not listed")
_UNREADABLE_NAMES = ("tracked or staged files no scope takes whose names git gives in bytes that "
                     "are not UTF-8, left out of the run, each such byte spelled \\xNN; [] when "
                     "every name is UTF-8")


_DIRTY_RUN = ("true when the run measured a scored file in other bytes than its commit holds: an "
              "uncommitted edit, or a new file staged but not committed; commit stays HEAD's sha. "
              "verify, ratchet seed and ratchet prune pass such a run over unless --baseline ID "
              "names it; false on every run a crapkit older than 0.9.0 wrote")


class AgentField(NamedTuple):
    payload: str
    key: str
    types: tuple[str, ...]
    description: str

    @property
    def nullable(self) -> bool:
        return "null" in self.types

    def schema(self) -> dict:
        """The JSON schema fragment a payload declares for it."""
        kind = self.types[0] if len(self.types) == 1 else self.types
        return {"type": kind, "description": self.description}


_SHALLOW = ("true when this checkout is a shallow clone: {counts} count only the commits the "
            "clone holds; set fetch-depth: 0 on the checkout or run git fetch --unshallow for "
            "the real counts")
_UNMEASURED = ("true when no measurement stands behind cov: flag no-lane (no lane covers the "
               "scope), cc-only (the scope asks for no coverage), or a scope whose lane failed "
               "or --lane left out. cov and est_uncovered_paths are then null")
_UNREAD = ("changed files no reader could read, so none of their functions was judged; any "
           "entry fails the gate (exit 6, or for a file whose name is not UTF-8 the exit-3 "
           "refusal, which check_gate answers as this verdict)")
_UNREAD_PATH = "repo-relative path of the file, each byte that is not UTF-8 spelled \\xNN"
_UNREAD_REASON = "the reader's refusal, naming the line and what to change"
_SCORED_CHANGES = ("how many files the run scored hold other content now than the run "
                   "recorded, deleted files included; 0 means the numbers describe the files on "
                   "disk; null when crapkit cannot compare: the run recorded no content (crapkit "
                   "0.8.0 or older wrote it) or git failed reading the tree; treat null like any "
                   "count above 0 and run commands.refresh")
_REFRESH = ("crapkit coverage --reuse-unchanged: the cheapest run that brings scored_changes to 0 "
            "and clears stale")
_UNREAD_DIRTY = "true when the file has uncommitted edits or is untracked"
_REFUSED_NAMES = ("every file the command refused because its name is not UTF-8 (exit 3), "
                  "where the message names the first and counts the rest")
# The object any --json command prints on stdout when it dies before its own payload.
ERROR_OBJECT = "--json error object"
# `crapkit --version --json`: the build a crapkit runs from.
VERSION = "--version --json"


def _unread_fields(payload: str, key: str, dirty: str,
                   listed: str = _UNREAD) -> tuple[AgentField, ...]:
    return (AgentField(payload, key, ("array",), listed),
            AgentField(payload, f"{key}[].path", ("string",), _UNREAD_PATH),
            AgentField(payload, f"{key}[].reason", ("string",), _UNREAD_REASON),
            AgentField(payload, f"{key}[].dirty", ("boolean",), dirty))


_AMBIGUITY = ("why no mark carried to this function: a mark left its file under its bare name, "
              "and twins, several such marks or several unmarked functions of that name keep the "
              "carry from saying which function it belongs to; the sentence names every candidate "
              "key and the ratchet move --function command that ends it; null when no mark of its "
              "name left the file")
# A carried item's own fields, in the order verify and rescore --gate print them.
CARRIED_FIELDS = ("path", "long_name", "key_name", "carried_from", "mark")
_CARRIED_DESCRIPTIONS = {
    "path": "repo-relative path",
    "long_name": "the function's long name now",
    "key_name": "the function's ratchet key now, which holds no mark yet",
    "carried_from": ("carried: the key the mark was recorded under before the function's "
                     "signature changed, the one marked key of its bare name that left the file"),
    "mark": "carried: the recorded mark that pardons the function, its CRAP at or under it"}


_ANALYSIS_VERSION_FULL = {
    "type": "object",
    "description": ("per-language analysis numbers and per-reader coverage versions: "
                    "{languages: {language: number}, readers: {parser: number}}"),
    "properties": {
        "languages": {
            "type": "object",
            "description": "each language's analysis number",
            "additionalProperties": {"type": "integer", "description": "analysis number"}},
        "readers": {
            "type": "object",
            "description": "each coverage reader's version",
            "additionalProperties": {"type": "integer", "description": "reader version"}}}}
_ANALYSIS_VERSION_ROW = {
    "type": "object",
    "description": ("this row's language analysis numbers and its lane's coverage reader "
                    "version: {languages: {language: number}, readers: {parser: number}}; "
                    "readers is {} when no lane measures the row"),
    "properties": {
        "languages": {
            "type": "object",
            "description": "analysis number of each language that claims this row's file",
            "additionalProperties": {"type": "integer", "description": "analysis number"}},
        "readers": {
            "type": "object",
            "description": ("version of the coverage reader of the lane that measures this "
                            "row's scope, or {} when no lane measures it"),
            "additionalProperties": {"type": "integer", "description": "reader version"}}}}

# The key brief and explain read a carried mark under, said once for both.
_CARRIED_FROM = ("the key the mark was recorded under when a signature edit carried it to this "
                 "function, the one marked key of its bare name that left the file; a passing "
                 "verify re-keys the mark, so this reads null once that re-key is committed; "
                 "null for a mark under the function's own key, for no mark, and for a carry "
                 "keys refused")


def _carried_fields(payload: str, prefix: str, names: tuple[str, ...]) -> tuple[AgentField, ...]:
    """The fields NAMES of a carried item: one function a carried mark pardons."""
    return tuple(AgentField(payload, prefix + name, ("number",) if name == "mark" else ("string",),
                            _CARRIED_DESCRIPTIONS[name]) for name in names)


_CRITERION_DESCRIPTION = (
    "since 0.9.0: which coverage counter scored cov: branch, statement or invoked; "
    "null when no counter scored the row: beside flag measured an older crapkit stored "
    "the run (run commands.refresh to record it), beside flag untested the artifact was "
    "silent or a shared-span/def-line floor applied, beside flag excluded the artifact "
    "left the function out, and beside flag no-lane or cc-only no lane measured the scope"
)
_RECORD_FIELDS_DESCRIPTION = (
    "since 0.9.0: extender-registered per-row record fields keyed by namespace.name, "
    "with null where a field computed no value; present only when the run stored at "
    "least one record field"
)
_RECORD_FIELDS_VALUE = {
    "type": ("string", "number", "integer", "boolean", "null"),
    "description": "one stored record field value",
}
_RECORD_FIELDS_SCHEMA = {
    "type": "object",
    "description": _RECORD_FIELDS_DESCRIPTION,
    "additionalProperties": _RECORD_FIELDS_VALUE,
}


_ADDED = (
    AgentField("worklist --json", "shallow", ("boolean",),
               _SHALLOW.format(counts="commits, authors and the churn the ranking reads")),
    AgentField("worklist --json", "active[].criterion", ("string", "null"), _CRITERION_DESCRIPTION),
    AgentField("worklist --json", "active[].fields", ("object",), _RECORD_FIELDS_DESCRIPTION),
    AgentField("next-item", "shallow", ("boolean",),
               _SHALLOW.format(counts="commits, authors and the churn the ranking reads")),
    AgentField("next-item", "item.criterion", ("string", "null"), _CRITERION_DESCRIPTION),
    AgentField("next-item", "item.fields", ("object",), _RECORD_FIELDS_DESCRIPTION),
    AgentField("next-item", "item.unmeasured", ("boolean",), _UNMEASURED),
    AgentField("brief --json", "shallow", ("boolean",),
               _SHALLOW.format(counts="churn and gate_rule.mark_age_days")),
    AgentField("brief --json", "scored.criterion", ("string", "null"), _CRITERION_DESCRIPTION),
    AgentField("brief --json", "fields", ("object",), _RECORD_FIELDS_DESCRIPTION),
    AgentField("brief --json", "unmeasured", ("boolean",), _UNMEASURED),
    AgentField("brief --json", "commands.step_coverage", ("string", "null"),
               "since 0.9.0: the crapkit step-coverage call for this literal file, or null when "
               "the scope declares no [crapkit.step_coverage] template"),
    AgentField("step-coverage --json", "requested_at", ("string",),
               "UTC timestamp, ISO 8601, when the step measurement was requested; empty string "
               "when delivery is none"),
    AgentField("step-coverage --json", "deadline", ("number",),
               "request deadline in seconds (from --deadline, else largest owning lane "
               "timeout_seconds, else 300); 0 when delivery is none"),
    AgentField("step-coverage --json", "delivery", ("string",),
               "delivery state of this answer: fresh, moved (recorded files changed on disk), "
               "unknown (git failed checking disk), expired (deadline passed), none (no recorded "
               "answer), or dropped (an overlapping newer step finished first)"),
    AgentField("step-coverage --json", "moved_files", ("array",),
               "recorded step files whose bytes on disk now differ from the measured tree; [] "
               "unless delivery is moved"),
    AgentField("step-coverage --json", "git_error", ("string", "null"),
               "git's error message when delivery is unknown; null otherwise"),
    AgentField("step-coverage --json", "reused", ("boolean",),
               "true when a fresh recorded answer for the same tree was returned without starting "
               "a runner; false on --last and on fresh measurements"),
    *(AgentField(payload, "scored_changes", ("integer", "null"), _SCORED_CHANGES)
      for payload in ("worklist --json", "next-item", "brief --json")),
    *(AgentField(payload, "commands.refresh", ("string",), _REFRESH)
      for payload in ("worklist --json", "next-item")),
    AgentField("ratchet report --json", "shallow", ("boolean",),
               _SHALLOW.format(counts="ages and repayments") + ", and crapkit ratchet report "
               "--enforce refuses to judge the debt policy there (exit 4)"),
    AgentField("rescore --gate --json", "functions[].criterion", ("string", "null"),
               _CRITERION_DESCRIPTION),
    AgentField("rescore --gate --json", "functions[].unmeasured", ("boolean",),
               "true when no measurement stands behind cov: the baseline run holds no row this "
               "function joins by name (it was added or renamed since), its scope has no lane "
               "or asks for none, or its scope's lane did not measure it. cov is then null"),
    *_unread_fields("rescore --gate --json", "gate.unread_files",
                    "always true here: the gate judges the working tree's changes since HEAD"),
    *_unread_fields(ERROR_OBJECT, "error.unread_files", _UNREAD_DIRTY, _REFUSED_NAMES),
    AgentField("verify --json", "lanes_without_results", ("array",),
               "lanes that declare no results_artifact, so nothing checked their tests for new "
               "failures"),
    AgentField("verify --json", "lanes_without_baseline_results", ("array",),
               "lanes with a new failure whose baseline, and every trusted run behind it, "
               "recorded no failure list: those failures may predate the change"),
    AgentField("verify --json", "changed_paths", ("array",),
               "the files behind changed_files, sorted: every file the diff since the baseline "
               "commit changed, uncommitted edits included"),
    AgentField("verify --json", "untracked_in_scope", ("array",),
               "source files inside a scope that git does not track; verify judges git-tracked "
               "files only, so these were not judged; git add them to judge them"),
    AgentField("verify --json", "ratchet_source", ("string",),
               "which marks verify judged against: tree, the marks file as read, or committed, "
               "the newest marks committed since the baseline when that file is missing or blank"),
    AgentField("verify --json", "ratchet_source_commit", ("string", "null"),
               "the commit whose marks verify judged when ratchet_source is committed; null "
               "for tree"),
    AgentField("verify --json", "ratchet_source_sha256", ("string", "null"),
               "digest of the marks verify judged against; null when there were no marks"),
    AgentField("verify --json", "findings", ("array",),
               "every finding once: the kinds in exit order (unreadable_name, gate_violation, "
               "ccn_limit, coverage_limit, unread_file, ratchet_regression, crossing, new_failure, "
               "diff_uncovered, overridden, carried, suppression, added_mark, changed_function), "
               "each kind's items in the order its own list gives them; diff_uncovered lists at "
               "most 50, and counts.diff_uncovered_count counts them all"),
    AgentField("verify --json", "findings[].kind", ("string",),
               "unreadable_name, gate_violation, ccn_limit, coverage_limit, unread_file, "
               "ratchet_regression, crossing, new_failure, diff_uncovered, overridden, carried, "
               "suppression, added_mark or changed_function; the fields beside the common six are "
               "the kind's own"),
    AgentField("verify --json", "findings[].fails", ("boolean",),
               "true when this item fails the verdict: its kind fires an exit code and the "
               "verdict holds it; a diff_uncovered item fails only past diff_uncovered_max, and "
               "an overridden, carried, suppression, added_mark or changed_function one never does"),
    AgentField("verify --json", "findings[].exit_code", ("integer", "null"),
               "the exit code the item fires when it fails: 3 unreadable_name, 6 gate_violation, "
               "ccn_limit, coverage_limit and unread_file, 7 ratchet_regression and crossing, "
               "8 new_failure, 9 diff_uncovered; null when fails is false. The first failing "
               "item's exit_code is verify's exit"),
    AgentField("verify --json", "findings[].overridable", ("boolean",),
               "true for a gate_violation, a ccn_limit, a coverage_limit and a crossing, the kinds "
               "an --override can grant; an override still grants nothing while an item of a kind "
               "that refuses one is present (unreadable_name, unread_file, ratchet_regression, "
               "new_failure)"),
    AgentField("verify --json", "findings[].dirty", ("boolean",),
               "true when the item's file has uncommitted edits or git does not track it; for a "
               "new_failure, when its test id names such a file"),
    AgentField("verify --json", "findings[].rule", ("string",),
               "the label of the item's rule: complexity gate (gate_violation, unread_file), "
               "ccn limit, coverage limit, ratchet regressions, ceiling crossings, new test "
               "failures, diff-coverage ceiling, unreadable name, override, carried mark, coverage "
               "suppressions, marks added on this branch or changed functions"),
    AgentField("verify --json", "findings[].mark_ambiguity", ("string", "null"), _AMBIGUITY),
    AgentField("verify --json", "findings[].carried_from", ("string", "null"),
               f"{_CARRIED_DESCRIPTIONS['carried_from']}; ratchet_regression: the key the mark "
               "was recorded under when a signature edit carried it to the function that rose, "
               "null for a mark under the function's own key"),
    AgentField("verify --json", "findings[].mark", ("number",),
               f"{_CARRIED_DESCRIPTIONS['mark']}; added_mark: the mark this branch added"),
    AgentField("verify --json", "ratchet_changes.rekeyed", ("integer",),
               "marks that moved, at their value or lower, to the key of the function a "
               "signature edit carried them to; the OK line adds `, N re-keyed` when N is above 0"),
    AgentField("rescore --gate --json", "gate.carried", ("array",),
               "the changed functions over their ceiling that a carried mark pardons, each also "
               "named by one stderr line; [] when none"),
    *_carried_fields("rescore --gate --json", "gate.carried[].", CARRIED_FIELDS),
    AgentField("rescore --gate --json", "gate.breaches[].mark_ambiguity", ("string", "null"),
               _AMBIGUITY),
    AgentField("brief --json", "carried_from", ("string", "null"), _CARRIED_FROM),
    AgentField("explain --json", "functions[].carried_from", ("string", "null"), _CARRIED_FROM),
    AgentField("explain --json", "functions[].history[].criterion", ("string", "null"), _CRITERION_DESCRIPTION),
    AgentField("verify --json", "counts", ("object",),
               "the numbers beside findings, which its items do not carry"),
    AgentField("verify --json", "counts.diff_uncovered_count", ("integer",),
               "changed lines no test ran, every one, where findings lists the first 50"),
    AgentField("verify --json", "counts.diff_uncovered_max", ("integer", "null"),
               "the ceiling diff_uncovered_count is judged against (exit 9); null when the repo "
               "set none"),
    AgentField("coverage --json", "empty_scopes", ("object",),
               _EMPTY_SCOPES),
    AgentField("inventory --json", "empty_scopes", ("object",),
               _EMPTY_SCOPES),
    *(AgentField(payload, "unreadable_names", ("array",), _UNREADABLE_NAMES)
      for payload in ("inventory --json", "coverage --json", "verify --json")),
    AgentField("coverage --json", "dirty", ("boolean",), _DIRTY_RUN),
    AgentField("runs --json", "runs[].dirty", ("boolean",), _DIRTY_RUN),
    AgentField("mutate --json", "timed_out", ("integer",),
               "mutants whose suite ran past mutation_timeout_seconds, a count inside killed"),
    AgentField("mutate --json", "no_verdict", ("integer",),
               "mutants whose suite ran no test (exit 5), counted outside killed"),
    AgentField(VERSION, "version", ("string",),
               "the installed distribution's version, the number the text line prints"),
    AgentField(VERSION, "commit", ("string", "null"),
               "the commit, full sha, this crapkit was built from: read from git for a source "
               "checkout or an editable install, and from the stamp the build wrote for an "
               "installed wheel; null for a build made with no git checkout at hand and for a "
               "checkout git cannot read"),
    AgentField(VERSION, "dirty", ("boolean", "null"),
               "true when that checkout holds changes the commit does not (for an installed "
               "wheel, held them when it was built): staged or unstaged edits, or a file git "
               "neither tracks nor ignores; null when commit is null"),
    AgentField(VERSION, "released", ("string", "null"),
               "the tagged commit's committer date (YYYY-MM-DD, UTC) when this build is a "
               "release, read from the build stamp; null for a build that is not a release, "
               "such as an editable install or a dev wheel"),
    AgentField(VERSION, "analysis_version", ("object",),
               _ANALYSIS_VERSION_FULL["description"]),
    AgentField("doctor --json", "lanes[].refusal", ("string", "null"),
               "why --reuse-artifacts will not score the lane's artifact on disk: the lane's "
               "last attempt wrote no artifact and the file predates it, or "
               ".crapkit/artifacts.json cannot be read; null when reuse would score it"),
    AgentField("doctor --json", "lanes[].toolchain", ("object",),
               "the runner the lane runs and where crapkit read it, from the lane's command, "
               "else the package.json script it runs, else devDependencies; no config key "
               "names it"),
    AgentField("doctor --json", "lanes[].toolchain.name", ("string", "null"),
               "the runner: pytest, vitest, jest, bun, deno, cargo llvm-cov, go test or c8; "
               "null when crapkit knows none the lane runs, or the lane runs two"),
    AgentField("doctor --json", "lanes[].toolchain.source", ("string", "null"),
               "where crapkit read the runner: command (the lane's command names it), script "
               "(the package.json script the command runs names it) or package.json (only "
               "devDependencies name it, so no runner check keys on it); null when name is "
               "null"),
)


def _copied(payload: str, keys: tuple[str, ...], to: str, prefix: str = "") -> tuple:
    """The added fields of PAYLOAD named by KEYS, as TO prints them under PREFIX:
    the variants of a payload carry the fields it adds with the same meaning."""
    return tuple(AgentField(to, prefix + f.key, f.types, f.description) for f in _ADDED
                 if f.payload == payload and f.key in keys)


# A lane's line verdict (lane_freshness.LineVerdict.fields), as coverage --json
# and verify --json print it for each lane the command ran or reused.
_LANE_VERDICT = (
    ("fresh", ("boolean", "null"),
     "true when every file under the lane's scopes holds the bytes its artifact measured; false "
     "when one moved or no stamp vouches for the artifact; null when git could not say"),
    ("changed", ("array", "null"),
     "every path under the lane's scopes that moved since its artifact measured them, sorted, "
     "root-relative and uncapped; [] when fresh; null when no complete list is known: no stamp, "
     "a stamp commit git cannot diff, or git failing"),
    ("git_error", ("string", "null"),
     "git's message when it could not say which files moved, the text the stderr reuse warning "
     "quotes; null otherwise"),
    ("state", ("string",),
     "which answer this is: fresh, changed (a file's blob id moved), legacy_changed (a stamp "
     "from crapkit 0.8.0 or older, judged by git's diff since its commit), not_behind (that "
     "commit is not behind HEAD), commit_absent (this clone does not hold it), no_artifact, "
     "refused (a failed attempt's leftover), unstamped (no stamp records the artifact) or "
     "git_error"),
)
_LANE_STATES = ("fresh", "changed", "legacy_changed", "not_behind", "commit_absent", "no_artifact",
               "refused", "unstamped", "git_error")


def _lane_verdict_fields(payload: str, prefix: str = "lanes.*.") -> tuple:
    return tuple(AgentField(payload, prefix + key, types, description)
                 for key, types, description in _LANE_VERDICT)


_RANKED_LANES = ("each visible lane, by name, to its line verdict, from the one read that "
                 "judged the dark lines: read lanes.<name>.fresh before trusting uncovered_lines; "
                 "a held-out lane is never listed, and {} when no lane is declared")


def _ranked_lanes(payload: str) -> tuple:
    """`lanes` on a payload that ranks one run, beside its stale and scored_changes."""
    return (AgentField(payload, "lanes", ("object",), _RANKED_LANES),
            *_lane_verdict_fields(payload))


_RANKED = ("shallow", "scored_changes", "commands.refresh")
ADDED = (
    *_ADDED,
    *_lane_verdict_fields("coverage --json"),
    AgentField("verify --json", "lanes", ("object",),
               "each visible lane the run ran or reused, by name, to its line verdict and any "
               "newly skipped tests"),
    *_lane_verdict_fields("verify --json"),
    AgentField("verify --json", "lanes.*.newly_skipped", ("array", "null"),
               "when this lane skipped more tests than its baseline and the baseline holds "
               "skipped test names, every newly skipped [test_id, message] pair sorted by id "
               "(each message its first line cut at 200 characters, empty when the report gives "
               "none); null when skips did not rise, the lane recorded no junit results, or a "
               "legacy baseline holds no names"),
    *(field for payload in ("worklist --json", "worklist --batches --json", "next-item")
      for field in _ranked_lanes(payload)),
    *_lane_verdict_fields("brief --json", "lane."),
    *_lane_verdict_fields("brief --batch", "packets[].lane."),
    AgentField("next-item", "items[].criterion", ("string", "null"), _CRITERION_DESCRIPTION),
    AgentField("next-item", "items[].fields", ("object",), _RECORD_FIELDS_DESCRIPTION),
    AgentField("next-item", "items[].unmeasured", ("boolean",), _UNMEASURED),
    *_copied("worklist --json", (*_RANKED, "active[].criterion", "active[].fields"),
             "worklist --batches --json"),
    AgentField("worklist --batches --json", "batches[].entries[].criterion",
               ("string", "null"), _CRITERION_DESCRIPTION),
    AgentField("worklist --batches --json", "batches[].entries[].fields",
               ("object",), _RECORD_FIELDS_DESCRIPTION),
    *_copied("brief --json", ("shallow", "scored_changes"), "brief --batch"),
    *_copied("worklist --json", ("commands.refresh",), "brief --batch"),
    *_copied("brief --json",
             ("shallow", "scored_changes", "unmeasured", "scored.criterion", "fields",
              "commands.step_coverage"),
             "brief --batch", "packets[]."),
    *_copied("rescore --gate --json", ("functions[].criterion", "functions[].unmeasured"),
             "rescore --json"),
    *_copied("step-coverage --json",
             ("requested_at", "deadline", "delivery", "moved_files", "git_error", "reused"),
             "step-coverage --last --json"),
)


def added_field(payload: str, key: str) -> AgentField:
    (found,) = [f for f in ADDED if (f.payload, f.key) == (payload, key)]
    return found


def schema_of(payload: str, key: str) -> dict:
    """The schema fragment of one added field, from its one declaration."""
    return added_field(payload, key).schema()


def _lane_verdict_schema(payload: str, prefix: str = "lanes.*.") -> dict:
    """The four line-verdict keys of a payload's lane object, each from its one
    declaration in ADDED."""
    schema = {key: schema_of(payload, prefix + key) for key, _, _ in _LANE_VERDICT}
    return {**schema, "changed": {**schema["changed"], "items": {"type": "string"}},
            "state": {**schema["state"], "enum": _LANE_STATES}}


def _lanes_schema(payload: str) -> dict:
    """A payload's `lanes` map: lane name to that lane's line verdict."""
    return {**schema_of(payload, "lanes"), "additionalProperties": {
        "type": "object", "description": "one lane's line verdict",
        "properties": _lane_verdict_schema(payload)}}


def _verify_lanes_schema() -> dict:
    """verify --json's `lanes` map: line verdict plus `newly_skipped`."""
    newly = {**schema_of("verify --json", "lanes.*.newly_skipped"),
             "items": {"type": "array", "items": {"type": "string"}, "minItems": 2, "maxItems": 2}}
    return {**schema_of("verify --json", "lanes"), "additionalProperties": {
        "type": "object", "description": "one lane's line verdict and any newly skipped tests",
        "properties": {**_lane_verdict_schema("verify --json"), "newly_skipped": newly}}}


# The scorer's remedy vocabulary, said once: a structured result carrying a value
# its outputSchema does not list is rejected whole by a validating client.
_REMEDIES = ("decompose", "split-lines", "add-tests", "run-coverage", "ok")
_REMEDY_DESCRIPTION = ("decompose (ccn over ceiling), split-lines (another function shares its "
                       "source lines, or a Python def's body starts on the line its signature "
                       "ends, where coverage.py reads it as the def statement, so coverage cannot "
                       "tell them apart and no test lowers the score until they sit on separate "
                       "lines), add-tests (coverage short), run-coverage (nothing measured the "
                       "row, and a coverage run would: a function added or renamed since the "
                       "run, or a scope whose lane failed or --lane left out) or ok (nothing "
                       "left to do)")
_REMEDY = {"type": "string", "description": _REMEDY_DESCRIPTION, "enum": _REMEDIES}

_TIERS = ("limit", "goal")
_TIER_REASONS = ("target", "ccn_max", "coverage_min", "crap_goal", "ccn_goal", "coverage_goal")
_TIER_DESC = ("queue tier: limit (hard-limit breach: target, ccn_max or coverage_min, ranked "
              "first) or goal (steering goal miss: crap_goal, ccn_goal or coverage_goal, ranked "
              "strictly after limits)")
_TIER_REASON_DESC = ("which configured threshold placed the row in its tier: target, ccn_max, "
                     "coverage_min, crap_goal, ccn_goal or coverage_goal")
_TIER_ITEM = {"type": "string", "description": _TIER_DESC, "enum": _TIERS}
_TIER_REASON_ITEM = {"type": "string", "description": _TIER_REASON_DESC, "enum": _TIER_REASONS}
_TIER_WORKLIST = {"type": ("string", "null"),
                  "description": _TIER_DESC + "; null when no limit or goal fired",
                  "enum": (*_TIERS, None)}
_TIER_REASON_WORKLIST = {"type": ("string", "null"),
                         "description": _TIER_REASON_DESC + "; null when tier is null",
                         "enum": (*_TIER_REASONS, None)}

_SCOPE_THRESHOLDS = {
    "ccn_max": {
        "type": ("integer", "null"),
        "description": "configured per-scope or repo-wide maximum CCN limit; null when unset"},
    "coverage_min": {
        "type": ("number", "null"),
        "description": ("configured per-scope or repo-wide minimum coverage percentage limit; "
                        "null when unset or coverage_optional")},
    "crap_goal": {
        "type": ("number", "null"),
        "description": ("configured per-scope or repo-wide steering CRAP goal (never fails a "
                        "gate); null when unset")},
    "ccn_goal": {
        "type": ("integer", "null"),
        "description": ("configured per-scope or repo-wide steering CCN goal (never fails a "
                        "gate); null when unset")},
    "coverage_goal": {
        "type": ("number", "null"),
        "description": ("configured per-scope or repo-wide steering coverage percentage goal "
                        "(never fails a gate); null when unset or coverage_optional")}}

_SCOPE_COVERAGE_FIELDS = {
    "coverage_pct": {
        "type": ("number", "null"),
        "description": ("mean measured coverage percentage across measured and untested functions "
                        "in the scope, 0.0 to 100.0; null when no functions are coverage-measured")},
    **_SCOPE_THRESHOLDS,
    "coverage_goal_met": {
        "type": ("boolean", "null"),
        "description": ("true when coverage_pct meets or exceeds coverage_goal, false when below, "
                        "null when coverage_goal is unset or coverage_pct is null")}}

# Every function row carries it (docs/agent-json.md), so every row schema says so once.
_OCCURRENCE = {"type": "integer", "description": (
    "source creation order among functions sharing start, from 1; 0 on an older row with no "
    "recorded position")}

# The field definitions every row schema shares, said once so no tool's schema
# drifts from docs/agent-json.md (tests/accuracy/definitions reads both).
_COV_DESCRIPTION = ("coverage inside the span, 0.0 to 1.0, under the counter criterion names "
                    "(branch coverage, statement coverage when the span has no branches, or "
                    "invoked-or-not (1.0 or 0.0) when it has no statements); Python and/or add "
                    "to ccn but coverage.py records no branch arc for them; 0.0 on an untested "
                    "or excluded row; null when nothing measured the row (no-lane, cc-only, a "
                    "failed or skipped lane, or a function added or renamed since the run)")
_CRAP_DESCRIPTION = "ccn^2 x (1 - cov)^3 + ccn, or ccn on a cc-only or excluded row"
_CEILING_DESCRIPTION = "the highest CRAP a function may carry, and so also the highest ccn"
_UNCOVERED_PATHS_DESCRIPTION = ("(1 - cov) x ccn rounded half to even, so 2.5 reads 2; "
                                "null when nothing measured the row")


def _unread_files_schema(payload: str, key: str) -> dict:
    """The one shape an unread-file finding has in every payload that carries it."""
    return {**schema_of(payload, key), "items": {
        "type": "object", "description": "one changed file the gate refused unread",
        "properties": {name: schema_of(payload, f"{key}[].{name}")
                       for name in ("path", "reason", "dirty")}}}


# The fields 0.8.1 adds take their schema from the one declaration of them.
_SHALLOW_CHURN = schema_of("worklist --json", "shallow")
_UNMEASURED_SCHEMA = schema_of("next-item", "item.unmeasured")
_CRITERION_SCHEMA = {**schema_of("next-item", "item.criterion"), "enum": (*_CRITERIA, None)}

# Whether the ranked run still describes the files on disk, said once for every
# payload that carries it. In schema 2 `stale` answers the content question
# beside `scored_changes`: true when any scored file differs from the run's
# recorded content, false when none does, null when crapkit cannot tell.
_STALE = {
    "type": ("boolean", "null"),
    "description": ("true when at least one file the run scored holds other content now than "
                    "the run recorded (deleted files included), false when none does, null "
                    "when crapkit cannot compare (the run recorded no content or git failed "
                    "reading the tree); always agrees with scored_changes (> 0 is true, 0 is "
                    "false, null is null)")}
# brief's commands.refresh is 0.8.0's field; it names the same call the added one does.
_REFRESH_SCHEMA = schema_of("next-item", "commands.refresh")


def _refresh_commands(payload: str) -> dict:
    return {"type": "object",
            "description": "the call that answers stale and scored_changes; run it as given",
            "properties": {"refresh": schema_of(payload, "commands.refresh")}}

_PACKET_PROPERTIES = {'scope': {'type': 'string', 'description': 'the declared scope that owns the file'},
 'path': {'type': 'string', 'description': 'repo-relative source path, forward slashes'},
 'function': {'type': 'string',
              'description': 'lizard long name with the spaced parameter list; get_function_brief '
                             'and get_function_history accept it as name'},
 'handle': {'type': 'string',
            'description': 'short name form: the bare identifier, or (anonymous)#N for a function '
                           'lizard could not name; it names a position, not a line, so it survives '
                           'the edit this item asks for; pass it back as name'},
 'start': {'type': 'integer', 'description': 'first line, 1-based inclusive'},
 'end': {'type': 'integer', 'description': 'last line, 1-based inclusive'},
 'occurrence': _OCCURRENCE,
 'ccn': {'type': 'integer',
         'description': 'min(ccn_std, ccn_mod): the complexity the gate and the ratchet judge'},
 'ccn_std': {'type': 'integer', 'description': 'standard cyclomatic complexity'},
 'cognitive': {'type': 'integer',
               'description': 'Sonar-spec cognitive complexity, reporting only, never gated'},
 'nloc': {'type': 'integer', 'description': 'non-comment lines of code'},
 'nesting': {'type': 'integer', 'description': 'maximum nesting depth'},
 'cov': {'type': ('number', 'null'), 'description': _COV_DESCRIPTION},
 'criterion': _CRITERION_SCHEMA,
 'flag': {'type': 'string',
          'description': 'measured, untested, excluded, no-lane or cc-only: whether a lane '
                         'artifact could measure this span',
          'enum': _FLAGS},
 'crap': {'type': 'number', 'description': 'the score: ' + _CRAP_DESCRIPTION},
 'remedy': _REMEDY,
 'tier': _TIER_ITEM,
 'tier_reason': _TIER_REASON_ITEM,
 'target': {'type': 'integer',
            'description': "this scope's effective ceiling: " + _CEILING_DESCRIPTION},
 'commits': {'type': 'integer', 'description': 'commits touching the file in the churn window'},
 'authors': {'type': 'integer', 'description': 'distinct authors of those commits'},
 'est_splits': {'type': 'integer',
                'description': '0 when ccn <= target, else ceil(ccn / target): roughly how many '
                               'functions this must become'},
 'est_uncovered_paths': {'type': ('integer', 'null'),
                         'description': _UNCOVERED_PATHS_DESCRIPTION + ': decision paths no '
                                        'test walks'},
 'uncovered_lines': {'type': ('array', 'null'),
                     'description': 'line numbers no test ran; [] when the span is fully covered; '
                                    'null when no artifact could answer, then uncovered_lines_note '
                                    'says why',
                     'items': {'type': 'integer'}},
 'uncovered_lines_note': {'type': 'string',
                          'description': 'present only when uncovered_lines is null: the reason '
                                         'and the move (stale artifact, no test imports the file, '
                                         'coverage_optional scope)'},
 'fields': _RECORD_FIELDS_SCHEMA,
 'unmeasured': _UNMEASURED_SCHEMA}

_WORKLIST_ITEM = {'type': 'object',
 'description': 'one ranked function',
 'properties': {'scope': {'type': 'string', 'description': 'the declared scope that owns the file'},
                'path': {'type': 'string',
                         'description': 'repo-relative source path, forward slashes'},
                'function': {'type': 'string',
                             'description': 'lizard long name with the spaced parameter list; pass '
                                            'it to get_function_brief as name'},
                'start': {'type': 'integer', 'description': 'first line, 1-based'},
                'end': {'type': 'integer', 'description': 'last line, inclusive'},
                'ccn': {'type': 'integer',
                        'description': 'min(ccn_std, ccn_mod): what the gate judges'},
                'ccn_std': {'type': 'integer', 'description': 'standard cyclomatic complexity'},
                'nloc': {'type': 'integer', 'description': 'non-comment lines of code'},
                'commits': {'type': 'integer',
                            'description': 'commits touching the file in the churn window'},
                'authors': {'type': 'integer', 'description': 'distinct authors of those commits'},
                'weight': {'type': 'number',
                           'description': 'recency-weighted churn of the file; 1.0 on every file '
                                          'when commits share one timestamp'},
                'risk': {'type': 'number',
                         'description': 'ccn x weight, four decimals: the sort key'},
                'flag': {'type': ('string', 'null'),
                         'description': 'measured, untested, excluded, no-lane or cc-only; null '
                                        'on an inventory-only run',
                         'enum': (*_FLAGS, None)},
                'remedy': {'type': ('string', 'null'),
                           'description': 'decompose, split-lines, add-tests, run-coverage or ok, as the run '
                                          'judged it; null on an inventory-only run. A row a '
                                          'lane measures reaches get_next_item unless its remedy '
                                          'is ok. After a crapkit.toml ceiling edit no run has '
                                          "scored, get_next_item's own remedy decides that, "
                                          'and it can differ from this one',
                           'enum': (*_REMEDIES, None)},
                'tier': _TIER_WORKLIST,
                'tier_reason': _TIER_REASON_WORKLIST,
                'crap': {'type': ('number', 'null'),
                         'description': ('the score from the ranked run, ' + _CRAP_DESCRIPTION
                                         + '; null on an inventory-only run')},
                'cov': {'type': ('number', 'null'),
                        'description': _COV_DESCRIPTION + '; null on an inventory-only run'},
                'criterion': _CRITERION_SCHEMA,
                'ratchet_mark': {'type': ('number', 'null'),
                                 'description': 'the committed ratchet mark on this function, read '
                                                'under its own ratchet key or carried to it by a '
                                                "signature edit, whose old key get_function_brief's "
                                                'carried_from names; null when it carries none or '
                                                'the repo has no marks file'},
                'occurrence': _OCCURRENCE,
                'handle': {'type': 'string',
                           'description': 'short name form: the bare identifier, or '
                                          '(anonymous)#N for a function lizard could not name; '
                                          'pass it to get_function_brief as name'},
                'fields': _RECORD_FIELDS_SCHEMA}}


_ENVELOPE = {
    "schema": {
        "type": "integer",
        "description": "payload schema version, 2"},
    "status": {
        "type": "string",
        "enum": ("ok", "fail", "error"),
        "description": ("outcome of the command: ok (exit 0), fail (nonzero verdict exit "
                        "carrying its payload), or error (the command raised or returned an "
                        "error exit)")},
    "exit": {
        "type": "integer",
        "description": "process exit code of the command"}}

_NEXT_ITEM = {
    "run_id": {
        "type": "integer",
        "description": ("id of the run these numbers come from: the newest trusted run (a "
        "coverage run, or a verify run whose verdict passed)")},
    "commit": {
        "type": "string",
        "description": "that run's commit, full sha"},
    "stale": _STALE,
    "scored_changes": schema_of("next-item", "scored_changes"),
    "commands": _refresh_commands("next-item"),
    "shallow": _SHALLOW_CHURN,
    "lanes": _lanes_schema("next-item"),
    "empty": {
        "type": "boolean",
        "description": ("true when the queue has nothing to hand out; then reasons is present "
        "and item and items are absent")},
    "skipped_no_lane": {
        "type": "integer",
        "description": ("rows above the floor that no lane measures, kept out of the ranking "
        "because their cov 0 is a tooling gap, not a testing gap")},
    "skipped_claimed": {
        "type": "integer",
        "description": ("rows another session's claim hid; present only when non-zero, and "
        "list_claims names the holders")},
    "item": {
        "type": "object",
        "description": "the one packet, present when empty is false and top is absent or 1",
        "properties": _PACKET_PROPERTIES},
    "items": {
        "type": "array",
        "description": ("up to top packets in crap-descending order, present when empty is "
        "false and top is above 1"),
        "items": {
            "type": "object",
            "description": "a packet, same shape as item",
            "properties": _PACKET_PROPERTIES}},
    "reasons": {
        "type": "object",
        "description": ("why the queue is empty, present only when empty is true; the stop "
        "condition is empty true with skipped_claimed and no_lane_over_target "
        "both 0 or absent and scored_changes 0"),
        "properties": {
            "below_floor": {
                "type": "integer",
                "description": "rows under worklist_floor, every one at or under its ceiling"},
            "no_lane": {
                "type": "integer",
                "description": "rows above the floor whose scope no lane covers"},
            "no_lane_over_target": {
                "type": "integer",
                "description": ("the subset of no_lane rows over their ceiling: debt the "
                "queue may not rank; non-zero means work remains")},
            "no_churn_in_window": {
                "type": "integer",
                "description": "rows in files with no commits in the churn window"},
            "excluded_by_flag": {
                "type": "integer",
                "description": "rows an exclude fragment matched"},
            "churn_window_months": {
                "type": "integer",
                "description": "the window those counts used, echoed back"},
            "all_remaining_at_or_under_target": {
                "type": "integer",
                "description": ("present only when candidates remained but every one has "
                "remedy ok: the queue is finished")}}}}


_WORKLIST = {
    "run_id": {
        "type": "integer",
        "description": ("id of the run these numbers come from: the newest trusted run (a "
        "coverage run, or a verify run whose verdict passed)")},
    "commit": {
        "type": "string",
        "description": "that run's commit, full sha"},
    "stale": _STALE,
    "scored_changes": schema_of("worklist --json", "scored_changes"),
    "commands": _refresh_commands("worklist --json"),
    "shallow": _SHALLOW_CHURN,
    "lanes": _lanes_schema("worklist --json"),
    "floor": {
        "type": "integer",
        "description": ("the effective worklist_floor: rows under this ccn are listed only "
        "when over their ceiling or in a hot file")},
    "churn_window_months": {
        "type": "integer",
        "description": ("months of git history the churn weights cover, counted "
        "back from the commit date of HEAD")},
    "active": {
        "type": "array",
        "description": ("the ranking: functions in files with churn in the window, risk "
        "descending, cut at top or worklist_top"),
        "items": _WORKLIST_ITEM},
    "active_total": {
        "type": "integer",
        "description": "active rows admitted before the cap: what top or worklist_top hid"},
    "dormant_count": {
        "type": "integer",
        "description": "ranked functions whose file had no commits in the window"},
    "dormant_top": {
        "type": "array",
        "description": ("the first 10 dormant functions, same shape as active: sleeping "
        "hazards kept out of the queue"),
        "items": _WORKLIST_ITEM}}


_RUNS = {
    "runs": {
        "type": "array",
        "description": ("the runs, oldest first: the plain command lists every run in the "
                        "store, and --visible-only, which list_runs sends, leaves held-out runs "
                        "out"),
        "items": {
            "type": "object",
            "description": "one run",
            "properties": {
                "id": {
                    "type": "integer",
                    "description": "run id, the run_id other payloads cite"},
                "kind": {
                    "type": "string",
                    "description": ("inventory, coverage, partial, verify, hook, held_out "
                    "or legacy; only coverage, legacy and passing verify runs can be "
                    "trusted baselines, and no other command reads a held_out run"),
                    "enum": ("inventory", "coverage", "partial", "verify", "hook", "held_out",
                             "legacy")},
                "verdict_ok": {
                    "type": ("boolean", "null"),
                    "description": "the verify verdict; null on every kind that renders none"},
                "findings": {
                    "type": "integer",
                    "description": "findings a verify run recorded, 0 otherwise"},
                "baseline": {
                    "type": "boolean",
                    "description": ("true on the one run verify compares against today, not "
                    "always the newest candidate")},
                "commit": {
                    "type": "string",
                    "description": "the commit the run measured, full sha"},
                "lanes": {
                    "type": "array",
                    "description": "names of the lanes that ran; empty on an inventory run",
                    "items": {
                        "type": "string"}},
                "created_at": {
                    "type": "string",
                    "description": "UTC timestamp, ISO 8601"},
                "dirty": schema_of("runs --json", "runs[].dirty")}}}}


_TREND = {
    "target": {
        "type": "integer",
        "description": ("the [crapkit] target: the default ceiling, "
        + _CEILING_DESCRIPTION + ", that every scope inherits unless it sets its own")},
    "runs": {
        "type": "array",
        "description": "one row per trusted run, oldest first",
        "items": {
            "type": "object",
            "description": "one run's totals",
            "properties": {
                "run_id": {
                    "type": "integer",
                    "description": "run id"},
                "commit": {
                    "type": "string",
                    "description": "the run's commit, full sha"},
                "created_at": {
                    "type": "string",
                    "description": "UTC timestamp, ISO 8601"},
                "functions": {
                    "type": "integer",
                    "description": "functions scored"},
                "over_target": {
                    "type": "integer",
                    "description": "functions over their scope's ceiling"},
                "crap_load": {
                    "type": "number",
                    "description": "exact sum of every function's crap (math.fsum), two decimals"},
                "avg": {
                    "type": "number",
                    "description": "mean crap per function, four decimals"},
                "by_scope": {
                    "type": "object",
                    "description": "scope name to that scope's totals and grade",
                    "additionalProperties": {
                        "type": "object",
                        "description": "one scope's totals",
                        "properties": {
                            "functions": {
                                "type": "integer",
                                "description": "functions scored in the scope"},
                            "over_target": {
                                "type": "integer",
                                "description": "of those, over the scope's ceiling"},
                            "crap_load": {
                                "type": "number",
                                "description": "exact sum of crap over the scope (math.fsum), two decimals"},
                            "grade": {
                                "type": "string",
                                "description": ("A+ at zero over_target, then A under 2% "
                                "over, B under 5%, C under 10%, D under 20%, "
                                "else F"),
                                "enum": ("A+", "A", "B", "C", "D", "F")},
                            **_SCOPE_COVERAGE_FIELDS}}}}}}}


_BRIEF = {
    "run_id": {
        "type": "integer",
        "description": ("id of the run these numbers come from: the newest trusted run (a "
        "coverage run, or a verify run whose verdict passed)")},
    "commit": {
        "type": "string",
        "description": "that run's commit, full sha"},
    "stale": _STALE,
    "scored_changes": schema_of("brief --json", "scored_changes"),
    "shallow": schema_of("brief --json", "shallow"),
    "unmeasured": schema_of("brief --json", "unmeasured"),
    "path": {
        "type": "string",
        "description": "the resolved file, repo-relative"},
    "function": {
        "type": "string",
        "description": "the resolved lizard long name, whichever name form was asked with"},
    "handle": {
        "type": "string",
        "description": ("short name form: the bare identifier or (anonymous)#N, the same "
        "value get_next_item prints")},
    "remedy": {
        "type": "string",
        "description": ("decompose, split-lines, add-tests, run-coverage or ok: the branch the "
        "session takes; scored.remedy carries the same value"),
        "enum": _REMEDIES},
    "target": {
        "type": "integer",
        "description": ("this scope's effective ceiling: " + _CEILING_DESCRIPTION
        + "; the same value as gate_rule.ceiling")},
    "scored": {
        "type": "object",
        "description": "the whole scored row from the run",
        "properties": {
            "long_name": {
                "type": "string",
                "description": "lizard long name with the spaced parameter list"},
            "path": {
                "type": "string",
                "description": "repo-relative source path"},
            "scope": {
                "type": "string",
                "description": "the scope that owns the file"},
            "start": {
                "type": "integer",
                "description": "first line, 1-based"},
            "end": {
                "type": "integer",
                "description": "last line, inclusive"},
            "occurrence": _OCCURRENCE,
            "ccn": {
                "type": "integer",
                "description": "min(ccn_std, ccn_mod)"},
            "ccn_std": {
                "type": "integer",
                "description": "standard cyclomatic complexity"},
            "ccn_mod": {
                "type": "integer",
                "description": "modified cyclomatic complexity (a switch counts once)"},
            "cognitive": {
                "type": "integer",
                "description": "cognitive complexity, reporting only"},
            "nesting": {
                "type": "integer",
                "description": "maximum nesting depth"},
            "nloc": {
                "type": "integer",
                "description": "non-comment lines of code"},
            "params": {
                "type": "integer",
                "description": "parameter count"},
            "cov": {
                "type": ("number", "null"),
                "description": _COV_DESCRIPTION},
            "criterion": _CRITERION_SCHEMA,
            "flag": {
                "type": "string",
                "description": ("measured, untested, excluded, no-lane or cc-only: whether a "
                "lane artifact could measure this span"),
                "enum": _FLAGS},
            "crap": {
                "type": "number",
                "description": "the score: " + _CRAP_DESCRIPTION},
            "remedy": _REMEDY}},
    "source": {
        "type": "string",
        "description": ("the function's own text, start to end inclusive, newlines intact: "
        "editable without reading the file")},
    "params": {
        "type": "array",
        "description": ("parameters in declaration order, so a test can call the function "
        "without opening the file"),
        "items": {
            "type": "object",
            "description": "one parameter",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "parameter name as declared"},
                "type": {
                    "type": ("string", "null"),
                    "description": ("type annotation as lizard printed it, or null when "
                    "unannotated")}}}},
    "est_splits": {
        "type": "integer",
        "description": "0 when ccn <= target, else ceil(ccn / target)"},
    "est_uncovered_paths": {
        "type": ("integer", "null"),
        "description": _UNCOVERED_PATHS_DESCRIPTION},
    "uncovered_lines": {
        "type": ("array", "null"),
        "description": ("line numbers no test ran; [] when the span is fully covered; null "
        "when no artifact could answer, then uncovered_lines_note says why"),
        "items": {
            "type": "integer"}},
    "uncovered_lines_note": {
        "type": "string",
        "description": ("present only when uncovered_lines is null: the reason and the move "
        "(stale artifact, no test imports the file, coverage_optional scope)")},
    "fields": _RECORD_FIELDS_SCHEMA,
    "file_functions": {
        "type": "array",
        "description": ("every scored function in the same file: where an extracted helper "
        "lands, and which names are taken"),
        "items": {
            "type": "object",
            "description": "one scored function",
            "properties": {
                "function": {
                    "type": "string",
                    "description": "long name"},
                "start": {
                    "type": "integer",
                    "description": "first line"},
                "end": {
                    "type": "integer",
                    "description": "last line"},
                "ccn": {
                    "type": "integer",
                    "description": "complexity"},
                "crap": {
                    "type": "number",
                    "description": "score: " + _CRAP_DESCRIPTION},
                "remedy": _REMEDY,
                "occurrence": _OCCURRENCE}}},
    "file_totals": {
        "type": "object",
        "description": "the file rolled up",
        "properties": {
            "functions": {
                "type": "integer",
                "description": "scored functions in the file"},
            "over_target": {
                "type": "integer",
                "description": "of those, over their own scope's ceiling"},
            "crap_load": {
                "type": "number",
                "description": "exact sum of crap over the file (math.fsum), two decimals"}}},
    "gate_rule": {
        "type": "object",
        "description": "what check_gate will judge this edit by",
        "properties": {
            "ceiling": {
                "type": "integer",
                "description": "the ccn the gate compares against, same as target"},
            "binds": {
                "type": "string",
                "description": ("the gate's scope rule as one fixed sentence: changed "
                "functions only; a ratchet mark pardons standing debt at or "
                "under it")},
            "ratchet_mark": {
                "type": ("number", "null"),
                "description": ("the mark this function carries, its own or the one a signature "
                "edit carried to it (carried_from); an edit at or under it passes the gate, "
                "above it fails with exit 6")},
            "mark_age_days": {
                "type": ("integer", "null"),
                "description": ("age of that mark under the key it was recorded under, as "
                "ratchet report gives it, counted from the newest commit that touched the "
                "ratchet file")},
            "diff_uncovered_max": {
                "type": ("integer", "null"),
                "description": ("configured ceiling on changed lines with no coverage; null "
                "means warn only")},
            **_SCOPE_THRESHOLDS}},
    "commands": {
        "type": "object",
        "description": ("the rest of the loop as whole command lines for this file and scope; "
        "run them as given"),
        "properties": {
            "gate": {
                "type": "string",
                "description": ("the crapkit rescore PATH --gate call for this file: what "
                "check_gate runs")},
            "scoped_tests": {
                "type": ("string", "null"),
                "description": ("the crapkit test-scoped call for this literal file, or "
                "null when the scope declares no [crapkit.scoped_tests] "
                "template")},
            "scoped_tests_note": {
                "type": "string",
                "description": ("present only when scoped_tests is null: names the scope "
                "missing a template")},
            "step_coverage": schema_of("brief --json", "commands.step_coverage"),
            "verify": {
                "type": "string",
                "description": "the crapkit verify call: the only authoritative verdict"},
            "refresh": _REFRESH_SCHEMA,
            "refresh_writes_run": {
                "type": "boolean",
                "description": ("always true: refresh writes a coverage run to the store; "
                "other commands can also write caches or test artifacts")}}},
    "lane": {
        "type": ("object", "null"),
        "description": ("the lane whose artifact produced cov and uncovered_lines, verbatim "
        "from the config, with its line verdict; null when no visible lane covers the scope"),
        "properties": {
            "name": {
                "type": "string",
                "description": "lane name"},
            "command": {
                "type": "string",
                "description": "the lane's test command as declared"},
            "artifact": {
                "type": "string",
                "description": "coverage artifact path it writes"},
            "parser": {
                "type": "string",
                "description": ("the coverage format crapkit reads the lane's artifact "
                "with: crapkit.toml `parser`")},
            "cwd": {
                "type": "string",
                "description": "working directory the lane runs in, empty for the root"},
            "env": {
                "type": "object",
                "properties": {},
                "description": "environment overrides declared for the lane"},
            "timeout_seconds": {
                "type": "integer",
                "description": "declared timeout, 0 for none"},
            **_lane_verdict_schema("brief --json", "lane.")}},
    "versions": {
        "type": "object",
        "description": "what produced these numbers",
        "properties": {
            "crapkit": {
                "type": "string",
                "description": "crapkit version"},
            "lizard": {
                "type": "string",
                "description": "lizard version"},
            "python": {
                "type": "string",
                "description": "interpreter version"},
            "analysis_version": _ANALYSIS_VERSION_ROW}},
    "notes": {
        "type": "object",
        "description": "prose the config carries for whoever edits here",
        "properties": {
            "repo": {
                "type": ("array", "null"),
                "description": "repo-wide notes lines from crapkit.toml, or null",
                "items": {
                    "type": "string"}},
            "scope": {
                "type": ("array", "null"),
                "description": "this scope's notes lines, or null",
                "items": {
                    "type": "string"}}}},
    "attempts": {
        "type": "array",
        "description": ("every claim ever taken on this function, oldest first; [] on a first "
        "attempt, and a row with closed null is a claim still open"),
        "items": {
            "type": "object",
            "description": "one claim",
            "properties": {
                "opened": {
                    "type": "string",
                    "description": "UTC timestamp the claim was taken"},
                "closed": {
                    "type": ("string", "null"),
                    "description": "UTC timestamp it was released, null while open"}}}},
    "regrowth": {
        "type": "object",
        "description": "did this get fixed before",
        "properties": {
            "regrown": {
                "type": "boolean",
                "description": ("true when ccn fell across runs and later rose again: an "
                "earlier decomposition did not hold")},
            "history": {
                "type": "array",
                "description": ("one [run_id, ccn] pair for every stored run that "
                "scored the function, whatever its kind, oldest first"),
                "items": {
                    "type": "array",
                    "items": {
                        "type": "integer"},
                    "description": "[run_id, ccn]"}}}},
    "ratchet_mark": {
        "type": ("number", "null"),
        "description": ("the committed ratchet mark, its own or the one a signature edit "
        "carried to it (carried_from names its key), or null when the function carries none "
        "or the repo has no ratchet file")},
    "carried_from": schema_of("brief --json", "carried_from"),
    "churn": {
        "type": ("object", "null"),
        "description": "the file's churn, or null when it had no commits in the window",
        "properties": {
            "commits": {
                "type": "integer",
                "description": "commits touching the file in the window"},
            "authors": {
                "type": "integer",
                "description": "distinct authors"},
            "weight": {
                "type": "number",
                "description": "recency-weighted churn"}}},
    "coupling": {
        "type": "array",
        "description": ("up to 5 change-coupling partners at support 5 and confidence 0.5, "
        "strongest first; empty when none qualify; list_coupled_files has the "
        "repo-wide list"),
        "items": {
            "type": "object",
            "description": "a change-coupling partner",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "the coupled file"},
                "support": {
                    "type": "integer",
                    "description": "commits in which both files changed"},
                "confidence": {
                    "type": "number",
                    "description": ("the larger of support / commits(a) and support / "
                    "commits(b), 0 to 1")},
                "is_test": {
                    "type": "boolean",
                    "description": ("true when the partner is a test file: outside the scored "
                    "corpus, still the file the edit breaks")}}}},
    "duplication_twins": {
        "type": "array",
        "description": ("up to 10 near-duplicate functions at similarity 0.8, best first; "
        "empty is normal; list_duplicate_functions has the repo-wide pairs"),
        "items": {
            "type": "object",
            "description": "a near-duplicate function",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "repo-relative path of the twin"},
                "long_name": {
                    "type": "string",
                    "description": "the twin's long name"},
                "start": {
                    "type": "integer",
                    "description": "first line"},
                "end": {
                    "type": "integer",
                    "description": "last line"},
                "nloc": {
                    "type": "integer",
                    "description": "non-comment lines"},
                "similarity": {
                    "type": "number",
                    "description": "shared shingles over the smaller function's, 0 to 1"},
                "contained": {
                    "type": "boolean",
                    "description": ("true when the twin and this function nest in one file, "
                    "one defined inside the other")}}}}}


_EXPLAIN = {
    "path": {
        "type": "string",
        "description": "the file asked about"},
    "name": {
        "type": "string",
        "description": "the name argument as given"},
    "functions": {
        "type": "array",
        "description": "the functions name resolved to, in store order",
        "items": {
            "type": "object",
            "description": "one function the name resolved to",
            "properties": {
                "long_name": {
                    "type": "string",
                    "description": ("the resolved long name; several entries when name "
                    "matched by substring or the signature changed across "
                    "runs")},
                "history": {
                    "type": "array",
                    "description": "the score per run that measured the function, oldest first",
                    "items": {
                        "type": "object",
                        "description": "one run's measurement",
                        "properties": {
                            "run_id": {
                                "type": "integer",
                                "description": "the run"},
                            "kind": {
                                "type": "string",
                                "description": ("inventory, coverage, partial, verify, hook "
                                "or legacy"),
                                "enum": ("inventory", "coverage", "partial", "verify", "hook", "legacy")},
                            "commit": {
                                "type": "string",
                                "description": "the run's commit, full sha"},
                            "created_at": {
                                "type": "string",
                                "description": "UTC timestamp, ISO 8601"},
                            "ccn": {
                                "type": "integer",
                                "description": "complexity in that run"},
                            "cov": {
                                "type": ("number", "null"),
                                "description": (_COV_DESCRIPTION
                                                + "; null on an inventory run")},
                            "criterion": _CRITERION_SCHEMA,
                            "crap": {
                                "type": ("number", "null"),
                                "description": ("score: " + _CRAP_DESCRIPTION
                                                + "; null on an inventory run")},
                            "flag": {
                                "type": ("string", "null"),
                                "description": ("measured, untested, excluded, no-lane or "
                                "cc-only; null on an inventory-only run"),
                                "enum": (*_FLAGS, None)}}}},
                "ratchet_mark": {
                    "type": ("number", "null"),
                    "description": ("the committed ratchet mark, its own or the one a signature "
                    "edit carried to it (carried_from names its key), or null")},
                "carried_from": schema_of("explain --json", "functions[].carried_from"),
                "ratchet_mark_note": {
                    "type": "string",
                    "description": ("present only when the repo has no ratchet file, so null "
                    "means no file rather than no mark")},
                "uncovered_lines": {
                    "type": ("array", "null"),
                    "description": ("lines no test ran in the newest run; [] when fully "
                    "covered; null when no artifact could answer or the "
                    "function is not in the newest run"),
                    "items": {
                        "type": "integer"}},
                "uncovered_lines_note": {
                    "type": "string",
                    "description": "present only when uncovered_lines is null: the reason"},
                "commits": {
                    "type": ("array", "null"),
                    "description": ("with history true: up to 10 commits that touched the "
                    "span, newest first; null otherwise, and null with "
                    "commits_note when the function is not in the newest run"),
                    "items": {
                        "type": "object",
                        "description": "one commit",
                        "properties": {
                            "sha": {
                                "type": "string",
                                "description": "abbreviated sha"},
                            "date": {
                                "type": "string",
                                "description": "commit date, YYYY-MM-DD"},
                            "subject": {
                                "type": "string",
                                "description": "first line of the message"},
                            "body": {
                                "type": "string",
                                "description": "the rest of the message"}}}},
                "commits_note": {
                    "type": "string",
                    "description": "present only when commits is null for a reason: the reason"},
                "tests": {
                    "type": ("array", "null"),
                    "description": ("with tests true: test ids whose coverage context ran the "
                    "span; null when the lane recorded no contexts or the "
                    "function is not in the newest run"),
                    "items": {
                        "type": "string"}},
                "tests_note": {
                    "type": "string",
                    "description": ("present only when tests is null for want of contexts: "
                    "how to record them (dynamic_context = test_function and "
                    "a --show-contexts report)")}}}}}


_DOCTOR = {
    "problems": {
        "type": "array",
        "description": ("FAIL findings as sentences naming the fix, among them a vitest lane "
        "whose node_modules holds no coverage provider or no vitest, with the install line; "
        "non-empty is exit 1 with status fail"),
        "items": {
            "type": "string"}},
    "warnings": {
        "type": "array",
        "description": ("WARN findings: unmeasured directories, tracked files in a language no "
        "scope lists, scopes with a lane but no scoped_tests template, artifacts written "
        "outside .crapkit, lanes without results_artifact, a vitest coverage provider built "
        "for another vitest major, with the install line at vitest's; exit stays 0"),
        "items": {
            "type": "string"}},
    "versions": {
        "type": "object",
        "description": "the tools behind every number",
        "properties": {
            "crapkit": {
                "type": "string",
                "description": "crapkit version"},
            "lizard": {
                "type": ("string", "null"),
                "description": "lizard version, null when not importable (a FAIL)"},
            "python": {
                "type": "string",
                "description": "interpreter version"}}},
    "analysis_version": _ANALYSIS_VERSION_FULL,
    "resources": {
        "type": "object",
        "description": "effective resource policy; limits and estimates, not sampled utilization",
        "properties": {
            "available_cpus": {"type": "integer", "description": "CPUs visible to this process"},
            "cpu_probe": {"type": "string", "description": "CPU affinity or fallback probe used"},
            "requested_analysis_workers": {"type": "integer", "description": "configured per-pool ceiling; zero selects the default"},
            "shared_pool_limit": {"type": "integer", "description": "shared numbered pool slot ceiling"},
            "default_chunks_per_worker": {"type": "integer", "description": "chunk target used by automatic pool sizing"},
            "default_source_bytes_per_worker": {"type": ("integer", "null"), "description": "source-byte target for automatic spawn sizing; null for other start methods"},
            "pool_worker_limit": {"type": "integer", "description": "per-pool ceiling after CPU, memory and inherited limits"},
            "estimated_pool_memory_mb": {"type": "integer", "description": "estimated memory for the allowed worker count"},
            "inherited_analysis_workers": {"type": ("integer", "null"), "description": "valid inherited worker ceiling or null"},
            "memory_budget_mb": {"type": ("integer", "null"), "description": "inherited memory sizing hint or null"},
            "worker_memory_estimate_mb": {"type": "integer", "description": "memory estimate per analysis worker"},
            "memory_is_hard_limit": {"type": "boolean", "description": "false: memory policy sizes workers without an OS allocation limit"},
            "budget_directory": {"type": "string", "description": "coordination directory; status does not create it"},
            "serial_fallback": {"type": "boolean", "description": "busy slots allow serial work without waiting"},
            "coordination": {"type": "string", "description": "worker slot ownership scope"},
            "log_max_bytes": {"type": "integer", "description": "byte limit per current and backup lane log; zero is unlimited"},
            "test_retention_days": {"type": "integer", "description": "deprecated, always 0: crapkit applies no test evidence retention"},
            "test_retention_count": {"type": "integer", "description": "deprecated, always 0: crapkit applies no test evidence retention"}}},
    "store": {
        "type": "object",
        "description": "the run store",
        "properties": {
            "path": {
                "type": "string",
                "description": ".crapkit/crap.sqlite, repo-relative"},
            "present": {
                "type": "boolean",
                "description": "whether the store exists"},
            "size_bytes": {
                "type": "integer",
                "description": "its size, 0 on a fresh repo"}}},
    "newest_run": {
        "type": ("object", "null"),
        "description": "the newest run, or null when nothing has run",
        "properties": {
            "id": {
                "type": "integer",
                "description": "run id"},
            "kind": {
                "type": "string",
                "description": "run kind",
                "enum": ("inventory", "coverage", "partial", "verify", "hook", "legacy")},
            "verdict_ok": {
                "type": ("boolean", "null"),
                "description": "verify verdict, null on other kinds"}}},
    "lanes": {
        "type": "array",
        "description": "per declared lane",
        "items": {
            "type": "object",
            "description": "one declared lane",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "lane name"},
                "artifact": {
                    "type": "string",
                    "description": "coverage artifact path"},
                "artifact_present": {
                    "type": "boolean",
                    "description": "whether the artifact is on disk now"},
                "commit": {
                    "type": ("string", "null"),
                    "description": ("commit stamped on the artifact, null for a lane that "
                    "never ran")},
                "refusal": schema_of("doctor --json", "lanes[].refusal"),
                "seconds": {
                    "type": ("number", "null"),
                    "description": ("how long the lane took last time (its recorded stamp "
                                    "duration, or the JUnit report's wall seconds when "
                                    "unstamped); null when the duration is unknown")},
                "toolchain": {
                    **schema_of("doctor --json", "lanes[].toolchain"),
                    "properties": {
                        "name": schema_of("doctor --json", "lanes[].toolchain.name"),
                        "source": schema_of("doctor --json", "lanes[].toolchain.source")}}}}}}


_COUPLING = {
    "window_months": {
        "type": "integer",
        "description": ("months of git history the pairs were counted over, back from "
        "the commit date of HEAD (the config's churn_window_months)")},
    "pairs": {
        "type": "array",
        "description": ("pairs clearing both thresholds, ordered by support x confidence "
        "descending, at most 50"),
        "items": {
            "type": "object",
            "description": "one coupled pair",
            "properties": {
                "files": {
                    "type": "array",
                    "description": ("the two repo-relative paths, sorted; any path in the "
                    "history can appear, tests and docs included"),
                    "items": {
                        "type": "string"}},
                "support": {
                    "type": "integer",
                    "description": ("commits in which both files changed, commits over 30 "
                    "files excluded")},
                "confidence": {
                    "type": "number",
                    "description": ("the larger of support / commits(a) and support / "
                    "commits(b), 0 to 1, four decimals")}}}}}


_DUPLICATION = {
    "run_id": {
        "type": "integer",
        "description": "the newest run whose rows were compared"},
    "pairs": {
        "type": "array",
        "description": "pairs at or above similarity, best containment first, at most 50",
        "items": {
            "type": "object",
            "description": "one near-duplicate pair",
            "properties": {
                "similarity": {
                    "type": "number",
                    "description": ("shared shingles over the smaller function's shingles, 0 "
                    "to 1, four decimals")},
                "contained": {
                    "type": "boolean",
                    "description": ("always false here: pairs whose spans nest in one file "
                    "are dropped before ranking; kept so pairs and "
                    "get_function_brief's duplication_twins share one shape")},
                "functions": {
                    "type": "array",
                    "description": "the two functions of the pair",
                    "items": {
                        "type": "object",
                        "description": "one member",
                        "properties": {
                            "path": {
                                "type": "string",
                                "description": "repo-relative path"},
                            "long_name": {
                                "type": "string",
                                "description": "lizard long name"},
                            "start": {
                                "type": "integer",
                                "description": "first line"},
                            "end": {
                                "type": "integer",
                                "description": "last line"},
                            "nloc": {
                                "type": "integer",
                                "description": "non-comment lines"}}}}}}}}


_RATCHET_REPORT = {
    "open": {
        "type": "integer",
        "description": "marks open on disk, working tree included: an uncommitted seed counts"},
    "uncommitted": {
        "type": "integer",
        "description": ("marks the working tree and the newest committed ratchet file "
        "disagree on: added, repaid or tightened but not committed")},
    "dropped_total": {
        "type": "integer",
        "description": "marks repaid over the whole committed history"},
    "dropped_last_30d": {
        "type": "integer",
        "description": "marks repaid in the 30 days before anchor_ts"},
    "dropped_last_90d": {
        "type": "integer",
        "description": "marks repaid in the 90 days before anchor_ts"},
    "oldest": {
        "type": "array",
        "description": "up to 20 open marks, oldest first",
        "items": {
            "type": "object",
            "description": "one open mark",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "repo-relative path"},
                "long_name": {
                    "type": "string",
                    "description": "the marked function's long name"},
                "age_days": {
                    "type": "integer",
                    "description": "days the mark has stood, counted back from anchor_ts"}}}},
    "anchor_ts": {
        "type": "integer",
        "description": ("unix seconds of the newest commit that touched the ratchet file; "
        "every age and window counts back from here, never from the wall "
        "clock; 0 with no ratchet history")},
    "policy_violations": {
        "type": ("array", "null"),
        "description": ("null when no debt policy is configured, [] when the policy ran "
        "clean, else the findings as sentences"),
        "items": {
            "type": "string"}},
    "shallow": schema_of("ratchet report --json", "shallow")}


_RESCORE_GATE = {
    "baseline_run": {
        "type": "integer",
        "description": "id of the run whose coverage was reused; absent under --coverage"},
    "baseline_commit": {
        "type": "string",
        "description": "that run's commit, full sha; absent under --coverage"},
    "coverage_artifact": {
        "type": "string",
        "description": ("the coverage artifact rescore --coverage PATH read, as a path; present "
        "only under --coverage, in place of baseline_run and baseline_commit")},
    "note": {
        "type": "string",
        "description": ("fixed reminder of where coverage came from (the baseline run, or the "
        "--coverage artifact, whose crap sits at or above verify's) and that complexity is the "
        "working tree's")},
    "functions": {
        "type": "array",
        "description": "every function in the file, rescored",
        "items": {
            "type": "object",
            "description": "one rescored function",
            "properties": {
                "scope": {
                    "type": "string",
                    "description": "the scope that owns the file"},
                "path": {
                    "type": "string",
                    "description": "repo-relative path"},
                "function": {
                    "type": "string",
                    "description": "long name"},
                "start": {
                    "type": "integer",
                    "description": "first line"},
                "end": {
                    "type": "integer",
                    "description": "last line"},
                "ccn": {
                    "type": "integer",
                    "description": "complexity measured fresh from the working tree"},
                "cov": {
                    "type": ("number", "null"),
                    "description": ("from the baseline run, or the --coverage artifact: "
                                    + _COV_DESCRIPTION)},
                "criterion": _CRITERION_SCHEMA,
                "flag": {
                    "type": "string",
                    "description": ("measured, untested, excluded, no-lane or cc-only: whether a "
                    "lane artifact could measure this span"),
                    "enum": _FLAGS},
                "crap": {
                    "type": "number",
                    "description": ("score from fresh ccn and that cov: "
                                    + _CRAP_DESCRIPTION)},
                "remedy": _REMEDY,
                "occurrence": _OCCURRENCE,
                "stale_coverage": {
                    "type": "boolean",
                    "description": ("true when the coverage is the baseline run's and the "
                    "complexity the working tree's; false under --coverage, whose artifact "
                    "measured this tree")},
                "unmeasured": schema_of("rescore --gate --json",
                                        "functions[].unmeasured")}}},
    "gate": {
        "type": "object",
        "description": "the verdict block",
        "properties": {
            "ok": {
                "type": "boolean",
                "description": ("true when breaches and unread_files are empty; false is the "
                "verdict (CLI exit 6, or 3 when a file's name is not UTF-8), delivered as "
                "a normal result")},
            "judged": {
                "type": "integer",
                "description": ("functions the working tree changed since HEAD, an untracked "
                "file counted in full; 0 on an unchanged path")},
            "ceilings": {
                "type": "object",
                "properties": {},
                "additionalProperties": {"type": "integer"},
                "description": ("map of repo-relative path to the CRAP ceiling it was "
                "judged against: by ccn, or by measured CRAP under --coverage")},
            "breaches": {
                "type": "array",
                "description": "the failing functions; empty when ok",
                "items": {
                    "type": "object",
                    "description": ("one judged function over its ceiling, unmarked or "
                    "with its crap past its ratchet mark"),
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": "repo-relative path"},
                        "function": {
                            "type": "string",
                            "description": "long name"},
                        "start": {
                            "type": "integer",
                            "description": "first line"},
                        "ccn": {
                            "type": "integer",
                            "description": "fresh complexity"},
                        "cov": {
                            "type": ("number", "null"),
                            "description": ("from the baseline run, or the --coverage "
                                            "artifact: " + _COV_DESCRIPTION)},
                        "crap": {
                            "type": "number",
                            "description": "score: " + _CRAP_DESCRIPTION},
                        "remedy": _REMEDY,
                        "key_name": {
                            "type": "string",
                            "description": "the ratchet key form of the name"},
                        "ceiling": {
                            "type": "integer",
                            "description": "the ceiling it exceeds"},
                        "mark_ambiguity": schema_of("rescore --gate --json",
                                                    "gate.breaches[].mark_ambiguity")}}},
            "carried": {**schema_of("rescore --gate --json", "gate.carried"), "items": {
                "type": "object",
                "description": "one function a carried mark pardons",
                "properties": {name: schema_of("rescore --gate --json", f"gate.carried[].{name}")
                               for name in CARRIED_FIELDS}}},
            "untracked": {
                "type": "array",
                "description": "rescored paths git tracks nothing of, judged in full",
                "items": {
                    "type": "string"}},
            "unread_files": _unread_files_schema("rescore --gate --json",
                                                 "gate.unread_files")}}}


_CLAIMS = {
    "open": {
        "type": "integer",
        "description": "number of open claims"},
    "claims": {
        "type": "array",
        "description": "open claims, oldest first",
        "items": {
            "type": "object",
            "description": "one open claim",
            "properties": {
                "id": {
                    "type": "integer",
                    "description": "claim id"},
                "path": {
                    "type": "string",
                    "description": "repo-relative source file"},
                "long_name": {
                    "type": "string",
                    "description": "the function's long name"},
                "handle": {
                    "type": ("string", "null"),
                    "description": ("the short name it was handed out under: bare identifier "
                    "or (anonymous)#N; null on a claim taken before handles "
                    "existed")},
                "commit": {
                    "type": "string",
                    "description": "HEAD when the claim was taken, not the run's commit"},
                "created_at": {
                    "type": "string",
                    "description": "UTC timestamp, ISO 8601"}}}}}


# The payloads only the CLI prints, and the CLI variants of the ones above.


def _strings(description: str) -> dict:
    return {"type": "array", "description": description, "items": {"type": "string"}}


def _added_strings(payload: str, key: str) -> dict:
    """An added field whose value is a list of strings."""
    return {**schema_of(payload, key), "items": {"type": "string"}}


def _run_summary(payload: str) -> dict:
    """What inventory --json prints, and coverage --json prints under the same keys."""
    return {
        "run_id": {"type": "integer", "description": "the run this command wrote"},
        "commit": {"type": "string", "description": "the commit the run measured, full sha"},
        "db": {"type": "string", "description": "absolute path of the snapshot store"},
        "files": {"type": "integer", "description": "source files in the scored corpus"},
        "functions": {"type": "integer", "description": "functions in the scored corpus"},
        "cache_hits": {"type": "integer",
                       "description": "files served from the content-hash analysis cache"},
        "skipped_max_bytes": {"type": "integer",
                              "description": "files [exclude] max_file_bytes left out"},
        "empty_scopes": {**schema_of(payload, "empty_scopes"), "additionalProperties": {
            "type": "integer",
            "description": "the files the scope claims, 0 when it claims none"}},
        "unreadable_names": _added_strings(payload, "unreadable_names")}


def _count(description: str) -> dict:
    return {"type": "integer", "description": description}


_INVENTORY = _run_summary("inventory --json")

_COVERAGE = {
    **_run_summary("coverage --json"),
    "kind": {"type": "string", "enum": ("coverage", "partial", "held_out"),
             "description": ("coverage for a full run, partial when a lane was skipped (--lane) "
                             "or failed; a partial run is never a baseline; held_out when "
                             "--lane named a held-out lane, failed or not, which no agent "
                             "reader reads")},
    "measured": _count("functions flagged measured; the five flag counts sum to functions"),
    "untested": _count("functions flagged untested"),
    "excluded": _count("functions flagged excluded: a lane's artifact measured the file and was "
                       "told to leave the function out"),
    "no_lane": _count("functions flagged no-lane: no lane covers their scope"),
    "cc_only": _count("functions flagged cc-only: their scope asks for no coverage"),
    "over_target": _count("functions over their scope's ceiling, counted over the scopes this "
                          "run measured"),
    "crap_load": {"type": "number",
                  "description": ("sum of crap over the functions over_target is counted over, "
                                  "two decimals")},
    "grade": {"type": ("string", "null"), "enum": ("A+", "A", "B", "C", "D", "F", None),
              "description": ("the letter for over-ceiling density over the same functions; A+ "
                              "only at zero; null when no function was judged")},
    "by_scope": {
        "type": "object", "description": "scope name to that scope's totals and grade",
        "additionalProperties": {
            "type": "object", "description": "one scope's totals",
            "properties": {
                "functions": _count("functions scored in the scope"),
                "over_target": _count("of those, over the scope's ceiling"),
                "crap_load": {"type": "number", "description": "sum of crap over the scope"},
                "grade": {"type": "string", "description": "the scope's letter"},
                **_SCOPE_COVERAGE_FIELDS}}},
    "lanes": {
        "type": "object", "description": "lane name to the provenance of each lane that succeeded",
        "additionalProperties": {
            "type": "object", "description": "what the lane's artifacts were",
            "properties": {
                "artifact_sha256": {"type": "string",
                                    "description": "digest of the coverage artifact read"},
                "exit_code": {"type": ("integer", "null"),
                              "description": "the command's exit code; null when the artifact "
                                             "was reused"},
                "parser": {"type": "string", "description": "the artifact parser"},
                "scopes": _strings("the scopes the lane measures"),
                "results_artifact_sha256": {
                    "type": ("string", "null"),
                    "description": "digest of the junit read; null when the lane recorded no "
                                   "readable results"},
                "failures": {
                    "type": ("array", "null"),
                    "description": "the failing test ids the junit names; [] when none failed; "
                                   "null when the lane recorded no readable results",
                    "items": {"type": "string"}},
                "tests_total": {
                    "type": ("integer", "null"),
                    "description": "tests the junit counts; null when the lane recorded no "
                                   "readable results"},
                "tests_skipped": {
                    "type": ("integer", "null"),
                    "description": "tests it counts skipped; null when the lane recorded no "
                                   "readable results"},
                "rerun_reason": {"type": "string",
                                 "description": ("under --reuse-unchanged: empty when the "
                                                 "artifact was reused, else why the lane "
                                                 "reran")},
                **_lane_verdict_schema("coverage --json")}}},
    "lane_failures": {
        "type": "object",
        "description": ("lane name to failure text for each lane that produced no artifact or "
                        "one reaching none of its scopes' paths; non-empty makes the run partial"),
        "additionalProperties": {"type": "string", "description": "the failure, plain text"}},
    "unmeasured_scopes": _strings("scopes a declared lane measures that no succeeding lane "
                                  "reached this run, in declaration order; [] on a full run"),
    "dirty": schema_of("coverage --json", "dirty"),
    "ceilings": {
        "type": "object",
        "description": ("the ceilings in force: default (the [crapkit] target) and each scope "
                        "whose own target differs from it"),
        "additionalProperties": {"type": "integer", "description": "the ceiling"}}}

_FINDING_PATH = {"type": "string", "description": "repo-relative path"}
# A gate_violation's own fields, which an overridden gate violation carries
# too; an overridden crossing carries the crossing's.
_GATE_FIELDS = {
    "long_name": {"type": "string", "description": "the function's long name"},
    "start": {"type": "integer", "description": "first line"},
    "ccn": {"type": "integer", "description": "the complexity the gate judged"},
    "cov": {"type": ("number", "null"),
            "description": "coverage this run measured, 0.0 to 1.0; null when nothing measured the row"},
    "crap": {"type": "number", "description": "the score"},
    "remedy": _REMEDY,
    "key_name": {"type": "string",
                 "description": ("the ratchet key: long_name, or long_name#2 for the second "
                                 "function the file gives that name")}}

# Each kind's own fields on a findings item, beside the six every item carries.
_FINDING_FIELDS = {
    "path": {"type": "string",
             "description": ("repo-relative path of the item's file, each byte that is not UTF-8 "
                             "spelled \\xNN; every kind but new_failure")},
    "scope": {"type": "string",
              "description": "unreadable_name: the declared scope that takes the file"},
    "reason": {"type": ["string", "null"],
               "description": ("unread_file: the reader's refusal, naming the line and what to "
                               "change; unreadable_name: the sentence naming the file, its scope "
                               "and the git mv rename to a UTF-8 name; added_mark: why the mark "
                               "was added, null until recorded")},
    **_GATE_FIELDS,
    "recorded": {"type": "number", "description": "ratchet_regression: the mark"},
    "fresh_crap": {"type": "number",
                   "description": "ratchet_regression and changed_function: the score this run measured"},
    "baseline_crap": {"type": ["number", "null"],
                      "description": ("crossing: the score in the baseline run, at or under the ceiling; "
                                      "changed_function: the score in the baseline run, null for a "
                                      "function no baseline row pairs with")},
    "status": {"type": "string",
               "description": ("changed_function: new, improved, worse or same, baseline_crap "
                               "against fresh_crap at the 4 places a mark holds")},
    "tests_dropped": {"type": ["integer", "null"],
                      "description": ("crossing: the baseline's test count for the function's "
                                      "lane minus this run's; null when either run counted none")},
    "test": {"type": "string",
             "description": "new_failure: the test id that fails now and passed in the baseline"},
    "line": {"type": ["integer", "null"],
             "description": ("diff_uncovered: the changed line no test ran; suppression: the added "
                             "line that holds the comment, null for a coverage-setting edit")},
    "marker": {"type": "string",
               "description": ("suppression: the comment as matched (a coverage.py pragma or an "
                               "istanbul, c8 or v8 ignore), or for a setting edit: added, changed, "
                               "removed or unreadable")},
    "text": {"type": "string",
             "description": ("suppression: the whole added line (each byte that is not UTF-8 shown "
                             "as U+FFFD), or for a setting edit its new value or why the file "
                             "could not be read")},
    "setting": {"type": ["string", "null"],
                "description": ("suppression: the coverage setting an edit changed, or the file "
                                "path when a side could not be read; null for a comment")},
    "ccn_max": {"type": "integer",
                "description": "ccn_limit: the scope's maximum CCN limit that the function exceeded"},
    "coverage_min": {"type": "number",
                     "description": ("coverage_limit: the scope's minimum coverage percentage "
                                     "that the function fell below")},
    "held_at_baseline": {"type": "boolean",
                         "description": ("added_mark: true when the baseline commit's tree "
                                         "already held the function under the current languages "
                                         "and extensions, false for a function added since")},
    **{key: schema_of("verify --json", f"findings[].{key}")
       for key in ("mark_ambiguity", "carried_from", "mark")}}
_FINDING = {
    "type": "object",
    "description": ("one finding: kind, fails, exit_code, overridable, dirty and rule, then its "
                    "kind's own fields (gate_violation: path, long_name, start, ccn, cov, crap, "
                    "remedy, key_name, mark_ambiguity; ccn_limit: path, long_name, start, ccn, "
                    "ccn_max, cov, crap, key_name; coverage_limit: path, long_name, start, ccn, "
                    "cov, coverage_min, crap, key_name; unread_file: path, reason; "
                    "ratchet_regression: path, long_name, recorded, fresh_crap, carried_from; "
                    "crossing: path, long_name, key_name, start, baseline_crap, crap, ccn, cov, "
                    "tests_dropped; new_failure: "
                    "test; diff_uncovered: path, line; unreadable_name: path, scope, reason; "
                    "overridden: the fields of the gate_violation, ccn_limit, coverage_limit or "
                    "crossing it granted; "
                    "carried: path, long_name, key_name, carried_from, mark; suppression: path, "
                    "line, marker, text, setting; added_mark: path, long_name, key_name, mark, "
                    "held_at_baseline, reason; changed_function: "
                    "path, long_name, key_name, start, baseline_crap, fresh_crap, status)"),
    "properties": {
        **{key: schema_of("verify --json", f"findings[].{key}")
           for key in ("kind", "fails", "exit_code", "overridable", "dirty", "rule")},
        **_FINDING_FIELDS}}

_VERIFY = {
    "ok": {"type": "boolean",
           "description": ("the verdict after allowed overrides and flake retests; it agrees "
                           "with the stored run and the exit code")},
    "run_id": {"type": ("integer", "null"),
               "description": ("the run this verify wrote; null when it stopped before any lane "
                               "ran, on a file a scope takes whose name is not UTF-8")},
    "findings": {**schema_of("verify --json", "findings"), "items": _FINDING},
    "counts": {**schema_of("verify --json", "counts"), "properties": {
        key: schema_of("verify --json", f"counts.{key}")
        for key in ("diff_uncovered_count", "diff_uncovered_max")}},
    "baseline_run": {"type": "integer", "description": "the run it was measured against"},
    "baseline_commit": {"type": "string", "description": "that run's commit, full sha"},
    "commit": {"type": "string", "description": "the commit the verified tree is at"},
    "changed_files": _count("files in the diff being judged"),
    "changed_paths": _added_strings("verify --json", "changed_paths"),
    "dirty_failures": _strings("the new failures whose test id names a file with uncommitted "
                               "edits"),
    "forgiven_failures": _strings("test ids the fresh run and the baseline both failed"),
    "retried_passes": _strings("new failures that passed their flake retry"),
    "unmarked_over_target": _count("functions over their ceiling that carry no ratchet mark"),
    "committed_findings": _count("findings whose file is clean"),
    "dirty_findings": _count("findings whose file has uncommitted edits"),
    "tool_versions": {
        "type": "object", "description": "the metric identity behind the numbers",
        "properties": {
            "crapkit": {"type": "string", "description": "crapkit version"},
            "lizard": {"type": "string", "description": "lizard version"},
            "analysis_version": {"type": "string",
                                 "description": ("the revision of the analysis tables, as a "
                                                 "string")}}},
    "ratchet_sha256": {"type": ("string", "null"),
                       "description": ("digest of the marks file on the tree as read; null when "
                                       "the tree has none")},
    "ratchet_source": schema_of("verify --json", "ratchet_source"),
    "ratchet_source_commit": schema_of("verify --json", "ratchet_source_commit"),
    "ratchet_source_sha256": schema_of("verify --json", "ratchet_source_sha256"),
    "ratchet_changes": {
        "type": ("object", "null"),
        "description": "what this run's tighten did to the marks file; null when it wrote nothing",
        "properties": {"dropped": _count("marks whose function is now at or under its ceiling"),
                       "tightened": _count("marks that fell"),
                       "rekeyed": schema_of("verify --json", "ratchet_changes.rekeyed")}},
    "lanes": _verify_lanes_schema(),
    "lanes_without_results": _added_strings("verify --json", "lanes_without_results"),
    "lanes_without_baseline_results": _added_strings("verify --json",
                                                     "lanes_without_baseline_results"),
    "unreadable_names": _added_strings("verify --json", "unreadable_names"),
    "untracked_in_scope": _added_strings("verify --json", "untracked_in_scope")}

_MUTATE = {
    "mutants": _count("mutants run, after --max-mutants"),
    "killed": _count("mutants the suite failed on or timed out on, timed_out included; no_verdict excluded"),
    "survived": _count("mutants the suite passed on; killed + survived + no_verdict is mutants"),
    "timed_out": schema_of("mutate --json", "timed_out"),
    "no_verdict": schema_of("mutate --json", "no_verdict"),
    "survivors": {
        "type": "array", "description": "each mutant the suite passed on",
        "items": {"type": "object", "description": "one surviving mutant",
                  "properties": {
                      "path": _FINDING_PATH,
                      "line": {"type": "integer", "description": "the mutated line, 1-based"},
                      "op": {"type": "string", "description": "the flip, as `a -> b`"},
                      "original": {"type": "string", "description": "the line as written"},
                      "mutated": {"type": "string", "description": "the line as mutated"}}}},
    "outside_corpus": _strings("the paths asked about that the scored corpus does not hold, "
                               "sorted; they grew no mutants")}

_VERSION = {
    **{key: schema_of(VERSION, key) for key in ("version", "commit", "dirty", "released")},
    "analysis_version": _ANALYSIS_VERSION_FULL}

_ERROR = {
    "error": {
        "type": "object", "description": "why the command died; present only when the command raised",
        "properties": {
            "kind": {"type": "string", "enum": ("state", "config", "git", "tool", "internal"),
                     "description": "state (1), config (3), git (4), tool (5) or internal (5)"},
            "message": {"type": "string",
                        "description": "the stderr line without its `crapkit: ` prefix"},
            "unread_files": {
                **schema_of(ERROR_OBJECT, "error.unread_files"),
                "items": {"type": "object", "description": "one file refused for its name",
                          "properties": {name: schema_of(ERROR_OBJECT,
                                                         f"error.unread_files[].{name}")
                                         for name in ("path", "reason", "dirty")}}}}}}

_OVERRIDES = {
    "overrides": {
        "type": "array", "description": "every override the store holds, oldest first",
        "items": {"type": "object", "description": "one exempted gate violation",
                  "properties": {
                      "run_id": {"type": "integer", "description": "the verify run it passed"},
                      "commit": {"type": "string", "description": "that run's commit"},
                      "created_at": {"type": "string", "description": "UTC timestamp, ISO 8601"},
                      "path": _FINDING_PATH,
                      "function": {"type": "string", "description": "the function's long name"},
                      "crap": {"type": "number", "description": "the score it was exempted at"},
                      "reason": {"type": "string",
                                 "description": "the --override reason"}}}}}

_RUNS_PRUNE = {
    "pruned_runs": _count("runs deleted"),
    "kept_runs": _count("runs kept"),
    "freed_bytes": _count("bytes the VACUUM gave back")}

_CLAIMS_RELEASE = {"released": _count("claims this call closed")}

_CLEAN = {
    "dry_run": {"type": "boolean", "description": "true under --dry-run: nothing was removed"},
    "test_runs": {
        "type": "object",
        "description": "kept so readers keep every key; clean applies no test evidence retention",
        "properties": {status: _strings("always empty")
                       for status in ("removed", "planned", "active", "unproven", "changed")}},
    "temporary_mutations": {
        "type": "array", "description": "each temporary mutation checkout clean looked at",
        "items": {"type": "object", "description": "one checkout",
                  "properties": {
                      "path": {"type": "string", "description": "the checkout"},
                      "status": {"type": "string",
                                 "enum": ("recovered", "planned", "active", "unproven", "failed"),
                                 "description": ("recovered, planned, active, unproven or "
                                                 "failed; a failed recovery exits 1")},
                      "reason": {"type": "string", "description": "why it has that status"}}}}}

# rescore without --gate prints the rows and no verdict.
_RESCORE = {**{key: value for key, value in _RESCORE_GATE.items() if key != "gate"},
            "functions": {**_RESCORE_GATE["functions"], "items": {
                **_RESCORE_GATE["functions"]["items"], "properties": {
                    **_RESCORE_GATE["functions"]["items"]["properties"],
                    "unmeasured": schema_of("rescore --json", "functions[].unmeasured")}}}}

_WORKLIST_BATCHES = {
    **_WORKLIST,
    "scored_changes": schema_of("worklist --batches --json", "scored_changes"),
    "commands": _refresh_commands("worklist --batches --json"),
    "shallow": schema_of("worklist --batches --json", "shallow"),
    "lanes": _lanes_schema("worklist --batches --json"),
    "batches": {
        "type": "array",
        "description": ("the active list split into batches that share no file, co-changing "
                        "files kept together: one per agent session"),
        "items": {"type": "object", "description": "one batch",
                  "properties": {
                      "entries": {"type": "array", "items": _WORKLIST_ITEM,
                                  "description": "the batch's functions, ranked"},
                      "files": _strings("the files those functions sit in")}}}}

_BRIEF_BATCH = {
    "run_id": _BRIEF["run_id"],
    "commit": _BRIEF["commit"],
    "stale": _STALE,
    "scored_changes": schema_of("brief --batch", "scored_changes"),
    "shallow": schema_of("brief --batch", "shallow"),
    "commands": _refresh_commands("brief --batch"),
    "skipped_claimed": _count("queue rows an open claim hid; present only when one did"),
    "packets": {
        "type": "array",
        "description": "one brief per queue item, in queue order",
        "items": {"type": "object", "description": "one function's brief, as brief --json has it",
                  "properties": {
                      **_BRIEF,
                      **{key: schema_of("brief --batch", f"packets[].{key}")
                         for key in ("shallow", "scored_changes", "unmeasured")}}}}}


_STEP_DELIVERY_STATES = ("fresh", "moved", "unknown", "expired", "none", "dropped")

_STEP_COVERAGE = {
    "tree": {"type": "string",
             "description": "git tree sha of the working-tree snapshot measured; empty string when delivery is none"},
    "commit": {"type": "string",
               "description": "git commit sha of the unreferenced snapshot written on top of parent; empty string when delivery is none"},
    "parent": {"type": "string",
               "description": "HEAD commit sha the step diff was taken against; empty string when delivery is none"},
    "requested_at": schema_of("step-coverage --json", "requested_at"),
    "deadline": schema_of("step-coverage --json", "deadline"),
    "delivery": {**schema_of("step-coverage --json", "delivery"), "enum": _STEP_DELIVERY_STATES},
    "moved_files": {**schema_of("step-coverage --json", "moved_files"),
                    "items": {"type": "string", "description": "repo-relative path of a moved file"}},
    "git_error": schema_of("step-coverage --json", "git_error"),
    "reused": schema_of("step-coverage --json", "reused"),
    "scopes": {
        "type": "array",
        "description": "each scope whose [crapkit.step_coverage] template ran, in scope order",
        "items": {
            "type": "object",
            "description": "one scope's template run",
            "properties": {
                "scope": {"type": "string", "description": "scope name"},
                "lane": {"type": "string",
                         "description": "first visible lane claiming the scope, whose launch spec and format were used"},
                "runner_exit": {"type": "integer",
                                "description": "template process exit code; any nonzero exit makes the command exit 1 with status fail"},
                "seconds": {"type": "number",
                            "description": "wall seconds the template ran"}}}},
    "functions": {
        "type": "array",
        "description": "one item per function a changed line touches, ordered by path then line",
        "items": {
            "type": "object",
            "description": "one touched function scored from the step's artifact",
            "properties": {
                "path": _FINDING_PATH,
                "function": {"type": "string", "description": "the function's long name"},
                "line": {"type": "integer", "description": "1-based start line of the function"},
                "ccn": {"type": "integer", "description": "cyclomatic complexity in the step snapshot"},
                "crap": {"type": "number", "description": _CRAP_DESCRIPTION},
                "cov": {"type": "number",
                        "description": ("measured coverage ratio in [0, 1]; 0.0 when no test loaded "
                                        "the file (never null: every measured scope has a visible lane)")},
                "uncovered_changed_lines": {
                    "type": "array",
                    "description": "changed lines inside the function's span that the artifact lists missing",
                    "items": {"type": "integer", "description": "1-based line number"}},
                "loaded": {"type": "boolean",
                           "description": "false when the artifact ran no line in this file (no test loaded it)"},
                "remedy": _REMEDY}}},
    "unread_files": {
        "type": "array",
        "description": "changed files in a measured scope that no reader could read",
        "items": {
            "type": "object",
            "description": "one changed file no reader could read",
            "properties": {
                "path": {"type": "string", "description": _UNREAD_PATH},
                "reason": {"type": "string", "description": _UNREAD_REASON},
                "dirty": {"type": "boolean",
                          "description": "always true: a step's files are uncommitted edits"}}}},
    "writes_run": {"type": "boolean",
                   "description": "always false: step-coverage is advisory and writes no run"},
}

_STEP_FILE = {
    "type": "object",
    "description": "one path the step considered under this config root",
    "properties": {
        "path": {"type": "string",
                 "description": ("root-relative path of the file, each byte that is not UTF-8 "
                                 "spelled \\xNN")},
        "scope": {"type": ("string", "null"),
                  "description": "the configured scope that claims the file; null when skipped"},
        "ceiling": {"type": ("integer", "null"),
                    "description": "the scope's CRAP ceiling; null when skipped"},
        "state": {"type": "string",
                  "enum": ("judged", "unread", "unreadable_name", "skipped"),
                  "description": "judged, unread, unreadable_name or skipped"},
        "reason": {"type": ("string", "null"),
                   "description": ("why the file went unjudged or skipped (reader refusal, git "
                                   "error, rename sentence, unscoped or deleted); null when judged")}}}

_STEP_WAS = {
    "type": ("object", "null"),
    "description": ("the ccn and 1-based step ordinal last recorded for this function in the "
                    "session; null when new"),
    "properties": {
        "ccn": {"type": "integer", "description": "cyclomatic complexity last recorded for this function"},
        "step": {"type": "integer", "description": "1-based step ordinal when that ccn was last recorded"},
    },
}

_STEP_HISTORY = {
    "type": "object",
    "description": "step-relative history of this function in the session",
    "properties": {
        "status": {"type": "string",
                   "enum": ("new", "changed", "same", "back_under"),
                   "description": ("new on first appearance, changed when ccn moved, same when ccn "
                                   "matches the previous step, or back_under once when a previously "
                                   "over-ceiling function drops back under")},
        "was": _STEP_WAS,
    },
}

_STEP_CRAP_BOUNDS = {
    "type": ("object", "null"),
    "description": ("CRAP range from ccn alone (low at 100% coverage, high at 0% coverage) when "
                    "neither a fresh step-coverage answer nor last-run coverage covers this "
                    "function; null when crap is known"),
    "properties": {
        "low": {"type": "number", "description": "lowest possible CRAP (ccn at 100% coverage)"},
        "high": {"type": "number",
                 "description": ("highest possible CRAP (untested CRAP at 0% coverage, or ccn in "
                                 "a cc-only scope)")},
    },
}

_STEP_FUNCTION = {
    "type": "object",
    "description": "one changed function the gate reported on a judged file",
    "properties": {
        "path": _FINDING_PATH,
        "line": {"type": "integer", "description": "1-based start line of the function"},
        "handle": {"type": "string",
                   "description": "the function's ratchet key name (#N for a twin)"},
        "ccn": {"type": "integer", "description": "cyclomatic complexity of the function"},
        "crap": {"type": ("number", "null"),
                 "description": ("CRAP from a fresh step-coverage answer or computed from fresh "
                                 "ccn over the last trusted run's coverage; null when neither "
                                 "covers this function")},
        "cov": {"type": ("number", "null"),
                "description": ("coverage (0.0 to 1.0) from a fresh step-coverage answer or the "
                                "last trusted run; null when neither covers this function")},
        "crap_bounds": _STEP_CRAP_BOUNDS,
        "uncovered_changed_lines": {
            "type": "array",
            "items": {"type": "integer"},
            "description": ("present when coverage_source is step and the fresh step-coverage "
                            "answer measured this function: 1-based changed line numbers inside "
                            "the function that no test ran; [] when every changed line ran"),
        },
        "loaded": {
            "type": "boolean",
            "description": ("present when coverage_source is step and the fresh step-coverage "
                            "answer measured this function: false when no test loaded its file"),
        },
        "ccn_max": {
            "type": "integer",
            "description": ("present on a ccn_limit finding: the scope's maximum CCN limit that "
                            "the function exceeded"),
        },
        "finding": {"type": "string",
                    "enum": ("over_ceiling", "ccn_limit", "marked_rise", "unproven_rise", "carried", "back_under"),
                    "description": "over_ceiling, ccn_limit, marked_rise, unproven_rise, carried or back_under"},
        "mark": {"type": ("number", "null"),
                 "description": "the ratchet mark covering this function; null for over_ceiling"},
        "base_ccn": {"type": ("integer", "null"),
                     "description": ("the function's ccn at HEAD for an unproven_rise; null when "
                                     "new at HEAD or for other findings")},
        "carried_from": {"type": ("string", "null"),
                         "description": ("the key a carried mark was recorded under before a "
                                         "signature edit; null when the mark is under the "
                                         "function's own key or absent")},
        "mark_ambiguity": {"type": ("string", "null"), "description": _AMBIGUITY},
        "history": _STEP_HISTORY}}

_STEP_ANSWER = {
    "type": "object",
    "description": ("present when a judged root declares a [crapkit.step_coverage] template: "
                    "delivery verdict from step_coverage.last_answer; omitted otherwise"),
    "properties": {
        "state": {"type": "string",
                  "enum": ("fresh", "moved", "unknown", "expired", "none"),
                  "description": ("delivery state of the last recorded step-coverage answer: "
                                  "fresh, moved, unknown, expired or none")},
        "moved_files": {"type": "array",
                        "items": {"type": "string"},
                        "description": ("present when state is moved: recorded step files whose "
                                        "bytes on disk differ from the measured tree")},
        "git_error": {"type": "string",
                      "description": ("present when state is unknown: git's error message while "
                                      "checking whether the measured files moved")},
    },
}

_STEP_COMMANDS = {
    "type": "object",
    "description": ("present when a judged root declares a [crapkit.step_coverage] template: "
                    "commands the session can run next; omitted otherwise"),
    "properties": {
        "step_coverage": {"type": "string",
                          "description": ("the `crapkit step-coverage` command spelled through "
                                          "the active invocation (invocation._self)")},
    },
}

_STEP = {
    "event": {"type": "string", "enum": ("start", "end", "stop"),
              "description": "the step event kind: start, end or stop"},
    "notice": {"type": ("string", "null"),
               "description": ("present on start events: short session notice (within 600 bytes) "
                               "built from crapkit.toml alone, or null when no config exists or "
                               "session_notice is false; omitted on end and stop")},
    "session": {"type": ("string", "null"),
                "description": "session identifier passed with --session; null when omitted"},
    "step": {"type": ("integer", "null"),
             "description": ("1-based ordinal of this step in the session; null when no usable "
                             "session id was given or no config root was judged")},
    "outcome": {"type": "string", "enum": ("silent", "advice", "unjudged"),
                "description": ("silent when there is nothing to advise, advice when a changed "
                                "function needs attention, unjudged when a changed file could not "
                                "be read or diffed")},
    "coverage_source": {"type": "string", "enum": ("step", "last_run", "none"),
                        "description": ("step when coverage came from a fresh [crapkit.step_coverage] "
                                        "answer, last_run when overlaid from the store's newest "
                                        "trusted run, or none when neither was available")},
    "step_answer": _STEP_ANSWER,
    "commands": _STEP_COMMANDS,
    "store": {"type": ("string", "null"),
              "enum": ("missing", "needs-migration", "unreadable", None),
              "description": ("StoreUnavailable reason (missing, needs-migration or unreadable) "
                              "when the read-only store open failed; null otherwise")},
    "cap_bytes": {"type": "integer",
                  "description": "byte cap (2000) the step packet text renderer enforces"},
    "omitted_files": {"type": "integer",
                      "description": ("present when the 25-file tree-walk or stop cap left "
                                      "additional changed files unjudged: count of those "
                                      "omitted files; omitted when 0")},
    "roots": {
        "type": "array",
        "description": "each config root whose files this step considered, in path order",
        "items": {
            "type": "object",
            "description": "one config root and its judged files and function findings",
            "properties": {
                "root": {"type": "string", "description": "directory holding the crapkit.toml"},
                "files": {"type": "array", "items": _STEP_FILE,
                          "description": "files considered under this root"},
                "functions": {"type": "array", "items": _STEP_FUNCTION,
                              "description": "changed functions reported under this root"}}}}}

# Every agent JSON payload by the command that prints it. Each inherits the
# schema 2 envelope (schema, status, exit) here, so a payload declared later
# carries those rows with no edit.
_RAW_PAYLOADS: dict[str, dict] = {
    "next-item": _NEXT_ITEM,
    "worklist --json": _WORKLIST,
    "worklist --batches --json": _WORKLIST_BATCHES,
    "brief --json": _BRIEF,
    "brief --batch": _BRIEF_BATCH,
    "explain --json": _EXPLAIN,
    "runs --json": _RUNS,
    "runs prune --json": _RUNS_PRUNE,
    "trend --json": _TREND,
    "overrides --json": _OVERRIDES,
    "claims --json": _CLAIMS,
    "claims release --json": _CLAIMS_RELEASE,
    "coupling --json": _COUPLING,
    "duplication --json": _DUPLICATION,
    "ratchet report --json": _RATCHET_REPORT,
    "rescore --json": _RESCORE,
    "rescore --gate --json": _RESCORE_GATE,
    "inventory --json": _INVENTORY,
    "coverage --json": _COVERAGE,
    "verify --json": _VERIFY,
    "doctor --json": _DOCTOR,
    "clean --json": _CLEAN,
    "mutate --json": _MUTATE,
    "step --json": _STEP,
    "step-coverage --json": _STEP_COVERAGE,
    "step-coverage --last --json": _STEP_COVERAGE,
    VERSION: _VERSION,
    ERROR_OBJECT: _ERROR,
}

PAYLOADS: dict[str, dict] = {name: {**_ENVELOPE, **props} for name, props in _RAW_PAYLOADS.items()}


def output_schema(payload: str) -> dict:
    """Output schema properties for an MCP tool: its payload plus the error envelope key."""
    return {**PAYLOADS[payload], "error": _ERROR["error"]}


class SchemaChange(NamedTuple):
    payload: str
    key: str
    summary: str


# Register of schema 2's breaking changes of meaning, one entry per (payload, key)
# with the docs/upgrading.md row that explains it. "*" names every declared payload.
CHANGED_IN_2: tuple[SchemaChange, ...] = (
    SchemaChange("*", "schema", "bumped from 1 to 2 on every JSON payload"),
    SchemaChange("*", "status", "added on every JSON payload: ok, fail or error"),
    SchemaChange("*", "exit", "added on every JSON payload: process exit code"),
    SchemaChange(ERROR_OBJECT, "error.exit", "moved from inside error to top-level exit"),
    SchemaChange("doctor --json", "problems",
                 "non-empty FAIL findings stamp status fail at exit 1 and check_config answers isError false"),
    SchemaChange("coverage --json", "grade",
                 "null when no function was judged, where schema 1 printed A+"),
    SchemaChange("*", "cov",
                 "null when nothing measured the row, where schema 1 printed 0.0"),
    SchemaChange("next-item", "est_uncovered_paths",
                 "null when nothing measured the row, where schema 1 printed ccn"),
    SchemaChange("brief --json", "est_uncovered_paths",
                 "null when nothing measured the row, where schema 1 printed ccn"),
    SchemaChange("*", "remedy",
                 "run-coverage where add-tests rested on an unmeasured row a coverage run would measure"),
    SchemaChange("mutate --json", "killed",
                 "excludes exit-5 no-verdict mutants; killed + survived + no_verdict equals mutants"),
    SchemaChange("mutate --json", "no_verdict",
                 "counted outside killed and outside the printed kill rate"),
    SchemaChange("next-item", "stale",
                 "true when a scored file's content differs from the run's, false when none does, "
                 "null when unknown (where schema 1 compared the run's commit with HEAD)"),
    SchemaChange("brief --json", "stale",
                 "true when a scored file's content differs from the run's, false when none does, "
                 "null when unknown (where schema 1 compared the run's commit with HEAD)"),
    SchemaChange("brief --batch", "stale",
                 "true when a scored file's content differs from the run's, false when none does, "
                 "null when unknown (where schema 1 compared the run's commit with HEAD)"),
    SchemaChange("worklist --json", "stale",
                 "true when a scored file's content differs from the run's, false when none does, "
                 "null when unknown (where schema 1 compared the run's commit with HEAD)"),
    SchemaChange("worklist --batches --json", "stale",
                 "true when a scored file's content differs from the run's, false when none does, "
                 "null when unknown (where schema 1 compared the run's commit with HEAD)"),
    SchemaChange("doctor --json", "analysis_version",
                 "now {languages: {language: number}, readers: {parser: number}}, where schema 1 printed one integer"),
    SchemaChange("brief --json", "analysis_version",
                 "now {languages: {language: number}, readers: {parser: number}} narrowed to the row's language(s) and lane reader, where schema 1 printed one integer"),
    SchemaChange("brief --batch", "analysis_version",
                 "now {languages: {language: number}, readers: {parser: number}} narrowed to each row's language(s) and lane reader, where schema 1 printed one integer"),
    SchemaChange(VERSION, "analysis_version",
                 "now {languages: {language: number}, readers: {parser: number}}, where schema 1 printed one integer"),
    SchemaChange("coverage --json", "lanes.*.tests_total",
                 "always present; null when the lane recorded no readable junit, where schema 1 omitted the key"),
    SchemaChange("coverage --json", "lanes.*.tests_skipped",
                 "always present; null when the lane recorded no readable junit, where schema 1 omitted the key"),
    SchemaChange("coverage --json", "lanes.*.failures",
                 "always present; null when the lane recorded no readable junit, where schema 1 omitted the key"),
    SchemaChange("coverage --json", "lanes.*.results_artifact_sha256",
                 "always present; null when the lane recorded no readable junit, where schema 1 omitted the key"),
    SchemaChange("doctor --json", "lanes[].seconds",
                 "declared number or null; reads recorded stamp duration or JUnit wall seconds, null when unknown"),
    SchemaChange("verify --json", "findings",
                 "replaces the eight 0.8.1 per-kind keys with one findings list in exit order and a counts object"),
)


def _types(schema: dict) -> tuple[str, ...]:
    kind = schema["type"]
    return (kind,) if isinstance(kind, str) else tuple(kind)


def _declared(payload: str, key: str, schema: dict) -> Iterator[AgentField]:
    """The field at KEY and every field inside it."""
    yield AgentField(payload, key, _types(schema), schema.get("description", ""))
    for name, inner in schema.get("properties", {}).items():
        yield from _declared(payload, f"{key}.{name}", inner)
    for suffix, inner in (("[]", schema.get("items")), (".*", schema.get("additionalProperties"))):
        if isinstance(inner, dict):
            yield from _declared(payload, key + suffix, inner)


FIELDS = tuple(field for payload, properties in PAYLOADS.items()
               for name, schema in properties.items()
               for field in _declared(payload, name, schema))
