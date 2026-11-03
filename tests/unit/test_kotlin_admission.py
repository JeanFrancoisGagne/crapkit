"""Kotlin enters the file universe as a cc-only language, on crapkit's KotlinReader.

`languages = ["kotlin"]` claims `.kt` and `.kts`, read by lizardkotlin's
correction of lizard 1.24.0's reader on the extension chain that survives its
draining preprocessor. Block-bodied functions read their hand counts and stock
lizard's `ccn_std`. The three shapes stock lizard reads wrong (lizard #493) read
their hand values here, on the probes in probes/kt: an expression-bodied `fun`
gets its row, a property getter is named after its property, and an
expression-bodied getter's span ends on its own line.
"""
from __future__ import annotations

import json
from pathlib import Path

import lizard
import lizard_languages
import pytest

from crapkit import analyze, lizardkotlin, mutate
from crapkit.analyze import analyze_source
from crapkit.cli import main
from crapkit.config import Config, Scope, load_config_text
from crapkit.languages import LANGUAGE_EXTENSIONS
from crapkit.scaffold import DEFAULT_EXCLUDES, sniff_scopes
from crapkit.universe import scan_files

from cli_inproc_repo import commit_all, git

KT_SCOPE = Scope(name="app", paths=("app",), languages=("kotlin",))
GITIGNORE = ".crapkit/\n"
PROBES = Path(__file__).resolve().parents[1] / "accuracy" / "analysis_oracles" / "probes"


def _probe(rel: str) -> str:
    return (PROBES / rel).read_text(encoding="utf-8")


# --- the config seam ----------------------------------------------------------

def test_a_scope_can_declare_kotlin():
    cfg = load_config_text('[[scope]]\nname = "app"\npaths = ["app"]\n'
                           'languages = ["kotlin"]\ncoverage_optional = true\n')

    assert cfg.scopes[0].languages == ("kotlin",)
    assert cfg.coverage_optional_scopes == frozenset({"app"})


def test_kotlin_claims_the_kt_and_kts_suffixes_and_no_other():
    assert LANGUAGE_EXTENSIONS["kotlin"] == (".kt", ".kts")


def test_kotlin_files_take_the_chain_that_survives_draining():
    assert all(analyze._extensions_for(f"app/a{suffix}") is analyze._PREPROCESSED_EXTENSIONS
               for suffix in (".kt", ".kts", ".KT"))


# --- the file universe and init -----------------------------------------------

ANDROID = ["build.gradle.kts", "settings.gradle.kts", "app/build.gradle.kts",
           "app/src/main/kotlin/com/example/Main.kt", "app/src/main/AndroidManifest.xml"]


def test_kt_and_kts_files_join_a_kotlin_scope():
    uni = scan_files(["app/src/Main.kt", "app/tools/seed.kts", "app/notes.md"],
                     Config(scopes=(KT_SCOPE,)))

    assert sorted(uni.by_scope["app"]) == ["app/src/Main.kt", "app/tools/seed.kts"]


def test_init_sniffs_an_android_module_as_a_kotlin_scope():
    assert sniff_scopes(ANDROID) == {"app": ("kotlin",)}


def test_init_builds_no_scope_from_gradle_scripts_alone():
    assert sniff_scopes(["build.gradle.kts", "settings.gradle.kts", "app/build.gradle.kts"]) == {}


def test_init_keeps_gradle_build_scripts_out_as_it_keeps_runner_configs_out():
    assert "**/*.gradle.kts" in DEFAULT_EXCLUDES


# --- the shapes lizard's reader reads right ------------------------------------

# Hand ccn (NIST SP 500-235 sec. 4.1): 1 + if + for + if + && + while = 6.
# Hand cognitive (Sonar v1.7): if 1, else 1, for 1, nested if 2, && 1, while 1 = 7.
BLOCK = """fun grade(score: Int, bonus: Boolean): String {
    if (score > 90) {
        return "A"
    } else {
        println(score)
    }
    for (i in 0 until score) {
        if (bonus && i > 3) {
            return "B"
        }
    }
    while (score < 0) {
        return "F"
    }
    return "C"
}
"""


