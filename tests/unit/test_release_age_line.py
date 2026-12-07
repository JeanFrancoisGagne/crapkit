"""Release age INFO line in `crapkit doctor`, `released` in `--version --json`,
no network calls, and README's "Staying current" Dependabot/pre-commit section."""
from __future__ import annotations

import json
import re
import socket
from datetime import date
from pathlib import Path

import pytest
import yaml

from cli_inproc_repo import commit_all, git, repo, template_repo  # noqa: F401

from crapkit.cli import admin, main, parser
from crapkit.doctor import RELEASES_URL, Finding, release_age_finding

ROOT = Path(__file__).resolve().parents[2]
SHA = "0123456789abcdef0123456789abcdef01234567"


def _installed_wheel(root: Path, stamp: dict | None = None) -> Path:
    package = root / ".venv" / "Lib" / "site-packages" / "crapkit"
    package.mkdir(parents=True)
    if stamp is not None:
        (package / parser._BUILD_STAMP).write_text(json.dumps(stamp), encoding="utf-8")
    return package


def _editable_checkout(root: Path) -> Path:
    package = root / "checkout" / "src" / "crapkit"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    git(root / "checkout", "init", "-q")
    commit_all(root / "checkout", "editable")
    return package


def _run_doctor(target: Path, capsys) -> tuple[int, str]:
    code = main(["doctor", "--repo", str(target)])
    return code, capsys.readouterr().out


# --- pure release_age_finding ------------------------------------------------


def test_today_utc_returns_a_date():
    assert isinstance(admin._today_utc(), date)


def test_release_age_finding_formats_date_days_and_releases_url():
    finding = release_age_finding("0.9.0", "2026-12-01", date(2027, 1, 15))

    assert finding == Finding(
        "INFO",
        f"crapkit 0.9.0 was released on 2026-12-01, 45 days ago; newer releases: {RELEASES_URL}",
    )


@pytest.mark.parametrize("today, expected_age", [
    (date(2026, 12, 2), "1 day ago"),
    (date(2026, 12, 1), "0 days ago"),
    (date(2026, 11, 20), "0 days ago"),
])
def test_release_age_finding_handles_singular_zero_and_behind_clock(today, expected_age):
    finding = release_age_finding("0.9.0", "2026-12-01", today)

    assert finding is not None
    assert finding.level == "INFO"
    assert f"2026-12-01, {expected_age}; newer releases: {RELEASES_URL}" in finding.text


@pytest.mark.parametrize("released", [None, "", "not-a-date", "2026-02-30"])
def test_release_age_finding_is_none_without_a_valid_date(released):
    assert release_age_finding("0.9.0", released, date(2027, 1, 15)) is None


# --- doctor INFO line and exit code invariance -------------------------------


def test_doctor_prints_release_age_line_with_frozen_clock(repo, tmp_path, monkeypatch, capsys):
    wheel = _installed_wheel(
        tmp_path, {"commit": SHA, "dirty": False, "release": True, "released": "2026-12-01"})
    monkeypatch.setattr(parser, "_package_dir", lambda: wheel)
    monkeypatch.setattr(parser, "_version_number", lambda: "0.9.0")
    monkeypatch.setattr(admin, "_today_utc", lambda: date(2027, 1, 15))

    code, out = _run_doctor(repo, capsys)

    expected = (f"INFO crapkit 0.9.0 was released on 2026-12-01, 45 days ago; "
                f"newer releases: {RELEASES_URL}")
    assert expected in out.splitlines()
    assert code == 0


def test_doctor_prints_no_age_line_without_released_and_keeps_exit_code(
        repo, tmp_path, monkeypatch, capsys):
    editable = _editable_checkout(tmp_path)
    wheel = _installed_wheel(
        tmp_path, {"commit": SHA, "dirty": False, "release": True, "released": "2026-12-01"})
    monkeypatch.setattr(admin, "_today_utc", lambda: date(2027, 1, 15))

    monkeypatch.setattr(parser, "_package_dir", lambda: editable)
    code_without, out_without = _run_doctor(repo, capsys)
    monkeypatch.setattr(parser, "_package_dir", lambda: wheel)
    code_with, out_with = _run_doctor(repo, capsys)

    assert "was released on" not in out_without
    assert RELEASES_URL not in out_without
    assert "was released on 2026-12-01, 45 days ago" in out_with
    assert code_without == code_with == 0


