"""`crapkit score --junit FILE` end to end: the CLI run on a committed repo
whose lcov tracefile sits beside its source, as CI leaves one.

wide (ccn 31) runs every line and scores CRAP 31; five (ccn 5) runs none and
scores 30; pick (ccn 3) runs 4 of 6 lines and scores 3.33. Each case parses the
report with ElementTree and reads it back through crapkit's own JUnit reader.
"""
from __future__ import annotations

from contextlib import contextmanager
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from conftest import cli_runner, git_commit_all, git_init_repo
from crapkit.junitparse import suite_summary

run_cli = cli_runner(encoding="utf-8", errors="replace")

CALC = """def pick(a, b):
    if a:
        return 1
    if b:
        return 2
    return 0


def five(a, b, c, d):
    if a:
        return 1
    if b:
        return 2
    if c:
        return 3
    if d:
        return 4
    return 0
"""
WIDE = "def wide(x):\n" + "".join(f"    if x == {k}:\n        return {k}\n" for k in range(30)) \
    + "    return -1\n"


def _repo(tmp_path: Path, folder: str = "src") -> Path:
    hits = {f"{folder}/calc.py": {1: 1, 2: 1, 3: 0, 4: 1, 5: 0, 6: 1, **dict.fromkeys(range(9, 19), 0)},
            f"{folder}/wide.py": dict.fromkeys(range(1, 63), 1)}
    lcov = "TN:\n" + "".join(f"SF:{path}\n" + "".join(f"DA:{n},{hit}\n" for n, hit in lines.items())
                             + "end_of_record\n" for path, lines in hits.items())
    repo = tmp_path / "repo"
    for rel, text in {f"{folder}/calc.py": CALC, f"{folder}/wide.py": WIDE, "lcov.info": lcov}.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text, encoding="utf-8", newline="\n")
    git_init_repo(repo)
    git_commit_all(repo, "source and the tracefile CI wrote")
    return repo


def _untracked(repo: Path) -> list[str]:
    return subprocess.run(["git", "ls-files", "--others", "-z"], cwd=repo, check=True,
                          capture_output=True).stdout.decode("utf-8").split("\0")[:-1]


def _cases(report: Path) -> tuple[ET.Element, dict[tuple[str, str], str | None]]:
    """The suite, and each case's (classname, name) with its failure message."""
    root = ET.fromstring(report.read_bytes())
    [suite] = root.iter("testsuite")
    cases = {}
    for case in suite.iter("testcase"):
        failure = case.find("failure")
        cases[case.get("classname"), case.get("name")] = None if failure is None else failure.get("message")
    return suite, cases


def test_fail_above_exits_6_with_one_case_per_function_and_one_failure(tmp_path):
    repo = _repo(tmp_path)
    res = run_cli(repo, "score", "src", "--coverage", "lcov.info", "--fail-above", "30", "--junit", "out.xml")

    assert res.returncode == 6, res.stderr
    assert res.stdout.splitlines() == ["crap    31.00  ccn  31  cov 100%  src/wide.py:1  wide( x )",
                                       "3 functions, 1 over 30"]
    assert _untracked(repo) == ["out.xml"]
    suite, cases = _cases(repo / "out.xml")
    assert cases == {("src/calc.py", "pick( a , b )"): None,
                     ("src/calc.py", "five( a , b , c , d )"): None,
                     ("src/wide.py", "wide( x )"): "CRAP 31.0 over 30 (ccn 31, cov 100%)"}
    assert (suite.get("tests"), suite.get("failures")) == ("3", "1")
    assert suite_summary((repo / "out.xml").read_bytes()) == (
        {"src/wide.py::wide( x )"}, {"tests": 3, "skipped": 0})


def test_without_fail_above_the_failures_are_the_functions_the_text_lists(tmp_path):
    repo = _repo(tmp_path)
    out = tmp_path / "reports" / "out.xml"
    res = run_cli(repo, "score", "src", "--coverage", "lcov.info", "--junit", str(out))

    assert res.returncode == 0, res.stderr
    *listed, total = res.stdout.splitlines()
    assert total == "3 functions, 2 over 6"
    suite, cases = _cases(out)
    failing = {name for (_, name), message in cases.items() if message}
    assert failing == {line.split("  ")[-1] for line in listed} == {"wide( x )", "five( a , b , c , d )"}
    assert (suite.get("tests"), suite.get("failures")) == ("3", "2")
    assert _untracked(repo) == []


