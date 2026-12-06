"""Config seam: crapkit.toml in, validated Config out. Pure: bytes/str in, dataclass out."""
from pathlib import Path

import pytest

from crapkit.errors import ConfigError
from crapkit import config as config_module
from crapkit.config import Config, load_config_text, shell_segments, shell_words
from crapkit.lane_command import refuse_lint


def _linted(text: str) -> Config:
    """Config load, then the lint coverage and verify run before any lane."""
    cfg = load_config_text(text)
    refuse_lint(None, cfg.lanes)
    return cfg


MINIMAL = """
[crapkit]
target = 6

[[scope]]
name = "src"
paths = ["src"]
languages = ["typescript"]

[[scope]]
name = "py"
paths = ["scripts"]
languages = ["python"]

[exclude]
globs = ["**/node_modules/**", "**/dist/**", "deployed/**", "**/*.test.ts"]
"""


def test_minimal_config_parses_scopes_target_and_exclusions():
    cfg = load_config_text(MINIMAL)
    assert isinstance(cfg, Config)
    assert cfg.target == 6
    assert [s.name for s in cfg.scopes] == ["src", "py"]
    assert cfg.scopes[0].languages == ("typescript",)
    assert cfg.scopes[1].paths == ("scripts",)
    assert "**/node_modules/**" in cfg.exclude_globs


def test_target_defaults_to_6_when_absent():
    cfg = load_config_text('[[scope]]\nname = "a"\npaths = ["a"]\nlanguages = ["python"]\n')
    assert cfg.target == 6


def test_config_with_no_scope_is_rejected_loudly():
    with pytest.raises(ConfigError, match="scope"):
        load_config_text("[crapkit]\ntarget = 6\n")


def test_unknown_language_is_rejected_loudly():
    with pytest.raises(ConfigError, match="language"):
        load_config_text('[[scope]]\nname = "a"\npaths = ["a"]\nlanguages = ["cobol"]\n')


def test_worklist_knobs_default_and_parse():
    cfg = load_config_text(MINIMAL)
    assert cfg.churn_window_months == 12
    assert cfg.worklist_floor == 5
    assert cfg.worklist_top == 50
    cfg2 = load_config_text(MINIMAL.replace("target = 6", "target = 6\nchurn_window_months = 3\nworklist_floor = 2\nworklist_top = 10"))
    assert (cfg2.churn_window_months, cfg2.worklist_floor, cfg2.worklist_top) == (3, 2, 10)


LANE = MINIMAL + """
[[lane]]
name = "unit"
command = "node scripts/run-vitest.mjs run --config test/vitest/vitest.unit.config.ts --coverage --coverage.reporter=json"
artifact = "coverage/coverage-final.json"
parser = "istanbul"
scopes = ["src"]
"""


def test_lane_parses_with_all_fields():
    cfg = load_config_text(LANE)
    (lane,) = cfg.lanes
    assert lane.name == "unit"
    assert lane.parser == "istanbul"
    assert lane.scopes == ("src",)
    assert lane.artifact == "coverage/coverage-final.json"


def test_lane_with_unknown_parser_rejected():
    with pytest.raises(ConfigError, match="parser"):
        load_config_text(LANE.replace('parser = "istanbul"', 'parser = "gcov"'))


def test_lane_scope_must_reference_a_declared_scope():
    with pytest.raises(ConfigError, match="scope"):
        load_config_text(LANE.replace('scopes = ["src"]', 'scopes = ["nope"]'))


def test_istanbul_lane_command_with_coverage_and_file_filter_is_rejected():
    bad = LANE.replace(
        'run --config test/vitest/vitest.unit.config.ts --coverage --coverage.reporter=json',
        'run --config test/vitest/vitest.unit.config.ts --coverage src/thing.test.ts')
    with pytest.raises(ConfigError, match="file filter"):
        _linted(bad)


def test_a_wrapped_command_names_no_runner_and_loads():
    """Without a root the lint reads the command alone, so a vitest run behind
    a package.json script is not one it can see; config load lints nothing."""
    wrapped = LANE.replace(
        'node scripts/run-vitest.mjs run --config test/vitest/vitest.unit.config.ts --coverage --coverage.reporter=json',
        'npm run test -- --coverage src/foo.test.ts')
    assert _linted(wrapped).lanes[0].name == "unit"


def test_a_vitest_step_is_refused_whatever_the_lane_s_parser():
    under_coveragepy = LANE.replace('parser = "istanbul"', 'parser = "coveragepy"').replace(
        'run --config test/vitest/vitest.unit.config.ts --coverage --coverage.reporter=json',
        'run --coverage src/thing.test.ts')
    with pytest.raises(ConfigError, match="file filter 'src/thing.test.ts'"):
        _linted(under_coveragepy)


def test_lane_cwd_and_path_prefix_default_empty_and_parse():
    cfg = load_config_text(LANE)
    assert cfg.lanes[0].cwd == "" and cfg.lanes[0].path_prefix == ""
    with_extras = LANE.replace('scopes = ["src"]', 'scopes = ["src"]\ncwd = "scripts"\npath_prefix = "scripts"')
    lane = load_config_text(with_extras).lanes[0]
    assert lane.cwd == "scripts" and lane.path_prefix == "scripts"


def test_lane_env_parses_and_defaults_empty():
    assert load_config_text(LANE).lanes[0].env == ()
    with_env = LANE + '\n[lane.env]\nVITEST_NO_OUTPUT_TIMEOUT_MS = "900000"\n'
    lane = load_config_text(with_env).lanes[0]
    assert dict(lane.env)["VITEST_NO_OUTPUT_TIMEOUT_MS"] == "900000"


