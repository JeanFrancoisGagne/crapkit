"""The four hosts an adapter cell drives, fresh and upgraded from N-1, each
made ready by kit/hosts.py inside the one core image.

    lin-host-<host>-<state>   push, crapkit-deploy:core
    win-host-<host>-<state>   nightly, natively on Windows

<host> is claude-code, codex, cursor-agent or omp, and <state> fresh or
upgrade. Every cell runs the host's own `--version` with no network and finds
its pin. Fresh: no crapkit on PATH and none in the host's config. Upgrade:
`crapkit --version` names N-1 and the host's config names crapkit; then the
upgrade guide's pip row installs the candidate over it, and the guide's
`crapkit --version` check names the candidate. There is no macOS host cell.
"""
from __future__ import annotations

import pytest

from kit import gitmirror, hosts, profiles, state, wheels
from kit.cells import cell

PACKET = "release-bytes-07"
PIP = "pip in the active environment"
PLACES = {"linux": ("lin", "core", "push"), "windows": ("win", None, "nightly")}
SCENARIOS = {"fresh": "fresh: pinned host CLI prints its version offline; no crapkit on PATH or in its config",
             "upgrade": "upgrade: N-1 wired as its docs say; host config names crapkit; candidate installs over it"}


def _marks(decorator) -> list:
    """The marks a decorator puts on a test (a lambda would read as a mark argument)."""
    def test():
        pass
    return decorator(test).pytestmark


def _host_cells(os_name: str) -> list:
    """One parameter per host and state, each marked by @cell as its own cell."""
    prefix, image, cadence = PLACES[os_name]
    return [pytest.param(name, state_name, id=f"{name}-{state_name}", marks=_marks(cell(
        f"{prefix}-host-{name}-{state_name}", channel="host fixture (kit/hosts.py)", harness=name,
        scenario=SCENARIOS[state_name], use_cases="host adapter cells", os=os_name, image=image, cadence=cadence)))
        for name in hosts.HOSTS for state_name in hosts.STATES]


def pinned(name: str) -> str:
    """The version text the host's CLI prints, as pins.toml holds it."""
    spec = profiles.pins()["harness"][name]
    return spec.get("prints", spec["version"])


def crapkit_version(box) -> list[str]:
    return box.run(["crapkit", "--version"], expect=0).stdout.split()


def names_crapkit(host: hosts.Host) -> bool:
    return host.config.is_file() and "crapkit" in host.config.read_text(encoding="utf-8")


def check(box, candidate, name: str, state_name: str) -> None:
    mirror = gitmirror.make(box) if state_name == "upgrade" else None
    host = hosts.prepare(box, name, state_name, mirror)
    printed = box.run([host.command, "--version"], expect=0)

    assert pinned(name) in printed.stdout + printed.stderr, box.transcript.text()
    if state_name == "fresh":
        assert box.which("crapkit") is None and not names_crapkit(host)
        return
    assert wheels.n_minus_1() in crapkit_version(box) and names_crapkit(host), box.transcript.text()
    state.upgrade_to(box, box.root, candidate, state.upgrade_line(PIP))
    assert candidate.version in crapkit_version(box)


@pytest.mark.parametrize("name, state_name", _host_cells("linux"))
def test_lin_host(box, candidate, name, state_name):
    check(box, candidate, name, state_name)


@pytest.mark.parametrize("name, state_name", _host_cells("windows"))
def test_win_host(box, candidate, name, state_name):
    check(box, candidate, name, state_name)
