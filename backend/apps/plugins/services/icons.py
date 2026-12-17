"""Plugin icons: resolve, sanitize and store logos served from our own domain.

Clients never load icons from third parties (privacy, CSP, offline and
mobile installs). The backend fetches them while syncing the catalog or
importing a registry entry, keeps only safe SVG markup or re-encodes raster
images as PNG, and stores them by content hash.

Fallback chain (first hit wins): an override, the registry entry's icons,
`Simple Icons <https://simpleicons.org>`_ by slug (CC0), the website's
``apple-touch-icon`` or favicon; without any, clients draw a letter avatar.
"""

from __future__ import annotations

import hashlib
import io
import re
import xml.etree.ElementTree as ElementTree
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urljoin
from xml.parsers import expat

import structlog
from PIL import Image, UnidentifiedImageError
from typing_extensions import override

from apps.plugins.models import PluginIcon
from apps.plugins.repositories.icons import PluginIconRepository
from apps.plugins.services import egress
from apps.plugins.services.registry_servers import RegistryIcon, RegistryServer

log = structlog.get_logger(__name__)

SVG = "image/svg+xml"
PNG = "image/png"
#: Largest icon download and largest stored icon.
MAX_ICON_BYTES = 512 * 1024
MAX_STORED_BYTES = 128 * 1024
#: Edge of stored raster icons; larger ones are scaled down.
RASTER_EDGE = 256
#: Largest raster image decoded (guards against decompression bombs).
MAX_PIXELS = 4096 * 4096
#: Simple Icons in their brand color, then the package's monochrome copy (the
#: color CDN lags behind the package for some brands).
SIMPLE_ICONS_URLS = (
    "https://cdn.simpleicons.org/{slug}",
    "https://cdn.jsdelivr.net/npm/simple-icons/icons/{slug}.svg",
)
#: Relative to the API base URL; the endpoint is public and cacheable forever.
ICON_PATH = "/plugins/icons/{sha256}/"

#: The fetcher icons come through (tests pass a fake).
Fetch = Callable[[str], egress.EgressResponse]


class IconError(ValueError):
    """Image data is not a usable icon."""


@dataclass(frozen=True)
class IconData:
    """A sanitized icon and where it came from."""

    content_type: str
    data: bytes
    source: str

    @property
    def sha256(self) -> str:
        """Content hash, the icon's public identifier."""
        return hashlib.sha256(self.data).hexdigest()

    @property
    def extension(self) -> str:
        """File extension for the bundled copy."""
        return "svg" if self.content_type == SVG else "png"


def icon_url(sha256: str) -> str:
    """Return the icon's URL relative to the API base."""
    return ICON_PATH.format(sha256=sha256)


# ---------------------------------------------------------------------------
# Sanitizing
# ---------------------------------------------------------------------------

_SVG_NS = "http://www.w3.org/2000/svg"
_XLINK_NS = "http://www.w3.org/1999/xlink"
_ALLOWED_ELEMENTS = frozenset(
    {
        "svg",
        "g",
        "defs",
        "symbol",
        "use",
        "path",
        "circle",
        "ellipse",
        "rect",
        "line",
        "polyline",
        "polygon",
        "linearGradient",
        "radialGradient",
        "stop",
        "clipPath",
        "mask",
        "pattern",
        "title",
        "desc",
    }
)
_ALLOWED_ATTRIBUTES = frozenset(
    {
        "id",
        "d",
        "x",
        "y",
        "x1",
        "y1",
        "x2",
        "y2",
        "cx",
        "cy",
        "r",
        "rx",
        "ry",
        "fx",
        "fy",
        "width",
        "height",
        "points",
        "viewBox",
        "preserveAspectRatio",
        "version",
        "transform",
        "fill",
        "fill-rule",
        "fill-opacity",
        "stroke",
        "stroke-width",
        "stroke-linecap",
        "stroke-linejoin",
        "stroke-miterlimit",
        "stroke-dasharray",
        "stroke-dashoffset",
        "stroke-opacity",
        "opacity",
        "color",
        "display",
        "visibility",
        "clip-path",
        "clip-rule",
        "mask",
        "offset",
        "stop-color",
        "stop-opacity",
        "gradientUnits",
        "gradientTransform",
        "spreadMethod",
        "maskUnits",
        "maskContentUnits",
        "patternUnits",
        "patternContentUnits",
        "patternTransform",
        "shape-rendering",
        "vector-effect",
        "style",
        "href",
    }
)
#: Values that could load or run anything: only local ``url(#id)`` references.
_UNSAFE_VALUE = re.compile(
    r"url\s*\(\s*['\"]?\s*[^#'\"\s]|javascript:|expression\s*\(|@import|behavior\s*:"
    r"|data:",
    re.IGNORECASE,
)


