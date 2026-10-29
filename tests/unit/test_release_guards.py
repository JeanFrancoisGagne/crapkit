"""Release commands require current repository proof before side effects."""
import hashlib
import json
import shlex
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from crapkit.store import SnapshotStore
from test_release_tool import ROOT, _tree, release
from repo_copy import copy_repo

NPM_WORKFLOW = Path(".github") / "workflows" / "npm-publish.yml"


def git(root, *arguments):
    return subprocess.run(["git", *arguments], cwd=root, check=True,
                          capture_output=True, text=True).stdout.strip()


def repo(tmp_path, *, bumped=False):
    seed = tmp_path.parent / ("release-seed-bumped" if bumped else "release-seed")
    if not seed.exists():
        seed.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=seed.parent) as directory:
            _fresh_repo(Path(directory), bumped=bumped)
            Path(directory).rename(seed)
    root = tmp_path / "repo"
    copy_repo(seed / "repo", root)
    copy_repo(seed / "remote.git", tmp_path / "remote.git")
    git(root, "remote", "set-url", "origin", str(tmp_path / "remote.git"))
    return root


def _fresh_repo(tmp_path, *, bumped=False):
    root = _tree(tmp_path)
    (root / ".gitignore").write_text(".crapkit/\ndist/\n", encoding="utf-8")
    if bumped:
        release.bump(root, "0.5.2")
    git(root, "init", "-b", "main")
    git(root, "config", "user.name", "Release Test")
    git(root, "config", "user.email", "release@example.test")
    git(root, "add", ".")
    git(root, "commit", "-qm", "fixture")
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
    git(root, "remote", "add", "origin", str(remote))
    git(root, "push", "-qu", "origin", "main")
    return root


def capture(monkeypatch, *, effect=None):
    commands = []

    def execute(command, root, dry_run):
        commands.append(command)
        if effect:
            effect(command, root)

    monkeypatch.setattr(release, "_execute", execute)
    return commands


@pytest.mark.parametrize("state", ["dirty", "branch", "behind", "diverged"])
def test_stage1_refuses_before_any_release_command(tmp_path, monkeypatch, state):
    root = repo(tmp_path)
    if state == "dirty":
        (root / "unrelated.txt").write_text("keep me", encoding="utf-8")
    elif state == "branch":
        git(root, "switch", "-c", "feature")
    else:
        _advance_remote(tmp_path, root, state)
    commands = capture(monkeypatch)
    with pytest.raises(release.ReleaseError):
        release.run("stage1", "0.5.2", root)
    assert commands == []


def _advance_remote(tmp_path, root, state):
    other = tmp_path / "other"
    git(tmp_path, "clone", "--quiet", "--branch", "main", str(tmp_path / "remote.git"), str(other))
    git(other, "config", "user.name", "Another Release")
    git(other, "config", "user.email", "another@example.test")
    git(other, "commit", "--allow-empty", "-qm", "remote advanced")
    git(other, "push", "--quiet", "origin", "main")
    git(root, "fetch", "--quiet", "origin", "main")
    if state == "diverged":
        git(root, "commit", "--allow-empty", "-qm", "local candidate")


def test_publish_refuses_without_a_verify_receipt(tmp_path, monkeypatch):
    root = repo(tmp_path, bumped=True)
    git(root, "tag", "v0.5.2")
    commands = capture(monkeypatch)
    with pytest.raises(release.ReleaseError):
        release.run("stage2b", "0.5.2", root)
    assert commands == []


def test_stage1_prepares_unpublished_descendant_without_publishing(tmp_path, monkeypatch):
    root = repo(tmp_path)
    remote_before = git(tmp_path / "remote.git", "rev-parse", "refs/heads/main")
    git(root, "commit", "--allow-empty", "-qm", "verified candidate remains local")
    commands = capture(monkeypatch)
    release.run("stage1", "0.5.2", root)
    assert commands
    assert not any(tuple(command[:2]) == ("git", "push") for command in commands)
    assert git(tmp_path / "remote.git", "rev-parse", "refs/heads/main") == remote_before


def test_contract_stage_never_takes_over_an_existing_tag(tmp_path, monkeypatch):
    root = repo(tmp_path, bumped=True)
    git(root, "tag", "v0.5.2")
    commands = capture(monkeypatch)
    with pytest.raises(release.ReleaseError):
        release.run("stage2a", "0.5.2", root)
    assert commands == []
    assert git(root, "rev-parse", "v0.5.2") == git(root, "rev-parse", "HEAD")


