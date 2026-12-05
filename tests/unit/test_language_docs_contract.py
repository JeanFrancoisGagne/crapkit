"""Every page and file that lists crapkit's languages agrees with the extension map.

`languages.LANGUAGE_EXTENSIONS` is the one list. The README, the configuration
page, the editor schema, the handbook, the language-request template, the
marketplace entry and the `_pygdefer` docstring each repeat some of it: the
labels, the suffixes, the display names or the count. Each check here asks for
the same set as the map, not a subset, so a stale extra entry fails as surely as
a missing one, and each failure names the file and the entry to add or remove.

Only the language and extension columns are read. The coverage column of the
README and handbook tables belongs to the coverage readers and their own tests.
"""
import json
import re
from pathlib import Path

from crapkit.config import SUPPORTED_LANGUAGES
from crapkit.languages import LANGUAGE_EXTENSIONS

ROOT = Path(__file__).resolve().parent.parent.parent

# The names a reader sees where a page names a language in prose. One label can
# carry two: the cpp group is written "C and C++".
DISPLAY_NAMES = {"typescript": ("TypeScript",), "tsx": ("TSX",), "javascript": ("JavaScript",),
                 "python": ("Python",), "swift": ("Swift",), "go": ("Go",), "rust": ("Rust",),
                 "shell": ("shell",), "cpp": ("C", "C++"), "objectivec": ("Objective-C",),
                 "vue": ("Vue",), "java": ("Java",), "zig": ("Zig",),
                 "powershell": ("PowerShell",), "csharp": ("C#",), "php": ("PHP",),
                 "kotlin": ("Kotlin",), "ruby": ("Ruby",), "lua": ("Lua",),
                 "scala": ("Scala",)}
LANGUAGE_OF_NAME = {name: language for language, names in DISPLAY_NAMES.items() for name in names}

_ONES = ("zero one two three four five six seven eight nine ten eleven twelve thirteen "
         "fourteen fifteen sixteen seventeen eighteen nineteen").split()
_TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()


def _spelled(n: int) -> str:
    """The English word for 0 to 99, as a page writes a count."""
    if n < 20:
        return _ONES[n]
    tens, ones = divmod(n, 10)
    return _TENS[tens - 2] + (f"-{_ONES[ones]}" if ones else "")


_NUMBER_WORDS = {_spelled(n): n for n in range(100)}
_COUNT = re.compile(r"\b(\d+|[a-z]+(?:-[a-z]+)?)\s+languages\b", re.I)


