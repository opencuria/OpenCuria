"""ASGI entry point of the backend: settings first, then the routing.

Uvicorn serves ``config.asgi:application`` (``entrypoint.sh``); the router
lives in ``config.routing``, whose imports need a configured Django.
"""

from __future__ import annotations

import django

from config.settings import select_settings_module

select_settings_module()
django.setup()

from config.routing import application  # noqa: E402 -- after django.setup()

__all__ = ["application"]
