"""CRAP scoring and the coverage join. Pure.

The inventory is the master list: every function gets a scored row. Coverage
joins by path plus span overlap. Flags never conflate: measured (a lane's
artifact spoke about the file), untested (lane covers the scope, artifact
silent on this function), excluded (the artifact measured the file and was
told to leave this function out), no-lane (no lane covers the scope at all),
cc-only (the scope declares coverage_optional, so no coverage number can
exist). The four zero-coverage flags all score cov=0; the flag says whether
the missing number is a testing gap, a tooling gap, or by design, and the two
by-design flags score crap = ccn.
"""
from __future__ import annotations

from array import array
from collections.abc import Collection, Iterable, Iterator, Mapping
import heapq
import math
import re
import sys
from typing import NamedTuple

from .covstream import REGENERATE
from .errors import ToolError
from .keys import FLAGS, lookup, require_unambiguous
from .records import decode_record, encode_record, record_lines
from .snapshot import InventoryRow, tail_cells, tail_field_names


# Coverage verdict vocabulary. CRITERIA is the measured subset in precedence
# order (branch > statement > invoked); REASONS adds the three unmeasured
# reasons. Fixed order matters: store.py seeds its code tables from these.
CRITERIA = ("branch", "statement", "invoked")
REASONS = (*CRITERIA, "silent-file", "no-evidence", "excluded")
COV_FLOORS = ("shared-span", "def-line")
_CRITERION_RANK = {name: rank for rank, name in enumerate(reversed(CRITERIA))}


def criterion_of(reason: str | None) -> str | None:
    """The criterion a coverage reason names, or None when no counter scored the row."""
    return reason if reason in CRITERIA else None


def criterion(row) -> str | None:
    """Which counter scored this row: branch, statement, invoked, or None."""
    return criterion_of(row.cov_reason)


class FnCoverage(NamedTuple):
    """One function's coverage as a producer measured it, the record every
    coverage reader hands the join."""
    name: str
    start: int
    end: int
    invoked: bool
    branches_total: int
    branches_covered: int
    statements_total: int = 0
    statements_covered: int = 0
    # The producer was told to leave the function out, so no test moves its number.
    excluded: bool = False
    # The reader lists every function the producer measured in this file, so a
    # function missing from the list was left out on purpose.
    full_listing: bool = False

    def measure(self) -> tuple[float, str]:
        """(coverage, criterion) in branch, then statement, then invoked order."""
        if self.branches_total > 0:
            return self.branches_covered / self.branches_total, "branch"
        if self.statements_total > 0:
            return self.statements_covered / self.statements_total, "statement"
        return (1.0 if self.invoked else 0.0), "invoked"

    @property
    def coverage(self) -> float:
        return self.measure()[0]


def coverage_count(value: object, field: str) -> int:
    """Admit a producer's count before attribution or ratio arithmetic."""
    if type(value) is float and value.is_integer():
        value = int(value)
    if type(value) is not int or value < 0:
        raise ValueError(f"{field} must be a nonnegative integer count, got {value!r}; "
                         f"{REGENERATE}")
    return value


# --- the innermost-span rule ---------------------------------------------------
# span_owners reads a span as a list whose [2] is its end line, whose `opens`
# index holds the (line, column) position it opens at, and whose [SPAN_FINISH]
# holds the (line, column) position it closes at.
SPAN_FINISH = 10


def _push_started(heap: list, ordered: list[list], nxt: int, point: tuple, opens: int) -> int:
    while nxt < len(ordered) and ordered[nxt][opens] <= point:
        span = ordered[nxt]
        line, column = span[opens]
        heapq.heappush(heap, (span[2] - line, -line, -column, nxt, span))
        nxt += 1
    return nxt


def _drop_ended(heap: list, point: tuple) -> None:
    """Discard spans that closed before this point. Safe to do lazily and only at
    the top: query points only increase, so anything popped here can never
    contain a later point either."""
    while heap and heap[0][-1][SPAN_FINISH] < point:
        heapq.heappop(heap)


def span_owners(fn_spans: list[list], points: set[tuple[int, int]],
                opens: int) -> dict[tuple[int, int], list | None]:
    """position -> innermost containing span, each span opening at its `opens`
    position. A hit inside a nested function belongs to that function, never
    to its encloser — else the nested one reads through its encloser and the
    encloser answers for lines it can't fix. A counter that starts on a
    function's line but ahead of where that function opens is the encloser's.

    Sweeping spans by start into a heap keyed (lines, -start, index) settles
    that in O((F + Q) log F) instead of a scan per query. The index term is
    load-bearing: it is the sorted position, so an exact tie on (lines, -start)
    resolves to the span the old linear scan met first."""
    ordered = sorted(fn_spans, key=lambda s: s[opens])
    heap: list[tuple] = []
    owners: dict[tuple[int, int], list | None] = {}
    nxt = 0
    for point in sorted(points):
        nxt = _push_started(heap, ordered, nxt, point, opens)
        _drop_ended(heap, point)
        owners[point] = heap[0][-1] if heap else None
    return owners


# --- the coverage evidence join -------------------------------------------------
# A coverage format with no function records (lcov DA and BRDA, Go coverprofile
# blocks, Cobertura and JaCoCo lines) hands per-file line and branch evidence.
# score gives each line and branch to the innermost inventory span holding it
# and builds the records the readers that list functions build themselves.

class FileEvidence(NamedTuple):
    """One file's coverage evidence from one lane.

    hit_lines and missed_lines are compact sorted arrays of line numbers
    (array("I")), branches holds (line, total, covered) triples for line
    readers, and arcs holds (fn_start, fn_end, arc_key, hit) entries for
    readers that keep their own function records (coverage.py, istanbul).
    hit_lines is None for those readers, so join_evidence builds nothing
    and missed_lines feeds both the dead-line fold and statement union."""
    hit_lines: array | None
    missed_lines: array
    branches: tuple[tuple[int, int, int], ...] = ()
    arcs: tuple[tuple[int, int, tuple, bool], ...] = ()


# A joined span keeps FnCoverage's eight counted fields first, as the istanbul
# adapter's mutable span does, opens at its start line's first column and
# closes at its end line's last.
_INVOKED, _B_TOTAL, _B_COV, _S_TOTAL, _S_COV = 3, 4, 5, 6, 7
_LINE_OPENS = 8
_COUNTED = slice(0, 8)


class _JoinedCoverage(FnCoverage):
    """A record the join built on one inventory span, which it speaks for
    alone. A span that owns no evidence has no record and scores untested, so
    the selection never lends it the record of a span it holds or sits in."""
    __slots__ = ()


