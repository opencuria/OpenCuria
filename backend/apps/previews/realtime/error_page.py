"""The page a browser gets instead of a preview that cannot be shown."""

from __future__ import annotations

import html

from apps.gateway.proxy import GatewayError


def error_page(error: GatewayError, retry_url: str = "") -> bytes:
    """Return a small page that says what is wrong and retries later.

    *retry_url* is where the user opens the preview anew.
    """
    refresh = (
        f'<meta http-equiv="refresh" content="{error.retry_after}">'
        if error.retry_after
        else ""
    )
    link = (
        f'<p><a href="{html.escape(retry_url)}">Open the preview again</a></p>'
        if retry_url
        else ""
    )
    return (
        '<!doctype html><html><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"{refresh}<title>Preview</title><style>"
        "body{font:15px system-ui,sans-serif;margin:0;display:grid;"
        "place-items:center;min-height:100vh;color:#334155;background:#f8fafc}"
        "main{max-width:32rem;padding:2rem;text-align:center}"
        "</style></head><body><main>"
        f"<p>{html.escape(error.message)}</p>{link}"
        "</main></body></html>"
    ).encode()
