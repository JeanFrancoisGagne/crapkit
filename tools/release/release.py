"""Bump, publish and verify crapkit's version surfaces from one table.

Twenty-two strings in twelve files say which version this is (pyproject, the
package, five README strings, the handbook's Action pin, the Claude Code and
Codex plugin manifests, the registry manifest twice, the npm package, and the
release tag nine Codex marketplace lines pin across README, adoption,
upgrading, the handbook, the onboarding skill and agent-json.md, two of them
inside doctor's quoted no-install line), and
a release then has to reach seven places (git tag, PyPI, npm, GitHub release, plugin,
Pages, the MCP registry, plus Glama's sync). Eight releases re-scripted that
chain by hand and the surfaces drifted once. The table below is the one place
the surfaces are named; `check` refuses a tree whose surfaces disagree, `bump`
rewrites them all or nothing, `plan` prints the chain in the order the
contracts require, `run` executes one stage of it, and `verify` reads every
surface back through its live API rather than a cached page.

The version to release is an argument, never inferred: whether a change is a
patch or a minor is a judgment on visible behaviour, and it belongs to the
person shipping.

Stdlib only. `verify` and publishing stages read remote state. Only explicit
stage commands publish; `plan` and dry runs make no requests or writes.
"""
from __future__ import annotations

import argparse
import base64
import datetime
import hashlib
import importlib.util
import itertools
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import sysconfig
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from pathlib import Path
from contextlib import closing
from typing import Callable, NamedTuple

DASH = chr(0x2014)
NL = chr(10)
PACKAGE = "crapkit"
REPO_SLUG = "JeanFrancoisGagne/crapkit"
GITHUB_REPO = f"github.com/{REPO_SLUG}"
PYPI_UPLOAD_URL = "https://upload.pypi.org/legacy/"
NPM_REGISTRY = "https://registry.npmjs.org/"
RELEASE_DIST = ".crapkit/release-dist"
REGISTRY_SEARCH = "https://registry.modelcontextprotocol.io/v0/servers?search=crapkit"
REGISTRY_META = "io.modelcontextprotocol.registry/official"
REGISTRY_NAME = f"io.github.{REPO_SLUG}"
REGISTRY_REPOSITORY = f"https://github.com/{REPO_SLUG}"
PAGES_LATEST = f"https://api.github.com/repos/{REPO_SLUG}/pages/builds/latest"
GLAMA_SERVER = f"https://glama.ai/mcp/servers/{REPO_SLUG}"
GITHUB_API = "https://api.github.com/"
# The candidate stage runs these through this interpreter (`python -m build`,
# `python -m twine`) before the push, so `check` refuses an interpreter that cannot
# import one.
RELEASE_TOOLING = ("build", "twine")
# Seconds a live read may take. The registry's search answered in 78 and 87
# seconds on a cold cache (2026-09-23), so its reads get their own bound.
READ_TIMEOUT = 20
REGISTRY_READ_TIMEOUT = 120
# Seconds between readbacks of a surface that was just written.
READBACK_PAUSE = 5
# Reads of a just-written surface before it counts as unconfirmed: 55 seconds.
# PyPI outlasted four reads (15 seconds) on both 0.7.3 and 0.7.4.
READBACK_ATTEMPTS = 12
# Stands in a command for the `gh auth token` value. The command echo prints this
# text; only the argv handed to the process carries the token.
GH_TOKEN_ARG = "$(gh auth token)"
# GitHub refuses a release body longer than this many characters. The candidate
# stage makes the draft release after the tag, so `check` refuses a changelog
# section over it before stage 1 bumps anything.
GITHUB_BODY_LIMIT = 125_000
# This repository's py lane runs both unit and E2E suites. A verdict only
# compares failures with a baseline; publication also requires passing tests.
RELEASE_TEST_LANES = frozenset({"py"})


class ReleaseError(Exception):
    """A refusal the operator reads: which surface, which count, which version."""


class Surface(NamedTuple):
    path: str
    pattern: str  # `{v}` stands for the version
    count: int    # exact occurrences expected in the file


SURFACES = (
    Surface("pyproject.toml", 'version = "{v}"', 1),
    Surface("src/crapkit/__init__.py", '__version__ = "{v}"', 1),
    Surface("README.md", "crapkit {v}" + NL, 1),
    Surface("README.md", "rev: v{v}", 1),
    Surface("README.md", REPO_SLUG + "@v{v}", 2),
    Surface("docs/handbook.html", REPO_SLUG + "@v{v}", 1),
    # README's Route 4 CI job installs this release by number.
    Surface("README.md", PACKAGE + "=={v}", 1),
    Surface("plugin/.claude-plugin/plugin.json", '"version": "{v}"', 1),
    Surface("plugin/.codex-plugin/plugin.json", '"version": "{v}"', 1),
    Surface("server.json", '"version": "{v}"', 2),
    # The Codex marketplace lines pin the release tag: Codex reinstalls an
    # unpinned marketplace's plugins from main at every start.
    Surface("README.md", "--ref v{v}", 2),
    Surface("docs/adoption.md", "--ref v{v}", 1),
    Surface("docs/upgrading.md", "--ref v{v}", 1),
    Surface("docs/handbook.html", "--ref v{v}", 2),
    # The onboarding skill and agent-json.md also quote doctor's no-install
    # line, which names the Codex line at this release's tag.
    Surface("plugin/skills/crapkit-onboard/SKILL.md", "--ref v{v}", 2),
    Surface("docs/agent-json.md", "--ref v{v}", 1),
    # The npm package's bin runs the PyPI release of this version through uvx.
    Surface("npm/package.json", '"version": "{v}"', 1),
)

# The deploy suite (.github/workflows/deploy.yml) installs the candidate the way
# users do, through every channel and harness it models. A release waits for a
# green run of its release cadence at the tag commit, keyed on that commit's
# git tree id and the digest of the wheel and sdist it installed; the published cadence
# then repeats the install from the real surfaces once they hold it.
DEPLOY_WORKFLOW = "deploy.yml"
DEPLOY_RELEASE_CADENCE = "release"
DEPLOY_PUBLISHED_CADENCE = "published"

# Stage 2b publishes the npm package through npm trusted publishing: it
# dispatches this workflow at the tag with the candidate's tarball, and npm
# trusts that GitHub-hosted job's OIDC token, so no publish token exists.
NPM_WORKFLOW = "npm-publish.yml"
NPM_WORKFLOW_PATH = f".github/workflows/{NPM_WORKFLOW}"
# Stands in the dispatch's sha256 input for the receipt's npm_artifact digest.
NPM_DIGEST_ARG = "$(the receipt's npm tarball sha256)"
# The dispatch's tarball input: the argv carries the file's base64, the echo this text.
NPM_TARBALL_ARG = re.compile(r"tarball=\$\(base64 (\S+)\)")
# One stage call waits at most this long for the publish run, reading its state
# every NPM_POLL_SECONDS; a rerun keeps waiting on the same run.
NPM_WAIT_SECONDS = 240
NPM_POLL_SECONDS = 15

# Gates a release ships past while they cannot pass, one row per (version, gate)
# with the reason a person ruled on. Stage 2b prints a listed gate's problems as
# advisory and writes them into the release receipt under "advisory"; a gate not
# listed for the version refuses. The local accuracy receipt is never advisory.
ADVISORY_GATES = ("accuracy-remote", "deploy")
ADVISORY = {
    ("0.8.1", "accuracy-remote"): (
        "accuracy.yml's release mode had never run before 0.8.1 and could not pass at its tag: "
        "the ghcr crapkit-accuracy package did not exist (image job 110321883823), the corpus "
        "asset corpus-27bfc7258750 was unpublished, and the retro and mutation rows exit 3 in "
        "every CI cell; ruled advisory on 2026-10-01"),
    ("0.8.1", "deploy"): (
        "deploy.yml's release cadence had never run before 0.8.1: the record's working-tree hash "
        "2d2b705b never matched the runner's fedbb54a, and six cells of run 36848030191 failed "
        "before anyone classified them; ruled advisory on 2026-10-01"),
}

# The contract files stage 2a runs on the tagged tree. Two of them read the
# newest tag (the README rev contracts), which is why the tag comes first.
CONTRACT_FILES = (
    "tests/unit/test_docs_claims_contract.py", "tests/unit/test_version_metadata_cost.py",
    "tests/unit/test_version_surface.py", "tests/unit/test_fresh_user_docs_contract.py",
    "tests/unit/test_cli_docs_contract.py", "tests/unit/test_handle_docs_contract.py",
    "tests/unit/test_skills_contract.py", "tests/unit/test_ci_install_contract.py",
    "tests/unit/test_precommit_contract.py", "tests/unit/test_schema_contract.py",
    "tests/unit/test_json_schema_version.py", "tests/unit/test_action_contract.py",
    "tests/unit/test_demo_docs_contract.py", "tests/unit/test_registry_manifest.py",
    "tests/unit/test_generated_guidance.py", "tests/unit/test_plugin_install_lines.py",
)


class CheckReport(NamedTuple):
    current: str
    problems: list


# --- reading the tree -----------------------------------------------------------

def _read(root: Path, rel: str) -> str:
    return (root / rel).read_text(encoding="utf-8")


def _write(root: Path, rel: str, text: str) -> None:
    (root / rel).write_text(text, encoding="utf-8", newline=NL)


def current_version(root: Path) -> str:
    """The version pyproject declares; the other surfaces are checked against it."""
    match = re.search(r'^version = "([^"]+)"$', _read(root, "pyproject.toml"), re.M)
    if not match:
        raise ReleaseError("pyproject.toml declares no version line")
    return match.group(1)


def _parse(version: str) -> tuple:
    try:
        return tuple(int(part) for part in version.split("."))
    except ValueError as exc:
        raise ReleaseError(f"{version!r} is not a dotted integer version") from exc


def _heading(version: str, tail: str) -> str:
    return f"## {version} {DASH} {tail}"


# --- check -----------------------------------------------------------------------

def _surface_problems(root: Path, current: str) -> list:
    problems = []
    for surface in SURFACES:
        needle = surface.pattern.format(v=current)
        found = _read(root, surface.path).count(needle)
        if found != surface.count:
            problems.append(f"{surface.path}: {needle!r} x{found} (expected {surface.count})")
    return problems


def _changelog_problems(root: Path, new: str) -> list:
    """The unreleased heading once, then a section GitHub takes as a release body.
    The size is read only past the heading: `notes` raises on a missing section."""
    found = _read(root, "CHANGELOG.md").count(_heading(new, "unreleased") + NL)
    if found != 1:
        return [f"CHANGELOG.md: {_heading(new, 'unreleased')!r} x{found} (expected 1)"]
    size = len(notes(root, new))
    if size <= GITHUB_BODY_LIMIT:
        return []
    return [f"CHANGELOG.md: the {new} section is {size} characters; a GitHub release body "
            f"takes at most {GITHUB_BODY_LIMIT}"]


def check(root: Path, new: str, current: str | None = None) -> CheckReport:
    """Every surface at the current version the exact number of times, the
    changelog carrying the new version's unreleased heading, and the new
    version after the current one. Reads only."""
    current = current or current_version(root)
    problems = []
    if _parse(new) <= _parse(current):
        problems.append(f"{new} is not after {current}")
    problems += _surface_problems(root, current)
    problems += _changelog_problems(root, new)
    return CheckReport(current, problems)


# --- preflight -------------------------------------------------------------------

def _module_origin(name: str) -> str | None:
    spec = importlib.util.find_spec(name)
    return spec.origin if spec else None


def _keyring_has(url: str) -> bool:
    """Twine's other credential source. Imported lazily: keyring is not stdlib and
    the rest of this tool must run without it."""
    try:
        import keyring
    except ImportError:
        return False
    try:
        return keyring.get_credential(url, None) is not None
    except keyring.errors.KeyringError:
        return False


def _twine_credential():
    """Twine's own order: the environment first, then keyring for the upload URL."""
    if os.environ.get("TWINE_USERNAME") and os.environ.get("TWINE_PASSWORD"):
        return True
    return _keyring_has(PYPI_UPLOAD_URL)


def _tooling_problems(locate: Callable) -> list[str]:
    missing = ", ".join(name for name in RELEASE_TOOLING if locate(name) is None)
    if not missing:
        return []
    return [f"the release interpreter cannot import {missing}; the candidate stage runs "
            f"`python -m build` and `python -m twine` before the push, so install {missing} "
            "into the environment that runs release.py"]


def _credential_problems(credential: Callable) -> list[str]:
    if credential():
        return []
    return ["no PyPI credential is reachable: twine ignores .pypirc when --repository-url "
            "is passed, so set TWINE_USERNAME and TWINE_PASSWORD, or store the token in keyring"]


def preflight(*, locate: Callable | None = None,
              credential: Callable | None = None) -> list[str]:
    """What must be true before stage 1 builds or pushes anything.

    Every fault of the 0.7.2 release fired after PyPI and the GitHub release were
    already public, because nothing proved the machine first. Both checks here
    take milliseconds. A missing credential costs a published half-release when
    skipped; a missing build or twine stops the candidate stage before the push,
    and check catches it before stage 1."""
    return (_tooling_problems(locate or _module_origin)
            + _credential_problems(credential or _twine_credential))


# --- the deploy preflight ------------------------------------------------------------

DEPLOY_KIT = "tools/deploy/candidate.py"


def gates_deploy(root: Path) -> bool:
    """A tree that carries the deploy kit is released only past its release cadence."""
    return (root / DEPLOY_KIT).is_file()


def deploy_preflight(root: Path, *, which: Callable | None = None,
                     token: Callable | None = None) -> list[str]:
    """check's deploy line: what stage 1 can know before there is a commit to test.

    `check` once demanded a green release-cadence run at the pre-bump HEAD, a
    commit the release never tags, so that run proved nothing about the release.
    The deploy stage now runs the cadence on the tag commit. It dispatches and
    watches the run through gh, and stage 2b reads the run back with gh's token,
    so a gh that is missing or logged out stops the release here, before the bump.
    A bare "gh" that is missing fails on Windows with a WinError that names no
    program, so the line names it."""
    if not gates_deploy(root):
        return []
    problem = _gh_problem(which or shutil.which, token or _gh_token)
    return [f"deploy gate: {problem}"] if problem else []


def _gh_problem(which: Callable, token: Callable) -> str | None:
    if which("gh") is None:
        return (f"gh is not on PATH, so the deploy stage cannot dispatch {DEPLOY_WORKFLOW} or read "
                "its runs; install the GitHub CLI and run gh auth login")
    if not token():
        return (f"gh auth token returned nothing, so the deploy stage cannot dispatch "
                f"{DEPLOY_WORKFLOW} or read its runs; run gh auth login")
    return None


def npm_preflight(root: Path) -> list[str]:
    """check's npm line: the workflow stage 2b dispatches to publish the npm
    package, and the `id-token: write` npm trusted publishing needs from it."""
    path = root / NPM_WORKFLOW_PATH
    if not path.is_file():
        return [f"npm: {NPM_WORKFLOW_PATH} is missing; stage 2b dispatches it to publish the npm package "
                "through npm trusted publishing"]
    if re.search(r"^\s*id-token:\s*write\s*$", path.read_text(encoding="utf-8"), re.M) is None:
        return [f"npm: {NPM_WORKFLOW_PATH} grants no id-token: write; npm trusted publishing takes only the "
                "job's OIDC token, which that permission lets GitHub issue"]
    return []


# --- bump ------------------------------------------------------------------------

def _rewrite_surfaces(root: Path, path: str, old: str, new: str) -> None:
    text = _read(root, path)
    for surface in SURFACES:
        if surface.path == path:
            text = text.replace(surface.pattern.format(v=old), surface.pattern.format(v=new))
    _write(root, path, text)


def bump(root: Path, new: str, *, date: str | None = None, dry_run: bool = False) -> list:
    """Rewrite every surface to `new` and date the changelog heading, or write
    nothing: `check` runs first and a refused tree stays untouched. A dry run
    returns the files it would rewrite and writes none."""
    report = check(root, new)
    if report.problems:
        raise ReleaseError(NL.join(report.problems))
    changed = [*dict.fromkeys(surface.path for surface in SURFACES), "CHANGELOG.md"]
    if not dry_run:
        _stamp(root, report.current, new, date or datetime.date.today().isoformat())
    return changed


