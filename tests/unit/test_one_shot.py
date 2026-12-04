"""`crapkit score`: the flags-to-Config builder, the format sniff, and the
command itself driven in process over small committed repos.

The two-function fixture's numbers are counted by hand: pick (ccn 3) runs 4 of
its 6 lines, CRAP 9 * (1/3)^3 + 3 = 3.3333; five (ccn 5) runs none of its 10,
CRAP 25 + 5 = 30. wide (ccn 31) runs every line, CRAP 31.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import time
import tomllib
from pathlib import Path

import pytest

from coverage_fields import minimal_artifact
from crapkit import coverage_format, one_shot
from crapkit.cli import main
from crapkit.coverage_lcov import WRONG_TREE_FIX
from crapkit.errors import ConfigError, GitError
from crapkit.score import parse_scored_tsv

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
PICK_HITS = {1: 1, 2: 1, 3: 0, 4: 1, 5: 0, 6: 1}
FIVE_HITS = {line: 0 for line in range(9, 19)}
WIDE = "def wide(x):\n" + "".join(f"    if x == {k}:\n        return {k}\n" for k in range(30)) \
    + "    return -1\n"
WIDE_HITS = {line: 1 for line in range(1, 63)}
FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "coverage" / "lcov"
COBERTURA = FIXTURE.parent / "cobertura"
JACOCO = FIXTURE.parent / "jacoco"
GO = FIXTURE.parent / "coverprofile"
RECORDED = Path(__file__).resolve().parents[1] / "accuracy" / "coverage_oracles" / "recorded"
# Read off the registry, so a reader that lands later joins the list without a test edit.
ACCEPTED = f"--format takes one of: {', '.join(sorted(coverage_format._FORMATS))}"


def _lcov(*records: tuple[str, dict[int, int]]) -> str:
    body = "".join(f"SF:{path}\n" + "".join(f"DA:{line},{hits}\n" for line, hits in sorted(lines.items()))
                   + "end_of_record\n" for path, lines in records)
    return "TN:\n" + body


def _git(root: Path, *args: str) -> str:
    done = subprocess.run(["git", "-c", "user.email=t@example.com", "-c", "user.name=t",
                           "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false", *args],
                          cwd=root, check=True, capture_output=True, text=True, encoding="utf-8")
    return done.stdout


def _repo(root: Path, files: dict[str, str]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q", "-b", "main")
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "fixture")
    return root


def _calc_repo(root: Path, *, wide: bool = False) -> Path:
    files = {"src/calc.py": CALC, "lcov.info": _lcov(("src/calc.py", {**PICK_HITS, **FIVE_HITS}))}
    if wide:
        files["src/wide.py"] = WIDE
        files["lcov.info"] += _lcov(("src/wide.py", WIDE_HITS)).removeprefix("TN:\n")
    return _repo(root, files)


def _score(capsys, repo: Path, *args: str) -> tuple[int, list[str], str]:
    code = main(["score", "src", "--coverage", "lcov.info", "--repo", str(repo), *args])
    out, err = capsys.readouterr()
    return code, out.splitlines(), err


# --- the sniff ---------------------------------------------------------------------


# Every reader in the registry: a reader that lands with no sniff rule fails here.
@pytest.mark.parametrize("fmt", sorted(coverage_format._FORMATS))
def test_sniff_names_each_format_from_its_minimal_artifact(fmt):
    head = minimal_artifact(fmt)
    assert one_shot.sniff_format(head) == fmt
    assert one_shot.sniff_format(b"\xef\xbb\xbf" + head) == fmt


@pytest.mark.parametrize(("report", "fmt"), [
    (COBERTURA / "gcovr-7.2-stanza.xml", "cobertura"), (COBERTURA / "nyc-18.0.0-call.xml", "cobertura"),
    (RECORDED / "coveragepy-reports-7.16.1" / "call.xml", "cobertura"),
    (JACOCO / "gradle-8.10.2.xml", "jacoco"), (JACOCO / "maven-3.9.9.xml", "jacoco"),
    (GO / "go-1.26.8-set.out", "coverprofile"), (GO / "go-1.26.8-atomic.out", "coverprofile"),
    (GO / "go-1.26.8-coverpkg.out", "coverprofile")],
    ids=["gcovr", "istanbul", "coverage-xml", "gradle", "maven", "go-set", "go-atomic", "go-coverpkg"])
def test_sniff_names_the_format_of_each_producers_report(report, fmt):
    assert one_shot.sniff_format(report.read_bytes()[:one_shot.HEAD_BYTES]) == fmt


@pytest.mark.parametrize(("head", "fmt"), [
    (b'<?xml version="1.0" ?>\n<coverage version="7"><packages><package name="a"/></packages>',
     "cobertura"),
    (b'<?xml version="1.0"?><report name="jacoco"><sessioninfo id="x"/></report>', "jacoco"),
    (b'<report name="all"><group name="api"><package name="a/b">', "jacoco"),
    (b"mode: count\nexample.com/a/a.go:3.14,5.2 1 1\n", "coverprofile"),
], ids=["cobertura-packages-no-sources", "jacoco-session", "jacoco-group", "go-count"])
def test_sniff_names_the_format_of_a_hand_written_head(head, fmt):
    assert one_shot.sniff_format(head) == fmt


@pytest.mark.parametrize("head", [
    b'<?xml version="1.0"?><report name="x"/>',
    b'<?xml version="1.0"?><coverage version="7"/>',
    b"name: x\nmode: set\n",
    b"", b"[1, 2]", b'{"files": {}}', b"plain text\n",
])
def test_sniff_names_no_format_for_any_other_head(head):
    assert one_shot.sniff_format(head) is None


def test_format_flag_overrides_the_sniff(tmp_path):
    artifact = tmp_path / "cov.out"
    artifact.write_bytes(minimal_artifact("lcov"))
    assert one_shot.format_of(artifact, None) == "lcov"
    assert one_shot.format_of(artifact, "coveragepy") == "coveragepy"


def test_an_unknown_format_name_exits_3_naming_the_flag_and_the_names(tmp_path):
    artifact = tmp_path / "cov.out"
    artifact.write_bytes(minimal_artifact("lcov"))
    with pytest.raises(ConfigError) as caught:
        one_shot.format_of(artifact, "no-such-format")
    assert caught.value.exit_code == 3
    assert "--format 'no-such-format'" in str(caught.value)
    assert ACCEPTED in str(caught.value)


def test_a_file_of_no_format_exits_3_naming_the_flag(tmp_path):
    artifact = tmp_path / "cov.xml"
    artifact.write_bytes(b"<report/>")
    with pytest.raises(ConfigError, match="name it with --format. --format takes one of"):
        one_shot.format_of(artifact, None)


def test_a_missing_coverage_file_is_refused_naming_the_flag(tmp_path):
    with pytest.raises(ConfigError, match=r"^--coverage .*nope\.info: "):
        one_shot.format_of(tmp_path / "nope.info", "lcov")


# --- the Config the flags build ----------------------------------------------------


def test_one_scope_per_language_found_and_one_lane_with_no_command(tmp_path):
    repo = _repo(tmp_path / "r", {"src/a.py": "x = 1\n", "src/web/b.ts": "export const b = 1;\n",
                                  "docs/c.rs": "fn c() {}\n"})
    cfg = one_shot.config_from_flags(repo, ["./src/"], "out/lcov.info", "lcov")
    assert [(s.name, s.paths, s.languages) for s in cfg.scopes] == [
        ("typescript", ("src",), ("typescript",)), ("python", ("src",), ("python",))]
    (lane,) = cfg.lanes
    assert (lane.name, lane.command, lane.artifact, lane.parser, lane.scopes) == (
        "score", "", "out/lcov.info", "lcov", ("typescript", "python"))
    assert lane.results_artifact == ""
    assert cfg.target == 6


def test_a_path_with_a_space_and_non_ascii_letters_reads_as_written(tmp_path):
    repo = _repo(tmp_path / "r", {"my src/été.py": "def f():\n    return 1\n"})
    cfg = one_shot.config_from_flags(repo, ["my src"], "cov dir/é.info", "lcov")
    assert cfg.scopes[0].paths == ("my src",)
    assert cfg.lanes[0].artifact == "cov dir/é.info"


@pytest.mark.parametrize("text", ['a "quoted" name', "back\\slash", "tab\there", "line\nbreak",
                                  "del\x7f", "éè \U0001f600"])
def test_a_flag_value_reaches_crapkit_toml_unchanged(text):
    assert tomllib.loads("v = " + one_shot._quoted(text))["v"] == text


def test_a_path_crapkit_toml_would_refuse_is_refused_naming_path(tmp_path):
    repo = _repo(tmp_path / "r", {"src/a.py": "x = 1\n"})
    with pytest.raises(ConfigError, match=r"^scope 'PATH': path '\.\./elsewhere'"):
        one_shot.config_from_flags(repo, ["../elsewhere"], "lcov.info", "lcov")


def test_a_coverage_value_crapkit_toml_would_refuse_is_led_by_the_flag(tmp_path):
    repo = _repo(tmp_path / "r", {"src/a.py": "x = 1\n"})
    with pytest.raises(ConfigError, match=r"^--coverage: lane 'score': artifact names the directory"):
        one_shot.config_from_flags(repo, ["src"], "", "lcov")


def test_a_path_with_only_untracked_source_names_it(tmp_path):
    repo = _repo(tmp_path / "r", {"README.md": "x\n"})
    (repo / "src").mkdir()
    (repo / "src" / "new.py").write_text("x = 1\n", encoding="utf-8")
    with pytest.raises(ConfigError) as caught:
        one_shot.config_from_flags(repo, ["src"], "lcov.info", "lcov")
    assert str(caught.value) == (
        "PATH src: no tracked source file under it - crapkit scores git-tracked files only; run "
        "`git add` first (1 untracked source file(s) found: src/new.py)")


def test_outside_a_git_repository_git_refuses(tmp_path):
    (tmp_path / "src").mkdir()
    with pytest.raises(GitError):
        one_shot.config_from_flags(tmp_path, ["src"], "lcov.info", "lcov")


# --- the command -------------------------------------------------------------------


def test_help_names_every_flag_the_sniffed_formats_and_the_exit_codes():
    from crapkit.cli.parser import _help_topics, build_parser

    text = " ".join(_help_topics(build_parser())["score"].format_help().split())
    words = ("PATH", "--repo", "--coverage FILE", "--format NAME", "--fail-above N", "--top K",
             "an LCOV tracefile", "a coverage.py JSON report", "an Istanbul JSON report",
             "a Cobertura XML report", "a JaCoCo XML report", "a Go coverage profile",
             "Exit 0:", "Exit 3:", "Exit 4:", "Exit 5:", "Exit 6:")
    assert [word for word in words if word not in text] == []
    assert text.isascii()


def test_prints_each_function_over_the_ceiling_then_the_total(tmp_path, capsys):
    repo = _calc_repo(tmp_path / "r")
    code, lines, _ = _score(capsys, repo)
    assert code == 0
    assert lines == ["crap    30.00  ccn   5  cov   0%  src/calc.py:9  five( a , b , c , d )",
                     "2 functions, 1 over 6"]


def test_hand_counts_on_the_two_function_fixture(tmp_path, capsys):
    repo = _calc_repo(tmp_path / "r")
    code, lines, _ = _score(capsys, repo, "--fail-above", "3")
    assert code == 6
    assert lines == ["crap    30.00  ccn   5  cov   0%  src/calc.py:9  five( a , b , c , d )",
                     "crap     3.33  ccn   3  cov  67%  src/calc.py:1  pick( a , b )",
                     "2 functions, 2 over 3"]


def test_fail_above_exits_0_at_n_and_6_above_it(tmp_path, capsys):
    at_thirty = _calc_repo(tmp_path / "thirty")
    assert _score(capsys, at_thirty, "--fail-above", "30")[:2] == (0, ["2 functions, 0 over 30"])
    code, lines, _ = _score(capsys, _calc_repo(tmp_path / "wide", wide=True), "--fail-above", "30")
    assert code == 6
    assert lines == ["crap    31.00  ccn  31  cov 100%  src/wide.py:1  wide( x )",
                     "3 functions, 1 over 30"]


def test_top_prints_only_the_worst_k(tmp_path, capsys):
    repo = _calc_repo(tmp_path / "r")
    code, lines, _ = _score(capsys, repo, "--fail-above", "3", "--top", "1")
    assert code == 6
    assert lines == ["crap    30.00  ccn   5  cov   0%  src/calc.py:9  five( a , b , c , d )",
                     "2 functions, 2 over 3"]


def test_the_default_root_is_the_working_directory(tmp_path, capsys, monkeypatch):
    repo = _calc_repo(tmp_path / "r")
    monkeypatch.chdir(repo)
    assert main(["score", "src", "--coverage", str(repo / "lcov.info")]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == "2 functions, 1 over 6"


def _aged(root: Path) -> Path:
    """Every work-tree file 10 s older. Analysis keeps a file's stat only once
    the file has held still 2 s, so a fixture written just now hides a write."""
    past = time.time() - 10
    for path in root.rglob("*"):
        if ".git" not in path.relative_to(root).parts and path.is_file():
            os.utime(path, (past, past))
    return root


@pytest.mark.parametrize(("cwd", "argv", "exit_code"), [
    (".", ["score", "src", "--coverage", "lcov.info", "--fail-above", "1"], 6),
    (".", ["score", "src", "--coverage", "{repo}/lcov.info", "--repo", "{repo}", "--top", "0"], 0),
    ("src", ["score", ".", "--coverage", "../lcov.info"], 5),
])
def test_the_work_tree_is_left_byte_identical(tmp_path, capsys, monkeypatch, cwd, argv, exit_code):
    repo = _aged(_calc_repo(tmp_path / "r"))
    before = _git(repo, "status", "--porcelain", "--ignored")
    monkeypatch.chdir(repo / cwd)
    assert main([arg.format(repo=repo) for arg in argv]) == exit_code, capsys.readouterr().err
    assert _git(repo, "status", "--porcelain", "--ignored") == before == ""
    assert list(repo.rglob(".crapkit")) == []


def test_an_unrelated_tracked_file_outside_path_changes_no_line(tmp_path, capsys):
    repo = _calc_repo(tmp_path / "r")
    first = _score(capsys, repo, "--fail-above", "1")
    (repo / "tools").mkdir()
    (repo / "tools" / "other.py").write_text(CALC, encoding="utf-8", newline="\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "an unrelated file")
    assert _score(capsys, repo, "--fail-above", "1") == first


def test_an_untracked_source_file_is_skipped_and_named(tmp_path, capsys):
    repo = _calc_repo(tmp_path / "r")
    (repo / "src" / "draft.py").write_text("def draft(a):\n    return a\n", encoding="utf-8")
    code, lines, err = _score(capsys, repo)
    assert (code, lines[-1]) == (0, "2 functions, 1 over 6")
    assert ("crapkit: skipped 1 untracked source file(s) under PATH - crapkit scores git-tracked "
            "files only; run `git add` to score them: src/draft.py") in err


def test_a_coverage_file_from_another_tree_exits_5_with_the_readers_fix(tmp_path, capsys):
    repo = _repo(tmp_path / "r", {"src/calc.py": CALC,
                                  "lcov.info": _lcov(("lib/calc.py", PICK_HITS))})
    code, _, err = _score(capsys, repo)
    assert code == 5
    assert ("--coverage lcov.info measured 1 file(s), none of them a tracked source file under "
            "PATH src; it reports paths like lib/calc.py.") in err
    assert WRONG_TREE_FIX in err


def test_not_a_git_repository_exits_4(tmp_path, capsys):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "calc.py").write_text(CALC, encoding="utf-8")
    (tmp_path / "lcov.info").write_text(_lcov(("src/calc.py", PICK_HITS)), encoding="utf-8")
    assert _score(capsys, tmp_path)[0] == 4


def test_an_unknown_format_exits_3_through_the_command(tmp_path, capsys):
    repo = _calc_repo(tmp_path / "r")
    code, _, err = _score(capsys, repo, "--format", "no-such-format")
    assert code == 3
    assert ACCEPTED in err


def test_a_gcovr_report_is_scored_with_no_format_flag(tmp_path, capsys):
    # grade (ccn 7) runs none of its lines: CRAP 49 * 1^3 + 7 = 56. clamp's
    # branch arms run 3 of 4: CRAP 9 * (1/4)^3 + 3 = 3.14, under the ceiling.
    files = {rel: (COBERTURA / "cmake-repo" / rel).read_text(encoding="utf-8")
             for rel in ("src/shapes.cpp", "src/shapes.h")}
    files["cpp.xml"] = (COBERTURA / "gcovr-7.2-stanza.xml").read_text(encoding="utf-8")
    repo = _repo(tmp_path / "r", files)
    code = main(["score", "src", "--coverage", "cpp.xml", "--repo", str(repo)])
    out, err = capsys.readouterr()
    assert code == 0, err
    worst, total = out.splitlines()
    assert worst.startswith("crap    56.00  ccn   7  cov   0%  src/shapes.cpp:13  grade(")
    assert total == "2 functions, 1 over 6"


# --- the configured path gives the same scores -------------------------------------

_LANE_TOML = """[crapkit]
target = 6

