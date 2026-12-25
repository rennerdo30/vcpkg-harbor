"""Tests for the bridges between async streams and synchronous storage SDKs."""

import threading

import pytest

from vcpkg_harbor.storage.streams import UploadReader, iterate_in_thread, run_upload


async def chunks(*parts: bytes):
    """Yield the given parts as an upload body."""
    for part in parts:
        yield part


async def test_reads_fill_the_requested_size_across_chunks():
    """A short read would make an SDK end the upload early."""

    def upload(reader: UploadReader) -> list[bytes]:
        return [reader.read(4), reader.read(4), reader.read(4), reader.read(4)]

    parts, size = await run_upload(chunks(b"abc", b"d", b"efghij"), upload)

    assert parts == [b"abcd", b"efgh", b"ij", b""]
    assert size == 10


@pytest.mark.parametrize("everything", [-1, None])
async def test_read_without_a_size_returns_the_rest(everything):
    """``read()`` drains the stream, as it does for files."""

    def upload(reader: UploadReader) -> bytes:
        assert reader.read(2) == b"ab"
        assert reader.tell() == 2
        return reader.read(everything)

    assert await run_upload(chunks(b"abc", b"def"), upload) == (b"cdef", 6)


async def test_empty_upload():
    """An empty body is an empty object, not an error."""
    assert await run_upload(chunks(), lambda reader: reader.read(8)) == (b"", 0)


async def test_upload_failure_reaches_the_sdk():
    """A client that disconnects must abort the upload, not truncate it."""

    async def broken():
        yield b"abc"
        raise ConnectionError("client went away")

    with pytest.raises(ConnectionError, match="client went away"):
        await run_upload(broken(), lambda reader: reader.read())


async def test_only_the_requested_bytes_are_buffered():
    """Memory use follows the part size, not the package size."""
    produced = 0

    async def body():
        nonlocal produced
        for _ in range(100):
            produced += 1
            yield b"x" * 10

    def upload(reader: UploadReader) -> int:
        reader.read(25)
        return produced

    assert (await run_upload(body(), upload))[0] == 3


async def test_iterate_in_thread_leaves_the_event_loop():
    """Every blocking step runs in a worker thread."""
    threads = set()

    def blocking():
        for part in (b"a", b"b"):
            threads.add(threading.current_thread())
            yield part

    assert [part async for part in iterate_in_thread(blocking())] == [b"a", b"b"]
    assert threading.current_thread() not in threads
