"""Identify low-value, brittle, redundant, and high-cost tests in crapkit.

Combines four objective signals:
1. Static AST & dependency classification (production import reach vs doc/prose/
   workflow/pin/meta-tool/source-text policing).
2. Git churn & repair frequency (tests repeatedly patched for pins, timeouts,
   wording, or goldens without catching production regressions).
3. Empirical pytest JUnit timings (--junit) and per-file src/crapkit line
   coverage (--cov-json or --cov-db).
4. Greedy set-cover marginal coverage analysis (identifies files with zero
   unique lines or redundant coverage per second).

Usage:
    python tools/testing/audit_test_value.py [--repo .] [--junit FILE ...]
        [--cov-json FILE] [--cov-db .coverage] [--json OUT.json] [--md OUT.md]
"""
from __future__ import annotations

import argparse
import ast
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import xml.etree.ElementTree as ET

DOC_TARGETS = (
    "README.md", "CHANGELOG.md", "CONTEXT.md", "AGENTS.md", "CONTRIBUTING.md",
    "SECURITY.md", "SKILL.md", "docs/", "handbook.html", "help_words.txt",
    "architecture_review", "upgrading.md", "public-api.md", "adoption.md",
    "agent-json.md", "commands.md", "lanes.md", "ratchet.md", "accuracy.md",
)
WORKFLOW_TARGETS = (
    ".github/workflows", "ci.yml", "deploy.yml", "accuracy.yml", "lock-refresh.yml",
    "npm-publish.yml", "MAP.toml", "pins.toml", "action.yml", "pre-commit-hooks",
    "pyproject.toml", "server.json", "marketplace.json", "plugin.json",
    "tools/release", "tools/docs", "tools/testing",
)
META_ACCURACY_TARGETS = (
    "tools/accuracy", "mutation.py", "retro.py", "change_control.py",
    "wheel_diff.py", "corpus.py", "regenerate.py", "survivors.tsv",
    "equivalent.tsv", "floors.tsv", "counts.tsv", "changes.tsv",
    "seed-changes.tsv", "rulings.tsv", "calcs.tsv", "ledger.tsv",
    "bugs.tsv", "triage.tsv", "rewritten.tsv", "goldens.lock",
)
FLAKY_SIGNALS = (
    "time.sleep", "perf_counter", "monotonic", "timeout", "watchdog",
    "suspend", "clock", "repeat", "SIG", "os.kill", "thread",
)
SUBPROCESS_SIGNALS = (
    "subprocess.", "Popen(", "run_cli(", "docker ", "docker\"", "git ", "uv ",
    "pip ", "npm ", "npx ",
)
PROSE_NAME_HINTS = (
    "_docs_", "_doc_", "docs_contract", "readme", "changelog", "upgrading",
    "help_words", "printed_text", "planning_id", "path_length", "architecture_review",
    "generated_guidance", "stale_touch_pages", "handbook", "skills_contract",
    "plugin_readme", "plugin_install_lines", "demo_docs", "fresh_user_docs",
    "cli_docs", "handle_docs", "agents_block",
)
WORKFLOW_NAME_HINTS = (
    "_workflow", "_ci_", "deploy_pins", "action_contract", "precommit_contract",
    "ci_install", "registry_manifest", "release_", "lock_refresh", "npm_",
    "wheel_carries", "plugin_hook_readers",
)
STATIC_SRC_NAME_HINTS = (
    "_imports", "lazy_families", "config_shape", "version_metadata_cost",
    "no_old_verify_keys", "mark_lookups_go_through_keys", "retention_keys_deprecated",
    "mutation_rows_name_live", "guard_cost", "tracked_path", "tracked_text",
    "printed_text_is_ascii",
)
REPAIR_RE = re.compile(
    r"\b(repair|fix|flake|flaky|timeout|pin|golden|update|bump|churn|retry)\b", re.I
)
SRC_MARKERS = ("src/crapkit", '"src", "crapkit"', "'src', 'crapkit'")
TEXT_READERS = (".read_text(", "ast.parse(", "git ls-files")
ACCURACY_META_PARTS = ("change_control", "suite_strength", "corpus_goldens", "kit/")
LineKey = tuple[str, int]


