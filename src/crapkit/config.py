"""crapkit.toml parsing. Text in, Config out; every rejection is a ConfigError (exit 3).

Pure, with one exception, only given a `root`: every path-valued key is read
by repopath's declared entry (_PATH_KEYS), which gives a declared directory
the letter case the directory lists where the filesystem opens it in another
case, because git and every reader after this compare the text. Loading never
lints a lane's command: coverage, verify and doctor call lane_command's lint,
so a lane lint problem leaves every read answering."""
from __future__ import annotations

import os
import posixpath
import tomllib
from pathlib import Path
from typing import NamedTuple

from .errors import ConfigError
from .invocation import quoted_path
from .config_contract import admit, enum_values
from . import lane_command
# shell_words, shell_segments and the lint's source suffixes are read through
# this module by callers that predate lane_command's tokenizer and lint.
from .lane_command import _SOURCE_SUFFIXES, shell_segments, shell_words  # noqa: F401
from .repopath import Refused, declared, disk_spelling, file_separators
from .repotext import lenient, plain_utf8

# `cpp` is the whole C family, C included: lizard resolves every one of its
# suffixes to a single CLikeReader, so a `c` label beside this one could never
# measure differently — and `.h` is the header both dialects share, which no rule
# could assign to one of them.
SUPPORTED_LANGUAGES = frozenset(enum_values("scope", "languages"))
SUPPORTED_PARSERS = frozenset(enum_values("lane", "parser"))
# The one lane role the schema admits: such a lane runs only by name, into a
# run of kind held_out that no agent reader picks.
HELD_OUT, = enum_values("lane", "role")
DEFAULT_TARGET = 6


class Scope(NamedTuple):
    name: str
    paths: tuple[str, ...]
    languages: tuple[str, ...]
    target: int | None = None  # per-scope ceiling; None = the repo default
    # Code no test can reach (production-only scripts, generated shims): scored
    # cc-only, and no lane has to claim it.
    coverage_optional: bool = False
    ccn_max: int | None = None
    coverage_min: float | None = None
    crap_goal: float | None = None
    ccn_goal: int | None = None
    coverage_goal: float | None = None


class Lane(NamedTuple):
    name: str
    command: str
    artifact: str
    parser: str
    scopes: tuple[str, ...]
    cwd: str = ""
    path_prefix: str = ""
    env: tuple[tuple[str, str], ...] = ()
    full_suite: bool = True
    container_ok: bool = False
    results_artifact: str = ""
    timeout_seconds: int = 0  # 0 = no crapkit-owned timeout
    # Kill the lane when its log has not grown for this many seconds. A total
    # deadline cannot bound a suite that hangs at 0% CPU without also bounding
    # the slow runs it cannot tell apart from one. 0 = no progress watch.
    no_progress_seconds: int = 0
    retries: int = 0
    retest_command: str = ""  # {tests} template for the flake retry before exit 8
    log_max_bytes: int = 16777216  # inherited global bound, not a per-lane TOML key
    # Root-relative paths the command reads. Declared, they let --reuse-unchanged
    # reuse the lane while none of them changed; () keeps the whole-tree rule.
    inputs: tuple[str, ...] = ()
    role: str = ""  # "" or HELD_OUT; it rides in the reuse proof's lane-table digest


# Lane commands run under shell=True: sh on POSIX, cmd.exe on Windows. The one
# flag every reader of a lane command asks; lane_command reads the line in the
# dialect it names, and admin and verifying say which shell runs the lane.
SHELL_IS_CMD = os.name == "nt"


# Where pytest keeps `testpaths`, in the order pytest picks its inifile, as
# (file, pytest section, decides even without that section). pytest reads one
# inifile and never consults a lower-ranked one: pytest.ini decides even empty,
# while .pytest.ini and the other three decide only
# when they hold a pytest section. pyproject.toml's section is the
# `[tool.pytest.ini_options]` table, named by an empty section here. Parsed,
# never executed and never imported.
_PYTEST_INI_FILES = (("pytest.ini", "pytest", True), (".pytest.ini", "pytest", False),
                     ("pyproject.toml", "", False), ("tox.ini", "pytest", False),
                     ("setup.cfg", "tool:pytest", False))
