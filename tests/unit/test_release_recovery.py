"""Release recovery preserves the checked distribution bytes across retries.

The candidate stage builds the wheel and sdist once, before the gates, and puts
them on a draft GitHub release; it packs the npm package's tarball beside them.
Stage 2b builds nothing: it reads that draft, pushes, uploads the same files to
PyPI, dispatches npm-publish.yml with the same tarball, which publishes it to
npm through trusted publishing, and publishes the draft.
"""
import base64
import hashlib
import json
import subprocess
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from test_release_guards import git, repo, tagged, verified
from test_release_tool import release

VERSION = "0.5.2"
ARTIFACTS = {"crapkit-0.5.2-py3-none-any.whl": b"wheel fixture", "crapkit-0.5.2.tar.gz": b"source fixture"}
EXPECTED = {name: hashlib.sha256(raw).hexdigest() for name, raw in ARTIFACTS.items()}
TARBALL = f"crapkit-{VERSION}.tgz"
PACKED = b"npm tarball fixture"
# npm's dist.integrity: the tarball's sha512 in Subresource Integrity form.
INTEGRITY = "sha512-" + base64.b64encode(hashlib.sha512(PACKED).digest()).decode("ascii")
# What `npm pack --json` says of the tarball it wrote: npm 11 and later key the
# report by package name, npm 10 and earlier print a list.
PACK_REPORT = {"filename": TARBALL, "shasum": hashlib.sha1(PACKED).hexdigest(), "integrity": INTEGRITY}
BRANCH = f"refs/heads/deploy-release/{VERSION}"
# GitHub's Actions API for the repository, the first npm-publish.yml run the
# adapter makes, and that run's page.
ACTIONS = "https://api.github.com/repos/JeanFrancoisGagne/crapkit/actions/"
NPM_RUN = 9001
NPM_RUN_PAGE = f"https://github.com/JeanFrancoisGagne/crapkit/actions/runs/{NPM_RUN}"


def receipt(root):
    return json.loads((root / ".crapkit/release-receipt.json").read_text())


def test_build_and_check_finish_before_any_push(tmp_path, monkeypatch):
    """The candidate stage builds and checks before it pushes the scratch branch,
    a check that fails pushes nothing and records no bytes, and no step before
    stage 2b pushes main or the tag."""
    root = repo(tmp_path, bumped=True)
    tagged(root, monkeypatch)
    adapter = publish_adapter(root, monkeypatch, "check")

    with pytest.raises(release.ReleaseError, match="artifacts failed"):
        release.run("candidate", VERSION, root)

    assert adapter.events == ["build", "check"]
    assert "artifacts" not in receipt(root)
    release.run("candidate", VERSION, root)
    assert adapter.events[2:5] == ["build", "check", "branch"], "a refused check records nothing to reuse"
    _no_step_before_stage2b_pushes_main_or_the_tag()


def _no_step_before_stage2b_pushes_main_or_the_tag():
    steps = release.plan(VERSION)
    first = [step.stage for step in steps].index("stage2b")
    pushed = [command[-1].split(":")[-1].removeprefix("refs/heads/") for step in steps[:first]
              for command in step.commands if command[:2] == ("git", "push")]

    assert set(pushed) == {f"accuracy-release/{VERSION}", f"deploy-release/{VERSION}"}, pushed
    (push,) = [step for step in steps if step.name == "push"]
    assert push.stage == "stage2b" and push.commands == (("git", "push", "-q", "origin", "main", f"v{VERSION}"),)


def test_no_stage2b_step_builds():
    stage2b = [step for step in release.plan(VERSION) if step.stage == "stage2b"]

    assert not [command for step in stage2b for command in step.commands if "build" in command]
    assert [step.name for step in stage2b] == ["push", "pypi", "npm", "github release", "branch delete", "plugin",
                                               "pages"]


def _expanded(arg, root):
    if arg.endswith("/*"):
        return [str(p.relative_to(root)) for p in sorted(root.glob(arg))]
    return [arg]


def _normalized(command, root):
    """The command with each `DIR/*` expanded to the files there and `--repo X` dropped."""
    command = tuple(value for arg in command for value in _expanded(arg, root))
    if "--repo" not in command:
        return command
    index = command.index("--repo")
    return command[:index] + command[index + 2:]


# First match wins, in this order: a twine check carries neither "build" nor "upload",
# and the scratch branch's push and delete are git pushes that are not the release's.
PUBLICATIONS = (
    (lambda command: "build" in command, "_build"),
    (lambda command: command[:2] == ("git", "push") and command[-1].endswith(":" + BRANCH), "_branch"),
    (lambda command: command[:2] == ("git", "push") and "--delete" in command, "_branch_delete"),
    (lambda command: command[:2] == ("git", "push"), "_push"),
    (lambda command: "twine" in command and "upload" in command, "_pypi_upload"),
    (lambda command: command[:3] == ("gh", "release", "create"), "_github_create"),
    (lambda command: command[:3] == ("gh", "release", "upload"), "_github_upload"),
    (lambda command: command[:3] == ("gh", "release", "edit"), "_github_publish"),
    (lambda command: command[:3] == ("gh", "release", "delete"), "_github_delete"),
    (lambda command: command[:3] == ("claude", "plugin", "update"), "_plugin"),
    (lambda command: command[:2] == ("npm", "pack"), "_npm_pack"),
    (lambda command: command[:4] == ("gh", "workflow", "run", "npm-publish.yml"), "_npm_dispatch"),
    (lambda command: command[:2] == ("gh", "api"), "_pages"),
    (lambda command: "check" in command, "_check"),
)


