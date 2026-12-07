"""`crapkit init` writes a scoped-test command that collects a test, and
`doctor` repeats init's lane probe.

Four personas hit the 0.4.x template. On the ordinary pkg/ + tests/ layout
init wrote `python -m pytest {files} ...`, so `crapkit test-scoped pkg/x.py`
handed pytest a source file to collect from and exited 5 ("no tests ran"),
which every one of them read as the suite failing. A jest workspace got a
vitest command. And doctor said `no problems found` on a lane whose python
could not import pytest_cov, a fact init's own first-run note had already
printed once.
"""
import json
import os
import re
import subprocess
from pathlib import Path

from conftest import cli_runner, install_for_pytest_cov

# PYTHONPATH shims reach only a new interpreter, so this file keeps the child.
run_cli = cli_runner(spawn=True)

_MOD = "def g(x):\n    return x or 0\n"
_TEST = "from pkg.x import g\n\n\ndef test_g():\n    assert g(0) == 0\n"
_PYPROJECT = '[project]\nname = "app"\n\n[tool.pytest.ini_options]\npythonpath = ["."]\n'
_TESTPATHS = _PYPROJECT + 'testpaths = ["tests"]\n'
_APP_TS = "export function f(a: number) { return a ? 1 : 2; }\n"
# The python init names: its launcher token (`{python}`, `{python:.venv}`),
# or the one name that resolves on a machine where the token's does not.
_LAUNCHER = r"(\{python(:[^\s{}]+)?\}|python3?|py|[^\s]+python(\.exe)?)"
# doctor's runner line (toolchain.infer) names the lane too, so the tests
# that read the lane's probe line leave it out.
_RUNNER = "ok   lane 'py': runs pytest (named in its command)"


def _probe_lines(stdout: str) -> list[str]:
    """doctor's output lines, less the py lane's runner line."""
    return [ln for ln in stdout.splitlines() if ln != _RUNNER]


def _commit_all(repo: Path, message: str) -> None:
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t",
                    "commit", "-q", "-m", message], cwd=repo, check=True, capture_output=True)


def _repo(tmp_path: Path, files: dict[str, str]) -> Path:
    repo = tmp_path / "repo"
    for rel, body in files.items():
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True, capture_output=True)
    _commit_all(repo, "init")
    return repo


def _layout_repo(tmp_path: Path, pyproject: str = _PYPROJECT) -> Path:
    """The ordinary layout: sources in pkg/, tests in a top-level tests/."""
    return _repo(tmp_path, {"pkg/x.py": _MOD, "tests/test_x.py": _TEST,
                            "pyproject.toml": pyproject})


def _config(repo: Path) -> str:
    return (repo / "crapkit.toml").read_text(encoding="utf-8")


def _entry(config: str, scope: str) -> str:
    """The scoped_tests entry for `scope`, live or commented."""
    (line,) = [ln for ln in config.splitlines()
               if re.match(rf"(# )?{scope} = ", ln)]
    return line


def _comment_above(config: str, scope: str) -> str:
    lines = config.splitlines()
    index = lines.index(_entry(config, scope))
    return lines[index - 1]


# --- the python form follows where the tests live -----------------------------

def test_init_writes_the_whole_suite_form_for_a_scope_holding_no_test_file(tmp_path: Path):
    repo = _layout_repo(tmp_path)

    assert run_cli(repo, "init").returncode == 0

    entry = _entry(_config(repo), "pkg")
    assert re.fullmatch(rf'pkg = "{_LAUNCHER} -m pytest tests -q -p no:cacheprovider"', entry), entry
    assert _comment_above(_config(repo), "pkg").startswith("# pkg:")
    assert "whole suite" in _comment_above(_config(repo), "pkg")


def test_the_whole_suite_form_init_wrote_collects_a_test(tmp_path: Path):
    """The failure every persona read as the suite failing: runner exit 5."""
    repo = _layout_repo(tmp_path)
    assert run_cli(repo, "init").returncode == 0

    res = run_cli(repo, "test-scoped", "pkg/x.py")

    assert res.returncode == 0, res.stdout + res.stderr
    assert "1 passed" in res.stdout, res.stdout


def test_init_omits_the_positional_when_testpaths_already_covers_it(tmp_path: Path):
    """`pytest` alone collects what testpaths names, so `tests` on the line
    would only repeat the config."""
    repo = _layout_repo(tmp_path, _TESTPATHS)

    assert run_cli(repo, "init").returncode == 0

    entry = _entry(_config(repo), "pkg")
    assert re.fullmatch(rf'pkg = "{_LAUNCHER} -m pytest -q -p no:cacheprovider"', entry), entry
    assert run_cli(repo, "test-scoped", "pkg/x.py").returncode == 0


