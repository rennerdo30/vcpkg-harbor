"""Tests for the package list and detail pages of the dashboard."""

import re

import pytest
from fastapi.testclient import TestClient

PAGE_SIZE = 20


@pytest.fixture
def stocked(client: TestClient) -> TestClient:
    """A server holding two pages of packages of growing size."""
    for index in range(PAGE_SIZE + 5):
        path = f"/port-{index:02}/1.0.0/{index:064x}/x64-linux"
        assert client.put(path, content=b"x" * (index + 1)).status_code == 200
    return client


def names(html: str) -> list[str]:
    """Package names in table order."""
    return re.findall(r'<a href="/packages/[^"]+" class="link">([^<]+)</a>', html)


def test_list_shows_the_range_and_page_count(stocked: TestClient):
    """The visitor can tell how much there is and where they are."""
    html = stocked.get("/packages?page=2").text

    assert names(html) == [f"port-{index}" for index in range(20, 25)]
    assert re.search(r"Page <span[^>]*>2</span> of <span[^>]*>2</span>", html)
    assert 'rel="next"' not in html
    assert '<a href="/packages" class="btn" rel="prev">' in html


def test_exactly_full_last_page_has_no_next_link(client: TestClient):
    """A full page is only followed by another one if there is one."""
    for index in range(PAGE_SIZE):
        client.put(f"/port-{index:02}/1.0.0/sha/x64-linux", content=b"x")

    assert "Package pagination" not in client.get("/packages").text


def test_sorting_is_kept_by_search_and_paging(stocked: TestClient):
    """Links and the search form carry the chosen order along."""
    html = stocked.get("/packages?sort=size&search=port").text

    assert names(html)[:2] == ["port-24", "port-23"]
    assert '<input type="hidden" name="sort" value="size">' in html
    assert 'href="/packages?search=port&amp;sort=size&amp;page=2"' in html
    assert re.search(r'aria-sort="descending"\s*>\s*<a href="[^"]+" class="sort-link">Size', html)


@pytest.mark.parametrize("query", ["page=99", "page=2&sort=unknown", "page=2&search="])
def test_out_of_range_parameters_show_the_nearest_page(stocked: TestClient, query: str):
    """Old or hand-written links never end on an empty table."""
    response = stocked.get(f"/packages?{query}")

    assert response.status_code == 200
    assert names(response.text)[-1] == "port-24"


def test_search_text_is_escaped(client: TestClient):
    """Search text is echoed as text, in the page and in links."""
    html = client.get("/packages", params={"search": '"><script>x</script>'}).text

    assert "<script>x" not in html


def test_detail_totals_cover_builds_beyond_the_table(client: TestClient):
    """The figures describe the package, not just the rows that are shown."""
    for index in range(55):
        client.put(f"/fmt/1.{index}.0/{index:064x}/x64-linux", content=b"x" * 100)

    html = client.get("/packages/fmt").text

    assert html.count('class="hash-btn"') == 50
    assert re.search(r"newest of <span[^>]*>55</span>", html)
    assert "5.37 KB" in html
    assert html.index("1.54.0") < html.index("1.9.0")
    assert f'data-copy="{54:064x}"' in html