PYTEST_CONFIG_FILES = tuple(name for name, _, _ in _PYTEST_INI_FILES)
# pytest reads the four INI files through iniconfig, which reads past a leading
# UTF-8 byte-order mark from 2.3.1 on, and pyproject.toml through tomllib, which
# refuses one, so pytest refuses that file. Reading pyproject.toml past the mark
# would name testpaths no pytest run uses. An older iniconfig refuses the INI
# files with a mark too, and a lane on one then fails at pytest whatever
# crapkit read from it.
_READ_PAST_A_BOM = frozenset(name for name, section, _ in _PYTEST_INI_FILES if section)


def pytest_config_text(name: str, data: bytes) -> str:
    """One pytest config file's bytes as pytest's reader for that file reads
    them. init and the full-suite guard both read through here, so they never
    read one file two ways."""
    return lenient(data) if name in _READ_PAST_A_BOM else plain_utf8(data)


def _split_testpaths(value) -> tuple[str, ...]:
    """pytest's `args` type: a list as it stands, a string split on whitespace."""
    if isinstance(value, str):
        return tuple(value.split())
    if isinstance(value, list):
        return tuple(str(path) for path in value)
    return ()


def _ini_testpaths(text: str, section: str, always: bool) -> tuple[str, ...] | None:
    """`testpaths` out of an ini file, or None when the file holds no pytest
    section for the search to stop at; a file that decides `always` stops it
    with () instead. A file that will not parse holds none either way."""
    import configparser

    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read_string(text)
    except configparser.Error:
        return None
    if not parser.has_section(section):
        return () if always else None
    return _split_testpaths(parser.get(section, "testpaths", fallback=""))


def _toml_table(data, *keys: str):
    """One key path through nested tables, or None the moment it leaves them."""
    for key in keys:
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


def _toml_testpaths(text: str) -> tuple[str, ...] | None:
    """None unless `[tool.pytest.ini_options]` is there, the table pytest looks
    for before it reads a pyproject as its inifile."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return None
    section = _toml_table(data, "tool", "pytest", "ini_options")
    if not isinstance(section, dict):
        return None
    return _split_testpaths(section.get("testpaths"))


def _pytest_text(directory: str | os.PathLike, name: str) -> str | None:
    """Read one candidate file without confusing absence with an empty file."""
    try:
        return pytest_config_text(name, (Path(directory) / name).read_bytes())
    except OSError:
        return None


def _pytest_testpaths(read_text) -> tuple[str, ...]:
    for name, section, always in _PYTEST_INI_FILES:
        text = read_text(name)
        if text is None:
            continue
        found = _toml_testpaths(text) if not section else _ini_testpaths(text, section, always)
        if found is not None:
            return found
    return ()


def pytest_testpaths_texts(texts: dict[str, str]) -> tuple[str, ...]:
    """Select testpaths from supplied config texts using pytest's precedence."""
    return _pytest_testpaths(texts.get)


def pytest_testpaths_at(directory: str | os.PathLike) -> tuple[str, ...]:
    """Read testpaths from the first deciding pytest config in this directory."""
    return _pytest_testpaths(lambda name: _pytest_text(directory, name))


def _as_testpath(token: str, base: Path | None = None) -> str:
    """One spelling for the comparison: forward slashes, no leading `./`, no
    trailing separator. `tests/`, `./tests` and `tests` name one directory.
    Given the directory it is read from, it takes the case that directory
    lists: on NTFS `Tests` is tests/."""
    spelled = file_separators(token)
    if spelled.startswith("./"):
        spelled = spelled[2:]
    spelled = spelled.rstrip("/")
    return disk_spelling(base, spelled) if base is not None and spelled else spelled


