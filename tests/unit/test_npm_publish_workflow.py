"""The workflow that publishes the npm package through npm trusted publishing.

release.py's stage 2b dispatches .github/workflows/npm-publish.yml at the tag
with the tarball the candidate stage packed. npm trusts the job's GitHub OIDC
token, so the file grants `id-token: write`, runs on a GitHub-hosted runner in
environment `npm`, and reads no secret. These parse the file, then run its own
decode-and-check step under bash on a tarball `npm pack` wrote, with a stand-in
`npm` that records the publish, so a wrong sha256, name or version is seen to
stop the job before any publish line runs.
"""
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

ROOT = Path(__file__).resolve().parent.parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "npm-publish.yml"
VERSION = "0.9.0"
INPUT = re.compile(r"\$\{\{\s*inputs\.(\w+)\s*\}\}")


def _text() -> str:
    return WORKFLOW.read_text(encoding="utf-8")


def _workflow() -> dict:
    return yaml.safe_load(_text())


def _job() -> dict:
    (job,) = _workflow()["jobs"].values()
    return job


def _steps() -> list:
    return _job()["steps"]


def _index(predicate) -> int:
    (found,) = [index for index, step in enumerate(_steps()) if predicate(step)]
    return found


def _publish_index() -> int:
    return _index(lambda step: "npm publish" in step.get("run", ""))


def _check_index() -> int:
    return _index(lambda step: "process.env.SHA256" in step.get("run", ""))


def test_the_workflow_runs_only_by_dispatch_with_the_three_inputs():
    # PyYAML reads the bare key `on` as the boolean True.
    triggers = _workflow()[True]
    inputs = triggers["workflow_dispatch"]["inputs"]

    assert set(triggers) == {"workflow_dispatch"}
    assert set(inputs) == {"version", "sha256", "tarball"}
    assert all(spec["required"] is True and spec["type"] == "string" for spec in inputs.values())


def test_permissions_are_exactly_contents_read_and_id_token_write():
    assert _workflow()["permissions"] == {"contents": "read", "id-token": "write"}
    assert "permissions" not in _job(), "the job keeps the workflow's two grants"


def test_the_one_job_runs_on_a_github_hosted_ubuntu_runner_in_environment_npm():
    """npm trusts an OIDC token only from a GitHub-hosted runner, and the
    trusted-publisher entry names environment npm."""
    job = _job()

    assert isinstance(job["runs-on"], str) and job["runs-on"].startswith("ubuntu-")
    assert job["environment"] == "npm"


