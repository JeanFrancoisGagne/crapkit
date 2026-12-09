"""Every agent JSON payload matches its one declaration in crapkit.agent_fields.

Each command prints its real payload over a real repo, in the states that make
its conditional keys, its list items and its nulls appear. Every key a payload
prints must be declared, every value must carry one of its declared JSON types
(null only where declared), every `_print_json` call under `src/crapkit/cli`
must map to a declared payload, and the MCP tool listing must match its golden.
"""
from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from cli_inproc_repo import (KNOTTY, add_knotty, commit_all, git, repo,  # noqa: F401
                             seed_artifacts, template_repo)

from crapkit import mcp_server
from crapkit.agent_fields import (ADDED, ERROR_OBJECT, FIELDS, MCP_TOOLS, PAYLOADS, VERSION,
                                  AgentField, added_field, output_schema)
from crapkit.cli import main
from crapkit.lane_freshness import _SAY, LineVerdict
from crapkit.ratchet import KEY_VERSION, RatchetEntry
from stamps import marks_in
from name_bytes import NOT_UTF8_NAMES

ROOT = Path(__file__).resolve().parents[2]
TOOL_LISTING_GOLDEN = ROOT / "tests" / "goldens" / "mcp" / "tool_listing.json"
MARKS = "crapkit-ratchet.tsv"
# Unmarked UTF-16 bytes: no reader reads the file, so it scores zero functions.
UNREAD_TS = "export const pick = (x: number) => x;\n".encode("utf-16-le")
# A file a scope takes whose name is not UTF-8: on POSIX byte e9, on NTFS a lone
# surrogate. Every command refuses it with the error object.
UNREADABLE = "src/caf\udce9.ts"
_JSON_TYPES = {"boolean": (bool,), "integer": (int,), "number": (int, float), "string": (str,),
               "array": (list,), "object": (dict,), "null": (type(None),)}


def json_type_ok(value, types: tuple[str, ...]) -> bool:
    """A bool is not a number here, though Python calls it one."""
    if isinstance(value, bool):
        return "boolean" in types
    return any(isinstance(value, _JSON_TYPES[t]) for t in types)


def values_at(payload, key: str) -> list:
    """Every value at KEY: dots walk into objects, `[]` into each array item,
    `*` into every value of a map. An object that lacks the next key
    contributes nothing."""
    values = [payload]
    for part in key.split("."):
        values = _step(values, part)
    return values


def _step(values: list, part: str) -> list:
    if part == "*":
        return [inner for value in values if isinstance(value, dict) for inner in value.values()]
    name = part.removesuffix("[]")
    found = [value[name] for value in values if _holds(value, name)]
    return _spread(found) if part.endswith("[]") else found


def _holds(value, name: str) -> bool:
    return isinstance(value, dict) and name in value


def _spread(lists: list) -> list:
    return [item for value in lists for item in value]


def printed(value, maps: set[str], key: str = ""):
    """(key, value) for everything a payload prints, keyed the way FIELDS keys
    it: a key of an object declared as a map (`KEY.*` in MAPS) reads as `*`."""
    if isinstance(value, dict):
        for name, inner in value.items():
            yield from _entry(_child(key, name, maps), inner, maps)
    elif isinstance(value, list):
        for inner in value:
            yield from _entry(f"{key}[]", inner, maps)


def _entry(key: str, value, maps: set[str]):
    yield key, value
    yield from printed(value, maps, key)


def _child(key: str, name: str, maps: set[str]) -> str:
    if f"{key}.*" in maps:
        return f"{key}.*"
    return f"{key}.{name}" if key else name


def run_json(repo: Path, capsys, *argv: str) -> dict:
    code = main([*argv, "--repo", str(repo)])
    doc = json.loads(capsys.readouterr().out)
    assert doc["schema"] == 2 and doc["status"] in ("ok", "fail", "error") and doc["exit"] == code, (
        argv, code, doc)
    return doc


def _print(out: dict, repo: Path, capsys, name: str, *argv: str) -> None:
    out.setdefault(name, []).append(run_json(repo, capsys, *argv))


def _print_all(out: dict, repo: Path, capsys, commands) -> None:
    for name, argv in commands:
        _print(out, repo, capsys, name, *argv)


def _verify(repo: Path, capsys, *flags: str) -> dict:
    return run_json(repo, capsys, "verify", "--reuse-artifacts", *flags, "--json")


def _write_marks(repo: Path) -> None:
    """A mark above knotty's score, so the verify over it tightens the mark."""
    marks = marks_in(repo, [RatchetEntry("src/app.ts", "knotty ( n )", 80.0)], KEY_VERSION)
    (repo / MARKS).write_text(marks, encoding="utf-8", newline="\n")


# The payloads that rank one run and say whether it still describes the files.
_RANKED = {"worklist --json": ("worklist", "--json"),
           "worklist --batches --json": ("worklist", "--batches", "2", "--json"),
           "next-item": ("next-item",),
           "brief --json": ("brief", "src/app.ts", "knotty", "--json"),
           "brief --batch": ("brief", "--batch", "2")}

# The read commands over the measured run, before anyone claims a function.
_READS = (
    ("coverage --json", ("coverage", "--reuse-artifacts", "--json")),
    ("inventory --json", ("inventory", "--json")),
    *_RANKED.items(),
    ("next-item", ("next-item", "--scope", "web")),
    ("ratchet report --json", ("ratchet", "report", "--json")),
    ("runs --json", ("runs", "--json")),
    ("trend --json", ("trend", "--json")),
    ("explain --json", ("explain", "src/app.ts", "knotty", "--json")),
    ("explain --json", ("explain", "src/app.ts", "knotty", "--history", "--json")),
    ("explain --json", ("explain", "src/app.ts", "knotty", "--tests", "--json")),
    ("rescore --json", ("rescore", "src/app.ts", "--json")),
    ("coupling --json", ("coupling", "--min-support", "1", "--min-confidence", "0.1", "--json")))

# A claim taken, seen from the queue, the claim list and the brief, then handed back.
_CLAIMS = (
    ("next-item", ("next-item", "--top", "2", "--claim")),
    ("next-item", ("next-item",)),
    ("brief --batch", ("brief", "--batch", "2")),
    ("claims --json", ("claims", "--json")),
    ("brief --json", ("brief", "src/app.ts", "knotty", "--json")),
    ("claims release --json", ("claims", "release", "--all", "--json")))

