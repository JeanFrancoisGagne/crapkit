"""`crapkit step-coverage --json`: fresh install and upgrade from N-1, Linux and Windows.

Fresh: pip venv, demo fixture (`py-pytest`), the `[crapkit.step_coverage]` template
read from docs/configuration.md through docsnip, and the answer read as schema 2 JSON.

Upgrade: N-1 installed and adopted, then upgraded to the candidate offline. With no
template, doctor emits at most the expected analysis-version upgrade warning (no
step-coverage warning) and `step-coverage --json` exits 3 naming
`[crapkit.step_coverage]`; after writing the template, the answer reads as in the
fresh cell.

In the Linux container image each cell reads `crapkit.toml` rather than assuming
whether `init` wrote `container_ok`, asserts the container refusal (exit 3) without
it, and asserts the JSON answer with it.
"""
from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

from kit import docsnip, installers, profiles, repos, state, wheels
from kit.cells import cell

PACKET = "m6-step-coverage-06"
PIP = "pip in the active environment"
USE_CASES = "step-coverage --json, container guard, upgrade"
DOC_PAGE = "docs/configuration.md"
DOC_HEADING = "Advanced: per-step coverage"
CONTAINER_LINE = re.compile(r"^container_ok\s*=\s*true\s*\n?", re.MULTILINE)
STEP_EDIT = (
    "\n\ndef bonus_tier(score):\n"
    "    if score >= 90:\n"
    "        return 'gold'\n"
    "    if score >= 70:\n"
    "        return 'silver'\n"
    "    return 'bronze'\n"
)


def _doc_template() -> str:
    """The Python step_coverage template verbatim from docs/configuration.md."""
    block = docsnip.fence(DOC_PAGE, DOC_HEADING, contains="[crapkit.step_coverage]")
    parsed = tomllib.loads(block.text)
    return parsed["crapkit"]["step_coverage"]["pkg"]


def _write_step_template(repo: Path) -> None:
    """Append `[crapkit.step_coverage]` for the repo's Python scope from the docs."""
    config_path = repo / "crapkit.toml"
    text = config_path.read_text(encoding="utf-8")
    parsed = tomllib.loads(text)
    scope = parsed["scope"][0]["name"]
    lane = parsed["lane"][0]
    template = _doc_template().replace(".crapkit/cov/py.json", lane["artifact"])
    suffix = f"\n[crapkit.step_coverage]\n{scope} = {json.dumps(template)}\n"
    config_path.write_text(text.rstrip() + "\n" + suffix, encoding="utf-8", newline="\n")


def _without_container_ok(repo: Path) -> str:
    """Remove any `container_ok = true` from crapkit.toml and return the original text."""
    config_path = repo / "crapkit.toml"
    original = config_path.read_text(encoding="utf-8")
    config_path.write_text(CONTAINER_LINE.sub("", original), encoding="utf-8", newline="\n")
    return original


def _ensure_container_ok(repo: Path) -> None:
    """Ensure the first lane carries `container_ok = true` without assuming init wrote it."""
    config_path = repo / "crapkit.toml"
    if "container_ok" not in config_path.read_text(encoding="utf-8"):
        profiles.allow_container_lane(repo)


def _apply_step_edit(repo: Path) -> None:
    grade = repo / "calc" / "grade.py"
    grade.write_text(grade.read_text(encoding="utf-8") + STEP_EDIT, encoding="utf-8", newline="\n")


def _assert_step_answer(box, repo: Path) -> None:
    if installers.in_container():
        saved = _without_container_ok(repo)
        refused = box.run(["crapkit", "step-coverage", "--json"], cwd=repo, expect=3)
        err_doc = json.loads(refused.stdout)
        assert (err_doc["schema"], err_doc["status"], err_doc["exit"]) == (2, "error", 3)
        assert err_doc["error"]["kind"] == "config"
        assert "container_ok" in err_doc["error"]["message"], err_doc
        (repo / "crapkit.toml").write_text(saved, encoding="utf-8", newline="\n")
        _ensure_container_ok(repo)

    step = box.run(["crapkit", "step-coverage", "--json"], cwd=repo, expect=0)
    step_answer = json.loads(step.stdout)
    assert (step_answer["schema"], step_answer["status"], step_answer["exit"], step_answer["writes_run"]) == (2, "ok", 0, False)
    assert len(step_answer["scopes"]) == 1 and step_answer["scopes"][0]["runner_exit"] == 0
    assert step_answer["unread_files"] == []
    names = [row["function"].split("(")[0].strip() for row in step_answer["functions"]]
    assert names == ["bonus_tier"], step_answer
    row = step_answer["functions"][0]
    assert (row["path"], row["ccn"], row["cov"], row["loaded"]) == ("calc/grade.py", 3, 0.0, True)


