"""The skills are the surface an agent drives crapkit from without reading the docs.

A skill that prints a subcommand the parser dropped sends the agent to exit 2. A
description that quotes a refusal string the CLI no longer emits never fires on
the refusal it was written for. Both directions are pinned here against the
parser and against the modules that print those strings.
"""
import re
from functools import lru_cache
from pathlib import Path

import pytest

from crapkit.cli import main
from crapkit.cli.parser import build_parser

ROOT = Path(__file__).resolve().parent.parent.parent
CRAPKIT_SKILL = "plugin/skills/crapkit/SKILL.md"
CUTS = "plugin/skills/crapkit/cuts.md"
RECOVER_SKILL = "plugin/skills/crapkit-recover/SKILL.md"
ONBOARD_SKILL = "plugin/skills/crapkit-onboard/SKILL.md"
ADOPTION = "docs/adoption.md"
PAGES = (CRAPKIT_SKILL, CUTS, RECOVER_SKILL, ONBOARD_SKILL, ADOPTION)
SKILLS = (CRAPKIT_SKILL, RECOVER_SKILL, ONBOARD_SKILL)

# A command mention is a code span or a command line, never prose: "a repo
# crapkit measures" is English, `crapkit worklist --top 5` is a call.
_SPAN = re.compile(r"`([^`\n]+)`")
# A subcommand followed by a colon is the start of a line crapkit printed
# (`crapkit doctor: ...`), not a call.
_CALL = re.compile(r"^\$?\s*(?:python -m )?crapkit\s+([a-z][a-z0-9-]*)(?![a-z0-9:-])(.*)$")
_FLAG = re.compile(r"(?<![\w-])(--[a-z][a-z0-9-]*)")
# Path shapes: anything with a slash in it, and bare source filenames.
_SLASHED = re.compile(r"(?<![\w./-])(?:[\w.-]+/)+[\w.*-]+")
_SUFFIXED = re.compile(r"(?<![\w./-])[\w-]+\.(?:py|ts|tsx|js|jsx|toml|json|md|cfg|ini)\b")


@lru_cache(maxsize=None)
def _doc(name: str) -> str:
    """One read per page for the whole module. Every assertion below reaches for
    several pages, and the pages cannot change while the suite runs."""
    page = ROOT / name
    assert page.is_file(), f"{name} does not exist"
    return page.read_text(encoding="utf-8")


@lru_cache(maxsize=None)
def _subcommands() -> frozenset[str]:
    return frozenset(_choices())


def _choices() -> dict:
    import argparse

    subs = [a for a in build_parser()._actions if isinstance(a, argparse._SubParsersAction)]
    return dict(subs[0].choices)


@lru_cache(maxsize=None)
def _flags(name: str) -> frozenset[str]:
    """Every option string one subcommand accepts."""
    return frozenset(opt for action in _choices()[name]._actions for opt in action.option_strings)


def _calls(page: str) -> list[tuple[str, str]]:
    """(subcommand, the rest of the call) for every crapkit invocation a page prints."""
    text = _doc(page)
    candidates = _SPAN.findall(text) + [ln.strip() for ln in text.splitlines()]
    found = [_CALL.match(candidate) for candidate in candidates]
    return [(m.group(1), m.group(2)) for m in found if m]


def _frontmatter(page: str) -> str:
    _, _, rest = _doc(page).partition("---\n")
    block, _, _ = rest.partition("\n---\n")
    assert block, f"{page} carries no frontmatter block"
    return block


def _field(page: str, key: str) -> str:
    (line,) = [ln for ln in _frontmatter(page).splitlines() if ln.startswith(f"{key}:")]
    return line.partition(":")[2].strip()


# --- the commands the pages print --------------------------------------------

def test_every_crapkit_call_the_pages_print_names_a_subcommand_the_parser_defines():
    unknown = {(page, sub) for page in PAGES
               for sub, _ in _calls(page) if sub not in _subcommands()}
    assert unknown == set(), "each names a subcommand argparse answers with exit 2"


def test_every_flag_the_pages_print_exists_on_the_subcommand_it_follows():
    wrong = {(page, sub, flag) for page in PAGES
             for sub, rest in _calls(page) if sub in _subcommands()
             for flag in _FLAG.findall(rest) if flag not in _flags(sub)}
    assert wrong == set(), "each flag is unknown to the subcommand it is printed on"


def test_the_pages_print_calls_at_all():
    """Guards the two tests above: an extractor that matches nothing passes both."""
    assert len(_calls(CRAPKIT_SKILL)) >= 5
    assert _calls(ADOPTION), "the adoption page prints no crapkit call"