# A changed function over its ceiling: the gate's breach, verify's violation,
# the override that exempts it, and the pair it makes with knotty.
_OVERRIDE = (
    ("rescore --gate --json", ("rescore", "src/app.ts", "--gate", "--json")),
    ("verify --json", ("verify", "--reuse-artifacts", "--json")),
    ("verify --json", ("verify", "--reuse-artifacts", "--override", "a reviewed exemption",
                       "--json")),
    ("overrides --json", ("overrides", "--json")),
    ("duplication --json", ("duplication", "--similarity", "0.3", "--min-lines", "3", "--json")),
    ("brief --json", ("brief", "src/app.ts", "knotty", "--json")))


def _forget_content(repo: Path) -> None:
    """Drop every run's content record and criterion columns: the store 0.8.0
    wrote held none, so `scored_changes` and `criterion` read null."""
    import sqlite3
    from contextlib import closing

    with closing(sqlite3.connect(repo / ".crapkit" / "crap.sqlite")) as db, db:
        db.execute("DELETE FROM run_sources")
        db.execute("UPDATE functions SET cov_reason = NULL, cov_floor = NULL")


def _version_payloads(capsys, monkeypatch, where: Path) -> list[dict]:
    """`--version --json` run from a checkout, an unstamped install, and a
    stamped release build, so `commit`, `dirty` and `released` each print both
    a value and null."""
    from crapkit.cli import parser

    checkout = where / "checkout"
    (checkout / "src" / "crapkit").mkdir(parents=True)
    (checkout / "src" / "crapkit" / "__init__.py").write_text("", encoding="utf-8")
    git(checkout, "init", "-q")
    commit_all(checkout, "a build")
    installed = where / "site-packages" / "crapkit"
    installed.mkdir(parents=True)
    released = where / "release" / "crapkit"
    released.mkdir(parents=True)
    (released / parser._BUILD_STAMP).write_text(
        json.dumps({"commit": "a" * 40, "dirty": False, "release": True,
                    "released": "2026-12-01"}), encoding="utf-8")
    printed = []
    for package in (checkout / "src" / "crapkit", installed, released):
        monkeypatch.setattr(parser, "_package_dir", lambda package=package: package)
        code = main(["--version", "--json"])
        doc = json.loads(capsys.readouterr().out)
        assert (code, doc["schema"], doc["status"], doc["exit"]) == (0, 2, "ok", 0)
        printed.append(doc)
    return printed


def _doctor_payloads(repo: Path, capsys, monkeypatch) -> list[dict]:
    """doctor over the seeded artifacts (with one stamped lane), with lizard
    missing and non-spawn chunking, and with the stamp file unreadable, so
    every nullable doctor field prints null on every OS."""
    from crapkit import resources
    from crapkit.cli import admin
    from crapkit.lanes import write_stamps

    stamps = repo / ".crapkit" / "artifacts.json"
    kept = stamps.read_bytes() if stamps.is_file() else None
    config = (repo / "crapkit.toml").read_bytes()
    unit = b'command = "python -c pass"'  # the unit lane's, the first one the file holds
    (repo / "crapkit.toml").write_bytes(config.replace(unit, b'command = "python -m pytest"', 1))
    write_stamps(repo, {"coverage/unit.json": {"commit": "a" * 40, "lane": "unit", "seconds": 1.5}})
    clean = run_json(repo, capsys, "doctor", "--json")
    with monkeypatch.context() as patched:
        patched.setattr(admin, "_lizard_version", lambda: None)
        # Windows/macOS default to `spawn` (quantum 4 -> 524288); force quantum 1 so the null form prints on every OS.
        patched.setattr(resources, "default_chunks_per_worker", lambda: 1)
        no_lizard = run_json(repo, capsys, "doctor", "--json")
    (repo / "crapkit.toml").write_bytes(config)
    stamps.write_text("not json", encoding="utf-8")
    refused = run_json(repo, capsys, "doctor", "--json")
    stamps.unlink()
    if kept is not None:
        stamps.write_bytes(kept)
    return [clean, no_lizard, refused]


def _mutate_payload(capsys) -> dict:
    """mutate --json as it prints one mutant no test judged and one that survived."""
    from crapkit.cli._shared import _print_json, flush_json
    from crapkit.cli.analyses import _mutation_payload
    from crapkit.mutate import Mutant
    from crapkit.mutate_pool import MutantVerdict

    judged = [Mutant(path="a.py", line=1, op="> -> >=", original="x > 1", mutated="x >= 1"),
              Mutant(path="a.py", line=2, op="== -> !=", original="y == 1", mutated="y != 1")]
    _print_json(_mutation_payload(judged, [MutantVerdict.NO_VERDICT, MutantVerdict.SURVIVED],
                                  ["docs/notes.md"]))
    flush_json(0, False)
    return json.loads(capsys.readouterr().out)


# One line verdict per form its fields print in: git failing (fresh, changed
# and git_error null and a message), files that moved (a list), and fresh (an
# empty list). The seeded artifacts carry no stamp, so every real run prints
# the unstamped form; tests/e2e/test_lane_freshness_json_e2e.py drives each
# state through git.
_VERDICTS = (LineVerdict(None, None, "fatal: bad object", "git_error", "c" * 40),
             LineVerdict(False, ("src/app.ts",), None, "changed", "c" * 40),
             LineVerdict(True, (), None, "fresh", "c" * 40))


def _lane_verdicts(out: dict, repo: Path, capsys, monkeypatch) -> None:
    """coverage --json, verify --json and the ranked payloads under each line
    verdict in _VERDICTS."""
    from crapkit.lane_freshness import Freshness

    for verdict in _VERDICTS:
        with monkeypatch.context() as patched:
            patched.setattr(Freshness, "line_verdict", lambda self, lane, verdict=verdict: verdict)
            _print(out, repo, capsys, "coverage --json", "coverage", "--reuse-artifacts", "--json")
            _print(out, repo, capsys, "verify --json", "verify", "--reuse-artifacts", "--json")
            _print_all(out, repo, capsys, _RANKED.items())


