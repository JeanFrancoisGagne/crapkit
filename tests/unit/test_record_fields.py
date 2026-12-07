"""Record-field hook: entry-point discovery, validation, computation and CLI wiring."""
from __future__ import annotations

import importlib.metadata
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from crapkit import packet, record_fields, repotext
from crapkit.cli import main
from crapkit.errors import ConfigError
from crapkit.keys import lookup
from crapkit.score import parse_scored_export
from crapkit.snapshot import InventoryRow
from crapkit.store import SnapshotStore

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_ADAPTER_DIR = ROOT / "tests" / "fixtures" / "record_fields"
PY_BRANCH_FIXTURE = ROOT / "tests" / "fixtures" / "criterion" / "py-branch"
SEED_FIXTURE = ROOT / "tests" / "accuracy" / "kit" / "fixtures" / "seed"


def _git(repo: Path, *args: str, env: dict[str, str] | None = None) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True,
                   env=env)


def _init_git_repo(repo: Path) -> None:
    # Pin commit timestamps so two copies of the same fixture share one commit SHA.
    env = {
        **os.environ,
        "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z",
        "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
    }
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "initial", env=env)


def _copy_py_branch(tmp_path: Path, name: str = "repo") -> Path:
    repo = tmp_path / name
    shutil.copytree(PY_BRANCH_FIXTURE, repo)
    _init_git_repo(repo)
    return repo


def _copy_seed(tmp_path: Path, name: str = "seed") -> Path:
    repo = tmp_path / name
    shutil.copytree(SEED_FIXTURE, repo)
    cov_dir = repo / ".crapkit" / "cov"
    cov_dir.mkdir(parents=True, exist_ok=True)
    for src_name in ("py.json", "py-junit.xml", "ts.json"):
        shutil.copyfile(repo / "recorded" / src_name, cov_dir / src_name)
    _init_git_repo(repo)
    return repo


def _write_dist(base: Path, dist_name: str, module_name: str, body: str,
                entry_points_lines: list[str]) -> Path:
    """Create an importable distribution with dist-info metadata and entry points."""
    dist_info = base / f"{module_name}-0.1.dist-info"
    dist_info.mkdir(parents=True, exist_ok=True)
    (dist_info / "METADATA").write_text(
        f"Metadata-Version: 2.1\nName: {dist_name}\nVersion: 0.1\n", encoding="utf-8")
    (dist_info / "entry_points.txt").write_text(
        "[crapkit.record_fields]\n" + "\n".join(entry_points_lines) + "\n", encoding="utf-8")
    if body is not None:
        (base / f"{module_name}.py").write_text(body, encoding="utf-8")
    return base


