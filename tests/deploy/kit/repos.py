"""Fixture repos a cell adopts crapkit into, built once per session.

    repo = repos.checkout(box, "py-pytest", cache=templates)

The first cell that asks for a template builds it under `cache` behind a file
lock (xdist workers share the directory), through tests/e2e/repo_templates.py;
every cell then gets its own copy. A template that holds an absolute path it
cannot carry (a .venv) is built fresh for each checkout instead.

Templates: py-pytest, ts-vitest-only, jest, go-rust-shell, uv-project,
poetry-project, pdm-project, pipenv-project, dot-venv, subdir-root (a
monorepo whose crapkit root sits below the git top), submodule, zero-commit,
not-git, brownfield, consumer and criterion (three lanes: pytest branch,
pytest statement-only, vitest istanbul with an empty-body function). None of
them holds crapkit config: adopting crapkit is the cell's job. signature-carry
is the exception: mission-4's probe needs a cc-only scope and a marks file
whose keys crapkit can prove.
"""
from __future__ import annotations

import json
import os
import shutil
import time
from contextlib import contextmanager
from pathlib import Path

import hang_guard
from e2e import repo_templates

from kit.sandbox import SLOW

GRADE_PY = '''def grade(score, attempts, late, bonus):
    if score > 90 and not late:
        return "A"
    if score > 80:
        return "B" if attempts < 3 else "C"
    if bonus:
        return "C"
    if late and attempts > 2:
        return "F"
    return "D"


def curve(scores, floor):
    return [max(score, floor) for score in scores]
'''
TEST_GRADE_PY = '''from calc.grade import curve, grade


def test_an_early_high_score_is_an_a():
    assert grade(95, 1, False, False) == "A"


def test_curve_lifts_to_the_floor():
    assert curve([40, 90], 50) == [50, 90]
'''
PYPROJECT_PY = '''[project]
name = "calc"
version = "0.1.0"
requires-python = ">=3.11"

[tool.pytest.ini_options]
testpaths = ["tests"]
pythonpath = ["."]
'''
GRADE_TS = '''export function grade(score: number, attempts: number, late: boolean, bonus: boolean): string {
  if (score > 90 && !late) return "A";
  if (score > 80) return attempts < 3 ? "B" : "C";
  if (bonus) return "C";
  if (late && attempts > 2) return "F";
  return "D";
}
'''
GRADE_TEST_TS = '''import { describe, expect, it } from "vitest";
import { grade } from "./grade";

describe("grade", () => {
  it("gives an early high score an A", () => expect(grade(95, 1, false, false)).toBe("A"));
});
'''
GRADE_JS = GRADE_TS.replace(": number", "").replace(": boolean", "").replace("): string", ")").replace(
    "export function", "function") + "module.exports = { grade };\n"
GRADE_TEST_JS = '''const { grade } = require("./grade");

test("an early high score is an A", () => expect(grade(95, 1, false, false)).toBe("A"));
'''
MAIN_GO = '''package main

import "fmt"

func classify(n int, strict bool) string {
\tif n < 0 {
\t\treturn "negative"
\t}
\tfor i := 0; i < n; i++ {
\t\tif strict && i%2 == 1 {
\t\t\treturn "odd"
\t\t}
\t}
\treturn "ok"
}

func main() { fmt.Println(classify(3, true)) }
'''
LIB_RS = '''pub fn label(n: u8) -> &'static str {
    match n {
        0 => "zero",
        1 => "one",
        2 => "two",
        3 => "three",
        _ => "many",
    }
}
'''
DEPLOY_SH = '''#!/bin/sh
deploy() {
    case "$1" in
        prod) [ -n "$2" ] && echo "prod $2" || echo "prod" ;;
        stage) echo "stage" ;;
        *) echo "unknown" ;;
    esac
}
'''


def classify_body(branches: int) -> str:
    """classify's body at ccn 1 + BRANCHES."""
    return "".join(f"    if a == {n}:\n        return {n}\n" for n in range(branches)) + "    return b\n"