class GitHubReleases:
    """GitHub's releases for the fixture repository, kept in a file beside the
    bare remote: an adapter made after the candidate stage reads the draft that
    stage made, as GitHub would. gh resolves a tag the way gh does: the
    published release under it, else a draft under it."""

    def __init__(self, path):
        self.path = path

    def load(self) -> dict:
        if not self.path.is_file():
            return {"made": 0, "releases": []}
        return json.loads(self.path.read_text(encoding="utf-8"))

    def save(self, state: dict) -> None:
        self.path.write_text(json.dumps(state), encoding="utf-8")

    def listing(self) -> list:
        return self.load()["releases"]

    def by_id(self, release_id):
        return next((item for item in self.listing() if item["id"] == release_id), None)

    def published(self, tag):
        return next((item for item in self.listing() if item["tag_name"] == tag and not item["draft"]), None)

    def resolve(self, releases: list, tag: str, command) -> dict:
        found = sorted((item for item in releases if item["tag_name"] == tag), key=lambda item: item["draft"])
        if not found:
            raise subprocess.CalledProcessError(1, command, stderr="release not found")
        return found[0]

    def change(self, edit) -> None:
        """Apply `edit` to the releases list and keep the result."""
        state = self.load()
        edit(state["releases"])
        self.save(state)

    def add(self, **release) -> dict:
        state = self.load()
        state["made"] += 1
        made = {"id": 7000 + state["made"], "draft": True, "assets": [], **release}
        state["releases"].append(made)
        self.save(state)
        return made


def _inputs(command, root) -> dict:
    """A dispatch's `-f` inputs, each expanded the way release.py hands it to gh."""
    values = [command[index + 1] for index, arg in enumerate(command) if arg == "-f"]
    return dict(value.split("=", 1) for arg in values for value in release._expanded(arg, root))


# How a dispatched npm-publish.yml run ends: its status and conclusion, and
# whether the registry serves the tarball once it ends. "lagging" is a green run
# whose publish the registry does not show yet.
NPM_OUTCOMES = {"success": ("completed", "success", True), "failure": ("completed", "failure", False),
                "running": ("in_progress", None, False), "lagging": ("completed", "success", False)}


