"""The gate module's hand table: which changed functions a gate judges, and the pardon.

One row per rule, each read through `gate.judge`. Below the table, two
differentials hold verify's gate to the 0.8.1 tree's: an exhaustive grid that
runs everywhere, and a hypothesis search over (ccn, cov, mark, spans) where
hypothesis is installed (the accuracy extras). Both compare
`verify.evaluate(...).gate_violations`, which now judges through the gate, with
a frozen copy of 0.8.1's `verify._gate_violations`, kept here for this slot.

The case builder is this module's public part: gate-group-07 and gate-group-08
import `fn`, `changed`, `unread`, `claimed`, `Marks` and `judged` to build their
adapters' mapping cases.

    result, marks = judged(changed("src/a.py", fn(low=8, high=72)), marks={("src/a.py", "f( x )"): 8.0})
"""
from __future__ import annotations

import itertools
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from fractions import Fraction
from typing import NamedTuple

import pytest

from crapkit import gate
from crapkit.errors import ToolError
from crapkit.keys import MarkIndex, key_names, key_of
from crapkit.ratchet import RatchetEntry
from crapkit.score import CRAP_PLACES, ScoredRow, crap, over_ceiling
from crapkit.verify import GateViolation, evaluate

CEILING = 6
NAME = "f( x )"
PATH = "src/a.py"


# --- the case builder -------------------------------------------------------------

def fn(name: str = NAME, start: int = 1, end: int = 9, *, low: float = 10.0, high: float | None = None,
       scope: str = "src", occurrence: int = 0, record=None) -> gate.Function:
    """One function the gate may judge. `high` defaults to `low`: the exact CRAP."""
    return gate.Function(name, start, end, gate.CrapBound(low, low if high is None else high),
                         scope, occurrence, record)


def changed(path: str, *functions: gate.Function, spans=gate.WHOLE) -> gate.ChangedFile:
    """A changed file holding these functions; WHOLE spans judge every one."""
    return gate.ChangedFile(path, spans, tuple(functions))


def unread(path: str = "src/b.ts", reason: str = "src/b.ts:12: arrow refused", *, spans=gate.WHOLE,
           dirty: bool = False) -> gate.ChangedFile:
    """A file no reader could read; spans () is one the change never touched."""
    return gate.ChangedFile(path, spans, gate.Unread(path, reason, dirty))


def claimed(path: str = "src/caf\udce9.py", scope: str = "src", *, spans=(),
            dirty: bool = False) -> gate.ChangedFile:
    """A file a scope takes whose name is not UTF-8, in git's surrogateescape spelling."""
    return gate.ChangedFile(path, spans, gate.UnreadableName(path, scope, dirty))


class _Mark(NamedTuple):
    path: str
    long_name: str
    crap: float


@dataclass
class Marks:
    """The marks callable: a MarkIndex over {(path, key name): mark}, counting its calls."""
    marks: Mapping[tuple[str, str], float] = field(default_factory=dict)
    calls: int = 0

    def __call__(self) -> MarkIndex:
        self.calls += 1
        return MarkIndex(_Mark(path, name, mark) for (path, name), mark in self.marks.items())


def judged(*changes: gate.ChangedFile, ceiling: int | Mapping[str, int] = CEILING,
           marks: Mapping[tuple[str, str], float] | None = None) -> tuple[gate.GateResult, Marks]:
    """The gate's result on these changes, and the marks callable it was handed.
    `ceiling` is one ceiling for every scope, or each scope's."""
    ceilings = ceiling.__getitem__ if isinstance(ceiling, Mapping) else (lambda scope: ceiling)
    fetch = Marks(marks or {})
    return gate.judge(changes, ceilings, fetch), fetch


def names(found) -> list[str]:
    return [finding.key_name for finding in found]


# --- touch -------------------------------------------------------------------------













# --- the pardon ----------------------------------------------------------------------

def _pardon(low: float, high: float, mark: float) -> gate.GateResult:
    result, _ = judged(changed(PATH, fn(low=low, high=high)), marks={(PATH, NAME): mark})
    return result
















# --- twin keys --------------------------------------------------------------------------









# --- unread files and unreadable names ----------------------------------------------------











# --- the differential against 0.8.1's verify gate ---------------------------------------
# A frozen copy of the 0.8.1 tree's verify._gate_violations and the helpers it
# called, for this slot only. One mark per key: 0.8.1 kept the last of two
# marks under one key, which gate-group-02 changed on purpose to the first.

