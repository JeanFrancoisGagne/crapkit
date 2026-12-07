"""End-to-end admission tests for ESM/CommonJS TypeScript (.mts and .cts).

Covers the 0.9.0 upgrade path for a repo with a ccn-9 function in web/b.mts:
- coverage scores web/b.mts (and joins istanbul coverage for measured files),
- verify warns about the unmarked over-ceiling function in web/b.mts,
- ratchet seed signs it without --reason because it was held at the baseline commit,
- verify --json lists the added mark with held_at_baseline=true and reason=null,
  and ends at exit 0.
Also verifies a repo with no .mts or .cts files scores identically.
"""
from __future__ import annotations

import json
from pathlib import Path

import lizard

from conftest import cli_runner, git_commit_all, git_init_repo

run_cli = cli_runner(timeout=600, encoding="utf-8", errors="replace",
                     env_extra={"CRAPKIT_OVERRIDE_REASON": None})

CONFIG = """\
[crapkit]
target = 6

[[scope]]
name = "web"
paths = ["web"]
languages = ["typescript"]

[[lane]]
name = "js"
command = "python make_cov.py"
artifact = ".crapkit/cov/js/coverage-final.json"
parser = "istanbul"
scopes = ["web"]
"""

OK_TS = """\
export function ok(x: number): number {
  return x + 1;
}
"""

HEAVY_MTS = """\
export function legacyMts(x: number): number {
  if (x === 1) return 1;
  if (x === 2) return 2;
  if (x === 3) return 3;
  if (x === 4) return 4;
  if (x === 5) return 5;
  if (x === 6) return 6;
  if (x === 7) return 7;
  if (x === 8) return 8;
  return 0;
}
"""

MAKE_COV = """\
import json
import os

ok_path = os.path.join(os.getcwd(), "web", "a.ts")
mts_path = os.path.join(os.getcwd(), "web", "b.mts")
artifact = {
    ok_path: {
        "path": ok_path,
        "fnMap": {"0": {"name": "ok", "decl": {"start": {"line": 1}},
                        "loc": {"start": {"line": 1}, "end": {"line": 3}}}},
        "f": {"0": 1},
        "branchMap": {},
        "b": {},
    },
    mts_path: {
        "path": mts_path,
        "fnMap": {"0": {"name": "legacyMts", "decl": {"start": {"line": 1}},
                        "loc": {"start": {"line": 1}, "end": {"line": 11}}}},
        "f": {"0": 1},
        "branchMap": {
            str(i): {"loc": {"start": {"line": i + 2}},
                     "locations": [{"start": {"line": i + 2}}, {"start": {"line": i + 2}}]}
            for i in range(8)
        },
        "b": {str(i): [1, 1] for i in range(8)},
    },
}
os.makedirs(os.path.join(".crapkit", "cov", "js"), exist_ok=True)
with open(os.path.join(".crapkit", "cov", "js", "coverage-final.json"), "w", encoding="utf-8") as fh:
    json.dump(artifact, fh)
"""


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _added_marks(payload: dict) -> list[dict]:
    return [item for item in payload["findings"] if item["kind"] == "added_mark"]


