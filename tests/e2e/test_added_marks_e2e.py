"""End-to-end: verify, its JSON and the Action comment list marks added on this branch.

Covers the mission-5 probe (new ccn-8 `fresh(a, b)` seeded at 72.0), moves that
stay unlisted (signature edit carried and re-keyed by passing verify, `git mv`
followed by `ratchet prune`, `ratchet move --function`), a legacy function
seeded after an extension/scope change (`held_at_baseline: true`), a baseline
commit with no marks file, a renamed marks file, cp1252 and UTF-16 BOM baseline
revisions (past-revision decoding), a deleted/emptied marks file (committed
stand-in), and report-only behaviour (exit, ok and ratchet_changes unchanged).
"""
from __future__ import annotations

import codecs
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

from conftest import cli_runner, git_commit_all, git_init_repo

ROOT = Path(__file__).resolve().parents[2]
COMMENT_BUILDER = ROOT / "tools" / "action" / "comment.py"

run_cli = cli_runner(timeout=600, encoding="utf-8", errors="replace",
                     env_extra={"CRAPKIT_OVERRIDE_REASON": None})

CONFIG = """[crapkit]
target = 6
alert_command = "python -c \\"import sys; sys.stdin.read()\\""

[[scope]]
name = "calc"
paths = ["calc"]
languages = ["python"]

[exclude]
globs = ["tests/**"]

[[lane]]
name = "py"
command = "python -m pytest -p no:cacheprovider -p no:randomly --cov=calc --cov-branch --cov-report=json:.crapkit/cov/py.json --junitxml=.crapkit/cov/py.xml"
artifact = ".crapkit/cov/py.json"
results_artifact = ".crapkit/cov/py.xml"
parser = "coveragepy"
scopes = ["calc"]
env = { COVERAGE_PROCESS_CONFIG = "", COV_CORE_DATAFILE = "" }
"""

CC_ONLY_CONFIG = """[crapkit]
target = 6

[[scope]]
name = "calc"
paths = ["calc"]
languages = ["python"]
coverage_optional = true
"""

LEGACY = '''def legacy(x):
    if x == 1:
        return 1
    if x == 2:
        return 2
    if x == 3:
        return 3
    if x == 4:
        return 4
    if x == 5:
        return 5
    if x == 6:
        return 6
    if x == 7:
        return 7
    return 0
'''

FRESH = '''def fresh(a, b):
    if a == 1:
        return 1
    if a == 2:
        return 2
    if a == 3:
        return 3
    if a == 4:
        return 4
    if b == 1:
        return 5
    if b == 2:
        return 6
    if b == 3:
        return 7
    return 0
'''

OK_FN = "def ok(x):\n    return x + 1\n"
TESTS = "from calc.base import ok\n\ndef test_ok():\n    assert ok(1) == 2\n"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", "-c", "commit.gpgsign=false", *args],
        cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