def tag_command(command, root):
    words = shlex.split(command) if isinstance(command, str) else command
    if words[:2] == ["git", "tag"] or tuple(words[:2]) == ("git", "tag"):
        git(root, *words[1:])


def tagged(root, monkeypatch):
    """Stage 2a: the local tag and its contract run."""
    capture(monkeypatch, effect=tag_command)
    release.run("stage2a", "0.5.2", root)


def contracts(root, monkeypatch):
    """Stage 2a, then the candidate stage: the tagged release with its wheel and
    sdist built once and parked on a draft GitHub release, ready for verify."""
    from test_release_recovery import publish_adapter
    tagged(root, monkeypatch)
    with monkeypatch.context() as candidate:
        # GitHub's releases outlive this adapter in a file beside the bare remote;
        # its fakes do not outlive the stage.
        publish_adapter(root, candidate)
        release.run("candidate", "0.5.2", root)


def passing_lanes():
    return {"py": {"exit_code": 0, "failures": [], "tests_total": 2,
                   "tests_skipped": 0, "parser": "coveragepy", "scopes": ["src"],
                   "artifact_sha256": "a" * 64, "results_artifact_sha256": "b" * 64}}


def ledger(root, *, head=None, kind="verify", ok=1, findings=0, lanes=None):
    path = root / ".crapkit" / "crap.sqlite"
    path.parent.mkdir(exist_ok=True)
    store = SnapshotStore(path)
    try:
        run_id = store.write_run(commit=head or git(root, "rev-parse", "HEAD"), rows=[],
                                 tool_versions={}, kind=kind,
                                 lanes=passing_lanes() if lanes is None else lanes)
        store.set_verdict_ok(run_id, ok, findings=findings)
        return run_id
    finally:
        store._conn.close()


def test_successful_contracts_record_the_exact_release_tree(tmp_path, monkeypatch):
    root = repo(tmp_path, bumped=True)
    contracts(root, monkeypatch)
    receipt = json.loads((root / ".crapkit" / "release-receipt.json").read_text())
    assert receipt["head"] == git(root, "rev-parse", "HEAD")
    assert receipt["version"] == "0.5.2"
    assert receipt["contracts_sha256"]


@pytest.mark.parametrize("state", ["no-row", "failed", "partial", "wrong-head", "stale"])
def test_verify_zero_exit_is_insufficient_without_a_new_full_pass(tmp_path, monkeypatch, state):
    root = repo(tmp_path, bumped=True)
    contracts(root, monkeypatch)
    if state == "stale":
        ledger(root)

    def result(command, root):
        if state == "failed":
            ledger(root, ok=0, findings=1)
        elif state == "partial":
            ledger(root, kind="verify-diff")
        elif state == "wrong-head":
            ledger(root, head="a" * 40)

    capture(monkeypatch, effect=result)
    with pytest.raises(release.ReleaseError):
        release.run("verify", "0.5.2", root)


def verified(root, monkeypatch):
    contracts(root, monkeypatch)
    capture(monkeypatch, effect=lambda command, root: ledger(root))
    release.run("verify", "0.5.2", root)


def test_publish_accepts_only_the_recorded_full_verify_run(tmp_path, monkeypatch):
    from test_release_recovery import publish_adapter
    root = repo(tmp_path, bumped=True)
    verified(root, monkeypatch)
    adapter = publish_adapter(root, monkeypatch)
    release.run("stage2b", "0.5.2", root)
    assert "push" in adapter.events


@pytest.mark.parametrize("change", ["replace", "delete", "unrecorded"])
def test_stage2b_refuses_an_npm_tarball_that_is_not_the_candidate_s_before_any_push(tmp_path, monkeypatch, change):
    """The tarball npm would publish is the one the candidate stage packed and
    the gates ran beside: the push waits on its sha256, as on the draft's."""
    from test_release_recovery import TARBALL, publish_adapter, receipt
    root = repo(tmp_path, bumped=True)
    verified(root, monkeypatch)
    adapter = publish_adapter(root, monkeypatch)
    path = root / ".crapkit" / "release-dist" / TARBALL
    recorded = receipt(root)["npm_artifact"][TARBALL]
    if change == "replace":
        path.write_bytes(b"another tarball")
    elif change == "delete":
        path.unlink()
    else:
        saved = receipt(root)
        del saved["npm_artifact"]
        (root / ".crapkit" / "release-receipt.json").write_text(json.dumps(saved), encoding="utf-8")
    remote = tmp_path / "remote.git"
    main = git(remote, "rev-parse", "refs/heads/main")

    with pytest.raises(release.ReleaseError) as refused:
        release.run("stage2b", "0.5.2", root)

    found = {"replace": "sha256 " + hashlib.sha256(b"another tarball").hexdigest(), "delete": "no file"}
    redo = "rerun `python tools/release/release.py run candidate 0.5.2`"
    assert str(refused.value) == ("the release receipt records no npm tarball; " + redo if change == "unrecorded" else
                                  f".crapkit/release-dist/{TARBALL} holds {found[change]}, and the release receipt "
                                  f"records sha256 {recorded}; restore the confirmed bytes, or {redo}")
    assert adapter.events == []
    assert git(remote, "rev-parse", "refs/heads/main") == main and git(remote, "tag", "--list") == ""


