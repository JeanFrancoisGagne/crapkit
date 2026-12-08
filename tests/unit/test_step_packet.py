"""Unit, contract, variation, golden, and accuracy tests for the step packet.

Covers `step.render_text` and the last-run coverage fields on `StepResult`:
- 30-breach byte cap (<= 2,000 bytes), rest-line count, and exact UTF-8 byte size.
- Recipe contract: tests-first line, three gaming shapes, no "mark the debt",
  capitalized Ceiling, and `--reason` spelled through `invocation._self`.
- Purity: deterministic bytes and no `open`, `subprocess`, or `SnapshotStore` calls.
- Grep guard: no `** 3` and no `(1 -` in `src/crapkit/step.py`.
- Variations: empty store, needs-migration store (bytes unchanged), newly added
  function absent from last run, held-out run newer than coverage run, and
  `history.status == "same"` kept in JSON but omitted from text.
- Accuracy: hand-computed golden on the demo fixture, equality with `brief --json`,
  and equality with `rescore FILE --json` on the same tree and run.
- Packet text goldens beside every JSON golden under `tests/goldens/step/`.
"""
from __future__ import annotations

import builtins
import json
import re
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from crapkit import invocation, step
from crapkit.cli import main
from crapkit.store import SnapshotStore

ROOT = Path(__file__).resolve().parents[2]
STEP_SRC = ROOT / "src" / "crapkit" / "step.py"
GOLDENS = ROOT / "tests" / "goldens" / "step"
DEMO_FIXTURE = ROOT / "tools" / "demo" / "fixture"

_BYTE_LINE = re.compile(r"^packet: (\d+) bytes \((\d+) left out, cap (\d+)\)$", re.MULTILINE)
_REST_LINE = re.compile(r"^  \.\.\. (\d+) more row\(s\) left out$", re.MULTILINE)

TOML_NO_LANE = """[crapkit]
target = 6

[[scope]]
name = "calc"
paths = ["calc"]
languages = ["python"]
"""

CLEAN = "def grade(n):\n    if n > 1:\n        return n + 1\n    return n\n"


def _sprawl(name: str, branches: int) -> str:
    body = "".join(f"    if n == {i}:\n        n += {i}\n" for i in range(1, branches + 1))
    return f"def {name}(n):\n{body}    return n\n"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True,
                   text=True, encoding="utf-8")


def _write(repo: Path, rel: str, text: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _commit(repo: Path, msg: str = "base") -> None:
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", msg)


def _init_repo(repo: Path, toml: str = TOML_NO_LANE, source: str = CLEAN) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "core.autocrlf", "false")
    _write(repo, "crapkit.toml", toml)
    _write(repo, ".gitignore", ".crapkit/\n")
    _write(repo, "calc/grade.py", source)
    _commit(repo)
    return repo


def _demo_repo_with_lane(repo: Path) -> Path:
    shutil.copytree(DEMO_FIXTURE, repo)
    _write(repo, ".gitignore", ".crapkit/\n.coverage\n__pycache__/\n")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "core.autocrlf", "false")
    toml = (
        '[crapkit]\n'
        'target = 6\n\n'
        '[[scope]]\n'
        'name = "calc"\n'
        'paths = ["calc"]\n'
        'languages = ["python"]\n\n'
        '[[lane]]\n'
        'name = "py"\n'
        f'command = "{sys.executable.replace(chr(92), "/")} -m pytest -q '
        '--cov=calc --cov-branch --cov-report=json:.crapkit/cov/py.json"\n'
        'artifact = ".crapkit/cov/py.json"\n'
        'parser = "coveragepy"\n'
        'scopes = ["calc"]\n'
        'container_ok = true\n'
    )
    _write(repo, "crapkit.toml", toml)
    _commit(repo)
    return repo


def _run_cli(repo: Path, capsys, *argv: str) -> tuple[int, str, str]:
    code = main([*argv, "--repo", str(repo)])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _make_30_breach_doc() -> dict:
    functions = [
        {
            "path": "calc/big.py",
            "line": 1 + i * 10,
            "handle": f"handler_{i:02d}( alpha , beta , gamma )",
            "ccn": 7 + (i % 8),
            "finding": "over_ceiling",
            "mark": None,
            "base_ccn": None,
            "carried_from": None,
            "mark_ambiguity": None,
            "crap": round(10.0 + i * 3.5, 4),
            "cov": 0.5,
            "crap_bounds": None,
            "history": {"status": "new", "was": None},
        }
        for i in range(30)
    ]
    return {
        "event": "end",
        "session": "sess-30",
        "step": 1,
        "outcome": "advice",
        "coverage_source": "last_run",
        "store": None,
        "cap_bytes": 2000,
        "roots": [
            {
                "root": "/home/user/repo",
                "files": [
                    {
                        "path": "calc/big.py",
                        "scope": "calc",
                        "ceiling": 6,
                        "state": "judged",
                        "reason": None,
                    }
                ],
                "functions": functions,
            }
        ],
    }


