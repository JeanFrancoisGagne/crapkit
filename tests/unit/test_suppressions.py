"""The coverage suppressions a change adds: `verify.added_suppressions` over the
lines `diffparse.added_lines` reads off a -U0 patch, one case per marker, the
lines it must not list, the Suppression row's text cap and comment bullets,
and the rule that the row never moves the exit code, `ok` or the dirty split.
test_finding_kinds holds the row's line, item and flags beside every other
row's. Python's tokenize reads the same .py blob as an independent check of
which added lines hold a pragma comment."""
from functools import lru_cache
import importlib.util
import io
import json
from pathlib import Path
import re
import tokenize

import pytest

from crapkit import verify
from crapkit.cli import verifying
from crapkit.config import load_config_text
from crapkit.diffparse import added_lines
from crapkit.verify import GateViolation, Suppression, added_suppressions

BUILDER = Path(__file__).resolve().parents[2] / "tools" / "action" / "comment.py"
PATH = "calc/grade.py"


@lru_cache(maxsize=None)
def builder():
    """The comment builder, loaded by path the way the Action runs it."""
    spec = importlib.util.spec_from_file_location("crapkit_action_comment_suppressions", BUILDER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def patch(path: str, added: list[str], *, start: int = 10, removed: list[str] = (),
          old: str | None = None, eol: str = "\n") -> str:
    """A -U0 patch of one hunk that removes `removed` and adds `added` at `start`."""
    head = f"diff --git a/{old or path} b/{path}\n--- a/{old or path}\n+++ b/{path}\n"
    hunk = f"@@ -{start},{len(removed)} +{start},{len(added)} @@\n"
    body = "".join(f"-{line}{eol}" for line in removed) + "".join(f"+{line}{eol}" for line in added)
    return head + hunk + body


def found(diff: str, claimed=(PATH,)) -> list[Suppression]:
    return added_suppressions(added_lines(diff), claimed)


# --- one case per marker ------------------------------------------------------------

MARKERS = [
    ("calc/grade.py", "    if total == 0:  # pragma: no cover", "# pragma: no cover"),
    ("calc/grade.py", "    if total == 0:  #pragma:no cover", "#pragma:no cover"),
    ("calc/grade.py", "    if total == 0:  # PRAGMA no cover", "# PRAGMA no cover"),
    ("calc/grade.py", "    while busy:  # pragma: no branch", "# pragma: no branch"),
    ("web/rank.ts", "  /* istanbul ignore next */", "/* istanbul ignore next */"),
    ("web/rank.ts", "  } else { // istanbul ignore else", "// istanbul ignore else"),
    ("web/rank.ts", "  /* istanbul ignore if */", "/* istanbul ignore if */"),
    ("web/rank.ts", "/* istanbul ignore file */", "/* istanbul ignore file */"),
    ("web/rank.ts", "  /* c8 ignore next */", "/* c8 ignore next */"),
    ("web/rank.ts", "  /* c8 ignore next 3 */", "/* c8 ignore next 3 */"),
    ("web/rank.ts", "  /* c8 ignore start */", "/* c8 ignore start */"),
    ("web/rank.ts", "  /* c8 ignore stop */", "/* c8 ignore stop */"),
    ("web/rank.ts", "  /* v8 ignore next */", "/* v8 ignore next */"),
    ("web/rank.ts", "  /* v8 ignore start */", "/* v8 ignore start */"),
    ("web/rank.ts", "  /* v8 ignore stop */", "/* v8 ignore stop */"),
]


@pytest.mark.parametrize("path, line, marker", MARKERS, ids=[m for _, _, m in MARKERS])
def test_each_marker_is_listed_with_its_line(path, line, marker):
    listed = found(patch(path, ["x = 1", line], start=40), claimed=(path,))

    assert listed == [Suppression(path, 41, marker, line)]


@pytest.mark.parametrize("line", ["# Pragma: no cover", "# no cover", "# pragma: cover",
                                  "/* istanbul ignore later */", "/* istanbul ignore nextline */",
                                  "/* c8 ignore all */", "/* v8 ignore */"])
def test_a_comment_no_tool_reads_as_a_suppression_is_not_listed(line):
    assert found(patch(PATH, [line])) == []


@pytest.mark.parametrize("line, marker", [("x  # pragma: nocover", "# pragma: nocover"),
                                          ("x  # pragma: no coverage", "# pragma: no cover")])
def test_what_coverage_s_regex_takes_is_listed_as_it_matched(line, marker):
    """`\\s*` between `no` and `cover` takes no space, and the regex has no end anchor."""
    assert found(patch(PATH, [line])) == [Suppression(PATH, 10, marker, line)]


def test_two_markers_on_one_line_are_two_items():
    line = "x  # pragma: no cover  /* c8 ignore next */"

    assert [s.marker for s in found(patch(PATH, [line]))] == ["# pragma: no cover", "/* c8 ignore next */"]


def test_the_pragmas_are_coverage_s_own_defaults():
    config = pytest.importorskip("coverage.config")

    assert verify.COVERAGE_PRAGMAS == (config.DEFAULT_EXCLUDE[0], config.DEFAULT_PARTIAL[0])


# --- what is not listed ---------------------------------------------------------------

def test_a_removed_pragma_is_not_listed():
    diff = patch(PATH, ["    if total == 0:"], removed=["    if total == 0:  # pragma: no cover"])

    assert found(diff) == []


def test_an_unchanged_pragma_is_not_listed():
    """A -U0 patch holds no context line, so a pragma the change left alone never reaches the detector."""
    diff = patch(PATH, ["    return 1"], removed=["    return 0"], start=12)

    assert added_lines(diff) == {PATH: [(12, "    return 1")]}
    assert found(diff) == []


def test_a_pragma_in_a_file_no_scope_claims_is_not_listed():
    diff = patch("docs/howto.md", ["Write `# pragma: no cover` on the line."])

    assert found(diff, claimed=()) == []
    assert found(diff, claimed=(PATH,)) == []


def test_a_type_checking_guard_is_listed():
    line = "if TYPE_CHECKING:  # pragma: no cover"

    assert found(patch(PATH, [line], start=3)) == [Suppression(PATH, 3, "# pragma: no cover", line)]


def test_a_pragma_inside_a_string_literal_is_listed():
    """coverage.py's default regex reads the line as text, so it excludes this line too."""
    line = '    note = "# pragma: no cover"'

    assert found(patch(PATH, [line])) == [Suppression(PATH, 10, "# pragma: no cover", line)]


def test_a_crlf_line_matches_and_its_text_drops_the_cr():
    line = "    if total == 0:  # pragma: no cover"

    assert found(patch(PATH, [line], eol="\r\n")) == [Suppression(PATH, 10, "# pragma: no cover", line)]


def test_a_byte_that_is_not_utf8_shows_as_the_replacement_character():
    """gitio decodes the patch with surrogateescape; the listing shows U+FFFD in its place."""
    raw = "    label = 'caf\udce9'  # pragma: no cover"

    (listed,) = found(patch(PATH, [raw]))

    assert listed.text == "    label = 'caf�'  # pragma: no cover"
    json.dumps(listed._asdict(), ensure_ascii=False).encode("utf-8")


def test_a_pragma_in_a_renamed_file_is_listed_at_the_new_path():
    diff = patch("calc/score.py", ["    if x:  # pragma: no cover"], old="calc/grade.py")

    assert [s.path for s in found(diff, claimed=("calc/score.py",))] == ["calc/score.py"]


def test_a_deleted_file_adds_no_line():
    diff = "diff --git a/calc/grade.py b/calc/grade.py\n--- a/calc/grade.py\n+++ /dev/null\n" \
           "@@ -1,1 +0,0 @@\n-x = 1  # pragma: no cover\n"

    assert added_lines(diff) == {}


def test_added_lines_number_each_hunk_from_its_own_start():
    diff = (patch(PATH, ["a", "b"], start=3)
            + "@@ -20,0 +21,1 @@\n+c\n" + patch("calc/rank.py", ["d"], start=7).split("\n", 1)[1])

    assert added_lines(diff) == {PATH: [(3, "a"), (4, "b"), (21, "c")], "calc/rank.py": [(7, "d")]}


def test_an_added_line_spelled_like_a_header_stays_a_body_line():
    """The hunk's counts consume the body, so `++ x` added reads as `+++ x` and is still text."""
    diff = patch(PATH, ["++ x  # pragma: no cover"], start=5)

    assert added_lines(diff) == {PATH: [(5, "++ x  # pragma: no cover")]}


def test_a_dirty_file_flags_its_suppression():
    listed = added_suppressions(added_lines(patch(PATH, ["x  # pragma: no cover"])), (PATH,),
                                dirty={PATH})

    assert [s.dirty for s in listed] == [True]


# --- an independent reader: Python's tokenize ------------------------------------------

BLOB = '''"""A module."""
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover
    import os


def g(a, b, c, d):
    if a:  # pragma: no cover
        return 1
    if b:  #pragma:no cover
        return 2
    note = "# pragma: no cover"
    while c:  # pragma: no branch
        c -= 1
    return d
'''
STRING_LINE = 13


def _comment_lines(source: str) -> set[int]:
    """The lines whose comment token holds coverage.py's pragma, read by tokenize."""
    pattern = re.compile("|".join(verify.COVERAGE_PRAGMAS))
    tokens = tokenize.generate_tokens(io.StringIO(source).readline)
    return {tok.start[0] for tok in tokens if tok.type == tokenize.COMMENT and pattern.search(tok.string)}


def test_tokenize_and_the_detector_agree_on_every_line_but_the_string_literal():
    diff = patch(PATH, BLOB.splitlines(), start=1)

    listed = {s.line for s in found(diff)}

    assert listed - _comment_lines(BLOB) == {STRING_LINE}
    assert _comment_lines(BLOB) == {4, 9, 11, 14}


# --- the row: text, item, comment, report-only ------------------------------------------

ADDED = Suppression(PATH, 12, "# pragma: no cover", "    if total == 0:  # pragma: no cover")


def holding(*entries: Suppression, **more) -> verify.Verdict:
    return verify.settle_verdict(verify.Verdict.passing()._replace(suppressions=entries, **more))


def payload(verdict) -> dict:
    result = verifying._verify_result(
        verdict, 3, {"id": 1, "commit": "a" * 40}, "b" * 40, {PATH: [(1, 200)]}, [], None, 0)
    result.update({"lanes_without_results": [], "lanes_without_baseline_results": []})
    return json.loads(json.dumps(result))


def test_the_text_stops_at_twenty_lines_and_counts_the_rest():
    many = [ADDED._replace(line=n) for n in range(1, 26)]

    lines = verify.text_lines(holding(*many))

    assert len(lines) == 21 and lines[-1] == "  and 5 more; --json lists them all"


GATE = GateViolation("calc/grade.py", "g( a , b , c , d )", 9, 5, 0.5, 8.125, "add-tests")
FAILURE = "tests/t.py::test_a"


def failing(*kinds: str) -> dict:
    """Verdict fields holding one entry of each failing kind named; the new
    failure's test file has uncommitted edits."""
    entries = {"gate_violation": [GATE], "new_failure": [FAILURE]}
    fields = {verify.kind(k).field: entries[k] for k in kinds}
    return {**fields, "dirty_failures": [FAILURE]} if "new_failure" in kinds else fields


@pytest.mark.parametrize("kinds", [(), ("gate_violation",), ("new_failure",),
                                   ("gate_violation", "new_failure")])
def test_suppressions_never_move_the_exit_ok_or_the_dirty_split(kinds):
    fields = failing(*kinds)
    without = verify.settle_verdict(verify.Verdict.passing()._replace(**fields))
    with_them = holding(ADDED, ADDED._replace(path="calc/rank.py", dirty=True), **fields)

    assert verify.exit_code(with_them) == verify.exit_code(without)
    assert with_them.ok is without.ok
    assert verify.dirty_counts(with_them) == verify.dirty_counts(without)
    shown, plain = payload(with_them), payload(without)
    assert (shown["ok"], shown["committed_findings"], shown["dirty_findings"]) == (
        plain["ok"], plain["committed_findings"], plain["dirty_findings"])
    assert verify.override_refusal(with_them) == verify.override_refusal(without)


def test_the_comment_shows_one_bullet_per_suppression_capped_at_twenty():
    many = [ADDED._replace(line=n) for n in range(1, 24)]
    verdict = holding(*many)

    lines = builder().verdict_line(payload(verdict), 0).splitlines()
    bullets = [line for line in lines if line.startswith("- ")]

    assert lines[0].startswith("**verify passed.**")
    assert len(bullets) == 21 and bullets[-1] == "- and 3 more coverage suppressions"
    assert bullets[0] == ("- coverage suppressions: `calc/grade.py:1`: marker `# pragma: no cover`, "
                          "text `    if total == 0:  # pragma: no cover`, setting null")


def test_a_failing_comment_lists_the_suppressions_after_its_findings():
    verdict = holding(ADDED, **failing("gate_violation"))

    lines = builder().verdict_line(payload(verdict), verify.exit_code(verdict)).splitlines()
    bullets = [line for line in lines if line.startswith("- ")]

    assert lines[0].startswith("**verify failed, exit 6: complexity gate")
    assert bullets[-1].startswith("- coverage suppressions: `calc/grade.py:12`")
    assert bullets[0].startswith("- gate: ")


# --- verify's call: the patch and the scope claims ----------------------------------------

CONFIG = """
[crapkit]
target = 6

[[scope]]
name = "calc"
paths = ["calc"]
languages = ["python"]

[[scope]]
name = "web"
paths = ["web"]
languages = ["typescript"]

[exclude]
globs = ["calc/vendor/**"]
"""


def test_verify_lists_only_what_a_scope_claims():
    """A .md page, an excluded file and a file outside every scope add pragmas
    that nobody lists; the claimed .py and .ts files list theirs."""
    cfg = load_config_text(CONFIG)
    pragma = "x = 1  # pragma: no cover"
    diff = "".join([patch("calc/grade.py", [pragma]), patch("web/rank.ts", ["/* c8 ignore next */"]),
                    patch("calc/notes.md", [pragma]), patch("calc/vendor/lib.py", [pragma]),
                    patch("tools/run.py", [pragma])])

    listed = verifying._added_suppressions(diff, cfg, {"web/rank.ts"})

    assert [(s.path, s.line, s.dirty) for s in listed] == [("calc/grade.py", 10, False),
                                                          ("web/rank.ts", 10, True)]