# mission-4's probe (docs/ratchet.md "A signature change keeps its mark"):
# classify at ccn 7, marked at 7.0000 in a cc-only scope at ceiling 6. The edit
# changes only its signature; a second edit takes it to ccn 8; the twin
# variant adds a ccn-1 function of the new key, so the two never carry a mark.
CLASSIFY_PY = "def classify(a, b):\n" + classify_body(6)
CLASSIFY_SIGNED = "def classify(a, b, c=None):\n" + classify_body(6)
CLASSIFY_RAISED = "def classify(a, b, c=None):\n" + classify_body(7)
CLASSIFY_TWINS = CLASSIFY_SIGNED + "\n\ndef classify(a, b, c=None):\n    return b\n"
SIGNATURE_CARRY_TOML = '''[crapkit]
target = 6

[[scope]]
name = "calc"
paths = ["calc"]
languages = ["python"]
coverage_optional = true
'''
# The key stamp is what lets a carry prove the old key's identity: a marks
# file without it carries nothing (docs/agent-json.md, ratchet_mark). The file
# takes 0.8.x's one-stamp form (docs/ratchet.md "What a mark is"), which both
# the upgrade-from release and the candidate read; pins.toml pins lizard 1.24.0.
SIGNATURE_CARRY_MARKS = ("# crapkit-analysis=13 lizard=1.24.0\n# crapkit-keys=1\npath\tlong_name\tcrap\n"
                         "calc/grade.py\tclassify( a , b )\t7.0000\n")


def _write(repo: Path, files: dict[str, str]) -> None:
    for relative, text in files.items():
        path = repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")


def _commit(box, repo: Path, message: str) -> None:
    box.run(["git", "add", "-A"], cwd=repo, expect=0)
    box.run(["git", "commit", "-q", "-m", message], cwd=repo, env=box.commit_env(), expect=0)


def _init(box, repo: Path) -> None:
    box.run(["git", "init", "-q", "-b", "main"], cwd=repo, expect=0)


def _python_files() -> dict[str, str]:
    return {"calc/__init__.py": "", "calc/grade.py": GRADE_PY, "tests/test_grade.py": TEST_GRADE_PY,
            ".gitignore": ".venv/\n__pycache__/\n"}


def _npm_lock(box, repo: Path) -> None:
    """package-lock.json resolved from the npm cache, offline, with no
    node_modules: the jest template's full install took 3 minutes on a loaded
    Windows machine, its lock alone 25 s."""
    box.run(["npm", "install", "--package-lock-only", "--offline", "--ignore-scripts", "--no-audit", "--no-fund"],
            cwd=repo, expect=0, bound=SLOW)


def _fixture_version(name: str, box) -> str:
    package = Path(box.toolchain["npm_fixtures"]) / "package.json"
    return json.loads(package.read_text(encoding="utf-8"))["devDependencies"][name]


# --- the templates ----------------------------------------------------------------

def py_pytest(box, repo: Path) -> None:
    _init(box, repo)
    _write(repo, {**_python_files(), "pyproject.toml": PYPROJECT_PY})
    _commit(box, repo, "calc: grades and a curve")


CRITERION_BRANCH_PY = '''def decide(x, y):
    if x > 0:
        return "pos"
    if y > 0:
        return "y"
    return "zero"
'''
CRITERION_STMT_PY = '''def choose(x, y):
    if x > 0:
        return "pos"
    if y > 0:
        return "y"
    return "zero"
'''
CRITERION_TEST_PY = '''from py_branch.decide import decide
from py_stmt.choose import choose


def test_decide_branch():
    assert decide(1, 0) == "pos"


def test_choose_statement():
    assert choose(1, 0) == "pos"
'''
CRITERION_EMPTY_TS = '''export function empty(): void {}

export function touch(x: number): number {
  return x + 1;
}
'''
CRITERION_EMPTY_TEST_TS = '''import { describe, expect, it } from "vitest";
import { touch } from "./empty";

describe("empty", () => {
  it("loads the module", () => expect(touch(1)).toBe(2));
});
'''
CRITERION_PYPROJECT = '''[project]
name = "criterion-probe"
version = "0.1.0"
requires-python = ">=3.11"

[tool.pytest.ini_options]
testpaths = ["tests"]
pythonpath = ["."]
'''


