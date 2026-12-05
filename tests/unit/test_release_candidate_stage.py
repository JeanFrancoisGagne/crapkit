"""The candidate stage builds the release's bytes once, before the gates.

`release.py run candidate VERSION` sits between stage 2a's tag and verify. It
builds the wheel and sdist into .crapkit/release-dist, runs `twine check`, and
records each file's sha256 in the receipt's `artifacts`; it packs npm/ beside
them once and records the tarball's sha256 as `npm_artifact`. It pushes the tag
commit to the deploy stage's scratch branch `deploy-release/VERSION` and makes a
draft GitHub release vVERSION at that commit with both files, and it records
the draft's id only when GitHub's asset digests equal the receipt. main and the
tag stay local until stage 2b, which builds nothing: the bytes PyPI and the
GitHub release serve are the bytes the gates judged.

These tests drive `release.run` with the publication adapter's `_execute` and
`_remote_json`; GitHub's releases live in a file beside the bare remote.
"""
import json

import pytest

from test_release_guards import git, repo, tagged
from test_release_recovery import ARTIFACTS, BRANCH, EXPECTED, VERSION, publish_adapter, receipt
from test_release_tool import _tree, release

WHEEL, SDIST = sorted(ARTIFACTS)
REDO = f"rerun `python tools/release/release.py run candidate {VERSION}`"
UPLOADS = ["github:" + WHEEL, "github:" + SDIST]


@pytest.fixture
def tag(tmp_path, monkeypatch):
    """A bumped repo after stage 2a, the remote's main and tags as they were, and
    the adapter the candidate stage runs through."""
    root = repo(tmp_path, bumped=True)
    tagged(root, monkeypatch)
    remote = tmp_path / "remote.git"
    before = git(remote, "for-each-ref", "--format=%(refname) %(objectname)")
    return root, remote, before, publish_adapter(root, monkeypatch)


def _remote_branch(remote):
    return git(remote, "for-each-ref", "--format=%(objectname)", BRANCH)


# --- a first run ---------------------------------------------------------------------------------

def test_a_first_run_builds_records_pushes_the_branch_and_makes_the_draft(tag):
    root, remote, before, adapter = tag
    head = git(root, "rev-parse", "HEAD")

    release.run("candidate", VERSION, root)

    assert adapter.events == ["build", "check", "branch", "github:create", *UPLOADS]
    saved = receipt(root)
    draft = adapter.draft()
    assert saved["artifacts"] == EXPECTED == adapter.assets()
    assert saved["github_release_id"] == draft["id"]
    assert (draft["draft"], draft["target_commitish"]) == (True, head)
    assert draft["body"] == release.notes(root, VERSION)
    assert _remote_branch(remote) == head


def test_main_and_the_tag_stay_local(tag):
    root, remote, before, adapter = tag

    release.run("candidate", VERSION, root)

    after = git(remote, "for-each-ref", "--format=%(refname) %(objectname)")
    assert set(after.splitlines()) - set(before.splitlines()) == {f"{BRANCH} {git(root, 'rev-parse', 'HEAD')}"}
    assert git(remote, "tag", "--list") == ""


# --- reruns --------------------------------------------------------------------------------------

def test_a_retry_with_artifacts_in_the_receipt_reuses_release_dist_and_builds_nothing(tag):
    root, remote, before, adapter = tag
    release.run("candidate", VERSION, root)
    recorded = receipt(root)

    release.run("candidate", VERSION, root)

    assert adapter.events[6:] == ["branch"], "a rerun builds, checks, makes and uploads nothing"
    assert receipt(root) == recorded


def test_a_retry_after_a_failed_build_step_reuses_nothing_it_did_not_record(tag):
    """A refused check records no artifacts, so the next run builds again; one that
    recorded them never does."""
    root, remote, before, adapter = tag
    adapter.fail_after = "branch"
    with pytest.raises(release.ReleaseError, match="branch failed"):
        release.run("candidate", VERSION, root)
    assert receipt(root)["artifacts"] == EXPECTED and "github_release_id" not in receipt(root)

    release.run("candidate", VERSION, root)

    assert adapter.events.count("build") == 1
    assert adapter.events[3:] == ["branch", "github:create", *UPLOADS]


