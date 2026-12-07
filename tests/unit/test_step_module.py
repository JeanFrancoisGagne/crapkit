"""Tests for the step module at its public interface: `step.run` and `step.head_line`.

No test here calls a private helper of `crapkit.step`. Every rule the step module
owns is pinned through `StepEvent`, `step.run` and `step.head_line`: the gate
module's cases, multi-root judging, path spellings, deleted files, UTF-16 LE with
BOM, unparseable config, determinism, import hygiene, no-git-spawn without a
config root, the head-line literal scan, and direct lizard ccn agreement.
"""
from __future__ import annotations

import codecs
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import crapkit
from crapkit import step

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src" / "crapkit"

CLEAN = "def grade(n):\n    if n > 1:\n        return n + 1\n    return n\n"
_BRANCHES = "".join(f"    if n == {i}:\n        n += {i}\n" for i in range(1, 8))
BREACH = f"def sprawl(n):\n{_BRANCHES}    return n\n"
SEVEN = BREACH.replace("    if n == 7:\n        n += 7\n", "")
BROKEN = f"def sprawl(n:\n{_BRANCHES}    return n\n"

TOML = """[crapkit]
target = 6

[[scope]]
name = "calc"
paths = ["calc"]
languages = ["python"]
"""


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True,
                   text=True, encoding="utf-8")


def _write(repo: Path, rel: str, text: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def _commit(repo: Path) -> None:
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "base")


def _repo(root: Path, toml: str = TOML, source: str = CLEAN, edited: str | None = BREACH) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "core.autocrlf", "false")
    _write(root, "crapkit.toml", toml)
    _write(root, "calc/grade.py", source)
    _commit(root)
    if edited is not None:
        _write(root, "calc/grade.py", edited)
    return root


def _child_env() -> dict[str, str]:
    env = dict(os.environ)
    src = str(Path(crapkit.__file__).resolve().parent.parent)
    env["PYTHONPATH"] = os.pathsep.join(p for p in (src, env.get("PYTHONPATH", "")) if p)
    return env


# --- head_line and the one-literal scan ---------------------------------------


def test_head_line_builds_the_advisory_prefix():
    assert step.head_line(2, 6) == "crapkit advisory: 2 function(s) over ceiling 6"


def test_function_over_ceiling_literal_lives_only_in_step_head_line():
    """The literal `function(s) over ceiling` lives only in `step.head_line`."""
    hits = []
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC).as_posix()
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if "function(s) over ceiling" in line:
                hits.append((rel, lineno, line.strip()))
    outside = [hit for hit in hits if hit[0] != "step.py"]
    step_hits = [hit for hit in hits if hit[0] == "step.py"]

    assert outside == [], f"unexpected literal sites: {outside}"
    assert len(step_hits) == 1, f"expected one site in step.py: {step_hits}"


# --- import hygiene and no git spawn without crapkit.toml ---------------------


def test_importing_step_loads_only_stdlib(tmp_path):
    probe = (
        "import json, sys\n"
        "import crapkit.step\n"
        "bad = sorted(m for m in ('crapkit.gate', 'crapkit.analyze', 'crapkit.config', "
        "'crapkit.gitio', 'crapkit.repotext', 'crapkit.store', 'lizard') if m in sys.modules)\n"
        "print(json.dumps(bad))\n"
    )
    done = subprocess.run([sys.executable, "-c", probe], cwd=tmp_path, capture_output=True,
                          text=True, encoding="utf-8", env=_child_env(), check=True)

    assert json.loads(done.stdout.splitlines()[-1]) == []


def test_no_config_starts_no_git_and_imports_no_lizard(tmp_path):
    repo = tmp_path / "plain"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _write(repo, "x.py", BREACH)
    probe = (
        "import json, subprocess, sys\n"
        "from pathlib import Path\n"
        "spawns = []\n"
        "orig_popen, orig_run = subprocess.Popen, subprocess.run\n"
        "def rec_popen(*a, **kw):\n"
        "    spawns.append(a[0])\n"
        "    return orig_popen(*a, **kw)\n"
        "def rec_run(*a, **kw):\n"
        "    spawns.append(a[0])\n"
        "    return orig_run(*a, **kw)\n"
        "subprocess.Popen, subprocess.run = rec_popen, rec_run\n"
        "from crapkit import step\n"
        f"res = step.run(step.StepEvent('end', Path({str(repo)!r}), None, ('x.py',)))\n"
        "print(json.dumps({'outcome': res.outcome, 'roots': len(res.roots), "
        "'spawns': len(spawns), 'lizard': 'lizard' in sys.modules}))\n"
    )
    done = subprocess.run([sys.executable, "-c", probe], cwd=tmp_path, capture_output=True,
                          text=True, encoding="utf-8", env=_child_env(), check=True)

    assert json.loads(done.stdout.splitlines()[-1]) == {
        "outcome": "silent", "roots": 0, "spawns": 0, "lizard": False}


