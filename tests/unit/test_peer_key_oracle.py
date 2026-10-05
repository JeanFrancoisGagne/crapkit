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

doctor's major-mismatch WARN compares two keys, and that compare has its own
three: the pair table in tests/unit/test_doctor_node_provider.py, npm's caret
over pairs below, and the deploy cell lin-ts-provider-mismatch, which installs
a real 4.x provider beside vitest 5 from the offline cache.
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


# --- the pair compare doctor's major-mismatch WARN makes (mission-9-04) ----------------
#
# doctor WARNs when a provider's key is not vitest's. npm answers the same
# question with the provider's peer range: vitest satisfies ^<the provider's key
# written as its lowest version>, 5.0.0-0 or 0.34.0-0, prereleases included.

PAIRS = [("5.0.1", "4.1.0"), ("5.0.1", "5.2.0"), ("0.34.6", "0.33.0"), ("0.34.1", "0.34.6"),
         ("5.0.0-beta.1", "5.0.1"), ("5.0.1", "6.0.0-beta.1"), ("1.6.0", "0.34.6")]

_PAIR_ORACLE_JS = r"""
const semver = require(process.argv[1]);
const pairs = JSON.parse(require("fs").readFileSync(0, "utf8"));
const lowest = (v) => semver.major(v) === 0 ? `0.${semver.minor(v)}.0-0` : `${semver.major(v)}.0.0-0`;
console.log(JSON.stringify(pairs.map(([a, b]) =>
  semver.satisfies(a, "^" + lowest(b), {includePrerelease: true}))));
"""


def _generated_pairs(count: int = 200) -> list[tuple[str, str]]:
    """Valid versions with majors 0 to 6, from one fixed seed, prereleases
    included. Under major 0 the minor starts at 1: no provider exists at 0.0.x,
    and npm's caret pins 0.0.x by its patch, a key peer_key does not model."""
    rng = random.Random(20261006)

    def line() -> tuple[int, int]:
        major = rng.randint(0, 6)
        return major, rng.randint(1, 5) if major == 0 else rng.randint(0, 3)

    def version(major: int, minor: int) -> str:
        tail = rng.choice(["", "", "", "-beta.1", "-rc.2", "-0", "-alpha"])
        return f"{major}.{minor}.{rng.randint(0, 12)}{tail}"

    pairs = []
    for _ in range(count):
        first = line()
        # Half the pairs share a release line, so both answers occur often.
        second = first if rng.random() < 0.5 else line()
        pairs.append((version(*first), version(*second)))
    return pairs


def _pair_oracle(pairs: list[tuple[str, str]]) -> list[bool]:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not on PATH, so npm's semver cannot be asked")
    semver = _npm_semver(node)
    if semver is None:
        pytest.skip(f"no npm with a bundled semver sits beside {node}")
    done = hang_guard.run([node, "-e", _PAIR_ORACLE_JS, str(semver)], input=json.dumps(pairs),
                          text=True, encoding="utf-8")
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_two_keys_match_exactly_when_npms_caret_admits_the_pair():
    pairs = PAIRS + _generated_pairs()

    answers = _pair_oracle(pairs)

    assert len(answers) == len(pairs)
    assert [(a, b, peer_key(a) == peer_key(b)) for a, b in pairs] == [(a, b, ok) for (a, b), ok in zip(pairs, answers)]


def test_the_generated_pairs_hold_both_answers():
    """200 pairs are worth asking only while matches and mismatches both occur,
    under major 0 and above it."""
    same = [peer_key(a) == peer_key(b) for a, b in _generated_pairs()]
    zeros = [peer_key(a) == peer_key(b) for a, b in _generated_pairs() if a.startswith("0.")]

    assert same.count(True) > 20 and same.count(False) > 20
    assert False in zeros


def test_the_generated_versions_hold_both_answers():
    """The 200 versions are worth asking only while they hold keys and refusals,
    and the refusals hold more than one way to be refused."""
    keys = [peer_key(version) for version in _generated()]

    assert len({key for key in keys if key}) > 3
    assert keys.count(None) > 20 and len(keys) - keys.count(None) > 20

