"""A held-out run sits in the store and no agent reader picks it.

A harness runs a held-out lane into a run of kind `held_out`. `crapkit runs` and
`runs prune` list it; worklist, verify, explain, trend and every baseline pick
read `list_runs()`, which leaves it out, so none of them can tell it was written.
"""
import ast
import json
import shutil
import sqlite3
from pathlib import Path

import pytest

from cli_inproc_repo import (add_knotty, commit_all, git, repo,  # noqa: F401
                             seed_artifacts, template_repo)

from crapkit import mcp_server
from crapkit.cli import main
from crapkit.score import ScoredRow
from crapkit.store import (SnapshotStore, default_baseline, is_rowful, is_trusted,
                           pick_baseline, rowful_runs, trusted_runs, untrusted_reason)

import crapkit.store as store_module

LANES = {"unit": {}}


def scored(cov: float) -> list[ScoredRow]:
    return [ScoredRow("src", "src/a.ts", "f( x )", 1, 9, 7, 5, 5, 8, 1, 2,
                      cov, "measured", 7 * 7 * (1 - cov) ** 3 + 7, "add-tests")]


# kind, verdict, lanes, rows, then what the store answers for it:
# is_trusted, is_rowful, in list_runs(), in list_runs(held_out=True)
KINDS = {
    "coverage": ("coverage", None, LANES, True, True, True),
    "verify passed": ("verify", True, LANES, True, True, True),
    "verify failed": ("verify", False, LANES, False, True, True),
    "verify with no verdict": ("verify", None, LANES, False, True, True),
    "hook": ("hook", None, {}, False, False, True),
    "partial": ("partial", None, LANES, False, True, True),
    "inventory": ("inventory", None, {}, False, True, True),
    "legacy with lanes": ("legacy", None, LANES, True, True, True),
    "legacy without lanes": ("legacy", None, {}, False, True, True),
    "held_out": ("held_out", None, LANES, False, False, False),
}


def write(store: SnapshotStore, kind: str, verdict: bool | None = None,
          lanes: dict = LANES, cov: float = 0.5) -> int:
    rows = [] if kind == "hook" else scored(cov)
    rid = store.write_run(commit="c0ffee", tool_versions={}, rows=rows, lanes=lanes, kind=kind)
    if verdict is not None:
        store.set_verdict_ok(rid, verdict, findings=int(not verdict))
    return rid


@pytest.mark.parametrize("name", sorted(KINDS))
def test_each_kind_reads_the_same_through_both_predicates_and_both_listings(tmp_path, name):
    kind, verdict, lanes, trusted, rowful, visible = KINDS[name]
    store = SnapshotStore(tmp_path / "crap.sqlite")
    rid = write(store, kind, verdict, lanes)

    (run,) = store.list_runs(held_out=True)
    assert (run["id"], run["kind"]) == (rid, kind)
    assert (is_trusted(run), is_rowful(run)) == (trusted, rowful)
    assert ([r["id"] for r in store.list_runs()] == [rid]) is visible


@pytest.mark.parametrize("name,reason", [
    ("verify failed", "a failed verify"),
    ("verify with no verdict", "a verify with no verdict"),
    ("hook", "a hook run"),
    ("partial", "a partial run (a lane subset, or a lane that failed)"),
    ("inventory", "an inventory run (no coverage was measured)"),
    ("legacy without lanes", "a legacy run that measured no lanes"),
    ("held_out", "a held-out run (a lane agents never see)"),
])
def test_each_untrusted_kind_says_why(tmp_path, name, reason):
    """A trusted run never reaches untrusted_reason, so only the untrusted rows ask."""
    kind, verdict, lanes, *_ = KINDS[name]
    store = SnapshotStore(tmp_path / "crap.sqlite")
    write(store, kind, verdict, lanes)

    (run,) = store.list_runs(held_out=True)
    assert untrusted_reason(run) == reason


def readers(store: SnapshotStore) -> tuple:
    """Every store answer a held-out run could move."""
    return (default_baseline(store), pick_baseline(store.list_runs()), trusted_runs(store),
            rowful_runs(store), store.history_totals(target=6),
            store.function_history("src/a.ts", "f( x )"), store.latest_run(commit="c0ffee"))


