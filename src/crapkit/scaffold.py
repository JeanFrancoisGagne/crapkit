"""Repo sniffing for `crapkit init`: tracked files in, a starter crapkit.toml out. Pure."""
from __future__ import annotations

import math
from collections.abc import Mapping
from typing import NamedTuple

from .config import PYTEST_CONFIG_FILES, pytest_testpaths_texts as pytest_testpaths  # noqa: F401  init and tests import it from here
from .config import _as_testpath
from .coverage_format import lane_format
from .toolchain import TOOLCHAINS, Stanza, Toolchain, detected, infer

from .universe import (LANGUAGE_EXTENSIONS, exclude_matcher, excluded, is_test_file,
                       scopes_with_tests)

_EXT_LANGUAGE = {ext: lang for lang, exts in LANGUAGE_EXTENSIONS.items() for ext in exts}

# The rows init writes live lanes for: pytest from its config file, vitest and
# jest from package.json. Every other language scores on complexity alone until
# its config adds a lane, which is what `coverage_optional = true` declares, so
# init writes the key for a scope built entirely from the rest rather than
# leaving it to score `no-lane` against a lane init cannot write.
LIVE_LANE_LANGUAGES = frozenset(lang for name in ("pytest", "vitest", "jest")
                                for lang in TOOLCHAINS[name].languages)


def cc_only_scope(languages: tuple[str, ...]) -> bool:
    """True when init writes no live lane for any of this scope's languages.

    One such language is enough to keep the key off: a lane can still measure
    that part, and `coverage_optional` would forgive the whole scope.
    """
    return not any(lang in LIVE_LANE_LANGUAGES for lang in languages)

DEFAULT_EXCLUDES = (
    # A leading `**/` matches zero or more directories (universe._glob_regex),
    # so each glob reaches the repo root and every nested copy at once. 0.4.12
    # wrote every glob twice, root form beside nested form, because fnmatch
    # demanded a directory in front of `vendor`; the prefix rule replaced that.
    "**/node_modules/**", "**/dist/**", "**/build/**", "**/vendor/**",
    # Generated trees. A monorepo lead's first next-item was a generated client
    # at crap 90, and ratchet seed signed for it, because nothing here spelled
    # `generated`.
    "**/generated/**", "**/__generated__/**", "**/*.generated.*",
    "**/*.test.*", "**/*.spec.*", "**/test_*.py", "**/*_test.py", "**/conftest.py",
    # Go puts its tests beside the source, so the test-directory rule never
    # fires on them and every _test.go file would score as production code
    "**/*_test.go",
    # Nothing for rust or shell on purpose. Cargo keeps integration tests in
    # `tests/`, which `_TEST_DIR` already cuts, and its unit tests live in a
    # `#[cfg(test)] mod` inside the source file, which no path glob can reach.
    # Shell has no `_test.sh` convention to claim — `deploy_test.sh` is
    # production code in plenty of repos — and the two dotted spellings a shell
    # suite does use are already covered by `**/*.test.*` and `**/*.spec.*`.
    # runner config files the docs themselves tell users to create
    "**/*.config.ts", "**/*.config.js", "**/*.config.mts", "**/*.config.cts",
    # Gradle build scripts are build configuration, as runner configs are; a
    # kotlin scope over a module would otherwise score app/build.gradle.kts.
    "**/*.gradle.kts",
)

_MATCH_DEFAULT_EXCLUDE = exclude_matcher(DEFAULT_EXCLUDES)


def _language_of(path: str) -> str | None:
    for ext, lang in _EXT_LANGUAGE.items():
        if path.endswith(ext):
            return lang
    return None


def _scoped_source(path: str) -> str | None:
    """The top-level dir when this is a scopeable source file, else None.
    Root-level loose files and dot-dirs make bad scopes; the excludes drop
    generated trees and tests the same way inventory later will."""
    top, _, rest = path.partition("/")
    if not rest or top.startswith(".") or excluded(path, _MATCH_DEFAULT_EXCLUDE):
        return None
    return top if _language_of(path) else None


def source_candidates(files: list[str]) -> list[str]:
    """The paths init would put in a scope. Counting them over the UNTRACKED set
    is how init tells "you are in the wrong directory" from "you never ran
    `git add`" — crapkit reads `git ls-files` and sees neither case any other way.
    git separates directories with `/` on every platform, so a backslash in one
    of its paths is part of a filename and stays one.
    """
    return [p for p in files if _scoped_source(p)]


def _workspace_slug(directory: str) -> str:
    """A lane or scope slug from a workspace directory, safe as a TOML bare key
    and as a filename component on every OS."""
    return "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in directory)


def _scope_name(path: str) -> str:
    """The scope name for a sniffed directory path: 'root' for '.', the path
    itself when already a safe bare key, else its workspace slug."""
    if path == ".":
        return "root"
    return path if all(ch.isalnum() or ch in "-_" for ch in path) else _workspace_slug(path)


def _deepest(dirs) -> tuple[str, ...]:
    return tuple(sorted(dirs, key=len, reverse=True))


def _workspace_dirs(package_json: PackageJson) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """(runner workspace dirs, non-runner workspace dirs), deepest first, when
    the root names no JS runner and at least one workspace does; else empty."""
    packages = _packages(package_json)
    if _js_runner(packages.get("", NO_PACKAGE)) is not None:
        return (), ()
    runners = _deepest(d for d, _ in _runner_workspaces(packages))
    if not runners:
        return (), ()
    return runners, _deepest(set(packages) - {"", *runners})


def _under_any(path: str, dirs: tuple[str, ...]) -> str | None:
    return next((d for d in dirs if path.startswith(d + "/")), None)


def _scope_bucket(path: str, runners: tuple[str, ...], others: tuple[str, ...]) -> str | None:
    top = _scoped_source(path)
    if top is None:
        return None
    if not runners:
        return top
    hit = _under_any(path, runners)
    if hit is not None:
        return hit
    return "." if _under_any(path, others) is not None else top


def sniff_scopes(files: list[str],
                 package_json: PackageJson = None) -> dict[str, tuple[str, ...]]:
    """Source dirs -> their languages, sorted both ways for stable output.
    With `package_json`, each runner workspace gets its own directory when the
    root names no JS runner, and non-runner workspaces join the root ('.')."""
    runners, others = _workspace_dirs(package_json)
    langs: dict[str, set[str]] = {}
    for path in files:
        bucket = _scope_bucket(path, runners, others)
        if bucket is not None:
            langs.setdefault(bucket, set()).add(_language_of(path))
    return {d: tuple(sorted(v)) for d, v in sorted(langs.items())}


