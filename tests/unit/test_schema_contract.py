"""The published JSON Schema and doctor's known-key sets must never drift apart:
an editor autocompleting from the schema and doctor's typo detection are two
views of one vocabulary."""
import json
from pathlib import Path

from crapkit.doctor import _KNOWN

ROOT = Path(__file__).resolve().parent.parent.parent


def _schema() -> dict:
    return json.loads((ROOT / "crapkit.schema.json").read_text(encoding="utf-8"))


def test_schema_top_level_matches_doctor():
    assert set(_schema()["properties"]) == _KNOWN[""]


def test_schema_tables_match_doctor():
    props = _schema()["properties"]
    assert set(props["crapkit"]["properties"]) == _KNOWN["crapkit"]
    assert set(props["scope"]["items"]["properties"]) == _KNOWN["scope"]
    assert set(props["lane"]["items"]["properties"]) == _KNOWN["lane"]
    assert set(props["exclude"]["properties"]) == _KNOWN["exclude"]


def test_schema_marks_required_keys():
    props = _schema()["properties"]
    assert set(props["scope"]["items"]["required"]) == {"name", "paths", "languages"}
    assert set(props["lane"]["items"]["required"]) == {"name", "command", "artifact", "parser", "scopes"}


def test_the_editor_schema_offers_the_lane_role_with_its_one_value():
    role = _schema()["properties"]["lane"]["items"]["properties"]["role"]

    assert role["enum"] == ["held_out"]
    assert "held_out" in role["description"]


def test_the_schema_file_is_the_one_generated_from_the_contract():
    from crapkit.config_contract import schema

    assert _schema() == schema()


_TYPES = {"object": dict, "array": list, "string": str, "integer": int, "number": (int, float),
          "boolean": bool}


def _editor_errors(value, rule: dict, at: str = "") -> list[str]:
    """What a draft-07 editor flags in `value`, for the keywords crapkit.schema.json
    uses. additionalProperties false is the one admission never applies: an
    editor marks an unknown key, doctor only warns about it."""
    if "type" in rule and not isinstance(value, _TYPES[rule["type"]]):
        return [f"{at}: not {rule['type']}"]
    if "enum" in rule and value not in rule["enum"]:
        return [f"{at}: not in enum"]
    if isinstance(value, list):
        return [e for i, item in enumerate(value) for e in _editor_errors(item, rule["items"], f"{at}[{i}]")]
    if not isinstance(value, dict):
        return []
    errors = [f"{at}: missing {key}" for key in rule.get("required", ()) if key not in value]
    for key, item in value.items():
        child = rule.get("properties", {}).get(key, rule.get("additionalProperties", True))
        errors += ([f"{at}.{key}: not allowed"] if child is False
                   else _editor_errors(item, child, f"{at}.{key}") if isinstance(child, dict) else [])
    return errors


_STEP_CONFIG = """
[crapkit.scoped_tests]
pkg = "python -m pytest tests -q"

[crapkit.step_coverage]
pkg = "python -m pytest --cov --cov-report=json:.crapkit/cov/py.json tests -q"

[[scope]]
name = "pkg"
paths = ["pkg"]
languages = ["python"]
"""


def test_a_config_with_step_coverage_passes_editor_validation():
    import tomllib

    assert _editor_errors(tomllib.loads(_STEP_CONFIG), _schema()) == []


def test_the_editor_check_flags_a_misspelt_table_and_a_value_that_is_not_a_string():
    import tomllib

    misspelt = tomllib.loads(_STEP_CONFIG.replace("step_coverage]", "step_coverag]"))
    numeric = tomllib.loads(_STEP_CONFIG.replace('pkg = "python -m pytest --cov', 'pkg = 3 #'))

    assert _editor_errors(misspelt, _schema()) == [".crapkit.step_coverag: not allowed"]
    assert _editor_errors(numeric, _schema()) == [".crapkit.step_coverage.pkg: not string"]


def test_the_schema_hint_for_mutation_command_names_the_exit_that_gets_no_verdict():
    """An editor shows this hint beside the key; it must not say every nonzero
    exit kills when mutate reads exit 5 as a suite that ran no test."""
    from crapkit.mutate_pool import MutantVerdict, verdict_of

    hint = _schema()["properties"]["crapkit"]["properties"]["mutation_command"]["description"]

    assert verdict_of(5) is MutantVerdict.NO_VERDICT
    assert hint == "suite run once per mutant; nonzero exit = killed, exit 5 = no verdict"
