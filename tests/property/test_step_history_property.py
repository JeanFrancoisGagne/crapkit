"""Property tests for step-relative history deltas (`was`, `status`, `back_under`).

Addendum B accuracy checks:
1. Over random step sequences (including repeated ccn, changing ccn, dropping
   back under the ceiling, rising again, and exceeding the 20-step retention
   window), every `history.was` equals the exact ccn recorded at `was.step`.
2. Every step's current active findings (`ccn`, `finding`, `handle`, `line`)
   equal a stateless `step.run` on the exact same tree.
"""
from __future__ import annotations

import random
import subprocess
from pathlib import Path

import pytest

from crapkit import step

TOML = """[crapkit]
target = 6

[[scope]]
name = "calc"
paths = ["calc"]
languages = ["python"]
"""

CLEAN = "def grade(n):\n    return n\n"


def _source(ccns: dict[str, int], salt: int) -> str:
    """Build valid Python defining each function at its exact hand-computed ccn."""
    parts = [f"# step {salt}\n"]
    for name in sorted(ccns):
        branches = max(0, ccns[name] - 1)
        body = "".join(f"    if n == {i}:\n        n += {i}\n" for i in range(1, branches + 1))
        parts.append(f"def {name}(n):\n{body}    return n\n")
    return "\n".join(parts)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True,
                   text=True, encoding="utf-8")


def _init_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "core.autocrlf", "false")
    (repo / "crapkit.toml").write_text(TOML, encoding="utf-8", newline="\n")
    (repo / ".gitignore").write_text(".crapkit/\n", encoding="utf-8", newline="\n")
    (repo / "calc").mkdir(exist_ok=True)
    (repo / "calc" / "grade.py").write_text(CLEAN, encoding="utf-8", newline="\n")
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "base")


def _verify_sequence(repo: Path, session: str, sequence: list[dict[str, int]]) -> None:
    """Run a sequence of edits and verify every history delta and stateless match."""
    # Independent reference ledger: step_num -> {(path, handle): ccn}
    recorded: dict[int, dict[tuple[str, str], int]] = {}
    prev_step = 0
    for idx, ccns in enumerate(sequence, 1):
        (repo / "calc" / "grade.py").write_text(_source(ccns, idx), encoding="utf-8", newline="\n")
        stateful = step.run(step.StepEvent("end", repo, session, ("calc/grade.py",)))
        stateless = step.run(step.StepEvent("end", repo, None, ("calc/grade.py",)))

        assert stateful.step == idx
        assert stateless.step is None

        # Check 3: active findings match stateless step.run on the exact same tree
        stateful_active = [
            (fn.path, fn.line, fn.handle, fn.ccn, fn.finding)
            for fn in stateful.roots[0].functions
            if fn.finding != "back_under"
        ]
        stateless_active = [
            (fn.path, fn.line, fn.handle, fn.ccn, fn.finding)
            for fn in stateless.roots[0].functions
        ]
        assert stateful_active == stateless_active

        # Check 2: every `was` equals the exact ccn recorded at `was.step`
        prev_active = recorded.get(prev_step, {})
        current_active: dict[tuple[str, str], int] = {}
        seen_back_under: set[tuple[str, str]] = set()
        for fn in stateful.roots[0].functions:
            key = (fn.path, fn.handle)
            if fn.finding == "back_under":
                assert fn.history.status == "back_under"
                assert fn.history.was is not None
                assert fn.history.was.step == prev_step
                assert recorded[fn.history.was.step][key] == fn.history.was.ccn
                assert key in prev_active
                seen_back_under.add(key)
            else:
                current_active[key] = fn.ccn
                if key not in prev_active:
                    assert fn.history.status == "new" and fn.history.was is None
                else:
                    assert fn.history.was is not None
                    assert fn.history.was.step == prev_step
                    assert recorded[fn.history.was.step][key] == fn.history.was.ccn
                    expected_status = "same" if fn.ccn == fn.history.was.ccn else "changed"
                    assert fn.history.status == expected_status

        assert seen_back_under == set(prev_active) - set(current_active)
        recorded[idx] = current_active
        prev_step = idx


def test_random_step_sequences_preserve_was_and_stateless_agreement(tmp_path):
    """Deterministic multi-seed property check (runs on every platform, even
    without hypothesis): verifies history deltas and stateless equality."""
    rng = random.Random(20261206)
    repo = tmp_path / "repo"
    _init_repo(repo)
    for trial in range(12):
        length = rng.randint(4, 24)
        sequence = [
            {"alpha": rng.choice([2, 4, 7, 8, 10, 12]),
             "beta": rng.choice([3, 6, 7, 9, 11])}
            for _ in range(length)
        ]
        _verify_sequence(repo, f"trial-{trial}", sequence)


def test_hypothesis_step_history_deltas_and_stateless_equality(tmp_path):
    """Hypothesis property test over random step sequences of ccn transitions."""
    hypothesis = pytest.importorskip("hypothesis")
    st = hypothesis.strategies

    step_ccns = st.fixed_dictionaries({
        "alpha": st.sampled_from([2, 5, 7, 8, 12]),
        "beta": st.sampled_from([3, 6, 7, 9]),
    })
    repo = tmp_path / "hyp_repo"
    _init_repo(repo)
    counter = [0]

    @hypothesis.settings(max_examples=20, deadline=None, derandomize=True, database=None)
    @hypothesis.given(st.lists(step_ccns, min_size=1, max_size=8))
    def check(sequence):
        counter[0] += 1
        _verify_sequence(repo, f"hyp-{counter[0]}", sequence)

    check()
