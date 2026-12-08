"""verify names the tests behind a rise in a lane's skip count, with their skip reasons.

A lane's JUnit report names every skipped test and its reason, and the results
record keeps all of them (`skipped_ids: [[id, message], ...]`, sorted by id,
each message cut to its first line of 200 characters). A portable baseline file
carries the ids alone without messages, and `coverage --json` leaves
`skipped_ids` out: `verify --json`'s `lanes.<name>.newly_skipped` is what an
agent acts on.
"""
from __future__ import annotations

import json
from pathlib import Path
import xml.etree.ElementTree as ET

import pytest

from cli_inproc_repo import commit_all, repo, seed_artifacts, template_repo  # noqa: F401

from crapkit import junitparse
from crapkit.cli import main
from crapkit.lane_results import LaneResults, portable_results, read_results
from crapkit.store import SnapshotStore
from crapkit.verify import parse_baseline_tsv

JUNIT = "junit.xml"


def _run(argv: list[str], root: Path, capsys) -> tuple[int, str, str]:
    code = main([*argv, "--repo", str(root)])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _escape_attr(text: str) -> str:
    return (text.replace("&", "&amp;").replace('"', "&quot;")
            .replace("<", "&lt;").replace(">", "&gt;").replace("\n", "&#10;"))


def _junit_xml(passed: int, skipped: list[tuple[str, str | None]],
               *, body_only: bool = False) -> str:
    cases = [f'<testcase classname="t" name="pass_{i:03d}"/>' for i in range(passed)]
    for name, reason in skipped:
        cls, _, test = name.partition("::") if "::" in name else ("t", "::", name)
        if reason is None:
            skip_el = "<skipped/>"
        elif body_only:
            skip_el = f"<skipped>{_escape_attr(reason)}</skipped>"
        else:
            skip_el = f'<skipped type="pytest.skip" message="{_escape_attr(reason)}"/>'
        cases.append(f'<testcase classname="{cls}" name="{test}">{skip_el}</testcase>')
    total = passed + len(skipped)
    return f'<testsuite name="unit" tests="{total}" skipped="{len(skipped)}">{"".join(cases)}</testsuite>'


def _setup_repo(root: Path, capsys, skipped: list[tuple[str, str | None]],
                *, passed: int = 5) -> dict:
    seed_artifacts(root)
    toml = root / "crapkit.toml"
    text = toml.read_text(encoding="utf-8")
    toml.write_text(
        text.replace('artifact = "coverage/unit.json"',
                     f'artifact = "coverage/unit.json"\nresults_artifact = "{JUNIT}"', 1),
        encoding="utf-8", newline="\n",
    )
    commit_all(root, "declare junit results_artifact")
    (root / JUNIT).write_text(_junit_xml(passed, skipped), encoding="utf-8")
    code, out, err = _run(["coverage", "--reuse-artifacts", "--json"], root, capsys)
    assert code == 0, out + err
    return json.loads(out)


# --- junitparse: single walk, first line cut at 200 chars ---------------------

def test_suite_summary_reads_skipped_ids_and_messages_in_one_walk(monkeypatch):
    long_msg = "x" * 240
    xml = _junit_xml(1, [
        ("t::z_last", f"line one\nline two\n{long_msg}"),
        ("t::a_long", long_msg),
        ("t::m_plain", "#x1B[31mneeds NETWORK=1#x1B[0m"),
        ("t::n_empty", None),
        ("t::n_empty", "filled on second occurrence"),
        ("t::n_empty", "later duplicate ignored"),
    ])
    parses: list[int] = []
    real = ET.fromstring
    monkeypatch.setattr(junitparse.ET, "fromstring", lambda raw: parses.append(1) or real(raw))

    failed, counts, skipped_ids = junitparse.suite_summary(xml, include_skipped=True)

    assert len(parses) == 1
    assert failed == set()
    assert counts == {"tests": 7, "skipped": 6}
    assert skipped_ids == [
        ["t::a_long", "x" * 200],
        ["t::m_plain", "needs NETWORK=1"],
        ["t::n_empty", "filled on second occurrence"],
        ["t::z_last", "line one"],
    ]


def test_suite_summary_reads_skip_body_when_message_attribute_is_absent():
    xml = _junit_xml(1, [("t::body_skip", "\n  first non-empty line\nsecond line")], body_only=True)

    _, counts, skipped_ids = junitparse.suite_summary(xml, include_skipped=True)

    assert counts == {"tests": 2, "skipped": 1}
    assert skipped_ids == [["t::body_skip", "first non-empty line"]]


# --- lane_results: parsing stored, portable, absent and malformed -------------

