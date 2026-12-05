"""kit.guards and their conftest wiring: no skip, no xfail outside a rulings row,
no write under tests/accuracy."""
import os
from pathlib import Path
import sys

import pytest

import hang_guard
from accuracy.kit import guards, rulings, tiers

HERE = Path(__file__).resolve().parent
PROBES = HERE / "test_kit_guard_probes.py"


@pytest.fixture(scope="module")
def probe_session(tmp_path_factory):
    watched = tmp_path_factory.mktemp("guarded")
    (watched / "fixture.tsv").write_text("kept\n", encoding="utf-8")
    env = {**os.environ, tiers.GUARD_PROBES_ENV: "1", guards.ROOT_ENV: str(watched),
           "PYTHONDONTWRITEBYTECODE": "1"}
    argv = [sys.executable, "-m", "pytest", "-rA", "-p", "no:randomly", "-p", "no:cacheprovider",
            str(PROBES)]
    return hang_guard.run(argv, cwd=HERE.parents[2], env=env, text=True, encoding="utf-8",
                          errors="replace")


@pytest.mark.process
def test_a_skip_fails(probe_session):
    assert "FAILED tests/accuracy/kit/test_kit_guard_probes.py::test_probe_skips" in (
        probe_session.stdout)
    assert "tests/accuracy never skips" in probe_session.stdout


@pytest.mark.process
def test_a_named_missing_producer_skip_is_allowed(probe_session):
    assert "SKIPPED [1] " in probe_session.stdout
    assert ("producer toolchain missing: clang++ is not on PATH; llvm-cov-19.1.7 records with "
            "'clang version 19.1.7'") in probe_session.stdout
    assert ("FAILED tests/accuracy/kit/test_kit_guard_probes.py::"
            "test_probe_skips_missing_producer") not in probe_session.stdout
    assert ("PASSED tests/accuracy/kit/test_kit_guard_probes.py::"
            "test_probe_skips_missing_producer") not in probe_session.stdout


@pytest.mark.process
def test_a_producer_skip_without_a_named_tool_still_fails(probe_session):
    assert ("FAILED tests/accuracy/kit/test_kit_guard_probes.py::"
            "test_probe_skips_with_bare_producer_prefix") in probe_session.stdout
    assert "tests/accuracy never skips" in probe_session.stdout


@pytest.mark.process
def test_an_xfail_outside_a_ruling_fails(probe_session):
    assert ("FAILED tests/accuracy/kit/test_kit_guard_probes.py::"
            "test_probe_xfails_without_a_ruling") in probe_session.stdout


@pytest.mark.process
def test_a_write_under_tests_accuracy_fails_the_session(probe_session):
    assert probe_session.returncode == 1
    assert ("tests/accuracy changed during the session: guard-probe-written.txt"
            in probe_session.stdout)
    assert "PASSED tests/accuracy/kit/test_kit_guard_probes.py::test_probe_passes" in (
        probe_session.stdout)


def test_the_guard_watches_tests_accuracy_unless_told_otherwise(tmp_path):
    assert guards.guarded_root(HERE, environ={}) == HERE
    assert guards.guarded_root(HERE, environ={guards.ROOT_ENV: str(tmp_path)}) == tmp_path


def test_the_probes_are_deselected_without_the_switch():
    assert not tiers.selected(["guard_probe"], "push", environ={})
    assert tiers.selected(["guard_probe"], "push", environ={tiers.GUARD_PROBES_ENV: "1"})


def test_collect_all_selects_every_tier_and_platform():
    everything = {tiers.COLLECT_ALL_ENV: "1"}

    assert tiers.selected(["weekly"], "push", ["no-such-platform"], environ=everything)
    assert not tiers.selected(["weekly"], "push", environ={})


def test_snapshots_name_what_appeared_vanished_or_changed(tmp_path):
    (tmp_path / "kept.tsv").write_text("a\n", encoding="utf-8")
    (tmp_path / "gone.tsv").write_text("a\n", encoding="utf-8")
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "x.pyc").write_bytes(b"\0")
    before = guards.snapshot(tmp_path)
    (tmp_path / "gone.tsv").unlink()
    (tmp_path / "new.tsv").write_text("b\n", encoding="utf-8")
    (tmp_path / "kept.tsv").write_text("a longer row\n", encoding="utf-8")
    (tmp_path / "__pycache__" / "y.pyc").write_bytes(b"\0")

    assert guards.changed(before, guards.snapshot(tmp_path)) == ["gone.tsv", "kept.tsv",
                                                                  "new.tsv"]


def test_a_rulings_xfail_is_the_one_kind_allowed():
    ruled = pytest.mark.xfail(strict=True, raises=rulings.RulingDefect).mark
    loose = pytest.mark.xfail(strict=True).mark

    assert guards.xfail_problem([ruled]) is None
    assert guards.xfail_problem([]) is None
    assert "kit.rulings.applies" in guards.xfail_problem([ruled, loose])


def test_a_skip_is_a_problem_and_an_xfail_is_not():
    assert "never skips" in guards.skip_problem(skipped=True, wasxfail=False)
    assert guards.skip_problem(skipped=True, wasxfail=True) is None
    assert guards.skip_problem(skipped=False, wasxfail=False) is None


def test_only_a_named_missing_producer_skip_passes_the_skip_guard():
    named = (f"Skipped: {guards.PRODUCER_SKIP_PREFIX}"
             "gcovr is not on PATH; gcovr-7.2 records with 'gcovr 7.2'")
    assert guards.skip_problem(skipped=True, wasxfail=False, reason=named) is None
    assert "never skips" in guards.skip_problem(skipped=True, wasxfail=False,
                                                reason=f"Skipped: {guards.PRODUCER_SKIP_PREFIX}   ")
    assert "never skips" in guards.skip_problem(skipped=True, wasxfail=False,
                                                reason="Skipped: arbitrary reason")
    with pytest.raises(ValueError, match="missing tool and version"):
        guards.skip_missing_producer("   ")