[[scope]]
name = "code"
paths = ["{path}"]
languages = ["{language}"]

[[lane]]
name = "lane"
command = "python -c pass"
artifact = "{artifact}"
parser = "{parser}"
path_prefix = "{prefix}"
scopes = ["code"]
"""
MAVEN_REPORT = "target/site/jacoco/jacoco.xml"


def _rust_files() -> dict[str, str]:
    files = {f"rust/{p.name}": p.read_text(encoding="utf-8") for p in (FIXTURE / "rust").iterdir()}
    files["lcov.info"] = (FIXTURE / "cargo-llvm-cov-0.9.1.lcov").read_text(encoding="utf-8")
    return files


def _calc_files() -> dict[str, str]:
    return {"src/calc.py": CALC, "lcov.info": _lcov(("src/calc.py", {**PICK_HITS, **FIVE_HITS}))}


def _java_files() -> dict[str, str]:
    """The Gradle and Maven fixture project, its report where Maven writes it."""
    project = JACOCO / "java-repo"
    files = {p.relative_to(project).as_posix(): p.read_text(encoding="utf-8")
             for p in project.rglob("*") if p.is_file()}
    files[MAVEN_REPORT] = (JACOCO / "maven-3.9.9.xml").read_text(encoding="utf-8")
    return files


def _compared(rows) -> list[tuple]:
    return sorted((r.path, r.long_name, r.start, r.end, r.ccn, r.cov, r.flag, r.crap, r.remedy)
                  for r in rows)


def _one_shot_rows(repo: Path, paths: list[str], artifact: str, fmt: str):
    from crapkit.cli.score import _inventory
    cfg = one_shot.config_from_flags(repo, paths, artifact, fmt)
    tracked, rows = _inventory(repo, cfg)
    return one_shot.scored_rows(repo, cfg, tracked, rows, repo / artifact)


# The JaCoCo lane carries the path_prefix init writes for Gradle and Maven;
# score has no such flag and finds the directory the report's package paths sit under.
@pytest.mark.parametrize(("files", "path", "language", "artifact", "parser", "prefix"), [
    (_rust_files, "rust", "rust", "lcov.info", "lcov", ""),
    (_calc_files, "src", "python", "lcov.info", "lcov", ""),
    (_java_files, "src/main/java", "java", MAVEN_REPORT, "jacoco", "src/main/java"),
], ids=["rust-lcov", "python-lcov", "java-jacoco"])
def test_scores_equal_crapkit_coverage_through_a_configured_lane(tmp_path, capsys, files, path,
                                                                language, artifact, parser, prefix):
    one = _repo(tmp_path / "one", files())
    configured = tmp_path / "configured"
    shutil.copytree(one, configured)
    lane = _LANE_TOML.format(path=path, language=language, artifact=artifact, parser=parser,
                             prefix=prefix)
    (configured / "crapkit.toml").write_text(lane, encoding="utf-8", newline="\n")
    assert main(["coverage", "--repo", str(configured), "--reuse-artifacts",
                 "--export", "scored.tsv"]) == 0
    expected = parse_scored_tsv((configured / "scored.tsv").read_text(encoding="utf-8"))
    scored = _one_shot_rows(one, [path], artifact, parser)
    capsys.readouterr()
    assert expected and _compared(scored) == _compared(expected)


def _java_class(name: str) -> str:
    return f"class {name} {{\n    int f() {{\n        return 1;\n    }}\n}}\n"


def _jacoco(*keys: str) -> str:
    """A JaCoCo report that ran line 3 of each package path in `keys`."""
    packages = "".join(
        f'<package name="{key.rpartition("/")[0]}"><sourcefile name="{key.rpartition("/")[2]}">'
        '<line nr="3" mi="0" ci="2" mb="0" cb="0"/></sourcefile></package>' for key in keys)
    return f'<?xml version="1.0"?><report name="t"><sessioninfo id="s"/>{packages}</report>\n'


def test_a_jacoco_report_is_read_under_the_directory_that_holds_most_of_its_paths(tmp_path, capsys):
    repo = _repo(tmp_path / "r", {
        "old/com/a/A.java": _java_class("A"), "src/main/java/com/a/A.java": _java_class("A"),
        "src/main/java/com/a/B.java": _java_class("B"),
        "jacoco.xml": _jacoco("com/a/A.java", "com/a/B.java")})
    scored = _one_shot_rows(repo, ["."], "jacoco.xml", "jacoco")
    capsys.readouterr()
    assert sorted((row.path, row.cov) for row in scored) == [
        ("old/com/a/A.java", 0.0), ("src/main/java/com/a/A.java", 1.0),
        ("src/main/java/com/a/B.java", 1.0)]


def test_a_report_whose_keys_name_tracked_files_is_read_as_written(tmp_path, capsys):
    # vendor/src/calc.py also ends in the report's src/calc.py; no prefix is sought.
    repo = _repo(tmp_path / "r", {**_calc_files(), "vendor/src/calc.py": CALC})
    scored = _one_shot_rows(repo, ["."], "lcov.info", "lcov")
    capsys.readouterr()
    assert sorted((row.path, row.long_name, round(row.cov, 2)) for row in scored) == [
        ("src/calc.py", "five( a , b , c , d )", 0.0), ("src/calc.py", "pick( a , b )", 0.67),
        ("vendor/src/calc.py", "five( a , b , c , d )", 0.0),
        ("vendor/src/calc.py", "pick( a , b )", 0.0)]


def test_a_jacoco_report_whose_paths_sit_under_no_tracked_file_exits_5(tmp_path, capsys):
    repo = _repo(tmp_path / "r", {"src/main/java/com/a/A.java": _java_class("A"),
                                  "jacoco.xml": _jacoco("org/b/A.java")})
    code = main(["score", ".", "--coverage", "jacoco.xml", "--repo", str(repo)])
    err = capsys.readouterr().err
    assert code == 5
    assert ("--coverage jacoco.xml measured 1 file(s), none of them a tracked source file under "
            "PATH .; it reports paths like org/b/A.java.") in err
    assert coverage_format._FORMATS["jacoco"].WRONG_TREE_FIX in err