def _local_name(tag: str) -> tuple[str, str]:
    """Split ``{namespace}name`` into its parts."""
    if tag.startswith("{"):
        namespace, _, name = tag[1:].partition("}")
        return namespace, name
    return "", tag


def _clean_attributes(element: ElementTree.Element) -> None:
    for key in list(element.attrib):
        namespace, name = _local_name(key)
        value = element.attrib.pop(key)
        if namespace not in {"", _XLINK_NS} or name not in _ALLOWED_ATTRIBUTES:
            continue
        if _UNSAFE_VALUE.search(value):
            continue
        if name == "href" and not value.startswith("#"):
            continue
        element.set("href" if name == "href" else key, value)


def _clean(element: ElementTree.Element) -> None:
    _clean_attributes(element)
    for child in list(element):
        namespace, name = _local_name(child.tag)
        if namespace != _SVG_NS or name not in _ALLOWED_ELEMENTS:
            element.remove(child)
            continue
        _clean(child)


#: expat's ``isfinal`` (positional only): the data is the whole document.
_WHOLE_DOCUMENT = True


def _qualified(name: str) -> str:
    """Turn expat's ``uri}local`` into ElementTree's ``{uri}local``."""
    return f"{{{name}" if "}" in name else name


def _refuse_dtd(*_: object) -> int:
    raise IconError("SVG documents with a DOCTYPE are not accepted")


def _parse(data: bytes) -> ElementTree.Element:
    """Parse with expat that refuses DTDs and entities (what defusedxml does)."""
    builder = ElementTree.TreeBuilder()
    parser = expat.ParserCreate(namespace_separator="}")
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)

    def start(name: str, attributes: dict[str, str]) -> None:
        builder.start(
            _qualified(name),
            {_qualified(key): value for key, value in attributes.items()},
        )

    def end(name: str) -> None:
        builder.end(_qualified(name))

    handlers: dict[str, Callable[..., object]] = {
        "StartDoctypeDeclHandler": _refuse_dtd,
        "EntityDeclHandler": _refuse_dtd,
        "ExternalEntityRefHandler": _refuse_dtd,
        "StartElementHandler": start,
        "EndElementHandler": end,
        "CharacterDataHandler": builder.data,
    }
    for event, handler in handlers.items():
        setattr(parser, event, handler)
    try:
        parser.Parse(data, _WHOLE_DOCUMENT)
    except expat.ExpatError:
        raise IconError("The SVG is not well-formed") from None
    return builder.close()


def sanitize_svg(data: bytes) -> bytes:
    """Return *data* with only drawing elements and attributes, or raise.

    No scripts, event handlers, styles sheets, foreign objects, external
    references or entities survive; a DOCTYPE is refused outright.
    """
    if len(data) > MAX_ICON_BYTES:
        raise IconError("The SVG is too large")
    root = _parse(data)
    if root.tag != f"{{{_SVG_NS}}}svg":
        raise IconError("The document is not an SVG image")
    _clean(root)
    if not len(root):
        raise IconError("The SVG draws nothing")
    ElementTree.register_namespace("", _SVG_NS)
    ElementTree.register_namespace("xlink", _XLINK_NS)
    cleaned = ElementTree.tostring(root, encoding="utf-8", xml_declaration=False)
    if len(cleaned) > MAX_STORED_BYTES:
        raise IconError("The SVG is too large")
    return cleaned


def normalize_raster(data: bytes) -> bytes:
    """Decode a raster image and re-encode it as a PNG of at most 256 px."""
    if len(data) > MAX_ICON_BYTES:
        raise IconError("The image is too large")
    try:
        with Image.open(io.BytesIO(data)) as probe:
            if probe.format not in {"PNG", "JPEG", "WEBP", "ICO", "GIF"}:
                raise IconError("Unsupported image format")
            width, height = probe.size
            if width * height > MAX_PIXELS or not width or not height:
                raise IconError("The image is too large")
            probe.verify()
        with Image.open(io.BytesIO(data)) as image:
            image.load()
            rgba = image.convert("RGBA")
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as exc:
        if isinstance(exc, IconError):
            raise
        raise IconError("The image could not be read") from None
    rgba.thumbnail((RASTER_EDGE, RASTER_EDGE))
    out = io.BytesIO()
    rgba.save(out, format="PNG", optimize=True)
    return out.getvalue()


