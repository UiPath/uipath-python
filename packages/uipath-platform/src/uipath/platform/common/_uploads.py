"""Streamed, re-iterable file bodies for storage uploads."""

from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import anyio

DEFAULT_CHUNK_SIZE = 64 * 1024


class FileChunks:
    """Iterate a file in chunks, starting over on each iteration."""

    def __init__(self, path: Path, chunk_size: int = DEFAULT_CHUNK_SIZE) -> None:
        self._path = path
        self._chunk_size = chunk_size

    def __iter__(self) -> Iterator[bytes]:
        with self._path.open("rb") as file:
            while chunk := file.read(self._chunk_size):
                yield chunk


class AsyncFileChunks:
    """Iterate a file in chunks from async code, starting over on each iteration."""

    def __init__(self, path: Path, chunk_size: int = DEFAULT_CHUNK_SIZE) -> None:
        self._path = path
        self._chunk_size = chunk_size

    async def __aiter__(self) -> AsyncIterator[bytes]:
        async with await anyio.Path(self._path).open("rb") as file:
            while chunk := await file.read(self._chunk_size):
                yield chunk


def _file_size(path: Path) -> int:
    return path.stat().st_size


def file_upload_content(path: str | Path) -> tuple[dict[str, str], FileChunks]:
    """Return Content-Length headers and a streamed body for a file upload."""
    resolved = Path(path)
    return {"Content-Length": str(_file_size(resolved))}, FileChunks(resolved)


async def async_file_upload_content(
    path: str | Path,
) -> tuple[dict[str, str], AsyncFileChunks]:
    """Return Content-Length headers and an async streamed body for a file upload."""
    resolved = Path(path)
    size = await anyio.to_thread.run_sync(_file_size, resolved)
    return {"Content-Length": str(size)}, AsyncFileChunks(resolved)
