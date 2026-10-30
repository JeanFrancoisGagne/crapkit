"""A deploy image build survives one network error a second request clears.

Two kinds of red stopped image jobs before any cell ran: a TLS connection
dropped while `lock.py fetch` downloaded a wheel in the image's wheelhouse
stage ([SSL: UNEXPECTED_EOF_WHILE_READING]), and ghcr.io answering 429 Too
Many Requests to the pull of the uv image, with a retry-after near 1 ms.
`lock.fetch_one` retries a transient download error up to 3 attempts, and
`run.build` reruns a build once when its log's tail names a transient registry
or network error. A missing file, a refused request, a sha256 mismatch and a
build step that failed on its own still stop at the first attempt.
"""
import http.client
import io
import json
import ssl
import subprocess
import sys
import urllib.error
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.append(str(ROOT / "tools" / "deploy"))

import lock  # noqa: E402
import pins as pinsfile  # noqa: E402
import run  # noqa: E402

PINS = pinsfile.load()
PINNED = b"the pinned wheel bytes"


class _Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _Truncated:
    """A response whose body breaks off after some bytes, as a dropped connection does."""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, size=-1):
        raise http.client.IncompleteRead(b"the pinned", 12)


def _entry(tmp_path):
    source = tmp_path / "source.whl"
    source.write_bytes(PINNED)
    return {"name": "a-1-py3-none-any.whl", "url": "https://files.example/a", "sha256": lock.sha256(source)}


def _opener(*answers):
    """An opener that raises or serves each answer in turn and records every call."""
    calls = []

    def opener(url):
        calls.append(url)
        answer = answers[len(calls) - 1]
        if isinstance(answer, BaseException):
            raise answer
        return answer() if callable(answer) else _Response(answer)
    return opener, calls


def _http_error(code):
    return urllib.error.HTTPError("https://files.example/a", code, "status", {}, None)


@pytest.fixture
def waits(monkeypatch):
    seen = []
    monkeypatch.setattr(lock, "wait", seen.append, raising=False)
    return seen


# --- lock.fetch_one -------------------------------------------------------------

def test_a_dropped_tls_connection_is_fetched_again(tmp_path, waits):
    entry = _entry(tmp_path)
    dest = tmp_path / "wheelhouse"
    eof = urllib.error.URLError(ssl.SSLEOFError(8, "[SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred"))
    opener, calls = _opener(eof, PINNED)

    assert lock.fetch_one(entry, dest, opener) == dest / entry["name"]
    assert (dest / entry["name"]).read_bytes() == PINNED and len(calls) == 2 and len(waits) == 1
    assert sorted(path.name for path in dest.iterdir()) == [entry["name"]]


@pytest.mark.parametrize("error", [
    ConnectionResetError(104, "Connection reset by peer"),
    TimeoutError("The read operation timed out"),
    ssl.SSLEOFError(8, "[SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred in violation of protocol"),
    _http_error(429),
    _http_error(503),
], ids=["connection-reset", "timeout", "tls-eof-mid-body", "http-429", "http-503"])
def test_each_transient_network_error_is_retried(tmp_path, waits, error):
    entry = _entry(tmp_path)
    opener, calls = _opener(error, PINNED)

    assert lock.fetch_one(entry, tmp_path / "w", opener).read_bytes() == PINNED and len(calls) == 2


def test_a_body_that_broke_off_is_written_again_from_the_start(tmp_path, waits):
    entry = _entry(tmp_path)
    opener, calls = _opener(_Truncated, PINNED)

    assert lock.fetch_one(entry, tmp_path / "w", opener).read_bytes() == PINNED and len(calls) == 2


def test_a_fetch_stops_after_three_attempts_with_growing_waits(tmp_path, waits):
    entry = _entry(tmp_path)
    reset = ConnectionResetError(104, "Connection reset by peer")
    opener, calls = _opener(reset, reset, reset)

    with pytest.raises(ConnectionResetError):
        lock.fetch_one(entry, tmp_path / "w", opener)
    assert len(calls) == 3 and len(waits) == 2 and 0 < waits[0] < waits[1] <= 10


@pytest.mark.parametrize("code", [404, 403])
def test_a_missing_or_refused_file_fails_on_the_first_attempt(tmp_path, waits, code):
    entry = _entry(tmp_path)
    opener, calls = _opener(_http_error(code), PINNED)

    with pytest.raises(urllib.error.HTTPError):
        lock.fetch_one(entry, tmp_path / "w", opener)
    assert len(calls) == 1 and waits == []


def test_bytes_that_miss_the_pinned_sha256_are_refused_on_the_first_attempt(tmp_path, waits):
    entry = _entry(tmp_path)
    opener, calls = _opener(b"not the pinned bytes", PINNED)

    with pytest.raises(SystemExit, match="does not match its pinned sha256"):
        lock.fetch_one(entry, tmp_path / "w", opener)
    assert len(calls) == 1 and waits == [] and list((tmp_path / "w").iterdir()) == []


# --- run.build ------------------------------------------------------------------

