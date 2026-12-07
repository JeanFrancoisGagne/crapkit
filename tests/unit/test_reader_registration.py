"""The reader registrations, together, in one process.

Wave 2 admitted six languages across two lines of work, and they meet here:
`analyze` imports three reader modules, two of which rebind
`lizard_languages.languages` and one of which rebinds a class name in the same
module. Each module's own tests prove its reader alone; nothing proved the
chain, and a wrapper chain is exactly the shape that works one at a time and
breaks when a second one wraps it. Measured on two stand-in readers: with the
stamp-based guard the shell reader shipped with, each module stamping its own
name, one repeat call each leaves `[A, B, A, B]` on the list — a stamp answers
only for the OUTERMOST wrapper, and the module that registered first cannot see
its own. Both readers now ask the list whether it already carries them, which is
what these tests hold them to. lizardclike later rebound two more class names,
CLikeReader and ObjCReader, the way the Rust reader rebinds its own, and
lizardjava a third, JavaReader.

The chain also has to survive a spawned process, since `analyze_jobs` pools
past 16 files and a Windows child re-imports everything. That is asserted from
a real subprocess rather than from this one, which has already imported
everything by the time it runs.
"""
import subprocess
import sys

import lizard
import pytest

from crapkit import __version__, analyze, lizardclike, lizardjava
from crapkit.lizardclike import register as register_clike
from crapkit.lizardcsharp import CorrectedCSharpReader
from crapkit.lizardcsharp import register as register_csharp
from crapkit.lizardgolike import CorrectedGoReader, CorrectedZigReader
from crapkit.lizardgolike import register as register_golike
from crapkit.lizardjava import register as register_java
from crapkit.lizardkotlin import CorrectedKotlinReader
from crapkit.lizardkotlin import register as register_kotlin
from crapkit.lizardlua import CorrectedLuaReader
from crapkit.lizardlua import register as register_lua
from crapkit.lizardpowershell import PowerShellReader
from crapkit.lizardpowershell import register as register_powershell
from crapkit.lizardruby import CorrectedRubyReader
from crapkit.lizardruby import register as register_ruby
from crapkit.lizardrust import CorrectedRustReader
from crapkit.lizardrust import register as register_rust
from crapkit.lizardshell import ShellReader
from crapkit.lizardshell import register as register_shell
from crapkit.lizardswift import CorrectedSwiftReader
from crapkit.lizardswift import register as register_swift
from crapkit.universe import LANGUAGE_EXTENSIONS

# The suffix each crapkit-owned reader must answer to, and the reader itself.
CRAPKIT_READERS = {".rs": CorrectedRustReader, ".sh": ShellReader, ".bash": ShellReader,
                   ".ps1": PowerShellReader, ".psm1": PowerShellReader,
                   ".go": CorrectedGoReader, ".zig": CorrectedZigReader,
                   ".c": lizardclike.CLikeReader, ".cpp": lizardclike.CLikeReader,
                   ".h": lizardclike.CLikeReader, ".hh": lizardclike.CLikeReader,
                   ".hxx": lizardclike.CLikeReader, ".ipp": lizardclike.CLikeReader,
                   ".m": lizardclike.ObjCReader,
                   ".mm": lizardclike.ObjCReader, ".java": lizardjava.JavaReader,
                   ".swift": CorrectedSwiftReader, ".kt": CorrectedKotlinReader,
                   ".kts": CorrectedKotlinReader, ".rb": CorrectedRubyReader,
                   ".lua": CorrectedLuaReader, ".cs": CorrectedCSharpReader}


def _get_reader_for(name: str):
    """crapkit's resolver, the one analyze installs where lizard's FileAnalyzer
    looks (`get_reader_for(filename) or CLikeReader`)."""
    return lizard.get_reader_for(name)


@pytest.mark.parametrize("suffix,reader", sorted(CRAPKIT_READERS.items()))
def test_every_crapkit_reader_resolves_with_the_other_two_registered(suffix, reader):
    """Importing `crapkit.analyze` is the whole registration story, and it has
    to hold for all three at once: the module scope that runs it is the one a
    pool child imports."""
    assert _get_reader_for(f"probe{suffix}") is reader


