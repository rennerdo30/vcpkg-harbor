"""Tests for the shared package catalog and the queries built on it."""

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest

from vcpkg_harbor.services.catalog import PackageCatalog, version_key
from vcpkg_harbor.services.package_service import PackageService, PackageSort
from vcpkg_harbor.services.stats_service import StatsService
from vcpkg_harbor.storage.base import PackageInfo

START = datetime(2026, 1, 1, tzinfo=UTC)


def package(name: str, version: str = "1.0.0", size: int = 1, minutes: int | None = 0):
    """Create a listing entry cached ``minutes`` after the start."""
    return PackageInfo(
        name=name,
        version=version,
        sha=f"sha-{version}",
        triplet="x64-linux",
        size=size,
        created_at=None if minutes is None else START + timedelta(minutes=minutes),
    )


@pytest.fixture
def storage():
    """Storage whose listing can be set per test."""
    backend = AsyncMock()
    backend.list_packages.return_value = [
        package("abseil", size=30, minutes=1),
        package("fmt", "1.9.0", size=5, minutes=2),
        package("fmt", "1.10.0", size=6, minutes=9),
        package("libpng", size=100, minutes=None),
        package("zlib", size=2, minutes=5),
    ]
    return backend


async def test_services_share_one_listing(storage):
    """A dashboard page lists the storage once, however many figures it shows."""
    catalog = PackageCatalog(storage)
    packages = PackageService(storage, catalog)

    stats = await StatsService(storage, "s3", catalog).get_cache_stats()
    await packages.get_recent_packages()
    await packages.get_largest_packages()
    await packages.find_packages()

    assert storage.list_packages.await_count == 1
    assert (stats.total_packages, stats.total_size_bytes, stats.unique_package_names) == (5, 143, 4)
    assert stats.backend_type == "s3"


async def test_concurrent_requests_share_one_listing(storage):
    """Several open dashboards do not list the storage in parallel."""
    catalog = PackageCatalog(storage)

    await asyncio.gather(*(catalog.snapshot() for _ in range(5)))

    assert storage.list_packages.await_count == 1


async def test_snapshot_expires(storage):
    """Changes made by other processes show up after the time to live."""
    catalog = PackageCatalog(storage, ttl=0)

    await catalog.snapshot()
    await catalog.snapshot()

    assert storage.list_packages.await_count == 2


async def test_listing_is_not_kept_when_packages_change_meanwhile(storage):
    """A listing that may miss a concurrent upload is not cached."""
    catalog = PackageCatalog(storage)
    listing = storage.list_packages.return_value

    async def upload_during_listing():
        catalog.invalidate()
        return listing

    storage.list_packages.side_effect = upload_during_listing
    await catalog.snapshot()
    storage.list_packages.side_effect = None
    await catalog.snapshot()

    assert storage.list_packages.await_count == 2


async def test_failed_listing_is_retried(storage):
    """An unreachable storage is not remembered as an empty one."""
    storage.list_packages.side_effect = [ConnectionError("down"), []]
    catalog = PackageCatalog(storage)

    with pytest.raises(ConnectionError):
        await catalog.snapshot()

    assert (await catalog.snapshot()).packages == []


async def test_recent_packages_consider_the_whole_cache(storage):
    """The newest upload is listed even if its name sorts last."""
    storage.list_packages.return_value = [
        *(package(f"port-{index:03}", minutes=index) for index in range(100)),
        package("zlib", minutes=1000),
    ]

    recent = await PackageService(storage).get_recent_packages(limit=2)

    assert [entry.name for entry in recent] == ["zlib", "port-099"]


@pytest.mark.parametrize(
    ("sort", "expected"),
    [
        (PackageSort.NAME, ["abseil", "fmt", "libpng", "zlib"]),
        (PackageSort.SIZE, ["libpng", "abseil", "fmt", "zlib"]),
        (PackageSort.BUILDS, ["fmt", "abseil", "libpng", "zlib"]),
        (PackageSort.RECENT, ["fmt", "zlib", "abseil", "libpng"]),
    ],
)
async def test_packages_can_be_sorted(storage, sort, expected):
    """Every order lists all packages, with unknown timestamps last."""
    page = await PackageService(storage).find_packages(sort=sort)

    assert [summary.name for summary in page.packages] == expected


async def test_search_covers_every_package_and_reports_the_total(storage):
    """Matches beyond the first page are counted and reachable."""
    storage.list_packages.return_value = [package(f"port-{index:04}") for index in range(1500)]
    service = PackageService(storage)

    page = await service.find_packages(search="PORT-14", limit=20, offset=80)

    assert page.total == 100
    assert [summary.name for summary in page.packages] == [f"port-{i}" for i in range(1480, 1500)]


async def test_summary_reports_the_highest_version(storage):
    """Version numbers compare by value, so 1.10 is newer than 1.9."""
    page = await PackageService(storage).find_packages(search="fmt")

    summary = page.packages[0]
    assert summary.latest_version == "1.10.0"
    assert (summary.version_count, summary.build_count, summary.total_size) == (2, 2, 11)
    assert summary.last_cached == START + timedelta(minutes=9)


def test_version_key_orders_mixed_formats():
    """Dates, port revisions and text versions never fail to compare."""
    versions = ["1.10.0", "1.9.0", "2024-01-15", "1.9.0#2", "master", "v2", ""]

    ordered = sorted(versions, key=version_key)

    assert ordered.index("1.9.0") < ordered.index("1.9.0#2") < ordered.index("1.10.0")
    assert ordered.index("1.10.0") < ordered.index("2024-01-15")
