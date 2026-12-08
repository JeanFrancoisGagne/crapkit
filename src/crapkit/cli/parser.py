"""The argument parser and the process entry point: every subcommand's flags in
one place, the lazy --version action, and main()'s stream reconfiguration and
CrapkitError-to-exit-code mapping."""
from __future__ import annotations

import argparse
import os
import sys

from .. import __version__
from ..errors import ConfigError, CrapkitError, GitError
from ..invocation import _self, quoted_path, shell_arg

# The claude-* namespace, named here rather than read off the parser, because the
# guard has to answer before argparse sees the argv at all. A plugin's hooks.json
# ships machine-wide and can name a subcommand an older installed CLI does not
# have, or a flag it does not define; argparse answers either with exit 2 and a
# usage dump, which on PostToolUse lands in the model's context on every edit.
# Exit 0 is the only safe answer: silent for a subcommand, one line naming the
# flag for a flag. It is what makes every future plugin-ahead-of-CLI drift harmless.
_CLAUDE_SUBCOMMANDS = frozenset({"claude-hook"})


class _Handler:
    """A subcommand's handler, named at parser-build time and imported when it runs.

    argparse holds this where the function used to sit, and main() still calls
    args.func(args). Naming eight families to build the parser imported all
    eight, so `crapkit runs list` paid for the mutation engine and the verifier,
    and `hook-precommit` paid for them at every git commit.
    """

    __slots__ = ("_family", "_name")

    def __init__(self, family: str, name: str) -> None:
        self._family = family
        self._name = name

    def __call__(self, args):
        from importlib import import_module

        return getattr(import_module(f"{__package__}.{self._family}"), self._name)(args)

    def __repr__(self) -> str:
        return f"<{__package__}.{self._family}.{self._name}>"


def _version_line() -> str:
    """`crapkit <version>` — the program AND the number, so a pasted bug report
    says what produced it.

    The installed distribution answers, because pyproject.toml is where the
    number is published. `__version__` is the fallback for a source tree with
    nothing installed, which is where the git merge driver runs.

    importlib.metadata reads that number out of the installed METADATA file,
    dragging in email, csv, typing and importlib.resources to do it. Reading the
    same header straight costs a directory listing, so when it produces the
    number the package already carries, both sources say the same thing and
    neither import is worth making. A disagreement, or a distribution this scan
    cannot see, goes to importlib.metadata and takes its answer.
    """
    return f"crapkit {_version_number()}"


def _version_number() -> str:
    if _published_version() == __version__:
        return __version__
    return _metadata_version()


def _metadata_version() -> str:
    """The authority, for what reading a header cannot settle."""
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("crapkit")
    except PackageNotFoundError:
        return __version__


def _published_version() -> str | None:
    """The Version: header of the first crapkit dist-info on sys.path — the same
    file, found the same way, that importlib.metadata would answer from."""
    for entry in sys.path:
        metadata = _dist_info_metadata(entry)
        if metadata:
            return _version_field(metadata)
    return None


def _dist_info_metadata(entry: str) -> str | None:
    """<entry>/crapkit-*.dist-info/METADATA, when this path entry holds one."""
    try:
        names = os.listdir(entry or ".")
    except OSError:
        return None  # a zip, a stale path entry, an unreadable directory
    for name in names:
        if _is_crapkit_dist_info(name):
            return os.path.join(entry, name, "METADATA")
    return None


def _is_crapkit_dist_info(name: str) -> bool:
    low = name.lower()
    return low.startswith("crapkit-") and low.endswith(".dist-info")


def _version_field(path: str) -> str | None:
    """METADATA's Version: header. Headers stop at the first blank line; the
    long description below it is free to contain anything."""
    from ..repotext import lenient

    try:
        with open(path, "rb") as handle:
            return _version_header(lenient(line) for line in handle)
    except OSError:
        return None


def _version_header(lines) -> str | None:
    for line in lines:
        if not line.strip():
            return None
        if line.startswith("Version:"):
            return line.partition(":")[2].strip()
    return None


class _VersionAction(argparse.Action):
    """`--version`, resolved when it is asked for.

    argparse's own version action wants the finished string at parser-build
    time, and reading the installed distribution costs ~30ms. build_parser()
    runs on every invocation, `crapkit hook-precommit` included, and the hook is
    measured in what a developer waits for at every `git commit`.
    """

    def __init__(self, option_strings, dest, **kwargs):
        super().__init__(option_strings, dest, nargs=0, **kwargs)

    def __call__(self, parser, namespace, values, option_string=None):
        print(_version_line() + _build_words(sys.stdout))
        parser.exit()


def _build_words(stream) -> str:
    """` (commit <sha>, dirty)` for a person at a terminal running a crapkit
    that knows the commit it was built from and is not a release, and nothing
    for anyone else: a release's line stays `crapkit X.Y.Z`.

    A pipe keeps the two words `crapkit X.Y.Z`: doctor's launcher probe and the
    scripts that check an install read exactly those, and a third word read as
    no version at all. `--version --json` carries the commit for a program."""
    if not _on_a_terminal(stream):
        return ""
    commit, dirty, release, _released = _build_identity()
    if commit is None or release:
        return ""
    return f" (commit {commit}, {'dirty' if dirty else 'clean'})"


# The file setup.py's build writes into the package; a test holds the two names equal.
_BUILD_STAMP = "_build.json"
_NO_BUILD = (None, None, False, None)


def _build_identity() -> tuple[str | None, bool | None, bool, str | None]:
    """The commit this crapkit was built from, whether its checkout held changes,
    whether it is a release, and its UTC release date (None unless a release
    stamp carries one). A source checkout or editable install answers from git
    and is no release; an installed build answers from its build stamp."""
    package = _package_dir()
    top = _checkout_of(package)
    if top is None:
        return _stamped_identity(package)
    from .. import gitio

    try:
        return gitio.head_commit(top), bool(gitio.status_names(top)), False, None
    except GitError:
        return _NO_BUILD


def _stamped_identity(package) -> tuple[str | None, bool | None, bool, str | None]:
    """The commit, dirty flag, release flag and release date setup.py wrote into
    the installed package, or _NO_BUILD when there is no valid stamp. Read
    leniently so non-UTF-8 bytes read as unreadable JSON, not UnicodeDecodeError."""
    import json

    from ..repotext import lenient

    try:
        stamp = json.loads(lenient((package / _BUILD_STAMP).read_bytes()))
    except (OSError, ValueError):
        return _NO_BUILD
    return _stamp_fields(stamp) if isinstance(stamp, dict) else _NO_BUILD


