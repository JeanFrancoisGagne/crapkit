"""tools/release/release.py: one table of version surfaces, and the chain that
bumps, publishes and verifies them.

Eight releases were re-scripted by hand in a scratchpad, and the surfaces
drifted once (PyPI served a version README did not name). The table lives in
one place now, the bump refuses a tree whose surfaces disagree, and `verify`
reads every surface through its live API rather than a cached page.
"""
import json
import os
import subprocess
import sys
from types import SimpleNamespace
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.append(str(ROOT / "tools" / "release"))

release = pytest.importorskip("release")

DASH = chr(0x2014)
NL = chr(10)


def _codex_add(version: str) -> str:
    return f"codex plugin marketplace add https://github.com/JeanFrancoisGagne/crapkit.git --ref v{version}{NL}"


def _tree(tmp_path: Path, version: str = "0.5.1", heading: str = "0.5.2") -> Path:
    """A repo copy carrying every surface at `version`, with the next
    changelog heading still unreleased."""
    root = tmp_path / "repo"
    (root / "src" / "crapkit").mkdir(parents=True)
    (root / "plugin" / ".claude-plugin").mkdir(parents=True)
    (root / "plugin" / ".codex-plugin").mkdir(parents=True)
    (root / "docs").mkdir()
    (root / "pyproject.toml").write_text(f'[project]{NL}name = "crapkit"{NL}version = "{version}"{NL}',
                                         encoding="utf-8")
    (root / "src" / "crapkit" / "__init__.py").write_text(f'__version__ = "{version}"{NL}',
                                                          encoding="utf-8")
    (root / "README.md").write_text(
        f"# crapkit{NL}{NL}```{NL}$ crapkit --version{NL}crapkit {version}{NL}```{NL}{NL}"
        f"    rev: v{version}{NL}{NL}uses: JeanFrancoisGagne/crapkit@v{version}{NL}"
        f"uses: JeanFrancoisGagne/crapkit@v{version}{NL}{NL}      - run: pip install \"crapkit=={version}\"{NL}{NL}"
        f"{_codex_add(version)}{_codex_add(version)}",
        encoding="utf-8")
    for page, lines in (("adoption.md", 1), ("upgrading.md", 1)):
        (root / "docs" / page).write_text(_codex_add(version) * lines, encoding="utf-8")
    (root / "docs" / "handbook.html").write_text(
        f"<code>uses: JeanFrancoisGagne/crapkit@v{version}</code>{NL}{_codex_add(version) * 2}", encoding="utf-8")
    onboard = root / "plugin" / "skills" / "crapkit-onboard" / "SKILL.md"
    onboard.parent.mkdir(parents=True)
    onboard.write_text(_codex_add(version) * 2, encoding="utf-8")
    (root / "docs" / "agent-json.md").write_text(_codex_add(version), encoding="utf-8")
    for manifest in (".claude-plugin", ".codex-plugin"):
        (root / "plugin" / manifest / "plugin.json").write_text(
            json.dumps({"name": "crapkit", "version": version}, indent=2) + NL, encoding="utf-8")
    (root / "npm").mkdir()
    (root / "npm" / "package.json").write_text(
        json.dumps({"name": "crapkit", "version": version, "bin": {"crapkit": "bin/crapkit.js"}}, indent=2) + NL,
        encoding="utf-8")
    (root / "server.json").write_text(
        json.dumps({"name": "io.github.JeanFrancoisGagne/crapkit", "version": version,
                    "packages": [{"identifier": "crapkit", "version": version}]}, indent=2) + NL,
        encoding="utf-8")
    # Stage 2b publishes the npm package only through this workflow, and check refuses a tree without it.
    workflows = root / ".github" / "workflows"
    workflows.mkdir(parents=True)
    (workflows / "npm-publish.yml").write_bytes((ROOT / ".github" / "workflows" / "npm-publish.yml").read_bytes())
    (root / "CHANGELOG.md").write_text(
        f"# Changelog{NL}{NL}## {heading} {DASH} unreleased{NL}{NL}### One thing{NL}{NL}Text.{NL}{NL}"
        f"## {version} {DASH} 2026-09-05{NL}{NL}Older.{NL}", encoding="utf-8")
    return root


# --- the surface table ----------------------------------------------------------