def _touched_081(row, ranges):
    spans = ranges.get(row.path)
    if not spans:
        return False
    return any(not (hi < row.start or lo > row.end) for lo, hi in spans)


def _ceiling_081(row, target, scope_targets):
    return (scope_targets or {}).get(row.scope, target)


def _within_mark_081(row, key, marks):
    mark = marks.get(key)
    return mark is not None and round(row.crap, 4) <= mark


def _worst_first_081(row):
    return -round(row.crap, CRAP_PLACES), row.path, row.start


def _gate_violations_081(fresh, changed_ranges, target, scope_targets, dirty, ratchet):
    names_ = key_names(fresh)
    marks = {(e.path, e.long_name): e.crap for e in ratchet}
    found = [
        GateViolation(r.path, r.long_name, r.start, r.ccn, r.cov, r.crap, r.remedy,
                      r.path in dirty, key_of(names_, r)[1])
        for r in fresh
        if over_ceiling(r.crap, _ceiling_081(r, target, scope_targets)) and _touched_081(r, changed_ranges)
        and not _within_mark_081(r, key_of(names_, r), marks)
    ]
    found.sort(key=_worst_first_081)
    return found


def _row(path: str, name: str, start: int, ccn: int, cov: float, scope: str = "src") -> ScoredRow:
    score = crap(ccn, cov)
    return ScoredRow(scope, path, name, start, start + 4, ccn, ccn, ccn, 5, 1, 1, cov, "measured", score,
                     "decompose" if ccn > CEILING else "add-tests", occurrence=1)


def _differential(rows, ranges, marks, dirty=frozenset(), scope_targets=None) -> list[GateViolation]:
    """verify's gate violations through the gate, held equal to 0.8.1's, order included."""
    ratchet = [RatchetEntry(path, name, mark) for (path, name), mark in marks.items()]
    through_gate = evaluate(fresh=rows, changed_ranges=ranges, ratchet=ratchet, baseline_failures=set(),
                            fresh_failures=set(), target=CEILING, scope_targets=scope_targets,
                            dirty_paths=set(dirty)).gate_violations

    assert through_gate == _gate_violations_081(rows, ranges, CEILING, scope_targets, set(dirty), ratchet)
    return through_gate


COVS = [Fraction(k, 6) for k in range(7)]
CCNS = [1, 2, 3, 5, 6, 7, 9, 13]
# The first function spans lines 1-5 and its twin 20-24.
SPANS = {"no-change": {}, "empty": {PATH: []}, "def-line": {PATH: [(1, 1)]}, "last-line": {PATH: [(5, 5)]},
         "between": {PATH: [(6, 19)]}, "twin-last-line": {PATH: [(24, 24)]}, "all": {PATH: [(1, 100)]},
         "other-file": {"src/b.py": [(1, 100)]}}








def _on_their_lines(functions) -> list[ScoredRow]:
    """Rows as one analysis writes them: functions that start on one line each
    carry their order on it (keys.position), 1 for the first."""
    on_line: Counter = Counter()
    rows = []
    for path, name, start, ccn, cov, scope in functions:
        on_line[path, start] += 1
        rows.append(_row(path, name, start, ccn, cov / 60, scope)._replace(occurrence=on_line[path, start]))
    return rows


# --- verify's adapter --------------------------------------------------------------------

VERIFY_CONFIG = '[crapkit]\ntarget = 6\n\n[[scope]]\nname = "src"\npaths = ["src"]\nlanguages = ["python"]\n'


def _verify_stop(monkeypatch, tmp_path, tracked: list[str], dirty: set[str]):
    """verify's claimed-name check over `tracked`, ready to run, and the list it
    fills with the changes it hands the gate."""
    from crapkit import gitio
    from crapkit.cli import verifying
    from crapkit.config import load_config_text

    handed, real = [], gate.judge

    def spy(changes, ceilings, marks):
        handed.append(tuple(changes))
        return real(handed[-1], ceilings, marks)

    monkeypatch.setattr(gitio, "ls_files", lambda root: tracked)
    monkeypatch.setattr(gate, "judge", spy)
    return handed, lambda: verifying._claimed_names(tmp_path, load_config_text(VERIFY_CONFIG), dirty)





