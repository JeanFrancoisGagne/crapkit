"""The verdict. Pure: fresh scored rows + changed ranges + ratchet + failure sets in, Verdict out.

Three independent checks, all must hold:
- Gate: every function a change touched sits at CRAP <= target (coverage cannot
  save cc > target; that is the target's design), unless a ratchet mark carries
  it at or under the recorded value: that is the debt the repo signed for (#29).
  verify is a gate adapter: the gate module judges the touched functions with
  each one's exact CRAP, and the changed files no reader could read.
- Ratchet: no function above target scores worse than its recorded high-water
  mark, touched or not (coverage rot regresses functions nobody edited).
- Failures: the fresh failure set adds nothing over the baseline's (the suite
  is never assumed green; 98 pre-existing failures measured on day one).
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from functools import partial
from pathlib import Path
import re
import shlex
from typing import Any, NamedTuple

from .errors import ConfigError
from .gate import WHOLE, ChangedFile, CrapBound, Function, GateResult, Unread, UnreadableName, judge, touches
from .keys import MarkIndex, ambiguous_groups, carried_keys, mark_key, rows_by_key
from .merge import UNREAD_ADVICE
from .ratchet import RatchetEntry
from .repopath import file_separators
from .repotext import lenient, repo_bytes_text
from .score import (CRAP_PLACES, ScoredRow, over_ceiling, parse_scored_export,
                    published_coverage, scored_tsv_lines)


def diff_uncovered(changed_ranges: dict, missing: dict,
                   rows: Iterable[ScoredRow] = ()) -> list[tuple[str, int]]:
    """Changed lines (new-file coordinates) whose statement never ran — where
    the next bug ships.

    A file no lane artifact mentions is one nothing imported, so none of it ran:
    every line of its `untested` functions counts. Its module-level lines do not,
    since no artifact says which of them are statements."""
    dead_by_path = {**_silent_file_lines(rows, changed_ranges), **missing}
    out = []
    for path, ranges in sorted(changed_ranges.items()):
        dead = dead_by_path.get(path)
        if not dead:
            continue
        # Sort the file's dead lines ONCE: sorting (and linearly scanning) them
        # per hunk was O(hunks x dead log dead) for a file whose dead set never
        # changes. Sorted, each hunk is two bisects and a slice.
        ordered = sorted(dead)
        for start, end in ranges:
            out.extend((path, line)
                       for line in ordered[bisect_left(ordered, start):bisect_right(ordered, end)])
    return out


def _silent_file_lines(rows: Iterable[ScoredRow],
                       changed_ranges: dict) -> dict[str, set[int]]:
    """The lines of functions in changed files scored with `cov_reason == 'silent-file'`."""
    out: dict[str, set[int]] = {}
    for row in rows:
        if row.cov_reason == "silent-file" and row.path in changed_ranges:
            out.setdefault(row.path, set()).update(range(row.start, row.end + 1))
    return out


class PortableBaseline(NamedTuple):
    commit: str
    kind: str
    rows: list[ScoredRow]
    # Each lane's test results, as the run recorded them; {} for a file written
    # before the stamp carried them, which forgives no failure.
    lanes: dict = {}
    # Named extension columns (`namespace.name`) keyed by each row's keys.lookup;
    # {} when the file carries no extension columns.
    fields: dict = {}


# JSON punctuation stays readable on the stamp line; a space, `=`, `%` or any
# other character a test id can hold is percent-encoded, so the stamp stays one
# line of space-separated fields an older reader still splits correctly.
_RESULTS_SAFE = '":,{}[]/'


def baseline_tsv_lines(commit: str, kind: str, rows: list[ScoredRow],
                       results: dict | None = None,
                       fields: dict | None = None) -> Iterator[str]:
    """A baseline run as a file the repo can carry: a commit stamp, then the
    run's scored export. The store lives in a gitignored .crapkit/, so a fresh
    clone has nothing else to name what it is being measured against.

    `results` is each lane's test results. They ride on the stamp line because
    a reader older than the field reads the stamp's fields by name and ignores
    the rest, where a line of its own would read as a malformed row."""
    yield f"# commit={commit} run_kind={kind}{_results_field(results)}\n"
    yield from scored_tsv_lines(rows, fields)


def _results_field(results: dict | None) -> str:
    from urllib.parse import quote
    import json

    if not results:
        return ""
    text = json.dumps(results, sort_keys=True, separators=(",", ":"))
    return f" results={quote(text, safe=_RESULTS_SAFE)}"


def _stamp_fields(stamp: str) -> dict[str, str]:
    return dict(part.split("=", 1) for part in stamp.removeprefix("# ").split() if "=" in part)


def _results_of(fields: dict[str, str]) -> dict:
    from urllib.parse import unquote
    import json

    return json.loads(unquote(fields["results"])) if "results" in fields else {}


def parse_baseline_tsv(text: str) -> PortableBaseline:
    stamp, _, body = text.partition("\n")
    fields = _stamp_fields(stamp)
    if "commit" not in fields or "run_kind" not in fields:
        raise ValueError(
            f"line 1, column 1: a baseline file starts with `# commit=<sha> run_kind=<kind>`, "
            f"got {stamp!r}; re-emit it with `crapkit verify --emit-baseline`")
    export = parse_scored_export(body, first_line=2)
    return PortableBaseline(fields["commit"], fields["run_kind"], export.rows,
                            _results_of(fields), export.fields)


class GateViolation(NamedTuple):
    path: str
    long_name: str
    start: int
    ccn: int
    cov: float | None
    crap: float
    remedy: str
    dirty: bool = False
    # The ratchet key this function is judged under, which is its long_name plus
    # an ordinal when the file gives that name to more than one function. Empty
    # means nobody keyed it, and `keys.stated_key` reads that as the bare name.
    key_name: str = ""
    # keys' refusal when a mark left the file under this function's bare name
    # and could not carry to it; None when no carry was in question.
    mark_ambiguity: str | None = None


class CcnLimitViolation(NamedTuple):
    """A touched function whose ccn exceeds its scope's `ccn_max` limit."""
    path: str
    long_name: str
    start: int
    ccn: int
    ccn_max: int
    cov: float
    crap: float
    dirty: bool = False
    key_name: str = ""


class CoverageLimitViolation(NamedTuple):
    """A touched measured function whose coverage % falls below `coverage_min`."""
    path: str
    long_name: str
    start: int
    ccn: int
    cov: float
    coverage_min: float
    crap: float
    dirty: bool = False
    key_name: str = ""


class Carried(NamedTuple):
    """A function over its ceiling that the mark recorded under another key of
    its file pardons: `carried_from` names that key and `mark` its value."""
    path: str
    long_name: str
    key_name: str
    carried_from: str
    mark: float
    dirty: bool = False


def carried_of(breach, dirty: bool) -> Carried:
    """A gate breach a carried mark pardons, as the finding every adapter reports."""
    return Carried(breach.path, breach.function.long_name, breach.key_name, breach.carried_from,
                   breach.mark, dirty)


def carried_line(c: Carried) -> str:
    """The one line every gate prints for a carried mark, naming the explicit
    move that makes the carry a mark of the function's own. A pardon fails
    nothing, so the line carries no dirty tag."""
    from .invocation import _self, shell_arg

    return (f"crapkit gate: {c.path} {c.key_name} carries the mark {c.mark:.4f} recorded for "
            f"{c.carried_from}; a passing verify re-keys it, or run {_self()} ratchet move "
            f"--function {shell_arg(c.path)} {_key_arg(c.carried_from)} {_key_arg(c.key_name)}")


# What sh or bash reads as more than itself inside double quotes. A string
# default (`mode = "fast"`) or a JavaScript `$init` holds one, and the move
# printed in double quotes handed crapkit a key that names no function.
_REWRITTEN_IN_DOUBLE_QUOTES = frozenset('"$`\\!')


def _key_arg(key: str) -> str:
    """A function key as one argument of a printed command. A plain key goes in
    the double quotes sh, PowerShell and cmd.exe all read back. Any other goes in
    POSIX single quotes, which sh, Git Bash and PowerShell 7 read literally and
    cmd.exe does not: no one spelling of such a key serves every shell."""
    if _REWRITTEN_IN_DOUBLE_QUOTES.isdisjoint(key):
        return f'"{key}"'
    return shlex.quote(key)


