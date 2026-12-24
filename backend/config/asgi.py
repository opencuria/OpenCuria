"""ASGI entry point of the backend: settings first, then the routing.

Uvicorn serves ``config.asgi:application`` (``entrypoint.sh``); the router
lives in ``config.routing``, whose imports need a configured Django.
"""

from __future__ import annotations

import gc
from importlib import import_module

import django
from django.conf import settings

from config.settings import select_settings_module

select_settings_module()
django.setup()

from config.routing import application  # noqa: E402 -- after django.setup()

__all__ = ["application"]

# Django would load the URL configuration inside the first request.
import_module(settings.ROOT_URLCONF)

# Every full garbage collection stops all requests and sockets while it walks each
# tracked object. The modules, schemas and routes loaded above never become
# garbage, so leave them out of it.
gc.collect()
gc.freeze()