def _speaks_for(row, fn: FnCoverage) -> bool:
    """A producer record joins any row it overlaps; a joined one, only the rows
    on its own span."""
    return type(fn) is not _JoinedCoverage or (fn.start, fn.end) == (row.start, row.end)


def _evidence_spans(rows) -> list[list]:
    """One mutable span per distinct (start, end) line span among the rows, in
    line order, named for the first row on it. Rows on a shared span get one
    record, which the shared-span floor then refuses for all of them."""
    spans: dict[tuple[int, int], list] = {}
    for row in rows:
        spans.setdefault((row.start, row.end), [
            row.long_name, row.start, row.end, False, 0, 0, 0, 0,
            (row.start, 0), None, (row.end, sys.maxsize)])
    return [spans[key] for key in sorted(spans)]


def _evidence_points(evidence: FileEvidence) -> set[tuple[int, int]]:
    lines = {*evidence.hit_lines, *evidence.missed_lines}
    lines.update(line for line, _, _ in evidence.branches)
    return {(line, 0) for line in lines}


def _attach_lines(owners: dict, lines, hit: int) -> None:
    """Count each line as a statement of the span that owns it, run when hit."""
    for line in lines:
        span = owners[(line, 0)]
        if span is not None:
            span[_S_TOTAL] += 1
            span[_S_COV] += hit
            span[_INVOKED] = span[_INVOKED] or hit == 1


def _attach_triples(owners: dict, branches) -> None:
    for line, total, covered in branches:
        span = owners[(line, 0)]
        if span is not None:
            span[_B_TOTAL] += total
            span[_B_COV] += covered


def join_evidence(rows, evidence: FileEvidence) -> list[FnCoverage]:
    """One FnCoverage per inventory span of this file's rows that owns at least
    one evidence line or branch, each line and branch given to its innermost
    span by span_owners. Branch counts come from the owned triples, statement
    counts from the owned hit and missed lines, and the span was invoked when
    any owned line was hit. A line outside every span is dropped. An adapter
    that keeps its own records (hit_lines None) joins nothing."""
    if evidence.hit_lines is None:
        return []
    spans = _evidence_spans(rows)
    owners = span_owners(spans, _evidence_points(evidence), _LINE_OPENS)
    _attach_lines(owners, evidence.hit_lines, 1)
    _attach_lines(owners, evidence.missed_lines, 0)
    _attach_triples(owners, evidence.branches)
    return [_JoinedCoverage(*span[_COUNTED]) for span in spans
            if span[_S_TOTAL] or span[_B_TOTAL]]


# A ratchet mark holds a CRAP score at this many decimal places, and a
# ranking compares scores and moves at them, so equal ones tie.
CRAP_PLACES = 4


def crap(ccn: int, cov: float) -> float:
    """ccn^2 * (1 - cov)^3 + ccn, cubed by two products. IEEE 754 rounds a
    product correctly on every platform and leaves pow() to each libm: through
    `** 3`, Windows and Linux parted in the last bit on some inputs, and a
    score on an exact 4 dp tie printed the side pow() fell on."""
    uncovered = 1.0 - cov
    return ccn * ccn * (uncovered * uncovered * uncovered) + ccn


# CRAP(18, 2/3) is 30 exactly, and its double is 30.000000000000004. Over ccn 1 to
# 60 and every coverage fraction up to 400ths, a CRAP double strays at most 5.2
# units in its last place from the exact value, while an exact CRAP that is not a
# whole-number ceiling misses it by at least 1/total^3: 1/64,000,000 at
# CRAP(1, 399/400). A score within a relative 2^-48 of its ceiling, 16 to 32 units
# in the ceiling's last place, is the ceiling. The store's rollup SQL multiplies
# by the same factor.
AT_CEILING = 1 + 2 ** -48


def over_ceiling(score: float, ceiling: int) -> bool:
    """README's `crap > ceiling`, decided for the exact CRAP rather than its double."""
    return score > ceiling * AT_CEILING


def crap_load(scores: Iterable[float]) -> float:
    """The CRAP load: the exact sum of the scores, rounded once (math.fsum).

    The builtin sum() adds left to right on Python 3.11 and SQLite's SUM() in
    scan order before 3.43, so a load a hair above a 2 dp tie printed one way
    or the other by row order. Every surface that prints a load sums with this."""
    return math.fsum(scores)


def flagged_crap(ccn: int, cov: float, flag: str) -> float:
    """The CRAP a row scores under its flag. cc-only and excluded follow the
    pre-commit hook's rule: crap IS ccn, since no coverage number can exist for
    them, and feeding cov=0 through the formula would read the absent number
    as 0."""
    return float(ccn) if flag in _SCORED_ON_CCN else crap(ccn, cov)


_GRADES = ((0.02, "A"), (0.05, "B"), (0.10, "C"), (0.20, "D"))


def grade(over_target: int, total: int) -> str | None:
    """One letter for over-target density; None when nothing was judged, A+ at zero debt."""
    if total == 0:
        return None
    if over_target == 0:
        return "A+"
    ratio = over_target / total
    for bound, letter in _GRADES:
        if ratio < bound:
            return letter
    return "F"


class ScoredRow(NamedTuple):
    scope: str
    path: str
    long_name: str
    start: int
    end: int
    ccn_std: int
    ccn_mod: int
    ccn: int
    nloc: int
    params: int
    nesting: int
    cov: float
    flag: str
    crap: float
    remedy: str
    cognitive: int = 0  # Sonar-spec cognitive complexity; reporting only, never gated
    occurrence: int = 0  # Positive source order on one start line; 0 is legacy
    inline_body: int = 0  # FunctionRecord.inline_body: stored, never exported
    cov_reason: str | None = None
    cov_floor: str | None = None


_FIELD_TYPES = (str, str, str, int, int, int, int, int, int, int, int,
                float, str, float, str, int, int)
# The 17 base fields of a scored row; EXPORT_COLUMNS adds criterion for TSV
# exports, portable baselines and brief's `scored` object.
SCORED_COLUMNS = ScoredRow._fields[:ScoredRow._fields.index("inline_body")]
EXPORT_COLUMNS = (*SCORED_COLUMNS, "criterion")
_SCORED_HEADER = "\t".join(EXPORT_COLUMNS)
_TAIL_NAME = re.compile(r"[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*")
_VALID_CRITERIA = frozenset(("", *CRITERIA))


