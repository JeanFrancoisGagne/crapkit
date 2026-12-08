"""Marker-bounded crapkit instructions block for a repository's AGENTS.md."""
from __future__ import annotations

import hashlib
import re
import tempfile
from pathlib import Path
from typing import NamedTuple

from . import repotext
from .errors import ConfigError, ToolError

BEGIN_MARKER = "<!-- crapkit:begin -->"
END_MARKER = "<!-- crapkit:end -->"
_LINE_RE = re.compile(r"[^\n]*(?:\n|$)")


class Outcome(NamedTuple):
    """Result of writing or checking the AGENTS.md block."""
    status: str  # "written", "unchanged", or "refused"
    sha256: str
    reason: str = ""


class Plan(NamedTuple):
    """Planned AGENTS.md block update before any bytes touch disk."""
    status: str  # "write", "unchanged", or "refused"
    sha256: str
    content: bytes | None = None
    reason: str = ""


class _MarkerHit(NamedTuple):
    lineno: int
    start: int
    end: int
    line: str


def _canonical(block_text: str) -> str:
    return block_text.replace("\r\n", "\n").rstrip("\n") + "\n"


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def block_sha256(block_text: str) -> str:
    """SHA-256 hex digest of the canonical LF-delimited bytes inside the markers."""
    return _sha256_text(_canonical(block_text))


def render_block(ceiling: int, skills_dir: str = ".agents/skills") -> str:
    """Short ASCII instructions block for AGENTS.md naming the repo's ceiling
    and where the crapkit skills sit."""
    return (
        "## crapkit\n"
        "\n"
        f"- Commits are gated on per-function CRAP; this repo's ceiling is {ceiling}.\n"
        "- Run `crapkit next-item` or `crapkit brief` before editing a flagged function.\n"
        f"- Decompose any function above the ceiling of {ceiling} rather than raising it.\n"
        f"- crapkit skills live in `{skills_dir}` (`crapkit`, `crapkit-onboard`, `crapkit-recover`).\n"
    )


def _wrapped(canonical: str, newline: str) -> str:
    return f"{BEGIN_MARKER}\n{canonical}{END_MARKER}\n".replace("\n", newline)


def _marker_hits(text: str, marker: str) -> list[_MarkerHit]:
    hits: list[_MarkerHit] = []
    for lineno, match in enumerate(_LINE_RE.finditer(text), start=1):
        line = match.group(0)
        if not line:
            continue
        for _ in range(line.count(marker)):
            hits.append(_MarkerHit(lineno, match.start(), match.end(), line))
    return hits


def _lines_list(hits: list[_MarkerHit]) -> str:
    return ", ".join(str(hit.lineno) for hit in hits)


def _duplicate_error(label: str, marker: str, hits: list[_MarkerHit]) -> str | None:
    if len(hits) > 1:
        return f"{label}: multiple {marker} markers on lines {_lines_list(hits)}"
    return None


def _missing_pair_error(label: str, begins: list[_MarkerHit], ends: list[_MarkerHit]) -> str | None:
    if begins and not ends:
        return f"{label}: {BEGIN_MARKER} on line {begins[0].lineno} has no matching {END_MARKER}"
    if ends and not begins:
        return f"{label}: {END_MARKER} on line {ends[0].lineno} has no matching {BEGIN_MARKER}"
    return None


def _pair_order_error(label: str, begin: _MarkerHit, end: _MarkerHit) -> str | None:
    if end.lineno < begin.lineno:
        return f"{label}: {END_MARKER} on line {end.lineno} appears before {BEGIN_MARKER} on line {begin.lineno}"
    if end.lineno == begin.lineno:
        return f"{label}: {BEGIN_MARKER} and {END_MARKER} share line {begin.lineno}"
    if begin.line.strip() != BEGIN_MARKER:
        return f"{label}: {BEGIN_MARKER} on line {begin.lineno} must sit on its own line"
    if end.line.strip() != END_MARKER:
        return f"{label}: {END_MARKER} on line {end.lineno} must sit on its own line"
    return None


def _validate_markers(label: str, begins: list[_MarkerHit], ends: list[_MarkerHit]) -> str | None:
    error = (_duplicate_error(label, BEGIN_MARKER, begins)
             or _duplicate_error(label, END_MARKER, ends)
             or _missing_pair_error(label, begins, ends))
    if error or not begins:
        return error
    return _pair_order_error(label, begins[0], ends[0])


