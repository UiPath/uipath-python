"""Print each worker's output with a label saying where it came from."""

import asyncio
import codecs
import contextlib
import logging
import os
import queue
import shutil
import socket
import sys
import tempfile
import threading
from collections.abc import Callable
from typing import Any, NamedTuple

from ._peer_credentials import peer_pid
from ._pool import Worker
from ._process_tree import WORKER_OUTPUT_ENCODING

logger = logging.getLogger(__name__)

_CLOSE_WAIT_SECONDS = 5.0
_MAX_QUEUED_LINES = 10_000
_MAX_QUEUED_CHARS = 16 * 1024 * 1024
_READ_BYTES = 65536
_MAX_LINE_CHARS = 65536
_MAX_ID_BYTES = 256
_SOCKET_NAME = "o"
_MAX_SOCKET_PATH_BYTES = 100


def _print_flushed(line: str) -> None:
    print(line, flush=True)


_BindOutput = Callable[[asyncio.StreamReader, asyncio.StreamWriter], None]


class _ExpectedOutput(NamedTuple):
    worker: Worker
    forked: asyncio.Future[Any] | None
    connected: asyncio.Future[None]
    bind: _BindOutput | None


class OutputHub:
    """Reads every worker's output to its end and emits it line by line.

    The event loop never writes: labelled lines go into a bounded queue that one daemon
    thread empties by calling `emit`. A line that finds the queue full, or that would
    take the queued characters over their budget, is dropped and counted, and the next
    line that finds room is preceded by a line saying how many were dropped.
    """

    def __init__(self, emit: Callable[[str], None] | None = None) -> None:
        """Create a hub.

        Args:
            emit: Receives each labelled line, on the hub's writer thread; defaults to
                a flushed print.
        """
        self._emit = emit or _print_flushed
        # Only the event loop enqueues lines. Reserve one slot for shutdown
        # so a stalled writer can always drain the queue and exit later.
        self._queue: queue.Queue[str | None] = queue.Queue(_MAX_QUEUED_LINES + 1)
        self._writer: threading.Thread | None = None
        self._dropped = 0
        self._queued_chars = 0
        self._chars_lock = threading.Lock()
        self._closed = False
        self._tasks: set[asyncio.Task[Any]] = set()
        self._expected: dict[str, _ExpectedOutput] = {}
        self._server: asyncio.AbstractServer | None = None
        self._directory: str | None = None
        self._path: str | None = None

    def watch(self, worker: Worker, output: asyncio.StreamReader) -> None:
        """Emit `[<label>] <line>` for each line of `output` until it ends.

        Args:
            worker: The worker whose label prefixes each line when it is emitted.
            output: The worker's output.
        """
        task = asyncio.create_task(self._pump(lambda: worker.label, output))
        self._track(task)

    def expect(
        self,
        worker: Worker,
        *,
        forked: asyncio.Future[Any] | None = None,
        bind: _BindOutput | None = None,
    ) -> asyncio.Future[None]:
        """Accept one output connection from the worker's process.

        Args:
            worker: The worker whose `worker_id` the connection names first.
            forked: The template reply that binds the PID, if still pending.
            bind: Give the verified streams to the worker for retirement.

        Returns:
            A future that completes when the worker claims its output connection.
        """
        connected: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._expected[worker.worker_id] = _ExpectedOutput(
            worker, forked, connected, bind
        )
        return connected

    def forget(self, worker: Worker) -> None:
        """Drop the expectation `expect` registered for this worker, if any.

        Args:
            worker: The worker that will not connect its output.
        """
        expected = self._expected.get(worker.worker_id)
        if expected is not None and expected.worker is worker:
            del self._expected[worker.worker_id]
            expected.connected.cancel()

    async def _claim(self, worker_id: str, pid: int) -> _ExpectedOutput | None:
        expected = self._expected.get(worker_id)
        if expected is None:
            return None
        # A child can connect before the template reports its PID. Cancelling
        # this reader must leave the factory's fork request alone.
        if expected.forked is not None:
            if not expected.forked.done():
                await asyncio.wait({expected.forked})
            if expected.forked.cancelled():
                return None
        # Another reader may have claimed the worker, or creation may have failed.
        if (
            self._expected.get(worker_id) is not expected
            or expected.worker.tree.pid != pid
        ):
            return None
        del self._expected[worker_id]
        return expected

    async def listen(self) -> str:
        """Accept connections whose first line is a worker id and the rest its output.

        Returns:
            The path of the Unix socket; the same one when called again.
        """
        if self._path is not None:
            return self._path
        if sys.platform == "win32":  # pragma: no cover
            raise RuntimeError("The output socket needs Unix domain sockets")
        directory = tempfile.mkdtemp(prefix="uipath-out-")
        path = os.path.join(directory, _SOCKET_NAME)
        if len(path.encode()) >= _MAX_SOCKET_PATH_BYTES:
            shutil.rmtree(directory, ignore_errors=True)
            directory = tempfile.mkdtemp(prefix="uipath-out-", dir="/tmp")
            path = os.path.join(directory, _SOCKET_NAME)
        try:
            self._server = await asyncio.start_unix_server(self._connected, path)
        except BaseException:
            shutil.rmtree(directory, ignore_errors=True)
            raise
        self._directory = directory
        self._path = path
        return path

    async def aclose(self) -> None:
        """Let the watched outputs reach their end for a while, then stop reading.

        The lines already queued get up to the same time to be written; this returns
        even when the writer is stuck.
        """
        if self._server is not None:
            self._server.close()
            self._server = None
        tasks = list(self._tasks)
        if tasks:
            _, pending = await asyncio.wait(tasks, timeout=_CLOSE_WAIT_SECONDS)
            for task in pending:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        for expected in self._expected.values():
            expected.connected.cancel()
        self._expected.clear()
        await self._stop_writer()
        if self._directory is not None:
            shutil.rmtree(self._directory, ignore_errors=True)
            self._directory = None
            self._path = None

    async def _stop_writer(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._report_dropped()
        writer = self._writer
        if writer is None:
            return
        await asyncio.to_thread(self._finish_writer, writer)

    def _finish_writer(self, writer: threading.Thread) -> None:
        self._queue.put_nowait(None)
        writer.join(_CLOSE_WAIT_SECONDS)

    def _write_lines(self) -> None:
        while True:
            line = self._queue.get()
            if line is None:
                return
            with self._chars_lock:
                self._queued_chars -= len(line)
            try:
                self._emit(line)
            except Exception:
                logger.debug("Could not emit a line of worker output", exc_info=True)

    def _report_dropped(self, reserve: int | None = None) -> None:
        if not self._dropped:
            return
        notice = f"[supervisor] dropped {self._dropped} lines of worker output"
        if not self._enqueue(notice, reserve):
            return
        self._dropped = 0
        self._start_writer()

    def _start_writer(self) -> None:
        if self._writer is None:
            self._writer = threading.Thread(
                target=self._write_lines, name="uipath-worker-output", daemon=True
            )
            self._writer.start()

    def _track(self, task: "asyncio.Task[Any]") -> None:
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _connected(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._track(task)
        try:
            first = await self._read_first_line(reader)
            if first is None:
                return
            pid = peer_pid(writer)
            if pid is None:
                return
            worker_id, rest = first
            claimed = await self._claim(worker_id, pid)
            if claimed is not None:
                if claimed.bind is not None:
                    claimed.bind(reader, writer)
                claimed.connected.set_result(None)
                await self._pump(lambda: claimed.worker.label, reader, rest)
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    async def _read_first_line(
        self, reader: asyncio.StreamReader
    ) -> tuple[str, bytes] | None:
        buffer = b""
        while b"\n" not in buffer:
            if len(buffer) > _MAX_ID_BYTES:
                return None
            try:
                data = await reader.read(_READ_BYTES)
            except Exception:
                return None
            if not data:
                return None
            buffer += data
        line, rest = buffer.split(b"\n", 1)
        if len(line) > _MAX_ID_BYTES:
            return None
        return line.decode("utf-8", errors="replace"), rest

    @staticmethod
    def _label_of(label: Callable[[], str]) -> str | None:
        try:
            return label()
        except Exception:
            logger.debug("Could not label a line of worker output", exc_info=True)
            return None

    def _line(self, label: str | None, text: str) -> None:
        if self._closed or label is None:
            return
        labelled = f"[{label}] {text}"
        self._report_dropped(len(labelled))
        self._start_writer()
        if not self._enqueue(labelled, 0):
            self._dropped += 1

    def _enqueue(self, text: str, reserve: int | None) -> bool:
        """Queue `text`; with a `reserve`, also require room for that many more characters."""
        with self._chars_lock:
            if (
                reserve is not None
                and self._queued_chars + len(text) + reserve > _MAX_QUEUED_CHARS
            ):
                return False
            if self._queue.qsize() >= _MAX_QUEUED_LINES:
                return False
            self._queue.put_nowait(text)
            self._queued_chars += len(text)
            return True

    async def _pump(
        self, label: Callable[[], str], output: asyncio.StreamReader, head: bytes = b""
    ) -> None:
        decoder = codecs.getincrementaldecoder(WORKER_OUTPUT_ENCODING)(errors="replace")
        pending = ""
        pending_label: str | None = None
        while True:
            if head:
                data, head = head, b""
            else:
                try:
                    data = await output.read(_READ_BYTES)
                except Exception:
                    logger.debug("Could not read worker output", exc_info=True)
                    break
            text = decoder.decode(data, final=not data)
            if text:
                current = self._label_of(label)
                if pending and current != pending_label:
                    self._line(pending_label, pending.removesuffix("\r"))
                    pending = ""
                if not pending:
                    pending_label = current
                pending += text
                lines = pending.split("\n")
                pending = lines.pop()
                for line in lines:
                    self._line(current, line.removesuffix("\r"))
                while len(pending) > _MAX_LINE_CHARS:
                    self._line(current, pending[:_MAX_LINE_CHARS])
                    pending = pending[_MAX_LINE_CHARS:]
            if not data:
                break
        if pending:
            self._line(pending_label, pending.removesuffix("\r"))


def connect_output(socket_path: str, worker_id: str) -> None:
    """Send this process's standard output and error to the hub's socket.

    Args:
        socket_path: The path `OutputHub.listen` returned.
        worker_id: The id the hub expects the output under.
    """
    if sys.platform == "win32":  # pragma: no cover
        raise RuntimeError("The output socket needs Unix domain sockets")
    sys.stdout.flush()
    sys.stderr.flush()
    connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        connection.connect(socket_path)
        connection.sendall(f"{worker_id}\n".encode())
        os.dup2(connection.fileno(), 1)
        os.dup2(connection.fileno(), 2)
    finally:
        connection.close()
