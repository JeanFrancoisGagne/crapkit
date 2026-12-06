"""The five coverage flag names live once in keys.FLAGS (re-exported by score).

Every payload enum, invariant set and coverage summary reads the names from
there, and store._FLAG_CODES maps each name to its fixed integer code so stored
bytes never move. This test guards that single declaration and pins the code
order, enum nullability and summary formatting.
"""
from __future__ import annotations

import ast
from contextlib import closing
import sqlite3

import pytest

from accuracy.kit import source_tree
from crapkit import agent_fields, invariants, keys, score, store
from crapkit.cli.scoring import _bucket_text, _flag_counts

_CONTAINERS = (ast.Tuple, ast.List, ast.Set, ast.Dict)
_EXPECTED_FLAGS = ("measured", "untested", "excluded", "no-lane", "cc-only")
_EXPECTED_CODES = {"measured": 1, "untested": 2, "no-lane": 3, "cc-only": 4, "excluded": 5}


def _allowed_nodes(rel: str, tree: ast.Module) -> set[int]:
    """The one container literal each owning module may spell: keys.FLAGS and store._FLAG_CODES."""
    target_rule = {"keys.py": ("FLAGS", ast.Tuple), "store.py": ("_FLAG_CODES", ast.Dict)}.get(rel)
    if target_rule is None:
        return set()
    allowed_name, allowed_type = target_rule
    ids: set[int] = set()
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
            target = stmt.targets[0]
            if (isinstance(target, ast.Name) and target.id == allowed_name
                    and isinstance(stmt.value, allowed_type)):
                ids.add(id(stmt.value))
        elif (isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name)
              and stmt.target.id == allowed_name and isinstance(stmt.value, allowed_type)):
            ids.add(id(stmt.value))
    return ids


def _string_constants(node: ast.AST) -> set[str]:
    return {child.value for child in ast.walk(node)
            if isinstance(child, ast.Constant) and isinstance(child.value, str)}


def _has_matching_child(node: ast.AST, flag_set: frozenset[str], allowed: set[int]) -> bool:
    for child in ast.iter_child_nodes(node):
        for descendant in ast.walk(child):
            if (isinstance(descendant, _CONTAINERS) and id(descendant) not in allowed
                    and flag_set <= _string_constants(descendant)):
                return True
    return False


def _flag_literal_sites(rel: str, text: str, flag_set: frozenset[str]) -> list[str]:
    """Every innermost container literal holding all five flag names outside allowed bindings."""
    tree = ast.parse(text)
    allowed = _allowed_nodes(rel, tree)
    hits: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, _CONTAINERS) or id(node) in allowed:
            continue
        if flag_set <= _string_constants(node) and not _has_matching_child(node, flag_set, allowed):
            hits.append(f"{rel}:{node.lineno}")
    return sorted(hits, key=lambda site: int(site.rsplit(":", 1)[1]))


def _all_flag_literal_sites(flag_set: frozenset[str]) -> list[str]:
    src = source_tree.root()
    hits: list[str] = []
    for path in sorted(src.rglob("*.py")):
        rel = path.relative_to(src).as_posix()
        hits.extend(_flag_literal_sites(rel, path.read_text(encoding="utf-8"), flag_set))
    return hits


def _scored_row(name: str, flag: str, start: int) -> score.ScoredRow:
    cov = 0.5 if flag == "measured" else 0.0
    crap = score.flagged_crap(2, cov, flag)
    return score.ScoredRow(
        "src", "src/a.py", name, start, start + 3, 2, 2, 2, 3, 0, 0,
        cov, flag, crap, "ok", 0, 1, 0,
    )


def test_no_other_module_declares_all_five_flag_names():
    flag_set = frozenset(getattr(score, "FLAGS", _EXPECTED_FLAGS))
    assert _all_flag_literal_sites(flag_set) == []


@pytest.mark.parametrize(("module", "snippet"), [
    ("score.py", 'X = ("measured", "untested", "excluded", "no-lane", "cc-only")\n'),
    ("store.py", '_OTHER = {"measured": 1, "untested": 2, "no-lane": 3, "cc-only": 4, "excluded": 5}\n'),
    ("agent_fields.py", 'X = ["measured", "untested", "excluded", "no-lane", "cc-only"]\n'),
    ("invariants.py", 'X = {"measured", "untested", "excluded", "no-lane", "cc-only"}\n'),
    ("cli/scoring.py", 'X = {"a": ("measured", "untested"), "b": ["excluded", "no-lane", "cc-only"]}\n'),
    ("keys.py", 'FLAGS = ("measured", "untested", "excluded", "no-lane", "cc-only")\n'
                'EXTRA = ("measured", "untested", "excluded", "no-lane", "cc-only")\n'),
])
def test_guard_catches_every_literal_shape_outside_allowed_bindings(module, snippet):
    flag_set = frozenset(score.FLAGS)
    assert _flag_literal_sites(module, snippet, flag_set) != []


