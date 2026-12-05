"""The audited override: three records or nothing.

An exemption exists only if all three surfaces carry it: the alert (a human
channel sees one line), the committed ratchet (the debt is diff-visible), and
the snapshot store (the run remembers). The alert fires first because it is the
step most likely to fail; a partial override fails loudly and grants nothing.
No environment-variable or silent bypass exists anywhere in crapkit.
"""
from __future__ import annotations

from datetime import datetime, timezone
import os
import subprocess
from pathlib import Path

from .errors import ConfigError, ToolError
from .keys import MarkIndex, stated_key
from .plaintext import printed_text
from .ratchet import RatchetEntry, ScopeStamps
from .ratchetfile import RatchetFile, ReasonsFile, reasons_path
from .repotext import child_input, os_text
from .store import SnapshotStore
from .verify import GateViolation


# One crapkit.toml line per shell that runs alert_command (subprocess with
# shell=True): sh has `cat`; cmd.exe has none, and `findstr "^"` echoes every
# line of its stdin. Both append the alert to .crapkit/alerts.log.
POSIX_ALERT_EXAMPLE = 'alert_command = "cat >> .crapkit/alerts.log"'
WINDOWS_ALERT_EXAMPLE = """alert_command = 'findstr "^" >> .crapkit/alerts.log'"""


def alert_example() -> str:
    """The alert_command line a refusal hands the user, for this platform's shell."""
    return WINDOWS_ALERT_EXAMPLE if os.name == "nt" else POSIX_ALERT_EXAMPLE


def record_override(
    *,
    store: SnapshotStore,
    run_id: int,
    root: Path,
    ratchet_file: str,
    alert_command: str,
    violations: list[GateViolation],
    reason: str,
    raise_marks: bool = True,
    key_version: int | None = None,
    identity_rows=None,
    ratchet_input: RatchetFile | None = None,
    metric: ScopeStamps,
    marked_scopes: frozenset = frozenset(),
) -> None:
    """`metric` is the running per-scope stamp, and every caller names it.
    A measured grant (verify's, which may raise a mark) signs it, and is
    refused by a scope in `marked_scopes` whose rules moved, the refusal verify
    itself gives, and by `MetricStamp.NONE`. The hook's grant
    (`raise_marks=False`) synthesizes its numbers from ccn alone and compares
    no mark, so it keeps the recorded stamps and needs no `marked_scopes`: a
    stale file stays stale and verify keeps refusing it. `metric` then stamps
    only a file the grant creates.

    `reason` comes from argv or CRAPKIT_OVERRIDE_REASON, which can hold a byte
    that is not UTF-8; the alert and the audit both carry it as U+FFFD, where
    the store refused it after the alert had already gone out."""
    reason = os_text(reason)
    saved = ratchet_input or RatchetFile.read(root / ratchet_file)
    granted = _granted_marks(saved.entries, violations, raise_marks=raise_marks)
    text = _checked_grant_text(saved, granted, raise_marks=raise_marks, keys=key_version,
                               metric=metric, marked_scopes=marked_scopes)
    _validate_override_keys(text, identity_rows, key_version)
    _require_auditable_override(reason, alert_command)
    added = _added_marks(saved, granted)
    sidecar, reasons_text = _checked_reasons(saved, granted, added, reason, raise_marks=raise_marks)
    _alert_or_refuse(alert_command, root, violations, reason)

    # Audit before grant: the snapshot record lands BEFORE the ratchet write,
    # because the ratchet entry is the functional exemption. A failure between
    # the two leaves an audit trail with no grant, never a grant with no trail.
    store.write_overrides(run_id, [(*stated_key(v), v.crap, reason) for v in violations])

    # A hook grant that only keeps marks changes no value, so it leaves both
    # files' bytes alone: a re-render would add a key-format line to a file a
    # release before 0.8.1 wrote and pad a hand-typed 7.5 to 7.5000.
    if raise_marks or added:
        saved.publish(text)  # the functional exemption: the debt enters the ratchet, diff-visible
        if reasons_text is not None:
            sidecar.publish(reasons_text)


def _utc_date() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _added_marks(saved: RatchetFile, granted: list[RatchetEntry]) -> list[RatchetEntry]:
    """Marks the grant enters that the marks file did not hold yet."""
    index = MarkIndex(saved.entries)
    return [entry for entry in granted if (entry.path, entry.long_name) not in index]


def _checked_reasons(saved: RatchetFile, granted: list[RatchetEntry],
                     added: list[RatchetEntry], reason: str, *,
                     raise_marks: bool) -> tuple[ReasonsFile, str | None]:
    """Sidecar text beside the grant, checked before the alert fires.

    A grant adding no mark under `raise_marks=False` (a marked refusal) leaves
    both files alone. Adding marks creates the sidecar when absent; a grant
    adding none under `raise_marks=True` follows an existing sidecar only.
    """
    sidecar = ReasonsFile.read(reasons_path(saved.path))
    if not added and (not raise_marks or sidecar.text is None):
        return sidecar, None
    return sidecar, sidecar.follow_merged(saved.entries, granted, added, reason, _utc_date())


def _validate_override_keys(text: str, rows, key_version: int | None) -> None:
    """Reject a mixed-format grant before its alert or either durable record."""
    if rows is None or key_version != 0:
        return
    from .ratchet import checked_key_version

    try:
        checked_key_version(text, rows)
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc


