"""Configuration field facts shared by admission, editor hints and doctor.

Only this module's fixed field vocabulary is interpreted. Unknown fields remain
doctor findings so configurations can survive version skew.
"""
from copy import deepcopy
import math

from .errors import ConfigError

_SCHEMA = {'$schema': 'http://json-schema.org/draft-07/schema#',
 '$id': 'https://raw.githubusercontent.com/JeanFrancoisGagne/crapkit/main/crapkit.schema.json',
 'title': 'crapkit.toml',
 'description': 'crapkit configuration: scopes, coverage lanes, exclusions, targets',
 'type': 'object',
 'additionalProperties': False,
 'required': ['scope'],
 'properties': {'crapkit': {'type': 'object',
                            'additionalProperties': False,
                            'properties': {'target': {'type': 'integer',
                                                      'minimum': 1,
                                                      'description': 'repo-wide CRAP ceiling; above it '
                                                                     'a function cannot be saved by '
                                                                     'coverage (default 6)'},
                                           'churn_window_months': {'type': 'integer',
                                                                   'minimum': 1,
                                                                   'description': 'months of git '
                                                                                  'history churn '
                                                                                  'weighting reads, '
                                                                                  'counted back from '
                                                                                  'the commit date '
                                                                                  'of HEAD (default '
                                                                                  '12)'},
                                           'worklist_floor': {'type': 'integer',
                                                              'minimum': 1,
                                                              'description': 'minimum ccn for worklist '
                                                                             'admission (default 5)'},
                                           'worklist_top': {'type': 'integer',
                                                            'minimum': 1,
                                                            'description': 'worklist active-list cap '
                                                                           '(default 50)'},
                                           'ratchet_file': {'type': 'string',
                                                            'description': 'committed marks file '
                                                                           '(default '
                                                                           'crapkit-ratchet.tsv)'},
                                           'alert_command': {'type': 'string',
                                                             'description': 'command that receives '
                                                                            'digest/override alerts on '
                                                                            'stdin'},
                                           'notes': {'type': 'array',
                                                     'items': {'type': 'string'},
                                                     'description': 'repo-wide operational traps, '
                                                                    'quoted verbatim to whoever is '
                                                                    'about to edit this repo'},
                                           'scoped_tests': {'type': 'object',
                                                            'additionalProperties': {'type': 'string'},
                                                            'description': 'scope name -> isolated test '
                                                                           'command template ({files} '
                                                                           'placeholder)'},
                                           'step_coverage': {'type': 'object',
                                                             'additionalProperties': {'type': 'string'},
                                                             'description': 'scope name -> coverage '
                                                                            'command template for '
                                                                            'crapkit step-coverage, '
                                                                            'writing the artifact of '
                                                                            'the first lane claiming '
                                                                            'the scope ({files} '
                                                                            'optional); off unless '
                                                                            'written'},
                                           'mutation_command': {'type': 'string',
                                                                'description': 'suite run once per '
                                                                               'mutant; nonzero exit = '
                                                                               'killed, exit 5 = no '
                                                                               'verdict'},
                                           'mutation_timeout_seconds': {'type': 'integer',
                                                                        'minimum': 1,
                                                                        'description': 'per-mutant '
                                                                                       'timeout; expiry '
                                                                                       'counts as '
                                                                                       'killed (default '
                                                                                       '300)'},
                                           'mutation_workers': {'type': 'integer',
                                                                'minimum': 1,
                                                                'description': 'mutants run in '
                                                                               'parallel, one detached '
                                                                               'git worktree each '
                                                                               '(default 1)'},
                                           'diff_uncovered_max': {'type': 'integer',
                                                                  'minimum': 0,
                                                                  'description': 'verify exits 9 when '
                                                                                 'more changed lines '
                                                                                 'than this never ran '
                                                                                 '(absent = warn only)'},
                                           'debt_max_age_months': {'type': 'integer',
                                                                   'minimum': 0,
                                                                   'description': 'ratchet report '
                                                                                  '--enforce flags '
                                                                                  'marks older than '
                                                                                  'this'},
                                           'repayment_min_per_30d': {'type': 'integer',
                                                                     'minimum': 0,
                                                                     'description': 'ratchet report '
                                                                                    '--enforce flags '
                                                                                    'fewer repayments '
                                                                                    'than this while '
                                                                                    'debt is open'},
                                           'max_parallel_lanes': {'type': 'integer',
                                                                  'minimum': 1,
                                                                  'description': 'lanes running at once '
                                                                                 'during '
                                                                                 'coverage/verify; 1 = '
                                                                                 'strictly serial '
                                                                                 '(default 1)'},
                                           'analysis_workers': {'type': 'integer',
                                                                'minimum': 0,
                                                                'description': 'requested lizard pool '
                                                                               'workers; 0 = automatic sizing from '
                                                                               'runnable chunks, source bytes and '
                                                                               'CPU limits (default 0)'},
                                           'analysis_worker_budget': {'type': 'integer', 'minimum': 0,
                                               'description': 'shared per-user host analysis pool slot '
                                                              'ceiling; 0 = available CPUs (default 0)'},
                                           'log_max_bytes': {'type': 'integer', 'minimum': 0,
                                               'description': 'bytes per active and backup lane log; '
                                                              '0 = unlimited (default 16777216)'},
                                           'tighten_max_jump': {'type': 'number',
                                                                'minimum': 1,
                                                                'description': 'verify holds a mark '
                                                                               'whose CRAP moved by '
                                                                               'more than this factor '
                                                                               'between two runs of the '
                                                                               'same commit (default '
                                                                               '2.0)'},
                                           'ccn_max': {'type': 'integer',
                                                       'minimum': 1,
                                                       'description': 'repo-wide maximum cyclomatic '
                                                                      'complexity per function; '
                                                                      'fails the gate like target '
                                                                      '(absent = off)'},
                                           'coverage_min': {'type': 'number',
                                                            'minimum': 0,
                                                            'maximum': 100,
                                                            'description': 'repo-wide minimum line/branch '
                                                                           'coverage percentage per '
                                                                           'function (0 to 100); fails '
                                                                           'the gate like target '
                                                                           '(absent = off)'},
                                           'crap_goal': {'type': 'number',
                                                         'minimum': 1,
                                                         'description': 'repo-wide steering CRAP goal '
                                                                        'per function; never fails a '
                                                                        'gate (absent = off)'},
                                           'ccn_goal': {'type': 'integer',
                                                        'minimum': 1,
                                                        'description': 'repo-wide steering cyclomatic '
                                                                       'complexity goal per function; '
                                                                       'never fails a gate (absent = '
                                                                       'off)'},
                                           'coverage_goal': {'type': 'number',
                                                             'minimum': 0,
                                                             'maximum': 100,
                                                             'description': 'repo-wide steering coverage '
                                                                            'percentage goal per scope '
                                                                            '(0 to 100); never fails a '
                                                                            'gate (absent = off)'},
                                           'session_notice': {'type': 'boolean',
                                                              'description': 'emit the short session notice '
                                                                             'at SessionStart and in MCP '
                                                                             'server instructions (default '
                                                                             'true; set false to turn off)'},
                                           'stop_check': {'type': 'boolean',
                                                          'description': 'run the gate over the dirty tree '
                                                                         'at Claude Code Stop and block at '
                                                                         'most once per session on a refusal '
                                                                         '(default true; set false to turn '
                                                                         'off)'}}},
                'scope': {'type': 'array',
                          'minItems': 1,
                          'items': {'type': 'object',
                                    'additionalProperties': False,
                                    'required': ['name', 'paths', 'languages'],
                                    'properties': {'name': {'type': 'string'},
                                                   'paths': {'type': 'array',
                                                             'items': {'type': 'string'},
                                                             'minItems': 1},
                                                   'languages': {'type': 'array',
                                                                 'items': {'enum': ['typescript',
                                                                                    'tsx',
                                                                                    'javascript',
                                                                                    'python',
                                                                                    'swift',
                                                                                    'go',
                                                                                    'rust',
                                                                                    'shell',
                                                                                    'cpp',
                                                                                    'objectivec',
                                                                                    'vue',
                                                                                    'java',
                                                                                    'zig',
                                                                                    'powershell',
                                                                                    'csharp',
                                                                                    'php',
                                                                                    'kotlin',
                                                                                    'ruby',
                                                                                    'lua',
                                                                                    'scala']},
                                                                 'minItems': 1},
                                                   'target': {'type': 'integer',
                                                              'minimum': 1,
                                                              'description': 'per-scope ceiling '
                                                                             'overriding the repo '
                                                                             'target'},
                                                   'coverage_optional': {'type': 'boolean',
                                                                         'description': 'code no test '
                                                                                        'can reach: '
                                                                                        'scored cc-only '
                                                                                        '(crap = ccn), '
                                                                                        'needs no lane'},
                                                   'notes': {'type': 'array',
                                                             'items': {'type': 'string'},
                                                             'description': 'operational traps specific '
                                                                            'to this scope, quoted '
                                                                            'verbatim to whoever edits '
                                                                            'its files'},
                                                   'ccn_max': {'type': 'integer',
                                                               'minimum': 1,
                                                               'description': 'per-scope maximum '
                                                                              'cyclomatic complexity '
                                                                              'overriding the repo '
                                                                              'ccn_max'},
                                                   'coverage_min': {'type': 'number',
                                                                    'minimum': 0,
                                                                    'maximum': 100,
                                                                    'description': 'per-scope minimum '
                                                                                   'coverage percentage '
                                                                                   'overriding the repo '
                                                                                   'coverage_min (0 to '
                                                                                   '100)'},
                                                   'crap_goal': {'type': 'number',
                                                                 'minimum': 1,
                                                                 'description': 'per-scope steering '
                                                                                'CRAP goal overriding '
                                                                                'the repo crap_goal'},
                                                   'ccn_goal': {'type': 'integer',
                                                                'minimum': 1,
                                                                'description': 'per-scope steering '
                                                                               'cyclomatic complexity '
                                                                               'goal overriding the '
                                                                               'repo ccn_goal'},
                                                   'coverage_goal': {'type': 'number',
                                                                     'minimum': 0,
                                                                     'maximum': 100,
                                                                     'description': 'per-scope steering '
                                                                                    'coverage percentage '
                                                                                    'goal overriding the '
                                                                                    'repo coverage_goal '
                                                                                    '(0 to 100)'}}}},
                'lane': {'type': 'array',
                         'items': {'type': 'object',
                                   'additionalProperties': False,
                                   'required': ['name', 'command', 'artifact', 'parser', 'scopes'],
                                   'properties': {'name': {'type': 'string'},
                                                  'command': {'type': 'string'},
                                                  'artifact': {'type': 'string',
                                                               'description': 'repo-relative coverage '
                                                                              'artifact the command '
                                                                              'writes'},
                                                  'parser': {'enum': ['istanbul', 'coveragepy',
                                                                      'lcov', 'cobertura',
                                                                      'jacoco', 'coverprofile']},
                                                  'scopes': {'type': 'array',
                                                             'items': {'type': 'string'}},
                                                  'cwd': {'type': 'string'},
                                                  'path_prefix': {'type': 'string',
                                                                  'description': 'prefix joined onto '
                                                                                 'the relative keys of '
                                                                                 'coverage.py and lcov '
                                                                                 'artifacts and the '
                                                                                 'relative sources of '
                                                                                 'Cobertura reports, '
                                                                                 'and the source root '
                                                                                 'JaCoCo package paths '
                                                                                 'sit under; a Go '
                                                                                 'coverprofile does not '
                                                                                 'read it (go.mod '
                                                                                 'places its keys)'},
                                                  'env': {'type': 'object',
                                                          'additionalProperties': {'type': 'string'}},
                                                  'inputs': {'type': 'array',
                                                             'items': {'type': 'string'},
                                                             'description': 'literal root-relative '
                                                                            'paths the command reads, '
                                                                            'no globs; '
                                                                            '--reuse-unchanged reuses '
                                                                            'the lane while none of '
                                                                            'them changed'},
                                                  'full_suite': {'type': 'boolean',
                                                                 'description': 'false permits '
                                                                                'positional narrowing '
                                                                                'in a command step '
                                                                                'that names pytest'},
                                                  'container_ok': {'type': 'boolean',
                                                                   'description': 'true lets a lane '
                                                                                  'whose command '
                                                                                  'names pytest run '
                                                                                  'inside a '
                                                                                  'container'},
                                                  'results_artifact': {'type': 'string',
                                                                       'description': 'junit XML '
                                                                                      'feeding the '
                                                                                      'no-NEW-failures '
                                                                                      'check'},
                                                  'timeout_seconds': {'type': 'integer',
                                                                      'minimum': 0,
                                                                      'description': 'crapkit kills the '
                                                                                     'command past this '
                                                                                     '(0 = no timeout)'},
                                                  'no_progress_seconds': {'type': 'integer',
                                                                          'minimum': 0,
                                                                          'description': 'crapkit kills '
                                                                                         'the command '
                                                                                         'when its log '
                                                                                         'has not grown '
                                                                                         'for this many '
                                                                                         'seconds (0 = '
                                                                                         'no progress '
                                                                                         'watch)'},
                                                  'retries': {'type': 'integer',
                                                              'minimum': 0,
                                                              'description': 'reruns after a timeout or '
                                                                             'missing artifact'},
                                                  'role': {'enum': ['held_out'],
                                                           'description': 'held_out: a bare coverage '
                                                                          'and verify skip the lane; '
                                                                          'coverage --lane NAME runs it '
                                                                          'into a run agents never '
                                                                          'read'},
                                                  'retest_command': {'type': 'string',
                                                                     'description': 'rerun template for '
                                                                                    'newly failed tests '
                                                                                    'before exit 8: '
                                                                                    '{tests} (ids), '
                                                                                    '{files} (vitest), '
                                                                                    '{names} (pytest -k)'}}}},
                'exclude': {'type': 'object',
                            'additionalProperties': False,
                            'properties': {'globs': {'type': 'array', 'items': {'type': 'string'}},
                                           'max_file_bytes': {'type': 'integer',
                                                              'minimum': 0,
                                                              'description': 'files larger than this '
                                                                             'many bytes leave the '
                                                                             'corpus, minified blobs '
                                                                             'included (absent = no '
                                                                             'limit)'}}}}}