PYLANE = MINIMAL + """
[[lane]]
name = "py"
command = "python -m pytest"
artifact = "coverage-py.json"
parser = "coveragepy"
scopes = ["py"]
"""


def test_coveragepy_full_suite_lane_rejects_path_arguments():
    narrowed = PYLANE.replace('command = "python -m pytest"', 'command = "python -m pytest tests/unit"')
    with pytest.raises(ConfigError, match="full-suite"):
        _linted(narrowed)


def test_coveragepy_lane_with_full_suite_false_allows_scoped_runs():
    scoped = PYLANE.replace('command = "python -m pytest"',
                            'command = "python -m pytest pylib"\nfull_suite = false')
    assert load_config_text(scoped).lanes[0].full_suite is False


def test_two_lanes_sharing_an_artifact_path_are_rejected():
    second_lane = LANE.replace(MINIMAL, "").replace('name = "unit"', 'name = "unit2"')
    with pytest.raises(ConfigError, match="artifact"):
        load_config_text(LANE + second_lane)


def test_coverage_exclude_flags_are_not_file_filters():
    cfg = load_config_text(
        '[[scope]]\nname = "src"\npaths = ["src"]\nlanguages = ["typescript"]\n'
        '[[lane]]\nname = "unit"\n'
        'command = "vitest run --coverage --coverage.exclude=**/*.test.ts --outputFile.junit=x.xml"\n'
        'artifact = "cov.json"\nparser = "istanbul"\nscopes = ["src"]\n')
    assert cfg.lanes[0].name == "unit", "an exclude FLAG never narrows the include set"


def test_positional_file_filter_still_rejected_beside_coverage():
    import pytest as _pytest
    with _pytest.raises(ConfigError, match="narrows"):
        _linted(
            '[[scope]]\nname = "src"\npaths = ["src"]\nlanguages = ["typescript"]\n'
            '[[lane]]\nname = "unit"\ncommand = "vitest run src/foo.ts --coverage"\n'
            'artifact = "cov.json"\nparser = "istanbul"\nscopes = ["src"]\n')


def test_a_quoted_file_filter_beside_coverage_is_still_a_filter(monkeypatch):
    """A whitespace split leaves the closing quote on the token, the suffix
    check misses, and a quoted positional filter sails past the guard."""
    import pytest as _pytest
    monkeypatch.setattr(config_module, "SHELL_IS_CMD", False)  # sh reads '...'
    with _pytest.raises(ConfigError, match="narrows"):
        _linted(
            '[[scope]]\nname = "src"\npaths = ["src"]\nlanguages = ["typescript"]\n'
            "[[lane]]\nname = \"unit\"\ncommand = \"vitest run --coverage 'src/foo.test.ts'\"\n"
            'artifact = "cov.json"\nparser = "istanbul"\nscopes = ["src"]\n')


def test_a_quoted_exclude_glob_value_is_not_a_file_filter(monkeypatch):
    monkeypatch.setattr(config_module, "SHELL_IS_CMD", False)  # sh reads '...'
    cfg = load_config_text(
        '[[scope]]\nname = "src"\npaths = ["src"]\nlanguages = ["typescript"]\n'
        "[[lane]]\nname = \"unit\"\ncommand = \"vitest run --coverage --exclude 'src/**/*.test.ts'\"\n"
        'artifact = "cov.json"\nparser = "istanbul"\nscopes = ["src"]\n')
    assert cfg.lanes[0].name == "unit", "a value flag's quoted glob never narrows"


def test_quoted_values_of_the_vitest_flags_that_take_a_path_or_glob_are_not_filters():
    """`--coverage.exclude "**/*.d.ts"` and `--setupFiles "test/setup.ts"` are
    values; closing the quoted-positional hole must not refuse them."""
    cfg = load_config_text(
        '[[scope]]\nname = "src"\npaths = ["src"]\nlanguages = ["typescript"]\n'
        '[[lane]]\nname = "unit"\n'
        "command = 'vitest run --coverage --coverage.exclude \"**/*.d.ts\" --setupFiles \"test/setup.ts\"'\n"
        'artifact = "cov.json"\nparser = "istanbul"\nscopes = ["src"]\n')
    assert cfg.lanes[0].name == "unit"


def test_under_cmd_a_double_quoted_file_filter_is_still_a_filter(monkeypatch):
    import pytest as _pytest
    monkeypatch.setattr(config_module, "SHELL_IS_CMD", True)
    with _pytest.raises(ConfigError, match="narrows"):
        _linted(
            '[[scope]]\nname = "src"\npaths = ["src"]\nlanguages = ["typescript"]\n'
            "[[lane]]\nname = \"unit\"\ncommand = 'vitest run --coverage \"src/foo.test.ts\"'\n"
            'artifact = "cov.json"\nparser = "istanbul"\nscopes = ["src"]\n')


def _istanbul_lane(command: str):
    """A TOML literal string, so a command's double quotes reach the guard."""
    return _linted(
        '[[scope]]\nname = "src"\npaths = ["src"]\nlanguages = ["typescript"]\n'
        f"[[lane]]\nname = \"unit\"\ncommand = '{command}'\n"
        'artifact = "cov.json"\nparser = "istanbul"\nscopes = ["src"]\n').lanes[0]


def test_a_script_path_in_a_step_chained_after_the_run_is_not_a_file_filter():
    """`&&` starts a new process: vitest never sees `scripts/post.mjs`, so
    calling it a filter that narrows the coverage include set refused a lane
    that runs correctly, and full_suite = false does not clear this guard."""
    assert _istanbul_lane("vitest run --coverage && node scripts/post.mjs src/a.ts").name
    assert _istanbul_lane("vitest run --coverage | tee run.log").name