# Past this many top-level packages of one language, init writes one scope for
# that language over all of them. docs/adoption.md names the three fixtures
# that set it: 100 layered packages fold, 3 and 12 stay one scope per package.
FOLD_PAST = 12

# The most packages of one language each `--scopes` layout leaves a scope
# apiece; one more and it folds them. None is init's default.
_FOLD_FLOORS = {None: FOLD_PAST, "per-language": 0, "per-package": math.inf}


class ScopeCut(NamedTuple):
    """The scopes init writes, by name: each one's languages and its paths."""
    languages: dict[str, tuple[str, ...]]
    paths: dict[str, tuple[str, ...]]


def _named_kept(kept: dict[str, tuple[str, ...]]
                ) -> tuple[dict[str, tuple[str, ...]], dict[str, tuple[str, ...]]]:
    languages: dict[str, tuple[str, ...]] = {}
    paths: dict[str, tuple[str, ...]] = {}
    for key, langs in kept.items():
        name = _scope_name(key)
        languages[name] = langs
        paths[name] = (key,)
    return languages, paths


def cut_scopes(scopes: dict[str, tuple[str, ...]], layout: str | None = None,
               package_json: PackageJson = None) -> ScopeCut:
    """`sniff_scopes`'s one scope per package, folded per language past FOLD_PAST.

    A folded scope is named after its language and lists every package holding
    it; a package keeps its own scope for the languages left. A directory
    holding a workspace that names its own runner, or the root scope '.', never
    folds: each workspace lane runs in its own directory.
    """
    folded = _folded(scopes, _FOLD_FLOORS[layout], _routed_tops(package_json))
    kept_langs, kept_paths = _named_kept(_kept(scopes, folded))
    languages = {**kept_langs, **{language: (language,) for language in folded}}
    paths = {**kept_paths, **folded}
    return ScopeCut(languages, paths)


def _folded(scopes: dict[str, tuple[str, ...]], floor: float,
            keep: frozenset[str]) -> dict[str, tuple[str, ...]]:
    """language -> the packages its one scope takes, for each language held by
    more than `floor` packages outside `keep`."""
    holders = _holders({name: langs for name, langs in scopes.items() if name not in keep})
    return {lang: names for lang, names in holders.items() if len(names) > floor}


def _holders(scopes: dict[str, tuple[str, ...]]) -> dict[str, tuple[str, ...]]:
    """language -> the packages holding it, languages sorted, packages in order."""
    holders: dict[str, list[str]] = {}
    for name, languages in scopes.items():
        for language in languages:
            holders.setdefault(language, []).append(name)
    return {lang: tuple(names) for lang, names in sorted(holders.items())}


def _kept(scopes: dict[str, tuple[str, ...]],
          folded: dict[str, tuple[str, ...]]) -> dict[str, tuple[str, ...]]:
    """Each package's languages no folded scope took; a package left with none
    gets no scope of its own."""
    rest = {name: _unfolded(name, languages, folded) for name, languages in scopes.items()}
    return {name: languages for name, languages in rest.items() if languages}


def _unfolded(name: str, languages: tuple[str, ...],
              folded: dict[str, tuple[str, ...]]) -> tuple[str, ...]:
    return tuple(lang for lang in languages if name not in folded.get(lang, ()))


def _routed_tops(package_json: PackageJson) -> frozenset[str]:
    """Workspace directories naming a runner (and their top-level dirs), plus
    the root scope '.': none of these fold into a language scope."""
    dirs = [directory for directory, _ in _runner_workspaces(_packages(package_json))]
    tops = [directory.partition("/")[0] for directory in dirs]
    return frozenset((*dirs, *tops, "."))


class LaneSpec(NamedTuple):
    """A lane init can write live, plus the scope languages it measures."""
    name: str
    command: str
    artifact: str
    parser: str
    languages: tuple[str, ...]
    results_artifact: str = ""
    env: tuple[tuple[str, str], ...] = ()
    cwd: str = ""  # the directory the command runs in; "" is the repo root


PYTEST_MARKERS = PYTEST_CONFIG_FILES

# A lockfile is the repo saying it pins its own environment through a manager,
# and only that manager's `run` binds a command to it. A bare `python` binds to
# whatever venv the shell has active instead: the report this came from ran a
# scaffolded lane in one worktree while the shell held another worktree's venv,
# whose editable install pointed at the other checkout's sources, and pytest
# collected ten ImportErrors. Detection is the same file-presence signal that
# picks the lane itself, so nothing is executed to learn this.
#
# First match wins, so a repo carrying two lockfiles resolves the same way every
# time rather than by dict order.
LOCKFILE_RUNNERS = (("uv.lock", "uv run"), ("poetry.lock", "poetry run"),
                    ("pdm.lock", "pdm run"), ("Pipfile.lock", "pipenv run"))


def lockfile_runner(present: frozenset[str]) -> str:
    """The manager prefix that pins a python invocation to THIS project's
    environment, or "" when no lockfile in the repo names one."""
    for name, runner in LOCKFILE_RUNNERS:
        if name in present:
            return runner
    return ""


_PY_LANGUAGES = ("python",)
_JS_LANGUAGES = ("javascript", "tsx", "typescript")

# Every artifact a scaffolded lane writes lands under .crapkit/, which init
# ignores in the same breath. A 14-lane repo that let each runner default grew
# fifteen coverage-* directories and seven junit files at its root, one per
# lane, and nothing in the tree said which lane owned which.
_COV_DIR = ".crapkit/cov"
_PY_ARTIFACT = f"{_COV_DIR}/py.json"
# The junit file beside it feeds two of verify's checks, the crashed-worker
# trust check and no-new-failures; a lane without one runs with both off (#26).
_PY_RESULTS = f"{_COV_DIR}/junit-py.xml"
_JS_COV_DIR = f"{_COV_DIR}/js"
_JS_ARTIFACT = f"{_JS_COV_DIR}/coverage-final.json"
_JS_RESULTS = f"{_JS_COV_DIR}/junit.xml"
_JS_DEFAULT_ARTIFACT = "coverage/coverage-final.json"


