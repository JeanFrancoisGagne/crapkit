"""Release commands and receipt readbacks address the same public services."""
import json
import subprocess

import pytest

from test_release_guards import git, repo, tagged, verified
from test_release_recovery import BRANCH, VERSION, publish_adapter, receipt
from test_release_tool import ROOT, _tree, release


UPLOAD = "https://upload.pypi.org/legacy/"
NPM_REGISTRY = "https://registry.npmjs.org/"
REPOSITORY = "github.com/JeanFrancoisGagne/crapkit"


def option(command, flag, default):
    return command[command.index(flag) + 1] if flag in command else default


@pytest.mark.parametrize("surface", ["pypi", "github", "pages", "npm"])
def test_stage2b_ignores_external_cli_destination_overrides(tmp_path, monkeypatch, surface):
    root = repo(tmp_path, bumped=True)
    verified(root, monkeypatch)
    adapter = publish_adapter(root, monkeypatch)
    monkeypatch.setenv("TWINE_REPOSITORY_URL", "https://packages.example.invalid/legacy/")
    monkeypatch.setenv("npm_config_registry", "https://packages.example.invalid/npm/")
    monkeypatch.setenv("GH_REPO", "example.invalid/other/project")
    monkeypatch.setenv("GH_HOST", "example.invalid")
    writes = []

    def execute(command, root, dry_run):
        target = None
        expected = None
        if surface == "pypi" and "twine" in command and "upload" in command:
            target = option(command, "--repository-url", "https://packages.example.invalid/legacy/")
            expected = UPLOAD
        if surface == "github" and command[:2] == ("gh", "release"):
            target = option(command, "--repo", "example.invalid/other/project")
            expected = REPOSITORY
        if surface == "pages" and command[:2] == ("gh", "api"):
            target = option(command, "--hostname", "example.invalid")
            expected = "github.com"
        if surface == "npm" and command[:3] == ("gh", "workflow", "run"):
            target = option(command, "--repo", "example.invalid/other/project")
            expected = REPOSITORY
        if target is not None:
            writes.append(target)
            if target != expected:
                return  # The other service accepts bytes; canonical readback stays absent.
        adapter.execute(command, root, dry_run)

    monkeypatch.setattr(release, "_execute", execute)
    release.run("stage2b", VERSION, root)
    assert writes == [{"pypi": UPLOAD, "github": REPOSITORY, "pages": "github.com", "npm": REPOSITORY}[surface]] * {
        "pypi": 2, "github": 1, "pages": 1, "npm": 1}[surface]
    assert receipt(root)["pending"] == []


@pytest.mark.parametrize("mode", ["fetch", "push", "multiple-push", "instead-of", "push-instead-of"])
def test_stage2b_refuses_git_destinations_outside_readback_repository(tmp_path, monkeypatch, mode):
    root = repo(tmp_path, bumped=True)
    verified(root, monkeypatch)
    adapter = publish_adapter(root, monkeypatch)
    # The Git identity reads are real. No publication command may reach the adapter.
    if mode == "fetch":
        git(root, "remote", "set-url", "origin", "https://github.com/other/project.git")
    elif mode in ("instead-of", "push-instead-of"):
        git(root, "remote", "set-url", "origin", "https://github.com/JeanFrancoisGagne/crapkit.git")
        option_name = "insteadOf" if mode == "instead-of" else "pushInsteadOf"
        git(root, "config", "url.https://github.com/other/." + option_name,
            "https://github.com/JeanFrancoisGagne/")
    else:
        git(root, "remote", "set-url", "origin", "https://github.com/JeanFrancoisGagne/crapkit.git")
        git(root, "remote", "set-url", "--push", "origin", "https://github.com/other/project.git")
        if mode == "multiple-push":
            git(root, "remote", "set-url", "--add", "--push", "origin",
                "git@github.com:JeanFrancoisGagne/crapkit.git")
    current_git = release._git

    def read(root, *args):
        return git(root, *args) if args[:2] == ("remote", "get-url") else current_git(root, *args)

    monkeypatch.setattr(release, "_git", read)
    monkeypatch.setattr(release, "_execute", lambda *args: pytest.fail("command ran before destination admission"))
    with pytest.raises(release.ReleaseError, match="origin.*github.com/JeanFrancoisGagne/crapkit"):
        release.run("stage2b", VERSION, root)
    assert adapter.events == []


@pytest.mark.parametrize("url", [
    "https://github.com/JeanFrancoisGagne/crapkit.git",
    "https://github.com/jeanfrancoisgagne/crapkit",
    "git@github.com:JeanFrancoisGagne/crapkit.git",
    "ssh://git@github.com/JeanFrancoisGagne/crapkit.git",
])
def test_stage2b_accepts_canonical_https_and_ssh_git_identity(tmp_path, monkeypatch, url):
    root = repo(tmp_path, bumped=True)
    verified(root, monkeypatch)
    adapter = publish_adapter(root, monkeypatch)
    current_git = release._git
    monkeypatch.setattr(release, "_git", lambda root, *args:
                        url if args[:2] == ("remote", "get-url") else current_git(root, *args))
    release.run("stage2b", VERSION, root)
    assert adapter.events.count("push") == 1