def test_every_action_is_pinned_by_its_full_sha_with_a_version_comment():
    lines = [line.strip() for line in _text().splitlines() if line.strip().startswith(("uses:", "- uses:"))]
    uses = [step["uses"] for step in _steps() if "uses" in step]

    assert uses and len(lines) == len(uses)
    assert all(re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", use) for use in uses), uses
    assert all(re.search(r"@[0-9a-f]{40}  # v\d+\.\d+\.\d+$", line) for line in lines), lines


def test_node_points_npm_at_the_public_registry_the_readback_reads():
    (setup,) = [step for step in _steps() if step.get("uses", "").startswith("actions/setup-node@")]

    assert setup["with"]["registry-url"] == "https://registry.npmjs.org"
    assert int(str(setup["with"]["node-version"]).split(".")[0]) >= 24, "trusted publishing needs Node 22.14.0+"


def _npm_target(run: str) -> tuple:
    found = re.search(r"npm install --global npm@(\d+)\.(\d+)\.(\d+)", run)
    return tuple(int(part) for part in found.groups()) if found else ()


def test_a_step_brings_npm_to_11_5_1_or_newer_before_the_publish():
    """Trusted publishing needs npm CLI 11.5.1 or newer."""
    upgrade = _index(lambda step: _npm_target(step.get("run", "")) != ())

    assert _npm_target(_steps()[upgrade]["run"]) >= (11, 5, 1)
    assert upgrade < _publish_index()


def test_the_publish_runs_last_after_the_sha256_and_name_and_version_checks():
    check = _steps()[_check_index()]["run"]

    assert _check_index() < _publish_index() == len(_steps()) - 1
    assert 'createHash("sha256")' in check and "process.env.SHA256" in check and "process.env.VERSION" in check
    assert "sha256sum --check --strict" not in check
    assert _steps()[_publish_index()]["run"].strip() == "npm publish ./crapkit.tgz --access public"


def test_no_step_reads_a_secret_or_a_publish_token():
    text = _text()

    assert "secrets." not in text
    assert "NODE_AUTH_TOKEN" not in text and "NPM_TOKEN" not in text


def test_the_inputs_reach_the_scripts_only_through_env():
    """An input spliced into a `run:` script is shell code; through `env:` it is data."""
    assert [step["run"] for step in _steps() if "${{" in step.get("run", "")] == []


# --- the decode-and-check step, run -----------------------------------------------------------------

def _bash() -> str:
    """The bash on PATH, or Git's in place of the WSL launcher under System32."""
    bash = shutil.which("bash")
    if bash is None or "system32" in bash.lower():
        git = shutil.which("git")
        candidate = Path(git).parent.parent / "bin" / "bash.exe" if git else None
        bash = str(candidate) if candidate and candidate.is_file() else None
    if bash is None:
        pytest.skip("no bash on PATH to run the steps under")
    return bash


def _packed(tmp_path: Path, name: str, version: str) -> bytes:
    """The tarball `npm pack` writes for a package.json naming `name` at `version`."""
    npm = shutil.which("npm")
    if npm is None or shutil.which("node") is None:
        pytest.skip("needs npm and node on PATH, which every GitHub-hosted runner carries")
    package = tmp_path / "package"
    package.mkdir()
    (package / "package.json").write_text(json.dumps({"name": name, "version": version}), encoding="utf-8")
    out = tmp_path / "packed"
    out.mkdir()
    subprocess.run([npm, "pack", str(package), "--pack-destination", str(out)], check=True,
                   capture_output=True, timeout=120)
    (tarball,) = out.glob("*.tgz")
    return tarball.read_bytes()


def _stand_in_npm(tmp_path: Path) -> Path:
    """A directory whose `npm` appends its arguments to npm.log and does nothing else."""
    shim = tmp_path / "shim"
    shim.mkdir()
    log = (tmp_path / "npm.log").as_posix()
    (shim / "npm").write_text(f'#!/bin/bash\necho "$*" >> "{log}"\n', encoding="utf-8", newline="\n")
    (shim / "npm").chmod(0o755)
    return shim


def _env(step: dict, inputs: dict, shim: Path) -> dict:
    values = {key: INPUT.sub(lambda found: inputs[found.group(1)], str(value))
              for key, value in step.get("env", {}).items()}
    return {**os.environ, **values, "PATH": os.pathsep.join([str(shim), os.environ["PATH"]])}


def _run_job(tmp_path: Path, inputs: dict) -> tuple:
    """Each step from the check on, as the runner does: `shell: bash`, in the
    workspace, stopping at the first that exits non-zero. That step's exit and
    output, else 0 and the last step's output."""
    shim, work = _stand_in_npm(tmp_path), tmp_path / "workspace"
    work.mkdir()
    for index, step in enumerate(_steps()[_check_index():]):
        script = tmp_path / f"step-{index}.sh"
        script.write_text(step["run"], encoding="utf-8", newline="\n")
        done = subprocess.run([_bash(), "--noprofile", "--norc", "-eo", "pipefail", script.as_posix()],
                              cwd=work, env=_env(step, inputs, shim), capture_output=True, text=True, timeout=120)
        if done.returncode:
            break
    return done.returncode, done.stdout + done.stderr


def _published(tmp_path: Path) -> list:
    log = tmp_path / "npm.log"
    return log.read_text(encoding="utf-8").splitlines() if log.is_file() else []


def test_the_job_shell_is_bash_with_pipefail():
    assert _job()["defaults"]["run"]["shell"] == "bash"


# change -> what the step prints when it stops the job
STOPS = {"sha256": "crapkit.tgz: FAILED",
         "sha256-malformed": "crapkit.tgz: FAILED",
         "sha256-multiline": "crapkit.tgz: FAILED",
         "name": f"the tarball holds another-package@{VERSION}, not crapkit@{VERSION}",
         "version": f"the tarball holds crapkit@0.8.1, not crapkit@{VERSION}"}


def _digest(raw: bytes, change: str) -> str:
    good = hashlib.sha256(raw).hexdigest()
    overrides = {
        "sha256": hashlib.sha256(raw + b"x").hexdigest(),
        "sha256-malformed": f"{good}  other.tgz",
        "sha256-multiline": f"{good}\n{good}  crapkit.tgz",
    }
    return overrides.get(change, good)


@pytest.mark.parametrize("change", ["none", *STOPS])
def test_the_check_stops_any_other_tarball_before_the_publish(tmp_path, change):
    name = "another-package" if change == "name" else "crapkit"
    raw = _packed(tmp_path, name, "0.8.1" if change == "version" else VERSION)
    digest = _digest(raw, change)
    inputs = {"version": VERSION, "sha256": digest, "tarball": base64.b64encode(raw).decode("ascii")}

    code, printed = _run_job(tmp_path, inputs)

    if change == "none":
        assert (code, _published(tmp_path)) == (0, ["publish ./crapkit.tgz --access public"]), printed
    else:
        assert code != 0 and STOPS[change] in printed, printed
        assert _published(tmp_path) == []
