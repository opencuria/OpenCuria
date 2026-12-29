"""The browser's cross-origin rules the ingress plays between app ports."""

from __future__ import annotations

import pytest

from apps.previews import cors

PAGE = "http://localhost:5173"


def headers(**values: str) -> list[tuple[bytes, bytes]]:
    return [(k.replace("_", "-").encode(), v.encode()) for k, v in values.items()]


def test_a_plain_fetch_is_simple_and_goes_without_cookies():
    request = cors.classify(
        "GET",
        headers(
            sec_fetch_mode="cors",
            sec_fetch_dest="empty",
            accept="*/*",
            accept_language="de-DE,de;q=0.9",
            user_agent="Chrome",
            cookie="a=1",
            priority="u=1, i",
            x_forwarded_for="1.2.3.4",
        ),
    )
    assert (request.mode, request.dest, request.credentials) == ("cors", "empty", False)
    assert request.author_headers == ()
    assert request.cors
    assert not request.preflight
    assert not request.document


def test_json_bodies_custom_headers_and_other_methods_need_a_preflight():
    json_post = cors.classify(
        "POST",
        headers(sec_fetch_mode="cors", content_type="application/json"),
    )
    assert json_post.author_headers == ("content-type",)
    assert json_post.preflight
    form_post = cors.classify(
        "post",
        headers(
            sec_fetch_mode="cors",
            content_type="application/x-www-form-urlencoded; charset=UTF-8",
        ),
    )
    assert (form_post.method, form_post.preflight) == ("POST", False)
    delete = cors.classify("DELETE", headers(sec_fetch_mode="cors"))
    assert delete.preflight
    custom = cors.classify(
        "GET",
        headers(
            sec_fetch_mode="cors",
            authorization="Bearer x",
            x_requested_with="XMLHttpRequest",
            x_opencuria_cors="include",
        ),
    )
    assert custom.author_headers == ("authorization", "x-requested-with")
    assert custom.credentials


@pytest.mark.parametrize(
    ("name", "value", "simple"),
    [
        ("accept", "application/json", True),
        ("accept", "text/(html)", False),
        ("accept-language", "en-US,en;q=0.5", True),
        ("content-language", "de<x>", False),
        ("content-type", "text/plain;charset=utf-8", True),
        ("content-type", "multipart/form-data; boundary=x", True),
        ("range", "bytes=0-99", True),
        ("range", "bytes=0-1,5-9", False),
        ("accept", "a" * 129, False),
    ],
)
def test_safelisted_request_headers(name, value, simple):
    request = cors.classify(
        "GET", [(b"sec-fetch-mode", b"cors"), (name.encode(), value.encode())]
    )
    assert request.preflight is not simple


def test_page_loads_workers_and_no_cors_fetches():
    link = cors.classify(
        "GET", headers(sec_fetch_mode="navigate", sec_fetch_dest="document")
    )
    assert link.document
    assert link.credentials
    assert not link.cors
    frame = cors.classify(
        "GET", headers(sec_fetch_mode="navigate", sec_fetch_dest="iframe")
    )
    assert frame.document
    image = cors.classify(
        "GET", headers(sec_fetch_mode="no-cors", sec_fetch_dest="image")
    )
    assert not image.document
    assert not image.opaque
    assert image.credentials
    opaque = cors.classify(
        "GET", headers(sec_fetch_mode="no-cors", sec_fetch_dest="empty")
    )
    assert opaque.opaque
    worker = cors.classify(
        "GET", headers(sec_fetch_mode="same-origin", sec_fetch_dest="worker")
    )
    assert worker.refused
    same_origin = cors.classify("GET", headers(sec_fetch_mode="same-origin"))
    assert same_origin.refused
    socket = cors.classify("GET", headers(sec_fetch_mode="websocket"))
    assert socket.credentials
    assert not socket.cors


def test_browsers_without_fetch_metadata():
    """Plain-HTTP previews: browsers send Fetch Metadata to secure origins only."""
    page = cors.classify("GET", headers(accept="text/html,application/xhtml+xml"))
    assert page.document
    form = cors.classify("POST", headers(accept="text/html"))
    assert form.document
    image = cors.classify("GET", headers(accept="image/avif,image/webp,*/*"))
    assert (image.mode, image.cors, image.credentials) == ("no-cors", False, True)
    declared = cors.classify(
        "GET", headers(accept="text/html", x_opencuria_cors="same-origin")
    )
    assert declared.cors
    assert not declared.credentials
    socket = cors.classify("GET", headers(accept="*/*"), websocket=True)
    assert (socket.mode, socket.cors) == ("websocket", False)


def test_the_bridge_declares_credentials_in_a_header_or_the_query():
    assert cors.declared_credentials(headers(x_opencuria_cors="include")) == "include"
    assert cors.declared_credentials([], "a=1&__opencuria_cors=include") == "include"
    assert cors.declared_credentials(headers(x_opencuria_cors="all")) is None
    assert cors.without_declaration("a=1&__opencuria_cors=include&b=2") == "a=1&b=2"
    event_source = cors.classify(
        "GET", headers(sec_fetch_mode="cors"), "__opencuria_cors=include"
    )
    assert event_source.credentials


