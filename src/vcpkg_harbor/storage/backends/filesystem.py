"""Filesystem storage backend implementation."""

import asyncio
import os
import time
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import aiofiles
import aiofiles.os
import structlog

from vcpkg_harbor.core.exceptions import (
    PackageAlreadyExistsError,
    PackageNotFoundError,
    StorageError,
)
from vcpkg_harbor.storage.base import PackageInfo
from vcpkg_harbor.storage.layout import (
    OBJECTS_PREFIX,
    RESERVED_PREFIX,
    UPLOADS_PREFIX,
    object_key,
    parse_object_key,
)

logger = structlog.get_logger(__name__)

# Size of the chunks used for streaming reads.
CHUNK_SIZE = 64 * 1024

# Age after which an unfinished upload must stem from a server that was killed.
# Generous, because another worker may still be receiving it.
STALE_UPLOAD_SECONDS = 24 * 60 * 60


def _etag(stat: os.stat_result) -> str:
    """Derive an ETag from file metadata, as web servers do for static files.

    Packages are never modified in place, so modification time and size identify
    the content without reading it.
    """
    return f"{stat.st_mtime_ns:x}-{stat.st_size:x}"


class FilesystemBackend:
    """Local filesystem storage backend."""

    def __init__(self, path: str = "./cache") -> None:
        """Initialize filesystem backend.

        Args:
            path: Base path for storing packages
        """
        self.base_path = Path(path).resolve()

    def _resolve(self, key: str) -> Path:
        """Resolve a storage key to an absolute path inside the base path.

        Args:
            key: Storage key using ``/`` separators

        Returns:
            The absolute path for the key

        Raises:
            StorageError: If the key would escape the storage root
        """
        candidate = (self.base_path / key).resolve()
        if candidate != self.base_path and self.base_path not in candidate.parents:
            raise StorageError(f"Storage key escapes the storage root: {key}")
        return candidate

    def _get_package_path(
        self,
        name: str,
        version: str,
        sha: str,
        triplet: str,
        scope: str | None = None,
    ) -> Path:
        """Get the full path for a package."""
        return self._resolve(object_key(name, version, sha, triplet, scope))

    async def initialize(self) -> None:
        """Initialize the filesystem backend."""
        logger.info("Initializing filesystem backend", path=str(self.base_path))

        try:
            self.base_path.mkdir(parents=True, exist_ok=True)
            self._remove_stale_uploads()
            logger.debug("Storage directory ready", path=str(self.base_path))
        except Exception as e:
            logger.error("Failed to initialize filesystem backend", error=str(e))
            raise StorageError(f"Failed to initialize filesystem storage: {e}", cause=e)

    def _remove_stale_uploads(self) -> None:
        """Delete uploads left behind by a server that was killed."""
        oldest = time.time() - STALE_UPLOAD_SECONDS
        for path in self._resolve(UPLOADS_PREFIX).glob("*"):
            try:
                if path.stat().st_mtime < oldest:
                    path.unlink()
                    logger.info("Removed unfinished upload", path=str(path))
            except OSError as e:
                logger.warning("Could not remove unfinished upload", path=str(path), error=str(e))

    async def close(self) -> None:
        """Close the filesystem backend (no-op for filesystem)."""
        logger.debug("Closing filesystem backend")

    async def exists(
        self,
        name: str,
        version: str,
        sha: str,
        triplet: str,
        scope: str | None = None,
    ) -> bool:
        """Check if a package exists."""
        package_path = self._get_package_path(name, version, sha, triplet, scope)
        return package_path.exists()

    async def get(
        self,
        name: str,
        version: str,
        sha: str,
        triplet: str,
        scope: str | None = None,
    ) -> AsyncIterator[bytes]:
        """Get a package as an async iterator of bytes."""
        package_path = self._get_package_path(name, version, sha, triplet, scope)
        logger.debug("Getting package", path=str(package_path))

        if not package_path.exists():
            logger.warning("Package not found", path=str(package_path))
            raise PackageNotFoundError(name, version, sha, triplet)

        try:
            async with aiofiles.open(package_path, "rb") as f:
                while True:
                    chunk = await f.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    yield chunk
        except Exception as e:
            logger.error("Error reading package", path=str(package_path), error=str(e))
            raise StorageError(f"Error reading package: {e}", cause=e)

    async def put(
        self,
        name: str,
        version: str,
        sha: str,
        triplet: str,
        data: AsyncIterator[bytes],
        size: int | None = None,
        scope: str | None = None,
    ) -> PackageInfo:
        """Store a package.

        The data is written next to the packages and renamed once it is complete, so
        neither readers nor a crash ever see a partial package.
        """
        package_path = self._get_package_path(name, version, sha, triplet, scope)
        upload_path = self._resolve(f"{UPLOADS_PREFIX}/{uuid4().hex}")
        logger.debug("Putting package", path=str(package_path))

        # Check if already exists
        if package_path.exists():
            logger.warning("Package already exists", path=str(package_path))
            raise PackageAlreadyExistsError(name, version, sha, triplet)

        try:
            upload_path.parent.mkdir(parents=True, exist_ok=True)
            async with aiofiles.open(upload_path, "wb") as f:
                async for chunk in data:
                    await f.write(chunk)

            package_path.parent.mkdir(parents=True, exist_ok=True)
            os.replace(upload_path, package_path)

            stat = package_path.stat()
            logger.info("Package uploaded", path=str(package_path), size=stat.st_size)

            return PackageInfo(
                name=name,
                version=version,
                sha=sha,
                triplet=triplet,
                size=stat.st_size,
                etag=_etag(stat),
                created_at=datetime.fromtimestamp(stat.st_ctime, UTC),
            )

        except Exception as e:
            logger.error("Error uploading package", path=str(package_path), error=str(e))
            raise StorageError(f"Error uploading package: {e}", cause=e)
        finally:
            # Already renamed after a successful upload.
            upload_path.unlink(missing_ok=True)

    async def delete(
        self,
        name: str,
        version: str,
        sha: str,
        triplet: str,
        scope: str | None = None,
    ) -> bool:
        """Delete a package."""
        package_path = self._get_package_path(name, version, sha, triplet, scope)
        logger.debug("Deleting package", path=str(package_path))

        if not package_path.exists():
            return False

        try:
            await aiofiles.os.remove(package_path)

            # Clean up empty parent directories
            await self._cleanup_empty_dirs(package_path.parent)

            logger.info("Package deleted", path=str(package_path))
            return True
        except Exception as e:
            logger.error("Error deleting package", path=str(package_path), error=str(e))
            raise StorageError(f"Error deleting package: {e}", cause=e)

    async def _cleanup_empty_dirs(self, path: Path) -> None:
        """Remove empty parent directories up to base path."""
        try:
            while path != self.base_path and path.exists():
                if any(path.iterdir()):
                    break
                path.rmdir()
                path = path.parent
        except Exception:
            pass  # Ignore cleanup errors

    async def stat(
        self,
        name: str,
        version: str,
        sha: str,
        triplet: str,
        scope: str | None = None,
    ) -> PackageInfo:
        """Get package information."""
        package_path = self._get_package_path(name, version, sha, triplet, scope)

        try:
            stat = package_path.stat()

            return PackageInfo(
                name=name,
                version=version,
                sha=sha,
                triplet=triplet,
                size=stat.st_size,
                etag=_etag(stat),
                created_at=datetime.fromtimestamp(stat.st_ctime, UTC),
            )

        except FileNotFoundError:
            raise PackageNotFoundError(name, version, sha, triplet)
        except Exception as e:
            raise StorageError(f"Error getting package info: {e}", cause=e)

    async def list_packages(
        self,
        prefix: str | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[PackageInfo]:
        """List packages in storage."""
        logger.debug("Listing packages", prefix=prefix, limit=limit, offset=offset)

        try:
            packages = await asyncio.to_thread(self._scan_packages, prefix)
        except Exception as e:
            logger.error("Error listing packages", error=str(e))
            raise StorageError(f"Error listing packages: {e}", cause=e)

        return packages[offset : offset + limit if limit else None]

    def _scan_packages(self, prefix: str | None) -> list[PackageInfo]:
        """Collect all packages in key order. Blocking, runs in a worker thread."""
        found: list[tuple[list[str], PackageInfo]] = []

        for key in self._object_keys():
            parsed = parse_object_key(key)
            if parsed is None:
                # Stray files are not packages.
                continue

            # Filter on the package identity so that both the shared copy
            # and tag scoped copies are matched the same way.
            if prefix and not parsed.key.path.startswith(prefix):
                continue

            try:
                stat = os.stat(self.base_path / key)
            except FileNotFoundError:
                # Deleted while the scan was running.
                continue

            info = PackageInfo(
                name=parsed.key.name,
                version=parsed.key.version,
                sha=parsed.key.sha,
                triplet=parsed.key.triplet,
                size=stat.st_size,
                created_at=datetime.fromtimestamp(stat.st_ctime, UTC),
                tag=parsed.tag,
            )
            found.append((key.split("/"), info))

        found.sort(key=lambda item: item[0])
        return [info for _, info in found]

    def _object_keys(self) -> Iterator[str]:
        """Yield the storage key of every file outside the bookkeeping index.

        The index holds two documents per package, so skipping it avoids most of
        the directory tree.
        """
        reserved_root = str(self.base_path / RESERVED_PREFIX)
        objects_directory = OBJECTS_PREFIX.rpartition("/")[2]

        for directory, subdirectories, files in os.walk(self.base_path):
            if directory == reserved_root:
                subdirectories[:] = [d for d in subdirectories if d == objects_directory]
            location = Path(directory).relative_to(self.base_path)
            for file in files:
                yield (location / file).as_posix()

    async def put_metadata(self, key: str, data: bytes) -> None:
        """Store a bookkeeping document."""
        path = self._resolve(key)
        logger.debug("Writing metadata", path=str(path), size=len(data))

        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            # Write to a temporary file and rename, so a reader never observes a
            # partially written document.
            tmp_path = path.with_name(f"{path.name}.{uuid4().hex}.tmp")
            async with aiofiles.open(tmp_path, "wb") as f:
                await f.write(data)
            os.replace(tmp_path, path)
        except Exception as e:
            logger.error("Error writing metadata", path=str(path), error=str(e))
            raise StorageError(f"Error writing metadata: {e}", cause=e)

    async def get_metadata(self, key: str) -> bytes | None:
        """Read a bookkeeping document."""
        path = self._resolve(key)

        try:
            async with aiofiles.open(path, "rb") as f:
                return await f.read()
        except FileNotFoundError:
            return None
        except IsADirectoryError:
            return None
        except Exception as e:
            logger.error("Error reading metadata", path=str(path), error=str(e))
            raise StorageError(f"Error reading metadata: {e}", cause=e)

    async def delete_metadata(self, key: str) -> bool:
        """Delete a bookkeeping document."""
        path = self._resolve(key)

        try:
            await aiofiles.os.remove(path)
        except FileNotFoundError:
            return False
        except Exception as e:
            logger.error("Error deleting metadata", path=str(path), error=str(e))
            raise StorageError(f"Error deleting metadata: {e}", cause=e)

        await self._cleanup_empty_dirs(path.parent)
        return True

    async def list_metadata(self, prefix: str) -> list[str]:
        """List bookkeeping document keys under a prefix."""
        root = self._resolve(prefix)
        search_root = root if root.is_dir() else root.parent

        if not search_root.exists():
            return []

        try:
            keys = []
            for path in search_root.rglob("*"):
                if not path.is_file():
                    continue
                key = path.relative_to(self.base_path).as_posix()
                if key.startswith(prefix):
                    keys.append(key)
            return sorted(keys)
        except Exception as e:
            logger.error("Error listing metadata", prefix=prefix, error=str(e))
            raise StorageError(f"Error listing metadata: {e}", cause=e)

    async def get_stats(self) -> dict[str, Any]:
        """Get storage statistics."""
        try:
            packages = await self.list_packages()
            total_size = sum(p.size for p in packages)
            package_names = {p.name for p in packages}

            # Get disk usage
            stat = os.statvfs(self.base_path)
            disk_free = stat.f_frsize * stat.f_bavail
            disk_total = stat.f_frsize * stat.f_blocks

            return {
                "total_packages": len(packages),
                "total_size_bytes": total_size,
                "unique_package_names": len(package_names),
                "backend": "filesystem",
                "path": str(self.base_path),
                "disk_free_bytes": disk_free,
                "disk_total_bytes": disk_total,
            }
        except Exception as e:
            logger.error("Error getting stats", error=str(e))
            return {
                "error": str(e),
                "backend": "filesystem",
            }

    async def health_check(self) -> bool:
        """Check if filesystem storage is healthy."""
        try:
            # Check if directory exists and is writable
            test_file = self.base_path / ".health_check"
            test_file.write_text("ok")
            test_file.unlink()
            return True
        except Exception as e:
            logger.warning("Health check failed", error=str(e))
            return False