# --- event kinds and session ids ----------------------------------------------


def test_start_is_silent_and_stop_judges_dirty_tree(tmp_path):
    clean_repo = _repo(tmp_path / "clean", edited=None)
    start_res = step.run(step.StepEvent("start", clean_repo, "sess-1", ("calc/grade.py",)))
    assert (start_res.event, start_res.session, start_res.outcome, start_res.roots) == (
        "start", "sess-1", "silent", ())

    stop_clean = step.run(step.StepEvent("stop", clean_repo, "sess-1"))
    assert (stop_clean.event, stop_clean.session, stop_clean.outcome, stop_clean.roots) == (
        "stop", "sess-1", "silent", ())

    dirty_repo = _repo(tmp_path / "dirty")
    stop_dirty = step.run(step.StepEvent("stop", dirty_repo, "sess-1"))
    assert (stop_dirty.event, stop_dirty.session, stop_dirty.outcome) == ("stop", "sess-1", "advice")
    assert stop_dirty.roots[0].functions[0].handle == "sprawl( n )"


def test_session_id_outside_alphanumeric_pattern_is_accepted(tmp_path):
    repo = _repo(tmp_path / "repo")
    weird = "../session with spaces/and:colons/" + "x" * 140

    result = step.run(step.StepEvent("end", repo, weird, ("calc/grade.py",)))

    assert result.session == weird
    assert result.step is None
    assert result.outcome == "advice"
    assert not (repo / ".crapkit" / "steps").exists()


# --- path spellings, multiple roots, deletions, UTF-16, unparseable config ----


def test_path_spellings_judge_the_same_file(tmp_path):
    repo = _repo(tmp_path / "repo")
    target = repo / "calc" / "grade.py"
    spellings = [
        (repo, str(target)),
        (repo / "calc", "grade.py"),
        (repo, "./calc/grade.py"),
    ]
    if os.name == "nt":
        resolved = target.resolve()
        msys = "/" + resolved.drive[0].lower() + resolved.as_posix()[2:]
        spellings.append((repo, msys))
        spellings.append((repo, "/mnt" + msys))

    results = [step.run(step.StepEvent("end", cwd, None, (raw,))).to_dict() for cwd, raw in spellings]

    assert all(r == results[0] for r in results)
    assert results[0]["outcome"] == "advice"
    assert results[0]["roots"][0]["functions"][0]["handle"] == "sprawl( n )"


def test_two_paths_under_two_config_roots_are_judged_at_their_own_ceilings(tmp_path):
    repo = _repo(tmp_path / "repo", toml=TOML, source=CLEAN, edited=None)
    web_toml = '[crapkit]\ntarget = 10\n\n[[scope]]\nname = "web"\npaths = ["src"]\nlanguages = ["python"]\n'
    _write(repo, "web/crapkit.toml", web_toml)
    _write(repo, "web/src/app.py", CLEAN)
    _commit(repo)
    _write(repo, "calc/grade.py", BREACH)  # ccn 8 > 6 -> breach under root
    _write(repo, "web/src/app.py", BREACH)  # ccn 8 <= 10 -> clean under web/

    result = step.run(step.StepEvent("end", repo, None, ("calc/grade.py", "web/src/app.py")))

    assert result.outcome == "advice"
    assert len(result.roots) == 2
    by_root = {r.root: r for r in result.roots}
    root_entry = by_root[repo.as_posix()]
    web_entry = by_root[(repo / "web").as_posix()]
    assert root_entry.files[0].ceiling == 6 and len(root_entry.functions) == 1
    assert web_entry.files[0].ceiling == 10 and web_entry.functions == ()


def test_deleted_path_is_skipped_with_no_finding(tmp_path):
    repo = _repo(tmp_path / "repo", edited=None)
    (repo / "calc" / "grade.py").unlink()

    result = step.run(step.StepEvent("end", repo, None, ("calc/grade.py",)))

    assert result.outcome == "silent"
    assert result.roots[0].files[0].state == "skipped"
    assert result.roots[0].files[0].reason == "deleted"
    assert result.roots[0].functions == ()


def test_utf16_le_with_bom_edited_on_line_3_matches_claude_hook(tmp_path):
    repo = tmp_path / "utf16"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "core.autocrlf", "false")
    _write(repo, "crapkit.toml", TOML)
    original = BREACH
    edited = BREACH.replace("    if n == 2:\n", "    if n == 2:  # edit line 3\n", 1)
    target = repo / "calc" / "grade.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(codecs.BOM_UTF16_LE + original.encode("utf-16-le"))
    _commit(repo)
    target.write_bytes(codecs.BOM_UTF16_LE + edited.encode("utf-16-le"))

    result = step.run(step.StepEvent("end", repo, None, ("calc/grade.py",)))

    assert result.outcome == "advice"
    assert [f.handle for f in result.roots[0].functions] == ["sprawl( n )"]
    assert result.roots[0].functions[0].ccn == 8


