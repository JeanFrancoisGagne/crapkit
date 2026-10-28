"""How `crapkit init` cuts scopes on a repo with many top-level packages.

A language with more than FOLD_PAST top-level packages gets one scope over all
of them; every other language stays one scope per package. `--scopes` forces
either layout, and a directory holding a workspace that names its own runner
keeps its own scope under every layout, since its lane runs there. An init over
an existing crapkit.toml changes no scope.

Three fixtures set FOLD_PAST: a layered repo of 100 top-level python packages
(the shape a first outside install met), a 3-package library and a 12-package
monorepo. Only the file lists are built here; nothing runs but init itself.
"""
import pytest

from raw_git import checkout, commit, repository

from crapkit.cli.parser import _help_topics, build_parser, main
from crapkit.config import load_config_text
from crapkit.scaffold import (FOLD_PAST, cut_scopes, detect_lanes, npm_package, sniff_scopes,
                              starter_toml)
from crapkit.universe import owning_scope, scope_matchers

PY_LANES = detect_lanes(frozenset({"pyproject.toml"}), None)


def _names(prefix: str, count: int) -> list[str]:
    return [f"{prefix}{i:03d}" for i in range(1, count + 1)]


def _python_packages(prefix: str, count: int) -> list[str]:
    """`count` top-level python packages, two modules each."""
    return [f"{name}/{module}" for name in _names(prefix, count)
            for module in ("__init__.py", "core.py")]


def _ts_dirs(prefix: str, count: int) -> list[str]:
    return [f"{name}/index.ts" for name in _names(prefix, count)]


LAYERED = _python_packages("l", 100) + ["tests/test_layers.py", "pyproject.toml"]
LIBRARY = ["api/core.py", "cli/main.py", "store/db.py", "tests/test_api.py", "pyproject.toml"]
MONOREPO = _python_packages("svc", 12) + ["tests/test_services.py", "pyproject.toml"]
LAYERS = tuple(_names("l", 100))

VITEST = {"scripts": {"test": "vitest run"}, "devDependencies": {"vitest": "^3.2.0"}}


def _cut(files, layout=None, packages=None):
    return cut_scopes(sniff_scopes(files), layout, packages)


def _config(files, layout=None, packages=None, lanes=PY_LANES):
    """The crapkit.toml init writes for these files, loaded back."""
    cut = _cut(files, layout, packages)
    return load_config_text(starter_toml(cut.languages, lanes, tracked=files,
                                         package_json=packages, paths=cut.paths))


# --- the three fixtures that set FOLD_PAST ---------------------------------------

def test_the_layered_repo_folds_into_one_python_scope():
    cut = _cut(LAYERED)

    assert cut.languages == {"python": ("python",)}
    assert cut.paths == {"python": LAYERS}


@pytest.mark.parametrize("files, count", [(LIBRARY, 3), (MONOREPO, 12)],
                         ids=["3-package-library", "12-package-monorepo"])
def test_a_repo_at_or_under_fold_past_keeps_one_scope_per_package(files, count):
    sniffed = sniff_scopes(files)
    cut = cut_scopes(sniffed)

    assert len(cut.languages) == count
    assert cut.languages == sniffed
    assert cut.paths == {name: (name,) for name in sniffed}


def test_fold_past_is_the_smallest_count_that_folds_the_layered_repo_alone():
    """12 keeps the 12-package monorepo per package, and one more package folds."""
    assert FOLD_PAST == 12
    assert _cut(_python_packages("svc", FOLD_PAST + 1)).languages == {"python": ("python",)}


# --- --scopes forces either layout -------------------------------------------------

def test_per_package_writes_one_scope_per_package_on_the_layered_repo():
    cut = _cut(LAYERED, "per-package")

    assert cut.paths == {name: (name,) for name in LAYERS}


def test_per_language_folds_the_three_package_library():
    cut = _cut(LIBRARY, "per-language")

    assert cut.languages == {"python": ("python",)}
    assert cut.paths == {"python": ("api", "cli", "store")}


def test_a_package_keeps_the_languages_no_folded_scope_took():
    """l001 also holds TypeScript, which has one package and stays per package."""
    files = LAYERED + ["l001/ui/app.ts"]
    cut = _cut(files)
    matchers = scope_matchers(_config(files).scopes)

    assert cut.languages == {"l001": ("typescript",), "python": ("python",)}
    assert (cut.paths["l001"], cut.paths["python"]) == (("l001",), LAYERS)
    assert owning_scope("l001/ui/app.ts", matchers) == "l001"
    assert owning_scope("l001/core.py", matchers) == "python"


# --- a directory a workspace lane routes to keeps its own scope ----------------------

@pytest.mark.parametrize("layout", [None, "per-language"])
def test_a_workspace_with_its_own_runner_keeps_its_scope_and_lane(layout):
    """13 more TypeScript directories fold; the vitest workspace does not."""
    packages = {"": npm_package({"private": True}), "web": npm_package(VITEST)}
    files = LAYERED + _ts_dirs("ui", 13) + ["web/src/app.ts", "web/package.json", "package.json"]
    lanes = detect_lanes(frozenset({"pyproject.toml"}), packages)

    cfg = _config(files, layout, packages, lanes)

    paths = {scope.name: scope.paths for scope in cfg.scopes}
    assert paths == {"web": ("web",), "python": LAYERS, "typescript": tuple(_names("ui", 13))}
    js = next(lane for lane in cfg.lanes if lane.name == "js")
    assert (js.cwd, js.scopes) == ("web", ("web", "typescript"))


