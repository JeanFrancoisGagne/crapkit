"""Schema 2 stamp agreement for `verify --json`: `status`, `exit` and `findings`.

Every finding state through `cli.main` `verify --json` stamps `schema: 2`,
`status` (`ok`, `fail` or `error`) and `exit` matching the process exit code
and the first failing item's `exit_code` in exit order. Report-only items and
diff-uncovered lines under or without a ceiling stay `ok` at exit 0; config and
lane failures print the error envelope (`status: "error"`, no `findings`);
crossing damping suppresses bouncing crossings to `ok` at exit 0; and
`agent_fields.CHANGED_IN_2` registers `verify --json`'s `findings` change.
"""
from __future__ import annotations

import csv
import importlib.util
import json
import re
import subprocess
import sys
from functools import lru_cache
from pathlib import Path

import pytest

from accuracy.verdict_model import model_verdict as model
from cli_inproc_repo import (KNOTTY, add_knotty, commit_all, git, istanbul, repo, seed_artifacts,  # noqa: F401
                             template_repo)
from crapkit import payload, verify
from crapkit.agent_fields import CHANGED_IN_2
from crapkit.cli import main, verifying
from crapkit.verify import (Crossing, GateViolation, RatchetRegression, UncoveredViolation,
                            UnreadableName, Unread, Verdict)

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests" / "fixtures" / "action_comment"
BUILDER = ROOT / "tools" / "action" / "comment.py"
UPGRADING = ROOT / "docs" / "upgrading.md"
_SLOT_COMMENT = re.compile(r"<!--\s*/?0\.9\.0:[^>]+-->\n?")

# UTF-16 without a byte-order mark: the analyzer refuses it as an unread file.
UNMARKED_UTF16_TS = "export function pick(x: number): number {\n  return x;\n}\n".encode("utf-16-le")

# Untouched, unmarked ccn=3 function: cov=1.0 -> CRAP 3.0 (<= 6), cov=0.0 -> CRAP 12.0 (> 6).
BAND_TS = """
export function band(x: number): number {
  if (x > 1) { return 1; }
  if (x > 2) { return 2; }
  return 0;
}
"""

JUNIT_OK = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<testsuite tests="2" failures="0" errors="0">'
    '<testcase classname="tests.app" name="test_dispatch"/>'
    '<testcase classname="tests.app" name="test_plain"/>'
    '</testsuite>\n'
)
JUNIT_FAIL = (
    '<?xml version="1.0" encoding="utf-8"?>'
    '<testsuite tests="2" failures="1" errors="0">'
    '<testcase classname="tests.app" name="test_dispatch"/>'
    '<testcase classname="tests.app" name="test_plain">'
    '<failure message="boom">assert 1 == 2</failure>'
    '</testcase>'
    '</testsuite>\n'
)


@lru_cache(maxsize=None)
def _comment_builder():
    spec = importlib.util.spec_from_file_location("crapkit_action_comment_verify_stamp", BUILDER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_junit(root: Path, xml: str = JUNIT_OK) -> None:
    path = root / "coverage" / "unit-junit.xml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(xml, encoding="utf-8")


def _write_unit_cov(root: Path, *, dispatch: int = 2, plain: int = 2, band: int = 2,
                    dead: tuple[int, ...] = (), extra: dict | None = None) -> None:
    functions = {"dispatch": (1, 11, dispatch), "plain": (13, 18, plain), "band": (20, 24, band)}
    if extra:
        functions.update(extra)
    istanbul(root, "coverage/unit.json", "src/app.ts", functions, dead=dead)


def _set_diff_uncovered_max(root: Path, maximum: int) -> None:
    toml = root / "crapkit.toml"
    text = toml.read_text(encoding="utf-8")
    toml.write_text(
        text.replace("target = 6\n", f"target = 6\ndiff_uncovered_max = {maximum}\n", 1),
        encoding="utf-8",
    )


def _run_verify(root: Path, capsys, *flags: str) -> tuple[int, dict, str, str]:
    argv = ["verify", "--reuse-artifacts", "--json", "--repo", str(root), *flags]
    code = main(argv)
    out, err = capsys.readouterr()
    return code, json.loads(out), out, err


def _stage_non_utf8(root: Path, name: bytes) -> None:
    """Stage a non-UTF-8 path directly in git's index so it runs on every OS."""
    blob = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=root, input=KNOTTY.encode(),
                          capture_output=True, check=True).stdout.strip()
    subprocess.run(["git", "update-index", "--add", "-z", "--index-info"], cwd=root,
                   input=b"100644 " + blob + b"\t" + name + b"\0", capture_output=True, check=True)


