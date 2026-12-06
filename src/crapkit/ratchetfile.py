"""Admitted ratchet text, the stamps it carries, and one publication rule for every writer.

Every writer renders its marks through one of three stamp rules, so no command
picks a stamp of its own:

- `kept`: the write adds no measured number (move, merge, prune, the hook's
  grant), so both recorded stamps stay.
- `measured`: the write adds numbers this crapkit measured (verify's tighten
  and its grant), so it signs the running per-scope stamp, and a marked scope
  whose rules moved refuses it.
- `reseeded`: seed, the only write that replaces a recorded metric stamp, with
  the metric of the stored run it read.

Then `publish` replaces the admitted text, or refuses a change another writer made.

The file reads by `repotext.marks_text`: UTF-16 when a byte-order mark says
so, else UTF-8 with a BOM dropped, and each byte neither reads as U+FFFD. A
write keeps the encoding it read, and refuses when the read replaced a byte,
since the rewrite would save U+FFFD in place of the name that held it.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from functools import cached_property
import hashlib
import math
import os
from pathlib import Path
import stat
from tempfile import NamedTemporaryFile
from typing import NamedTuple

from .errors import ConfigError, ToolError
from .locks import exclusive_lock
from .ratchet import (MetricStamp, RatchetEntry, ScopeStamps, StampConflict, dump_ratchet, load_ratchet,
                      read_key_version, read_stamp, rescoped, stamp_conflict)
from .records import decode_record, encode_record, record_lines
from .repotext import marks_bytes, marks_codec, marks_text, unreadable_byte

REASONS_FILE = "crapkit-reasons.tsv"
_REASONS_HEADER = "path\tlong_name\tcrap\treason\tdate"


def _read(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ToolError(f"cannot read ratchet {path.name}: {exc}") from exc


def _digest(data: bytes | None) -> str | None:
    return None if data is None else hashlib.sha256(data).hexdigest()


def _lf(text: str | None) -> str | None:
    return None if text is None else text.replace("\r\n", "\n")


def _newline(text: str | None) -> str:
    """The line ending the file on disk already uses. A Windows checkout under
    core.autocrlf=true holds the marks as CRLF, and git reads them back as LF."""
    return "\r\n" if text and "\r\n" in text else "\n"


def _replace(path: Path, data: bytes) -> None:
    handle = NamedTemporaryFile(mode="wb", dir=path.parent, prefix=path.name + ".", suffix=".tmp",
                                delete=False)
    temporary = Path(handle.name)
    try:
        with handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if path.exists():
            temporary.chmod(stat.S_IMODE(path.stat().st_mode))
        os.replace(temporary, path)
    finally:
        handle.close()
        temporary.unlink(missing_ok=True)


def _refuse_replaced(sides) -> None:
    """A rewrite of marks whose read put U+FFFD in place of a byte would save
    U+FFFD where a name was, or drop the mark as a function that is gone."""
    for side in sides:
        if side.unreadable:
            raise ConfigError(f"{side.path.name} holds {side.unreadable}, which reads as U+FFFD, and "
                              "rewriting the file would save U+FFFD in its place; save it as UTF-8 "
                              "and rerun; file left unchanged")


@dataclass(frozen=True)
class RatchetFile:
    """`codec` is the encoding the file was read in and a write keeps;
    `unreadable` names the first byte the read replaced, or is None."""
    path: Path
    text: str | None
    sha256: str | None
    codec: str = "utf-8"
    unreadable: str | None = None

    @classmethod
    def read(cls, path: Path, *, required: bool = False) -> RatchetFile:
        data = _read(path)
        if data is None and required:
            raise ConfigError(f"ratchet input {path} is missing")
        if data is None:
            return cls(path.resolve(), None, None)
        return cls(path.resolve(), marks_text(data), _digest(data), marks_codec(data),
                   unreadable_byte(data))

    @classmethod
    def committed(cls, path: Path, data: bytes) -> RatchetFile:
        """The marks one commit held, read for judging and never published. A
        past revision reads by the rule today's file does and is never refused:
        the user may have deleted the file whose bytes it holds."""
        return cls(path.resolve(), marks_text(data), _digest(data), marks_codec(data),
                   unreadable_byte(data))

    @property
    def blank(self) -> bool:
        """True when there is no file, or it holds nothing but blank lines: no
        marks, no stamp, no header. A file with a stamp and no rows is not blank."""
        return not (self.text or "").strip()

    @cached_property
    def entries(self) -> list:
        """The marks, parsed once per read: verify's stamp guard places them in
        scopes before its lanes run, and its verdict reads the same list."""
        try:
            return load_ratchet(self.text or "")
        except ValueError as exc:
            raise ConfigError(f"unreadable ratchet file {self.path.name}: {exc}") from exc

    @property
    def metric_stamp(self) -> MetricStamp:
        """The metric the recorded marks were measured under; NONE when none is recorded."""
        return read_stamp(self.text or "")

    def stamp_conflict(self, metric: MetricStamp,
                       marked_scopes: frozenset = frozenset()) -> StampConflict | None:
        """How these marks and numbers `metric` produced differ, as verify
        weighs it; None when nothing does, or when no metric is recorded.
        `marked_scopes` are the scopes the config places these marks in."""
        return stamp_conflict(self.metric_stamp, metric, marked_scopes)

    def kept(self, entries: list, *, keys: int | None = None,
             new_file_stamp: MetricStamp = MetricStamp.NONE,
             read_with: tuple[RatchetFile, ...] = ()) -> str:
        """The text for a write that adds no measured number: both recorded stamps stay.

        A single-number file writes back the line it read, and a per-scope file
        its first line and every scope line. A file that does not exist yet
        records nothing, so it takes `new_file_stamp`: the running per-scope
        stamp, or the merge driver's merged stamp. `keys` is a key format
        identity proof just established; without one the recorded format stays.
        `read_with` are the other files whose marks reach the text: the merge
        driver's THEIRS.
        """
        stamp = new_file_stamp if self.text is None else self.metric_stamp
        return self._dump(entries, stamp, keys, read_with)

    def measured(self, entries: list, running: ScopeStamps, marked_scopes: frozenset, *,
                 keys: int | None = None) -> str:
        """The text for a write that adds numbers this crapkit measured: it signs `running`.

        A marked scope whose rules moved refuses it with the refusal verify
        gives before its lanes run; `marked_scopes` are the scopes the config
        places the recorded marks in. Any other file takes `running` whole: an
        unstamped file and a single-number file convert, which is the
        tighten's `restamped`, and a per-scope file's unmarked scopes take the
        running lines, since none of their marks vouches for an older rule.
        """
        running = self._vouched(running)
        conflict = self.stamp_conflict(running, marked_scopes)
        if conflict and conflict.refuses:
            raise ConfigError(conflict.refusal(self.path.name))
        return self._dump(entries, running, keys)

    def reseeded(self, entries: list, run_stamps: MetricStamp, *, scope: str | None = None,
                 keys: int | None = None) -> str:
        """seed's text, stamped with the metric of the run it read.

        Without `scope` the file takes `run_stamps` whole, so every scope takes
        the run's line and a scope the run does not hold drops its line. With
        it, only that scope's line changes (`ratchet.rescoped`)."""
        stamp = self._vouched(run_stamps) if scope is None else rescoped(self.metric_stamp, run_stamps, scope)
        return self._dump(entries, stamp, keys)

    def _vouched(self, metric: MetricStamp) -> MetricStamp:
        """A write that stamps numbers names the metric that produced them.

        NONE used to fall through to whatever stamp was there, so the
        new numbers took a label nobody had checked.
        """
        if not metric:
            raise ConfigError(f"a write that stamps numbers into {self.path.name} names no "
                              "metric, so it cannot vouch for them; the file was left unchanged")
        return metric

    def _dump(self, entries: list, metric: MetricStamp, keys: int | None, read_with=()) -> str:
        """The text a write would publish, refused here when it changes a file
        whose read replaced a byte: the override renders it before its alert
        fires, so a refusal leaves no alert and no audit row behind."""
        version = read_key_version(self.text or "") if keys is None else keys
        text = dump_ratchet(entries, stamp=metric, key_version=version, file_name=self.path.name)
        if _lf(text) != _lf(self.text):
            _refuse_replaced((self, *read_with))
        return text

    def publish(self, text: str) -> bool:
        """Replace the admitted text, or refuse a change another writer made."""
        lock = self.path.parent / ".crapkit" / (self.path.name + ".lock")
        try:
            with exclusive_lock(lock, label="ratchet publication"):
                return self._publish_locked(text)
        except OSError as exc:
            raise ToolError(f"cannot publish ratchet {self.path.name}: {exc}") from exc

    def _publish_locked(self, text: str) -> bool:
        """A text that differs from the admitted one only in line endings is the
        same marks, so the file is left alone; a real change keeps its endings
        and its encoding."""
        if _digest(_read(self.path)) != self.sha256:
            raise ConfigError(f"ratchet {self.path.name} changed during the command; "
                              "rerun against the current marks; file left unchanged")
        if _lf(text) == _lf(self.text):
            return False
        _replace(self.path, marks_bytes(_lf(text).replace("\n", _newline(self.text)), self.codec))
        return True


