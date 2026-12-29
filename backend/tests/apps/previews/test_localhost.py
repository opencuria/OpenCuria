"""Loopback addresses of the workspace, mapped onto a preview origin."""

from __future__ import annotations

import pytest

from apps.previews.localhost import LocalAddresses, port_base, port_path

PREVIEW = LocalAddresses("https", "k.preview.oc.test", 5173)
#: Previews on ports of the web app's host, with ``PUBLIC_URL`` on localhost.
LOOPBACK_HOSTS = ("127.0.0.1:8100", "localhost:8100", "[::1]:8100")


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/__opencuria/port/8000/api/x", (8000, "/api/x")),
        ("/__opencuria/port/8000", (8000, "/")),
        ("/__opencuria/port/08000/x", None),
        ("/__opencuria/port/70000/x", None),
        ("/__opencuria/port/0/x", None),
        ("/__opencuria/auth", None),
        ("/api", None),
    ],
)
def test_port_paths(path, expected):
    assert port_path(path) == expected


def test_each_origin_stands_for_one_local_port():
    assert PREVIEW.local_origin == "http://localhost:5173"
    assert PREVIEW.base(5173) == ""
    assert PREVIEW.base(8000) == port_base(8000) == "/__opencuria/port/8000"
    assert PREVIEW.locate("localhost", 8000) == "/__opencuria/port/8000"
    assert PREVIEW.locate("127.0.0.1", 5173) == ""


@pytest.mark.parametrize("host", ["k.preview.oc.test", "github.com", "10.0.0.5"])
def test_redirects_to_other_hosts_are_not_the_workspaces(host):
    assert PREVIEW.locate(host, 443) is None


@pytest.mark.parametrize(
    ("page", "expected"),
    [
        (
            b'<a href="http://localhost:5173/todos">',
            b'<a href="https://k.preview.oc.test/todos">',
        ),
        (
            b"<script>window.API='http://127.0.0.1:8000/api'</script>",
            (
                b"<script>window.API='https://k.preview.oc.test/__opencuria/port/8000/api'"
                b"</script>"
            ),
        ),
        (
            b'{"ws":"ws:\\/\\/localhost:8000\\/live"}',
            b'{"ws":"wss://k.preview.oc.test/__opencuria/port/8000\\/live"}',
        ),
        (b"HTTPS://[::1]/x", b"https://k.preview.oc.test/__opencuria/port/443/x"),
        (b"http://0.0.0.0/x", b"https://k.preview.oc.test/__opencuria/port/80/x"),
        # Other hosts, longer names and impossible ports stay as they are.
        (b"http://localhost.example.com/", b"http://localhost.example.com/"),
        (b"http://localhost:8000.example/", b"http://localhost:8000.example/"),
        (b"http://localhost:99999/", b"http://localhost:99999/"),
        (
            b"https://example.com/?u=localhost:8000",
            b"https://example.com/?u=localhost:8000",
        ),
        (b"ftp://localhost/x", b"ftp://localhost/x"),
    ],
)
def test_pages_point_loopback_urls_at_the_preview(page, expected):
    assert PREVIEW.rewrite(page) == expected


def test_plain_http_previews_keep_plain_schemes():
    preview = LocalAddresses("http", "k.oc.localhost:8000", 3000)
    assert (
        preview.rewrite(b"ws://localhost:3000/hmr") == b"ws://k.oc.localhost:8000/hmr"
    )


@pytest.mark.parametrize("host", LOOPBACK_HOSTS)
def test_a_preview_on_a_loopback_host_is_not_a_workspace_port(host):
    preview = LocalAddresses("http", host, 5173)
    own = f'<a href="http://{host}/x"><a href="http://{host}/__opencuria/port/8000/x">'
    assert preview.rewrite(own.encode()) == own.encode()
    page = b'<a href="http://localhost:8000/x"><a href="HTTP://127.0.0.1:5173/x">'
    mapped = (
        f'<a href="http://{host}/__opencuria/port/8000/x"><a href="http://{host}/x">'
    ).encode()
    assert preview.rewrite(page) == mapped
    assert preview.rewrite(mapped) == mapped
    name = host.rpartition(":")[0].strip("[]")
    assert preview.locate(name, 8100) == ""
    assert preview.locate(name, 8000) == "/__opencuria/port/8000"


def test_policies_allow_the_preview_instead_of_localhost():
    policy = (
        b"default-src 'self'; connect-src http://localhost:8000 ws://localhost:8000; "
        b"img-src https://cdn.example"
    )
    assert PREVIEW.rewrite_policy(policy) == (
        b"default-src 'self'; connect-src https://k.preview.oc.test "
        b"wss://k.preview.oc.test; img-src https://cdn.example"
    )


async def test_streamed_pages_are_rewritten_across_chunk_borders():
    page = (
        b"<!doctype html><head>"
        + b"x" * 100
        + b'<script src="http://localhost:8000/app.js"></script>'
        + b"y" * 70
        + b'<a href="http://localhost:5173/">home</a>'
    )

    for size in (1, 7, 64, 65, 1000):

        async def chunks(step: int = size):
            for start in range(0, len(page), step):
                yield page[start : start + step]

        out = b"".join([chunk async for chunk in PREVIEW.page_filter()(chunks())])
        assert out == PREVIEW.rewrite(page)
        assert b"/__opencuria/port/8000/app.js" in out
        assert b'href="https://k.preview.oc.test/"' in out