def _stock_ccn(monkeypatch, path: str, source: str) -> list[int]:
    """Stock lizard 1.24.0's ccn for each function: lizard's own KotlinReader, which
    analyze.py's register calls replaced, and no crapkit extension."""
    monkeypatch.setattr(lizard_languages, "KotlinReader", lizardkotlin._StockKotlinReader)
    info = lizard.analyze_file.analyze_source_code(path, source)
    return [function.cyclomatic_complexity for function in info.function_list]


def test_a_block_body_reads_stock_lizards_ccn_and_its_hand_cognitive(monkeypatch):
    (record,) = analyze_source("app/Grade.kt", BLOCK)

    assert (record.ccn_std, record.ccn, record.cognitive) == (6, 6, 7)
    assert _stock_ccn(monkeypatch, "app/Grade.kt", BLOCK) == [record.ccn_std]


def test_the_stock_comparison_reads_lizards_own_reader(monkeypatch):
    """Stock lizard lists no expression-bodied fun, so the comparison above is
    against lizard's reader, not crapkit's."""
    assert _stock_ccn(monkeypatch, "app/A.kt", "fun one(a: Int) = if (a > 0) 1 else 0\n") == []


def test_a_kts_script_reads_the_same_as_a_kt_file():
    (kt,) = analyze_source("app/Grade.kt", BLOCK)
    (kts,) = analyze_source("app/grade.kts", BLOCK)

    assert (kts.ccn_std, kts.ccn, kts.cognitive) == (kt.ccn_std, kt.ccn, kt.cognitive)


def test_one_added_if_raises_ccn_by_exactly_one():
    (before,) = analyze_source("app/Grade.kt", BLOCK)
    added = BLOCK.replace('    return "C"\n', '    if (bonus) {\n        return "D"\n    }\n'
                          '    return "C"\n')
    (after,) = analyze_source("app/Grade.kt", added)

    assert (after.ccn_std - before.ccn_std, after.ccn - before.ccn) == (1, 1)


WHEN = """fun pick(a: Int): Int {
    when (a) {
        1 -> return 10
        2 -> return 20
        else -> return 0
    }
}
"""


def test_a_when_counts_each_arm_in_ccn_and_once_in_cognitive():
    """Two arms and an else: ccn 3 per arm, where Java's switch counts once in
    ccn_mod; cognitive +1 for the when."""
    (record,) = analyze_source("app/Pick.kt", WHEN)

    assert (record.ccn_std, record.ccn_mod, record.ccn, record.cognitive) == (3, 3, 3, 1)


# Probe Equivalence.kt against Java's: the columns the reading sets. start, end
# and nloc follow each file's layout, and the long name follows each reader's
# own spelling (`fourDeep a : Boolean , ...` against `Equivalence::fourDeep( ...)`).
READING = ("ccn_std", "ccn_mod", "ccn", "cognitive", "nesting", "params")


def _readings(rel: str) -> dict[str, tuple]:
    records = analyze_source(f"src/{Path(rel).name}", _probe(rel))
    return {analyze.bare_name(record.long_name).split("::")[-1]:
            tuple(getattr(record, column) for column in READING) for record in records}


def test_the_equivalence_probe_reads_what_java_reads():
    kotlin = _readings("kt/Equivalence.kt")

    assert kotlin == _readings("java/Equivalence.java")
    assert sorted(kotlin) == ["flatSeven", "fourDeep", "nestedLoops", "straight"]


# --- the three shapes lizardkotlin corrects --------------------------------------

def test_an_expression_bodied_fun_gets_its_row_and_its_hand_ccn():
    """sign: if + else if = 3; the generic pick: if = 2; the extension function
    Int.signOf: two when arms = 3."""
    records = analyze_source("app/GapExpressionFun.kt", _probe("kt/GapExpressionFun.kt"))

    assert [(analyze.bare_name(record.long_name).split(" ")[0], record.ccn_std)
            for record in records] == [("sign", 3), ("pick", 2), ("Int.signOf", 3)]


