"""Python functions as crapkit lists them, against Python's own ast.

The standard library's ast is the Python reader's outside oracle
(oracles/py_ast_oracle.py): which defs a file holds, the line each starts and
ends on, and its name. Three corpora are read: crapkit's own source tree
(every function, 2,145 of 2,145, push), the named shapes of analysis_shapes
(push), and CPython's Lib at the tag the full corpus pins for the running
Python (member cpython-<major>.<minor>, nightly, one run per Python). A file
ast rejects is left out and counted in the run log, never compared.

crapkit's name for a Python def is documented, not PEP 3155's __qualname__:
classes are left out and each enclosing def is named once
(docs/upgrading.md#analysis-version-11). That transform is two rulings rows,
each pinned below by a hand case with both values.

The unread-def net (a file cut inside a def's signature is refused, never
scored) is checked under crapkit's reader and under lizard's stock reader,
which is what runs once crapkit's corrected reader retires.
"""
import re
import sys

import pytest

from accuracy.analysis_oracles import analysis_corpora, analysis_inventory, analysis_shapes
from accuracy.analysis_oracles.oracles import py_ast_oracle
from accuracy.kit import rulings, runlog

pytestmark = pytest.mark.process
# The first Python whose grammar holds each version-gated shape, from the
# PEP's Python-Version header: 695 type parameters and 701 same-quote nested
# f-strings 3.12, 750 t-strings and 758 unparenthesized except 3.14.
SHAPE_NEEDS = {"pep695": (3, 12), "pep750_tstring": (3, 14), "pep758_except": (3, 14),
               **dict.fromkeys(analysis_shapes.PEP701_SHAPES, (3, 12))}


def _shape_param(name: str):
    """One shape's parameter: a shape newer than the running Python carries the
    python marker, so that Python deselects it and its node id still exists for
    the tables that name it (retro.tsv's R38 row names pep695)."""
    marks = [pytest.mark.python(*SHAPE_NEEDS[name])] if name in SHAPE_NEEDS else []
    return pytest.param(f"shapes/{name}.py", id=f"shapes/{name}.py", marks=marks)


SHAPES = [_shape_param(name) for name in sorted(analysis_shapes.PY_SHAPES)]


def _text(data) -> str:
    return data.decode("utf-8") if isinstance(data, bytes) else data


def _ast_rows(source) -> list[tuple]:
    return sorted((fn.start, fn.end, py_ast_oracle.enclosing_defs_name(fn))
                  for fn in py_ast_oracle.functions(_text(source)))


def crapkit_name(row: dict) -> str:
    """The name part of a Python long name: the text before its parameter list."""
    return row["long_name"].split("(")[0].strip()


def _crapkit_rows(measured, path: str) -> list[tuple]:
    return sorted((row["start"], row["end"], crapkit_name(row)) for row in measured.in_file(path))


def _spans(rows: list[tuple]) -> list[tuple]:
    return [row[:2] for row in rows]


def _differences(files: dict, measured, pick) -> dict:
    """{path: (crapkit's, ast's)} for every file where `pick` of the two differs."""
    pairs = {path: (pick(_crapkit_rows(measured, path)), pick(_ast_rows(data)))
             for path, data in files.items()}
    return {path: pair for path, pair in pairs.items() if pair[0] != pair[1]}


def _names(rows: list[tuple]) -> list[tuple]:
    return rows