def _released_date(value: object) -> str | None:
    """A YYYY-MM-DD calendar date from a release build stamp, else None."""
    import re
    from datetime import date

    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return None
    try:
        date.fromisoformat(value)
    except ValueError:
        return None
    return value


def _stamp_fields(stamp: dict) -> tuple[str | None, bool | None, bool, str | None]:
    import re

    commit, dirty = stamp.get("commit"), stamp.get("dirty")
    if isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", commit) \
            and isinstance(dirty, bool):
        release = stamp.get("release") is True
        return commit, dirty, release, _released_date(stamp.get("released")) if release else None
    return _NO_BUILD


def _package_dir():
    """The directory this crapkit's package runs from."""
    from pathlib import Path

    return Path(__file__).resolve().parents[1]


def _checkout_of(package):
    """The checkout `package` was built from, when it sits at <checkout>/src/crapkit
    beside the checkout's .git, as it does in a source checkout and an editable
    install; else None.

    A wheel installed into a virtual environment inside some other repository
    has git above it too, but the repository is not the one crapkit was built
    from, and its package directory is not that repository's src/crapkit."""
    top = package.parent.parent
    if package.parent.name == "src" and (top / ".git").exists():
        return top
    return None


def _version_json_asked(argv: list[str] | None) -> bool:
    """`crapkit --version --json`, in either order, with nothing else.

    argparse runs --version the moment it reads it and exits, so a --json after
    it was never read and the pair printed the text line."""
    args = sys.argv[1:] if argv is None else argv
    return set(args) == {"--version", "--json"}


def _print_version_json() -> int:
    """The version, the build's commit, dirty flag and release date (null for a
    build that is not a release), and the per-language and per-reader analysis
    version tables doctor carries."""
    from ..analyze import ANALYSIS_VERSIONS
    from ..coverage_format import READER_VERSIONS
    from ._shared import _print_json

    commit, dirty, _release, released = _build_identity()
    _print_json({"analysis_version": {"languages": dict(ANALYSIS_VERSIONS),
                                      "readers": dict(READER_VERSIONS)},
                 "commit": commit, "dirty": dirty, "released": released,
                 "version": _version_number()})
    return 0


# The fix sentence is merge.UNREAD_ADVICE, spelled out here because the parser
# loads on every command and merge is not worth that import; a test holds the two equal.
_HOOK_PRECOMMIT = (
    "Gate the staged functions of a commit at their scope ceiling, read from the staged blobs: "
    "ccn alone, since a blob carries no coverage. A function over its ceiling with a mark in the "
    "working tree's marks file, whether or not the mark is staged, passes while its ccn sits at "
    "or under that mark, and exits 6 once its ccn passes it, since its CRAP is then past the mark "
    "at any coverage. Exit 6 on a staged function over its ceiling or a staged file no "
    "reader could read. An UNREAD line names such a file "
    "and the reader's reason: change what the reason names so a reader can parse the file, or "
    "list it under [exclude] globs in crapkit.toml to leave it ungated. Outside a commit (git "
    "sets GIT_INDEX_FILE for the hooks a commit runs) with nothing staged, as under `pre-commit "
    "run --all-files`, it judges every tracked file instead. With no crapkit.toml at or above "
    "the working directory, as at the git top of a monorepo, it gates in each crapkit root below "
    "that owns a staged file.")


_STEP_COVERAGE = (
    "This pass is advisory, writes no run and is never a baseline. It snapshots the working "
    "tree as a commit on top of HEAD, lends a pooled worktree at it, and runs the [crapkit.step_coverage] template of each scope a "
    "changed file belongs to there, started as the first lane claiming the scope starts. It "
    "prints one row per function a changed line touches: ccn, cov, CRAP, the changed lines no "
    "test ran (or 'no test loads this file') and the remedy. HEAD, the index, the working tree, "
    "the store and the marks file stay as they were. Exit "
    "0 answered; 1 a scope's runner exited nonzero (its rows still print when it wrote its "
    "artifact); 3 an input refusal; 5 the template exited 0 and wrote no artifact.")
_STEP_FILES = ("a changed file to measure (repo-relative; without --repo, read from the working "
               "directory); none measures every changed file a templated scope owns")
_STEP_DESC = (
    "Advisory: judges only the functions one agent step changed against their scope ceiling "
    "and ratchet marks, and writes nothing. Exit 0 answered (advice, unjudged or silent); "
    "2 a usage error; 3 crapkit.toml could not be read."
)
_STEP_PATH = (
    "file edited in this step (repo-relative or absolute; read from the working directory); "
    "without it, the step judges what changed in the tree"
)


def cmd_help(args) -> int:
    """`crapkit help [TOPIC]`, the habit git, npm and docker all answer to.

    Without it `help` fell into the same invalid-choice branch as a typo: exit 2
    and a brace dump of 25 subcommand names, which never says that `--help` is
    the way to any one of them. It rebuilds the tree rather than capturing it,
    so nothing holds a second parser alive for the invocations that never ask.
    """
    parser = build_parser()
    _help_topic(parser, args.topic).print_help()
    return 0


def _help_topic(parser: argparse.ArgumentParser, topic: str | None):
    """The parser `help` prints from: one subcommand's, or the whole CLI's."""
    if topic is None:
        return parser
    topics = _help_topics(parser)
    if topic not in topics:
        raise ConfigError(f"no subcommand {topic!r}; `{_self()} help` lists them")
    return topics[topic]


def _help_topics(parser: argparse.ArgumentParser) -> dict:
    """Every subcommand the parser defines, by name."""
    groups = [a for a in parser._actions if isinstance(a, argparse._SubParsersAction)]
    return dict(groups[0].choices)


# Every subcommand that reads a repo takes --repo, and none defaults it to the
# working directory: without the flag the root is found by walking up from
# there (ADR 0002), which is `cli._shared._command_root`'s business.
# A path argument is rebased from the working directory only when the root came
# from the walk (ADR 0002); under --repo it is root-relative as before. Each
# spelling named here reaches the scopes as git's path (cli._shared._repo_relative),
# so a user who typed one of them learns it was read as the file they meant.
_WHERE = (" (repo-relative or absolute; ./src/a.py, SRC/a.py where the disk ignores case,"
          " and on Windows src\\a.py, /c/... and /mnt/c/... name src/a.py;"
          " without --repo, read from the working directory)")
# next-item --exclude compares a path fragment with git's path the way a file
# argument is read (repopath.fragment); a function name keeps its case.
_EXCLUDE_HELP = ("skip items whose path or function name contains this (repeatable); a path"
                 " fragment reads as git spells it: ./pkg/legacy, PKG/Legacy where the disk"
                 " ignores case, and pkg\\legacy on Windows all skip pkg/legacy")