class PublicationAdapter:
    """A disposable repository plus publication responses: PyPI, npm, Pages and
    npm-publish.yml's runs in memory, GitHub's releases in GitHubReleases. `npm
    pack` writes a local file and reaches no service, so it is kept in `packed`,
    not in `events`."""
    def __init__(self, root, fail_after=None):
        self.root = root
        self.fail_after = fail_after
        self.events = []
        self.packed = []
        self.pypi = {}
        self.npm = {}  # version -> the dist.integrity the registry serves
        self.npm_runs = []  # npm-publish.yml's runs, as GitHub lists them
        self.npm_outcome = "success"  # how the next dispatched run ends (NPM_OUTCOMES)
        self.finish_on_read = False  # a running run ends green when release.py reads it
        self.pack_report = {"crapkit": PACK_REPORT}  # what `npm pack --json` prints
        self.github = GitHubReleases(root.parent / "github-releases.json")
        self.pages = {"commit": "old", "status": "built"}
        self.corrupt = False  # GitHub stores other bytes than the upload sent
        self.legacy = False   # GitHub states no digest for an uploaded asset

    def event(self, name, command):
        self.events.append(name)
        if self.fail_after == name:
            self.fail_after = None
            raise subprocess.CalledProcessError(1, command)

    def execute(self, command, root, dry_run, capture=False):
        command = _normalized(command, root)
        for matches, handler in PUBLICATIONS:
            if matches(command):
                printed = getattr(self, handler)(command, root)
                assert capture == (printed is not None), command
                return printed
        raise AssertionError(command)

    def _build(self, command, root):
        output = root / command[command.index("--outdir") + 1]
        output.mkdir(parents=True)
        for name, raw in ARTIFACTS.items():
            (output / name).write_bytes(raw)
        self.event("build", command)

    def _branch(self, command, root):
        git(root, *command[1:])
        self.event("branch", command)

    def _branch_delete(self, command, root):
        git(root, *command[1:])
        self.event("branch:delete", command)

    def _push(self, command, root):
        git(root, *command[1:])
        self.event("push", command)

    def _pypi_upload(self, command, root):
        for value in command[command.index("--non-interactive") + 1:]:
            self.pypi[Path(value).name] = hashlib.sha256((root / value).read_bytes()).hexdigest()
            self.event("pypi:" + Path(value).name, command)

    def _github_create(self, command, root):
        self.github.add(tag_name=command[3], draft="--draft" in command,
                        target_commitish=command[command.index("--target") + 1],
                        body=(root / command[command.index("--notes-file") + 1]).read_text(encoding="utf-8"))
        self.event("github:create", command)

    def _asset(self, name, raw):
        if self.legacy:
            return {"name": name, "digest": None, "browser_download_url": "https://assets.example.test/" + name}
        digest = hashlib.sha256(raw + (b" changed in transit" if self.corrupt else b"")).hexdigest()
        return {"name": name, "digest": "sha256:" + digest}

    def _github_upload(self, command, root):
        for value in command[4:]:
            name = Path(value).name

            def upload(releases):
                assets = self.github.resolve(releases, command[3], command)["assets"]
                if any(asset["name"] == name for asset in assets):
                    raise subprocess.CalledProcessError(1, command, stderr="asset under the same name already exists")
                assets.append(self._asset(name, (root / value).read_bytes()))

            self.github.change(upload)
            self.event("github:" + name, command)

    def _github_publish(self, command, root):
        assert "--draft=false" in command, command
        self.github.change(lambda releases: self.github.resolve(releases, command[3], command).update(draft=False))
        self.event("github:publish", command)

    def _github_delete(self, command, root):
        self.github.change(lambda releases: releases.remove(self.github.resolve(releases, command[3], command)))
        self.event("github:delete", command)

    def _plugin(self, command, root):
        self.event("plugin", command)

    def _npm_pack(self, command, root):
        assert command[2:] == ("./npm", "--pack-destination", ".crapkit/release-dist", "--json"), command
        (root / command[4] / TARBALL).write_bytes(PACKED)
        self.packed.append(command)
        return json.dumps(self.pack_report, indent=2).encode("utf-8")

    def _npm_dispatch(self, command, root):
        """npm-publish.yml dispatched at the tag: GitHub lists a run under its
        run-name at the tag commit, and a run that ends green publishes the
        tarball the inputs carry once the job's own checks pass."""
        assert command[4:6] == ("--ref", "v" + VERSION), command
        inputs = _inputs(command, root)
        status, conclusion, published = NPM_OUTCOMES[self.npm_outcome]
        run = {"id": NPM_RUN + len(self.npm_runs), "head_sha": git(root, "rev-parse", command[5] + "^{commit}"),
               "display_title": f"npm publish {inputs['version']} {inputs['sha256']}", "status": status,
               "conclusion": conclusion, "inputs": inputs}
        self.npm_runs.append(run)
        if published:
            self._npm_publish(run)
        self.event("npm:dispatch", command)

    def _npm_publish(self, run):
        inputs = run["inputs"]
        raw = base64.b64decode(inputs["tarball"])
        assert (hashlib.sha256(raw).hexdigest(), inputs["version"]) == (inputs["sha256"], VERSION), inputs
        self.npm[VERSION] = "sha512-" + base64.b64encode(hashlib.sha512(raw).digest()).decode("ascii")

    def finish(self, run):
        """The running run ends green and the registry serves its tarball."""
        run.update(status="completed", conclusion="success")
        self._npm_publish(run)

    def _npm_run(self, run_id):
        run = next(run for run in self.npm_runs if run["id"] == run_id)
        if self.finish_on_read and run["status"] != "completed":
            self.finish(run)
        return dict(run)

    def _pages(self, command, root):
        self.pages = {"commit": receipt(root)["head"], "status": "built"}
        self.event("pages", command)

    def _check(self, command, root):
        self.event("check", command)

    def remote_json(self, url, *, absent=False, listing=False):
        if url.startswith("https://pypi.org/"):
            if not self.pypi:
                return None
            return {"info": {"version": VERSION}, "urls": [
                {"filename": name, "digests": {"sha256": digest}} for name, digest in self.pypi.items()]}
        if url == f"https://registry.npmjs.org/crapkit/{VERSION}":
            return {"version": VERSION, "dist": {"integrity": self.npm[VERSION]}} if self.npm else None
        if url.startswith(f"{ACTIONS}workflows/npm-publish.yml/runs?"):
            head = parse_qs(urlsplit(url).query)["head_sha"][0]
            return {"workflow_runs": [dict(run) for run in self.npm_runs if run["head_sha"] == head]}
        if url.startswith(f"{ACTIONS}runs/"):
            return self._npm_run(int(url.rsplit("/", 1)[1]))
        if url == release.RELEASES_URL:
            assert listing, url
            return self.github.listing()
        if "/releases/tags/" in url:
            return self.github.published(url.rsplit("/", 1)[1])
        if "/releases/" in url:
            return self.github.by_id(int(url.rsplit("/", 1)[1]))
        if "/pages/builds/latest" in url:
            return self.pages
        raise AssertionError(url)

    def draft(self) -> dict:
        """The one release GitHub holds under the tag."""
        (found,) = [item for item in self.github.listing() if item["tag_name"] == "v" + VERSION]
        return found

    def assets(self) -> dict:
        return {asset["name"]: asset["digest"].removeprefix("sha256:") for asset in self.draft()["assets"]}


def publish_adapter(root, monkeypatch, fail_after=None):
    adapter = PublicationAdapter(root, fail_after)
    git_read = release._git
    # Model the public repository identity; actual refs and pushes stay in the local bare fixture.
    monkeypatch.setattr(release, "_git", lambda root, *args:
                        "https://github.com/JeanFrancoisGagne/crapkit.git"
                        if args[:2] == ("remote", "get-url") else git_read(root, *args))
    monkeypatch.setattr(release, "_execute", adapter.execute)
    monkeypatch.setattr(release, "_remote_json", adapter.remote_json, raising=False)
    # In-memory surfaces never lag, so a readback retry has nothing to wait for.
    monkeypatch.setattr(release, "READBACK_PAUSE", 0)
    return adapter


def test_retry_reuses_artifacts_and_uploads_only_missing_files(tmp_path, monkeypatch):
    root = repo(tmp_path, bumped=True)
    verified(root, monkeypatch)
    first = sorted(ARTIFACTS)[0]
    adapter = publish_adapter(root, monkeypatch, "pypi:" + first)
    with pytest.raises(release.ReleaseError):
        release.run("stage2b", VERSION, root)
    assert receipt(root)["artifacts"] == EXPECTED
    release.run("stage2b", VERSION, root)
    assert "build" not in adapter.events, "stage 2b builds nothing"
    assert adapter.events.count("push") == 1
    assert adapter.events.count("pypi:" + first) == 1
    assert adapter.pypi == EXPECTED
    assert adapter.assets() == EXPECTED and adapter.draft()["draft"] is False
    assert adapter.draft()["id"] == receipt(root)["github_release_id"]


