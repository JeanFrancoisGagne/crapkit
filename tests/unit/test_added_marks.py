"""verify.added_marks: the marks a branch added since its baseline commit.

One table over verify.added_marks(baseline_marks, judged_marks, moves, held):
each judged mark the baseline commit's marks lack after replaying moves in order
becomes one AddedMark, naming whether the baseline commit's tree already held
the function. A mark that only moved (signature re-key, path move, chained move)
is not listed; a mark added after the baseline and then moved stays listed; a
baseline mark moved away frees its old key so a brand-new mark under that old
key is listed. The listing is report-only and never changes exit, ok or dirty
counts; in a shallow clone lacking the baseline commit, verifying._added_marks
names the commit and gitio's shallow fix on stderr and lists no added marks.
"""
from __future__ import annotations

import subprocess
from itertools import product
from pathlib import Path

import pytest

from crapkit import gitio, verify
from crapkit.cli import verifying
from crapkit.marks_history import Move
from crapkit.ratchet import KEY_VERSION, RatchetEntry, dump_ratchet
from crapkit.ratchetfile import RatchetFile
from crapkit.verify import AddedMark, Verdict
from stamps import FIXED

A = ("calc/a.py", "alpha( x )")
A_NEW = ("calc/a.py", "alpha( x , y )")
A_MOVED = ("calc/moved.py", "alpha( x , y )")
B = ("calc/b.py", "beta( n )")
B_MOVED = ("calc/moved.py", "beta( n )")
FRESH = ("calc/new.py", "fresh( a , b )")
TWIN = ("calc/twin.py", "dup( x )#2")
X = ("calc/x.py", "temp( n )")
X_NEW = ("calc/x.py", "temp( n , m )")


def mv(old: tuple[str, str], new: tuple[str, str]) -> Move:
    return Move("c" * 40, 1000, new[0], old, new)


# (baseline_marks, judged_marks, moves, held, expected AddedMarks)
CASES = [
    pytest.param(
        None, {FRESH: 72.0}, [], set(),
        [AddedMark("calc/new.py", "fresh( a , b )", "fresh( a , b )", 72.0, False)],
        id="no-baseline-marks-lists-every-judged-mark",
    ),
    pytest.param(
        {A: 30.0}, {A: 25.0}, [], {A},
        [],
        id="tightened-baseline-mark-is-not-added",
    ),
    pytest.param(
        {A: 30.0}, {A: 30.0, FRESH: 72.0}, [], {A},
        [AddedMark("calc/new.py", "fresh( a , b )", "fresh( a , b )", 72.0, False)],
        id="new-function-marked-on-branch",
    ),
    pytest.param(
        {A: 30.0}, {A: 30.0, B: 42.0}, [], {A, B},
        [AddedMark("calc/b.py", "beta( n )", "beta( n )", 42.0, True)],
        id="held-function-seeded-after-baseline",
    ),
    pytest.param(
        {A: 30.0}, {A_NEW: 30.0}, [mv(A, A_NEW)], {A},
        [],
        id="signature-rekey-move-is-not-added",
    ),
    pytest.param(
        {B: 42.0}, {B_MOVED: 42.0}, [mv(B, B_MOVED)], {B},
        [],
        id="path-move-is-not-added",
    ),
    pytest.param(
        {A: 30.0}, {A_MOVED: 30.0}, [mv(A, A_NEW), mv(A_NEW, A_MOVED)], {A},
        [],
        id="chained-rekey-then-path-move-is-not-added",
    ),
    pytest.param(
        {A: 30.0}, {A: 15.0, A_NEW: 30.0}, [mv(A, A_NEW)], {A},
        [AddedMark("calc/a.py", "alpha( x )", "alpha( x )", 15.0, True)],
        id="new-mark-reusing-key-that-moved-away-is-added",
    ),
    pytest.param(
        {}, {X_NEW: 20.0}, [mv(X, X_NEW)], set(),
        [AddedMark("calc/x.py", "temp( n , m )", "temp( n , m )", 20.0, False)],
        id="branch-added-mark-that-later-moved-stays-added",
    ),
    pytest.param(
        {}, {TWIN: 18.5}, [], {TWIN},
        [AddedMark("calc/twin.py", "dup( x )", "dup( x )#2", 18.5, True)],
        id="twin-ordinal-splits-long-name-from-key-name",
    ),
    pytest.param(
        {A: 30.0}, {}, [], {A},
        [],
        id="repaid-all-marks-lists-nothing",
    ),
]


@pytest.mark.parametrize("baseline, judged, moves, held, expected", CASES)
def test_added_marks_table(baseline, judged, moves, held, expected):
    assert verify.added_marks(baseline, judged, moves, held) == expected