@pytest.mark.parametrize(
    ("answer", "credentials", "reason"),
    [
        ({}, False, "No 'Access-Control-Allow-Origin' header is present"),
        ({"access_control_allow_origin": "*"}, False, None),
        ({"access_control_allow_origin": "*"}, True, "must not be the wildcard"),
        ({"access_control_allow_origin": PAGE}, False, None),
        ({"access_control_allow_origin": "http://localhost:3000"}, False, "not equal"),
        (
            {"access_control_allow_origin": f"{PAGE}, http://x"},
            False,
            "multiple values",
        ),
        ({"access_control_allow_origin": PAGE}, True, "must be 'true'"),
        (
            {
                "access_control_allow_origin": PAGE,
                "access_control_allow_credentials": "true",
            },
            True,
            None,
        ),
    ],
)
def test_answers_reach_the_page_only_when_the_port_allows_it(
    answer, credentials, reason
):
    blocked = cors.answer_blocked(headers(**answer), PAGE, credentials=credentials)
    if reason is None:
        assert blocked is None
    else:
        assert reason in (blocked or "")


def test_preflights_ask_and_check_like_a_browser():
    request = cors.classify(
        "PUT",
        headers(
            sec_fetch_mode="cors",
            content_type="application/json",
            x_token="t",
            user_agent="Chrome",
        ),
    )
    sent = dict(cors.preflight_headers(request, PAGE, headers(user_agent="Chrome")))
    assert sent[b"origin"] == PAGE.encode()
    assert sent[b"access-control-request-method"] == b"PUT"
    assert sent[b"access-control-request-headers"] == b"content-type,x-token"
    assert sent[b"user-agent"] == b"Chrome"
    assert b"cookie" not in sent

    allowed = cors.preflight_answer(
        204,
        headers(
            access_control_allow_origin=PAGE,
            access_control_allow_methods="GET, PUT",
            access_control_allow_headers="Content-Type, X-Token",
            access_control_max_age="600",
        ),
        PAGE,
        request,
    )
    assert isinstance(allowed, cors.PreflightAnswer)
    assert allowed.max_age == 600
    assert "HTTP ok status" in str(
        cors.preflight_answer(
            500, headers(access_control_allow_origin="*"), PAGE, request
        )
    )
    method = cors.preflight_answer(
        200,
        headers(access_control_allow_origin="*", access_control_allow_headers="*"),
        PAGE,
        request,
    )
    assert "Method PUT is not allowed" in str(method)
    header = cors.preflight_answer(
        200,
        headers(access_control_allow_origin="*", access_control_allow_methods="PUT"),
        PAGE,
        request,
    )
    assert "Request header field content-type is not allowed" in str(header)
    wildcard = cors.preflight_answer(
        200,
        headers(
            access_control_allow_origin="*",
            access_control_allow_methods="*",
            access_control_allow_headers="*",
            access_control_max_age="999999",
        ),
        PAGE,
        request,
    )
    assert isinstance(wildcard, cors.PreflightAnswer)
    assert wildcard.max_age == 7200


def test_wildcards_never_cover_credentials_or_authorization():
    request = cors.classify(
        "PATCH",
        headers(
            sec_fetch_mode="cors", authorization="Bearer x", x_opencuria_cors="include"
        ),
    )
    answer = cors.PreflightAnswer(
        methods=frozenset({"*"}), headers=frozenset({"*"}), credentials=True, max_age=5
    )
    assert "Method PATCH" in str(answer.covers(request))
    plain = cors.classify("GET", headers(sec_fetch_mode="cors", authorization="x"))
    star = cors.PreflightAnswer(frozenset(), frozenset({"*"}), False, 5)
    assert "authorization" in str(star.covers(plain))


def test_scripts_read_only_exposed_headers_and_cookies_need_credentials():
    answer = [
        (b"content-type", b"application/json"),
        (b"x-total-count", b"7"),
        (b"x-secret", b"s"),
        (b"etag", b'"1"'),
        (b"set-cookie", b"session=1"),
        (b"access-control-expose-headers", b"X-Total-Count"),
    ]
    names = [name for name, _ in cors.readable_headers(answer, credentials=False)]
    assert names == [
        b"content-type",
        b"x-total-count",
        b"etag",
        b"access-control-expose-headers",
    ]
    with_cookies = cors.readable_headers(answer, credentials=True)
    assert (b"set-cookie", b"session=1") in with_cookies
    everything = cors.readable_headers(
        [(b"x-secret", b"s"), (b"access-control-expose-headers", b"*")],
        credentials=False,
    )
    assert (b"x-secret", b"s") in everything


def test_preflight_answers_are_reused_for_their_max_age():
    now = [100.0]
    cache = cors.PreflightCache(size=2, clock=lambda: now[0])
    request = cors.classify("PUT", headers(sec_fetch_mode="cors"))
    answer = cors.PreflightAnswer(frozenset({"PUT"}), frozenset(), False, 10)
    assert not cache.allows(("a",), request)
    cache.store(("a",), answer)
    assert cache.allows(("a",), request)
    other = cors.classify("DELETE", headers(sec_fetch_mode="cors"))
    assert not cache.allows(("a",), other)
    credentialed = cors.classify(
        "PUT", headers(sec_fetch_mode="cors", x_opencuria_cors="include")
    )
    assert not cache.allows(("a",), credentialed)
    cache.store(("a",), answer)
    now[0] = 111.0
    assert not cache.allows(("a",), request)
    cache.store(("b",), answer)
    cache.store(("c",), answer)
    cache.store(("d",), answer)
    assert not cache.allows(("b",), request)
    cache.store(("e",), cors.PreflightAnswer(frozenset({"PUT"}), frozenset(), False, 0))
    assert not cache.allows(("e",), request)