# The tail of nightly-gui's build log in deploy run 37087824177.
RATE_LIMITED = """\
#13 [base  4/13] COPY --from=uv /uv /uvx /opt/toolchain/bin/
#13 ERROR: failed to copy: httpReadSeeker: failed open: unexpected status from GET request to \
https://ghcr.io/v2/astral-sh/uv/blobs/sha256:e54b47c33f1ed6d31b45678f8655e0131c483140eaa7158ec31fcd2d49337d6c: \
429 Too Many Requests
toomanyrequests: retry-after: 682.115µs, allowed: 44000/minute
------
 > [base  4/13] COPY --from=uv /uv /uvx /opt/toolchain/bin/:
------
ERROR: failed to build: failed to solve: failed to compute cache key: failed to copy: httpReadSeeker: failed \
open: unexpected status from GET request to \
https://ghcr.io/v2/astral-sh/uv/blobs/sha256:e54b47c33f1ed6d31b45678f8655e0131c483140eaa7158ec31fcd2d49337d6c: \
429 Too Many Requests
toomanyrequests: retry-after: 682.115µs, allowed: 44000/minute
"""

STEP_FAILED = """\
#29 [wheelhouse 2/2] RUN python3.12 /tmp/lock/lock.py fetch
#29 61.67 SystemExit: lock: a-1-py3-none-any.whl does not match its pinned sha256
ERROR: failed to solve: process "/bin/sh -c python3.12 /tmp/lock/lock.py fetch" did not complete \
successfully: exit code: 1
"""


def _builds(monkeypatch, *printed_then_code):
    """Stand docker buildx build in with one (log text, exit code) per call."""
    monkeypatch.setattr(run, "unchanged", lambda *a: False)
    monkeypatch.setattr(run, "choose_builder", lambda *a: "b")
    monkeypatch.setattr(run, "disk_usage", lambda: "")
    monkeypatch.setattr(run, "emulation_problem", lambda pins, image: None)
    monkeypatch.setattr(run, "unpack", lambda tag: None)
    monkeypatch.setattr(run, "image_size", lambda tag: 7)
    monkeypatch.setattr(run.lock, "fetch", lambda *a, **k: [])
    logs = []

    def build(argv, stdout=None, **kwargs):
        printed, code = printed_then_code[len(logs)]
        logs.append(Path(stdout.name))
        stdout.write(printed)
        return subprocess.CompletedProcess(argv, code)
    monkeypatch.setattr(run.subprocess, "run", build)
    return logs


def test_a_build_rate_limited_by_the_registry_builds_again(monkeypatch, tmp_path):
    logs = _builds(monkeypatch, (RATE_LIMITED, 1), ("#30 DONE\n", 0))

    record = run.build(PINS, "gui", "local", False, tmp_path)

    assert record["attempts"] == 2 and "429 Too Many Requests" in record["retried_for"]
    assert json.loads((tmp_path / "build.json").read_text(encoding="utf-8"))[-1]["attempts"] == 2
    assert len(logs) == 2 and logs[0] == tmp_path / "build-gui.log" and logs[1].parent == tmp_path
    assert logs[1] != logs[0] and "toomanyrequests" in logs[0].read_text(encoding="utf-8")
    assert logs[1].read_text(encoding="utf-8") == "#30 DONE\n"


def test_a_build_that_passes_first_time_records_one_attempt(monkeypatch, tmp_path):
    logs = _builds(monkeypatch, ("#30 DONE\n", 0))

    record = run.build(PINS, "core", "local", False, tmp_path)

    assert record["attempts"] == 1 and "retried_for" not in record and len(logs) == 1


def test_a_step_that_failed_on_its_own_stops_after_one_attempt(monkeypatch, tmp_path):
    logs = _builds(monkeypatch, (STEP_FAILED, 1), ("#30 DONE\n", 0))

    with pytest.raises(SystemExit) as stopped:
        run.build(PINS, "core", "local", False, tmp_path)

    assert str(stopped.value) == run.build_failure(PINS, "core", tmp_path / "build-core.log", 1)
    assert len(logs) == 1 and not (tmp_path / "build.json").exists()


def test_a_second_transient_failure_stops_with_the_second_log(monkeypatch, tmp_path):
    logs = _builds(monkeypatch, (RATE_LIMITED, 1), (RATE_LIMITED, 1), ("#30 DONE\n", 0))

    with pytest.raises(SystemExit) as stopped:
        run.build(PINS, "gui", "local", False, tmp_path)

    assert len(logs) == 2 and str(stopped.value) == run.build_failure(PINS, "gui", logs[1], 1)


@pytest.mark.parametrize("line", [
    "#29 61.67 urllib.error.URLError: <urlopen error [SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred>",
    "ERROR: failed to do request: Head https://mirror.gcr.io/v2/library/debian: read tcp: connection reset by peer",
    "ERROR: failed to do request: Head https://registry-1.docker.io/v2/: dial tcp: i/o timeout",
    "ERROR: unexpected status from HEAD request to https://ghcr.io/v2/x/manifests/1: 502 Bad Gateway",
    "ERROR: unexpected status from GET request to https://ghcr.io/v2/x/blobs/sha256:1: 503 Service Unavailable",
    "ERROR: unexpected status code 504 Gateway Timeout",
])
def test_each_transient_signature_reads_as_transient(tmp_path, line):
    log = tmp_path / "build.log"
    log.write_text("".join(f"#{n} step\n" for n in range(40)) + line + "\nERROR: failed to solve\n",
                   encoding="utf-8")

    assert run.transient_build_error(log) == line


def test_a_signature_above_the_tail_and_a_plain_failure_are_not_transient(tmp_path):
    log = tmp_path / "build.log"
    log.write_text("429 Too Many Requests\n" + "".join(f"#{n} step\n" for n in range(40)), encoding="utf-8")
    plain = tmp_path / "plain.log"
    plain.write_text(STEP_FAILED, encoding="utf-8")

    assert run.transient_build_error(log) is None and run.transient_build_error(plain) is None
