"""The pages, docstrings and test comments state the restored-mtime limit without promising a fix.

0.9.0 measured what reading every file costs and kept the stat check, with no
fix version. Every user page, docstring and test comment must state the limit
honestly and carry no sentence promising that 0.9.0 measures or closes it, or
saying the limit holds "until" hashing every file is measured. Released history
(CHANGELOG sections before 0.9.0 and docs/releases/) keeps its historical text.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

FORBIDDEN_PROMISES = (
    "measured in 0.9.0",
    "0.9.0 measures",
    "measured for 0.9.0",
    "until hashing every file is measured",
    "until the cost of hashing every file",
    "that cost is measured first",
)

SKIPPED_TESTS = frozenset({
    "tests/unit/test_stale_touch_pages_contract.py",
    "tests/unit/test_restored_mtime_limit_pages.py",
})


@lru_cache(maxsize=None)
def _page(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _prose(text: str) -> str:
    return " ".join(text.split())


def _section(text: str, heading: str) -> str:
    start = text.index(f"\n## {heading}")
    end = text.find("\n## ", start + 1)
    return text[start:end if end != -1 else None]


def _rel(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def _scanned_paths() -> list[Path]:
    direct = [ROOT / name for name in ("README.md", "AGENTS.md", "CONTEXT.md", "docs/handbook.html")]
    docs = sorted((ROOT / "docs").glob("*.md"))
    skills = sorted((ROOT / "plugin").rglob("SKILL.md"))
    sources = sorted((ROOT / "src" / "crapkit").rglob("*.py"))
    tests = [p for p in sorted((ROOT / "tests").rglob("*.py")) if _rel(p) not in SKIPPED_TESTS]
    return [*direct, *docs, *skills, *sources, *tests]


def _promise_hits(label: str, text: str) -> list[str]:
    folded = _prose(text).lower()
    return [f"{label}: {phrase!r}" for phrase in FORBIDDEN_PROMISES if phrase in folded]


def test_the_scan_covers_every_page_group_and_skips_release_history():
    scanned = {_rel(path) for path in _scanned_paths()}

    assert {
        "README.md",
        "AGENTS.md",
        "CONTEXT.md",
        "docs/handbook.html",
        "docs/lanes.md",
        "docs/upgrading.md",
        "plugin/skills/crapkit/SKILL.md",
        "src/crapkit/lane_sources.py",
        "src/crapkit/analyze.py",
        "src/crapkit/watch.py",
        "tests/unit/test_analyze_warm_path.py",
        "tests/unit/test_lane_reuse_proof_matrix.py",
        "tests/unit/test_lane_source_digests.py",
    } <= scanned
    assert "docs/releases/0.8.1.md" not in scanned
    assert not (scanned & SKIPPED_TESTS)


def test_no_page_docstring_or_test_promises_a_future_measurement():
    hits = [hit for path in _scanned_paths()
            for hit in _promise_hits(_rel(path), path.read_text(encoding="utf-8", errors="replace"))]
    hits.extend(_promise_hits("CHANGELOG.md (0.9.0)", _section(_page("CHANGELOG.md"), "0.9.0 ")))

    assert hits == []


def test_lanes_reuse_and_content_record_sections_still_name_the_limit_and_workaround():
    reusing = _section(_page("docs/lanes.md"), "Reusing artifacts\n")
    reuse_part, rest = reusing.split('"Moved" is about content, not history.', 1)
    content_part = rest.split("### The artifact a failed attempt left behind is refused", 1)[0]

    for label, part in (("reuse", reuse_part), ("content-record", content_part)):
        folded = _prose(part)
        assert "`cp -p`" in folded, label
        assert "is not seen" in folded, label
        assert "no fix version" in folded, label
        assert "`touch`" in folded, label


def test_upgrading_0_9_0_names_the_limit_readers_and_touch_workaround():
    upgrading = _page("docs/upgrading.md")
    section_090 = upgrading.split("\n## 0.8.1 to 0.9.0, in order\n", 1)[1].split(
        "\n## 0.8.0 to 0.8.1, in order\n", 1)[0]
    notes = _prose(section_090)

    for expected in (
        "same-size edit",
        "`cp -p`",
        "`tar -x`",
        "`rsync -t`",
        "`touch -r`",
        "no fix version",
        "analysis cache",
        "`watch`",
        "lane reuse",
        "verify's changed files",
        "`rescore --gate`",
        "commit hook",
        "`mutate`",
        "`touch`",
    ):
        assert expected in notes, expected


def test_upgrading_freshness_in_0_8_1_points_at_the_0_9_0_note():
    freshness = _prose(_section(_page("docs/upgrading.md"), "Freshness in 0.8.1\n"))

    assert "0.9.0 measured what reading every file costs and kept the stat check" in freshness
    assert "#the-restored-mtime-limit-stays" in freshness


def test_changelog_0_9_0_records_the_limit_and_touch_workaround():
    notes = _prose(_section(_page("CHANGELOG.md"), "0.9.0 "))

    for expected in (
        "restored-mtime limit",
        "0.9.0 measured what reading every file costs and keeps the stat check",
        "`touch`",
        "`cp -p`",
        "`tar -x`",
        "`rsync -t`",
        "`touch -r`",
    ):
        assert expected in notes, expected


def test_existing_limit_pages_still_name_it():
    watch_row = _prose(next(
        line for line in _page("README.md").splitlines() if line.startswith("| `watch ")
    ))
    content_term = _prose(
        _page("CONTEXT.md").split("**Content record**:", 1)[1].split("**Leftover**:", 1)[0]
    )
    agents_row = _prose(next(
        line for line in _page("AGENTS.md").splitlines() if line.startswith("| `lane_sources.py` |")
    ))

    assert "an edit written under the file's old mtime (`cp -p`, `touch -r`) is not seen" in watch_row
    assert "same-size edit under a restored modification time is a named limit" in content_term
    assert "same-size edit under a restored modification time keeps the old id, a named limit" in agents_row
