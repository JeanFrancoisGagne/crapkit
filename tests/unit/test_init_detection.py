"""What `crapkit init` can know about a repo's test runners from files alone.

A starter config whose lanes are all commented out scores every function
no-lane, so the burn-down has nothing to rank. Detection is file presence and
package.json content only — nothing is executed, nothing is imported.
"""
import pytest

from crapkit.config import load_config_text
from crapkit.scaffold import (DEFAULT_EXCLUDES, LaneSpec, NpmPackage, detect_lanes,
                              gitignore_entries, gitignore_update, live_lanes, lockfile_runner,
                              npm_package, pytest_testpaths, python_launcher, sniff_scopes,
                              source_candidates, starter_toml)
from crapkit.scaffold import _testpath_slug

SCOPES = {"pylib": ("python",), "src": ("typescript",)}


def _package(**payload) -> NpmPackage:
    """One package.json object as init hands it to scaffold: parsed once, by
    cli.admin, into the fields init reads."""
    return npm_package(payload)


def test_a_pyproject_yields_a_live_pytest_lane():
    (lane,) = detect_lanes(frozenset({"pyproject.toml"}), None)
    assert lane.parser == "coveragepy"
    assert lane.command == ("python -m pytest --cov --cov-branch "
                            "--cov-report=json:.crapkit/cov/py.json "
                            "--junitxml=.crapkit/cov/junit-py.xml "
                            "--continue-on-collection-errors")
    assert lane.artifact == ".crapkit/cov/py.json"
    # The junit file feeds the crashed-worker and no-new-failures checks (#26).
    assert lane.results_artifact == ".crapkit/cov/junit-py.xml"


def test_pytest_ini_and_setup_cfg_count_as_the_same_signal():
    assert detect_lanes(frozenset({"pytest.ini"}), None)[0].parser == "coveragepy"
    assert detect_lanes(frozenset({"setup.cfg"}), None)[0].parser == "coveragepy"
    assert detect_lanes(frozenset({"Makefile"}), None) == ()


def test_the_interpreter_the_config_will_call_is_the_one_that_resolves():
    (lane,) = detect_lanes(frozenset({"pyproject.toml"}), None, interpreter="python3")
    assert lane.command.startswith("python3 -m pytest ")


def test_a_test_script_names_the_command_npm_would_run():
    (lane,) = detect_lanes(frozenset(), {"": _package(scripts={"build": "tsc", "test": "node run.js"})})
    assert lane.command == "npm run test -- --coverage"
    assert lane.parser == "istanbul"
    assert lane.artifact == "coverage/coverage-final.json"


def test_the_first_test_prefixed_script_stands_in_for_a_missing_test_script():
    (lane,) = detect_lanes(frozenset(), {"": _package(scripts={"test:unit": "vitest run",
                                                               "test:e2e": "playwright"})})
    assert lane.command == "npm run test:e2e -- --coverage", "sorted, so the choice is stable"


def test_a_dev_dependency_alone_is_enough_to_know_the_runner():
    (vitest,) = detect_lanes(frozenset(), {"": _package(devDependencies={"vitest": "^2.0.0"})})
    (jest,) = detect_lanes(frozenset(), {"": _package(devDependencies={"jest": "^29.0.0"})})
    assert vitest.command.startswith("npx vitest run --coverage")
    assert jest.command.startswith("npx jest --coverage")


def test_a_package_json_with_neither_signal_detects_nothing():
    assert detect_lanes(frozenset(), {"": _package(dependencies={"react": "^19.0.0"})}) == ()


def test_both_runners_detected_gives_two_lanes_in_a_fixed_order():
    lanes = detect_lanes(frozenset({"pyproject.toml"}), {"": _package(scripts={"test": "vitest run"})})
    assert [lane.parser for lane in lanes] == ["coveragepy", "istanbul"]


def test_a_detected_lane_claims_the_scopes_that_speak_its_languages():
    lanes = detect_lanes(frozenset({"pyproject.toml"}), {"": _package(scripts={"test": "vitest run"})})
    cfg = load_config_text(starter_toml(SCOPES, lanes))
    assert {lane.name: lane.scopes for lane in cfg.lanes} == {"py": ("pylib",), "js": ("src",)}


def test_a_detected_runner_with_no_scope_to_measure_stays_a_template():
    """pyproject.toml in a repo whose only source is TypeScript: a lane with an
    empty scopes list measures nothing and would hide the real gap."""
    lanes = detect_lanes(frozenset({"pyproject.toml"}), None)
    text = starter_toml({"src": ("typescript",)}, lanes)
    assert load_config_text(text).lanes == ()
    assert '# parser = "coveragepy"' in text


def test_the_undetected_half_keeps_its_commented_template():
    text = starter_toml(SCOPES, detect_lanes(frozenset({"pyproject.toml"}), None))
    assert '# parser = "istanbul"' in text
    assert '# parser = "coveragepy"' not in text
    # a placeholder, not a real scope: writing one pointed a TS lane template
    # at a python project's sources
    assert '# scopes = ["<your-scope>"]' in text


def test_with_no_runner_detected_both_templates_stay_commented():
    text = starter_toml(SCOPES)
    assert load_config_text(text).lanes == ()
    assert text.count("# [[lane]]") == 2


# --- what init tells you when there is nothing tracked to scope ---------------

def test_the_files_init_would_scope_are_counted_out_of_a_raw_path_list():
    files = ["app/m.py", "README.md", "app/m.test.py", "loose.py", "app\\win.py"]

    assert source_candidates(files) == ["app/m.py"]


def test_a_tree_of_nothing_but_tests_and_docs_has_no_candidates():
    assert source_candidates(["docs/guide.md", "tests/test_m.py", "app/conftest.py"]) == []


# --- the artifacts init's own lanes will drop in the consumer's tree ----------

def test_the_ignore_list_covers_crapkits_store_and_each_written_lanes_artifact():
    lanes = detect_lanes(frozenset({"pyproject.toml"}), {"": _package(scripts={"test": "node run.js"})})

    text, added = gitignore_update("", live_lanes(lanes, SCOPES))

    assert added == [".crapkit/", ".coverage", "__pycache__/", "coverage/"]
    assert text.endswith(".crapkit/\n.coverage\n__pycache__/\ncoverage/\n")


def test_an_artifact_inside_a_directory_ignores_the_directory():
    """istanbul writes a whole coverage/ tree beside coverage-final.json; ignoring
    the one file leaves the rest of it in `git status`."""
    lanes = detect_lanes(frozenset(), {"": _package(scripts={"test": "node run.js"})})

    _, added = gitignore_update("", live_lanes(lanes, SCOPES))

    assert added == [".crapkit/", "coverage/"]


def test_entries_the_gitignore_already_carries_are_never_repeated():
    lanes = detect_lanes(frozenset({"pyproject.toml"}), None)

    text, added = gitignore_update("node_modules/\n.crapkit/\n", live_lanes(lanes, SCOPES))

    assert added == [".coverage", "__pycache__/"]
    assert text.count(".crapkit/") == 1


