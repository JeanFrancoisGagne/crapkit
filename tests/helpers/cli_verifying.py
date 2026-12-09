"""`verify`, `test-scoped` and `hook-precommit` driven in-process over a tmp repo.

verify assembles a verdict out of parts that were each unit-tested one layer down
— pick_baseline, unstable_marks, stamp_conflict, closable_claims, evaluate — and
the assembly itself was reached only from tests/e2e, at a process per case. That
left 33 of the file's 49 functions with no unit test at all, the exit-code map
included.

`main(argv)` is the same entry point `python -m crapkit` uses. Everything here is
asserted through it: exit code, stdout, stderr, and what the store and the marks
file hold afterwards.
"""
import json
import sys
from pathlib import Path

from cli_inproc_repo import (add_knotty, commit_all, git, istanbul,  # noqa: F401
                             repo, seed_artifacts, template_repo)
from stamps import running_in, single_number

import pytest

from crapkit import config
from crapkit.analyze import ANALYSIS_VERSIONS
from crapkit.cli.verifying import _verify_exit_code
from crapkit.cli import main
from crapkit.cli import verifying
from crapkit.invocation import _self
from crapkit.ratchet import MetricStamp, RatchetEntry, dump_ratchet, read_stamp
from crapkit.store import SnapshotStore
from crapkit.verify import GateViolation, RatchetRegression, Verdict, parse_baseline_tsv

MARKS = "crapkit-ratchet.tsv"


def run(argv: list[str], repo, capsys) -> tuple[int, str, str]:
    """The command at its public seam: exit code, stdout, stderr."""
    code = main([*argv, "--repo", str(repo)])
    out = capsys.readouterr()
    return code, out.out, out.err


def found(payload: dict, kind: str) -> list[dict]:
    """verify --json's findings items of one kind."""
    return [item for item in payload["findings"] if item["kind"] == kind]


def new_failure_ids(payload: dict) -> list[str]:
    """The test ids of verify --json's new_failure items."""
    return [item["test"] for item in found(payload, "new_failure")]


def store_of(repo) -> SnapshotStore:
    return SnapshotStore(repo / ".crapkit" / "crap.sqlite")


def head(repo) -> str:
    return git(repo, "rev-parse", "HEAD").strip()


def write_marks(repo, *entries: tuple[str, str, float], stamp: MetricStamp | None = None,
                key_version: int = 0) -> None:
    (repo / MARKS).write_text(
        dump_ratchet([RatchetEntry(*e) for e in entries], file_name=MARKS,
                     stamp=running_in(repo) if stamp is None else stamp, key_version=key_version),
        encoding="utf-8", newline="\n")


@pytest.fixture()
def baselined(repo, capsys):
    """A repo carrying one trusted coverage run at HEAD, which is what verify
    measures against."""
    seed_artifacts(repo)
    assert main(["coverage", "--reuse-artifacts", "--repo", str(repo)]) == 0
    capsys.readouterr()
    return repo


# --- the exit-code map --------------------------------------------------------
#
# Five codes, and their ORDER is the contract: a caller reading exit 8 has to be
# able to conclude there was no gate violation and no regression.

def verdict(**kw) -> Verdict:
    return Verdict(**{"ok": False, "gate_violations": [], "ratchet_regressions": [],
                      "new_failures": [], "dirty_failures": [], **kw})


GATE = GateViolation("src/a.ts", "f ( x )", 3, 9, 0.5, 84.0, "decompose")
ROSE = RatchetRegression("src/a.ts", "g ( y )", 4.0, 9.0)












# --- which run the verdict is measured against --------------------------------















# --- the portable baseline file -----------------------------------------------



@pytest.fixture()
def failing_record(repo, capsys):
    """A trusted run whose one test fails, written out as .crapkit/base.tsv by
    a verify that measured against it."""
    seed_artifacts(repo)
    _junit(repo, failing=True)
    _results_artifact(repo)
    assert main(["coverage", "--reuse-artifacts", "--repo", str(repo)]) == 0
    capsys.readouterr()
    code, _, _ = run(["verify", "--reuse-artifacts", "--emit-baseline", ".crapkit/base.tsv"],
                     repo, capsys)
    assert code == 0
    return repo




def _drop_results_field(record) -> None:
    """The record as crapkit 0.8.0 and older wrote it: a stamp with no results=."""
    stamp, _, body = record.read_bytes().decode("utf-8").partition("\n")
    kept = " ".join(part for part in stamp.split(" ") if not part.startswith("results="))
    record.write_bytes(f"{kept}\n{body}".encode("utf-8"))


