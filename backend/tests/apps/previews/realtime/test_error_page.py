"""The page of a preview that cannot be shown."""

from __future__ import annotations

from apps.gateway.proxy import GatewayError
from apps.previews.realtime.error_page import error_page


def test_a_page_that_may_work_soon_loads_itself_again() -> None:
    page = error_page(GatewayError(503, "Starting.", "busy", retry_after=3)).decode()

    assert '<meta http-equiv="refresh" content="3">' in page
    assert "<p>Starting.</p>" in page
    assert "<a " not in page


def test_a_final_refusal_stays_and_names_the_way_back() -> None:
    error = GatewayError(403, "<b>Expired</b>", "preview_ticket_invalid")

    page = error_page(error, 'https://oc.test/preview/a?path="/&b').decode()

    assert "refresh" not in page
    assert "<p>&lt;b&gt;Expired&lt;/b&gt;</p>" in page
    assert 'href="https://oc.test/preview/a?path=&quot;/&amp;b"' in page
