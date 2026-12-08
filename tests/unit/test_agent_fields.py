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


@NOT_UTF8_NAMES
def test_every_declared_payload_is_printed_here(payloads):
    assert set(PAYLOADS) == set(payloads)


@NOT_UTF8_NAMES
def test_every_declared_payload_carries_schema_2_status_and_exit(payloads):
    for name, samples in payloads.items():
        for sample in samples:
            assert sample["schema"] == 2, (name, sample)
            assert sample["status"] in ("ok", "fail", "error"), (name, sample)
            assert type(sample["exit"]) is int, (name, sample)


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


@NOT_UTF8_NAMES
def test_every_key_a_payload_prints_is_declared(payloads):
    """doctor --json printed each lane's `refusal` and nothing declared it."""
    gaps = [gap for name, samples in payloads.items() for gap in _undeclared(name, samples)]

    assert gaps == []


@NOT_UTF8_NAMES
def test_every_printed_value_carries_a_declared_type_and_null_only_where_declared(payloads):
    wrong = [bad for name, samples in payloads.items() for bad in _mistyped(name, samples)]

    assert wrong == []


def test_the_walk_keys_a_map_by_star_and_an_item_by_brackets():
    walked = dict(printed({"a": {"x.py": 6}, "b": [{"c": None}]}, {"a.*"}))

    assert walked == {"a": {"x.py": 6}, "a.*": 6, "b": [{"c": None}], "b[]": {"c": None},
                      "b[].c": None}


@NOT_UTF8_NAMES
def test_both_payloads_print_each_lane_s_line_verdict_under_its_name(payloads):
    """coverage's `lanes` and verify's read as maps: `lanes.*.fresh`, keyed by
    the lane's name, beside coverage's provenance."""
    coverage, verify = payloads["coverage --json"][0], payloads["verify --json"][0]
    keys = {"fresh", "changed", "git_error", "state"}

    assert set(coverage["lanes"]) == set(verify["lanes"]) and coverage["lanes"]
    assert all(keys <= set(lane) and "artifact_sha256" in lane and "skipped_ids" not in lane
               for lane in coverage["lanes"].values())
    assert all(set(lane) == keys | {"newly_skipped"} for lane in verify["lanes"].values())
    assert {"coverage --json lanes.*", "verify --json lanes.*"} <= {
        f"{name} {key}" for name in ("coverage --json", "verify --json") for key in _maps(name)}


def test_the_state_enum_is_every_state_the_verdict_renders():
    lane = PAYLOADS["verify --json"]["lanes"]["additionalProperties"]["properties"]

    assert sorted(lane["state"]["enum"]) == sorted(_SAY)
    coverage = PAYLOADS["coverage --json"]["lanes"]["additionalProperties"]["properties"]
    assert {key: coverage[key] for key in _LANE_KEYS} == {key: lane[key] for key in _LANE_KEYS}
    assert "newly_skipped" in lane and "newly_skipped" not in coverage
    assert "skipped_ids" not in coverage
    assert [v.fields() for v in _VERDICTS[:1]] == [
        {"fresh": None, "changed": None, "git_error": "fatal: bad object", "state": "git_error"}]


_LANE_KEYS = {"fresh", "changed", "git_error", "state"}


def test_the_ranked_payloads_declare_the_verdict_coverage_declares():
    """worklist, next-item and brief carry the four keys with coverage's types,
    enum and descriptions; brief beside its 0.8.0 lane record."""
    verdict = PAYLOADS["coverage --json"]["lanes"]["additionalProperties"]["properties"]
    ranked = [PAYLOADS[name]["lanes"]["additionalProperties"]["properties"]
              for name in ("worklist --json", "worklist --batches --json", "next-item")]
    brief = PAYLOADS["brief --json"]["lane"]["properties"]
    packet = PAYLOADS["brief --batch"]["packets"]["items"]["properties"]["lane"]["properties"]

    assert ranked == [{key: verdict[key] for key in _LANE_KEYS}] * 3
    assert {key: brief[key] for key in _LANE_KEYS} == ranked[0] and packet == brief
    assert set(brief) - _LANE_KEYS == {"name", "command", "artifact", "parser", "cwd", "env",
                                       "timeout_seconds"}


@NOT_UTF8_NAMES
def test_the_ranked_payloads_print_each_visible_lane_s_verdict(payloads):
    """`lanes` keyed by every visible lane name on worklist and next-item, and
    the four keys on brief's lane and each batch packet's."""
    lanes = {name for payload in payloads["coverage --json"] for name in payload.get("lanes", {})}
    ranked = [p for name in ("worklist --json", "worklist --batches --json", "next-item")
              for p in payloads[name]]
    briefs = [p["lane"] for p in payloads["brief --json"] if "lane" in p] + [
        packet["lane"] for p in payloads["brief --batch"] for packet in p["packets"]]

    assert ranked and all(set(p["lanes"]) == lanes for p in ranked)
    assert all(set(lane) == _LANE_KEYS for p in ranked for lane in p["lanes"].values())
    assert briefs and all(lane is None or _LANE_KEYS <= set(lane) for lane in briefs)


def test_the_runs_field_says_visible_only_leaves_held_out_runs_out():
    """One description serves `runs --json`, every run, and list_runs, which
    sends --visible-only."""
    (tool,) = [t for t in mcp_server.TOOLS if t["name"] == "list_runs"]
    description = PAYLOADS["runs --json"]["runs"]["description"]

    assert "--visible-only" in tool["argv"]
    assert "every run in the store" in description
    assert "--visible-only, which list_runs sends, leaves held-out runs out" in description


def test_a_bool_is_no_number_and_an_integer_is_one():
    assert not json_type_ok(True, ("integer",)) and not json_type_ok(False, ("number",))
    assert json_type_ok(3, ("number",)) and not json_type_ok(3.0, ("integer",))


def test_every_named_field_says_what_it_means():
    """A list's items and a map's values may go unnamed; a key may not."""
    silent = [f"{f.payload} {f.key}" for f in FIELDS
              if not f.key.endswith(("[]", "*")) and not f.description]

    assert silent == []


def test_each_added_field_is_the_declaration_its_payload_carries():
    declared = {(f.payload, f.key): f for f in FIELDS}

    assert [f for f in ADDED if declared.get((f.payload, f.key)) != f] == []


@NOT_UTF8_NAMES
def test_each_added_field_is_printed(payloads):
    missing = [f"{f.payload} {f.key}" for f in ADDED
               if not [v for payload in payloads[f.payload] for v in values_at(payload, f.key)]]

    assert missing == []


@NOT_UTF8_NAMES
def test_doctors_lane_toolchain_prints_a_runner_and_both_nulls(payloads):
    """`lanes[].toolchain` is {name, source}: a named runner and where it was
    read, or two nulls; three declarations, one per field."""
    printed = [lane["toolchain"] for payload in payloads["doctor --json"]
               for lane in payload["lanes"]]

    assert {"name": "pytest", "source": "command"} in printed
    assert {"name": None, "source": None} in printed
    assert {f.key for f in ADDED if f.key.startswith("lanes[].toolchain")} == {
        "lanes[].toolchain", "lanes[].toolchain.name", "lanes[].toolchain.source"}