def test_added_marks_sorts_by_path_then_key_name_and_marks_dirty_from_file():
    found = verify.added_marks(
        None,
        {FRESH: 72.0, A: 12.0, TWIN: 18.5},
        [],
        {A},
        dirty={"calc/new.py"},
    )

    assert found == [
        AddedMark("calc/a.py", "alpha( x )", "alpha( x )", 12.0, True, None, False),
        AddedMark("calc/new.py", "fresh( a , b )", "fresh( a , b )", 72.0, False, None, True),
        AddedMark("calc/twin.py", "dup( x )", "dup( x )#2", 18.5, False, None, False),
    ]


def test_added_marks_accepts_ratchet_entries_and_mark_index():
    from crapkit.keys import MarkIndex

    entries = [RatchetEntry("calc/new.py", "fresh( a , b )", 72.0)]
    expected = [AddedMark("calc/new.py", "fresh( a , b )", "fresh( a , b )", 72.0, False)]

    assert verify.added_marks({}, entries, [], set()) == expected
    assert verify.added_marks({}, MarkIndex(entries), [], set()) == expected


def test_added_mark_is_report_only_beside_every_failing_kind_subset():
    from test_finding_kinds import ORDER, holding

    added = AddedMark("calc/new.py", "fresh( a , b )", "fresh( a , b )", 72.0, False, None, True)
    for bits in product((0, 1), repeat=3):
        picked = [kind for kind, on in zip(ORDER[:3], bits) if on]
        without = holding(*picked)
        with_added = verify.settle_verdict(without._replace(added_marks=(added,)))
        assert verify.exit_code(with_added) == verify.exit_code(without)
        assert with_added.ok is without.ok
        assert verify.dirty_counts(with_added) == verify.dirty_counts(without)
        assert verify.override_grants(with_added) == verify.override_grants(without)
        assert verify.override_refusal(with_added) == verify.override_refusal(without)
        assert verify.sarif_results(with_added) == verify.sarif_results(without)


def test_added_marks_in_shallow_clone_warns_and_returns_empty(tmp_path, capsys):
    """A shallow clone that lacks the baseline commit prints one line naming
    the missing commit and gitio's shallow fix, lists no added marks, and does
    not raise."""
    src = tmp_path / "src"
    src.mkdir()
    def run_git(cwd: Path, *args: str) -> str:
        return subprocess.run(
            ["git", "-c", "user.email=t@t", "-c", "user.name=t", "-c", "commit.gpgsign=false",
             *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()

    run_git(src, "init", "-q", "-b", "main")
    (src / "README").write_text("base\n", encoding="utf-8")
    run_git(src, "add", "-A")
    run_git(src, "commit", "-q", "-m", "base")
    base = run_git(src, "rev-parse", "HEAD")

    marks_text = dump_ratchet([RatchetEntry("calc/new.py", "fresh( a , b )", 72.0)],
                              stamp=FIXED, key_version=KEY_VERSION, file_name="crapkit-ratchet.tsv")
    (src / "crapkit-ratchet.tsv").write_text(marks_text, encoding="utf-8")
    run_git(src, "add", "-A")
    run_git(src, "commit", "-q", "-m", "mark")

    shallow = tmp_path / "shallow"
    run_git(tmp_path, "clone", "-q", "--depth", "1", src.as_uri(), str(shallow))
    saved = RatchetFile.read(shallow / "crapkit-ratchet.tsv")
    judged = verifying._JudgedMarks(saved, None)

    found = verifying._added_marks(shallow, base, "crapkit-ratchet.tsv", judged, set())

    err = capsys.readouterr().err
    lines = [line for line in err.splitlines() if line.strip()]
    assert found == ()
    assert len(lines) == 1, err
    assert base[:11] in lines[0]
    assert gitio.shallow_fix(shallow) in lines[0]
    assert lines[0].count("--unshallow") == 1


def test_added_marks_matches_accuracy_hand_table():
    import csv

    hand_path = Path(__file__).resolve().parents[1] / "accuracy" / "history_oracles" / "hand_added_marks.tsv"
    with hand_path.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle, delimiter="\t", quoting=csv.QUOTE_NONE))
    assert rows
    for row in rows:
        base = {} if row["baseline"] == "-" else {
            tuple(e.rsplit("=", 1)[0].split("::", 1)): float(e.rsplit("=", 1)[1])
            for e in row["baseline"].split(";")}
        curr = {} if row["current"] == "-" else {
            tuple(e.rsplit("=", 1)[0].split("::", 1)): float(e.rsplit("=", 1)[1])
            for e in row["current"].split(";")}
        moved = [] if row["moves"] == "-" else [
            (tuple(p.split("->", 1)[0].split("::", 1)), tuple(p.split("->", 1)[1].split("::", 1)))
            for p in row["moves"].split(";")]
        expected = set() if row["expected"] == "-" else {
            tuple(k.split("::", 1)) for k in row["expected"].split(";")}
        found = {(m.path, m.key_name) for m in verify.added_marks(base, curr, moved, ())}
        assert found == expected, row["case"]
