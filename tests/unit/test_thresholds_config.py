"""Per-scope and repo-wide complexity, coverage and CRAP limits and goals."""
from __future__ import annotations

import pytest

from cli_inproc_repo import commit_all, git, repo, template_repo  # noqa: F401
from crapkit.cli import main
from crapkit.config import Config, load_config_text
from crapkit.config_contract import schema
from crapkit.doctor import unknown_key_findings
from crapkit.errors import ConfigError


BASE_SCOPE = """
[[scope]]
name = "src"
paths = ["src"]
languages = ["python"]
"""

MIXED_SCOPES = """
[[scope]]
name = "src"
paths = ["src"]
languages = ["python"]

[[scope]]
name = "tools"
paths = ["tools"]
languages = ["python"]
coverage_optional = true
"""

THRESHOLD_KEYS = ("ccn_max", "coverage_min", "crap_goal", "ccn_goal", "coverage_goal")


def test_absent_threshold_keys_default_to_off_and_leave_existing_configs_unchanged():
    bare = Config()
    for key in THRESHOLD_KEYS:
        assert getattr(bare, key) is None
    assert bare.ccn_max_of("src") is None
    assert bare.coverage_min_of("src") is None
    assert bare.crap_goal_of("src") is None
    assert bare.ccn_goal_of("src") is None
    assert bare.coverage_goal_of("src") is None

    cfg = load_config_text("[crapkit]\ntarget = 6\n" + BASE_SCOPE)
    assert cfg.target == 6
    for key in THRESHOLD_KEYS:
        assert getattr(cfg, key) is None
        assert getattr(cfg.scopes[0], key) is None
    assert cfg.ccn_max_of("src") is None
    assert cfg.coverage_min_of("src") is None
    assert cfg.crap_goal_of("src") is None
    assert cfg.ccn_goal_of("src") is None
    assert cfg.coverage_goal_of("src") is None


def test_repo_wide_defaults_and_per_scope_overrides_resolve_through_helpers():
    text = """
[crapkit]
target = 10
ccn_max = 8
coverage_min = 75
crap_goal = 5.5
ccn_goal = 4
coverage_goal = 90.5

[[scope]]
name = "src"
paths = ["src"]
languages = ["python"]

[[scope]]
name = "strict"
paths = ["strict"]
languages = ["python"]
target = 6
ccn_max = 5
coverage_min = 85.5
crap_goal = 3
ccn_goal = 3
coverage_goal = 95

[[scope]]
name = "zero_cov"
paths = ["zero_cov"]
languages = ["python"]
coverage_min = 0
coverage_goal = 0
"""
    cfg = load_config_text(text)

    assert cfg.ccn_max == 8
    assert cfg.coverage_min == 75.0
    assert cfg.crap_goal == 5.5
    assert cfg.ccn_goal == 4
    assert cfg.coverage_goal == 90.5

    # Inherits repo-wide defaults.
    assert cfg.ccn_max_of("src") == 8
    assert cfg.coverage_min_of("src") == 75.0
    assert cfg.crap_goal_of("src") == 5.5
    assert cfg.ccn_goal_of("src") == 4
    assert cfg.coverage_goal_of("src") == 90.5

    # Uses per-scope overrides.
    assert cfg.ccn_max_of("strict") == 5
    assert cfg.coverage_min_of("strict") == 85.5
    assert cfg.crap_goal_of("strict") == 3.0
    assert cfg.ccn_goal_of("strict") == 3
    assert cfg.coverage_goal_of("strict") == 95.0

    # Zero is a real override, not treated as absent.
    assert cfg.coverage_min_of("zero_cov") == 0.0
    assert cfg.coverage_goal_of("zero_cov") == 0.0

    # Undeclared scope falls back to repo-wide defaults.
    assert cfg.ccn_max_of("undeclared") == 8
    assert cfg.coverage_min_of("undeclared") == 75.0
    assert cfg.crap_goal_of("undeclared") == 5.5
    assert cfg.ccn_goal_of("undeclared") == 4
    assert cfg.coverage_goal_of("undeclared") == 90.5