class ReasonEntry(NamedTuple):
    """One row of `crapkit-reasons.tsv`: path, key name, mark, reason, UTC date."""
    path: str
    long_name: str
    crap: float
    reason: str
    date: str


def reasons_path(marks_path: Path) -> Path:
    """`crapkit-reasons.tsv` beside `marks_path`."""
    return marks_path.parent / REASONS_FILE


def _finite_reason_mark(text: str) -> float:
    mark = float(text)
    if not math.isfinite(mark):
        raise ValueError("reason mark must be finite")
    return float(f"{mark:.4f}")


def _read_reason_row(line: str, number: int) -> ReasonEntry:
    try:
        parts = decode_record(line)
    except ValueError as exc:
        raise ValueError(f"reasons line {number} has an unreadable record: {exc}") from exc
    if len(parts) != 5:
        raise ValueError(f"reasons line {number} has {len(parts)} fields, expected 5: {line!r}")
    try:
        mark = _finite_reason_mark(parts[2])
    except ValueError as exc:
        raise ValueError(f"reasons line {number} has an unreadable mark: {line!r}") from exc
    return ReasonEntry(parts[0], parts[1], mark, parts[3], parts[4])


def read_reasons(text: str) -> tuple[list[ReasonEntry], list[str]]:
    """Every readable reason row, and one complaint per malformed line."""
    entries, complaints = [], []
    for number, line in enumerate(record_lines(text), 1):
        if not line.strip() or line == _REASONS_HEADER:
            continue
        try:
            entries.append(_read_reason_row(line, number))
        except ValueError as exc:
            complaints.append(str(exc))
    return entries, complaints