def test_prose_that_merely_names_crapkit_is_not_read_as_a_call():
    assert _CALL.match("a repo crapkit measures") is None
    assert _CALL.match("crapkit doctor: no installed crapkit plugin under DIR") is None
    assert _CALL.match("$ crapkit verify --base main").groups() == ("verify", " --base main")


# --- the machine strings the descriptions quote ------------------------------
#
# A description quoting a string the code no longer prints is a pointer that
# never fires. Both are pinned against the module that emits them.

GATE_REFUSAL = "exceed the complexity ceiling"
LANE_REFUSAL = "produced no artifact"


MERGE_DRIVER = 'git config merge.crapkit-ratchet.driver "crapkit ratchet merge %O %A %B"'


def test_the_merge_driver_both_pages_configure_is_the_console_script():
    """The skill sends the reader to docs/ratchet.md for this line, so the two
    have to spell it the same way, and the spelling is the console script:
    bare `python` reaches the WindowsApps stub, a venv without crapkit, or the
    base interpreter a venv wraps (#37)."""
    for page in (RECOVER_SKILL, "docs/ratchet.md"):
        assert MERGE_DRIVER in _doc(page), page
        assert "python -m crapkit ratchet merge" not in _doc(page), page


UVX_MERGE_DRIVER = 'git config merge.crapkit-ratchet.driver "uvx crapkit ratchet merge %O %A %B"'


def test_both_pages_give_a_uvx_clone_a_driver_git_can_start():
    """uvx puts no `crapkit` on PATH, so the console-script driver fails every
    marks-file merge with `crapkit: not found` and leaves ours in the file with
    no conflict markers. Both pages name the uvx form and that symptom."""
    for page in (RECOVER_SKILL, "docs/ratchet.md"):
        assert UVX_MERGE_DRIVER in _doc(page), page
        assert "crapkit: not found" in _doc(page), page
        assert "git merge --abort" in _doc(page), page


def test_ratchet_help_names_the_driver_the_pages_give_a_uvx_clone(capsys):
    from crapkit.cli import main

    with pytest.raises(SystemExit):
        main(["ratchet", "--help"])
    help_text = " ".join(capsys.readouterr().out.split())

    assert UVX_MERGE_DRIVER.split('"')[1] in help_text


def test_the_crapkit_description_quotes_the_gate_refusal_the_hook_prints(capsys):
    from crapkit.cli import verifying
    from crapkit.hook import Violation

    verifying._print_breaches([Violation("app/m.py", "route( a )", 1, 9)], 6, "", "staged")

    emitted = capsys.readouterr().out
    assert f"staged function(s) {GATE_REFUSAL} of " in emitted, "the hook reworded its refusal"
    assert GATE_REFUSAL in _frontmatter(CRAPKIT_SKILL), "the description quotes something else"


def test_the_recover_description_quotes_the_lane_failure_the_runner_raises(tmp_path):
    from crapkit.config import Lane
    from crapkit.errors import ToolError
    from crapkit.lanes import _artifact_path

    lane = Lane(name="js", command="npm test", artifact=".crapkit/cov/js.json",
                parser="istanbul", scopes=("web",))
    with pytest.raises(ToolError) as raised:
        _artifact_path(tmp_path, lane)

    assert LANE_REFUSAL in str(raised.value), "the lane runner reworded its failure"
    assert LANE_REFUSAL in _frontmatter(RECOVER_SKILL), "the description quotes something else"


# --- frontmatter: what makes a skill reachable -------------------------------

@pytest.mark.parametrize("page,name", [(CRAPKIT_SKILL, "crapkit"),
                                       (RECOVER_SKILL, "crapkit-recover"),
                                       (ONBOARD_SKILL, "crapkit-onboard")])
def test_each_skill_is_named_for_the_directory_that_holds_it(page: str, name: str):
    assert _field(page, "name") == name
    assert (ROOT / page).parent.name == name


@pytest.mark.parametrize("page", SKILLS)
def test_every_skill_stays_model_invocable(page: str):
    assert "disable-model-invocation" not in _frontmatter(page)
    assert _field(page, "description"), "no description is no pointer"


def _description(page: str) -> str:
    """The description as the host reads it: YAML-parsed, escapes resolved."""
    yaml = pytest.importorskip("yaml")
    return yaml.safe_load(_frontmatter(page))["description"]