def test_each_getter_is_named_after_its_property_and_no_twin_note_prints(capsys):
    records = analyze_source("app/GapGetters.kt", _probe("kt/GapGetters.kt"))
    err = capsys.readouterr().err

    assert [record.long_name for record in records] == ["first", "second"]
    assert "more than once" not in err


def test_an_expression_bodied_getter_ends_on_its_own_line():
    """`val first: Int get() = if ...` sits on line 6; the block getter spans 9-14."""
    records = analyze_source("app/GapGetters.kt", _probe("kt/GapGetters.kt"), note=False)

    assert [(record.start, record.end, record.ccn_std) for record in records] == [
        (6, 6, 2), (9, 14, 2)]


# --- a repo: the onboarding walkthrough and the opt-in -------------------------

MAIN_KT = """package com.example

class Main {
    fun route(code: Int, force: Boolean): String {
        if (code == 1) {
            return "one"
        }
        if (code == 2 && force) {
            return "two"
        }
        return ""
    }
}
"""
GRADLE = """plugins {
    id("com.android.application")
}

fun flavor(debug: Boolean): String {
    if (debug) {
        return "dev"
    }
    return "prod"
}
"""


def _android_repo(root: Path) -> Path:
    files = {"settings.gradle.kts": 'rootProject.name = "demo"\n', "build.gradle.kts": GRADLE,
             "app/build.gradle.kts": GRADLE, "app/src/main/kotlin/com/example/Main.kt": MAIN_KT,
             ".gitignore": GITIGNORE}
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    git(root, "init", "-q")
    commit_all(root, "init")
    return root


