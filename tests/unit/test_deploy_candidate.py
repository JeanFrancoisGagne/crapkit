"""tools/deploy/candidate.py stamps the tree under test past every release.

pip, uv and pipx only treat the candidate as an upgrade when its version is
higher than the newest release the wheelhouse holds. A tree still at the
released version gets one patch more, written through release.py's own
SURFACES table so README, pyproject and the manifests all agree.
"""
import hashlib
import importlib.util
import io
import json
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.append(str(ROOT / "tools" / "deploy"))

import candidate  # noqa: E402


def _load(name, path):
    """A kit module by path, so the unit session never puts tests/deploy on sys.path."""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


wheels = _load("deploy_candidate_wheels", ROOT / "tests" / "deploy" / "kit" / "wheels.py")

RELEASE_PY = '''from typing import NamedTuple
class Surface(NamedTuple):
    path: str
    pattern: str
    count: int
SURFACES = (
    Surface("pyproject.toml", 'version = "{v}"', 1),
    Surface("README.md", "crapkit {v}\\n", 1),
    Surface("README.md", "rev: v{v}", 1),
)
'''


@pytest.mark.parametrize("tree, newest, stamped", [
    ("0.8.0", "0.8.0", "0.8.1"),
    ("0.7.9", "0.8.0", "0.8.1"),
    ("0.9.0", "0.8.0", "0.9.0"),
])
def test_the_stamp_is_past_the_newest_release(tree, newest, stamped):
    assert candidate.stamp_version(tree, newest) == stamped


def _tar(tmp_path, files):
    path = tmp_path / "tree.tar"
    with tarfile.open(path, "w") as tar:
        for name, text in files.items():
            data = text.encode("utf-8")
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return path


@pytest.fixture
def tree(tmp_path):
    return _tar(tmp_path, {
        "pyproject.toml": '[project]\nname = "crapkit"\nversion = "0.8.0"\n',
        "README.md": "$ crapkit --version\ncrapkit 0.8.0\n\n    rev: v0.8.0\n",
        "tools/release/release.py": RELEASE_PY,
    })


@pytest.fixture
def lock(tmp_path):
    path = tmp_path / "wheelhouse.lock"
    path.write_text('[newest]\ncrapkit = "0.8.0"\nlizard = "1.24.0"\n', encoding="utf-8")
    return path


def fake_build(root, dist, python=None):
    dist.mkdir()
    for name in ("crapkit-0.8.1-py3-none-any.whl", "crapkit-0.8.1.tar.gz"):
        (dist / name).write_bytes(b"")
    return sorted(dist.iterdir())


def test_every_surface_names_the_candidate(tree, lock, tmp_path, monkeypatch):
    monkeypatch.setattr(candidate, "build", fake_build)
    record = candidate.candidate(tree, tmp_path / "out", lock)
    staged = tmp_path / "out" / "staged"

    assert record["version"] == "0.8.1"
    assert 'version = "0.8.1"' in (staged / "pyproject.toml").read_text(encoding="utf-8")
    assert (staged / "README.md").read_text(encoding="utf-8") == (
        "$ crapkit --version\ncrapkit 0.8.1\n\n    rev: v0.8.1\n")
    assert sorted(record["stamped"]) == ["README.md", "pyproject.toml"]


def test_the_record_names_both_artifacts_and_the_release_it_follows(tree, lock, tmp_path, monkeypatch):
    monkeypatch.setattr(candidate, "build", fake_build)
    candidate.candidate(tree, tmp_path / "out", lock)
    record = json.loads((tmp_path / "out" / "candidate.json").read_text(encoding="utf-8"))

    assert (record["wheel"], record["sdist"]) == ("crapkit-0.8.1-py3-none-any.whl", "crapkit-0.8.1.tar.gz")
    assert (record["tree_version"], record["newest_release"]) == ("0.8.0", "0.8.0")
    assert len(record["source_hash"]) == len(record["file_list_hash"]) == 64