# A file a writer flag writes or a flag opens is typed like any path
# (repopath.typed_path): Git Bash and WSL spellings name their drive.
_TYPED = "; on Windows /c/... and /mnt/c/... name the drive"
_SENT_BY_MCP = "; the MCP tools check_config and list_runs send it"
_REPO_FLAG = {"default": None,
              "help": "crapkit root (default: the nearest crapkit.toml at or above cwd); a "
                      "leading ~ is your home directory"}


def _color_kwargs(version: tuple, streams: tuple) -> dict:
    """The `color` keyword for the root parser: off unless both `streams` are
    terminals, from Python 3.14 on.

    3.14's argparse colours help and usage, and FORCE_COLOR turns that on before
    it asks whether stdout is a terminal, so `crapkit help` printed escape codes
    into a pipe that an agent reads as text. It takes that one decision from
    stdout, yet prints usage errors to stderr, so both streams are asked here.
    On a terminal argparse keeps its own decision, NO_COLOR included. Every
    subcommand parser inherits the keyword from the root; before 3.14 there is
    no keyword to pass."""
    if version < (3, 14) or all(_on_a_terminal(stream) for stream in streams):
        return {}
    return {"color": False}


def _on_a_terminal(stream) -> bool:
    """`stream` is a terminal; a missing stream (pythonw hands out None) is not."""
    isatty = getattr(stream, "isatty", None)
    return bool(isatty and isatty())


