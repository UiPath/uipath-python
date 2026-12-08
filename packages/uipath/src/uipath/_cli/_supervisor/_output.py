"""Print each worker's output with a label saying where it came from."""

import asyncio
import codecs
import contextlib
import logging
import os
import shutil
import socket
import sys
import tempfile
from collections.abc import Callable
from typing import Any

from ._pool import Worker

logger = logging.getLogger(__name__)

_CLOSE_WAIT_SECONDS = 5.0
_READ_BYTES = 65536
_MAX_LINE_CHARS = 65536
_MAX_ID_BYTES = 256
_SOCKET_NAME = "o"
_MAX_SOCKET_PATH_BYTES = 100


def _print_flushed(line: str) -> None:
    print(line, flush=True)


class OutputHub:
    """Reads every worker's output to its end and emits it line by line."""

    def __init__(self, emit: Callable[[str], None] | None = None) -> None:
        """Create a hub.

        Args:
            emit: Receives each labelled line; defaults to a flushed print.
        """
        self._emit = emit or _print_flushed
        self._tasks: set[asyncio.Task[Any]] = set()
        self._expected: dict[str, Worker] = {}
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

    def expect(self, worker: Worker) -> None:
        """Label the output that arrives over the socket under this worker's id.

        The expectation lasts until that connection ends.

        Args:
            worker: The worker whose `worker_id` the connection names first.
        """
        self._expected[worker.worker_id] = worker

    def forget(self, worker: Worker) -> None:
        """Drop the expectation `expect` registered for this worker, if any.

        Args:
            worker: The worker that will not connect its output.
        """
        if self._expected.get(worker.worker_id) is worker:
            del self._expected[worker.worker_id]

    async def listen(self) -> str:
        """Accept connections whose first line is a worker id and the rest its output.

        Returns:
            The path of the Unix socket; the same one when called again.
        """
        if self._path is not None:
            return self._path
        if sys.platform == "win32":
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
        """Let the watched outputs reach their end for a while, then stop reading."""
        if self._server is not None:
            self._server.close()
            self._server = None
        tasks = list(self._tasks)
        if tasks:
            _, pending = await asyncio.wait(tasks, timeout=_CLOSE_WAIT_SECONDS)
            for task in pending:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        if self._directory is not None:
            shutil.rmtree(self._directory, ignore_errors=True)
            self._directory = None
            self._path = None

    def _track(self, task: "asyncio.Task[Any]") -> None:
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _connected(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._track(task)
        worker_id: str | None = None
        try:
            first = await self._read_first_line(reader)
            if first is None:
                return
            worker_id, rest = first

            def label() -> str:
                worker = self._expected.get(worker_id) if worker_id else None
                return worker.label if worker else f"worker {worker_id}"

            await self._pump(label, reader, rest)
        finally:
            if worker_id is not None:
                self._expected.pop(worker_id, None)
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

    def _line(self, label: Callable[[], str], text: str) -> None:
        try:
            self._emit(f"[{label()}] {text}")
        except Exception:
            logger.debug("Could not emit a line of worker output", exc_info=True)

    async def _pump(
        self, label: Callable[[], str], output: asyncio.StreamReader, head: bytes = b""
    ) -> None:
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        pending = ""
        continued = False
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
                pending += text
                lines = pending.split("\n")
                pending = lines.pop()
                for line in lines:
                    if continued and not line:
                        continued = False
                        continue
                    continued = False
                    self._line(label, line.removesuffix("\r"))
                while len(pending) > _MAX_LINE_CHARS:
                    self._line(label, pending[:_MAX_LINE_CHARS])
                    pending = pending[_MAX_LINE_CHARS:]
                    continued = True
            if not data:
                break
        if pending:
            self._line(label, pending.removesuffix("\r"))


def connect_output(socket_path: str, worker_id: str) -> None:
    """Send this process's standard output and error to the hub's socket.

    Args:
        socket_path: The path `OutputHub.listen` returned.
        worker_id: The id the hub expects the output under.
    """
    if sys.platform == "win32":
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
