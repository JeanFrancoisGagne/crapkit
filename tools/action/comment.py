"""Render one pull-request comment out of crapkit's own JSON payloads.

The composite action at the repository root runs `crapkit coverage --json`,
`crapkit verify --json` and `crapkit worklist --json` in the consumer's
checkout and hands the three files here. This module turns them into the
markdown the action posts, and into the request body `gh api` sends, so the
escaping is json.dumps' problem and never a shell quoting question.

It reads the payloads and nothing else: no git, no network, no clock. Run it on
three saved files and you get the byte-identical comment the job would post,
which is how the rendering in README's action section was produced. It imports
crapkit.payload and crapkit.plaintext, so run it where crapkit is installed; the
action installs crapkit from its own checkout before this step. Each saved file
reads through crapkit.payload.read_outcome with its step's exit code, so the
comment tells a failure from a verdict by the rule every other wrapper uses.

It runs under the Python the action installs crapkit into, so a list it names
goes through crapkit.named, the one rule for the first three names and a count.
With --changed-line it prints the line the changed-files step logs instead.
"""
from __future__ import annotations

import argparse
import itertools
import json
import re
import sys
from pathlib import Path

from crapkit.named import first_few
from crapkit.plaintext import strip_escapes, strip_junit_escapes
from crapkit.repotext import lenient, plain_utf8, utf8_head

try:
    from crapkit.payload import Outcome, read_outcome
except ModuleNotFoundError:  # pre-0.9.0 crapkit on PYTHONPATH lacks crapkit.payload
    from collections import namedtuple

    _LEGACY_VERIFY_EXITS = frozenset({6, 7, 8, 9})
    _LEGACY_ERROR_KEY = "error"
    Outcome = namedtuple("Outcome", ("kind", "failed", "exit_code", "payload", "error"))

    def _legacy_parse(stdout: str) -> tuple[str, dict | None, dict | None]:
        if not stdout.strip():
            return "nothing", None, None
        try:
            parsed = json.loads(stdout)
        except ValueError:
            return "prose", None, None
        if not isinstance(parsed, dict):
            return "prose", None, None
        err = parsed.get(_LEGACY_ERROR_KEY)
        if isinstance(err, dict):
            return "error", parsed, err
        return "payload", parsed, None

    def read_outcome(argv, stdout: str, exit_code: int) -> Outcome:
        kind, document, err = _legacy_parse(stdout)
        verdict = kind == "payload" and "verify" in argv and exit_code in _LEGACY_VERIFY_EXITS
        failed = kind == "error" or (exit_code != 0 and not verdict)
        return Outcome(kind=kind, failed=failed, exit_code=exit_code,
                       payload=document, error=err)

# The line that makes the comment findable. The action greps for it to decide
# between a POST and a PATCH, so a second spelling means a comment per push
# instead of one comment edited in place. tests/unit/test_action_contract.py
# pins this string against the one action.yml searches for.
MARKER = "<!-- crapkit-action -->"

_HEADER = "| File | Function | ccn | cov | crap | risk | remedy |\n|---|---|---:|---:|---:|---:|---|"

# The line `crapkit worklist` prints on stderr when the checkout is a shallow
# clone, repeated above the table because `risk` is ranked on the churn it
# describes and the job log is where nobody reads it. The worklist payload's
# `shallow` says when; tests/unit/test_action_contract.py pins the words to the
# CLI's.
SHALLOW_LINE = ("warning: churn counts read only the commits this clone holds; this shallow "
                "clone does not hold every commit: set fetch-depth: 0 on the checkout or run "
                "git fetch --unshallow")

# The verdict reads verify's `findings`, one item per finding, each naming its
# `kind` and the `rule` label it fails under, and `counts`, the numbers beside
# them. Each bullet list is the items of one kind, so a kind verify adds needs a
# bullet here: tests/unit/test_comment_renders_every_finding_kind.py renders one
# item of every row of crapkit.verify.FINDING_KINDS.
_SHOWN_PER_KIND = 50

# GitHub refuses a comment body over 65,536 characters with a 422, and the pull
# request then gets no comment at all. The request body is measured in UTF-8
# bytes, which a character never counts fewer of, and cut at a line under it.
_BODY_LIMIT = 65536
_CUT_NOTE = ("the comment stopped at GitHub's 65,536-character limit; the job log above "
             "holds the whole text.\n")
_DEFAULT_TOP = 5
_CELL_BREAKS = str.maketrans({char: ascii(char)[1:-1] for char in "\r\n\v\f\x1c\x1d\x1e\x85\u2028\u2029"})