def test_stage2b_publishes_the_files_the_candidate_stage_built(tmp_path, monkeypatch):
    """One build: PyPI and the published GitHub release serve the bytes hashlib
    recorded in the receipt before the gates ran."""
    root = repo(tmp_path, bumped=True)
    verified(root, monkeypatch)
    adapter = publish_adapter(root, monkeypatch)

    release.run("stage2b", VERSION, root)

    assert adapter.events == ["push", *("pypi:" + name for name in sorted(ARTIFACTS)), "npm:dispatch",
                              "github:publish", "branch:delete", "plugin", "pages"]
    assert receipt(root)["artifacts"] == adapter.pypi == adapter.assets() == EXPECTED
    assert receipt(root)["npm_artifact"] == {TARBALL: hashlib.sha256(PACKED).hexdigest()}
    assert adapter.npm == {VERSION: INTEGRITY}


@pytest.mark.parametrize("stop", ["push", *("pypi:" + name for name in sorted(ARTIFACTS)), "npm:dispatch",
                                   "github:publish", "branch:delete", "pages"])
def test_failure_after_each_publication_resumes_without_republishing(tmp_path, monkeypatch, stop):
    root = repo(tmp_path, bumped=True)
    verified(root, monkeypatch)
    adapter = publish_adapter(root, monkeypatch, stop)
    with pytest.raises(release.ReleaseError):
        release.run("stage2b", VERSION, root)
    release.run("stage2b", VERSION, root)
    assert "build" not in adapter.events and "check" not in adapter.events
    assert adapter.events.count(stop) == 1
    assert not receipt(root)["pending"]
    before = list(adapter.events)
    release.run("stage2b", VERSION, root)
    assert adapter.events == before


@pytest.mark.parametrize("change", ["replace", "delete", "extra"])
def test_changed_confirmed_local_bytes_refuse_before_publication(tmp_path, monkeypatch, change):
    root = repo(tmp_path, bumped=True)
    verified(root, monkeypatch)
    adapter = publish_adapter(root, monkeypatch, "push")
    with pytest.raises(release.ReleaseError):
        release.run("stage2b", VERSION, root)
    path = root / ".crapkit/release-dist" / sorted(ARTIFACTS)[0]
    if change == "replace":
        path.write_bytes(b"unconfirmed replacement")
    elif change == "delete":
        path.unlink()
    else:
        (path.parent / "extra.whl").write_bytes(b"not in the receipt")
    before = list(adapter.events)
    with pytest.raises(release.ReleaseError):
        release.run("stage2b", VERSION, root)
    assert adapter.events == before


def test_published_digest_mismatch_never_overwrites_bytes(tmp_path, monkeypatch):
    root = repo(tmp_path, bumped=True)
    verified(root, monkeypatch)
    adapter = publish_adapter(root, monkeypatch)
    adapter.pypi[sorted(ARTIFACTS)[0]] = "0" * 64
    with pytest.raises(release.ReleaseError, match="digest mismatch"):
        release.run("stage2b", VERSION, root)
    assert not any(e.startswith("pypi:") for e in adapter.events)


def _replace_asset(adapter, name, digest):
    def replace(releases):
        (draft,) = releases
        draft["assets"] = [asset if asset["name"] != name else {**asset, "digest": "sha256:" + digest}
                           for asset in draft["assets"]]
    adapter.github.change(replace)


def test_a_draft_asset_replaced_after_the_candidate_stage_refuses_before_the_push(tmp_path, monkeypatch):
    """stage 2b reads the draft by its id before main or the tag leave the machine."""
    root = repo(tmp_path, bumped=True)
    verified(root, monkeypatch)
    adapter = publish_adapter(root, monkeypatch)
    name = sorted(ARTIFACTS)[0]
    _replace_asset(adapter, name, "0" * 64)
    remote = tmp_path / "remote.git"
    main = git(remote, "rev-parse", "refs/heads/main")

    with pytest.raises(release.ReleaseError) as refused:
        release.run("stage2b", VERSION, root)

    assert str(refused.value) == (
        f"the draft v{VERSION} holds {name} with sha256 {'0' * 64}, and the release receipt records "
        f"{EXPECTED[name]}; delete it from the draft, then rerun `python tools/release/release.py run "
        f"candidate {VERSION}`")
    assert adapter.events == []
    assert git(remote, "rev-parse", "refs/heads/main") == main
    assert git(remote, "tag", "--list") == ""


def _drop_record(root):
    saved = receipt(root)
    del saved["github_release_id"]
    (root / ".crapkit/release-receipt.json").write_text(json.dumps(saved), encoding="utf-8")


@pytest.mark.parametrize("change", ["missing", "extra", "no-record", "deleted"])
def test_stage2b_refuses_a_draft_that_is_not_the_candidate_s_before_any_push(tmp_path, monkeypatch, change):
    root = repo(tmp_path, bumped=True)
    verified(root, monkeypatch)
    adapter = publish_adapter(root, monkeypatch)
    said = {"missing": f"the draft v{VERSION} lacks {sorted(ARTIFACTS)[0]}",
            "extra": f"the draft v{VERSION} holds notes.txt, which the release receipt does not list",
            "no-record": "the release receipt records no candidate draft",
            "deleted": f"GitHub holds no release {receipt(root)['github_release_id']} for v{VERSION}"}[change]
    if change == "missing":
        adapter.github.change(lambda releases: releases[0]["assets"].pop(0))
    elif change == "extra":
        adapter.github.change(lambda releases: releases[0]["assets"].append(
            {"name": "notes.txt", "digest": "sha256:" + "1" * 64}))
    elif change == "no-record":
        _drop_record(root)
    else:
        adapter.github.change(lambda releases: releases.clear())

    with pytest.raises(release.ReleaseError, match=said):
        release.run("stage2b", VERSION, root)

    assert adapter.events == []