# ast's def count over src/crapkit: 2,145 at the program's base commit
# (901c6986), 2,198 once the runtime guards (invariants.py and its call sites)
# landed, 2,387 once the fixes to the Rust, Go, Zig and line-end readers, the
# churn window, the coverage joins and the score arithmetic landed, 2,388 once
# the cognitive pass read its `?` rule through lizardcognitive._counts_question,
# 2,554 once the C-family and Java readers (lizardclike, lizardjava) landed,
# 2,591 once the Swift reader (lizardswift) landed, 2,637 once the shell and
# PowerShell string and reserved-word passes landed, 2,767 once the cognitive
# pass read each language's own rules (dialects, recursion by call, bodies),
# 2,784 once the nesting column read that pass in every language, 2,847 once the
# PowerShell reader's spelling and parameter passes and the own-lines shingler
# landed, 3,661 once the program merged into the 0.8.1 release tree, 3,668 once
# the gate named the ceiling it judged, an override with no alert command was
# refused first, and a deleted marks file read as the marks its history held,
# 3,673 once the report read which marks a revision held off its own blob,
# 3,672 once lane_stamps dropped unreadable_stamps, which nothing called, and
# 3,679 once keys.py took the mark index (gate-group-01, 0.9.0); 3,703 once
# verify.FINDING_KINDS took the per-kind sites (gate-group-05), 3,704 once
# keys took the mark lookups (gate-group-02), 3,716 once gate.py took the
# touch, ceiling and pardon rules verify judged by (gate-group-06), 3,714
# once the marks history read whole revisions (gate-group-04a), and 3,728
# once keys answered which mark judges a function and which keys pair as a
# move (gate-group-03), and 3,737 once marks_history answered the marks a
# commit held and the moves between revisions (gate-group-04). On
# 090/integration it reached 3,740 once scaffold read its runner facts off the
# toolchain table (m1-foundations-07), 3,745 once repopath's placing rule said
# why it left a path unplaced (m1-foundations-03), 3,785 once toolchain.infer
# read a lane's runner and doctor printed it (m1-foundations-08), 3,794 once
# score joined coverage evidence to inventory spans (m1-foundations-05), and
# 3,804 once covstream took HashingReader and the line reader (m1-readers-10).
# On 090/gate-group it reached 3,750 once verify --json listed every finding
# as one item and verify's claimed-name stop became a verdict (gate-group-10),
# 3,755 once rescore --gate and check_gate judged through the gate module
# (gate-group-07), 3,764 once hook-precommit judged its staged functions
# through the gate module (gate-group-08), 3,763 once claude-hook judged the
# edited file through it (gate-group-09), and 3,772 once programs answered
# where crapkit finds the programs it starts (gate-group-15). The two lines
# met at 3,839, and 3,840 once the analysis pool started its workers under
# PYTHONSAFEPATH (gate-group-17). 090/integration then reached 3,810 once the
# runner refusals and hints read the spelled runner (m1-foundations-09), and
# the second sync met at 3,846. On 090/m5-comment-fixture it reached 3,851
# once crapkit.payload read every command's outcome (m5-comment-fixture-01).
# 090/m1-foundations reached 3,813 once the producer facts read the coverage
# format adapter (m1-foundations-10), the third sync met at 3,849, and its
# sync into 090/m5-comment-fixture met at 3,854. It reached 3,868 once a
# coverage run over uncommitted edits recorded dirty (m5-comment-fixture-07).
# A src change that adds or drops a def moves it on purpose: recount with
# py_ast_oracle.functions and change it in the same commit. 090/metric-stamp
# reached 3,850 with analyze.analysis_version_of (metric-stamp-02), and 3,866
# once each marks revision carried the marks of the one it changed
# (gate-group-04a), and 3,862 once verify --json dropped the 0.8.1 per-kind
# keys (gate-group-13). The repair that names the js lane init wrote in its
# workspace note (m1-foundations-09) added one, the typed ratchet.MetricStamp
# and its members (metric-stamp-01) added six, and the repair that names a
# runner the root test script names in that note (m1-foundations-09) one more.
# 090/mission-3 reached 3,745 once gitio.blobs_at read a set of paths' bytes at
# one revision (mission-3-01), and the sync met at 3,878. It reached 3,884 once
# hook-precommit refused a marked rise with a block and a fix line of its own
# (mission-3-04). On 090/integration the one decode init and the full-suite
# guard read pytest's config files with (build-map-18) added one, for 3,871,
# whose sync into 090/m5-comment-fixture at 3,868 met at 3,890, and the next
# sync on 090/integration met at 3,885. It reached 3,892 once hook-precommit
# warned about a straddling marked function whose ccn rose since the diff base
# (mission-3-05). The per-scope stamp's reader and writer and
# keys.expression_language (metric-stamp-04) added 35 on 090/metric-stamp, and
# the sync met at 3,927. 090/mission-3 reached 3,898 once claude-hook spoke on
# marked functions (mission-3-06), and the sync met at 3,933. Its sync into
# 090/m5-comment-fixture at 3,890 met at 3,952.
# It reached 3,896 on the lane once the hook's override grant named the marks
# it kept and left a marks file it only kept marks in unwritten (mission-3-07),
# and the landing met at 3,937. The per-scope stamp merge (metric-stamp-09)
# added 22 on 090/metric-stamp, and the landing met at 3,959. 090/integration
# reached 3,943 once the marks history read one patch stream (mission-3-11),
# and the sync met at 3,965. verify's per-scope stamp check (metric-stamp-05)
# added 25. seed's per-scope stamps and `--scope` (metric-stamp-06) added 23.
# The flip refusal's note (metric-stamp-07) added 1. The lcov reader
# (m1-readers-03) added 34. `crapkit score` (m1-readers-11) added 26.
# The commented toolchain lanes and the reader note (m1-readers-04) added 15.
# score's JUnit report (m1-readers-12) added 4. Deleting the single-number
# stamp builders (metric-stamp-11) took 1 away, and the sync met at 4,096.
# The Cobertura reader and covstream's XML walk (m1-readers-05) added 30.
# The JaCoCo reader and the stanza's wrapper command (m1-readers-06) added 17.
# On 090/mission-4 the one whole-key rewrite for marks (mission-4-01) added 2,
# `ratchet move --function` (mission-4-02) added 16 and the merge driver's
# move pairing (mission-4-05) added 10, and its sync with metric-stamp-11 met
# at 4,045. ratchet report's move events (mission-4-06) added 5. The gate's
# pardon through a carried mark (mission-4-03a) added 14. Both hooks naming a
# carried mark and its refusal (mission-4-03b) added 5. verify's re-key of a
# carried mark (mission-4-04) added 4, and the sync met at 4,199.
# The Go coverprofile reader (m1-readers-07) added 24. On 090/integration
# the refusal head line the hook and rescore --gate share (mission-4-10)
# added 1, prune and seed keeping a carried mark (mission-4-07) added 8,
# and brief, explain and the worklist reading a carried mark (mission-4-08)
# added 7, and the sync met at 4,239. The repair that leaves a single-number
# stamp only ever read (metric-stamp-11) added 1, and the sync met at 4,240.
# The unread-def net's record of the defs lizard ends and of those it never
# ended (_note_ends, its wrapper and _never_ended), synced from main, added
# 3, and the sync met at 4,243. score reading a report under the directory
# that holds its keys (m1-readers-11: _placed, _prefixes) added 2, for 4,245
# on 090/integration. The unproved-key guard's Marks index (mission-4-03b
# repair) added 1, and _rescore_marks (mission-4-03a repair) added 1.
# Excluding rising scopes from seed's refused marks and kept-marks line
# (mission-4-07 repair: _drop_rising_refused, _in_scopes) added 2.
# `_out_target` checking non-directory ancestors, Windows folder writability,
# and read-only targets (m1-readers-12 repair) added 4, and the sync met at
# 4,253.
# 090/m5-comment-fixture's syncs met at 3,956, 3,988, 4,036, 4,088 and 4,092,
# 19 defs over 090/integration's 4,073. The Crossing row, the one baseline
# pass and the SARIF rules it derives (m5-comment-fixture-03) added 17, for
# 4,109, and its sync with 090/integration at 4,243 met at 4,279.
# The changed functions of each verify (m5-comment-fixture-04) added 4, for
# 4,283, and its sync with 090/integration at 4,245 met at 4,285.
# The suppression comments a change adds (m5-comment-fixture-05) added 9, for
# 4,294.
# The coverage-setting edits pass under Suppression (m5-comment-fixture-06)
# added 22, for 4,316.
# The added-marks listing and held_functions (m5-comment-fixture-08) added 11,
# for 4,327.
# Requiring --reason for new-function marks and crapkit-reasons.tsv
# (m5-comment-fixture-09) added 23, for 4,350.
# Keeping crapkit-reasons.tsv in step across marks writers and overrides
# (m5-comment-fixture-10) added 8, for 4,358.
# Adding crapkit-reasons.tsv merge=union to .gitattributes
# (m5-comment-fixture-11) added 10, for 4,368, and the landing into
# 090/integration met at 4,376.
# 090/lanes-visible reached 4,033 with lanes-visible-02, -03, -07, -11 and
# -04, and the sync met at 4,088. Each lane's line verdict in --json
# (lanes-visible-08) added 7 and --visible-only (lanes-visible-05) added 1,
# and the sync met at 4,262. The sync with 090/integration at 4,243 met at
# 4,266. The lane lint that stops only coverage, verify and doctor
# (lanes-visible-10) added 10, and the merge met at 4,276. Each lane's line
# verdict in worklist, next-item and brief (lanes-visible-09) added 6, and
# the merge met at 4,282; landing into 090/integration met at 4,415.
# 090/mission-9 reached 3,852 once doctor and init picked each lane's first-run
# probe from one table keyed by toolchain (mission-9-02), 3,867 once doctor
# read a vitest lane's node_modules for its coverage provider (mission-9-03),
# 3,868 once it WARNed on a provider built for another vitest major
# (mission-9-04), and 3,872 once a jest lane got the install-step check
# (mission-9-05). The mission-9 sync met at 3,908, 3,934 once doctor read a
# coverage.py lane's settings and tests for an unseen Python child
# (mission-9-07), and 3,942 once init folded many top-level packages into one
# scope per language (mission-9-08); landing into 090/integration met at 4,472.
# 090/mission-2 reached 4,023 once doctor warned on tracked files in a
# language no scope lists (mission-2-05), and its sync met at 4,078. The
# Kotlin reader correction, lizardkotlin (mission-2-18), added 23, and the
# sync met at 4,271. Ruby's end-closed block rule (mission-2-09) added 12,
# and the landing met at 4,283. Lua's end-closed block rule (mission-2-10)
# added 7. The Ruby reader correction, lizardruby (mission-2-15), added 30.
# Scala's case blocks and end markers in the modified and cognitive counts
# (mission-2-11) added 49, and the sync met at 4,380. The Lua reader correction,
# lizardlua (mission-2-16), added 4; landing into 090/integration met at 4,603.
# The deferred JSON print (schema-2-04) added 2 on 090/schema-2, and the
# landing into 090/integration met at 4,605.
# 090/m6-step-coverage reached 4,096 across m6-step-coverage-01..05, -12, -13,
# -15, -16, -17 (+78 defs), and the landing into 090/integration met at 4,683.
# The Python reader ending an f-string where PEP 701 ends it (hash-cost-07)
# added 16, and the landing into 090/integration met at 4,699.
# Per-scope and repo-wide complexity, coverage and CRAP limits and goals in
# config_contract and config (thresholds-01) added 14, and the landing into
# 090/integration met at 4,713.
# Catching init file write OSErrors in cli/admin.py (lanes-visible-10) added 1,
# and the landing into 090/integration met at 4,714.
# Validating crapkit-reasons.tsv before marks publish via ReasonsFile.follow_text
# (m5-comment-fixture-09 repair) added 1, for 4,715.
# JSON schema 2 (schema-2-05..07) added 9, and the landing into 090/integration met at 4,724.
# The C# reader correction, lizardcsharp (mission-2-17), added 36, and speculative
# type-argument lookahead in lizardtypescript (mission-2-19) added 14, and the landing
# into 090/integration met at 4,774.
# TypeScript and JavaScript shorthand decision and regex counts (mission-2-20) added 18,
# and the landing into 090/integration met at 4,792.
# Null grade on empty runs and published null coverage on unmeasured rows
# (schema-2-08, schema-2-09) added 6, and the landing into 090/integration met at 4,798.
# TypeScript and JavaScript function structure corrections (mission-2-21) added 50,
# and the landing into 090/integration met at 4,848.
# Kotlin '=' expression body helper lizardcognitive._equals_body (mission-2-18
# readers repair) added 1, for 4,853.
# Schema 2 mutation no_verdict, content-based stale, analysis_version tables and
# absent lane counts (schema-2-10..13, schema-2-16) added 3, and the sync met at 4,856.
# Recording and reading stored coverage floor and reason (criterion-02, -03)
# added 5, accepting 18-column criterion and named extension columns
# (criterion-04) added 10, writing the 18th criterion column (criterion-05)
# added 1, criterion JSON/MCP surfaces (criterion-06..08, -11, -12) and the
# record-field hook, side table and export/JSON/MCP surfaces (criterion-09, -10)
# added 34, and the sync with 090/integration met at 4,906.
# Rejecting non-finite record-field floats and promoting cross-run field kind
# changes to JSON (crit-r0-fields / criterion-09) added 3, for 4,909.
# On 090/protocol-2-step gitio's bounded path-list reads (protocol-2-step-22)
# added 3, the read-only store open (protocol-2-step-02) added 6, doctor's
# lizard requirement read (protocol-2-step-23) added 2, gitio answering
# claude-hook's git questions (protocol-2-step-01) added 4, doctor's scan for a
# test that replaces the trace function (protocol-2-step-24) added 8, the
# store's fault translation (protocol-2-step-26) added 10, rescore --coverage
# and lanes.read_artifact (protocol-2-step-25) added 10 with the artifact
# overlay (+44 over 090/integration), release-date stamp parsing and doctor's
# release-age INFO line (protocol-2-step-21) added 4, and init --skills in
# cli/admin.py (protocol-2-step-14) added 16 (+64 total); the step module and
# neutral CLI command (protocol-2-step-03a) added 50, routing claude-hook
# protocol 1 through step.run (protocol-2-step-03b) added 20, deleting
# claude-hook's judging ladder (protocol-2-step-03c) removed 38, adding
# StepState and step-relative history (protocol-2-step-04) added 28, step
# packet renderer and protocol 2 (protocol-2-step-05, -06) added 55,
# syncing with 090/integration (dropping _unmeasured in favor of
# score.published_coverage) met at 5,032 (recounted from 5,031). Adding
# doctor.session_version_line (protocol-2-step-19) added 1, for 5,033,
# moving Bash/pathless tree walk into step._walk_tree (protocol-2-step-07)
# added 5, for 5,038, adding the session notice across step, claude_hook
# and mcp_server added 16, for 5,054, adding agents_block and init
# --skills AGENTS.md wiring (protocol-2-step-18) added 20, for 5,074,
# adding the stop check in step, claude_hook and config (protocol-2-step-09)
# added 25, for 5,099, adding the Codex host adapter and Codex manifest
# doctor checks (protocol-2-step-11) added 19, for 5,118, and per-workspace
# JS lanes, scope isolation, workspace provider install lines and doctor
# --tune lane slots (protocol-2-step-20) added 10, for 5,128.
# Landing 090/protocol-2-step onto 090/integration met at 5,223.
# Adding tree_record and persisted step-coverage delivery with --last and
# --deadline (m6-step-coverage-07) added 33, for 5,256.
# Syncing 090/integration (5,276) with newly skipped test reporting
# (m6-step-coverage-14) and node_modules linking in lent worktrees
# (m6-step-coverage-08) met at 5,308. Re-judging fresh step-coverage
# before classifying step findings (protocol-2-step-15) added 10, for 5,318.
# Guarding AGENTS.md and skill-file OSErrors and preflighting AGENTS.md
# writability before writing skills (protocol-2-step-18 repair) added 7,
# for 5,325.
# Syncing 090/integration (5,333) into 090/thresholds (thresholds-01..04,
# plus step/claude_hook ccn_limit support) met at 5,404.
SRC_DEFS = 5413


