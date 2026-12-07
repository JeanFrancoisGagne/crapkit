"""Every field each coverage adapter reads, and one minimal artifact per format.

FIELDS holds one row per field an adapter in coverage_format._FORMATS reads:

- format: the _FORMATS key.
- locator: where the field sits, spelled the way the format's builder reads it.
  A JSON format spells a dotted path of keys from the document root, where `*`
  stands for the first member of a map or array and any other segment is a key
  (a member id such as `0` picks that member). A line-based format such as lcov
  or a Go coverprofile spells a record tag and a field position, and an XML
  format such as Cobertura or JaCoCo an element and an attribute: each format's
  builder reads its own spelling, so the columns do not change.
- required: True when an artifact without the field is refused.
- type: the kind of value the producer writes there (a key of WRONG).
- absent: what the adapter makes of the field when it is not there. For a
  required field, the words the refusal prints besides the field and the file;
  for an optional one, a ReadsAs: the artifact reads the same with the field set
  to that value, and the minimal artifact without the field reads as its
  `reads`, written out. None marks a member of a map or an array, which has no
  absence of its own: dropping one is another artifact, not a missing field.
- named: the words a refusal names the field by.

minimal_artifact(format, drop=None, retype=None) writes the format's smallest
valid artifact, with the field at `drop` left out or the field at retype's
locator set to retype's value. Every row's locator is present in it.

A new reader adds its rows here and its builder to _BUILDERS. Rules that tie
two fields together (covered at most total, a count without its partner, id
pairing, v8's branch clamp) stay in the reader's own test file.
"""
from __future__ import annotations

import copy
import json
import re
from array import array
from typing import NamedTuple

from crapkit.score import FileEvidence, FnCoverage


class ReadsAs(NamedTuple):
    """An optional field's reading: the artifact reads as if the field held
    `value`, and the minimal artifact without the field reads as `reads`, what
    read() gives per file (function coverage, FileEvidence), written out so no
    test compares one read with another."""

    value: object
    means: str
    reads: tuple[dict, dict]


class Field(NamedTuple):
    format: str
    locator: str
    required: bool
    type: str
    absent: object
    named: str


class FormatCriterion(NamedTuple):
    """Which field locators of a format give branch and statement criteria."""

    format: str
    branch: tuple[str, ...]
    statement: tuple[str, ...]


# The values a field of each type is retyped to. `{}` on an object that is not a
# map empties it; a map's `{}` is an empty map, which the producer writes.
WRONG = {
    "object": [None, [1], "2", 1.5, True, {}],
    "array": [None, {}, "2", 1.5, True],
    "integer": ["2", 1.5, 1.0, True, [1], {}, None],
    "line number": ["2", 1.5, 1.0, True, 0, -1, [1], {}, None],
    "count": ["2", 1.5, True, -1, [1], {}, None],
    "branch count": ["2", 1.5, True, [1], {}, None],
    "line numbers": [None, 5, "5", {"5": 1}, ["5"], [1.5], [True], [None]],
    "branch arcs": [None, 5, "5", {"5": 1}, ["5"], [1.5], [True], [None], [[1]], [["2", 3]]],
    "string": [5, 1.5, True, [1], {}, None],
    "boolean": ["2", 1, 1.5, [1], {}, None],
    # lcov is text: a field holds whatever characters stand between its commas,
    # so its wrong values are text too. A path, a block or branch id, a checksum
    # and a whole record payload take any text, so nothing retypes them.
    "lcov line": ["x", "-1", "1.5", "nan", ""],
    "lcov count": ["x", "-1", "1.5", "nan", "inf", ""],
    "lcov taken": ["x", "-1", "1.5", "inf", ""],
    "lcov path": [],
    "lcov text": [],
    "lcov record": [],
    # A Cobertura or JaCoCo attribute is text too. A filename, a source and a
    # package or sourcefile name take any text.
    "xml line": ["x", "-1", "1.5", "nan", ""],
    "xml count": ["x", "-1", "1.5", "nan", "inf", ""],
    "xml boolean": ["x", "1", "True", ""],
    "xml conditions": ["x", "50%", "(1/2)", "50% (3/2)", ""],
    "xml path": [],
    # A Go coverprofile is text too: the mode line's word, a block's position
    # range and its two counts. A file path takes any text.
    "go mode": ["x", "SET", "1", ""],
    "go range": ["x", "1.1", "1.1,2", "-1.1,2.2", ""],
    "go count": ["x", "-1", "1.5", "nan", "inf", ""],
    "go path": [],
}