class Config(NamedTuple):
    target: int = DEFAULT_TARGET

    @property
    def scope_targets(self) -> dict[str, int]:
        """Every scope's effective ceiling: its own target or the repo default."""
        return {s.name: (s.target if s.target is not None else self.target) for s in self.scopes}

    def ceiling_of(self, scope: str) -> int:
        """The ceiling one scope's functions are judged against: the scope's own
        `target` when it sets one, else the repo's. The one spelling of that
        rule for every command holding a Config; a scope nothing declared is
        judged at the repo ceiling."""
        return self.scope_targets.get(scope, self.target)

    def _named_scope(self, scope: str) -> Scope | None:
        return next((s for s in self.scopes if s.name == scope), None)

    def _scope_threshold(self, scope: str, field: str):
        found = self._named_scope(scope)
        own = None if found is None else getattr(found, field)
        return getattr(self, field) if own is None else own

    def _coverage_threshold(self, scope: str, field: str) -> float | None:
        found = self._named_scope(scope)
        if found is not None and found.coverage_optional:
            return None
        return self._scope_threshold(scope, field)

    def ccn_max_of(self, scope: str) -> int | None:
        """Per-scope or repo-wide maximum CCN limit, or None when off."""
        return self._scope_threshold(scope, "ccn_max")

    def coverage_min_of(self, scope: str) -> float | None:
        """Per-scope or repo-wide minimum coverage %, or None when off or cc-only."""
        return self._coverage_threshold(scope, "coverage_min")

    def crap_goal_of(self, scope: str) -> float | None:
        """Per-scope or repo-wide steering CRAP goal, or None when off."""
        return self._scope_threshold(scope, "crap_goal")

    def ccn_goal_of(self, scope: str) -> int | None:
        """Per-scope or repo-wide steering CCN goal, or None when off."""
        return self._scope_threshold(scope, "ccn_goal")

    def coverage_goal_of(self, scope: str) -> float | None:
        """Per-scope or repo-wide steering coverage goal %, or None when off or cc-only."""
        return self._coverage_threshold(scope, "coverage_goal")

    @property
    def ceilings(self) -> dict[str, int]:
        """The ceilings in force, as a summary labels them: `default` and only
        the scopes whose own target differs from it."""
        own = {name: c for name, c in self.scope_targets.items() if c != self.target}
        return {"default": self.target, **own}

    @property
    def coverage_optional_scopes(self) -> frozenset[str]:
        """The scopes scored cc-only: no coverage join, and no lane required."""
        return frozenset(s.name for s in self.scopes if s.coverage_optional)

    @property
    def lane_less_scopes(self) -> tuple[str, ...]:
        """Scopes no lane measures and no `coverage_optional` excuses.

        Empty is the licence to run with no lanes at all: every scope is either
        measured by one or scored cc-only, so there is nothing left for a lane
        to say.

        The two readers weigh a non-empty answer differently, and the difference
        is deliberate. `verify` refuses outright and names the list. `coverage`
        refuses only when it also selected no lane, and otherwise scores the
        scope and flags every row `no-lane` — a flag it could not print at all
        if owing a lane refused the run. `doctor` is what says so out of band.
        """
        covered = {s for lane in self.lanes for s in lane.scopes} | self.coverage_optional_scopes
        return tuple(s.name for s in self.scopes if s.name not in covered)

    @property
    def visible_lanes(self) -> tuple[Lane, ...]:
        """The lanes agents may see, in declaration order: every lane without
        role = "held_out". A bare `coverage` and every `verify` run these;
        `lane_less_scopes` still counts every lane, so a scope only a held-out
        lane measures loads and scores no-lane on a bare run."""
        return tuple(lane for lane in self.lanes if lane.role != HELD_OUT)

    @property
    def scope_paths(self) -> dict[str, tuple[str, ...]]:
        """Every scope's declared paths, by name — what a lane's scopes resolve to."""
        return {s.name: s.paths for s in self.scopes}
    scopes: tuple[Scope, ...] = ()
    exclude_globs: tuple[str, ...] = ()
    max_file_bytes: int | None = None  # files bigger than this leave the corpus; None = no limit
    churn_window_months: int = 12
    worklist_floor: int = 5
    worklist_top: int = 50
    lanes: tuple[Lane, ...] = ()
    ratchet_file: str = "crapkit-ratchet.tsv"
    alert_command: str = ""
    scoped_tests: tuple[tuple[str, str], ...] = ()
    # [crapkit.step_coverage], read like scoped_tests. Absent is off, and no
    # default turns it on: init never writes it, doctor never asks for it.
    step_coverage: tuple[tuple[str, str], ...] = ()
    mutation_command: str = ""  # the suite run once per mutant; nonzero = killed, 5 = no verdict
    mutation_timeout_seconds: int = 300  # past it a mutant counts as killed, reported as timed_out
    mutation_workers: int = 1  # one retained detached worktree per worker
    diff_uncovered_max: int | None = None  # verify exit 9 past this many dead changed lines
    # A tighten claims an improvement; one commit measured twice cannot have
    # improved. Past this factor between two runs of the same commit, verify
    # holds the mark instead of tightening it.
    tighten_max_jump: float = 2.0
    debt_max_age_months: int | None = None  # ratchet report --enforce flags older marks
    repayment_min_per_30d: int | None = None  # --enforce flags a stalled burn-down
    max_parallel_lanes: int = 1  # lanes running at once; 1 = strictly serial
    analysis_workers: int = 0  # requested lizard workers; 0 = automatic sizing
    analysis_worker_budget: int = 0  # shared pool slot ceiling; 0 = available CPUs
    log_max_bytes: int = 16777216  # each active/backup lane log; 0 = unlimited
    # Operational traps the repo learned the hard way. They lived as TOML
    # comments, which the parser drops, so no payload could ever quote them.
    notes: tuple[str, ...] = ()
    # Only the scopes that wrote one, so a scope with nothing to say costs a
    # payload no key. A plain dict, because these end up in --json output.
    scope_notes: dict[str, tuple[str, ...]] = {}
    ccn_max: int | None = None
    coverage_min: float | None = None
    crap_goal: float | None = None
    ccn_goal: int | None = None
    coverage_goal: float | None = None
    session_notice: bool = True
    stop_check: bool = True


