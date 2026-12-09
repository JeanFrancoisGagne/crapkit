"""Unit tests for steering worklist, next-item, brief, digest, report, and MCP with limits and goals."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from crapkit import digest, invariants, mcp_server, packet, report, worklist
from crapkit.agent_fields import PAYLOADS, output_schema
from crapkit.churn import FileChurn
from crapkit.cli.queue import _pushdown_floor
from crapkit.config import load_config_text
from crapkit.errors import InternalCheckError
from crapkit.score import ScoredRow
from crapkit.snapshot import InventoryRow


def _inv(path: str, name: str, ccn: int, *, start: int = 1, nloc: int = 10,
         scope: str = "pkg") -> InventoryRow:
    return InventoryRow(scope, path, name, start, start + nloc, ccn, ccn, ccn, nloc, 1, 1, ccn, 0, False)


def _scored(path: str, name: str, ccn: int, cov: float, *, flag: str = "measured",
            ceiling: int = 10, nloc: int = 10, start: int = 1, scope: str = "pkg") -> ScoredRow:
    crap = float(ccn) if flag in ("cc-only", "excluded") else ccn * ccn * ((1.0 - cov) ** 3) + ccn
    if ccn > ceiling:
        remedy = "decompose"
    elif crap > ceiling:
        remedy = "add-tests"
    else:
        remedy = "ok"
    return ScoredRow(scope, path, name, start, start + nloc, ccn, ccn, ccn, nloc, 1, 1,
                     cov, flag, crap, remedy, 0)


def _marks(rows: list[ScoredRow]) -> worklist.Marks:
    verdicts = {(r.path, r.long_name, r.start, r.occurrence): (r.flag, r.remedy) for r in rows}
    scores = {(r.path, r.long_name, r.start, r.occurrence): (r.crap, r.cov, "branch") for r in rows}
    return worklist.Marks(verdicts, scores)


def _cfg(extra_global: str = "", extra_scope: str = "") -> object:
    return load_config_text(
        "[crapkit]\n"
        "target = 10\n"
        "worklist_floor = 5\n"
        f"{extra_global}\n"
        "[[scope]]\n"
        'name = "pkg"\n'
        'paths = ["pkg"]\n'
        'languages = ["python"]\n'
        f"{extra_scope}\n"
        "[[scope]]\n"
        'name = "tools"\n'
        'paths = ["tools"]\n'
        'languages = ["python"]\n'
        "coverage_optional = true\n"
    )


def test_pushdown_floor_never_hides_limit_or_goal_candidates():
    assert _pushdown_floor(_cfg()) == 3
    assert _pushdown_floor(_cfg("ccn_max = 1\n")) == 2
    assert _pushdown_floor(_cfg("ccn_goal = 1\n")) == 2
    assert _pushdown_floor(_cfg("crap_goal = 3\n")) == 2
    assert _pushdown_floor(_cfg("crap_goal = 1.5\n")) == 1
    assert _pushdown_floor(_cfg("coverage_min = 80\n")) == 1
    assert _pushdown_floor(_cfg("coverage_goal = 90\n")) == 1
    assert _pushdown_floor(_cfg("", "coverage_goal = 85\n")) == 1


def test_worklist_ranks_hard_limits_strictly_before_goal_misses():
    cfg = _cfg("ccn_max = 6\ncoverage_min = 50\ncrap_goal = 4\nccn_goal = 3\n")
    rows = [
        _scored("pkg/a.py", "goal_hot( x )", ccn=4, cov=1.0, start=1),
        _scored("pkg/b.py", "crap_limit( x )", ccn=12, cov=1.0, start=1),
        _scored("pkg/c.py", "ccn_limit( x )", ccn=7, cov=1.0, start=1),
        _scored("pkg/d.py", "cov_limit( x )", ccn=2, cov=0.2, start=1),
        _scored("pkg/e.py", "crap_goal_miss( x )", ccn=3, cov=0.5, start=1),
        _scored("pkg/f.py", "healthy( x )", ccn=2, cov=1.0, start=1),
    ]
    inv = [_inv(r.path, r.long_name, r.ccn, start=r.start, nloc=r.nloc) for r in rows]
    churn = {
        "pkg/a.py": FileChurn(commits=10, authors=2, weight=5.0),
        "pkg/b.py": FileChurn(commits=1, authors=1, weight=0.1),
        "pkg/c.py": FileChurn(commits=1, authors=1, weight=0.2),
        "pkg/d.py": FileChurn(commits=1, authors=1, weight=0.3),
        "pkg/e.py": FileChurn(commits=8, authors=2, weight=4.0),
        "pkg/f.py": FileChurn(commits=10, authors=2, weight=5.0),
    }

    wl = worklist.build_worklist(
        inv, churn, floor=5, top=20, marks=_marks(rows),
        thresholds=worklist.thresholds_from_config(cfg),
    )

    names = [e.long_name for e in wl.active]
    tiers = [(e.long_name, e.tier, e.tier_reason) for e in wl.active]
    assert "healthy( x )" not in names
    assert [e.tier for e in wl.active[:3]] == ["limit", "limit", "limit"]
    assert [e.tier for e in wl.active[3:]] == ["goal", "goal"]
    assert dict((n, r) for n, _, r in tiers) == {
        "crap_limit( x )": "target",
        "ccn_limit( x )": "ccn_max",
        "cov_limit( x )": "coverage_min",
        "goal_hot( x )": "ccn_goal",
        "crap_goal_miss( x )": "crap_goal",
    }


def test_worklist_coverage_goal_steers_under_covered_functions_until_met():
    cfg = _cfg("", "coverage_goal = 80\n")
    low_rows = [
        _scored("pkg/a.py", "covered( x )", ccn=2, cov=1.0, nloc=10, start=1),
        _scored("pkg/b.py", "small_gap( x )", ccn=1, cov=0.0, nloc=4, start=1),
        _scored("pkg/c.py", "big_gap( x )", ccn=1, cov=0.0, nloc=40, start=1),
        _scored("pkg/d.py", "high_crap_gap( x )", ccn=2, cov=0.0, nloc=6, start=1),
    ]
    inv = [_inv(r.path, r.long_name, r.ccn, start=r.start, nloc=r.nloc) for r in low_rows]
    churn = {r.path: FileChurn(commits=1, authors=1, weight=0.5) for r in low_rows}

    wl_low = worklist.build_worklist(
        inv, churn, floor=5, top=20, marks=_marks(low_rows),
        thresholds=worklist.thresholds_from_config(cfg),
    )
    assert [(e.long_name, e.tier, e.tier_reason) for e in wl_low.active] == [
        ("high_crap_gap( x )", "goal", "coverage_goal"),
        ("big_gap( x )", "goal", "coverage_goal"),
        ("small_gap( x )", "goal", "coverage_goal"),
    ]

    met_rows = [
        _scored("pkg/a.py", "covered( x )", ccn=2, cov=1.0, nloc=10, start=1),
        _scored("pkg/b.py", "small_gap( x )", ccn=1, cov=1.0, nloc=4, start=1),
        _scored("pkg/c.py", "big_gap( x )", ccn=1, cov=1.0, nloc=40, start=1),
        _scored("pkg/d.py", "high_crap_gap( x )", ccn=2, cov=0.5, nloc=6, start=1),
    ]
    wl_met = worklist.build_worklist(
        inv, churn, floor=5, top=20, marks=_marks(met_rows),
        thresholds=worklist.thresholds_from_config(cfg),
    )
    assert wl_met.active == []


def test_worklist_preserves_risk_order_when_no_new_thresholds_are_configured():
    rows = [
        _scored("pkg/a.py", "ok_hot( x )", ccn=5, cov=1.0, start=1),
        _scored("pkg/b.py", "over_cold( x )", ccn=12, cov=1.0, start=1),
    ]
    inv = [_inv(r.path, r.long_name, r.ccn, start=r.start, nloc=r.nloc) for r in rows]
    churn = {
        "pkg/a.py": FileChurn(commits=4, authors=1, weight=2.0),
        "pkg/b.py": FileChurn(commits=1, authors=1, weight=0.1),
    }

    wl = worklist.build_worklist(inv, churn, floor=5, top=10, marks=_marks(rows))

    assert [e.long_name for e in wl.active] == ["ok_hot( x )", "over_cold( x )"]
    assert [(e.tier, e.tier_reason) for e in wl.active] == [(None, None), ("limit", "target")]


def test_gate_rule_includes_limits_and_goals_or_nulls():
    empty = packet.gate_rule(ceiling=10, mark=None, mark_age_days=None, diff_uncovered_max=None)
    assert empty["ccn_max"] is None
    assert empty["coverage_min"] is None
    assert empty["crap_goal"] is None
    assert empty["ccn_goal"] is None
    assert empty["coverage_goal"] is None

    full = packet.gate_rule(
        ceiling=10, mark=15.0, mark_age_days=2, diff_uncovered_max=5,
        ccn_max=8, coverage_min=75.0, crap_goal=4.0, ccn_goal=5, coverage_goal=90.0,
    )
    assert {k: full[k] for k in ("ceiling", "ccn_max", "coverage_min", "crap_goal", "ccn_goal", "coverage_goal")} == {
        "ceiling": 10, "ccn_max": 8, "coverage_min": 75.0,
        "crap_goal": 4.0, "ccn_goal": 5, "coverage_goal": 90.0,
    }


def test_scope_rollup_and_digest_report_coverage_pct_and_coverage_goal_met():
    cfg = _cfg("", "ccn_max = 8\ncoverage_min = 50\ncrap_goal = 4\nccn_goal = 4\ncoverage_goal = 80\n")
    rows_low = [
        _scored("pkg/a.py", "a( )", ccn=2, cov=0.5, scope="pkg"),
        _scored("pkg/b.py", "b( )", ccn=2, cov=0.5, scope="pkg"),
        _scored("tools/t.py", "t( )", ccn=2, cov=0.0, flag="cc-only", scope="tools"),
    ]
    cov_low = digest.scope_coverage_pct(rows_low)
    assert cov_low == {"pkg": 50.0, "tools": None}

    rollup_low = digest.scope_rollup(
        digest.scope_totals(rows_low, target=cfg.target, scope_targets=cfg.scope_targets),
        coverage_pct=cov_low, thresholds=cfg,
    )
    assert rollup_low["pkg"]["coverage_pct"] == 50.0
    assert rollup_low["pkg"]["coverage_goal"] == 80.0
    assert rollup_low["pkg"]["coverage_goal_met"] is False
    assert rollup_low["pkg"]["ccn_max"] == 8
    assert rollup_low["pkg"]["coverage_min"] == 50.0
    assert rollup_low["pkg"]["crap_goal"] == 4.0
    assert rollup_low["pkg"]["ccn_goal"] == 4
    assert rollup_low["tools"]["coverage_pct"] is None
    assert rollup_low["tools"]["coverage_goal"] is None
    assert rollup_low["tools"]["coverage_goal_met"] is None

    rows_high = [
        _scored("pkg/a.py", "a( )", ccn=2, cov=1.0, scope="pkg"),
        _scored("pkg/b.py", "b( )", ccn=2, cov=0.8, scope="pkg"),
        _scored("tools/t.py", "t( )", ccn=2, cov=0.0, flag="cc-only", scope="tools"),
    ]
    cov_high = digest.scope_coverage_pct(rows_high)
    rollup_high = digest.scope_rollup(
        digest.scope_totals(rows_high, target=cfg.target, scope_targets=cfg.scope_targets),
        coverage_pct=cov_high, thresholds=cfg,
    )
    assert rollup_high["pkg"]["coverage_pct"] == 90.0
    assert rollup_high["pkg"]["coverage_goal_met"] is True

    d_low = digest.build_digest(
        rows_high, rows_low, ceiling_of=cfg.ceiling_of,
        coverage_goal_of=cfg.coverage_goal_of,
        prev_coverage=cov_high, cur_coverage=cov_low,
    )
    assert not d_low.quiet
    assert any("coverage_goal_met: false" in line for line in d_low.lines), d_low.lines

    d_high = digest.build_digest(
        rows_low, rows_high, ceiling_of=cfg.ceiling_of,
        coverage_goal_of=cfg.coverage_goal_of,
        prev_coverage=cov_low, cur_coverage=cov_high,
    )
    assert not d_high.quiet
    assert any("coverage_goal_met: true" in line for line in d_high.lines), d_high.lines


def test_report_html_renders_scope_coverage_and_goals_only_when_configured():
    base_block = {
        "functions": 2, "over_target": 0, "crap_load": 4.0, "grade": "A+",
        "coverage_pct": 50.0, "ccn_max": None, "coverage_min": None,
        "crap_goal": None, "ccn_goal": None, "coverage_goal": None, "coverage_goal_met": None,
    }
    plain_html = report._scopes({"trend": {"runs": [{"by_scope": {"pkg": base_block}}]}})
    assert "<th>Coverage</th>" not in plain_html

    goal_block = {**base_block, "coverage_goal": 80.0, "coverage_goal_met": False, "crap_goal": 4.0}
    miss_html = report._scopes({"trend": {"runs": [{"by_scope": {"pkg": goal_block}}]}})
    assert "<th>Coverage</th>" in miss_html
    assert "50.0%" in miss_html
    assert "coverage_goal_met: false" in miss_html

    met_html = report._scopes({"trend": {"runs": [{"by_scope": {"pkg": {
        **goal_block, "coverage_pct": 90.0, "coverage_goal_met": True}}}]}})
    assert "90.0%" in met_html
    assert "coverage_goal_met: true" in met_html


def test_invariants_reject_goal_before_limit_and_bad_rollup_coverage():
    goal_first = [
        worklist.WorklistEntry("pkg", "pkg/a.py", "g()", 1, 5, 4, 4, 5, 2, 1, 1.0, 4.0,
                               "measured", "ok", 4.0, 1.0, None, 0, None, None, "goal", "ccn_goal"),
        worklist.WorklistEntry("pkg", "pkg/b.py", "l()", 1, 5, 8, 8, 5, 1, 1, 0.2, 1.6,
                               "measured", "decompose", 8.0, 1.0, None, 0, None, None, "limit", "target"),
    ]
    with pytest.raises(InternalCheckError):
        invariants.check_worklist(goal_first, [], 1, {"pkg/a.py": FileChurn(2, 1, 1.0),
                                                      "pkg/b.py": FileChurn(1, 1, 0.2)}, tiered=True)

    with pytest.raises(InternalCheckError):
        invariants.check_rollup({"pkg": {
            "functions": 1, "over_target": 0, "crap_load": 2.0, "grade": "A+",
            "coverage_pct": 120.0, "coverage_goal": 80.0, "coverage_goal_met": True,
        }})

    with pytest.raises(InternalCheckError):
        invariants.check_rollup({"pkg": {
            "functions": 1, "over_target": 0, "crap_load": 2.0, "grade": "A+",
            "coverage_pct": 90.0, "coverage_goal": 80.0, "coverage_goal_met": False,
        }})

    bad_limits = [
        worklist.WorklistEntry("pkg", "pkg/a.py", "a()", 1, 5, 8, 8, 5, 1, 1, 0.2, 1.6,
                               "measured", "decompose", 8.0, 1.0, None, 0, None, None, "limit", "target"),
        worklist.WorklistEntry("pkg", "pkg/b.py", "b()", 1, 5, 8, 8, 5, 2, 1, 1.0, 8.0,
                               "measured", "decompose", 8.0, 1.0, None, 0, None, None, "limit", "target"),
    ]
    with pytest.raises(InternalCheckError):
        invariants.check_worklist(bad_limits, [], 2, {"pkg/a.py": FileChurn(1, 1, 0.2),
                                                      "pkg/b.py": FileChurn(2, 1, 1.0)}, tiered=True)


def test_worklist_tiered_healthy_floor_and_report_verdict_chips():
    cfg = _cfg("ccn_goal = 8\n")
    rows = [
        _scored("pkg/a.py", "healthy_floor( x )", ccn=6, cov=1.0, start=1),
        _scored("pkg/b.py", "goal_row( x )", ccn=9, cov=1.0, start=1),
    ]
    inv = [_inv(r.path, r.long_name, r.ccn, start=r.start, nloc=r.nloc) for r in rows]
    churn = {r.path: FileChurn(commits=2, authors=1, weight=1.0) for r in rows}

    wl = worklist.build_worklist(inv, churn, floor=5, top=10, marks=_marks(rows),
                                 thresholds=worklist.thresholds_from_config(cfg))
    assert [(e.long_name, e.tier) for e in wl.active] == [("goal_row( x )", "goal"),
                                                          ("healthy_floor( x )", None)]
    assert worklist.below_coverage_goal({"pkg": 10.0}, worklist.NO_THRESHOLDS) == frozenset()
    assert worklist._uncovered_impact(None, 10) == 0.0

    # Exercise report._verdict_cell tier chips and _scopes unmeasured/empty threshold cells.
    assert "goal:ccn_goal" in report._verdict_cell(
        {"flag": "measured", "remedy": "ok", "tier": "goal", "tier_reason": "ccn_goal"})
    assert "limit:ccn_max" in report._verdict_cell(
        {"flag": "measured", "remedy": "ok", "tier": "limit", "tier_reason": "ccn_max"})
    mixed_html = report._scopes({"trend": {"runs": [{"by_scope": {
        "pkg": {"functions": 1, "over_target": 0, "crap_load": 2.0, "grade": "A+",
                "coverage_pct": 80.0, "ccn_max": 8, "coverage_min": None,
                "crap_goal": None, "ccn_goal": None, "coverage_goal": None, "coverage_goal_met": None},
        "tools": {"functions": 1, "over_target": 0, "crap_load": 2.0, "grade": "A+",
                  "coverage_pct": None, "ccn_max": None, "coverage_min": None,
                  "crap_goal": None, "ccn_goal": None, "coverage_goal": None, "coverage_goal_met": None},
    }}]}})
    assert "ccn_max 8" in mixed_html and "80.0%" in mixed_html and ">-<" in mixed_html


def test_inproc_cli_text_worklist_brief_digest_next_item_and_report(tmp_path: Path, capsys):
    """Run CLI paths in-process so unit coverage exercises text printers and digest goal branches."""
    from cli_inproc_repo import commit_all, git, istanbul
    from crapkit.cli import main

    repo = tmp_path / "inproc"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "app.ts").write_text(
        "export function high(n: number) {\n"
        "  if (n === 1) return 1;\n  if (n === 2) return 2;\n  if (n === 3) return 3;\n"
        "  if (n === 4) return 4;\n  if (n === 5) return 5;\n  if (n === 6) return 6;\n"
        "  if (n === 7) return 7;\n  return 0;\n}\n"
        "export function mid(n: number) {\n"
        "  if (n === 1) return 1;\n  if (n === 2) return 2;\n  if (n === 3) return 3;\n"
        "  return 0;\n}\n"
        "export function ok_fn(n: number) { return n + 1; }\n",
        encoding="utf-8", newline="\n",
    )
    (repo / "crapkit.toml").write_text(
        '[crapkit]\ntarget = 10\nworklist_floor = 5\n\n'
        '[[scope]]\nname = "src"\npaths = ["src"]\nlanguages = ["typescript"]\n'
        'ccn_max = 7\ncoverage_min = 50\ncrap_goal = 3.5\nccn_goal = 3\ncoverage_goal = 95\n\n'
        '[[lane]]\nname = "unit"\ncommand = "python -c pass"\n'
        'artifact = "coverage/unit.json"\nparser = "istanbul"\nscopes = ["src"]\n',
        encoding="utf-8", newline="\n",
    )
    istanbul(repo, "coverage/unit.json", "src/app.ts",
             {"high": (1, 10, 2), "mid": (11, 16, 2), "ok_fn": (17, 17, 1)})
    git(repo, "init", "-q")
    commit_all(repo, "init")

    assert main(["coverage", "--reuse-artifacts", "--repo", str(repo)]) == 0
    capsys.readouterr()

    assert main(["worklist", "--repo", str(repo)]) == 0
    wl_txt = capsys.readouterr().out
    assert "limit:ccn_max" in wl_txt and "goal:" in wl_txt

    assert main(["brief", "src/app.ts", "mid", "--repo", str(repo)]) == 0
    brief_txt = capsys.readouterr().out
    assert "limits: ccn_max 7, coverage_min 50%" in brief_txt
    assert "goals: crap_goal 3.5, ccn_goal 3, coverage_goal 95%" in brief_txt

    assert main(["next-item", "--top", "3", "--repo", str(repo)]) == 0
    ni_doc = json.loads(capsys.readouterr().out)
    assert ni_doc["items"][0]["tier"] == "limit"
    assert any(item["tier"] == "goal" for item in ni_doc["items"])

    assert main(["brief", "--batch", "3", "--repo", str(repo)]) == 0
    capsys.readouterr()

    # Second run after adding a small function so digest speaks with coverage_goal_met.
    with open(repo / "src" / "app.ts", "a", encoding="utf-8", newline="\n") as fh:
        fh.write("export function extra(n: number) { if (n > 0) return 1; return 0; }\n")
    commit_all(repo, "second")
    assert main(["coverage", "--reuse-artifacts", "--repo", str(repo)]) == 0
    capsys.readouterr()

    assert main(["digest", "--repo", str(repo)]) == 0
    dig_txt = capsys.readouterr().out
    assert "coverage_goal_met: false" in dig_txt

    assert main(["report", "--out", "out.html", "--repo", str(repo)]) == 0
    capsys.readouterr()
    assert "coverage_goal_met: false" in (repo / "out.html").read_text(encoding="utf-8")

    # Exercise healthy-row tier rank (2) in _next_sort_key under tiered mode.
    from crapkit.cli.queue import _next_sort_key
    ok_row = _scored("pkg/ok.py", "ok( )", ccn=2, cov=1.0)
    adm = worklist.admission({"pkg/ok.py": FileChurn(1, 1, 0.5)}, 5)
    assert _next_sort_key(ok_row, adm, True, {})[0] == 2


def test_agent_fields_and_mcp_schemas_declare_new_threshold_fields():
    wl_props = PAYLOADS["worklist --json"]["active"]["items"]["properties"]
    assert {"tier", "tier_reason"} <= set(wl_props)

    ni_props = PAYLOADS["next-item"]["item"]["properties"]
    assert {"tier", "tier_reason"} <= set(ni_props)

    gate_props = PAYLOADS["brief --json"]["gate_rule"]["properties"]
    assert {"ccn_max", "coverage_min", "crap_goal", "ccn_goal", "coverage_goal"} <= set(gate_props)

    for payload_name in ("trend --json", "coverage --json"):
        scope_props = (
            PAYLOADS[payload_name]["runs"]["items"]["properties"]["by_scope"]["additionalProperties"]["properties"]
            if payload_name == "trend --json"
            else PAYLOADS[payload_name]["by_scope"]["additionalProperties"]["properties"]
        )
        assert {"coverage_pct", "ccn_max", "coverage_min", "crap_goal",
                "ccn_goal", "coverage_goal", "coverage_goal_met"} <= set(scope_props)

    by_name = {tool["name"]: tool["outputSchema"] for tool in mcp_server.tool_listing()}
    assert "tier" in by_name["list_worklist"]["properties"]["active"]["items"]["properties"]
    assert "tier" in by_name["get_next_item"]["properties"]["item"]["properties"]
    assert "crap_goal" in by_name["get_function_brief"]["properties"]["gate_rule"]["properties"]
    assert "coverage_goal_met" in (
        by_name["get_trend"]["properties"]["runs"]["items"]["properties"]["by_scope"]
        ["additionalProperties"]["properties"]
    )
    assert output_schema("brief --json")["gate_rule"]["properties"]["coverage_goal"]["type"] == ("number", "null")



def test_worklist_limit_reason_ccn_max_boundary_cc_only_and_dormant_sort():
    from types import SimpleNamespace
    from crapkit.score import ScoredRow
    from crapkit.store import InventoryRow
    from crapkit.worklist import Marks, Thresholds, _has_threshold, _limit_reason, build_worklist

    th = Thresholds(
        ccn_max_of=lambda scope: 5,
        coverage_min_of=lambda scope: 90.0 if scope == "api" else 80.0,
        crap_goal_of=lambda scope: None,
        ccn_goal_of=lambda scope: None,
        coverage_goal_of=lambda scope: None,
        active=True,
    )
    # Boundary: ccn == ccn_max is NOT a ccn_max violation; ccn == ccn_max + 1 IS
    assert _limit_reason("src", 5, 1.0, "measured", "ok", th) is None
    assert _limit_reason("src", 6, 1.0, "measured", "ok", th) == "ccn_max"
    # cc-only rows are unmeasured so coverage_min does not fire on them
    assert _limit_reason("src", 2, 0.0, "cc-only", "ok", th) is None
    # scope-specific coverage_min (90% on api vs 80% default)
    assert _limit_reason("api", 2, 0.85, "measured", "ok", th) == "coverage_min"
    assert _limit_reason("src", 2, 0.85, "measured", "ok", th) is None

    # _has_threshold works on minimal cfg without scopes attribute
    assert _has_threshold(SimpleNamespace(ccn_max=5)) is True
    assert _has_threshold(SimpleNamespace()) is False

    # build_worklist classifies cc-only rows cleanly when coverage_min is set,
    # and sorts dormant entries by tier when thresholds are active
    inv = [
        InventoryRow("src", "src/a.py", "f()", 1, 5, 2, 1, 1, 5, 1, 1, 0, 1, False),
        InventoryRow("src", "src/z.py", "g()", 1, 5, 2, 1, 1, 5, 1, 1, 0, 1, False),
        InventoryRow("src", "src/c.py", "h()", 1, 5, 4, 1, 1, 5, 1, 1, 0, 1, False),
    ]
    from crapkit.keys import lookup
    verdicts = {
        lookup(inv[0]): ("cc-only", "ok"),
        lookup(inv[1]): ("measured", "ok"),
        lookup(inv[2]): ("measured", "ok"),
    }
    scores = {
        lookup(inv[0]): (2.0, 0.0, None),
        lookup(inv[1]): (2.5, 0.5, "statement"),
        lookup(inv[2]): (4.0, 1.0, "statement"),
    }
    wl = build_worklist(inv, {}, floor=1, top=10, marks=Marks(verdicts=verdicts, scores=scores), thresholds=th)
    assert [e.long_name for e in wl.dormant] == ["g()", "f()", "h()"]
    assert wl.dormant[0].tier == "limit" and wl.dormant[0].tier_reason == "coverage_min"
    assert wl.dormant[1].tier is None

    # digest._goal_met, digest._mean_pct, worklist._measured_cov_below, worklist.classify_row
    from crapkit.digest import _goal_met, _mean_pct
    from crapkit.worklist import _measured_cov_below, classify_row
    assert _goal_met(80.0 - 5e-10, 80.0) is True
    assert _goal_met(80.0 - 1e-9, 80.0) is True
    assert _goal_met(79.5, 80.0) is False
    assert _mean_pct([1 / 3]) == 33.33
    assert _measured_cov_below(None, "measured", 80.0) is False
    assert _measured_cov_below(0.795, "measured", 80.0) is True
    assert _measured_cov_below(0.80 - 1e-11, "measured", 80.0) is False
    assert _measured_cov_below(0.799, "measured", 80.0) is True
    assert classify_row("api", 2, 2.0, 0.0, "cc-only", "ok", th, frozenset({"api"})) == (None, None)
