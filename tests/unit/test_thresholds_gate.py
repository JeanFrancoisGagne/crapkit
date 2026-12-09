"""Per-scope ccn_max and coverage_min enforcement across gate, verify, hook-precommit, rescore and claude-hook."""
from __future__ import annotations

import io
import json
import subprocess
from pathlib import Path

import pytest

from crapkit import gate, invariants as inv, sarif, verify
from crapkit.cli import claude_hook, main
from crapkit.errors import InternalCheckError
from crapkit.keys import MarkIndex
from crapkit.merge import FunctionRecord
from crapkit.ratchet import RatchetEntry
from crapkit.score import ScoredRow
from crapkit.store import SnapshotStore


def _row(
    *,
    path: str = "pkg/mod.py",
    name: str = "check( x )",
    start: int = 1,
    end: int = 10,
    ccn: int = 4,
    cov: float = 1.0,
    flag: str = "measured",
    crap: float | None = None,
    remedy: str = "ok",
    scope: str = "pkg",
) -> ScoredRow:
    if crap is None:
        crap = float(ccn) if flag in ("cc-only", "excluded") else ccn * ccn * (1.0 - cov) ** 3 + ccn
    return ScoredRow(scope, path, name, start, end, ccn, ccn, ccn, 6, 1, 1, cov, flag, crap, remedy, 1, 1, 0)


def _rec(
    *,
    path: str = "pkg/mod.py",
    name: str = "check( x )",
    start: int = 1,
    end: int = 10,
    ccn: int = 4,
) -> FunctionRecord:
    return FunctionRecord(path, name, start, end, ccn, ccn, ccn, 6, 1, 1, 1, 1, 0)


def _fn(row: ScoredRow | FunctionRecord, scope: str = "pkg", *, unmeasured: bool = False) -> gate.Function:
    crap = getattr(row, "crap", float(row.ccn))
    return gate.Function(row.long_name, row.start, row.end, gate.CrapBound(float(row.ccn), crap),
                         scope, row.occurrence, row, unmeasured)


# --- core gate.judge ------------------------------------------------------------------


def test_gate_judge_ccn_max_refuses_touched_and_ignores_untouched_and_ratchet_marks():
    touched = _row(name="touched( x )", start=1, end=8, ccn=4, cov=1.0, crap=4.0)
    exact = _row(name="exact( x )", start=10, end=15, ccn=3, cov=1.0, crap=3.0)
    untouched = _row(name="untouched( x )", start=20, end=30, ccn=5, cov=1.0, crap=5.0)
    change = gate.ChangedFile("pkg/mod.py", [(2, 12)], (_fn(touched), _fn(exact), _fn(untouched)))
    marks = MarkIndex([RatchetEntry("pkg/mod.py", "touched( x )", 100.0)])

    result = gate.judge([change], lambda _s: 10, lambda: marks, ccn_max=lambda _s: 3)

    assert result.over_ceiling == ()
    assert [(b.path, b.key_name, b.ccn_max, b.function.record.ccn) for b in result.ccn_limit] == [
        ("pkg/mod.py", "touched( x )", 3, 4),
    ]
    assert result.coverage_limit == ()


def test_gate_judge_coverage_min_refuses_measured_touched_and_skips_unmeasured_and_cc_only():
    low = _row(name="low( x )", start=1, end=8, ccn=2, cov=0.5, flag="measured")
    exact = _row(name="exact( x )", start=10, end=15, ccn=2, cov=0.9, flag="measured")
    untouched = _row(name="untouched( x )", start=20, end=28, ccn=2, cov=0.1, flag="measured")
    cc_only = _row(name="cc( x )", start=30, end=35, ccn=2, cov=0.0, flag="cc-only", scope="tools")
    excluded = _row(name="ex( x )", start=37, end=42, ccn=2, cov=0.0, flag="excluded")
    unmeasured = _row(name="fresh( x )", start=44, end=50, ccn=2, cov=0.0, flag="untested")
    change = gate.ChangedFile(
        "pkg/mod.py", [(1, 15), (30, 50)],
        (_fn(low), _fn(exact), _fn(untouched), _fn(cc_only, "tools"),
         _fn(excluded), _fn(unmeasured, unmeasured=True)),
    )
    marks = MarkIndex([RatchetEntry("pkg/mod.py", "low( x )", 100.0)])

    result = gate.judge([change], lambda _s: 10, lambda: marks, coverage_min=lambda _s: 90.0)

    assert result.over_ceiling == ()
    assert result.ccn_limit == ()
    assert [(b.path, b.key_name, b.coverage_min, b.function.record.cov) for b in result.coverage_limit] == [
        ("pkg/mod.py", "low( x )", 90.0, 0.5),
    ]