def build_parser() -> argparse.ArgumentParser:
    """The whole CLI surface, assembled without parsing anything. README's
    Subcommands table is checked against this parser's own subcommand set."""
    parser = argparse.ArgumentParser(
        prog="crapkit", **_color_kwargs(sys.version_info, (sys.stdout, sys.stderr)))
    parser.add_argument("--version", action=_VersionAction, default=argparse.SUPPRESS,
                        help="print the program name and its version; on a terminal, a crapkit "
                             "built from a git checkout, other than a release, adds that commit "
                             "and whether the checkout was dirty. --version --json reports "
                             "analysis_version as the language and reader version tables; "
                             "--version --json prints one object: version, commit, dirty, "
                             "released, analysis_version, schema, status and exit")
    sub = parser.add_subparsers(dest="command", required=True)

    inv = sub.add_parser("inventory", help="build the per-function complexity inventory snapshot")
    inv.add_argument("--repo", **_REPO_FLAG)
    inv.add_argument("--db", default=None,
                     help="snapshot database path (default: <repo>/.crapkit/crap.sqlite)" + _TYPED)
    inv.add_argument("--export", default=None,
                     help="also write a canonical TSV export, relative to the repo or absolute" + _TYPED)
    inv.add_argument("--json", action="store_true", help="print the run summary as JSON")
    inv.set_defaults(func=_Handler("scoring", "cmd_inventory"))

    cov = sub.add_parser("coverage", help="run coverage lanes, join onto a fresh inventory, write a scored run",
                         description="Run coverage lanes, join onto a fresh inventory, write a scored "
                                     "run. Before any lane runs it checks each selected lane's "
                                     "command and exits 3 on one that narrows the run, naming the "
                                     "lane, the token and the fix.")
    cov.add_argument("--repo", **_REPO_FLAG)
    cov.add_argument("--lane", default=None,
                     help="run only this lane, named among every lane (default: every lane "
                          "without role = \"held_out\"); the run is partial and never a "
                          "baseline, so rerun the rest with --reuse-unchanged; a held-out lane "
                          "runs only by name, into a run agents never read")
    cov.add_argument("--reuse-artifacts", action="store_true", help="skip lane commands, parse existing artifacts")
    cov.add_argument("--reuse-unchanged", action="store_true",
                     help="reuse a lane whose stamp proves nothing it reads changed (the same "
                          "clean HEAD, or no change under its declared inputs); rerun the rest")
    cov.add_argument("--export", default=None,
                     help="write scored TSV export, relative to the repo or absolute" + _TYPED)
    cov.add_argument("--sarif", default=None, metavar="PATH",
                     help="write over-target findings as SARIF 2.1.0, relative to the repo or "
                          "absolute" + _TYPED)
    cov.add_argument("--github", action="store_true",
                     help="print findings as GitHub workflow-command annotations")
    cov.add_argument("--json", action="store_true", help="print the run summary as JSON")
    cov.set_defaults(func=_Handler("scoring", "cmd_coverage"))

    nxt = sub.add_parser("next-item", help="the actionable queue as JSON, ranked by crap "
                                           "descending: what a refactor session takes next")
    nxt.add_argument("--repo", **_REPO_FLAG)
    nxt.add_argument("--top", type=int, default=1, help="return the next N items instead of one")
    nxt.add_argument("--exclude", action="append", default=[], help=_EXCLUDE_HELP)
    nxt.add_argument("--scope", action="append", default=[], metavar="NAME",
                     help="restrict to this configured scope (repeatable); exact, not substring")
    nxt.add_argument("--claim", action="store_true",
                     help="hold the items handed out so another session skips them; "
                          "verify releases a claim once the function is at its ceiling, "
                          "and `crapkit claims release PATH NAME` hands one back by hand")
    nxt.set_defaults(func=_Handler("queue", "cmd_next_item"))

    clm = sub.add_parser("claims", help="the claims sessions hold, and the release that hands one back")
    clm.add_argument("action", nargs="?", default="list", choices=("list", "release"),
                     help="list (default): every open claim; release: close one (PATH NAME) "
                          "or, with --all, every one")
    clm.add_argument("target", nargs="*", metavar="ARG",
                     help="release: PATH NAME, taking either the bare identifier or the "
                          "long_name next-item printed, and for a claim taken before "
                          "analysis version 11 on a nested def, the name that version "
                          "gives it; PATH" + _WHERE)
    clm.add_argument("--all", action="store_true", help="release: close every open claim")
    clm.add_argument("--repo", **_REPO_FLAG)
    clm.add_argument("--json", action="store_true", help="machine output")
    clm.set_defaults(func=_Handler("queue", "cmd_claims"))

    runs_p = sub.add_parser("runs", help="run history, and the retention command that trims it")
    runs_p.add_argument("action", nargs="?", default="list", choices=("list", "prune"),
                        help="list (default): id, kind, verdict, commit, lane set, and "
                             "`baseline` on the run verify compares against (verdict=- is "
                             "a run that renders no verdict); prune: delete runs outside "
                             "the keep-set, then VACUUM")
    runs_p.add_argument("--keep", type=int, default=5,
                        help="prune: newest trusted runs to keep (default 5). A floor, not "
                             "a cap - the digest pair, passing verify baselines, runs an "
                             "override names and the newest non-hook run are kept too")
    runs_p.add_argument("--visible-only", action="store_true",
                        help="list: leave out held-out runs, the runs of lanes with "
                             'role = "held_out"' + _SENT_BY_MCP)
    runs_p.add_argument("--repo", **_REPO_FLAG)
    runs_p.add_argument("--json", action="store_true", help="machine output")
    runs_p.set_defaults(func=_Handler("reports", "cmd_runs"))

    ovr = sub.add_parser("overrides", help="the override audit trail")
    ovr.add_argument("--repo", **_REPO_FLAG)
    ovr.add_argument("--json", action="store_true", help="machine output")
    ovr.set_defaults(func=_Handler("reports", "cmd_overrides"))

    expl = sub.add_parser("explain", help="a function's trajectory across runs, plus its ratchet mark")
    expl.add_argument("path", help="source file" + _WHERE)
    expl.add_argument("name", help="function name or fragment")
    expl.add_argument("--repo", **_REPO_FLAG)
    expl.add_argument("--history", action="store_true",
                      help="also list the commits that touched this function (git log -L)")
    expl.add_argument("--tests", action="store_true",
                      help="also list the tests covering this function (coverage.py contexts)")
    expl.add_argument("--json", action="store_true", help="machine output")
    expl.set_defaults(func=_Handler("reports", "cmd_explain"))

    brf = sub.add_parser("brief", help="one function's whole start-editing packet: score, "
                                       "source, the rest of its file, gate rule, lane, mark, "
                                       "dark lines, twins, churn, coupling, commands")
    brf.add_argument("path", nargs="?", help="source file" + _WHERE)
    brf.add_argument("name", nargs="?",
                     help="function name: the bare identifier, the whole long_name "
                          "next-item printed, or the line it starts on")
    brf.add_argument("--repo", **_REPO_FLAG)
    brf.add_argument("--batch", type=int, default=None, metavar="N",
                     help="skip PATH NAME and emit a packet for each of the top N "
                          "queue items, assembled in one process; always JSON")
    brf.add_argument("--json", action="store_true", help="machine output (default: a short summary)")
    brf.set_defaults(func=_Handler("queue", "cmd_brief"))

    rsc = sub.add_parser("rescore", help="fresh complexity for named files overlaid on the newest "
                                         "trusted run's coverage, from any branch, or on a "
                                         "coverage artifact you name")
    rsc.add_argument("files", nargs="+", help="source files to re-analyze" + _WHERE)
    rsc.add_argument("--repo", **_REPO_FLAG)
    rsc.add_argument("--json", action="store_true", help="machine output (default: table)")
    rsc.add_argument("--coverage", metavar="PATH", default=None,
                     help="join the files' functions onto this coverage artifact (read from "
                          "where the files are read), parsed by the lane that measures their "
                          "scope, instead of the latest run's coverage; needs no run in the "
                          "store. A run of part of the suite covers no more than the whole, so "
                          "its CRAP is an upper bound on verify's")
    rsc.add_argument("--gate", action="store_true",
                     help="exit 6 when a function this tree changed since HEAD is over its "
                          "scope ceiling: the pre-commit hook's ccn-only policy (CRAP, as "
                          "verify judges it, under --coverage) on the hook's own selection, "
                          "minus functions at or under their ratchet mark")
    rsc.add_argument("--base", metavar="REF", default=None,
                     help="with --gate, judge functions changed since merge-base(REF, HEAD) "
                          "instead of since HEAD")
    rsc.set_defaults(func=_Handler("scoring", "cmd_rescore"))

    scr = sub.add_parser(
        "score", help="CRAP per function from a coverage file you already have, with no "
                      "crapkit.toml; writes nothing",
        description="Score the git-tracked source under each PATH against an existing coverage "
                    "file, in memory: no crapkit.toml, no lane, no store, nothing written under "
                    "the repo but the --junit report. Prints the functions over the limit, "
                    "worst first, then "
                    "`N functions, M over LIMIT`. The format is sniffed from the file's first "
                    "bytes: an LCOV tracefile (TN: or SF: lines), a coverage.py JSON report "
                    "(meta and files), an Istanbul JSON report (entries that hold "
                    "statementMap), a Cobertura XML report (<coverage> with <sources> or "
                    "<packages>), a JaCoCo XML report (<report> with <sessioninfo> or "
                    "<package>) or a Go coverage profile (a first line that starts mode:). Paths that "
                    "name no tracked file, such as JaCoCo's package paths, are read under the "
                    "directory where they do. Exit 0: the "
                    "report, and no function over --fail-above. Exit 3: an unknown or "
                    "unrecognized format (name it with --format) or a PATH with no tracked "
                    "source. Exit 4: not a git repository. Exit 5: the coverage file measured "
                    "no tracked file under PATH. Exit 6: a function scores above --fail-above.")
    scr.add_argument("paths", nargs="+", metavar="PATH",
                     help="directory or file to score, repo-relative; an untracked source file "
                          "under it is skipped and named")
    scr.add_argument("--repo", default=None,
                     help="repository to score (default: the current directory; score reads "
                          "no crapkit.toml, so it never walks up); a leading ~ is your home "
                          "directory")
    scr.add_argument("--coverage", required=True, metavar="FILE",
                     help="the coverage file, relative to the repo or absolute" + _TYPED)
    scr.add_argument("--format", default=None, metavar="NAME",
                     help="the file's format when the sniff cannot tell, spelled as a lane's "
                          "parser key spells it (default: sniffed); a name crapkit has no reader "
                          "for exits 3 and lists the names it takes")
    scr.add_argument("--fail-above", type=int, default=None, metavar="N",
                     help="list the functions whose CRAP is above N, and exit 6 when there is one "
                          "(default: list those above the default ceiling of 6, exit 0)")
    scr.add_argument("--top", type=int, default=None, metavar="K",
                     help="print only the worst K of them (default: all)")
    scr.add_argument("--junit", default=None, metavar="FILE",
                     help="also write a JUnit XML report, one test case per scored function and "
                          "a failure for each one over the limit, for CI systems that show test "
                          "reports; written whatever the exit, relative to the repo or absolute"
                          + _TYPED)
    scr.set_defaults(func=_Handler("score", "cmd_score"))

    dig = sub.add_parser("digest", help="delta between the last two scored runs; silent when unchanged")
    dig.add_argument("--repo", **_REPO_FLAG)
    dig.add_argument("--alert", action="store_true", help="pipe a non-quiet digest through alert_command")
    dig.set_defaults(func=_Handler("reports", "cmd_digest"))

    trd = sub.add_parser("trend", help="totals per scored run: over-target count, CRAP load, average")
    trd.add_argument("--repo", **_REPO_FLAG)
    trd.add_argument("--json", action="store_true", help="print as JSON")
    trd.set_defaults(func=_Handler("reports", "cmd_trend"))

    rep = sub.add_parser("report", help="one self-contained HTML page: the ranked worklist, "
                                        "the per-scope grades, the trend, and a staleness banner")
    rep.add_argument("--repo", **_REPO_FLAG)
    rep.add_argument("--out", default=".crapkit/report.html", metavar="PATH",
                     help="where to write the page: repo-relative, or an absolute path "
                          "you name (default: .crapkit/report.html); the path is "
                          "printed on stdout" + _TYPED)
    rep.set_defaults(func=_Handler("reports", "cmd_report"))

    tsc = sub.add_parser("test-scoped", help="run the configured isolated test command for the files' scope")
    tsc.add_argument("files", nargs="+", help="test files" + _WHERE)
    tsc.add_argument("--repo", **_REPO_FLAG)
    tsc.set_defaults(func=_Handler("verifying", "cmd_test_scoped"))

    stp = sub.add_parser("step-coverage", help="advisory, writes no run: the functions the "
                         "working tree changed, scored with the coverage their scope's "
                         "[crapkit.step_coverage] template measures", description=_STEP_COVERAGE)
    stp.add_argument("files", nargs="*", metavar="FILE", help=_STEP_FILES)
    stp.add_argument("--repo", **_REPO_FLAG)
    stp.add_argument("--json", action="store_true", help="print the answer as JSON")
    stp.add_argument("--last", action="store_true",
                     help="print the last recorded answer and its delivery state without running any test")
    stp.add_argument("--deadline", type=float, default=None, metavar="SECONDS",
                     help="seconds before a slow measurement is killed and recorded as expired "
                          "(default: largest owning lane timeout_seconds, else 300)")
    stp.set_defaults(func=_Handler("step_coverage", "cmd_step_coverage"))

    step_p = sub.add_parser("step", help="advisory: judge only the functions one agent step "
                            "changed, as text or JSON", description=_STEP_DESC)
    step_p.add_argument("--event", choices=("start", "end", "stop"), default="end",
                        help="step event kind (default end): start opens a session, end judges "
                             "the functions the step changed, stop closes a session")
    step_p.add_argument("--session", default=None, metavar="ID",
                        help="session identifier passed by the host")
    step_p.add_argument("--path", action="extend", nargs="+", default=[], metavar="P",
                        help=_STEP_PATH)
    step_p.add_argument("--repo", **_REPO_FLAG)
    step_p.add_argument("--json", action="store_true", help="print the step result as JSON")
    step_p.set_defaults(func=_Handler("stepping", "cmd_step"))

    ver = sub.add_parser("verify", help="full verdict vs the baseline snapshot: gate, ratchet, new failures",
                         description="Full verdict vs the baseline snapshot: gate, ratchet, new failures. "
                                     "It runs the visible lanes, every lane without role = \"held_out\"; "
                                     "a held-out lane never gates it. Before any lane runs it checks "
                                     "their commands and exits 3 on one that narrows the run, naming "
                                     "the lane, the token and the fix.")
    ver.add_argument("--repo", **_REPO_FLAG)
    # one baseline, named one way: two of these would leave the losing flag
    # silently ignored, and which one lost would be argument order
    picked = ver.add_mutually_exclusive_group()
    picked.add_argument("--baseline", type=int, default=None,
                        help="baseline run id (default: the trusted run `crapkit runs` marks `baseline`)")
    picked.add_argument("--base", default=None, metavar="REF",
                        help="measure the diff from merge-base(REF, HEAD); the baseline run must "
                             "then sit at or behind that fork point")
    picked.add_argument("--baseline-tsv", default=None, metavar="PATH",
                        help="read the baseline from a TSV written by --emit-baseline, not the "
                             "store; relative to the repo or absolute" + _TYPED)
    ver.add_argument("--emit-baseline", default=None, metavar="PATH",
                     help="also write the baseline run as a portable TSV, relative to the repo "
                          "or absolute" + _TYPED)
    ver.add_argument("--reuse-artifacts", action="store_true", help="skip lane commands, parse existing artifacts")
    ver.add_argument("--reuse-unchanged", action="store_true",
                     help="reuse a lane whose stamp proves nothing it reads changed (the same "
                          "clean HEAD, or no change under its declared inputs); rerun the rest")
    ver.add_argument("--override", default=None, metavar="REASON",
                     help="audited exemption for gate violations: alert + ratchet debt + snapshot record")
    ver.add_argument("--no-tighten", action="store_true",
                     help="pass the verdict without rewriting the ratchet; marks stay where they are")
    ver.add_argument("--sarif", default=None, metavar="PATH",
                     help="write gate/ratchet findings as SARIF 2.1.0, relative to the repo or "
                          "absolute" + _TYPED)
    ver.add_argument("--github", action="store_true",
                     help="print findings as GitHub workflow-command annotations")
    ver.add_argument("--json", action="store_true", help="print the verdict as JSON")
    ver.set_defaults(func=_Handler("verifying", "cmd_verify"))

    hook = sub.add_parser("hook-precommit", help="gate staged functions at their scope ceiling; exit 6 when a "
                                "function's ccn passes the ceiling and any ratchet mark it carries, or on a "
                                "staged file no reader could read", description=_HOOK_PRECOMMIT)
    hook.add_argument("--base", metavar="REF",
                      help="compare the index with merge-base(REF, HEAD), for CI checkouts")
    hook.add_argument("--repo", **_REPO_FLAG)
    hook.set_defaults(func=_Handler("verifying", "cmd_hook_precommit"))

    # No --repo: the root comes from the edited file's own path, walked upward to
    # the first crapkit.toml and never past a .git entry. A session root passed in
    # would resolve a worktree edit to the mainline checkout's store.
    chk = sub.add_parser(
        "claude-hook",
        help="advisory ccn check for one PostToolUse edit "
             "read from stdin (Claude Code, Copilot CLI, "
             "Cursor, VS Code); silent unless the edit leaves "
             "a function over its ceiling or a file it could "
             "not judge, or the hook passes a flag this "
             "crapkit does not know",
        description="Advisory check for one PostToolUse edit read from stdin. "
                    "Answers protocols 1 and 2: protocol 2 prints the bounded step packet as "
                    "additionalContext JSON on exit 0 for every harness; protocol 1 keeps "
                    "0.8.1's text (stderr on exit 2 for Claude Code) and goes after one minor "
                    "release. Any other protocol exits 0 silent.",
    )
    chk.add_argument("--protocol", default="1", metavar="N",
                     help="hook payload protocol: 1 or 2 (default 1; protocol 1 goes after one "
                          "minor release; protocol 2 prints additionalContext JSON on exit 0); "
                          "anything else exits 0 silent")
    chk.set_defaults(func=_Handler("claude_hook", "cmd_claude_hook"))

    cdx = sub.add_parser(
        "codex-hook",
        help="advisory step check for one Codex PostToolUse hook payload read from stdin; "
             "registered by the Codex plugin, not run by hand",
        description="Read one Codex PostToolUse hook payload from stdin and print the bounded "
                    "step packet as hookSpecificOutput.additionalContext JSON on exit 0 when "
                    "an apply_patch edit or Bash call leaves a function over its ceiling. "
                    "Registered by the Codex plugin; not run by hand. Other tools and "
                    "malformed payloads exit 0 silent.",
    )
    cdx.set_defaults(func=_Handler("codex_hook", "cmd_codex_hook"))

    wl = sub.add_parser("worklist", help="ranked risk map: every admitted function, "
                                         "finished and no-lane rows included, so it never empties; "
                                         "ends with the command to run next")
    wl.add_argument("--repo", **_REPO_FLAG)
    wl.add_argument("--top", type=int, default=None, help="cap the active list (default: config worklist_top)")
    wl.add_argument("--scope", action="append", default=[], metavar="NAME",
                    help="restrict to this configured scope (repeatable); exact, not substring")
    wl.add_argument("--batches", type=int, default=None, metavar="N",
                    help="split the active list into at most N batches with no shared "
                         "files, co-changing files kept together and summed risk balanced "
                         "across batches: one per agent session")
    wl.add_argument("--json", action="store_true",
                    help="print as JSON: the map alone, without the next-step lines the text ends with")
    wl.set_defaults(func=_Handler("queue", "cmd_worklist"))

    ini = sub.add_parser("init", help="sniff the repo and write a starter crapkit.toml",
                         description="Sniff the repo and write a starter crapkit.toml, or "
                                     "install crapkit's skills and AGENTS.md block with --skills. "
                                     "Exit 0 on success; exit 3 on a config refusal, a read-only "
                                     "skills directory, or a skill file or AGENTS.md block you "
                                     "edited without --overwrite-skills.")
    ini.add_argument("--repo", default=None,
                     help="directory to write crapkit.toml in (default: the current directory; "
                          "init never walks up)")
    ini.add_argument("--scopes", choices=("per-package", "per-language"), default=None,
                     help="per-package writes one scope per top-level source directory, "
                          "per-language one scope per language over them; without the flag, "
                          "a language with more than 12 top-level packages gets one scope and "
                          "the rest one per package. A directory holding a workspace that "
                          "names its own test runner keeps its own scope in every layout")
    ini.add_argument("--skills", nargs="?", const="", default=None, metavar="DIR",
                     help="install the three crapkit skills into DIR (.agents/skills by default), "
                          "write crapkit's block between markers in AGENTS.md when DIR sits inside "
                          "the repo, and record their sha256 in .crapkit-skills.json; on a repo "
                          "with crapkit.toml, leave crapkit.toml and .gitignore as they are; "
                          "exit 0 when written or up to date, exit 3 on a skill file or "
                          "AGENTS.md block you edited or a read-only DIR" + _TYPED)
    ini.add_argument("--overwrite-skills", action="store_true",
                     help="with --skills, overwrite a skill file or AGENTS.md block whose bytes "
                          "differ from both the packaged copy and the recorded sha256")
    ini.set_defaults(func=_Handler("admin", "cmd_init"))

    doc = sub.add_parser("doctor", help="check that crapkit.toml still describes this repo",
                         description="Check that crapkit.toml still describes this repo. It checks "
                                     "every lane's command: a FAIL row for each problem coverage "
                                     "and verify refuse with exit 3, a WARN for a command it cannot "
                                     "read whole.")
    doc.add_argument("--repo", **_REPO_FLAG)
    doc.add_argument("--show-files", action="store_true", help="list every file each scope matched")
    doc.add_argument("--json", action="store_true",
                     help="one machine-readable report instead of lines: versions, store, "
                          "newest run, per-lane artifact stamps, problems, warnings")
    doc.add_argument("--visible-only", action="store_true",
                     help='leave out lanes with role = "held_out" and held-out runs: lint and '
                          "list only the lanes agents read, with no note on a scope only "
                          "held-out lanes measure" + _SENT_BY_MCP)
    doc.add_argument("--tune", action="store_true",
                     help="print suggested [crapkit] parallelism knobs for this machine from "
                          "cpu count and recorded lane durations; writes nothing")
    doc.add_argument("--plugin-root", nargs="?", const="", default=None, metavar="PATH",
                     help="check an installed crapkit plugin, Claude Code's or Codex's, "
                          "against the crapkit on PATH instead of reading a repo: manifest "
                          "version, hook protocol, an install whose files differ from its "
                          "marketplace's copy at one version, and the Claude Code the hooks "
                          "need. One line per disagreement, and each line names the command "
                          "that closes it; exit 0 when they agree, after naming a root it "
                          "found under PATH rather than the root PATH named (with no PATH, "
                          "every root it checks). PATH is the plugin root or "
                          "any directory above it, ~/.claude included (the newest crapkit "
                          "install under it wins); with no PATH, every install Claude Code "
                          "recorded, one per scope and version (a local directory marketplace "
                          "is checked in that directory, where Claude Code loads it), else the "
                          "newest in Claude Code's plugin cache, else the newest in Codex's" + _TYPED)
    doc.set_defaults(func=_Handler("admin", "cmd_doctor"))

    rat = sub.add_parser("ratchet", help="manage the marks file: seed new debt, prune gone code")
    rat.add_argument("action", choices=("seed", "prune", "merge", "move", "report"),
                     help="seed: mark over-target functions from the run verify would compare "
                          "against; "
                          "prune: drop marks whose functions left the codebase "
                          "(a mark whose file git renamed follows it instead, a mark a signature "
                          "edit carried re-keys to its function at its recorded value, and a mark "
                          "no single function carries stays, named with the move --function that "
                          "re-keys it); "
                          "merge: 3-way git merge driver (BASE OURS THEIRS), which a "
                          "clone running crapkit through uvx configures as "
                          "`uvx crapkit ratchet merge %%O %%A %%B`; "
                          "move: re-path marks at their recorded values (OLD NEW), or re-key "
                          "one function's mark (--function PATH OLD NEW); "
                          "report: the burn-down: open marks are the file's rows, committed or "
                          "not, or the rows its history last held when it is missing or blank, "
                          "and ages and repayments come from its git history")
    # default=[] and not just nargs="*": argparse calls a ZERO_OR_MORE positional
    # with no default REQUIRED, so bare `crapkit ratchet` used to answer "the
    # following arguments are required: action, FILE" while report, seed and prune
    # all run with no file at all. cmd_ratchet keeps its own per-action arity check.
    rat.add_argument("files", nargs="*", metavar="FILE", default=[],
                     help="for merge: the three files git passes as %%O %%A %%B; "
                          "for move: OLD NEW" + _WHERE
                          + ", where a trailing '/' on OLD moves a directory")
    # Three values on the flag, not a flag before FILE: argparse before 3.12.7
    # gives a `*` positional nothing once an option precedes it, and refuses the
    # three words keys' carry refusal prints for the user to paste.
    rat.add_argument("--function", nargs=3, default=None, metavar=("PATH", "OLD", "NEW"),
                     help="move only: re-key the mark of function OLD in file PATH to function NEW "
                          "at its recorded value, after an edit to its signature; OLD names a mark "
                          "in PATH by its key name, or a function name with #N for the Nth twin; "
                          "NEW names a function the working tree's PATH holds, by name, handle or "
                          "start line; reads PATH and the marks file only, no run; PATH" + _WHERE)
    rat.add_argument("--baseline", type=int, default=None, metavar="ID",
                     help="seed and prune: read run ID instead of the run verify would pick, "
                          "the audited way past a failed verify; refused for a failed verify, "
                          "a hook, a partial or an inventory run")
    rat.add_argument("--scope", default=None, metavar="NAME",
                     help="seed only: repair one scope's marks and stamp: rewrite the marks the "
                          "config places in scope NAME and NAME's stamp line, and leave every "
                          "other scope's marks and stamp line as they are")
    rat.add_argument("--reason", default=None, metavar="TEXT",
                     help="seed only: why each new-function mark was added; written to "
                          "crapkit-reasons.tsv, and verify and the pull-request comment show it "
                          "(required when seed marks a function the reference commit did not hold)")
    rat.add_argument("--json", action="store_true", help="machine output (report)")
    rat.add_argument("--enforce", action="store_true",
                     help="report: exit 1 on debt policy violations (age, repayment quota)")
    rat.add_argument("--repo", **_REPO_FLAG)
    rat.set_defaults(func=_Handler("ratchet_cmds", "cmd_ratchet"))

    wat = sub.add_parser("watch", help="rescore scoped files whose content changes; lists them "
                                       "again each poll, so a new file counts and a touch does not")
    wat.add_argument("--repo", **_REPO_FLAG)
    wat.add_argument("--interval", type=float, default=2.0, help="poll seconds (default 2)")
    wat.add_argument("--cycles", type=int, default=None,
                     help="stop after N polls (default: poll until ctrl-c)")
    wat.set_defaults(func=_Handler("admin", "cmd_watch"))

    srv = sub.add_parser("mcp", help="stdio MCP server exposing the read-side tools (JSON-RPC, no deps)",
                         description="Serves crapkit's twelve read-side tools over stdio to the agent that "
                                     "starts it. Each agent starts it from its own config file and reads its "
                                     "own key and fields, so a block written for another agent can start nothing "
                                     "and report no error. The block for each agent is in "
                                     "https://github.com/JeanFrancoisGagne/crapkit/blob/main/docs/harnesses.md")
    srv.add_argument("--repo", default=None,
                     help="exact crapkit root, served or refused as named (default: the "
                          "nearest crapkit.toml at or above cwd, else the first workspace folder "
                          "a client that declares roots names, else the folder a GitHub Copilot "
                          "CLI session works in; a cwd inside the client's plugin directory is "
                          "never walked up from); a leading ~ is your home directory, and a "
                          "value holding a ${...} variable the client did not expand is "
                          "ignored, with a warning on stderr")
    srv.set_defaults(func=_Handler("analyses", "cmd_mcp"))

    mut = sub.add_parser("mutate", help="diff-scoped mutation testing: flip operators on changed lines, run the suite per mutant")
    mut.add_argument("--repo", **_REPO_FLAG)
    mut.add_argument("--files", nargs="*", default=None,
                     help="mutate these whole files" + _WHERE + " instead of the working-tree "
                          "diff vs HEAD; files outside the scored corpus are named and skipped")
    mut.add_argument("--max-mutants", type=int, default=100, help="hard cap per run (default 100)")
    mut.add_argument("--drop-pool", action="store_true",
                     help="remove the retained mutation worker checkouts in "
                          ".crapkit/mutate-pool/ and exit")
    mut.add_argument("--json", action="store_true", help="machine output")
    mut.set_defaults(func=_Handler("analyses", "cmd_mutate"))

    dup = sub.add_parser("duplication", help="near-duplicate functions by normalized line shingles")
    dup.add_argument("--repo", **_REPO_FLAG)
    dup.add_argument("--min-lines", type=int, default=8,
                     help="fewest code lines of its own a function needs, blank and comment "
                          "lines left out (default 8)")
    dup.add_argument("--similarity", type=float, default=0.8,
                     help="containment threshold, shared/smaller (default 0.8)")
    dup.add_argument("--top", type=int, default=50, help="cap the pair list (default 50)")
    dup.add_argument("--json", action="store_true", help="machine output")
    dup.set_defaults(func=_Handler("analyses", "cmd_duplication"))

    cpl = sub.add_parser("coupling", help="files that co-change in the churn window: hidden dependencies")
    cpl.add_argument("--repo", **_REPO_FLAG)
    cpl.add_argument("--min-support", type=int, default=5, help="minimum shared commits (default 5)")
    cpl.add_argument("--min-confidence", type=float, default=0.5,
                     help="minimum max-direction co-change ratio (default 0.5)")
    cpl.add_argument("--top", type=int, default=50, help="cap the pair list (default 50)")
    cpl.add_argument("--json", action="store_true", help="machine output")
    cpl.set_defaults(func=_Handler("analyses", "cmd_coupling"))

    clean = sub.add_parser("clean", help="remove abandoned temporary mutation checkouts")
    clean.add_argument("--repo", **_REPO_FLAG)
    clean.add_argument("--dry-run", action="store_true", help="report eligible paths without removing them")
    clean.add_argument("--json", action="store_true", help="machine output")
    clean.set_defaults(func=_Handler("maintenance", "cmd_clean"))

    hlp = sub.add_parser("help", help="print one subcommand's help, or the command list")
    hlp.add_argument("topic", nargs="?", default=None, metavar="TOPIC",
                     help="the subcommand to explain (default: the whole CLI)")
    hlp.set_defaults(func=_Handler("parser", "cmd_help"))
    return parser


