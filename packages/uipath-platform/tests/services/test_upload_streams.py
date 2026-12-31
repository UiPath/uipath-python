"""Tests for streamed storage upload bodies."""

from pathlib import Path

import pytest

from uipath.platform.common._uploads import (
    AsyncFileChunks,
    FileChunks,
    async_file_upload_content,
    file_upload_content,
)


def test_file_chunks_reads_in_small_chunks_and_starts_over(tmp_path: Path) -> None:
    content = bytes(range(256)) * 1000
    path = tmp_path / "payload.bin"
    path.write_bytes(content)

    headers, chunks = file_upload_content(path)
    assert headers == {"Content-Length": str(len(content))}
    assert isinstance(chunks, FileChunks)

    first = list(chunks)
    assert len(first) > 1
    assert all(len(chunk) <= 64 * 1024 for chunk in first)
    assert b"".join(first) == content
    assert b"".join(chunks) == content


@pytest.mark.asyncio
async def test_async_file_chunks_reads_in_small_chunks_and_starts_over(
    tmp_path: Path,
) -> None:
    content = bytes(range(256)) * 1000
    path = tmp_path / "payload.bin"
    path.write_bytes(content)

    headers, chunks = await async_file_upload_content(path)
    assert headers == {"Content-Length": str(len(content))}
    assert isinstance(chunks, AsyncFileChunks)

    first = [chunk async for chunk in chunks]
    assert len(first) > 1
    assert all(len(chunk) <= 64 * 1024 for chunk in first)
    assert b"".join(first) == content
    assert b"".join([chunk async for chunk in chunks]) == content