def test_a_gitignore_that_already_covers_everything_is_left_byte_identical():
    current = "node_modules/\n.crapkit/\n.coverage\n__pycache__/\n"
    lanes = detect_lanes(frozenset({"pyproject.toml"}), None)

    assert gitignore_update(current, live_lanes(lanes, SCOPES)) == (current, [])


def test_a_file_with_no_trailing_newline_is_not_merged_into_its_last_entry():
    text, _ = gitignore_update("node_modules/", ())

    assert text.splitlines()[0] == "node_modules/"
    assert ".crapkit/" in text.splitlines()


def test_a_lane_with_no_scope_to_measure_contributes_no_ignore_entry():
    """Same rule as the config: a lane init did not write cannot dirty the tree."""
    lanes = detect_lanes(frozenset({"pyproject.toml"}), None)

    assert live_lanes(lanes, {"src": ("typescript",)}) == ()
    assert gitignore_update("", live_lanes(lanes, {"src": ("typescript",)}))[1] == [".crapkit/"]


# --- where the lanes init writes put their artifacts -------------------------
#
# A 14-lane consumer grew fifteen coverage-* directories and seven junit files
# at its root, one per lane, because every scaffolded lane wrote where its
# runner defaults to. .crapkit/ is ignored the moment init runs, so an artifact
# under it costs the consumer's tree nothing.

def test_the_pytest_lane_reports_under_the_crapkit_directory():
    (lane,) = detect_lanes(frozenset({"pyproject.toml"}), None)

    assert lane.artifact == ".crapkit/cov/py.json"
    assert "--cov-report=json:.crapkit/cov/py.json" in lane.command


def test_vitest_is_routed_with_the_flag_vitest_spells_it_with():
    """Both of vitest's reports, because vitest ships the junit reporter: a lane
    with no results_artifact runs with the crashed-worker and no-new-failures
    checks off, and doctor WARNed about the config init had just written."""
    (lane,) = detect_lanes(frozenset(), {"": _package(devDependencies={"vitest": "^2.0.0"})})

    assert lane.command == ("npx vitest run --coverage "
                            "--coverage.reportsDirectory=.crapkit/cov/js "
                            "--coverage.reportOnFailure "
                            "--reporter=default --reporter=junit "
                            "--outputFile=.crapkit/cov/js/junit.xml")
    assert lane.artifact == ".crapkit/cov/js/coverage-final.json"
    assert lane.results_artifact == ".crapkit/cov/js/junit.xml"


def test_jest_is_routed_with_the_flag_jest_spells_it_with():
    """jest's junit reporter is a package of its own. Absent, the coverage flag
    is all init may write: `--reporters=jest-junit` jest cannot resolve fails
    the run outright, which is worse than the WARN it would silence."""
    (lane,) = detect_lanes(frozenset(), {"": _package(devDependencies={"jest": "^29.0.0"})})

    assert lane.command == "npx jest --coverage --coverageDirectory=.crapkit/cov/js"
    assert lane.artifact == ".crapkit/cov/js/coverage-final.json"
    assert lane.results_artifact == ""
    assert lane.env == ()


def test_jest_junit_installed_earns_the_reporter_and_the_env_that_places_it():
    """jest-junit reads no path off the command line, so the two variables are
    what keep its report out of the repo root."""
    (lane,) = detect_lanes(frozenset(), {"": _package(devDependencies={"jest": "^29.0.0",
                                                                       "jest-junit": "^16.0.0"})})

    assert lane.command == ("npx jest --coverage --coverageDirectory=.crapkit/cov/js "
                            "--reporters=default --reporters=jest-junit")
    assert lane.results_artifact == ".crapkit/cov/js/junit.xml"
    assert lane.env == (("JEST_JUNIT_OUTPUT_DIR", ".crapkit/cov/js"),
                        ("JEST_JUNIT_OUTPUT_NAME", "junit.xml"))


def test_a_test_script_is_routed_when_devdependencies_name_one_runner():
    (lane,) = detect_lanes(frozenset(), {"": _package(scripts={"test": "vitest run"},
                                                       devDependencies={"vitest": "^2.0.0"})})

    assert lane.command == ("npm run test -- --coverage "
                            "--coverage.reportsDirectory=.crapkit/cov/js "
                            "--coverage.reportOnFailure "
                            "--reporter=default --reporter=junit "
                            "--outputFile=.crapkit/cov/js/junit.xml")
    assert lane.artifact == ".crapkit/cov/js/coverage-final.json"


def test_a_package_json_naming_no_runner_keeps_the_default_directory():
    """`npm test` can run anything. The two flags are not interchangeable, so an
    unnamed runner keeps the coverage directory its own default puts it in
    rather than getting a flag that would turn a working lane into exit 1."""
    (lane,) = detect_lanes(frozenset(), {"": _package(scripts={"test": "node run.js"})})

    assert lane.command == "npm run test -- --coverage"
    assert lane.artifact == "coverage/coverage-final.json"


def test_a_package_json_naming_both_runners_keeps_the_default_directory():
    both = {"": _package(scripts={"test": "node run.js"},
                         devDependencies={"jest": "^29.0.0", "vitest": "^2.0.0"})}

    (lane,) = detect_lanes(frozenset(), both)

    assert lane.command == "npm run test -- --coverage"
    assert lane.artifact == "coverage/coverage-final.json"


@pytest.mark.parametrize("script, dev, command, artifact", [
    ("vitest run", {}, "npm run test -- --coverage --coverage.reportsDirectory=.crapkit/cov/js "
     "--coverage.reportOnFailure --reporter=default --reporter=junit "
     "--outputFile=.crapkit/cov/js/junit.xml", ".crapkit/cov/js/coverage-final.json"),
    ("jest", {"vitest": "^2.0.0"}, "npm run test -- --coverage --coverageDirectory=.crapkit/cov/js",
     ".crapkit/cov/js/coverage-final.json"),
    ("pytest", {"vitest": "^2.0.0"}, "npm run test -- --coverage", "coverage/coverage-final.json"),
], ids=["vitest-beside-no-devdependencies", "jest-beside-vitest", "pytest-beside-vitest"])
def test_the_runner_the_test_script_runs_picks_the_flags(script, dev, command, artifact):
    """The flags follow the runner the script runs, as doctor reads the lane;
    devDependencies speak only when the script names none. Read from
    devDependencies alone, init handed vitest's flags to a script running jest
    or pytest, and gave a script running vitest none."""
    (lane,) = detect_lanes(frozenset(), {"": _package(scripts={"test": script}, devDependencies=dev)})

    assert (lane.command, lane.artifact) == (command, artifact)