def _checked_grant_text(saved: RatchetFile, granted: list[RatchetEntry], *,
                        raise_marks: bool, keys: int | None, metric: ScopeStamps,
                        marked_scopes: frozenset) -> str:
    """The marks file after the grant, refused before any side effect when a
    reader cannot prove its keys.

    Both texts are checked. The saved marks can already lack proof. The grant
    text can lack it too: a kept analysis 9 stamp gives the `(anonymous)` key
    the grant adds no proof, and every later reader, seed included, refused the
    file it wrote.
    """
    _check_reader(saved.text or "")
    text = _grant_text(saved, granted, raise_marks=raise_marks, keys=keys, metric=metric,
                       marked_scopes=marked_scopes)
    _check_reader(text)
    return text


def _check_reader(text: str) -> None:
    from .ratchet import check_reader_keys

    try:
        check_reader_keys(text)
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc


def _require_auditable_override(reason: str, alert_command: str) -> None:
    """Refuse an override that could not be audited even if every step succeeded."""
    if not reason.strip():
        raise ConfigError("an override requires a non-empty reason")
    if not alert_command.strip():
        raise ConfigError(
            "no alert_command configured - the override requires a visible alert line; "
            f"set [crapkit] alert_command in crapkit.toml, for example {alert_example()}")


# What a refusal over a failed alert tells its reader to do.
ALERT_FIX = "rerun once [crapkit] alert_command in crapkit.toml exits 0"


def _alert_or_refuse(alert_command: str, root: Path, violations: list[GateViolation],
                     reason: str) -> None:
    """Put the debt in front of a human first; a silent alert grants nothing."""
    summary = "; ".join(f"{v.path}:{v.start} {v.long_name} crap={v.crap:.1f}" for v in violations)
    line = f"crapkit OVERRIDE ({reason}): {summary}"
    # The line reaches the alert command on stdin, never interpolated into the
    # shell string: function names come from analyzed source and are not shell-safe.
    code, printed = send_alert(alert_command, root, line + "\n")
    if code != 0:
        raise ToolError(f"{alert_failed('override', code, printed)} - no alert, no override; {ALERT_FIX}")


def alert_failed(what: str, code: int, printed: str) -> str:
    """The head of a failed alert's refusal: the exit code, then what the
    command printed, or that it printed nothing. An empty quote left the
    reader a colon and two spaces where the reason belongs."""
    said = f": {printed}" if printed else " and printed nothing"
    return f"{what} alert command failed (exit {code}){said}"


def send_alert(alert_command: str, root: Path, text: str) -> tuple[int, str]:
    """Hand `text` to the alert command on stdin, and return its exit code and
    the last 300 characters it printed as plain text with LF line ends: stderr
    when it holds text once its escape codes are gone, else stdout.

    The bytes are `repotext.child_input`'s: UTF-8 with LF line ends on every
    OS. A text-mode pipe turned each LF into CR LF on Windows, so an alert log
    fed by `cat >>` held CR LF from a Windows committer and LF from everyone
    else."""
    proc = subprocess.run(alert_command, shell=True, cwd=root,
                          input=child_input(text), capture_output=True)
    return proc.returncode, _message(proc.stderr, proc.stdout)


def _message(stderr: bytes, stdout: bytes) -> str:
    """The stream that says something, chosen after the escape codes are gone:
    a stderr that held only a colour reset would otherwise hide stdout's message."""
    said = printed_text(stderr).strip()
    return (said or printed_text(stdout).strip())[-300:]


def _granted_marks(prior: list[RatchetEntry], violations: list[GateViolation], *,
                   raise_marks: bool) -> list[RatchetEntry]:
    """The marks after the grant: each violation's debt entered or kept."""
    by_key = MarkIndex(prior).working_copy()
    for v in violations:
        key = stated_key(v)
        mark = _override_mark(by_key.get(key), v.crap, raise_marks=raise_marks)
        by_key[key] = RatchetEntry(key[0], key[1], round(mark, 4))
    return list(by_key.values())


def _grant_text(saved: RatchetFile, granted: list[RatchetEntry], *, raise_marks: bool,
                keys: int | None, metric: ScopeStamps, marked_scopes: frozenset) -> str:
    """The marks file after the grant, stamped by the rule its numbers fall under.

    Every grant that may raise a mark goes through `measured`, which signs the
    running per-scope stamp and refuses `MetricStamp.NONE` rather than keeping
    whatever stamp was there.
    """
    if raise_marks:
        return saved.measured(granted, metric, marked_scopes, keys=keys)
    return saved.kept(granted, keys=keys, new_file_stamp=metric)


def _override_mark(prior: RatchetEntry | None, crap: float, *, raise_marks: bool) -> float:
    """The mark this override records for one function."""
    # raise_marks=False is the hook path: it synthesizes worst-case crap (no
    # coverage data), and letting that raise a measured mark would blind the
    # ratchet to a later real coverage collapse. The prior tighter mark stays,
    # so the NEXT verify still demands repayment; the override only lets this
    # one commit through.
    if prior is None:
        return crap
    if raise_marks:
        return max(prior.crap, crap)
    return prior.crap