def test_spans_match_ast(src_corpus, src_inventory, py_shape_inventory):
    """Every def ast finds in crapkit's source and in the shapes is one row
    spanning the def line to its body's last line, and no other row exists:
    3,673 of 3,673 on crapkit's source."""
    shapes = analysis_shapes.py_shape_files()
    misses = _differences(src_corpus.files, src_inventory, _spans)
    ast_defs = sum(map(len, map(_ast_rows, src_corpus.files.values())))
    runlog.note("skipped_files", oracle="ast", count=len(src_corpus.rejected), defs=ast_defs,
                misses=len(misses))

    assert misses == {}
    assert _differences(shapes, py_shape_inventory, _spans) == {}
    assert (src_corpus.rejected, ast_defs, len(src_inventory.rows)) == ((), SRC_DEFS, SRC_DEFS)


@pytest.mark.parametrize("path", SHAPES)
def test_function_count_matches_ast(path, py_shape_inventory):
    source = analysis_shapes.py_shape_files()[path]

    assert len(py_shape_inventory.in_file(path)) == len(py_ast_oracle.functions(source))


@pytest.mark.parametrize("path", SHAPES)
def test_names_match_ast(path, py_shape_inventory):
    source = analysis_shapes.py_shape_files()[path]

    assert _crapkit_rows(py_shape_inventory, path) == _ast_rows(source)


