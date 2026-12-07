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
_EVIDENCE_PARSERS = frozenset({"lcov", "cobertura", "jacoco", "coverprofile"})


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
    parser = lane.get("parser")
    if parser == "coveragepy":
        data = json.loads(artifact.read_bytes())
        prefix = lane.get("path_prefix", "")
        return counts_table.coveragepy_rows(data, prefix.rstrip("/") + "/" if prefix else "")
    if parser == "istanbul":
        data = json.loads(artifact.read_bytes())
        return counts_table.istanbul_rows(data, "line")
    return []


def _innermost_span(spans: list[tuple[str, int, int]], path: str,
                    line: int) -> tuple[str, int, int] | None:
    holders = [span for span in spans if span[0] == path and span[1] <= line <= span[2]]
    return min(holders, key=lambda span: span[2] - span[1], default=None)


def _norm_key(filename: str, prefix: str) -> str:
    key = filename.replace("\\", "/")
    while key.startswith("./"):
        key = key[2:]
    return f"{prefix}/{key}" if prefix else key


def _cobertura_rows(data: bytes, prefix: str,
                    spans: list[tuple[str, int, int]]) -> list[counts_table.Counts]:
    hits_by_file: dict[str, dict[int, bool]] = {}
    conds_by_file: dict[str, dict[int, tuple[int, int]]] = {}
    for cls in counts_table.cobertura_classes(data):
        key = _norm_key(cls.filename, prefix)
        file_hits = hits_by_file.setdefault(key, {})
        for number, count in cls.hits.items():
            file_hits[number] = file_hits.get(number, False) or count > 0
        file_conds = conds_by_file.setdefault(key, {})
        for number, (total, covered) in cls.conditions.items():
            prev = file_conds.get(number)
            file_conds[number] = (total, max(prev[1], covered)) if prev else (total, covered)

    rows: list[counts_table.Counts] = []
    for span in spans:
        path = span[0]
        own = [(n, hit) for n, hit in sorted(hits_by_file.get(path, {}).items())
               if _innermost_span(spans, path, n) == span]
        arms = [(f"{n}.{k}", k < covered)
                for n, (total, covered) in sorted(conds_by_file.get(path, {}).items())
                if _innermost_span(spans, path, n) == span
                for k in range(total)]
        rows.append(counts_table.Counts(
            path, "", span[1], span[2],
            tuple(name for name, _ in arms),
            tuple(name for name, taken in arms if taken),
            tuple(n for n, _ in own),
            tuple(n for n, hit in own if hit),
            any(hit for _, hit in own),
        ))
    return rows


def _go_module(root: Path, cwd: str) -> str:
    here = (root / cwd).resolve() if cwd else root.resolve()
    top = root.resolve()
    while True:
        gomod = here / "go.mod"
        if gomod.is_file():
            for line in gomod.read_text(encoding="utf-8-sig").splitlines():
                stripped = line.strip()
                if stripped.startswith("module "):
                    return stripped.split()[1].strip('"')
        if here == top or here.parent == here:
            return ""
        here = here.parent


def _lcov_rows(artifact: Path, prefix: str,
               spans: list[tuple[str, int, int]]) -> list[counts_table.Counts]:
    text = "\n".join(
        f"SF:{line[5:]}" if line.startswith("SF:./") else line
        for line in artifact.read_text(encoding="utf-8-sig").splitlines()
    )
    if not prefix:
        return counts_table.lcov_rows(text, spans)
    head = prefix + "/"
    rel_spans = [(p[len(head):], s, e) for p, s, e in spans if p.startswith(head)]
    return [counts_table.Counts(head + c.path, c.name, c.start, c.end, c.arms, c.arms_taken,
                                c.stmts, c.stmts_run, c.invoked)
            for c in counts_table.lcov_rows(text, rel_spans)]


def _jacoco_rows(artifact: Path, prefix: str,
                 spans: list[tuple[str, int, int]]) -> list[counts_table.Counts]:
    data = artifact.read_bytes()
    if prefix:
        return counts_table.jacoco_rows(data, prefix, spans)
    prefixed = [(f"./{p}", s, e) for p, s, e in spans]
    return [counts_table.Counts(c.path[2:], c.name, c.start, c.end, c.arms, c.arms_taken,
                                c.stmts, c.stmts_run, c.invoked)
            for c in counts_table.jacoco_rows(data, ".", prefixed)]


def _coverprofile_rows(root: Path, lane: dict, artifact: Path,
                       spans: list[tuple[str, int, int]]) -> list[counts_table.Counts]:
    cwd = lane.get("cwd", "").strip("/")
    module = _go_module(root, cwd)
    text = artifact.read_text(encoding="utf-8-sig")
    if cwd:
        return counts_table.coverprofile_rows(text, module, cwd, spans)
    prefixed = [(f"./{p}", s, e) for p, s, e in spans]
    return [counts_table.Counts(c.path[2:], c.name, c.start, c.end, c.arms, c.arms_taken,
                                c.stmts, c.stmts_run, c.invoked)
            for c in counts_table.coverprofile_rows(text, module, ".", prefixed)]


def _evidence_lane_rows(root: Path, lane: dict,
                        spans: list[tuple[str, int, int]]) -> list[counts_table.Counts]:
    artifact = root / lane["artifact"]
    if not artifact.is_file():
        return []
    parser = lane.get("parser")
    prefix = lane.get("path_prefix", "").strip("/")
    if parser == "lcov":
        raw = _lcov_rows(artifact, prefix, spans)
    elif parser == "cobertura":
        raw = _cobertura_rows(artifact.read_bytes(), prefix, spans)
    elif parser == "jacoco":
        raw = _jacoco_rows(artifact, prefix, spans)
    elif parser == "coverprofile":
        raw = _coverprofile_rows(root, lane, artifact, spans)
    else:
        return []
    return [c for c in raw if c.arms or c.stmts]


def counts_by_start(root: Path) -> dict[tuple[str, int], list[counts_table.Counts]]:
    """{(path, start): [Counts, ...]} from every producer-record lane's artifact on disk."""
    found: dict[tuple[str, int], list[counts_table.Counts]] = {}
    for lane in _config(root).get("lane", ()):
        for row in _lane_rows(root, lane):
            found.setdefault((row.path, row.start), []).append(row)
    return found


def counts_by_span(root: Path, rows: list[dict],
                   joinable: set[str]) -> dict[tuple[str, int, int], list[counts_table.Counts]]:
    """{(path, start, end): [Counts, ...]} from every evidence-join lane's artifact on disk."""
    found: dict[tuple[str, int, int], list[counts_table.Counts]] = {}
    for lane in _config(root).get("lane", ()):
        if lane.get("parser") not in _EVIDENCE_PARSERS:
            continue
        scopes = set(lane.get("scopes", ())) & joinable
        spans = sorted({(row["path"], int(row["start"]), int(row["end"]))
                        for row in rows if row["scope"] in scopes})
        for row in _evidence_lane_rows(root, lane, spans):
            found.setdefault((row.path, row.start, row.end), []).append(row)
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
    producer_counts = counts_by_start(root)
    joined_counts = counts_by_span(root, rows, joinable)
    expected: list[str] = []
    for row in rows:
        if row["scope"] not in joinable or _is_floored(row, shared):
            expected.append("")
            continue
        start, end = int(row["start"]), int(row["end"])
        candidates = [
            *producer_counts.get((row["path"], start), ()),
            *joined_counts.get((row["path"], start, end), ()),
        ]
        expected.append(criterion_from_counts(_best(candidates)) if candidates else "")
    return expected