# What a quoted line loses after crapkit.plaintext has removed every escape
# sequence (written as an actual ESC, or as the `#x1B` text a junit report
# holds): every other C0 control but tab, newline and carriage return, which the
# line split reads. crapkit's own payloads arrive plain; the strip covers a
# payload saved from a crapkit before 0.8.1, whose lane failures carried a
# coloured test runner's escape codes.
_CONTROLS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _read_text(path: str | None) -> str:
    """A file the action left behind, or "" when it did not: a step that
    failed leaves an empty redirect target, a step that was skipped leaves no
    file at all, and the comment reads both as "nothing here". git's error
    can hold a byte that is not UTF-8, which reads as U+FFFD."""
    if not path:
        return ""
    try:
        return lenient(Path(path).read_bytes())
    except OSError:
        return ""


def _outcome(command: str, path: str | None, exit_code: int) -> Outcome:
    """What `crapkit <command> --json` left in its file, read with the exit
    code its step recorded. A step that failed or was skipped leaves an empty
    file or none, which reads as nothing; a truncated file reads as prose."""
    return read_outcome([command, "--json"], _read_text(path), exit_code)


def _read_lines(path: str | None) -> list[str]:
    """The changed-file list, empty when there is none."""
    text = _read_text(path)
    return [line.strip().replace("\\", "/") for line in text.splitlines() if line.strip()]


def _changed_paths(args: argparse.Namespace) -> list[str]:
    """Exact Git NUL records, or the legacy saved-payload line format.

    A git tree can name a file with any bytes, and a Linux checkout keeps them,
    so a record that is not UTF-8 reads with U+FFFD in place of each bad byte.
    It still counts as a changed file; it matches no worklist row, and crapkit
    scores no file under such a name either."""
    if args.changed_z is None:
        return _read_lines(args.changed)
    try:
        raw = Path(args.changed_z).read_bytes()
    except OSError:
        return []
    return [path for path in plain_utf8(raw).split("\0") if path]


def _base_reason(sha_path: str | None, reason_path: str | None) -> str | None:
    """Why the base run was not made, or None when it was.

    The base step leaves crapkit-base.sha when it made a run and
    crapkit-base.reason when it did not; a push event and `delta: "false"`
    skip the step and leave neither, which is `no base commit`. A render with
    no --base-sha at all (the README's saved-payload route) is not asked.
    """
    if not sha_path or _read_text(sha_path).strip():
        return None
    return _first_line(_read_text(reason_path)) or "no base commit"


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


def _first_line(text) -> str:
    """The first line of crapkit's text as the comment quotes it: plain, with
    no escape sequence or control character a reader would see as garbage."""
    plain = strip_escapes(strip_junit_escapes(str(text or "")))
    lines = _CONTROLS.sub("", plain).strip().splitlines()
    return lines[0].strip() if lines else ""


_ALL_FAILED = "every lane failed"
# The refusal crapkit prints where the directory it runs in holds no
# crapkit.toml. In a workflow the step that moves it is this action's input.
_NO_CONFIG = "no crapkit.toml at "


def _error_line(error: dict) -> str:
    """The error object's first line, with the CLI's own next step swapped for
    the one a workflow author can take. When every lane failed, the CLI's `the
    errors are above` means its stderr, which lands in the job log; nothing sits
    above the line in a pull request comment. With no crapkit.toml where
    coverage ran, a monorepo job left out `working-directory`."""
    line = _first_line(error.get("message"))
    if line.startswith(_ALL_FAILED):
        return f"{line.split(';')[0]}; the lane errors are in the job log"
    if line.startswith(_NO_CONFIG):
        return (f"{line.split(';')[0]}; set the action's `working-directory` input to the "
                "directory that holds crapkit.toml")
    return line


def coverage_failure(coverage: Outcome) -> str:
    """Why `crapkit coverage` failed, in one line.

    The first line of the first lane failure the summary carries; the error
    object's message when the command died before a summary (0.5.0 prints one
    under --json, including when every lane failed); or a pointer at the job log
    when it printed no summary at all. Since that error object, printing nothing
    means crapkit itself stopped before printing: blaming every lane sent a
    reader hunting lane logs for a crash or a kill.
    """
    if coverage.kind == "error":
        return _error_line(coverage.error)
    if coverage.kind != "payload":
        return ("it printed no run summary, so it crashed or was killed before scoring; "
                "its error is in the job log")
    for name, text in (coverage.payload.get("lane_failures") or {}).items():
        return f"lane {name!r} failed: {_first_line(text)}"
    return "the summary names no failed lane; read the job log"


def no_verdict_line(coverage: Outcome) -> str:
    """The verdict line when `crapkit coverage` failed.

    The action does not run verify then: a `verify --reuse-artifacts` over a
    failed measurement read the artifact the dead lane left from an earlier
    run, passed over it, and became the trusted baseline.
    """
    return _listed(f"**no verdict: `crapkit coverage` exited {coverage.exit_code} "
                   f"({coverage_failure(coverage)}); verify did not run.**",
                   _refused_bullets(coverage.error))