# What a user asks for before anyone names crapkit: a gate built by hand.
ONBOARD_TRIGGERS = ("CRAP gate", "CRAP threshold", "complexity-times-coverage", "crap4j", "30",
                    "crap.py", "check_crap", "no crapkit.toml")
ONBOARD_LIMIT = 300


def test_the_onboarding_description_names_the_requests_that_start_an_adoption():
    """The model matches a request against this text in every turn, so it
    names the gate a user asks for by hand, stays short, and says where the
    skill stops: a measured repo is the crapkit skill's, a lint gate nobody's."""
    description = _description(ONBOARD_SKILL)

    assert len(description) <= ONBOARD_LIMIT, len(description)
    assert [phrase for phrase in ONBOARD_TRIGGERS if phrase not in description] == []
    assert "Not for a repo crapkit already measures" in description
    assert "lint" in description and description.isascii()


_QUOTED = re.compile(r'"([^"]+)"|`([^`]+)`')


def _quoted(page: str) -> set[str]:
    """The phrases a description quotes, in double quotes or backticks."""
    return {double or tick for double, tick in _QUOTED.findall(_description(page))}


def test_the_onboarding_and_crapkit_descriptions_quote_no_phrase_in_common():
    """A session that names crapkit.toml or quotes a crapkit refusal belongs to
    the crapkit skill. An onboarding trigger that names crapkit, or one the
    crapkit skill also quotes, would split that match between the two."""
    onboard, working = _quoted(ONBOARD_SKILL), _quoted(CRAPKIT_SKILL)

    assert onboard and working, "an extractor that finds nothing passes the checks below"
    assert onboard & working == set()
    assert [phrase for phrase in onboard if "crapkit" in phrase] == []


@pytest.mark.parametrize("page", (CRAPKIT_SKILL, RECOVER_SKILL, ONBOARD_SKILL))
def test_codex_offers_the_model_the_skills_claude_code_does(page: str):
    """Codex installs these same skills from the plugin or from a copied
    directory, and it ignores `disable-model-invocation`, which is Claude
    Code's key. It reads agents/openai.yaml beside SKILL.md instead. With no
    such file, Codex 0.156.1 listed crapkit-onboard in every model request,
    so the model could start an adoption nobody asked for."""
    yaml = pytest.importorskip("yaml")
    policy_file = (ROOT / page).parent / "agents" / "openai.yaml"

    explicit_only = yaml.safe_load(_frontmatter(page)).get("disable-model-invocation", False)
    codex = yaml.safe_load(policy_file.read_text(encoding="utf-8")) if policy_file.is_file() else {}
    assert codex.get("policy", {}).get("allow_implicit_invocation", True) is not explicit_only


@pytest.mark.parametrize("page", (CRAPKIT_SKILL, RECOVER_SKILL, ONBOARD_SKILL))
def test_each_frontmatter_block_parses_as_yaml(page: str):
    """The descriptions carry colons and quoted machine strings; unquoted, the
    loader that reads them stops at the colon."""
    yaml = pytest.importorskip("yaml")

    parsed = yaml.safe_load(_frontmatter(page))
    assert set(parsed) <= {"name", "description", "disable-model-invocation"}


# --- the plugin lines an agent runs ------------------------------------------

_PLUGIN_LINE = re.compile(r"`((?:claude|codex) plugin [^`]+)`")


def _drift_row() -> str:
    (row,) = [ln for ln in _doc(RECOVER_SKILL).splitlines() if "its hooks spawn (CLI_PATH)" in ln]
    return row


def test_the_drift_row_updates_the_installed_plugin_the_way_the_readme_does():
    """A plugin behind the CLI is already installed. `claude plugin install` on
    it answers that it is already installed and leaves the old version in the
    cache (Claude Code 2.1.281), so the row names each agent's refresh lines,
    the ones the README runs after a CLI upgrade."""
    named = _PLUGIN_LINE.findall(_drift_row())
    readme = _doc("README.md")

    assert {cmd.split()[0] for cmd in named} == {"claude", "codex"}, named
    assert [cmd for cmd in named if cmd not in readme] == [], "the README runs other lines"
    assert "claude plugin update crapkit@crapkit --scope user" in named


# --- the catalogue stays language-shaped -------------------------------------

def test_the_cuts_catalogue_names_no_file_that_exists_in_this_repo():
    """cuts.md is decomposition shapes, not a tour of crapkit's own source. A
    real path in it reads as an instruction to go open that file."""
    text = _doc(CUTS)
    tokens = set(_SLASHED.findall(text)) | set(_SUFFIXED.findall(text))
    assert sorted(t for t in tokens if (ROOT / t).exists()) == []


