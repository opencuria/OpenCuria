"""Visit new preview hosts once, so that nobody waits for their certificate.

On HTTPS the proxy in front gets the certificate of a preview host on its first
visit (``on_demand_tls`` in the Caddyfile), which takes seconds. The control
plane makes that visit itself as soon as a process gets its preview key; whoever
opens the preview meanwhile only waits for the rest.

Certificate authorities limit how many certificates a domain gets (Let's
Encrypt: 50 in 7 days), and most previews of an agent are never opened. So only
``WARM_UPS`` hosts in ``PERIOD_SECONDS`` are visited ahead and the rest of the
allowance is left to real visits. A preview beyond that, or one whose visit
failed, gets its certificate when somebody opens it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable

import httpx
import structlog
from django.core.cache import cache
from redis.exceptions import RedisError

from apps.runners.domain.previews import PreviewSettings, preview_settings

logger = structlog.get_logger(__name__)

#: Hosts visited ahead in ``PERIOD_SECONDS``: half of Let's Encrypt's allowance.
WARM_UPS = 25
PERIOD_SECONDS = 7 * 24 * 60 * 60
#: Getting a certificate takes seconds; the proxy retries slow challenges.
VISIT_SECONDS = 60.0
#: The preview ingress answers this path itself, without a login.
_PATH = "/robots.txt"


def _claim_warm_up() -> bool:
    """Take one of the warm-ups of the current period, if any is left."""
    return any(
        cache.add(f"preview-warm-up:{slot}", value=True, timeout=PERIOD_SECONDS)
        for slot in range(WARM_UPS)
    )


class PreviewHosts:
    """First visits of new preview hosts, in the background."""

    def __init__(
        self,
        *,
        configuration: Callable[[], PreviewSettings] = preview_settings,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """Visit hosts of *configuration*, over *transport* instead of the network."""
        self._configuration = configuration
        self._transport = transport
        # The loop keeps only weak references to tasks.
        self._visits: set[asyncio.Task[None]] = set()

    def warm_up(self, key: str) -> None:
        """Visit the host of the new preview *key*; return without waiting."""
        config = self._configuration()
        origin = config.origin(key, None) if config.certificate_per_host else None
        if origin is None:
            return
        visit = asyncio.create_task(self._visit(origin), name="preview-warm-up")
        self._visits.add(visit)
        visit.add_done_callback(self._visits.discard)

    async def _visit(self, origin: str) -> None:
        """Make the first request to *origin*; its answer does not matter."""
        try:
            if not await asyncio.to_thread(_claim_warm_up):
                logger.info("preview_warm_up_skipped", limit=WARM_UPS)
                return
            async with (
                asyncio.timeout(VISIT_SECONDS),
                httpx.AsyncClient(
                    transport=self._transport,
                    timeout=VISIT_SECONDS,
                    follow_redirects=False,
                ) as client,
            ):
                answer = await client.head(origin + _PATH)
        except (httpx.HTTPError, RedisError, OSError) as exc:
            logger.info("preview_warm_up_failed", error_type=type(exc).__name__)
            return
        logger.debug("preview_warm_up_done", status=answer.status_code)