def _refused_bullets(error: dict | None) -> list[str]:
    """One bullet per file an error object's `unread_files` lists. Its message
    names the first file and counts the rest, as the stderr line in the job log
    does, so the comment is where a reviewer reads every name."""
    return [f"- refused: `{_cell_text(u.get('path'))}`: {_cell_text(u.get('reason'))}"
            for u in (error or {}).get("unread_files") or []]


def _listed(line: str, bullets: list[str]) -> str:
    """A verdict line with its bullets under it, or the line alone."""
    return "\n".join([line, "", *bullets]) if bullets else line


def _over(coverage: dict) -> str:
    """`over ceiling 6`, or the per-scope list when scopes set their own. A
    payload without `ceilings` (a 0.4.x coverage) names no number."""
    ceilings = coverage.get("ceilings")
    if not ceilings:
        return "over the ceiling"
    scoped = [f"{scope} {ceiling}" for scope, ceiling in ceilings.items() if scope != "default"]
    if not scoped:
        return f"over ceiling {ceilings.get('default')}"
    return f"over their ceilings ({ceilings.get('default')}; {', '.join(scoped)})"


def _lane_failures(coverage: dict) -> str:
    """One clause per failed lane, its first error line only: the rest is the
    lane's own log and belongs in the job log."""
    return "".join(f"; lane {name!r} failed: {_first_line(text)}"
                   for name, text in (coverage.get("lane_failures") or {}).items())


def coverage_line(coverage: Outcome) -> str:
    """The comment's first line. When the command died before a summary,
    --json prints one error object and this line quotes the sentence that
    names the fix; when it printed no object at all, the line says so."""
    if coverage.kind == "error":
        error = coverage.error
        return f"`crapkit coverage` exited {coverage.exit_code}: {_first_line(error.get('message'))}."
    if coverage.kind != "payload":
        return "`crapkit coverage` wrote no run summary."
    return scored_line(coverage.payload)


def scored_line(coverage: dict) -> str:
    """What the run measured, in the words `crapkit coverage` uses for it,
    and the ceiling the over-count is judged against."""
    letter = coverage.get("grade")
    grade_text = "no grade (nothing scored)" if letter is None else f"grade {letter}"
    return (f"{_plural(coverage.get('functions', 0), 'function')} in "
            f"{_plural(coverage.get('files', 0), 'file')}, "
            f"{coverage.get('over_target', 0)} {_over(coverage)}, "
            f"CRAP load {coverage.get('crap_load', 0)}, "
            f"{grade_text}{_empty_scopes(coverage)}{_lane_failures(coverage)}.")


def _empty_scopes(coverage: dict) -> str:
    """One clause per scope that scored no function: nothing in it counts over
    the ceiling, so without the clause the grade reads as a clean tree."""
    return "".join(f"; scope `{_cell_text(name)}` scored no function: {_why_empty(files)}"
                   for name, files in (coverage.get("empty_scopes") or {}).items())


def _why_empty(files: int) -> str:
    if not files:
        return "it claims no file"
    return f"no reader could read its {_plural(files, 'file')}"


def _items(verify: dict | None) -> list[dict]:
    """verify's findings items; none for a payload that lists none (a pass
    printed by hand, or a verify older than 0.9.0)."""
    return (verify or {}).get("findings") or []


def _of(verify: dict, kind: str) -> list[dict]:
    """The items of one kind, in the order verify lists them."""
    return [item for item in _items(verify) if item.get("kind") == kind]


def _counts(verify: dict) -> dict:
    """The numbers beside the findings, which its items do not carry."""
    return verify.get("counts") or {}


def _gate_count(verify: dict) -> str:
    """Functions over the ceiling plus changed files no reader could read:
    both fail the gate, exit 6, so an unread file alone never reads as
    `0 gate violations` under a failed gate."""
    unread = len(_of(verify, "unread_file"))
    count = _plural(len(_of(verify, "gate_violation")) + unread, "gate violation")
    return f"{count} ({_plural(unread, 'unread file')})" if unread else count


def _names_count(verify: dict) -> list[str]:
    """`1 unreadable name`, only when verify stopped on one: every other
    counts line keeps the bytes it read before the kind existed."""
    names = len(_of(verify, "unreadable_name"))
    return [_plural(names, "unreadable name")] if names else []


def _findings(verify: dict) -> str:
    parts = [*_names_count(verify), _gate_count(verify),
             _plural(len(_of(verify, "ratchet_regression")), "ratchet regression"),
             _plural(len(_of(verify, "new_failure")), "new test failure"),
             _plural(_counts(verify).get("diff_uncovered_count", 0), "uncovered changed line")]
    return ", ".join(parts)


