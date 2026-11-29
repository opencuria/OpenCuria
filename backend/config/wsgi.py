"""
WSGI config for opencuria backend.
"""

from __future__ import annotations

from django.core.wsgi import get_wsgi_application

from config.settings import select_settings_module

select_settings_module()

application = get_wsgi_application()