@pytest.mark.parametrize("change", ["replace", "delete", "extra"])
def test_a_changed_local_byte_is_refused_with_the_local_artifacts_message(tag, change):
    root, remote, before, adapter = tag
    release.run("candidate", VERSION, root)
    path = root / release.RELEASE_DIST / WHEEL
    if change == "replace":
        path.write_bytes(b"another wheel")
    elif change == "delete":
        path.unlink()
    else:
        (path.parent / "crapkit-0.5.2-py3-none-win_amd64.whl").write_bytes(b"a third file")
    done = list(adapter.events)

    with pytest.raises(release.ReleaseError) as refused:
        release.run("candidate", VERSION, root)

    assert adapter.events == done
    if change == "replace":
        assert str(refused.value) == ("local release artifact digests differ from the receipt; "
                                      "restore the confirmed bytes")


def test_a_draft_missing_one_asset_gets_that_asset_uploaded_never_an_overwrite(tag):
    root, remote, before, adapter = tag
    release.run("candidate", VERSION, root)
    adapter.github.change(lambda releases: releases[0]["assets"].pop(1))

    release.run("candidate", VERSION, root)

    assert adapter.events[6:] == ["branch", "github:" + SDIST]
    assert adapter.assets() == EXPECTED and receipt(root)["github_release_id"] == adapter.draft()["id"]


def test_a_draft_that_lost_its_id_record_is_deleted_and_made_again(tag):
    """A run that stopped between the create and the record left a draft the
    receipt does not name: the listing finds it, and it goes before a new one."""
    root, remote, before, adapter = tag
    release.run("candidate", VERSION, root)
    saved = receipt(root)
    old = saved.pop("github_release_id")
    (root / ".crapkit/release-receipt.json").write_text(json.dumps(saved), encoding="utf-8")

    release.run("candidate", VERSION, root)

    assert adapter.events[6:] == ["branch", "github:delete", "github:create", *UPLOADS]
    assert adapter.draft()["id"] == receipt(root)["github_release_id"] != old


# --- the draft readback --------------------------------------------------------------------------

def test_a_draft_whose_digest_differs_is_refused_naming_the_file_and_both_digests(tag):
    """GitHub stores other bytes than the upload sent: the stage stops and
    records no id, so stage 2b cannot read the draft as the candidate's."""
    root, remote, before, adapter = tag
    adapter.corrupt = True

    with pytest.raises(release.ReleaseError) as refused:
        release.run("candidate", VERSION, root)

    stored = adapter.assets()[WHEEL]
    assert str(refused.value) == (
        f"the draft v{VERSION} holds {WHEEL} with sha256 {stored}, and the release receipt records "
        f"{EXPECTED[WHEEL]}; delete it from the draft, then {REDO}")
    assert adapter.events[-1] == "github:" + WHEEL, "the stage stops at the first differing file"
    assert "github_release_id" not in receipt(root)


def test_a_draft_with_a_third_asset_is_refused_naming_it(tag):
    root, remote, before, adapter = tag
    release.run("candidate", VERSION, root)
    adapter.github.change(lambda releases: releases[0]["assets"].append(
        {"name": "crapkit-0.5.2-py3-none-win_amd64.whl", "digest": "sha256:" + "2" * 64}))

    with pytest.raises(release.ReleaseError) as refused:
        release.run("candidate", VERSION, root)

    assert str(refused.value) == (
        f"the draft v{VERSION} holds crapkit-0.5.2-py3-none-win_amd64.whl, which the release receipt "
        f"does not list; delete it from the draft, then {REDO}")
    assert adapter.events[6:] == ["branch"]


def test_a_draft_without_github_digests_is_read_through_a_download(tag, monkeypatch):
    """An asset GitHub states no digest for is downloaded and hashed by `_github_digest`."""
    root, remote, before, adapter = tag
    adapter.legacy = True
    downloaded = []

    def download(url):
        downloaded.append(url)
        return EXPECTED[url.rsplit("/", 1)[1]]

    monkeypatch.setattr(release, "_download_sha256", download)

    release.run("candidate", VERSION, root)

    assert receipt(root)["github_release_id"] == adapter.draft()["id"]
    assert set(downloaded) == {"https://assets.example.test/" + name for name in ARTIFACTS}