class ScoredExport(NamedTuple):
    """Rows from a scored export plus any named extension columns by row lookup key."""
    rows: list[ScoredRow]
    fields: dict[tuple[str, str, int, int], dict[str, str]]


def export_values(row: ScoredRow) -> tuple:
    """One row's values in EXPORT_COLUMNS order; criterion is None when unrecorded."""
    return (
        row.scope, row.path, row.long_name, row.start, row.end,
        row.ccn_std, row.ccn_mod, row.ccn, row.nloc, row.params, row.nesting,
        row.cov, row.flag, row.crap, row.remedy, row.cognitive, row.occurrence,
        criterion(row),
    )


def scored_tsv_lines(
    rows: list[ScoredRow],
    fields: Mapping[tuple[str, str, int, int], Mapping[str, object]] | None = None,
) -> Iterator[str]:
    """Header then one newline-terminated line per row. With no rows the header
    is the empty string, so the file stays the single newline it always was."""
    names = tail_field_names(fields)
    header = "\t".join((_SCORED_HEADER, *names)) if rows else ""
    yield header + "\n"
    for r in rows:
        base = tuple("" if v is None else v for v in export_values(r))
        yield encode_record((*base, *tail_cells(r, fields, names))) + "\n"


def parse_scored_row(line: str) -> ScoredRow:
    """One exported line back to a row. str() of every field round-trips through
    its own constructor, floats included, so the re-emitted bytes are identical."""
    parts = decode_record(line)
    # Direct single-row API keeps its 0.8.x refusal strings (test_score_join_edges.py).
    if len(parts) not in (16, 17, 18):
        raise ValueError(f"scored row has {len(parts)} fields, expected 16 or 17: {parts!r}")
    row = _scored_parts(parts, 1)
    if row.occurrence < 0:
        raise ValueError("scored occurrence must be nonnegative")
    return row


def _validate_tail(name: str, line_no: int, col: int, seen: set[str]) -> None:
    if not _TAIL_NAME.fullmatch(name):
        raise ValueError(
            f"line {line_no}, column {col}: invalid extension column {name!r}; "
            "use namespace.name with lowercase ASCII letters, digits and underscores, "
            "each part starting with a letter")
    if name.partition(".")[0] == "crapkit":
        raise ValueError(
            f"line {line_no}, column {col}: extension column {name!r} uses the reserved "
            "'crapkit' namespace; rename it under your own namespace")
    if name in seen:
        raise ValueError(
            f"line {line_no}, column {col}: duplicate extension column {name!r}; "
            "remove or rename the duplicate column")
    seen.add(name)


def _check_header_column(cols: list[str], index: int, line_no: int) -> None:
    if len(cols) > index and cols[index] != EXPORT_COLUMNS[index]:
        expected = EXPORT_COLUMNS[index]
        raise ValueError(
            f"line {line_no}, column {index + 1}: unexpected header {cols[index]!r}, "
            f"expected {expected!r}; re-emit the export with {expected!r} in column {index + 1}")


def _parse_scored_header(line: str, line_no: int) -> tuple[int, tuple[str, ...]] | None:
    """Parse a scored-export header into (column count, tail names), or None for a data row."""
    cols = line.split("\t")
    if tuple(cols[:16]) != EXPORT_COLUMNS[:16]:
        return None
    _check_header_column(cols, 16, line_no)
    _check_header_column(cols, 17, line_no)
    seen: set[str] = set()
    for col, name in enumerate(cols[18:], start=19):
        _validate_tail(name, line_no, col, seen)
    return len(cols), tuple(cols[18:])


def _decode_scored_line(line: str, line_no: int) -> list[str]:
    try:
        return decode_record(line)
    except ValueError as exc:
        raise ValueError(
            f"line {line_no}, column 1: {exc}; "
            "re-emit the row as tab-separated fields or @crapkit-record-v1 JSON") from exc


def _check_row_width(parts: list[str], expected: int | None, line_no: int) -> None:
    got = len(parts)
    if expected is not None:
        if got != expected:
            col = min(got, expected) + 1
            raise ValueError(
                f"line {line_no}, column {col}: scored row has {got} fields, header has {expected}; "
                f"re-emit the file or match the header's {expected} columns")
        return
    if got > 18:
        raise ValueError(
            f"line {line_no}, column 19: scored row has {got} fields with no header; "
            "add the 18-column header with namespace.name tail columns or drop columns after column 18")
    if got < 16:
        raise ValueError(
            f"line {line_no}, column {got + 1}: scored row has {got} fields, expected 16, 17, or 18; "
            "re-emit the file with all base columns")


def _cast_field(cast, part: str, index: int, line_no: int):
    try:
        return cast(part)
    except ValueError as exc:
        name = EXPORT_COLUMNS[index]
        raise ValueError(
            f"line {line_no}, column {index + 1} ({name}): invalid {cast.__name__} {part!r}; "
            "re-emit the file or fix the value") from exc


def _parse_criterion(raw: str, line_no: int) -> str | None:
    if raw not in _VALID_CRITERIA:
        raise ValueError(
            f"line {line_no}, column 18 (criterion): invalid criterion {raw!r}; "
            "use branch, statement, invoked, or empty")
    return raw or None


def _scored_parts(parts: list[str], line_no: int) -> ScoredRow:
    values = [_cast_field(cast, part, idx, line_no)
              for idx, (cast, part) in enumerate(zip(_FIELD_TYPES, parts))]
    if len(parts) >= 18:
        return ScoredRow(*values, cov_reason=_parse_criterion(parts[17], line_no), cov_floor=None)
    return ScoredRow(*values)


def _scored_line(line: str, line_no: int, expected: int | None) -> tuple[ScoredRow, list[str]]:
    parts = _decode_scored_line(line, line_no)
    _check_row_width(parts, expected, line_no)
    row = _scored_parts(parts, line_no)
    if row.occurrence < 0:
        raise ValueError(
            f"line {line_no}, column 17 (occurrence): negative occurrence {row.occurrence}; "
            "use 0 or a positive occurrence")
    return row, parts[18:]


def _numbered_lines(text: str, first_line: int) -> list[tuple[int, str]]:
    return [(no, line) for no, line in enumerate(record_lines(text), start=first_line)
            if line.strip()]


def _read_scored_body(numbered: list[tuple[int, str]], expected: int | None,
                      tails: tuple[str, ...]) -> ScoredExport:
    rows: list[ScoredRow] = []
    fields: dict[tuple[str, str, int, int], dict[str, str]] = {}
    for line_no, line in numbered:
        row, tail_values = _scored_line(line, line_no, expected)
        rows.append(row)
        if tails:
            fields[lookup(row)] = dict(zip(tails, tail_values))
    return ScoredExport(rows, fields)