def test_both_runners_installed_still_detect_the_lane_they_always_did():
    """The fallback is about the coverage directory only. Dropping the lane
    would leave the repo scoring every function no-lane instead."""
    (lane,) = detect_lanes(frozenset(), {"": _package(devDependencies={"jest": "^29.0.0",
                                                                       "vitest": "^2.0.0"})})

    assert lane.command == "npx jest --coverage"


def test_the_routed_config_init_writes_parses_back():
    """The istanbul command validator rejects a file filter beside --coverage.
    A dotted coverage flag is not one, and this is where that stays true."""
    lanes = detect_lanes(frozenset({"pyproject.toml"}),
                         {"": _package(devDependencies={"vitest": "^2.0.0"})})

    cfg = load_config_text(starter_toml(SCOPES, lanes))

    assert {lane.name: lane.artifact for lane in cfg.lanes} == {
        "py": ".crapkit/cov/py.json", "js": ".crapkit/cov/js/coverage-final.json"}
    assert {lane.name: lane.results_artifact for lane in cfg.lanes} == {
        "py": ".crapkit/cov/junit-py.xml",
        "js": ".crapkit/cov/js/junit.xml"}, "both junit paths survive the round trip"


def test_the_commented_templates_point_under_the_crapkit_directory_too():
    """A reader who uncomments a template must not reintroduce the litter."""
    text = starter_toml(SCOPES)

    assert '# artifact = ".crapkit/cov/py.json"' in text
    assert '# artifact = ".crapkit/cov/js/coverage-final.json"' in text
    assert "coverage/coverage-final.json" not in text


def test_routed_lanes_add_nothing_to_gitignore_beyond_the_store():
    """.crapkit/ already covers every artifact under it. What survives is what
    the pytest runner drops elsewhere in the tree."""
    lanes = detect_lanes(frozenset({"pyproject.toml"}),
                         {"": _package(devDependencies={"vitest": "^2.0.0"})})

    assert gitignore_entries(live_lanes(lanes, SCOPES)) == [".crapkit/", ".coverage",
                                                            "__pycache__/"]


# --- the scoped_tests stub ----------------------------------------------------

def test_init_writes_live_entries_for_the_runner_it_detected():
    """AGENTS.md's loop step 5 is `crapkit test-scoped FILES`, which needs one
    template per scope. The pytest lane's presence signal makes the python
    command known-good, so it lands live, in the whole-suite form since no
    tracked file list says the scope holds its own tests; with no package.json
    naming a runner the js entry is the commented placeholder."""
    text = starter_toml(SCOPES, detect_lanes(frozenset({"pyproject.toml"}), None))

    assert "[crapkit.scoped_tests]" in text
    assert 'pylib = "python -m pytest -q -p no:cacheprovider"' in text
    assert '# src = "<your test command> {files}"' in text


def test_the_stub_stays_commented_so_no_scope_gets_a_command_it_cannot_run():
    cfg = load_config_text(starter_toml(SCOPES))

    assert cfg.scoped_tests == ()


def test_the_stub_uncomments_into_a_config_crapkit_reads_back():
    """A stub a reader cannot uncomment is decoration. Everything from the table
    header down is one paste."""
    text = starter_toml(SCOPES, detect_lanes(frozenset({"pyproject.toml"}), None))
    live = "\n".join(ln.removeprefix("# ") for ln in text.splitlines()
                     if ln.startswith("# src = "))

    cfg = load_config_text(text + "\n" + live)

    assert dict(cfg.scoped_tests) == {
        "pylib": "python -m pytest -q -p no:cacheprovider",
        "src": "<your test command> {files}"}


def test_a_scope_in_a_language_with_no_known_runner_gets_a_placeholder():
    text = starter_toml({"cmd": ("go",)})

    assert '# cmd = "<your test command> {files}"' in text


def test_a_detected_pytest_lane_activates_the_python_scoped_tests_entry():
    """The presence signal that wrote the py coverage lane is the same signal
    that makes `python -m pytest` known-good, so init writes it live:
    a fresh repo then has no scoped-tests gap for doctor to warn about."""
    lanes = detect_lanes(frozenset({"pyproject.toml"}), None)
    cfg = load_config_text(starter_toml({"src": ("python",)}, lanes))

    assert dict(cfg.scoped_tests)["src"] == "python -m pytest -q -p no:cacheprovider"


def test_an_undetected_runner_keeps_its_scoped_tests_entry_commented():
    lanes = detect_lanes(frozenset({"pyproject.toml"}), None)
    text = starter_toml({"src": ("python",), "ui": ("typescript",)}, lanes)
    cfg = load_config_text(text)

    assert "src" in dict(cfg.scoped_tests)
    assert "ui" not in dict(cfg.scoped_tests)
    assert '# ui = "<your test command> {files}"' in text


# --- the environment the scaffolded lane binds to -----------------------------
#
# `python -m pytest` binds to whatever venv the shell has active. In two
# worktrees of one branch that is how a lane run in checkout A imports checkout
# B's sources through B's editable install — which either dies in collection or,
# when the two APIs agree, measures B and scores A as untested. A lockfile is the
# repo saying which environment is the right one, and the manager's `run` is the
# only spelling that binds to it.

def test_a_uv_lock_pins_the_lane_to_the_projects_own_environment():
    """The manager prefixes the whole invocation and changes nothing else: the
    junit flag and results_artifact the crashed-worker and no-new-failures
    checks read still ride on the lane."""
    (lane,) = detect_lanes(frozenset({"pyproject.toml"}), None, interpreter="uv run python")

    assert lane.command == ("uv run python -m pytest --cov --cov-branch "
                            "--cov-report=json:.crapkit/cov/py.json "
                            "--junitxml=.crapkit/cov/junit-py.xml "
                            "--continue-on-collection-errors")
    assert lane.results_artifact == ".crapkit/cov/junit-py.xml"


def test_each_lockfile_names_the_manager_that_owns_the_environment():
    assert lockfile_runner(frozenset({"uv.lock"})) == "uv run"
    assert lockfile_runner(frozenset({"poetry.lock"})) == "poetry run"
    assert lockfile_runner(frozenset({"pdm.lock"})) == "pdm run"
    assert lockfile_runner(frozenset({"Pipfile.lock"})) == "pipenv run"


def test_no_lockfile_leaves_the_interpreter_alone():
    assert lockfile_runner(frozenset({"package-lock.json", "Cargo.lock"})) == ""


def test_two_lockfiles_resolve_the_same_way_every_time():
    """A repo mid-migration carries both. Declaration order decides, so the
    config init writes does not depend on which name a set iterated first."""
    assert lockfile_runner(frozenset({"poetry.lock", "uv.lock"})) == "uv run"


def test_the_scoped_tests_entry_runs_the_same_python_the_lane_does():
    """Step 3 measuring one environment and step 4 testing another is the same
    bug one command later."""
    lanes = detect_lanes(frozenset({"pyproject.toml"}), None, interpreter="uv run python")

    cfg = load_config_text(starter_toml({"src": ("python",)}, lanes))

    assert dict(cfg.scoped_tests)["src"] == (
        "uv run python -m pytest -q -p no:cacheprovider")