@NOT_UTF8_NAMES
def test_doctors_lane_refusal_is_declared_as_a_sentence_or_null(payloads):
    """0.8.1 gives each doctor --json lane a `refusal`; the declaration left it
    out, so no check caught a type or a null the key does not allow."""
    field = added_field("doctor --json", "lanes[].refusal")

    assert field.types == ("string", "null")
    assert _null_forms(payloads, field) == {True, False}


@NOT_UTF8_NAMES
def test_the_nullable_fields_print_both_forms(payloads):
    """The verify trio holds no marks, the marks file on the tree, then none:
    each nullable field shows its value once and its null once."""
    nullable = [f for f in ADDED if f.nullable]
    seen = {(f.payload, f.key): _null_forms(payloads, f) for f in nullable}

    assert seen == {(f.payload, f.key): {True, False} for f in nullable}


def _null_forms(payloads: dict, field: AgentField) -> set[bool]:
    """Whether the field printed null, its value, or both, across its payloads."""
    return {value is None for payload in payloads[field.payload]
            for value in values_at(payload, field.key)}


@NOT_UTF8_NAMES
def test_the_unread_finding_has_one_shape_in_every_payload(payloads):
    """verify lists an unread file as an unread_file item in `findings`, so
    the gate block and the error object are the two lists left."""
    shapes = {f.payload: f.key for f in ADDED if f.key.endswith("unread_files")}
    keys = {payload: _entry_keys(payloads[payload][0], key) for payload, key in shapes.items()}

    assert set(shapes.values()) == {"gate.unread_files", "error.unread_files"}
    assert keys == {payload: [["dirty", "path", "reason"]] for payload in shapes}


FINDING_KINDS = ("unreadable_name", "gate_violation", "unread_file", "ratchet_regression", "crossing",
                 "new_failure", "diff_uncovered", "overridden", "carried", "suppression", "added_mark",
                 "changed_function")


@NOT_UTF8_NAMES
def test_the_gate_block_lists_a_carry_and_names_a_refused_one(payloads):
    """A carried function is a gate.carried item, never a breach; a twin the
    carry refuses is a breach whose mark_ambiguity is keys' sentence."""
    (gate,) = [payload["gate"] for payload in payloads["rescore --gate --json"]
               if payload["gate"]["carried"]]

    assert gate["carried"] == [{"path": "src/calc.py", "long_name": "classify( a , b , c = None )",
                                "key_name": "classify( a , b , c = None )",
                                "carried_from": "classify( a , b )", "mark": 7.0}]
    assert [b["path"] for b in gate["breaches"]] == ["src/twin.py", "src/twin.py"]
    assert all("twins never carry a mark" in b["mark_ambiguity"] for b in gate["breaches"])
    assert "carried_marks" not in json.dumps(payloads)


@NOT_UTF8_NAMES
def test_brief_and_explain_name_the_key_a_carried_mark_was_recorded_under(payloads):
    """The carried run prints the old key beside the carried value; every
    other run prints null, the read before any mark carried."""
    briefs = {(p["ratchet_mark"], p["carried_from"]) for p in payloads["brief --json"]}
    explained = {(f["ratchet_mark"], f["carried_from"]) for p in payloads["explain --json"]
                 for f in p["functions"]}

    assert (80.0, "knotty ( m )") in briefs and (80.0, "knotty ( m )") in explained
    assert {carried for _, carried in briefs | explained} == {None, "knotty ( m )"}


def test_the_worklist_and_the_text_brief_show_a_carried_mark_only_under_a_proved_identity(repo, capsys):
    """A keyed marks file carries `knotty ( m )`'s mark to `knotty ( n )`; the
    same mark in a file with no key line proves nothing, so nothing carries."""
    add_knotty(repo)
    commit_all(repo, "knotty")
    seed_artifacts(repo)
    run_json(repo, capsys, "coverage", "--reuse-artifacts", "--json")
    marks, shown, told = [RatchetEntry("src/app.ts", "knotty ( m )", 80.0)], [], []
    for version in (KEY_VERSION, 0):
        (repo / MARKS).write_text(marks_in(repo, marks, version), encoding="utf-8", newline="\n")
        rows = run_json(repo, capsys, "worklist", "--json")["active"]
        shown += [row["ratchet_mark"] for row in rows if row["function"] == "knotty ( n )"]
        main(["brief", "src/app.ts", "knotty", "--repo", str(repo)])
        told += [line for line in capsys.readouterr().out.splitlines() if line.startswith("  mark ")]

    assert shown == [80.0, None]
    assert [line.split("  churn ")[0] for line in told] == [
        "  mark 80.0000 (carried from knotty ( m ))", "  mark none"]


def test_get_function_brief_declares_carried_from_as_brief_does():
    served = _served("brief --json")["properties"]["carried_from"]

    assert served == PAYLOADS["brief --json"]["carried_from"] == added_field(
        "brief --json", "carried_from").schema()
    assert served["type"] == ("string", "null")


@NOT_UTF8_NAMES
def test_verify_prints_a_findings_item_of_every_kind_against_the_declaration(payloads):
    """The union item: each kind's item carries the six common fields and its
    own, each declared; the type checks above hold them to the declared types."""
    declared = {f.key.removeprefix("findings[].") for f in FIELDS
                if f.payload == "verify --json" and f.key.startswith("findings[].")}
    printed = [item for payload in payloads["verify --json"] for item in payload.get("findings", [])]

    assert sorted({item["kind"] for item in printed}) == sorted(FINDING_KINDS)
    assert sorted({key for item in printed for key in item} - declared) == []


@NOT_UTF8_NAMES
def test_verify_at_the_claimed_name_stop_prints_a_declared_verify_payload(payloads):
    (stop,) = [payload for payload in payloads["verify --json"] if payload["run_id"] is None]
    (item,) = stop["findings"]

    assert (item["kind"], item["exit_code"], stop["ok"]) == ("unreadable_name", 3, False)
    assert _undeclared("verify --json", [stop]) == [] and _mistyped("verify --json", [stop]) == []
    assert sorted(stop) == sorted(payloads["verify --json"][0])


@pytest.mark.parametrize("page", ["AGENTS.md", "docs/agent-json.md"])
def test_the_check_gate_row_names_the_unread_key_the_gate_block_carries(page: str):
    """An MCP client reads the key off this row; the old name finds nothing."""
    import re

    rows = [line for line in (ROOT / page).read_text(encoding="utf-8").splitlines()
            if line.startswith("| `check_gate` |")]

    assert len(rows) == 1 and "unread_files" in rows[0], rows
    assert not re.search(r"`(gate\.)?unread`", rows[0]), rows[0]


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


@pytest.mark.parametrize("payload", sorted(MCP_TOOLS))
def test_each_mcp_tool_serves_its_payloads_declaration(payload: str):
    """`truncated` is the server's own: the answer budget adds it, no command prints it."""
    properties = dict(_served(payload)["properties"])
    del properties["truncated"]

    assert properties == output_schema(payload)