@pytest.mark.parametrize("state", ["failed-later", "head-moved", "dirty", "tag-moved"])
def test_publish_rechecks_proof_at_its_own_boundary(tmp_path, monkeypatch, state):
    root = repo(tmp_path, bumped=True)
    verified(root, monkeypatch)
    if state == "failed-later":
        ledger(root, ok=0, findings=1)
    elif state == "head-moved":
        git(root, "commit", "--allow-empty", "-qm", "new head")
    elif state == "dirty":
        (root / "extra.txt").write_text("concurrent edit", encoding="utf-8")
    else:
        git(root, "tag", "-d", "v0.5.2")
    commands = capture(monkeypatch)
    with pytest.raises(release.ReleaseError):
        release.run("stage2b", "0.5.2", root)
    assert commands == []


def test_release_command_arguments_reach_the_child_literally(tmp_path, monkeypatch):
    monkeypatch.setenv("RELEASE_VALUE", "expanded")
    values = ["%RELEASE_VALUE%", 'a" & echo no', "two words"]
    script = "import json,sys; from pathlib import Path; Path('args.json').write_text(json.dumps(sys.argv[1:]))"
    release._execute((sys.executable, "-c", script, *values), tmp_path, False)
    assert json.loads((tmp_path / "args.json").read_text()) == values


def test_an_unexpected_stage1_file_is_never_staged(tmp_path, monkeypatch):
    root = repo(tmp_path)

    def concurrent_change(command, root):
        (root / "unrelated.txt").write_text("another writer", encoding="utf-8")

    commands = capture(monkeypatch, effect=concurrent_change)
    with pytest.raises(release.ReleaseError):
        release.run("stage1", "0.5.2", root)
    assert not any("git add" in str(command) for command in commands)


def test_failed_verify_rerun_invalidates_previous_permission(tmp_path, monkeypatch):
    root = repo(tmp_path, bumped=True)
    verified(root, monkeypatch)

    def fail(command, root):
        raise subprocess.CalledProcessError(1, command)

    capture(monkeypatch, effect=fail)
    with pytest.raises(release.ReleaseError):
        release.run("verify", "0.5.2", root)
    commands = capture(monkeypatch)
    with pytest.raises(release.ReleaseError):
        release.run("stage2b", "0.5.2", root)
    assert commands == []


@pytest.mark.parametrize("replace_tag", [False, True])
def test_failed_contracts_remove_only_the_tag_the_stage_created(tmp_path, monkeypatch, replace_tag):
    root = repo(tmp_path, bumped=True)

    def fail_contracts(command, root):
        tag_command(command, root)
        if "pytest" in command:
            if replace_tag:
                git(root, "commit", "--allow-empty", "-qm", "new owner")
                git(root, "tag", "-f", "v0.5.2")
            raise subprocess.CalledProcessError(1, command)

    capture(monkeypatch, effect=fail_contracts)
    with pytest.raises(release.ReleaseError):
        release.run("stage2a", "0.5.2", root)
    assert bool(git(root, "tag", "--list", "v0.5.2")) is replace_tag
    assert not (root / ".crapkit" / "release-receipt.json").exists()


def test_distribution_arguments_expand_checked_files_literally(tmp_path):
    dist = tmp_path / ".crapkit/release-dist"
    dist.mkdir(parents=True)
    for name in ("pkg with spaces.whl", "pkg.tar.gz"):
        (dist / name).write_text("fixture", encoding="utf-8")
    script = "import json,sys; from pathlib import Path; Path('args.json').write_text(json.dumps(sys.argv[1:]))"
    release._execute((sys.executable, "-c", script, ".crapkit/release-dist/*"), tmp_path, False)
    actual = json.loads((tmp_path / "args.json").read_text())
    assert [Path(path).name for path in actual] == ["pkg with spaces.whl", "pkg.tar.gz"]


