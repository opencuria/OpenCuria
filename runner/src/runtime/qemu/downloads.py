"""HTTPS downloads of pinned public images and installers.

The runner's one owner of ``urllib.request``. Its opener speaks HTTPS only
(proxies from the environment, redirects that stay on HTTPS); ``file:``,
``ftp:``, ``data:`` and plain ``http:`` URLs are refused, so a changed URL
can never read host files. Callers verify size and digest of what arrives.
"""

from __future__ import annotations

import shutil
import urllib.request
from typing import BinaryIO

#: Bytes copied per read from the response into the destination.
_CHUNK = 4 * 1024 * 1024


def _https_opener() -> urllib.request.OpenerDirector:
    """Return an opener whose only URL handler is HTTPS."""
    opener = urllib.request.OpenerDirector()
    for handler in (
        urllib.request.ProxyHandler(),
        urllib.request.UnknownHandler(),
        urllib.request.HTTPSHandler(),
        urllib.request.HTTPDefaultErrorHandler(),
        urllib.request.HTTPRedirectHandler(),
        urllib.request.HTTPErrorProcessor(),
    ):
        opener.add_handler(handler)
    return opener


def download(url: str, destination: BinaryIO, *, timeout: float) -> None:
    """Copy the body of the HTTPS resource *url* into *destination* (blocking).

    Raises ``ValueError`` for other schemes and ``urllib.error.URLError`` (an
    ``OSError``) when the transfer fails.
    """
    if not url.startswith("https://"):
        raise ValueError("Downloads use HTTPS only")
    with _https_opener().open(url, timeout=timeout) as response:
        shutil.copyfileobj(response, destination, length=_CHUNK)
