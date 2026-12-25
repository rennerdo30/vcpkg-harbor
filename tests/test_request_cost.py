"""Tests that requests do no more storage work than they need to."""

from pathlib import Path
from unittest.mock import patch

import aiofiles
import pytest
from fastapi.testclient import TestClient

from vcpkg_harbor.app import create_app
from vcpkg_harbor.storage.backends.filesystem import FilesystemBackend

PATH = "/zlib/1.3.1/abc123/x64-linux"
PAYLOAD = b"package contents"


def spy(method: str):
    """Count calls to a filesystem backend method without replacing it."""
    original = getattr(FilesystemBackend, method)
    return patch.object(FilesystemBackend, method, autospec=True, side_effect=original)


def test_etag_is_the_same_on_upload_check_and_download(client: TestClient):
    """The ETag identifies the stored package on every route."""
    etag = client.put(PATH, content=PAYLOAD).json()["etag"]

    assert etag
    assert client.head(PATH).headers["etag"] == etag
    assert client.get(PATH).headers["etag"] == etag


def test_check_does_not_read_the_package(client: TestClient):
    """A HEAD request costs the same for a small and for a huge package."""
    client.put(PATH, content=PAYLOAD)

    with patch("aiofiles.open", side_effect=aiofiles.open) as opened:
        response = client.head(PATH)

    assert response.status_code == 200
    assert response.headers["content-length"] == str(len(PAYLOAD))
    # Only the index document is read, never the package itself.
    assert [Path(call.args[0]).suffix for call in opened.call_args_list] == [".json"]


@pytest.mark.parametrize("method", ["HEAD", "GET"])
def test_package_is_located_once_per_request(client: TestClient, method: str):
    """Each lookup is a network round trip on the object stores."""
    client.put(PATH, content=PAYLOAD)

    with spy("get_metadata") as index, spy("stat") as stat:
        assert client.request(method, PATH).status_code == 200

    assert (index.call_count, stat.call_count) == (1, 1)


def test_upload_and_delete_refresh_the_dashboard(client: TestClient):
    """The shared listing never hides a change made through this server."""
    link = 'href="/packages/zlib"'
    assert link not in client.get("/packages").text

    client.put(PATH, content=PAYLOAD)
    assert link in client.get("/packages").text

    client.delete(PATH)
    assert link not in client.get("/packages").text


def test_retention_reads_the_index_once(make_client):
    """Uploads into a full tag do not re-read every entry of the tag."""
    with make_client(max_packages_per_tag=20) as client:
        for index in range(20):
            client.put(f"/nightly/pkg-{index}/1.0.0/sha/x64-linux", content=PAYLOAD)

        with spy("get_metadata") as reads, spy("list_metadata") as listings:
            response = client.put("/nightly/new/1.0.0/sha/x64-linux", content=PAYLOAD)

        assert response.json()["evicted"] == 1
        assert client.head("/nightly/pkg-0/1.0.0/sha/x64-linux").status_code == 404
        assert client.head("/nightly/pkg-1/1.0.0/sha/x64-linux").status_code == 200
        assert reads.call_count < 10
        listings.assert_not_called()


def test_retention_counts_entries_from_before_a_restart(make_client):
    """The in-memory entries start from what is stored."""
    with make_client() as client:
        for index in range(3):
            client.put(f"/nightly/pkg-{index}/1.0.0/sha/x64-linux", content=PAYLOAD)

    with make_client(max_packages_per_tag=2) as client:
        response = client.put("/nightly/new/1.0.0/sha/x64-linux", content=PAYLOAD)

        assert response.json()["evicted"] == 2
        assert client.head("/nightly/pkg-2/1.0.0/sha/x64-linux").status_code == 200


def test_write_only_server_answers_downloads_with_404(settings):
    """The refusal is a clean 404, not a 200 without a body."""
    settings.server.write_only = True

    with TestClient(create_app(settings)) as client:
        path = "/zlib/1.3.1/write-only/x64-linux"
        client.put(path, content=PAYLOAD)
        assert client.get(path).status_code == 404
        client.delete(path)


async def test_filesystem_listing_pages_in_key_order(tmp_path):
    """Listings skip the index and stray files, and page consistently."""
    for key in (
        "b/1/s/t",
        "a/1/s/t",
        "a-b/1/s/t",
        "_harbor/objects/nightly/c/1/s/t",
        "_harbor/refs/a/1/s/t.json",
        "_harbor/tags/nightly/a/1/s/t.json",
        ".health_check",
    ):
        path = tmp_path / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(PAYLOAD)
    backend = FilesystemBackend(str(tmp_path))

    everything = await backend.list_packages()

    assert [(p.name, p.tag) for p in everything] == [
        ("c", "nightly"),
        ("a", None),
        ("a-b", None),
        ("b", None),
    ]
    assert all(p.created_at.tzinfo for p in everything)
    assert await backend.list_packages(limit=2, offset=1) == everything[1:3]
    assert await backend.list_packages(offset=3) == everything[3:]
    assert [p.name for p in await backend.list_packages(prefix="a/")] == ["a"]