@dataclass
class FileAudit:
    path: str
    suite: str
    loc: int
    test_defs: int
    parametrize_calls: int
    imports_crapkit: bool
    imports_tools: bool
    reads_docs: bool
    reads_workflows: bool
    reads_meta_accuracy: bool
    reads_src_as_text: bool
    spawns_subprocess: bool
    has_flaky_signals: bool
    git_commits: int = 0
    git_repair_commits: int = 0
    duration_s: float = 0.0
    executed_tests: int = 0
    failed_tests: int = 0
    src_lines_covered: int = 0
    unique_src_lines: int = 0
    set_cover_rank: int = 0
    set_cover_gain: int = 0
    category: str = "CORE_BEHAVIOR"
    purge_tier: str = "KEEP"
    reasons: list[str] = field(default_factory=list)


@dataclass
class EmpiricalData:
    commits: Counter
    repairs: Counter
    durations: dict[str, float]
    exec_counts: Counter
    fail_counts: Counter
    cov_total: dict[str, int]
    cov_unique: dict[str, int]
    sc_ranks: dict[str, int]
    sc_gains: dict[str, int]
    has_cov: bool


def _has_any(text: str, needles: tuple[str, ...]) -> bool:
    for needle in needles:
        if needle in text:
            return True
    return False


def _import_names(node: ast.AST) -> list[str]:
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if isinstance(node, ast.ImportFrom):
        return [node.module or ""]
    return []


def _is_crapkit_mod(name: str) -> bool:
    return name == "crapkit" or name.startswith("crapkit.")


def _is_tools_mod(name: str) -> bool:
    return name.startswith(("tools", "accuracy"))


def _is_test_def(node: ast.AST) -> bool:
    return isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_")


def _is_parametrize(node: ast.AST) -> bool:
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "parametrize"


def _parse_nodes(src: str) -> list[ast.AST]:
    try:
        return list(ast.walk(ast.parse(src)))
    except SyntaxError:
        return []


def _ast_info(src: str) -> tuple[int, int, bool, bool, bool]:
    nodes = _parse_nodes(src)
    tdefs = sum(map(_is_test_def, nodes))
    pcalls = sum(map(_is_parametrize, nodes))
    names = [m for n in nodes for m in _import_names(n)]
    imp_ck = any(map(_is_crapkit_mod, names))
    imp_tools = any(map(_is_tools_mod, names))
    reads_txt = _has_any(src, SRC_MARKERS) and _has_any(src, TEXT_READERS)
    return tdefs, pcalls, imp_ck, imp_tools, reads_txt