def test_registering_all_ten_again_in_any_order_appends_nothing():
    """Idempotency has to be a property of the LIST, not of the function each
    module installed. Reverse order because that is the order a consumer
    importing the modules directly can produce, and each guard has to answer for
    a list some other module has since wrapped."""
    from lizard_languages import languages

    before = languages()

    for _ in range(2):
        register_golike()
        register_java()
        register_clike()
        register_powershell()
        register_shell()
        register_rust()
        register_swift()
        register_kotlin()
        register_ruby()
        register_lua()
        register_csharp()

    assert languages() == before


def test_no_two_admitted_languages_claim_the_same_extension():
    """Scope assignment takes the first scope whose path AND extension match, so
    two labels sharing a suffix would make the winner depend on declaration
    order in someone's crapkit.toml."""
    claims: dict[str, list[str]] = {}
    for language, extensions in LANGUAGE_EXTENSIONS.items():
        for extension in extensions:
            claims.setdefault(extension, []).append(language)

    assert {ext: langs for ext, langs in claims.items() if len(langs) > 1} == {}


def _undeclared_admitted() -> list[str]:
    """Each admitted suffix crapkit's resolver answers with no reader that declares
    it: neither in the reader's own `ext` nor as its `analyze._SUFFIX_READERS` entry."""
    admitted = sorted({e for exts in LANGUAGE_EXTENSIONS.values() for e in exts})
    return [suffix for suffix in admitted
            if not _declares(_get_reader_for(f"probe{suffix}"), suffix)]


def _declares(reader, suffix: str) -> bool:
    return reader is not None and (suffix[1:] in reader.ext
                                   or analyze._SUFFIX_READERS.get(suffix) is reader)


def test_every_admitted_suffix_resolves_to_a_reader_that_declares_it():
    """lizard answers an undeclared suffix with CLikeReader rather than with a
    failure, so an admitted suffix nothing declares would score C-shaped numbers
    and look fine. Each suffix rests on a mapping someone wrote down: a lizard
    reader's `ext`, or a crapkit table entry tested like a reader."""
    assert _undeclared_admitted() == []


def test_a_suffix_only_the_fallback_reads_fails_the_resolver_check(monkeypatch):
    """The check above, shown to bite: `.zz` admitted with no mapping is read by
    lizard's fallback, and the check names it until a table entry declares it."""
    monkeypatch.setitem(LANGUAGE_EXTENSIONS, "cpp", (*LANGUAGE_EXTENSIONS["cpp"], ".zz"))

    assert analyze.analyze_source("src/a.zz", "int f(int x) { if (x) return 1; return 0; }")
    assert _undeclared_admitted() == [".zz"]

    monkeypatch.setitem(analyze._SUFFIX_READERS, ".zz", lizardclike.CLikeReader)
    assert _undeclared_admitted() == []


# --- the suffix table ----------------------------------------------------------

def test_a_table_entry_resolves_its_suffix(monkeypatch):
    assert _get_reader_for("a.zz") is None

    monkeypatch.setitem(analyze._SUFFIX_READERS, ".zz", lizardclike.CLikeReader)

    assert _get_reader_for("a.zz") is lizardclike.CLikeReader
    assert _get_reader_for("src/a\nb.zz") is lizardclike.CLikeReader
    assert _get_reader_for("src/v1.2/a.zz") is lizardclike.CLikeReader


def test_the_table_answers_before_lizards_lookup(monkeypatch):
    monkeypatch.setitem(analyze._SUFFIX_READERS, ".rs", lizardclike.CLikeReader)

    assert _get_reader_for("a.rs") is lizardclike.CLikeReader
    assert _get_reader_for("a.go") is CorrectedGoReader


def test_the_table_lookup_lowercases_the_suffix(monkeypatch):
    """The rule `_extensions_for` follows; lizard's own regex ignores case too."""
    monkeypatch.setitem(analyze._SUFFIX_READERS, ".hh", lizardclike.CLikeReader)

    assert _get_reader_for("a.HH") is lizardclike.CLikeReader
    assert _get_reader_for("a.Hh") is lizardclike.CLikeReader