def test_the_table_names_every_surface_a_release_touches():
    files = {s.path for s in release.SURFACES}
    assert files == {"pyproject.toml", "src/crapkit/__init__.py", "README.md",
                     "plugin/.claude-plugin/plugin.json", "plugin/.codex-plugin/plugin.json",
                     "server.json", "docs/adoption.md", "docs/upgrading.md", "docs/handbook.html",
                     "plugin/skills/crapkit-onboard/SKILL.md", "docs/agent-json.md", "npm/package.json"}


def test_check_passes_on_a_tree_whose_surfaces_agree(tmp_path):
    root = _tree(tmp_path)

    report = release.check(root, "0.5.2")

    assert report.current == "0.5.1"
    assert report.problems == []


def test_check_names_the_surface_whose_count_is_off(tmp_path):
    root = _tree(tmp_path)
    (root / "server.json").write_text('{"version": "0.5.1"}' + NL, encoding="utf-8")

    report = release.check(root, "0.5.2")

    assert any("server.json" in p and "x1" in p and "expected 2" in p for p in report.problems), report.problems


def test_check_refuses_a_version_that_does_not_move_forward(tmp_path):
    root = _tree(tmp_path)

    report = release.check(root, "0.5.1")

    assert any("0.5.1" in p and "not after" in p for p in report.problems), report.problems


def test_check_refuses_a_changelog_with_no_unreleased_heading_for_the_version(tmp_path):
    root = _tree(tmp_path, heading="0.6.0")

    report = release.check(root, "0.5.2")

    assert any("CHANGELOG.md" in p and "0.5.2" in p for p in report.problems), report.problems


def _section_of(root: Path, size: int) -> None:
    """A 0.5.2 section whose release body, as `notes` returns it, is `size`
    characters: one line of text and the newline `notes` ends the body with."""
    (root / "CHANGELOG.md").write_text(
        f"# Changelog{NL}{NL}## 0.5.2 {DASH} unreleased{NL}{NL}{'x' * (size - 1)}{NL}{NL}"
        f"## 0.5.1 {DASH} 2026-09-05{NL}{NL}Older.{NL}", encoding="utf-8")


@pytest.mark.parametrize("size, refused", [(125_000, False), (125_001, True)])
def test_check_refuses_a_section_github_refuses_as_a_release_body(tmp_path, size, refused):
    """GitHub refuses a release body over 125,000 characters, and that refusal
    comes after the tag, the push and PyPI. The 0.8.1 section ran to 241,619
    characters and check passed it."""
    root = _tree(tmp_path)
    _section_of(root, size)

    problems = release.check(root, "0.5.2").problems

    assert len(release.notes(root, "0.5.2")) == size
    assert problems == ([f"CHANGELOG.md: the 0.5.2 section is {size} characters; a GitHub "
                         "release body takes at most 125000"] if refused else [])


def test_check_counts_no_body_when_the_heading_is_missing(tmp_path):
    """`notes` raises on a missing section, so the size is read only once the
    heading is found; the heading's own refusal is the one line."""
    root = _tree(tmp_path, heading="0.6.0")

    assert release.check(root, "0.5.2").problems == [
        f"CHANGELOG.md: '## 0.5.2 {DASH} unreleased' x0 (expected 1)"]


def test_notes_writes_utf8_through_a_legacy_code_page_stdout(tmp_path):
    """`notes VERSION > notes.md` previews the release body. Under a Windows
    console or redirect, stdout was cp1252: the first CJK character in the
    0.8.1 section ended the command with UnicodeEncodeError, exit 1, and an
    empty file."""
    root = _tree(tmp_path)
    changelog = root / "CHANGELOG.md"
    changelog.write_text(changelog.read_text(encoding="utf-8").replace("Text.", "上 and é"),
                         encoding="utf-8")
    env = {**os.environ, "PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0"}

    done = subprocess.run([sys.executable, str(ROOT / "tools" / "release" / "release.py"), "notes",
                           "0.5.2", "--repo", str(root)], capture_output=True, env=env)

    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
    printed = done.stdout.decode("utf-8").replace("\r\n", NL)  # a Windows stdout writes CRLF
    assert printed == release.notes(root, "0.5.2")


# --- bump ----------------------------------------------------------------------