def _pytest_command(interpreter: str) -> str:
    """The pytest row's command with both reports routed under .crapkit/ and
    its collection flag last. `{python}` keeps the placeholder a template
    carries."""
    row = TOOLCHAINS["pytest"]
    return (f"{row.init_command.replace('{python}', interpreter)} "
            f"{row.reports_dir_flag}{_PY_ARTIFACT} "
            f"{row.junit_flags.format(cov=_COV_DIR)}{row.extra_flags}")


def _pytest_lane(markers: frozenset[str], interpreter: str) -> LaneSpec | None:
    if not markers.intersection(PYTEST_MARKERS):
        return None
    return LaneSpec("py", _pytest_command(interpreter),
                    _PY_ARTIFACT, "coveragepy", _PY_LANGUAGES, _PY_RESULTS)




def _npm_test_script(scripts: dict) -> str | None:
    """The script name npm would run tests with: "test" when it exists, else the
    alphabetically first name starting with "test", so the choice never moves."""
    if "test" in scripts:
        return "test"
    named = sorted(name for name in scripts if name.startswith("test"))
    return named[0] if named else None


def _named_runners(dev_dependencies: frozenset[str]) -> list[str]:
    """The toolchain rows whose package devDependencies names, sorted by row
    name so the choice never moves."""
    return [name for name, row in sorted(TOOLCHAINS.items())
            if row.dev_dependency in dev_dependencies]


def _js_runner_command(dev_dependencies: frozenset[str]) -> str | None:
    named = _named_runners(dev_dependencies)
    return TOOLCHAINS[named[0]].init_command if named else None


class NpmPackage(NamedTuple):
    """The package.json fields crapkit reads, in the shapes npm reads them.

    Built once, where the file is read (`cli.admin._read_package`), so no
    reader meets a raw value: `.get("scripts", {})` covered an absent key only,
    and a key present as null, a number, a list or a string reached `in` and
    ended init in a TypeError, or named a script npm does not have. `name` and
    `version` are None unless the file holds a string there.
    """
    scripts: dict[str, str]
    dev_dependencies: frozenset[str]
    name: str | None
    version: str | None


# What a directory with no package.json reads as: no scripts, no runner.
NO_PACKAGE = NpmPackage({}, frozenset(), None, None)
# package.json per directory holding one, "" for the root; a bare package is the
# root's alone, and None a repo with none.
Packages = Mapping[str, NpmPackage]
PackageJson = NpmPackage | Packages | None


def npm_package(data: dict) -> NpmPackage:
    """The fields crapkit reads out of one package.json object."""
    return NpmPackage(_npm_scripts(data.get("scripts")),
                      _dependency_names(data.get("devDependencies")),
                      _npm_string(data.get("name")), _npm_string(data.get("version")))


def _npm_string(value) -> str | None:
    """A field npm reads as a string, or None for any other value."""
    return value if isinstance(value, str) else None


def _npm_scripts(value) -> dict[str, str]:
    """An object's scripts whose command is a string, as npm keeps them; any
    other value is no scripts at all."""
    if not isinstance(value, dict):
        return {}
    return {name: command for name, command in value.items() if isinstance(command, str)}


def _dependency_names(value) -> frozenset[str]:
    """The packages a dependency field names: an object's keys, or the strings
    in a list, which npm still reads as names; any other value names none."""
    if isinstance(value, dict):
        return frozenset(value)
    if isinstance(value, list):
        return frozenset(name for name in value if isinstance(name, str))
    return frozenset()


def _js_runner(package: NpmPackage) -> str | None:
    """The runner whose flags this package's lane may carry, or None.

    Read the way doctor reads the lane (toolchain.infer): the runner the test
    script runs, and only when that script names none, the one runner
    devDependencies name. With no test script, devDependencies alone. Naming
    it wrong is worse than the litter: jest exits on vitest's
    `--coverage.reportsDirectory`, vitest exits on jest's `--coverageDirectory`,
    and a script that runs pytest gets neither. A script that runs a runner
    package.json cannot name, or two runners, keeps the directory its runner
    already defaults to, and doctor says so.
    """
    command = _npm_test_command(package.scripts)
    if command is None:
        named = _named_runners(package.dev_dependencies)
        return named[0] if len(named) == 1 else None
    found = infer(command, cwd_package=package)
    if found.name is None or TOOLCHAINS[found.name].dev_dependency is None:
        return None
    return found.name


def _js_junit(row: Toolchain, dev_dependencies: frozenset[str],
              cov_dir: str, results: str = _JS_RESULTS) -> tuple[str, str, tuple]:
    """Flags, results_artifact and env for this runner's junit report, or three
    empty values when the reporter it needs is not installed.

    `cov_dir` is the report directory as the lane's own cwd spells it, so a
    workspace lane's junit flags climb back to the root exactly the way its
    coverage flag does. `results_artifact` stays root-relative either way:
    crapkit reads it from the root, never from the lane's cwd.
    """
    package = row.junit_package
    if package is not None and package not in dev_dependencies:
        return "", "", ()
    env = tuple((key, value.format(cov=cov_dir)) for key, value in row.junit_env)
    return f" {row.junit_flags.format(cov=cov_dir)}", results, env


def _npm_test_command(scripts: dict) -> str | None:
    """The `npm run` line for this package's test script, or None when it
    declares none and the runner has to be called directly."""
    script = _npm_test_script(scripts)
    return f"npm run {script} -- --coverage" if script else None


def _js_command(package: NpmPackage) -> str | None:
    """What npm would run tests with, or the runner's own command when the
    package declares no test script at all."""
    return (_npm_test_command(package.scripts)
            or _js_runner_command(package.dev_dependencies))


def _js_routed_lane(package: NpmPackage, command: str, runner: str, cwd: str,
                    name: str = "js") -> LaneSpec:
    """The lane with both of its reports routed under .crapkit/, run from `cwd`.

    Every path in the command is written from `cwd`, so a lane running in a
    workspace climbs one `../` per level to reach the root that holds
    `.crapkit/`. `artifact` does not: crapkit resolves that against the root.
    """
    up = "../" * (cwd.count("/") + 1) if cwd else ""
    cov_rel = f"{_COV_DIR}/{name}"
    cov_dir = up + cov_rel
    row = TOOLCHAINS[runner]
    junit, results, env = _js_junit(row, package.dev_dependencies, cov_dir, f"{cov_rel}/junit.xml")
    return LaneSpec(name, command + _js_routing(row, cov_dir) + junit,
                    f"{cov_rel}/coverage-final.json", "istanbul", _JS_LANGUAGES, results, env, cwd)


