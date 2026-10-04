"""The npm package: `npm i -D crapkit`, then `npx crapkit`, on the candidate.

The `crapkit` package on npm holds no Python and no copy of crapkit. Its one
bin runs `uvx --from crapkit==<its own version> crapkit <args>`, so the version
in package.json and the lockfile is the PyPI release that runs. The staged tree
carries npm/ stamped through release.py's SURFACES at the candidate's version,
and the sandbox's uv resolves crapkit only from the wheelhouse that holds the
candidate's wheel. Each cell packs npm/ from the staged tree as the release's
candidate stage packs it, installs the tarball into a vitest repo the way a
TypeScript team adds a dev dependency, and runs crapkit through npx: its
version, then init.

The repo's path holds a space and non-ASCII letters, so the bin's own path does
too: npm puts it under the repo's node_modules.
"""
from __future__ import annotations

import json
from pathlib import Path

from kit import repos
from kit.cells import cell

PACKET = "release-bytes-09"
CHANNEL = "npm package (npx)"
SCENARIO = ("fresh: npm/ packed from the staged tree, npm i -D of the tarball in a vitest repo whose path holds "
            "a space and non-ASCII letters, offline; npx crapkit --version, npx crapkit init")
USE_CASES = "TypeScript team install, npx start"
OFFLINE = ["--offline", "--no-audit", "--no-fund"]


def _packed(box, candidate) -> Path:
    """npm/ from the staged tree, packed once into a directory of its own."""
    out = box.root / "npm-pack"
    out.mkdir()
    box.run(["npm", "pack", str(candidate.staged / "npm"), "--pack-destination", str(out)], expect=0)
    return out / f"crapkit-{candidate.version}.tgz"


def npx_start(box, templates, candidate) -> tuple[Path, object, object]:
    """The tarball in a vitest repo's devDependencies, then npx's two commands."""
    tarball = _packed(box, candidate)
    repo = repos.checkout(box, "ts-vitest-only", cache=templates, repo_name="npx répo é")
    box.run(["npm", "ci", "--ignore-scripts", *OFFLINE], cwd=repo, expect=0)
    box.run(["npm", "install", "--save-dev", *OFFLINE, str(tarball)], cwd=repo, expect=0)
    version = box.run(["npx", "--no-install", "crapkit", "--version"], cwd=repo, expect=0)
    init = box.run(["npx", "--no-install", "crapkit", "init"], cwd=repo, expect=0)
    return repo, version, init


def _assert_the_pinned_release_ran(repo: Path, version, init, candidate) -> None:
    package = json.loads((repo / "package.json").read_text(encoding="utf-8"))
    installed = json.loads((repo / "node_modules" / "crapkit" / "package.json").read_text(encoding="utf-8"))

    assert package["devDependencies"]["crapkit"].startswith("file:")
    assert installed["version"] == candidate.version and "dependencies" not in installed
    assert version.stdout.strip() == f"crapkit {candidate.version}"
    assert "wrote crapkit.toml" in init.stdout and (repo / "crapkit.toml").is_file()


@cell("lin-npx-start", channel=CHANNEL, harness="none (node)", scenario=SCENARIO, use_cases=USE_CASES,
      os="linux", image="core", cadence="push")
def test_npx_runs_the_candidate_from_a_packed_npm_package(box, templates, candidate):
    repo, version, init = npx_start(box, templates, candidate)

    _assert_the_pinned_release_ran(repo, version, init, candidate)


@cell("win-npx-start", channel=CHANNEL, harness="none (node via npx.cmd)", scenario=SCENARIO, use_cases=USE_CASES,
      os="windows", image=None, cadence="push")
def test_on_windows_npx_runs_the_candidate_from_a_packed_npm_package(box, templates, candidate):
    """The bin spawns uvx.exe with no shell, from under a path cmd.exe would
    split at the space."""
    repo, version, init = npx_start(box, templates, candidate)

    _assert_the_pinned_release_ran(repo, version, init, candidate)