def _stamp(root: Path, old: str, new: str, date: str) -> None:
    for path in dict.fromkeys(surface.path for surface in SURFACES):
        _rewrite_surfaces(root, path, old, new)
    changelog = _read(root, "CHANGELOG.md").replace(_heading(new, "unreleased"), _heading(new, date))
    _write(root, "CHANGELOG.md", changelog)


# --- notes -----------------------------------------------------------------------

def notes(root: Path, version: str) -> str:
    """The changelog section for `version`: the lines between its heading and
    the next one. This is the GitHub release body."""
    lines = _read(root, "CHANGELOG.md").splitlines()
    prefix = f"## {version} {DASH} "
    body = []
    inside = False
    for line in lines:
        if line.startswith("## "):
            inside = line.startswith(prefix)
            continue
        if inside:
            body.append(line)
    if not body:
        raise ReleaseError(f"CHANGELOG.md has no section for {version}")
    return NL.join(body).strip() + NL


# --- verify: every surface through its live API ----------------------------------

class Row(NamedTuple):
    surface: str
    expected: str
    observed: str
    ok: bool


_GH_TOKEN: dict = {}


def _read_gh_token() -> str:
    tool = shutil.which("gh")
    if tool is None:
        return ""
    try:
        done = subprocess.run((tool, "auth", "token"), capture_output=True, text=True, timeout=20,
                              env=_child_env())
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def _gh_token() -> str:
    """Read once: a release makes many readbacks and each would spawn `gh`."""
    if "token" not in _GH_TOKEN:
        _GH_TOKEN["token"] = _read_gh_token()
    return _GH_TOKEN["token"]


def _api_request(url: str) -> urllib.request.Request:
    """GitHub's Pages API answers 404, not 403, to an anonymous reader, so an
    unauthenticated readback reported a built site as absent and the stage could
    never confirm the build it had just requested. The publishing commands beside
    it are authenticated `gh`; the reads now carry the same credential. Only
    GitHub gets it: PyPI, the registry and Glama are read anonymously."""
    request = urllib.request.Request(url)
    token = _gh_token() if url.startswith(GITHUB_API) else ""
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    return request


def _read_timeout(url: str) -> int:
    return REGISTRY_READ_TIMEOUT if url.startswith(REGISTRY_SEARCH) else READ_TIMEOUT


def _urlopen(url: str) -> str:
    try:
        with urllib.request.urlopen(_api_request(url), timeout=_read_timeout(url)) as response:
            return response.read().decode("utf-8")
    except (urllib.error.URLError, OSError) as exc:
        raise ReleaseError(f"{url}: {exc}") from exc


def _git_tag(root: Path) -> str:
    return _git(root, "describe", "--tags", "--abbrev=0")


def _first_line(done: subprocess.CompletedProcess) -> str:
    lines = done.stderr.strip().splitlines()
    return lines[0] if lines else f"exit {done.returncode}"


def _gh_release(root: Path, version: str) -> str:
    """The release URL, or "" when gh says the release does not exist. Any other
    failure raises: a logged-out gh exits 4 and knows nothing about the release."""
    try:
        done = subprocess.run(["gh", "release", "view", f"v{version}", "--repo", GITHUB_REPO,
                               "--json", "url", "--jq", ".url"],
                              cwd=root, capture_output=True, text=True, env=_child_env())
    except OSError as exc:
        raise ReleaseError(f"cannot run gh: {exc}") from exc
    if done.returncode and "release not found" not in done.stderr:
        raise ReleaseError(f"gh failed: {_first_line(done)}")
    return done.stdout.strip()


def _github_row(version: str, read: Callable) -> Row:
    """A shell without gh, or a gh that fails for any reason but a missing
    release (logged out, say), cannot say whether the release exists, so the row
    says unconfirmed rather than `none`."""
    try:
        url = read()
    except ReleaseError as exc:
        return Row("GitHub release", f"v{version}", f"unconfirmed ({exc})", False)
    return Row("GitHub release", f"v{version}", url or "none", f"v{version}" in url)


def _row(surface: str, expected: str, observed: str) -> Row:
    return Row(surface, expected, observed, observed == expected)


def _pypi_row(version: str, fetch: Callable) -> Row:
    """The version-specific endpoint: the project-level JSON can serve a
    CDN-stale release list for minutes after an upload."""
    try:
        info = json.loads(fetch(f"https://pypi.org/pypi/{PACKAGE}/{version}/json"))["info"]
        return _row("PyPI", version, info["version"])
    except ReleaseError as exc:
        return Row("PyPI", version, f"unreachable ({exc})", False)
    except (ValueError, KeyError, TypeError) as exc:
        # An HTML error page, or JSON without `info`: PyPI answered, but not with the release.
        return Row("PyPI", version, f"unreachable (not the version JSON: {exc!r})", False)


def _registry_pages(fetch: Callable):
    url, seen = REGISTRY_SEARCH, set()
    for _ in range(100):
        page = json.loads(fetch(url))
        yield page["servers"]
        cursor = page.get("metadata", {}).get("nextCursor")
        if not cursor:
            return
        if cursor in seen:
            raise ReleaseError("Registry repeated a pagination cursor")
        seen.add(cursor)
        url = REGISTRY_SEARCH + "&" + urllib.parse.urlencode({"cursor": cursor})
    raise ReleaseError("Registry pagination did not finish within 100 pages")


def _canonical_latest(entry: dict) -> bool:
    return (entry.get("server", {}).get("name") == REGISTRY_NAME
            and entry.get("_meta", {}).get(REGISTRY_META, {}).get("isLatest") is True)


def _latest_registry_entry(fetch: Callable) -> dict | None:
    """Find one latest canonical server after checking every search page."""
    latest = []
    for servers in _registry_pages(fetch):
        latest.extend(entry["server"] for entry in servers if _canonical_latest(entry))
    if len(latest) > 1:
        raise ReleaseError(f"Registry returned multiple latest entries for {REGISTRY_NAME}")
    return latest[0] if latest else None


def _registry_package_row(server: dict, version: str) -> Row:
    packages = server.get("packages", [])
    expected = {"registryType": "pypi", "identifier": PACKAGE, "version": version}
    matched = any(all(package.get(key) == value for key, value in expected.items()) for package in packages)
    return Row("registry package", f"pypi:{PACKAGE}@{version}", json.dumps(packages, sort_keys=True), matched)


def _registry_rows(version: str, fetch: Callable) -> list:
    try:
        server = _latest_registry_entry(fetch)
        if server is None:
            return [Row("registry", version, f"no latest entry for {REGISTRY_NAME}", False)]
        repo = (server.get("repository") or {}).get("url") or ""
        return [_row("registry", version, server.get("version", "")),
                _row("registry repository", REGISTRY_REPOSITORY, repo), _registry_package_row(server, version)]
    except (ReleaseError, KeyError, TypeError, ValueError, AttributeError) as exc:
        return [Row("registry", version, f"unconfirmed ({exc})", False)]


def _file_rows(root: Path, version: str) -> list:
    plugin = json.loads(_read(root, "plugin/.claude-plugin/plugin.json"))["version"]
    manifest = _read(root, "server.json").count(f'"version": "{version}"')
    readme = [s for s in SURFACES if s.path == "README.md"]
    held = sum(_read(root, "README.md").count(s.pattern.format(v=version)) == s.count for s in readme)
    return [_row("plugin.json", version, plugin),
            _row("server.json", "2 version fields", f"{manifest} version fields"),
            _row("README", f"{len(readme)} of {len(readme)} mentions", f"{held} of {len(readme)} mentions")]


def _tag_commit(root: Path, version: str) -> str:
    """Empty when the tag is not on this machine. `verify` is meant to run from
    anywhere, including a checkout that never cut the release, and a missing tag
    already has its own row; the Pages row says it cannot be checked."""
    try:
        return _git(root, "rev-list", "-n", "1", f"v{version}")
    except ReleaseError:
        return ""


def _answer(override: Callable | None, live: Callable):
    """One verify seam: the caller's answer when a test supplies one, else the
    live read."""
    return override() if override else live()


def _contains(root: Path, ancestor: str, descendant: str) -> bool:
    """Whether the built commit carries the release commit. A commit is its own
    ancestor, so this also answers yes the moment the release itself is live."""
    try:
        _git(root, "merge-base", "--is-ancestor", ancestor, descendant)
    except ReleaseError:
        return False
    return True


def _pages_row(commit: str, fetch: Callable, contains: Callable) -> Row:
    """Pages serves no version string on any page, so the proof that the site is
    this release is that its newest successful build carries the release commit.

    Carries, not equals. The newest build is whatever landed last, and main moves
    on after every release, so an equality check goes red on the next commit and
    stays there. `verify` said nothing about Pages at all before this."""
    if not commit:
        return Row("Pages", "built at or after the release", "unconfirmed (no local tag)", False)
    expected = f"built, carrying {commit[:11]}"
    try:
        build = json.loads(fetch(PAGES_LATEST))
        built = str(build.get("commit") or "")
        observed = f'{build.get("status")} @ {built[:11]}'
    except (ReleaseError, ValueError, TypeError) as exc:
        return Row("Pages", expected, f"unconfirmed ({exc})", False)
    return Row("Pages", expected, observed,
               build.get("status") == "built" and contains(commit, built))


def _glama_row(version: str, fetch: Callable) -> Row:
    """Glama renders the README of the revision it last synced, and the release
    step rewrites the README's action pin to the tag it just cut. So the pin on
    Glama's page is what says whether the sync ran for this release. Its sync is
    the one manual step in the chain, which is exactly why it needs a row."""
    pin = f"{PACKAGE}@v{version}"
    try:
        page = fetch(GLAMA_SERVER)
    except ReleaseError as exc:
        return Row("Glama", pin, f"unconfirmed ({exc})", False)
    return Row("Glama", pin, pin if pin in page else "an earlier revision", pin in page)


def verify(root: Path, version: str, *, fetch: Callable | None = None,
           git_tag: Callable | None = None, gh_release: Callable | None = None,
           tag_commit: Callable | None = None, contains: Callable | None = None) -> list:
    """One row per surface: what the release should say, what the live surface
    says. The fetchers are arguments so a test can answer for the network."""
    fetch = fetch or _urlopen
    tag = _answer(git_tag, lambda: _git_tag(root))
    commit = _answer(tag_commit, lambda: _tag_commit(root, version))
    read_github = (lambda: gh_release(version)) if gh_release else (lambda: _gh_release(root, version))
    rows = [_row("git tag", f"v{version}", tag), _github_row(version, read_github),
            _pypi_row(version, fetch)]
    rows += _registry_rows(version, fetch)
    carries = contains or (lambda ancestor, built: _contains(root, ancestor, built))
    rows += [_pages_row(commit, fetch, carries), _glama_row(version, fetch)]
    rows += _file_rows(root, version)
    return rows


# --- plan: the chain in contract order ---------------------------------------------

class Step(NamedTuple):
    name: str
    stage: str
    commands: tuple
    background: bool = False
    note: str = ""


PY = sys.executable
RATCHET_FILE = "crapkit-ratchet.tsv"
RELEASE_FILES = tuple(sorted({surface.path for surface in SURFACES} | {"CHANGELOG.md", "SECURITY.md"}))


def npm_tarball(version: str) -> str:
    """Where the candidate stage's `npm pack` of npm/ lands: release-dist, beside
    the wheel and sdist, under the name npm gives it."""
    return f"{RELEASE_DIST}/{PACKAGE}-{version}.tgz"


def _upload_prefix(surface: str, version: str) -> tuple:
    return {"pypi": (PY, "-m", "twine", "upload", "--repository-url", PYPI_UPLOAD_URL, "--non-interactive"),
            "github": ("gh", "release", "upload", f"v{version}", "--repo", GITHUB_REPO)}[surface]


def _accuracy_step(version: str) -> Step:
    branch = accuracy_branch(version)
    return Step("accuracy", "accuracy", (
        (PY, "tools/accuracy/run.py", "--tier", "release", "--local", "--receipt", accuracy_receipt(version)),
        ("git", "push", "-q", "origin", f"v{version}^{{commit}}:refs/heads/{branch}"),
        ("gh", "workflow", "run", "accuracy.yml", "--repo", GITHUB_REPO, "--ref", branch,
         "-f", "mode=release", "-f", f"release_key={version}"),
        ("gh", "run", "rerun", ACCURACY_RUN_ARG, "--failed", "--repo", GITHUB_REPO),
        ("gh", "run", "watch", ACCURACY_RUN_ARG, "--repo", GITHUB_REPO, "--exit-status"),
        ("git", "push", "-q", "origin", "--delete", branch)), background=True,
        note="the release tier here (30 min), then accuracy.yml's release mode on the tag "
             "commit through a scratch branch (up to 90 min); a rerun reuses a passing receipt "
             "and a run already passed or running, and after a red one reruns only its failed "
             "cells while every receipt artifact it uploaded outlives that watch. Stage 2b rereads the "
             "run from GitHub and rehashes the pins, corpus and retro ledger; it trusts neither "
             "report")


def _npm_step(version: str) -> Step:
    return Step("npm", "stage2b", (
        ("gh", "workflow", "run", NPM_WORKFLOW, "--repo", GITHUB_REPO, "--ref", f"v{version}",
         "-f", f"version={version}", "-f", f"sha256={NPM_DIGEST_ARG}",
         "-f", f"tarball=$(base64 {npm_tarball(version)})"),),
        note=f"once PyPI serves the version its bin runs, dispatches {NPM_WORKFLOW} at the tag with "
             "the candidate's tarball; that GitHub-hosted job publishes it through npm trusted "
             "publishing, so no publish token exists. The stage finds the run by its name, "
             "`npm publish VERSION SHA256`, waits for it at most 240 s a call and stops on a red "
             "run with its URL; a rerun waits on a run still going and dispatches nothing. The "
             "readback compares the registry's dist.integrity with the local tarball, and a "
             "confirmed publish is never repeated")


# Stands in the draft's `--target` for the tag commit, which only the receipt names.
TARGET_ARG = "$(the tag commit)"


def _candidate_steps(version: str) -> list:
    """Build once, then park the bytes where the gates and stage 2b read them: the
    tag commit on the deploy stage's scratch branch, and a draft release there."""
    tag = (f"v{version}", "--repo", GITHUB_REPO)
    return [
        Step("artifacts", "candidate", ((PY, "-m", "build", "-q", "--outdir", RELEASE_DIST),
                                        (PY, "-m", "twine", "check", f"{RELEASE_DIST}/*")),
             note="build once from the tag commit and record the wheel and sdist digests in the "
                  "receipt; a rerun checks and reuses these bytes"),
        Step("npm pack", "candidate", (("npm", "pack", "./npm", "--pack-destination", RELEASE_DIST, "--json"),),
             note="pack npm/ once into release-dist, check the shasum and integrity npm pack reports against "
                  "the file, and record the tarball's sha256 in the receipt as npm_artifact; stage 2b "
                  "publishes these bytes. The tarball is no asset of the draft"),
        Step("branch", "candidate", (
            ("git", "push", "-q", "origin", f"+v{version}^{{commit}}:refs/heads/{deploy_branch(version)}"),),
             note="the tag commit on the scratch branch, forced onto that one ref; main and the "
                  "tag stay local until stage 2b"),
        Step("draft", "candidate", (
            ("gh", "release", "delete", *tag, "--yes"),
            ("gh", "release", "create", *tag, "--draft", "--target", TARGET_ARG,
             "--title", f"crapkit {version}", "--notes-file", f".crapkit/release-notes-{version}.md"),
            (*_upload_prefix("github", version), f"{RELEASE_DIST}/*")),
             note="a draft release at the tag commit holding both files, whose digests must equal "
                  "the receipt's before it records the draft's id; the deploy stage tests this "
                  "draft and stage 2b publishes it. The delete runs only on an old draft under the "
                  "tag; a published release there refuses"),
    ]