def _js_routing(row: Toolchain, cov_dir: str) -> str:
    """The runner's coverage report flag pointed at `cov_dir`, then its extra
    flags: a JS lane's routing, which the istanbul template carries too."""
    return f" {row.reports_dir_flag}{cov_dir}{row.extra_flags}"


def _js_root_lane(package: NpmPackage) -> LaneSpec | None:
    """A test script, or vitest/jest in devDependencies: either says the repo
    already knows how to produce istanbul coverage.

    A named runner gets both of its output files routed under .crapkit/: the
    coverage report, and the junit report the crashed-worker and no-new-failures
    checks read. Init writing the lane without the second one left doctor
    WARNing about the config init had just written.
    """
    command = _js_command(package)
    if command is None:
        return None
    runner = _js_runner(package)
    if runner is None:
        return LaneSpec("js", command, _JS_DEFAULT_ARTIFACT, "istanbul", _JS_LANGUAGES)
    return _js_routed_lane(package, command, runner, "")


def _runner_workspaces(packages: Packages) -> list[tuple[str, str]]:
    """The workspace directories whose own package.json names one runner (its
    test script, else its devDependencies), each paired with the runner it
    named, so no caller asks twice."""
    named = ((directory, _js_runner(package))
             for directory, package in packages.items() if directory)
    return sorted((directory, runner) for directory, runner in named if runner)


def _js_workspace_lanes(packages: Packages) -> tuple[LaneSpec, ...]:
    """One lane per workspace naming a runner, named `js-<workspace slug>`,
    with `cwd` its directory and its artifacts under `.crapkit/cov/js-<slug>/`."""
    lanes = []
    for directory, runner in _runner_workspaces(packages):
        package = packages[directory]
        command = _npm_test_command(package.scripts) or TOOLCHAINS[runner].init_command
        lanes.append(_js_routed_lane(package, command, runner, directory,
                                     f"js-{_workspace_slug(directory)}"))
    return tuple(lanes)


def _packages(package_json: PackageJson) -> Packages:
    """Packages keyed by the directory holding them, "" for the root.

    A bare package is the root's and nothing else, which is what init read
    before workspaces got their turn and what a caller passing one still means.
    None is a repo with no package.json.
    """
    if isinstance(package_json, NpmPackage):
        return {"": package_json}
    return package_json or {}


def _js_lanes(package_json: PackageJson) -> tuple[LaneSpec, ...]:
    """The js lanes from the root package.json and the workspaces beside it.

    A root that names a JS runner itself keeps its single root lane. Otherwise
    every workspace naming a runner gets its own lane; when none do, the root
    falls back to its own test script if any.
    """
    packages = _packages(package_json)
    root = packages.get("", NO_PACKAGE)
    if _js_runner(root) is None:
        workspaces = _js_workspace_lanes(packages)
        if workspaces:
            return workspaces
    lane = _js_root_lane(root)
    return (lane,) if lane else ()


def detect_lanes(markers: frozenset[str], package_json: PackageJson, *,
                 interpreter: str = "python") -> tuple[LaneSpec, ...]:
    """The lanes this repo can already run, decided from files alone.

    Nothing is executed and nothing is imported: presence of a pytest marker
    file, and what the package.json files say about themselves, are the whole
    signal.
    """
    py = _pytest_lane(markers, interpreter)
    return ((py,) if py else ()) + _js_lanes(package_json)


def _quoted(names) -> str:
    return ", ".join(f'"{name}"' for name in names)


def _scope_stanza(name: str, paths: tuple[str, ...], languages: tuple[str, ...]) -> list[str]:
    optional = ["coverage_optional = true"] if cc_only_scope(languages) else []
    return ["[[scope]]", f'name = "{name}"', *_paths_lines(paths),
            f"languages = [{_quoted(languages)}]", *optional, ""]


def _paths_lines(paths: tuple[str, ...]) -> list[str]:
    """One line for one path, the line init always wrote; a folded scope's list
    one path per line, since a hundred of them on one line is unreadable."""
    if len(paths) == 1:
        return [f"paths = [{_quoted(paths)}]"]
    return ["paths = [", *(f'  "{path}",' for path in paths), "]"]


# What a reader editing the list needs to know before they add to it: why one
# form per pattern is enough, and why no glob for tests/ appears below.
_EXCLUDE_INTRO = (
    "# A leading **/ matches zero or more directories, so each glob below reaches the",
    "# repo root and every nested copy. Test directories leave the corpus on their own.",
)


def _exclude_stanza() -> list[str]:
    """One glob per line. The 0.4.x form was a 405-character line carrying every
    pattern twice, which nobody could read, let alone edit."""
    globs = [f'  "{glob}",' for glob in DEFAULT_EXCLUDES]
    return ["[exclude]", *_EXCLUDE_INTRO, "globs = [", *globs, "]", ""]


def _lane_env(env: tuple[tuple[str, str], ...]) -> list[str]:
    """The inline table a runner that takes its output path from the environment
    needs, and nothing at all for one that takes a flag."""
    pairs = ", ".join(f'{key} = "{value}"' for key, value in env)
    return [f"env = {{ {pairs} }}"] if pairs else []


def _lane_stanza(lane: LaneSpec, scope_names: tuple[str, ...]) -> list[str]:
    results = [f'results_artifact = "{lane.results_artifact}"'] if lane.results_artifact else []
    cwd = [f'cwd = "{lane.cwd}"'] if lane.cwd else []
    return ["[[lane]]", f'name = "{lane.name}"', f'command = "{lane.command}"',
            f'artifact = "{lane.artifact}"', *results, f'parser = "{lane.parser}"',
            *cwd, *_lane_env(lane.env), f"scopes = [{_quoted(scope_names)}]", ""]


# What a reader who hits the collection error needs in front of them: the shape
# of the fix, in this repo's own paths, rather than a page to go find.
_TESTPATH_STUB_INTRO = (
    "# This repo's pytest config names several testpaths. If they cannot be collected",
    "# in one process (a conftest two of them import registers twice under",
    "# --import-mode=importlib, and the run dies before a test runs), the lane above",
    "# has no command to write. Replace it with these, one lane per testpath: each",
    "# declares full_suite = false and its own artifact, so every testpath stays",
    "# measured and each lane fails on its own.",
)


