"""The first screen an evaluator reads, on GitHub and on PyPI, leads with plain CRAP.

README.md above its first `##` heading and pyproject.toml's description show the
formula before churn, offer three starts of one form (report only, `target = 30`,
the ratchet) and name churn once, as what orders the worklist. docs/first-run.md
gives each start as a crapkit.toml the loader accepts, and the handbook's section
01 opens with the same three.
"""
from __future__ import annotations

import re
import tomllib
from functools import lru_cache
from pathlib import Path

import pytest

from crapkit.config import load_config_text

ROOT = Path(__file__).resolve().parents[2]
BLOB = "https://github.com/JeanFrancoisGagne/crapkit/blob/main/"
FORMULA = "CRAP = ccn^2 * (1 - cov)^3 + ccn"
FIRST_RUN = "docs/first-run.md"
_LINK = re.compile(r"\]\(([^)\s]+)\)")
_HEADING = re.compile(r"^#{1,6} +(.+?)\s*$", re.M)
_NOT_IN_SLUG = re.compile(r"[^\w\- ]")
_FENCE = re.compile(r"^```(\w*)\n(.*?)^```", re.M | re.S)
_START = re.compile(r"^- \*\*[A-Z][^*]*\.\*\* \S")

# Each capability evaluators rebuilt by hand, by a phrase its first-screen line holds.
CAPABILITIES = (
    "Report only",
    "`target = 30`",
    "Python, TypeScript",
    "Vue single-file components",
    "closure and callback",
    "never N/A",
    "crashed or stale coverage run",
    "integration coverage both count",
    "Marks only fall",
    "against the merge base",
)


@lru_cache(maxsize=None)
def _doc(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def opening() -> str:
    """README.md above its first `##` heading: what GitHub and PyPI show first."""
    text = _doc("README.md")
    return text[:text.index("\n## ")]


def _sentences(text: str) -> list[str]:
    return re.split(r"(?<=[.!?])\s+", " ".join(text.split()))


def _anchors(rel: str) -> set[str]:
    """GitHub's anchor for each heading: lowered, punctuation dropped, spaces hyphenated."""
    return {_NOT_IN_SLUG.sub("", h.lower()).replace(" ", "-") for h in _HEADING.findall(_doc(rel))}


def _resolves(url: str) -> bool:
    """An in-page anchor of README, or a blob URL naming a file, and a heading on a page."""
    path, _, anchor = (f"README.md{url}" if url.startswith("#") else url.removeprefix(BLOB)).partition("#")
    if url.startswith("http") and not url.startswith(BLOB):
        return False
    if not (ROOT / path).is_file():
        return False
    return not anchor or not path.endswith(".md") or anchor in _anchors(path)


def _churn(text: str) -> bool:
    """Churn by name, or by what it measures: how often a file changes."""
    return "churn" in text.lower() or "how often" in text.lower()


def test_the_formula_comes_before_any_mention_of_churn():
    text = opening()

    assert FORMULA in text
    assert not _churn(text[:text.index(FORMULA)])


def test_churn_appears_once_and_only_as_what_orders_the_worklist():
    said = [s for s in _sentences(opening()) if _churn(s)]

    assert len(said) <= 1 and opening().lower().count("churn") <= 1, said
    assert all("order" in s.lower() for s in said), said


def test_the_three_starts_are_three_list_items_of_one_form():
    lines = opening().splitlines()
    first = next(i for i, line in enumerate(lines) if line.startswith("- **"))
    starts = lines[first:first + 3]

    assert all(_START.match(line) for line in starts), starts
    assert not lines[first + 3].startswith("- **"), "a fourth start"
    assert "report only" in starts[0].lower()
    assert "`target = 30`" in starts[1]
    assert "ratchet" in starts[2].lower()


def test_target_is_the_crap_ceiling_and_caps_ccn_at_n():
    text = " ".join(opening().split())

    assert "`target` is the CRAP ceiling" in text
    assert "A ceiling of N also caps ccn at N, because coverage can at best bring CRAP down to ccn" in text
    assert "complexity ceiling" not in text


def _item(phrase: str) -> str:
    """The one list item of the opening that holds phrase."""
    (line,) = [line for line in opening().splitlines() if line.startswith("- ") and phrase in line]
    return line


@pytest.mark.parametrize("phrase", CAPABILITIES)
def test_each_capability_line_links_to_the_page_that_shows_it(phrase):
    line = _item(phrase)
    links = _LINK.findall(line)

    assert links, f"no link on {line!r}"
    assert all(_resolves(url) for url in links), links


def test_the_link_check_refuses_a_heading_or_page_the_repo_lacks():
    """Guards the test above, which passes on a resolver that accepts everything."""
    assert _resolves("#the-github-action") and _resolves(f"{BLOB}docs/ratchet.md#seeding")
    assert not _resolves("#no-such-heading")
    assert not _resolves(f"{BLOB}docs/no-such-page.md")
    assert not _resolves(f"{BLOB}docs/ratchet.md#no-such-heading")


def test_the_languages_line_links_the_table_and_quotes_no_count():
    assert f"{BLOB}docs/configuration.md#scope" in _item("Python, TypeScript")
    assert not re.search(r"\b(?:\d+|thirteen|fourteen|fifteen)\s+(?:more\s+)?languages\b", opening(), re.I)


def test_the_pypi_summary_leads_with_crap_and_never_with_churn():
    description = tomllib.loads(_doc("pyproject.toml"))["project"]["description"]

    assert "CRAP" in description and description.index("CRAP") < description.index("gate")
    assert "churn" not in description.lower() and "how often" not in description.lower()
    assert len(_sentences(description)) == 1, description


def test_the_first_screen_and_the_configuration_reference_send_a_first_reader_to_first_run():
    paragraph = _doc("docs/configuration.md").split("\n\n")[1]

    assert f"]({BLOB}{FIRST_RUN})" in opening()
    assert "](first-run.md)" in paragraph


def _fences(rel: str) -> list[tuple[str, str]]:
    return _FENCE.findall(_doc(rel))


def test_first_run_gives_each_start_as_a_config_the_loader_accepts():
    fences = _fences(FIRST_RUN)
    configs = [load_config_text(text) for lang, text in fences if lang == "toml"]

    assert len(_doc(FIRST_RUN).splitlines()) < 120
    assert [cfg.target for cfg in configs] == [6, 30, 6]
    assert [lang for lang, _ in fences] == ["toml", "", "toml", "", "toml", ""]


def test_first_run_follows_each_config_with_the_commands_that_run_it():
    commands = [text for lang, text in _fences(FIRST_RUN) if lang == ""]

    assert "crapkit worklist" in commands[0]
    assert "crapkit verify" in commands[1]
    assert "crapkit ratchet seed" in commands[2]
    assert not any(line.startswith("$ ") for text in commands for line in text.splitlines())


def test_the_handbook_opens_section_01_with_the_three_starts():
    page = _doc("docs/handbook.html")
    section = page[page.index('<h2 id="intro"'):page.index("<h2", page.index('<h2 id="intro"') + 1)]
    before = section[:section.index("<ul>")]
    items = re.findall(r"<li>(.*?)</li>", section[section.index("<ul>"):section.index("</ul>")], re.S)

    assert before.count("<p") <= 1, "section 01 opens with something other than the starts"
    assert len(items) == 3
    assert "Report only" in items[0] and "<code>target = 30</code>" in items[1] and "ratchet" in items[2]