def _assert_last_moved(box, repo: Path) -> None:
    fresh = json.loads(box.run(["crapkit", "step-coverage", "--last", "--json"], cwd=repo, expect=0).stdout)
    assert (fresh["schema"], fresh["status"], fresh["exit"], fresh["delivery"]) == (2, "ok", 0, "fresh")
    assert fresh["moved_files"] == [] and fresh["git_error"] is None and fresh["reused"] is False

    grade = repo / "calc" / "grade.py"
    grade.write_text(grade.read_text(encoding="utf-8") + "\n# moved after measurement\n",
                     encoding="utf-8", newline="\n")
    moved = json.loads(box.run(["crapkit", "step-coverage", "--last", "--json"], cwd=repo, expect=0).stdout)
    assert (moved["schema"], moved["status"], moved["exit"], moved["delivery"]) == (2, "ok", 0, "moved")
    assert moved["moved_files"] == ["calc/grade.py"]
    assert moved["git_error"] is None and moved["reused"] is False


def _fresh_py(box, templates, candidate) -> None:
    install = installers.pip_extra(box, "3.12")
    assert candidate.version in install.run(box, box.root, "--version").stdout
    repo = repos.checkout(box, "py-pytest", cache=templates)
    box.run(["crapkit", "init"], cwd=repo, expect=0)
    profiles.commit(box, repo, "adopt crapkit")
    _write_step_template(repo)
    _apply_step_edit(repo)
    _assert_step_answer(box, repo)
    _assert_last_moved(box, repo)


def _doctor_warnings(box, repo: Path) -> list[str]:
    res = box.run(["crapkit", "doctor", "--json"], cwd=repo, expect=0)
    return [w for w in json.loads(res.stdout)["warnings"] if "crapkit launchers" not in w]


def _recorded_py_analysis(repo: Path) -> int:
    text = (repo / "crapkit-ratchet.tsv").read_text(encoding="utf-8")
    first = text.splitlines()[0]
    if "crapkit-analysis=" in first:
        return state.analysis_of(first)
    match = re.search(r"^#scope\t[^\t]+\tanalysis\b[^;\n]*\bpython=(\d+)", text, re.MULTILINE)
    assert match is not None, text
    return int(match.group(1))


def _is_stamp_upgrade_warning(warning: str, old_analysis: int, new_analysis: int) -> bool:
    refusal = f"python {state.stamp_refusal(old_analysis, new_analysis)}"
    return "ratchet marks were recorded under [" in warning and refusal in warning


def _assert_upgrade_doctor_warnings(
    box, repo: Path, candidate, before_warnings: list[str], old_analysis: int
) -> None:
    after_warnings = _doctor_warnings(box, repo)
    new_analysis = state.analysis_version(candidate, "python")
    if old_analysis == new_analysis:
        assert after_warnings == before_warnings
        return
    stamp_warnings = [w for w in after_warnings if _is_stamp_upgrade_warning(w, old_analysis, new_analysis)]
    other_warnings = [w for w in after_warnings if w not in stamp_warnings]
    assert len(stamp_warnings) == 1, after_warnings
    assert other_warnings == before_warnings


def _upgrade_py(box, templates, candidate, record_property) -> None:
    n1 = wheels.n_minus_1()
    record_property("n_minus_1", n1)
    state.pip_venv(box, "3.12")
    state.pip_install(box, f"crapkit[py]=={n1}")
    assert n1 in box.run(["crapkit", "--version"], expect=0).stdout
    repo = repos.checkout(box, "py-pytest", cache=templates)
    box.run(["crapkit", "init"], cwd=repo, expect=0)
    if installers.in_container():
        _ensure_container_ok(repo)
    box.run(["crapkit", "coverage"], cwd=repo, expect=0)
    box.run(["crapkit", "ratchet", "seed"], cwd=repo, expect=0)
    profiles.commit(box, repo, "adopt crapkit under n-1")
    before_warnings = _doctor_warnings(box, repo)
    old_analysis = _recorded_py_analysis(repo)

    state.upgrade_to(box, repo, candidate, state.upgrade_line(PIP))
    _assert_upgrade_doctor_warnings(box, repo, candidate, before_warnings, old_analysis)

    brief_no_tmpl = json.loads(
        box.run(["crapkit", "brief", "calc/grade.py", "grade", "--json"], cwd=repo, expect=0).stdout
    )
    assert brief_no_tmpl["commands"]["step_coverage"] is None
    assert "step_coverage_note" not in brief_no_tmpl["commands"]

    _apply_step_edit(repo)
    missing = box.run(["crapkit", "step-coverage", "--json"], cwd=repo, expect=3)
    err_doc = json.loads(missing.stdout)
    assert (err_doc["schema"], err_doc["status"], err_doc["exit"]) == (2, "error", 3)
    assert "[crapkit.step_coverage]" in err_doc["error"]["message"], err_doc

    _write_step_template(repo)
    brief_with_tmpl = json.loads(
        box.run(["crapkit", "brief", "calc/grade.py", "grade", "--json"], cwd=repo, expect=0).stdout
    )
    assert brief_with_tmpl["commands"]["step_coverage"] == "crapkit step-coverage calc/grade.py"
    _assert_step_answer(box, repo)


