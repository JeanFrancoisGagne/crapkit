"""PHP enters the file universe as a cc-only language, on lizard 1.24.0's PHPReader.

`languages = ["php"]` claims `.php`; a config that does not list php scores no
PHP file, and doctor names them with the fix. lizard reads the decisions and
the spans; crapkit's cognitive pass reads PHP as its own dialect: a PHP 8
`match` is a switch, `and` and `or` are logical operators and an `if` with no
braces nests. What lizard reads wrong is pinned as it reads it today, each a
named limit in docs/configuration.md and a row in
tests/accuracy/analysis_oracles/rulings.tsv: `and` and `or` add no ccn, a
function's parameter count reads 1, and code outside a function lands in no row.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from crapkit import analyze, config_contract, mutate
from crapkit.analyze import analyze_source
from crapkit.cli import main
from crapkit.config import Config, Scope, load_config_text
from crapkit.languages import LANGUAGE_EXTENSIONS
from crapkit.scaffold import sniff_scopes
from crapkit.universe import scan_files

from cli_inproc_repo import commit_all, git

PHP_TOML = ('[crapkit]\ntarget = 6\n\n[[scope]]\nname = "app"\npaths = ["app"]\n'
            'languages = ["php"]\ncoverage_optional = true\n')
PY_TOML = ('[crapkit]\ntarget = 6\n\n[[scope]]\nname = "app"\npaths = ["app", "src"]\n'
           'languages = ["python"]\ncoverage_optional = true\n')
GITIGNORE = ".crapkit/\n"


def _rows(source: str, path: str = "app/x.php") -> dict:
    return {record.long_name.split(" ")[0]: record for record in analyze_source(path, source)}


# --- the config seam and the file universe ----------------------------------------

def test_a_scope_can_declare_php():
    cfg = load_config_text('[[scope]]\nname = "app"\npaths = ["app"]\n'
                           'languages = ["php"]\ncoverage_optional = true\n')

    assert cfg.scopes[0].languages == ("php",)
    assert "php" in config_contract.enum_values("scope", "languages")


def test_php_claims_the_php_suffix_and_no_other():
    assert LANGUAGE_EXTENSIONS["php"] == (".php",)


def test_an_upper_case_php_path_joins_a_php_scope():
    uni = scan_files(["PHP/X.PHP", "PHP/composer.json"],
                     Config(scopes=(Scope(name="app", paths=("PHP",), languages=("php",)),)))

    assert uni.by_scope == {"app": ["PHP/X.PHP"]}


def test_init_sniffs_a_laravel_app_directory_as_a_php_scope():
    assert sniff_scopes(["app/Http/Router.php", "app/Models/Invoice.php"]) == {"app": ("php",)}


# --- hand-counted shapes (NIST SP 500-235 sec. 4.1; Sonar cognitive v1.7) ---------

METHODS = """<?php
class A
{
    public function m($xs, $k)
    {
        $f = function ($x) use ($k) {
            if ($x > $k) {
                return 1;
            }
            return 0;
        };
        $g = fn($x) => $x > 0 && $x < 9;
        return array_map($f, $xs);
    }

    public static function s($a, $b)
    {
        if ($a && $b) {
            return 1;
        }
        return 0;
    }
}

function picked($n)
{
    switch ($n) {
        case 1:
            return "one";
        case 2:
            return "two";
        default:
            return "many";
    }
}

function matched($n)
{
    return match ($n) {
        1 => "one",
        2 => "two",
        3 => "three",
        default => "many",
    };
}

function joined($a, $b, $c)
{
    return $a && $b and $c;
}

$top = fn($x) => $x > 0 ? 1 : 0;
"""

# name: (ccn_std, ccn). The closure's if and the arrow's && are A::m's, since
# lizard charges both to the method; a switch and a match each count once in ccn;
# `and` adds no ccn (limit AO-PHP-WORD-OPERATORS: the hand count of joined is 3).
HAND_CCN = {"A::m": (3, 3), "A::s": (3, 3), "picked": (3, 2), "matched": (2, 2), "joined": (2, 2)}
# name: (cognitive, nesting). `$a && $b and $c` is one run of ANDs, +1; the static
# method's if and && read what Java's same method reads (nesting 1, not 2).
HAND_COGNITIVE = {"A::s": (2, 1), "picked": (1, 1), "matched": (1, 1), "joined": (1, 0)}


def test_each_shape_reads_its_hand_ccn():
    assert {name: (r.ccn_std, r.ccn) for name, r in _rows(METHODS).items()} == HAND_CCN


def test_each_shape_reads_its_hand_cognitive_and_nesting():
    rows = _rows(METHODS)

    assert {name: (rows[name].cognitive, rows[name].nesting) for name in HAND_COGNITIVE} == (
        HAND_COGNITIVE)


def test_a_top_level_arrow_function_lands_in_no_row():
    """The module-level limit Python has: `$top = fn(...)` is no function's code."""
    assert "$top" not in _rows(METHODS) and len(_rows(METHODS)) == 5


