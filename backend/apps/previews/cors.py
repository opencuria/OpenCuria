"""The browser's cross-origin rules between the app ports of a preview.

In the workspace, a page on ``http://localhost:5173`` and an API on
``http://localhost:8000`` are two origins: the browser sends ``Origin``,
preflights requests that are not simple, withholds answers the API does not
allow and sends cookies only when the request includes credentials. In a
preview every port of the workspace lives under the preview's one origin
(``/__opencuria/port/<port>/…``), so the browser sees same-origin requests;
the ingress plays the browser's part instead. A preview then works exactly
when the app works in the workspace, and fails the same way, while scripts
of the page cannot read what the browser would keep from them.

The preview's bridge tells how the page asked (credentials) in
:data:`CORS_HEADER` (:data:`CORS_QUERY` for ``EventSource``); everything
else comes from the request itself. Declaring credentials only makes the
checks stricter, so a script that forges the value gains nothing.
"""

from __future__ import annotations

import re
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable
from dataclasses import dataclass

#: Request header of the bridge: the page's credentials mode for this request.
CORS_HEADER = b"x-opencuria-cors"
#: The same as a query parameter (``EventSource`` cannot send headers).
CORS_QUERY = "__opencuria_cors"
_CREDENTIALS = frozenset({"omit", "same-origin", "include"})
_SIMPLE_METHODS = frozenset({"GET", "HEAD", "POST"})
#: Headers the browser (or a proxy in front) sets; scripts cannot.
_BROWSER = frozenset(
    {
        b"accept-charset",
        b"accept-encoding",
        b"access-control-request-headers",
        b"access-control-request-method",
        b"cache-control",
        b"connection",
        b"content-length",
        b"cookie",
        b"cookie2",
        b"date",
        b"device-memory",
        b"dnt",
        b"downlink",
        b"dpr",
        b"ect",
        b"expect",
        b"forwarded",
        b"host",
        b"if-match",
        b"if-modified-since",
        b"if-none-match",
        b"if-range",
        b"if-unmodified-since",
        b"keep-alive",
        b"origin",
        b"pragma",
        b"priority",
        b"purpose",
        b"referer",
        b"rtt",
        b"save-data",
        b"te",
        b"trailer",
        b"transfer-encoding",
        b"upgrade",
        b"upgrade-insecure-requests",
        b"user-agent",
        b"via",
        b"viewport-width",
        b"width",
        b"x-client-data",
        b"x-forwarded-for",
        b"x-forwarded-host",
        b"x-forwarded-prefix",
        b"x-forwarded-proto",
        b"x-real-ip",
        CORS_HEADER,
    }
)
_BROWSER_PREFIXES = (b"sec-", b"proxy-")
_SIMPLE_TYPES = frozenset(
    {"application/x-www-form-urlencoded", "multipart/form-data", "text/plain"}
)
_UNSAFE = frozenset(b'"():<>?@[\\]{}\x7f') | frozenset(range(0x20)) - {0x09}
_LANGUAGE = re.compile(rb"^[0-9A-Za-z *,\-.;=]*$")
_RANGE = re.compile(rb"^bytes=\d+-\d*$")
#: Response headers a script may always read (CORS-safelisted).
_SAFELISTED_RESPONSE = frozenset(
    {
        b"cache-control",
        b"content-language",
        b"content-length",
        b"content-type",
        b"expires",
        b"last-modified",
        b"pragma",
    }
)
#: Response headers the browser itself needs (caching, decoding, redirects).
_MECHANICS = frozenset(
    {
        b"age",
        b"content-encoding",
        b"date",
        b"etag",
        b"location",
        b"vary",
        b"x-accel-buffering",
    }
)
#: Destinations that load a document (``Sec-Fetch-Dest``).
_DOCUMENTS = frozenset({"document", "iframe", "frame", "embed", "object"})
#: Destinations that must be same-origin in browsers (workers).
_SAME_ORIGIN_ONLY = frozenset(
    {"worker", "sharedworker", "serviceworker", "paintworklet", "audioworklet"}
)
#: Preflight answers are reused this long by default, at most this long.
_PREFLIGHT_DEFAULT_SECONDS = 5
_PREFLIGHT_MAX_SECONDS = 7200


def _fields(headers: Iterable[tuple[bytes, bytes]]) -> dict[bytes, bytes]:
    out: dict[bytes, bytes] = {}
    for name, value in headers:
        lower = name.lower()
        out[lower] = out[lower] + b", " + value if lower in out else value
    return out


def declared_credentials(
    headers: Iterable[tuple[bytes, bytes]], query: str = ""
) -> str | None:
    """Return the credentials mode the bridge declared for a request, if any."""
    value = _fields(headers).get(CORS_HEADER, b"").decode("latin-1").strip()
    if not value:
        prefix = f"{CORS_QUERY}="
        value = next(
            (
                part[len(prefix) :]
                for part in query.split("&")
                if part.startswith(prefix)
            ),
            "",
        )
    return value if value in _CREDENTIALS else None


def without_declaration(query: str) -> str:
    """Return *query* without the bridge's :data:`CORS_QUERY` parameter."""
    prefix = f"{CORS_QUERY}="
    return "&".join(p for p in query.split("&") if p and not p.startswith(prefix))


