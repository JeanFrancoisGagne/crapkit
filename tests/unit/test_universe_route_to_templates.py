"""`universe.route_to_templates`: which scope's template a changed file runs under.

`test-scoped` and `step-coverage` read their templates from different tables, so
the rule takes the table's name and every refusal names the table the user has
to edit. Paths arrive root-relative in git's spelling; the CLI places them.
"""
from __future__ import annotations

import pytest

from crapkit.errors import ConfigError
from crapkit.universe import route_to_templates

NESTED = {"app": ("src",), "core": ("src/core",)}


def test_the_deepest_scope_wins():
    routed = route_to_templates(["src/a.py", "src/core/c.py", "src/core/d.py"], NESTED,
                                {"app": "a {files}", "core": "c {files}"}, "scoped_tests")

    assert routed == {"app": ["src/a.py"], "core": ["src/core/c.py", "src/core/d.py"]}


@pytest.mark.parametrize("path", ["tests/test_x.py", "web/__tests__/a.js", "test/a.spec.ts"])
def test_a_test_file_outside_every_scope_goes_to_the_only_templated_scope(path):
    assert route_to_templates([path], NESTED, {"core": "c {files}"}, "scoped_tests") == \
        {"core": [path]}


def test_two_templated_scopes_refuse_naming_both_and_both_recipes():
    with pytest.raises(ConfigError) as err:
        route_to_templates(["tests/test_x.py"], NESTED,
                           {"app": "a {files}", "core": "c {files}"}, "scoped_tests")

    assert str(err.value) == (
        "tests/test_x.py is a test file outside every scope and 2 scopes declare templates "
        "(app, core). Two routes work: name a SOURCE file from the scope you mean and give "
        "that scope a scoped_tests template with no {files} placeholder, which runs the "
        "scope's whole suite; or move the test file under one scope's paths, where a {files} "
        "template can name it.")


@pytest.mark.parametrize("path", ["x_test.py", "test_x.js", "tools/test_helper.py"])
def test_a_source_file_outside_every_scope_belongs_to_no_declared_scope(path):
    with pytest.raises(ConfigError) as err:
        route_to_templates([path], NESTED, {"core": "c {files}"}, "scoped_tests")

    assert str(err.value) == (f"{path} belongs to no declared scope, and only a file under a "
                              "test, tests or __tests__ directory runs without one")


def test_an_untemplated_owner_names_the_table():
    with pytest.raises(ConfigError) as err:
        route_to_templates(["src/a.py"], NESTED, {"core": "c {files}"}, "scoped_tests")

    assert str(err.value) == "no [crapkit.scoped_tests] template for scope 'app'"


@pytest.mark.parametrize(("paths", "templates", "scoped_tests_text"), [
    (["src/a.py"], {"core": "c {files}"}, "no [crapkit.scoped_tests] template for scope 'app'"),
    (["tests/test_x.py"], {}, "tests/test_x.py is a test file outside every scope, and no "
                              "scope declares a [crapkit.scoped_tests] template"),
], ids=["untemplated owner", "no template anywhere"])
def test_each_table_names_itself_in_its_refusal(paths, templates, scoped_tests_text):
    """`scoped_tests` keeps 0.8.1's bytes; `step_coverage` names its own table."""
    for table in ("scoped_tests", "step_coverage"):
        with pytest.raises(ConfigError) as err:
            route_to_templates(paths, NESTED, templates, table)
        assert str(err.value) == scoped_tests_text.replace("scoped_tests", table)


def test_the_ambiguity_recipe_names_the_table_too():
    with pytest.raises(ConfigError) as err:
        route_to_templates(["tests/test_x.py"], NESTED,
                           {"app": "a {files}", "core": "c {files}"}, "step_coverage")

    assert "give that scope a step_coverage template" in str(err.value)
    assert "scoped_tests" not in str(err.value)