def test_bump_rewrites_every_surface_and_dates_the_heading(tmp_path):
    root = _tree(tmp_path)

    changed = release.bump(root, "0.5.2", date="2026-09-06")

    assert sorted(changed) == sorted({s.path for s in release.SURFACES} | {"CHANGELOG.md"})
    surfaces = [p for p in release.check(root, "0.5.3", current="0.5.2").problems
                if not p.startswith("CHANGELOG.md")]
    assert surfaces == [], "every surface now reads 0.5.2 the exact number of times"
    assert f"## 0.5.2 {DASH} 2026-09-06" in (root / "CHANGELOG.md").read_text(encoding="utf-8")
    assert (root / "README.md").read_text(encoding="utf-8").count("crapkit@v0.5.2") == 2


def test_bump_refuses_a_tree_check_would_refuse(tmp_path):
    root = _tree(tmp_path)
    (root / "server.json").write_text('{"version": "0.5.1"}' + NL, encoding="utf-8")

    with pytest.raises(release.ReleaseError) as caught:
        release.bump(root, "0.5.2", date="2026-09-06")

    assert "server.json" in str(caught.value)
    assert (root / "pyproject.toml").read_text(encoding="utf-8").count("0.5.1") == 1, "nothing written"


def test_bump_stamps_the_npm_package_with_every_other_surface(tmp_path):
    """npm/package.json's version is the PyPI release its bin runs, so the bump
    moves it with pyproject."""
    root = _tree(tmp_path)

    changed = release.bump(root, "0.5.2", date="2026-09-06")

    assert "npm/package.json" in changed
    assert json.loads((root / "npm" / "package.json").read_text(encoding="utf-8"))["version"] == "0.5.2"


def test_a_dry_run_bump_lists_every_stamped_file_and_writes_nothing(tmp_path, capsys):
    """`bump VERSION --dry-run` once bumped for real: the flag reached only `run`."""
    root = _tree(tmp_path)
    before = {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}

    code = release.main(["bump", "0.5.2", "--repo", str(root), "--dry-run"])

    listed = capsys.readouterr().out.splitlines()
    assert code == 0
    assert listed == [f"would bump {path}" for path in release.bump(_tree(tmp_path / "other"), "0.5.2")]
    assert "would bump npm/package.json" in listed
    assert {path: path.read_bytes() for path in root.rglob("*") if path.is_file()} == before


# --- notes ---------------------------------------------------------------------

def test_notes_is_the_changelog_section_between_two_headings(tmp_path):
    root = _tree(tmp_path)
    release.bump(root, "0.5.2", date="2026-09-06")

    notes = release.notes(root, "0.5.2")

    assert notes.startswith("### One thing")
    assert "Older." not in notes and "## 0.5.1" not in notes


# --- verify: every surface through its live API ---------------------------------

def _fetch(answers: dict):
    """A fetcher that answers by URL prefix and records what was asked."""
    asked = []

    def fetch(url: str) -> str:
        asked.append(url)
        for prefix, body in answers.items():
            if url.startswith(prefix):
                return body
        raise release.ReleaseError(f"no answer for {url}")

    fetch.asked = asked
    return fetch


COMMIT = "c0ffee1234567890"


def carries(ancestor, built):
    """The Pages build carries the release when it is that commit or later."""
    return ancestor == built


def _live(version: str, *, latest: str | None = None) -> dict:
    latest = latest or version
    return {
        "https://api.github.com/repos/JeanFrancoisGagne/crapkit/pages/builds":
            json.dumps({"status": "built", "commit": COMMIT}),
        "https://glama.ai/": f"a page rendering the README: uses: JeanFrancoisGagne/crapkit@v{latest}",
        "https://pypi.org/pypi/crapkit/": json.dumps({"info": {"version": version}, "urls": [{}, {}]}),
        "https://registry.modelcontextprotocol.io/": json.dumps({"servers": [
            {"server": {"name": "io.github.JeanFrancoisGagne/crapkit", "version": latest,
                        "repository": {"url": "https://github.com/JeanFrancoisGagne/crapkit"},
                        "packages": [{"registryType": "pypi", "identifier": "crapkit", "version": latest}]},
             "_meta": {"io.modelcontextprotocol.registry/official": {"isLatest": True}}}]}),
    }


def test_verify_reads_every_surface_and_passes_when_they_agree(tmp_path):
    root = _tree(tmp_path)
    release.bump(root, "0.5.2", date="2026-09-06")

    rows = release.verify(root, "0.5.2", fetch=_fetch(_live("0.5.2")), tag_commit=lambda: COMMIT, contains=carries,
                          git_tag=lambda: "v0.5.2", gh_release=lambda v: f"https://github.com/x/releases/tag/v{v}")

    assert {r.surface for r in rows} >= {"git tag", "PyPI", "GitHub release", "registry", "plugin.json",
                                         "server.json", "README"}
    assert all(r.ok for r in rows), [r for r in rows if not r.ok]