@pytest.mark.parametrize("field", [f for f in ADDED if f.payload in MCP_TOOLS],
                         ids=lambda f: f"{MCP_TOOLS[f.payload]}:{f.key}")
def test_the_mcp_output_schema_declares_the_same_types(field: AgentField):
    schema = _schema_at(_served(field.payload), field.key.removesuffix("[]"))

    assert _declared_types(schema) == field.types
    assert schema["description"] == field.description


def test_the_served_tool_listing_matches_its_golden():
    """Every MCP tool name, description, inputSchema and outputSchema as
    `tools/list` serves it; schema changes show up as a diff of this file."""
    served = json.dumps(mcp_server.tool_listing(), indent=2) + "\n"

    assert TOOL_LISTING_GOLDEN.read_text(encoding="utf-8") == served


@NOT_UTF8_NAMES
def test_typed_samples_cover_the_retired_key_walk_cases(payloads):
    """Cases the retired key-name walk pinned, now held by the typed checks:
    worklist occurrence/handle, check_gate's path-keyed ceilings map, and
    check_gate's claimed-name gate.unread_files item."""
    active = payloads["worklist --json"][0]["active"]
    assert active and all(isinstance(row["occurrence"], int) and isinstance(row["handle"], str)
                          for row in active)
    ceilings = payloads["rescore --gate --json"][0]["gate"]["ceilings"]
    assert ceilings and all(isinstance(k, str) and type(v) is int for k, v in ceilings.items())
    unread = [item for payload in payloads["rescore --gate --json"]
              for item in payload["gate"]["unread_files"]]
    assert any(item["path"] == "src/caf\\xe9.ts" and item["dirty"] is True for item in unread)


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


def test_every_print_json_call_site_maps_to_a_declared_payload():
    found = _print_json_call_sites(ROOT)
    undeclared = _undeclared_print_json_sites(ROOT, PRINT_JSON_SITES)
    stale = [f"{rel}:{fn}" for rel, fn in sorted(PRINT_JSON_SITES) if (rel, fn) not in found]
    covered = {payload for payloads in PRINT_JSON_SITES.values() for payload in payloads}

    assert undeclared == [], f"undeclared _print_json call sites: {undeclared}"
    assert stale == [], f"stale PRINT_JSON_SITES entries: {stale}"
    assert covered == set(PAYLOADS)


def test_an_undeclared_print_json_call_fails_naming_file_and_function(tmp_path):
    extra = tmp_path / "src" / "crapkit" / "cli" / "extra.py"
    extra.parent.mkdir(parents=True)
    extra.write_text("def cmd_extra():\n    _print_json({'ok': True})\n", encoding="utf-8")

    assert _undeclared_print_json_sites(tmp_path, PRINT_JSON_SITES) == [
        "src/crapkit/cli/extra.py:cmd_extra"]


def test_coverage_grade_declares_string_or_null_and_validates_empty_run(repo: Path, capsys):
    from crapkit.agent_fields import CHANGED_IN_2

    grade_schema = PAYLOADS["coverage --json"]["grade"]
    assert grade_schema["type"] == ("string", "null")
    assert None in grade_schema["enum"]
    assert any((c.payload, c.key) == ("coverage --json", "grade") for c in CHANGED_IN_2)

    git(repo, "mv", "src", "lib")
    git(repo, "mv", "web", "web_moved")
    commit_all(repo, "empty scopes")
    seed_artifacts(repo)
    sample = run_json(repo, capsys, "coverage", "--reuse-artifacts", "--json")

    assert sample["grade"] is None
    assert _undeclared("coverage --json", [sample]) == []
    assert _mistyped("coverage --json", [sample]) == []


def test_unmeasured_payloads_print_null_cov_null_budget_and_run_coverage(repo: Path, capsys):
    from crapkit.agent_fields import CHANGED_IN_2

    keys = {(c.payload, c.key) for c in CHANGED_IN_2}
    assert {("*", "cov"), ("next-item", "est_uncovered_paths"),
            ("brief --json", "est_uncovered_paths"), ("*", "remedy")} <= keys

    toml = repo / "crapkit.toml"
    toml.write_text(
        toml.read_text(encoding="utf-8") + '\n[[scope]]\nname = "opt"\npaths = ["opt"]\n'
        'languages = ["typescript"]\ncoverage_optional = true\n',
        encoding="utf-8", newline="\n",
    )
    (repo / "opt").mkdir(exist_ok=True)
    (repo / "opt" / "m.ts").write_text(KNOTTY, encoding="utf-8", newline="\n")
    commit_all(repo, "cc-only scope")
    seed_artifacts(repo)
    assert main(["coverage", "--reuse-artifacts", "--repo", str(repo)]) == 0
    capsys.readouterr()

    brief = run_json(repo, capsys, "brief", "opt/m.ts", "knotty", "--json")
    nxt = run_json(repo, capsys, "next-item")
    wl = run_json(repo, capsys, "worklist", "--json")
    exp = run_json(repo, capsys, "explain", "opt/m.ts", "knotty", "--json")

    assert (brief["unmeasured"], brief["scored"]["cov"], brief["est_uncovered_paths"]) == (
        True, None, None)
    assert brief["est_splits"] == 2
    assert (nxt["item"]["path"], nxt["item"]["cov"], nxt["item"]["est_uncovered_paths"],
            nxt["item"]["unmeasured"]) == ("opt/m.ts", None, None, True)
    (opt_row,) = [r for r in wl["active"] if r["path"] == "opt/m.ts"]
    assert opt_row["cov"] is None
    assert exp["functions"][0]["history"][0]["cov"] is None

    # Added function in rescore prints cov=None and remedy=run-coverage
    added = "\nexport function added(a: number, b: number): number {\n  if (a) return 1;\n  if (b) return 2;\n  return 0;\n}\n"
    (repo / "src" / "app.ts").write_text(
        (repo / "src" / "app.ts").read_text(encoding="utf-8") + added,
        encoding="utf-8", newline="\n",
    )
    rescore = run_json(repo, capsys, "rescore", "src/app.ts", "--gate", "--json")
    (added_row,) = [f for f in rescore["functions"] if f["function"].startswith("added")]
    assert (added_row["unmeasured"], added_row["cov"], added_row["remedy"]) == (
        True, None, "run-coverage")

    for name, sample in (("brief --json", brief), ("next-item", nxt), ("worklist --json", wl),
                         ("explain --json", exp), ("rescore --gate --json", rescore)):
        assert _undeclared(name, [sample]) == [], name
        assert _mistyped(name, [sample]) == [], name