@pytest.mark.parametrize("prov, expected_skips", [
    ({"tests_total": 3, "tests_skipped": 1}, None),
    ({"tests_total": 3, "tests_skipped": 0, "skipped_ids": []}, ()),
    ({"tests_total": 3, "tests_skipped": 1, "skipped_ids": [["t::a", "why"]]}, (("t::a", "why"),)),
    ({"tests_total": 3, "tests_skipped": 1, "skipped_ids": ["t::a"]}, (("t::a", ""),)),
    ({"tests_total": 3, "tests_skipped": 1, "skipped_ids": "t::a"}, None),
    ({"tests_total": 3, "tests_skipped": 1, "skipped_ids": [1]}, None),
    ({"tests_total": 3, "tests_skipped": 1, "skipped_ids": [["t::a"]]}, None),
    ({"tests_total": 3, "tests_skipped": 1, "skipped_ids": [["t::a", 2]]}, None),
])
def test_read_results_parses_skipped_ids_or_none(prov, expected_skips):
    record = read_results(prov)

    assert isinstance(record, LaneResults)
    assert record.skipped_ids == expected_skips


def test_portable_results_keeps_skipped_ids_without_messages():
    run = {"kind": "coverage", "tool_versions": {"crapkit": "0.9.0"},
           "lanes": {"py": {"tests_total": 10, "tests_skipped": 2, "failures": [],
                            "skipped_ids": [["t::a", "needs NET"], ["t::b", ""]]}}}

    assert portable_results(run)["py"] == {
        "tests_total": 10, "tests_skipped": 2, "failures": [], "skipped_ids": ["t::a", "t::b"],
    }


# --- AC 1 & AC 6: baseline with 1 skip, fresh run with 3 skips ----------------

def test_verify_names_two_new_skips_in_warning_and_json_and_omits_from_coverage(repo, capsys):
    cov = _setup_repo(repo, capsys, [("t::s0", "already skipped")])
    assert "skipped_ids" not in cov["lanes"]["unit"]

    (repo / JUNIT).write_text(_junit_xml(5, [
        ("t::s0", "already skipped"),
        ("t::s2", None),
        ("t::s1", "needs NETWORK=1"),
    ]), encoding="utf-8")

    code, out, err = _run(["verify", "--reuse-artifacts", "--json"], repo, capsys)

    assert code == 0, out + err
    payload = json.loads(out)
    assert payload["lanes"]["unit"]["newly_skipped"] == [
        ["t::s1", "needs NETWORK=1"],
        ["t::s2", ""],
    ]
    assert payload["lanes"]["ui"]["newly_skipped"] is None
    lines = err.splitlines()
    assert "warning: lane 'unit' skips 2 more tests than the baseline; newly skipped:" in lines
    idx = lines.index("warning: lane 'unit' skips 2 more tests than the baseline; newly skipped:")
    assert lines[idx + 1:idx + 3] == [
        "  t::s1: needs NETWORK=1",
        "  t::s2",
    ]
    assert "t::s0" not in err


# --- AC 2: legacy baseline without skipped_ids --------------------------------

def test_legacy_baseline_without_skipped_ids_keeps_count_and_prints_null(repo, capsys):
    _setup_repo(repo, capsys, [("t::s0", "already skipped")])
    # Strip skipped_ids from the stored baseline run as a pre-0.9.0 run would look.
    store = SnapshotStore(repo / ".crapkit" / "crap.sqlite")
    try:
        baseline = store.list_runs()[-1]
        lanes = dict(baseline["lanes"])
        unit = dict(lanes["unit"])
        unit.pop("skipped_ids", None)
        lanes["unit"] = unit
        from crapkit.store import _deflate

        store._conn.execute("UPDATE runs SET lanes = ? WHERE id = ?",
                            (_deflate(json.dumps(lanes, sort_keys=True)), baseline["id"]))
        store._conn.commit()
    finally:
        store._conn.close()

    (repo / JUNIT).write_text(_junit_xml(5, [
        ("t::s0", "already skipped"),
        ("t::s1", "needs NETWORK=1"),
        ("t::s2", "windows only"),
    ]), encoding="utf-8")

    code, out, err = _run(["verify", "--reuse-artifacts", "--json"], repo, capsys)

    assert code == 0, out + err
    payload = json.loads(out)
    assert payload["lanes"]["unit"]["newly_skipped"] is None
    assert "warning: lane 'unit' skips 2 more tests than the baseline; the baseline holds no names" in err


# --- AC 3: 15 new skips -> first 10 by id order and "and 5 more" --------------

def test_fifteen_new_skips_show_first_ten_in_order_and_five_more(repo, capsys):
    _setup_repo(repo, capsys, [("t::base", "old")])
    fresh_new = [(f"t::n{i:02d}", f"reason {i:02d}") for i in range(15, 0, -1)]
    (repo / JUNIT).write_text(_junit_xml(5, [("t::base", "old"), *fresh_new]), encoding="utf-8")

    code, out, err = _run(["verify", "--reuse-artifacts", "--json"], repo, capsys)

    assert code == 0, out + err
    payload = json.loads(out)
    expected_all = [[f"t::n{i:02d}", f"reason {i:02d}"] for i in range(1, 16)]
    assert payload["lanes"]["unit"]["newly_skipped"] == expected_all
    lines = err.splitlines()
    header = "warning: lane 'unit' skips 15 more tests than the baseline; newly skipped (first 10):"
    assert header in lines
    idx = lines.index(header)
    assert lines[idx + 1:idx + 12] == [
        *(f"  t::n{i:02d}: reason {i:02d}" for i in range(1, 11)),
        "  and 5 more",
    ]


