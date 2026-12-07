"""Deterministic line-based mutants, diff-scoped: flip comparisons and boolean
operators on changed lines only. String literals and comment lines are never
mutated — a survivor in dead text would erode trust in the survivor list."""
import pytest

from crapkit.errors import ToolError
from crapkit.mutate import apply_mutant, file_mutants, mutation_language

PY = (
    "def clamp(x):\n"
    "    # boundary guard\n"
    "    if x > 10:\n"
    "        return 10\n"
    "    return x\n"
)


def test_python_comparison_flips_on_changed_lines_only():
    mutants = file_mutants(PY, changed_lines={3}, language="python")
    mutated = {m.mutated.strip() for m in mutants}
    assert "if x <= 10:" in mutated
    assert "if x >= 10:" in mutated
    assert all(m.line == 3 for m in mutants)


def test_unchanged_lines_produce_no_mutants():
    assert file_mutants(PY, changed_lines={4}, language="python") == []


def test_comment_lines_are_never_mutated():
    assert file_mutants(PY, changed_lines={2}, language="python") == []


def test_string_literals_are_never_mutated():
    src = 'def f():\n    return "a == b"\n'
    assert file_mutants(src, changed_lines={2}, language="python") == []


@pytest.mark.parametrize('source', [
    'def f():\n    isTrue = 1\n    return isTrue\n',
    'def f():\n    return 1  # True == False\n',
    'def f():\n    """\n    True == False\n    """\n    return 1\n',
    'def f():\n    return "escaped \\" True == False"\n',
])
def test_python_identifiers_comments_and_multiline_strings_are_not_mutants(source):
    assert file_mutants(source, None, 'python') == []


@pytest.mark.parametrize('language,source,expected', [
    ('typescript', 'function f() { return `true ${true}`; }',
     'function f() { return `true ${false}`; }'),
    ('rust', 'fn f() -> bool { let s = r#"true == false"#; /* true */ true }',
     'fn f() -> bool { let s = r#"true == false"#; /* true */ false }'),
    ('go', 'func f() bool { s := `true == false`; return true }',
     'func f() bool { s := `true == false`; return false }'),
    ('cpp', 'bool f() { auto s = R"(true == false)"; return true; }',
     'bool f() { auto s = R"(true == false)"; return false; }'),
    ('vue', '<template><div>true</div></template><script>const x = true;</script>',
     '<template><div>true</div></template><script>const x = false;</script>'),
    ('tsx', 'function F() { return <div>{true}</div>; }',
     'function F() { return <div>{false}</div>; }'),
    ('javascript', 'function f() { const s = /true/; return true; }',
     'function f() { const s = /true/; return false; }'),
    ('java', 'boolean f() { String s = "true"; return true; }',
     'boolean f() { String s = "true"; return false; }'),
    ('swift', 'func f() -> Bool { let s = "true"; return true }',
     'func f() -> Bool { let s = "true"; return false }'),
    ('zig', 'fn f() bool { const s = "true"; return true; }',
     'fn f() bool { const s = "true"; return false; }'),
    ('objectivec', 'bool f() { NSString *s = @"true"; return true; }',
     'bool f() { NSString *s = @"true"; return false; }'),
])
def test_language_readers_keep_strings_markup_and_comments_out_of_mutants(language, source, expected):
    assert [m.mutated for m in file_mutants(source, None, language)] == [expected]


def test_typescript_strict_equality_flips():
    src = "export function eq(a: number, b: number) {\n  return a === b && a > 0;\n}\n"
    mutants = file_mutants(src, changed_lines={2}, language="typescript")
    mutated = {m.mutated.strip() for m in mutants}
    assert "return a !== b && a > 0;" in mutated
    assert "return a === b || a > 0;" in mutated


# --- the language dispatch: what the path decides ------------------------------