def _parse_packet_footer(text: str) -> tuple[int, int, int]:
    match = _BYTE_LINE.search(text)
    assert match is not None, f"missing packet byte line in:\n{text}"
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


# --- 30-breach cap, ordering, rest count, and byte count ---------------------


def test_30_breach_result_stays_under_2000_bytes_counts_omitted_and_matches_utf8_length(monkeypatch):
    monkeypatch.setattr(invocation, "_self", lambda: "crapkit")
    doc = _make_30_breach_doc()

    text = step.render_text(doc)
    encoded = text.encode("utf-8")
    printed_bytes, left_out, cap = _parse_packet_footer(text)
    rest = _REST_LINE.search(text)

    assert len(doc["roots"][0]["functions"]) == 30
    assert cap == 2000
    assert len(encoded) <= 2000
    assert printed_bytes == len(encoded)
    assert rest is not None and int(rest.group(1)) == left_out > 0
    shown_rows = [line for line in text.splitlines() if line.startswith("  ccn ")]
    assert len(shown_rows) + left_out == 30
    # Highest CRAP first: handler_29 (crap 111.5) comes before handler_28 (108.0)
    assert "handler_29(" in shown_rows[0]
    assert "handler_28(" in shown_rows[1]


# --- recipe contract tests ---------------------------------------------------


@pytest.mark.parametrize("spelling", [
    "crapkit",
    "uvx crapkit",
    "/opt/venv/bin/python -P -m crapkit",
])
def test_packet_recipe_contract_and_invocation_self_spelling(monkeypatch, spelling):
    monkeypatch.setattr(invocation, "_self", lambda: spelling)
    doc = _make_30_breach_doc()
    doc["roots"][0]["functions"] = doc["roots"][0]["functions"][:1]

    text = step.render_text(doc)

    assert "Make failing tests pass first" in text
    for shape in ("assertion-free tests", "one-line wrappers", "weakened tests"):
        assert shape in text, f"missing gaming shape {shape!r}"
    assert "mark the debt" not in text.lower()
    assert "Ceiling" in text
    expected_debt = f"{spelling} ratchet seed --reason TEXT"
    assert expected_debt in text
    assert "which the pull request shows its reviewer" in text


# --- purity and formula grep -------------------------------------------------


def test_render_text_is_pure_and_touches_no_files_subprocesses_or_store(monkeypatch):
    monkeypatch.setattr(invocation, "_self", lambda: "crapkit")
    doc = _make_30_breach_doc()
    first = step.render_text(doc)

    def forbid(*args, **kwargs):
        raise AssertionError("render_text must stay pure")

    monkeypatch.setattr(builtins, "open", forbid)
    monkeypatch.setattr(subprocess, "run", forbid)
    monkeypatch.setattr(subprocess, "Popen", forbid)
    monkeypatch.setattr(SnapshotStore, "__init__", forbid)
    monkeypatch.setattr(SnapshotStore, "read_only", classmethod(forbid))

    second = step.render_text(doc)

    assert first.encode("utf-8") == second.encode("utf-8")


def test_step_py_writes_no_crap_formula():
    source = STEP_SRC.read_text(encoding="utf-8")

    assert "** 3" not in source
    assert "(1 -" not in source


# --- variations: empty store, needs-migration, new fn, held-out, same --------


def test_empty_store_shows_ccn_and_crap_bounds_and_names_crapkit_coverage(tmp_path, monkeypatch):
    monkeypatch.setattr(invocation, "_self", lambda: "crapkit")
    repo = _init_repo(tmp_path / "empty_store")
    db = repo / ".crapkit" / "crap.sqlite"
    db.parent.mkdir(parents=True, exist_ok=True)
    store = SnapshotStore(db)
    store.close()
    _write(repo, "calc/grade.py", _sprawl("sprawl", 7))

    result = step.run(step.StepEvent("end", repo, "s1", ("calc/grade.py",)))
    doc = result.to_dict()
    fn = doc["roots"][0]["functions"][0]
    text = step.render_text(doc)

    assert doc["coverage_source"] == "none"
    assert doc["store"] is None
    assert doc["cap_bytes"] == 2000
    assert fn["crap"] is None and fn["cov"] is None
    assert fn["crap_bounds"] == {"low": 8.0, "high": 72.0}
    assert "ccn 8" in text
    assert "8.0..72.0" in text
    assert "crapkit coverage" in text


