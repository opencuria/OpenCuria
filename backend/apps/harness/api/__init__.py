"""Harness REST adapters for sessions, conversations and organization settings.

Thin Ninja routers: validate input, resolve organization and owner scoping via
the runners ``RunnerService``, delegate to harness services and format
responses. No business logic here.

API key permissions (see ``APIKeyPermission``):

- ``harness:read`` — list/get sessions, messages/parts, todos, provider config
- ``harness:run`` — create sessions, send follow-up prompts, abort,
  switch session mode, rename/delete sessions, save/delete provider config
- ``harness:permissions`` — resolve permission and question requests

Provider-account management and ChatGPT OAuth use ``harness:providers`` in
:mod:`apps.harness.provider_accounts.api`.
"""