def test_the_launcher_is_read_back_off_the_lane_rather_than_guessed():
    assert python_launcher(detect_lanes(frozenset({"pytest.ini"}), None,
                                        interpreter="poetry run python")) == "poetry run python"
    assert python_launcher(()) == "python", "no pytest lane, no claim to make"
    assert python_launcher(detect_lanes(frozenset(), {"": _package(scripts={"test": "vitest run"})})) \
        == "python", "a js lane says nothing about python"


def test_a_managed_lane_still_reads_as_the_confirmed_pytest_runner():
    """The `-m pytest` shape is what marks the python scoped-tests entry live;
    a manager prefix in front of it must not retire that."""
    lanes = detect_lanes(frozenset({"pyproject.toml"}), None, interpreter="pdm run python")

    assert "src" in dict(load_config_text(starter_toml({"src": ("python",)}, lanes)).scoped_tests)


def test_the_launcher_and_the_live_entry_read_the_same_lane():
    """One reading of which lane runs pytest, or none.

    A command ending at `-m pytest` was the pytest lane to `python_launcher`
    and not to the check that writes the scoped-tests entry live, so init wrote
    a commented template carrying a `uv run python` it had just refused to
    confirm.
    """
    lanes = (LaneSpec("py", "uv run python -m pytest", ".crapkit/cov/py.json",
                      "coveragepy", ("python",)),)

    live = "src" in dict(load_config_text(starter_toml({"src": ("python",)}, lanes)).scoped_tests)

    assert live == (python_launcher(lanes) != "python")


def test_the_commented_lane_template_carries_the_managers_python_too():
    """A repo that pins uv and ships no pytest marker gets the coveragepy lane
    as a commented template. Uncommenting it must hand the reader the command
    init would have written live, not a bare `python` bound to whichever venv
    the shell has active."""
    text = starter_toml({"pylib": ("python",)}, interpreter="uv run python")

    assert ('# command = "uv run python -m pytest --cov --cov-branch '
            '--cov-report=json:.crapkit/cov/py.json '
            '--junitxml=.crapkit/cov/junit-py.xml '
            '--continue-on-collection-errors"') in text
    assert '# pylib = "uv run python -m pytest -q -p no:cacheprovider"' in text, \
        "one launcher for every python line the file holds"
    assert '# command = "npx vitest run --coverage' in text, "the js template is untouched"


def test_with_no_lockfile_the_commented_template_keeps_the_bare_name():
    text = starter_toml({"pylib": ("python",)})

    assert '# command = "python -m pytest --cov --cov-branch' in text
    assert '# pylib = "python -m pytest -q -p no:cacheprovider"' in text


# --- a red test must still leave a coverage report ----------------------------
#
# vitest writes no coverage report when a test fails, so the first `crapkit
# coverage` on a repo with one red test exited 5 naming a missing
# coverage-final.json: a message about a file, for a run that was really about a
# flag. The junit report landed either way, which made the run look half
# finished. jest writes its report on a red run already, and exits on a flag it
# does not know, so this flag is vitest's alone.

def test_the_vitest_lane_asks_for_a_report_even_when_a_test_fails():
    (lane,) = detect_lanes(frozenset(), {"": _package(devDependencies={"vitest": "^2.0.0"})})

    assert "--coverage.reportOnFailure" in lane.command


def test_the_commented_vitest_template_carries_the_flag_the_live_lane_carries():
    """What a reader uncomments has to be what init would have written live."""
    assert "--coverage.reportOnFailure" in starter_toml({"web": ("typescript",)})


def test_jest_never_gets_the_flag_vitest_spells_it_with():
    (lane,) = detect_lanes(frozenset(), {"": _package(devDependencies={"jest": "^29.0.0"})})

    assert "reportOnFailure" not in lane.command


# --- the excludes reach the repo root -----------------------------------------
#
# A leading `**/` matches zero or more directories, so `**/vendor/**` reaches a
# repo-root vendor/ as well as a nested one. Under fnmatch alone it needed a
# directory before `vendor`: init turned a root vendor/ into a scope no lane
# measured, doctor FAILed it, and 0.4.12 wrote every glob twice to get around
# it. The doubled list is gone; the prefix alone does the work.

def _default_match():
    from crapkit.universe import exclude_matcher

    return exclude_matcher(DEFAULT_EXCLUDES)


def test_the_default_excludes_reach_a_repo_root_tree():
    from crapkit.universe import excluded

    match = _default_match()

    assert excluded("vendor/lib.js", match)
    assert excluded("dist/bundle.js", match)
    assert excluded("build/gen.py", match)
    assert excluded("node_modules/pkg/index.js", match)
    assert excluded("conftest.py", match)
    assert excluded("test_thing.py", match)
    assert excluded("main_test.go", match)


def test_the_default_excludes_still_leave_source_in_the_corpus():
    from crapkit.universe import excluded

    match = _default_match()

    assert not excluded("src/pkg/mod.py", match)
    assert not excluded("web/src/w.ts", match)
    assert not excluded("a/b.py", match)
    assert not excluded("build.sh", match), "a root build SCRIPT is production code"


def test_a_repo_root_vendor_tree_is_never_sniffed_as_a_scope():
    assert sniff_scopes(["vendor/lib.js", "web/app.ts"]) == {"web": ("typescript",)}


def test_every_default_glob_is_written_once_and_opens_with_the_prefix():
    """No root duplicates: the prefix reaches the root on its own, and a reader
    editing the list should meet each pattern one time."""
    assert len(DEFAULT_EXCLUDES) == len(set(DEFAULT_EXCLUDES))
    assert all(glob.startswith("**/") for glob in DEFAULT_EXCLUDES), DEFAULT_EXCLUDES


def test_generated_trees_leave_the_corpus_by_default():
    """A monorepo lead's first next-item was a generated client at crap 90,
    because none of the defaults spelled `generated`."""
    from crapkit.universe import excluded

    match = _default_match()

    assert excluded("api/src/generated/client.ts", match)
    assert excluded("generated/client.ts", match)
    assert excluded("web/__generated__/graphql.ts", match)
    assert excluded("api/client.generated.ts", match)
    assert sniff_scopes(["generated/client.ts", "web/app.ts"]) == {"web": ("typescript",)}


def test_init_writes_the_excludes_one_glob_per_line():
    text = starter_toml({"calc": ("python",)})
    block = text.split("[exclude]", 1)[1].split("\n[", 1)[0]

    quoted = [ln.strip() for ln in block.splitlines() if ln.strip().startswith('"')]
    assert len(quoted) == len(DEFAULT_EXCLUDES), block
    assert all(ln.count('"') == 2 for ln in quoted), "one glob per line"
    assert load_config_text(text).exclude_globs == DEFAULT_EXCLUDES