class RatchetRegression(NamedTuple):
    """A marked function whose CRAP rose past its mark. `long_name` is the
    function's key name; `carried_from` the key the mark was recorded under
    when a signature edit carried it, None for an exact mark."""
    path: str
    long_name: str
    recorded: float
    fresh_crap: float
    dirty: bool = False
    carried_from: str | None = None


class Crossing(NamedTuple):
    """An unmarked function no diff span touched that sat at or under its
    ceiling in the baseline and is over it now. The fields an override grant
    reads from a gate violation come first. `tests_dropped` is the baseline's
    test count for the function's lane minus this run's, None when either
    count is absent; `lane` names that lane, "" when none covers the scope."""
    path: str
    long_name: str
    key_name: str
    start: int
    baseline_crap: float
    crap: float
    ccn: int
    cov: float
    tests_dropped: int | None = None
    lane: str = ""
    dirty: bool = False


class ChangedFunction(NamedTuple):
    """A function the diff touched, with its CRAP in the baseline (None when no
    baseline row pairs with it) and now, both at the 4 places a mark holds.
    `status` compares the two: new, improved, worse or same."""
    path: str
    long_name: str
    key_name: str
    start: int
    baseline_crap: float | None
    fresh_crap: float
    status: str
    dirty: bool = False


def change_status(baseline_crap: float | None, fresh_crap: float) -> str:
    """new without a baseline score, else the direction the score moved; both
    hold 4 places, so values equal at that precision read same."""
    if baseline_crap is None:
        return "new"
    if fresh_crap == baseline_crap:
        return "same"
    return "improved" if fresh_crap < baseline_crap else "worse"


class Suppression(NamedTuple):
    """A coverage-suppression comment the change adds in a file a scope claims,
    or a coverage-setting edit the change makes: its file, line (None for a
    setting edit), the marker (matched comment, or added/changed/removed/unreadable),
    the line or new value, and `setting` (None for a comment)."""
    path: str
    line: int | None
    marker: str
    text: str
    setting: str | None = None
    dirty: bool = False


class AddedMark(NamedTuple):
    """A ratchet mark the branch added since the baseline commit: reported only,
    never fails. `held_at_baseline` says whether the baseline commit's tree
    already held the function under the current languages and extensions;
    `reason` holds the sentence from crapkit-reasons.tsv, or None."""
    path: str
    long_name: str
    key_name: str
    mark: float
    held_at_baseline: bool
    reason: str | None = None
    dirty: bool = False


def _marks_view(marks):
    """A mapping or MarkIndex of `(path, key name) -> mark`."""
    if marks is None:
        return {}
    return marks if isinstance(marks, (MarkIndex, Mapping)) else MarkIndex(marks)


def _carried_baseline(baseline_keys: Iterable[tuple[str, str]],
                      moves: Iterable) -> set[tuple[str, str]]:
    """Keys the baseline's marks sit under after replaying `moves` in order:
    a move from a carried key advances that key; a move of a branch-added mark
    carries nothing."""
    carried = set(baseline_keys)
    for move in moves:
        old, new = (move.old_key, move.new_key) if hasattr(move, "old_key") else move
        if old in carried:
            carried.remove(old)
            carried.add(new)
    return carried


def added_marks(baseline_marks, judged_marks, moves, held, *,
                dirty: Collection[str] = (),
                reasons: Mapping[tuple[str, str], str] | None = None) -> list[AddedMark]:
    """One AddedMark per judged mark the baseline commit's marks lack after
    replaying `moves`, sorted by `(path, key_name)`. `held` names the
    `(path, key_name)` functions the baseline commit's tree already held, and
    `reasons` maps `(path, key_name)` to the sentence recorded in the sidecar."""
    from .keys import split_ordinal

    carried = _carried_baseline(_marks_view(baseline_marks).keys(), moves)
    judged = _marks_view(judged_marks)
    held_set = set(held)
    by_key = reasons or {}
    return [AddedMark(path, split_ordinal(key_name)[0], key_name, judged.get((path, key_name)),
                      (path, key_name) in held_set, by_key.get((path, key_name)), path in dirty)
            for path, key_name in sorted(judged.keys() - carried)]


# coverage.py's default exclude and partial-branch pragmas (coverage.config's
# DEFAULT_EXCLUDE[0] and DEFAULT_PARTIAL[0]). coverage.py reads a source line as
# text, so a pragma inside a string literal excludes that line too.
COVERAGE_PRAGMAS = (r"#\s*(pragma|PRAGMA)[:\s]?\s*(no|NO)\s*(cover|COVER)",
                    r"#\s*(pragma|PRAGMA)[:\s]?\s*(no|NO)\s*(branch|BRANCH)")
# istanbul's ignore hints, and c8's and v8's, each opening a comment.
_JS_IGNORES = (r"(?:/\*+|//)\s*(?:istanbul\s+ignore\s+(?:next|if|else|file)"
               r"|[cv]8\s+ignore\s+(?:next(?:\s+\d+)?|start|stop))\b(?:\s*\*+/)?")
_SUPPRESSION = re.compile("|".join((*COVERAGE_PRAGMAS, _JS_IGNORES)))

# Coverage settings read out of pyproject.toml and INI config files, matching
# coverage.py's own CoverageConfig.CONFIG_FILE_OPTIONS for omit and excludes.
_TOML_SETTINGS = (
    ("[tool.coverage.run] omit", ("tool", "coverage", "run"), "omit", False),
    ("[tool.coverage.report] omit", ("tool", "coverage", "report"), "omit", False),
    ("[tool.coverage.report] exclude_lines", ("tool", "coverage", "report"), "exclude_lines", True),
    ("[tool.coverage.report] exclude_also", ("tool", "coverage", "report"), "exclude_also", True),
)
_INI_OPTIONS = (
    ("run", "omit", False),
    ("report", "omit", False),
    ("report", "exclude_lines", True),
    ("report", "exclude_also", True),
)
_COV_VALUE_FLAGS = frozenset({"--cov", "--cov-config", "--cov-context", "--cov-report", "--cov-fail-under"})
_SETTING_ORDER = {
    "[tool.coverage.run] omit": 0, "[tool.coverage.report] omit": 1,
    "[tool.coverage.report] exclude_lines": 2, "[tool.coverage.report] exclude_also": 3,
    "[run] omit": 0, "[report] omit": 1, "[report] exclude_lines": 2, "[report] exclude_also": 3,
    "[coverage:run] omit": 0, "[coverage:report] omit": 1,
    "[coverage:report] exclude_lines": 2, "[coverage:report] exclude_also": 3,
    "[exclude] globs": 0,
}


def added_suppressions(added: Mapping[str, Sequence[tuple[int, str]]], claimed: Collection[str],
                       dirty: Collection[str] = (),
                       configs: Mapping[str, tuple[str | bytes | None, str | bytes | None]] = (),
                       *, root: Path | None = None) -> list[Suppression]:
    """Each suppression comment on a line the change adds (`diffparse.added_lines`)
    in a file `claimed` names, then each coverage-setting edit in `configs`
    (`path -> (basis, tree)`), by path. Comments match as text, as coverage.py does."""
    comments = [found for path in sorted(added) if path in claimed
                for found in _suppressions_in(path, added[path], path in dirty)]
    settings = [found for path in sorted(configs)
                for found in _settings_in(path, configs[path], path in dirty, root)]
    return comments + settings


def _suppressions_in(path: str, lines: Sequence[tuple[int, str]], dirty: bool) -> list[Suppression]:
    return [Suppression(path, number, _shown_text(m.group()), _shown_text(text), None, dirty)
            for number, text in lines for m in _SUPPRESSION.finditer(text)]


def _shown_text(text: str) -> str:
    """Patch text as a reader can print it: each byte that is not UTF-8, which
    gitio keeps as a surrogate, shows as U+FFFD (repotext's lenient kind)."""
    return lenient(text.encode("utf-8", "surrogateescape"))


def _decode_side(raw: str | bytes, path: str) -> str:
    """One config side as text, decoded by config load's own repotext rule."""
    return raw if isinstance(raw, str) else repo_bytes_text(raw, path)


def _read_side(raw: str | bytes | None, path: str, reader
               ) -> tuple[dict[str, tuple[str, ...] | None], str | None]:
    """Parse one side of a config file, returning (settings, error)."""
    if raw is None:
        return {}, None
    try:
        return reader(_decode_side(raw, path)), None
    except (ConfigError, ValueError) as exc:
        return {}, str(exc)