# Per format, the keys whose members are ids (a file, a function, a counter), not
# fields. "" is the document root.
MAPS = {
    "istanbul": {"", "fnMap", "f", "statementMap", "s", "branchMap", "b"},
    "coveragepy": {"files", "functions", "classes", "contexts"},
    "lcov": set(),
    "cobertura": set(),
    "jacoco": set(),
    "coverprofile": set(),
}

FILE_KEYS = {"istanbul": "src/app.ts", "coveragepy": "src/a.py", "lcov": "src/a.rs",
             "cobertura": "src/a.cpp", "jacoco": "src/a.java", "coverprofile": "src/a.go"}
# The module path the minimal coverprofile's import paths sit under: the
# contract suite writes a go.mod naming it at each artifact's root.
GO_MODULE = "example.com/m"

_FN = "*.fnMap.*"
_B0, _B1, _B2 = "*.branchMap.0", "*.branchMap.1", "*.branchMap.2"
_PY_FN = "files.*.functions.*"


def _reads(format: str, *functions: FnCoverage, dead: tuple[int, ...] = (5,),
           arcs: tuple = ()) -> tuple[dict, dict]:
    """What read() gives for the format's minimal artifact: these functions,
    these dead lines and these branch arcs in its one file."""
    key = FILE_KEYS[format]
    return {key: list(functions)}, {key: FileEvidence(None, array("I", dead), arcs=arcs)}


# The function each minimal artifact (below) holds, as read() gives it. f holds
# istanbul's statements on lines 2, 3 and 5, and with its body read from the
# signature, or to the end of its last line, one more that ran.
_F = FnCoverage("f", 1, 6, True, 6, 3, 3, 2, full_listing=True)
_F_WIDER = _F._replace(statements_total=4, statements_covered=3)
_IST_ARCS = ((1, 6, (2, 2, 0, 0), True), (1, 6, (2, 2, 0, 1), False),
             (1, 6, (3, 0, 0, 0), False), (1, 6, (3, 0, 0, 1), True),
             (1, 6, (4, 2, 0, 0), True), (1, 6, (4, 2, 0, 1), False))
_IST_ARCS_B0_COL0 = ((1, 6, (2, 0, 0, 0), True), (1, 6, (2, 0, 0, 1), False),
                     (1, 6, (3, 0, 0, 0), False), (1, 6, (3, 0, 0, 1), True),
                     (1, 6, (4, 2, 0, 0), True), (1, 6, (4, 2, 0, 1), False))
_IST_ARCS_B2_COL0 = ((1, 6, (2, 2, 0, 0), True), (1, 6, (2, 2, 0, 1), False),
                     (1, 6, (3, 0, 0, 0), False), (1, 6, (3, 0, 0, 1), True),
                     (1, 6, (4, 0, 0, 0), True), (1, 6, (4, 0, 0, 1), False))
_PY_F = FnCoverage("f", 1, 5, True, 2, 1, 3, 2)
_PY_ARCS = ((1, 5, (2, 3), True), (1, 5, (2, 5), False))
MINIMAL_EVIDENCE = {
    "istanbul": FileEvidence(None, array("I", [5]), arcs=_IST_ARCS),
    "coveragepy": FileEvidence(None, array("I", [5]), arcs=_PY_ARCS),
}
# lcov hands no function records: its one file reads as its DA lines 1-3 hit,
# line 5 missed, and the two arms on line 2, one taken.
_LCOV_READS = ({FILE_KEYS["lcov"]: []},
               {FILE_KEYS["lcov"]: FileEvidence(array("I", [1, 2, 3]), array("I", [5]),
                                                ((2, 2, 1),))})
_LCOV_ANY_RECORD = "function records give no evidence, so the file reads the same"
# Cobertura hands no function records either: its one class reads as lines 1-3
# hit, line 5 missed, and line 2's two conditions, one taken.
_COBERTURA_READS = ({FILE_KEYS["cobertura"]: []},
                    {FILE_KEYS["cobertura"]: FileEvidence(array("I", [1, 2, 3]), array("I", [5]),
                                                          ((2, 2, 1),))})
_COBERTURA_LINES_ONLY = ({FILE_KEYS["cobertura"]: []},
                         {FILE_KEYS["cobertura"]: FileEvidence(array("I", [1, 2, 3]),
                                                               array("I", [5]))})