def _code(value) -> str:
    """A code span that stays one span on one line, whatever the path holds."""
    return "`" + str(value).translate(_CELL_BREAKS).replace("`", "\\u0060") + "`"


def _named(paths: list) -> str:
    """` (`a`, `b`, `c` and 2 more)`: the files behind verify's count, so a
    reader can check what it judged. "" for a verify that listed none (0.8.0
    printed the count alone)."""
    return f" ({first_few(_code(path) for path in paths)})" if paths else ""


def changed_line(paths: list[str]) -> str:
    """The changed-files step's log line: `5 changed file(s): a, b, c and 2 more`."""
    return f"{len(paths)} changed file(s)" + (f": {first_few(paths)}" if paths else "")


def _against(verify: dict) -> str:
    """`Run 3 against baseline 1, 2 changed files`. A null run_id is a verify
    that stopped before any lane ran (a name a scope takes that is not
    UTF-8), so there is no run and no diff to name."""
    if verify.get("run_id") is None:
        return f"Nothing was measured against {_baseline_name(verify)}"
    return (f"Run {verify.get('run_id')} against {_baseline_name(verify)}, "
            f"{_plural(verify.get('changed_files', 0), 'changed file')}"
            f"{_named(verify.get('changed_paths') or [])}")


def _baseline_name(verify: dict) -> str:
    """`baseline 4`, or the commit a `--baseline-tsv` file names: that
    baseline is no stored run, and its id is null."""
    if verify.get("baseline_run") is not None:
        return f"baseline {verify['baseline_run']}"
    return f"the baseline file at {str(verify.get('baseline_commit') or '?')[:11]}"


def _unchecked(verify: dict) -> str:
    """A sentence naming the lanes whose new failures nothing checked, because
    they recorded no test results; "" when every lane was checked."""
    lanes = verify.get("lanes_without_results") or []
    if not lanes:
        return ""
    subject, pronoun = ("lane", "it") if len(lanes) == 1 else ("lanes", "they")
    return (f" New test failures went unchecked in {subject} {_code_list(lanes)}: {pronoun} "
            "recorded no test results.")


def _code_list(names: list[str]) -> str:
    return ", ".join(f"`{_cell_text(name)}`" for name in names)


def _rule(verify: dict, exit_code: int) -> str | None:
    """The `rule` label of the first item that fails with verify's exit: an
    item carries an exit_code only when it fails. verify exits on the first
    kind that fires, so that label names the rule that refused the tree."""
    return next((item.get("rule") for item in _items(verify) if item.get("exit_code") == exit_code), None)


def _ceiling(verify: dict, exit_code: int) -> str:
    """` 3` after the exit-9 label: the number the uncovered lines went over,
    which was only in the job log."""
    ceiling = _counts(verify).get("diff_uncovered_max")
    return f" {ceiling}" if exit_code == 9 and ceiling is not None else ""


def _exit_phrase(verify: dict, exit_code: int) -> str:
    """`exit 6: complexity gate`, or `exit N` when no item fails with N."""
    rule = _rule(verify, exit_code)
    if rule is None:
        return f"exit {exit_code}"
    return f"exit {exit_code}: {rule}{_ceiling(verify, exit_code)}"


def _percent(cov) -> str:
    return "-" if cov is None else f"{round(cov * 100)}%"


def _crap(value) -> str:
    return "-" if value is None else str(round(value, 1))


def _function(item: dict) -> str:
    """A function as the gate judged it: where, which, its numbers, then the
    remedy when the item carries one (an overridden crossing does not)."""
    remedy = f" -> {item['remedy']}" if "remedy" in item else ""
    return (f"`{item.get('path')}:{item.get('start')}` `{item.get('long_name')}` "
            f"ccn {item.get('ccn')}, cov {_percent(item.get('cov'))}, crap {_crap(item.get('crap'))}"
            f"{remedy}")


def _gate_bullets(verify: dict) -> list[str]:
    return [f"- gate: {_function(v)}" for v in _of(verify, "gate_violation")]


def _overridden_bullets(verify: dict) -> list[str]:
    """A function an --override passed over the ceiling. It fails nothing, so
    without its bullet a reviewer could not see from the comment that an
    override let it through."""
    return _capped([f"- overridden: {_function(v)}" for v in _of(verify, "overridden")],
                   "overridden function")


def _carried_bullets(verify: dict) -> list[str]:
    """A function a mark recorded under its old key passed: it fails nothing, so
    without its bullet a reviewer could not see which mark judged it."""
    return _capped([f"- carried: `{c.get('path')}` `{c.get('key_name')}` carries the mark "
                    f"{c.get('mark')} recorded for `{c.get('carried_from')}`"
                    for c in _of(verify, "carried")], "carried mark")