def _safelisted(name: bytes, value: bytes) -> bool:
    """Whether a request header is CORS-safelisted (no preflight for it)."""
    if len(value) > 128 and name != b"content-type":
        return False
    if name == b"accept":
        return not any(byte in _UNSAFE for byte in value)
    if name in (b"accept-language", b"content-language"):
        return bool(_LANGUAGE.match(value))
    if name == b"content-type":
        essence = value.split(b";", 1)[0].strip().lower().decode("latin-1")
        return essence in _SIMPLE_TYPES and not any(byte in _UNSAFE for byte in value)
    if name == b"range":
        return bool(_RANGE.match(value.strip()))
    return False


def _author_headers(headers: Iterable[tuple[bytes, bytes]]) -> tuple[str, ...]:
    """Return the names of headers a script set that a preflight must allow."""
    names = {
        name.decode("latin-1")
        for name, value in _fields(headers).items()
        if name not in _BROWSER
        and not name.startswith(_BROWSER_PREFIXES)
        and not _safelisted(name, value)
    }
    return tuple(sorted(names))


@dataclass(frozen=True)
class CrossRequest:
    """How a page asked for something of another port, as a browser sees it."""

    #: ``Sec-Fetch-Mode``: cors, no-cors, navigate, same-origin or websocket.
    mode: str
    #: ``Sec-Fetch-Dest`` ("" when unknown).
    dest: str
    method: str
    #: Whether the app's cookies go along (and its answer may set some).
    credentials: bool
    #: Headers a script set that are not safelisted (lowercase, sorted).
    author_headers: tuple[str, ...]

    @property
    def document(self) -> bool:
        """Whether the request loads a page (a link, a form, an iframe)."""
        return self.mode == "navigate" or self.dest in _DOCUMENTS

    @property
    def refused(self) -> bool:
        """Whether a browser never sends this across origins (workers, ...)."""
        return self.mode == "same-origin" or self.dest in _SAME_ORIGIN_ONLY

    @property
    def cors(self) -> bool:
        """Whether the answer is the page's to read only if the port allows it."""
        return self.mode == "cors"

    @property
    def opaque(self) -> bool:
        """Whether the page gets nothing of the answer (``fetch`` in no-cors mode)."""
        return self.mode == "no-cors" and self.dest == "empty"

    @property
    def preflight(self) -> bool:
        """Whether a browser asks the port first (``OPTIONS``)."""
        return self.cors and (
            self.method not in _SIMPLE_METHODS or bool(self.author_headers)
        )


def classify(
    method: str,
    headers: Iterable[tuple[bytes, bytes]],
    query: str = "",
    *,
    websocket: bool = False,
) -> CrossRequest:
    """Return how a browser would treat this request to another port.

    Browsers send Fetch Metadata (``Sec-Fetch-*``) only to secure origins.
    Without it (plain-HTTP previews, old browsers) the bridge's declaration
    marks the page's requests; page loads ask for HTML and everything else
    counts as a subresource (images, scripts), so scripts that bypass the
    bridge are not held to CORS there.
    """
    fields = _fields(headers)
    declared = declared_credentials(headers, query)
    mode = fields.get(b"sec-fetch-mode", b"").decode("latin-1").strip().lower()
    if websocket:
        mode = "websocket"
    elif not mode:
        html = b"text/html" in fields.get(b"accept", b"")
        mode = "cors" if declared else "navigate" if html else "no-cors"
    dest = fields.get(b"sec-fetch-dest", b"").decode("latin-1").strip().lower()
    credentials = declared == "include" if mode == "cors" else True
    return CrossRequest(
        mode=mode,
        dest=dest,
        method=method.upper(),
        credentials=credentials,
        author_headers=_author_headers(headers) if mode == "cors" else (),
    )


def preflight_headers(
    request: CrossRequest,
    origin: str,
    headers: Iterable[tuple[bytes, bytes]],
) -> list[tuple[bytes, bytes]]:
    """Return the headers of the ``OPTIONS`` request a browser would send."""
    fields = _fields(headers)
    out = [
        (b"accept", b"*/*"),
        (b"origin", origin.encode()),
        (b"access-control-request-method", request.method.encode()),
        (b"sec-fetch-mode", b"cors"),
        (b"sec-fetch-site", b"same-site"),
        (b"sec-fetch-dest", b"empty"),
    ]
    if request.author_headers:
        names = ",".join(request.author_headers).encode()
        out.append((b"access-control-request-headers", names))
    out.extend(
        (name, fields[name])
        for name in (b"user-agent", b"accept-language")
        if name in fields
    )
    return out


def _list(value: bytes) -> set[str]:
    return {
        part.strip().decode("latin-1") for part in value.split(b",") if part.strip()
    }