def test_an_upload_that_never_reads_back_stops_the_stage(tag, monkeypatch):
    root, remote, before, adapter = tag
    execute = adapter.execute

    def lost(command, root, dry_run, capture=False):
        if command[:3] != ("gh", "release", "upload"):
            return execute(command, root, dry_run, capture)

    monkeypatch.setattr(release, "_execute", lost)

    with pytest.raises(release.ReleaseError, match=f"{WHEEL}: the draft v{VERSION} does not list it after "
                                                   "the upload"):
        release.run("candidate", VERSION, root)

    assert "github_release_id" not in receipt(root)


def test_a_create_that_never_reads_back_stops_the_stage(tag, monkeypatch):
    root, remote, before, adapter = tag
    execute = adapter.execute
    monkeypatch.setattr(release, "_execute", lambda command, root, dry_run, capture=False: None
                        if command[:3] == ("gh", "release", "create") else execute(command, root, dry_run, capture))

    with pytest.raises(release.ReleaseError, match=f"gh made no draft v{VERSION} that GitHub lists; "):
        release.run("candidate", VERSION, root)


def test_two_drafts_after_the_create_are_refused_by_id(tag, monkeypatch):
    root, remote, before, adapter = tag
    execute = adapter.execute

    def twice(command, root, dry_run, capture=False):
        printed = execute(command, root, dry_run, capture)
        if command[:3] == ("gh", "release", "create"):
            adapter.github.add(tag_name="v" + VERSION, target_commitish="elsewhere")
        return printed

    monkeypatch.setattr(release, "_execute", twice)

    with pytest.raises(release.ReleaseError, match=r"GitHub lists 2 drafts v0\.5\.2 \(releases 7001, 7002\)"):
        release.run("candidate", VERSION, root)


def test_the_tags_endpoint_still_refuses_a_draft_and_the_draft_is_read_by_id(monkeypatch):
    """`_github_release` serves the post-publish readback, where a draft is wrong;
    the tags endpoint never returns drafts, so `_draft_release` reads by id only."""
    asked = []
    draft = {"id": 7001, "tag_name": f"v{VERSION}", "draft": True, "assets": []}

    def remote_json(url, *, absent=False):
        asked.append(url)
        return draft

    monkeypatch.setattr(release, "_remote_json", remote_json)

    with pytest.raises(release.ReleaseError, match="GitHub release is a draft"):
        release._github_release(VERSION)
    assert release._draft_release(VERSION, 7001) == draft
    assert asked[1] == "https://api.github.com/repos/JeanFrancoisGagne/crapkit/releases/7001"
    with pytest.raises(release.ReleaseError, match=f"names v0.5.1, not v{VERSION}"):
        draft["tag_name"] = "v0.5.1"
        release._draft_release(VERSION, 7001)


def test_the_listing_reader_takes_a_list_and_every_other_read_an_object(monkeypatch):
    import io

    monkeypatch.setattr(release.urllib.request, "urlopen", lambda request, timeout: io.BytesIO(b"[]"))
    assert release._remote_json(release.RELEASES_URL, listing=True) == []
    with pytest.raises(release.ReleaseError, match="expected a JSON object"):
        release._remote_json(release.RELEASES_URL)
    monkeypatch.setattr(release.urllib.request, "urlopen", lambda request, timeout: io.BytesIO(b"{}"))
    with pytest.raises(release.ReleaseError, match="expected a JSON list"):
        release._remote_json(release.RELEASES_URL, listing=True)


# --- the marks amendment -------------------------------------------------------------------------

def _amend(root, monkeypatch):
    """What the marks stop prints, then stage 2a again at the new HEAD."""
    git(root, "tag", "-d", f"v{VERSION}")
    git(root, "commit", "--amend", "--no-edit", "-q", "--allow-empty", "--date", "2026-10-02T00:00:00")
    tagged(root, monkeypatch)