@pytest.mark.parametrize("path", ["Makefile", "src/Makefile", "src/.bashrc", ".rs",
                                  "dir.zz/Makefile", "a.z\nz"])
def test_a_path_with_no_suffix_or_a_dotfile_resolves_as_lizard_does(path, monkeypatch):
    """Only the text after the last dot is a suffix: a dotted folder names none."""
    monkeypatch.setitem(analyze._SUFFIX_READERS, ".zz", lizardclike.CLikeReader)

    assert _get_reader_for(path) is analyze._lizard_reader_for(path.replace("\n", "\ufffd"))


# Each admitted suffix's cache key with the table empty, measured on the tree
# before the table existed, less the language analysis numbers the key carries
# from cache=10 on (read live below). A reader correction that moves one updates
# its row.
ANALYSIS_KEYS = {
    ".bash": "crapkit.lizardshell.ShellReader:0:0:d",
    ".c": "crapkit.lizardclike.CLikeReader:0:0:d",
    ".cc": "crapkit.lizardclike.CLikeReader:0:0:d",
    ".cjs": "lizard_languages.javascript.JavaScriptReader:0:0:d",
    ".cpp": "crapkit.lizardclike.CLikeReader:0:0:d",
    ".cs": "crapkit.lizardcsharp.CorrectedCSharpReader:0:0:d",
    ".cts": "lizard_languages.typescript.TypeScriptReader:0:1:d",
    ".cxx": "crapkit.lizardclike.CLikeReader:0:0:d",
    ".go": "crapkit.lizardgolike.CorrectedGoReader:0:0:d",
    ".h": "crapkit.lizardclike.CLikeReader:0:0:d",
    ".hh": "crapkit.lizardclike.CLikeReader:0:0:d",
    ".hpp": "crapkit.lizardclike.CLikeReader:0:0:d",
    ".hxx": "crapkit.lizardclike.CLikeReader:0:0:d",
    ".ipp": "crapkit.lizardclike.CLikeReader:0:0:d",
    ".java": "crapkit.lizardjava.JavaReader:0:0:d",
    ".js": "lizard_languages.javascript.JavaScriptReader:0:0:d",
    ".jsx": "lizard_languages.tsx.TSXReader:0:0:d",
    ".m": "crapkit.lizardclike.ObjCReader:0:0:d",
    ".mjs": "lizard_languages.javascript.JavaScriptReader:0:0:d",
    ".mm": "crapkit.lizardclike.ObjCReader:0:0:d",
    ".mts": "lizard_languages.typescript.TypeScriptReader:0:1:d",
    ".kt": "crapkit.lizardkotlin.CorrectedKotlinReader:1:0:d",
    ".lua": "crapkit.lizardlua.CorrectedLuaReader:0:0:d",
    ".kts": "crapkit.lizardkotlin.CorrectedKotlinReader:1:0:d",
    ".php": "lizard_languages.php.PHPReader:0:0:d",
    ".ps1":"crapkit.lizardpowershell.PowerShellReader:0:0:d",
    ".psm1": "crapkit.lizardpowershell.PowerShellReader:0:0:d",
    ".py": "crapkit.lizardpython.PythonSignatureReader:0:0:d",
    ".rb": "crapkit.lizardruby.CorrectedRubyReader:0:0:d",
    ".rs": "crapkit.lizardrust.CorrectedRustReader:0:0:d",
    ".scala": "lizard_languages.scala.ScalaReader:0:0:d",
    ".sh": "crapkit.lizardshell.ShellReader:0:0:d",
    ".swift": "crapkit.lizardswift.CorrectedSwiftReader:1:0:d",
    ".ts": "lizard_languages.typescript.TypeScriptReader:0:1:d",
    ".tsx": "lizard_languages.tsx.TSXReader:0:1:d",
    ".vue": "lizard_languages.vue.VueReader:0:0:d",
    ".zig": "crapkit.lizardgolike.CorrectedZigReader:0:0:d",
}