RUST = (
    "fn total(v: &[i32], n: usize) -> i32 {\n"
    "    let mut s = 0;\n"
    "    for i in 0..=n {\n"
    "        if v[i] > 0 {\n"
    "            s += v[i];\n"
    "        }\n"
    "    }\n"
    "    s\n"
    "}\n"
)

SHELL = 'save() {\n  echo "$1" > out.txt\n}\n'

POWERSHELL = ('function Save-Line {\n'
              '  param($Line)\n'
              '  $Line | Out-File -Append "out.txt"\n'
              '  Write-Output $Line > out.txt\n'
              '}\n')


def test_the_path_decides_the_operator_set():
    assert mutation_language("src/mod.py") == "python"
    assert mutation_language("src/lib.rs") == "rust"
    assert mutation_language("scripts/deploy.sh") == "shell"
    assert mutation_language("scripts/lib.bash") == "shell"
    assert mutation_language("scripts/deploy.ps1") == "powershell"
    assert mutation_language("scripts/Tools.psm1") == "powershell"
    assert mutation_language("src/app.ts") == "typescript"


def test_a_rust_comparison_flips_on_the_c_family_table():
    """Rust spells `==`, `!=`, `<`, `>`, `&&`, `||`, `true` and `false` exactly as
    the C family does, so it takes that table rather than one of its own."""
    mutated = {m.mutated.strip() for m in file_mutants(RUST, changed_lines={4}, language="rust")}

    assert mutated == {"if v[i] >= 0 {", "if v[i] <= 0 {"}


def test_a_rust_range_holds_no_operator_and_needs_no_protection():
    """`0..n` and `0..=n` contain none of the table's tokens, so neither needs a
    `_PROTECT` entry the way Swift's `0..<n` did. Measured, not assumed."""
    assert file_mutants(RUST, changed_lines={3}, language="rust") == []


def test_shell_is_refused_rather_than_mutated():
    """Shell's `<` and `>` are redirections. On a 9-line function 8 of 11 mutants
    flipped one, and a `>=>` is a syntax error the runner scores as a kill: a
    mutation score built out of those is worse than no score."""
    with pytest.raises(ToolError, match="redirection"):
        file_mutants(SHELL, changed_lines=None, language="shell")


def test_powershell_is_refused_for_the_same_reason_shell_is():
    """`>` redirects in PowerShell too, and its comparisons are `-eq`/`-gt`/`-lt`
    and its connectives `-and`/`-or`, none of which this module's table carries.
    Left on the C-family default, every mutant it produced would flip a
    redirection into `>=`."""
    with pytest.raises(ToolError, match="redirection"):
        file_mutants(POWERSHELL, changed_lines=None, language="powershell")


def test_apply_mutant_replaces_exactly_one_line():
    (first, *_) = file_mutants(PY, changed_lines={3}, language="python")
    out = apply_mutant(PY, first)
    assert out.splitlines()[2] == first.mutated
    assert out.splitlines()[3] == "        return 10"
    assert len(out.splitlines()) == len(PY.splitlines())


@pytest.mark.parametrize("ending", ["\r\n", "\r", "\n"], ids=["crlf", "cr", "lf"])
def test_apply_mutant_changes_no_byte_outside_the_mutated_line(ending):
    """A mutant is spliced into the original text and keeps the mutated line's
    own ending. apply_mutant rebuilt that ending as a bare LF, so in a CRLF file
    every mutant also turned the mutated line's CRLF into LF."""
    source = PY.replace("\n", ending)
    (first, *_) = file_mutants(PY, changed_lines={3}, language="python")
    out = apply_mutant(source, first)
    before, after = source.splitlines(keepends=True), out.splitlines(keepends=True)

    assert after[2] == first.mutated + ending
    assert after[:2] + after[3:] == before[:2] + before[3:]


