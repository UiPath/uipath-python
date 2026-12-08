"""Print each worker's output with a label saying where it came from."""

import asyncio
import codecs
import logging
from collections.abc import Callable

from ._pool import Worker

logger = logging.getLogger(__name__)

_CLOSE_WAIT_SECONDS = 5.0
_READ_BYTES = 65536
_MAX_LINE_CHARS = 65536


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
        self._tasks: set[asyncio.Task[None]] = set()

    def watch(self, worker: Worker, output: asyncio.StreamReader) -> None:
        """Emit `[<label>] <line>` for each line of `output` until it ends.

        Args:
            worker: The worker whose label prefixes each line when it is emitted.
            output: The worker's output.
        """
        task = asyncio.ensure_future(self._pump(worker, output))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def aclose(self) -> None:
        """Let the watched outputs reach their end for a while, then stop reading."""
        tasks = list(self._tasks)
        if not tasks:
            return
        _, pending = await asyncio.wait(tasks, timeout=_CLOSE_WAIT_SECONDS)
        for task in pending:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def _line(self, worker: Worker, text: str) -> None:
        try:
            self._emit(f"[{worker.label}] {text}")
        except Exception:
            logger.debug("Could not emit a line of worker output", exc_info=True)

    async def _pump(self, worker: Worker, output: asyncio.StreamReader) -> None:
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        pending = ""
        continued = False
        while True:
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
                    self._line(worker, line.removesuffix("\r"))
                while len(pending) > _MAX_LINE_CHARS:
                    self._line(worker, pending[:_MAX_LINE_CHARS])
                    pending = pending[_MAX_LINE_CHARS:]
                    continued = True
            if not data:
                break
        if pending:
            self._line(worker, pending.removesuffix("\r"))
