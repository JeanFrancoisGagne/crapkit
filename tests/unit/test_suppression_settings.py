"""Coverage-setting edits listed under verify's Suppression row.

Each edit to coverage.py's omit/exclude settings (pyproject.toml, .coveragerc,
setup.cfg, tox.ini), a lane's `--cov` words (read through lane_command.pytest_step),
or crapkit.toml's `[exclude]` globs and scope `paths` produces one Suppression
item with `line=None`, `setting` naming the file and option, `marker` naming
the change (`added`, `changed`, `removed` or `unreadable`), and `text` holding
the new value (or why a side could not be read).

Three checks:
1. A hand table of (basis, tree) config pairs to expected Suppression items.
2. `coverage.Coverage(config_file=...)` reading both sides as the oracle for
   `omit`, `exclude_lines` and `exclude_also`.
3. Report-only behavior, text lines, comment bullets and verifying's diff seam.
"""
from __future__ import annotations

from functools import lru_cache
import importlib.util
import json
from pathlib import Path
import subprocess

import pytest

from crapkit import verify
from crapkit.cli import verifying
from crapkit.config import load_config_text
from crapkit.verify import GateViolation, Suppression, added_suppressions

BUILDER = Path(__file__).resolve().parents[2] / "tools" / "action" / "comment.py"

BASE_CRAPKIT = """[crapkit]
target = 6

[[scope]]
name = "pkg"
paths = ["src/pkg", "src/extra"]
languages = ["python"]

[exclude]
globs = ["tests/**"]

[[lane]]
name = "py"
command = "python -m pytest --cov=src/pkg --cov-branch --cov-report=json:.crapkit/cov/py.json"
artifact = ".crapkit/cov/py.json"
parser = "coveragepy"
scopes = ["pkg"]
"""


