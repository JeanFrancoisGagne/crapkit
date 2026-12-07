"""Canonical inventory rows and exports. Pure.

Scored rows carry no timestamps and sort totally, so identical inputs produce
byte-identical exports; run metadata lives on the run row in the store, never here.
"""
from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from typing import NamedTuple

from .keys import lookup
from .merge import FunctionRecord
from .records import encode_record


class InventoryRow(NamedTuple):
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
    cognitive: int = 0  # Sonar-spec cognitive complexity; reporting only, never gated
    occurrence: int = 0  # Positive source order on one start line; 0 is legacy
    inline_body: int = 0  # FunctionRecord.inline_body: stored, never exported


# The export's columns end at occurrence. inline_body is an input the run
# applies to cov, flag and remedy, and those are what a reader of the export
# acts on, so a portable file keeps the columns every crapkit reads.
INVENTORY_COLUMNS = InventoryRow._fields[:InventoryRow._fields.index("inline_body")]


def build_inventory_rows(by_scope: dict[str, list[FunctionRecord]]) -> list[InventoryRow]:
    rows = [
        InventoryRow(scope, r.path, r.long_name, r.start, r.end,
                     r.ccn_std, r.ccn_mod, r.ccn, r.nloc, r.params, r.nesting,
                     r.cognitive, r.occurrence, r.inline_body)
        for scope, records in by_scope.items()
        for r in records
    ]
    rows.sort(key=lambda r: (r.scope, r.path, r.start, r.occurrence, r.end, r.long_name))
    return rows


def tail_field_names(
    fields: Mapping[tuple[str, str, int, int], Mapping[str, object]] | None,
) -> tuple[str, ...]:
    """Sorted extension field names present across a run's row-field map."""
    if not fields:
        return ()
    return tuple(sorted({name for per_row in fields.values() for name in per_row}))


def format_tail_value(value: object) -> str:
    """Format one extension field value for a TSV tail cell; None is empty."""
    if value is None:
        return ""
    if type(value) is bool:
        return "true" if value else "false"
    if type(value) is float:
        return repr(value)
    return str(value)


def tail_cells(
    row,
    fields: Mapping[tuple[str, str, int, int], Mapping[str, object]] | None,
    names: tuple[str, ...],
) -> tuple[str, ...]:
    """Formatted tail cells for one row in `names` order."""
    if not names:
        return ()
    row_fields = fields.get(lookup(row), {}) if fields else {}
    return tuple(format_tail_value(row_fields.get(name)) for name in names)


def tsv_lines(
    rows: Iterable[InventoryRow],
    fields: Mapping[tuple[str, str, int, int], Mapping[str, object]] | None = None,
) -> Iterator[str]:
    """The export document, one newline-terminated line at a time.

    A generator, not a joined string: at 140k functions the list of lines plus
    the joined document cost 44 MiB of transient copies of rows that already
    exist. The caller writes these straight to a file opened with
    newline="\\n", which is where the byte-identical guarantee is kept.
    """
    names = tail_field_names(fields)
    yield "\t".join((*INVENTORY_COLUMNS, *names)) + "\n"
    width = len(INVENTORY_COLUMNS)
    for r in rows:
        yield encode_record((*r[:width], *tail_cells(r, fields, names))) + "\n"