def test_a_path_with_a_space_an_accent_and_an_ampersand_round_trips(tmp_path):
    folder = "my code é & co"
    repo = _repo(tmp_path, folder)
    res = run_cli(repo, "score", folder, "--coverage", "lcov.info", "--junit", "out é & co.xml")

    assert res.returncode == 0, res.stderr
    report = repo / "out é & co.xml"
    assert b"my code \xc3\xa9 &amp; co/wide.py" in report.read_bytes()
    _, cases = _cases(report)
    assert sorted(cases) == [(f"{folder}/calc.py", "five( a , b , c , d )"),
                             (f"{folder}/calc.py", "pick( a , b )"), (f"{folder}/wide.py", "wide( x )")]
    assert suite_summary(report.read_bytes())[0] == {f"{folder}/calc.py::five( a , b , c , d )",
                                                     f"{folder}/wide.py::wide( x )"}


@pytest.mark.parametrize("flag", ["--junit", "--sarif"])
def test_a_directory_junit_path_refuses_as_sarif_does_before_any_analysis(tmp_path, flag):
    """The coverage file is missing, so a refusal after the format sniff would
    name --coverage. `coverage --sarif` gives the same words for its flag."""
    repo = _repo(tmp_path)
    (repo / "reports").mkdir()
    (repo / "crapkit.toml").write_text('[[scope]]\nname = "py"\npaths = ["src"]\nlanguages = ["python"]\n'
                                       '[[lane]]\nname = "unit"\ncommand = "true"\n'
                                       'artifact = "lcov.info"\nparser = "lcov"\nscopes = ["py"]\n',
                                       encoding="utf-8")
    argv = (["score", "src", "--coverage", "missing.info", "--junit", "reports"] if flag == "--junit"
            else ["coverage", "--reuse-artifacts", "--sarif", "reports"])
    res = run_cli(repo, *argv)

    assert res.returncode == 3, res.stderr
    assert f"{flag} 'reports' is a directory; name a file to write" in res.stderr
    assert not (repo / ".crapkit").exists()


@contextmanager
def _read_only_dir(folder: Path):
    """Make `folder` unwritable on POSIX (chmod 0555) or Windows (NTFS icacls
    deny-write), and always restore it so tmp_path teardown succeeds."""
    if sys.platform == "win32":
        user = subprocess.run(["whoami"], capture_output=True, text=True, check=True).stdout.strip()
        # (AD,WD) denies adding files and subfolders without denying SYNCHRONIZE,
        # which Windows SetCurrentDirectoryW needs when cwd is the read-only tree.
        subprocess.run(["icacls", str(folder), "/deny", f"{user}:(AD,WD)"],
                       check=True, capture_output=True)
        try:
            yield
        finally:
            subprocess.run(["icacls", str(folder), "/remove:d", user],
                           check=True, capture_output=True)
    else:
        folder.chmod(0o555)
        try:
            yield
        finally:
            folder.chmod(0o755)


def _with_crapkit_toml(repo: Path) -> None:
    (repo / "crapkit.toml").write_text('[[scope]]\nname = "py"\npaths = ["src"]\nlanguages = ["python"]\n'
                                       '[[lane]]\nname = "unit"\ncommand = "true"\n'
                                       'artifact = "lcov.info"\nparser = "lcov"\nscopes = ["py"]\n',
                                       encoding="utf-8")


@pytest.mark.skipif(sys.platform != "win32" and getattr(os, "geteuid", lambda: 1)() == 0,
                    reason="root bypasses POSIX directory permissions")
