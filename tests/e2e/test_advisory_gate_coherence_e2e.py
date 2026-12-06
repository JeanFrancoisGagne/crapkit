"""The advisory and the commit gate, asked about the same tree, in one test.

They are two programs reading two things. `claude-hook` reads the working tree
and `git diff HEAD`; `hook-precommit` reads staged blobs. They were also built
apart, and they disagreed: the same comment inside a marked function drew a
green advisory mid-session and exit 6 at `git commit`, because one honoured the
ratchet marks and the other did not. A session of green advisories ending at a
commit wall teaches an agent that the advisory means nothing.

So the pairing is the test. Each case stages one edit and asks both surfaces,
and the assertion is on the pair: green here has to mean green there, and the
function the advisory names has to be the function the gate refuses for.

What deliberately stays different is the wording. PostToolUse runs after the
write and cannot block, so the advisory says the edit landed; the gate says
decompose before committing, because there the commit really is refused.
"""
import json
import os
import re
import subprocess
from pathlib import Path

import pytest

import crapkit
from conftest import cli_runner
from name_bytes import ANY_BYTE_NAMES

# PYTHONPATH shims reach only a new interpreter, so this file keeps the child.
run_cli = cli_runner(spawn=True)

CONFIG = """[crapkit]
target = 6

[[scope]]
name = "src"
paths = ["src"]
languages = ["python"]
"""

MARKS = ("# crapkit-analysis=5 lizard=1.24.0\n"
         "path\tlong_name\tcrap\n"
         "src/mod.py\tlegacy( n )\t63.6000\n")


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True,
                   text=True, encoding="utf-8")


def write(repo: Path, rel: str, text: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def tangled(name: str, ccn: int = 8) -> str:
    """ccn 8 by default: seven decisions plus one, over the target of 6."""
    body = "".join(f"    if n > {i}:\n        n = n + 1\n" for i in range(1, ccn))
    return f"def {name}(n):\n{body}    return n\n"


def commented(name: str) -> str:
    """The same function with a comment inside it: same ccn, same long name, and
    a changed range neither surface can help but see."""
    head, rest = tangled(name).split("\n", 1)
    return f"{head}\n    # explains the branch below\n{rest}"


def _child_overrides() -> dict:
    """The environment overrides that make both children import the crapkit this test imported, not an installed one."""
    src = str(Path(crapkit.__file__).resolve().parent.parent)
    inherited = os.environ.get("PYTHONPATH", "")
    return {"PYTHONPATH": os.pathsep.join(p for p in (src, inherited) if p),
            "CRAPKIT_OVERRIDE_REASON": None}


def seeded(root: Path, marks: str = MARKS) -> Path:
    """ccn-8 `legacy` beside ccn-8 `newer`, committed, with `legacy` marked.

    Both are already over the ceiling at HEAD, which is what a repo looks like
    the day after `ratchet seed`. Only one of them carries a mark.
    """
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "core.autocrlf", "false")
    write(root, "crapkit.toml", CONFIG)
    write(root, "crapkit-ratchet.tsv", marks)
    write(root, "src/mod.py", tangled("legacy") + "\n" + tangled("newer"))
    git(root, "add", "-A")
    git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "init")
    return root


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    """`legacy` marked 63.6: its range, ccn 8 to 72, straddles the mark."""
    return seeded(tmp_path / "repo")


def stage(repo: Path, source: str) -> None:
    """One edit, on disk AND in the index, so both surfaces judge one state."""
    write(repo, "src/mod.py", source)
    git(repo, "add", "src/mod.py")


def advisory(repo: Path, tmp_path: Path, edited: Path | None = None) -> subprocess.CompletedProcess:
    """`claude-hook` on a PostToolUse payload for the edited file (src/mod.py
    unless named), run from outside the repo: its root comes from the file
    path, never from cwd."""
    payload = json.dumps({"hook_event_name": "PostToolUse", "tool_name": "Edit",
                          "cwd": str(repo),
                          "tool_input": {"file_path": str(edited or repo / "src/mod.py")}})
    return run_cli(tmp_path, "claude-hook", "--protocol", "1", stdin=payload,
                   timeout=300, encoding="utf-8", errors="replace",
                   env_extra=_child_overrides())


def gate(repo: Path) -> subprocess.CompletedProcess:
    return run_cli(repo, "hook-precommit", timeout=300, encoding="utf-8",
                   errors="replace", env_extra=_child_overrides())


