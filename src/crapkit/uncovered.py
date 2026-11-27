"""Dark lines per function: which lines inside a span no lane ever ran.

The line-level truth is the one the diff-coverage check already reads — every
lane's missing-line set, intersected, so a line stays dark only when NO lane
ran it. What this module adds is a verdict on whether the artifacts on disk
still describe the working tree. Line numbers from an artifact built before the
last edit point at code that has moved, which is worse than no numbers at all:
then the lines are [] and a note names the lane to rerun.

The intersection is also the seam a lane can fill in from the walk it was
already doing, so the fold lives here next to the rule it obeys rather than in
the reader that produces the numbers.
"""
from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING, NamedTuple

from .invocation import _self
from .lane_freshness import Freshness

if TYPE_CHECKING:
    from .score import FileEvidence


class MissingLines(NamedTuple):
    """Per-file dead lines, plus the reason there are none to report.

    A populated `note` overrides everything: no span gets lines, because the
    only lines available would be the wrong ones. `drift` answers per file
    (lane_freshness): a file whose bytes moved since a lane measured it gets
    that lane's note and no lines, and every other file keeps its own.
    """
    by_path: dict[str, set[int]]
    note: str
    drift: Freshness | None = None

    def moved(self, path: str) -> str:
        """Why this file's lines point at bytes it no longer holds, or ""."""
        return self.drift.file_note(path) if self.drift is not None else ""

    def verdicts(self) -> dict[str, dict]:
        """Each visible lane's line verdict by name, from the Freshness these
        dark lines were judged with, so the payload's lanes and its notes
        never disagree."""
        return line_verdicts(self.drift)

    def in_span(self, path: str, start: int, end: int) -> list[int]:
        if self.note or self.moved(path):
            return []
        return sorted(n for n in self.by_path.get(path, ()) if start <= n <= end)

    def note_for(self, path: str, flag: str = "", scope: str = "") -> str:
        """Why this path has no dark lines, or "" when the artifacts answered.

        A file no artifact mentioned is not a file with full coverage, and an
        empty list with no note is exactly how that lie would read.

        Three causes read the same on the surface and want different moves, so
        the note names which one it is. A scope no artifact speaks for is decided
        first and outranks everything: cc-only asked for no coverage and no-lane
        has no lane that measures it, so no lane is worth naming, and another
        lane's stale or unstamped note sent readers to rerun a lane that measures
        nothing there. A stale or missing artifact is `self.note`, and rerunning
        coverage on a settled tree clears it. A file absent from every artifact
        is `flag: untested`: nothing imports it, so coverage never emitted a
        record for it.
        """
        unjoined = _UNJOINED_NOTES.get(flag)
        if unjoined:
            return unjoined(path, scope)
        why = self.note or self.moved(path)
        if why:
            return why
        if path in self.by_path:
            return ""
        return _absent_note(path, flag)


def _cc_only_note(path: str, scope: str) -> str:
    """The note for a scope that declared coverage_optional.

    It names that setting rather than a lane: the stale-artifact note used to
    win here and sent readers to commit and rerun coverage for a scope no lane
    covers, which changes nothing. A path in a language a registered reader
    measures, and init writes no live lane for, also gets that reader's parser
    and recipe: the scope can become measured.
    """
    return (f"scope {scope!r} sets coverage_optional = true, so no artifact "
            f"can name uncovered lines for {path}{_reader_hint(path)}")


def _reader_hint(path: str) -> str:
    """The parser and lanes.md recipe for a path whose language a reader
    measures and no live lane does, or "". The language is the one whose
    extensions the path ends in, matched as scope assignment matches them."""
    from .scaffold import LIVE_LANE_LANGUAGES
    from .toolchain import measurable_languages, readers
    from .universe import LANGUAGE_EXTENSIONS, _has_extension

    readable = sorted(measurable_languages() - LIVE_LANE_LANGUAGES)
    language = next((lang for lang in readable
                     if _has_extension(path, LANGUAGE_EXTENSIONS[lang])), None)
    if language is None:
        return ""
    parser = readers(language)[0][0]
    return (f'; parser = "{parser}" reads {language}: declare its lane '
            f"(docs/lanes.md#{parser}) and delete coverage_optional to measure it")