FIELDS = [
    Field("istanbul", "*", True, "object", None, "the file entry"),
    Field("istanbul", "*.fnMap", False, "object",
          ReadsAs({}, "no function is measured", _reads("istanbul")), "`fnMap`"),
    Field("istanbul", _FN, True, "object", None, "fnMap['0']"),
    Field("istanbul", f"{_FN}.name", False, "string",
          ReadsAs("(anonymous)", "the function is named (anonymous)",
                  _reads("istanbul", _F._replace(name="(anonymous)"), arcs=_IST_ARCS)), "name"),
    Field("istanbul", f"{_FN}.decl", True, "object", (), "decl.start.line"),
    Field("istanbul", f"{_FN}.decl.start", True, "object", (), "decl.start.line"),
    Field("istanbul", f"{_FN}.decl.start.line", True, "integer", (), "decl.start.line"),
    Field("istanbul", f"{_FN}.decl.start.column", False, "integer",
          ReadsAs(0, "the signature starts the line", _reads("istanbul", _F, arcs=_IST_ARCS)),
          "column"),
    Field("istanbul", f"{_FN}.loc", True, "object", (), "loc.end.line"),
    Field("istanbul", f"{_FN}.loc.start", False, "object",
          ReadsAs({}, "the body starts at the signature",
                  _reads("istanbul", _F_WIDER, arcs=_IST_ARCS)),
          "loc.start"),
    Field("istanbul", f"{_FN}.loc.start.line", False, "integer",
          ReadsAs(None, "the body starts at the signature",
                  _reads("istanbul", _F_WIDER, arcs=_IST_ARCS)),
          "loc.start.line"),
    Field("istanbul", f"{_FN}.loc.start.column", False, "integer",
          ReadsAs(0, "the body starts the line", _reads("istanbul", _F_WIDER, arcs=_IST_ARCS)),
          "column"),
    Field("istanbul", f"{_FN}.loc.end", True, "object", (), "loc.end.line"),
    Field("istanbul", f"{_FN}.loc.end.line", True, "integer", (), "loc.end.line"),
    Field("istanbul", f"{_FN}.loc.end.column", False, "integer",
          ReadsAs(None, "the function ends with its last line",
                  _reads("istanbul", _F_WIDER, arcs=_IST_ARCS)),
          "column"),
    Field("istanbul", "*.f", True, "object", (), "`f`"),
    Field("istanbul", "*.f.*", True, "count", None, "f['0']"),
    Field("istanbul", "*.statementMap", False, "object",
          ReadsAs({}, "no statement is measured, so the fnMap may not list every function",
                  _reads("istanbul", _F._replace(statements_total=0, statements_covered=0,
                                                 full_listing=False), dead=(), arcs=_IST_ARCS)),
          "`statementMap`"),
    Field("istanbul", "*.statementMap.*", True, "object", None, "`statementMap['0']`"),
    Field("istanbul", "*.statementMap.*.start", False, "object",
          ReadsAs({}, "the statement is left out",
                  _reads("istanbul", _F._replace(statements_total=2, statements_covered=1),
                         arcs=_IST_ARCS)),
          "`statementMap['0'].start`"),
    Field("istanbul", "*.statementMap.*.start.line", False, "integer",
          ReadsAs(None, "the statement is left out",
                  _reads("istanbul", _F._replace(statements_total=2, statements_covered=1),
                         arcs=_IST_ARCS)),
          "`statementMap['0'].start.line`"),
    Field("istanbul", "*.statementMap.*.start.column", False, "integer",
          ReadsAs(0, "the statement starts the line", _reads("istanbul", _F, arcs=_IST_ARCS)),
          "column"),
    Field("istanbul", "*.s", True, "object", (), "`s`"),
    Field("istanbul", "*.s.*", True, "count", None, "s['0']"),
    Field("istanbul", "*.branchMap", False, "object",
          ReadsAs({}, "no branch is measured",
                  _reads("istanbul", _F._replace(branches_total=0, branches_covered=0))),
          "`branchMap`"),
    Field("istanbul", _B0, True, "object", None, "branchMap['0']"),
    Field("istanbul", f"{_B0}.loc", True, "object", (), "branchMap['0'] has no loc.start.line"),
    Field("istanbul", f"{_B0}.loc.start", True, "object", (),
          "branchMap['0'] has no loc.start.line"),
    Field("istanbul", f"{_B0}.loc.start.line", True, "integer", (),
          "branchMap['0'] has no loc.start.line"),
    Field("istanbul", f"{_B0}.loc.start.column", False, "integer",
          ReadsAs(0, "the branch starts the line",
                  _reads("istanbul", _F, arcs=_IST_ARCS_B0_COL0)), "column"),
    Field("istanbul", f"{_B0}.locations", False, "array",
          ReadsAs(None, "the hit counts are not checked against the branch's paths",
                  _reads("istanbul", _F, arcs=_IST_ARCS)), "locations"),
    # A branch with no loc sits on the `line` producers write beside it.
    Field("istanbul", _B1, True, "object", None, "branchMap['1']"),
    Field("istanbul", f"{_B1}.line", True, "integer", (), "branchMap['1'] has no loc.start.line"),
    # When a branch carries both `line` and `loc`, dropping `loc` or `loc.start`
    # falls back to column 0 of `line`.
    Field("istanbul", f"{_B2}.loc", False, "object",
          ReadsAs({}, "the branch sits at column 0 of its line",
                  _reads("istanbul", _F, arcs=_IST_ARCS_B2_COL0)), "loc"),
    Field("istanbul", f"{_B2}.loc.start", False, "object",
          ReadsAs({}, "the branch sits at column 0 of its line",
                  _reads("istanbul", _F, arcs=_IST_ARCS_B2_COL0)), "loc.start"),
    Field("istanbul", "*.b", True, "object", (), "`b`"),
    Field("istanbul", "*.b.*", True, "array", None, "`b['0']`"),
    Field("istanbul", "*.b.*.*", True, "branch count", None, "b['0'][0]"),

    Field("coveragepy", "meta", False, "object",
          ReadsAs({}, "branches are measured when a function carries branch counts",
                  _reads("coveragepy", _PY_F, arcs=_PY_ARCS)), "meta"),
    Field("coveragepy", "meta.branch_coverage", False, "boolean",
          ReadsAs(False, "branches are measured when a function carries branch counts",
                  _reads("coveragepy", _PY_F, arcs=_PY_ARCS)), "branch_coverage"),
    Field("coveragepy", "files", False, "object",
          ReadsAs({}, "no file is measured", ({}, {})), "'files'"),
    Field("coveragepy", "files.*", True, "object", None, "the file entry"),
    Field("coveragepy", "files.*.missing_lines", False, "line numbers",
          ReadsAs([], "no line of the file is dead",
                  _reads("coveragepy", _PY_F, dead=(), arcs=_PY_ARCS)),
          "missing_lines"),
    Field("coveragepy", "files.*.functions", True, "object", ("coverage>=7.13.1",), "function"),
    Field("coveragepy", _PY_FN, True, "object", None, "f: no summary object"),
    Field("coveragepy", f"{_PY_FN}.start_line", True, "line number",
          ("no start_line", "coverage>=7.13.1"), "start_line"),
    Field("coveragepy", f"{_PY_FN}.executed_lines", False, "line numbers",
          ReadsAs([], "the region ends on its last missing or excluded line",
                  _reads("coveragepy", _PY_F, arcs=_PY_ARCS)), "executed_lines"),
    Field("coveragepy", f"{_PY_FN}.missing_lines", False, "line numbers",
          ReadsAs([], "the region ends on its last executed or excluded line",
                  _reads("coveragepy", _PY_F._replace(end=3),
                         arcs=((1, 3, (2, 3), True), (1, 3, (2, 5), False)))), "missing_lines"),
    Field("coveragepy", f"{_PY_FN}.excluded_lines", False, "line numbers",
          ReadsAs([], "the region ends on its last executed or missing line",
                  _reads("coveragepy", _PY_F, arcs=_PY_ARCS)), "excluded_lines"),
    Field("coveragepy", f"{_PY_FN}.executed_branches", False, "branch arcs",
          ReadsAs([], "no branch arc of the function ran",
                  _reads("coveragepy", _PY_F, arcs=((1, 5, (2, 5), False),))),
          "executed_branches"),
    Field("coveragepy", f"{_PY_FN}.missing_branches", False, "branch arcs",
          ReadsAs([], "no branch arc of the function was missed",
                  _reads("coveragepy", _PY_F, arcs=((1, 5, (2, 3), True),))),
          "missing_branches"),
    Field("coveragepy", f"{_PY_FN}.summary", True, "object", (), "summary"),
    Field("coveragepy", f"{_PY_FN}.summary.num_statements", True, "count", (), "num_statements"),
    Field("coveragepy", f"{_PY_FN}.summary.covered_lines", True, "count", (), "covered_lines"),
    Field("coveragepy", f"{_PY_FN}.summary.num_branches", True, "count", (), "num_branches"),
    Field("coveragepy", f"{_PY_FN}.summary.covered_branches", True, "count", (),
          "covered_branches"),
    Field("coveragepy", f"{_PY_FN}.summary.excluded_lines", False, "count",
          ReadsAs(0, "no line of the function is excluded",
                  _reads("coveragepy", _PY_F, arcs=_PY_ARCS)),
          "excluded_lines"),

    # lcov: TAG is the first record with that tag, TAG.n its n-th comma field.
    Field("lcov", "SF", True, "lcov path", (), "SF"),
    Field("lcov", "DA.1", True, "lcov line", (), "DA"),
    Field("lcov", "DA.2", True, "lcov count", (), "DA"),
    Field("lcov", "DA.3", False, "lcov text",
          ReadsAs("", "the checksum is not read", _LCOV_READS), "DA"),
    Field("lcov", "BRDA.1", True, "lcov line", (), "BRDA"),
    Field("lcov", "BRDA.2", True, "lcov text", (), "BRDA"),
    Field("lcov", "BRDA.3", True, "lcov text", (), "BRDA"),
    Field("lcov", "BRDA.4", True, "lcov taken", (), "BRDA"),
    Field("lcov", "FN", False, "lcov record", ReadsAs("1,6,f", _LCOV_ANY_RECORD, _LCOV_READS),
          "FN"),
    Field("lcov", "FN.1", True, "lcov line", (), "FN"),
    # lcov 1's name, or lcov 2's end line; a name may hold commas, so it is never typed.
    Field("lcov", "FN.2", True, "lcov text", (), "FN"),
    Field("lcov", "FNDA", False, "lcov record", ReadsAs("1,f", _LCOV_ANY_RECORD, _LCOV_READS),
          "FNDA"),
    Field("lcov", "FNDA.1", True, "lcov count", (), "FNDA"),
    Field("lcov", "FNDA.2", True, "lcov text", (), "FNDA"),

    # Cobertura: TAG@ATTRIBUTE is an attribute of the first TAG element that
    # holds it, a bare TAG the text of the first TAG element.
    Field("cobertura", "source", False, "xml path",
          ReadsAs(".", "with no source a filename keys as written, under path_prefix",
                  _COBERTURA_READS), "source"),
    Field("cobertura", "class@filename", True, "xml path", (), "filename"),
    Field("cobertura", "line@number", True, "xml line", (), "number"),
    Field("cobertura", "line@hits", True, "xml count", (), "hits"),
    Field("cobertura", "line@branch", False, "xml boolean",
          ReadsAs("false", "a line with no branch attribute holds no branch", _COBERTURA_READS),
          "branch"),
    Field("cobertura", "line@condition-coverage", False, "xml conditions",
          ReadsAs("0% (0/0)", "a branch line with no condition-coverage gives line evidence "
                  "only", _COBERTURA_LINES_ONLY), "condition-coverage"),

    # JaCoCo: the same TAG@ATTRIBUTE spelling. Every line attribute is
    # required; the default package's name is empty, never absent.
    Field("jacoco", "package@name", True, "xml path", (), "a package has no name"),
    Field("jacoco", "sourcefile@name", True, "xml path", (), "a sourcefile has no name"),
    Field("jacoco", "line@nr", True, "xml line", (), "nr"),
    Field("jacoco", "line@mi", True, "xml count", (), "mi"),
    Field("jacoco", "line@ci", True, "xml count", (), "ci"),
    Field("jacoco", "line@mb", True, "xml count", (), "mb"),
    Field("jacoco", "line@cb", True, "xml count", (), "cb"),

    # Go coverprofile: `mode` is the first line's mode word, `block.FIELD` a
    # field of the first block line. Every field is required.
    Field("coverprofile", "mode", True, "go mode", (), "mode"),
    Field("coverprofile", "block.file", True, "go path", (), "a block names no file"),
    Field("coverprofile", "block.range", True, "go range", (), "position range"),
    Field("coverprofile", "block.statements", True, "go count", (), "statement count"),
    Field("coverprofile", "block.count", True, "go count", (), "hit count"),
]