@cell("lin-step-coverage-py-fresh", channel="pip venv", harness="none",
      scenario="fresh: pip venv, py-pytest, docsnip template, container guard + step-coverage --json",
      use_cases=USE_CASES, os="linux", image="core", cadence="nightly", packet=PACKET)
def test_step_coverage_py_fresh_linux(box, templates, candidate):
    assert installers.in_container(), "a container cell: the guard is its scenario"
    _fresh_py(box, templates, candidate)


@cell("lin-step-coverage-py-upgrade", channel="pip venv", harness="none",
      scenario="upgrade: N-1 adopted, offline pip upgrade, exit 3 without template, then step-coverage --json",
      use_cases=USE_CASES, os="linux", image="core", cadence="nightly", packet=PACKET)
def test_step_coverage_py_upgrade_linux(box, templates, candidate, record_property):
    assert installers.in_container(), "a container cell: the guard is its scenario"
    _upgrade_py(box, templates, candidate, record_property)


@cell("win-step-coverage-py-fresh", channel="pip venv", harness="none",
      scenario="fresh: pip venv, py-pytest, docsnip template, step-coverage --json natively on Windows",
      use_cases=USE_CASES, os="windows", image=None, cadence="nightly", packet=PACKET)
def test_step_coverage_py_fresh_windows(box, templates, candidate):
    _fresh_py(box, templates, candidate)


@cell("win-step-coverage-py-upgrade", channel="pip venv", harness="none",
      scenario="upgrade: N-1 adopted, offline pip upgrade, exit 3 without template, then step-coverage --json",
      use_cases=USE_CASES, os="windows", image=None, cadence="nightly", packet=PACKET)
def test_step_coverage_py_upgrade_windows(box, templates, candidate, record_property):
    _upgrade_py(box, templates, candidate, record_property)


# --- JS/TS fresh cells: vitest and jest with linked node_modules (m6-step-coverage-08) ---

JS_USE_CASES = "step-coverage --json, istanbul, node_modules link"
TS_STEP_EDIT = (
    "\nexport function bonusTier(score: number): string {\n"
    "  if (score >= 90) {\n"
    '    return "gold";\n'
    "  }\n"
    "  if (score >= 70) {\n"
    '    return "silver";\n'
    "  }\n"
    '  return "bronze";\n'
    "}\n"
)
JS_STEP_EDIT = (
    "\nfunction bonusTier(score) {\n"
    "  if (score >= 90) {\n"
    '    return "gold";\n'
    "  }\n"
    "  if (score >= 70) {\n"
    '    return "silver";\n'
    "  }\n"
    '  return "bronze";\n'
    "}\n"
)
SENTINEL_TEXT = "step-coverage-node-modules-sentinel\n"
OFFLINE_ENV = {"npm_config_offline": "true"}


def _write_js_step_template(repo: Path, runner: str) -> None:
    config_path = repo / "crapkit.toml"
    text = config_path.read_text(encoding="utf-8")
    parsed = tomllib.loads(text)
    scope = parsed["scope"][0]["name"]
    cov_dir = Path(parsed["lane"][0]["artifact"]).parent.as_posix()
    if runner == "vitest":
        template = f"npx vitest run --coverage --coverage.reporter=json --coverage.reportsDirectory={cov_dir}"
    else:
        template = f"npx jest --coverage --coverageReporters=json --coverageDirectory={cov_dir}"
    suffix = f"\n[crapkit.step_coverage]\n{scope} = {json.dumps(template)}\n"
    config_path.write_text(text.rstrip() + "\n" + suffix, encoding="utf-8", newline="\n")