def test_the_source_hash_moves_with_a_byte_and_the_list_hash_does_not(tmp_path):
    root = tmp_path / "t"
    root.mkdir()
    (root / "a.py").write_text("X = 1\n", encoding="utf-8")
    before = candidate.hashes(root)
    (root / "a.py").write_text("X = 2\n", encoding="utf-8")
    after = candidate.hashes(root)

    assert before["source_hash"] != after["source_hash"]
    assert before["file_list_hash"] == after["file_list_hash"]


def test_the_built_path_records_its_source_and_the_sha256_of_each_file(tree, lock, tmp_path, monkeypatch):
    monkeypatch.setattr(candidate, "build", fake_build)
    record = candidate.candidate(tree, tmp_path / "out", lock)
    dist = tmp_path / "out" / "dist"

    assert record["source"] == "built"
    assert record["artifacts"] == {path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                                   for path in dist.iterdir()}
    assert record == json.loads((tmp_path / "out" / "candidate.json").read_text(encoding="utf-8"))


# --- --prebuilt DIR: a release's own files, checked by sha256, never built or stamped ----------

WHEEL = "crapkit-0.9.0-py3-none-any.whl"
SDIST = "crapkit-0.9.0.tar.gz"


def _refuse_build(*args, **kwargs):
    raise AssertionError("a --prebuilt run built a wheel")


@pytest.fixture
def released(tmp_path):
    """A tree already past the newest release, as `release.py bump` leaves it."""
    return _tar(tmp_path, {
        "pyproject.toml": '[project]\nname = "crapkit"\nversion = "0.9.0"\n',
        "README.md": "$ crapkit --version\ncrapkit 0.9.0\n",
        "tools/release/release.py": RELEASE_PY,
    })


def _wheel(path, version):
    with zipfile.ZipFile(path, "w") as wheel:
        wheel.writestr("crapkit/__init__.py", f'__version__ = "{version}"\n')
        wheel.writestr(f"crapkit-{version}.dist-info/METADATA",
                       f"Metadata-Version: 2.1\nName: crapkit\nVersion: {version}\n")
    return path


def _digests(directory) -> dict:
    return {path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in directory.iterdir() if path.name != "SHA256SUMS"}


def _sums(directory, text=None) -> str:
    """SHA256SUMS in sha256sum's own form over every other file in directory, or text as given."""
    if text is None:
        text = "".join(f"{digest}  {name}\n" for name, digest in sorted(_digests(directory).items()))
    (directory / "SHA256SUMS").write_bytes(text.encode("utf-8"))
    return text


@pytest.fixture
def prebuilt(tmp_path):
    directory = tmp_path / "release-files"
    directory.mkdir()
    _wheel(directory / WHEEL, "0.9.0")
    (directory / SDIST).write_bytes(b"the release's sdist bytes")
    _sums(directory)
    return directory


def _main(tree, lock, tmp_path, directory) -> int:
    return candidate.main(["--tree", str(tree), "--out", str(tmp_path / "out"), "--lock", str(lock),
                           "--prebuilt", str(directory)])


def _refusal(tree, lock, tmp_path, directory, capsys) -> str:
    assert _main(tree, lock, tmp_path, directory) == 1
    return capsys.readouterr().err


def test_matching_files_are_installed_as_they_are_and_recorded_by_digest(released, lock, prebuilt, tmp_path,
                                                                         monkeypatch):
    monkeypatch.setattr(candidate, "build", _refuse_build)
    out = tmp_path / "out"

    record = candidate.candidate(released, out, lock, prebuilt=prebuilt)

    assert (record["source"], record["artifacts"]) == ("prebuilt", _digests(prebuilt))
    assert (record["version"], record["stamped"]) == ("0.9.0", [])
    assert sorted(path.name for path in (out / "dist").iterdir()) == sorted([SDIST, WHEEL])
    for name in (WHEEL, SDIST):
        assert (out / "dist" / name).read_bytes() == (prebuilt / name).read_bytes()
    loaded = wheels.Candidate.load(out)
    assert (loaded.version, loaded.wheel, loaded.sdist) == ("0.9.0", out / "dist" / WHEEL, out / "dist" / SDIST)
    assert (loaded.source, loaded.artifacts) == ("prebuilt", _digests(prebuilt))


