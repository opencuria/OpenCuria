"""Run the proxy: `python -m push_proxy` (behind a TLS reverse proxy)."""

from __future__ import annotations

import logging
import os

import structlog
import uvicorn

from push_proxy.app import create_app_from_env


def main() -> None:
    """Serve on PORT; the app reads X-Forwarded-For from FORWARDED_ALLOW_IPS only."""
    level = getattr(logging, os.environ.get("LOG_LEVEL", "INFO").upper(), logging.INFO)
    logging.basicConfig(level=level, format="%(message)s")
    # Provider URLs contain device tokens: never log HTTP client internals.
    for name in ("httpx", "httpcore", "hpack", "h2"):
        logging.getLogger(name).setLevel(logging.WARNING)
    structlog.configure(
        processors=[
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(level),
    )
    uvicorn.run(
        create_app_from_env,
        factory=True,
        host=os.environ.get("HOST", "0.0.0.0"),
        port=int(os.environ.get("PORT", "8080")),
        # Uvicorn would take the first X-Forwarded-For entry from trusted
        # peers, which the client chooses; the app takes the last one.
        proxy_headers=False,
        # Excess connections get 503 instead of exhausting memory.
        limit_concurrency=1000,
        access_log=False,
        server_header=False,
        log_level=logging.getLevelName(level).lower(),
    )


if __name__ == "__main__":
    main()