def load_config_text(text: str, *, root: str | os.PathLike | None = None) -> Config:
    """`root` is the directory crapkit.toml sits in. Given, scope and lane
    paths are read in the letter case the directories list there."""
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"crapkit.toml does not parse: {exc}") from exc
    try:
        admit(raw)
        return _build_config(raw, root)
    except KeyError as exc:
        raise ConfigError(f"crapkit.toml is missing a required key: {exc}") from exc


# Every path-valued key crapkit.toml holds, and the kind repopath's declared
# entry reads it as: "file" (a path the OS opens), "scope", "prefix" and "input"
# (a directory as git spells it, in the case the directory lists) or "glob".
_PATH_KEYS = {
    "scope.paths": "scope",
    "lane.path_prefix": "prefix",
    "lane.inputs": "input",
    "lane.cwd": "file",
    "lane.artifact": "file",
    "lane.results_artifact": "file",
    "crapkit.ratchet_file": "file",
    "exclude.globs": "glob",
}


def _path(key: str, raw: str, root: str | os.PathLike | None = None, owner: str = "") -> str:
    """One value of a path-valued key, read by repopath's declared entry as
    _PATH_KEYS marks the key. A refusal names the key's owner and the value as
    written, so `scope 'web': path '../web'` says which line to fix, with one
    backslash where the reader typed one."""
    try:
        return declared(raw, _PATH_KEYS[key], root)
    except Refused as exc:
        raise ConfigError(f"{owner}{quoted_path(raw)} {exc}") from None


def _optional_float(value) -> float | None:
    return None if value is None else float(value)


def _refuse_cc_only_coverage_thresholds(name: str, row: dict) -> None:
    if not row.get("coverage_optional", False):
        return
    for key in ("coverage_min", "coverage_goal"):
        if key in row:
            raise ConfigError(
                f"scope {name!r}: {key} cannot be set when coverage_optional = true; "
                "a cc-only scope has no coverage to measure")