def _testpath_slug(testpath: str) -> str:
    """A lane name out of a testpath, read in the full-suite guard's spelling
    (`config._as_testpath`). It also names the lane's artifact and log file, so
    anything a path may hold and a filename may not becomes a dash. `.tests`
    and `../tests` are other directories than tests/, so their lanes take
    other names."""
    return "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in _as_testpath(testpath))


def _testpath_lane(lane: LaneSpec, testpath: str) -> LaneSpec:
    r"""The detected pytest lane narrowed to one testpath, carrying its own
    artifact pair: two lanes may not declare the same artifact path. It names
    its own coverage.py data file too, since the siblings start in one directory
    and two of them run at once would share `.coverage` there. The positional
    is the testpath in the full-suite guard's spelling: `/` is a separator pytest
    takes on every OS, where a `\` in the TOML string read `..\tests` as a tab."""
    name = f"{lane.name}-{_testpath_slug(testpath)}"
    artifact = f"{_COV_DIR}/{name}.json"
    results = f"{_COV_DIR}/junit-{name}.xml"
    positional = _as_testpath(testpath)
    command = (lane.command.replace(_PYTEST_INVOCATION, f"{_PYTEST_INVOCATION}{positional} ")
               .replace(lane.artifact, artifact).replace(lane.results_artifact, results))
    return lane._replace(name=name, command=command, artifact=artifact,
                         results_artifact=results,
                         env=(*lane.env, ("COVERAGE_FILE", f".coverage.{name}")))


def _commented_lane(lane: LaneSpec, scope_names: tuple[str, ...]) -> list[str]:
    """One lane stanza, commented out. `full_suite = false` is not decoration:
    the command carries a positional, which is exactly what the full-suite guard
    refuses, so a stub without it would not load when uncommented."""
    body = [line for line in _lane_stanza(lane, scope_names) if line]
    return [f"# {line}" for line in body + ["full_suite = false"]] + [""]


def _detected_pytest_lane(lanes: tuple[LaneSpec, ...]) -> LaneSpec | None:
    for lane in lanes:
        if _PYTEST_INVOCATION in lane.command:
            return lane
    return None


def _testpath_lane_stubs(lanes: tuple[LaneSpec, ...], scopes: dict[str, tuple[str, ...]],
                         testpaths: tuple[str, ...]) -> list[str]:
    """The one-lane-per-testpath fallback, commented out, or nothing.

    Nothing for a single testpath, which collects in one process by definition,
    and nothing when no detected pytest lane measures a scope: there is no lane
    to split and the stubs would name paths nothing in this config covers.
    """
    lane = _detected_pytest_lane(lanes)
    scope_names = _scopes_for(lane, scopes) if lane else ()
    if not scope_names or len(testpaths) < 2:
        return []
    stubs = [line for path in testpaths
             for line in _commented_lane(_testpath_lane(lane, path), scope_names)]
    return [*_TESTPATH_STUB_INTRO, *stubs]


def _scope_under_cwd(name: str, cwd: str,
                     paths: Mapping[str, tuple[str, ...]] | None) -> bool:
    """True when a lane at `cwd` measures scope `name`: any scope for a root
    lane, else only a scope whose declared paths sit under `cwd`."""
    if not cwd:
        return True
    declared = (paths or {}).get(name, (name,))
    return all(path == cwd or path.startswith(cwd + "/") for path in declared)


def _scopes_for(lane: LaneSpec, scopes: dict[str, tuple[str, ...]],
                paths: Mapping[str, tuple[str, ...]] | None = None) -> tuple[str, ...]:
    return tuple(name for name, languages in scopes.items()
                 if set(languages).intersection(lane.languages)
                 and _scope_under_cwd(name, lane.cwd, paths))


def live_lanes(lanes: tuple[LaneSpec, ...],
               scopes: dict[str, tuple[str, ...]],
               paths: Mapping[str, tuple[str, ...]] | None = None) -> tuple[LaneSpec, ...]:
    """The detected lanes init actually writes: the ones with a scope to measure.

    A lane with an empty scopes list measures nothing, so it goes back to being a
    template rather than papering over the gap — and it leaves no artifact behind
    either, which is what the .gitignore side of init needs to know.
    """
    return tuple(lane for lane in lanes if _scopes_for(lane, scopes, paths))


def _live_lanes(lanes: tuple[LaneSpec, ...],
                scopes: dict[str, tuple[str, ...]],
                paths: Mapping[str, tuple[str, ...]] | None = None) -> tuple[list[str], set[str]]:
    """Stanzas for the lanes init writes, and the parsers they cover."""
    lines: list[str] = []
    covered = set()
    for lane in live_lanes(lanes, scopes, paths):
        lines += _lane_stanza(lane, _scopes_for(lane, scopes, paths))
        covered.add(lane.parser)
    return lines, covered


# The python in the coveragepy template is a placeholder for the same reason
# the scoped-tests entries carry one: what a reader uncomments has to be the
# command init would have written live. A repo whose lockfile pins `uv run`
# read a bare `python` here and got the environment bug one uncomment later.
_VITEST = TOOLCHAINS["vitest"]
_TEMPLATES = {
    "coveragepy": ("# [[lane]]", '# name = "py"',
                   f'# command = "{_pytest_command("{python}")}"',
                   f'# artifact = "{_PY_ARTIFACT}"',
                   f'# results_artifact = "{_PY_RESULTS}"', '# parser = "coveragepy"'),
    "istanbul": ("# [[lane]]", '# name = "js"',
                 f'# command = "{_VITEST.init_command}{_js_routing(_VITEST, _JS_COV_DIR)} '
                 f'{_VITEST.junit_flags.format(cov=_JS_COV_DIR)}"',
                 f'# artifact = "{_JS_ARTIFACT}"',
                 f'# results_artifact = "{_JS_RESULTS}"', '# parser = "istanbul"'),
}