def test_needs_migration_store_shows_bounds_names_coverage_and_leaves_bytes_unchanged(tmp_path, monkeypatch):
    monkeypatch.setattr(invocation, "_self", lambda: "crapkit")
    repo = _init_repo(tmp_path / "legacy_store")
    db = repo / ".crapkit" / "crap.sqlite"
    db.parent.mkdir(parents=True, exist_ok=True)
    # Build a minimal legacy SQLite database missing current tables/columns.
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE runs (id INTEGER PRIMARY KEY, commit_sha TEXT)")
    conn.commit()
    conn.close()
    before_bytes = db.read_bytes()
    _write(repo, "calc/grade.py", _sprawl("sprawl", 7))

    result = step.run(step.StepEvent("end", repo, "s1", ("calc/grade.py",)))
    doc = result.to_dict()
    fn = doc["roots"][0]["functions"][0]
    text = step.render_text(doc)

    assert db.read_bytes() == before_bytes
    assert doc["coverage_source"] == "none"
    assert doc["store"] == "needs-migration"
    assert fn["crap"] is None and fn["cov"] is None
    assert fn["crap_bounds"] == {"low": 8.0, "high": 72.0}
    assert "8.0..72.0" in text
    assert "crapkit coverage" in text


def test_new_function_added_this_step_absent_from_last_run_has_null_cov_and_bounds(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(invocation, "_self", lambda: "crapkit")
    repo = _demo_repo_with_lane(tmp_path / "new_fn")
    code, _, err = _run_cli(repo, capsys, "coverage")
    assert code == 0, err

    # Append a brand-new breaching function not in the coverage run.
    grade = (repo / "calc" / "grade.py").read_text(encoding="utf-8")
    _write(repo, "calc/grade.py", grade + "\n\n" + _sprawl("added_now", 7))

    result = step.run(step.StepEvent("end", repo, "s1", ("calc/grade.py",)))
    doc = result.to_dict()
    fn = doc["roots"][0]["functions"][0]
    text = step.render_text(doc)

    assert doc["coverage_source"] == "last_run"
    assert doc["store"] is None
    assert fn["handle"] == "added_now( n )"
    assert fn["cov"] is None and fn["crap"] is None
    assert fn["crap_bounds"] == {"low": 8.0, "high": 72.0}
    assert "8.0..72.0" in text


def test_held_out_run_newer_than_coverage_run_is_ignored(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(invocation, "_self", lambda: "crapkit")
    repo = _demo_repo_with_lane(tmp_path / "held_out")
    _write(repo, "tests/test_grade.py",
           "from calc.grade import grade\n\ndef test_grade_a():\n    assert grade(95) == 'A'\n")
    _commit(repo, "cover grade")
    code, _, err = _run_cli(repo, capsys, "coverage")
    assert code == 0, err

    # Record a newer held_out run in the store with totally different (0% -> high CRAP) numbers.
    store = SnapshotStore(repo / ".crapkit" / "crap.sqlite")
    runs = store.list_runs()
    cov_run = runs[-1]
    rows = store.read_scored_file(cov_run["id"], "calc/grade.py")
    altered = [r._replace(cov=0.0, crap=float(r.ccn * r.ccn + r.ccn)) for r in rows]
    store.write_run(
        commit=cov_run["commit"],
        tool_versions=cov_run["tool_versions"],
        lanes={"secret": {"parser": "coveragepy", "scopes": ["calc"]}},
        rows=altered,
        kind="held_out",
    )
    store.close()

    # Edit grade(score) (covered in the real coverage run) so its ccn rises over ceiling 6.
    grade_path = repo / "calc" / "grade.py"
    src = grade_path.read_text(encoding="utf-8")
    extra = "".join(f"    if score == -{i}:\n        return 'X'\n" for i in range(1, 6))
    _write(repo, "calc/grade.py", src.replace('    return "F"\n', extra + '    return "F"\n', 1))

    result = step.run(step.StepEvent("end", repo, "s1", ("calc/grade.py",)))
    doc = result.to_dict()
    fn = doc["roots"][0]["functions"][0]
    cov_grade = next(r for r in rows if r.long_name.startswith("grade("))

    assert doc["coverage_source"] == "last_run"
    assert fn["cov"] == cov_grade.cov
    assert fn["cov"] > 0.0
    assert fn["crap_bounds"] is None


def test_same_history_row_is_kept_in_json_and_omitted_from_text(tmp_path, monkeypatch):
    monkeypatch.setattr(invocation, "_self", lambda: "crapkit")
    repo = _init_repo(tmp_path / "same_row")
    _write(repo, "calc/grade.py", _sprawl("unchanged_fn", 7) + "\n" + _sprawl("moving_fn", 7))
    r1 = step.run(step.StepEvent("end", repo, "s1", ("calc/grade.py",)))
    assert len(r1.roots[0].functions) == 2

    # Second edit keeps unchanged_fn at ccn 8 ("same") and changes moving_fn to ccn 9 ("changed").
    _write(repo, "calc/grade.py", _sprawl("unchanged_fn", 7) + "\n" + _sprawl("moving_fn", 8))
    r2 = step.run(step.StepEvent("end", repo, "s1", ("calc/grade.py",)))
    doc = r2.to_dict()
    text = step.render_text(doc)

    by_handle = {fn["handle"]: fn for fn in doc["roots"][0]["functions"]}
    assert by_handle["unchanged_fn( n )"]["history"]["status"] == "same"
    assert by_handle["moving_fn( n )"]["history"]["status"] == "changed"
    assert "moving_fn( n )" in text
    assert "unchanged_fn( n )" not in text


# --- accuracy: hand-computed golden, brief --json, rescore --json ------------


def test_crap_accuracy_matches_hand_golden_brief_json_and_rescore_json(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(invocation, "_self", lambda: "crapkit")
    repo = _demo_repo_with_lane(tmp_path / "accuracy")
    # Put a breaching function in calc/grade.py with partial test coverage BEFORE coverage runs.
    grade_path = repo / "calc" / "grade.py"
    base_grade = grade_path.read_text(encoding="utf-8")
    _write(repo, "calc/grade.py", base_grade + "\n\n" + _sprawl("tier", 7))
    _write(repo, "tests/test_tier.py",
           "from calc.grade import tier\n\ndef test_tier_partial():\n    assert tier(1) == 2\n")
    _commit(repo, "add tier with partial coverage")

    code, _, err = _run_cli(repo, capsys, "coverage")
    assert code == 0, err

    # 1. Equality with brief --json on the exact same function and run (touch tier without changing ccn).
    code, brief_out, err = _run_cli(repo, capsys, "brief", "calc/grade.py", "tier( n )", "--json")
    assert code == 0, err
    brief_doc = json.loads(brief_out)

    # Touch a comment inside tier so git diff includes tier while ccn stays 8.
    cur = grade_path.read_text(encoding="utf-8")
    _write(repo, "calc/grade.py", cur.replace("def tier(n):\n", "def tier(n):\n    # touched\n", 1))

    res_same = step.run(step.StepEvent("end", repo, None, ("calc/grade.py",)))
    fn_same = res_same.roots[0].functions[0]
    brief_scored = brief_doc["scored"]
    # Hand-computed CRAP: ccn^2 * (1 - cov)^3 + ccn
    expected_crap = fn_same.ccn * fn_same.ccn * ((1.0 - brief_scored["cov"]) ** 3) + fn_same.ccn
    assert fn_same.cov == brief_scored["cov"]
    assert fn_same.crap == brief_scored["crap"]
    assert fn_same.crap == pytest.approx(expected_crap, rel=1e-12)

    # 2. Equality with rescore FILE --json after raising ccn on the same tree and run.
    _write(repo, "calc/grade.py", base_grade + "\n\n" + _sprawl("tier", 9))
    code, rescore_out, err = _run_cli(repo, capsys, "rescore", "calc/grade.py", "--json")
    assert code == 0, err
    rescore_doc = json.loads(rescore_out)
    rescore_tier = next(f for f in rescore_doc["functions"] if f["function"] == "tier( n )")

    res_raised = step.run(step.StepEvent("end", repo, None, ("calc/grade.py",)))
    fn_raised = res_raised.roots[0].functions[0]
    hand_raised = 10 * 10 * ((1.0 - rescore_tier["cov"]) ** 3) + 10
    assert fn_raised.ccn == 10
    assert fn_raised.cov == rescore_tier["cov"]
    assert fn_raised.crap == rescore_tier["crap"]
    assert fn_raised.crap == pytest.approx(hand_raised, rel=1e-12)


# --- demo-fixture walkthrough: before and after crapkit coverage -------------


def test_demo_fixture_walkthrough_before_and_after_coverage(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(invocation, "_self", lambda: "crapkit")
    repo = _demo_repo_with_lane(tmp_path / "walkthrough")
    grade_path = repo / "calc" / "grade.py"
    base_grade = grade_path.read_text(encoding="utf-8")
    _write(repo, "calc/grade.py", base_grade + "\n\n" + _sprawl("tier", 7))
    _write(repo, "tests/test_tier.py",
           "from calc.grade import tier\n\ndef test_tier_one():\n    assert tier(1) == 2\n")

    # Before crapkit coverage: packet names `crapkit coverage` and shows bounds.
    code, before_out, err = _run_cli(repo, capsys, "step", "--path", "calc/grade.py")
    assert code == 0, err
    assert "crapkit coverage" in before_out
    assert "8.0..72.0" in before_out

    # Commit and run crapkit coverage, then edit tier again.
    _commit(repo, "add tier")
    code, _, err = _run_cli(repo, capsys, "coverage")
    assert code == 0, err
    _write(repo, "calc/grade.py", base_grade + "\n\n" + _sprawl("tier", 8))

    # After crapkit coverage: packet shows CRAP and cov from the last run.
    code, after_out, err = _run_cli(repo, capsys, "step", "--path", "calc/grade.py")
    assert code == 0, err
    assert "coverage: last run" in after_out
    assert "cov " in after_out and "%" in after_out
    assert "crap " in after_out and ".." not in after_out.splitlines()[1]


# --- packet text goldens beside every JSON golden ----------------------------


def _step_golden_pairs() -> list:
    pairs = []
    for json_path in sorted(GOLDENS.glob("*.json")):
        doc = json.loads(json_path.read_text(encoding="utf-8"))
        if "steps" in doc:
            for item in doc["steps"]:
                txt_path = GOLDENS / f"{json_path.stem}_{item['label']}.txt"
                pairs.append(pytest.param(item["expect"], txt_path, id=f"{json_path.stem}:{item['label']}"))
        else:
            txt_path = json_path.with_suffix(".txt")
            pairs.append(pytest.param(doc["expect"], txt_path, id=json_path.stem))
    assert pairs
    return pairs


@pytest.mark.parametrize(("expect_doc", "txt_path"), _step_golden_pairs())
def test_step_golden_packet_text_matches_and_byte_count_holds(expect_doc, txt_path, monkeypatch):
    monkeypatch.setattr(invocation, "_self", lambda: "crapkit")
    assert txt_path.is_file(), f"missing packet text golden: {txt_path.name}"
    expected = txt_path.read_text(encoding="utf-8")

    actual = step.render_text(expect_doc)

    assert actual == expected
    if actual:
        printed_bytes, _, cap = _parse_packet_footer(actual)
        assert printed_bytes == len(actual.encode("utf-8")) <= cap


# --- edge coverage: unreadable store, truncation, mixed unjudged, empty -----


def test_unreadable_store_reports_reason_and_names_crapkit_coverage(tmp_path, monkeypatch):
    monkeypatch.setattr(invocation, "_self", lambda: "crapkit")
    repo = _init_repo(tmp_path / "corrupt_store")
    db = repo / ".crapkit" / "crap.sqlite"
    db.parent.mkdir(parents=True, exist_ok=True)
    db.write_bytes(b"not a sqlite database at all")
    _write(repo, "calc/grade.py", _sprawl("sprawl", 7))

    result = step.run(step.StepEvent("end", repo, "s1", ("calc/grade.py",)))
    doc = result.to_dict()
    text = step.render_text(doc)

    assert doc["coverage_source"] == "none"
    assert doc["store"] == "unreadable"
    assert "store unreadable" in text
    assert "crapkit coverage" in text


def test_render_text_covers_empty_visible_long_head_mixed_unjudged_and_overflow_unjudged(monkeypatch):
    monkeypatch.setattr(invocation, "_self", lambda: "crapkit")

    # Advice with only `same` rows renders empty.
    same_only = {
        "outcome": "advice", "coverage_source": "none", "store": None, "cap_bytes": 2000,
        "roots": [{"root": "/r", "files": [], "functions": [
            {"path": "a.py", "line": 1, "handle": "f()", "ccn": 8, "finding": "over_ceiling",
             "mark": None, "base_ccn": None, "carried_from": None, "mark_ambiguity": None,
             "crap": None, "cov": None, "crap_bounds": None,
             "history": {"status": "same", "was": {"ccn": 8, "step": 1}}}
        ]}],
    }
    assert step.render_text(same_only) == ""

    # Long head path + mixed unjudged file + row with no bounds & back_under without `was`.
    long_path = "pkg/" + "x" * 1800 + "/caf\u00e9.py"
    mixed = {
        "outcome": "advice", "coverage_source": "none", "store": None, "cap_bytes": 2000,
        "roots": [{"root": "/r",
                   "files": [
                       {"path": long_path, "scope": "pkg", "ceiling": 6, "state": "judged", "reason": None},
                       {"path": "pkg/bad.py", "scope": "pkg", "ceiling": 6, "state": "unread", "reason": "parse error"},
                   ],
                   "functions": [
                       {"path": long_path, "line": 1, "handle": "f()", "ccn": 8, "finding": "over_ceiling",
                        "mark": None, "base_ccn": None, "carried_from": None, "mark_ambiguity": None,
                        "crap": None, "cov": None, "crap_bounds": None,
                        "history": {"status": "back_under", "was": None}},
                   ]}],
    }
    mixed_text = step.render_text(mixed)
    assert len(mixed_text.encode("utf-8")) <= 2000
    assert _parse_packet_footer(mixed_text)[0] == len(mixed_text.encode("utf-8"))

    # Small head with mixed unjudged file includes the unjudged line alongside advice.
    mixed_small = {
        "outcome": "advice", "coverage_source": "none", "store": None, "cap_bytes": 2000,
        "roots": [{"root": "/r",
                   "files": [
                       {"path": "a.py", "scope": "pkg", "ceiling": 6, "state": "judged", "reason": None},
                       {"path": "b.py", "scope": "pkg", "ceiling": 6, "state": "unread", "reason": "bad syntax"},
                   ],
                   "functions": [
                       {"path": "a.py", "line": 1, "handle": "f()", "ccn": 4, "finding": "back_under",
                        "mark": None, "base_ccn": None, "carried_from": None, "mark_ambiguity": None,
                        "crap": None, "cov": None, "crap_bounds": None,
                        "history": {"status": "back_under", "was": None}},
                   ]}],
    }
    small_text = step.render_text(mixed_small)
    assert "b.py could not be judged: bad syntax" in small_text
    assert "back under" in small_text

    # Unjudged-only packet with oversized reason truncates cleanly, and second file is omitted.
    overflow_unjudged = {
        "outcome": "unjudged", "coverage_source": "none", "store": None, "cap_bytes": 2000,
        "roots": [{"root": "/r",
                   "files": [
                       {"path": "a.py", "scope": "pkg", "ceiling": 6, "state": "unread", "reason": "R" * 2200},
                       {"path": "b.py", "scope": "pkg", "ceiling": 6, "state": "unread", "reason": "second"},
                   ],
                   "functions": []}],
    }
    unjudged_text = step.render_text(overflow_unjudged)
    assert len(unjudged_text.encode("utf-8")) <= 2000
    assert _parse_packet_footer(unjudged_text)[0] == len(unjudged_text.encode("utf-8"))
    assert "1 more row(s) left out" in unjudged_text

    # Render directly from StepResult object as well as dict.
    res_obj = step.StepResult(event="end", session=None, outcome="silent")
    assert step.render_text(res_obj) == ""


def test_deleted_back_under_function_with_coverage_store_uses_bounds(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(invocation, "_self", lambda: "crapkit")
    repo = _demo_repo_with_lane(tmp_path / "del_back_under")
    code, _, err = _run_cli(repo, capsys, "coverage")
    assert code == 0, err

    grade = (repo / "calc" / "grade.py").read_text(encoding="utf-8")
    _write(repo, "calc/grade.py", grade + "\n\n" + _sprawl("temp_breach", 7))
    r1 = step.run(step.StepEvent("end", repo, "sdel", ("calc/grade.py",)))
    assert r1.roots[0].functions[0].handle == "temp_breach( n )"

    # Delete temp_breach and remove calc/grade.py from records by keeping grade clean.
    _write(repo, "calc/grade.py", grade)
    r2 = step.run(step.StepEvent("end", repo, "sdel", ("calc/grade.py",)))
    fn2 = r2.roots[0].functions[0]
    assert fn2.finding == "back_under" and fn2.ccn == 0
    assert fn2.crap_bounds == step.StepBounds(low=0.0, high=0.0)