def ts_vitest_only(box, repo: Path) -> None:
    _init(box, repo)
    package = {"name": "calc", "private": True, "type": "module", "scripts": {"test": "vitest run"},
               "devDependencies": {"vitest": _fixture_version("vitest", box)}}
    _write(repo, {"package.json": json.dumps(package, indent=2) + "\n", "src/grade.ts": GRADE_TS,
                  "src/grade.test.ts": GRADE_TEST_TS, ".gitignore": "node_modules/\n"})
    _npm_lock(box, repo)
    _commit(box, repo, "calc: grades in TypeScript")


def criterion(box, repo: Path) -> None:
    """Three scopes with no crapkit.toml: py_branch (pytest --cov-branch),
    py_stmt (pytest statement-only), and src (vitest istanbul with an empty-body function)."""
    _init(box, repo)
    package = {
        "name": "criterion-probe",
        "private": True,
        "type": "module",
        "scripts": {"test": "vitest run"},
        "devDependencies": {
            "vitest": _fixture_version("vitest", box),
            "@vitest/coverage-v8": _fixture_version("@vitest/coverage-v8", box),
        },
    }
    _write(repo, {
        "py_branch/__init__.py": "",
        "py_branch/decide.py": CRITERION_BRANCH_PY,
        "py_stmt/__init__.py": "",
        "py_stmt/choose.py": CRITERION_STMT_PY,
        "tests/test_py.py": CRITERION_TEST_PY,
        "pyproject.toml": CRITERION_PYPROJECT,
        "package.json": json.dumps(package, indent=2) + "\n",
        "src/empty.ts": CRITERION_EMPTY_TS,
        "src/empty.test.ts": CRITERION_EMPTY_TEST_TS,
        ".gitignore": ".venv/\n__pycache__/\nnode_modules/\n.coverage*\n",
    })
    _npm_lock(box, repo)
    _commit(box, repo, "criterion: branch, statement, and invoked probe repo")


def jest(box, repo: Path) -> None:
    _init(box, repo)
    package = {"name": "calc", "private": True, "scripts": {"test": "jest"},
               "devDependencies": {"jest": _fixture_version("jest", box),
                                   "jest-junit": _fixture_version("jest-junit", box)}}
    _write(repo, {"package.json": json.dumps(package, indent=2) + "\n", "src/grade.js": GRADE_JS,
                  "src/grade.test.js": GRADE_TEST_JS, ".gitignore": "node_modules/\n"})
    _npm_lock(box, repo)
    _commit(box, repo, "calc: grades under jest")


def go_rust_shell(box, repo: Path) -> None:
    _init(box, repo)
    _write(repo, {"go/main.go": MAIN_GO, "rust/src/lib.rs": LIB_RS, "scripts/deploy.sh": DEPLOY_SH})
    _commit(box, repo, "three languages, no Python")


def uv_project(box, repo: Path) -> None:
    _init(box, repo)
    # uv lock resolves for every Python the project allows; the Windows and
    # macOS wheelhouse rows start at 3.12, where no tomli backport is needed.
    pyproject = PYPROJECT_PY.replace(">=3.11", ">=3.12") + '\n[dependency-groups]\ndev = ["pytest", "pytest-cov"]\n'
    _write(repo, {**_python_files(), "pyproject.toml": pyproject})
    box.run(["uv", "lock"], cwd=repo, expect=0)
    _commit(box, repo, "calc under uv")


def poetry_project(box, repo: Path) -> None:
    _init(box, repo)
    pyproject = ('[tool.poetry]\nname = "calc"\nversion = "0.1.0"\ndescription = ""\nauthors = []\n'
                 'package-mode = false\n\n[tool.poetry.dependencies]\npython = "^3.11"\n\n'
                 '[tool.poetry.group.dev.dependencies]\npytest = "*"\npytest-cov = "*"\n\n'
                 '[tool.pytest.ini_options]\ntestpaths = ["tests"]\npythonpath = ["."]\n')
    _write(repo, {**_python_files(), "pyproject.toml": pyproject})
    _commit(box, repo, "calc under poetry")