# `crapkit test-scoped FILES` runs one of these per scope. A scope with no
# template exits 3, so an entry is written for every scope init found: live
# where the repo's own files prove the command, commented where only the repo
# knows. The form follows where the tests live and which runner package.json
# names, never the language alone. The 0.4.x `{files}` template handed pytest a
# source file to collect from on the ordinary pkg/ + tests/ layout and exited
# 5, and a jest workspace was handed a vitest command.
_PYTEST_FILES = "{python} -m pytest {files} -q -p no:cacheprovider"
_PYTEST_SUITE = "{python} -m pytest {positional}-q -p no:cacheprovider"
_NPM_WORKSPACE = "npm run {script} -w {directory}"
_SCOPED_TEST_PLACEHOLDER = "<your test command> {files}"
_DEFAULT_PYTHON = "python"


class ScopedEntry(NamedTuple):
    """One [crapkit.scoped_tests] line, the comment line that goes above it,
    and whether init writes it live."""
    command: str
    why: str
    live: bool


class _ScopedFacts(NamedTuple):
    """What the repo's files say about its tests, read once for every scope."""
    launcher: str
    confirmed: frozenset[str]  # languages whose runner a detected lane proves
    tested: frozenset[str]     # scopes whose own paths hold a test file
    test_dir: str              # the one test directory outside every scope, or ""
    covered: bool              # does pytest's testpaths already collect test_dir?
    packages: Packages         # package.json fields by directory, "" for the root
    paths: Mapping[str, tuple[str, ...]] = ()  # declared paths per scope name


# The shape that marks a detected lane as the pytest lane, read in one place:
# the launcher and the confirmed-runner check spelled it two ways once, so a
# command ending at `-m pytest` was the pytest lane to one and not the other,
# and init wrote a commented template carrying a `uv run python` the same file
# had just refused to confirm.
_PYTEST_INVOCATION = " -m pytest "


def _pytest_lane_launcher(lanes: tuple[LaneSpec, ...]) -> str | None:
    """The python the lane that runs pytest runs it with, or None when no
    detected lane runs pytest at all."""
    for lane in lanes:
        head, sep, _ = lane.command.partition(_PYTEST_INVOCATION)
        if sep:
            return head
    return None


def python_launcher(lanes: tuple[LaneSpec, ...], fallback: str = _DEFAULT_PYTHON) -> str:
    """The python invocation the detected pytest lane already settled on, and
    `fallback` when no detected lane runs pytest.

    Read back off the lane rather than passed in beside it, so the scoped-tests
    entry runs the suite the way the coverage lane runs it and the two cannot
    drift: a `uv run python` lane with a bare `python` step 4 would measure one
    environment and test another.

    A repo with no pytest marker file has no lane to read, and every python
    line init writes for it is commented. `fallback` is what init would have
    run had there been one, so those lines uncomment into the same environment.
    """
    launcher = _pytest_lane_launcher(lanes)
    return fallback if launcher is None else launcher


def _confirmed_languages(lanes: tuple[LaneSpec, ...]) -> frozenset[str]:
    """Languages whose scoped command a detected lane already proves.

    Only pytest: the presence signal that wrote the py coverage lane makes
    `python -m pytest` known-good. The js runners stay unconfirmed on purpose,
    because which vitest or jest config a file-scoped run needs is exactly
    what presence detection cannot see; a workspace's own test script is the
    one js form the repo itself vouches for, and `_js_entry` writes it live."""
    return frozenset({"python"} if _pytest_lane_launcher(lanes) is not None else ())


def _test_top(path: str) -> str:
    """The top-level directory of a tracked test file, "" for anything else.
    Only `/` separates: git prints it on every platform."""
    top, sep, _ = path.partition("/")
    return top if sep and is_test_file(path) else ""


def _repo_test_dir(tracked, claimed: frozenset[str]) -> str:
    """The one top-level directory outside every scope's paths (`claimed`) that
    holds test files, or "" when there is none or more than one to name. Naming
    one of two would run half the suite and call it whole."""
    tops = {top for top in map(_test_top, tracked) if top and top not in claimed}
    return next(iter(tops)) if len(tops) == 1 else ""


def _covered_by_testpaths(test_dir: str, testpaths: tuple[str, ...]) -> bool:
    """Does a bare `pytest` already collect test_dir, because testpaths names
    it or a directory under it? Then a positional would only repeat the config,
    and the full-suite guard reads a repeated positional as narrowing. Each
    testpath is read in that guard's own spelling (`config._as_testpath`), so
    `.tests` and `../tests` are not tests/."""
    cleaned = [_as_testpath(path) for path in testpaths]
    return bool(test_dir) and any(p == test_dir or p.startswith(test_dir + "/") for p in cleaned)


def _suite_why(name: str, facts: _ScopedFacts) -> str:
    where = f"no test file under {name}/, so the whole suite runs"
    if not facts.test_dir:
        return where
    if facts.covered:
        return f"{where}; pytest's testpaths already collects {facts.test_dir}/"
    return f"{where}, from {facts.test_dir}/"


def _python_entry(name: str, facts: _ScopedFacts) -> ScopedEntry:
    """`{files}` where the scope holds its own tests; the whole-suite form
    everywhere else, naming the repo's test directory unless testpaths already
    collects it. A scoped template with no {files} runs verbatim."""
    live = "python" in facts.confirmed
    if name in facts.tested:
        return ScopedEntry(_PYTEST_FILES.replace("{python}", facts.launcher),
                           f"{name}/ holds its own tests, so {{files}} narrows the run "
                           "to the files named", live)
    positional = f"{facts.test_dir} " if facts.test_dir and not facts.covered else ""
    command = _PYTEST_SUITE.replace("{python}", facts.launcher).replace("{positional}", positional)
    return ScopedEntry(command, _suite_why(name, facts), live)


def _workspace_script(packages: Packages, directory: str) -> str | None:
    return _npm_test_script(packages.get(directory, NO_PACKAGE).scripts)


def _workspace_dir(name: str, facts: _ScopedFacts) -> str:
    declared = facts.paths.get(name, (name,)) if facts.paths else (name,)
    return declared[0] if len(declared) == 1 else name


def _shell_ws_arg(directory: str) -> str:
    return f'"{directory}"' if any(ch.isspace() for ch in directory) else directory