# --- a monorepo names its runner in the workspace that owns the tests ---------
#
# init read the root package.json and nothing else. In a workspace repo the root
# `test` script only chains the workspaces' own and the runner lives one level
# down, so init wrote a lane with no routing at all: doctor WARNed twice about
# the config init had just written, and the lane could not produce the artifact
# it was asked for.

def _workspace_packages(directory: str) -> dict[str, NpmPackage]:
    return {"": _package(scripts={"test": "npm run --workspaces test"},
                         devDependencies={"typescript": "^5.0.0"}),
            directory: _package(scripts={"test": "vitest run"},
                                devDependencies={"vitest": "^2.0.0"})}


def test_the_one_workspace_that_names_a_runner_gets_the_lane():
    (lane,) = detect_lanes(frozenset(), _workspace_packages("web"))

    assert lane.name == "js-web"
    assert lane.cwd == "web"
    assert lane.command == ("npm run test -- --coverage "
                            "--coverage.reportsDirectory=../.crapkit/cov/js-web "
                            "--coverage.reportOnFailure "
                            "--reporter=default --reporter=junit "
                            "--outputFile=../.crapkit/cov/js-web/junit.xml")
    assert lane.artifact == ".crapkit/cov/js-web/coverage-final.json", "resolved from the root"
    assert lane.results_artifact == ".crapkit/cov/js-web/junit.xml"


def test_a_nested_workspace_climbs_back_to_the_root_once_per_level():
    (lane,) = detect_lanes(frozenset(), _workspace_packages("packages/web"))

    assert lane.name == "js-packages-web"
    assert lane.cwd == "packages/web"
    assert "--coverage.reportsDirectory=../../.crapkit/cov/js-packages-web" in lane.command
    assert "--outputFile=../../.crapkit/cov/js-packages-web/junit.xml" in lane.command


def test_a_workspace_with_no_test_script_runs_its_runner_directly():
    packages = {"": _package(scripts={"test": "npm run --workspaces test"}),
                "web": _package(devDependencies={"vitest": "^2.0.0"})}

    (lane,) = detect_lanes(frozenset(), packages)

    assert lane.command.startswith("npx vitest run --coverage ")
    assert lane.cwd == "web"


def test_two_workspaces_naming_a_runner_each_get_their_own_lane():
    packages = {"": _package(scripts={"test": "npm run --workspaces test"}),
                "web": _package(devDependencies={"vitest": "^2.0.0"}),
                "api": _package(devDependencies={"jest": "^29.0.0"})}

    lanes = detect_lanes(frozenset(), packages)

    assert [(lane.name, lane.cwd) for lane in lanes] == [("js-api", "api"), ("js-web", "web")]
    assert "--coverageDirectory=../.crapkit/cov/js-api" in lanes[0].command
    assert "--coverage.reportsDirectory=../.crapkit/cov/js-web" in lanes[1].command


def test_a_root_that_names_the_runner_itself_keeps_the_root_lane():
    packages = {"": _package(scripts={"test": "vitest run"},
                             devDependencies={"vitest": "^2.0.0"}),
                "web": _package(devDependencies={"vitest": "^2.0.0"})}

    (lane,) = detect_lanes(frozenset(), packages)

    assert lane.cwd == ""
    assert "--coverage.reportsDirectory=.crapkit/cov/js" in lane.command


def test_the_workspace_lanes_cwd_survives_into_the_config_init_writes():
    lanes = detect_lanes(frozenset(), _workspace_packages("web"))

    cfg = load_config_text(starter_toml({"web": ("typescript",)}, lanes))

    (lane,) = cfg.lanes
    assert lane.cwd == "web"
# --- a suite whose testpaths cannot be collected in one process ---------------
#
# The full-suite guard refuses a positional in a pytest lane command, and the
# honest way past it on such a suite is one lane per testpath. init cannot know
# whether the whole suite collects — that would mean running it — so it writes
# the pattern commented out whenever the repo's pytest config names more than
# one testpath, and the reader who hits the collection error uncomments it.

PYTEST_INI = "[pytest]\ntestpaths = conform impl tests\n"
SETUP_CFG = "[tool:pytest]\ntestpaths =\n    conform\n    impl\n"
PYPROJECT_TESTPATHS = '[tool.pytest.ini_options]\ntestpaths = ["conform", "impl"]\n'
IMPL_SCOPE = {"impl": ("python",)}


def _uncommented_lane(text: str, name: str) -> str:
    """The stub a reader uncomments, uncommented the way they would do it."""
    lines = text.splitlines()
    start = lines.index(f'# name = "{name}"') - 1
    block = []
    for line in lines[start:]:
        if not line.startswith("# "):
            break
        block.append(line[2:])
    return "\n".join(block) + "\n"


def test_testpaths_are_read_from_each_file_pytest_reads_them_from():
    assert pytest_testpaths({"pytest.ini": PYTEST_INI}) == ("conform", "impl", "tests")
    assert pytest_testpaths({"setup.cfg": SETUP_CFG}) == ("conform", "impl")
    assert pytest_testpaths({"pyproject.toml": PYPROJECT_TESTPATHS}) == ("conform", "impl")


def test_pytest_ini_outranks_the_other_two_the_way_pytest_ranks_them():
    every = {"pytest.ini": PYTEST_INI, "pyproject.toml": PYPROJECT_TESTPATHS,
             "setup.cfg": SETUP_CFG}

    assert pytest_testpaths(every) == ("conform", "impl", "tests")


def test_a_config_naming_no_testpaths_or_not_parsing_reads_as_none():
    assert pytest_testpaths({}) == ()
    assert pytest_testpaths({"setup.cfg": "[metadata]\nname = app\n"}) == ()
    assert pytest_testpaths({"pyproject.toml": "[project]\nname = 'app'\n"}) == ()
    assert pytest_testpaths({"pytest.ini": "]]] not ini", "pyproject.toml": "[[["}) == ()


def test_the_section_that_names_no_testpaths_still_ends_the_search():
    """pytest reads one inifile and never consults a lower-ranked one. A
    `pytest.ini` carrying `[pytest]` is that file even when it names no
    testpaths, so a bare `pytest` collects from the rootdir and pyproject's
    list is dead text. Reading it anyway would write sibling lane stubs for
    paths the repo's real run never collects."""
    assert pytest_testpaths({"pytest.ini": "[pytest]\naddopts = -q\n",
                             "pyproject.toml": PYPROJECT_TESTPATHS}) == ()
    assert pytest_testpaths({"pyproject.toml": "[tool.pytest.ini_options]\naddopts = '-q'\n",
                             "setup.cfg": SETUP_CFG}) == ()


def test_a_single_testpath_leaves_the_detected_lane_alone():
    """One testpath collects in one process by definition, so there is nothing
    to split and no reason to put a second pattern in front of the reader."""
    text = starter_toml(IMPL_SCOPE, detect_lanes(frozenset({"pytest.ini"}), None),
                        testpaths=("tests",))

    assert "full_suite" not in text