def test_a_crlf_files_mutants_keep_every_crlf():
    """The bytes mutate writes for each mutant of a CRLF file, as the pool
    writes them: 0.8.1 left 4 CRLF and 1 bare LF where the file holds 5 CRLF."""
    from crapkit.repotext import source_bytes, source_text

    raw = PY.replace("\n", "\r\n").encode("ascii")
    text = source_text(raw)
    written = [source_bytes(apply_mutant(text, mutant), raw)
               for mutant in file_mutants(text, changed_lines={3}, language="python")]

    assert written
    assert {(out.count(b"\r\n"), out.count(b"\n")) for out in written} == {(5, 5)}


def test_apply_mutant_on_a_last_line_with_no_ending_adds_none():
    source = PY + "    if x < 0: return 0"
    (mutant, *_) = file_mutants(source, changed_lines={6}, language="python")

    assert apply_mutant(source, mutant) == PY + mutant.mutated


# --- the corpus cut: which of the diff's files may grow mutants at all -----------

CORPUS_TOML = (
    '[crapkit]\ntarget = 6\n\n'
    '[[scope]]\nname = "src"\npaths = ["src"]\nlanguages = ["python"]\n\n'
    '[exclude]\nglobs = ["src/gen/**"]\nmax_file_bytes = 100\n'
)


def test_the_corpus_cut_is_the_one_scoring_uses():
    """Scopes, excludes, the test-file cut and the byte ceiling, all through
    `universe.assign_files`, so mutate cannot drift from what `coverage` scores."""
    from crapkit.config import load_config_text
    from crapkit.mutate import partition_by_corpus

    targets = {"src/a.py": None, "src/tests/test_a.py": {3}, "src/gen/client.py": None,
               "src/b.rb": None, "tests/test_b.py": None, "src/big.py": {1}}
    sizes = {"src/big.py": 101}

    kept, outside = partition_by_corpus(targets, load_config_text(CORPUS_TOML),
                                        size_of=lambda p: sizes.get(p, 1))

    assert kept == {"src/a.py": None}
    assert outside == ["src/b.rb", "src/big.py", "src/gen/client.py",
                       "src/tests/test_a.py", "tests/test_b.py"]


# --- the summary: timeouts stay killed, exit-5 no-verdicts leave the score -----
#
# `killed` counts failing tests and timeouts (`timed_out` stays inside `killed`,
# reported apart). `no_verdict` (pytest exit 5) sits outside `killed`, so
# `killed + survived + no_verdict == mutants` and the rate is over judged
# mutants (`killed / (killed + survived)`, or `n/a` when both are 0).

_TIMEOUT_LINE = ("  {} of the {} killed timed out past mutation_timeout_seconds; "
                 "a timeout counts as killed")
_NO_VERDICT_LINE = ("  no verdict: {} ran no test (exit 5), left out of the score; "
                    "check that mutation_command collects a test for them")
_SURVIVED_LINE = "  SURVIVED  a.py:{}  [> -> >=]  x >= 1"

# variation -> (one verdict per mutant, the text summary, the --json counts)
_SUMMARIES = {
    "all-killed": ("KK", ["mutation: 2/2 killed (100%)"], (2, 2, 0, 0, 0)),
    "one-survivor": ("KS", ["mutation: 1/2 killed (50%)", _SURVIVED_LINE.format(2)],
                     (2, 1, 1, 0, 0)),
    "every-suite-timed-out": ("TT", ["mutation: 2/2 killed (100%)", _TIMEOUT_LINE.format(2, 2)],
                              (2, 2, 0, 2, 0)),
    "no-suite-ran-a-test": ("NNN", ["mutation: 0/0 killed (n/a), 3 no verdict",
                                    _NO_VERDICT_LINE.format(3)],
                            (3, 0, 0, 0, 3)),
    "one-of-each": ("KTSN", ["mutation: 2/3 killed (67%), 1 no verdict", _TIMEOUT_LINE.format(1, 2),
                             _NO_VERDICT_LINE.format(1), _SURVIVED_LINE.format(3)],
                    (4, 2, 1, 1, 1)),
}