def pdm_project(box, repo: Path) -> None:
    _init(box, repo)
    pyproject = PYPROJECT_PY + '\n[tool.pdm]\ndistribution = false\n\n[dependency-groups]\ndev = ["pytest", "pytest-cov"]\n'
    _write(repo, {**_python_files(), "pyproject.toml": pyproject})
    _commit(box, repo, "calc under pdm")


def pipenv_project(box, repo: Path) -> None:
    _init(box, repo)
    pipfile = '[[source]]\nurl = "https://pypi.org/simple"\nverify_ssl = true\nname = "pypi"\n\n' \
              '[dev-packages]\npytest = "*"\npytest-cov = "*"\n\n[requires]\npython_version = "3.12"\n'
    _write(repo, {**_python_files(), "Pipfile": pipfile, "pytest.ini": "[pytest]\ntestpaths = tests\npythonpath = .\n"})
    _commit(box, repo, "calc under pipenv")


def dot_venv(box, repo: Path) -> None:
    """py-pytest plus its own .venv holding pytest and pytest-cov, installed offline."""
    py_pytest(box, repo)
    box.run([box.toolchain.python("3.12"), "-m", "venv", str(repo / ".venv")], expect=0)
    python = repo / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    box.run([str(python), "-m", "pip", "install", "-q", "pytest", "pytest-cov"], expect=0)


def subdir_root(box, repo: Path) -> None:
    """A monorepo: the Python package crapkit adopts lives in packages/api."""
    _init(box, repo)
    api = {f"packages/api/{name}": text for name, text in {**_python_files(), "pyproject.toml": PYPROJECT_PY}.items()}
    _write(repo, {**api, "packages/web/index.js": GRADE_JS, "README.md": "# monorepo\n"})
    _commit(box, repo, "a monorepo with an api package")


def submodule(box, repo: Path) -> None:
    library = repo.parent.parent / "submodule-library"
    shutil.rmtree(library, ignore_errors=True)
    library.mkdir(parents=True)
    go_rust_shell(box, library)
    py_pytest(box, repo)
    box.run(["git", "-c", "protocol.file.allow=always", "submodule", "add", "-q", library.as_uri(), "vendor/lib"],
            cwd=repo, expect=0)
    _commit(box, repo, "vendor a library as a submodule")


def zero_commit(box, repo: Path) -> None:
    """py-pytest's files, pyproject.toml included so init finds the suite, staged and never committed."""
    _init(box, repo)
    _write(repo, {**_python_files(), "pyproject.toml": PYPROJECT_PY})
    box.run(["git", "add", "-A"], cwd=repo, expect=0)


def not_git(box, repo: Path) -> None:
    """py-pytest's files, pyproject.toml included, in a directory git never saw."""
    _write(repo, {**_python_files(), "pyproject.toml": PYPROJECT_PY})


def brownfield(box, repo: Path) -> None:
    """Five commits of history, tests for one module and none for the other."""
    py_pytest(box, repo)
    for number in range(1, 5):
        _write(repo, {f"calc/legacy_{number}.py": GRADE_PY.replace("def grade", f"def grade_{number}")})
        _commit(box, repo, f"legacy module {number}")


def consumer(box, repo: Path) -> None:
    """A repo that will call the GitHub Action: main, then a branch with a breach."""
    py_pytest(box, repo)
    box.run(["git", "checkout", "-q", "-b", "feature"], cwd=repo, expect=0)
    _write(repo, {"calc/breach.py": GRADE_PY.replace("def grade", "def breach").replace(
        'return "D"', 'if attempts > 5 and bonus:\n        return "E"\n    return "D"')})
    _commit(box, repo, "a change that raises complexity")
    box.run(["git", "checkout", "-q", "main"], cwd=repo, expect=0)