@pytest.mark.parametrize("key,value,expected", [
    ("coverage_min", "0", 0.0),
    ("coverage_min", "100", 100.0),
    ("coverage_min", "0.0", 0.0),
    ("coverage_min", "100.0", 100.0),
    ("coverage_goal", "0", 0.0),
    ("coverage_goal", "100", 100.0),
    ("ccn_max", "1", 1),
    ("ccn_goal", "1", 1),
    ("crap_goal", "1", 1.0),
    ("crap_goal", "1.5", 1.5),
])
def test_boundary_values_load_on_repo_and_scope(key, value, expected):
    repo_cfg = load_config_text(f"[crapkit]\n{key} = {value}\n" + BASE_SCOPE)
    assert getattr(repo_cfg, key) == expected
    assert getattr(repo_cfg, f"{key}_of")("src") == expected

    scope_cfg = load_config_text(BASE_SCOPE + f"{key} = {value}\n")
    assert getattr(scope_cfg.scopes[0], key) == expected
    assert getattr(scope_cfg, f"{key}_of")("src") == expected


@pytest.mark.parametrize("key,bad_value", [
    ("coverage_min", "-1"),
    ("coverage_min", "-0.01"),
    ("coverage_min", "100.1"),
    ("coverage_min", "101"),
    ("coverage_min", "nan"),
    ("coverage_min", "inf"),
    ("coverage_min", "-inf"),
    ("coverage_min", "true"),
    ("coverage_min", "false"),
    ("coverage_goal", "-1"),
    ("coverage_goal", "100.1"),
    ("coverage_goal", "nan"),
    ("coverage_goal", "inf"),
    ("coverage_goal", "true"),
    ("ccn_max", "0"),
    ("ccn_max", "-1"),
    ("ccn_max", "2.5"),
    ("ccn_max", "nan"),
    ("ccn_max", "true"),
    ("ccn_goal", "0"),
    ("ccn_goal", "-2"),
    ("ccn_goal", "1.5"),
    ("ccn_goal", "true"),
    ("crap_goal", "0"),
    ("crap_goal", "0.9"),
    ("crap_goal", "-1"),
    ("crap_goal", "nan"),
    ("crap_goal", "inf"),
    ("crap_goal", "true"),
])
def test_out_of_bounds_and_bad_type_values_are_rejected(key, bad_value):
    with pytest.raises(ConfigError, match=key):
        load_config_text(f"[crapkit]\n{key} = {bad_value}\n" + BASE_SCOPE)
    with pytest.raises(ConfigError, match=key):
        load_config_text(BASE_SCOPE + f"{key} = {bad_value}\n")


@pytest.mark.parametrize("key", ["coverage_min", "coverage_goal"])
def test_coverage_optional_scope_refuses_scope_level_coverage_thresholds(key):
    text = f"""
[[scope]]
name = "tools"
paths = ["tools"]
languages = ["python"]
coverage_optional = true
{key} = 80
"""
    with pytest.raises(ConfigError) as exc_info:
        load_config_text(text)
    msg = str(exc_info.value)
    assert "tools" in msg
    assert key in msg


def test_repo_wide_coverage_thresholds_do_not_fail_mixed_repo_and_skip_cc_only_scope():
    text = """
[crapkit]
target = 6
ccn_max = 6
coverage_min = 80
crap_goal = 4
ccn_goal = 4
coverage_goal = 90
""" + MIXED_SCOPES
    cfg = load_config_text(text)

    assert cfg.coverage_min_of("src") == 80.0
    assert cfg.coverage_goal_of("src") == 90.0
    assert cfg.coverage_min_of("tools") is None
    assert cfg.coverage_goal_of("tools") is None

    # Non-coverage thresholds still apply to coverage_optional scopes.
    assert cfg.ccn_max_of("tools") == 6
    assert cfg.crap_goal_of("tools") == 4.0
    assert cfg.ccn_goal_of("tools") == 4