def _reconfigure_streams() -> None:
    """Piped streams (git hooks, CI, agents, MCP clients) carry UTF-8 everywhere
    modern; Windows hands pipes the legacy codepage instead, which renders as
    mojibake on the way out and, on the way in, turned `pkg/café.py` in a Claude
    Code payload into a path that does not exist, so the advisory hook and the
    MCP server answered a non-ASCII path with silence. A tty keeps its native
    encoding. Either way errors degrade to '?' — an exotic console must never
    turn an exit code into a traceback. A stream swapped for a StringIO (the
    in-process serve-loop tests) has no reconfigure and is left alone."""
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if not hasattr(stream, "reconfigure"):
            continue
        if stream.isatty():
            stream.reconfigure(errors="replace")
        else:
            stream.reconfigure(encoding="utf-8", errors="replace")


def _unknown_claude_command(argv: list[str] | None) -> bool:
    """A `claude-*` first argument this build does not define.

    Answered before `parse_args` so argparse never gets to print its usage dump.
    Only this namespace is covered: a human's typo on any other subcommand is
    still an argparse error, because a human is there to read it.
    """
    args = sys.argv[1:] if argv is None else argv
    if not args or not args[0].startswith("claude-"):
        return False
    return args[0] not in _CLAUDE_SUBCOMMANDS