def parse_scored_export(text: str, *, first_line: int = 1) -> ScoredExport:
    """Read a scored export (16, 17 or 18 base columns, plus optional header-named
    `namespace.name` extension columns) into rows and per-row extension fields."""
    numbered = _numbered_lines(text, first_line)
    if not numbered:
        return ScoredExport([], {})
    header = _parse_scored_header(numbered[0][1], numbered[0][0])
    if header is None:
        return _read_scored_body(numbered, None, ())
    return _read_scored_body(numbered[1:], *header)


def parse_scored_tsv(text: str) -> list[ScoredRow]:
    return parse_scored_export(text).rows


def _overlap(a_start: int, a_end: int, b_start: int, b_end: int) -> int:
    return max(0, min(a_end, b_end) - max(a_start, b_start) + 1)


def _best_match(row: InventoryRow, candidates: list[FnCoverage]) -> FnCoverage | None:
    # Exact start beats raw overlap, and on remaining ties the tightest span wins:
    # a nested function must join its own entry, never its enclosing function's
    # (an enclosing match would inherit the parent's coverage and understate risk).
    # Identical spans across lanes are already merged before selection runs.
    best, best_key = None, None
    for fn in candidates:
        o = _overlap(row.start, row.end, fn.start, fn.end)
        if o <= 0 or not _speaks_for(row, fn):
            continue
        key = (fn.start == row.start, o, -(fn.end - fn.start))
        if best_key is None or key > best_key:
            best, best_key = fn, key
    return best


def remedy(ccn: int, score: float, ceiling: int, shared_span: bool = False) -> str:
    """The first thing that can lower this score. A function sharing its source
    line span with another scores as uncovered whatever its tests do, so
    add-tests there is advice nobody can follow: splitting the definitions is,
    and the run after the split says whether tests are still owed."""
    if ccn > ceiling:
        return "decompose"
    if not over_ceiling(score, ceiling):
        return "ok"
    return "split-lines" if shared_span else "add-tests"


# No coverage number can exist for these, by the scope's choice or the
# producer's: crap IS ccn, the pre-commit hook's rule.
_SCORED_ON_CCN = ("cc-only", "excluded")


def _finish(row, cov: float, flag: str, *, target: int, scope_targets,
            cov_reason: str | None, cov_floor: str | None) -> ScoredRow:
    # cc-only and excluded score crap = ccn, so remedy can only answer ok or
    # decompose. Feeding cov=0 through the formula would say add-tests about
    # code no test can reach.
    score = flagged_crap(row.ccn, cov, flag)
    ceiling = scope_targets.get(row.scope, target) if scope_targets else target
    # Positional, and NOT *row: cognitive and occurrence trail both tuples with four
    # fields between, so splicing the row in whole lands it in cov. Building
    # this row is a third of the join's cost at 140,922 rows — **row._asdict()
    # built a throwaway dict per row and looked every field up by name.
    return ScoredRow(row[0], row[1], row[2], row[3], row[4], row[5], row[6], row[7],
                     row[8], row[9], row[10],
                     cov, flag, score, remedy(row[7], score, ceiling, cov_floor is not None),
                     row[11], row[12], row[13], cov_reason, cov_floor)


def _nearest_overlay(row, candidates) -> list:
    if not candidates:
        return []
    start = min(candidates, key=lambda c: abs(c.start - row.start)).start
    return [c for c in candidates if c.start == start]


def _same_occurrence(row, candidates):
    if not row.occurrence:
        return None
    return next((c for c in candidates if c.occurrence == row.occurrence), None)


def _overlay_match(row, candidates, unique: bool):
    exact = _same_occurrence(row, candidates)
    if exact is not None:
        return exact
    if unique and len({c.occurrence for c in candidates}) == 1:
        return candidates[0]
    return None


def _named_overlay_cov(row, by_key: dict, positions: dict) -> tuple[float, str, str | None] | None:
    """The cov, flag and cov_reason of the baseline row this function joins by name, or None.

    Search only this signature's candidates, keeping the baseline order for
    equal-distance starts. Occurrence separates siblings at that start.
    """
    named = _nearest_overlay(row, by_key.get((row.path, row.long_name)))
    unique = len(positions[(row.path, row.long_name, row.start)]) == 1
    match = _overlay_match(row, named, unique)
    return None if match is None else (match.cov, match.flag, match.cov_reason)


class _OverlayIndex(NamedTuple):
    """The baseline rows a fresh function can join by name: the measured and
    excluded ones, whose number and flag it takes, and the untested ones, whose
    verdict it keeps."""
    measured: dict
    untested: dict
    positions: dict


def _overlay_index(rows, baseline_scored) -> _OverlayIndex:
    by_flag: dict[str, dict] = {"measured": {}, "untested": {}}
    for r in baseline_scored:
        into = "measured" if r.flag in _JOINED_FLAGS else r.flag
        if into in by_flag:
            by_flag[into].setdefault((r.path, r.long_name), []).append(r)
    return _OverlayIndex(by_flag["measured"], by_flag["untested"], _overlay_positions(rows))


def _joined_overlay_cov(row, index: _OverlayIndex) -> tuple[float, str, str | None] | None:
    """The baseline's number for this function, else the untested verdict the
    baseline gave it, else None: the baseline holds no row this function joins,
    so nothing measured it (a function added or renamed since that run)."""
    return (_named_overlay_cov(row, index.measured, index.positions)
            or _named_overlay_cov(row, index.untested, index.positions))


def _overlay_positions(rows) -> dict:
    positions: dict[tuple, set[int]] = {}
    for row in rows:
        positions.setdefault((row.path, row.long_name, row.start), set()).add(row.occurrence)
    return positions


# The flags of rows no coverage artifact joins: no lane covers the scope, or the
# scope asks for none. Their cov of 0.0 stands in for a number nobody measured.
UNJOINED = ("no-lane", "cc-only")


def unjoined(flag: str) -> bool:
    """Whether a row with this flag has no measurement behind its cov."""
    return flag in UNJOINED


class PublishedCoverage(NamedTuple):
    """A row's coverage as JSON and text publish it: cov (None when unmeasured),
    whether nothing measured the row, and the published remedy."""
    cov: float | None
    unmeasured: bool
    remedy: str | None