def test_gate_judge_defaults_produce_no_limit_breaches():
    row = _row(ccn=4, cov=0.5)
    change = gate.ChangedFile("pkg/mod.py", [(1, 10)], (_fn(row),))

    result = gate.judge([change], lambda _s: 10, lambda: MarkIndex(()))

    assert result.over_ceiling == ()
    assert result.ccn_limit == ()
    assert result.coverage_limit == ()


def test_gate_judge_coverage_min_tolerance_accepts_exact_fraction():
    row = _row(name="third( x )", ccn=2, cov=2.0 / 3.0, flag="measured")
    change = gate.ChangedFile("pkg/mod.py", [(1, 10)], (_fn(row),))

    result = gate.judge([change], lambda _s: 10, lambda: MarkIndex(()),
                        coverage_min=lambda _s: (2.0 / 3.0) * 100.0)

    assert result.coverage_limit == ()


# --- verify.evaluate, FINDING_KINDS, JSON, SARIF, override ---------------------------


def test_verify_evaluate_emits_ccn_limit_and_coverage_limit_findings_and_sarif():
    high_ccn = _row(name="branchy( x )", start=1, end=10, ccn=4, cov=1.0, crap=4.0)
    low_cov = _row(name="thin( x )", start=12, end=20, ccn=2, cov=0.5, crap=2.5)
    untouched = _row(name="old( x )", start=30, end=40, ccn=5, cov=0.0, crap=30.0)
    cc_only = _row(path="tools/helper.py", name="tool( x )", start=1, end=10,
                   ccn=2, cov=0.0, flag="cc-only", crap=2.0, scope="tools")

    verdict = verify.evaluate(
        fresh=[high_ccn, low_cov, untouched, cc_only],
        changed_ranges={"pkg/mod.py": [(1, 20)], "tools/helper.py": [(1, 10)]},
        ratchet=[],
        baseline_failures=set(),
        fresh_failures=set(),
        target=10,
        ccn_max=lambda s: 3 if s == "pkg" else None,
        coverage_min=lambda s: 90.0 if s == "pkg" else None,
    )

    assert verdict.ok is False
    assert verify.exit_code(verdict) == 6
    assert verdict.gate_violations == []
    assert [(v.long_name, v.ccn, v.ccn_max) for v in verdict.ccn_limit_violations] == [("branchy( x )", 4, 3)]
    assert [(v.long_name, v.cov, v.coverage_min) for v in verdict.coverage_limit_violations] == [
        ("thin( x )", 0.5, 90.0),
    ]

    items = [i for i in verify.finding_items(verdict) if i["kind"] in ("ccn_limit", "coverage_limit")]
    assert [(i["kind"], i["fails"], i["exit_code"], i["overridable"]) for i in items] == [
        ("ccn_limit", True, 6, True),
        ("coverage_limit", True, 6, True),
    ]

    lines = verify.text_lines(verdict)
    assert any("branchy( x )" in line and "4" in line and "3" in line for line in lines)
    assert any("thin( x )" in line and "50.0%" in line and "90%" in line for line in lines)

    results = verify.sarif_results(verdict)
    assert [r["ruleId"] for r in results] == ["crapkit/ccn-limit", "crapkit/coverage-limit"]
    doc = sarif.sarif_document(results)
    rule_ids = {r["id"] for r in doc["runs"][0]["tool"]["driver"]["rules"]}
    assert {"crapkit/ccn-limit", "crapkit/coverage-limit"} <= rule_ids

    granted = verify.grant(verdict)
    assert granted.ok is True
    assert verify.exit_code(granted) == 0
    assert granted.ccn_limit_violations == []
    assert granted.coverage_limit_violations == []
    assert len(granted.overridden) == 2