def _no_lane_note(path: str, scope: str) -> str:
    """The note for a scope no lane lists: the move is a lane, not a rerun."""
    return (f"no lane covers scope {scope!r}, so no artifact can name uncovered lines "
            f"for {path}; add {scope!r} to a [[lane]]'s scopes to measure it")


# The flags whose scope no artifact speaks for, each with the note that says why.
_UNJOINED_NOTES = {"cc-only": _cc_only_note, "no-lane": _no_lane_note}


def _absent_note(path: str, flag: str) -> str:
    """The note for a file no artifact mentioned, told apart by the score's flag."""
    absent = f"no lane artifact measured {path}"
    if flag != "untested":
        return absent
    return (f"{absent} (flag untested: no test imports it, so coverage records "
            f"nothing for it; write the first test that imports {path})")


def _parse_missing(lane, root: Path, artifact: Path) -> dict[str, set[int]]:
    """One lane's missing lines, read off the file by the lane's format adapter.

    Off the file, not out of a string: every declared lane's artifact would
    otherwise be decoded whole, one after another, on one heap. The adapter
    lookup is the lane run's own, so an unknown parser is refused here in the
    words the run uses, never read as the other format.
    """
    from .coverage_format import lane_format

    return lane_format(lane).missing(lane, root, artifact)


# --- the fold a lane's own walk can fill in --------------------------------
#
# An istanbul lane decodes every member of its artifact to score it. The dead
# lines fall out of that same decode, so the lane hands them here instead of
# leaving this module to reopen the file and decode it all again.

def _artifact_key(artifact: Path, digest: str = "") -> tuple | None:
    """The artifact's path and the sha256 of its bytes, or None when it cannot
    be read. The walk hands its own digest over; the reader that asks later
    hashes the file, which costs a read and never a decode.

    It keyed on the modification time and size, so a same-size rewrite that
    kept the old time between the walk and the read served the walked lines
    for bytes that no longer held them.
    """
    from .lane_stamps import file_sha256

    digest = digest or file_sha256(artifact)
    return (os.path.abspath(artifact), digest) if digest else None


def _fold_into(missing: dict[str, set[int]], lines_by_path: Mapping[str, Iterable[int]]) -> None:
    """A file two lanes measured keeps a line dead only when NO lane ran it.
    Per path this is an intersection, so lanes may arrive in any order. A
    path's lines are a set read off the file, or the sorted missed_lines array
    a walk's FileEvidence holds."""
    for path, lines in lines_by_path.items():
        missing[path] = missing[path].intersection(lines) if path in missing else set(lines)


class DeadLineFold:
    """One run's missing-line intersection, filled by its lane workers.

    Each lane drops its map after adding it. The run keeps one intersection,
    rather than every lane's map, and no other run can consume its state.
    """

    def __init__(self) -> None:
        self._lock = Lock()
        self._missing: dict[str, set[int]] = {}
        self._sources: set[tuple] = set()

    def add(self, artifact: Path, evidence: Mapping[str, FileEvidence], digest: str = "") -> None:
        """The walk's evidence for `artifact`, each file's missed_lines folded
        as its dead lines, keyed on `digest`, the sha256 of the bytes it walked
        (hashed now when the caller has none)."""
        key = _artifact_key(artifact, digest)
        if key is None:
            return
        with self._lock:
            _fold_into(self._missing, {path: ev.missed_lines for path, ev in evidence.items()})
            self._sources.add(key)

    def take(self, wanted: set) -> tuple[dict[str, set[int]], set]:
        """Transfer the map once, refusing any artifact rewritten since its walk."""
        with self._lock:
            missing, sources = self._missing, self._sources
            self._missing, self._sources = {}, set()
        if not sources or not sources <= wanted:
            return {}, set()
        return missing, sources


def _lane_artifacts(root: Path, cfg) -> list[tuple]:
    """(lane, artifact, key) for every visible lane whose artifact is on disk.
    A held-out lane's artifact is never read: agents never see its lines."""
    found = []
    for lane in cfg.visible_lanes:
        artifact = root / lane.artifact
        if artifact.is_file():
            found.append((lane, artifact, _artifact_key(artifact)))
    return found