def _is_unmeasured(flag: str, scope_unmeasured: bool, in_unjoined: bool) -> bool:
    return unjoined(flag) or scope_unmeasured or in_unjoined


def _would_measure(flag: str, scope_unmeasured: bool, in_unjoined: bool) -> bool:
    """Whether a coverage run would measure this unmeasured row."""
    if flag == "cc-only":
        return False
    return scope_unmeasured or (in_unjoined and not unjoined(flag))


def published_coverage(
    row,
    unmeasured_scopes: Collection[str] = (),
    unjoined_rows: Collection = (),
) -> PublishedCoverage:
    """Published (cov, unmeasured, remedy) for one scored or worklist row.

    Unmeasured rows publish cov=None; rows a coverage run would measure
    (a failed or skipped lane's scope, or a function added or renamed in
    rescore) turn add-tests into run-coverage while no-lane and cc-only rows
    keep their remedy.
    """
    remedy_in = getattr(row, "remedy", None)
    if row.flag is None:
        return PublishedCoverage(row.cov, False, remedy_in)
    scope_unmeasured = bool(unmeasured_scopes) and getattr(row, "scope", None) in unmeasured_scopes
    in_unjoined = row in unjoined_rows
    if not _is_unmeasured(row.flag, scope_unmeasured, in_unjoined):
        return PublishedCoverage(row.cov, False, remedy_in)
    remedy_now = ("run-coverage" if remedy_in == "add-tests"
                  and _would_measure(row.flag, scope_unmeasured, in_unjoined) else remedy_in)
    return PublishedCoverage(None, True, remedy_now)


def _cov_without_join(row, lane_scopes: set, cc_only_scopes) -> tuple[float, str, str] | None:
    """The verdict for a row no coverage artifact can speak about, else None.

    coverage_optional is checked FIRST: such a scope needs no lane, so the
    no-lane fallback would otherwise hide it behind a tooling gap it does
    not have.
    """
    if row.scope in cc_only_scopes:
        return 0.0, "cc-only", "no-evidence"
    if row.scope not in lane_scopes:
        return 0.0, "no-lane", "no-evidence"
    return None


def _start_index(coverage_by_path: dict) -> dict[str, dict[int, list[FnCoverage]]]:
    """path -> {start line: the candidates declaring it}, in candidate order.

    91.5% of joinable rows share a start line with some candidate, and the scan
    that found it compared every candidate on the path: 936,818 pairwise
    comparisons on the consumer repo. Bucket order is the candidates' own order, which
    is what keeps a dead-even tie resolving to the same twin.
    """
    index = {}
    for path, candidates in coverage_by_path.items():
        buckets: dict[int, list[FnCoverage]] = {}
        for fn in candidates:
            buckets.setdefault(fn.start, []).append(fn)
        index[path] = buckets
    return index


def _best_exact(row, bucket) -> FnCoverage | None:
    """The winner among candidates whose start EQUALS the row's, or None when
    none of them overlaps it.

    _best_match's key leads with (fn.start == row.start): True here and False
    for every candidate outside this bucket, so a winner here is the winner
    over the whole path. The remaining terms are that key's tail, and
    max(a_start, b_start) is row.start by construction.
    """
    best, best_key = None, None
    for fn in bucket:
        o = min(row.end, fn.end) - row.start + 1
        if o <= 0 or not _speaks_for(row, fn):
            continue
        key = (o, -(fn.end - fn.start))
        if best_key is None or key > best_key:
            best, best_key = fn, key
    return best


def _span_join_cov(row, coverage_by_path: dict, start_index: dict) -> tuple[float, str, str]:
    candidates = coverage_by_path.get(row.path)
    if candidates is None:
        return 0.0, "untested", "silent-file"
    # The bucket answers for most rows; the scan is the fallback for a row that
    # starts where no candidate does, or whose bucket overlaps it nowhere.
    match = _best_exact(row, start_index[row.path].get(row.start, ()))
    if match is None:
        match = _best_match(row, candidates)
    if match is None:
        return _unlisted(candidates)
    if match.excluded:
        return 0.0, "excluded", "excluded"
    cov, crit = match.measure()
    return cov, "measured", crit


def _unlisted(candidates: list) -> tuple[float, str, str]:
    """A function the artifact does not list in a file it measured.

    istanbul lists every function it instruments, and an `istanbul ignore
    next` or `v8 ignore next` hint drops one from that list, so a file whose
    full listing names others left this one out on purpose. A file listed
    with no functions at all proves nothing, and neither does a hand-built
    entry with no statements, nor coverage.py's list, which folds two defs of
    one name into one region: their gaps stay untested.
    """
    if any(fn.full_listing for fn in candidates):
        return 0.0, "excluded", "excluded"
    return 0.0, "untested", "no-evidence"


def overlay_stale_coverage(
    rows: list[InventoryRow],
    baseline_scored: list["ScoredRow"],
    *,
    lane_scopes: set[str],
    target: int = 6,
    scope_targets: dict[str, int] | None = None,
    cc_only_scopes: frozenset[str] = frozenset(),
    baseline_run_id: int | None = None,
    unjoined: set | None = None,
) -> list[ScoredRow]:
    """Rescore fresh complexity against a BASELINE run's coverage.

    Joins by function name, nearest start among same-name twins, and occurrence
    when callbacks share a line. A renamed or new function joins NOTHING —
    a span join here would hand it a neighbour's stale number and mislead
    the preview. A function on a span another one shares, or a Python def on
    its own def line that the baseline did not read excluded, scores as
    uncovered, as score_rows scores it, so the preview never passes what the
    next coverage run fails. Coverage values are
    the baseline's; the caller labels them stale. A legacy-identity refusal
    names BASELINE_RUN_ID, the run the baseline rows came from.

    A function nothing measured still scores at cov 0.0 and flag `untested`,
    the values this preview has always given it. `unjoined`, when passed,
    collects each such returned row so a caller can say so beside the number:
    a row whose scope no lane covers or asks for none, and a row the baseline
    holds nothing to join by name.
    """
    require_unambiguous(rows)
    require_unambiguous(baseline_scored, run_id=baseline_run_id)
    index = _overlay_index(rows, baseline_scored)
    shared = _shared_source_spans(rows, lane_scopes, cc_only_scopes)
    scored = []
    for row in rows:
        verdict = _cov_without_join(row, lane_scopes, cc_only_scopes)
        floor = _cov_floor(row, verdict, shared)
        joined = verdict or _floored_overlay_cov(row, shared, index)
        cov, flag, reason = joined or (0.0, "untested", "no-evidence")
        scored.append(_finish(row, cov, flag, target=target, scope_targets=scope_targets,
                              cov_reason=reason, cov_floor=floor))
        _collect_unjoined(unjoined, scored[-1], verdict is not None or joined is None)
    return scored


