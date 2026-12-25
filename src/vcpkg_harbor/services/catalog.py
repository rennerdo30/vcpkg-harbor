"""Shared, short-lived snapshot of the packages in storage.

Listing a cache means walking a directory tree or paging through a bucket. The
dashboard needs that listing several times per page and again on every refresh,
so it is loaded once and shared.
"""

import asyncio
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from functools import cached_property
from typing import TYPE_CHECKING

import structlog

from vcpkg_harbor.storage.base import PackageInfo

if TYPE_CHECKING:
    from vcpkg_harbor.storage.base import StorageBackend

logger = structlog.get_logger(__name__)

#: Seconds a snapshot is reused. Uploads and deletes handled by this process
#: discard it at once; this bounds how long changes made elsewhere stay unseen.
SNAPSHOT_TTL_SECONDS = 15.0

#: Number of recent versions listed in a package summary.
SUMMARY_VERSIONS = 5


def version_key(version: str) -> list[tuple[bool, int, str]]:
    """Sort key that orders version numbers by value, so 1.10 follows 1.9."""
    parts = re.findall(r"\d+|\D+", version)
    return [(part.isdecimal(), int(part) if part.isdecimal() else 0, part) for part in parts]


@dataclass
class PackageSummary:
    """Summary information about a package."""

    name: str
    version_count: int
    total_size: int
    latest_version: str | None = None
    versions: list[str] | None = None
    build_count: int = 0
    last_cached: datetime | None = None


@dataclass(frozen=True)
class CatalogSnapshot:
    """The packages in storage at one point in time.

    Attributes:
        packages: Every stored package, in storage key order.
    """

    packages: Sequence[PackageInfo]

    @cached_property
    def total_size(self) -> int:
        """Total size of all packages in bytes."""
        return sum(package.size for package in self.packages)

    @cached_property
    def by_name(self) -> dict[str, list[PackageInfo]]:
        """Packages grouped by name, with the names in alphabetical order."""
        groups: dict[str, list[PackageInfo]] = {}
        for package in self.packages:
            groups.setdefault(package.name, []).append(package)
        return dict(sorted(groups.items()))

    @cached_property
    def summaries(self) -> list[PackageSummary]:
        """One summary per package name, in alphabetical order."""
        return [self._summarize(name, builds) for name, builds in self.by_name.items()]

    @staticmethod
    def _summarize(name: str, builds: list[PackageInfo]) -> PackageSummary:
        """Summarize the builds of one package."""
        versions = sorted({build.version for build in builds}, key=version_key, reverse=True)
        cached = [build.created_at for build in builds if build.created_at]
        return PackageSummary(
            name=name,
            version_count=len(versions),
            total_size=sum(build.size for build in builds),
            latest_version=versions[0],
            versions=versions[:SUMMARY_VERSIONS],
            build_count=len(builds),
            last_cached=max(cached, default=None),
        )


class PackageCatalog:
    """Loads and caches the storage listing for the dashboard."""

    def __init__(self, storage: "StorageBackend", ttl: float = SNAPSHOT_TTL_SECONDS) -> None:
        """Initialize the catalog.

        Args:
            storage: Storage backend instance
            ttl: Seconds a snapshot is reused
        """
        self.storage = storage
        self.ttl = ttl
        self._lock = asyncio.Lock()
        self._snapshot: CatalogSnapshot | None = None
        self._loaded_at = 0.0
        self._generation = 0

    def _current(self) -> CatalogSnapshot | None:
        """Return the cached snapshot while it is still fresh."""
        if time.monotonic() - self._loaded_at < self.ttl:
            return self._snapshot
        return None

    async def snapshot(self) -> CatalogSnapshot:
        """Return a fresh snapshot, listing the storage at most once at a time."""
        if snapshot := self._current():
            return snapshot

        async with self._lock:
            if snapshot := self._current():
                return snapshot

            generation = self._generation
            snapshot = CatalogSnapshot(packages=await self.storage.list_packages())
            logger.debug("Loaded package catalog", packages=len(snapshot.packages))

            # A package stored or deleted during the listing may be missing from
            # it, so the result is used once but not kept.
            if generation == self._generation:
                self._snapshot = snapshot
                self._loaded_at = time.monotonic()
            return snapshot

    def invalidate(self) -> None:
        """Discard the snapshot after the stored packages changed."""
        self._generation += 1
        self._snapshot = None