def test_several_testpaths_add_one_commented_lane_each_at_full_suite_false():
    lanes = detect_lanes(frozenset({"pytest.ini"}), None)

    text = starter_toml(IMPL_SCOPE, lanes, testpaths=("conform", "impl"))

    assert '# name = "py-conform"' in text
    assert '# name = "py-impl"' in text
    assert '# artifact = ".crapkit/cov/py-conform.json"' in text
    assert text.count("# full_suite = false") == 2
    assert load_config_text(text).lanes[0].name == "py", "the detected lane still runs"


def test_an_uncommented_sibling_lane_parses_and_clears_the_full_suite_guard():
    """What a reader uncomments has to load. A pytest lane carrying a positional
    is exactly what the full-suite guard refuses, so a stub without its own
    `full_suite = false` would be a config crapkit cannot read back."""
    text = starter_toml(IMPL_SCOPE, detect_lanes(frozenset({"pytest.ini"}), None),
                        testpaths=("conform", "impl"))

    lane = load_config_text('[[scope]]\nname = "impl"\npaths = ["impl"]\n'
                            'languages = ["python"]\n'
                            + _uncommented_lane(text, "py-conform")).lanes[0]

    assert lane.full_suite is False
    assert lane.command.startswith("python -m pytest conform --cov")
    assert lane.results_artifact == ".crapkit/cov/junit-py-conform.xml"
    assert lane.scopes == ("impl",)


def test_sibling_lanes_each_name_their_own_coverage_data_file():
    """Both stubs start in one directory, where coverage.py writes `.coverage`
    unless told otherwise. Run at once under max_parallel_lanes, one of them
    died with `sqlite3.OperationalError: table coverage_schema already exists`."""
    from crapkit.doctor import shared_coverage_data

    text = starter_toml(IMPL_SCOPE, detect_lanes(frozenset({"pytest.ini"}), None),
                        testpaths=("conform", "impl"))

    lanes = load_config_text('[[scope]]\nname = "impl"\npaths = ["impl"]\n'
                             'languages = ["python"]\n'
                             + _uncommented_lane(text, "py-conform")
                             + _uncommented_lane(text, "py-impl")).lanes
    assert [dict(lane.env) for lane in lanes] == [{"COVERAGE_FILE": ".coverage.py-conform"},
                                                  {"COVERAGE_FILE": ".coverage.py-impl"}]
    assert shared_coverage_data(lanes) == ()


@pytest.mark.parametrize("testpaths, names", [
    (("tests", ".tests"), ["py-tests", "py--tests"]),
    (("tests", "../tests"), ["py-tests", "py----tests"]),
    (("./conform/", "..\\impl"), ["py-conform", "py----impl"]),
], ids=["dot-dir", "parent-dir", "backslash-parent"])
def test_each_sibling_lane_is_named_from_the_testpath_the_guard_reads(testpaths, names):
    """The slug read testpaths with `strip('./')`, so `.tests` and `../tests`
    named a lane `py-tests` beside the real tests/ one: two stubs with one name
    and one artifact, which the loader refuses once both are uncommented."""
    text = starter_toml(IMPL_SCOPE, detect_lanes(frozenset({"pytest.ini"}), None),
                        testpaths=testpaths)

    assert [line.split('"')[1] for line in text.splitlines()
            if line.startswith('# name = "py-')] == names


@pytest.mark.parametrize("testpath, positional", [
    ("..\\tests", "../tests"), ("..\\impl", "../impl"), ("./conform/", "conform"),
], ids=["tab-escape", "bad-escape", "dot-slash"])
def test_a_sibling_lane_names_its_testpath_in_the_guards_spelling(testpath, positional):
    """The stub wrote the testpath into a TOML string as pytest's config spells
    it. Uncommented, `..\\tests` read as `.<TAB>ests` and `..\\impl` did not
    parse; `/` is a separator pytest takes on every OS."""
    text = starter_toml(IMPL_SCOPE, detect_lanes(frozenset({"pytest.ini"}), None),
                        testpaths=("other", testpath))
    name = f"py-{_testpath_slug(testpath)}"

    lane = load_config_text('[[scope]]\nname = "impl"\npaths = ["impl"]\n'
                            'languages = ["python"]\n' + _uncommented_lane(text, name)).lanes[0]

    assert lane.command.startswith(f"python -m pytest {positional} --cov")


def test_a_repo_with_no_pytest_lane_gets_no_sibling_lanes():
    """testpaths without a detected pytest lane names no lane to split: the js
    lane measures none of those paths."""
    lanes = detect_lanes(frozenset(), {"": _package(scripts={"test": "vitest run"})})

    text = starter_toml({"src": ("typescript",)}, lanes, testpaths=("a", "b"))

    assert "full_suite" not in text


# --- one unimportable test file must not take the whole lane down -------------

def test_the_pytest_lane_keeps_going_past_a_collection_error():
    """pytest raises Interrupted at the END of collection when a module fails to
    import, so pytest-cov's session finish never runs and the lane writes no
    coverage JSON at all — one renamed module and every scope falls to no-lane,
    while the junit lands and makes the run read as half finished. This is
    pytest's `reportOnFailure`, and the vitest lane already carries its own."""
    (lane,) = detect_lanes(frozenset({"pyproject.toml"}), None)

    assert "--continue-on-collection-errors" in lane.command, lane.command


def test_the_commented_pytest_template_carries_the_same_flag():
    """What a reader uncomments has to be the command init would have written
    live, or the flag arrives one uncomment too late."""
    text = starter_toml({"pylib": ("python",)}, (), interpreter="python")

    assert "--continue-on-collection-errors" in text, text


# --- package.json fields of the wrong type ------------------------------------
#
# init took `scripts` and `devDependencies` as objects because `.get(key, {})`
# read that way, but the default only covers an absent key: a key present as
# null, a number, a list or a string reached `in` and ended init in a TypeError
# before crapkit.toml was written, or, for a list or a string of scripts, wrote
# a lane that runs a script npm does not have. Each malformed file now detects
# exactly what npm would read from it: scripts that are not an object, and a
# script whose command is not a string, are no scripts; a list of
# devDependencies names its packages, as npm reads it; anything else there
# names none.