def _gate_and_errors(out: dict, repo: Path, capsys) -> None:
    """rescore with and without the gate over a file the reader refuses, and
    the error object: a name that is not UTF-8, then a function no run holds."""
    _print(out, repo, capsys, "rescore --json", "rescore", "src/app.ts", "--json")
    (repo / "src" / "b.ts").write_bytes(UNREAD_TS)
    _print(out, repo, capsys, "rescore --gate --json",
           "rescore", "src/app.ts", "src/b.ts", "--gate", "--json")
    (repo / UNREADABLE).write_bytes(UNREAD_TS)
    _print(out, repo, capsys, ERROR_OBJECT, "rescore", "--gate", "--json", UNREADABLE)
    verdict = mcp_server._call_tool(repo, "check_gate", {"path": UNREADABLE})
    assert verdict["isError"] is False, verdict["content"][0]["text"][-600:]
    body = dict(verdict["structuredContent"])
    body.pop("truncated", None)
    out.setdefault("rescore --gate --json", []).append(body)
    (repo / UNREADABLE).unlink()
    _print(out, repo, capsys, ERROR_OBJECT, "brief", "src/app.ts", "nosuch", "--json")
    commit_all(repo, "an unread file")


def _verifies(out: dict, repo: Path, capsys) -> None:
    """verify with no marks anywhere, over its marks file, and with that file
    deleted, so every nullable field prints both forms; the report reads the
    committed marks between. The file the reader refuses fails the first
    verify and is gone from the second, which passes and tightens the mark."""
    verify = [_verify(repo, capsys)]
    (repo / "src" / "b.ts").unlink()
    _write_marks(repo)
    commit_all(repo, "marks")
    verify.append(_verify(repo, capsys))
    _print(out, repo, capsys, "ratchet report --json", "ratchet", "report", "--json")
    (repo / MARKS).unlink()
    verify.append(_verify(repo, capsys))
    out["verify --json"] = verify


def _verify_stop(out: dict, repo: Path, capsys) -> None:
    """verify --json at the claimed-name stop: a file a scope takes whose name
    is not UTF-8 in the index and nowhere on disk, which every OS can hold. The
    payload is a verify payload with run_id null; the name leaves the index after."""
    import subprocess

    name = UNREADABLE.encode("utf-8", "surrogateescape")
    blob = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=repo, input=UNREAD_TS,
                          capture_output=True, check=True).stdout.strip()
    subprocess.run(["git", "update-index", "--add", "-z", "--index-info"], cwd=repo,
                   input=b"100644 " + blob + b"\t" + name + b"\0", capture_output=True, check=True)
    out["verify --json"].append(_verify(repo, capsys))
    subprocess.run(["git", "update-index", "--force-remove", "-z", "--stdin"], cwd=repo, input=name + b"\0",
                   capture_output=True, check=True)


def _every_kind_payload(capsys) -> dict:
    """verify --json's verdict part holding one finding of every kind, past a
    diff-coverage ceiling, so each kind's findings item and the ceiling's
    integer print: a run over one repo reaches a few kinds at a time."""
    from crapkit.cli._shared import _print_json, flush_json
    from crapkit.cli.verifying import _verify_result
    from crapkit.gate import Unread, UnreadableName
    from crapkit.verify import (AddedMark, Carried, Crossing, GateViolation, RatchetRegression,
                                Suppression, Verdict, settle_verdict, with_diff_coverage)

    gate = GateViolation("src/app.ts", "knotty ( n )", 21, 8, 0.25, 34.75, "decompose", True, "knotty ( n )")
    unmeasured_gate = gate._replace(start=35, cov=None)
    refused = gate._replace(start=40, mark_ambiguity=TWIN_REFUSAL)
    crossing = Crossing("src/app.ts", "knotty ( n )", "knotty ( n )", 21, 4.0, 12.0, 4, 0.25, None, "unit")
    verdict = settle_verdict(Verdict.passing()._replace(
        claimed_names=(UnreadableName(UNREADABLE, "src", True),),
        gate_violations=[gate, unmeasured_gate],
        unread_files=(Unread("src/b.ts", "src/b.ts:1: arrow refused", True),),
        ratchet_regressions=[RatchetRegression("src/app.ts", "dispatch ( kind )", 9.0, 12.5)],
        crossings=(crossing,),
        new_failures=["tests/t.py::test_a"], overridden=(refused,),
        carried=(Carried("src/app.ts", "knotty ( n , m )", "knotty ( n , m )", "knotty ( n )", 34.75,
                         True),),
        suppressions=(Suppression("src/app.ts", 23, "/* c8 ignore next */", "  /* c8 ignore next */",
                                  None, True),
                      Suppression("pyproject.toml", None, "added", "src/app.ts",
                                  "pyproject.toml [tool.coverage.run] omit", False)),
        added_marks=(AddedMark("src/app.ts", "knotty ( n )", "knotty ( n )", 34.75, False, None,
                               True),)))
    lines = [("src/app.ts", 22)]
    verdict = with_diff_coverage(verdict, lines, 0, {"src/app.ts"})
    _print_json(_verify_result(verdict, 7, {"id": 1, "commit": "a" * 40}, "a" * 40, {"src/app.ts": [(21, 30)]},
                               lines, 0, 0, {"src/app.ts"}))
    flush_json(0, False)
    return json.loads(capsys.readouterr().out)


TWIN_REFUSAL = ('src/twin.py: no mark carries to "rank( x , y = 1 )", "rank( x , y = 1 )#2" under '
                'the name rank: twins never carry a mark')


def _carried_gate_payload(capsys) -> dict:
    """rescore --gate --json's gate block over a mark carried through a signature
    edit and over twins the carry refuses: a run over one repo prints neither."""
    from crapkit.cli._shared import _print_json, flush_json
    from crapkit.cli.scoring import _gate_breaches, _gate_changes, gate_block
    from crapkit.gate import judge
    from crapkit.keys import MarkIndex
    from crapkit.score import ScoredRow

    def row(path: str, name: str, start: int) -> ScoredRow:
        return ScoredRow("src", path, name, start, start + 5, 7, 7, 7, 12, 2, 1, 1.0, "measured", 7.0,
                         "decompose")

    rows = [row("src/calc.py", "classify( a , b , c = None )", 10),
            row("src/twin.py", "rank( x , y = 1 )", 10), row("src/twin.py", "rank( x , y = 1 )", 40)]
    marks = MarkIndex([RatchetEntry("src/calc.py", "classify( a , b )", 7.0),
                       RatchetEntry("src/twin.py", "rank( x )", 7.0)])
    changes = _gate_changes(rows, {}, {r.path for r in rows}, {})
    result = judge(changes, lambda scope: 6, lambda: marks)
    ceilings = {r.path: 6 for r in rows}
    _print_json({"gate": gate_block(result, ceilings, _gate_breaches(result, rows))})
    flush_json(0, False)
    return json.loads(capsys.readouterr().out)