def _looks_like_a_path(arg: str) -> bool:
    """Shapes no subcommand name can take. Existence is deliberately not asked:
    `Path(arg).exists()` would let a directory named `inventory` in the cwd
    hijack a real subcommand."""
    return arg in (".", "..") or arg.startswith("~") or "/" in arg or os.sep in arg


def _path_first_arg(argv: list[str] | None) -> str | None:
    """A first argument shaped like a repository path, or None.

    Answered before `parse_args`, like the claude-* guard above it. `crapkit
    ./mini` reads as "score this repo", and argparse answers it with the
    invalid-choice dump of every subcommand name without ever printing the
    word repo, which is where the path goes: a flag on a subcommand.
    """
    args = sys.argv[1:] if argv is None else argv
    if args and _looks_like_a_path(args[0]):
        return args[0]
    return None


def _refuse_path_argument(arg: str) -> int:
    """Same exit code argparse already gave this argv, with the route the dump
    left out. Nothing that used to work changes: every argv reaching here was a
    usage error before. The path goes back into the command as one shell word:
    printed as it came, a space split it and Git Bash ate its backslashes."""
    print(f"crapkit: {quoted_path(arg)} is not a subcommand; the repo is a flag on one, "
          f"e.g. `{_self()} inventory --repo {shell_arg(arg)}` "
          f"(`{_self()} --help` lists the subcommands)", file=sys.stderr)
    return 2