# Per format in coverage_format._FORMATS, the field locators that give branch
# coverage and those that give statement coverage. Every locator names a Field
# row of that format above. A seventh reader adds its row here before landing.
CRITERIA = [
    FormatCriterion(
        "istanbul",
        branch=("*.branchMap", "*.b"),
        statement=("*.statementMap", "*.s"),
    ),
    FormatCriterion(
        "coveragepy",
        branch=(
            "files.*.functions.*.summary.num_branches",
            "files.*.functions.*.summary.covered_branches",
        ),
        statement=(
            "files.*.functions.*.summary.num_statements",
            "files.*.functions.*.summary.covered_lines",
        ),
    ),
    FormatCriterion(
        "lcov",
        branch=("BRDA.1", "BRDA.4"),
        statement=("DA.1", "DA.2"),
    ),
    FormatCriterion(
        "cobertura",
        branch=("line@branch", "line@condition-coverage"),
        statement=("line@number", "line@hits"),
    ),
    FormatCriterion(
        "jacoco",
        branch=("line@mb", "line@cb"),
        statement=("line@mi", "line@ci"),
    ),
    FormatCriterion(
        "coverprofile",
        branch=(),
        statement=("block.range", "block.statements", "block.count"),
    ),
]


def lcov_locators(lines: list[str]) -> list[str]:
    """Each field `lines` holds, in the order the lines first hold it: TAG for a
    record some row reads whole (SF, FN, FNDA), and TAG.n for each comma field
    of a record whose fields rows read. A DA or BRDA record is a member, as a
    map's member is in JSON: dropping one is another artifact."""
    locators = {row.locator for row in FIELDS if row.format == "lcov"}
    whole = {locator for locator in locators if "." not in locator}
    fielded = {locator.partition(".")[0] for locator in locators if "." in locator}
    found: dict[str, None] = {}
    for line in lines:
        tag, _, payload = line.partition(":")
        fields = range(1, payload.count(",") + 2) if tag in fielded else ()
        found.update(dict.fromkeys([tag] if tag in whole else []))
        found.update(dict.fromkeys(f"{tag}.{n}" for n in fields))
    return list(found)