def test_qualified_names_match_ast(src_corpus, src_inventory):
    assert _differences(src_corpus.files, src_inventory, _names) == {}


def shapes_too_new(version: tuple) -> list[str]:
    return sorted(name for name, needs in SHAPE_NEEDS.items() if version < needs)


def test_shapes_the_running_python_rejects_are_counted():
    """A shape newer than the running Python is left out, never compared; on
    a Python that has its syntax it is compared like any other. Exactly the
    shapes the PEPs date after the running Python are rejected."""
    rejected = analysis_shapes.rejected_shapes()
    runlog.note("skipped_files", oracle="ast-shapes", count=len(rejected))

    assert rejected == shapes_too_new(sys.version_info[:2])


def test_the_shape_dates_follow_the_peps():
    assert shapes_too_new((3, 11)) == ["pep695", *sorted(analysis_shapes.PEP701_SHAPES),
                                       "pep750_tstring", "pep758_except"]
    assert shapes_too_new((3, 13)) == ["pep750_tstring", "pep758_except"]
    assert shapes_too_new((3, 14)) == []


NAME_CASES = {"AO-PY-NAME-CLASS": ("shapes/methods.py", "method"),
              "AO-PY-NAME-LOCALS": ("shapes/three_deep.py", "inner")}


@pytest.mark.parametrize("ruling_id", sorted(NAME_CASES))
def test_the_documented_name_transform_is_pinned(ruling_id, py_shape_inventory):
    """PEP 3155's qualname against the documented name, for one hand case each."""
    path, name = NAME_CASES[ruling_id]
    source = analysis_shapes.py_shape_files()[path]
    fn = next(fn for fn in py_ast_oracle.functions(source) if fn.name == name)
    row = next(row for row in py_shape_inventory.in_file(path) if row["start"] == fn.start)

    assert crapkit_name(row) == py_ast_oracle.enclosing_defs_name(fn)
    rulings.pin_ruling(ruling_id, crapkit=crapkit_name(row), oracle=fn.qualname)