def _run_cli(argv: list[str], *, extra_pythonpath: list[Path] = (),
             extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    parts = [str(ROOT / "src"), *(str(p) for p in extra_pythonpath)]
    env["PYTHONPATH"] = os.pathsep.join(parts)
    if extra_env:
        env.update(extra_env)
    return subprocess.run([sys.executable, "-P", "-m", "crapkit", *argv],
                          capture_output=True, text=True, env=env)


@pytest.fixture(autouse=True)
def _reset_registered_cache():
    record_fields.registered.cache_clear()
    yield
    record_fields.registered.cache_clear()


# --- interface tests -----------------------------------------------------------

def test_in_tree_adapter_registers_and_coverage_stores_span_lines(tmp_path, monkeypatch):
    assert record_fields.ENTRY_POINT_GROUP == "crapkit.record_fields"
    monkeypatch.syspath_prepend(str(FIXTURE_ADAPTER_DIR))
    fields = record_fields.registered()
    assert [(f.namespace, f.name, f.kind) for f in fields] == [("crapkit_test", "span_lines", int)]

    # No file under src/ may name the test adapter.
    for path in (ROOT / "src").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "crapkit_test" not in text, f"{path} must not name the test adapter"

    repo = _copy_py_branch(tmp_path)
    export_path = repo / "scored.tsv"
    rc = main(["coverage", "--repo", str(repo), "--reuse-artifacts", "--export", str(export_path)])
    assert rc == 0

    store = SnapshotStore(repo / ".crapkit" / "crap.sqlite")
    run_id = store.list_runs()[-1]["id"]
    rows = store.read_scored(run_id)
    stored_fields = store.read_fields(run_id)
    assert rows and len(stored_fields) == len(rows)
    for row in rows:
        assert stored_fields[lookup(row)] == {"crapkit_test.span_lines": row.end - row.start + 1}

    # Accuracy check 2: stored span_lines matches end - start + 1 recomputed from the export.
    exported = parse_scored_export(export_path.read_text(encoding="utf-8"))
    for row in exported.rows:
        assert stored_fields[lookup(row)]["crapkit_test.span_lines"] == row.end - row.start + 1


def test_inventory_and_verify_store_fields_while_hook_and_override_store_none(tmp_path):
    repo = _copy_seed(tmp_path, "verify_repo")

    inv = _run_cli(["inventory", "--repo", str(repo)], extra_pythonpath=[FIXTURE_ADAPTER_DIR])
    assert inv.returncode == 0, inv.stderr

    cov = _run_cli(["coverage", "--repo", str(repo), "--reuse-artifacts"],
                   extra_pythonpath=[FIXTURE_ADAPTER_DIR])
    assert cov.returncode == 0, cov.stderr

    ver = _run_cli(["verify", "--repo", str(repo), "--reuse-artifacts"],
                   extra_pythonpath=[FIXTURE_ADAPTER_DIR])
    assert ver.returncode == 0, ver.stderr

    # Trigger a hook-precommit override run (ccn > target 6) with the adapter on PYTHONPATH.
    big = repo / "src" / "py" / "big.py"
    big.write_text(
        "def too_complex(a, b, c, d, e, f, g):\n"
        "    if a and b and c and d and e and f and g:\n"
        "        return 1\n"
        "    return 0\n",
        encoding="utf-8",
    )
    _git(repo, "add", "src/py/big.py")
    (repo / "crapkit.toml").write_text(
        (repo / "crapkit.toml").read_text(encoding="utf-8").replace(
            "target = 6",
            'target = 6\nalert_command = "python -c pass"',
            1,
        ),
        encoding="utf-8",
    )
    hook = _run_cli(["hook-precommit", "--repo", str(repo)],
                    extra_pythonpath=[FIXTURE_ADAPTER_DIR],
                    extra_env={"CRAPKIT_OVERRIDE_REASON": "emergency fix"})
    assert hook.returncode == 0, hook.stderr

    # Read back in a process WITHOUT the adapter on sys.path.
    store = SnapshotStore(repo / ".crapkit" / "crap.sqlite")
    by_kind = {r["kind"]: r["id"] for r in store.list_runs()}
    assert {"inventory", "coverage", "verify", "hook"} <= by_kind.keys()
    for kind in ("inventory", "coverage", "verify"):
        rid = by_kind[kind]
        rows = store.read_rows(rid)
        fields = store.read_fields(rid)
        assert len(fields) == len(rows) and rows
        for row in rows:
            assert fields[lookup(row)] == {"crapkit_test.span_lines": row.end - row.start + 1}
    assert store.read_fields(by_kind["hook"]) == {}


def test_read_fields_works_when_adapter_is_not_importable(tmp_path):
    repo = _copy_py_branch(tmp_path)
    cov = _run_cli(["coverage", "--repo", str(repo), "--reuse-artifacts"],
                   extra_pythonpath=[FIXTURE_ADAPTER_DIR])
    assert cov.returncode == 0, cov.stderr

    db = repo / ".crapkit" / "crap.sqlite"
    reader = (
        "import importlib.util, json, sys; "
        "assert importlib.util.find_spec('crapkit_test_fields') is None; "
        "from crapkit.store import SnapshotStore; "
        "s = SnapshotStore(sys.argv[1]); "
        "rid = s.list_runs()[-1]['id']; "
        "print(json.dumps(len(s.read_fields(rid))))"
    )
    proc = subprocess.run([sys.executable, "-P", "-c", reader, str(db)],
                          capture_output=True, text=True, check=True,
                          env={**os.environ, "PYTHONPATH": str(ROOT / "src")})
    assert int(proc.stdout.strip()) > 0


# --- name rules table ----------------------------------------------------------

@pytest.mark.parametrize(
    ("namespace", "name", "valid", "rule_hint"),
    [
        ("my_ext", "score_2", True, ""),
        ("MyExt", "score", False, "[a-z][a-z0-9_]*"),
        ("my_ext", "Score", False, "[a-z][a-z0-9_]*"),
        ("1ext", "score", False, "[a-z][a-z0-9_]*"),
        ("my_ext", "2score", False, "[a-z][a-z0-9_]*"),
        ("a.b", "score", False, "[a-z][a-z0-9_]*"),
        ("my_ext", "a.b", False, "[a-z][a-z0-9_]*"),
        ("my-ext", "score", False, "[a-z][a-z0-9_]*"),
        ("my_ext", "a-b", False, "[a-z][a-z0-9_]*"),
        ("", "score", False, "[a-z][a-z0-9_]*"),
        ("my_ext", "", False, "[a-z][a-z0-9_]*"),
        ("crapkit", "score", False, "reserved"),
    ],
)
def test_name_rules_table(tmp_path, monkeypatch, capsys, namespace, name, valid, rule_hint):
    pkg_dir = tmp_path / "ext"
    _write_dist(
        pkg_dir,
        dist_name="sample-ext",
        module_name="sample_ext_mod",
        body=(
            "from crapkit.record_fields import RecordField\n"
            f"field = RecordField({namespace!r}, {name!r}, int, lambda r, s: 1)\n"
        ),
        entry_points_lines=["ep_item = sample_ext_mod:field"],
    )
    monkeypatch.syspath_prepend(str(pkg_dir))
    sys.modules.pop("sample_ext_mod", None)
    try:
        fields = record_fields.registered()
    finally:
        sys.modules.pop("sample_ext_mod", None)
    err = capsys.readouterr().err
    if valid:
        assert [(f.namespace, f.name) for f in fields] == [(namespace, name)]
        assert err == ""
    else:
        assert fields == ()
        lines = err.strip().splitlines()
        assert len(lines) == 1
        assert "ep_item" in lines[0]
        assert "sample-ext" in lines[0]
        assert rule_hint in lines[0]
        assert "rename" in lines[0].lower()


# --- duplicate refusal before any lane starts ---------------------------------

def test_duplicate_field_name_refuses_exit_3_before_any_lane_starts(tmp_path):
    ext_dir = tmp_path / "exts"
    body = (
        "from crapkit.record_fields import RecordField\n"
        "f = RecordField('acme', 'dup', int, lambda r, s: 1)\n"
    )
    _write_dist(ext_dir, "dist-alpha", "mod_alpha", body, ["ep_a = mod_alpha:f"])
    _write_dist(ext_dir, "dist-beta", "mod_beta", body, ["ep_b = mod_beta:f"])

    repo = _copy_py_branch(tmp_path)
    marker = repo / "lane_ran.txt"
    toml = repo / "crapkit.toml"
    text = toml.read_text(encoding="utf-8").replace(
        'command = "pytest"',
        f'command = "python -c \\"open(\'{marker.name}\', \'w\').write(\'ran\')\\""',
    ).replace(
        '[[scope]]\nname = "unlaned"\npaths = ["src/unlaned"]\nlanguages = ["python"]\n',
        "",
    )
    toml.write_text(text, encoding="utf-8")

    for cmd in (["coverage", "--repo", str(repo)],
                ["inventory", "--repo", str(repo)],
                ["verify", "--repo", str(repo)]):
        proc = _run_cli(cmd, extra_pythonpath=[ext_dir])
        assert proc.returncode == 3, (cmd, proc.stderr)
        assert "Traceback" not in proc.stderr
        assert "acme.dup" in proc.stderr
        assert "dist-alpha" in proc.stderr and "dist-beta" in proc.stderr
        assert "rename" in proc.stderr.lower() and "uninstall" in proc.stderr.lower()
        assert not marker.exists(), "lane must not start on duplicate record field"


# --- broken entry points & compute errors --------------------------------------

def test_import_error_and_non_record_field_skip_with_one_stderr_line(tmp_path):
    ext_dir = tmp_path / "exts"
    _write_dist(ext_dir, "broken-import-dist", "broken_mod",
                "raise RuntimeError('boom')\n", ["bad_ep = broken_mod:field"])
    _write_dist(ext_dir, "wrong-type-dist", "wrong_mod",
                "not_a_field = 12345\n", ["wrong_ep = wrong_mod:not_a_field"])

    repo = _copy_py_branch(tmp_path)
    proc = _run_cli(["coverage", "--repo", str(repo), "--reuse-artifacts"],
                    extra_pythonpath=[ext_dir])
    assert proc.returncode == 0, proc.stderr
    err_lines = [line for line in proc.stderr.splitlines() if "record_fields" in line]
    assert len(err_lines) == 2
    assert any("bad_ep" in line and "broken-import-dist" in line for line in err_lines)
    assert any("wrong_ep" in line and "wrong-type-dist" in line for line in err_lines)

    store = SnapshotStore(repo / ".crapkit" / "crap.sqlite")
    assert store.read_fields(store.list_runs()[-1]["id"]) == {}


def test_compute_raise_and_wrong_kind_store_null_with_one_line_per_field_per_run(tmp_path):
    ext_dir = tmp_path / "exts"
    _write_dist(
        ext_dir,
        "faulty-dist",
        "faulty_mod",
        (
            "from crapkit.record_fields import RecordField\n"
            "def boom(row, source):\n"
            "    raise ValueError('bad compute')\n"
            "f_boom = RecordField('faulty', 'boom', int, boom)\n"
            "f_bool_as_int = RecordField('faulty', 'bool_as_int', int, lambda r, s: True)\n"
            "f_bool_as_float = RecordField('faulty', 'bool_as_float', float, lambda r, s: False)\n"
            "f_int_as_float = RecordField('faulty', 'int_as_float', float, lambda r, s: 7)\n"
            "f_none_ok = RecordField('faulty', 'none_ok', str, lambda r, s: None)\n"
        ),
        [
            "ep1 = faulty_mod:f_boom",
            "ep2 = faulty_mod:f_bool_as_int",
            "ep3 = faulty_mod:f_bool_as_float",
            "ep4 = faulty_mod:f_int_as_float",
            "ep5 = faulty_mod:f_none_ok",
        ],
    )

    repo = _copy_py_branch(tmp_path)
    proc = _run_cli(["coverage", "--repo", str(repo), "--reuse-artifacts"],
                    extra_pythonpath=[ext_dir])
    assert proc.returncode == 0, proc.stderr

    # Exactly one stderr line per failing field (3 failing fields, 0 for int_as_float and none_ok).
    field_warnings = [line for line in proc.stderr.splitlines() if "faulty." in line]
    assert len(field_warnings) == 3, field_warnings
    for fname in ("faulty.boom", "faulty.bool_as_int", "faulty.bool_as_float"):
        matching = [line for line in field_warnings if fname in line]
        assert len(matching) == 1
        assert "src/" in matching[0], "warning must name the first function it failed on"

    store = SnapshotStore(repo / ".crapkit" / "crap.sqlite")
    rid = store.list_runs()[-1]["id"]
    rows = store.read_scored(rid)
    stored = store.read_fields(rid)
    assert len(rows) > 1
    for row in rows:
        vals = stored[lookup(row)]
        assert vals["faulty.boom"] is None
        assert vals["faulty.bool_as_int"] is None
        assert vals["faulty.bool_as_float"] is None
        assert vals["faulty.none_ok"] is None
        assert vals["faulty.int_as_float"] == 7.0
        assert type(vals["faulty.int_as_float"]) is float


def test_non_finite_floats_rejected_to_null_with_valid_rfc8259_json(tmp_path):
    ext_dir = tmp_path / "exts"
    _write_dist(
        ext_dir,
        "nonfinite-dist",
        "nonfinite_mod",
        (
            "from crapkit.record_fields import RecordField\n"
            "f_nan = RecordField('nf', 'nan_val', float, lambda r, s: float('nan'))\n"
            "f_inf = RecordField('nf', 'inf_val', float, lambda r, s: float('inf'))\n"
            "f_ninf = RecordField('nf', 'ninf_val', float, lambda r, s: float('-inf'))\n"
            "f_ok = RecordField('nf', 'ok_val', float, lambda r, s: 1.5)\n"
        ),
        [
            "ep1 = nonfinite_mod:f_nan",
            "ep2 = nonfinite_mod:f_inf",
            "ep3 = nonfinite_mod:f_ninf",
            "ep4 = nonfinite_mod:f_ok",
        ],
    )

    repo = _copy_py_branch(tmp_path)
    proc = _run_cli(["coverage", "--repo", str(repo), "--reuse-artifacts"],
                    extra_pythonpath=[ext_dir])
    assert proc.returncode == 0, proc.stderr

    # One stderr warning per failing field per run, none for finite float.
    warnings = [line for line in proc.stderr.splitlines() if "nf." in line]
    assert len(warnings) == 3, warnings
    for fname in ("nf.nan_val", "nf.inf_val", "nf.ninf_val"):
        assert len([line for line in warnings if fname in line]) == 1

    store = SnapshotStore(repo / ".crapkit" / "crap.sqlite")
    rid = store.list_runs()[-1]["id"]
    rows = store.read_scored(rid)
    stored = store.read_fields(rid)
    assert len(rows) > 1
    for row in rows:
        vals = stored[lookup(row)]
        assert vals == {
            "nf.nan_val": None,
            "nf.inf_val": None,
            "nf.ninf_val": None,
            "nf.ok_val": 1.5,
        }

    # Strict RFC 8259 JSON check on brief --json (rejects NaN/Infinity tokens).
    target = rows[0]
    brief = _run_cli(["brief", target.path, target.long_name, "--json", "--repo", str(repo)])
    assert brief.returncode == 0, brief.stderr

    def _reject_constant(token: str) -> None:
        raise ValueError(f"non-RFC-8259 JSON constant: {token}")

    payload = json.loads(brief.stdout, parse_constant=_reject_constant)
    assert payload["fields"] == {
        "nf.nan_val": None,
        "nf.inf_val": None,
        "nf.ninf_val": None,
        "nf.ok_val": 1.5,
    }


# --- source reading & zero-cost when no field registered ----------------------

def test_source_read_once_per_file_and_cut_by_function_source(tmp_path, monkeypatch):
    repo = _copy_py_branch(tmp_path)
    seen_sources: dict[str, str | None] = {}

    def _first_line(row, src: str | None) -> str:
        seen_sources[row.long_name] = src
        return (src or "").splitlines()[0]

    field = record_fields.RecordField("probe", "first_line", str, _first_line)
    monkeypatch.setattr(record_fields, "registered", lambda: (field,))

    calls = 0
    real_source_text = repotext.source_text

    def counting_source_text(raw: bytes) -> str:
        nonlocal calls
        calls += 1
        return real_source_text(raw)

    monkeypatch.setattr(repotext, "source_text", counting_source_text)

    rows = [
        InventoryRow("py", "src/py/branch.py", "decide( x )", 1, 4, 2, 2, 2, 4, 1, 1),
        InventoryRow("py", "src/py/branch.py", "linear( x )", 7, 9, 1, 1, 1, 3, 1, 0),
        InventoryRow("py", "src/py/branch.py", "inline_fn( x )", 12, 12, 1, 1, 1, 1, 1, 0),
    ]
    computed = record_fields.compute_for_run(repo, rows)
    assert calls == 1, "one file with three functions must be read through repotext.source_text once"
    file_text = real_source_text((repo / "src/py/branch.py").read_bytes())
    for row in rows:
        expected_src = packet.function_source(file_text, row.start, row.end)
        assert seen_sources[row.long_name] == expected_src
        assert computed[lookup(row)]["probe.first_line"] == expected_src.splitlines()[0]


def test_no_field_registered_does_one_lookup_zero_source_reads_and_no_rows(tmp_path, monkeypatch):
    ep_calls = 0
    real_ep = importlib.metadata.entry_points

    def counting_ep(**kwargs):
        nonlocal ep_calls
        ep_calls += 1
        return real_ep(**kwargs)

    src_calls = 0
    real_source_text = repotext.source_text

    def counting_source_text(raw: bytes) -> str:
        nonlocal src_calls
        src_calls += 1
        return real_source_text(raw)

    monkeypatch.setattr(importlib.metadata, "entry_points", counting_ep)
    monkeypatch.setattr(repotext, "source_text", counting_source_text)

    repo = _copy_py_branch(tmp_path)
    assert main(["coverage", "--repo", str(repo), "--reuse-artifacts"]) == 0
    assert ep_calls == 1, "entry_points must be queried once per process"
    assert src_calls == 0, "no source file may be read when no field is registered"

    store = SnapshotStore(repo / ".crapkit" / "crap.sqlite")
    assert store.read_fields(store.list_runs()[-1]["id"]) == {}


def test_invalid_kind_noncallable_compute_missing_dist_and_missing_file(tmp_path, monkeypatch, capsys):
    class _StubEP:
        def __init__(self, name, obj):
            self.name = name
            self.value = f"stub:{name}"
            self.dist = None
            self._obj = obj

        def load(self):
            return self._obj

    bad_kind = record_fields.RecordField("ext", "bad_kind", list, lambda r, s: 1)
    bad_fn = record_fields.RecordField("ext", "bad_fn", int, "not-callable")
    ok_field = record_fields.RecordField("ext", "has_src", bool, lambda r, s: s is not None)
    monkeypatch.setattr(
        importlib.metadata, "entry_points",
        lambda **_: [_StubEP("ep_kind", bad_kind), _StubEP("ep_fn", bad_fn), _StubEP("ep_ok", ok_field)],
    )
    fields = record_fields.registered()
    assert [f.full_name for f in fields] == ["ext.has_src"]
    assert record_fields.field_kinds() == {"ext.has_src": "bool"}
    err = capsys.readouterr().err
    assert "ep_kind" in err and "ep_fn" in err and "unknown distribution" in err

    missing_row = InventoryRow("py", "src/missing.py", "gone( )", 1, 2, 1, 1, 1, 2, 0, 0)
    computed = record_fields.compute_for_run(tmp_path, [missing_row])
    assert computed[lookup(missing_row)] == {"ext.has_src": False}
    assert record_fields.compute_for_run(tmp_path, []) == {}


# --- Accuracy #3: differential over the seed corpus ----------------------------

def _strip_tail_column(tsv_text: str, core_cols: int, tail_name: str) -> bytes:
    """Drop the expected single tail column and return the core TSV bytes."""
    lines = tsv_text.splitlines()
    header = lines[0].split("\t")
    assert len(header) == core_cols + 1 and header[core_cols] == tail_name
    core_lines = ["\t".join(header[:core_cols])]
    for line in lines[1:]:
        cols = line.split("\t")
        assert len(cols) == core_cols + 1
        assert int(cols[core_cols]) == int(cols[4]) - int(cols[3]) + 1
        core_lines.append("\t".join(cols[:core_cols]))
    return ("\n".join(core_lines) + "\n").encode("utf-8")


def _strip_record_fields(payload: dict) -> dict:
    """Verify every item/row carries `fields` and return a copy with `fields` removed."""
    cleaned = json.loads(json.dumps(payload))
    if "item" in cleaned and isinstance(cleaned["item"], dict):
        row = cleaned["item"]
        assert row.pop("fields") == {"crapkit_test.span_lines": row["end"] - row["start"] + 1}
    for key in ("items", "active", "dormant_top"):
        for row in cleaned.get(key, ()):
            assert row.pop("fields") == {"crapkit_test.span_lines": row["end"] - row["start"] + 1}
    return cleaned


def test_differential_seed_corpus_byte_identical_with_and_without_adapter(tmp_path):
    repo_plain = _copy_seed(tmp_path, "seed_plain")
    repo_ext = _copy_seed(tmp_path, "seed_ext")

    exp_plain = repo_plain / "export.tsv"
    exp_ext = repo_ext / "export.tsv"
    inv_exp_plain = repo_plain / "inv.tsv"
    inv_exp_ext = repo_ext / "inv.tsv"

    p_inv = _run_cli(["inventory", "--repo", str(repo_plain), "--export", str(inv_exp_plain), "--json"])
    e_inv = _run_cli(["inventory", "--repo", str(repo_ext), "--export", str(inv_exp_ext), "--json"],
                     extra_pythonpath=[FIXTURE_ADAPTER_DIR])
    assert p_inv.returncode == 0 and e_inv.returncode == 0
    assert inv_exp_plain.read_bytes() == _strip_tail_column(
        inv_exp_ext.read_text(encoding="utf-8"), 13, "crapkit_test.span_lines"
    )

    p_cov = _run_cli(["coverage", "--repo", str(repo_plain), "--reuse-artifacts",
                      "--export", str(exp_plain), "--json"])
    e_cov = _run_cli(["coverage", "--repo", str(repo_ext), "--reuse-artifacts",
                      "--export", str(exp_ext), "--json"],
                     extra_pythonpath=[FIXTURE_ADAPTER_DIR])
    assert p_cov.returncode == 0 and e_cov.returncode == 0
    assert exp_plain.read_bytes() == _strip_tail_column(
        exp_ext.read_text(encoding="utf-8"), 18, "crapkit_test.span_lines"
    )

    # Compare coverage --json payloads (excluding repo-specific db path).
    pj = json.loads(p_cov.stdout)
    ej = json.loads(e_cov.stdout)
    pj.pop("db", None)
    ej.pop("db", None)
    assert pj == ej

    # Core rows in the store are identical; only the extended repo holds row_fields.
    sp = SnapshotStore(repo_plain / ".crapkit" / "crap.sqlite")
    se = SnapshotStore(repo_ext / ".crapkit" / "crap.sqlite")
    rid_p = sp.list_runs()[-1]["id"]
    rid_e = se.list_runs()[-1]["id"]
    assert sp.read_scored(rid_p) == se.read_scored(rid_e)
    assert sp.read_fields(rid_p) == {}
    assert len(se.read_fields(rid_e)) == len(se.read_scored(rid_e))

    # Agent JSON payloads: core keys stay byte-identical while the adapter adds row `fields`.
    for cmd in (["worklist", "--json"], ["next-item"]):
        p_out = _run_cli([*cmd, "--repo", str(repo_plain)])
        e_out = _run_cli([*cmd, "--repo", str(repo_ext)], extra_pythonpath=[FIXTURE_ADAPTER_DIR])
        assert p_out.returncode == e_out.returncode
        p_json = json.loads(p_out.stdout)
        e_json = json.loads(e_out.stdout)
        assert "fields" not in p_out.stdout
        assert json.dumps(p_json, sort_keys=True).encode("utf-8") == json.dumps(
            _strip_record_fields(e_json), sort_keys=True
        ).encode("utf-8")