def _claude_command(argv: list[str] | None) -> bool:
    """A `claude-*` subcommand this build defines: argv a program wrote, and a
    program that can be newer than this build."""
    args = sys.argv[1:] if argv is None else argv
    return bool(args) and args[0] in _CLAUDE_SUBCOMMANDS


def _claude_version_skew(command: str, unknown: list[str]) -> int:
    """A claude-* argv holding arguments this build does not define.

    A plugin's hooks.json can pass the hook a flag added after the installed
    CLI was built. argparse answered that with exit 2 and its usage block, and
    PostToolUse hands the model an exit 2's stderr on every edit. Exit 0, as
    for an unknown subcommand, with one line for the person reading the hook
    output. The edit is not judged: what the new flag asks for is unknown here."""
    print(f"crapkit {command}: this crapkit does not know `{' '.join(unknown)}`; the hook "
          "was written for a newer crapkit, so this edit went unchecked. Upgrade crapkit, "
          "then run `crapkit doctor --plugin-root`", file=sys.stderr)
    return 0


def _parse(parser: argparse.ArgumentParser, argv: list[str] | None) -> argparse.Namespace | int:
    """parse_args, except that a claude-* command reads the flags this build
    knows, `--protocol` included, and answers anything left over in one line."""
    if not _claude_command(argv):
        return parser.parse_args(argv)
    args, unknown = parser.parse_known_args(argv)
    return _claude_version_skew(args.command, unknown) if unknown else args


