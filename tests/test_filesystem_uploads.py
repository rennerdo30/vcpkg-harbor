"""Tests that the filesystem backend never exposes an incomplete package."""

import asyncio
import os
import time

import pytest

from vcpkg_harbor.core.config import Settings
from vcpkg_harbor.core.exceptions import PackageNotFoundError, StorageError
from vcpkg_harbor.services.cache_service import CacheService
from vcpkg_harbor.storage.backends.filesystem import STALE_UPLOAD_SECONDS, FilesystemBackend
from vcpkg_harbor.storage.layout import UPLOADS_PREFIX

IDENTITY = ("zlib", "1.3.1", "abc123", "x64-linux")


@pytest.fixture
async def backend(tmp_path) -> FilesystemBackend:
    """An initialized backend on an empty directory."""
    backend = FilesystemBackend(str(tmp_path))
    await backend.initialize()
    return backend


def files(backend: FilesystemBackend) -> list[str]:
    """Storage keys of all files on disk, including temporary ones."""
    return [
        path.relative_to(backend.base_path).as_posix()
        for path in backend.base_path.rglob("*")
        if path.is_file()
    ]


async def test_package_is_invisible_until_the_upload_is_complete(backend):
    """Neither lookups nor listings see the part received so far."""
    service = CacheService(backend, Settings())

    async def body():
        yield b"first half, "
        assert len(files(backend)) == 1
        assert not await backend.exists(*IDENTITY)
        assert await backend.list_packages() == []
        with pytest.raises(PackageNotFoundError):
            await service.open_package(*IDENTITY)
        yield b"second half"

    await service.put_package(*IDENTITY, body())

    info, chunks = await service.open_package(*IDENTITY)
    content = b"".join([chunk async for chunk in chunks])
    assert content == b"first half, second half"
    assert info.size == len(content)
    assert not [key for key in files(backend) if key.startswith(UPLOADS_PREFIX)]


async def test_failed_upload_leaves_nothing_behind(backend):
    """The package can be uploaded again after a client disconnected."""

    async def broken():
        yield b"partial"
        raise ConnectionError("client went away")

    async def complete():
        yield b"complete"

    with pytest.raises(StorageError, match="client went away"):
        await backend.put(*IDENTITY, broken())
    assert files(backend) == []

    assert (await backend.put(*IDENTITY, complete())).size == len(b"complete")


async def test_cancelled_upload_leaves_nothing_behind(backend):
    """A server that shuts down during an upload cleans up as well."""
    started = asyncio.Event()

    async def endless():
        yield b"partial"
        started.set()
        await asyncio.Event().wait()

    upload = asyncio.create_task(backend.put(*IDENTITY, endless()))
    await started.wait()
    upload.cancel()
    with pytest.raises(asyncio.CancelledError):
        await upload

    assert files(backend) == []


async def test_startup_removes_only_abandoned_uploads(backend):
    """Another worker may be receiving a recent upload."""
    uploads = backend.base_path / UPLOADS_PREFIX
    uploads.mkdir(parents=True)
    for name, age in (("abandoned", STALE_UPLOAD_SECONDS + 60), ("running", 60)):
        (uploads / name).write_bytes(b"partial")
        modified = time.time() - age
        os.utime(uploads / name, (modified, modified))

    await backend.initialize()

    assert files(backend) == [f"{UPLOADS_PREFIX}/running"]