def test_a_run_chained_after_another_command_is_still_checked_for_a_filter():
    """The runner in the second segment is still the runner: stopping at the
    first operator would let a real filter through."""
    import pytest as _pytest
    with _pytest.raises(ConfigError, match="narrows"):
        _istanbul_lane("npm run build && vitest run --coverage src/a.ts")
    with _pytest.raises(ConfigError, match="narrows"):
        _istanbul_lane("vitest run --coverage && vitest run --coverage src/b.ts")


@pytest.mark.parametrize("shell_is_cmd", [True, False])
def test_a_quoted_operator_beside_coverage_starts_no_new_command(monkeypatch, shell_is_cmd):
    """`"&&"` is an argument vitest is handed, not a separator, so the filter
    behind it is still in the run's own argv."""
    monkeypatch.setattr(config_module, "SHELL_IS_CMD", shell_is_cmd)
    with pytest.raises(ConfigError, match="narrows"):
        _istanbul_lane('npx vitest run --coverage "&&" src/a.ts')


@pytest.mark.parametrize("option, value", [
    ("--workspace", "vitest.workspace.ts"),
    ("--diff", "vitest.diff.ts"),
    ("--snapshotEnvironment", "./env.ts"),
    ("--coverage.extension", ".ts"),
    ("--typecheck.tsconfig", "tsconfig.ts"),
])
def test_the_vitest_options_that_take_a_path_are_all_licensed(option, value):
    """Each of these reads the next token, so the path behind it is the option's
    value. Missing from the closed list, each was refused as a file filter that
    narrows the coverage include set, and the lane runs fine."""
    assert _istanbul_lane(f"npx vitest run --coverage {option} {value}").name == "unit"


@pytest.mark.parametrize("shell_is_cmd", [True, False])
def test_a_redirection_target_beside_coverage_is_not_a_file_filter(monkeypatch, shell_is_cmd):
    """vitest never sees `run.ts`: the shell opened it and kept it."""
    monkeypatch.setattr(config_module, "SHELL_IS_CMD", shell_is_cmd)
    assert _istanbul_lane("npx vitest run --coverage > run.ts").name == "unit"
    with pytest.raises(ConfigError, match="narrows"):
        _istanbul_lane("npx vitest run --coverage 2>run.log src/a.ts")


def test_the_lanes_page_names_every_vitest_option_the_guard_licenses():
    """The guard works from a closed list, so the page has to print the list. It
    read as a rule about values while the frozenset grew from 11 names to 20
    behind it, and a reader whose flag was missing had nothing to grep for."""
    from crapkit.lane_command import _VITEST_VALUE_FLAGS

    page = (Path(__file__).resolve().parents[2] / "docs" / "lanes.md").read_text(encoding="utf-8")
    assert [flag for flag in sorted(_VITEST_VALUE_FLAGS) if f"`{flag}" not in page] == []


def test_under_cmd_a_caret_escaped_file_filter_is_still_a_filter(monkeypatch):
    """`^"src/a.ts^"` reaches vitest as the filter `src/a.ts`: leaving the caret
    in the token hid the suffix and the narrowing lane loaded clean."""
    import pytest as _pytest
    monkeypatch.setattr(config_module, "SHELL_IS_CMD", True)
    with _pytest.raises(ConfigError, match="narrows"):
        _istanbul_lane('npx vitest run --coverage ^"src/a.ts^"')


def test_shell_words_under_cmd_reads_a_caret_as_the_escape_cmd_reads():
    """Outside a quoted run cmd.exe drops `^` and hands the runner the character
    behind it, so `-k ^"not slow^"` is one value. Inside a quoted run cmd.exe
    leaves the caret alone, and the runner gets it."""
    assert shell_words('pytest --cov -k ^"not slow^"', cmd=True) == \
        ["pytest", "--cov", "-k", "not slow"]
    assert shell_words('pytest -k "a^b"', cmd=True) == ["pytest", "-k", "a^b"]
    assert shell_words('pytest -k "a^^b"', cmd=True) == ["pytest", "-k", "a^^b"]


def test_shell_words_keeps_the_empty_argument_a_pair_of_quotes_writes():
    """cmd.exe hands the program the empty argument `""` wrote (verified argv:
    `-k "" tests/unit` -> ["-k", "", "tests/unit"]). Dropping it moved every
    later token one place left, so the flag in front swallowed the wrong word
    and a narrowing lane loaded clean."""
    assert shell_words('pytest -k "" tests/unit', cmd=True) == \
        ["pytest", "-k", "", "tests/unit"]
    assert shell_words('pytest -k "" tests/unit', cmd=False) == \
        ["pytest", "-k", "", "tests/unit"]
    assert shell_words('pytest "" ""', cmd=True) == ["pytest", "", ""]


def test_an_empty_quoted_value_does_not_hand_the_next_path_to_the_flag(monkeypatch):
    """`--testNamePattern ""` takes the empty word, so `src/a.ts` behind it is a
    positional filter and still narrows the coverage include set."""
    import pytest as _pytest
    monkeypatch.setattr(config_module, "SHELL_IS_CMD", True)
    with _pytest.raises(ConfigError, match="narrows"):
        _istanbul_lane('npx vitest run --coverage --testNamePattern "" src/a.ts')


def test_shell_words_under_sh_leaves_a_caret_alone():
    """sh has no caret escape: it is an ordinary character in the word."""
    assert shell_words('pytest -k ^"not slow^"', cmd=False) == ["pytest", "-k", "^not slow^"]


def test_shell_words_reads_double_quotes_under_both_shells():
    command = 'pytest -m "not live and not perf" --cov'
    expected = ["pytest", "-m", "not live and not perf", "--cov"]
    assert shell_words(command, cmd=True) == expected
    assert shell_words(command, cmd=False) == expected