@pytest.mark.parametrize("where", ["read-only tree", "in the tree", "nested", "outside the tree"])
def test_a_read_only_junit_folder_refuses_before_any_analysis(tmp_path, where):
    """The report went to a folder crapkit cannot write: score printed the report,
    then died with a PermissionError traceback at exit 1. The refusal lands
    before the analysis, so no report line prints."""
    repo = _repo(tmp_path)
    if where == "read-only tree":
        folder, out = repo, "j.xml"
    elif where == "outside the tree":
        folder = (tmp_path / "ro").resolve()
        folder.mkdir()
        out = str(folder / "j.xml")
    else:
        folder = repo / "ro"
        folder.mkdir()
        out = "ro/j.xml" if where == "in the tree" else "ro/nested/j.xml"
    before = {p.name for p in folder.iterdir()}
    with _read_only_dir(folder):
        res = run_cli(repo, "score", "src", "--coverage", "lcov.info", "--junit", out)

    assert "Traceback" not in res.stderr, res.stderr
    assert res.returncode == 3, res.stderr
    assert "--junit" in res.stderr, res.stderr
    assert out in res.stderr, res.stderr
    assert str(folder.resolve()) in res.stderr, res.stderr
    assert res.stdout == ""
    assert {p.name for p in folder.iterdir()} == before


@pytest.mark.skipif(sys.platform != "win32" and getattr(os, "geteuid", lambda: 1)() == 0,
                    reason="root bypasses POSIX directory permissions")
def test_a_read_only_sarif_folder_refuses_before_any_analysis(tmp_path):
    """`coverage --sarif` shares the same pre-check and refuses an unwritable
    parent folder before touching the store."""
    repo = _repo(tmp_path)
    _with_crapkit_toml(repo)
    folder = repo / "ro"
    folder.mkdir()
    with _read_only_dir(folder):
        res = run_cli(repo, "coverage", "--reuse-artifacts", "--sarif", "ro/nested/out.sarif")

    assert "Traceback" not in res.stderr, res.stderr
    assert res.returncode == 3, res.stderr
    assert "--sarif" in res.stderr, res.stderr
    assert "ro/nested/out.sarif" in res.stderr, res.stderr
    assert str(folder.resolve()) in res.stderr, res.stderr
    assert not (repo / ".crapkit").exists()
    assert list(folder.iterdir()) == []


@pytest.mark.skipif(sys.platform != "win32" and getattr(os, "geteuid", lambda: 1)() == 0,
                    reason="root bypasses POSIX file permissions")
@pytest.mark.parametrize("flag", ["--junit", "--sarif"])
def test_a_read_only_target_file_refuses_before_any_analysis(tmp_path, flag):
    """An existing read-only target file refuses at exit 3 before score prints
    or coverage creates `.crapkit`, leaving the file untouched."""
    repo = _repo(tmp_path)
    _with_crapkit_toml(repo)
    name = "ro.xml" if flag == "--junit" else "ro.sarif"
    target = repo / name
    target.write_bytes(b"older")
    target.chmod(0o444)
    argv = (["score", "src", "--coverage", "lcov.info", "--junit", name] if flag == "--junit"
            else ["coverage", "--reuse-artifacts", "--sarif", name])
    try:
        res = run_cli(repo, *argv)
    finally:
        target.chmod(0o644)

    assert "Traceback" not in res.stderr, res.stderr
    assert res.returncode == 3, res.stderr
    assert flag in res.stderr, res.stderr
    assert name in res.stderr, res.stderr
    assert str(target.resolve()) in res.stderr, res.stderr
    assert res.stdout == ""
    assert not (repo / ".crapkit").exists()
    assert target.read_bytes() == b"older"


@pytest.mark.parametrize("flag", ["--junit", "--sarif"])
def test_a_file_as_parent_component_refuses_before_any_analysis(tmp_path, flag):
    """An existing regular file (even executable) in the parent chain refuses at
    exit 3 before score prints or coverage creates `.crapkit`."""
    repo = _repo(tmp_path)
    _with_crapkit_toml(repo)
    blocker = repo / "run.sh"
    blocker.write_text("#!/bin/sh\n", encoding="utf-8", newline="\n")
    blocker.chmod(0o755)
    out = "run.sh/out.xml" if flag == "--junit" else "run.sh/out.sarif"
    argv = (["score", "src", "--coverage", "lcov.info", "--junit", out] if flag == "--junit"
            else ["coverage", "--reuse-artifacts", "--sarif", out])
    res = run_cli(repo, *argv)

    assert "Traceback" not in res.stderr, res.stderr
    assert res.returncode == 3, res.stderr
    assert flag in res.stderr, res.stderr
    assert out in res.stderr, res.stderr
    assert str(blocker.resolve()) in res.stderr, res.stderr
    assert "not a directory" in res.stderr, res.stderr
    assert res.stdout == ""
    assert not (repo / ".crapkit").exists()