@lru_cache(maxsize=None)
def builder():
    """The Action comment builder, loaded by path."""
    spec = importlib.util.spec_from_file_location("crapkit_action_comment_settings", BUILDER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def detect(path: str, basis: str | bytes | None, tree: str | bytes | None,
           *, dirty: set[str] = frozenset()) -> list[Suppression]:
    return added_suppressions({}, (), dirty, {path: (basis, tree)})


# --- hand table of setting pairs to items -------------------------------------------

HAND_TABLE = [
    pytest.param(
        "pyproject.toml",
        "[tool.coverage.run]\nomit = [\"tests/*\"]\n",
        "[tool.coverage.run]\nomit = [\"tests/*\", \"src/hard.py\"]\n",
        [Suppression("pyproject.toml", None, "changed", "tests/*, src/hard.py",
                     "pyproject.toml [tool.coverage.run] omit")],
        id="pyproject-run-omit",
    ),
    pytest.param(
        "pyproject.toml",
        "[project]\nname = \"demo\"\n",
        "[project]\nname = \"demo\"\n[tool.coverage.report]\nomit = [\"src/hard.py\"]\n",
        [Suppression("pyproject.toml", None, "added", "src/hard.py",
                     "pyproject.toml [tool.coverage.report] omit")],
        id="pyproject-report-omit",
    ),
    pytest.param(
        "pyproject.toml",
        "[tool.coverage.report]\nexclude_lines = [\"pragma: no cover\"]\n",
        "[tool.coverage.report]\nexclude_lines = [\"pragma: no cover\", \"if debug:\"]\n",
        [Suppression("pyproject.toml", None, "changed", "pragma: no cover, if debug:",
                     "pyproject.toml [tool.coverage.report] exclude_lines")],
        id="pyproject-exclude-lines",
    ),
    pytest.param(
        "pyproject.toml",
        "[project]\nname = \"demo\"\n",
        "[project]\nname = \"demo\"\n[tool.coverage.report]\nexclude_also = [\"raise NotImplementedError\"]\n",
        [Suppression("pyproject.toml", None, "added", "raise NotImplementedError",
                     "pyproject.toml [tool.coverage.report] exclude_also")],
        id="pyproject-exclude-also",
    ),
    pytest.param(
        ".coveragerc",
        "[run]\nomit = tests/*\n",
        "[run]\nomit =\n    tests/*\n    src/hard.py\n",
        [Suppression(".coveragerc", None, "changed", "tests/*, src/hard.py",
                     ".coveragerc [run] omit")],
        id="coveragerc-omit",
    ),
    pytest.param(
        "setup.cfg",
        "[metadata]\nname = demo\n",
        "[metadata]\nname = demo\n[coverage:report]\nexclude_lines =\n    pragma: no cover\n    if debug:\n",
        [Suppression("setup.cfg", None, "added", "pragma: no cover, if debug:",
                     "setup.cfg [coverage:report] exclude_lines")],
        id="setup-cfg-exclude-lines",
    ),
    pytest.param(
        "tox.ini",
        "[tox]\nenvlist = py312\n",
        "[tox]\nenvlist = py312\n[coverage:run]\nomit = src/hard.py, src/gen/*\n",
        [Suppression("tox.ini", None, "added", "src/hard.py, src/gen/*",
                     "tox.ini [coverage:run] omit")],
        id="tox-ini-omit",
    ),
    pytest.param(
        "crapkit.toml",
        BASE_CRAPKIT,
        BASE_CRAPKIT.replace("--cov-branch", "--cov-branch --cov-config=x"),
        [Suppression("crapkit.toml", None, "changed",
                     "--cov=src/pkg --cov-branch --cov-config=x --cov-report=json:.crapkit/cov/py.json",
                     "crapkit.toml lane py --cov")],
        id="lane-gains-cov-config",
    ),
    pytest.param(
        "crapkit.toml",
        BASE_CRAPKIT,
        BASE_CRAPKIT.replace("--cov=src/pkg ", ""),
        [Suppression("crapkit.toml", None, "changed",
                     "--cov-branch --cov-report=json:.crapkit/cov/py.json",
                     "crapkit.toml lane py --cov")],
        id="lane-loses-cov-pkg",
    ),
    pytest.param(
        "crapkit.toml",
        BASE_CRAPKIT,
        BASE_CRAPKIT.replace('globs = ["tests/**"]', 'globs = ["tests/**", "src/pkg/hard.py"]'),
        [Suppression("crapkit.toml", None, "changed", "tests/**, src/pkg/hard.py",
                     "crapkit.toml [exclude] globs")],
        id="crapkit-new-exclude-glob",
    ),
    pytest.param(
        "crapkit.toml",
        BASE_CRAPKIT,
        BASE_CRAPKIT.replace('paths = ["src/pkg", "src/extra"]', 'paths = ["src/pkg"]'),
        [Suppression("crapkit.toml", None, "changed", "src/pkg",
                     "crapkit.toml scope pkg paths")],
        id="crapkit-narrowed-scope-paths",
    ),
    pytest.param(
        "pyproject.toml",
        '[project]\nname = "demo"\nversion = "0.1.0"\n',
        '[project]\nname = "demo"\nversion = "0.2.0"\n',
        [],
        id="unrelated-pyproject-version-bump",
    ),
    pytest.param(
        ".coveragerc",
        None,
        "[run]\nomit = src/hard.py\n[report]\nexclude_lines =\n    pragma: no cover\n",
        [Suppression(".coveragerc", None, "added", "src/hard.py", ".coveragerc [run] omit"),
         Suppression(".coveragerc", None, "added", "pragma: no cover", ".coveragerc [report] exclude_lines")],
        id="new-coveragerc-lists-added",
    ),
    pytest.param(
        ".coveragerc",
        "[run]\nomit = src/hard.py\n[report]\nexclude_also =\n    if TYPE_CHECKING:\n",
        None,
        [Suppression(".coveragerc", None, "removed", "", ".coveragerc [run] omit"),
         Suppression(".coveragerc", None, "removed", "", ".coveragerc [report] exclude_also")],
        id="deleted-coveragerc-lists-removed",
    ),
]


@pytest.mark.parametrize("path, basis, tree, expected", HAND_TABLE)
def test_hand_table_of_setting_pairs(path, basis, tree, expected):
    assert detect(path, basis, tree) == expected


def test_bash_c_lane_command_is_read_through_lane_command_tokens():
    before = BASE_CRAPKIT.replace(
        'command = "python -m pytest --cov=src/pkg --cov-branch --cov-report=json:.crapkit/cov/py.json"',
        'command = "bash -c \\"python -m pytest --cov=src/pkg --cov-report=json:.crapkit/cov/py.json\\""',
    )
    after = before.replace("--cov=src/pkg", "--cov=src/pkg --cov-config=custom.ini")

    listed = detect("crapkit.toml", before, after)

    assert listed == [Suppression(
        "crapkit.toml", None, "changed",
        "--cov=src/pkg --cov-config=custom.ini --cov-report=json:.crapkit/cov/py.json",
        "crapkit.toml lane py --cov",
    )]


def test_space_separated_cov_option_value_is_kept_with_its_flag():
    before = BASE_CRAPKIT.replace("--cov=src/pkg", "--cov src/pkg")
    after = before.replace("--cov src/pkg", "--cov src/other --cov-config .cov")

    listed = detect("crapkit.toml", before, after)

    assert listed == [Suppression(
        "crapkit.toml", None, "changed",
        "--cov src/other --cov-config .cov --cov-branch --cov-report=json:.crapkit/cov/py.json",
        "crapkit.toml lane py --cov",
    )]


def test_bare_cov_flag_and_lane_without_cov_or_exclude_globs():
    no_exclude = BASE_CRAPKIT.replace('[exclude]\nglobs = ["tests/**"]\n\n', "")
    no_cov = no_exclude.replace(
        "python -m pytest --cov=src/pkg --cov-branch --cov-report=json:.crapkit/cov/py.json",
        "python -m pytest",
    )
    bare_cov = no_cov.replace("python -m pytest", "python -m pytest --cov")
    bare_before_flag = no_cov.replace("python -m pytest", "python -m pytest --cov -q")
    no_cov_flag = no_cov.replace("python -m pytest", "python -m pytest --no-cov")
    trailing_value = no_cov.replace("python -m pytest", "python -m pytest -q --cov src/pkg")

    assert detect("crapkit.toml", no_cov, no_cov) == []
    assert detect("crapkit.toml", no_cov, bare_cov) == [
        Suppression("crapkit.toml", None, "added", "--cov", "crapkit.toml lane py --cov"),
    ]
    assert detect("crapkit.toml", no_cov, bare_before_flag) == [
        Suppression("crapkit.toml", None, "added", "--cov", "crapkit.toml lane py --cov"),
    ]
    assert detect("crapkit.toml", no_cov, no_cov_flag) == [
        Suppression("crapkit.toml", None, "added", "--no-cov", "crapkit.toml lane py --cov"),
    ]
    assert detect("crapkit.toml", no_cov, trailing_value) == [
        Suppression("crapkit.toml", None, "added", "--cov src/pkg", "crapkit.toml lane py --cov"),
    ]


def test_prefixed_ini_configs_ignore_bare_sections_and_keep_commas_in_regex_options():
    assert detect("setup.cfg", "", "[run]\nomit = a.py\n") == []
    assert detect("tox.ini", "", "[report]\nexclude_lines =\n    if debug:\n") == []
    assert detect(".coveragerc", "", "[report]\nexclude_lines =\n    foo{1,2}\n") == [
        Suppression(".coveragerc", None, "added", "foo{1,2}", ".coveragerc [report] exclude_lines"),
    ]
    assert detect("setup.cfg", "", "[coverage:report]\nexclude_also =\n    bar{3,4}\n") == [
        Suppression("setup.cfg", None, "added", "bar{3,4}", "setup.cfg [coverage:report] exclude_also"),
    ]


def test_toml_regex_options_clean_lines_while_omit_preserves_list_entries():
    exclude_after = '[tool.coverage.report]\nexclude_lines = ["  pragma: no cover  ", "   ", "if debug:"]\n'
    omit_after = '[tool.coverage.run]\nomit = ["  src/spaced.py  "]\n'

    assert detect("pyproject.toml", "", exclude_after) == [
        Suppression("pyproject.toml", None, "added", "pragma: no cover, if debug:",
                    "pyproject.toml [tool.coverage.report] exclude_lines"),
    ]
    assert detect("pyproject.toml", "", omit_after) == [
        Suppression("pyproject.toml", None, "added", "  src/spaced.py  ",
                    "pyproject.toml [tool.coverage.run] omit"),
    ]


def test_unreadable_config_message_names_sides_separator_and_exact_parse_detail():
    (both,) = detect("pyproject.toml", "[tool.coverage]\nrun = 1\n", "[tool.coverage.run]\nomit = [123]\n")
    (ini_bad,) = detect(".coveragerc", "no_section = 1\n", "[run]\nomit = a.py\n")

    assert both.text == (
        "could not be read (basis: [tool.coverage.run] must be a table; "
        "tree: omit must be a list of strings)"
    )
    assert ini_bad.text.startswith("could not be read (basis: File contains no section headers.")
    assert "basis: None" not in ini_bad.text


def test_unrelated_crapkit_and_lane_edits_list_nothing():
    after = BASE_CRAPKIT.replace("target = 6", "target = 8").replace("pytest ", "pytest -q ")

    assert detect("crapkit.toml", BASE_CRAPKIT, after) == []


def test_unknown_config_name_is_ignored():
    assert detect("notes.txt", "a", "b") == []


# --- unparseable / undecodable configs ----------------------------------------------

@pytest.mark.parametrize("path, basis, tree, side", [
    ("pyproject.toml", "[tool.coverage.run]\nomit = [", "[project]\nname = \"x\"\n", "basis"),
    ("pyproject.toml", "[project]\nname = \"x\"\n", "[tool.coverage.run]\nomit = [", "tree"),
    ("pyproject.toml", "[tool.coverage.run]\nomit = \"not-a-list\"\n", "[project]\nname = \"x\"\n", "basis"),
    ("pyproject.toml", "[tool.coverage.run]\nomit = [123]\n", "[project]\nname = \"x\"\n", "basis"),
    ("pyproject.toml", "[tool.coverage]\nrun = 1\n", "[project]\nname = \"x\"\n", "basis"),
    (".coveragerc", "no_section = 1\n", "[run]\nomit = a.py\n", "basis"),
    ("setup.cfg", "[coverage:run]\nomit = a.py\n", "[broken", "tree"),
    ("tox.ini", "[broken", "[broken", "basis"),
    ("crapkit.toml", "[crapkit\ntarget = 6", BASE_CRAPKIT, "basis"),
    ("crapkit.toml", BASE_CRAPKIT, "not valid toml [", "tree"),
    ("pyproject.toml", b"\xff\xfe[tool.coverage.run]\n", b"[project]\nname = 'x'\n", "basis"),
    (".coveragerc", b"[run]\nomit = a.py\n", b"[run]\nomit = caf\xe9.py\n", "tree"),
])
def test_an_unreadable_config_on_either_side_gives_one_item_naming_it(path, basis, tree, side):
    listed = detect(path, basis, tree, dirty={path})

    assert len(listed) == 1
    (item,) = listed
    assert (item.path, item.line, item.marker, item.setting, item.dirty) == (
        path, None, "unreadable", path, True)
    assert "could not be read" in item.text and side in item.text


def test_utf8_bom_decodes_like_crapkit_toml():
    bom = b"\xef\xbb\xbf[tool.coverage.run]\nomit = [\"src/hard.py\"]\n"

    listed = detect("pyproject.toml", b"[project]\nname = \"x\"\n", bom)

    assert listed == [Suppression("pyproject.toml", None, "added", "src/hard.py",
                                  "pyproject.toml [tool.coverage.run] omit")]


# --- coverage.Coverage(config_file=...) oracle -------------------------------------

ORACLE_CASES = [
    ("pyproject.toml",
     '[project]\nname = "demo"\n',
     '[project]\nname = "demo"\n[tool.coverage.run]\nomit = ["src/a.py", "src/b.py"]\n'),
    ("pyproject.toml",
     '[tool.coverage.report]\nexclude_lines = ["pragma: no cover"]\n',
     '[tool.coverage.report]\nexclude_lines = ["pragma: no cover", "if TYPE_CHECKING:"]\n'),
    ("pyproject.toml",
     '[tool.coverage.report]\nexclude_also = ["raise AssertionError"]\n',
     '[tool.coverage.report]\nexclude_also = ["raise AssertionError", "raise NotImplementedError"]\n'),
    ("pyproject.toml",
     '[project]\nname = "demo"\nversion = "0.1.0"\n',
     '[project]\nname = "demo"\nversion = "0.2.0"\n'),
    (".coveragerc",
     "[run]\nomit = a.py, b.py\n",
     "[run]\nomit =\n    a.py\n    b.py\n"),
    (".coveragerc",
     "[run]\nomit = a.py\n",
     "[run]\nomit = a.py, b.py\n[report]\nexclude_lines =\n    pragma: no cover\n    foo{1,2}\n"),
    ("setup.cfg",
     "[coverage:report]\nomit = a.py\n",
     "[coverage:report]\nomit = a.py, b.py\n"),
    ("tox.ini",
     "[tox]\nenvlist = py312\n[coverage:run]\nomit = a.py\n",
     "[tox]\nenvlist = py312, py313\n[coverage:run]\nomit = a.py\n"),
]


def _coverage_snapshot(tmp_path: Path, filename: str, text: str) -> tuple:
    coverage = pytest.importorskip("coverage")
    target = tmp_path / filename
    target.write_text(text, encoding="utf-8")
    cfg = coverage.Coverage(config_file=str(target)).config
    return (tuple(cfg.run_omit or ()), tuple(cfg.report_omit or ()),
            tuple(cfg.exclude_list), tuple(cfg.exclude_also))


@pytest.mark.parametrize("filename, basis, tree", ORACLE_CASES)
def test_coverage_py_oracle_agrees_on_whether_omit_or_exclude_changed(tmp_path, filename, basis, tree):
    before_dir, after_dir = tmp_path / "before", tmp_path / "after"
    before_dir.mkdir()
    after_dir.mkdir()
    cov_before = _coverage_snapshot(before_dir, filename, basis)
    cov_after = _coverage_snapshot(after_dir, filename, tree)

    listed = detect(filename, basis, tree)

    assert bool(listed) is (cov_before != cov_after)


# --- text lines, comment bullets, report-only and verifying wiring ------------------

SETTING_ITEM = Suppression("pyproject.toml", None, "changed", "pragma: no cover, if debug:",
                           "pyproject.toml [tool.coverage.report] exclude_lines")
REMOVED_ITEM = Suppression(".coveragerc", None, "removed", "", ".coveragerc [run] omit", True)


def test_setting_suppression_text_lines_and_comment_bullets():
    verdict = verify.settle_verdict(verify.Verdict.passing()._replace(
        suppressions=(SETTING_ITEM, REMOVED_ITEM)))

    assert verify.text_lines(verdict) == [
        "  SUPPRESSION  pyproject.toml [tool.coverage.report] exclude_lines  "
        "pragma: no cover, if debug: (changed; a suppression is not a fix)",
        "  SUPPRESSION  .coveragerc [run] omit (removed; a suppression is not a fix)  [dirty]",
    ]
    payload = json.loads(json.dumps({
        **verifying._verify_result(
            verdict, 2, {"id": 1, "commit": "a" * 40}, "b" * 40, {}, [], None, 0),
        "lanes_without_results": [], "lanes_without_baseline_results": [],
    }))
    lines = builder().verdict_line(payload, 0).splitlines()
    bullets = [line for line in lines if line.startswith("- ")]
    assert lines[0].startswith("**verify passed.**")
    assert len(bullets) == 2
    assert "pyproject.toml [tool.coverage.report] exclude_lines" in bullets[0]
    assert ".coveragerc [run] omit" in bullets[1]


def test_setting_suppressions_are_report_only():
    gate = GateViolation("src/a.py", "f( x )", 3, 9, 0.5, 84.0, "decompose")
    passing = verify.settle_verdict(verify.Verdict.passing()._replace(suppressions=(SETTING_ITEM,)))
    failing = verify.settle_verdict(verify.Verdict.passing()._replace(
        gate_violations=[gate], suppressions=(SETTING_ITEM, REMOVED_ITEM)))

    assert (verify.exit_code(passing), passing.ok, verify.dirty_counts(passing)) == (0, True, (0, 0))
    assert (verify.exit_code(failing), failing.ok, verify.dirty_counts(failing)) == (6, False, (1, 0))


def test_verifying_reads_basis_blob_and_tree_for_changed_configs(tmp_path):
    """verifying._added_suppressions reads changed config files via gitio.blob_at
    at the basis and the working tree, ignoring excluded fixture configs."""
    repo = tmp_path / "repo"
    (repo / "src" / "pkg").mkdir(parents=True)
    (repo / "tests" / "fixtures").mkdir(parents=True)
    (repo / "crapkit.toml").write_text(BASE_CRAPKIT, encoding="utf-8")
    (repo / "pyproject.toml").write_text('[project]\nname = "demo"\n', encoding="utf-8")
    (repo / ".coveragerc").write_text("[run]\nomit = old.py\n", encoding="utf-8")
    (repo / "tests" / "fixtures" / "pyproject.toml").write_text(
        '[project]\nname = "fix"\n', encoding="utf-8")
    for cmd in (["git", "init", "-q"], ["git", "config", "user.email", "t@example.com"],
                ["git", "config", "user.name", "Test"], ["git", "add", "."],
                ["git", "commit", "-q", "-m", "base"]):
        subprocess.run(cmd, cwd=repo, check=True)
    basis = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True,
                           capture_output=True, text=True).stdout.strip()
    (repo / "pyproject.toml").write_text(
        '[project]\nname = "demo"\n[tool.coverage.run]\nomit = ["src/pkg/hard.py"]\n',
        encoding="utf-8")
    (repo / ".coveragerc").unlink()
    (repo / "tests" / "fixtures" / "pyproject.toml").write_text(
        '[tool.coverage.run]\nomit = ["ignored.py"]\n', encoding="utf-8")
    (repo / "crapkit.toml").write_text(
        BASE_CRAPKIT.replace('globs = ["tests/**"]', 'globs = ["tests/**", "src/pkg/skip.py"]'),
        encoding="utf-8")
    cfg = load_config_text(BASE_CRAPKIT, root=repo)
    dirty = {"pyproject.toml", ".coveragerc", "crapkit.toml", "src/pkg/app.py",
             "tests/fixtures/pyproject.toml"}

    listed = verifying._added_suppressions("", cfg, dirty, root=repo, basis=basis, changed=())

    assert listed == (
        Suppression(".coveragerc", None, "removed", "", ".coveragerc [run] omit", True),
        Suppression("crapkit.toml", None, "changed", "tests/**, src/pkg/skip.py",
                    "crapkit.toml [exclude] globs", True),
        Suppression("pyproject.toml", None, "added", "src/pkg/hard.py",
                    "pyproject.toml [tool.coverage.run] omit", True),
    )
