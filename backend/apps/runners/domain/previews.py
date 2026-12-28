"""Web previews of workspace processes: where they live and how hosts name them.

Previews are off unless ``PREVIEW_PORTS`` or ``PREVIEW_DOMAIN`` is set:

- ``PREVIEW_PORTS`` (``8100-8199``): each preview gets a port of the range on
  the host of ``PUBLIC_URL`` (installations without a domain). Pages on other
  ports of the same host are the same site.
- ``PREVIEW_DOMAIN`` (``preview.example.com``): each preview is the subdomain
  ``<key>.<domain>`` (wildcard DNS; the proxy in front gets each preview
  host's certificate on its first visit, usually the control plane's own: see
  ``services.infra.preview_hosts``). A domain on the web app's host (the host
  itself or below it) is the same site as the web app; any other domain is a
  usercontent site of its own.

Keys are random and never contain workspace or process names. In the domain
modes a preview also has port views, ``<key>-<port>.<domain>``: pages of
another port of the workspace on an origin of their own, as in the
workspace's browser (``http://localhost:<port>`` is another origin there).
"""

from __future__ import annotations

import functools
import re
import secrets
from dataclasses import dataclass
from enum import StrEnum
from urllib.parse import urlsplit

from django.conf import settings

#: Random preview keys: 16 lowercase letters and digits (80 bits).
_KEY_ALPHABET = "abcdefghijklmnopqrstuvwxyz234567"
KEY_LENGTH = 16
_KEY = re.compile(rf"^[{_KEY_ALPHABET}]{{{KEY_LENGTH}}}$")
_PORTS = re.compile(r"^(\d{1,5})(?:-(\d{1,5}))?$")
_VIEW = re.compile(rf"^([{_KEY_ALPHABET}]{{{KEY_LENGTH}}})-([1-9]\d{{0,4}})$")


class PreviewMode(StrEnum):
    """How previews are addressed; see the module docstring."""

    PORTS = "ports"
    DOMAIN = "domain"
    USERCONTENT = "usercontent"


@dataclass(frozen=True)
class PreviewRef:
    """What a request's host names: a preview key or a preview port."""

    key: str | None = None
    port: int | None = None
    #: The workspace port a port view shows; None for the process's pages.
    view: int | None = None


def parse_label(label: str) -> PreviewRef | None:
    """Return what a preview label names: ``<key>`` or ``<key>-<port>``."""
    if is_preview_key(label):
        return PreviewRef(key=label)
    match = _VIEW.match(label)
    if match is None or int(match[2]) > 65535:
        return None
    return PreviewRef(key=match[1], view=int(match[2]))


def preview_label(key: str, view: int | None) -> str:
    """Return the label of a preview (``<key>``) or a port view of it."""
    return key if view is None else f"{key}-{view}"


@dataclass(frozen=True)
class PreviewSettings:
    """The preview configuration of this installation."""

    mode: PreviewMode | None
    #: Scheme of previews and of the web app.
    scheme: str
    #: Host name of the web app (port mode previews use its ports).
    public_host: str
    #: ``host[:port]`` whose subdomains are previews (domain modes).
    domain: str = ""
    ports: range = range(0)

    @property
    def enabled(self) -> bool:
        """Whether previews are configured at all."""
        return self.mode is not None

    @property
    def secure(self) -> bool:
        """Whether previews are served over HTTPS."""
        return self.scheme == "https"

    @property
    def same_site(self) -> bool:
        """Whether previews share the web app's site (cookies, Origin checks)."""
        return self.mode in (PreviewMode.PORTS, PreviewMode.DOMAIN)

    @property
    def port_views(self) -> bool:
        """Whether previews have port views (hosts of their own per port)."""
        return self.mode in (PreviewMode.DOMAIN, PreviewMode.USERCONTENT)

    @property
    def certificate_per_host(self) -> bool:
        """Whether every preview host gets a certificate of its own."""
        return self.secure and self.port_views

    def host(self, key: str, port: int | None, view: int | None = None) -> str | None:
        """Return ``host[:port]`` of a preview or a port view of it.

        None without a port in port mode, and for port views in port mode.
        """
        if self.mode is PreviewMode.PORTS:
            if port is None or view is not None:
                return None
            name = (
                f"[{self.public_host}]" if ":" in self.public_host else self.public_host
            )
            return f"{name}:{port}"
        if self.mode is None:
            return None
        return f"{preview_label(key, view)}.{self.domain}"

    def origin(self, key: str, port: int | None, view: int | None = None) -> str | None:
        """Return the origin of a preview, e.g. ``https://<key>.<domain>``."""
        host = self.host(key, port, view)
        return None if host is None else f"{self.scheme}://{host}"

    def match(self, host: str) -> PreviewRef | None:
        """Return the preview a ``Host`` header names, else None."""
        host = host.strip().lower()
        if self.mode is PreviewMode.PORTS:
            name, _, port = host.rpartition(":")
            if name.strip("[]") != self.public_host or not port.isdigit():
                return None
            return PreviewRef(port=int(port)) if int(port) in self.ports else None
        if self.mode is None or not host.endswith(f".{self.domain}"):
            return None
        return parse_label(host[: -len(self.domain) - 1])

    def claims(self, host: str) -> bool:
        """Whether nothing but previews answers at a ``Host`` header.

        So does a preview port under any name: ``localhost:<port>`` is not
        OpenCuria's API or admin.
        """
        if self.match(host) is not None:
            return True
        _, colon, port = host.strip().rpartition(":")
        if self.mode is not PreviewMode.PORTS or not colon or not port.isdecimal():
            return False
        return int(port) in self.ports

    def match_name(self, name: str) -> PreviewRef | None:
        """Return the preview a certificate for host *name* would serve.

        Only domain modes have hosts of their own (port mode previews use the
        web app's certificate); *name* carries no port, ``PREVIEW_DOMAIN``
        may (development).
        """
        if self.mode not in (PreviewMode.DOMAIN, PreviewMode.USERCONTENT):
            return None
        suffix = f".{self.domain.rsplit(':', 1)[0]}"
        name = name.strip().lower().rstrip(".")
        return parse_label(name[: -len(suffix)]) if name.endswith(suffix) else None


