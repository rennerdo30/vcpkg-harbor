"""Bridges between async byte streams and the synchronous storage SDKs.

The object store SDKs are synchronous and run in worker threads, while uploads
arrive as async iterators on the event loop. Reading the request body on demand
keeps memory use bounded by the SDK's part size instead of the package size.
"""

import asyncio
from collections.abc import AsyncIterator, Callable, Iterator
from typing import TypeVar

T = TypeVar("T")

# Size of the chunks handed to clients during a download.
DOWNLOAD_CHUNK_SIZE = 64 * 1024

# Size of the parts an upload is split into. Google Cloud Storage requires a
# multiple of 256 KiB, and S3 requires at least 5 MiB per part.
UPLOAD_PART_SIZE = 8 * 1024 * 1024


class UploadReader:
    """Blocking, forward-only file object over an async byte stream.

    ``read(n)`` returns exactly ``n`` bytes unless the stream ends, because the
    SDKs treat a short read as the end of the upload. It must be called from a
    worker thread, never from the event loop it reads from.
    """

    def __init__(self, data: AsyncIterator[bytes], loop: asyncio.AbstractEventLoop) -> None:
        """Initialize the reader.

        Args:
            data: Async iterator of upload chunks
            loop: Event loop the iterator belongs to
        """
        self._data = data
        self._loop = loop
        self._buffer = bytearray()
        self._exhausted = False
        self._position = 0

    def readable(self) -> bool:
        """Report that the stream can be read."""
        return True

    def seekable(self) -> bool:
        """Report that the stream cannot be rewound."""
        return False

    def tell(self) -> int:
        """Return the number of bytes read so far."""
        return self._position

    def read(self, size: int | None = -1) -> bytes:
        """Read ``size`` bytes, or everything that is left if it is negative."""
        wanted = None if size is None or size < 0 else size
        if not self._exhausted and (wanted is None or len(self._buffer) < wanted):
            asyncio.run_coroutine_threadsafe(self._fill(wanted), self._loop).result()

        count = len(self._buffer) if wanted is None else min(wanted, len(self._buffer))
        with memoryview(self._buffer) as view:
            chunk = bytes(view[:count])
        del self._buffer[:count]
        self._position += count
        return chunk

    async def _fill(self, wanted: int | None) -> None:
        """Buffer upload chunks until ``wanted`` bytes are available."""
        while wanted is None or len(self._buffer) < wanted:
            try:
                self._buffer += await anext(self._data)
            except StopAsyncIteration:
                self._exhausted = True
                return


async def run_upload(
    data: AsyncIterator[bytes], upload: Callable[[UploadReader], T]
) -> tuple[T, int]:
    """Run a synchronous SDK upload that reads from an async stream.

    Args:
        data: Async iterator of upload chunks
        upload: Blocking function that consumes the reader

    Returns:
        The function's result and the number of bytes uploaded
    """
    loop = asyncio.get_running_loop()
    reader = UploadReader(data, loop)
    result = await loop.run_in_executor(None, upload, reader)
    return result, reader.tell()


async def iterate_in_thread(chunks: Iterator[bytes]) -> AsyncIterator[bytes]:
    """Iterate a blocking iterator without blocking the event loop."""
    loop = asyncio.get_running_loop()
    while (chunk := await loop.run_in_executor(None, next, chunks, None)) is not None:
        yield chunk