def test_shell_words_under_cmd_keeps_backslashes_and_reads_a_single_quote_as_a_character():
    """cmd.exe: `\\` separates path components and `'` quotes nothing, so a
    single-quoted phrase reaches the runner as one word per space."""
    assert shell_words(r"pytest tests\unit --cov-report=json:.crapkit\cov\py.json", cmd=True) == \
        ["pytest", r"tests\unit", r"--cov-report=json:.crapkit\cov\py.json"]
    assert shell_words("pytest -m 'not live'", cmd=True) == ["pytest", "-m", "'not", "live'"]


def test_shell_words_reads_a_quote_that_opens_mid_token_under_both_shells():
    """Quoting the part that holds the space is how a Windows path gets written.
    cmd.exe closes the word on the quote wherever the quote sits, so
    `--cov-report=json:"a b\\py.json"` is one argument to the runner and one
    token here; splitting it named a positional the operator never wrote."""
    assert shell_words(r'pytest --cov-report=json:"a b\py.json"', cmd=True) == \
        ["pytest", r"--cov-report=json:a b\py.json"]
    assert shell_words('pytest tests/"a b"/test_x.py', cmd=True) == \
        ["pytest", "tests/a b/test_x.py"]
    assert shell_words('pytest tests/"a b"/test_x.py', cmd=False) == \
        ["pytest", "tests/a b/test_x.py"]


def test_shell_words_breaks_words_only_where_each_shell_does():
    """Both shells break words on space and tab only. str.isspace() is true for
    U+00A0 and U+000B as well, so a marker expression pasted out of rendered
    docs split in two and the refusal named a token the operator never typed.
    Verified cmd.exe argv: `-k not\\xa0slow` -> ["-k", "not\\u00a0slow"] and
    `-k a\\x0bb` -> ["-k", "a\\u000bb"]. A line feed ends the command: sh starts
    the next one behind it, and cmd.exe runs no more of the line. A carriage
    return is text to sh (dash argv for `a<CR>b`: ["a\\rb"]), and cmd.exe
    drops it (verified argv: ["ab"])."""
    for cmd in (True, False):
        assert shell_words("pytest -k not\u00a0slow", cmd=cmd) == \
            ["pytest", "-k", "not\u00a0slow"]
        assert shell_words("pytest -k a\u000bb", cmd=cmd) == ["pytest", "-k", "a\u000bb"]
    assert shell_segments("pytest\t-m\tx\ny", cmd=False) == [["pytest", "-m", "x"], ["y"]]
    assert shell_segments("pytest\t-m\tx\ny", cmd=True) == [["pytest", "-m", "x"]]
    assert shell_words("pytest a\rb", cmd=False) == ["pytest", "a\rb"]
    assert shell_words("pytest a\rb", cmd=True) == ["pytest", "ab"]


def test_under_cmd_a_doubled_quote_inside_a_run_writes_one_quote():
    """The C runtime's rule, which python.exe builds its argv with (verified argv
    for `-k "x"" y" b`: ["-k", 'x" y', "b"])."""
    assert shell_words('pytest -k "x"" y" b', cmd=True) == ["pytest", "-k", 'x" y', "b"]
    assert shell_words('pytest -k "a""b" c', cmd=True) == ["pytest", "-k", 'a"b', "c"]


def test_under_cmd_a_handle_digit_is_the_redirections_behind_a_delimiter_an_operator_or_a_quote():
    """cmd.exe reads the digit touching `>` as a handle when one of its
    delimiters, a quote, `&`, `|`, `(` or `)` stands before it, escaped by a
    caret or not; a `<`, `>` or `^` before it leaves the digit text (verified
    argv: `a2>x` -> ["a2"], `"a"2>x` -> ["a"], `a;2>x` -> ["a;"], `a 2 >x` ->
    ["a", "2"], `a 22>x` -> ["a", "22"], `a^|2>x` -> ["a|"], `a^<2>x` ->
    ["a<2"], `a^^2>x` -> ["a^2"], and `rec a &2>x rec b` starts rec with ["b"])."""
    assert shell_words('pytest a2>x "b"2>x c;2>x 2 >x 22>x', cmd=True) == \
        ["pytest", "a2", "b", "c;", "2", "22"]
    assert shell_words("pytest a^&2>x b^|2>x c^(2>x d)2>x e\u00a02>x f^<2>x g^^2>x", cmd=True) == \
        ["pytest", "a&", "b|", "c(", "d)", "e\u00a0", "f<2", "g^2"]
    assert shell_segments("pytest --cov &2>x pytest b|2>x tee", cmd=True) == \
        [["pytest", "--cov"], ["pytest", "b"], ["tee"]]


def test_under_cmd_delimiters_between_two_redirections_are_dropped():
    """cmd.exe drops the delimiters that stand between one redirection and the
    next, and keeps them anywhere else (verified argv: `>o1;2>o2` -> [],
    `>o1 ; 2>o2 ; b` -> [";", "b"], `>o1 ;b` -> [";b"], `a ; >o1` -> ["a", ";"],
    and `-k ^"a >o1 ;, 2>o2 b^"` -> ["-k", "a  b"], which also shows the blanks
    go with them)."""
    assert shell_words("pytest >o1;2>o2 a >x ; 2>y ; b >z ;c d ; >w", cmd=True) == \
        ["pytest", "a", ";", "b", ";c", "d", ";"]
    assert shell_words('pytest -k ^"a >x ;, 2>y b^"', cmd=True) == ["pytest", "-k", "a  b"]
    assert shell_words("pytest >x ^; 2>y >z \"\" 2>&1 ; 1>&2", cmd=True) == ["pytest", ";", ""]