def _collect_unjoined(found: set | None, row: ScoredRow, stand_in: bool) -> None:
    if found is not None and stand_in:
        found.add(row)


# The flags a baseline row carries when a lane's artifact spoke about it.
_JOINED_FLAGS = ("measured", "excluded")


def _floored_overlay_cov(row, shared: dict, index: _OverlayIndex) -> tuple[float, str, str | None] | None:
    """Uncovered on a shared span, the floor score_rows gives a measured one.

    Joining by name there handed two functions edited onto one line their old
    separate numbers, and the preview called ok what the coverage run scores
    untested. Tests cannot lift the floor: only splitting the span can. An
    excluded function stays excluded on its own def line, as score_rows
    scores it.
    """
    if (row.path, row.start, row.end) in shared:
        return 0.0, "untested", "no-evidence"
    return _def_line_floor(row, _joined_overlay_cov(row, index))


class SharedSpanFold:
    """The source line spans more than one function declares in one run.

    The join cannot tell whose coverage is whose there, so each such function
    scores as uncovered and the run names the spans instead of ending. Filled
    while scoring; the caller reports it once.
    """

    def __init__(self) -> None:
        self.sites: list[list[InventoryRow]] = []

    def add(self, members: list[InventoryRow]) -> None:
        self.sites.append(members)


def _identity(row) -> tuple:
    """What separates two functions on one span: the name, and the occurrence
    that tells sibling callbacks on a line apart."""
    return row.long_name, row.occurrence


def _join_member(members: list, row) -> None:
    """A third function on the span joins its members; another copy of one that
    is already there (the same function in a second scope) does not."""
    if all(_identity(member) != _identity(row) for member in members):
        members.append(row)


def _shared_source_spans(rows, lane_scopes: set, cc_only_scopes) -> dict:
    """span -> the distinct functions declaring it, for spans more than one does."""
    first, collisions = {}, {}
    for row in rows:
        if _cov_without_join(row, lane_scopes, cc_only_scopes) is not None:
            continue
        span = row.path, row.start, row.end
        seen = first.setdefault(span, row)
        if _identity(seen) != _identity(row):
            _join_member(collisions.setdefault(span, [seen]), row)
    return collisions


def _ambiguous_spans(shared: dict, coverage_by_path: dict, start_index: dict) -> dict:
    """The shared spans a measurement would speak about, so the join would hand
    every function on the span one function's number.

    Through 0.7.4 this raised and ended the run. One consumer repo holds 591
    shared spans, 459 of them measured, so a run died on the first one it met
    and the repo never finished a coverage run at all. Refusing the ambiguous
    number is the specified behaviour; ending the run over it was not, the
    shape _note_unanalyzable settled for unreadable files.
    """
    ambiguous = {}
    for span, members in shared.items():
        if _span_join_cov(members[0], coverage_by_path, start_index)[1] == "measured":
            ambiguous[span] = members
    return ambiguous


# The files coverage.py reads. It is the one parser for Python, and it counts
# lines and arcs where istanbul counts calls per function.
_LINE_COUNTED_SUFFIXES = (".py",)


def shares_its_def_line(row) -> bool:
    """A Python function whose body starts on its `def` statement's last line.

    The `def` statement runs when the module is imported, and coverage.py
    counts lines and arcs, not calls: an uncalled `def one(x): return x` reads
    1 of its 2 branches covered, and a called one reads its line run. A body
    that starts on the line a multi-line signature's colon ends, or that goes
    on inside brackets, is read as that same statement. No test can tell a
    called def from an uncalled one there, so the function takes the
    shared-span floor and its remedy, split-lines. The reader marks the shape
    (`inline_body`); a row stored before the mark keeps the one-line test. The
    coverage run, rescore's preview and a rejudged packet all ask this one
    question. istanbul keeps a call counter per function, so a one-line
    TypeScript function keeps its number.
    """
    return ((row.start == row.end or row.inline_body == 1)
            and row.path.lower().endswith(_LINE_COUNTED_SUFFIXES))


def _joined_cov(row, ambiguous: dict, coverage_by_path: dict,
                start_index: dict) -> tuple[float, str, str]:
    """Uncovered on an ambiguous span or a def line, never the neighbour's
    number: the honest floor for a function whose measurement cannot be told
    from another's."""
    if (row.path, row.start, row.end) in ambiguous:
        return 0.0, "untested", "no-evidence"
    return _def_line_floor(row, _span_join_cov(row, coverage_by_path, start_index))


def _def_line_floor(row, joined: tuple[float, str, str | None] | None) -> tuple[float, str, str | None] | None:
    """Uncovered on a def line, where coverage.py cannot show a call. An
    excluded def or a silent-file row keeps its verdict; any other row (measured,
    unmatched, or no baseline row) floors with no-evidence."""
    if not shares_its_def_line(row):
        return joined
    if joined is not None and (joined[1] == "excluded" or joined[2] == "silent-file"):
        return joined
    return 0.0, "untested", "no-evidence"


def _cov_floor(row, verdict, shared: dict) -> str | None:
    """Which floor applies to a joinable row: shared-span when another function
    declares its span, def-line when a Python body starts on its def line, else
    None. Measured yet or not: tests would only make the span measured, and then
    it scores as uncovered."""
    if verdict is not None:
        return None
    if (row.path, row.start, row.end) in shared:
        return "shared-span"
    return "def-line" if shares_its_def_line(row) else None


def cov_floor_for(row, rows_of) -> str | None:
    """The row's coverage floor: the stored `cov_floor` when the run recorded
    `cov_reason`, else derived for a pre-0.9.0 row without calling `rows_of`
    unless the file's stored rows are needed for a shared-span check."""
    if row.cov_reason is not None:
        return row.cov_floor
    return _legacy_cov_floor(row, rows_of)


def _legacy_cov_floor(row, rows_of) -> str | None:
    """Pre-0.9.0 floor derivation through shares_its_def_line and _shared_source_spans."""
    if unjoined(row.flag) or row.remedy == "add-tests":
        return None
    if shares_its_def_line(row):
        return "def-line"
    if row.remedy == "split-lines":
        return "shared-span"
    return _shared_in_file(row, rows_of(row.path))