# --- the minimal artifacts ---------------------------------------------------------

def _istanbul() -> dict:
    """One function on lines 1-6: an if on line 2 (loc only) with one arm taken, a
    branch on line 3 (line only) with one arm taken, a branch on line 4 (line and
    loc) with one arm taken, statements on lines 2, 3 and 5, the last never run.
    Two more statements ran outside the function: one on line 1 between the
    signature and the body, one on line 6 past the closing brace."""
    return {FILE_KEYS["istanbul"]: {
        "path": FILE_KEYS["istanbul"],
        "fnMap": {"0": {"name": "f", "decl": {"start": {"line": 1, "column": 0}},
                        "loc": {"start": {"line": 1, "column": 12},
                                "end": {"line": 6, "column": 1}}}},
        "f": {"0": 1},
        "branchMap": {"0": {"loc": {"start": {"line": 2, "column": 2}},
                            "locations": [{"start": {"line": 2}}, {"start": {"line": 4}}]},
                      "1": {"line": 3},
                      "2": {"line": 4, "loc": {"start": {"line": 4, "column": 2}}}},
        "b": {"0": [1, 0], "1": [0, 1], "2": [1, 0]},
        "statementMap": {"0": {"start": {"line": 2, "column": 2}},
                         "1": {"start": {"line": 3, "column": 2}},
                         "2": {"start": {"line": 5, "column": 2}},
                         "3": {"start": {"line": 1, "column": 4}},
                         "4": {"start": {"line": 6, "column": 3}}},
        "s": {"0": 1, "1": 1, "2": 0, "3": 1, "4": 1}}}