# --- AC 4: past 100 skips on both sides ---------------------------------------

def test_past_100_skips_on_both_sides_names_only_the_true_new_skips(repo, capsys):
    base_skips = [(f"t::b{i:03d}", f"base {i:03d}") for i in range(1, 151)]
    _setup_repo(repo, capsys, base_skips, passed=2)

    # First fresh run: b001..b150 + z998, z999 -> only z998 and z999 are new.
    fresh_one = [*base_skips, ("t::z998", "new 998"), ("t::z999", "new 999")]
    (repo / JUNIT).write_text(_junit_xml(2, fresh_one), encoding="utf-8")
    code, out, err = _run(["verify", "--reuse-artifacts", "--json"], repo, capsys)
    assert code == 0, out + err
    payload = json.loads(out)
    assert payload["lanes"]["unit"]["newly_skipped"] == [
        ["t::z998", "new 998"],
        ["t::z999", "new 999"],
    ]
    assert "t::z998: new 998" in err and "t::z999: new 999" in err
    assert "t::b001" not in err and "t::b150" not in err

    # Stored run keeps all 152 skipped ids, uncapped.
    store = SnapshotStore(repo / ".crapkit" / "crap.sqlite")
    try:
        stored_run = store.list_runs()[-1]
    finally:
        store._conn.close()
    assert len(stored_run["lanes"]["unit"]["skipped_ids"]) == 152

    # Second fresh run: b001 ran again; b002..b150 + y001 + z998 + z999 against run 1 (base_skips).
    fresh_two = [*base_skips[1:], ("t::y001", "new y"), ("t::z998", "new 998"), ("t::z999", "new 999")]
    (repo / JUNIT).write_text(_junit_xml(2, fresh_two), encoding="utf-8")
    code2, out2, err2 = _run(["verify", "--reuse-artifacts", "--baseline", "1", "--json"], repo, capsys)
    assert code2 == 0, out2 + err2
    payload2 = json.loads(out2)
    assert payload2["lanes"]["unit"]["newly_skipped"] == [
        ["t::y001", "new y"],
        ["t::z998", "new 998"],
        ["t::z999", "new 999"],
    ]
    assert "t::y001: new y" in err2 and "t::z998: new 998" in err2 and "t::z999: new 999" in err2
    assert "t::b001" not in err2


# --- AC 5: portable baseline (--emit-baseline and --baseline-tsv) -------------

def test_emitted_baseline_carries_ids_without_messages_and_baseline_tsv_names_new_skips(repo, capsys):
    _setup_repo(repo, capsys, [("t::s0", "baseline private reason")])
    baseline_path = repo / "baseline.tsv"

    code, out, err = _run(["verify", "--reuse-artifacts", "--emit-baseline", str(baseline_path),
                           "--json"], repo, capsys)
    assert code == 0, out + err
    assert json.loads(out)["lanes"]["unit"]["newly_skipped"] is None

    stamp = baseline_path.read_text(encoding="utf-8").splitlines()[0]
    assert "baseline private reason" not in stamp
    parsed = parse_baseline_tsv(baseline_path.read_text(encoding="utf-8"))
    assert parsed.lanes["unit"]["skipped_ids"] == ["t::s0"]

    (repo / JUNIT).write_text(_junit_xml(5, [
        ("t::s0", "baseline private reason"),
        ("t::s1", "fresh reason 1"),
        ("t::s2", "fresh reason 2"),
    ]), encoding="utf-8")

    code2, out2, err2 = _run(["verify", "--reuse-artifacts", "--baseline-tsv", str(baseline_path),
                              "--json"], repo, capsys)
    assert code2 == 0, out2 + err2
    payload2 = json.loads(out2)
    assert payload2["lanes"]["unit"]["newly_skipped"] == [
        ["t::s1", "fresh reason 1"],
        ["t::s2", "fresh reason 2"],
    ]
    assert "  t::s1: fresh reason 1" in err2
    assert "  t::s2: fresh reason 2" in err2
    assert "t::s0" not in err2


def test_emitted_zero_skip_baseline_still_names_new_skips_under_baseline_tsv(repo, capsys):
    _setup_repo(repo, capsys, [])
    baseline_path = repo / "baseline-zero.tsv"

    code, _, err = _run(["verify", "--reuse-artifacts", "--emit-baseline", str(baseline_path)],
                        repo, capsys)
    assert code == 0, err
    parsed = parse_baseline_tsv(baseline_path.read_text(encoding="utf-8"))
    assert "skipped_ids" not in parsed.lanes["unit"]

    (repo / JUNIT).write_text(_junit_xml(5, [("t::s1", "added skip")]), encoding="utf-8")
    code2, out2, err2 = _run(["verify", "--reuse-artifacts", "--baseline-tsv", str(baseline_path),
                              "--json"], repo, capsys)
    assert code2 == 0, out2 + err2
    assert json.loads(out2)["lanes"]["unit"]["newly_skipped"] == [["t::s1", "added skip"]]
    assert "  t::s1: added skip" in err2