def _unreadable_setting(path: str, basis_err: str | None, tree_err: str | None,
                        dirty: bool) -> Suppression:
    """One item naming the config file whose basis or tree side could not be read."""
    parts = [f"{side}: {err}" for side, err in (("basis", basis_err), ("tree", tree_err)) if err]
    return Suppression(path, None, "unreadable", f"could not be read ({'; '.join(parts)})", path, dirty)


def _setting_marker(before: tuple[str, ...] | None, after: tuple[str, ...] | None) -> str:
    if before is None:
        return "added"
    if after is None:
        return "removed"
    return "changed"


def _setting_change(path: str, name: str, before: tuple[str, ...] | None,
                    after: tuple[str, ...] | None, dirty: bool) -> Suppression | None:
    if before == after:
        return None
    sep = " " if name.endswith(" --cov") else ", "
    return Suppression(path, None, _setting_marker(before, after), sep.join(after or ()),
                       f"{path} {name}", dirty)


def _setting_rank(name: str) -> tuple[int, str]:
    rank = _SETTING_ORDER.get(name, 1 if name.startswith("scope ") else 2)
    return rank, name


def _settings_in(path: str, sides: tuple[str | bytes | None, str | bytes | None],
                 dirty: bool, root: Path | None) -> list[Suppression]:
    """Changed coverage settings between (basis, tree) for one config file."""
    reader = _config_reader(path, root)
    if reader is None:
        return []
    before, basis_err = _read_side(sides[0], path, reader)
    after, tree_err = _read_side(sides[1], path, reader)
    if basis_err is not None or tree_err is not None:
        return [_unreadable_setting(path, basis_err, tree_err, dirty)]
    keys = sorted(before.keys() | after.keys(), key=_setting_rank)
    return [item for key in keys
            if (item := _setting_change(path, key, before.get(key), after.get(key), dirty))]


def _nested_table(raw: dict, keys: tuple[str, ...]) -> dict | None:
    table: Any = raw
    for key in keys:
        if key not in table:
            return None
        table = table[key]
        if not isinstance(table, dict):
            raise ValueError(f"[{'.'.join(keys)}] must be a table")
    return table


def _toml_list(value: Any, option: str, regex: bool) -> tuple[str, ...]:
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ValueError(f"{option} must be a list of strings")
    return _clean_lines(value) if regex else tuple(value)


def _clean_lines(lines: Iterable[str]) -> tuple[str, ...]:
    return tuple(line.strip() for line in lines if line.strip())


def _toml_option(raw: dict, keys: tuple[str, ...], option: str, regex: bool) -> tuple[str, ...] | None:
    table = _nested_table(raw, keys)
    if table is None or option not in table:
        return None
    return _toml_list(table[option], option, regex)


def _toml_settings(text: str) -> dict[str, tuple[str, ...] | None]:
    import tomllib

    raw = tomllib.loads(text)
    out: dict[str, tuple[str, ...] | None] = {}
    for label, keys, option, regex in _TOML_SETTINGS:
        value = _toml_option(raw, keys, option, regex)
        if value is not None:
            out[label] = value
    return out


def _ini_list(raw: str) -> tuple[str, ...]:
    return _clean_lines(part for line in raw.splitlines() for part in line.split(","))


def _ini_option(parser, section: str, option: str, prefixed: bool, regex: bool) -> tuple[str, ...] | None:
    names = (f"coverage:{section}",) if prefixed else (f"coverage:{section}", section)
    found = next((name for name in names if parser.has_option(name, option)), None)
    if found is None:
        return None
    raw = parser.get(found, option)
    return _clean_lines(raw.splitlines()) if regex else _ini_list(raw)


def _ini_settings(text: str, *, prefixed: bool) -> dict[str, tuple[str, ...] | None]:
    import configparser

    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read_string(text)
    except configparser.Error as exc:
        raise ValueError(str(exc)) from None
    out: dict[str, tuple[str, ...] | None] = {}
    for section, option, regex in _INI_OPTIONS:
        value = _ini_option(parser, section, option, prefixed, regex)
        if value is not None:
            label = f"[coverage:{section}] {option}" if prefixed else f"[{section}] {option}"
            out[label] = value
    return out


def _cov_token(words: Sequence[str], index: int) -> tuple[str | None, int]:
    """One `--cov` / `--no-cov` option at `index` (plus its separate value if it
    takes one) and the token count consumed."""
    token = words[index]
    if not token.startswith(("--cov", "--no-cov")):
        return None, 1
    if token in _COV_VALUE_FLAGS and index + 1 < len(words) and not words[index + 1].startswith("-"):
        return f"{token} {words[index + 1]}", 2
    return token, 1


def _lane_cov_words(command: str) -> tuple[str, ...]:
    """The `--cov` and `--no-cov` tokens of a lane's pytest step, read through
    `lane_command.pytest_step` so a `bash -c` payload reads as the runner reads it."""
    from .lane_command import pytest_step

    words = pytest_step(command)
    found: list[str] = []
    i = 0
    while i < len(words):
        word, step = _cov_token(words, i)
        if word is not None:
            found.append(word)
        i += step
    return tuple(found)


def _crapkit_settings(text: str, root: Path | None) -> dict[str, tuple[str, ...] | None]:
    from .config import load_config_text

    cfg = load_config_text(text, root=root)
    out: dict[str, tuple[str, ...] | None] = {}
    if cfg.exclude_globs:
        out["[exclude] globs"] = cfg.exclude_globs
    for scope in cfg.scopes:
        out[f"scope {scope.name} paths"] = scope.paths
    for lane in cfg.visible_lanes:
        words = _lane_cov_words(lane.command)
        if words:
            out[f"lane {lane.name} --cov"] = words
    return out


_COV_READERS = {
    "pyproject.toml": _toml_settings,
    ".coveragerc": partial(_ini_settings, prefixed=False),
    "setup.cfg": partial(_ini_settings, prefixed=True),
    "tox.ini": partial(_ini_settings, prefixed=True),
}


def _config_reader(path: str, root: Path | None):
    name = path.rsplit("/", 1)[-1]
    if name == "crapkit.toml":
        return partial(_crapkit_settings, root=root)
    return _COV_READERS.get(name)


class UncoveredViolation(NamedTuple):
    path: str
    line: int
    dirty: bool = False


class Verdict(NamedTuple):
    ok: bool
    gate_violations: list[GateViolation]
    ratchet_regressions: list[RatchetRegression]
    new_failures: list[str]
    dirty_failures: list[str]
    uncovered_violations: tuple[UncoveredViolation, ...] = ()
    # What the verdict settled without failing on it: fresh failures the
    # baseline carries too, new failures that passed their flake retry, and
    # the gate violations and crossings an --override granted.
    forgiven_failures: tuple[str, ...] = ()
    retried_passes: tuple[str, ...] = ()
    overridden: tuple[GateViolation | Crossing | CcnLimitViolation | CoverageLimitViolation, ...] = ()
    # Changed files no reader could read: the run scores each as zero
    # functions, and the gate judged none of them, so it refuses the file.
    unread_files: tuple[Unread, ...] = ()
    # Names a scope takes that are not UTF-8. The gate refuses such a name
    # before it judges anything, so verify's verdict at that stop holds these
    # and nothing else: no lane ran. The payload's `unreadable_names` lists
    # the other kind, names no scope takes.
    claimed_names: tuple[UnreadableName, ...] = ()
    # Functions a carried mark pardons: reported, never failed on.
    carried: tuple[Carried, ...] = ()
    # Untouched, unmarked functions that crossed their ceiling since the baseline.
    crossings: tuple[Crossing, ...] = ()
    # Every function the diff touched, its CRAP before and after: reported only.
    changed_functions: tuple[ChangedFunction, ...] = ()
    # Coverage-suppression comments the change adds: reported only.
    suppressions: tuple[Suppression, ...] = ()
    # Ratchet marks the branch added since the baseline commit: reported only.
    added_marks: tuple[AddedMark, ...] = ()
    # Touched functions over ccn_max or below coverage_min: exit 6, overridable.
    ccn_limit_violations: tuple[CcnLimitViolation, ...] = ()
    coverage_limit_violations: tuple[CoverageLimitViolation, ...] = ()

    @classmethod
    def passing(cls) -> Verdict:
        """A verdict holding no finding, each list its own."""
        return cls(True, [], [], [], [])