# --- the unread-def net -------------------------------------------------------------------

# A whole def ahead of every cut: a file dropped silently keeps its row, a
# refused one has none.
WHOLE = "def whole(x):\n    return x\n\n\n"


def _cuts(name: str, source: str) -> dict[str, str]:
    """Two files per def, each ending inside its signature: just after the
    parameter list opens, and just before the colon that ends it."""
    source = py_ast_oracle.normalized(source)
    cut = {}
    for number, (start, colon_end) in enumerate(py_ast_oracle.signature_spans(source)):
        cut[f"cut/{name}-{number}-open.py"] = WHOLE + source[:source.index("(", start) + 1]
        cut[f"cut/{name}-{number}-colon.py"] = WHOLE + source[:colon_end - 1]
    return cut


def cut_files(shapes: dict) -> dict[str, str]:
    """Every cut of every shape, each one a file ast rejects."""
    stem = {path: path.removeprefix("shapes/").removesuffix(".py") for path in shapes}
    return {cut: text for path, source in shapes.items()
            for cut, text in _cuts(stem[path], source).items()}


READERS = {"crapkit": analysis_inventory.PLAIN, "stock": analysis_inventory.STOCK_PYTHON}
# The stock reader runs serially; eight shapes keep its repo small.
NET_SHAPES = ("issue72", "annotated_return", "pep695", "three_deep", "one_line_defs",
              "methods", "wrapped_signature", "continued_signature")