def _unreadable_bullets(verify: dict) -> list[str]:
    """A file a scope takes whose name is not UTF-8: verify stops on it before
    any lane runs. The reason names the scope and the rename that fixes it."""
    return [f"- unreadable name: `{_cell_text(n.get('path'))}`: {_cell_text(n.get('reason'))}"
            for n in _of(verify, "unreadable_name")]


def _unread_bullets(verify: dict) -> list[str]:
    """A changed file no reader could read fails the gate with no function to
    name; the reason says what to change."""
    return [f"- unread: `{u.get('path')}`, so the gate judged none of its functions: "
            f"{_cell_text(u.get('reason'))}"
            for u in _of(verify, "unread_file")]


def _ratchet_bullets(verify: dict) -> list[str]:
    return [f"- ratchet: `{r.get('path')}` `{r.get('long_name')}` "
            f"{r.get('recorded')} -> {r.get('fresh_crap')} (recorded -> fresh)"
            for r in _of(verify, "ratchet_regression")]


def _failure_bullets(verify: dict) -> list[str]:
    """One bullet per new failure, then one per lane whose baseline recorded no
    failure list: verify counts those failures as new because nothing says
    otherwise, and the reviewer should not read them as the change's doing."""
    unjudged = [f"- lane `{_cell_text(name)}`: the baseline recorded no failure list, so its "
                "new failures may predate this change"
                for name in verify.get("lanes_without_baseline_results") or []]
    return [f"- new test failure: `{f.get('test')}`" for f in _of(verify, "new_failure")] + unjudged


def _uncovered_bullets(verify: dict) -> list[str]:
    """The first twenty uncovered changed lines, one bullet per file, then how
    many the cut hid. The findings list at most fifty; counts holds them all."""
    shown = _of(verify, "diff_uncovered")[:20]
    bullets = [f"- uncovered lines in `{path}`: " + ", ".join(str(e.get("line")) for e in group)
               for path, group in itertools.groupby(shown, key=lambda e: e.get("path"))]
    hidden = _counts(verify).get("diff_uncovered_count", 0) - len(shown)
    if hidden > 0:
        bullets.append(f"- and {_plural(hidden, 'more uncovered changed line')}")
    return bullets


# The kinds with a bullet builder of their own above; every other kind's items
# go through `_generic_bullets`, so a kind verify adds needs no comment change.
_OWN_BULLETS = frozenset({"unreadable_name", "gate_violation", "unread_file", "ratchet_regression",
                          "new_failure", "diff_uncovered", "overridden", "carried"})
# The fields every findings item carries; a generic bullet prints the rest.
_COMMON = ("kind", "fails", "exit_code", "overridable", "dirty", "rule")
_PLACE = ("path", "long_name", "line")
_SHOWN_GENERIC = 20


def _generic_bullets(verify: dict, fails: bool = True) -> list[str]:
    """One bullet per item of each kind with no builder of its own that fails
    the verdict, or with `fails` false each report-only one, kind by kind in
    the order verify lists them, the first twenty of a kind and then how many
    the cut hid."""
    others = (item for item in _items(verify)
              if item.get("kind") not in _OWN_BULLETS and bool(item.get("fails")) is fails)
    return [bullet for _, group in itertools.groupby(others, key=lambda item: item.get("kind"))
            for bullet in _kind_bullets(list(group))]


def _kind_bullets(items: list[dict]) -> list[str]:
    hidden = len(items) - _SHOWN_GENERIC
    more = [f"- and {hidden} more {_cell_text(items[0].get('rule'))}"] if hidden > 0 else []
    return [_generic_bullet(item) for item in items[:_SHOWN_GENERIC]] + more


def _generic_bullet(item: dict) -> str:
    """`- RULE: PLACE: field value, ...`: the item's rule label, where it is,
    then its other fields in the order the item declares them."""
    rest = ", ".join(f"{key} {_shown(value)}" for key, value in item.items()
                     if key not in _COMMON and key not in _PLACE)
    return f"- {_cell_text(item.get('rule'))}: {_place(item)}" + (f": {rest}" if rest else "")


def _place(item: dict) -> str:
    """The item's file with its function, or with its line."""
    path = _cell_text(item.get("path"))
    if item.get("long_name") is not None:
        return f"`{path}` `{_cell_text(item['long_name'])}`"
    if item.get("line") is not None:
        return f"`{path}:{item['line']}`"
    return f"`{path}`"


def _shown(value) -> str:
    """A text value in a code span made safe for one line; any other as JSON spells it."""
    return f"`{_cell_text(value)}`" if isinstance(value, str) else json.dumps(value)


