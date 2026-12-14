"""What the preview ingress enforces on every request and response.

The workspace app knows nothing about OpenCuria: the ingress owns the login
cookie (and strips it and every other OpenCuria cookie before forwarding),
decides who may frame the preview, keeps search engines and referrers out
and adds the bridge script of the AI companion to HTML pages.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Iterable
from http.cookies import CookieError, SimpleCookie
from urllib.parse import quote

from django.conf import settings

from apps.runners.domain.previews import PreviewMode, PreviewSettings

#: Path prefix the ingress keeps for itself on every preview host.
OWN_PREFIX = "/__opencuria/"
AUTH_PATH = f"{OWN_PREFIX}auth"
BRIDGE_PATH = f"{OWN_PREFIX}bridge.js"
ROBOTS_PATH = "/robots.txt"
ROBOTS = b"User-agent: *\nDisallow: /\n"
#: Headers nobody can override: no indexing, no referrer leaks.
ENFORCED = (
    (b"x-robots-tag", b"noindex, nofollow, noarchive, nosnippet"),
    (b"referrer-policy", b"no-referrer"),
)
_REPLACED = frozenset({b"x-robots-tag", b"referrer-policy", b"x-frame-options"})
_CSP = frozenset({b"content-security-policy", b"content-security-policy-report-only"})
#: How far into an HTML page the ingress looks for ``<head>``.
_HEAD_SCAN_BYTES = 64 * 1024
_MAX_PATH = 2000


def cookie_name(config: PreviewSettings, port: int | None) -> str:
    """Return the login cookie's name for one preview.

    Cookies ignore ports: in port mode every preview of the host shares one
    cookie jar, so each port names its own cookie.
    """
    name = "opencuria_preview"
    if config.mode is PreviewMode.PORTS and port is not None:
        name = f"{name}_{port}"
    return f"__Host-{name}" if config.secure else name


def cookie_header(config: PreviewSettings, name: str, value: str, max_age: int) -> str:
    """Return the ``Set-Cookie`` value of a preview login.

    Host-only (no Domain) and HttpOnly. A preview on the web app's site gets
    SameSite=Lax; a usercontent preview is a third party inside the web app's
    iframe, so its cookie is SameSite=None and partitioned by the top site.
    """
    attributes = [f"{name}={value}", "Path=/", f"Max-Age={max_age}", "HttpOnly"]
    if config.same_site:
        attributes.append("SameSite=Lax")
    else:
        attributes += ["SameSite=None", "Partitioned"]
    if config.secure:
        attributes.append("Secure")
    return "; ".join(attributes)


def is_reserved_cookie(name: str, config: PreviewSettings) -> bool:
    """Whether a cookie belongs to OpenCuria and never reaches workspace apps.

    Preview logins are OpenCuria's on every preview host. In port mode the
    web app's own cookies (the desktop viewer, the admin session, MCP OAuth)
    reach every port of the shared host too; on other hosts they never come.
    """
    if name.startswith(("opencuria_preview", "__Host-opencuria_preview")):
        return True
    if config.mode is not PreviewMode.PORTS:
        return False
    web_app = {"desktop_auth", settings.SESSION_COOKIE_NAME, settings.CSRF_COOKIE_NAME}
    return name in web_app or name.startswith("mcp_oauth_")


def read_cookie(headers: Iterable[tuple[bytes, bytes]], name: str) -> str | None:
    """Return the value of the cookie *name* in the request, else None."""
    for header, value in headers:
        if header.lower() != b"cookie":
            continue
        jar: SimpleCookie = SimpleCookie()
        try:
            jar.load(value.decode("latin-1"))
        except CookieError:
            continue
        if name in jar:
            return jar[name].value
    return None


def strip_cookies(value: bytes, config: PreviewSettings) -> bytes | None:
    """Drop OpenCuria's cookies from a ``Cookie`` header; None when none stay."""
    kept = [
        pair.strip()
        for pair in value.decode("latin-1").split(";")
        if pair.strip()
        and not is_reserved_cookie(pair.split("=", 1)[0].strip(), config)
    ]
    return "; ".join(kept).encode("latin-1") if kept else None