def test_a_match_costs_cognitive_one_as_a_switch_does():
    """Before PHPReader had its dialect, the match read cognitive 0."""
    assert _rows(METHODS)["matched"].cognitive == _rows(METHODS)["picked"].cognitive == 1


IF4_PHP = ("<?php\nfunction f($a, $b, $c, $d)\n{\n    if ($a) {\n        if ($b) {\n"
           "            if ($c) {\n                if ($d) {\n                    return 1;\n"
           "                }\n            }\n        }\n    }\n    return 0;\n}\n")
IF4_JAVA = IF4_PHP.replace("<?php\n", "class K {\n").replace(
    "function f($a, $b, $c, $d)", "int f(boolean a, boolean b, boolean c, boolean d)").replace(
    "$", "") + "}\n"
FLAT_PHP = "<?php\nfunction g($a)\n{\n    $n = 0;\n" + "".join(
    f"    if ($a == {i}) $n++;\n" for i in range(1, 8)) + "    return $n;\n}\n"
FLAT_JAVA = FLAT_PHP.replace("<?php\n", "class K {\n").replace("function g($a)", "int g(int a)"
                                                                ).replace("$", "") + "}\n"
COLUMNS = ("start", "end", "ccn_std", "ccn_mod", "ccn", "cognitive", "nesting", "nloc")


@pytest.mark.parametrize("php, java", [(IF4_PHP, IF4_JAVA), (FLAT_PHP, FLAT_JAVA)],
                         ids=["four-deep", "flat-seven-braceless"])
def test_every_column_but_params_equals_javas_reading_of_the_same_shape(php, java):
    """params differs on purpose: lizard reads every PHP parameter list as 1
    (limit AO-PHP-PARAMS), where Java's reads its count."""
    (p,) = analyze_source("app/k.php", php)
    (j,) = analyze_source("src/K.java", java)

    assert [getattr(p, c) for c in COLUMNS] == [getattr(j, c) for c in COLUMNS]
    assert (p.params, j.params) in ((1, 4), (1, 1))


def test_four_parameters_read_as_one():
    """Limit AO-PHP-PARAMS, lizard 1.24.0's PHPReader."""
    (record,) = analyze_source("app/k.php", IF4_PHP)

    assert record.params == 1


def test_one_added_if_raises_ccn_by_exactly_one():
    added = METHODS.replace("    return $a && $b and $c;\n",
                            "    if ($c) {\n        return 0;\n    }\n    return $a && $b and $c;\n")

    assert _rows(added)["joined"].ccn - _rows(METHODS)["joined"].ccn == 1


def test_one_more_match_arm_leaves_ccn_unchanged():
    added = METHODS.replace('        3 => "three",\n', '        3 => "three",\n        4 => "four",\n')

    assert _rows(added)["matched"].ccn == _rows(METHODS)["matched"].ccn


# --- the measurements PHP does not take ------------------------------------------

def test_mutate_refuses_php_by_name():
    assert "<=>" in mutate.refusal(mutate.mutation_language("app/x.php"))


def test_mutate_on_a_changed_php_file_prints_the_refusal_and_grows_no_mutant(tmp_path, capsys):
    toml = PHP_TOML.replace("target = 6\n", 'target = 6\nmutation_command = "python -c pass"\n')
    repo = _repo(tmp_path / "repo", toml, PHP_FILES)
    router = repo / "app" / "Http" / "Router.php"
    router.write_text(ROUTER.replace("$code > 9", "$code > 8"), encoding="utf-8", newline="\n")
    git(repo, "add", "-A")

    code = main(["mutate", "--json", "--repo", str(repo)])
    out = capsys.readouterr()

    assert (code, json.loads(out.out)["mutants"]) == (0, 0)
    assert "'<=>'" in out.err


def test_php_enters_at_the_first_analysis_number():
    assert analyze.ANALYSIS_VERSIONS["php"] == analyze.FIRST_ANALYSIS_VERSION


# --- a Laravel-shaped repo: doctor, opt-in, the start and the seed -----------------

