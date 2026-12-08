"""`crapkit doctor` checks: does crapkit.toml still describe THIS repo? Pure."""
from __future__ import annotations

import ast
from collections.abc import Callable, Collection, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import date
from functools import cache
import os
import re
from pathlib import PurePath, PurePosixPath
from types import MappingProxyType
from typing import TYPE_CHECKING, NamedTuple

from .coverage_format import lane_format
from .gitpaths import readable
from .lane_command import refused_in_container
from .named import first_few
from .repotext import lenient
from .scaffold import DEFAULT_EXCLUDES
from .universe import LANGUAGE_EXTENSIONS, exclude_matcher, excluded, is_test_file, scopes_with_tests

from .config_contract import known_keys

if TYPE_CHECKING:
    from .scaffold import NpmPackage

_KNOWN = known_keys()


_ARRAY_TABLES = frozenset({"scope", "lane"})


class UnknownKey(NamedTuple):
    """One ignored key. The table travels with it: without it the reader cannot
    be told which spellings would have been accepted."""
    path: str   # dotted, as printed: "crapkit.churn_windo_months"
    table: str  # a key of _KNOWN; "" is the top level


# Sorted once at import, not once per rejected key: every unknown-key message
# quotes its whole table, so a config with twenty typos in [crapkit] sorted the
# same fifteen strings twenty times.
_VALID_KEYS = {table: tuple(sorted(keys)) for table, keys in _KNOWN.items()}


def valid_keys(table: str) -> tuple[str, ...]:
    """Everything crapkit reads in one table, sorted so a message never moves."""
    return _VALID_KEYS[table]


def table_label(table: str) -> str:
    """How the table is spelled in crapkit.toml. Arrays of tables double their
    brackets, so a suggestion can be pasted as written."""
    if not table:
        return "crapkit.toml"
    return f"[[{table}]]" if table in _ARRAY_TABLES else f"[{table}]"


def _unknown_in(table: str, mapping: dict, label: str) -> list[UnknownKey]:
    return [UnknownKey(f"{label}.{key}" if label else key, table)
            for key in mapping if key not in _KNOWN[table]]


def unknown_key_findings(raw: dict) -> list[UnknownKey]:
    """Keys crapkit silently ignores — usually typos — each with its table. The
    loader stays lenient (a config must survive version skew); doctor is where
    typos die."""
    problems = _unknown_in("", raw, "")
    for table in ("crapkit", "exclude"):
        problems += _unknown_in(table, raw.get(table, {}), table)
    for table in ("scope", "lane"):
        for row in raw.get(table, ()):
            problems += _unknown_in(table, row, f"{table} {row.get('name', '?')!r}")
    return problems


class Finding(NamedTuple):
    """One doctor line. FAIL decides the exit code, WARN never does, and an
    empty level is a continuation line (the file list under a scope)."""
    level: str
    text: str


_NO_TEMPLATE = (
    "scope {name!r} has a lane but no [crapkit.scoped_tests] template - "
    "`crapkit test-scoped` exits 3 on its files, so whoever edits them is handed "
    'no command to run their tests; add {name} = "<test command>" under '
    "[crapkit.scoped_tests]"
)


def scoped_test_gaps(lanes, scoped_tests) -> tuple[Finding, ...]:
    """Scopes a lane measures that `crapkit test-scoped` cannot run, sorted. WARN.

    Nothing is broken here: the lane runs, coverage lands, the gate holds. What
    is missing is the one command a start-editing packet can hand over, and the
    gap otherwise surfaces as an exit 3 in the middle of somebody's edit.

    The lanes are walked once, not once per scope: a config declaring a lane per
    package has more lanes than scopes, and this is a doctor line, not a survey.
    """
    templated = {scope for scope, _template in scoped_tests}
    laned = {scope for lane in lanes for scope in lane.scopes}
    return tuple(Finding("WARN", _NO_TEMPLATE.format(name=name))
                 for name in sorted(laned - templated))


_FILES_WITHOUT_TESTS = (
    "scope {name!r} {template} names {{files}} but no test file lives under {paths}: "
    "`{command}` would hand the runner source paths to collect from and find "
    "no tests (runner exit 5, crapkit exit 1); drop {{files}} so the template runs the "
    "whole suite, or point it at the tests"
)


def _files_without_tests(name: str, template: str, scope_paths: dict,
                         tested: frozenset[str]) -> bool:
    return name in scope_paths and "{files}" in template and name not in tested


def _template_noun(table: str) -> str:
    """How the FAIL names the template. 0.8.1's scoped_tests line predates a
    second template table and stays byte-identical; any other table is named."""
    return "template" if table == "scoped_tests" else f"[crapkit.{table}] template"


def files_template_gaps(templates, scope_paths: dict[str, tuple[str, ...]], tracked,
                        table: str = "scoped_tests",
                        command: str = "crapkit test-scoped") -> tuple[Finding, ...]:
    """A `{files}` template in [crapkit.<table>] on a scope whose declared paths
    hold no test file, sorted by scope. FAIL. `command` is the one that fills it.

    That template is the one init wrote for every python scope before 0.5.0,
    and on the ordinary pkg/ + tests/ layout it hands pytest a source file to
    collect from: `no tests ran`, runner exit 5, which four reporters read as
    the suite failing. A template for a scope the config does not declare is
    the loader's business, not this check's.
    """
    tested = scopes_with_tests(tracked, scope_paths)
    gaps = sorted(name for name, template in templates
                  if _files_without_tests(name, template, scope_paths, tested))
    return tuple(Finding("FAIL", _FILES_WITHOUT_TESTS.format(
        name=name, template=_template_noun(table), command=command,
        paths=", ".join(scope_paths[name]))) for name in gaps)


def _coverage_data_files(lanes) -> dict[str, str]:
    """Each lane's coverage data file, by lane name, for the lanes whose
    format's producer writes one (coverage_format's `data_file`)."""
    files = {lane.name: lane_format(lane).data_file(lane) for lane in lanes}
    return {name: path for name, path in files.items() if path is not None}


def _lanes_taken_in(base: str, files: dict[str, str]) -> tuple[str, ...]:
    """The lanes whose data files a lane on `base` touches. pytest-cov deletes
    every `<base>.*` beside `base` when a lane starts and combines them when it
    ends, which takes in another lane's `<base>.b` and the pieces it writes
    while it runs."""
    return tuple(name for name, path in files.items() if path == base or (
        path.startswith(base + ".") and os.sep not in path[len(base) + 1:]))


def shared_coverage_data(lanes) -> tuple[tuple[str, ...], ...]:
    """The names of coveragepy lanes whose data files one of them deletes and
    combines, one group per such lane's file.

    Two lanes on one file collide on it: coverage.py's sqlite file refuses the
    second writer with `table coverage_schema already exists`. A lane left on
    `.coverage` beside one on `.coverage.b` deletes the other's pieces while
    it writes them, which Windows refuses with WinError 32."""
    files = _coverage_data_files(lanes)
    groups = {base: _lanes_taken_in(base, files) for base in files.values()}
    return tuple(names for _, names in sorted(groups.items()) if len(names) > 1)


def shared_data_words(names: tuple[str, ...]) -> tuple[str, str]:
    """What one group shares and the fix, in the words doctor and doctor --tune
    both print."""
    listed = ", ".join(repr(name) for name in names)
    each = " and ".join(f"env = {{ COVERAGE_FILE = \".coverage.{name}\" }} in lane {name!r}"
                        for name in names)
    return (f"lanes {listed} write coverage.py data files that one of them deletes and combines",
            f"give each lane its own COVERAGE_FILE, for example {each}")


class Knobs(NamedTuple):
    max_parallel_lanes: int
    analysis_workers: int
    mutation_workers: int
    shared: tuple[tuple[str, ...], ...] = ()  # lane groups that held the slots at 1


