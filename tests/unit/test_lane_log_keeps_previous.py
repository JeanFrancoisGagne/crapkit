"""A rerun keeps the last run's lane log as lane-<name>.previous.log.

A lane failure points at its log, and rerunning is the usual next step. A fresh
run used to open that log from zero and delete its rotated `.1` block, so the
rerun erased the only record of the run that failed before anyone read it.
"""
import os

import pytest

from crapkit import lanes
from crapkit.config import Lane
from crapkit.errors import ToolError
from crapkit.procs import NoProgress

LANE = Lane(name="py", command="suite --cov", artifact="cov.json", parser="istanbul", scopes=())


def _failed_run(root, monkeypatch, output, lane=LANE, ending=lambda: 1) -> str:
    """One lane run whose command writes `output`, then ends as `ending` says
    and leaves no artifact. Returns the refusal the run raised."""
    def command(line, timeout, *, stream, **kwargs):
        stream.write(output)
        return ending()

    monkeypatch.setattr(lanes, "run_bounded", command)
    with pytest.raises(ToolError) as refused:
        lanes.run_lane(root, lane)
    return str(refused.value)


def _text(*paths) -> str:
    """The files' bytes joined in order, with the platform's line ends read as
    newlines. Joined first, so a line end the rotation split still reads as one."""
    joined = b"".join(path.read_bytes() for path in paths)
    return joined.replace(os.linesep.encode(), b"\n").decode()


def _run_log(output: str) -> str:
    """The log one attempt of LANE writes around `output`."""
    return f"$ suite --cov\n{output}\n(exit 1)\n"


def test_a_rerun_keeps_the_first_runs_bytes_in_the_previous_log(tmp_path, monkeypatch):
    logs = tmp_path / ".crapkit"

    _failed_run(tmp_path, monkeypatch, "first run\n")
    _failed_run(tmp_path, monkeypatch, "second run\n")

    assert _text(logs / "lane-py.previous.log") == _run_log("first run\n")
    assert _text(logs / "lane-py.log") == _run_log("second run\n")


def test_a_third_run_replaces_the_previous_log_with_the_seconds(tmp_path, monkeypatch):
    logs = tmp_path / ".crapkit"

    for output in ("first run\n", "second run\n", "third run\n"):
        _failed_run(tmp_path, monkeypatch, output)

    assert sorted(path.name for path in logs.glob("lane-py*")) == ["lane-py.log", "lane-py.previous.log"]
    assert _text(logs / "lane-py.previous.log") == _run_log("second run\n")
    assert _text(logs / "lane-py.log") == _run_log("third run\n")


def test_a_rotated_run_moves_its_block_and_a_later_unrotated_run_drops_it(tmp_path, monkeypatch):
    logs = tmp_path / ".crapkit"
    lane = LANE._replace(log_max_bytes=64)
    first = "a" * 60 + "\n"  # one rotation at 64 bytes, and under 128 so no byte is dropped

    _failed_run(tmp_path, monkeypatch, first, lane)
    assert (logs / "lane-py.log.1").is_file(), "the first run rotated"
    _failed_run(tmp_path, monkeypatch, "b\n", lane)

    assert _text(logs / "lane-py.previous.log.1", logs / "lane-py.previous.log") == _run_log(first)
    assert not (logs / "lane-py.log.1").exists()
    assert all(path.stat().st_size <= 64 for path in logs.glob("lane-py*"))

    _failed_run(tmp_path, monkeypatch, "c\n", lane)

    assert not (logs / "lane-py.previous.log.1").exists()
    assert _text(logs / "lane-py.previous.log") == _run_log("b\n")


def test_a_retry_appends_to_its_runs_log_and_leaves_the_previous_one(tmp_path, monkeypatch):
    logs = tmp_path / ".crapkit"

    _failed_run(tmp_path, monkeypatch, "earlier run\n")
    _failed_run(tmp_path, monkeypatch, "attempt\n", LANE._replace(retries=1))

    assert _text(logs / "lane-py.previous.log") == _run_log("earlier run\n")
    assert _text(logs / "lane-py.log") == (
        _run_log("attempt\n") + "\n--- attempt 2 ---\n" + _run_log("attempt\n"))


def test_an_unlimited_log_keeps_the_previous_run_and_its_retry_appends_whole(tmp_path, monkeypatch):
    logs = tmp_path / ".crapkit"
    lane = LANE._replace(log_max_bytes=0, retries=1)

    _failed_run(tmp_path, monkeypatch, "first run\n", lane)
    _failed_run(tmp_path, monkeypatch, "second run\n", lane)

    attempts = _run_log("{}") + "\n--- attempt 2 ---\n" + _run_log("{}")
    assert _text(logs / "lane-py.previous.log") == attempts.format("first run\n", "first run\n")
    assert _text(logs / "lane-py.log") == attempts.format("second run\n", "second run\n")


def _stalls():
    raise NoProgress(5)


ENDINGS = {"no artifact": lambda: 1, "timeout": lambda: None, "no progress": _stalls}


@pytest.mark.parametrize("ending", ENDINGS.values(), ids=list(ENDINGS))
def test_a_failure_names_the_previous_runs_log_once_one_exists(tmp_path, monkeypatch, ending):
    log = tmp_path / ".crapkit" / "lane-py.log"

    first = _failed_run(tmp_path, monkeypatch, "first run\n", ending=ending)
    second = _failed_run(tmp_path, monkeypatch, "second run\n", ending=ending)

    assert f"log: {log}" in first and "previous run's log" not in first
    assert f"log: {log}; previous run's log: {log.with_name('lane-py.previous.log')}" in second



def test_command_log_refuses_negative_max_bytes_and_wraps_unlimited_open_oserror(tmp_path, monkeypatch):
    from pathlib import Path
    from crapkit.logs import command_log

    with pytest.raises(ValueError, match="nonnegative"):
        with command_log(tmp_path / "bad.log", max_bytes=-1):
            pass

    target = tmp_path / "cannot-open.log"
    real_open = Path.open

    def fail_open(self, *args, **kwargs):
        if self == target:
            raise OSError("disk full")
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", fail_open)
    with pytest.raises(ToolError, match="cannot open log"):
        with command_log(target, max_bytes=0):
            pass


def test_command_log_close_wraps_sink_oserror_and_preserves_prior_error(tmp_path):
    from crapkit.logs import _CommandLog

    class FailingCloseSink:
        def write(self, chunk):
            return len(chunk)

        def flush(self):
            pass

        def close(self):
            raise OSError("close failed")

    # 1. sink.close() OSError becomes ToolError when no prior error exists
    log1 = _CommandLog(tmp_path / "close1.log", 128, False)
    log1.sink.close()
    log1.sink = FailingCloseSink()
    with pytest.raises(ToolError, match="cannot close log"):
        log1.close()

    # 2. Existing self.error wins over sink.close() OSError
    log2 = _CommandLog(tmp_path / "close2.log", 128, False)
    log2.sink.close()
    log2.sink = FailingCloseSink()
    prior = ToolError("earlier write failure")
    log2.error = prior
    with pytest.raises(ToolError, match="earlier write failure"):
        log2.close()