def _capped(bullets: list[str], noun: str) -> list[str]:
    """The first fifty bullets of one finding kind, then how many the cut hid.
    Every one was a bullet, and 1,500 new failures made a body GitHub refused
    with a 422, so the pull request got no comment at all."""
    hidden = len(bullets) - _SHOWN_PER_KIND
    if hidden <= 0:
        return bullets
    return bullets[:_SHOWN_PER_KIND] + [f"- and {_plural(hidden, 'more ' + noun)}; "
                                        f"`crapkit verify` lists them all"]


def _failed(verify: dict, exit_code: int) -> str:
    """The exit phrase, one bullet per finding up to fifty of a kind, and the
    counts line last, as it always read."""
    head = f"**verify failed, {_exit_phrase(verify, exit_code)}.**"
    counts = f"{_against(verify)}: {_findings(verify)}.{_unchecked(verify)}"
    bullets = (_unreadable_bullets(verify)
               + _capped(_gate_bullets(verify), "gate violation")
               + _unread_bullets(verify)
               + _capped(_ratchet_bullets(verify), "ratchet regression")
               + _generic_bullets(verify)
               + _capped(_failure_bullets(verify), "new test failure")
               + _uncovered_bullets(verify)
               + _overridden_bullets(verify)
               + _carried_bullets(verify)
               + _generic_bullets(verify, fails=False))
    if not bullets:
        return f"{head} {counts}"
    return "\n".join([head, "", *bullets, "", counts])


def verify_line(verify: Outcome, base_reason: str | None = None) -> str:
    """The verdict when the payload reader reads verify's file as one, else the
    line that says verify wrote none: its error object's first line, or a
    pointer at the job log when it printed no verdict for its exit code."""
    if verify.kind == "error":
        return _listed(f"**`crapkit verify` exited {verify.exit_code} and wrote no verdict: "
                       f"{_first_line(verify.error.get('message'))}.**", _refused_bullets(verify.error))
    if verify.kind != "payload" or verify.failed:
        return (f"**`crapkit verify` exited {verify.exit_code} and wrote no verdict.** "
                f"Read the job log: this is tooling, not a score.")
    return verdict_line(verify.payload, verify.exit_code, base_reason)


def verdict_line(verify: dict, exit_code: int, base_reason: str | None = None) -> str:
    """One line for the whole verdict, the exit code included.

    verify reports the first of 6, 7, 8, 9 that fires, so the code says which
    rule refused the tree and the counts say what it found. A pass with no base
    run behind it is a judgement of nothing: the diff was empty, the gate
    judged no changed function, and the line says so instead of "passed". A
    failure is a failure either way, since the ratchet runs without a base.
    """
    if not verify.get("ok"):
        return _failed(verify, exit_code)
    if base_reason is not None:
        return (f"**verify judged no changed function:** the base run was not made "
                f"({base_reason}). {_against(verify)}.")
    return _listed(f"**verify passed.** {_against(verify)}.{_unchecked(verify)}",
                   _overridden_bullets(verify) + _carried_bullets(verify)
                   + _generic_bullets(verify, fails=False))


def _in_diff(active: list[dict], changed: list[str], named=frozenset()) -> list[dict]:
    """Join worklist and Git records by their exact root-relative paths,
    keeping rows named by a failing finding even outside the diff."""
    return [row for row in active
            if row.get("path") in changed or (row.get("path"), row.get("function")) in named]


def named_by_findings(verify: dict | None) -> set[tuple[str, str]]:
    """The (path, function) pairs verify's failing findings name: every failing
    item that carries a path and a long_name (gate violations, ratchet
    regressions and ceiling crossings). Report-only items (`fails` false) do
    not crowd failing rows out of the capped table."""
    return {(item["path"], item["long_name"]) for item in _items(verify)
            if item.get("fails") and "path" in item and "long_name" in item}


def _named_first(active: list[dict], named) -> list[dict]:
    """The rows a finding names, in ranking order, then the rest: a stable
    sort on one bit."""
    return sorted(active, key=lambda row: (row.get("path"), row.get("function")) not in named)


def rows(worklist: dict | None, changed: list[str], top: int, named=frozenset()) -> list[dict]:
    """The ranked rows for the changed files, worst first, capped at `top`,
    the rows a failing finding names ahead of the rest even outside the diff.

    `crapkit worklist` ranks the whole repository by ccn times churn; the rows
    a reviewer can act on are the ones in the diff in front of them, plus any
    untouched function a failing finding (such as a ceiling crossing or ratchet
    regression) names. With no changed-file list (a push, a shallow clone)
    every row is a candidate. The cap comes last, so a function the verdict
    stopped is never the row it drops.
    """
    active = (worklist or {}).get("active") or []
    if changed:
        active = _in_diff(active, changed, named)
    return _named_first(active, named)[:top]