def _carried(out: dict, repo: Path, capsys) -> None:
    """brief and explain over a mark whose key `knotty ( m )` left src/app.ts,
    which keys.resolve carries to `knotty ( n )`, so carried_from prints a key;
    the marks file is gone after."""
    marks = marks_in(repo, [RatchetEntry("src/app.ts", "knotty ( m )", 80.0)], KEY_VERSION)
    (repo / MARKS).write_text(marks, encoding="utf-8", newline="\n")
    _print_all(out, repo, capsys, (("brief --json", ("brief", "src/app.ts", "knotty", "--json")),
                                   ("explain --json", ("explain", "src/app.ts", "knotty", "--json")),
                                   ("worklist --json", ("worklist", "--json"))))
    (repo / MARKS).unlink()


def _override(out: dict, repo: Path, capsys) -> None:
    with open(repo / "src" / "app.ts", "a", encoding="utf-8", newline="\n") as fh:
        fh.write(KNOTTY.replace("knotty", "knottier"))
    _print_all(out, repo, capsys, _OVERRIDE)


def _empty_scope(out: dict, repo: Path, capsys) -> None:
    """inventory over a scope that claims no file, so `empty_scopes` holds one."""
    with open(repo / "crapkit.toml", "a", encoding="utf-8", newline="\n") as fh:
        fh.write('\n[[scope]]\nname = "gone"\npaths = ["gone"]\nlanguages = ["typescript"]\n')
    _print(out, repo, capsys, "inventory --json", "inventory", "--json")


def _record_fields(out: dict, repo: Path, capsys) -> None:
    """Capture ranked payloads while the latest run carries typed extender fields."""
    from crapkit.keys import lookup
    from crapkit.store import SnapshotStore, default_baseline

    store = SnapshotStore(repo / ".crapkit" / "crap.sqlite")
    latest = default_baseline(store)["id"]
    rows = store.read_scored(latest)
    values = {
        lookup(r): {
            "acme.count": idx,
            "acme.ratio": idx + 0.5,
            "acme.tag": f"r{idx}",
            "acme.flag": idx % 2 == 0,
            "acme.note": None,
        }
        for idx, r in enumerate(rows)
    }
    kinds = {"acme.count": "int", "acme.ratio": "float", "acme.tag": "str",
             "acme.flag": "bool", "acme.note": "str"}
    store.write_fields(latest, values, kinds=kinds)
    try:
        _print_all(out, repo, capsys, (*_RANKED.items(), ("next-item", ("next-item", "--top", "2"))))
    finally:
        with store._conn:
            store._conn.execute("DELETE FROM row_fields WHERE run_id = ?", (latest,))
            store._conn.execute("DELETE FROM field_names")


