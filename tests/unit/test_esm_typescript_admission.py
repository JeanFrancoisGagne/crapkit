"""Admission tests for ESM/CommonJS TypeScript (.mts and .cts).

TypeScript scopes claim .mts and .cts on by default, analyze maps both to
lizard's TypeScriptReader with template masking and typed expression-arrow
mode enabled, istanbul coverage joins them like .ts, the lane filter guard
rejects .cts filters beside --coverage, and init excludes **/*.config.cts.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import lizard
import pytest

from crapkit import analyze, coverage_istanbul, lizardtypescript
from crapkit.config import Config, ConfigError, Scope, load_config_text
from crapkit.errors import ToolError
from crapkit.lane_command import refuse_lint
from crapkit.languages import LANGUAGE_EXTENSIONS
from crapkit.scaffold import DEFAULT_EXCLUDES, sniff_scopes, starter_toml
from crapkit.score import score_rows
from crapkit.snapshot import build_inventory_rows
from crapkit.universe import scan_files

SAMPLE_TS = """\
export const first = <T,>(xs: T[]): T | undefined =>
  xs.length > 0 ? xs[0] : undefined;

export function format(v: number, label: string): string {
  const text = `outer ${v > 0 ? `inner ${label}` : "none"}`;
  if (v < 0) {
    return "neg";
  }
  return text;
}

export const wrap = (xs: number[]) =>
  xs.map((x: number) => (x > 0 ? x : 0));
"""

METAMORPHIC_TS = """\
export function classify(n: number): string {
  switch (n) {
    case 0:
      return "zero";
    case 1:
      return "one";
    default:
      return "many";
  }
}

export const pick = <T,>(a: T | undefined, b: T): T => a ?? b;