def _named_failures(record: bytes) -> list[str]:
    lanes = parse_baseline_tsv(record.decode("utf-8")).lanes
    return [test for lane in lanes.values() for test in lane.get("failures", [])]












# --- --base, and the run that has to sit behind the fork point ----------------





# --- the verdict --------------------------------------------------------------









def _knotty(repo):
    add_knotty(repo)
    return repo


# --- the files verify judged, by name -----------------------------------------
#
# "(1 changed files)" named nothing, so a reader could not check what verify
# judged, and a new file nobody added read as "(0 changed files)".















# --- the content record a verify run leaves ------------------------------------
#
# next-item, brief and worklist count `scored_changes` against the latest run's
# record of what each scored file held, and after a commit the latest run is
# often a verify. The record lives in the store (`write_run(sources=)`, read back
# through `run_sources`); verify passes its run's `sources` to that write.



def _documented_verify_keys() -> set[str]:
    """The top-level keys of the `crapkit verify --json` sample in docs/agent-json.md."""
    page = (Path(__file__).resolve().parents[2] / "docs" / "agent-json.md").read_text(
        encoding="utf-8")
    sample = page.split("$ crapkit verify --json", 1)[1].split("```json", 1)[1]
    return set(json.loads(sample.split("```", 1)[0]))
















# --- the marks file: the stamp guard, the tighten, and what holds it ----------



def _cut_after(text: str, line_start: str) -> str:
    """`text` cut off right after `line_start`, as a write stopped mid-line leaves it."""
    return text[:text.index(line_start) + len(line_start)]


def _respelled(text: str, line_start: str, rest: str) -> str:
    """`text` with the rest of the line that opens with `line_start` replaced."""
    return "\n".join(line_start + rest if line.startswith(line_start) else line
                     for line in text.split("\n"))


# A per-scope marks file whose stamp lines a cut write or a hand edit left
# unreadable, and the complaint seed and prune refuse it with.
UNREADABLE_STAMP_LINES = {
    "cut-scope-line": (lambda text: _cut_after(text, "#scope\tsrc\t"),
                       "ratchet line 3 has an unreadable scope stamp: '#scope\\tsrc\\t'"),
    "garbage-scope-line": (lambda text: _respelled(text, "#scope\tsrc\t", "analysis typescript=thirteen"),
                           "ratchet line 3 has an unreadable scope stamp: "
                           "'#scope\\tsrc\\tanalysis typescript=thirteen'"),
    "cut-first-line": (lambda text: _respelled(text, "# crapkit-stamp=2 ", "liz"),
                       "ratchet line 3 is a scope stamp, but line 1 stamps the file [crapkit-stamp=2 liz]; "
                       "a marks file holds one stamp form, single-number or per scope"),
}










def _commit_marks(repo, crap: float) -> str:
    write_marks(repo, ("src/app.ts", "plain ( x )", crap))
    commit_all(repo, f"a {crap} mark on plain")
    return head(repo)


@pytest.fixture(params=["seeded-before-the-baseline", "seeded-after-the-baseline"])
def committed_marks(request, repo, capsys):
    """A trusted coverage run and a committed 0.1 mark on plain, which scores 2.5,
    so a verify that reads the mark exits 7. Seeding usually follows the run it
    reads, so the marks commit often comes after the baseline's. Returns the
    repo and the commit holding the marks."""
    seed_artifacts(repo)
    first = request.param == "seeded-before-the-baseline"
    marked = _commit_marks(repo, 0.1) if first else None
    assert main(["coverage", "--reuse-artifacts", "--repo", str(repo)]) == 0
    capsys.readouterr()
    return repo, marked or _commit_marks(repo, 0.1)


def _lose_marks(repo, form: str) -> None:
    marks = repo / MARKS
    if form.startswith("emptied"):
        marks.write_bytes(b"")
    elif form == "blank-lines":
        marks.write_bytes(b"\n\r\n  \n")
    else:
        marks.unlink()
    if form.endswith("-in-commit"):
        commit_all(repo, "lose the marks file")






RECEIPT_KEYS = ("ratchet_sha256", "ratchet_source", "ratchet_source_commit",
                "ratchet_source_sha256")










# --- what else a verdict settles ---------------------------------------------



















# --- what verify refuses to conclude on --------------------------------------









# The rerun's own report is the only proof a failure was a flake. Each of these
# leaves no report that proves it, so nothing it names may leave the verdict.
_RERUNS_WITH_NO_RESULT = {
    "writes-nothing": "pass\n",
    "deletes-the-junit": "import os\nos.remove('junit.xml')\n",
    "writes-malformed-xml": ("import pathlib\n"
                             "pathlib.Path('junit.xml').write_text('<testsuite><testcase')\n"),
    "writes-an-unfinished-run": (
        "import pathlib\n"
        "pathlib.Path('junit.xml').write_text('<testsuites><testsuite tests=\"1\">"
        "<testcase classname=\"src/app.test.ts\" name=\"renders\"/></testsuite>"
        "<error message=\"worker &apos;gw0&apos; crashed while running "
        "&apos;src/app.test.ts::renders&apos;\"/></testsuites>')\n"),
    "exits-3": "import sys\nsys.exit(3)\n",
}