def _judged(letters: str):
    from crapkit.mutate import Mutant
    from crapkit.mutate_pool import MutantVerdict

    verdicts = {"K": MutantVerdict.KILLED, "T": MutantVerdict.TIMED_OUT,
                "S": MutantVerdict.SURVIVED, "N": MutantVerdict.NO_VERDICT}
    mutants = [Mutant(path="a.py", line=i + 1, op="> -> >=", original="x > 1",
                      mutated="x >= 1") for i in range(len(letters))]
    return mutants, [verdicts[letter] for letter in letters]


@pytest.mark.parametrize("codes,expected", [
    ([1], {"killed": 1, "survived": 0, "timed_out": 0, "no_verdict": 0}),
    ([0], {"killed": 0, "survived": 1, "timed_out": 0, "no_verdict": 0}),
    ([None], {"killed": 1, "survived": 0, "timed_out": 1, "no_verdict": 0}),
    ([5], {"killed": 0, "survived": 0, "timed_out": 0, "no_verdict": 1}),
    ([5, 5, 5], {"killed": 0, "survived": 0, "timed_out": 0, "no_verdict": 3}),
    ([1, 0, None, 5], {"killed": 2, "survived": 1, "timed_out": 1, "no_verdict": 1}),
    ([], {"killed": 0, "survived": 0, "timed_out": 0, "no_verdict": 0}),
], ids=["exit-1-killed", "exit-0-survived", "timeout-killed", "exit-5-no-verdict",
        "only-exit-5", "one-of-each", "empty"])
def test_mutation_counts_leaves_exit_5_outside_killed(codes, expected):
    from crapkit.cli.analyses import _mutation_counts
    from crapkit.mutate_pool import verdict_of

    counts = _mutation_counts([verdict_of(code) for code in codes])

    assert counts == expected
    assert counts["killed"] + counts["survived"] + counts["no_verdict"] == len(codes)
    assert counts["timed_out"] <= counts["killed"]


@pytest.mark.parametrize("variation", list(_SUMMARIES))
def test_the_text_summary_leaves_no_verdict_out_of_killed_and_rate(capsys, variation):
    """The rate divides killed by (killed + survived), printing n/a when both
    are 0; timeouts stay inside killed and exit-5 mutants are named apart."""
    from crapkit.cli.analyses import _print_mutation

    letters, lines, _ = _SUMMARIES[variation]
    _print_mutation(False, *_judged(letters), [])

    out_lines = capsys.readouterr().out.splitlines()
    assert out_lines == lines
    if letters == "NNN":
        assert "100%" not in "\n".join(out_lines)


@pytest.mark.parametrize("variation", list(_SUMMARIES))
def test_json_counts_timeouts_inside_killed_and_no_verdict_outside(capsys, variation):
    """`timed_out` stays inside `killed`; `no_verdict` sits outside `killed`,
    so killed + survived + no_verdict equals mutants and text matches JSON."""
    import json

    from crapkit.cli._shared import flush_json
    from crapkit.cli.analyses import _print_mutation

    letters, text_lines, counts = _SUMMARIES[variation]
    _print_mutation(True, *_judged(letters), ["outside.py"])
    flush_json(0, False)

    out = json.loads(capsys.readouterr().out)
    keys = ("mutants", "killed", "survived", "timed_out", "no_verdict")
    assert tuple(out[key] for key in keys) == counts
    assert len(out["survivors"]) == out["survived"]
    assert out["outside_corpus"] == ["outside.py"]
    assert out["killed"] + out["survived"] + out["no_verdict"] == out["mutants"]
    assert out["timed_out"] <= out["killed"]
    judged = out["killed"] + out["survived"]
    expected_rate = f"{out['killed'] / judged:.0%}" if judged else "n/a"
    assert f"mutation: {out['killed']}/{judged} killed ({expected_rate})" in text_lines[0]