def _coveragepy() -> dict:
    """One function on lines 1-5 with 2 of 3 statements and 1 of 2 branches run,
    and the module's own bucket, which no row reads."""
    fn = {"start_line": 1, "executed_lines": [2, 3], "missing_lines": [5], "excluded_lines": [],
          "executed_branches": [[2, 3]], "missing_branches": [[2, 5]],
          "summary": {"num_statements": 3, "covered_lines": 2, "num_branches": 2,
                      "covered_branches": 1, "excluded_lines": 0}}
    module = {"start_line": 1, "executed_lines": [1], "missing_lines": [],
              "summary": {"num_statements": 1, "covered_lines": 1}}
    return {"meta": {"version": "7.13.2", "branch_coverage": True},
            "files": {FILE_KEYS["coveragepy"]: {"executed_lines": [1, 2, 3], "missing_lines": [5],
                                                "functions": {"f": fn, "": module}}},
            "totals": {"covered_lines": 3}}


def _key(node: object, segment: str):
    """The key or index `segment` names in `node`: `*` is the first member."""
    if isinstance(node, list):
        return 0 if segment == "*" else int(segment)
    if segment == "*":
        return next(iter(node))
    return segment


def _parent(doc: object, locator: str):
    """(the object holding the field, the field's key in it)."""
    *path, last = locator.split(".")
    node = doc
    for segment in path:
        node = node[_key(node, segment)]
    return node, _key(node, last)