def test_rerunning_stage2b_after_the_draft_is_published_publishes_nothing_again(tmp_path, monkeypatch):
    root = repo(tmp_path, bumped=True)
    verified(root, monkeypatch)
    adapter = publish_adapter(root, monkeypatch)
    release.run("stage2b", VERSION, root)
    before = list(adapter.events)

    release.run("stage2b", VERSION, root)

    assert adapter.events == before and adapter.events.count("github:publish") == 1
    assert adapter.draft()["draft"] is False and not receipt(root)["pending"]


def test_a_scratch_branch_already_gone_counts_as_deleted(tmp_path, monkeypatch):
    root = repo(tmp_path, bumped=True)
    verified(root, monkeypatch)
    git(tmp_path / "remote.git", "update-ref", "-d", BRANCH)
    adapter = publish_adapter(root, monkeypatch)

    release.run("stage2b", VERSION, root)

    assert "branch:delete" not in adapter.events and "pages" in adapter.events


def test_another_release_published_under_the_tag_is_never_taken_for_the_draft(tmp_path, monkeypatch):
    root = repo(tmp_path, bumped=True)
    verified(root, monkeypatch)
    adapter = publish_adapter(root, monkeypatch)
    adapter.github.add(tag_name="v" + VERSION, draft=False, assets=[])

    with pytest.raises(release.ReleaseError, match=f"GitHub's published v{VERSION} is release 7002, not the "
                                                   "candidate's draft 7001"):
        release.run("stage2b", VERSION, root)

    assert "github:publish" not in adapter.events


def test_uncertain_upload_stays_pending_and_retry_waits_for_readback(tmp_path, monkeypatch):
    root = repo(tmp_path, bumped=True)
    verified(root, monkeypatch)
    adapter = publish_adapter(root, monkeypatch)
    execute = adapter.execute
    first = sorted(ARTIFACTS)[0]
    calls = []

    def lost_response(command, root, dry_run):
        if "upload" in command:
            calls.append(command)
            raise subprocess.CalledProcessError(1, command)
        execute(command, root, dry_run)

    monkeypatch.setattr(release, "_execute", lost_response)
    with pytest.raises(release.ReleaseError, match="unconfirmed"):
        release.run("stage2b", VERSION, root)
    monkeypatch.setattr(release, "_execute", execute)
    before = list(adapter.events)
    with pytest.raises(release.ReleaseError, match="unconfirmed"):
        release.run("stage2b", VERSION, root)
    assert adapter.events == before
    assert len(calls) == 1
    adapter.pypi[first] = hashlib.sha256(ARTIFACTS[first]).hexdigest()
    release.run("stage2b", VERSION, root)
    assert not receipt(root)["pending"]
    assert "pypi:" + first not in adapter.events


def test_pages_pending_waits_without_a_second_post(tmp_path, monkeypatch):
    root = repo(tmp_path, bumped=True)
    verified(root, monkeypatch)
    adapter = publish_adapter(root, monkeypatch)
    execute = adapter.execute

    def queued(command, root, dry_run):
        execute(command, root, dry_run)
        if command[:2] == ("gh", "api"):
            adapter.pages["status"] = "building"

    monkeypatch.setattr(release, "_execute", queued)
    with pytest.raises(release.ReleaseError, match="Pages build is pending"):
        release.run("stage2b", VERSION, root)
    with pytest.raises(release.ReleaseError, match="Pages build is pending"):
        release.run("stage2b", VERSION, root)
    assert adapter.events.count("pages") == 1
    adapter.pages["status"] = "built"
    release.run("stage2b", VERSION, root)
    assert adapter.events.count("pages") == 1


def test_definitively_failed_pages_build_can_be_retried_once(tmp_path, monkeypatch):
    root = repo(tmp_path, bumped=True)
    verified(root, monkeypatch)
    adapter = publish_adapter(root, monkeypatch)
    execute = adapter.execute

    def queued(command, root, dry_run):
        execute(command, root, dry_run)
        if command[:2] == ("gh", "api"):
            adapter.pages["status"] = "building"

    monkeypatch.setattr(release, "_execute", queued)
    with pytest.raises(release.ReleaseError, match="Pages build is pending"):
        release.run("stage2b", VERSION, root)
    adapter.pages["status"] = "errored"
    monkeypatch.setattr(release, "_execute", execute)
    release.run("stage2b", VERSION, root)
    assert adapter.events.count("pages") == 2
    assert "build" not in adapter.events
    assert not receipt(root)["pending"]


def test_http_json_and_legacy_github_asset_bytes_confirm_the_release(tmp_path, monkeypatch):
    import io
    import urllib.error
    root = repo(tmp_path, bumped=True)
    verified(root, monkeypatch)
    real_reader = release._remote_json
    adapter = publish_adapter(root, monkeypatch)
    adapter.github.change(lambda releases: releases[0].update(assets=[
        {"name": name, "digest": None, "browser_download_url": "https://assets.example.test/" + name}
        for name in ARTIFACTS]))
    fetched = []

    def response(url, timeout):
        url = getattr(url, 'full_url', url)  # reads carry a Request now, for the GitHub token
        fetched.append(url)
        if url.startswith("https://assets.example.test/"):
            return io.BytesIO(ARTIFACTS[url.rsplit("/", 1)[1]])
        data = adapter.remote_json(url, absent=True)
        if data is None:
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
        return io.BytesIO(json.dumps(data).encode())

    monkeypatch.setattr(release, "_remote_json", real_reader)
    monkeypatch.setattr(release.urllib.request, "urlopen", response)
    release.run("stage2b", VERSION, root)
    assert [event for event in adapter.events if event.startswith("github:")] == ["github:publish"]
    assert all("https://assets.example.test/" + name in fetched for name in ARTIFACTS)