def _parse_scope(row: dict, root: str | os.PathLike | None = None) -> Scope:
    name = row["name"]
    _refuse_cc_only_coverage_thresholds(name, row)
    languages = tuple(row.get("languages", ()))
    scope_target = row.get("target")
    return Scope(name=name,
                 paths=tuple(_path("scope.paths", p, root, f"scope {name!r}: path ")
                             for p in row["paths"]),
                 languages=languages,
                 target=scope_target,
                 coverage_optional=row.get("coverage_optional", False),
                 ccn_max=row.get("ccn_max"),
                 coverage_min=_optional_float(row.get("coverage_min")),
                 crap_goal=_optional_float(row.get("crap_goal")),
                 ccn_goal=row.get("ccn_goal"),
                 coverage_goal=_optional_float(row.get("coverage_goal")))


def _parse_scopes(rows, root: str | os.PathLike | None = None
                  ) -> tuple[tuple[Scope, ...], dict[str, tuple[str, ...]]]:
    """Every [[scope]] row and its notes, off ONE walk of the rows.

    Notes hang on the same rows the scopes come from, so collecting them in a
    second pass would re-read and re-validate every row for nothing — and, when
    the rows arrive as an iterator, would find none of them.
    """
    scopes: dict[str, Scope] = {}
    notes: dict[str, tuple[str, ...]] = {}
    for row in rows:
        scope = _parse_scope(row, root)
        if scope.name in scopes:
            raise ConfigError(f"duplicate scope name {scope.name!r}; each scope needs its own name")
        scopes[scope.name] = scope
        row_notes = tuple(row.get("notes", ()))
        if row_notes:
            notes[scope.name] = row_notes
    return tuple(scopes.values()), notes


def _expanded(command: str) -> str:
    """The command with its launcher tokens expanded for the OS reading the
    file, once, as the Lane is built (lane_command.expand_launchers), so every
    reader of the command sees the one the shell will run."""
    return lane_command.expand_launchers(command)


# What Windows refuses in a file name: these characters, the control
# characters, the device names below (with or without an extension), and a
# name that ends in a dot or a space. A lane's name is part of the file names
# crapkit writes for it, so the loader refuses such a name on every OS.
_NAME_CHARS = frozenset('<>:"/\\|?*')
_DEVICE_NAMES = frozenset({"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
                           *(f"{port}{n}" for port in ("COM", "LPT")
                             for n in (*"0123456789", "\u00b9", "\u00b2", "\u00b3"))})


def _lane_name(name: str) -> None:
    """The lane's name, refused when Windows could not use it as a file name:
    `unit?` ended `crapkit coverage` in a traceback, and `a:b` wrote the lane's
    log into an alternate data stream of a file named .crapkit/lane-a."""
    problem = _unusable_file_name(name)
    if problem:
        raise ConfigError(f"lane {name!r}: {problem}; crapkit writes the lane's log to "
                          ".crapkit/lane-<name>.log and refuses such a name on every OS so "
                          "one crapkit.toml works on each; rename the lane")


def _unusable_file_name(name: str) -> str:
    """Why Windows cannot use `name` as a file name, or "" when it can."""
    held = _refused_characters(name)
    if held:
        return f"the name holds {' '.join(map(_shown, held))}, which Windows refuses in a file name"
    device = name.split(".")[0].rstrip(" ").upper()
    if device in _DEVICE_NAMES:
        return f"{device} is a device name Windows reserves, so no file can take it"
    return _unusable_end(name)


def _refused_characters(name: str) -> list[str]:
    return sorted({ch for ch in name if ch in _NAME_CHARS or ord(ch) < 32})


def _shown(ch: str) -> str:
    return f"U+{ord(ch):04X}" if ord(ch) < 32 else ch


def _unusable_end(name: str) -> str:
    if not name:
        return "the name is empty"
    if name[-1] in ". ":
        return f"the name ends in {'a dot' if name[-1] == '.' else 'a space'}, which Windows drops"
    return ""