def test_an_android_shaped_repo_starts_clean_and_scores_no_build_script(tmp_path, capsys):
    """init writes a kotlin scope over app/ and the gradle glob; doctor, coverage,
    seed and verify exit 0; only Main.route is scored."""
    repo = _android_repo(tmp_path / "repo")
    codes = [main(["init", "--repo", str(repo)])]
    config = (repo / "crapkit.toml").read_text(encoding="utf-8")
    codes += [main(["doctor", "--repo", str(repo)]), main(["coverage", "--repo", str(repo)]),
              main(["ratchet", "seed", "--repo", str(repo)])]
    commit_all(repo, "adopt crapkit")
    codes.append(main(["verify", "--repo", str(repo)]))
    capsys.readouterr()

    assert codes == [0, 0, 0, 0, 0]
    assert '"**/*.gradle.kts"' in config
    assert [scope.languages for scope in load_config_text(config).scopes] == [("kotlin",)]
    assert main(["inventory", "--json", "--repo", str(repo)]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert (summary["files"], summary["functions"]) == (1, 1)


PY_TOML = ('[crapkit]\ntarget = 6\n\n[[scope]]\nname = "src"\npaths = ["src"]\n'
           'languages = ["python"]\ncoverage_optional = true\n')
# Each function holds six ifs (ccn 7), over the worklist floor, so a row a
# language crapkit should not score would show.
SIX = ["a == 1", "a == 2", "a == 3", "a == 4", "a == 5", "a == 6"]
PY_SOURCE = ("def route(a):\n" + "".join(f"    if {c}:\n        return 1\n" for c in SIX)
             + "    return 0\n\n\ndef g(b):\n    return b\n")
ROUTE_KT = ("fun route(a: Int): Int {\n"
            + "".join(f"    if ({c}) {{\n        return 1\n    }}\n" for c in SIX)
            + "    return 0\n}\n")
ROUTE_CS = ("public class R\n{\n    int Route(int a)\n    {\n"
            + "".join(f"        if ({c})\n        {{\n            return 1;\n        }}\n"
                      for c in SIX)
            + "        return 0;\n    }\n}\n")
OTHERS = {"src/Route.kt": ROUTE_KT, "src/route.kts": ROUTE_KT, "src/Route.cs": ROUTE_CS}


def _python_repo(root: Path, others: dict[str, str]) -> Path:
    files = {"crapkit.toml": PY_TOML, ".gitignore": GITIGNORE, "src/mod.py": PY_SOURCE, **others}
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    git(root, "init", "-q")
    commit_all(root, "init")
    return root


def _scored(repo: Path, capsys) -> tuple[int, list[str]]:
    assert main(["coverage", "--json", "--repo", str(repo)]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert main(["worklist", "--json", "--repo", str(repo)]) == 0
    paths = [row["path"] for row in json.loads(capsys.readouterr().out)["active"]]
    return summary["functions"], paths


def test_a_python_only_config_scores_no_kotlin_or_csharp_file(tmp_path, capsys):
    """Opt-in per scope: the .kt, .kts and .cs files change nothing until a scope
    lists their language."""
    mixed = _scored(_python_repo(tmp_path / "mixed", OTHERS), capsys)
    alone = _scored(_python_repo(tmp_path / "alone", {}), capsys)

    assert mixed == alone == (2, ["src/mod.py"])


KT_TOML = ('[crapkit]\ntarget = 6\n\n[[scope]]\nname = "app"\npaths = ["app"]\n'
           'languages = ["kotlin"]\ncoverage_optional = true\n')
# A repo in expression style: grade's when holds six arms (ccn 7, over target).
ARMS = ["score > 90 -> \"A\"", "score > 80 -> \"B\"", "score > 70 -> \"C\"",
        "score > 60 -> \"D\"", "score > 50 -> \"E\"", "score > 40 -> \"F\""]
GRADE_KT = ("fun grade(score: Int) = when {\n" + "".join(f"    {arm}\n" for arm in ARMS)
            + "    else -> \"G\"\n}\n\nfun passed(score: Int) = score > 50\n")


def test_next_item_names_a_one_line_function_and_the_gate_judges_an_edit_to_it(tmp_path, capsys):
    """The walkthrough on a Kotlin repo written in expression style: next-item names
    grade, and once seeded, an edit that adds a when arm fails the gate on grade."""
    repo = _python_repo(tmp_path / "repo", {"crapkit.toml": KT_TOML, "app/Grade.kt": GRADE_KT})
    (repo / "src" / "mod.py").unlink()
    commit_all(repo, "kotlin only")
    assert main(["coverage", "--repo", str(repo)]) == 0
    capsys.readouterr()
    assert main(["next-item", "--repo", str(repo)]) == 0
    named = json.loads(capsys.readouterr().out)
    assert main(["ratchet", "seed", "--repo", str(repo)]) == 0
    commit_all(repo, "adopt crapkit")
    edited = GRADE_KT.replace("    else", "    score > 30 -> \"H\"\n    else")
    (repo / "app" / "Grade.kt").write_text(edited, encoding="utf-8", newline="\n")
    git(repo, "add", "-A")
    capsys.readouterr()

    gate = main(["rescore", "app/Grade.kt", "--gate", "--json", "--repo", str(repo)])
    verdict = json.loads(capsys.readouterr().out)["gate"]

    assert named["item"]["function"].startswith("grade")
    assert (gate, verdict["ok"]) == (6, False)
    assert [breach["function"].split(" ")[0] for breach in verdict["breaches"]] == ["grade"]


# --- the measurements kotlin does not take yet ----------------------------------

def test_mutate_refuses_kotlin_by_name():
    assert "List<Int>" in mutate.UNMUTABLE["kotlin"]


def test_kotlin_enters_at_the_first_analysis_number():
    assert analyze.ANALYSIS_VERSIONS["kotlin"] == analyze.FIRST_ANALYSIS_VERSION


@pytest.mark.parametrize("suffix", [".kt", ".kts"])
def test_the_hook_screen_reads_kotlin_suffixes_from_the_map(suffix):
    from crapkit.cli.claude_hook import _suffixes

    assert suffix in _suffixes()
