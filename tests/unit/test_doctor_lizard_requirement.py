"""doctor's lizard line reads the lizard requirement of the running crapkit.

crapkit pins lizard exactly, because a newer lizard moves counts. The FAIL for a
missing lizard said `pip install lizard`, which installs PyPI's newest, and the
ok line passed any installed version. Both now read the requirement from
crapkit's installed metadata: the FAIL installs that requirement, and an exact
pin that another installed version breaks prints a WARN. A source tree with no
installed metadata names bare `lizard`, as before.
"""
from __future__ import annotations

import importlib.metadata
import json
import subprocess
import sys
import types

import pytest

from crapkit.cli import admin, main
from crapkit.launchers import pip_install

PIN = "lizard==1.24.0"
QUOTED = f'"{PIN}"'  # the word the shell keeps whole


def declare(monkeypatch, *lines: str) -> None:
    """crapkit's installed metadata, declaring `lines` as its requirements."""
    real = importlib.metadata.requires
    monkeypatch.setattr(importlib.metadata, "requires",
                        lambda name: list(lines) if name == "crapkit" else real(name))


def no_metadata(monkeypatch) -> None:
    """A source tree: no crapkit distribution is installed."""
    real = importlib.metadata.requires

    def requires(name):
        if name == "crapkit":
            raise importlib.metadata.PackageNotFoundError(name)
        return real(name)

    monkeypatch.setattr(importlib.metadata, "requires", requires)


def installed_lizard(monkeypatch, version: str | None) -> None:
    """The lizard `import lizard` finds: one at `version`, or none at all."""
    module = None if version is None else types.SimpleNamespace(version=version)
    monkeypatch.setitem(sys.modules, "lizard", module)


def install_line(requirement: str) -> str:
    return pip_install(sys.executable, requirement, admin._shell_quote(sys.executable))


# --- lizard missing ------------------------------------------------------------------------

def test_a_missing_lizard_installs_the_pin_crapkit_declares(monkeypatch):
    declare(monkeypatch, PIN, 'pytest>=8; extra == "dev"')
    installed_lizard(monkeypatch, None)

    (finding,) = admin._doctor_tools()

    assert finding.level == "FAIL"
    assert f"run `{install_line(QUOTED)}`, or reinstall crapkit" in finding.text, finding.text
    assert finding.text.endswith(' "lizard==1.24.0"`, or reinstall crapkit')


@pytest.mark.parametrize("metadata", [
    no_metadata,
    lambda monkeypatch: declare(monkeypatch, 'pytest>=8; extra == "dev"'),
    lambda monkeypatch: declare(monkeypatch, 'lizard==1.25.0; extra == "edge"'),
], ids=["none-installed", "no-lizard-line", "only-an-extra-s-lizard"])
def test_a_missing_lizard_with_no_declared_requirement_installs_bare_lizard(monkeypatch,
                                                                            metadata):
    metadata(monkeypatch)
    installed_lizard(monkeypatch, None)

    (finding,) = admin._doctor_tools()

    assert finding.level == "FAIL"
    assert f"run `{install_line('lizard')}`, or reinstall crapkit" in finding.text, finding.text
    assert finding.text.endswith(" lizard`, or reinstall crapkit")


# --- lizard installed ----------------------------------------------------------------------

def test_another_lizard_under_an_exact_pin_warns_with_both_versions_and_the_install(monkeypatch):
    declare(monkeypatch, PIN)
    installed_lizard(monkeypatch, "1.24.3")

    (finding,) = admin._doctor_tools()

    assert finding.level == "WARN"
    assert finding.text == (f"lizard 1.24.3 is installed; this crapkit requires {PIN} - run "
                            f"`{install_line(QUOTED)}`"), finding.text


@pytest.mark.parametrize("requirement, installed", [
    (PIN, "1.24.0"),
    ("lizard>=1.17", "1.24.3"),
    ("lizard<2,>=1.17", "1.24.3"),
], ids=["the-pinned-version", "a-floor", "a-range"])
def test_the_pinned_lizard_or_any_lizard_under_a_range_reads_ok(monkeypatch, requirement,
                                                                installed):
    """A specifier other than an exact pin is not judged: crapkit has no
    specifier parser, and its own pin is exact."""
    declare(monkeypatch, requirement)
    installed_lizard(monkeypatch, installed)

    assert admin._doctor_tools() == [admin.Finding("ok", f"lizard {installed}")]


def test_a_source_tree_reads_any_lizard_as_ok(monkeypatch):
    no_metadata(monkeypatch)
    installed_lizard(monkeypatch, "1.24.3")

    assert admin._doctor_tools() == [admin.Finding("ok", "lizard 1.24.3")]


def test_installed_metadata_yields_a_versioned_requirement():
    """The parse reads the lines the build backend really writes."""
    try:
        importlib.metadata.requires("crapkit")
    except importlib.metadata.PackageNotFoundError:
        pytest.skip("crapkit runs from a source tree with no installed metadata")

    assert admin._lizard_requirement().startswith(("lizard==", "lizard>", "lizard<", "lizard~",
                                                   "lizard!")), admin._lizard_requirement()


# --- doctor --json -------------------------------------------------------------------------

def _doctor_json(repo, monkeypatch, capsys, version: str) -> tuple[int, dict]:
    monkeypatch.setattr(admin, "_lizard_version", lambda: version)
    code = main(["doctor", "--repo", str(repo), "--json"])
    return code, json.loads(capsys.readouterr().out)


def test_doctor_json_carries_the_warn_and_exits_as_the_ok_line_did(tmp_path, monkeypatch, capsys):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    source = tmp_path / "src" / "example.py"
    source.parent.mkdir()
    source.write_text("def answer():\n    return 42\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "src"], check=True)
    (tmp_path / "crapkit.toml").write_text(
        '[[scope]]\nname="src"\npaths=["src"]\nlanguages=["python"]\ncoverage_optional=true\n',
        encoding="utf-8")
    monkeypatch.setenv("CRAPKIT_RESOURCE_DIR", str(tmp_path / "worker-slots"))
    declare(monkeypatch, PIN)
    warn = (f"lizard 1.24.3 is installed; this crapkit requires {PIN} - run "
            f"`{install_line(QUOTED)}`")

    ok_code, ok_report = _doctor_json(tmp_path, monkeypatch, capsys, "1.24.0")
    code, report = _doctor_json(tmp_path, monkeypatch, capsys, "1.24.3")

    assert warn in report["warnings"], report["warnings"]
    assert warn not in ok_report["warnings"]
    assert report["warnings"] == [*ok_report["warnings"], warn]
    assert code == ok_code
    assert report["problems"] == ok_report["problems"]