def _net_files() -> dict[str, str]:
    """The net shapes the running Python parses: ast finds each cut point, so a
    shape newer than the interpreter (pep695 on 3.11) is left to the others."""
    shapes = analysis_shapes.py_shape_files()
    paths = (f"shapes/{name}.py" for name in NET_SHAPES)
    return {path: shapes[path] for path in paths if path in shapes}


@pytest.mark.parametrize("reader", sorted(READERS))
def test_unread_def_net_under_both_readers(reader, measure_set):
    """Each cut file is one ast rejects, and crapkit refuses it: no row, not even
    the whole def ahead of the cut. The whole files belong to
    test_spans_match_ast under crapkit's reader; the stock reader misreads some
    of them on purpose (tests/unit/test_lizardpython.py pins each misread), so
    only the cut files are compared under it."""
    whole = _net_files()
    cuts = cut_files(whole)
    measured = measure_set({**whole, **cuts}, READERS[reader])

    assert [path for path, text in cuts.items() if py_ast_oracle.parses(text)] == []
    assert [path for path in cuts if measured.in_file(path)] == []


def test_the_src_corpus_reads_the_tree_the_source_variable_names(tmp_path, monkeypatch):
    """The calc mutation stage names its checkout's src/crapkit, since mutmut's
    copy is rewritten with trampolines; unset, the corpus is this checkout's."""
    (tmp_path / "cli").mkdir()
    (tmp_path / "cli" / "a.py").write_bytes(b"def f():\n    return 1\n")
    monkeypatch.setenv(analysis_corpora.SOURCE_ENV, str(tmp_path))

    assert sorted(analysis_corpora.crapkit_sources().files) == ["crapkit/cli/a.py"]
    monkeypatch.delenv(analysis_corpora.SOURCE_ENV)
    assert analysis_corpora.source_root() == analysis_corpora.REPO / "src" / "crapkit"