def _extra_null_payloads(out: dict, repo: Path, capsys) -> None:
    """Isolated repo copy that exercises the remaining declared-null states:
    doctor before any run, an inventory-only run with a dormant file, a no-lane
    optional scope, an expired/legacy claim, an uncommitted explain, a counted
    junit, and an empty coverage run."""
    import sqlite3
    from contextlib import closing

    add_knotty(repo)
    commit_all(repo, "knotty")
    seed_artifacts(repo)

    # 1) doctor before any run -> newest_run: null.
    _print(out, repo, capsys, "doctor --json", "doctor", "--json")

    # 2) Add a dormant file (committed 2020) and an optional no-lane scope, then
    #    inventory so worklist / batches print inventory nulls and dormant nulls.
    (repo / "src" / "old.ts").write_text(KNOTTY.replace("knotty", "dormant_fn"), encoding="utf-8",
                                         newline="\n")
    git(repo, "add", "src/old.ts")
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_AUTHOR_DATE", "GIT_COMMITTER_DATE")}
    env["GIT_AUTHOR_DATE"] = "2020-01-01T00:00:00Z"
    env["GIT_COMMITTER_DATE"] = "2020-01-01T00:00:00Z"
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false",
         "commit", "-qm", "old dormant"],
        cwd=repo, check=True, env=env,
    )
    toml = repo / "crapkit.toml"
    toml.write_text(
        toml.read_text(encoding="utf-8") + '\n[[scope]]\nname = "opt"\npaths = ["opt"]\n'
        'languages = ["typescript"]\ncoverage_optional = true\n',
        encoding="utf-8", newline="\n",
    )
    (repo / "opt").mkdir(exist_ok=True)
    (repo / "opt" / "m.ts").write_text(KNOTTY.replace("knotty", "unmeasured_fn"), encoding="utf-8",
                                       newline="\n")
    commit_all(repo, "dormant and optional no-lane scope")
    _print(out, repo, capsys, "inventory --json", "inventory", "--json")
    _print(out, repo, capsys, "worklist --json", "worklist", "--json")
    _print(out, repo, capsys, "worklist --batches --json", "worklist", "--batches", "2", "--json")

    # 3) Score once so unmeasured/dormant briefs, next-item, and rescore print their nulls.
    _print(out, repo, capsys, "coverage --json", "coverage", "--reuse-artifacts", "--json")
    _print(out, repo, capsys, "trend --json", "trend", "--json")
    _record_fields(out, repo, capsys)
    _print(out, repo, capsys, "next-item", "next-item", "--scope", "opt")
    _print(out, repo, capsys, "next-item", "next-item", "--scope", "opt", "--top", "2")
    _print(out, repo, capsys, "brief --json", "brief", "opt/m.ts", "unmeasured_fn", "--json")
    _print(out, repo, capsys, "brief --json", "brief", "src/old.ts", "dormant_fn", "--json")
    _print(out, repo, capsys, "brief --batch", "brief", "--batch", "5")
    before_step = toml.read_text(encoding="utf-8")
    toml.write_text(
        before_step + '\n[crapkit.step_coverage]\nsrc = "python -c pass"\n',
        encoding="utf-8", newline="\n",
    )
    _print(out, repo, capsys, "brief --json", "brief", "src/app.ts", "knotty", "--json")
    _print(out, repo, capsys, "brief --batch", "brief", "--batch", "5")
    toml.write_text(
        before_step.replace(
            'name = "src"\n',
            'name = "src"\nccn_max = 10\ncoverage_min = 50\ncrap_goal = 3\nccn_goal = 3\ncoverage_goal = 90\n',
            1,
        ),
        encoding="utf-8", newline="\n",
    )
    _print(out, repo, capsys, "coverage --json", "coverage", "--reuse-artifacts", "--json")
    _print(out, repo, capsys, "trend --json", "trend", "--json")
    _print(out, repo, capsys, "worklist --json", "worklist", "--json")
    _print(out, repo, capsys, "worklist --batches --json", "worklist", "--batches", "2", "--json")
    _print(out, repo, capsys, "next-item", "next-item", "--top", "2")
    _print(out, repo, capsys, "brief --json", "brief", "src/app.ts", "knotty", "--json")
    _print(out, repo, capsys, "brief --batch", "brief", "--batch", "5")
    toml.write_text(before_step, encoding="utf-8", newline="\n")
    _print(out, repo, capsys, "rescore --json", "rescore", "opt/m.ts", "--json")

    # 4) Legacy claim (handle=None) -> claims --json prints claims[].handle: null.
    with closing(sqlite3.connect(repo / ".crapkit" / "crap.sqlite")) as db, db:
        db.execute(
            "INSERT INTO attempts (path, long_name, commit_sha, created_at, closed_at, handle, "
            "key_name, key_version) VALUES (?, ?, ?, ?, NULL, NULL, ?, ?)",
            ("src/app.ts", "knotty ( n )", "a" * 40, "2099-01-01T00:00:00Z", "knotty ( n )",
             KEY_VERSION),
        )
    _print(out, repo, capsys, "claims --json", "claims", "--json")

    # 5) Uncommitted function scored once -> explain --history prints commits: null.
    with open(repo / "src" / "app.ts", "a", encoding="utf-8", newline="\n") as fh:
        fh.write(KNOTTY.replace("knotty", "knottier"))
    _print(out, repo, capsys, "coverage --json", "coverage", "--reuse-artifacts", "--json")
    _print(out, repo, capsys, "explain --json", "explain", "src/app.ts", "knottier", "--history", "--json")

    # 6) Counted junit on unit lane so lane counts print non-null as well as null.
    saved = toml.read_text(encoding="utf-8")
    toml.write_text(
        saved.replace('artifact = "coverage/unit.json"',
                      'artifact = "coverage/unit.json"\nresults_artifact = "junit.xml"', 1),
        encoding="utf-8", newline="\n",
    )
    (repo / "junit.xml").write_text(
        '<testsuite name="t" tests="2"><testcase classname="t" name="a"/>'
        '<testcase classname="t" name="b"/></testsuite>',
        encoding="utf-8",
    )
    _print(out, repo, capsys, "coverage --json", "coverage", "--reuse-artifacts", "--json")
    counted_id = str(out["coverage --json"][-1]["run_id"])
    (repo / "junit.xml").write_text(
        '<testsuite name="t" tests="2" skipped="1"><testcase classname="t" name="a"/>'
        '<testcase classname="t" name="b"><skipped message="needs NET"/></testcase></testsuite>',
        encoding="utf-8",
    )
    _print(out, repo, capsys, "verify --json", "verify", "--reuse-artifacts",
           "--baseline", counted_id, "--json")

    # 7) Empty scopes -> coverage --json prints grade: null.
    toml.write_text(
        saved.replace('paths = ["src"]', 'paths = ["no_such_src"]')
        .replace('paths = ["web"]', 'paths = ["no_such_web"]')
        .replace('paths = ["opt"]', 'paths = ["no_such_opt"]'),
        encoding="utf-8", newline="\n",
    )
    _print(out, repo, capsys, "coverage --json", "coverage", "--reuse-artifacts", "--json")


def _step_payloads(capsys, tmp_path: Path) -> list[dict]:
    """`step --json` across silent, advice (over_ceiling, marked_rise,
    unproven_rise, carried, mark_ambiguity) and unjudged (unread, skipped)
    states so every declared field and nullable type prints both ways."""
    from crapkit.cli._shared import _print_json, flush_json
    from crapkit import step

    r = tmp_path / "step_repo"
    (r / "calc").mkdir(parents=True)
    (r / "other").mkdir(parents=True)
    (r / "crapkit.toml").write_text(
        '[crapkit]\ntarget = 6\n\n[[scope]]\nname = "calc"\npaths = ["calc"]\nlanguages = ["python"]\n',
        encoding="utf-8")
    clean = "def grade(n):\n    return n\n"
    breach = ("def sprawl(n):\n"
              + "".join(f"    if n == {i}:\n        n += {i}\n" for i in range(1, 8))
              + "    return n\n")
    (r / "calc" / "grade.py").write_text(clean, encoding="utf-8")
    (r / "other" / "x.py").write_text(clean, encoding="utf-8")
    git(r, "init", "-q", "-b", "main")
    commit_all(r, "base")
    (r / "calc" / "grade.py").write_text(breach, encoding="utf-8")
    empty = tmp_path / "no_config"
    empty.mkdir()
    samples = [
        run_json(r, capsys, "step", "--event", "start", "--session", "s1", "--json"),
        run_json(empty, capsys, "step", "--event", "start", "--json"),
        run_json(r, capsys, "step", "--path", "calc/grade.py", "other/x.py", "--json"),
    ]
    # Also exercise marked_rise, unproven_rise, carried, mark_ambiguity and unread/unreadable_name
    synthetic = step.StepResult(
        event="end", session=None, outcome="advice",
        roots=(step.StepRoot(
            root=r.as_posix(),
            files=(step.StepFile("calc/grade.py", "calc", 6, "judged", None),
                   step.StepFile("calc/bad.py", "calc", 6, "unread", "reader refused")),
            functions=(
                step.StepFunction("calc/grade.py", 1, "sprawl( n )", 8, "over_ceiling",
                                  mark=None, base_ccn=None, carried_from=None,
                                  mark_ambiguity=TWIN_REFUSAL),
                step.StepFunction("calc/grade.py", 20, "legacy( n )", 8, "unproven_rise",
                                  mark=10.0, base_ccn=7, carried_from="legacy( m )",
                                  mark_ambiguity=None),
            ),
        ),),
    )
    _print_json(synthetic.to_dict())
    flush_json(0, False)
    samples.append(json.loads(capsys.readouterr().out))
    return samples