@pytest.mark.parametrize("bad", ["nonobject", "urls-object", "bad-digest", "timeout", "401", "bad-json"])
def test_uncertain_http_metadata_cannot_admit_an_upload(tmp_path, monkeypatch, bad):
    import io
    import urllib.error
    root = repo(tmp_path, bumped=True)
    verified(root, monkeypatch)
    real_reader = release._remote_json
    adapter = publish_adapter(root, monkeypatch)

    def response(url, timeout):
        if bad == "timeout":
            raise TimeoutError("response lost")
        if bad == "401":
            raise urllib.error.HTTPError(url, 401, "Unauthorized", {}, None)
        values = {"nonobject": b"[]", "bad-json": b"{", "urls-object": b'{"info":{"version":"0.5.2"},"urls":{}}',
                  "bad-digest": b'{"info":{"version":"0.5.2"},"urls":[{"filename":"x","digests":{"sha256":"bad"}}]}'}
        return io.BytesIO(values[bad])

    monkeypatch.setattr(release, "_remote_json", real_reader)
    monkeypatch.setattr(release.urllib.request, "urlopen", response)
    with pytest.raises(release.ReleaseError):
        release.run("stage2b", VERSION, root)
    assert not any(event.startswith("pypi:") for event in adapter.events)


def test_initial_preparation_replaces_only_its_unconfirmed_output(tmp_path, monkeypatch):
    root = repo(tmp_path, bumped=True)
    tagged(root, monkeypatch)
    adapter = publish_adapter(root, monkeypatch)
    output = root / ".crapkit/release-dist"
    output.mkdir()
    (output / "old.whl").write_bytes(b"unconfirmed")
    other = root / "dist"
    other.mkdir()
    (other / "keep.whl").write_bytes(b"ordinary build")
    release.run("candidate", VERSION, root)
    assert set(p.name for p in output.iterdir()) == set(ARTIFACTS) | {TARBALL}
    assert (other / "keep.whl").read_bytes() == b"ordinary build"
    assert adapter.events.count("build") == 1


def test_local_plugin_failure_can_retry_without_republishing(tmp_path, monkeypatch):
    root = repo(tmp_path, bumped=True)
    verified(root, monkeypatch)
    adapter = publish_adapter(root, monkeypatch, "plugin")
    with pytest.raises(release.ReleaseError):
        release.run("stage2b", VERSION, root)
    release.run("stage2b", VERSION, root)
    assert adapter.events.count("plugin") == 2
    assert all(adapter.events.count("pypi:" + name) == 1 for name in ARTIFACTS)
    assert adapter.events.count("github:publish") == 1


def test_retry_allows_main_to_advance_after_confirmed_release_push(tmp_path, monkeypatch):
    root = repo(tmp_path, bumped=True)
    verified(root, monkeypatch)
    adapter = publish_adapter(root, monkeypatch, "pypi:" + sorted(ARTIFACTS)[0])
    with pytest.raises(release.ReleaseError):
        release.run("stage2b", VERSION, root)
    release_head = git(root, "rev-parse", "HEAD")
    other = tmp_path / "other"
    git(tmp_path, "clone", "--quiet", "--branch", "main", str(tmp_path / "remote.git"), str(other))
    (other / "later.txt").write_text("ordinary next commit\n")
    git(other, "add", "later.txt")
    git(other, "-c", "user.name=Release Test", "-c", "user.email=release@example.test", "commit", "-qm", "later")
    git(other, "push", "--quiet", "origin", "main")
    git(other, "merge-base", "--is-ancestor", release_head, "HEAD")
    release.run("stage2b", VERSION, root)
    assert adapter.events.count("push") == 1
    assert set(adapter.pypi) == set(ARTIFACTS)


def test_artifact_change_during_check_refuses_before_push(tmp_path, monkeypatch):
    root = repo(tmp_path, bumped=True)
    tagged(root, monkeypatch)
    adapter = publish_adapter(root, monkeypatch)

    def changed_after_check(command, root, dry_run):
        adapter.execute(command, root, dry_run)
        if "check" in command:
            (root / ".crapkit/release-dist" / sorted(ARTIFACTS)[0]).write_bytes(b"unchecked replacement")

    monkeypatch.setattr(release, "_execute", changed_after_check)
    with pytest.raises(release.ReleaseError, match="changed during"):
        release.run("candidate", VERSION, root)
    assert adapter.events == ["build", "check"]
    assert "artifacts" not in receipt(root)


def test_conflicting_remote_tag_refuses_before_any_push(tmp_path, monkeypatch):
    root = repo(tmp_path, bumped=True)
    verified(root, monkeypatch)
    other = git(root, "commit-tree", "HEAD^{tree}", "-m", "different release")
    git(root, "push", "--quiet", "origin", other + ":refs/heads/other")
    git(tmp_path / "remote.git", "update-ref", "refs/tags/v" + VERSION, other)
    adapter = publish_adapter(root, monkeypatch)
    with pytest.raises(release.ReleaseError, match="remote release tag points to another commit"):
        release.run("stage2b", VERSION, root)
    assert "push" not in adapter.events
    assert not adapter.pypi
    assert git(tmp_path / "remote.git", "rev-parse", "refs/tags/v" + VERSION) == other