def _shared_in_file(row, file_rows) -> str | None:
    """Whether another joinable row in the file declares `row`'s source span."""
    joinable = [r for r in (row, *file_rows) if not unjoined(r.flag)]
    shared = _shared_source_spans(joinable, {r.scope for r in joinable}, ())
    return "shared-span" if (row.path, row.start, row.end) in shared else None


def _rows_by_path(rows, paths) -> dict[str, list[InventoryRow]]:
    by_path: dict[str, list[InventoryRow]] = {}
    for row in rows:
        if row.path in paths:
            by_path.setdefault(row.path, []).append(row)
    return by_path


def _fn_rank(fn: FnCoverage) -> tuple[float, int]:
    """Ranking key for merging records on one span: higher coverage wins,
    breaking ties by criterion precedence (branch > statement > invoked)."""
    cov, crit = fn.measure()
    return cov, _CRITERION_RANK[crit]


def _union_branch_triples(lanes: list[FileEvidence]) -> tuple[tuple[int, int, int], ...]:
    """Per-line maximum (total, covered) across line-evidence lanes."""
    by_line: dict[int, tuple[int, int]] = {}
    for ev in lanes:
        for line, total, covered in ev.branches:
            prev_t, prev_c = by_line.get(line, (0, 0))
            by_line[line] = (max(prev_t, total), max(prev_c, covered))
    return tuple((line, tot, cov) for line, (tot, cov) in sorted(by_line.items()))


def _union_line_evidence(lanes: list[FileEvidence]) -> FileEvidence:
    """Combine line-evidence lanes: union hit lines, keep lines missed by all,
    and take the per-line maximum on branch triples."""
    hit: set[int] = set()
    listed: set[int] = set()
    for ev in lanes:
        hit.update(ev.hit_lines)
        listed.update(ev.missed_lines)
    missed = listed - hit
    return FileEvidence(array("I", sorted(hit)), array("I", sorted(missed)),
                        _union_branch_triples(lanes))


def _union_arcs(lanes: list[FileEvidence]) -> dict[tuple[int, int], tuple[int, int]]:
    """(fn_start, fn_end) -> (total arcs, hit arcs) across all lanes' arcs."""
    by_span: dict[tuple[int, int], dict[tuple, bool]] = {}
    for ev in lanes:
        for start, end, key, hit in ev.arcs:
            span_arcs = by_span.setdefault((start, end), {})
            span_arcs[key] = span_arcs.get(key, False) or hit
    return {span: (len(arcs), sum(arcs.values())) for span, arcs in by_span.items()}


def _lane_missed_by_span(owners: dict, ev: FileEvidence) -> dict[tuple[int, int], set[int]]:
    """Map each owning (start, end) span to the lines this lane missed in it."""
    found: dict[tuple[int, int], set[int]] = {}
    for line in ev.missed_lines:
        span = owners.get((line, 0))
        if span is not None:
            found.setdefault((span[1], span[2]), set()).add(line)
    return found


def _missed_points(lanes: list[FileEvidence]) -> set[tuple[int, int]]:
    points: set[tuple[int, int]] = set()
    for ev in lanes:
        for line in ev.missed_lines:
            points.add((line, 0))
    return points


def _collect_span_missed(per_lane: list[dict[tuple[int, int], set[int]]]
                         ) -> dict[tuple[int, int], list[set[int]]]:
    keys: set[tuple[int, int]] = set()
    for lane_map in per_lane:
        keys.update(lane_map)
    return {span: [lane_map.get(span, set()) for lane_map in per_lane] for span in keys}


def _producer_spans(groups: Mapping[tuple[int, int], list[FnCoverage]]) -> list[list]:
    """Mutable spans for every group carrying a producer FnCoverage record."""
    return [["", start, end, False, 0, 0, 0, 0, (start, 0), None, (end, sys.maxsize)]
            for (start, end), group in sorted(groups.items())
            if _span_class(group) is FnCoverage]


def _missed_by_span(groups: Mapping[tuple[int, int], list[FnCoverage]],
                    lanes: list[FileEvidence]) -> dict[tuple[int, int], list[set[int]]]:
    """(start, end) -> one missed-line set per producer lane, innermost FnCoverage span."""
    spans = _producer_spans(groups) if len(lanes) >= 2 else []
    if not spans:
        return {}
    points = _missed_points(lanes)
    if not points:
        return {}
    owners = span_owners(spans, points, _LINE_OPENS)
    return _collect_span_missed([_lane_missed_by_span(owners, ev) for ev in lanes])


def _full_lane_count(fns: list[FnCoverage]) -> int:
    count = 0
    for fn in fns:
        if fn.statements_covered == fn.statements_total:
            count += 1
    return count


def _trim_absent_lanes(fns: list[FnCoverage], missed_sets: list[set[int]]) -> list[set[int]]:
    """Drop empty missed-line sets from lanes that did not measure this span."""
    if len(missed_sets) <= len(fns):
        return missed_sets
    nonempty = [s for s in missed_sets if s]
    empties = min(_full_lane_count(fns), len(missed_sets) - len(nonempty))
    return nonempty + [set() for _ in range(empties)]


def _statement_excess(stmt_fns: list[FnCoverage], kept: list[set[int]],
                      common: set[int]) -> int:
    if not common:
        return 0
    min_missed = min(fn.statements_total - fn.statements_covered for fn in stmt_fns)
    max_lines = max(len(s) for s in kept)
    return max(0, min_missed - max_lines)


def _stmt_fns(fns: list[FnCoverage]) -> list[FnCoverage]:
    return [fn for fn in fns if fn.statements_total > 0]


def _union_statements(fns: list[FnCoverage], missed_sets: list[set[int]]) -> tuple[int, int] | None:
    """Unioned (statements_total, statements_covered) from dead-line intersection."""
    stmt_fns = _stmt_fns(fns)
    if len(stmt_fns) < 2 or len(missed_sets) < 2:
        return None
    kept = _trim_absent_lanes(stmt_fns, missed_sets)
    if len(kept) < 2:
        return None
    common = set.intersection(*kept)
    total = max(fn.statements_total for fn in stmt_fns)
    excess = _statement_excess(stmt_fns, kept, common)
    return total, max(0, min(total, total - len(common) - excess))


def _has_any_branch(fns: list[FnCoverage]) -> bool:
    for fn in fns:
        if fn.branches_total > 0:
            return True
    return False


