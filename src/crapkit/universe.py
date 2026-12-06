"""Assign tracked files to scopes, apply exclusions, name what fell through. Pure.

The file universe itself comes from `git ls-files` in the shell layer; lizard is
always fed these explicit lists because its own directory walking descends
nested node_modules (measured hang).

A name git gives in bytes that are not UTF-8 has no spelling a row can be keyed
on. It arrives in the list in its surrogateescape spelling (gitpaths), and the
scope assignment below judges it by claim. `claimed_unreadable` lists each one
a scope takes, with its scope, for a gate adapter to hand to the gate; the
scan refuses them with exit 3 and names the rename: left out, a scoped file
nothing read would pass every gate. Any other such name is left out, and the
verdict lists it (`Universe.unreadable`) for the command to name once.
"""
from __future__ import annotations

import fnmatch
import re
from collections.abc import Callable
from typing import NamedTuple

from .config import Config, Scope
from .errors import ConfigError, UnreadableNameError
from .gitpaths import readable, shown
from .languages import LANGUAGE_EXTENSIONS


# Test directories are excluded case-insensitively: Swift convention capitalizes Tests/.
_TEST_DIR = re.compile(r"(^|/)(tests?|__tests__)(/|$)", re.IGNORECASE)

# So are dot-directories, and for the same reason: `.github/`, `.cursor/` and
# `.specify/` hold helper scripts written in the repo's own languages, and
# `crapkit init` refuses to build a scope out of a directory whose name opens
# with a dot. Without this the two halves of the tool disagreed about whether
# .github/ is code — init left it unscoped, doctor FAILed the config init had
# just written for exactly that. A dot FILE stays in the corpus; only a
# directory component is hidden.
_DOT_DIR = re.compile(r"(^|/)\.[^/]+/")

_NEVER = re.compile(r"(?!x)x").match  # an empty glob list must exclude NOTHING


def _glob_regex(glob: str) -> str:
    """One glob as a regex. A leading `**/` is zero or more directories, so
    `**/dist/**` reaches a repo-root dist/ as well as web/dist/. fnmatch alone
    reads `**` as `*` and demands a directory in front, which is why 0.4.12
    wrote every default glob twice. The rest of the glob is fnmatch as written,
    so a hand-written root form (`dist/**`) keeps matching what it matched."""
    if glob.startswith("**/"):
        return r"(?:.*/)?" + fnmatch.translate(glob[3:])
    return fnmatch.translate(glob)


def exclude_matcher(globs: tuple[str, ...]) -> Callable[[str], re.Match[str] | None]:
    """The exclude globs as ONE compiled alternation, matched against a lowered path.

    `fnmatch.fnmatch` normcases BOTH arguments on every call, and on Windows
    that is an LCMapStringEx syscall per path per glob (measured: 593k calls,
    0.44s on a 31.6k-file repo) for a lowering the caller already did. Compile
    once, match once. Build it OUTSIDE any per-file loop.
    """
    if not globs:
        return _NEVER
    return re.compile("|".join(_glob_regex(g.lower()) for g in globs)).match


def in_test_dir(path: str) -> bool:
    """Does a test, tests or __tests__ component, in any case, put this path in a
    test directory? The scored corpus drops such a path whatever the exclude globs
    say, and `test-scoped` routes one outside every scope; a test NAME elsewhere
    (test_x.py, x.spec.ts) is source until an exclude glob says otherwise."""
    return _TEST_DIR.search(path) is not None


def excluded(path: str, match_glob: Callable[[str], re.Match[str] | None]) -> bool:
    return bool(in_test_dir(path) or _DOT_DIR.search(path) or match_glob(path.lower()))