def test_printed_plan_pins_the_same_service_destinations():
    steps = {step.name: step for step in release.plan(VERSION)}
    assert option(steps["pypi"].commands[0], "--repository-url", None) == UPLOAD
    for command in steps["github release"].commands:
        assert option(command, "--repo", None) == REPOSITORY
    assert option(steps["pages"].commands[0], "--hostname", None) == "github.com"
    assert steps["npm"].commands == (("gh", "workflow", "run", "npm-publish.yml", "--repo", REPOSITORY,
                                      "--ref", f"v{VERSION}", "-f", f"version={VERSION}",
                                      "-f", "sha256=$(the receipt's npm tarball sha256)",
                                      "-f", f"tarball=$(base64 .crapkit/release-dist/crapkit-{VERSION}.tgz)"),)


def test_the_npm_readback_reads_the_registry_the_workflow_publishes_to(monkeypatch):
    yaml = pytest.importorskip("yaml")
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "npm-publish.yml").read_text(encoding="utf-8"))
    (setup,) = [step for job in workflow["jobs"].values() for step in job["steps"]
                if step.get("uses", "").startswith("actions/setup-node@")]
    asked = []

    def remote_json(url, *, absent=False):
        asked.append((url, absent))
        return None

    monkeypatch.setattr(release, "_remote_json", remote_json)

    assert release._npm_published(VERSION, "sha512-x") is False
    assert asked == [(f"{NPM_REGISTRY}crapkit/{VERSION}", True)]
    assert NPM_REGISTRY == setup["with"]["registry-url"] + "/"


def test_every_gh_release_command_of_the_candidate_stage_and_stage2b_names_the_repository():
    commands = [command for step in release.plan(VERSION) if step.stage in ("candidate", "stage2b")
                for command in step.commands if command[:2] == ("gh", "release")]

    assert [command[2] for command in commands] == ["delete", "create", "upload", "edit"]
    assert all(option(command, "--repo", None) == REPOSITORY for command in commands)


def test_the_scratch_branch_push_and_delete_name_origin_and_the_full_ref():
    """Naming the remote and the whole ref leaves no room for a local branch's
    push config or an abbreviated ref to send the commit elsewhere."""
    steps = {step.name: step for step in release.plan(VERSION)}

    assert steps["branch"].commands == (("git", "push", "-q", "origin", f"+v{VERSION}^{{commit}}:{BRANCH}"),)
    assert steps["branch delete"].commands == (("git", "push", "-q", "origin", "--delete", BRANCH),)


def test_the_candidate_stage_ignores_external_cli_destination_overrides(tmp_path, monkeypatch):
    root = repo(tmp_path, bumped=True)
    tagged(root, monkeypatch)
    adapter = publish_adapter(root, monkeypatch)
    monkeypatch.setenv("GH_REPO", "example.invalid/other/project")
    monkeypatch.setenv("GH_HOST", "example.invalid")
    git(root, "config", "branch.main.pushRemote", "elsewhere")
    git(root, "config", "remote.pushDefault", "elsewhere")
    sent = []

    def execute(command, root, dry_run, capture=False):
        sent.append(command)
        return adapter.execute(command, root, dry_run, capture)

    monkeypatch.setattr(release, "_execute", execute)
    release.run("candidate", VERSION, root)

    gh = [command for command in sent if command[0] == "gh"]
    assert [command[:3] for command in gh] == [("gh", "release", "create"), ("gh", "release", "upload"),
                                               ("gh", "release", "upload")]
    assert all(option(command, "--repo", None) == REPOSITORY for command in gh)
    assert [command for command in sent if command[:2] == ("git", "push")] == [
        ("git", "push", "-q", "origin", f"+v{VERSION}^{{commit}}:{BRANCH}")]
    assert git(tmp_path / "remote.git", "rev-parse", BRANCH) == git(root, "rev-parse", "HEAD")
    assert receipt(root)["github_release_id"] == adapter.draft()["id"]


def test_the_candidate_stage_refuses_an_origin_outside_the_readback_repository(tmp_path, monkeypatch):
    root = repo(tmp_path, bumped=True)
    tagged(root, monkeypatch)
    adapter = publish_adapter(root, monkeypatch)
    current_git = release._git
    monkeypatch.setattr(release, "_git", lambda root, *args: "https://github.com/other/project.git"
                        if args[:2] == ("remote", "get-url") else current_git(root, *args))

    with pytest.raises(release.ReleaseError, match="origin.*github.com/JeanFrancoisGagne/crapkit"):
        release.run("candidate", VERSION, root)

    assert adapter.events == ["build", "check"]


def test_verify_queries_the_canonical_github_repository(tmp_path, monkeypatch):
    root = _tree(tmp_path, version=VERSION)
    monkeypatch.setenv("GH_REPO", "example.invalid/other/project")
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, f"https://{REPOSITORY}/releases/tag/v{VERSION}\n", "")

    monkeypatch.setattr(release.subprocess, "run", run)
    rows = release.verify(root, VERSION, git_tag=lambda: "v" + VERSION,
                          fetch=lambda url: json.dumps({"info": {"version": VERSION}, "servers": []}))
    assert rows[1].ok
    # verify reads the tag's commit for the Pages row first, so pick the gh call
    gh = next(command for command in commands if command and command[0] == "gh")
    assert option(gh, "--repo", None) == REPOSITORY