def _json_artifact(make):
    def build(drop: str | None = None, retype: tuple[str, object] | None = None) -> bytes:
        doc = make()
        if drop is not None:
            node, key = _parent(doc, drop)
            del node[key]
        if retype is not None:
            node, key = _parent(doc, retype[0])
            node[key] = copy.deepcopy(retype[1])
        return json.dumps(doc).encode("utf-8")
    return build


def _lcov() -> list[str]:
    """One record: a function on lines 1-6, DA lines 1-3 hit (the first with a
    checksum) and line 5 missed, and two arms on line 2, one taken."""
    return [f"SF:{FILE_KEYS['lcov']}", "FN:1,6,f", "FNDA:1,f", "DA:1,1,abc", "DA:2,1",
            "DA:3,1", "DA:5,0", "BRDA:2,0,0,1", "BRDA:2,0,1,0", "end_of_record"]


def _lcov_at(lines: list[str], locator: str) -> tuple[int, str, int]:
    """(index of the first record with the locator's tag, the tag, its field
    number, 0 for the whole payload)."""
    tag, _, field = locator.partition(".")
    index = next(i for i, line in enumerate(lines) if line.startswith(tag + ":"))
    return index, tag, int(field or 0)


def lcov_edit(lines: list[str], locator: str, value: str | None) -> None:
    """Drop (value None) or set the field at `locator`. A dropped field takes
    every field after it too, so `DA.2` leaves `DA:1`."""
    index, tag, field = _lcov_at(lines, locator)
    if field == 0:
        if value is None:
            del lines[index]
        else:
            lines[index] = f"{tag}:{value}"
        return
    fields = lines[index][len(tag) + 1:].split(",")
    fields = fields[:field - 1] if value is None else [
        *fields[:field - 1], value, *fields[field:]]
    lines[index] = f"{tag}:{','.join(fields)}"


def _lcov_artifact(drop: str | None = None, retype: tuple[str, object] | None = None) -> bytes:
    lines = _lcov()
    if drop is not None:
        lcov_edit(lines, drop, None)
    if retype is not None:
        lcov_edit(lines, retype[0], str(retype[1]))
    return ("\n".join(lines) + "\n").encode("utf-8")


def _cobertura() -> str:
    """One class: lines 1-3 hit and line 5 missed, line 1 marked no branch and
    line 2 a branch line with one of its two conditions taken, under `.`."""
    return ('<?xml version="1.0" ?>\n<coverage><sources><source>.</source></sources>'
            '<packages><package name="src"><classes>'
            f'<class name="a" filename="{FILE_KEYS["cobertura"]}"><methods/><lines>'
            '<line number="1" hits="1" branch="false"/>'
            '<line number="2" hits="1" branch="true" condition-coverage="50% (1/2)"/>'
            '<line number="3" hits="1"/><line number="5" hits="0"/>'
            "</lines></class></classes></package></packages></coverage>\n")


def _jacoco() -> str:
    """One sourcefile in package `src`: lines 1-3 hit and line 5 missed, line 2
    a branch line with one of its two branches covered."""
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><!DOCTYPE report PUBLIC '
            '"-//JACOCO//DTD Report 1.1//EN" "report.dtd"><report name="test">'
            '<package name="src"><sourcefile name="a.java">'
            '<line nr="1" mi="0" ci="2" mb="0" cb="0"/><line nr="2" mi="0" ci="3" mb="1" cb="1"/>'
            '<line nr="3" mi="0" ci="1" mb="0" cb="0"/><line nr="5" mi="2" ci="0" mb="0" cb="0"/>'
            "</sourcefile></package></report>\n")


def _xml_at(text: str, locator: str):
    """The match of the field at `locator`: its group 1 is the whole field (an
    attribute with its leading space, or an element), or None."""
    tag, _, attribute = locator.partition("@")
    if attribute:
        return re.search(rf'<{tag}\b[^>]*?( {attribute}="[^"]*")', text)
    return re.search(f"(<{tag}>[^<]*</{tag}>)", text)


def xml_locators(format: str, text: str) -> list[str]:
    """Each of the format's row locators the report holds."""
    return [row.locator for row in FIELDS
            if row.format == format and _xml_at(text, row.locator)]


def xml_edit(text: str, locator: str, value: str | None) -> str:
    """Drop (value None) or set the field at `locator`."""
    found = _xml_at(text, locator)
    tag, _, attribute = locator.partition("@")
    if value is None:
        new = ""
    else:
        new = f' {attribute}="{value}"' if attribute else f"<{tag}>{value}</{tag}>"
    return text[:found.start(1)] + new + text[found.end(1):]