def test_a_marks_amendment_moves_the_branch_deletes_the_old_draft_and_builds_again(tag, monkeypatch):
    root, remote, before, adapter = tag
    release.run("candidate", VERSION, root)
    old = receipt(root)["github_release_id"]
    _amend(root, monkeypatch)
    head = git(root, "rev-parse", "HEAD")
    assert {"artifacts", "github_release_id"} & receipt(root).keys() == set()
    again = publish_adapter(root, monkeypatch)

    release.run("candidate", VERSION, root)

    assert again.events == ["build", "check", "branch", "github:delete", "github:create", *UPLOADS]
    assert _remote_branch(remote) == head, "a forced update of that one ref"
    draft = again.draft()
    assert draft["id"] == receipt(root)["github_release_id"] != old
    assert draft["target_commitish"] == head and again.assets() == EXPECTED


def test_a_published_release_under_the_tag_is_refused_and_never_deleted(tag):
    root, remote, before, adapter = tag
    published = adapter.github.add(tag_name="v" + VERSION, draft=False, target_commitish="0" * 40)

    with pytest.raises(release.ReleaseError) as refused:
        release.run("candidate", VERSION, root)

    assert str(refused.value) == (f"GitHub already holds a published release v{VERSION} (release "
                                  f"{published['id']}); the candidate stage never deletes a published release")
    assert adapter.events == ["build", "check", "branch"]
    assert adapter.draft() == published


def test_a_recorded_draft_that_was_published_is_refused(tag):
    root, remote, before, adapter = tag
    release.run("candidate", VERSION, root)
    adapter.github.change(lambda releases: releases[0].update(draft=False))

    with pytest.raises(release.ReleaseError, match=f"GitHub release 7001 is the published v{VERSION}; "
                                                   "the candidate stage changes no published release"):
        release.run("candidate", VERSION, root)

    assert adapter.events[6:] == ["branch"]


# --- the guard, the plan and --dry-run -----------------------------------------------------------

def test_the_candidate_stage_refuses_a_tree_stage2a_never_tagged(tmp_path, monkeypatch):
    root = repo(tmp_path, bumped=True)
    adapter = publish_adapter(root, monkeypatch)

    with pytest.raises(release.ReleaseError):
        release.run("candidate", VERSION, root)

    assert adapter.events == []


def test_the_chain_runs_the_candidate_stage_between_stage2a_and_verify():
    stages = list(dict.fromkeys(step.stage for step in release.plan(VERSION)))
    candidate = [step for step in release.plan(VERSION) if step.stage == "candidate"]

    assert stages[1:4] == ["stage2a", "candidate", "verify"]
    assert [step.name for step in candidate] == ["artifacts", "npm pack", "branch", "draft"]


def test_the_candidate_stage_takes_the_receipt_guard(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(release, "_guard_receipt", lambda root, version: seen.append(version) or {})

    assert release._preflight("candidate", tmp_path, VERSION) == {} and seen == [VERSION]


def test_the_plan_prints_the_candidate_stage_with_its_draft_note(capsys):
    assert release.main(["plan", "0.9.0"]) == 0

    printed = capsys.readouterr().out
    candidate = printed[printed.index("[candidate] artifacts"):printed.index("[verify]")]
    assert "[candidate] branch" in candidate and "[candidate] draft" in candidate
    assert "the deploy stage tests this draft" in " ".join(candidate.split())


def test_a_dry_run_prints_the_build_pack_push_and_draft_commands_and_runs_none(tmp_path, capsys, monkeypatch):
    root = _tree(tmp_path)
    monkeypatch.setattr(release.subprocess, "run", lambda *args, **kwargs: pytest.fail("ran a command"))

    assert release.main(["run", "candidate", "0.9.0", "--repo", str(root), "--dry-run"]) == 0

    printed = capsys.readouterr().out.splitlines()
    assert printed[0].endswith(" -m build -q --outdir .crapkit/release-dist")
    assert printed[1].endswith(" -m twine check .crapkit/release-dist/*")
    assert printed[2] == "$ npm pack ./npm --pack-destination .crapkit/release-dist --json"
    assert printed[3] == "$ git push -q origin +v0.9.0^{commit}:refs/heads/deploy-release/0.9.0"
    assert any(line.startswith("$ gh release create v0.9.0 ") and "--draft" in line for line in printed)
    assert any(line.startswith("$ gh release upload v0.9.0 ") for line in printed)
    assert not (root / ".crapkit").exists()