def test_init_keeps_files_for_a_scope_that_holds_its_own_tests(tmp_path: Path):
    repo = _repo(tmp_path, {"pkg/x.py": _MOD, "pkg/test_x.py": _TEST, "pyproject.toml": _PYPROJECT})

    assert run_cli(repo, "init").returncode == 0

    entry = _entry(_config(repo), "pkg")
    assert re.fullmatch(rf'pkg = "{_LAUNCHER} -m pytest {{files}} -q -p no:cacheprovider"', entry), entry
    assert "{files}" in _comment_above(_config(repo), "pkg")
    assert run_cli(repo, "test-scoped", "pkg/test_x.py").returncode == 0


# --- doctor repeats init's lane probe -----------------------------------------

def test_doctor_fails_a_files_template_whose_scope_holds_no_test_file(tmp_path: Path):
    repo = _layout_repo(tmp_path)
    assert run_cli(repo, "init").returncode == 0
    config = _config(repo).replace(_entry(_config(repo), "pkg"),
                                   'pkg = "python -m pytest {files} -q -p no:cacheprovider"')
    (repo / "crapkit.toml").write_text(config, encoding="utf-8")

    res = run_cli(repo, "doctor")

    assert res.returncode == 1, res.stdout + res.stderr
    (line,) = [ln for ln in res.stdout.splitlines() if "{files}" in ln]
    assert line.startswith("FAIL") and "'pkg'" in line, line
    assert "no problems found" not in res.stdout
    report = json.loads(run_cli(repo, "doctor", "--json").stdout)
    assert any("{files}" in p for p in report["problems"])


def test_doctor_names_the_interpreter_and_plugin_versions_the_lane_resolves_to(tmp_path: Path):
    repo = _layout_repo(tmp_path)
    assert run_cli(repo, "init").returncode == 0

    res = run_cli(repo, "doctor")

    assert res.returncode == 0, res.stdout + res.stderr
    (line,) = [ln for ln in _probe_lines(res.stdout) if ln.startswith("ok   lane 'py'")]
    assert re.fullmatch(rf"ok   lane 'py': {_LAUNCHER} -> .+ \(pytest [\d.]+\S*, pytest-cov [\d.]+\S*, coverage [\d.]+\S*\)",
                        line), line
    assert "no problems found" in res.stdout


def _without_pytest_cov(tmp_path: Path) -> dict:
    """A PYTHONPATH shim whose pytest_cov refuses to import, the trick the init
    e2e tests already play."""
    shim_dir = tmp_path / "no-cov-shim"
    shim_dir.mkdir()
    (shim_dir / "pytest_cov.py").write_text(
        'raise ImportError("shimmed out for the doctor probe test")\n', encoding="utf-8")
    inherited = os.environ.get("PYTHONPATH", "")
    return {"PYTHONPATH": os.pathsep.join(p for p in (str(shim_dir), inherited) if p)}


def test_doctor_fails_with_inits_own_sentence_when_pytest_cov_cannot_import(tmp_path: Path):
    """doctor said `no problems found` on the lane init had just warned about."""
    repo = _layout_repo(tmp_path)
    assert run_cli(repo, "init").returncode == 0

    res = run_cli(repo, "doctor", env_extra=_without_pytest_cov(tmp_path))

    assert res.returncode == 1, res.stdout + res.stderr
    (line,) = [ln for ln in res.stdout.splitlines() if "pytest_cov" in ln]
    assert line.startswith("FAIL lane 'py' names"), line
    assert install_for_pytest_cov(line) in line, line
    assert "no problems found" not in res.stdout


def _relaunch_lane(repo: Path, launcher: str) -> None:
    """Rewrite the head of the lane command init wrote to `launcher`."""
    config = _config(repo)
    (line,) = [ln for ln in config.splitlines() if ln.startswith("command = ")]
    head = re.match(rf'command = "{_LAUNCHER} ', line)
    assert head, line
    (repo / "crapkit.toml").write_text(
        config.replace(line, f'command = "{launcher} ' + line[head.end():]), encoding="utf-8")


def _manager_shim(tmp_path: Path, name: str) -> dict:
    """A `uv` on PATH that answers --version and nothing else, which is all
    doctor asks of a manager: the lane's own head must resolve and start."""
    shim_dir = tmp_path / "manager-shim"
    shim_dir.mkdir()
    if os.name == "nt":
        (shim_dir / f"{name}.cmd").write_text(f"@echo {name} 0.0.0 (shim)\r\n", encoding="ascii")
    else:
        shim = shim_dir / name
        shim.write_text(f"#!/bin/sh\necho '{name} 0.0.0 (shim)'\n", encoding="ascii")
        shim.chmod(0o755)
    return {"PATH": os.pathsep.join((str(shim_dir), os.environ.get("PATH", "")))}