# A listed function: `  ccn N  path:line  name`, `ccn B -> N` on a warn row, and
# `  mark M.MMMM` after the name on a marked row, with `(carried from KEY)` after
# a carried mark. Both surfaces print all of them.
_ROW = re.compile(r"^  ccn (?:\S+ -> )?\s*\d+  \S+:\d+  (.+?)(?:  mark \d+\.\d{4}(?: \(carried from .+\))?)?$")


def named(text: str) -> set[str]:
    """The functions a breach, marked or warn listing names, one reader for both surfaces."""
    return {row.group(1) for row in map(_ROW.match, text.splitlines()) if row}


# --- the same edit, both surfaces --------------------------------------------

def test_a_marked_function_is_green_on_both_surfaces(repo: Path, tmp_path: Path):
    """A comment edit inside debt the repo already signed for: the range
    straddles the mark and the ccn did not move from HEAD, so neither surface
    says anything. The advisory stays quiet because otherwise it fires on every
    edit in a seeded repo; the gate passes for the same reason, and this is the
    pair that says they agree."""
    stage(repo, commented("legacy") + "\n" + tangled("newer"))

    mid_session, at_commit = advisory(repo, tmp_path), gate(repo)

    assert (mid_session.returncode, at_commit.returncode) == (0, 0), \
        mid_session.stderr + at_commit.stdout
    assert mid_session.stderr == ""


def test_an_unmarked_breach_is_red_on_both_surfaces(repo: Path, tmp_path: Path):
    """`newer` carries no mark. Exit 2 mid-session, exit 6 at the commit: two
    different codes for two different powers, one verdict."""
    stage(repo, tangled("legacy") + "\n" + commented("newer"))

    mid_session, at_commit = advisory(repo, tmp_path), gate(repo)

    assert (mid_session.returncode, at_commit.returncode) == (2, 6), \
        mid_session.stderr + at_commit.stdout


def test_both_surfaces_name_the_same_function(repo: Path, tmp_path: Path):
    """The stronger claim. Agreeing exit codes could still point at different
    functions: the advisory reads `git diff HEAD` against the working tree and
    the gate reads staged blobs, and `legacy` is over the ceiling in both."""
    stage(repo, tangled("legacy") + "\n" + commented("newer"))

    mid_session, at_commit = advisory(repo, tmp_path), gate(repo)

    assert named(mid_session.stderr) == named(at_commit.stdout) == {"newer( n )"}


def test_the_marks_file_is_what_makes_the_difference(tmp_path: Path):
    """Guards the pair above from the boring explanation: without the marks
    file, the same `legacy` edit is red on both surfaces. The exemption is doing
    the work, not some quirk of which function got touched."""
    root = tmp_path / "unmarked"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "core.autocrlf", "false")
    write(root, "crapkit.toml", CONFIG)
    write(root, "src/mod.py", tangled("legacy") + "\n" + tangled("newer"))
    git(root, "add", "-A")
    git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "init")
    stage(root, commented("legacy") + "\n" + tangled("newer"))

    mid_session, at_commit = advisory(root, tmp_path), gate(root)

    assert (mid_session.returncode, at_commit.returncode) == (2, 6)
    assert named(mid_session.stderr) == named(at_commit.stdout) == {"legacy( n )"}


def test_a_function_past_its_mark_is_red_on_both_surfaces(tmp_path: Path):
    """`legacy` marked 7.0 at ccn 8: CRAP is never under ccn, so the mark rose
    at any coverage. A comment edit touches it: exit 2 here, exit 6 at the
    commit, and both name `legacy`."""
    root = seeded(tmp_path / "repo", MARKS.replace("63.6000", "7.0000"))
    stage(root, commented("legacy") + "\n" + tangled("newer"))

    mid_session, at_commit = advisory(root, tmp_path), gate(root)

    assert (mid_session.returncode, at_commit.returncode) == (2, 6), mid_session.stderr + at_commit.stdout
    assert named(mid_session.stderr) == named(at_commit.stdout) == {"legacy( n )"}
    assert "rose past their ratchet mark" in mid_session.stderr


