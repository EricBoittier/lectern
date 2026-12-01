import gzip

import httpx
import pytest

from gutenberg_tui import gutenberg, net
from gutenberg_tui.net import BookNotAvailable, ServiceUnavailable


@pytest.fixture
def serve(monkeypatch):
    """Route all HTTP through a handler; returns the list of requested hosts."""

    def install(handler):
        hosts = []

        def record(request):
            hosts.append(request.url.host)
            return handler(request)

        monkeypatch.setattr(
            net, "client", lambda: httpx.Client(transport=httpx.MockTransport(record), follow_redirects=True)
        )
        return hosts

    gutenberg._down_until.clear()
    yield install
    gutenberg._down_until.clear()


def main_down(request):
    if request.url.host == "www.gutenberg.org":
        return httpx.Response(503, headers={"Retry-After": "21600"})
    return httpx.Response(200, content=b"book text")


def test_mirror_is_used_when_main_site_is_down(serve, tmp_path):
    hosts = serve(main_down)
    path = gutenberg.fetch_book(84, tmp_path / "84.txt")
    assert path.read_bytes() == b"book text"
    gutenberg.fetch_book(85, tmp_path / "85.txt")  # Retry-After is respected
    assert hosts == ["www.gutenberg.org", "gutenberg.pglaf.org", "gutenberg.pglaf.org"]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["84.txt", "85.txt"]


def test_connection_errors_also_fall_back(serve, tmp_path):
    def handler(request):
        if request.url.host != "aleph.pglaf.org":
            raise httpx.ConnectError("refused", request=request)
        return httpx.Response(200, content=b"x")

    hosts = serve(handler)
    gutenberg.fetch_book(1, tmp_path / "1.txt")
    assert hosts[-1] == "aleph.pglaf.org" and len(hosts) == 3


def test_404_from_main_site_is_final(serve, tmp_path):
    hosts = serve(lambda request: httpx.Response(404))
    with pytest.raises(BookNotAvailable):
        gutenberg.fetch_book(1, tmp_path / "1.txt")
    assert hosts == ["www.gutenberg.org"]


def test_404_from_mirrors_only_is_not_final(serve, tmp_path):
    serve(lambda r: httpx.Response(503 if r.url.host == "www.gutenberg.org" else 404))
    for _ in range(2):  # also while the main site is being skipped
        with pytest.raises(ServiceUnavailable, match="mirrors"):
            gutenberg.fetch_book(1, tmp_path / "1.txt")


def test_everything_down(serve, tmp_path):
    serve(lambda request: httpx.Response(503))
    with pytest.raises(ServiceUnavailable, match="temporarily unavailable"):
        gutenberg.fetch_book(1, tmp_path / "1.txt")
    assert list(tmp_path.iterdir()) == []


def test_catalog_is_decompressed_and_checked(serve, tmp_path):
    body = [gzip.compress(b"Text#,Type\n1,Text\n")]
    serve(lambda request: httpx.Response(200, content=body[0]))
    dest = tmp_path / "c.csv"
    assert gutenberg.fetch_catalog(dest).read_bytes().startswith(b"Text#")
    body[0] = b"<html>maintenance</html>"
    with pytest.raises(ServiceUnavailable):
        gutenberg.fetch_catalog(dest)
    assert dest.read_bytes().startswith(b"Text#")  # the old file is kept