def test_under_cmd_the_program_name_ends_at_any_of_cmd_exes_delimiters():
    """cmd.exe ends the name of the program it starts at `;`, `,`, `=` or a
    non-breaking space as well as at a blank, escaped by a caret or not, and
    hands the program the rest (verified argv: `python;rec.py b`,
    `python^;rec.py b` and `"python";rec.py b` all start python with
    [";rec.py", "b"]). The runner splits on blanks only, so reading the line in
    one pass named `python;rec.py` as the program."""
    for command in ("python;-m pytest", "python^;-m pytest", '"python";-m pytest'):
        assert shell_segments(command, cmd=True) == [["python", ";-m", "pytest"]]
    # cmd.exe drops U+000B and U+000C with the blanks behind the name (verified
    # argv for `python<VT>rec.py b`: ["rec.py", "b"]); a `;` stops that.
    vt, ff = chr(0x0B), chr(0x0C)
    assert shell_segments(f"python{vt}-m pytest & python {ff}{vt};-m", cmd=True) == \
        [["python", "-m", "pytest"], ["python", ";-m"]]
    assert shell_segments("python,-m pytest & \u00a0python\u00a0-m", cmd=True) == \
        [["python", ",-m", "pytest"], ["python", "\u00a0-m"]]


def test_under_cmd_a_non_breaking_space_is_a_delimiter_to_cmd_exe_and_text_to_the_runner():
    """cmd.exe counts U+00A0, U+000B and U+000C among its delimiters, and the
    runner splits on space and tab only (verified argv: `>o1\\xa0b` ->
    ["\\xa0b"], `>\\xa0o1 b` -> ["b"], `a\\xa0b` -> ["a\\xa0b"])."""
    assert shell_words("pytest >o1\u00a0b >\u00a0o2 c a\u00a0b >o3\u000b2>o4 d\u000c2>x",
                       cmd=True) == ["pytest", "\u00a0b", "c", "a\u00a0b", "d\u000c"]


def test_under_cmd_parentheses_open_and_close_a_block_only_where_cmd_exe_reads_one():
    """A `(` where a command starts opens a block, and inside one an unquoted,
    unescaped `)` ends the command. Anywhere else both are text (verified argv:
    `(rec a) & rec b` -> ["a"], ["b"]; `rec (a) b` -> ["(a)", "b"]; `rec a) b`
    -> ["a)", "b"]; `(rec "a)" b)` and `(rec a^) b)` -> ["a)", "b"])."""
    assert shell_segments("((pytest a) && pytest b) & pytest (c) d) e", cmd=True) == \
        [["pytest", "a"], ["pytest", "b"], ["pytest", "(c)", "d)", "e"]]
    assert shell_segments('( pytest "a)" b^) c )', cmd=True) == [["pytest", "a)", "b)", "c"]]


def test_under_cmd_a_redirection_target_ends_at_the_parenthesis_that_closes_a_block():
    """Inside a block `)` ends a redirection target, and outside one it is part
    of the target (verified argv: `(rec >x) & rec a) b` -> [], ["a)", "b"], and
    `rec >x)y b` -> ["b"]). Letting the target swallow the block's `)` left the
    block open, and the next `)` ended a command cmd.exe runs on."""
    assert shell_segments("(pytest >x) & pytest a) b >x)y c", cmd=True) == \
        [["pytest"], ["pytest", "a)", "b", "c"]]


def test_under_cmd_a_block_left_open_runs_nothing_on_the_line():
    """cmd.exe reads the whole line first, and a block still open where it ends
    runs nothing, the commands in front of it included (verified: no program
    starts for `rec b & (rec a`, `(rec "a)"` or `(rec a<LF>rec b)`)."""
    for command in ("pytest b & (pytest a", '(pytest "a)"', "(pytest a^)", "(pytest a\npytest b)"):
        assert shell_segments(command, cmd=True) == []


def test_under_cmd_a_redirection_target_ends_where_cmd_exe_ends_it():
    """The target takes quoted runs and ends at a blank, an operator, `;`, `,` or
    `=` (verified argv: `>x;y b` -> [";y", "b"], and `> "x"y b` -> ["b"] with
    the file named xy)."""
    assert shell_words('pytest >x;y b > "x"y c 2>"x y"z d >x>y e', cmd=True) == \
        ["pytest", ";y", "b", "c", "d", "e"]


def test_under_cmd_its_delimiters_are_skipped_after_a_handle_ampersand():
    """`2>&;1` sends stderr to stdout as `2>&1` does (verified argv for
    `a 2>&;1 b`: ["a", "b"]). Reading the `&` as an operator started a second
    command named `;1`."""
    assert shell_segments("pytest a 2>&;1 b 2>&,1 c 2>& 1 d", cmd=True) == \
        [["pytest", "a", "b", "c", "d"]]


def test_under_cmd_its_delimiters_are_skipped_before_a_target_and_a_command():
    """`;`, `,` and `=` are cmd.exe's delimiters as the blanks are (verified argv:
    `a >;x b` and `a > , x b` -> ["a", "b"], and `rec a && ;;rec b` starts rec
    with ["b"]). Reading them as text named `;x` a positional and read `;;python`
    as the program a step starts."""
    assert shell_words("pytest a >;x b >=y c > , z d", cmd=True) == ["pytest", "a", "b", "c", "d"]
    assert shell_segments("pytest a && ;, =python -m pytest b", cmd=True) == \
        [["pytest", "a"], ["python", "-m", "pytest", "b"]]