def test_verify_evaluate_without_limits_produces_zero_limit_findings():
    row = _row(name="branchy( x )", ccn=4, cov=0.5, crap=6.0)

    verdict = verify.evaluate(
        fresh=[row],
        changed_ranges={"pkg/mod.py": [(1, 10)]},
        ratchet=[],
        baseline_failures=set(),
        fresh_failures=set(),
        target=10,
    )

    assert verdict.ok is True
    assert verdict.ccn_limit_violations == ()
    assert verdict.coverage_limit_violations == ()


# --- invariants ----------------------------------------------------------------------


def test_invariants_accept_and_guard_ccn_limit_and_coverage_limit():
    ccn_v = verify.CcnLimitViolation("pkg/mod.py", "f( x )", 1, 4, 3, 1.0, 4.0)
    cov_v = verify.CoverageLimitViolation("pkg/mod.py", "g( x )", 12, 2, 0.5, 90.0, 2.5)
    v_ccn = verify.settle_verdict(verify.Verdict.passing()._replace(ccn_limit_violations=(ccn_v,)))
    v_cov = verify.settle_verdict(verify.Verdict.passing()._replace(coverage_limit_violations=(cov_v,)))

    inv.check_verdict(v_ccn, 6, kept=inv.STORED)
    inv.check_verdict(v_cov, 6, kept=inv.STORED)
    assert inv.verdict_exit(v_ccn) == 6
    assert inv.verdict_exit(v_cov) == 6

    row_ccn = _row(name="f( x )", ccn=4, cov=1.0, crap=4.0)
    row_cov = _row(name="g( x )", start=12, end=20, ccn=2, cov=0.5, crap=2.5)
    inv.check_gate([row_ccn, row_cov], [], lambda _s: 10,
                   ccn_limits=[ccn_v], coverage_limits=[cov_v],
                   ccn_max_of=lambda _s: 3, coverage_min_of=lambda _s: 90.0)
    inv.check_violations([], {"pkg": ["pkg/mod.py"]}, lambda _s: 10,
                         ccn_limits=[ccn_v], ccn_max_of=lambda _s: 3)
    inv.check_advisory([], 10, {"pkg": ["pkg/mod.py"]}, lambda _s: 10,
                       ccn_limits=[ccn_v], ccn_max_of=lambda _s: 3)

    bad_ccn = verify.CcnLimitViolation("pkg/mod.py", "f( x )", 1, 3, 3, 1.0, 3.0)
    with pytest.raises(InternalCheckError):
        inv.check_gate([row_ccn], [], lambda _s: 10, ccn_limits=[bad_ccn], ccn_max_of=lambda _s: 3)

    bad_cov = verify.CoverageLimitViolation("pkg/mod.py", "g( x )", 12, 2, 0.9, 90.0, 2.004)
    with pytest.raises(InternalCheckError):
        inv.check_gate([row_cov], [], lambda _s: 10, coverage_limits=[bad_cov], coverage_min_of=lambda _s: 90.0)


