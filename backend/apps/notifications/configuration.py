"""Where mobile pushes go (PUSH_PROXY_URL) and as which server identity.

Mobile push leaves this server only through the push proxy; the backend holds
no provider credentials. Startup fails on an invalid URL (``apps.ready``).
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from urllib.parse import SplitResult, urlsplit

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from .vapid import ServerIdentity, derive_identity

_LOOPBACK = {"localhost", "127.0.0.1", "::1"}
_DEFAULT_PORTS = {"https": 443, "http": 80}


@dataclass(frozen=True)
class PushSettings:
    """Where pushes go; ``proxy_url`` None turns mobile push off."""

    proxy_url: str | None
    identity: ServerIdentity

    @property
    def enabled(self) -> bool:
        """Whether devices may register and deliveries may leave."""
        return self.proxy_url is not None

    @property
    def audience(self) -> str:
        """The proxy origin VAPID tokens are issued for."""
        return self.proxy_url or ""

    def capabilities(self) -> dict[str, str | None]:
        """Return what the app needs to register with this server's proxy."""
        return {
            "proxy_url": self.proxy_url,
            "server_key": self.identity.public_key if self.enabled else None,
        }


def get_push_settings() -> PushSettings:
    """Validate the proxy URL and derive the identity once per process."""
    return _load(settings.PUSH_PROXY_URL, settings.SECRET_KEY)


@lru_cache(maxsize=4)
def _load(proxy_url: str, secret_key: str) -> PushSettings:
    return PushSettings(
        proxy_url=normalize_proxy_url(proxy_url), identity=derive_identity(secret_key)
    )


def normalize_proxy_url(value: str) -> str | None:
    """Return the proxy origin as the proxy compares VAPID audiences.

    Lower case and without a default port, like the proxy normalizes its own
    PUSH_PROXY_PUBLIC_URL (see the parity test). Plain http is accepted for
    loopback development proxies only; empty turns mobile push off.
    """
    value = value.strip().rstrip("/")
    if not value:
        return None
    parts = urlsplit(value)
    try:
        port = parts.port
    except ValueError:
        port = -1
    if port == -1 or not parts.hostname or not _is_origin(parts):
        raise ImproperlyConfigured(
            "PUSH_PROXY_URL must be the push proxy's https:// origin, "
            "e.g. https://push.opencuria.dev, or empty to turn mobile push off"
        )
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    if port is not None and port != _DEFAULT_PORTS[parts.scheme]:
        host += f":{port}"
    return f"{parts.scheme}://{host}"


def _is_origin(parts: SplitResult) -> bool:
    """Whether a URL is a bare https origin (plain http on loopback only)."""
    if parts.scheme not in _DEFAULT_PORTS:
        return False
    if parts.scheme == "http" and parts.hostname not in _LOOPBACK:
        return False
    return not (parts.path or parts.query or parts.fragment or "@" in parts.netloc)