def answer_blocked(
    headers: Iterable[tuple[bytes, bytes]], origin: str, *, credentials: bool
) -> str | None:
    """Return why a browser keeps an answer from the page, else None."""
    fields = _fields(headers)
    allowed = fields.get(b"access-control-allow-origin")
    if allowed is None:
        return (
            "No 'Access-Control-Allow-Origin' header is present on the "
            "requested resource."
        )
    value = allowed.decode("latin-1").strip()
    if "," in value:
        return (
            "The 'Access-Control-Allow-Origin' header contains multiple values "
            f"'{value}', but only one is allowed."
        )
    if value == "*" and credentials:
        return (
            "The value of the 'Access-Control-Allow-Origin' header in the "
            "response must not be the wildcard '*' when the request's "
            "credentials mode is 'include'."
        )
    if value not in ("*", origin):
        return (
            f"The 'Access-Control-Allow-Origin' header has a value '{value}' "
            "that is not equal to the supplied origin."
        )
    allow_credentials = fields.get(b"access-control-allow-credentials", b"")
    if credentials and allow_credentials.strip() != b"true":
        return (
            "The value of the 'Access-Control-Allow-Credentials' header in the "
            f"response is '{allow_credentials.decode('latin-1')}' which must be "
            "'true' when the request's credentials mode is 'include'."
        )
    return None


@dataclass(frozen=True)
class PreflightAnswer:
    """What a port allowed in its answer to a preflight."""

    methods: frozenset[str]
    headers: frozenset[str]
    credentials: bool
    #: Seconds a browser keeps the answer.
    max_age: int

    def covers(self, request: CrossRequest) -> str | None:
        """Return why *request* is not allowed by this answer, else None."""
        wildcard = not request.credentials
        method_ok = (
            request.method in _SIMPLE_METHODS
            or request.method in self.methods
            or (wildcard and "*" in self.methods)
        )
        if not method_ok:
            return (
                f"Method {request.method} is not allowed by "
                "Access-Control-Allow-Methods in preflight response."
            )
        for name in request.author_headers:
            star = wildcard and "*" in self.headers and name != "authorization"
            if name not in self.headers and not star:
                return (
                    f"Request header field {name} is not allowed by "
                    "Access-Control-Allow-Headers in preflight response."
                )
        return None


def preflight_answer(
    status: int,
    headers: Iterable[tuple[bytes, bytes]],
    origin: str,
    request: CrossRequest,
) -> PreflightAnswer | str:
    """Return what a preflight answer allows, or why it fails."""
    prefix = "Response to preflight request doesn't pass access control check: "
    if not 200 <= status < 300:
        return prefix + "It does not have HTTP ok status."
    blocked = answer_blocked(headers, origin, credentials=request.credentials)
    if blocked is not None:
        return prefix + blocked
    fields = _fields(headers)
    age = fields.get(b"access-control-max-age", b"").strip()
    max_age = int(age) if age.isdigit() else _PREFLIGHT_DEFAULT_SECONDS
    answer = PreflightAnswer(
        methods=frozenset(
            m.upper() for m in _list(fields.get(b"access-control-allow-methods", b""))
        ),
        headers=frozenset(
            h.lower() for h in _list(fields.get(b"access-control-allow-headers", b""))
        ),
        credentials=request.credentials,
        max_age=max(0, min(max_age, _PREFLIGHT_MAX_SECONDS)),
    )
    return answer.covers(request) or answer


def readable_headers(
    headers: Iterable[tuple[bytes, bytes]], *, credentials: bool
) -> list[tuple[bytes, bytes]]:
    """Return the answer's headers a page on another origin gets to see.

    Scripts read only safelisted and exposed headers; the browser keeps what
    it needs itself (caching, decoding, redirects) and stores cookies only
    for requests with credentials.
    """
    pairs = list(headers)
    exposed = {
        name.lower().encode("latin-1")
        for name in _list(_fields(pairs).get(b"access-control-expose-headers", b""))
    }
    everything = b"*" in exposed and not credentials
    out: list[tuple[bytes, bytes]] = []
    for name, value in pairs:
        if name == b"set-cookie":
            if credentials:
                out.append((name, value))
            continue
        if (
            everything
            or name in exposed
            or name in _SAFELISTED_RESPONSE
            or name in _MECHANICS
            or name.startswith(b"access-control-")
        ):
            out.append((name, value))
    return out


class PreflightCache:
    """Preflight answers a browser would reuse, per port, origin and URL."""

    def __init__(
        self, size: int = 1000, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._size = size
        self._clock = clock
        self._entries: OrderedDict[tuple[object, ...], tuple[PreflightAnswer, float]]
        self._entries = OrderedDict()

    def allows(self, key: tuple[object, ...], request: CrossRequest) -> bool:
        """Whether a cached answer for *key* allows *request*."""
        entry = self._entries.get(key)
        if entry is None:
            return False
        answer, expires = entry
        if expires <= self._clock() or answer.credentials != request.credentials:
            self._entries.pop(key, None)
            return False
        return answer.covers(request) is None

    def store(self, key: tuple[object, ...], answer: PreflightAnswer) -> None:
        """Keep *answer* as long as it allows (oldest entries go first)."""
        if answer.max_age <= 0:
            return
        self._entries[key] = (answer, self._clock() + answer.max_age)
        self._entries.move_to_end(key)
        while len(self._entries) > self._size:
            self._entries.popitem(last=False)
