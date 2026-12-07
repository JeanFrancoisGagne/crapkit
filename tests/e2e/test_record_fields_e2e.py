"""End-to-end record fields in TSV exports, portable baselines and agent JSON."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import textwrap

import pytest

from conftest import cli_runner, git_commit_all, git_init_repo
from crapkit.keys import lookup
from crapkit.score import EXPORT_COLUMNS, parse_scored_export
from crapkit.snapshot import INVENTORY_COLUMNS
from crapkit.store import SnapshotStore
from crapkit.verify import parse_baseline_tsv

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_REPO = ROOT / "tests" / "fixtures" / "criterion" / "py-branch"
ADAPTER_DIR = ROOT / "tests" / "fixtures" / "record_fields"

run_cli = cli_runner(encoding="utf-8", spawn=True)


def _pypath(*dirs: Path) -> dict[str, str | None]:
    existing = os.environ.get("PYTHONPATH")
    parts = [*(str(d) for d in dirs), *([existing] if existing else [])]
    return {"PYTHONPATH": os.pathsep.join(parts) if parts else None}


def _seed_repo(tmp_path: Path, name: str = "repo") -> Path:
    dest = tmp_path / name
    shutil.copytree(FIXTURE_REPO, dest)
    toml = dest / "crapkit.toml"
    text = toml.read_text(encoding="utf-8")
    text = text.replace("target = 6", "target = 1\nworklist_floor = 1")
    text = text.replace(
        'name = "unlaned"\npaths = ["src/unlaned"]\nlanguages = ["python"]',
        'name = "unlaned"\npaths = ["src/unlaned"]\nlanguages = ["python"]\ncoverage_optional = true',
    )
    toml.write_text(text, encoding="utf-8", newline="\n")
    git_init_repo(dest)
    git_commit_all(dest, "seed")
    return dest


def _json_cli(repo: Path, *args: str, env_extra: dict | None = None) -> dict:
    res = run_cli(repo, *args, env_extra=env_extra)
    assert res.returncode == 0, (args, res.returncode, res.stderr, res.stdout)
    return json.loads(res.stdout)


def _mcp(repo: Path, *calls: tuple[str, dict], env_extra: dict | None = None) -> list[dict]:
    frames = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2025-06-18", "capabilities": {}}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        *[{"jsonrpc": "2.0", "id": n, "method": "tools/call",
           "params": {"name": name, "arguments": arguments}}
          for n, (name, arguments) in enumerate(calls, 3)],
    ]
    res = run_cli(repo, "mcp", "--repo", str(repo),
                  stdin="".join(json.dumps(f) + "\n" for f in frames),
                  env_extra=env_extra)
    assert res.returncode == 0, res.stderr
    replies = {m["id"]: m["result"] for m in map(json.loads, res.stdout.strip().splitlines())}
    assert len(replies[2]["tools"]) == 12
    return [replies[n]["structuredContent"] for n in range(3, 3 + len(calls))]


def _make_custom_adapter(dest: Path, dist: str, module: str, code: str,
                         entry_points: list[tuple[str, str]]) -> Path:
    pkg = dest / module
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / "__init__.py").write_text(textwrap.dedent(code), encoding="utf-8", newline="\n")
    dist_info = dest / f"{dist}-0.1.dist-info"
    dist_info.mkdir(parents=True, exist_ok=True)
    (dist_info / "METADATA").write_text(
        f"Metadata-Version: 2.1\nName: {dist.replace('_', '-')}\nVersion: 0.1\n",
        encoding="utf-8",
        newline="\n",
    )
    ep_lines = ["[crapkit.record_fields]", *(f"{k} = {v}" for k, v in entry_points)]
    (dist_info / "entry_points.txt").write_text("\n".join(ep_lines) + "\n", encoding="utf-8", newline="\n")
    return dest


def test_adapter_fields_reach_exports_baselines_json_and_mcp(tmp_path: Path):
    repo = _seed_repo(tmp_path)
    env = _pypath(ADAPTER_DIR)

    cov = run_cli(repo, "coverage", "--reuse-artifacts", "--export", "scored.tsv", env_extra=env)
    assert cov.returncode == 0, cov.stderr
    inv = run_cli(repo, "inventory", "--export", "inv.tsv", env_extra=env)
    assert inv.returncode == 0, inv.stderr

    store = SnapshotStore(repo / ".crapkit" / "crap.sqlite")
    runs = store.list_runs()
    cov_run = next(r for r in runs if r["kind"] == "coverage")
    inv_run = next(r for r in runs if r["kind"] == "inventory")
    stored_cov = store.read_fields(cov_run["id"])
    stored_inv = store.read_fields(inv_run["id"])

    # 1. Coverage export carries crapkit_test.span_lines after criterion, matching store
    scored_text = (repo / "scored.tsv").read_text(encoding="utf-8")
    scored_header = scored_text.splitlines()[0].split("\t")
    assert scored_header == [*EXPORT_COLUMNS, "crapkit_test.span_lines"]
    parsed_scored = parse_scored_export(scored_text)
    assert len(parsed_scored.rows) > 0
    for row in parsed_scored.rows:
        want = row.end - row.start + 1
        assert parsed_scored.fields[lookup(row)] == {"crapkit_test.span_lines": str(want)}
        assert stored_cov[lookup(row)] == {"crapkit_test.span_lines": want}

    # 2. Inventory export carries crapkit_test.span_lines after occurrence, matching store
    inv_lines = (repo / "inv.tsv").read_text(encoding="utf-8").splitlines()
    assert inv_lines[0].split("\t") == [*INVENTORY_COLUMNS, "crapkit_test.span_lines"]
    for line in inv_lines[1:]:
        cols = line.split("\t")
        key = (cols[1], cols[2], int(cols[3]), int(cols[12]))
        want = int(cols[4]) - int(cols[3]) + 1
        assert cols[13] == str(want)
        assert stored_inv[key] == {"crapkit_test.span_lines": want}

    # 3. next-item (single & top>1), brief (single & --batch), worklist, and MCP
    nxt = _json_cli(repo, "next-item", env_extra=env)
    item = nxt["item"]
    assert item["fields"] == {"crapkit_test.span_lines": item["end"] - item["start"] + 1}

    nxt_many = _json_cli(repo, "next-item", "--top", "2", env_extra=env)
    assert len(nxt_many["items"]) == 2
    for it in nxt_many["items"]:
        assert it["fields"] == {"crapkit_test.span_lines": it["end"] - it["start"] + 1}

    brf = _json_cli(repo, "brief", "src/py/branch.py", "decide", "--json", env_extra=env)
    assert brf["fields"] == {"crapkit_test.span_lines": brf["scored"]["end"] - brf["scored"]["start"] + 1}

    batch = _json_cli(repo, "brief", "--batch", "2", "--json", env_extra=env)
    assert len(batch["packets"]) == 2
    for pkt in batch["packets"]:
        assert pkt["fields"] == {"crapkit_test.span_lines": pkt["scored"]["end"] - pkt["scored"]["start"] + 1}

    wl = _json_cli(repo, "worklist", "--json", env_extra=env)
    assert wl["active"]
    for row in wl["active"]:
        key = (row["path"], row["function"], row["start"], row["occurrence"])
        want = row["end"] - row["start"] + 1
        assert row["fields"] == {"crapkit_test.span_lines": want}
        assert parsed_scored.fields[key] == {"crapkit_test.span_lines": str(want)}

    mcp_next, mcp_brief, mcp_wl = _mcp(
        repo,
        ("get_next_item", {}),
        ("get_function_brief", {"path": "src/py/branch.py", "name": "decide"}),
        ("list_worklist", {}),
        env_extra=env,
    )
    assert mcp_next["item"]["fields"] == item["fields"]
    assert mcp_brief["fields"] == brf["fields"]
    assert [r["fields"] for r in mcp_wl["active"]] == [r["fields"] for r in wl["active"]]

    # 4. rescore and explain carry no fields
    rescore = _json_cli(repo, "rescore", "src/py/branch.py", "--json", env_extra=env)
    assert all("fields" not in fn for fn in rescore["functions"])
    explain = _json_cli(repo, "explain", "src/py/branch.py", "decide", "--json", env_extra=env)
    assert all("fields" not in fn for fn in explain["functions"])
    assert all("fields" not in h for fn in explain["functions"] for h in fn["history"])

    # 5. verify --emit-baseline OUT then verify --baseline-tsv OUT --emit-baseline OUT2 byte-identical
    v1 = run_cli(repo, "verify", "--reuse-artifacts", "--emit-baseline", "out1.tsv", env_extra=env)
    assert v1.returncode == 0, v1.stderr
    v2 = run_cli(repo, "verify", "--reuse-artifacts", "--baseline-tsv", "out1.tsv",
                 "--emit-baseline", "out2.tsv", env_extra=env)
    assert v2.returncode == 0, v2.stderr
    assert (repo / "out2.tsv").read_bytes() == (repo / "out1.tsv").read_bytes()
    pb = parse_baseline_tsv((repo / "out1.tsv").read_text(encoding="utf-8"))
    assert pb.fields == parsed_scored.fields


def test_without_adapter_exports_and_payloads_have_no_fields_and_core_18_cols_match(tmp_path: Path):
    plain = _seed_repo(tmp_path, "plain")
    ext = _seed_repo(tmp_path, "ext")
    no_env = _pypath()
    ext_env = _pypath(ADAPTER_DIR)

    assert run_cli(plain, "coverage", "--reuse-artifacts", "--export", "scored.tsv", env_extra=no_env).returncode == 0
    assert run_cli(plain, "inventory", "--export", "inv.tsv", env_extra=no_env).returncode == 0
    assert run_cli(plain, "verify", "--reuse-artifacts", "--emit-baseline", "base.tsv", env_extra=no_env).returncode == 0

    assert run_cli(ext, "coverage", "--reuse-artifacts", "--export", "scored.tsv", env_extra=ext_env).returncode == 0
    assert run_cli(ext, "inventory", "--export", "inv.tsv", env_extra=ext_env).returncode == 0

    # Plain exports have no tail columns
    plain_scored = (plain / "scored.tsv").read_text(encoding="utf-8").splitlines()
    ext_scored = (ext / "scored.tsv").read_text(encoding="utf-8").splitlines()
    assert plain_scored[0].split("\t") == list(EXPORT_COLUMNS)
    assert (plain / "inv.tsv").read_text(encoding="utf-8").splitlines()[0].split("\t") == list(INVENTORY_COLUMNS)
    assert parse_baseline_tsv((plain / "base.tsv").read_text(encoding="utf-8")).fields == {}

    # Accuracy check 3: first 18 export columns are byte-identical with and without adapter
    assert len(plain_scored) == len(ext_scored)
    for p_line, e_line in zip(plain_scored, ext_scored):
        assert "\t".join(e_line.split("\t")[:18]) == p_line

    # Plain JSON payloads carry no `fields` key
    assert "fields" not in _json_cli(plain, "next-item", env_extra=no_env)["item"]
    assert "fields" not in _json_cli(plain, "brief", "src/py/branch.py", "decide", "--json", env_extra=no_env)
    batch = _json_cli(plain, "brief", "--batch", "2", "--json", env_extra=no_env)
    assert all("fields" not in p for p in batch["packets"])
    wl = _json_cli(plain, "worklist", "--json", env_extra=no_env)
    assert all("fields" not in r for r in wl["active"])


def test_reads_never_require_or_compute_adapter(tmp_path: Path):
    # Stored WITH adapter, read WITHOUT adapter -> still shows stored fields
    with_repo = _seed_repo(tmp_path, "stored_with")
    assert run_cli(with_repo, "coverage", "--reuse-artifacts", env_extra=_pypath(ADAPTER_DIR)).returncode == 0
    no_env = _pypath()
    nxt = _json_cli(with_repo, "next-item", env_extra=no_env)
    assert nxt["item"]["fields"] == {"crapkit_test.span_lines": nxt["item"]["end"] - nxt["item"]["start"] + 1}
    brf = _json_cli(with_repo, "brief", "src/py/branch.py", "decide", "--json", env_extra=no_env)
    assert brf["fields"] == {"crapkit_test.span_lines": brf["scored"]["end"] - brf["scored"]["start"] + 1}
    wl = _json_cli(with_repo, "worklist", "--json", env_extra=no_env)
    assert all("crapkit_test.span_lines" in r["fields"] for r in wl["active"])
    assert run_cli(with_repo, "verify", "--reuse-artifacts", "--emit-baseline", "b.tsv", env_extra=no_env).returncode == 0
    assert parse_baseline_tsv((with_repo / "b.tsv").read_text(encoding="utf-8")).fields

    # Stored WITHOUT adapter, read WITH adapter -> shows no fields (reads never compute)
    without_repo = _seed_repo(tmp_path, "stored_without")
    assert run_cli(without_repo, "coverage", "--reuse-artifacts", env_extra=no_env).returncode == 0
    ext_env = _pypath(ADAPTER_DIR)
    assert "fields" not in _json_cli(without_repo, "next-item", env_extra=ext_env)["item"]
    assert "fields" not in _json_cli(without_repo, "brief", "src/py/branch.py", "decide", "--json", env_extra=ext_env)
    assert all("fields" not in r for r in _json_cli(without_repo, "worklist", "--json", env_extra=ext_env)["active"])


def test_two_fields_sorted_null_and_encoded_strings_round_trip(tmp_path: Path):
    adapter = _make_custom_adapter(
        tmp_path / "ext_pkg",
        "crapkit_multi_fields",
        "crapkit_multi_fields",
        """
        from crapkit.record_fields import RecordField

        def _z_note(row, _source):
            if row.long_name.startswith("decide"):
                return "tab\\there\\nline2"
            return None

        def _a_flag(row, _source):
            return row.ccn > 1

        z_note = RecordField("acme", "z_note", str, _z_note)
        a_flag = RecordField("acme", "a_flag", bool, _a_flag)
        """,
        [
            ("z_note", "crapkit_multi_fields:z_note"),
            ("a_flag", "crapkit_multi_fields:a_flag"),
        ],
    )
    repo = _seed_repo(tmp_path, "multi")
    env = _pypath(adapter)

    assert run_cli(repo, "coverage", "--reuse-artifacts", "--export", "scored.tsv", env_extra=env).returncode == 0
    scored_text = (repo / "scored.tsv").read_text(encoding="utf-8")
    lines = scored_text.splitlines()
    # Two fields sorted by name: acme.a_flag before acme.z_note
    assert lines[0].split("\t") == [*EXPORT_COLUMNS, "acme.a_flag", "acme.z_note"]
    assert any(line.startswith("@crapkit-record-v1\t") for line in lines[1:])

    parsed = parse_scored_export(scored_text)
    by_fn = {r.long_name.split("(")[0].strip(): parsed.fields[lookup(r)] for r in parsed.rows}
    assert by_fn["decide"] == {"acme.a_flag": "true", "acme.z_note": "tab\there\nline2"}
    assert by_fn["linear"] == {"acme.a_flag": "false", "acme.z_note": ""}

    brf_decide = _json_cli(repo, "brief", "src/py/branch.py", "decide", "--json", env_extra=env)
    assert list(brf_decide["fields"]) == ["acme.a_flag", "acme.z_note"]
    assert brf_decide["fields"] == {"acme.a_flag": True, "acme.z_note": "tab\there\nline2"}

    brf_linear = _json_cli(repo, "brief", "src/py/branch.py", "linear", "--json", env_extra=env)
    assert brf_linear["fields"] == {"acme.a_flag": False, "acme.z_note": None}

    # verify baseline round-trip preserves encoded strings and empty null cells byte-for-byte
    assert run_cli(repo, "verify", "--reuse-artifacts", "--emit-baseline", "out1.tsv", env_extra=env).returncode == 0
    assert run_cli(repo, "verify", "--reuse-artifacts", "--baseline-tsv", "out1.tsv",
                   "--emit-baseline", "out2.tsv", env_extra=env).returncode == 0
    assert (repo / "out2.tsv").read_bytes() == (repo / "out1.tsv").read_bytes()


def test_seventeen_column_baseline_reemits_empty_criterion_and_no_tail(tmp_path: Path):
    repo = _seed_repo(tmp_path, "legacy17")
    no_env = _pypath()
    assert run_cli(repo, "coverage", "--reuse-artifacts", env_extra=no_env).returncode == 0
    assert run_cli(repo, "verify", "--reuse-artifacts", "--emit-baseline", "b18.tsv", env_extra=no_env).returncode == 0

    # Convert b18.tsv to an 0.8.x 17-column portable baseline (drop column 18)
    b18_lines = (repo / "b18.tsv").read_text(encoding="utf-8").splitlines()
    b17_lines = [b18_lines[0], *("\t".join(line.split("\t")[:17]) for line in b18_lines[1:])]
    (repo / "b17.tsv").write_text("\n".join(b17_lines) + "\n", encoding="utf-8", newline="\n")

    res = run_cli(repo, "verify", "--reuse-artifacts", "--baseline-tsv", "b17.tsv",
                  "--emit-baseline", "reemit.tsv", env_extra=no_env)
    assert res.returncode == 0, res.stderr

    reemit_lines = (repo / "reemit.tsv").read_text(encoding="utf-8").splitlines()
    assert reemit_lines[1].split("\t") == list(EXPORT_COLUMNS)
    for line in reemit_lines[2:]:
        cols = line.split("\t")
        assert len(cols) == 18
        assert cols[17] == ""