def _assert_js_step_and_differential(box, repo: Path, rel_source: str) -> None:
    sentinel = repo / "node_modules" / ".crapkit-step-sentinel"
    sentinel.write_text(SENTINEL_TEXT, encoding="utf-8")

    step = box.run(["crapkit", "step-coverage", "--json"], cwd=repo, env=OFFLINE_ENV, expect=0)
    step_answer = json.loads(step.stdout)
    assert (step_answer["schema"], step_answer["status"], step_answer["exit"], step_answer["writes_run"]) == (2, "ok", 0, False)
    assert len(step_answer["scopes"]) == 1 and step_answer["scopes"][0]["runner_exit"] == 0
    assert step_answer["unread_files"] == []
    names = [row["function"].split("(")[0].strip() for row in step_answer["functions"]]
    assert names == ["bonusTier"], step_answer
    row = step_answer["functions"][0]
    assert (row["path"], row["ccn"], row["cov"], row["loaded"]) == (rel_source, 3, 0.0, True)
    assert sentinel.read_text(encoding="utf-8") == SENTINEL_TEXT

    # Differential: commit the same tree and compare against `coverage` + `worklist --json`.
    profiles.commit(box, repo, "add bonusTier")
    box.run(["crapkit", "coverage"], cwd=repo, env=OFFLINE_ENV, expect=0)
    worklist = json.loads(box.run(["crapkit", "worklist", "--json"], cwd=repo, expect=0).stdout)
    listed = {item["function"].split("(")[0].strip(): item for item in worklist["active"]}
    assert "bonusTier" in listed, worklist
    wl = listed["bonusTier"]
    assert (wl["ccn"], wl["cov"], round(wl["crap"], 1)) == (row["ccn"], row["cov"], round(row["crap"], 1))
    assert sentinel.read_text(encoding="utf-8") == SENTINEL_TEXT


def _fresh_vitest(box, templates, candidate) -> None:
    install = installers.pip_extra(box, "3.12")
    assert candidate.version in install.run(box, box.root, "--version").stdout
    repo = repos.checkout(box, "ts-vitest-only", cache=templates)
    box.run(["npm", "ci", "--offline", "--ignore-scripts", "--no-audit", "--no-fund"], cwd=repo, expect=0)
    major = json.loads((repo / "package.json").read_text(encoding="utf-8"))["devDependencies"]["vitest"].split(".")[0]
    box.run(["npm", "i", "-D", f"@vitest/coverage-v8@{major}", "--offline", "--ignore-scripts", "--no-audit", "--no-fund"],
            cwd=repo, expect=0)
    box.run(["crapkit", "init"], cwd=repo, expect=0)
    profiles.commit(box, repo, "adopt crapkit")
    _write_js_step_template(repo, "vitest")
    grade = repo / "src" / "grade.ts"
    grade.write_text(grade.read_text(encoding="utf-8") + TS_STEP_EDIT, encoding="utf-8", newline="\n")
    _assert_js_step_and_differential(box, repo, "src/grade.ts")


def _fresh_jest(box, templates, candidate) -> None:
    install = installers.pip_extra(box, "3.12")
    assert candidate.version in install.run(box, box.root, "--version").stdout
    repo = repos.checkout(box, "jest", cache=templates)
    box.run(["npm", "ci", "--offline", "--ignore-scripts", "--no-audit", "--no-fund"], cwd=repo, expect=0)
    box.run(["crapkit", "init"], cwd=repo, expect=0)
    profiles.commit(box, repo, "adopt crapkit")
    _write_js_step_template(repo, "jest")
    grade = repo / "src" / "grade.js"
    text = grade.read_text(encoding="utf-8")
    grade.write_text(text.replace("module.exports = { grade };", JS_STEP_EDIT + "module.exports = { grade, bonusTier };"),
                     encoding="utf-8", newline="\n")
    _assert_js_step_and_differential(box, repo, "src/grade.js")


@cell("lin-step-coverage-vitest-fresh", channel="pip venv", harness="none (node)",
      scenario="fresh: pip venv, ts-vitest-only, offline npm ci + coverage-v8, npx vitest step-coverage --json + differential",
      use_cases=JS_USE_CASES, os="linux", image="core", cadence="nightly", packet=PACKET)
def test_step_coverage_vitest_fresh_linux(box, templates, candidate):
    _fresh_vitest(box, templates, candidate)


@cell("win-step-coverage-vitest-fresh", channel="pip venv", harness="none (node)",
      scenario="fresh: pip venv, ts-vitest-only, offline npm ci + coverage-v8, npx vitest step-coverage --json on Windows",
      use_cases=JS_USE_CASES, os="windows", image=None, cadence="nightly", packet=PACKET)
def test_step_coverage_vitest_fresh_windows(box, templates, candidate):
    _fresh_vitest(box, templates, candidate)


@cell("lin-step-coverage-jest-fresh", channel="pip venv", harness="none (node)",
      scenario="fresh: pip venv, jest, offline npm ci, npx jest step-coverage --json + differential",
      use_cases=JS_USE_CASES, os="linux", image="core", cadence="nightly", packet=PACKET)
def test_step_coverage_jest_fresh_linux(box, templates, candidate):
    _fresh_jest(box, templates, candidate)


@cell("win-step-coverage-jest-fresh", channel="pip venv", harness="none (node)",
      scenario="fresh: pip venv, jest, offline npm ci, npx jest step-coverage --json on Windows",
      use_cases=JS_USE_CASES, os="windows", image=None, cadence="nightly", packet=PACKET)
def test_step_coverage_jest_fresh_windows(box, templates, candidate):
    _fresh_jest(box, templates, candidate)