def test_verify_flags_the_one_surface_that_serves_another_version(tmp_path):
    """The drift that motivated the tool: PyPI answered a version README did not name."""
    root = _tree(tmp_path)
    release.bump(root, "0.5.2", date="2026-09-06")

    rows = release.verify(root, "0.5.2", fetch=_fetch(_live("0.5.1", latest="0.5.2")), tag_commit=lambda: COMMIT, contains=carries,
                          git_tag=lambda: "v0.5.2", gh_release=lambda v: f"https://github.com/x/releases/tag/v{v}")

    bad = [r for r in rows if not r.ok]
    assert [r.surface for r in bad] == ["PyPI"]
    assert bad[0].observed == "0.5.1" and bad[0].expected == "0.5.2"


def test_verify_asks_the_version_specific_pypi_endpoint_not_the_cached_project_page(tmp_path):
    root = _tree(tmp_path)
    release.bump(root, "0.5.2", date="2026-09-06")
    fetch = _fetch(_live("0.5.2"))

    release.verify(root, "0.5.2", fetch=fetch, git_tag=lambda: "v0.5.2", tag_commit=lambda: COMMIT,
                   gh_release=lambda v: f"v{v}")

    assert "https://pypi.org/pypi/crapkit/0.5.2/json" in fetch.asked


# --- plan: the chain as a list a person can read before running it -------------

def test_the_plan_orders_the_chain_the_way_the_contracts_require():
    """The candidate stage builds once on the tag commit, before every gate judges
    those bytes; main and the tag leave the machine only in stage 2b."""
    steps = release.plan("0.5.2")
    names = [s.name for s in steps]

    assert list(dict.fromkeys(s.stage for s in steps)) == [
        "stage1", "stage2a", "candidate", "verify", "accuracy", "deploy", "stage2b", "registry", "glama",
        "surfaces"]
    assert names.index("tag") < names.index("contracts"), "the README rev contract reads the newest tag"
    assert names.index("contracts") < names.index("artifacts") < names.index("verify")
    assert names.index("verify") < names.index("push"), "main and the tag leave only after verify is OK"
    assert names.index("push") < names.index("pypi") < names.index("github release")
    assert names.index("pypi") + 1 == names.index("npm"), "npm publishes right after PyPI and its readback"
    assert names.index("artifacts") < names.index("npm pack") < names.index("branch")
    assert names.index("github release") < names.index("registry")
    stage2b = [command for s in steps if s.stage == "stage2b" for command in s.commands]
    assert not [command for command in stage2b if command[1:3] == ("-m", "build")], "stage 2b builds nothing"


def _accuracy_step():
    (accuracy,) = [s for s in release.plan("0.5.2") if s.name == "accuracy"]
    return accuracy


def test_the_accuracy_stage_follows_verify():
    """The accuracy suite runs on the tree verify passed, before the tag or main
    leaves the machine."""
    names = [s.name for s in release.plan("0.5.2")]
    accuracy = _accuracy_step()

    assert names.index("ratchet") < names.index("accuracy") < names.index("push")
    assert accuracy.stage == "accuracy"
    assert accuracy.background


@pytest.mark.parametrize("platform, python", [("linux", "3.12"), ("win32", "3.12"), ("win32", "3.11")])
def test_the_local_tier_runs_the_rows_that_read_this_machine_s_state(platform, python):
    """The bundle rows replay only where the history bundle is, and the mutation
    receipts live only here: the stage's own command, read by run.py's parser
    and check selection, runs both rows on every OS a release runs from. The
    mutation row was Linux only, so a Windows release dropped the coverage gate
    and nothing in its receipt said so; `covered` runs outside the image and
    takes the newest receipt's environment, so it judges the same on Windows."""
    expected = {"retro replays for the release", "mutation receipts cover the release"}
    import runpy
    tool = runpy.run_path(str(ROOT / "tools" / "accuracy" / "run.py"))
    args = tool["_run_parser"]().parse_args(list(_accuracy_step().commands[0][2:]))
    names = {check.name for check in tool["selected"](tool["load_checks"](), args.tier, args.shard, platform,
                                                       args.os_sensitive, python=python, local=args.local)}

    assert names & {"retro replays for the release", "mutation receipts cover the release"} == expected