def settle_verdict(verdict: Verdict) -> Verdict:
    """Re-derive what the remaining findings decide after a grant or retry:
    the dirty subset of new_failures, and success."""
    remaining = set(verdict.new_failures)
    return verdict._replace(ok=exit_code(verdict) == 0,
                            dirty_failures=[f for f in verdict.dirty_failures if f in remaining])


def settle_flake_retry(verdict: Verdict, survivors: set[str]) -> Verdict:
    """The verdict after a flake retry: the new failures missing from
    `survivors` passed their rerun and become retried passes."""
    passed = tuple(sorted(set(verdict.new_failures) - survivors))
    return settle_verdict(verdict._replace(
        new_failures=[f for f in verdict.new_failures if f in survivors],
        retried_passes=verdict.retried_passes + passed))


def with_diff_coverage(verdict: Verdict, uncovered: list[tuple[str, int]],
                       maximum: int | None, dirty_paths: set[str]) -> Verdict:
    """Keep a breached changed-line ceiling in the verdict's findings."""
    if maximum is None or len(uncovered) <= maximum:
        return verdict
    return settle_verdict(verdict._replace(uncovered_violations=flagged_lines(uncovered, dirty_paths)))


def flagged_lines(uncovered: Sequence, dirty_paths: Collection[str]) -> tuple[UncoveredViolation, ...]:
    """Each uncovered changed line, dirty when its file has uncommitted edits."""
    return tuple(UncoveredViolation(path, line, path in dirty_paths) for path, line in map(_spot, uncovered))


def _id_forms(path: str) -> tuple[str, str]:
    """The two shapes a junit id's file part takes for one file once it is read
    as a path: the repo-relative path (vitest, and pytest's `file` fallback) and
    pytest's dotted module. `path` is git's, so `/` is its only separator."""
    stem = path[:-3] if path.endswith(".py") else path
    return path, stem.replace("/", ".")


def file_part(test_id: str) -> str:
    """The file part of a junit id, as the runner wrote it."""
    return test_id.split("::")[0]


def _id_file(test_id: str, test_files: Mapping[str, str] | None) -> str:
    """The file part of a junit id, spelled the way git spells the file.

    A runner names the test file however it was started: bun on Windows writes
    `src\\deep\\keep.test.ts`, a runner handed `./web/...` keeps the dot, and
    jest-junit's `{filepath}` is absolute. Compared as text with git's path,
    each one read a failure in the file under edit as committed. `test_files`
    holds the file part as the disk placed it (repopath.Reported); a part it
    lacks is read as text."""
    part = file_part(test_id)
    placed = test_files.get(part) if test_files else None
    return placed or file_separators(part).removeprefix("./")


def dirty_failure_ids(new_failures: list[str], dirty_paths: set[str],
                      test_files: Mapping[str, str] | None = None) -> list[str]:
    """New failures whose test id names a file with uncommitted edits.
    `test_files` maps an id's file part to git's path for it, so an absolute
    part or one in another letter case can match; the ids stay as written."""
    forms = {form for path in dirty_paths for form in _id_forms(path)}
    return [f for f in new_failures if _id_file(f, test_files) in forms]


# --- the finding kinds -----------------------------------------------------------
#
# One row per kind of finding a verdict holds, in exit order. Every per-kind site
# reads the rows: the exit code, `ok`, the dirty split, the override's grant and
# refusal, the text lines, the JSON lists, the findings items and the SARIF
# results. A new kind is one row here and the detector that fills its field.


class Refusal(NamedTuple):
    """How a kind that refuses an override is named on the one refusal line.
    `place` orders the causes as docs/ratchet.md names them: a ratchet
    regression, a new test failure, an unread file."""
    place: int
    noun: str
    first: Callable[[Any], str]
    escape: str


class Sarif(NamedTuple):
    """A kind's SARIF form: its rule, the rule's short description in the
    document's tool.driver.rules, its level, where a result anchors and what
    it says."""
    rule: str
    description: str
    level: str
    place: Callable[[Any], tuple[str, int]]
    message: Callable[[Any], str]


class FindingKind(NamedTuple):
    """One kind of finding and every form it takes.

    `exit` is verify's exit code when the kind is present, None for a report
    the verdict never fails on. `granted` says an --override grants it; a
    `refusal` says an override is refused while one is present. `dirty` finds
    the dirty flag of each entry, `text` gives the lines verify prints on
    `stream`, and `sarif` its SARIF form (None: no result). `rule` labels the
    kind's items in `findings`, the label the Action's comment prints, `item`
    gives an item's own fields, `cap` how many items the kind lists at most
    (None: every one), and `text_cap` how many text lines it prints before one
    `and N more` line (None: every one). A kind has no key of its own in
    `verify --json`: its items join `findings`."""
    kind: str
    field: str
    exit: int | None
    granted: bool
    refusal: Refusal | None
    dirty: Callable[[Verdict, Sequence], list[bool]]
    text: Callable[[Sequence, Sequence[bool]], list[str]]
    stream: str
    sarif: Sarif | None
    rule: str
    item: Callable[[Any], dict]
    cap: int | None = None
    text_cap: int | None = None

    @property
    def fails(self) -> bool:
        return self.exit is not None


def each(line: Callable[[Any, bool], str]) -> Callable[[Sequence, Sequence[bool]], list[str]]:
    """A kind's text as one line per entry, each with its dirty flag."""
    def text(entries: Sequence, flags: Sequence[bool]) -> list[str]:
        return [line(entry, dirty) for entry, dirty in zip(entries, flags)]
    return text


def _dirty_tag(dirty: bool) -> str:
    return "  [dirty]" if dirty else ""


def gate_line(v, dirty: bool, unmeasured: bool = False) -> str:
    """One gate violation, however it was decided; verify and `rescore --gate`
    report the same finding, so they must read the same. `unmeasured` or a null
    `v.cov` prints `cov -`."""
    cov = "-" if unmeasured or v.cov is None else f"{v.cov:.0%}"
    ambiguity = f"; {v.mark_ambiguity}" if v.mark_ambiguity else ""
    return (f"  GATE  crap {v.crap:8.1f}  ccn {v.ccn:>3} cov {cov}  "
            f"{v.path}:{v.start}  {v.long_name}  -> {v.remedy}{ambiguity}{_dirty_tag(dirty)}")


def _pct(value: float) -> str:
    return f"{value:g}%"


def ccn_limit_line(v: CcnLimitViolation, dirty: bool) -> str:
    """One touched function whose ccn exceeds its scope's `ccn_max` limit."""
    return (f"  CCN LIMIT  ccn {v.ccn:>3} > ccn_max {v.ccn_max}  "
            f"{v.path}:{v.start}  {v.long_name}{_dirty_tag(dirty)}")


def coverage_limit_line(v: CoverageLimitViolation, dirty: bool) -> str:
    """One touched measured function whose coverage falls below `coverage_min`."""
    return (f"  COVERAGE LIMIT  cov {v.cov * 100.0:.1f}% < coverage_min {_pct(v.coverage_min)}  "
            f"{v.path}:{v.start}  {v.long_name}{_dirty_tag(dirty)}")


def _unread_file_line(u: Unread, dirty: bool) -> str:
    """One changed file a gate refused because no reader could read it; every
    gate prints it the same way."""
    return f"  UNREAD  {u.path}: {u.reason}{_dirty_tag(dirty)}"


def _ratchet_line(r: RatchetRegression, dirty: bool) -> str:
    carried = "" if r.carried_from is None else f" (mark recorded for {r.carried_from})"
    return f"  RATCHET  {r.path}  {r.long_name}: {r.recorded} -> {r.fresh_crap}{carried}{_dirty_tag(dirty)}"


def _crossing_line(c: Crossing, dirty: bool) -> str:
    return (f"  CROSSED crap {c.baseline_crap:.1f} -> {c.crap:.1f} ccn {c.ccn} cov {c.cov:.0%} "
            f"{c.path}:{c.start} {c.long_name} ({_crossing_cause(c)}){_dirty_tag(dirty)}")


def _crossing_cause(c: Crossing) -> str:
    """`untouched`, then the lane's test drop when the lane counted one."""
    if (c.tests_dropped or 0) > 0:
        return f"untouched; lane {c.lane!r} runs {c.tests_dropped} fewer tests"
    return "untouched"


