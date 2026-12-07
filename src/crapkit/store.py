"""Append-only SQLite snapshot store.

Run metadata (commit, tool versions, lane provenance) lives on the run row;
scored rows are pure data keyed by run. Nothing here is ever updated in
place — a rebuild is a new run. Coverage columns are NULL on inventory-only
runs and populated on scored runs.

A function's identity — scope, path, long_name — lives once, in `identities`,
and every run's rows point at it by id. Storing the three strings on the row
rewrote a hundred thousand identities on every run; the flagship consumer's
store reached 246 MB that way. The reads join them back, so nothing above this
module can tell: read_rows and read_scored return the same values in the same
order, and identity ids never reach a sort key.

`runs prune` is the one exception to append-only, and it deletes whole runs
rather than editing any row: see prune_keep_set for what it may never take.
"""
from __future__ import annotations

from contextlib import contextmanager
from itertools import groupby
import json
from operator import itemgetter
import os
import sqlite3
import sys
import zlib
from pathlib import Path
from typing import Literal, NamedTuple
from urllib.parse import quote_from_bytes

from .keys import (claim_holds, claim_in_run, claim_key, expression_group, expression_language,
                   expression_reader_current, key_names, position,
                   refuse_ambiguous, split_ordinal)
from .dup import SHINGLE_FORMAT
from .score import AT_CEILING, COV_FLOORS, REASONS, crap_load, criterion_of
from .snapshot import InventoryRow
from .worklist import Marks
from .errors import CrapkitError, ToolError
from .invocation import _self

# {table} so the migration can build the same shape under a temp name and swap
# it in last: the live table is never dropped until its replacement is filled.
#
# flag and remedy are INTEGER codes into `flags` and `remedies`. The two columns
# held 14.7 MB of repeated short strings on the flagship consumer's store; the
# codes never leave this module, so every read still hands back "measured" and
# "add-tests".
_FUNCTIONS_DDL = """CREATE TABLE IF NOT EXISTS {table} (
    run_id INTEGER NOT NULL REFERENCES runs(id),
    identity_id INTEGER NOT NULL REFERENCES identities(id),
    start INTEGER NOT NULL, end INTEGER NOT NULL,
    ccn_std INTEGER NOT NULL, ccn_mod INTEGER NOT NULL, ccn INTEGER NOT NULL,
    nloc INTEGER NOT NULL, params INTEGER NOT NULL, nesting INTEGER NOT NULL,
    cov REAL, flag INTEGER, crap REAL, remedy INTEGER,
    cognitive INTEGER NOT NULL DEFAULT 0,
    occurrence INTEGER NOT NULL DEFAULT 0,
    inline_body INTEGER NOT NULL DEFAULT 0,
    cov_reason INTEGER,
    cov_floor INTEGER
)"""

# The UNIQUE leads with the path, and that ordering IS the index the path-scoped
# reads seek: brief, explain and function_span all ask (path, long_name). A key
# led by scope answers none of them, which is why it needed a second index on
# (path, long_name) carried beside it.
_IDENTITY_KEY = ("path", "long_name", "scope")
_IDENTITIES_DDL = """CREATE TABLE IF NOT EXISTS {table} (
    id INTEGER PRIMARY KEY,
    scope TEXT NOT NULL, path TEXT NOT NULL, long_name TEXT NOT NULL,
    UNIQUE(path, long_name, scope)
)"""

_CODE_DDL = """CREATE TABLE IF NOT EXISTS {table} (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE
)"""

# crapkit's own verdict vocabulary, at FIXED codes: insertion order would let two
# stores that met the same names in a different order hold different integers,
# and a store is a file people copy between machines. A name from outside this
# list is still stored, at a code minted after these.
_FLAG_CODES = {"measured": 1, "untested": 2, "no-lane": 3, "cc-only": 4, "excluded": 5}
_CODE_SEEDS = {"flags": tuple(name for name, _ in sorted(_FLAG_CODES.items(), key=itemgetter(1))),
               "remedies": ("ok", "add-tests", "decompose", "split-lines"),
               "cov_reasons": REASONS,
               "cov_floors": COV_FLOORS}

# One run's shingle index, for brief's twins and for duplication: the marker
# row, every indexed function under its number, and each digest with the
# functions that hold it. A lone owner is an INTEGER and two or more are TEXT
# "3,17,42" in ascending order, the shape dup's inverted index has in memory:
# 84% of digests have one owner, and a TEXT cell is exactly a shingle two
# functions share. The marker commits in one transaction with the rest, so a
# reader that finds it finds the whole index.
_TWIN_TABLES = ("twin_runs", "twin_functions", "twin_postings")
_TWIN_DDL = """CREATE TABLE IF NOT EXISTS twin_runs (
    run_id INTEGER PRIMARY KEY REFERENCES runs(id),
    min_lines INTEGER NOT NULL,
    shingle_format TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS twin_functions (
    run_id INTEGER NOT NULL, fn INTEGER NOT NULL,
    identity_id INTEGER NOT NULL REFERENCES identities(id),
    start INTEGER NOT NULL, end INTEGER NOT NULL, nloc INTEGER NOT NULL,
    occurrence INTEGER NOT NULL, shingles INTEGER NOT NULL,
    PRIMARY KEY (run_id, fn)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS twin_postings (
    run_id INTEGER NOT NULL, digest INTEGER NOT NULL, owners NOT NULL,
    PRIMARY KEY (run_id, digest)
) WITHOUT ROWID;"""

# Side table for extender-registered record fields (record_fields.py): names and
# declared kinds live once in `field_names`, and per-row values key by run and
# function identity/position so readers need only stored kinds, never extender code.
_FIELDS_TABLES = ("field_names", "row_fields")
_FIELDS_DDL = """CREATE TABLE IF NOT EXISTS field_names (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS row_fields (
    run_id INTEGER NOT NULL REFERENCES runs(id),
    identity_id INTEGER NOT NULL REFERENCES identities(id),
    start INTEGER NOT NULL,
    occurrence INTEGER NOT NULL DEFAULT 0,
    field_id INTEGER NOT NULL REFERENCES field_names(id),
    value TEXT,
    PRIMARY KEY (run_id, identity_id, start, occurrence, field_id)
) WITHOUT ROWID;"""

_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    commit_sha TEXT NOT NULL,
    tool_versions TEXT NOT NULL,
    lanes BLOB NOT NULL DEFAULT '{{}}',
    kind TEXT NOT NULL DEFAULT 'coverage',
    verdict_ok INTEGER,
    findings INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    dirty INTEGER NOT NULL DEFAULT 0
);
{_IDENTITIES_DDL.format(table="identities")};
{_CODE_DDL.format(table="flags")};
{_CODE_DDL.format(table="remedies")};
{_CODE_DDL.format(table="cov_reasons")};
{_CODE_DDL.format(table="cov_floors")};
{_FUNCTIONS_DDL.format(table="functions")};
CREATE TABLE IF NOT EXISTS overrides (
    run_id INTEGER NOT NULL REFERENCES runs(id),
    path TEXT NOT NULL, long_name TEXT NOT NULL,
    crap REAL NOT NULL, reason TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);
