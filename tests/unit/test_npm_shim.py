"""npm/: the `crapkit` package on npm runs the PyPI release of its own version.

The package holds no Python and no copy of crapkit. Its one bin runs
`uvx --from crapkit==<its version> crapkit <args>` with no shell, so the version
in package.json and the lockfile is the release that runs, and the exit code,
stdout, stderr and stdin pass through. With no uv on PATH it exits 127 with one
line naming uv's install page and the pip line for the same version.

These tests run the real bin under node against a fake `uvx` first on PATH
that records what it was handed: a shell script on POSIX, and on Windows
setuptools' console-script launcher copied as `uvx.exe`, which runs the
`uvx-script.py` beside it.
"""
import importlib.util
import json
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path

import pytest

import hang_guard

ROOT = Path(__file__).resolve().parents[2]
NPM = ROOT / "npm"
PACKAGE = json.loads((NPM / "package.json").read_text(encoding="utf-8"))
VERSION = PACKAGE["version"]
NODE = shutil.which("node")
WINDOWS = os.name == "nt"

pytestmark = pytest.mark.skipif(NODE is None, reason="node is not on PATH")

# What the fake uvx does: write its argv and stdin to FAKE_UVX_RECORD, then
# exit FAKE_UVX_EXIT. With FAKE_UVX_WAIT it writes the record first and waits
# for SIGINT, which it records and then dies of; it gives up after the hang
# guard's bound, so a SIGINT that never arrives leaves no child behind.
FAKE = """import json, os, signal, sys, time
from pathlib import Path

record = Path(os.environ["FAKE_UVX_RECORD"])


def interrupted(number, frame):
    record.with_suffix(".signal").write_text("SIGINT", encoding="utf-8")
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    os.kill(os.getpid(), signal.SIGINT)


if os.environ.get("FAKE_UVX_WAIT"):
    signal.signal(signal.SIGINT, interrupted)
    record.write_text(json.dumps({"argv": sys.argv[1:], "stdin": ""}), encoding="utf-8")
    time.sleep(""" + hang_guard.CHILD_WAIT + """)
    sys.exit(0)
stdin = sys.stdin.buffer.read().decode("latin-1")
record.write_text(json.dumps({"argv": sys.argv[1:], "stdin": stdin}), encoding="utf-8")
sys.exit(int(os.environ.get("FAKE_UVX_EXIT", "7")))
"""


def _windows_launcher() -> Path:
    spec = importlib.util.find_spec("setuptools")
    launcher = spec and Path(spec.origin).parent / "cli-64.exe"
    if not launcher or not launcher.is_file():
        pytest.skip("setuptools' cli-64.exe launcher is not installed, so no fake uvx.exe can be made")
    return launcher


def fake_uvx(directory: Path, body: str = FAKE) -> Path:
    """A directory holding a fake `uvx` (`uvx.exe` on Windows) that runs BODY."""
    directory.mkdir(parents=True, exist_ok=True)
    script = directory / "uvx-script.py"
    if WINDOWS:
        shutil.copyfile(_windows_launcher(), directory / "uvx.exe")
        script.write_text(f'#!"{sys.executable}"\n{body}', encoding="utf-8")
    else:
        script.write_text(body, encoding="utf-8")
        (directory / "uvx").write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
        (directory / "uvx").chmod(0o755)
    return directory


def shim(tmp_path: Path, *args: str, path: list[Path | str], input: bytes = b"", cwd: Path | None = None,
         package: Path = NPM, **env: str) -> subprocess.CompletedProcess:
    """`node <package>/bin/crapkit.js ARGS` with PATH set to `path` alone."""
    environment = {**os.environ, "PATH": os.pathsep.join(map(str, path)),
                   "FAKE_UVX_RECORD": str(tmp_path / "record.json"), **env}
    return hang_guard.run([NODE, str(package / "bin" / "crapkit.js"), *args], input=input, env=environment,
                          cwd=cwd or tmp_path)


def recorded(tmp_path: Path) -> dict:
    return json.loads((tmp_path / "record.json").read_text(encoding="utf-8"))


ARGS = ("worklist", "--top", "5", "a path with spaces", 'say "hi" & exit', "it's", "")


def test_the_bin_hands_uvx_its_own_version_and_every_argument_whole(tmp_path):
    done = shim(tmp_path, *ARGS, path=[fake_uvx(tmp_path / "bin")])

    assert done.returncode == 7, done.stderr
    assert recorded(tmp_path)["argv"] == ["--from", f"crapkit=={VERSION}", "crapkit", *ARGS]


def test_stdin_reaches_the_child_byte_for_byte(tmp_path):
    done = shim(tmp_path, "hook-precommit", path=[fake_uvx(tmp_path / "bin")], input=b"x")

    assert done.returncode == 7, done.stderr
    assert recorded(tmp_path) == {"argv": ["--from", f"crapkit=={VERSION}", "crapkit", "hook-precommit"],
                                  "stdin": "x"}


@pytest.mark.parametrize("code", ["0", "1", "3"])
def test_the_child_s_exit_code_is_the_bin_s(tmp_path, code):
    done = shim(tmp_path, "verify", path=[fake_uvx(tmp_path / "bin")], FAKE_UVX_EXIT=code)

    assert done.returncode == int(code)