def test_doctor_exit_code_on_a_failing_repo_is_unchanged_by_the_age_line(
        repo, tmp_path, monkeypatch, capsys):
    """Add an unknown config key so doctor fails; exit stays 1 with or without the INFO line."""
    toml = repo / "crapkit.toml"
    toml.write_text(toml.read_text(encoding="utf-8").replace(
        "[crapkit]\n", "[crapkit]\nunknown_key = 1\n", 1), encoding="utf-8")
    editable = _editable_checkout(tmp_path)
    wheel = _installed_wheel(
        tmp_path, {"commit": SHA, "dirty": False, "release": True, "released": "2026-12-01"})
    monkeypatch.setattr(admin, "_today_utc", lambda: date(2027, 1, 15))

    monkeypatch.setattr(parser, "_package_dir", lambda: editable)
    code_without, _ = _run_doctor(repo, capsys)
    monkeypatch.setattr(parser, "_package_dir", lambda: wheel)
    code_with, out_with = _run_doctor(repo, capsys)

    assert "INFO " in out_with and "was released on 2026-12-01" in out_with
    assert code_without == code_with == 1


# --- --version --json released field and no-network contract -----------------


def test_version_json_prints_released_on_release_wheel_and_null_on_editable(
        tmp_path, monkeypatch, capsys):
    wheel = _installed_wheel(
        tmp_path, {"commit": SHA, "dirty": False, "release": True, "released": "2026-12-01"})
    editable = _editable_checkout(tmp_path)

    monkeypatch.setattr(parser, "_package_dir", lambda: wheel)
    assert main(["--version", "--json"]) == 0
    release_payload = json.loads(capsys.readouterr().out)

    monkeypatch.setattr(parser, "_package_dir", lambda: editable)
    assert main(["--version", "--json"]) == 0
    editable_payload = json.loads(capsys.readouterr().out)

    assert release_payload["released"] == "2026-12-01"
    assert editable_payload["released"] is None


def test_doctor_and_version_json_make_no_network_calls(repo, tmp_path, monkeypatch, capsys):
    wheel = _installed_wheel(
        tmp_path, {"commit": SHA, "dirty": False, "release": True, "released": "2026-12-01"})
    monkeypatch.setattr(parser, "_package_dir", lambda: wheel)
    monkeypatch.setattr(admin, "_today_utc", lambda: date(2027, 1, 15))

    def forbid_network(*args, **kwargs):
        raise AssertionError("crapkit must not open a network socket")

    monkeypatch.setattr(socket, "socket", forbid_network)

    assert main(["--version", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["released"] == "2026-12-01"

    code, out = _run_doctor(repo, capsys)
    assert code == 0
    assert "was released on 2026-12-01, 45 days ago" in out


# --- README "Staying current" section ----------------------------------------


def _staying_current_section() -> str:
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    install = text.split("\n## Install\n", 1)[1].split("\n## ", 1)[0]
    assert "\n### Staying current\n" in install, "README ## Install lacks ### Staying current"
    return install.split("\n### Staying current\n", 1)[1].split("\n### ", 1)[0]


def test_readme_staying_current_holds_valid_dependabot_yaml_and_pre_commit_autoupdate():
    section = _staying_current_section()
    fences = re.findall(r"```ya?ml\n(.*?)```", section, flags=re.DOTALL)

    assert len(fences) == 1, f"expected one YAML block in Staying current, found {len(fences)}"
    config = yaml.safe_load(fences[0])
    assert config["version"] == 2
    ecosystems = {entry["package-ecosystem"] for entry in config["updates"]}
    assert ecosystems == {"pip", "github-actions"}
    assert "pre-commit autoupdate" in section