def test_a_built_candidate_loads_with_its_source_and_artifacts(tree, lock, tmp_path, monkeypatch):
    monkeypatch.setattr(candidate, "build", fake_build)
    record = candidate.candidate(tree, tmp_path / "out", lock)

    loaded = wheels.Candidate.load(tmp_path / "out")

    assert (loaded.source, loaded.artifacts) == ("built", record["artifacts"])


def test_a_prebuilt_run_prints_where_its_files_came_from(released, lock, prebuilt, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(candidate, "build", _refuse_build)

    assert _main(released, lock, tmp_path, prebuilt) == 0
    assert capsys.readouterr().out == (
        f"candidate: crapkit 0.9.0 (pre-built {WHEEL}, {SDIST}; each sha256 matches SHA256SUMS)\n")


def test_one_changed_byte_in_the_wheel_is_refused_naming_both_digests(released, lock, prebuilt, tmp_path,
                                                                      monkeypatch, capsys):
    monkeypatch.setattr(candidate, "build", _refuse_build)
    expected = _digests(prebuilt)[WHEEL]
    data = bytearray((prebuilt / WHEEL).read_bytes())
    data[-1] ^= 1
    (prebuilt / WHEEL).write_bytes(bytes(data))
    observed = hashlib.sha256(bytes(data)).hexdigest()

    err = _refusal(released, lock, tmp_path, prebuilt, capsys)

    assert f"{WHEEL}: SHA256SUMS says {expected}, the file hashes to {observed}" in err


def test_a_file_sha256sums_names_and_the_directory_lacks_is_refused(released, lock, prebuilt, tmp_path,
                                                                    monkeypatch, capsys):
    monkeypatch.setattr(candidate, "build", _refuse_build)
    (prebuilt / SDIST).unlink()

    assert f"SHA256SUMS names {SDIST}, which {prebuilt} lacks" in _refusal(released, lock, tmp_path, prebuilt, capsys)


def test_a_file_sha256sums_does_not_name_is_refused(released, lock, prebuilt, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(candidate, "build", _refuse_build)
    (prebuilt / "notes.txt").write_text("left over\n", encoding="utf-8")

    err = _refusal(released, lock, tmp_path, prebuilt, capsys)

    assert f"{prebuilt} holds notes.txt, which SHA256SUMS does not name" in err


def test_a_directory_with_no_sha256sums_is_refused(released, lock, prebuilt, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(candidate, "build", _refuse_build)
    (prebuilt / "SHA256SUMS").unlink()

    assert f"{prebuilt} holds no SHA256SUMS" in _refusal(released, lock, tmp_path, prebuilt, capsys)


@pytest.mark.parametrize("change", ["two wheels", "no sdist"])
def test_anything_but_one_wheel_and_one_sdist_is_refused_naming_what_the_directory_holds(
        change, released, lock, prebuilt, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(candidate, "build", _refuse_build)
    if change == "two wheels":
        _wheel(prebuilt / "crapkit-0.9.0-py3-none-manylinux_2_17_x86_64.whl", "0.9.0")
    else:
        (prebuilt / SDIST).unlink()
    _sums(prebuilt)
    held = ", ".join(sorted(_digests(prebuilt)))

    err = _refusal(released, lock, tmp_path, prebuilt, capsys)

    assert f"{prebuilt} must hold one wheel and one sdist; SHA256SUMS names {held}" in err


def test_a_wheel_of_another_version_than_the_tree_is_refused_naming_both(released, lock, tmp_path, monkeypatch,
                                                                         capsys):
    monkeypatch.setattr(candidate, "build", _refuse_build)
    directory = tmp_path / "other"
    directory.mkdir()
    _wheel(directory / "crapkit-0.9.1-py3-none-any.whl", "0.9.1")
    (directory / "crapkit-0.9.1.tar.gz").write_bytes(b"sdist")
    _sums(directory)

    err = _refusal(released, lock, tmp_path, directory, capsys)

    assert "crapkit-0.9.1-py3-none-any.whl is crapkit 0.9.1, but the staged tree's pyproject.toml says 0.9.0" in err


def test_a_wheel_whose_name_and_metadata_disagree_is_refused_naming_both(released, lock, prebuilt, tmp_path,
                                                                         monkeypatch, capsys):
    monkeypatch.setattr(candidate, "build", _refuse_build)
    _wheel(prebuilt / WHEEL, "0.9.1")
    _sums(prebuilt)

    err = _refusal(released, lock, tmp_path, prebuilt, capsys)

    assert f"{WHEEL}: its file name says 0.9.0, its METADATA says Version 0.9.1" in err


@pytest.mark.parametrize("data", [b"not a zip archive", "no METADATA"])
def test_a_wheel_with_no_readable_metadata_is_refused(data, released, lock, prebuilt, tmp_path, monkeypatch,
                                                      capsys):
    monkeypatch.setattr(candidate, "build", _refuse_build)
    if isinstance(data, bytes):
        (prebuilt / WHEEL).write_bytes(data)
    else:
        with zipfile.ZipFile(prebuilt / WHEEL, "w") as wheel:
            wheel.writestr("crapkit/__init__.py", "")
    _sums(prebuilt)

    assert f"{WHEEL} holds no readable METADATA" in _refusal(released, lock, tmp_path, prebuilt, capsys)


def test_a_tree_not_above_the_newest_release_is_refused_naming_both_versions(tree, lock, prebuilt, tmp_path,
                                                                             monkeypatch, capsys):
    """tree is at 0.8.0, the lock's newest release. Pre-built bytes cannot be stamped."""
    monkeypatch.setattr(candidate, "build", _refuse_build)

    err = _refusal(tree, lock, tmp_path, prebuilt, capsys)

    assert "the staged tree is crapkit 0.8.0, not above wheelhouse.lock's newest release 0.8.0" in err
    assert not (tmp_path / "out" / "dist").exists()
    assert 'version = "0.8.0"' in (tmp_path / "out" / "staged" / "pyproject.toml").read_text(encoding="utf-8")


@pytest.mark.parametrize("form", ["bom", "crlf", "binary"])
def test_sha256sums_reads_the_same_with_a_bom_crlf_or_the_binary_marker(form, released, lock, prebuilt, tmp_path,
                                                                        monkeypatch):
    monkeypatch.setattr(candidate, "build", _refuse_build)
    plain = (prebuilt / "SHA256SUMS").read_text(encoding="utf-8")
    text = {"bom": "﻿" + plain, "crlf": plain.replace("\n", "\r\n"), "binary": plain.replace("  ", " *")}[form]
    _sums(prebuilt, text)

    record = candidate.candidate(released, tmp_path / "out", lock, prebuilt=prebuilt)

    assert record["artifacts"] == _digests(prebuilt)


@pytest.mark.parametrize("line", ["abc123  " + WHEEL, "z" * 64 + "  " + WHEEL, "0" * 64 + "  ", WHEEL])
def test_a_line_that_is_not_a_digest_and_a_name_is_refused_quoting_it(line, released, lock, prebuilt, tmp_path,
                                                                      monkeypatch, capsys):
    monkeypatch.setattr(candidate, "build", _refuse_build)
    _sums(prebuilt, (prebuilt / "SHA256SUMS").read_text(encoding="utf-8") + line + "\n")

    err = _refusal(released, lock, tmp_path, prebuilt, capsys)

    assert f"SHA256SUMS line 3 is not a 64-hex sha256 and a file name: {line!r}" in err


def test_help_lists_prebuilt_and_the_docstring_says_it_builds_and_stamps_nothing():
    shown = candidate._parser().format_help()

    assert "--prebuilt DIR" in shown
    assert "SHA256SUMS" in candidate.__doc__
    assert "builds nothing and stamps nothing" in " ".join(candidate.__doc__.split())