# --- CPython Lib at one pinned tag per Python -------------------------------------------------

def test_stdlib_sources_read_the_running_pythons_member(tmp_path):
    """The member named for the running Python is read, under its own prefix;
    another Python's member is not, and a file ast rejects is counted."""
    member = analysis_corpora.cpython_member(analysis_corpora.running_minor())
    files = {f"{member}/Lib/pkg/a.py": "def f():\n    return 1\n",
             f"{member}/Lib/bad.py": "def f(:\n", f"{member}/Lib/test/t.py": "x = 1\n",
             "cpython-3.0/Lib/other.py": "y = 1\n"}
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_bytes(text.encode("utf-8"))

    corpus = analysis_corpora.stdlib_sources(tmp_path)

    assert sorted(corpus.files) == [f"{member}/Lib/pkg/a.py"]
    assert corpus.rejected == (f"{member}/Lib/bad.py",)


def test_a_missing_cpython_member_names_the_folder_looked_for(tmp_path):
    looked = tmp_path / "cpython-3.99" / "Lib"

    with pytest.raises(analysis_corpora.CorpusMissing, match=re.escape(str(looked))):
        analysis_corpora.stdlib_sources(tmp_path, "3.99")


@pytest.mark.nightly
def test_stdlib_spans_and_names_match_ast(stdlib_corpus, stdlib_inventory):
    """Every def ast finds in the pinned Lib is one row with ast's span and
    name. The run log carries the member, the files and defs read, the
    misses and the files ast rejected, once per Python."""
    misses = _differences(stdlib_corpus.files, stdlib_inventory, _names)
    member = analysis_corpora.cpython_member(analysis_corpora.running_minor())
    runlog.note("skipped_files", oracle=f"ast-stdlib {member}", count=len(stdlib_corpus.rejected),
                files=len(stdlib_corpus.files),
                defs=sum(map(len, map(_ast_rows, stdlib_corpus.files.values()))),
                misses=len(misses))

    assert misses == {}
    assert len(stdlib_corpus.files) > 90