def _changed_line(c: ChangedFunction, dirty: bool) -> str:
    before = "-" if c.baseline_crap is None else c.baseline_crap
    return (f"  CHANGED  {c.status:<8} crap {before} -> {c.fresh_crap}  "
            f"{c.path}:{c.start}  {c.long_name}{_dirty_tag(dirty)}")


def _suppression_line(s: Suppression, dirty: bool) -> str:
    if s.setting is None:
        return f"  SUPPRESSION  {s.path}:{s.line}  {s.marker} (added; a suppression is not a fix){_dirty_tag(dirty)}"
    shown = f"  {s.text}" if s.text else ""
    return f"  SUPPRESSION  {s.setting}{shown} ({s.marker}; a suppression is not a fix){_dirty_tag(dirty)}"


def _added_mark_line(a: AddedMark, dirty: bool) -> str:
    origin = "held at the baseline commit" if a.held_at_baseline else "new function"
    why = f'  "{a.reason}"' if a.reason is not None else ""
    return f"  MARKED ON THIS BRANCH  {a.path}  {a.key_name} {a.mark} ({origin}){why}{_dirty_tag(dirty)}"


def _failure_line(test_id: str, dirty: bool) -> str:
    return f"  NEW FAILURE  {test_id}{_dirty_tag(dirty)}"


def _spot(line) -> tuple[str, int]:
    """(path, line) of an uncovered changed line, an UncoveredViolation or the
    (path, line) pair verify hands its payload."""
    return line[0], line[1]


def _uncovered_line(line, dirty: bool) -> str:
    path, number = _spot(line)
    return f"  uncovered {path}:{number}"


def _overridden_line(v: GateViolation, dirty: bool) -> str:
    return f"  OVERRIDDEN  {v.path}:{v.start}  {v.long_name}"


def _claimed_lines(names: Sequence[UnreadableName], flags: Sequence[bool]) -> list[str]:
    """The sentence the scan refuses claimed names with: the first one named,
    the rest counted."""
    from .universe import claimed_text

    if not names:
        return []
    return [f"crapkit: {claimed_text([(n.path, n.scope) for n in names])}"]


def _shown_path(name: UnreadableName) -> str:
    from .gitpaths import shown

    return shown(name.path)


def _own_flags(verdict: Verdict, entries: Sequence) -> list[bool]:
    """Each entry's own `dirty` flag."""
    return [entry.dirty for entry in entries]


def _failure_flags(verdict: Verdict, test_ids: Sequence[str]) -> list[bool]:
    """A new failure is dirty when its test file has uncommitted edits."""
    dirty = set(verdict.dirty_failures)
    return [test_id in dirty for test_id in test_ids]


# How many uncovered changed lines `findings` lists; `counts.diff_uncovered_count` counts them all.
LISTED_LINES = 50
# How many changed functions verify's text prints; `findings` lists every one.
CHANGED_LINES = 20
# How many added suppressions verify's text prints; `findings` lists every one.
SUPPRESSION_LINES = 20


def _line_item(line) -> dict:
    path, number = _spot(line)
    return {"path": path, "line": number}


# Entry fields no findings item lists as its own: `dirty` is among the fields
# every item carries, and a crossing names its `lane` on its text line only.
_NOT_OWN = frozenset({"dirty", "lane"})


def _own_fields(entry) -> dict:
    """An entry's fields as its findings item carries them, whichever list
    holds it: an overridden crossing lists the crossing's own fields."""
    return {name: value for name, value in entry._asdict().items() if name not in _NOT_OWN}


def _name_item(name: UnreadableName) -> dict:
    return {"path": _shown_path(name), "scope": name.scope, "reason": _claimed_message(name)}


def _test_item(test_id: str) -> dict:
    return {"test": test_id}


def _file_start(entry) -> tuple[str, int]:
    """Line 1 anchors a finding about a whole file: no function was read, or
    the ratchet stores no line."""
    return entry.path, 1


def _gate_start(v: GateViolation) -> tuple[str, int]:
    return v.path, v.start


def _gate_message(v: GateViolation) -> str:
    cov = "-" if v.cov is None else f"{v.cov:.0%}"
    return f"{v.long_name}: CRAP {v.crap:.1f} (ccn {v.ccn}, cov {cov}) -> {v.remedy}"


def _ccn_limit_message(v: CcnLimitViolation) -> str:
    return f"{v.long_name}: ccn {v.ccn} exceeds ccn_max {v.ccn_max}"


def _coverage_limit_message(v: CoverageLimitViolation) -> str:
    return f"{v.long_name}: coverage {v.cov * 100.0:.1f}% below coverage_min {_pct(v.coverage_min)}"


def _unread_message(u: Unread) -> str:
    return f"no reader could read this file, so the gate judged none of its functions: {u.reason}"


def _rise(r: RatchetRegression) -> str:
    return f"{r.long_name}: recorded {r.recorded} -> fresh {r.fresh_crap}"


def _crossing_message(c: Crossing) -> str:
    return (f"{c.long_name}: CRAP {c.baseline_crap:.1f} -> {c.crap:.1f} over its ceiling "
            f"with no change to its lines ({_crossing_cause(c)})")


def _uncovered_message(line) -> str:
    return "changed line has no coverage: no lane ran it"


def _claimed_message(name: UnreadableName) -> str:
    """The sentence the scan refuses this one name with."""
    from .universe import claimed_text

    return claimed_text([(name.path, name.scope)])


def _unread_cause(u: Unread) -> str:
    return f"{u.path}: {u.reason}"


def _regression_cause(r: RatchetRegression) -> str:
    return f"{r.path} {r.long_name} {r.recorded} -> {r.fresh_crap}"