def test_distribution_reads_refuse_a_redirected_directory(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    keep = outside / "keep.txt"
    keep.write_bytes(b"keep")
    try:
        (tmp_path / ".crapkit").mkdir()
        (tmp_path / ".crapkit/release-dist").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("this account cannot create directory symlinks")
    with pytest.raises(release.ReleaseError):
        release._execute((sys.executable, "-c", "pass", ".crapkit/release-dist/*"), tmp_path, False)
    assert keep.read_bytes() == b"keep"


def test_stage1_stages_only_declared_release_files(tmp_path, monkeypatch):
    root = repo(tmp_path)
    commands = capture(monkeypatch)
    release.run("stage1", "0.5.2", root)
    staging = next(command for command in commands if command[:2] == ("git", "add"))
    assert staging == ("git", "add", "--", *release.RELEASE_FILES)
    assert all(command[0] == sys.executable for command in commands if command[0] != "git")


@pytest.mark.parametrize("state", ["wrong-version", "branch", "dirty"])
def test_contracts_require_the_requested_version_on_clean_main(tmp_path, monkeypatch, state):
    root = repo(tmp_path, bumped=state != "wrong-version")
    if state == "branch":
        git(root, "switch", "-c", "feature")
    if state == "dirty":
        (root / "README.md").write_text("dirty", encoding="utf-8")
    commands = capture(monkeypatch)
    assert release.main(["run", "stage2a", "0.5.2", "--repo", str(root)]) == 1
    assert commands == []


# --- check: the workflow stage 2b publishes the npm package through ----------------------------

NPM_LINES = {
    "missing": "npm: .github/workflows/npm-publish.yml is missing; stage 2b dispatches it to publish the npm "
               "package through npm trusted publishing",
    "no-id-token": "npm: .github/workflows/npm-publish.yml grants no id-token: write; npm trusted publishing "
                   "takes only the job's OIDC token, which that permission lets GitHub issue",
}


def _npm_workflow_changed(root, change):
    workflow = root / NPM_WORKFLOW
    if change == "missing":
        workflow.unlink()
    elif change == "no-id-token":
        workflow.write_text(workflow.read_text(encoding="utf-8").replace("id-token: write", "id-token: none"),
                            encoding="utf-8")
    return root


def _check(root, monkeypatch, capsys):
    monkeypatch.setattr(release, "preflight", lambda: [])
    code = release.main(["check", "0.9.0", "--repo", str(root)])
    return code, capsys.readouterr().out.splitlines()


@pytest.mark.parametrize("change", sorted(NPM_LINES))
def test_check_refuses_a_tree_without_the_npm_workflow_or_its_id_token_in_one_line(tmp_path, monkeypatch, capsys,
                                                                                   change):
    root = _npm_workflow_changed(_tree(tmp_path, version="0.8.1", heading="0.9.0"), change)

    assert _check(root, monkeypatch, capsys) == (1, [NPM_LINES[change]])


def test_check_passes_a_tree_whose_npm_workflow_grants_id_token_write(tmp_path, monkeypatch, capsys):
    root = _tree(tmp_path, version="0.8.1", heading="0.9.0")

    assert _check(root, monkeypatch, capsys) == (0, ["ok: every surface at 0.8.1, 0.9.0 next"])


def test_the_readme_quotes_each_npm_line_check_prints(tmp_path):
    readme = (ROOT / "tools" / "release" / "README.md").read_text(encoding="utf-8").splitlines()
    lines = [line for change in sorted(NPM_LINES)
             for line in release.npm_preflight(_npm_workflow_changed(_tree(tmp_path / change), change))]

    assert lines == [NPM_LINES[change] for change in sorted(NPM_LINES)]
    assert [line for line in lines if line not in readme] == []


def test_no_publish_token_is_named_by_the_release_tool_or_its_readme():
    """npm trusts the workflow's OIDC token: nothing on the release machine holds an npm credential."""
    for path in ("tools/release/release.py", "tools/release/README.md"):
        assert "NPM_TOKEN" not in (ROOT / path).read_text(encoding="utf-8"), path


def test_pages_is_checked_against_the_commit_the_release_tag_names(tmp_path):
    """Pages publishes no version string, so `verify` compares the site's newest
    build against the tagged commit. Reading that commit from the tag, not from
    HEAD, is what keeps the answer true after main has moved on."""
    root = _fresh_repo(tmp_path, bumped=True)
    git(root, "tag", "v0.5.2")
    tagged = git(root, "rev-parse", "HEAD")
    git(root, "commit", "-q", "--allow-empty", "-m", "main moves past the release")

    assert release._tag_commit(root, "0.5.2") == tagged
    assert git(root, "rev-parse", "HEAD") != tagged
