"""Bound command logs while retaining the newest output and progress count."""
from contextlib import ExitStack, contextmanager
import os
from pathlib import Path
import threading


DEFAULT_LOG_MAX_BYTES = 16 * 1024 * 1024


def _trim_existing(path: Path, limit: int) -> None:
    """Keep the file's newest `limit` bytes; a zero limit keeps it whole."""
    if not limit or not path.exists() or path.stat().st_size <= limit:
        return
    with path.open("r+b") as stream:
        stream.seek(-limit, os.SEEK_END)
        tail = stream.read()
        stream.seek(0)
        stream.write(tail)
        stream.truncate()


def _block(path: Path) -> Path:
    """Where a full log rotates its older output."""
    return path.with_name(path.name + ".1")


def previous_log(path: Path) -> Path:
    """Where `command_log(..., keep_previous=True)` keeps the last run's log:
    lane-py.log is kept as lane-py.previous.log."""
    return path.with_name(f"{path.stem}.previous{path.suffix}")


def _keep_previous(path: Path) -> None:
    """Move the last run's log and its rotated block aside, replacing the run
    before it, so one previous generation exists. A last run that never
    rotated takes the older block away too: left there, it would read as the
    start of the newer previous log. Each file moves at the size its run's cap
    allowed."""
    previous = previous_log(path)
    os.replace(path, previous)
    if _block(path).exists():
        os.replace(_block(path), _block(previous))
    else:
        _block(previous).unlink(missing_ok=True)


def _prepare(path: Path, limit: int, append: bool, keep_previous: bool) -> None:
    """What an open does with the files it finds: an append trims them to the
    cap, a fresh open that keeps the previous run moves a last run's log
    aside, and any other fresh open drops the rotated block, which would
    otherwise read as the start of the new log."""
    if append:
        _trim_existing(path, limit)
        _trim_existing(_block(path), limit)
    elif keep_previous and path.exists():
        _keep_previous(path)
    else:
        _block(path).unlink(missing_ok=True)


class _CommandLog:
    def __init__(self, path: Path, limit: int, append: bool):
        self.path, self.limit = path, limit
        self.backup = _block(path)
        self.progress_bytes = 0
        self.parent_bytes = 0
        self.changed = threading.Condition()
        self.error = None
        with ExitStack() as startup:
            self.sink = startup.enter_context(path.open("ab" if append else "wb", buffering=0))
            self.position = self.sink.tell()
            read_fd, write_fd = os.pipe()
            self.reader = startup.enter_context(os.fdopen(read_fd, "rb", buffering=0))
            self.writer = startup.enter_context(os.fdopen(write_fd, "wb", buffering=0))
            self.thread = threading.Thread(target=self._drain, name="crapkit-log")
            self.thread.start()
            startup.pop_all()

    def fileno(self) -> int:
        return self.writer.fileno()

    def write(self, text: str) -> int:
        data = memoryview(text.replace("\n", os.linesep).encode("utf-8", errors="replace"))
        self.parent_bytes += len(data)
        while data:
            data = data[self.writer.write(data):]
        return len(text)

    def flush(self) -> None:
        self.writer.flush()
        with self.changed:
            self.changed.wait_for(lambda: self.progress_bytes >= self.parent_bytes or self.error is not None)
        if self.error is not None:
            raise self.error

    def _rotate(self) -> None:
        self.sink.close()
        os.replace(self.path, self.backup)
        self.sink = self.path.open("wb", buffering=0)
        self.position = 0

    def _store(self, block: bytes) -> None:
        data = memoryview(block)
        while data:
            if self.position == self.limit:
                self._rotate()
            amount = self.sink.write(data[:self.limit - self.position])
            self.position += amount
            data = data[amount:]

    def _accept(self, block: bytes) -> None:
        self._store_unless_failed(block)
        with self.changed:
            self.progress_bytes += len(block)
            self.changed.notify_all()

    def _store_unless_failed(self, block: bytes) -> None:
        if self.error is not None:
            return
        try:
            self._store(block)
        except OSError as error:
            self.error = error

    def _drain(self) -> None:
        try:
            with self.reader:
                while block := self.reader.read(64 * 1024):
                    self._accept(block)
        except OSError as error:
            with self.changed:
                self.error = error
                self.changed.notify_all()

    def close(self) -> None:
        self.writer.close()
        self.thread.join()
        self.sink.close()
        if self.error is not None:
            raise self.error


@contextmanager
def command_log(path: Path, *, max_bytes: int = DEFAULT_LOG_MAX_BYTES, append: bool = False,
                keep_previous: bool = False):
    """Yield command stdout; each active/backup file stays within max_bytes.

    Callers must finish owned descendants before leaving this context. The
    reader blocks on input while commands are silent and closes after pipe EOF.
    Small logs retain their exact bytes. Zero uses a direct unlimited file.
    A fresh open with keep_previous first moves the last run's files to
    previous_log(path); an append open moves nothing.
    """
    if max_bytes < 0:
        raise ValueError("log max_bytes must be nonnegative")
    _prepare(path, max_bytes, append, keep_previous)
    if max_bytes == 0:
        with path.open("a" if append else "w", encoding="utf-8", errors="replace") as stream:
            yield stream
        return
    stream = _CommandLog(path, max_bytes, append)
    try:
        yield stream
    finally:
        stream.close()