# The escape for a regression is the only one there is: verify never raises a
# mark, and the override path cannot reach a marked function without also seeing
# its regression (docs/ratchet.md, Overrides and the audit trail). An unread file
# holds no function to record as debt, and granting the functions beside it would
# sign debt while the gate still refuses the file. A new failure is not debt a
# mark can carry. A breached diff-coverage ceiling is never granted and refuses
# nothing: the gate violations beside it are granted, and the verdict fails on 9.
FINDING_KINDS: tuple[FindingKind, ...] = (
    FindingKind(kind="unreadable_name", field="claimed_names", exit=3, granted=False,
                refusal=Refusal(3, "unreadable name", _shown_path,
                                "rename it (git mv) to a UTF-8 name"),
                dirty=_own_flags, text=_claimed_lines, stream="stderr",
                sarif=Sarif("crapkit/unreadable-name",
                            "a file a scope takes whose name is not UTF-8, so no gate can judge it",
                            "error", _file_start, _claimed_message),
                rule="unreadable name", item=_name_item),
    FindingKind(kind="gate_violation", field="gate_violations", exit=6, granted=True,
                refusal=None, dirty=_own_flags, text=each(gate_line), stream="stdout",
                sarif=Sarif("crapkit/gate", "touched function over the complexity gate",
                            "error", _gate_start, _gate_message),
                rule="complexity gate", item=_own_fields),
    FindingKind(kind="ccn_limit", field="ccn_limit_violations", exit=6, granted=True,
                refusal=None, dirty=_own_flags, text=each(ccn_limit_line), stream="stdout",
                sarif=Sarif("crapkit/ccn-limit", "touched function over the scope ccn_max limit",
                            "error", _gate_start, _ccn_limit_message),
                rule="ccn limit", item=_own_fields),
    FindingKind(kind="coverage_limit", field="coverage_limit_violations", exit=6, granted=True,
                refusal=None, dirty=_own_flags, text=each(coverage_limit_line), stream="stdout",
                sarif=Sarif("crapkit/coverage-limit",
                            "touched function below the scope coverage_min limit",
                            "error", _gate_start, _coverage_limit_message),
                rule="coverage limit", item=_own_fields),
    FindingKind(kind="unread_file", field="unread_files", exit=6, granted=False,
                refusal=Refusal(2, "unread file", _unread_cause, UNREAD_ADVICE),
                dirty=_own_flags, text=each(_unread_file_line), stream="stdout",
                sarif=Sarif("crapkit/unread",
                            "a changed file no reader could read, so the gate judged none of it",
                            "error", _file_start, _unread_message),
                rule="complexity gate", item=_own_fields),
    FindingKind(kind="ratchet_regression", field="ratchet_regressions", exit=7, granted=False,
                refusal=Refusal(0, "ratchet regression", _regression_cause,
                                "raise the mark by hand and commit it"),
                dirty=_own_flags, text=each(_ratchet_line), stream="stdout",
                sarif=Sarif("crapkit/ratchet-regression", "a recorded CRAP mark got worse",
                            "error", _file_start, _rise),
                rule="ratchet regressions", item=_own_fields),
    # Granted like a gate violation: the override marks the function at its
    # fresh CRAP, the debt a reviewer signs when the test drop is on purpose.
    FindingKind(kind="crossing", field="crossings", exit=7, granted=True, refusal=None,
                dirty=_own_flags, text=each(_crossing_line), stream="stdout",
                sarif=Sarif("crapkit/crossing",
                            "an untouched function's CRAP rose over its ceiling since the baseline",
                            "error", _gate_start, _crossing_message),
                rule="ceiling crossings", item=_own_fields),
    FindingKind(kind="new_failure", field="new_failures", exit=8, granted=False,
                refusal=Refusal(1, "new test failure", str, "fix the failing test first"),
                dirty=_failure_flags, text=each(_failure_line), stream="stdout", sarif=None,
                rule="new test failures", item=_test_item),
    # Present only past diff_uncovered_max; its findings items and its SARIF
    # results come from every uncovered changed line (`uncovered` below),
    # breach or not.
    FindingKind(kind="diff_uncovered", field="uncovered_violations", exit=9, granted=False,
                refusal=None, dirty=_own_flags, text=each(_uncovered_line), stream="stderr",
                sarif=Sarif("crapkit/diff-uncovered", "a changed line no lane ever ran",
                            "warning", _spot, _uncovered_message),
                rule="diff-coverage ceiling", item=_line_item, cap=LISTED_LINES),
    FindingKind(kind="overridden", field="overridden", exit=None, granted=False, refusal=None,
                dirty=_own_flags, text=each(_overridden_line), stream="stdout", sarif=None,
                rule="override", item=_own_fields),
    # A pardon by a mark that left under the function's old key: reported, so the
    # reader learns which mark judged it, and never failed on.
    FindingKind(kind="carried", field="carried", exit=None, granted=False, refusal=None,
                dirty=_own_flags, text=lambda entries, _flags: [carried_line(c) for c in entries],
                stream="stderr", sarif=None, rule="carried mark", item=_own_fields),
    # A pragma or ignore hint the change adds clears a ceiling with no test, so
    # verify names each one; a listing is a report, never a refusal, since many
    # (`if TYPE_CHECKING:`) are legitimate.
    FindingKind(kind="suppression", field="suppressions", exit=None, granted=False,
                refusal=None, dirty=_own_flags, text=each(_suppression_line), stream="stdout",
                sarif=None, rule="coverage suppressions", item=_own_fields,
                text_cap=SUPPRESSION_LINES),
    # Marks added since the baseline commit: reported so new debt never passes
    # unseen as accepted debt, never fails verify.
    FindingKind(kind="added_mark", field="added_marks", exit=None, granted=False,
                refusal=None, dirty=_own_flags, text=each(_added_mark_line), stream="stdout",
                sarif=None, rule="marks added on this branch", item=_own_fields),
    # What the change did to each function it touched, on a pass and a failure
    # alike: the JSON lists every one, the text the first CHANGED_LINES.
    FindingKind(kind="changed_function", field="changed_functions", exit=None, granted=False,
                refusal=None, dirty=_own_flags, text=each(_changed_line), stream="stdout",
                sarif=None, rule="changed functions", item=_own_fields, text_cap=CHANGED_LINES),
)


def kind(name: str) -> FindingKind:
    return next(row for row in FINDING_KINDS if row.kind == name)


def _entries(verdict: Verdict, row: FindingKind) -> Sequence:
    return getattr(verdict, row.field)


def exit_code(verdict: Verdict) -> int:
    """README's exit table: the first row present that fails decides; 0 when none does."""
    return next((row.exit for row in FINDING_KINDS if row.fails and _entries(verdict, row)), 0)


def dirty_counts(verdict: Verdict) -> tuple[int, int]:
    """(committed, dirty) over every finding that fails the verdict, so one line
    says how much of a verdict belongs to the tree as committed and how much to
    somebody's edits."""
    flags = [flag for row in FINDING_KINDS if row.fails
             for flag in row.dirty(verdict, _entries(verdict, row))]
    dirty = sum(flags)
    return len(flags) - dirty, dirty


def text_lines(verdict: Verdict, stream: str = "stdout") -> list[str]:
    """The lines verify prints for its findings on `stream`, kind by kind."""
    return [line for row in FINDING_KINDS if row.stream == stream
            for line in _lines(verdict, row)]


def _lines(verdict: Verdict, row: FindingKind) -> list[str]:
    """The row's text lines, cut at its `text_cap` with one line counting the rest."""
    entries = _entries(verdict, row)
    lines = row.text(entries, row.dirty(verdict, entries))
    hidden = len(lines) - (row.text_cap or len(lines))
    if hidden <= 0:
        return lines
    return lines[:row.text_cap] + [f"  and {hidden} more; --json lists them all"]


def lines_of(name: str, entries: Sequence) -> list[str]:
    """One kind's lines for entries that carry no dirty flag."""
    return kind(name).text(entries, [False] * len(entries))


def _refusing(verdict: Verdict) -> list[tuple[Refusal, Sequence]]:
    found = [(row.refusal, _entries(verdict, row)) for row in FINDING_KINDS if row.refusal]
    return sorted(((refusal, entries) for refusal, entries in found if entries),
                  key=lambda pair: pair[0].place)


def _cause(refusal: Refusal, entries: Sequence) -> str:
    """`1 ratchet regression (app/m.py pick( a ) 10.75 -> 20.0)`: the count, and
    the first one named so the line stands on its own in a CI log."""
    plural = "" if len(entries) == 1 else "s"
    return f"{len(entries)} {refusal.noun}{plural} ({refusal.first(entries[0])})"


def override_refusal(verdict: Verdict) -> str | None:
    """Why an --override grants nothing on this verdict, or None when no kind
    present refuses one. Every cause on one line, each with its own escape: a
    run holding a regression and a new failure is refused once, not twice."""
    refusing = _refusing(verdict)
    if not refusing:
        return None
    verb = "qualifies" if sum(len(entries) for _, entries in refusing) == 1 else "qualify"
    causes = " and ".join(_cause(refusal, entries) for refusal, entries in refusing)
    escapes = "; ".join(refusal.escape for refusal, _ in refusing)
    return f"override refused: {causes} never {verb} for an override; {escapes}"


def override_grants(verdict: Verdict) -> tuple:
    """What an --override grants on this verdict: every entry of the kinds it
    may grant, or nothing while a kind that refuses an override is present."""
    if _refusing(verdict):
        return ()
    return tuple(entry for row in FINDING_KINDS if row.granted for entry in _entries(verdict, row))


def grant(verdict: Verdict) -> Verdict:
    """The verdict once an override granted what `override_grants` names: those
    entries move to `overridden`, and the rest decides the verdict."""
    granted = override_grants(verdict)
    if not granted:
        return verdict
    cleared = {row.field: [] for row in FINDING_KINDS if row.granted}
    return settle_verdict(verdict._replace(**cleared, overridden=verdict.overridden + granted))


def _reported(verdict: Verdict, uncovered: Sequence | None) -> Verdict:
    """The verdict as its reports read it: diff_uncovered holds every changed
    line no lane ran, breach or not, when `uncovered` lists them."""
    if uncovered is None:
        return verdict
    return verdict._replace(uncovered_violations=tuple(uncovered))


def finding_items(verdict: Verdict, uncovered: Sequence | None = None,
                  dirty_paths: Collection[str] = ()) -> list[dict]:
    """`verify --json`'s findings: one item per entry of each kind, the kinds in
    exit order and each kind's entries in the order the verdict holds them.
    An item fails when its kind fails and the verdict holds the kind, so the
    lines `uncovered` lists fail only past the ceiling, and a failing item
    names the exit code its kind fires; `dirty_paths` flags those lines."""
    reported = _reported(verdict, None if uncovered is None else flagged_lines(uncovered, dirty_paths))
    return [item for row in FINDING_KINDS for item in _items(row, verdict, reported)]