@pytest.mark.parametrize("suffix,key", sorted(ANALYSIS_KEYS.items()))
def test_the_empty_table_keeps_each_admitted_suffix_cache_key(suffix, key):
    path = f"src/probe{suffix}"
    numbers = ",".join(f"{language}-analysis={number}"
                       for language, number in analyze.analysis_version_of(path))
    reader_part, digest = key.rsplit(":", 1)

    assert analyze._analysis_key(path, "d") == f"{reader_part}:{numbers}:{digest}"


def test_the_golden_keys_cover_every_admitted_suffix():
    assert sorted(ANALYSIS_KEYS) == sorted({e for exts in LANGUAGE_EXTENSIONS.values()
                                            for e in exts})


def test_the_table_adds_nothing_to_the_fingerprint():
    """The tree before the table wrote `cache=10` after these two versions (the
    per-language analysis numbers left the fingerprint for each cache key). The
    versions are read live so a bump elsewhere does not move this row; the table
    may add no part and may not move the cache number."""
    assert analyze.fingerprint() == f"crapkit={__version__};lizard={lizard.version};cache=10"


@pytest.mark.parametrize("extension", sorted({e for exts in LANGUAGE_EXTENSIONS.values()
                                              for e in exts}))
def test_a_draining_reader_gets_the_chain_that_survives_draining(extension):
    """`SwiftReplaceLabel.preprocess` returns a list where the other seven
    preprocessors yield, so any extension whose reader inherits it must take the
    second chain or every function in the file reads cognitive 0. Swift and
    Kotlin are the only two lizard ships; this is the check that fires the day a
    fifteenth language arrives on a third one."""
    from lizard_languages.swift import SwiftReplaceLabel

    reader = _get_reader_for(f"probe{extension}")
    drains = issubclass(reader, SwiftReplaceLabel)

    preprocessed = analyze._extensions_for(f"probe{extension}") is analyze._PREPROCESSED_EXTENSIONS
    assert drains == preprocessed


def test_a_spawned_child_importing_analyze_resolves_all_three():
    """A pool worker on Windows starts from a bare interpreter. This asserts the
    registrations and the suffix table ride the import rather than this process's
    history. A monkeypatch does not cross a spawn, so the child writes its own
    `.zz` entry: what it proves is that the resolver the import installed reads
    the module's table, where an entry analyze.py declares lives."""
    probe = ("import crapkit.analyze as a, lizard;"
             "from crapkit.lizardclike import CLikeReader;"
             "g = lizard.get_reader_for;"
             "print([g('p' + s).__module__ + '.' + g('p' + s).__name__"
             " for s in ('.rs', '.sh', '.ps1', '.go', '.zig', '.c', '.m', '.java', '.swift', '.kt',"
             " '.kts', '.rb', '.lua', '.cs')]);"
             "print('before', g('a.zz'));"
             "a._SUFFIX_READERS['.zz'] = CLikeReader;"
             "print('after', g('a.zz') is CLikeReader)")

    out = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True,
                         check=True).stdout

    assert ("['crapkit.lizardrust.CorrectedRustReader', 'crapkit.lizardshell.ShellReader', "
            "'crapkit.lizardpowershell.PowerShellReader', "
            "'crapkit.lizardgolike.CorrectedGoReader', 'crapkit.lizardgolike.CorrectedZigReader', "
            "'crapkit.lizardclike.CLikeReader', 'crapkit.lizardclike.ObjCReader', "
            "'crapkit.lizardjava.JavaReader', 'crapkit.lizardswift.CorrectedSwiftReader', "
            "'crapkit.lizardkotlin.CorrectedKotlinReader', "
            "'crapkit.lizardkotlin.CorrectedKotlinReader', "
            "'crapkit.lizardruby.CorrectedRubyReader', "
            "'crapkit.lizardlua.CorrectedLuaReader', "
            "'crapkit.lizardcsharp.CorrectedCSharpReader']") in out
    assert "before None" in out
    assert "after True" in out
