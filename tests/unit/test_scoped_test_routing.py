"""Routing a file to its scope's isolated test command.

`{files}` used to be mandatory, which left the ordinary Python layout with no
working route at all: a top-level tests/ directory belongs to no scope, so a
test file is ambiguous once two scopes declare templates, and a source file gets
substituted into pytest's collection list, where it collects nothing (exit 5).
"""
import pytest

from crapkit.errors import ConfigError
from crapkit.universe import route_to_templates


def test_the_multi_scope_routing_error_names_a_recipe_that_works():
    with pytest.raises(ConfigError) as err:
        route_to_templates(["tests/test_curve.py"],
                           {"calc": ("calc",), "util": ("util",)},
                           {"calc": "a {files}", "util": "b {files}"}, "scoped_tests")

    message = str(err.value)
    assert "calc" in message and "util" in message
    assert "{files}" in message, "the escape is a template with no {files} placeholder"
    assert "paths" in message, "the other route is test files under a scope path"


def test_a_test_file_with_no_template_anywhere_says_that_no_scope_declares_one():
    with pytest.raises(ConfigError) as err:
        route_to_templates(["tests/test_curve.py"], {"calc": ("calc",)}, {}, "scoped_tests")

    assert str(err.value) == ("tests/test_curve.py is a test file outside every scope, and no "
                              "scope declares a [crapkit.scoped_tests] template")