@pytest.fixture()
def payloads(repo, template_repo, capsys, monkeypatch, tmp_path_factory) -> dict[str, list]:
    """Every declared payload, printed over one measured repo. The ranked
    payloads run twice, the second time over a run whose content record is
    gone, as on a run crapkit 0.8.0 wrote."""
    add_knotty(repo)
    commit_all(repo, "knotty")
    seed_artifacts(repo)
    out: dict[str, list] = {}
    _print_all(out, repo, capsys, _READS)
    _carried(out, repo, capsys)
    out["doctor --json"] = _doctor_payloads(repo, capsys, monkeypatch)
    _print_all(out, repo, capsys, _CLAIMS)
    _record_fields(out, repo, capsys)
    _forget_content(repo)
    _print_all(out, repo, capsys, (*_RANKED.items(), ("next-item", ("next-item", "--top", "2"))))
    _gate_and_errors(out, repo, capsys)
    _verifies(out, repo, capsys)
    _verify_stop(out, repo, capsys)
    out["verify --json"].append(_every_kind_payload(capsys))
    out["rescore --gate --json"].append(_carried_gate_payload(capsys))
    _override(out, repo, capsys)
    _lane_verdicts(out, repo, capsys, monkeypatch)
    _print(out, repo, capsys, "clean --json", "clean", "--dry-run", "--json")
    _empty_scope(out, repo, capsys)
    _print(out, repo, capsys, "runs prune --json", "runs", "prune", "--json")
    out["mutate --json"] = [_mutate_payload(capsys)]
    out["step-coverage --json"] = _step_coverage_payloads(capsys, monkeypatch,
                                                          tmp_path_factory.mktemp("step-cov"))
    out["step-coverage --last --json"] = _step_coverage_last_payloads(
        capsys, monkeypatch, tmp_path_factory.mktemp("step-last"))
    out["step --json"] = _step_payloads(capsys, tmp_path_factory.mktemp("step"))
    out[VERSION] = _version_payloads(capsys, monkeypatch, tmp_path_factory.mktemp("version"))
    extra = tmp_path_factory.mktemp("extra-nulls") / "repo"
    shutil.copytree(template_repo, extra)
    _extra_null_payloads(out, extra, capsys)
    return out






def _maps(payload: str) -> set[str]:
    return {f.key.removesuffix(".*") + ".*" for f in FIELDS
            if f.payload == payload and f.key.endswith(".*")}


def _declared(payload: str) -> dict[str, AgentField]:
    return {f.key: f for f in FIELDS if f.payload == payload}


def _undeclared(name: str, samples: list) -> list[str]:
    declared, maps = _declared(name), _maps(name)
    return sorted({f"{name} {key}" for sample in samples
                   for key, _ in printed(sample, maps) if key not in declared})


def _mistyped(name: str, samples: list) -> list[str]:
    declared, maps = _declared(name), _maps(name)
    return sorted({f"{name} {key} = {value!r:.60}" for sample in samples
                   for key, value in printed(sample, maps)
                   if key in declared and not json_type_ok(value, declared[key].types)})












_LANE_KEYS = {"fresh", "changed", "git_error", "state"}






















def _null_forms(payloads: dict, field: AgentField) -> set[bool]:
    """Whether the field printed null, its value, or both, across its payloads."""
    return {value is None for payload in payloads[field.payload]
            for value in values_at(payload, field.key)}




FINDING_KINDS = ("unreadable_name", "gate_violation", "unread_file", "ratchet_regression", "crossing",
                 "new_failure", "diff_uncovered", "overridden", "carried", "suppression", "added_mark",
                 "changed_function")
















def _entry_keys(payload: dict, key: str) -> list[list[str]]:
    return [sorted(entry) for entry in values_at(payload, f"{key}[]")]


def _schema_at(schema: dict, key: str) -> dict:
    """The fragment at KEY: `[]` steps into items, `*` into a map's values."""
    for part in key.split("."):
        if part == "*":
            schema = schema["additionalProperties"]
            continue
        schema = schema["properties"][part.removesuffix("[]")]
        if part.endswith("[]"):
            schema = schema["items"]
    return schema


def _declared_types(schema: dict) -> tuple[str, ...]:
    kind = schema["type"]
    return (kind,) if isinstance(kind, str) else tuple(kind)


def _served(payload: str) -> dict:
    (tool,) = [t for t in mcp_server.tool_listing() if t["name"] == MCP_TOOLS[payload]]
    return tool["outputSchema"]