# --- the npm package ------------------------------------------------------------------------------

def test_the_candidate_stage_packs_once_and_records_the_tarball_beside_the_wheel_and_sdist(tmp_path, monkeypatch):
    root = repo(tmp_path, bumped=True)
    tagged(root, monkeypatch)
    adapter = publish_adapter(root, monkeypatch)

    release.run("candidate", VERSION, root)
    release.run("candidate", VERSION, root)

    assert len(adapter.packed) == 1, "a rerun checks the recorded tarball and packs nothing"
    saved = receipt(root)
    assert saved["npm_artifact"] == {TARBALL: hashlib.sha256(PACKED).hexdigest()}
    assert saved["artifacts"] == EXPECTED == adapter.assets(), "the tarball is no asset of the draft"


def test_a_pack_that_wrote_no_tarball_records_nothing(tmp_path, monkeypatch):
    root = repo(tmp_path, bumped=True)
    tagged(root, monkeypatch)
    adapter = publish_adapter(root, monkeypatch)
    monkeypatch.setattr(adapter, "_npm_pack", lambda command, root: b"[]")

    with pytest.raises(release.ReleaseError, match=f"npm pack wrote no .crapkit/release-dist/{TARBALL}; "
                                                   "npm/package.json must name crapkit at version 0.5.2"):
        release.run("candidate", VERSION, root)

    assert "npm_artifact" not in receipt(root) and "branch" not in adapter.events


def test_the_candidate_stage_takes_npm_pack_s_report_in_either_npm_s_shape(tmp_path, monkeypatch):
    """npm 10 and earlier print a list of one report; npm 11 and later an object
    keyed by the package's name. Both describe the same tarball."""
    root = repo(tmp_path, bumped=True)
    tagged(root, monkeypatch)
    adapter = publish_adapter(root, monkeypatch)
    adapter.pack_report = [PACK_REPORT]

    release.run("candidate", VERSION, root)

    assert receipt(root)["npm_artifact"] == {TARBALL: hashlib.sha256(PACKED).hexdigest()}


@pytest.mark.parametrize("key, reported", [("shasum", "0" * 40), ("integrity", "sha512-" + "B" * 86 + "=="),
                                           ("filename", "crapkit-0.5.1.tgz")])
def test_the_candidate_stage_refuses_a_tarball_npm_pack_reports_otherwise_naming_both(tmp_path, monkeypatch,
                                                                                      key, reported):
    """npm pack's own shasum (SHA1), integrity (SHA512) and filename must each be
    the file it wrote: a pack whose report and file disagree records nothing and
    pushes nothing, so stage 2b never publishes bytes nobody checked."""
    root = repo(tmp_path, bumped=True)
    tagged(root, monkeypatch)
    adapter = publish_adapter(root, monkeypatch)
    adapter.pack_report = {"crapkit": {**PACK_REPORT, key: reported}}

    with pytest.raises(release.ReleaseError) as refused:
        release.run("candidate", VERSION, root)

    assert str(refused.value) == (
        f"npm pack reports {key} {reported}, and .crapkit/release-dist/{TARBALL} holds {PACK_REPORT[key]}; "
        f"nothing was recorded, so rerun `python tools/release/release.py run candidate {VERSION}`")
    assert "npm_artifact" not in receipt(root) and "branch" not in adapter.events


@pytest.mark.parametrize("printed", [b"npm notice packed", b"[]", b'{"a": {}, "b": {}}', b"[7]"])
def test_a_pack_report_of_no_single_package_records_nothing(tmp_path, monkeypatch, printed):
    root = repo(tmp_path, bumped=True)
    tagged(root, monkeypatch)
    adapter = publish_adapter(root, monkeypatch)
    monkeypatch.setattr(adapter, "_npm_pack", lambda command, root: (
        (root / command[4] / TARBALL).write_bytes(PACKED), printed)[1])

    with pytest.raises(release.ReleaseError) as refused:
        release.run("candidate", VERSION, root)

    assert str(refused.value) == ("npm pack --json printed no report of one package; nothing was recorded, so "
                                  f"rerun `python tools/release/release.py run candidate {VERSION}`")
    assert "npm_artifact" not in receipt(root) and "branch" not in adapter.events


def test_a_failed_npm_pack_records_nothing(tmp_path, monkeypatch):
    root = repo(tmp_path, bumped=True)
    tagged(root, monkeypatch)
    adapter = publish_adapter(root, monkeypatch)

    def failed(command, root):
        raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(adapter, "_npm_pack", failed)

    with pytest.raises(release.ReleaseError, match="npm pack failed: "):
        release.run("candidate", VERSION, root)

    assert "npm_artifact" not in receipt(root) and "branch" not in adapter.events


def test_the_npm_readback_refuses_another_tarball_under_the_version_naming_both(tmp_path, monkeypatch):
    root = repo(tmp_path, bumped=True)
    verified(root, monkeypatch)
    adapter = publish_adapter(root, monkeypatch)
    adapter.npm[VERSION] = "sha512-" + "A" * 86 + "=="

    with pytest.raises(release.ReleaseError) as refused:
        release.run("stage2b", VERSION, root)

    assert str(refused.value) == (
        f"npm serves crapkit@{VERSION} with dist.integrity sha512-{'A' * 86}==, and the local tarball "
        f".crapkit/release-dist/{TARBALL} is {INTEGRITY}; npm never replaces a published version, so stage 2b "
        "publishes nothing over it")
    assert "npm:dispatch" not in adapter.events and "github:publish" not in adapter.events