def _first_failing_exit(printed: dict) -> int:
    return next((item["exit_code"] for item in printed["findings"] if item["fails"]), 0)


def _assert_verdict_stamp(code: int, printed: dict, raw_out: str, expected_status: str,
                          expected_exit: int) -> None:
    assert code == expected_exit
    assert printed["schema"] == 2
    assert printed["status"] == expected_status
    assert printed["exit"] == code
    assert _first_failing_exit(printed) == code
    assert printed["ok"] is (expected_status == "ok")
    outcome = payload.read_outcome(["verify", "--json"], raw_out, code)
    assert (outcome.kind, outcome.failed, outcome.status, outcome.exit_code) == (
        "payload", False, expected_status, code)


def _sarif_count(path: Path) -> int:
    doc = json.loads(path.read_text(encoding="utf-8"))
    return len(doc["runs"][0]["results"])


def _hand_count_added_lines(root: Path, rel_path: str, dead: set[int]) -> int:
    """Hand-count added lines in git diff against HEAD that fall in `dead`."""
    diff = git(root, "diff", "-U0", "HEAD", "--", rel_path)
    added: set[int] = set()
    line_no = 0
    for raw in diff.splitlines():
        match = re.match(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", raw)
        if match:
            line_no = int(match.group(1))
        elif raw.startswith("+") and not raw.startswith("+++"):
            added.add(line_no)
            line_no += 1
    return len(added & dead)


@pytest.fixture()
def measured(repo: Path, capsys) -> Path:
    """Fixture repo with `band`, junit results_artifact on `unit`, and a clean baseline run."""
    with open(repo / "src" / "app.ts", "a", encoding="utf-8", newline="\n") as fh:
        fh.write(BAND_TS)
    toml = repo / "crapkit.toml"
    toml.write_text(
        toml.read_text(encoding="utf-8").replace(
            'scopes = ["src"]\n',
            'scopes = ["src"]\nresults_artifact = "coverage/unit-junit.xml"\n',
            1,
        ),
        encoding="utf-8",
    )
    commit_all(repo, "baseline with band and junit")
    seed_artifacts(repo)
    _write_unit_cov(repo)
    _write_junit(repo, JUNIT_OK)
    assert main(["coverage", "--reuse-artifacts", "--repo", str(repo)]) == 0
    capsys.readouterr()
    return repo


# --- schema 2 register entry ------------------------------------------------------------

def test_changed_in_2_registers_verify_findings_and_matches_upgrading_rows():
    """CHANGED_IN_2 registers verify --json's findings change, answered by
    the 0.9.0 migration tables in docs/upgrading.md."""
    matches = [entry for entry in CHANGED_IN_2 if (entry.payload, entry.key) == ("verify --json", "findings")]
    assert len(matches) == 1
    entry = matches[0]
    assert "findings" in entry.summary and "counts" in entry.summary

    text = UPGRADING.read_text(encoding="utf-8")
    assert not _SLOT_COMMENT.search(text)
    section_090 = text.split("\n## 0.8.1 to 0.9.0, in order\n", 1)[1].split(
        "\n## 0.8.0 to 0.8.1, in order\n", 1)[0]

    verify_after = section_090.split("### verify --json drops the 0.8.1 per-kind keys\n", 1)[1]
    verify_end = re.search(r"^##+ ", verify_after, re.M)
    verify_section = verify_after[:verify_end.start()] if verify_end else verify_after
    verify_rows = [line for line in verify_section.splitlines()
                   if line.startswith("| ") and not line.startswith("|---")]
    assert any(f"`{entry.key}`" in row for row in verify_rows)

    all_rows = [line for line in section_090.splitlines()
                if line.startswith("| ") and not line.startswith("|---")]
    assert any(f"`{entry.key}`" in row for row in all_rows)


# --- failing finding states through cli.main verify --json ------------------------------

def test_gate_violation_stamps_fail_exit_6_and_matches_sarif(measured: Path, capsys):
    add_knotty(measured)
    sarif = measured / "gate.sarif"

    code, printed, raw, _ = _run_verify(measured, capsys, "--sarif", str(sarif))

    _assert_verdict_stamp(code, printed, raw, "fail", model.exit_code(frozenset({"gate"})))
    failing = [item for item in printed["findings"] if item["fails"]]
    assert [item["kind"] for item in failing] == ["gate_violation"]
    assert failing[0]["exit_code"] == 6
    assert _sarif_count(sarif) == len(failing)


def test_unread_file_stamps_fail_exit_6_and_matches_sarif(measured: Path, capsys):
    (measured / "src" / "unmarked.ts").write_bytes(UNMARKED_UTF16_TS)
    git(measured, "add", "--", "src/unmarked.ts")
    sarif = measured / "unread.sarif"

    code, printed, raw, _ = _run_verify(measured, capsys, "--sarif", str(sarif))

    _assert_verdict_stamp(code, printed, raw, "fail", model.exit_code(frozenset({"unread"})))
    failing = [item for item in printed["findings"] if item["fails"]]
    assert [item["kind"] for item in failing] == ["unread_file"]
    assert failing[0]["exit_code"] == 6
    assert _sarif_count(sarif) == len(failing)


def test_claimed_non_utf8_name_stamps_fail_exit_3_and_matches_sarif(measured: Path, capsys):
    _stage_non_utf8(measured, b"src/caf\xe9.ts")
    sarif = measured / "name.sarif"

    code, printed, raw, _ = _run_verify(measured, capsys, "--sarif", str(sarif))

    _assert_verdict_stamp(code, printed, raw, "fail", model.exit_code(frozenset({"unreadable_name"})))
    failing = [item for item in printed["findings"] if item["fails"]]
    assert [item["kind"] for item in failing] == ["unreadable_name"]
    assert failing[0]["exit_code"] == 3
    assert "error" not in printed
    assert _sarif_count(sarif) == len(failing)


def test_ratchet_regression_stamps_fail_exit_7_and_matches_sarif(measured: Path, capsys):
    before_lines = len((measured / "src" / "app.ts").read_text(encoding="utf-8").splitlines())
    add_knotty(measured)
    knotty_start = before_lines + 2
    knotty_end = knotty_start + 10
    commit_all(measured, "add knotty for ratchet seed")
    _write_unit_cov(measured, extra={"knotty": (knotty_start, knotty_end, 2)})
    assert main(["coverage", "--reuse-artifacts", "--repo", str(measured)]) == 0
    assert main(["ratchet", "seed", "--repo", str(measured)]) == 0
    commit_all(measured, "seed ratchet marks")
    assert main(["coverage", "--reuse-artifacts", "--repo", str(measured)]) == 0
    capsys.readouterr()

    # knotty is marked at 8.0; dropping its coverage raises its CRAP past the mark.
    _write_unit_cov(measured, extra={"knotty": (knotty_start, knotty_end, 0)})
    sarif = measured / "ratchet.sarif"

    code, printed, raw, _ = _run_verify(measured, capsys, "--sarif", str(sarif))

    _assert_verdict_stamp(code, printed, raw, "fail", model.exit_code(frozenset({"ratchet"})))
    failing = [item for item in printed["findings"] if item["fails"]]
    assert [item["kind"] for item in failing] == ["ratchet_regression"]
    assert failing[0]["exit_code"] == 7
    assert _sarif_count(sarif) == len(failing)


def test_crossing_stamps_fail_exit_7_and_matches_sarif(measured: Path, capsys):
    # band is untouched and unmarked, baseline CRAP 3.0 <= 6, fresh CRAP 12.0 > 6,
    # and no earlier trusted run of either commit measured it over its ceiling.
    _write_unit_cov(measured, band=0)
    sarif = measured / "crossing.sarif"

    code, printed, raw, _ = _run_verify(measured, capsys, "--sarif", str(sarif))

    _assert_verdict_stamp(code, printed, raw, "fail", model.exit_code(frozenset({"crossing"})))
    failing = [item for item in printed["findings"] if item["fails"]]
    assert [item["kind"] for item in failing] == ["crossing"]
    assert failing[0]["exit_code"] == 7
    assert _sarif_count(sarif) == len(failing)


def test_new_failure_stamps_fail_exit_8(measured: Path, capsys):
    _write_junit(measured, JUNIT_FAIL)

    code, printed, raw, _ = _run_verify(measured, capsys)

    _assert_verdict_stamp(code, printed, raw, "fail", model.exit_code(frozenset({"failures"})))
    failing = [item for item in printed["findings"] if item["fails"]]
    assert [item["kind"] for item in failing] == ["new_failure"]
    assert failing[0]["exit_code"] == 8
    assert failing[0]["test"] == "tests.app::test_plain"


def test_more_than_50_uncovered_lines_over_ceiling_stamps_fail_exit_9_and_caps_at_50(
    measured: Path, capsys,
):
    _set_diff_uncovered_max(measured, 10)
    commit_all(measured, "set diff_uncovered_max")
    assert main(["coverage", "--reuse-artifacts", "--repo", str(measured)]) == 0
    capsys.readouterr()

    app = measured / "src" / "app.ts"
    before_lines = len(app.read_text(encoding="utf-8").splitlines())
    body = [f"  const v{i} = {i};" for i in range(1, 56)]
    straight = "\nexport function straight(): number {\n" + "\n".join(body) + "\n  return v55;\n}\n"
    with open(app, "a", encoding="utf-8", newline="\n") as fh:
        fh.write(straight)
    start_line = before_lines + 2
    dead_lines = tuple(range(start_line + 1, start_line + 56))
    end_line = start_line + 57
    _write_unit_cov(measured, dead=dead_lines, extra={"straight": (start_line, end_line, 2)})

    hand_count = _hand_count_added_lines(measured, "src/app.ts", set(dead_lines))
    assert hand_count == 55

    code, printed, raw, _ = _run_verify(measured, capsys)
    counts = printed["counts"]

    _assert_verdict_stamp(code, printed, raw, "fail", model.exit_code(frozenset({"diff_uncovered"})))
    uncovered_items = [item for item in printed["findings"] if item["kind"] == "diff_uncovered"]
    assert len(uncovered_items) == 50
    assert {(item["fails"], item["exit_code"]) for item in uncovered_items} == {(True, 9)}
    assert counts["diff_uncovered_count"] == hand_count == 55
    assert counts["diff_uncovered_max"] == 10


def test_diff_uncovered_breach_under_50_matches_sarif_count(measured: Path, capsys):
    _set_diff_uncovered_max(measured, 2)
    commit_all(measured, "set diff_uncovered_max 2")
    assert main(["coverage", "--reuse-artifacts", "--repo", str(measured)]) == 0
    capsys.readouterr()

    app = measured / "src" / "app.ts"
    before_lines = len(app.read_text(encoding="utf-8").splitlines())
    body = [f"  const v{i} = {i};" for i in range(1, 5)]
    short = "\nexport function short(): number {\n" + "\n".join(body) + "\n  return v4;\n}\n"
    with open(app, "a", encoding="utf-8", newline="\n") as fh:
        fh.write(short)
    start_line = before_lines + 2
    dead_lines = tuple(range(start_line + 1, start_line + 5))
    _write_unit_cov(measured, dead=dead_lines, extra={"short": (start_line, start_line + 6, 2)})
    sarif = measured / "diff.sarif"

    code, printed, raw, _ = _run_verify(measured, capsys, "--sarif", str(sarif))
    counts = printed["counts"]

    _assert_verdict_stamp(code, printed, raw, "fail", 9)
    failing = [item for item in printed["findings"] if item["fails"]]
    assert len(failing) == counts["diff_uncovered_count"] == 4
    assert _sarif_count(sarif) == len(failing)


def test_multiple_failing_kinds_stamp_highest_precedence_exit_and_list_both(measured: Path, capsys):
    add_knotty(measured)
    _write_junit(measured, JUNIT_FAIL)

    code, printed, raw, _ = _run_verify(measured, capsys)

    subset = frozenset({"gate", "failures"})
    _assert_verdict_stamp(code, printed, raw, "fail", model.exit_code(subset))
    failing = [item for item in printed["findings"] if item["fails"]]
    assert [(item["kind"], item["fails"], item["exit_code"]) for item in failing] == model.findings(subset)
    assert [item["kind"] for item in failing] == ["gate_violation", "new_failure"]


# --- report-only items stay status ok at exit 0 -----------------------------------------

def test_granted_override_stamps_ok_exit_0_with_non_failing_overridden_item(measured: Path, capsys):
    add_knotty(measured)
    sarif = measured / "override.sarif"

    code, printed, raw, _ = _run_verify(
        measured, capsys, "--override", "approved exemption", "--sarif", str(sarif),
    )

    _assert_verdict_stamp(code, printed, raw, "ok", 0)
    overridden = [item for item in printed["findings"] if item["kind"] == "overridden"]
    assert len(overridden) == 1
    assert (overridden[0]["fails"], overridden[0]["exit_code"]) == (False, None)
    assert _sarif_count(sarif) == 0


def test_added_mark_stamps_ok_exit_0_with_non_failing_item(measured: Path, capsys):
    add_knotty(measured)
    commit_all(measured, "add knotty")
    assert main(["coverage", "--reuse-artifacts", "--repo", str(measured)]) == 0
    assert main(["ratchet", "seed", "--repo", str(measured)]) == 0
    commit_all(measured, "seed mark for knotty")
    capsys.readouterr()

    code, printed, raw, _ = _run_verify(measured, capsys, "--baseline", "1")

    _assert_verdict_stamp(code, printed, raw, "ok", 0)
    added = [item for item in printed["findings"] if item["kind"] == "added_mark"]
    assert added
    assert {(item["fails"], item["exit_code"]) for item in added} == {(False, None)}


def test_changed_function_stamps_ok_exit_0_with_non_failing_item(measured: Path, capsys):
    app = measured / "src" / "app.ts"
    app.write_text(
        app.read_text(encoding="utf-8").replace("  return -x;\n", "  const y = -x;\n  return y;\n", 1),
        encoding="utf-8",
    )
    sarif = measured / "changed.sarif"

    code, printed, raw, _ = _run_verify(measured, capsys, "--sarif", str(sarif))

    _assert_verdict_stamp(code, printed, raw, "ok", 0)
    changed = [item for item in printed["findings"] if item["kind"] == "changed_function"]
    assert len(changed) == 1
    assert (changed[0]["fails"], changed[0]["exit_code"]) == (False, None)
    assert _sarif_count(sarif) == 0


def test_suppression_stamps_ok_exit_0_with_non_failing_item(measured: Path, capsys):
    app = measured / "src" / "app.ts"
    app.write_text(
        app.read_text(encoding="utf-8").replace(
            "  return -x;\n", "  /* istanbul ignore next */\n  return -x;\n", 1,
        ),
        encoding="utf-8",
    )

    code, printed, raw, _ = _run_verify(measured, capsys)

    _assert_verdict_stamp(code, printed, raw, "ok", 0)
    suppressions = [item for item in printed["findings"] if item["kind"] == "suppression"]
    assert len(suppressions) == 1
    assert (suppressions[0]["fails"], suppressions[0]["exit_code"]) == (False, None)


def test_diff_uncovered_without_ceiling_and_under_ceiling_stamp_ok_exit_0(measured: Path, capsys):
    app = measured / "src" / "app.ts"
    before_lines = len(app.read_text(encoding="utf-8").splitlines())
    snippet = "\nexport function tiny(): number {\n  const a = 1;\n  const b = 2;\n  return a + b;\n}\n"
    with open(app, "a", encoding="utf-8", newline="\n") as fh:
        fh.write(snippet)
    start_line = before_lines + 2
    dead_lines = (start_line + 1, start_line + 2)
    _write_unit_cov(measured, dead=dead_lines, extra={"tiny": (start_line, start_line + 4, 2)})

    # 1) diff_uncovered_max unset -> ok, exit 0, items present with fails False.
    code, printed, raw, _ = _run_verify(measured, capsys)
    counts = printed["counts"]
    _assert_verdict_stamp(code, printed, raw, "ok", 0)
    uncovered = [item for item in printed["findings"] if item["kind"] == "diff_uncovered"]
    assert len(uncovered) == counts["diff_uncovered_count"] == 2
    assert counts["diff_uncovered_max"] is None
    assert {(item["fails"], item["exit_code"]) for item in uncovered} == {(False, None)}

    # 2) diff_uncovered_max set at ceiling (2) -> still ok, exit 0, fails False.
    _set_diff_uncovered_max(measured, 2)
    code2, printed2, raw2, _ = _run_verify(measured, capsys, "--baseline", "1")
    counts = printed2["counts"]
    _assert_verdict_stamp(code2, printed2, raw2, "ok", 0)
    uncovered2 = [item for item in printed2["findings"] if item["kind"] == "diff_uncovered"]
    assert len(uncovered2) == counts["diff_uncovered_count"] == 2
    assert counts["diff_uncovered_max"] == 2
    assert {(item["fails"], item["exit_code"]) for item in uncovered2} == {(False, None)}


# --- variations: config error, lane failure, crossing damping, dirty, action comment ----

def test_unparseable_crapkit_toml_prints_config_error_envelope_exit_3(measured: Path, capsys):
    (measured / "crapkit.toml").write_text("[crapkit\nbroken =\n", encoding="utf-8")

    code = main(["verify", "--json", "--repo", str(measured)])
    out, _ = capsys.readouterr()
    printed = json.loads(out)

    assert code == 3
    assert (printed["schema"], printed["status"], printed["exit"]) == (2, "error", 3)
    assert printed["error"]["kind"] == "config"
    assert "findings" not in printed
    outcome = payload.read_outcome(["verify", "--json"], out, code)
    assert (outcome.kind, outcome.failed, outcome.status, outcome.exit_code) == ("error", True, "error", 3)


def test_failed_lane_prints_error_envelope_exit_5(measured: Path, capsys):
    (measured / "fail_lane.py").write_text("import sys\nsys.exit(1)\n", encoding="utf-8")
    py = sys.executable.replace("\\", "/")
    toml = measured / "crapkit.toml"
    toml.write_text(
        toml.read_text(encoding="utf-8").replace(
            'command = "python -c pass"\n', f'command = "\\"{py}\\" fail_lane.py"\n', 1,
        ),
        encoding="utf-8",
    )

    code = main(["verify", "--json", "--repo", str(measured)])
    out, _ = capsys.readouterr()
    printed = json.loads(out)

    assert code == 5
    assert (printed["schema"], printed["status"], printed["exit"]) == (2, "error", 5)
    assert "error" in printed and "findings" not in printed
    outcome = payload.read_outcome(["verify", "--json"], out, code)
    assert (outcome.kind, outcome.failed, outcome.status, outcome.exit_code) == ("error", True, "error", 5)


def test_crossing_damping_drops_bouncing_crossing_on_baseline_or_fresh_commit(measured: Path, capsys):
    """An earlier trusted run of either commit measuring the function over its
    ceiling damps the crossing: one stderr line, no failing crossing item,
    and status stays ok at exit 0."""
    # Earlier trusted run on the baseline commit measures `band` over ceiling (12.0 > 6),
    # then a second trusted run on the same commit measures it under ceiling (3.0 <= 6),
    # which becomes the baseline.
    _write_unit_cov(measured, band=0)
    assert main(["coverage", "--reuse-artifacts", "--repo", str(measured)]) == 0
    _write_unit_cov(measured, band=2)
    assert main(["coverage", "--reuse-artifacts", "--repo", str(measured)]) == 0
    capsys.readouterr()

    # Now `band` bounces back over ceiling during verify.
    _write_unit_cov(measured, band=0)
    code, printed, raw, err = _run_verify(measured, capsys)

    _assert_verdict_stamp(code, printed, raw, "ok", 0)
    assert [item for item in printed["findings"] if item["kind"] == "crossing"] == []
    damped_lines = [line for line in err.splitlines() if "NO CROSSING" in line]
    assert len(damped_lines) == 1
    assert "a score that bounces is not a crossing" in damped_lines[0]


def test_crossing_damping_also_damps_when_earlier_trusted_run_is_on_fresh_commit(
    measured: Path, capsys,
):
    # Move HEAD to a fresh commit (touching web/ui.ts only, leaving band untouched).
    with open(measured / "web" / "ui.ts", "a", encoding="utf-8", newline="\n") as fh:
        fh.write("\n// note\n")
    commit_all(measured, "touch ui only")
    # Earlier trusted run on the fresh commit measured `band` over ceiling.
    _write_unit_cov(measured, band=0)
    assert main(["coverage", "--reuse-artifacts", "--repo", str(measured)]) == 0
    capsys.readouterr()

    # Comparing against baseline run 1 (where band was 3.0) damps the bounce.
    code, printed, raw, err = _run_verify(measured, capsys, "--baseline", "1")

    _assert_verdict_stamp(code, printed, raw, "ok", 0)
    assert [item for item in printed["findings"] if item["kind"] == "crossing"] == []
    damped_lines = [line for line in err.splitlines() if "NO CROSSING" in line]
    assert len(damped_lines) == 1
    assert "a score that bounces is not a crossing" in damped_lines[0]


def test_dirty_and_committed_failing_items_stamp_same_fail_status_and_exit(measured: Path, capsys):
    add_knotty(measured)
    dirty_code, dirty_doc, dirty_raw, _ = _run_verify(measured, capsys)

    _assert_verdict_stamp(dirty_code, dirty_doc, dirty_raw, "fail", 6)
    (dirty_item,) = [item for item in dirty_doc["findings"] if item["kind"] == "gate_violation"]
    assert dirty_item["dirty"] is True
    assert (dirty_doc["committed_findings"], dirty_doc["dirty_findings"]) == (0, 1)

    commit_all(measured, "commit knotty")
    clean_code, clean_doc, clean_raw, _ = _run_verify(measured, capsys, "--baseline", "1")

    _assert_verdict_stamp(clean_code, clean_doc, clean_raw, "fail", 6)
    (clean_item,) = [item for item in clean_doc["findings"] if item["kind"] == "gate_violation"]
    assert clean_item["dirty"] is False
    assert (clean_doc["committed_findings"], clean_doc["dirty_findings"]) == (1, 0)


def test_action_comment_reads_verify_fixture_as_status_fail_and_renders_readme_lines(tmp_path: Path):
    raw = (FIXTURES / "verify.json").read_text(encoding="utf-8")
    outcome = payload.read_outcome(["verify", "--json"], raw, 6)

    assert (outcome.kind, outcome.failed, outcome.status, outcome.exit_code) == ("payload", False, "fail", 6)

    out = tmp_path / "comment.md"
    _comment_builder().main([
        "--coverage", str(FIXTURES / "coverage.json"), "--coverage-exit", "0",
        "--verify", str(FIXTURES / "verify.json"), "--verify-exit", "6",
        "--worklist", str(FIXTURES / "worklist.json"),
        "--changed", str(FIXTURES / "changed.txt"), "--top", "5", "--out", str(out),
    ])
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    section = readme.split("## The GitHub Action\n", 1)[1]
    fence = re.search(r"```markdown\n(<!-- crapkit-action -->\n.*?)```", section, re.S)
    assert fence
    assert out.read_text(encoding="utf-8") == fence.group(1)


# --- accuracy check 1: model_verdict.py over all 128 subsets ----------------------------

_HAND_MAP = {
    "unreadable_name": ("claimed_names", UnreadableName("src/caf\udce9.py", "src")),
    "gate": ("gate_violations", GateViolation("src/a.py", "f( x )", 3, 9, 0.5, 84.0, "decompose",
                                              key_name="f( x )")),
    "unread": ("unread_files", Unread("src/b.ts", "src/b.ts:12: arrow refused")),
    "ratchet": ("ratchet_regressions", RatchetRegression("lib/m.py", "g( y )", 4.0, 9.0)),
    "crossing": ("crossings", Crossing("pkg/core.py", "band( x )", "band( x )", 3, 4.0, 13.2593,
                                       4, 0.25, 3, "py")),
    "failures": ("new_failures", "tests/t.py::test_a"),
    "diff_uncovered": ("uncovered_violations", UncoveredViolation("src/a.py", 7)),
}


def _hand_rows() -> list[dict[str, str]]:
    with (ROOT / "tests/accuracy/verdict_model/hand_exit.tsv").open(encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh, delimiter="\t"))