def test_upgrade_with_ccn9_mts_function_warns_seeds_without_reason_and_verifies_held_at_baseline(
        tmp_path: Path):
    repo = tmp_path / "esm_upgrade"
    repo.mkdir()
    _write(repo, ".gitignore", ".crapkit/\n")
    _write(repo, "crapkit.toml", CONFIG)
    _write(repo, "make_cov.py", MAKE_COV)
    _write(repo, "web/a.ts", OK_TS)
    _write(repo, "web/b.mts", HEAVY_MTS)
    # Pre-upgrade marks file at the baseline commit: web scope already stamped,
    # holding no mark for web/b.mts because 0.8.1 did not score .mts files.
    _write(repo, "crapkit-ratchet.tsv",
           f"# crapkit-stamp=2 lizard={lizard.version}: crapkit-ratchet.tsv holds one stamp per scope, which crapkit 0.9.0 or later reads\n"
           "# crapkit-keys=1\n"
           "#scope\tweb\tanalysis typescript=13; coverage istanbul=1\n"
           "path\tlong_name\tcrap\n")
    git_init_repo(repo)
    git_commit_all(repo, "pre-upgrade baseline with web/b.mts")

    cov = run_cli(repo, "coverage")
    assert cov.returncode == 0, cov.stdout + cov.stderr
    assert "2 measured" in cov.stdout, cov.stdout

    # Before seeding, verify warns about the unmarked over-ceiling function in web/b.mts.
    before = run_cli(repo, "verify", "--reuse-artifacts", "--no-tighten")
    assert before.returncode == 0, before.stdout + before.stderr
    assert "web/b.mts" in before.stderr and "legacyMts" in before.stderr, before.stderr
    before_json = json.loads(
        run_cli(repo, "verify", "--reuse-artifacts", "--no-tighten", "--json").stdout)
    assert before_json["unmarked_over_target"] == 1

    # Upgrade step: seed needs no --reason because web/b.mts was held at the baseline commit.
    seed = run_cli(repo, "ratchet", "seed")
    assert seed.returncode == 0, seed.stdout + seed.stderr
    assert not (repo / "crapkit-reasons.tsv").exists()
    marks = (repo / "crapkit-ratchet.tsv").read_text(encoding="utf-8")
    assert "web/b.mts\tlegacyMts" in marks, marks

    git_commit_all(repo, "seed newly scored web/b.mts after upgrade")

    after_text = run_cli(repo, "verify", "--baseline", "1", "--reuse-artifacts", "--no-tighten")
    after_json_res = run_cli(repo, "verify", "--baseline", "1", "--reuse-artifacts",
                             "--no-tighten", "--json")
    assert after_text.returncode == 0, after_text.stdout + after_text.stderr
    assert after_json_res.returncode == 0, after_json_res.stdout + after_json_res.stderr
    assert "held at the baseline commit" in after_text.stdout, after_text.stdout

    payload = json.loads(after_json_res.stdout)
    assert payload["ok"] is True
    assert payload["unmarked_over_target"] == 0
    added = _added_marks(payload)
    assert len(added) == 1
    assert added[0]["path"] == "web/b.mts"
    assert added[0]["key_name"].startswith("legacyMts")
    assert added[0]["held_at_baseline"] is True
    assert added[0]["reason"] is None


MAKE_PLAIN_COV = """\
import json
import os

ok_path = os.path.join(os.getcwd(), "web", "a.ts")
artifact = {
    ok_path: {
        "path": ok_path,
        "fnMap": {"0": {"name": "ok", "decl": {"start": {"line": 1}},
                        "loc": {"start": {"line": 1}, "end": {"line": 3}}}},
        "f": {"0": 1},
        "branchMap": {},
        "b": {},
    },
}
os.makedirs(os.path.join(".crapkit", "cov", "js"), exist_ok=True)
with open(os.path.join(".crapkit", "cov", "js", "coverage-final.json"), "w", encoding="utf-8") as fh:
    json.dump(artifact, fh)
"""


def test_repo_without_mts_or_cts_scores_cleanly_unchanged(tmp_path: Path):
    repo = tmp_path / "plain_ts"
    repo.mkdir()
    _write(repo, ".gitignore", ".crapkit/\n")
    _write(repo, "crapkit.toml", CONFIG)
    _write(repo, "make_cov.py", MAKE_PLAIN_COV)
    _write(repo, "web/a.ts", OK_TS)
    git_init_repo(repo)
    git_commit_all(repo, "plain ts repo")

    cov = run_cli(repo, "coverage")
    assert cov.returncode == 0, cov.stdout + cov.stderr
    assert "1 measured" in cov.stdout, cov.stdout

    export_path = repo / "out.tsv"
    export = run_cli(repo, "inventory", "--export", str(export_path))
    assert export.returncode == 0, export.stdout + export.stderr
    lines = [line for line in export_path.read_text(encoding="utf-8").splitlines() if line]
    assert len(lines) == 2
    assert "web/a.ts" in lines[1] and "ok" in lines[1]