def test_a_held_out_run_after_a_trusted_one_moves_no_reader(tmp_path):
    """Run 2 scores the function run 1 scored, at another coverage, on the same
    commit: every reader answers what it answered before run 2 was written."""
    store = SnapshotStore(tmp_path / "crap.sqlite")
    trusted = write(store, "coverage", cov=0.5)
    before = readers(store)

    held = write(store, "held_out", cov=1.0)

    assert readers(store) == before
    assert before[0]["id"] == trusted
    assert [r["id"] for r in store.list_runs(held_out=True)] == [trusted, held]


def test_a_function_only_a_held_out_run_scored_has_no_name_to_explain(tmp_path):
    """explain matches NAME against long_names: a name only a held-out run
    scored would print a function no agent-visible run holds."""
    store = SnapshotStore(tmp_path / "crap.sqlite")
    write(store, "coverage")
    store.write_run(commit="c0ffee", tool_versions={}, lanes=LANES, kind="held_out",
                    rows=[*scored(1.0), scored(1.0)[0]._replace(long_name="g( y )", start=11)])

    assert store.long_names("src/a.ts") == ["f( x )"]


def _strings_naming(tree: ast.Module, word: str) -> set[str]:
    """The top-level def or assignment holding each non-docstring string that names WORD."""
    owners = set()
    for node in tree.body:
        docs = {id(n.body[0].value) for n in ast.walk(node)
                if isinstance(n, (ast.FunctionDef, ast.ClassDef)) and ast.get_docstring(n)}
        hits = [n for n in ast.walk(node) if isinstance(n, ast.Constant)
                and isinstance(n.value, str) and word in n.value and id(n) not in docs]
        if hits:
            owners.add(_name_of(node))
    return owners


def _name_of(node: ast.stmt) -> str:
    if isinstance(node, ast.Assign):
        return node.targets[0].id
    return node.name


def _methods_reading(tree: ast.Module, name: str) -> set[str]:
    (cls,) = [n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "SnapshotStore"]
    return {fn.name for fn in cls.body if isinstance(fn, ast.FunctionDef)
            and any(isinstance(n, ast.Name) and n.id == name for n in ast.walk(fn))}


def test_the_store_names_the_kind_in_one_sql_rule_two_predicates_and_the_reasons():
    tree = ast.parse(Path(store_module.__file__).read_text(encoding="utf-8"))

    owners = _strings_naming(tree, "held_out")

    (rule,) = owners - {"is_trusted", "is_rowful", "_UNTRUSTED_KINDS"}
    assert owners == {rule, "is_trusted", "is_rowful", "_UNTRUSTED_KINDS"}
    assert _methods_reading(tree, rule) == {"list_runs", "function_history", "latest_run",
                                            "long_names"}


def test_writing_a_held_out_run_changes_no_schema(tmp_path):
    """No migration: 0.8.x opens the same tables and reads the kind as untrusted."""
    db = tmp_path / "crap.sqlite"
    write(SnapshotStore(db), "coverage")
    shape = _schema(db)

    write(SnapshotStore(db), "held_out")

    assert _schema(db) == shape


def _schema(db: Path) -> tuple:
    conn = sqlite3.connect(db)
    try:
        return (conn.execute("PRAGMA user_version").fetchone(),
                sorted(conn.execute("SELECT name, sql FROM sqlite_master")))
    finally:
        conn.close()


# --- the CLI seam ---------------------------------------------------------------

def run(argv: list[str], repo: Path, capsys) -> tuple[int, str, str]:
    code = main([*argv, "--repo", str(repo)])
    out = capsys.readouterr()
    return code, out.out, out.err


def store_of(repo: Path) -> SnapshotStore:
    return SnapshotStore(repo / ".crapkit" / "crap.sqlite")


def hold_out(repo: Path) -> int:
    """A held-out run of the newest run's rows, every one at full coverage."""
    store = store_of(repo)
    newest = store.list_runs()[-1]
    rows = [r._replace(cov=1.0, crap=float(r.ccn)) for r in store.read_scored(newest["id"])]
    return store.write_run(commit=newest["commit"], tool_versions=newest["tool_versions"],
                           rows=rows, lanes=newest["lanes"], kind="held_out")


