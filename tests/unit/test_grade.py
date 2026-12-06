"""Headline grade: one letter summarizing over-target density, or None when nothing was judged."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from cli_inproc_repo import APP_TS, commit_all, git, repo, seed_artifacts, template_repo  # noqa: F401
from crapkit.cli import main
from crapkit.digest import Totals, scope_rollup
from crapkit.score import grade

# Unmarked UTF-16 LE TypeScript: a permanent refusal from the analyzer.
UNREADABLE_ARROW = "export function f() { return 1; }\n".encode("utf-16-le").decode("latin-1")


def test_grade_boundaries():
    assert grade(0, 1) == "A+"
    assert grade(0, 100) == "A+"
    assert grade(1, 100) == "A"  # under 2%
    assert grade(2, 100) == "B"  # 2% is no longer an A
    assert grade(4, 100) == "B"
    assert grade(5, 100) == "C"
    assert grade(19, 100) == "D"
    assert grade(20, 100) == "F"


def test_grade_of_an_empty_run_is_none():
    assert grade(0, 0) is None


def _run(argv: list[str], root: Path, capsys) -> tuple[int, str, str]:
    code = main([*argv, "--repo", str(root)])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _empty_all_scopes(root: Path, form: str) -> None:
    toml = (root / "crapkit.toml").read_text(encoding="utf-8")
    if form == "dir-renamed":
        git(root, "mv", "src", "lib")
        git(root, "mv", "web", "web_moved")
    elif form == "scope-path-typo":
        toml = toml.replace('paths = ["src"]', 'paths = ["scr"]').replace(
            'paths = ["web"]', 'paths = ["wbe"]')
    elif form == "language-mismatch":
        toml = toml.replace('languages = ["typescript"]', 'languages = ["python"]')
    elif form == "every-file-unreadable":
        (root / "src" / "app.ts").write_text(UNREADABLE_ARROW, encoding="utf-8", newline="\n")
        (root / "web" / "ui.ts").write_text(UNREADABLE_ARROW, encoding="utf-8", newline="\n")
    elif form == "lane-unmeasured":
        git(root, "mv", "src", "lib")
    else:
        raise ValueError(form)
    (root / "crapkit.toml").write_text(toml, encoding="utf-8", newline="\n")
    commit_all(root, form)


@pytest.mark.parametrize("form", [
    "dir-renamed", "scope-path-typo", "language-mismatch",
    "every-file-unreadable", "lane-unmeasured",
])
def test_z9_variations_report_null_grade_and_no_grade_text(repo: Path, capsys, form: str):
    _empty_all_scopes(repo, form)
    seed_artifacts(repo)
    extra = ["--lane", "unit"] if form == "lane-unmeasured" else []

    code, out, err = _run(["coverage", "--reuse-artifacts", "--json", *extra], repo, capsys)
    doc = json.loads(out)
    unmeasured = set(doc["unmeasured_scopes"])
    judged_count = sum(b["functions"] for s, b in doc["by_scope"].items() if s not in unmeasured)

    assert (code, doc["status"], judged_count, doc["grade"]) == (0, "ok", 0, None), (doc, err)
    assert "warning: scope 'src'" in err, err

    code_txt, out_txt, err_txt = _run(["coverage", "--reuse-artifacts", *extra], repo, capsys)
    assert code_txt == 0
    assert "no grade: nothing scored" in out_txt, out_txt
    assert "grade A+" not in out_txt and "grade None" not in out_txt, out_txt
    assert "warning: scope 'src'" in err_txt, err_txt


def test_one_judged_function_under_ceiling_still_grades_a_plus(repo: Path, capsys):
    """Boundary: one judged function with zero over ceiling still earns A+."""
    (repo / "src" / "app.ts").write_text(
        "export function ok(x: number): number {\n  return x + 1;\n}\n",
        encoding="utf-8", newline="\n")
    git(repo, "rm", "-q", "web/ui.ts")
    toml = (repo / "crapkit.toml").read_text(encoding="utf-8")
    toml = toml.split("[[scope]]\nname = \"web\"")[0] + (
        '[[lane]]\nname = "unit"\ncommand = "python -c pass"\n'
        'artifact = "coverage/unit.json"\nparser = "istanbul"\nscopes = ["src"]\n')
    (repo / "crapkit.toml").write_text(toml, encoding="utf-8", newline="\n")
    commit_all(repo, "one function")
    seed_artifacts(repo, ui=False)

    code, out, _ = _run(["coverage", "--reuse-artifacts", "--json"], repo, capsys)
    doc = json.loads(out)
    assert (code, doc["status"], doc["functions"], doc["over_target"], doc["grade"]) == (
        0, "ok", 1, 0, "A+")

    code_txt, out_txt, _ = _run(["coverage", "--reuse-artifacts"], repo, capsys)
    assert code_txt == 0 and "grade A+" in out_txt and "no grade" not in out_txt


def test_scope_rollup_gives_null_to_empty_scope_beside_graded_scope():
    rollup = scope_rollup({
        "empty": Totals(functions=0, over_target=0, crap_load=0.0, avg=0.0, pct_over=0.0),
        "src": Totals(functions=100, over_target=2, crap_load=120.0, avg=1.2, pct_over=2.0),
    })

    assert rollup["empty"]["grade"] is None
    assert rollup["src"]["grade"] == "B"


def test_trend_json_over_empty_run_and_graded_run(repo: Path, capsys):
    """Store holding an empty run (0 functions) followed by a graded run."""
    _empty_all_scopes(repo, "dir-renamed")
    seed_artifacts(repo)
    code1, out1, _ = _run(["coverage", "--reuse-artifacts", "--json"], repo, capsys)
    assert code1 == 0 and json.loads(out1)["grade"] is None

    git(repo, "mv", "lib", "src")
    git(repo, "mv", "web_moved", "web")
    (repo / "src" / "app.ts").write_text(APP_TS, encoding="utf-8", newline="\n")
    commit_all(repo, "restore")
    seed_artifacts(repo)
    code2, out2, _ = _run(["coverage", "--reuse-artifacts", "--json"], repo, capsys)
    assert code2 == 0 and json.loads(out2)["grade"] == "A+"

    code_t, out_t, _ = _run(["trend", "--json"], repo, capsys)
    runs = json.loads(out_t)["runs"]
    assert code_t == 0 and len(runs) == 2
    assert runs[0]["functions"] == 0 and runs[0]["by_scope"] == {}
    assert runs[1]["functions"] > 0 and runs[1]["by_scope"]["src"]["grade"] == "A+"