export function clamp(v: number, lo: number, hi: number): number {
  if (v < lo) {
    return lo;
  }
  if (v > hi) {
    return hi;
  }
  return v;
}
"""


def _strip_path(records: list) -> list[tuple]:
    return [(r.long_name, r.start, r.end, r.nloc, r.ccn_std, r.ccn_mod, r.ccn,
             r.params, r.nesting, r.cognitive, r.occurrence, r.inline_body)
            for r in records]


@pytest.mark.parametrize("name", ["a.mts", "a.cts", "A.MTS", "A.CTS"])
def test_analyze_source_matches_ts_for_mts_and_cts(name: str):
    expected = _strip_path(analyze.analyze_source("a.ts", SAMPLE_TS))
    actual = _strip_path(analyze.analyze_source(name, SAMPLE_TS))

    assert len(expected) >= 3
    assert actual == expected


@pytest.mark.parametrize("name", ["probe.mts", "probe.cts", "PROBE.MTS", "PROBE.CTS"])
def test_metamorphic_ts_mts_cts_give_equal_records_on_same_bytes(name: str):
    expected = _strip_path(analyze.analyze_source("probe.ts", METAMORPHIC_TS))
    actual = _strip_path(analyze.analyze_source(name, METAMORPHIC_TS))

    assert len(expected) == 3
    assert actual == expected


@pytest.mark.parametrize("name", ["a.ts", "a.tsx", "a.mts", "a.cts", "A.MTS", "A.CTS"])
def test_uses_type_syntax_and_reads_templates_cover_mts_and_cts(name: str):
    assert lizardtypescript.uses_type_syntax(name) is True
    assert lizardtypescript.reads_templates(lizard.get_reader_for(name)) is True


@pytest.mark.parametrize("name", ["a.js", "a.mjs", "a.cjs"])
def test_uses_type_syntax_stays_false_for_javascript(name: str):
    assert lizardtypescript.uses_type_syntax(name) is False


@pytest.mark.parametrize("name", ["a.mts", "a.cts"])
def test_expression_arrow_type_comma_refusal_fires_on_mts_and_cts(name: str):
    ambiguous = "const f = (a) => g<A, B>(a);\n"
    records = analyze.analyze_source(name, ambiguous, note=False)

    assert isinstance(records, analyze.UnanalyzableFile)
    assert "expression-arrow body has '<' before a comma" in records.reason


@pytest.mark.parametrize("name", ["a.mts", "a.cts", "A.MTS", "A.CTS"])
def test_analysis_key_names_typescript_reader_with_typed_flag(name: str):
    key = analyze._analysis_key(name, "digest123")
    version = analyze.ANALYSIS_VERSIONS["typescript"]

    assert key == (f"lizard_languages.typescript.TypeScriptReader:0:1:"
                   f"typescript-analysis={version}:digest123")


def test_cache_written_through_fallback_reader_misses_for_mts(tmp_path: Path):
    src = tmp_path / "a.mts"
    src.write_text(SAMPLE_TS, encoding="utf-8")
    digest = hashlib.sha256(src.read_bytes()).hexdigest()
    fallback_key = f"crapkit.lizardclike.CLikeReader:0:0::{digest}"
    stale_cache = {"fingerprint": analyze.fingerprint(), "entries": {fallback_key: []}}

    records, hits, updated = analyze.analyze_files(tmp_path, ["a.mts"], cache=stale_cache)

    assert hits == 0
    assert len(records["a.mts"]) >= 3
    assert analyze._analysis_key("a.mts", digest) in updated["entries"]


def test_istanbul_artifact_joins_coverage_for_mts_and_cts(tmp_path: Path):
    web = tmp_path / "web"
    web.mkdir()
    mts_src = ("export function clamp(v: number, lo: number): number {\n"
               "  if (v < lo) {\n"
               "    return lo;\n"
               "  }\n"
               "  return v;\n"
               "}\n")
    cts_src = ("function pick(v: number, hi: number): number {\n"
               "  if (v > hi) {\n"
               "    return hi;\n"
               "  }\n"
               "  return v;\n"
               "}\n"
               "export = { pick };\n")
    (web / "b.mts").write_text(mts_src, encoding="utf-8")
    (web / "c.cts").write_text(cts_src, encoding="utf-8")

    b_abs = str(web / "b.mts")
    c_abs = str(web / "c.cts")
    cov_path = tmp_path / "coverage-final.json"
    cov_path.write_text(json.dumps({
        b_abs: {
            "path": b_abs,
            "fnMap": {"0": {"name": "clamp", "decl": {"start": {"line": 1}},
                            "loc": {"start": {"line": 1}, "end": {"line": 6}}}},
            "f": {"0": 2},
            "branchMap": {"0": {"loc": {"start": {"line": 2}},
                                "locations": [{"start": {"line": 2}}, {"start": {"line": 2}}]}},
            "b": {"0": [1, 1]},
        },
        c_abs: {
            "path": c_abs,
            "fnMap": {"0": {"name": "pick", "decl": {"start": {"line": 1}},
                            "loc": {"start": {"line": 1}, "end": {"line": 6}}}},
            "f": {"0": 2},
            "branchMap": {"0": {"loc": {"start": {"line": 2}},
                                "locations": [{"start": {"line": 2}}, {"start": {"line": 2}}]}},
            "b": {"0": [1, 1]},
        },
    }), encoding="utf-8")

    records, _, _ = analyze.analyze_files(tmp_path, ["web/b.mts", "web/c.cts"], cache={})
    cov_map, evidence, _ = coverage_istanbul.parse_istanbul_both_file(
        cov_path, repo_root=str(tmp_path))
    inv_rows = build_inventory_rows({"web": [*records["web/b.mts"], *records["web/c.cts"]]})
    scored = score_rows(inv_rows, cov_map, lane_scopes={"web"},
                        evidence_by_path={p: [e] for p, e in evidence.items()})

    by_path = {row.path: row for row in scored}
    assert by_path["web/b.mts"].flag == "measured"
    assert by_path["web/b.mts"].cov == pytest.approx(1.0)
    assert by_path["web/c.cts"].flag == "measured"
    assert by_path["web/c.cts"].cov == pytest.approx(1.0)


def test_scan_files_claims_mts_and_cts_under_typescript_and_not_tsx():
    files = ["web/a.ts", "web/b.mts", "web/c.cts", "web/App.tsx"]
    ts_scope = Scope(name="web", paths=("web",), languages=("typescript",))
    tsx_scope = Scope(name="ui", paths=("web",), languages=("tsx",))

    ts_plan = scan_files(files, Config(scopes=(ts_scope,)))
    tsx_plan = scan_files(files, Config(scopes=(tsx_scope,)))

    assert ts_plan.by_scope == {"web": ["web/a.ts", "web/b.mts", "web/c.cts"]}
    assert tsx_plan.by_scope == {"ui": ["web/App.tsx"]}
    assert "web/b.mts" not in tsx_plan.by_scope["ui"]
    assert "web/c.cts" not in tsx_plan.by_scope["ui"]


def _vitest_toml(command: str) -> str:
    return ('[[scope]]\nname = "web"\npaths = ["web"]\nlanguages = ["typescript"]\n'
            '[[lane]]\nname = "unit"\n'
            f'command = "{command}"\n'
            'artifact = "cov.json"\nparser = "istanbul"\nscopes = ["web"]\n')


@pytest.mark.parametrize("suffix", [".ts", ".mts", ".cts"])
def test_lane_filter_guard_rejects_ts_mts_and_cts_filters_beside_coverage(suffix: str):
    cfg = load_config_text(_vitest_toml(f"vitest run web/util{suffix} --coverage"))
    with pytest.raises(ConfigError, match="file filter"):
        refuse_lint(None, cfg.lanes)


def test_lane_filter_guard_allows_cts_config_flag_value():
    cfg = load_config_text(_vitest_toml("vitest run --coverage --config vitest.config.cts"))
    refuse_lint(None, cfg.lanes)


def test_default_excludes_and_init_include_config_cts():
    assert "**/*.config.cts" in DEFAULT_EXCLUDES
    assert sniff_scopes(["vitest.config.cts", "web/a.mts"]) == {"web": ("typescript",)}
    toml = starter_toml(scopes={"web": ("typescript",)}, lanes=[])
    assert '"**/*.config.cts"' in toml


@pytest.mark.parametrize("path", ["a.mts", "a.cts", "web/B.MTS", "web/C.CTS"])
def test_analysis_version_of_answers_typescript_number_without_bump(path: str):
    assert analyze.ANALYSIS_VERSIONS["typescript"] == 13
    assert analyze.analysis_version_of(path) == (("typescript", 13),)


def test_raising_typescript_analysis_version_invalidates_mts_and_cts_cache(
        tmp_path: Path, monkeypatch):
    for rel in ("a.mts", "b.cts"):
        (tmp_path / rel).write_text("export function f(x: number) { return x ? 1 : 0; }\n",
                                    encoding="utf-8")
    _, _, cache = analyze.analyze_files(tmp_path, ["a.mts", "b.cts"], cache={})
    _, warm_hits, _ = analyze.analyze_files(tmp_path, ["a.mts", "b.cts"], cache=cache)
    assert warm_hits == 2

    monkeypatch.setitem(analyze.ANALYSIS_VERSIONS, "typescript",
                        analyze.ANALYSIS_VERSIONS["typescript"] + 1)
    _, after_hits, _ = analyze.analyze_files(tmp_path, ["a.mts", "b.cts"], cache=cache)
    assert after_hits == 0


def test_language_extensions_maps_ts_mts_cts_to_typescript():
    assert LANGUAGE_EXTENSIONS["typescript"] == (".ts", ".mts", ".cts")
