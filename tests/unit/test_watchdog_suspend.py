"""A machine that sleeps while a lane runs: the watch reads the gap as a sleep.

Windows' clock keeps counting while the machine sleeps, so the first poll after a
resume read the whole sleep as silence and killed a lane that never stopped
printing, and the sleep counted against `timeout_seconds` too. Each test here
moves the clock `crapkit.procs` reads JUMP seconds forward at a moment the child
picks: one second after its first line, so the watch has seen that line first.
"""
import json
import re
import sys
import time

import pytest

from crapkit import procs
from crapkit.config import Lane
from crapkit.lanes import run_lane
from crapkit.procs import NoProgress, run_bounded

JUMP = 600
_SLACK = 4      # process start and kill on a loaded host, on top of a bound

_GAP_LINE = re.compile(r"\[crapkit\] the clock jumped (\d+)s between two checks "
                       r"\(the machine slept\?\); silence and deadline timers moved by \1s")
_ARTIFACT = json.dumps({"C:/r/src/a.ts": {"fnMap": {}, "f": {}, "branchMap": {}, "b": {}}})


class _SleptClock:
    """The real time module, except that monotonic() runs JUMP seconds ahead from
    the first read after the child touches `marker`. `jumped_at` is that read's
    real time."""

    def __init__(self, marker) -> None:
        self.marker, self.jumped_at = marker, None

    def monotonic(self) -> float:
        now = time.monotonic()
        if self.jumped_at is None and self.marker.exists():
            self.jumped_at = now
        return now if self.jumped_at is None else now + JUMP

    def __getattr__(self, name):
        return getattr(time, name)


@pytest.fixture
def slept(tmp_path, monkeypatch):
    clock = _SleptClock(tmp_path / "slept")
    monkeypatch.setattr(procs, "time", clock)
    return clock


def _child(tmp_path, *after_the_sleep: str) -> str:
    """A command that prints a line, waits a second, puts the machine to sleep
    and then runs the `after_the_sleep` lines."""
    script = tmp_path / "child.py"
    script.write_text("\n".join(["import pathlib, time",
                                 "print('line 1', flush=True)",
                                 "time.sleep(1)",
                                 f"pathlib.Path({str(tmp_path / 'slept')!r}).touch()",
                                 *after_the_sleep, ""]), encoding="utf-8")
    return f'"{sys.executable}" "{script}"'


def _since_the_jump(clock: _SleptClock) -> float:
    assert clock.jumped_at is not None, "the clock never jumped: this proved nothing"
    return time.monotonic() - clock.jumped_at


def test_a_lane_that_prints_through_a_sleep_runs_to_its_exit(tmp_path, slept):
    """The field case: a lane printing every 2 s, a 600 s sleep between two of its
    lines, and no_progress_seconds = 300. The lane exits 0, and its log says once
    that the clock jumped and by how much."""
    artifact = tmp_path / "cov.json"
    command = _child(tmp_path,
                     "time.sleep(1)", "print('line 2', flush=True)",
                     "time.sleep(2)", "print('line 3', flush=True)",
                     f"pathlib.Path({str(artifact)!r}).write_text({_ARTIFACT!r})")
    lane = Lane(name="asleep", command=command, artifact="cov.json", parser="istanbul",
                scopes=(), no_progress_seconds=300)

    outcome = run_lane(tmp_path, lane)

    assert outcome.provenance["exit_code"] == 0
    _since_the_jump(slept)
    log = (tmp_path / ".crapkit" / "lane-asleep.log").read_text(encoding="utf-8")
    gaps = [int(match[1]) for match in _GAP_LINE.finditer(log)]
    assert len(gaps) == 1, log
    assert JUMP <= gaps[0] <= JUMP + 2, log


def test_silence_after_the_wake_still_kills_the_command(tmp_path, slept):
    """The watch skips the sleep, not the silence after it. A child silent from
    the sleep on dies once it has been silent for the bound in real seconds. The
    field bound is 300 s; 3 s keeps the case in the unit suite."""
    with open(tmp_path / "out.log", "w", encoding="utf-8") as fh:
        with pytest.raises(NoProgress) as caught:
            run_bounded(_child(tmp_path, "time.sleep(30)"), None, stream=fh,
                        no_progress=3, cwd=tmp_path)

    silent = _since_the_jump(slept)
    assert caught.value.seconds == 3
    assert 3 <= silent < 3 + _SLACK, f"killed {silent:.1f}s after the wake"


def test_the_deadline_counts_only_the_command_s_own_seconds(tmp_path, slept):
    """timeout_seconds = 5 and a 600 s sleep one second after the first line: the
    run is cut after 5 real seconds of its own, not at the jump that made the
    clock read past the deadline."""
    started = time.monotonic()
    with open(tmp_path / "out.log", "w", encoding="utf-8") as fh:
        code = run_bounded(_child(tmp_path, "time.sleep(30)"), 5, stream=fh,
                           no_progress=3600, cwd=tmp_path)

    ran = time.monotonic() - started
    _since_the_jump(slept)
    assert code is None
    assert 5 <= ran < 5 + _SLACK, f"cut after {ran:.1f}s"