def _parse_lane(row: dict, scope_names: set, root: str | os.PathLike | None = None) -> Lane:
    _lane_name(row["name"])
    parser = row["parser"]
    lane_scopes = tuple(row.get("scopes", ()))
    unknown_scopes = set(lane_scopes) - scope_names
    if unknown_scopes:
        raise ConfigError(f"lane {row.get('name')!r} references undeclared scope(s) {sorted(unknown_scopes)}")
    return Lane(name=row["name"], command=_expanded(row["command"]), parser=parser,
                scopes=lane_scopes, cwd=_path("lane.cwd", row.get("cwd", "")),
                full_suite=row.get("full_suite", True),
                artifact=_lane_output(row.get("name"), "artifact", row["artifact"]),
                path_prefix=_path("lane.path_prefix", row.get("path_prefix", ""), root),
                env=tuple(sorted(row.get("env", {}).items())),
                container_ok=row.get("container_ok", False),
                results_artifact=_lane_output(row.get("name"), "results_artifact",
                                              row.get("results_artifact", "")),
                timeout_seconds=row.get("timeout_seconds", 0),
                no_progress_seconds=row.get("no_progress_seconds", 0),
                retries=row.get("retries", 0),
                retest_command=_expanded(row.get("retest_command", "")),
                inputs=_lane_inputs(row, root),
                role=row.get("role", ""))


def _lane_output(name, key: str, raw: str) -> str:
    """A declared lane output, refused when it names the directory crapkit.toml
    sits in: the runner clears each declared path before an attempt and reads
    the one file there, and `artifact = "."` ended `crapkit coverage` in a
    traceback."""
    value = _path(f"lane.{key}", raw)
    if _names_the_root(value, required=key == "artifact"):
        raise ConfigError(f"lane {name!r}: {key} names the directory crapkit.toml sits in "
                          f"(written {quoted_path(raw)}), not a file; set it to the report "
                          "file the lane's command writes")
    return value


def _names_the_root(value: str, required: bool) -> bool:
    """Empty, `.` or `cov/..`. An optional output left empty is one the lane
    does not declare."""
    return (bool(value) or required) and posixpath.normpath(value or ".") == "."


def _lane_inputs(row: dict, root: str | os.PathLike | None = None) -> tuple[str, ...]:
    owner = f"lane {row.get('name')!r}: inputs entry "
    return tuple(_path("lane.inputs", entry, root, owner) for entry in row.get("inputs", ()))


def _reject_shared_artifacts(lanes: list, root=None) -> None:
    seen_artifacts: dict[str, str] = {}
    for lane in lanes:
        for artifact in filter(None, (lane.artifact, lane.results_artifact)):
            key = os.path.normcase(os.path.abspath(os.path.join(root or '.', artifact)))
            if key in seen_artifacts:
                raise ConfigError(
                    f"lanes {seen_artifacts[key]!r} and {lane.name!r} share the artifact path "
                    f"{quoted_path(artifact)}; reused paths cross-attribute coverage under --reuse-artifacts")
            seen_artifacts[key] = lane.name


def _unique_lanes(rows, scope_names: set, root) -> list[Lane]:
    """The lanes, keyed on the name as Windows and macOS compare file names,
    which ignore case: `unit` and `Unit` would write one log file."""
    lanes: dict[str, Lane] = {}
    for row in rows:
        lane = _parse_lane(row, scope_names, root)
        _refuse_second(lanes.get(lane.name.lower()), lane)
        lanes[lane.name.lower()] = lane
    return list(lanes.values())


def _refuse_second(earlier: Lane | None, lane: Lane) -> None:
    if earlier is None:
        return
    if earlier.name == lane.name:
        raise ConfigError(f"duplicate lane name {lane.name!r}; each lane needs its own name")
    raise ConfigError(f"lanes {earlier.name!r} and {lane.name!r} differ only in case, and "
                      "Windows and macOS ignore case in a file name, so both would write the "
                      f"log .crapkit/lane-{lane.name}.log; rename one")


