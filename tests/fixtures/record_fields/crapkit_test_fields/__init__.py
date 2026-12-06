"""In-tree test adapter for the crapkit.record_fields entry-point seam."""
from __future__ import annotations

from crapkit.record_fields import RecordField


def _span_lines(row, _source: str | None) -> int:
    return row.end - row.start + 1


span_lines = RecordField(
    namespace="crapkit_test",
    name="span_lines",
    kind=int,
    compute=_span_lines,
)