def test_under_sh_only_a_bare_number_touching_a_redirection_is_its_descriptor():
    """POSIX 2.7: in `2>x` the 2 names the descriptor and is no argument. A number
    with a blank before the operator, a word holding more than digits and a
    quoted number are all arguments the program gets."""
    assert shell_segments("pytest --cov 2>x", cmd=False) == [["pytest", "--cov"]]
    assert shell_segments("pytest 2 >x a2>x '2'>x", cmd=False) == [["pytest", "2", "a2", "2"]]
    assert shell_segments("pytest --cov 2>&1|tee run.log", cmd=False) == \
        [["pytest", "--cov"], ["tee", "run.log"]]


def test_under_sh_a_backslash_in_double_quotes_escapes_only_what_posix_names():
    """POSIX 2.2.3: inside double quotes a backslash escapes $, `, ", \\ and a
    line feed, and is text before anything else."""
    assert shell_words(r'pytest -k "a\"b\\c\$d\e"', cmd=False) == ["pytest", "-k", 'a"b\\c$d\\e']


def test_under_sh_parentheses_end_the_command_they_touch():
    """A subshell's parentheses are operators (POSIX 2.9.4), never part of a word."""
    assert shell_segments("(cd tests && pytest --cov)", cmd=False) == \
        [["cd", "tests"], ["pytest", "--cov"]]


def test_shell_words_under_sh_reads_single_quotes():
    assert shell_words("pytest -m 'not live'", cmd=False) == ["pytest", "-m", "not live"]


def test_shell_words_reads_a_quote_that_never_closes_the_way_each_shell_does():
    """sh refuses the line, so the lint reads the quote as an ordinary character
    rather than crash config load. cmd.exe runs it: the run takes the rest of
    the line (verified argv for `"unclosed a b`: ["unclosed a b"])."""
    assert shell_words('pytest "unclosed --cov', cmd=True) == ["pytest", "unclosed --cov"]
    assert shell_words("pytest 'unclosed --cov", cmd=False) == ["pytest", "'unclosed", "--cov"]


def test_scope_target_overrides_the_repo_default():
    cfg = load_config_text(
        '[crapkit]\ntarget = 6\n'
        '[[scope]]\nname = "src"\npaths = ["src"]\nlanguages = ["python"]\n'
        '[[scope]]\nname = "legacy"\npaths = ["old"]\nlanguages = ["python"]\ntarget = 10\n')
    assert cfg.scope_targets == {"src": 6, "legacy": 10}


def test_scope_target_must_be_a_positive_int():
    with pytest.raises(ConfigError, match="target"):
        load_config_text(
            '[[scope]]\nname = "src"\npaths = ["src"]\nlanguages = ["python"]\ntarget = 0\n')


def test_mutation_workers_defaults_to_one_and_parses():
    assert load_config_text(MINIMAL).mutation_workers == 1
    cfg = load_config_text(MINIMAL.replace("target = 6", "target = 6\nmutation_workers = 4"))
    assert cfg.mutation_workers == 4


@pytest.mark.parametrize("value", ["0", "-2", "true", '"4"'])
def test_mutation_workers_below_one_or_not_an_int_is_rejected(value: str):
    with pytest.raises(ConfigError, match="mutation_workers"):
        load_config_text(MINIMAL.replace("target = 6", f"target = 6\nmutation_workers = {value}"))


# --- the second way out of the full-suite refusal ----------------------------

def test_the_full_suite_refusal_names_the_one_lane_per_testpath_pattern():
    """A suite whose testpaths cannot be collected in one process has no
    full-suite command to write. Offering only `full_suite = false` reads as an
    admission that the suite is narrow, and the reader who takes it runs one
    testpath and leaves the rest unmeasured with nothing warning about it."""
    narrowed = PYLANE.replace('command = "python -m pytest"',
                              'command = "python -m pytest tests/unit"')

    with pytest.raises(ConfigError) as refusal:
        _linted(narrowed)

    message = str(refusal.value)
    assert "one lane per testpath" in message
    assert "full_suite = false" in message
    assert "its own artifact" in message


# --- a declared scope path, spelled the way git spells one --------------------
#
# universe.py hoists the declared string straight into a prefix, so `./src`
# looked for `./src/...` while `git ls-files` emits `src/a.py`. The scope scored
# zero files, every file under it came back unclaimed, and neither doctor FAIL
# named the dot: the reader was sent to declare a second scope for a path the
# first one already owned. Normalizing here fixes every reader at once.

def _one_scope(path: str):
    r"""The path written as a TOML LITERAL string, which is the spelling a
    Windows user reaches for: paths = ['packages\web'] needs no escaping."""
    return load_config_text(f"[[scope]]\nname = \"s\"\npaths = ['{path}']\n"
                            'languages = ["python"]\n').scopes[0]


@pytest.mark.parametrize("written", ["./src", "src/", "/src", "src\\", "./src/", "src"])
def test_every_spelling_of_one_directory_lands_on_the_path_git_emits(written: str):
    assert _one_scope(written).paths == ("src",)


def test_a_nested_path_keeps_its_separators():
    assert _one_scope("./packages/web/src/").paths == ("packages/web/src",)


def test_backslashes_reach_the_matcher_as_slashes():
    r"""A Windows-spelled `packages\web` was collapsed one layer down, which made
    the tool look like it normalized paths when it normalized one spelling."""
    assert _one_scope(r"packages\web").paths == ("packages/web",)


@pytest.mark.parametrize("written", ["../shared", "..", "C:/repo/src", "", "/"])
def test_a_path_no_tracked_file_could_match_is_refused_by_name(written: str):
    """An empty scope is what these produced, reported later and somewhere else.
    They can never match a git-tracked path, so they are a config error."""
    with pytest.raises(ConfigError) as caught:
        _one_scope(written)

    assert "'s'" in str(caught.value), caught.value
    assert repr(written) in str(caught.value), caught.value