def _items(row: FindingKind, verdict: Verdict, reported: Verdict) -> list[dict]:
    entries = _entries(reported, row)[:row.cap]
    fails = row.fails and bool(_entries(verdict, row))
    common = {"kind": row.kind, "fails": fails, "exit_code": row.exit if fails else None,
              "overridable": row.granted, "rule": row.rule}
    return [{**common, "dirty": dirty, **row.item(entry)}
            for entry, dirty in zip(entries, row.dirty(reported, entries))]


def sarif_results(verdict: Verdict, uncovered: Sequence | None = None) -> list[dict]:
    """One SARIF result per entry of each kind that has a SARIF form, kind by kind."""
    from .sarif import finding_result

    reported = _reported(verdict, uncovered)
    return [finding_result(row.sarif, entry) for row in FINDING_KINDS if row.sarif
            for entry in _entries(reported, row)]


def _ceiling(row: ScoredRow, target: int, scope_targets: dict[str, int] | None) -> int:
    return (scope_targets or {}).get(row.scope, target)


def _function(row: ScoredRow) -> Function:
    """A scored row as the gate judges it: verify knows its exact CRAP."""
    return Function(row.long_name, row.start, row.end, CrapBound(row.crap, row.crap), row.scope,
                    row.occurrence, row)


def _changed_functions(fresh: list[ScoredRow],
                       changed_ranges: dict[str, list[tuple[int, int]]]) -> list[ChangedFile]:
    """Each changed file with every row the run scored in it, so the gate keys
    each function over the whole file."""
    functions: dict[str, list[Function]] = {}
    for row in fresh:
        if row.path in changed_ranges:
            functions.setdefault(row.path, []).append(_function(row))
    return [ChangedFile(path, changed_ranges[path], tuple(found)) for path, found in functions.items()]


def _unread_files(unread: Mapping[str, str], changed_ranges: dict[str, list[tuple[int, int]]],
                  dirty: set[str]) -> list[ChangedFile]:
    """Each file no reader could read: taken whole when the change or an
    uncommitted edit touched it, which the gate refuses, else with no span."""
    return [ChangedFile(path, WHOLE if path in changed_ranges or path in dirty else (),
                        Unread(path, why, path in dirty)) for path, why in sorted(unread.items())]


def _judged(fresh, changed_ranges, unread, dirty, ratchet, target, scope_targets,
            allow_carry: bool, ccn_max=None, coverage_min=None) -> GateResult:
    """The gate module's findings on the change: the marks are read only when a
    touched function is over its ceiling."""
    targets = scope_targets or {}
    return judge(_changed_functions(fresh, changed_ranges) + _unread_files(unread, changed_ranges, dirty),
                 lambda scope: targets.get(scope, target), lambda: MarkIndex(ratchet),
                 allow_carry=allow_carry, ccn_max=ccn_max, coverage_min=coverage_min)


def _ccn_limit_violations(judged: GateResult, dirty: set[str]) -> tuple[CcnLimitViolation, ...]:
    """Touched functions over their scope's `ccn_max`, highest ccn first."""
    items = [CcnLimitViolation(b.path, b.function.record.long_name, b.function.record.start,
                               b.function.record.ccn, b.ccn_max, b.function.record.cov,
                               b.function.record.crap, b.path in dirty, b.key_name)
             for b in judged.ccn_limit]
    items.sort(key=lambda v: (-v.ccn, v.path, v.start))
    return tuple(items)


def _coverage_limit_violations(judged: GateResult, dirty: set[str]) -> tuple[CoverageLimitViolation, ...]:
    """Touched measured functions below their scope's `coverage_min`, lowest coverage first."""
    items = [CoverageLimitViolation(b.path, b.function.record.long_name, b.function.record.start,
                                    b.function.record.ccn, b.function.record.cov, b.coverage_min,
                                    b.function.record.crap, b.path in dirty, b.key_name)
             for b in judged.coverage_limit]
    items.sort(key=lambda v: (v.cov, v.path, v.start))
    return tuple(items)


def _gate_violations(judged: GateResult, fresh: list[ScoredRow], dirty: set[str],
                     unmeasured_scopes: Collection[str] = ()) -> list[GateViolation]:
    """The gate's findings verify fails on, worst first: every touched function
    over its ceiling that no mark pardons. Above its mark the gate fires, and
    the ratchet check reports the rise beside it (#29). verify knows each exact
    CRAP, so no finding is unproven.

    The gate lists its findings kind by kind, so they go back into the order
    the run listed their rows before the sort: two functions on one start line
    with one CRAP list in row order, whichever is the marked rise."""
    place = {id(row): n for n, row in enumerate(fresh)}
    breaches = sorted((*judged.over_ceiling, *judged.marked_rise, *judged.unproven),
                      key=lambda breach: place[id(breach.function.record)])
    gate = [_violation(breach, dirty, unmeasured_scopes) for breach in breaches]
    gate.sort(key=_worst_first)
    return gate


def _violation(breach, dirty: set[str],
               unmeasured_scopes: Collection[str] = ()) -> GateViolation:
    r = breach.function.record
    pub = published_coverage(r, unmeasured_scopes)
    return GateViolation(r.path, r.long_name, r.start, r.ccn, pub.cov, r.crap, pub.remedy,
                         r.path in dirty, breach.key_name, breach.mark_ambiguity)


def _worst_first(row: ScoredRow | GateViolation) -> tuple:
    """Highest CRAP first, compared at the 4 places a mark holds, then path and
    start line. ccn 25 at 80% coverage and ccn 5 at none both score 30, which
    the floats read as 29.999999999999996 and 30.0: compared unrounded, the
    second listed first whatever the paths said."""
    return -round(row.crap, CRAP_PLACES), row.path, row.start


class _Fresh(NamedTuple):
    """What the ratchet check reads: the fresh rows by key, the marks, the key
    carrying each mark that left its file, and each function's ceiling."""
    worst: dict[tuple[str, str], ScoredRow]
    marks: MarkIndex
    carried: dict[tuple[str, str], tuple[str, str]]
    ceiling: Callable[[ScoredRow], int]


class _Scope(NamedTuple):
    """Where a crossing is judged: the diff's spans, the dirty paths, and each
    scope's (lane, tests dropped)."""
    spans: Mapping[str, Sequence[tuple[int, int]]]
    dirty: Collection[str]
    drops: Mapping[str, tuple[str, int | None]]


def _ratchet_check(judged: _Fresh, baseline_rows: Sequence[ScoredRow], where: _Scope
                   ) -> tuple[list[RatchetRegression], list[Crossing], list[ChangedFunction]]:
    """The ratchet regressions, the crossings and the changed functions: each
    mark the function it judges rose past, each baseline row paired by `keys`
    rules with a fresh function that crossed its ceiling unmarked and
    untouched, and each function the diff touched beside its paired row."""
    pairs = _paired(judged.worst, baseline_rows)
    crossings = [c for key, base in pairs if (c := _crossing(judged, where, key, base))]
    crossings.sort(key=_worst_first)
    return _regressions(judged, where.dirty), crossings, _changed(judged, where, dict(pairs))


def _changed(judged: _Fresh, where: _Scope,
             before: Mapping[tuple[str, str], ScoredRow]) -> list[ChangedFunction]:
    """Each fresh function a diff span touches, highest CRAP first; one no
    baseline row pairs with is new."""
    changed = [_change(key, row, before.get(key), where.dirty) for key, row in judged.worst.items()
               if touches(row, where.spans.get(row.path, ()))]
    changed.sort(key=lambda c: (-c.fresh_crap, c.path, c.start))
    return changed


def _change(key: tuple[str, str], row: ScoredRow, base: ScoredRow | None,
            dirty: Collection[str]) -> ChangedFunction:
    before = None if base is None else round(base.crap, CRAP_PLACES)
    fresh = round(row.crap, CRAP_PLACES)
    return ChangedFunction(row.path, row.long_name, key[1], row.start, before, fresh,
                           change_status(before, fresh), row.path in dirty)


def _regressions(judged: _Fresh, dirty: Collection[str]) -> list[RatchetRegression]:
    """Each mark the function it judges rose past: the function under the
    mark's own key, or the one `keys.carriers` says carries it."""
    regressions = []
    for entry in judged.marks.entries():
        key = judged.carried.get(mark_key(entry), mark_key(entry))
        row = judged.worst.get(key)
        # Compare at the precision the mark is STORED at: marks live as 4dp
        # strings, and cov = covered/total makes longer decimals routine — an
        # unrounded compare wedges an unchanged tree against its own mark.
        if row is not None and round(row.crap, 4) > entry.crap:
            regressions.append(_regression(entry, key, round(row.crap, 4), dirty))
    regressions.sort(key=_largest_rise_first)
    return regressions