def load_reasons(text: str) -> list[ReasonEntry]:
    """Every reason row, refusing a file that holds a malformed line."""
    entries, complaints = read_reasons(text)
    if complaints:
        raise ValueError(complaints[0])
    return entries


def dump_reasons(entries: Iterable[ReasonEntry]) -> str:
    """Header plus one UTF-8 LF row per reason, sorted by `(path, long_name)`."""
    ordered = sorted(entries, key=lambda e: (e.path, e.long_name))
    rows = [encode_record((e.path, e.long_name, f"{e.crap:.4f}", e.reason, e.date)) for e in ordered]
    return "\n".join([_REASONS_HEADER, *rows]) + "\n"


def _follow_moves(prior: set[tuple[str, str]], written: set[tuple[str, str]],
                  moves) -> dict[tuple[str, str], tuple[str, str]]:
    """Explicit `(old, new)` moves plus same-file `keys.pair_moves` pairings."""
    from .keys import pair_moves

    dest = dict(moves)
    dropped = prior - written - dest.keys()
    added = written - prior - set(dest.values())
    for path in sorted({key[0] for key in dropped} & {key[0] for key in added}):
        dest.update(pair_moves(path, dropped, added).pairs)
    return dest


def _follow_rows(entries: list[ReasonEntry], written: set[tuple[str, str]],
                 move_map: dict[tuple[str, str], tuple[str, str]]) -> dict[tuple[str, str], ReasonEntry]:
    """Keep rows still in `written`, re-key rows mapped into `written`, drop the rest."""
    from .keys import MarkIndex

    out: dict[tuple[str, str], ReasonEntry] = {}
    moved: list[tuple[tuple[str, str], ReasonEntry]] = []
    for key, entry in MarkIndex(entries).working_copy().items():
        if key in written:
            out[key] = entry
        elif (dest := move_map.get(key)) in written:
            moved.append((dest, entry._replace(path=dest[0], long_name=dest[1])))
    for dest, entry in moved:
        out.setdefault(dest, entry)
    return out


