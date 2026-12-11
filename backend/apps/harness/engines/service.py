"""Engine discovery/model business logic for REST and admission."""

from __future__ import annotations

import uuid
from dataclasses import replace
from typing import Any, TypedDict, Unpack

from apps.harness.provider_accounts.catalog import list_merged_provider_models
from apps.harness.provider_accounts.service import ProviderAccountService
from apps.harness.providers.base import ProviderError
from apps.harness.providers.models_catalog import ProviderModel
from common.exceptions import NotFoundError

from .catalog import list_claude_models, list_engines
from .codex.auth import resolve_codex_auth
from .codex.catalog import (
    CODEX_EFFORTS,
    CODEX_PROVIDERS,
    chatgpt_models,
    normalize_codex_effort,
    normalize_codex_model,
)


class CodexAccountScope(TypedDict, total=False):
    """Which accounts a Codex configuration is validated against."""

    #: Provider the conversation is bound to (switching is rejected); absent:
    #: None (not bound yet).
    provider: str | None
    #: Explicit per-run account snapshot; absent means current selection.
    account_ids: dict[str, str] | None


class EngineCatalogService:
    """Expose only selected accounts and harness-compatible capabilities."""

    def list_engines(
        self, organization_id: uuid.UUID, user_id: int
    ) -> list[dict[str, Any]]:
        """Workspace engines count as connected only with a personal account."""
        accounts = ProviderAccountService()
        selected = accounts.selected_accounts(organization_id, user_id)
        connected = {
            p
            for p, account in selected.items()
            if account.credential_id and accounts.usable_in_workspace(account, user_id)
        }
        return list_engines(
            claude_connected="claude-agent" in connected,
            codex_connected=bool(connected.intersection(CODEX_PROVIDERS)),
        )

    def list_models(
        self,
        engine_id: str,
        organization_id: uuid.UUID,
        user_id: int,
        *,
        account_ids: dict[str, str] | None = None,
    ) -> list[ProviderModel]:
        """Use account/revision-scoped provider cache after current ACL checks."""
        if engine_id == "claude":
            return list_claude_models()
        if engine_id == "native":
            return list_merged_provider_models(
                organization_id=organization_id,
                user_id=user_id,
                account_ids=account_ids,
            )
        if engine_id != "codex":
            raise NotFoundError("HarnessEngine", engine_id)
        scoped_ids = _usable_codex_accounts(organization_id, user_id, account_ids)
        rows = chatgpt_models() if "chatgpt" in scoped_ids else []
        if "openrouter" in scoped_ids:
            rows.extend(
                _openrouter_codex_models(
                    organization_id, user_id, scoped_ids["openrouter"]
                )
            )
        return rows

    def validate_codex_config(
        self,
        organization_id: uuid.UUID,
        user_id: int,
        model: str | None,
        effort: str | None,
        **scope: Unpack[CodexAccountScope],
    ) -> tuple[str, str]:
        """Reject unknown/non-tool models and provider switches before persistence."""
        normalized = normalize_codex_model(
            model or None, provider=scope.get("provider")
        )
        # Only consult this provider; a broken unrelated OpenRouter account must
        # not prevent a ChatGPT conversation from running (or vice versa).
        provider_id = normalized.split("/", 1)[0]
        account_ids = scope.get("account_ids")
        if account_ids is None:
            account = (
                ProviderAccountService()
                .selected_accounts(organization_id, user_id)
                .get(provider_id)
            )
            scoped = {provider_id: str(account.id)} if account else {}
        else:
            scoped = (
                {provider_id: account_ids[provider_id]}
                if provider_id in account_ids
                else {}
            )
        resolve_codex_auth(organization_id, user_id, scoped, normalized)
        try:
            rows = self.list_models(
                "codex", organization_id, user_id, account_ids=scoped
            )
        except ProviderError as exc:
            raise ValueError("Codex model catalog is temporarily unavailable") from exc
        spec = next((row for row in rows if row.id == normalized), None)
        if spec is None:
            raise ValueError(f"Unsupported Codex model {normalized!r}")
        return normalized, normalize_codex_effort(effort, spec)


def _usable_codex_accounts(
    organization_id: uuid.UUID, user_id: int, account_ids: dict[str, str] | None
) -> dict[str, str]:
    """Return the Codex providers' accounts the user may use in a workspace.

    Authorize before cache access. Codex runs in the workspace: shared
    accounts offer no models here.
    """
    accounts = ProviderAccountService()
    if account_ids is None:
        selected = accounts.selected_accounts(organization_id, user_id)
        scoped_ids = {p: str(a.id) for p, a in selected.items() if p in CODEX_PROVIDERS}
    else:
        scoped_ids = {p: a for p, a in account_ids.items() if p in CODEX_PROVIDERS}
    for provider, account_id in list(scoped_ids.items()):
        account = accounts.get_account(organization_id, user_id, account_id)
        if account.provider != provider:
            raise ValueError("Provider account does not match Codex provider")
        if not accounts.usable_in_workspace(account, user_id):
            del scoped_ids[provider]
    return scoped_ids


def _openrouter_codex_models(
    organization_id: uuid.UUID, user_id: int, account_id: str
) -> list[ProviderModel]:
    """Return the account's tool-capable OpenRouter models with Codex efforts.

    Reuses normalized OpenRouter data, but never the native static ChatGPT
    capabilities or unrelated providers.
    """
    rows: list[ProviderModel] = []
    for model in list_merged_provider_models(
        organization_id=organization_id,
        user_id=user_id,
        account_ids={"openrouter": account_id},
    ):
        if model.provider != "openrouter" or not model.supports_tools:
            continue
        efforts = tuple(e for e in model.reasoning_efforts if e in CODEX_EFFORTS)
        default = model.default_effort if model.default_effort in efforts else ""
        rows.append(replace(model, reasoning_efforts=efforts, default_effort=default))
    return rows