def test_the_path_detector_sees_the_paths_it_is_pointed_at():
    """Guards the test above, which passes on an extractor that finds nothing."""
    assert _SLASHED.findall("read src/crapkit/packet.py first") == ["src/crapkit/packet.py"]
    assert _SUFFIXED.findall("edit crapkit.toml now") == ["crapkit.toml"]


# --- the handbook (HTML, so spans are <code> tags, not backticks) -------------

HANDBOOK = "docs/handbook.html"
_HTML_SPAN = re.compile(r"<code>([^<]+)</code>")


def _handbook_spans() -> list[str]:
    import html

    return [html.unescape(s) for s in _HTML_SPAN.findall(_doc(HANDBOOK))]


def test_the_handbook_exists_and_prints_crapkit_calls():
    assert any(_CALL.match(s.strip()) for s in _handbook_spans()), \
        "the handbook prints no crapkit call"


def test_every_handbook_crapkit_call_names_a_real_subcommand_and_flags():
    for span in _handbook_spans():
        m = _CALL.match(span.strip())
        if not m:
            continue
        assert m.group(1) in _subcommands(), \
            f"handbook names a subcommand the parser dropped: {m.group(1)}"
        for flag in _FLAG.findall(m.group(2)):
            assert flag in _flags(m.group(1)), \
                f"handbook puts {flag} on `crapkit {m.group(1)}`, which does not take it"


def test_bare_command_spans_in_the_handbook_start_with_real_subcommands():
    """The moment tables print commands without the `crapkit` prefix. The first
    token still has to be a live subcommand; flags are only checked on the
    explicit calls above, because a loose span may chain two commands."""
    bare = [s.strip() for s in _handbook_spans()
            if s.strip().split(" ")[0] in _subcommands() or ""]
    assert bare, "the handbook's moment tables print no bare commands"


_IMG_SRC = re.compile(r'<img [^>]*src="([^"]+)"')


def test_the_handbook_is_self_contained():
    """No network: the page must reference no external stylesheet, font host,
    script src, or remote image — it reads the same from file:// on a clone.

    `<img` was on the ban list until 0.4.8, when the page started showing
    docs/demo.gif on its first screen. A raster fetched from a host breaks the
    rule; one committed beside the page does not, so the src is what is judged."""
    page = _doc(HANDBOOK)
    for needle in ("http://", "https://fonts.", "<script src", "@import"):
        assert needle not in page, f"handbook is not self-contained: found {needle!r}"
    for src in _IMG_SRC.findall(page):
        assert (ROOT / "docs" / src).is_file(), \
            f"the handbook shows {src!r}, which is not committed beside it"
    assert 'href="https://' not in page.replace('href="https://github.com', ""), \
        "handbook links an external stylesheet or resource"


# --- the adoption page's own launcher rule, applied to its own example --------

_TOML_FENCE = re.compile(r"^```toml\n(.*?)^```", re.M | re.S)
_TOML_ENTRY = re.compile(r'^(\w+) = "([^"]+)"$', re.M)


def _scoped_test_templates(page: str) -> list[tuple[str, str]]:
    """Every `[crapkit.scoped_tests]` entry printed in a fenced toml block."""
    entries = []
    for block in _TOML_FENCE.findall(_doc(page)):
        table = block.split("[crapkit.scoped_tests]", 1)
        if len(table) == 2:
            entries += _TOML_ENTRY.findall(table[1].split("\n[", 1)[0])
    return entries


def test_the_adoption_example_carries_the_launcher_prefix_the_page_demands():
    """The page states the rule, then printed the example that breaks it: two
    paragraphs above, every python line names the lockfile's launcher; the
    whole-suite block twenty lines down started at a bare `python`. That block
    is the recommended way out of the two-templated-scopes trap, so it is the
    one a reader copies, and copying it on a uv.lock repo measures one
    environment in step 3 and tests another in step 4."""
    from crapkit.scaffold import LOCKFILE_RUNNERS

    launchers = tuple(runner for _, runner in LOCKFILE_RUNNERS)
    templates = _scoped_test_templates(ADOPTION)

    assert templates, "the adoption page prints no scoped_tests example"
    for scope, command in templates:
        assert command.startswith(launchers), (
            f"{scope} runs {command!r}, which names no launcher")


