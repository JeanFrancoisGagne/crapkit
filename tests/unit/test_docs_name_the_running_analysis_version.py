"""Every page that names the current analysis version names the one crapkit runs.

The reader moved to analysis version 11 while the README's upgrade note, the
doctor field, the marks-file example and the ratchet page's pointer to the
current reader still said 10. A reader comparing
a stamp against the docs then took a current marks file for a stale one. The
ratchet page's seed and verify sessions keep their own crapkit, one that
measures analysis 10 (test_verify_reads_its_baseline_before_the_stamp_guard pins
it): they show an upgrade, not the current number.
docs/upgrading.md also owes the running version a section of its own, since an
upgrade across it re-seeds every marks file.
"""
import json
import re
from pathlib import Path

import pytest

from crapkit.analyze import ANALYSIS_VERSION, ANALYSIS_VERSIONS
from crapkit.coverage_format import READER_VERSIONS

ROOT = Path(__file__).resolve().parent.parent.parent
CLAIMS = [
    ("README.md", r"The current reader is\s+analysis version (\d+)"),
    # The per-scope layout a seed writes comes first; its python scope names python's number.
    ("docs/ratchet.md", r"## What a mark is\s+```\s+# crapkit-stamp=2 [^\n]*\n# crapkit-keys=1\n"
                        r"#scope\t\w+\tanalysis python=(\d+);"),
    ("docs/ratchet.md", r"the current reader uses version (\d+)"),
    ("docs/upgrading.md", r"^###? Analysis version (\d+)"),
]


@pytest.mark.parametrize(("page", "claim"), CLAIMS, ids=[f"{p}:{c[:24]}" for p, c in CLAIMS])
def test_the_page_names_the_running_analysis_version(page, claim):
    text = (ROOT / page).read_text(encoding="utf-8")
    matches = [int(found) for found in re.findall(claim, text, re.M)]

    assert matches, f"{page} lost the sentence {claim!r}"
    running = ANALYSIS_VERSIONS["python"] if "#scope" in claim else ANALYSIS_VERSION
    version = max(matches) if page == "docs/upgrading.md" else matches[0]
    assert version == running, (
        f"{page} names analysis version {version}; crapkit runs {running}")


def test_agent_json_doctor_example_names_the_running_version_tables():
    text = (ROOT / "docs" / "agent-json.md").read_text(encoding="utf-8")
    block = text.split("$ crapkit doctor --json\n```\n\n```json\n", 1)[1].split("```", 1)[0]
    example = json.loads(block)

    assert example["analysis_version"] == {
        "languages": dict(ANALYSIS_VERSIONS), "readers": dict(READER_VERSIONS)}
    assert "| `analysis_version` | `{languages, readers}`:" in text
