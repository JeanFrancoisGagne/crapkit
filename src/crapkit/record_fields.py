"""Extender record-field hook: entry-point discovery and per-run computation.

Installed distributions register `RecordField` objects under the entry-point
group `crapkit.record_fields`. `inventory`, `coverage` and `verify` compute
each registered field once per row and store values beside the run; read-side
commands never import extender code.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
from functools import cache
import importlib.metadata
import math
from pathlib import Path
import re
import sys
from typing import NamedTuple

from . import keys, packet, repotext
from .errors import ConfigError

ENTRY_POINT_GROUP = "crapkit.record_fields"
_PART = re.compile(r"[a-z][a-z0-9_]*")
_VALID_KINDS = (int, float, str, bool)


class RecordField(NamedTuple):
    """One extender-registered per-row field computed at run write time."""
    namespace: str
    name: str
    kind: type
    compute: Callable[[object, str | None], object]

    @property
    def full_name(self) -> str:
        """Namespaced column and JSON key (`namespace.name`)."""
        return f"{self.namespace}.{self.name}"


def _dist_name(ep) -> str:
    dist = getattr(ep, "dist", None)
    return dist.name if dist is not None else "unknown distribution"


def _warn(message: str) -> None:
    print(f"crapkit: {message}", file=sys.stderr)


def _name_problem(namespace: object, name: object) -> str | None:
    """Reason a field's namespace or name fails the naming rule, or None."""
    if namespace == "crapkit":
        return "namespace 'crapkit' is reserved; rename the field under your own namespace"
    for label, part in (("namespace", namespace), ("name", name)):
        if not isinstance(part, str) or not _PART.fullmatch(part):
            return (f"invalid field {label} {part!r} (must match [a-z][a-z0-9_]*); "
                    "rename it using lowercase ASCII letters, digits and underscores starting with a letter")
    return None


def _validate_field(field: RecordField) -> str | None:
    """Reason a RecordField is invalid, or None when it may register."""
    bad = _name_problem(field.namespace, field.name)
    if bad is not None:
        return bad
    if field.kind not in _VALID_KINDS or not callable(field.compute):
        return "declare kind as int, float, str or bool with a callable compute"
    return None


def _load_entry_point(ep) -> tuple[RecordField, str] | None:
    """Load and validate one entry point, warning once and skipping on failure."""
    dist = _dist_name(ep)
    try:
        obj = ep.load()
    except Exception as exc:
        _warn(f"record_fields entry point {ep.name!r} from {dist} failed to import ({exc}); "
              f"fix or uninstall {dist} (skipped)")
        return None
    if not isinstance(obj, RecordField):
        _warn(f"record_fields entry point {ep.name!r} from {dist} returned "
              f"{type(obj).__name__}, not a RecordField; export a RecordField instance (skipped)")
        return None
    reason = _validate_field(obj)
    if reason is not None:
        _warn(f"record_fields entry point {ep.name!r} from {dist}: {reason} (skipped)")
        return None
    return obj, dist


def _record_unique(found: dict[str, tuple[RecordField, str]],
                   field: RecordField, dist: str) -> None:
    """Record a field or refuse a duplicate `namespace.name` across distributions."""
    key = field.full_name
    if key in found:
        first = found[key][1]
        raise ConfigError(
            f"duplicate record field {key!r} declared by both {first!r} and {dist!r}; "
            "rename one field or uninstall one distribution")
    found[key] = (field, dist)


@cache
def registered() -> tuple[RecordField, ...]:
    """Discover installed record fields once per process via importlib.metadata."""
    eps = sorted(importlib.metadata.entry_points(group=ENTRY_POINT_GROUP),
                 key=lambda ep: (_dist_name(ep), ep.name, ep.value))
    found: dict[str, tuple[RecordField, str]] = {}
    for ep in eps:
        loaded = _load_entry_point(ep)
        if loaded is None:
            continue
        field, dist = loaded
        _record_unique(found, field, dist)
    return tuple(pair[0] for _, pair in sorted(found.items()))


def field_kinds() -> dict[str, str]:
    """Declared storage kind name per registered `namespace.name`."""
    return {field.full_name: field.kind.__name__ for field in registered()}


def _coerce_float(value: object) -> tuple[bool, object]:
    """Accept finite floats and widen ints, rejecting NaN/Inf so JSON stays RFC 8259 valid."""
    if type(value) is int:
        return True, float(value)
    if type(value) is float:
        if math.isfinite(value):
            return True, value
        return False, f"expected finite float, got {value!r}"
    return False, f"expected float, got {type(value).__name__}"


def _coerce_value(value: object, kind: type) -> tuple[bool, object]:
    """Check `value` against `kind` strictly: bool is not int, int widens to finite float."""
    if value is None:
        return True, None
    if kind is float:
        return _coerce_float(value)
    if type(value) is kind:
        return True, value
    return False, f"expected {kind.__name__}, got {type(value).__name__}"


def _warn_once(warned: set[str], field: RecordField, row, reason: str) -> None:
    """Emit one stderr warning per field per run, naming the first failing row."""
    name = field.full_name
    if name not in warned:
        warned.add(name)
        _warn(f"record field {name!r} failed on {row.path}:{row.start} {row.long_name} "
              f"({reason}); storing null")


def _eval_field(field: RecordField, row, source: str | None, warned: set[str]) -> object:
    """Compute and validate one field on one row, returning None on failure."""
    try:
        raw = field.compute(row, source)
    except Exception as exc:
        _warn_once(warned, field, row, str(exc) or type(exc).__name__)
        return None
    ok, value = _coerce_value(raw, field.kind)
    if not ok:
        _warn_once(warned, field, row, str(value))
        return None
    return value


def _file_text(root: Path, rel: str, texts: dict[str, str | None]) -> str | None:
    """Read each source file at most once per run through repotext.source_text."""
    if rel not in texts:
        path = root / rel
        texts[rel] = repotext.source_text(path.read_bytes()) if path.is_file() else None
    return texts[rel]


def compute_for_run(root: Path, rows: Iterable) -> dict[tuple[str, str, int, int], dict[str, object]]:
    """Compute every registered record field for each row, keyed by keys.lookup(row)."""
    fields = registered()
    if not fields:
        return {}
    texts: dict[str, str | None] = {}
    warned: set[str] = set()
    values: dict[tuple[str, str, int, int], dict[str, object]] = {}
    for row in rows:
        source = packet.function_source(_file_text(root, row.path, texts), row.start, row.end)
        values[keys.lookup(row)] = {
            field.full_name: _eval_field(field, row, source, warned)
            for field in fields
        }
    return values