def test_canonical_flags_reexport_invariants_unjoined_and_store_codes():
    assert keys.FLAGS == _EXPECTED_FLAGS
    assert score.FLAGS is keys.FLAGS
    assert invariants.FLAGS == frozenset(score.FLAGS)
    assert set(score.UNJOINED) <= set(score.FLAGS)
    assert store._FLAG_CODES == _EXPECTED_CODES
    assert set(store._FLAG_CODES) == set(score.FLAGS)
    assert store._CODE_SEEDS["flags"] == ("measured", "untested", "no-lane", "cc-only", "excluded")


def test_payload_flag_enums_follow_score_flags_and_nullability():
    payloads = agent_fields.PAYLOADS
    non_null = [
        payloads["next-item"]["item"]["properties"]["flag"]["enum"],
        payloads["brief --json"]["scored"]["properties"]["flag"]["enum"],
        payloads["rescore --gate --json"]["functions"]["items"]["properties"]["flag"]["enum"],
    ]
    nullable = [
        payloads["worklist --json"]["active"]["items"]["properties"]["flag"]["enum"],
        payloads["explain --json"]["functions"]["items"]["properties"]["history"]["items"]["properties"]["flag"]["enum"],
    ]
    for enum in non_null:
        assert enum == score.FLAGS
        assert None not in enum
    for enum in nullable:
        assert enum == (*score.FLAGS, None)
        assert enum[-1] is None


def test_base_store_opens_current_without_prepare_and_reads_all_flags(tmp_path, monkeypatch):
    db = tmp_path / "crap.sqlite"
    rows = [_scored_row(f"f{i}()", flag, i * 10 + 1) for i, flag in enumerate(score.FLAGS)]
    with closing(store.SnapshotStore(db)) as writer:
        run_id = writer.write_run(commit="a" * 40, tool_versions={"crapkit": "0.9.0"}, rows=rows)

    with closing(sqlite3.connect(db)) as raw:
        stored_codes = dict(raw.execute("SELECT name, id FROM flags"))
    assert stored_codes == store._FLAG_CODES
    assert stored_codes["excluded"] == 5

    monkeypatch.setattr(
        store.SnapshotStore, "_prepare",
        lambda self: pytest.fail("_prepare should not run on a current base store"),
    )
    with closing(store.SnapshotStore(db)) as reader:
        assert reader._current() is True
        loaded = reader.read_scored(run_id)
    assert [r.flag for r in loaded] == list(score.FLAGS)


def test_store_reads_flag_minted_after_seed_codes(tmp_path):
    db = tmp_path / "crap.sqlite"
    minted = "custom-flag"
    rows = [_scored_row("f0()", "measured", 1), _scored_row("f1()", minted, 11)]
    with closing(store.SnapshotStore(db)) as writer:
        run_id = writer.write_run(commit="b" * 40, tool_versions={"crapkit": "0.9.0"}, rows=rows)

    with closing(sqlite3.connect(db)) as raw:
        stored_codes = dict(raw.execute("SELECT name, id FROM flags"))
    assert stored_codes[minted] > max(store._FLAG_CODES.values())

    with closing(store.SnapshotStore(db)) as reader:
        assert reader._current() is True
        loaded = reader.read_scored(run_id)
    assert [r.flag for r in loaded] == ["measured", minted]


def test_coverage_summary_flag_counts_and_bucket_text_follow_flags():
    rows = [
        _scored_row("f1()", "measured", 1),
        _scored_row("f2()", "measured", 11),
        _scored_row("f3()", "excluded", 21),
        _scored_row("f4()", "no-lane", 31),
    ]
    counts = _flag_counts(rows)
    assert tuple(counts) == score.FLAGS
    assert counts == {"measured": 2, "untested": 0, "excluded": 1, "no-lane": 1, "cc-only": 0}
    summary = {flag.replace("-", "_"): counts[flag] for flag in score.FLAGS}
    assert set(summary) == {"measured", "untested", "excluded", "no_lane", "cc_only"}
    assert _bucket_text(summary) == "2 measured / 1 excluded / 1 no-lane"