def test_the_accuracy_stage_publishes_no_release_ref():
    """The remote run reaches the tagged commit through a scratch branch, never
    through the tag or main."""
    accuracy = _accuracy_step()
    pushed = [command[-1] for command in accuracy.commands if command[:2] == ("git", "push")]

    assert accuracy.commands[0][1:] == ("tools/accuracy/run.py", "--tier", "release", "--local", "--receipt",
                                        ".crapkit/release-accuracy-0.5.2.json")
    assert pushed == ["v0.5.2^{commit}:refs/heads/accuracy-release/0.5.2", "accuracy-release/0.5.2"]
    assert accuracy.commands[2][-4:] == ("-f", "mode=release", "-f", "release_key=0.5.2")
    assert accuracy.commands[3][:3] == ("gh", "run", "rerun") and "--failed" in accuracy.commands[3]


def test_the_verify_step_is_marked_as_its_own_background_command():
    verify_step = next(s for s in release.plan("0.5.2") if s.name == "verify")

    assert verify_step.background, "a foreground tool call dies at 600 s and verify takes longer"


def test_the_version_line_is_asked_never_inferred(capsys):
    """The tool bumps the version it is given; it has no notion of what the next
    number should be, because that is a call on visible behaviour change."""
    code = release.main(["plan"])

    assert code == 2
    assert "version" in capsys.readouterr().err


# --- the CLI ---------------------------------------------------------------------

def test_the_cli_check_reports_and_exits_nonzero_on_a_bad_tree(tmp_path, capsys):
    root = _tree(tmp_path)
    (root / "server.json").write_text('{"version": "0.5.1"}' + NL, encoding="utf-8")

    code = release.main(["check", "0.5.2", "--repo", str(root)])

    assert code == 1
    assert "server.json" in capsys.readouterr().out


def test_the_cli_dry_run_prints_every_command_and_runs_none(tmp_path, capsys):
    root = _tree(tmp_path)

    code = release.main(["run", "stage2b", "0.5.2", "--repo", str(root), "--dry-run"])
    out = capsys.readouterr().out

    assert code == 0
    assert "git push" in out and "twine upload" in out and "gh release edit v0.5.2" in out
    assert "-m build" not in out and "gh release create" not in out, "stage 2b builds and creates nothing"
    assert (root / "CHANGELOG.md").read_text(encoding="utf-8").count("unreleased") == 1, "dry run wrote nothing"


def test_the_candidate_dry_run_prints_the_pack_step_and_runs_none(tmp_path, capsys):
    root = _tree(tmp_path)

    code = release.main(["run", "candidate", "0.5.2", "--repo", str(root), "--dry-run"])
    out = capsys.readouterr().out

    assert code == 0
    assert "$ npm pack ./npm --pack-destination .crapkit/release-dist --json" in out.splitlines()
    assert not (root / ".crapkit").exists(), "a dry run packs nothing"


NPM_DISPATCH = ('$ gh workflow run npm-publish.yml --repo github.com/JeanFrancoisGagne/crapkit --ref v{v} '
                '-f version={v} -f "sha256=$(the receipt\'s npm tarball sha256)" '
                '-f "tarball=$(base64 .crapkit/release-dist/crapkit-{v}.tgz)"')


def test_the_stage2b_dry_run_prints_the_dispatch_of_the_candidate_s_tarball(tmp_path, capsys):
    root = _tree(tmp_path)

    release.main(["run", "stage2b", "0.5.2", "--repo", str(root), "--dry-run"])

    out = capsys.readouterr().out
    assert NPM_DISPATCH.format(v="0.5.2") in out.splitlines()
    assert "npm publish" not in out, "the workflow publishes; this machine holds no npm credential"


def test_the_plan_prints_the_npm_step_as_a_dispatch_at_the_tag_after_pypi(capsys):
    assert release.main(["plan", "0.9.0"]) == 0

    lines = capsys.readouterr().out.splitlines()
    npm = lines.index("[stage2b] npm")
    assert lines.index("[stage2b] pypi") < npm
    assert lines[npm + 1] == "    " + NPM_DISPATCH.format(v="0.9.0")
    assert "trusted publishing" in lines[npm + 2]