def _union_stmt_counts(measured: list[FnCoverage], b_tot: int,
                       span_missed: list[set[int]]) -> tuple[int, int] | None:
    if b_tot > 0 or not _has_any_branch(measured):
        return _union_statements(measured, span_missed)
    return None


def _any_invoked(measured: list[FnCoverage], b_cov: int, s_cov: int) -> bool:
    if b_cov > 0 or s_cov > 0:
        return True
    return any(fn.invoked for fn in measured)


def _union_record(measured: list[FnCoverage], best: FnCoverage, cls,
                  arc_counts: tuple[int, int] | None,
                  span_missed: list[set[int]]) -> FnCoverage | None:
    """Build the union record on one span when arcs or dead-line sets apply."""
    b_tot, b_cov = arc_counts or (0, 0)
    s_pair = _union_stmt_counts(measured, b_tot, span_missed)
    if b_tot == 0 and s_pair is None:
        return None
    s_tot, s_cov = s_pair or (best.statements_total, best.statements_covered)
    invoked = _any_invoked(measured, b_cov, s_cov)
    return cls(best.name, best.start, best.end, invoked, b_tot, b_cov, s_tot, s_cov, False, False)


def _span_class(group: list[FnCoverage]):
    for fn in group:
        if type(fn) is not _JoinedCoverage:
            return FnCoverage
    return _JoinedCoverage


def _choose_merged(measured: list[FnCoverage], best: FnCoverage, cls,
                   arc_counts: tuple[int, int] | None,
                   span_missed: list[set[int]]) -> FnCoverage:
    union = _union_record(measured, best, cls, arc_counts, span_missed)
    if union is not None and _fn_rank(union) > _fn_rank(best):
        return union
    return best


def _merge_span_group(group: list[FnCoverage], arc_counts: tuple[int, int] | None,
                      span_missed: list[set[int]]) -> FnCoverage:
    """Merge identical-span records from several lanes, floored at the best lane."""
    measured = [fn for fn in group if not fn.excluded]
    if not measured:
        return group[0]
    best = max(measured, key=_fn_rank)
    cls = _span_class(group)
    chosen = _choose_merged(measured, best, cls, arc_counts, span_missed)
    full = any(fn.full_listing for fn in group)
    return cls(chosen.name, chosen.start, chosen.end, chosen.invoked,
               chosen.branches_total, chosen.branches_covered,
               chosen.statements_total, chosen.statements_covered, False, full)


def _group_by_span(candidates: list[FnCoverage]) -> dict[tuple[int, int], list[FnCoverage]]:
    groups: dict[tuple[int, int], list[FnCoverage]] = {}
    for fn in candidates:
        groups.setdefault((fn.start, fn.end), []).append(fn)
    return groups


def _collapse_groups(groups: dict[tuple[int, int], list[FnCoverage]],
                     producer_lanes: list[FileEvidence]) -> list[FnCoverage]:
    arcs = _union_arcs(producer_lanes) if len(producer_lanes) >= 2 else {}
    missed = _missed_by_span(groups, producer_lanes)
    out = []
    for span, group in groups.items():
        if len(group) == 1:
            out.append(group[0])
        else:
            out.append(_merge_span_group(group, arcs.get(span), missed.get(span, [])))
    return out


def _collapse_path(candidates: list[FnCoverage],
                   producer_lanes: list[FileEvidence]) -> list[FnCoverage]:
    """Collapse identical-span candidates on one path using branch arcs and
    dead-line intersection when several lanes measured it."""
    if len(candidates) < 2:
        return candidates
    groups = _group_by_span(candidates)
    if len(groups) == len(candidates):
        return candidates
    return _collapse_groups(groups, producer_lanes)


def _apply_evidence(merged: dict, by_path: dict, evidence_by_path: Mapping) -> None:
    for path, lanes in evidence_by_path.items():
        joined = _joined_records(by_path.get(path, ()), lanes)
        if joined:
            merged[path] = [*merged.get(path, ()), *joined]
        elif lanes:
            merged.setdefault(path, [])


def _producer_lanes(evidence_by_path: Mapping | None, path: str) -> list[FileEvidence]:
    if not evidence_by_path:
        return []
    return [ev for ev in evidence_by_path.get(path, ()) if ev.hit_lines is None]


def _with_evidence(rows, coverage_by_path: dict, evidence_by_path: Mapping | None) -> dict:
    """Join line-evidence lanes onto each path's candidates and merge identical
    spans across lanes so statements and branch arcs union with the single-lane
    floor."""
    merged = dict(coverage_by_path)
    if evidence_by_path:
        _apply_evidence(merged, _rows_by_path(rows, evidence_by_path), evidence_by_path)
    for path, candidates in list(merged.items()):
        merged[path] = _collapse_path(candidates, _producer_lanes(evidence_by_path, path))
    return merged


def _joined_records(rows_of_path, lanes) -> list[FnCoverage]:
    line_lanes = [ev for ev in lanes if ev.hit_lines is not None]
    records = [fn for ev in line_lanes for fn in join_evidence(rows_of_path, ev)]
    if len(line_lanes) >= 2:
        records.extend(join_evidence(rows_of_path, _union_line_evidence(line_lanes)))
    return records


def score_rows(
    rows: list[InventoryRow],
    coverage_by_path: dict[str, list[FnCoverage]],
    *,
    lane_scopes: set[str],
    target: int = 6,
    scope_targets: dict[str, int] | None = None,
    cc_only_scopes: frozenset[str] = frozenset(),
    shared_spans: SharedSpanFold | None = None,
    evidence_by_path: Mapping[str, list[FileEvidence]] | None = None,
) -> list[ScoredRow]:
    """evidence_by_path maps a path to one FileEvidence per lane. Each lane's
    joined records join that path's candidates before the selection runs, so a
    joined record and a producer record are judged by one rule."""
    coverage_by_path = _with_evidence(rows, coverage_by_path, evidence_by_path)
    start_index = _start_index(coverage_by_path)
    shared = _shared_source_spans(rows, lane_scopes, cc_only_scopes)
    ambiguous = _ambiguous_spans(shared, coverage_by_path, start_index)
    for members in ambiguous.values():
        if shared_spans is not None:
            shared_spans.add(members)
    scored = []
    for r in rows:
        verdict = _cov_without_join(r, lane_scopes, cc_only_scopes)
        cov, flag, reason = verdict or _joined_cov(r, ambiguous, coverage_by_path, start_index)
        scored.append(_finish(r, cov, flag, target=target, scope_targets=scope_targets,
                              cov_reason=reason, cov_floor=_cov_floor(r, verdict, shared)))
    return scored