@pytest.mark.parametrize("toml_text,scope_name,key_a,key_b", [
    # crap_goal > target (repo default target = 6)
    ("[crapkit]\ncrap_goal = 7\n" + BASE_SCOPE, "src", "crap_goal", "target"),
    # crap_goal > scope target via inheritance
    ("[crapkit]\ntarget = 10\ncrap_goal = 8\n" + BASE_SCOPE + "target = 5\n",
     "src", "crap_goal", "target"),
    # scope crap_goal > repo target
    ("[crapkit]\ntarget = 6\n" + BASE_SCOPE + "crap_goal = 6.5\n",
     "src", "crap_goal", "target"),
    # ccn_goal > ccn_max repo-wide
    ("[crapkit]\nccn_max = 5\nccn_goal = 6\n" + BASE_SCOPE, "src", "ccn_goal", "ccn_max"),
    # scope ccn_goal > repo ccn_max
    ("[crapkit]\nccn_max = 5\n" + BASE_SCOPE + "ccn_goal = 6\n", "src", "ccn_goal", "ccn_max"),
    # repo ccn_goal > scope ccn_max
    ("[crapkit]\nccn_goal = 6\n" + BASE_SCOPE + "ccn_max = 5\n", "src", "ccn_goal", "ccn_max"),
    # coverage_goal < coverage_min repo-wide
    ("[crapkit]\ncoverage_min = 80\ncoverage_goal = 70\n" + BASE_SCOPE,
     "src", "coverage_goal", "coverage_min"),
    # scope coverage_goal < repo coverage_min (including 0)
    ("[crapkit]\ncoverage_min = 10\n" + BASE_SCOPE + "coverage_goal = 0\n",
     "src", "coverage_goal", "coverage_min"),
    # repo coverage_goal < scope coverage_min
    ("[crapkit]\ncoverage_goal = 80\n" + BASE_SCOPE + "coverage_min = 90\n",
     "src", "coverage_goal", "coverage_min"),
])
def test_contradictory_limit_and_goal_combinations_are_refused(toml_text, scope_name, key_a, key_b):
    with pytest.raises(ConfigError) as exc_info:
        load_config_text(toml_text)
    msg = str(exc_info.value)
    assert scope_name in msg
    assert key_a in msg
    assert key_b in msg


def test_equal_limit_and_goal_and_unbounded_goals_are_allowed():
    text = """
[crapkit]
target = 6
ccn_max = 6
coverage_min = 80
crap_goal = 6
ccn_goal = 6
coverage_goal = 80
""" + BASE_SCOPE
    cfg = load_config_text(text)
    assert cfg.crap_goal_of("src") == 6.0
    assert cfg.ccn_goal_of("src") == 6
    assert cfg.coverage_goal_of("src") == 80.0

    # Goals with no corresponding limit set are allowed.
    unbounded = load_config_text("[crapkit]\nccn_goal = 10\ncoverage_goal = 50\n" + BASE_SCOPE)
    assert unbounded.ccn_max_of("src") is None
    assert unbounded.ccn_goal_of("src") == 10
    assert unbounded.coverage_min_of("src") is None
    assert unbounded.coverage_goal_of("src") == 50.0


def test_schema_declares_all_five_keys_with_bounds_on_repo_and_scope():
    contract = schema()
    for props in (contract["properties"]["crapkit"]["properties"],
                  contract["properties"]["scope"]["items"]["properties"]):
        assert props["ccn_max"]["type"] == "integer"
        assert props["ccn_max"]["minimum"] == 1
        assert props["coverage_min"]["type"] == "number"
        assert props["coverage_min"]["minimum"] == 0
        assert props["coverage_min"]["maximum"] == 100
        assert props["crap_goal"]["type"] == "number"
        assert props["crap_goal"]["minimum"] == 1
        assert props["ccn_goal"]["type"] == "integer"
        assert props["ccn_goal"]["minimum"] == 1
        assert props["coverage_goal"]["type"] == "number"
        assert props["coverage_goal"]["minimum"] == 0
        assert props["coverage_goal"]["maximum"] == 100


def test_doctor_accepts_all_five_keys_with_zero_unknown_key_warnings(repo, capsys):  # noqa: F811
    raw = {
        "crapkit": {
            "ccn_max": 6,
            "coverage_min": 80,
            "crap_goal": 4,
            "ccn_goal": 4,
            "coverage_goal": 90,
        },
        "scope": [{
            "name": "src",
            "paths": ["src"],
            "languages": ["typescript"],
            "ccn_max": 5,
            "coverage_min": 85,
            "crap_goal": 3.5,
            "ccn_goal": 3,
            "coverage_goal": 95,
        }],
    }
    assert unknown_key_findings(raw) == []

    toml_path = repo / "crapkit.toml"
    original = toml_path.read_text(encoding="utf-8")
    updated = original.replace(
        "target = 6",
        "target = 6\nccn_max = 6\ncoverage_min = 80\ncrap_goal = 4\nccn_goal = 4\ncoverage_goal = 90",
        1,
    ).replace(
        'languages = ["typescript"]',
        'languages = ["typescript"]\nccn_max = 5\ncoverage_min = 85\ncrap_goal = 3.5\nccn_goal = 3\ncoverage_goal = 95',
        1,
    )
    toml_path.write_text(updated, encoding="utf-8")
    commit_all(repo, "add threshold keys")

    main(["doctor", "--repo", str(repo)])
    out = capsys.readouterr().out
    assert "unknown key" not in out
    assert all(f"unknown key crapkit.{k}" not in out for k in THRESHOLD_KEYS)
    assert all(f".{k}" not in out for k in THRESHOLD_KEYS)
