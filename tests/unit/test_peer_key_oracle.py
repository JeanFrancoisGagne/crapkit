"""`doctor.peer_key`, the part of vitest's version the provider spec pins.

The provider FAIL quotes `npm i -D "@vitest/coverage-v8@<key>"`, and npm reads
that key as a caret range: `5` is >=5.0.0 <6.0.0, and below 1.0 a caret holds
the minor, so 0.34.6 needs `0.34`. A wrong key is an install line npm refuses
with ERESOLVE, or one that resolves a provider for another vitest.

Three independent checks: a hand table, npm's own bundled semver as oracle
over that table and 200 generated versions (skipped with a named reason where
node or npm's semver is absent), and the deploy replay, where npm resolves the
printed spec offline and coverage then exits 0 (tests/deploy/test_fresh_start.py,
lin-uvtool-ts-quickstart and win-ts-quickstart).
"""
from __future__ import annotations

import json
import os
import random
import shutil
from pathlib import Path

import pytest

import hang_guard
from crapkit.doctor import peer_key

HAND = [
    ("0.34.6", "0.34"),
    ("1.6.0", "1"),
    ("3.2.4", "3"),
    ("5.0.1", "5"),
    ("5.0.0-beta.3", "5"),
    ("5.0.1+build", "5"),
    ("", None),
    ("latest", None),
    (None, None),
]


@pytest.mark.parametrize("version, key", HAND, ids=[repr(v) for v, _ in HAND])
def test_peer_key_on_the_hand_table(version, key):
    assert peer_key(version) == key


def _generated(count: int = 200) -> list[str]:
    """Versions npm accepts and versions it refuses, from one fixed seed: leading
    zeros, prereleases, build tags, a `v`, a `=`, spaces, two parts and four."""
    rng = random.Random(20261005)
    number = lambda: rng.choice(["0", "1", "2", "5", "10", "34", "01", "007", str(rng.randint(0, 999))])  # noqa: E731
    ident = lambda: rng.choice(["alpha", "beta", "rc", "0", "1", "01", "x-y", "3a", "-", "a.b"])  # noqa: E731
    versions = []
    for _ in range(count):
        core = ".".join(number() for _ in range(rng.choice([2, 3, 3, 3, 3, 4])))
        if rng.random() < 0.3:
            core += "-" + ".".join(ident() for _ in range(rng.randint(1, 2)))
        if rng.random() < 0.2:
            core += "+" + rng.choice(["build", "001", "sha.5114f85", "x_y"])
        versions.append(rng.choice(["", "", "", "v", "=", " "]) + core + rng.choice(["", "", "", " "]))
    return versions


# Asked of npm's semver, the one npm reads the spec with: valid, then major and minor.
_ORACLE_JS = r"""
const semver = require(process.argv[1]);
const versions = JSON.parse(require("fs").readFileSync(0, "utf8"));
console.log(JSON.stringify(versions.map((v) => {
  const ok = typeof v === "string" ? semver.valid(v) : null;
  if (ok === null) return null;
  return semver.major(ok) === 0 ? `0.${semver.minor(ok)}` : `${semver.major(ok)}`;
})));
"""


def _npm_semver(node: str) -> Path | None:
    """npm's bundled semver beside the node on PATH: lib/node_modules/npm on
    POSIX installs, node_modules/npm beside node.exe on Windows."""
    home = Path(os.path.realpath(node)).parent
    for npm in (home.parent / "lib" / "node_modules" / "npm", home / "node_modules" / "npm"):
        semver = npm / "node_modules" / "semver"
        if (semver / "package.json").is_file():
            return semver
    return None


def _oracle(versions: list) -> list:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not on PATH, so npm's semver cannot be asked")
    semver = _npm_semver(node)
    if semver is None:
        pytest.skip(f"no npm with a bundled semver sits beside {node}")
    done = hang_guard.run([node, "-e", _ORACLE_JS, str(semver)], input=json.dumps(versions),
                          text=True, encoding="utf-8")
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_peer_key_agrees_with_npms_semver():
    versions = [version for version, _ in HAND] + _generated()

    answers = _oracle(versions)

    assert len(answers) == len(versions)
    assert [(v, peer_key(v)) for v in versions] == list(zip(versions, answers))


def test_the_generated_versions_hold_both_answers():
    """The 200 versions are worth asking only while they hold keys and refusals,
    and the refusals hold more than one way to be refused."""
    keys = [peer_key(version) for version in _generated()]

    assert len({key for key in keys if key}) > 3
    assert keys.count(None) > 20 and len(keys) - keys.count(None) > 20

