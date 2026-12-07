"""Parse JUnit XML into the set of failed test ids, and refuse a report that
says the run never finished. Pure.

An id is classname::name. Failures and errors count; skips and passes do not.
stdlib ElementTree is deliberate: the XML comes from the repo's own test
runner, the same trust class as the lane commands themselves. That trust runs
one way: the runner is believed about what it ran, including when it says it
stopped.

Every reader takes the report's bytes, so the XML declaration and a byte-order
mark decide how it decodes, the way XML says they do. A report declared
ISO-8859-1, or written as UTF-16, is a report; decoded as UTF-8 first, it ended
coverage, verify and doctor --tune with a traceback. A str is still read as
already decoded.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET

from .errors import ToolError
from .plaintext import strip_junit_escapes

# pytest-xdist logs a dead worker as a session-level report, so pytest's junitxml
# writes it as <error> rather than <failure>. The nodeid it names is the test the
# worker was in when it died, and the rest of that worker's queue is missing.
_CRASHED_WORKER = re.compile(r"worker '([^']+)' crashed while running '([^']+)'")


def _is_failure(case: ET.Element) -> bool:
    return case.find("failure") is not None or case.find("error") is not None


def _case_id(case: ET.Element) -> str:
    classname = case.get("classname") or case.get("file") or "?"
    return f"{classname}::{case.get('name', '?')}"


def _root(report: str | bytes) -> ET.Element:
    """The report's root element. Bytes are parsed as the file holds them, so the
    XML declaration picks the encoding and a byte the encoding cannot read is a
    parse error naming its line and column, not a crash."""
    try:
        return ET.fromstring(report)
    except ET.ParseError as exc:
        raise ToolError(f"unparseable junit report: {exc}") from exc


_SKIP_MESSAGE_MAX = 200


def _first_line(text: str) -> str:
    for line in text.splitlines():
        stripped = line.strip()
        if stripped:
            return stripped[:_SKIP_MESSAGE_MAX]
    return ""


def _skip_message(elem: ET.Element) -> str:
    """A skip's reason: first non-empty line of message or body, plain text,
    cut at 200 characters, or empty when neither says why."""
    attr = (elem.get("message") or "").strip()
    raw = attr if attr else (elem.text or "")
    return _first_line(strip_junit_escapes(raw))


def _record_skip(skipped_by_id: dict[str, str], case: ET.Element, skip: ET.Element) -> None:
    cid = _case_id(case)
    if not skipped_by_id.get(cid):
        skipped_by_id[cid] = _skip_message(skip)


def _walk(root: ET.Element) -> tuple[set[str], dict, list[list[str]]]:
    """One pass over the testcases: failed ids, totals and skipped [id, message] pairs."""
    failed: set[str] = set()
    skipped_by_id: dict[str, str] = {}
    tests = skipped = 0
    for case in root.iter("testcase"):
        tests += 1
        skip = case.find("skipped")
        if skip is not None:
            skipped += 1
            _record_skip(skipped_by_id, case, skip)
        if _is_failure(case):
            failed.add(_case_id(case))
    skipped_ids = [[cid, msg] for cid, msg in sorted(skipped_by_id.items())]
    return failed, {"tests": tests, "skipped": skipped}, skipped_ids


def _error_text(elem: ET.Element) -> str:
    """An error's message and body together, as plain text. A runner that
    supplies neither still owes the reader a note, so the placeholder stands in
    for both. pytest writes a coloured traceback here with ESC spelled `#x1B`,
    and the refusal quotes this text to stderr and the PR comment."""
    text = strip_junit_escapes(f"{elem.get('message') or ''} {elem.text or ''}")
    return text.strip() or "no message"


def _crash_notes(root: ET.Element) -> list[str]:
    """Every crashed xdist worker the report names, with the test it died on."""
    found = (_CRASHED_WORKER.search(_error_text(e)) for e in root.iter("error"))
    return [f"worker {m.group(1)!r} crashed while running {m.group(2)!r}" for m in found if m]


def _session_notes(root: ET.Element) -> list[str]:
    """Errors outside every testcase: the runner errored the SESSION, so the
    cases it did write are what it managed before stopping, not the suite."""
    in_case = {id(e) for case in root.iter("testcase") for e in case.iter("error")}
    return [f"session error: {_error_text(e)}"
            for e in root.iter("error") if id(e) not in in_case]


def _collection_notes(root: ET.Element) -> list[str]:
    """xdist can return exit 1 after collection stopped, with this case error."""
    return [f"collection error: {_error_text(error)}" for error in root.iter("error")
            if error.get("message") == "collection failure"]


def _refuse_unfinished(root: ET.Element) -> None:
    """A report that admits the run stopped early is not a measurement.

    pytest-xdist 3.8 does not reschedule a crashed worker's queue: the tests
    still in it never run and never appear in the report. coverage.py writes its
    JSON at session end regardless, so the lane reads as a complete suite while
    a quarter of the scope scores cov 0. Reported on a 15,300-test lane where
    one dead worker left 4,626 tests unexecuted (#21).
    """
    # A runner that refused this report records these words in an error of its
    # own, so the same crash can appear twice; the reader names it once.
    notes = list(dict.fromkeys(_crash_notes(root) + _session_notes(root) + _collection_notes(root)))
    if notes:
        raise ToolError("junit reports a run that did not finish, so its coverage measures "
                        f"a partial suite: {'; '.join(notes)}")
    _refuse_partial(root)


def suite_summary(report: str | bytes, *, include_skipped: bool = False) -> tuple:
    """(failed ids, {tests, skipped}), or with `include_skipped=True` a third
    item of sorted [id, message] pairs, from ONE DOM and ONE walk.

    Refuses a report the runner did not finish, the way it refuses one with no
    testcases at all: both describe a suite that never ran, and a caller reading
    either as an answer records an untrustworthy lane as a measured one.
    """
    root = _root(report)
    _refuse_unfinished(root)
    failed, counts, skipped_ids = _walk(root)
    if counts["tests"] == 0:
        raise ToolError("junit report contains zero testcases - the suite crashed before collecting, not a pass")
    return (failed, counts, skipped_ids) if include_skipped else (failed, counts)


def suite_counts(report: str | bytes) -> dict:
    """Total and skipped testcase counts — suite decay (fewer tests, more skips)
    is invisible to a pass/fail check. Counts a zero-testcase report rather than
    rejecting it; the failed-id readers are the ones that must refuse it."""
    return _walk(_root(report))[1]


def failed_test_ids(report: str | bytes) -> set[str]:
    return suite_summary(report)[0]


def passed_test_ids(report: str | bytes) -> set[str]:
    """Completed passing cases; any failure or skip of the same ID wins."""
    root = _root(report)
    _refuse_unfinished(root)
    passed, blocked = set(), set()
    for case in root.iter("testcase"):
        destination = blocked if _is_failure(case) or case.find("skipped") is not None else passed
        destination.add(_case_id(case))
    return passed - blocked


def _refuse_partial(root: ET.Element) -> None:
    """Count each subtree once, including aggregate testsuites declarations.

    A suite declares its testcases, or, from pytest before 9.1, its records,
    which differ only where a test errored in teardown.

    Accepting either total leaves one gap. A report holding teardown errors is
    admitted when it is short by exactly its record-minus-testcase difference,
    because pytest before 9.1 wrote that same XML for a complete run.
    """
    cases = _subtree_counts(root, dict.fromkeys(root.iter("testcase"), 1))
    teardown = _has_teardown_error(root.iter("error"))
    records = _subtree_counts(root, _declared_records(root)) if teardown else cases
    for element in [*root.iter("testsuites"), *root.iter("testsuite")]:
        _admit_declared_count(element.get("tests"), {cases[element], records[element]})


def _subtree_counts(root: ET.Element, weights: dict) -> dict:
    counts = {}
    for element in reversed(list(root.iter())):
        counts[element] = weights.get(element, 0) + sum(counts[child] for child in element)
    return counts


# pytest before 9.1 declared records, not testcases. A teardown error is one more
# record: it sits beside the test's own result in one testcase, or, after a call
# failure, opens a second testcase with the same id that pytest subtracted again.
_TEARDOWN = "failed on teardown with "


def _declared_records(root: ET.Element) -> dict:
    """What each testcase adds to a pre-9.1 pytest's declared `tests` count."""
    records, failed = {}, set()
    for case in root.iter("testcase"):
        records[case] = _records(case, failed)
        if case.find("failure") is not None:
            failed.add(_case_id(case))
    return records


def _records(case: ET.Element, failed: set[str]) -> int:
    if not _has_teardown_error(case.findall("error")):
        return 1
    return 0 if _case_id(case) in failed else 2


def _has_teardown_error(errors) -> bool:
    return any((error.get("message") or "").startswith(_TEARDOWN) for error in errors)


def _admit_declared_count(declared: str | None, counts: set[int]) -> None:
    if declared is None:
        return
    if not declared.isascii() or not declared.isdigit() or int(declared) not in counts:
        raise ToolError("junit test count does not match its cases; the report is incomplete")


def _seconds(raw: str | None) -> float | None:
    """A time attribute's seconds, or None when it is absent or hand-edited to
    something that is not a number. Never a crash, and never a made-up 0."""
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def _sum_times(elements) -> float | None:
    """What these elements claim together, or None when not one of them
    carries a readable time."""
    times = [seconds for seconds in (_seconds(e.get("time")) for e in elements)
             if seconds is not None]
    return sum(times) if times else None


def suite_seconds(report: str | bytes) -> float | None:
    """Wall seconds the report claims, for costing a lane that did not run here.

    Suite totals first; a runner that times only its cases is summed case by
    case, and so is one whose suite total reads zero. None means the report
    carries no timing at all: an unknown cost, not a lane that costs nothing.
    """
    root = _root(report)
    suites = _sum_times(root.iter("testsuite"))
    if suites:
        return suites
    cases = _sum_times(root.iter("testcase"))
    return suites if cases is None else cases