def test_criterion_declaration_and_cov_description():
    from crapkit.score import CRITERIA

    assert len(mcp_server.tool_listing()) == 12
    expected_enum = (*CRITERIA, None)
    schemas = [
        _schema_at(_served("next-item"), "item.criterion"),
        _schema_at(_served("next-item"), "items[].criterion"),
        _schema_at(_served("brief --json"), "scored.criterion"),
        _schema_at(_served("worklist --json"), "active[].criterion"),
        _schema_at(_served("worklist --json"), "dormant_top[].criterion"),
        _schema_at(_served("explain --json"), "functions[].history[].criterion"),
        _schema_at(_served("rescore --gate --json"), "functions[].criterion"),
        PAYLOADS["next-item"]["item"]["properties"]["criterion"],
        PAYLOADS["brief --json"]["scored"]["properties"]["criterion"],
        PAYLOADS["worklist --json"]["active"]["items"]["properties"]["criterion"],
        PAYLOADS["worklist --batches --json"]["batches"]["items"]["properties"]["entries"]["items"]["properties"]["criterion"],
        PAYLOADS["explain --json"]["functions"]["items"]["properties"]["history"]["items"]["properties"]["criterion"],
        PAYLOADS["rescore --gate --json"]["functions"]["items"]["properties"]["criterion"],
        PAYLOADS["rescore --json"]["functions"]["items"]["properties"]["criterion"],
    ]
    for schema in schemas:
        assert _declared_types(schema) == ("string", "null")
        assert tuple(schema["enum"]) == expected_enum
        for word in ("0.9.0", "measured", "untested", "excluded", "no-lane", "cc-only"):
            assert word in schema["description"], (word, schema["description"])

    for payload, key in (("next-item", "item.cov"), ("brief --json", "scored.cov"),
                         ("worklist --json", "active[].cov"),
                         ("explain --json", "functions[].history[].cov"),
                         ("rescore --gate --json", "functions[].cov")):
        desc = _schema_at(_served(payload), key)["description"]
        assert "branch coverage inside the span" not in desc
        assert "branch coverage from the baseline run" not in desc
        assert "criterion" in desc


def test_mcp_next_item_and_brief_carry_criterion_and_validate_against_schema(tmp_path, capsys):
    import shutil
    from crapkit.score import CRITERIA

    jsonschema = pytest.importorskip("jsonschema")
    fixtures = ROOT / "tests" / "fixtures" / "criterion"
    cases = {
        "py-branch": [
            ("src/py/branch.py", "decide", "branch"),
            ("src/py/branch.py", "linear", "statement"),
            ("src/py/branch.py", "inline_fn", None),
            ("src/py/silent.py", "silent_fn", None),
            ("src/cc_only/mod.py", "optional_fn", None),
            ("src/unlaned/mod.py", "unlaned_fn", None),
        ],
        "py-statement": [
            ("src/stmt.py", "choose", "statement"),
            ("src/stmt.py", "plain", "statement"),
        ],
        "istanbul": [
            ("src/sample.js", "branching", "branch"),
            ("src/sample.js", "straight", "statement"),
            ("src/sample.js", "empty", "invoked"),
            ("src/sample.js", "pairA", None),
            ("src/sample.js", "pairB", None),
        ],
    }
    next_validator = jsonschema.Draft202012Validator(json.loads(json.dumps(_served("next-item"))))
    brief_validator = jsonschema.Draft202012Validator(json.loads(json.dumps(_served("brief --json"))))

    for name, rows in cases.items():
        dest = tmp_path / name
        shutil.copytree(fixtures / name, dest)
        toml = dest / "crapkit.toml"
        toml.write_text(
            toml.read_text(encoding="utf-8").replace("target = 6", "target = 1\nworklist_floor = 1"),
            encoding="utf-8", newline="\n",
        )
        git(dest, "init", "-q", "-b", "main")
        commit_all(dest, f"seed {name}")
        assert main(["coverage", "--reuse-artifacts", "--repo", str(dest)]) == 0
        capsys.readouterr()

        for args, cli_args in (({}, ("next-item",)), ({"top": 5}, ("next-item", "--top", "5"))):
            mcp_res = mcp_server._call_tool(dest, "get_next_item", args)
            assert mcp_res["isError"] is False, mcp_res["content"][0]["text"][-400:]
            body = mcp_res["structuredContent"]
            next_validator.validate(body)
            cli_body = run_json(dest, capsys, *cli_args)
            if "item" in body:
                assert body["item"]["criterion"] == cli_body["item"]["criterion"]
                assert body["item"]["criterion"] in (*CRITERIA, None)
            else:
                assert [i["criterion"] for i in body["items"]] == [
                    i["criterion"] for i in cli_body["items"]]

        for rel, fn_name, want in rows:
            mcp_res = mcp_server._call_tool(dest, "get_function_brief", {"path": rel, "name": fn_name})
            assert mcp_res["isError"] is False, mcp_res["content"][0]["text"][-400:]
            body = mcp_res["structuredContent"]
            brief_validator.validate(body)
            cli_body = run_json(dest, capsys, "brief", rel, fn_name, "--json")
            assert body["scored"]["criterion"] == cli_body["scored"]["criterion"] == want


def test_mcp_list_worklist_and_get_function_history_carry_criterion_and_validate(tmp_path, capsys):
    import shutil

    jsonschema = pytest.importorskip("jsonschema")
    fixtures = ROOT / "tests" / "fixtures" / "criterion"
    cases = {
        "py-branch": [
            ("src/py/branch.py", "decide", "branch"),
            ("src/py/branch.py", "linear", "statement"),
            ("src/py/branch.py", "inline_fn", None),
            ("src/py/silent.py", "silent_fn", None),
            ("src/cc_only/mod.py", "optional_fn", None),
            ("src/unlaned/mod.py", "unlaned_fn", None),
        ],
        "py-statement": [
            ("src/stmt.py", "choose", "statement"),
            ("src/stmt.py", "plain", "statement"),
        ],
        "istanbul": [
            ("src/sample.js", "branching", "branch"),
            ("src/sample.js", "straight", "statement"),
            ("src/sample.js", "empty", "invoked"),
            ("src/sample.js", "pairA", None),
            ("src/sample.js", "pairB", None),
        ],
    }
    wl_validator = jsonschema.Draft202012Validator(json.loads(json.dumps(_served("worklist --json"))))
    hist_validator = jsonschema.Draft202012Validator(json.loads(json.dumps(_served("explain --json"))))

    for name, rows in cases.items():
        dest = tmp_path / name
        shutil.copytree(fixtures / name, dest)
        toml = dest / "crapkit.toml"
        toml.write_text(
            toml.read_text(encoding="utf-8").replace("target = 6", "target = 1\nworklist_floor = 1"),
            encoding="utf-8", newline="\n",
        )
        git(dest, "init", "-q", "-b", "main")
        commit_all(dest, f"seed {name}")
        assert main(["coverage", "--reuse-artifacts", "--repo", str(dest)]) == 0
        capsys.readouterr()

        mcp_wl = mcp_server._call_tool(dest, "list_worklist", {})
        assert mcp_wl["isError"] is False, mcp_wl["content"][0]["text"][-400:]
        wl_body = mcp_wl["structuredContent"]
        wl_validator.validate(wl_body)
        cli_wl = run_json(dest, capsys, "worklist", "--json")
        assert [(e["path"], e["function"], e["criterion"]) for e in wl_body["active"]] == [
            (e["path"], e["function"], e["criterion"]) for e in cli_wl["active"]]
        by_fn = {(e["path"], e["function"].split("(")[0].strip()): e["criterion"] for e in wl_body["active"]}
        for rel, fn_name, want in rows:
            assert by_fn[(rel, fn_name)] == want, (name, fn_name)

        for rel, fn_name, want in rows:
            mcp_hist = mcp_server._call_tool(dest, "get_function_history", {"path": rel, "name": fn_name})
            assert mcp_hist["isError"] is False, mcp_hist["content"][0]["text"][-400:]
            hist_body = mcp_hist["structuredContent"]
            hist_validator.validate(hist_body)
            cli_hist = run_json(dest, capsys, "explain", rel, fn_name, "--json")
            assert [h["criterion"] for h in hist_body["functions"][0]["history"]] == [
                h["criterion"] for h in cli_hist["functions"][0]["history"]] == [want]


