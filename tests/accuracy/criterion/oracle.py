"""Independent coverage criterion oracle backed by coverage_oracles.counts_table.

Reads no crapkit module: derives each function's criterion directly from raw
artifact counts (branch > statement > invoked) and the repo's crapkit.toml
scope/lane config plus shared-span and Python one-line def floor rules.
"""
from __future__ import annotations

import json
from pathlib import Path
import tomllib

from accuracy.coverage_oracles import counts_table

CRITERIA = ("branch", "statement", "invoked")
_RANK = {name: idx for idx, name in enumerate(reversed(CRITERIA))}


def criterion_from_counts(counts: counts_table.Counts) -> str:
    """Branches when the function has any, else statements, else invoked."""
    if counts.arms:
        return "branch"
    if counts.stmts:
        return "statement"
    return "invoked"


def _config(root: Path) -> dict:
    return tomllib.loads((root / "crapkit.toml").read_text(encoding="utf-8"))


def _lane_rows(root: Path, lane: dict) -> list[counts_table.Counts]:
    artifact = root / lane["artifact"]
    if not artifact.is_file():
        return []
    data = json.loads(artifact.read_bytes())
    if lane.get("parser") == "coveragepy":
        prefix = lane.get("path_prefix", "")
        return counts_table.coveragepy_rows(data, prefix.rstrip("/") + "/" if prefix else "")
    if lane.get("parser") == "istanbul":
        return counts_table.istanbul_rows(data, "line")
    return []


def counts_by_start(root: Path) -> dict[tuple[str, int], list[counts_table.Counts]]:
    """{(path, start): [Counts, ...]} from every lane's artifact on disk."""
    found: dict[tuple[str, int], list[counts_table.Counts]] = {}
    for lane in _config(root).get("lane", ()):
        for row in _lane_rows(root, lane):
            found.setdefault((row.path, row.start), []).append(row)
    return found


def _best(candidates: list[counts_table.Counts]) -> counts_table.Counts:
    return max(candidates, key=lambda c: (counts_table.ratio(c), _RANK[criterion_from_counts(c)]))


def _shared_spans(rows: list[dict], joinable_scopes: set[str]) -> set[tuple[str, str, str]]:
    spans = [(row["path"], row["start"], row["end"])
             for row in rows if row["scope"] in joinable_scopes]
    return {span for span in spans if spans.count(span) > 1}


def _is_floored(row: dict, shared: set[tuple[str, str, str]]) -> bool:
    if (row["path"], row["start"], row["end"]) in shared:
        return True
    return row["path"].lower().endswith(".py") and row["start"] == row["end"]


def expected_criterion(root: Path, rows: list[dict]) -> list[str]:
    """Expected criterion cell for each exported row in order; '' when unmeasured or floored."""
    cfg = _config(root)
    cc_only = {s["name"] for s in cfg.get("scope", ()) if s.get("coverage_optional")}
    lane_scopes = {scope for lane in cfg.get("lane", ()) for scope in lane.get("scopes", ())}
    joinable = lane_scopes - cc_only
    shared = _shared_spans(rows, joinable)
    counts = counts_by_start(root)
    expected: list[str] = []
    for row in rows:
        if row["scope"] not in joinable or _is_floored(row, shared):
            expected.append("")
            continue
        candidates = counts.get((row["path"], int(row["start"])))
        expected.append(criterion_from_counts(_best(candidates)) if candidates else "")
    return expected