# Every `_print_json` call site under `src/crapkit/cli`, mapped by (relpath, function)
# to the declared payload name(s) it prints.
PRINT_JSON_SITES: dict[tuple[str, str], tuple[str, ...]] = {
    ("src/crapkit/cli/admin.py", "_emit_doctor"): ("doctor --json",),
    ("src/crapkit/cli/analyses.py", "cmd_coupling"): ("coupling --json",),
    ("src/crapkit/cli/analyses.py", "_print_mutation"): ("mutate --json",),
    ("src/crapkit/cli/analyses.py", "_print_duplication"): ("duplication --json",),
    ("src/crapkit/cli/maintenance.py", "cmd_clean"): ("clean --json",),
    ("src/crapkit/cli/parser.py", "_print_version_json"): (VERSION,),
    ("src/crapkit/cli/parser.py", "_print_error_object"): (ERROR_OBJECT,),
    ("src/crapkit/cli/queue.py", "_emit_next"): ("next-item",),
    ("src/crapkit/cli/queue.py", "_print_claims"): ("claims --json",),
    ("src/crapkit/cli/queue.py", "_print_released"): ("claims release --json",),
    ("src/crapkit/cli/queue.py", "_print_brief"): ("brief --json",),
    ("src/crapkit/cli/queue.py", "cmd_brief"): ("brief --batch",),
    ("src/crapkit/cli/queue.py", "_worklist_print"): ("worklist --json", "worklist --batches --json"),
    ("src/crapkit/cli/ratchet_cmds.py", "_ratchet_report"): ("ratchet report --json",),
    ("src/crapkit/cli/reports.py", "_print_trend"): ("trend --json",),
    ("src/crapkit/cli/reports.py", "_runs_list"): ("runs --json",),
    ("src/crapkit/cli/reports.py", "_print_prune"): ("runs prune --json",),
    ("src/crapkit/cli/reports.py", "cmd_overrides"): ("overrides --json",),
    ("src/crapkit/cli/reports.py", "_print_explain"): ("explain --json",),
    ("src/crapkit/cli/scoring.py", "cmd_inventory"): ("inventory --json",),
    ("src/crapkit/cli/scoring.py", "_print_coverage"): ("coverage --json",),
    ("src/crapkit/cli/scoring.py", "_rescore_json"): ("rescore --json", "rescore --gate --json"),
    ("src/crapkit/cli/step_coverage.py", "cmd_step_coverage"): ("step-coverage --json",),
    ("src/crapkit/cli/step_coverage.py", "_last"): ("step-coverage --last --json",),
    ("src/crapkit/cli/stepping.py", "_emit_step"): ("step --json",),
    ("src/crapkit/cli/verifying.py", "_report_verify"): ("verify --json",),
    ("src/crapkit/cli/verifying.py", "_stopped"): ("verify --json",),
}


def _call_name(node: ast.Call) -> str | None:
    if isinstance(node.func, ast.Name):
        return node.func.id
    return node.func.attr if isinstance(node.func, ast.Attribute) else None