def _toml_str(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _js_entry(name: str, facts: _ScopedFacts) -> ScopedEntry:
    """A workspace runs its own test script from the root; a root scope gets
    the related-tests mode of the runner package.json names; nothing named
    gets the placeholder. Keyed by runner, never by language: jest exits on
    vitest's flags and vitest on jest's."""
    directory = _workspace_dir(name, facts)
    script = _workspace_script(facts.packages, directory)
    if script:
        return ScopedEntry(_NPM_WORKSPACE.format(script=script, directory=_shell_ws_arg(directory)),
                           f"{directory}/ is an npm workspace with its own {script} script, "
                           "run from the root with -w", True)
    runner = _js_runner(facts.packages.get("", NO_PACKAGE))
    if runner:
        return ScopedEntry(TOOLCHAINS[runner].related_tests, f"{runner}'s related-tests mode, keyed by "
                           "the runner package.json names", False)
    return ScopedEntry(_SCOPED_TEST_PLACEHOLDER,
                       "package.json names no single runner; replace the placeholder", False)


def _scoped_entry(name: str, languages: tuple[str, ...], facts: _ScopedFacts) -> ScopedEntry:
    """The entry for one scope, from its languages and the repo's facts."""
    if "python" in languages:
        return _python_entry(name, facts)
    if any(lang in _JS_LANGUAGES for lang in languages):
        return _js_entry(name, facts)
    return ScopedEntry(_SCOPED_TEST_PLACEHOLDER,
                       f"no runner known for {', '.join(languages)}; replace the placeholder",
                       False)


def _scoped_lines(scopes: dict[str, tuple[str, ...]],
                  facts: _ScopedFacts) -> tuple[list[str], list[str]]:
    """Live entry lines and commented entry lines, each under the one comment
    line that names the form chosen and why."""
    live: list[str] = []
    rest: list[str] = []
    for name, languages in scopes.items():
        entry = _scoped_entry(name, languages, facts)
        target = live if entry.live else rest
        prefix = "" if entry.live else "# "
        target += [f"# {name}: {entry.why}", f'{prefix}{name} = "{_toml_str(entry.command)}"']
    return live, rest


def _scoped_facts(declared: dict[str, tuple[str, ...]], lanes: tuple[LaneSpec, ...],
                  launcher: str, testpaths: tuple[str, ...], tracked,
                  package_json: PackageJson) -> _ScopedFacts:
    """`declared` maps each scope to its paths: a test belongs to a scope by
    path, and a folded scope's name is no directory."""
    test_dir = _repo_test_dir(tracked, frozenset(path for paths in declared.values()
                                                 for path in paths))
    return _ScopedFacts(launcher, _confirmed_languages(lanes),
                        scopes_with_tests(tracked, declared),
                        test_dir, _covered_by_testpaths(test_dir, testpaths),
                        _packages(package_json), declared)


def _scoped_tests_stub(scopes: dict[str, tuple[str, ...]], facts: _ScopedFacts) -> list[str]:
    """The [crapkit.scoped_tests] block: live entries where the repo's own files
    prove the command, commented templates for the rest.

    A confirmed runner written commented would hand doctor a warning about a
    gap init could have closed. Every commented line still uncomments as
    written: a stub a reader has to rewrite before it parses is no better than
    the nothing that used to be here.
    """
    live, rest = _scoped_lines(scopes, facts)
    intro = ["# `crapkit test-scoped FILES` runs one command per scope, with {files}",
             "# replaced by that scope's files, each quoted; a template with no {files}",
             "# runs as written, which is how a scope whose tests live elsewhere runs them."]
    return intro + _live_block(live) + _commented_block(rest, bool(live)) + [""]


def _live_block(live: list[str]) -> list[str]:
    return ["[crapkit.scoped_tests]"] + live if live else []


def _commented_block(rest: list[str], has_live: bool) -> list[str]:
    if not rest:
        return []
    header = ["# Uncomment what fits:"] + ([] if has_live else ["# [crapkit.scoped_tests]"])
    return header + rest


def runner_workspaces(package_json: PackageJson) -> list[tuple[str, str]]:
    """Every workspace directory whose package.json names one runner, paired
    with that runner, for init's summary to name when it could not pick a lane
    among them."""
    return _runner_workspaces(_packages(package_json))


def _template_stanza(parser: str, launcher: str) -> list[str]:
    """One commented lane template, with the python it names filled in. The js
    templates carry no placeholder, so they come back as written."""
    return [line.replace("{python}", launcher) for line in _TEMPLATES[parser]]


class CommentedLane(NamedTuple):
    """A detected toolchain's stanza, written commented, and the scopes it
    would measure: those holding its languages that no live lane measures."""
    toolchain: str
    stanza: Stanza
    scopes: tuple[str, ...]


def commented_lanes(scopes: dict[str, tuple[str, ...]], lanes: tuple[LaneSpec, ...],
                    markers: frozenset[str],
                    paths: Mapping[str, tuple[str, ...]] | None = None) -> tuple[CommentedLane, ...]:
    """One per toolchain whose markers sit at the repo root and whose languages
    some unmeasured scope holds, in table order. Markers are root files only:
    a nested Cargo.toml is a crate whose lane the owner declares with `cwd`.
    Each stanza's command is spelled for the shell lane commands run under."""
    from . import config

    measured = {name for lane in live_lanes(lanes, scopes, paths)
                for name in _scopes_for(lane, scopes, paths)}
    found = ((row, _unmeasured(row, scopes, measured)) for row in detected(markers))
    return tuple(CommentedLane(row.name, row.stanza.resolved(markers, config.SHELL_IS_CMD), names)
                 for row, names in found if names)


def _unmeasured(row: Toolchain, scopes: dict[str, tuple[str, ...]],
                measured: set[str]) -> tuple[str, ...]:
    """The scopes holding one of the row's languages that no live lane measures."""
    return tuple(name for name, languages in scopes.items()
                 if name not in measured and set(languages).intersection(row.languages))


_TOOLCHAIN_HEADING = ("# Lanes for the toolchains this repo uses: uncomment one and delete "
                      "coverage_optional from its scopes to measure them "
                      "(docs/upgrading.md#turning-a-cc-only-scope-into-a-measured-one).")


def _toolchain_lanes(commented: tuple[CommentedLane, ...]) -> list[str]:
    """The commented stanzas under their one heading line, or nothing."""
    lines = [line for lane in commented for line in _toolchain_stanza(lane)]
    return [_TOOLCHAIN_HEADING, *lines] if lines else []


_STANZA_KEYS = ("name", "command", "artifact", "parser", "path_prefix")


def _toolchain_stanza(lane: CommentedLane) -> list[str]:
    """The stanza's notes, each a comment that stays one when the lane is
    uncommented, then its keys in order (path_prefix only when set), then the
    scopes it would measure."""
    stanza = lane.stanza._asdict()
    notes = [f"# # {note}" for note in lane.stanza.notes]
    keys = [f'# {key} = "{stanza[key]}"' for key in _STANZA_KEYS if stanza[key] is not None]
    return [*notes, "# [[lane]]", *keys, f"# scopes = [{_quoted(lane.scopes)}]", ""]


def _template_lines(covered: set[str], scopes: dict[str, tuple[str, ...]],
                    launcher: str = _DEFAULT_PYTHON,
                    commented: tuple[CommentedLane, ...] = ()) -> list[str]:
    """The parser templates no live lane covers, then one commented stanza per
    detected toolchain."""
    return _parser_templates(covered, scopes, launcher) + _toolchain_lanes(commented)


def _parser_templates(covered: set[str], scopes: dict[str, tuple[str, ...]],
                      launcher: str) -> list[str]:
    """Commented lane templates for the parsers no live lane covers.

    None at all when every scope is cc-only: no template fits a language init
    writes no live lane for, and a template would be a step the reader cannot
    take. A detected toolchain's own stanza is that step.
    """
    if all(cc_only_scope(languages) for languages in scopes.values()):
        return []
    # the template's scope is a placeholder on purpose: writing a real scope
    # name pointed a TS lane template at a python project's sources
    lines: list[str] = []
    for parser in sorted(_TEMPLATES):
        if parser not in covered:
            lines += [*_template_stanza(parser, launcher), '# scopes = ["<your-scope>"]', ""]
    if not lines:
        return []
    return ["# Declare one [[lane]] per coverage command, then run `crapkit coverage`.", *lines]


def starter_toml(scopes: dict[str, tuple[str, ...]], lanes: tuple[LaneSpec, ...] = (),
                 *, interpreter: str = _DEFAULT_PYTHON,
                 testpaths: tuple[str, ...] = (), tracked=(),
                 package_json: PackageJson = None,
                 markers: frozenset[str] = frozenset(),
                 paths: Mapping[str, tuple[str, ...]] | None = None) -> str:
    """The starter crapkit.toml. Every python line, live or commented, names
    `interpreter`: the python a committed config can call, lockfile prefix
    included. More than one pytest `testpaths` adds the one-lane-per-testpath
    fallback, commented out, each at `full_suite = false`. `tracked` and
    `package_json` (the packages `detect_lanes` read) pick each scope's
    scoped-test form; without them python gets the whole-suite form and js the
    placeholder. `markers` are the repo-root files init read; a toolchain they
    show gets its lane commented (`commented_lanes`). `paths` holds each scope
    `cut_scopes` folded; any other scope's one path is its name.
    """
    declared = {name: (paths or {}).get(name, (name,)) for name in scopes}
    lines = ["[crapkit]", "target = 6", ""]
    for name, languages in scopes.items():
        lines += _scope_stanza(name, declared[name], languages)
    lines += _exclude_stanza()
    live, covered = _live_lanes(lanes, scopes, declared)
    live += _testpath_lane_stubs(lanes, scopes, testpaths)
    launcher = python_launcher(lanes, interpreter)
    facts = _scoped_facts(declared, lanes, launcher, testpaths, tracked, package_json)
    commented = commented_lanes(scopes, lanes, markers, declared)
    return "\n".join(lines + live + _template_lines(covered, scopes, launcher, commented)
                     + _scoped_tests_stub(scopes, facts))


_STORE_IGNORE = ".crapkit/"


def _artifact_ignore(artifact: str) -> str:
    """What to ignore for one lane's artifact. A file inside a directory ignores
    the DIRECTORY: istanbul writes a whole coverage/ tree beside
    coverage-final.json, and ignoring the one file leaves the rest untracked."""
    top, sep, _ = artifact.partition("/")
    return f"{top}/" if sep else top


def _runner_droppings(lane: LaneSpec) -> list[str]:
    """What the lane's coverage producer leaves beside the artifact, whatever
    runner starts it: coverage.py drops its data file and Python's bytecode
    caches into the consumer's tree (coverage_format's `DROPPINGS`)."""
    return list(lane_format(lane).DROPPINGS)


def gitignore_entries(lanes: tuple[LaneSpec, ...]) -> list[str]:
    """Everything adopting crapkit will drop in the consumer's tree: its own
    store, the artifact of each lane init wrote, and the runner's droppings.
    Order is stable and duplicates collapse, so two lanes sharing a directory
    ignore it once."""
    entries = [_STORE_IGNORE, *(entry for lane in lanes
                                for entry in (_artifact_ignore(lane.artifact),
                                              *_runner_droppings(lane)))]
    return list(dict.fromkeys(entries))


def _appended(current: str, entries: list[str]) -> str:
    """The new entries under their own heading, after whatever was already there."""
    block = "# crapkit\n" + "".join(f"{entry}\n" for entry in entries)
    if not current:
        return block
    separator = "\n" if current.endswith("\n") else "\n\n"
    return current + separator + block


def gitignore_update(current: str, lanes: tuple[LaneSpec, ...]) -> tuple[str, list[str]]:
    """The .gitignore this repo needs, and the entries it gained. Pure.

    Idempotent: an entry the file already carries is never written twice, so a
    repo that adopted crapkit by hand gets no duplicate lines.
    """
    present = {line.strip() for line in current.splitlines()}
    added = [entry for entry in gitignore_entries(lanes) if entry not in present]
    if not added:
        return current, []
    return _appended(current, added), added


GITATTRIBUTES_LINE = "crapkit-reasons.tsv merge=union"


def _carries_reasons_union(line: str) -> bool:
    tokens = line.split()
    return len(tokens) >= 2 and tokens[0] == "crapkit-reasons.tsv" and "merge=union" in tokens[1:]


def has_gitattributes_line(text: str) -> bool:
    """True when `text` already assigns `merge=union` to `crapkit-reasons.tsv`."""
    return any(_carries_reasons_union(line) for line in text.splitlines())


def gitattributes_update(current: str) -> tuple[str, list[str]]:
    """The .gitattributes this repo needs, and the lines it gained. Pure.

    Idempotent: when the file already assigns `merge=union` to
    `crapkit-reasons.tsv`, it is returned unchanged with no added lines.
    """
    if has_gitattributes_line(current):
        return current, []
    return _appended(current, [GITATTRIBUTES_LINE]), [GITATTRIBUTES_LINE]