# --- in-process CLI: hook-precommit, claude-hook, rescore --gate, verify -------------


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def _setup_repo(tmp_path: Path, *, limits_toml: str) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "pkg").mkdir()
    (root / "tools").mkdir()
    (root / "tests").mkdir()
    (root / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (root / "tools" / "__init__.py").write_text("", encoding="utf-8")
    (root / "pkg" / "mod.py").write_text(
        "def steady(x):\n"
        "    if x == 1:\n"
        "        return 1\n"
        "    if x == 2:\n"
        "        return 2\n"
        "    if x == 3:\n"
        "        return 3\n"
        "    return 0\n\n"
        "def thin(x):\n"
        "    if x > 0:\n"
        "        return x\n"
        "    return 0\n",
        encoding="utf-8",
    )
    (root / "tools" / "util.py").write_text(
        "def helper(x):\n"
        "    if x:\n"
        "        return 1\n"
        "    return 0\n",
        encoding="utf-8",
    )
    (root / "crapkit.toml").write_text(
        f"[crapkit]\n"
        f"target = 10\n"
        f'alert_command = "python -c \\"import sys; sys.stdin.read()\\""\n'
        f"{limits_toml}\n"
        f"[[scope]]\n"
        f'name = "pkg"\n'
        f'paths = ["pkg"]\n'
        f'languages = ["python"]\n\n'
        f"[[scope]]\n"
        f'name = "tools"\n'
        f'paths = ["tools"]\n'
        f'languages = ["python"]\n'
        f"coverage_optional = true\n\n"
        f"[exclude]\n"
        f'globs = ["tests/**"]\n\n'
        f"[[lane]]\n"
        f'name = "py"\n'
        f'command = "python -c \\"pass\\""\n'
        f'artifact = ".crapkit/cov/py.json"\n'
        f'parser = "coveragepy"\n'
        f'scopes = ["pkg"]\n',
        encoding="utf-8",
    )
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "dev@example.com")
    _git(root, "config", "user.name", "Dev")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "initial")
    cov_path = root / ".crapkit" / "cov" / "py.json"
    cov_path.parent.mkdir(parents=True, exist_ok=True)
    cov_path.write_text(json.dumps({
        "meta": {"format": 3, "branch_coverage": True},
        "files": {
            "pkg/mod.py": {
                "executed_lines": [1, 2, 3, 4, 5, 6, 7, 8, 10, 11, 12],
                "missing_lines": [13],
                "excluded_lines": [],
                "functions": {
                    "steady": {
                        "start_line": 1,
                        "executed_lines": [2, 3, 4, 5, 6, 7, 8],
                        "missing_lines": [],
                        "excluded_lines": [],
                        "summary": {"num_branches": 6, "covered_branches": 6,
                                    "num_statements": 7, "covered_lines": 7, "excluded_lines": 0},
                    },
                    "thin": {
                        "start_line": 10,
                        "executed_lines": [11, 12],
                        "missing_lines": [13],
                        "excluded_lines": [],
                        "summary": {"num_branches": 2, "covered_branches": 1,
                                    "num_statements": 3, "covered_lines": 2, "excluded_lines": 0},
                    },
                },
                "summary": {"num_branches": 8, "covered_branches": 7,
                            "num_statements": 12, "covered_lines": 11, "excluded_lines": 0},
            },
        },
    }), encoding="utf-8")
    return root


def test_claude_hook_advises_on_ccn_max_and_ignores_coverage_min(tmp_path, monkeypatch, capsys):
    root = _setup_repo(tmp_path, limits_toml="ccn_max = 3\ncoverage_min = 90\n")
    mod = root / "pkg" / "mod.py"
    mod.write_text(mod.read_text(encoding="utf-8").replace("return 0\n\ndef thin", "return -1\n\ndef thin"),
                   encoding="utf-8")
    payload = json.dumps({"hook_event_name": "PostToolUse", "tool_name": "Edit",
                          "cwd": str(root), "tool_input": {"file_path": str(mod)}})
    monkeypatch.setattr("sys.stdin", io.StringIO(payload))

    code = claude_hook.cmd_claude_hook(type("Args", (), {"protocol": "1"})())
    _, err = capsys.readouterr()

    assert code == 2
    assert "steady" in err and "4" in err and "ccn_max" in err and "3" in err

    # Reset and touch only thin (ccn 2 <= 3, cov 50% < 90): claude-hook stays silent.
    _git(root, "checkout", "--", "pkg/mod.py")
    mod.write_text(mod.read_text(encoding="utf-8").replace("return x\n", "return x + 1\n"), encoding="utf-8")
    monkeypatch.setattr("sys.stdin", io.StringIO(payload))
    code2 = claude_hook.cmd_claude_hook(type("Args", (), {"protocol": "1"})())
    _, err2 = capsys.readouterr()
    assert code2 == 0 and err2 == ""