def coverage(repo: Path, capsys) -> None:
    seed_artifacts(repo)
    assert run(["coverage", "--reuse-artifacts"], repo, capsys)[0] == 0


@pytest.fixture()
def measured(repo, capsys):
    """A repo whose committed knotty function a trusted coverage run scored."""
    add_knotty(repo)
    commit_all(repo, "knotty")
    coverage(repo, capsys)
    return repo


def run_fields() -> dict:
    """One run's fields as MCP list_runs serves them in outputSchema, the
    declaration `runs --json` prints against."""
    (tool,) = [t for t in mcp_server.tool_listing() if t["name"] == "list_runs"]
    return tool["outputSchema"]["properties"]["runs"]["items"]["properties"]


def test_runs_json_lists_a_held_out_run_by_its_kind(measured, capsys):
    held = hold_out(measured)

    code, out, _ = run(["runs", "--json"], measured, capsys)

    assert code == 0
    listed = {r["id"]: r for r in json.loads(out)["runs"]}
    assert listed[held]["kind"] == "held_out"
    assert listed[held]["baseline"] is False
    assert sorted(listed) == [1, held]
    # A client that validates structuredContent drops the answer over one value
    # outside a closed enum, so every listed value must sit inside its field's.
    fields = run_fields()
    refused = [(r["id"], key, value) for r in listed.values() for key, value in r.items()
               if value not in fields[key].get("enum", (value,))]
    assert refused == []


def test_naming_a_held_out_run_as_baseline_reads_as_an_id_the_store_lacks(measured, tmp_path,
                                                                          capsys):
    """The refusal must not confirm that the run exists."""
    twin = shutil.copytree(measured, tmp_path / "twin")
    held = hold_out(twin)
    argv = ["verify", "--reuse-artifacts", "--baseline", str(held), "--json"]

    absent = run(argv, measured, capsys)
    named = run(argv, twin, capsys)

    assert named == absent
    assert absent[0] != 0
    assert f"no run {held} in the store" in absent[1] + absent[2]


RUN_ID_KEYS = ("run_id", "baseline_run")


def by_position(payload: dict, store: SnapshotStore) -> dict:
    """PAYLOAD with each run id replaced by its position among list_runs()."""
    position = {r["id"]: i for i, r in enumerate(store.list_runs())}
    return {k: position[v] if k in RUN_ID_KEYS and v is not None else v
            for k, v in payload.items()}


def run_ids(payload: dict) -> set:
    return {payload[k] for k in RUN_ID_KEYS if k in payload}


def test_worklist_and_verify_print_the_same_with_and_without_held_out_runs(measured, tmp_path,
                                                                           capsys):
    """One repo, copied after its first coverage run so both sides share commits:
    the twin takes a held-out run before and after its second coverage run."""
    twin = shutil.copytree(measured, tmp_path / "twin")
    held = {hold_out(twin)}
    for side in (measured, twin):
        coverage(side, capsys)
    held.add(hold_out(twin))

    printed = {}
    for side in (measured, twin):
        _, worklist, _ = run(["worklist", "--json"], side, capsys)
        add_knotty(side, "web/ui.ts")
        seed_artifacts(side)
        code, verify, _ = run(["verify", "--reuse-artifacts", "--json"], side, capsys)
        printed[side] = (json.loads(worklist), code, json.loads(verify))

    (plain_wl, plain_code, plain_verify), (twin_wl, twin_code, twin_verify) = printed.values()
    assert plain_wl["active"], "the comparison needs a ranked function"
    assert plain_verify["findings"], "the comparison needs a finding"
    assert by_position(twin_wl, store_of(twin)) == by_position(plain_wl, store_of(measured))
    assert twin_code == plain_code
    assert by_position(twin_verify, store_of(twin)) == by_position(plain_verify,
                                                                   store_of(measured))
    assert not (run_ids(twin_wl) | run_ids(twin_verify)) & held