def _source_extensions(languages: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(e for lang in languages for e in LANGUAGE_EXTENSIONS[lang])


# `str.endswith("")` is true of every path, so the extension arm costs the same
# whether a caller filters by language or not — no per-file branch to skip it.
ANY_EXTENSION = ("",)


class ScopeMatch(NamedTuple):
    """One DECLARED SCOPE PATH's tests, precomputed once per run.

    One entry per path rather than per scope, because depth is a property of the
    path: a scope declaring both `src` and `packages/web/src` claims a file
    under each at a different depth.
    """
    name: str
    path: str
    prefix: str
    extensions: tuple[str, ...]


def _ordered(matches) -> tuple[ScopeMatch, ...]:
    """Deepest declared path first; ties keep declaration order (sort is stable).

    Depth lives in the ORDER so that owning_scope stays a single pass that
    returns on its first hit. Ranking inside the loop would pay for every
    matcher on every path, and this loop runs once per file on a 31.6k-file scan.
    """
    return tuple(sorted(matches, key=lambda m: -len(m.path)))


def _scope_match(name: str, path: str, extensions: tuple[str, ...]) -> ScopeMatch:
    """The root's empty prefix matches all files and ranks below child paths."""
    path = path.rstrip("/")
    if path == ".":
        return ScopeMatch(name, "", "", extensions)
    return ScopeMatch(name, path, path + "/", extensions)


def scope_matchers(scopes: tuple[Scope, ...]) -> tuple[ScopeMatch, ...]:
    """Matchers for the scored corpus: a scope claims a path only when one of its
    languages claims the extension too."""
    return _ordered(_scope_match(s.name, p, _source_extensions(s.languages))
                    for s in scopes for p in s.paths)


def path_matchers(scope_paths: dict[str, tuple[str, ...]]) -> tuple[ScopeMatch, ...]:
    """Matchers for the callers that ask about any file at all, whatever it is.

    Lane staleness counts a fixture, a .md or a config file under a scope, and
    `test-scoped` routes files whose language no scope declares, so both read
    ownership with the extension arm open.
    """
    return _ordered(_scope_match(name, p, ANY_EXTENSION)
                    for name, paths in scope_paths.items() for p in paths)


# What a tracked file has to look like to count as a test when init and doctor
# ask whether a scope holds one: under a test directory, or named the way the
# runner conventions name a test (test_x.py, x_test.py, x.test.ts, x.spec.ts,
# and Go's x_test.go). A conftest.py configures tests and is none.
_TEST_NAME = re.compile(
    r"(^|/)(test_[^/]*\.py|[^/]*_test\.(py|go)|[^/]*\.(test|spec)\.[^/]+)$", re.IGNORECASE)


def is_test_file(path: str) -> bool:
    """Is this tracked path a test, by directory or by name?"""
    return bool(_TEST_DIR.search(path) or _TEST_NAME.search(path))


def scopes_with_tests(files, scope_paths: dict[str, tuple[str, ...]]) -> frozenset[str]:
    """The scopes whose declared paths hold at least one test file.

    Read with the extension arm open, the way lane staleness and `test-scoped`
    read ownership: a test is claimed by its path, whatever its language. Both
    `init` (which scoped-test form to write) and `doctor` (whether a {files}
    template can collect anything) ask here, so the two cannot disagree about
    one scope. `files` are git's paths: `/` separates directories on every
    platform, and a backslash is part of a filename.
    """
    matchers = path_matchers(scope_paths)
    owners = (owning_scope(path, matchers) for path in files if is_test_file(path))
    return frozenset(owner for owner in owners if owner is not None)


def owning_scope(path: str, matchers: tuple[ScopeMatch, ...]) -> str | None:
    """Name of the scope that claims path, or None when no scope does.

    The deepest declared path wins, so a nested scope beats the parent that also
    contains it — the rule README states for `test-scoped`. The scored corpus,
    lane staleness and the brief packet all ask here: when they answered
    separately, `brief` took a function's lane and test command from one scope
    and its ceiling from another.

    A scope matching by path but not by extension is skipped rather than ending
    the search, or two scopes sharing a prefix silently black-hole each other's
    files. The exact arm is what makes a scope that declares a FILE rather than
    a directory own that file.
    """
    for m in matchers:
        if (path == m.path or path.startswith(m.prefix)) and _has_extension(path, m.extensions):
            return m.name
    return None


_SEVERAL_TEMPLATES = (
    "{path} is a test file outside every scope and {n} scopes declare templates "
    "({names}). Two routes work: name a SOURCE file from the scope you mean and "
    "give that scope a {table} template with no {{files}} placeholder, which "
    "runs the scope's whole suite; or move the test file under one scope's paths, "
    "where a {{files}} template can name it."
)


def route_to_templates(paths, scope_paths: dict[str, tuple[str, ...]], templates: dict,
                       table: str) -> dict[str, list[str]]:
    """Each path under the scope whose `[crapkit.<table>]` template runs it.

    `test-scoped` and `step-coverage` both route here, each naming its own table,
    so a refusal names the table the user has to edit. `paths` are root-relative
    in git's spelling: `owning_scope` matches on a prefix, and `./src/a.py`
    shares none with `src`, so the CLI places each argument before it calls.
    """
    matchers = path_matchers(scope_paths)
    by_scope: dict[str, list[str]] = {}
    for path in paths:
        owner = owning_scope(path, matchers) or _template_outside_scopes(path, templates, table)
        if owner not in templates:
            raise ConfigError(f"no [crapkit.{table}] template for scope {owner!r}")
        by_scope.setdefault(owner, []).append(path)
    return by_scope


def _template_outside_scopes(path: str, templates: dict, table: str) -> str:
    """Test directories sit outside every scope by design, so a file in one routes
    to the templated scope, unambiguously when there is exactly one. A test name
    elsewhere is source to the scored corpus and routes nowhere: calling
    tools/test_helper.py a test once ran the only template on a file no scope owns."""
    if not in_test_dir(path):
        raise ConfigError(f"{path} belongs to no declared scope, and only a file under a "
                          "test, tests or __tests__ directory runs without one")
    if len(templates) != 1:
        raise ConfigError(_no_one_template(path, templates, table))
    return next(iter(templates))


def _no_one_template(path: str, templates: dict, table: str) -> str:
    """Why a file in a test directory outside every scope has no template to run it."""
    if not templates:
        return (f"{path} is a test file outside every scope, and no scope declares a "
                f"[crapkit.{table}] template")
    return _SEVERAL_TEMPLATES.format(path=path, n=len(templates), table=table,
                                     names=", ".join(sorted(templates)))


def _has_extension(path: str, extensions: tuple[str, ...]) -> bool:
    """Does the path end in one of these lower-case extensions, in any letter case?

    lizard picks a file's reader with a case-blind suffix match, so
    `src/MAIN.CPP` is C++ to the reader, and it has to be C++ to the scope:
    compared case-exactly it was neither scored nor named unclaimed, and the
    commit gate passed a ccn-8 function in it. Only the extension folds; the
    directory part stays exact, because git keys a path by its bytes.
    """
    return path.lower().endswith(extensions)


def overlapping_scope(directory: str, matchers: tuple[ScopeMatch, ...]) -> str | None:
    """A scope containing this directory or declaring a path below it.

    Init asks with path matchers because a nested configuration would shadow
    every language below it. Both directions use the corpus ownership rule,
    including its empty prefix for a repository-wide scope.
    """
    owner = owning_scope(directory, matchers)
    if owner is not None:
        return owner
    subtree = (_scope_match("nested", directory, ANY_EXTENSION),)
    return next((m.name for m in matchers if owning_scope(m.path, subtree) is not None), None)


class Universe(NamedTuple):
    """Every candidate file's verdict.

    A candidate is a non-excluded path some scope's language claims by
    extension. `unclaimed` is the set that used to vanish here: source in a
    declared language that no scope PATH owns, which then commits with zero
    gating. `oversized` names what the byte ceiling cut, with the sizes, so
    the skip is reported rather than silent. `unreadable` holds each name git
    gave in bytes that are not UTF-8 and no scope takes, left out and never
    keyed; one a scope takes never gets here, because the scan refuses it.
    """
    by_scope: dict[str, list[str]]
    unclaimed: tuple[str, ...]
    oversized: tuple[tuple[str, int], ...]
    unreadable: tuple[str, ...] = ()


def _candidate(path: str, matchers: tuple[ScopeMatch, ...]) -> tuple[str | None, bool]:
    """(owning scope or None, whether any scope's language claims the extension)."""
    owner = owning_scope(path, matchers)
    if owner is not None:
        return owner, True
    return None, any(_has_extension(path, m.extensions) for m in matchers)


def _candidates(files: list[str], cfg: Config,
                matchers: tuple[ScopeMatch, ...]) -> list[tuple[str, str | None]]:
    match_glob = exclude_matcher(cfg.exclude_globs)
    out = []
    for path in files:
        if excluded(path, match_glob):
            continue
        owner, known_language = _candidate(path, matchers)
        if known_language:
            out.append((path, owner))
    return out


def _oversize(path: str, max_bytes: int | None, size_of) -> int | None:
    """The file's size when the byte ceiling puts it out of reach, else None.

    No limit means no stat: the size lookup is a syscall per file, and a repo
    without max_file_bytes must not pay for a rule it never set.
    """
    if max_bytes is None or size_of is None:
        return None
    size = size_of(path)
    return size if size > max_bytes else None


def _partition(candidates: list[tuple[str, str | None]], scopes: tuple[Scope, ...],
               max_bytes: int | None, size_of):
    assigned: dict[str, list[str]] = {s.name: [] for s in scopes}
    unclaimed, oversized = [], []
    for path, owner in candidates:
        size = _oversize(path, max_bytes, size_of)
        if size is not None:
            oversized.append((path, size))
        elif owner is not None:
            assigned[owner].append(path)
        else:
            unclaimed.append(path)
    return assigned, unclaimed, oversized


_NAMED = 5  # left-out names a command names one by one before it counts the rest


def left_out_lines(names: tuple[str, ...]) -> list[str]:
    """The lines a command prints for the names its scan left out: one per
    name, the first five, then one line with the count of the rest."""
    lines = [f"crapkit: left out {shown(name)}: git names it in bytes that are not UTF-8, and crapkit "
             "reads every path as UTF-8; rename it (git mv) to have it read" for name in names[:_NAMED]]
    if len(names) > _NAMED:
        lines.append(f"crapkit: left out {len(names) - _NAMED} more name(s) that are not UTF-8")
    return lines


def claimed_text(claimed: list[tuple[str, str]]) -> str:
    path, scope = claimed[0]
    more = f" (and {len(claimed) - 1} more)" if len(claimed) > 1 else ""
    return (f"{shown(path)}{more} is in scope {scope!r}, but git names it in bytes that are not "
            "UTF-8 and crapkit reads every path as UTF-8; a file a scope takes is refused, not "
            "left out, so no gate passes it unread: rename it (git mv) to a UTF-8 name")


def claiming_scope(path: str, cfg: Config) -> str | None:
    """The scope the scan's rule gives one path (excludes, extension, deepest
    declared path), whether or not its name is UTF-8, or None when none takes
    it. For a caller that answers for one name without refusing it."""
    found = _candidates([path], cfg, scope_matchers(cfg.scopes))
    return found[0][1] if found else None


def claimed_unreadable(files: list[str], cfg: Config) -> list[tuple[str, str]]:
    """Each (path, scope) the scan's rule takes among the names git gives in
    bytes that are not UTF-8, sorted and each once, the path in its
    surrogateescape spelling. A gate adapter hands each one to the gate; the
    scan refuses them."""
    _, unreadable = _split_readable(files)
    if not unreadable:
        return []
    candidates = _candidates(list(unreadable), cfg, scope_matchers(cfg.scopes))
    return sorted((path, owner) for path, owner in candidates if owner is not None)


def scan_files(files: list[str], cfg: Config, *,
               size_of: Callable[[str], int] | None = None) -> Universe:
    """The whole verdict. `size_of` is injected so this stays pure; the shell
    layer passes a working-tree stat, and callers with no tree pass nothing.
    A name that is not UTF-8 is refused with exit 3 when a scope takes it, the
    sentence naming the first and counting the rest, and listed in
    `unreadable` otherwise; it is never keyed, and never listed as unclaimed."""
    matchers = scope_matchers(cfg.scopes)
    keyed, unreadable = _split_readable(files)
    claimed = claimed_unreadable(list(unreadable), cfg)
    if claimed:
        raise UnreadableNameError(claimed_text(claimed), [path for path, _ in claimed])
    assigned, unclaimed, oversized = _partition(
        _candidates(keyed, cfg, matchers), cfg.scopes, cfg.max_file_bytes, size_of)
    return Universe({name: sorted(paths) for name, paths in assigned.items()},
                    tuple(sorted(unclaimed)), tuple(sorted(oversized)), unreadable)


def _split_readable(files: list[str]) -> tuple[list[str], tuple[str, ...]]:
    """The names a row can key, in their order, and the unreadable ones,
    sorted and each once."""
    keyed, unreadable = [], set()
    for path in files:
        if readable(path):
            keyed.append(path)
        else:
            unreadable.add(path)
    return keyed, tuple(sorted(unreadable))


def assign_files(files: list[str], cfg: Config, *,
                 size_of: Callable[[str], int] | None = None) -> dict[str, list[str]]:
    """Just the per-scope mapping, for callers with no use for the dropped sets."""
    return scan_files(files, cfg, size_of=size_of).by_scope