def _git_churn(repo: Path, limit: int = 1200) -> tuple[Counter, Counter]:
    commits: Counter = Counter()
    repairs: Counter = Counter()
    r = subprocess.run(
        ["git", "log", f"-n{limit}", "--format=@@@%s", "--name-only"],
        cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if r.returncode != 0:
        return commits, repairs
    is_repair = False
    for line in r.stdout.splitlines():
        if line.startswith("@@@"):
            is_repair = bool(REPAIR_RE.search(line[3:]))
        elif line.startswith("tests/") and line.endswith(".py"):
            commits[line] += 1
            repairs[line] += int(is_repair)
    return commits, repairs


def _classname_to_file(cls: str) -> str | None:
    parts = cls.split(".")
    for i in range(len(parts), 0, -1):
        cand = "/".join(parts[:i]) + ".py"
        if cand.startswith("tests/"):
            return cand
    return None


def _is_failed_case(tc: ET.Element) -> bool:
    return tc.find("failure") is not None or tc.find("error") is not None


def _load_junit(paths: list[Path]) -> tuple[dict[str, float], Counter, Counter]:
    dur: dict[str, float] = defaultdict(float)
    cnt: Counter = Counter()
    fails: Counter = Counter()
    for path in paths:
        if not path.is_file():
            continue
        for tc in ET.parse(path).iter("testcase"):
            cand = _classname_to_file(tc.attrib.get("classname", ""))
            if cand is None:
                continue
            dur[cand] += float(tc.attrib.get("time", "0") or 0.0)
            cnt[cand] += 1
            fails[cand] += int(_is_failed_case(tc))
    return dur, cnt, fails


def _load_cov_json(path: Path) -> dict[str, set[LineKey]]:
    if not path.is_file():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    out: dict[str, set[LineKey]] = {}
    for tf, src_map in raw.items():
        out[tf] = {(sf, int(ln)) for sf, lines in src_map.items() for ln in lines}
    return out


def _rel_src(fpath: str, repo: Path) -> str | None:
    try:
        rel = Path(fpath).resolve().relative_to(repo.resolve()).as_posix()
    except ValueError:
        norm = fpath.replace("\\", "/")
        idx = norm.find("src/crapkit/")
        rel = norm[idx:] if idx >= 0 else ""
    return rel if rel.startswith("src/crapkit/") else None


def _decode_bits(numbits: bytes) -> list[int]:
    out: list[int] = []
    for i, val in enumerate(numbits):
        if not val:
            continue
        for b in range(8):
            if val & (1 << b):
                out.append(i * 8 + b)
    return out


def _read_src_files(cur: sqlite3.Cursor, repo: Path) -> dict[int, str]:
    src_files: dict[int, str] = {}
    for fid, fp in cur.execute("SELECT id, path FROM file"):
        rel = _rel_src(fp, repo)
        if rel:
            src_files[fid] = rel
    return src_files


def _read_contexts(cur: sqlite3.Cursor) -> dict[int, str]:
    ctxs: dict[int, str] = {}
    for cid, ctx in cur.execute("SELECT id, context FROM context"):
        norm = (ctx or "").replace("\\", "/")
        if "::" in norm and norm.startswith("tests/"):
            ctxs[cid] = norm.split("::", 1)[0]
    return ctxs


def _load_cov_db(cov_db: Path, repo: Path) -> dict[str, set[LineKey]]:
    if not cov_db.is_file():
        return {}
    conn = sqlite3.connect(str(cov_db))
    try:
        cur = conn.cursor()
        src_files, ctxs = _read_src_files(cur, repo), _read_contexts(cur)
        return _collect_line_bits(cur, src_files, ctxs)
    finally:
        conn.close()


def _collect_line_bits(
    cur: sqlite3.Cursor, src_files: dict[int, str], ctxs: dict[int, str]
) -> dict[str, set[LineKey]]:
    out: dict[str, set[LineKey]] = defaultdict(set)
    for fid, cid, bits in cur.execute("SELECT file_id, context_id, numbits FROM line_bits"):
        rel, tf = src_files.get(fid), ctxs.get(cid)
        if rel and tf:
            out[tf].update((rel, ln) for ln in _decode_bits(bits))
    return dict(out)


def _coverage_stats(file_lines: dict[str, set[LineKey]]) -> tuple[dict[str, int], dict[str, int]]:
    owners: Counter = Counter()
    for lines in file_lines.values():
        owners.update(lines)
    total = {tf: len(lines) for tf, lines in file_lines.items()}
    unique = {tf: sum(1 for k in lines if owners[k] == 1) for tf, lines in file_lines.items()}
    return total, unique


def _pick_next_cover(
    remaining: set[str],
    file_lines: dict[str, set[LineKey]],
    covered: set[LineKey],
    durations: dict[str, float],
) -> tuple[str | None, int]:
    best_tf, best_score, best_gain = None, -1.0, 0
    for tf in sorted(remaining):
        gain = len(file_lines[tf] - covered)
        if gain == 0:
            continue
        score = gain / max(durations.get(tf, 0.1), 0.1)
        if score > best_score:
            best_tf, best_score, best_gain = tf, score, gain
    return best_tf, best_gain


def _greedy_set_cover(
    file_lines: dict[str, set[LineKey]],
    durations: dict[str, float],
) -> tuple[dict[str, int], dict[str, int]]:
    covered: set[LineKey] = set()
    remaining = {tf for tf, lines in file_lines.items() if lines}
    ranks: dict[str, int] = {}
    gains: dict[str, int] = {}
    rank = 0
    while remaining:
        tf, gain = _pick_next_cover(remaining, file_lines, covered, durations)
        if tf is None or gain == 0:
            break
        rank += 1
        ranks[tf] = rank
        gains[tf] = gain
        covered.update(file_lines[tf])
        remaining.remove(tf)
    return ranks, gains


def _set_cat(a: FileAudit, cat: str, tier: str, reason: str) -> None:
    a.category = cat
    a.purge_tier = tier
    a.reasons.append(reason)


def _classify_suite(a: FileAudit) -> bool:
    if a.suite == "deploy":
        _set_cat(a, "DEPLOY_BLOAT", "PURGE_HIGH", "heavy deploy/container/process matrix test")
        return True
    if a.suite != "accuracy":
        return False
    if _has_any(a.path.lower(), ACCURACY_META_PARTS):
        _set_cat(a, "ACCURACY_BUREAUCRACY", "PURGE_HIGH", "accuracy self-policing / meta-tool / golden-lock")
    else:
        _set_cat(a, "ACCURACY_ORACLE", "PURGE_CANDIDATE", "heavy accuracy oracle suite")
    return True


def _is_prose_police(a: FileAudit, name: str) -> bool:
    return _has_any(name, PROSE_NAME_HINTS) or (a.reads_docs and not a.imports_crapkit)


def _is_workflow_police(a: FileAudit, name: str) -> bool:
    return _has_any(name, WORKFLOW_NAME_HINTS) or (a.reads_workflows and not a.imports_crapkit)


def _is_meta_police(a: FileAudit) -> bool:
    return a.reads_meta_accuracy or (a.imports_tools and not a.imports_crapkit)


def _is_static_police(a: FileAudit, name: str) -> bool:
    return _has_any(name, STATIC_SRC_NAME_HINTS) or (a.reads_src_as_text and not a.imports_crapkit)


def _hall_monitor_match(a: FileAudit) -> tuple[str, str, str] | None:
    name = Path(a.path).name.lower()
    if _is_prose_police(a, name):
        return ("PROSE_DOC_POLICE", "PURGE_HIGH", "polices markdown prose or doc formatting")
    if _is_workflow_police(a, name):
        return ("WORKFLOW_PIN_POLICE", "PURGE_HIGH", "polices CI YAML, pins, or release scripts")
    return None


def _meta_monitor_match(a: FileAudit) -> tuple[str, str, str] | None:
    name = Path(a.path).name.lower()
    if _is_meta_police(a):
        return ("META_TOOL_TEST", "PURGE_HIGH", "tests internal meta tooling rather than crapkit")
    if _is_static_police(a, name):
        return ("STATIC_SRC_POLICE", "PURGE_HIGH", "static source-text policing check")
    return None


def _classify_hall_monitor(a: FileAudit) -> bool:
    match = _hall_monitor_match(a) or _meta_monitor_match(a)
    if match is None:
        return False
    _set_cat(a, *match)
    return True


def _behavior_match(a: FileAudit) -> tuple[str, str, str] | None:
    if a.reads_src_as_text:
        return ("STATIC_SRC_POLICE", "PURGE_CANDIDATE", "inspects source files as text")
    if a.reads_docs or a.reads_workflows:
        return ("PROSE_OR_META_HYBRID", "PURGE_CANDIDATE", "couples behavioral test to docs/workflows")
    if not a.imports_crapkit and a.suite == "unit":
        return ("NO_SRC_IMPORT", "PURGE_HIGH", "unit test never imports crapkit")
    return None


def _runtime_match(a: FileAudit) -> tuple[str, str, str] | None:
    if a.has_flaky_signals and a.spawns_subprocess:
        return ("TIMING_SUBPROCESS_FLAKY", "PURGE_CANDIDATE", "spawns subprocesses with timing sensitivity")
    if a.suite == "e2e":
        return ("E2E_SUBPROCESS", "REVIEW_E2E", "full-process e2e test (check unique coverage)")
    return None


def _classify_behavior(a: FileAudit) -> None:
    match = _behavior_match(a) or _runtime_match(a)
    if match is not None:
        _set_cat(a, *match)


def _is_redundant(a: FileAudit) -> bool:
    return a.unique_src_lines == 0 and a.set_cover_rank == 0


def _apply_empirical(a: FileAudit, has_cov: bool) -> None:
    if not has_cov or a.executed_tests == 0:
        return
    if a.src_lines_covered == 0 and a.suite == "unit":
        a.purge_tier = "PURGE_HIGH"
        a.reasons.append("empirical 0 src/crapkit lines executed")
    elif _is_redundant(a):
        a.reasons.append("0 unique lines and redundant in greedy set-cover")


def _audit_one(p: Path, repo: Path, emp: EmpiricalData) -> FileAudit:
    rel = p.relative_to(repo).as_posix()
    src = p.read_text(encoding="utf-8", errors="replace")
    tdefs, pcalls, imp_ck, imp_tools, reads_txt = _ast_info(src)
    a = FileAudit(
        path=rel, suite=rel.split("/")[1], loc=len(src.splitlines()),
        test_defs=tdefs, parametrize_calls=pcalls, imports_crapkit=imp_ck,
        imports_tools=imp_tools, reads_docs=_has_any(src, DOC_TARGETS),
        reads_workflows=_has_any(src, WORKFLOW_TARGETS),
        reads_meta_accuracy=_has_any(src, META_ACCURACY_TARGETS),
        reads_src_as_text=reads_txt, spawns_subprocess=_has_any(src, SUBPROCESS_SIGNALS),
        has_flaky_signals=_has_any(src, FLAKY_SIGNALS),
        git_commits=emp.commits[rel], git_repair_commits=emp.repairs[rel],
        duration_s=round(emp.durations.get(rel, 0.0), 3),
        executed_tests=emp.exec_counts.get(rel, 0),
        failed_tests=emp.fail_counts.get(rel, 0),
        src_lines_covered=emp.cov_total.get(rel, 0),
        unique_src_lines=emp.cov_unique.get(rel, 0),
        set_cover_rank=emp.sc_ranks.get(rel, 0),
        set_cover_gain=emp.sc_gains.get(rel, 0),
    )
    if not _classify_suite(a) and not _classify_hall_monitor(a):
        _classify_behavior(a)
    _apply_empirical(a, emp.has_cov)
    return a


def _load_cov_any(cov_json: Path | None, cov_db: Path | None, repo: Path) -> dict[str, set[LineKey]]:
    if cov_json:
        return _load_cov_json(cov_json)
    if cov_db:
        return _load_cov_db(cov_db, repo)
    return {}


def audit_repo(
    repo: Path,
    junit_paths: list[Path],
    cov_json: Path | None,
    cov_db: Path | None,
) -> list[FileAudit]:
    commits, repairs = _git_churn(repo)
    durations, exec_counts, fail_counts = _load_junit(junit_paths)
    file_lines = _load_cov_any(cov_json, cov_db, repo)
    cov_total, cov_unique = _coverage_stats(file_lines)
    sc_ranks, sc_gains = _greedy_set_cover(file_lines, durations)
    emp = EmpiricalData(
        commits, repairs, durations, exec_counts, fail_counts,
        cov_total, cov_unique, sc_ranks, sc_gains, bool(file_lines),
    )
    return [_audit_one(p, repo, emp) for p in sorted((repo / "tests").rglob("test_*.py"))]


def _bucket_table(rows: list[FileAudit], attr: str) -> list[str]:
    buckets: dict[str, list[float]] = defaultdict(lambda: [0, 0, 0, 0.0])
    for r in rows:
        b = buckets[getattr(r, attr)]
        b[0] += 1
        b[1] += r.test_defs
        b[2] += r.loc
        b[3] += r.duration_s
    return [
        f"  {k:26s}: {int(v[0]):4d} files | {int(v[1]):5d} defs | {int(v[2]):7d} LOC | {v[3]:7.1f}s"
        for k, v in sorted(buckets.items(), key=lambda x: -x[1][2])
    ]


def _write_md(path: Path, rows: list[FileAudit]) -> None:
    lines = [
        "# Test Value Audit", "",
        "| Tier | Category | Suite | LOC | Defs | Time (s) | Cov | Unique | SetCover | Path |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---|",
    ]
    for r in sorted(rows, key=lambda x: (x.purge_tier, -x.duration_s, -x.loc)):
        lines.append(
            f"| {r.purge_tier} | {r.category} | {r.suite} | {r.loc} | {r.test_defs} | "
            f"{r.duration_s:.2f} | {r.src_lines_covered} | {r.unique_src_lines} | "
            f"{r.set_cover_rank} | `{r.path}` |"
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _write_outputs(args: argparse.Namespace, rows: list[FileAudit]) -> None:
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps([asdict(r) for r in rows], indent=2), encoding="utf-8")
    if args.md:
        _write_md(args.md, rows)


def _print_summary(rows: list[FileAudit]) -> None:
    print("=== BY CATEGORY ===")
    print("\n".join(_bucket_table(rows, "category")))
    print("\n=== BY PURGE TIER ===")
    print("\n".join(_bucket_table(rows, "purge_tier")))
    tot_d = sum(r.test_defs for r in rows)
    tot_loc = sum(r.loc for r in rows)
    tot_dur = sum(r.duration_s for r in rows)
    print(f"  {'TOTAL':26s}: {len(rows):4d} files | {tot_d:5d} defs | {tot_loc:7d} LOC | {tot_dur:7.1f}s")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Audit crapkit test suite for low-value tests.")
    ap.add_argument("--repo", type=Path, default=Path("."))
    ap.add_argument("--junit", type=Path, nargs="*", default=[])
    ap.add_argument("--cov-json", type=Path, default=None)
    ap.add_argument("--cov-db", type=Path, default=None)
    ap.add_argument("--json", type=Path, default=None)
    ap.add_argument("--md", type=Path, default=None)
    args = ap.parse_args(argv)
    rows = audit_repo(args.repo.resolve(), args.junit, args.cov_json, args.cov_db)
    _print_summary(rows)
    _write_outputs(args, rows)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