def test_doctor_notes_a_manager_headed_lane_it_does_not_probe(tmp_path: Path):
    """With uv on PATH, a `uv run python -m pytest --cov` lane passed every
    lane check and then printed nothing: neither the resolved interpreter nor
    a word about why, so "not probed" read the same as "probed and healthy"."""
    repo = _layout_repo(tmp_path)
    assert run_cli(repo, "init").returncode == 0
    _relaunch_lane(repo, "uv run python")

    res = run_cli(repo, "doctor", env_extra=_manager_shim(tmp_path, "uv"))

    assert res.returncode == 0, res.stdout + res.stderr
    assert _RUNNER in res.stdout.splitlines(), res.stdout
    (line,) = [ln for ln in _probe_lines(res.stdout) if "lane 'py'" in ln]
    assert line.startswith("note lane 'py' runs pytest through `uv`"), line
    assert "not probed" in line
    assert "no problems found" in res.stdout


def test_doctor_warns_when_the_lane_runs_another_python_than_doctor(tmp_path: Path, dependency_venv):
    """A package installed in one python is invisible to the other, which is
    how a lane ran the system python while the repo's venv held pytest-cov."""
    import subprocess as sp

    repo = _layout_repo(tmp_path)
    assert run_cli(repo, "init").returncode == 0
    venv_python, _ = dependency_venv(tmp_path / "venv")
    _relaunch_lane(repo, venv_python.as_posix())
    resolved = sp.run([str(venv_python), "-c", "import sys; print(sys.executable)"],
                      check=True, capture_output=True, text=True).stdout.strip()

    res = run_cli(repo, "doctor")

    assert res.returncode == 0, res.stdout + res.stderr
    (ok,) = [ln for ln in _probe_lines(res.stdout) if ln.startswith("ok   lane 'py'")]
    assert f"-> {resolved} (pytest " in ok, ok
    (warn,) = [ln for ln in res.stdout.splitlines() if ln.startswith("WARN lane 'py'")]
    assert warn.startswith(f"WARN lane 'py' runs {resolved}, not the python running this doctor"), warn
    assert "no problems found" in res.stdout


# --- the js form is keyed by the runner, not the language ---------------------

def _js_repo(tmp_path: Path, package: dict, extra: dict | None = None) -> Path:
    files = {"src/app.ts": _APP_TS, "package.json": json.dumps(package)}
    files.update(extra or {})
    return _repo(tmp_path, files)


def test_a_jest_repo_gets_jests_related_tests_mode(tmp_path: Path):
    """init wrote `npx vitest run {files}` for a jest repo."""
    repo = _js_repo(tmp_path, {"scripts": {"test": "jest"}, "devDependencies": {"jest": "^29.0.0"}})

    assert run_cli(repo, "init").returncode == 0

    assert _entry(_config(repo), "src") == '# src = "npx jest --findRelatedTests {files}"'
    assert "jest" in _comment_above(_config(repo), "src")


def test_a_vitest_repo_gets_vitests_related_tests_mode(tmp_path: Path):
    repo = _js_repo(tmp_path, {"scripts": {"test": "vitest run"},
                               "devDependencies": {"vitest": "^2.0.0"}})

    assert run_cli(repo, "init").returncode == 0

    assert _entry(_config(repo), "src") == '# src = "npx vitest related --run {files}"'


def test_a_workspace_scope_runs_its_own_test_script_from_the_root(tmp_path: Path):
    """The web template ran vitest at the root and found no test files; the
    workspace's own script, run with -w, is the one that knows its config."""
    repo = _repo(tmp_path, {
        "web/src/app.ts": _APP_TS,
        "package.json": json.dumps({"private": True, "workspaces": ["web"],
                                    "scripts": {"test": "npm run --workspaces test"}}),
        "web/package.json": json.dumps({"name": "web", "scripts": {"test": "vitest run"},
                                        "devDependencies": {"vitest": "^2.0.0"}}),
    })

    assert run_cli(repo, "init").returncode == 0

    assert _entry(_config(repo), "web") == 'web = "npm run test -w web"', "live: the script is the repo's own"
    assert "workspace" in _comment_above(_config(repo), "web")


def test_init_writes_one_js_lane_per_workspace_when_two_workspaces_name_a_runner(tmp_path: Path):
    repo = _repo(tmp_path, {
        "api/src/a.ts": _APP_TS,
        "web/src/b.ts": _APP_TS,
        "package.json": json.dumps({"private": True, "workspaces": ["api", "web"]}),
        "api/package.json": json.dumps({"name": "api", "scripts": {"test": "jest"},
                                        "devDependencies": {"jest": "^29.0.0"}}),
        "web/package.json": json.dumps({"name": "web", "scripts": {"test": "vitest run"},
                                        "devDependencies": {"vitest": "^2.0.0"}}),
    })

    res = run_cli(repo, "init")

    assert res.returncode == 0, res.stderr
    assert "detected 2 lane(s) from this repo's own files: js-api, js-web" in res.stdout, res.stdout
    assert "no js lane was written" not in res.stdout
    live_lines = [ln for ln in _config(repo).splitlines() if not ln.startswith("#")]
    assert live_lines.count('parser = "istanbul"') == 2