def _scope_templates(main: dict, table: str) -> tuple[tuple[str, str], ...]:
    """Each scope's template in [crapkit.<table>], by scope name, with its
    launcher token expanded; `{files}` stays for the command to fill in."""
    return tuple(sorted((name, _expanded(template))
                        for name, template in main.get(table, {}).items()))


def _refuse_goal_over_limit(scope: str, goal_key: str, goal, limit_key: str, limit) -> None:
    if goal is not None and limit is not None and goal > limit:
        raise ConfigError(f"scope {scope!r}: {goal_key} ({goal}) cannot exceed {limit_key} ({limit})")


def _refuse_goal_below_limit(scope: str, goal_key: str, goal, limit_key: str, limit) -> None:
    if goal is not None and limit is not None and goal < limit:
        raise ConfigError(f"scope {scope!r}: {goal_key} ({goal}) cannot be below {limit_key} ({limit})")


def _validate_thresholds(config: Config) -> None:
    for scope in config.scopes:
        name = scope.name
        _refuse_goal_over_limit(name, "crap_goal", config.crap_goal_of(name), "target", config.ceiling_of(name))
        _refuse_goal_over_limit(name, "ccn_goal", config.ccn_goal_of(name), "ccn_max", config.ccn_max_of(name))
        _refuse_goal_below_limit(
            name, "coverage_goal", config.coverage_goal_of(name), "coverage_min", config.coverage_min_of(name))


def _build_config(raw: dict, root: str | os.PathLike | None = None) -> Config:
    scopes, scope_notes = _parse_scopes(raw["scope"], root)
    scope_names = {s.name for s in scopes}
    main = raw.get("crapkit", {})
    lanes = [lane._replace(log_max_bytes=main.get("log_max_bytes", 16777216))
             for lane in _unique_lanes(raw.get("lane", []), scope_names, root)]
    _reject_shared_artifacts(lanes, root)
    config = Config(
        target=main.get("target", DEFAULT_TARGET),
        scopes=scopes,
        exclude_globs=tuple(_path("exclude.globs", glob)
                            for glob in raw.get("exclude", {}).get("globs", ())),
        max_file_bytes=raw.get("exclude", {}).get("max_file_bytes"),
        churn_window_months=main.get("churn_window_months", 12),
        worklist_floor=main.get("worklist_floor", 5),
        worklist_top=main.get("worklist_top", 50),
        lanes=tuple(lanes),
        ratchet_file=_path("crapkit.ratchet_file", main.get("ratchet_file", "crapkit-ratchet.tsv")),
        alert_command=main.get("alert_command", ""),
        scoped_tests=_scope_templates(main, "scoped_tests"),
        step_coverage=_scope_templates(main, "step_coverage"),
        mutation_command=_expanded(main.get("mutation_command", "")),
        mutation_timeout_seconds=main.get("mutation_timeout_seconds", 300),
        mutation_workers=main.get("mutation_workers", 1),
        diff_uncovered_max=main.get("diff_uncovered_max"),
        tighten_max_jump=float(main.get("tighten_max_jump", 2.0)),
        debt_max_age_months=main.get("debt_max_age_months"),
        repayment_min_per_30d=main.get("repayment_min_per_30d"),
        max_parallel_lanes=main.get("max_parallel_lanes", 1),
        analysis_workers=main.get("analysis_workers", 0),
        analysis_worker_budget=main.get("analysis_worker_budget", 0),
        log_max_bytes=main.get("log_max_bytes", 16777216),
        notes=tuple(main.get("notes", ())),
        scope_notes=scope_notes,
        ccn_max=main.get("ccn_max"),
        coverage_min=_optional_float(main.get("coverage_min")),
        crap_goal=_optional_float(main.get("crap_goal")),
        ccn_goal=main.get("ccn_goal"),
        coverage_goal=_optional_float(main.get("coverage_goal")),
        session_notice=main.get("session_notice", True),
        stop_check=main.get("stop_check", True),
    )
    _validate_thresholds(config)
    return config