def _load_comment():
    spec = importlib.util.spec_from_file_location("crapkit_action_comment_e2e", COMMENT_BUILDER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _init_measured_repo(repo: Path, files: dict[str, str], config: str = CONFIG, *,
                        seed_at_base: bool = True) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    for rel, text in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    (repo / "crapkit.toml").write_text(config, encoding="utf-8", newline="\n")
    (repo / ".gitignore").write_text(".crapkit/\n__pycache__/\n.coverage\n", encoding="utf-8", newline="\n")
    git_init_repo(repo)
    git_commit_all(repo, "base")
    res = run_cli(repo, "coverage")
    assert res.returncode == 0, res.stdout + res.stderr
    if seed_at_base:
        seeded = run_cli(repo, "ratchet", "seed")
        assert seeded.returncode == 0, seeded.stdout + seeded.stderr
        git_commit_all(repo, "seed baseline marks")
        res2 = run_cli(repo, "coverage")
        assert res2.returncode == 0, res2.stdout + res2.stderr


def _added_items(payload: dict) -> list[dict]:
    return [item for item in payload["findings"] if item["kind"] == "added_mark"]


def test_probe_fresh_ccn8_lists_same_set_in_text_json_and_comment(tmp_path):
    """Mission-5 probe: new ccn-8 `fresh(a, b)` committed with mark 72.0.
    verify prints MARKED ON THIS BRANCH with (new function), --json holds one
    added_mark item with held_at_baseline false and reason null, and comment
    labels its row (marked on this branch) beside legacy (accepted debt)."""
    repo = tmp_path / "probe"
    _init_measured_repo(repo, {
        "calc/__init__.py": "",
        "calc/base.py": OK_FN + "\n" + LEGACY,
        "tests/test_base.py": TESTS,
    })

    (repo / "calc" / "new.py").write_text(FRESH, encoding="utf-8", newline="\n")
    git_commit_all(repo, "add fresh")
    assert run_cli(repo, "coverage").returncode == 0
    assert run_cli(repo, "ratchet", "seed", "--reason", "spike, split in #12").returncode == 0
    git_commit_all(repo, "seed fresh")

    cov_res = run_cli(repo, "coverage", "--json")
    assert cov_res.returncode == 0, cov_res.stdout + cov_res.stderr
    wl_res = run_cli(repo, "worklist", "--json")
    assert wl_res.returncode == 0, wl_res.stdout + wl_res.stderr

    text = run_cli(repo, "verify", "--baseline", "2", "--no-tighten")
    as_json = run_cli(repo, "verify", "--baseline", "2", "--no-tighten", "--json")
    assert text.returncode == 0 and as_json.returncode == 0, text.stdout + text.stderr

    expected_line = '  MARKED ON THIS BRANCH  calc/new.py  fresh( a , b ) 72.0 (new function)  "spike, split in #12"'
    marked_lines = [line for line in text.stdout.splitlines() if "MARKED ON THIS BRANCH" in line]
    assert marked_lines == [expected_line], text.stdout

    payload = json.loads(as_json.stdout)
    assert payload["ok"] is True
    assert payload["ratchet_changes"] is None
    assert (payload["committed_findings"], payload["dirty_findings"]) == (0, 0)
    added = _added_items(payload)
    assert added == [{
        "kind": "added_mark", "fails": False, "exit_code": None, "overridable": False,
        "dirty": False, "rule": "marks added on this branch",
        "path": "calc/new.py", "long_name": "fresh( a , b )", "key_name": "fresh( a , b )",
        "mark": 72.0, "held_at_baseline": False, "reason": "spike, split in #12",
    }]

    from crapkit.payload import read_outcome
    comment = _load_comment()
    rendered = comment.body(
        read_outcome(["coverage", "--json"], cov_res.stdout, cov_res.returncode),
        read_outcome(["verify", "--json"], as_json.stdout, as_json.returncode),
        read_outcome(["worklist", "--json"], wl_res.stdout, wl_res.returncode),
        ["calc/new.py", "calc/base.py"], 10,
    )
    assert "- marks added on this branch: `calc/new.py` `fresh( a , b )`:" in rendered
    fresh_row = next(line for line in rendered.splitlines() if "`fresh( a , b )`" in line and line.startswith("|"))
    legacy_row = next(line for line in rendered.splitlines() if "`legacy( x )`" in line and line.startswith("|"))
    assert fresh_row.endswith("| decompose (marked on this branch) |"), fresh_row
    assert legacy_row.endswith("| decompose (accepted debt) |"), legacy_row


def test_moved_marks_are_not_listed_signature_carry_git_mv_and_ratchet_move(tmp_path):
    """A mark carried by a signature edit and re-keyed by passing verify, a
    mark that followed `git mv` via prune, and a mark re-keyed by `ratchet
    move --function` are none of them listed as added."""
    repo = tmp_path / "moves"
    _init_measured_repo(repo, {
        "calc/sig.py": LEGACY,
        "calc/mv.py": LEGACY.replace("def legacy(", "def moved("),
        "calc/explicit.py": LEGACY.replace("def legacy(", "def expl("),
    }, config=CC_ONLY_CONFIG)

    # 1. Signature edit carried and re-keyed by a passing verify
    (repo / "calc" / "sig.py").write_text(LEGACY.replace("def legacy(x):", "def legacy(x, y=0):"),
                                          encoding="utf-8", newline="\n")
    git_commit_all(repo, "edit signature")
    rekey_verify = run_cli(repo, "verify", "--baseline", "2")
    assert rekey_verify.returncode == 0, rekey_verify.stdout + rekey_verify.stderr
    assert "re-keyed" in rekey_verify.stdout
    git_commit_all(repo, "commit re-keyed mark")

    # 2. git mv followed by prune's rename walk
    _git(repo, "mv", "calc/mv.py", "calc/renamed.py")
    git_commit_all(repo, "rename file")
    assert run_cli(repo, "coverage").returncode == 0
    pruned = run_cli(repo, "ratchet", "prune")
    assert pruned.returncode == 0, pruned.stdout + pruned.stderr
    git_commit_all(repo, "prune moved mark")

    # 3. ratchet move --function
    (repo / "calc" / "explicit.py").write_text(
        LEGACY.replace("def legacy(x):", "def expl(x, extra=1):"),
        encoding="utf-8", newline="\n")
    moved_fn = run_cli(repo, "ratchet", "move", "--function", "calc/explicit.py",
                       "expl( x )", "expl( x , extra = 1 )")
    assert moved_fn.returncode == 0, moved_fn.stdout + moved_fn.stderr
    git_commit_all(repo, "explicit move --function")

    res = run_cli(repo, "verify", "--baseline", "2", "--no-tighten", "--json")
    assert res.returncode == 0, res.stdout + res.stderr
    payload = json.loads(res.stdout)
    assert _added_items(payload) == []


def test_legacy_function_seeded_after_scope_extension_change_lists_held_at_baseline(tmp_path):
    """Mission-2 case: a legacy file already existed at the baseline commit
    before a scope/extension exposed it; seeding it lists held_at_baseline true."""
    repo = tmp_path / "held"
    extra_fn = LEGACY.replace("def legacy(", "def old_extra(")
    _init_measured_repo(repo, {
        "calc/base.py": OK_FN,
        "extra/old.py": extra_fn,
    }, config=CC_ONLY_CONFIG)

    expanded = CC_ONLY_CONFIG + '\n[[scope]]\nname = "extra"\npaths = ["extra"]\nlanguages = ["python"]\ncoverage_optional = true\n'
    (repo / "crapkit.toml").write_text(expanded, encoding="utf-8", newline="\n")
    git_commit_all(repo, "expose extra scope")
    assert run_cli(repo, "coverage").returncode == 0
    assert run_cli(repo, "ratchet", "seed").returncode == 0
    git_commit_all(repo, "seed exposed legacy function")

    text = run_cli(repo, "verify", "--baseline", "2", "--no-tighten")
    as_json = run_cli(repo, "verify", "--baseline", "2", "--no-tighten", "--json")
    assert text.returncode == 0 and as_json.returncode == 0, text.stdout + text.stderr
    assert "  MARKED ON THIS BRANCH  extra/old.py  old_extra( x ) 8.0 (held at the baseline commit)" in text.stdout
    added = _added_items(json.loads(as_json.stdout))
    assert len(added) == 1
    assert (added[0]["path"], added[0]["key_name"], added[0]["held_at_baseline"], added[0]["reason"]) == (
        "extra/old.py", "old_extra( x )", True, None)


def test_baseline_without_marks_file_lists_every_current_mark(tmp_path):
    repo = tmp_path / "no_marks_at_base"
    _init_measured_repo(repo, {"calc/base.py": LEGACY}, config=CC_ONLY_CONFIG, seed_at_base=False)
    assert run_cli(repo, "ratchet", "seed").returncode == 0
    git_commit_all(repo, "first seed")

    res = run_cli(repo, "verify", "--baseline", "1", "--no-tighten", "--json")
    assert res.returncode == 0, res.stdout + res.stderr
    added = _added_items(json.loads(res.stdout))
    assert [(i["path"], i["key_name"], i["held_at_baseline"]) for i in added] == [
        ("calc/base.py", "legacy( x )", True)]


def test_renamed_marks_file_and_past_encodings_read_baseline_marks(tmp_path):
    """Marks file renamed since baseline is read at its old path; cp1252 and
    UTF-16 BOM baseline revisions read under the past-revision rule without refusal."""
    for encoding_case in ("renamed", "cp1252", "utf16"):
        repo = tmp_path / encoding_case
        old_marks = "old-marks.tsv" if encoding_case == "renamed" else "crapkit-ratchet.tsv"
        cfg = CC_ONLY_CONFIG.replace("[crapkit]\n", f'[crapkit]\nratchet_file = "{old_marks}"\n', 1)
        _init_measured_repo(repo, {"calc/base.py": LEGACY}, config=cfg)

        marks_path = repo / old_marks
        raw = marks_path.read_bytes()
        if encoding_case == "cp1252":
            marks_path.write_bytes(raw + b"calc/other.py\tcaf\xe9( n )\t9.0000\n")
            git_commit_all(repo, "cp1252 baseline")
            assert run_cli(repo, "coverage").returncode == 0
            base_id = "3"
            # Rewrite clean UTF-8 on HEAD plus a new mark
            marks_path.write_bytes(raw)
        elif encoding_case == "utf16":
            marks_path.write_bytes(codecs.BOM_UTF16_LE + raw.decode("utf-8").replace("\n", "\r\n").encode("utf-16-le"))
            git_commit_all(repo, "utf16 baseline")
            assert run_cli(repo, "coverage").returncode == 0
            base_id = "3"
        else:
            base_id = "2"
            _git(repo, "mv", old_marks, "crapkit-ratchet.tsv")
            (repo / "crapkit.toml").write_text(CC_ONLY_CONFIG, encoding="utf-8", newline="\n")
            git_commit_all(repo, "rename marks file")
            marks_path = repo / "crapkit-ratchet.tsv"

        (repo / "calc" / "new.py").write_text(FRESH, encoding="utf-8", newline="\n")
        git_commit_all(repo, "add fresh")
        assert run_cli(repo, "coverage").returncode == 0
        assert run_cli(repo, "ratchet", "seed", "--reason", f"{encoding_case} probe").returncode == 0
        git_commit_all(repo, "seed fresh")

        res = run_cli(repo, "verify", "--baseline", base_id, "--no-tighten", "--json")
        assert res.returncode == 0, f"{encoding_case}: {res.stdout}{res.stderr}"
        added = _added_items(json.loads(res.stdout))
        assert [(i["path"], i["key_name"], i["held_at_baseline"]) for i in added] == [
            ("calc/new.py", "fresh( a , b )", False)], encoding_case


@pytest.mark.parametrize("how", ["deleted", "emptied"])
def test_deleted_or_emptied_marks_file_lists_against_committed_stand_in(tmp_path, how):
    """Committed stand-in: a marks file deleted or emptied at HEAD still lists
    marks added since the baseline against the committed stand-in and does not crash."""
    repo = tmp_path / how
    _init_measured_repo(repo, {"calc/base.py": LEGACY}, config=CC_ONLY_CONFIG)

    (repo / "calc" / "new.py").write_text(FRESH, encoding="utf-8", newline="\n")
    git_commit_all(repo, "add fresh")
    assert run_cli(repo, "coverage").returncode == 0
    assert run_cli(repo, "ratchet", "seed", "--reason", f"{how} stand-in").returncode == 0
    git_commit_all(repo, "seed fresh")

    marks = repo / "crapkit-ratchet.tsv"
    if how == "deleted":
        marks.unlink()
    else:
        marks.write_text("", encoding="utf-8")
    git_commit_all(repo, f"{how} marks")

    res = run_cli(repo, "verify", "--baseline", "2", "--no-tighten", "--json")
    assert res.returncode == 0, res.stdout + res.stderr
    payload = json.loads(res.stdout)
    assert payload["ratchet_source"] == "committed"
    added = _added_items(payload)
    assert [(i["path"], i["key_name"], i["held_at_baseline"]) for i in added] == [
        ("calc/new.py", "fresh( a , b )", False)]
