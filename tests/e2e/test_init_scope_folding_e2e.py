"""End to end: `crapkit init` on a layered repo of 100 top-level python packages.

init writes one python scope over the 100 packages. That config passes doctor,
and its first `crapkit coverage` scores the same functions with the same
numbers as the config `init --scopes per-package` writes for the same repo:
folding moves the scope name and nothing else. A vitest workspace in the same
repo keeps its own scope and the lane that runs in it.
"""
from __future__ import annotations

from pathlib import Path

from conftest import cli_runner, git_commit_all, git_init_repo
from crapkit.config import load_config_text

# The lane's pytest is a child of its own; the in-process runner is enough for
# crapkit itself.
run_cli = cli_runner()

LAYERS = tuple(f"l{i:03d}" for i in range(1, 101))
MODULE = "def grade(n):\n    if n > 0:\n        return 'up'\n    return 'down'\n"
# The odd layers run one branch of grade and the even ones run none, so the
# scores the two configs must agree on are not all one number.
TEST = ("import importlib\n\nimport pytest\n\n\n"
        "@pytest.mark.parametrize('layer', [f'l{i:03d}' for i in range(1, 101, 2)])\n"
        "def test_grade(layer):\n"
        "    assert importlib.import_module(f'{layer}.core').grade(1) == 'up'\n")
PYPROJECT = ('[project]\nname = "layered"\nversion = "0.1.0"\n\n'
             '[tool.pytest.ini_options]\npythonpath = ["."]\n')
WEB = {
    "package.json": '{"private": true, "workspaces": ["web"]}\n',
    "web/package.json": ('{"name": "web", "scripts": {"test": "vitest run"}, '
                         '"devDependencies": {"vitest": "^3.2.0"}}\n'),
    "web/src/app.ts": "export function f(a: number) { return a ? 1 : 2; }\n",
}


def _layered_repo(root: Path, extra: dict[str, str] | None = None) -> Path:
    files = {f"{layer}/{name}": body for layer in LAYERS
             for name, body in (("__init__.py", ""), ("core.py", MODULE))}
    files.update({"tests/test_layers.py": TEST, "pyproject.toml": PYPROJECT, **(extra or {})})
    for rel, body in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(body, encoding="utf-8")
    git_init_repo(root)
    git_commit_all(root, "layers")
    return root


def _adopt(repo: Path, *init_args: str) -> None:
    res = run_cli(repo, "init", *init_args)
    assert res.returncode == 0, res.stdout + res.stderr
    git_commit_all(repo, "adopt crapkit")


def _scored(repo: Path) -> list[list[str]]:
    """The first coverage run's scored rows, scope column first."""
    res = run_cli(repo, "coverage", "--export", "scored.tsv")
    assert res.returncode == 0, res.stdout + res.stderr
    lines = (repo / "scored.tsv").read_text(encoding="utf-8").splitlines()
    assert lines[0].startswith("scope\t"), lines[0]
    return [line.split("\t") for line in lines[1:]]


def test_the_folded_config_passes_doctor_and_scores_what_the_per_package_one_scores(tmp_path):
    folded = _layered_repo(tmp_path / "folded")
    per_package = _layered_repo(tmp_path / "per-package")
    _adopt(folded)
    _adopt(per_package, "--scopes", "per-package")

    doctor = run_cli(folded, "doctor")
    folded_rows, package_rows = _scored(folded), _scored(per_package)

    assert doctor.returncode == 0, doctor.stdout + doctor.stderr
    assert (folded / "crapkit.toml").read_text(encoding="utf-8").count("[[scope]]") == 1
    assert {row[0] for row in folded_rows} == {"python"}
    assert {row[0] for row in package_rows} == set(LAYERS)
    assert len(folded_rows) == len(LAYERS)
    assert sorted(row[1:] for row in folded_rows) == sorted(row[1:] for row in package_rows)


def test_a_vitest_workspace_in_a_folded_repo_keeps_its_scope_and_lane(tmp_path):
    repo = _layered_repo(tmp_path / "repo", WEB)

    res = run_cli(repo, "init")

    assert res.returncode == 0, res.stdout + res.stderr
    cfg = load_config_text((repo / "crapkit.toml").read_text(encoding="utf-8"))
    assert {scope.name: scope.paths for scope in cfg.scopes} == {"web": ("web",), "python": LAYERS}
    js = next(lane for lane in cfg.lanes if lane.name == "js-web")
    assert (js.cwd, js.scopes) == ("web", ("web",))