def suggest_knobs(*, cpus: int, lanes: int, shared: tuple[tuple[str, ...], ...] = ()) -> Knobs:
    """Advisory parallelism for this machine.

    One core stays for the shell watching the run. Parallel lanes can run up
    to one per core and never more than the declared lanes; a mutation worker
    holds a whole suite in memory and gets a quarter of the box. Lanes sharing
    a coverage.py data file hold the lane slots at 1.
    """
    slots = 1 if shared else max(1, min(lanes, cpus))
    return Knobs(max_parallel_lanes=slots,
                 analysis_workers=max(1, cpus - 1),
                 mutation_workers=max(1, cpus // 4), shared=shared)


def parallel_seconds(durations: tuple[float, ...], slots: int) -> float:
    """Makespan of these lanes on `slots` runners, longest first (LPT).

    An estimate, never a promise: lanes contend for the same cores and disk.
    LPT is not always the best split either. Graham (1969) bounds it at
    4/3 - 1/(3 x slots) times the optimal makespan, and five lanes already
    reach that bound: (3, 3, 2, 2, 2) on 2 slots gives 7.0 where 6.0 is
    possible, by running 3 and 3 on one slot and the three 2s on the other.
    """
    ends = [0.0] * max(1, slots)
    for seconds in sorted(durations, reverse=True):
        ends[ends.index(min(ends))] += seconds
    return max(ends)


def _cost_line(slots: int, durations: tuple[float, ...], unmeasured: tuple[str, ...]) -> str:
    if not durations:
        return "# lane cost: no durations recorded yet - suggested from the cpu count alone"
    return (f"# lane cost: {sum(durations):.1f}s serial -> "
            f"~{parallel_seconds(durations, slots):.1f}s across {slots} lane slot(s)"
            + _unmeasured_words(len(durations), unmeasured))


def _unmeasured_words(known: int, unmeasured: tuple[str, ...]) -> str:
    """Both numbers are lower bounds once a lane has no duration, so the line
    says how many lanes it counted and names the rest."""
    if not unmeasured:
        return ""
    names = ", ".join(repr(name) for name in unmeasured)
    return (f" for {known} of {known + len(unmeasured)} lanes; cost unknown for {names}, "
            "which recorded no duration yet (crapkit coverage records one when it runs a lane)")


def _held_lines(shared: tuple[tuple[str, ...], ...]) -> list[str]:
    out = []
    for names in shared:
        what, fix = shared_data_words(names)
        out.append(f"# held at 1: {what}, and two of them at once can fail one lane; "
                   f"{fix}, then rerun doctor --tune")
    return out


def tune_lines(*, cpus: int, knobs: Knobs, durations: tuple[float, ...],
               unmeasured: tuple[str, ...] = ()) -> list[str]:
    """Paste-ready [crapkit] knob lines plus what the suggestion was based on.
    `unmeasured` names the lanes whose cost is unknown; the cost line leaves
    them out of its sum and says so."""
    return [f"# doctor --tune: suggestions for {cpus} cpu(s); nothing was written",
            "[crapkit]",
            f"max_parallel_lanes = {knobs.max_parallel_lanes}",
            *_held_lines(knobs.shared),
            f"analysis_workers = {knobs.analysis_workers}",
            f"mutation_workers = {knobs.mutation_workers}",
            _cost_line(knobs.max_parallel_lanes, durations, unmeasured)]


class ArtifactLitter(NamedTuple):
    """One lane output written outside .crapkit/. The lane travels with the path
    because a tree with fifteen coverage directories in it cannot say which lane
    made which."""
    lane: str
    path: str


_STORE_DIR = ".crapkit"


def _first_part(path: str) -> str:
    """`path` comes from the loaded config, already spelled with `/`
    (repopath's declared entry)."""
    return path.partition("/")[0]


def scope_top_dirs(scopes) -> frozenset[str]:
    """The top-level directory of every declared scope path.

    A lane that writes inside a package it measures (web/coverage/ beside
    web/src) is that package's business, not root litter.
    """
    return frozenset(_first_part(path) for scope in scopes for path in scope.paths)


def _artifact_top(path: str) -> str:
    """The top-level directory this artifact lands in, or "" for a repo-root
    file — which has no directory to be excused by."""
    return _first_part(path) if "/" in path else ""


def _lane_outputs(lane) -> tuple[str, ...]:
    return tuple(path for path in (lane.artifact, lane.results_artifact) if path)


def artifact_litter(lanes, scope_tops: frozenset[str]) -> tuple[ArtifactLitter, ...]:
    """Lane outputs that dirty the consumer's tree: a file at the repo root, or a
    top-level directory that is neither .crapkit/ nor a scope's own tree.

    Reported per path, in declaration order: a lane arguing about its coverage
    file usually drops a junit report beside it, and folding the two into one
    finding leaves the second one unnamed.
    """
    clean = {_STORE_DIR, *scope_tops}
    return tuple(ArtifactLitter(lane.name, path) for lane in lanes
                 for path in _lane_outputs(lane) if _artifact_top(path) not in clean)


_UNMATCHED_INPUT = (
    "lane {lane!r}: inputs entry {entry!r} matches no file that is tracked, or untracked "
    "and not ignored, so --reuse-unchanged never sees a change through it; fix the "
    "spelling or drop the entry"
)


def _under(entry: str, path: str) -> bool:
    return entry == "." or path == entry or path.startswith(f"{entry}/")


def _matches_nothing(entry: str, visible: tuple[str, ...]) -> bool:
    return not any(_under(entry, path) for path in visible)


def unmatched_inputs(lanes, visible: tuple[str, ...]) -> tuple[Finding, ...]:
    """Lane `inputs` entries no visible path falls under. FAIL: git reads an entry
    as a literal pathspec, so a typo such as `scr` for `src` matches nothing and
    keeps the lane reusable while its real sources change. The config still
    loads, so a path created later is only doctor's problem until it exists."""
    return tuple(Finding("FAIL", _UNMATCHED_INPUT.format(lane=lane.name, entry=entry))
                 for lane in lanes for entry in lane.inputs
                 if _matches_nothing(entry, visible))


_UNMATCHED_GLOB = (
    "[exclude] glob {written!r} matches no tracked file{read_as}, so it excludes nothing; "
    "fix the path or delete the glob"
)


def _glob_matches_any(glob: str, lowered: list[str]) -> bool:
    match = exclude_matcher((glob,))
    return any(match(path) for path in lowered)


def _read_as(written: str, read: str) -> str:
    return "" if written == read else f" (read as {read!r})"


def unmatched_globs(globs: tuple[tuple[str, str], ...], tracked: list[str]) -> tuple[Finding, ...]:
    """Each [exclude] glob that matches no tracked file, quoted as written. WARN.

    `globs` pairs each glob as crapkit.toml holds it with the glob the loader
    reads. A glob that matches nothing excludes nothing, silently: generated
    files stay scored and doctor said `no problems found`. The tracked list is
    the whole of it, before any exclusion, so a glob under a test directory
    that already leaves the corpus still counts as matching."""
    lowered = [path.lower() for path in tracked]
    return tuple(Finding("WARN", _UNMATCHED_GLOB.format(written=written,
                                                        read_as=_read_as(written, read)))
                 for written, read in globs if not _glob_matches_any(read, lowered))


def backslash_names(tracked: list[str]) -> tuple[Finding, ...]:
    """Tracked files whose name holds `\\`, which a POSIX tree may carry. WARN.
    crapkit.toml, coverage reports and JUnit ids read `\\` as a directory
    separator on every OS, so such a file cannot be measured, and nothing else
    says why it scores untested."""
    named = [path for path in tracked if "\\" in path]
    if not named:
        return ()
    return (Finding("WARN", f"{len(named)} tracked file(s) hold \\ in their name, which crapkit "
                            "does not support: crapkit.toml, coverage reports and JUnit ids read "
                            "\\ as a directory separator, so such a file cannot be measured: "
                            f"{', '.join(named)}; rename each without the \\"),)


_UNLISTED = (
    "{count} tracked file(s) are in a language no scope lists, so nothing scores them: "
    "{groups}; add {languages} to a scope's languages = [...] (docs/configuration.md#scope)"
)

_SUFFIX_LANGUAGE = {suffix: language for language, suffixes in LANGUAGE_EXTENSIONS.items()
                    for suffix in suffixes}

_PATHS_NAMED = 5  # paths the warning names per extension before it counts the rest


def _unlisted_suffixes(scopes) -> dict[str, list[str]]:
    """An empty path list per suffix of each language no scope lists, in the
    order LANGUAGE_EXTENSIONS gives them."""
    listed = {language for scope in scopes for language in scope.languages}
    return {suffix: [] for suffix, language in _SUFFIX_LANGUAGE.items() if language not in listed}


def _countable(tracked: list[str], exclude_globs: tuple[str, ...]) -> list[str]:
    """The tracked paths a scope listing their language would score: UTF-8
    names outside test and dot-directories, the [exclude] globs and the trees
    init excludes by default."""
    match_glob = exclude_matcher((*exclude_globs, *DEFAULT_EXCLUDES))
    return [path for path in tracked if readable(path) and not excluded(path, match_glob)]


def _named_paths(paths: list[str]) -> str:
    rest = len(paths) - _PATHS_NAMED
    named = ", ".join(paths[:_PATHS_NAMED])
    return f"{named} and {rest} more" if rest > 0 else named


def _unlisted_text(groups: dict[str, list[str]]) -> str:
    named = ", ".join(f"{suffix} {len(paths)} ({_named_paths(paths)})"
                      for suffix, paths in groups.items())
    languages = ", ".join(dict.fromkeys(_SUFFIX_LANGUAGE[suffix] for suffix in groups))
    count = sum(len(paths) for paths in groups.values())
    return _UNLISTED.format(count=count, groups=named, languages=languages)


def unlisted_language_files(tracked: list[str], cfg) -> tuple[Finding, ...]:
    """Tracked files in a language crapkit measures but no scope lists. WARN.

    The scan only sees extensions a scope's languages claim, so these files
    are scored by nothing and named nowhere else. The extension folds case,
    as lizard's reader choice does. A file in a listed language that no scope
    path owns is the scan's unclaimed FAIL, not this warning."""
    found = _unlisted_suffixes(cfg.scopes)
    for path in _countable(tracked, cfg.exclude_globs):
        found.get(os.path.splitext(path)[1].lower(), []).append(path)
    groups = {suffix: paths for suffix, paths in found.items() if paths}
    return (Finding("WARN", _unlisted_text(groups)),) if groups else ()


_PLAIN_FILE_MODE = "100644"  # git's non-executable file; 100755 is the armed one


def non_executable_hooks(modes: dict[str, str]) -> tuple[str, ...]:
    """Committed hook files git will silently skip, in path order.

    A hook whose index mode is 100644 does not run on Linux or macOS, so
    `core.hooksPath` installs a gate that never fires. Only plain files are
    reported: a symlink (120000) or a gitlink (160000) is not a mode
    `git update-index --chmod=+x` would fix.
    """
    return tuple(sorted(path for path, mode in modes.items()
                        if mode == _PLAIN_FILE_MODE))


class UnmeasuredDir(NamedTuple):
    directory: str
    functions: int
    example_test: str


@dataclass
class _DirStats:
    """One directory's share of a run: how many functions it holds, how many of
    them carry a verdict other than untested, and the file stems and language
    families to match a test on."""
    functions: int = 0
    others: int = 0
    stems: set = field(default_factory=set)
    families: set = field(default_factory=set)


_TEST_DIR_PARTS = frozenset({"test", "tests", "__tests__", "spec", "specs"})


def _dir_of(path: str) -> str:
    return path.rpartition("/")[0]


def _stem_of(path: str) -> str:
    return path.rsplit("/", 1)[-1].split(".")[0]


# One family per coverage parser, not one per lizard reader: a vitest run
# measures .ts, .tsx, .js and the .vue components beside them as one suite, and
# its tests are .spec.ts whatever the component is. Every other language is its
# own family.
_JS_FAMILY = frozenset({"javascript", "typescript", "tsx", "vue"})


def _family_of(path: str) -> str | None:
    """The language family a path's extension puts it in, or None for a file
    no lizard reader parses (a .md, a .json, a .txt)."""
    for language, extensions in LANGUAGE_EXTENSIONS.items():
        if path.endswith(extensions):
            return "javascript" if language in _JS_FAMILY else language
    return None


def _subject_stem(path: str) -> str | None:
    """The source stem a test file names, or None when the name is not a test.
    Four conventions cover every runner crapkit parses: foo.test.ts, foo.spec.ts,
    test_foo.py, foo_test.py. The extension has to be one a reader parses:
    docs/_mermaid_test.md is named like a test and is not one."""
    name = path.rsplit("/", 1)[-1]
    stem = _stem_of(path)
    if _family_of(path) is None:
        return None
    if ".test." in name or ".spec." in name:
        return stem
    if stem.startswith("test_"):
        return stem[len("test_"):]
    if stem.endswith("_test"):
        return stem[:-len("_test")]
    return None


def _path_parts(path: str) -> tuple[str, ...]:
    return tuple(p for p in path.split("/") if p)


def _mirrored_parts(test_dir: str) -> tuple[str, ...]:
    return tuple(p for p in _path_parts(test_dir) if p not in _TEST_DIR_PARTS)


def _mirrors(test_dir: str, source_dir: str) -> bool:
    """A tests/ mirror: the test directory, with its test-named components
    dropped, is a path suffix of the source directory. tests/api mirrors src/api;
    a flat tests/ mirrors nothing, or it would claim the whole repo, and a
    directory with no test-named component (a root src/) is no tests/ tree."""
    parts = _mirrored_parts(test_dir)
    if not parts or len(parts) == len(_path_parts(test_dir)):
        return False
    return parts == _path_parts(source_dir)[-len(parts):]


def _nearest_below(directory: str, candidates: tuple[str, ...]) -> str | None:
    """The test below the directory with the fewest path components, then the
    first alphabetically. The repo root has nothing below it: "below the root"
    would be the whole repo."""
    below = (p for p in candidates if _dir_of(p).startswith(directory + "/"))
    return min(below, key=lambda p: (len(_path_parts(p)), p), default=None)


def _tests_by_family(tracked: list[str]) -> dict[str, tuple[str, ...]]:
    """The tracked test files, sorted, under the language family each is in."""
    by_family: dict[str, list[str]] = {}
    for path in sorted(p for p in tracked if _subject_stem(p)):
        by_family.setdefault(_family_of(path), []).append(path)
    return {family: tuple(paths) for family, paths in by_family.items()}


def _first(paths: tuple[str, ...], qualifies) -> str | None:
    return next((p for p in paths if qualifies(p)), None)


def _matching_test(directory: str, stems: set, families: set,
                   tests: dict[str, tuple[str, ...]]) -> str | None:
    """The tracked test file that names this directory's code, the nearest first:
    a test in the directory, then the nearest one below it, then a tests/ mirror
    of the directory, then a same-stem test anywhere (tests/test_parser.py for
    core/parser.py).

    Every tier only looks at tests in `families`, the language families of
    the files the store scored here. The directory's other files do not count: a Python
    directory with a static/ folder of .js below it is still Python, and on a
    repo with twenty handler.test.ts files a stem alone paired a Python
    directory with a TypeScript test.
    """
    candidates = tuple(sorted(p for family in families for p in tests.get(family, ())))
    tiers = (lambda: _first(candidates, lambda p: _dir_of(p) == directory),
             lambda: _nearest_below(directory, candidates),
             lambda: _first(candidates, lambda p: _mirrors(_dir_of(p), directory)),
             lambda: _first(candidates, lambda p: _subject_stem(p) in stems))
    return next(filter(None, (tier() for tier in tiers)), None)


def _group_dirs(counts) -> dict[str, _DirStats]:
    stats: dict[str, _DirStats] = {}
    for path, functions, others in counts:
        entry = stats.setdefault(_dir_of(path), _DirStats())
        entry.functions += functions
        entry.others += others
        entry.stems.add(_stem_of(path))
        entry.families.add(_family_of(path))
    return stats


def unmeasured_directories(counts, tracked: list[str]) -> tuple[UnmeasuredDir, ...]:
    """Directories where EVERY scored function is flag "untested" and a test file
    for that directory exists anyway.

    That combination is a tooling gap, not a testing gap: the lane runs, the
    tests pass, and the lane's own include list never looks at this code. One
    measured function anywhere in the directory clears it.

    `counts` is the run grouped per path, the shape SnapshotStore.count_by_path
    returns: (path, functions, functions flagged anything but untested). The
    store groups a hundred thousand rows into a few thousand paths and leaves
    the coverage_optional scopes out, so the rule never reads a scored row.
    """
    test_files = _tests_by_family(tracked)
    found = []
    for directory, stats in sorted(_group_dirs(counts).items()):
        example = _matching_test(directory, stats.stems, stats.families, test_files) \
            if not stats.others else None
        if example:
            found.append(UnmeasuredDir(directory, stats.functions, example))
    return tuple(found)


# --- the plugin handshake -----------------------------------------------------
#
# The plugin and the CLI are two artifacts with one version number between them.
# A plugin ahead of the CLI spawns a subcommand argparse does not have and turns
# every edit on the machine into a usage dump; a plugin behind it registers a
# hook the CLI would answer and nobody asked. Neither side notices on its own,
# so `doctor --plugin-root` asks. Pure: the caller reads the two files.

# The commands that move an installed plugin to the marketplace's current copy,
# and what makes a running client load it, per harness. `claude plugin install`
# over an older install prints "already installed" and moves nothing. The
# update runs once per scope that holds the install (see InstallScope). A
# Codex marketplace is added at a release tag, and `codex plugin marketplace
# upgrade` keeps it at that tag, so Codex's refresh adds it again at the tag
# of the CLI's release ({version}).
CODEX_MARKETPLACE_ADD = ("codex plugin marketplace add https://github.com/JeanFrancoisGagne/crapkit.git "
                         "--ref v{version} --sparse .claude-plugin --sparse plugin")
_PLUGIN_UPDATE = {
    "claude": (("claude plugin marketplace update crapkit",),
               ("claude plugin update crapkit@crapkit --scope {scope}",),
               "restart Claude Code's sessions"),
    "codex": (("codex plugin marketplace remove crapkit", CODEX_MARKETPLACE_ADD),
              ("codex plugin add crapkit@crapkit",), "start a new Codex task"),
}
_PLAIN_RELEASE = re.compile(r"\d+(?:\.\d+)*")


class InstallScope(NamedTuple):
    """One scope Claude Code's installed_plugins.json records an install under,
    and the project directory a project or local install belongs to.

    Claude Code picks which project a `--scope project` or `--scope local`
    command acts on from the directory it runs in: outside it, `claude plugin
    update` moved the first project install on the list, and `claude plugin
    install` writes to whatever project the shell stands in. So a repair names
    that directory.
    """
    scope: str
    project: str | None = None


USER_SCOPE = (InstallScope("user"),)


def _for_scope(commands: tuple[str, ...], at: InstallScope) -> str:
    spelled = ", then ".join(f"`{command.format(scope=at.scope)}`" for command in commands)
    return f"{spelled} (run in {at.project})" if at.project else spelled


def _for_each_scope(commands: tuple[str, ...], scopes: tuple[InstallScope, ...]) -> str:
    """`commands` spelled once per scope that holds the install, in the order
    installed_plugins.json lists them; the user scope when none is known."""
    return "; ".join(_for_scope(commands, at) for at in scopes or USER_SCOPE)


class InPlace(NamedTuple):
    """A local directory marketplace Claude Code loads the plugin from in
    place, and the commands that update it and restore one of its files:
    `git -C DIR pull` and `git -C ROOT checkout --` for a git checkout, None
    for a directory that is no checkout. `claude plugin update` only refreshes
    the cache copy, which is not the one that runs."""
    marketplace: str
    pull: str | None = None
    checkout: str | None = None


_LOADS_IN_PLACE = ("(Claude Code loads it in place from the local directory marketplace at {at}, "
                   "and `claude plugin update` does not change it)")

# The commands that put an install's files back, per harness. `claude plugin
# update` keeps an install whose version did not move, so a file it holds wrong
# comes back only through a reinstall, run once per scope that holds it.
_REINSTALL = {"claude": ("claude plugin uninstall crapkit@crapkit --scope {scope}",
                         "claude plugin install crapkit@crapkit --scope {scope}"),
              "codex": ("codex plugin remove crapkit@crapkit", "codex plugin add crapkit@crapkit")}


class _Install(NamedTuple):
    """The install a line is about: where it is, the harness that installed
    it, the scopes that hold it, and the directory Claude Code loads it from
    in place, if any."""
    where: str
    harness: str
    scopes: tuple[InstallScope, ...]
    in_place: InPlace | None


class _Repairs(NamedTuple):
    """How each side moves: the plugin's commands after "update it", what
    makes a running client load it, the CLI's upgrade, and the clause that
    brings back a hooks file doctor cannot read."""
    plugin: str
    reload: str
    cli: str
    hooks: str


def _in_place_fix(where: str, cli_version: str, in_place: InPlace) -> str:
    how = (f"with `{in_place.pull}`" if in_place.pull
           else f"by copying crapkit {cli_version}'s plugin/ directory over {where}")
    return f"{how} " + _LOADS_IN_PLACE.format(at=in_place.marketplace)


def _plugin_fix(install: _Install, cli_version: str) -> str:
    """How the plugin moves: its local directory, when Claude Code loads it
    in place, else its harness's update, once per scope that holds it."""
    if install.in_place:
        return _in_place_fix(install.where, cli_version, install.in_place)
    fetch, update, _ = _PLUGIN_UPDATE[install.harness]
    fetched = ", then ".join(f"`{command.format(version=cli_version)}`" for command in fetch)
    return f"with {fetched}, then {_for_each_scope(update, install.scopes)}"


def _restore(install: _Install, cli_version: str, file: str) -> str:
    """The clause that brings back one of the plugin's files: from git or
    crapkit's own copy in the directory Claude Code loads in place, else the
    harness's reinstall, once per scope that holds the install."""
    in_place = install.in_place
    if in_place is None:
        return f"reinstall it with {_for_each_scope(_REINSTALL[install.harness], install.scopes)}"
    how = (f"with `{in_place.checkout} {file}`" if in_place.checkout
           else f"by copying crapkit {cli_version}'s plugin/{file} to {file} under {install.where}")
    return f"restore it {how} " + _LOADS_IN_PLACE.format(at=in_place.marketplace)


def plugin_harness(where: str, codex_home: str | None) -> str:
    """"codex" for a plugin Codex installed (under CODEX_HOME, or a .codex
    directory), else "claude"."""
    parts = PurePath(where).parts
    under_home = bool(codex_home) and PurePath(where).is_relative_to(codex_home)
    return "codex" if under_home or ".codex" in parts else "claude"


def _plain(version: str) -> tuple[int, ...] | None:
    return tuple(int(n) for n in version.split(".")) if _PLAIN_RELEASE.fullmatch(version) else None


def _behind(version: str, cli_version: str) -> str | None:
    """"plugin" or "cli" when both are plain releases, else None: a
    pre-release or a local build does not order against a release plainly
    enough to send someone to one repair."""
    plugin, cli = _plain(version), _plain(cli_version)
    if plugin is None or cli is None:
        return None
    return "plugin" if plugin < cli else "cli"


def _repair(behind: str | None, repairs: _Repairs) -> str:
    if behind == "plugin":
        return f"The plugin is behind; update it {repairs.plugin}, and {repairs.reload}."
    if behind == "cli":
        return f"The CLI is behind; upgrade it with `{repairs.cli}`."
    return (f"Update whichever is behind: the plugin {repairs.plugin}; the CLI "
            f"with `{repairs.cli}`.")


def _version_gap(where: str, version: str, cli_version: str, cli_where: str,
                 repairs: _Repairs) -> str | None:
    """One line naming both numbers, the executable the second one came from,
    which side is behind, and the commands that move it.

    The plugin's repair (`repairs.plugin`) is its harness's: Claude Code's
    update lines, one per scope that holds the install, Codex's refresh for a
    plugin Codex installed, or an update of the local directory Claude Code
    loads it from in place. The CLI's is the upgrade of the installer that owns
    the launcher. Both are named when the versions do not order plainly.

    `cli_where` is the console script the plugin will spawn, which on a machine
    with a venv crapkit and a pipx crapkit is not the module answering this
    question. The path rides this line rather than a line of its own: agreement
    is silence here, and a line printed on success is a line people stop
    reading.

    The plugin repair is the README's refresh pair. The plugin is already
    installed, so `claude plugin install` only answers that it is and leaves
    the old version where the hooks run it.
    """
    if version == cli_version:
        return None
    return (f"crapkit doctor: the plugin at {where} is version {version}, and the crapkit "
            f"its hooks spawn ({cli_where}) is {cli_version}. "
            + _repair(_behind(version, cli_version), repairs))


def _supported_set(supported: str | Collection[str]) -> frozenset[str]:
    return frozenset({supported}) if isinstance(supported, str) else frozenset(supported)


def _protocol_order(protocol: str) -> tuple[bool, tuple[int, ...], str]:
    parsed = _plain(protocol)
    return parsed is None, parsed or (), protocol


def _sorted_protocols(protocols: Collection[str]) -> list[str]:
    return sorted(protocols, key=_protocol_order)


def _compare_protocol(protocol: str, low: tuple[int, ...], high: tuple[int, ...]) -> str | None:
    parsed = _plain(protocol)
    if parsed is None:
        return None
    if parsed < low:
        return "plugin"
    return "cli" if parsed > high else None


def _supported_bounds(supported: frozenset[str]) -> tuple[tuple[int, ...], tuple[int, ...]] | None:
    parsed = [v for v in map(_plain, supported) if v is not None]
    return (min(parsed), max(parsed)) if parsed and len(parsed) == len(supported) else None


def _protocol_behind(odd: list[str], supported: frozenset[str]) -> str | None:
    """"plugin" when every odd protocol is older than all supported protocols,
    "cli" when every odd one is newer, else None."""
    bounds = _supported_bounds(supported)
    if bounds is None:
        return None
    sides = {_compare_protocol(protocol, *bounds) for protocol in odd}
    return sides.pop() if len(sides) == 1 else None


def _protocol_gap(where: str, protocols: tuple[str, ...] | None,
                  supported: str | Collection[str], repairs: _Repairs) -> str | None:
    """One line when a hook asks for a protocol this CLI does not answer,
    naming the side that is behind and the commands that move it.

    A handler naming no `--protocol` at all is not a gap: argparse defaults it,
    and the default is supported. `None` is a plugin whose hooks file is missing
    or unreadable, and its line names how the file comes back.
    """
    if protocols is None:
        return (f"crapkit doctor: the plugin at {where} has no readable hooks/hooks.json; "
                f"{repairs.hooks}, and {repairs.reload} before relying on its advisory hook.")
    accepted = _supported_set(supported)
    odd = _sorted_protocols(set(protocols) - accepted)
    if not odd:
        return None
    answered = ", ".join(_sorted_protocols(accepted))
    return (f"crapkit doctor: the plugin at {where} asks for hook protocol {', '.join(odd)}; "
            f"this crapkit answers {answered}, so `claude-hook` exits 0 silent on every edit. "
            + _repair(_protocol_behind(odd, accepted), repairs))


def _deprecated_protocol(where: str, protocols: tuple[str, ...] | None,
                         supported: str | Collection[str], repairs: _Repairs,
                         harness: str = "claude") -> str | None:
    """One note line when a Claude plugin still uses protocol 1 over a CLI that also answers protocol 2.

    Codex runs its own `.codex-plugin/plugin.json` hooks (`codex-hook`), not `claude-hook --protocol 1/2`,
    so a Codex install carrying `hooks/hooks.json` alongside it must not get a `--protocol 2` deprecation note.
    """
    accepted = _supported_set(supported)
    if harness == "codex" or protocols is None or not ({"1", "2"} <= accepted) or "1" not in protocols:
        return None
    return (f"crapkit doctor: note: the plugin at {where} uses hook protocol 1, which is kept "
            f"for one minor release; move to `--protocol 2` ({repairs.plugin}, and {repairs.reload}).")


class HookEntry(NamedTuple):
    """One registered hook matcher: its event name and matcher pattern."""
    event: str
    matcher: str


def _wildcard_matcher(matcher: str) -> bool:
    return matcher in ("", "*", ".*")


def _matcher_tokens(matcher: str) -> tuple[str, ...]:
    return tuple(tok for tok in matcher.split("|") if tok)


def _regex_matches_token(pattern: str, token: str) -> bool:
    try:
        return re.fullmatch(pattern, token) is not None
    except re.error:
        return False


def _regex_overlaps(pattern: str, tokens: tuple[str, ...]) -> bool:
    return any(_regex_matches_token(pattern, tok) for tok in tokens)


def _matchers_overlap(left: str, right: str) -> bool:
    """Whether two Claude Code hook matchers can fire on the same tool."""
    if _wildcard_matcher(left) or _wildcard_matcher(right):
        return True
    left_tokens, right_tokens = _matcher_tokens(left), _matcher_tokens(right)
    if set(left_tokens) & set(right_tokens):
        return True
    return _regex_overlaps(left, right_tokens) or _regex_overlaps(right, left_tokens)


def _overlapping_matcher(entry: HookEntry, plugin_entries: tuple[HookEntry, ...]) -> str | None:
    """First plugin matcher on the same event that `entry` overlaps, or None."""
    for registered in plugin_entries:
        if registered.event == entry.event and _matchers_overlap(entry.matcher, registered.matcher):
            return registered.matcher
    return None


def duplicate_settings_hooks(settings_path: str, entries: tuple[HookEntry, ...],
                             plugin_entries: tuple[HookEntry, ...]) -> list[str]:
    """One line per hand-registered `crapkit claude-hook` entry in `settings_path`
    whose matcher overlaps a matcher the plugin registers."""
    lines: list[str] = []
    for entry in entries:
        overlap = _overlapping_matcher(entry, plugin_entries)
        if overlap is None:
            continue
        shown = entry.matcher or "*"
        lines.append(
            f"crapkit doctor: {settings_path} registers a hand-written `crapkit claude-hook` "
            f"hook on {entry.event} ({shown}), which overlaps the plugin's {overlap} hook as a "
            f"duplicate; remove the duplicate entry from {settings_path}."
        )
    return lines


_NOT_A_ROOT = ("crapkit doctor: the plugin at {where} has no .claude-plugin/plugin.json, so it is "
               "no plugin root; name the plugin root or a directory above it, or run `crapkit "
               "doctor --plugin-root` with no PATH to check the installs Claude Code and Codex "
               "recorded.")


# What a manifest on disk that gives no version is. A file that does not parse
# is not a JSON object either.
_MANIFEST_FAULTS = {
    "not-an-object": "has a .claude-plugin/plugin.json that is not a JSON object",
    "unversioned": "has a .claude-plugin/plugin.json with no version string",
}


def _no_manifest(install: _Install, cli_version: str, fault: str) -> str:
    """The line for a root with no version to read: no manifest at all, which
    is a directory that is no plugin root, or one that is there and names no
    version, which is an install to put back."""
    if fault == "missing":
        return _NOT_A_ROOT.format(where=install.where)
    return (f"crapkit doctor: the plugin at {install.where} {_MANIFEST_FAULTS[fault]}, so it has "
            f"no version to compare; "
            f"{_restore(install, cli_version, '.claude-plugin/plugin.json')}, and "
            f"{_PLUGIN_UPDATE[install.harness][2]}.")


_STALE_COPY = (
    "crapkit doctor: the plugin at {where} is version {version}, and so is the marketplace's copy "
    "at {source}, but {count} between them ({named}); `claude plugin update` keeps an install "
    "whose version did not move, so reinstall it with {reinstall}, and restart Claude Code's "
    "sessions."
)


def _files_differ(count: int) -> str:
    return "1 file differs" if count == 1 else f"{count} files differ"


def stale_copy(*, where: str, version: str | None, source: str, source_version: str | None,
               differing: tuple[str, ...], scopes: tuple[InstallScope, ...]) -> str | None:
    """One line when an install and the marketplace's copy carry one version
    and different files. Main between releases keeps the release's version
    string, so `claude plugin update` answers "already at the latest version"
    and the install keeps the release's files. A different version is the
    update's business, and says nothing here. The reinstall is named once per
    scope that holds the install."""
    if not differing or version != source_version:
        return None
    return _STALE_COPY.format(where=where, version=version, source=source,
                              reinstall=_for_each_scope(_REINSTALL["claude"], scopes),
                              count=_files_differ(len(differing)), named=first_few(differing))


def plugin_handshake(*, where: str, version: str | None, cli_version: str, cli_where: str,
                     protocols: tuple[str, ...] | None, supported: str | Collection[str],
                     harness: str = "claude",
                     cli_upgrade: str = "python -P -m pip install --upgrade crapkit",
                     scopes: tuple[InstallScope, ...] = USER_SCOPE,
                     in_place: InPlace | None = None,
                     manifest_fault: str = "missing") -> list[str]:
    """Every disagreement between an installed plugin and this CLI, one per
    line, each naming the command that closes it.

    Empty is the answer that matters: the two agree, and a check that prints on
    success is a check people stop reading.

    A manifest with no version ends it. There is no version to compare, and a
    protocol line printed underneath would bury the one fact that explains
    both. `manifest_fault` says why there is none: the file is `missing`, a
    directory that is no plugin root, or it is there and `not-an-object` or
    `unversioned`, an install to put back. A file that parsed and named no
    version string read as a missing file, which sent the reader looking for a
    file that was there.
    """
    install = _Install(where, harness, scopes, in_place)
    if version is None:
        return [_no_manifest(install, cli_version, manifest_fault)]
    repairs = _Repairs(_plugin_fix(install, cli_version), _PLUGIN_UPDATE[harness][2], cli_upgrade,
                       _restore(install, cli_version, "hooks/hooks.json"))
    lines = (_version_gap(where, version, cli_version, cli_where, repairs),
             _protocol_gap(where, protocols, supported, repairs),
             _deprecated_protocol(where, protocols, supported, repairs, harness))
    return [line for line in lines if line]


_SESSION_BEHIND = {"plugin": "The plugin is behind", "cli": "The CLI is behind"}


def session_version_line(plugin_version: str | None, cli_version: str) -> str | None:
    """One ASCII line when the plugin and the CLI on PATH are different plain
    releases, naming both, which side is behind, which CLI judges edits, and
    `crapkit doctor --plugin-root`. None when they match or either is missing
    or not a plain release."""
    if not plugin_version or plugin_version == cli_version:
        return None
    behind = _behind(plugin_version, cli_version)
    if behind is None:
        return None
    return (f"crapkit: the plugin is {plugin_version} and the crapkit on PATH is {cli_version}; "
            f"{cli_version} judges these edits. {_SESSION_BEHIND[behind]}; "
            "run `crapkit doctor --plugin-root` for the upgrade command.")


# --- where a check passes without judging anything ------------------------------
#
# Each finding below is a place the gate or a lane is set up and does not run,
# and nothing else says so: the coverage guard refuses only when `coverage`
# starts, and git skips a hook it was sent away from. Pure: the caller reads the
# environment and the files.

_CONTAINER_LANE = (
    "lane {name!r} runs pytest and this is a container ({marker}): "
    "`crapkit coverage` refuses it with exit 5; if the container is sized for the suite, "
    "set container_ok = true on the lane (docs/lanes.md#containers)"
)


def container_lane_findings(lanes, marker: str | None) -> tuple[Finding, ...]:
    """The pytest lanes `crapkit coverage` will refuse here, one WARN each.

    A devcontainer, Codespaces, Codex cloud or a CI job in a container passed
    doctor and then refused its first coverage run; the refusal is right, and
    doctor is where a user asks whether the setup will run. The runner's own
    rule decides (lane_command.refused_in_container), so the WARN and the
    refusal cannot part."""
    if marker is None:
        return ()
    return tuple(Finding("WARN", _CONTAINER_LANE.format(name=lane.name, marker=marker))
                 for lane in lanes if refused_in_container(lane.command, lane.container_ok))


_SENT_UNSET = "core.hooksPath is unset and git runs {effective}"
_SENT_SET = "core.hooksPath ({scope} config: {value}) sends git to {effective}"
_UNGATED = "so every commit here skips the gate without a word"
_SKIPPED_HOOK = ("{path} runs crapkit's gate, but {sent}, " + _UNGATED + "; run `{arm}` in this "
                 "repo, or call crapkit hook-precommit from {edit}")
_UNINSTALLED = (".pre-commit-config.yaml names crapkit-gate, but {sent}, which pre-commit did not "
                "write, " + _UNGATED + "; {fix}")
_INSTALL = "run `pre-commit install` in this repo"
_INSTALL_REFUSED = ("`pre-commit install` refuses while core.hooksPath is set, so call crapkit "
                    "hook-precommit from {edit}")
# What a hook that hands the commit to the pre-commit framework says: the file
# `pre-commit install` (or prek's) writes, or a hand-written `pre-commit run`.
_RUNS_FRAMEWORK = re.compile(r"hook-impl|\b(?:pre-commit|prek) run\b")


class HookRoute(NamedTuple):
    """The pre-commit file git spawns in this checkout, what it runs (husky's
    stub followed by the file it hands the commit to), the file a gate line
    belongs in, and the core.hooksPath setting that sent git there ("" and ""
    when unset)."""
    effective: str
    effective_text: str
    edit: str
    scope: str
    value: str


class GateHook(NamedTuple):
    """A pre-commit file the repo holds (its own hooks directory, or one it
    commits), what it says, and the git config line that makes git run it."""
    path: str
    text: str
    arm: str


def _runs_gate(text: str, framework: bool) -> bool:
    """Does this hook text run crapkit's gate? Directly, or through the
    pre-commit framework when the repo's config names crapkit-gate."""
    return "crapkit" in text or (framework and bool(_RUNS_FRAMEWORK.search(text)))


def _sent(route: HookRoute) -> str:
    return (_SENT_SET if route.scope else _SENT_UNSET).format(**route._asdict())


def _framework_fix(route: HookRoute) -> str:
    return _INSTALL_REFUSED.format(edit=route.edit) if route.scope else _INSTALL


def skipped_gates(route: HookRoute, hooks: tuple[GateHook, ...],
                  framework: bool) -> tuple[Finding, ...]:
    """Every gate the repo sets up that git never runs, one WARN each.

    A hook that runs crapkit and is not the file git spawns: Route 1's hook
    under a global core.hooksPath, Route 2's committed hook in a clone that
    skipped its `git config` line, either one after husky took core.hooksPath
    back. With none of those, a .pre-commit-config.yaml naming crapkit-gate
    whose framework hook git does not run: Route 3 before `pre-commit
    install`. WARN: the commit still succeeds, it is just not gated."""
    if _runs_gate(route.effective_text, framework):
        return ()
    found = _skipped_hooks(route, hooks, framework)
    if found or not framework:
        return found
    return (Finding("WARN", _UNINSTALLED.format(sent=_sent(route), fix=_framework_fix(route))),)


def _skipped_hooks(route: HookRoute, hooks: tuple[GateHook, ...],
                   framework: bool) -> tuple[Finding, ...]:
    return tuple(Finding("WARN", _SKIPPED_HOOK.format(path=hook.path, sent=_sent(route),
                                                      arm=hook.arm, edit=route.edit))
                 for hook in hooks if _runs_gate(hook.text, framework))


# --- two installs on one PATH ------------------------------------------------------
#
# The shell, a git hook, the plugin's hooks and an MCP client each start the bare
# name `crapkit` from the PATH they inherit. A user who upgraded into a new
# environment and kept the old one has two launchers, and which one a program
# runs depends on the order its PATH lists them.

_LAUNCHER_SKEW = (
    "PATH holds {count} crapkit launchers: {listed}. The shell, a git hook, the plugin's "
    "hooks and an MCP client each run the first one their own PATH lists, so they can run "
    "different versions; uninstall the copies you do not use, or upgrade them to one version"
)
_LAUNCHERS_AGREE = (
    "PATH holds {count} crapkit launchers, all {version}: {listed}; an upgrade has to reach "
    "each of them, or they drift apart"
)


def _one_version(launchers: tuple[tuple[str, str | None], ...]) -> str | None:
    """The version every launcher answered, or None when they differ or one
    answered nothing."""
    versions = {version for _, version in launchers}
    return versions.pop() if len(versions) == 1 else None


def _skew_line(launchers: tuple[tuple[str, str | None], ...]) -> Finding:
    listed = ", ".join(f"{path} ({version or 'no version answered'})" for path, version in launchers)
    return Finding("WARN", _LAUNCHER_SKEW.format(count=len(launchers), listed=listed))


def launcher_skew(launchers: tuple[tuple[str, str | None], ...]) -> tuple[Finding, ...]:
    """One finding when PATH holds more than one launcher: a WARN naming each
    with its version once they disagree or one answers none, a note while they
    agree. Disagreeing launchers are this repo's problem as much as the
    machine's: the git hook can judge a commit with one version while the shell
    records marks with another, and the plugin and MCP client run whichever
    their PATH lists first. `launchers` is (path, version) in PATH order, None
    for no answer."""
    if len(launchers) < 2:
        return ()
    version = _one_version(launchers)
    if version is None:
        return (_skew_line(launchers),)
    return (Finding("note", _LAUNCHERS_AGREE.format(
        count=len(launchers), version=version, listed=", ".join(path for path, _ in launchers))),)


# --- the marks file's merge driver ------------------------------------------------
#
# docs/ratchet.md installs the driver in two steps: a committed attribute and a
# `git config` line every clone runs, because git takes no driver command from a
# committed file. A clone that skipped the config line merges the marks file as
# text: git falls back when no driver by that name is defined, and says nothing.

# `git check-attr merge` answers these for a path no custom driver claims:
# no attribute, -merge, merge, and git's three built-in drivers.
_NO_CUSTOM_DRIVER = frozenset({"unspecified", "unset", "set", "text", "binary", "union"})
_UNDEFINED_DRIVER = (
    "{path} has merge={driver} in its git attributes, but merge.{driver}.driver is not set in "
    "this clone, so git merges the marks file as text and leaves its conflicts to be resolved "
    "by hand; run `git config merge.{driver}.driver \"crapkit ratchet merge %O %A %B\"` "
    "(docs/ratchet.md#the-git-merge-driver)"
)


def undefined_merge_driver(path: str, driver: str, command: str) -> tuple[Finding, ...]:
    """One WARN when the marks file's merge attribute names a driver this
    clone's git config does not define. `command` is that driver's
    configured command, "" when unset."""
    if driver in _NO_CUSTOM_DRIVER or command:
        return ()
    return (Finding("WARN", _UNDEFINED_DRIVER.format(path=path, driver=driver)),)


# --- the harness floor ------------------------------------------------------------
#
# Claude Code passes a hook handler's `args` from 2.1.139 on. An older release
# runs the handler's bare `command`, so each of the plugin's PostToolUse hooks
# starts `crapkit` with no subcommand: argparse exits 2 with its usage on every
# edit, and asyncRewake hands that usage to the model.

CLAUDE_CODE_ARGS_FLOOR = "2.1.139"
_LEADING_RELEASE = re.compile(r"\s*(\d+)\.(\d+)\.(\d+)")


def _release(text: str) -> tuple[int, ...] | None:
    match = _LEADING_RELEASE.match(text)
    return tuple(int(part) for part in match.groups()) if match else None


# --- the coverage.py floor ---------------------------------------------------------
#
# coverage.py writes the per-function regions crapkit scores from, each with its
# start_line, since 7.13.1 (coverage_py.REGIONS_FLOOR). A lane whose interpreter
# carries an older one runs its suite, writes a report, and `crapkit coverage`
# refuses that report with exit 5. The lane probe starts
# that interpreter anyway, so it asks coverage's version on the same start.

_COVERAGE_FLOOR = (
    "lane {name!r} runs coverage {version} ({executable}), which writes no function "
    "start lines, so `crapkit coverage` refuses its report with exit 5 (needs coverage >= {floor}); "
    "install {floor} or later there with `{upgrade}` and raise any pin that holds it lower"
)


def coverage_floor_gap(name: str, executable: str, version: str,
                       upgrade: str) -> tuple[Finding, ...]:
    """One FAIL when the lane's coverage.py predates function start lines. A
    version this cannot read says nothing: the lane's own run will."""
    from .coverage_py import REGIONS_FLOOR

    found = _release(version)
    floor = tuple(int(part) for part in REGIONS_FLOOR.split("."))
    if found is None or found >= floor:
        return ()
    return (Finding("FAIL", _COVERAGE_FLOOR.format(name=name, version=version, executable=executable,
                                                   floor=REGIONS_FLOOR, upgrade=upgrade)),)


def claude_code_floor_gap(where: str, answer: str) -> str | None:
    """One line when the Claude Code at `where` answered `--version` with a
    release below the floor; None at or past it, or for an answer that names
    no version."""
    found = _release(answer)
    if found is None or found >= _release(CLAUDE_CODE_ARGS_FLOOR):
        return None
    return (f"crapkit doctor: Claude Code {'.'.join(map(str, found))} ({where}) predates "
            f"{CLAUDE_CODE_ARGS_FLOOR}, the first release that passes a hook's args, so each of "
            "the plugin's hooks starts a bare `crapkit`, which exits 2 with its usage on every "
            "edit. Update Claude Code (`claude update`), then restart its sessions.")


# --- a test that replaces the trace function ---------------------------------------
#
# coverage.py's default C tracer measures through sys.settrace, and through
# threading.settrace for each new thread, on CPython before 3.14. A test that
# installs its own trace function and never hands the old one back leaves the
# rest of its worker unmeasured, and only coverage's Python tracer warns. On
# 3.14 coverage measures through sys.monitoring, which settrace does not touch.

# Each call that installs a trace function: the read that saves the old one,
# and what goes unmeasured when nothing puts it back.
_REST = "the rest of the worker's tests go unmeasured"
_TRACE_SETTERS = MappingProxyType({
    ("sys", "settrace"): ("sys.gettrace()", _REST),
    ("threading", "settrace"): (
        "threading.gettrace()", "the threads the rest of the worker's tests start go unmeasured"),
    ("threading", "settrace_all_threads"): ("sys.gettrace()", _REST),
})
# A file that calls either is taken to save the old function and restore it.
_TRACE_READS = frozenset({("sys", "gettrace"), ("threading", "gettrace")})

_TRACE_REPLACED = (
    "lane {name!r}: {test}:{line} calls {module}.{function}(), which replaces coverage.py's "
    "tracer, and the file never calls gettrace() to save it; save {save} before the call and "
    "pass it back in a `finally` or a fixture's teardown, or {lost} (coverage.py on CPython "
    "3.14 and later measures through sys.monitoring by default and is not affected)"
)


class _Replacement(NamedTuple):
    """A test file's first call that installs a trace function."""
    line: int
    call: tuple[str, str]


def trace_replacements(lanes, tracked: list[str],
                       read: Callable[[str], str]) -> tuple[Finding, ...]:
    """One WARN per coveragepy lane and tracked test .py file under its cwd that
    calls sys.settrace, threading.settrace or threading.settrace_all_threads
    and never calls sys.gettrace or threading.gettrace. `read` gives a
    repo-relative file's text. Each file is read once, and only one whose text
    holds `settrace` is parsed, so a call written in a string is no call."""
    from . import coverage_py

    replacement = cache(lambda path: _first_replacement(read(path)))
    return tuple(finding for lane in lanes if lane_format(lane) is coverage_py
                 for finding in _lane_replacements(lane, tracked, replacement))


def _lane_replacements(lane, tracked: list[str], replacement) -> Iterator[Finding]:
    # config keeps a declared cwd's trailing slash (`./api/` reads as `api/`),
    # and `_under` would then look for `api//` and match no file.
    for path in _python_tests(tracked, lane.cwd.rstrip("/") or "."):
        found = replacement(path)
        if found:
            yield _replaced(lane.name, path, found)


def _python_tests(tracked: list[str], cwd: str) -> Iterator[str]:
    return (path for path in tracked
            if path.endswith(".py") and is_test_file(path) and _under(cwd, path))


def _first_replacement(text: str) -> _Replacement | None:
    """The file's first call that installs a trace function, None when it has
    none or also calls gettrace."""
    calls = _calls(text)
    if any(call in _TRACE_READS for _, call in calls):
        return None
    return min((_Replacement(*hit) for hit in calls if hit[1] in _TRACE_SETTERS), default=None)


def _calls(text: str) -> list[tuple[int, tuple[str, str] | None]]:
    """Each call's line and `name.attribute` callee in a file whose text holds
    `settrace`; none in any other file, or in one that does not parse here."""
    if "settrace" not in text:
        return []
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):  # ValueError: a NUL byte before 3.12
        return []
    return [(node.lineno, _dotted(node.func)) for node in ast.walk(tree) if isinstance(node, ast.Call)]


def _dotted(func: ast.expr) -> tuple[str, str] | None:
    """(module, function) for a `name.attribute` callee."""
    if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
        return func.value.id, func.attr
    return None


def _replaced(name: str, test: str, found: _Replacement) -> Finding:
    save, lost = _TRACE_SETTERS[found.call]
    module, function = found.call
    return Finding("WARN", _TRACE_REPLACED.format(
        name=name, test=test, line=found.line, module=module, function=function,
        save=save, lost=lost))


# --- the vitest coverage provider ----------------------------------------------------
#
# vitest measures coverage through a separate package, its coverage provider,
# and loads it from node_modules only when --coverage asks. A lane without one
# runs init and doctor clean and dies on the first `crapkit coverage` with exit
# 5 and vitest's MISSING DEPENDENCY. admin._node_install reads node_modules the
# way Node resolves a package and starts no process; the decision is here, so
# doctor's FAIL and init's note are the same sentence. A provider is built for
# one vitest major (0.x: one minor), and one from another major, forced in past
# npm's ERESOLVE or left behind by a vitest upgrade, gets a WARN with the same
# install line at vitest's major.
#
# jest bundles istanbul, so a jest lane is read for jest alone: a lane whose
# node_modules is missing, or holds no jest, gets the same install-step FAIL.

VITEST_PROVIDERS = ("@vitest/coverage-v8", "@vitest/coverage-istanbul")
# What the vitest row reads out of node_modules: the runner, then each provider.
VITEST_PACKAGES = ("vitest", *VITEST_PROVIDERS)


class NodeInstall(NamedTuple):
    """What a lane's node_modules hold, read at the lane's directory and each
    one above it. `pnp` is a .pnp.cjs met on the way up, which ends the walk;
    `node_modules` the directories read; `packages` each name wanted, found at
    the nearest node_modules holding it; `lockfile` the lockfile nearest the
    lane, None for none; `package_dir` the repo-relative directory of the
    package.json nearest the lane, "." for the root; `unreadable` each
    package.json that could not be read, with the reason, its package absent;
    `workspace_name` the workspace package.json's `name` field, if any;
    `workspace` True when `package_dir` is a workspace under a root package.json."""
    pnp: bool
    node_modules: tuple[str, ...]
    packages: Mapping[str, NpmPackage]
    lockfile: str | None
    package_dir: str
    unreadable: tuple[tuple[str, str], ...] = ()
    workspace_name: str | None = None
    workspace: bool = False


class PackageManager(NamedTuple):
    """How the lines spell a dev-dependency install and the install step."""
    add: str
    install: str


# The package manager a lockfile shows, by the lockfile's name, in the order a
# directory holding two is read. A pnpm repo told to run `npm ci` gets an
# error, not a fix, so the lines follow the lockfile.
PACKAGE_MANAGERS = MappingProxyType({
    "package-lock.json": PackageManager("npm i -D", "npm ci"),
    "npm-shrinkwrap.json": PackageManager("npm i -D", "npm ci"),
    "pnpm-lock.yaml": PackageManager("pnpm add -D", "pnpm install"),
    "yarn.lock": PackageManager("yarn add -D", "yarn install"),
    "bun.lock": PackageManager("bun add --dev", "bun install"),
    "bun.lockb": PackageManager("bun add --dev", "bun install"),
})
# No lockfile: npm, and `npm ci` refuses to run without one.
NO_LOCKFILE = PackageManager("npm i -D", "npm install")

# A version as npm's semver reads it valid: an optional `v`, three numbers
# without leading zeros, an optional prerelease and an optional build.
_IDENTIFIER = r"(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*)"
_SEMVER = re.compile(r"v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
                     rf"(?:-{_IDENTIFIER}(?:\.{_IDENTIFIER})*)?"
                     r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?")


def peer_key(version) -> str | None:
    """The part of a version a provider has to match: the major, or major.minor
    below 1.0, the way npm's caret reads 0.x. None when it does not parse."""
    match = _SEMVER.fullmatch(version.strip()) if isinstance(version, str) else None
    if match is None:
        return None
    major, minor = match.group(1), match.group(2)
    return f"0.{minor}" if major == "0" else major


_WORKSPACE_ADD = MappingProxyType({
    "package-lock.json": 'npm i -D "{spec}" -w {dir}',
    "npm-shrinkwrap.json": 'npm i -D "{spec}" -w {dir}',
    None: 'npm i -D "{spec}" -w {dir}',
    "pnpm-lock.yaml": 'pnpm --filter {name} add -D "{spec}"',
    "yarn.lock": 'yarn workspace {name} add -D "{spec}"',
})

_NO_PROVIDER = (
    "lane {name!r} runs {runs} and no coverage provider is installed, so `{crapkit} coverage` "
    "will exit 5 (MISSING DEPENDENCY) - run {command}, then `{crapkit} doctor`"
)
_NO_RUNNER = (
    "lane {name!r} runs {runner} and no node_modules at or above {lane_dir} holds it, so "
    "`{crapkit} coverage` will exit 5 - run {install} in {where}, then `{crapkit} doctor`"
)
_PNP = (
    "lane {name!r} runs {runner} under Yarn Plug'n'Play (a .pnp.cjs at or above {lane_dir}), "
    "which keeps no node_modules for doctor to read: {unchecked} not checked"
)
_CHANGES_DIR = (
    "lane {name!r} runs {runner} after a cd, and doctor read node_modules from the lane's cwd "
    "({lane_dir}), not the directory the command enters: {unchecked} not checked there"
)
_UNREADABLE_PROVIDER = "{path}: {reason}; doctor counts that package as not installed for lane {name!r}"
_MAJOR_MISMATCH = (
    "lane {name!r}: {provider} {version} is built for vitest {built}, and vitest here is {vitest} "
    "- run {command}"
)


def _ws_arg(value: str) -> str:
    return f'"{value}"' if any(ch.isspace() for ch in value) else value


def _add_command(install: NodeInstall, spec: str) -> str:
    """Dev-dependency install command for `spec`: workspace-scoped when
    `install.workspace` is set under npm, pnpm or yarn, else `add spec in where`."""
    manager = PACKAGE_MANAGERS.get(install.lockfile, NO_LOCKFILE)
    template = _WORKSPACE_ADD.get(install.lockfile) if install.workspace else None
    if template is None:
        return f'{manager.add} "{spec}" in {install.package_dir}'
    return template.format(spec=spec, dir=_ws_arg(install.package_dir),
                           name=_ws_arg(install.workspace_name or install.package_dir))


def provider_findings(lane, toolchain: str | None, install: NodeInstall, changes_dir: bool, *,
                      crapkit: str = "crapkit") -> tuple[Finding, ...]:
    """What doctor says about what a lane's node_modules hold. `toolchain` is
    the runner the lane spells, None when it spells none: only a runner with a
    NODE_RUNNERS row is checked, and only when spelled, never one
    devDependencies alone name. vitest: a FAIL when node_modules holds no
    vitest or no provider, a WARN per provider built for another vitest major.
    jest bundles its coverage, so a FAIL only when node_modules holds no jest.
    One note instead, and never a FAIL, under Plug'n'Play and when the command
    changes directory first, since node_modules was read from the lane's cwd.
    `crapkit` is how the lines spell crapkit."""
    runner = NODE_RUNNERS.get(toolchain)
    if runner is None:
        return ()
    words = {"name": lane.name, "runner": toolchain, "unchecked": runner.unchecked,
             "lane_dir": lane.cwd or ".", "crapkit": crapkit}
    if install.pnp:
        return (Finding("note", _PNP.format(**words)),)
    found = _unreadable_providers(install, lane.name) + runner.gaps(install, words)
    if found and changes_dir:
        return (Finding("note", _CHANGES_DIR.format(**words)),)
    return found


def _unreadable_providers(install: NodeInstall, name: str) -> tuple[Finding, ...]:
    return tuple(Finding("WARN", _UNREADABLE_PROVIDER.format(path=path, reason=reason, name=name))
                 for path, reason in install.unreadable)


def _vitest_gaps(install: NodeInstall, words: dict) -> tuple[Finding, ...]:
    """The install-step FAIL when no vitest resolves, the provider FAIL when
    vitest does and no provider does, else a WARN per provider built for
    another vitest major."""
    vitest = install.packages.get("vitest")
    if vitest is None:
        return (_install_step(install, words),)
    mismatched = _major_mismatches(install, vitest.version, words["name"])
    if any(provider in install.packages for provider in VITEST_PROVIDERS):
        return mismatched
    runs, spec = _pinned(vitest.version)
    return (Finding("FAIL", _NO_PROVIDER.format(runs=runs, command=_add_command(install, spec),
                                                **words)),)


def _pinned(version: str | None) -> tuple[str, str]:
    """(the runner as the line names it, the provider spec to install): pinned
    to vitest's peer key when its version parses, both bare when it does not."""
    key = peer_key(version)
    if key is None:
        return "vitest", VITEST_PROVIDERS[0]
    return f"vitest {version.strip()}", f"{VITEST_PROVIDERS[0]}@{key}"


def _major_mismatches(install: NodeInstall, vitest: str | None, name: str) -> tuple[Finding, ...]:
    """One WARN per installed provider whose peer key is not vitest's: npm let
    it in only past ERESOLVE, or vitest moved and the provider stayed. The
    line installs that provider at vitest's key. A version on either side
    that does not parse says nothing."""
    key = peer_key(vitest)
    if key is None:
        return ()
    found = []
    for provider in VITEST_PROVIDERS:
        package = install.packages.get(provider)
        built = peer_key(package.version) if package else None
        if built not in (None, key):
            found.append(Finding("WARN", _MAJOR_MISMATCH.format(
                name=name, provider=provider, version=package.version.strip(), built=built,
                vitest=vitest.strip(), command=_add_command(install, f"{provider}@{key}"))))
    return tuple(found)


def _install_step(install: NodeInstall, words: dict) -> Finding:
    """The FAIL for a runner no node_modules holds: the install step the lockfile shows."""
    manager = PACKAGE_MANAGERS.get(install.lockfile, NO_LOCKFILE)
    return Finding("FAIL", _NO_RUNNER.format(install=manager.install, where=install.package_dir, **words))


def _jest_gaps(install: NodeInstall, words: dict) -> tuple[Finding, ...]:
    """jest bundles istanbul, so the install-step FAIL when no jest resolves
    is the whole check: no provider is owed."""
    return () if "jest" in install.packages else (_install_step(install, words),)


class NodeRunner(NamedTuple):
    """One runner whose node_modules doctor reads: `packages` the names
    admin._node_install reads for it, `unchecked` what the Plug'n'Play and cd
    notes say went unread, `gaps(install, words)` the findings for an install."""
    packages: tuple[str, ...]
    unchecked: str
    gaps: Callable[[NodeInstall, dict], tuple[Finding, ...]]


# The node runners doctor checks, by toolchain name. A runner with no row is
# never read: its lane gets no node finding.
NODE_RUNNERS = MappingProxyType({
    "vitest": NodeRunner(VITEST_PACKAGES, "coverage provider", _vitest_gaps),
    "jest": NodeRunner(("jest",), "jest install", _jest_gaps),
})


# --- subprocess coverage --------------------------------------------------------------
#
# pytest-cov 7.0.0 dropped its own subprocess measurement and points at
# coverage's patch system (coverage 7.10 and later). A coverage.py lane whose
# tests start the package in a child Python then scores every function only the
# child runs at 0%, and the gate fires on it. The settings are read first, so a
# lane that carries the key costs no test file read.

# The files coverage.py takes its settings from, in the order it tries them
# (coverage/config.py, config_files_to_try), each with whether it is coverage's
# own: its own file is read whenever it exists, another tool's only when it
# holds a coverage section. A `--cov-config` file takes .coveragerc's place.
_SETTINGS_FILES = ((".coveragerc", True), (".coveragerc.toml", True), ("setup.cfg", False),
                   ("tox.ini", False), ("pyproject.toml", False))
_COV_CONFIG = re.compile(r"--cov-config(?:=|\s+)['\"]?([^\s'\"]+)")
# The key as each kind of file spells it, by whether the file is TOML. The INI
# form's `coverage:` prefix is read in .coveragerc, setup.cfg and tox.ini alike.
_PATCH_KEY = {True: '[tool.coverage.run] patch = ["subprocess"]', False: "[coverage:run] patch = subprocess"}

# A test's text, not a parse: `sys.executable` followed by `-m`, `-m NAME`, or a
# quoted string that opens with a console script's name. A string that only
# mentions a script name reads as a start too: a false WARN whose fix costs nothing.
_EXECUTABLE_M = re.compile(r"sys\.executable[\s,'\")}+]*-m\b")
_MODULE_M = re.compile(r"(?<![\w-])-m(?:\s+|['\"]\s*,\s*['\"])([A-Za-z_]\w*)")
_NO_SCRIPTS = re.compile(r"(?!)")

SUBPROCESS_PATCH_FLOOR = "7.10.6"
_SUBPROCESS_PATCH_TUPLE = (7, 10, 6)

_SUBPROCESS_COVERAGE = (
    "lane {name!r}: {test} starts a Python subprocess ({how}), and {settings} holds no coverage "
    "patch naming subprocess, so pytest-cov 7 and later measure the parent alone and a function "
    "only the child runs scores 0%; add `{key}` to {settings} and install `{floor}`"
)
_SUBPROCESS_COVERAGE_OLD = (
    "lane {name!r}: {test} starts a Python subprocess ({how}), and {settings} sets a coverage "
    "patch naming subprocess, but installed coverage {version} is older than {patch_floor} and "
    "ignores it, so a function only the child runs scores 0%; keep `{key}` in {settings} and "
    "install `{floor}`"
)


class _Settings(NamedTuple):
    """The settings file coverage.py reads for a lane, repo-relative; whether
    it is TOML; whether its run patch names subprocess."""
    path: str
    toml: bool
    patched: bool


def _below_subprocess_floor(version: str | None) -> bool:
    """Whether `version` parses as a release older than SUBPROCESS_PATCH_FLOOR."""
    found = _release(version) if version else None
    return found is not None and found < _SUBPROCESS_PATCH_TUPLE


def subprocess_coverage_gaps(lanes, scope_paths: dict[str, tuple[str, ...]], tracked: list[str],
                             read: Callable[[str], bytes | None],
                             coverage_version: Callable[[object], str | None] | None = None
                             ) -> tuple[Finding, ...]:
    """One WARN per coveragepy lane whose coverage settings name no subprocess
    patch (or whose installed coverage predates 7.10.6) while a tracked test
    .py file under its cwd runs `sys.executable -m`, `-m` a package its scopes
    score, or a [project.scripts] name. `read` gives a repo-relative file's
    bytes, None when it cannot open it. Each file is read once, decoded
    leniently, and only settings files and test files are."""
    from . import coverage_py

    texts = cache(lambda path: _decoded(read(path)))
    return tuple(finding for lane in lanes if lane_format(lane) is coverage_py
                 for finding in _subprocess_gap(lane, scope_paths, tracked, texts, coverage_version))


def _decoded(data: bytes | None) -> str | None:
    return None if data is None else lenient(data)


def _patched_version(lane, settings: _Settings, coverage_version) -> str | None:
    """The lane's installed coverage version, asked only when its settings
    already name a subprocess patch."""
    if not settings.patched or coverage_version is None:
        return None
    return coverage_version(lane)


def _subprocess_gap(lane, scope_paths, tracked: list[str], texts,
                    coverage_version: Callable[[object], str | None] | None = None
                    ) -> tuple[Finding, ...]:
    settings = _coverage_settings(lane, texts)
    version = _patched_version(lane, settings, coverage_version)
    if settings.patched and not _below_subprocess_floor(version):
        return ()
    hit = _first_subprocess_hit(lane, scope_paths, tracked, texts)
    if hit is None:
        return ()
    return (_subprocess_finding(lane.name, hit, settings, version),)


def _first_subprocess_hit(lane, scope_paths, tracked: list[str], texts) -> tuple[str, str] | None:
    cwd = _lane_dir(lane)
    names = _scored_names(tracked, _lane_roots(lane, scope_paths))
    scripts = _console_scripts(texts(_join(cwd, "pyproject.toml")))
    return next(((path, how) for path in _test_sources(tracked, cwd)
                 if (how := _start_in(texts(path), names, scripts))), None)


def _subprocess_finding(name: str, hit: tuple[str, str], settings: _Settings,
                        version: str | None) -> Finding:
    from .coverage_py import COVERAGE_FLOOR

    template = _SUBPROCESS_COVERAGE_OLD if settings.patched else _SUBPROCESS_COVERAGE
    return Finding("WARN", template.format(
        name=name, test=hit[0], how=hit[1], settings=settings.path,
        key=_PATCH_KEY[settings.toml], floor=COVERAGE_FLOOR,
        version=version or "", patch_floor=SUBPROCESS_PATCH_FLOOR))


def _lane_dir(lane) -> str:
    return str(PurePosixPath(lane.cwd or "."))


def _join(directory: str, name: str) -> str:
    return str(PurePosixPath(directory, name))


def _coverage_settings(lane, texts) -> _Settings:
    """The file coverage.py reads in the lane's cwd, picked the way coverage
    picks it; that cwd's pyproject.toml, unpatched, when it reads none."""
    cwd = _lane_dir(lane)
    for name, ours in _settings_files(lane.command):
        path = _join(cwd, name)
        sections = _sections(path, texts(path))
        if sections is not None and (ours or _has_coverage(sections)):
            return _Settings(path, path.endswith(".toml"), _patches_subprocess(sections, ours))
    return _Settings(_join(cwd, "pyproject.toml"), True, False)


def _settings_files(command: str) -> tuple[tuple[str, bool], ...]:
    named = _COV_CONFIG.search(command)
    return ((named.group(1), True), *_SETTINGS_FILES[1:]) if named else _SETTINGS_FILES


def _sections(path: str, text: str | None) -> dict | None:
    """A settings file's sections by coverage's names (`run`, `coverage:run`),
    None for a file that cannot be opened. One that does not parse holds none."""
    if text is None:
        return None
    return _toml_sections(text) if path.endswith(".toml") else _ini_sections(text)


def _toml_sections(text: str) -> dict:
    """Each table, and each [tool.coverage.X] again as coverage:X."""
    data = _toml(text)
    coverage = _tables(_sub(_sub(data, "tool"), "coverage"))
    return {**_tables(data), **{f"coverage:{name}": table for name, table in coverage.items()}}


def _toml(text: str | None) -> dict:
    import tomllib

    try:
        return tomllib.loads(text or "")
    except tomllib.TOMLDecodeError:
        return {}


def _sub(mapping: dict, key: str) -> dict:
    value = mapping.get(key)
    return value if isinstance(value, dict) else {}


def _tables(mapping: dict) -> dict:
    return {key: value for key, value in mapping.items() if isinstance(value, dict)}


def _ini_sections(text: str) -> dict:
    import configparser

    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read_string(text)
    except configparser.Error:
        return {}
    return {name: dict(parser[name]) for name in parser.sections()}


def _has_coverage(sections: dict) -> bool:
    return any(name.startswith("coverage:") and options for name, options in sections.items())


def _patches_subprocess(sections: dict, ours: bool) -> bool:
    """Does the run section coverage reads name subprocess in `patch`? Its own
    file is read under `coverage:run`, then `run`; another tool's under the first."""
    names = ("coverage:run", "run") if ours else ("coverage:run",)
    run = next((sections[name] for name in names if name in sections), {})
    return "subprocess" in _patch_names(run.get("patch"))


def _patch_names(value) -> set[str]:
    """`patch` as a TOML list, or as INI's comma- and line-separated text."""
    if isinstance(value, str):
        return set(re.split(r"\s*[,\n]\s*", value.strip()))
    return set(value) if isinstance(value, list) else set()


def _lane_roots(lane, scope_paths: dict[str, tuple[str, ...]]) -> tuple[str, ...]:
    return tuple(root for scope in lane.scopes for root in scope_paths.get(scope, ()))


def _scored_names(tracked: list[str], roots: tuple[str, ...]) -> frozenset[str]:
    """Each directory and module name on the path of a .py file the roots
    hold: the names `-m` can spell to run what they score."""
    sources = (path for path in tracked if _scored_source(path, roots))
    return frozenset(part for path in sources for part in PurePosixPath(path).with_suffix("").parts)


def _scored_source(path: str, roots: tuple[str, ...]) -> bool:
    return path.endswith(".py") and any(_under(root, path) for root in roots)


def _console_scripts(pyproject: str | None) -> re.Pattern:
    """A pattern for a quoted string that opens with a [project.scripts] name."""
    names = sorted(_sub(_sub(_toml(pyproject), "project"), "scripts"), key=len, reverse=True)
    if not names:
        return _NO_SCRIPTS
    return re.compile("['\"](" + "|".join(map(re.escape, names)) + ")(?=['\"\\s])")


def _test_sources(tracked: list[str], cwd: str) -> Iterator[str]:
    return (path for path in tracked if path.endswith(".py") and is_test_file(path) and _under(cwd, path))


def _start_in(text: str | None, names: frozenset[str], scripts: re.Pattern) -> str | None:
    """How a test's text starts a Python child, or None when it starts none."""
    if text is None:
        return None
    if _EXECUTABLE_M.search(text):
        return "sys.executable -m"
    return _module_start(text, names) or _script_start(text, scripts)


def _module_start(text: str, names: frozenset[str]) -> str | None:
    module = next((name for name in _MODULE_M.findall(text) if name in names), None)
    return f"-m {module}" if module else None


def _script_start(text: str, scripts: re.Pattern) -> str | None:
    match = scripts.search(text)
    return f"the console script {match.group(1)}" if match else None


RELEASES_URL = "https://github.com/JeanFrancoisGagne/crapkit/releases"


def release_age_finding(version: str, released: str | None, today: date) -> Finding | None:
    """One INFO finding naming this release's date, its age against `today` and
    the releases page, or None for a build with no valid release date."""
    if not released:
        return None
    try:
        released_on = date.fromisoformat(released)
    except ValueError:
        return None
    days = max(0, (today - released_on).days)
    unit = "day" if days == 1 else "days"
    return Finding("INFO", f"crapkit {version} was released on {released}, {days} {unit} ago; "
                           f"newer releases: {RELEASES_URL}")