def test_an_unknown_stage_is_refused_with_every_stage_the_plan_prints(tmp_path, capsys):
    code = release.main(["run", "bogus", "0.5.2", "--repo", str(_tree(tmp_path))])
    stages = ", ".join(dict.fromkeys(step.stage for step in release.plan("0.5.2")))

    assert code == 1
    assert capsys.readouterr().err.strip().endswith(f"no stage 'bogus'; stages: {stages}")
    assert "glama" in stages


@pytest.mark.parametrize("dry_run", [[], ["--dry-run"]])
def test_the_manual_glama_stage_prints_what_to_do_by_hand(tmp_path, capsys, dry_run):
    """The Glama sync is the one step no command performs, so its run is the
    step's note; before, `run glama` exited 0 and printed nothing."""
    (glama,) = [step for step in release.plan("0.5.2") if step.stage == "glama"]

    code = release.main(["run", "glama", "0.5.2", "--repo", str(_tree(tmp_path)), *dry_run])

    assert code == 0
    assert glama.note in capsys.readouterr().out
    assert "Sync Server" in glama.note


# --- what the 0.7.2 release cost -------------------------------------------------
#
# Every fault below fired after PyPI and the GitHub release were already public,
# because nothing proved the environment before the chain pushed.

def test_a_bare_command_name_resolves_to_a_real_executable(tmp_path):
    """Windows `CreateProcess` appends only `.exe`, so a bare `claude` never found
    the npm `claude.CMD` shim and the plugin step died with WinError 2 after PyPI
    and the GitHub release were public. `shutil.which` honours PATHEXT."""
    root = _tree(tmp_path)

    resolved = release._arguments(("git", "status"), root)

    assert Path(resolved[0]).is_absolute(), resolved
    assert resolved[1:] == ["status"]


def test_a_github_api_read_carries_the_credential_the_publish_commands_use(monkeypatch):
    """The Pages build API answers 404 to an anonymous reader, so the readback
    reported `absent` forever and the stage could never confirm a build it had
    just requested. The publishing commands next to it are authenticated `gh`."""
    monkeypatch.setattr(release, "_gh_token", lambda: "T0KEN")

    github = release._api_request("https://api.github.com/repos/x/y/pages/builds/latest")
    pypi = release._api_request("https://pypi.org/pypi/crapkit/0.5.2/json")

    assert github.get_header("Authorization") == "Bearer T0KEN"
    assert pypi.get_header("Authorization") is None, "a PyPI read must not carry a GitHub token"


def test_the_verify_step_note_names_the_stage_not_the_bare_command():
    """`plan` printed `crapkit verify`, which stamps no watermark; publication then
    refused evidence the operator had just watched pass."""
    note = next(s for s in release.plan("0.5.2") if s.name == "verify").note

    assert "run verify" in note


def test_verify_reads_the_two_surfaces_no_version_string_can_prove(tmp_path):
    """Pages serves no version anywhere, and Glama is a separate index. Both were
    silent in `verify`, so a green report meant nothing about either."""
    root = _tree(tmp_path)
    release.bump(root, "0.5.2", date="2026-09-06")

    rows = release.verify(root, "0.5.2", fetch=_fetch(_live("0.5.2")), git_tag=lambda: "v0.5.2",
                          tag_commit=lambda: COMMIT, contains=carries, gh_release=lambda v: f"v{v}")

    assert {r.surface for r in rows} >= {"Pages", "Glama"}
    assert all(r.ok for r in rows), [r for r in rows if not r.ok]


def test_the_github_credential_is_read_once_not_once_per_readback(monkeypatch):
    """A release makes a readback per artifact; each one spawning `gh` would be
    a process per file for a value that cannot change mid-release."""
    reads = []
    monkeypatch.setattr(release, "_GH_TOKEN", {})
    monkeypatch.setattr(release, "_read_gh_token", lambda: reads.append(1) or "T0KEN")

    assert [release._gh_token(), release._gh_token()] == ["T0KEN", "T0KEN"]
    assert len(reads) == 1


def test_a_missing_gh_leaves_the_read_anonymous_instead_of_failing(monkeypatch):
    """Reading a public surface must still work on a machine with no `gh`."""
    monkeypatch.setattr(release.shutil, "which", lambda name: None)

    assert release._read_gh_token() == ""


