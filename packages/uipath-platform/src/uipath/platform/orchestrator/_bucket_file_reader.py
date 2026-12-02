"""A read-only, seekable file over a bucket file, streamed from storage as it's read."""

import io
from typing import TYPE_CHECKING, Callable, Iterator, Optional

import httpx

if TYPE_CHECKING:
    from _typeshed import WriteableBuffer

CHUNK_SIZE = 64 * 1024


class BucketFileReader(io.RawIOBase):
    """Raw binary file over a bucket file, downloaded as it is read.

    Only the chunk being read is in memory. Seeking only moves the position: the
    next read continues the open download when it is already there, and starts a
    new download from that position otherwise. The size comes from the
    download's headers, so asking for it starts the download that the first
    read then continues. When the storage reports no size, it is known once a
    download reaches the end of the file.
    """

    def __init__(
        self, name: str, open_download: Callable[[int], httpx.Response]
    ) -> None:
        """Create a reader.

        Args:
            name: The file name, without the bucket path.
            open_download: Starts a streamed GET of the file from a byte offset.
        """
        super().__init__()
        self._response: Optional[httpx.Response] = None
        self._chunks: Iterator[bytes] = iter(())
        self._pending = b""
        self._download_position = 0  # offset of the next byte in _pending/_chunks
        self._position = 0
        self._size: Optional[int] = None
        self._size_checked = False
        self._open_download = open_download
        self.name = name

    def readable(self) -> bool:
        """Return True: the file can be read."""
        return True

    def seekable(self) -> bool:
        """Return True: the file supports seek and tell."""
        return True

    def tell(self) -> int:
        """Return the current position."""
        self._checkClosed()
        return self._position

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        """Move to a new position; nothing is downloaded until the next read."""
        self._checkClosed()
        if whence == io.SEEK_SET:
            position = offset
        elif whence == io.SEEK_CUR:
            position = self._position + offset
        elif whence == io.SEEK_END:
            position = self._file_size() + offset
        else:
            raise ValueError(f"invalid whence ({whence}, should be 0, 1 or 2)")
        if position < 0:
            raise ValueError(f"negative seek position {position}")
        self._position = position
        return position

    def readinto(self, buffer: "WriteableBuffer", /) -> int:
        """Read the next bytes of the file into `buffer`."""
        self._checkClosed()
        if self._size is not None and self._position >= self._size:
            self._release()
            return 0
        if self._response is None or self._download_position != self._position:
            self._start(self._position)
            if self._response is None:  # the position is past the end of the file
                return 0
        if not self._pending:
            self._pending = self._next_chunk()
            if not self._pending:
                if self._size is None:  # the download ran to the end of the file
                    self._size = self._download_position
                self._release()
                return 0
        view = memoryview(buffer).cast("B")
        count = min(len(view), len(self._pending))
        view[:count] = self._pending[:count]
        self._pending = self._pending[count:]
        self._position += count
        self._download_position += count
        return count

    def close(self) -> None:
        """Close the file and any download still open."""
        self._release()
        super().close()

    def _file_size(self) -> int:
        if not self._size_checked:
            self._start(self._position)
        if self._size is None:
            raise io.UnsupportedOperation("the storage did not report the file size")
        return self._size

    def _start(self, start: int) -> None:
        self._release()
        response = self._open_download(start)
        if response.status_code == 416:  # Range Not Satisfiable: start is past the end
            response.close()
            # Content-Range: bytes */<total>
            self._size = _total_size(response, partial=True)
            self._size_checked = True
            return
        partial = response.status_code == 206
        if not self._size_checked:
            self._size = _total_size(response, partial)
            self._size_checked = True
        self._response = response
        # Raw bytes: the size the storage reports is the size of the stored bytes.
        self._chunks = response.iter_raw(CHUNK_SIZE)
        self._download_position = start if partial else 0
        # The storage ignored the Range header and sent the whole file: skip ahead.
        while self._download_position < start:
            chunk = self._next_chunk()
            if not chunk:
                break
            skipped = min(len(chunk), start - self._download_position)
            self._download_position += skipped
            self._pending = chunk[skipped:]

    def _next_chunk(self) -> bytes:
        """Return the download's next chunk, or b"" at its end."""
        try:
            return next(self._chunks, b"")
        except BaseException:
            # Drop the failed download, so that the next read starts a new one.
            self._release()
            raise

    def _release(self) -> None:
        if self._response is not None:
            self._response.close()
        self._response = None
        self._chunks = iter(())
        self._pending = b""


def _total_size(response: httpx.Response, partial: bool) -> Optional[int]:
    if partial:  # Content-Range: bytes <first>-<last>/<total>
        total = response.headers.get("Content-Range", "").rpartition("/")[2]
    else:
        total = response.headers.get("Content-Length", "")
    return int(total) if total.isdigit() else None
