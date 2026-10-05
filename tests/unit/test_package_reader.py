"""The one function that turns a package.json path into the typed package.

`admin._read_package` is where the bytes enter: repotext's JSON kind reads
them (a UTF-8 BOM read past, UTF-16 and a byte that is not UTF-8 refused by
name, one JSON object), then `scaffold.npm_package` types the fields. No caller
holds the raw dict. `admin._package_object` keeps only the placement rule: a
root package.json it cannot read stops init, a nested one is skipped with one
line.

npm is the oracle for what a field reads as: `npm pkg get name version` in the
fixture's directory.
"""
from __future__ import annotations

import codecs
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from raw_git import checkout, commit, repository

from crapkit.cli import admin
from crapkit.cli.parser import main
from crapkit.errors import ConfigError
from crapkit.scaffold import NO_PACKAGE, NpmPackage, npm_package


def _write(directory: Path, body: bytes, rel: str = "package.json") -> Path:
    path = directory / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)
    return path


def _read(tmp_path: Path, payload) -> NpmPackage:
    return admin._read_package(_write(tmp_path, json.dumps(payload).encode()), "package.json")


# --- name and version ----------------------------------------------------------

NOT_A_STRING = [
    # id, the payload with the field, absent when the payload lacks it
    ("absent", {}),
    ("null", {"field": None}),
    ("number", {"field": 5}),
    ("list", {"field": ["5"]}),
    ("object", {"field": {}}),
]


@pytest.mark.parametrize("field", ["name", "version"])
def test_a_string_field_reads_as_written(tmp_path, field):
    package = _read(tmp_path, {field: "5.0.1"})

    assert getattr(package, field) == "5.0.1"


@pytest.mark.parametrize("field", ["name", "version"])
@pytest.mark.parametrize("payload", [row[1] for row in NOT_A_STRING],
                         ids=[row[0] for row in NOT_A_STRING])
def test_a_field_that_is_not_a_string_reads_none(tmp_path, field, payload):
    package = _read(tmp_path, {field if key == "field" else key: value
                               for key, value in payload.items()})

    assert getattr(package, field) is None


def test_no_package_carries_none_for_name_and_version():
    assert (NO_PACKAGE.name, NO_PACKAGE.version) == (None, None)
    assert npm_package({}) == NO_PACKAGE


# --- scripts and devDependencies: test_init_detection's shape rows, from a file --

SHAPES = [
    # id, the payload on disk, the payload npm reads it as
    ("scripts-null-beside-a-runner", {"scripts": None, "devDependencies": {"vitest": "^2.0.0"}},
     {"devDependencies": {"vitest": "^2.0.0"}}),
    ("scripts-a-number", {"scripts": 5}, {}),
    ("scripts-a-list", {"scripts": ["test"]}, {}),
    ("scripts-a-string", {"scripts": "vitest run"}, {}),
    ("script-command-null", {"scripts": {"test": None, "test:unit": "vitest"}},
     {"scripts": {"test:unit": "vitest"}}),
    ("devDependencies-null", {"scripts": {"test": "vitest run"}, "devDependencies": None},
     {"scripts": {"test": "vitest run"}}),
    ("devDependencies-a-number", {"scripts": {"test": "x"}, "devDependencies": 3},
     {"scripts": {"test": "x"}}),
    ("devDependencies-a-string", {"scripts": {"test": "x"}, "devDependencies": "vitest"},
     {"scripts": {"test": "x"}}),
    ("devDependencies-a-list", {"devDependencies": ["vitest", 7]},
     {"devDependencies": {"vitest": ""}}),
]


@pytest.mark.parametrize("payload, meant", [row[1:] for row in SHAPES],
                         ids=[row[0] for row in SHAPES])
def test_scripts_and_dev_dependencies_read_from_a_file_as_from_the_object(tmp_path, payload,
                                                                          meant):
    package = _read(tmp_path, payload)

    assert package == npm_package(payload)
    assert (package.scripts, package.dev_dependencies) == (npm_package(meant).scripts,
                                                           npm_package(meant).dev_dependencies)


# --- the bytes, where they enter -------------------------------------------------

RUNNER = {"name": "demo", "version": "1.2.3", "scripts": {"test": "vitest run"}}