ROUTER = ("<?php\nclass Router\n{\n    public function route($code, $force)\n    {\n"
          + "".join(f"        if ($code == {i}) {{\n            return {i};\n        }}\n"
                    for i in range(1, 7))
          + "        if ($force && $code > 9) {\n            return 0;\n        }\n"
          "        return -1;\n    }\n}\n")
INVOICE = ("<?php\nclass Invoice\n{\n    public function total($a)\n    {\n"
           "        if ($a > 0) {\n            return $a;\n        }\n        return 0;\n    }\n}\n")
CALC = "def calc(a):\n    if a:\n        return 1\n    return 0\n"


def _repo(root: Path, toml: str, files: dict[str, str]) -> Path:
    for rel, text in {"crapkit.toml": toml, ".gitignore": GITIGNORE, **files}.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8", newline="\n")
    git(root, "init", "-q")
    commit_all(root, "init")
    return root


PHP_FILES = {"app/Http/Router.php": ROUTER, "app/Models/Invoice.php": INVOICE}


@pytest.fixture()
def laravel_repo(tmp_path: Path) -> Path:
    return _repo(tmp_path / "repo", PHP_TOML, PHP_FILES)


@pytest.fixture()
def python_listed_repo(tmp_path: Path) -> Path:
    return _repo(tmp_path / "repo", PY_TOML, {"src/calc.py": CALC, **PHP_FILES})


def test_doctor_names_the_php_files_a_python_only_config_leaves_unscored(python_listed_repo,
                                                                         capsys):
    code = main(["doctor", "--repo", str(python_listed_repo)])
    out = capsys.readouterr().out

    assert code == 0
    assert ".php 2 (app/Http/Router.php, app/Models/Invoice.php)" in out
    assert "add php to a scope's languages" in out


def _scored(repo: Path, capsys) -> tuple[dict, list]:
    assert main(["coverage", "--json", "--repo", str(repo)]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert main(["worklist", "--json", "--repo", str(repo)]) == 0
    return summary, capsys.readouterr().out


def test_a_config_that_lists_only_python_scores_no_php_function(python_listed_repo, tmp_path,
                                                               capsys):
    """A new language is opt-in per scope: a scope that does not list php scores no .php file."""
    with_php = _scored(python_listed_repo, capsys)
    bare = _repo(tmp_path / "bare", PY_TOML, {"src/calc.py": CALC})
    without_php = _scored(bare, capsys)

    assert ".php" not in json.dumps(with_php[0]) + with_php[1]
    assert with_php[0]["functions"] == without_php[0]["functions"] == 1


def test_the_60_second_start_runs_clean_on_a_php_only_repo(laravel_repo, capsys):
    repo = str(laravel_repo)

    codes = [main(["doctor", "--repo", repo]), main(["coverage", "--repo", repo]),
             main(["worklist", "--repo", repo]), main(["next-item", "--repo", repo]),
             main(["ratchet", "seed", "--repo", repo])]
    commit_all(laravel_repo, "adopt crapkit")
    codes.append(main(["verify", "--repo", repo]))
    out = capsys.readouterr()

    assert codes == [0, 0, 0, 0, 0, 0], out.out + out.err
    assert "2 functions scored: 2 cc-only" in out.out + out.err
    assert "Router::route" in (laravel_repo / "crapkit-ratchet.tsv").read_text(encoding="utf-8")


def test_opting_a_seeded_scope_into_php_is_no_stamp_conflict(python_listed_repo, capsys):
    """Adding a language to a seeded scope is no stamp conflict: verify warns about
    the unmarked PHP function over the ceiling and refuses nothing; the next seed
    signs it with no --reason and records php's number in the scope's stamp."""
    repo = str(python_listed_repo)
    assert [main(["coverage", "--repo", repo]), main(["ratchet", "seed", "--repo", repo])] == [0, 0]
    commit_all(python_listed_repo, "adopt crapkit")
    toml = python_listed_repo / "crapkit.toml"
    toml.write_text(PY_TOML.replace('["python"]', '["python", "php"]'), encoding="utf-8")
    commit_all(python_listed_repo, "opt in to php")
    capsys.readouterr()

    verify = main(["verify", "--repo", repo])
    verified = capsys.readouterr()
    seed = main(["ratchet", "seed", "--repo", repo])
    ratchet = (python_listed_repo / "crapkit-ratchet.tsv").read_text(encoding="utf-8")

    assert verify == 0, verified.out + verified.err
    assert "1 function(s) over the ceiling carry no ratchet mark" in verified.out + verified.err
    assert seed == 0
    assert "Router::route" in ratchet and "php=13" in ratchet