def _paired(worst: dict[tuple[str, str], ScoredRow],
            baseline_rows: Sequence[ScoredRow]) -> list[tuple[tuple[str, str], ScoredRow]]:
    """(fresh key, baseline row) for each baseline row a fresh function answers
    to: its own key (a twin's ordinal included), or the key a signature edit
    carried it to, by the rule `keys.resolve` applies to marks."""
    before = keyed_rows(baseline_rows)
    moved = carried_keys(worst, before.keys())
    pairs = ((moved.get(key, key), row) for key, row in before.items())
    return [(key, row) for key, row in pairs if key in worst]


def keyed_rows(rows: Sequence[ScoredRow]) -> dict[tuple[str, str], ScoredRow]:
    """An earlier run's rows by ratchet key. A run a crapkit before within-line
    positions wrote can hold same-line twins no key tells apart: their rows are
    left out, so they never cross or damp, where keying them refuses the verify."""
    unkeyed = ambiguous_groups(rows, legacy_only=True)
    return rows_by_key([row for row in rows if (row.path, row.long_name) not in unkeyed])


def _crossing(judged: _Fresh, where: _Scope, key: tuple[str, str],
              base: ScoredRow) -> Crossing | None:
    """The crossing of the fresh function under KEY, or None when it is marked,
    sat over its ceiling at the baseline, is at or under it now, or the diff
    touched it."""
    row = judged.worst[key]
    ceiling = judged.ceiling(row)
    if _guarded(judged, key) or over_ceiling(round(base.crap, CRAP_PLACES), ceiling):
        return None
    if not over_ceiling(row.crap, ceiling) or touches(row, where.spans.get(row.path, ())):
        return None
    lane, dropped = where.drops.get(row.scope, ("", None))
    return Crossing(row.path, row.long_name, key[1], row.start, round(base.crap, CRAP_PLACES),
                    round(row.crap, CRAP_PLACES), row.ccn, row.cov, dropped, lane,
                    row.path in where.dirty)


def _guarded(judged: _Fresh, key: tuple[str, str]) -> bool:
    """Is the function's debt the ratchet's: a mark under its key, or one it carries?"""
    return key in judged.marks or key in judged.carried.values()


def _regression(entry: RatchetEntry, key: tuple[str, str], fresh: float, dirty) -> RatchetRegression:
    """The rise of the function under KEY past ENTRY's mark."""
    carried_from = None if key == mark_key(entry) else entry.long_name
    return RatchetRegression(key[0], key[1], entry.crap, fresh, key[0] in dirty, carried_from)


def _largest_rise_first(r: RatchetRegression) -> tuple:
    """The rise is rounded to the 4 places both scores hold, so equal rises tie
    and list by path. In binary floating point 10.3 - 10.1 is 0.20000000000000107
    and 20.3 - 20.1 is 0.1999999999999993: two marks that rose by 0.2 listed by
    that noise, and the refusal line names whichever came first."""
    return -round(r.fresh_crap - r.recorded, CRAP_PLACES), r.path


def unmarked_over_ceiling(fresh: list[ScoredRow], ratchet: list[RatchetEntry], target: int,
                          scope_targets: dict[str, int] | None = None,
                          *, allow_carry: bool = True) -> list[ScoredRow]:
    """Standing debt nothing guards: the worst row per ratchet key that sits over
    its ceiling with no mark under that key and none `keys.carriers` carries to
    it, worst first.

    The gate judges touched functions only and the ratchet check compares marks
    only, so a rise on one of these (coverage loss included) reaches no finding.
    A marked function that rose is a regression already; this is the debt
    `ratchet seed` was never run on.
    """
    worst = rows_by_key(fresh)
    marks = MarkIndex(ratchet).keys()
    guarded = {*marks, *(carried_keys(worst, marks).values() if allow_carry else ())}
    rows = [row for key, row in worst.items()
            if over_ceiling(row.crap, _ceiling(row, target, scope_targets)) and key not in guarded]
    rows.sort(key=_worst_first)
    return rows


def evaluate(
    *,
    fresh: list[ScoredRow],
    changed_ranges: dict[str, list[tuple[int, int]]],
    ratchet: list[RatchetEntry],
    baseline_failures: set[str],
    fresh_failures: set[str],
    target: int,
    scope_targets: dict[str, int] | None = None,
    dirty_paths: set[str] | None = None,
    test_files: Mapping[str, str] | None = None,
    unread: Mapping[str, str] | None = None,
    allow_carry: bool = True,
    baseline_rows: Sequence[ScoredRow] = (),
    lane_drops: Mapping[str, tuple[str, int | None]] | None = None,
    ccn_max: Callable[[str], int | None] | None = None,
    coverage_min: Callable[[str], float | None] | None = None,
    unmeasured_scopes: Collection[str] = (),
) -> Verdict:
    """`unread` is {path: why} for each file no reader could read; the gate
    refuses the ones the change or an uncommitted edit touched.
    `baseline_rows` are the baseline run's scored rows, which crossings are
    judged against, and `lane_drops` gives each scope its (lane, tests
    dropped since the baseline)."""
    dirty = dirty_paths or set()
    judged = _judged(fresh, changed_ranges, unread or {}, dirty, ratchet, target, scope_targets,
                     allow_carry, ccn_max, coverage_min)
    regressions, crossings, changed = _ratchet_check(
        _check_input(fresh, ratchet, target, scope_targets, allow_carry), baseline_rows,
        _Scope(changed_ranges, dirty, lane_drops or {}))
    new_failures = sorted(fresh_failures - baseline_failures)

    return settle_verdict(Verdict(
        ok=True,
        gate_violations=_gate_violations(judged, fresh, dirty, unmeasured_scopes),
        ratchet_regressions=regressions,
        new_failures=new_failures,
        dirty_failures=dirty_failure_ids(new_failures, dirty, test_files),
        forgiven_failures=tuple(sorted(fresh_failures & baseline_failures)),
        unread_files=judged.unread,
        carried=tuple(carried_of(breach, breach.path in dirty) for breach in judged.carried),
        crossings=tuple(crossings),
        changed_functions=tuple(changed),
        ccn_limit_violations=_ccn_limit_violations(judged, dirty),
        coverage_limit_violations=_coverage_limit_violations(judged, dirty),
    ))


def _check_input(fresh, ratchet, target: int, scope_targets: dict[str, int] | None,
                 allow_carry: bool = True) -> _Fresh:
    worst = rows_by_key(fresh)
    marks = MarkIndex(ratchet)
    return _Fresh(worst, marks, carried_keys(worst, marks.keys()) if allow_carry else {},
                   lambda row: _ceiling(row, target, scope_targets))


def damp_crossings(verdict: Verdict, over_before: Mapping[tuple[str, str], str]) -> tuple[Verdict, list[str]]:
    """The verdict without the crossings of functions an earlier trusted run of
    the fresh or the baseline's commit measured over their ceiling, and one
    stderr line for each: such a function's score bounces between measurements
    of one commit, so its crossing is not evidence (docs/ratchet.md).
    `over_before` maps each such (path, key name) to the run that measured it."""
    kept, held = _split_damped(verdict.crossings, over_before)
    if not held:
        return verdict, []
    lines = [_damped_line(c, over_before[(c.path, c.key_name)]) for c in held]
    return settle_verdict(verdict._replace(crossings=kept)), lines


def _split_damped(crossings: Sequence[Crossing], over_before: Mapping[tuple[str, str], str]
                  ) -> tuple[tuple[Crossing, ...], list[Crossing]]:
    """The crossings verify keeps, then the ones an earlier over-ceiling run holds back."""
    held = [c for c in crossings if (c.path, c.key_name) in over_before]
    return tuple(c for c in crossings if c not in held), held


def _damped_line(c: Crossing, earlier: str) -> str:
    return (f"  NO CROSSING  {c.path}  {c.long_name}: crap {c.baseline_crap} -> {c.crap}, but "
            f"{earlier} measured it over its ceiling; a score that bounces is not a crossing")