# Keys crapkit once read and now ignores. A config that sets one still loads;
# doctor warns with the replacement instead of calling the key a typo, and
# neither the editor schema nor an unknown-key message offers it.
_DEPRECATED = {
    "crapkit.test_retention_days": "only crapkit's own development runner writes test "
                                   "evidence, and it takes --retention-days",
    "crapkit.test_retention_count": "only crapkit's own development runner writes test "
                                    "evidence, and it takes --retention-count",
}


def deprecation(path: str) -> str | None:
    """What replaced the deprecated key at dotted `path`, or None for any other key."""
    return _DEPRECATED.get(path)


_TYPES = {"object": (dict,), "array": (list,), "string": (str,),
          "integer": (int,), "number": (int, float), "boolean": (bool,)}


def schema() -> dict:
    """The complete editor schema, independent of caller mutations."""
    return deepcopy(_SCHEMA)


def known_keys() -> dict[str, set[str]]:
    """Doctor's table vocabulary from the fields admission reads."""
    properties = _SCHEMA["properties"]
    tables = {name: rule.get("items", rule) for name, rule in properties.items()}
    return {"": set(properties), **{name: set(rule["properties"])
                                  for name, rule in tables.items()}}


def enum_values(table: str, field: str) -> tuple[str, ...]:
    """Supported field values used by configuration consumers."""
    rule = _SCHEMA["properties"][table]["items"]["properties"][field]
    return tuple(rule.get("items", rule)["enum"])