def plan(version: str) -> list:
    """The chain as a list a person reads before running it. Order is what the
    contracts require: the tag before the contract files (two of them read the
    newest tag), the build once on the tag commit before every gate judges it,
    the accuracy and deploy stages on the tag commit before stage 2b publishes
    it, PyPI before the registry (the registry validates the README PyPI
    serves). main and the tag leave the machine only in stage 2b. Stage 1
    measures nothing: seed and prune run after the verify, against its run."""
    _parse(version)
    tool = (PY, "tools/release/release.py")
    contracts = (PY, "-m", "pytest", "-q", "-n", "0", "-p", "no:randomly", *CONTRACT_FILES)
    return [
        Step("stage1", "stage1", (
            (*tool, "check", version), (*tool, "bump", version),
            (PY, "-m", "pip", "install", "-e", ".", "--no-deps", "-q"),
            (PY, "tools/docs/generate.py"),
            (PY, "-m", "pytest", "-q", "-n", "0", "-p", "no:randomly", "tests/unit/test_version_surface.py"),
            ("git", "add", "--", *RELEASE_FILES), ("git", "commit", "-q", "-m", f"Release {version}")),
            note="guard: clean main includes origin/main; publication waits for the tagged full verify"),
        Step("tag", "stage2a", (("git", "tag", f"v{version}"),)),
        Step("contracts", "stage2a", (contracts,), note=f"red: git tag -d v{version} and stop"),
        *_candidate_steps(version),
        Step("verify", "verify", ((PY, "-m", "crapkit", "verify"),), background=True,
             note="run it via `release.py run verify VERSION`: the bare `crapkit verify` stamps no"
                  " watermark and publication then refuses its evidence; a foreground call dies at 600 s"),
        Step("ratchet", "verify", ((PY, "-m", "crapkit", "ratchet", "seed"),
                                   (PY, "-m", "crapkit", "ratchet", "prune")),
             note=f"after a passing verify, against its run: a change verify, seed and prune make "
                  f"to {RATCHET_FILE} stops the release; the committed file goes back and the "
                  "computed one is saved under .crapkit/"),
        _accuracy_step(version),
        _deploy_step(version),
        Step("push", "stage2b", (("git", "push", "-q", "origin", "main", f"v{version}"),),
             note="reads the candidate's draft by its id first: an asset that changed since the "
                  "candidate stage stops the push. Stage 2b builds nothing"),
        Step("pypi", "stage2b", ((*_upload_prefix("pypi", version), f"{RELEASE_DIST}/*"),)),
        _npm_step(version),
        Step("github release", "stage2b", (
            ("gh", "release", "edit", f"v{version}", "--repo", GITHUB_REPO, "--draft=false"),),
            note="publishes the candidate's draft, whose notes are the changelog section and whose "
                 "files the gates judged"),
        Step("branch delete", "stage2b", (
            ("git", "push", "-q", "origin", "--delete", f"refs/heads/{deploy_branch(version)}"),),
            note="the draft named the scratch branch's commit until the tag reached origin; a "
                 "branch already gone is done"),
        Step("plugin", "stage2b", (("claude", "plugin", "update", "crapkit@crapkit"),)),
        Step("pages", "stage2b", (("gh", "api", "--hostname", "github.com", "-X", "POST",
                                  f"repos/{REPO_SLUG}/pages/builds", "--jq", ".status"),)),
        Step("registry", "registry", (("mcp-publisher", "login", "github", "--token", GH_TOKEN_ARG),
                                      ("mcp-publisher", "publish")),
             note="logs in with the gh token, so no device flow; the registry session lasts "
                  "minutes, which is why login and publish run back to back"),
        Step("glama", "glama", (),
             note="Sync Server on the Repository admin tab; the sync builds and publishes the "
                  "release with the GitHub notes on its own"),
        Step("surfaces", "surfaces", ((*tool, "verify", version),)),
        Step("published", "surfaces", (("gh", "workflow", "run", DEPLOY_WORKFLOW, "--repo", GITHUB_REPO,
                                        "--ref", f"v{version}", "-f", f"cadence={DEPLOY_PUBLISHED_CADENCE}",
                                        "-f", f"ref=v{version}", "-f", f"files={PUBLISHED_FILES_ARG}"),),
             note=f"the deploy suite installs v{version} from PyPI, the tag, pre-commit and the MCP "
                  "registry the way a user does; a red run there fails the release. One run per key "
                  "(the version, its PyPI files, the commit origin's tag names): a green or running "
                  "one under the key means no dispatch"),
    ]


# --- run one stage -------------------------------------------------------------------

def _git(root: Path, *arguments: str) -> str:
    done = subprocess.run(["git", *arguments], cwd=root, capture_output=True, text=True, env=_child_env())
    if done.returncode:
        raise ReleaseError(done.stderr.strip() or f"git {' '.join(arguments)} failed")
    return done.stdout.strip()


def _status_records(root: Path) -> list[str]:
    output = _git(root, "status", "--porcelain=v2", "--branch", "--untracked-files=all", "-z")
    return [record for record in output.split("\0") if record]


def _repo_state(root: Path) -> tuple[dict, int]:
    """Branch headers and the count of changed paths, from one git status. Every
    stage and every publish action checks this, and it used to cost three git
    processes: branch, status and rev-parse.

    Headers are the leading run only. Porcelain v2 prints every header before any
    entry, and a rename entry carries its original path as a field of its own,
    which can start with "# " too."""
    records = _status_records(root)
    headers = list(itertools.takewhile(lambda record: record.startswith("# "), records))
    return dict(header[2:].split(" ", 1) for header in headers), len(records) - len(headers)


def _clean_main(root: Path) -> str:
    headers, changed = _repo_state(root)
    if headers.get("branch.head") != "main":
        raise ReleaseError("release requires the main branch")
    if headers.get("branch.oid") == "(initial)":
        raise ReleaseError("release requires a commit on main")
    if changed:
        raise ReleaseError("release requires a clean tree, including untracked files")
    return headers["branch.oid"]


def _guard_bump(root: Path, version: str) -> dict:
    head = _clean_main(root)
    remote = _git(root, "ls-remote", "--exit-code", "origin", "refs/heads/main")
    included = subprocess.run(["git", "merge-base", "--is-ancestor", remote.split()[0], head],
                              cwd=root, capture_output=True, env=_child_env())
    if included.returncode:
        raise ReleaseError("local main must include current origin/main before release preparation")
    report = check(root, version)
    if report.problems:
        raise ReleaseError(NL.join(report.problems))
    return {"head": head}


def _release_tree(root: Path, version: str) -> str:
    head = _clean_main(root)
    problems = _surface_problems(root, version)
    if problems:
        raise ReleaseError(NL.join(problems))
    return head


def _guard_contracts(root: Path, version: str) -> dict:
    head = _release_tree(root, version)
    if _git(root, "tag", "--list", f"v{version}"):
        raise ReleaseError(f"v{version} already exists; this stage does not own that tag")
    return {"head": head, "version": version}


def _receipt_path(root: Path) -> Path:
    return root / ".crapkit" / "release-receipt.json"


def _guard_receipt(root: Path, version: str) -> dict:
    head = _release_tree(root, version)
    if _git(root, "rev-parse", f"refs/tags/v{version}^{{commit}}") != head:
        raise ReleaseError(f"v{version} does not point to HEAD")
    try:
        receipt = json.loads(_receipt_path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ReleaseError("run stage2a and verify before publishing; no readable release receipt") from exc
    if not isinstance(receipt, dict):
        raise ReleaseError("release receipt must be an object")
    if (receipt.get("head"), receipt.get("version"), receipt.get("contracts_sha256")) != (
            head, version, _contracts_digest()):
        raise ReleaseError("release receipt belongs to another HEAD or version")
    return receipt


def _contracts_digest() -> str:
    return hashlib.sha256(NL.join(CONTRACT_FILES).encode("utf-8")).hexdigest()


def _ledger_rows(root: Path) -> list:
    path = root / ".crapkit" / "crap.sqlite"
    if not path.is_file():
        return []
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute(
                "SELECT id,commit_sha,kind,verdict_ok,findings,lanes FROM runs ORDER BY id")]
    except sqlite3.Error as exc:
        raise ReleaseError(f"cannot read the verification ledger: {exc}") from exc


def _last_run(root: Path) -> int:
    rows = _ledger_rows(root)
    return rows[-1]["id"] if rows else 0


def _latest_verification(root: Path) -> dict:
    rows = [row for row in _ledger_rows(root) if row["kind"].startswith("verify")]
    return rows[-1] if rows else {}


def _passing_run(root: Path, head: str, after: int) -> int:
    row = _latest_verification(root)
    expected = (head, "verify", 1, 0)
    observed = tuple(row.get(key) for key in ("commit_sha", "kind", "verdict_ok", "findings"))
    if observed != expected or row.get("id", 0) <= after:
        raise ReleaseError("a new passing full verify at this HEAD is required in the runs ledger")
    _passing_test_evidence(row["lanes"])
    return row["id"]


def _passing_test_evidence(stored) -> None:
    lanes = _test_lanes(stored)
    if not isinstance(lanes, dict) or set(lanes) != RELEASE_TEST_LANES:
        raise ReleaseError("passing test evidence is required for every release test lane")
    if not all(_passing_lane(lane) for lane in lanes.values()):
        raise ReleaseError("passing test evidence requires successful tests, counts and artifact digests")


def _test_lanes(stored):
    try:
        raw = zlib.decompress(stored).decode("utf-8") if isinstance(stored, bytes) else stored
        return json.loads(raw)
    except (TypeError, ValueError, zlib.error) as exc:
        raise ReleaseError("passing test evidence is unreadable in the verification ledger") from exc


def _passing_lane(lane) -> bool:
    return isinstance(lane, dict) and _passing_results(lane) and _test_artifact_digests(lane)


def _passing_results(lane: dict) -> bool:
    """Exit 0, an empty failure list and counts, read by crapkit's one reader of
    a lane's results: the crapkit that wrote the verify run this guard reads."""
    from crapkit.lane_results import read_results

    results, code = read_results(lane), lane.get("exit_code")
    return (type(code) is int and code == 0 and results.failures == frozenset()
            and _passing_test_counts(results))


def _passing_test_counts(results) -> bool:
    """At least one test ran and not every test was skipped; either count
    missing is no evidence."""
    return None not in (results.tests, results.skipped) and results.skipped < results.tests


def _test_artifact_digests(lane: dict) -> bool:
    digests = [lane.get(key) for key in ("artifact_sha256", "results_artifact_sha256")]
    return all(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value)
               for value in digests)


def _canonical_origin(root: Path) -> None:
    pattern = r"(?:https://github\.com/|ssh://git@github\.com/|git@github\.com:)" + re.escape(REPO_SLUG) + r"(?:\.git)?/?"
    for mode in ((), ("--push",)):
        urls = _git(root, "remote", "get-url", *mode, "--all", "origin").splitlines()
        if len(urls) != 1 or re.fullmatch(pattern, urls[0], re.I) is None:
            raise ReleaseError(f"origin fetch and push must each resolve to one HTTPS or SSH URL for {GITHUB_REPO}")


def _guard_verified(root: Path, version: str) -> dict:
    receipt = _guard_receipt(root, version)
    after = receipt.get("verify_after")
    if type(after) is not int or after < 0:
        raise ReleaseError("run the verify stage before publishing this release")
    latest = _passing_run(root, receipt["head"], after)
    if receipt.get("verify_run") != latest:
        raise ReleaseError("run the verify stage before publishing this release")
    _canonical_origin(root)
    return receipt


def _guard_publish(root: Path, version: str) -> dict:
    """One record per required check: the verify run, then the
    accuracy and deploy gates, each at the tag commit. A gate ADVISORY
    lists for this version is reported, not refused."""
    receipt = _guard_verified(root, version)
    advisory = frozenset(gate for listed, gate in ADVISORY if listed == version and gate in ADVISORY_GATES)
    noted = _gate_outcomes((lambda: accuracy_gate(root, version, receipt["head"], advisory),
                            lambda: deploy_gate(root, version, receipt, advisory)))
    _note_advisory(root, version, receipt, noted)
    return receipt


def _gate_outcomes(gates: tuple) -> dict:
    """Ask every gate; refuse with all their refusals at once, else return the
    advisory problems they reported, by gate name."""
    refusals, noted = [], {}
    for gate in gates:
        try:
            noted.update(gate() or {})
        except ReleaseError as exc:
            refusals.append(str(exc))
    if refusals:
        raise ReleaseError(NL.join(refusals))
    return noted


def _refused(found: dict, advisory: frozenset) -> list:
    return [line for gate in found if gate not in advisory for line in found[gate]]


def _ruled(found: dict, advisory: frozenset) -> dict | None:
    """Refuse on every problem of a gate `advisory` does not name. The problems
    of the gates it names come back by gate name; None when there are none."""
    refused = _refused(found, advisory)
    if refused:
        raise ReleaseError(NL.join(refused))
    noted = {gate: lines for gate, lines in found.items() if lines}
    return noted or None


def _note_advisory(root: Path, version: str, receipt: dict, found: dict) -> None:
    """Print each advisory gate's problems and keep them in the release receipt."""
    noted = {gate: {"reason": ADVISORY[(version, gate)], "problems": lines} for gate, lines in found.items()}
    for gate, entry in noted.items():
        print(NL.join(f"advisory ({gate}): {line}" for line in entry["problems"]))
    if receipt.get("advisory", {}) != noted:
        receipt["advisory"] = noted
        _write_receipt(root, receipt)


def _preflight(stage: str, root: Path, version: str) -> dict:
    guards = {"stage1": _guard_bump, "stage2a": _guard_contracts, "candidate": _guard_receipt,
              "verify": _guard_receipt, "accuracy": _guard_verified, "deploy": _guard_verified,
              "stage2b": _guard_publish, "registry": _guard_publish}
    return guards[stage](root, version) if stage in guards else {}


# --- the accuracy gate -----------------------------------------------------------------
#
# The accuracy stage runs the release tier here and accuracy.yml's release mode
# on GitHub, both on the tag commit. Stage 2b then believes neither report: it
# reads the run from GitHub itself and hashes the files the receipt vouches for.

ACCURACY_TIER = "tools/accuracy/run.py"
ACCURACY_WORKFLOW = "accuracy.yml"
# The oracle pins, the corpus the goldens come from, and the retro ledger. The
# receipt records their sha256; stage 2b recomputes each from the tree.
ACCURACY_DIGESTS = ("tools/accuracy/pins.toml", "tests/accuracy/corpus_goldens/corpus.toml",
                    "tests/accuracy/suite_strength/retro/ledger.tsv")
ACCURACY_OUTCOMES = frozenset({"pass", "empty"})  # empty: the row has no test in this tier
ACCURACY_WATCH_SECONDS = 90 * 60
ACCURACY_RUN_ARG = "$(the dispatched accuracy run)"


class Watched(NamedTuple):
    """A workflow a release stage runs at the tag commit and watches to its end."""
    workflow: str
    stage: str      # the stage a rerun names
    seconds: int    # how long the watch waits


ACCURACY_WATCH = Watched(ACCURACY_WORKFLOW, "accuracy", ACCURACY_WATCH_SECONDS)


def accuracy_receipt(version: str) -> str:
    return f".crapkit/release-accuracy-{version}.json"


def accuracy_title(version: str) -> str:
    """accuracy.yml's run-name for a release dispatch: `accuracy <mode> <release_key>`."""
    return f"accuracy release {version}"


def accuracy_branch(version: str) -> str:
    """The scratch branch that carries the tag commit to GitHub before stage 2b pushes
    the tag: a dispatched run needs its commit on the remote."""
    return f"accuracy-release/{version}"


def _rerun(version: str, stage: str = "accuracy") -> str:
    return f"rerun `python tools/release/release.py run {stage} {version}`"


def gates_accuracy(root: Path) -> bool:
    """A tree that carries the accuracy suite is released only past it."""
    return (root / ACCURACY_TIER).is_file()