def preview_url(
    config: PreviewSettings, key: str | None, port: int | None
) -> str | None:
    """Return the URL of a process's preview, or None without one."""
    origin = config.origin(key, port) if key else None
    return None if origin is None else f"{origin}/"


def new_preview_key() -> str:
    """Return a new random preview key."""
    return "".join(secrets.choice(_KEY_ALPHABET) for _ in range(KEY_LENGTH))


def is_preview_key(value: str) -> bool:
    """Whether *value* has the shape of a preview key."""
    return bool(_KEY.match(value))


def parse_ports(value: str) -> range:
    """Parse ``first-last`` (or one port) into a range of ports.

    Raises:
        ValueError: For other formats, ports outside 1-65535 or reversed ranges.
    """
    match = _PORTS.match(value.strip())
    if match is None:
        raise ValueError(f"PREVIEW_PORTS must look like 8100-8199, not {value!r}")
    first = int(match[1])
    last = int(match[2] or first)
    if not 1 <= first <= last <= 65535:
        raise ValueError(f"PREVIEW_PORTS {value!r} is not a valid port range")
    return range(first, last + 1)


@functools.lru_cache(maxsize=8)
def parse_preview_settings(public_url: str, domain: str, ports: str) -> PreviewSettings:
    """Return the preview configuration of these settings values.

    Raises:
        ValueError: When both or a malformed value are set.
    """
    parts = urlsplit(public_url)
    scheme = "https" if parts.scheme == "https" else "http"
    public_host = (parts.hostname or "").lower()
    domain = domain.strip().lower().rstrip(".")
    if domain and ports.strip():
        raise ValueError("Set PREVIEW_DOMAIN or PREVIEW_PORTS, not both")
    if ports.strip():
        return PreviewSettings(
            PreviewMode.PORTS, scheme, public_host, ports=parse_ports(ports)
        )
    if not domain:
        return PreviewSettings(None, scheme, public_host)
    name = domain.rsplit(":", 1)[0] if domain.count(":") == 1 else domain
    if not re.fullmatch(r"[a-z0-9.-]+(?::\d{1,5})?", domain) or not name:
        raise ValueError(f"PREVIEW_DOMAIN must be a host name, not {domain!r}")
    same_site = _below(name, public_host)
    if not same_site and scheme != "https":
        # Cookies of another site reach iframes only as SameSite=None; Secure.
        raise ValueError(
            "A PREVIEW_DOMAIN outside the host of PUBLIC_URL needs an https PUBLIC_URL"
        )
    mode = PreviewMode.DOMAIN if same_site else PreviewMode.USERCONTENT
    return PreviewSettings(mode, scheme, public_host, domain=domain)


def _below(name: str, host: str) -> bool:
    """Whether *name* and its subdomains share the site of the web app's *host*.

    Browsers group hosts by registrable domain: a single label (``localhost``)
    or an IP address has no subdomains on its site.
    """
    if "." not in host or host.replace(".", "").isdigit() or ":" in host:
        return False
    return name == host or name.endswith(f".{host}")


def preview_settings() -> PreviewSettings:
    """Return the preview configuration of the running installation."""
    return parse_preview_settings(
        settings.PUBLIC_URL, settings.PREVIEW_DOMAIN, settings.PREVIEW_PORTS
    )