def test_workspaces_that_each_name_a_runner_stay_one_scope_each():
    names = _names("app", FOLD_PAST + 2)
    packages = {"": npm_package({"private": True}), **{n: npm_package(VITEST) for n in names}}

    cut = _cut([f"{n}/src/index.ts" for n in names], None, packages)

    assert cut.paths == {name: (name,) for name in names}


def test_a_nested_workspace_keeps_the_top_level_directory_that_holds_it():
    packages = {"packages/web": npm_package(VITEST)}
    files = _ts_dirs("ui", 3) + ["packages/web/src/app.ts"]

    cut = _cut(files, "per-language", packages)

    assert cut.paths == {"packages": ("packages",), "typescript": tuple(_names("ui", 3))}


# --- what starter_toml writes for a cut ----------------------------------------------

def test_a_folded_scope_lists_a_path_per_line_and_a_package_scope_keeps_its_one_line():
    cut = _cut(LAYERED + ["l001/ui/app.ts"])

    text = starter_toml(cut.languages, paths=cut.paths)

    assert '[[scope]]\nname = "l001"\npaths = ["l001"]\nlanguages = ["typescript"]\n' in text
    assert '[[scope]]\nname = "python"\npaths = [\n  "l001",\n  "l002",\n' in text
    assert '  "l100",\n]\nlanguages = ["python"]\n' in text


def test_a_per_package_cut_writes_the_file_init_wrote_before_folding():
    sniffed = sniff_scopes(LIBRARY)
    cut = cut_scopes(sniffed)

    assert (starter_toml(cut.languages, PY_LANES, tracked=LIBRARY, paths=cut.paths)
            == starter_toml(sniffed, PY_LANES, tracked=LIBRARY))


@pytest.mark.parametrize("extra, entry", [
    ([], "python -m pytest tests -q -p no:cacheprovider"),
    (["l001/tests/test_core.py"], "python -m pytest {files} -q -p no:cacheprovider"),
], ids=["tests-outside", "tests-inside-a-package"])
def test_the_folded_scope_reads_its_tests_off_its_paths_not_its_name(extra, entry):
    """A test file under l001/ belongs to scope `python`, so `{files}` narrows
    the run; with every test under tests/, the whole suite runs from there."""
    cfg = _config(LAYERED + extra)

    assert dict(cfg.scoped_tests)["python"] == entry


def test_a_test_directory_inside_a_folded_package_is_no_second_repo_test_directory():
    """web keeps its own scope and holds no test, so it runs the whole suite
    from tests/. l001/tests/ lies inside scope `python`, so it is no rival."""
    files = LAYERED + ["l001/tests/test_core.py", "web/tool.py"]

    cfg = _config(files, None, {"web": npm_package(VITEST)})

    assert dict(cfg.scoped_tests)["web"] == "python -m pytest tests -q -p no:cacheprovider"


# --- the init command ------------------------------------------------------------------

def _repo(tmp_path, files: list[str]):
    root = repository(tmp_path / "repo")
    commit(root, files={path.encode(): b"def f(x):\n    return x or 0\n" for path in files})
    checkout(root)
    return root


def _scope_count(root) -> int:
    return (root / "crapkit.toml").read_text(encoding="utf-8").count("[[scope]]")


def test_init_folds_the_layered_repo_and_names_the_way_back(tmp_path, capsys):
    root = _repo(tmp_path, _python_packages("l", 100))

    assert main(["init", "--repo", str(root)]) == 0

    out = capsys.readouterr().out
    assert _scope_count(root) == 1
    assert "wrote crapkit.toml with 1 scope(s): python\n" in out
    assert "scope 'python' takes 100 top-level python package(s); for one scope per package, " \
           "delete crapkit.toml and run `" in out
    assert " init --scopes per-package`\n" in out


def test_init_scopes_per_package_writes_a_scope_per_package_and_no_fold_line(tmp_path, capsys):
    root = _repo(tmp_path, _python_packages("l", 100))

    assert main(["init", "--repo", str(root), "--scopes", "per-package"]) == 0

    assert _scope_count(root) == 100
    assert "takes" not in capsys.readouterr().out


@pytest.mark.parametrize("gitignore_done", [True, False], ids=["refused", "finishes-gitignore"])
def test_init_over_an_initialized_repo_leaves_every_scope_byte_identical(tmp_path, capsys,
                                                                           gitignore_done):
    root = _repo(tmp_path, _python_packages("l", 100))
    assert main(["init", "--repo", str(root), "--scopes", "per-package"]) == 0
    before = (root / "crapkit.toml").read_bytes()
    if not gitignore_done:
        (root / ".gitignore").unlink()

    code = main(["init", "--repo", str(root), "--scopes", "per-language"])

    assert code == (3 if gitignore_done else 0)
    assert (root / "crapkit.toml").read_bytes() == before


# --- init --help ----------------------------------------------------------------------

def test_init_help_names_the_flag_both_layouts_and_fold_past_in_ascii():
    text = _help_topics(build_parser())["init"].format_help()
    words = " ".join(text.split())

    assert "--scopes {per-package,per-language}" in words
    assert f"more than {FOLD_PAST} top-level" in words
    assert text.isascii()