def test_mcp_check_gate_carries_criterion_and_matches_rescore_gate_json(tmp_path, capsys):
    """check_gate validates against its output schema and its functions[] equal
    rescore --gate --json's across untouched and edited working-tree files."""
    import shutil

    jsonschema = pytest.importorskip("jsonschema")
    fixtures = ROOT / "tests" / "fixtures" / "criterion"
    gate_validator = jsonschema.Draft202012Validator(
        json.loads(json.dumps(_served("rescore --gate --json"))))
    files = {
        "py-branch": ["src/py/branch.py", "src/py/silent.py", "src/cc_only/mod.py", "src/unlaned/mod.py"],
        "py-statement": ["src/stmt.py"],
        "istanbul": ["src/sample.js"],
    }

    for name, rels in files.items():
        dest = tmp_path / name
        shutil.copytree(fixtures / name, dest)
        git(dest, "init", "-q", "-b", "main")
        commit_all(dest, f"seed {name}")
        assert main(["coverage", "--reuse-artifacts", "--repo", str(dest)]) == 0
        capsys.readouterr()

        for rel in rels:
            mcp_res = mcp_server._call_tool(dest, "check_gate", {"path": rel})
            assert mcp_res["isError"] is False, mcp_res["content"][0]["text"][-400:]
            body = mcp_res["structuredContent"]
            gate_validator.validate(body)
            cli_body = run_json(dest, capsys, "rescore", rel, "--gate", "--json")
            assert body["functions"] == cli_body["functions"]
            assert all("criterion" in row for row in body["functions"])

        if name == "py-branch":
            branch_py = dest / "src" / "py" / "branch.py"
            branch_py.write_text(
                branch_py.read_text(encoding="utf-8") + "\ndef extra(v):\n    return v + 1\n",
                encoding="utf-8", newline="\n",
            )
            mcp_res = mcp_server._call_tool(dest, "check_gate", {"path": "src/py/branch.py"})
            assert mcp_res["isError"] is False, mcp_res["content"][0]["text"][-400:]
            body = mcp_res["structuredContent"]
            gate_validator.validate(body)
            cli_body = run_json(dest, capsys, "rescore", "src/py/branch.py", "--gate", "--json")
            assert body["functions"] == cli_body["functions"]
            by_name = {r["function"].split("(")[0].strip(): r for r in body["functions"]}
            assert by_name["decide"]["criterion"] == "branch"
            assert by_name["linear"]["criterion"] == "statement"
            assert (by_name["extra"]["criterion"], by_name["extra"]["unmeasured"]) == (None, True)


def test_record_fields_declaration_and_mcp_schemas():
    assert len(mcp_server.tool_listing()) == 12
    expected_val_types = ("string", "number", "integer", "boolean", "null")
    schemas = [
        _schema_at(_served("next-item"), "item.fields"),
        _schema_at(_served("next-item"), "items[].fields"),
        _schema_at(_served("brief --json"), "fields"),
        _schema_at(_served("worklist --json"), "active[].fields"),
        _schema_at(_served("worklist --json"), "dormant_top[].fields"),
        PAYLOADS["next-item"]["item"]["properties"]["fields"],
        PAYLOADS["next-item"]["items"]["items"]["properties"]["fields"],
        PAYLOADS["brief --json"]["fields"],
        PAYLOADS["brief --batch"]["packets"]["items"]["properties"]["fields"],
        PAYLOADS["worklist --json"]["active"]["items"]["properties"]["fields"],
        PAYLOADS["worklist --batches --json"]["batches"]["items"]["properties"]["entries"]["items"]["properties"]["fields"],
    ]
    for schema in schemas:
        assert _declared_types(schema) == ("object",)
        assert _declared_types(schema["additionalProperties"]) == expected_val_types
        assert "0.9.0" in schema["description"]

    assert "fields" not in PAYLOADS["rescore --json"]["functions"]["items"]["properties"]
    assert "fields" not in PAYLOADS["rescore --gate --json"]["functions"]["items"]["properties"]
    assert "fields" not in PAYLOADS["explain --json"]["functions"]["items"]["properties"]


def test_mcp_results_with_record_fields_validate_against_output_schema(tmp_path, capsys):
    import shutil
    from crapkit.keys import lookup
    from crapkit.store import SnapshotStore

    jsonschema = pytest.importorskip("jsonschema")
    dest = tmp_path / "py-branch"
    shutil.copytree(ROOT / "tests" / "fixtures" / "criterion" / "py-branch", dest)
    toml = dest / "crapkit.toml"
    toml.write_text(
        toml.read_text(encoding="utf-8").replace("target = 6", "target = 1\nworklist_floor = 1"),
        encoding="utf-8",
        newline="\n",
    )
    git(dest, "init", "-q", "-b", "main")
    commit_all(dest, "seed")
    assert main(["coverage", "--reuse-artifacts", "--repo", str(dest)]) == 0
    capsys.readouterr()

    store = SnapshotStore(dest / ".crapkit" / "crap.sqlite")
    run_id = store.list_runs()[-1]["id"]
    rows = store.read_scored(run_id)
    values = {
        lookup(r): {
            "acme.span": r.end - r.start + 1,
            "acme.ratio": 0.25,
            "acme.label": r.path,
            "acme.ok": r.ccn == 1,
            "acme.missing": None,
        }
        for r in rows
    }
    store.write_fields(run_id, values, kinds={
        "acme.span": "int", "acme.ratio": "float", "acme.label": "str",
        "acme.ok": "bool", "acme.missing": "str",
    })

    for payload, tool, args in (
        ("next-item", "get_next_item", {}),
        ("next-item", "get_next_item", {"top": 2}),
        ("brief --json", "get_function_brief", {"path": "src/py/branch.py", "name": "decide"}),
        ("worklist --json", "list_worklist", {}),
    ):
        validator = jsonschema.Draft202012Validator(json.loads(json.dumps(_served(payload))))
        res = mcp_server._call_tool(dest, tool, args)
        assert res["isError"] is False, res["content"][0]["text"][-400:]
        body = res["structuredContent"]
        validator.validate(body)
        if tool == "get_next_item" and "item" in body:
            assert "fields" in body["item"] and body["item"]["fields"]["acme.missing"] is None
        elif tool == "get_next_item":
            assert body["items"] and all("fields" in it for it in body["items"])
        elif tool == "get_function_brief":
            assert body["fields"]["acme.span"] == body["scored"]["end"] - body["scored"]["start"] + 1
            assert body["fields"]["acme.missing"] is None
        else:
            assert body["active"] and all("fields" in r for r in body["active"])