def test_the_credential_comes_from_gh_and_a_refusal_reads_as_none(monkeypatch):
    monkeypatch.setattr(release.shutil, "which", lambda name: "gh")
    results = iter([SimpleNamespace(returncode=0, stdout="T0KEN" + NL),
                    SimpleNamespace(returncode=1, stdout="")])
    monkeypatch.setattr(release.subprocess, "run", lambda *a, **k: next(results))

    assert release._read_gh_token() == "T0KEN"
    assert release._read_gh_token() == ""


def test_gh_failing_to_launch_leaves_the_read_anonymous(monkeypatch):
    monkeypatch.setattr(release.shutil, "which", lambda name: "gh")

    def boom(*args, **kwargs):
        raise OSError("gh is not executable here")

    monkeypatch.setattr(release.subprocess, "run", boom)

    assert release._read_gh_token() == ""


# --- preflight: what must be true before stage 1 ---------------------------------

def _owned(tmp_path, *names):
    """A locator that finds each named tool in the base install, the way a venv
    made with --system-site-packages finds it, and finds nothing else."""
    base = tmp_path / "base" / "Lib" / "site-packages"
    return {name: str(base / name / "__init__.py") for name in names}.get


def test_preflight_asks_only_that_build_and_twine_import(tmp_path):
    """The candidate stage runs `python -m build` and `python -m twine` before the push.
    Where they live is not the release's business, and pytest and coverage
    belong to the py lane, which the verify stage runs before anything leaves
    the machine."""
    locate = _owned(tmp_path, "build", "twine")

    assert release.preflight(locate=locate, credential=lambda: True) == []


def test_preflight_names_each_release_tool_this_interpreter_cannot_import(tmp_path):
    locate = _owned(tmp_path, "build")

    problems = release.preflight(locate=locate, credential=lambda: True)

    assert problems == [
        "the release interpreter cannot import twine; the candidate stage runs `python -m build` and "
        "`python -m twine` before the push, so install twine into the environment that runs "
        "release.py"]


def test_preflight_refuses_before_a_push_when_no_pypi_credential_is_reachable(tmp_path):
    """0.7.2 pushed main and the tag, then found it could not authenticate."""
    locate = _owned(tmp_path, *release.RELEASE_TOOLING)

    problems = release.preflight(locate=locate, credential=lambda: False)

    assert len(problems) == 1, problems
    assert "TWINE_PASSWORD" in problems[0]


def test_preflight_is_silent_when_the_machine_can_actually_publish(tmp_path):
    locate = _owned(tmp_path, *release.RELEASE_TOOLING)

    assert release.preflight(locate=locate, credential=lambda: True) == []


def test_check_refuses_a_machine_that_cannot_finish_the_release(tmp_path, capsys, monkeypatch):
    """`check` is stage 1's first command, so it is where the chain must stop."""
    root = _tree(tmp_path)
    monkeypatch.setattr(release, "preflight", lambda: ["no PyPI credential reachable"])

    code = release.main(["check", "0.5.2", "--repo", str(root)])

    assert code == 1
    assert "no PyPI credential reachable" in capsys.readouterr().out


def test_a_module_resolves_to_its_file_and_an_absent_one_to_nothing():
    assert release._module_origin("json").endswith("json" + os.sep + "__init__.py")
    assert release._module_origin("crapkit_no_such_module") is None


def test_the_environment_beats_keyring_and_a_missing_one_falls_through(monkeypatch):
    monkeypatch.setattr(release, "_keyring_has", lambda url: "keyring")
    monkeypatch.setenv("TWINE_USERNAME", "__token__")
    monkeypatch.setenv("TWINE_PASSWORD", "pypi-x")
    assert release._twine_credential() is True

    monkeypatch.delenv("TWINE_PASSWORD")
    assert release._twine_credential() == "keyring"


def test_keyring_absent_or_refusing_reads_as_no_credential(monkeypatch):
    monkeypatch.setitem(sys.modules, "keyring", None)
    assert release._keyring_has("https://upload.pypi.org/legacy/") is False

    class Refused(Exception):
        pass

    def refuse(url, username):
        raise Refused("locked")

    fake = SimpleNamespace(get_credential=refuse, errors=SimpleNamespace(KeyringError=Refused))
    monkeypatch.setitem(sys.modules, "keyring", fake)
    assert release._keyring_has("https://upload.pypi.org/legacy/") is False

    found = SimpleNamespace(get_credential=lambda url, username: object(),
                            errors=SimpleNamespace(KeyringError=Refused))
    monkeypatch.setitem(sys.modules, "keyring", found)
    assert release._keyring_has("https://upload.pypi.org/legacy/") is True