def test_with_no_uv_on_path_the_bin_exits_127_naming_uv_and_the_pip_line(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()

    done = shim(tmp_path, "--version", path=[empty])

    assert done.returncode == 127
    assert done.stdout == b""
    (line,) = done.stderr.decode("utf-8").splitlines()
    assert "https://docs.astral.sh/uv/" in line and f"pip install crapkit=={VERSION}" in line


def test_an_install_under_a_path_with_a_space_and_non_ascii_letters_runs(tmp_path):
    """npm puts the package under the repo's node_modules, so the repo's path is
    the bin's path, and the fake uvx sits under the same kind of path."""
    repo = tmp_path / "répo with spaçe"
    installed = repo / "node_modules" / "crapkit"
    shutil.copytree(NPM, installed)

    done = shim(tmp_path, "init", path=[fake_uvx(repo / "tools ü")], cwd=repo, package=installed)

    assert done.returncode == 7, done.stderr
    assert recorded(tmp_path)["argv"] == ["--from", f"crapkit=={VERSION}", "crapkit", "init"]


# --- an untrusted working directory -------------------------------------------------------------
#
# A cloned repo can hold its own `uvx`. A bare name handed to spawn lets Windows
# search the working directory before PATH, and a `.` or an empty PATH entry does
# the same on POSIX, so the bin resolves uvx itself from absolute PATH entries
# only. The working directory's copy writes a marker and exits 9.

PLANTED = """import os
from pathlib import Path

Path(os.environ["FAKE_UVX_MARKER"]).write_text("ran", encoding="utf-8")
raise SystemExit(9)
"""


def planted(tmp_path: Path) -> tuple[Path, Path]:
    """A repo holding a fake uvx (on Windows uvx.exe and uvx.cmd) that would
    write the marker, and the marker's path."""
    repo = fake_uvx(tmp_path / "cloned repo", PLANTED)
    marker = tmp_path / "planted-uvx-ran"
    if WINDOWS:
        (repo / "uvx.cmd").write_text(f'@echo ran> "{marker}"\r\n@exit /b 9\r\n', encoding="utf-8")
    return repo, marker


def test_a_uvx_in_the_working_directory_loses_to_the_one_on_path(tmp_path):
    repo, marker = planted(tmp_path)

    done = shim(tmp_path, "init", path=[fake_uvx(tmp_path / "bin")], cwd=repo, FAKE_UVX_MARKER=str(marker))

    assert done.returncode == 7, done.stderr
    assert recorded(tmp_path)["argv"] == ["--from", f"crapkit=={VERSION}", "crapkit", "init"]
    assert not marker.exists()


@pytest.mark.parametrize("entry", [".", ""], ids=["dot", "empty"])
def test_a_relative_or_empty_path_entry_never_runs_the_working_directory_s_uvx(tmp_path, entry):
    repo, marker = planted(tmp_path)
    empty = tmp_path / "empty"
    empty.mkdir()

    done = shim(tmp_path, "init", path=[entry, empty], cwd=repo, FAKE_UVX_MARKER=str(marker))

    assert done.returncode == 127, done.stderr
    (line,) = done.stderr.decode("utf-8").splitlines()
    assert "https://docs.astral.sh/uv/" in line and f"pip install crapkit=={VERSION}" in line
    assert not marker.exists()


@pytest.mark.skipif(WINDOWS, reason="POSIX signals: Windows hands Ctrl+C to every process on the console")
def test_sigint_to_the_bin_reaches_the_child_and_the_bin_exits_130(tmp_path):
    environment = {**os.environ, "PATH": str(fake_uvx(tmp_path / "bin")),
                   "FAKE_UVX_RECORD": str(tmp_path / "record.json"), "FAKE_UVX_WAIT": "1"}
    running = subprocess.Popen([NODE, str(NPM / "bin" / "crapkit.js"), "coverage"], env=environment,
                               stdin=subprocess.DEVNULL, cwd=tmp_path)
    hang_guard.wait_for(tmp_path / "record.json", running)

    running.send_signal(signal.SIGINT)

    assert hang_guard.exited(running) == 130
    assert (tmp_path / "record.signal").read_text(encoding="utf-8") == "SIGINT"


# --- the package ----------------------------------------------------------------------------------

def test_the_package_is_one_bin_with_no_dependencies_at_the_tree_s_version():
    sys.path.append(str(ROOT / "tools" / "release"))
    import release

    assert PACKAGE["name"] == "crapkit" and VERSION == release.current_version(ROOT)
    assert PACKAGE["bin"] == {"crapkit": "bin/crapkit.js"}
    assert PACKAGE["files"] == ["bin/", "README.md", "LICENSE"]
    assert PACKAGE["engines"] == {"node": ">=18"}
    assert not {"dependencies", "optionalDependencies", "peerDependencies", "scripts"} & PACKAGE.keys()
    assert (NPM / "LICENSE").read_bytes() == (ROOT / "LICENSE").read_bytes()


@pytest.mark.skipif(shutil.which("npm") is None, reason="npm is not on PATH")
def test_npm_pack_takes_exactly_the_bin_the_readme_the_license_and_package_json():
    done = hang_guard.run([shutil.which("npm"), "pack", "--dry-run", "--json"], cwd=NPM)

    assert done.returncode == 0, done.stderr
    report = json.loads(done.stdout.decode("utf-8"))
    # npm 10 prints a list of packed packages, npm 11 and later an object keyed by name.
    (packed,) = report if isinstance(report, list) else report.values()
    assert sorted(entry["path"] for entry in packed["files"]) == ["LICENSE", "README.md", "bin/crapkit.js",
                                                                  "package.json"]
    assert packed["filename"] == f"crapkit-{VERSION}.tgz"