def test_hook_precommit_refuses_ccn_max_ignores_coverage_min_and_allows_override(
    tmp_path, monkeypatch, capsys
):
    root = _setup_repo(tmp_path, limits_toml="ccn_max = 3\ncoverage_min = 90\n")
    mod = root / "pkg" / "mod.py"
    # Touch only thin (ccn 2 <= 3, cov 50% < 90): hook-precommit has no coverage -> exit 0.
    mod.write_text(mod.read_text(encoding="utf-8").replace("return x\n", "return x + 1\n"), encoding="utf-8")
    _git(root, "add", "pkg/mod.py")
    monkeypatch.delenv("CRAPKIT_OVERRIDE_REASON", raising=False)
    monkeypatch.setenv("GIT_INDEX_FILE", str(root / ".git" / "index"))

    assert main(["hook-precommit", "--repo", str(root)]) == 0
    capsys.readouterr()

    # Now touch steady (ccn 4 > ccn_max 3, under target 10): hook-precommit exits 6.
    mod.write_text(mod.read_text(encoding="utf-8").replace("return 0\n\ndef thin", "return -1\n\ndef thin"),
                   encoding="utf-8")
    _git(root, "add", "pkg/mod.py")
    code = main(["hook-precommit", "--repo", str(root)])
    out, _ = capsys.readouterr()

    assert code == 6
    assert "steady" in out and "ccn_max" in out and "3" in out and "4" in out

    # Override through CRAPKIT_OVERRIDE_REASON grants with audit row.
    monkeypatch.setenv("CRAPKIT_OVERRIDE_REASON", "reviewed limit exception")
    code_override = main(["hook-precommit", "--repo", str(root)])
    out_ov, _ = capsys.readouterr()

    assert code_override == 0
    assert "override granted with full audit" in out_ov
    store = SnapshotStore(root / ".crapkit" / "crap.sqlite")
    runs = store.list_runs()
    assert any(store.read_overrides(r["id"]) for r in runs)