def test_the_page_names_the_lockfile_that_makes_its_example_a_uv_run_repo():
    """The prefix is not decoration: it is what the example repo's lockfile
    picks. A reader on a repo with no lockfile drops it, so the page has to say
    which case it is showing rather than leave the prefix unexplained."""
    page = _doc(ADOPTION)

    assert "uv.lock" in page, "the page shows `uv run` and never says where it comes from"
    assert "no lockfile" in page, "the page never tells the reader when the prefix drops"


# --- what a worked transcript may show ---------------------------------------

_HOME_DIR = re.compile(r"(?:[A-Za-z]:\\Users\\|/home/|/Users/)[\w.-]+")
_RELEASE = re.compile(r"\b\d+\.\d+\.\d+\b")


@pytest.mark.parametrize("page", PAGES)
def test_no_page_prints_a_home_directory_that_names_whoever_ran_it(page: str):
    """A transcript pasted off one machine hands the reader a path that exists
    on nobody else's, spelled with the name of whoever ran the command."""
    found = _HOME_DIR.findall(_doc(page))

    assert found == [], f"{page} prints a home directory: {found}"


def test_the_plugin_root_transcript_pins_no_release():
    """The line says where `doctor --plugin-root` looked, not which release is
    installed. A number there is wrong one release later, and a reader takes it
    for the version they are supposed to have."""
    (line,) = [ln for ln in _doc(ONBOARD_SKILL).splitlines()
               if "crapkit doctor: checking" in ln]

    assert _RELEASE.search(line) is None, line


def _onboard_line(start: str) -> str:
    """The onboarding skill's one indented output line that starts with `start`."""
    (line,) = [ln.strip() for ln in _doc(ONBOARD_SKILL).splitlines() if ln.startswith("    " + start)]
    return line


def _printed_as_the_page_spells_it(argv: list[str], capsys, places: dict[str, Path]) -> str:
    """What `crapkit ARGV` prints, each concrete path put back as the page's placeholder."""
    main(argv)
    out = capsys.readouterr().out.strip()
    for placeholder, path in places.items():
        out = out.replace(str(path), placeholder)
    return out


def _no_plugin_lines(tmp_path, monkeypatch, capsys) -> tuple[str, str]:
    """What `doctor --plugin-root` prints with empty Claude Code and Codex homes,
    then with a PATH that is no plugin root, in the pages' placeholders."""
    places = {"CODEX_DIR": tmp_path / "codex", "DIR": tmp_path / "claude" / "plugins",
              "PATH": tmp_path / "not-a-plugin"}
    places["PATH"].mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setenv("CODEX_HOME", str(places["CODEX_DIR"]))
    return (_printed_as_the_page_spells_it(["doctor", "--plugin-root"], capsys, places),
            _printed_as_the_page_spells_it(["doctor", "--plugin-root", str(places["PATH"])], capsys, places))


def test_the_onboard_skill_prints_the_lines_doctor_prints_when_it_finds_no_plugin(tmp_path, monkeypatch,
                                                                                    capsys):
    """An agent onboarding matches what doctor printed against these two lines to
    tell a missing install from a mistyped path. A line doctor rewrote and the
    page did not matches nothing, and the page's advice goes with it."""
    no_install, no_root = _no_plugin_lines(tmp_path, monkeypatch, capsys)

    assert no_install == _onboard_line("crapkit doctor: no installed crapkit plugin under")
    assert no_root == _onboard_line("crapkit doctor: the plugin at PATH has no")


def _recover_quote(start: str) -> str:
    """The recover skill's one quoted line that starts with `start`, rewrapped onto one line."""
    (quote,) = re.findall(rf'"({re.escape(start)}[^"]*)"', " ".join(_doc(RECOVER_SKILL).split()))
    return quote


@pytest.mark.parametrize("which, start", [(0, "crapkit doctor: no installed crapkit plugin under"),
                                          (1, "crapkit doctor: the plugin at PATH has no")])
def test_the_recover_skill_quotes_the_lines_doctor_prints_when_it_finds_no_plugin(which, start, tmp_path,
                                                                                    monkeypatch, capsys):
    """The recover skill tells the same two lines apart by their opening clause.
    A quote that stops inside a clause doctor has since grown, as "under DIR"
    against "under DIR or CODEX_DIR", reads as if doctor looked in Claude Code's
    directory alone, and its advice sends a Codex user to pass a path by hand."""
    printed = _no_plugin_lines(tmp_path, monkeypatch, capsys)[which]
    quote = _recover_quote(start)

    assert printed.startswith(quote), (quote, printed)
    assert printed[len(quote):][:1] in {"", ".", ",", ";", ":"}, f"the quote stops mid-clause: {printed}"