def icon_from_bytes(data: bytes, content_type: str, *, source: str) -> IconData:
    """Sanitize downloaded or bundled icon bytes into an :class:`IconData`."""
    looks_svg = content_type == SVG or data.lstrip()[:5].lower() in {b"<svg ", b"<?xml"}
    if looks_svg:
        return IconData(SVG, sanitize_svg(data), source)
    return IconData(PNG, normalize_raster(data), source)


# ---------------------------------------------------------------------------
# Resolving
# ---------------------------------------------------------------------------


def _download(url: str) -> egress.EgressResponse:
    return egress.get(url, max_bytes=MAX_ICON_BYTES)


def _fetched_icon(fetch: Fetch, url: str, *, source: str) -> IconData | None:
    """Download and sanitize one candidate; failures move on to the next."""
    try:
        response = fetch(url)
        if response.status != 200 or not response.body:
            return None
        return icon_from_bytes(response.body, response.content_type, source=source)
    except (egress.PublicFetchError, IconError) as exc:
        log.info(
            "plugin_icon_candidate_skipped",
            source=source,
            error_type=type(exc).__name__,
        )
        return None


def _largest_edge(icon: RegistryIcon) -> int:
    edges = [0]
    for size in icon.sizes:
        if size == "any":
            edges.append(10_000)
        elif match := re.fullmatch(r"(\d+)x\d+", size):
            edges.append(int(match.group(1)))
    return max(edges)


def _registry_candidates(icons: tuple[RegistryIcon, ...]) -> list[RegistryIcon]:
    """Light (or theme-less) icons first, SVG before raster, larger first."""
    return sorted(
        icons,
        key=lambda icon: (
            icon.theme == "dark",
            icon.mime_type != SVG,
            -_largest_edge(icon),
        ),
    )


def simple_icons_slug(title: str) -> str:
    """Return the Simple Icons slug of a brand title (``GitHub`` → ``github``)."""
    return re.sub(r"[^a-z0-9]", "", title.lower().replace("+", "plus"))


class _IconLinks(HTMLParser):
    """Collects ``<link rel="…icon…" href>`` candidates of a page."""

    def __init__(self) -> None:
        super().__init__()
        self.links: list[tuple[int, str]] = []

    @override
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "link":
            return
        values = {key.lower(): value or "" for key, value in attrs}
        rel = values.get("rel", "").lower().split()
        href = values.get("href", "")
        if not href or not ({"icon", "apple-touch-icon"} & set(rel)):
            return
        sizes = re.findall(r"(\d+)x\d+", values.get("sizes", ""))
        edge = max((int(size) for size in sizes), default=0)
        rank = 1000 + edge if "apple-touch-icon" in rel else edge
        if values.get("type", "").lower() == SVG:
            rank += 500
        self.links.append((rank, href))


def _site_candidates(fetch: Fetch, site: str) -> Iterator[str]:
    """Icon URLs a website names, best first, then the conventional paths."""
    try:
        page = fetch(site)
    except egress.PublicFetchError:
        page = None
    if page is not None and page.status == 200 and "html" in page.content_type:
        parser = _IconLinks()
        parser.feed(page.body[:MAX_ICON_BYTES].decode("utf-8", "replace"))
        for _, href in sorted(parser.links, reverse=True):
            url = urljoin(page.url, href)
            if url.startswith("https://"):
                yield url
    yield urljoin(site, "/apple-touch-icon.png")
    yield urljoin(site, "/favicon.ico")


def resolve_icon(
    server: RegistryServer,
    *,
    simple_icon: str = "",
    fetch: Fetch = _download,
) -> IconData | None:
    """Return the first usable icon of the fallback chain (overrides excluded).

    *simple_icon* is the Simple Icons slug; empty derives it from the title.
    """
    for icon in _registry_candidates(server.icons):
        found = _fetched_icon(fetch, icon.src, source="registry")
        if found is not None:
            return found
    slug = simple_icon or simple_icons_slug(server.display_title)
    for template in SIMPLE_ICONS_URLS if slug else ():
        found = _fetched_icon(
            fetch, template.format(slug=slug), source=f"simple-icons:{slug}"
        )
        if found is not None:
            return found
    site = server.website_url or (
        f"https://{server.namespace_domain}" if server.namespace_domain else ""
    )
    if site:
        for url in _site_candidates(fetch, site):
            found = _fetched_icon(fetch, url, source="website")
            if found is not None:
                return found
    return None


def store_icon(icon: IconData) -> PluginIcon:
    """Store a sanitized icon once per content hash."""
    return PluginIconRepository.store(
        sha256=icon.sha256, content_type=icon.content_type, data=icon.data
    )


def stored_icon(sha256: str) -> PluginIcon | None:
    """Return the stored icon with this content hash, if any."""
    return PluginIconRepository.get(sha256.lower())