def _xml_artifact(make):
    def build(drop: str | None = None, retype: tuple[str, object] | None = None) -> bytes:
        text = make()
        if drop is not None:
            text = xml_edit(text, drop, None)
        if retype is not None:
            text = xml_edit(text, retype[0], str(retype[1]))
        return text.encode("utf-8")
    return build


def _coverprofile() -> list[str]:
    """A set-mode profile of one file: a block over lines 1-3 that ran and a
    block on line 5 that did not."""
    written = f"{GO_MODULE}/{FILE_KEYS['coverprofile']}"
    return ["mode: set", f"{written}:1.10,3.2 3 1", f"{written}:5.1,5.9 1 0"]


_GO_BLOCK = re.compile(r"(?P<file>.*):(?P<range>[^ ]*) (?P<statements>[^ ]*) (?P<count>.*)")


def coverprofile_locators(lines: list[str]) -> list[str]:
    """Each row locator `lines` holds: the mode line, and each field of the
    first block line. A later block is a member, as an lcov DA record is."""
    blocks = [line for line in lines[1:] if not line.startswith("mode:")]
    found = ["mode"] if lines and lines[0].startswith("mode:") else []
    return found + [f"block.{field}" for field in ("file", "range", "statements", "count")
                    if blocks and _GO_BLOCK.fullmatch(blocks[0])]


def coverprofile_edit(lines: list[str], locator: str, value: str | None) -> None:
    """Drop (value None) or set the field at `locator`. The mode dropped takes
    its line; a block's range dropped takes the `:` before it, and a count
    dropped takes the space before it."""
    if locator == "mode":
        if value is None:
            del lines[0]
        else:
            lines[0] = f"mode: {value}"
        return
    index = next(i for i, line in enumerate(lines) if i and not line.startswith("mode:"))
    parts = _GO_BLOCK.fullmatch(lines[index]).groupdict()
    parts[locator.partition(".")[2]] = value
    file, span = parts["file"] or "", parts["range"]
    position = file if span is None else f"{file}:{span}"
    lines[index] = " ".join(part for part in (position, parts["statements"], parts["count"])
                            if part is not None)


def _coverprofile_artifact(drop: str | None = None,
                           retype: tuple[str, object] | None = None) -> bytes:
    lines = _coverprofile()
    if drop is not None:
        coverprofile_edit(lines, drop, None)
    if retype is not None:
        coverprofile_edit(lines, retype[0], str(retype[1]))
    return ("\n".join(lines) + "\n").encode("utf-8")


_BUILDERS = {"istanbul": _json_artifact(_istanbul), "coveragepy": _json_artifact(_coveragepy),
             "lcov": _lcov_artifact, "cobertura": _xml_artifact(_cobertura),
             "jacoco": _xml_artifact(_jacoco), "coverprofile": _coverprofile_artifact}


def minimal_artifact(format: str, drop: str | None = None,
                     retype: tuple[str, object] | None = None) -> bytes:
    """The format's minimal valid artifact, with the field at `drop` left out or
    the field at retype[0] set to retype[1]."""
    return _BUILDERS[format](drop, retype)


# --- the fields a recorded artifact holds ------------------------------------------

def generic(format: str, locator: str) -> str:
    """The locator with every member id spelled `*`, the way field_paths spells it."""
    segments, parent = [], ""
    for segment in locator.split("."):
        segments.append("*" if parent in MAPS[format] else segment)
        parent = segments[-1]
    return ".".join(segments)


def field_paths(format: str, doc: object) -> dict[str, tuple]:
    """generic locator -> the concrete key path of its first occurrence in `doc`,
    for every field (a key of an object that is not a map), in document order.
    A path through the empty key, coverage.py's module bucket, is skipped: no row
    reads it."""
    found: dict[str, tuple] = {}
    _walk(format, doc, "", (), found)
    return found


def _walk(format: str, node: object, name: str, path: tuple, found: dict) -> None:
    """Record each field under `node`, whose own generic segment is `name`."""
    if isinstance(node, list):
        for index, item in enumerate(node):
            _walk(format, item, "*", path + ((index, "*"),), found)
        return
    if not isinstance(node, dict):
        return
    is_map = name in MAPS[format]
    for key, value in node.items():
        if key == "":
            continue
        here = path + ((key, "*" if is_map else key),)
        if not is_map:
            found.setdefault(".".join(label for _, label in here), tuple(k for k, _ in here))
        _walk(format, value, here[-1][1], here, found)