def _file_print_json_sites(path: Path, rel: str) -> list[tuple[str, str]]:
    """Every (rel, enclosing_function) calling `_print_json` in PATH."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
    found: list[tuple[str, str]] = []
    stack: list[str] = []

    def walk(node: ast.AST) -> None:
        pushed = isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        if pushed:
            stack.append(node.name)
        if isinstance(node, ast.Call) and _call_name(node) == "_print_json":
            found.append((rel, ".".join(stack) or "<module>"))
        for child in ast.iter_child_nodes(node):
            walk(child)
        if pushed:
            stack.pop()

    walk(tree)
    return found


def _print_json_call_sites(root: Path) -> list[tuple[str, str]]:
    """Every `_print_json` call site under `src/crapkit/cli`, found via git grep."""
    done = subprocess.run(
        ["git", "-C", str(root), "grep", "-l", "--no-index", "_print_json", "--", "src/crapkit/cli"],
        capture_output=True, text=True, check=False)
    assert done.returncode in (0, 1), done.stderr
    files = sorted(line.replace("\\", "/") for line in done.stdout.splitlines() if line.endswith(".py"))
    return sorted({site for rel in files for site in _file_print_json_sites(root / rel, rel)})


def _undeclared_print_json_sites(root: Path, mapping: dict[tuple[str, str], tuple[str, ...]]) -> list[str]:
    return [f"{rel}:{fn}" for rel, fn in _print_json_call_sites(root)
            if (rel, fn) not in mapping or not all(p in PAYLOADS for p in mapping[(rel, fn)])]
































def _et_junit_counts(raw: bytes) -> tuple[int, int, list[str]]:
    """Independent ElementTree oracle for junit counts and failing test ids."""
    import xml.etree.ElementTree as ET

    root = ET.fromstring(raw)
    cases = list(root.iter("testcase"))
    skipped = sum(1 for c in cases if c.find("skipped") is not None)
    failed = sorted(
        f"{c.get('classname')}::{c.get('name')}" if c.get("classname") else (c.get("name") or "")
        for c in cases
        if c.find("failure") is not None or c.find("error") is not None
    )
    return len(cases), skipped, failed




# `brief --batch` embeds `_BRIEF` verbatim as `packets[]` so clients parse one packet
# shape, while `_batch_rows` filters out open claims (`_unclaimed`). Its null form is
# therefore printed on `brief --json` rather than inside a batch packet.
_SHARED_PACKET_UNREACHABLE_NULLS = {
    ("brief --batch", "packets[].attempts[].closed"): ("brief --json", "attempts[].closed"),
}




# --- step-coverage --json ----------------------------------------------------

STEP_GOLDENS = ROOT / "tests" / "goldens" / "step_coverage"
_SHA_HEX = re.compile(r"^[0-9a-f]{40}$")
_UTC_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}Z$")
_STEP_BAND = (
    "\n\ndef band_of(score, curve):\n"
    "    if curve > 10:\n        curve = 10\n"
    "    if score + curve >= 90:\n        return 'top'\n"
    "    if score + curve >= 50:\n        return 'middle'\n"
    "    if score < 0:\n        return 'invalid'\n"
    "    return 'bottom'\n"
)
_STEP_FRESH = "def fresh(x):\n    if x:\n        return 1\n    return 2\n"
_STEP_RUNNER = (
    "import subprocess, sys\n"
    "exit_code = int(sys.argv[1])\n"
    "write_art = sys.argv[2] == 'write'\n"
    "if write_art:\n"
    "    subprocess.run([sys.executable, '-m', 'coverage', 'run', '--branch', '--source=pkg', 'drive.py'], check=True)\n"
    "    subprocess.run([sys.executable, '-m', 'coverage', 'json', '-q', '-o', '.crapkit/cov/py.json'], check=True)\n"
    "sys.exit(exit_code)\n"
)


def _step_repo(root: Path, *, exit_code: int = 0, write_art: bool = True) -> Path:
    py = Path(sys.executable).as_posix()
    mode = "write" if write_art else "skip"
    cmd = f'"{py}" runner.py {exit_code} {mode}'
    toml = (
        '[crapkit]\ntarget = 6\n\n'
        '[[scope]]\nname = "pkg"\npaths = ["pkg"]\nlanguages = ["python", "typescript"]\n\n'
        '[[scope]]\nname = "other"\npaths = ["other"]\nlanguages = ["python"]\n\n'
        '[[lane]]\nname = "py"\n'
        f"command = '{cmd}'\n"
        'artifact = ".crapkit/cov/py.json"\nparser = "coveragepy"\nscopes = ["pkg"]\n'
        'container_ok = true\n'
        'env = { COVERAGE_PROCESS_CONFIG = "", COV_CORE_DATAFILE = "", COVERAGE_RCFILE = "" }\n\n'
        f"[crapkit.step_coverage]\npkg = '{cmd}'\n"
    )
    tree = {
        "crapkit.toml": toml,
        ".gitignore": ".crapkit/\n.coverage\n__pycache__/\n",
        "pkg/__init__.py": "",
        "pkg/calc.py": "def double(x):\n    return x * 2\n",
        "other/x.py": "def x():\n    return 1\n",
        "drive.py": "import pkg.calc\n\npkg.calc.double(2)\n",
        "runner.py": _STEP_RUNNER,
    }
    for rel, body in tree.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(body.encode("utf-8"))
    git(root, "init", "-q", "-b", "main")
    commit_all(root, "base")
    return root


def _append_bytes(path: Path, text: str) -> None:
    with open(path, "ab") as handle:
        handle.write(text.encode("utf-8"))


def _run_step(repo: Path, capsys, *extra: str) -> tuple[int, dict, str]:
    code = main(["step-coverage", *extra, "--json", "--repo", str(repo)])
    captured = capsys.readouterr()
    doc = json.loads(captured.out)
    assert doc["schema"] == 2 and doc["exit"] == code, (code, doc)
    return code, doc, captured.err


def _step_coverage_payloads(capsys, monkeypatch, work: Path) -> list[dict]:
    from crapkit import lane_sources
    from crapkit.errors import GitError

    samples: list[dict] = []
    # 1) Empty step (clean working tree)
    empty = _step_repo(work / "empty")
    samples.append(_run_step(empty, capsys)[1])
    # 2) Loaded + unloaded + unread in one working tree, then reused on same tree
    rich = _step_repo(work / "rich")
    _append_bytes(rich / "pkg" / "calc.py", _STEP_BAND)
    _append_bytes(rich / "drive.py", "pkg.calc.band_of(95, 0)\n")
    (rich / "pkg" / "fresh.py").write_bytes(_STEP_FRESH.encode("utf-8"))
    (rich / "pkg" / "broken.ts").write_bytes(UNREAD_TS)
    samples.append(_run_step(rich, capsys)[1])
    samples.append(_run_step(rich, capsys)[1])
    # 3) Unknown delivery on step-coverage --json (non-null git_error)
    unknown = _step_repo(work / "unknown")
    _append_bytes(unknown / "pkg" / "calc.py", _STEP_BAND)
    with monkeypatch.context() as patch:
        def fail_moved(root, recorded, listed=(), within=()):
            raise GitError("fatal: simulated git error")

        patch.setattr(lane_sources, "moved", fail_moved)
        samples.append(_run_step(unknown, capsys)[1])
    # 4) Runner exit 1 with rows from artifact
    failed = _step_repo(work / "failed", exit_code=1)
    _append_bytes(failed / "pkg" / "calc.py", _STEP_BAND)
    _append_bytes(failed / "drive.py", "pkg.calc.band_of(95, 0)\n")
    samples.append(_run_step(failed, capsys)[1])
    return samples


def _step_coverage_last_payloads(capsys, monkeypatch, work: Path) -> list[dict]:
    from datetime import datetime, timedelta, timezone
    from crapkit import lane_sources
    from crapkit.errors import GitError

    samples: list[dict] = []
    repo_dir = _step_repo(work / "last")
    # 1) none
    samples.append(_run_step(repo_dir, capsys, "--last")[1])
    # 2) fresh
    _append_bytes(repo_dir / "pkg" / "calc.py", _STEP_BAND)
    _append_bytes(repo_dir / "drive.py", "pkg.calc.band_of(95, 0)\n")
    _run_step(repo_dir, capsys)
    samples.append(_run_step(repo_dir, capsys, "--last")[1])
    # 3) moved
    _append_bytes(repo_dir / "pkg" / "calc.py", "\n# moved\n")
    samples.append(_run_step(repo_dir, capsys, "--last")[1])
    # 4) unknown (non-null git_error)
    with monkeypatch.context() as patch:
        def fail_moved(root, recorded, listed=(), within=()):
            raise GitError("fatal: simulated git error")

        patch.setattr(lane_sources, "moved", fail_moved)
        samples.append(_run_step(repo_dir, capsys, "--last")[1])
    # 5) expired
    answer_path = repo_dir / ".crapkit" / "step-coverage" / "answer.json"
    saved = json.loads(answer_path.read_text(encoding="utf-8"))
    saved["requested_at"] = (datetime.now(timezone.utc) - timedelta(seconds=600)).strftime(
        "%Y-%m-%dT%H:%M:%S.%fZ")
    answer_path.write_text(json.dumps(saved), encoding="utf-8")
    samples.append(_run_step(repo_dir, capsys, "--last")[1])
    return samples


def _mask_step(doc: dict) -> dict:
    masked = dict(doc)
    is_none = masked.get("delivery") == "none"
    for key in ("tree", "commit", "parent"):
        if key in masked:
            if is_none:
                assert masked[key] == "", (key, masked[key])
            else:
                assert isinstance(masked[key], str) and _SHA_HEX.match(masked[key]), (key, masked[key])
                masked[key] = "<sha>"
    if "requested_at" in masked:
        if is_none:
            assert masked["requested_at"] == "", masked["requested_at"]
        else:
            assert isinstance(masked["requested_at"], str) and _UTC_ISO.match(masked["requested_at"]), (
                masked["requested_at"])
            masked["requested_at"] = "<timestamp>"
    if "scopes" in masked:
        scopes = []
        for scope in masked["scopes"]:
            assert not isinstance(scope["seconds"], bool) and isinstance(scope["seconds"], (int, float))
            assert scope["seconds"] >= 0
            scopes.append({**scope, "seconds": "<seconds>"})
        masked["scopes"] = scopes
    return masked


def _check_step_golden(name: str, doc: dict) -> None:
    masked = _mask_step(doc)
    rendered = json.dumps(masked, indent=2, sort_keys=True) + "\n"
    path = STEP_GOLDENS / name
    if os.environ.get("CRAPKIT_WRITE_GOLDENS") == "1":
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(rendered.encode("utf-8"))
    assert path.is_file(), f"missing golden {path}"
    assert masked == json.loads(path.read_text(encoding="utf-8")), name













