"""`doctor`'s WARN for tracked files in a language no scope lists.

Such a file is scored by nothing and gated by nothing, and the scan never names
it: the universe only sees extensions a scope's languages claim. The WARN names
each extension with its count and first paths, and the languages to add.
"""
from crapkit.cli.admin import _doctor_unclaimed
from crapkit.config import load_config_text
from crapkit.doctor import Finding, unlisted_language_files

_OK = Finding("ok", "every tracked source file belongs to a scope")


def _cfg(languages: str = '"python"', globs: str = "") -> object:
    return load_config_text(f'[[scope]]\nname = "app"\npaths = ["app"]\nlanguages = [{languages}]\n'
                            f"\n[exclude]\nglobs = [{globs}]\n")


def _warning(tracked: list[str], cfg=None) -> str | None:
    found = unlisted_language_files(tracked, cfg or _cfg())
    assert all(f.level == "WARN" for f in found) and len(found) <= 1, found
    return found[0].text if found else None


def test_a_python_config_names_typescript_tsx_and_go_with_the_fix():
    text = _warning(["app/x.py", "web/a.ts", "web/b.tsx", "tools/g.go"])

    assert text == ("3 tracked file(s) are in a language no scope lists, so nothing scores them: "
                    ".ts 1 (web/a.ts), .tsx 1 (web/b.tsx), .go 1 (tools/g.go); add typescript, "
                    "tsx, go to a scope's languages = [...] (docs/configuration.md#scope)")
    assert text.isascii(), "a printed one-liner is ASCII"


def test_paths_the_scan_never_counts_are_not_named():
    """Test directories, dot-directories, [exclude] globs, init's default
    excludes and names that are not UTF-8 all leave the corpus elsewhere."""
    tracked = ["tests/a.ts", "web/__tests__/b.ts", ".github/c.ts", "gen/d.ts",
               "web/node_modules/dep/e.ts", "web/dist/f.ts", "web/g.test.ts", "web/h.config.ts",
               "web/caf\udce9.ts"]

    assert _warning(tracked, _cfg(globs='"gen/**"')) is None


def test_an_upper_case_extension_counts_under_its_lower_case_spelling():
    """lizard picks a reader by a case-blind suffix match, and the scan's
    extension rule follows it."""
    assert _warning(["WEB/A.TS"]) == (
        "1 tracked file(s) are in a language no scope lists, so nothing scores them: "
        ".ts 1 (WEB/A.TS); add typescript to a scope's languages = [...] "
        "(docs/configuration.md#scope)")


def test_a_listed_language_outside_every_scope_path_is_left_to_the_unclaimed_fail():
    assert _warning(["lib/y.py"]) is None


def test_an_extension_crapkit_does_not_measure_is_not_named():
    assert _warning(["src/a.erl", "src/b.f90", "README.md"]) is None


def test_seven_files_of_one_extension_name_five_and_count_the_rest():
    tracked = [f"g/{name}.go" for name in "abcdefg"]

    assert _warning(tracked).endswith(
        ": .go 7 (g/a.go, g/b.go, g/c.go, g/d.go, g/e.go and 2 more); add go to a scope's "
        "languages = [...] (docs/configuration.md#scope)")


def test_a_language_with_several_extensions_is_named_once_in_the_fix():
    text = _warning(["web/a.js", "web/b.mjs"], _cfg('"python", "typescript"'))

    assert text.endswith(": .js 1 (web/a.js), .mjs 1 (web/b.mjs); add javascript to a "
                         "scope's languages = [...] (docs/configuration.md#scope)")


def test_zero_such_files_and_zero_unclaimed_prints_the_ok_line():
    assert _warning(["app/x.py"]) is None
    assert _doctor_unclaimed((), ()) == [_OK]


def test_the_warning_replaces_the_ok_line_and_follows_the_unclaimed_fail():
    warn = unlisted_language_files(["web/a.ts"], _cfg())

    assert _doctor_unclaimed((), warn) == list(warn)
    found = _doctor_unclaimed(("lib/y.py",), warn)
    assert [f.level for f in found] == ["FAIL", "WARN"]
    assert "lib/y.py" in found[0].text and "lib/y.py" not in found[1].text