def test_a_utf8_bom_is_read_past(tmp_path):
    path = _write(tmp_path, codecs.BOM_UTF8 + json.dumps(RUNNER).encode())

    assert admin._read_package(path, "package.json") == npm_package(RUNNER)


REFUSED = [
    # id, bytes, what the refusal says after the path
    ("utf16-le-bom", codecs.BOM_UTF16_LE + json.dumps(RUNNER).encode("utf-16-le"),
     "is not UTF-8 (first bytes ff fe = UTF-16"),
    ("cp1252-e9", b'{"name": "Ren\xe9"}', "is not UTF-8 (byte e9 at offset 13)"),
    ("trailing-comma", b'{\n  "name": "demo",\n}\n', "is not valid JSON ("),
    ("top-level-array", b'["demo"]', "holds an array, not a JSON object"),
]


@pytest.mark.parametrize("body, said", [row[1:] for row in REFUSED],
                         ids=[row[0] for row in REFUSED])
def test_a_file_that_is_not_one_utf8_json_object_is_refused_naming_the_path(tmp_path, body,
                                                                              said):
    path = _write(tmp_path, body, "web/package.json")

    with pytest.raises(ConfigError) as caught:
        admin._read_package(path, "web/package.json")

    assert str(caught.value).startswith(f"web/package.json {said}"), caught.value


def test_a_trailing_comma_is_refused_naming_its_line_and_column(tmp_path):
    path = _write(tmp_path, b'{\n  "name": "demo",\n}\n')

    # Python 3.13 names the comma itself, 3.12 the brace after it: a line and a column either way.
    with pytest.raises(ConfigError, match=r" at line [23] column \d+\); fix that line$"):
        admin._read_package(path, "package.json")


# --- placement: admin._package_object ------------------------------------------------

def test_a_readable_package_json_comes_back_typed(tmp_path):
    _write(tmp_path, json.dumps(RUNNER).encode(), "web/package.json")

    assert admin._package_object(tmp_path, "web/package.json") == npm_package(RUNNER)


def test_an_unreadable_root_package_json_stops_init_before_it_writes(tmp_path, capsys):
    _write(tmp_path, b"[]")
    with pytest.raises(ConfigError, match="^init wrote no file: package.json holds an array"):
        admin._package_object(tmp_path, "package.json")

    root = repository(tmp_path / "repo")
    commit(root, files={b"package.json": b"[]", b"src/app.js": b"export const a = 1;\n"})
    checkout(root)

    assert main(["init", "--repo", str(root)]) == 3
    assert capsys.readouterr().err.startswith("crapkit: init wrote no file: package.json ")
    assert not (root / "crapkit.toml").exists()


def test_an_unreadable_nested_package_json_is_skipped_with_one_line_naming_it(tmp_path, capsys):
    _write(tmp_path, b'{"name": "Ren\xe9"}', "web/package.json")

    assert admin._package_object(tmp_path, "web/package.json") is None
    err = capsys.readouterr().err
    assert err.splitlines() == [err.rstrip("\n")]
    assert err.startswith("crapkit: init skipped web/package.json: it is not UTF-8 ")


# --- npm as oracle -------------------------------------------------------------------

NPM = shutil.which("npm")
ORACLE = [
    # id, package.json bytes whose name and version are strings
    ("plain", json.dumps({"name": "demo", "version": "5.0.1"}).encode()),
    ("with-scripts", json.dumps({**RUNNER, "devDependencies": {"vitest": "1"}}).encode()),
    ("utf8-bom", codecs.BOM_UTF8 + json.dumps({"name": "calc", "version": "0.1.0"}).encode()),
]


@pytest.mark.skipif(NPM is None, reason="npm is not on PATH, so there is no oracle to ask")
@pytest.mark.parametrize("body", [row[1] for row in ORACLE], ids=[row[0] for row in ORACLE])
def test_npm_reads_the_same_name_and_version(tmp_path, body):
    path = _write(tmp_path, body)

    done = subprocess.run([NPM, "pkg", "get", "name", "version", "--json"], cwd=tmp_path,
                          capture_output=True, timeout=120)

    assert done.returncode == 0, done.stderr
    package = admin._read_package(path, "package.json")
    assert json.loads(done.stdout) == {"name": package.name, "version": package.version}