def test_a_rerun_after_a_confirmed_npm_publish_dispatches_nothing(tmp_path, monkeypatch):
    root = repo(tmp_path, bumped=True)
    verified(root, monkeypatch)
    adapter = publish_adapter(root, monkeypatch, "github:publish")
    with pytest.raises(release.ReleaseError):
        release.run("stage2b", VERSION, root)
    assert adapter.events.count("npm:dispatch") == 1

    release.run("stage2b", VERSION, root)

    assert adapter.events.count("npm:dispatch") == 1 and len(adapter.npm_runs) == 1
    assert "npm" not in receipt(root)["pending"]


def test_the_dispatch_carries_the_receipt_s_tarball_to_a_run_at_the_tag_commit(tmp_path, monkeypatch):
    """A green run plus the registry's dist.integrity of the local tarball record
    the step: the stage goes on to publish the draft."""
    root = repo(tmp_path, bumped=True)
    verified(root, monkeypatch)
    adapter = publish_adapter(root, monkeypatch)

    release.run("stage2b", VERSION, root)

    (run,) = adapter.npm_runs
    digest = hashlib.sha256(PACKED).hexdigest()
    tarball = base64.b64encode(PACKED).decode("ascii")
    assert run["inputs"] == {"version": VERSION, "sha256": digest, "tarball": tarball}
    assert (run["display_title"], run["head_sha"]) == (f"npm publish {VERSION} {digest}", receipt(root)["head"])
    assert adapter.npm == {VERSION: INTEGRITY}
    assert adapter.events.index("npm:dispatch") < adapter.events.index("github:publish")


def test_a_red_publish_run_stops_stage2b_naming_its_url_and_a_rerun_dispatches_anew(tmp_path, monkeypatch):
    root = repo(tmp_path, bumped=True)
    verified(root, monkeypatch)
    adapter = publish_adapter(root, monkeypatch)
    adapter.npm_outcome = "failure"

    with pytest.raises(release.ReleaseError) as refused:
        release.run("stage2b", VERSION, root)

    assert str(refused.value) == (
        f"the npm publish run failed: {NPM_RUN_PAGE}; fix it, then rerun `python tools/release/release.py run "
        f"stage2b {VERSION}`, which dispatches a new run")
    assert "github:publish" not in adapter.events and adapter.npm == {}
    adapter.npm_outcome = "success"
    release.run("stage2b", VERSION, root)
    assert adapter.events.count("npm:dispatch") == 2 and adapter.npm == {VERSION: INTEGRITY}


def test_a_run_still_going_after_the_wait_stops_stage2b_and_a_rerun_waits_on_it(tmp_path, monkeypatch):
    """Each stage call waits at most NPM_WAIT_SECONDS; the rerun finds the same
    run by its name, reads it until it ends, and dispatches nothing."""
    root = repo(tmp_path, bumped=True)
    verified(root, monkeypatch)
    adapter = publish_adapter(root, monkeypatch)
    adapter.npm_outcome = "running"
    monkeypatch.setattr(release, "NPM_WAIT_SECONDS", 0)

    with pytest.raises(release.ReleaseError) as refused:
        release.run("stage2b", VERSION, root)

    assert str(refused.value) == (
        f"{NPM_RUN_PAGE} still runs after 0 s; rerun `python tools/release/release.py run stage2b {VERSION}` "
        "to keep waiting on it, which dispatches nothing new")
    monkeypatch.setattr(release, "NPM_WAIT_SECONDS", 240)
    monkeypatch.setattr(release, "NPM_POLL_SECONDS", 0)
    adapter.finish_on_read = True
    release.run("stage2b", VERSION, root)
    assert adapter.events.count("npm:dispatch") == 1 and adapter.npm == {VERSION: INTEGRITY}
    assert "github:publish" in adapter.events


def test_a_green_run_the_registry_does_not_serve_yet_is_never_dispatched_again(tmp_path, monkeypatch):
    root = repo(tmp_path, bumped=True)
    verified(root, monkeypatch)
    adapter = publish_adapter(root, monkeypatch)
    adapter.npm_outcome = "lagging"
    said = (f"npm: {NPM_RUN_PAGE} passed, and npm does not serve crapkit@{VERSION} yet; rerun "
            f"`python tools/release/release.py run stage2b {VERSION}` once the registry answers, which dispatches "
            "nothing new")

    for _ in range(2):
        with pytest.raises(release.ReleaseError) as refused:
            release.run("stage2b", VERSION, root)
        assert str(refused.value) == said

    assert adapter.events.count("npm:dispatch") == 1
    adapter.npm[VERSION] = INTEGRITY
    release.run("stage2b", VERSION, root)
    assert adapter.events.count("npm:dispatch") == 1 and "github:publish" in adapter.events


def test_npm_metadata_without_an_integrity_admits_no_publish(tmp_path, monkeypatch):
    root = repo(tmp_path, bumped=True)
    verified(root, monkeypatch)
    adapter = publish_adapter(root, monkeypatch)
    served = adapter.remote_json
    monkeypatch.setattr(release, "_remote_json", lambda url, **kwargs: {"version": VERSION, "dist": {}}
                        if "registry.npmjs.org" in url else served(url, **kwargs))

    with pytest.raises(release.ReleaseError, match=f"cannot confirm npm metadata: the registry's crapkit@{VERSION} "
                                                   "lacks its version or dist.integrity"):
        release.run("stage2b", VERSION, root)

    assert "npm:dispatch" not in adapter.events