def test_rescore_gate_and_verify_enforce_ccn_max_and_coverage_min_and_override(
    tmp_path, monkeypatch, capsys
):
    root = _setup_repo(tmp_path, limits_toml="ccn_max = 3\ncoverage_min = 90\n")
    monkeypatch.delenv("CRAPKIT_OVERRIDE_REASON", raising=False)
    assert main(["coverage", "--reuse-artifacts", "--repo", str(root)]) == 0
    capsys.readouterr()

    # Untouched repo passes verify and rescore --gate.
    assert main(["verify", "--reuse-artifacts", "--repo", str(root)]) == 0
    assert main(["rescore", "pkg/mod.py", "--gate", "--repo", str(root)]) == 0
    capsys.readouterr()

    # Touch both steady (ccn 4 > 3, cov 100%) and thin (ccn 2 <= 3, cov 50% < 90%).
    mod = root / "pkg" / "mod.py"
    mod.write_text(
        mod.read_text(encoding="utf-8")
        .replace("return 0\n\ndef thin", "return -1\n\ndef thin")
        .replace("return x\n", "return x + 1\n"),
        encoding="utf-8",
    )
    # Also touch cc-only tools/util.py (ccn 2, cov 0%): must not trigger coverage_min.
    util = root / "tools" / "util.py"
    util.write_text(util.read_text(encoding="utf-8").replace("return 1", "return 2"), encoding="utf-8")

    # rescore --gate refuses both steady (ccn_max) and thin (coverage_min), not util.
    code_rg = main(["rescore", "pkg/mod.py", "tools/util.py", "--gate", "--json", "--repo", str(root)])
    out_rg, err_rg = capsys.readouterr()
    assert code_rg == 6
    assert json.loads(out_rg)["gate"]["ok"] is False
    assert "steady" in err_rg and "ccn_max" in err_rg
    assert "thin" in err_rg and "coverage_min" in err_rg
    assert "helper" not in err_rg

    # verify --json --sarif refuses with both finding kinds.
    code_v = main(["verify", "--reuse-artifacts", "--json", "--sarif", "out.sarif", "--repo", str(root)])
    out_v, _ = capsys.readouterr()
    assert code_v == 6
    payload = json.loads(out_v)
    kinds = {f["kind"]: f for f in payload["findings"] if f["kind"] in ("ccn_limit", "coverage_limit")}
    assert set(kinds) == {"ccn_limit", "coverage_limit"}
    assert kinds["ccn_limit"]["exit_code"] == 6 and kinds["ccn_limit"]["overridable"] is True
    assert kinds["coverage_limit"]["exit_code"] == 6 and kinds["coverage_limit"]["overridable"] is True
    sarif_doc = json.loads((root / "out.sarif").read_text(encoding="utf-8"))
    assert {r["ruleId"] for r in sarif_doc["runs"][0]["results"]} >= {
        "crapkit/ccn-limit", "crapkit/coverage-limit",
    }

    # verify --override grants both and records audit rows.
    code_ov = main(["verify", "--reuse-artifacts", "--override", "accepted limit exception",
                    "--json", "--repo", str(root)])
    out_ov, _ = capsys.readouterr()
    assert code_ov == 0
    ov_payload = json.loads(out_ov)
    assert ov_payload["ok"] is True
    store = SnapshotStore(root / ".crapkit" / "crap.sqlite")
    overrides = store.read_overrides(ov_payload["run_id"])
    assert len(overrides) == 2
    assert {o[3] for o in overrides} == {"accepted limit exception"}