@pytest.mark.parametrize("written", ["src/../etc", "src/..", "a/../../b", "src/../"])
def test_a_path_that_climbs_out_mid_string_is_refused_too(written: str):
    """`..` was refused only at the front, so `src/../etc` was accepted and then
    matched nothing — the silent empty scope this guard exists to close, reached
    by the spelling a reader writes when they mean a sibling directory. The
    message, docs/configuration.md and the CHANGELOG all said `a path holding
    `..`` already; this is the code catching up to them."""
    with pytest.raises(ConfigError) as caught:
        _one_scope(written)

    assert "'s'" in str(caught.value), caught.value
    assert repr(written) in str(caught.value), caught.value


@pytest.mark.parametrize("written", [".", "./"])
def test_a_root_scope_is_left_the_way_it_was_written(written: str):
    """Whether a scope may declare the repo root is the matcher's question, not
    this one's. `.` owns nothing today and `doctor` reports it as `0 files`;
    normalizing it into something else here would change that answer without
    making the scope work, and crapkit's own mutate fixtures declare it."""
    assert _one_scope(written).paths == (".",)


# --- the per-scope ceiling, read one way (0.5.0) -------------------------------
#
# Five call sites spelled `scope_targets.get(scope, target)` five ways, and
# `digest` spelled it a sixth (no scope at all), so digest and trend disagreed
# on the same run pair. One accessor now, and one label for the summaries.

SCOPED = MINIMAL.replace('paths = ["scripts"]\nlanguages = ["python"]',
                         'paths = ["scripts"]\nlanguages = ["python"]\ntarget = 4')


def test_ceiling_of_is_the_scopes_own_target_or_the_repos():
    cfg = load_config_text(SCOPED)

    assert cfg.ceiling_of("py") == 4
    assert cfg.ceiling_of("src") == 6
    assert cfg.ceiling_of("never-declared") == 6, "an unknown scope is judged at the repo ceiling"


def test_ceilings_label_the_default_and_only_the_scopes_that_differ():
    assert load_config_text(SCOPED).ceilings == {"default": 6, "py": 4}
    assert load_config_text(MINIMAL).ceilings == {"default": 6}


# --- one spelling of the rule (0.5.0) ------------------------------------------
#
# Five call sites spelled `scope_targets.get(scope, target)` on their own, and
# digest and trend disagreed on the same run pair. Every module that holds a
# Config reads the ceiling through the accessor; the pure scoring modules
# (score, verify, ratchet, packet, sarif, worklist, store) take the pair.

_SRC = Path(__file__).resolve().parent.parent.parent / "src" / "crapkit"


def test_every_command_reads_the_ceiling_through_the_accessor():
    holders = sorted((_SRC / "cli").glob("*.py")) + [_SRC / "hook.py", _SRC / "mcp_server.py"]

    spelled = [p.relative_to(_SRC).as_posix() for p in holders
               if "scope_targets.get(" in p.read_text(encoding="utf-8")]

    assert spelled == [], "read the ceiling through Config.ceiling_of"


# --- the lane lint leaves config load -----------------------------------------
#
# A lane command problem stops coverage and verify (refuse_lint), shows as a
# doctor row, and leaves every read answering with one pointer line.

def _lane(name: str, command: str, **fields):
    return config_module.Lane(name, command, f"{name}.json", "coveragepy", ("py",), **fields)


def test_config_load_lints_no_lane_command():
    narrowed = PYLANE.replace('command = "python -m pytest"', 'command = "python -m pytest tests/unit"')

    assert load_config_text(narrowed).lanes[0].command == "python -m pytest tests/unit"


@pytest.mark.parametrize("commands, refused, printed", [
    pytest.param(["python -m pytest --cov"], [], "", id="clean"),
    pytest.param(["python -m pytest tests/unit", "npx vitest run --coverage src/a.ts"],
                 ["lane 'l0': positional argument 'tests/unit' narrows a full-suite coverage run",
                  "lane 'l1': file filter 'src/a.ts' combined with --coverage"], "", id="two fails"),
    pytest.param(["bash -c \"pytest 'tests --cov=app\""], [],
                 "crapkit: lane 'l0': sh cannot split the script", id="warn"),
])
def test_refuse_lint_names_every_fail_and_prints_a_warn(monkeypatch, capsys, commands, refused,
                                                       printed):
    monkeypatch.setattr(config_module, "SHELL_IS_CMD", False)
    lanes = [_lane(f"l{at}", command) for at, command in enumerate(commands)]

    if refused:
        with pytest.raises(ConfigError) as refusal:
            refuse_lint(None, lanes)
        lines = str(refusal.value).splitlines()
        assert [line[:len(start)] for line, start in zip(lines, refused)] == refused
        assert len(lines) == len(refused)
    else:
        refuse_lint(None, lanes)
    err = capsys.readouterr().err
    assert err.startswith(printed) and err.count("\n") == (1 if printed else 0)


# A step that runs a package.json script is judged by the runner that script
# spells, followed three scripts deep; devDependencies spell nothing.

def _package(root: Path, scripts: dict, dev: tuple = (), at: str = "") -> None:
    import json

    (root / at).mkdir(parents=True, exist_ok=True)
    (root / at / "package.json").write_text(json.dumps(
        {"scripts": scripts, "devDependencies": dict.fromkeys(dev, "1")}), encoding="utf-8")


_FILTERED = "npm run test -- --coverage src/foo.test.ts"