def foreign_fetch(headers: Iterable[tuple[bytes, bytes]]) -> bool:
    """Whether another site or origin loads something of the preview.

    Subresources (images, scripts) another page embeds carry no ``Origin``;
    browsers name their initiator in ``Sec-Fetch-Site``. Navigations to the
    preview (links, the web app's iframe) stay allowed.
    """
    fields = {name.lower(): value for name, value in headers}
    site = fields.get(b"sec-fetch-site", b"").lower()
    mode = fields.get(b"sec-fetch-mode", b"").lower()
    return site in (b"same-site", b"cross-site") and mode != b"navigate"


def safe_path(value: str) -> str:
    r"""Return *value* as a path on the preview's own origin, else ``/``.

    Only ``/``-relative paths pass: no scheme, no ``//host`` or ``/\\host``
    (which browsers resolve to another host), no control characters.
    """
    if (
        not value.startswith("/")
        or value[1:2] in ("/", "\\")
        or len(value) > _MAX_PATH
        or any(ord(char) < 0x20 or ord(char) == 0x7F for char in value)
    ):
        return "/"
    return value


def login_url(key: str, path: str) -> str:
    """Return where the web app issues a fresh ticket for *path* of a preview."""
    return f"{settings.PUBLIC_URL}/preview/{key}?path={quote(safe_path(path), safe='')}"


def frame_ancestors(web_origin: str, *others: str) -> bytes:
    """Return the CSP that lets only the preview itself and the web app frame it.

    *others* frame it as well: a port view sits in its preview's pages.
    """
    sources = " ".join(dict.fromkeys(["'self'", web_origin, *others]))
    return f"frame-ancestors {sources}".encode()


def _without_frame_ancestors(policy: bytes) -> bytes:
    """Drop the app's ``frame-ancestors``: who embeds previews is ours to say."""
    directives = [
        directive.strip()
        for directive in policy.split(b";")
        if directive.strip()
        and not directive.strip().lower().startswith(b"frame-ancestors")
    ]
    return b"; ".join(directives)


def response_headers(
    headers: Iterable[tuple[bytes, bytes]],
    web_origin: str,
    config: PreviewSettings,
    *ancestors: str,
) -> list[tuple[bytes, bytes]]:
    """Return the app's response headers with the preview's rules applied."""
    out: list[tuple[bytes, bytes]] = []
    for name, value in headers:
        if name in _REPLACED:
            continue
        if name == b"set-cookie":
            cookie = value.split(b"=", 1)[0].decode("latin-1").strip()
            if is_reserved_cookie(cookie, config):
                continue
        kept = _without_frame_ancestors(value) if name in _CSP else value
        if kept:
            out.append((name, kept))
    out += [
        *ENFORCED,
        (b"content-security-policy", frame_ancestors(web_origin, *ancestors)),
    ]
    return out


def bridge_tag(port: int) -> bytes:
    """Return the script tag of the bridge for a page of workspace port *port*."""
    return (
        f'<script src="{BRIDGE_PATH}" data-opencuria-bridge '
        f'data-port="{port}"></script>'
    ).encode()


def inject_bridge(html: bytes, port: int) -> bytes:
    """Insert the bridge tag right after ``<head>`` (or ``<html>``/doctype)."""
    tag = bridge_tag(port)
    lower = html.lower()
    for marker in (b"<head", b"<html", b"<!doctype"):
        start = lower.find(marker)
        end = html.find(b">", start) if start != -1 else -1
        if end != -1:
            return html[: end + 1] + tag + html[end + 1 :]
    return tag + html


def bridge_into(port: int) -> Callable[[AsyncIterator[bytes]], AsyncIterator[bytes]]:
    """Return a body filter that inserts the bridge tag near a page's start.

    The first chunks are held back until ``<head>`` appeared or 64 KiB came;
    everything after streams unchanged.
    """

    async def inject(chunks: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
        held: bytes | None = b""
        async for chunk in chunks:
            if held is None:
                yield chunk
                continue
            held += chunk
            lower = held.lower()
            head = lower.find(b"<head")
            if (head != -1 and held.find(b">", head) != -1) or len(
                held
            ) > _HEAD_SCAN_BYTES:
                yield inject_bridge(held, port)
                held = None
        if held is not None:
            yield inject_bridge(held, port)

    return inject