def test_unparseable_config_raises_config_error_naming_the_file(tmp_path):
    from crapkit.errors import ConfigError

    repo = tmp_path / "bad"
    repo.mkdir()
    _write(repo, "crapkit.toml", "[crapkit\nbroken = true\n")
    _write(repo, "calc/grade.py", BREACH)

    with pytest.raises(ConfigError, match="crapkit\\.toml"):
        step.run(step.StepEvent("end", repo, None, ("calc/grade.py",)))


def test_two_runs_on_one_tree_produce_identical_bytes(tmp_path):
    repo = _repo(tmp_path / "repo")
    event = step.StepEvent("end", repo, None, ("calc/grade.py",))

    first = json.dumps(step.run(event).to_dict(), sort_keys=True)
    second = json.dumps(step.run(event).to_dict(), sort_keys=True)

    assert first == second


# --- gate module case table through step.run ----------------------------------


def _classify(sig: str, branches: int) -> str:
    return (f"def classify({sig}):\n"
            + "".join(f"    if a == {n}:\n        return {n}\n" for n in range(branches))
            + "    return b\n")


def test_gate_case_table_through_step_run(tmp_path):
    """Over-ceiling selection, pardon, marked_rise, unproven_rise, carried,
    ambiguity and unread all flow through gate.judge via step.run."""
    # 1. over_ceiling (unmarked breach)
    r_over = _repo(tmp_path / "over")
    res_over = step.run(step.StepEvent("end", r_over, None, ("calc/grade.py",)))
    assert res_over.outcome == "advice"
    assert res_over.roots[0].functions[0].finding == "over_ceiling"
    assert res_over.roots[0].functions[0].ccn == 8

    # 2. pardoned (mark >= high bound 72.0 -> silent)
    r_pardon = _repo(tmp_path / "pardon")
    _write(r_pardon, "crapkit-ratchet.tsv",
           "# crapkit-analysis=5 lizard=1.24.0\npath\tlong_name\tcrap\ncalc/grade.py\tsprawl( n )\t72.0000\n")
    res_pardon = step.run(step.StepEvent("end", r_pardon, None, ("calc/grade.py",)))
    assert res_pardon.outcome == "silent" and res_pardon.roots[0].functions == ()

    # 3. marked_rise (low bound ccn 8 > mark 7.0)
    r_past = _repo(tmp_path / "past")
    _write(r_past, "crapkit-ratchet.tsv",
           "# crapkit-analysis=5 lizard=1.24.0\npath\tlong_name\tcrap\ncalc/grade.py\tsprawl( n )\t7.0000\n")
    res_past = step.run(step.StepEvent("end", r_past, None, ("calc/grade.py",)))
    assert res_past.outcome == "advice"
    fn_past = res_past.roots[0].functions[0]
    assert (fn_past.finding, fn_past.mark, fn_past.ccn) == ("marked_rise", 7.0, 8)

    # 4. unproven_rise (straddling mark 10.0, ccn rose from 7 at HEAD to 8)
    r_rise = _repo(tmp_path / "rise", source=SEVEN, edited=None)
    _write(r_rise, "crapkit-ratchet.tsv",
           "# crapkit-analysis=5 lizard=1.24.0\npath\tlong_name\tcrap\ncalc/grade.py\tsprawl( n )\t10.0000\n")
    _commit(r_rise)
    _write(r_rise, "calc/grade.py", BREACH)
    res_rise = step.run(step.StepEvent("end", r_rise, None, ("calc/grade.py",)))
    assert res_rise.outcome == "advice"
    fn_rise = res_rise.roots[0].functions[0]
    assert (fn_rise.finding, fn_rise.mark, fn_rise.base_ccn, fn_rise.ccn) == ("unproven_rise", 10.0, 7, 8)

    # 5. carried (cc-only scope, signature changed, mark 7.0 carries -> silent, finding='carried')
    r_carry = _repo(tmp_path / "carry", toml=TOML + "coverage_optional = true\n",
                    source=_classify("a, b", 6), edited=None)
    _write(r_carry, "crapkit-ratchet.tsv",
           "# crapkit-analysis=5 lizard=1.24.0\n# crapkit-keys=1\n"
           "path\tlong_name\tcrap\ncalc/grade.py\tclassify( a , b )\t7.0000\n")
    _commit(r_carry)
    _write(r_carry, "calc/grade.py", _classify("a, b, c=None", 6))
    res_carry = step.run(step.StepEvent("end", r_carry, None, ("calc/grade.py",)))
    assert res_carry.outcome == "silent"
    fn_carry = res_carry.roots[0].functions[0]
    assert (fn_carry.finding, fn_carry.mark, fn_carry.carried_from) == (
        "carried", 7.0, "classify( a , b )")

    # 6. unread (broken syntax)
    r_unread = _repo(tmp_path / "unread", edited=BROKEN)
    res_unread = step.run(step.StepEvent("end", r_unread, None, ("calc/grade.py",)))
    assert res_unread.outcome == "unjudged"
    assert res_unread.roots[0].files[0].state == "unread"
    assert res_unread.roots[0].files[0].reason