def signature_carry(box, repo: Path) -> None:
    """calc/grade.py's classify( a , b ) in a cc-only scope at ceiling 6, its
    mark 7.0000 committed in a keyed marks file."""
    _init(box, repo)
    _write(repo, {"calc/__init__.py": "", "calc/grade.py": CLASSIFY_PY, "crapkit.toml": SIGNATURE_CARRY_TOML,
                  "crapkit-ratchet.tsv": SIGNATURE_CARRY_MARKS, ".gitignore": ".crapkit/\n__pycache__/\n"})
    _commit(box, repo, "calc: classify, marked at 7.0000")


TEMPLATES = {"py-pytest": py_pytest, "ts-vitest-only": ts_vitest_only, "jest": jest, "go-rust-shell": go_rust_shell,
             "uv-project": uv_project, "poetry-project": poetry_project, "pdm-project": pdm_project,
             "pipenv-project": pipenv_project, "dot-venv": dot_venv, "subdir-root": subdir_root,
             "submodule": submodule, "zero-commit": zero_commit, "not-git": not_git, "brownfield": brownfield,
             "consumer": consumer, "signature-carry": signature_carry}
# Packet-owned templates checked by their own module's kit test rather than
# test_kit_pieces.py's fixed EXPECTED table.
EXTRA_TEMPLATES = {"criterion": criterion}
# A venv records its own absolute path, so a copy of one is not a venv.
FRESH = {"dot-venv"}


def _builder(name: str):
    return TEMPLATES[name] if name in TEMPLATES else EXTRA_TEMPLATES[name]


# --- building and copying ----------------------------------------------------------

def _try_lock(handle) -> bool:
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


# A waiter outlasts a holder running one whole package install.
LOCK_BOUND = SLOW + hang_guard.HANG_SECONDS


@contextmanager
def file_lock(path: Path, bound: float = LOCK_BOUND):
    """An exclusive lock on `path`, waited for up to `bound` seconds: the
    holder may be building a template or installing the npm fixtures."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+b") as handle:
        deadline = time.monotonic() + bound
        while not _try_lock(handle):
            if time.monotonic() > deadline:
                raise AssertionError(f"never got the lock on {path} within {bound:.0f} s")
            time.sleep(.05)
        yield


def built(box, name: str, cache: Path) -> Path:
    """The session's built template, built now if no worker has built it yet."""
    (cache / name).mkdir(parents=True, exist_ok=True)
    with file_lock(cache / f"{name}.lock"):
        return repo_templates.template(cache / name / "staging", name, lambda repo: _builder(name)(box, repo))


def _install_npm_fixtures(box, project: Path) -> None:
    for name in ("package.json", "package-lock.json"):
        shutil.copyfile(Path(box.toolchain["npm_fixtures"]) / name, project / name)
    box.run(["npm", "ci", "--offline", "--ignore-scripts", "--no-audit", "--no-fund"], cwd=project, expect=0,
            bound=SLOW)


def npm_fixtures(box, cache: Path) -> Path:
    """The npm-fixtures project installed offline once per session: each MCP
    SDK minor under its alias (sdk-1-12 ... sdk-1-29), vitest and jest. Cells
    read it and never write to it; mcp_node_client.mjs takes it as --fixtures.
    One install serves every TS-SDK profile: a per-cell `npm ci` of its 420
    packages ran past the hang bound on a busy Windows machine."""
    (cache / "npm-fixtures").mkdir(parents=True, exist_ok=True)
    with file_lock(cache / "npm-fixtures.lock"):
        return repo_templates.template(cache / "npm-fixtures" / "staging", "npm-fixtures",
                                       lambda project: _install_npm_fixtures(box, project))


def checkout(box, name: str, *, cache: Path, dest: Path | None = None, repo_name: str | None = None) -> Path:
    """A private copy of template `name` for this cell, at `dest` or at
    <sandbox root>/<repo_name> (the template's name when neither is given):
    repo_name="my repo é" is the odd-path cells' checkout."""
    dest = dest or box.root / (repo_name or name)
    if name in FRESH:
        dest.mkdir(parents=True)
        _builder(name)(box, dest)
        return dest
    return repo_templates.copy_of(built(box, name, cache), dest)