CREATE TABLE IF NOT EXISTS attempts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    path TEXT NOT NULL, long_name TEXT NOT NULL,
    commit_sha TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    closed_at TEXT,
    handle TEXT,
    key_name TEXT,
    key_version INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS run_rollup (
    run_id INTEGER NOT NULL REFERENCES runs(id),
    ceiling_key TEXT NOT NULL,
    scope TEXT NOT NULL,
    functions INTEGER NOT NULL,
    over_target INTEGER NOT NULL,
    crap_load REAL NOT NULL,
    PRIMARY KEY (run_id, ceiling_key, scope)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS run_collisions (
    run_id INTEGER NOT NULL REFERENCES runs(id),
    identity_id INTEGER NOT NULL,
    legacy INTEGER NOT NULL,
    PRIMARY KEY (run_id, identity_id)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS run_sources (
    run_id INTEGER PRIMARY KEY REFERENCES runs(id),
    blobs BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS lane_refusals (
    artifact TEXT PRIMARY KEY,
    sha256 TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
) WITHOUT ROWID;
{_TWIN_DDL}
{_FIELDS_DDL}
"""

# Indexes run after the migration, never before it: on a store still in the
# old shape none of these columns exists yet.
#
# Two per-row indexes on functions, not three. A run-keyed seek and an
# identity-keyed seek are the only two shapes any read asks for; a third index
# keyed (run_id, identity_id) answered neither of them better and cost 10.8 MB
# and a fifth of the insert time on the flagship consumer's store.
#
# Statements, not a script: they run inside the setup's transaction, and
# executescript would commit it first.
_INDEXES = (
    "CREATE INDEX IF NOT EXISTS idx_functions_run ON functions(run_id)",
    "CREATE INDEX IF NOT EXISTS idx_functions_identity ON functions(identity_id, run_id)",
    "CREATE INDEX IF NOT EXISTS idx_attempts_open ON attempts(closed_at)",
    "CREATE INDEX IF NOT EXISTS idx_attempts_identity ON attempts(path, key_name)",
)

# Indexes an earlier shape carried that nothing reads now. idx_identities_path
# is what the reordered UNIQUE replaced; both are dropped on open.
_DEAD_INDEXES = ("idx_functions_run_path", "idx_identities_path")

_CURRENT_OBJECTS = frozenset(("runs", "identities", "flags", "remedies",
                              "cov_reasons", "cov_floors", "functions",
                              "overrides", "attempts", "run_rollup", "run_collisions", "lane_refusals",
                              "run_sources",
                              "idx_functions_run",
                              "idx_functions_identity", "idx_attempts_open", "idx_attempts_identity",
                              *_TWIN_TABLES, *_FIELDS_TABLES))
_ADDED_COLUMNS = {"functions": {"cov", "flag", "crap", "remedy", "cognitive", "identity_id", "occurrence",
                                "inline_body", "cov_reason", "cov_floor"},
                  "runs": {"lanes", "kind", "verdict_ok", "findings", "dirty"},
                  "attempts": {"handle", "key_name", "key_version"}}

_JOINED = "FROM functions f JOIN identities i ON i.id = f.identity_id"
# The runs agent readers may read. A held-out run scores a lane agents never
# see: every reader that lists runs or walks a function's history goes through
# this one rule, so no command can rank, compare or explain against one.
_AGENT_RUN = "kind != 'held_out'"

# Path-scoped reads, identities first. CROSS JOIN is SQLite's documented way to
# pin the outer table, and pinning it is the whole difference: a path names a
# handful of identities, a run names a hundred thousand rows, and with no
# table statistics the planner picks the run and scans it.
_BY_PATH = "FROM identities i CROSS JOIN functions f ON f.identity_id = i.id"
_ID_COLS = "i.scope, i.path, i.long_name"
_METRIC_COLS = "f.start, f.end, f.ccn_std, f.ccn_mod, f.ccn, f.nloc, f.params, f.nesting"
_INV_COLS = f"{_ID_COLS}, {_METRIC_COLS}, f.cognitive, f.occurrence, f.inline_body"
_ALL_COLS = (f"{_ID_COLS}, {_METRIC_COLS}, f.cov, f.flag, f.crap, f.remedy, f.cognitive, "
             "f.occurrence, f.inline_body, f.cov_reason, f.cov_floor")
_CRAP_COLS = f"{_ID_COLS}, f.crap, f.start, f.occurrence"
# what write_run binds per row: everything but the three identity strings
_WRITE_COLS = ("start, end, ccn_std, ccn_mod, ccn, nloc, params, nesting, "
               "cov, flag, crap, remedy, cognitive, occurrence, inline_body, "
               "cov_reason, cov_floor")
_N_COLS = _WRITE_COLS.count(",") + 3  # every _WRITE_COLS column plus run_id and identity_id
# the identity strings, never the ids: a row's place in an export may not depend
# on when its identity was first seen
_ROW_ORDER = "ORDER BY i.scope, i.path, f.start, f.occurrence, f.end, i.long_name"

def _selected(**substitutions: str) -> str:
    """_WRITE_COLS as a SELECT list off alias f, with named columns replaced.

    The migrations read the live table column for column; the two verdict
    columns arrive from their lookup tables instead.
    """
    return ", ".join(substitutions.get(col, f"f.{col}")
                     for col in _WRITE_COLS.replace(" ", "").split(","))


_CODED_COLS = _selected(flag="fl.id", remedy="rm.id")
_CODE_JOIN = "LEFT JOIN flags fl ON fl.name = f.flag LEFT JOIN remedies rm ON rm.name = f.remedy"

# Names this crapkit does not know still get a code rather than a NULL: the
# LEFT JOIN below would silently drop a verdict a newer scorer invented.
_HARVEST = tuple(
    f"INSERT OR IGNORE INTO {table} (name) SELECT DISTINCT {column} FROM functions "
    f"WHERE {column} IS NOT NULL AND typeof({column}) = 'text'"
    for table, column in (("flags", "flag"), ("remedies", "remedy")))

# The old-shape rewrite, in order, run as one transaction. The live table is
# read until the second-to-last statement and dropped only once its replacement
# is full, so an interrupt anywhere rolls back to a database the old code reads.
# It lands rows in the CURRENT shape, codes and all, so a pre-identity store
# needs one rewrite rather than two.
_IDENTITY_MIGRATION = (
    # a killed process leaves no temp table behind — SQLite rolls the whole
    # transaction back — but a retry must not trip over one either way
    "DROP TABLE IF EXISTS functions_mig",
    "DROP TABLE IF EXISTS identities",  # the empty one _SCHEMA just created
    _IDENTITIES_DDL.format(table="identities"),
    "INSERT INTO identities (scope, path, long_name) "
    "SELECT DISTINCT scope, path, long_name FROM functions ORDER BY scope, path, long_name",
    *_HARVEST,
    _FUNCTIONS_DDL.format(table="functions_mig"),
    f"INSERT INTO functions_mig (run_id, identity_id, {_WRITE_COLS}) "
    f"SELECT f.run_id, i.id, {_CODED_COLS} FROM functions f JOIN identities i "
    "ON i.scope = f.scope AND i.path = f.path AND i.long_name = f.long_name "
    f"{_CODE_JOIN}",
    "DROP TABLE functions",
    "ALTER TABLE functions_mig RENAME TO functions",
    "DELETE FROM run_collisions",  # its identity ids named the old table's rows
)

# Re-key the identity table. Nothing moves but the UNIQUE, so the ids on every
# functions row keep pointing at the same identity.
_REKEY_IDENTITIES = (
    "DROP TABLE IF EXISTS identities_mig",
    _IDENTITIES_DDL.format(table="identities_mig"),
    "INSERT INTO identities_mig (id, scope, path, long_name) "
    "SELECT id, scope, path, long_name FROM identities",
    "DROP TABLE identities",
    "ALTER TABLE identities_mig RENAME TO identities",
)

# Verdict strings to codes, same build-and-swap discipline.
_CODE_MIGRATION = (
    "DROP TABLE IF EXISTS functions_mig",
    *_HARVEST,
    _FUNCTIONS_DDL.format(table="functions_mig"),
    f"INSERT INTO functions_mig (run_id, identity_id, {_WRITE_COLS}) "
    f"SELECT f.run_id, f.identity_id, {_CODED_COLS} FROM functions f {_CODE_JOIN}",
    "DROP TABLE functions",
    "ALTER TABLE functions_mig RENAME TO functions",
)


class _Span(NamedTuple):
    """What `keys.key_names` reads off a row: where a function is and what it is
    called. `crap` is what `keys.select` ranks twins by, null on an inventory run."""
    scope: str
    path: str
    long_name: str
    start: int
    occurrence: int
    crap: float | None = None


class CrapRow(NamedTuple):
    """A scored function reduced to what a comparison between two runs needs.

    Start counts same-named twins before comparing runs. The remaining columns
    supply their names, scores and scope ceilings without whole scored rows.
    """
    scope: str
    path: str
    long_name: str
    crap: float
    start: int
    occurrence: int = 0


class FunctionPlace(NamedTuple):
    """Where one function sat in a run and how the run scored it: its span, its
    scope, and its flag (None for a run with no verdicts, such as inventory)."""
    start: int
    end: int
    scope: str
    flag: str | None


class _Codes(NamedTuple):
    """One lookup table, both ways: names on the way in, back out on the way out."""
    ids: dict
    names: dict


def _read_codes(conn, table: str) -> _Codes:
    rows = conn.execute(f"SELECT id, name FROM {table}").fetchall()
    return _Codes({name: code for code, name in rows}, dict(rows))


def _code(ids: dict, name):
    """The stored code for a verdict string. None stays None: an inventory row
    has no verdict, and a store written before coverage existed holds NULLs."""
    return None if name is None else ids[name]


def _name(names: dict, code):
    """The verdict string a stored code stands for."""
    return None if code is None else names[code]


def _no_names(_path: str) -> frozenset:
    """No run to spell claims against: each claim pairs by the name it saved."""
    return frozenset()


def _deflate(text: str) -> bytes:
    """A run's lane record, compressed. It is by far the largest thing on the run
    row — a failing lane records every failure by name — and JSON of that shape
    goes to a fifth of its bytes."""
    return zlib.compress(text.encode("utf-8"), 6)


def _inflate(stored) -> str:
    """The lane record back as JSON text. A row written before the column was
    deflated holds the text itself, so both storage classes read the same."""
    return zlib.decompress(stored).decode("utf-8") if isinstance(stored, bytes) else stored


# A scored row has 16 fields or more: the 15 metric and verdict columns and
# cognitive, then occurrence and inline_body when it carries them. An
# inventory row has 14 at most.
_SCORED_WIDTH = 16


def _verdict_names(rows: list) -> tuple[set, set, set, set]:
    """The flag, remedy, coverage reason and floor strings this batch stores.
    Inventory rows carry none of them, so they name nothing."""
    flags, remedies, reasons, floors = set(), set(), set(), set()
    for row in rows:
        if len(row) >= _SCORED_WIDTH:
            flags.add(row[12])
            remedies.add(row[14])
            reasons.add(getattr(row, "cov_reason", None))
            floors.add(getattr(row, "cov_floor", None))
    return flags - {None}, remedies - {None}, reasons - {None}, floors - {None}


def _writable(row, flags: dict, remedies: dict, reasons: dict, floors: dict):
    """A row's metric columns in _WRITE_COLS order, identity dropped, verdict coded.

    Scored rows already carry the four coverage columns; inventory rows carry
    cognitive after nesting, so the four unscored columns slot in before it. A
    row built before inline_body, cov_reason or cov_floor existed is stored unmarked.
    """
    occurrence, inline_body = position(row)[1], getattr(row, "inline_body", 0)
    if len(row) >= _SCORED_WIDTH:
        return (*row[3:12], _code(flags, row[12]), row[13], _code(remedies, row[14]), row[15],
                occurrence, inline_body,
                _code(reasons, getattr(row, "cov_reason", None)),
                _code(floors, getattr(row, "cov_floor", None)))
    return (*row[3:11], None, None, None, None, row[11], occurrence, inline_body, None, None)


def _own_ceilings(target: int, scope_targets: dict[str, int] | None) -> list[tuple[str, int]]:
    """The scopes whose ceiling is not the repo's, sorted.

    A scope that declares the repo target declares nothing: its branch and the
    ELSE say the same number. Dropping it is what lets a config with per-scope
    blocks but no per-scope targets compare against one bound parameter over a
    million rows of history.
    """
    return sorted((scope, ceiling) for scope, ceiling in (scope_targets or {}).items()
                  if ceiling != target)


class _Ceiling(NamedTuple):
    """The CRAP ceiling a row is compared against, as SQL."""
    expr: str
    params: list


def _ceiling_expr(target: int, scope_targets: dict[str, int] | None) -> _Ceiling:
    """The per-scope CRAP ceiling as a parameterized CASE, so an over-target count
    decided in SQL is decided exactly the way digest._over_count decides it."""
    own = _own_ceilings(target, scope_targets)
    params: list = []
    for scope, ceiling in own:
        params.extend((scope, ceiling))
    params.append(target)
    if not own:
        return _Ceiling("?", params)  # a CASE with no WHEN is not SQL
    return _Ceiling(f"CASE i.scope {' '.join('WHEN ? THEN ?' for _ in own)} ELSE ? END",
                    params)


def _ceiling_key(target: int, scope_targets: dict[str, int] | None) -> str:
    """The rollup cache key: the ceiling every stored number was decided against.

    _own_ceilings, not the raw dict. A scope whose target IS the repo target
    changes no answer, and keying on it would split the cache and pay for a
    second full scan of history for nothing. A run's rows never change after it
    is written, so within one ceiling a stored number goes stale only when the
    rule that decided it changes, and _ROLLUP_RULES names that rule.
    """
    return json.dumps([_ROLLUP_RULES, target, _own_ceilings(target, scope_targets)],
                      separators=(",", ":"), sort_keys=True)


# 2: a CRAP that is exactly its ceiling is not over it (score.over_ceiling).
# Keys without the number were decided by the plain `crap > ceiling`, which
# counted CRAP(18, 2/3) = 30.000000000000004 over a target of 30.
# 3: every load is score.crap_load of the stored scores, and the whole run's
# totals are the `scope = ''` row's. Rule 2 wrote SQL SUMs and a zero there.
_ROLLUP_RULES = 3


# The rollup, one row per (run, scope) plus the `scope = ''` row, which holds
# the whole run: run_scope_totals answers the first and run_totals the second,
# so one scan feeds both. The whole run is summed from its scores, never from
# the scopes' rounded loads, which add up to a different double. A run that
# scored nothing leaves only that row, at zero functions, so it reads as filled
# and every read leaves it out.
_ROLLUP_COLS = "run_id, ceiling_key, scope, functions, over_target, crap_load"
_ROLLUP_READ = ("SELECT run_id, scope, functions, over_target, crap_load FROM run_rollup "
                "WHERE ceiling_key = ? AND functions > 0 ORDER BY run_id, scope")
# The fill streams the scores out in run order and adds them up in Python:
# SQLite's SUM() adds in scan order before 3.43, so it cannot give crap_load.
_ROLLUP_SCAN = ("SELECT f.run_id, i.scope, f.crap, f.crap > ({ceiling}) * ? " + _JOINED
                + " WHERE f.crap IS NOT NULL AND f.run_id IN ({holes}) ORDER BY f.run_id")


# Same-line collision groups, one row per (run, identity), cached like the
# rollup: a run's rows never change once written, and regrouping all of them on
# every read was 4.17M rows and about 8 s on a 29-run store. The scan groups on
# the integer identity rather than its three strings. A group collides when two
# rows share a line with no recorded position, or its rows on one line carry
# different positions; `legacy` marks a line with an unpositioned twin, the kind
# no reader can place. identity_id 0 is the marker a scanned run leaves whether
# or not it held a collision.
_COLLISION_SCAN = (
    "SELECT c.identity_id, i.path, i.long_name, c.legacy FROM ("
    "SELECT identity_id, MAX(legacy) AS legacy FROM ("
    "SELECT f.identity_id, SUM(f.occurrence = 0) > 1 "
    "OR (MIN(f.occurrence) = 0 AND MAX(f.occurrence) > 0) AS legacy "
    "FROM functions f WHERE f.run_id = ? GROUP BY f.identity_id, f.start "
    "HAVING SUM(f.occurrence = 0) > 1 OR MIN(f.occurrence) <> MAX(f.occurrence)) "
    "GROUP BY identity_id) c JOIN identities i ON i.id = c.identity_id")
# Joined to runs: an older crapkit prunes a run without knowing this table, and
# a prune can land between a scan and its write, so a row can outlive its run.
_COLLISION_READ = ("SELECT i.path, i.long_name, c.run_id, c.legacy FROM run_collisions c "
                   "JOIN runs r ON r.id = c.run_id JOIN identities i ON i.id = c.identity_id "
                   "WHERE c.identity_id > 0")
_UNSCANNED = ("SELECT r.id FROM runs r WHERE NOT EXISTS (SELECT 1 FROM run_collisions c "
              "WHERE c.run_id = r.id AND c.identity_id = 0)")
# How many files a reader proves straight off the path index before the table
# is cheaper. One file's history costs 1 to 12 ms there on a 4.17M-row store; a
# run nothing has scanned costs about 60 ms, and a cold table 2.5 s.
_PINNED_PATHS = 64


def _one_run(run_id: int | None, column: str) -> tuple[str, tuple]:
    return ("", ()) if run_id is None else (f" AND {column} = ?", (run_id,))


def _whole_and_scopes(by_scope: dict[str, tuple]) -> tuple[tuple, dict[str, tuple]]:
    """One run's rollup split into the whole-run triple, which the '' row
    holds, and the per-scope triples."""
    scopes = dict(by_scope)
    return scopes.pop("", (0, 0, 0.0)), scopes


def _run_rollup(scores) -> dict[str, tuple]:
    """One run's (functions, over_target, crap_load) per scope and, under '',
    for the whole run, from its (run_id, scope, crap, over) rows. Scopes come
    back sorted, the order the cached read hands them back in."""
    craps: dict[str, list[float]] = {"": []}
    overs: dict[str, int] = {"": 0}
    for _run_id, scope, crap, over in scores:
        craps.setdefault(scope, []).append(crap)
        craps[""].append(crap)
        overs[scope] = overs.get(scope, 0) + over
        overs[""] += over
    return {scope: (len(values), overs[scope], crap_load(values))
            for scope, values in sorted(craps.items())}


def _by_run(rows) -> dict[int, dict[str, tuple]]:
    out: dict[int, dict[str, tuple]] = {}
    for run_id, scope, n, over, load in rows:
        out.setdefault(run_id, {})[scope] = (n, over, load)
    return out


def _scored_rows(cur, flags: dict, remedies: dict, reasons: dict, floors: dict) -> list:
    """A cursor over _ALL_COLS, streamed into ScoredRows with identities interned.

    Rows stream off the cursor rather than through a fetchall list, and the
    identity strings are interned process-wide, so a second read reuses the
    first one's strings. The verdict columns need no interning: every row of a
    run shares the one string its code names.
    """
    from .score import ScoredRow
    si = sys.intern
    return [ScoredRow(si(scope), si(path), si(name), a, b, c, d, e, f, g, h, cov,
                      _name(flags, flag), crap, _name(remedies, remedy), cog, occurrence, inline,
                      _name(reasons, reason), _name(floors, floor))
            for scope, path, name, a, b, c, d, e, f, g, h, cov, flag, crap, remedy, cog,
            occurrence, inline, reason, floor in cur]


def _scope_clause(scopes, *, keyword: str = "IN") -> tuple[str, list]:
    """A parameterized `AND i.scope IN (...)`, empty when no scope was named.

    Deduplicated and sorted so the same request always builds the same SQL text,
    which is what lets SQLite reuse the prepared statement across calls. NOT IN
    is the same cut the other way: what a scope-blind read must leave behind.
    """
    if not scopes:
        return "", []
    names = sorted(set(scopes))
    return f"AND i.scope {keyword} ({','.join('?' * len(names))})", names


def _identity_where(run_id, path, name) -> tuple[str, list]:
    fields = [(column, value) for column, value in
              (("f.run_id", run_id), ("i.path", path), ("i.long_name", name))
              if value is not None]
    return " AND ".join(f"{column} = ?" for column, _ in fields) or "1", [v for _, v in fields]


class _TwinRow(NamedTuple):
    """What a stored index keeps of a function: enough to name it, place it,
    tell it from the target, and pay it out as a twin or a pair."""
    scope: str
    path: str
    long_name: str
    start: int
    end: int
    nloc: int
    occurrence: int


# SQLite caps the parameters one statement binds (999 before 3.32), so a lookup
# of more values than this goes in pieces.
_LOOKUP_CHUNK = 500
# The page cache an index write runs with. At SQLite's default 2 MB the copy
# spills to the file before it commits, and a spill takes the exclusive lock: a
# reader was locked out for 8.8 s of a 9.4 s write of a 38 MB index on a large
# consumer repo's store. With the pages held until the commit it waited 0.13 s.
_TWIN_WRITE_CACHE_KIB = 131072
_TWIN_ROWS = ("SELECT t.fn, t.shingles, i.scope, i.path, i.long_name, t.start, t.end, t.nloc, "
              "t.occurrence FROM twin_functions t JOIN identities i ON i.id = t.identity_id "
              "WHERE t.run_id = ?")


def _owner_list(cell) -> list[int]:
    """A postings cell back as function numbers: an INTEGER, or TEXT "3,17,42"."""
    return [cell] if type(cell) is int else [int(fn) for fn in cell.split(",")]


def _owner_cell(owners) -> int | str:
    return owners if type(owners) is int else ",".join(map(str, owners))


_KIND_OF = {bool: "bool", int: "int", float: "float", str: "str"}
_SCALAR_DECODERS = {"int": int, "float": float, "str": str, "json": json.loads}


def _value_kind(val) -> str:
    kind = _KIND_OF.get(type(val))
    if kind is None:
        raise ValueError(f"unsupported record field value type: {type(val).__name__}")
    return kind


def _encode_field_value(val, kind: str = "") -> str | None:
    """Encode one typed field value into TEXT (or SQL NULL for None)."""
    if val is None:
        return None
    if kind == "json":
        return json.dumps(val)
    if type(val) is bool:
        return str(int(val))
    if type(val) is float:
        return repr(val)
    return str(val)


def _decode_field_value(kind: str, raw: str | None):
    """Decode one stored row_fields cell using its field_names.kind."""
    if raw is None or kind == "null":
        return None
    if kind == "bool":
        return raw == "1"
    return _SCALAR_DECODERS[kind](raw)


def _inferred_kinds(values) -> dict[str, str]:
    inferred: dict[str, str] = {}
    for per_row in values.values():
        for name, val in per_row.items():
            if val is None:
                inferred.setdefault(name, "null")
            else:
                kind = _value_kind(val)
                prev = inferred.get(name, "null")
                inferred[name] = kind if prev in ("null", kind) else "json"
    return inferred


def _field_kinds(values, kinds) -> dict[str, str]:
    found = _inferred_kinds(values)
    if kinds:
        for name, kind in kinds.items():
            declared = kind.__name__ if isinstance(kind, type) else kind
            prev = found.get(name, "null")
            found[name] = declared if prev in ("null", declared) else "json"
    return found


def _field_rows(run_id: int, values, identities: dict, field_specs: dict) -> list[tuple]:
    return [
        (run_id, identities[key], key[2], key[3], field_specs[name][0],
         _encode_field_value(val, field_specs[name][1]))
        for key, per_row in values.items() if key in identities
        for name, val in per_row.items()
    ]


class _StoredTwins:
    """One run's shingle index as the store holds it, read a query at a time.

    It answers the two questions dup's FunctionIndex answers, from SQLite
    rather than memory, so brief and duplication take either one.

    Storing a newer run's index drops this one, and a `brief --batch` can hold
    this reader for minutes while another session does that. So every answer
    is checked against the marker after its queries: the drop removes marker
    and rows in one transaction, so a marker still there means the queries saw
    the whole index. When it is gone, `build()` answers this question and every
    later one, and the batch keeps its twins.
    """

    def __init__(self, conn, run_id: int, min_lines: int, build) -> None:
        self._conn = conn
        self._run_id = run_id
        self.min_lines = min_lines
        self._build = build
        self._built = None

    def holders(self, digests) -> dict[int, tuple]:
        return self._answer(lambda: self._stored_holders(digests),
                            lambda index: index.holders(digests))

    def pair_inputs(self) -> tuple[list[tuple], list[list[int]]]:
        return self._answer(self._stored_pair_inputs, lambda index: index.pair_inputs())

    def _answer(self, stored, built):
        if self._built is None:
            answer = stored()
            if self._intact():
                return answer
            self._built = self._build()
        return built(self._built)

    def _intact(self) -> bool:
        return self._conn.execute(
            "SELECT 1 FROM twin_runs WHERE run_id = ? AND shingle_format = ?",
            (self._run_id, SHINGLE_FORMAT)).fetchone() is not None

    def _chunked(self, sql: str, values):
        values = list(values)
        for at in range(0, len(values), _LOOKUP_CHUNK):
            chunk = values[at:at + _LOOKUP_CHUNK]
            yield from self._conn.execute(sql.format(",".join("?" * len(chunk))),
                                          (self._run_id, *chunk))

    def _stored_holders(self, digests) -> dict[int, tuple]:
        shared: dict[int, int] = {}
        for (cell,) in self._chunked(
                "SELECT owners FROM twin_postings WHERE run_id = ? AND digest IN ({})", digests):
            for fn in _owner_list(cell):
                shared[fn] = shared.get(fn, 0) + 1
        return {fn: (_TwinRow(*rest), count, shared[fn])
                for fn, count, *rest in self._chunked(_TWIN_ROWS + " AND t.fn IN ({})", shared)}

    def _stored_pair_inputs(self) -> tuple[list[tuple], list[list[int]]]:
        # dense by function number: the writer numbers them 0..N-1
        functions = [(_TwinRow(*rest), count) for _, count, *rest in
                     self._conn.execute(_TWIN_ROWS + " ORDER BY t.fn", (self._run_id,))]
        return functions, [_owner_list(cell) for (cell,) in self._conn.execute(
            "SELECT owners FROM twin_postings WHERE run_id = ? AND typeof(owners) = 'text'",
            (self._run_id,))]


# How long a read-only open waits for another crapkit's write lock. A writer
# shuts readers out only while it commits, so a short wait reads past most
# commits, and a hook that reads the store never spends its budget on a lock.
# On Windows each of SQLite's lock retries sleeps in whole timer ticks, so a
# wait there costs several times its length: this one still ends within 1 s.
_READ_ONLY_WAIT = 0.1

_NEEDS_MIGRATION = "an older crapkit wrote it, and the next `crapkit coverage` upgrades it"


class StoreUnavailable(Exception):
    """`SnapshotStore.read_only` could not read the store at `path`.

    `reason` is "missing" (no file there), "needs-migration" (a shape only a
    read-write open sets up) or "unreadable" (locked past the wait, corrupt,
    or not a database). The message is one sentence that names the path, for
    the caller to print. It is no CrapkitError: it refuses no command, and
    each caller decides what a store it cannot read means for its answer.
    """

    def __init__(self, reason: Literal["missing", "needs-migration", "unreadable"],
                 path: Path, why: str):
        super().__init__(f"crapkit cannot read the store at {path}: {why}.")
        self.reason = reason


def _read_only_connection(path: Path) -> sqlite3.Connection:
    """A connection that can only read `path`; mode=ro never creates the file
    or a journal.

    The URI quotes every byte but `/` and `:`, so a space, `#`, `?`, `%` or a
    non-ASCII letter names the file it spells. Its authority stays empty, as
    SQLite requires: file:///tmp/..., file:///C:/... and file:////host/share/...
    (Path.as_uri writes a UNC share as an authority, which SQLite refuses).
    """
    if not path.exists():
        raise StoreUnavailable("missing", path, "no file is there")
    spelled = quote_from_bytes(os.fsencode(path.absolute().as_posix().removeprefix("/")), safe="/:")
    try:
        return sqlite3.connect(f"file:///{spelled}?mode=ro", uri=True, timeout=_READ_ONLY_WAIT)
    except sqlite3.Error as error:
        raise StoreUnavailable("unreadable", path, str(error)) from error


# SQLite's primary result codes for a store crapkit cannot write, and for one
# whose bytes hold no whole database: the state each names, and its fix. An
# extended code (CANTOPEN_ISDIR: a folder at the store's path) keeps its
# primary code in the low byte.
_READ_ONLY = "read only"
_FAULTS = {
    **dict.fromkeys((sqlite3.SQLITE_READONLY, sqlite3.SQLITE_PERM, sqlite3.SQLITE_CANTOPEN),
                    (_READ_ONLY, "make the store and its folder writable")),
    **dict.fromkeys((sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB),
                    ("damaged", "restore it from a backup, or move it aside so the next run starts a new one")),
}


class StoreFault(ToolError):
    """The store is read only or damaged: exit 5, kind `tool`, one line.

    `state`, `cause` (SQLite's own words) and `fix` are the line's parts, for a
    caller that adds its own clause. The message is the one argument, so the
    fault pickles: BaseException carries the parts in its __dict__.
    """
    state: str
    cause: str
    fix: str


def _store_error(path: Path, error: sqlite3.DatabaseError) -> Exception:
    """`error` as a StoreFault when its result code names a read-only or
    damaged store; otherwise `error` itself, to raise as SQLite raised it.
    The sqlite3 module's own misuse errors carry no code."""
    found = _FAULTS.get(getattr(error, "sqlite_errorcode", 0) & 0xFF)
    if found is None:
        return error
    state, fix = found
    fault = StoreFault(f"the store {path.as_posix()} is {state} ({error}): {fix}")
    fault.state, fault.cause, fault.fix = state, str(error), fix
    fault.__cause__ = error
    return fault


def _translating(method):
    """`method`, raising a store fault as its StoreFault. `self.store_path` names the store."""
    def call(self, *args, **kwargs):
        try:
            return method(self, *args, **kwargs)
        except sqlite3.DatabaseError as error:
            raise _store_error(self.store_path, error)
    return call


class _StoreCursor(sqlite3.Cursor):
    """Every statement and fetch on the store's connection, translated."""
    execute = _translating(sqlite3.Cursor.execute)
    executemany = _translating(sqlite3.Cursor.executemany)
    executescript = _translating(sqlite3.Cursor.executescript)
    fetchone = _translating(sqlite3.Cursor.fetchone)
    fetchmany = _translating(sqlite3.Cursor.fetchmany)
    fetchall = _translating(sqlite3.Cursor.fetchall)
    __next__ = _translating(sqlite3.Cursor.__next__)

    @property
    def store_path(self) -> Path:
        return self.connection.store_path


class _StoreConnection(sqlite3.Connection):
    """The connection SnapshotStore opens, so no store method guards its own SQL.

    Connection.execute builds a plain sqlite3.Cursor and never calls an
    overridden cursor(), so the three execute methods run on a _StoreCursor
    here; commit and a `with` block's exit translate too.
    """
    store_path: Path

    def cursor(self, factory=_StoreCursor):
        return super().cursor(factory)

    def execute(self, sql, parameters=(), /):
        return self.cursor().execute(sql, parameters)

    def executemany(self, sql, parameters, /):
        return self.cursor().executemany(sql, parameters)

    def executescript(self, script, /):
        return self.cursor().executescript(script)

    commit = _translating(sqlite3.Connection.commit)
    __exit__ = _translating(sqlite3.Connection.__exit__)


def _open(path: Path) -> _StoreConnection:
    try:
        conn = sqlite3.connect(str(path), factory=_StoreConnection)
    except sqlite3.DatabaseError as error:
        raise _store_error(path, error)
    conn.store_path = path
    return conn


@contextmanager
def _best_effort():
    """A cache write the command can lose: another process's write lock, or a
    read-only store, costs the next reader the cache and never this command
    its answer. A damaged store still stops the command."""
    try:
        yield
    except sqlite3.OperationalError:
        pass  # another process holds the write lock
    except StoreFault as fault:
        if fault.state != _READ_ONLY:
            raise


class SnapshotStore:
    def __init__(self, path: Path | str):
        self._attach(path, _open(Path(path)))
        try:
            if not self._current():
                self._prepare()
            self._load_codes()
        except BaseException:
            # Windows locks the file while a connection holds it, and a
            # long-lived process (the MCP server) would hold it until it exits.
            self._conn.close()
            raise

    @classmethod
    def read_only(cls, path: Path | str) -> SnapshotStore:
        """Open the store at `path` to read it, and for nothing else.

        It never creates, seeds or migrates a store, and gives up on another
        crapkit's write lock in under 1 s on every OS. Every read answers as on a
        read-write open; a write raises sqlite3.OperationalError. A store it
        cannot read as it stands raises StoreUnavailable, which says why.
        """
        store = cls.__new__(cls)  # __init__ would set the store up
        store._attach(path, _read_only_connection(Path(path)))
        try:
            store._load_as_stored()
        except StoreUnavailable:
            store.close()
            raise
        return store

    def _attach(self, path: Path | str, conn: sqlite3.Connection) -> None:
        self._path = Path(path)
        self._identities: dict[tuple[str, str, str], int] = {}
        self._conn = conn

    def _load_codes(self) -> None:
        self._codes = {table: _read_codes(self._conn, table) for table in _CODE_SEEDS}

    def _load_as_stored(self) -> None:
        """Load the codes of a store this crapkit reads as it stands, or say why it cannot."""
        try:
            if not self._current():
                raise StoreUnavailable("needs-migration", self._path, _NEEDS_MIGRATION)
            self._load_codes()
        except sqlite3.DatabaseError as error:
            raise StoreUnavailable("unreadable", self._path, str(error)) from error

    def close(self) -> None:
        """Release the database, so `contextlib.closing(store)` scopes one read."""
        self._conn.close()

    def _current(self) -> bool:
        """Detect actual schema and data, including writes by older crapkit.

        A current store owes no setup writes. Shape checks avoid a version stamp
        that an older writer could leave current while adding uncompressed rows.
        """
        objects = {r[0] for r in self._conn.execute("SELECT name FROM sqlite_master")}
        if not _CURRENT_OBJECTS <= objects or objects.intersection(_DEAD_INDEXES):
            return False
        return self._current_columns() and self._current_codes() and not self._text_lanes()

    def _current_columns(self) -> bool:
        have = all(columns <= self._existing_columns(table)
                   for table, columns in _ADDED_COLUMNS.items())
        return (have and self._identity_key() == _IDENTITY_KEY
                and self._declared_types("functions").get("flag") == "INTEGER")

    def _current_codes(self) -> bool:
        return all(set(enumerate(names, 1)) <= set(self._conn.execute(f"SELECT id, name FROM {table}"))
                   for table, names in _CODE_SEEDS.items())

    def _text_lanes(self) -> bool:
        return self._conn.execute(
            "SELECT 1 FROM runs WHERE typeof(lanes) = 'text' LIMIT 1").fetchone() is not None

    def _prepare(self) -> None:
        """Create or upgrade a store only when its measured shape requires it.

        All of it is one transaction, so it commits once, and an interrupt
        anywhere leaves the store as the previous code wrote it. Outside a
        transaction every CREATE commits on its own, and every commit waits on
        the disk: four syncs on Linux (the journal twice, the database, its
        directory). A new store cost 19 commits. On a windows-latest CI runner
        whose disk the other test workers were flooding, three `crapkit
        coverage` calls on new repos were stopped in here at the suite's 120 s
        hang bound, and in a Linux container with every sync held 1.5 s, every
        call was.

        The script opens the transaction itself, because executescript commits
        any open one before it starts, and IMMEDIATE takes the write lock before
        the first read. Every CREATE here is IF NOT EXISTS, so a deferred BEGIN
        on an existing store reads first, and SQLite fails a reader that then
        asks to write with "database is locked" at once. A write lock asked for
        first waits out another crapkit's write under the busy timeout.
        """
        with self._conn:
            self._conn.executescript(f"BEGIN IMMEDIATE;{_SCHEMA}")
            self._seed_codes()
            self._migrate()
            # after the migration, never before it: on a store still in the old
            # shape these index columns do not exist yet
            for statement in _INDEXES:
                self._conn.execute(statement)

    def _seed_codes(self) -> None:
        """The known verdict names, at their fixed codes. Before any migration:
        the rewrites resolve every stored string through these tables."""
        for table, names in _CODE_SEEDS.items():
            self._conn.executemany(
                f"INSERT OR IGNORE INTO {table} (id, name) VALUES (?, ?)",
                list(enumerate(names, 1)))

    def _migrate(self) -> None:
        # _SCHEMA and _INDEXES are migration paths in themselves: every statement
        # in them is IF NOT EXISTS and runs on every open, so a database written
        # before a table or an index existed grows it the next time it is opened.
        # What is left here is what CREATE cannot express — a column added to a
        # table that already exists, and the two rewrites.
        self._add_coverage_columns()
        self._add_cognitive_column()
        self._add_occurrence_column()
        self._add_inline_body_column()
        self._add_cov_reason_columns()
        self._add_run_provenance_columns()
        self._add_dirty_column()
        self._add_claim_handle_column()
        self._normalize_identities()
        self._restack()

    def size_bytes(self) -> int:
        """The file as the OS sees it: what a prune has to move to mean anything."""
        return self._path.stat().st_size if self._path.is_file() else 0

    def _declared_types(self, table: str) -> dict[str, str]:
        return {row[1]: row[2].upper() for row in self._conn.execute(f"PRAGMA table_info({table})")}

    def _existing_columns(self, table: str) -> set[str]:
        return set(self._declared_types(table))

    def _add_coverage_columns(self) -> None:
        have = self._existing_columns("functions")
        for col, decl in (("cov", "REAL"), ("flag", "INTEGER"),
                          ("crap", "REAL"), ("remedy", "INTEGER")):
            if col not in have:
                self._conn.execute(f"ALTER TABLE functions ADD COLUMN {col} {decl}")

    def _add_cognitive_column(self) -> None:
        if "cognitive" not in self._existing_columns("functions"):
            self._conn.execute(
                "ALTER TABLE functions ADD COLUMN cognitive INTEGER NOT NULL DEFAULT 0")

    def _add_occurrence_column(self) -> None:
        """Every row reads as unpositioned now, so no earlier collision scan holds."""
        if "occurrence" not in self._existing_columns("functions"):
            self._conn.execute(
                "ALTER TABLE functions ADD COLUMN occurrence INTEGER NOT NULL DEFAULT 0")
            self._conn.execute("DELETE FROM run_collisions")

    def _add_inline_body_column(self) -> None:
        """Rows written before it read unmarked, and the packet's one-line test still
        holds for them (score.shares_its_def_line)."""
        if "inline_body" not in self._existing_columns("functions"):
            self._conn.execute(
                "ALTER TABLE functions ADD COLUMN inline_body INTEGER NOT NULL DEFAULT 0")

    def _add_cov_reason_columns(self) -> None:
        """Rows written before 0.9.0 read None, never a guessed criterion or floor."""
        have = self._existing_columns("functions")
        for col in ("cov_reason", "cov_floor"):
            if col not in have:
                self._conn.execute(f"ALTER TABLE functions ADD COLUMN {col} INTEGER")

    def _add_run_provenance_columns(self) -> None:
        run_cols = self._existing_columns("runs")
        if "lanes" not in run_cols:
            self._conn.execute("ALTER TABLE runs ADD COLUMN lanes TEXT NOT NULL DEFAULT '{}'")
        if "kind" not in run_cols:
            self._conn.execute("ALTER TABLE runs ADD COLUMN kind TEXT NOT NULL DEFAULT 'coverage'")
            # rows that predate the column have unknown provenance; the DEFAULT
            # must not promote them to baseline-grade 'coverage'
            self._conn.execute("UPDATE runs SET kind = 'legacy'")
        if "verdict_ok" not in run_cols:
            self._conn.execute("ALTER TABLE runs ADD COLUMN verdict_ok INTEGER")
        if "findings" not in run_cols:
            self._conn.execute(
                "ALTER TABLE runs ADD COLUMN findings INTEGER NOT NULL DEFAULT 0")

    def _add_dirty_column(self) -> None:
        """Whether a run measured bytes its commit does not hold.

        Every run written before the column read the tree it was given and
        recorded none of this, so each reads clean: the flag only ever passes a
        run over, and passing over 0.8.1's runs would leave an upgraded store
        with no baseline. A crapkit older than the column names its columns on
        insert, so the runs it writes into this store read clean too.
        """
        if "dirty" not in self._existing_columns("runs"):
            self._conn.execute("ALTER TABLE runs ADD COLUMN dirty INTEGER NOT NULL DEFAULT 0")

    def _add_claim_handle_column(self) -> None:
        """The name a claim was taken under, beside the long_name it was taken on.

        An anonymous function's long_name is `(anonymous)` for every anonymous
        function in its file, so a release by long_name closes whichever claim
        sorts first. The handle is the ordinal that tells them apart, and it is
        stored rather than recomputed: the whole point is that it survives the
        line shifts the session's own edit makes.
        """
        if "handle" not in self._existing_columns("attempts"):
            self._conn.execute("ALTER TABLE attempts ADD COLUMN handle TEXT")
        if "key_name" not in self._existing_columns("attempts"):
            self._conn.execute("ALTER TABLE attempts ADD COLUMN key_name TEXT")
        if "key_version" not in self._existing_columns("attempts"):
            self._conn.execute("ALTER TABLE attempts ADD COLUMN key_version INTEGER NOT NULL DEFAULT 0")

    def _normalize_identities(self) -> None:
        """Move scope, path and long_name out of every functions row.

        The old shape is the one that still has a scope column. The rewrite runs
        inside _prepare's transaction and swaps the table in last, so an
        interrupt leaves the old table whole, rows and all, and the next open
        retries from there. Old databases migrate silently; `runs prune`
        reclaims the freed pages.
        """
        if "scope" not in self._existing_columns("functions"):
            return
        for statement in _IDENTITY_MIGRATION:
            self._conn.execute(statement)

    def _identity_key(self) -> tuple:
        """The columns of the identity UNIQUE, in key order."""
        unique = [row[1] for row in self._conn.execute("PRAGMA index_list(identities)") if row[2]]
        if not unique:
            return ()
        return tuple(row[2] for row in self._conn.execute(f'PRAGMA index_info("{unique[0]}")'))

    def _restack_steps(self) -> tuple:
        """The rewrites this store still owes, in the order they must run.

        Both are version-detected off the schema itself rather than a stamp: a
        store carries its own shape, and a stamp is one more thing to get wrong.
        """
        steps = tuple(f"DROP INDEX IF EXISTS {name}" for name in _DEAD_INDEXES)
        if self._identity_key() != _IDENTITY_KEY:
            steps += _REKEY_IDENTITIES
        if self._declared_types("functions").get("flag") == "TEXT":
            steps += _CODE_MIGRATION
        return steps

    def _deflate_lanes(self) -> None:
        """Compress the lane records still held as text. Never conditional on the
        rewrites: a store this code restacked can still be written by an older
        crapkit, and the next open should take those rows too."""
        rows = self._conn.execute(
            "SELECT id, lanes FROM runs WHERE typeof(lanes) = 'text'").fetchall()
        self._conn.executemany("UPDATE runs SET lanes = ? WHERE id = ?",
                               [(_deflate(text), rid) for rid, text in rows])

    def _restack(self) -> None:
        """Re-key the identities, code the verdicts, deflate the lane records.

        Together these took the flagship consumer's store from 131.4 to 92.3 MB
        with every timed read faster. They run inside _prepare's transaction,
        tables built under temp names and swapped in last, so a process killed
        anywhere in here leaves a database the previous code still reads and the
        next open retries.
        """
        for statement in self._restack_steps():
            self._conn.execute(statement)
        self._deflate_lanes()

    def _cache_identities(self) -> None:
        """Every identity in the store, keyed by triple.

        One scan, and the strings are interned, so the cache shares them with
        the rows a read of the same store already built.
        """
        si = sys.intern
        self._identities = {
            (si(scope), si(path), si(name)): rid
            for rid, scope, path, name in self._conn.execute(
                "SELECT id, scope, path, long_name FROM identities")}

    def _identity_ids(self, rows: list) -> dict[tuple[str, str, str], int]:
        """(scope, path, long_name) -> identities.id, covering every row.

        One pass over the rows and at most two over the identity table, never a
        lookup per row: a rebuild rewrites the same hundred thousand identities
        every run. The reload after the insert is what makes INSERT OR IGNORE
        safe — a triple a concurrent writer got in first is read back rather
        than left unresolved.
        """
        if not self._identities:
            self._cache_identities()
        fresh = sorted({row[:3] for row in rows} - self._identities.keys())
        if fresh:
            self._conn.executemany(
                "INSERT OR IGNORE INTO identities (scope, path, long_name) VALUES (?, ?, ?)",
                fresh)
            self._cache_identities()
        return self._identities

    def _code_ids(self, table: str, names: set) -> dict:
        """name -> code, covering every name this batch will store.

        The seeded vocabulary answers every name a crapkit run produces, so this
        inserts nothing in practice. A name from somewhere else is minted a code
        rather than dropped, and the reload after the insert is what makes
        INSERT OR IGNORE safe against a concurrent writer.
        """
        fresh = sorted(names - self._codes[table].ids.keys())
        if fresh:
            self._conn.executemany(f"INSERT OR IGNORE INTO {table} (name) VALUES (?)",
                                   [(name,) for name in fresh])
            self._codes[table] = _read_codes(self._conn, table)
        return self._codes[table].ids

    def write_run(self, *, commit: str, tool_versions: dict, rows: list,
                  lanes: dict | None = None, kind: str = "coverage",
                  sources: dict[str, str] | None = None, dirty: bool = False) -> int:
        """One run and its rows in one transaction. `sources` is the run's
        content record, the git blob id of every scored file as the run read
        it; None records none, which `run_sources` answers for every run a
        crapkit older than 0.8.1 wrote. `dirty` says that record holds a file
        in other bytes than `commit` does: `commit` stays HEAD's sha, the one
        git reads, and the flag keeps the run from passing for HEAD's
        measurement (`pick_baseline`)."""
        flag_names, remedy_names, reason_names, floor_names = _verdict_names(rows)
        with self._conn:
            cur = self._conn.execute(
                "INSERT INTO runs (commit_sha, tool_versions, lanes, kind, dirty) "
                "VALUES (?, ?, ?, ?, ?)",
                (commit, json.dumps(tool_versions, sort_keys=True),
                 _deflate(json.dumps(lanes or {}, sort_keys=True)), kind, int(dirty)),
            )
            run_id = cur.lastrowid
            self._write_sources(run_id, sources)
            ids = self._identity_ids(rows)
            flags = self._code_ids("flags", flag_names)
            remedies = self._code_ids("remedies", remedy_names)
            reasons = self._code_ids("cov_reasons", reason_names)
            floors = self._code_ids("cov_floors", floor_names)
            # a generator, not two lists: executemany consumes any iterator, and
            # materializing the padded copy doubled the rows in memory alongside
            # the caller's own list for the length of the insert
            self._conn.executemany(
                f"INSERT INTO functions (run_id, identity_id, {_WRITE_COLS}) "
                f"VALUES ({','.join('?' * _N_COLS)})",
                ((run_id, ids[row[:3]], *_writable(row, flags, remedies, reasons, floors))
                 for row in rows),
            )
        return run_id

    def _write_sources(self, run_id: int, sources: dict[str, str] | None) -> None:
        if sources is not None:
            self._conn.execute("INSERT INTO run_sources (run_id, blobs) VALUES (?, ?)",
                               (run_id, _deflate(json.dumps(sources, sort_keys=True))))

    def _insert_new_fields(self, kinds: dict[str, str], existing: dict[str, str]) -> None:
        fresh = [(name, kind) for name, kind in sorted(kinds.items()) if name not in existing]
        if fresh:
            self._conn.executemany(
                "INSERT OR IGNORE INTO field_names (name, kind) VALUES (?, ?)", fresh)

    def _upgrade_null_fields(self, kinds: dict[str, str], existing: dict[str, str]) -> None:
        upgrades = [(kind, name) for name, kind in sorted(kinds.items())
                    if existing.get(name) == "null" and kind != "null"]
        if upgrades:
            self._conn.executemany(
                "UPDATE field_names SET kind = ? WHERE name = ? AND kind = 'null'", upgrades)

    def _promote_field_to_json(self, field_id: int, prev_kind: str) -> None:
        """Re-encode prior rows of a field as JSON so cross-run kind changes never corrupt or crash."""
        rows = [
            (json.dumps(_decode_field_value(prev_kind, raw)), run_id, ident_id, start, occ, field_id)
            for run_id, ident_id, start, occ, raw in self._conn.execute(
                "SELECT run_id, identity_id, start, occurrence, value FROM row_fields "
                "WHERE field_id = ? AND value IS NOT NULL",
                (field_id,))
        ]
        if rows:
            self._conn.executemany(
                "UPDATE row_fields SET value = ? "
                "WHERE run_id = ? AND identity_id = ? AND start = ? AND occurrence = ? AND field_id = ?",
                rows)
        self._conn.execute("UPDATE field_names SET kind = 'json' WHERE id = ?", (field_id,))

    def _promote_changed_fields(self, kinds: dict[str, str],
                                existing: dict[str, tuple[int, str]]) -> None:
        for name, kind in sorted(kinds.items()):
            entry = existing.get(name)
            if entry is None or kind == "null":
                continue
            field_id, prev = entry
            if prev not in ("null", "json", kind):
                self._promote_field_to_json(field_id, prev)

    def _field_ids(self, kinds: dict[str, str]) -> dict[str, tuple[int, str]]:
        """Register each field name with its kind, upgrading 'null' and promoting kind changes."""
        existing = {name: (fid, kind) for name, fid, kind in
                    self._conn.execute("SELECT name, id, kind FROM field_names")}
        existing_kinds = {name: kind for name, (_, kind) in existing.items()}
        self._insert_new_fields(kinds, existing_kinds)
        self._upgrade_null_fields(kinds, existing_kinds)
        self._promote_changed_fields(kinds, existing)
        return {name: (fid, kind) for name, fid, kind in
                self._conn.execute("SELECT name, id, kind FROM field_names")}

    def _run_row_identities(self, run_id: int) -> dict[tuple[str, str, int, int], int]:
        """Map each row's lookup key in `run_id` to its identities.id."""
        cur = self._conn.execute(
            "SELECT i.path, i.long_name, f.start, f.occurrence, f.identity_id "
            f"{_JOINED} WHERE f.run_id = ?", (run_id,))
        return {(path, name, start, occ): ident_id for path, name, start, occ, ident_id in cur}

    def write_fields(self, run_id: int, values, kinds=None) -> None:
        """Store per-row extender field values beside `run_id` in one transaction."""
        if not values:
            return
        resolved_kinds = _field_kinds(values, kinds)
        if not resolved_kinds:
            return
        with self._conn:
            field_ids = self._field_ids(resolved_kinds)
            identities = self._run_row_identities(run_id)
            self._conn.executemany(
                "INSERT OR REPLACE INTO row_fields "
                "(run_id, identity_id, start, occurrence, field_id, value) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                _field_rows(run_id, values, identities, field_ids))

    def read_fields(self, run_id: int) -> dict[tuple[str, str, int, int], dict[str, object]]:
        """Stored extender fields for `run_id`, keyed by keys.lookup(row) and decoded by kind."""
        cur = self._conn.execute(
            "SELECT i.path, i.long_name, rf.start, rf.occurrence, fn.name, fn.kind, rf.value "
            "FROM row_fields rf "
            "JOIN identities i ON i.id = rf.identity_id "
            "JOIN field_names fn ON fn.id = rf.field_id "
            "WHERE rf.run_id = ? "
            "ORDER BY i.scope, i.path, rf.start, rf.occurrence, i.long_name, fn.name",
            (run_id,))
        out: dict[tuple[str, str, int, int], dict[str, object]] = {}
        for path, name, start, occ, field_name, kind, raw in cur:
            out.setdefault((path, name, start, occ), {})[field_name] = _decode_field_value(kind, raw)
        return out

    def run_sources(self, run_id: int) -> dict[str, str] | None:
        """path -> the git blob id each scored file held when the run read it,
        or None when the run recorded none."""
        row = self._conn.execute("SELECT blobs FROM run_sources WHERE run_id = ?",
                                 (run_id,)).fetchone()
        return None if row is None else json.loads(_inflate(row[0]))

    def read_rows(self, run_id: int, *, min_ccn: int = 0,
                  scopes: list[str] | None = None) -> list[InventoryRow]:
        """Inventory rows for one run, in export order.

        min_ccn is the caller's admission floor pushed into the scan: a row a
        worklist could never admit costs nothing to leave in SQLite. scopes is
        the same idea for a scope-shaped cut, decided on the joined identity.

        Rows stream off the cursor rather than through a fetchall list, and the
        identity strings are interned. A run holds thousands of distinct paths
        repeated across a hundred thousand rows, and interning is process-wide,
        so a second run read in the same process reuses the first one's strings.
        """
        clause, names = _scope_clause(scopes)
        cur = self._conn.execute(
            f"SELECT {_INV_COLS} {_JOINED} WHERE f.run_id = ? AND f.ccn >= ? "
            f"{clause} {_ROW_ORDER}",
            (run_id, min_ccn, *names),
        )
        si = sys.intern
        return [InventoryRow(si(scope), si(path), si(name), a, b, c, d, e, f, g, h, cog, occurrence, inline)
                for scope, path, name, a, b, c, d, e, f, g, h, cog, occurrence, inline in cur]

    def read_scored(self, run_id: int, *, min_ccn: int = 0,
                    scopes: list[str] | None = None) -> list:
        """Scored rows for one run, same streaming and interning as read_rows.

        This is where interning pays: a digest holds two runs at once, and the
        second one costs almost nothing for paths the first already interned.
        """
        clause, names = _scope_clause(scopes)
        return self._scored(self._conn.execute(
            f"SELECT {_ALL_COLS} {_JOINED} WHERE f.run_id = ? AND f.crap IS NOT NULL "
            f"AND f.ccn >= ? {clause} {_ROW_ORDER}",
            (run_id, min_ccn, *names),
        ))

    def _scored(self, cur) -> list:
        return _scored_rows(cur, self._codes["flags"].names, self._codes["remedies"].names,
                            self._codes["cov_reasons"].names, self._codes["cov_floors"].names)

    def read_crap(self, run_id: int) -> list[CrapRow]:
        """One run's names, scores, scopes and starts for ordinal matching.

        Digest holds two runs at once. These five fields retain exact identity
        without building the other eleven fields of every scored row.
        """
        cur = self._conn.execute(
            f"SELECT {_CRAP_COLS} {_JOINED} WHERE f.run_id = ? AND f.crap IS NOT NULL "
            f"{_ROW_ORDER}", (run_id,))
        si = sys.intern
        return [CrapRow(si(scope), si(path), si(name), crap, start, occurrence)
                for scope, path, name, crap, start, occurrence in cur]

    def read_scored_file(self, run_id: int, path: str) -> list:
        """One file's scored rows: the path seeks identities, the ids seek the run.

        A brief asks about a single function; reading the whole run to find it
        materializes every other row of a hundred-thousand-function repo.
        """
        return self._scored(self._conn.execute(
            f"SELECT {_ALL_COLS} {_BY_PATH} WHERE i.path = ? AND f.run_id = ? "
            f"AND f.crap IS NOT NULL {_ROW_ORDER}",
            (path, run_id),
        ))

    def read_positions(self, run_id: int, path: str) -> list[_Span]:
        """One file's complete positions, including rows ranking filters omit,
        each with the CRAP a bare twin name is resolved by."""
        cur = self._conn.execute(
            f"SELECT i.scope, i.path, i.long_name, f.start, f.occurrence, f.crap {_BY_PATH} "
            "WHERE i.path = ? AND f.run_id = ? ORDER BY f.start, f.occurrence, i.long_name",
            (path, run_id))
        return [_Span(*row) for row in cur]

    def read_marks(self, run_id: int, *, min_ccn: int = 0,
                   scopes: list[str] | None = None) -> Marks:
        """Verdict and score by full function location, from one narrow read.

        Duplicate scopes use the highest score for their shared span. Twins
        keep separate verdicts so a finished sibling stays finished.
        """
        self._require_identity(run_id=run_id)
        clause, names = _scope_clause(scopes)
        cur = self._conn.execute(
            f"SELECT i.path, i.long_name, f.start, f.occurrence, f.flag, f.remedy, "
            f"f.crap, f.cov, f.cov_reason {_JOINED} "
            f"WHERE f.run_id = ? AND f.remedy IS NOT NULL AND f.ccn >= ? {clause} "
            "ORDER BY f.crap",
            (run_id, min_ccn, *names))
        flags, remedies = self._codes["flags"].names, self._codes["remedies"].names
        reasons = self._codes["cov_reasons"].names
        verdicts, scores = {}, {}
        for path, name, start, occurrence, flag, remedy, crap, cov, reason in cur:
            verdicts[(path, name, start, occurrence)] = (_name(flags, flag), _name(remedies, remedy))
            scores[(path, name, start, occurrence)] = (crap, cov, criterion_of(_name(reasons, reason)))
        return Marks(verdicts, scores)

    def twin_key_names(self, run_id: int) -> dict[tuple[str, str, int, int], str]:
        """The ratchet key name of every function that shares its long_name
        with another in its file, by (path, long_name, start, occurrence).

        Every other function's key IS its long_name, so the map holds only the
        rows whose key carries an ordinal: a handful, on a run of a hundred
        thousand rows. The worklist reads rows cut at a floor and a scope, and
        an ordinal counted over that cut would hand twin #2 the bare key, and
        with it twin #1's mark; the count runs over the whole run here, the
        way `brief` counts it over the whole file.
        """
        self._require_identity(run_id=run_id)
        cur = self._conn.execute(
            f"SELECT i.scope, i.path, i.long_name, f.start, f.occurrence {_JOINED} WHERE f.run_id = ? "
            "AND (i.path, i.long_name) IN ("
            "SELECT t.path, t.long_name FROM functions g JOIN identities t ON t.id = g.identity_id "
            "WHERE g.run_id = ? GROUP BY t.path, t.long_name "
            "HAVING COUNT(DISTINCT g.start) > 1 OR COUNT(DISTINCT g.occurrence) > 1)",
            (run_id, run_id))
        return key_names([_Span(*row) for row in cur])

    def historical_collision_groups(self, paths=None) -> set[tuple[str, str]]:
        """Raw-name groups that contained same-line twins in any stored run.

        `paths` narrows the answer to the files a reader proves. A mark is only
        ever compared with a row of its own file, so a group in a file the
        reader does not read cannot mis-key anything it answers.
        """
        if paths is None:
            return {(path, name) for path, name, _run, _legacy in self._collisions()}
        return self._collisions_in(paths)

    def _collisions_in(self, paths) -> set[tuple[str, str]]:
        """A few files straight off the path index; more off the per-run table."""
        if len(paths) > _PINNED_PATHS:
            return {group for group in self.historical_collision_groups() if group[0] in paths}
        return self._pinned_collisions(paths)

    def _pinned_collisions(self, paths) -> set[tuple[str, str]]:
        return {group for path in sorted(paths) for group in self._collision_groups(path=path)}

    def identity_witness_run_ids(self) -> set[int]:
        """One recent run per collision group keeps legacy key checks unchanged."""
        newest = {}
        for path, name, run_id, _legacy in self._collisions():
            key = path, name
            newest[key] = max(run_id, newest.get(key, 0))
        return set(newest.values())

    def _collisions(self, run_id: int | None = None) -> set[tuple[str, str, int, int]]:
        """(path, raw name, run, legacy) for each collision group, off the per-run table.

        A run nothing has scanned yet is scanned now and stored best effort, as
        the rollup is: the scan's own rows answer even when the write loses the
        lock, so an unscanned run is never read as a run without collisions.
        `run_id` narrows both the scan and the read to that run.
        """
        clause, params = _one_run(run_id, "r.id")
        unscanned = [rid for (rid,) in self._conn.execute(f"{_UNSCANNED}{clause} ORDER BY r.id", params)]
        scanned = self._scan_collisions(unscanned)
        clause, params = _one_run(run_id, "c.run_id")
        return scanned | set(self._conn.execute(f"{_COLLISION_READ}{clause}", params))

    def _scan_collisions(self, run_ids: list[int]) -> set[tuple[str, str, int, int]]:
        """One run at a time: each scan seeks its run's rows, and one GROUP BY over
        every run sorted all of them at once and took longer."""
        found, rows = set(), []
        for run in run_ids:
            for identity, path, name, legacy in self._conn.execute(_COLLISION_SCAN, (run,)):
                found.add((path, name, run, legacy))
                rows.append((run, identity, legacy))
            rows.append((run, 0, 0))
        self._store_collisions(rows)
        return found

    def _store_collisions(self, rows: list[tuple]) -> None:
        """Best effort, as _store_rollup: losing the cache is a cost, losing the command a bug."""
        with _best_effort(), self._conn:
            self._conn.executemany(
                "INSERT OR REPLACE INTO run_collisions (run_id, identity_id, legacy) "
                "VALUES (?, ?, ?)", rows)

    def _legacy_groups(self, run_id: int | None) -> dict[tuple[str, str], set[int]]:
        """The groups holding a twin no reader can place, and the runs that hold them."""
        held: dict[tuple[str, str], set[int]] = {}
        for path, name, run, legacy in self._collisions(run_id):
            if legacy:
                held.setdefault((path, name), set()).add(run)
        return held

    def _collision_groups(self, *, run_id=None, path=None, name=None,
                          legacy_only: bool = False) -> dict[tuple[str, str], set[int]]:
        """Each raw-name group with same-line twins, and the runs that hold it."""
        held: dict[tuple[str, str], set[int]] = {}
        for group_path, group_name, run in self._collision_rows(
                run_id=run_id, path=path, name=name, legacy_only=legacy_only):
            held.setdefault((group_path, group_name), set()).add(run)
        return held

    def _collision_rows(self, *, run_id=None, path=None, name=None, legacy_only=False):
        where, params = _identity_where(run_id, path, name)
        mixed = "MIN(f.occurrence) = 0 AND MAX(f.occurrence) > 0"
        multiple = mixed if legacy_only else "COUNT(DISTINCT f.occurrence) > 1"
        joined = _BY_PATH if path is not None else _JOINED
        return self._conn.execute(
            f"SELECT i.path, i.long_name, f.run_id {joined} WHERE {where} "
            "GROUP BY f.run_id, i.scope, i.path, i.long_name, f.start "
            f"HAVING SUM(f.occurrence = 0) > 1 OR ({multiple})", params)

    def _require_identity(self, *, run_id=None, path=None, name=None) -> None:
        """Refuse twins the read run cannot place: a whole run off the per-run
        table, one file off the path index."""
        held = (self._legacy_groups(run_id) if path is None
                else self._collision_groups(run_id=run_id, path=path, name=name, legacy_only=True))
        refuse_ambiguous(held)

    def count_by_path(self, run_id: int, *, flag: str,
                      skip_scopes=frozenset()) -> list[tuple[str, int, int]]:
        """Per path in one run: (path, functions, others), path order.

        `others` counts the rows whose flag is NOT the named one, which is all
        doctor asks of a run: a directory is a measurement gap only when nothing
        in it carries any other verdict. A run holds a hundred thousand rows and
        a few thousand paths, so the grouping belongs where the rows are — and
        the scopes to leave out belong in the WHERE, not in a Python filter that
        reads them first.
        """
        clause, names = _scope_clause(skip_scopes, keyword="NOT IN")
        cur = self._conn.execute(
            f"SELECT i.path, COUNT(*), SUM(f.flag IS NOT ?) {_JOINED} "
            f"WHERE f.run_id = ? AND f.crap IS NOT NULL {clause} GROUP BY i.path "
            "ORDER BY i.path",
            (_code(self._codes["flags"].ids, flag), run_id, *names))
        return cur.fetchall()

    def count_scored_below(self, run_id: int, min_ccn: int,
                           scopes: list[str] | None = None) -> int:
        """The rows read_scored(min_ccn=...) skipped. An empty queue still has to
        report them, and one COUNT is cheaper than reading them to count them.

        Same scopes the read took, or a scoped queue reports rows it was never
        going to offer.
        """
        clause, names = _scope_clause(scopes)
        cur = self._conn.execute(
            f"SELECT COUNT(*) {_JOINED} WHERE f.run_id = ? AND f.crap IS NOT NULL "
            f"AND f.ccn < ? {clause}",
            (run_id, min_ccn, *names))
        return cur.fetchone()[0]

    def _unrolled(self, key: str) -> list[int]:
        """The runs this ceiling has never been summed for, oldest first."""
        cur = self._conn.execute(
            "SELECT id FROM runs WHERE id NOT IN "
            "(SELECT run_id FROM run_rollup WHERE ceiling_key = ?) ORDER BY id", (key,))
        return [rid for (rid,) in cur]

    def _fill_rollup(self, key: str, run_ids: list[int], target: int,
                     scope_targets: dict[str, int] | None) -> dict[int, dict[str, tuple]]:
        """Sum the named runs per scope, store the result, and hand it back.

        The GROUP BY is the one trend used to run over the whole table on every
        invocation, narrowed to the runs nothing has summed yet. Handing the
        numbers back rather than re-reading them is what lets the write fail
        without failing the command.
        """
        filled, pending = self._rollup_values(key, run_ids, target, scope_targets)
        self._store_rollup(pending)
        return filled

    def _rollup_values(self, key: str, run_ids: list[int], target: int,
                       scope_targets: dict[str, int] | None) -> tuple[dict, list]:
        """Compute missing values without publishing during a read snapshot.

        One run's scores at a time are held, never the whole history's. Every
        run gets its '' row, zero for a run that scored nothing, so it reads
        as filled.
        """
        if not run_ids:
            return {}, []
        ceiling = _ceiling_expr(target, scope_targets)
        cur = self._conn.execute(
            _ROLLUP_SCAN.format(ceiling=ceiling.expr, holes=",".join("?" * len(run_ids))),
            (*ceiling.params, AT_CEILING, *run_ids))
        filled = {rid: _run_rollup(scores) for rid, scores in groupby(cur, itemgetter(0))}
        pending = [(rid, key, scope, *agg) for rid in run_ids
                   for scope, agg in filled.get(rid, {"": (0, 0, 0.0)}).items()]
        return filled, pending

    def _store_rollup(self, rows: list[tuple]) -> None:
        """Best effort. trend and report WRITE now, and two crapkit processes
        reading one store can collide on the fill; losing the cache is a cost,
        losing the command is a bug."""
        with _best_effort(), self._conn:
            self._conn.executemany(
                f"INSERT OR REPLACE INTO run_rollup ({_ROLLUP_COLS}) "
                "SELECT ?, ?, ?, ?, ?, ? WHERE EXISTS (SELECT 1 FROM runs WHERE id = ?)",
                ((*row, row[0]) for row in rows))

    def _rollup(self, target: int,
                scope_targets: dict[str, int] | None) -> dict[int, dict[str, tuple]]:
        """Every run's (functions, over_target, crap_load) per scope, off the cache.

        trend and report used to re-derive this from every scored row of every
        run, twice, on every invocation. A run is immutable once written, so the
        only thing that can change its numbers is the ceiling they were decided
        against, and that is the key.
        """
        key = _ceiling_key(target, scope_targets)
        missing = self._unrolled(key)
        filled = self._fill_rollup(key, missing, target, scope_targets) if missing else {}
        out = _by_run(self._conn.execute(_ROLLUP_READ, (key,)))
        out.update(filled)  # the fill wins: its write may have lost the lock
        return out

    def run_totals(self, *, target: int,
                   scope_targets: dict[str, int] | None = None) -> dict[int, tuple]:
        """Per-run (functions, over_target, crap_load), off the rollup's '' rows.

        The fill that writes the per-scope rows writes these beside them, so
        the whole history stays one scan instead of two.
        """
        return {run_id: _whole_and_scopes(by_scope)[0]
                for run_id, by_scope in self._rollup(target, scope_targets).items()}

    def run_scope_totals(self, *, target: int,
                         scope_targets: dict[str, int] | None = None) -> dict[int, dict[str, tuple]]:
        """run_totals cut one level finer: (functions, over_target, crap_load) per
        (run, scope)."""
        return {run_id: _whole_and_scopes(by_scope)[1]
                for run_id, by_scope in self._rollup(target, scope_targets).items()}

    def history_totals(self, *, target: int, scope_targets: dict | None = None) -> list[tuple]:
        """Trusted run metadata and both totals from one short read snapshot.

        Cache publication follows the read, so it cannot end the snapshot
        between metadata and sums or turn a reader into a blocking writer.
        """
        key = _ceiling_key(target, scope_targets)
        self._conn.execute("SAVEPOINT history_totals")
        try:
            runs = self.list_runs()
            totals = _by_run(self._conn.execute(_ROLLUP_READ, (key,)))
            filled, pending = self._rollup_values(key, self._unrolled(key), target, scope_targets)
            totals.update(filled)
        finally:
            self._conn.execute("RELEASE history_totals")
        self._store_rollup(pending)
        return [(run, *_whole_and_scopes(totals.get(run["id"], {})))
                for run in runs if is_trusted(run)]

    def function_span(self, run_id: int, path: str, long_name: str) -> tuple | None:
        """One keyed function's span; duplicate scopes count as one twin."""
        place = self.function_place(run_id, path, long_name)
        return None if place is None else (place.start, place.end)

    def function_place(self, run_id: int, path: str, long_name: str) -> FunctionPlace | None:
        """One keyed function's span, with the scope and flag the run scored it
        under: a reader that names why a function has no dark lines needs the
        flag, since no lane covers a no-lane row whatever a lane's stamp says."""
        name, ordinal = split_ordinal(long_name)
        self._require_identity(run_id=run_id, path=path, name=name)
        row = self._conn.execute(
            f"SELECT f.start, f.end, i.scope, f.flag {_BY_PATH} WHERE i.path = ? "
            "AND i.long_name = ? AND f.run_id = ? GROUP BY f.start, f.occurrence "
            "ORDER BY f.start, f.occurrence LIMIT 1 OFFSET ?",
            (path, name, run_id, ordinal - 1)).fetchone()
        return None if row is None else FunctionPlace(
            row[0], row[1], row[2], _name(self._codes["flags"].names, row[3]))

    def set_verdict_ok(self, run_id: int, ok: bool, *, findings: int = 0) -> None:
        """Stamp a verdict on a run, with how many findings it carried.

        The count is what a later refusal quotes back: a baseline that skips
        this run has to say what it is protecting, and re-deriving it would mean
        rerunning the lanes on a tree that has moved on.
        """
        with self._conn:
            self._conn.execute("UPDATE runs SET verdict_ok = ?, findings = ? WHERE id = ?",
                               (1 if ok else 0, findings, run_id))

    def record_refusals(self, refused: dict[str, str]) -> None:
        """Keep each artifact's refused sha256 (lane_stamps): the copy of a
        refusal that outlives a deleted or unreadable .crapkit/artifacts.json."""
        with self._conn:
            self._conn.executemany(
                "INSERT OR REPLACE INTO lane_refusals (artifact, sha256) VALUES (?, ?)",
                sorted(refused.items()))

    def clear_refusals(self, artifacts) -> None:
        """Drop the refusal of each artifact a run just measured."""
        with self._conn:
            self._conn.executemany("DELETE FROM lane_refusals WHERE artifact = ?",
                                   [(artifact,) for artifact in artifacts])

    def lane_refusals(self) -> dict[str, str]:
        """artifact -> the sha256 of the leftover its lane's last attempt left."""
        return dict(self._conn.execute("SELECT artifact, sha256 FROM lane_refusals"))

    def list_runs(self, *, held_out: bool = False) -> list[dict]:
        """The runs agent readers may read, oldest first; `held_out=True` adds the
        held-out runs, for the two commands that list and prune every stored run."""
        where = "" if held_out else f"WHERE {_AGENT_RUN} "
        cur = self._conn.execute(
            "SELECT id, commit_sha, tool_versions, lanes, kind, verdict_ok, findings, "
            f"created_at, dirty FROM runs {where}ORDER BY id")
        return [
            {"id": rid, "commit": sha, "tool_versions": json.loads(tv),
             "lanes": json.loads(_inflate(lanes)), "kind": kind,
             "verdict_ok": None if ok is None else bool(ok), "findings": findings,
             "created_at": ts, "dirty": bool(dirty)}
            for rid, sha, tv, lanes, kind, ok, findings, ts, dirty in cur.fetchall()
        ]

    def write_overrides(self, run_id: int, rows: list[tuple[str, str, float, str]]) -> None:
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            if self._conn.execute("SELECT 1 FROM runs WHERE id = ?", (run_id,)).fetchone() is None:
                raise ToolError(f"override run {run_id} no longer exists; rerun before granting debt")
            self._conn.executemany(
                "INSERT INTO overrides (run_id, path, long_name, crap, reason) VALUES (?,?,?,?,?)",
                [(run_id, *r) for r in rows],
            )

    def read_overrides(self, run_id: int) -> list[tuple[str, str, float, str]]:
        cur = self._conn.execute(
            "SELECT path, long_name, crap, reason FROM overrides WHERE run_id = ? ORDER BY path, long_name",
            (run_id,))
        return list(cur.fetchall())

    def record_claim(self, *, path: str, long_name: str, commit: str,
                     handle: str | None = None, key_name: str | None = None,
                     source_run_id: int | None = None) -> int | None:
        """Take a claim on one function. Opt-in: nothing writes here unless a
        session asked for it, so a store with no claims answers every query the
        way it did before claims existed.

        `handle` is the name the claim was handed out under. None is the honest
        answer for a caller that never had one, and reads back as null.
        A pre-10 expression snapshot cannot prove an anonymous ordinal; its
        claim holds the raw-name group until released, pruned, or all healthy.
        """
        version = self._claim_key_version(path, long_name, source_run_id)
        key = claim_key({"path": path, "long_name": long_name, "handle": handle,
                         "key_name": key_name, "key_version": version})
        precise = key[1] if key else None
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            if self._claim_conflict(path, long_name, key):
                return None
            cur = self._conn.execute(
                "INSERT INTO attempts (path, long_name, commit_sha, handle, key_name, key_version) "
                "VALUES (?, ?, ?, ?, ?, ?)", (path, long_name, commit, handle, precise, version))
        return cur.lastrowid

    def _claim_key_version(self, path: str, name: str, source_run_id: int | None) -> int:
        """1 when the source run's number for the path's language proves
        expression reader 10: its `analysis_versions` entry, else the single
        `analysis_version` a 0.8.x run recorded; 0 when neither proves it."""
        if not expression_group(path, name):
            return 1
        row = self._conn.execute("SELECT tool_versions FROM runs WHERE id = ?",
                                 (source_run_id,)).fetchone()
        versions = json.loads(row[0]) if row else {}
        number = versions.get("analysis_versions", {}).get(expression_language(path),
                                                           versions.get("analysis_version"))
        return int(expression_reader_current(number))

    def _claim_conflict(self, path: str, name: str, key: tuple | None) -> bool:
        cur = self._conn.execute(
            "SELECT handle, key_name, key_version FROM attempts WHERE path = ? AND long_name = ? "
            "AND closed_at IS NULL", (path, name))
        return any(key is None or claim_holds(
            {"path": path, "long_name": name, "handle": handle, "key_name": precise,
             "key_version": version}, key) for handle, precise, version in cur)

    def open_claims(self) -> list[dict]:
        cur = self._conn.execute(
            "SELECT id, path, long_name, commit_sha, created_at, handle, key_name, key_version FROM attempts "
            "WHERE closed_at IS NULL ORDER BY id")
        return [{"id": cid, "path": p, "long_name": n, "commit": sha,
                 "created_at": ts, "handle": handle, "key_name": name, "key_version": version}
                for cid, p, n, sha, ts, handle, name, version in cur]

    def attempts_for(self, keys, names_in=_no_names) -> dict[tuple[str, str], list[dict]]:
        """Every claim ever taken on each named function, oldest first.

        One query for the whole batch, filtered on the indexed path and paired
        up here: a packet run asks about N functions, and a query apiece is N
        round trips for what one path filter already returns. Every requested
        key is in the answer, so a function nobody ever claimed reads as [].

        `names_in(path)` is every long_name the run the keys come from holds
        there, so a claim taken before analysis version 11 on a nested def
        pairs with that def under the name the run gives it
        (keys.claim_in_run). Without it, claims pair by the name they saved.
        """
        wanted = list(dict.fromkeys(keys))
        found: dict[tuple[str, str], list[dict]] = {key: [] for key in wanted}
        if not wanted:
            return found
        paths = sorted({path for path, _ in wanted})
        cur = self._conn.execute(
            "SELECT path, long_name, handle, key_name, key_version, created_at, closed_at FROM attempts "
            f"WHERE path IN ({','.join('?' * len(paths))}) ORDER BY id", paths)
        self._pair_attempts(cur, found, names_in)
        return found

    @staticmethod
    def _pair_attempts(rows, found: dict, names_in) -> None:
        grouped: dict[tuple, list] = {}
        for key in found:
            grouped.setdefault((key[0], split_ordinal(key[1])[0]), []).append(key)
        for path, name, handle, precise, version, opened, closed in rows:
            claim = claim_in_run({"path": path, "long_name": name, "handle": handle,
                                  "key_name": precise, "key_version": version}, names_in)
            for key in grouped.get((path, claim["long_name"]), ()):
                if claim_holds(claim, key):
                    found[key].append({"opened": opened, "closed": closed})

    def close_claims(self, claim_ids) -> int:
        """Stamp the named claims closed; already-closed ones are left alone, so
        a verify that runs twice closes the same claim once."""
        ids = sorted(claim_ids)
        if not ids:
            return 0
        with self._conn:
            cur = self._conn.execute(
                "UPDATE attempts SET closed_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') "
                f"WHERE closed_at IS NULL AND id IN ({','.join('?' * len(ids))})", ids)
        return cur.rowcount

    def _oldest_kept_at(self, keep_ids: set[int]) -> str | None:
        ids = sorted(keep_ids)
        if not ids:
            return None
        cur = self._conn.execute(
            f"SELECT MIN(created_at) FROM runs WHERE id IN ({','.join('?' * len(ids))})", ids)
        return cur.fetchone()[0]

    def prune_claims(self, keep_ids: set[int]) -> int:
        """Drop claims older than the oldest run a prune keeps.

        Explicit pruning expires ownership before the retained history, even
        when the function still exists. Ordinary queue reads never expire it.
        """
        floor = self._oldest_kept_at(keep_ids)
        if floor is None:
            return 0
        with self._conn:
            cur = self._conn.execute("DELETE FROM attempts WHERE created_at < ?", (floor,))
        return cur.rowcount

    def prior_scored_run(self, *, commit: str, before: int) -> int | None:
        """The newest earlier TRUSTED run of one commit, for the tighten damping.

        `trusted_runs` and nothing else, which is the list `ratchet seed` picks
        its baseline out of: one question about run history deserves one answer.
        It drops hook runs (no rows) and inventory runs (no CRAP) the way the
        "scored something" row test used to, and it also drops the two the row
        test admitted — a FAILED verify, whose scores can come off a red tree,
        and a `partial` run, whose coverage is a fraction of the suite's and
        whose CRAP is inflated to match. Damping a mark against either freezes
        it at a number no other reader will accept.

        An empty answer reads as "nothing moved", which is exactly the licence a
        bouncing measurement needs to tighten a mark.
        """
        earlier = [r for r in trusted_runs(self)
                   if r["commit"] == commit and r["id"] < before]
        return earlier[-1]["id"] if earlier else None

    def latest_run(self, *, commit: str) -> int | None:
        cur = self._conn.execute(
            f"SELECT MAX(id) FROM runs WHERE commit_sha = ? AND {_AGENT_RUN}", (commit,))
        (rid,) = cur.fetchone()
        return rid


    def read_overrides_all(self) -> list[tuple]:
        """The full audit trail: (run_id, path, long_name, crap, reason, created_at, commit)."""
        cur = self._conn.execute(
            """SELECT o.run_id, o.path, o.long_name, o.crap, o.reason, r.created_at, r.commit_sha
               FROM overrides o JOIN runs r ON r.id = o.run_id ORDER BY o.run_id, o.path""")
        return list(cur.fetchall())

    def long_names(self, path: str) -> list[str]:
        """Every distinct long_name a surviving run scored in this path: the names
        `explain` matches a NAME against, so a function gone from the newest run
        still has a trajectory to show.

        Joined to functions rather than read off identities alone: a prune drops
        the rows of a run and leaves its identities behind, and a name no
        surviving run scored is a name `brief` cannot resolve. A name only a
        held-out run scored is no name here.
        """
        cur = self._conn.execute(
            f"SELECT DISTINCT i.long_name {_BY_PATH} JOIN runs r ON r.id = f.run_id "
            f"WHERE i.path = ? AND {_AGENT_RUN} ORDER BY i.long_name", (path,))
        return [n for (n,) in cur]

    def function_history(self, path: str, long_name: str) -> list[dict]:
        """One row per run this function appears in: the trajectory behind a verdict.

        The path seeks identities once; (identity_id, run_id) then hands back
        every run that scored it, already in run order.

        A run written before occurrence was recorded cannot tell same-line
        twins apart, so it cannot say which of its rows is this twin. That run
        is left out and every other run still answers: refusing the whole
        history for it refused a function the newest run positions cleanly,
        and `runs prune` keeps such a run as an identity witness for good.
        """
        name, ordinal = split_ordinal(long_name)
        unplaced = {run for _, _, run in self._collision_rows(path=path, name=name, legacy_only=True)}
        cur = self._conn.execute(
            f"""WITH history AS (
                SELECT f.run_id, r.commit_sha, r.kind, r.created_at,
                       f.ccn, f.cov, f.flag, f.crap, f.cov_reason,
                       DENSE_RANK() OVER (PARTITION BY f.run_id ORDER BY f.start, f.occurrence) AS twin,
                       ROW_NUMBER() OVER (PARTITION BY f.run_id, f.start, f.occurrence
                                          ORDER BY f.crap DESC, i.scope) AS copy
                {_BY_PATH} JOIN runs r ON r.id = f.run_id
                WHERE i.path = ? AND i.long_name = ? AND {_AGENT_RUN})
                SELECT run_id, commit_sha, kind, created_at, ccn, cov, flag, crap, cov_reason
                FROM history WHERE twin = ? AND copy = 1 ORDER BY run_id""",
            (path, name, ordinal))
        flags, reasons = self._codes["flags"].names, self._codes["cov_reasons"].names
        return [{"run_id": rid, "commit": sha, "kind": kind, "created_at": ts,
                 "ccn": ccn, "cov": cov, "criterion": criterion_of(_name(reasons, reason)),
                 "flag": _name(flags, flag), "crap": crap}
                for rid, sha, kind, ts, ccn, cov, flag, crap, reason in cur if rid not in unplaced]

    def override_run_ids(self) -> set[int]:
        """Runs an override record names. Deleting one deletes an audit row."""
        return {rid for (rid,) in self._conn.execute("SELECT DISTINCT run_id FROM overrides")}

    def _doomed_ids(self, keep_ids: set[int], observed_ids: set[int] | None) -> list[tuple]:
        cur = self._conn.execute(
            "SELECT id FROM runs WHERE id NOT IN (SELECT run_id FROM overrides) ORDER BY id")
        return [(rid,) for (rid,) in cur if rid not in keep_ids
                and (observed_ids is None or rid in observed_ids)]

    def prune_runs(self, keep_ids: set[int], *, observed_ids: set[int] | None = None) -> int:
        """Delete observed runs outside keep_ids, rows and metadata together.

        Whole runs, never rows within a run: a run row that outlives its
        functions reads as a real run that scored zero, which is how a prune
        turns a silent digest into a false alarm and a trend into fiction.

        The cached rollup goes in the same transaction, and for the same
        reason: a rollup row that outlives its run keeps answering for it, so
        run_totals would still hand out totals for a run the store no longer
        holds. Ids come from AUTOINCREMENT and are never handed out twice, so
        nothing else would ever overwrite the row. The run's collision groups
        go too. Their reads join runs, so a row this prune missed would answer
        for nothing, but nothing else would ever delete it either.
        """
        # A concurrent writer may add a run after the caller selected retention.
        # Only runs that selection observed can be candidates for deletion.
        with self._conn:
            self._conn.execute("BEGIN IMMEDIATE")
            doomed = self._doomed_ids(keep_ids, observed_ids)
            self._conn.executemany("DELETE FROM functions WHERE run_id = ?", doomed)
            self._conn.executemany("DELETE FROM run_rollup WHERE run_id = ?", doomed)
            self._conn.executemany("DELETE FROM run_collisions WHERE run_id = ?", doomed)
            self._conn.executemany("DELETE FROM run_sources WHERE run_id = ?", doomed)
            self._conn.executemany("DELETE FROM row_fields WHERE run_id = ?", doomed)
            self._drop_twins("run_id = ?", doomed)
            self._conn.executemany("DELETE FROM runs WHERE id = ?", doomed)
            # Also sweep orphan row_fields left by an older 0.8.x prune that never knew this table.
            self._conn.execute("DELETE FROM row_fields WHERE run_id NOT IN (SELECT id FROM runs)")
        return len(doomed)

    def twin_index(self, run_id: int, build):
        """The run's shingle index: read back when stored, otherwise `build()`,
        stored for the next caller and handed back.

        brief and duplication shingled every function in the repo on every call,
        77,816 functions and 1.87 M shingles on a large consumer repo. A run never
        changes once written, so the first ask pays and every later one, in any
        process, looks digests up. `build` returns a dup.FunctionIndex and runs
        only when nothing usable is stored.
        """
        stored = self._stored_twins(run_id, build)
        if stored is not None:
            return stored
        built = build()
        self._store_twins(run_id, built)
        return built

    def _stored_twins(self, run_id: int, build) -> _StoredTwins | None:
        found = self._conn.execute(
            "SELECT min_lines FROM twin_runs WHERE run_id = ? AND shingle_format = ?",
            (run_id, SHINGLE_FORMAT)).fetchone()
        return None if found is None else _StoredTwins(self._conn, run_id, found[0], build)

    def _store_twins(self, run_id: int, index) -> None:
        """Best effort, like the rollup: a write lock another process holds costs
        the next caller the speedup, never this command its answer.

        The postings are sorted and staged before the write lock is taken, so
        other writers wait only for the copy: 0.6-0.7 s against 1.8-2.1 s for
        inserting the same 1.55 M postings under the lock. The copy runs with a
        cache wide enough to hold it, since a spill takes the exclusive lock.
        """
        previous = self._conn.execute("PRAGMA cache_size").fetchone()[0]
        try:
            with _best_effort():
                self._stage_twin_postings(index.owners())
                self._conn.execute(f"PRAGMA cache_size = -{_TWIN_WRITE_CACHE_KIB}")
                with self._conn:
                    self._conn.execute("BEGIN IMMEDIATE")
                    self._replace_twins(run_id, index)
        finally:
            self._conn.execute("DROP TABLE IF EXISTS temp.twin_stage")
            self._conn.execute(f"PRAGMA cache_size = {previous}")

    def _stage_twin_postings(self, owners: dict) -> None:
        """Every digest with its owners, in key order, in a table only this
        connection sees. In key order because a B-tree filled that way writes
        each page once: 1.87 M postings took 1.6 s sorted and 19 s unsorted."""
        self._conn.execute("CREATE TEMP TABLE twin_stage (digest INTEGER NOT NULL, owners NOT NULL)")
        self._conn.executemany(
            "INSERT INTO temp.twin_stage (digest, owners) VALUES (?, ?)",
            ((digest, _owner_cell(owners[digest])) for digest in sorted(owners)))
        self._conn.commit()

    def _replace_twins(self, run_id: int, index) -> None:
        """This run's index, replacing every older run's. A newer run's stays:
        brief reads the newest trusted run and duplication the newest run with
        rows, and when those differ each keeps its own."""
        if not self._twins_wanted(run_id):
            return
        self._drop_twins("run_id <= ?", [(run_id,)])
        self._conn.execute(
            "INSERT INTO twin_runs (run_id, min_lines, shingle_format) VALUES (?, ?, ?)",
            (run_id, index.min_lines, SHINGLE_FORMAT))
        self._insert_twin_functions(run_id, index.functions())
        self._conn.execute(
            "INSERT INTO twin_postings (run_id, digest, owners) "
            "SELECT ?, digest, owners FROM temp.twin_stage ORDER BY rowid", (run_id,))

    def _twins_wanted(self, run_id: int) -> bool:
        """The run still exists and holds no current index. Asked under the write
        lock: a prune or another process may have got in since the read."""
        return bool(self._conn.execute(
            "SELECT EXISTS (SELECT 1 FROM runs WHERE id = ?) AND NOT EXISTS "
            "(SELECT 1 FROM twin_runs WHERE run_id = ? AND shingle_format = ?)",
            (run_id, run_id, SHINGLE_FORMAT)).fetchone()[0])

    def _insert_twin_functions(self, run_id: int, functions: list[tuple]) -> None:
        ids = self._identity_ids([row for row, _ in functions])
        self._conn.executemany(
            "INSERT INTO twin_functions (run_id, fn, identity_id, start, end, nloc, "
            "occurrence, shingles) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ((run_id, fn, ids[row[:3]], row.start, row.end, row.nloc, position(row)[1], count)
             for fn, (row, count) in enumerate(functions)))

    def _drop_twins(self, where: str, params) -> None:
        for table in _TWIN_TABLES:
            self._conn.executemany(f"DELETE FROM {table} WHERE {where}", params)

    def vacuum(self) -> None:
        """Hand the freed pages back to the OS. A DELETE alone frees none of
        them: it moves the pages to the freelist and the file never shrinks."""
        self._conn.commit()  # VACUUM cannot run inside a transaction
        self._conn.execute("VACUUM")


def default_baseline(store: SnapshotStore) -> dict | None:
    """The newest TRUSTED scored run: the state every reader describes.

    Trusted = a coverage run, or a verify run whose verdict passed. A failed
    verify must never become the next baseline (rerunning verify on a broken
    tree would launder its own failures), a partial run measures a fraction of
    the suite and reports a CRAP inflated to match, and hook-override anchor
    runs carry no scored rows at all.

    Named for verify, but `worklist` and `next-item` read it too, and that is
    the point: a view that ranks off a run verify refuses hands out an order no
    other command agrees with. `pick_baseline` adds the taint rule on top, which
    is verify's alone — a view compares nothing, so it has nothing to launder.
    """
    eligible = trusted_runs(store)
    return eligible[-1] if eligible else None


class BaselinePick(NamedTuple):
    """What `verify` measures against by default, and what the taint rule refused.

    `skipped` and `blocker` are both None on the ordinary path. When they are
    not, they are the message: the newest trusted run the rule passed over, and
    the failed verify it passed it over for.
    """
    run: dict | None
    skipped: dict | None
    blocker: dict | None


def _verify_blocker(run: dict, previous: dict | None) -> dict | None:
    """Only a completed verify changes the outstanding failure."""
    if run["kind"] != "verify" or run["verdict_ok"] is None:
        return previous
    return None if run["verdict_ok"] else run


def anywhere(run: dict) -> bool:
    """The `pick_baseline` predicate for a caller with no git to ask: every run counts."""
    return True


def _trusted_states(runs: list[dict]) -> list[tuple[dict, dict | None]]:
    """Each trusted run, oldest first, with the failed verify that stood
    unanswered in front of it when it was made (None when nothing did)."""
    states, blocker = [], None
    for run in runs:
        blocker = _verify_blocker(run, blocker)
        if is_trusted(run):
            states.append((run, blocker))
    return states


def pick_baseline(runs: list[dict], behind=anywhere) -> BaselinePick:
    """The newest trusted run behind HEAD that no unanswered failed verify stands in front of.

    A crashed verify changes neither trust nor the outstanding failure. An
    explicit `verify --baseline ID` still skips this decision.

    `behind(run)` says whether the run's commit is at or behind HEAD. A store
    keeps every branch's runs, and the newest trusted one can sit on a branch
    HEAD does not contain: verify measured against it, then refused with exit 4
    and blamed a rebase that never happened. The walk goes newest first and asks
    only until the pick is made, because each answer can cost a git spawn.
    Callers with no git to ask keep the default, which counts every run.

    A dirty run is passed over too (`_taint_order`): its numbers measured
    uncommitted edits, and verifying against it would judge HEAD's diff from
    bytes no commit holds. It stays trusted, so a view still reads it, and
    `--baseline ID` still names it. `passed_dirty` lists the runs this passed
    over and `dirty_note` is the warning that names them.
    """
    pick = BaselinePick(None, None, None)
    for run, blocker in _taint_order(runs, behind):
        if not behind(run):
            continue
        if blocker is None:
            return pick._replace(run=run)
        if pick.skipped is None:
            pick = BaselinePick(None, run, blocker)
    return pick


def _taint_order(runs: list[dict], behind):
    """Each trusted run newest first with the failed verify that still stands
    in front of it, less the dirty runs nothing taints.

    The taint rule runs before the dirty rule: a dirty run a failure stands in
    front of is the run the taint warning names, and dropping it first lost
    that warning, so verify named only the dirt and never the failure. A dirty
    passing verify behind HEAD still answers the failures before it, as any
    passing verify does: the flag decides what a run is measured against, not
    what a verdict said. Only a dirty run that answers one asks git.
    """
    cleared = False
    for run, blocker in reversed(_trusted_states(runs)):
        blocker = None if cleared else blocker
        if run.get("dirty") and blocker is None:
            cleared = cleared or _answers_failures(run, behind)
            continue
        yield run, blocker


def _answers_failures(run: dict, behind) -> bool:
    """A trusted verify is a passing one, and it answers every failure before it."""
    return run["kind"] == "verify" and behind(run)


def outstanding_failure(runs: list[dict]) -> dict | None:
    """The failed verify no passing verify has answered since, or None.

    `pick_baseline` records it only when a trusted run stands behind it; a store
    whose only run is that failure still has one, and it is what blocks a
    baseline the next `coverage` would record."""
    blocker = None
    for run in runs:
        blocker = _verify_blocker(run, blocker)
    return blocker


def passed_dirty(runs: list[dict], chosen: dict | None, behind=anywhere) -> list[dict]:
    """The dirty trusted runs behind HEAD newer than `chosen`, oldest first:
    the runs a baseline pick passed over because they measured uncommitted
    edits. Every one of them when the pick chose nothing. `behind` is asked
    last, since each answer can cost a git spawn."""
    floor = chosen["id"] if chosen else 0
    return [r for r in runs if r["id"] > floor and _dirty_trusted(r) and behind(r)]


def _dirty_trusted(run: dict) -> bool:
    return bool(run.get("dirty")) and is_trusted(run)


def dirty_note(passed: list[dict], chosen: dict | None) -> str:
    """The one line verify, seed and prune print for the dirty runs they passed
    over: which runs, the run read instead, and the two ways to the newer one.
    A commit is the honest one, since the run it then measures is HEAD's; the
    named run is the deliberate one, which the run history records."""
    ids = ", ".join(str(r["id"]) for r in passed)
    label, pronoun = ("runs", "they are") if len(passed) > 1 else ("run", "it is")
    newest = passed[-1]["id"]
    fallback = ("no clean run is left to use" if chosen is None else
                f"using run {chosen['id']} @ {chosen['commit'][:11]} instead")
    return (f"{label} {ids} measured uncommitted edits, so {pronoun} not the baseline - "
            f"{fallback}. Commit and run `{_self()} coverage` for a run of the commit, or pass "
            f"`--baseline {newest}` to use run {newest} deliberately.")


def admit_baseline(runs: list[dict], requested: int, *, none_trusted: str) -> dict:
    """The run `--baseline ID` names, when the trust rule admits it.

    Naming a run is the audited way past the taint rule `pick_baseline`
    applies, and past the dirty rule (a dirty run is trusted, so it is
    admitted here), and past nothing else. verify, `ratchet seed` and `ratchet prune`
    all admit a named run here, so all three refuse it for the same four
    reasons (a failed verify, a hook run, a partial run, an inventory run) in
    the same words. `none_trusted` is the caller's own line for a store that
    holds no trusted run at all.
    """
    trusted = list(filter(is_trusted, runs))
    admitted = _run_by_id(trusted, requested)
    if admitted is not None:
        return admitted
    if not trusted:
        raise CrapkitError(none_trusted)
    raise CrapkitError(_refused_baseline(runs, requested, trusted))


def _run_by_id(runs: list[dict], run_id: int) -> dict | None:
    return next((r for r in runs if r["id"] == run_id), None)


def _refused_baseline(runs: list[dict], requested: int, trusted: list[dict]) -> str:
    """A named run that cannot serve, beside the runs that can.

    The trusted ids are listed oldest first, so the last one is the newest and
    the hint names it: that is the escape an operator reaching for `--baseline`
    was after, and a fresh `coverage` run is the expensive wrong one (#27).
    """
    ids = ", ".join(str(r["id"]) for r in trusted)
    named = _run_by_id(runs, requested)
    if named is None:
        return (f"no run {requested} in the store (`{_self()} runs` lists them); "
                f"trusted runs: {ids}")
    return (f"run {requested} is {untrusted_reason(named)} and cannot serve as a baseline; "
            f"trusted runs: {ids}; pass `--baseline {trusted[-1]['id']}` for the newest")


# The kinds `is_trusted` refuses, worded for the operator who named one.
_UNTRUSTED_KINDS = {"hook": "a hook run",
                    "partial": "a partial run (a lane subset, or a lane that failed)",
                    "inventory": "an inventory run (no coverage was measured)",
                    "held_out": "a held-out run (a lane agents never see)"}


def untrusted_reason(run: dict) -> str:
    """Why a run that exists cannot be measured against, in the store's own terms."""
    kind = run["kind"]
    if kind == "verify":
        return "a failed verify" if run["verdict_ok"] is False else "a verify with no verdict"
    if kind in _UNTRUSTED_KINDS:
        return _UNTRUSTED_KINDS[kind]
    return f"a {kind or 'legacy'} run that measured no lanes"


def is_trusted(r: dict) -> bool:
    """Trusted = a full coverage run, or a verify run whose verdict passed.

    `kind` decides it, not lane provenance. A repo whose every scope declares
    `coverage_optional` scores with no lanes at all, and reading the empty
    provenance as "nothing was measured" left it with a coverage run no
    baseline reader would accept — worklist, next-item, rescore, ratchet seed
    and verify all reported there was no scored run right after one.

    `legacy` is the exception that keeps the old test: those rows were migrated
    from before the column existed, so one label covers their inventory runs and
    their coverage runs alike and only provenance tells the two apart.
    """
    if r["kind"] in ("hook", "held_out"):
        return False
    if r["kind"] == "coverage":
        return True
    if r["kind"] in ("legacy", None):
        return bool(r["lanes"])
    return r["kind"] == "verify" and r["verdict_ok"] is True


def trusted_runs(store: SnapshotStore) -> list[dict]:
    return [r for r in store.list_runs() if is_trusted(r)]


def is_rowful(r: dict) -> bool:
    """Does this run carry rows a reader may read? Hook-override runs carry none,
    and a held-out run's rows belong to a lane agents never see.

    Rowfulness is not trust and never stands in for it. It answers "is there
    anything here to read", which `duplication` and the `explain` context ask
    because they describe whatever the store last measured, and which `worklist`
    asks only as the fallback for a repo with no trusted run yet.
    """
    return r["kind"] not in ("hook", "held_out")


def rowful_runs(store: SnapshotStore) -> list[dict]:
    """Every run with rows, oldest first, trusted or not."""
    return [r for r in store.list_runs() if is_rowful(r)]


def _digest_pair_ids(trusted: list[dict]) -> set[int]:
    """Both halves of the pair `crapkit digest` compares.

    Losing either half is the loudest way a prune can go wrong: the digest
    would read the surviving run as a codebase that appeared from nothing and
    alert every over-target function in the repo as new.
    """
    from .digest import latest_comparable_pair

    pair = latest_comparable_pair(trusted)
    return {r["id"] for r in pair} if pair else set()


def _passing_verify_ids(runs: list[dict]) -> set[int]:
    """Every run `verify --baseline ID` can still legitimately name."""
    return {r["id"] for r in runs if r["kind"] == "verify" and r["verdict_ok"] is True}


def _newest_non_hook_id(runs: list[dict]) -> set[int]:
    """`duplication` and the `explain` context read the newest rowful run,
    trusted or not, and so does worklist in a repo with no trusted run at all.
    Prune it and those three describe a state older than the store holds."""
    ids = [r["id"] for r in runs if is_rowful(r)]
    return {ids[-1]} if ids else set()


def _baseline_keep_ids(runs: list[dict]) -> set[int]:
    """Keep the chosen comparison point and every failure it still answers.

    Failures after the newest coverage matter to the next run too. Retaining
    their records preserves both verify's blocker and ratchet's refusal list.
    The dirty runs the pick passed over stay too: the warning that names each
    one says `--baseline ID` reads it, and a prune must not make that a lie.
    """
    pick = pick_baseline(runs)
    selected = {r["id"] for r in filter(None, pick)}
    return selected | _failures_after(runs, pick.run) | {r["id"] for r in passed_dirty(runs, pick.run)}


def _failures_after(runs: list[dict], chosen: dict | None) -> set[int]:
    """Every completed failed verify newer than `chosen`, all of them when it is None."""
    cutoff = chosen["id"] if chosen else 0
    return {r["id"] for r in runs if r["id"] > cutoff and _verify_blocker(r, None) is not None}


def prune_keep_set(runs: list[dict], override_run_ids, *, keep: int,
                   identity_run_ids=()) -> set[int]:
    """The runs a prune may never delete.

    Retention counts trusted runs, but recency alone is not the contract: a
    prune that keeps N and nothing else re-arms the digest, drops a baseline
    someone can still name, and orphans an override record whose audit trail
    joins through the run row. Legacy key migration also needs a surviving
    witness for each historical same-line collision group.
    """
    if keep < 1:
        raise ValueError(f"keep must be >= 1, got {keep}")
    trusted = [r for r in runs if is_trusted(r)]
    return ({r["id"] for r in trusted[-keep:]}
            | _digest_pair_ids(trusted) | _passing_verify_ids(runs)
            | _newest_non_hook_id(runs) | _baseline_keep_ids(runs)
            | set(override_run_ids) | set(identity_run_ids))
