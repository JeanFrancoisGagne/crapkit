"""docs/comparison.md covers the tools evaluators compare crapkit with.

Each tool row links the tool's own home or registry page and cites the page its
"ahead of crapkit" cell was read from; a GitHub link in a row stays inside that
tool's own repository, so no row names a repository that uses a tool. The page
holds one "Checked on" date, each family has an overlap section, every tool the
README's peer lists name has a row, and the crapkit row's claims link README
sections that exist.
"""
from __future__ import annotations

import re
from datetime import date
from functools import lru_cache
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PAGE = "docs/comparison.md"
_LINK = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+|\.\./README\.md#[^)\s]+)\)")
_HOME = re.compile(r"^\[([^\]]+)\]\((https?://[^)\s]+)\)$")
_GITHUB = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+)")
_HEADING = re.compile(r"^#{1,6} +(.+?)\s*$", re.M)
_NOT_IN_SLUG = re.compile(r"[^\w\- ]")
# A parenthesized list in prose; a link's target follows `]` and is no list.
_PAREN_LIST = re.compile(r"(?<!\])\(([^()]+)\)")

# The tools evaluators brought, by the repository or page each row links.
REQUIRED_HOMES = (
    "github.com/fallow-rs/fallow", "github.com/ChristianMurphy/pytest-crap",
    "github.com/KayhanB21/riskratchet", "github.com/fabian-barney/crap-typescript",
    "github.com/ahilke/js-crap-score", "github.com/sebassdc/crap4ts",
    "github.com/vabhzw17eg2qu4m9-bit/crap4py", "github.com/gabadi/crap4py",
    "github.com/unclebob/crapper", "github.com/minikin/cargo-crap", "crap4j.org",
    "github.com/unclebob/crap4java", "github.com/unclebob/crap4go", "github.com/padiazg/go-crap",
    "github.com/7Factor/crap4dotnet", "github.com/microsoft/crap4csharp",
    "github.com/ahernandez-developer/claude-crap", "codescene.com", "github.com/qltysh/qlty",
    "github.com/Bachmann1234/diff_cover", "codecov.io", "stryker-mutator.io", "pitest.org",
    "github.com/boxed/mutmut",
)
FAMILIES = ("CRAP scorers", "coverage gates", "mutation tools")


@lru_cache(maxsize=None)
def _doc(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip()[1:-1].split(" | ")]


def rows(text: str) -> list[list[str]]:
    """Every table row that names a tool by a link in its first cell."""
    return [_cells(line) for line in text.splitlines() if line.startswith("| [")]


def _tool_rows() -> list[list[str]]:
    return [row for row in rows(_doc(PAGE)) if _HOME.match(row[0])[1] != "crapkit"]


def _name(row: list[str]) -> str:
    return _HOME.match(row[0])[1]


def foreign_github_links(row: list[str]) -> list[str]:
    """GitHub repositories a row links other than the tool's own."""
    own = _GITHUB.search(_HOME.match(row[0])[2])
    return [repo for repo in _GITHUB.findall(" ".join(row)) if not own or repo != own[1]]


def _anchors(rel: str) -> frozenset[str]:
    """GitHub's anchor for each heading: lowered, punctuation dropped, spaces hyphenated."""
    return frozenset(_NOT_IN_SLUG.sub("", h.lower()).replace(" ", "-") for h in _HEADING.findall(_doc(rel)))


def peer_texts(readme: str) -> list[str]:
    """README's peer lists: from "next to" on, in each paragraph or table row
    that links docs/comparison.md."""
    found = []
    for block in readme.split("\n\n"):
        lines = [line for line in block.splitlines() if "docs/comparison.md" in line or not block.startswith("|")]
        text = " ".join(" ".join(lines).split())
        if "docs/comparison.md" in text and "next to" in text.lower():
            found.append(text[text.lower().index("next to"):])
    return found


def peer_names(text: str) -> set[str]:
    return {name for group in _PAREN_LIST.findall(text) for name in re.split(r",\s*|\s+and\s+", group) if name}


def test_every_tool_row_links_the_tools_own_home_or_registry_page():
    found = rows(_doc(PAGE))

    assert len(found) >= len(REQUIRED_HOMES) + 1
    assert [row[0] for row in found if not _HOME.match(row[0])] == []