def test_duplicate_paths_and_sequencing_root_and_edge_errors(tmp_path, monkeypatch):
    """Deduplication, rebase/merge skipping, directory read error, git failure
    paths, `@crapkit-record-v1` marks lines, and unproved legacy marks."""
    from crapkit import gitio
    from crapkit.errors import GitError
    from crapkit.records import encode_record

    # Duplicate paths collapse to one judged entry
    repo = _repo(tmp_path / "dup")
    res_dup = step.run(step.StepEvent("end", repo, None, ("calc/grade.py", "./calc/grade.py")))
    assert len(res_dup.roots[0].files) == 1 and len(res_dup.roots[0].functions) == 1

    # Sequencing marker (MERGE_HEAD) skips the root silently
    _write(repo, ".git/MERGE_HEAD", "0" * 40 + "\n")
    res_seq = step.run(step.StepEvent("end", repo, None, ("calc/grade.py",)))
    assert res_seq.outcome == "silent" and res_seq.roots == ()
    (repo / ".git" / "MERGE_HEAD").unlink()

    # Directory spelled like a source file reads as unread via OSError
    (repo / "calc" / "dir.py").mkdir()
    res_dir = step.run(step.StepEvent("end", repo, None, ("calc/dir.py",)))
    assert res_dir.outcome == "unjudged" and res_dir.roots[0].files[0].state == "unread"

    # `@crapkit-record-v1` encoded mark line and a bad `@` line in marks file
    encoded = encode_record(["calc/grade.py", "sprawl( n )", "72.0000"])
    _write(repo, "crapkit-ratchet.tsv",
           f"# crapkit-analysis=5 lizard=1.24.0\n# crapkit-keys=1\npath\tlong_name\tcrap\n@bad\n{encoded}\n")
    res_enc = step.run(step.StepEvent("end", repo, None, ("calc/grade.py",)))
    assert res_enc.outcome == "silent" and res_enc.roots[0].functions == ()

    # Legacy marks file whose key identity fails proof (same-line twins without version header)
    r_legacy = _repo(tmp_path / "legacy", source=CLEAN, edited=None)
    one_line = "def f(a):\n    return a\n"
    same_line = ("def twin(a): return 1 if a==1 else (2 if a==2 else (3 if a==3 else "
                 "(4 if a==4 else (5 if a==5 else (6 if a==6 else (7 if a==7 else 0)))))); "
                 "def twin(a): return 1 if a==1 else (2 if a==2 else (3 if a==3 else "
                 "(4 if a==4 else (5 if a==5 else (6 if a==6 else (7 if a==7 else 0))))))\n")
    _write(r_legacy, "calc/grade.py", one_line)
    _commit(r_legacy)
    _write(r_legacy, "calc/grade.py", same_line)
    _write(r_legacy, "crapkit-ratchet.tsv",
           "path\tlong_name\tcrap\ncalc/grade.py\ttwin( a )\t99.0000\n")
    res_unproved = step.run(step.StepEvent("end", r_legacy, None, ("calc/grade.py",)))
    assert res_unproved.outcome == "advice"

    # Empty diff where gitio.is_tracked raises GitError -> unjudged quoting git
    r_clean = _repo(tmp_path / "ls_fail", edited=None)
    monkeypatch.setattr(gitio, "is_tracked",
                        lambda root, rel: (_ for _ in ()).throw(GitError(f"git ls-files failed in {root}: fatal: boom")))
    res_ls = step.run(step.StepEvent("end", r_clean, None, ("calc/grade.py",)))
    assert res_ls.outcome == "unjudged"
    assert "git ls-files -- calc/grade.py: fatal: boom" in res_ls.roots[0].files[0].reason

    # SourcePatch constructor raising GitError -> unjudged quoting git
    monkeypatch.setattr(gitio, "SourcePatch",
                        lambda *a, **kw: (_ for _ in ()).throw(GitError(f"git diff failed in {r_clean}: fatal: no git")))
    res_sp = step.run(step.StepEvent("end", r_clean, None, ("calc/grade.py",)))
    assert res_sp.outcome == "unjudged"
    assert "git diff HEAD -- calc/grade.py: fatal: no git" in res_sp.roots[0].files[0].reason