def _doc(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _difference(where: str, found, expected) -> list[str]:
    """One line per entry `where` lacks or holds beyond `expected`."""
    found, expected = set(found), set(expected)
    return ([f"{where}: add {entry}" for entry in sorted(expected - found)]
            + [f"{where}: remove {entry}" for entry in sorted(found - expected)])


def _extension_problems(where: str, rows: dict[str, list[str]]) -> list[str]:
    """Labels against the map's keys, then each shared label's suffixes against its own."""
    problems = _difference(f"{where} languages", rows, LANGUAGE_EXTENSIONS)
    for language in sorted(set(rows) & set(LANGUAGE_EXTENSIONS)):
        problems += _difference(f"{where} {language}", rows[language],
                                LANGUAGE_EXTENSIONS[language])
    return problems


def _count_problems(where: str, text: str) -> list[str]:
    """Every "N languages" in `text` says the map's count, in digits or as the word."""
    n = len(SUPPORTED_LANGUAGES)
    counts = [m for m in _COUNT.finditer(text)
              if m[1].isdigit() or m[1].lower() in _NUMBER_WORDS]
    if not counts:
        return [f"{where}: state the count, {n} languages ({_spelled(n)})"]
    return [f"{where}: '{m[0]}' should count {n} languages ({_spelled(n)})" for m in counts
            if m[1] != str(n) and m[1].lower() != _spelled(n)]


def _name_problems(where: str, phrase: str) -> list[str]:
    """A prose list of display names ("Python, Go, C and C++") against the map."""
    names = [name for name in re.split(r",\s*|\s+and\s+", " ".join(phrase.split())) if name]
    expected = {name for language in LANGUAGE_EXTENSIONS for name in DISPLAY_NAMES.get(language, ())}
    unnamed = [f"{where}: give {language} a display name in DISPLAY_NAMES"
               for language in sorted(set(LANGUAGE_EXTENSIONS) - set(DISPLAY_NAMES))]
    return unnamed + _difference(where, names, expected)


def _between(text: str, start: str, end: str) -> str:
    return text.split(start, 1)[1].split(end, 1)[0]


def _ticked(cell: str) -> list[str]:
    return re.findall(r"`([^`]+)`", cell)


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _table_lines(block: str) -> list[list[str]]:
    """The first Markdown table's body rows as cells: header and rule lines left out."""
    lines = block.split("\n|", 1)[1].split("\n\n", 1)[0].splitlines()
    return [_cells(line) for line in lines[2:]]


# --- README.md ------------------------------------------------------------------------

def _readme_rows(section: str) -> dict[str, list[str]]:
    """The Languages table as {label: [suffix, ...]}; a row whose names no label owns keys on them."""
    rows = {}
    for cells in _table_lines(section):
        owners = {LANGUAGE_OF_NAME.get(name, name) for name in cells[0].split(" and ")}
        rows[owners.pop() if len(owners) == 1 else cells[0]] = _ticked(cells[1])
    return rows


def readme_problems(text: str) -> list[str]:
    section = _between(text, "\n## Languages\n", "\n## ")
    intro = re.search(r"It reads\s+(.*?)\s+through \[lizard\]", text, re.S)[1]
    return (_extension_problems("README.md Languages table", _readme_rows(section))
            + _count_problems("README.md Languages section", section)
            + _name_problems("README.md intro", intro))


def test_the_readme_lists_exactly_the_mapped_languages():
    assert readme_problems(_doc("README.md")) == []


# --- docs/configuration.md --------------------------------------------------------------

def configuration_problems(text: str) -> list[str]:
    section = _between(text, "\n## `[[scope]]`\n", "\n### ")
    key_row = next(line for line in section.splitlines() if line.startswith("| `languages` |"))
    enum = _ticked(_between(_cells(key_row)[4], "One or more of ", ". "))
    table = section.split("Extensions per language:", 1)[1]
    rows = {_ticked(cells[0])[0]: _ticked(cells[1]) for cells in _table_lines(table)}
    return (_difference("docs/configuration.md `languages` cell", enum, LANGUAGE_EXTENSIONS)
            + _extension_problems("docs/configuration.md extensions table", rows)
            + _count_problems("docs/configuration.md [[scope]] section",
                              _between(section, "\n| `notes` |", "Extensions per language:")))


def test_the_configuration_page_lists_exactly_the_mapped_languages():
    assert configuration_problems(_doc("docs/configuration.md")) == []


# --- crapkit.schema.json ------------------------------------------------------------------

def schema_problems(text: str) -> list[str]:
    scope = json.loads(text)["properties"]["scope"]["items"]["properties"]
    return _difference("crapkit.schema.json scope languages enum",
                       scope["languages"]["items"]["enum"], LANGUAGE_EXTENSIONS)


def test_the_schema_enum_is_exactly_the_mapped_languages():
    assert schema_problems(_doc("crapkit.schema.json")) == []


# --- docs/handbook.html -------------------------------------------------------------------

_ROW = re.compile(r"<tr>(.*?)</tr>", re.S)
_CELL = re.compile(r"<t[dh][^>]*>(.*?)</t[dh]>", re.S)


def _tagless(html: str) -> str:
    return re.sub(r"<[^>]+>", "", html)


def _admitted_rows(table: str) -> dict[str, list[str]]:
    """The language table's admitted rows as {label: [suffix, ...]}.

    A row marked "not admitted" names a language no scope can declare yet, and
    the handbook keeps it on purpose (test_polyglot_constants holds it marked).
    """
    rows = {}
    for row in _ROW.findall(table):
        cells = [_tagless(cell).strip() for cell in _CELL.findall(row)]
        if cells[0] != "Language" and "not admitted" not in cells[2]:
            rows[cells[0]] = cells[1].split()
    return rows


def handbook_problems(text: str) -> list[str]:
    standfirst = _tagless(_between(text, 'class="standfirst">', "</p>"))
    names = standfirst.split(". ", 1)[0].split(" for ", 1)[1]
    table = _between(text, '<table id="languages">', "</table>")
    lede = _tagless(_between(text, '<h2 id="language-support">', '<table id="languages">'))
    return (_name_problems("docs/handbook.html standfirst", names)
            + _extension_problems('docs/handbook.html <table id="languages">',
                                  _admitted_rows(table))
            + _count_problems("docs/handbook.html section 03", lede))


def test_the_handbook_lists_exactly_the_mapped_languages():
    assert handbook_problems(_doc("docs/handbook.html")) == []


# --- .github/ISSUE_TEMPLATE/language_request.yml -------------------------------------------

TEMPLATE = ".github/ISSUE_TEMPLATE/language_request.yml"


def template_problems(text: str) -> list[str]:
    listed = re.search(r"languages today:\s+(.*?)\.\n", text, re.S)[1]
    placeholder = re.search(r"id: language\n(?:\s+\S.*\n)*?\s+placeholder: (\S+)", text)[1]
    taken = ([f"{TEMPLATE} language placeholder: {placeholder} is already read; "
              "name a language the map lacks"] if placeholder in LANGUAGE_EXTENSIONS else [])
    return (_difference(f"{TEMPLATE} list", re.split(r",\s*", " ".join(listed.split())),
                        LANGUAGE_EXTENSIONS)
            + _count_problems(TEMPLATE, text) + taken)


def test_the_language_request_template_lists_exactly_the_mapped_languages():
    assert template_problems(_doc(TEMPLATE)) == []


# --- .claude-plugin/marketplace.json --------------------------------------------------------

def marketplace_problems(text: str) -> list[str]:
    return _count_problems(".claude-plugin/marketplace.json description",
                           json.loads(text)["description"])


def test_the_marketplace_description_counts_the_mapped_languages():
    assert marketplace_problems(_doc(".claude-plugin/marketplace.json")) == []


# --- src/crapkit/_pygdefer.py ---------------------------------------------------------------

PYGDEFER = "src/crapkit/_pygdefer.py"


def pygdefer_problems(text: str) -> list[str]:
    """The docstring's list is the argument for stubbing pygments: Erlang is safe
    to stub only while no scope can name it, so the list must be the whole set."""
    docstring = text.split('"""', 2)[1]
    listed = re.search(r"languages \(([^)]*)\)", docstring)[1]
    return (_difference(f"{PYGDEFER} docstring list", re.split(r",\s*", " ".join(listed.split())),
                        LANGUAGE_EXTENSIONS)
            + _count_problems(f"{PYGDEFER} docstring", docstring))


def test_the_pygments_deferral_note_lists_exactly_the_mapped_languages():
    assert pygdefer_problems(_doc(PYGDEFER)) == []


# --- each check fails on a planted wrong value, naming the file and the entry --------------

def test_a_suffix_dropped_from_the_readme_table_is_named():
    text = _doc("README.md").replace("| `.js` `.jsx` `.mjs` `.cjs` |", "| `.js` `.jsx` `.cjs` |")

    assert readme_problems(text) == ["README.md Languages table javascript: add .mjs"]


def test_a_language_added_to_the_template_list_alone_is_named():
    text = _doc(TEMPLATE).replace("scala.\n", "scala, erlang.\n")

    assert template_problems(text) == [f"{TEMPLATE} list: remove erlang"]


def test_a_wrong_count_in_the_marketplace_description_is_named():
    n = len(SUPPORTED_LANGUAGES)
    text = _doc(".claude-plugin/marketplace.json").replace(f"{n} languages", f"{n + 1} languages")

    assert marketplace_problems(text) == [
        f".claude-plugin/marketplace.json description: '{n + 1} languages' should count "
        f"{n} languages ({_spelled(n)})"]


def test_a_language_dropped_from_the_pygdefer_docstring_is_named():
    text = _doc(PYGDEFER).replace(", zig, csharp, php,", ", csharp, php,")

    assert pygdefer_problems(text) == [f"{PYGDEFER} docstring list: add zig"]


def test_a_language_added_to_the_schema_enum_alone_is_named():
    schema = json.loads(_doc("crapkit.schema.json"))
    schema["properties"]["scope"]["items"]["properties"]["languages"]["items"]["enum"].append("erlang")

    assert schema_problems(json.dumps(schema)) == [
        "crapkit.schema.json scope languages enum: remove erlang"]


def test_a_spelled_count_is_read_as_the_word_and_a_wrong_word_is_named():
    n = len(SUPPORTED_LANGUAGES)

    assert _count_problems("page", f"{_spelled(n).capitalize()} languages, two parsers.") == []
    assert _count_problems("page", f"{_spelled(n + 1)} languages") == [
        f"page: '{_spelled(n + 1)} languages' should count {n} languages ({_spelled(n)})"]
    assert _count_problems("page", "many languages") == [
        f"page: state the count, {n} languages ({_spelled(n)})"]


def test_the_count_word_spells_compound_numbers_with_a_hyphen():
    assert [_spelled(n) for n in (14, 20, 21, 99)] == ["fourteen", "twenty", "twenty-one",
                                                       "ninety-nine"]


def test_a_display_name_missing_from_a_prose_list_is_named():
    assert _name_problems("README.md intro", "Python, TypeScript") == [
        f"README.md intro: add {name}"
        for name in sorted(set(LANGUAGE_OF_NAME) - {"Python", "TypeScript"})]


# --- CONTRIBUTING.md's "Adding a language" -------------------------------------------------

def _guide() -> str:
    text = _doc("CONTRIBUTING.md")
    return " ".join(_between(text, "\n## Adding a language\n", "\n## ").split())


def test_the_guide_adds_a_language_at_the_shared_first_number_and_raises_none():
    """A new language moves no existing function, so it enters the per-language
    table at the start value every language shares and bumps nothing."""
    from crapkit import analyze

    guide = _guide()

    assert set(analyze.ANALYSIS_VERSIONS) == set(LANGUAGE_EXTENSIONS)
    assert ("Add the language to `analyze.ANALYSIS_VERSIONS` at `FIRST_ANALYSIS_VERSION`, "
            "the start value every language shares, and raise no number") in guide
    assert "Bump `ANALYSIS_VERSION`" not in guide


def test_the_guide_refuses_mutation_for_a_new_language_until_its_table_is_checked():
    from crapkit import mutate

    guide = _guide()

    assert {"shell", "powershell"} <= set(mutate.UNMUTABLE)
    assert ("A new language goes in `mutate.UNMUTABLE`, with the reason a user reads, until its "
            "operator table has three independent checks.") in guide
    assert "needs nothing unless the language spells its operators differently" not in guide


def test_the_guide_sends_a_contributor_to_this_contract():
    guide = _guide()

    assert ("`tests/unit/test_language_docs_contract.py` holds each of those lists and counts "
            "to `languages.LANGUAGE_EXTENSIONS`, and each failure names the file and the "
            "entry to add.") in guide
    assert "`DISPLAY_NAMES`" in guide and "DISPLAY_NAMES = {" in _doc(
        "tests/unit/test_language_docs_contract.py")
