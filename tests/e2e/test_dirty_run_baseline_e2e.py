"""A run that measured uncommitted edits is never the baseline unless someone names it.

The mission-5 probe: `crapkit coverage` on a tree holding a new, uncommitted
`fresh(a, b)` recorded HEAD's sha and nothing else, so the run read as HEAD's
measurement. verify then measured against it, seed signed its numbers, and
nobody said a word. Now the run records `dirty`, its run line says so, and
verify, seed and prune pass it over with one warning that names it and the
`--baseline ID` that reads it.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from conftest import cli_runner, git_commit_all, git_init_repo

CONFIG = """[crapkit]
target = 6

[[scope]]
name = "src"
paths = ["src"]
languages = ["python"]
coverage_optional = true
"""

FRESH = "\n\ndef fresh(a, b):\n    if a > b:\n        return a\n    return b\n"
DIRTY_TAG = "(dirty: measured uncommitted edits)"
WARNED = "warning: run 2 measured uncommitted edits, so it is not the baseline"

run_cli = cli_runner(env_extra={"CRAPKIT_OVERRIDE_REASON": None})


def tangled(name: str) -> str:
    """Seven decisions: ccn 8, over the ceiling of 6 in a cc-only scope."""
    body = "".join(f"    if n > {i}:\n        n = n + 1\n" for i in range(1, 8))
    return f"def {name}(n):\n{body}    return n\n"


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def source_repo(repo: Path, *, config_committed: bool = True) -> Path:
    """One cc-only Python scope holding a function over the ceiling, on `main`."""
    repo.mkdir(parents=True)
    git_init_repo(repo)
    write(repo / "src" / "app.py", tangled("tangle"))
    if config_committed:
        write(repo / "crapkit.toml", CONFIG)
        write(repo / ".gitignore", ".crapkit/\n")
    git_commit_all(repo, "init")
    if not config_committed:
        write(repo / "crapkit.toml", CONFIG)
        write(repo / ".gitignore", ".crapkit/\n")
    return repo


def add_fresh(repo: Path) -> None:
    with (repo / "src" / "app.py").open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(FRESH)


def warnings_naming(stderr: str, run_id: int) -> list[str]:
    return [line for line in stderr.splitlines()
            if f"run {run_id} measured uncommitted edits" in line]


def probed(tmp_path: Path) -> Path:
    """Run 1 measured HEAD; run 2 measured HEAD plus an uncommitted fresh(a, b)."""
    repo = source_repo(tmp_path / "repo")
    assert run_cli(repo, "coverage").returncode == 0
    add_fresh(repo)
    res = run_cli(repo, "coverage")
    assert res.returncode == 0, res.stdout + res.stderr
    assert DIRTY_TAG in res.stdout.splitlines()[0], res.stdout
    return repo


def test_the_mission5_probe_run_is_dirty_and_verify_measures_against_run_1(tmp_path: Path):
    repo = probed(tmp_path)

    runs = json.loads(run_cli(repo, "runs", "list", "--json").stdout)["runs"]
    res = run_cli(repo, "verify", "--json")

    assert [(r["id"], r["dirty"], r["baseline"]) for r in runs] == [(1, False, True),
                                                                    (2, True, False)]
    assert json.loads(res.stdout)["baseline_run"] == 1, res.stdout + res.stderr
    named = warnings_naming(res.stderr, 2)
    assert len(named) == 1 and named[0].startswith(WARNED), res.stderr
    assert "pass `--baseline 2` to use run 2 deliberately" in named[0]


def test_baseline_id_admits_the_dirty_run_for_verify_seed_and_prune(tmp_path: Path):
    repo = probed(tmp_path)

    verified = run_cli(repo, "verify", "--baseline", "2", "--no-tighten", "--json")
    seeded = run_cli(repo, "ratchet", "seed", "--baseline", "2")
    pruned = run_cli(repo, "ratchet", "prune", "--baseline", "2")

    assert json.loads(verified.stdout)["baseline_run"] == 2, verified.stdout + verified.stderr
    assert seeded.returncode == 0 and " vs run 2 (" in seeded.stdout, seeded.stdout + seeded.stderr
    assert pruned.returncode == 0 and " vs run 2 (" in pruned.stdout, pruned.stdout + pruned.stderr
    for res in (verified, seeded, pruned):
        assert warnings_naming(res.stderr, 2) == [], res.stderr


def test_seed_and_prune_pass_over_the_dirty_run_as_verify_does(tmp_path: Path):
    repo = probed(tmp_path)

    seeded = run_cli(repo, "ratchet", "seed")
    pruned = run_cli(repo, "ratchet", "prune")

    assert seeded.returncode == 0, seeded.stdout + seeded.stderr
    assert "added 1, tightened 0 - 1 mark(s) vs run 1 (" in seeded.stdout, seeded.stdout
    assert pruned.returncode == 0 and " vs run 1 (" in pruned.stdout, pruned.stdout + pruned.stderr
    for res in (seeded, pruned):
        named = warnings_naming(res.stderr, 2)
        assert len(named) == 1 and named[0].startswith(WARNED), res.stderr


def test_unscored_uncommitted_files_leave_the_first_run_clean(tmp_path: Path):
    """Right after init only crapkit.toml and .gitignore are uncommitted, and
    no scope scores either: run 1 is clean, so the start seeds from it."""
    repo = source_repo(tmp_path / "repo", config_committed=False)

    covered = run_cli(repo, "coverage", "--json")
    seeded = run_cli(repo, "ratchet", "seed")

    assert json.loads(covered.stdout)["dirty"] is False, covered.stdout + covered.stderr
    assert seeded.returncode == 0, seeded.stdout + seeded.stderr
    assert seeded.stdout.startswith("crapkit-ratchet.tsv: added 1, tightened 0 - 1 mark(s) vs run 1 (")
    assert "uncommitted" not in seeded.stderr


def test_a_store_whose_only_run_is_dirty_names_it_and_the_ways_out(tmp_path: Path):
    repo = source_repo(tmp_path / "repo")
    add_fresh(repo)
    assert run_cli(repo, "coverage").returncode == 0

    verified = run_cli(repo, "verify")
    seeded = run_cli(repo, "ratchet", "seed")

    want = ("run 1 measured uncommitted edits, so it is not the baseline - no clean run is left "
            "to use. Commit and run `")
    for res in (verified, seeded):
        assert res.returncode == 1, res.stdout + res.stderr
        assert want in res.stderr and "--baseline 1" in res.stderr, res.stderr


def test_verify_base_passes_over_the_dirty_run_at_the_fork_point(tmp_path: Path):
    repo = probed(tmp_path)
    fork = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True,
                          text=True).stdout.strip()

    res = run_cli(repo, "verify", "--base", fork, "--no-tighten", "--json")

    assert json.loads(res.stdout)["baseline_run"] == 1, res.stdout + res.stderr
    named = warnings_naming(res.stderr, 2)
    assert len(named) == 1 and named[0].startswith(WARNED), res.stderr


def test_a_commit_makes_the_next_run_clean_and_the_baseline(tmp_path: Path):
    repo = probed(tmp_path)
    git_commit_all(repo, "add fresh")

    covered = run_cli(repo, "coverage", "--json")
    verified = run_cli(repo, "verify", "--json")

    assert json.loads(covered.stdout)["dirty"] is False
    assert json.loads(verified.stdout)["baseline_run"] == 3, verified.stdout + verified.stderr
    assert warnings_naming(verified.stderr, 2) == [], verified.stderr