@pytest.mark.parametrize("scripts, dev, command, found", [
    pytest.param({"test": "vitest"}, (), _FILTERED, ["file filter 'src/foo.test.ts'"], id="script"),
    pytest.param({"test": "node run.js"}, ("vitest",), _FILTERED, [], id="devDependencies"),
    pytest.param({"test": "vitest"}, (), "make cov", [], id="make"),
    pytest.param({"test": "npm run a", "a": "npm run b", "b": "vitest"}, (), _FILTERED,
                 ["file filter 'src/foo.test.ts'"], id="depth 3"),
    pytest.param({"test": "npm run a", "a": "npm run b", "b": "npm run c", "c": "vitest"}, (),
                 _FILTERED, [], id="past depth 3"),
    pytest.param({"test": "pytest"}, (), "npm t -- tests/unit/test_x.py",
                 ["positional argument 'tests/unit/test_x.py'"], id="pytest via npm t"),
    pytest.param({"unit": "vitest run"}, (), "pnpm unit --coverage src/a.ts",
                 ["file filter 'src/a.ts'"], id="pnpm script"),
])
def test_the_lint_reads_the_runner_a_package_json_script_spells(tmp_path, monkeypatch, scripts,
                                                                dev, command, found):
    from crapkit.lane_command import lint

    monkeypatch.setattr(config_module, "SHELL_IS_CMD", False)
    _package(tmp_path, scripts, dev)

    messages = [f.message for f in lint(_lane("js", command), tmp_path)]

    assert [any(part in m for m in messages) for part in found] == [True] * len(found)
    assert len(messages) == len(found)


def test_the_lint_reads_the_package_json_nearest_the_lane_s_cwd(tmp_path, monkeypatch):
    from crapkit.lane_command import lint

    monkeypatch.setattr(config_module, "SHELL_IS_CMD", False)
    _package(tmp_path, {"test": "node build.js"})
    _package(tmp_path, {"test": "vitest"}, at="web")
    (tmp_path / "api").mkdir()
    (tmp_path / "api" / "package.json").write_text("{not json", encoding="utf-8")

    in_web = lint(_lane("web", _FILTERED, cwd="web"), tmp_path)
    at_root = lint(_lane("root", _FILTERED), tmp_path)
    unreadable = lint(_lane("api", _FILTERED, cwd="api"), tmp_path)

    assert [f.severity for f in in_web] == ["fail"]
    assert (at_root, unreadable) == ((), ())


def test_a_package_json_below_the_root_alone_names_the_script_s_runner(tmp_path, monkeypatch):
    from crapkit.lane_command import lint

    monkeypatch.setattr(config_module, "SHELL_IS_CMD", False)
    _package(tmp_path, {"test": "vitest"}, at="web")

    assert [f.severity for f in lint(_lane("web", _FILTERED, cwd="web/src"), tmp_path)] == ["fail"]


def test_a_read_prints_one_pointer_line_for_a_visible_lane_only(tmp_path, capsys):
    from crapkit.cli._shared import _lane_lint_pointer

    bad = _lane("bad", "python -m pytest tests/unit")
    clean = config_module.Config(lanes=(_lane("good", "python -m pytest"),))
    hidden = clean._replace(lanes=(*clean.lanes, bad._replace(role=config_module.HELD_OUT)))

    _lane_lint_pointer(tmp_path, clean)
    _lane_lint_pointer(tmp_path, hidden)
    assert capsys.readouterr().err == ""
    _lane_lint_pointer(tmp_path, clean._replace(lanes=(bad, bad._replace(name="worse"))))
    err = capsys.readouterr().err

    assert err.count("\n") == 1 and "doctor" in err
    assert "bad" not in err and "worse" not in err


def test_doctor_rows_a_fail_finding_as_fail_and_a_warn_as_warn(tmp_path, monkeypatch):
    from crapkit.cli.admin import _lane_lint_findings

    monkeypatch.setattr(config_module, "SHELL_IS_CMD", False)
    lanes = [_lane("narrow", "python -m pytest tests/unit"),
             _lane("payload", "bash -c \"pytest 'tests --cov=app\""), _lane("good", "pytest")]

    rows = _lane_lint_findings(tmp_path, lanes)

    assert [(row.level, row.text.split(":")[0]) for row in rows] == \
        [("FAIL", "lane 'narrow'"), ("WARN", "lane 'payload'")]


def test_doctor_reads_the_package_json_on_disk_that_coverage_refuses_from(tmp_path, monkeypatch):
    # No git here, so nothing tracks the file: the pointer a refusal prints
    # must still find its FAIL row in doctor.
    from crapkit.cli.admin import _lane_lint_findings

    monkeypatch.setattr(config_module, "SHELL_IS_CMD", False)
    _package(tmp_path, {"test": "vitest"})

    rows = _lane_lint_findings(tmp_path, [_lane("js", _FILTERED)])

    assert [(row.level, row.text.split(":")[0]) for row in rows] == [("FAIL", "lane 'js'")]


@pytest.mark.parametrize("argv", [("runs", "--json"), ("runs", "prune", "--keep", "1", "--json")])
def test_runs_answers_when_crapkit_toml_does_not_load(tmp_path, capsys, argv):
    from crapkit.cli import main
    from crapkit.store import SnapshotStore

    (tmp_path / ".crapkit").mkdir()
    store = SnapshotStore(tmp_path / ".crapkit" / "crap.sqlite")
    store.write_run(commit="c0", tool_versions={}, rows=[])
    store._conn.close()
    (tmp_path / "crapkit.toml").write_text(PYLANE + PYLANE[len(MINIMAL):], encoding="utf-8")

    assert main([*argv, "--repo", str(tmp_path)]) == 0
    assert capsys.readouterr().err == ""