def test_verify_coverage_limit_gate_violations_and_keyed_rows_details():
    from types import SimpleNamespace
    from crapkit.gate import Breach, CoverageLimitBreach, CrapBound, Function
    from crapkit.score import ScoredRow
    from crapkit.verify import (
        _coverage_limit_violations,
        _gate_violations,
        change_status,
        gate_line,
        keyed_rows,
    )

    r1 = ScoredRow("src", "b.py", "g()", 20, 30, 3, 2, 1, 10, 1, 1, 0.5, "measured", 4.125, "ok")
    r2 = ScoredRow("src", "a.py", "f()", 5, 15, 4, 3, 2, 10, 1, 1, 0.2, "measured", 12.192, "add-tests")
    f1 = Function("g()", 20, 30, CrapBound(4.125, 4.125), "src", 1, r1, False)
    f2 = Function("f()", 5, 15, CrapBound(12.192, 12.192), "src", 1, r2, False)
    cb1 = CoverageLimitBreach("b.py", "g()", f1, 80.0)
    cb2 = CoverageLimitBreach("a.py", "f()", f2, 80.0)

    # _coverage_limit_violations preserves start, ccn, dirty, key_name and sorts by (cov, path, start)
    cl = _coverage_limit_violations(SimpleNamespace(coverage_limit=[cb1, cb2]), dirty={"a.py"})
    assert [v.path for v in cl] == ["a.py", "b.py"]
    assert (cl[0].start, cl[0].ccn, cl[0].dirty, cl[0].key_name) == (5, 2, True, "f()")
    assert (cl[1].start, cl[1].ccn, cl[1].dirty, cl[1].key_name) == (20, 1, False, "g()")

    # _gate_violations carries unmeasured_scopes and mark_ambiguity, and gate_line renders mark_ambiguity
    br2 = Breach("a.py", "f()", f2, 10.0, None, None, None, "two marks")
    gv = _gate_violations(
        SimpleNamespace(over_ceiling=[br2], marked_rise=[], unproven=[]),
        [r2], dirty={"a.py"}, unmeasured_scopes=frozenset({"src"}),
    )
    assert gv[0].cov is None and gv[0].mark_ambiguity == "two marks"
    assert "; two marks" in gate_line(gv[0], True)

    # change_status distinguishes equal vs improved
    assert change_status(5.0, 5.0) == "same"
    assert change_status(5.0, 4.0) == "improved"
    assert change_status(5.0, 6.0) == "worse"

    # keyed_rows keeps modern disambiguated same-line twins (legacy_only=True)
    twin1 = ScoredRow("src", "a.py", "f()", 1, 3, 2, 1, 1, 3, 1, 1, 1.0, "measured", 2.0, "ok", 0, occurrence=1)
    twin2 = ScoredRow("src", "a.py", "f()", 1, 3, 2, 1, 1, 3, 1, 1, 1.0, "measured", 2.0, "ok", 0, occurrence=2)
    assert len(keyed_rows([twin1, twin2])) == 2

    # _settings_in propagates path into UTF-8 decode error messages for both basis and tree sides
    from crapkit.verify import _settings_in
    bad_basis = _settings_in("pyproject.toml", (b"\xff", b""), False, None)
    assert bad_basis and "pyproject.toml" in bad_basis[0].text
    bad_tree = _settings_in("pyproject.toml", (b"", b"\xff"), False, None)
    assert bad_tree and "pyproject.toml" in bad_tree[0].text

    # _ccn_limit_violations preserves start, cov, dirty, key_name and sorts by (-ccn, path, start)
    from crapkit.gate import CcnLimitBreach
    from crapkit.verify import _ccn_limit_violations, _config_reader, _lines, _setting_rank, _unread_files
    cc1 = CcnLimitBreach("b.py", "g()", f1, 1)
    cc2 = CcnLimitBreach("a.py", "f()", f2, 1)
    ccv = _ccn_limit_violations(SimpleNamespace(ccn_limit=[cc1, cc2]), dirty={"a.py"})
    assert [v.path for v in ccv] == ["a.py", "b.py"]
    assert (ccv[0].start, ccv[0].cov, ccv[0].dirty, ccv[0].key_name) == (5, 0.2, True, "f()")
    assert (ccv[1].start, ccv[1].cov, ccv[1].dirty, ccv[1].key_name) == (20, 0.5, False, "g()")
    assert _config_reader("a/b/pyproject.toml", None) is not None
    assert _setting_rank("scope api") == (1, "scope api")
    assert _setting_rank("other") == (2, "other")
    cap_row = SimpleNamespace(
        field="items", text_cap=1,
        text=lambda entries, _d: list(entries), dirty=lambda _v, _e: False,
    )
    assert _lines(SimpleNamespace(items=["one", "two"]), cap_row) == ["one", "  and 1 more; --json lists them all"]
    # gate._coverage_short boundary checks (kills 100->101, 1e-9->1.000000001, < -> <=)
    from crapkit.gate import _coverage_short
    fn_795 = Function("f()", 1, 5, CrapBound(1.0, 1.0), "src", 1,
                      ScoredRow("src", "a.py", "f()", 1, 5, 1, 1, 1, 5, 0, 0, 0.795, "measured", 1.0, "ok"), False)
    fn_799 = Function("f()", 1, 5, CrapBound(1.0, 1.0), "src", 1,
                      ScoredRow("src", "a.py", "f()", 1, 5, 1, 1, 1, 5, 0, 0, 0.799, "measured", 1.0, "ok"), False)
    fn_800 = Function("f()", 1, 5, CrapBound(1.0, 1.0), "src", 1,
                      ScoredRow("src", "a.py", "f()", 1, 5, 1, 1, 1, 5, 0, 0, 0.80 - 1e-11, "measured", 1.0, "ok"), False)
    assert _coverage_short(fn_795, lambda _s: 80.0) == 80.0
    assert _coverage_short(fn_799, lambda _s: 80.0) == 80.0
    assert _coverage_short(fn_800, lambda _s: 80.0) is None
    assert _unread_files({"a.py": "unreadable"}, {}, set())[0].path == "a.py"