def _verdict_for(subset: frozenset[str]) -> Verdict:
    fields = {field: [entry] for name, (field, entry) in _HAND_MAP.items() if name in subset}
    return verify.settle_verdict(Verdict.passing()._replace(**fields))


def test_stamp_agrees_with_model_verdict_over_all_128_subsets():
    """model_verdict.py computes each subset's expected status and exit from its
    items, independent of crapkit; every one of the 128 subsets agrees."""
    rows = _hand_rows()
    assert len(rows) == 128
    baseline = {"id": 1, "commit": "a" * 40}

    for row in rows:
        subset = frozenset(name for name in _HAND_MAP if row[name] == "1")
        verdict = _verdict_for(subset)
        code = verify.exit_code(verdict)
        uncovered = [("src/a.py", 7)] if "diff_uncovered" in subset else []
        raw_result = verifying._verify_result(verdict, 2, baseline, "b" * 40, {}, uncovered,
                                              0 if uncovered else None, 0)
        doc = json.loads(json.dumps({**raw_result, **payload.stamp(["verify", "--json"], code, raised=False)}))

        expected_items = model.findings(subset)
        expected_exit = model.exit_code(subset)
        expected_status = "fail" if any(fails for _, fails, _ in expected_items) else "ok"

        assert doc["schema"] == 2
        assert doc["status"] == expected_status == row["status"], subset
        assert doc["exit"] == code == expected_exit == int(row["exit"]), subset
        assert _first_failing_exit(doc) == expected_exit, subset
        assert [(i["kind"], i["fails"], i["exit_code"]) for i in doc["findings"]] == expected_items, subset

        outcome = payload.read_outcome(["verify", "--json"], json.dumps(doc), code)
        assert (outcome.kind, outcome.failed, outcome.status, outcome.exit_code) == (
            "payload", False, expected_status, expected_exit), subset
        if "failures" not in subset:
            assert len(verify.sarif_results(verdict, uncovered)) == sum(1 for i in doc["findings"] if i["fails"])