def admit(raw: dict) -> None:
    """Reject malformed known fields before any configuration is constructed."""
    _value(raw, _SCHEMA, "crapkit.toml")


def _value(value, rule: dict, label: str) -> None:
    _scalar(value, rule, label)
    if rule.get("type") == "object":
        _object(value, rule, label)
    if rule.get("type") == "array":
        _array(value, rule, label)


_TYPE_FIX = {"boolean": "; set it to true or false"}


def _scalar(value, rule: dict, label: str) -> None:
    kind = rule.get("type")
    if kind and type(value) not in _TYPES[kind]:
        raise ConfigError(f"{label} must be {kind}, got {value!r}{_TYPE_FIX.get(kind, '')}")
    if "enum" in rule and value not in rule["enum"]:
        raise ConfigError(f"{label}: unsupported value {value!r}; expected {rule['enum']}")
    _finite_number(value, kind, label)
    _minimum(value, rule, label)
    _maximum(value, rule, label)


def _finite_number(value, kind: str | None, label: str) -> None:
    if kind != "number":
        return
    try:
        finite = math.isfinite(value)
    except OverflowError:
        finite = False
    if not finite:
        raise ConfigError(f"{label} must fit a finite number, got {value!r}")


def _minimum(value, rule: dict, label: str) -> None:
    if "minimum" not in rule:
        return
    if value < rule["minimum"]:
        raise ConfigError(f"{label} must be >= {rule['minimum']}, got {value!r}")


def _maximum(value, rule: dict, label: str) -> None:
    if "maximum" not in rule:
        return
    if value > rule["maximum"]:
        raise ConfigError(f"{label} must be <= {rule['maximum']}, got {value!r}")


def _object(value: dict, rule: dict, label: str) -> None:
    missing = set(rule.get("required", ())) - value.keys()
    if missing:
        raise ConfigError(f"{label} is missing a required key: {sorted(missing)}")
    properties = rule.get("properties", {})
    extra = rule.get("additionalProperties")
    for key, item in value.items():
        child = properties.get(key, extra)
        if isinstance(child, dict):
            _value(item, child, f"{label}.{key}")


def _array(value: list, rule: dict, label: str) -> None:
    if len(value) < rule.get("minItems", 0):
        raise ConfigError(f"{label} must contain at least {rule['minItems']} item(s)")
    for index, item in enumerate(value):
        item_label = f"{label}[{index}]"
        if isinstance(item, dict) and "name" in item:
            item_label = f"{label} {item['name']!r}"
        _value(item, rule["items"], item_label)