@pytest.mark.parametrize("home", REQUIRED_HOMES)
def test_each_tool_evaluators_brought_has_a_row(home):
    assert [row for row in _tool_rows() if f"{home}" in _HOME.match(row[0])[2]], home


def test_each_ahead_of_crapkit_cell_cites_the_page_it_was_read_from():
    header = next(line for line in _doc(PAGE).splitlines() if line.startswith("| Tool |") and "Ahead" in line)

    assert _cells(header)[-1] == "Ahead of crapkit"
    assert [_name(row) for row in _tool_rows() if len(row) != 5 or not _LINK.search(row[-1])] == []


def test_no_row_links_a_repository_other_than_its_own_tool():
    assert {_name(row): foreign_github_links(row) for row in _tool_rows() if foreign_github_links(row)} == {}


def test_the_foreign_link_check_catches_a_repository_that_uses_the_tool():
    """Guards the test above, which passes on a check that finds nothing."""
    own = ["[t](https://github.com/o/t)", "x", "y", "z", "[README](https://github.com/o/t#readme)"]
    user = [*own[:-1], "adopted by [them](https://github.com/team/app/pull/3)"]

    assert foreign_github_links(own) == []
    assert foreign_github_links(user) == ["team/app"]


def test_the_page_holds_one_checked_on_date():
    (day,) = re.findall(r"Checked on (\d{4}-\d{2}-\d{2})", _doc(PAGE))

    assert date.fromisoformat(day)


@pytest.mark.parametrize("family", FAMILIES)
def test_each_family_has_its_overlap_section(family):
    headings = [h.lower() for h in _HEADING.findall(_doc(PAGE))]

    assert family.lower() in headings
    assert [h for h in headings if "overlap" in h and family.lower() in h], family


def test_every_tool_the_readme_peer_lists_name_has_a_row():
    texts = peer_texts(_doc("README.md"))
    named = {part for row in rows(_doc(PAGE)) for part in _HOME.match(row[0])[1].split(" / ")}

    assert len(texts) == 2, texts
    assert peer_names(texts[0]) == peer_names(texts[1])
    assert len(peer_names(texts[0])) >= 6
    assert peer_names(texts[0]) - named == set()
    assert [t for t in texts for family in (*FAMILIES, "Python and TypeScript") if family not in t] == []


def test_the_peer_parse_reads_lists_and_skips_link_targets():
    text = "Next to scorers (a, b-c and d) and gates (e): [docs/comparison.md](https://x/docs/comparison.md)."

    assert peer_texts(f"intro\n\n{text}\n\n| [p](q) | r |") == [text]
    assert peer_names(text) == {"a", "b-c", "d", "e"}


def test_the_crapkit_rows_claims_each_link_a_readme_section_that_resolves():
    (row,) = [row for row in rows(_doc(PAGE)) if _HOME.match(row[0])[1] == "crapkit"]
    claims = [claim for cell in row[1:] for claim in cell.split("; ")]
    targets = [url for claim in claims for _, url in _LINK.findall(claim)]

    assert len(claims) >= 4
    assert [claim for claim in claims if "../README.md#" not in claim] == []
    assert [url for url in targets if url.startswith("../README.md#")
            and url.split("#", 1)[1] not in _anchors("README.md")] == []


def test_crappers_flags_sit_beside_crapkits_own_routes():
    (row,) = [row for row in _tool_rows() if _name(row) == "crapper"]
    gates = row[2]
    routes = dict((text, url) for text, url in _LINK.findall(gates))

    assert all(flag in gates for flag in ("`--changed`", "`--threshold", "`--use-existing-coverage`"))
    assert routes == {"`crapkit verify`": "../README.md#what-the-verdict-line-covers",
                      "`crapkit score --fail-above N`": "../README.md#subcommands",
                      "`crapkit score --coverage FILE`": "../README.md#subcommands"}
    assert {url.split("#", 1)[1] for url in routes.values()} <= _anchors("README.md")


def test_the_page_calls_target_the_crap_ceiling():
    text = " ".join(_doc(PAGE).split())

    assert "`target`, the CRAP ceiling" in text
    assert re.findall(r"complexity ceiling|ccn ceiling", text, re.I) == []