_WORKSPACE_ROOT = _package(scripts={"test": "npm run --workspaces test"})
_VITEST = {"vitest": "^2.0.0"}
_READ_AS = {
    "scripts-null-beside-a-runner": ({"": _package(scripts=None, devDependencies=_VITEST)},
                                     {"": _package(devDependencies=_VITEST)}),
    "scripts-a-number": ({"": _package(scripts=5)}, {"": _package()}),
    "scripts-a-list": ({"": _package(scripts=["test"])}, {"": _package()}),
    "scripts-a-string": ({"": _package(scripts="vitest run")}, {"": _package()}),
    "script-command-null": ({"": _package(scripts={"test": None, "test:unit": "vitest"})},
                            {"": _package(scripts={"test:unit": "vitest"})}),
    "devDependencies-null": ({"": _package(scripts={"test": "vitest run"}, devDependencies=None)},
                             {"": _package(scripts={"test": "vitest run"})}),
    "devDependencies-a-number": ({"": _package(scripts={"test": "x"}, devDependencies=3)},
                                 {"": _package(scripts={"test": "x"})}),
    "devDependencies-a-string": ({"": _package(scripts={"test": "x"}, devDependencies="vitest")},
                                 {"": _package(scripts={"test": "x"})}),
    "devDependencies-a-list": ({"": _package(devDependencies=["vitest", 7])},
                               {"": _package(devDependencies={"vitest": ""})}),
    "workspace-devDependencies-null": (
        {"": _WORKSPACE_ROOT, "web": _package(devDependencies=None)},
        {"": _WORKSPACE_ROOT, "web": _package()}),
    "workspace-scripts-null": (
        {"": _WORKSPACE_ROOT, "web": _package(scripts=None, devDependencies=_VITEST)},
        {"": _WORKSPACE_ROOT, "web": _package(devDependencies=_VITEST)}),
}


@pytest.mark.parametrize("shape", list(_READ_AS))
def test_a_field_of_the_wrong_type_detects_what_npm_would_read(shape):
    malformed, meant = _READ_AS[shape]
    scopes = {"src": ("typescript",), "web": ("typescript",)}

    lanes = detect_lanes(frozenset(), malformed)

    assert lanes == detect_lanes(frozenset(), meant)
    assert (starter_toml(scopes, lanes, package_json=malformed)
            == starter_toml(scopes, lanes, package_json=meant))


def test_scripts_absent_beside_a_runner_runs_the_runner():
    (lane,) = detect_lanes(frozenset(), {"": _package(devDependencies=_VITEST)})

    assert lane.command.startswith("npx vitest run --coverage "), lane.command


def test_non_ascii_names_and_a_package_with_20000_scripts_still_pick_the_test_script():
    many = {f"build:{n}": "tsc" for n in range(20000)}
    accented = {"": _package(name="café-世界", scripts={"tést": "x", "test": "node run.js"})}

    (lane,) = detect_lanes(frozenset(), accented)
    (crowded,) = detect_lanes(frozenset(), {"": _package(scripts={**many, "test:z": "node run.js"})})

    assert lane.command == "npm run test -- --coverage"
    assert crowded.command == "npm run test:z -- --coverage"


def test_a_package_json_that_names_nothing_detects_no_lane():
    """An empty file, a top-level list and a file that does not parse are no
    longer read as this: cli.admin refuses them by name before scaffold sees
    them (test_outside_input_encodings)."""
    assert detect_lanes(frozenset(), {"": _package()}) == ()


# --- a toolchain shown by a repo-root file, through `crapkit init` -----------------

_CC_ONLY = "every scope is cc-only (coverage_optional = true) and needs no lane"
_UPGRADE = "docs/upgrading.md#turning-a-cc-only-scope-into-a-measured-one"


def _init_repo(root, files: dict[str, str]):
    """A git repo holding `files`, added to the index, as init reads it."""
    import subprocess

    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True, capture_output=True)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True, capture_output=True)
    return root


def _init(root, capsys) -> tuple[int, str]:
    from crapkit.cli import main

    code = main(["init", "--repo", str(root)])
    return code, capsys.readouterr().out


def test_the_next_step_of_a_cc_only_rust_repo_names_the_commented_lane():
    from crapkit.cli.admin import _next_step

    line = _next_step({"core": ("rust",)}, (), frozenset({"Cargo.toml"}))

    assert line.startswith(_CC_ONLY + "; ")
    assert "rust (cargo llvm-cov)" in line and _UPGRADE in line
    assert "no coverage parser reads" not in line


def test_the_next_step_of_a_go_repo_with_no_go_mod_is_the_first_clause_only():
    from crapkit.cli.admin import _next_step

    line = _next_step({"cmd": ("go",)}, ())

    assert line.startswith(_CC_ONLY + " - next: run `")
    assert "commented" not in line and "no coverage parser reads" not in line


def test_init_on_a_rust_repo_writes_the_commented_lane_and_names_it(tmp_path, capsys):
    root = _init_repo(tmp_path, {"Cargo.toml": "[package]\nname = \"core\"\n",
                                 "core/lib.rs": "pub fn f() {}\n"})

    code, out = _init(root, capsys)
    text = (root / "crapkit.toml").read_text(encoding="utf-8")

    assert code == 0
    assert '# command = "cargo llvm-cov --lcov --output-path .crapkit/cov/rust.lcov"' in text
    assert "coverage_optional = true" in text
    assert _CC_ONLY in out and "rust (cargo llvm-cov)" in out


def test_init_on_a_cmake_repo_writes_the_commented_gcovr_lane_and_names_it(tmp_path, capsys):
    root = _init_repo(tmp_path, {"CMakeLists.txt": "project(core CXX)\n",
                                 "core/shapes.cpp": "int f() { return 1; }\n"})

    code, out = _init(root, capsys)
    text = (root / "crapkit.toml").read_text(encoding="utf-8")

    assert code == 0
    assert ('# command = "cmake -S . -B build/crapkit-cov -DCMAKE_C_FLAGS=--coverage '
            "-DCMAKE_CXX_FLAGS=--coverage && cmake --build build/crapkit-cov && ctest "
            '--test-dir build/crapkit-cov && gcovr --root . --cobertura .crapkit/cov/cpp.xml"'
            ) in text
    assert '# artifact = ".crapkit/cov/cpp.xml"' in text and '# parser = "cobertura"' in text
    assert "coverage_optional = true" in text
    assert _CC_ONLY in out and "cpp (gcovr)" in out


def test_the_next_step_of_a_cc_only_cmake_repo_names_the_commented_gcovr_lane():
    from crapkit.cli.admin import _next_step

    line = _next_step({"core": ("cpp",)}, (), frozenset({"CMakeLists.txt"}))

    assert line.startswith(_CC_ONLY + "; ")
    assert "cpp (gcovr)" in line and _UPGRADE in line


def test_init_reads_markers_at_the_repo_root_only(tmp_path, capsys):
    """A nested crate's lane is the owner's to declare with `cwd`."""
    root = _init_repo(tmp_path, {"svc/Cargo.toml": "[package]\nname = \"svc\"\n",
                                 "svc/lib.rs": "pub fn f() {}\n"})

    code, out = _init(root, capsys)

    assert code == 0
    assert "cargo llvm-cov" not in (root / "crapkit.toml").read_text(encoding="utf-8")
    assert "commented lane" not in out