@dataclass(frozen=True)
class ReasonsFile:
    """`crapkit-reasons.tsv` beside `RatchetFile`, decoded through `marks_text`
    and published under the same lock and digest guard as UTF-8 with LF."""
    path: Path
    text: str | None
    sha256: str | None
    codec: str = "utf-8"
    unreadable: str | None = None

    @classmethod
    def read(cls, path: Path) -> ReasonsFile:
        data = _read(path)
        if data is None:
            return cls(path.resolve(), None, None)
        return cls(path.resolve(), marks_text(data), _digest(data), marks_codec(data),
                   unreadable_byte(data))

    @classmethod
    def committed(cls, path: Path, data: bytes) -> ReasonsFile:
        """One committed revision of the sidecar, decoded for reading only."""
        return cls(path.resolve(), marks_text(data), _digest(data), marks_codec(data),
                   unreadable_byte(data))

    @property
    def blank(self) -> bool:
        return not (self.text or "").strip()

    @cached_property
    def entries(self) -> list[ReasonEntry]:
        try:
            return load_reasons(self.text or "")
        except ValueError as exc:
            raise ConfigError(f"unreadable reasons file {self.path.name}: {exc}") from exc

    def reasons_map(self) -> dict[tuple[str, str], str]:
        """Read-only `(path, long_name) -> reason`, salvaging readable rows."""
        from .keys import MarkIndex

        entries, _ = read_reasons(self.text or "")
        return {key: entry.reason for key, entry in MarkIndex(entries).working_copy().items()}

    def merged(self, added: Iterable[RatchetEntry], reason: str, date: str) -> str:
        """Existing rows merged with one row per added mark, sorted by key."""
        from .keys import MarkIndex

        by_key = MarkIndex(self.entries).working_copy()
        for key, entry in MarkIndex(added).working_copy().items():
            by_key[key] = ReasonEntry(entry.path, entry.long_name, entry.crap, reason, date)
        text = dump_reasons(by_key.values())
        if _digest(_lf(text).encode("utf-8")) != self.sha256:
            _refuse_replaced((self,))
        return text

    def _followed_rows(self, prior_entries: Iterable[RatchetEntry],
                       written_entries: Iterable[RatchetEntry],
                       moves=()) -> dict[tuple[str, str], ReasonEntry]:
        from .keys import MarkIndex

        prior = set(MarkIndex(prior_entries).keys())
        written = set(MarkIndex(written_entries).keys())
        return _follow_rows(self.entries, written, _follow_moves(prior, written, moves))

    def follow_text(self, prior_entries: Iterable[RatchetEntry],
                    written_entries: Iterable[RatchetEntry], moves=()) -> str | None:
        """Followed sidecar text validated before marks publish; None when the sidecar is absent."""
        if self.text is None:
            return None
        return self.follow_merged(prior_entries, written_entries, (), "", "", moves)

    def follow(self, prior_entries: Iterable[RatchetEntry],
               written_entries: Iterable[RatchetEntry], moves=()) -> bool:
        """Keep existing sidecar rows in step after a marks publish; never creates the sidecar."""
        return self.publish(self.follow_text(prior_entries, written_entries, moves))

    def follow_merged(self, prior_entries: Iterable[RatchetEntry],
                      written_entries: Iterable[RatchetEntry],
                      added: Iterable[RatchetEntry], reason: str, date: str,
                      moves=()) -> str:
        """Followed existing rows merged with one row per added mark, sorted by key."""
        from .keys import MarkIndex

        by_key = self._followed_rows(prior_entries, written_entries, moves) if self.text is not None else {}
        for key, entry in MarkIndex(added).working_copy().items():
            by_key[key] = ReasonEntry(entry.path, entry.long_name, entry.crap, reason, date)
        text = dump_reasons(by_key.values())
        if _digest(_lf(text).encode("utf-8")) != self.sha256:
            _refuse_replaced((self,))
        return text

    def publish(self, text: str | None) -> bool:
        """Replace the sidecar as UTF-8 LF, or refuse a concurrent edit. None is a no-op."""
        if text is None:
            return False
        lock = self.path.parent / ".crapkit" / (self.path.name + ".lock")
        try:
            with exclusive_lock(lock, label="reasons publication"):
                return self._publish_locked(text)
        except OSError as exc:
            raise ToolError(f"cannot publish reasons {self.path.name}: {exc}") from exc

    def _publish_locked(self, text: str) -> bool:
        if _digest(_read(self.path)) != self.sha256:
            raise ConfigError(f"reasons {self.path.name} changed during the command; "
                              "rerun against the current marks; file left unchanged")
        data = _lf(text).encode("utf-8")
        if _digest(data) == self.sha256:
            return False
        _refuse_replaced((self,))
        _replace(self.path, data)
        return True