def test_mcp_budget_cuts_large_fields_map_without_wiping_error_or_dotting_keys():
    payload = {
        "schema": 2,
        "status": "ok",
        "exit": 0,
        "error": {
            "kind": "k" * 3000,
            "message": "m" * 3000,
            "unread_files": [{"path": f"f{i}.py", "reason": "bad", "dirty": False} for i in range(400)],
        },
        "fields": {f"acme.f{i:03d}": "v" * 500 for i in range(400)},
    }
    cut = mcp_server._budgeted(payload, lambda: "crapkit brief --json")
    assert mcp_server._text_chars(cut) <= mcp_server.ANSWER_CHARS
    assert "kind" in cut["error"] and "message" in cut["error"]
    assert "fields" in cut["truncated"]["fields"]
    assert not any(k.startswith("fields.") for k in cut["truncated"]["fields"])
    assert "error" not in cut["truncated"]["fields"]


def test_mcp_budget_counts_omits_children_dropped_by_truncated_parent_dict():
    payload = {
        "schema": 2,
        "status": "ok",
        "exit": 0,
        "box": {**{f"k{i:03d}": i for i in range(800)}, "tail_str": "x" * 3000},
    }
    cut = mcp_server._budgeted(payload, lambda: "crapkit brief --json")
    assert mcp_server._text_chars(cut) <= mcp_server.ANSWER_CHARS
    assert "box" in cut["truncated"]["fields"]
    assert "tail_str" not in cut["box"]
    assert "box.tail_str" not in cut["truncated"]["fields"]


def test_mutate_exit_5_schema_declarations_and_changed_in_2(capsys):
    from crapkit.agent_fields import CHANGED_IN_2

    keys = {(c.payload, c.key) for c in CHANGED_IN_2}
    assert {("mutate --json", "killed"), ("mutate --json", "no_verdict")} <= keys
    mutate = PAYLOADS["mutate --json"]
    assert "no_verdict" in mutate["killed"]["description"]
    assert "outside killed" in mutate["no_verdict"]["description"]
    assert "inside killed" not in mutate["no_verdict"]["description"]
    sample = _mutate_payload(capsys)
    assert (sample["mutants"], sample["killed"], sample["survived"],
            sample["timed_out"], sample["no_verdict"]) == (2, 0, 1, 0, 1)
    assert sample["killed"] + sample["survived"] + sample["no_verdict"] == sample["mutants"]
    assert _undeclared("mutate --json", [sample]) == []
    assert _mistyped("mutate --json", [sample]) == []


def test_stale_schema_declares_boolean_or_null_and_registers_changed_in_2():
    from crapkit.agent_fields import CHANGED_IN_2

    payloads = ("next-item", "brief --json", "brief --batch", "worklist --json",
                "worklist --batches --json")
    keys = {(c.payload, c.key) for c in CHANGED_IN_2}
    for name in payloads:
        assert PAYLOADS[name]["stale"]["type"] == ("boolean", "null"), name
        assert (name, "stale") in keys, name


@NOT_UTF8_NAMES
def test_analysis_version_table_declarations_and_payloads(payloads):
    from crapkit.agent_fields import CHANGED_IN_2
    from crapkit.analyze import ANALYSIS_VERSIONS
    from crapkit.coverage_format import READER_VERSIONS

    keys = {(c.payload, c.key) for c in CHANGED_IN_2}
    for name in ("doctor --json", "brief --json", "brief --batch", VERSION):
        assert (name, "analysis_version") in keys, name
    for schema in (PAYLOADS["doctor --json"]["analysis_version"],
                   PAYLOADS[VERSION]["analysis_version"],
                   PAYLOADS["brief --json"]["versions"]["properties"]["analysis_version"]):
        assert schema["type"] == "object"
        assert set(schema["properties"]) == {"languages", "readers"}
        for part in ("languages", "readers"):
            assert schema["properties"][part]["additionalProperties"]["type"] == "integer"

    full = {"languages": dict(ANALYSIS_VERSIONS), "readers": dict(READER_VERSIONS)}
    for name in ("doctor --json", VERSION):
        for sample in payloads[name]:
            assert sample["analysis_version"] == full
            assert "analysis_versions" not in sample and "reader_versions" not in sample

    brief = payloads["brief --json"][0]
    assert brief["versions"]["analysis_version"] == {
        "languages": {"typescript": ANALYSIS_VERSIONS["typescript"]},
        "readers": {"istanbul": READER_VERSIONS["istanbul"]}}
    assert "analysis_versions" not in brief["versions"]
    assert "reader_versions" not in brief["versions"]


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


def test_coverage_lane_counts_declare_null_and_match_elementtree_oracle(repo: Path, capsys):
    """coverage --json always carries the four lane result keys, null when absent
    and matching ElementTree when counted, 0 included where 0 was counted."""
    import hashlib
    from crapkit.agent_fields import CHANGED_IN_2
    from crapkit.lane_results import read_results

    lane_props = PAYLOADS["coverage --json"]["lanes"]["additionalProperties"]["properties"]
    assert lane_props["tests_total"]["type"] == ("integer", "null")
    assert lane_props["tests_skipped"]["type"] == ("integer", "null")
    assert lane_props["failures"]["type"] == ("array", "null")
    assert lane_props["results_artifact_sha256"]["type"] == ("string", "null")
    changed_keys = {(c.payload, c.key) for c in CHANGED_IN_2}
    assert {
        ("coverage --json", "lanes.*.tests_total"),
        ("coverage --json", "lanes.*.tests_skipped"),
        ("coverage --json", "lanes.*.failures"),
        ("coverage --json", "lanes.*.results_artifact_sha256"),
        ("doctor --json", "lanes[].seconds"),
    } <= changed_keys

    seed_artifacts(repo)
    # 1) No results_artifact declared -> all four keys present and None.
    no_decl = run_json(repo, capsys, "coverage", "--reuse-artifacts", "--json")
    unit = no_decl["lanes"]["unit"]
    assert {k: unit[k] for k in ("tests_total", "tests_skipped", "failures", "results_artifact_sha256")} == {
        "tests_total": None, "tests_skipped": None, "failures": None, "results_artifact_sha256": None,
    }
    assert _undeclared("coverage --json", [no_decl]) == [] and _mistyped("coverage --json", [no_decl]) == []

    # Declare results_artifact = "junit.xml" on the unit lane.
    toml = repo / "crapkit.toml"
    toml.write_text(
        toml.read_text(encoding="utf-8").replace(
            'artifact = "coverage/unit.json"',
            'artifact = "coverage/unit.json"\nresults_artifact = "junit.xml"', 1),
        encoding="utf-8", newline="\n",
    )
    commit_all(repo, "declare junit")

    # 2) Reused junit that is gone -> all four keys present and None.
    gone = run_json(repo, capsys, "coverage", "--reuse-artifacts", "--json")
    unit_gone = gone["lanes"]["unit"]
    assert {k: unit_gone[k] for k in ("tests_total", "tests_skipped", "failures", "results_artifact_sha256")} == {
        "tests_total": None, "tests_skipped": None, "failures": None, "results_artifact_sha256": None,
    }
    assert read_results(unit_gone) == (None, None, None, frozenset(), None)

    # 3) Reused junit with zero testcases -> all four keys present and None.
    (repo / "junit.xml").write_bytes(b'<testsuite name="t" tests="0"></testsuite>')
    zero = run_json(repo, capsys, "coverage", "--reuse-artifacts", "--json")
    unit_zero = zero["lanes"]["unit"]
    assert {k: unit_zero[k] for k in ("tests_total", "tests_skipped", "failures", "results_artifact_sha256")} == {
        "tests_total": None, "tests_skipped": None, "failures": None, "results_artifact_sha256": None,
    }
    assert read_results(unit_zero) == (None, None, None, frozenset(), None)

    # 4) Counted junit (0 skipped, 0 failures) -> numbers match ElementTree, 0 included.
    raw = (b'<testsuite name="t" tests="2">'
           b'<testcase classname="t" name="a"/><testcase classname="t" name="b"/></testsuite>')
    (repo / "junit.xml").write_bytes(raw)
    counted = run_json(repo, capsys, "coverage", "--reuse-artifacts", "--json")
    unit_counted = counted["lanes"]["unit"]
    et_total, et_skipped, et_failed = _et_junit_counts(raw)
    assert (unit_counted["tests_total"], unit_counted["tests_skipped"], unit_counted["failures"],
            unit_counted["results_artifact_sha256"]) == (
        et_total, et_skipped, et_failed, hashlib.sha256(raw).hexdigest())
    assert read_results(unit_counted) == (et_total, et_skipped, frozenset(et_failed), frozenset(), None)
    assert _undeclared("coverage --json", [gone, zero, counted]) == []
    assert _mistyped("coverage --json", [gone, zero, counted]) == []