def _added_marks(verify: dict | None) -> set[tuple[str, str]]:
    """The `(path, key_name)` pairs of verify's `added_mark` findings."""
    keys: set[tuple[str, str]] = set()
    for item in _of(verify or {}, "added_mark"):
        key = item.get("key_name") or item.get("long_name")
        if "path" in item and key:
            keys.add((item["path"], key))
    return keys


def _twin_suffix(handle: str) -> str:
    """`#N` for a named twin handle (`N > 1`), else empty."""
    head, sep, tail = handle.rpartition("#")
    if sep and head != "(anonymous)" and tail.isdigit() and int(tail) > 1:
        return f"#{tail}"
    return ""


def _row_key(row: dict) -> tuple[str | None, str | None]:
    """`(path, key_name)` of a worklist row, keeping a named twin's `#N` suffix
    from its handle so twin #2 does not relabel twin #1."""
    name = row.get("function")
    suffix = _twin_suffix(row.get("handle") or "") if name else ""
    return row.get("path"), f"{name}{suffix}" if suffix else name


def _remedy(row: dict, added: set[tuple[str, str]] | frozenset[tuple[str, str]] = frozenset()) -> str:
    """The run's verdict on the row, with `(marked on this branch)` for a row
    named by an `added_mark` finding and `(accepted debt)` for legacy marks."""
    remedy = row.get("remedy") or "-"
    if _row_key(row) in added:
        return f"{remedy} (marked on this branch)"
    return f"{remedy} (accepted debt)" if row.get("ratchet_mark") is not None else remedy


def _cell_text(value) -> str:
    """Display line separators without splitting a Markdown table row."""
    return str(value).translate(_CELL_BREAKS).replace("|", "\\|").replace("`", "\\u0060")


def _cell(row: dict, added: set[tuple[str, str]] | frozenset[tuple[str, str]] = frozenset()) -> str:
    return (f"| `{_cell_text(row.get('path'))}:{row.get('start')}` | `{_cell_text(row.get('function'))}` "
            f"| {row.get('ccn')} | {_percent(row.get('cov'))} | {_crap(row.get('crap'))} "
            f"| {row.get('risk')} | {_remedy(row, added)} |")


def table(entries: list[dict],
          added: set[tuple[str, str]] | frozenset[tuple[str, str]] = frozenset()) -> str:
    if not entries:
        return "No ranked function in these files."
    return "\n".join([_HEADER] + [_cell(row, added) for row in entries])


def _scope_line(changed: list[str], entries: list[dict] | None) -> str:
    """The heading names the files the rows cover. `entries` is None when
    there is no ranking, so the heading gives no top count to read as 0."""
    if changed:
        return f"### Worklist: {_plural(len(changed), 'changed file')}"
    top = "" if entries is None else f", top {len(entries)}"
    return f"### Worklist: the whole repository{top}"


def worklist_gap(worklist: dict | None) -> str | None:
    """Why there is no ranking to show, or None when `crapkit worklist` ran.

    Its step keeps going when the command fails: with no run to read it prints
    an error object and exits 1, and a crash leaves an empty file. Read as a
    worklist with no rows, either one told the reviewer that no function in
    their changed files ranked. A ranking from a worklist that then exited
    nonzero is not shown either: the payload reader reads it as a failure.
    """
    if worklist.kind == "error":
        error = worklist.error
        return f"`crapkit worklist` exited {worklist.exit_code}: {_first_line(error.get('message'))}."
    if worklist.kind != "payload":
        return "`crapkit worklist` printed no ranking; its error is in the job log."
    if worklist.failed:
        return (f"`crapkit worklist` exited {worklist.exit_code}, so its ranking is not shown; "
                "its error is in the job log.")
    return None


def _worklist_section(worklist: Outcome, changed: list[str], entries: list[dict],
                      changed_error: str | None = None,
                      added: set[tuple[str, str]] | frozenset[tuple[str, str]] = frozenset()) -> list[str]:
    gap = worklist_gap(worklist)
    if gap is not None:
        return [*_scope_lines(changed, None, changed_error), "", gap]
    shallow = [SHALLOW_LINE, ""] if worklist.payload.get("shallow") else []
    return [*_scope_lines(changed, entries, changed_error), "", *shallow, table(entries, added)]


def _scope_lines(changed: list[str], entries: list[dict] | None,
                 changed_error: str | None) -> list[str]:
    """The heading, and why it ranks everything when git refused the base diff.

    An empty list from a failed diff is not "the pull request changed
    nothing"; git's first line and the checkout setting that fixes the usual
    cause go under the heading."""
    heading = _scope_line(changed, entries)
    if not changed_error:
        return [heading]
    return [heading, "",
            f"The base diff failed ({_code(_first_line(changed_error))}), so the rows rank the "
            "whole repository, not this pull request's files. A shallow clone lacks the base "
            "commit: `fetch-depth: 0` on `actions/checkout` brings it."]