def _junit(repo, *, failing: bool, skipped: bool = False) -> None:
    body = '<failure message="boom">trace</failure>' if failing else ""
    extra = ('<testcase classname="src/app.test.ts" name="later"><skipped/></testcase>'
             if skipped else "")
    (repo / "junit.xml").write_text(
        f'<testsuite tests="{2 if skipped else 1}" failures="{int(failing)}">'
        f'<testcase classname="src/app.test.ts" name="renders">{body}</testcase>'
        f"{extra}</testsuite>", encoding="utf-8")


def _results_artifact(repo, retest: bool = False) -> None:
    """Give the `unit` lane a junit report, and optionally a retest command."""
    line = 'artifact = "coverage/unit.json"\nresults_artifact = "junit.xml"'
    if retest:
        line += '\nretest_command = "python repair.py {tests}"'
    text = (repo / "crapkit.toml").read_text(encoding="utf-8")
    (repo / "crapkit.toml").write_text(
        text.replace('artifact = "coverage/unit.json"', line), encoding="utf-8")


# --- test-scoped: routing changed files to their scope's own suite ------------















# --- hook-precommit: the staged-blob gate ------------------------------------

def stage(repo, *paths: str) -> None:
    git(repo, "add", *paths)


















CC_ONLY_SCOPE = """
[[scope]]
name = "cc"
paths = ["cc"]
languages = ["typescript"]
coverage_optional = true
"""




# --- the receipt is spelled for the shell that ran the hook --------------------
#
# `unset` is a POSIX builtin. Printed on Windows it errors, the variable stays
# set, and the next commit is granted a full override for a brand new violating
# function with nobody typing a reason.







# --- verify says what it did: the refused override and the marks file --------
#
# 0.5.0 item 3. A refused --override used to be exit 6 with no line naming why,
# and a green run rewrote the marks file on every pass, creating one to hold
# zero marks in a clean checkout and leaving a dirty one with nothing on the OK
# line to say what moved.

REFUSED_REGRESSION = ("override refused: 1 ratchet regression (src/app.ts plain ( x ) "
                      "0.1 -> 2.5) never qualifies for an override; "
                      "raise the mark by hand and commit it")
REFUSED_FAILURE = ("override refused: 1 new test failure (src/app.test.ts::renders) "
                   "never qualifies for an override; fix the failing test first")












@pytest.fixture()
def marked_debt(repo, capsys):
    """A baseline whose committed tree holds `knotty` (ccn 8, half covered, CRAP
    16): a marked function still over the ceiling, so a mark on it has room to
    tighten while a mark on `plain` (CRAP 2.5) has only room to drop."""
    add_knotty(repo)
    commit_all(repo, "add knotty")
    seed_artifacts(repo)
    assert main(["coverage", "--reuse-artifacts", "--repo", str(repo)]) == 0
    capsys.readouterr()
    return repo






# A mark recorded before knotty's signature changed: it carries to `knotty ( n )`.
CARRIED_MARK = ("src/app.ts", "knotty ( n , m )", 100.0)
















def _crlf_marks(repo, *entries: tuple[str, str, float]) -> bytes:
    """The marks file as a Windows checkout under core.autocrlf=true holds it."""
    data = dump_ratchet([RatchetEntry(*e) for e in entries], stamp=running_in(repo), key_version=1,
                        file_name=MARKS).replace("\n", "\r\n").encode("utf-8")
    (repo / MARKS).write_bytes(data)
    return data










# --- standing debt no mark covers ---------------------------------------------
#
# Legacy debt is trend, not a blocker, until touched (test_verify.py). What that
# leaves is a function over its ceiling with no mark: the gate never looks at it
# and the ratchet has nothing to compare, so coverage rot on it passes unseen.
# A header-only marks file cannot say whether seed ran. verify counts it.

def _standing_debt(repo, capsys):
    """knotty committed BEFORE the baseline: over the ceiling, untouched by the
    diff verify will judge, and no marks file in sight."""
    add_knotty(repo)
    commit_all(repo, "knotty lands before the baseline")
    seed_artifacts(repo)
    assert main(["coverage", "--reuse-artifacts", "--repo", str(repo)]) == 0
    capsys.readouterr()
    return repo