def _arguments(argv: list[str] | None) -> argparse.Namespace | int:
    """The parsed argv, or the exit code of an argv answered before any handler runs."""
    if _unknown_claude_command(argv):
        return 0
    if _version_json_asked(argv):
        return _print_version_json()
    named_path = _path_first_arg(argv)
    if named_path is not None:
        return _refuse_path_argument(named_path)
    return _parse(build_parser(), argv)


# Read through sys.modules: only a command that imported cli._shared can have
# queued JSON, and claude-hook must never import it, since its module scope
# imports the snapshot store.
_PRINTER = f"{__package__}._shared"


def main(argv: list[str] | None = None) -> int:
    """Run one command, then print the JSON object it queued once its exit code
    is known: its payload, or the error object when it raised under --json. A
    command killed any other way prints none. The holder empties on every way
    out, so a second call in one process starts empty."""
    _reconfigure_streams()
    words = sys.argv[1:] if argv is None else argv
    try:
        exit_code, raised = _dispatch(argv)
        if _PRINTER in sys.modules:
            sys.modules[_PRINTER].flush_json(exit_code, raised, words)
        return exit_code
    finally:
        if _PRINTER in sys.modules:
            sys.modules[_PRINTER]._queued.clear()


def _dispatch(argv: list[str] | None) -> tuple[int, bool]:
    """The command's exit code, and whether a CrapkitError carried it."""
    args = _arguments(argv)
    if isinstance(args, int):
        return args, False
    try:
        return args.func(args), False
    except CrapkitError as exc:
        print(f"crapkit: {exc}", file=sys.stderr)
        if getattr(args, "json", False):
            _print_error_object(exc)
        return exc.exit_code, True


def _print_error_object(exc: CrapkitError) -> None:
    """The one object `--json` promised, when the command died before it could
    print its own: a wrapper reads the sentence naming the fix off stdout
    instead of "wrote no run summary". It takes the slot of any payload the
    command queued before it raised. The stderr line and the exit code are
    unchanged. A refusal that names files adds them (`unread_files` for a name
    that is not UTF-8)."""
    from . import _shared

    _shared._queued.clear()
    _shared._print_json({"error": {"kind": exc.kind, "message": str(exc),
                                   **exc.json_fields()}})