def body(coverage: Outcome, verify: Outcome, worklist: Outcome, changed: list[str], top: int,
         base_reason: str | None = None, changed_error: str | None = None) -> str:
    """The whole comment. The marker leads, so a truncated body still carries
    it and the next run still edits this comment instead of adding one. A
    nonzero coverage exit gets no verdict: the action's verdict step skips
    verify on that same code."""
    entries = rows(worklist.payload, changed, top, named_by_findings(verify.payload))
    added = _added_marks(verify.payload)
    verdict = (no_verdict_line(coverage) if coverage.exit_code
               else verify_line(verify, base_reason))
    return "\n".join([MARKER, "", "## crapkit", "",
                      coverage_line(coverage), "",
                      verdict, "",
                      *_worklist_section(worklist, changed, entries, changed_error, added), ""])


def request_text(text: str) -> str:
    """The comment as the request sends it: whole when GitHub will take it,
    else cut at the last line that fits, the marker still first, and a line
    that says where the rest is."""
    raw = text.encode("utf-8")
    if len(raw) <= _BODY_LIMIT:
        return text
    kept = utf8_head(text, _BODY_LIMIT - len(_CUT_NOTE) - 1)
    return kept[:kept.rfind("\n") + 1] + "\n" + _CUT_NOTE


def top_rows(value: str) -> int:
    """The `top` input as a row count. A workflow hands it over as a string, ""
    when the expression it names is unset, which reads as the default. Anything
    but a whole number reads as the default too, with a warning that names the
    input: `type=int` exited 2 on "ten", and the job failed with the gate off
    and no comment; "-1" sliced the last row off."""
    text = (value or "").strip()
    if not text:
        return _DEFAULT_TOP
    if text.isascii() and text.isdigit():
        return int(text)
    print(f"::warning title=crapkit::input top is {value!r}, not a whole number of rows; the comment "
          f"shows {_DEFAULT_TOP}. Set top to a number such as \"10\", or leave it out for {_DEFAULT_TOP}.")
    return _DEFAULT_TOP


def _plain_parser(version=sys.version_info) -> dict:
    """argparse's keywords for plain text. From 3.14 argparse colours help and
    usage errors in a pipe once the job sets FORCE_COLOR or PYTHON_COLORS, and
    the Action runs this file on whatever `python-version` names; before 3.14
    there is no `color` keyword to pass."""
    return {"color": False} if version >= (3, 14) else {}


def _parse(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0], **_plain_parser())
    parser.add_argument("--coverage", help="crapkit coverage --json output")
    parser.add_argument("--coverage-exit", type=int, default=0,
                        help="coverage's exit code; non-zero means verify was not run")
    parser.add_argument("--verify", help="crapkit verify --json output")
    parser.add_argument("--verify-exit", type=int, default=0, help="verify's exit code")
    parser.add_argument("--base-sha", help="file holding the fork point the base run was made at; "
                        "empty or missing when it was not")
    parser.add_argument("--base-reason", help="file holding why the base run was not made")
    parser.add_argument("--worklist", help="crapkit worklist --json output")
    parser.add_argument("--worklist-exit", type=int, default=0,
                        help="worklist's exit code (default 0); non-zero means its ranking is "
                             "not shown")
    parser.add_argument("--changed", help="file holding one changed path per line")
    parser.add_argument("--changed-z", help="file holding NUL-separated Git paths")
    parser.add_argument("--changed-error", help="file holding git's error when the base diff "
                        "failed; empty or missing when it ran")
    parser.add_argument("--top", default=str(_DEFAULT_TOP),
                        help="rows to render (default 5); a value that is not a whole number "
                             "warns and renders 5")
    parser.add_argument("--out", help="where to write the markdown; required unless --changed-line")
    parser.add_argument("--json-out", help="where to write the {\"body\": ...} gh api sends")
    parser.add_argument("--changed-line", action="store_true",
                        help="print the changed-files step's log line for --changed-z and write nothing")
    args = parser.parse_args(argv)
    if args.out is None and not args.changed_line:
        parser.error("--out is required to render the comment")
    return args


def main(argv: list[str] | None = None) -> int:
    args = _parse(argv)
    if args.changed_line:
        print(changed_line(_changed_paths(args)))
        return 0
    text = body(_outcome("coverage", args.coverage, args.coverage_exit),
                _outcome("verify", args.verify, args.verify_exit),
                _outcome("worklist", args.worklist, args.worklist_exit),
                _changed_paths(args), top_rows(args.top),
                _base_reason(args.base_sha, args.base_reason),
                _read_text(args.changed_error).strip() or None)
    Path(args.out).write_text(text, encoding="utf-8", newline="\n")
    if args.json_out:
        Path(args.json_out).write_text(json.dumps({"body": request_text(text)}),
                                       encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
