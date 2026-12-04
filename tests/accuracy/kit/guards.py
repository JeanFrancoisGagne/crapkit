"""Session guards the accuracy conftest applies to every test under tests/accuracy.

- A test never writes under tests/accuracy: fixtures, probes, recordings and
  goldens are expected values, and a test that rewrites one grades itself.
  snapshot() records every file's size and mtime when the session starts, and
  the session fails naming each file that appeared, vanished or changed.
- A test never skips, except a native producer rerun whose pinned toolchain is
  absent or at another version (skip_missing_producer, D-249). A missing oracle
  fails (kit.oracles), and a test outside the running tier is deselected
  (kit.tiers), so any other skip can only hide a check.
- The only xfail is a rulings row's: strict, and raising RulingDefect
  (kit.rulings.applies).
"""
from __future__ import annotations

from collections.abc import Mapping
import os
from pathlib import Path

import pytest

SKIPPED = ("__pycache__",)
# test_kit_guards points the write guard at a directory of its own, so its
# probe never writes into the tree a concurrent session is guarding.
ROOT_ENV = "CRAPKIT_ACCURACY_GUARD_ROOT"
# Fixed prefix for the one skip skip_problem allows (D-249): a native producer
# rerun naming the missing tool and version after the prefix.
PRODUCER_SKIP_PREFIX = "producer toolchain missing: "
SKIP_EXCEPTION = pytest.skip.Exception


def guarded_root(default: Path, environ: Mapping[str, str] = os.environ) -> Path:
    """The tree the write guard watches: tests/accuracy, unless a probe session says."""
    return Path(environ.get(ROOT_ENV) or default)


def _kept(path: Path, root: Path) -> bool:
    parts = path.relative_to(root).parts
    return path.is_file() and not any(part in SKIPPED for part in parts)


def snapshot(root: Path) -> dict[str, tuple[int, int]]:
    """{posix path under root: (size, mtime_ns)} for every file but bytecode caches."""
    files = (path for path in root.rglob("*") if _kept(path, root))
    return {path.relative_to(root).as_posix(): _stamp(path) for path in files}


def _stamp(path: Path) -> tuple[int, int]:
    stat = path.stat()
    return stat.st_size, stat.st_mtime_ns


def changed(before: dict, after: dict) -> list[str]:
    """Every path added, removed or rewritten between two snapshots."""
    return sorted(path for path in {*before, *after} if before.get(path) != after.get(path))


def skip_missing_producer(reason: str) -> None:
    """Skip a native producer rerun whose pinned toolchain is absent or at another version (D-249).

    Every other skip under tests/accuracy still fails: only a non-empty reason
    naming the missing tool and version passes through this helper, and
    test_kit_contract.py keeps pytest.skip inside kit/guards.py.
    """
    detail = reason.strip()
    if not detail:
        raise ValueError("a missing-producer skip must name the missing tool and version")
    pytest.skip(f"{PRODUCER_SKIP_PREFIX}{detail}")


def _is_producer_skip(reason: str) -> bool:
    """Whether a skip reason came from skip_missing_producer with a non-empty detail."""
    text = reason.removeprefix("Skipped: ")
    return (text.startswith(PRODUCER_SKIP_PREFIX)
            and bool(text[len(PRODUCER_SKIP_PREFIX):].strip()))


def skip_problem(skipped: bool, wasxfail: bool, reason: str = "") -> str | None:
    if skipped and not wasxfail and not _is_producer_skip(reason):
        return ("tests/accuracy never skips: a missing tool fails through kit.oracles, a "
                "test outside the tier is deselected by its marker, and an absent native "
                "producer rerun skips through kit.guards.skip_missing_producer")
    return None


def _is_ruling(mark) -> bool:
    from .rulings import RulingDefect
    return mark.kwargs.get("strict") is True and mark.kwargs.get("raises") is RulingDefect


def xfail_problem(marks) -> str | None:
    """A problem when any xfail mark did not come from kit.rulings.applies()."""
    if all(map(_is_ruling, marks)):
        return None
    return ("the only xfail under tests/accuracy is a rulings row's: decorate the test with "
            "kit.rulings.applies(<ruling id>)")