# `brief --batch` embeds `_BRIEF` verbatim as `packets[]` so clients parse one packet
# shape, while `_batch_rows` filters out open claims (`_unclaimed`). Its null form is
# therefore printed on `brief --json` rather than inside a batch packet.
_SHARED_PACKET_UNREACHABLE_NULLS = {
    ("brief --batch", "packets[].attempts[].closed"): ("brief --json", "attempts[].closed"),
}


@NOT_UTF8_NAMES
def test_every_declared_nullable_field_prints_null_in_fixtures(payloads):
    """Every declared field whose types include null prints null in at least one fixture payload,
    and every field made nullable in this change prints both null and non-null forms."""
    by_key = {(f.payload, f.key): f for f in FIELDS}
    missing_null = [
        f"{f.payload} {f.key}"
        for f in FIELDS
        if f.nullable
        and (f.payload, f.key) not in _SHARED_PACKET_UNREACHABLE_NULLS
        and True not in _null_forms(payloads, f)
    ]
    assert missing_null == [], "\n".join(missing_null)
    for alias, source in _SHARED_PACKET_UNREACHABLE_NULLS.items():
        assert by_key[alias].nullable and True in _null_forms(payloads, by_key[source]), alias

    both_forms = (
        ("coverage --json", "lanes.*.tests_total"),
        ("coverage --json", "lanes.*.tests_skipped"),
        ("coverage --json", "lanes.*.failures"),
        ("coverage --json", "lanes.*.results_artifact_sha256"),
        ("doctor --json", "lanes[].seconds"),
    )
    assert {k: _null_forms(payloads, by_key[k]) for k in both_forms} == {
        k: {True, False} for k in both_forms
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


def test_step_coverage_declaration_types_cov_non_nullable_and_has_no_mcp_tool():
    assert "step-coverage --json" in PAYLOADS
    assert "step-coverage --last --json" in PAYLOADS
    assert "step-coverage --json" not in MCP_TOOLS
    assert "step-coverage --last --json" not in MCP_TOOLS
    cov_field = _declared("step-coverage --json")["functions[].cov"]
    assert cov_field.types == ("number",) and not cov_field.nullable
    sample = {
        "schema": 2, "status": "ok", "exit": 0, "tree": "a" * 40, "commit": "b" * 40,
        "parent": "c" * 40, "requested_at": "2026-12-07T08:00:00.000000Z", "deadline": 300,
        "delivery": "fresh", "moved_files": [], "git_error": None, "reused": False,
        "scopes": [], "unread_files": [], "writes_run": False,
        "functions": [{"path": "pkg/a.py", "function": "f()", "line": 1, "ccn": 1, "crap": 1.0,
                       "cov": None, "uncovered_changed_lines": [], "loaded": False, "remedy": "ok"}],
    }
    assert _mistyped("step-coverage --json", [sample]) == ["step-coverage --json functions[].cov = None"]


def test_step_coverage_last_json_delivery_state_goldens(tmp_path, capsys, monkeypatch):
    """Exact masked schema-2 goldens for every `--last --json` delivery state:
    none, fresh, moved, unknown and expired, plus `reused: true` on re-measure."""
    from datetime import datetime, timedelta, timezone
    from crapkit import lane_sources
    from crapkit.errors import GitError

    repo_dir = _step_repo(tmp_path / "states")

    code, none_doc, _ = _run_step(repo_dir, capsys, "--last")
    assert code == 0
    assert _mask_step(none_doc) == {
        "schema": 2, "status": "ok", "exit": 0, "tree": "", "commit": "", "parent": "",
        "requested_at": "", "deadline": 0, "delivery": "none", "moved_files": [],
        "git_error": None, "reused": False, "scopes": [], "functions": [],
        "unread_files": [], "writes_run": False,
    }

    _append_bytes(repo_dir / "pkg" / "calc.py", _STEP_BAND)
    _append_bytes(repo_dir / "drive.py", "pkg.calc.band_of(95, 0)\n")
    _run_step(repo_dir, capsys)
    _, reused_doc, _ = _run_step(repo_dir, capsys)
    assert reused_doc["reused"] is True and reused_doc["delivery"] == "fresh"

    expected_base = json.loads((STEP_GOLDENS / "01_demo_ok.json").read_text(encoding="utf-8"))
    _, fresh_doc, _ = _run_step(repo_dir, capsys, "--last")
    assert _mask_step(fresh_doc) == expected_base

    _append_bytes(repo_dir / "pkg" / "calc.py", "\n# moved\n")
    _, moved_doc, _ = _run_step(repo_dir, capsys, "--last")
    assert _mask_step(moved_doc) == {**expected_base, "delivery": "moved", "moved_files": ["pkg/calc.py"]}

    with monkeypatch.context() as patch:
        def fail_moved(root, recorded, listed=(), within=()):
            raise GitError("fatal: bad index")

        patch.setattr(lane_sources, "moved", fail_moved)
        _, unknown_doc, _ = _run_step(repo_dir, capsys, "--last")
    assert _mask_step(unknown_doc) == {**expected_base, "delivery": "unknown", "git_error": "fatal: bad index"}

    answer_path = repo_dir / ".crapkit" / "step-coverage" / "answer.json"
    saved = json.loads(answer_path.read_text(encoding="utf-8"))
    saved["requested_at"] = (datetime.now(timezone.utc) - timedelta(seconds=600)).strftime(
        "%Y-%m-%dT%H:%M:%S.%fZ")
    answer_path.write_text(json.dumps(saved), encoding="utf-8")
    _, expired_doc, _ = _run_step(repo_dir, capsys, "--last")
    assert _mask_step(expired_doc) == {**expected_base, "delivery": "expired"}


def test_step_coverage_json_goldens(tmp_path, capsys):
    # 1) Demo-fixture answer: status ok, exit 0
    demo = _step_repo(tmp_path / "demo")
    _append_bytes(demo / "pkg" / "calc.py", _STEP_BAND)
    _append_bytes(demo / "drive.py", "pkg.calc.band_of(95, 0)\n")
    code, doc, _ = _run_step(demo, capsys)
    assert (code, doc["status"], doc["writes_run"]) == (0, "ok", False)
    _check_step_golden("01_demo_ok.json", doc)

    # 2) Unloaded file: loaded false, cov 0.0 (never null)
    unloaded = _step_repo(tmp_path / "unloaded")
    (unloaded / "pkg" / "fresh.py").write_bytes(_STEP_FRESH.encode("utf-8"))
    code, doc, _ = _run_step(unloaded, capsys)
    assert (code, doc["status"]) == (0, "ok")
    assert doc["functions"][0]["loaded"] is False and doc["functions"][0]["cov"] == 0.0
    assert type(doc["functions"][0]["cov"]) is float
    _check_step_golden("02_unloaded.json", doc)

    # 3) Unread file: dirty always true
    unread = _step_repo(tmp_path / "unread")
    (unread / "pkg" / "broken.ts").write_bytes(UNREAD_TS)
    code, step_answer, _ = _run_step(unread, capsys)
    assert (code, step_answer["status"]) == (0, "ok")
    assert len(step_answer["unread_files"]) == 1 and sorted(step_answer["unread_files"][0]) == ["dirty", "path", "reason"]
    assert step_answer["unread_files"][0]["dirty"] is True
    _check_step_golden("03_unread.json", step_answer)

    # 4) Runner exit 1: status fail, exit 1, with rows from the artifact
    failed = _step_repo(tmp_path / "failed", exit_code=1)
    _append_bytes(failed / "pkg" / "calc.py", _STEP_BAND)
    _append_bytes(failed / "drive.py", "pkg.calc.band_of(95, 0)\n")
    code, doc, _ = _run_step(failed, capsys)
    assert (code, doc["status"], len(doc["functions"])) == (1, "fail", 1)
    _check_step_golden("04_runner_exit_1.json", doc)

    # 5) Empty step (no changed function)
    empty = _step_repo(tmp_path / "empty")
    code, doc, _ = _run_step(empty, capsys)
    assert (code, doc["status"], doc["functions"], doc["scopes"]) == (0, "ok", [], [])
    _check_step_golden("05_empty_step.json", doc)

    # 6) Exit 3: no template for the named FILE's scope; error.message matches text mode
    no_tmpl = _step_repo(tmp_path / "no_tmpl")
    _append_bytes(no_tmpl / "other" / "x.py", "\n")
    text_code = main(["step-coverage", "other/x.py", "--repo", str(no_tmpl)])
    text_err = capsys.readouterr().err.strip().removeprefix("crapkit: ")
    code, doc, _ = _run_step(no_tmpl, capsys, "other/x.py")
    assert (text_code, code, doc["status"], doc["error"]["kind"]) == (3, 3, "error", "config")
    assert doc["error"]["message"] == text_err
    _check_step_golden("06_exit_3_no_template.json", doc)

    # 7) Exit 5: template exited 0 and wrote no artifact; error.message matches text mode
    no_art = _step_repo(tmp_path / "no_art", exit_code=0, write_art=False)
    _append_bytes(no_art / "pkg" / "calc.py", _STEP_BAND)
    text_code = main(["step-coverage", "--repo", str(no_art)])
    text_err = capsys.readouterr().err.strip().removeprefix("crapkit: ")
    code, doc, _ = _run_step(no_art, capsys)
    assert (text_code, code, doc["status"], doc["error"]["kind"]) == (5, 5, "error", "tool")
    assert doc["error"]["message"] == text_err
    _check_step_golden("07_exit_5_no_artifact.json", doc)


def test_step_coverage_json_file_args_and_no_args_share_item_shape(tmp_path, capsys):
    repo_dir = _step_repo(tmp_path / "both")
    _append_bytes(repo_dir / "pkg" / "calc.py", _STEP_BAND)
    _append_bytes(repo_dir / "drive.py", "pkg.calc.band_of(95, 0)\n")
    (repo_dir / "pkg" / "fresh.py").write_bytes(_STEP_FRESH.encode("utf-8"))

    code_all, doc_all, _ = _run_step(repo_dir, capsys)
    code_one, doc_one, _ = _run_step(repo_dir, capsys, "pkg/calc.py")

    assert (code_all, code_one) == (0, 0)
    assert sorted(doc_all) == sorted(doc_one)
    assert sorted(doc_all["scopes"][0]) == sorted(doc_one["scopes"][0])
    assert sorted(doc_all["functions"][0]) == sorted(doc_one["functions"][0])
    assert doc_one["functions"] == [row for row in doc_all["functions"] if row["path"] == "pkg/calc.py"]


def test_brief_commands_step_coverage_declaration_and_mcp_validation(tmp_path, capsys):
    """commands.step_coverage is declared on brief --json and brief --batch packets
    only (never on next-item), validates against get_function_brief's output schema
    in both null and configured states, and keeps the MCP tool count at 12."""
    jsonschema = pytest.importorskip("jsonschema")

    assert len(mcp_server.tool_listing()) == 12
    field = added_field("brief --json", "commands.step_coverage")
    assert field.types == ("string", "null")
    assert added_field("brief --batch", "packets[].commands.step_coverage").types == ("string", "null")
    assert _schema_at(_served("brief --json"), "commands.step_coverage") == field.schema()
    assert "step_coverage" not in PAYLOADS["next-item"]["commands"]["properties"]
    assert "step_coverage" not in _served("next-item")["properties"]["commands"]["properties"]

    validator = jsonschema.Draft202012Validator(json.loads(json.dumps(_served("brief --json"))))
    dest = _step_repo(tmp_path / "step-brief")
    assert main(["coverage", "--repo", str(dest)]) == 0
    capsys.readouterr()

    for path, name, want in (("pkg/calc.py", "double", "crapkit step-coverage pkg/calc.py"),
                             ("other/x.py", "x", None)):
        res = mcp_server._call_tool(dest, "get_function_brief", {"path": path, "name": name})
        assert res["isError"] is False, res["content"][0]["text"][-400:]
        body = res["structuredContent"]
        validator.validate(body)
        assert body["commands"]["step_coverage"] == want
        assert "step_coverage_note" not in body["commands"]
        cli_body = run_json(dest, capsys, "brief", path, name, "--json")
        assert cli_body["commands"]["step_coverage"] == want


