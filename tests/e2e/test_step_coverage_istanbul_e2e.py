"""`crapkit step-coverage` on TypeScript/JavaScript scopes with istanbul artifacts.

Uses a copy of tests/fixtures/mini_repo with a package.json, an ignored and
untracked node_modules holding a sentinel, and a [crapkit.step_coverage]
template running tests/fixtures/step_coverage_istanbul/replay.py over
artifacts recorded from vitest 5.0.2 (@vitest/coverage-v8 5.0.2) and
jest 30.5.2.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import git, git_commit_all, git_init_repo, run_cli

ROOT = Path(__file__).resolve().parents[2]
MINI_REPO = ROOT / "tests" / "fixtures" / "mini_repo"
FIXTURES = ROOT / "tests" / "fixtures" / "step_coverage_istanbul"
REPLAY = (FIXTURES / "replay.py").as_posix()
PY = Path(sys.executable).as_posix()
ARTIFACT = "coverage/coverage-final.json"
SENTINEL_REL = Path("pkg") / "sentinel.txt"
SENTINEL_TEXT = "live-node-modules-sentinel\n"

BAND_OF = (
    "\nexport function bandOf(score: number, curve: number): string {\n"
    "  if (curve > 10) {\n"
    "    curve = 10;\n"
    "  }\n"
    "  if (score + curve >= 90) {\n"
    '    return "top";\n'
    "  }\n"
    "  if (score + curve >= 50) {\n"
    '    return "middle";\n'
    "  }\n"
    "  if (score < 0) {\n"
    '    return "invalid";\n'
    "  }\n"
    '  return "bottom";\n'
    "}\n"
)
ZERO_TS = (
    "export function idle(x: number): number {\n"
    "  if (x > 0) {\n"
    "    return 1;\n"
    "  }\n"
    "  return 0;\n"
    "}\n"
)
UNLOADED_TS = (
    "export function fresh(x: number): number {\n"
    "  if (x > 0) {\n"
    "    return 1;\n"
    "  }\n"
    "  return 2;\n"
    "}\n"
)

RECORDINGS = {
    "vitest": ("vitest-5.0.2-untested.json", "vitest-5.0.2-tested.json"),
    "jest": ("jest-30.5.2-untested.json", "jest-30.5.2-tested.json"),
}
ROW = re.compile(
    r"^  (?P<path>\S+):(?P<line>\d+)  (?P<function>.+?)  ccn (?P<ccn>\d+)  "
    r"cov (?P<cov>\d+)%  crap (?P<crap>[\d.]+)  (?P<remedy>[\w-]+); (?P<said>.*)$"
)


def _rows(out: str) -> dict[str, dict]:
    rows = [match.groupdict() for match in map(ROW.match, out.splitlines()) if match]
    return {f"{row['path']}:{row['function'].split('(')[0].strip()}": row for row in rows}


def _append(repo: Path, rel: str, text: str) -> None:
    with open(repo / rel, "ab") as handle:
        handle.write(text.encode("utf-8"))


def _template(recording: str, *, extra: str = "", artifact: str = ARTIFACT) -> str:
    rec = (FIXTURES / recording).as_posix()
    tail = f" {extra}" if extra else ""
    return f'"{PY}" "{REPLAY}" "{rec}" "{artifact}"{tail}'


def _make_mini_repo(
    tmp_path: Path,
    template: str,
    *,
    with_node_modules: bool = True,
    tracked_node_modules: bool = False,
) -> tuple[Path, Path | None]:
    repo = tmp_path / "repo"
    shutil.copytree(MINI_REPO, repo, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".crapkit"))
    (repo / "package.json").write_text('{"name": "mini", "private": true}\n', encoding="utf-8")
    gitignore = ".crapkit/\ncoverage/\n" if tracked_node_modules else ".crapkit/\ncoverage/\nnode_modules/\n"
    (repo / ".gitignore").write_text(gitignore, encoding="utf-8")
    cfg = (repo / "crapkit.toml").read_text(encoding="utf-8")
    (repo / "crapkit.toml").write_text(
        f"{cfg.rstrip()}\n\n[crapkit.step_coverage]\nsrc = '{template}'\n",
        encoding="utf-8",
    )
    sentinel: Path | None = None
    if tracked_node_modules:
        sentinel = repo / "node_modules" / "tracked-pkg" / "marker.txt"
        sentinel.parent.mkdir(parents=True, exist_ok=True)
        sentinel.write_text("tracked-content\n", encoding="utf-8")
    git_init_repo(repo)
    git(repo, "config", "core.autocrlf", "false")
    git_commit_all(repo, "base")
    if with_node_modules and not tracked_node_modules:
        sentinel = repo / "node_modules" / SENTINEL_REL
        sentinel.parent.mkdir(parents=True, exist_ok=True)
        sentinel.write_text(SENTINEL_TEXT, encoding="utf-8")
    return repo, sentinel


def _git_stdout(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True, encoding="utf-8"
    ).stdout


def _assert_pool_has_no_link(repo: Path, rel: str = "node_modules") -> None:
    w0 = repo / ".crapkit" / "mutate-pool" / "w0"
    assert w0.is_dir()
    assert not os.path.lexists(w0 / rel)
    status = _git_stdout(w0, "status", "--porcelain", "--ignored")
    assert rel not in status


@pytest.mark.parametrize("runner", ["vitest", "jest"])
def test_untested_and_tested_recordings_zero_file_and_unloaded_file(tmp_path, on_a_host, runner):
    untested_rec, tested_rec = RECORDINGS[runner]
    repo, sentinel = _make_mini_repo(
        tmp_path,
        _template(untested_rec, extra="--require-file node_modules/pkg/sentinel.txt"),
    )
    _append(repo, "src/app.ts", BAND_OF)
    (repo / "src/zero.ts").write_text(ZERO_TS, encoding="utf-8")
    (repo / "src/unloaded.ts").write_text(UNLOADED_TS, encoding="utf-8")

    res = run_cli(repo, "step-coverage")
    assert res.returncode == 0, res.stdout + res.stderr
    rows = _rows(res.stdout)

    band = rows["src/app.ts:bandOf"]
    assert (band["line"], band["ccn"], band["cov"], band["crap"], band["remedy"]) == (
        "21", "5", "0", "30.0", "add-tests"
    )
    assert band["said"] == "changed lines no test ran: 22,23,25,26,28,29,31,32,34"

    zero = rows["src/zero.ts:idle"]
    assert (zero["line"], zero["ccn"], zero["cov"], zero["crap"]) == ("1", "2", "0", "6.0")
    assert "no test loads this file" not in zero["said"]
    assert zero["said"] == "changed lines no test ran: 2,3,5"

    unloaded = rows["src/unloaded.ts:fresh"]
    assert (unloaded["line"], unloaded["ccn"], unloaded["cov"], unloaded["crap"]) == ("1", "2", "0", "6.0")
    assert unloaded["said"] == "no test loads this file"

    assert sentinel.read_text(encoding="utf-8") == SENTINEL_TEXT
    _assert_pool_has_no_link(repo)

    # Switch to the tested recording: bandOf(95, 0) takes 2 of 8 arms -> cov 25%, crap 15.5.
    cfg = (repo / "crapkit.toml").read_text(encoding="utf-8")
    (repo / "crapkit.toml").write_text(
        cfg.replace(untested_rec, tested_rec),
        encoding="utf-8",
    )
    res_tested = run_cli(repo, "step-coverage")
    assert res_tested.returncode == 0, res_tested.stdout + res_tested.stderr
    tested_band = _rows(res_tested.stdout)["src/app.ts:bandOf"]
    assert (tested_band["cov"], tested_band["crap"]) == ("25", "15.5")
    assert tested_band["said"] == "changed lines no test ran: 23,28,29,31,32,34"
    assert sentinel.read_text(encoding="utf-8") == SENTINEL_TEXT
    _assert_pool_has_no_link(repo)


def test_lane_cwd_below_root_links_nested_node_modules(tmp_path, on_a_host):
    repo = tmp_path / "repo"
    (repo / "web" / "src").mkdir(parents=True)
    shutil.copyfile(MINI_REPO / "src" / "app.ts", repo / "web" / "src" / "app.ts")
    (repo / "web" / "package.json").write_text('{"name": "web", "private": true}\n', encoding="utf-8")
    (repo / ".gitignore").write_text(".crapkit/\nweb/coverage/\nweb/node_modules/\n", encoding="utf-8")
    tmpl = _template(
        "vitest-5.0.2-tested.json",
        artifact="coverage/coverage-final.json",
        extra="--require-file node_modules/pkg/sentinel.txt",
    )
    (repo / "crapkit.toml").write_text(
        '[crapkit]\ntarget = 6\n\n'
        '[[scope]]\nname = "web"\npaths = ["web/src"]\nlanguages = ["typescript"]\n\n'
        '[[lane]]\nname = "web-js"\ncwd = "web"\n'
        f"command = '{tmpl}'\n"
        'artifact = "web/coverage/coverage-final.json"\nparser = "istanbul"\nscopes = ["web"]\n\n'
        f"[crapkit.step_coverage]\nweb = '{tmpl}'\n",
        encoding="utf-8",
    )
    git_init_repo(repo)
    git(repo, "config", "core.autocrlf", "false")
    git_commit_all(repo, "base")

    sentinel = repo / "web" / "node_modules" / SENTINEL_REL
    sentinel.parent.mkdir(parents=True)
    sentinel.write_text(SENTINEL_TEXT, encoding="utf-8")
    _append(repo, "web/src/app.ts", BAND_OF)

    res = run_cli(repo, "step-coverage")
    assert res.returncode == 0, res.stdout + res.stderr
    band = _rows(res.stdout)["web/src/app.ts:bandOf"]
    assert (band["cov"], band["crap"]) == ("25", "15.5")
    assert sentinel.read_text(encoding="utf-8") == SENTINEL_TEXT
    _assert_pool_has_no_link(repo, "web/node_modules")


def test_tracked_node_modules_uses_checked_out_files_without_linking(tmp_path, on_a_host):
    repo, marker = _make_mini_repo(
        tmp_path,
        _template("vitest-5.0.2-untested.json", extra="--require-file node_modules/tracked-pkg/marker.txt"),
        tracked_node_modules=True,
    )
    _append(repo, "src/app.ts", BAND_OF)

    res = run_cli(repo, "step-coverage")
    assert res.returncode == 0, res.stdout + res.stderr
    assert "src/app.ts:bandOf" in _rows(res.stdout)
    assert marker.read_text(encoding="utf-8") == "tracked-content\n"
    w0 = repo / ".crapkit" / "mutate-pool" / "w0"
    assert (w0 / "node_modules" / "tracked-pkg" / "marker.txt").read_text(encoding="utf-8") == "tracked-content\n"
    assert _git_stdout(repo, "status", "--porcelain", "--", "node_modules") == ""


def test_missing_live_node_modules_names_missing_dir_then_runner_failure_exit_1_no_traceback(tmp_path, on_a_host):
    repo, _ = _make_mini_repo(
        tmp_path,
        _template("vitest-5.0.2-untested.json"),
        with_node_modules=False,
    )
    _append(repo, "src/app.ts", BAND_OF)

    res = run_cli(repo, "step-coverage")

    assert res.returncode == 1
    assert "Traceback" not in res.stderr and "Traceback" not in res.stdout
    err_lines = res.stderr.splitlines()
    missing_idx = next(i for i, line in enumerate(err_lines) if "node_modules" in line and "crapkit:" in line)
    runner_idx = next(i for i, line in enumerate(err_lines) if "Cannot find runner package in node_modules" in line)
    assert missing_idx < runner_idx, err_lines


def test_istanbul_keys_in_live_checkout_for_measured_file_are_refused(tmp_path, on_a_host):
    repo_dir = tmp_path / "repo"
    live_root = repo_dir.resolve().as_posix()
    repo, _ = _make_mini_repo(
        tmp_path,
        _template("vitest-5.0.2-untested.json", extra=f'--live-root "{live_root}"'),
    )
    _append(repo, "src/app.ts", BAND_OF)

    res = run_cli(repo, "step-coverage")

    assert res.returncode == 5
    assert "the tests loaded the live checkout, not the step's snapshot" in res.stderr


def test_istanbul_keys_for_unmeasured_live_files_and_live_node_modules_are_ignored(tmp_path, on_a_host):
    repo_dir = tmp_path / "repo"
    dep_file = repo_dir / "node_modules" / "some-pkg" / "index.js"
    unmodified = repo_dir / "src" / "other.ts"
    extra = (
        f'--extra-key "{dep_file.resolve().as_posix()}" '
        f'--extra-key "{unmodified.resolve().as_posix()}"'
    )
    repo, sentinel = _make_mini_repo(
        tmp_path,
        _template("vitest-5.0.2-tested.json", extra=extra),
    )
    dep_file.parent.mkdir(parents=True, exist_ok=True)
    dep_file.write_text("exports.dep = () => 1;\n", encoding="utf-8")
    unmodified.write_text("export function other(): number { return 1; }\n", encoding="utf-8")
    git_commit_all(repo, "add unmodified file")
    _append(repo, "src/app.ts", BAND_OF)

    res = run_cli(repo, "step-coverage")

    assert res.returncode == 0, res.stdout + res.stderr
    rows = _rows(res.stdout)
    assert list(rows) == ["src/app.ts:bandOf"]
    assert (rows["src/app.ts:bandOf"]["cov"], rows["src/app.ts:bandOf"]["crap"]) == ("25", "15.5")
    assert "some-pkg" not in res.stdout and "other.ts" not in res.stdout
    assert sentinel.read_text(encoding="utf-8") == SENTINEL_TEXT