def test_init_on_an_initialized_rust_repo_leaves_crapkit_toml_byte_identical(tmp_path, capsys):
    from crapkit.errors import ConfigError

    root = _init_repo(tmp_path, {"Cargo.toml": "[package]\nname = \"core\"\n",
                                 "core/lib.rs": "pub fn f() {}\n"})
    _init(root, capsys)
    before = (root / "crapkit.toml").read_bytes()

    try:
        _init(root, capsys)
    except ConfigError:
        pass

    assert (root / "crapkit.toml").read_bytes() == before


# --- Java: the gradle and maven rows ------------------------------------------------

_JAVA = {"core": ("java",)}
_GRADLE_NOTE = ("# # jacocoTestReport writes this XML only with reports { xml.required = true } "
                "in the build script")
_GRADLE_TAIL = ['# artifact = "build/reports/jacoco/test/jacocoTestReport.xml"',
                '# parser = "jacoco"', '# path_prefix = "src/main/java"', '# scopes = ["core"]', ""]
_MAVEN_STANZA = ["# [[lane]]", '# name = "java-maven"',
                 '# command = "mvn org.jacoco:jacoco-maven-plugin:0.8.12:prepare-agent test '
                 'org.jacoco:jacoco-maven-plugin:0.8.12:report"',
                 '# artifact = "target/site/jacoco/jacoco.xml"', '# parser = "jacoco"',
                 '# path_prefix = "src/main/java"', '# scopes = ["core"]', ""]


def _gradle_stanza(command: str) -> list[str]:
    return [_GRADLE_NOTE, "# [[lane]]", '# name = "java-gradle"', f'# command = "{command}"',
            *_GRADLE_TAIL]


def _stanzas(text: str) -> list[str]:
    """The lines under the toolchain heading, through the blank after the last stanza."""
    lines = text.split("\n")
    at = next(i for i, line in enumerate(lines) if line.startswith("# Lanes for the toolchains"))
    return lines[at + 1:]


@pytest.mark.parametrize("markers, cmd, command", [
    ({"build.gradle.kts"}, False, "gradle test jacocoTestReport"),
    ({"build.gradle", "gradlew"}, False, "./gradlew test jacocoTestReport"),
    ({"build.gradle.kts", "gradlew"}, True, "gradlew test jacocoTestReport"),
], ids=["no-wrapper", "wrapper-sh", "wrapper-cmd"])
def test_a_gradle_repo_gets_the_commented_gradle_stanza_for_its_shell(monkeypatch, markers, cmd,
                                                                     command):
    from crapkit import config

    monkeypatch.setattr(config, "SHELL_IS_CMD", cmd)

    text = starter_toml(_JAVA, markers=frozenset(markers))

    assert _stanzas(text)[:len(_GRADLE_TAIL) + 4] == _gradle_stanza(command)
    assert "coverage_optional = true" in text


def test_a_maven_repo_gets_the_commented_maven_stanza():
    text = starter_toml(_JAVA, markers=frozenset({"pom.xml"}))

    assert _stanzas(text)[:len(_MAVEN_STANZA)] == _MAVEN_STANZA
    assert "coverage_optional = true" in text


def test_both_java_markers_give_both_stanzas_in_table_order(monkeypatch):
    from crapkit import config

    monkeypatch.setattr(config, "SHELL_IS_CMD", False)

    text = starter_toml(_JAVA, markers=frozenset({"pom.xml", "build.gradle"}))

    gradle = _gradle_stanza("gradle test jacocoTestReport")
    assert _stanzas(text)[:len(gradle) + len(_MAVEN_STANZA)] == gradle + _MAVEN_STANZA


def test_the_uncommented_gradle_stanza_loads_with_its_path_prefix(monkeypatch):
    from crapkit import config
    from crapkit.config import load_config_text

    monkeypatch.setattr(config, "SHELL_IS_CMD", False)
    text = starter_toml(_JAVA, markers=frozenset({"build.gradle"}))
    lines = text.split("\n")
    at = lines.index("# [[lane]]")
    end = lines.index("", at)
    body = [line[2:] for line in lines[at:end]]
    kept = [line for line in lines[:at] + body + lines[end:] if line != "coverage_optional = true"]

    cfg = load_config_text("\n".join(kept))

    assert [(lane.name, lane.parser, lane.path_prefix, lane.scopes) for lane in cfg.lanes] == [
        ("java-gradle", "jacoco", "src/main/java", ("core",))]


def test_init_on_a_gradle_repo_writes_the_commented_gradle_lane_and_names_it(tmp_path, capsys):
    root = _init_repo(tmp_path, {"build.gradle.kts": "plugins { java }\n",
                                 "src/main/java/core/Shapes.java": "class Shapes {}\n"})

    code, out = _init(root, capsys)
    text = (root / "crapkit.toml").read_text(encoding="utf-8")

    assert code == 0
    assert '# command = "gradle test jacocoTestReport"' in text
    assert '# parser = "jacoco"' in text and '# path_prefix = "src/main/java"' in text
    assert _GRADLE_NOTE in text and "coverage_optional = true" in text
    assert _CC_ONLY in out and "java-gradle (gradle)" in out


# --- Go: the go test row ----------------------------------------------------------

_GO = {"cmd": ("go",)}
_GO_STANZA = ["# [[lane]]", '# name = "go"',
              '# command = "go test -coverprofile=.crapkit/cov/go.out ./..."',
              '# artifact = ".crapkit/cov/go.out"', '# parser = "coverprofile"',
              '# scopes = ["cmd"]', ""]


def test_a_root_go_mod_gives_the_commented_go_stanza_and_keeps_coverage_optional():
    text = starter_toml(_GO, markers=frozenset({"go.mod"}))

    assert _stanzas(text)[:len(_GO_STANZA)] == _GO_STANZA
    assert "coverage_optional = true" in text


def test_the_uncommented_go_stanza_loads_as_a_coverprofile_lane():
    from crapkit.config import load_config_text

    text = starter_toml(_GO, markers=frozenset({"go.mod"}))
    lines = text.split("\n")
    at = lines.index("# [[lane]]")
    end = lines.index("", at)
    body = [line[2:] for line in lines[at:end]]
    kept = [line for line in lines[:at] + body + lines[end:] if line != "coverage_optional = true"]

    cfg = load_config_text("\n".join(kept))

    assert [(lane.name, lane.parser, lane.artifact, lane.scopes) for lane in cfg.lanes] == [
        ("go", "coverprofile", ".crapkit/cov/go.out", ("cmd",))]


def test_init_on_a_go_repo_writes_the_commented_go_lane_and_names_it(tmp_path, capsys):
    root = _init_repo(tmp_path, {"go.mod": "module example.com/app\n",
                                 "cmd/main.go": "package main\n\nfunc main() {}\n"})

    code, out = _init(root, capsys)
    text = (root / "crapkit.toml").read_text(encoding="utf-8")

    assert code == 0
    assert '# command = "go test -coverprofile=.crapkit/cov/go.out ./..."' in text
    assert '# parser = "coverprofile"' in text and "coverage_optional = true" in text
    assert _CC_ONLY in out and "go (go test)" in out