def _append_block(text: str, canonical: str, newline: str) -> str:
    wrapped = _wrapped(canonical, newline)
    if not text:
        return wrapped
    if text.endswith(newline * 2):
        return text + wrapped
    sep = newline if text.endswith((newline, "\n")) else newline * 2
    return text + sep + wrapped


def _plan_replace(text: str, bom: bytes, begin: _MarkerHit, end: _MarkerHit,
                  canonical: str, want_sha: str, recorded_sha: str | None,
                  overwrite: bool, newline: str, label: str) -> Plan:
    existing = text[begin.end:end.start]
    existing_lf = existing.replace("\r\n", "\n")
    if existing_lf == canonical:
        return Plan("unchanged", want_sha)
    if not overwrite and _sha256_text(existing_lf) != recorded_sha:
        return Plan("refused", "", None,
                    f"refused to overwrite edited {label} - pass --overwrite-skills to replace it")
    updated = text[:begin.end] + canonical.replace("\n", newline) + text[end.start:]
    return Plan("write", want_sha, bom + updated.encode("utf-8"))


def _plan_existing(text: str, bom: bytes, canonical: str, want_sha: str,
                   recorded_sha: str | None, overwrite: bool, label: str) -> Plan:
    begins = _marker_hits(text, BEGIN_MARKER)
    ends = _marker_hits(text, END_MARKER)
    error = _validate_markers(label, begins, ends)
    if error is not None:
        return Plan("refused", "", None, error)
    newline = "\r\n" if "\r\n" in text else "\n"
    if not begins:
        updated = _append_block(text, canonical, newline)
        return Plan("write", want_sha, bom + updated.encode("utf-8"))
    return _plan_replace(text, bom, begins[0], ends[0], canonical, want_sha,
                         recorded_sha, overwrite, newline, label)


def _io_error(verb: str, label: str, exc: OSError) -> ToolError:
    return ToolError(f"cannot {verb} {label}: {exc.strerror or exc}")


def _read_existing(path: Path, label: str) -> tuple[str, bytes]:
    """Inspect and read `path` before planning, turning OSError into ToolError."""
    try:
        if not path.exists():
            return ("missing", b"")
        if path.is_dir():
            return ("dir", b"")
        return ("file", path.read_bytes())
    except OSError as exc:
        raise _io_error("read", label, exc) from None


def check_writable(path: Path, *, label: str = "AGENTS.md") -> None:
    """Verify `path` can be created or overwritten without modifying bytes."""
    try:
        if path.exists():
            with path.open("r+b"):
                pass
            return
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".crapkit-agents-", delete=True):
            pass
    except OSError as exc:
        raise _io_error("write", label, exc) from None


def plan(path: Path, block_text: str, recorded_sha: str | None = None, *,
         overwrite: bool = False, label: str = "AGENTS.md") -> Plan:
    """Plan the AGENTS.md block update without writing to disk."""
    canonical = _canonical(block_text)
    want_sha = _sha256_text(canonical)
    kind, raw = _read_existing(path, label)
    if kind == "missing":
        return Plan("write", want_sha, _wrapped(canonical, "\n").encode("utf-8"))
    if kind == "dir":
        return Plan("refused", "", None, f"cannot write {label}: it is a directory")
    try:
        text = repotext.repo_bytes_text(raw, label)
    except ConfigError as exc:
        return Plan("refused", "", None, str(exc))
    bom = raw[:len(raw) - len(text.encode("utf-8"))]
    return _plan_existing(text, bom, canonical, want_sha, recorded_sha, overwrite, label)


def write_planned(path: Path, planned: Plan, *, label: str = "AGENTS.md") -> Outcome:
    """Apply a Plan returned by `plan()`, turning OS write failures into ToolError."""
    if planned.status != "write":
        return Outcome(planned.status, planned.sha256, planned.reason)
    assert planned.content is not None
    try:
        path.write_bytes(planned.content)
    except OSError as exc:
        raise _io_error("write", label, exc) from None
    return Outcome("written", planned.sha256)


def write(path: Path, block_text: str, recorded_sha: str | None = None, *,
          overwrite: bool = False, label: str = "AGENTS.md") -> Outcome:
    """Write or update the marker-bounded block in `path`, keeping line ends
    and text outside the markers byte-identical."""
    planned = plan(path, block_text, recorded_sha, overwrite=overwrite, label=label)
    return write_planned(path, planned, label=label)