def test_a_readback_that_misses_is_retried_before_the_stage_gives_up():
    """PyPI and GitHub take seconds to serve what was just written. Re-reading is
    free and republishes nothing; without it every artifact cost a stage rerun,
    six of them across the 0.7.2 release."""
    answers = iter([False, False, True])
    waits = []

    assert release._settled(lambda: next(answers), pause=waits.append) is True
    assert waits == [5, 5]
    # The README promises 12 reads over 55 seconds; the shared publish adapter
    # sets the pause to 0, so this is the test that holds the real window.
    assert release.READBACK_PAUSE * (release.READBACK_ATTEMPTS - 1) == 55


def test_a_readback_that_never_settles_stops_instead_of_waiting_forever():
    waits = []

    assert release._settled(lambda: False, pause=waits.append, attempts=3) is False
    assert len(waits) == 2, "it waits between attempts, never after the last one"


def test_a_pypi_readback_that_answers_on_its_tenth_read_still_settles():
    """PyPI served 0.7.3 and 0.7.4 later than four reads five seconds apart, so
    both releases recorded the wheel unconfirmed and needed a second stage2b."""
    answers = iter([False] * 9 + [True])

    assert release._settled(lambda: next(answers), pause=lambda seconds: None) is True


# --- what the 0.7.4 release cost -------------------------------------------------

def _registry_login(version="0.5.2"):
    (step,) = [s for s in release.plan(version) if s.name == "registry"]
    return step.commands[0]


def test_the_registry_login_takes_the_gh_token_and_starts_no_device_flow(tmp_path, monkeypatch):
    """A bare `mcp-publisher login github` waits for a person to type a device
    code; the 0.7.4 registry stage sat there until the process was stopped."""
    monkeypatch.setattr(release, "_gh_token", lambda: "T0KEN")

    argv = release._arguments(_registry_login(), _tree(tmp_path))

    assert argv[1:] == ["login", "github", "--token", "T0KEN"]


def test_the_registry_login_never_prints_the_token(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(release, "_gh_token", lambda: "T0KEN")
    ran = []
    monkeypatch.setattr(release.subprocess, "run", lambda argv, **kw: ran.append(argv))

    release._execute(_registry_login(), _tree(tmp_path), dry_run=False)

    assert ran and "T0KEN" in ran[0]
    assert "T0KEN" not in capsys.readouterr().out


def test_the_registry_login_refuses_when_gh_has_no_token(tmp_path, monkeypatch):
    monkeypatch.setattr(release, "_gh_token", lambda: "")

    with pytest.raises(release.ReleaseError, match="gh auth login"):
        release._arguments(_registry_login(), _tree(tmp_path))


def test_pages_stays_confirmed_after_main_moves_past_the_release(tmp_path):
    """The newest Pages build is whatever landed last. Comparing it to the release
    commit went red the moment the next commit shipped, which is every release: the
    question is whether the live site carries the release, not whether it is it."""
    root = _tree(tmp_path)
    release.bump(root, "0.5.2", date="2026-09-06")
    later = dict(_live("0.5.2"))
    later["https://api.github.com/repos/JeanFrancoisGagne/crapkit/pages/builds"] = json.dumps(
        {"status": "built", "commit": "1ater0000000000"})

    rows = release.verify(root, "0.5.2", fetch=_fetch(later), git_tag=lambda: "v0.5.2",
                          tag_commit=lambda: COMMIT, gh_release=lambda v: f"v{v}",
                          contains=lambda ancestor, built: (ancestor, built) == (COMMIT, "1ater0000000000"))

    pages = next(r for r in rows if r.surface == "Pages")
    assert pages.ok, pages


def test_pages_is_refused_when_the_built_commit_does_not_carry_the_release(tmp_path):
    root = _tree(tmp_path)
    release.bump(root, "0.5.2", date="2026-09-06")

    rows = release.verify(root, "0.5.2", fetch=_fetch(_live("0.5.2")), git_tag=lambda: "v0.5.2",
                          tag_commit=lambda: COMMIT, gh_release=lambda v: f"v{v}",
                          contains=lambda ancestor, built: False)

    pages = next(r for r in rows if r.surface == "Pages")
    assert not pages.ok, pages