def test_a_ccn_rise_across_the_mark_warns_on_both_surfaces(repo: Path, tmp_path: Path):
    """`legacy` grows from ccn 8 to 9 under its mark of 63.6: the range 9 to
    90 straddles it. The commit goes through with the warn on stderr, exit 0;
    the advisory says the same with exit 2, and both name `legacy`."""
    stage(repo, tangled("legacy", 9) + "\n" + tangled("newer"))

    mid_session, at_commit = advisory(repo, tmp_path), gate(repo)

    assert (mid_session.returncode, at_commit.returncode) == (2, 0), mid_session.stderr + at_commit.stderr
    assert named(mid_session.stderr) == named(at_commit.stderr) == {"legacy( n )"}
    assert "ccn 8 -> 9" in mid_session.stderr and "ccn 8 -> 9" in at_commit.stderr


OLD, NEW = "classify( a , b )", "classify( a , b , c = None )"


def classify(signature: str, ccn: int = 7) -> str:
    body = "".join(f"    if a == {i}:\n        return {i}\n" for i in range(ccn - 1))
    return f"def classify({signature}):\n{body}    return b\n"


def probed(root: Path) -> Path:
    """The signature probe: `classify( a , b )` at ccn 7 under its mark of
    7.0000 in a cc-only scope, where a staged function's CRAP is its ccn."""
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "core.autocrlf", "false")
    write(root, "crapkit.toml", CONFIG + "coverage_optional = true\n")
    write(root, "crapkit-ratchet.tsv",
          "# crapkit-analysis=5 lizard=1.24.0\n# crapkit-keys=1\npath\tlong_name\tcrap\n"
          f"src/mod.py\t{OLD}\t7.0000\n")
    write(root, "src/mod.py", classify("a, b"))
    git(root, "add", "-A")
    git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "init")
    return root


SIGNED = classify("a, b, c=None")


@pytest.mark.parametrize(("source", "codes", "functions"), [
    pytest.param(SIGNED, (0, 0), set(), id="the-probe"),
    pytest.param(classify("a, b, c=None", 8), (2, 6), {NEW}, id="past-the-carried-mark"),
    pytest.param(f"{SIGNED}\n\n{SIGNED}", (2, 6), {NEW}, id="twins"),
])
def test_a_carried_mark_draws_one_verdict_on_both_surfaces(tmp_path: Path, source, codes, functions):
    """The signature edit carries its mark: green on both. Past the carried
    mark, or left with a twin no mark carries to, red on both, and the advisory
    names exactly the functions the gate refuses."""
    root = probed(tmp_path / "probe")
    stage(root, source)

    mid_session, at_commit = advisory(root, tmp_path), gate(root)

    assert (mid_session.returncode, at_commit.returncode) == codes, mid_session.stderr + at_commit.stdout
    assert named(mid_session.stderr) == named(at_commit.stdout) == functions


@ANY_BYTE_NAMES
def test_a_claimed_name_is_refused_on_both_surfaces(repo: Path, tmp_path: Path):
    """A file scope `src` takes whose name git gives in bytes that are not
    UTF-8: no function in it can be keyed, so both adapters hand the name to
    the gate, which refuses it before judging anything. Exit 2 mid-session,
    exit 3 at the commit, and neither names a function."""
    claimed = repo / os.fsdecode(b"src/caf\xe9.py")
    claimed.write_text(tangled("odd"), encoding="utf-8", newline="\n")
    git(repo, "add", "-A")

    mid_session, at_commit = advisory(repo, tmp_path, claimed), gate(repo)

    assert (mid_session.returncode, at_commit.returncode) == (2, 3), \
        mid_session.stderr + at_commit.stdout + at_commit.stderr
    assert "src/caf\\xe9.py is in scope 'src'" in mid_session.stderr
    assert "src/caf\\xe9.py is in scope 'src'" in at_commit.stderr
    assert named(mid_session.stderr) == named(at_commit.stdout) == set()


# --- what stays different, on purpose ----------------------------------------

def test_the_advisory_never_borrows_the_gates_wording(repo: Path, tmp_path: Path):
    """PostToolUse runs after the write. Telling an agent its landed edit was
    blocked, or to decompose before committing, describes a refusal that did not
    happen, on a file that is already on disk."""
    stage(repo, tangled("legacy") + "\n" + commented("newer"))

    mid_session, at_commit = advisory(repo, tmp_path), gate(repo)

    assert "the edit landed; nothing was blocked" in mid_session.stderr
    for forbidden in ("blocked by", "crapkit gate:", "decompose before committing"):
        assert forbidden not in mid_session.stderr, forbidden
    assert "decompose before committing" in at_commit.stdout