def _read_accuracy_receipt(root: Path, version: str) -> dict:
    try:
        saved = json.loads((root / accuracy_receipt(version)).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ReleaseError(f"no readable release accuracy receipt at {accuracy_receipt(version)}; "
                           f"{_rerun(version)}") from exc
    if not isinstance(saved, dict):
        raise ReleaseError(f"{accuracy_receipt(version)} must be a JSON object; {_rerun(version)}")
    return saved


def _head_problems(saved: dict, head: str, version: str) -> list:
    made = str(saved.get("head"))
    if made == head:
        return []
    return [f"the release accuracy receipt was made at {made[:12]} and the release is at "
            f"{head[:12]}; {_rerun(version)}"]


# How the stage's own command selects the release tier: every row, the local ones
# included. A receipt made without --local holds no retro or mutation row on the
# releasing machine, and a shard or an --os-sensitive run holds fewer rows still.
ACCURACY_SELECTION = {"shard": None, "local": True, "os_sensitive": False}


def _tier_problems(saved: dict, version: str) -> list:
    return _outcome_problems(saved, version) + _selection_problems(saved, version)


def _outcome_problems(saved: dict, version: str) -> list:
    tier = saved.get("tier")
    if tier == "release" and saved.get("outcome") == "pass":
        return []
    return [f"the release accuracy receipt records the {tier} tier with outcome "
            f"{saved.get('outcome')}, not a passing release tier; {_rerun(version)}"]


def _selection_problems(saved: dict, version: str) -> list:
    made = {field: saved.get(field) for field in ACCURACY_SELECTION}
    if all(made[field] is wanted for field, wanted in ACCURACY_SELECTION.items()):
        return []
    return [f"the release accuracy receipt was selected with {json.dumps(made, sort_keys=True)}, "
            f"not the release tier's own selection {json.dumps(ACCURACY_SELECTION, sort_keys=True)}; "
            f"{_rerun(version)}"]


def _row_line(row, version: str) -> str | None:
    fields = row if isinstance(row, dict) else {"key": row, "outcome": "unreadable"}
    if fields.get("outcome") in ACCURACY_OUTCOMES:
        return None
    return (f"release accuracy row `{fields.get('key')}: {fields.get('name')}` "
            f"{fields.get('outcome')}: fix what it names, then {_rerun(version)}")


def _rows(saved: dict) -> list:
    rows = saved.get("checks")
    return rows if isinstance(rows, list) else []


def _row_problems(saved: dict, version: str) -> list:
    rows = _rows(saved)
    lines = [_row_line(row, version) for row in rows]
    if not rows:
        return [f"the release accuracy receipt records no check; {_rerun(version)}"]
    return [line for line in lines if line]


def _file_sha256(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def _digest_problems(root: Path, saved: dict, version: str) -> list:
    """Each vouched-for file hashed from the tree, never taken from the receipt."""
    recorded = saved.get("digests") if isinstance(saved.get("digests"), dict) else {}
    problems = []
    for name in ACCURACY_DIGESTS:
        found, claimed = _file_sha256(root / name), recorded.get(name)
        if found != claimed:
            problems.append(f"{name} hashes to {str(found)[:12]} here and the release accuracy "
                            f"receipt says {str(claimed)[:12]}; {_rerun(version)}")
    return problems


def receipt_problems(root: Path, saved: dict, head: str, version: str) -> list:
    """Every reason the local release-tier receipt cannot vouch for this release."""
    return (_head_problems(saved, head, version) + _tier_problems(saved, version)
            + _row_problems(saved, version) + _digest_problems(root, saved, version))


def _accuracy_runs(head: str) -> list:
    """accuracy.yml's dispatched runs at `head`, as GitHub reports them."""
    url = (f"{GITHUB_API}repos/{REPO_SLUG}/actions/workflows/{ACCURACY_WORKFLOW}/runs"
           f"?head_sha={head}&event=workflow_dispatch&per_page=100")
    runs = _remote_json(url).get("workflow_runs")
    if not isinstance(runs, list):
        raise ReleaseError(f"cannot read accuracy.yml runs at {head[:12]}: no workflow_runs list")
    return [run for run in runs if isinstance(run, dict)]


def release_runs(runs: list, version: str, head: str) -> list:
    """The release-mode runs for `version` at `head`: the run-name carries mode and version."""
    return [run for run in runs
            if (run.get("display_title"), run.get("head_sha")) == (accuracy_title(version), head)]


def passing_run(runs: list, version: str, head: str) -> dict | None:
    done = ("completed", "success")
    return next((run for run in release_runs(runs, version, head)
                 if (run.get("status"), run.get("conclusion")) == done), None)


def _remote_problems(version: str, head: str) -> list:
    if passing_run(_accuracy_runs(head), version, head):
        return []
    return [f"GitHub holds no successful accuracy.yml run named `{accuracy_title(version)}` at "
            f"{head[:12]}; {_rerun(version)}"]


def accuracy_gate(root: Path, version: str, head: str, advisory: frozenset = frozenset()) -> dict | None:
    """The accuracy refusal of the accuracy stage and of stage 2b: the local receipt
    must be this tree's passing release tier, and GitHub must hold a successful
    release-mode run at the tag commit. A gate `advisory` names (stage 2b passes
    the ADVISORY rows for the version; the local receipt is never one) does not
    refuse: its problems come back by gate name. None when nothing is wrong."""
    if not gates_accuracy(root):
        return None
    saved = _read_accuracy_receipt(root, version)
    return _ruled({"accuracy-local": receipt_problems(root, saved, head, version),
                   "accuracy-remote": _remote_problems(version, head)}, advisory)


# --- the accuracy stage: the local tier, then the remote run -------------------------------

# The release tier's retro row replays the bundle rows, whose commits live only in
# the pre-2026-08-24 history bundle; retro.py reads it from CRAPKIT_RETRO_BUNDLE
# and exits 3 without it. The stage sets that variable for the tier from the
# environment, else from the path BUNDLE_FILE names (`~` is the home directory).
BUNDLE_ENV = "CRAPKIT_RETRO_BUNDLE"
BUNDLE_FILE = "tools/release/retro-bundle.path"
BUNDLE_WHY = ("The release tier's retro row replays the bundle rows, whose commits live only in "
              "that bundle;")


def _names_something(line: str) -> bool:
    return bool(line) and not line.startswith("#")


def _named_lines(path: Path) -> list[str]:
    """The lines of `path` that are neither blank nor a # comment; none when it is absent."""
    if not path.is_file():
        return []
    lines = (line.strip() for line in path.read_text(encoding="utf-8").splitlines())
    return list(filter(_names_something, lines))


def _bundle_setting(root: Path) -> tuple[str, str]:
    """(where the bundle path came from, the path), or ("", "") when nothing names one."""
    if os.environ.get(BUNDLE_ENV):
        return BUNDLE_ENV, os.environ[BUNDLE_ENV]
    named = _named_lines(root / BUNDLE_FILE)
    return (BUNDLE_FILE, named[0]) if named else ("", "")


def retro_bundle(root: Path, version: str) -> Path:
    """The history bundle the local tier's retro row replays from, or a refusal
    that says where to name it."""
    source, named = _bundle_setting(root)
    if not named:
        raise ReleaseError(f"the accuracy stage needs the retro history bundle: set {BUNDLE_ENV}, or "
                           f"name it in {BUNDLE_FILE}. {BUNDLE_WHY} then {_rerun(version)}")
    bundle = Path(named).expanduser()
    if not bundle.is_file():
        raise ReleaseError(f"the accuracy stage needs the retro history bundle: {source} names "
                           f"{bundle}, which is not a file. {BUNDLE_WHY} put it there, then "
                           f"{_rerun(version)}")
    return bundle


NEEDS_BUNDLE = ("tools/accuracy/retro.py", "needs-bundle")


def bundle_rows(root: Path, version: str) -> list[str]:
    """The ids of the stale bundle rows the tier's retro row could judge only from
    the history bundle, by retro.py's own rule at the release tier's env key. The
    bundle the environment names is left out: the question is whether one is needed."""
    env = {**_child_env(), "CRAPKIT_ACCURACY_TIER": "release"}
    env.pop(BUNDLE_ENV, None)
    done = subprocess.run((PY, *NEEDS_BUNDLE), cwd=root, env=env, capture_output=True)
    said = done.stdout.decode(errors="replace").splitlines()
    if done.returncode != 0:
        raise ReleaseError(f"`retro.py needs-bundle` exited {done.returncode}: "
                           f"{done.stderr.decode(errors='replace').strip()}; {_rerun(version)}")
    return [line.partition("\t")[0] for line in said if line.strip()]


# --- the retro ledger preflight ----------------------------------------------------------

# The accuracy release run's oracles leg (suite-strength, 3.12) runs `retro.py
# release`, which replays every stale ledger row inside the leg's 115-minute bound
# (accuracy.yml). The accuracy release run of 2026-10-05 replayed 173 rows in 1619 s,
# about 9.4 s a row, from cold worktrees and venvs; the leg's setup and other checks
# took about 5 min. (115 - 5) * 60 / 9.4 is about 702 rows. Half of that leaves room
# for a slow runner.
RETRO_STALE_BUDGET = 351
RETRO_BOUND_MINUTES = 115
RETRO_TOOL = "tools/accuracy/retro.py"
RETRO_LEDGER = "tests/accuracy/suite_strength/retro/ledger.tsv"
RETRO_RECORD = (
    "record the ledger at this head: dispatch `gh workflow run accuracy.yml -f mode=nightly "
    "-f ref=SHA -f retro_seconds=10800`, download its retro-verdicts-linux and "
    "retro-verdicts-windows artifacts and run `CRAPKIT_RETRO_VERDICTS=DIR python "
    "tools/accuracy/retro.py adopt --env-key KEY` for each (KEY is the folder under DIR), "
    "replay the bundle rows with `CRAPKIT_RETRO_BUNDLE=BUNDLE python tools/accuracy/retro.py "
    f"run ID... --record`, and commit {RETRO_LEDGER} before stage 1")


def stale_rows(root: Path) -> int:
    """How many rows `retro.py stale` lists, asked in a child process as bundle_rows
    asks `needs-bundle`. A retro.py that cannot answer raises: an unknown count is
    no pass."""
    done = subprocess.run((PY, RETRO_TOOL, "stale"), cwd=root, env=_child_env(), capture_output=True)
    if done.returncode != 0:
        raise ReleaseError(f"`retro.py stale` exited {done.returncode}: "
                           f"{done.stderr.decode(errors='replace').strip()}")
    return sum(1 for line in done.stdout.decode(errors="replace").splitlines() if line.strip())


def _retro_problem(count: int) -> list[str]:
    if count <= RETRO_STALE_BUDGET:
        return []
    return [f"retro ledger: `retro.py stale` lists {count} rows, more than RETRO_STALE_BUDGET "
            f"{RETRO_STALE_BUDGET}; the release's oracles leg (suite-strength, 3.12) replays each "
            f"one, about 9.4 s a row, inside its {RETRO_BOUND_MINUTES}-minute bound, so "
            f"{RETRO_RECORD}"]


def retro_preflight(root: Path) -> list[str]:
    """check's retro line: a ledger the release cells cannot replay in time, or a
    retro.py that cannot say. A tree without the retro kit has nothing to replay."""
    if not (root / RETRO_TOOL).is_file():
        return []
    try:
        return _retro_problem(stale_rows(root))
    except ReleaseError as exc:
        return [f"retro ledger: {exc}; the release cannot know how many rows its oracles leg replays"]


def _tier_env(root: Path, version: str) -> dict:
    """CRAPKIT_RETRO_BUNDLE for the tier when the bundle is there. Without it the
    tier still runs while no stale bundle row needs it: `retro.py release` reads
    the bundle only for those rows, and exits 3 naming any that turns stale."""
    try:
        return {BUNDLE_ENV: str(retro_bundle(root, version))}
    except ReleaseError:
        if bundle_rows(root, version):
            raise
    print("accuracy: no stale bundle row needs the retro history bundle; the tier runs without it")
    return {}


# tools/accuracy/mutation.py's AT_ENV: the commit `mutation.py covered` judges.
COVERED_AT_ENV = "CRAPKIT_COVERED_AT"


def covered_at(root: Path) -> str:
    """The commit the tier's mutation row judges. Stage 1 commits the version bump,
    src/crapkit/__init__.py among it, as the tag commit, which no mutation run can
    judge: it exists only here. When that commit changes only RELEASE_FILES, the
    row judges its parent's tree, the code the release ships; else the tag commit."""
    try:
        changed = set(_git(root, "diff", "--name-only", "HEAD~1", "HEAD").splitlines())
    except ReleaseError:
        return "HEAD"
    return "HEAD~1" if changed and changed <= set(RELEASE_FILES) else "HEAD"


def _covered_env(root: Path) -> dict:
    at = covered_at(root)
    return {} if at == "HEAD" else {COVERED_AT_ENV: at}


def _local_problems(root: Path, version: str, head: str) -> list:
    try:
        saved = _read_accuracy_receipt(root, version)
    except ReleaseError as missing:
        return [str(missing)]
    return receipt_problems(root, saved, head, version)


def _local_accuracy(step: Step, root: Path, version: str, head: str) -> None:
    """The release tier, unless this tree already holds its passing receipt: a rerun
    after a remote timeout does not repeat half an hour of local checks."""
    if not _local_problems(root, version, head):
        return
    failure = _attempt(root, step.commands[0], {**_tier_env(root, version), **_covered_env(root)})
    problems = _local_problems(root, version, head)
    if problems or failure:
        raise ReleaseError(NL.join(problems) or f"the release tier failed: {failure}")


def _unfinished(runs: list) -> dict | None:
    return next((run for run in runs if run.get("status") != "completed"), None)


def _dispatched(listed: Callable, known: set, missing: str, pause: Callable = time.sleep) -> dict:
    """The run a dispatch just created: GitHub lists it within seconds. `listed`
    reads the stage's release runs at the tag commit; `missing` is the refusal
    when none appears."""
    for attempt in range(READBACK_ATTEMPTS):
        fresh = [run for run in listed() if run.get("id") not in known]
        if fresh:
            return fresh[0]
        pause(READBACK_PAUSE)
    raise ReleaseError(missing)


def _run_page(run: dict) -> str:
    return f"https://{GITHUB_REPO}/actions/runs/{run['id']}"


def _watch(run: dict, root: Path, version: str, watched: Watched = ACCURACY_WATCH) -> None:
    argv = [_executable("gh"), "run", "watch", str(run["id"]), "--repo", GITHUB_REPO,
            "--exit-status", "--interval", "60"]
    page = _run_page(run)
    rerun = _rerun(version, watched.stage)
    try:
        done = subprocess.run(argv, cwd=root, timeout=watched.seconds, env=_child_env())
    except subprocess.TimeoutExpired as exc:
        raise ReleaseError(f"{page} still runs after {watched.seconds // 60} minutes; {rerun} to "
                           "keep waiting on it, which dispatches nothing new") from exc
    if done.returncode:
        raise ReleaseError(f"the release run of {watched.workflow} failed: {page}; fix it, then "
                           f"{rerun}")


# Every receipt artifact accuracy.yml uploads keeps for one day (retention-days:
# 1), and xplat compares the receipts it downloads with one another: it passes on
# one. `gh run rerun --failed` keeps the green cells and their receipts, so after a
# green cell's receipt expired a rerun's xplat would check the rerun cells against
# nothing. The stage reruns a red run only while every receipt it uploaded stays
# unexpired past the rerun's watch, since xplat downloads them only after the
# rerun cells finish; otherwise it dispatches a new run.
ACCURACY_RECEIPT_ARTIFACT = "receipt-"


def _artifact_list(run: dict) -> list | None:
    """GitHub's artifact list for the run, or None when GitHub cannot answer it
    (an HTTP or network error, or a body with no list)."""
    url = f"{GITHUB_API}repos/{REPO_SLUG}/actions/runs/{run.get('id')}/artifacts?per_page=100"
    try:
        artifacts = _remote_json(url).get("artifacts")
    except ReleaseError as exc:
        print(exc)
        return None
    return artifacts if isinstance(artifacts, list) else None


def _receipt_artifacts(run: dict) -> list | None:
    """The receipt artifacts the run uploaded, or None when GitHub's list is unreadable."""
    artifacts = _artifact_list(run)
    if artifacts is None:
        return None
    return [item for item in artifacts if isinstance(item, dict)
            and str(item.get("name", "")).startswith(ACCURACY_RECEIPT_ARTIFACT)]


def _outlives_the_watch(item: dict) -> bool:
    """Whether a receipt artifact is unexpired and stays so until a rerun's
    watch ends: xplat downloads the receipts only after the rerun cells finish.
    An expiry GitHub does not state reads as too soon."""
    try:
        expires = datetime.datetime.fromisoformat(str(item.get("expires_at")).replace("Z", "+00:00"))
        left = expires - datetime.datetime.now(datetime.timezone.utc)
    except (ValueError, TypeError):
        return False
    return item.get("expired") is False and left > datetime.timedelta(seconds=ACCURACY_WATCH_SECONDS)


def _receipts_live(run: dict) -> bool:
    receipts = _receipt_artifacts(run)
    return receipts is not None and all(_outlives_the_watch(item) for item in receipts)


def _live_red(runs: list) -> dict | None:
    """The newest red release run at the tag commit, while every receipt it kept
    outlives a rerun's watch."""
    red = _newest_red(runs)
    if red is None or _receipts_live(red):
        return red
    print(f"{_run_label(red)} holds a receipt artifact that expired, expires within the "
          f"{ACCURACY_WATCH_SECONDS // 60}-minute watch or cannot be read; dispatching a new run")
    return None


def _run_to_watch(step: Step, root: Path, version: str, head: str, runs: list) -> dict:
    """A release run already going at the tag commit, else the newest red one
    rerun (failed and cancelled cells only), else a new dispatch's run."""
    mine = release_runs(runs, version, head)
    run = _unfinished(mine)
    if run is not None:
        return run
    _run_or_untag(step._replace(commands=step.commands[1:2]), root, version, False)
    listed = lambda: release_runs(_accuracy_runs(head), version, head)  # noqa: E731
    rerun = _rerun_red(root, step.commands[3], _live_red(mine), listed, _rerun(version))
    return rerun or _dispatch_accuracy(step, root, version, head, runs)


def _dispatch_accuracy(step: Step, root: Path, version: str, head: str, runs: list) -> dict:
    _run_or_untag(step._replace(commands=step.commands[2:3]), root, version, False)
    return _dispatched(lambda: release_runs(_accuracy_runs(head), version, head),
                       {old.get("id") for old in runs},
                       f"accuracy.yml was dispatched but no run named `{accuracy_title(version)}` "
                       f"appeared at {head[:12]}; {_rerun(version)}")


def _remote_accuracy(step: Step, root: Path, version: str, head: str) -> None:
    """Watch a release-mode run of accuracy.yml at the tag commit to its end,
    dispatching one only when none passed or is running there. The scratch branch
    goes afterwards, whichever attempt pushed it; a branch already gone is fine."""
    runs = _accuracy_runs(head)
    if not passing_run(runs, version, head):
        _watch(_run_to_watch(step, root, version, head, runs), root, version)
    _attempt(root, step.commands[-1])


def _run_accuracy(step: Step, root: Path, version: str, receipt: dict) -> None:
    _local_accuracy(step, root, version, receipt["head"])
    _remote_accuracy(step, root, version, receipt["head"])
    accuracy_gate(root, version, receipt["head"])


# --- the deploy record -------------------------------------------------------------------------
#
# The deploy stage runs deploy.yml's release cadence on the tag commit through a
# scratch branch, as the accuracy stage runs accuracy.yml. Its record in the
# release receipt is keyed on that commit's sha, its git tree id
# (`git rev-parse vVERSION^{tree}`) and the digest of the receipt's artifacts,
# the wheel and sdist the candidate stage built and parked on the draft release.
# The stage dispatches the run with the tree id, the files digest and the
# draft's id. The workflow's scope job refuses a checkout whose HEAD^{tree}
# differs, its fetch job downloads the draft's files and refuses them unless
# they hash to that digest, and every cell job checks the digest again and
# installs those files (run.py --prebuilt). So a green run named for the tree
# and the digest installed exactly the bytes PyPI gets. A tree id names the
# committed content, so a Windows checkout that holds CRLF on disk and the
# runner's LF checkout read one key; the record once held candidate.py's hash of
# the working-tree bytes, the 0.8.1 Windows checkout hashed to 2d2b705b, the
# runner to fedbb54a, and the scope job refused every run. Stage 2b checks the
# record against the receipt's head and artifacts and reads the run back from
# GitHub.

DEPLOY_RUN_ARG = "$(the deploy run)"
# Stand in for dispatch inputs only the release receipt holds.
DEPLOY_FILES_ARG = "$(the receipt's artifacts digest)"
RELEASE_ID_ARG = "$(the candidate's draft id)"
TREE_ARG = re.compile(r"tree=\$\(git rev-parse (\S+\^\{tree\})\)")
# The longest release-cadence entry in tests/deploy/MAP.toml has a 100-minute
# timeout, and every entry starts once the 5-minute scope job ends. The rest is
# room for a runner queue.
DEPLOY_WATCH = Watched(DEPLOY_WORKFLOW, "deploy", 150 * 60)


def deploy_title(tree: str, files: str) -> str:
    """deploy.yml's run-name for a release dispatch: `deploy release <tree id> <files digest>`."""
    return f"deploy {DEPLOY_RELEASE_CADENCE} {tree} {files}"


def files_digest(artifacts: dict) -> str:
    """sha256 over the sorted `<file name> <sha256>` lines of a file name to
    sha256 map: the deploy record's key for the receipt's artifacts, and the
    published cadence's for the files PyPI serves (pypi_digest)."""
    lines = NL.join(f"{name} {digest}" for name, digest in sorted(artifacts.items()))
    return hashlib.sha256(lines.encode("utf-8")).hexdigest()


def _record_title(record: dict) -> str:
    return deploy_title(record["tree"], record["files"])


def deploy_branch(version: str) -> str:
    """The scratch branch that carries the tag commit to GitHub before stage 2b
    pushes the tag: a dispatched run needs its commit on the remote, and the
    candidate's draft release names that commit. The candidate stage pushes it
    and stage 2b deletes it once the draft is published."""
    return f"deploy-release/{version}"


def deploy_key(root: Path, version: str) -> str:
    """The tag commit's git tree id: the deploy record's key."""
    try:
        return _git(root, "rev-parse", "--verify", "--quiet", f"v{version}^{{tree}}")
    except ReleaseError as exc:
        raise ReleaseError(f"v{version} names no tree to key the deploy record on; "
                           f"{_rerun(version, 'stage2a')}") from exc


def _deploy_step(version: str) -> Step:
    branch = deploy_branch(version)
    return Step("deploy", "deploy", (
        ("git", "push", "-q", "origin", f"v{version}^{{commit}}:refs/heads/{branch}"),
        ("gh", "workflow", "run", DEPLOY_WORKFLOW, "--repo", GITHUB_REPO, "--ref", branch,
         "-f", f"cadence={DEPLOY_RELEASE_CADENCE}", "-f", f"tree=$(git rev-parse v{version}^{{tree}})",
         "-f", f"files={DEPLOY_FILES_ARG}", "-f", f"release_id={RELEASE_ID_ARG}"),
        ("gh", "run", "rerun", DEPLOY_RUN_ARG, "--failed", "--repo", GITHUB_REPO),
        ("gh", "run", "watch", DEPLOY_RUN_ARG, "--repo", GITHUB_REPO, "--exit-status")),
        background=True,
        note="runs deploy.yml's release cadence on the tag commit through the scratch branch the "
             "candidate stage pushed (up to 150 min), on the draft release's own wheel and sdist, "
             "named for the commit's git tree id and the receipt's artifacts digest; its scope job "
             "refuses a checkout whose tree differs, and its fetch job refuses draft files that "
             "hash to another digest. The branch stays: the draft names its commit until stage 2b "
             "pushes the tag, and stage 2b deletes it. The receipt keeps the record, keyed on the "
             "commit, the tree id and the files digest. A rerun reuses a run already passed or "
             "running, and after a red or cancelled run under that key that began within 3 days "
             "reruns only its failed and cancelled jobs; an older one, or one gh refuses to rerun, "
             "gets a new dispatch, and a rebuild that changed the artifacts names a new run")


def _is_tree_id(value) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", value) is not None


def _workflow_runs(workflow: str, head: str) -> list:
    """deploy.yml's or npm-publish.yml's dispatched runs at `head`, as GitHub
    reports them. The same query as `_accuracy_runs`, which the accuracy calc
    owns and mutates."""
    url = (f"{GITHUB_API}repos/{REPO_SLUG}/actions/workflows/{workflow}/runs"
           f"?head_sha={head}&event=workflow_dispatch&per_page=100")
    runs = _remote_json(url).get("workflow_runs")
    if not isinstance(runs, list):
        raise ReleaseError(f"cannot read {workflow} runs at {head[:12]}: no workflow_runs list")
    return [run for run in runs if isinstance(run, dict)]


def _record_runs(runs: list, record: dict) -> list:
    """The release-cadence runs at the record's commit named for its tree id and files digest."""
    wanted = (_record_title(record), record["sha"])
    return [run for run in runs if (run.get("display_title"), run.get("head_sha")) == wanted]


def _green(found: list) -> bool:
    return any(run.get("conclusion") == "success" for run in found)


def _run_label(run: dict) -> str:
    return f"{run.get('conclusion') or 'not finished'} {run.get('html_url', '')}".rstrip()


def _record_problems(record, head: str, version: str, artifacts) -> list:
    redo = _rerun(version, "deploy")
    if not isinstance(record, dict):
        return [f"deploy gate: the release receipt holds no deploy record; {redo}"]
    made = str(record.get("sha"))
    if made != head:
        return [f"deploy gate: the deploy record was made at {made[:12]} and the release is at "
                f"{head[:12]}; {redo}"]
    if not _is_tree_id(record.get("tree")):
        return [f"deploy gate: the deploy record names no git tree id; {redo}"]
    return _files_problems(record.get("files"), artifacts, version)


def _files_problems(files, artifacts, version: str) -> list:
    """The record's files digest against the receipt's artifacts: a run keyed on
    other files, or on none, tested other bytes."""
    if not isinstance(artifacts, dict) or not artifacts:
        return [f"deploy gate: the release receipt holds no artifacts; {_rerun(version, 'candidate')}"]
    wanted = files_digest(artifacts)
    if files != wanted:
        return [f"deploy gate: the deploy record names files {files or 'none'}, and the receipt's "
                f"artifacts digest to {wanted}; {_rerun(version, 'deploy')}"]
    return []


def _run_problems(record: dict, version: str) -> list:
    found = _record_runs(_workflow_runs(DEPLOY_WORKFLOW, record["sha"]), record)
    if _green(found):
        return []
    seen = f" (runs by that name: {', '.join(map(_run_label, found))})" if found else ""
    return [f"deploy gate: GitHub holds no successful {DEPLOY_WORKFLOW} run named "
            f"`{_record_title(record)}` at {record['sha'][:12]}{seen}; "
            f"{_rerun(version, 'deploy')}"]


def deploy_problems(version: str, receipt: dict) -> list:
    """Every reason the receipt's deploy record cannot vouch for this release."""
    problems = _record_problems(receipt.get("deploy"), receipt["head"], version, receipt.get("artifacts"))
    if problems:
        return problems
    try:
        return _run_problems(receipt["deploy"], version)
    except ReleaseError as exc:
        return [f"deploy gate: {exc}"]


def deploy_gate(root: Path, version: str, receipt: dict, advisory: frozenset = frozenset()) -> dict | None:
    """Stage 2b's refusal beside the accuracy gate: the receipt's deploy record
    names the release commit and the digest of the receipt's artifacts, and
    GitHub holds a green release-cadence run of deploy.yml at that commit, named
    for the record's tree id and that digest. A tree without
    the deploy kit is not gated. When `advisory` names "deploy", the problems
    come back instead of refusing; None when nothing is wrong."""
    if not gates_deploy(root):
        return None
    return _ruled({"deploy": deploy_problems(version, receipt)}, advisory)


def _for_run(command: tuple, run: dict) -> tuple:
    return tuple(str(run["id"]) if arg in (DEPLOY_RUN_ARG, ACCURACY_RUN_ARG) else arg for arg in command)


def _newest_red(runs: list) -> dict | None:
    """The newest finished run under the stage's key that did not pass."""
    red = [run for run in runs if run.get("status") == "completed" and run.get("conclusion") != "success"]
    return max(red, key=lambda run: run.get("id") or 0, default=None)


# A rerun keeps the green entries of the earlier attempts. The weekly entries
# install the harnesses at their newest release and read PyPI and npm, which the
# tree id does not cover, so a red run that began longer ago than this is not
# rerun: a new dispatch runs every entry again.
DEPLOY_RERUN_DAYS = 3


def _began_within(run: dict, days: int) -> bool:
    """Whether the run's first attempt began less than `days` days ago; an
    unreadable created_at reads as old."""
    try:
        began = datetime.datetime.fromisoformat(str(run.get("created_at")).replace("Z", "+00:00"))
        age = datetime.datetime.now(datetime.timezone.utc) - began
    except (ValueError, TypeError):
        return False
    return age < datetime.timedelta(days=days)


def _recent_red(runs: list) -> dict | None:
    """The newest red run under the key, when it began within DEPLOY_RERUN_DAYS."""
    red = _newest_red(runs)
    if red is None or _began_within(red, DEPLOY_RERUN_DAYS):
        return red
    print(f"{_run_label(red)} began more than {DEPLOY_RERUN_DAYS} days ago; dispatching a new run")
    return None


def _rerun_red(root: Path, command: tuple, red: dict | None, listed: Callable, redo: str) -> dict | None:
    """Rerun only the failed and cancelled jobs of `red` and return the run as
    GitHub lists it again. None when there is no red run, or when gh refuses the
    rerun: a run past GitHub's 30-day rerun window, one with no failed job, or a
    startup_failure. `listed` reads the stage's runs under the key."""
    if red is None:
        return None
    failure = _attempt(root, _for_run(command, red))
    if failure is not None:
        print(f"{_run_label(red)} could not be rerun ({failure}); dispatching a new run")
        return None
    return _rerun_seen(red, listed, redo)


def _attempt_number(run: dict) -> int:
    number = run.get("run_attempt")
    return number if type(number) is int else 1


def _rerun_seen(red: dict, listed: Callable, redo: str) -> dict:
    """The rerun run as GitHub lists it once its next attempt shows. The attempt
    number, not the status: a rerun whose scope job fails again within seconds
    reads completed by the first poll and still counts."""
    after = _attempt_number(red)
    return _dispatched(lambda: [run for run in listed()
                                if run.get("id") == red.get("id") and _attempt_number(run) > after],
                       set(), f"{_run_label(red)} was rerun, but GitHub lists no attempt after #{after}; {redo}")


def _deploy_to_watch(step: Step, root: Path, version: str, record: dict, runs: list) -> dict:
    """A release run already going for this record, else the newest red one
    rerun (failed and cancelled jobs only), else a new dispatch's run. The
    scratch branch goes back first: a rerun checks the commit out again."""
    run = _unfinished(runs)
    if run is not None:
        return run
    _run_or_untag(step._replace(commands=step.commands[:1]), root, version, False)
    listed = lambda: _record_runs(_workflow_runs(DEPLOY_WORKFLOW, record["sha"]), record)  # noqa: E731
    rerun = _rerun_red(root, step.commands[2], _recent_red(runs), listed, _rerun(version, "deploy"))
    return rerun or _dispatch_deploy(step, root, version, record, runs)


def _dispatch_deploy(step: Step, root: Path, version: str, record: dict, runs: list) -> dict:
    _run_or_untag(step._replace(commands=step.commands[1:2]), root, version, False)
    return _dispatched(lambda: _record_runs(_workflow_runs(DEPLOY_WORKFLOW, record["sha"]), record),
                       {old.get("id") for old in runs},
                       f"{DEPLOY_WORKFLOW} was dispatched but no run named "
                       f"`{_record_title(record)}` appeared at {record['sha'][:12]}; "
                       f"{_rerun(version, 'deploy')}")


def _remote_deploy(step: Step, root: Path, version: str, record: dict) -> None:
    """Watch the record's release run to its end, dispatching one only when none
    ran under its key. The scratch branch stays: the candidate's draft names its
    commit until stage 2b pushes the tag, and stage 2b deletes it."""
    runs = _record_runs(_workflow_runs(DEPLOY_WORKFLOW, record["sha"]), record)
    if not _green(runs):
        _watch(_deploy_to_watch(step, root, version, record, runs), root, version, DEPLOY_WATCH)


def _receipt_files(receipt: dict, version: str) -> str:
    """The digest of the wheel and sdist the candidate stage built."""
    artifacts = receipt.get("artifacts")
    if not isinstance(artifacts, dict) or not artifacts:
        raise ReleaseError(f"the release receipt holds no artifacts to run the deploy suite on; "
                           f"{_rerun(version, 'candidate')}")
    return files_digest(artifacts)


def _draft_id(receipt: dict, version: str) -> str:
    """The candidate's draft release, whose files deploy.yml's fetch job downloads."""
    release_id = receipt.get("github_release_id")
    if release_id is None:
        raise ReleaseError(f"the release receipt names no draft release for deploy.yml to fetch the "
                           f"files from; {_rerun(version, 'candidate')}")
    return str(release_id)


def _with_inputs(step: Step, files: str, release_id: str) -> Step:
    """The step with the dispatch's files digest and draft id in place of their stand-ins."""
    values = {f"files={DEPLOY_FILES_ARG}": f"files={files}", f"release_id={RELEASE_ID_ARG}": f"release_id={release_id}"}
    return step._replace(commands=tuple(tuple(values.get(arg, arg) for arg in command) for command in step.commands))


def _run_deploy(step: Step, root: Path, version: str, receipt: dict) -> None:
    """Run the release cadence on the draft's files at the tag commit and keep
    the record stage 2b reads, keyed on the commit, its tree id and the files digest."""
    record = {"sha": receipt["head"], "tree": deploy_key(root, version),
              "files": _receipt_files(receipt, version)}
    step = _with_inputs(step, record["files"], _draft_id(receipt, version))
    _remote_deploy(step, root, version, record)
    receipt["deploy"] = record
    deploy_gate(root, version, receipt)
    _write_receipt(root, receipt)


# --- the published cadence ----------------------------------------------------------------------
#
# deploy.yml's published cadence installs the version from PyPI, the tag, the
# pre-commit hook and the MCP registry. It once ran twice per release: on the
# tag push stage 2b makes, racing the PyPI upload, and when the surfaces stage
# dispatches it after every surface reads back. The tag trigger is gone. The
# run is keyed on what the cadence installs: the version, the sha256 of each
# file PyPI serves for it, and the commit origin's tag names. The stage
# dispatches on the tag, so the run's head_sha is that commit, and names the
# run for the version and the files digest; a moved tag or another PyPI file
# keys a new run.

PUBLISHED_FILES_ARG = "$(sha256 of the PyPI files)"


def published_title(version: str, files: str) -> str:
    """deploy.yml's run-name for a published dispatch: `deploy published vVERSION FILES`."""
    return f"deploy {DEPLOY_PUBLISHED_CADENCE} v{version} {files}"


# sha256 over the sorted `<filename> <sha256>` lines of a version's PyPI files:
# the rule the deploy record applies to the receipt's artifacts, so a release's
# two keys agree on the same bytes.
pypi_digest = files_digest


def _remote_refs(listed: str) -> dict:
    """`git ls-remote` output as {ref: sha}."""
    return {ref: sha for sha, ref in (line.split("\t", 1) for line in listed.splitlines() if "\t" in line)}


def _remote_tag_commit(root: Path, version: str) -> str:
    """The commit origin's vVERSION names, peeled when the tag is annotated."""
    tag = f"refs/tags/v{version}"
    refs = _remote_refs(_git(root, "ls-remote", "origin", tag, f"{tag}^{{}}"))
    commit = refs.get(f"{tag}^{{}}") or refs.get(tag)
    if not commit:
        raise ReleaseError(f"origin holds no tag v{version}; stage 2b pushes it, then {_rerun(version, 'surfaces')}")
    return commit


def _published_files(version: str) -> str:
    files = _pypi_files(version)
    if not files:
        raise ReleaseError(f"PyPI lists no file for {PACKAGE} {version}; {_rerun(version, 'surfaces')} "
                           "once the upload reads back")
    return pypi_digest(files)


def _kept(runs: list, title: str) -> dict | None:
    """A run by that name that passed or is still running."""
    return next((run for run in runs if run.get("display_title") == title
                 and (run.get("status") != "completed" or run.get("conclusion") == "success")), None)


def _run_published(step: Step, root: Path, version: str, receipt: dict) -> None:
    """Dispatch the published cadence unless a run under the key passed or is running."""
    commit, files = _remote_tag_commit(root, version), _published_files(version)
    kept = _kept(_workflow_runs(DEPLOY_WORKFLOW, commit), published_title(version, files))
    if kept is not None:
        print(f"the published cadence reuses {_run_label(kept)}: it ran v{version} at {commit[:12]} "
              "with the files PyPI serves now")
        return
    command = tuple(arg.replace(PUBLISHED_FILES_ARG, files) for arg in step.commands[0])
    _run_or_untag(step._replace(commands=(command,)), root, version, False)


def _write_receipt(root: Path, receipt: dict) -> None:
    path = _receipt_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(receipt, sort_keys=True) + NL, encoding="utf-8")
    temporary.replace(path)


def _finish_stage(stage: str, root: Path, version: str, receipt: dict, before: int) -> None:
    if stage not in ("stage2a", "verify"):
        return
    if _release_tree(root, version) != receipt["head"]:
        raise ReleaseError("HEAD changed during the release stage; repeat its checks")
    receipt["contracts_sha256"] = _contracts_digest()
    if stage == "verify":
        receipt["verify_run"] = _passing_run(root, receipt["head"], before)
        receipt["verify_after"] = before
    _write_receipt(root, receipt)


def _check_artifacts(artifacts: list[Path]) -> None:
    if not artifacts:
        raise ReleaseError("release-dist contains no wheel or source archive")
    if any(path.is_symlink() or not path.is_file() for path in artifacts):
        raise ReleaseError("release artifacts must be regular files inside release-dist")


def _child_env() -> dict:
    """The environment every command release.py starts runs in: this one, with
    this interpreter's scripts directory (the release venv's Scripts on Windows,
    bin elsewhere) first on PATH. Launching the venv's python by absolute path
    does not put the venv on PATH, so in 0.8.1's stage 2a the contract tests ran
    the bare `crapkit` that crapkit's `<venv python> -m crapkit` hints stand for,
    and it was not the venv's."""
    scripts = sysconfig.get_path("scripts")
    rest = [entry for entry in os.environ.get("PATH", "").split(os.pathsep)
            if entry and not _same_directory(entry, scripts)]
    return {**os.environ, "PATH": os.pathsep.join([scripts, *rest])}


def _same_directory(left: str, right: str) -> bool:
    return os.path.normcase(os.path.normpath(left)) == os.path.normcase(os.path.normpath(right))


def _executable(name: str) -> str:
    """Windows `CreateProcess` searches PATH but appends only `.exe`, so a bare
    `claude` never resolved the npm `claude.CMD` shim and the plugin step died
    with WinError 2 once PyPI and the GitHub release were already public.
    `shutil.which` honours PATHEXT, and it searches the child's PATH, so the
    release venv's tools come first. An unresolved name passes through, so the
    failure still names the command that is missing."""
    return shutil.which(name, path=_child_env()["PATH"]) or name


def _arguments(command: tuple, root: Path) -> list[str]:
    expanded = [value for arg in command for value in _expanded(arg, root)]
    return [_executable(expanded[0]), *expanded[1:]]


def _expanded(arg: str, root: Path) -> list[str]:
    if arg == f"{RELEASE_DIST}/*":
        return _release_files(root)
    if arg == GH_TOKEN_ARG:
        return [_login_token()]
    tree = TREE_ARG.fullmatch(arg)
    if tree:
        return [f"tree={_git(root, 'rev-parse', tree.group(1))}"]
    tarball = NPM_TARBALL_ARG.fullmatch(arg)
    if tarball:
        return ["tarball=" + base64.b64encode(_inside(root, tarball.group(1)).read_bytes()).decode("ascii")]
    return [arg]


def _login_token() -> str:
    """The registry login's credential. Without it mcp-publisher falls back to
    GitHub's device flow and waits for a person to type a code."""
    token = _gh_token()
    if not token:
        raise ReleaseError("gh auth token returned nothing; run gh auth login, then rerun the registry stage")
    return token


def _inside(root: Path, rel: str) -> Path:
    """`rel` under the release repository, never through a link that leads out
    of it: the stages delete these directories before they rebuild them."""
    expected = root.resolve() / rel
    if expected.resolve() != expected:
        raise ReleaseError(f"{rel} must be a directory inside the release repository")
    return expected


def _release_dist(root: Path) -> Path:
    return _inside(root, RELEASE_DIST)


def _release_files(root: Path) -> list[str]:
    """The wheel and sdist: the npm tarball beside them has its own record."""
    paths = sorted(path for path in _release_dist(root).glob("*") if path.suffix != ".tgz")
    _check_artifacts(paths)
    return [str(path.relative_to(root)) for path in paths]


def _artifact_manifest(root: Path, version: str) -> dict:
    paths = [root / rel for rel in _release_files(root)]
    _release_names([path.name for path in paths], version)
    return {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}


def _release_names(names: list[str], version: str) -> None:
    wheels = [name for name in names if re.fullmatch(rf"{PACKAGE}-{re.escape(version)}-.+\.whl", name)]
    if len(names) != 2 or len(wheels) != 1 or f"{PACKAGE}-{version}.tar.gz" not in names:
        raise ReleaseError(f"release-dist must contain one {version} wheel and its source archive")


def _local_artifacts(root: Path, receipt: dict) -> dict:
    current = _artifact_manifest(root, receipt["version"])
    if current != receipt.get("artifacts"):
        raise ReleaseError("local release artifact digests differ from the receipt; restore the confirmed bytes")
    return current


def _prepare_artifacts(root: Path, receipt: dict, step: Step) -> None:
    """The candidate stage's build: once, before any gate, so the gates judge the
    bytes PyPI and the GitHub release serve. A receipt that records them makes a
    rerun check the local bytes and build nothing."""
    if "artifacts" in receipt:
        _local_artifacts(root, receipt)
        return
    target = _release_dist(root)
    if target.exists():
        shutil.rmtree(target)
    _run_or_untag(step._replace(commands=step.commands[:1]), root, receipt["version"], False)
    manifest = _artifact_manifest(root, receipt["version"])
    _run_or_untag(step._replace(commands=step.commands[1:]), root, receipt["version"], False)
    if _artifact_manifest(root, receipt["version"]) != manifest:
        raise ReleaseError("release artifacts changed during twine check; nothing was pushed")
    receipt["artifacts"] = manifest
    _write_receipt(root, receipt)


# --- the npm package's tarball ------------------------------------------------------------------
#
# The candidate stage packs npm/ once into release-dist and records the tarball's
# sha256 in the receipt as `npm_artifact`. Stage 2b publishes those bytes to npm
# once PyPI serves the version the package's bin runs, and reads the registry's
# dist.integrity back against them. The tarball is not on the draft release.

def _npm_bytes(root: Path, version: str) -> bytes | None:
    path = _inside(root, npm_tarball(version))
    return path.read_bytes() if path.is_file() and not path.is_symlink() else None


def _npm_digest(receipt: dict) -> str:
    """The sha256 the receipt records for the candidate's tarball."""
    version = receipt["version"]
    record = receipt.get("npm_artifact")
    digest = record.get(Path(npm_tarball(version)).name) if isinstance(record, dict) else None
    if not isinstance(digest, str):
        raise ReleaseError(f"the release receipt records no npm tarball; {_rerun(version, 'candidate')}")
    return digest


def _npm_tarball(root: Path, receipt: dict) -> bytes:
    """The local tarball, refused unless its sha256 is the receipt's."""
    digest = _npm_digest(receipt)
    data = _npm_bytes(root, receipt["version"])
    found = None if data is None else hashlib.sha256(data).hexdigest()
    if found != digest:
        held = "no file" if found is None else f"sha256 {found}"
        raise ReleaseError(f"{npm_tarball(receipt['version'])} holds {held}, and the release receipt records "
                           f"sha256 {digest}; restore the confirmed bytes, or {_rerun(receipt['version'], 'candidate')}")
    return data


def _pack_reports(printed: bytes | None) -> list:
    """The reports `npm pack --json` printed: npm 10 and earlier print a list,
    npm 11 and later an object keyed by package name. Anything else is none."""
    try:
        data = json.loads(printed or b"")
    except ValueError:
        return []
    reports = list(data.values()) if isinstance(data, dict) else data
    return reports if isinstance(reports, list) else []


def _pack_report(printed: bytes | None, version: str) -> dict:
    """The one package `npm pack --json` describes."""
    reports = _pack_reports(printed)
    if len(reports) != 1 or not isinstance(reports[0], dict):
        raise ReleaseError("npm pack --json printed no report of one package; nothing was recorded, so "
                           + _rerun(version, "candidate"))
    return reports[0]


def _check_pack_report(printed: bytes | None, data: bytes, version: str) -> None:
    """npm pack's own filename, shasum (SHA1) and integrity (SHA512) of the
    tarball, each against the file it wrote: the second of the tarball's three
    identity checks, after the receipt's sha256 and before the registry's."""
    report = _pack_report(printed, version)
    held = {"filename": Path(npm_tarball(version)).name,
            "shasum": hashlib.sha1(data, usedforsecurity=False).hexdigest(), "integrity": _integrity(data)}
    for key, value in held.items():
        if report.get(key) != value:
            raise ReleaseError(f"npm pack reports {key} {report.get(key)}, and {npm_tarball(version)} holds "
                               f"{value}; nothing was recorded, so {_rerun(version, 'candidate')}")


def _pack_npm(root: Path, receipt: dict, step: Step) -> None:
    """`npm pack` once; a receipt that records the tarball makes a rerun check
    the local bytes and pack nothing."""
    version = receipt["version"]
    if "npm_artifact" in receipt:
        _npm_tarball(root, receipt)
        return
    _inside(root, npm_tarball(version)).unlink(missing_ok=True)
    try:
        printed = _execute(step.commands[0], root, False, capture=True)
    except subprocess.CalledProcessError as exc:
        raise ReleaseError(f"{step.name} failed: {exc}") from exc
    data = _npm_bytes(root, version)
    if data is None:
        raise ReleaseError(f"npm pack wrote no {npm_tarball(version)}; npm/package.json must name crapkit "
                           f"at version {version}")
    _check_pack_report(printed, data, version)
    receipt["npm_artifact"] = {Path(npm_tarball(version)).name: hashlib.sha256(data).hexdigest()}
    _write_receipt(root, receipt)


def _integrity(data: bytes) -> str:
    """npm's dist.integrity of a tarball: its sha512, in Subresource Integrity form."""
    return "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode("ascii")


def _npm_served(version: str) -> str | None:
    """The dist.integrity the npm registry serves for crapkit@VERSION, or None
    while it serves no such version."""
    data = _remote_json(f"{NPM_REGISTRY}{PACKAGE}/{version}", absent=True)
    if data is None:
        return None
    dist = data.get("dist")
    integrity = dist.get("integrity") if isinstance(dist, dict) else None
    if data.get("version") != version or not isinstance(integrity, str):
        raise ReleaseError(f"cannot confirm npm metadata: the registry's {PACKAGE}@{version} lacks its version "
                           "or dist.integrity")
    return integrity


def _npm_published(version: str, local: str) -> bool:
    """Whether npm serves this tarball. Another tarball under the version refuses:
    npm never takes a second publish of one version."""
    served = _npm_served(version)
    if served is not None and served != local:
        raise ReleaseError(f"npm serves {PACKAGE}@{version} with dist.integrity {served}, and the local tarball "
                           f"{npm_tarball(version)} is {local}; npm never replaces a published version, so "
                           "stage 2b publishes nothing over it")
    return served is not None


def _npm_title(version: str, digest: str) -> str:
    """npm-publish.yml's run-name: `npm publish <version> <tarball sha256>`."""
    return f"npm publish {version} {digest}"


def _npm_runs(receipt: dict) -> list:
    """npm-publish.yml's runs at the tag commit for the receipt's tarball."""
    title = _npm_title(receipt["version"], _npm_digest(receipt))
    return [run for run in _workflow_runs(NPM_WORKFLOW, receipt["head"]) if run.get("display_title") == title]


def _npm_dispatch(step: Step, receipt: dict) -> tuple:
    """The step's dispatch with the receipt's tarball sha256 in place of its stand-in."""
    digest = f"sha256={_npm_digest(receipt)}"
    return tuple(digest if arg == f"sha256={NPM_DIGEST_ARG}" else arg for arg in step.commands[0])


def _npm_run(root: Path, receipt: dict, step: Step) -> dict:
    """The publish run to wait for: one still going or green for this tarball,
    else a new dispatch's. A red run is not reused: the rerun after it follows a fix."""
    version, runs = receipt["version"], _npm_runs(receipt)
    kept = _unfinished(runs) or next((run for run in runs if run.get("conclusion") == "success"), None)
    if kept is not None:
        return kept
    _guard_publish(root, version)
    _run_one(step, _npm_dispatch(step, receipt), root, version)
    return _dispatched(lambda: _npm_runs(receipt), {run.get("id") for run in runs},
                       f"{NPM_WORKFLOW} was dispatched but no run named "
                       f"`{_npm_title(version, _npm_digest(receipt))}` appeared at {receipt['head'][:12]}; "
                       f"{_rerun(version, 'stage2b')}")


def _npm_completed(run: dict) -> dict | None:
    """The run once GitHub reports it completed, else None after NPM_WAIT_SECONDS.
    It reads the run every NPM_POLL_SECONDS, each read one call of at most
    READ_TIMEOUT, and starts no read that could end past the wait."""
    url = f"{GITHUB_API}repos/{REPO_SLUG}/actions/runs/{run['id']}"
    deadline = time.monotonic() + NPM_WAIT_SECONDS
    while run.get("status") != "completed" and time.monotonic() + NPM_POLL_SECONDS + READ_TIMEOUT <= deadline:
        time.sleep(NPM_POLL_SECONDS)
        run = _remote_json(url)
    return run if run.get("status") == "completed" else None


def _npm_passed(run: dict, version: str) -> None:
    """Stop the stage unless the run passed, naming its page."""
    page = _run_page(run)
    done = _npm_completed(run)
    if done is None:
        raise ReleaseError(f"{page} still runs after {NPM_WAIT_SECONDS} s; {_rerun(version, 'stage2b')} to keep "
                           "waiting on it, which dispatches nothing new")
    if done.get("conclusion") != "success":
        raise ReleaseError(f"the npm publish run failed: {page}; fix it, then {_rerun(version, 'stage2b')}, "
                           "which dispatches a new run")


def _publish_npm(root: Path, receipt: dict, step: Step) -> None:
    """Dispatch npm-publish.yml with the candidate's tarball and wait for its run,
    unless the registry already serves those bytes. The registry's dist.integrity,
    not the run, confirms the publish."""
    version = receipt["version"]
    local = _integrity(_npm_tarball(root, receipt))
    confirm = lambda: _npm_published(version, local)  # noqa: E731
    if not confirm():
        run = _npm_run(root, receipt, step)
        _npm_passed(run, version)
        if not _settled(confirm):
            raise ReleaseError(f"npm: {_run_page(run)} passed, and npm does not serve {PACKAGE}@{version} yet; "
                               f"{_rerun(version, 'stage2b')} once the registry answers, which dispatches "
                               "nothing new")
    _record_publication(root, receipt, "npm")


# What _fetched_json returns for a 404 the caller expects.
_ABSENT = object()


def _remote_json(url: str, *, absent: bool = False, listing: bool = False) -> dict | list | None:
    """GitHub, PyPI and Pages answer a JSON object, a listing (`listing`) a JSON
    list. None for a 404 when `absent` says the thing may not exist."""
    result = _fetched_json(url, absent)
    if result is _ABSENT:
        return None
    if not isinstance(result, list if listing else dict):
        raise ReleaseError(f"cannot confirm {url}: expected a JSON {'list' if listing else 'object'}")
    return result


def _fetched_json(url: str, absent: bool):
    try:
        with urllib.request.urlopen(_api_request(url), timeout=20) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        if absent and exc.code == 404:
            return _ABSENT
        raise ReleaseError(f"cannot confirm {url}: {exc}") from exc
    except (OSError, ValueError) as exc:
        raise ReleaseError(f"cannot confirm {url}: {exc}") from exc


def _sha256(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", value):
        raise ReleaseError("published artifact has no valid SHA256 digest")
    return value.lower()


def _remote_items(data: dict, key: str) -> list:
    items = data[key]
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise ReleaseError(f"cannot confirm publication metadata: {key} must be a list of objects")
    return items


def _digest_map(items: list, name_key: str, digest: Callable) -> dict:
    result = {}
    for item in items:
        name = item[name_key]
        if not isinstance(name, str) or name in result:
            raise ReleaseError("cannot confirm publication metadata: invalid or duplicate filename")
        result[name] = digest(item)
    return result


def _pypi_files(version: str) -> dict:
    data = _remote_json(f"https://pypi.org/pypi/{PACKAGE}/{version}/json", absent=True)
    if data is None:
        return {}
    try:
        if data["info"]["version"] != version:
            raise ReleaseError("PyPI returned another version")
        return _digest_map(_remote_items(data, "urls"), "filename", lambda item: _sha256(item["digests"]["sha256"]))
    except (KeyError, TypeError) as exc:
        raise ReleaseError("cannot confirm PyPI artifact metadata") from exc


def _github_release(version: str) -> dict | None:
    data = _remote_json(f"https://api.github.com/repos/{REPO_SLUG}/releases/tags/v{version}", absent=True)
    if data is not None and (data.get("tag_name"), data.get("draft")) != (f"v{version}", False):
        raise ReleaseError("GitHub release is a draft or names another tag")
    return data


def _download_sha256(url: str) -> str:
    digest = hashlib.sha256()
    try:
        with urllib.request.urlopen(url, timeout=20) as response:
            while chunk := response.read(1024 * 1024):
                digest.update(chunk)
    except OSError as exc:
        raise ReleaseError(f"cannot confirm asset bytes at {url}: {exc}") from exc
    return digest.hexdigest()


def _github_digest(asset: dict) -> str:
    digest = asset.get("digest")
    if digest is None:
        return _download_sha256(asset["browser_download_url"])
    if not isinstance(digest, str) or not digest.startswith("sha256:"):
        raise ReleaseError("GitHub asset has an unsupported digest")
    return _sha256(digest.removeprefix("sha256:"))


def _asset_digests(data: dict) -> dict:
    """{asset name: sha256} of a release GitHub answered, draft or published."""
    try:
        return _digest_map(_remote_items(data, "assets"), "name", _github_digest)
    except (KeyError, TypeError, AttributeError) as exc:
        raise ReleaseError("cannot confirm GitHub asset metadata") from exc


def _github_files(version: str) -> dict:
    data = _github_release(version)
    return {} if data is None else _asset_digests(data)


def _matching_files(expected: dict, observed: dict, surface: str) -> set:
    for name in expected.keys() & observed.keys():
        if expected[name] != observed[name]:
            raise ReleaseError(f"{surface} digest mismatch for {name}; no artifact was overwritten")
    return expected.keys() & observed.keys()


def _file_confirmed(receipt: dict, surface: str, name: str) -> bool:
    readers = {"pypi": _pypi_files, "github": _github_files}
    observed = readers[surface](receipt["version"])
    return name in _matching_files(receipt["artifacts"], observed, surface)


# --- the candidate's draft release ---------------------------------------------------------------
#
# The candidate stage builds the wheel and sdist once, on the tag commit, pushes
# that commit to the deploy stage's scratch branch and parks both files on a draft
# GitHub release there. The gates judge those bytes, and stage 2b uploads the same
# files to PyPI and publishes the same draft: PyPI and the GitHub release serve
# the bytes the gates judged. GitHub's tags endpoint never returns a draft, so the
# draft is read by its id. The receipt records that id only once the draft's asset
# digests equal its `artifacts`; the releases listing finds the drafts the receipt
# does not name.

RELEASES_URL = f"{GITHUB_API}repos/{REPO_SLUG}/releases?per_page=100"


def _candidate_step(step: Step, root: Path, receipt: dict) -> None:
    """The candidate stage's handler: build once, push the scratch branch, make the draft."""
    handlers = {"artifacts": _prepare_artifacts, "npm pack": _pack_npm, "branch": _push_branch,
                "draft": _make_draft}
    handlers[step.name](root, receipt, step)


def _run_one(step: Step, command: tuple, root: Path, version: str) -> None:
    _run_or_untag(step._replace(commands=(command,)), root, version, False)


def _push_branch(root: Path, receipt: dict, step: Step) -> None:
    """The tag commit onto the scratch branch, a forced update of that one ref, so
    a release commit amended for its marks moves the branch with it."""
    _canonical_origin(root)
    _run_or_untag(step, root, receipt["version"], False)


def _make_draft(root: Path, receipt: dict, step: Step) -> None:
    """The draft the receipt names, else a new one; its id is recorded once every
    asset digest equals the receipt's."""
    draft = _recorded_draft(receipt) or _new_draft(root, receipt, step)
    _fill_draft(root, receipt, step, draft["id"])
    receipt["github_release_id"] = draft["id"]
    _write_receipt(root, receipt)


def _draft_release(version: str, release_id) -> dict | None:
    """The release GitHub holds under `release_id`, draft or published, or None
    when it holds none. One under another tag refuses."""
    data = _remote_json(f"{GITHUB_API}repos/{REPO_SLUG}/releases/{release_id}", absent=True)
    if data is not None and data.get("tag_name") != f"v{version}":
        raise ReleaseError(f"GitHub release {release_id} names {data.get('tag_name')}, not v{version}; "
                           f"{_rerun(version, 'candidate')}")
    return data


def _held_draft(version: str, release_id) -> dict:
    data = _draft_release(version, release_id)
    if data is None:
        raise ReleaseError(f"GitHub holds no release {release_id} for v{version}; {_rerun(version, 'candidate')}")
    return data


def _recorded_draft(receipt: dict) -> dict | None:
    """The draft the receipt names, while GitHub holds it. A published release
    refuses: the candidate stage changes no published release."""
    release_id = receipt.get("github_release_id")
    data = None if release_id is None else _draft_release(receipt["version"], release_id)
    if data is not None and data.get("draft") is not True:
        raise ReleaseError(f"GitHub release {release_id} is the published v{receipt['version']}; "
                           "the candidate stage changes no published release")
    return data


def _tag_releases(version: str) -> list:
    """Every release GitHub lists under vVERSION, drafts included."""
    return [item for item in _remote_json(RELEASES_URL, listing=True)
            if isinstance(item, dict) and item.get("tag_name") == f"v{version}"]


def _tag_drafts(version: str) -> list:
    """The drafts GitHub lists under vVERSION. A published release under the tag
    refuses: the candidate stage never deletes one."""
    tagged = _tag_releases(version)
    published = [item.get("id") for item in tagged if item.get("draft") is not True]
    if published:
        raise ReleaseError(f"GitHub already holds a published release v{version} (release {published[0]}); "
                           "the candidate stage never deletes a published release")
    return tagged


def _new_draft(root: Path, receipt: dict, step: Step) -> dict:
    """Delete every old draft under the tag, then make one at the tag commit whose
    notes are the changelog section."""
    version = receipt["version"]
    _drop_old_drafts(root, version, step)
    (root / ".crapkit" / f"release-notes-{version}.md").write_text(notes(root, version), encoding="utf-8",
                                                                  newline=NL)
    create = tuple(receipt["head"] if arg == TARGET_ARG else arg for arg in step.commands[1])
    _run_one(step, create, root, version)
    return _created_draft(version)


def _drop_old_drafts(root: Path, version: str, step: Step) -> None:
    """`gh release delete vVERSION` once for each draft GitHub lists under the tag,
    then a read that none is left. gh resolves the tag to a draft: a published
    release under it refused before the first delete."""
    for draft in _tag_drafts(version):
        print(f"deleting the old draft v{version} (release {draft.get('id')})")
        _run_one(step, step.commands[0], root, version)
    if not _settled(lambda: not _tag_drafts(version)):
        raise ReleaseError(f"GitHub still lists a draft v{version} after the delete; {_rerun(version, 'candidate')}")


def _created_draft(version: str, pause: Callable = time.sleep) -> dict:
    """The one draft GitHub lists under the tag once the create reads back."""
    for attempt in range(READBACK_ATTEMPTS):
        drafts = _tag_drafts(version)
        if drafts:
            return _only_draft(drafts, version)
        pause(READBACK_PAUSE)
    raise ReleaseError(f"gh made no draft v{version} that GitHub lists; {_rerun(version, 'candidate')}")


def _only_draft(drafts: list, version: str) -> dict:
    if len(drafts) > 1:
        ids = ", ".join(str(draft.get("id")) for draft in drafts)
        raise ReleaseError(f"GitHub lists {len(drafts)} drafts v{version} (releases {ids}); "
                           f"{_rerun(version, 'candidate')}, which deletes them and makes one")
    return drafts[0]


def _asset_problems(expected: dict, observed: dict, version: str) -> list:
    """An asset the receipt does not list, and each one whose digest differs."""
    redo = f"delete it from the draft, then {_rerun(version, 'candidate')}"
    extra = [f"the draft v{version} holds {name}, which the release receipt does not list; {redo}"
             for name in sorted(observed.keys() - expected.keys())]
    return extra + [f"the draft v{version} holds {name} with sha256 {observed[name]}, and the release "
                    f"receipt records {expected[name]}; {redo}"
                    for name in sorted(expected.keys() & observed.keys()) if observed[name] != expected[name]]


def _checked_assets(data: dict, expected: dict, version: str) -> dict:
    """The draft's asset digests, refused when any is not the receipt's."""
    observed = _asset_digests(data)
    problems = _asset_problems(expected, observed, version)
    if problems:
        raise ReleaseError(NL.join(problems))
    return observed


def _fill_draft(root: Path, receipt: dict, step: Step, release_id) -> None:
    """Upload each file the draft lacks and read it back. Never an overwrite: an
    asset that differs, or one the receipt does not list, refuses first."""
    version, expected = receipt["version"], receipt["artifacts"]
    held = _checked_assets(_held_draft(version, release_id), expected, version)
    for name in sorted(expected.keys() - held.keys()):
        _run_one(step, (*step.commands[2][:-1], f"{RELEASE_DIST}/{name}"), root, version)
        if not _settled(lambda: name in _checked_assets(_held_draft(version, release_id), expected, version)):
            raise ReleaseError(f"{name}: the draft v{version} does not list it after the upload; "
                               f"{_rerun(version, 'candidate')}")


def _candidate_draft(receipt: dict) -> None:
    """Stage 2b's read of the candidate's draft by its id, before any push: every
    file the receipt records, at its digest, and nothing else."""
    version, release_id = receipt["version"], receipt.get("github_release_id")
    if release_id is None or "artifacts" not in receipt:
        raise ReleaseError(f"the release receipt records no candidate draft; {_rerun(version, 'candidate')}")
    held = _checked_assets(_held_draft(version, release_id), receipt["artifacts"], version)
    missing = sorted(receipt["artifacts"].keys() - held.keys())
    if missing:
        raise ReleaseError(f"the draft v{version} lacks {', '.join(missing)}; {_rerun(version, 'candidate')}")


def _pending(receipt: dict) -> list:
    value = receipt.get("pending", [])
    if not isinstance(value, list) or not all(isinstance(key, str) for key in value):
        raise ReleaseError("release receipt pending actions must be a list of names")
    return value


def _clear_pending(root: Path, receipt: dict, key: str) -> None:
    receipt["pending"] = [name for name in _pending(receipt) if name != key]
    _write_receipt(root, receipt)


def _record_publication(root: Path, receipt: dict, key: str) -> None:
    if key == "push":
        receipt["push_confirmed"] = receipt["head"]
    _clear_pending(root, receipt, key)


def _attempt(root: Path, command: tuple, env: dict | None = None) -> Exception | None:
    """Run one command; the failure, or None. `env` adds variables to the child's."""
    try:
        _execute(command, root, False, **({"env": env} if env else {}))
    except (subprocess.CalledProcessError, OSError) as exc:
        return exc
    return None


def _settled(confirm: Callable, pause: Callable = time.sleep, attempts: int = READBACK_ATTEMPTS) -> bool:
    """Read a just-written surface until it answers, or give up.

    PyPI's version JSON and GitHub's release API both take seconds to serve what
    was just uploaded, so the first read after a publish usually misses. Re-reading
    is free and republishes nothing, and the alternative is what the 0.7.2 release
    did: record the action as unconfirmed and stop, once per artifact, six times.
    The pre-check before the command is deliberately not retried, because there the
    honest answer is usually no."""
    for attempt in range(attempts):
        if confirm():
            return True
        if attempt + 1 < attempts:
            pause(READBACK_PAUSE)
    return False


def _publish_action(root: Path, receipt: dict, key: str, command: tuple, confirm: Callable) -> None:
    if confirm():
        _record_publication(root, receipt, key)
        return
    if key in _pending(receipt):
        raise ReleaseError(f"{key}: prior publication is still unconfirmed; see tools/release/README.md for recovery")
    _guard_publish(root, receipt["version"])
    _local_artifacts(root, receipt)
    receipt["pending"] = [*_pending(receipt), key]
    _write_receipt(root, receipt)
    failure = _attempt(root, command)
    if not _settled(confirm):
        raise ReleaseError(f"{key}: publication outcome is unconfirmed; rerun only after remote readback settles")
    _record_publication(root, receipt, key)
    if failure:
        raise ReleaseError(f"{key}: command failed but publication is confirmed; rerun stage2b to continue") from failure


def _pushed(root: Path, receipt: dict) -> bool:
    tag = f"refs/tags/v{receipt['version']}"
    text = _git(root, "ls-remote", "origin", "refs/heads/main", tag, tag + "^{}")
    refs = dict(line.split()[::-1] for line in text.splitlines())
    target = refs.get(tag + "^{}", refs.get(tag))
    if target is not None and target != receipt["head"]:
        raise ReleaseError("remote release tag points to another commit")
    main = refs.get("refs/heads/main")
    published = receipt.get("push_confirmed") == receipt["head"]
    return target == receipt["head"] and (main == receipt["head"] or published)


def _publish_push(root: Path, receipt: dict) -> None:
    command = ("git", "push", "-q", "origin", "main", f"v{receipt['version']}")
    _publish_action(root, receipt, "push", command, lambda: _pushed(root, receipt))


def _publish_files(root: Path, receipt: dict, surface: str) -> None:
    prefix = _upload_prefix(surface, receipt["version"])
    for name in sorted(receipt["artifacts"]):
        command = (*prefix, f"{RELEASE_DIST}/{name}")
        _publish_action(root, receipt, f"{surface}:{name}", command,
                        lambda: _file_confirmed(receipt, surface, name))


def _push_release(root: Path, receipt: dict) -> None:
    """main and the tag, once the candidate's draft and npm tarball still hold
    the judged bytes."""
    _candidate_draft(receipt)
    _npm_tarball(root, receipt)
    _publish_push(root, receipt)


def _draft_published(receipt: dict) -> bool:
    """Whether GitHub serves the candidate's draft as the published vVERSION with
    every recorded file. Another release published under the tag refuses."""
    data = _github_release(receipt["version"])
    if data is None:
        return False
    if data.get("id") != receipt["github_release_id"]:
        raise ReleaseError(f"GitHub's published v{receipt['version']} is release {data.get('id')}, "
                           f"not the candidate's draft {receipt['github_release_id']}")
    return all(_file_confirmed(receipt, "github", name) for name in sorted(receipt["artifacts"]))


def _publish_github(root: Path, receipt: dict, step: Step) -> None:
    """Publish the draft the candidate stage made; nothing is uploaded here."""
    _publish_action(root, receipt, "github:publish", step.commands[0], lambda: _draft_published(receipt))


def _drop_branch(root: Path, receipt: dict, step: Step) -> None:
    """The scratch branch goes once the draft is published; a branch already gone is done."""
    if _git(root, "ls-remote", "origin", f"refs/heads/{deploy_branch(receipt['version'])}"):
        _run_or_untag(step, root, receipt["version"], False)


def _publish_plugin(root: Path, receipt: dict, step: Step) -> None:
    if receipt.get("plugin_updated") is True:
        return
    _run_or_untag(step, root, receipt["version"], False)
    receipt["plugin_updated"] = True
    _write_receipt(root, receipt)


def _pages_state(root: Path, receipt: dict) -> str:
    """The newest build's status when its commit carries the release head, else
    "other commit". Carries, not equals: main moves on right after a release and
    Pages builds the tip, so an equality test told a 0.7.3 rerun the site was at
    another commit while `verify` (the same ancestry test) printed the row ok."""
    data = _remote_json(f"https://api.github.com/repos/{REPO_SLUG}/pages/builds/latest", absent=True)
    if data is None:
        return "absent"
    if not isinstance(data.get("commit"), str) or data.get("status") not in ("built", "building", "queued", "errored"):
        raise ReleaseError("cannot confirm Pages build commit and status")
    if not _contains(root, receipt["head"], data["commit"]):
        return "other commit"
    return data["status"]


def _pages_built(root: Path, receipt: dict) -> bool:
    status = _pages_state(root, receipt)
    if status in ("building", "queued"):
        raise ReleaseError("Pages build is pending at this commit; wait, then rerun stage2b")
    return status == "built"


def _publish_pages(root: Path, receipt: dict, step: Step) -> None:
    if _pages_state(root, receipt) == "errored":
        _clear_pending(root, receipt, "pages")
    _publish_action(root, receipt, "pages", step.commands[0], lambda: _pages_built(root, receipt))


def _publish_step(step: Step, root: Path, receipt: dict) -> None:
    handlers = {"push": lambda: _push_release(root, receipt),
                "pypi": lambda: _publish_files(root, receipt, "pypi"),
                "npm": lambda: _publish_npm(root, receipt, step),
                "github release": lambda: _publish_github(root, receipt, step),
                "branch delete": lambda: _drop_branch(root, receipt, step),
                "plugin": lambda: _publish_plugin(root, receipt, step),
                "pages": lambda: _publish_pages(root, receipt, step)}
    handlers[step.name]()


def _execute(command: tuple, root: Path, dry_run: bool, env: dict | None = None,
             capture: bool = False) -> bytes | None:
    """Run one release command with the console's stdio; `capture` keeps its
    stdout and returns it instead."""
    print(f"$ {subprocess.list2cmdline(command)}")
    if dry_run:
        return None
    done = subprocess.run(_arguments(command, root), cwd=root, check=True, env={**_child_env(), **(env or {})},
                          stdout=subprocess.PIPE if capture else None)
    return done.stdout if capture else None


def _stage1_files(root: Path) -> None:
    changed = _git(root, "diff", "--name-only", "HEAD", "-z").split("\0")
    untracked = _git(root, "ls-files", "--others", "--exclude-standard", "-z").split("\0")
    unexpected = (set(changed) | set(untracked)) - set(RELEASE_FILES) - {""}
    if unexpected:
        raise ReleaseError("unexpected release edits: " + ", ".join(sorted(unexpected)))


def _run_step(step: Step, root: Path, dry_run: bool) -> None:
    if not step.commands:
        print(f"{step.name} is a manual step: {step.note}")
    for command in step.commands:
        if step.stage == "stage1" and not dry_run:
            _stage1_files(root)
        _execute(command, root, dry_run)


def _run_or_untag(step: Step, root: Path, version: str, dry_run: bool,
                  head: str = "") -> None:
    """A red contract run deletes the tag it just made, so the tree never
    carries a tag the contracts refused."""
    try:
        _run_step(step, root, dry_run)
    except subprocess.CalledProcessError as exc:
        if step.name == "contracts":
            subprocess.run(["git", "update-ref", "-d", f"refs/tags/v{version}", head], cwd=root,
                           env=_child_env())
        raise ReleaseError(f"{step.name} failed: {exc}") from exc


def _marks(root: Path) -> bytes | None:
    path = root / RATCHET_FILE
    return path.read_bytes() if path.is_file() else None


def _put_back_marks(root: Path, marks: bytes | None) -> None:
    path = root / RATCHET_FILE
    if marks is None:
        path.unlink(missing_ok=True)
    else:
        path.write_bytes(marks)


def _save_marks(root: Path, version: str, marks: bytes) -> str:
    saved = f".crapkit/release-marks-{version}.tsv"
    (root / saved).write_bytes(marks)
    return saved


def _marks_stop(version: str, run: int, saved: str) -> str:
    """The refusal, with the commands that carry the computed marks into the
    release commit. `git add` comes first because `git commit -- PATH` refuses a
    marks file the release commit does not track yet."""
    return NL.join((
        f"verify, seed and prune change {RATCHET_FILE} against verify run {run}, so the release "
        f"commit lacks marks its own tree earns. The committed file is back in place and the "
        f"computed one is saved at {saved}. Carry it into the release commit:",
        f"    $ git tag -d v{version}",
        f"    $ cp {saved} {RATCHET_FILE}",
        f"    $ git add -- {RATCHET_FILE}",
        "    $ git commit --amend --no-edit",
        f"then rerun `release.py run stage2a {version}`, `release.py run candidate {version}` "
        f"and `release.py run verify {version}`"))


def _check_ratchet(step: Step, root: Path, receipt: dict, before: int, committed: bytes | None) -> None:
    """Stage 1 once ran a full coverage lane only to feed `ratchet seed` and
    `ratchet prune`, and the verify stage then ran the same lane again. The verify
    run is that lane at the tagged tree, so seed and prune now work from it.

    `committed` is the marks file as the stage found it, read before the verify:
    a green verify already tightens and drops marks, so a read taken after it
    would miss that change. Any change by verify, seed or prune stops the release,
    because the release commit must carry the marks. The committed bytes go back
    either way, and the computed ones wait under .crapkit/ for the operator."""
    try:
        run = _passing_run(root, receipt["head"], before)
        _run_or_untag(step, root, receipt["version"], False)
        computed = _marks(root)
    finally:
        _put_back_marks(root, committed)
    if computed != committed:
        saved = _save_marks(root, receipt["version"], computed)
        raise ReleaseError(_marks_stop(receipt["version"], run, saved))


def _remote_handler(name: str) -> Callable:
    """The step that runs a workflow on GitHub and reuses a run under its key."""
    return {"accuracy": _run_accuracy, "deploy": _run_deploy, "published": _run_published}[name]


def _stage_step(step: Step, root: Path, version: str, receipt: dict, before: int,
                marks: bytes | None = None) -> None:
    if step.stage == "stage2b":
        _publish_step(step, root, receipt)
    elif step.stage == "candidate":
        _candidate_step(step, root, receipt)
    elif step.name in ("accuracy", "deploy", "published"):
        _remote_handler(step.name)(step, root, version, receipt)
    elif step.name == "ratchet":
        _check_ratchet(step, root, receipt, before, marks)
    else:
        _run_or_untag(step, root, version, False, receipt.get("head", ""))


def _run_guarded(stage: str, steps: list, version: str, root: Path) -> None:
    receipt = _preflight(stage, root, version)
    before, marks = 0, None
    if stage == "verify":
        # The guard proved a clean tree, so these are HEAD's committed marks.
        before, marks = _last_run(root), _marks(root)
        receipt.pop("verify_run", None)
        _write_receipt(root, receipt)
    for step in steps:
        _stage_step(step, root, version, receipt, before, marks)
    _finish_stage(stage, root, version, receipt, before)


def _stage_steps(stage: str, version: str) -> list:
    """The plan's steps for one stage. The refusal names the stages from the plan,
    so a stage the plan gains is one the refusal lists."""
    chain = plan(version)
    steps = [s for s in chain if s.stage == stage]
    if not steps:
        stages = ", ".join(dict.fromkeys(s.stage for s in chain))
        raise ReleaseError(f"no stage {stage!r}; stages: {stages}")
    return steps


def run(stage: str, version: str, root: Path, *, dry_run: bool = False) -> None:
    """Check repository proof, then execute a stage; a dry run only prints it."""
    root = root.resolve()
    steps = _stage_steps(stage, version)
    if dry_run:
        for step in steps:
            _run_step(step, root, True)
        return
    _run_guarded(stage, steps, version, root)


# --- the CLI ----------------------------------------------------------------------------

def _print_rows(rows: list) -> bool:
    width = max(len(r.surface) for r in rows)
    for r in rows:
        mark = "ok  " if r.ok else "MISMATCH"
        print(f"{mark:9}{r.surface:<{width}}  expected {r.expected}  observed {r.observed}")
    return all(r.ok for r in rows)


def _print_plan(version: str) -> None:
    for step in plan(version):
        tail = "  [background]" if step.background else ""
        print(f"[{step.stage}] {step.name}{tail}")
        for command in step.commands:
            print(f"    $ {subprocess.list2cmdline(command)}")
        if step.note:
            print(f"    note: {step.note}")


# From 3.14 argparse colours help and usage, into a pipe too when FORCE_COLOR is
# set. Older argparse has no `color` keyword.
PLAIN_HELP = {"color": False} if sys.version_info >= (3, 14) else {}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="release.py", description=__doc__.splitlines()[0],
                                     **PLAIN_HELP)
    parser.add_argument("action", choices=tuple(ACTIONS))
    parser.add_argument("target", nargs="?", help="the version to release; for `run`, the stage")
    parser.add_argument("version", nargs="?", help="for `run`: the version")
    parser.add_argument("--repo", default=".")
    parser.add_argument("--date", help="the changelog date `bump` writes (default: today)")
    parser.add_argument("--dry-run", action="store_true", help="print the commands, run nothing")
    return parser


def _cmd_check(root: Path, version: str, args: argparse.Namespace) -> int:
    report = check(root, version)
    problems = report.problems + preflight() + deploy_preflight(root) + retro_preflight(root) + npm_preflight(root)
    print(NL.join(problems) or f"ok: every surface at {report.current}, {version} next")
    return 1 if problems else 0


def _cmd_bump(root: Path, version: str, args: argparse.Namespace) -> int:
    said = "would bump" if args.dry_run else "bumped"
    print(NL.join(f"{said} {path}" for path in bump(root, version, date=args.date, dry_run=args.dry_run)))
    return 0


def _cmd_notes(root: Path, version: str, args: argparse.Namespace) -> int:
    """The release body, as UTF-8 whatever the console's code page: under a
    cp1252 stdout the first CJK character in a section ended the preview with
    UnicodeEncodeError and an empty file. Stage 2b writes its notes file as UTF-8."""
    sys.stdout.reconfigure(encoding="utf-8")
    print(notes(root, version), end="")
    return 0


def _cmd_verify(root: Path, version: str, args: argparse.Namespace) -> int:
    return 0 if _print_rows(verify(root, version)) else 1


def _cmd_plan(root: Path, version: str, args: argparse.Namespace) -> int:
    _print_plan(version)
    return 0


def _cmd_run(root: Path, version: str, args: argparse.Namespace) -> int:
    run(args.target, version, root, dry_run=args.dry_run)
    return 0


ACTIONS = {"check": _cmd_check, "bump": _cmd_bump, "notes": _cmd_notes,
           "verify": _cmd_verify, "plan": _cmd_plan, "run": _cmd_run}


def main(argv: list | None = None) -> int:
    args = _parser().parse_args(argv)
    version = args.version if args.action == "run" else args.target
    if not version:
        print("release.py: the version to release is an argument, never inferred", file=sys.stderr)
        return 2
    root = Path(args.repo).resolve()
    try:
        return ACTIONS[args.action](root, version, args)
    except ReleaseError as exc:
        print(f"release.py: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
