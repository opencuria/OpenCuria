"""Django app config for the process composition root."""

from __future__ import annotations

from django.apps import AppConfig

# Django loads the AppConfig by its dotted path (INSTALLED_APPS).
__all__ = ["CompositionConfig"]


class CompositionConfig(AppConfig):
    """Registers the process entry points that compose the bounded contexts.

    ``config`` wires the apps together (ASGI, URLs, execution worker); its
    management commands live here so no app imports the composition root.
    """

    name = "config"
    verbose_name = "Process composition"