def missing_by_path(root: Path, cfg, *, folded: DeadLineFold | None = None) -> dict[str, set[int]]:
    """Union of the lanes' line-level truth; a file two lanes measured keeps a
    line dead only when NO lane ran it.

    A lane whose artifact was walked for its coverage this run already handed
    its dead lines over; the rest are read off the file here. Both routes fold
    the same way and the fold is order-independent, so which lane took which
    route cannot move the answer.
    """
    lanes = _lane_artifacts(root, cfg)
    wanted = {key for _, _, key in lanes}
    missing, covered = folded.take(wanted) if folded is not None else ({}, set())
    for lane, artifact, key in lanes:
        if key not in covered:
            _fold_into(missing, _parse_missing(lane, root, artifact))
    return missing


def _artifact_state(root: Path, lane, fresh: Freshness) -> str:
    """What stops this lane's artifact from naming line numbers, or "" when nothing does."""
    if not (root / lane.artifact).is_file():
        return f"lane {lane.name!r}: no artifact at {lane.artifact}"
    moved = fresh.lines(lane)
    if moved:
        return (f"lane {lane.name!r}: {moved}, so the line numbers in {lane.artifact} are "
                f"stale - rerun `{_self()} coverage` to measure the tree as it is")
    return ""


def lane_views(root: Path, cfg, git=None) -> list[dict]:
    """{name, note, blackout} for every visible lane: why its line numbers are
    unusable ("" when its artifact still describes the tree), and whether that
    withholds every file's lines or only the files the note names.

    A lane whose stamp recorded blob ids withholds only the files whose bytes
    moved. Any other stale lane still withholds every file, because nothing
    says which of its lines survived. The report's banner reads this list.
    """
    with Freshness(root, cfg.visible_lanes, cfg.scope_paths, git=git) as fresh:
        return [{"name": lane.name, "note": _artifact_state(root, lane, fresh),
                 "blackout": fresh.blackout(lane)}
                for lane in cfg.visible_lanes]


def lane_states(root: Path, cfg, git=None) -> list[tuple[str, str]]:
    """(lane name, why its line numbers are unusable) for every visible lane,
    "" for a lane whose artifact still describes the tree."""
    return [(view["name"], view["note"]) for view in lane_views(root, cfg, git)]


def _blackout(root: Path, cfg, fresh: Freshness) -> str:
    """The note that withholds every file: from the stale lanes whose stamps
    do not answer per file."""
    notes = [_artifact_state(root, lane, fresh) for lane in cfg.visible_lanes if fresh.blackout(lane)]
    return "; ".join(note for note in notes if note)


def line_verdicts(fresh: Freshness | None) -> dict[str, dict]:
    """Each lane FRESH judges, by name, to its line verdict as the agent
    payloads print it; {} without a Freshness: no visible lane is declared."""
    if fresh is None:
        return {}
    return {lane.name: fresh.line_verdict(lane).fields() for lane in fresh.lanes}


def lane_verdicts(root: Path, cfg) -> dict[str, dict]:
    """Each visible lane's line verdict by name, for a payload that prints no
    dark lines: one Freshness, and no artifact parsed."""
    if not cfg.visible_lanes:
        return {}
    with Freshness(root, cfg.visible_lanes, cfg.scope_paths) as fresh:
        return line_verdicts(fresh)


def load_uncovered(root: Path, cfg, git=None) -> MissingLines:
    """The dark lines the lane artifacts on disk report, or the note saying why not.

    A half-written artifact degrades to a note here, unlike in verify: naming a
    function's dark lines is a convenience nothing gates on, and it must never
    turn a question about the worklist into a tooling exit code. Every answer
    keeps the Freshness that judged the lanes, which MissingLines.verdicts reads.
    """
    from .errors import ToolError

    if not cfg.visible_lanes:
        return MissingLines({}, "no [[lane]] declared, so no artifact can say which lines are dark")
    with Freshness(root, cfg.visible_lanes, cfg.scope_paths, git=git) as fresh:
        note = _blackout(root, cfg, fresh)
    if note:
        return MissingLines({}, note, fresh)
    try:
        return MissingLines(missing_by_path(root, cfg), "", fresh)
    except ToolError as exc:
        return MissingLines({}, f"unreadable lane artifact: {exc}", fresh)
