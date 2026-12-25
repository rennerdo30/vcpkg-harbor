"""Package service for managing and querying packages."""

import heapq
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING

import structlog

from vcpkg_harbor.services.catalog import PackageCatalog, PackageSummary, version_key
from vcpkg_harbor.storage.base import PackageInfo

if TYPE_CHECKING:
    from vcpkg_harbor.storage.base import StorageBackend

logger = structlog.get_logger(__name__)


@dataclass
class PackageVersion:
    """Information about a specific package version."""

    name: str
    version: str
    sha: str
    triplet: str
    size: int
    created_at: str | None = None

    @classmethod
    def from_package_info(cls, info: PackageInfo) -> "PackageVersion":
        """Create from PackageInfo."""
        return cls(
            name=info.name,
            version=info.version,
            sha=info.sha,
            triplet=info.triplet,
            size=info.size,
            created_at=info.created_at.isoformat() if info.created_at else None,
        )


class PackageSort(StrEnum):
    """Orders the package list can be shown in."""

    NAME = "name"
    SIZE = "size"
    BUILDS = "builds"
    RECENT = "recent"


@dataclass
class PackagePage:
    """One page of the package list.

    Attributes:
        packages: Summaries on this page.
        total: Number of packages on all pages.
    """

    packages: list[PackageSummary]
    total: int


def _cached_at(created_at: datetime | None) -> float:
    """Sort key for timestamps, with unknown ones first."""
    return created_at.timestamp() if created_at else 0.0


class PackageService:
    """Service for querying package information."""

    def __init__(self, storage: "StorageBackend", catalog: PackageCatalog | None = None) -> None:
        """Initialize the package service.

        Args:
            storage: Storage backend instance
            catalog: Optional shared package catalog, created if omitted
        """
        self.storage = storage
        self.catalog = catalog or PackageCatalog(storage)

    async def list_packages(
        self,
        prefix: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[PackageInfo]:
        """List packages with optional filtering.

        Args:
            prefix: Optional prefix to filter packages
            limit: Maximum number of packages to return
            offset: Number of packages to skip

        Returns:
            List of PackageInfo objects
        """
        logger.debug("Listing packages", prefix=prefix, limit=limit, offset=offset)
        return await self.storage.list_packages(prefix=prefix, limit=limit, offset=offset)

    async def find_packages(
        self,
        search: str = "",
        sort: PackageSort = PackageSort.NAME,
        limit: int = 50,
        offset: int = 0,
    ) -> PackagePage:
        """Find packages, grouped by name.

        Args:
            search: Text to look for anywhere in the package name
            sort: Order of the result
            limit: Maximum number of packages to return
            offset: Number of packages to skip

        Returns:
            The requested page and the total number of matches
        """
        logger.debug("Finding packages", search=search, sort=sort, limit=limit, offset=offset)

        needle = search.lower()
        snapshot = await self.catalog.snapshot()
        found = [summary for summary in snapshot.summaries if needle in summary.name.lower()]

        # Summaries come sorted by name, which stays the order between equals.
        if sort is PackageSort.SIZE:
            found.sort(key=lambda summary: summary.total_size, reverse=True)
        elif sort is PackageSort.BUILDS:
            found.sort(key=lambda summary: summary.build_count, reverse=True)
        elif sort is PackageSort.RECENT:
            found.sort(key=lambda summary: _cached_at(summary.last_cached), reverse=True)

        return PackagePage(packages=found[offset : offset + limit], total=len(found))

    async def get_package_versions(self, name: str) -> list[PackageVersion]:
        """Get all cached builds of a specific package.

        Args:
            name: Package name

        Returns:
            List of PackageVersion objects, newest version first
        """
        logger.debug("Getting package versions", name=name)

        snapshot = await self.catalog.snapshot()
        builds = sorted(
            snapshot.by_name.get(name, []),
            key=lambda build: (version_key(build.version), _cached_at(build.created_at)),
            reverse=True,
        )
        return [PackageVersion.from_package_info(build) for build in builds]

    async def get_recent_packages(
        self,
        limit: int = 10,
    ) -> list[PackageInfo]:
        """Get recently added/updated packages.

        Args:
            limit: Maximum number of packages to return

        Returns:
            List of recently added packages
        """
        logger.debug("Getting recent packages", limit=limit)

        snapshot = await self.catalog.snapshot()
        return heapq.nlargest(limit, snapshot.packages, key=lambda p: _cached_at(p.created_at))

    async def get_largest_packages(
        self,
        limit: int = 10,
    ) -> list[PackageInfo]:
        """Get the largest packages by size.

        Args:
            limit: Maximum number of packages to return

        Returns:
            List of largest packages
        """
        logger.debug("Getting largest packages", limit=limit)

        snapshot = await self.catalog.snapshot()
        return heapq.nlargest(limit, snapshot.packages, key=lambda p: p.size)
