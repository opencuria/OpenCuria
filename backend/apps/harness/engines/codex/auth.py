"""Server-only Codex credentials resolved through the existing account ACL.

Codex runs inside the caller's workspace, so only the caller's own personal
account qualifies (see ``provider_accounts``). No credential material belongs
in engine_state, messages or task snapshots.
Execution uses the shared database-leased ChatGPT credential service before
login and for app-server refresh requests.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from apps.harness.provider_accounts.service import ProviderAccountService
from common.exceptions import AuthenticationError, NotFoundError

from .catalog import codex_provider


@dataclass(frozen=True)
class CodexAuthConfiguration:
    """Private resolved auth; safe identity fields plus repr-hidden secrets."""

    provider_id: str
    connection_id: uuid.UUID
    credentials: dict[str, Any] = field(repr=False)
    base_url: str = ""

    @property
    def secret_env(self) -> dict[str, str]:
        """OpenRouter uses an API key; ChatGPT uses ephemeral OAuth login data."""
        if self.provider_id == "openrouter":
            return {"OPENCURIA_CODEX_API_KEY": str(self.credentials["api_key"])}
        return {}

    @property
    def login_data(self) -> dict[str, str]:
        """Return material for account/login/start chatgptAuthTokens (server only)."""
        if self.provider_id != "chatgpt":
            return {}
        return {
            "type": "chatgptAuthTokens",
            "accessToken": str(self.credentials["access"]),
            "chatgptAccountId": str(self.credentials["account_id"]),
        }


#: Re-resolves the auth of a run once the provider rejected its tokens.
AuthRefresh = Callable[[], Awaitable[CodexAuthConfiguration]]


async def refresh_codex_auth(
    auth: CodexAuthConfiguration,
    callback: Callable[[], Awaitable[CodexAuthConfiguration]] | None,
    previous_account_id: Any,
) -> CodexAuthConfiguration:
    """Answer an app-server token refresh for exactly the bound ChatGPT account."""
    if previous_account_id and previous_account_id != auth.credentials.get(
        "account_id"
    ):
        raise RuntimeError("Codex authorization account mismatch")
    callback = callback or getattr(auth, "refresh", None)
    if auth.provider_id != "chatgpt" or callback is None:
        raise RuntimeError("Codex authorization refresh unavailable; reconnect account")
    fresh = await asyncio.wait_for(callback(), 9)
    if (
        fresh.provider_id != auth.provider_id
        or fresh.connection_id != auth.connection_id
    ):
        raise RuntimeError("Codex authorization identity changed")
    return fresh


def resolve_codex_auth(
    organization_id: uuid.UUID,
    user_id: int,
    account_ids: dict[str, str] | None,
    model: str,
) -> CodexAuthConfiguration:
    """Resolve current selection or an explicit immutable per-run account snapshot.

    An empty snapshot is fail-closed; it must never fall back to current selection.
    Execution refreshes ChatGPT via the shared credential service before login;
    this resolver does not exchange tokens or change the selected account.
    """
    if user_id is None:
        raise AuthenticationError("A user is required for Codex authorization")
    provider = codex_provider(model)
    service = ProviderAccountService()
    if account_ids is None:
        account = service.selected_accounts(organization_id, user_id).get(provider)
    else:
        account_id = account_ids.get(provider)
        if not account_id:
            raise AuthenticationError(f"No {provider} account selected for Codex")
        account = service.get_account(organization_id, user_id, account_id)
    if account is None or account.provider != provider:
        raise NotFoundError("ProviderAccount", provider)
    credentials = service.get_workspace_credentials(account, user_id)
    required = (
        ("access", "refresh", "account_id") if provider == "chatgpt" else ("api_key",)
    )
    if any(not credentials.get(key) for key in required):
        raise AuthenticationError(f"Reconnect your {provider} account to use Codex")
    return CodexAuthConfiguration(
        provider_id=provider,
        connection_id=account.id,
        credentials=dict(credentials),
        base_url=str((account.config or {}).get("base_url") or ""),
    )
